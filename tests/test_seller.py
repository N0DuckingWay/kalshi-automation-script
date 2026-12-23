"""
Tests for seller.py: which held positions the take-profit rule sells this run.

The core check is parity with the backtest: one position built twice, as a
backtest trade valued by backtester._hold_readings and as the live account
judged by seller.plan_sales, must show equal profits at every check and the
same verdict at 50%, at the highest 1% level the backtest sells at, and at
the level just above it. A position held NO on market A and YES on market B
(the sides a same-title pair was bought on, which the account may still
hold) has no backtest half, since the backtest values time-series trades
only: it is checked live alone against fixed numbers
(TestPositionsHeldNoAYesB). Everything runs offline: the exchange reads
(order books, candles, settlements, market lookups) are stubs on the seller
module, and the client is a MagicMock that is never called.

seller.plan_trims (selling part of a held pair, or of a lone leg whose
partner has paid out, that has outgrown the size the Kelly rule allows) is
checked the same way: one exact pair, and one lone leg, live and in the
backtest, must sell the count backtester._kelly_trim sells, and what is left of
the lone leg must then be valued alike for a take-profit sale. Its 7-day wait
after a trade is tested on each of the 8 days after a purchase. With
per-category k on, the same parity holds at the k of the position's own
cell of the k table: each held pair is filed by its earlier market's series
in Kalshi's /series listing (a lone leg by its paid-out partner), a pair
the listing lacks is not trimmed, a run with no listing trims nothing (the
take-profit planner takes no listing, though per-category k holds its sell
level off), and the check line names the k and its source.

seller.plan_add_ons (which held pairs a run may add to) waits as the trim
does, and its price move must equal the backtest's (backtester._held_pair_move
for an exact pair, _lone_leg_move for a lone leg) on the same quotes.
"""
import ast
import dataclasses
import inspect
import logging
import math
import re
import sys
from dataclasses import replace as dc_replace
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from kalshi_betting import backtester, config, depth_model, historical, seller
from kalshi_betting import scanner as scanner_mod
from kalshi_betting.config import fee_leg_exact
from kalshi_betting.historical import series_ticker
from kalshi_betting.scanner import (
    ApiMarket,
    FillTimes,
    HeldPosition,
    Settlement,
    held_pairs,
    market_ladder_keys,
)

from .conftest import make_model_pin
from .test_backtester import _ladder_market, _ladder_record

# The backtest's checkpoint date, and the live run's moment set to that
# checkpoint (Monday 2026-01-12, 09:00 Los Angeles = 17:00 UTC)
_D = date(2026, 1, 12)
_START = date(2026, 1, 1)
_NOW = backtester._checkpoint_datetime(_D)
_CK = int(_NOW.timestamp())
_DAY = 86_400
# The previous Monday's checkpoint: every market's first candle, so each
# market's backtest quotes put _D on their weekly checkpoint grid
_FIRST = int(backtester._checkpoint_datetime(date(2026, 1, 5)).timestamp())

_A, _EV_A = "KXRKTA-26-JAN20", "KXRKTA-26"
_B, _EV_B = "KXRKTB-26-JAN25", "KXRKTB-26"
_A_CLOSE = datetime(2026, 1, 20, tzinfo=UTC)
_B_CLOSE = datetime(2026, 1, 25, tzinfo=UTC)

# The side held on market A and on market B: a time-series pair holds YES on
# the earlier market and NO on the later; a same-title pair holds NO on A and
# YES on B
_YES_A_NO_B = ("yes", "no")
_NO_A_YES_B = ("no", "yes")


def _candle(ts: int, yes_ask: float, no_ask: float) -> dict:
    """One hourly candle ending at ts, with its YES and NO asks."""
    return {"ts": ts, "yes_ask_close": yes_ask, "no_ask_close": no_ask, "volume": 10.0}


def _rung(ticker: str, event: str, deadline: str, close: datetime,
          title: str | None = None, subtitle: str = "") -> ApiMarket:
    """A market of the rocket ladder (one question at several deadlines), as the run lists it."""
    return ApiMarket(ticker=ticker, event_ticker=event,
                     title=title or f"Will the rocket launch by {deadline}?",
                     subtitle=subtitle, status="active", close_time=close)


def _book(side: str, *levels: tuple[str, str]) -> dict:
    """An order book as scanner._fetch_orderbook returns it: bids on one side, ascending."""
    book = {"yes": [], "no": []}
    book[side] = [[price, size] for price, size in sorted(levels, key=lambda lv: float(lv[0]))]
    return book


def _settings(level: float | None, min_days: int | None = None) -> config.LiveSettings:
    """The run's settings with a sell level (and a minimum of days)."""
    return dc_replace(config.live_settings(), sell_at=level, sell_min_days=min_days)


class _World:
    """
    One live account and exchange, read through stubs on the seller module.

    Attributes:
        markets (dict): This run's market list by ticker.
        known (dict): Every market by ticker, for held markets' ladder labels.
        positions (dict): Ticker -> HeldPosition.
        books (dict): Ticker -> order book (absent: the book cannot be read).
        candles (dict): Ticker -> candles (absent: they cannot be read).
        settlements (list | None): The account's settlements; None: unreadable.
        unreadable (int): Settlement records left out as unreadable.
        unreadable_old (int): Unreadable records that paid out before any
            window the seller asks for: left out only when a call names no
            min_ts.
        lookup (dict): Ticker -> market the exchange returns on a lookup.
        calls (dict): Every stubbed read made, by kind ("min_ts": each
            settlements call's window).
        fills (FillTimes | None): When each market last traded (None: the
            account's list of fills, its completed trades, cannot be read).
        fill_reads (int): How many times that list was read.
    """

    def __init__(self) -> None:
        self.markets: dict = {}
        self.known: dict = {}
        self.positions: dict = {}
        self.books: dict = {}
        self.candles: dict = {}
        self.settlements: list | None = []
        self.unreadable = 0
        self.unreadable_old = 0
        self.lookup: dict = {}
        self.calls: dict = {"book": [], "candles": [], "settlements": 0, "lookup": [],
                            "min_ts": []}
        self.fills: FillTimes | None = None
        self.fill_reads = 0

    def list(self, market: ApiMarket) -> None:
        """Put a market in this run's market list."""
        self.markets[market.ticker] = market
        self.known[market.ticker] = market

    def hold(self, market: ApiMarket, count: float, exposure: float, fees: float,
             *, listed: bool = True) -> None:
        """Hold a market: count > 0 is YES, < 0 is NO."""
        if listed:
            self.list(market)
        self.known[market.ticker] = market
        self.positions[market.ticker] = HeldPosition(market.ticker, count, exposure, fees)

    def labels(self) -> dict:
        """Each held market's ladder labels, as resolve_held_ladders' labels_out gives them."""
        return {t: market_ladder_keys(self.known[t]) for t in self.positions}

    def stub_reads(self, monkeypatch) -> None:
        """Put stubs on the seller module for every exchange read a planner makes,
        each one served from this world and recorded in `calls` (fills in `fill_reads`)."""
        def book(client, ticker):
            self.calls["book"].append(ticker)
            return self.books.get(ticker)

        def candles(client, ticker, event_ticker, start, end):
            self.calls["candles"].append((ticker, event_ticker, start, end))
            return self.candles.get(ticker)

        def settlements(client, *, unreadable_out=None, min_ts=None):
            self.calls["settlements"] += 1
            self.calls["min_ts"].append(min_ts)
            if unreadable_out is not None:
                # An unreadable record older than the window asked for is not
                # sent at all, as the exchange leaves it out
                unreadable_out["unreadable"] = (
                    self.unreadable + (self.unreadable_old if min_ts is None else 0))
            return self.settlements

        def lookup(client, ticker, markets_by_ticker, event_titles):
            if ticker in markets_by_ticker:
                return markets_by_ticker[ticker]
            self.calls["lookup"].append(ticker)
            return self.lookup.get(ticker)

        def fills(client):
            self.fill_reads += 1
            return self.fills

        monkeypatch.setattr(seller, "_fetch_orderbook", book)
        monkeypatch.setattr(seller, "recent_candles", candles)
        monkeypatch.setattr(seller, "get_settlements", settlements)
        monkeypatch.setattr(seller, "market_for_labels", lookup)
        monkeypatch.setattr(seller, "get_fill_times", fills)

    def plan(self, monkeypatch, level: float | None = 0.01, *, min_days: int | None = None,
             now: datetime = _NOW, labels: dict | None = None,
             fee_multipliers: dict | None = None) -> list:
        """Run seller.plan_sales against this world, its reads stubbed and recorded."""
        self.stub_reads(monkeypatch)
        client = MagicMock()
        plans = seller.plan_sales(client, dict(self.positions),
                                  self.labels() if labels is None else labels,
                                  dict(self.markets), settings=_settings(level, min_days),
                                  now=now, fee_multipliers=fee_multipliers)
        # Every read went through a stub: the client itself is never touched
        assert client.mock_calls == []
        return plans

    def trims(self, monkeypatch, settings: config.LiveSettings | None = None, *,
              now: datetime = _NOW, cash_cents: float = 5_000,
              positions_value_cents: float | None = 5_000, skip=frozenset(),
              labels: dict | None = None, series_categories: dict | None = None,
              model_score=None) -> list:
        """Run seller.plan_trims against this world, its reads stubbed and recorded.

        By default rebalancing is on with no minimum price move, with $50 of cash and
        $50 as Kalshi's value of the open positions, no category listing (only
        per-category k depends on one) and no model scorer (only model mode reads
        one)."""
        self.stub_reads(monkeypatch)
        client = MagicMock()
        plans = seller.plan_trims(
            client, dict(self.positions), self.labels() if labels is None else labels,
            dict(self.markets), settings=_trim_settings() if settings is None else settings,
            now=now, cash_cents=cash_cents, positions_value_cents=positions_value_cents,
            skip=skip, series_categories=series_categories, model_score=model_score)
        # Every read went through a stub: the client itself is never touched
        assert client.mock_calls == []
        return plans


def _trim_settings(*, k: float = 0.8, cap: float = 1.0,
                   min_move: float | None = None, on: bool = True,
                   until: int | None = None) -> config.LiveSettings:
    """The run's settings with rebalancing on (or off), so the Kelly trim with it,
    and its k, per-trade cap, minimum price move and "Rebalance until" days
    (None: maturity)."""
    return dc_replace(config.live_settings(), rebalance=on, min_price_move=min_move,
                      rebalance_min_days_to_maturity=until,
                      interval_discount=k, size_cap=cap)


def _with_wait(monkeypatch, days) -> None:
    """
    Make every settings _trim_settings builds for this test carry `days` as its wait after a trade.

    The wait is set past LiveSettings' own check, so a value no saved file
    can hold (0, 8, 99 or a bad one) reaches the seller, and the seller's own
    check and arithmetic are what the test sees.

    Args:
        monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
        days: The wait to carry, in days (or a bad value).
    """
    real = _trim_settings

    def patched(**kwargs) -> config.LiveSettings:
        """_trim_settings' settings with the wait replaced."""
        settings = real(**kwargs)
        object.__setattr__(settings, "rebalance_wait_days", days)
        return settings

    monkeypatch.setitem(globals(), "_trim_settings", patched)


# ─── The same position, in the backtest and live ──────────────────────────────

class _Parity:
    """
    One position built twice: a backtest trade with quotes from its candles,
    and the live account holding it, with books at the backtest's
    checkpoint bids and the same candles behind the stubbed recent_candles.

    For a lone case, market A has paid out before the run: the live account
    holds B alone, and A is one of its settlements, costing what the trade's
    A leg cost.

    A position held NO on A and YES on B (the sides a same-title pair was
    bought on) is given no pair type and gets no backtest trade (trade is
    None): the backtest values time-series trades only, so such a case is
    checked live alone (TestPositionsHeldNoAYesB).
    """

    def __init__(self, pair_type: str | None, *, sides: tuple[str, str], candles_a: list,
                 candles_b: list, price_a: float, price_b: float, n: int = 30,
                 lone: bool = False, a_settles: datetime | None = None,
                 a_result: str = "no", titles: tuple[str, str] | None = None) -> None:
        self.n = n
        # The side held on market A and on market B, named by each case
        self.side_a, self.side_b = sides
        settle_a = a_settles or datetime(2026, 2, 20, 12, tzinfo=UTC)
        if titles is None:
            market_a = _rung(_A, _EV_A, "Jan 20, 2026", _A_CLOSE)
            market_b = _rung(_B, _EV_B, "Jan 25, 2026", _B_CLOSE)
        else:
            market_a = _rung(_A, _EV_A, "", _A_CLOSE, title=titles[0], subtitle="Team A")
            market_b = _rung(_B, _EV_B, "", _B_CLOSE, title=titles[1], subtitle="Team A")
        # The backtest: one trade, each market's quotes from its candles
        quotes_a, _ = backtester._leg_quotes(
            {"ticker": _A, "settlement_ts": settle_a.isoformat(), "result": a_result},
            candles_a, _START)
        quotes_b, _ = backtester._leg_quotes(
            {"ticker": _B, "settlement_ts": "2026-02-25T12:00:00+00:00", "result": "yes"},
            candles_b, _START)
        fee_a, fee_b = fee_leg_exact(n, price_a), fee_leg_exact(n, price_b)
        self.trade = None if pair_type is None else backtester.BacktestTrade(
            pair_type=pair_type, ticker_a=_A, ticker_b=_B, title_a="", title_b="",
            category="Other", entry_date=date(2026, 1, 5), exit_date=date(2026, 2, 25),
            entry_pA=price_a, entry_pB=1 - price_b, entry_nA=1 - price_a, entry_nB=price_b,
            n=n, total_cost=n * price_a + n * price_b, fees=fee_a + fee_b,
            outcome_a=a_result, outcome_b="yes", actual_payoff=0.0, profit=0.0,
            profit_ratio=0.0, monthly_profit_ratio=0.0, kelly_fraction=0.1,
            expected_payoff=0.0, slippage=0.0, holding_days=10, balance_at_entry=10_000.0,
            close_date_a=_A_CLOSE.date(), close_date_b=_B_CLOSE.date(),
            marks=(quotes_a, quotes_b))
        # Live: the same markets held, books at the backtest's checkpoint bids
        self.world = _World()
        signed = {"yes": n, "no": -n}
        if lone:
            self.world.hold(market_b, signed[self.side_b], n * price_b, fee_b)
            self.world.lookup[_A] = market_a
            self.world.known[_A] = market_a
            revenue = n * (1.0 if a_result == self.side_a else 0.0)
            self.world.settlements = [Settlement(
                _A, _EV_A, a_result,
                n if self.side_a == "yes" else 0.0, n if self.side_a == "no" else 0.0,
                n * price_a if self.side_a == "yes" else 0.0,
                n * price_a if self.side_a == "no" else 0.0,
                fee_a, revenue, settle_a)]
        else:
            self.world.hold(market_a, signed[self.side_a], n * price_a, fee_a)
            self.world.hold(market_b, signed[self.side_b], n * price_b, fee_b)
        for ticker, quotes, side in ((_A, quotes_a, self.side_a), (_B, quotes_b, self.side_b)):
            if ticker in self.world.positions:
                bid = quotes.bid_at_checkpoint(_D, side)
                assert bid == bid, "the backtest needs a fresh bid at its checkpoint"
                self.world.books[ticker] = _book(side, (repr(bid), "100000"))
        self.world.candles = {_A: candles_a, _B: candles_b}

    def readings(self):
        """The backtest's sale and its profit at each check (None: not valued)."""
        assert self.trade is not None, "a case held NO on A and YES on B has no backtest trade"
        return backtester._hold_readings([self.trade], _D, backtester._resolve_hold_days())

    def boundary(self, profits) -> float:
        """The highest 1% level the backtest sells at."""
        levels = [round(k / 100, 2) for k in range(1, 101)]
        selling = [lv for lv in levels if backtester._reached_every_day(lv, profits)]
        assert selling, "the case must sell at some level"
        return max(selling)


def _time_series_candles() -> tuple[list, list]:
    """YES on A and NO on B, priced at every check (A's NO ask sets its YES bid,
    B's YES ask its NO bid)."""
    a = [_candle(_FIRST, 0.30, 0.71),
         _candle(_CK - 2 * _DAY - 3600, 0.44, 0.57),     # check 2: YES bid 0.43
         _candle(_CK - _DAY - 1800, 0.43, 0.59),         # check 1: YES bid 0.41
         _candle(_CK, 0.44, 0.58)]                       # now: YES bid 0.42
    b = [_candle(_FIRST, 0.59, 0.41),
         _candle(_CK - 2 * _DAY - 3600, 0.50, 0.52),     # check 2: NO bid 0.50
         _candle(_CK - _DAY - 1800, 0.47, 0.54),         # check 1: NO bid 0.53
         _candle(_CK, 0.48, 0.53)]                       # now: NO bid 0.52
    return a, b


def _same_title_candles() -> tuple[list, list]:
    """NO on A and YES on B (A's YES ask sets its NO bid, B's NO ask its YES bid)."""
    a = [_candle(_FIRST, 0.50, 0.51),
         _candle(_CK - 2 * _DAY - 3600, 0.49, 0.52),     # check 2: NO bid 0.51
         _candle(_CK - _DAY - 1800, 0.47, 0.54),         # check 1: NO bid 0.53
         _candle(_CK, 0.48, 0.53)]                       # now: NO bid 0.52
    b = [_candle(_FIRST, 0.40, 0.61),
         _candle(_CK - 2 * _DAY - 3600, 0.49, 0.52),     # check 2: YES bid 0.48
         _candle(_CK - _DAY - 1800, 0.48, 0.54),         # check 1: YES bid 0.46
         _candle(_CK, 0.48, 0.53)]                       # now: YES bid 0.47
    return a, b


def _lone_case(a_settles: datetime, a_result: str, b_candles: list | None = None,
               a_candles: list | None = None) -> _Parity:
    """B held NO alone, its partner A (YES) paid out at a_settles."""
    a = a_candles or [_candle(_FIRST, 0.30, 0.71),
                      _candle(_CK - 4 * _DAY, 0.20, 0.81)]
    b = b_candles or [_candle(_FIRST, 0.59, 0.41),
                      _candle(_CK - 2 * _DAY - 3600, 0.16, 0.86),   # NO bid 0.84
                      _candle(_CK - _DAY - 1800, 0.14, 0.87),       # NO bid 0.86
                      _candle(_CK, 0.15, 0.86)]                     # NO bid 0.85
    return _Parity("time_series", sides=_YES_A_NO_B, candles_a=a, candles_b=b,
                   price_a=0.30, price_b=0.40, lone=True, a_settles=a_settles,
                   a_result=a_result)


def _same_title_pair() -> _Parity:
    """NO on A and YES on B, 30 each, two identically worded markets: an exact
    pair held on the sides a same-title pair was bought on (live alone, no
    backtest trade)."""
    a, b = _same_title_candles()
    return _Parity(None, sides=_NO_A_YES_B, candles_a=a, candles_b=b, price_a=0.50,
                   price_b=0.40, titles=("Who wins the game?", "Who wins the game?"))


def _same_title_lone_case(a_settles: datetime, a_result: str, a_candles: list,
                          b_candles: list) -> _Parity:
    """B held YES alone, its partner A (held NO) paid out at a_settles: the
    sides a same-title pair was bought on, so the partner's NO cost, count
    and NO bid are read (live alone, no backtest trade)."""
    return _Parity(None, sides=_NO_A_YES_B, candles_a=a_candles,
                   candles_b=b_candles, price_a=0.40, price_b=0.35, lone=True,
                   a_settles=a_settles, a_result=a_result,
                   titles=("Who wins the game?", "Who wins the game?"))


def _same_title_lone_paid_before() -> _Parity:
    """B held YES alone; its partner A (NO) settled yes, paying $0, before every check."""
    a = [_candle(_FIRST, 0.50, 0.51),
         _candle(_CK - 4 * _DAY, 0.80, 0.21)]
    b = [_candle(_FIRST, 0.40, 0.61),
         _candle(_CK - 2 * _DAY - 3600, 0.93, 0.08),                # YES bid 0.92
         _candle(_CK - _DAY - 1800, 0.92, 0.09),                    # YES bid 0.91
         _candle(_CK, 0.94, 0.07)]                                  # YES bid 0.93
    return _same_title_lone_case(datetime.fromtimestamp(_CK - 3 * _DAY, UTC), "yes", a, b)


def _same_title_lone_paid_between() -> _Parity:
    """B held YES alone; its partner A (NO) settled no, paying $30, between the
    checks 2 and 1 days before, so A counts at its NO bid at the first."""
    a = [_candle(_FIRST, 0.50, 0.51),
         _candle(_CK - 2 * _DAY - 3600, 0.10, 0.91)]                # NO bid 0.90
    b = [_candle(_FIRST, 0.40, 0.61),
         _candle(_CK - 2 * _DAY - 3600, 0.04, 0.97),                # YES bid 0.03
         _candle(_CK - _DAY - 1800, 0.03, 0.98),                    # YES bid 0.02
         _candle(_CK, 0.03, 0.98)]                                  # YES bid 0.02
    return _same_title_lone_case(datetime.fromtimestamp(_CK - _DAY - 12 * 3600, UTC), "no",
                                 a, b)


def _paid_between_case(settles_ts: int = _CK - _DAY - 12 * 3600) -> _Parity:
    """B held NO alone; its partner A (YES) paid out $30 between the checks 2
    and 1 days before (by default; settles_ts sets when), so it counts at its
    candle bid at the first and at its payout from then on."""
    a = [_candle(_FIRST, 0.30, 0.71),
         _candle(_CK - 2 * _DAY - 3600, 0.91, 0.10)]                # YES bid 0.90
    b = [_candle(_FIRST, 0.59, 0.41),
         _candle(_CK - 2 * _DAY - 3600, 0.97, 0.04),                # NO bid 0.03
         _candle(_CK - _DAY - 1800, 0.98, 0.03),                    # NO bid 0.02
         _candle(_CK, 0.98, 0.03)]                                  # NO bid 0.02
    return _lone_case(datetime.fromtimestamp(settles_ts, UTC), "yes", b_candles=b,
                      a_candles=a)


_PARITY_CASES = {
    "exact time-series pair (YES A / NO B)": lambda: _Parity(
        "time_series", sides=_YES_A_NO_B, candles_a=_time_series_candles()[0],
        candles_b=_time_series_candles()[1], price_a=0.30, price_b=0.40),
    "lone market with a $0 partner paid out before every check": lambda: _lone_case(
        datetime.fromtimestamp(_CK - 3 * _DAY, UTC), "no"),
    "lone market whose partner paid out between the checks": _paid_between_case,
    # Paid out at the very moment of the check a day before: paid there
    "lone market whose partner paid out exactly at a check": lambda: _paid_between_case(
        _CK - _DAY),
}


@dataclasses.dataclass(frozen=True)
class _Fixed:
    """
    What seller.plan_sales gives one position held NO on A and YES on B.

    Attributes:
        profits (tuple): (realized, potential) profit at each check, now
            first, in dollars.
        cost (float): What the position cost, fees included, in dollars.
        proceeds (float): What selling it on the held markets returns now,
            after fees, in dollars.
        paid (float): What a paid-out partner paid, in dollars (0 for an
            exact pair).
        top (float): The highest 1% sell level it sells at; the next level up
            keeps it.
        count (int): Contracts sold on each held market.
    """
    profits: tuple
    cost: float
    proceeds: float
    paid: float
    top: float
    count: int = 30


# Positions held on the sides a same-title pair was bought on: NO on A and YES
# on B. Each: (builder, its fixed numbers whole, and those of what is left
# after 10 of a lone market's 30 contracts are sold, None for an exact pair)
_NO_A_YES_B_CASES = {
    "exact same-title pair (NO A / YES B)": (
        _same_title_pair,
        _Fixed(profits=((0.60, 1.96),) * 3, cost=28.04, proceeds=28.64, paid=0.0, top=0.30),
        None),
    "lone YES market with a $0 NO partner paid out before every check": (
        _same_title_lone_paid_before,
        _Fixed(profits=((4.27, 6.51), (3.63, 6.51), (3.95, 6.51)), cost=23.49,
               proceeds=27.76, paid=0.0, top=0.55),
        _Fixed(profits=((2.84, 4.34), (2.42, 4.34), (2.63, 4.34)), cost=15.66,
               proceeds=18.50, paid=0.0, top=0.55, count=20)),
    "lone YES market whose NO partner paid out between the checks": (
        _same_title_lone_paid_between,
        _Fixed(profits=((7.06, 6.51), (7.06, 6.51), (4.15, 6.51)), cost=23.49,
               proceeds=0.55, paid=30.0, top=0.63),
        _Fixed(profits=((4.71, 4.34), (4.71, 4.34), (2.76, 4.34)), cost=15.66,
               proceeds=0.37, paid=20.0, top=0.63, count=20)),
}


def _assert_fixed(plan: seller.SalePlan, fixed: _Fixed) -> None:
    """Assert a take-profit plan carries a case's fixed numbers, each to within 1e-9."""
    assert len(plan.profits) == len(fixed.profits) == backtester.TAKE_PROFIT_HOLD_DAYS
    for (realized, potential), (want_realized, want_potential) in zip(
            plan.profits, fixed.profits, strict=True):
        assert realized == pytest.approx(want_realized, abs=1e-9)
        assert potential == pytest.approx(want_potential, abs=1e-9)
    assert plan.cost_dollars == pytest.approx(fixed.cost, abs=1e-9)
    assert plan.count == fixed.count
    paid = sum(leg.payout_dollars for leg in plan.legs if leg.market is None)
    assert paid == pytest.approx(fixed.paid, abs=1e-9)
    assert plan.proceeds_dollars == pytest.approx(fixed.proceeds, abs=1e-9)


class TestParityWithTheBacktest:
    """seller.plan_sales values a position at each check exactly as the
    backtest values the same position (backtester._hold_readings, with no
    depth model, so each sale is at one bid), and so sells at exactly the
    levels the backtest sells at."""

    @pytest.mark.parametrize("name", list(_PARITY_CASES))
    def test_equal_profits_at_every_check_and_the_same_verdict(self, monkeypatch, name):
        case = _PARITY_CASES[name]()
        readings = case.readings()
        assert readings is not None
        sale, profits = readings
        _per_trade, value, cost, potential_return = sale
        # A level every check reaches: the plan carries every check's profit
        (plan,) = case.world.plan(monkeypatch, 0.01)
        assert len(plan.profits) == len(profits) == backtester.TAKE_PROFIT_HOLD_DAYS
        for (live_realized, live_potential), (realized, potential) in zip(
                plan.profits, profits, strict=True):
            assert live_realized == pytest.approx(realized, abs=1e-9)
            assert live_potential == pytest.approx(potential, abs=1e-9)
        assert plan.cost_dollars == pytest.approx(cost, abs=1e-9)
        assert plan.count * config.CONTRACT_PAYOUT_DOLLARS == pytest.approx(potential_return)
        # The held markets' proceeds now: the sale's value less what a
        # partner that had paid out by now returned
        paid = sum(leg.payout_dollars for leg in plan.legs if leg.market is None)
        assert plan.proceeds_dollars == pytest.approx(value - paid, abs=1e-9)
        # The same verdict at 50%, at the highest level the backtest sells
        # at, and at the level just above it
        top = case.boundary(profits)
        for level in sorted({0.5, top, round(top + 0.01, 2)} - {1.01}):
            sells = backtester._reached_every_day(level, profits)
            assert bool(case.world.plan(monkeypatch, level)) == sells, level
        assert case.world.plan(monkeypatch, top)
        if top < 1.0:
            assert not case.world.plan(monkeypatch, round(top + 0.01, 2))

    @pytest.mark.parametrize("build", [_paid_between_case])
    def test_a_partners_fee_is_charged_at_its_own_multiplier_as_the_backtest_charges_it(
            self, monkeypatch, build):
        # Confirmed reduced multipliers: the paid-out partner A at 0.5 (its
        # series', its event setting no override) and the held B at 0
        monkeypatch.setattr(config, "CONFIRMED_FEE_MULTIPLIERS", frozenset({1.0, 0.5, 0.0}))
        case = build()
        full_profits = case.readings()[1]
        case.trade = dc_replace(case.trade, fee_multiplier_a=0.5, fee_multiplier_b=0.0)
        market_a = case.world.lookup[_A]
        market_a._event_fee_override = None
        case.world.markets[_B]._fee_multiplier = 0.0
        sale, profits = case.readings()
        # Not vacuous: the multipliers move the backtest's checks
        assert profits != full_profits
        (plan,) = case.world.plan(monkeypatch, 0.01,
                                  fee_multipliers={series_ticker(_EV_A): 0.5})
        (partner,) = [leg for leg in plan.legs if leg.market is None]
        assert partner.partner_fee_multiplier == 0.5
        for (live, _lp), (back, _bp) in zip(plan.profits, profits, strict=True):
            assert live == pytest.approx(back, abs=1e-9)
        # The partner's event override not known: charged the full fee, never 0.5
        market_a._event_fee_override = "unknown"
        (plan,) = case.world.plan(monkeypatch, 0.01,
                                  fee_multipliers={series_ticker(_EV_A): 0.5})
        (partner,) = [leg for leg in plan.legs if leg.market is None]
        assert partner.partner_fee_multiplier == 1.0

    @pytest.mark.parametrize("name", [name for name in _PARITY_CASES
                                      if name.startswith("lone")])
    def test_a_lone_market_partly_sold_values_as_the_backtests_part_left(self, monkeypatch,
                                                                       name):
        # 10 of the lone market's 30 contracts sold after its partner paid
        # out: live, the partner still shows its 30 settled contracts and is
        # taken at 20/30; the backtest splits its trade, keeping 20
        case = _PARITY_CASES[name]()
        backtester._split_trade(case.trade, 10)
        held = case.world.positions[_B]
        case.world.positions[_B] = HeldPosition(
            _B, held.count * 20 / 30, held.exposure_dollars * 20 / 30,
            held.fees_dollars * 20 / 30)
        sale, profits = case.readings()
        _per_trade, value, cost, _potential_return = sale
        (plan,) = case.world.plan(monkeypatch, 0.01)
        assert plan.count == 20
        for (live_realized, live_potential), (realized, potential) in zip(
                plan.profits, profits, strict=True):
            assert live_realized == pytest.approx(realized, abs=1e-9)
            assert live_potential == pytest.approx(potential, abs=1e-9)
        assert plan.cost_dollars == pytest.approx(cost, abs=1e-9)
        paid = sum(leg.payout_dollars for leg in plan.legs if leg.market is None)
        assert plan.proceeds_dollars == pytest.approx(value - paid, abs=1e-9)
        top = case.boundary(profits)
        assert case.world.plan(monkeypatch, top)
        if top < 1.0:
            assert not case.world.plan(monkeypatch, round(top + 0.01, 2))

    def test_the_levels_tell_the_cases_apart(self):
        # Not vacuous: each case's highest selling level lies strictly inside
        # the grid, so the level just above it is one neither side sells at
        for name, build in _PARITY_CASES.items():
            case = build()
            _sale, profits = case.readings()
            top = case.boundary(profits)
            assert 0.01 < top < 1.0, name

    def test_a_partner_paid_between_the_checks_counts_at_its_bid_then_its_payout(
            self, monkeypatch):
        case = _paid_between_case()
        (plan,) = case.world.plan(monkeypatch, 0.01)
        cost = plan.cost_dollars
        held = 30 * 0.02 - fee_leg_exact(30, 0.02)
        # Now and a day before: the $30 payout; two days before: A's YES bid 0.90
        assert plan.profits[0][0] == pytest.approx(30 + held - cost, abs=1e-9)
        two_back = 30 * 0.90 - fee_leg_exact(30, 0.90) + 30 * 0.03 - fee_leg_exact(30, 0.03)
        assert plan.profits[2][0] == pytest.approx(two_back - cost, abs=1e-9)
        # A's candles were read for that check, under its own event
        assert (_A, _EV_A) in {(t, e) for t, e, _s, _e in case.world.calls["candles"]}
        (partner,) = [leg for leg in plan.legs if leg.market is None]
        assert partner.ticker == _A and partner.side == "yes" and partner.payout_dollars == 30

    def test_a_no_partner_counts_at_its_no_cost_and_its_no_bid(self, monkeypatch):
        # Same-title sides: B held YES, its partner A was held NO
        case = _same_title_lone_paid_between()
        (plan,) = case.world.plan(monkeypatch, 0.01)
        (partner,) = [leg for leg in plan.legs if leg.market is None]
        assert (partner.ticker, partner.side, partner.payout_dollars) == (_A, "no", 30.0)
        assert partner.cost_dollars == pytest.approx(30 * 0.40 + fee_leg_exact(30, 0.40))
        # Two days before, A had not paid out: its NO bid 0.90, B's YES bid 0.03
        two_back = 30 * 0.90 - fee_leg_exact(30, 0.90) + 30 * 0.03 - fee_leg_exact(30, 0.03)
        assert plan.profits[2][0] == pytest.approx(two_back - plan.cost_dollars, abs=1e-9)
        assert (_A, _EV_A) in {(t, e) for t, e, _s, _e in case.world.calls["candles"]}

    def test_a_partner_paid_a_second_after_a_check_is_priced_there_by_its_candle(
            self, monkeypatch, caplog):
        # Still unpaid at the check a day before, so it needs a candle bid
        # there, and A has no candle in the 24 hours before it: neither the
        # backtest nor the live run can value that check
        case = _paid_between_case(_CK - _DAY + 1)
        assert case.readings() is None
        with caplog.at_level(logging.INFO):
            assert case.world.plan(monkeypatch, 0.01) == []
        assert f"no YES bid on {_A} in the 24 hours before the check 1 day(s) before" in (
            caplog.text)

    def test_a_check_with_no_candle_in_its_24_hours_sells_on_neither_side(
            self, monkeypatch, caplog):
        a, b = _time_series_candles()
        # B's candle before check 1 is exactly 24 hours old there: it
        # belongs to the check before, so check 1 has no NO bid on B
        b = [c for c in b if c["ts"] != _CK - _DAY - 1800]
        b = [_candle(_CK - 2 * _DAY, 0.50, 0.52) if c["ts"] == _CK - 2 * _DAY - 3600 else c
             for c in b]
        case = _Parity("time_series", sides=_YES_A_NO_B, candles_a=a, candles_b=b,
                       price_a=0.30, price_b=0.40)
        assert case.readings() is None
        with caplog.at_level(logging.INFO):
            assert case.world.plan(monkeypatch, 0.01) == []
        assert f"no NO bid on {_B} in the 24 hours before the check 1 day(s) before" in (
            caplog.text)

    @pytest.mark.parametrize("lone", [False, True])
    @pytest.mark.parametrize("min_days", [12, 13, 14])
    def test_the_days_rule_at_below_and_above_its_boundary(self, monkeypatch, lone, min_days):
        case = (_lone_case(datetime.fromtimestamp(_CK - 3 * _DAY, UTC), "no") if lone
                else _Parity("time_series", sides=_YES_A_NO_B,
                             candles_a=_time_series_candles()[0],
                             candles_b=_time_series_candles()[1], price_a=0.30,
                             price_b=0.40))
        # 13 days from Monday 01-12 to the last held market's close on 01-25
        assert backtester._days_left([case.trade], _D) == 13
        sells = (backtester._far_enough([case.trade], _D, min_days)
                 and case.readings() is not None
                 and backtester._reached_every_day(0.01, case.readings()[1]))
        plans = case.world.plan(monkeypatch, 0.01, min_days=min_days)
        assert bool(plans) == sells == (min_days <= 13)
        if plans:
            assert plans[0].days_left == 13
        else:
            # Refused before any valuation: no book, settlement or candle read
            assert case.world.calls["book"] == []
            assert case.world.calls["settlements"] == 0
            assert case.world.calls["candles"] == []


class TestPositionsHeldNoAYesB:
    """Positions held on the sides a same-title pair was bought on: NO on
    market A and YES on market B, as an exact pair or as B alone once A has
    paid out. The account may still hold some, and seller.plan_sales sells
    one whole at a saved sell level as it sells any position. The backtest
    values time-series trades only, so these have no backtest half: each is
    checked live alone against fixed numbers (_NO_A_YES_B_CASES), the
    profit at each check, the cost, the proceeds now, what a paid-out
    partner paid and the highest 1% level that sells."""

    @pytest.mark.parametrize("name", list(_NO_A_YES_B_CASES))
    def test_it_is_valued_and_sold_at_its_fixed_numbers(self, monkeypatch, name):
        build, fixed, _part = _NO_A_YES_B_CASES[name]
        case = build()
        assert case.trade is None
        # A level every check reaches: the plan carries every check's profit
        (plan,) = case.world.plan(monkeypatch, 0.01)
        _assert_fixed(plan, fixed)
        # Sold at 50% only when its highest selling level is that high, sold
        # at that level and kept at the next 1% above it
        assert 0.01 < fixed.top < 1.0
        assert bool(case.world.plan(monkeypatch, 0.5)) == (fixed.top >= 0.5)
        assert case.world.plan(monkeypatch, fixed.top)
        assert not case.world.plan(monkeypatch, round(fixed.top + 0.01, 2))

    @pytest.mark.parametrize("name", [name for name, (_b, _w, part) in _NO_A_YES_B_CASES.items()
                                      if part is not None])
    def test_a_lone_yes_market_partly_sold_values_at_its_fixed_numbers(self, monkeypatch,
                                                                       name):
        # 10 of the lone market's 30 contracts sold after its partner paid
        # out: the partner still shows its 30 settled contracts and is taken
        # at 20/30
        build, _whole, part = _NO_A_YES_B_CASES[name]
        case = build()
        held = case.world.positions[_B]
        case.world.positions[_B] = HeldPosition(
            _B, held.count * 20 / 30, held.exposure_dollars * 20 / 30,
            held.fees_dollars * 20 / 30)
        (plan,) = case.world.plan(monkeypatch, 0.01)
        _assert_fixed(plan, part)
        assert case.world.plan(monkeypatch, part.top)
        assert not case.world.plan(monkeypatch, round(part.top + 0.01, 2))

    def test_a_no_partners_fee_is_charged_at_its_own_multiplier(self, monkeypatch):
        # The lone YES market whose NO partner paid out between the checks,
        # with confirmed reduced multipliers: the paid-out partner A at 0.5
        # (its series', its event setting no override) and the held B at 0
        monkeypatch.setattr(config, "CONFIRMED_FEE_MULTIPLIERS", frozenset({1.0, 0.5, 0.0}))
        _build, full, _part = _NO_A_YES_B_CASES[
            "lone YES market whose NO partner paid out between the checks"]
        case = _same_title_lone_paid_between()
        market_a = case.world.lookup[_A]
        market_a._event_fee_override = None
        case.world.markets[_B]._fee_multiplier = 0.0
        (plan,) = case.world.plan(monkeypatch, 0.01,
                                  fee_multipliers={series_ticker(_EV_A): 0.5})
        (partner,) = [leg for leg in plan.legs if leg.market is None]
        assert partner.partner_fee_multiplier == 0.5
        realized = [profit for profit, _potential in plan.profits]
        assert realized == pytest.approx([7.11, 7.11, 4.31], abs=1e-9)
        # Not vacuous: the multipliers move the checks from the full-fee profits
        assert realized != pytest.approx([profit for profit, _p in full.profits], abs=1e-9)
        # The partner's event override not known: charged the full fee, never 0.5
        market_a._event_fee_override = "unknown"
        (plan,) = case.world.plan(monkeypatch, 0.01,
                                  fee_multipliers={series_ticker(_EV_A): 0.5})
        (partner,) = [leg for leg in plan.legs if leg.market is None]
        assert partner.partner_fee_multiplier == 1.0
        assert [profit for profit, _p in plan.profits] == pytest.approx(
            [7.11, 7.11, 4.22], abs=1e-9)


# ─── Walking the book now ─────────────────────────────────────────────────────

def _exact_pair_world() -> _World:
    """YES on A and NO on B, 30 each, at the parity case's prices and candles."""
    case = _Parity("time_series", sides=_YES_A_NO_B, candles_a=_time_series_candles()[0],
                   candles_b=_time_series_candles()[1], price_a=0.30, price_b=0.40)
    return case.world


class TestWalk:
    def test_a_book_thinner_than_the_count_is_not_sold(self, monkeypatch, caplog):
        world = _exact_pair_world()
        world.books[_A] = _book("yes", ("0.42", "20"), ("0.41", "9"))
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert f"the YES bids on {_A} hold fewer than 30 contracts" in caplog.text
        # Refused at the check now: no earlier day's candles were read
        assert world.calls["candles"] == []

    def test_a_book_that_cannot_be_read_is_not_sold(self, monkeypatch, caplog):
        world = _exact_pair_world()
        del world.books[_B]
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert f"the order book of {_B} could not be read" in caplog.text

    def test_a_two_level_book_gives_the_average_and_the_fee_on_it(self, monkeypatch):
        world = _exact_pair_world()
        world.books[_A] = _book("yes", ("0.60", "10"), ("0.55", "40"), ("0.80", "0"))
        (plan,) = world.plan(monkeypatch, 0.01)
        average = (0.60 * 10 + 0.55 * 20) / 30
        assert plan.walked[_A] == (pytest.approx(average), 0.55)
        assert plan.ladders[_A] == [[0.60, 10.0], [0.55, 40.0]]
        b_bid = plan.walked[_B][0]
        assert b_bid == 0.52
        expected = (30 * average - fee_leg_exact(30, average)
                    + 30 * b_bid - fee_leg_exact(30, b_bid))
        assert plan.proceeds_dollars == pytest.approx(expected, abs=1e-12)
        assert plan.profits[0][0] == pytest.approx(expected - plan.cost_dollars, abs=1e-12)


# ─── A lone held market's partner ─────────────────────────────────────────────

# Rungs of B's own event (the rocket question at other deadlines): what a
# lookup of each returns
_SAME_EVENT = "KXRKTB-26-JAN18"
_SAME_EVENT_2 = "KXRKTB-26-JAN19"
_OWN_EVENT_RUNGS = {
    _SAME_EVENT: _rung(_SAME_EVENT, _EV_B, "Jan 18, 2026", datetime(2026, 1, 18, tzinfo=UTC)),
    _SAME_EVENT_2: _rung(_SAME_EVENT_2, _EV_B, "Jan 19, 2026",
                         datetime(2026, 1, 19, tzinfo=UTC)),
}


def _lone_world(*settlements: Settlement, lookups: dict | None = None) -> _World:
    """B held NO alone (30 contracts), priced to sell at any level up to 36%.
    A lookup finds the rungs of B's own event, and whatever `lookups` adds."""
    case = _lone_case(datetime.fromtimestamp(_CK - 3 * _DAY, UTC), "no")
    world = case.world
    world.settlements = list(settlements)
    world.lookup = {**_OWN_EVENT_RUNGS, **(lookups or {})}
    return world


def _settled(ticker: str, event: str, *, yes: float = 30.0, no: float = 0.0,
             cost: float = 9.0, fees: float = 0.45, revenue: float = 0.0,
             at: datetime | None = None, result: str = "no") -> Settlement:
    """One settlement, listing contracts bought on each side (one side, unless `no` is set too)."""
    return Settlement(ticker, event, result, yes, no, cost if yes else 0.0, cost if no else 0.0,
                      fees, revenue, at or datetime.fromtimestamp(_CK - 3 * _DAY, UTC))


def _starship(**kwargs) -> Settlement:
    """
    A partner whose record lists contracts bought on both sides, with the figures
    Kalshi listed for KXSPACEXSTARSHIP-15-26OCT16 on a live read: 180 YES bought for
    $3.47 and 52 NO for $51.48 (52 of the YES sold at 1c before the payout, which
    Kalshi lists as 52 NO bought at 99c), $0.2738 of fees, settled no and paid $0. It
    held 180 - 52 = 128 YES when it paid out. Here it is the Jan 18 rung of B's own
    event, paid out three days before the run; any Settlement field can be given.
    """
    fields = {"ticker": _SAME_EVENT, "event_ticker": _EV_B, "result": "no",
              "yes_count": 180.0, "no_count": 52.0, "yes_cost_dollars": 3.47,
              "no_cost_dollars": 51.48, "fees_dollars": 0.2738, "revenue_dollars": 0.0,
              "settled_at": datetime.fromtimestamp(_CK - 3 * _DAY, UTC)}
    return Settlement(**{**fields, **kwargs})


# A lone held market with no partner, judged before B (it sorts first)
_ORPHAN = "KXAAA-26-X"


def _orphan_beside_b(decoys: int) -> _World:
    """B held NO alone (30 contracts) with its partner settled at the same count, and
    the orphan held YES alone (10 contracts) with no partner: `decoys` settled markets
    held NO 45 on other questions, each one lookup in the orphan's search for a partner
    settled with more contracts."""
    world = _lone_world(_settled(_SAME_EVENT, _EV_B))
    orphan = _rung(_ORPHAN, "KXAAA-26", "Jan 25, 2026", _B_CLOSE,
                   title="Will the moon landing happen by Jan 25, 2026?")
    world.hold(orphan, 10.0, 4.0, 0.20)
    world.books[_ORPHAN] = _book("yes", ("0.40", "50"))
    for i in range(decoys):
        ticker, event = f"KXDECOY{i:02d}-26", f"KXDECOY{i:02d}"
        world.settlements.insert(i, _settled(ticker, event, yes=0.0, no=45.0))
        world.lookup[ticker] = _rung(ticker, event, "Jan 20, 2026", _A_CLOSE,
                                     title=f"Will decoy {i} happen by Jan 20, 2026?")
    return world


class TestPartners:
    def test_a_partner_on_the_held_markets_own_event_is_looked_up_for_its_question(
            self, monkeypatch):
        world = _lone_world(_settled(_SAME_EVENT, _EV_B))
        (plan,) = world.plan(monkeypatch, 0.01)
        assert world.calls["lookup"] == [_SAME_EVENT]
        assert [leg.ticker for leg in plan.legs] == [_B, _SAME_EVENT]

    def test_another_question_on_the_held_markets_own_event_is_not_its_partner(
            self, monkeypatch, caplog):
        # Another option of B's event: it shares B's event, but never paired with B
        option = _rung("KXRKTB-26-BOOM", _EV_B, "Jan 18, 2026", _A_CLOSE,
                       title="Will the rocket explode by Jan 18, 2026?")
        world = _lone_world(_settled("KXRKTB-26-BOOM", _EV_B),
                            lookups={"KXRKTB-26-BOOM": option})
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert world.calls["lookup"] == ["KXRKTB-26-BOOM"]
        assert "no paid-out partner" in caplog.text
        # With the real partner beside it, the option makes nothing ambiguous
        world = _lone_world(_settled("KXRKTB-26-BOOM", _EV_B), _settled(_SAME_EVENT, _EV_B),
                            lookups={"KXRKTB-26-BOOM": option})
        (plan,) = world.plan(monkeypatch, 0.01)
        assert plan.legs[1].ticker == _SAME_EVENT

    def test_a_settlement_is_the_partner_of_the_held_market_asking_its_question(
            self, monkeypatch, caplog):
        # Two lone held markets on two events of one multi-choice question:
        # L asks about Alpha on event E, M about Beta on event E2. P, settled
        # on E, asks about Beta: it shares L's event but M's question, so it
        # can only have been M's pair-mate, and L has no partner
        def option(ticker: str, event: str, name: str) -> ApiMarket:
            return _rung(ticker, event, "", _B_CLOSE, title="Who wins the cup?",
                         subtitle=name)

        world = _World()
        lone_l = option("KXCUP-E-ALPHA", "KXCUP-E", "Alpha")
        lone_m = option("KXCUP-E2-BETA", "KXCUP-E2", "Beta")
        world.hold(lone_l, -30.0, 12.0, 0.51)
        world.hold(lone_m, -30.0, 12.0, 0.51)
        for market in (lone_l, lone_m):
            world.books[market.ticker] = _book("no", ("0.85", "1000"))
            world.candles[market.ticker] = _lone_case(
                datetime.fromtimestamp(_CK - 3 * _DAY, UTC), "no").world.candles[_B]
        world.settlements = [_settled("KXCUP-E-BETA", "KXCUP-E")]
        world.lookup = {"KXCUP-E-BETA": option("KXCUP-E-BETA", "KXCUP-E", "Beta")}
        with caplog.at_level(logging.INFO):
            (plan,) = world.plan(monkeypatch, 0.01)
        assert [leg.ticker for leg in plan.legs] == ["KXCUP-E2-BETA", "KXCUP-E-BETA"]
        assert "Not selling NO KXCUP-E-ALPHA (alone on its ladder): no paid-out partner" in (
            caplog.text)

    def test_a_partner_on_another_held_markets_event_is_still_its_partner(
            self, monkeypatch, caplog):
        # The settled market asks B's question, on the event of C, which is
        # held but asks another question: it was B's pair-mate, never C's
        world = _lone_world(_settled("KXCEV-26-X", "KXCEV-26"),
                            lookups={"KXCEV-26-X": _rung("KXCEV-26-X", "KXCEV-26",
                                                         "Jan 20, 2026", _A_CLOSE)})
        held_c = _rung("KXCEV-26-Y", "KXCEV-26", "", _B_CLOSE, title="Who wins the game?")
        world.hold(held_c, 10.0, 4.0, 0.2)
        world.books["KXCEV-26-Y"] = _book("yes", ("0.50", "100"))
        with caplog.at_level(logging.INFO):
            (plan,) = world.plan(monkeypatch, 0.01)
        assert [leg.ticker for leg in plan.legs] == [_B, "KXCEV-26-X"]
        assert "Not selling YES KXCEV-26-Y (alone on its ladder): no paid-out partner" in (
            caplog.text)

    def test_a_settlement_older_than_the_age_limit_is_not_a_partner(self, monkeypatch,
                                                                      caplog):
        limit = seller.SALE_PARTNER_MAX_AGE_DAYS * _DAY
        at_limit = datetime.fromtimestamp(_CK - limit, UTC)
        world = _lone_world(_settled(_SAME_EVENT, _EV_B, at=at_limit))
        (plan,) = world.plan(monkeypatch, 0.01)
        assert plan.legs[1].ticker == _SAME_EVENT
        older = datetime.fromtimestamp(_CK - limit - 1, UTC)
        world = _lone_world(_settled(_SAME_EVENT, _EV_B, at=older))
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert "no paid-out partner" in caplog.text
        # Not even asked about
        assert world.calls["lookup"] == []

    def test_an_old_settlement_makes_the_real_partner_neither_ambiguous_nor_blocked(
            self, monkeypatch):
        old = datetime.fromtimestamp(_CK - seller.SALE_PARTNER_MAX_AGE_DAYS * _DAY - 1, UTC)
        # An earlier trade of B's question at the same count, and an old
        # unrelated settlement no lookup can find: both left out
        world = _lone_world(_settled(_SAME_EVENT_2, _EV_B, at=old),
                            _settled("KXOLDNEWS-25MAR-X", "KXOLDNEWS-25MAR", at=old),
                            _settled(_SAME_EVENT, _EV_B))
        (plan,) = world.plan(monkeypatch, 0.01)
        assert plan.legs[1].ticker == _SAME_EVENT
        assert world.calls["lookup"] == [_SAME_EVENT]

    @pytest.mark.parametrize("result", ["void", "scalar"])
    def test_a_partner_that_settled_other_than_yes_or_no_is_not_used(self, monkeypatch,
                                                                       caplog, result):
        # A voided market refunds its cost, which would count as profit
        world = _lone_world(_settled(_SAME_EVENT, _EV_B, result=result, revenue=9.0))
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert (f"its partner {_SAME_EVENT} settled {result} rather than yes or no"
                in caplog.text)
        assert world.calls["candles"] == []

    def test_a_held_market_with_no_question_has_no_partner(self, monkeypatch, caplog):
        world = _lone_world(_settled(_SAME_EVENT, _EV_B))
        labels = world.labels()
        labels[_B] = frozenset(label for label in labels[_B] if label[0] == "event")
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01, labels=labels) == []
        assert "its question is unknown" in caplog.text
        assert world.calls["settlements"] == 0

    def test_one_partner_on_another_event_is_looked_up(self, monkeypatch):
        world = _lone_world(_settled(_A, _EV_A),
                            lookups={_A: _rung(_A, _EV_A, "Jan 20, 2026", _A_CLOSE)})
        (plan,) = world.plan(monkeypatch, 0.01)
        assert world.calls["lookup"] == [_A]
        partner = plan.legs[1]
        assert (partner.side, partner.count, partner.cost_dollars) == ("yes", 30, 9.0 + 0.45)
        assert partner.payout_dollars == 0.0 and partner.market is None

    @pytest.mark.parametrize("settlements, reason", [
        ([], "no paid-out partner"),
        # Held on the same side as B (NO), not the other
        ([_settled(_SAME_EVENT, _EV_B, yes=0.0, no=30.0)], "no paid-out partner"),
        # Another count
        ([_settled(_SAME_EVENT, _EV_B, yes=20.0)], "no paid-out partner"),
        # Some of both sides
        ([_settled(_SAME_EVENT, _EV_B, yes=30.0, no=5.0)], "no paid-out partner"),
        # Two that could be its partner
        ([_settled(_SAME_EVENT, _EV_B), _settled(_SAME_EVENT_2, _EV_B)],
         "more than one settled market could be its paid-out partner"),
    ])
    def test_not_exactly_one_partner_is_not_sold(self, monkeypatch, caplog, settlements,
                                                 reason):
        world = _lone_world(*settlements)
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert reason in caplog.text
        # Refused before any earlier day's candle is read
        assert world.calls["candles"] == []

    def test_the_same_count_is_taken_before_a_larger_one(self, monkeypatch):
        # A market settled with more contracts is listed first, and never looked up
        world = _lone_world(_settled(_SAME_EVENT_2, _EV_B, yes=45.0),
                            _settled(_SAME_EVENT, _EV_B))
        (plan,) = world.plan(monkeypatch, 0.01)
        assert world.calls["lookup"] == [_SAME_EVENT]
        partner = plan.legs[1]
        assert (partner.ticker, partner.count) == (_SAME_EVENT, 30)
        assert partner.cost_dollars == 9.0 + 0.45

    def test_a_larger_one_is_taken_when_no_same_count_market_asks_its_question(
            self, monkeypatch):
        # The 30-contract market asks another question, so the 45-contract one
        # asking B's question is its partner, taken at 30/45
        option = _rung("KXRKTB-26-BOOM", _EV_B, "Jan 18, 2026", _A_CLOSE,
                       title="Will the rocket explode by Jan 18, 2026?")
        world = _lone_world(_settled("KXRKTB-26-BOOM", _EV_B),
                            _settled(_SAME_EVENT, _EV_B, yes=45.0, cost=13.50, fees=0.60),
                            lookups={"KXRKTB-26-BOOM": option})
        (plan,) = world.plan(monkeypatch, 0.01)
        partner = plan.legs[1]
        assert (partner.ticker, partner.count) == (_SAME_EVENT, 30)
        assert partner.cost_dollars == pytest.approx((13.50 + 0.60) * 30 / 45)
        # Each candidate looked up once over both searches
        assert world.calls["lookup"] == ["KXRKTB-26-BOOM", _SAME_EVENT]

    def test_a_lone_leg_partly_sold_is_judged_with_its_partner_scaled(self, monkeypatch,
                                                                      caplog):
        # B was partly sold after its partner paid out: it holds 86 NO, while
        # its partner settled with 129 YES (and paid $0), so the partner is
        # taken at 86/129 of its cost
        world = _lone_world(_settled(_SAME_EVENT, _EV_B, yes=129.0, cost=38.70, fees=2.58))
        world.positions[_B] = HeldPosition(_B, -86.0, 34.40, 1.45)
        with caplog.at_level(logging.INFO):
            (plan,) = world.plan(monkeypatch, 0.35)
        partner = plan.legs[1]
        assert (partner.ticker, partner.side, partner.count) == (_SAME_EVENT, "yes", 86)
        assert partner.cost_dollars == pytest.approx(27.52)          # $41.28 x 86/129
        assert partner.payout_dollars == 0.0
        assert plan.count == 86
        assert plan.cost_dollars == pytest.approx(63.37)             # $34.40 + $1.45 + $27.52
        # Each check by hand: 86 NO sold at that check's bid, less the fee on
        # it, less the cost (a potential profit of $86 - $63.37 = $22.63)
        assert [fee_leg_exact(86, bid) for bid in (0.85, 0.86, 0.84)] == [0.77, 0.73, 0.81]
        expected = [86 * 0.85 - 0.77 - 63.37,                        # now: $8.96 (40%)
                    86 * 0.86 - 0.73 - 63.37,                        # a day before: $9.86
                    86 * 0.84 - 0.81 - 63.37]                        # two days: $8.06 (36%)
        for (realized, potential), want in zip(plan.profits, expected, strict=True):
            assert realized == pytest.approx(want, abs=1e-9)
            assert potential == pytest.approx(22.63, abs=1e-9)
        assert "(settled no with 129 contracts, paid $0.00), 86 each" in caplog.text
        # 35.6% two days before: kept at a 36% level
        assert world.plan(monkeypatch, 0.36) == []

    def test_the_partner_leg_scales_its_cost_and_payout_to_the_contracts_held(self):
        reads = seller._Reads(MagicMock(), {}, {}, _CK, 0)
        paid = _settled(_A, _EV_A, yes=129.0, cost=38.70, fees=2.58, revenue=129.0,
                        result="yes")
        leg = seller._partner_leg(reads, paid, "yes", 86)
        assert (leg.ticker, leg.side, leg.count, leg.market) == (_A, "yes", 86, None)
        assert leg.cost_dollars == pytest.approx(27.52)
        assert leg.payout_dollars == pytest.approx(86.0)
        assert leg.paid_at == paid.settled_at and leg.partner_fee_multiplier == 1.0
        # A NO partner: its NO cost basis is the one read
        no_side = _settled(_A, _EV_A, yes=0.0, no=129.0, cost=38.70, fees=2.58)
        assert seller._partner_leg(reads, no_side, "no", 86).cost_dollars == pytest.approx(27.52)
        # Settled with exactly the held count: the settlement's own figures, to the bit
        exact = seller._partner_leg(reads, dc_replace(paid, yes_count=86.0), "yes", 86)
        assert exact.cost_dollars == 38.70 + 2.58 and exact.payout_dollars == 129.0

    def test_a_partner_that_sold_some_before_it_paid_out_is_read_by_what_it_held(
            self, monkeypatch, caplog):
        # B holds 128 NO. Its partner's record lists 180 YES and 52 NO bought, so it
        # held 128 YES when it paid out: the same count, found in the first search
        world = _lone_world(_starship())
        world.positions[_B] = HeldPosition(_B, -128.0, 51.20, 2.18)
        with caplog.at_level(logging.INFO):
            (plan,) = world.plan(monkeypatch, 0.69)
        assert world.calls["lookup"] == [_SAME_EVENT]
        partner = plan.legs[1]
        assert (partner.ticker, partner.side, partner.count) == (_SAME_EVENT, "yes", 128)
        # 128 YES at the average cost of the 180 bought, fees included:
        # ($3.47 + $0.2738) x 128 / 180 = $2.662258; it paid $0
        assert partner.cost_dollars == pytest.approx((3.47 + 0.2738) * 128 / 180)
        assert partner.cost_dollars == pytest.approx(2.662258, abs=1e-6)
        assert partner.payout_dollars == 0.0
        cost = 51.20 + 2.18 + (3.47 + 0.2738) * 128 / 180               # $56.042258
        assert plan.count == 128 and plan.cost_dollars == pytest.approx(cost)
        # Each check by hand: 128 NO sold at that check's bid, less the fee on it,
        # less the cost (a potential profit of $128 - $56.04 = $71.96)
        assert [fee_leg_exact(128, bid) for bid in (0.85, 0.86, 0.84)] == [1.15, 1.08, 1.21]
        expected = [128 * 0.85 - 1.15 - cost,                       # now: $51.61 (71.7%)
                    128 * 0.86 - 1.08 - cost,                       # a day before: $52.96
                    128 * 0.84 - 1.21 - cost]                       # two days: $50.27 (69.9%)
        for (realized, potential), want in zip(plan.profits, expected, strict=True):
            assert realized == pytest.approx(want, abs=1e-9)
            assert potential == pytest.approx(128 - cost, abs=1e-9)
        assert "(settled no, paid $0.00), 128 each" in caplog.text
        # 69.9% two days before: kept at a 70% level
        assert world.plan(monkeypatch, 0.70) == []

    def test_a_partner_that_sold_all_it_bought_held_nothing(self, monkeypatch, caplog):
        # 37 YES bought and all 37 sold before the payout (listed as 37 NO bought): it
        # held nothing when it paid out, so it is no market's partner
        world = _lone_world(_starship(yes_count=37.0, no_count=37.0, yes_cost_dollars=11.10,
                                      no_cost_dollars=36.63))
        world.positions[_B] = HeldPosition(_B, -37.0, 14.80, 0.65)
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert ("no paid-out partner: no market it no longer holds was held YES with at "
                "least 37 contracts on its question") in caplog.text
        assert world.calls["lookup"] == [] and world.calls["candles"] == []

    def test_a_two_sided_partner_whose_payout_does_not_match_is_refused(self, monkeypatch,
                                                                         caplog):
        # Settled no, yet $52 paid: 52 NO held at the payout, which the 128 YES its
        # counts say it held cannot explain, so what it held cannot be read
        world = _lone_world(_starship(revenue_dollars=52.0))
        world.positions[_B] = HeldPosition(_B, -128.0, 51.20, 2.18)
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert (f"its partner {_SAME_EVENT} lists contracts bought on both sides (180 YES, "
                "52 NO), and its payout ($52.00) does not match the 128 YES held when it "
                "paid out, so what was held cannot be read") in caplog.text
        # Refused before any earlier day's candle is read
        assert world.calls["candles"] == []

    def test_a_two_sided_partner_whose_held_side_won_is_found(self, monkeypatch):
        # Settled yes and paid $128: $1 for each of the 128 YES it held at the payout
        world = _lone_world(_starship(result="yes", revenue_dollars=128.0))
        world.positions[_B] = HeldPosition(_B, -128.0, 51.20, 2.18)
        (plan,) = world.plan(monkeypatch, 0.01)
        partner = plan.legs[1]
        assert (partner.ticker, partner.side, partner.count) == (_SAME_EVENT, "yes", 128)
        assert partner.cost_dollars == pytest.approx((3.47 + 0.2738) * 128 / 180)
        # $128 x 128 / 128: the whole payout goes with the 128 held here
        assert partner.payout_dollars == 128.0

    def test_a_lone_leg_partly_sold_takes_a_two_sided_partner_in_the_wider_search(
            self, monkeypatch, caplog):
        # B was trimmed to 86 NO; its partner held 128 YES at the payout (180 bought,
        # 52 sold), so no market fits 86 and the search for one settled with more
        # finds it: 86 contracts at the average cost of the 180 bought, and 86/128 of
        # what it paid ($0)
        world = _lone_world(_starship())
        world.positions[_B] = HeldPosition(_B, -86.0, 34.40, 1.45)
        with caplog.at_level(logging.INFO):
            (plan,) = world.plan(monkeypatch, 0.01)
        assert world.calls["lookup"] == [_SAME_EVENT]
        partner = plan.legs[1]
        assert (partner.ticker, partner.side, partner.count) == (_SAME_EVENT, "yes", 86)
        # ($3.47 + $0.2738) x 86 / 180 = $1.788704
        assert partner.cost_dollars == pytest.approx((3.47 + 0.2738) * 86 / 180)
        assert partner.cost_dollars == pytest.approx(1.788704, abs=1e-6)
        assert partner.payout_dollars == 0.0
        assert "(settled no with 128 contracts, paid $0.00), 86 each" in caplog.text
        # It is the wider search that finds it: with no lookups left for that search,
        # it is not found
        monkeypatch.setattr(seller, "SALE_PARTNER_MAX_WIDER_LOOKUPS", 0)
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert ("the limit of 0 lookups for a partner settled with more contracts this run "
                "was reached") in caplog.text

    def test_the_partner_leg_reads_its_cost_on_what_was_bought_and_its_payout_on_what_was_held(
            self):
        reads = seller._Reads(MagicMock(), {}, {}, _CK, 0)
        # The two-sided record settled yes, paying $128 for the 128 YES held: for 86
        # of them, the cost is 86/180 of the YES cost and fees ($1.788704), and the
        # payout 86/128 of $128 ($86)
        won = _starship(result="yes", revenue_dollars=128.0)
        leg = seller._partner_leg(reads, won, "yes", 86)
        assert (leg.ticker, leg.side, leg.count, leg.market) == (_SAME_EVENT, "yes", 86, None)
        assert leg.cost_dollars == pytest.approx((3.47 + 0.2738) * 86 / 180)
        assert leg.payout_dollars == pytest.approx(128.0 * 86 / 128)
        assert leg.payout_dollars == pytest.approx(86.0)
        # What was held at payout: each side's count less the other's, never below 0
        assert seller._settled_count(won, "yes") == 128.0
        assert seller._settled_count(won, "no") == 0.0
        # One side listed: that side's count, as before
        one_sided = _settled(_A, _EV_A, yes=129.0)
        assert seller._settled_count(one_sided, "yes") == 129.0
        assert seller._settled_count(one_sided, "no") == 0.0

    def test_holding_more_than_any_partner_settled_with_has_no_partner(self, monkeypatch,
                                                                       caplog):
        world = _lone_world(_settled(_SAME_EVENT, _EV_B, yes=29.0))
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert ("no paid-out partner: no market it no longer holds was held YES with at "
                "least 30 contracts on its question") in caplog.text

    def test_two_larger_markets_that_could_be_its_partner_are_refused(self, monkeypatch,
                                                                      caplog):
        world = _lone_world(_settled(_SAME_EVENT, _EV_B, yes=45.0),
                            _settled(_SAME_EVENT_2, _EV_B, yes=60.0))
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert (f"more than one settled market could be its paid-out partner ({_SAME_EVENT}, "
                f"{_SAME_EVENT_2})") in caplog.text
        assert world.calls["candles"] == []

    def test_a_partner_on_another_ladder_is_not_its_partner(self, monkeypatch, caplog):
        other = _rung("KXRAIN-26", "KXRAIN", "Jan 20, 2026", _A_CLOSE,
                      title="Will it rain by Jan 20, 2026?")
        world = _lone_world(_settled("KXRAIN-26", "KXRAIN"), lookups={"KXRAIN-26": other})
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert world.calls["lookup"] == ["KXRAIN-26"]
        assert "no paid-out partner" in caplog.text

    def test_a_candidate_that_cannot_be_looked_up_may_be_the_partner(self, monkeypatch,
                                                                     caplog):
        world = _lone_world(_settled(_A, _EV_A))
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert f"settled market {_A} could not be looked up" in caplog.text

    def test_past_the_lookup_limit_the_rest_are_not_sold(self, monkeypatch, caplog):
        monkeypatch.setattr(seller, "SALE_PARTNER_MAX_LOOKUPS", 1)
        rain = _rung("KXRAIN-26", "KXRAIN", "Jan 20, 2026", _A_CLOSE,
                     title="Will it rain by Jan 20, 2026?")
        world = _lone_world(_settled("KXRAIN-26", "KXRAIN"), _settled(_A, _EV_A),
                            lookups={"KXRAIN-26": rain,
                                     _A: _rung(_A, _EV_A, "Jan 20, 2026", _A_CLOSE)})
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        # One lookup, then the limit: the second candidate was never asked about
        assert world.calls["lookup"] == ["KXRAIN-26"]
        assert "the limit of 1 partner lookups this run was reached" in caplog.text

    def test_the_limit_counts_lookups_across_held_markets(self, monkeypatch, caplog):
        # Two lone held markets on two ladders (30 and 20 contracts), each
        # with its partner on another event: with a limit of one lookup, the
        # first in ticker order is sold and the second is not
        monkeypatch.setattr(seller, "SALE_PARTNER_MAX_LOOKUPS", 1)
        world = _lone_world(_settled(_A, _EV_A),
                            lookups={_A: _rung(_A, _EV_A, "Jan 20, 2026", _A_CLOSE)})
        snow = _rung("KXSNOWB-26", "KXSNOWB", "Jan 25, 2026", _B_CLOSE,
                     title="Will it snow by Jan 25, 2026?")
        world.hold(snow, -20.0, 8.0, 0.40)
        world.books["KXSNOWB-26"] = world.books[_B]
        world.settlements.append(_settled("KXSNOWA-26", "KXSNOWA", yes=20.0, cost=6.0))
        world.lookup["KXSNOWA-26"] = _rung("KXSNOWA-26", "KXSNOWA", "Jan 20, 2026", _A_CLOSE,
                                           title="Will it snow by Jan 20, 2026?")
        with caplog.at_level(logging.INFO):
            plans = world.plan(monkeypatch, 0.01)
        assert [plan.legs[0].ticker for plan in plans] == [_B]
        assert world.calls["lookup"] == [_A]
        assert ("Not selling NO KXSNOWB-26 (alone on its ladder): the limit of 1 partner "
                "lookups this run was reached") in caplog.text

    def test_the_search_for_a_larger_partner_leaves_the_same_count_lookups_alone(
            self, monkeypatch, caplog):
        # The orphan, judged first, looks up all 20 larger settled markets and
        # finds no partner; those lookups have an allowance of their own, so
        # B's partner at its own count is still looked up and B is sold
        assert seller.SALE_PARTNER_MAX_WIDER_LOOKUPS == seller.SALE_PARTNER_MAX_LOOKUPS == 20
        world = _orphan_beside_b(20)
        with caplog.at_level(logging.INFO):
            plans = world.plan(monkeypatch, 0.01)
        assert [plan.legs[0].ticker for plan in plans] == [_B]
        assert len(world.calls["lookup"]) == 21
        assert world.calls["lookup"][-1] == _SAME_EVENT
        assert (f"Not selling YES {_ORPHAN} (alone on its ladder): no paid-out partner"
                in caplog.text)

    def test_past_the_wider_lookup_limit_that_market_is_not_sold(self, monkeypatch, caplog):
        # Two lookups allowed for a partner settled with more: the orphan's
        # third candidate is never asked about, and B, judged after it, is
        # still sold with its partner at the same count
        monkeypatch.setattr(seller, "SALE_PARTNER_MAX_WIDER_LOOKUPS", 2)
        world = _orphan_beside_b(3)
        with caplog.at_level(logging.INFO):
            plans = world.plan(monkeypatch, 0.01)
        assert [plan.legs[0].ticker for plan in plans] == [_B]
        assert world.calls["lookup"] == ["KXDECOY00-26", "KXDECOY01-26", _SAME_EVENT]
        assert (f"Not selling YES {_ORPHAN} (alone on its ladder): the limit of 2 lookups "
                "for a partner settled with more contracts this run was reached"
                in caplog.text)

    def test_each_search_counts_its_lookups_apart_and_shares_what_it_found(self,
                                                                           monkeypatch):
        reads = seller._Reads(MagicMock(), {}, {}, _CK, 0)
        monkeypatch.setattr(seller, "market_for_labels",
                            lambda client, ticker, markets, titles: _OWN_EVENT_RUNGS[ticker])
        found, problem = reads.labels(_SAME_EVENT, wider=True)
        assert (found, problem) == (market_ladder_keys(_OWN_EVENT_RUNGS[_SAME_EVENT]), "")
        assert (reads.lookups, reads.wider_lookups) == (0, 1)
        # Found once, kept for both searches: no second lookup
        assert reads.labels(_SAME_EVENT) == (found, "")
        assert (reads.lookups, reads.wider_lookups) == (0, 1)
        reads.labels(_SAME_EVENT_2)
        assert (reads.lookups, reads.wider_lookups) == (1, 1)

    def test_every_lookup_of_one_planner_call_shares_one_memo_of_event_titles(
            self, monkeypatch):
        # Every lookup of one planner call, in either partner search, is
        # handed one memo of each looked-up event's title, which
        # scanner.market_for_labels fills, so two settled markets of one event
        # cost one event request; another planner call starts with an empty
        # memo of its own
        handed: list = []

        def lookup(client, ticker, markets, titles):
            # Each memo handed, and what it held then; then what the real
            # lookup stores in it, the event's title by event ticker
            handed.append((titles, dict(titles)))
            titles[_EV_B] = "Rocket launches"
            return _OWN_EVENT_RUNGS[ticker]

        monkeypatch.setattr(seller, "market_for_labels", lookup)
        reads = seller._Reads(MagicMock(), {}, {}, _CK, 0)
        reads.labels(_SAME_EVENT)
        reads.labels(_SAME_EVENT_2, wider=True)
        (first, held_first), (second, held_second) = handed
        # The second lookup was handed the same memo, holding what the first kept
        assert second is first
        assert (held_first, held_second) == ({}, {_EV_B: "Rocket launches"})
        seller._Reads(MagicMock(), {}, {}, _CK, 0).labels(_SAME_EVENT)
        third, held_third = handed[2]
        assert third is not first and held_third == {}

    def test_unreadable_settlements_sell_no_lone_market_and_warn_once(self, monkeypatch,
                                                                      caplog):
        world = _lone_world()
        world.settlements = None
        snow = _rung("KXSNOWB-26", "KXSNOWB", "Jan 25, 2026", _B_CLOSE,
                     title="Will it snow by Jan 25, 2026?")
        world.hold(snow, -30.0, 12.0, 0.51)
        world.books["KXSNOWB-26"] = world.books[_B]
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert world.calls["settlements"] == 1
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert [r.getMessage() for r in warnings] == [
            "Not selling any held market whose partner has paid out this run: the "
            "account's settlements could not be read"]

    def test_a_settlement_record_left_out_may_be_the_partner(self, monkeypatch, caplog):
        world = _lone_world(_settled(_SAME_EVENT, _EV_B))
        world.unreadable = 1
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert "1 of the account's settlements could not be read" in caplog.text

    def test_only_the_partner_window_of_settlements_is_asked_for(self, monkeypatch):
        # The read asks for the markets that paid out in the last
        # SALE_PARTNER_MAX_AGE_DAYS (a second more, never less), so an
        # unreadable record older than that is never sent and cannot stop
        # the sale; one inside the window still does
        world = _lone_world(_settled(_SAME_EVENT, _EV_B))
        world.unreadable_old = 1
        (plan,) = world.plan(monkeypatch, 0.01)
        assert plan.legs[1].ticker == _SAME_EVENT
        limit = seller.SALE_PARTNER_MAX_AGE_DAYS * _DAY
        assert world.calls["min_ts"] == [_CK - limit - 1]
        assert all(type(ts) is int for ts in world.calls["min_ts"])

    def test_the_age_check_still_applies_to_what_the_window_returns(self, monkeypatch,
                                                                     caplog):
        # The exchange's window reaches a second past the age limit, so a
        # settlement in that second is returned; the seller's own check
        # still leaves it out
        limit = seller.SALE_PARTNER_MAX_AGE_DAYS * _DAY
        world = _lone_world(_settled(_SAME_EVENT, _EV_B,
                                     at=datetime.fromtimestamp(_CK - limit - 1, UTC)))
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert world.calls["min_ts"] == [_CK - limit - 1]
        assert "no paid-out partner" in caplog.text

    def test_a_partner_recorded_as_settling_after_now_is_not_used(self, monkeypatch, caplog):
        world = _lone_world(_settled(_SAME_EVENT, _EV_B,
                                     at=datetime.fromtimestamp(_CK + 60, UTC)))
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert "is recorded as settling after now" in caplog.text


# ─── Which held markets are judged, and what is read ──────────────────────────

class TestPositionsAndReads:
    def test_no_sell_level_reads_nothing(self, monkeypatch):
        world = _exact_pair_world()
        assert world.plan(monkeypatch, None) == []
        assert world.calls == {"book": [], "candles": [], "settlements": 0, "lookup": [],
                               "min_ts": []}

    def test_a_held_market_missing_from_the_market_list_is_not_sold(self, monkeypatch,
                                                                    caplog):
        world = _exact_pair_world()
        del world.markets[_B]
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert f"{_B} is not in this run's market list" in caplog.text
        assert world.calls["book"] == []

    def test_an_unknown_ladder_sells_nothing(self, monkeypatch, caplog):
        world = _exact_pair_world()
        labels = world.labels()
        labels[_B] = frozenset()
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01, labels=labels) == []
        assert f"the ladder of 1 held market(s) is unknown ({_B})" in caplog.text
        assert ("Positions to sell this run: 0 of 0 (2 held market(s) never sold: "
                "1 ladder unknown, 1 not judged)") in caplog.text
        assert world.calls["book"] == []

    def test_three_held_markets_on_one_ladder_are_never_sold(self, monkeypatch, caplog):
        world = _exact_pair_world()
        world.hold(_rung("KXRKTC-26-FEB1", "KXRKTC-26", "Feb 1, 2026",
                         datetime(2026, 2, 1, tzinfo=UTC)), 30.0, 9.0, 0.45)
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert caplog.text.count("other held markets share its ladder") == 3
        assert ("Positions to sell this run: 0 of 0 (3 held market(s) never sold: "
                "3 not one exact pair)") in caplog.text
        assert world.calls["book"] == []

    @pytest.mark.parametrize("position, reason", [
        (HeldPosition("KXLONE", None, 9.0, 0.45), "count unreadable"),
        (HeldPosition("KXLONE", 30.0, None, 0.45), "cost unreadable"),
        (HeldPosition("KXLONE", 30.0, 0.0, 0.45), "cost too small"),
    ])
    def test_a_held_market_held_pairs_leaves_out_says_why(self, monkeypatch, caplog, position,
                                                          reason):
        world = _World()
        world.list(_rung("KXLONE", "KXLONE-EV", "Jan 20, 2026", _A_CLOSE))
        world.positions["KXLONE"] = position
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert f"(1 held market(s) never sold: 1 {reason})" in caplog.text

    def test_a_check_below_the_level_now_reads_no_candle(self, monkeypatch, caplog):
        world = _exact_pair_world()
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.99) == []
        assert world.calls["candles"] == []
        assert "-> keep (now 65%)" in caplog.text
        # A lone held market too: its partner is found (the check now needs
        # its cost and payout, so the settlements are read), then no earlier
        # day's candle is read for either market
        lone = _lone_world(_settled(_SAME_EVENT, _EV_B))
        with caplog.at_level(logging.INFO):
            assert lone.plan(monkeypatch, 0.5) == []
        assert lone.calls["settlements"] == 1 and lone.calls["candles"] == []
        assert lone.calls["lookup"] == [_SAME_EVENT]
        assert (f"NO {_B} with paid-out YES {_SAME_EVENT} (settled no, paid $0.00), 30 each"
                in caplog.text)

    def test_a_lone_market_refused_before_its_partner_reads_no_settlement(
            self, monkeypatch):
        # The days rule, then a book too thin: neither reads the settlements
        world = _lone_world(_settled(_SAME_EVENT, _EV_B))
        assert world.plan(monkeypatch, 0.01, min_days=14) == []
        world.books[_B] = _book("no", ("0.85", "5"))
        assert world.plan(monkeypatch, 0.01) == []
        assert world.calls["settlements"] == 0
        assert world.calls["candles"] == []

    def test_one_check_reads_no_candle(self, monkeypatch):
        monkeypatch.setattr(seller, "TAKE_PROFIT_HOLD_DAYS", 1)
        world = _exact_pair_world()
        (plan,) = world.plan(monkeypatch, 0.01)
        assert len(plan.profits) == 1 and world.calls["candles"] == []

    def test_candles_are_read_once_per_market_over_the_checks_window(self, monkeypatch):
        world = _exact_pair_world()
        world.plan(monkeypatch, 0.01)
        start = _CK - 3 * _DAY - 3600
        assert world.calls["candles"] == [(_A, _EV_A, start, _CK), (_B, _EV_B, start, _CK)]

    @pytest.mark.parametrize("days", [0, 8, True, 2.0, "3", None])
    def test_a_bad_number_of_checks_is_refused(self, monkeypatch, days):
        monkeypatch.setattr(seller, "TAKE_PROFIT_HOLD_DAYS", days)
        with pytest.raises(ValueError, match="TAKE_PROFIT_HOLD_DAYS must be a whole number"):
            _exact_pair_world().plan(monkeypatch, 0.01)

    def test_now_must_carry_a_time_zone(self, monkeypatch):
        with pytest.raises(ValueError, match="timezone-aware"):
            _exact_pair_world().plan(monkeypatch, 0.01, now=_NOW.replace(tzinfo=None))

    def test_a_count_that_is_not_whole_is_not_sold(self, monkeypatch, caplog):
        world = _exact_pair_world()
        world.positions[_A] = HeldPosition(_A, 30.5, 9.15, 0.45)
        world.positions[_B] = HeldPosition(_B, -30.5, 12.2, 0.51)
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert "its count 30.5 is not a whole number of contracts" in caplog.text


class TestLogLines:
    def test_a_sale_names_every_check_and_the_summary_counts_it(self, monkeypatch, caplog):
        world = _exact_pair_world()
        with caplog.at_level(logging.INFO):
            (plan,) = world.plan(monkeypatch, 0.6)
        lines = [r.getMessage() for r in caplog.records]
        assert (f"Take-profit check (sell at 60%): YES {_A} / NO {_B}, 30 each, cost $21.96, "
                "potential profit $8.04, 13 day(s) left; now 65%, 1 day before 65%, "
                "2 days before 61% -> sell") in lines
        assert lines[-1] == "Positions to sell this run: 1 of 1"
        assert plan.title == "Will the rocket launch by Jan 20, 2026?"
        assert plan.level == 0.6 and plan.count == 30 and plan.days_left == 13
        assert [(leg.ticker, leg.side) for leg in plan.legs] == [(_A, "yes"), (_B, "no")]

    def test_a_keep_names_the_checks_read(self, monkeypatch, caplog):
        world = _exact_pair_world()
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.62) == []
        assert ("potential profit $8.04, 13 day(s) left -> keep (now 65%, 1 day before 65%, "
                "2 days before 61%)") in caplog.text

    def test_no_potential_profit_is_kept(self, monkeypatch, caplog):
        world = _exact_pair_world()
        world.positions[_A] = HeldPosition(_A, 30.0, 20.0, 0.45)
        with caplog.at_level(logging.INFO):
            assert world.plan(monkeypatch, 0.01) == []
        assert "potential profit -$2.96" in caplog.text
        assert "-> keep (no potential profit)" in caplog.text


class TestHeldPairsQuietForSelling:
    def test_held_pairs_with_log_off_logs_nothing_and_finds_the_same(self, caplog):
        from kalshi_betting.scanner import held_pairs

        world = _exact_pair_world()
        labels = world.labels()
        with caplog.at_level(logging.DEBUG):
            quiet = held_pairs(world.positions, labels, world.markets, log=False)
            assert caplog.records == []
            assert quiet == held_pairs(world.positions, labels, world.markets)
            # Not vacuous: with log on, the same call logs its lines
            assert caplog.records
            # The unknown-ladder line too
            caplog.clear()
            assert held_pairs(world.positions, {_A: labels[_A]}, world.markets,
                              log=False) == {}
            assert caplog.records == []


# ─── Trimming a held pair to its Kelly size ───────────────────────────────────

# When the standard pair last traded: the previous Monday's run, 7 days before _NOW
_BOUGHT = datetime.fromtimestamp(_FIRST, UTC)
# The oldest fill in the account's list: 30 days back, so the list covers the wait
_LONG_AGO = _NOW - timedelta(days=30)
_PACIFIC = ZoneInfo("America/Los_Angeles")

# The standard time-series pair's quotes at the run, (YES ask, NO ask) per
# market. It holds YES on A (best YES bid 0.42) and NO on B (best NO bid 0.52),
# so one contract pair sells for $0.94 before the fee
_A_NOW = (0.44, 0.58)
_B_NOW = (0.48, 0.53)


def _fills(latest: dict | None = None, oldest: datetime | None = _LONG_AGO) -> FillTimes:
    """The account's fill times, as scanner.get_fill_times returns them."""
    return FillTimes(latest=dict(latest or {}), oldest=oldest)


def _ladder_model(levels) -> depth_model.DepthModel:
    """A depth model whose every bid ladder holds `levels`: (distance below
    the best bid, contracts), each distance one of DEPTH_MODEL_DISTANCES."""
    ladder = [[round(0.50 - distance, 2), contracts] for distance, contracts in levels]
    model = depth_model.fit([{"ticker": "L", "taken_at": "2026-09-28T16:00:00Z",
                              "volume_24h": 400.0, "yes": ladder, "no": ladder}])
    assert model is not None
    return model


class _TrimCase:
    """
    One exact held pair (two markets, YES on one and NO on the other, equal
    counts) built twice: as a backtest trade priced from its candles, and as
    the live account holding it. The live order books' best bids are the
    candles' at the backtest's checkpoint, and both read the same candles.
    The pair was bought, and last traded, at the previous Monday's run.

    Attributes:
        n (int): Contract pairs held.
        trade (BacktestTrade): The pair as the backtest holds it.
        world (_World): The live account and exchange.
        positions_cents (int): What Kalshi values the open positions at, in cents.
    """

    def __init__(self, pair_type: str = "time_series", a_now: tuple = _A_NOW,
                 b_now: tuple = _B_NOW, *, sides: tuple[str, str] | None = None,
                 n: int = 30, a_then: tuple | None = None, b_then: tuple | None = None,
                 model=None, price_a: float = 0.30, price_b: float = 0.40,
                 positions_cents: int = 5_000) -> None:
        self.n = n
        self.positions_cents = positions_cents
        # The side held on each market; the pair type picks the two markets'
        # wording and the backtest trade's type. Only a time-series pair may
        # leave its sides out: YES on the earlier market, NO on the later
        if sides is None:
            assert pair_type == "time_series", "a same-title case names its sides"
            sides = _YES_A_NO_B
        self.side_a, self.side_b = sides
        if pair_type == "time_series":
            market_a = _rung(_A, _EV_A, "Jan 20, 2026", _A_CLOSE)
            market_b = _rung(_B, _EV_B, "Jan 25, 2026", _B_CLOSE)
        else:
            # One question listed on two series, both closing at one moment
            market_a = _rung(_A, _EV_A, "", _B_CLOSE, title="Who wins the game?",
                             subtitle="Team A")
            market_b = _rung(_B, _EV_B, "", _B_CLOSE, title="Who wins the game?",
                             subtitle="Team A")
        candles_a = [_candle(_FIRST, *(a_then or a_now)), _candle(_CK, *a_now)]
        candles_b = [_candle(_FIRST, *(b_then or b_now)), _candle(_CK, *b_now)]
        # The backtest: one trade, each market's quotes from its candles
        quotes_a, _ = backtester._leg_quotes(
            {"ticker": _A, "settlement_ts": "2026-02-20T12:00:00+00:00", "result": "no"},
            candles_a, _START, model)
        quotes_b, _ = backtester._leg_quotes(
            {"ticker": _B, "settlement_ts": "2026-02-25T12:00:00+00:00", "result": "yes"},
            candles_b, _START, model)
        fee_a, fee_b = fee_leg_exact(n, price_a), fee_leg_exact(n, price_b)
        self.trade = backtester.BacktestTrade(
            pair_type=pair_type, ticker_a=_A, ticker_b=_B, title_a="", title_b="",
            category="Other", entry_date=date(2026, 1, 5), exit_date=date(2026, 2, 25),
            entry_pA=price_a, entry_pB=1 - price_b, entry_nA=1 - price_a, entry_nB=price_b,
            n=n, total_cost=n * price_a + n * price_b, fees=fee_a + fee_b,
            outcome_a="no", outcome_b="yes", actual_payoff=0.0, profit=0.0,
            profit_ratio=0.0, monthly_profit_ratio=0.0, kelly_fraction=0.1,
            expected_payoff=0.0, slippage=0.0, holding_days=10, balance_at_entry=10_000.0,
            close_date_a=_A_CLOSE.date(), close_date_b=_B_CLOSE.date(),
            marks=(quotes_a, quotes_b))
        # Live: the same two markets held, with both sides of both books
        self.world = _World()
        signed = {"yes": n, "no": -n}
        self.world.hold(market_a, signed[self.side_a], n * price_a, fee_a)
        self.world.hold(market_b, signed[self.side_b], n * price_b, fee_b)
        for ticker, quotes, held_side, (yes_ask, no_ask) in (
                (_A, quotes_a, self.side_a, a_now), (_B, quotes_b, self.side_b, b_now)):
            # A side's best bid is 1 minus the other side's ask, as a candle shows it
            best = {"yes": round(1.0 - no_ask, 6), "no": round(1.0 - yes_ask, 6)}
            book = {}
            for side in ("yes", "no"):
                fresh = quotes.bid_at_checkpoint(_D, side)
                # Where the backtest has a bid, the book's best bid is that very number
                assert fresh != fresh or fresh == best[side]
                # The side held gets the backtest's modeled bid ladder when it has
                # one, else one deep bid, as the backtest sells
                ladder = quotes.sale_ladder(_D, best[side]) if side == held_side else None
                book[side] = ladder if ladder is not None else [[best[side], 100_000.0]]
            self.world.books[ticker] = book
        self.world.candles = {_A: candles_a, _B: candles_b}
        self.world.fills = _fills({_A: _BOUGHT, _B: _BOUGHT})

    def value(self, value_cents: int) -> float:
        """The portfolio value, in dollars, that plan_trims sizes on for `value_cents` in all."""
        return (value_cents - self.positions_cents) / 100 + self.positions_cents / 100

    def backtest(self, value_cents: int, *, k: float = 0.8, cap: float = 1.0,
                 settings: config.LiveSettings | None = None, category: str | None = None):
        """backtester._kelly_trim's (decision, sale) for the pair at one portfolio value.

        The trim is handed a single-k run's settings at k and cap
        (_trim_settings), or `settings` when given (one holding a
        per-category k table, say), with the trade filed under the Kalshi
        category `category` (BacktestTrade.kalshi_category; None files none).
        """
        trade = self.trade if category is None else dc_replace(self.trade,
                                                                kalshi_category=category)
        return backtester._kelly_trim(
            [trade], _D, self.value(value_cents),
            _trim_settings(k=k, cap=cap) if settings is None else settings, cap)

    def live(self, monkeypatch, value_cents: int, *, k: float = 0.8, cap: float = 1.0,
             min_move: float | None = None, until: int | None = None,
             **kwargs) -> list:
        """seller.plan_trims' plans for the pair at the same portfolio value."""
        return self.world.trims(
            monkeypatch, _trim_settings(k=k, cap=cap, min_move=min_move, until=until),
            cash_cents=value_cents - self.positions_cents,
            positions_value_cents=self.positions_cents, **kwargs)


# Each case: (pair builder, portfolio value in cents, caps). Live and the
# backtest must sell the same number of contract pairs
_TRIM_PARITY_CASES = {
    # Worth $27 of a $100 portfolio under a 10% cap: sold down to the cap
    "a time-series pair past its size cap": (
        lambda: _TrimCase(), 10_000, {"cap": 0.10}),
    # No cap in the way: Kelly's own share of a $50 portfolio is the limit
    "a time-series pair past its Kelly share, under its cap": (
        lambda: _TrimCase(a_now=(0.30, 0.72), b_now=(0.62, 0.40)), 5_000, {}),
    "a time-series pair within its share": (
        lambda: _TrimCase(), 100_000, {}),
    # The default quotes, as in "within its share": one contract pair sells
    # for $0.9055 at the best bids ($0.42 + $0.52, less the $0.0345
    # approximate fee) and pays with chance 1 - 0.8 x 0.045 (its mid spread)
    # = 0.964, so Kelly alone would let it keep (0.964 - 0.9055) / (1 - 0.9055)
    # = 61.9% of the portfolio. The portfolio is $15: $5 of cash and Kalshi's
    # $10 for the open positions, enough to back the $9.05 the 10 pairs fetch.
    # Under the smallest size cap, 5%, the pair may keep $0.75: 0.75 / 0.9055
    # = 0.83 pairs, rounded down to none, so all 10 are sold
    "a time-series pair whose size cap holds less than one pair": (
        lambda: _TrimCase(n=10, positions_cents=1_000), 1_500, {"cap": 0.05}),
    # Market A's YES ask (0.40) sits below its own YES bid (0.45)
    "a crossed book": (
        lambda: _TrimCase(a_now=(0.40, 0.55)), 10_000, {"cap": 0.10}),
    # The bids hold 14 contracts a market, fewer than the 19 the best bids want sold
    "a thin ladder": (
        lambda: _TrimCase(model=_ladder_model(((0.0, 5.0), (0.01, 5.0), (0.02, 4.0)))),
        10_000, {"cap": 0.10}),
    # Five contracts at each best bid, the rest 20c below: the deepest level the
    # backtest models, which live must still sell into
    "a ladder that reaches its last modeled distance": (
        lambda: _TrimCase(b_now=(0.45, 0.56),
                          model=_ladder_model(((0.0, 5.0), (0.20, 100.0)))),
        10_000, {"cap": 0.10}),
    # A YES bid of 1c: a candle's NO ask of 0.99 is no quote, so neither side sees a bid
    "a 1c YES bid on market A": (
        lambda: _TrimCase(a_now=(0.02, 0.99)), 10_000, {"cap": 0.10}),
    "a 1c YES bid on market B": (
        lambda: _TrimCase(b_now=(0.02, 0.99)), 10_000, {"cap": 0.10}),
}

# What each case sells (none, part or all of the pair), so no case passes by
# selling nothing on both paths
_TRIM_PARITY_SELLS = {
    "a time-series pair past its size cap": "part",
    "a time-series pair past its Kelly share, under its cap": "part",
    "a time-series pair within its share": "none",
    "a time-series pair whose size cap holds less than one pair": "all",
    "a crossed book": "none",
    "a thin ladder": "part",
    "a ladder that reaches its last modeled distance": "part",
    "a 1c YES bid on market A": "none",
    "a 1c YES bid on market B": "none",
}

# The standard lone leg's later market at the run, (YES ask, NO ask): a best NO
# bid of 0.85 for the NO held, and a best YES bid of 0.14
_LONE_B_NOW = (0.15, 0.86)


class _LoneTrimCase:
    """
    One lone leg built twice, as _TrimCase builds a pair: YES on the earlier
    market A and NO on the later market B of a time-series pair, bought at the
    previous Monday's run. A paid out $0 ("no") three days before this run; B
    is still open. The backtest holds it as one trade whose A leg has paid
    out. The live account holds B alone, with A among its settlements (found
    by a lookup: it asks B's question) and B's book at the backtest's
    checkpoint bids. B's candles give both paths the same quotes at the
    take-profit rule's earlier checks. Live lists no fill on another market of
    B's ladder: that fill is the one part of the live wait the backtest has no
    twin for.

    Attributes:
        n (int): B's NO contracts, and the YES contracts A paid $0 on.
        trade (BacktestTrade): The position as the backtest holds it.
        world (_World): The live account and exchange.
        positions_cents (int): What Kalshi values the open positions at, in cents.
    """

    def __init__(self, b_now: tuple = _LONE_B_NOW, *, n: int = 30, model=None,
                 price_a: float = 0.30, price_b: float = 0.40,
                 positions_cents: int = 5_000) -> None:
        self.n = n
        self.positions_cents = positions_cents
        market_a = _rung(_A, _EV_A, "Jan 20, 2026", _A_CLOSE)
        market_b = _rung(_B, _EV_B, "Jan 25, 2026", _B_CLOSE)
        settled = datetime.fromtimestamp(_CK - 3 * _DAY, UTC)
        candles_a = [_candle(_FIRST, 0.30, 0.71), _candle(_CK - 4 * _DAY, 0.20, 0.81)]
        candles_b = [_candle(_FIRST, 0.59, 0.41),                  # NO ask 0.41 when bought
                     _candle(_CK - 2 * _DAY - 3600, 0.16, 0.86),   # NO bid 0.84
                     _candle(_CK - _DAY - 1800, 0.14, 0.87),       # NO bid 0.86
                     _candle(_CK, *b_now)]
        # The backtest: one trade, each market's quotes from its candles
        quotes_a, _ = backtester._leg_quotes(
            {"ticker": _A, "settlement_ts": settled.isoformat(), "result": "no"},
            candles_a, _START, model)
        quotes_b, _ = backtester._leg_quotes(
            {"ticker": _B, "settlement_ts": "2026-02-25T12:00:00+00:00", "result": "yes"},
            candles_b, _START, model)
        fee_a, fee_b = fee_leg_exact(n, price_a), fee_leg_exact(n, price_b)
        self.trade = backtester.BacktestTrade(
            pair_type="time_series", ticker_a=_A, ticker_b=_B, title_a="", title_b="",
            category="Other", entry_date=date(2026, 1, 5), exit_date=date(2026, 2, 25),
            entry_pA=price_a, entry_pB=1 - price_b, entry_nA=1 - price_a, entry_nB=price_b,
            n=n, total_cost=n * price_a + n * price_b, fees=fee_a + fee_b,
            outcome_a="no", outcome_b="yes", actual_payoff=0.0, profit=0.0,
            profit_ratio=0.0, monthly_profit_ratio=0.0, kelly_fraction=0.1,
            expected_payoff=0.0, slippage=0.0, holding_days=10, balance_at_entry=10_000.0,
            close_date_a=_A_CLOSE.date(), close_date_b=_B_CLOSE.date(),
            marks=(quotes_a, quotes_b))
        # Live: B held alone, A one of the account's settlements (n YES bought for
        # what the trade's A leg cost, paid $0)
        self.world = _World()
        self.world.hold(market_b, -float(n), n * price_b, fee_b)
        self.world.lookup[_A] = market_a
        self.world.known[_A] = market_a
        self.world.settlements = [Settlement(_A, _EV_A, "no", float(n), 0.0, n * price_a,
                                             0.0, fee_a, 0.0, settled)]
        # Both sides of B's book: a side's best bid is 1 minus the other side's ask
        best = {"yes": round(1.0 - b_now[1], 6), "no": round(1.0 - b_now[0], 6)}
        book = {}
        for side in ("yes", "no"):
            # Where the backtest has a bid, the book's best bid is that very number
            assert quotes_b.bid_at_checkpoint(_D, side) == best[side]
            # The NO held gets the backtest's modeled bid ladder when it has one,
            # else one deep bid, as the backtest sells
            ladder = quotes_b.sale_ladder(_D, best[side]) if side == "no" else None
            book[side] = ladder if ladder is not None else [[best[side], 100_000.0]]
        self.world.books[_B] = book
        self.world.candles = {_A: candles_a, _B: candles_b}
        self.world.fills = _fills({_B: _BOUGHT})

    def value(self, value_cents: int) -> float:
        """The portfolio value, in dollars, that plan_trims sizes on for `value_cents` in all."""
        # Kalshi's $50 for the open positions is more than B fetches at its bids,
        # so live sizes on the cash plus that $50: the whole amount
        return value_cents / 100

    def backtest(self, value_cents: int, *, k: float = 0.8, cap: float = 1.0,
                 settings: config.LiveSettings | None = None, category: str | None = None):
        """backtester._kelly_trim's (decision, sale) for the lone leg at one portfolio value.

        Handed the same settings as _TrimCase.backtest: a single-k run's at k
        and cap, or `settings`, the trade filed under `category` (market A's,
        the paid-out partner's).
        """
        trade = self.trade if category is None else dc_replace(self.trade,
                                                                kalshi_category=category)
        return backtester._kelly_trim(
            [trade], _D, self.value(value_cents),
            _trim_settings(k=k, cap=cap) if settings is None else settings, cap)

    def live(self, monkeypatch, value_cents: int, *, k: float = 0.8, cap: float = 1.0,
             min_move: float | None = None) -> list:
        """seller.plan_trims' plans for the lone leg at the same portfolio value."""
        return self.world.trims(
            monkeypatch, _trim_settings(k=k, cap=cap, min_move=min_move),
            cash_cents=value_cents - self.positions_cents,
            positions_value_cents=self.positions_cents)


# Each case: (lone leg builder, portfolio value in cents, caps, what is sold:
# none or part of it). Live and the backtest must sell the same number of contracts
_LONE_TRIM_PARITY_CASES = {
    # B's 30 NO, worth $25 of a $100 portfolio, under a 10% cap: sold down to the cap
    "a lone leg past its size cap": (lambda: _LoneTrimCase(), 10_000, {"cap": 0.10}, "part"),
    # No cap in the way: Kelly's own share of a $50 portfolio is the limit
    "a lone leg past its Kelly share, under its cap": (
        lambda: _LoneTrimCase(b_now=(0.30, 0.72)), 5_000, {}, "part"),
    "a lone leg within its share": (lambda: _LoneTrimCase(), 100_000, {}, "none"),
    # B's NO bids on the backtest's modeled ladder, every level within 5c of the best
    "a lone leg on a modeled ladder": (
        lambda: _LoneTrimCase(model=_ladder_model(((0.0, 5.0), (0.02, 5.0), (0.05, 100.0)))),
        10_000, {"cap": 0.10}, "part"),
}


def _trim_k_table() -> config.KTable:
    """
    The per-category k table the trim cases read: 12 candidates make a cell's own k.

    Politics measured its own k in the two lowest bands of mid spread (0.9
    below 0.2, 0.95 from 0.2 to 0.4). Sports holds too few candidates in
    every band, so it reads each band's own k (0.62 below 0.2, 0.8 from 0.2
    to 0.4, 0.7 above), and Economics has no row at all, so it reads the
    same band k's. The whole table measured 0.7.

    Returns:
        config.KTable: The table.
    """
    def own(count: int, k: float) -> config.KCell:
        """
        A cell that uses its own k, measured on `count` candidates.

        Args:
            count (int): How many candidates it measured.
            k (float): Their k.

        Returns:
            config.KCell: The cell.
        """
        return config.KCell(count=count, measured=k, k=k, source="own")

    bands = (own(100, 0.62), own(100, 0.8), own(100, 0.7), own(100, 0.7), own(100, 0.7))

    def few(band: int) -> config.KCell:
        """
        A cell of 5 candidates, too few, so it holds its band's k.

        Args:
            band (int): The band's index, 0 for the lowest mid spreads.

        Returns:
            config.KCell: The cell.
        """
        return config.KCell(count=5, measured=0.3, k=bands[band].k, source="band")

    return config.KTable(
        cells=(("Politics", (own(40, 0.9), own(40, 0.95), few(2), few(3), few(4))),
               ("Sports", tuple(few(band) for band in range(config.CATEGORY_K_BAND_COUNT)))),
        bands=bands, overall=own(500, 0.7), min_count=12.0, built_from="the trim cases' table")


def _k_table_trim_settings(*, cap: float = 1.0, run_k: float = 0.5,
                           until: int | None = None) -> config.LiveSettings:
    """
    The run's settings with per-category k on (_trim_k_table) and rebalancing on.

    The nine toggles per-category k holds fixed (config.CATEGORY_K_FIXED_TOGGLES)
    are at their fixed values, so there is no minimum price move. The run's
    own k beside the table is run_k, which a trim never reads while the table
    is on: at 0.5 none of the table cases would sell anything.

    Args:
        cap (float): The size cap, as a fraction of the portfolio value.
        run_k (float): The run's own k, in [0, 1].
        until (int | None): "Rebalance until" days before maturity; None is maturity.

    Returns:
        config.LiveSettings: The settings.
    """
    return dc_replace(config.live_settings(), **config.CATEGORY_K_FIXED_TOGGLES,
                      category_k=_trim_k_table(), rebalance=True,
                      rebalance_min_days_to_maturity=until, interval_discount=run_k,
                      size_cap=cap)


def _listing(series_a: str | None, series_b: str | None) -> dict:
    """
    Kalshi's /series listing as load_series_categories gives it, for the rocket ladder.

    Args:
        series_a (str | None): The category market A's series (KXRKTA) is
            listed under; None leaves that series out.
        series_b (str | None): The same for market B's series (KXRKTB).

    Returns:
        dict: Series ticker -> (category, tags).
    """
    return {series: (category, ()) for series, category in (
        (series_ticker(_EV_A), series_a), (series_ticker(_EV_B), series_b))
        if category is not None}


# Each case with per-category k on: (builder of the position, portfolio value in
# cents, the categories markets A and B are listed under, the category and
# source its k is read by, what is sold). Each position is held past its Kelly
# share under a 100% cap, at quotes whose mid spread falls in the band of 0.2
# to 0.4 (0.32 for the pair, 0.29 for the lone leg), so its count follows its
# k: at the run's own k of 0.5 none would sell, and a planner that filed the
# position by market B would read the other category's k
_TABLE_TRIM_PARITY_CASES = {
    "a pair whose category has its own k there": (
        lambda: _TrimCase(a_now=(0.30, 0.72), b_now=(0.62, 0.40)), 5_000,
        ("Politics", "Sports"), "Politics", "the cell's own k", 16),
    "a pair whose category holds too few candidates there": (
        lambda: _TrimCase(a_now=(0.30, 0.72), b_now=(0.62, 0.40)), 5_000,
        ("Sports", "Politics"), "Sports", "the band's k, as the cell holds too few candidates",
        6),
    "a pair whose category the table has no row for": (
        lambda: _TrimCase(a_now=(0.30, 0.72), b_now=(0.62, 0.40)), 5_000,
        ("Economics", "Politics"), "Economics",
        "the band's k, as the table has no row for this category", 6),
    # A lone leg is filed by its paid-out partner, the earlier market A
    "a lone leg whose partner's category has its own k there": (
        lambda: _LoneTrimCase(b_now=(0.30, 0.72)), 5_000, ("Politics", "Sports"), "Politics",
        "the cell's own k", 21),
    "a lone leg whose partner's category holds too few candidates there": (
        lambda: _LoneTrimCase(b_now=(0.30, 0.72)), 5_000, ("Sports", "Politics"), "Sports",
        "the band's k, as the cell holds too few candidates", 11),
}


def _quotes_of(case: _TrimCase | _LoneTrimCase) -> tuple:
    """
    The four asks a live trim reads the case's k at: (YES ask, NO ask) of A, then of B.

    Each is 1 minus the other side's best bid in the live books, as
    seller._trim_one reads them. A lone leg's paid-out partner A reads as
    its settlement price: a YES bid of 0 and a NO bid of 1.

    Args:
        case (_TrimCase | _LoneTrimCase): The position.

    Returns:
        tuple: (yes_ask_a, no_ask_a, yes_ask_b, no_ask_b), in dollars.
    """
    if isinstance(case, _LoneTrimCase):
        bids_a = {"yes": 0.0, "no": 1.0}
    else:
        bids_a = {side: case.world.books[_A][side][0][0] for side in ("yes", "no")}
    bids_b = {side: case.world.books[_B][side][0][0] for side in ("yes", "no")}
    return (1.0 - bids_a["no"], 1.0 - bids_a["yes"], 1.0 - bids_b["no"], 1.0 - bids_b["yes"])


class TestTrimParityWithTheBacktest:
    """seller.plan_trims sells the count backtester._kelly_trim sells of the same
    pair, or the same lone leg, at the same quotes, portfolio value, k and caps,
    and values the sale alike."""

    @pytest.mark.parametrize("name", list(_TRIM_PARITY_CASES))
    def test_the_same_count_and_the_same_sale(self, monkeypatch, name):
        build, value_cents, caps = _TRIM_PARITY_CASES[name]
        case = build()
        decision, sale = case.backtest(value_cents, **caps)
        plans = case.live(monkeypatch, value_cents, **caps)
        assert [plan.count for plan in plans] == ([decision.sell] if decision.sell else [])
        expected = {"none": 0, "all": case.n}.get(_TRIM_PARITY_SELLS[name])
        if expected is None:
            assert 0 < decision.sell < case.n, name
        else:
            assert decision.sell == expected, name
        if not decision.sell:
            return
        (plan,) = plans
        assert plan.kind == config.SALE_KIND_KELLY_TRIM and plan.level is None
        # Each leg's count is the part sold; its `held` is what the account holds
        assert [(leg.count, leg.held) for leg in plan.legs] == [(decision.sell, case.n)] * 2
        # The backtest's own valuation of selling that many
        sold, per_trade = sale
        assert sold == [decision.sell]
        ((sale_value, _fees, (price_a, price_b)),) = per_trade
        _, value, cost, potential = backtester._position_sale_value(
            [case.trade], _D, sold=[decision.sell])
        assert plan.proceeds_dollars == pytest.approx(sale_value, abs=1e-9)
        assert plan.proceeds_dollars == pytest.approx(value, abs=1e-9)
        assert plan.cost_dollars == pytest.approx(cost, abs=1e-9)
        assert plan.profits == ((pytest.approx(value - cost, abs=1e-9),
                                 pytest.approx(potential - cost, abs=1e-9)),)
        assert plan.walked[_A][0] == pytest.approx(price_a, abs=1e-12)
        assert plan.walked[_B][0] == pytest.approx(price_b, abs=1e-12)

    def test_a_thin_ladder_sells_fewer_than_the_best_bids_want(self, monkeypatch):
        # With deep bids the same pair sells 19; the thin ladder's 14 contracts a
        # market hold it to 14
        _, value_cents, caps = _TRIM_PARITY_CASES["a thin ladder"]
        deep = _TrimCase().backtest(value_cents, **caps)[0].sell
        thin_case = _TRIM_PARITY_CASES["a thin ladder"][0]()
        thin = thin_case.backtest(value_cents, **caps)[0].sell
        assert (deep, thin) == (19, 14)
        (plan,) = thin_case.live(monkeypatch, value_cents, **caps)
        assert plan.count == 14
        # The walk reached the ladder's third level on both markets
        assert plan.walked[_A][1] == pytest.approx(0.40) and plan.walked[_B][1] == pytest.approx(0.50)
        assert plan.walked[_A][0] < 0.42 and plan.walked[_B][0] < 0.52

    def test_the_deepest_level_the_backtest_models_is_walked_live(self, monkeypatch):
        # Each side's second level sits exactly 20c below its best bid. In floats
        # 0.55 - 0.20 is a hair above 0.35, so the live cut needs its float-noise
        # allowance to keep B's level: 15 sold, as in the backtest, not 5
        build, value_cents, caps = _TRIM_PARITY_CASES[
            "a ladder that reaches its last modeled distance"]
        case = build()
        assert case.world.books[_A]["yes"] == [[0.42, 5.0], [0.22, 100.0]]
        assert case.world.books[_B]["no"] == [[0.55, 5.0], [0.35, 100.0]]
        assert 0.55 - seller.KELLY_TRIM_MAX_BID_DROP > 0.35
        (plan,) = case.live(monkeypatch, value_cents, **caps)
        assert plan.count == case.backtest(value_cents, **caps)[0].sell == 15
        assert plan.walked[_A][1] == pytest.approx(0.22)
        assert plan.walked[_B][1] == pytest.approx(0.35)
        assert plan.ladders == {_A: [[0.42, 5.0], [0.22, 100.0]],
                                _B: [[0.55, 5.0], [0.35, 100.0]]}

    @pytest.mark.parametrize("ticker, side, book, sells, lowest", [
        # One contract at the best bid, then nothing until a stub bid far below
        (_A, "yes", [[0.42, 1.0], [0.02, 100_000.0]], 1, 0.42),
        (_A, "yes", [[0.42, 5.0], [0.10, 100_000.0]], 5, 0.42),
        # A bid exactly the reach below the best bid is still walked; a cent lower is not
        (_A, "yes", [[0.42, 1.0], [0.22, 100_000.0]], 17, 0.22),
        (_A, "yes", [[0.42, 1.0], [0.21, 100_000.0]], 1, 0.42),
        (_B, "no", [[0.52, 1.0], [0.32, 100_000.0]], 17, 0.32),
        (_B, "no", [[0.52, 1.0], [0.31, 100_000.0]], 1, 0.52),
    ])
    def test_a_trim_does_not_sell_into_a_gap_under_the_best_bid(
            self, monkeypatch, ticker, side, book, sells, lowest):
        # The backtest's modeled ladder ends 20c below the best bid. Live leaves
        # out bids further down and sells only what the bids within reach hold
        # (the best bids alone would sell 19)
        assert seller.KELLY_TRIM_MAX_BID_DROP == config.DEPTH_MODEL_DISTANCES[-1] == 0.20
        case = _TrimCase()
        case.world.books[ticker][side] = book
        (plan,) = case.live(monkeypatch, 10_000, cap=0.10)
        assert plan.count == sells
        assert [leg.count for leg in plan.legs] == [sells, sells]
        assert plan.walked[ticker][1] == pytest.approx(lowest)
        # The ladder the trader prices the second order on ends there too
        assert min(price for price, _size in plan.ladders[ticker]) == pytest.approx(lowest)
        assert all(price >= 0.42 - 0.20 - 1e-9 for price, _size in plan.ladders[_A])
        # The other market sells at its one deep best bid
        other = _B if ticker == _A else _A
        assert plan.walked[other][0] == plan.walked[other][1]

    def test_the_reach_under_the_best_bid_is_sellers_own_binding(self, monkeypatch):
        # Widened to 40c, the reach takes in the stub bid at 2c and 12 pairs are
        # sold into it: the sale the 20c reach exists to stop
        case = _TrimCase()
        case.world.books[_A]["yes"] = [[0.42, 1.0], [0.02, 100_000.0]]
        monkeypatch.setattr(seller, "KELLY_TRIM_MAX_BID_DROP", 0.40)
        (plan,) = case.live(monkeypatch, 10_000, cap=0.10)
        assert plan.count == 12 and plan.walked[_A][1] == pytest.approx(0.02)
        # A reach of 0 sells only at the best bid's own price
        monkeypatch.setattr(seller, "KELLY_TRIM_MAX_BID_DROP", 0)
        (plan,) = case.live(monkeypatch, 10_000, cap=0.10)
        assert plan.count == 1 and plan.ladders[_A] == [[0.42, 1.0]]
        # A value that is no distance stops the plan, before any order exists
        monkeypatch.setattr(seller, "KELLY_TRIM_MAX_BID_DROP", None)
        with pytest.raises(ValueError, match="KELLY_TRIM_MAX_BID_DROP"):
            case.live(monkeypatch, 10_000, cap=0.10)

    def test_the_live_price_move_is_the_backtests(self, monkeypatch):
        # The pair's total price (YES ask on A plus NO ask on B) was 0.77 when
        # bought and is 0.97 now. The backtest reads both from candles; live
        # reads "then" from the candle at the last fill and "now" from the books
        case = _TrimCase(a_then=(0.34, 0.68), b_then=(0.58, 0.43))
        expected = backtester._price_move([case.trade], _D, {})
        assert expected == pytest.approx(0.20, abs=1e-9)
        measured = []
        real = seller.pair_price_move

        def spy(then, now):
            measured.append(real(then, now))
            return measured[-1]

        monkeypatch.setattr(seller, "pair_price_move", spy)
        # A 20c rise meets a 20c minimum, on both paths
        assert config.price_move_reached(expected, 0.20)
        (plan,) = case.live(monkeypatch, 10_000, cap=0.10, min_move=0.20)
        assert measured == [pytest.approx(expected, abs=1e-9)]
        assert plan.count == case.backtest(10_000, cap=0.10)[0].sell == 19
        # ... and falls short of a 25c one, on both paths
        assert not config.price_move_reached(expected, 0.25)
        assert case.live(monkeypatch, 10_000, cap=0.10, min_move=0.25) == []
        # Each market's price then comes from its candles over the week before the last fill
        week = config.PRICE_THEN_MAX_AGE_DAYS * _DAY
        assert case.world.calls["candles"][:2] == [
            (_A, _EV_A, _FIRST - week - 3600, _FIRST), (_B, _EV_B, _FIRST - week - 3600, _FIRST)]

    @pytest.mark.parametrize("name", list(_LONE_TRIM_PARITY_CASES))
    def test_a_lone_leg_sells_the_same_count_and_the_same_sale(self, monkeypatch, name):
        build, value_cents, caps, sells = _LONE_TRIM_PARITY_CASES[name]
        case = build()
        # The backtest reads it as a lone leg: A paid $0 on the YES held, B is open
        assert backtester._lone_leg(case.trade, _D) is True
        # B's NO bids all sit within the live reach under the best bid, so the
        # live cut leaves the book whole and both paths walk the same bids
        best = case.world.books[_B]["no"][0][0]
        assert all(best - price <= seller.KELLY_TRIM_MAX_BID_DROP
                   for price, _contracts in case.world.books[_B]["no"])
        decision, sale = case.backtest(value_cents, **caps)
        plans = case.live(monkeypatch, value_cents, **caps)
        assert [plan.count for plan in plans] == ([decision.sell] if decision.sell else [])
        if sells == "none":
            assert decision.sell == 0
            return
        assert 0 < decision.sell < case.n, name
        (plan,) = plans
        assert plan.kind == config.SALE_KIND_KELLY_TRIM and plan.level is None
        # B sells the count of the n held; the paid-out partner A goes with them
        held, partner = plan.legs
        assert (held.ticker, held.side, held.count, held.held) == (
            _B, "no", decision.sell, case.n)
        assert (partner.ticker, partner.side, partner.count, partner.market) == (
            _A, "yes", decision.sell, None)
        assert partner.payout_dollars == 0.0
        # The backtest's own valuation of selling that many: B alone sells, and A
        # (no sale price) adds its $0 payout
        sold, per_trade = sale
        assert sold == [decision.sell]
        ((sale_value, _fees, (price_a, price_b)),) = per_trade
        assert price_a is None
        _, value, cost, potential = backtester._position_sale_value(
            [case.trade], _D, sold=[decision.sell])
        assert plan.proceeds_dollars == pytest.approx(sale_value, abs=1e-9)
        assert plan.proceeds_dollars == pytest.approx(value, abs=1e-9)
        assert plan.cost_dollars == pytest.approx(cost, abs=1e-9)
        assert plan.profits == ((pytest.approx(value - cost, abs=1e-9),
                                 pytest.approx(potential - cost, abs=1e-9)),)
        assert list(plan.walked) == [_B]
        assert plan.walked[_B][0] == pytest.approx(price_b, abs=1e-12)

    def test_the_lone_leg_cases_are_what_they_say(self, monkeypatch):
        # The counts by hand. B's NO bid 0.85 and YES bid 0.14; A reads as its
        # settlement price (a YES bid of 0, a NO bid of 1), so its midpoint is 0:
        #  - B pays with chance 1 - 0.8 x (0.145 - 0) = 88.4%
        #  - one contract sells for 0.85 less the fee 0.07 x 0.85 x 0.15: $0.841075
        #  - Kelly's hold share (0.884 - 0.841075) / (1 - 0.841075) = 27.0% is above
        #    the 10% cap, so of a $100 portfolio B may keep $10: 11.89 contracts, so
        #    11 kept and 19 sold; 19 sell for 19 x 0.85 less a $0.17 fee, $15.98, or
        #    $0.841053 a contract, at which it may still keep only 11
        case = _LoneTrimCase()
        (plan,) = case.live(monkeypatch, 10_000, cap=0.10)
        assert plan.count == case.backtest(10_000, cap=0.10)[0].sell == 19
        assert plan.proceeds_dollars == pytest.approx(19 * 0.85 - 0.17, abs=1e-12)
        # The modeled ladder holds 5 contracts at 0.85, 5 at 0.83 and 100 at 0.80,
        # and both paths walk down to 0.80
        build, value_cents, caps, _sells = _LONE_TRIM_PARITY_CASES[
            "a lone leg on a modeled ladder"]
        laddered = build()
        assert laddered.world.books[_B]["no"] == [[0.85, 5.0], [0.83, 5.0], [0.8, 100.0]]
        (plan,) = laddered.live(monkeypatch, value_cents, **caps)
        assert plan.walked[_B][1] == pytest.approx(0.80)
        assert plan.count == laddered.backtest(value_cents, **caps)[0].sell

    def test_a_lone_legs_live_price_move_is_the_backtests(self, monkeypatch):
        # B's NO ask was 0.41 when bought and is 0.86 now. A has paid out, so it
        # counts 0 then and now on both paths: the move is B's own, +45c
        case = _LoneTrimCase()
        expected = backtester._price_move([case.trade], _D, {})
        assert expected == pytest.approx(0.45, abs=1e-9)
        measured = []
        real = seller.pair_price_move

        def spy(then, now):
            measured.append((then, now, real(then, now)))
            return measured[-1][2]

        monkeypatch.setattr(seller, "pair_price_move", spy)
        # A 45c move meets a 45c minimum, on both paths
        assert config.price_move_reached(expected, 0.45)
        (plan,) = case.live(monkeypatch, 10_000, cap=0.10, min_move=0.45)
        assert measured == [(pytest.approx(0.41), pytest.approx(0.86),
                             pytest.approx(expected, abs=1e-9))]
        assert plan.count == case.backtest(10_000, cap=0.10)[0].sell == 19
        # ... and falls short of a 50c one, on both paths
        assert not config.price_move_reached(expected, 0.50)
        assert case.live(monkeypatch, 10_000, cap=0.10, min_move=0.50) == []
        # Only B's price then is read from candles: A sells nothing
        assert {ticker for ticker, *_ in case.world.calls["candles"]} == {_B}

    def test_after_a_lone_trim_what_is_left_is_valued_alike(self, monkeypatch):
        # The trim sells 19 of B's 30 NO. The backtest's walk splits its trade and
        # keeps 11; live, B then holds 11, its cost and fees in the same share (the
        # account as the backtest's split keeps it; Kalshi itself keeps the sold
        # contracts' fees in what it lists as paid), and its partner A, which
        # settled with 30, is found in the wider search and scaled to 11/30
        case = _LoneTrimCase()
        decision, _sale = case.backtest(10_000, cap=0.10)
        (trim,) = case.live(monkeypatch, 10_000, cap=0.10)
        sold = trim.count
        assert sold == decision.sell == 19
        backtester._split_trade(case.trade, sold)
        left = case.n - sold
        held = case.world.positions[_B]
        case.world.positions[_B] = HeldPosition(
            _B, -float(left), held.exposure_dollars * left / case.n,
            held.fees_dollars * left / case.n)
        # The backtest's take-profit value of what is left, now and at each check
        _per_trade, value, cost, potential = backtester._position_sale_value([case.trade], _D)
        sale, profits = backtester._hold_readings([case.trade], _D,
                                                  backtester._resolve_hold_days())
        assert tuple(sale[1:]) == (value, cost, potential)
        (plan,) = case.world.plan(monkeypatch, 0.01)
        assert plan.count == left
        held_leg, partner = plan.legs
        assert (held_leg.ticker, held_leg.count, partner.ticker, partner.count) == (
            _B, left, _A, left)
        assert partner.cost_dollars == pytest.approx(
            (case.n * 0.30 + fee_leg_exact(case.n, 0.30)) * left / case.n, abs=1e-12)
        assert partner.payout_dollars == 0.0
        assert plan.cost_dollars == pytest.approx(cost, abs=1e-9)
        assert plan.proceeds_dollars == pytest.approx(value, abs=1e-9)
        assert plan.profits[0] == (pytest.approx(value - cost, abs=1e-9),
                                   pytest.approx(potential - cost, abs=1e-9))
        for (live_realized, live_potential), (realized, potential_profit) in zip(
                plan.profits, profits, strict=True):
            assert live_realized == pytest.approx(realized, abs=1e-9)
            assert live_potential == pytest.approx(potential_profit, abs=1e-9)
        # The same verdict at the highest 1% level the backtest sells at, and the next
        levels = [round(step / 100, 2) for step in range(1, 101)]
        top = max(level for level in levels
                  if backtester._reached_every_day(level, profits))
        assert case.world.plan(monkeypatch, top)
        assert top < 1.0 and not case.world.plan(monkeypatch, round(top + 0.01, 2))

    @pytest.mark.parametrize("name", list(_TABLE_TRIM_PARITY_CASES))
    def test_with_per_category_k_on_it_sells_what_the_backtest_sells_at_the_cells_k(
            self, monkeypatch, name):
        build, value_cents, (category_a, category_b), category, source, sells = (
            _TABLE_TRIM_PARITY_CASES[name])
        case = build()
        settings = _k_table_trim_settings()
        # The k the rule gives the position's category in the band of its mid spread
        mid_spread = config.time_series_mid_spread(*_quotes_of(case))
        assert config.category_k_band(mid_spread) == 1
        k = config.pair_interval_discount(settings, category, mid_spread, gap_days=None)
        assert config.pair_k_text(settings, category, mid_spread, gap_days=None) == (
            f"k {k:.2f} ({category!r} in band 0.2-0.4: {source})")
        # The backtest files the trade as its simulation files a record: by
        # market A's event ticker in the same listing (_record_category)
        listing = _listing(category_a, category_b)
        assert historical.listed_category(_EV_A, listing) == category
        # Handed the run's settings with the table in them, the backtest's
        # trim reads the cell's k, and sells what a single-k trim at that k sells
        decision, sale = case.backtest(value_cents, settings=settings, category=category)
        assert decision.sell == sells
        assert case.backtest(value_cents, k=k, cap=1.0) == (decision, sale)
        plans = case.world.trims(monkeypatch, settings,
                                 cash_cents=value_cents - case.positions_cents,
                                 positions_value_cents=case.positions_cents,
                                 series_categories=listing)
        assert [plan.count for plan in plans] == [sells]
        (plan,) = plans
        sold, ((sale_value, _fees, _prices),) = sale
        assert sold == [sells]
        assert plan.proceeds_dollars == pytest.approx(sale_value, abs=1e-9)
        # The run's own k, and market B's category's k, sell another count:
        # the live count is the cell's, filed by market A. Filed by market B,
        # the table's trim reads market B's category's k
        assert case.backtest(value_cents, k=settings.interval_discount, cap=1.0)[0].sell != sells
        k_b = config.pair_interval_discount(settings, category_b, mid_spread, gap_days=None)
        by_b = case.backtest(value_cents, settings=settings, category=category_b)[0].sell
        assert by_b == case.backtest(value_cents, k=k_b, cap=1.0)[0].sell != sells
        # A trade with no category reads no k from the table: nothing is sold
        assert case.backtest(value_cents, settings=settings) == (backtester._NO_TRIM, None)


# ─── Trims with per-category k on ─────────────────────────────────────────────

class TestTrimsWithPerCategoryK:
    """With per-category k on, seller.plan_trims files each held pair by its
    earlier market's series in Kalshi's /series listing (historical.listed_category;
    a lone leg by its paid-out partner, which is that earlier market) and
    trims it at its cell's k (config.held_pair_kelly_prob). A pair whose
    series the listing lacks is not trimmed, and a run whose listing could
    not be read trims nothing; neither touches the take-profit sales
    (plan_sales reads no listing). The check line names the k and its source
    in config.pair_k_text's words."""

    def test_the_check_line_names_the_k_and_its_source(self, monkeypatch, caplog):
        # The standard pair's mid spread is 0.045, in the lowest band, where
        # Politics measured its own k of 0.9. The same trim at the one k 0.9,
        # with the mode off, logs the very same line without the k's words
        settings = _k_table_trim_settings(cap=0.10)
        quotes = _quotes_of(_TrimCase())
        assert config.time_series_mid_spread(*quotes) == pytest.approx(0.045)

        def check_line(settings, listing) -> tuple[list, str]:
            """The plans and the one "Kelly trim check" line of a run of the standard case."""
            caplog.clear()
            with caplog.at_level(logging.INFO):
                plans = _TrimCase().world.trims(monkeypatch, settings, cash_cents=5_000,
                                                positions_value_cents=5_000,
                                                series_categories=listing)
            (line,) = [r.getMessage() for r in caplog.records
                       if r.getMessage().startswith("Kelly trim check: ")]
            return plans, line

        on_plans, on_line = check_line(settings, _listing("Politics", "Sports"))
        off_plans, off_line = check_line(_trim_settings(k=0.9, cap=0.10), None)
        # The win chance is 1 - 0.9 x 0.045, on both
        win = config.held_pair_kelly_prob("time_series", *quotes, settings=settings,
                                          category="Politics", model_p=None, gap_days=None)
        assert win == pytest.approx(0.9595)
        pays = f"pays {win:.1%}, "
        assert off_line.count(pays) == 1
        named = " at k 0.90 ('Politics' in band 0-0.2: the cell's own k)"
        assert on_line == off_line.replace(pays, f"pays {win:.1%}{named}, ")
        assert on_line.endswith("may keep 10.0% of $100.00 -> sell 19")
        assert [p.count for p in on_plans] == [p.count for p in off_plans] == [19]

    def test_a_pair_whose_series_is_not_listed_is_not_trimmed(self, monkeypatch, caplog):
        # Market B's series is listed, market A's is not: the pair is filed by
        # A, so it has no category, so no k to be trimmed at
        case = _TrimCase()
        with caplog.at_level(logging.INFO):
            plans = case.world.trims(monkeypatch, _k_table_trim_settings(cap=0.10),
                                     series_categories=_listing(None, "Politics"))
        assert plans == []
        lines = [r.getMessage() for r in caplog.records]
        assert f"Not trimming {_PAIR_TEXT}: the series of {_A} is not in Kalshi's category " \
               "listing, so with per-category k on it has no k to be trimmed at" in lines
        assert not [line for line in lines if line.startswith("Kelly trim check: ")]
        assert lines[-1] == "Pairs to trim this run: 0 of 1"
        # Listed, the same pair is trimmed
        assert [p.count for p in _TrimCase().world.trims(
            monkeypatch, _k_table_trim_settings(cap=0.10),
            series_categories=_listing("Politics", None))] == [19]

    def test_a_lone_leg_is_filed_by_its_paid_out_partner(self, monkeypatch, caplog):
        # B is held alone; its partner A paid out $0. A's series filed alone
        # trims the leg at A's category's k; B's series filed alone leaves it
        settings = _k_table_trim_settings(cap=0.10)
        case = _LoneTrimCase()
        with caplog.at_level(logging.INFO):
            plans = case.world.trims(monkeypatch, settings,
                                     series_categories=_listing("Politics", None))
        assert [p.count for p in plans] == [19]
        (check,) = [r.getMessage() for r in caplog.records
                    if r.getMessage().startswith("Kelly trim check: ")]
        assert " at k 0.90 ('Politics' in band 0-0.2: the cell's own k), " in check
        caplog.clear()
        with caplog.at_level(logging.INFO):
            plans = _LoneTrimCase().world.trims(monkeypatch, settings,
                                                series_categories=_listing(None, "Politics"))
        assert plans == []
        assert (f"Not trimming NO {_B} (alone: YES {_A} paid out $0): the series of {_A} "
                "is not in Kalshi's category listing, so with per-category k on it has no k "
                "to be trimmed at") in [r.getMessage() for r in caplog.records]

    @pytest.mark.parametrize("listing", [None, {}])
    def test_with_no_listing_nothing_is_trimmed_and_the_sale_planner_takes_none(
            self, monkeypatch, caplog, listing):
        # The run could not read Kalshi's listing: no held position has a
        # category, so none is trimmed, and nothing is read for it. The lone
        # leg here is past its 10% cap: listed, 19 of its 30 would be sold
        case = _LoneTrimCase()
        with caplog.at_level(logging.INFO):
            plans = case.world.trims(monkeypatch, _k_table_trim_settings(cap=0.10),
                                     series_categories=listing)
        assert plans == []
        assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
            (logging.WARNING, "Not trimming any held pair this run: per-category k is on but "
                              "Kalshi's category listing could not be read, so no held pair's "
                              "category, and so no k to trim it at, is known"),
            (logging.INFO, "Pairs to trim this run: 0 of 0")]
        assert case.world.calls == _NO_READS and case.world.fill_reads == 0
        assert [p.count for p in _LoneTrimCase().world.trims(
            monkeypatch, _k_table_trim_settings(cap=0.10),
            series_categories=_listing("Politics", None))] == [19]
        # The take-profit planner takes no listing at all, so a missing one
        # never changes what it sells. Per-category k holds the sell level off
        # (so a run with a table plans no sale); given a sell level, as here
        # with the mode off, it still sells the same position whole once the
        # level is reached
        assert "series_categories" not in inspect.signature(seller.plan_sales).parameters
        (sale,) = case.world.plan(monkeypatch, 0.01)
        assert (sale.kind, sale.count) == (config.SALE_KIND_TAKE_PROFIT, case.n)
        # ... while on the run's settings with the table, whose sell level is
        # held off, it plans none
        table_settings = _k_table_trim_settings(cap=0.10)
        assert table_settings.sell_at is None
        case.world.stub_reads(monkeypatch)
        assert seller.plan_sales(MagicMock(), dict(case.world.positions), case.world.labels(),
                                 dict(case.world.markets), settings=table_settings, now=_NOW,
                                 fee_multipliers=None) == []

    def test_with_the_mode_off_the_listing_changes_nothing(self, monkeypatch, caplog):
        # The run's one k trims alike whatever the listing holds or lacks: the
        # same plans and the very same log lines for every listing
        runs = []
        for listing in (None, {}, _listing(None, None), _listing("Politics", "Sports")):
            caplog.clear()
            with caplog.at_level(logging.INFO):
                plans = _TrimCase().world.trims(monkeypatch, _trim_settings(k=0.9, cap=0.10),
                                                series_categories=listing)
            assert [p.count for p in plans] == [19], listing
            lines = [r.getMessage() for r in caplog.records]
            assert not [line for line in lines if "per-category" in line or " at k " in line]
            runs.append((plans, lines))
        assert all(run == runs[0] for run in runs[1:])


# ─── Trims in model mode ──────────────────────────────────────────────────────

def _model_trim_settings(*, cap: float = 1.0, run_k: float = 0.5,
                         min_move: float | None = None) -> config.LiveSettings:
    """
    The run's settings in model mode (make_model_pin's XGBoost pin) with rebalancing on.

    The seven toggles model mode holds fixed (config.MODEL_FIXED_TOGGLES) are
    at their fixed values. The run's own k beside the model is run_k, which a
    trim never reads in model mode.

    Args:
        cap (float): The size cap, as a fraction of the portfolio value.
        run_k (float): The run's own k, in [0, 1].
        min_move (float | None): The minimum price move; None for none.

    Returns:
        config.LiveSettings: The settings.
    """
    return dc_replace(config.live_settings(), **config.MODEL_FIXED_TOGGLES,
                      model=make_model_pin(), rebalance=True, min_price_move=min_move,
                      rebalance_min_days_to_maturity=None, interval_discount=run_k,
                      size_cap=cap)


class _Scorer:
    """
    A model scorer for plan_trims that records each held pair it is asked about.

    Attributes:
        answers (dict): Frozen set of a pair's tickers -> what to return for it
            (a config.ModelScore, a reason in words, or anything else), or an
            exception to raise.
        asked (list): The tickers of each pair asked about, in order.
    """

    def __init__(self, answers: dict) -> None:
        """Answer each pair from `answers`, with nothing asked yet."""
        self.answers = answers
        self.asked = []

    def __call__(self, pair):
        """Return (or raise) the answer for this pair, recording that it was asked."""
        key = frozenset(ticker for ticker, _ in pair.sides)
        self.asked.append(key)
        answer = self.answers[key]
        if isinstance(answer, Exception):
            raise answer
        return answer


def _model_case() -> _TrimCase:
    """The pair the model-mode parity cases trim: past its Kelly share of a $50
    portfolio under a 100% cap at k 0.8, at quotes whose mid spread is 0.32, and
    worth about $0.63 a contract pair at its best bids."""
    return _TrimCase(a_now=(0.30, 0.72), b_now=(0.62, 0.40))


class TestTrimsInModelMode:
    """In model mode, seller.plan_trims trims each exact held pair at the pinned
    model's chance of paying: the scorer it is handed scores the pair once its
    wait has passed, and the chance is used only while the four asks read off
    the books are within 2 cents of those it scored (config.quotes_held). The
    chance goes through the one k rule (config.pair_interval_discount, at
    config.model_interval_discount's k), so the trim sells what the backtest's
    trim sells at that k. An unscored pair is not trimmed but still counts in
    the run-wide value check; a lone leg is neither trimmed nor added to; and
    with no scorer nothing is read."""

    @pytest.mark.parametrize("p", [0.70, 0.75, 0.80, 0.9995])
    def test_it_sells_what_the_backtest_sells_at_the_k_that_prices_the_models_chance(
            self, monkeypatch, caplog, p):
        case = _model_case()
        quotes = _quotes_of(case)
        mid_spread = config.time_series_mid_spread(*quotes)
        assert mid_spread == pytest.approx(0.32)
        settings = _model_trim_settings()
        # The chance the trim reads is the model's, held within (0.1%, 99.9%)
        clipped = min(0.999, max(0.001, p))
        win = config.held_pair_kelly_prob("time_series", *quotes, settings=settings,
                                          category=None, model_p=p, gap_days=None)
        assert win == pytest.approx(clipped, abs=1e-12)
        # The k that prices it, and the backtest's trim at that one k
        k = config.model_interval_discount(p, mid_spread)
        assert config.pair_interval_discount(settings, None, mid_spread, model_p=p,
                                             gap_days=None) == k
        assert config.held_pair_win_prob("time_series", *quotes, k) == pytest.approx(
            clipped, abs=1e-12)
        decision, sale = case.backtest(5_000, k=k, cap=1.0)
        scorer = _Scorer({frozenset((_A, _B)): config.ModelScore(p, quotes)})
        with caplog.at_level(logging.INFO):
            plans = case.world.trims(monkeypatch, settings, cash_cents=0,
                                     positions_value_cents=case.positions_cents,
                                     model_score=scorer)
        assert scorer.asked == [frozenset((_A, _B))]
        assert [plan.count for plan in plans] == ([decision.sell] if decision.sell else [])
        if plans:
            (plan,) = plans
            sold, ((sale_value, _fees, _prices),) = sale
            assert sold == [decision.sell]
            assert plan.proceeds_dollars == pytest.approx(sale_value, abs=1e-9)
        # The check line names the model, its chance and the k that gives it
        (line,) = [r.getMessage() for r in caplog.records
                   if r.getMessage().startswith("Kelly trim check: ")]
        named = config.pair_k_text(settings, None, mid_spread, model_p=p, gap_days=None)
        assert named == (f"model XGBoost 1a2b3c4d: p {clipped:.3f} (k {k:.2f} at mid spread "
                         "0.320)")
        assert f"pays {clipped:.1%} at {named}, " in line

    def test_the_chance_decides_and_the_runs_k_is_never_read(self, monkeypatch):
        # Not vacuous: the parity cases above both keep the pair and sell part
        # of it. Whatever the run's own k beside the model, the count is the same
        case = _model_case()
        quotes = _quotes_of(case)
        counts = {}
        for p in (0.70, 0.80):
            for run_k in (0.05, 0.5, 1.0):
                scorer = _Scorer({frozenset((_A, _B)): config.ModelScore(p, quotes)})
                plans = _model_case().world.trims(
                    monkeypatch, _model_trim_settings(run_k=run_k), cash_cents=0,
                    positions_value_cents=case.positions_cents, model_score=scorer)
                counts.setdefault(p, set()).add(tuple(plan.count for plan in plans))
        assert counts[0.80] == {()}
        ((sold,),) = counts[0.70]
        assert 0 < sold < case.n

    def test_a_chance_below_the_sale_value_sells_everything(self, monkeypatch):
        # One contract pair fetches about $0.63 at the best bids. At a 60%
        # chance Kelly lets the pair keep nothing, so all 30 are sold: a k of
        # 1.25, past what a run's own k may be, which only model mode reaches
        case = _model_case()
        quotes = _quotes_of(case)
        assert config.model_interval_discount(0.60, 0.32) == pytest.approx(1.25)
        scorer = _Scorer({frozenset((_A, _B)): config.ModelScore(0.60, quotes)})
        (plan,) = case.world.trims(monkeypatch, _model_trim_settings(), cash_cents=0,
                                   positions_value_cents=case.positions_cents,
                                   model_score=scorer)
        assert plan.count == case.n

    @pytest.mark.parametrize("answer, reason", [
        ("the pair is not in the model's rows", "the pair is not in the model's rows"),
        ((0.9, (0.44, 0.58, 0.48, 0.53)), "its scorer returned tuple, not a score"),
        (None, "its scorer returned NoneType, not a score"),
        (MagicMock(spec=config.ModelScore), "its scorer returned MagicMock, not a score"),
        (RuntimeError("the model file is gone"),
         "the model's scorer failed (RuntimeError: the model file is gone)"),
    ])
    def test_a_pair_with_no_score_is_not_trimmed(self, monkeypatch, caplog, answer, reason):
        # Past its 10% cap, the standard pair would sell 19 of its 30
        scorer = _Scorer({frozenset((_A, _B)): answer})
        with caplog.at_level(logging.INFO):
            plans = _TrimCase().world.trims(monkeypatch, _model_trim_settings(cap=0.10),
                                            model_score=scorer)
        assert plans == []
        lines = [r.getMessage() for r in caplog.records]
        assert f"Not trimming {_PAIR_TEXT}: the model gave it no score: {reason}" in lines
        assert not [line for line in lines if line.startswith("Kelly trim check: ")]
        assert lines[-1] == "Pairs to trim this run: 0 of 1"
        # A scorer that fails is a WARNING naming the pair; the run goes on
        failed = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        if isinstance(answer, Exception):
            assert failed == [f"The model's scorer failed for {_PAIR_TEXT}: RuntimeError: "
                              "the model file is gone"]
        else:
            assert failed == []
        # Scored at its own row, the same pair sells 19
        quotes = _quotes_of(_TrimCase())
        assert [plan.count for plan in _TrimCase().world.trims(
            monkeypatch, _model_trim_settings(cap=0.10),
            model_score=_Scorer({frozenset((_A, _B)): config.ModelScore(0.97, quotes)}))] == [19]

    def test_an_unscored_pair_still_counts_in_the_value_check(self, monkeypatch, caplog):
        # The rain pair is scored and would trim on the $30 Kalshi gives all open
        # positions. The snow pair has no score, and no quotes on the market list,
        # but its books put it alone at about $36: that value cannot be right, so
        # nothing is trimmed, as with model mode off
        world = _World()
        world.fills = _fills()
        rain = _weather_pair(world, "rain", 30)
        snow = _weather_pair(world, "snow", 40, quotes=False)
        scorer = _Scorer({frozenset(rain): config.ModelScore(0.97, (0.44, 0.58, 0.48, 0.53)),
                          frozenset(snow): "the pair is not in the model's rows"})
        settings = _model_trim_settings(cap=0.05)
        with caplog.at_level(logging.INFO):
            assert world.trims(monkeypatch, settings, cash_cents=5_000,
                               positions_value_cents=3_000, model_score=scorer) == []
        # Both were scored (the snow pair with no score), and the snow pair's
        # value at its best bids still stopped every trim
        assert sorted(scorer.asked, key=sorted) == [frozenset(rain), frozenset(snow)]
        (warning,) = _warnings(caplog)
        assert "YES KXSNOW20-26 / NO KXSNOW25-26 alone would fetch" in warning
        assert "so that value cannot be right" in warning
        assert "Pairs to trim this run: 0 of 2" in caplog.text
        # On a value that covers both, the scored rain pair alone trims, and the
        # snow pair stops at its missing score
        caplog.clear()
        with caplog.at_level(logging.INFO):
            plans = world.trims(monkeypatch, settings, cash_cents=5_000,
                                positions_value_cents=6_400, model_score=scorer)
        assert [plan.legs[0].ticker for plan in plans] == [rain[0]]
        assert ("Not trimming YES KXSNOW20-26 / NO KXSNOW25-26: the model gave it no score: "
                "the pair is not in the model's rows") in caplog.text
        assert _warnings(caplog) == []

    def test_a_pair_still_in_its_wait_is_never_scored(self, monkeypatch, caplog):
        # Last traded today: the wait has not passed, so the scorer is never asked
        case = _waiting_case(_NOW - timedelta(hours=1))
        scorer = _Scorer({})
        with caplog.at_level(logging.INFO):
            plans = case.world.trims(monkeypatch, _model_trim_settings(cap=0.10),
                                     model_score=scorer)
        assert plans == [] and scorer.asked == []
        assert "a trim waits until" in caplog.text
        assert case.world.calls["book"] == []

    @pytest.mark.parametrize("moved, trims", [(0.02, True), (0.03, False)])
    def test_the_score_is_used_only_while_the_quotes_hold_within_two_cents(
            self, monkeypatch, caplog, moved, trims):
        # The model scored a row whose A YES ask sits `moved` dollars below the
        # book's now: 2 cents still fits, 3 cents does not
        quotes = _quotes_of(_TrimCase())
        row = (round(quotes[0] - moved, 6), *quotes[1:])
        scorer = _Scorer({frozenset((_A, _B)): config.ModelScore(0.97, row)})
        with caplog.at_level(logging.INFO):
            plans = _TrimCase().world.trims(monkeypatch, _model_trim_settings(cap=0.10),
                                            model_score=scorer)
        assert [plan.count for plan in plans] == ([19] if trims else [])
        if not trims:
            assert (f"Not trimming {_PAIR_TEXT}: its quotes moved more than 2c since the "
                    "model scored it, in an ask or in the mid spread they give (A's YES and "
                    "NO asks, then B's: $0.41, $0.58, $0.48, $0.53 when scored, $0.44, "
                    "$0.58, $0.48, $0.53 now), so the model's score does not fit them") in [
                        r.getMessage() for r in caplog.records]

    @pytest.mark.parametrize("p", [math.nan, math.inf, True])
    def test_a_score_that_is_not_a_chance_is_not_trimmed_at(self, monkeypatch, caplog, p):
        quotes = _quotes_of(_TrimCase())
        scorer = _Scorer({frozenset((_A, _B)): config.ModelScore(p, quotes)})
        with caplog.at_level(logging.INFO):
            plans = _TrimCase().world.trims(monkeypatch, _model_trim_settings(cap=0.10),
                                            model_score=scorer)
        assert plans == []
        assert (f"Not trimming {_PAIR_TEXT}: its chance of paying cannot be read from the "
                f"model's score (p {p!r}) at its quotes (the score is not a finite float or "
                "int, ") in caplog.text

    def test_a_lone_leg_is_neither_trimmed_nor_added_to(self, monkeypatch, caplog):
        # B is held alone, its partner paid out $0. The model cannot score a
        # lone leg: one line, nothing read for it, and the scorer never asked
        case = _LoneTrimCase()
        scorer = _Scorer({})
        with caplog.at_level(logging.INFO):
            plans = case.world.trims(monkeypatch, _model_trim_settings(cap=0.10),
                                     model_score=scorer)
        assert plans == [] and scorer.asked == []
        assert [r.getMessage() for r in caplog.records] == [
            f"Not trimming {_LONE_HELD_TEXT}: model mode is on, and the model cannot score a "
            "lone leg (the later market of a pair whose earlier market has paid out): it "
            "scores a pair from both markets' quotes",
            "Pairs to trim this run: 0 of 0",
            "Lone legs to trim this run (partner paid out): 0 of 1"]
        assert case.world.calls == _NO_READS and case.world.fill_reads == 0
        # With model mode off the same leg trims
        assert len(_LoneTrimCase().world.trims(monkeypatch, _trim_settings(cap=0.10),
                                               model_score=None)) == 1
        # ... and the add-on planner leaves it out the same way, with one line
        add_on = _lone(_add_on_case())
        pairs = held_pairs(dict(add_on.world.positions), add_on.world.labels(),
                           dict(add_on.world.markets), log=False)
        assert set(pairs) == {_LONE_KEY}
        monkeypatch.setattr(seller, "get_fill_times", lambda client: add_on.world.fills)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            assert seller.plan_add_ons(MagicMock(), pairs, dict(add_on.world.markets),
                                       settings=_model_trim_settings(), now=_NOW) == {}
        assert [r.getMessage() for r in caplog.records] == [
            f"Not adding to {_LONE_TEXT}: model mode is on, and the model cannot score a "
            "lone leg (the later market of a pair whose earlier market has paid out): it "
            "scores a pair from both markets' quotes",
            "Held pairs that may be added to this run: 0 of 1"]
        # With model mode off the planner keeps it
        assert set(_add_ons(_lone(_add_on_case()), monkeypatch)) == {_LONE_KEY}

    def test_model_mode_with_no_scorer_trims_nothing_and_reads_nothing(self, monkeypatch,
                                                                       caplog):
        case = _TrimCase()
        with caplog.at_level(logging.INFO):
            plans = case.world.trims(monkeypatch, _model_trim_settings(cap=0.10),
                                     model_score=None)
        assert plans == []
        assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
            (logging.WARNING, "Not trimming any held pair this run: model mode is on but no "
                              "model scorer was handed in, so no held pair's chance of "
                              "paying is known"),
            (logging.INFO, "Pairs to trim this run: 0 of 0")]
        assert case.world.calls == _NO_READS and case.world.fill_reads == 0

    def test_a_scorer_with_model_mode_off_is_refused_before_anything_is_read(
            self, monkeypatch):
        case = _TrimCase()
        scorer = _Scorer({})
        for settings in (_trim_settings(cap=0.10), _trim_settings(cap=0.10, on=False)):
            with pytest.raises(ValueError, match="model scorer .* while model mode is off"):
                case.world.trims(monkeypatch, settings, model_score=scorer)
        with pytest.raises(ValueError, match="must be a scorer"):
            case.world.trims(monkeypatch, _model_trim_settings(), model_score=0.97)
        assert scorer.asked == [] and case.world.calls == _NO_READS
        assert case.world.fill_reads == 0


class TestModelTrimParityWithTheBacktest:
    """In model mode, seller.plan_trims sells the count the backtest's model
    replays sell of the same pair at the same quotes, portfolio value, caps
    and model chance (backtester._kelly_trim handed that day's forecast as
    model_p), and values the sale alike; neither path trims a lone leg, nor
    adds to one. The model twin of TestTrimParityWithTheBacktest, on its
    cases."""

    @pytest.mark.parametrize("p", [0.70, 0.97])
    @pytest.mark.parametrize("name", list(_TRIM_PARITY_CASES))
    def test_the_same_count_and_the_same_sale(self, monkeypatch, name, p):
        build, value_cents, caps = _TRIM_PARITY_CASES[name]
        case = build()
        cap = caps.get("cap", 1.0)
        settings = _model_trim_settings(cap=cap)
        decision, sale = backtester._kelly_trim([case.trade], _D, case.value(value_cents),
                                                settings, cap, model_p=p)
        scorer = _Scorer({frozenset((_A, _B)): config.ModelScore(p, _quotes_of(case))})
        plans = case.world.trims(monkeypatch, settings,
                                 cash_cents=value_cents - case.positions_cents,
                                 positions_value_cents=case.positions_cents, model_score=scorer)
        assert [plan.count for plan in plans] == ([decision.sell] if decision.sell else [])
        if not decision.sell:
            return
        (plan,) = plans
        sold, ((sale_value, _fees, (price_a, price_b)),) = sale
        assert sold == [decision.sell]
        assert plan.proceeds_dollars == pytest.approx(sale_value, abs=1e-9)
        assert plan.walked[_A][0] == pytest.approx(price_a, abs=1e-12)
        assert plan.walked[_B][0] == pytest.approx(price_b, abs=1e-12)

    def test_the_cases_sell_and_keep(self):
        # Not vacuous: at 97% the pair past its cap sells part of itself (19
        # of its 30) and the pair within its share keeps everything; at 70%,
        # below what one pair sells for, the chance decides and all 30 go
        counts = {}
        for name, p in (("a time-series pair past its size cap", 0.97),
                        ("a time-series pair within its share", 0.97),
                        ("a time-series pair past its size cap", 0.70)):
            build, value_cents, caps = _TRIM_PARITY_CASES[name]
            case = build()
            cap = caps.get("cap", 1.0)
            counts[name, p] = backtester._kelly_trim(
                [case.trade], _D, case.value(value_cents), _model_trim_settings(cap=cap), cap,
                model_p=p)[0].sell
        assert counts == {("a time-series pair past its size cap", 0.97): 19,
                          ("a time-series pair within its share", 0.97): 0,
                          ("a time-series pair past its size cap", 0.70): 30}

    @pytest.mark.parametrize("name", list(_LONE_TRIM_PARITY_CASES))
    def test_a_lone_leg_is_trimmed_on_neither_path(self, monkeypatch, name):
        # The model cannot score a lone leg: live leaves it alone, and the
        # backtest's model replay never hands it a forecast, so its trim reads
        # no chance and sells nothing (the walk skips it before that:
        # tests/test_backtester.py's TestModelReplayWalk)
        build, value_cents, caps, _sells = _LONE_TRIM_PARITY_CASES[name]
        case = build()
        assert backtester._lone_leg(case.trade, _D) is True
        cap = caps.get("cap", 1.0)
        settings = _model_trim_settings(cap=cap)
        decision, sale = backtester._kelly_trim([case.trade], _D, case.value(value_cents),
                                                settings, cap, model_p=None)
        assert (decision.sell, sale) == (0, None)
        scorer = _Scorer({})
        assert case.world.trims(monkeypatch, settings,
                                cash_cents=value_cents - case.positions_cents,
                                positions_value_cents=case.positions_cents,
                                model_score=scorer) == []
        assert scorer.asked == []

    def test_a_lone_leg_is_added_to_on_neither_path(self, monkeypatch, caplog):
        # Live: the add-on planner leaves the lone leg out in model mode
        add_on = _lone(_add_on_case())
        pairs = held_pairs(dict(add_on.world.positions), add_on.world.labels(),
                           dict(add_on.world.markets), log=False)
        assert set(pairs) == {_LONE_KEY}
        monkeypatch.setattr(seller, "get_fill_times", lambda client: add_on.world.fills)
        assert seller.plan_add_ons(MagicMock(), pairs, dict(add_on.world.markets),
                                   settings=_model_trim_settings(), now=_NOW) == {}
        # The backtest: P (YES PA / NO PB) is bought on Monday 1 and PA pays
        # out $0 on 01-10; Q (YES QA / NO PB) would add to PB alone on Monday
        # 2, as it does with no model, but the model replay leaves it alone
        start, m1, m2 = date(2026, 1, 1), date(2026, 1, 5), date(2026, 1, 12)
        pb = _ladder_market("PB", "EVB-1", "2026-03-20")
        p = _ladder_record(_ladder_market("PA", "EVA-1", "2026-01-10"), pb, "q",
                           [(m1, 0.20, 0.45, 0.55)])
        q = _ladder_record(_ladder_market("QA", "EVQ-1", "2026-03-20"), pb, "q",
                           [(m2, 0.20, 0.70, 0.30)])
        options = {"k": 0.85, "end_date": date(2026, 4, 1), "add_to_held": True,
                   "tier_floors": False, "spread_band": (0.0, 1.0)}
        plain = backtester._simulate_at_discount([p, q], start, 10_000.0, **options)
        assert [(t.ticker_a, t.add_on) for t in plain.trades] == [("PA", False), ("QA", True)]
        rows = {(a, b, int(backtester._checkpoint_datetime(day).timestamp())): 0.95
                for a, b in (("PA", "PB"), ("QA", "PB")) for day in (m1, m2)}
        lookup = backtester._ForecastLookup("xgboost", make_model_pin(), rows)
        with caplog.at_level(logging.INFO):
            point = backtester._simulate_at_discount([p, q], start, 10_000.0, model=lookup,
                                                     **options)
        assert [(t.ticker_a, t.add_on) for t in point.trades] == [("PA", False)]
        assert "lone legs left alone: 0 trims, 1 add-ons" in caplog.text


# ─── The wait after a trade, however often the bot runs ───────────────────────

def _pacific(month: int, day: int, hour: int, minute: int = 0) -> datetime:
    """A moment of 2026 on the bot's own clock (Los Angeles time)."""
    return datetime(2026, month, day, hour, minute, tzinfo=_PACIFIC)


def _waiting_case(*fills_at: datetime, only: str | None = None) -> _TrimCase:
    """The standard pair (19 of 30 trimmed under a 10% cap once rested), last
    traded at the latest of `fills_at`: on both markets, or on `only` that one
    (the other then at the earliest)."""
    case = _TrimCase()
    first, last = min(fills_at), max(fills_at)
    latest = {_A: last, _B: last}
    if only is not None:
        latest = {_A: first, _B: first, only: last}
    case.world.fills = _fills(latest, oldest=first - timedelta(days=30))
    return case


def _trims_at(case: _TrimCase, monkeypatch, now: datetime) -> list:
    """The run's trims at `now`, sized so the standard pair sells once it has rested."""
    return case.live(monkeypatch, 10_000, cap=0.10, now=now)


# ─── A lone leg: the later market held after the earlier one paid out ─────────

# How the trim names the standard lone leg before and after its partner is found
_LONE_HELD_TEXT = f"NO {_B} (alone on its ladder)"
_LONE_TRIM_TEXT = f"NO {_B} (alone: YES {_SAME_EVENT} paid out $0)"


def _lone_partner(**kwargs) -> Settlement:
    """The standard lone leg's partner: the Jan 18 rung of B's own event, held YES
    (129 contracts bought at 0.30, $38.70, with $1.90 of fees) and settled no, so it
    paid $0, three days before the run. Any field of _settled can be given."""
    return _settled(_SAME_EVENT, _EV_B, **{"yes": 129.0, "cost": 38.70, "fees": 1.90,
                                           **kwargs})


def _lone_trim(*settlements: Settlement, count: int = 129, exposure: float = 77.40,
               fees: float = 2.17, yes_bid: float = 0.12, no_bid: float = 0.86) -> _World:
    """
    B held NO alone, last traded at the previous Monday's run, with `settlements` the
    account's settlements (_lone_world: a lookup finds the rungs of B's own event).

    Args:
        settlements (Settlement): The account's settlements.
        count (int): Keyword-only. B's NO contracts.
        exposure (float): Keyword-only. What they cost (129 at 0.60 by default).
        fees (float): Keyword-only. The fees paid on them.
        yes_bid (float): Keyword-only. B's best YES bid (its NO ask is 1 minus it).
        no_bid (float): Keyword-only. B's best NO bid (its YES ask is 1 minus it).

    Returns:
        _World: The account, its fills list reaching 30 days back.
    """
    world = _lone_world(*settlements)
    world.positions[_B] = HeldPosition(_B, -float(count), exposure, fees)
    world.books[_B] = {"yes": [[yes_bid, 100_000.0]], "no": [[no_bid, 100_000.0]]}
    world.fills = _fills({_B: _BOUGHT})
    return world


def _lone_trims(world: _World, monkeypatch, *, cap: float = 0.10, k: float = 0.7,
                min_move: float | None = None, positions_cents: int = 27_500,
                until: int | None = None, **kwargs) -> list:
    """seller.plan_trims on a $749 portfolio ($474 of cash plus Kalshi's $275 for the
    open positions, unless `positions_cents` says otherwise), at k 0.7 and a 10% cap."""
    return world.trims(monkeypatch, _trim_settings(k=k, cap=cap, min_move=min_move,
                                                   until=until),
                       cash_cents=74_900 - positions_cents,
                       positions_value_cents=positions_cents, **kwargs)


class TestTrimDays:
    """A trim reads the pair's k with the days between its two deadlines, counted
    as when the pair was bought; while no k depends on them, days that cannot be
    read change no trim."""

    @staticmethod
    def _recorded(monkeypatch) -> list:
        """The days each trim hands the pair's chance, as they are handed."""
        days, real = [], seller.held_pair_kelly_prob

        def recording(*args, **kwargs):
            """The real chance, recording the days it was read with."""
            days.append(kwargs["gap_days"])
            return real(*args, **kwargs)

        monkeypatch.setattr(seller, "held_pair_kelly_prob", recording)
        return days

    def test_a_held_pair_counts_its_closes(self, monkeypatch):
        case, days = _TrimCase(), self._recorded(monkeypatch)
        [plan] = case.live(monkeypatch, 10_000, cap=0.10)
        assert days == [(_B_CLOSE - _A_CLOSE).days]
        assert plan.count == case.backtest(10_000, cap=0.10)[0].sell

    def test_a_lone_leg_counts_them_only_when_its_partner_closed_at_its_deadline(
            self, monkeypatch):
        # Two events: the partner's wording says January 20, and it closed then
        case, days = _LoneTrimCase(), self._recorded(monkeypatch)
        [plan] = case.live(monkeypatch, 10_000, cap=0.10)
        assert days == [(_B_CLOSE - _A_CLOSE).days]
        # It closed a week early instead: the days are not known, and the trim
        # is the same one
        case = _LoneTrimCase()
        case.world.lookup[_A].close_time = _A_CLOSE - timedelta(days=7)
        [early] = case.live(monkeypatch, 10_000, cap=0.10)
        assert days[1:] == [None]
        assert (early.count, early.proceeds_dollars) == (plan.count, plan.proceeds_dollars)

    def test_a_lone_leg_of_one_event_counts_its_stated_days(self, monkeypatch):
        # The partner is the January 18 rung of the later market's own event
        # (January 25), whenever it closed
        world, days = _lone_trim(_lone_partner()), self._recorded(monkeypatch)
        [plan] = _lone_trims(world, monkeypatch)
        assert days == [7] and plan.count > 0


class TestTrimWaitAtAnyFrequency:
    """A pair or lone leg is trimmed only once 7 calendar days (the run's
    rebalance_wait_days, here at its default), on the bot's own clock, have passed since
    its last fill (on either market of a pair; for a lone leg, on its own market
    or a market of its ladder in the run's list). The rule compares two dates
    and reads only the schedule's time zone, never its run days, so it holds
    however often the bot runs."""

    @pytest.mark.parametrize("days_after", range(1, 9))
    def test_a_run_on_each_of_the_eight_days_after_a_purchase(self, monkeypatch, caplog,
                                                              days_after):
        # Bought Tuesday January 6 at 10:00; a run at 09:00 on each later day
        case = _waiting_case(_pacific(1, 6, 10))
        with caplog.at_level(logging.INFO):
            plans = _trims_at(case, monkeypatch, _pacific(1, 6 + days_after, 9))
        # Days 1 to 6: left alone. Day 7 (the next Tuesday) and day 8: trimmed
        assert bool(plans) == (days_after >= 7)
        if plans:
            assert plans[0].count == 19
            assert f"last traded 2026-01-06, {days_after} day(s) ago" in caplog.text
        else:
            assert (f"it last traded 2026-01-06, {days_after} day(s) ago, and a trim waits "
                    "until 7 day(s) have passed") in caplog.text
            # Refused before any order book is read
            assert case.world.calls["book"] == []

    @pytest.mark.parametrize("what, only", [
        ("an add-on (a fill on both markets)", None),
        ("a trim (a fill on both markets)", None),
        ("a fill by hand on market A alone", _A),
        ("a fill by hand on market B alone", _B),
    ])
    def test_any_fill_on_day_three_moves_the_first_trim_to_day_ten(self, monkeypatch, what,
                                                                    only):
        # Bought on January 6; on January 9 (day 3) the pair trades again.
        # Kalshi's fills list does not say why, and the rule does not ask
        case = _waiting_case(_pacific(1, 6, 10), _pacific(1, 9, 14), only=only)
        for day, trims in ((13, False), (15, False), (16, True), (17, True)):
            assert bool(_trims_at(case, monkeypatch, _pacific(1, day, 9))) == trims, (what, day)

    def test_a_second_run_the_same_day_sees_the_firsts_fills(self, monkeypatch):
        case = _waiting_case(_pacific(1, 6, 10))
        morning = _pacific(1, 13, 9)
        assert _trims_at(case, monkeypatch, morning)
        # The morning run's trim filled at 09:01 on both markets
        case.world.fills = _fills({_A: morning + timedelta(minutes=1),
                                   _B: morning + timedelta(minutes=1)})
        assert _trims_at(case, monkeypatch, _pacific(1, 13, 15)) == []
        # ... and the pair rests again until the same weekday a week later
        assert _trims_at(case, monkeypatch, _pacific(1, 19, 15)) == []
        assert _trims_at(case, monkeypatch, _pacific(1, 20, 6))

    def test_late_evening_to_just_after_midnight_counts_calendar_days(self, monkeypatch):
        # A fill at 11:50pm on January 5; a run at 12:10am seven dates later is
        # allowed (a little under 7 x 24 hours), six dates later is not
        case = _waiting_case(_pacific(1, 5, 23, 50))
        assert _trims_at(case, monkeypatch, _pacific(1, 11, 0, 10)) == []
        assert _trims_at(case, monkeypatch, _pacific(1, 12, 0, 10))

    def test_an_evening_fill_belongs_to_its_pacific_day(self, monkeypatch):
        # A fill at 6pm Pacific on Monday January 5 is already Tuesday in UTC;
        # the run at 9am the next Monday still finds seven days gone
        bought = _pacific(1, 5, 18)
        assert bought.astimezone(UTC).date() == date(2026, 1, 6)
        case = _waiting_case(bought)
        assert _trims_at(case, monkeypatch, _pacific(1, 12, 9))

    def test_the_days_follow_the_schedules_own_zone(self, monkeypatch):
        # The same moments with the bot's clock set to UTC: the 6pm Pacific fill
        # is a Tuesday there, so the next Monday morning is only six days on
        utc_run = config.ScheduledRun(weekday=0, hour=9, minute=0, timezone="UTC")
        evening = _waiting_case(_pacific(1, 5, 18))
        late = _waiting_case(_pacific(1, 5, 23, 50))
        # The reverse, allowed on UTC's clock but not Pacific's: a fill at 3pm
        # Pacific on January 5, a run at 5pm Pacific on January 11 (12th in UTC)
        afternoon = _waiting_case(_pacific(1, 5, 15))
        assert _trims_at(afternoon, monkeypatch, _pacific(1, 11, 17)) == []
        monkeypatch.setattr(seller, "SCHEDULED_RUN", utc_run)
        assert _trims_at(evening, monkeypatch, _pacific(1, 12, 9)) == []
        assert _trims_at(late, monkeypatch, _pacific(1, 12, 0, 10)) == []
        assert _trims_at(afternoon, monkeypatch, _pacific(1, 11, 17))
        # config's own schedule is not what the seller reads
        assert config.SCHEDULED_RUN.timezone == "America/Los_Angeles"

    @pytest.mark.parametrize("days_after", range(1, 9))
    def test_a_lone_leg_on_each_of_the_eight_days_after_a_purchase(self, monkeypatch, caplog,
                                                                   days_after):
        # The lone leg (42 of 129 trimmed once rested) last traded Tuesday January 6
        # at 10:00; a run at 09:00 on each later day. Its partner paid out on the 9th
        world = _lone_trim(_lone_partner())
        bought = _pacific(1, 6, 10)
        world.fills = _fills({_B: bought}, oldest=bought - timedelta(days=30))
        with caplog.at_level(logging.INFO):
            plans = _lone_trims(world, monkeypatch, now=_pacific(1, 6 + days_after, 9))
        # Days 1 to 6: left alone. Day 7 (the next Tuesday) and day 8: trimmed
        assert bool(plans) == (days_after >= 7)
        if plans:
            assert plans[0].count == 42
            assert f"129 contracts, last traded 2026-01-06, {days_after} day(s) ago" in (
                caplog.text)
        else:
            assert (f"Not trimming {_LONE_HELD_TEXT}: it last traded 2026-01-06, {days_after} "
                    "day(s) ago, and a trim waits until 7 day(s) have passed") in caplog.text
            # Refused before its partner is looked for or any order book is read
            assert world.calls["settlements"] == 0 and world.calls["book"] == []


# ─── plan_trims: each gate and each step ──────────────────────────────────────

_NO_READS = {"book": [], "candles": [], "settlements": 0, "lookup": [], "min_ts": []}
_PAIR_TEXT = f"YES {_A} / NO {_B}"


def _warnings(caplog) -> list[str]:
    """Every WARNING line logged."""
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def _weather_sell(n: int, value: float, cap: float) -> int:
    """What config.kelly_trim_count sells of an `n`-pair _weather_pair at its default
    bids (0.42 YES, 0.52 NO) and k 0.8, on `value` dollars under a size cap of `cap`."""
    win = config.held_pair_win_prob("time_series", 0.44, 0.58, 0.48, 0.53, 0.8)
    top = 0.42 + 0.52 - config.fee_per_pair_approx(0.42, 0.52)

    def net_sale(pairs):
        return (pairs * 0.42 - fee_leg_exact(pairs, 0.42)
                + pairs * 0.52 - fee_leg_exact(pairs, 0.52))

    return config.kelly_trim_count(n, value, win, cap, top, net_sale).sell


def _weather_pair(world: _World, name: str, n: int, *, quotes: bool = True,
                  yes_bid: str = "0.42", no_bid: str = "0.52") -> tuple[str, str]:
    """Hold one more time-series pair on a ladder of its own and return its tickers:
    YES on the January 20 market, NO on the January 25 one, `n` contracts each.
    Each held side's book is deep at its best bid (`yes_bid` for YES, `no_bid` for NO);
    with `quotes` the market list shows those bids too."""
    tickers = []
    for day, close, held, count in ((20, _A_CLOSE, "yes", n), (25, _B_CLOSE, "no", -n)):
        ticker, event = f"KX{name.upper()}{day}-26", f"KX{name.upper()}{day}"
        market = ApiMarket(
            ticker=ticker, event_ticker=event, title=f"Will it {name} by Jan {day}, 2026?",
            subtitle="", status="active", close_time=close,
            # The list's YES bid, and the YES ask whose complement is the NO bid
            yes_bid_dollars=yes_bid if quotes else None,
            yes_ask_dollars=str(round(1 - float(no_bid), 4)) if quotes else None)
        world.hold(market, count, n * 0.35, 0.50)
        # The side not held: A's NO bid (so its YES ask is 0.44) and B's YES bid
        other = "0.56" if held == "yes" else "0.47"
        world.books[ticker] = {"yes": [[yes_bid if held == "yes" else other, "100000"]],
                               "no": [[no_bid if held == "no" else other, "100000"]]}
        tickers.append(ticker)
    return tickers[0], tickers[1]


def _closing_in(case: _TrimCase, days: int) -> _TrimCase:
    """The case with its later market (B) closing `days` days after the run's UTC
    date (2026-01-12), at 23:00 UTC, and A an hour before it, as a time-series
    pair's earlier market closes first."""
    close = datetime(2026, 1, 12, 23, tzinfo=UTC) + timedelta(days=days)
    case.world.markets[_B].close_time = close
    case.world.markets[_A].close_time = close - timedelta(hours=1)
    return case


def _near_maturity(text: str, days: int, until: int) -> str:
    """The reason a position is not rebalanced when its later market closes too soon."""
    closes = "closes today" if days == 0 else f"closes in {days} day(s)"
    return (f"{text}: its later market {closes}, and rebalancing stops "
            f"{until} day(s) before maturity")


class TestPlanTrims:
    """seller.plan_trims: nothing is trimmed unless every run-wide check passes,
    each pair or lone leg stops at its first failed step with one line saying
    why, and a plan names the contracts sold apart from those held."""

    def test_the_standard_pair_is_sold_down_to_its_cap(self, monkeypatch, caplog):
        case = _TrimCase()
        with caplog.at_level(logging.INFO):
            (plan,) = case.live(monkeypatch, 10_000, cap=0.10)
        lines = [r.getMessage() for r in caplog.records]
        assert ("Kelly trim sizes on $100.00 = cash $50.00 + open positions $50.00 "
                "(Kalshi's value $50.00; $0.00 at this run's bids)") in lines
        assert ("Kelly trim: a pair is looked at once 7 day(s) have passed since its last "
                "trade, counted in calendar days on the bot's own clock "
                "(America/Los_Angeles), where today is 2026-01-12") in lines
        assert (f"Kelly trim check: {_PAIR_TEXT} (time-series), 30 each, last traded "
                "2026-01-05, 7 day(s) ago, pays 96.4%, $0.91 a pair at the best bids, "
                "may keep 10.0% of $100.00 -> sell 19") in lines
        assert lines[-1] == "Pairs to trim this run: 1 of 1"
        assert _warnings(caplog) == []
        # The plan: the 19 sold, with the 30 held on each leg
        assert plan.title == "Will the rocket launch by Jan 20, 2026?"
        assert (plan.kind, plan.level, plan.count, plan.days_left) == (
            config.SALE_KIND_KELLY_TRIM, None, 19, 13)
        assert [(leg.ticker, leg.side, leg.count, leg.held) for leg in plan.legs] == [
            (_A, "yes", 19, 30), (_B, "no", 19, 30)]
        assert all(leg.market is case.world.markets[leg.ticker] for leg in plan.legs)
        # Each leg's cost is the sold share of what its market cost, fees included
        cost_a = (30 * 0.30 + fee_leg_exact(30, 0.30)) * 19 / 30
        cost_b = (30 * 0.40 + fee_leg_exact(30, 0.40)) * 19 / 30
        assert [leg.cost_dollars for leg in plan.legs] == [pytest.approx(cost_a),
                                                           pytest.approx(cost_b)]
        assert plan.cost_dollars == pytest.approx(cost_a + cost_b)
        # Sold at the best bids, less the fee on each market's sale of 19
        assert plan.ladders == {_A: [[0.42, 100_000.0]], _B: [[0.52, 100_000.0]]}
        assert plan.walked == {_A: (0.42, 0.42), _B: (0.52, 0.52)}
        proceeds = (19 * 0.42 - fee_leg_exact(19, 0.42)) + (19 * 0.52 - fee_leg_exact(19, 0.52))
        assert plan.proceeds_dollars == pytest.approx(proceeds, abs=1e-12)
        assert plan.profits == ((pytest.approx(proceeds - plan.cost_dollars),
                                 pytest.approx(19 * 1.0 - plan.cost_dollars)),)
        # One fills read, each book once, and no candle (no minimum price move)
        assert case.world.fill_reads == 1
        assert case.world.calls["book"] == [_A, _B] and case.world.calls["candles"] == []

    def test_the_count_is_the_shared_rules(self, monkeypatch):
        # config.kelly_trim_count, handed what the books show
        case = _TrimCase()
        (plan,) = case.live(monkeypatch, 10_000, cap=0.10)
        win = config.held_pair_win_prob("time_series", 0.44, 0.58, 0.48, 0.53, 0.8)
        top = 0.42 + 0.52 - config.fee_per_pair_approx(0.42, 0.52)

        def net_sale(pairs):
            return (pairs * 0.42 - fee_leg_exact(pairs, 0.42)
                    + pairs * 0.52 - fee_leg_exact(pairs, 0.52))

        assert plan.count == config.kelly_trim_count(30, 100.0, win, 0.10, top, net_sale).sell

    def test_the_plan_is_one_the_trader_and_the_reporter_read(self, monkeypatch, caplog):
        # The real plan, handed on as a run would: the trader builds its two
        # orders (a dry run sends neither) and the reporter writes its row and record
        from kalshi_betting import reporter, trader

        (plan,) = _TrimCase().live(monkeypatch, 10_000, cap=0.10)
        legs, problem = trader._sale_legs(plan)
        assert problem is None and sorted(leg.ticker for leg in legs) == [_A, _B]
        assert [trader._plan_holding(leg) for leg in legs] == [30, 30]
        with caplog.at_level(logging.INFO):
            [result] = trader.sell_positions(MagicMock(), [plan], dry_run=True)
        assert (result.status, result.sold) == ("simulated", {_A: 19, _B: 19})
        assert ("19 YES contracts (of 30 held) on " + _A) in caplog.text
        assert ("19 NO contracts (of 30 held) on " + _B) in caplog.text
        fees = fee_leg_exact(19, 0.42) + fee_leg_exact(19, 0.52)
        row = reporter._sale_to_row(result, _NOW)
        assert row[17] == ("[sale: YES A / NO B, Kelly trim: 19 of 30 contract pairs, "
                           f"13 days left, fees=${fees:.2f}] ")
        assert row[11:13] == [19, 19] and row[13] == round(plan.cost_dollars, 2)
        [record] = reporter.report_sales([result])
        assert (record.kind, record.level, record.realized_percent) == (
            config.SALE_KIND_KELLY_TRIM, None, None)
        assert [(leg.ticker, leg.held, leg.sold) for leg in record.legs] == [
            (_A, 30, 19), (_B, 30, 19)]
        assert record.profit == round(plan.profits[0][0], 2)

    def test_a_pair_within_its_share_is_kept(self, monkeypatch, caplog):
        case = _TrimCase()
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 100_000) == []
        assert ("$0.91 a pair at the best bids, may keep 61.9% of $1000.00 -> keep"
                in caplog.text)
        assert "Pairs to trim this run: 0 of 1" in caplog.text

    def test_a_lower_cap_or_a_higher_k_sells_a_pair_the_settings_before_kept(
            self, monkeypatch):
        # What config.rebalance_change_warnings warns about: with rebalancing on, a
        # lower cap (20% to 10% of $200) or a higher k (0.7 to 0.8, on a $50
        # portfolio) sells part of a pair the old settings kept
        assert _TrimCase().live(monkeypatch, 20_000, cap=0.20) == []
        (plan,) = _TrimCase().live(monkeypatch, 20_000, cap=0.10)
        assert (plan.kind, plan.count) == (config.SALE_KIND_KELLY_TRIM, 8)
        assert [leg.held for leg in plan.legs] == [30, 30]
        quotes = {"a_now": (0.30, 0.72), "b_now": (0.62, 0.40)}
        assert _TrimCase(**quotes).live(monkeypatch, 5_000, k=0.7) == []
        (plan,) = _TrimCase(**quotes).live(monkeypatch, 5_000, k=0.8)
        assert plan.count == 6 and [leg.held for leg in plan.legs] == [30, 30]

    def test_a_pair_sold_whole_still_names_what_it_held(self, monkeypatch):
        build, value_cents, caps = _TRIM_PARITY_CASES[
            "a time-series pair whose size cap holds less than one pair"]
        (plan,) = build().live(monkeypatch, value_cents, **caps)
        assert [(leg.ticker, leg.side, leg.count, leg.held) for leg in plan.legs] == [
            (_A, "yes", 10, 10), (_B, "no", 10, 10)]
        assert plan.kind == config.SALE_KIND_KELLY_TRIM

    def test_a_larger_size_cap_keeps_one_pair_the_smallest_cap_sells(self, monkeypatch):
        # The same $15 portfolio under a 10% cap may hold $1.50 = 1.66 pairs at
        # $0.9055: one pair kept, 9 of the 10 sold, on both paths
        build, value_cents, _caps = _TRIM_PARITY_CASES[
            "a time-series pair whose size cap holds less than one pair"]
        case = build()
        (plan,) = case.live(monkeypatch, value_cents, cap=0.10)
        assert plan.count == case.backtest(value_cents, cap=0.10)[0].sell == 9

    # ── Switched off, and what stops the run ─────────────────────────────────

    def test_off_reads_nothing_and_checks_nothing(self, monkeypatch, caplog):
        case = _TrimCase()
        # Not even the number of days is checked: a run that does not trim never stops on it
        _with_wait(monkeypatch, 99)
        with caplog.at_level(logging.DEBUG):
            assert case.world.trims(monkeypatch, _trim_settings(on=False)) == []
        assert case.world.calls == _NO_READS and case.world.fill_reads == 0
        assert caplog.records == []

    @pytest.mark.parametrize("days", [True, 7.5, -1, 31, None, "7"])
    def test_a_bad_number_of_days_stops_the_run_before_any_request(self, monkeypatch, days):
        _with_wait(monkeypatch, days)
        case = _TrimCase()
        with pytest.raises(ValueError, match="rebalance_wait_days must be a "
                                             "whole number from 0 to 30"):
            case.live(monkeypatch, 10_000, cap=0.10)
        assert case.world.calls == _NO_READS and case.world.fill_reads == 0

    def test_now_must_carry_a_time_zone(self, monkeypatch):
        with pytest.raises(ValueError, match="timezone-aware"):
            _TrimCase().live(monkeypatch, 10_000, now=_NOW.replace(tzinfo=None))

    @pytest.mark.parametrize("cash", [None, True, -1, float("nan"), float("inf"), "5000"])
    def test_cash_that_is_not_an_amount_is_refused(self, monkeypatch, cash):
        with pytest.raises(ValueError, match="cash_cents must be a finite number"):
            _TrimCase().world.trims(monkeypatch, cash_cents=cash)

    # ── The run-level gates ──────────────────────────────────────────────────

    def test_nothing_held_trims_nothing(self, monkeypatch, caplog):
        world = _World()
        with caplog.at_level(logging.INFO):
            assert world.trims(monkeypatch, positions_value_cents=None) == []
        assert [r.getMessage() for r in caplog.records] == ["Pairs to trim this run: 0 of 0"]
        assert world.fill_reads == 0

    @pytest.mark.parametrize("value", [None, 0, -5, float("nan"), float("inf"), True, "5000"])
    def test_an_unknown_positions_value_trims_nothing(self, monkeypatch, caplog, value):
        # A trim grows as the value shrinks, so a missing value is never read as $0
        case = _TrimCase()
        with caplog.at_level(logging.INFO):
            assert case.world.trims(monkeypatch, positions_value_cents=value) == []
        assert _warnings(caplog) == [
            "Not trimming any held pair this run: Kalshi's value of the open positions is "
            "not known or is not above $0, and a trim sized on too small a value would "
            "sell too much"]
        assert case.world.calls == _NO_READS and case.world.fill_reads == 0

    def test_an_unknown_ladder_trims_nothing(self, monkeypatch, caplog):
        case = _TrimCase()
        labels = case.world.labels()
        labels[_B] = frozenset()
        with caplog.at_level(logging.INFO):
            assert case.world.trims(monkeypatch, labels=labels) == []
        assert (f"Not trimming this run: the ladder of 1 held market(s) is unknown ({_B})"
                in caplog.text)
        assert case.world.calls == _NO_READS and case.world.fill_reads == 0

    # ── A lone leg whose partner has paid out ────────────────────────────────

    def test_a_lone_leg_over_its_cap_is_sold_down_with_its_paid_out_partner(self, monkeypatch,
                                                                          caplog):
        # B held NO alone (129 contracts), its partner (YES on the Jan 18 rung) paid
        # out $0. By hand, at k 0.7 and a 10% cap on $749 ($474 cash + $275 positions):
        #  - the partner reads as its settlement price: YES bid 0, NO bid $1, so its
        #    YES ask is 0, its NO ask 1 and its midpoint 0. B's midpoint is halfway
        #    between its YES ask 0.14 (1 - NO bid 0.86) and its YES bid 0.12: 0.13
        #  - B pays with chance 1 - 0.7 x (0.13 - 0) = 90.9%
        #  - one contract sold at the best bids: B's $0.86 plus the partner's $0, less
        #    the fee 0.07 x 0.86 x 0.14 = $0.008428: $0.851572
        #  - Kelly's hold share (0.909 - 0.851572) / (1 - 0.851572) = 38.7% is above
        #    the 10% cap, so B may keep $74.90: 74.90 / 0.851572 = 87.95 contracts, so
        #    87 kept and 42 to sell
        #  - selling 42 walks no lower than $0.86: 42 x 0.86 = $36.12 less the fee
        #    0.07 x 42 x 0.86 x 0.14 = $0.354, rounded up to $0.36: $35.76, or $0.851429
        #    a contract, at which B may still keep only 87, so 42 it is
        world = _lone_trim(_lone_partner())
        with caplog.at_level(logging.INFO):
            (plan,) = _lone_trims(world, monkeypatch)
        lines = [r.getMessage() for r in caplog.records]
        assert (f"Kelly trim check: {_LONE_TRIM_TEXT} (time-series), 129 contracts, last "
                "traded 2026-01-05, 7 day(s) ago, pays 90.9%, $0.85 a contract at the best "
                "bids, may keep 10.0% of $749.00 -> sell 42") in lines
        assert lines[-2:] == ["Pairs to trim this run: 0 of 0",
                              "Lone legs to trim this run (partner paid out): 1 of 1"]
        assert _warnings(caplog) == []
        assert (plan.kind, plan.level, plan.count, plan.days_left) == (
            config.SALE_KIND_KELLY_TRIM, None, 42, 13)
        assert plan.title == "Will the rocket launch by Jan 25, 2026?"
        # The held leg sells 42 of its 129; the paid-out partner goes with them
        held, partner = plan.legs
        assert (held.ticker, held.side, held.count, held.held) == (_B, "no", 42, 129)
        assert held.market is world.markets[_B]
        assert (partner.ticker, partner.side, partner.count, partner.held) == (
            _SAME_EVENT, "yes", 42, None)
        assert partner.market is None and partner.payout_dollars == 0.0
        assert partner.paid_at == datetime.fromtimestamp(_CK - 3 * _DAY, UTC)
        # Each leg's cost is the share sold of what it cost, fees included: B's
        # $77.40 + $2.17, and the partner's $38.70 + $1.90, each times 42/129
        assert held.cost_dollars == pytest.approx((77.40 + 2.17) * 42 / 129)
        assert partner.cost_dollars == pytest.approx((38.70 + 1.90) * 42 / 129)
        cost = (77.40 + 2.17 + 38.70 + 1.90) * 42 / 129
        assert plan.cost_dollars == pytest.approx(cost)
        # Sold on B's bids alone: no ladder or walk for the partner
        assert plan.ladders == {_B: [[0.86, 100_000.0]]}
        assert plan.walked == {_B: (0.86, 0.86)}
        assert fee_leg_exact(42, 0.86) == 0.36
        assert plan.proceeds_dollars == pytest.approx(42 * 0.86 - 0.36, abs=1e-12)
        assert plan.profits == ((pytest.approx(35.76 - cost, abs=1e-9),
                                 pytest.approx(42 - cost, abs=1e-9)),)
        # The count is the shared rule's, handed the settled partner's prices
        win = config.held_pair_win_prob("time_series", 0.0, 1.0, 0.14, 0.88, 0.7)
        top = 0.86 - config.fee_per_pair_approx(0.0, 0.86)
        assert (win, top) == (pytest.approx(0.909), pytest.approx(0.851572))
        assert config.kelly_trim_count(
            129, 749.0, win, 0.10, top,
            lambda n: n * 0.86 - fee_leg_exact(n, 0.86)).sell == 42
        # Only B's book is read; the partner is found among the settlements
        assert world.calls["book"] == [_B]
        assert world.calls["settlements"] == 1 and world.calls["lookup"] == [_SAME_EVENT]

    def test_a_lone_leg_plan_is_one_the_trader_and_the_reporter_read(self, monkeypatch, caplog):
        # The real plan, handed on as a run would: the trader builds its one
        # order, on the held market alone (a dry run sends none), and the
        # reporter words the row and the record in contracts, not contract pairs
        from kalshi_betting import reporter, trader

        world = _lone_trim(_lone_partner())
        (plan,) = _lone_trims(world, monkeypatch)
        legs, problem = trader._sale_legs(plan)
        assert problem is None and [leg.ticker for leg in legs] == [_B]
        assert [trader._plan_holding(leg) for leg in legs] == [129]
        with caplog.at_level(logging.INFO):
            [result] = trader.sell_positions(MagicMock(), [plan], dry_run=True)
        assert (result.status, result.sold) == ("simulated", {_B: 42})
        assert ("42 NO contracts (of 129 held) on " + _B) in caplog.text
        row = reporter._sale_to_row(result, _NOW)
        assert row[17] == ("[sale: NO A / YES B, Kelly trim: 42 of 129 contracts, "
                           f"13 days left, fees=${fee_leg_exact(42, 0.86):.2f}] ")
        assert row[3:6] == [_B, "(paid out)", _SAME_EVENT]
        assert row[11:13] == [42, ""] and row[13] == round(plan.cost_dollars, 2)
        [record] = reporter.report_sales([result])
        assert (record.kind, record.level, record.realized_percent) == (
            config.SALE_KIND_KELLY_TRIM, None, None)
        # The paid-out partner is no leg of the record: it sold nothing
        assert [(leg.ticker, leg.held, leg.sold) for leg in record.legs] == [(_B, 129, 42)]
        assert record.profit == round(plan.profits[0][0], 2)

    def test_a_lone_leg_within_its_cap_is_kept(self, monkeypatch, caplog):
        # Under a 20% cap B may keep $149.80, 175 contracts: all 129 stay
        world = _lone_trim(_lone_partner())
        with caplog.at_level(logging.INFO):
            assert _lone_trims(world, monkeypatch, cap=0.20) == []
        assert (f"{_LONE_TRIM_TEXT} (time-series), 129 contracts, last traded 2026-01-05, 7 "
                "day(s) ago, pays 90.9%, $0.85 a contract at the best bids, may keep 20.0% of "
                "$749.00 -> keep") in caplog.text
        assert "Lone legs to trim this run (partner paid out): 0 of 1" in caplog.text

    def test_a_lone_leg_whose_partner_won_is_not_trimmed(self, monkeypatch, caplog):
        # The partner settled yes: its YES paid out, so the event happened by Jan 18,
        # and B's NO (no event by Jan 25) cannot win
        world = _lone_trim(_lone_partner(result="yes", revenue=129.0))
        with caplog.at_level(logging.INFO):
            assert _lone_trims(world, monkeypatch) == []
        assert (f"Not trimming {_LONE_HELD_TEXT}: its partner {_SAME_EVENT} paid out on its YES "
                "side, so this leg cannot win") in caplog.text
        assert world.calls["book"] == []

    @pytest.mark.parametrize("settlements, reason", [
        ([], "no paid-out partner"),
        ([_lone_partner(), _settled(_SAME_EVENT_2, _EV_B, yes=129.0)],
         "more than one settled market could be its paid-out partner"),
        ([_lone_partner(at=datetime.fromtimestamp(
            _CK - seller.SALE_PARTNER_MAX_AGE_DAYS * _DAY - 1, UTC))], "no paid-out partner"),
        ([_lone_partner(at=datetime.fromtimestamp(_CK + 60, UTC))],
         "is recorded as settling after now"),
    ], ids=["none", "two", "too old", "after now"])
    def test_a_lone_leg_without_one_paid_out_partner_is_not_trimmed(self, monkeypatch, caplog,
                                                                    settlements, reason):
        world = _lone_trim(*settlements)
        with caplog.at_level(logging.INFO):
            assert _lone_trims(world, monkeypatch) == []
        assert f"Not trimming {_LONE_HELD_TEXT}: " in caplog.text and reason in caplog.text
        assert _warnings(caplog) == []
        # Refused before any order book is read
        assert world.calls["book"] == []
        assert "Lone legs to trim this run (partner paid out): 0 of 1" in caplog.text

    @pytest.mark.parametrize("unreadable, problem", [
        (None, "the account's settlements could not be read"),
        (1, "1 of the account's settlements could not be read, and any of them may be the "
            "partner"),
    ], ids=["the list", "one record"])
    def test_settlements_that_cannot_be_read_trim_no_lone_leg_and_warn_once(
            self, monkeypatch, caplog, unreadable, problem):
        # Two lone legs on two ladders and an exact pair: neither lone leg is trimmed,
        # with one WARNING, and the pair is still judged
        world = _lone_trim(_lone_partner())
        if unreadable is None:
            world.settlements = None
        else:
            world.unreadable = unreadable
        snow = _rung("KXSNOWB-26", "KXSNOWB", "Jan 25, 2026", _B_CLOSE,
                     title="Will it snow by Jan 25, 2026?")
        world.hold(snow, -30.0, 12.0, 0.51)
        world.books["KXSNOWB-26"] = world.books[_B]
        rain = _weather_pair(world, "rain", 30)
        with caplog.at_level(logging.INFO):
            assert _lone_trims(world, monkeypatch) == []
        assert _warnings(caplog) == [
            f"Not trimming any lone leg whose partner has paid out this run: {problem}"]
        assert world.calls["settlements"] == 1
        assert f"Not trimming {_LONE_HELD_TEXT}: {problem}" in caplog.text
        assert f"Not trimming NO KXSNOWB-26 (alone on its ladder): {problem}" in caplog.text
        assert f"Kelly trim check: YES {rain[0]} / NO {rain[1]} (time-series)" in caplog.text
        assert world.calls["book"] == list(rain)
        assert caplog.records[-2].getMessage() == "Pairs to trim this run: 0 of 1"
        assert caplog.records[-1].getMessage() == (
            "Lone legs to trim this run (partner paid out): 0 of 2")

    def test_a_lone_leg_on_the_earlier_market_is_not_trimmed(self, monkeypatch, caplog):
        # A held YES alone (the earlier deadline), its partner B (held NO) settled yes,
        # so it paid $0: what is left is no later market's chance of paying
        world = _World()
        world.hold(_rung(_A, _EV_A, "Jan 20, 2026", _A_CLOSE), 129.0, 38.70, 1.90)
        market_b = _rung(_B, _EV_B, "Jan 25, 2026", _B_CLOSE)
        world.known[_B] = world.lookup[_B] = market_b
        world.settlements = [_settled(_B, _EV_B, yes=0.0, no=129.0, cost=51.60, fees=2.17,
                                      result="yes")]
        world.books[_A] = {"yes": [[0.12, 100_000.0]], "no": [[0.86, 100_000.0]]}
        world.fills = _fills({_A: _BOUGHT})
        with caplog.at_level(logging.INFO):
            assert _lone_trims(world, monkeypatch) == []
        assert (f"Not trimming YES {_A} (alone: NO {_B} paid out $0): a lone leg is trimmed "
                "only as the later market of a time-series pair") in caplog.text
        assert world.calls["book"] == []

    def test_a_same_title_lone_leg_is_not_trimmed(self, monkeypatch, caplog):
        # B held YES alone after its same-title partner A (held NO) settled yes,
        # paying $0. The partner is found, but the two markets are identically
        # worded, so they are no kind a trim reads and the leg is never trimmed
        case = _TrimCase("same_title", sides=_NO_A_YES_B, a_now=(0.50, 0.52),
                         b_now=(0.42, 0.60))
        world = case.world
        del world.positions[_A]
        world.settlements = [_settled(_A, _EV_A, yes=0.0, no=30.0, cost=15.0, result="yes")]
        with caplog.at_level(logging.INFO):
            assert world.trims(monkeypatch, _trim_settings(cap=0.10)) == []
        assert (f"Not trimming YES {_B} (alone: NO {_A} paid out $0): its two markets cannot "
                "be shown to be a time-series pair held this way round, so its chance of "
                "paying cannot be read") in caplog.text
        assert "Kelly trim check" not in caplog.text
        # Refused before any order book is read
        assert world.calls["book"] == []
        assert "Lone legs to trim this run (partner paid out): 0 of 1" in caplog.text
        # The two markets are no kind, whichever side each is held on
        assert seller.held_pair_kind(world.markets[_B], world.markets[_A]) is None
        assert seller.held_pair_kind(world.markets[_A], world.markets[_B]) is None

    def test_a_lone_leg_trimmed_before_is_trimmed_again_with_its_partners_share(
            self, monkeypatch, caplog):
        # An earlier trim left B holding 86 of the 129 its partner settled with. By hand,
        # under a 5% cap B may keep $37.45: 37.45 / 0.851572 = 43.98 contracts, so 43
        # kept and 43 to sell (selling 43 returns 43 x 0.86 less a $0.37 fee, $0.851395 a
        # contract, at which it may still keep only 43)
        world = _lone_trim(_lone_partner(), count=86, exposure=51.60)
        with caplog.at_level(logging.INFO):
            (plan,) = _lone_trims(world, monkeypatch, cap=0.05)
        assert (f"Kelly trim check: {_LONE_TRIM_TEXT} (time-series), 86 contracts, " in
                caplog.text)
        assert "may keep 5.0% of $749.00 -> sell 43" in caplog.text
        held, partner = plan.legs
        assert (held.count, held.held) == (43, 86)
        assert held.cost_dollars == pytest.approx((51.60 + 2.17) * 43 / 86)
        # The partner's 129 settled contracts, 43 of them going with the 43 sold
        assert (partner.ticker, partner.count) == (_SAME_EVENT, 43)
        assert partner.cost_dollars == pytest.approx((38.70 + 1.90) * 43 / 129)
        assert partner.payout_dollars == 0.0
        assert fee_leg_exact(43, 0.86) == 0.37
        assert plan.proceeds_dollars == pytest.approx(43 * 0.86 - 0.37, abs=1e-12)

    def test_a_lone_leg_whose_partner_sold_some_before_paying_out_is_trimmed(
            self, monkeypatch, caplog):
        # B holds 128 NO; its partner's record lists 180 YES and 52 NO bought, so it
        # held 128 YES when it paid out $0. By hand, as for the standard lone leg: B
        # pays with chance 90.9%, one contract fetches $0.851572 at the best bids, and
        # under the 10% cap B may keep $74.90: 74.90 / 0.851572 = 87.95, so 87 kept and
        # 41 to sell (selling 41 returns 41 x 0.86 less a $0.35 fee, $0.851463 a
        # contract, at which it may still keep only 87)
        world = _lone_trim(_starship(), count=128, exposure=76.80, fees=2.16)
        with caplog.at_level(logging.INFO):
            (plan,) = _lone_trims(world, monkeypatch)
        assert (f"Kelly trim check: {_LONE_TRIM_TEXT} (time-series), 128 contracts, last "
                "traded 2026-01-05, 7 day(s) ago, pays 90.9%, $0.85 a contract at the best "
                "bids, may keep 10.0% of $749.00 -> sell 41") in caplog.text
        held, partner = plan.legs
        assert (held.ticker, held.count, held.held) == (_B, 41, 128)
        assert held.cost_dollars == pytest.approx((76.80 + 2.16) * 41 / 128)
        # 41 YES at the average cost of the 180 bought: ($3.47 + $0.2738) x 41 / 180
        # = $0.852754; and 41/128 of the $0 paid
        assert (partner.ticker, partner.side, partner.count) == (_SAME_EVENT, "yes", 41)
        assert partner.cost_dollars == pytest.approx((3.47 + 0.2738) * 41 / 180)
        assert partner.cost_dollars == pytest.approx(0.852754, abs=1e-6)
        assert partner.payout_dollars == 0.0
        assert fee_leg_exact(41, 0.86) == 0.35
        assert plan.proceeds_dollars == pytest.approx(41 * 0.86 - 0.35, abs=1e-12)
        assert config.kelly_trim_count(
            128, 749.0, config.held_pair_win_prob("time_series", 0.0, 1.0, 0.14, 0.88, 0.7),
            0.10, 0.86 - config.fee_per_pair_approx(0.0, 0.86),
            lambda n: n * 0.86 - fee_leg_exact(n, 0.86)).sell == 41

    def test_a_lone_leg_trimmed_before_takes_a_two_sided_partner_in_the_wider_search(
            self, monkeypatch, caplog):
        # An earlier trim left B holding 86 of the 128 YES its partner held at the
        # payout (180 bought, 52 sold). As for the one-sided partner, under a 5% cap
        # 43 are kept and 43 sold; the partner's share is 43 of the 180 bought
        world = _lone_trim(_starship(), count=86, exposure=51.60)
        with caplog.at_level(logging.INFO):
            (plan,) = _lone_trims(world, monkeypatch, cap=0.05)
        assert "may keep 5.0% of $749.00 -> sell 43" in caplog.text
        held, partner = plan.legs
        assert (held.count, held.held) == (43, 86)
        assert (partner.ticker, partner.count) == (_SAME_EVENT, 43)
        # ($3.47 + $0.2738) x 43 / 180 = $0.894352
        assert partner.cost_dollars == pytest.approx((3.47 + 0.2738) * 43 / 180)
        assert partner.payout_dollars == 0.0

    def test_a_lone_leg_whose_two_sided_partner_does_not_add_up_is_not_trimmed(
            self, monkeypatch, caplog):
        world = _lone_trim(_starship(revenue_dollars=52.0), count=128, exposure=76.80,
                           fees=2.16)
        with caplog.at_level(logging.INFO):
            assert _lone_trims(world, monkeypatch) == []
        assert (f"Not trimming {_LONE_HELD_TEXT}: its partner {_SAME_EVENT} lists contracts "
                "bought on both sides (180 YES, 52 NO), and its payout ($52.00) does not "
                "match the 128 YES held when it paid out, so what was held cannot be "
                "read") in caplog.text
        assert world.calls["book"] == []

    def test_a_lone_legs_wait_counts_a_later_fill_on_its_ladder(self, monkeypatch, caplog):
        # A, the rocket question at Jan 20, is in the run's market list (not held) and
        # traded yesterday: a market the finder could pair B with, so B's last trade
        # is yesterday's, for the trim as for the add-on
        world = _lone_trim(_lone_partner())
        world.list(_rung(_A, _EV_A, "Jan 20, 2026", _A_CLOSE))
        world.fills = _fills({_A: _NOW - timedelta(days=1), _B: _BOUGHT})
        with caplog.at_level(logging.INFO):
            assert _lone_trims(world, monkeypatch) == []
        assert (f"Not trimming {_LONE_HELD_TEXT}: it last traded 2026-01-11, 1 day(s) ago, and "
                "a trim waits until 7 day(s) have passed since a pair's last trade"
                in caplog.text)
        assert world.calls["settlements"] == 0 and world.calls["book"] == []
        # plan_add_ons names the same day for the same lone leg
        pattern = re.compile(r"it last traded \S+, -?\d+ day\(s\) ago")
        trimmed = pattern.findall(caplog.text)
        caplog.clear()
        pairs = held_pairs(dict(world.positions), world.labels(), dict(world.markets),
                           log=False)
        with caplog.at_level(logging.INFO):
            assert seller.plan_add_ons(MagicMock(), pairs, dict(world.markets),
                                       settings=_trim_settings(), now=_NOW) == {}
        assert pattern.findall(caplog.text) == trimmed == [
            "it last traded 2026-01-11, 1 day(s) ago"]

    @pytest.mark.parametrize("no_ask_then, prices, trims", [
        (0.92, "price $0.92 then, $0.88 now (-4c, minimum 10c)", False),
        (0.76, "price $0.76 then, $0.88 now (+12c, minimum 10c)", True),
    ])
    def test_a_lone_legs_price_move_is_its_own_markets(self, monkeypatch, caplog, no_ask_then,
                                                       prices, trims):
        # B's NO ask is 0.88 now (1 - its YES bid 0.12). The paid-out partner counts as
        # 0 then and now, so its payout is never a move
        world = _lone_trim(_lone_partner())
        world.candles = {_B: [_candle(_FIRST, 0.10, no_ask_then), _candle(_CK, 0.14, 0.88)]}
        with caplog.at_level(logging.INFO):
            plans = _lone_trims(world, monkeypatch, min_move=0.10)
        if trims:
            assert [plan.count for plan in plans] == [42]
            assert (f"129 contracts, last traded 2026-01-05, 7 day(s) ago, {prices}, pays "
                    "90.9%") in caplog.text
        else:
            assert plans == []
            assert (f"Not trimming {_LONE_TRIM_TEXT}: its price has not moved by the minimum "
                    f"since it last traded: {prices}") in caplog.text
        # Only B's own price then was read
        assert [call[0] for call in world.calls["candles"]] == [_B]

    def test_a_lone_leg_with_no_fill_listed_is_not_trimmed_with_a_minimum(self, monkeypatch,
                                                                          caplog):
        world = _lone_trim(_lone_partner())
        world.fills = _fills()
        with caplog.at_level(logging.INFO):
            assert _lone_trims(world, monkeypatch, min_move=0.10) == []
        assert (f"Not trimming {_LONE_TRIM_TEXT}: no fill is listed on its market or its "
                "ladder, so its price when it last traded cannot be read, and a minimum "
                "price move is set") in caplog.text
        assert world.calls["candles"] == []
        # A fill listed, but B's price history cannot be read: no price then
        world.fills = _fills({_B: _BOUGHT})
        world.candles = {}
        caplog.clear()
        with caplog.at_level(logging.INFO):
            assert _lone_trims(world, monkeypatch, min_move=0.10) == []
        assert (f"Not trimming {_LONE_TRIM_TEXT}: the NO ask on {_B} when it last traded "
                "(2026-01-05) cannot be read") in caplog.text
        assert [call[0] for call in world.calls["candles"]] == [_B]

    def test_a_yes_bid_of_one_cent_on_a_lone_leg_is_not_trimmed(self, monkeypatch, caplog):
        # The partner's settled YES bid of 0 is no quote a candle must show; B's own
        # YES bid of 1c is
        world = _lone_trim(_lone_partner(), yes_bid=0.01)
        with caplog.at_level(logging.INFO):
            assert _lone_trims(world, monkeypatch) == []
        assert (f"Not trimming {_LONE_TRIM_TEXT}: the best YES bid on {_B} ($0.0100) is one "
                "the hourly price history cannot show") in caplog.text

    def test_a_lone_leg_is_not_sold_into_a_gap_under_its_best_bid(self, monkeypatch):
        # One contract at the best bid, then nothing until 20c: only that one is sold
        world = _lone_trim(_lone_partner())
        world.books[_B]["no"] = [[0.86, 1.0], [0.20, 100_000.0]]
        (plan,) = _lone_trims(world, monkeypatch)
        assert plan.count == 1 and [leg.count for leg in plan.legs] == [1, 1]
        assert plan.ladders == {_B: [[0.86, 1.0]]} and plan.walked == {_B: (0.86, 0.86)}
        assert plan.proceeds_dollars == pytest.approx(0.86 - fee_leg_exact(1, 0.86))

    def test_a_lone_leg_worth_more_than_every_open_position_stops_every_trim(
            self, monkeypatch, caplog):
        world = _lone_trim(_lone_partner())
        top = 0.86 - config.fee_per_pair_approx(0.0, 0.86)
        with caplog.at_level(logging.INFO):
            assert _lone_trims(world, monkeypatch, positions_cents=10_000) == []
        assert _warnings(caplog) == [
            "Not trimming any held pair this run, including any marked '-> sell' above: "
            f"{_LONE_TRIM_TEXT} alone would fetch ${129 * top:.2f} at its best bids (129 "
            f"contracts at ${top:.2f} each), more than the $100.00 all open positions are "
            "valued at, so that value cannot be right, and a trim sized on too small a value "
            "would sell too much"]
        assert caplog.records[-1].getMessage() == (
            "Lone legs to trim this run (partner paid out): 0 of 1")
        # Beside a pair, each alone under the $120 the open positions are valued at but
        # together over it: no trim either
        world = _lone_trim(_lone_partner())
        _weather_pair(world, "rain", 30)
        pair_top = 0.42 + 0.52 - config.fee_per_pair_approx(0.42, 0.52)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            assert _lone_trims(world, monkeypatch, positions_cents=12_000) == []
        (warning,) = _warnings(caplog)
        assert (f"the 2 positions whose order books were read would fetch "
                f"${129 * top + 30 * pair_top:.2f} at their best bids together, more than the "
                "$120.00 all open positions are valued at") in warning
        # Each alone over the $20 the open positions are valued at (the pair's bids not in
        # the market list, so its value at this run's bids is $0): the second is counted
        # as one more position, since one of the two is a lone leg
        world = _lone_trim(_lone_partner())
        _weather_pair(world, "rain", 30, quotes=False)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            assert _lone_trims(world, monkeypatch, positions_cents=2_000) == []
        (warning,) = _warnings(caplog)
        assert ("more than the $20.00 all open positions are valued at (and 1 more "
                "position(s) alike), so that value cannot be right") in warning

    def test_a_lone_leg_picked_for_a_take_profit_sale_is_not_looked_at(self, monkeypatch,
                                                                       caplog):
        world = _lone_trim(_lone_partner())
        with caplog.at_level(logging.INFO):
            assert _lone_trims(world, monkeypatch, skip=frozenset({_B})) == []
        assert (f"Not trimming {_LONE_HELD_TEXT}: it is picked for a take-profit sale this run"
                in caplog.text)
        assert caplog.records[-1].getMessage() == "Pairs to trim this run: 0 of 0"
        assert world.calls == _NO_READS and world.fill_reads == 0

    def test_the_summary_counts_pairs_and_lone_legs_apart(self, monkeypatch, caplog):
        # Under a 5% cap both the rain pair (60 each) and the lone leg are sold down
        world = _lone_trim(_lone_partner())
        _weather_pair(world, "rain", 60)
        with caplog.at_level(logging.INFO):
            plans = _lone_trims(world, monkeypatch, cap=0.05)
        assert len(plans) == 2
        assert [r.getMessage() for r in caplog.records][-2:] == [
            "Pairs to trim this run: 1 of 1",
            "Lone legs to trim this run (partner paid out): 1 of 1"]
        # With no lone leg held, the lone legs' line is not logged at all
        del world.positions[_B]
        caplog.clear()
        with caplog.at_level(logging.INFO):
            assert len(_lone_trims(world, monkeypatch, cap=0.05)) == 1
        assert caplog.records[-1].getMessage() == "Pairs to trim this run: 1 of 1"
        assert "Lone legs to trim" not in caplog.text

    @pytest.mark.parametrize("skip", [frozenset({_A}), frozenset({_B}), frozenset({_A, _B, "X"})])
    def test_a_pair_picked_for_a_take_profit_sale_is_not_looked_at(self, monkeypatch, caplog,
                                                                    skip):
        case = _TrimCase()
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10, skip=skip) == []
        assert (f"Not trimming {_PAIR_TEXT}: it is picked for a take-profit sale this run"
                in caplog.text)
        assert "Pairs to trim this run: 0 of 0" in caplog.text
        assert case.world.calls == _NO_READS and case.world.fill_reads == 0
        # A ticker of another position skips nothing
        assert case.live(monkeypatch, 10_000, cap=0.10, skip=frozenset({"X"}))

    def test_unreadable_fills_trim_nothing(self, monkeypatch, caplog):
        case = _TrimCase()
        case.world.fills = None
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10) == []
        assert _warnings(caplog) == [
            "Not trimming any held pair this run: the account's fills could not be read, "
            "so when each pair last traded is not known"]
        assert "Pairs to trim this run: 0 of 1" in caplog.text
        assert case.world.fill_reads == 1 and case.world.calls == _NO_READS

    def test_an_empty_fills_list_trims_nothing(self, monkeypatch, caplog):
        case = _TrimCase()
        case.world.fills = _fills(oldest=None)
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10) == []
        assert _warnings(caplog) == [
            "Not trimming any held pair this run: the account's fills list is empty, so a "
            "trade in the last 7 day(s) cannot be ruled out"]
        assert case.world.calls == _NO_READS

    @pytest.mark.parametrize("days_back, trims", [(3, False), (6, False), (7, True), (30, True)])
    def test_the_fills_list_must_reach_back_past_the_wait(self, monkeypatch, caplog,
                                                          days_back, trims):
        # With no fill listed, the pair last traded no later than the list's
        # oldest fill, so the list must start at least 7 days back
        case = _TrimCase()
        case.world.fills = _fills(oldest=_NOW - timedelta(days=days_back))
        with caplog.at_level(logging.INFO):
            plans = case.live(monkeypatch, 10_000, cap=0.10)
        assert bool(plans) == trims
        start = (_NOW - timedelta(days=days_back)).astimezone(_PACIFIC).date()
        if trims:
            assert f"30 each, no fill listed (the fills list starts {start}), pays" in caplog.text
        else:
            assert _warnings(caplog) == [
                f"Not trimming any held pair this run: the account's fills list starts {start} "
                f"on the bot's own clock, fewer than 7 day(s) ago, so a trade in the last 7 "
                "day(s) cannot be ruled out"]
            assert case.world.calls == _NO_READS

    def test_the_fills_lists_start_is_a_day_on_the_bots_own_clock(self, monkeypatch, caplog):
        # 01:00 UTC on January 6 is still January 5 in Los Angeles: seven days
        # before a run on the 12th there, though only six UTC dates before it
        case = _TrimCase()
        case.world.fills = _fills(oldest=datetime(2026, 1, 6, 1, tzinfo=UTC))
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10)
        assert "no fill listed (the fills list starts 2026-01-05)" in caplog.text

    # ── The wait, per pair ───────────────────────────────────────────────────

    @pytest.mark.parametrize("market", [_A, _B])
    def test_a_fill_on_either_market_six_days_ago_blocks(self, monkeypatch, caplog, market):
        case = _TrimCase()
        recent = _NOW - timedelta(days=6)
        case.world.fills = _fills({_A: _BOUGHT, _B: _BOUGHT, market: recent})
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10) == []
        assert (f"Not trimming {_PAIR_TEXT}: it last traded 2026-01-06, 6 day(s) ago, and a "
                "trim waits until 7 day(s) have passed since a pair's last trade"
                in caplog.text)
        assert case.world.calls["book"] == []
        # Seven days ago on that market: trimmed
        case.world.fills = _fills({_A: _BOUGHT, _B: _BOUGHT, market: _NOW - timedelta(days=7)})
        assert case.live(monkeypatch, 10_000, cap=0.10)

    def test_a_fill_listed_on_one_market_alone_is_the_pairs_last_trade(self, monkeypatch,
                                                                       caplog):
        case = _TrimCase()
        case.world.fills = _fills({_B: _NOW - timedelta(days=9)})
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10)
        assert "30 each, last traded 2026-01-03, 9 day(s) ago, pays" in caplog.text

    def test_a_fill_dated_after_the_run_blocks(self, monkeypatch, caplog):
        case = _TrimCase()
        case.world.fills = _fills({_A: _NOW + timedelta(days=1)})
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10) == []
        assert ("it last traded 2026-01-13, after today (2026-01-12) on the bot's own clock"
                in caplog.text)

    def test_a_wait_of_eight_days_blocks_a_fill_seven_days_old(self, monkeypatch):
        _with_wait(monkeypatch, 8)
        case = _TrimCase()
        assert case.live(monkeypatch, 10_000, cap=0.10) == []
        assert case.live(monkeypatch, 10_000, cap=0.10, now=_NOW + timedelta(days=1))
        # config's own number is not what the seller reads: the run's settings are
        assert config.REBALANCE_MIN_DAYS_SINCE_TRADE == 7

    @pytest.mark.parametrize("wait, trims", [(1, True), (2, True), (3, True), (7, False)])
    def test_each_wait_a_saved_file_can_hold_is_the_one_counted(self, monkeypatch, wait,
                                                                 trims):
        # Last traded 3 days before the run: the run's own wait decides, 1, 2 or 3
        # days letting the trim through and 7 holding it back
        case = _TrimCase()
        three_days_ago = _NOW - timedelta(days=3)
        case.world.fills = _fills({_A: three_days_ago, _B: three_days_ago},
                                  oldest=_NOW - timedelta(days=30))
        real = _trim_settings
        monkeypatch.setitem(globals(), "_trim_settings",
                            lambda **kwargs: dc_replace(real(**kwargs), rebalance_wait_days=wait))
        assert bool(case.live(monkeypatch, 10_000, cap=0.10)) == trims

    def test_no_wait_asks_for_no_fills(self, monkeypatch, caplog):
        _with_wait(monkeypatch, 0)
        case = _TrimCase()
        # Traded a minute ago, and the fills list could not even be read
        case.world.fills = None
        with caplog.at_level(logging.INFO):
            (plan,) = case.live(monkeypatch, 10_000, cap=0.10)
        assert plan.count == 19 and case.world.fill_reads == 0
        assert f"Kelly trim check: {_PAIR_TEXT} (time-series), 30 each, no wait, pays" in (
            caplog.text)
        assert "a pair is looked at once" not in caplog.text

    # ── The value a trim is sized on ─────────────────────────────────────────

    @pytest.mark.parametrize("share", [0.10, 0.50])
    def test_a_kalshi_value_below_the_bids_is_raised_to_them(self, monkeypatch, caplog, share):
        # Three pairs, 450 contracts a side in all, worth $423 at the market
        # list's bids (0.42 YES, 0.52 NO). Kalshi values them at a tenth, or half
        world = _World()
        world.fills = _fills()
        held = {"hail": 200, "rain": 100, "snow": 150}
        for name, n in held.items():
            _weather_pair(world, name, n)
        floor = 450 * 0.42 + 450 * 0.52
        cash = 100_000
        settings = _trim_settings(cap=0.05)
        with caplog.at_level(logging.INFO):
            low = world.trims(monkeypatch, settings, cash_cents=cash,
                              positions_value_cents=int(floor * 100 * share))
        assert _warnings(caplog) == [
            f"Kalshi's value of the open positions (${floor * share:.2f}) is below what they "
            f"would fetch at this run's bids (${floor:.2f}): the Kelly trim is sized on the "
            "larger, so it can only sell less"]
        assert (f"Kelly trim sizes on ${cash / 100 + floor:.2f} = cash $1000.00 + open "
                f"positions ${floor:.2f} (Kalshi's value ${floor * share:.2f}; ${floor:.2f} "
                "at this run's bids)") in caplog.text
        # The same trims as when Kalshi's value matches the bids (a cent over, so
        # no warning)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            at_floor = world.trims(monkeypatch, settings, cash_cents=cash,
                                   positions_value_cents=math.ceil(floor * 100) + 1)
        assert _warnings(caplog) == []
        assert [(p.legs[0].ticker, p.count) for p in low] == [
            (p.legs[0].ticker, p.count) for p in at_floor]
        # ... which is what the shared rule sells of each pair at cash plus the floor
        value = cash / 100 + floor
        assert [p.count for p in low] == [_weather_sell(n, value, 0.05) for n in held.values()]
        # Sized on Kalshi's lower value, every pair would sell more
        understated = cash / 100 + floor * share
        for plan, n in zip(low, held.values(), strict=True):
            assert 0 < plan.count < _weather_sell(n, understated, 0.05) < n

    def test_a_pair_worth_more_than_every_open_position_stops_every_trim(self, monkeypatch,
                                                                         caplog):
        # The rain pair would trim. The snow pair has no quotes on the market list
        # (so its value there is $0), but its books put it alone at about $36,
        # above the $30 Kalshi gives all open positions: that value cannot be right
        world = _World()
        world.fills = _fills()
        _weather_pair(world, "rain", 30)
        _weather_pair(world, "snow", 40, quotes=False)
        settings = _trim_settings(cap=0.05)
        with caplog.at_level(logging.INFO):
            assert world.trims(monkeypatch, settings, cash_cents=5_000,
                               positions_value_cents=3_000) == []
        (warning,) = _warnings(caplog)
        top = 0.42 + 0.52 - config.fee_per_pair_approx(0.42, 0.52)
        assert warning == (
            "Not trimming any held pair this run, including any marked '-> sell' above: YES "
            f"KXSNOW20-26 / NO KXSNOW25-26 alone would fetch ${40 * top:.2f} at its best bids "
            f"(40 contract pairs at ${top:.2f} each), more than the $30.00 all open positions "
            "are valued at, so that value cannot be right, and a trim sized on too small a "
            "value would sell too much")
        assert "Pairs to trim this run: 0 of 2" in caplog.text
        # The rain pair's check line still reads "-> sell"; the WARNING says no
        # such verdict stands
        assert "YES KXRAIN20-26 / NO KXRAIN25-26 (time-series), 30 each" in caplog.text
        assert "-> sell" in caplog.text
        # With a value that covers both pairs (about $63 at their best bids), both trim
        assert len(world.trims(monkeypatch, settings, cash_cents=5_000,
                               positions_value_cents=6_400)) == 2

    def test_a_held_same_title_pair_never_counts_in_the_value_check(self, monkeypatch,
                                                                     caplog):
        # The rain pair would trim on the $30 Kalshi gives all open positions. Beside
        # it, a held same-title pair (one question on two series, NO on ST-A and YES
        # on ST-B, 60 each) with no quotes on the market list, whose books alone
        # would fetch about $57, more than that value. It stops at its kind before
        # any book is read, so its bids never reach the value check: the rain pair
        # trims, and no WARNING cancels it
        world = _World()
        world.fills = _fills()
        rain = _weather_pair(world, "rain", 30)
        for ticker, event, count in (("ST-A", "KXSTA-26", -60), ("ST-B", "KXSTB-26", 60)):
            market = ApiMarket(ticker=ticker, event_ticker=event, title="Who wins the game?",
                               subtitle="Team A", status="active", close_time=_B_CLOSE)
            world.hold(market, count, 60 * 0.45, 0.60)
            world.books[ticker] = {"yes": [["0.48", "100000"]], "no": [["0.50", "100000"]]}
        # Its two held sides' best bids (0.50 NO on ST-A, 0.48 YES on ST-B) after the fee
        top = 0.50 + 0.48 - config.fee_per_pair_approx(0.50, 0.48)
        assert 60 * top > 30
        with caplog.at_level(logging.INFO):
            plans = world.trims(monkeypatch, _trim_settings(cap=0.05), cash_cents=5_000,
                                positions_value_cents=3_000)
        assert [plan.legs[0].ticker for plan in plans] == [rain[0]]
        assert _warnings(caplog) == []
        assert ("Not trimming NO ST-A / YES ST-B: its two markets cannot be shown to be a "
                "time-series pair held this way round") in caplog.text
        assert not {"ST-A", "ST-B"} & set(world.calls["book"])

    def test_a_minimum_price_move_never_lets_through_a_trim_the_value_guard_stops(
            self, monkeypatch, caplog):
        # The snow pair alone fetches about $36, above the $30 all open positions
        # are valued at, so nothing trims. A minimum price move may only hold trims
        # back: holding the snow pair (no move) back must not let the rain pair
        # (up 20c) trim on that bad value
        world = _World()
        rain = _weather_pair(world, "rain", 30)
        snow = _weather_pair(world, "snow", 40, quotes=False)
        world.fills = _fills(dict.fromkeys((*rain, *snow), _BOUGHT))
        world.candles = {rain[0]: [_candle(_FIRST, 0.34, 0.68)],
                         rain[1]: [_candle(_FIRST, 0.58, 0.43)],
                         snow[0]: [_candle(_FIRST, 0.44, 0.58)],
                         snow[1]: [_candle(_FIRST, 0.48, 0.53)]}
        sized = {"cash_cents": 5_000, "positions_value_cents": 3_000}
        assert world.trims(monkeypatch, _trim_settings(cap=0.05), **sized) == []
        caplog.clear()
        with caplog.at_level(logging.INFO):
            assert world.trims(monkeypatch, _trim_settings(cap=0.05, min_move=0.10),
                               **sized) == []
        (warning,) = _warnings(caplog)
        assert "YES KXSNOW20-26 / NO KXSNOW25-26 alone would fetch" in warning
        assert "so that value cannot be right" in warning
        assert "Pairs to trim this run: 0 of 2" in caplog.text
        # On a value that covers both pairs, the minimum holds the snow pair back
        # and only the rain pair trims
        plans = world.trims(monkeypatch, _trim_settings(cap=0.05, min_move=0.10),
                            cash_cents=5_000, positions_value_cents=6_400)
        assert [plan.legs[0].ticker for plan in plans] == [rain[0]]

    def test_a_crossed_book_on_the_outsized_pair_still_stops_every_trim(self, monkeypatch,
                                                                        caplog):
        world = _World()
        world.fills = _fills()
        _weather_pair(world, "rain", 30)
        snow = _weather_pair(world, "snow", 40, quotes=False)
        # A NO bid of 0.60 beside the YES bid of 0.42: the YES ask sits under its own
        # bid, so the snow pair's chance cannot be read
        world.books[snow[0]]["no"] = [["0.60", "100000"]]
        with caplog.at_level(logging.INFO):
            assert world.trims(monkeypatch, _trim_settings(cap=0.05), cash_cents=5_000,
                               positions_value_cents=3_000) == []
        (warning,) = _warnings(caplog)
        assert "YES KXSNOW20-26 / NO KXSNOW25-26 alone would fetch" in warning
        assert "so that value cannot be right" in warning

    def test_pairs_together_worth_more_than_every_open_position_stop_every_trim(
            self, monkeypatch, caplog):
        # Three pairs with no quotes on the market list: each alone fetches about
        # $27 at its best bids, under the $30 Kalshi gives all open positions, but
        # together about $81. Sized on that bad value, each would sell too much
        world = _World()
        world.fills = _fills()
        for name in ("hail", "rain", "snow"):
            _weather_pair(world, name, 30, quotes=False)
        top = 0.42 + 0.52 - config.fee_per_pair_approx(0.42, 0.52)
        assert 30 * top < 30 < 3 * 30 * top
        with caplog.at_level(logging.INFO):
            assert world.trims(monkeypatch, _trim_settings(cap=0.05), cash_cents=50_000,
                               positions_value_cents=3_000) == []
        (warning,) = _warnings(caplog)
        assert warning == (
            "Not trimming any held pair this run, including any marked '-> sell' above: the "
            f"3 pairs whose order books were read would fetch ${90 * top:.2f} at their best "
            "bids together, more than the $30.00 all open positions are valued at, so that "
            "value cannot be right, and a trim sized on too small a value would sell too much")
        assert "Pairs to trim this run: 0 of 3" in caplog.text
        # Each pair alone passed the value check, so all three were judged ("-> sell 1"
        # on $530); the WARNING cancels those verdicts
        checks = [r.getMessage() for r in caplog.records
                  if r.getMessage().startswith("Kelly trim check: ")]
        assert len(checks) == 3 and all(check.endswith("-> sell 1") for check in checks)
        # With $100 of cash and a value that covers all three ($82), each trims by
        # the shared rule on $182, selling less than it would on the understated $130
        plans = world.trims(monkeypatch, _trim_settings(cap=0.05), cash_cents=10_000,
                            positions_value_cents=8_200)
        sold = _weather_sell(30, 182.0, 0.05)
        assert [plan.count for plan in plans] == [sold] * 3
        assert 0 < sold < _weather_sell(30, 130.0, 0.05)

    # ── Each step of one pair ────────────────────────────────────────────────

    def test_a_count_that_is_not_whole_is_not_trimmed(self, monkeypatch, caplog):
        case = _TrimCase()
        case.world.positions[_A] = HeldPosition(_A, 30.5, 9.15, 0.45)
        case.world.positions[_B] = HeldPosition(_B, -30.5, 12.2, 0.51)
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10) == []
        assert (f"Not trimming {_PAIR_TEXT}: its count 30.5 is not a whole number of "
                "contracts") in caplog.text

    def test_a_market_missing_from_the_market_list_is_not_trimmed(self, monkeypatch, caplog):
        case = _TrimCase()
        del case.world.markets[_B]
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10) == []
        assert f"Not trimming {_PAIR_TEXT}: {_B} is not in this run's market list" in caplog.text
        assert case.world.calls["book"] == []

    def test_a_pair_whose_kind_cannot_be_read_is_not_trimmed(self, monkeypatch, caplog):
        # NO on the earlier deadline and YES on the later: no pair the bot buys
        case = _TrimCase()
        case.world.positions[_A] = HeldPosition(_A, -30.0, 9.0, 0.45)
        case.world.positions[_B] = HeldPosition(_B, 30.0, 12.0, 0.51)
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10) == []
        assert (f"Not trimming NO {_A} / YES {_B}: its two markets cannot be shown to be a "
                "time-series pair held this way round, so its chance of paying cannot be "
                "read") in caplog.text
        assert case.world.calls["book"] == []

    @pytest.mark.parametrize("a_now, b_now, n, positions_cents, value_cents, cap, twin_sells", [
        # NO on A (best NO bid 0.50) and YES on B (best YES bid 0.40), 30 of
        # each, worth $25.97 at those bids: past a 20% cap of a $100 portfolio
        ((0.50, 0.52), (0.42, 0.60), 30, 5_000, 10_000, 0.20, "part"),
        # NO on A (best NO bid 0.52) and YES on B (best YES bid 0.42), 10 of
        # each, worth $9.05 at those bids: a 5% cap of a $15 portfolio holds
        # less than one pair
        ((0.48, 0.53), (0.44, 0.58), 10, 1_000, 1_500, 0.05, "all"),
    ], ids=["past its size cap", "a size cap that holds less than one pair"])
    def test_an_exact_held_same_title_pair_is_never_trimmed(
            self, monkeypatch, caplog, a_now, b_now, n, positions_cents, value_cents, cap,
            twin_sells):
        # One question listed on two series, held NO on A and YES on B, both
        # closing at one moment, last traded 7 days ago. Two identically
        # worded markets are no kind a trim reads, so the pair is never
        # trimmed, and no order book is read for it
        case = _TrimCase("same_title", sides=_NO_A_YES_B, a_now=a_now, b_now=b_now, n=n,
                         positions_cents=positions_cents)
        # The backtest's trim keeps it too: a pair of any type but time-series
        # has no chance of paying it can read (config.held_pair_win_prob)
        assert case.backtest(value_cents, cap=cap)[0].sell == 0
        # Control: the same position held as a time-series pair (two
        # deadlines; the market held YES is the earlier, at the quotes and
        # price of B here, and the market held NO the later, at A's), with the
        # same counts and portfolio value. Live trims it under these very
        # settings, part of it or all, so the position is one a trim acts on:
        # live leaves the same-title pair alone for its identical wording alone
        twin = _TrimCase(a_now=b_now, b_now=a_now, n=n, positions_cents=positions_cents,
                         price_a=0.40, price_b=0.30)
        (plan,) = twin.live(monkeypatch, value_cents, cap=cap)
        assert (0 < plan.count < n) if twin_sells == "part" else plan.count == n
        # ... while under those settings the same-title pair is not trimmed
        assert case.live(monkeypatch, value_cents, cap=cap) == []
        caplog.clear()
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000) == []
        assert (f"Not trimming NO {_A} / YES {_B}: its two markets cannot be shown to be a "
                "time-series pair held this way round, so its chance of paying cannot be "
                "read") in caplog.text
        assert "Kelly trim check" not in caplog.text
        assert "Pairs to trim this run: 0 of 1" in caplog.text
        assert case.world.calls["book"] == []
        assert seller.held_pair_kind(case.world.markets[_B], case.world.markets[_A]) is None

    def test_a_book_that_cannot_be_read_is_not_trimmed(self, monkeypatch, caplog):
        case = _TrimCase()
        del case.world.books[_B]
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10) == []
        assert f"Not trimming {_PAIR_TEXT}: the order book of {_B} could not be read" in (
            caplog.text)

    @pytest.mark.parametrize("ticker, side", [(_A, "yes"), (_A, "no"), (_B, "yes"), (_B, "no")])
    def test_a_missing_bid_on_any_of_the_four_sides_is_not_trimmed(self, monkeypatch, caplog,
                                                                    ticker, side):
        # The two sides held price the sale; the other two give each market's asks
        case = _TrimCase()
        case.world.books[ticker][side] = []
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10) == []
        assert f"Not trimming {_PAIR_TEXT}: {ticker} has no {side.upper()} bid" in caplog.text

    @pytest.mark.parametrize("ticker", [_A, _B])
    @pytest.mark.parametrize("bid, trims", [(0.01, False), (0.0099, False), (0.0101, True),
                                            (0.02, True)])
    def test_a_yes_bid_of_one_cent_or_less_is_not_trimmed(self, monkeypatch, caplog, ticker,
                                                          bid, trims):
        # The backtest's candles cannot show such a bid, so it never trims on one
        case = _TrimCase()
        case.world.books[ticker]["yes"] = [[bid, 100_000.0]]
        with caplog.at_level(logging.INFO):
            plans = case.live(monkeypatch, 100_000_000, cap=0.05)
        refused = (f"Not trimming {_PAIR_TEXT}: the best YES bid on {ticker} (${bid:.4f}) is "
                   "one the hourly price history cannot show")
        assert (refused in caplog.text) == (not trims)
        assert plans == []
        # A NO bid of 1c is one a candle shows (its YES ask is 0.99)
        assert "the best NO bid" not in caplog.text

    def test_a_no_bid_of_one_cent_is_read(self, monkeypatch, caplog):
        case = _TrimCase()
        case.world.books[_A]["no"] = [[0.01, 100_000.0]]
        with caplog.at_level(logging.INFO):
            case.live(monkeypatch, 10_000, cap=0.10)
        assert "hourly price history cannot show" not in caplog.text
        assert "Kelly trim check" in caplog.text or "chance of paying" in caplog.text

    def test_a_crossed_book_is_not_trimmed(self, monkeypatch, caplog):
        build, value_cents, caps = _TRIM_PARITY_CASES["a crossed book"]
        with caplog.at_level(logging.INFO):
            assert build().live(monkeypatch, value_cents, **caps) == []
        assert (f"Not trimming {_PAIR_TEXT}: its chance of paying cannot be read from its "
                "quotes") in caplog.text

    def test_pairs_are_judged_in_ticker_order_each_on_its_own(self, monkeypatch, caplog):
        # Two pairs past the cap and one that waits: the plans come in ticker order
        world = _World()
        hail, rain, snow = (_weather_pair(world, name, 60) for name in ("hail", "rain", "snow"))
        world.fills = _fills({rain[0]: _NOW - timedelta(days=2)})
        with caplog.at_level(logging.INFO):
            plans = world.trims(monkeypatch, _trim_settings(cap=0.05), cash_cents=5_000,
                                positions_value_cents=20_000)
        assert [plan.legs[0].ticker for plan in plans] == [hail[0], snow[0]]
        assert "Pairs to trim this run: 2 of 3" in caplog.text
        assert f"Not trimming YES {rain[0]} / NO {rain[1]}: it last traded 2026-01-10" in (
            caplog.text)
        # The waiting pair's books were never read
        assert world.calls["book"] == [*hail, *snow]

    # ── The minimum price move ───────────────────────────────────────────────

    @staticmethod
    def _risen(cents_a: int, cents_b: int = 0) -> _TrimCase:
        """The standard pair ($0.97 now: YES ask 0.44 on A plus NO ask 0.53 on B),
        with each held side's ask that many cents lower when it last traded."""
        return _TrimCase(a_then=(round(0.44 - cents_a / 100, 2), 0.58),
                         b_then=(0.48, round(0.53 - cents_b / 100, 2)))

    @pytest.mark.parametrize("cents, trims", [(9, False), (10, True), (11, True), (-5, False),
                                              (0, False), (-9, False), (-10, True),
                                              (-11, True)])
    def test_a_move_under_at_and_over_the_minimum_either_way(self, monkeypatch, caplog, cents,
                                                              trims):
        # A move of the minimum opens a trim whichever way the price went: a
        # rise (10c, 11c) and a fall (-10c, -11c) alike, the sign shown on the line
        case = self._risen(cents)
        with caplog.at_level(logging.INFO):
            plans = case.live(monkeypatch, 10_000, cap=0.10, min_move=0.10)
        assert bool(plans) == trims
        then = 0.97 - cents / 100
        prices = f"price ${then:.2f} then, $0.97 now ({cents:+d}c, minimum 10c)"
        if trims:
            assert (f"30 each, last traded 2026-01-05, 7 day(s) ago, {prices}, pays 96.4%"
                    in caplog.text)
            assert plans[0].count == 19
        else:
            assert (f"Not trimming {_PAIR_TEXT}: its total price has not moved by the minimum "
                    f"since it last traded: {prices}") in caplog.text

    @pytest.mark.parametrize("yes_ask_then, prices", [
        # Prices on a grid finer than a cent: the rise is short of the 10c
        # minimum by 0.4c, by a tenth of a cent and by a hundredth of a cent
        (0.344, "price $0.874 then, $0.97 now (+9.6c, minimum 10c)"),
        (0.341, "price $0.871 then, $0.97 now (+9.9c, minimum 10c)"),
        (0.3401, "price $0.8701 then, $0.97 now (+9.99c, minimum 10c)"),
    ])
    def test_a_rise_just_short_of_the_minimum_is_not_written_as_the_minimum(
            self, monkeypatch, caplog, yes_ask_then, prices):
        case = _TrimCase(a_then=(yes_ask_then, 0.58), b_then=(0.48, 0.53))
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10, min_move=0.10) == []
        (line,) = [r.getMessage() for r in caplog.records
                   if "has not moved by the minimum" in r.getMessage()]
        assert "(+10c, minimum 10c)" not in line
        assert line.endswith(f"since it last traded: {prices}")

    def test_a_change_in_price_is_written_exactly(self):
        # Whole cents stay whole; anything finer is written to the hundredth of a cent
        assert [seller._cents_text(d) for d in (0.13, -0.05, 0.0, -0.0, 0.10, 1.0)] == [
            "+13c", "-5c", "+0c", "+0c", "+10c", "+100c"]
        assert [seller._cents_text(d) for d in (0.096, 0.099, 0.0999, -0.0001, 0.2001)] == [
            "+9.6c", "+9.9c", "+9.99c", "-0.01c", "+20.01c"]
        # Float noise around a whole cent is a whole cent, and never "-0c"
        assert seller._cents_text(0.97 - 0.87) == "+10c"
        assert seller._cents_text(0.87 - 0.97) == "-10c"
        assert seller._cents_text(-1e-9) == "+0c"
        assert [seller._price_text(d) for d in (0.97, 0.874, 0.8701, 1.0, 0.5, 0.34 + 0.53)] == [
            "$0.97", "$0.874", "$0.8701", "$1.00", "$0.50", "$0.87"]

    def test_the_rise_is_the_two_markets_together(self, monkeypatch):
        # 6c on one market and 4c on the other is a 10c rise of the pair
        assert self._risen(6, 4).live(monkeypatch, 10_000, cap=0.10, min_move=0.10)
        assert self._risen(6, 3).live(monkeypatch, 10_000, cap=0.10, min_move=0.10) == []
        # A rise on one market is offset by a fall on the other
        assert self._risen(15, -6).live(monkeypatch, 10_000, cap=0.10, min_move=0.10) == []
        # ... and a fall of the pair as a whole counts as its rise would
        assert self._risen(-6, -4).live(monkeypatch, 10_000, cap=0.10, min_move=0.10)
        assert self._risen(-6, -3).live(monkeypatch, 10_000, cap=0.10, min_move=0.10) == []

    def test_the_rise_is_measured_from_the_later_of_the_two_markets_fills(self, monkeypatch):
        # The pair stood at $0.77 two weeks ago and $0.92 a week ago. B's fill a
        # week ago is the later one, so the rise is 5c, not 20c
        case = _TrimCase()
        earlier = _FIRST - 7 * _DAY
        case.world.candles = {
            _A: [_candle(earlier, 0.34, 0.68), _candle(_FIRST, 0.42, 0.60), _candle(_CK, *_A_NOW)],
            _B: [_candle(earlier, 0.58, 0.43), _candle(_FIRST, 0.51, 0.50), _candle(_CK, *_B_NOW)]}
        case.world.fills = _fills({_A: datetime.fromtimestamp(earlier, UTC), _B: _BOUGHT})
        assert case.live(monkeypatch, 10_000, cap=0.10, min_move=0.10) == []
        assert case.live(monkeypatch, 10_000, cap=0.10, min_move=0.05)
        # Both markets' prices were read at that one moment
        assert {(t, end) for t, _e, _s, end in case.world.calls["candles"]} == {
            (_A, _FIRST), (_B, _FIRST)}

    def test_after_a_trim_the_rise_is_measured_from_the_trim(self, monkeypatch):
        # Bought at $0.77; a trim on January 5 sold part of it at $0.92. A run
        # two weeks after the purchase measures from the trim: 5c, not 20c
        case = _TrimCase()
        bought = _FIRST - 7 * _DAY
        case.world.candles = {
            _A: [_candle(bought, 0.34, 0.68), _candle(_FIRST, 0.42, 0.60), _candle(_CK, *_A_NOW)],
            _B: [_candle(bought, 0.58, 0.43), _candle(_FIRST, 0.51, 0.50), _candle(_CK, *_B_NOW)]}
        # Kalshi lists each market's latest fill: the trim's
        case.world.fills = _fills({_A: _BOUGHT, _B: _BOUGHT})
        assert case.live(monkeypatch, 10_000, cap=0.10, min_move=0.10) == []
        # Had it not been trimmed, the same run would measure from the purchase
        case.world.fills = _fills({_A: datetime.fromtimestamp(bought, UTC),
                                   _B: datetime.fromtimestamp(bought, UTC)})
        assert case.live(monkeypatch, 10_000, cap=0.10, min_move=0.10)

    def test_no_fill_listed_is_not_trimmed_and_reads_no_candle(self, monkeypatch, caplog):
        # The pair's last fill is older than the fills list reaches: it has
        # rested, but its price then cannot be read
        case = self._risen(20)
        case.world.fills = _fills()
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10, min_move=0.10) == []
        assert (f"Not trimming {_PAIR_TEXT}: no fill is listed on either market, so its price "
                "when it last traded cannot be read, and a minimum price move is set"
                in caplog.text)
        assert case.world.calls["candles"] == []
        # With no minimum the same pair trims
        assert case.live(monkeypatch, 10_000, cap=0.10)

    @pytest.mark.parametrize("ticker, side", [(_A, "YES"), (_B, "NO")])
    def test_candles_that_cannot_be_read_are_not_a_rise(self, monkeypatch, caplog, ticker, side):
        case = self._risen(20)
        del case.world.candles[ticker]
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10, min_move=0.10) == []
        assert (f"Not trimming {_PAIR_TEXT}: the {side} ask on {ticker} when the pair last "
                "traded (2026-01-05) cannot be read (no usable quote in the 7 days before "
                "it, or its price history could not be read), and a minimum price move is "
                "set") in caplog.text

    def test_no_usable_quote_in_the_week_before_is_not_a_rise(self, monkeypatch, caplog):
        # Market A's only candle before the pair's last fill ended eight days
        # before it, and the one at the fill itself has an empty YES ask book
        case = self._risen(20)
        case.world.candles[_A] = [_candle(_FIRST - 8 * _DAY, 0.24, 0.78),
                                  _candle(_FIRST, 1.00, 0.58), _candle(_CK, *_A_NOW)]
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10, min_move=0.10) == []
        assert f"the YES ask on {_A} when the pair last traded (2026-01-05) cannot be read" in (
            caplog.text)
        # A usable quote six days before the fill is read
        case.world.candles[_A].insert(1, _candle(_FIRST - 6 * _DAY, 0.24, 0.78))
        assert case.live(monkeypatch, 10_000, cap=0.10, min_move=0.10)

    def test_a_candle_after_the_last_fill_is_never_the_price_then(self, monkeypatch):
        # An hour after the fill the ask had jumped: the price then is still the
        # one at the fill, so the rise since is 20c
        case = self._risen(20)
        case.world.candles[_A].insert(1, _candle(_FIRST + 3600, 0.44, 0.58))
        assert case.live(monkeypatch, 10_000, cap=0.10, min_move=0.20)

    def test_with_no_minimum_no_candle_is_read(self, monkeypatch):
        case = self._risen(-30)
        # Not even readable: nothing asks for them
        case.world.candles = {}
        assert case.live(monkeypatch, 10_000, cap=0.10)
        assert case.world.calls["candles"] == []

    def test_a_minimum_with_no_wait_still_reads_the_fills(self, monkeypatch, caplog):
        _with_wait(monkeypatch, 0)
        case = self._risen(20)
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10, min_move=0.10)
        assert case.world.fill_reads == 1
        assert "30 each, no wait, price $0.77 then, $0.97 now (+20c, minimum 10c), pays" in (
            caplog.text)
        # Unreadable fills: nothing is trimmed, wait or no wait
        case.world.fills = None
        assert case.live(monkeypatch, 10_000, cap=0.10, min_move=0.10) == []
        # An empty list is a valid read with no wait; the pair has no fill listed
        case.world.fills = _fills(oldest=None)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10, min_move=0.10) == []
        assert "no fill is listed on either market" in caplog.text

    def test_each_markets_price_then_is_read_once(self, monkeypatch):
        case = self._risen(20)
        case.live(monkeypatch, 10_000, cap=0.10, min_move=0.10)
        week = config.PRICE_THEN_MAX_AGE_DAYS * _DAY
        assert case.world.calls["candles"] == [
            (_A, _EV_A, _FIRST - week - 3600, _FIRST), (_B, _EV_B, _FIRST - week - 3600, _FIRST)]
        assert all(type(value) is int for call in case.world.calls["candles"]
                   for value in call[2:])

    # ── "Rebalance until": how near maturity a position may still be trimmed ──

    @pytest.mark.parametrize("until", [None, 1, 7])
    @pytest.mark.parametrize("days", [0, 1, 6, 7, 8])
    def test_rebalance_until_holds_back_a_pair_near_maturity(self, monkeypatch, caplog,
                                                             days, until):
        # Trimmed only while its later market closes at least `until` days from
        # today (UTC dates): 7 days left still trims at 7, 6 does not. None
        # (maturity) trims however near
        case = _closing_in(_TrimCase(), days)
        with caplog.at_level(logging.INFO):
            plans = case.live(monkeypatch, 10_000, cap=0.10, until=until)
        lines = [r.getMessage() for r in caplog.records]
        if until is None or days >= until:
            (plan,) = plans
            assert (plan.count, plan.days_left) == (19, days)
            assert not any("rebalancing stops" in line for line in lines)
            assert lines[-1] == "Pairs to trim this run: 1 of 1"
        else:
            assert plans == []
            assert lines == [f"Not trimming {_near_maturity(_PAIR_TEXT, days, until)}",
                             "Pairs to trim this run: 0 of 1"]
            # Left out before anything is read for it: no fills, books or candles
            assert case.world.fill_reads == 0 and case.world.calls == _NO_READS

    def test_a_later_market_that_closed_yesterday_says_so(self, monkeypatch, caplog):
        # Still held and listed, but closed before today (UTC): held back at 1
        case = _closing_in(_TrimCase(), -1)
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10, until=1) == []
        assert (f"Not trimming {_PAIR_TEXT}: its later market closed 1 day(s) ago, and "
                "rebalancing stops 1 day(s) before maturity") in caplog.text

    def test_a_pair_is_judged_on_its_later_market(self, monkeypatch, caplog):
        # A closes in 2 days, within the 7, but B, the later market, in 10: trimmed
        case = _TrimCase()
        case.world.markets[_A].close_time = datetime(2026, 1, 14, 23, tzinfo=UTC)
        case.world.markets[_B].close_time = datetime(2026, 1, 22, 23, tzinfo=UTC)
        with caplog.at_level(logging.INFO):
            (plan,) = case.live(monkeypatch, 10_000, cap=0.10, until=7)
        assert (plan.count, plan.days_left) == (19, 10)
        assert "rebalancing stops" not in caplog.text

    @pytest.mark.parametrize("until, trims", [(1, True), (7, False)])
    def test_days_are_counted_on_utc_dates(self, monkeypatch, caplog, until, trims):
        # A run at 16:00 UTC (8am in Los Angeles) and a close at 03:59 UTC the next
        # day (7:59pm in Los Angeles, the same day) is 1 day left on UTC dates
        case = _TrimCase()
        case.world.markets[_A].close_time = datetime(2026, 1, 13, 2, 59, tzinfo=UTC)
        case.world.markets[_B].close_time = datetime(2026, 1, 13, 3, 59, tzinfo=UTC)
        now = datetime(2026, 1, 12, 16, tzinfo=UTC)
        with caplog.at_level(logging.INFO):
            plans = case.live(monkeypatch, 10_000, cap=0.10, until=until, now=now)
        if trims:
            (plan,) = plans
            assert (plan.count, plan.days_left) == (19, 1)
        else:
            assert plans == []
            assert f"Not trimming {_near_maturity(_PAIR_TEXT, 1, 7)}" in caplog.text

    @pytest.mark.parametrize("until, trims", [(1, True), (7, False)])
    def test_today_is_the_utc_date_not_the_bots_own_day(self, monkeypatch, caplog, until,
                                                        trims):
        # 02:00 UTC on Jan 13 is 6pm on Jan 12 in Los Angeles: from the UTC date the
        # later market's Jan 19 close is 6 days away (7 from the bot's own day)
        case = _TrimCase()
        case.world.markets[_A].close_time = datetime(2026, 1, 19, 22, tzinfo=UTC)
        case.world.markets[_B].close_time = datetime(2026, 1, 19, 23, tzinfo=UTC)
        now = datetime(2026, 1, 13, 2, tzinfo=UTC)
        with caplog.at_level(logging.INFO):
            plans = case.live(monkeypatch, 10_000, cap=0.10, until=until, now=now)
        if trims:
            (plan,) = plans
            assert plan.days_left == 6
        else:
            assert plans == []
            assert f"Not trimming {_near_maturity(_PAIR_TEXT, 6, 7)}" in caplog.text

    @pytest.mark.parametrize("until", [1, 7])
    @pytest.mark.parametrize("how", ["no close time", "a close time with no zone",
                                     "not in this run's market list"])
    def test_an_unknown_close_date_holds_it_back(self, monkeypatch, caplog, how, until):
        case = _TrimCase()
        if how == "no close time":
            case.world.markets[_B].close_time = None
        elif how == "a close time with no zone":
            case.world.markets[_B].close_time = datetime(2026, 1, 25)
        else:
            del case.world.markets[_B]
        with caplog.at_level(logging.INFO):
            assert case.live(monkeypatch, 10_000, cap=0.10, until=until) == []
        why = (f"{_B} is not in this run's market list" if how.startswith("not in")
               else "a held market's close date is unknown")
        assert [r.getMessage() for r in caplog.records] == [
            f"Not trimming {_PAIR_TEXT}: {why}, so rebalancing until {until} day(s) before "
            "maturity cannot be checked",
            "Pairs to trim this run: 0 of 1"]
        assert case.world.fill_reads == 0 and case.world.calls == _NO_READS

    @pytest.mark.parametrize("days, until, trims", [(5, 7, False), (5, 1, True),
                                                    (7, 7, True)])
    def test_a_lone_leg_is_judged_on_its_own_close(self, monkeypatch, caplog, days, until,
                                                   trims):
        # B held alone after its partner (the Jan 18 rung) paid out $0: its own close
        # is its later market's
        world = _lone_trim(_lone_partner())
        world.markets[_B].close_time = (datetime(2026, 1, 12, 23, tzinfo=UTC)
                                        + timedelta(days=days))
        with caplog.at_level(logging.INFO):
            plans = _lone_trims(world, monkeypatch, until=until)
        lines = [r.getMessage() for r in caplog.records]
        if trims:
            (plan,) = plans
            assert (plan.count, plan.days_left) == (42, days)
        else:
            assert plans == []
            assert lines == [f"Not trimming {_near_maturity(_LONE_HELD_TEXT, days, until)}",
                             "Pairs to trim this run: 0 of 0",
                             "Lone legs to trim this run (partner paid out): 0 of 1"]
            # Not even the settlements are read for its partner
            assert world.fill_reads == 0 and world.calls == _NO_READS

    def test_a_pair_held_back_near_maturity_costs_no_read(self, monkeypatch, caplog):
        # HAIL's later market closes in 3 days: it is left out before anything is
        # read for it (its books are never read). The standard pair, 13 days out,
        # is trimmed as before, and the summary counts both
        case = _TrimCase()
        hail = _weather_pair(case.world, "hail", 10)
        case.world.markets[hail[0]].close_time = datetime(2026, 1, 15, 22, tzinfo=UTC)
        case.world.markets[hail[1]].close_time = datetime(2026, 1, 15, 23, tzinfo=UTC)
        with caplog.at_level(logging.INFO):
            (plan,) = case.live(monkeypatch, 10_000, cap=0.10, until=7)
        assert [leg.ticker for leg in plan.legs] == [_A, _B] and plan.count == 19
        lines = [r.getMessage() for r in caplog.records]
        hail_text = f"YES {hail[0]} / NO {hail[1]}"
        assert lines[0] == f"Not trimming {_near_maturity(hail_text, 3, 7)}"
        assert lines[-1] == "Pairs to trim this run: 1 of 2"
        assert case.world.calls["book"] == [_A, _B] and case.world.fill_reads == 1


# ─── Adding to a held pair: the wait and the price move ───────────────────────

_PAIR_KEY = frozenset((_A, _B))
_LONE_KEY = frozenset((_B,))
_LONE_TEXT = f"NO {_B}"


def _add_on_case(pair_type: str = "time_series", *, a_then: tuple | None = None,
                 b_then: tuple | None = None, a_now: tuple = _A_NOW,
                 b_now: tuple = _B_NOW) -> _TrimCase:
    """The standard pair (_TrimCase: YES on A and NO on B, 30 each, last traded at
    the previous Monday's run), with this run's market list showing each market's
    (YES ask, NO ask) now: its last candle's, as the backtest reads them at its
    checkpoint. So the pair's price now is $0.97 (0.44 on A plus 0.53 on B)."""
    case = _TrimCase(pair_type, a_now, b_now, a_then=a_then, b_then=b_then)
    for ticker, (yes_ask, no_ask) in ((_A, a_now), (_B, b_now)):
        market = case.world.markets[ticker]
        market.yes_ask_dollars, market.no_ask_dollars = repr(yes_ask), repr(no_ask)
    return case


def _moved(cents_a: int, cents_b: int = 0) -> _TrimCase:
    """The standard pair with each held side's ask that many cents lower when it
    last traded (a negative number: higher), so its price has moved that far since."""
    return _add_on_case(a_then=(round(0.44 - cents_a / 100, 2), 0.58),
                        b_then=(0.48, round(0.53 - cents_b / 100, 2)))


def _lone(case: _TrimCase) -> _TrimCase:
    """The same account with market A paid out: B alone is held, a lone leg."""
    del case.world.positions[_A]
    return case


def _add_ons(case: _TrimCase, monkeypatch, *, min_move: float | None = None, on: bool = True,
             now: datetime = _NOW, pairs: dict | None = None,
             until: int | None = None) -> dict:
    """
    seller.plan_add_ons' verdict on what the case's account holds, its reads stubbed and recorded.

    Args:
        case (_TrimCase): The account and exchange.
        monkeypatch (pytest.MonkeyPatch): pytest's per-test patcher.
        min_move (float | None): Keyword-only. The run's minimum price movement.
        on (bool): Keyword-only. The run's rebalance setting.
        now (datetime): Keyword-only. The run's moment.
        pairs (dict | None): Keyword-only. What to judge; None is what
            scanner.held_pairs finds the account may add to.
        until (int | None): Keyword-only. The run's "Rebalance until" days;
            None is maturity.

    Returns:
        dict: The pairs (and lone legs) the run may add to.
    """
    world = case.world

    def candles(client, ticker, event_ticker, start, end):
        world.calls["candles"].append((ticker, event_ticker, start, end))
        return world.candles.get(ticker)

    def fills(client):
        world.fill_reads += 1
        return world.fills

    monkeypatch.setattr(seller, "recent_candles", candles)
    monkeypatch.setattr(seller, "get_fill_times", fills)
    if pairs is None:
        pairs = held_pairs(dict(world.positions), world.labels(), dict(world.markets),
                           log=False)
    client = MagicMock()
    kept = seller.plan_add_ons(client, pairs, dict(world.markets),
                               settings=_trim_settings(min_move=min_move, on=on,
                                                       until=until), now=now)
    # Every read went through a stub: the client itself is never touched
    assert client.mock_calls == []
    return kept


def _add_ons_at(case: _TrimCase, monkeypatch, now: datetime) -> dict:
    """The run's add-ons at `now`, with no minimum price movement."""
    return _add_ons(case, monkeypatch, now=now)


def _waiting_add_on_case(*fills_at: datetime, only: str | None = None) -> _TrimCase:
    """The standard pair, last traded at the latest of `fills_at`: on both markets,
    or on `only` that one (the other then at the earliest)."""
    case = _add_on_case()
    first, last = min(fills_at), max(fills_at)
    latest = {_A: last, _B: last}
    if only is not None:
        latest = {_A: first, _B: first, only: last}
    case.world.fills = _fills(latest, oldest=first - timedelta(days=30))
    return case


class TestPlanAddOns:
    """seller.plan_add_ons keeps a held pair (or lone leg) a run may add to only once
    the run's rebalance_wait_days calendar days have passed since the last fill on
    its markets (a lone leg's also on any market of its ladder in the run's list, so
    a partner sold by hand is not bought back within the wait) and, with a minimum
    price movement, once its price has moved that far, up or down, since that fill:
    the rules the Kelly trim follows. Anything it cannot read keeps the pair out
    (fails closed), never "no minimum"."""

    def test_a_rested_pair_may_be_added_to(self, monkeypatch, caplog):
        case = _add_on_case()
        with caplog.at_level(logging.INFO):
            kept = _add_ons(case, monkeypatch)
        # The same HeldPair, under the same key
        (pair,) = kept.values()
        assert set(kept) == {_PAIR_KEY} and pair.sides == ((_A, "yes"), (_B, "no"))
        lines = [r.getMessage() for r in caplog.records]
        assert lines == [
            f"Add-on check: {_PAIR_TEXT}, 30 contracts each, last traded 2026-01-05, 7 day(s) "
            "ago -> may add",
            "Held pairs that may be added to this run: 1 of 1"]
        # One fills read; no minimum, so no candle
        assert case.world.fill_reads == 1 and case.world.calls["candles"] == []

    @pytest.mark.parametrize("cents, adds", [(9, False), (10, True), (11, True), (-5, False),
                                             (0, False), (-9, False), (-10, True),
                                             (-11, True)])
    def test_a_move_under_at_and_over_the_minimum_either_way(self, monkeypatch, caplog, cents,
                                                              adds):
        # A move of the minimum lets an add-on through whichever way the price
        # went: a rise (10c, 11c) and a fall (-10c, -11c) alike, the sign on the line
        case = _moved(cents)
        with caplog.at_level(logging.INFO):
            kept = _add_ons(case, monkeypatch, min_move=0.10)
        assert bool(kept) == adds
        then = 0.97 - cents / 100
        prices = f"price ${then:.2f} then, $0.97 now ({cents:+d}c, minimum 10c)"
        if adds:
            assert (f"Add-on check: {_PAIR_TEXT}, 30 contracts each, last traded 2026-01-05, "
                    f"7 day(s) ago, {prices} -> may add") in caplog.text
        else:
            assert (f"Not adding to {_PAIR_TEXT}: its total price has not moved by the "
                    f"minimum since it last traded: {prices}") in caplog.text
        assert f"Held pairs that may be added to this run: {int(adds)} of 1" in caplog.text

    def test_the_move_is_the_two_markets_together(self, monkeypatch):
        # 6c on one market and 4c on the other is a 10c move of the pair
        assert _add_ons(_moved(6, 4), monkeypatch, min_move=0.10)
        assert _add_ons(_moved(6, 3), monkeypatch, min_move=0.10) == {}
        # A rise on one market is offset by a fall on the other
        assert _add_ons(_moved(15, -6), monkeypatch, min_move=0.10) == {}
        # ... and a fall of the pair as a whole counts as its rise would
        assert _add_ons(_moved(-6, -4), monkeypatch, min_move=0.10)
        assert _add_ons(_moved(-6, -3), monkeypatch, min_move=0.10) == {}

    def test_the_move_is_measured_from_the_later_of_the_two_markets_fills(self, monkeypatch):
        # The pair stood at $0.77 two weeks ago and $0.92 a week ago. B's fill a
        # week ago is the later one, so the move is 5c, not 20c
        case = _add_on_case()
        earlier = _FIRST - 7 * _DAY
        case.world.candles = {
            _A: [_candle(earlier, 0.34, 0.68), _candle(_FIRST, 0.42, 0.60), _candle(_CK, *_A_NOW)],
            _B: [_candle(earlier, 0.58, 0.43), _candle(_FIRST, 0.51, 0.50), _candle(_CK, *_B_NOW)]}
        case.world.fills = _fills({_A: datetime.fromtimestamp(earlier, UTC), _B: _BOUGHT})
        assert _add_ons(case, monkeypatch, min_move=0.10) == {}
        assert _add_ons(case, monkeypatch, min_move=0.05)
        # Both markets' prices were read at that one moment
        assert {(t, end) for t, _e, _s, end in case.world.calls["candles"]} == {
            (_A, _FIRST), (_B, _FIRST)}

    def test_after_a_trim_the_move_is_measured_from_the_trim(self, monkeypatch):
        # Bought at $0.77; a trim on January 5 sold part of it at $0.92. A run
        # two weeks after the purchase measures from the trim: 5c, not 20c
        case = _add_on_case()
        bought = _FIRST - 7 * _DAY
        case.world.candles = {
            _A: [_candle(bought, 0.34, 0.68), _candle(_FIRST, 0.42, 0.60), _candle(_CK, *_A_NOW)],
            _B: [_candle(bought, 0.58, 0.43), _candle(_FIRST, 0.51, 0.50), _candle(_CK, *_B_NOW)]}
        # Kalshi lists each market's latest fill: the trim's
        case.world.fills = _fills({_A: _BOUGHT, _B: _BOUGHT})
        assert _add_ons(case, monkeypatch, min_move=0.10) == {}
        # Had it not been trimmed, the same run would measure from the purchase
        case.world.fills = _fills({_A: datetime.fromtimestamp(bought, UTC),
                                   _B: datetime.fromtimestamp(bought, UTC)})
        assert _add_ons(case, monkeypatch, min_move=0.10)

    def test_a_fill_by_hand_starts_the_wait_and_the_move_again(self, monkeypatch, caplog):
        # Bought two weeks ago at $0.77. A trade by hand on market A alone a week
        # ago, when the pair stood at $0.92, is its last trade: the move is 5c
        case = _add_on_case()
        bought = _FIRST - 7 * _DAY
        case.world.candles = {
            _A: [_candle(bought, 0.34, 0.68), _candle(_FIRST, 0.42, 0.60), _candle(_CK, *_A_NOW)],
            _B: [_candle(bought, 0.58, 0.43), _candle(_FIRST, 0.51, 0.50), _candle(_CK, *_B_NOW)]}
        case.world.fills = _fills({_A: _BOUGHT, _B: datetime.fromtimestamp(bought, UTC)})
        assert _add_ons(case, monkeypatch, min_move=0.10) == {}
        assert _add_ons(case, monkeypatch, min_move=0.05)
        # The same trade three days ago holds the add-on back, before any price is read
        case.world.calls["candles"].clear()
        case.world.fills = _fills({_A: _NOW - timedelta(days=3),
                                   _B: datetime.fromtimestamp(bought, UTC)})
        with caplog.at_level(logging.INFO):
            assert _add_ons(case, monkeypatch, min_move=0.05) == {}
        assert (f"Not adding to {_PAIR_TEXT}: it last traded 2026-01-09, 3 day(s) ago, and an "
                "add-on waits until 7 day(s) have passed since a pair's last trade"
                in caplog.text)
        assert case.world.calls["candles"] == []

    def test_a_lone_leg_is_judged_on_its_own_markets_price(self, monkeypatch, caplog):
        # A's YES ask fell 10c and B's NO ask rose 10c: the pair's total price
        # has not moved, so the exact pair is not added to at a 10c minimum
        case = _add_on_case(a_then=(0.54, 0.48), b_then=(0.58, 0.43))
        assert _add_ons(case, monkeypatch, min_move=0.10) == {}
        # With A paid out, B alone is held: its own price rose 10c
        lone = _lone(_add_on_case(a_then=(0.54, 0.48), b_then=(0.58, 0.43)))
        with caplog.at_level(logging.INFO):
            kept = _add_ons(lone, monkeypatch, min_move=0.10)
        assert set(kept) == {_LONE_KEY} and kept[_LONE_KEY].lone
        assert (f"Add-on check: {_LONE_TEXT}, 30 contracts, last traded 2026-01-05, 7 day(s) "
                "ago, price $0.43 then, $0.53 now (+10c, minimum 10c) -> may add"
                in caplog.text)
        # Only its own market's price was read
        assert [call[0] for call in lone.world.calls["candles"]] == [_B]
        # ... and a smaller move of its own holds it back
        held_back = _lone(_add_on_case(a_then=(0.34, 0.68), b_then=(0.48, 0.49)))
        caplog.clear()
        with caplog.at_level(logging.INFO):
            assert _add_ons(held_back, monkeypatch, min_move=0.10) == {}
        assert (f"Not adding to {_LONE_TEXT}: its price has not moved by the minimum since it "
                "last traded: price $0.49 then, $0.53 now (+4c, minimum 10c)") in caplog.text

    def test_a_lone_leg_with_no_fill_listed_is_not_added_to_with_a_minimum(self, monkeypatch,
                                                                         caplog):
        lone = _lone(_moved(0, 20))
        lone.world.fills = _fills()
        with caplog.at_level(logging.INFO):
            assert _add_ons(lone, monkeypatch, min_move=0.10) == {}
        assert (f"Not adding to {_LONE_TEXT}: no fill is listed on its market, so its price "
                "when it last traded cannot be read, and a minimum price movement is set"
                in caplog.text)

    def test_a_lone_leg_whose_partner_was_sold_by_hand_yesterday_waits(self, monkeypatch,
                                                                      caplog):
        # Sold by hand, A leaves the positions listing just as a paid-out partner does,
        # so B reads as a lone leg. The finder may pair B with A again (A is on B's own
        # ladder), so A's fill yesterday restarts the wait: the bot does not buy A back
        # the day after it was sold
        case = _lone(_add_on_case())
        case.world.fills = _fills({_A: _NOW - timedelta(days=1),
                                   _B: _BOUGHT - timedelta(days=3)})
        with caplog.at_level(logging.INFO):
            assert _add_ons(case, monkeypatch) == {}
        assert (f"Not adding to {_LONE_TEXT}: it last traded 2026-01-11, 1 day(s) ago, and an "
                "add-on waits until 7 day(s) have passed since a pair's last trade"
                in caplog.text)

    def test_only_a_listed_market_of_its_own_ladder_restarts_a_lone_legs_wait(self, monkeypatch,
                                                                             caplog):
        # B last traded 10 days ago. A fill yesterday on a market of another question,
        # or on A once it is no longer in this run's market list (paid out, so no finder
        # can pair B with it), does not hold B back
        def case_with(recent: str, *, drop_a: bool = False) -> _TrimCase:
            """B alone held, every market last traded 10 days ago but `recent`, yesterday."""
            case = _lone(_add_on_case())
            other = _rung("KXRAIN-26-JAN30", "KXRAIN-26", "Jan 30, 2026", _B_CLOSE,
                          title="Will it rain in Paris?")
            case.world.list(other)
            if drop_a:
                del case.world.markets[_A]
            old = _BOUGHT - timedelta(days=3)
            latest = {_A: old, _B: old, other.ticker: old}
            latest[recent] = _NOW - timedelta(days=1)
            case.world.fills = _fills(latest)
            return case

        for case in (case_with("KXRAIN-26-JAN30"), case_with(_A, drop_a=True)):
            caplog.clear()
            with caplog.at_level(logging.INFO):
                assert set(_add_ons(case, monkeypatch)) == {_LONE_KEY}
            assert (f"Add-on check: {_LONE_TEXT}, 30 contracts, last traded 2026-01-02, "
                    "10 day(s) ago -> may add" in caplog.text)

    # ── The wait, however often the bot runs ────────────────────────────────

    @pytest.mark.parametrize("days_after", range(1, 9))
    def test_a_run_on_each_of_the_eight_days_after_a_fill(self, monkeypatch, caplog,
                                                          days_after):
        # Bought Tuesday January 6 at 10:00; a run at 09:00 on each later day
        case = _waiting_add_on_case(_pacific(1, 6, 10))
        with caplog.at_level(logging.INFO):
            kept = _add_ons_at(case, monkeypatch, _pacific(1, 6 + days_after, 9))
        # Days 1 to 6: not added to. Day 7 (the next Tuesday) and day 8: added to
        assert bool(kept) == (days_after >= 7)
        if kept:
            assert f"last traded 2026-01-06, {days_after} day(s) ago -> may add" in caplog.text
        else:
            assert (f"Not adding to {_PAIR_TEXT}: it last traded 2026-01-06, {days_after} "
                    "day(s) ago, and an add-on waits until 7 day(s) have passed since a "
                    "pair's last trade") in caplog.text

    @pytest.mark.parametrize("only", [None, _A, _B], ids=["both", "market A", "market B"])
    def test_any_fill_on_day_three_moves_the_first_add_on_to_day_ten(self, monkeypatch, only):
        # Bought on January 6; on January 9 (day 3) the pair trades again, on
        # both markets or by hand on one alone
        case = _waiting_add_on_case(_pacific(1, 6, 10), _pacific(1, 9, 14), only=only)
        for day, adds in ((13, False), (15, False), (16, True), (17, True)):
            assert bool(_add_ons_at(case, monkeypatch, _pacific(1, day, 9))) == adds, day

    def test_late_evening_to_just_after_midnight_counts_calendar_days(self, monkeypatch):
        # A fill at 11:50pm on January 5; a run at 12:10am seven dates later is
        # allowed (a little under 7 x 24 hours), six dates later is not
        case = _waiting_add_on_case(_pacific(1, 5, 23, 50))
        assert _add_ons_at(case, monkeypatch, _pacific(1, 11, 0, 10)) == {}
        assert _add_ons_at(case, monkeypatch, _pacific(1, 12, 0, 10))

    def test_an_evening_fill_belongs_to_its_pacific_day(self, monkeypatch):
        # A fill at 6pm Pacific on Monday January 5 is already Tuesday in UTC;
        # the run at 9am the next Monday still finds seven days gone
        bought = _pacific(1, 5, 18)
        assert bought.astimezone(UTC).date() == date(2026, 1, 6)
        case = _waiting_add_on_case(bought)
        assert _add_ons_at(case, monkeypatch, _pacific(1, 12, 9))
        # On a clock set to UTC the same fill is a Tuesday, so that Monday is day six
        monkeypatch.setattr(seller, "SCHEDULED_RUN",
                            config.ScheduledRun(weekday=0, hour=9, minute=0, timezone="UTC"))
        assert _add_ons_at(case, monkeypatch, _pacific(1, 12, 9)) == {}

    def test_a_wait_of_eight_days_holds_back_a_fill_seven_days_old(self, monkeypatch):
        case = _add_on_case()
        assert _add_ons(case, monkeypatch)
        _with_wait(monkeypatch, 8)
        assert _add_ons(case, monkeypatch) == {}

    # ── What it cannot read ─────────────────────────────────────────────────

    @pytest.mark.parametrize("fills, problem", [
        (None, "the account's fills could not be read, so when each pair last traded is not "
               "known"),
        (_fills(oldest=None), "the account's fills list is empty, so a trade in the last 7 "
                              "day(s) cannot be ruled out"),
        (_fills({_A: _NOW - timedelta(days=3), _B: _NOW - timedelta(days=3)},
                oldest=_NOW - timedelta(days=3)),
         "the account's fills list starts 2026-01-09 on the bot's own clock, fewer than 7 "
         "day(s) ago, so a trade in the last 7 day(s) cannot be ruled out"),
    ], ids=["unreadable", "empty", "too short"])
    def test_fills_that_cannot_rule_out_a_recent_trade_add_to_nothing(self, monkeypatch, caplog,
                                                                     fills, problem):
        case = _moved(20)
        case.world.fills = fills
        with caplog.at_level(logging.INFO):
            assert _add_ons(case, monkeypatch, min_move=0.10) == {}
        assert [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING] == [
            f"Not adding to held pairs this run: {problem}"]
        assert "Held pairs that may be added to this run: 0 of 1" in caplog.text
        # Read once, and no price is read
        assert case.world.fill_reads == 1 and case.world.calls["candles"] == []

    def test_no_fill_listed_is_not_added_to_with_a_minimum_and_reads_no_candle(
            self, monkeypatch, caplog):
        # The pair's last fill is older than the fills list reaches: it has
        # rested, but its price then cannot be read
        case = _moved(20)
        case.world.fills = _fills()
        with caplog.at_level(logging.INFO):
            assert _add_ons(case, monkeypatch, min_move=0.10) == {}
        assert (f"Not adding to {_PAIR_TEXT}: no fill is listed on either market, so its price "
                "when it last traded cannot be read, and a minimum price movement is set"
                in caplog.text)
        assert case.world.calls["candles"] == []
        # With no minimum the same pair may be added to: it rested since the list began
        caplog.clear()
        with caplog.at_level(logging.INFO):
            assert _add_ons(case, monkeypatch)
        assert (f"Add-on check: {_PAIR_TEXT}, 30 contracts each, no fill listed (the fills "
                "list starts 2025-12-13) -> may add") in caplog.text

    @pytest.mark.parametrize("ticker, side", [(_A, "YES"), (_B, "NO")])
    def test_candles_that_cannot_be_read_are_not_a_move(self, monkeypatch, caplog, ticker,
                                                        side):
        case = _moved(20)
        del case.world.candles[ticker]
        with caplog.at_level(logging.INFO):
            assert _add_ons(case, monkeypatch, min_move=0.10) == {}
        assert (f"Not adding to {_PAIR_TEXT}: the {side} ask on {ticker} when it last traded "
                "(2026-01-05) cannot be read (no usable quote in the 7 days before it, or its "
                "price history could not be read), and a minimum price movement is set"
                in caplog.text)

    def test_no_usable_quote_in_the_week_before_is_not_a_move(self, monkeypatch, caplog):
        # Market A's only candle before the pair's last fill ended eight days
        # before it, and the one at the fill itself has an empty YES ask book
        case = _moved(20)
        case.world.candles[_A] = [_candle(_FIRST - 8 * _DAY, 0.24, 0.78),
                                  _candle(_FIRST, 1.00, 0.58), _candle(_CK, *_A_NOW)]
        with caplog.at_level(logging.INFO):
            assert _add_ons(case, monkeypatch, min_move=0.10) == {}
        assert f"the YES ask on {_A} when it last traded (2026-01-05) cannot be read" in (
            caplog.text)
        # A usable quote six days before the fill is read
        case.world.candles[_A].insert(1, _candle(_FIRST - 6 * _DAY, 0.24, 0.78))
        assert _add_ons(case, monkeypatch, min_move=0.10)

    @pytest.mark.parametrize("ticker, field, raw", [
        (_A, "yes_ask_dollars", None), (_A, "yes_ask_dollars", "0"),
        (_A, "yes_ask_dollars", "1.00"), (_A, "yes_ask_dollars", "nan"),
        (_A, "yes_ask_dollars", "abc"), (_A, "yes_ask_dollars", True),
        (_B, "no_ask_dollars", None), (_B, "no_ask_dollars", "0.0000"),
        (_B, "no_ask_dollars", 1),
    ])
    def test_an_ask_now_the_market_list_cannot_give_is_not_a_move(self, monkeypatch, caplog,
                                                                  ticker, field, raw):
        # The price now is the ask of the side held on this run's market list,
        # usable only strictly between 0 and 1, as a held pair is valued
        case = _moved(20)
        setattr(case.world.markets[ticker], field, raw)
        side = "YES" if field.startswith("yes") else "NO"
        with caplog.at_level(logging.INFO):
            assert _add_ons(case, monkeypatch, min_move=0.10) == {}
        assert (f"Not adding to {_PAIR_TEXT}: the {side} ask on {ticker} is not in this run's "
                "market list or not a price strictly between 0 and 1, and a minimum price "
                "movement is set") in caplog.text
        # Read before the price then: no candle is asked for
        assert case.world.calls["candles"] == []

    def test_a_market_missing_from_the_market_list_is_not_a_move(self, monkeypatch, caplog):
        case = _moved(20)
        pairs = held_pairs(dict(case.world.positions), case.world.labels(),
                           dict(case.world.markets), log=False)
        del case.world.markets[_B]
        with caplog.at_level(logging.INFO):
            assert _add_ons(case, monkeypatch, min_move=0.10, pairs=pairs) == {}
        assert f"the NO ask on {_B} is not in this run's market list" in caplog.text
        assert case.world.calls["candles"] == []
        # With no minimum the price now is not needed
        assert _add_ons(case, monkeypatch, pairs=pairs)

    # ── What it reads, and when ─────────────────────────────────────────────

    def test_nothing_to_add_to_reads_nothing(self, monkeypatch, caplog):
        case = _add_on_case()
        with caplog.at_level(logging.INFO):
            assert _add_ons(case, monkeypatch, min_move=0.10, pairs={}) == {}
        assert case.world.fill_reads == 0 and caplog.records == []

    def test_no_wait_and_no_minimum_reads_nothing(self, monkeypatch, caplog):
        _with_wait(monkeypatch, 0)
        # A fill an hour ago: with no wait it holds nothing back
        case = _waiting_add_on_case(_NOW - timedelta(hours=1))
        with caplog.at_level(logging.INFO):
            kept = _add_ons(case, monkeypatch)
        assert set(kept) == {_PAIR_KEY}
        assert case.world.fill_reads == 0 and case.world.calls["candles"] == []
        assert [r.getMessage() for r in caplog.records] == [
            "Held pairs that may be added to this run: 1 of 1"]

    def test_a_minimum_with_no_wait_still_reads_the_fills(self, monkeypatch, caplog):
        _with_wait(monkeypatch, 0)
        case = _moved(20)
        with caplog.at_level(logging.INFO):
            assert _add_ons(case, monkeypatch, min_move=0.10)
        assert case.world.fill_reads == 1
        assert (f"Add-on check: {_PAIR_TEXT}, 30 contracts each, no wait, price $0.77 then, "
                "$0.97 now (+20c, minimum 10c) -> may add") in caplog.text
        # Unreadable fills: nothing is added to, wait or no wait
        case.world.fills = None
        assert _add_ons(case, monkeypatch, min_move=0.10) == {}

    def test_off_keeps_nothing_and_reads_nothing(self, monkeypatch, caplog):
        case = _add_on_case()
        with caplog.at_level(logging.INFO):
            assert _add_ons(case, monkeypatch, on=False) == {}
        assert case.world.fill_reads == 0 and caplog.records == []

    @pytest.mark.parametrize("days", [True, 7.0, -1, 31, None])
    def test_a_bad_number_of_days_stops_the_run_before_any_request(self, monkeypatch, days):
        _with_wait(monkeypatch, days)
        case = _add_on_case()
        with pytest.raises(ValueError, match="rebalance_wait_days must be"):
            _add_ons(case, monkeypatch)
        # ... even with nothing to add to
        with pytest.raises(ValueError, match="rebalance_wait_days must be"):
            _add_ons(case, monkeypatch, pairs={})
        assert case.world.fill_reads == 0

    def test_now_must_carry_a_time_zone(self, monkeypatch):
        with pytest.raises(ValueError, match="timezone-aware"):
            _add_ons(_add_on_case(), monkeypatch, now=datetime(2026, 1, 12, 9))

    def test_each_markets_price_then_is_read_once(self, monkeypatch):
        case = _moved(20)
        assert _add_ons(case, monkeypatch, min_move=0.10)
        week = config.PRICE_THEN_MAX_AGE_DAYS * _DAY
        assert case.world.calls["candles"] == [
            (_A, _EV_A, _FIRST - week - 3600, _FIRST), (_B, _EV_B, _FIRST - week - 3600, _FIRST)]

    def test_pairs_are_judged_in_ticker_order_each_on_its_own(self, monkeypatch, caplog):
        # A second held pair (HAIL) traded two days ago waits; the standard pair
        # rested and is kept; the summary counts both
        case = _add_on_case()
        hail = _weather_pair(case.world, "hail", 10)
        case.world.fills = _fills({_A: _BOUGHT, _B: _BOUGHT,
                                   hail[0]: _NOW - timedelta(days=2),
                                   hail[1]: _NOW - timedelta(days=2)})
        with caplog.at_level(logging.INFO):
            kept = _add_ons(case, monkeypatch)
        assert set(kept) == {_PAIR_KEY}
        lines = [r.getMessage() for r in caplog.records]
        assert lines == [
            f"Not adding to YES {hail[0]} / NO {hail[1]}: it last traded 2026-01-10, 2 day(s) "
            "ago, and an add-on waits until 7 day(s) have passed since a pair's last trade",
            f"Add-on check: {_PAIR_TEXT}, 30 contracts each, last traded 2026-01-05, 7 day(s) "
            "ago -> may add",
            "Held pairs that may be added to this run: 1 of 2"]
        assert case.world.fill_reads == 1

    # ── "Rebalance until": how near maturity a position may still be added to ──

    @pytest.mark.parametrize("until", [None, 1, 7])
    @pytest.mark.parametrize("days", [0, 1, 6, 7, 8])
    def test_rebalance_until_holds_back_an_add_on_near_maturity(self, monkeypatch, caplog,
                                                                days, until):
        # Added to only while its later market closes at least `until` days from
        # today (UTC dates): 7 days left still adds at 7, 6 does not
        case = _closing_in(_add_on_case(), days)
        with caplog.at_level(logging.INFO):
            kept = _add_ons(case, monkeypatch, until=until)
        lines = [r.getMessage() for r in caplog.records]
        if until is None or days >= until:
            assert set(kept) == {_PAIR_KEY}
            assert lines == [
                f"Add-on check: {_PAIR_TEXT}, 30 contracts each, last traded 2026-01-05, "
                "7 day(s) ago -> may add",
                "Held pairs that may be added to this run: 1 of 1"]
        else:
            assert kept == {}
            assert lines == [f"Not adding to {_near_maturity(_PAIR_TEXT, days, until)}",
                             "Held pairs that may be added to this run: 0 of 1"]
            # Left out before the fills are read
            assert case.world.fill_reads == 0 and case.world.calls["candles"] == []

    def test_a_pair_is_judged_on_its_later_market(self, monkeypatch):
        # A closes in 2 days, within the 7, but B, the later market, in 10: kept
        case = _add_on_case()
        case.world.markets[_A].close_time = datetime(2026, 1, 14, 23, tzinfo=UTC)
        case.world.markets[_B].close_time = datetime(2026, 1, 22, 23, tzinfo=UTC)
        assert set(_add_ons(case, monkeypatch, until=7)) == {_PAIR_KEY}

    @pytest.mark.parametrize("until, adds", [(1, True), (7, False)])
    def test_days_are_counted_on_utc_dates(self, monkeypatch, caplog, until, adds):
        # A run at 16:00 UTC and a close at 03:59 UTC the next day: 1 day left
        case = _add_on_case()
        case.world.markets[_A].close_time = datetime(2026, 1, 13, 2, 59, tzinfo=UTC)
        case.world.markets[_B].close_time = datetime(2026, 1, 13, 3, 59, tzinfo=UTC)
        now = datetime(2026, 1, 12, 16, tzinfo=UTC)
        with caplog.at_level(logging.INFO):
            kept = _add_ons(case, monkeypatch, until=until, now=now)
        assert bool(kept) == adds
        assert (f"Not adding to {_near_maturity(_PAIR_TEXT, 1, 7)}" in caplog.text) != adds

    @pytest.mark.parametrize("until, adds", [(1, True), (7, False)])
    def test_today_is_the_utc_date_not_the_bots_own_day(self, monkeypatch, caplog, until,
                                                        adds):
        # 02:00 UTC on Jan 13 is 6pm on Jan 12 in Los Angeles: from the UTC date the
        # later market's Jan 19 close is 6 days away (7 from the bot's own day)
        case = _add_on_case()
        case.world.markets[_A].close_time = datetime(2026, 1, 19, 22, tzinfo=UTC)
        case.world.markets[_B].close_time = datetime(2026, 1, 19, 23, tzinfo=UTC)
        now = datetime(2026, 1, 13, 2, tzinfo=UTC)
        with caplog.at_level(logging.INFO):
            kept = _add_ons(case, monkeypatch, until=until, now=now)
        assert bool(kept) == adds
        assert (f"Not adding to {_near_maturity(_PAIR_TEXT, 6, 7)}" in caplog.text) != adds

    @pytest.mark.parametrize("until", [1, 7])
    def test_an_unknown_close_date_holds_it_back(self, monkeypatch, caplog, until):
        case = _add_on_case()
        case.world.markets[_B].close_time = None
        with caplog.at_level(logging.INFO):
            assert _add_ons(case, monkeypatch, until=until) == {}
        assert [r.getMessage() for r in caplog.records] == [
            f"Not adding to {_PAIR_TEXT}: a held market's close date is unknown, so "
            f"rebalancing until {until} day(s) before maturity cannot be checked",
            "Held pairs that may be added to this run: 0 of 1"]
        assert case.world.fill_reads == 0

    @pytest.mark.parametrize("days, adds", [(5, False), (7, True)])
    def test_a_lone_leg_is_judged_on_the_market_held(self, monkeypatch, caplog, days, adds):
        # A has paid out and B is held alone: B's close decides, not A's (here 18
        # days out), nor the new market's an add-on would pair it with
        case = _lone(_add_on_case())
        case.world.markets[_A].close_time = datetime(2026, 1, 30, 23, tzinfo=UTC)
        case.world.markets[_B].close_time = (datetime(2026, 1, 12, 23, tzinfo=UTC)
                                             + timedelta(days=days))
        with caplog.at_level(logging.INFO):
            kept = _add_ons(case, monkeypatch, until=7)
        if adds:
            assert set(kept) == {_LONE_KEY}
        else:
            assert kept == {}
            assert f"Not adding to {_near_maturity(_LONE_TEXT, days, 7)}" in caplog.text
            assert case.world.fill_reads == 0

    @pytest.mark.parametrize("until, adds", [(1, True), (7, False)])
    def test_the_days_rule_applies_with_no_wait_and_no_minimum(self, monkeypatch, caplog,
                                                               until, adds):
        # With nothing to wait for the fills are never read, but a pair whose later
        # market closes in 3 days is still held back at 7
        _with_wait(monkeypatch, 0)
        case = _closing_in(_add_on_case(), 3)
        with caplog.at_level(logging.INFO):
            kept = _add_ons(case, monkeypatch, until=until)
        assert bool(kept) == adds and case.world.fill_reads == 0
        lines = [r.getMessage() for r in caplog.records]
        if adds:
            assert lines == ["Held pairs that may be added to this run: 1 of 1"]
        else:
            assert lines == [f"Not adding to {_near_maturity(_PAIR_TEXT, 3, 7)}",
                             "Held pairs that may be added to this run: 0 of 1"]


def _raw_candle(yes_ask, yes_bid) -> dict:
    """One raw hourly candle as Kalshi sends it, ending at the pair's last fill
    (the previous Monday's run), with its YES ask and YES bid closes."""
    return {"end_period_ts": _FIRST, "yes_ask": {"close": yes_ask},
            "yes_bid": {"close": yes_bid}}


# Each market's raw candle at the pair's last fill, with the prices it has now:
# YES ask 0.44 on A and NO ask 0.53 on B (1 minus B's YES bid of 0.47), so the
# pair's price has not moved
_FLAT_PAGES = {_A: [_raw_candle("0.44", "0.42")], _B: [_raw_candle("0.48", "0.47")]}


class TestRawCandlesThatCannotBeReadAreNoPrice:
    """The price then that a minimum price movement compares with is read from
    raw candle pages through the real historical.recent_candles, not from parsed
    stand-ins. A held NO's ask then is 1 minus the candle's YES bid, so a YES bid
    that is not a price (1.5, infinity, or a whole-cent close such as 47 read as
    dollars) must read as no quote. Read as a 1c ask it would make the pair look
    as if its price had moved by nearly its whole price, letting an add-on or a
    Kelly trim through on a price nobody quoted."""

    @pytest.fixture(autouse=True)
    def _pages(self, monkeypatch):
        """Serve each market's raw candle page to recent_candles, recording each request."""
        self.pages = {ticker: list(page) for ticker, page in _FLAT_PAGES.items()}
        self.asked: list[str] = []

        def get(client, path, **params):
            ticker = path.split("/markets/")[1].split("/")[0]
            self.asked.append(ticker)
            return {"candlesticks": self.pages.get(ticker, [])}

        monkeypatch.setattr(historical, "_historical_get", get)
        monkeypatch.setattr(historical, "RECENT_CANDLES_RATE_LIMIT_SLEEP_SECONDS", 0.0)

    def _add_ons(self, case: _TrimCase, monkeypatch) -> dict:
        """seller.plan_add_ons with a 10c minimum, the candles read for real."""
        monkeypatch.setattr(seller, "get_fill_times", lambda client: case.world.fills)
        world = case.world
        pairs = held_pairs(dict(world.positions), world.labels(), dict(world.markets),
                           log=False)
        return seller.plan_add_ons(MagicMock(), pairs, dict(world.markets),
                                   settings=_trim_settings(min_move=0.10), now=_NOW)

    def _trims(self, case: _TrimCase, monkeypatch) -> list:
        """seller.plan_trims of a pair past a 10% cap, with a 10c minimum, the
        candles read for real."""
        world = case.world
        monkeypatch.setattr(seller, "get_fill_times", lambda client: world.fills)
        monkeypatch.setattr(seller, "_fetch_orderbook",
                            lambda client, ticker: world.books.get(ticker))
        return seller.plan_trims(
            MagicMock(), dict(world.positions), world.labels(), dict(world.markets),
            settings=_trim_settings(cap=0.10, min_move=0.10), now=_NOW,
            cash_cents=10_000 - case.positions_cents,
            positions_value_cents=case.positions_cents, series_categories=None,
            model_score=None)

    def test_with_true_candles_the_flat_pair_is_held_back(self, monkeypatch, caplog):
        # The control: read through the real parse, the price then is $0.97, as now
        with caplog.at_level(logging.INFO):
            assert self._add_ons(_add_on_case(), monkeypatch) == {}
            assert self._trims(_add_on_case(), monkeypatch) == []
        assert (f"Not adding to {_PAIR_TEXT}: its total price has not moved by the minimum "
                "since it last traded: price $0.97 then, $0.97 now (+0c, minimum 10c)"
                in caplog.text)
        assert f"Not trimming {_PAIR_TEXT}: its total price has not moved" in caplog.text
        assert set(self.asked) == {_A, _B}

    @pytest.mark.parametrize("yes_bid", ["1.5", "inf", 47])
    def test_a_yes_bid_that_is_not_a_price_holds_an_add_on_back(self, monkeypatch, caplog,
                                                                yes_bid):
        self.pages[_B] = [_raw_candle("0.48", yes_bid)]
        with caplog.at_level(logging.INFO):
            assert self._add_ons(_add_on_case(), monkeypatch) == {}
        assert (f"Not adding to {_PAIR_TEXT}: the NO ask on {_B} when it last traded "
                "(2026-01-05) cannot be read" in caplog.text)
        assert "may add" not in caplog.text

    @pytest.mark.parametrize("yes_bid", ["1.5", "inf", 47])
    def test_a_yes_bid_that_is_not_a_price_holds_a_trim_back(self, monkeypatch, caplog,
                                                             yes_bid):
        self.pages[_B] = [_raw_candle("0.48", yes_bid)]
        with caplog.at_level(logging.INFO):
            assert self._trims(_add_on_case(), monkeypatch) == []
        assert (f"Not trimming {_PAIR_TEXT}: the NO ask on {_B} when the pair last traded "
                "(2026-01-05) cannot be read" in caplog.text)
        assert "-> sell" not in caplog.text

    def test_a_lone_no_leg_with_whole_cent_candles_is_not_added_to(self, monkeypatch, caplog):
        # Market A has paid out, so B alone is held; its candle carries whole-cent
        # closes with no dollar strings, the shape the pinned SDK models
        self.pages[_B] = [_raw_candle(48, 47)]
        with caplog.at_level(logging.INFO):
            assert self._add_ons(_lone(_add_on_case()), monkeypatch) == {}
        assert (f"Not adding to {_LONE_TEXT}: the NO ask on {_B} when it last traded "
                "(2026-01-05) cannot be read" in caplog.text)
        assert self.asked == [_B]


class TestAddOnParityWithTheBacktest:
    """A live add-on's price move equals the backtest's on the same pair's quotes:
    backtester._held_pair_move for an exact pair, _lone_leg_move for a lone leg,
    each from the day of the last trade, so a minimum holds back the same add-ons
    on both paths."""

    @staticmethod
    def _spied(monkeypatch) -> list:
        """Every move seller.pair_price_move measures this test."""
        measured = []
        real = seller.pair_price_move

        def spy(then, now):
            measured.append(real(then, now))
            return measured[-1]

        monkeypatch.setattr(seller, "pair_price_move", spy)
        return measured

    @pytest.mark.parametrize("a_then, b_then, expected", [
        # A rise: $0.77 when bought, $0.97 now
        ((0.34, 0.68), (0.58, 0.43), 0.20),
        # A fall: $1.17 when bought
        ((0.54, 0.48), (0.48, 0.63), -0.20),
    ], ids=["rise", "fall"])
    def test_an_exact_pairs_move_is_the_backtests(self, monkeypatch, a_then, b_then, expected):
        case = _add_on_case(a_then=a_then, b_then=b_then)
        last_day, move = backtester._held_pair_move([case.trade], _D, {})
        assert last_day == _BOUGHT.date() == date(2026, 1, 5)
        assert move == pytest.approx(expected, abs=1e-9)
        measured = self._spied(monkeypatch)
        # A 20c move meets a 20c minimum, on both paths
        assert config.price_move_reached(move, 0.20)
        assert set(_add_ons(case, monkeypatch, min_move=0.20)) == {_PAIR_KEY}
        assert measured == [pytest.approx(move, abs=1e-9)]
        # ... and falls short of a 25c one, on both paths
        assert not config.price_move_reached(move, 0.25)
        assert _add_ons(case, monkeypatch, min_move=0.25) == {}

    def test_a_lone_legs_move_is_the_backtests(self, monkeypatch):
        # B's NO ask was 0.43 when bought and is 0.53 now; A's own move (-10c)
        # is no part of the lone leg's
        case = _lone(_add_on_case(a_then=(0.54, 0.48), b_then=(0.58, 0.43)))
        last_day, move = backtester._lone_leg_move([{"trade": case.trade, "ticker": _B}], _D,
                                                   {})
        assert last_day == date(2026, 1, 5)
        assert move == pytest.approx(0.10, abs=1e-9)
        measured = self._spied(monkeypatch)
        assert set(_add_ons(case, monkeypatch, min_move=0.10)) == {_LONE_KEY}
        assert measured == [pytest.approx(move, abs=1e-9)]
        assert _add_ons(case, monkeypatch, min_move=0.15) == {}
        assert not config.price_move_reached(move, 0.15)

    def test_both_wait_the_same_days_after_the_last_trade(self, monkeypatch):
        # The backtest's last trade (the purchase on January 5) is the live
        # pair's last fill, and seven days on both paths are enough
        case = _add_on_case()
        last_day, _move = backtester._held_pair_move([case.trade], _D, {})
        assert config.rebalance_rested(last_day, _D, backtester._resolve_rebalance_min_days())
        assert _add_ons(case, monkeypatch)
        # ... and six are not, on either
        early = _NOW - timedelta(days=1)
        assert not config.rebalance_rested(last_day, seller._day(early),
                                           seller._rebalance_min_days(_trim_settings()))
        assert _add_ons(case, monkeypatch, now=early) == {}

    @pytest.mark.parametrize("wait", [7, 8, 30])
    @pytest.mark.parametrize("fills_at", ["purchase", "by hand on A", "by hand on B",
                                          "none listed"])
    def test_the_trim_and_the_add_on_name_one_last_trade(self, monkeypatch, caplog, wait,
                                                         fills_at):
        # The Kelly trim and the add-on each work out an exact pair's last trade, and
        # the wait from it, for themselves: on one pair, one fills list and one wait
        # they name the same day, so the live path has one last-trade day
        case = _add_on_case()
        three_days_ago = _NOW - timedelta(days=3)
        case.world.fills = _fills({
            "purchase": {_A: _BOUGHT, _B: _BOUGHT},
            "by hand on A": {_A: three_days_ago, _B: _BOUGHT},
            "by hand on B": {_A: _BOUGHT, _B: three_days_ago},
            "none listed": {}}[fills_at])
        _with_wait(monkeypatch, wait)
        # Both planners' words for the day, on a check line or a held-back line
        pattern = re.compile(r"last traded \S+, -?\d+ day\(s\) ago"
                             r"|no fill listed \(the fills list starts \S+\)")

        def named(run) -> list:
            """The last-trade words one planner logs."""
            caplog.clear()
            with caplog.at_level(logging.INFO):
                run()
            return [found.group(0) for record in caplog.records
                    if (found := pattern.search(record.getMessage()))]

        trim = named(lambda: case.live(monkeypatch, 10_000, cap=0.10))
        add_on = named(lambda: _add_ons(case, monkeypatch))
        assert len(trim) == 1 and trim == add_on


# ─── The module's shape ───────────────────────────────────────────────────────

def _tree():
    return ast.parse(inspect.getsource(seller))


def _def(func_name: str) -> ast.FunctionDef:
    """One function (or method) of seller, as its syntax tree."""
    for node in ast.walk(_tree()):
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            return node
    raise AssertionError(f"seller.{func_name} not found")


def _calls(func_name: str) -> set[str]:
    """Every name a function of seller calls, bare or as an attribute."""
    return {(sub.func.id if isinstance(sub.func, ast.Name)
             else getattr(sub.func, "attr", None))
            for sub in ast.walk(_def(func_name)) if isinstance(sub, ast.Call)}


def _calls_of(func_name: str, callee: str) -> list[ast.Call]:
    """Every call a function of seller makes to `callee`, bare or as an attribute."""
    return [sub for sub in ast.walk(_def(func_name)) if isinstance(sub, ast.Call)
            and (sub.func.id if isinstance(sub.func, ast.Name)
                 else getattr(sub.func, "attr", None)) == callee]


# ─── The candle keys the seller reads ─────────────────────────────────────────

# The candle keys the seller and the historical readers it calls may name: the
# end time, both asks and the volume (they read the end time and the two asks).
# The YES bid and open interest historical.recent_candles also keeps are for
# the pair database, never for selling.
_SELLING_CANDLE_KEYS_ALLOWED = frozenset({"ts", "yes_ask_close", "no_ask_close", "volume"})

# YES bids and open interests the seller must never read. The first two YES
# bids are far from 1 minus the candle's NO ask (the YES bid the seller works
# out), so a reader that took them would answer differently; the third pair is
# not a price and not a count; the last is an ordinary YES bid and open
# interest, so a reader that keeps or drops candles on everyday values would
# answer differently too.
_UNREAD = ((0.02, 0.0), (0.97, 1_000_000.0), (float("nan"), None), (0.50, 250.0))


def _with_database_keys(candles: list | None, yes_bid: float,
                        open_interest: float | None) -> list | None:
    """
    The same candles with the two keys recent_candles keeps for the pair database added.

    Args:
        candles (list | None): Candles as recent_candles' stand-in serves them
            (None: they cannot be read, kept as None).
        yes_bid (float): The "yes_bid_close" every candle is given, in dollars.
        open_interest (float | None): The "open_interest" every candle is given,
            in contracts.

    Returns:
        list | None: New candle dicts with both keys set; None for None.
    """
    if candles is None:
        return None
    return [{**candle, "yes_bid_close": yes_bid, "open_interest": open_interest}
            for candle in candles]


def _add_database_keys(world: _World, yes_bid: float, open_interest: float | None) -> None:
    """Give every candle of the world the two keys the seller must never read."""
    world.candles = {ticker: _with_database_keys(candles, yes_bid, open_interest)
                     for ticker, candles in world.candles.items()}


def _same_value(left: float, right: float) -> bool:
    """Whether two prices are equal, counting two NaNs (no price) as equal."""
    return (left != left and right != right) or left == right


def _parsed_candle_keys() -> set[str]:
    """
    Every key the candle parse gives one candle, read off a real parse of one raw candle.

    Returns:
        set[str]: The keys historical's parse (the one fetch_candlesticks and
            recent_candles share) sets on a candle.
    """
    raw = {"end_period_ts": _FIRST, "volume_fp": "1.00", "open_interest_fp": "5.00",
           "yes_ask": {"close_dollars": "0.40"}, "yes_bid": {"close_dollars": "0.38"}}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(historical, "_historical_get",
                   lambda client, path, **params: {"candlesticks": [raw]})
        # Cross-module: the parse every candle read goes through, on one request
        (candle,), _raw_count, dropped = historical._fetch_candle_pages(
            MagicMock(), "/markets/T1/candlesticks", [(_FIRST - 3600, _FIRST)], 0.0,
            {"request": 0})
    assert dropped == 0
    return set(candle)


def _string_constants(node: ast.AST) -> set[str]:
    """Every string written in a piece of code, its docstrings left out."""
    docstrings = set()
    for sub in ast.walk(node):
        if isinstance(sub, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = sub.body
            if (body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                docstrings.add(id(body[0].value))
    return {sub.value for sub in ast.walk(node)
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str)
            and id(sub) not in docstrings}


def _historical_helpers_the_seller_calls() -> dict[str, ast.FunctionDef]:
    """
    The historical functions seller.py imports and every historical function they call, in turn.

    recent_candles itself (which fetches and builds the candles, keeping the
    keys historical._RECENT_CANDLE_KEYS names) is left out: what is pinned is
    what reads the candles it returns.

    Returns:
        dict[str, ast.FunctionDef]: Each function's name and syntax tree.
    """
    imported = set()
    for node in ast.walk(_tree()):
        if isinstance(node, ast.ImportFrom) and node.module == "historical":
            imported |= {alias.name for alias in node.names}
    module = ast.parse(inspect.getsource(historical))
    functions = {node.name: node for node in module.body if isinstance(node, ast.FunctionDef)}
    found: dict[str, ast.FunctionDef] = {}
    todo = sorted(name for name in imported if name in functions and name != "recent_candles")
    while todo:
        name = todo.pop()
        if name in found:
            continue
        found[name] = functions[name]
        todo.extend(sub.func.id for sub in ast.walk(functions[name])
                    if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
                    and sub.func.id in functions)
    return found


class TestTheSellerReadsOnlyItsOwnCandleKeys:
    """historical.recent_candles keeps a candle's YES bid and open interest
    for the pair database, beside the end time, both asks and the volume. The
    seller reads neither: its sales, trims and add-ons, and the historical
    readers they call (bid_before, ask_before), answer the same on candles
    with and without them; the candles recent_candles returns reach those
    readers unchanged; and the code names no candle key outside ts,
    yes_ask_close, no_ask_close and volume."""

    def test_the_candle_readers_answer_the_same_with_or_without_the_new_keys(self):
        week = config.PRICE_THEN_MAX_AGE_DAYS * _DAY
        moments = range(_FIRST - 3600, _CK + 3600, 1800)
        for candles in _time_series_candles():
            # Not vacuous: each candle's own YES bid (1 minus its NO ask) is far
            # from the first two YES bids the candles are given
            assert all(abs(1.0 - c["no_ask_close"] - yes_bid) > 0.25
                       for c in candles for yes_bid, _oi in _UNREAD[:2])
            for yes_bid, open_interest in _UNREAD:
                extra = _with_database_keys(candles, yes_bid, open_interest)
                for moment in moments:
                    for side in ("yes", "no"):
                        for window in (_DAY, week):
                            # Cross-module: the readers live sales, trims and add-ons call
                            assert _same_value(
                                historical.bid_before(extra, moment, side, window=window),
                                historical.bid_before(candles, moment, side, window=window))
                            assert _same_value(
                                historical.ask_before(extra, moment, side, window=window),
                                historical.ask_before(candles, moment, side, window=window))

    @pytest.mark.parametrize("name", list(_PARITY_CASES))
    def test_sales_are_planned_the_same(self, monkeypatch, caplog, name):
        def planned(yes_bid=None, open_interest=None) -> tuple[str, list[str]]:
            """The plans and log lines of plan_sales, at a level every check reaches."""
            case = _PARITY_CASES[name]()
            if yes_bid is not None:
                _add_database_keys(case.world, yes_bid, open_interest)
            caplog.clear()
            with caplog.at_level(logging.INFO):
                plans = case.world.plan(monkeypatch, 0.01)
            # Not vacuous: the earlier checks read the candles
            assert case.world.calls["candles"]
            return repr(plans), [record.getMessage() for record in caplog.records]

        plain = planned()
        assert "SalePlan(" in plain[0]
        for yes_bid, open_interest in _UNREAD:
            assert planned(yes_bid, open_interest) == plain

    @pytest.mark.parametrize("min_move, trimmed", [(0.20, True), (0.25, False)])
    def test_trims_are_planned_the_same(self, monkeypatch, caplog, min_move, trimmed):
        def planned(yes_bid=None, open_interest=None) -> tuple[str, list[str]]:
            """The plans and log lines of plan_trims, its price then read from the candles."""
            # The pair's total price was $0.77 at its last fill and is $0.97 now
            case = _TrimCase(a_then=(0.34, 0.68), b_then=(0.58, 0.43))
            if yes_bid is not None:
                _add_database_keys(case.world, yes_bid, open_interest)
            caplog.clear()
            with caplog.at_level(logging.INFO):
                plans = case.live(monkeypatch, 10_000, cap=0.10, min_move=min_move)
            assert bool(plans) == trimmed
            # Not vacuous: the price then was read from the candles
            assert case.world.calls["candles"]
            return repr(plans), [record.getMessage() for record in caplog.records]

        plain = planned()
        for yes_bid, open_interest in _UNREAD:
            assert planned(yes_bid, open_interest) == plain

    @pytest.mark.parametrize("cents_a, cents_b, added", [(6, 4, True), (6, 3, False)])
    def test_add_ons_are_judged_the_same(self, monkeypatch, caplog, cents_a, cents_b, added):
        def judged(yes_bid=None, open_interest=None) -> tuple[str, list[str]]:
            """The add-ons and log lines of plan_add_ons, with a 10c minimum price move."""
            case = _moved(cents_a, cents_b)
            if yes_bid is not None:
                _add_database_keys(case.world, yes_bid, open_interest)
            caplog.clear()
            with caplog.at_level(logging.INFO):
                kept = _add_ons(case, monkeypatch, min_move=0.10)
            assert bool(kept) == added
            # Not vacuous: the price then was read from the candles
            assert case.world.calls["candles"]
            return repr(kept), [record.getMessage() for record in caplog.records]

        plain = judged()
        for yes_bid, open_interest in _UNREAD:
            assert judged(yes_bid, open_interest) == plain

    def test_ast_the_seller_reads_no_candle_key_itself(self):
        parsed = _parsed_candle_keys()
        # The parse sets the two new keys on every candle, and recent_candles keeps them
        assert {"yes_bid_close", "open_interest"} <= parsed
        assert set(historical._RECENT_CANDLE_KEYS) == _SELLING_CANDLE_KEYS_ALLOWED | {
            "yes_bid_close", "open_interest"}
        # seller.py never names either new key, and never looks up any candle
        # key in a dict itself
        assert not {"yes_bid_close", "open_interest"} & _string_constants(_tree())
        looked_up = set()
        for node in ast.walk(_tree()):
            if (isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant)):
                looked_up.add(node.slice.value)
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                  and node.func.attr == "get" and node.args
                  and isinstance(node.args[0], ast.Constant)):
                looked_up.add(node.args[0].value)
        assert not looked_up & parsed, looked_up & parsed
        # Its candles go only to historical's readers: every call handed the
        # local name `candles` (the name both readers' callers give them, which
        # the memo test below holds them to) is bid_before or ask_before
        handed = {(node.func.id if isinstance(node.func, ast.Name) else node.func.attr)
                  for node in ast.walk(_tree()) if isinstance(node, ast.Call)
                  and any(isinstance(arg, ast.Name) and arg.id == "candles"
                          for arg in node.args)}
        assert handed == {"bid_before", "ask_before"}

    def test_ast_the_historical_readers_it_calls_name_only_the_allowed_keys(self):
        helpers = _historical_helpers_the_seller_calls()
        # Not vacuous: the candle readers and the rule they read with are walked
        assert {"bid_before", "ask_before", "candle_sale_bids",
                "usable_candle_ask", "candle_reads_bid"} <= set(helpers)
        named = set()
        for node in helpers.values():
            named |= _string_constants(node) & _parsed_candle_keys()
        assert named <= _SELLING_CANDLE_KEYS_ALLOWED, named - _SELLING_CANDLE_KEYS_ALLOWED
        assert named >= {"ts", "yes_ask_close", "no_ask_close"}

    def test_ast_recent_candles_reach_the_readers_unchanged(self):
        # A wrapper around recent_candles' reply (a filter in config.py, say)
        # would escape the key checks above, which read only seller.py and the
        # historical readers. So the reply goes straight into _Reads' two
        # memos, each memo is read only as it was stored, and the local name
        # `candles` holds nothing but a memo's value, which the test above
        # holds to bid_before and ask_before.
        tree = _tree()
        parents = {child: node for node in ast.walk(tree)
                   for child in ast.iter_child_nodes(node)}
        memos = {"_candles", "_then_candles"}

        def memo_name(node: ast.AST) -> str | None:
            """The memo a node names (self._candles or self._then_candles), else None."""
            if (isinstance(node, ast.Attribute) and node.attr in memos
                    and isinstance(node.value, ast.Name) and node.value.id == "self"):
                return node.attr
            return None

        fetches = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                   and isinstance(node.func, ast.Name) and node.func.id == "recent_candles"]
        # Not vacuous: plan_sales' read and the price-then read
        assert len(fetches) == 2
        stored = set()
        for call in fetches:
            assign = parents[call]
            assert isinstance(assign, ast.Assign) and len(assign.targets) == 1, ast.unparse(assign)
            target = assign.targets[0]
            assert isinstance(target, ast.Subscript) and memo_name(target.value), ast.unparse(assign)
            stored.add(memo_name(target.value))
        assert stored == memos

        for node in ast.walk(tree):
            if not memo_name(node):
                continue
            parent = parents[node]
            if isinstance(parent, ast.AnnAssign):
                # Made empty when _Reads starts
                assert isinstance(parent.value, ast.Dict) and not parent.value.keys
            elif isinstance(parent, ast.Compare):
                # Asked whether a market was read already
                assert all(isinstance(op, ast.NotIn) for op in parent.ops)
            else:
                assert isinstance(parent, ast.Subscript), ast.unparse(parent)
                outer = parents[parent]
                if isinstance(parent.ctx, ast.Store):
                    # Filled only by the recent_candles calls checked above
                    assert outer.value in fetches, ast.unparse(outer)
                else:
                    # Read out only as stored: returned, or put in `candles`
                    assert (isinstance(outer, ast.Return)
                            or (isinstance(outer, ast.Assign)
                                and [ast.unparse(t) for t in outer.targets] == ["candles"])
                            ), ast.unparse(outer)

        # `candles` is only ever a memo's value: read from the memo itself,
        # or from _Reads.candles, which returns its memo as stored
        sources = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(isinstance(t, ast.Name) and t.id == "candles" for t in targets):
                    sources.append(node.value)
            elif isinstance(node, (ast.For, ast.comprehension, ast.With)):
                bound = ([item.optional_vars for item in node.items]
                         if isinstance(node, ast.With) else [node.target])
                assert not any(isinstance(sub, ast.Name) and sub.id == "candles"
                               for b in bound if b is not None for sub in ast.walk(b))
            elif isinstance(node, ast.arg):
                # No function takes candles from a caller under that name
                assert node.arg != "candles"
        assert sources
        for value in sources:
            from_memo = isinstance(value, ast.Subscript) and memo_name(value.value)
            from_reads = (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
                          and value.func.attr == "candles" and not value.args[2:]
                          and not value.keywords)
            assert from_memo or from_reads, ast.unparse(value)
        # The method that returns a memo holds no other `return`
        method = _def("candles")
        returns = [node for node in ast.walk(method) if isinstance(node, ast.Return)]
        assert [ast.unparse(node.value) for node in returns] == ["self._candles[ticker]"]


class TestIsolation:
    def test_it_imports_only_the_standard_library_config_scanner_and_historical(self):
        project = set()
        for node in ast.walk(_tree()):
            if isinstance(node, ast.ImportFrom):
                if node.level:
                    project.add(node.module)
                else:
                    assert node.module.split(".")[0] in sys.stdlib_module_names, node.module
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] in sys.stdlib_module_names, alias.name
        assert project == {"config", "scanner", "historical"}

    def test_main_alone_imports_it(self):
        # The live run (main._run_prod) is its one user; no other pipeline,
        # backtest or report module imports it
        import importlib
        import pkgutil

        import kalshi_betting

        importers = set()
        for info in pkgutil.iter_modules(kalshi_betting.__path__):
            if info.name == "seller":
                continue
            module = importlib.import_module(f"kalshi_betting.{info.name}")
            for node in ast.walk(ast.parse(inspect.getsource(module))):
                if isinstance(node, ast.ImportFrom):
                    names = {(node.module or "").split(".")[-1]} | {a.name for a in node.names}
                elif isinstance(node, ast.Import):
                    names = {a.name.split(".")[-1] for a in node.names}
                else:
                    continue
                if "seller" in names:
                    importers.add(info.name)
        assert importers == {"main"}

    def test_it_decides_and_prices_through_the_shared_rule(self):
        # The decision: config's one test at each check and at every check
        plan_one = _calls("_plan_one")
        assert {"take_profit_reached", "reached_every_check", "days_to_maturity",
                "fee_leg_exact", "bid_ladder", "walk_bids", "bid_before",
                "_fetch_orderbook"} <= plan_one
        assert {"held_pairs"} <= _calls("plan_sales")
        assert {"get_settlements"} <= _calls("settlements")
        assert {"recent_candles"} <= _calls("candles")
        assert {"market_for_labels", "market_ladder_keys"} <= _calls("labels")
        # held_pairs is asked to stay quiet
        for node in ast.walk(_tree()):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "held_pairs"):
                assert any(kw.arg == "log" and isinstance(kw.value, ast.Constant)
                           and kw.value.value is False for kw in node.keywords)

    def test_it_holds_no_copy_of_the_rule_or_the_fee(self):
        names = {node.id for node in ast.walk(_tree()) if isinstance(node, ast.Name)}
        names |= {node.attr for node in ast.walk(_tree()) if isinstance(node, ast.Attribute)}
        # No float-noise allowance of its own, no fee rate, no candle bid rule
        for name in ("PRICE_EPSILON", "TAKER_FEE_RATE", "candle_sale_bids",
                     "usable_candle_ask"):
            assert name not in names, name
        own_bids = [n for n in ast.walk(_tree()) if isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Name) and n.func.id == "round"]
        assert own_bids == []

    def test_plan_sales_requires_the_runs_settings(self):
        signature = inspect.signature(seller.plan_sales)
        settings = signature.parameters["settings"]
        assert settings.kind is inspect.Parameter.KEYWORD_ONLY
        assert settings.default is inspect.Parameter.empty
        assert signature.parameters["now"].default is inspect.Parameter.empty

    def test_plan_trims_requires_the_runs_settings_and_both_amounts(self):
        # Nothing a trim is sized on has a default: the run's settings, its
        # moment, its cash, Kalshi's value of the open positions, the
        # category listing per-category k files each held pair by, and the
        # model scorer model mode scores each held pair with (None while
        # model mode is off)
        signature = inspect.signature(seller.plan_trims)
        for name in ("settings", "now", "cash_cents", "positions_value_cents",
                     "series_categories", "model_score"):
            parameter = signature.parameters[name]
            assert parameter.kind is inspect.Parameter.KEYWORD_ONLY, name
            assert parameter.default is inspect.Parameter.empty, name
        # Only `skip` (the markets a take-profit sale already takes) has a default
        assert signature.parameters["skip"].default == frozenset()

    def test_a_trim_is_decided_through_the_shared_rule(self):
        # The rule, the forecast, the wait, the price move and the cap are config's
        # own functions, the ones the backtest trims with. The forecast is read at
        # the pair's own k through held_pair_kelly_prob, as the backtest's trim
        # reads it; the category it reads that k by is historical's one filing rule
        for name in ("kelly_trim_count", "kelly_trim_bids", "held_pair_kelly_prob",
                     "rebalance_rested", "rebalance_min_days", "trade_day", "pair_price_move",
                     "price_move_reached", "pair_size_cap", "fee_per_pair_approx",
                     "settled_bids", "pair_k_text"):
            assert getattr(seller, name) is getattr(config, name), name
            assert getattr(backtester, name, getattr(config, name)) is getattr(config, name)
        # The backtest's trim reads its forecast from config's
        # held_pair_kelly_prob too, and files each candidate by the same rule
        assert backtester.held_pair_kelly_prob is config.held_pair_kelly_prob
        assert seller.listed_category is historical.listed_category
        assert backtester.listed_category is historical.listed_category
        # held_pair_kelly_prob reads the pair's k through the one rule, then
        # prices the chance with held_pair_win_prob at that k
        kelly_prob = ast.parse(inspect.getsource(config.held_pair_kelly_prob))
        reads = sorted((node for node in ast.walk(kelly_prob) if isinstance(node, ast.Call)
                        and ast.unparse(node.func) in ("held_pair_win_prob",
                                                       "pair_interval_discount")),
                       key=lambda node: node.lineno)
        assert [ast.unparse(node.func) for node in reads] == [
            "pair_interval_discount", "held_pair_win_prob"]
        # ... the k at the mid spread of the four asks (worked out by
        # time_series_mid_spread, whose order tests/test_strategy.py pins), and
        # the chance at that k from the same four asks, handed on in the order
        # _trim_one hands them in (pinned below as the backtest's order)
        assert [ast.unparse(arg) for arg in reads[0].args] == ["settings", "category", "spread"]
        assert [ast.unparse(arg) for arg in reads[1].args] == [
            "pair_type", "yes_ask_a", "no_ask_a", "yes_ask_b", "no_ask_b", "k"]
        # The k rule is handed the model's score as it came in (None, or in
        # model mode the pair's score) and the days between the pair's
        # deadlines, and the chance reads that k alone
        assert [(kw.arg, ast.unparse(kw.value)) for kw in reads[0].keywords] == [
            ("model_p", "model_p"), ("gap_days", "gap_days")]
        assert not reads[1].keywords
        trim_one = _calls("_trim_one")
        assert {"kelly_trim_count", "kelly_trim_bids", "held_pair_kelly_prob",
                "listed_category", "pair_k_text",
                "rebalance_rested", "pair_price_move", "price_move_reached", "pair_size_cap",
                "fee_per_pair_approx", "fee_leg_exact", "walk_bids", "bid_ladder",
                "candle_reads_bid", "held_pair_kind", "leg_sides", "_fetch_orderbook",
                "ask_then", "_day", "_other"} <= trim_one
        # The k is never read apart from the one rule: no run's k, no table
        assert "held_pair_win_prob" not in trim_one
        assert not [node for node in ast.walk(_def("_trim_one"))
                    if isinstance(node, ast.Attribute) and node.attr == "interval_discount"]
        # A lone leg is trimmed on the same pair arithmetic: its paid-out partner reads as
        # its settlement price (config.settled_bids), is found, scaled and dated as a
        # take-profit sale's is, and the wait and price move count from the one reading of
        # a position's last fill that an add-on shares
        assert {"settled_bids", "_find_partner", "_partner_leg", "_last_fill"} <= trim_one
        assert {"_find_partner", "_partner_leg"} <= _calls("_plan_one")
        assert "_last_fill" in _calls("_add_on_one")
        # It reads no candle or fills list itself, and turns a time into a day
        # only through _day
        assert not {"recent_candles", "ask_before", "get_fill_times", "trade_day"} & trim_one
        assert {"recent_candles", "ask_before"} <= _calls("ask_then")
        assert {"get_fill_times", "held_positions_bid_value", "held_pairs", "_rebalance_min_days",
                "rebalance_rested", "_day", "_trim_one"} <= _calls("plan_trims")
        # Once per run: one fills read, one valuation at the bids, one read of the
        # wait's number of days
        for callee in ("get_fill_times", "held_positions_bid_value", "_rebalance_min_days"):
            assert len(_calls_of("plan_trims", callee)) == 1, callee
        # The wait's number of days is the run's own setting, checked by config,
        # and both planners pass it the run's settings
        assert ast.unparse(_def("_rebalance_min_days").body[-1]) == (
            "return rebalance_min_days(settings.rebalance_wait_days, 'rebalance_wait_days')")
        for planner in ("plan_trims", "plan_add_ons"):
            (read,) = _calls_of(planner, "_rebalance_min_days")
            assert ast.unparse(read) == "_rebalance_min_days(settings)", planner
        # config.py's own wait is never imported or read here
        assert not {node.id for node in ast.walk(_tree()) if isinstance(node, ast.Name)} & {
            "REBALANCE_MIN_DAYS_SINCE_TRADE"}
        assert not [alias.name for node in ast.walk(_tree()) if isinstance(node, ast.ImportFrom)
                    for alias in node.names if alias.name == "REBALANCE_MIN_DAYS_SINCE_TRADE"]
        # ... and a day is read on seller's own binding of the schedule
        assert ast.unparse(_def("_day").body[-1]) == "return trade_day(moment, SCHEDULED_RUN)"

    def test_the_trims_steps_come_in_the_rules_order(self):
        # The wait before any order book is read; the price move measured, then
        # tested, before the trim is sized
        (rested,) = _calls_of("_trim_one", "rebalance_rested")
        (kind,) = _calls_of("_trim_one", "held_pair_kind")
        (book,) = _calls_of("_trim_one", "_fetch_orderbook")
        (measured,) = _calls_of("_trim_one", "pair_price_move")
        (tested,) = _calls_of("_trim_one", "price_move_reached")
        (filed,) = _calls_of("_trim_one", "listed_category")
        (forecast,) = _calls_of("_trim_one", "held_pair_kelly_prob")
        (decided,) = _calls_of("_trim_one", "kelly_trim_count")
        assert (rested.lineno < kind.lineno < book.lineno < measured.lineno < tested.lineno
                < filed.lineno < forecast.lineno < decided.lineno)
        # The category is market A's (a lone leg's paid-out partner standing in for
        # it), read through the listing plan_trims was handed
        assert [ast.unparse(arg) for arg in filed.args] == [
            "market_a.event_ticker", "series_categories"]
        # A lone leg's partner is found after the wait and before the kind is read
        (found,) = _calls_of("_trim_one", "_find_partner")
        assert rested.lineno < found.lineno < kind.lineno
        # What the pair alone fetches, and its check against the value of all open
        # positions, come after the books and before the price move and the forecast
        (valued,) = _calls_of("_trim_one", "fee_per_pair_approx")
        (guard,) = [node for node in ast.walk(_def("_trim_one")) if isinstance(node, ast.Compare)
                    and ast.unparse(node) == "count * top_value > positions_value"]
        assert book.lineno < valued.lineno < guard.lineno < measured.lineno
        # Bids too far below the best bid are cut before anything is valued or
        # sized, using seller's own binding of the reach
        (reach,) = _calls_of("_trim_one", "kelly_trim_bids")
        assert book.lineno < reach.lineno < valued.lineno < decided.lineno
        assert ast.unparse(reach.args[1]) == "KELLY_TRIM_MAX_BID_DROP"
        # The rise goes from the price then to the price now, and is tested
        # against the run's own minimum
        assert [ast.unparse(arg) for arg in measured.args] == [
            "then_a + then_b", "now_a + now_b"]
        assert [ast.unparse(arg) for arg in tested.args] == ["move", "settings.min_price_move"]
        assert ast.unparse(rested) == "rebalance_rested(last, now_date, min_days)"

    def test_the_model_score_is_asked_after_the_wait_and_used_after_the_value_check(self):
        # In model mode the scorer is asked once the pair's wait has passed and
        # before its kind or any book is read, so a pair still waiting is never
        # scored; the score is acted on (the 2-cent test, then the chance) only
        # after the pair's value at its best bids has joined the run-wide value
        # check and its category is read, so an unscored pair still counts there
        (rested,) = _calls_of("_trim_one", "rebalance_rested")
        (scored,) = _calls_of("_trim_one", "model_score")
        (kind,) = _calls_of("_trim_one", "held_pair_kind")
        (book,) = _calls_of("_trim_one", "_fetch_orderbook")
        (counted,) = [node for node in ast.walk(_def("_trim_one")) if isinstance(node, ast.Call)
                      and ast.unparse(node) == "fetched.append(count * top_value)"]
        (filed,) = _calls_of("_trim_one", "listed_category")
        (held,) = _calls_of("_trim_one", "quotes_held")
        (forecast,) = _calls_of("_trim_one", "held_pair_kelly_prob")
        assert (rested.lineno < scored.lineno < kind.lineno < book.lineno < counted.lineno
                < filed.lineno < held.lineno < forecast.lineno)
        assert ast.unparse(scored) == "model_score(pair)"
        # The 2-cent test reads the score's own row against the four asks the
        # chance is then read from, in the same order
        assert [ast.unparse(arg) for arg in held.args] == [
            "score.row_quotes",
            "(1.0 - no_bid_a, 1.0 - yes_bid_a, 1.0 - no_bid_b, 1.0 - yes_bid_b)"]
        assert [ast.unparse(arg) for arg in held.args[1].elts] == [
            ast.unparse(arg) for arg in forecast.args][1:5]
        assert not held.keywords
        # The test and the drift it names are config's own
        assert seller.quotes_held is config.quotes_held
        assert seller.MODEL_MAX_QUOTE_DRIFT == config.MODEL_MAX_QUOTE_DRIFT
        # plan_trims hands each pair the scorer it was handed, and drops lone
        # legs in model mode before any is judged
        (judged,) = _calls_of("plan_trims", "_trim_one")
        assert [(kw.arg, ast.unparse(kw.value)) for kw in judged.keywords
                if kw.arg == "model_score"] == [("model_score", "model_score")]

    def test_plan_add_ons_requires_the_runs_settings_and_its_moment(self):
        # What an add-on waits for has no default: the run's settings and its moment
        signature = inspect.signature(seller.plan_add_ons)
        assert list(signature.parameters) == [
            "client", "add_on_pairs", "markets_by_ticker", "settings", "now", "fills"]
        for name in ("settings", "now"):
            parameter = signature.parameters[name]
            assert parameter.kind is inspect.Parameter.KEYWORD_ONLY, name
            assert parameter.default is inspect.Parameter.empty, name

    def test_an_add_on_waits_through_the_shared_rule(self):
        # The wait and the price move are config's own functions, the ones the
        # Kelly trim and the backtest's add-ons wait with, and the price now is
        # the one reading of a held market's listed ask
        assert seller.listed_ask is scanner_mod.listed_ask
        add_on_one = _calls("_add_on_one")
        assert {"rebalance_rested", "pair_price_move", "price_move_reached", "listed_ask",
                "ask_then", "_day"} <= add_on_one
        # It reads no candle or fills list itself, and turns a time into a day
        # only through _day
        assert not {"recent_candles", "ask_before", "get_fill_times", "trade_day"} & add_on_one
        plan = _calls("plan_add_ons")
        assert {"get_fill_times", "_rebalance_min_days", "rebalance_rested", "_day",
                "_add_on_one"} <= plan
        # Once per run: one fills read, one read of the wait's number of days,
        # the number checked before the fills are read
        for callee in ("get_fill_times", "_rebalance_min_days"):
            assert len(_calls_of("plan_add_ons", callee)) == 1, callee
        (days,) = _calls_of("plan_add_ons", "_rebalance_min_days")
        (fills,) = _calls_of("plan_add_ons", "get_fill_times")
        assert days.lineno < fills.lineno
        # The minimum is the run's own
        assigned = [ast.unparse(node) for node in ast.walk(_def("plan_add_ons"))
                    if isinstance(node, ast.Assign)]
        assert "min_move = settings.min_price_move" in assigned
        # The wait first, then the price now, the price then, the move and its test
        (rested,) = _calls_of("_add_on_one", "rebalance_rested")
        (ask_now,) = _calls_of("_add_on_one", "listed_ask")
        (ask_then,) = _calls_of("_add_on_one", "ask_then")
        (measured,) = _calls_of("_add_on_one", "pair_price_move")
        (tested,) = _calls_of("_add_on_one", "price_move_reached")
        assert (rested.lineno < ask_now.lineno < ask_then.lineno < measured.lineno
                < tested.lineno)
        assert ast.unparse(rested) == "rebalance_rested(last, now_date, min_days)"
        assert [ast.unparse(arg) for arg in measured.args] == ["then_total", "now_total"]
        assert [ast.unparse(arg) for arg in tested.args] == ["move", "min_move"]

    def test_the_four_quotes_go_in_as_the_backtest_hands_them(self):
        # Each market's YES ask, then its NO ask (an ask is 1 minus the other
        # side's bid), in backtester._kelly_trim's order. A swap can keep the
        # mid spread yet misread a crossed book
        (forecast,) = _calls_of("_trim_one", "held_pair_kelly_prob")
        assert [ast.unparse(arg) for arg in forecast.args] == [
            "pair_type", "1.0 - no_bid_a", "1.0 - yes_bid_a", "1.0 - no_bid_b",
            "1.0 - yes_bid_b"]
        # ... at the pair's own k: the run's settings and the category just read
        # ... and, in model mode, the model's chance once its score passed
        # (None with model mode off)
        assert [(kw.arg, ast.unparse(kw.value)) for kw in forecast.keywords] == [
            ("settings", "settings"), ("category", "category"), ("model_p", "model_p"),
            ("gap_days", "gap_days")]
        # The k the line names is read at the mid spread of the same four quotes,
        # with the same model chance and the same days
        (named,) = _calls_of("_trim_one", "pair_k_text")
        assert [(kw.arg, ast.unparse(kw.value)) for kw in named.keywords] == [
            ("model_p", "model_p"), ("gap_days", "gap_days")]
        assert [ast.unparse(arg) for arg in named.args] == [
            "settings", "category",
            "time_series_mid_spread(1.0 - no_bid_a, 1.0 - yes_bid_a, 1.0 - no_bid_b, "
            "1.0 - yes_bid_b)"]
        source = ast.parse(inspect.getsource(backtester))
        (theirs,) = [sub for node in ast.walk(source)
                     if isinstance(node, ast.FunctionDef) and node.name == "_kelly_trim"
                     for sub in ast.walk(node) if isinstance(sub, ast.Call)
                     and isinstance(sub.func, ast.Name) and sub.func.id == "held_pair_kelly_prob"]
        assert [ast.unparse(arg) for arg in theirs.args][1:5] == [
            ast.unparse(arg) for arg in forecast.args][1:5]
        # ... at the pair's own k too: the checkpoint's settings and the
        # category the trade was filed under, and the model's forecast for
        # the pair that day in a Models-tab replay (None in every other run)
        assert [(kw.arg, ast.unparse(kw.value)) for kw in theirs.keywords] == [
            ("settings", "settings"), ("category", "first.kalshi_category"),
            ("model_p", "model_p"),
            ("gap_days", "first.lone_gap_days if lone and settings.k_by_days is not None "
                         "else first.deadline_gap_days")]
        # The rule's own arguments, in its order
        (decided,) = _calls_of("_trim_one", "kelly_trim_count")
        assert [ast.unparse(arg) for arg in decided.args] == [
            "count", "value", "win_prob", "cap", "top_value", "net_sale"]
        assert not decided.keywords
        (cap,) = _calls_of("_trim_one", "pair_size_cap")
        assert [ast.unparse(arg) for arg in cap.args] == ["pair_type", "settings.size_cap"]
        assert not cap.keywords


def test_plans_are_frozen():
    leg = seller.SaleLeg("T", "E", "yes", 1, 0.5)
    with pytest.raises(AttributeError):
        leg.count = 2
    assert math.isclose(leg.cost_dollars, 0.5) and leg.market is None
    plan = seller.SalePlan("T", (leg,), 1, 0.5, {}, {}, 0.6, ((0.1, 0.5),), None, 0.2)
    with pytest.raises(AttributeError):
        plan.count = 2
    assert timedelta(seconds=seller._DAY_SECONDS) == timedelta(days=1)
    # Built without them, a leg's count is everything held and the plan is a
    # take-profit sale: the Kelly-trim fields come last, with defaults
    assert leg.held is None and plan.kind == config.SALE_KIND_TAKE_PROFIT and plan.level == 0.2
    assert [f.name for f in dataclasses.fields(seller.SaleLeg)][-1] == "held"
    assert [f.name for f in dataclasses.fields(seller.SalePlan)][-2:] == ["level", "kind"]
    assert (config.SALE_KIND_TAKE_PROFIT, config.SALE_KIND_KELLY_TRIM) == (
        "take_profit", "kelly_trim")
