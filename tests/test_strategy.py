"""Tests for strategy.py Kelly sizing and portfolio selection.

Time-series pairs, the only kind the sizer takes, buy YES on the earlier
contract (market_a, at pA) and NO on the later one (market_b, at nB). Every
fixture therefore carries a REAL float nB — a MagicMock auto-attribute would
TypeError inside compute_trade's arithmetic.
"""
import ast
import dataclasses
import importlib
import inspect
import itertools
import json
import logging
import math
import random
import re
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kalshi_betting import (
    backtester,
    config,
    dashboard,
    historical,
    main,
    model_live,
    pair_db,
    pair_features,
    scanner,
    seller,
    strategy,
    trader,
)
from kalshi_betting.config import (
    LiveSettings,
    fee_leg_exact,
    fee_per_pair_approx,
    live_settings,
    max_affordable_pairs,
    time_series_profit_prob,
)
from kalshi_betting.scanner import (
    CandidatePair,
    HeldPair,
    PriceRange,
    enrich_with_orderbook_prices,
    leg_prices,
    leg_sides,
    pair_held,
    prefix_fill_prices,
)
from kalshi_betting.strategy import TradeSpec, _kelly_p, compute_trade, select_portfolio

from .conftest import make_k_table

# Balance handed to enrich_with_orderbook_prices. Deliberately far larger than
# any fixture book: the affordability cap is min(book depth, what the budget
# buys), so an ample balance makes it never bind and these tests keep exercising
# the depth path alone. Tests that mean to exercise the cap set their own.
_AMPLE_BALANCE_CENTS = 100_000_000

# The pair choice the picker tests hand select_portfolio unless they say otherwise:
# the shipped one, which ranks by profit if it wins (monthly_profit_ratio)
WIDEST = config.PAIR_CHOICE_WIDEST

# Pair types that are not time-series, each refused where pairs come in: the
# retired same-title type, a missing type, an empty one, an unknown one and a
# test double's auto-attribute
_OTHER_PAIR_TYPES = ["same_title", None, "", "bogus", MagicMock().pair_type]
_OTHER_PAIR_TYPE_IDS = ["same_title", "none", "empty", "bogus", "mock"]


def _must_not_run(name: str):
    """A stand-in for `name` that fails the test if anything calls it."""
    def fail(*args, **kwargs):
        raise AssertionError(f"{name} ran after the refusal")
    return fail


# make_pair / make_booked_pair's default: read a time-series pair's mid spread
# off its four quotes, as enrichment writes it from the tops of its books
_FROM_QUOTES = object()


def make_pair(
    pA: float = 0.30,
    pB: float = 0.60,
    nA: float | None = None,
    nB: float = 0.40,
    tradeable: bool = True,
    pair_type: str = "time_series",
    max_contracts: int = 0,
    mid_spread: object = _FROM_QUOTES,
) -> MagicMock:
    """Factory for CandidatePair-like mocks; avoids importing the real dataclass.

    The defaults are a time-series pair: YES on the earlier market at pA 0.30
    and NO on the later at nB 0.40 (the later market's YES ask pB is 0.60), so
    a contract pair costs $0.70 and the mid spread is 0.30.

    nB is set as a real float (never left to MagicMock auto-vivification):
    scanner.leg_prices reads it directly for time-series pairs. model_p, the
    model's score, is None, as on a pair with model mode off.

    nA defaults to 1 - pA for time_series, so market A's quotes are a book with
    no width, and to 0.20 for any other type (a pair the sizer refuses before
    it reads a quote). A time-series pair's mid_spread, the input its
    forecast reads, defaults to config.time_series_mid_spread over the four
    quotes, as enrichment writes it from the tops of the books; pass a value
    (None included) to set it instead. Any other type's is None.
    """
    if nA is None:
        nA = 1.0 - pA if pair_type == "time_series" else 0.20
    if mid_spread is _FROM_QUOTES:
        mid_spread = (config.time_series_mid_spread(pA, nA, pB, nB)
                      if pair_type == "time_series" else None)
    pair = MagicMock()
    pair.pA = pA
    pair.pB = pB
    pair.nA = nA
    pair.nB = nB
    pair.mid_spread = mid_spread
    pair.tradeable = tradeable
    pair.pair_type = pair_type
    pair.max_contracts = max_contracts
    # No model score, as a pair carries with model mode off: a mock's own
    # attribute would read as a score, which the k rule refuses then
    pair.model_p = None
    pair.canonical_title = "test pair"
    now = datetime.now(UTC)
    pair.market_a.close_time = now + timedelta(days=15)
    pair.market_b.close_time = now + timedelta(days=30)
    return pair


def make_booked_pair(
    levels: list[tuple[float, float, float]],
    *,
    pair_type: str = "time_series",
    pB: float = 0.62,
    pA: float | None = None,
    nB: float | None = None,
    nA: float | None = None,
    max_contracts: int | None = None,
    mid_spread: object = _FROM_QUOTES,
    unwind_levels: tuple | None = None,
) -> CandidatePair:
    """Build a REAL CandidatePair carrying order-book depth.

    A real dataclass rather than make_pair's MagicMock: compute_trade's marginal
    pricing reads depth_levels by type (strategy._depth_levels), so a mock's
    truthy auto-attribute is deliberately treated as "no book" and would exercise
    the wrong path entirely.

    levels are (price_a, price_b, qty) in MARKET order, ascending by combined
    price — the shape enrichment writes, here a time-series pair's: YES on
    market A at pA and NO on market B at nB. The scalar leg prices default to
    the BEST level, and max_contracts to the full depth, which is what
    enrichment would have written for a balance large enough not to bind. nA
    defaults to 1 - pA (market A's book with no width) and mid_spread to
    config.time_series_mid_spread over the four scalar quotes, the tops of the
    books, as enrichment writes it; pass either to set it. pair_type only
    labels the pair, so a refusal test can hand the sizer these very books
    under another type. unwind_levels are the later market's YES asks, as
    (price, qty) cheapest first, that an unwind of the NO leg would buy from
    (DR-80); the default None means no book was read for them, which leaves
    the sizer's unwind check off, so every sizing test that does not pass
    them sizes exactly as before.
    """
    depth = tuple(levels)
    best_a, best_b, _ = depth[0]
    total = int(sum(q for _, _, q in depth))
    now = datetime.now(UTC)
    mA = SimpleNamespace(ticker="A1", title="A", close_time=now + timedelta(days=15),
                         exchange_index=0)
    mB = SimpleNamespace(ticker="B1", title="B", close_time=now + timedelta(days=30),
                         exchange_index=0)
    pA_v, nB_v = (best_a if pA is None else pA), (best_b if nB is None else nB)
    nA_v, pB_v = (1.0 - pA_v if nA is None else nA), pB
    if mid_spread is _FROM_QUOTES:
        mid_spread = config.time_series_mid_spread(pA_v, nA_v, pB_v, nB_v)
    return CandidatePair(
        market_a=mA, market_b=mB,
        pA=pA_v, pB=pB_v, nA=nA_v,
        tradeable=True,
        canonical_title="booked pair",
        pair_type=pair_type,
        nB=nB_v,
        max_contracts=total if max_contracts is None else max_contracts,
        depth_levels=depth,
        mid_spread=mid_spread,
        unwind_levels=unwind_levels,
    )


def make_spec(
    monthly_profit_ratio: float = 0.10,
    pair_type: str = "time_series",
    total_cost: float = 100.0,
    total_cost_with_fees: float | None = None,
) -> TradeSpec:
    """Factory for TradeSpec with the minimum fields needed by select_portfolio()."""
    pair = make_pair(pair_type=pair_type)
    return TradeSpec(
        pair=pair,
        x=1,
        y=1,
        total_cost=total_cost,
        # A spec with no cash_need_cents spends its fee-inclusive cost, rounded
        # up to the cent; default to total_cost so affordability-by-cost tests
        # keep their semantics. x = 1, so a spec that does not fit is skipped,
        # never shrunk
        total_cost_with_fees=total_cost if total_cost_with_fees is None else total_cost_with_fees,
        min_payoff=0.10,
        profit_ratio=0.05,
        days_to_close=30,
        monthly_profit_ratio=monthly_profit_ratio,
        kelly_p=0.90,
        kelly_fraction=0.10,
    )


# The plan's flow-through fixture: earlier YES ask 0.30, later YES ask 0.60 /
# NO ask 0.40 (13-day gap in the backtester; the gap only picks the tier here).
_TS_PA, _TS_PB, _TS_NA, _TS_NB = 0.30, 0.60, 0.70, 0.40


def _ts_kelly_fraction(pA: float, pB: float, nB: float, nA: float | None = None) -> float:
    """Uncapped Kelly f* = p - (1-p)/b for a time-series pair, from the config
    helpers alone — the oracle every sizer (strategy, dashboard, backtester)
    must agree with.

    b divides by the dollars AT RISK, which include the fee: a losing pair loses
    total_cost_with_fees, not just the contracts' cost (DR-62). This is NOT the
    reported TradeSpec.profit_ratio, whose denominator is fee-less. p reads the
    mid spread of the four quotes (DR-78), nA defaulting to 1 - pA as
    make_pair's does.
    """
    nA = 1.0 - pA if nA is None else nA
    fee = fee_per_pair_approx(pA, nB)
    net_spread = (1.0 - pA - nB) - fee
    b = net_spread / (pA + nB + fee)
    p = time_series_profit_prob(config.time_series_mid_spread(pA, nA, pB, nB))
    return p - (1.0 - p) / b


@pytest.mark.usefixtures("pre_toggle_defaults")
class TestKellyP:
    """The probability-of-profit model: the discounted mid spread for a
    time-series pair (config.time_series_profit_prob), at k 0.75
    (pre_toggle_defaults), and no forecast at all for any other pair type."""

    def test_time_series_discounted_gap_model(self):
        # Both books have no width (nA defaults to 1 - pA), so the mid spread
        # is the YES-ask gap 0.30
        pair = make_pair(pA=0.30, pB=0.60, nB=0.40, pair_type="time_series")
        # p = 1 - k * spread = 1 - 0.75 * 0.30 = 0.775
        assert _kelly_p(pair, live_settings()) == pytest.approx(0.775)
        assert _kelly_p(pair, live_settings()) == pytest.approx(
            time_series_profit_prob(config.time_series_mid_spread(0.30, 0.70, 0.60, 0.40)))

    def test_time_series_model_is_not_the_old_expression(self):
        # The pre-2026-09 formula 1 - pA*(1-pB) modelled the impossible
        # A=YES/B=NO cell; on this fixture it would read 0.88, not 0.775
        pair = make_pair(pA=0.30, pB=0.60, nB=0.40, pair_type="time_series")
        assert _kelly_p(pair, live_settings()) != pytest.approx(1.0 - 0.30 * (1.0 - 0.60))

    @pytest.mark.parametrize("pair_type", _OTHER_PAIR_TYPES, ids=_OTHER_PAIR_TYPE_IDS)
    def test_any_other_pair_type_has_no_forecast(self, monkeypatch, pair_type):
        # Control: as time-series pairs, two pairs on different quotes (books
        # with no width, so mid spreads of 0.30 and 0.10) have a forecast
        pairs = [make_pair(pA=0.30, pB=0.60, nB=0.40), make_pair(pA=0.10, pB=0.20, nB=0.80)]
        assert [_kelly_p(pair, live_settings()) for pair in pairs] == [
            pytest.approx(1.0 - 0.75 * 0.30), pytest.approx(1.0 - 0.75 * 0.10)]
        # As any other type each has none, at every k, and neither its k, its
        # mid spread nor the model is read for it
        for name in ("pair_k", "pair_mid_spread", "time_series_profit_prob"):
            monkeypatch.setattr(strategy, name, _must_not_run(name))
        for pair in pairs:
            pair.pair_type = pair_type
            assert _kelly_p(pair, live_settings()) is None
            for k in (0.4, 0.75, 1.0):
                assert strategy._kelly_p_at(pair, k) is None, k


@pytest.mark.usefixtures("pre_toggle_defaults")
class TestComputeTrade:
    """compute_trade's gates and caps on a time-series pair, under
    pre_toggle_defaults (k 0.75, 20% cap). The pair buys YES on the earlier
    market at pA and NO on the later one at nB, so its cost per contract pair
    is pA + nB and the pair wins $1 per contract pair when both markets
    resolve the same way. make_pair's defaults are the reference pair: pA 0.30,
    nB 0.40, later YES ask pB 0.60, earlier NO ask nA 0.70 (a book with no
    width), so the mid spread is 0.30."""

    def test_returns_none_when_not_tradeable(self):
        pair = make_pair(tradeable=False)
        assert compute_trade(pair, 100_000) is None

    @pytest.mark.parametrize("quiet", [False, True], ids=["loud", "quiet"])
    @pytest.mark.parametrize("pair_type", _OTHER_PAIR_TYPES, ids=_OTHER_PAIR_TYPE_IDS)
    def test_a_pair_that_is_not_time_series_is_refused_first(self, caplog, monkeypatch,
                                                              pair_type, quiet):
        # A booked pair the sizer buys as a time-series pair (the control)
        booked = make_booked_pair([(_TS_PA, _TS_NB, 100)], pB=_TS_PB)
        assert compute_trade(booked, 1_000_000) is not None
        # As any other type it is refused before anything else: before the
        # settings are resolved (none are handed in), its k is read, any size
        # is priced or any add-on line logged
        for name in ("live_settings", "pair_mid_spread", "pair_k", "_depth_levels",
                     "_evaluate_size", "_solve_marginal_size", "_holds_kelly_share",
                     "_log_no_add_on"):
            monkeypatch.setattr(strategy, name, _must_not_run(name))
        caplog.clear()
        with caplog.at_level(logging.DEBUG):
            assert compute_trade(dataclasses.replace(booked, pair_type=pair_type), 1_000_000,
                                 quiet=quiet) is None
        # One WARNING, quiet or not, naming the pair and its type: no
        # "Trade computed" line
        assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
            (logging.WARNING,
             f"Pair 'booked pair' not sized: its type is {pair_type!r}, not a time-series "
             "pair, and the bot trades time-series pairs only")]

    def test_a_refused_pair_with_no_title_is_named_by_its_tickers(self, caplog):
        pair = dataclasses.replace(make_booked_pair([(_TS_PA, _TS_NB, 100)], pB=_TS_PB),
                                   pair_type="same_title", canonical_title="")
        with caplog.at_level(logging.WARNING):
            assert compute_trade(pair, 1_000_000) is None
        [record] = caplog.records
        assert record.getMessage() == (
            "Pair A1 / B1 not sized: its type is 'same_title', not a time-series pair, "
            "and the bot trades time-series pairs only")

    def test_returns_none_when_no_spread(self):
        # pA + nB = 0.50 + 0.50 = 1.0 means zero gross spread: a contract pair
        # costs the $1 it can win. The mid spread is usable (0.60 / 0.50 on the
        # later market gives a YES midpoint of 0.55, the earlier's is 0.50), so
        # the refusal comes from the leg prices and not from a missing forecast
        pair = make_pair(pA=0.50, pB=0.60, nB=0.50)
        assert scanner.pair_mid_spread(pair) == pytest.approx(0.05)
        assert compute_trade(pair, 100_000) is None

    def test_returns_none_when_spread_negative(self):
        # pA + nB = 0.60 + 0.50 = 1.10 > 1: the bot pays more than it can earn.
        # The later market's YES midpoint is (0.80 + 0.50) / 2 = 0.65 and the
        # earlier's is (0.60 + 0.60) / 2 = 0.60, a usable mid spread of 0.05
        pair = make_pair(pA=0.60, pB=0.80, nB=0.50)
        assert scanner.pair_mid_spread(pair) == pytest.approx(0.05)
        assert compute_trade(pair, 100_000) is None

    def test_returns_none_when_price_at_boundary(self):
        # A leg price of 0 or 1 is a settled market and breaks the fee formula.
        # The mid spread is held at the reference pair's 0.30 so each case
        # reaches the leg-price check instead of stopping for want of a forecast
        for kwargs in ({"pA": 0.0}, {"pA": 1.0}, {"nB": 0.0}, {"nB": 1.0}):
            pair = make_pair(mid_spread=0.30, **kwargs)
            assert compute_trade(pair, 1_000_000) is None, kwargs
        # Control: a price just inside the boundary does size
        assert compute_trade(make_pair(pA=0.01, mid_spread=0.30), 1_000_000) is not None
        assert compute_trade(make_pair(nB=0.01, mid_spread=0.30), 1_000_000) is not None

    def test_time_series_boundary_checks_use_leg_prices(self):
        # For time_series the leg prices are pA/nB — a boundary nA or pB (not
        # leg prices) must NOT reject, while a boundary pA or nB must. nA and
        # pB reach the sizer only through the mid spread enrichment writes
        # from the books' tops, held here at the 0.30 of a book with no width,
        # so every case reaches the leg-price checks rather than stopping for
        # want of a forecast
        ok = make_pair(pA=0.30, pB=0.60, nA=0.0, nB=0.40, pair_type="time_series",
                       mid_spread=0.30)
        assert compute_trade(ok, 1_000_000) is not None
        assert compute_trade(make_pair(pA=0.0, pB=0.60, nB=0.40, pair_type="time_series",
                                       mid_spread=0.30), 1_000_000) is None
        assert compute_trade(make_pair(pA=0.30, pB=0.60, nB=1.0, pair_type="time_series",
                                       mid_spread=0.30), 1_000_000) is None

    def test_returns_trade_spec_for_valid_time_series_pair(self):
        # Reference pair: p = 1 - 0.75 * 0.30 = 0.775 from the mid spread;
        # pA + nB = 0.70 < 1, so a $0.30 gross win per contract pair gives a
        # positive Kelly fraction (about 0.162)
        pair = make_pair()
        result = compute_trade(pair, 100_000)
        assert result is not None
        assert result.x >= 1
        assert result.y == result.x
        assert result.min_payoff > 0

    def test_kelly_fraction_capped_at_budget_fraction(self):
        # When Kelly's f* is over the per-trade cap, the Kelly fraction must
        # not exceed BUDGET_FRACTION (0.20 here). YES on the earlier market at
        # 0.01 and NO on the later at 0.01: a contract pair costs $0.02 and
        # wins $0.98. Both books have no width (the later YES ask 0.99 equals
        # its YES bid, 1 - 0.01), so the mid spread is 0.99 - 0.01 = 0.98 and
        # p = 1 - 0.75 * 0.98 = 0.265. The fee approximation is
        # 0.07 * 2 * 0.01 * 0.99 = 0.001386, so b = (0.98 - 0.001386) /
        # (0.02 + 0.001386) = 45.76 and f* = 0.265 - 0.735 / 45.76 = 0.249,
        # over the 0.20 cap (on books that are not crossed a time-series f*
        # stays under 1 - k = 0.25)
        pair = make_pair(pA=0.01, pB=0.99, nB=0.01)
        assert _ts_kelly_fraction(0.01, 0.99, 0.01) > config.BUDGET_FRACTION
        result = compute_trade(pair, 1_000_000)
        assert result is not None
        assert result.kelly_fraction <= config.BUDGET_FRACTION + 1e-9
        assert result.kelly_fraction == pytest.approx(config.BUDGET_FRACTION)

    def test_respects_max_contracts_limit(self):
        # $10,000 would buy about 2,200 contract pairs; the depth limit of 2 binds
        pair = make_pair(max_contracts=2)
        result = compute_trade(pair, 1_000_000)
        assert result is not None
        assert result.x == 2

    def test_returns_none_when_fees_eat_spread_at_small_n(self):
        # Ceiling-rounded fees can consume the profit at a small count even
        # though the continuous fee approximation leaves an edge. YES on the
        # earlier market at 0.97 and NO on the later at 0.015: a contract pair
        # costs $0.985 and wins $1, a gross win of $0.015. Both books have no
        # width (the later YES ask 0.985 equals its YES bid, 1 - 0.015), so the
        # mid spread is 0.985 - 0.97 = 0.015 and p = 1 - 0.75 * 0.015 =
        # 0.98875. The fee approximation 0.07 * (0.97 * 0.03 + 0.015 * 0.985)
        # = 0.00307 leaves an edge of 0.01193 a pair, so b = 0.01193 /
        # (0.985 + 0.00307) = 0.01207 and Kelly's f* = 0.98875 - 0.01125 /
        # 0.01207 = 0.0569, under the 20% cap. At one contract pair each leg's
        # exact fee (0.07 * 0.97 * 0.03 = $0.0020 and 0.07 * 0.015 * 0.985 =
        # $0.0010) rounds UP to $0.01, so the win pays 0.015 - 0.02 = -$0.005:
        # not worth buying
        pair = make_pair(pA=0.97, pB=0.985, nB=0.015)
        assert scanner.pair_mid_spread(pair) == pytest.approx(0.015)
        fee = fee_per_pair_approx(0.97, 0.015)
        b = ((1.0 - 0.985) - fee) / (0.985 + fee)
        p = time_series_profit_prob(0.015)
        f = p - (1.0 - p) / b
        assert (1.0 - 0.985) - fee > 0
        assert f == pytest.approx(0.0569, abs=1e-4)
        assert fee_leg_exact(1, 0.97) == pytest.approx(0.01)
        assert fee_leg_exact(1, 0.015) == pytest.approx(0.01)
        # A $20 balance: budget 20 * 0.0569 = $1.138 buys floor(1.138 / 0.985)
        # = 1 pair, which costs 0.985 + 0.01 + 0.01 = $1.005 and fits, so the
        # refusal is the fee rounding and not the budget
        assert max_affordable_pairs(2_000, 0.985, f) == 1
        assert compute_trade(pair, 2_000) is None
        # A $1,000 balance buys enough pairs (the fee rounds up at most a cent
        # a leg) that the win pays: budget $56.90 buys floor(56.90 / 0.985) =
        # 57 pairs, costing 57 * 0.985 = $56.145 plus fees of $0.12 (0.07 * 57
        # * 0.97 * 0.03 = 0.1161) and $0.06 (0.07 * 57 * 0.015 * 0.985 =
        # 0.0590), $56.325 in all, and the win pays 57 * 0.015 - 0.18 = $0.675
        result = compute_trade(pair, 100_000)
        assert result is not None
        assert result.x == 57
        assert result.min_payoff == pytest.approx(0.675)
        assert result.min_payoff > 0

    def test_days_to_close_at_least_one(self):
        # The later market closes in 30 days (the earlier in 15), and capital
        # is tied up until both resolve, so the count is the whole days left
        # until the later close, rounded down: 29, or 30 if no time passes
        # between building the pair and sizing it
        pair = make_pair()
        result = compute_trade(pair, 100_000)
        assert result is not None
        assert result.days_to_close >= 1
        assert result.days_to_close in (29, 30)

    def test_returns_none_when_budget_cannot_afford_one_contract(self):
        # Balance $1: the reference pair's Kelly fraction is about 0.162,
        # under the 20% cap, so the budget is about $0.16, less than one pair
        # at pA + nB = 0.30 + 0.40 = $0.70. Forcing n=1 would silently exceed
        # the Kelly fraction, so: None.
        pair = make_pair()
        assert compute_trade(pair, 100) is None

    def test_total_cost_with_fees_exceeds_total_cost(self):
        # The fee-inclusive cost must include both legs' exact taker fees
        pair = make_pair()
        result = compute_trade(pair, 100_000)
        assert result is not None
        assert result.total_cost_with_fees > result.total_cost

    def test_per_leg_costs_sum_to_total(self):
        # cost_with_fees_a + cost_with_fees_b must equal total_cost_with_fees —
        # same terms, same fee calls, just not summed together. This is the
        # invariant the collateral transfer planner relies on.
        pair = make_pair()
        result = compute_trade(pair, 100_000)
        assert result is not None
        assert result.cost_with_fees_a + result.cost_with_fees_b == pytest.approx(
            result.total_cost_with_fees
        )

    def test_per_leg_costs_match_component_construction(self):
        # Each leg's cost is that leg's own contracts-times-price plus its own
        # exact ceiling-rounded fee — verify against a direct re-derivation
        # rather than trusting compute_trade's internal arithmetic. Market A's
        # leg is the YES at pA; market B's is the NO at nB.
        pair = make_pair()
        result = compute_trade(pair, 100_000)
        assert result is not None
        assert result.cost_with_fees_a == pytest.approx(
            result.x * pair.pA + fee_leg_exact(result.x, pair.pA)
        )
        assert result.cost_with_fees_b == pytest.approx(
            result.y * pair.nB + fee_leg_exact(result.y, pair.nB)
        )

    def test_fee_inclusive_cost_never_exceeds_kelly_budget(self):
        # Regression: n must not be derived from budget_dollars / (pA + nB),
        # which excludes fees entirely — fees added on top afterward could push
        # total_cost_with_fees over the capped Kelly budget the fraction was
        # supposed to bound. A $48.00 portfolio value with the reference pair
        # reproduces the overshoot a fee-less count would make: Kelly fraction
        # 0.1620 gives a budget of 48.00 * 0.1620 = $7.7765; the naive count is
        # floor(7.7765 / 0.70) = 11 pairs, costing 11 * 0.70 = $7.70 plus exact
        # fees ceil(0.07 * 11 * 0.30 * 0.70 = 0.1617) = $0.17 on the YES leg
        # and ceil(0.07 * 11 * 0.40 * 0.60 = 0.1848) = $0.19 on the NO leg,
        # $8.06 in all against the $7.7765 budget. Ten pairs fit: $7.00 +
        # $0.15 + $0.17 = $7.32.
        pair = make_pair()
        result = compute_trade(pair, 4800)
        assert result is not None
        budget_dollars = (4800 / 100.0) * result.kelly_fraction
        assert result.x == 10
        assert result.total_cost_with_fees == pytest.approx(7.32)
        assert result.total_cost_with_fees <= budget_dollars + 1e-9
        # The overshoot the fee loop prevents: 11 pairs, fee-inclusive, do not fit
        assert 11 * (_TS_PA + _TS_NB) + fee_leg_exact(11, _TS_PA) + fee_leg_exact(
            11, _TS_NB) > budget_dollars


@pytest.mark.usefixtures("pre_toggle_defaults")
class TestComputeTradeTimeSeries:
    """The plan's flow-through fixture through compute_trade: YES on the
    earlier contract at 0.30 and NO on the later at 0.40 (later YES ask 0.60),
    $10,000 balance. Every expectation is derived from the config helpers in
    the test, not hardcoded, except the contract count and the dollar figures
    the plan pins, all worked under pre_toggle_defaults (k 0.75, a 20% cap)."""

    @staticmethod
    def _pair(**overrides) -> MagicMock:
        kwargs = {"pA": _TS_PA, "pB": _TS_PB, "nA": _TS_NA, "nB": _TS_NB, "pair_type": "time_series"}
        kwargs.update(overrides)
        return make_pair(**kwargs)

    def test_costs_are_on_the_leg_prices(self):
        result = compute_trade(self._pair(), 1_000_000)
        assert result is not None
        x = result.x
        assert result.y == x
        # total_cost = x * (pA + nB), NOT x * (nA + pB) = x * 1.30
        assert result.total_cost == pytest.approx(x * (_TS_PA + _TS_NB))
        assert result.cost_with_fees_a == pytest.approx(x * _TS_PA + fee_leg_exact(x, _TS_PA))
        assert result.cost_with_fees_b == pytest.approx(x * _TS_NB + fee_leg_exact(x, _TS_NB))
        assert result.cost_with_fees_a + result.cost_with_fees_b == pytest.approx(
            result.total_cost_with_fees
        )

    def test_kelly_p_and_fraction_from_config_helpers(self):
        result = compute_trade(self._pair(), 1_000_000)
        assert result is not None
        assert result.kelly_p == pytest.approx(time_series_profit_prob(
            config.time_series_mid_spread(_TS_PA, _TS_NA, _TS_PB, _TS_NB)))
        assert result.kelly_p == pytest.approx(0.775)
        expected_f = _ts_kelly_fraction(_TS_PA, _TS_PB, _TS_NB)
        # ~0.1620 — below the 20% cap, so Kelly (not the cap) sizes this pair.
        # (0.1884 under the pre-DR-62 fee-less Kelly denominator; the gate is
        # strictly tighter now, so every size is the same or smaller.)
        assert expected_f == pytest.approx(0.1620, abs=1e-4)
        assert expected_f < config.BUDGET_FRACTION
        assert result.kelly_fraction == pytest.approx(expected_f)

    def test_flow_through_dollar_figures(self):
        # Kelly budget 1620.11 → raw n 2314, shrunk by the fee loop to 2214:
        # cost 1549.80, exact fees 32.55 + 37.20 = 69.75, cash out 1619.55,
        # win-scenario profit 2214 * 0.30 - 69.75 = 594.45
        result = compute_trade(self._pair(), 1_000_000)
        assert result is not None
        assert result.x == 2214
        assert result.total_cost == pytest.approx(1549.80)
        assert result.total_cost_with_fees == pytest.approx(1619.55)
        assert result.min_payoff == pytest.approx(594.45)
        assert result.total_cost_with_fees <= 10_000.0 * result.kelly_fraction + 1e-9

    def test_min_payoff_is_the_win_scenario_profit(self):
        # min_payoff = n * (1 - pA - nB) - exact fees; the in-between cell
        # loses total_cost_with_fees in full (there is no floor for time_series)
        result = compute_trade(self._pair(), 1_000_000)
        assert result is not None
        n = result.x
        assert result.min_payoff == pytest.approx(
            n * (1.0 - _TS_PA - _TS_NB) - fee_leg_exact(n, _TS_PA) - fee_leg_exact(n, _TS_NB)
        )

    def test_wide_later_book_returns_none(self):
        # Same YES-ask gap, later NO ask 0.50 instead of 0.40: pA + nB = 0.80
        # drives f* negative — Kelly says the market's in-between mass is not
        # overstated enough to pay for the wider book
        assert _ts_kelly_fraction(_TS_PA, _TS_PB, 0.50) < 0
        assert compute_trade(self._pair(nB=0.50), 1_000_000) is None

    def test_wide_gap_is_capped_at_budget_fraction(self):
        # 0.30 → 0.85 with NO ask 0.15: f* ≈ 0.216 → capped to BUDGET_FRACTION.
        # The gap had to widen from 0.40 to 0.55 with the fee-inclusive Kelly
        # denominator (DR-62): at the old 0.30 → 0.70 / 0.30 fixture f* is now
        # 0.1905, just under the cap, so the cap no longer binds there.
        assert _ts_kelly_fraction(0.30, 0.85, 0.15) > config.BUDGET_FRACTION
        result = compute_trade(self._pair(pB=0.85, nB=0.15), 1_000_000)
        assert result is not None
        assert result.kelly_fraction == pytest.approx(config.BUDGET_FRACTION)

    def test_respects_depth_cap(self):
        result = compute_trade(self._pair(max_contracts=100), 1_000_000)
        assert result is not None
        assert result.x == 100
        assert result.total_cost == pytest.approx(70.0)

    def test_nA_and_pB_are_not_priced(self):
        # The sizer reads the pair's mid spread (enrichment writes it from the
        # tops of the books), never its nA or pB: with the mid spread held,
        # other nA and pB quotes leave every figure untouched...
        base = compute_trade(self._pair(), 1_000_000)
        other = compute_trade(
            self._pair(nA=0.99, pB=0.85, mid_spread=_TS_PB - _TS_PA), 1_000_000)
        assert base is not None and other is not None
        assert (base.x, base.kelly_p, base.kelly_fraction, base.total_cost,
                base.min_payoff) == (other.x, other.kelly_p, other.kelly_fraction,
                                     other.total_cost, other.min_payoff)
        # ...while the mid spread alone moves p, and with it the fraction and n
        narrower = compute_trade(self._pair(mid_spread=0.20), 1_000_000)
        assert narrower is not None
        assert narrower.kelly_p == pytest.approx(time_series_profit_prob(0.20))
        assert narrower.kelly_fraction > base.kelly_fraction
        assert narrower.x > base.x
        assert narrower.total_cost / narrower.x == pytest.approx(_TS_PA + _TS_NB)


def _live(k: float = 0.75, cap: float = 0.20) -> LiveSettings:
    """A LiveSettings at the given k and per-trade cap, tier floors on and no band."""
    return LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=k,
                        size_cap=cap)


@pytest.mark.usefixtures("pre_toggle_defaults")
class TestComputeTradeSettings:
    """compute_trade reads k and the per-trade cap from ONE LiveSettings, hands
    it to every internal helper, and resolves config.py's only when handed none.
    "The default" is pre_toggle_defaults' (k 0.75, a 20% cap)."""

    _TS_WIDE = {"pA": 0.30, "pB": 0.85, "nA": 0.70, "nB": 0.15, "pair_type": "time_series"}
    _TS = {"pA": _TS_PA, "pB": _TS_PB, "nA": _TS_NA, "nB": _TS_NB, "pair_type": "time_series"}

    def test_the_reference_pairs(self):
        assert _ts_kelly_fraction(0.30, 0.85, 0.15) == pytest.approx(0.2163, abs=1e-4)

    def test_an_explicit_cap_binds_where_the_default_would(self):
        ts = make_pair(**self._TS_WIDE)
        # The time-series f* (~0.216, at k 0.75) is over the default 20% cap
        default = compute_trade(ts, 1_000_000)
        assert default.kelly_fraction == pytest.approx(config.BUDGET_FRACTION)
        # ... and sits between the caps: an explicit 0.20 binds, 0.35 does not
        assert compute_trade(ts, 1_000_000, settings=_live(cap=0.20)).kelly_fraction == \
            pytest.approx(0.20)
        assert compute_trade(ts, 1_000_000, settings=_live(cap=0.35)).kelly_fraction == \
            pytest.approx(_ts_kelly_fraction(0.30, 0.85, 0.15))
        # At k 0.5 the same pair's mid spread 0.55 gives p = 1 - 0.5 * 0.55 =
        # 0.725; the fee approximation is 0.07 * (0.30 * 0.70 + 0.15 * 0.85) =
        # 0.0236, b = (0.55 - 0.0236) / (0.45 + 0.0236) = 1.111 and
        # f* = 0.725 - 0.275 / 1.111 = 0.478, over both caps: an explicit 0.35
        # binds where the default 0.20 would, and buys more
        narrow = compute_trade(ts, 1_000_000, settings=_live(k=0.5, cap=0.20))
        wider = compute_trade(ts, 1_000_000, settings=_live(k=0.5, cap=0.35))
        assert narrow.kelly_fraction == pytest.approx(0.20)
        assert wider.kelly_fraction == pytest.approx(0.35)
        # Both 0.20 runs have a $2,000 budget at the same prices, so they buy
        # the same count, and the 0.35 run buys more than either
        assert narrow.x == default.x
        assert wider.x > narrow.x
        assert wider.x > default.x
        # ... on the booked path too (_solve_marginal_size -> _evaluate_size)
        booked = make_booked_pair([(0.30, 0.15, 1_000_000.0)], pB=0.85)
        assert compute_trade(booked, 1_000_000,
                             settings=_live(k=0.5, cap=0.35)).kelly_fraction == \
            pytest.approx(0.35)

    def test_k_changes_p(self):
        pair = make_pair(**self._TS)
        base = compute_trade(pair, 1_000_000, settings=_live())
        at_06 = compute_trade(pair, 1_000_000, settings=_live(k=0.6))
        assert base.kelly_p == pytest.approx(0.775)
        assert at_06.kelly_p == pytest.approx(1.0 - 0.6 * (_TS_PB - _TS_PA))
        assert at_06.kelly_p == pytest.approx(time_series_profit_prob(
            config.time_series_mid_spread(_TS_PA, _TS_NA, _TS_PB, _TS_NB), k=0.6))
        assert at_06.kelly_fraction > base.kelly_fraction
        # The booked path prices at the run's k too (one flat level: one price at every n)
        booked = make_booked_pair([(_TS_PA, _TS_NB, 1_000_000.0)], pB=_TS_PB)
        spec = compute_trade(booked, 1_000_000, settings=_live(k=0.6))
        assert spec is not None
        assert spec.kelly_p == pytest.approx(at_06.kelly_p)
        # _kelly_p reads the same k
        assert strategy._kelly_p(pair, _live(k=0.6)) == pytest.approx(at_06.kelly_p)

    @pytest.mark.parametrize("pair_type", _OTHER_PAIR_TYPES, ids=_OTHER_PAIR_TYPE_IDS)
    def test_a_pair_that_is_not_time_series_sizes_nothing(self, pair_type):
        # compute_trade refuses any pair that is not time-series before it
        # sizes it, so no per-trade cap sizes one: not even on the quotes and
        # mid spread the time-series pair beside it sizes on at every cap
        ts = make_pair(**self._TS_WIDE)
        other = make_pair(**{**self._TS_WIDE, "pair_type": pair_type},
                          mid_spread=ts.mid_spread)
        for cap in (0.05, 0.10, 0.20, 0.35, 1.0):
            s = _live(cap=cap)
            assert compute_trade(other, 1_000_000, settings=s) is None, cap
            # ... while the time-series pair sizes at min(cap, f*)
            assert compute_trade(ts, 1_000_000, settings=s).kelly_fraction == pytest.approx(
                min(cap, _ts_kelly_fraction(0.30, 0.85, 0.15))), cap
        # ... on the booked path too: the same books size as a time-series pair
        booked = make_booked_pair([(0.30, 0.15, 1_000_000.0)], pB=0.85)
        assert compute_trade(booked, 1_000_000, settings=_live(cap=1.0)) is not None
        assert compute_trade(dataclasses.replace(booked, pair_type=pair_type), 1_000_000,
                             settings=_live(cap=1.0)) is None
        # ... and with no settings handed, from config.py's
        assert compute_trade(other, 1_000_000) is None

    def test_none_is_config_pys_settings_read_at_call_time(self, monkeypatch):
        for kwargs in (self._TS_WIDE, self._TS):
            pair = make_pair(**kwargs)
            implicit = compute_trade(pair, 1_000_000)
            explicit = compute_trade(pair, 1_000_000, settings=live_settings())
            assert (implicit.x, implicit.kelly_fraction, implicit.kelly_p,
                    implicit.total_cost_with_fees) == (
                explicit.x, explicit.kelly_fraction, explicit.kelly_p,
                explicit.total_cost_with_fees)
        # Resolved at CALL time, from config.py's constants: at k 0.5 the wide
        # pair's f* (0.478) is over a 0.35 cap, which then binds it
        monkeypatch.setattr(config, "BUDGET_FRACTION", 0.35)
        monkeypatch.setattr(config, "TIME_SERIES_INTERVAL_PROB_DISCOUNT", 0.5)
        assert compute_trade(make_pair(**self._TS_WIDE), 1_000_000).kelly_fraction == \
            pytest.approx(0.35)
        monkeypatch.setattr(config, "TIME_SERIES_INTERVAL_PROB_DISCOUNT", 0.6)
        assert compute_trade(make_pair(**self._TS), 1_000_000).kelly_p == pytest.approx(0.82)

    def test_time_series_fraction_stays_under_one_minus_k(self):
        # With no per-trade cap, 1 - k bounds a time-series f* whenever
        # neither book is crossed: the reference YES ask at or above the
        # later book's YES bid, and the earlier book's YES ask at or above
        # its own YES bid (here nA is 1 - its YES ask). See
        # config.max_kelly_fraction, which relies on it
        rng = random.Random(20260927)
        balance = 1_000_000
        for k in (0.4, 0.6, 0.75, 0.8, 0.9):
            s = _live(k=k, cap=1.0)
            bound = config.max_kelly_fraction("time_series", s)
            sized = 0
            books = [[(0.02, 0.02, 500.0)], [(0.05, 0.05, 50.0), (0.06, 0.07, 5000.0)]]
            for _ in range(300):
                pa, nb = rng.randint(1, 49) / 100, rng.randint(1, 49) / 100
                levels = []
                for _level in range(rng.randint(1, 3)):
                    levels.append((pa, nb, float(rng.randint(10, 2000))))
                    pa = round(pa + rng.randint(0, 3) / 100, 2)
                    nb = round(nb + rng.randint(0, 3) / 100, 2)
                books.append(levels)
            for levels in books:
                best_nb = levels[0][1]
                # The reference YES ask, at or above the later book's YES bid
                pB = rng.randint(round((1.0 - best_nb) * 100), 99) / 100
                for pair in (make_booked_pair(levels, pB=pB),
                             make_pair(pA=levels[0][0], pB=pB, nA=1 - levels[0][0],
                                       nB=best_nb, pair_type="time_series")):
                    spec = compute_trade(pair, balance, settings=s)
                    if spec is None:
                        continue
                    sized += 1
                    assert spec.kelly_fraction < 1.0 - k, (k, levels, pB, spec.kelly_fraction)
                    assert spec.kelly_fraction <= bound, (k, levels, pB)
            # Non-vacuous at every k, the 0.9 extreme included
            assert sized > 0, k


def _silent(*_args, **_kwargs) -> None:
    """
    A log callable for scanner._enrich_pair that drops its lines.

    Args:
        *_args: The level, message and its arguments, ignored.
        **_kwargs: Ignored.
    """


def _random_ts_case(rng: random.Random, *, crossed: str | None = None) -> tuple:
    """
    One random time-series pair, its two books, and a run's settings.

    The books are two-sided, as scanner._enrich_pair reads them: EARLY's NO
    bids are the YES leg's asks and its YES bids its NO asks; LATE's YES bids
    are the NO leg's asks and its NO bids its YES ask (the reference). Each
    side has one to four levels on a cent grid (a tenth of a cent now and
    then). Each book's top is uncrossed (its YES ask at or above its own YES
    bid), with no width a third of the time; crossed names the one book
    ("EARLY" or "LATE") whose YES ask is put below its own YES bid instead,
    by at least a tick.

    Args:
        rng (random.Random): The draws' source.
        crossed (str | None): Keyword-only. "EARLY", "LATE" or None.

    Returns:
        tuple: (pair, ob_a, ob_b, settings, portfolio value in cents, cash in
            cents or None).
    """
    tick = 0.01 if rng.random() < 0.85 else 0.001

    def draw(lo: float, hi: float) -> float:
        # A multiple of the tick in [lo, hi]
        return round(rng.randint(round(lo / tick), max(round(lo / tick), round(hi / tick)))
                     * tick, 4)

    yes_ask_a = draw(0.01, 0.80)
    no_ask_b = draw(0.01, max(0.01, 0.97 - yes_ask_a))
    yes_bid_b = round(1.0 - no_ask_b, 4)
    if crossed == "LATE":
        ref = draw(max(0.01, yes_bid_b - 0.15), yes_bid_b - tick)
    else:
        ref = yes_bid_b if rng.random() < 1 / 3 else draw(yes_bid_b, min(0.99, yes_bid_b + 0.15))
    if crossed == "EARLY":
        yes_bid_a = draw(yes_ask_a + tick, min(0.99, yes_ask_a + 0.15))
    else:
        yes_bid_a = yes_ask_a if rng.random() < 1 / 3 else draw(0.01, yes_ask_a)

    def ladder(top: float, step_sign: int) -> list:
        # Bids from `top` away from it, one to four levels, each with its own size
        bids, price = [], top
        for _ in range(rng.randint(1, 4)):
            if not 0.0001 <= price <= 0.9999:
                break
            bids.append([str(round(price, 4)), str(rng.randint(1, 5000))])
            price = round(price + step_sign * tick * rng.randint(1, 3), 4)
        return bids

    # Lower bids are worse: a YES ask from a NO bid rises as the bid falls
    ob_a = {"no": ladder(round(1.0 - yes_ask_a, 4), -1), "yes": ladder(yes_bid_a, -1)}
    ob_b = {"yes": ladder(yes_bid_b, -1), "no": ladder(round(1.0 - ref, 4), -1)}
    early = datetime(2026, 3, 1, tzinfo=UTC)
    pair = CandidatePair(
        market_a=SimpleNamespace(ticker="EARLY", close_time=early),
        market_b=SimpleNamespace(ticker="LATE", close_time=early + timedelta(days=10)),
        pA=yes_ask_a, pB=ref, nA=round(1.0 - yes_bid_a, 4), nB=no_ask_b, tradeable=True,
        canonical_title="random pair", pair_type="time_series")
    settings = LiveSettings(
        tier_floors=rng.random() < 0.3, spread_band=rng.choice(((0.0, 1.0), (0.0, 0.5))),
        interval_discount=rng.choice((0.3, 0.5, 0.6, 0.7, 0.75, 0.8, 0.9, 0.95)),
        size_cap=rng.choice((0.05, 0.1, 0.2, 0.5, 1.0)))
    value = rng.choice((20_000, 1_000_000, 100_000_000))
    cash = rng.choice((None, value, value // 3, 500))
    return pair, ob_a, ob_b, settings, value, cash


def _top_kelly_fraction(pair: CandidatePair, k: float) -> float:
    """
    The uncapped Kelly fraction at the top of a priced pair's books.

    Its legs cost least there, so no size reaches a larger one: the chance
    of profit is the same at every size (strategy._kelly_p_at), and Kelly's
    b only falls as the fills rise.

    Args:
        pair (CandidatePair): A time-series pair enrichment priced, with a
            usable mid spread.
        k (float): The time-series discount.

    Returns:
        float: p - (1 - p) / b at the best level's two prices.
    """
    top_a, top_b, _qty = pair.depth_levels[0]
    fee = fee_per_pair_approx(top_a, top_b)
    b = (1.0 - top_a - top_b - fee) / (top_a + top_b + fee)
    p = strategy._kelly_p_at(pair, k)
    return p - (1.0 - p) / b


class TestForecastReadsTheMidSpread:
    """The time-series forecast reads the mid spread (DR-78): the later
    market's midpoint minus the earlier one's, a midpoint being halfway
    between a market's YES ask and its YES bid. It is the same at every
    order size, the sizer refuses a pair without one, and with neither book
    crossed no Kelly share reaches 1 - k. Figures at k 0.75 (_live)."""

    def test_p_is_the_same_at_every_size_on_a_multi_level_book(self):
        # Three levels a leg, so the fills (and the YES-ask gap at the YES
        # fill) move with the size; the forecast does not
        levels = [(0.30, 0.40, 100.0), (0.32, 0.41, 100.0), (0.35, 0.42, 100.0)]
        pair = make_booked_pair(levels, pB=0.62)
        assert pair.mid_spread == pytest.approx(0.31)
        expected = time_series_profit_prob(pair.mid_spread, k=0.75)
        fills, ps = set(), set()
        for n in range(1, 301):
            sized = strategy._evaluate_size(pair, pair.depth_levels, n,
                                            _AMPLE_BALANCE_CENTS, _live(), k=0.75)
            if sized is not None:
                fills.add(round(sized.price_a, 9))
                ps.add(sized.p)
        # Non-vacuous: sizes on two levels were priced, at many fills
        assert len(fills) > 50
        assert ps == {expected}
        spec = compute_trade(pair, _AMPLE_BALANCE_CENTS, settings=_live())
        assert spec is not None and spec.kelly_p == expected

    def test_the_ask_gap_says_buy_and_the_mid_spread_says_no(self):
        # EARLY's book is 0.20 wide (YES ask 0.30, YES bid 0.10) and LATE's
        # has no width (YES ask 0.60, NO ask 0.40): the YES-ask gap 0.30
        # would buy, the mid spread 0.40 does not
        pair = make_pair(pA=0.30, nA=0.90, pB=0.60, nB=0.40, pair_type="time_series")
        assert pair.mid_spread == pytest.approx(0.40)
        assert compute_trade(pair, 1_000_000, settings=_live()) is None
        # Control: the same pair forecast at the ask gap buys
        at_gap = make_pair(pA=0.30, nA=0.90, pB=0.60, nB=0.40, pair_type="time_series",
                           mid_spread=0.30)
        spec = compute_trade(at_gap, 1_000_000, settings=_live())
        assert spec is not None and spec.kelly_p == pytest.approx(0.775)

    def test_the_ask_gap_says_no_and_the_mid_spread_says_buy(self):
        # The reverse: LATE's book is 0.10 wide (YES ask 0.70, YES bid 0.60)
        # and EARLY's has none: the YES-ask gap 0.40 would not buy, the mid
        # spread 0.35 does
        pair = make_pair(pA=0.30, nA=0.70, pB=0.70, nB=0.40, pair_type="time_series")
        assert pair.mid_spread == pytest.approx(0.35)
        spec = compute_trade(pair, 1_000_000, settings=_live())
        assert spec is not None
        p = time_series_profit_prob(0.35, k=0.75)
        fee = fee_per_pair_approx(0.30, 0.40)
        assert spec.kelly_p == pytest.approx(p)
        assert spec.kelly_fraction == pytest.approx(p - (1.0 - p) * (0.70 + fee) / (0.30 - fee))
        assert 0.0 < spec.kelly_fraction < 0.05
        # Control: the same pair forecast at the ask gap does not buy
        at_gap = make_pair(pA=0.30, nA=0.70, pB=0.70, nB=0.40, pair_type="time_series",
                           mid_spread=0.40)
        assert compute_trade(at_gap, 1_000_000, settings=_live()) is None

    @pytest.mark.parametrize("mid", [None, 0.0, config.PRICE_EPSILON, -0.05, float("nan")])
    def test_no_usable_mid_spread_is_refused_and_said(self, caplog, mid):
        pair = make_pair(pA=_TS_PA, pB=_TS_PB, nA=_TS_NA, nB=_TS_NB, pair_type="time_series",
                         mid_spread=mid)
        pair.market_a.ticker, pair.market_b.ticker = "EARLY", "LATE"
        line = "No forecast for 'test pair' (EARLY / LATE): no usable mid spread — skipping"
        assert strategy._kelly_p_at(pair, 0.75) is None
        for quiet, level in ((False, logging.INFO), (True, logging.DEBUG)):
            caplog.clear()
            with caplog.at_level(logging.DEBUG):
                assert compute_trade(pair, 1_000_000, settings=_live(), quiet=quiet) is None
            assert [(r.levelno, r.getMessage()) for r in caplog.records] == [(level, line)]
        # The booked path refuses it too
        booked = make_booked_pair([(_TS_PA, _TS_NB, 1000.0)], pB=_TS_PB, mid_spread=mid)
        assert compute_trade(booked, 1_000_000, settings=_live()) is None

    @pytest.mark.parametrize("quiet", [False, True])
    def test_an_add_on_without_one_says_so_on_its_add_on_line_alone(self, caplog, quiet):
        # One line per refused pair: an add-on names the missing forecast on
        # its add-on line, and logs no second line
        pair = dataclasses.replace(
            make_booked_pair([(_TS_PA, _TS_NB, 100.0)], pB=_TS_PB, mid_spread=None),
            held=_held_pair(value=8.0))
        with caplog.at_level(logging.DEBUG):
            assert compute_trade(pair, 1_000_000, settings=_live(), quiet=quiet) is None
        assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
            (logging.DEBUG if quiet else logging.INFO,
             "Not adding to held pair 'booked pair' (A1 / B1): no forecast (no usable mid "
             "spread)")]

    def test_a_spec_without_a_mid_spread_is_never_shrunk(self):
        # _spec_at_count re-checks the expected profit at the forecast, which
        # a pair without a mid spread does not have
        booked = make_booked_pair([(_TS_PA, _TS_NB, 1000.0)], pB=_TS_PB)
        spec = compute_trade(booked, 1_000_000, settings=_live())
        assert spec is not None and spec.x > 10
        assert strategy._spec_at_count(spec, 10) is not None
        bare = dataclasses.replace(spec, pair=dataclasses.replace(spec.pair, mid_spread=None))
        assert strategy._spec_at_count(bare, 10) is None

    def test_the_trade_line_names_the_mid_spread(self, caplog):
        with caplog.at_level(logging.INFO):
            spec = compute_trade(
                make_pair(pA=0.30, nA=0.70, pB=0.70, nB=0.40, pair_type="time_series"),
                1_000_000, settings=_live())
        assert spec is not None
        [line] = [r.getMessage() for r in caplog.records
                  if r.getMessage().startswith("Trade computed")]
        assert f"| p={spec.kelly_p:.2f} (mid spread 0.350) kelly=" in line

    def test_no_kelly_share_reaches_one_minus_k_on_uncrossed_books(self):
        # 10,000 random two-sided books, neither crossed, through enrichment
        # and the sizer. The bound (config.max_kelly_fraction) holds because
        # the later midpoint is at or above its YES bid, which is at least
        # 1 - the NO fill, and the earlier one at or below its YES ask, which
        # is at most the YES fill, so the mid spread exceeds what a winning
        # pair nets after fees (1 - pA - nB - fee at the fills)
        rng = random.Random(20261006)
        tradeable = sized = only_the_bound = near = 0
        for _ in range(10_000):
            pair, ob_a, ob_b, s, value, cash = _random_ts_case(rng)
            priced, refused = scanner._enrich_pair(pair, ob_a, ob_b, value, settings=s,
                                                   cash_cents=cash, log=_silent)
            if refused is not None:
                continue
            tradeable += 1
            k = s.interval_discount
            # Every pair enrichment keeps has a forecast below 1
            assert scanner.pair_mid_spread(priced) is not None
            f_top = _top_kelly_fraction(priced, k)
            assert f_top < 1.0 - k, (k, ob_a, ob_b, f_top)
            near += f_top > 0.97 * (1.0 - k)
            spec = compute_trade(priced, value, settings=s, cash_cents=cash, quiet=True)
            if spec is None:
                continue
            sized += 1
            only_the_bound += s.size_cap > 1.0 - k
            assert spec.kelly_fraction < 1.0 - k, (k, ob_a, ob_b, spec.kelly_fraction)
            assert spec.kelly_fraction <= s.size_cap + 1e-12
            assert spec.kelly_fraction <= config.max_kelly_fraction("time_series", s) + 1e-12
        # Non-vacuous: thousands priced and sized, many where only 1 - k
        # bounds the share, and some within 3% of it
        assert tradeable > 3000 and sized > 2000 and only_the_bound > 500 and near > 50, (
            tradeable, sized, only_the_bound, near)

    @pytest.mark.parametrize("crossed", ["EARLY", "LATE"])
    def test_a_crossed_book_is_never_tradeable(self, crossed):
        # Either book crossed by a tick or more: enrichment refuses the pair.
        # Many of those it refuses as crossed would otherwise reach 1 - k
        rng = random.Random(20261007)
        as_crossed = would_breach = 0
        for _ in range(2_000):
            pair, ob_a, ob_b, s, value, cash = _random_ts_case(rng, crossed=crossed)
            priced, refused = scanner._enrich_pair(pair, ob_a, ob_b, value, settings=s,
                                                   cash_cents=cash, log=_silent)
            assert refused is not None and priced.tradeable is False, (ob_a, ob_b)
            if refused != scanner.ENRICH_CROSSED:
                continue
            as_crossed += 1
            if (scanner.pair_mid_spread(priced) is not None
                    and _top_kelly_fraction(priced, s.interval_discount)
                    >= 1.0 - s.interval_discount):
                would_breach += 1
        assert as_crossed > 1000 and would_breach > 300, (as_crossed, would_breach)


def _held_pair(value: float, count: float = 30.0, fees: float = 0.90) -> HeldPair:
    """A held pair the account holds on A1 (YES) / B1 (NO), worth `value` at
    today's prices, whose two markets paid `fees` in fees: its stake is
    value + fees. It cost $18.90, fees included."""
    return HeldPair(sides=(("A1", "yes"), ("B1", "no")), count=count,
                    cost_dollars=18.9, value_dollars=value, fees_dollars=fees)


class TestComputeTradeAddsToHeldPair:
    """An add-on to a held pair (CandidatePair.held) is sized on its whole
    position: the held pair's stake (its worth at today's prices plus the
    fees paid for it) plus the new trade stays within min(f*, cap) of the
    portfolio value, and the new trade alone within what a new pair would
    get, never more than the cash. Both sizing paths, the bookless one and
    the book search, read it through config.held_pair_fraction."""

    # k 0.75, a 10% cap: the time-series fixture's f* (about 0.16) is capped
    _SETTINGS = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0),
                             interval_discount=0.75, size_cap=0.10)
    # A $211 portfolio value, $150 of it cash
    _VALUE_CENTS = 21_100
    _CASH_CENTS = 15_000

    def _bookless(self, held):
        """The flow-through time-series fixture, bookless, adding to `held`."""
        pair = make_pair(pA=_TS_PA, pB=_TS_PB, nA=_TS_NA, nB=_TS_NB, pair_type="time_series")
        pair.held = held
        return pair

    @staticmethod
    def _booked(held, qty: float = 100):
        """The same pair with one level of book, adding to `held`."""
        pair = make_booked_pair([(_TS_PA, _TS_NB, qty)], pair_type="time_series", pB=_TS_PB)
        return dataclasses.replace(pair, held=held)

    def _size(self, pair, cash_cents=_CASH_CENTS):
        """compute_trade on the class's portfolio value and settings."""
        return compute_trade(pair, self._VALUE_CENTS, settings=self._SETTINGS,
                             cash_cents=cash_cents)

    @pytest.mark.parametrize("path", ["bookless", "booked"])
    def test_the_whole_position_stays_within_its_kelly_share(self, path):
        # Worth $8 plus $0.90 of fees paid: a stake of $8.90
        held = _held_pair(value=8.0)
        assert held.stake_dollars == 8.0 + 0.90 == 8.9
        build = self._bookless if path == "bookless" else self._booked
        spec = self._size(build(held))
        plain = self._size(build(None))
        assert spec is not None and plain is not None
        fraction = config.held_pair_fraction(0.10, 8.9, 211.0)
        assert spec.kelly_fraction == fraction == 0.10 - 8.9 / 211.0
        # Old and new together, fees included, within 10% of the portfolio value ...
        assert held.stake_dollars + spec.total_cost_with_fees <= 0.10 * 211.0 + 1e-9
        # ... the new stake within the add-on's budget, what the share is
        # missing ($12.20), with no tolerance ...
        assert spec.total_cost_with_fees <= config.kelly_budget(211.0, fraction, 150.0)
        assert config.kelly_budget(211.0, fraction, 150.0) == pytest.approx(12.20, abs=1e-12)
        # ... and never more than a new pair would get of the same value and cash
        assert spec.total_cost_with_fees <= config.kelly_budget(211.0, 0.10, 150.0)
        # 16 pairs ($11.71) where the same pair without the held stake buys 28 ($20.50)
        assert (spec.x, plain.x) == (16, 28)
        assert spec.total_cost_with_fees == pytest.approx(11.71)
        # The held pair reaches the spec the trader and the reports read
        assert pair_held(spec.pair) is held

    @pytest.mark.parametrize("path", ["bookless", "booked"])
    def test_the_fees_paid_shrink_the_add_on(self, path):
        # The same $8 worth with its fees left out would be sized as a stake
        # of $8 and buy 17 pairs ($12.44): each dollar of fees paid is a
        # dollar less for the add-on
        build = self._bookless if path == "bookless" else self._booked
        with_fees = self._size(build(_held_pair(value=8.0)))
        fee_free = self._size(build(_held_pair(value=8.0, fees=0.0)))
        assert (with_fees.x, fee_free.x) == (16, 17)
        assert fee_free.total_cost_with_fees == pytest.approx(12.44)
        assert fee_free.kelly_fraction == 0.10 - 8.0 / 211.0 > with_fees.kelly_fraction

    @pytest.mark.parametrize("path", ["bookless", "booked"])
    def test_the_cash_binds_an_add_on_as_it_binds_a_new_pair(self, path):
        # $10 of cash is less than the $12.20 the add-on may take: the cash
        # sets the budget, for the add-on and a new pair alike
        build = self._bookless if path == "bookless" else self._booked
        spec = self._size(build(_held_pair(value=8.0)), cash_cents=1_000)
        plain = self._size(build(None), cash_cents=1_000)
        assert spec is not None and plain is not None
        assert spec.x == plain.x == 13
        assert spec.total_cost_with_fees == plain.total_cost_with_fees <= 10.0
        # Only the share Kelly reports differs
        assert spec.kelly_fraction == config.held_pair_fraction(0.10, 8.9, 211.0)
        assert plain.kelly_fraction == 0.10

    @pytest.mark.parametrize("path", ["bookless", "booked"])
    def test_a_pair_holding_little_sizes_as_a_new_pair(self, path):
        # $1 of worth and $0.90 of fees held against a $10,000 portfolio with
        # no cap: what the share is missing is far more than the $150 of cash,
        # so the cash sets both sizes
        settings = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0),
                                interval_discount=0.75, size_cap=1.0)
        build = self._bookless if path == "bookless" else self._booked
        held = _held_pair(value=1.0)
        assert held.stake_dollars == pytest.approx(1.90)
        spec = compute_trade(build(held), 1_000_000, settings=settings, cash_cents=15_000)
        plain = compute_trade(build(None), 1_000_000, settings=settings, cash_cents=15_000)
        assert spec is not None and plain is not None
        assert (spec.x, spec.total_cost_with_fees) == (plain.x, plain.total_cost_with_fees)
        assert spec.total_cost_with_fees <= 150.0
        # The share it reports is the new pair's less what the pair stakes
        assert spec.kelly_fraction == config.held_pair_fraction(
            plain.kelly_fraction, held.stake_dollars, 10_000.0) == (
            plain.kelly_fraction - held.stake_dollars / 10_000.0)

    @pytest.mark.parametrize("path", ["bookless", "booked"])
    def test_a_pair_at_its_kelly_share_adds_nothing_and_says_so_once(self, path, caplog):
        # Worth $30 at today's prices, plus $0.90 of fees, against 10% of a
        # $211 portfolio: nothing is missing
        held = _held_pair(value=30.0)
        pair = self._bookless(held) if path == "bookless" else self._booked(held, qty=1000)
        with caplog.at_level(logging.INFO):
            assert self._size(pair) is None
        lines = [r.getMessage() for r in caplog.records
                 if r.getMessage().startswith("Not adding to held pair")]
        # One line, however many sizes the book search tried
        assert lines == [
            f"Not adding to held pair {scanner.pair_full_name(pair)}: it already holds its "
            "Kelly share (30 contracts each, worth $30.00 at today's prices, fees paid "
            "$0.90, portfolio value $211.00)"]

    @pytest.mark.parametrize("path", ["bookless", "booked"])
    def test_a_pair_that_bought_its_share_adds_nothing_at_unchanged_prices(
            self, path, caplog):
        # Last run: $205.00, all cash, bought a new pair's whole 10% share, 28
        # pairs for $20.50 ($19.60 of contracts and $0.90 of fees). This run,
        # at unchanged prices: the pair is worth $19.60, the fees are spent,
        # so the portfolio value is $204.10 ($184.50 of cash). Its stake,
        # $20.50 with the fees, is more than 10% of $204.10 ($20.41)
        build = self._bookless if path == "bookless" else (
            lambda held: self._booked(held, qty=1000))
        first = compute_trade(build(None), 20_500, settings=self._SETTINGS, cash_cents=20_500)
        assert (first.x, first.total_cost_with_fees) == (28, pytest.approx(20.50))
        # The two markets' fees as the positions listing reports them
        fees = fee_leg_exact(28, _TS_PA) + fee_leg_exact(28, _TS_NB)
        assert fees == pytest.approx(0.90)
        assert fees == pytest.approx(first.total_cost_with_fees - first.total_cost)
        held = HeldPair(sides=(("A1", "yes"), ("B1", "no")), count=28.0,
                        cost_dollars=20.50, value_dollars=28 * _TS_PA + 28 * _TS_NB,
                        fees_dollars=fees)
        assert held.value_dollars == pytest.approx(19.60)
        pair = build(held)
        with caplog.at_level(logging.INFO):
            assert compute_trade(pair, 20_410, settings=self._SETTINGS,
                                 cash_cents=18_450) is None
        assert [r.getMessage() for r in caplog.records
                if r.getMessage().startswith("Not adding to held pair")] == [
            f"Not adding to held pair {scanner.pair_full_name(pair)}: it already holds its "
            "Kelly share (28 contracts each, worth $19.60 at today's prices, fees paid "
            "$0.90, portfolio value $204.10)"]
        # Non-vacuous: with the fees left out of the stake ($19.60 against
        # $20.41) the same pair would buy one more contract pair, $0.74 with
        # its own fees
        fee_free = compute_trade(build(dataclasses.replace(held, fees_dollars=0.0)), 20_410,
                                 settings=self._SETTINGS, cash_cents=18_450)
        assert (fee_free.x, fee_free.total_cost_with_fees) == (1, pytest.approx(0.74))

    def test_at_unchanged_prices_no_new_pair_is_topped_up_next_run(self):
        # Across 777 portfolio values from $50 to about $2,000, all cash: a
        # new pair sized one run, then its add-on the next run at unchanged
        # prices, the portfolio value being the cash left plus the pair at its
        # worth. With the fees in the stake the add-on never buys anything;
        # with them left out it would buy a contract or so on most of these
        # values, every run
        def real_bookless(held):
            """The fixture's prices on real markets with no book, adding to
            `held` (a mock market would log a tick warning on every call)."""
            pair = make_booked_pair([(_TS_PA, _TS_NB, 1)], pair_type="time_series",
                                    pB=_TS_PB)
            return dataclasses.replace(pair, depth_levels=(), max_contracts=0, held=held)

        tried = fee_free_adds = 0
        for start in range(5_000, 200_001, 251):
            first = compute_trade(real_bookless(None), start, settings=self._SETTINGS,
                                  cash_cents=start)
            n = first.x
            held = HeldPair(sides=(("A1", "yes"), ("B1", "no")), count=float(n),
                            cost_dollars=first.total_cost_with_fees,
                            value_dollars=n * _TS_PA + n * _TS_NB,
                            fees_dollars=fee_leg_exact(n, _TS_PA) + fee_leg_exact(n, _TS_NB))
            cash = round(start - first.total_cost_with_fees * 100)
            value = round(cash + held.value_dollars * 100)
            add = compute_trade(real_bookless(held), value, settings=self._SETTINGS,
                                cash_cents=cash)
            assert add is None, (start, n, add.x)
            fee_free = compute_trade(real_bookless(dataclasses.replace(held, fees_dollars=0.0)),
                                     value, settings=self._SETTINGS, cash_cents=cash)
            tried += 1
            fee_free_adds += fee_free is not None
        assert tried == 777
        assert fee_free_adds > tried // 2

    @pytest.mark.parametrize("case", ["untradeable", "unreachable-book"])
    def test_any_other_refusal_says_no_size_fits(self, case, caplog):
        # The held pair stakes $1.90 (worth $1, $0.90 of fees) of a 10% share
        # of $10,000, so Kelly would add; what refuses it is something else,
        # and the line must not blame Kelly
        held = _held_pair(value=1.0)
        if case == "untradeable":
            pair = dataclasses.replace(self._booked(held), tradeable=False)
        else:
            # No fill-or-kill order can buy one contract pair from half a contract
            pair = dataclasses.replace(
                make_booked_pair([(_TS_PA, _TS_NB, 0.5)], pair_type="time_series",
                                 pB=_TS_PB, max_contracts=1), held=held)
        with caplog.at_level(logging.INFO):
            assert compute_trade(pair, 1_000_000, settings=self._SETTINGS) is None
        lines = [r.getMessage() for r in caplog.records
                 if r.getMessage().startswith("Not adding to held pair")]
        assert lines == [f"Not adding to held pair {scanner.pair_full_name(pair)}: "
                         "no size fits this run"]

    @pytest.mark.parametrize("path", ["bookless", "booked"])
    def test_no_cash_is_no_size_not_a_kelly_share(self, path, caplog):
        # With no cash the add-on's share ($12.20 of the value) is still
        # missing, but nothing can pay for it: the line says no size fits,
        # never that the pair holds its share
        build = self._bookless if path == "bookless" else self._booked
        pair = build(_held_pair(value=8.0))
        with caplog.at_level(logging.INFO):
            assert self._size(pair, cash_cents=0) is None
        assert [r.getMessage() for r in caplog.records
                if r.getMessage().startswith("Not adding to held pair")] == [
            f"Not adding to held pair {scanner.pair_full_name(pair)}: no size fits this run"]
        # Non-vacuous: with cash the same pair adds to the held one
        assert self._size(pair) is not None

    def test_a_held_pair_worth_more_adds_less(self):
        # The same held pair (it cost $18.90, $0.90 of it fees), valued at
        # today's prices: worth $4 it has lost value, worth $12 it has
        # gained. The add-on buys what the $21.10 share is missing of the
        # stake (worth plus fees), so it shrinks as the pair's worth grows,
        # and is never more than a new pair (28 pairs) nor more than the cash
        sizes = {}
        for worth in (4.0, 8.0, 12.0):
            held = _held_pair(value=worth)
            spec = self._size(self._bookless(held))
            fraction = config.held_pair_fraction(0.10, worth + 0.90, 211.0)
            assert spec.kelly_fraction == fraction
            assert spec.total_cost_with_fees <= config.kelly_budget(211.0, fraction, 150.0)
            assert held.stake_dollars + spec.total_cost_with_fees <= 0.10 * 211.0 + 1e-9
            sizes[worth] = spec.x
        plain = self._size(self._bookless(None))
        assert sizes == {4.0: 22, 8.0: 16, 12.0: 11}
        assert plain.x == 28 and plain.total_cost_with_fees <= 150.0

    @pytest.mark.parametrize("pair_type", _OTHER_PAIR_TYPES, ids=_OTHER_PAIR_TYPE_IDS)
    @pytest.mark.parametrize("path", ["bookless", "booked"])
    def test_an_add_on_of_another_type_gets_one_warning_and_no_add_on_line(
            self, caplog, path, pair_type):
        # Worth $30 at today's prices, plus $0.90 of fees, against 10% of a
        # $211 portfolio: as a time-series pair it already holds its Kelly
        # share, and says so (the control)
        held = _held_pair(value=30.0)
        ts = self._bookless(held) if path == "bookless" else self._booked(held, qty=1000)
        with caplog.at_level(logging.INFO):
            assert self._size(ts) is None
        assert "it already holds its Kelly share" in caplog.text
        # As any other type it is refused first: one WARNING, and no add-on
        # line giving it that reason (or any other)
        if path == "bookless":
            odd = self._bookless(held)
            odd.pair_type = pair_type
        else:
            odd = dataclasses.replace(ts, pair_type=pair_type)
        caplog.clear()
        with caplog.at_level(logging.DEBUG):
            assert self._size(odd) is None
        assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
            (logging.WARNING,
             f"Pair '{odd.canonical_title}' not sized: its type is {pair_type!r}, not a "
             "time-series pair, and the bot trades time-series pairs only")]

    def test_an_ordinary_pair_it_refuses_logs_nothing_new(self, caplog):
        with caplog.at_level(logging.INFO):
            assert self._size(make_pair(tradeable=False)) is None
        assert "Not adding to held pair" not in caplog.text

    def test_the_trade_line_names_the_held_count(self, caplog):
        with caplog.at_level(logging.INFO):
            self._size(self._bookless(_held_pair(value=8.0)))
            [added] = [r.getMessage() for r in caplog.records
                       if r.getMessage().startswith("Trade computed")]
            caplog.clear()
            self._size(self._bookless(None))
            [plain] = [r.getMessage() for r in caplog.records
                       if r.getMessage().startswith("Trade computed")]
        assert added.endswith(" | adds to 30 held")
        # An ordinary line ends where it always did
        assert plain.endswith("%") and "adds to" not in plain

    def test_a_mock_pairs_truthy_held_attribute_is_not_an_add_on(self, caplog):
        mock_pair = make_pair(pA=_TS_PA, pB=_TS_PB, nA=_TS_NA, nB=_TS_NB,
                              pair_type="time_series")
        # MagicMock answers pair.held with a truthy auto-attribute
        assert mock_pair.held
        with caplog.at_level(logging.INFO):
            spec = self._size(mock_pair)
        plain = self._size(self._bookless(None))
        assert spec is not None and spec.x == plain.x
        assert "adds to" not in caplog.text


class TestComputeTradeQuiet:
    """compute_trade(quiet=True) logs its "Trade computed" and add-on lines at
    DEBUG instead of INFO, and changes nothing else: the same spec, the same
    text, and the non-convergence WARNING still a WARNING."""

    _SETTINGS = TestComputeTradeAddsToHeldPair._SETTINGS

    @staticmethod
    def _records(caplog):
        """(level, message) of every record caplog took."""
        return [(r.levelno, r.getMessage()) for r in caplog.records]

    def _run(self, caplog, pair, quiet, cash_cents=TestComputeTradeAddsToHeldPair._CASH_CENTS):
        """compute_trade at the add-on class's value and settings, with its records."""
        caplog.clear()
        with caplog.at_level(logging.DEBUG):
            spec = compute_trade(pair, TestComputeTradeAddsToHeldPair._VALUE_CENTS,
                                 settings=self._SETTINGS, cash_cents=cash_cents, quiet=quiet)
        return spec, self._records(caplog)

    @pytest.mark.parametrize("held", [None, _held_pair(value=8.0)], ids=["new", "add-on"])
    def test_the_trade_line_moves_to_debug(self, caplog, held):
        pair = dataclasses.replace(
            make_booked_pair([(_TS_PA, _TS_NB, 100)], pair_type="time_series", pB=_TS_PB),
            held=held)
        loud, loud_records = self._run(caplog, pair, quiet=False)
        quiet, quiet_records = self._run(caplog, pair, quiet=True)
        assert loud == quiet and loud is not None
        [loud_line] = [r for r in loud_records if r[1].startswith("Trade computed")]
        [quiet_line] = [r for r in quiet_records if r[1].startswith("Trade computed")]
        assert loud_line[0] == logging.INFO and quiet_line[0] == logging.DEBUG
        assert loud_line[1] == quiet_line[1]
        # Nothing else moves level
        assert [r for r in loud_records if r != loud_line] == [
            r for r in quiet_records if r != quiet_line]

    @pytest.mark.parametrize(("value", "cash_cents"), [(30.0, 15_000), (8.0, 0)],
                             ids=["kelly-share", "no-size"])
    def test_the_add_on_line_moves_to_debug(self, caplog, value, cash_cents):
        # Worth $30 holds its share; worth $8 with no cash fits no size
        pair = dataclasses.replace(
            make_booked_pair([(_TS_PA, _TS_NB, 1000)], pair_type="time_series", pB=_TS_PB),
            held=_held_pair(value=value))
        loud_spec, loud = self._run(caplog, pair, quiet=False, cash_cents=cash_cents)
        quiet_spec, quiet = self._run(caplog, pair, quiet=True, cash_cents=cash_cents)
        assert loud_spec is None and quiet_spec is None
        [loud_line] = [r for r in loud if r[1].startswith("Not adding to held pair")]
        assert loud_line[0] == logging.INFO
        assert quiet == [(logging.DEBUG, m) if (lvl, m) == loud_line else (lvl, m)
                         for lvl, m in loud]

    def test_the_non_convergence_warning_stays_a_warning(self, caplog, monkeypatch):
        # One bisection pass cannot close a 100-contract search
        monkeypatch.setattr(strategy, "SIZE_SOLVE_MAX_ITERATIONS", 1)
        pair = make_booked_pair([(_TS_PA, _TS_NB, 100)], pair_type="time_series", pB=_TS_PB)
        _spec, records = self._run(caplog, pair, quiet=True)
        [line] = [r for r in records if "did not converge" in r[1]]
        assert line[0] == logging.WARNING
        assert not [r for r in records if r[0] == logging.INFO]

    def test_quiet_is_off_by_default(self):
        default = inspect.signature(compute_trade).parameters["quiet"]
        assert default.kind is inspect.Parameter.KEYWORD_ONLY and default.default is False

    def test_a_pair_that_is_not_tradeable_logs_its_add_on_line_at_debug(self, caplog):
        # The first refusal compute_trade can make, before any sizing
        pair = dataclasses.replace(
            make_booked_pair([(_TS_PA, _TS_NB, 100)], pair_type="time_series", pB=_TS_PB),
            held=_held_pair(value=8.0), tradeable=False)
        spec, loud = self._run(caplog, pair, quiet=False)
        assert spec is None
        assert loud == [(logging.INFO, "Not adding to held pair 'booked pair' (A1 / B1): no "
                                       "size fits this run")]
        _spec, quiet = self._run(caplog, pair, quiet=True)
        assert quiet == [(logging.DEBUG, loud[0][1])]

    def test_ast_every_quiet_line_reads_the_quiet_level(self):
        # Every refusal line and the Trade computed line are logged at `info`,
        # which quiet sets to DEBUG
        assert _quiet_level_problems(inspect.getsource(strategy)) == []

    def test_ast_the_quiet_check_catches_its_mutants(self):
        source = inspect.getsource(strategy)
        not_tradeable = ("    if not pair.tradeable:\n"
                         "        _log_no_add_on(pair, settings, holds_kelly_share=False,\n"
                         "                       portfolio_value_cents=portfolio_value_cents, "
                         "level=info)\n")
        assert source.count(not_tradeable) == 1
        trade_line = "    logging.log(\n        info,\n        \"Trade computed:"
        assert source.count(trade_line) == 1
        info = "info = logging.DEBUG if quiet else logging.INFO"
        assert source.count(info) == 1
        no_size_call = ("    if min_payoff <= PRICE_EPSILON:\n"
                        "        _log_no_size(pair, settings, level=info)\n")
        assert source.count(no_size_call) == 1
        no_size_line = ('        logging.log(level, "No size fits %s this run at %s", '
                        "pair_full_name(pair), text)\n")
        assert source.count(no_size_line) == 1
        mutants = {
            "a refusal line at INFO": source.replace(
                not_tradeable, not_tradeable.replace(", level=info", "")),
            "a no-size line at a fixed level": source.replace(
                no_size_call, no_size_call.replace("level=info", "level=logging.INFO")),
            "the no-size line at INFO whatever it is handed": source.replace(
                no_size_line, no_size_line.replace("logging.log(level, ", "logging.info(")),
            "the trade line at INFO": source.replace(
                trade_line, "    logging.info(\n        \"Trade computed:"),
            "the trade line at a fixed level": source.replace(
                trade_line, trade_line.replace("info,", "logging.INFO,")),
            "quiet ignored": source.replace(info, "info = logging.INFO"),
        }
        for name, mutant in mutants.items():
            assert mutant != source, name
            assert _quiet_level_problems(mutant), name


def _bookless_pair(pA: float = 0.30, nB: float = 0.30, pB: float | None = None) -> CandidatePair:
    """A real time-series CandidatePair with no book, on plain markets.

    It buys YES on the earlier market at pA and NO on the later one at nB. The
    earlier market's book has no width (its NO ask is 1 - pA) and the later
    market's YES ask pB defaults to its YES bid, 1 - nB, so that book has none
    either. The mid spread is read off those four quotes, as enrichment writes
    it, which makes it (pB + 1 - nB) / 2 - pA: 0.40 for the defaults.
    """
    pB = 1.0 - nB if pB is None else pB
    now = datetime.now(UTC)
    mA = SimpleNamespace(ticker="SA1", title="S", subtitle="", event_ticker="KXSA-1",
                         close_time=now + timedelta(days=15), exchange_index=0)
    mB = SimpleNamespace(ticker="SB1", title="S later", subtitle="", event_ticker="KXSB-1",
                         close_time=now + timedelta(days=30), exchange_index=0)
    return CandidatePair(market_a=mA, market_b=mB, pA=pA, pB=pB, nA=1.0 - pA, tradeable=True,
                         canonical_title="bookless pair", pair_type="time_series", nB=nB,
                         mid_spread=config.time_series_mid_spread(pA, 1.0 - pA, pB, nB))


def _shrunk_count(budget: float, price_a: float, price_b: float) -> int:
    """The count compute_trade settles on for a bookless pair: the most the
    budget buys at the pair's price, less one at a time until the contracts and
    both exact fees fit the budget."""
    n = int(budget / (price_a + price_b))
    while n > 0 and n * (price_a + price_b) + fee_leg_exact(n, price_a) + fee_leg_exact(
            n, price_b) > budget:
        n -= 1
    return n


class TestKellyOnPortfolioValue:
    """compute_trade takes its Kelly fraction of the portfolio value and never
    budgets more than the cash on hand: budget = min(value x capped fraction,
    cash), config.kelly_budget. With no cash it sizes exactly as before."""

    def test_the_budget_is_the_smaller_of_the_share_and_the_cash(self):
        # A 20%-capped time-series pair, YES at 0.30 and NO at 0.30, at k 0.5:
        # the later market's YES midpoint is 0.70 and the earlier's 0.30, a mid
        # spread of 0.40, so p = 1 - 0.5 * 0.40 = 0.80; the fee approximation
        # is 0.07 * 2 * 0.21 = 0.0294, b = (0.40 - 0.0294) / (0.60 + 0.0294)
        # = 0.589 and f* = 0.80 - 0.20 / 0.589 = 0.46, over the cap.
        # $1,000 of value x 20% = $200, but only $50 of cash
        pair = _bookless_pair()
        settings = _live(k=0.5, cap=0.20)
        capped = compute_trade(pair, 100_000, settings=settings, cash_cents=5_000)
        assert capped.kelly_fraction == pytest.approx(0.20)
        # (80 pairs cost $48.00 + 2 x $1.18 of fees = $50.36; 79 cost $49.74)
        assert capped.x == _shrunk_count(50.0, 0.30, 0.30) == 79
        assert capped.total_cost_with_fees <= 50.0
        # Cash above the $200 share changes nothing
        roomy = compute_trade(pair, 100_000, settings=settings, cash_cents=50_000)
        # (318 pairs cost $190.80 + 2 x $4.68 of fees = $200.16; 317 cost $199.52)
        assert roomy.x == _shrunk_count(200.0, 0.30, 0.30) == 317
        # ... and the $50 of cash sizes like a $250 value at 20% would
        assert capped.x == compute_trade(pair, 25_000, settings=settings).x

    def test_no_cash_is_the_value_alone(self):
        # With no cash the budget is the value x the capped fraction, as it
        # was before the cash existed; cash equal to the value never binds
        # (no fraction exceeds 1)
        rng = random.Random(29)
        sized = 0
        for _ in range(200):
            pA, nB = round(rng.uniform(0.05, 0.45), 2), round(rng.uniform(0.05, 0.45), 2)
            pair = _bookless_pair(pA=pA, nB=nB)
            value = rng.choice([2_000, 50_000, 1_000_000])
            settings = _live(cap=rng.choice([0.05, 0.20, 1.0]))
            plain = compute_trade(pair, value, settings=settings)
            if plain is None:
                continue
            sized += 1
            assert plain.x == _shrunk_count((value / 100.0) * plain.kelly_fraction, pA, nB)
            assert compute_trade(pair, value, settings=settings, cash_cents=value) == plain
        assert sized > 100, sized

    def test_a_booked_pair_never_sizes_past_what_the_cash_buys(self):
        # The solver's every candidate is budgeted by the cash too: the
        # solved count is one max_affordable_pairs allows at that price
        # (YES price on the earlier market, NO price on the later, contracts);
        # the later YES ask 0.85 sits above its YES bid 1 - 0.20 = 0.80
        levels = [(0.30, 0.20, 50), (0.32, 0.22, 400), (0.35, 0.25, 2_000)]
        for cash in (500, 2_000, 10_000, 40_000):
            pair = make_booked_pair(levels, pB=0.85)
            spec = compute_trade(pair, 1_000_000, settings=_live(cap=1.0),
                                 cash_cents=cash)
            assert spec is not None
            assert spec.x <= max_affordable_pairs(1_000_000, sum(leg_prices(spec.pair)),
                                                  spec.kelly_fraction, cash_cents=cash)

    def test_every_spec_carries_what_its_orders_can_draw(self):
        pair = _bookless_pair()
        spec = compute_trade(pair, 100_000, settings=_live(cap=0.20), cash_cents=5_000)
        # 79 pairs (the YES on market A and the NO on market B), each leg capped
        # one cent over its 0.30 fill: per leg
        # 79 x 0.31 = $24.49 plus the fee at 0.31 (0.07 x 79 x 0.31 x 0.69 =
        # $1.1829, up to $1.19) = $25.68, or 2,568 cents; two legs 5,136
        assert spec.cash_need_cents == 5_136
        # ... above what the shard funder asks for at the fills
        assert spec.cash_need_cents >= sum(trader._required_cents_by_shard([spec]).values())

    def test_each_leg_reserves_the_higher_of_its_limit_and_its_fill(self):
        # A NO leg's limit goes on the wire as a YES ask, and on a book whose
        # bands change step at 0.10 that round trip can land UNDER the fill:
        # 0.095 plus one 0.001 tick is 0.096, whose complement 0.904 is raised
        # onto the cent band as an ask of 0.91, so the NO leg's limit is 0.09.
        # The reserve must still cover the leg's cost at its 0.095 fill, the
        # figure the shard funder asks that leg's shard for.
        grid = [PriceRange(start=0.0, end=0.1, step=0.001),
                PriceRange(start=0.1, end=1.0, step=0.01)]
        pair = make_booked_pair([(0.30, 0.095, 100)], pB=0.95)
        pair.market_b.price_level_structure = "tapered_deci_cent"
        pair.market_b.price_ranges = grid
        assert float(scanner.v2_effective_cap("buy_no", 0.095, pair.market_b)) == (
            pytest.approx(0.09))
        # YES: 100 x its 0.31 limit + the fee at 0.31 (0.07 x 100 x 0.31 x 0.69
        # = $1.4973, up to $1.50) = 3,250 cents. NO: 100 x its 0.095 fill (the
        # higher of fill and limit) + the fee at 0.095 (0.07 x 100 x 0.095 x
        # 0.905 = $0.6018, up to $0.61) = 1,011 cents
        assert strategy._order_cash_cents(pair, 100, 0.30, 0.095) == 3_250 + 1_011
        # 1,011 is exactly the NO leg's cost at its fill, rounded up
        assert config.leg_cash_cents(100 * 0.095 + fee_leg_exact(100, 0.095)) == 1_011


def _function_calls(module, func_name: str, callee: str) -> bool:
    """True when the named function in `module` contains a call to `callee`
    (as a bare name or an attribute), found by AST walk of the module source."""
    tree = ast.parse(inspect.getsource(module))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name:
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call):
                    fn = sub.func
                    name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", None)
                    if name == callee:
                        return True
            return False
    raise AssertionError(f"{module.__name__}.{func_name} not found")


def _keyword_values(module, func_name: str, callee: str, keyword: str, *,
                    source: str | None = None) -> list:
    """
    The value passed as `keyword` in every call to `callee` inside a function.

    Args:
        module: The module to read.
        func_name (str): The function whose calls are read.
        callee (str): The called name, bare or as an attribute.
        keyword (str): The keyword argument to read.
        source (str | None): Source to read instead of the module's own.

    Returns:
        list: One AST node per call, in the order ast.walk visits them; None
            for a call without the keyword.
    """
    tree = ast.parse(source if source is not None else inspect.getsource(module))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name:
            values = []
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call):
                    fn = sub.func
                    name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", None)
                    if name == callee:
                        values.append(next((k.value for k in sub.keywords if k.arg == keyword),
                                           None))
            return values
    raise AssertionError(f"{module.__name__}.{func_name} not found")


def _add_on_unblocking_problems(source: str) -> list[str]:
    """
    Check how main._run_prod decides which held markets the finder may see.

    A held market is kept out of the time-series finder by blocked_tickers,
    beside the finder's own refusal of any pair on a held ladder. The
    markets the run lets back in must be exactly those of the add_on_pairs
    it hands the finder, as that dict stands after its last change (the
    drops of pairs already at their size cap and of pairs sold this run). A
    set built from held_pairs' own result, or before the drops, lets a full
    pair's markets back in with only the ladder refusal left to keep an
    ordinary pair from buying more of a held market. Every market sold this
    run (sold_tickers) stays blocked too, since a live run may no longer
    hold it.

    Args:
        source (str): Source text holding a def _run_prod (main.py's own, or
            a changed copy).

    Returns:
        list[str]: One short sentence per rule the function breaks; empty
            when it keeps them all.
    """
    tree = ast.parse(source)
    [func] = [n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "_run_prod"]
    assigned: dict[str, list[tuple[int, ast.AST]]] = {}
    for node in ast.walk(func):
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    assigned.setdefault(target.id, []).append((node.lineno, node.value))
    problems = []
    tickers = assigned.get("add_on_tickers", [])
    if len(tickers) != 1:
        return ["add_on_tickers is not assigned exactly once"]
    [(tickers_line, tickers_value)] = tickers
    # The names the value reads, bar the ones its own comprehension binds
    bound = {n.id for n in ast.walk(tickers_value)
             if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    read = {n.id for n in ast.walk(tickers_value)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)} - bound
    if read != {"add_on_pairs"}:
        problems.append(f"add_on_tickers is built from {sorted(read)}, not add_on_pairs")
    if any(line > tickers_line for line, _ in assigned.get("add_on_pairs", [])):
        problems.append("add_on_pairs changes after add_on_tickers is built")
    blocked = assigned.get("blocked_tickers", [])
    if [ast.unparse(value) for _, value in blocked] != [
            "held_tickers - add_on_tickers | sold_tickers"]:
        problems.append("blocked_tickers is not (held_tickers - add_on_tickers) | sold_tickers")
    # The finder takes the blocked set as its held-markets argument, and the
    # market list it reads is filtered by it
    calls = [n for n in ast.walk(func) if isinstance(n, ast.Call)
             and getattr(n.func, "id", getattr(n.func, "attr", None)) == "find_time_series_pairs"]
    if not calls or any(len(c.args) < 2 or not isinstance(c.args[1], ast.Name)
                        or c.args[1].id != "blocked_tickers" for c in calls):
        problems.append("find_time_series_pairs is not handed blocked_tickers")
    if not any("blocked_tickers" in ast.unparse(value)
               for _, value in assigned.get("markets", [])):
        problems.append("the market list is not filtered by blocked_tickers")
    return problems


def _call_nodes(module, func_name: str, callee: str) -> list:
    """
    Every call to `callee` inside a function, as AST nodes.

    Args:
        module: The module to read.
        func_name (str): The function whose calls are read.
        callee (str): The called name, bare or as an attribute.

    Returns:
        list[ast.Call]: One node per call, in the order ast.walk visits them.
    """
    tree = ast.parse(inspect.getsource(module))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name:
            return [sub for sub in ast.walk(node) if isinstance(sub, ast.Call)
                    and (sub.func.id if isinstance(sub.func, ast.Name)
                         else getattr(sub.func, "attr", None)) == callee]
    raise AssertionError(f"{module.__name__}.{func_name} not found")


def _def_named(source: str, name: str) -> ast.FunctionDef:
    """
    The one def called `name` in a source text.

    Args:
        source (str): A module's source, or a changed copy of it.
        name (str): The function's name.

    Returns:
        ast.FunctionDef: Its node; fails the test unless there is exactly one.
    """
    defs = [n for n in ast.walk(ast.parse(source))
            if isinstance(n, ast.FunctionDef) and n.name == name]
    assert len(defs) == 1, f"{name}: {len(defs)} definitions"
    return defs[0]


def _calls_to(func: ast.AST, callee: str) -> list:
    """
    Every call to `callee` (a bare name or an attribute) inside func, in source order.

    Args:
        func (ast.AST): A function's node.
        callee (str): The called name.

    Returns:
        list[ast.Call]: The calls, by line then column.
    """
    calls = [n for n in ast.walk(func) if isinstance(n, ast.Call)
             and (n.func.id if isinstance(n.func, ast.Name)
                  else getattr(n.func, "attr", None)) == callee]
    return sorted(calls, key=lambda c: (c.lineno, c.col_offset))


def _own_nodes(func: ast.AST):
    """
    Every node of a function's own body, not those of a def, class or lambda inside it.

    Args:
        func (ast.AST): A function's node.

    Yields:
        ast.AST: Each node the function itself runs, in no set order.
    """
    stack = list(ast.iter_child_nodes(func))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def _bound_from(func: ast.AST, call: ast.Call) -> list[str]:
    """
    The names an assignment inside func binds directly from this call.

    Args:
        func (ast.AST): A function's node.
        call (ast.Call): One call inside it.

    Returns:
        list[str]: The assigned names (empty when the call's result is not assigned as is).
    """
    return [t.id for n in ast.walk(func) if isinstance(n, ast.Assign) and n.value is call
            for t in n.targets if isinstance(t, ast.Name)]


def _add_on_sizing_problems(source: str) -> list[str]:
    """
    Check how strategy._evaluate_size sizes an add-on to a held pair.

    The capped Kelly fraction becomes held_pair_fraction's, fed the held
    pair's stake (HeldPair.stake_dollars: its worth at today's prices plus the
    fees paid for it; never its cost, never the worth alone) and the
    portfolio value (never the cash), and only then does the budget read it:
    kelly_budget and max_affordable_pairs both take that fraction, so an
    add-on spends at most what the whole position is missing and at most the
    cash. An add-on step after the budget, or fed the wrong base, sizes a
    real add-on wrongly.

    Args:
        source (str): Source text holding def _evaluate_size (strategy.py's own,
            or a changed copy).

    Returns:
        list[str]: One short sentence per rule it breaks; empty when it keeps them all.
    """
    func = _def_named(source, "_evaluate_size")
    fractions = _calls_to(func, "held_pair_fraction")
    if len(fractions) != 1:
        return [f"held_pair_fraction is called {len(fractions)} times, not once"]
    [share] = fractions
    problems = []
    if share.keywords or [ast.unparse(a) for a in share.args] != [
            "kelly_fraction_capped", "held.stake_dollars", "portfolio_value_cents / 100.0"]:
        problems.append(f"held_pair_fraction is called as {ast.unparse(share)}")
    if _bound_from(func, share) != ["kelly_fraction_capped"]:
        problems.append("held_pair_fraction's result is not the capped fraction")
    for callee, index in (("kelly_budget", 1), ("max_affordable_pairs", 2)):
        calls = _calls_to(func, callee)
        if len(calls) != 1:
            problems.append(f"{callee} is called {len(calls)} times, not once")
            continue
        [call] = calls
        if len(call.args) <= index or ast.unparse(call.args[index]) != "kelly_fraction_capped":
            problems.append(f"{callee} does not read the capped fraction")
        if call.lineno <= share.lineno:
            problems.append(f"{callee} comes before held_pair_fraction")
    return problems


def _returns_none(stmt: ast.AST) -> bool:
    """
    Say whether a statement is `return` or `return None`.

    Args:
        stmt (ast.AST): One statement.

    Returns:
        bool: True for a bare return or a return of the constant None.
    """
    return isinstance(stmt, ast.Return) and (
        stmt.value is None or (isinstance(stmt.value, ast.Constant)
                               and stmt.value.value is None))


def _type_refusal(func: ast.FunctionDef) -> ast.Return | None:
    """
    Find compute_trade's refusal of a pair that is not time-series, as its first statement.

    The first statement after the docstring must be
    `if pair.pair_type != "time_series":` with no else, holding exactly one
    logging.warning call and then a return of None.

    Args:
        func (ast.FunctionDef): compute_trade's node (or a changed copy's).

    Returns:
        ast.Return | None: That refusal's return; None when the first
            statement is not that refusal.
    """
    body = func.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    first = body[0] if body else None
    if not (isinstance(first, ast.If) and not first.orelse and len(first.body) == 2
            and ast.unparse(first.test) == "pair.pair_type != 'time_series'"):
        return None
    warning, ret = first.body
    if not (isinstance(warning, ast.Expr) and isinstance(warning.value, ast.Call)
            and ast.unparse(warning.value.func) == "logging.warning" and _returns_none(ret)):
        return None
    return ret


def _refusal_line_problems(source: str) -> list[str]:
    """
    Check that compute_trade refuses another pair type first, then names every refusal of an add-on, once.

    Its first statement must be the refusal of a pair that is not
    time-series (_type_refusal): one WARNING and a return of None, before the
    settings are resolved, anything is priced or an add-on line is logged,
    so an add-on of another type is never logged as holding its Kelly share.
    Every other `return None` in compute_trade must come right after a
    _log_no_add_on call in the same block, and there must be as many such
    calls as those returns, so an add-on refused on any other path says why
    in exactly one line. The calls that ask _holds_kelly_share hand it the
    cash compute_trade got. Every `return None` after the pair's k is read
    and checked (`if k is None:`), each a size the sizer turns down, must
    also have a _log_no_size call, handed the pair and the run's settings,
    right before that add-on line, as many as those returns and none before
    the k is checked, so with per-category k on a new pair no size fits is
    named with its k on every such path.

    Args:
        source (str): Source text holding def compute_trade (strategy.py's own,
            or a changed copy).

    Returns:
        list[str]: One short sentence per rule it breaks; empty when it keeps them all.
    """
    func = _def_named(source, "compute_trade")
    problems = []
    type_refusal = _type_refusal(func)
    if type_refusal is None:
        problems.append("the first statement is not the one-WARNING refusal of a pair "
                        "that is not time-series")
    returns = 0
    for node in ast.walk(func):
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if not isinstance(block, list):
                continue
            for i, stmt in enumerate(block):
                if not _returns_none(stmt) or stmt is type_refusal:
                    continue
                returns += 1
                before = block[i - 1] if i else None
                if not (isinstance(before, ast.Expr) and isinstance(before.value, ast.Call)
                        and getattr(before.value.func, "id", None) == "_log_no_add_on"):
                    problems.append(f"the return of None at line {stmt.lineno} logs no refusal")
    lines = len(_calls_to(func, "_log_no_add_on"))
    if returns == 0 or returns != lines:
        problems.append(f"{returns} returns of None but {lines} refusal lines")
    # The sizes turned down once the pair's k is read and checked: each names
    # the k (a new pair's line with per-category k on) before the add-on line
    k_checks = [n for n in ast.walk(func) if isinstance(n, ast.If)
                and ast.unparse(n.test) == "k is None"]
    if len(k_checks) != 1:
        problems.append("compute_trade does not check its k exactly once")
    else:
        checked = k_checks[0].end_lineno
        sized = 0
        for node in ast.walk(func):
            for field in ("body", "orelse", "finalbody"):
                block = getattr(node, field, None)
                if not isinstance(block, list):
                    continue
                for i, stmt in enumerate(block):
                    if not _returns_none(stmt) or stmt.lineno <= checked:
                        continue
                    sized += 1
                    named = block[i - 2] if i >= 2 else None
                    if not (isinstance(named, ast.Expr) and isinstance(named.value, ast.Call)
                            and getattr(named.value.func, "id", None) == "_log_no_size"):
                        problems.append(f"the size turned down at line {stmt.lineno} names "
                                        "no k")
        no_size = _calls_to(func, "_log_no_size")
        if sized == 0 or len(no_size) != sized:
            problems.append(f"{sized} sizes turned down but {len(no_size)} no-size lines")
        for call in no_size:
            if call.lineno <= checked:
                problems.append(f"the no-size line at line {call.lineno} comes before the k "
                                "is checked")
            if [ast.unparse(a) for a in call.args] != ["pair", "settings"]:
                problems.append(f"the no-size line at line {call.lineno} is not handed the "
                                "pair and the run's settings")
    for call in _calls_to(func, "_holds_kelly_share"):
        if [ast.unparse(k.value) for k in call.keywords if k.arg == "cash_cents"] != [
                "cash_cents"]:
            problems.append("_holds_kelly_share is not handed the cash")
    return problems


def _quiet_level_problems(source: str) -> list[str]:
    """
    Check that compute_trade's quiet setting reaches every line it covers.

    compute_trade sets `info` once, to DEBUG when quiet and INFO otherwise;
    every refusal line (_log_no_add_on), every no-size line (_log_no_size)
    and the "Trade computed" line must be logged at that level, and
    _log_no_size must log only at the level it is handed, so a quiet caller
    gets no INFO line from any path.

    Args:
        source (str): Source text holding def compute_trade (strategy.py's own,
            or a changed copy).

    Returns:
        list[str]: One short sentence per rule it breaks; empty when it keeps them all.
    """
    func = _def_named(source, "compute_trade")
    problems = []
    infos = [n.value for n in ast.walk(func) if isinstance(n, ast.Assign)
             and any(isinstance(t, ast.Name) and t.id == "info" for t in n.targets)]
    if [ast.unparse(v) for v in infos] != ["logging.DEBUG if quiet else logging.INFO"]:
        problems.append("info is not set once from quiet")
    refusals = _calls_to(func, "_log_no_add_on")
    if not refusals:
        problems.append("compute_trade has no refusal line")
    for call in refusals:
        if [ast.unparse(k.value) for k in call.keywords if k.arg == "level"] != ["info"]:
            problems.append(f"the refusal line at line {call.lineno} is not logged at info")
    for call in _calls_to(func, "_log_no_size"):
        if [ast.unparse(k.value) for k in call.keywords if k.arg == "level"] != ["info"]:
            problems.append(f"the no-size line at line {call.lineno} is not logged at info")
    # The no-size line's own logging reads the level it is handed, and nothing else
    no_size = _def_named(source, "_log_no_size")
    for call in [n for n in ast.walk(no_size) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute)
                 and isinstance(n.func.value, ast.Name) and n.func.value.id == "logging"]:
        if call.func.attr != "log" or not call.args or ast.unparse(call.args[0]) != "level":
            problems.append(f"_log_no_size's line at line {call.lineno} is not logged at the "
                            "level it is handed")
    for call in [n for n in ast.walk(func) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute)
                 and isinstance(n.func.value, ast.Name) and n.func.value.id == "logging"]:
        if call.func.attr == "log":
            if not call.args or ast.unparse(call.args[0]) != "info":
                problems.append(f"the line at line {call.lineno} is not logged at info")
        elif call.func.attr in ("info", "debug"):
            problems.append(f"logging.{call.func.attr} at line {call.lineno} ignores quiet")
    if not _calls_to(func, "log"):
        problems.append("compute_trade logs no Trade computed line")
    return problems


def _pair_k_problems(source: str) -> list[str]:
    """
    Check that strategy.py sizes each pair at the one k compute_trade reads for it.

    compute_trade reads the pair's k once, as k = pair_k(pair, settings), and
    hands that k by keyword (k=k) to every size it checks (_evaluate_size,
    _solve_marginal_size, _holds_kelly_share) and to the spec it returns
    (interval_discount=k). Those three, and _halving_search (the search
    _solve_marginal_size runs), take k keyword-only with no default, never
    bind it again, and hand it on as they got it: _solve_marginal_size to
    _evaluate_size and to every _halving_search it runs, _halving_search and
    _holds_kelly_share to _evaluate_size, and _evaluate_size to the
    forecast, _kelly_p_at(pair, k). pair_k reads the one rule for a pair's k,
    pair_interval_discount(settings, getattr(pair, "category", None),
    pair_mid_spread(pair), model_p=getattr(pair, "model_p", None),
    gap_days=known_gap_days(pair)), at the pair's own category, mid spread,
    model score and days between its deadlines, and _kelly_p prices at its k
    too. The module
    reads no run's k (settings.interval_discount): the one interval_discount
    it reads is the spec's, in _spec_at_count, the k the spec was sized at.

    Args:
        source (str): Source text of strategy.py (its own, or a changed copy).

    Returns:
        list[str]: One short sentence per rule it breaks; empty when it keeps them all.
    """
    helpers = ("_evaluate_size", "_solve_marginal_size", "_holds_kelly_share")

    def binds_k(func: ast.AST) -> int:
        """How many times func's own body binds the name k (an assignment, a loop...)."""
        return len([n for n in _own_nodes(func) if isinstance(n, ast.Name) and n.id == "k"
                    and isinstance(n.ctx, ast.Store)])

    def passes_k(call: ast.Call) -> bool:
        """Whether a call hands on the bare name k, by keyword."""
        return [ast.unparse(kw.value) for kw in call.keywords if kw.arg == "k"] == ["k"]

    def unparsed(func: ast.AST, callee: str) -> list[str]:
        """Every call of callee inside func, as source text."""
        return [ast.unparse(c) for c in _calls_to(func, callee)]

    problems = []
    trade = _def_named(source, "compute_trade")
    reads = _calls_to(trade, "pair_k")
    if [ast.unparse(c) for c in reads] != ["pair_k(pair, settings)"]:
        problems.append("compute_trade does not read the pair's k once, as "
                        "pair_k(pair, settings)")
    elif _bound_from(trade, reads[0]) != ["k"] or binds_k(trade) != 1:
        problems.append("compute_trade's k is not bound once, from pair_k")
    for callee in helpers:
        calls = _calls_to(trade, callee)
        if not calls:
            problems.append(f"compute_trade does not call {callee}")
        for call in calls:
            if not passes_k(call):
                problems.append(f"compute_trade calls {callee} without k=k (line {call.lineno})")
    spec_k = [[ast.unparse(kw.value) for kw in call.keywords if kw.arg == "interval_discount"]
              for call in _calls_to(trade, "TradeSpec")]
    if spec_k != [["k"]]:
        problems.append("the spec compute_trade returns does not carry the pair's k")
    for name in (*helpers, "_halving_search"):
        func = _def_named(source, name)
        kwonly = {arg.arg: default for arg, default in zip(
            func.args.kwonlyargs, func.args.kw_defaults, strict=True)}
        if "k" not in kwonly or kwonly["k"] is not None:
            problems.append(f"{name} does not take k keyword-only, with no default")
        if binds_k(func):
            problems.append(f"{name} binds k again")
    for name in ("_solve_marginal_size", "_halving_search", "_holds_kelly_share"):
        calls = _calls_to(_def_named(source, name), "_evaluate_size")
        if not calls or not all(passes_k(call) for call in calls):
            problems.append(f"{name} does not hand _evaluate_size its k")
    searches = _calls_to(_def_named(source, "_solve_marginal_size"), "_halving_search")
    if not searches or not all(passes_k(call) for call in searches):
        problems.append("_solve_marginal_size does not hand _halving_search its k")
    if unparsed(_def_named(source, "_evaluate_size"), "_kelly_p_at") != [
            "_kelly_p_at(pair, k)"]:
        problems.append("_evaluate_size does not forecast at its k")
    if unparsed(_def_named(source, "pair_k"), "pair_interval_discount") != [
            "pair_interval_discount(settings, getattr(pair, 'category', None), "
            "pair_mid_spread(pair), model_p=getattr(pair, 'model_p', None), "
            "gap_days=known_gap_days(pair))"]:
        problems.append("pair_k does not read the one rule at the pair's category, "
                        "mid spread, model score and days between its deadlines")
    kelly_p = _def_named(source, "_kelly_p")
    if (unparsed(kelly_p, "pair_k") != ["pair_k(pair, settings)"] or binds_k(kelly_p) != 1
            or unparsed(kelly_p, "_kelly_p_at") != ["_kelly_p_at(pair, k)"]):
        problems.append("_kelly_p does not price at the pair's own k")
    # The one interval_discount read: the spec's, in _spec_at_count; and no
    # attribute read by name, as getattr(settings, "interval_discount") would
    tree = ast.parse(source)
    shrink = [n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "_spec_at_count"]
    attributes = [n for n in ast.walk(tree)
                  if isinstance(n, ast.Attribute) and n.attr == "interval_discount"]
    if (len(attributes) != 1 or ast.unparse(attributes[0]) != "spec.interval_discount"
            or len(shrink) != 1 or not any(attributes[0] is n for n in ast.walk(shrink[0]))):
        problems.append("strategy.py reads an interval_discount other than the spec's, "
                        "in _spec_at_count")
    if any(isinstance(n, ast.Constant) and n.value == "interval_discount"
           for n in ast.walk(tree)):
        problems.append("strategy.py names interval_discount as text")
    return problems


# The names through which historical loads Kalshi's /series listing (its loader,
# its cache file and the readers of that file): the backtester names none of
# them, since the listing is handed in
_SERIES_LISTING_LOADERS = ("load_series_categories", "_SERIES_CATEGORIES_CACHE",
                           "_parse_series_categories", "_fetch_series_listing",
                           "_save_series_listing", "_read_series_cache_quietly")


def _series_listing_problems(source: str) -> list[str]:
    """
    Check that backtester.py hands Kalshi's /series listing on and never loads or reads it itself.

    Per-category k files each k-hat observation by historical.listed_category,
    the rule live runs file a pair's category by, and the Models tab's
    replays drop the trades the saved live defaults exclude, filing each by
    historical.series_labels as the Backtest tab's filter reads it, so the
    listing reaches the backtester under the name series_categories. The
    rules:
    - Every use of that name hands the whole listing on, as one argument of
      a call, to a parameter of that same name: of a function or class
      defined in backtester.py (a class through its __init__), of such a
      function bound by functools.partial (by keyword), of
      historical.listed_category, or of historical.series_labels from
      _without_excluded (the Models tab's exclusion filter) and
      _live_tradeable_entries (live's own exclusion rule, applied to the
      candidates before the side-by-side rankings) alone: the two
      historical functions it may reach. The only other use allowed is a
      test of it being missing or empty: not series_categories,
      series_categories is None or is not None.
    - Every function that takes the listing hands it on at least once, so
      none takes it only to file by something else.
    - What a call hands to a parameter of that name is that name, or None
      (no listing), never a listing made up on the spot; and no call to a
      function that takes it unpacks *args or **kwargs where it would go.
    - Nothing else carries the name: no import, function, class, attribute
      or string of that name (a string could reach the listing through
      getattr, or through the partial a hand-off makes), and nothing reads
      an attribute named keywords, where a functools.partial keeps what it
      was handed by keyword.
    - Nothing in the module hides a function or class that takes the
      listing, listed_category or series_labels (a nested def, a parameter,
      an import or an assignment of the same name), so a call by name
      reaches the definition this check reads.
    - No name through which historical loads the listing appears
      (_SERIES_LISTING_LOADERS).
    - At least one call hands it to listed_category.
    So the listing is never bound to another name or to an attribute,
    subscripted, iterated or read with .get(); the only object that holds it
    is a functools.partial a hand-off makes, which the module only calls
    (the check refuses its keywords attribute and any string naming the
    listing, though it cannot follow every indirect read, such as one
    through vars()).

    Args:
        source (str): Source text of backtester.py (its own, or a changed copy).

    Returns:
        list[str]: One short sentence per use that breaks a rule; empty when
            every use keeps them.
    """
    listing = "series_categories"
    tree = ast.parse(source)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    own = {node.name: node for node in tree.body
           if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
    filing_import = [alias for node in tree.body
                     if isinstance(node, ast.ImportFrom) and node.module == "historical"
                     for alias in node.names if alias.name in ("listed_category", "series_labels")]
    from_historical = {alias.asname or alias.name for node in tree.body
                       if isinstance(node, ast.ImportFrom) and node.module == "historical"
                       for alias in node.names}
    filing_parameters = list(inspect.signature(historical.listed_category).parameters)
    # The other filing rule the listing may reach, and the two functions that
    # may hand it there: the Models tab's exclusion filter, which drops a
    # finished replay's trades, and the side-by-side rankings' filter, which
    # drops candidates before anything is simulated
    labels_parameters = list(inspect.signature(historical.series_labels).parameters)
    labels_filers = ("_without_excluded", "_live_tradeable_entries")

    def parameters(node: ast.AST) -> tuple[list[str], set[str]]:
        """A function's positional parameters (a class's __init__'s, after
        self), and every parameter a keyword can name."""
        if isinstance(node, ast.ClassDef):
            node = next((n for n in node.body
                         if isinstance(n, ast.FunctionDef) and n.name == "__init__"), None)
            if node is None:
                return [], set()
            positional = [a.arg for a in node.args.posonlyargs + node.args.args][1:]
        else:
            positional = [a.arg for a in node.args.posonlyargs + node.args.args]
        return positional, set(positional) | {a.arg for a in node.args.kwonlyargs}

    # The module's functions and classes that take the listing, and the filing
    # rule: a call to one by name must reach the definition read here
    takers = {name for name, node in own.items() if listing in parameters(node)[1]}
    hidden = takers | {"listed_category", "series_labels"}

    def enclosing(node: ast.AST) -> str | None:
        """The name of the module-level function or class a node sits in;
        None at the module's top level."""
        while parents.get(node) is not None and parents[node] is not tree:
            node = parents[node]
        return getattr(node, "name", None)

    def handoff_problem(call: ast.Call, position: int | None, keyword: str | None) -> str | None:
        """Why handing the listing to this call (at this position, or by this
        keyword) breaks a rule; None when it keeps them."""
        callee = ast.unparse(call.func)
        if callee in own:
            positional, named = parameters(own[callee])
            if position is not None:
                bound = positional[position] if position < len(positional) else None
            else:
                bound = keyword if keyword in named else None
            return None if bound == listing else f"hands the listing to {callee} as {bound}"
        if callee in from_historical:
            if callee == "series_labels" and enclosing(call) in labels_filers:
                rule_parameters = labels_parameters
            elif callee == "series_labels":
                return (f"hands the listing to historical's series_labels from "
                        f"{enclosing(call)}, not {' or '.join(labels_filers)}")
            elif callee == "listed_category":
                rule_parameters = filing_parameters
            else:
                return f"hands the listing to historical's {callee}"
            if position is not None:
                bound = rule_parameters[position] if position < len(rule_parameters) else None
            else:
                bound = keyword
            return None if bound == listing else f"hands the listing to {callee} as {bound}"
        if callee == "functools.partial":
            target = ast.unparse(call.args[0]) if call.args else None
            if keyword == listing and target in own and listing in parameters(own[target])[1]:
                return None
            return f"binds the listing into functools.partial({target}) as {keyword}"
        return f"hands the listing to {callee}"

    def listing_position(call: ast.Call) -> int | None:
        """Where among a call's positional arguments its callee's listing
        parameter is bound; None when the callee takes no listing there."""
        callee = ast.unparse(call.func)
        if callee in takers:
            positional = parameters(own[callee])[0]
        elif callee == "listed_category":
            positional = filing_parameters
        elif callee == "series_labels":
            positional = labels_parameters
        elif (callee == "functools.partial" and call.args
              and ast.unparse(call.args[0]) in takers):
            # The partial's first argument is the function; the rest bind its
            # positional parameters in order
            positional = [None, *parameters(own[ast.unparse(call.args[0])])[0]]
        else:
            return None
        return positional.index(listing) if listing in positional else None

    def is_the_listing(value: ast.AST) -> bool:
        """Whether a value handed as the listing is the listing itself, or
        None (no listing)."""
        return ((isinstance(value, ast.Name) and value.id == listing)
                or (isinstance(value, ast.Constant) and value.value is None))

    def hands_on(use: ast.Name) -> bool:
        """Whether a use of the name is an argument of a call."""
        parent = parents[use]
        return ((isinstance(parent, ast.Call) and any(arg is use for arg in parent.args))
                or (isinstance(parent, ast.keyword) and isinstance(parents.get(parent), ast.Call)))

    problems = []
    filed = 0
    for node in ast.walk(tree):
        where = f"line {getattr(node, 'lineno', '?')}"
        # Nothing else carries the name, and nothing loads the listing
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name == listing:
                problems.append(f"{where}: defines {listing}")
            elif node.name in hidden and parents[node] is not tree:
                problems.append(f"{where}: a nested {node.name} hides the module's own")
            continue
        if isinstance(node, ast.alias):
            names = {node.name, node.asname}
            if listing in names:
                problems.append(f"{where}: imports a name {listing}")
            elif names & set(_SERIES_LISTING_LOADERS):
                problems.append(f"{where}: imports historical's {node.name}, a listing loader")
            elif (node.asname or node.name) in hidden and not any(
                    node is alias for alias in filing_import if alias.asname is None):
                problems.append(f"{where}: an import hides {node.asname or node.name}")
            continue
        if isinstance(node, ast.arg):
            if node.arg in hidden:
                problems.append(f"{where}: a parameter hides {node.arg}")
            continue
        if isinstance(node, ast.Attribute):
            if listing in node.attr or node.attr in _SERIES_LISTING_LOADERS:
                problems.append(f"{where}: an attribute named {node.attr}")
            elif node.attr == "keywords":
                problems.append(f"{where}: reads .keywords, where a functools.partial "
                                f"keeps the listing")
            continue
        if isinstance(node, ast.Constant):
            if node.value == listing or node.value in _SERIES_LISTING_LOADERS:
                problems.append(f"{where}: a string naming {node.value}")
            continue
        if isinstance(node, ast.Call):
            callee = ast.unparse(node.func)
            # What a call hands where the listing goes is the listing, or None
            for keyword in node.keywords:
                if keyword.arg == listing and not is_the_listing(keyword.value):
                    problems.append(f"{where}: hands {ast.unparse(keyword.value)} to {callee} "
                                    f"as the listing")
            position = listing_position(node)
            reaches = position is not None or callee in takers or (
                callee == "functools.partial" and node.args
                and ast.unparse(node.args[0]) in takers)
            if not reaches:
                continue
            unpacked = position is not None and any(
                isinstance(arg, ast.Starred) for arg in node.args[:position + 1])
            if unpacked:
                problems.append(f"{where}: unpacks *args where {callee} takes the listing")
            elif position is not None and position < len(node.args):
                if not is_the_listing(node.args[position]):
                    problems.append(f"{where}: hands {ast.unparse(node.args[position])} to "
                                    f"{callee} as the listing")
            elif (not any(k.arg == listing for k in node.keywords)
                  and any(k.arg is None for k in node.keywords)):
                problems.append(f"{where}: unpacks **kwargs where {callee} takes the listing")
            continue
        if not isinstance(node, ast.Name):
            continue
        if node.id in _SERIES_LISTING_LOADERS:
            problems.append(f"{where}: names historical's {node.id}, a listing loader")
            continue
        if node.id in hidden and not isinstance(node.ctx, ast.Load):
            problems.append(f"{where}: assigns to {node.id}")
            continue
        if node.id != listing:
            continue
        if not isinstance(node.ctx, ast.Load):
            problems.append(f"{where}: binds the name {listing}")
            continue
        parent = parents[node]
        # A test of it being missing or empty
        if isinstance(parent, ast.UnaryOp) and isinstance(parent.op, ast.Not):
            continue
        if (isinstance(parent, ast.Compare) and parent.left is node
                and all(isinstance(op, (ast.Is, ast.IsNot)) for op in parent.ops)
                and all(isinstance(c, ast.Constant) and c.value is None
                        for c in parent.comparators)):
            continue
        # The whole listing handed on as one argument of a call
        if isinstance(parent, ast.Call) and any(arg is node for arg in parent.args):
            call = parent
            position = next(i for i, arg in enumerate(parent.args) if arg is node)
            keyword = None
        elif isinstance(parent, ast.keyword) and isinstance(parents.get(parent), ast.Call):
            call, position, keyword = parents[parent], None, parent.arg
        else:
            problems.append(f"{where}: reads the listing ({ast.unparse(parent)})")
            continue
        problem = handoff_problem(call, position, keyword)
        if problem:
            problems.append(f"{where}: {problem}")
        elif ast.unparse(call.func) == "listed_category":
            filed += 1
    # Every function that takes the listing hands it on at least once
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        arguments = function.args
        if listing not in {a.arg for a in [*arguments.posonlyargs, *arguments.args,
                                           *arguments.kwonlyargs]}:
            continue
        if not any(isinstance(n, ast.Name) and n.id == listing and isinstance(n.ctx, ast.Load)
                   and hands_on(n) for n in ast.walk(function)):
            problems.append(f"line {function.lineno}: {getattr(function, 'name', 'a lambda')} "
                            "takes the listing but never hands it on")
    if not filed:
        problems.append("nothing hands the listing to listed_category")
    return problems


def _live_held_pair_problems(source: str) -> list[str]:
    """
    Check how main._run_prod finds, values and checks the held pairs it may add to.

    The run finds them once, as held_pairs(held_positions, held_labels,
    markets_by_ticker), with markets_by_ticker built from the whole market
    list before held markets are dropped from it, so every held market's ask
    is there. The at-cap drop reads each pair's stake (its worth at today's
    prices plus the fees paid for it) against the portfolio value, through
    the one add-on rule, as the sizer does. Kalshi's value of the open
    positions is checked once (_checked_positions_value), after the
    positions are read and before any held pair is found.

    Args:
        source (str): Source text holding def _run_prod (main.py's own, or a
            changed copy).

    Returns:
        list[str]: One short sentence per rule it breaks; empty when it keeps them all.
    """
    func = _def_named(source, "_run_prod")
    problems = []
    found = _calls_to(func, "held_pairs")
    if len(found) != 1:
        return [f"held_pairs is called {len(found)} times, not once"]
    [pairs] = found
    if pairs.keywords or [ast.unparse(a) for a in pairs.args] != [
            "held_positions", "held_labels", "markets_by_ticker"]:
        problems.append(f"held_pairs is called as {ast.unparse(pairs)}")
    if _bound_from(func, pairs) != ["add_on_pairs"]:
        problems.append("held_pairs' result is not add_on_pairs")
    maps = [n for n in ast.walk(func) if isinstance(n, ast.Assign) and any(
        isinstance(t, ast.Name) and t.id == "markets_by_ticker" for t in n.targets)]
    drops = [n.lineno for n in ast.walk(func) if isinstance(n, ast.Assign)
             and any(isinstance(t, ast.Name) and t.id == "markets" for t in n.targets)
             and "blocked_tickers" in ast.unparse(n.value)]
    if len(maps) != 1 or ast.unparse(maps[0].value) != "{m.ticker: m for m in markets}":
        problems.append("markets_by_ticker is not built once from the market list")
    elif maps[0].lineno > pairs.lineno or (drops and maps[0].lineno > min(drops)):
        problems.append("markets_by_ticker is built after held markets are dropped "
                        "or after held_pairs")
    shares = _calls_to(func, "held_pair_fraction")
    at_cap = [n for n in ast.walk(func) if isinstance(n, ast.Compare) and n.left in shares
              and [type(op) for op in n.ops] == [ast.LtE]
              and [ast.unparse(c) for c in n.comparators] == ["0"]]
    if len(shares) != 1 or len(at_cap) != 1 or [ast.unparse(a) for a in shares[0].args] != [
            "settings.size_cap", "pair.stake_dollars", "portfolio_value_cents / 100"]:
        problems.append("the at-cap drop is not held_pair_fraction(settings.size_cap, "
                        "pair.stake_dollars, portfolio_value_cents / 100) <= 0")
    checks = _calls_to(func, "_checked_positions_value")
    reads = _calls_to(func, "get_held_positions")
    if len(checks) != 1 or len(reads) != 1:
        problems.append("the positions value is not checked exactly once after one "
                        "positions read")
    elif not reads[0].lineno < checks[0].lineno < pairs.lineno:
        problems.append("the positions value is not checked between the positions read "
                        "and held_pairs")
    return problems


def _backtest_add_on_problems(source: str) -> list[str]:
    """
    Check how backtester._simulate_at_discount values open trades and sizes an add-on.

    Each Monday's portfolio value is the cash plus every open trade through
    _open_value, the one valuation (at market; at cost for a trade with no
    quotes). Each candidate starts from its capped Kelly fraction; an
    add-on's becomes held_pair_fraction(fraction, stake, checkpoint_value),
    the open pair's stake against that value, which refuses a pair already
    at its share. The add-on then reaches the live sizer as a HeldPair whose
    stake is that same stake (_held_pair(c, stake, ...)), and every
    candidate is sized once, after that check, by
    _size_trade(c, d, checkpoint_value, cash, day_settings, held_pair, markets),
    at the checkpoint's settings, read once for its date
    (day_settings = settings_on(d): the simulation's own, or with that
    day's per-category k table): the live code budgets it at its share of
    the value, never more than the cash. The trade records the fraction
    the sizer sized at, and the cash it
    spent, the spec's own. The stake counts the fees, as the live stake
    (HeldPair.stake_dollars) does: the pair's record keeps each trade with
    what it paid (its contracts plus fees, `invested`), and the stake adds,
    for each, what it paid moved by what its contracts gained or lost since
    (_open_value less their cost).

    Args:
        source (str): Source text holding def _simulate_at_discount
            (backtester.py's own, or a changed copy).

    Returns:
        list[str]: One short sentence per rule it breaks; empty when it keeps them all.
    """
    func = _def_named(source, "_simulate_at_discount")
    problems = []
    shares = _calls_to(func, "held_pair_fraction")
    sizings = _calls_to(func, "_size_trade")
    if len(shares) != 1 or len(sizings) != 1:
        return [f"held_pair_fraction is called {len(shares)} times and _size_trade "
                f"{len(sizings)} times, not once each"]
    [share], [sizing] = shares, sizings
    if share.keywords or [ast.unparse(a) for a in share.args] != [
            "fraction", "stake", "checkpoint_value"]:
        problems.append(f"held_pair_fraction is called as {ast.unparse(share)}")
    if _bound_from(func, share) != ["fraction"]:
        problems.append("held_pair_fraction's result is not the fraction")
    if sizing.keywords or [ast.unparse(a) for a in sizing.args] != [
            "c", "d", "checkpoint_value", "cash", "day_settings", "held_pair", "markets"]:
        problems.append(f"the trade is sized as {ast.unparse(sizing)}")
    if sizing.lineno <= share.lineno:
        problems.append("the trade is sized before held_pair_fraction")
    # The settings it is sized at are the checkpoint's, read once for its date
    read_once = [n for n in ast.walk(func) if isinstance(n, ast.Assign)
                 and [ast.unparse(t) for t in n.targets] == ["day_settings"]]
    if ([ast.unparse(n.value) for n in read_once] != ["settings_on(d)"]
            or read_once[0].lineno >= sizing.lineno):
        problems.append("the trade is not sized at day_settings = settings_on(d), read "
                        "once before it")
    # The add-on reaches the sizer as a HeldPair whose stake is the stake
    helds = _calls_to(func, "_held_pair")
    if not helds or any(len(h.args) < 2 or ast.unparse(h.args[1]) != "stake"
                        or h.lineno <= share.lineno or h.lineno >= sizing.lineno
                        for h in helds):
        problems.append("the held pair handed to the sizer is not built from the stake, "
                        "between held_pair_fraction and the sizing")
    if not any(isinstance(n, ast.Assign) and ast.unparse(n.value).startswith("_held_pair(")
               and [ast.unparse(t) for t in n.targets] == ["held_pair"]
               for n in ast.walk(func)):
        problems.append("held_pair is not bound from _held_pair")
    starts = sorted(n.lineno for n in ast.walk(func) if isinstance(n, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "fraction" for t in n.targets)
                    and ast.unparse(n.value) == "c['kelly_f_capped']")
    if not starts or starts[0] >= share.lineno:
        problems.append("the fraction does not start as the candidate's capped fraction")
    trades = _calls_to(func, "BacktestTrade")
    if not trades or any([ast.unparse(k.value) for k in t.keywords
                          if k.arg == "kelly_fraction"] != ["spec.kelly_fraction"]
                         for t in trades):
        problems.append("the trade does not record the fraction it was sized at")
    spent = [ast.unparse(n.value) for n in ast.walk(func) if isinstance(n, ast.Assign)
             and [ast.unparse(t) for t in n.targets] == ["invested"]]
    if spent != ["spec.total_cost_with_fees"]:
        problems.append(f"the cash spent is {spent}, not the spec's cost with its fees")
    # The portfolio value is the cash plus every open trade through _open_value
    value_sum = ast.unparse(ast.parse("cash + sum(_open_value(t, d) for t in open_trades)",
                                      mode="eval").body)
    values = [ast.unparse(n.value) for n in ast.walk(func) if isinstance(n, ast.Assign)
              and any(isinstance(t, ast.Name) and t.id == "checkpoint_value" for t in n.targets)
              and not (isinstance(n.value, ast.Name) and n.value.id == "cash")]
    if values != [value_sum]:
        problems.append(f"the portfolio value is {values}, not the cash plus every open "
                        "trade through _open_value")
    # The stake: what each held trade paid, moved by its change in value
    moved = ast.unparse(ast.parse(
        "paid + (_open_value(held_trade, d) - held_trade.total_cost)", mode="eval").body)
    stakes = [n for n in ast.walk(func) if isinstance(n, ast.AugAssign)
              and ast.unparse(n.target) == "stake"]
    loops = [n for n in ast.walk(func) if isinstance(n, ast.For)
             and ast.unparse(n.target) in ("held_trade, paid", "(held_trade, paid)")
             and ast.unparse(n.iter) == "held['trades']"]
    if (len(stakes) != 1 or not isinstance(stakes[0].op, ast.Add)
            or ast.unparse(stakes[0].value) != moved
            or not any(stakes[0] in ast.walk(loop) for loop in loops)):
        problems.append("the stake is not what each held trade paid moved by its change "
                        "in value (_open_value less its cost)")
    # The pair's record keeps each trade with what it paid, contracts plus fees
    grows = [n for n in ast.walk(func) if isinstance(n, ast.Call)
             and ast.unparse(n.func) == "held['trades'].append"]
    if not grows or any([ast.unparse(a) for a in n.args] != ["(trade, invested)"]
                        for n in grows):
        problems.append("the open pair's record does not keep each trade with what it "
                        "invested (contracts plus fees)")
    return problems


def _backtest_sizing_problems(source: str) -> list[str]:
    """
    Check how backtester._size_trade hands a candidate to the live code.

    The portfolio value and the cash become whole cents through _cents
    (rounded to 6 decimals, then down); a walked book is priced by
    scanner._enrich_pair on those cents and the simulation's settings, its
    lines at DEBUG, and the pair it returns is what strategy.compute_trade
    sizes, quietly, on the same value, cash and settings, so the trade's
    budget is the live sizer's: its share of the value, never more than the
    cash.

    Args:
        source (str): Source text holding def _size_trade and def _cents
            (backtester.py's own, or a changed copy).

    Returns:
        list[str]: One short sentence per rule it breaks; empty when it keeps them all.
    """
    func = _def_named(source, "_size_trade")
    problems = []
    # Each name a tuple assignment binds, with the expression it binds
    bound: dict[str, list[str]] = {}
    for node in ast.walk(func):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
            if (isinstance(target, ast.Tuple) and isinstance(value, ast.Tuple)
                    and len(target.elts) == len(value.elts)):
                pairs = zip(target.elts, value.elts, strict=True)
            else:
                pairs = [(target, value)]
            for name, expr in pairs:
                bound.setdefault(ast.unparse(name), []).append(ast.unparse(expr))
    if bound.get("value_cents") != ["_cents(checkpoint_value)"]:
        problems.append(f"value_cents is {bound.get('value_cents')}")
    if bound.get("cash_cents") != ["_cents(cash)"]:
        problems.append(f"cash_cents is {bound.get('cash_cents')}")
    walks, sizes = _calls_to(func, "_enrich_pair"), _calls_to(func, "compute_trade")
    if len(walks) != 1 or len(sizes) != 1:
        return problems + [f"_enrich_pair is called {len(walks)} times and compute_trade "
                           f"{len(sizes)} times, not once each"]
    [walk], [size] = walks, sizes
    if ([ast.unparse(a) for a in walk.args] != ["pair", "*books", "value_cents"]
            or {k.arg: ast.unparse(k.value) for k in walk.keywords}
            != {"settings": "settings", "cash_cents": "cash_cents", "log": "_debug_log"}):
        problems.append(f"the book is walked as {ast.unparse(walk)}")
    if not any(isinstance(n, ast.Assign) and n.value is walk
               and ast.unparse(n.targets[0]) in ("pair, refusal", "(pair, refusal)")
               for n in ast.walk(func)):
        problems.append("the walked pair is not the pair the sizer sizes")
    if ([ast.unparse(a) for a in size.args] != ["pair", "value_cents"]
            or {k.arg: ast.unparse(k.value) for k in size.keywords}
            != {"settings": "settings", "cash_cents": "cash_cents", "quiet": "True"}):
        problems.append(f"the trade is sized as {ast.unparse(size)}")
    if size.lineno <= walk.lineno:
        problems.append("the trade is sized before its book is walked")
    # The candidate's pair at its quotes; with the volume cap and no book to
    # walk, the same pair as a one-level book holding the cap's limit (C7)
    if bound.get("pair") != ["_candidate_pair(c, held, markets)", "_capped_at(pair, limit)"]:
        problems.append(f"the pair is {bound.get('pair')}")
    cents = _def_named(source, "_cents")
    returns = [ast.unparse(n.value) for n in ast.walk(cents) if isinstance(n, ast.Return)]
    if returns != ["math.floor(round(dollars * 100, 6))"]:
        problems.append(f"_cents returns {returns}")
    return problems


def _key_homes(tree: ast.AST, key: str) -> list[tuple[str | None, int]]:
    """Every place `key` is written in `tree`, as a string or as a keyword
    argument: each string constant EQUAL to it (a dict key, a subscript, a
    .get) and each keyword argument NAMED it (dict(entry, later=...)). Each
    place is returned as (owner, line): owner is the outermost function
    around it ("Class.method" for a method), or None at module or class
    level. Equality, not substring, so a docstring that merely mentions the
    word never matches. A key built at run time ("lat" + "er", an f-string)
    is not found."""
    homes: list[tuple[str | None, int]] = []

    def visit(node: ast.AST, owner: str | None, scope: str) -> None:
        for child in ast.iter_child_nodes(node):
            if owner is None and isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(child, scope + child.name, scope)
            elif owner is None and isinstance(child, ast.ClassDef):
                visit(child, None, f"{scope}{child.name}.")
            elif isinstance(child, ast.Constant):
                if type(child.value) is str and child.value == key:
                    homes.append((owner, child.lineno))
            else:
                if isinstance(child, ast.keyword) and child.arg == key:
                    homes.append((owner, child.lineno))
                visit(child, owner, scope)

    visit(tree, None, "")
    return homes


# The same-title constants config.py no longer defines: the fixed chance a
# same-title pair was priced on as settling alike, its minimum price gap, its
# size cap and the sides it was bought on
_DELETED_SAME_TITLE_CONSTANTS = frozenset({
    "SAME_TITLE_CO_RESOLVE_PROB", "SAME_TITLE_MIN_PRICE_DIFF", "SAME_TITLE_SIZE_CAP",
    "SAME_TITLE_LEG_SIDES"})


def _names_used(source: str) -> set[str]:
    """Every name a module's source reads or binds: each bare name, each
    attribute (config.X), each imported name and its alias (from .config
    import X as Y), and each string constant whole (getattr(config, "X"))."""
    named: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name):
            named.add(node.id)
        elif isinstance(node, ast.Attribute):
            named.add(node.attr)
        elif isinstance(node, ast.alias):
            named.add(node.name)
            if node.asname:
                named.add(node.asname)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            named.add(node.value)
    return named


def _candle_window_problems(source: str) -> list[str]:
    """
    Where a backtester source breaks the one window rule for its candle requests.

    The rule is one module-level function, _candles_in_window, which keeps a
    candle when open_ts <= candle["ts"] <= close_ts (a candle's "ts" is the
    end of its hour). The backtest's candle worker (_fetch_projected_candles)
    applies it to what fetch_candlesticks returned, with the request's own
    window, before it checks or projects any candle; the pair database's
    candle reader (potential_pairs' candles_for) applies it to its read
    before it returns a candle; and the pair database's candle fill
    (_cache_one_candle_series), the only other function in backtester.py
    that calls fetch_candlesticks, keeps no candle: it returns only whether
    its read, cut to its request's window by the same rule, holds any. None
    of the three reads a candle's "ts" itself. No function hands
    fetch_candlesticks on uncalled.

    Args:
        source (str): backtester.py's source, or a changed copy of it.

    Returns:
        list[str]: One sentence per problem; empty when there is none.
    """
    problems: list[str] = []
    tree = ast.parse(source)

    def callee(call: ast.Call) -> str | None:
        """The called name, bare or as an attribute."""
        fn = call.func
        return fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", None)

    parent: dict[int, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parent[id(child)] = node
    # The innermost function each node is in: ast.walk visits a function
    # before any function nested in it, so the nested one is written last
    owner: dict[int, str] = {}
    funcs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for func in funcs:
        for node in ast.walk(func):
            owner[id(node)] = func.name
    defs: dict[str, list] = {}
    for func in funcs:
        defs.setdefault(func.name, []).append(func)

    def own_calls(name: str, called: str) -> list[ast.Call]:
        """The calls to `called` whose innermost function is the one named `name`."""
        return [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                and callee(n) == called and owner.get(id(n)) == name]

    def reads_ts(name: str) -> bool:
        """Whether the function named `name` itself names the string "ts"."""
        return any(isinstance(n, ast.Constant) and n.value == "ts"
                   and owner.get(id(n)) == name for n in ast.walk(tree))

    def bound_name(call: ast.Call) -> str | None:
        """The one name a plain assignment binds from this call."""
        assign = parent.get(id(call))
        if (isinstance(assign, ast.Assign) and len(assign.targets) == 1
                and isinstance(assign.targets[0], ast.Name)):
            return assign.targets[0].id
        return None

    # The rule: one definition, at module level, both ends kept
    top = [n for n in tree.body if isinstance(n, ast.FunctionDef)
           and n.name == "_candles_in_window"]
    rules = defs.get("_candles_in_window", [])
    if len(rules) != 1 or len(top) != 1:
        problems.append(f"_candles_in_window has {len(rules)} definitions, "
                        f"{len(top)} of them at module level")
    else:
        tests = [ast.unparse(n) for n in ast.walk(rules[0]) if isinstance(n, ast.Compare)]
        if tests != ["open_ts <= candle['ts'] <= close_ts"]:
            problems.append(f"the window rule tests {tests}")

    # Who reads fetch_candlesticks, and that nothing hands it on uncalled
    fetches = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
               and callee(n) == "fetch_candlesticks"]
    readers = sorted({owner.get(id(call), "<module>") for call in fetches})
    if readers != ["_cache_one_candle_series", "_fetch_projected_candles", "candles_for"]:
        problems.append(f"fetch_candlesticks is called by {readers}")
    for node in ast.walk(tree):
        named = (node.id if isinstance(node, ast.Name)
                 else node.attr if isinstance(node, ast.Attribute) else None)
        if named == "fetch_candlesticks" and not (
                isinstance(parent.get(id(node)), ast.Call)
                and parent[id(node)].func is node):
            problems.append(f"fetch_candlesticks is handed on uncalled at line {node.lineno}")

    # The fill keeps no candle and counts only its window: its read, cut by
    # the rule to its request's window, is returned only as bool(...)
    fill = "_cache_one_candle_series"
    reads = own_calls(fill, "fetch_candlesticks")
    trims = own_calls(fill, "_candles_in_window")
    if len(reads) != 1 or len(trims) != 1:
        problems.append(f"the candle fill does not read once and trim once (calls: "
                        f"fetch_candlesticks {len(reads)}, _candles_in_window {len(trims)})")
    else:
        [read], [trim] = reads, trims
        if not trim.args or trim.args[0] is not read or trim.keywords or [
                ast.unparse(a) for a in trim.args[1:]] != ["request.open_ts",
                                                           "request.close_ts"]:
            problems.append(f"the candle fill trims {ast.unparse(trim)}, not its read "
                            "over its request's window")
        wrapper = parent.get(id(trim))
        if not (isinstance(wrapper, ast.Call) and callee(wrapper) == "bool"
                and wrapper.args == [trim] and not wrapper.keywords
                and isinstance(parent.get(id(wrapper)), ast.Return)):
            problems.append("the candle fill keeps the candles it read")
    if reads_ts(fill):
        problems.append("the candle fill reads a candle's ts itself")

    # The worker: the rule over the read itself, with the request's window,
    # bound to the one name its check and its projection read
    worker = "_fetch_projected_candles"
    reads = own_calls(worker, "fetch_candlesticks")
    trims = own_calls(worker, "_candles_in_window")
    if len(reads) != 1 or len(trims) != 1:
        problems.append(f"the worker does not read once and trim once (calls: "
                        f"fetch_candlesticks {len(reads)}, _candles_in_window {len(trims)})")
    else:
        [read], [trim] = reads, trims
        if not trim.args or trim.args[0] is not read or trim.keywords or [
                ast.unparse(a) for a in trim.args[1:]] != ["open_ts", "close_ts"]:
            problems.append(f"the worker trims {ast.unparse(trim)}, not its read "
                            "over open_ts to close_ts")
        kept = bound_name(trim)
        assigned = [n for n in ast.walk(tree) if isinstance(n, ast.Name)
                    and isinstance(n.ctx, ast.Store) and owner.get(id(n)) == worker
                    and n.id == kept]
        users = own_calls(worker, "check_candles") + own_calls(worker, "_project_candles")
        if kept is None or len(assigned) != 1 or len(users) != 2 or any(
                not use.args or not isinstance(use.args[0], ast.Name)
                or use.args[0].id != kept for use in users):
            problems.append("the worker's check and projection do not read the trimmed "
                            "candles")
    if reads_ts(worker):
        problems.append("the worker reads a candle's ts itself")

    # The pair database's reader: the rule over its read, and only the
    # trimmed candles returned
    reader = "candles_for"
    reads = own_calls(reader, "fetch_candlesticks")
    trims = own_calls(reader, "_candles_in_window")
    if len(reads) != 1 or len(trims) != 1:
        problems.append(f"the reader does not read once and trim once (calls: "
                        f"fetch_candlesticks {len(reads)}, _candles_in_window {len(trims)})")
    else:
        [read], [trim] = reads, trims
        got = bound_name(read)
        if got is None or trim.keywords or [ast.unparse(a) for a in trim.args] != [
                got, "request.open_ts", "request.close_ts"]:
            problems.append(f"the reader trims {ast.unparse(trim)}, not its read over "
                            "its request's window")
        kept = bound_name(trim)
        returns = [n for n in ast.walk(tree) if isinstance(n, ast.Return)
                   and owner.get(id(n)) == reader and n.value is not None]
        returned = {sub.id for ret in returns for sub in ast.walk(ret.value)
                    if isinstance(sub, ast.Name)}
        if kept is None or kept not in returned or got in returned:
            problems.append("the reader returns candles it did not trim")
    if reads_ts(reader):
        problems.append("the reader reads a candle's ts itself")
    return problems


def _kelly_fraction_at(pair, price_a: float, price_b: float) -> float:
    """Uncapped Kelly fraction for a pair priced at (price_a, price_b).

    Mirrors compute_trade's formula so a test can state, in its own terms, what
    the old whole-book average would have concluded about a book. b carries the
    fee in its denominator, as compute_trade's kelly_b does (DR-62); p is the
    pair's forecast, read from its mid spread and the same at every price.
    """
    fee = fee_per_pair_approx(price_a, price_b)
    net_spread = (1.0 - price_a - price_b) - fee
    if net_spread <= 0:
        return -1.0
    b = net_spread / (price_a + price_b + fee)
    # config.py's k, as compute_trade(settings=None) resolves it
    p = strategy._kelly_p_at(pair, k=config.TIME_SERIES_INTERVAL_PROB_DISCOUNT)
    return p - (1.0 - p) / b


class TestMarginalFillPricing:
    """compute_trade must price the contracts it is ACTUALLY buying.

    Enrichment bounds its average at the most the budget could ever buy; this is
    the second half — the size and the price are solved together, so the price
    the spec carries (and therefore the FoK limit the trader builds from it) is
    the average over exactly the contracts that will be submitted.
    """

    # Ascending by combined price: 0.70, 0.75, 0.82.
    LEVELS = [(0.30, 0.40, 20.0), (0.33, 0.42, 80.0), (0.37, 0.45, 400.0)]

    def test_spec_price_is_the_average_over_exactly_its_own_size(self):
        # The core invariant. Whatever n the descent lands on, leg_prices of the
        # returned pair is prefix_fill_prices at that same n — never at some
        # other quantity's average.
        for balance in (5_000, 25_000, 100_000, 1_000_000):
            pair = make_booked_pair(self.LEVELS)
            spec = compute_trade(pair, balance)
            if spec is None:
                continue
            expected = prefix_fill_prices(pair.depth_levels, spec.x)
            assert leg_prices(spec.pair) == pytest.approx(expected), balance

    def test_kelly_supports_the_size_it_settled_on(self):
        # The descent's stopping condition, checked from the outside: at the
        # price of n contracts, the capped Kelly budget still affords n.
        spec = compute_trade(make_booked_pair(self.LEVELS), 200_000)
        assert spec is not None
        price_sum = sum(leg_prices(spec.pair))
        assert max_affordable_pairs(200_000, price_sum, spec.kelly_fraction) >= spec.x

    def test_fee_inclusive_cost_still_fits_the_kelly_budget(self):
        # Re-pricing after the fee shrink must not push the trade back over
        # budget. A smaller n reaches cheaper levels, but a cheaper leg above
        # 0.5 can round its exact fee up a cent, so compute_trade shrinks
        # again at the new prices (TestRepricedCostFitsTheBudget).
        spec = compute_trade(make_booked_pair(self.LEVELS), 200_000)
        assert spec is not None
        assert spec.total_cost_with_fees <= (200_000 / 100.0) * spec.kelly_fraction

    def test_never_sizes_past_the_depth_it_priced(self):
        for balance in (5_000, 50_000, 5_000_000):
            pair = make_booked_pair(self.LEVELS)
            spec = compute_trade(pair, balance)
            if spec is not None:
                assert spec.x <= pair.max_contracts

    def test_small_balance_pays_the_best_level(self):
        # f* < 1 - k = 0.20 at config.py's k of 0.80 (no per-trade cap, pB 0.62 uncrossed):
        # at most $6.00 at 0.70 a pair -> 8 pairs, well inside the 20 resting at the top
        # rung, so the fill is the best level outright.
        spec = compute_trade(make_booked_pair(self.LEVELS), 3_000)
        assert spec is not None
        assert spec.x <= 20
        assert leg_prices(spec.pair) == pytest.approx((0.30, 0.40))

    def test_price_beats_the_whole_book_average(self):
        # The regression this change exists for: the old sizer priced every pair
        # at the average of the ENTIRE qualifying book, including depth no single
        # trade could reach. The solved price must be strictly better than that.
        pair = make_booked_pair(self.LEVELS)
        total = sum(q for _, _, q in pair.depth_levels)
        whole_book = (
            sum(a * q for a, _, q in pair.depth_levels) / total
            + sum(b * q for _, b, q in pair.depth_levels) / total
        )
        spec = compute_trade(pair, 100_000)
        assert spec is not None
        assert sum(leg_prices(spec.pair)) < whole_book

    def test_deep_book_no_longer_kills_a_pair_with_a_real_edge(self):
        # A thin band of genuine edge on top of a wall of near-worthless depth.
        # Averaged whole, the pair's Kelly fraction goes NEGATIVE and the old
        # sizer returned None — "a wide book drives Kelly negative and the pair
        # is skipped", on depth no trade could reach. Priced at what a real
        # trade would consume, the same pair sizes.
        levels = [(0.30, 0.40, 25.0), (0.42, 0.43, 100_000.0)]
        pair = make_booked_pair(levels)
        total = sum(q for _, _, q in levels)
        avg_a = sum(a * q for a, _, q in levels) / total
        avg_b = sum(b * q for _, b, q in levels) / total
        # Confirm the premise: at the whole-book average Kelly says don't bet
        whole_book_kelly = _kelly_fraction_at(pair, avg_a, avg_b)
        assert whole_book_kelly <= 0
        # ...while at the top of the book it is comfortably positive
        assert _kelly_fraction_at(pair, 0.30, 0.40) > 0
        spec = compute_trade(pair, 50_000)
        assert spec is not None
        assert spec.min_payoff > 0
        assert spec.kelly_fraction > 0
        # It may reach a little past the cheap band — what matters is that the
        # size it settled on is justified at its OWN price, not at the average
        # of a book it would never sweep.
        assert _kelly_fraction_at(pair, *leg_prices(spec.pair)) > 0
        assert sum(leg_prices(spec.pair)) < avg_a + avg_b

    def test_bookless_pair_sizes_exactly_as_before(self):
        # depth_levels=() is the no-book path, byte-identical to the pre-change
        # single-shot sizing. This is what keeps the backtester's Kelly-parity
        # test (which builds a bare pair on purpose) meaningful.
        booked = make_booked_pair([(0.30, 0.40, 1_000_000.0)])
        bare = make_pair(pA=0.30, nB=0.40, pB=0.62, nA=0.70, pair_type="time_series")
        bare_spec = compute_trade(bare, 100_000)
        booked_spec = compute_trade(booked, 100_000)
        assert bare_spec is not None and booked_spec is not None
        # One flat, effectively bottomless level prices identically at any size
        assert booked_spec.x == bare_spec.x
        assert booked_spec.total_cost == pytest.approx(bare_spec.total_cost)

    def test_bookless_pair_leaves_its_pair_object_untouched(self):
        # No book, nothing solved, so the spec carries the very same object it
        # was handed.
        # Sized at k 0.75 and a 20% cap (_live), so the reference pair's f*
        # (about 0.162) does not hang on config.py's own k
        bare = make_pair()
        spec = compute_trade(bare, 100_000, settings=_live())
        assert spec is not None
        assert spec.pair is bare

    def test_descent_terminates_on_a_steeply_worsening_book(self):
        # Every rung materially worse than the last, so the descent has to walk
        # rather than settle on its first guess. It must still return.
        levels = [(0.30 + i * 0.002, 0.40 + i * 0.002, 5.0) for i in range(40)]
        spec = compute_trade(make_booked_pair(levels), 500_000)
        if spec is not None:
            assert leg_prices(spec.pair) == pytest.approx(
                prefix_fill_prices(tuple(levels), spec.x)
            )


class TestRepricedCostFitsTheBudget:
    """
    After the fee shrink moves n, compute_trade re-prices the legs at the
    smaller n. A leg above 0.5 that gets cheaper has a LARGER p(1 - p), so its
    ceiling-rounded exact fee can rise a cent, and the re-priced cost can
    overrun the budget the shrink had just met. compute_trade must shrink
    again at the new prices until n stops moving.

    The book is a time-series pair's, so its levels are (YES price on the
    earlier market, NO price on the later market, qty). The leg above 0.5 is
    the YES on the earlier market, whose ask climbs from 0.64 to 0.653. The
    later market's YES ask is 0.89, equal to its YES bid (1 - the best NO
    price 0.11), so neither book is crossed: the mid spread is 0.89 - 0.64
    = 0.25 and, at k 0.75, p = 1 - 0.75 * 0.25 = 0.8125 at every size. The
    settings have no per-trade cap, so the budget is the uncapped Kelly
    fraction of the balance (about 0.1684 at the prices of 42 contract pairs).
    At a balance of 18,860 cents the budget is $31.7669.
    """

    LEVELS = ((0.64, 0.11, 31.0), (0.646, 0.11, 25.0), (0.653, 0.106, 32.0))
    LATER_YES_ASK = 0.89
    BALANCE_CENTS = 18_860
    # No per-trade cap, so the budget is the uncapped Kelly fraction of the
    # balance; k is 0.75, which sets p = 1 - 0.75 * mid spread
    SETTINGS = _live(k=0.75, cap=1.0)

    @classmethod
    def _pair(cls) -> CandidatePair:
        """The book as a real time-series pair, the later book of no width."""
        return make_booked_pair(list(cls.LEVELS), pB=cls.LATER_YES_ASK)

    @staticmethod
    def _cost(n: int, price_a: float, price_b: float) -> float:
        """Fee-inclusive cost of n contract pairs, as compute_trade sums it."""
        return n * (price_a + price_b) + fee_leg_exact(n, price_a) + fee_leg_exact(n, price_b)

    def _needs_a_second_shrink(self, balance: int) -> bool:
        """True when, at this balance, the count the fee shrink first settles
        on costs more than the budget once it is priced at its own fill."""
        pair = self._pair()
        sized = strategy._solve_marginal_size(pair, pair.depth_levels, balance, self.SETTINGS,
                                              k=self.SETTINGS.interval_discount)
        if sized is None:
            return False
        n = sized.n
        while n > 0 and self._cost(n, sized.price_a, sized.price_b) > sized.budget_dollars:
            n -= 1
        if n < 1 or n == sized.n:
            return False
        price_a, price_b = prefix_fill_prices(pair.depth_levels, n)
        return self._cost(n, price_a, price_b) > sized.budget_dollars

    def test_the_re_priced_count_is_shrunk_again(self):
        pair = self._pair()
        sized = strategy._solve_marginal_size(
            pair, pair.depth_levels, self.BALANCE_CENTS, self.SETTINGS,
            k=self.SETTINGS.interval_discount)
        # The search settles on 42 pairs: 31 at 0.64 and 11 at 0.646 average
        # 0.64157 on the earlier market's YES, and the 0.11 NO ask is flat
        assert sized.n == 42
        assert sized.price_a == pytest.approx((31 * 0.64 + 11 * 0.646) / 42)
        assert sized.p == pytest.approx(0.8125)
        # Kelly: fee approximation 0.07 * (0.64157 * 0.35843 + 0.11 * 0.89) =
        # 0.02295, b = (1 - 0.75157 - 0.02295) / (0.75157 + 0.02295) = 0.2911,
        # f* = 0.8125 - 0.1875 / 0.2911 = 0.1684; budget = $188.60 * 0.1684
        assert sized.kelly_fraction == pytest.approx(0.1684, abs=1e-4)
        budget = sized.budget_dollars
        assert budget == pytest.approx(31.766896, abs=1e-6)

        # Premise: 42 pairs cost $32.536 at the solved prices, over the budget;
        # at those same prices 41 contracts fit...
        assert self._cost(42, sized.price_a, sized.price_b) > budget
        assert self._cost(41, sized.price_a, sized.price_b) == pytest.approx(31.7644, abs=1e-4)
        assert self._cost(41, sized.price_a, sized.price_b) <= budget
        # ...but re-priced at 41 (31 at 0.64 and 10 at 0.646) the cheaper YES
        # leg's fee rounds up a cent: 0.07 * 41 * 0.64157 * 0.35843 = $0.659978
        # is $0.66 at the solved price, but 0.07 * 41 * 0.64146 * 0.35854 =
        # $0.66007 rounds up to $0.67 at the re-priced one
        price_a_41, price_b_41 = prefix_fill_prices(pair.depth_levels, 41)
        assert price_a_41 == pytest.approx((31 * 0.64 + 10 * 0.646) / 41)
        assert price_a_41 == pytest.approx(0.641463, abs=1e-6)
        assert fee_leg_exact(41, sized.price_a) == pytest.approx(0.66)
        assert fee_leg_exact(41, price_a_41) == pytest.approx(0.67)
        assert self._cost(41, price_a_41, price_b_41) == pytest.approx(31.77)
        assert self._cost(41, price_a_41, price_b_41) > budget

        spec = compute_trade(pair, self.BALANCE_CENTS, settings=self.SETTINGS)
        assert spec is not None
        # 40 pairs: 31 at 0.64 and 9 at 0.646, YES cost 40 * 0.64135 = $25.654
        # + fee $0.65, NO cost 40 * 0.11 = $4.40 + fee $0.28 -> $30.984
        assert spec.x == 40
        assert spec.total_cost_with_fees == pytest.approx(30.984)
        assert spec.total_cost_with_fees <= budget
        # Priced at exactly the 40 it submits
        assert leg_prices(spec.pair) == pytest.approx(prefix_fill_prices(pair.depth_levels, 40))
        # p, profit_ratio and the Kelly fraction stay at the solved size's values
        assert spec.kelly_p == sized.p
        assert spec.profit_ratio == sized.profit_ratio
        assert spec.kelly_fraction == sized.kelly_fraction

    def test_no_balance_overruns_the_budget_on_this_book(self):
        # Without the second shrink 18,860 cents (and the cents on either
        # side of it) would overrun on this book. The shrink compares
        # n * (price_a + price_b) + fee_a + fee_b with the budget in the same
        # order total_cost_with_fees is summed, so no tolerance is needed. The
        # sweep counts the balances that need the second shrink, so it cannot
        # pass on a book that never reaches it.
        #
        # It runs to 43,777 cents, the first balance at which all 88 of the
        # book's contracts fit the budget with their fees. 88 pairs average
        # 0.646432 on the YES leg and 0.108545 on the NO leg (0.754977): the
        # fee approximation is 0.07 * (0.646432 * 0.353568 + 0.108545 *
        # 0.891455) = 0.022772, b = (1 - 0.754977 - 0.022772) / (0.754977 +
        # 0.022772) = 0.285761 and f* = 0.8125 - 0.1875 / 0.285761 = 0.1563564.
        # They cost $66.438 + fees $1.41 + $0.60 = $68.448, which the budget
        # at 43,777 cents covers ($437.77 * 0.1563564 = $68.4481) and the one
        # at 43,776 does not ($68.4466). Above it the count stays at the
        # book's 88 and nothing shrinks, so the sweep covers every balance at
        # which a shrink can happen.
        top = 43_777
        needed = []
        for balance in range(100, top + 1):
            pair = self._pair()
            spec = compute_trade(pair, balance, settings=self.SETTINGS)
            if spec is None:
                continue
            assert spec.total_cost_with_fees <= (balance / 100.0) * spec.kelly_fraction, balance
            assert leg_prices(spec.pair) == pytest.approx(
                prefix_fill_prices(pair.depth_levels, spec.x)), balance
            if self._needs_a_second_shrink(balance):
                needed.append(balance)
        # The sweep ends where the whole book first fits
        assert compute_trade(self._pair(), top, settings=self.SETTINGS).x == 88
        assert compute_trade(self._pair(), top - 1, settings=self.SETTINGS).x < 88
        assert {18_859, 18_860, 18_861} <= set(needed), needed
        assert len(needed) >= 3, needed


# The days a backtest trim reads a pair's k at, as _kelly_trim writes them
_TRIM_DAYS = ("first.lone_gap_days if lone and settings.k_by_days is not None "
              "else first.deadline_gap_days")


class TestTimeSeriesKellyParity:
    """The three sizers — strategy._kelly_p / compute_trade, dashboard._kelly_fraction
    and the backtester (run_backtest -> _simulate_at_discount) — must all price
    the time-series probability through config.time_series_profit_prob, so the
    model cannot drift between live sizing, the backtest and the dashboard."""

    def test_kelly_p_equals_config_helper(self):
        pair = make_pair(pA=_TS_PA, pB=_TS_PB, nB=_TS_NB, pair_type="time_series")
        assert _kelly_p(pair, live_settings()) == time_series_profit_prob(
            config.time_series_mid_spread(_TS_PA, 1.0 - _TS_PA, _TS_PB, _TS_NB))

    def test_dashboard_fraction_equals_compute_trade_fraction(self):
        dash = dashboard._kelly_fraction(_TS_PA, _TS_NA, _TS_PB, _TS_NB, "time_series")
        assert dash == pytest.approx(_ts_kelly_fraction(_TS_PA, _TS_PB, _TS_NB))
        live = compute_trade(
            make_pair(pA=_TS_PA, pB=_TS_PB, nA=_TS_NA, nB=_TS_NB, pair_type="time_series"),
            1_000_000,
        )
        assert live is not None
        assert live.kelly_fraction == pytest.approx(dash)

    @pytest.mark.usefixtures("pre_toggle_defaults")
    def test_dashboard_fraction_uses_leg_prices_not_nA_pB(self):
        # On this fixture nA + pB = 1.30 — the old leg mapping would return 0.0
        # (no spread), not the ~0.1620 the live sizer computes at k 0.75 (pre_toggle_defaults)
        assert dashboard._kelly_fraction(_TS_PA, _TS_NA, _TS_PB, _TS_NB, "time_series") > 0.16

    def test_ast_no_module_names_a_deleted_same_title_constant(self):
        # The bot trades time-series pairs only: config defines none of the
        # same-title pairs' fixed chance of settling alike, their minimum
        # price gap, their size cap or their sides, and no module of the
        # package imports, reads or binds one (by a bare name, as an
        # attribute, as an imported name or its alias, or as a string handed
        # to getattr), nor names one in a comment, docstring or message
        gone = _DELETED_SAME_TITLE_CONSTANTS
        for module in (config, strategy, scanner, seller, backtester, dashboard, main,
                       trader, historical):
            assert not [name for name in gone if hasattr(module, name)], module.__name__
        package = Path(inspect.getsourcefile(config)).parent
        sources = {path.name: path.read_text() for path in sorted(package.glob("*.py"))}
        # Non-vacuous: every module of the package is read, the live and the
        # backtest ones alike
        assert {"__init__.py", "config.py", "scanner.py", "strategy.py", "trader.py",
                "seller.py", "main.py", "backtester.py", "dashboard.py"} <= set(sources)
        for name, source in sources.items():
            assert not _names_used(source) & gone, (name, _names_used(source) & gone)
            assert not [constant for constant in gone
                        if re.search(rf"\b{constant}\b", source)], name
        # The check sees each way a module could name one
        for line in ("from .config import SAME_TITLE_MIN_PRICE_DIFF as gap",
                     "p = config.SAME_TITLE_CO_RESOLVE_PROB",
                     "cap = getattr(config, 'SAME_TITLE_SIZE_CAP', 0.2)",
                     "SAME_TITLE_CO_RESOLVE_PROB = 0.95",
                     "from .config import SAME_TITLE_LEG_SIDES, TIME_SERIES_LEG_SIDES"):
            assert _names_used(line) & gone, line

    def test_discount_of_one_never_trades(self, monkeypatch):
        # k = 1 (market-implied): p = 1 - the mid spread → f* < 0 for every
        # pair whose books are not crossed; compute_trade returns None and the
        # dashboard clamps to 0.0
        monkeypatch.setattr(config, "TIME_SERIES_INTERVAL_PROB_DISCOUNT", 1.0)
        assert _ts_kelly_fraction(_TS_PA, _TS_PB, _TS_NB) < 0
        pair = make_pair(pA=_TS_PA, pB=_TS_PB, nA=_TS_NA, nB=_TS_NB, pair_type="time_series")
        assert compute_trade(pair, 1_000_000) is None
        assert dashboard._kelly_fraction(_TS_PA, _TS_NA, _TS_PB, _TS_NB, "time_series") == 0.0
        # Also the wide-gap fixture that is capped under k = 0.75
        assert compute_trade(make_pair(pA=0.30, pB=0.70, nA=0.70, nB=0.30, pair_type="time_series"), 1_000_000) is None

    def test_ast_strategy_kelly_p_calls_helper(self):
        # A two-link chain, same shape (and same intent) as the backtester pin
        # below: _kelly_p prices through _kelly_p_at, which every sizing step
        # calls with the pair's own k (strategy.pair_k: the run's k, or with
        # per-category k on, the k the run's table gives the pair).
        assert _function_calls(strategy, "_kelly_p_at", "time_series_profit_prob")
        assert _function_calls(strategy, "_kelly_p", "_kelly_p_at")

    def test_ast_the_forecast_reads_the_midpoint_spread(self):
        # DR-78: every forecast reads the mid spread. The live sizer reads the
        # one enrichment wrote on the pair (scanner.pair_mid_spread); enrichment,
        # the backtest's candidates and Kelly gate, the k-hat calibration, and
        # the dashboard's scatter and spread calibration work it out with
        # config.time_series_mid_spread, the one definition, and so does the
        # pair database's hourly table (pair_features), for both of its mid
        # spreads
        assert _function_calls(strategy, "_kelly_p_at", "pair_mid_spread")
        assert _function_calls(strategy, "compute_trade", "pair_mid_spread")
        for module, func in ((scanner, "_enrich_pair"), (backtester, "_candidate_pair"),
                             (backtester, "_simulate_at_discount"),
                             (backtester, "_calibration_observation"),
                             (dashboard, "_kelly_fraction"), (dashboard, "_entry_mid_spread")):
            assert _function_calls(module, func, "time_series_mid_spread"), (module, func)
        # The scatter forecasts at the entry quotes' mid spread, never at the fills
        [spread] = _keyword_values(dashboard, "_kelly_points", "_kelly_fraction", "spread")
        assert isinstance(spread, ast.Call) and getattr(spread.func, "id", None) == \
            "_entry_mid_spread"
        # k-hat and the spread calibration measure against the same mid spread
        # the forecast reads: k-hat at each pair's first qualifying Monday's
        # quotes, the spread calibration at each trade's entry quotes
        assert _function_calls(dashboard, "_spread_observations", "_entry_mid_spread")
        # Every call of the model, anywhere in the package, takes as its spread a
        # bare name its own function binds from the mid spread: never a
        # subtraction of two prices, never a price
        import importlib
        import pkgutil

        import kalshi_betting

        found = []
        # The quotes each mid spread is worked out from, as written, per function
        quotes = {}
        for name in sorted(m.name for m in pkgutil.iter_modules(kalshi_betting.__path__)):
            tree = ast.parse(inspect.getsource(importlib.import_module(f"kalshi_betting.{name}")))
            every_call = _calls_to(tree, "time_series_profit_prob")
            every_mid = _calls_to(tree, "time_series_mid_spread")
            mids_in_defs = 0
            for func in ast.walk(tree):
                if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                own = list(_own_nodes(func))
                for call in [n for n in own if any(n is c for c in every_call)]:
                    found.append((name, func.name))
                    assert call.args and isinstance(call.args[0], ast.Name), (
                        name, func.name, ast.unparse(call))
                    spread_name = call.args[0].id
                    if (name, func.name) == ("backtester", "_in_between_forecast"):
                        # The forecast scores' one forecast takes its spread
                        # as its first parameter: an observation's implied
                        # mid spread, which _calibration_observation works out
                        # with time_series_mid_spread (pinned below)
                        assert spread_name == func.args.args[0].arg == "implied"
                        continue
                    bound_from = [n.value for n in own if isinstance(n, ast.Assign)
                                  and any(isinstance(t, ast.Name) and t.id == spread_name
                                          for t in n.targets)]
                    assert bound_from and all(
                        _calls_to(value, "pair_mid_spread")
                        or _calls_to(value, "time_series_mid_spread")
                        for value in bound_from), (name, func.name, spread_name)
                for call in [n for n in own if any(n is c for c in every_mid)]:
                    mids_in_defs += 1
                    quotes.setdefault((name, func.name), []).append(
                        [ast.unparse(a) for a in call.args]
                        + [f"{kw.arg}={ast.unparse(kw.value)}" for kw in call.keywords])
            # None sits outside a def (at module level, or in a lambda)
            assert len([f for f in found if f[0] == name]) == len(every_call), name
            assert mids_in_defs == len(every_mid), name
        assert sorted(found) == [("backtester", "_in_between_forecast"),
                                 ("backtester", "_saved_forecasts"),
                                 ("backtester", "_simulate_at_discount"),
                                 ("config", "held_pair_win_prob"),
                                 ("dashboard", "_kelly_fraction"),
                                 # A model replay's calibration: the forecast
                                 # each trade was sized at, from its own k
                                 ("dashboard", "_spread_observations"),
                                 ("strategy", "_kelly_p_at")]
        # The scores' forecast is handed only a calibration observation's
        # mid spread, never a price
        tree = ast.parse(inspect.getsource(backtester))
        handed = [ast.unparse(c.args[0]) for c in _calls_to(tree, "_in_between_forecast")]
        assert handed == ["o.implied"]
        # Every mid spread is worked out from the earlier market's YES ask and
        # NO ask, then the later market's, in the helper's order. The spread
        # is (pB + nA - pA - nB) / 2, so swapping pB with nA (or pA with nB)
        # keeps its value and no value test can see it; this pins the order
        assert quotes == {
            ("scanner", "_enrich_pair"): [["yes_ask_a", "no_ask_a", "ref_yes",
                                           "no_levels[0][0]"]],
            ("backtester", "_candidate_pair"): [["c['pA']", "c['nA']", "c['pB']", "c['nB']"]],
            ("config", "held_pair_win_prob"): [["yes_ask_a", "no_ask_a", "yes_ask_b",
                                                 "no_ask_b"]],
            # The same four asks choose a held pair's k (per-category k reads
            # it in the band of their mid spread)
            ("config", "held_pair_kelly_prob"): [["yes_ask_a", "no_ask_a", "yes_ask_b",
                                                   "no_ask_b"]],
            # Model mode's 2-cent test works out each side's mid spread from
            # its own four asks, in the same order (quote_drift, which
            # quotes_held tests against the 2 cents)
            ("config", "quote_drift"): [["yes_a", "no_a", "yes_b", "no_b"]],
            # A live Kelly trim's line names the k it read, in the band of the
            # mid spread of the four asks it hands held_pair_kelly_prob (each
            # 1 minus the other side's best bid), in the same order
            ("seller", "_trim_one"): [["1.0 - no_bid_a", "1.0 - yes_bid_a", "1.0 - no_bid_b",
                                       "1.0 - yes_bid_b"]],
            ("backtester", "_simulate_at_discount"): [["pA", "nA", "pB", "nB"]],
            # The Models tab scores the saved settings' forecast at each
            # scored hour's four asks as the pair database holds them (the
            # NO asks as the candles store them, as the Kelly gate reads them)
            ("backtester", "_saved_forecasts"): [["yes_a", "no_a", "yes_b", "no_b"]],
            ("backtester", "_calibration_observation"): [["entry['pA']", "entry['nA']",
                                                           "entry['pB']", "entry['nB']"]],
            ("dashboard", "_kelly_fraction"): [["pA", "nA", "pB", "nB"]],
            ("dashboard", "_entry_mid_spread"): [["t.entry_pA", "t.entry_nA", "t.entry_pB",
                                                  "t.entry_nB"]],
            # A model replay's calibration reads the same four asks
            ("dashboard", "_spread_observations"): [["t.entry_pA", "t.entry_nA", "t.entry_pB",
                                                     "t.entry_nB"]],
            # The pair database's mid spread, at each hour and one window
            # earlier, on the real YES bids (a NO ask of 1 minus each) ...
            ("pair_features", "_pair_spreads"): [["qa.yes_ask", "1.0 - qa.yes_bid",
                                                  "qb.yes_ask", "1.0 - qb.yes_bid"]],
            # ... and its gate_mid_spread on the NO asks as the candles store
            # them, as the backtest's Kelly gate reads them
            ("pair_features", "snapshot_columns"): [["qa.yes_ask", "qa.no_ask", "qb.yes_ask",
                                                     "qb.no_ask"]],
        }

    def test_ast_compute_trade_prices_through_kelly_helper(self):
        # compute_trade must reach the model through the same helper, never
        # reimplement 1 - k * the mid spread on its own. The chain runs
        # through _evaluate_size, which is where every gate lives, and
        # _solve_marginal_size, which searches over it.
        assert _function_calls(strategy, "_evaluate_size", "_kelly_p_at")
        assert _function_calls(strategy, "_solve_marginal_size", "_evaluate_size")
        assert _function_calls(strategy, "compute_trade", "_evaluate_size")
        assert _function_calls(strategy, "compute_trade", "_solve_marginal_size")

    def test_ast_each_pair_is_sized_at_its_own_k(self):
        # compute_trade -> pair_k -> config.pair_interval_discount, the one
        # rule for a pair's k (the run's k, or with per-category k on, the k
        # the run's table gives the pair): read once per pair and handed to
        # every size checked and to the spec (_pair_k_problems)
        assert _function_calls(strategy, "compute_trade", "pair_k")
        assert _function_calls(strategy, "_kelly_p", "pair_k")
        assert _function_calls(strategy, "pair_k", "pair_interval_discount")
        assert strategy.pair_interval_discount is config.pair_interval_discount
        assert _pair_k_problems(inspect.getsource(strategy)) == []
        # strategy.py never reads the run's k (settings.interval_discount)
        # itself: only the rule does, and only while per-category k is off
        tree = ast.parse(inspect.getsource(strategy))
        assert not [ast.unparse(n) for n in ast.walk(tree) if isinstance(n, ast.Attribute)
                    and n.attr == "interval_discount" and ast.unparse(n.value) == "settings"]

    def test_ast_every_reader_of_a_k_names_the_pair_s_days(self):
        # The rule for a pair's k, and the two functions that read it for a
        # trim and for a log line, take the days between the pair's deadlines
        # with no default, so a caller that forgets them is an error. This
        # checks what each caller in the bot names, so none can pass None
        # where the days are known
        expected = {
            ("strategy", "pair_k"): ["known_gap_days(pair)"],
            ("strategy", "_no_k_text"): ["known_gap_days(pair)"],
            ("strategy", "_log_no_size"): ["known_gap_days(pair)"],
            ("strategy", "_priced_at_text"): ["known_gap_days(pair)"],
            ("seller", "_trim_one"): ["gap_days", "gap_days"],
            # A lone later leg's own days, which only K by days reads: None
            # where a live run could not count them either
            ("backtester", "_kelly_trim"): [_TRIM_DAYS],
            ("backtester", "_simulate_at_discount"): ["entry['gap_days']"],
            ("backtester", "_category_k_results"): ["o.gap_days"],
            ("backtester", "_k_by_days_results"): ["o.gap_days"],
            ("backtester", "_saved_forecasts"): ["days", "days", "days"],
            ("config", "held_pair_kelly_prob"): ["gap_days"],
            # The k before and after a change, once for each group of days
            ("config", "_k_cell_rises"): ["gap_days", "gap_days"],
            # A model's chance, which reads no days
            ("main", "_log_model_scores"): ["None"],
        }
        readers = ("pair_interval_discount", "held_pair_kelly_prob", "pair_k_text")
        found: dict = {}
        for path in sorted(Path(config.__file__).parent.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for func in tree.body:
                calls = [n for n in ast.walk(func) if isinstance(n, ast.Call)
                         and (n.func.attr if isinstance(n.func, ast.Attribute)
                              else getattr(n.func, "id", None)) in readers]
                for call in sorted(calls, key=lambda n: (n.lineno, n.col_offset)):
                    named = [ast.unparse(kw.value) for kw in call.keywords
                             if kw.arg == "gap_days"]
                    found.setdefault((path.stem, func.name), []).extend(named or ["missing"])
        assert found == expected
        for reader in readers:
            spec = inspect.signature(getattr(config, reader)).parameters["gap_days"]
            assert spec.kind is spec.KEYWORD_ONLY and spec.default is spec.empty

    def test_ast_the_own_k_check_catches_its_mutants(self):
        # The check above, run on changed copies of strategy.py: each change
        # sizes some pair, or prices some spec, at a k other than its own
        source = inspect.getsource(strategy)
        forecast = ("    p = _kelly_p_at(pair, k)\n    if p is None:\n"
                    "        # A time-series pair with no mid spread has nothing to forecast on\n")
        spec_k = "        interval_discount=k,\n"
        read = "    k = pair_k(pair, settings)\n    if k is None:\n"
        rule = ('    return pair_interval_discount(settings, getattr(pair, "category", None),\n'
                '                                  pair_mid_spread(pair), '
                'model_p=getattr(pair, "model_p", None),\n'
                '                                  gap_days=known_gap_days(pair))\n')
        step = ("        sized = _evaluate_size(pair, levels, mid, portfolio_value_cents, "
                "settings,\n                               k=k, cash_cents=cash_cents)\n")
        check = "settings, k=k, cash_cents=cash_cents),"
        signature = "    *, k: float, cash_cents: int | None,\n) -> bool:\n"
        refusal = "    refusal: dict = {}\n"
        kelly_p = ("    k = pair_k(pair, settings)\n"
                   "    return None if k is None else _kelly_p_at(pair, k)\n")
        search_signature = ("    pair: CandidatePair, levels: tuple, lo: int, hi: int, "
                            "portfolio_value_cents: int,\n"
                            "    settings: LiveSettings, *, k: float, cash_cents: int | None = None,\n")
        searches = ("        return _halving_search(pair, levels, 1, pair.max_contracts, "
                    "portfolio_value_cents,\n                               settings, k=k, "
                    "cash_cents=cash_cents)\n")
        for text, count in ((forecast, 1), (spec_k, 1), (read, 1), (rule, 1), (step, 1),
                            (check, 2), (signature, 1), (refusal, 1), (kelly_p, 1),
                            (search_signature, 1), (searches, 1)):
            assert source.count(text) == count, text
        run_k = "settings.interval_discount"
        mutants = {
            "the run's k in the forecast": source.replace(
                forecast, forecast.replace("(pair, k)", f"(pair, {run_k})")),
            "the run's k on the spec": source.replace(
                spec_k, f"        interval_discount={run_k},\n"),
            "the run's k read by name": source.replace(
                spec_k, '        interval_discount=getattr(settings, "interval_discount"),\n'),
            "k read from the settings": source.replace(
                read, read.replace("pair_k(pair, settings)", run_k)),
            "a rule that ignores the table": source.replace(rule, f"    return {run_k}\n"),
            "a rule read at no category": source.replace(
                rule, rule.replace('getattr(pair, "category", None)', "None")),
            "a rule read at no model score": source.replace(
                rule, rule.replace('model_p=getattr(pair, "model_p", None)', "model_p=None")),
            "a rule read with no model score at all": source.replace(
                rule, rule.replace(', model_p=getattr(pair, "model_p", None)', "")),
            "a rule read at no days": source.replace(
                rule, rule.replace("gap_days=known_gap_days(pair)", "gap_days=None")),
            "a size checked at the run's k": source.replace(
                step, step.replace("k=k,", f"k={run_k},")),
            "the refusal check at the run's k": source.replace(
                check, f"settings, k={run_k}, cash_cents=cash_cents),", 1),
            "a k with a default": source.replace(
                signature, signature.replace("k: float,", "k: float = 0.75,")),
            "k bound again": source.replace(refusal, "    k = min(k, 0.75)\n" + refusal),
            "_kelly_p at the run's k": source.replace(
                kelly_p, kelly_p.replace("pair_k(pair, settings)", run_k)),
            "a search with a default k": source.replace(
                search_signature, search_signature.replace("k: float,", "k: float = 0.75,")),
            "a search at the run's k": source.replace(
                searches, searches.replace("k=k,", f"k={run_k},")),
            "a search at a fixed k": source.replace(
                searches, searches.replace("k=k,", "k=0.75,")),
        }
        for name, mutant in mutants.items():
            assert mutant != source, name
            assert _pair_k_problems(mutant), name

    def test_ast_dashboard_kelly_fraction_calls_helper(self):
        assert _function_calls(dashboard, "_kelly_fraction", "time_series_profit_prob")

    def test_ast_backtester_prices_through_helper(self):
        # Pass 1's k-dependent scoring moved into _simulate_at_discount when the
        # calibration sweep landed. The invariant is unchanged — the backtester
        # must price time-series through the shared config helper and never
        # reimplement the formula — so it is pinned as a two-link chain.
        assert _function_calls(backtester, "_simulate_at_discount", "time_series_profit_prob")
        assert _function_calls(backtester, "run_backtest", "_simulate_at_discount")
        # ... at the pair's own k on that Monday: the rule live sizing reads
        # (config.pair_interval_discount), at that Monday's settings and the
        # Kalshi category the record was filed under once, by the filing rule
        func = _def_named(inspect.getsource(backtester), "_simulate_at_discount")
        [priced] = _calls_to(func, "time_series_profit_prob")
        assert [ast.unparse(arg) for arg in priced.args] == ["spread"]
        assert [(kw.arg, ast.unparse(kw.value)) for kw in priced.keywords] == [("k", "pair_k")]
        assert backtester.pair_interval_discount is config.pair_interval_discount

        def bound(name: str) -> list[str]:
            """What every assignment of `name` in the simulation assigns."""
            return [ast.unparse(node.value) for node in ast.walk(func)
                    if isinstance(node, ast.Assign)
                    and [ast.unparse(target) for target in node.targets] == [name]]

        assert bound("pair_k") == [
            "None if monday_settings is None else pair_interval_discount(monday_settings, "
            "kalshi_category, spread, model_p=model_p, gap_days=entry['gap_days'])"]
        assert bound("monday_settings") == ["settings_on(entry_date)"]
        # ... and in a model replay at the model's forecast for the pair that
        # day, read through the replay's one lookup (None with no model)
        assert bound("model_p") == [
            "None if model is None else forecast_on('a day priced', mA['ticker'], "
            "mB['ticker'], entry_date)"]
        assert bound("kalshi_category") == ["_record_category(entry, series_categories)"]
        assert _function_calls(backtester, "_record_category", "listed_category")

    def test_ast_both_finders_group_through_the_shared_key_helper(self):
        # DR-01: the live scanner and the backtester must derive the
        # time-series group key from ONE definition. They previously each
        # called normalize_title on their own combined title, so the backtester
        # reproduced the strike-blind key exactly and could never have
        # surfaced the defect on settled history.
        assert _function_calls(scanner, "find_time_series_pairs", "time_series_group_key")
        # SS-1 moved the backtester's call into _ts_group_key, its one
        # definition of the key, so the pin is a two-link chain — and it now
        # also covers _index_eligible_keys, which decides from the SAME key
        # helper which records are materialized for grouping at all. A key
        # computed differently there would silently drop records the grouping
        # needs, so the pass-1 key is pinned beside the grouping.
        assert _function_calls(backtester, "_ts_group_key", "time_series_group_key")
        assert _function_calls(backtester, "_group_by_normalized_title", "_ts_group_key")
        assert _function_calls(backtester, "_index_eligible_keys", "_ts_group_key")

    def test_ast_both_finders_apply_the_one_series_rule(self):
        # DR-02/DR-54: identical wording across two events of ONE series is two
        # instances of a recurring fixture, never one question at two
        # deadlines. The live time-series finder must reach scanner._same_series
        # and _identical_wording, and the backtester's _extract_pairs its
        # dict-world mirror of the same conjunct.
        assert _function_calls(scanner, "find_time_series_pairs", "_same_series")
        assert _function_calls(scanner, "find_time_series_pairs", "_identical_wording")
        assert _function_calls(backtester, "_extract_pairs", "_same_series_dicts")
        assert _function_calls(backtester, "_extract_pairs", "_identical_wording_dicts")
        # SW-03: two events of one series sharing an event title (once dates
        # are stripped) are two instances of one recurring fixture too, each
        # with its own window. Both finders reach the event-title test, and
        # both field reads go through scanner.same_event_title, its one
        # definition, so the two paths cannot disagree about which titles
        # match.
        assert _function_calls(scanner, "find_time_series_pairs", "_same_event_title")
        assert _function_calls(backtester, "_extract_pairs", "_same_event_title_dicts")
        assert _function_calls(scanner, "_same_event_title", "same_event_title")
        assert _function_calls(backtester, "_same_event_title_dicts", "same_event_title")

    def test_ast_both_finders_apply_the_cumulative_deadline_rule(self):
        # The time-series bet is only coherent between two CUMULATIVE-deadline
        # markets ("by <date>"), whose probabilities nest. Kalshi also lists
        # SNAPSHOT markets ("price ON <date>"), which do not nest at all, and
        # normalize_title strips a dated snapshot title just as readily as a
        # dated deadline one — so such a family lands in ONE group on BOTH
        # paths. Gating only the live finder would leave the backtester
        # replaying the defect instead of detecting it, exactly as it
        # reproduced DR-01 before the shared group key landed.
        assert _function_calls(scanner, "find_time_series_pairs", "cumulative_deadline_pair")
        assert _function_calls(backtester, "_extract_pairs", "cumulative_deadline_pair")

    def test_ast_the_deadline_classifier_has_one_definition(self):
        # Only the FIELD EXTRACTION differs between the two paths (attributes
        # live, dict keys in the backtest); the classification itself is one
        # function, so the two can never disagree about which pairs are
        # eligible. Same shape as the series-prefix pin below.
        assert _function_calls(scanner, "_market_deadline_profile", "deadline_profile")
        assert _function_calls(backtester, "_deadline_profile_dict", "deadline_profile")
        # DR-69: the field walk is _deciding_field, and BOTH the verdict
        # (deadline_phrasing) and the verdict-plus-spans (deadline_profile)
        # read it, so the spans can never come from a different field than
        # the verdict. A second copy of the walk in either would re-open
        # exactly that divergence.
        assert _function_calls(scanner, "deadline_profile", "_deciding_field")
        assert _function_calls(scanner, "deadline_phrasing", "_deciding_field")
        # The pair database's two filters read a market's wording through
        # the pair finder's own field extraction, so the exact test agrees
        # with the pair finder and the download filter drops only a market
        # the pair finder would refuse
        assert _function_calls(backtester, "_could_ever_pair", "_deadline_profile_dict")
        assert _function_calls(backtester, "_could_pair_exactly", "_deadline_profile_dict")

    def test_ast_cumulative_deadline_pair_is_defined_through_refusal(self):
        # DR-72: cumulative_deadline_pair() is `deadline_pair_refusal(...) is
        # None`, so the boolean verdict and the refusal REASON both finders
        # log can never disagree — there is exactly one place the rule lives.
        assert _function_calls(scanner, "cumulative_deadline_pair", "deadline_pair_refusal")

    def test_ast_both_finders_name_the_refusal_reason(self):
        # Both finders keep deciding through cumulative_deadline_pair (the
        # pin above is unchanged); on refusal they ALSO call
        # deadline_pair_refusal directly to choose which of the three DR-72
        # skip counters to increment, rather than re-deriving the reason from
        # the profiles themselves or comparing string literals.
        assert _function_calls(scanner, "find_time_series_pairs", "deadline_pair_refusal")
        assert _function_calls(backtester, "_extract_pairs", "deadline_pair_refusal")

    def test_ast_both_finders_apply_the_same_event_ladder_rule(self):
        # DR-73: a same-event deadline ladder is ordered and tiered on its two
        # STATED deadlines, so BOTH paths must reach BOTH halves of that
        # arithmetic — stated_deadline (wording -> calendar day) and
        # same_event_ladder (two days -> leg order and gap). Re-deriving
        # either is how the two paths drifted apart before (DR-01), and
        # close_time cannot answer either question for a ladder whose rungs
        # settle at one instant.
        #
        # Both-paths for the same reason the wording and one-series rules are
        # (see the two pins above): a ladder-enabled LIVE run measured by a
        # backtest that still refused every same-event pair would be measuring
        # a different strategy. _extract_pairs reaches stated_deadline through
        # _stated_deadline_dict, its dict-world field extraction, exactly as
        # it reaches deadline_profile through _deadline_profile_dict.
        assert _function_calls(scanner, "find_time_series_pairs", "stated_deadline")
        assert _function_calls(scanner, "find_time_series_pairs", "same_event_ladder")
        # BOTH of _extract_pairs' reads are pinned, and the second is the
        # load-bearing one: the bare stated_deadline call in that function is
        # the CROSS-CHECK-DISARMED reading (three empty field arguments) that
        # only splits the undated/conflict counters, so asserting it alone
        # leaves green a tree whose ladder rule sources its actual date from
        # somewhere other than the dict-world, cross-checking extractor —
        # exactly the live/backtest drift this pin is named for. The
        # _find_entry half below already asserts _stated_deadline_dict by name.
        assert _function_calls(backtester, "_extract_pairs", "stated_deadline")
        assert _function_calls(backtester, "_extract_pairs", "_stated_deadline_dict")
        assert _function_calls(backtester, "_extract_pairs", "same_event_ladder")
        assert _function_calls(backtester, "_stated_deadline_dict", "stated_deadline")
        # _find_entry orders and gaps the pair it replays on the same helper,
        # so the entry the backtest books cannot disagree with the pair
        # _extract_pairs formed.
        assert _function_calls(backtester, "_find_entry", "same_event_ladder")
        assert _function_calls(backtester, "_find_entry", "_stated_deadline_dict")
        # The pair database's contracts carry the deadline the same reader
        # reads (backtester._potential_leg, which potential_pairs builds
        # every contract with), over the same profile
        assert _function_calls(backtester, "_potential_leg", "_stated_deadline_dict")
        assert _function_calls(backtester, "_potential_leg", "_deadline_profile_dict")
        assert _function_calls(backtester, "potential_pairs", "_potential_leg")
        # The pair database orders a pair's two contracts through the same
        # helper (pair_features.stated_order only reshapes its answer, and
        # pair_columns checks a pair's order with it), so a stored pair's A
        # and B are the ones the bot would trade. Its writer orders every
        # potential pair with stated_order, never by its own comparison
        assert _function_calls(pair_features, "stated_order", "same_event_ladder")
        assert _function_calls(pair_features, "pair_columns", "stated_order")
        assert _function_calls(pair_db, "_ordered_pairs", "stated_order")
        assert _function_calls(pair_db, "write_pair_data", "_ordered_pairs")
        # Live model scoring checks that a pair's A is the earlier stated
        # deadline through the same helper, reading each market's deadline
        # with the live finder's own reader (scanner._stated over the
        # market's deadline profile), before it builds the pair's row
        assert _function_calls(model_live, "_checked_pair", "stated_order")
        assert _function_calls(model_live, "_checked_pair", "_stated_deadline")
        assert _function_calls(model_live, "_stated_deadline", "_stated")
        assert _function_calls(model_live, "_stated_deadline", "_market_deadline_profile")
        assert _function_calls(model_live, "build_row", "_checked_pair")
        # Every reader of the shared order, anywhere in the package: the two
        # finders and the entry step, the cross-event check, the held-pair
        # reader and the pair database. A new reader is added here on purpose
        import pkgutil

        import kalshi_betting
        readers = set()
        for name in sorted(m.name for m in pkgutil.iter_modules(kalshi_betting.__path__)):
            module = importlib.import_module(f"kalshi_betting.{name}")
            for node in ast.walk(ast.parse(inspect.getsource(module))):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _calls_to(
                        node, "same_event_ladder"):
                    readers.add((name, node.name))
        assert readers == {("scanner", "find_time_series_pairs"),
                           ("scanner", "cross_event_deadline_check"),
                           ("scanner", "held_pair_kind"),
                           ("backtester", "_extract_pairs"),
                           ("backtester", "_find_entry"),
                           ("pair_features", "stated_order")}

    def test_ast_every_finder_checks_cross_event_stated_deadlines_one_way(self):
        # SW-09: a cross-event pair is checked against the deadlines its
        # wording states by ONE function, cross_event_deadline_check, which
        # the live finder, the backtest's sweep and its entry search each
        # call, keep the answer of and compare it with the outcome
        # constants. This proves the call is there and read, with the close
        # order each is meant to hand in; it cannot prove the caller acts on
        # the answer correctly, which the finder and backtest tests check
        outcomes = {"STATED_DEADLINE_UNREAD", "REFUSED_STATED_SAME_DAY",
                    "REFUSED_STATED_GAP", "REFUSED_STATED_ORDER"}
        # The close order each caller must hand in: a real one live and in
        # _find_entry, and None in _extract_pairs, whose sweep sorts on
        # realized close dates
        callers = ((scanner, "find_time_series_pairs", False),
                   (backtester, "_extract_pairs", True),
                   (backtester, "_find_entry", False))
        for module, func, order_is_none in callers:
            tree = ast.parse(inspect.getsource(module))
            [node] = [n for n in ast.walk(tree)
                      if isinstance(n, ast.FunctionDef) and n.name == func]
            calls = _calls_to(node, "cross_event_deadline_check")
            assert len(calls) == 1, func
            [call] = calls
            # The answer is kept in a name ...
            [kept] = [a for a in ast.walk(node)
                      if isinstance(a, ast.Assign) and a.value is call]
            [target] = kept.targets
            assert isinstance(target, ast.Name), func
            # ... that the function compares with an outcome constant, so a
            # call whose answer is thrown away fails here
            compared = [c for c in ast.walk(node) if isinstance(c, ast.Compare)
                        and any(isinstance(x, ast.Name) and x.id == target.id
                                for x in (c.left, *c.comparators))
                        and any((x.id if isinstance(x, ast.Name)
                                 else getattr(x, "attr", None)) in outcomes
                                for x in (c.left, *c.comparators))]
            assert compared, func
            # The close order: the third positional argument (or the keyword)
            if len(call.args) >= 3:
                order = call.args[2]
            else:
                [order] = [k.value for k in call.keywords if k.arg == "a_closes_first"]
            is_none = isinstance(order, ast.Constant) and order.value is None
            assert is_none is order_is_none, func
            # None of the three orders or caps stated days itself: each calls
            # same_event_ladder once, in its same-event ladder code, so a
            # second call (a cross-event branch doing the arithmetic by hand
            # through it) fails here. Arithmetic written without
            # same_event_ladder is not caught; the finder and backtest tests
            # catch what it would let through
            assert len(_calls_to(node, "same_event_ladder")) == 1, func
        # It reads the stated order and gap through same_event_ladder, the
        # one definition of that arithmetic
        assert _function_calls(scanner, "cross_event_deadline_check", "same_event_ladder")
        # Defined once, in scanner, and its outcomes compared through the
        # constants: no module spells an outcome's string itself
        import pkgutil

        import kalshi_betting
        values = {scanner.STATED_DEADLINE_UNREAD, scanner.REFUSED_STATED_SAME_DAY,
                  scanner.REFUSED_STATED_GAP, scanner.REFUSED_STATED_ORDER}
        for name in sorted(m.name for m in pkgutil.iter_modules(kalshi_betting.__path__)):
            module = importlib.import_module(f"kalshi_betting.{name}")
            tree = ast.parse(inspect.getsource(module))
            defs = [n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]
            assert defs.count("cross_event_deadline_check") == (name == "scanner"), name
            spelled = [n.value for n in ast.walk(tree)
                       if isinstance(n, ast.Constant) and n.value in values]
            # scanner assigns each constant once; nothing else spells one
            assert len(spelled) == (len(values) if name == "scanner" else 0), name

    def test_ast_pair_ceiling_reads_the_pair_gap(self):
        # DR-73: everything downstream of pair formation reads the gap through
        # pair_gap_days, which returns the STATED gap for a ladder and the
        # close_time gap for everything else. _pair_max_sum calling
        # deadline_gap_days itself would silently re-tier a ladder whose rungs
        # share a close_time — from the 30% tier to the 15% one.
        assert _function_calls(scanner, "_pair_max_sum", "pair_gap_days")
        assert not _function_calls(scanner, "_pair_max_sum", "deadline_gap_days")
        assert _function_calls(scanner, "_enrich_pair", "pair_gap_days")
        assert not _function_calls(scanner, "_enrich_pair", "deadline_gap_days")
        # validate_pair_price's ceiling test too: a wider close_time gap could raise
        # the floor, and its BELOW_FLOOR answer would let an over-ceiling spread pass
        assert _function_calls(scanner, "validate_pair_price", "pair_gap_days")
        assert not _function_calls(scanner, "validate_pair_price", "deadline_gap_days")

    def test_ast_enrichment_prices_each_pair_through_enrich_pair(self):
        # The live wrapper fetches the books and hands each pair to
        # _enrich_pair, the one step that prices a pair off its books, so the
        # wrapper prices nothing itself
        assert _function_calls(scanner, "enrich_with_orderbook_prices", "_enrich_pair")
        for helper in ("_leg_ask_levels", "_pair_orderbooks", "prefix_fill_prices",
                       "_no_leg_yes_asks", "_pair_max_sum", "_levels_with_edge_after_fee",
                       "max_affordable_pairs", "time_series_spread_refusal"):
            assert _function_calls(scanner, "_enrich_pair", helper), helper
            assert not _function_calls(scanner, "enrich_with_orderbook_prices", helper), helper
        # ... handing it the run's settings and cash by their bare names
        for keyword, name in (("settings", "settings"), ("cash_cents", "cash_cents")):
            [value] = _keyword_values(scanner, "enrich_with_orderbook_prices", "_enrich_pair",
                                      keyword)
            assert isinstance(value, ast.Name) and value.id == name, keyword
        # _enrich_pair requires settings, keyword-only, so it never reads config's
        [node] = [n for n in ast.walk(ast.parse(inspect.getsource(scanner)))
                  if isinstance(n, ast.FunctionDef) and n.name == "_enrich_pair"]
        kwonly = [a.arg for a in node.args.kwonlyargs]
        assert "settings" in kwonly
        assert node.args.kw_defaults[kwonly.index("settings")] is None

    def test_ast_every_trade_is_sized_to_what_its_unwind_could_close(self):
        # DR-80: the sizer and the last check before the orders both count the
        # unwind's sellers through the one definition, scanner.unwind_reach
        assert _function_calls(strategy, "_evaluate_size", "unwind_reach")
        assert _function_calls(scanner, "validate_pair_price", "unwind_reach")
        # Enrichment hands the sizer those sellers: its final copy of the pair
        # carries them by name
        values = _keyword_values(scanner, "_enrich_pair", "dc_replace", "unwind_levels")
        assert any(isinstance(v, ast.Name) and v.id == "unwind_levels" for v in values)
        # Each reads the later market's YES asks once (so the book reader's
        # drop WARNING is never doubled), and nothing else reads them
        tree = ast.parse(inspect.getsource(scanner))
        readers: dict[str, int] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                calls = sum(1 for sub in ast.walk(node) if isinstance(sub, ast.Call)
                            and isinstance(sub.func, ast.Name)
                            and sub.func.id == "_no_leg_yes_asks")
                if calls:
                    readers[node.name] = calls
        assert readers == {"_enrich_pair": 1, "validate_pair_price": 1}
        # The unwind order itself bids at the top of the market's grid, the one
        # definition in scanner, and reads no loss cap: the cap bounds the
        # size only, so trader keeps no wrapper of its own around it
        assert _function_calls(trader, "_build_rollback_order_v2", "_v2_top_of_grid_price")
        assert trader._v2_top_of_grid_price is scanner.v2_top_of_grid_price
        for gone in ("_v2_rollback_price", "_rollback_floor_cents"):
            assert not hasattr(trader, gone), gone
        for cap_reader in ("unwind_loss_cap_price", "rollback_floor_cents"):
            assert cap_reader not in inspect.getsource(trader), cap_reader

    def test_ast_the_unwind_loss_cap_arithmetic_has_one_home(self):
        # ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT enters arithmetic in one place
        # only, scanner.rollback_floor_cents, so the size bound and the
        # pre-execution check can never disagree on it
        sites = []
        for module in (backtester, config, dashboard, historical, main, scanner, seller,
                       strategy, trader):
            tree = ast.parse(inspect.getsource(module))
            for func in ast.walk(tree):
                if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for node in ast.walk(func):
                    if isinstance(node, ast.BinOp) and any(
                            (isinstance(side, ast.Name)
                             and side.id == "ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT")
                            or (isinstance(side, ast.Attribute)
                                and side.attr == "ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT")
                            for side in (node.left, node.right)):
                        sites.append((module.__name__, func.name))
        assert set(sites) == {("kalshi_betting.scanner", "rollback_floor_cents")}

    def test_ast_the_series_prefix_has_one_definition(self):
        # The backtester must not re-split the event ticker itself: the mirror
        # helpers call scanner.event_series, so live and backtest can never
        # disagree about what a series is.
        assert _function_calls(backtester, "_same_series_dicts", "event_series")
        assert _function_calls(scanner, "_same_series", "event_series")

    def test_ast_the_close_gap_has_one_definition_and_one_reader(self):
        # closes_apart is the one definition of the close-time test, and
        # held_pair_kind, through its attribute reader _closes_apart, its one
        # reader: two held markets on two events, a stated deadline unread,
        # that close within the bound are not read as a time-series pair
        tree = ast.parse(inspect.getsource(scanner))
        defs = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]
        for callee, reader in (("closes_apart", "_closes_apart"),
                               ("_closes_apart", "held_pair_kind")):
            # One call in the whole module, inside its one reader
            assert len(_calls_to(tree, callee)) == 1, callee
            assert [d.name for d in defs if _calls_to(d, callee)] == [reader], callee
        # ... and no other module calls either (the backtest finds no
        # same-title pairs, pinned by test_ast_the_backtest_looks_for_time_series_pairs_only)
        import pkgutil

        import kalshi_betting
        for name in sorted(m.name for m in pkgutil.iter_modules(kalshi_betting.__path__)):
            if name == "scanner":
                continue
            module = importlib.import_module(f"kalshi_betting.{name}")
            for node in ast.walk(ast.parse(inspect.getsource(module))):
                if isinstance(node, ast.Call):
                    fn = node.func
                    called = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", None)
                    assert called not in ("closes_apart", "_closes_apart"), name

    def test_ast_the_same_title_search_and_its_sport_check_are_gone(self):
        # No code looks for same-title pairs: scanner defines neither the
        # search nor its close-gap bound text nor its sport and competition
        # check, a market carries no series labels, main files no market by
        # them, and nothing reads an event's competition
        for gone in ("find_same_title_pairs", "close_gap_bound_text", "labels_differ",
                     "competitions_differ", "_labels_differ", "_competitions_differ",
                     "_is_label_pair"):
            assert not hasattr(scanner, gone), gone
        assert "_series_labels" not in {f.name for f in dataclasses.fields(scanner.ApiMarket)}
        assert not hasattr(main, "_attach_series_labels")
        # held_pair_kind (which live trimming reads) never names the
        # same-title type, so it can only answer time-series: it gives two
        # identically worded markets no kind at all, so a held same-title
        # pair is never trimmed
        [kind] = [node for node in ast.walk(ast.parse(inspect.getsource(scanner)))
                  if isinstance(node, ast.FunctionDef) and node.name == "held_pair_kind"]
        assert not any(isinstance(node, ast.Constant) and node.value == "same_title"
                       for node in ast.walk(kind))
        assert _function_calls(scanner, "held_pair_kind", "_identical_wording")
        # Nothing reads an event's competition: scanner has no reader for it,
        # a market carries none, and the market builder takes none (the event
        # title is its only argument after the market reply, the fee override
        # its only keyword)
        assert not hasattr(scanner, "event_competition")
        assert "_event_competition" not in {
            f.name for f in dataclasses.fields(scanner.ApiMarket)}
        assert [(p.name, p.kind) for p in
                inspect.signature(scanner._market_from_dict).parameters.values()] == [
            ("m", inspect.Parameter.POSITIONAL_OR_KEYWORD),
            ("event_title", inspect.Parameter.POSITIONAL_OR_KEYWORD),
            ("event_fee_override", inspect.Parameter.KEYWORD_ONLY)]

    def test_ast_both_run_modes_set_every_fee_multiplier_before_they_pair(self):
        # Every market's fee multiplier is set once per run, through the one
        # rule for a listed multiplier (scanner.listed_fee_multiplier), right
        # after the /series listing read (whose refresh writes the cache file
        # the multipliers are read from), before the finder, and in
        # production before the sale block too, since every sale's fee reads
        # it (scanner.market_fee_multiplier)
        assert _function_calls(main, "_attach_fee_multipliers", "listed_fee_multiplier")
        tree = ast.parse(inspect.getsource(main))
        for mode, before in (("_run_prod", ("plan_sales", "plan_trims",
                                            "find_time_series_pairs",
                                            "_filter_by_category")),
                             ("_run_dev", ("find_time_series_pairs", "_filter_by_category"))):
            func = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                        and node.name == mode)
            [read] = _calls_to(func, "load_series_categories")
            if mode == "_run_prod":
                # The run's own client, so the listing is fetched again
                assert ast.unparse(read) == "load_series_categories(client)"
            [fees] = _calls_to(func, "load_series_fee_multipliers")
            [attach] = _calls_to(func, "_attach_fee_multipliers")
            # The run's markets, and the multipliers just read, handed to the attach
            assert [ast.unparse(arg) for arg in attach.args] == ["markets"], mode
            assert [(k.arg, ast.unparse(k.value)) for k in attach.keywords] == [
                ("fee_multipliers", "fee_multipliers")], mode
            assert read.lineno < fees.lineno < attach.lineno, mode
            for callee in before:
                calls = _calls_to(func, callee)
                assert calls, (mode, callee)
                assert all(attach.lineno < call.lineno for call in calls), (mode, callee)
            # The filter is handed that same listing, never reads its own
            [category_filter] = _calls_to(func, "_filter_by_category")
            assert [ast.unparse(k.value) for k in category_filter.keywords
                    if k.arg == "series_categories"] == ["series_categories"], mode
            # ... and so is the step that files each pair under its category
            # for per-category k: once, on the pairs the filter kept and the
            # run's own settings, before enrichment prices them (each priced
            # copy keeps the category its k is read by)
            [filed] = _calls_to(func, "_with_categories")
            assert [ast.unparse(arg) for arg in filed.args] == [
                "candidate_pairs", "settings", "series_categories"], mode
            assert not filed.keywords, mode
            [enriched] = _calls_to(func, "enrich_with_orderbook_prices")
            assert category_filter.lineno < filed.lineno < enriched.lineno, mode
            for step in (category_filter, filed):
                [assigned] = [n for n in ast.walk(func) if isinstance(n, ast.Assign)
                              and n.value is step]
                assert [ast.unparse(t) for t in assigned.targets] == ["candidate_pairs"], mode
            assert ast.unparse(enriched.args[1]) == "candidate_pairs", mode
        # Dev reads the cached copy only: the sandbox key never signs a
        # production request
        dev = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                   and node.name == "_run_dev")
        [dev_read] = _calls_to(dev, "load_series_categories")
        assert ast.unparse(dev_read) == "load_series_categories(None)"
        # The filing rule is historical.listed_category, the one rule a Kelly
        # trim files a held pair by too
        assert main.listed_category is historical.listed_category
        assert _function_calls(main, "_with_categories", "listed_category")
        assert _function_calls(seller, "_trim_one", "listed_category")

    def test_ast_the_scheduled_close_has_one_reader_and_its_readers_are_listed(self):
        # C5: the close a live run would have read is read only through
        # backtester._maturity_close, by exactly these functions; where the
        # exchange's own timing matters the realized close is kept
        tree = ast.parse(inspect.getsource(backtester))
        functions = {node.name: node for node in ast.walk(tree)
                     if isinstance(node, ast.FunctionDef)}
        readers = {name for name, node in functions.items()
                   if name != "_maturity_close" and _calls_to(node, "_maturity_close")}
        # _buy_rule_close ("Skip if closing within") reads the scheduled
        # close only, never the realized one: see the pin below. K by days
        # reads it for the days a lone later leg has left (_lone_gap_days),
        # and, the scheduled close alone, for whether a pair's days were set
        # in advance and when its result counts
        assert readers == {"_find_entry", "_simulate_at_discount", "_apply_scheduled_closes",
                           "_buy_rule_close", "_lone_gap_days", "_close_set_ahead",
                           "_k_days_counts_on"}
        for name in ("_close_set_ahead", "_k_days_counts_on"):
            for call in _calls_to(functions[name], "_maturity_close"):
                assert "scheduled_only=True" in ast.unparse(call), name
        # ... and neither does the pair database's list, which orders a pair
        # on its stated deadlines and ends its rows at the first of the
        # recorded closes and settlements
        for name in ("_can_ever_enter", "_checkpoint_floor", "_fetch_candles_parallel",
                     "_candle_window_open", "_extract_pairs", "_attach_leg_quotes",
                     "_leg_quotes", "_prepare_candidates", "_search_settled_pairs",
                     "_candle_request", "_fill_candle_cache", "_potential_leg",
                     "potential_pairs"):
            assert not _calls_to(functions[name], "_maturity_close"), name
        # The private key is read by _maturity_close and written only by
        # _write_scheduled_close (and popped with the switch off)
        key_users = {name for name, node in functions.items()
                     if any(isinstance(n, ast.Name) and n.id == "_SCHEDULED_CLOSE_KEY"
                            for n in ast.walk(node))}
        assert key_users == {"_maturity_close", "_write_scheduled_close",
                             "_apply_scheduled_closes"}
        # _find_entry's scan window stays on the realized closes
        find = functions["_find_entry"]
        [scan_end] = [n for n in ast.walk(find) if isinstance(n, ast.Assign)
                      and any(isinstance(t, ast.Name) and t.id == "scan_end" for t in n.targets)]
        assert ast.unparse(scan_end.value) == "min(close_a, close_b) - timedelta(days=1)"
        reads = {ast.unparse(n.value) for n in ast.walk(find) if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id in ("close_a", "close_b")
                         for t in n.targets) and isinstance(n.value, ast.Call)}
        assert reads == {"_parse_iso_date(mA.get('close_time'))",
                         "_parse_iso_date(mB.get('close_time'))"}
        # The rule is the one market_details defines
        assert _function_calls(backtester, "_write_scheduled_close", "scheduled_close")
        assert _function_calls(backtester, "_prepare_candidates", "load_close_rules")
        # The rules are learned for the backtest only, after the pair search
        # both lists share
        assert not _function_calls(backtester, "_search_settled_pairs", "load_close_rules")
        assert not _function_calls(backtester, "potential_pairs", "load_close_rules")
        assert not _function_calls(backtester, "potential_pairs", "_apply_scheduled_closes")

    def test_ast_the_buy_rule_never_reads_the_recorded_close(self):
        # "Skip if closing within" judges a settled market on its scheduled
        # close where carried, else the start of the last day its wording
        # includes, and NEVER on the close Kalshi recorded (close_time): a
        # market whose event happened early closed early, so reading that
        # close would read the outcome. Neither of the two functions that
        # work the close out names "close_time", parses a time
        # (_parse_iso_*), or reads _maturity_close without scheduled_only=True
        tree = ast.parse(inspect.getsource(backtester))
        functions = {node.name: node for node in ast.walk(tree)
                     if isinstance(node, ast.FunctionDef)}
        for name in ("_buy_rule_close", "_wording_close"):
            func = functions[name]
            strings = {n.value for n in ast.walk(func)
                       if isinstance(n, ast.Constant) and isinstance(n.value, str)}
            assert "close_time" not in strings, name
            names = {n.id for n in ast.walk(func) if isinstance(n, ast.Name)} | {
                n.attr for n in ast.walk(func) if isinstance(n, ast.Attribute)}
            assert not {n for n in names if n.startswith("_parse_iso")}, name
            for call in _calls_to(func, "_maturity_close"):
                keywords = {k.arg: ast.unparse(k.value) for k in call.keywords}
                assert keywords == {"scheduled_only": "True"}, (name, keywords)
        # _buy_rule_close reads the schedule, then the wording, and nothing else
        assert len(_calls_to(functions["_buy_rule_close"], "_maturity_close")) == 1
        assert _function_calls(backtester, "_buy_rule_close", "_wording_close")
        assert not _calls_to(functions["_wording_close"], "_maturity_close")
        # The wording's day comes from the one definition the ladder rule
        # shares with the live finder (scanner.stated_deadline)
        assert _function_calls(backtester, "_wording_close", "_stated_deadline_dict")
        assert _function_calls(backtester, "_stated_deadline_dict", "stated_deadline")
        # _find_entry reads the rule's closes only through _buy_rule_close, and
        # its own other _maturity_close read is for the run log's count alone,
        # with scheduled_only=True too
        find = functions["_find_entry"]
        [buy_closes] = [n for n in ast.walk(find) if isinstance(n, ast.Assign)
                        and [ast.unparse(t) for t in n.targets] == ["buy_closes"]]
        assert [ast.unparse(c) for c in _calls_to(buy_closes, "_buy_rule_close")] == [
            "_buy_rule_close(mA)", "_buy_rule_close(mB)"]
        scheduled_only = [c for c in _calls_to(find, "_maturity_close")
                          if any(k.arg == "scheduled_only" for k in c.keywords)]
        assert [ast.unparse(c) for c in scheduled_only] == [
            "_maturity_close(m, scheduled_only=True)"]
        [counted] = [n for n in ast.walk(find) if isinstance(n, ast.Assign)
                     and [ast.unparse(t) for t in n.targets] == ["from_wording"]]
        assert _calls_to(counted, "_maturity_close") == scheduled_only

    def test_ast_the_backtest_looks_for_time_series_pairs_only(self):
        # The backtest finds no same-title pairs: its pair search
        # (_search_settled_pairs, which the pair database's list shares)
        # groups the settled markets once, on the time-series key, and
        # extracts pairs from that one grouping in one _extract_pairs call
        tree = ast.parse(inspect.getsource(backtester))
        defs = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        search = defs["_search_settled_pairs"]
        [extract] = _calls_to(search, "_extract_pairs")
        [grouping] = _calls_to(search, "_group_by_normalized_title")
        assert grouping.lineno < extract.lineno
        assert [ast.unparse(arg) for arg in extract.args] == ["ts_groups"]
        # Both pair lists go through that one search, once each, and neither
        # groups or pairs on its own
        for caller in ("_prepare_candidates", "potential_pairs"):
            assert len(_calls_to(defs[caller], "_search_settled_pairs")) == 1, caller
            assert not _calls_to(defs[caller], "_extract_pairs"), caller
            assert not _calls_to(defs[caller], "_group_by_normalized_title"), caller
        # ... and nothing in the backtester names the same-title search, its
        # close gate, its sport and competition check or the listing's
        # loader; the series_labels filing that check read the /series
        # listing through is named by two functions alone: the Models tab's
        # exclusion filter (_without_excluded), which files each replayed
        # trade as the Backtest tab's filter reads it, and the side-by-side
        # rankings' (_live_tradeable_entries), which files both markets of
        # each candidate as a live run does
        named = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                named.add(node.id)
            elif isinstance(node, ast.Attribute):
                named.add(node.attr)
            elif isinstance(node, ast.alias):
                named.add(node.name)
            elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                named.add(node.name)
            elif isinstance(node, ast.arg):
                named.add(node.arg)
            elif isinstance(node, ast.keyword) and node.arg:
                named.add(node.arg)
        assert "_extract_pairs" in named and "_group_by_normalized_title" in named
        for gone in ("_group_by_exact_title", "_st_group_key", "closes_apart",
                     "close_gap_bound_text", "labels_differ", "competitions_differ",
                     "load_event_competitions", "load_series_categories"):
            assert gone not in named, gone
        naming_labels = {node.name for node in tree.body
                         if isinstance(node, (ast.FunctionDef, ast.ClassDef))
                         and any(isinstance(n, ast.Name) and n.id == "series_labels"
                                 for n in ast.walk(node))}
        assert naming_labels == {"_without_excluded", "_live_tradeable_entries"}
        # Kalshi's /series listing (series_categories) is in the backtester
        # for two reasons: per-category k files each k-hat observation by
        # historical.listed_category, the rule live runs file a pair's
        # category by, so a backtest candidate counts in the table row a
        # live pair of its series reads; and the Models tab's replays drop
        # the trades the saved live defaults exclude, filing each by
        # historical.series_labels, as the side-by-side rankings drop the
        # candidates they exclude (from those two functions alone). The
        # backtester never loads it (no name historical loads it through
        # appears here: it is handed in) and never reads it itself: every
        # use hands the whole listing on, under the same name, to a
        # function of this module or to one of those two historical
        # functions, or tests it for being missing or empty; every function
        # that takes it hands it on, and no call hands a listing made up on
        # the spot (_series_listing_problems)
        assert "series_categories" in named
        assert _series_listing_problems(inspect.getsource(backtester)) == []
        assert backtester.listed_category is historical.listed_category
        # historical defines no competition download either
        for gone in ("load_event_competitions", "_fetch_event_competition",
                     "_EVENT_COMPETITIONS_CACHE"):
            assert not hasattr(historical, gone), gone

    def test_ast_the_listing_check_catches_its_mutants(self):
        # Every loader name the check refuses is one historical defines, so a
        # rename there fails here instead of leaving the check refusing a
        # name nothing uses
        for name in _SERIES_LISTING_LOADERS:
            assert hasattr(historical, name), name
        # The listing check above, run on changed copies of backtester.py:
        # each change loads or reads the listing in the backtester, files a
        # candidate by something other than listed_category, hands on a
        # listing made up on the spot, or hands the listing on under a name,
        # or past a definition, the check would then not follow
        source = inspect.getsource(backtester)
        filing = "    return listed_category(observation.event_ticker, series_categories)\n"
        signature = ("def _observation_category(observation: CalibrationObservation,\n"
                     "                          series_categories: Mapping | None) -> str | None:\n")
        empty = "    if not series_categories:\n        return None\n"
        bound = ("        self._build = functools.partial(_category_k_table, "
                 "series_categories=series_categories,\n")
        filed_here = "        category = _observation_category(o, series_categories)\n"
        built = "        self._all_time = self._build(self._kept, built_from=built_from)\n"
        labels_call = ("            if keeps(*series_labels(trade.event_ticker, trade.category, "
                       "series_categories))]\n")
        for text in (filing, signature, empty, bound, filed_here, built, labels_call):
            assert source.count(text) == 1, text
        guess = "    return infer_category(observation.event_ticker)\n"
        made_up = '{"KXA": ("Politics", ())}'
        mutants = {
            "read with .get": source.replace(
                filing, "    return series_categories.get(observation.event_ticker)\n"),
            "subscripted": source.replace(
                empty, empty.replace("not series_categories", 'not series_categories["KXA"]')),
            "iterated": source.replace(
                empty, empty + "    listed = [name for name in series_categories]\n"),
            "measured with len": source.replace(
                empty, empty.replace("not series_categories", "not len(series_categories)")),
            "handed to another historical function": source.replace(
                empty, empty.replace("not series_categories",
                                     "not infer_category(series_categories)")),
            "kept on the object": source.replace(
                bound, "        self._listing = series_categories\n" + bound),
            "bound into partial under another name": source.replace(
                bound, bound.replace("series_categories=series_categories",
                                     "listing=series_categories")),
            "handed on under another name": source.replace(
                signature, signature.replace("series_categories:", "listing:")).replace(
                filing, filing.replace("series_categories)", "listing)")),
            "filed by a guess from the ticker": source.replace(filing, guess),
            # The shape the simulation's own filing gives the module: a second
            # function hands the listing to listed_category, so the guess
            # above is caught by the function that takes the listing and
            # never hands it on, not by the count of filing calls
            "filed by a guess beside a second filing": source.replace(filing, guess) + (
                "\n\ndef _record_category(entry, series_categories):\n"
                "    return listed_category(_record_event_ticker(entry), series_categories)\n"),
            "filed by a guess where the table files": source.replace(
                filed_here, "        category = infer_category(o.event_ticker)\n"),
            "a nested function hides the filing": source.replace(
                empty, empty + "    def _observation_category(o, listing):\n"
                               "        return listing.get(series_ticker(o.event_ticker))\n"),
            "a made-up listing bound into the partial": source.replace(
                bound, bound.replace("series_categories=series_categories",
                                     f"series_categories={made_up}")),
            "a made-up listing handed to the filing": source.replace(
                filing, filing.replace("series_categories)", f"{made_up})")),
            "a made-up listing handed to the builder": source.replace(
                filed_here, filed_here.replace("series_categories)", f"{made_up})")),
            "a string reaching it": source.replace(
                bound, '        peek = getattr(self, "series_categories", None)\n' + bound),
            "read through the partial's keywords": source.replace(
                built, built + "        peek = list(self._build.keywords.values())\n"),
            "imported under its name": source + "\nfrom .historical import series_categories\n",
            "a function of its name": source + "\n\ndef series_categories():\n    return {}\n",
            "a class of its name": source + "\n\nclass series_categories:\n    pass\n",
            "historical's cache read": source + (
                "\nfrom .historical import _SERIES_CATEGORIES_CACHE\n"),
            # series_labels is reached from the Models tab's exclusion filter
            # alone, and there only as its listing
            "series_labels reached from another function": source.replace(
                filing, "    return series_labels(observation.event_ticker, '', "
                        "series_categories)[0]\n"),
            "series_labels handed the listing as another argument": source.replace(
                labels_call, labels_call.replace(
                    "trade.category, series_categories", "series_categories, None")),
            "a nested function hides series_labels": source.replace(
                empty, empty + "    def series_labels(o, listing):\n"
                               "        return listing.get(o)\n"),
        }
        for name, mutant in mutants.items():
            assert mutant != source, name
            assert _series_listing_problems(mutant), name

    def test_ast_every_candle_request_keeps_only_its_own_window(self):
        # One window rule, shared: the backtest's candle worker and the pair
        # database's candle reader both keep a request's candles through
        # backtester._candles_in_window (both ends kept), right after the
        # read and before anything uses them, and neither tests a candle's
        # "ts" itself; the candle fill, the only other reader in
        # backtester.py, keeps none and counts only its window's
        # (_candle_window_problems)
        assert _candle_window_problems(inspect.getsource(backtester)) == []

    def test_ast_the_window_check_catches_its_mutants(self):
        # The check above, run on changed copies of backtester.py: each
        # keeps a candle outside a request's window, tests the window a
        # second way, or adds a reader the rule does not cover
        source = inspect.getsource(backtester)
        trim = ("    full = _candles_in_window(\n"
                "        fetch_candlesticks(hist_client, ticker, open_ts, close_ts, use_cache,"
                " **endpoint),\n"
                "        open_ts, close_ts)\n")
        whole = ("    full = fetch_candlesticks(hist_client, ticker, open_ts, close_ts,"
                 " use_cache, **endpoint)\n")
        project = ("    return _project_candles(full, window_open=open_ts,"
                   " market_open=market_open)\n")
        rule = '    return [candle for candle in candles if open_ts <= candle["ts"] <= close_ts]\n'
        read = "            kept = _candles_in_window(candles, request.open_ts, request.close_ts)\n"
        returned = "        return kept or None\n"
        fill = ("    return bool(_candles_in_window(\n"
                "        fetch_candlesticks(hist_client, request.ticker, request.open_ts,\n"
                "                           request.close_ts, use_cache, **request.endpoint()),\n"
                "        request.open_ts, request.close_ts))\n")
        fill_whole = ("    return bool(fetch_candlesticks(hist_client, request.ticker,"
                      " request.open_ts,\n"
                      "                                   request.close_ts, use_cache,"
                      " **request.endpoint()))\n")
        for text in (trim, project, rule, read, returned, fill):
            assert source.count(text) == 1, text
        mutants = {
            "the worker keeps the whole file": source.replace(trim, whole),
            "the worker checks the whole file and projects the window": source.replace(
                trim, whole).replace(project, project.replace(
                    "_project_candles(full,",
                    "_project_candles(_candles_in_window(full, open_ts, close_ts),")),
            "the worker's window turned round": source.replace(
                trim, trim.replace("        open_ts, close_ts)\n",
                                   "        close_ts, open_ts)\n")),
            "the worker cuts its window a second way": source.replace(
                trim, trim + '    full = [c for c in full if c["ts"] > open_ts]\n'),
            "the reader filters by itself": source.replace(
                read, read.replace("_candles_in_window(candles, request.open_ts, "
                                   "request.close_ts)",
                                   '[c for c in candles if request.open_ts <= c["ts"]'
                                   ' <= request.close_ts]')),
            "the reader returns its whole read": source.replace(
                returned, "        return candles or None\n"),
            "the reader trims to another window": source.replace(
                read, read.replace("request.open_ts, request.close_ts",
                                   "request.open_ts - 3600, request.close_ts")),
            "a window without its start": source.replace(
                rule, rule.replace("open_ts <= candle", "open_ts < candle")),
            "the fill keeps its read": source.replace(fill, fill.replace(
                "return bool(_candles_in_window(", "return (_candles_in_window(")),
            "the fill counts its whole read": source.replace(fill, fill_whole),
            "the fill counts another window": source.replace(fill, fill.replace(
                "        request.open_ts, request.close_ts))\n",
                "        request.open_ts - 3600, request.close_ts))\n")),
            "the fill counts its window a second way": source.replace(fill, fill.replace(
                "    return bool(_candles_in_window(\n",
                '    return bool([c for c in _candles_in_window(\n').replace(
                "        request.open_ts, request.close_ts))\n",
                '        request.open_ts, request.close_ts) if c["ts"] > request.open_ts])\n')),
            "a second reader": source + (
                "\n\ndef _peek(client, ticker):\n"
                "    return fetch_candlesticks(client, ticker, 0, 1, True)\n"),
            "the reader handed on uncalled": source + (
                "\n\ndef _later(pool):\n    return pool.submit(fetch_candlesticks)\n"),
            "a second window rule": source + (
                "\n\ndef _candles_in_window(candles, open_ts, close_ts):\n"
                "    return candles\n"),
        }
        for name, mutant in mutants.items():
            assert mutant != source, name
            assert _candle_window_problems(mutant), name

    def test_ast_backtest_band_reaches_find_entry_through_config(self):
        # The backtest band's halves each have ONE home in config: the band is
        # resolved and validated by time_series_spread_band, its floor is
        # layered on the tier inside min_price_diff_for_gap (so the
        # leg-price-sum ceiling moves with it), and its ceiling's
        # PRICE_EPSILON lives only in time_series_spread_too_wide (TS-09). An
        # inline `gap > band_hi + PRICE_EPSILON` in _find_entry behaves
        # identically — every behaviour test stays green — while opening a
        # second copy of the tolerance to drift, so the calls are pinned here.
        assert _function_calls(backtester, "_find_entry", "time_series_spread_band")
        assert _function_calls(backtester, "_find_entry", "time_series_spread_too_wide")
        tree = ast.parse(inspect.getsource(backtester))
        find_entry = next(n for n in ast.walk(tree)
                          if isinstance(n, ast.FunctionDef) and n.name == "_find_entry")
        tier_calls = [
            node for node in ast.walk(find_entry)
            if isinstance(node, ast.Call)
            and (node.func.id if isinstance(node.func, ast.Name)
                 else getattr(node.func, "attr", None)) == "min_price_diff_for_gap"
        ]
        # Non-vacuous, and every tier call carries the band's floor AND hands
        # on the tier-floors switch by name: a call that dropped it would
        # silently re-apply the tiers inside the tier-floors-off family, and
        # every behaviour test of a tier-on band would stay green
        assert tier_calls
        for node in tier_calls:
            keywords = {k.arg for k in node.keywords}
            assert "spread_min" in keywords, node.lineno
            assert "tier_floors" in keywords, node.lineno
        # Which bands the tiers bind at is decided THROUGH the helper, asked
        # both ways, never from a copy of the tier constants
        assert _function_calls(backtester, "_tier_floors_bind", "min_price_diff_for_gap")

    def test_ast_later_mondays_have_one_reader(self):
        # backtester._find_entry stores every qualifying Monday after the
        # first under "later", and _entry_mondays is the one function the
        # rest of the code reads them through (DR-75; its .get default
        # matters, since hand-built entries have no "later"). This checks that
        # the key is written — as a string or as a keyword argument,
        # dict(e, later=...) — only in those two, in _split_halves, which
        # trims the list, and in _entries_from, which cuts its start (the
        # Models tab replays each pair from a month's first day on: a new
        # first Monday, with "later" the Mondays after it), anywhere in the
        # package; and, with the last two
        # asserts, that the calibration and the split date, which must use
        # only the first Monday, never read the rest. An unrelated "later"
        # anywhere in the package fails this too: add it to the allowed places
        # on purpose if one is ever needed.
        import importlib
        import pkgutil

        import kalshi_betting

        # The walk finds a keyword spelling, not only a string one
        probe = ast.parse("def f(e):\n    return dict(e, later=())\n")
        assert _key_homes(probe, "later") == [("f", 2)]
        names = sorted(m.name for m in pkgutil.iter_modules(kalshi_betting.__path__))
        assert "backtester" in names
        modules = [kalshi_betting] + [importlib.import_module(f"kalshi_betting.{n}")
                                      for n in names]
        homes = [(module.__name__, owner, line)
                 for module in modules
                 for owner, line in _key_homes(ast.parse(inspect.getsource(module)), "later")]
        found = {(mod, owner) for mod, owner, _line in homes}
        writer = ("kalshi_betting.backtester", "_find_entry")
        reader = ("kalshi_betting.backtester", "_entry_mondays")
        truncator = ("kalshi_betting.backtester", "_split_halves")
        start_cutter = ("kalshi_betting.backtester", "_entries_from")
        assert found <= {writer, reader, truncator, start_cutter}, homes
        # Not vacuous: the writer spells it (a renamed key would otherwise
        # leave nothing to check), and so do the one reader and the two cutters
        assert writer in found and reader in found and truncator in found
        assert start_cutter in found
        # The start cutter reads the Mondays through the one reader too
        assert _function_calls(backtester, "_entries_from", "_entry_mondays")
        # ... the count line, the Kelly gate, the excluding-top-event check and
        # the sweeps' event census read the Mondays through that reader ...
        for function in ("_log_qualifying_mondays", "_simulate_at_discount",
                         "_ex_top_event", "_entry_events"):
            assert _function_calls(backtester, function, "_entry_mondays"), function
        # ... the census being _entry_events, which every sweep's
        # entry_events (the size-cap family's, the sell family's and the
        # Rebalance family's) calls
        census_readers = [
            node for node in ast.walk(ast.parse(inspect.getsource(backtester)))
            if isinstance(node, ast.FunctionDef) and node.name == "entry_events"]
        assert len(census_readers) == 3
        for node in census_readers:
            assert any(isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
                       and sub.func.id == "_entry_events"
                       for sub in ast.walk(node)), node.lineno
        # ... and the two first-Monday readers never call it
        assert not _function_calls(backtester, "_interval_calibration", "_entry_mondays")
        assert not _function_calls(backtester, "_split_date", "_entry_mondays")

    # The live entry points that may resolve config.py's toggles when handed
    # none, in one statement of one form; every other def taking `settings` requires it.
    _LIVE_SETTINGS_RESOLVERS = frozenset({
        ("scanner", "find_time_series_pairs"),
        ("scanner", "enrich_with_orderbook_prices"),
        ("scanner", "validate_pair_price"),
        ("strategy", "compute_trade"),
        ("trader", "pre_execution_check"),
        ("main", "_run_dev"),
        ("main", "_run_prod"),
        ("main", "_no_pairs_msg"),
    })

    # config.py's constants as LiveSettings are read on the live path only by a
    # whitelisted entry point's None fallback (above); no function calls
    # live_settings() directly
    _DIRECT_RESOLVERS = frozenset()

    # The readers of the SAVED live defaults, each called directly once, and
    # only in these functions: main._resolve_live_settings lays the flags over
    # them for a run; scheduler._check_live_defaults warns at daemon start;
    # defaults_server._current_defaults is the confirmation page's one read.
    # With them, the reader of the backtest's per-category k table file
    # (k_table.json), whose table a save can copy into the saved defaults:
    # defaults_server._backtest_table, the Trading tab's one read of it, is
    # its only caller, so no live run reads that file. The backtest's K by days
    # file (k_by_days.json) likewise: only defaults_server._backtest_days reads it
    _DEFAULTS_READERS = {
        "live_defaults": frozenset({("main", "_resolve_live_settings")}),
        "read_saved_live_defaults": frozenset({("scheduler", "_check_live_defaults"),
                                               ("defaults_server", "_current_defaults")}),
        "read_k_table_file": frozenset({("defaults_server", "_backtest_table")}),
        "read_k_by_days_file": frozenset({("defaults_server", "_backtest_days")}),
    }

    # The writer of the saved live defaults and the functions that may call it,
    # each exactly once: the confirmation page's Confirm, and nothing else. In
    # both tables a method is named with its class
    _DEFAULTS_WRITERS = {
        "save_live_defaults": frozenset({("defaults_server", "_App._post_confirm")}),
    }

    # The saved file's path, config's private parse of it (with the reading of a
    # file an older version saved in its new form) and the seed values: a walked
    # module reaches the saved live defaults only through a _DEFAULTS_READERS
    # reader, so it names none of these (a second read of the file through them
    # would slip past that table)
    _SAVED_FILE_INTERNALS = frozenset({
        "LIVE_DEFAULTS_FILE",
        "LIVE_DEFAULTS_SEED",
        "_RetiredSettings",
        "_retired_proposal",
        "_saved_settings",
        "_settings_from_bytes",
        "_settings_from_toggles",
    })

    # The one module that may name some of those internals, and which: the
    # defaults server proposes the seed values, and prints the saved file's
    # path on its pages and in its log. Each exempted name is importable or
    # print-only (below); either way it may only be read, never assigned,
    # deleted or taken as a parameter
    _SAVED_FILE_EXEMPT = {
        "defaults_server": frozenset({"LIVE_DEFAULTS_FILE", "LIVE_DEFAULTS_SEED"}),
    }

    # The exempted names a module may import by value (from .config import X)
    # and then read freely: the seed is a value, not a way to the file
    _SAVED_FILE_IMPORTABLE = frozenset({"LIVE_DEFAULTS_SEED"})

    # The exempted names a module may only print, always as config.X (never
    # imported by value): config.X as an argument of a logging message call
    # (logging.info and its siblings), or its .name, or its .absolute(), as
    # the one argument of str() or html.escape() or as an f-string field. And
    # every call around the reference in its own statement must print or build
    # text: str(), html.escape(), a logging message call, or one of the
    # module's own functions or methods. So config.X.read_bytes(),
    # Path(str(config.X.absolute())).write_text(...) and
    # logging.FileHandler(config.X) all fail. The check stops at the
    # statement: text of the path bound to a name, or handed to one of the
    # module's own functions, is not followed, so it cannot prove the module
    # never rebuilds the path from that text
    _SAVED_FILE_PRINT_ONLY = frozenset({"LIVE_DEFAULTS_FILE"})

    # The logging calls that write a message. A handler (logging.FileHandler)
    # opens the file it is given, so it is not one of them
    _LOG_MESSAGE_CALLS = frozenset({"debug", "info", "warning", "error", "critical",
                                    "exception", "log"})

    # Code appended to defaults_server's source for the print-only rule's
    # mutant checks, by id: each reaches the saved file through its path
    _PRINT_ONLY_MUTANTS = {
        # text of the path turned back into a path, and written
        "path-from-text": ("def _mutant():\n"
                           "    Path(str(config.LIVE_DEFAULTS_FILE.absolute())).write_text('{}')\n"),
        # the same through an f-string field
        "open-f-string": ("def _mutant():\n"
                          "    open(f'{config.LIVE_DEFAULTS_FILE.absolute()}', 'w')\n"),
        # a logging call that is not a message: the handler opens the file
        "log-file-handler": ("def _mutant():\n"
                             "    logging.FileHandler(config.LIVE_DEFAULTS_FILE)\n"),
        # the path used directly
        "read-bytes": ("def _mutant():\n"
                       "    config.LIVE_DEFAULTS_FILE.read_bytes()\n"),
    }

    def test_ast_live_path_reads_toggles_only_through_live_settings(self):
        # ONE frozen config.LiveSettings per run carries every live toggle, so
        # no site applies a setting while another reads config.py. In every
        # package module but config and the backtest-side band readers:
        #   - no band/tier-floor helper or constant (min_price_diff_for_gap
        #     included) or toggle constant is named, spelled, shadowed or
        #     imported, and no band reader is imported;
        #   - live_settings is read only by each whitelisted entry point's one
        #     resolving statement, and never called directly;
        #   - the saved live defaults are read only where _DEFAULTS_READERS
        #     allows, each allowed function calling its reader exactly once,
        #     and written only where _DEFAULTS_WRITERS allows (the defaults
        #     server's Confirm alone); the saved file's path, config's private
        #     parse of it and the seed (_SAVED_FILE_INTERNALS) are never named,
        #     but that the defaults server may read the seed and print the
        #     path (_SAVED_FILE_EXEMPT, in the shapes _SAVED_FILE_IMPORTABLE
        #     and _SAVED_FILE_PRINT_ONLY allow);
        #   - a def with a `settings` parameter is only ever called (pool.submit
        #     too), with the bare name `settings`, never None or the `reference`,
        #     and every whitelisted def, and only those, defaults it to None;
        #   - time_series_profit_prob, _kelly_p_at and max_affordable_pairs always
        #     get k / the fraction, never None, and are never passed around uncalled;
        #     the sizer's own steps (_evaluate_size, _solve_marginal_size,
        #     _halving_search and _holds_kelly_share) always get the pair's k, by
        #     keyword, never None.
        # A toggle value hardcoded inline as a literal is outside this pin's
        # reach; the constants-live-in-config rule covers that.
        import importlib
        import pkgutil

        import kalshi_betting

        # live_portfolio is reporting only (the live dashboard's Live trading
        # tab): it imports dashboard for the backtest page's own Sharpe and
        # Sortino, and nothing on the live trading path imports it; nor does
        # anything import live_dashboard, which serves that tab and imports
        # live_portfolio
        # eda is reporting only (the backtest's Data page): khat_view imports
        # backtester and dashboard inside the function, and nothing imports eda
        # model_page is reporting only (the Models page): it imports backtester
        # and dashboard at module level to read the models' results and work
        # out the same money figures the backtest page shows, and only
        # backtest.py imports it, to build the page
        band_readers = {"config", "backtester", "backtest", "dashboard", "live_portfolio",
                        "live_dashboard", "eda", "model_page"}
        names = {m.name for m in pkgutil.iter_modules(kalshi_betting.__path__)}
        # A rename must fail here, not silently shrink the allowlist
        assert band_readers <= names, band_readers - names
        walked = sorted(names - band_readers)
        # The live pipeline and the defaults server are in scope (the walk
        # cannot pass by finding nothing to walk), and so are pair_features,
        # which works out the pair database's columns and may sit on the live
        # path, and model_lab, which trains the models on those columns: they
        # name no toggle constant and import no band reader
        assert {"scanner", "strategy", "trader", "main", "defaults_server",
                "pair_features", "model_lab"} <= set(walked), walked
        # An exemption names a walked module and only saved-file internals,
        # each with a stated shape (importable or print-only, not both)
        assert set(self._SAVED_FILE_EXEMPT) <= set(walked), self._SAVED_FILE_EXEMPT
        assert not self._SAVED_FILE_IMPORTABLE & self._SAVED_FILE_PRINT_ONLY
        for names_exempt in self._SAVED_FILE_EXEMPT.values():
            assert names_exempt <= self._SAVED_FILE_INTERNALS, names_exempt
            assert names_exempt <= self._SAVED_FILE_IMPORTABLE | self._SAVED_FILE_PRINT_ONLY, (
                names_exempt)
        modules = [kalshi_betting] + [importlib.import_module(f"kalshi_betting.{n}") for n in walked]
        no_import = band_readers - {"config"}

        # The backtest's band grids are forbidden here; config's
        # DEFAULTS_SERVER_SPREAD_BANDS and DEFAULTS_SERVER_SIZE_CAPS are not.
        # defaults_server's _bar_html (the trading page's dropdown bar) reads
        # those two lists of choices only to offer them to a person, never as
        # a live setting: a run trades the LiveSettings a save or a run was
        # confirmed with. tests/test_defaults_server.py's
        # test_config_s_lists_of_choices_feed_the_bar_alone pins that
        # defaults_server names them only inside that bar and that no other
        # module but config names them
        forbidden = {
            "min_price_diff_for_gap",
            "time_series_spread_band",
            "time_series_spread_too_wide",
            "BACKTEST_DEFAULT_SPREAD_BAND",
            "SPREAD_BAND_SWEEP_FLOORS",
            "SPREAD_BAND_SWEEP_CEILINGS",
            "TIME_SERIES_TIER_FLOORS",
            "TIME_SERIES_SPREAD_BAND",
            "TIME_SERIES_INTERVAL_PROB_DISCOUNT",
            "BUDGET_FRACTION",
            "TRADE_EXCLUDE_CATEGORIES",
            "TRADE_EXCLUDE_TAGS",
            "REBALANCE",
            "MIN_PRICE_MOVE",
            "REBALANCE_MIN_DAYS_TO_MATURITY",
            "REBALANCE_MIN_DAYS_SINCE_TRADE",
            "SELL_AT",
            "SELL_MIN_DAYS",
            "BUY_MIN_DAYS_TO_CLOSE",
            "CATEGORY_K",
            "MODEL",
            "PAIR_CHOICE",
            "K_BY_DAYS",
        } | self._SAVED_FILE_INTERNALS
        # Every toggle constant config.live_settings() builds the toggles from is
        # forbidden, one per toggle, so a toggle added there cannot slip past
        toggle_constants = {node.id for node in ast.walk(ast.parse(inspect.getsource(
            config.live_settings))) if isinstance(node, ast.Name) and node.id.isupper()}
        assert len(toggle_constants) == len(config.LIVE_TOGGLE_FIELDS), toggle_constants
        assert toggle_constants <= forbidden, toggle_constants - forbidden
        resolver = "live_settings"
        # (module, exempted name) -> references found, so no exemption outlives its use
        exempt_uses = {(mod, name): 0 for mod, names in self._SAVED_FILE_EXEMPT.items()
                       for name in names}
        # The saved live defaults' readers and writer: name -> the (module,
        # function) pairs that may call it, each exactly once
        tracked = {**self._DEFAULTS_READERS, **self._DEFAULTS_WRITERS}
        # A rename in config must fail here, not leave the tables naming nothing
        for name in (*tracked, *self._SAVED_FILE_INTERNALS):
            assert hasattr(config, name), name
        # Helpers that read config.py's k / fraction when handed None (or, where
        # it is defaulted, nothing), and the sizer's steps, which size at the k
        # they are handed: name -> (positional index, or None when it is
        # keyword-only, and keyword name)
        explicit_args = {
            "time_series_profit_prob": (1, "k"),
            "_kelly_p_at": (1, "k"),
            "max_affordable_pairs": (2, "fraction"),
            "_evaluate_size": (None, "k"),
            "_solve_marginal_size": (None, "k"),
            "_halving_search": (None, "k"),
            "_holds_kelly_share": (None, "k"),
        }

        def short(module):
            return module.__name__.rsplit(".", 1)[-1]

        trees = {short(m): ast.parse(inspect.getsource(m)) for m in modules}

        def param_default(node, name):
            """(declared, default node or None) for the parameter `name`."""
            positional = node.args.posonlyargs + node.args.args
            defaults = [None] * (len(positional) - len(node.args.defaults)) + list(
                node.args.defaults)
            for arg, default in zip(positional, defaults, strict=True):
                if arg.arg == name:
                    return True, default
            for arg, default in zip(node.args.kwonlyargs, node.args.kw_defaults, strict=True):
                if arg.arg == name:
                    return True, default
            return False, None

        # Every def with a `settings` parameter, walked modules and config:
        # name -> positional index, or None when it is keyword-only
        takes_settings: dict = {}
        for mod, tree in [*trees.items(), ("config", ast.parse(inspect.getsource(config)))]:
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                positional = [a.arg for a in node.args.posonlyargs + node.args.args]
                kwonly = [a.arg for a in node.args.kwonlyargs]
                if "settings" in positional:
                    where = positional.index("settings")
                elif "settings" in kwonly:
                    where = None
                else:
                    continue
                assert takes_settings.get(node.name, where) == where, node.name
                takes_settings[node.name] = where
                # A whitelisted entry point defaults settings to None; every other def requires it
                _, default = param_default(node, "settings")
                if (mod, node.name) in self._LIVE_SETTINGS_RESOLVERS:
                    assert isinstance(default, ast.Constant) and default.value is None, (
                        f"{mod}.{node.name} must default settings to None")
                else:
                    assert default is None, (
                        f"{mod}.{node.name} gives settings a default; only a whitelisted "
                        "entry point may, and it must resolve it")
        # Non-vacuous: the helpers and entry points this rule exists for
        assert {"find_time_series_pairs", "enrich_with_orderbook_prices", "_enrich_pair",
                "validate_pair_price", "pre_execution_check", "_pair_max_sum",
                "live_time_series_floor", "time_series_spread_refusal",
                "max_kelly_fraction", "_run_dev", "_run_prod", "compute_trade",
                "_evaluate_size", "_solve_marginal_size", "_kelly_p",
                "_compute_trade_specs", "_no_pairs_msg", "_log_live_settings",
                "describe_live_settings", "live_rule_warnings", "_filter_by_category",
                "describe_trade_filter", "filter_markets_closing_far_enough"} <= set(
                    takes_settings)
        # _kelly_p_at's k is required: a default would price at config's k
        kelly_p_at = next(n for n in ast.walk(trees["strategy"])
                          if isinstance(n, ast.FunctionDef) and n.name == "_kelly_p_at")
        declared, default = param_default(kelly_p_at, "k")
        assert declared and default is None, "strategy._kelly_p_at must require k"
        # ... and the sizer's steps take the pair's k keyword-only, with no default
        for name in ("_evaluate_size", "_solve_marginal_size", "_halving_search",
                     "_holds_kelly_share"):
            [step] = [n for n in ast.walk(trees["strategy"])
                      if isinstance(n, ast.FunctionDef) and n.name == name]
            declared, default = param_default(step, "k")
            assert declared and default is None and "k" in [
                a.arg for a in step.args.kwonlyargs], (
                f"strategy.{name} must take k keyword-only, with no default")

        def passes_explicitly(call, fn_name):
            """Whether the call hands fn_name its k/fraction, never a literal None:
            positionally or by keyword, or by keyword alone where it is keyword-only."""
            index, keyword = explicit_args[fn_name]
            for kw in call.keywords:
                if kw.arg == keyword:
                    return not (isinstance(kw.value, ast.Constant) and kw.value.value is None)
            if (index is None or any(isinstance(a, ast.Starred) for a in call.args)
                    or len(call.args) <= index):
                return False
            value = call.args[index]
            return not (isinstance(value, ast.Constant) and value.value is None)

        def passes_settings(call, fn_name, skip):
            """Whether the call hands `fn_name` the bare name `settings`,
            positionally or by keyword; `skip` args precede the callee's own."""
            def is_the_runs(value):
                return isinstance(value, ast.Name) and value.id == "settings"

            for kw in call.keywords:
                if kw.arg == "settings":
                    return is_the_runs(kw.value)
            index = takes_settings[fn_name]
            args = call.args[skip:]
            if index is None or any(isinstance(a, ast.Starred) for a in args):
                return False
            if len(args) <= index:
                return False
            return is_the_runs(args[index])

        def call_name(func):
            return func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)

        def text_function(func):
            """
            Whether a called expression is str or html.escape.

            Args:
                func (ast.AST): A call's func node.

            Returns:
                bool: True for the name str or the attribute html.escape.
            """
            return ((isinstance(func, ast.Name) and func.id == "str")
                    or (isinstance(func, ast.Attribute) and func.attr == "escape"
                        and isinstance(func.value, ast.Name) and func.value.id == "html"))

        def log_message(func):
            """
            Whether a called expression is a logging call that writes a message.

            Args:
                func (ast.AST): A call's func node.

            Returns:
                bool: True for logging.info and its _LOG_MESSAGE_CALLS siblings.
            """
            return (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                    and func.value.id == "logging" and func.attr in self._LOG_MESSAGE_CALLS)

        def as_text(holder, value):
            """
            Whether a node turns an expression straight into text.

            Args:
                holder (ast.AST | None): The node around the expression.
                value (ast.AST): The expression.

            Returns:
                bool: True when holder is an f-string field holding value, or a
                    call of str() or html.escape() with value its one argument.
            """
            if isinstance(holder, ast.FormattedValue):
                return holder.value is value
            return (isinstance(holder, ast.Call) and len(holder.args) == 1
                    and holder.args[0] is value and not holder.keywords
                    and text_function(holder.func))

        def prints_the_path(node, parents, own_functions, own_methods):
            """
            Whether a reference to a _SAVED_FILE_PRINT_ONLY name only prints the path.

            The allowed shapes: config.X as a positional argument of a logging
            message call (log_message); config.X.name, or config.X.absolute(),
            turned straight into text (as_text). A read or write of the file,
            or config.X under another name, is none of them. Then every call
            around the reference, up to its statement, must print or build
            text: str(), html.escape(), a logging message call, or one of the
            module's own functions or methods, called by name or on self. So
            text of the path handed to Path(), open() or anything else fails.
            Text bound to a name, or handed to the module's own functions, is
            not followed further.

            Args:
                node (ast.AST): The reference (a Name or an Attribute).
                parents (dict): Each node of its module's tree's parent, by id.
                own_functions (set[str]): The module's top-level function names.
                own_methods (set[str]): The names of the methods its top-level
                    classes define.

            Returns:
                bool: True when the reference has one of the allowed shapes and
                    every call around it prints or builds text.
            """
            if not (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                    and node.value.id == "config"):
                return False
            parent = parents.get(id(node))
            above = parents.get(id(parent))
            if isinstance(parent, ast.Call) and any(a is node for a in parent.args):
                # config.X handed to a logging message call, which prints it
                shaped = log_message(parent.func)
            elif not (isinstance(parent, ast.Attribute) and parent.value is node):
                shaped = False
            elif parent.attr == "name":
                # config.X.name, as text
                shaped = as_text(above, parent)
            elif (parent.attr == "absolute" and isinstance(above, ast.Call)
                    and above.func is parent and not above.args and not above.keywords):
                # config.X.absolute(), as text
                shaped = as_text(parents.get(id(above)), above)
            else:
                shaped = False
            if not shaped:
                return False
            cur = parent
            while cur is not None and not isinstance(cur, ast.stmt):
                if isinstance(cur, ast.Call):
                    func = cur.func
                    allowed_call = (
                        text_function(func) or log_message(func)
                        # the shape's own .absolute()
                        or (isinstance(func, ast.Attribute) and func.value is node
                            and func.attr == "absolute")
                        or (isinstance(func, ast.Name) and func.id in own_functions)
                        or (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                            and func.value.id == "self" and func.attr in own_methods))
                    if not allowed_call:
                        return False
                cur = parents.get(id(cur))
            return True

        resolutions: dict = {}
        direct_resolutions: dict = {}
        explicit_calls: dict = {}
        # (tracked name, module, function) -> direct calls found there
        defaults_calls: dict = {}
        for mod, tree in trees.items():
            parents = {}
            for node in ast.walk(tree):
                for child in ast.iter_child_nodes(node):
                    parents[id(child)] = node

            def enclosing(node, parents=parents):
                cur = parents.get(id(node))
                while cur is not None and not isinstance(
                        cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    cur = parents.get(id(cur))
                return cur.name if cur is not None else None

            def qualified(node, parents=parents):
                """
                Name the function a node sits in, with its class when it is a method.

                Args:
                    node (ast.AST): The node.
                    parents (dict): Each node's parent, by id.

                Returns:
                    str | None: "Class.method" for a method, the function's own
                        name otherwise (a nested function's is its own), or
                        None at module level.
                """
                cur = parents.get(id(node))
                while cur is not None and not isinstance(
                        cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    cur = parents.get(id(cur))
                if cur is None:
                    return None
                owner = parents.get(id(cur))
                return f"{owner.name}.{cur.name}" if isinstance(owner, ast.ClassDef) else cur.name

            # The one allowed form, recorded by the id of its live_settings Name
            allowed = {}
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                        and isinstance(node.targets[0], ast.Name)
                        and node.targets[0].id == "settings"
                        and isinstance(node.value, ast.IfExp)):
                    continue
                ifexp = node.value
                test, body, orelse = ifexp.test, ifexp.body, ifexp.orelse
                if (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name)
                        and test.left.id == "settings" and len(test.ops) == 1
                        and isinstance(test.ops[0], ast.Is)
                        and isinstance(test.comparators[0], ast.Constant)
                        and test.comparators[0].value is None
                        and isinstance(body, ast.Call) and isinstance(body.func, ast.Name)
                        and body.func.id == resolver and not body.args and not body.keywords
                        and isinstance(orelse, ast.Name) and orelse.id == "settings"):
                    allowed[id(body.func)] = enclosing(node)
            # The bare live_settings() call, checked against _DIRECT_RESOLVERS
            direct = {}
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id == resolver and not node.args
                        and not node.keywords and id(node.func) not in allowed):
                    direct[id(node.func)] = enclosing(node)

            # A direct call of a saved-defaults reader or writer, recorded by the
            # id of its called name with the function it sits in (a method
            # with its class), checked against its table below
            tracked_calls = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and call_name(node.func) in tracked:
                    tracked_calls[id(node.func)] = qualified(node)

            # Callees handed as pool.submit's first argument, checked below
            submitted = set()
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = call_name(node.func)
                where = f"{mod}:{node.lineno}"
                if name in explicit_args:
                    assert passes_explicitly(node, name), (
                        f"{where} calls {name} without its {explicit_args[name][1]}, or "
                        "with None: it would read config.py rather than the run's settings")
                    explicit_calls[name] = explicit_calls.get(name, 0) + 1
                if (name == "submit" and node.args
                        and call_name(node.args[0]) in takes_settings):
                    target = call_name(node.args[0])
                    submitted.add(id(node.args[0]))
                    assert passes_settings(node, target, 1), (
                        f"{where} submits {target} without settings=settings")
                    continue
                if name in takes_settings:
                    assert passes_settings(node, name, 0), (
                        f"{where} calls {name} without the run's `settings` (the bare "
                        "name, never config.py's reference or another expression)")

            called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
            # An ImportFrom's alias nodes are checked with it, so skipped below
            from_aliases = {id(a) for n in ast.walk(tree)
                            if isinstance(n, ast.ImportFrom) for a in n.names}
            # This module may refer to its own exempted internals, in their
            # allowed shapes, import only the importable ones, and name nothing
            # else forbidden; it may still spell or shadow none of them
            exempt = self._SAVED_FILE_EXEMPT.get(mod, frozenset())
            mod_forbidden = forbidden - exempt
            import_forbidden = forbidden - (exempt & self._SAVED_FILE_IMPORTABLE)
            # The module's own functions and methods: a call of one may carry
            # text of a print-only path (a page or message builder)
            own_functions = {n.name for n in tree.body
                             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
            own_methods = {m.name for c in tree.body if isinstance(c, ast.ClassDef)
                           for m in c.body
                           if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        assert a.name.split(".")[-1] not in no_import, f"{mod} imports {a.name}"
                    continue
                if isinstance(node, ast.ImportFrom):
                    assert (node.module or "").split(".")[-1] not in no_import, (
                        f"{mod} imports {node.module}")
                    for a in node.names:
                        assert a.name not in no_import, f"{mod} imports {a.name}"
                        assert a.name not in import_forbidden, f"{mod} imports {a.name}"
                        # An exempted internal only under its own name
                        assert not (a.name in exempt and a.asname), (
                            f"{mod} imports {a.name} under another name")
                        # Only the plain import is exempt; an alias could call it
                        assert not (a.name == resolver and a.asname), mod
                        assert not (a.name in tracked and a.asname), (
                            f"{mod} imports {a.name} under another name")
                        # ... and only into a module the tables allow to call it
                        assert a.name not in tracked or any(
                            m == mod for m, _ in tracked[a.name]), (
                            f"{mod} imports {a.name}, which _DEFAULTS_READERS / "
                            "_DEFAULTS_WRITERS allow no function of it to call")
                    continue
                if isinstance(node, ast.Constant):
                    if isinstance(node.value, str):
                        assert node.value not in forbidden | {resolver} | set(tracked), (
                            f"{mod}:{node.lineno} spells {node.value!r}")
                    continue
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    assert node.name not in forbidden | {resolver} | set(tracked), (
                        f"{mod}:{node.lineno} shadows {node.name}")
                    continue
                if isinstance(node, ast.Name):
                    name = node.id
                elif isinstance(node, ast.Attribute):
                    name = node.attr
                elif isinstance(node, ast.arg):
                    name = node.arg
                elif isinstance(node, ast.alias):
                    if id(node) in from_aliases:
                        continue
                    # `import x as y` alias nodes
                    name = node.name
                    assert name not in no_import, f"{mod} imports {name}"
                else:
                    continue
                where = f"{mod}:{node.lineno}"
                assert name not in mod_forbidden, f"{where} references {name}"
                if name in exempt:
                    # Read only: never assigned, deleted or taken as a parameter
                    assert isinstance(node, (ast.Name, ast.Attribute)) and isinstance(
                        node.ctx, ast.Load), f"{where} binds, deletes or takes {name}"
                    # A path it may only print (_SAVED_FILE_PRINT_ONLY's shapes)
                    assert (name not in self._SAVED_FILE_PRINT_ONLY
                            or prints_the_path(node, parents, own_functions, own_methods)), (
                        f"{where} uses {name} other than to print it: only config.{name} "
                        "in a logging message call, or its .name or .absolute() as text, "
                        "with every call around it printing or building text")
                    exempt_uses[(mod, name)] += 1
                if name in tracked:
                    table = ("_DEFAULTS_READERS" if name in self._DEFAULTS_READERS
                             else "_DEFAULTS_WRITERS")
                    assert id(node) in tracked_calls, (
                        f"{where} references {name} other than by calling it; "
                        f"only the functions {table} names may, by calling it")
                    func = tracked_calls[id(node)]
                    assert (mod, func) in tracked[name], (
                        f"{where}: {mod}.{func} calls {name}(); only the functions "
                        f"{table} names for it may")
                    key = (name, mod, func)
                    defaults_calls[key] = defaults_calls.get(key, 0) + 1
                    continue
                if name == resolver and id(node) in direct:
                    func = direct[id(node)]
                    assert (mod, func) in self._DIRECT_RESOLVERS, (
                        f"{where}: {mod}.{func} calls live_settings() directly; no live "
                        "function may (_DIRECT_RESOLVERS): a run starts from the saved "
                        "live defaults, and every live function is handed the run's settings")
                    direct_resolutions[(mod, func)] = (
                        direct_resolutions.get((mod, func), 0) + 1)
                elif name == resolver:
                    assert id(node) in allowed, (
                        f"{where} reads live_settings outside the one allowed "
                        "`settings = live_settings() if settings is None else settings`")
                    func = allowed[id(node)]
                    assert (mod, func) in self._LIVE_SETTINGS_RESOLVERS, (
                        f"{where}: {mod}.{func} may not resolve config.py's settings")
                    resolutions[(mod, func)] = resolutions.get((mod, func), 0) + 1
                elif (name in takes_settings and isinstance(node, (ast.Name, ast.Attribute))
                        and id(node) not in called and id(node) not in submitted):
                    raise AssertionError(
                        f"{where}: {name} takes settings and is passed around uncalled")
                elif (name in explicit_args and isinstance(node, (ast.Name, ast.Attribute))
                        and id(node) not in called):
                    raise AssertionError(
                        f"{where}: {name} is passed around uncalled, so its "
                        f"{explicit_args[name][1]} cannot be checked")

        # Each whitelisted entry point and the direct resolver resolves exactly
        # once: two resolutions could straddle a monkeypatch
        assert resolutions == dict.fromkeys(self._LIVE_SETTINGS_RESOLVERS, 1), resolutions
        assert direct_resolutions == dict.fromkeys(self._DIRECT_RESOLVERS, 1), (
            direct_resolutions)
        # Every function the saved-defaults tables allow is found and calls its
        # reader or writer exactly once (so the tables are never vacuous), and
        # no other call exists
        expected = {(name, mod, func): 1
                    for name, allowed in tracked.items() for mod, func in allowed}
        assert defaults_calls == expected, (
            f"_DEFAULTS_READERS / _DEFAULTS_WRITERS: expected {expected}, found "
            f"{defaults_calls}")
        # Each reader and the writer is in use (a table emptied by an edit fails here)
        assert {name for name, _, _ in defaults_calls} == set(tracked)
        # Every exemption is used, so an exemption the module no longer needs fails here
        assert all(exempt_uses.values()), exempt_uses
        # main() hands both run modes the settings it resolved, positionally
        main_tree = trees["main"]
        main_fn = next(n for n in ast.walk(main_tree)
                       if isinstance(n, ast.FunctionDef) and n.name == "main")
        main_calls = {call_name(n.func) for n in ast.walk(main_fn) if isinstance(n, ast.Call)}
        # (so the walk's check cannot pass on a main() missing a dispatch or the resolution)
        assert {"_run_dev", "_run_prod", "_resolve_live_settings"} <= main_calls, main_calls
        # Non-vacuous: _kelly_p and _evaluate_size price at the pair's own k
        # (strategy.pair_k), the sizer and enrichment each turn a fraction
        # into a count, and the pair's k reaches each of the sizer's steps:
        # _evaluate_size from compute_trade, _solve_marginal_size,
        # _halving_search and _holds_kelly_share, _solve_marginal_size from
        # compute_trade, _halving_search from _solve_marginal_size's two
        # searches, and _holds_kelly_share from compute_trade's two refusals
        assert explicit_calls.get("time_series_profit_prob", 0) >= 1, explicit_calls
        assert explicit_calls.get("_kelly_p_at", 0) >= 2, explicit_calls
        assert explicit_calls.get("max_affordable_pairs", 0) >= 2, explicit_calls
        assert explicit_calls.get("_evaluate_size", 0) >= 3, explicit_calls
        assert explicit_calls.get("_solve_marginal_size", 0) >= 1, explicit_calls
        assert explicit_calls.get("_halving_search", 0) >= 2, explicit_calls
        assert explicit_calls.get("_holds_kelly_share", 0) >= 2, explicit_calls

        # Every live site of the spread rule (and enrichment's bound) goes through
        # its one definition
        assert _function_calls(scanner, "find_time_series_pairs", "time_series_spread_refusal")
        assert _function_calls(scanner, "_enrich_pair", "time_series_spread_refusal")
        assert _function_calls(scanner, "_enrich_pair", "max_kelly_fraction")
        assert _function_calls(scanner, "validate_pair_price", "time_series_spread_refusal")
        assert _function_calls(scanner, "_pair_max_sum", "live_time_series_floor")
        # ... which reaches the floor through the helper _find_entry uses
        assert _function_calls(config, "live_time_series_floor", "min_price_diff_for_gap")

    def _pin_with_server_code(self, monkeypatch, code):
        """
        Run the live-settings pin with code appended to defaults_server's source.

        Only the pin's reading of that one module's source changes; every
        other module is read as it is.

        Args:
            monkeypatch (pytest.MonkeyPatch): Replaces inspect.getsource for
                the call.
            code (str): Python source appended after the module's own.

        Raises:
            AssertionError: If the pin fails on the module with the code added.
        """
        from kalshi_betting import defaults_server

        real_getsource = inspect.getsource

        def getsource(obj):
            text = real_getsource(obj)
            return f"{text}\n\n{code}" if obj is defaults_server else text

        monkeypatch.setattr(inspect, "getsource", getsource)
        self.test_ast_live_path_reads_toggles_only_through_live_settings()

    @pytest.mark.parametrize("mutant", sorted(_PRINT_ONLY_MUTANTS))
    def test_ast_the_print_only_path_is_never_used_to_reach_the_file(self, monkeypatch,
                                                                       mutant):
        # Each mutant reaches the saved file through its path, directly or by
        # turning printed text of it back into a path, so the pin refuses it
        with pytest.raises(AssertionError,
                           match="uses LIVE_DEFAULTS_FILE other than to print it"):
            self._pin_with_server_code(monkeypatch, self._PRINT_ONLY_MUTANTS[mutant])

    def test_ast_the_print_only_shapes_still_pass_when_appended(self, monkeypatch):
        # control — every allowed shape, appended the same way, still passes,
        # so the mutants above fail on the rule and not on the appending: a
        # logging message, str() and html.escape() of .absolute() and .name,
        # an f-string field, and text handed to the module's own page builder
        code = ("def _allowed_shapes():\n"
                "    logging.info('saved to %s', config.LIVE_DEFAULTS_FILE)\n"
                "    return (html.escape(str(config.LIVE_DEFAULTS_FILE.absolute())),\n"
                "            f'{config.LIVE_DEFAULTS_FILE.absolute()}',\n"
                "            _message_html(500, 't',\n"
                "                          html.escape(config.LIVE_DEFAULTS_FILE.name)))\n")
        self._pin_with_server_code(monkeypatch, code)

    def test_ast_the_reports_never_write_the_saved_live_defaults(self):
        # The backtest, its CLI and the dashboard read the saved live defaults for
        # their reports only: none of them names the writer, the file's path, the
        # seed or config's private parse, so none can change what live runs trade.
        # live_portfolio (the Live trading tab) and live_dashboard (which serves
        # it) are left out of the live-path walk, since live_portfolio reads the
        # backtest page's ratios, so they are checked here: neither has any use
        # for the live defaults, so neither names their readers either; eda
        # (the backtest's Data page, which reads the backtest's own k-hat
        # observations) is checked the same way
        from kalshi_betting import backtest, eda, live_dashboard, live_portfolio

        writes = {"save_live_defaults", "_saved_text", "_sync_directory"}
        names = writes | self._SAVED_FILE_INTERNALS
        readers = {"live_settings", *self._DEFAULTS_READERS}
        # A rename in config must fail here, not leave the check naming nothing
        for name in names | readers:
            assert hasattr(config, name), name
        forbidden_in = {backtester: names, backtest: names, dashboard: names,
                        live_portfolio: names | readers, live_dashboard: names | readers,
                        eda: names | readers}
        for module, forbidden in forbidden_in.items():
            mod = module.__name__.rsplit(".", 1)[-1]
            for node in ast.walk(ast.parse(inspect.getsource(module))):
                if isinstance(node, ast.Name):
                    found = node.id
                elif isinstance(node, ast.Attribute):
                    found = node.attr
                elif isinstance(node, ast.alias):
                    found = node.name
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    found = node.name
                elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                    found = node.value
                else:
                    continue
                assert found not in forbidden, (
                    f"{mod}:{getattr(node, 'lineno', '?')} names {found}")
        # Non-vacuous: both report reads are there, through the one reader
        assert _function_calls(backtester, "_live_settings_for_report", "live_defaults")
        assert _function_calls(backtest, "main", "live_defaults")

    @staticmethod
    def _proposal_readers(sources: dict[str, str]) -> list[str]:
        """
        Find where a module other than the defaults server reads `.proposal`.

        Args:
            sources (dict[str, str]): Module name -> its source.

        Returns:
            list[str]: "module:line" for each read, outside config (which sets
                it) and defaults_server (which offers it for one save).
        """
        found = []
        for mod, text in sources.items():
            if mod in ("config", "defaults_server"):
                continue
            for node in ast.walk(ast.parse(text)):
                if isinstance(node, ast.Attribute) and node.attr == "proposal":
                    found.append(f"{mod}:{node.lineno}")
        return found

    @staticmethod
    def _package_sources() -> dict[str, str]:
        """
        Read every module of the package.

        Returns:
            dict[str, str]: Module name -> its source.
        """
        import importlib
        import pkgutil

        import kalshi_betting

        names = sorted(m.name for m in pkgutil.iter_modules(kalshi_betting.__path__))
        return {name: inspect.getsource(importlib.import_module(f"kalshi_betting.{name}"))
                for name in names}

    def test_ast_only_the_defaults_server_reads_an_outdated_file_s_proposal(self):
        # config.LiveDefaultsOutdated.proposal is a file an older version saved,
        # read in its new form: the defaults server offers it on a page for one
        # Confirm and save, and no other module may read it (main, the
        # scheduler or a report reading it would trade or report values nobody
        # confirmed)
        sources = self._package_sources()
        assert {"main", "scheduler", "defaults_server", "backtester"} <= set(sources)
        assert self._proposal_readers(sources) == []
        # Non-vacuous: the defaults server does read it
        assert ".proposal" in sources["defaults_server"]

    def test_ast_a_proposal_read_outside_the_defaults_server_is_caught(self):
        # control — main reading an outdated file's proposal as its reference
        # is refused by the check above
        sources = self._package_sources()
        sources["main"] += ("\n\ndef _mutant(exc):\n"
                            "    reference = exc.proposal\n"
                            "    return reference\n")
        assert [where.split(":")[0] for where in self._proposal_readers(sources)] == ["main"]

    @staticmethod
    def _fee_call_problems(source: str) -> list[str]:
        """Every fee call in source that does not name its multiplier keyword(s)."""
        wanted = {"fee_leg_exact": {"multiplier"},
                  "fee_per_pair_approx": {"multiplier_a", "multiplier_b"},
                  # Helpers whose multiplier keywords default to the full fee
                  "_levels_with_edge_after_fee": {"yes_multiplier", "no_multiplier"},
                  "_kelly_fraction": {"multiplier_a", "multiplier_b"},
                  # A paid-out partner's fee reads the series map plan_sales is handed
                  "plan_sales": {"fee_multipliers"}}
        problems = []
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (func.id if isinstance(func, ast.Name)
                    else func.attr if isinstance(func, ast.Attribute) else None)
            if name in wanted:
                named = {k.arg for k in node.keywords}
                if not wanted[name] <= named:
                    problems.append(f"{name} at line {node.lineno}")
        return problems

    def test_ast_every_fee_call_names_its_multiplier(self):
        # A fee call that leaves its multiplier to the 1.0 default would charge
        # that leg the full fee once a reduced multiplier is confirmed, while
        # its twin is charged the reduced one: every call in the package names
        # each leg's multiplier, so none is missed
        import pkgutil

        import kalshi_betting
        names = sorted(m.name for m in pkgutil.iter_modules(kalshi_betting.__path__))
        found = 0
        for name in names:
            module = importlib.import_module(f"kalshi_betting.{name}")
            source = inspect.getsource(module)
            assert self._fee_call_problems(source) == [], name
            found += sum(1 for node in ast.walk(ast.parse(source))
                         if isinstance(node, ast.Call)
                         and getattr(node.func, "id", getattr(node.func, "attr", None))
                         in ("fee_leg_exact", "fee_per_pair_approx"))
        # The calls exist (32 in nine modules), so the walk is not vacuous
        assert found >= 32
        # The check catches a call that leaves a multiplier out
        assert self._fee_call_problems("fee_leg_exact(n, p)\n") == ["fee_leg_exact at line 1"]
        assert self._fee_call_problems(
            "config.fee_per_pair_approx(a, b, multiplier_a=x)\n") == [
            "fee_per_pair_approx at line 1"]
        assert self._fee_call_problems(
            "fee_per_pair_approx(a, b, multiplier_a=x, multiplier_b=y)\n"
            "config.fee_leg_exact(n, p, multiplier=m)\n") == []
        assert self._fee_call_problems("_levels_with_edge_after_fee(q)\n") == [
            "_levels_with_edge_after_fee at line 1"]
        assert self._fee_call_problems("dashboard._kelly_fraction(1, 2, 3, 4, t)\n") == [
            "_kelly_fraction at line 1"]
        assert self._fee_call_problems("plan_sales(c, p, l, m, settings=s, now=n)\n") == [
            "plan_sales at line 1"]

    def test_ast_the_fee_multiplier_attribute_has_one_reader(self):
        # scanner.market_fee_multiplier (behind scanner.leg_fee_multipliers)
        # is the one reader of a market's _fee_multiplier; only
        # main._attach_fee_multipliers (live) and backtester._candidate_pair
        # (the backtest) write it
        import pkgutil

        import kalshi_betting
        reads, writes = set(), set()
        for name in sorted(m.name for m in pkgutil.iter_modules(kalshi_betting.__path__)):
            module = importlib.import_module(f"kalshi_betting.{name}")
            tree = ast.parse(inspect.getsource(module))
            for func in ast.walk(tree):
                if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for node in ast.walk(func):
                    if isinstance(node, ast.Attribute) and node.attr == "_fee_multiplier":
                        (writes if isinstance(node.ctx, ast.Store) else reads).add(
                            (name, func.name))
                    elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                          and node.func.id in ("getattr", "setattr", "hasattr")
                          and any(isinstance(a, ast.Constant) and a.value == "_fee_multiplier"
                                  for a in node.args)):
                        (writes if node.func.id == "setattr" else reads).add(
                            (name, func.name))
        assert reads == {("scanner", "market_fee_multiplier")}
        # ... and an event's fee override has one reader too
        override_reads = set()
        for name in sorted(m.name for m in pkgutil.iter_modules(kalshi_betting.__path__)):
            module = importlib.import_module(f"kalshi_betting.{name}")
            for func in ast.walk(ast.parse(inspect.getsource(module))):
                if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for node in ast.walk(func):
                    if ((isinstance(node, ast.Attribute)
                         and node.attr == "_event_fee_override")
                            or (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                                and node.func.id == "getattr"
                                and any(isinstance(a, ast.Constant)
                                        and a.value == "_event_fee_override"
                                        for a in node.args))):
                        override_reads.add((name, func.name))
        assert override_reads == {("scanner", "market_event_fee_override")}
        assert writes == {("main", "_attach_fee_multipliers"),
                          ("backtester", "_candidate_pair")}
        assert _function_calls(scanner, "leg_fee_multipliers", "market_fee_multiplier")

    def test_ast_every_sizer_caps_through_pair_size_cap(self):
        # config.pair_size_cap is the ONE definition of a pair's per-trade cap,
        # so the live sizer, enrichment's bound, the live trim, the change
        # warning and the backtester (its sizing and its trim) agree
        assert _function_calls(strategy, "_evaluate_size", "pair_size_cap")
        assert _function_calls(config, "max_kelly_fraction", "pair_size_cap")
        assert _function_calls(backtester, "_simulate_at_discount", "pair_size_cap")
        # ... each handing it the pair's type and the per-trade cap alone
        # (the backtest's cap is its simulation's own)
        for module, func, args in (
                (strategy, "_evaluate_size", ["pair.pair_type", "settings.size_cap"]),
                (config, "max_kelly_fraction", ["pair_type", "settings.size_cap"]),
                (seller, "_trim_one", ["pair_type", "settings.size_cap"]),
                (backtester, "_simulate_at_discount", ["pair_type", "cap"]),
                (backtester, "_kelly_trim", ["first.pair_type", "cap"])):
            calls = _call_nodes(module, func, "pair_size_cap")
            assert len(calls) == 1, (module.__name__, func)
            assert [ast.unparse(a) for a in calls[0].args] == args, (module.__name__, func)
            assert not calls[0].keywords, (module.__name__, func)
        # The warning a change of settings gets compares the cap a held
        # time-series pair is trimmed to, before and after
        calls = _call_nodes(config, "rebalance_change_warnings", "pair_size_cap")
        assert sorted(ast.unparse(c) for c in calls) == [
            "pair_size_cap('time_series', current.size_cap)",
            "pair_size_cap('time_series', proposed.size_cap)"]
        # Every module calls config's own definition, bound by name
        for module in (strategy, seller, backtester):
            assert module.pair_size_cap is config.pair_size_cap, module.__name__

    @pytest.mark.parametrize("k", [0.6, 0.75, 0.8, 0.95])
    def test_every_path_caps_a_time_series_pair_at_the_per_trade_cap(self, k):
        # At every cell of the size-cap grid: the one definition gives a
        # time-series pair the per-trade cap itself and any other type 0, the
        # affordability bound is that cap under 1 - k, and the live sizer
        # stakes min(cap, Kelly's own share) (the backtest and the live trim
        # call the same definition with the same two arguments, pinned above)
        grid = [round(config.SIZE_CAP_STEP * steps, 2)
                for steps in range(1, round(1 / config.SIZE_CAP_STEP) + 1)]
        assert len(grid) == 20 and grid[-1] == 1.0
        pair = make_pair(pA=0.30, pB=0.85, nA=0.70, nB=0.15, pair_type="time_series")
        uncapped = compute_trade(pair, 1_000_000, settings=_live(k=k, cap=1.0))
        for cap in grid:
            settings = _live(k=k, cap=cap)
            assert config.pair_size_cap("time_series", settings.size_cap) == cap
            for other in ("same_title", "unknown", ""):
                assert config.pair_size_cap(other, settings.size_cap) == 0.0, (other, cap)
                assert config.max_kelly_fraction(other, settings) == 0.0, (other, cap)
            assert config.max_kelly_fraction("time_series", settings) == min(
                cap, round(1.0 - k, 12))
            spec = compute_trade(pair, 1_000_000, settings=settings)
            if uncapped is None:
                # No positive Kelly share at this k, whatever the cap
                assert spec is None, (k, cap)
                continue
            assert spec.kelly_fraction == pytest.approx(min(cap, uncapped.kelly_fraction)), (
                k, cap)

    def test_ast_add_ons_size_through_held_pair_fraction(self):
        # config.held_pair_fraction is the ONE definition of an add-on's size,
        # read by the sizer where every other gate is, for the pair
        # scanner.pair_held names (by type, never truthiness)
        assert _function_calls(strategy, "_evaluate_size", "held_pair_fraction")
        assert _function_calls(strategy, "_evaluate_size", "pair_held")
        # ... and the backtest sizes its add-ons through the same definition:
        # its own check of a pair already at its share, then the live sizer
        # itself, handed the held pair (the backtest's stake) on the pair
        assert _function_calls(backtester, "_simulate_at_discount", "held_pair_fraction")
        assert _function_calls(backtester, "_size_trade", "_candidate_pair")
        [candidate] = _call_nodes(backtester, "_candidate_pair", "CandidatePair")
        assert [ast.unparse(k.value) for k in candidate.keywords if k.arg == "held"] == ["held"]
        [held_pair] = _call_nodes(backtester, "_held_pair", "HeldPair")
        assert {k.arg: ast.unparse(k.value) for k in held_pair.keywords
                if k.arg in ("value_dollars", "fees_dollars")} == {
            "value_dollars": "stake", "fees_dollars": "0.0"}
        # The portfolio step tells an add-on by the same reader, and only one
        # whose held pair is the spec's own markets and sides ...
        assert _function_calls(strategy, "select_portfolio", "pair_held")
        assert _function_calls(strategy, "select_portfolio", "matches")
        # ... and the finder checks an add-on's sides through HeldPair.matches
        assert _function_calls(scanner, "find_time_series_pairs", "matches")

    def test_ast_every_sizer_budgets_through_kelly_budget(self):
        # config.kelly_budget is the ONE rule for what a trade may spend (a
        # share of the portfolio value, never more than the cash), and
        # config.leg_cash_cents the ONE dollars -> whole cents rounding of what
        # an order leg draws, so the sizer, enrichment's depth bound, the
        # portfolio walk and the shard funder cannot disagree
        assert _function_calls(strategy, "_evaluate_size", "kelly_budget")
        assert _function_calls(config, "max_affordable_pairs", "kelly_budget")
        # Enrichment's "cash binds" test, which the backtest also counts its
        # cash-bound skips by
        assert _function_calls(scanner, "_enrich_pair", "_cash_binds")
        assert _function_calls(scanner, "_cash_binds", "kelly_budget")
        assert _function_calls(backtester, "_size_trade", "_cash_binds")
        # The backtest budgets through the live sizer itself: each Monday's
        # portfolio value (cash plus open trades at market,
        # backtester._open_value) and the running cash, in whole cents, go to
        # strategy.compute_trade (over a walked book when there is one), so
        # the budget is _evaluate_size's kelly_budget above; the backtest
        # names no budget rule of its own
        assert _function_calls(backtester, "_simulate_at_discount", "_size_trade")
        assert _backtest_sizing_problems(inspect.getsource(backtester)) == []
        assert "kelly_budget" not in {
            n.id if isinstance(n, ast.Name) else getattr(n, "attr", getattr(n, "name", None))
            for n in ast.walk(ast.parse(inspect.getsource(backtester)))
            if isinstance(n, (ast.Name, ast.Attribute, ast.alias))}
        # The sizer and enrichment hand the cash on to the one count helper
        for module, func in ((strategy, "_evaluate_size"),
                             (scanner, "_enrich_pair")):
            [value] = _keyword_values(module, func, "max_affordable_pairs", "cash_cents")
            assert isinstance(value, ast.Name) and value.id == "cash_cents", func
        # The sizer passes the cash to every size it evaluates
        for func in ("compute_trade", "_solve_marginal_size"):
            for value in (_keyword_values(strategy, func, "_evaluate_size", "cash_cents")
                          + _keyword_values(strategy, func, "_solve_marginal_size",
                                            "cash_cents")):
                assert isinstance(value, ast.Name) and value.id == "cash_cents", func
        # ... and the pair's own k, the one compute_trade read (strategy.pair_k)
        handed = 0
        for func in ("compute_trade", "_solve_marginal_size", "_halving_search",
                     "_holds_kelly_share"):
            for callee in ("_evaluate_size", "_solve_marginal_size", "_halving_search",
                           "_holds_kelly_share"):
                for value in _keyword_values(strategy, func, callee, "k"):
                    assert isinstance(value, ast.Name) and value.id == "k", (func, callee)
                    handed += 1
        assert handed == 9, handed
        # The portfolio walk shrinks rather than skips, and spends whole cents
        # rounded the way the shard funder rounds them
        assert _function_calls(strategy, "select_portfolio", "_shrink_to_cash")
        assert _function_calls(strategy, "select_portfolio", "_cash_need")
        assert _function_calls(strategy, "_cash_need", "leg_cash_cents")
        assert _function_calls(strategy, "_order_cash_cents", "leg_cash_cents")
        assert _function_calls(trader, "_required_cents_by_shard", "leg_cash_cents")
        # An order's limit comes from the one definition (TS-08)
        assert _function_calls(strategy, "_order_cash_cents", "v2_effective_cap")
        assert _function_calls(strategy, "compute_trade", "_order_cash_cents")
        assert _function_calls(strategy, "_spec_at_count", "_order_cash_cents")
        # A smaller size is verified, never inferred: its own fill, its own
        # reachability, and the same price write-back compute_trade uses
        assert _function_calls(strategy, "_shrink_to_cash", "_spec_at_count")
        assert _function_calls(strategy, "_spec_at_count", "prefix_fill_prices")
        assert _function_calls(strategy, "_spec_at_count", "_reachable_contracts")
        # ... and its expected value priced by the sizer's own p helper
        assert _function_calls(strategy, "_spec_at_count", "_kelly_p_at")
        assert _function_calls(strategy, "_spec_at_count", "_priced_pair")
        assert _function_calls(strategy, "compute_trade", "_priced_pair")

    def test_ast_the_live_run_sizes_on_portfolio_value_and_spends_cash(self):
        # Both run modes hand enrichment and the sizer the portfolio value AND
        # the cash, and the portfolio walk the cash alone. A dropped cash_cents
        # would budget every trade as if the whole portfolio value were cash,
        # and a swapped pair would size on the cash and spend the value
        for func in ("_run_prod", "_run_dev"):
            for callee, index in (("enrich_with_orderbook_prices", 2),
                                  ("_compute_trade_specs", 1)):
                [call] = _call_nodes(main, func, callee)
                bankroll = call.args[index]
                assert isinstance(bankroll, ast.Name), (func, callee)
                assert bankroll.id == "portfolio_value_cents", (func, callee)
                [cash] = [k.value for k in call.keywords if k.arg == "cash_cents"]
                assert isinstance(cash, ast.Name) and cash.id == "cash_cents", (func, callee)
            [walk] = _call_nodes(main, func, "select_portfolio")
            assert isinstance(walk.args[1], ast.Name), func
            assert walk.args[1].id == "cash_cents", func
            # The pairs table shows the selected spec, a shrunk one included
            assert _function_calls(main, func, "_display_specs"), func
        # The sizer passes the cash on to every trade it sizes
        [value] = _keyword_values(main, "_compute_trade_specs", "compute_trade", "cash_cents")
        assert isinstance(value, ast.Name) and value.id == "cash_cents"
        # Production reads its portfolio value from the one balance read, never
        # from the cash-only variant
        assert _function_calls(main, "_run_prod", "read_account_balance")
        assert _function_calls(main, "_run_prod", "_bankroll_cents")
        assert not _function_calls(main, "_run_prod", "verify_auth")

    def test_ast_add_ons_size_on_the_portfolio_value_before_the_budget(self):
        # The sizer turns the capped fraction into held_pair_fraction's (the
        # held pair's stake, its worth at today's prices plus the fees paid
        # for it, against the portfolio value) BEFORE the budget reads it,
        # and names every refusal once
        assert _add_on_sizing_problems(inspect.getsource(strategy)) == []
        assert _refusal_line_problems(inspect.getsource(strategy)) == []
        # The refusal check prices through the same sizer, with the same cash
        # and at the same k
        [value] = _keyword_values(strategy, "_holds_kelly_share", "_evaluate_size",
                                  "cash_cents")
        assert isinstance(value, ast.Name) and value.id == "cash_cents"
        [k_value] = _keyword_values(strategy, "_holds_kelly_share", "_evaluate_size", "k")
        assert isinstance(k_value, ast.Name) and k_value.id == "k"
        [refusal] = _keyword_values(strategy, "_holds_kelly_share", "_evaluate_size",
                                    "refusal_out")
        assert isinstance(refusal, ast.Name) and refusal.id == "refusal"

    def test_ast_the_add_on_checks_catch_their_mutants(self):
        # The two checks above, run on changed copies of strategy.py: each
        # change sizes or reports an add-on wrongly and must be caught
        source = inspect.getsource(strategy)
        share = ("kelly_fraction_capped = held_pair_fraction(\n"
                 "            kelly_fraction_capped, held.stake_dollars, "
                 "portfolio_value_cents / 100.0)")
        assert source.count(share) == 1
        budget = ("budget_dollars = kelly_budget(portfolio_value_cents / 100.0, "
                  "kelly_fraction_capped, cash)")
        assert source.count(budget) == 1
        refusal = ("    if min_payoff <= PRICE_EPSILON:\n"
                   "        _log_no_size(pair, settings, level=info)\n"
                   "        _log_no_add_on(pair, settings, holds_kelly_share=False,\n"
                   "                       portfolio_value_cents=portfolio_value_cents, "
                   "level=info)\n")
        assert source.count(refusal) == 1
        unnamed = "        _log_no_size(pair, settings, level=info)\n"
        assert source.count(unnamed) == 5
        no_k = ('            logging.log(info, "No k for %s (%s): not sized", '
                "pair_full_name(pair),\n")
        assert source.count(no_k) == 1
        cash = "settings, k=k, cash_cents=cash_cents),"
        assert source.count(cash) == 2
        type_refusal = (
            '    if pair.pair_type != "time_series":\n'
            "        # Named by its title, or by its tickers when it has none, without raising\n"
            "        logging.warning(\n"
            '            "Pair %s not sized: its type is %r, not a time-series pair, and the bot "\n'
            '            "trades time-series pairs only", pair_log_name(pair), pair.pair_type)\n'
            "        return None\n")
        assert source.count(type_refusal) == 1
        resolve = "    settings = live_settings() if settings is None else settings\n"
        assert source.count(resolve) == 1
        not_tradeable = ("    if not pair.tradeable:\n"
                         "        _log_no_add_on(pair, settings, holds_kelly_share=False,\n"
                         "                       portfolio_value_cents=portfolio_value_cents, "
                         "level=info)\n"
                         "        return None\n")
        assert source.count(not_tradeable) == 1
        sizing = {
            "fed the cash": source.replace(share, share.replace(
                "portfolio_value_cents / 100.0", "cash_cents / 100.0")),
            "fed the cost": source.replace(share, share.replace(
                "held.stake_dollars", "held.cost_dollars")),
            "fed the worth without the fees": source.replace(share, share.replace(
                "held.stake_dollars", "held.value_dollars")),
            "result unused": source.replace(share, share.replace(
                "kelly_fraction_capped = held_pair_fraction", "share = held_pair_fraction")),
            "budget on the uncapped f": source.replace(budget, budget.replace(
                "kelly_fraction_capped, cash", "kelly_fraction, cash")),
        }
        for name, mutant in sizing.items():
            assert mutant != source, name
            assert _add_on_sizing_problems(mutant), name
        refusals = {
            "a silent refusal": source.replace(refusal, "    if min_payoff <= PRICE_EPSILON:\n"),
            # With per-category k on, a new pair no size fits there would
            # then be turned down with no line
            "a size turned down naming no k": source.replace(
                refusal, refusal.replace(unnamed, "")),
            "the no-size line after the add-on line": source.replace(
                refusal, "    if min_payoff <= PRICE_EPSILON:\n"
                + refusal.split(unnamed)[1] + unnamed),
            "the no-size line before the k is checked": source.replace(
                no_k, unnamed.replace("        ", "            ") + no_k),
            "the no-size line handed no settings": source.replace(
                refusal, refusal.replace("_log_no_size(pair, settings, ",
                                         "_log_no_size(pair, None, ")),
            "the cash not handed on": source.replace(cash, "settings, k=k),", 1),
            # An add-on of another type would then get an add-on line, or be
            # sized, before it is refused
            "no type refusal": source.replace(type_refusal, ""),
            "a silent type refusal": source.replace(
                type_refusal, '    if pair.pair_type != "time_series":\n        return None\n'),
            "the type refusal on the add-on line": source.replace(
                type_refusal, '    if pair.pair_type != "time_series":\n'
                "        _log_no_add_on(pair, settings, holds_kelly_share=False,\n"
                "                       portfolio_value_cents=portfolio_value_cents)\n"
                "        return None\n"),
            "the type refusal after the settings": source.replace(type_refusal, "").replace(
                resolve, resolve + type_refusal),
            "the type refusal after the tradeable check": source.replace(
                type_refusal, "").replace(not_tradeable, not_tradeable + type_refusal),
        }
        for name, mutant in refusals.items():
            assert mutant != source, name
            assert _refusal_line_problems(mutant), name

    def test_ast_the_live_run_values_held_pairs_at_market(self):
        # main._run_prod: held_pairs gets the whole market map, the at-cap
        # drop reads the pair's stake (worth plus fees paid) against the
        # portfolio value, and the positions value is checked once before
        # any held pair is found
        assert _live_held_pair_problems(inspect.getsource(main)) == []

    def test_ast_the_live_run_check_catches_its_mutants(self):
        # The check above, run on a small copy of _run_prod's add-on steps and
        # on changed copies of it (main.py itself is read by the pin above)
        shape = (
            "def _run_prod(client, settings):\n"
            "    account = read_account_balance(client)\n"
            "    cash_cents = sum(account.shard_cash_cents.values())\n"
            "    portfolio_value_cents = _bankroll_cents(cash_cents, "
            "account.positions_value_cents)\n"
            "    held_listing = {}\n"
            "    held_positions = get_held_positions(client, complete_out=held_listing)\n"
            "    checked = _checked_positions_value(held_positions, held_listing)\n"
            "    held_tickers = set(held_positions)\n"
            "    held_labels = {}\n"
            "    markets = fetch_open_events_with_markets(client)\n"
            "    held_ladders = resolve_held_ladders(client, markets, held_tickers, "
            "labels_out=held_labels)\n"
            "    markets_by_ticker = {m.ticker: m for m in markets}\n"
            "    add_on_pairs = held_pairs(held_positions, held_labels, markets_by_ticker)\n"
            "    full = {key for key, pair in add_on_pairs.items()\n"
            "            if held_pair_fraction(settings.size_cap, pair.stake_dollars,\n"
            "                                  portfolio_value_cents / 100) <= 0}\n"
            "    add_on_tickers = {ticker for key in add_on_pairs for ticker in key}\n"
            "    blocked_tickers = held_tickers - add_on_tickers\n"
            "    markets = [m for m in markets if m.ticker not in blocked_tickers]\n")
        assert _live_held_pair_problems(shape) == []
        build_map = "    markets_by_ticker = {m.ticker: m for m in markets}\n"
        drop = "    markets = [m for m in markets if m.ticker not in blocked_tickers]\n"
        check = "    checked = _checked_positions_value(held_positions, held_listing)\n"
        mutants = {
            "held_pairs handed the cash": shape.replace(
                "held_labels, markets_by_ticker)", "held_labels, cash_cents)"),
            "the map built after the drop": shape.replace(build_map, "").replace(
                drop, drop + build_map),
            "the map built from the held markets": shape.replace(
                "for m in markets}", "for m in held_positions}"),
            "the at-cap drop on the cost": shape.replace(
                "pair.stake_dollars", "pair.cost_dollars"),
            "the at-cap drop without the fees": shape.replace(
                "pair.stake_dollars", "pair.value_dollars"),
            "the at-cap drop on the cash": shape.replace(
                "portfolio_value_cents / 100) <= 0", "cash_cents / 100) <= 0"),
            "no positions check": shape.replace(check, ""),
            "the check before the read": shape.replace(check, "").replace(
                "    held_listing = {}\n", "    held_listing = {}\n" + check),
        }
        for name, mutant in mutants.items():
            assert mutant != shape, name
            assert _live_held_pair_problems(mutant), name

    def test_ast_the_volume_cap_has_one_reading_and_its_readers(self):
        # C7: the volume ahead of each checkpoint is read only by LegQuotes
        # itself (volume_cap_at, the one reading of the cap) and by the one
        # writer's count of unreadable markets; the cap is asked only where a
        # buy or a sale is sized: the buy books (_books_for), the buy limit
        # (_volume_limit), the sale ladder and the gate of the count of the
        # sales it held back (_volume_capped_leg)
        import importlib
        import pkgutil

        import kalshi_betting

        names = sorted(m.name for m in pkgutil.iter_modules(kalshi_betting.__path__))
        callers: set = set()
        readers: dict[str, set] = {"volume_ahead_checkpoints": set(), "volume_share": set()}
        for name in names:
            module = importlib.import_module(f"kalshi_betting.{name}")
            tree = ast.parse(inspect.getsource(module))
            for func in ast.walk(tree):
                if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for sub in ast.walk(func):
                    if (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
                            and sub.func.attr == "volume_cap_at"):
                        callers.add((name, func.name))
                    if (isinstance(sub, ast.Attribute) and sub.attr in readers
                            and isinstance(sub.ctx, ast.Load)):
                        readers[sub.attr].add((name, func.name))
        assert callers == {("backtester", "sale_ladder"), ("backtester", "_books_for"),
                           ("backtester", "_volume_limit"),
                           ("backtester", "_volume_capped_leg")}
        # ... and volume_ahead_at, the report-only reading a trade's
        # volume_share is taken from (C8), which decides nothing
        assert readers["volume_ahead_checkpoints"] == {
            ("backtester", "volume_cap_at"), ("backtester", "__reduce__"),
            ("backtester", "__eq__"), ("backtester", "_attach_leg_quotes"),
            ("backtester", "volume_ahead_at")}
        assert readers["volume_share"] == {
            ("backtester", "volume_cap_at"), ("backtester", "__init__"),
            ("backtester", "__reduce__"), ("backtester", "__eq__"),
            ("backtester", "_simulate_at_discount")}
        # Sized by the live code where the cap binds: the one-level book only
        # in _size_trade, and the cut only through _cut_levels
        assert _function_calls(backtester, "_size_trade", "_capped_at")
        assert _function_calls(backtester, "_size_trade", "_volume_limit")
        assert _function_calls(backtester, "_books_for", "_cut_levels")
        assert _function_calls(backtester, "sale_ladder", "_cut_levels")
        assert _function_calls(backtester, "_leg_quotes", "_volume_ahead")
        for caller in ("_prepare_entries", "_sweep_from_candidates"):
            (value,) = _keyword_values(backtester, caller, "_attach_leg_quotes",
                                       "volume_share")
            assert ast.unparse(value) == "candidates.max_volume_share", caller
        assert _function_calls(backtester, "_prepare_candidates", "_resolve_max_volume_share")
        assert _function_calls(backtester, "run_backtest_sweep", "_resolve_max_volume_share")

    def test_ast_the_stale_quote_check_has_one_test_and_three_readers(self):
        # C6: a backtest entry, sale or Kelly trim needs each market's quote
        # to have moved recently. One test, backtester._quote_is_fresh, read
        # in exactly three places anywhere in the package: Pass 1b's Kelly
        # gate, the checkpoint sale value and the Kelly trim's fresh bids.
        # The moved times and the limit it reads are read nowhere else but
        # LegQuotes itself (and the gate's skip-count line, the limit only).
        import importlib
        import pkgutil

        import kalshi_betting

        names = sorted(m.name for m in pkgutil.iter_modules(kalshi_betting.__path__))
        callers: set = set()
        readers: dict[str, set] = {"moved_checkpoints": set(), "stale_max_age": set()}
        for name in names:
            module = importlib.import_module(f"kalshi_betting.{name}")
            tree = ast.parse(inspect.getsource(module))
            for func in ast.walk(tree):
                if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for sub in ast.walk(func):
                    if isinstance(sub, ast.Call):
                        fn = sub.func
                        called = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", None)
                        if called == "_quote_is_fresh":
                            callers.add((name, func.name))
                    if (isinstance(sub, ast.Attribute) and sub.attr in readers
                            and isinstance(sub.ctx, ast.Load)):
                        readers[sub.attr].add((name, func.name))
        assert callers == {("backtester", "_simulate_at_discount"),
                           ("backtester", "_position_sale_value"),
                           ("backtester", "_fresh_bids"),
                           # ... and the gate of the walk's count-only revaluations
                           ("backtester", "_stale_unpaid_leg")}
        assert _function_calls(backtester, "_simulate_at_discount", "_stale_unpaid_leg")
        # ... and quote_age_at, the report-only age a trade's row shows (C8)
        assert readers["moved_checkpoints"] == {("backtester", "_quote_is_fresh"),
                                                ("backtester", "__reduce__"),
                                                ("backtester", "__eq__"),
                                                ("backtester", "quote_age_at")}
        assert readers["stale_max_age"] == {("backtester", "_quote_is_fresh"),
                                            ("backtester", "__init__"),
                                            ("backtester", "__reduce__"),
                                            ("backtester", "__eq__"),
                                            ("backtester", "_simulate_at_discount")}
        # The quotes carry the run's limit: written by the one quote builder,
        # from the one writer of "leg_quotes", from the run's resolved limit
        assert _function_calls(backtester, "_leg_quotes", "_moved_ts")
        assert _function_calls(backtester, "_prepare_candidates",
                               "_resolve_stale_quote_max_age")
        assert _function_calls(backtester, "run_backtest_sweep", "_resolve_stale_quote_max_age")
        for caller in ("_prepare_entries", "_sweep_from_candidates"):
            (value,) = _keyword_values(backtester, caller, "_attach_leg_quotes",
                                       "stale_max_age")
            assert ast.unparse(value) == "candidates.stale_quote_max_age", caller
        (value,) = _keyword_values(backtester, "_attach_leg_quotes", "_leg_quotes",
                                   "stale_max_age")
        assert ast.unparse(value) == "stale_max_age"

    def test_ast_open_trades_are_valued_through_one_definition(self):
        # The backtest values an open trade at market from the quotes the one
        # writer, _attach_leg_quotes, puts on each entry record under
        # "leg_quotes", which Pass 1b alone reads (into BacktestTrade.marks):
        # the key is spelled only in those two functions, anywhere in the
        # package. Both callers that release candles call the writer first.
        import importlib
        import pkgutil

        import kalshi_betting

        names = sorted(m.name for m in pkgutil.iter_modules(kalshi_betting.__path__))
        modules = [kalshi_betting] + [importlib.import_module(f"kalshi_betting.{n}")
                                      for n in names]
        homes = {(module.__name__, owner)
                 for module in modules
                 for owner, _line in _key_homes(ast.parse(inspect.getsource(module)),
                                                "leg_quotes")}
        writer = ("kalshi_betting.backtester", "_attach_leg_quotes")
        reader = ("kalshi_betting.backtester", "_simulate_at_discount")
        assert homes == {writer, reader}
        assert _function_calls(backtester, "_prepare_entries", "_attach_leg_quotes")
        assert _function_calls(backtester, "_sweep_from_candidates", "_attach_leg_quotes")
        # One quote read at a checkpoint (_leg_mark, for _open_value and
        # _open_leg_stake) and one day-end path (_open_value_path): a quote is
        # read only there. The equity curve,
        # the dashboard's per-type lines and its risk-free hurdle reach the
        # path through _carry_steps / _value_steps.
        tree = ast.parse(inspect.getsource(backtester))
        readers: dict[str, set] = {"at_checkpoint": set(), "day_values": set()}
        for func in ast.walk(tree):
            if isinstance(func, ast.FunctionDef):
                for sub in ast.walk(func):
                    if (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
                            and sub.func.attr in readers):
                        readers[sub.func.attr].add(func.name)
        assert readers == {"at_checkpoint": {"_leg_mark"},
                           "day_values": {"_open_value_path"}}
        # Both checkpoint valuations read a leg's quote through _leg_mark: a
        # whole trade (_open_value) and one lone leg (_open_leg_stake)
        assert _function_calls(backtester, "_open_value", "_leg_mark")
        assert _function_calls(backtester, "_open_leg_stake", "_leg_mark")
        assert _function_calls(backtester, "_carry_steps", "_open_value_path")
        assert _function_calls(backtester, "_value_steps", "_open_value_path")
        assert _function_calls(backtester, "_build_equity_curve", "_carry_steps")
        assert _function_calls(dashboard, "_return_by_trade_type", "_value_steps")
        assert _function_calls(dashboard, "_carried_on_days", "_carry_steps")
        assert _function_calls(dashboard, "_rf_hurdle", "_carried_on_days")
        # Pass 2 values open trades only through _open_value: the portfolio
        # value and the held stake (pinned in detail by
        # _backtest_add_on_problems)
        assert _function_calls(backtester, "_simulate_at_discount", "_open_value")
        # Selling early: the sell rule reads a market's bid, paid-out marker
        # and modeled bid ladder in one place, _position_sale_value, which walks the
        # ladder through _ladder_average; the ladder is built only by
        # LegQuotes.sale_ladder, from the bid it is handed. Every check the
        # sell rule reads — the checkpoint and the daily checks before it
        # (TAKE_PROFIT_HOLD_DAYS) — comes from _hold_readings, the sell rule's
        # one caller of _position_sale_value, and the walk's sales, its quick test at a
        # checkpoint with no candidate (_position_sells), the shortcut that
        # replays them (_sale_reach) and the reading of a run's own sales
        # (_sale_cover) all decide through
        # _reached_every_day, which tests every check with _sells_at: the
        # shortcut tests exactly the rule the walk applies. This checks which
        # function calls which; the behaviour tests (TestSaleNeedsDaysInARow)
        # pin how many days a site checks.
        # The Kelly trim reads the same two things through functions of its
        # own: _fresh_bids (both sides' bids of both markets, for the chance
        # the pair pays and its sale value at the best bids), _lone_leg (which
        # paid-out markers make a lone leg the trim sells), and _kelly_trim,
        # whose net_sale prices a part sale through _position_sale_value, so a
        # trim and a take-profit sale walk one ladder with one fee rule
        sale_readers: dict[str, set] = {"bid_at_checkpoint": set(), "paid_at_checkpoint": set(),
                                        "sale_ladder": set(), "_position_sale_value": set(),
                                        "_sells_at": set()}
        for func in ast.walk(tree):
            if isinstance(func, ast.FunctionDef):
                for sub in ast.walk(func):
                    if not isinstance(sub, ast.Call):
                        continue
                    fn = sub.func
                    name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", None)
                    if name in sale_readers:
                        sale_readers[name].add(func.name)
        assert sale_readers == {"bid_at_checkpoint": {"_position_sale_value", "_fresh_bids"},
                                # ... and the gate of the stale-quote check's
                                # count-only revaluations (C6), which decides nothing
                                "paid_at_checkpoint": {"_position_sale_value",
                                                       "_stale_unpaid_leg",
                                                       # ... and the volume cap's (C7)
                                                       "_volume_capped_leg",
                                                       # ... and the lone-leg trim's test
                                                       "_lone_leg"},
                                "sale_ladder": {"_position_sale_value"},
                                "_position_sale_value": {"_hold_readings", "_kelly_trim",
                                                         "net_sale"},
                                "_sells_at": {"_hold_readings", "_reached_every_day"}}
        assert _function_calls(backtester, "_position_sale_value", "_ladder_average")
        ladder_builders = {func.name for func in ast.walk(tree)
                           if isinstance(func, ast.FunctionDef)
                           and any(isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
                                   and sub.func.id == "bid_ladder" for sub in ast.walk(func))}
        assert ladder_builders == {"sale_ladder"}
        assert not hasattr(backtester, "_trade_sale_value")
        for func in ("_simulate_at_discount", "_position_sells", "_sale_reach"):
            assert _function_calls(backtester, func, "_hold_readings"), func
            assert _function_calls(backtester, func, "_reached_every_day"), func
        assert _function_calls(backtester, "_sale_cover", "_reached_every_day")
        assert _function_calls(backtester, "_simulate_at_discount", "_position_sells")
        for func in ("_simulate_at_discount", "_sale_reach"):
            assert _function_calls(backtester, func, "_positions"), func
        # Trimming to Kelly: the walk decides every trim through _kelly_trim
        # (called in one place, its planned_trims), which takes the chance
        # the pair pays, the count to sell and the pair's cap from the
        # functions live code can import (config.held_pair_kelly_prob,
        # kelly_trim_count, pair_size_cap), and the walk records a part sale
        # through _split_trade and _sold_copy
        trim_callers = {func.name for func in ast.walk(tree)
                        if isinstance(func, ast.FunctionDef)
                        and any(isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
                                and sub.func.id == "_kelly_trim" for sub in ast.walk(func))}
        assert trim_callers == {"_simulate_at_discount", "planned_trims"}
        # ... handed the checkpoint's own date and value, its settings (read
        # once for that date, day_settings = settings_on(d): the run's k, or
        # that day's per-category k table) and the run's own cap, and decided
        # before the valuation the day's purchases are sized on (the one
        # checkpoint_value assignment)
        walk = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == "_simulate_at_discount")
        [decided, counted, capped] = _calls_to(walk, "_kelly_trim")
        assert [ast.unparse(arg) for arg in decided.args] == [
            "position", "d", "value", "day_settings", "cap"]
        # ... and, in a model replay, that day's forecast for the pair
        # (trim_p, None with no model)
        assert [ast.unparse(kw) for kw in decided.keywords] == ["model_p=trim_p"]
        # The second call only counts the trims the stale-quote check held
        # back, and the third those the volume cap cut or held back: the same
        # arguments with that one check skipped, read for nothing but the count
        for call, skipped in ((counted, "stale_check=False"), (capped, "volume_cap=False")):
            assert [ast.unparse(arg) for arg in call.args] == [
                ast.unparse(arg) for arg in decided.args]
            assert [ast.unparse(kw) for kw in call.keywords] == [skipped, "model_p=trim_p"]
        plans = _calls_to(walk, "planned_trims")
        assert sorted(ast.unparse(call) for call in plans) == [
            "planned_trims(d, value, open_now, day_settings)",
            "planned_trims(d, value_before_trims, open_trades, day_settings)",
            "planned_trims(d, value_before_trims, open_trades, day_settings)"]
        # The settings planned_trims hands every decision are its own
        # day_settings, the walk's one read of that checkpoint's settings
        planner = next(node for node in ast.walk(walk) if isinstance(node, ast.FunctionDef)
                       and node.name == "planned_trims")
        assert [arg.arg for arg in planner.args.args] == [
            "d", "value", "open_now", "day_settings"]
        assert [ast.unparse(node.value) for node in ast.walk(walk)
                if isinstance(node, ast.Assign)
                and [ast.unparse(target) for target in node.targets] == ["day_settings"]] == [
            "settings_on(d)"]
        valued = [node.lineno for node in ast.walk(walk) if isinstance(node, ast.Assign)
                  and ast.unparse(node.targets[0]) == "checkpoint_value"
                  and ast.unparse(node.value) != "cash"]
        sells = [call.lineno for call in _calls_to(walk, "sell")]
        trims = [call.lineno for call in _calls_to(walk, "trim")]
        # In each branch of the loop: sell, then trim; and at a checkpoint
        # with candidates, both before the valuation
        assert len(valued) == 1 and len(sells) == 2 and len(trims) == 2
        assert sells[0] < trims[0] < sells[1] < trims[1] < valued[0]
        for shared in ("held_pair_kelly_prob", "kelly_trim_count", "pair_size_cap",
                       "_fresh_bids", "_exact_pair", "_last_bought_first", "fee_per_pair_approx",
                       "_lone_leg"):
            assert _function_calls(backtester, "_kelly_trim", shared), shared
        # ... the chance priced by config.held_pair_win_prob at the pair's k
        assert backtester.held_pair_kelly_prob is config.held_pair_kelly_prob
        assert _function_calls(config, "held_pair_kelly_prob", "held_pair_win_prob")
        # A lone leg (its earlier market paid out $0) is trimmed by the same
        # rule: _fresh_bids reads the paid-out market at its settlement price
        # (config.settled_bids, which the live trim reads too) once _lone_leg
        # says it is one, and only the open market is held to the stale-quote check
        assert backtester.settled_bids is config.settled_bids
        for helper in ("_lone_leg", "settled_bids", "_settled_result", "_quote_is_fresh"):
            assert _function_calls(backtester, "_fresh_bids", helper), helper
        # The four quotes go in as the forecast reads them: each market's YES
        # ask, then its NO ask, an ask being 1 minus the other side's bid.
        # Swapping two of them can keep the mid spread and still misread a
        # crossed book, so the order is pinned as written
        trim_rule = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                         and node.name == "_kelly_trim")
        [forecast] = _calls_to(trim_rule, "held_pair_kelly_prob")
        assert [ast.unparse(arg) for arg in forecast.args] == [
            "first.pair_type", "1.0 - no_bid_a", "1.0 - yes_bid_a", "1.0 - no_bid_b",
            "1.0 - yes_bid_b"]
        # ... at the pair's own k: the checkpoint's settings, and the Kalshi
        # category the trade was filed under (its per-category k table row),
        # and the model's forecast for the pair that day in a Models-tab
        # replay (None in every other run)
        assert [(kw.arg, ast.unparse(kw.value)) for kw in forecast.keywords] == [
            ("settings", "settings"), ("category", "first.kalshi_category"),
            ("model_p", "model_p"), ("gap_days", _TRIM_DAYS)]
        unpacked = [node for node in ast.walk(trim_rule) if isinstance(node, ast.Assign)
                    and ast.unparse(node.value) == "bids"]
        assert [ast.unparse(node.targets[0]) for node in unpacked] == [
            "(yes_bid_a, no_bid_a, yes_bid_b, no_bid_b)"]
        for helper in ("_split_trade", "_sold_copy", "_sale_stream"):
            assert _function_calls(backtester, "_simulate_at_discount", helper), helper
        assert _function_calls(backtester, "_split_trade", "_settlement_receipt")
        assert _function_calls(backtester, "_split_trade", "_paid_prices")
        # sold_grid and _sale_reach are the Sell family's one path: no
        # level-only shortcut or reader exists beside them
        assert not hasattr(backtester, "_highest_sale_level")
        assert not hasattr(backtester.SellSweep, "sold_cells")
        # The days rule (sell_min_days): the walk's sales and its quick test
        # at a checkpoint with no candidate both ask _far_enough, the one
        # test, which reads a position's days to maturity from _days_left;
        # the replay that says how many days each level reaches reads them
        # there too
        for func in ("_simulate_at_discount", "_position_sells"):
            assert _function_calls(backtester, func, "_far_enough"), func
        for func in ("_far_enough", "_sale_reach"):
            assert _function_calls(backtester, func, "_days_left"), func

    def test_ast_a_trim_waits_for_a_price_move_through_one_definition(self):
        # With a minimum price move (min_move), the walk asks one
        # question before it sizes a trim: has the pair's total price moved
        # far enough, up or down, since the last trade on it? The answer comes
        # from config's two functions, which live code can import
        # (pair_price_move for the move, price_move_reached for the test), and
        # the two prices from the quote an open trade is valued at: _price_move
        # reads the pair's price at both moments through _pair_price, which
        # reads each leg through _leg_mark, the one reader of a checkpoint quote
        assert backtester.pair_price_move is config.pair_price_move
        assert backtester.price_move_reached is config.price_move_reached
        assert _function_calls(backtester, "planned_trims", "_price_move")
        assert _function_calls(backtester, "planned_trims", "price_move_reached")
        assert _function_calls(backtester, "_price_move", "_pair_price")
        assert _function_calls(backtester, "_price_move", "pair_price_move")
        assert _function_calls(backtester, "_pair_price", "_leg_mark")
        # A position the trim leaves alone has no rise to test
        assert _function_calls(backtester, "_price_move", "_exact_pair")
        # The walk measures every pair's move in one place for a trim
        # (planned_trims) and one for an add-on (_held_pair_move, the same
        # function), and asks before the trim is sized: a pair short of the
        # minimum is never handed to _kelly_trim
        tree = ast.parse(inspect.getsource(backtester))
        rise_callers = {func.name for func in ast.walk(tree)
                        if isinstance(func, ast.FunctionDef)
                        and any(isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
                                and sub.func.id == "_price_move" for sub in ast.walk(func))}
        assert rise_callers == {"_simulate_at_discount", "planned_trims", "_held_pair_move"}
        plan = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
                    and node.name == "planned_trims")
        [measured] = _calls_to(plan, "_price_move")
        [tested] = _calls_to(plan, "price_move_reached")
        # The decision; the calls after it (stale_check=False,
        # volume_cap=False) only count the trims those checks held back
        decided, *_counted = _calls_to(plan, "_kelly_trim")
        assert measured.lineno < tested.lineno < decided.lineno
        assert [ast.unparse(arg) for arg in measured.args] == ["position", "d", "last_trim"]
        assert [ast.unparse(arg) for arg in tested.args] == ["move", "min_move"]
        # ... and the trim that is carried out notes its checkpoint, the day
        # the pair's next rise is measured from
        carry_out = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
                         and node.name == "trim")
        noted = [node for node in ast.walk(carry_out) if isinstance(node, ast.Assign)
                 and isinstance(node.targets[0], ast.Subscript)
                 and ast.unparse(node.targets[0].value) == "last_trim"]
        assert [ast.unparse(node.value) for node in noted] == ["d"]
        # The minimum is checked where the other options are, before any
        # entry is scored, and a CapSweep checks it as it is built
        assert _function_calls(backtester, "_simulate_at_discount", "_resolve_min_move")
        cap_sweep = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                         and node.name == "CapSweep")
        built = next(node for node in cap_sweep.body if isinstance(node, ast.FunctionDef)
                     and node.name == "__post_init__")
        assert _calls_to(built, "_resolve_min_move")

    def test_ast_a_trim_waits_days_after_a_trade_through_one_definition(self):
        # The backtest trims a held pair only once enough days have passed since
        # its last trade: config.rebalance_rested (shared with live code) decides,
        # on the day _last_trade_day finds. The price move counts from that same day
        assert backtester.rebalance_rested is config.rebalance_rested
        assert backtester.rebalance_min_days is config.rebalance_min_days
        source = inspect.getsource(backtester)
        tree = ast.parse(source)

        def callers(callee: str) -> set:
            """Names of every function that calls `callee`; a call in a nested function
            counts for the function around it too."""
            return {func.name for func in ast.walk(tree) if isinstance(func, ast.FunctionDef)
                    and _calls_to(func, callee)}

        plan = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
                    and node.name == "planned_trims")
        # planned_trims asks with exactly this call, on the day of the pair's
        # last trade, kept in last_day so a trim records the very wait its
        # gate tested (SweepPoint.rebalance_waits)
        [rested] = _calls_to(plan, "rebalance_rested")
        asked = "rebalance_rested(last_day, d, wait_days)"
        assert ast.unparse(rested) == asked
        [day] = _calls_to(plan, "_last_trade_day")
        # last_day is that day for an exact pair only, and set in one place
        [kept] = [node for node in ast.walk(plan) if isinstance(node, ast.Assign)
                  and [ast.unparse(target) for target in node.targets] == ["last_day"]]
        assert ast.unparse(kept.value) == (
            "_last_trade_day(position, last_trim) if _exact_pair(position) else None")
        assert kept.value.body is day
        # ... so only an exact pair is asked; a pair still waiting is counted and skipped
        [gate] = [node for node in ast.walk(plan) if isinstance(node, ast.If)
                  and any(sub is rested for sub in ast.walk(node.test))]
        assert ast.unparse(gate.test) == ast.unparse(ast.parse(
            f"last_day is not None and not {asked}", mode="eval").body)
        assert [ast.unparse(stmt) for stmt in gate.body] == ["pairs_waiting += 1", "continue"]
        assert not gate.orelse
        # ... right after the day is worked out, in the same loop body
        body = next(node.body for node in ast.walk(plan) if isinstance(node, ast.For)
                    and kept in node.body)
        assert body.index(gate) == body.index(kept) + 1
        # ... after only "Rebalance until" (config.days_left_reached, the first
        # gate: test_ast_rebalance_until_is_the_first_gate_of_a_trim_and_an_add_on),
        # and before the price move or trim size is worked out, so a waiting pair is
        # counted on no other line and adds nothing to cap_free_from
        [near] = _calls_to(plan, "days_left_reached")
        [measured] = _calls_to(plan, "_price_move")
        [tested] = _calls_to(plan, "price_move_reached")
        decided, *_counted = _calls_to(plan, "_kelly_trim")
        assert (near.lineno < kept.lineno < gate.lineno < gate.end_lineno < measured.lineno
                < tested.lineno < decided.lineno)
        # Only the walk asks the rule (for a trim in planned_trims, for an
        # add-on in its own body). It needs no config.trade_day: its
        # checkpoints are already dates
        assert callers("rebalance_rested") == {"_simulate_at_discount", "planned_trims"}
        assert not hasattr(backtester, "trade_day")
        # The price move reads the same day; an add-on to an exact pair reads
        # both through _held_pair_move
        assert callers("_last_trade_day") == {"_simulate_at_discount", "planned_trims",
                                              "_price_move", "_held_pair_move"}
        rise = _def_named(source, "_price_move")
        [since] = _calls_to(rise, "_last_trade_day")
        assert [ast.unparse(arg) for arg in since.args] == ["position", "last_trim"]
        [assigned] = [node for node in ast.walk(rise) if isinstance(node, ast.Assign)
                      and node.value is since]
        assert ast.unparse(assigned.targets[0]) == "last_day"
        then, now = _calls_to(rise, "_pair_price")
        assert [ast.unparse(call.args[1]) for call in (then, now)] == ["last_day", "day"]
        # ... and so does a lone leg's, read on its open market alone (the
        # later one, B) at the same two moments
        assert _calls_to(rise, "_lone_leg")
        leg_then, leg_now = _calls_to(rise, "_leg_mark")
        assert [ast.unparse(call) for call in (leg_then, leg_now)] == [
            "_leg_mark(latest, 1, last_day)", "_leg_mark(latest, 1, day)"]
        # Only _last_trade_day (an exact pair) and _lone_leg_move (a lone leg,
        # whose trades can be of several pairs) read last_trim
        trim_readers = {func.name for func in ast.walk(tree) if isinstance(func, ast.FunctionDef)
                        and any(isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
                                and sub.func.attr == "get"
                                and ast.unparse(sub.func.value) == "last_trim"
                                for sub in ast.walk(func))}
        assert trim_readers == {"_last_trade_day", "_lone_leg_move"}
        # The wait is backtester's own binding, checked by config.rebalance_min_days:
        # by a run that adds or trims before it scores any entry, and by every sweep
        # before its fetch
        resolve = _def_named(source, "_resolve_rebalance_min_days")
        assert ast.unparse(resolve.body[-1]) == (
            "return rebalance_min_days(REBALANCE_MIN_DAYS_SINCE_TRADE)")
        assert len(resolve.body) == 2 and isinstance(resolve.body[0].value, ast.Constant)
        walk = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == "_simulate_at_discount")
        [days] = [node for node in walk.body if isinstance(node, ast.Assign)
                  and ast.unparse(node.targets[0]) == "wait_days"]
        assert ast.unparse(days.value) == (
            "_resolve_rebalance_wait(rebalance_wait_days, add_to_held or trim_to_kelly)")
        # ... which, with no wait asked for, reads that binding only on a run
        # that rebalances, and otherwise checks the wait asked for as the live
        # setting is checked (config.REBALANCE_WAIT_DAYS_CHOICES)
        chosen = _def_named(source, "_resolve_rebalance_wait")
        [unset] = [node for node in chosen.body if isinstance(node, ast.If)
                   and ast.unparse(node.test) == "wait_days is None"]
        assert [ast.unparse(stmt) for stmt in unset.body] == [
            "return _resolve_rebalance_min_days() if rebalances else 0"]
        assert ast.unparse(chosen.body[-1]) == "return wait_days"
        assert "REBALANCE_WAIT_DAYS_CHOICES" in ast.unparse(chosen)
        scored = next(node.lineno for node in walk.body if isinstance(node, ast.Assign)
                      and ast.unparse(node.targets[0]) == "candidates")
        assert days.lineno < scored
        assert [node.lineno for node in ast.walk(walk) if isinstance(node, ast.Assign)
                and ast.unparse(node.targets[0]) == "wait_days"] == [days.lineno]
        sweep = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                     and node.name == "run_backtest_sweep")
        # A statement of the function's own body, so no flag can skip it
        [checked] = [node for node in sweep.body if isinstance(node, ast.Assign)
                     and ast.unparse(node.value) == "_resolve_rebalance_min_days()"]
        [fetched] = _calls_to(sweep, "_prepare_candidates")
        [first_line] = [call for call in _calls_to(sweep, "info")
                        if ast.unparse(call.args[0]).startswith("'Starting backtest")]
        assert checked.lineno < first_line.lineno < fetched.lineno
        # Every other reader of the binding goes through the same check: the
        # walk's wait when none is asked for (_resolve_rebalance_wait), the
        # Rebalance family's own wait (RebalanceSweep.base_wait), the other
        # waits it simulates (_resolve_wait_days), the live-rule clause that
        # names a saved wait only when it differs (_live_rebalance_note) and
        # per-category k's record of the wait its runs used when the run read
        # no saved one (_category_k_results), and the Models tab's record of
        # the same when no settings were saved (_saved_rule)
        assert callers("_resolve_rebalance_min_days") == {
            "_simulate_at_discount", "run_backtest_sweep", "_resolve_rebalance_wait",
            "base_wait", "_resolve_wait_days", "_live_rebalance_note", "_category_k_results",
            "_saved_rule"}
        assert not [node for node in ast.walk(tree) if isinstance(node, ast.Name)
                    and node.id == "REBALANCE_MIN_DAYS_SINCE_TRADE"
                    and isinstance(node.ctx, ast.Load)
                    and not any(func.name == "_resolve_rebalance_min_days"
                                and func.lineno <= node.lineno <= func.end_lineno
                                for func in ast.walk(tree) if isinstance(func, ast.FunctionDef))]

    def test_ast_an_add_on_waits_and_reads_the_move_before_it_is_sized(self):
        # An add-on is a rebalance: in the walk's own body (not a helper inside
        # it), what it adds to is asked first whether it has rested
        # (config.rebalance_rested, on the day of its last trade) and then,
        # with a minimum, whether its price has moved far enough
        # (config.price_move_reached), both before held_pair_fraction sizes it.
        # The day and the move come from _held_pair_move (an exact pair, the
        # trim's own _last_trade_day and _price_move) or _lone_leg_move (a lone
        # leg, its own market's mark), and the move of every add-on made is
        # recorded beside the trims'
        source = inspect.getsource(backtester)
        tree = ast.parse(source)
        walk = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == "_simulate_at_discount")
        own = list(_own_nodes(walk))

        def own_calls(callee: str) -> list:
            calls = [n for n in own if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                     and n.func.id == callee]
            return sorted(calls, key=lambda c: (c.lineno, c.col_offset))

        [near] = own_calls("days_left_reached")
        [pair_move] = own_calls("_held_pair_move")
        [leg_move] = own_calls("_lone_leg_move")
        [rested] = own_calls("rebalance_rested")
        [moved] = own_calls("price_move_reached")
        [share] = own_calls("held_pair_fraction")
        [sized] = own_calls("_size_trade")
        # "Rebalance until" first, before the day and the move are read
        # (test_ast_rebalance_until_is_the_first_gate_of_a_trim_and_an_add_on)
        assert (near.lineno < min(pair_move.lineno, leg_move.lineno)
                <= max(pair_move.lineno, leg_move.lineno) < rested.lineno < moved.lineno
                < share.lineno < sized.lineno)
        assert ast.unparse(rested) == "rebalance_rested(last_day, d, wait_days)"
        assert ast.unparse(moved) == "price_move_reached(add_move, min_move)"
        assert [ast.unparse(arg) for arg in pair_move.args] == [
            "[t for t, _paid in held['trades']]", "d", "last_trim"]
        assert [ast.unparse(arg) for arg in leg_move.args] == ["lone_legs", "d", "last_trim"]
        # Each test holds the add-on back with a count and nothing else
        for call, count in ((near, "adds_near_maturity"), (rested, "adds_waiting"),
                            (moved, "adds_held_back")):
            [gate] = [n for n in own if isinstance(n, ast.If)
                      and any(sub is call for sub in ast.walk(n.test))]
            assert [ast.unparse(stmt) for stmt in gate.body] == [f"{count} += 1", "continue"]
            assert not gate.orelse
        # A move that cannot be read is held back by any minimum
        [gate] = [n for n in own if isinstance(n, ast.If)
                  and any(sub is moved for sub in ast.walk(n.test))]
        assert ast.unparse(gate.test) == (
            "min_move is not None and (add_move is None or not "
            "price_move_reached(add_move, min_move))")
        # The two helpers read the trim's own day and move, and a lone leg's mark
        assert _function_calls(backtester, "_held_pair_move", "_last_trade_day")
        assert _function_calls(backtester, "_held_pair_move", "_price_move")
        assert _function_calls(backtester, "_lone_leg_move", "_leg_mark")
        assert _function_calls(backtester, "_lone_leg_move", "pair_price_move")
        # Every add-on made adds its move to the record move_grid reads
        [recorded] = [n for n in own if isinstance(n, ast.Call)
                      and ast.unparse(n.func) == "moves.append"]
        assert ast.unparse(recorded) == (
            "moves.append(0.0 if add_move is None else add_move)")
        [made] = [n for n in own if isinstance(n, ast.If)
                  and ast.unparse(n.test) == "trade.add_on"]
        assert any(sub is recorded for sub in ast.walk(made))

    def test_ast_rebalance_until_is_the_first_gate_of_a_trim_and_an_add_on(self):
        # "Rebalance until": the walk holds a trim and an add-on back while what
        # it would rebalance is too near maturity, with config.days_left_reached
        # (the test live rebalancing asks in seller._too_near_maturity), on the
        # days _rebalance_days_left works out once. That gate is the first,
        # before the wait and the price move, holds back with a count and
        # nothing else, and every trim and add-on made records the very days it
        # tested. A take-profit sale's minimum of days asks the same test
        assert backtester.days_left_reached is config.days_left_reached
        assert backtester.days_to_maturity is config.days_to_maturity
        assert backtester.REBALANCE_MATURITY_DAYS is config.REBALANCE_MATURITY_DAYS
        source = inspect.getsource(backtester)
        tree = ast.parse(source)
        askers = {func.name for func in ast.walk(tree) if isinstance(func, ast.FunctionDef)
                  and _calls_to(func, "days_left_reached")}
        # ... and RebalanceSweep.maturity_grid's and wait_grid's covers (each
        # nested covers()), about the days of every add-on and trim of a run
        # it already has
        assert askers == {"_simulate_at_discount", "planned_trims", "_far_enough",
                          "maturity_grid", "wait_grid", "covers"}
        # _far_enough is that one call, on _days_left (its docstring, then the return)
        far = _def_named(source, "_far_enough")
        assert isinstance(far.body[0], ast.Expr) and len(far.body) == 2
        assert ast.unparse(far.body[1]) == (
            "return days_left_reached(_days_left(position, day), min_days)")
        # The days: a pair's through _days_left, a lone leg's own market's through
        # config.days_to_maturity, the count a take-profit sale reads
        assert _function_calls(backtester, "_rebalance_days_left", "_days_left")
        assert _function_calls(backtester, "_rebalance_days_left", "days_to_maturity")

        # A trim: the loop over positions first works the days out (a lone
        # leg's are its own market B's) ...
        plan = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
                    and node.name == "planned_trims")
        [loop] = [node for node in ast.walk(plan) if isinstance(node, ast.For)
                  and ast.unparse(node.iter) == "_positions(open_now)"]
        worked, gate, day, waited = loop.body[:4]
        assert ast.unparse(worked) == (
            "left = _rebalance_days_left(position, d, position[0].ticker_b "
            "if _lone_leg(position[0], d) else None)")
        assert [node for node in ast.walk(plan) if isinstance(node, ast.Assign)
                and ast.unparse(node.targets[0]) == "left"] == [worked]
        # ... then tests them, for an exact pair, as the wait does, and counts
        # and skips one too near maturity ...
        [near] = _calls_to(plan, "days_left_reached")
        assert isinstance(gate, ast.If) and any(sub is near for sub in ast.walk(gate.test))
        assert ast.unparse(gate.test) == ast.unparse(ast.parse(
            "_exact_pair(position) and not days_left_reached(left, until_days)",
            mode="eval").body)
        assert [ast.unparse(stmt) for stmt in gate.body] == ["trims_near_maturity += 1",
                                                             "continue"]
        assert not gate.orelse
        # ... before the wait (its day worked out first, then tested)
        assert isinstance(day, ast.Assign) and ast.unparse(day.targets[0]) == "last_day"
        [rested] = _calls_to(plan, "rebalance_rested")
        assert isinstance(waited, ast.If) and any(sub is rested for sub in ast.walk(waited.test))
        # Each sale planned records the days tested, beside its move
        [kept] = [node for node in ast.walk(plan) if isinstance(node, ast.If)
                  and ast.unparse(node.test) == "sale is not None"]
        [recorded] = [node for node in ast.walk(plan) if isinstance(node, ast.Call)
                      and ast.unparse(node.func) == "rebalance_days_left.append"]
        [moved] = [node for node in ast.walk(plan) if isinstance(node, ast.Call)
                   and ast.unparse(node.func) == "moves.append"]
        assert ast.unparse(recorded) == "rebalance_days_left.append(left)"
        assert all(any(sub is call for sub in ast.walk(kept)) for call in (recorded, moved))

        # An add-on, in the walk's own body: the add-on gate first works the
        # days out (a pair's, or a lone leg's own market's) ...
        walk = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == "_simulate_at_discount")
        own = list(_own_nodes(walk))
        [block] = [node for node in own if isinstance(node, ast.If)
                   and ast.unparse(node.test) == "held is not None or lone_legs is not None"
                   and _calls_to(node, "rebalance_rested")]
        worked, gate = block.body[:2]
        assert ast.unparse(worked) == (
            "add_left = _rebalance_days_left([t for t, _paid in held['trades']], d) "
            "if lone_legs is None else _rebalance_days_left("
            "[leg['trade'] for leg in lone_legs], d, lone_legs[0]['ticker'])")
        # ... then tests them, counting and skipping one too near maturity ...
        assert isinstance(gate, ast.If) and ast.unparse(gate.test) == (
            "not days_left_reached(add_left, until_days)")
        assert [ast.unparse(stmt) for stmt in gate.body] == ["adds_near_maturity += 1",
                                                             "continue"]
        assert not gate.orelse
        # ... before the day and move of the wait are read
        later = [call for name in ("_held_pair_move", "_lone_leg_move", "rebalance_rested")
                 for call in _calls_to(block, name)]
        assert len(later) == 3 and all(gate.end_lineno < call.lineno for call in later)
        # The add-on made records the days tested, beside its move
        [made] = [node for node in own if isinstance(node, ast.If)
                  and ast.unparse(node.test) == "trade.add_on"]
        [recorded] = [node for node in own if isinstance(node, ast.Call)
                      and ast.unparse(node.func) == "rebalance_days_left.append"]
        assert ast.unparse(recorded) == "rebalance_days_left.append(add_left)"
        assert any(sub is recorded for sub in ast.walk(made))
        # ... and add_left is set nowhere else but where it starts, unread, as None
        writes = sorted((node for node in own if isinstance(node, ast.Assign)
                         and any(ast.unparse(target) == "add_left" for target in node.targets)),
                        key=lambda node: node.lineno)
        assert [ast.unparse(node.value) for node in writes] == [
            "None", ast.unparse(worked.value)]

        # The setting is checked once, where the other options are, before any
        # entry is scored; a CapSweep checks it as it is built
        [until] = [node for node in walk.body if isinstance(node, ast.Assign)
                   and ast.unparse(node.targets[0]) == "until_days"]
        assert ast.unparse(until.value) == (
            "_resolve_rebalance_until(rebalance_min_days_to_maturity, "
            "add_to_held or trim_to_kelly)")
        scored = next(node.lineno for node in walk.body if isinstance(node, ast.Assign)
                      and ast.unparse(node.targets[0]) == "candidates")
        assert until.lineno < scored
        cap_sweep = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                         and node.name == "CapSweep")
        built = next(node for node in cap_sweep.body if isinstance(node, ast.FunctionDef)
                     and node.name == "__post_init__")
        assert _calls_to(built, "_resolve_rebalance_until")
        # ... against config.REBALANCE_MATURITY_DAYS, never comparing with a day
        # count of its own
        resolve = _def_named(source, "_resolve_rebalance_until")
        assert "REBALANCE_MATURITY_DAYS" in ast.unparse(resolve)
        assert not [ast.unparse(node) for node in ast.walk(resolve)
                    if isinstance(node, ast.Compare)
                    and any(isinstance(side, ast.Constant) and type(side.value) is int
                            for side in (node.left, *node.comparators))]

    def test_ast_a_run_stands_for_a_larger_minimum_through_the_walk_s_own_test(self):
        # RebalanceSweep.move_grid lets a run it already has stand for a larger
        # minimum price movement only when every add-on and trim that run made
        # would still be made there. It asks config.price_move_reached about
        # each of the run's moves: the function the walk itself holds a trim
        # and an add-on back with, so the two cannot disagree at a boundary
        assert backtester.price_move_reached is config.price_move_reached
        tree = ast.parse(inspect.getsource(backtester))
        family = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                      and node.name == "RebalanceSweep")
        grid = next(node for node in family.body if isinstance(node, ast.FunctionDef)
                    and node.name == "move_grid")
        [covered] = _calls_to(grid, "price_move_reached")
        assert [ast.unparse(arg) for arg in covered.args] == ["move", "min_move"]
        # ... for every add-on and trim the run made: the call is what all(...)
        # tests, over the moves kept of that run
        [every] = [node for node in ast.walk(grid) if isinstance(node, ast.Call)
                   and isinstance(node.func, ast.Name) and node.func.id == "all"
                   and any(sub is covered for sub in ast.walk(node))]
        [tested] = every.args
        assert isinstance(tested, ast.GeneratorExp) and tested.elt is covered
        [loop] = tested.generators
        assert (ast.unparse(loop.target), ast.unparse(loop.iter), loop.ifs) == (
            "move", "moves", [])
        # Only the walk and the three grids ask it (each named with the function
        # it sits in): move_grid's cells_at, and maturity_grid's and
        # wait_grid's covers
        askers = {func.name for func in ast.walk(tree) if isinstance(func, ast.FunctionDef)
                  and _calls_to(func, "price_move_reached")}
        assert askers == {"_simulate_at_discount", "planned_trims", "move_grid", "cells_at",
                          "maturity_grid", "wait_grid", "covers"}

        def rise_comparisons(source_tree: ast.AST) -> list[str]:
            """Every <, <=, > or >= with a side that names a price movement."""
            def names_a_rise(node: ast.AST) -> bool:
                names = [sub.id if isinstance(sub, ast.Name) else sub.attr
                         for sub in ast.walk(node) if isinstance(sub, (ast.Name, ast.Attribute))]
                return any({"rise", "rises", "move", "moves"} & set(name.split("_"))
                           for name in names)
            return [ast.unparse(node) for node in ast.walk(source_tree)
                    if isinstance(node, ast.Compare)
                    and any(isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)) for op in node.ops)
                    and any(names_a_rise(side) for side in (node.left, *node.comparators))]

        # ... and nothing in the module compares a move with a minimum itself
        assert rise_comparisons(tree) == []
        # The check finds such a comparison when one is written
        for written in ("def f(move, min_move):\n    return move >= min_move - 1e-6\n",
                        "def f(run, minimum):\n    return min(run.moves) < minimum\n",
                        "def f(moves, m):\n    return all(m <= r for r in moves) or m > moves[0]\n",
                        "def f(rise, min_rise):\n    return rise >= min_rise - 1e-6\n"):
            assert rise_comparisons(ast.parse(written)), written
        assert rise_comparisons(ast.parse("def f(min_move):\n    return min_move is None\n")) == []

    def test_ast_a_run_stands_for_a_stricter_rebalance_until_through_the_walk_s_own_tests(self):
        # RebalanceSweep.maturity_grid lets a run it already has stand for a
        # stricter "Rebalance until" choice and minimum price movement only when
        # every add-on and trim that run made would still be made there. Its
        # cover asks config.price_move_reached about each of the run's moves and
        # config.days_left_reached about each of its days left: the two
        # functions the walk itself holds a trim and an add-on back with, so the
        # grid and the walk cannot disagree at a boundary
        assert backtester.price_move_reached is config.price_move_reached
        assert backtester.days_left_reached is config.days_left_reached
        tree = ast.parse(inspect.getsource(backtester))
        family = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                      and node.name == "RebalanceSweep")
        grid = next(node for node in family.body if isinstance(node, ast.FunctionDef)
                    and node.name == "maturity_grid")
        cover = next(node for node in ast.walk(grid) if isinstance(node, ast.FunctionDef)
                     and node.name == "covers")
        # The cover is one return: both tests, over every record of the run
        [returned] = [node for node in cover.body if isinstance(node, ast.Return)]
        assert ast.unparse(returned.value) == (
            "all((price_move_reached(move, min_move) for move in moves)) and "
            "all((days_left_reached(left, min_days) for left in days_left))")
        # ... and the only place the grid asks either test
        for name in ("price_move_reached", "days_left_reached"):
            assert len(_calls_to(grid, name)) == len(_calls_to(cover, name)) == 1
        # ... nor does it compare a minimum, a move or a day count itself
        assert not [ast.unparse(node) for node in ast.walk(grid)
                    if isinstance(node, ast.Compare)
                    and any(isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE))
                            for op in node.ops)]
        # Every cell it names is a run it was handed (starts) or yielded as a
        # point: a SameMaturity is built only from a minimum and None (the
        # runs at maturity) or from the cell's own minimum and choice
        built = [ast.unparse(node) for node in ast.walk(grid) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == "SameMaturity"]
        assert built == ["SameMaturity(min_move, None)", "SameMaturity(min_move, min_days)"]

    def test_ast_the_backtest_reads_the_sell_rule_where_live_code_can(self):
        # The sell rule's arithmetic lives in config, scanner and historical,
        # which a live module may import (none may import the backtester).
        # The backtester's own names for it are thin wrappers that call the
        # shared definitions, so a live sale and a backtest sale can never
        # apply different arithmetic
        from kalshi_betting import historical

        wrappers = {"_sells_at": ("take_profit_reached", 1),
                    "_ladder_average": ("walk_bids", 2),
                    "_days_left": ("days_to_maturity", 1),
                    "_usable_ask": ("usable_candle_ask", 1)}
        source = inspect.getsource(backtester)
        for name, (shared, statements) in wrappers.items():
            assert _function_calls(backtester, name, shared), name
            body = _def_named(source, name).body
            # The docstring, then the call and nothing else
            assert isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant)
            assert len(body) - 1 == statements, name
        # The candle bid rule: _leg_quotes records each sale bid through
        # candle_sale_bids, and the backtester works out no bid as
        # round(1.0 - an ask, ...) of its own
        assert _function_calls(backtester, "_leg_quotes", "candle_sale_bids")

        def own_bids(module) -> list[str]:
            """Every round(1 - x, ...) call in a module's source."""
            return [ast.unparse(n) for n in ast.walk(ast.parse(inspect.getsource(module)))
                    if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                    and n.func.id == "round" and n.args
                    and isinstance(n.args[0], ast.BinOp) and isinstance(n.args[0].op, ast.Sub)
                    and isinstance(n.args[0].left, ast.Constant) and n.args[0].left.value == 1]

        assert own_bids(backtester) == []
        # Non-vacuous: the shared rule is found where it lives
        assert len(own_bids(historical)) == 2
        assert _function_calls(historical, "candle_sale_bids", "usable_candle_ask")
        assert _function_calls(historical, "bid_before", "candle_sale_bids")
        # The NO ask's ceiling has one value, config's, which historical and
        # the backtester both import
        assert backtester._CANDLE_NO_ASK_CEILING is config.CANDLE_NO_ASK_CEILING
        assert historical.CANDLE_NO_ASK_CEILING is config.CANDLE_NO_ASK_CEILING

    def test_ast_the_price_paid_and_the_book_each_have_one_reader(self):
        # What a backtest trade paid (fill_price_a/_b) is read only through
        # _paid_prices, and every valuation that falls back on the price paid
        # reads it there, never the leg quotes; a synthetic book is built only
        # in _books_for, which only the sizer reads, and whether a Monday can
        # walk one is asked only by the simulation (for cap_free_from)
        tree = ast.parse(inspect.getsource(backtester))
        readers: dict[str, set] = {"fill_price_a": set(), "fill_price_b": set(),
                                   "book_at": set(), "has_book_at": set()}
        for func in ast.walk(tree):
            if isinstance(func, ast.FunctionDef):
                for sub in ast.walk(func):
                    if (isinstance(sub, ast.Attribute) and sub.attr in readers
                            and isinstance(sub.ctx, ast.Load)):
                        readers[sub.attr].add(func.name)
        assert readers == {"fill_price_a": {"_paid_prices"}, "fill_price_b": {"_paid_prices"},
                           "book_at": {"_books_for"},
                           "has_book_at": {"_simulate_at_discount"}}
        for func in ("_leg_mark", "_open_leg_stake", "_open_value_path"):
            assert _function_calls(backtester, func, "_paid_prices"), func
            assert not _function_calls(backtester, func, "_leg_prices_for"), func
        assert _function_calls(backtester, "_size_trade", "_books_for")
        assert _function_calls(backtester, "_simulate_at_discount", "_size_trade")
        # The trade records the prices the sizer filled at
        [trade] = _call_nodes(backtester, "_simulate_at_discount", "BacktestTrade")
        assert {k.arg: ast.unparse(k.value) for k in trade.keywords
                if k.arg.startswith("fill_price")} == {"fill_price_a": "fill_a",
                                                        "fill_price_b": "fill_b"}
        fills = [n for n in ast.walk(_def_named(inspect.getsource(backtester),
                                                "_simulate_at_discount"))
                 if isinstance(n, ast.Assign)
                 and [ast.unparse(t) for t in n.targets] in (["fill_a, fill_b"],
                                                             ["(fill_a, fill_b)"])]
        assert [ast.unparse(n.value) for n in fills] == ["leg_prices(spec.pair)"]

    def test_ast_each_simulation_hands_the_live_code_its_own_settings(self):
        # One LiveSettings per simulation, built from its own k, cap, band
        # and tier setting, and handed to the live code as `settings`
        func = _def_named(inspect.getsource(backtester), "_simulate_at_discount")
        [built] = _calls_to(func, "LiveSettings")
        assert {k.arg: ast.unparse(k.value) for k in built.keywords} == {
            "tier_floors": "tier_floors is not False", "spread_band": "(band_lo, band_hi)",
            "interval_discount": "effective_k", "size_cap": "cap",
            "exclude_categories": "None", "exclude_tags": "None",
            "rebalance": "bool(add_to_held or trim_to_kelly)"}
        assert _bound_from(func, built) == ["settings"]
        # Every other settings object it makes is a copy of that one: with a
        # day's per-category k table or K by days values in it
        # (settings_on), with no cap for cap_free_from (at the table with the
        # smallest k on a run given tables), with the rules K by days was
        # measured under (its entries were found and filtered under them), and, in
        # a model replay, with the pin of the model whose forecasts it reads
        # (model mode on). None is ever built with category_k=None (the
        # option off), or from settings built anywhere else
        copies = sorted(ast.unparse(call) for call in _calls_to(func, "replace")
                        if call.args and "settings" in ast.unparse(call.args[0]))
        assert copies == ["replace(settings, category_k=table)",
                          "replace(settings, k_by_days=table)",
                          "replace(settings, model=model.pin)",
                          "replace(settings, pair_choice=PAIR_CHOICE_EXPECTED, "
                          "buy_min_days_to_close=measured.buy_min_days_to_close, "
                          "exclude_categories=measured.exclude_categories, "
                          "exclude_tags=measured.exclude_tags)",
                          "replace(settings, size_cap=1.0)",
                          "replace(settings, size_cap=1.0, category_k=lowest)",
                          "replace(settings, size_cap=1.0, k_by_days=lowest)"]
        assert [_bound_from(func, call) for call in _calls_to(func, "replace")
                if call.args and ast.unparse(call.args[0]) == "settings"
                and "size_cap=1.0" in ast.unparse(call)] == [["uncapped"]] * 3
        # The cap a simulation shares from reads the live bound on the search
        assert _function_calls(backtester, "_simulate_at_discount", "max_kelly_fraction")
        # Both of CapSweep's sharing branches (the eager seed and a simulated
        # point) share from _sharing_floor, never from the peak alone
        by_cap = _def_named(inspect.getsource(backtester), "_by_cap")
        floors = _calls_to(by_cap, "_sharing_floor")
        assert [ast.unparse(c) for c in floors] == ["_sharing_floor(eager_point)",
                                                    "_sharing_floor(point)"]
        assert [_bound_from(by_cap, c) for c in floors] == [["seed"], ["floor"]]
        assert not [n for n in ast.walk(by_cap)
                    if isinstance(n, ast.Attribute) and n.attr == "peak_kelly_fraction"]

    def test_ast_no_live_module_imports_the_depth_model(self):
        # The depth model is backtest-only: no module the live-path walk
        # covers (every package module but config and the backtest-side band
        # readers) imports it, so a synthetic book can never reach a live run
        import importlib
        import pkgutil

        import kalshi_betting

        band_readers = {"config", "backtester", "backtest", "dashboard"}
        names = {m.name for m in pkgutil.iter_modules(kalshi_betting.__path__)}
        assert "depth_model" in names and band_readers <= names
        walked = sorted(names - band_readers - {"depth_model"})
        assert {"scanner", "strategy", "trader", "main", "historical",
                "defaults_server"} <= set(walked)

        def imports_depth_model(tree: ast.AST) -> bool:
            """Whether a module imports depth_model, in any spelling."""
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    if ((node.module or "").split(".")[-1] == "depth_model"
                            or any(a.name == "depth_model" for a in node.names)):
                        return True
                elif isinstance(node, ast.Import):
                    if any(a.name.split(".")[-1] == "depth_model" for a in node.names):
                        return True
            return False

        modules = [kalshi_betting] + [importlib.import_module(f"kalshi_betting.{n}")
                                      for n in walked]
        for module in modules:
            assert not imports_depth_model(ast.parse(inspect.getsource(module))), module
        # Non-vacuous: the backtester imports it, and every spelling is caught
        assert imports_depth_model(ast.parse(inspect.getsource(backtester)))
        for text in ("from . import depth_model\n", "import kalshi_betting.depth_model\n",
                     "from .depth_model import book\n",
                     "from kalshi_betting import depth_model as dm\n"):
            assert imports_depth_model(ast.parse(text)), text

    def test_ast_no_live_module_imports_model_lab(self):
        # model_lab trains the models (scikit-learn and XGBoost, imported
        # inside its functions) and runs for minutes: no module the live-path
        # walk covers (every package module but the backtest side, which may
        # call the training) imports it, so no live run loads a model library
        # or trains on its account
        import importlib
        import pkgutil

        import kalshi_betting

        backtest_side = {"backtester", "backtest", "dashboard"}
        names = {m.name for m in pkgutil.iter_modules(kalshi_betting.__path__)}
        assert "model_lab" in names and backtest_side <= names
        walked = sorted(names - backtest_side - {"model_lab"})
        assert {"config", "scanner", "strategy", "trader", "main", "scheduler", "seller",
                "defaults_server", "pair_features", "pair_db"} <= set(walked)

        def imports_model_lab(tree: ast.AST) -> bool:
            """Whether a module imports model_lab, in any spelling."""
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    if ((node.module or "").split(".")[-1] == "model_lab"
                            or any(a.name == "model_lab" for a in node.names)):
                        return True
                elif isinstance(node, ast.Import):
                    if any(a.name.split(".")[-1] == "model_lab" for a in node.names):
                        return True
            return False

        modules = [kalshi_betting] + [importlib.import_module(f"kalshi_betting.{n}")
                                      for n in walked]
        for module in modules:
            assert not imports_model_lab(ast.parse(inspect.getsource(module))), module
        # Non-vacuous: every spelling is caught
        for text in ("from . import model_lab\n", "import kalshi_betting.model_lab\n",
                     "from .model_lab import train\n",
                     "from kalshi_betting import model_lab as lab\n"):
            assert imports_model_lab(ast.parse(text)), text

    def test_ast_the_backtest_sizes_add_ons_on_the_checkpoint_value(self):
        # backtester._simulate_at_discount: each Monday's portfolio value is
        # the cash plus every open trade through _open_value (at market); an
        # add-on's fraction is held_pair_fraction(fraction, stake,
        # checkpoint_value), read by the walk's one kelly_budget(
        # checkpoint_value, fraction, cash), and the stake is what each held
        # trade paid, fees included, moved by its change in value, as the
        # live stake counts its worth today plus its fees
        assert _backtest_add_on_problems(inspect.getsource(backtester)) == []

    def test_ast_the_backtest_check_catches_its_mutants(self):
        # The check above, run on a small copy of the valuation and add-on
        # sizing in _simulate_at_discount and on changed copies of it
        shape = (
            "def _simulate_at_discount(candidates, cash, open_pairs, open_trades, settings,\n"
            "                          markets):\n"
            "    for c in candidates:\n"
            "        d = c['entry_date']\n"
            "        day_settings = settings_on(d)\n"
            "        checkpoint_value = cash\n"
            "        checkpoint_value = cash + sum(_open_value(t, d) for t in open_trades)\n"
            "        held = open_pairs.get(c['key'])\n"
            "        fraction = c['kelly_f_capped']\n"
            "        held_pair = None\n"
            "        if held is not None:\n"
            "            stake = 0.0\n"
            "            for held_trade, paid in held['trades']:\n"
            "                stake += paid + (_open_value(held_trade, d) - held_trade.total_cost)\n"
            "            fraction = held_pair_fraction(fraction, stake, checkpoint_value)\n"
            "            if fraction <= 0:\n"
            "                continue\n"
            "            held_pair = _held_pair(c, stake, [t for t, _p in held['trades']], None)\n"
            "        spec, refusal = _size_trade(c, d, checkpoint_value, cash, day_settings,\n"
            "                                    held_pair, markets)\n"
            "        invested = spec.total_cost_with_fees\n"
            "        trade = BacktestTrade(n=spec.x, kelly_fraction=spec.kelly_fraction)\n"
            "        held = open_pairs.setdefault(c['key'], {'trades': []})\n"
            "        held['trades'].append((trade, invested))\n")
        assert _backtest_add_on_problems(shape) == []
        share_line = ("            fraction = held_pair_fraction(fraction, stake, "
                      "checkpoint_value)\n")
        sizing = ("        spec, refusal = _size_trade(c, d, checkpoint_value, cash, day_settings,\n"
                  "                                    held_pair, markets)\n")
        day_line = "        day_settings = settings_on(d)\n"
        stake_line = ("                stake += paid + (_open_value(held_trade, d) - "
                      "held_trade.total_cost)\n")
        record_line = "        held['trades'].append((trade, invested))\n"
        held_line = ("            held_pair = _held_pair(c, stake, [t for t, _p in "
                     "held['trades']], None)\n")
        mutants = {
            "on the cash": shape.replace("stake, checkpoint_value)", "stake, cash)"),
            "the stake at cost": shape.replace(stake_line, "                stake += paid\n"),
            "the stake set, not added to": shape.replace(
                stake_line, stake_line.replace("+=", "=")),
            "the stake without the fees": shape.replace(
                record_line, record_line.replace("invested", "total_cost")),
            "the record never grows": shape.replace(record_line, ""),
            "the value at cost": shape.replace(
                "sum(_open_value(t, d) for t in open_trades)",
                "sum(t.total_cost for t in open_trades)"),
            "result unused": shape.replace(share_line, share_line.replace(
                "fraction = held_pair_fraction", "share = held_pair_fraction")),
            "sized before the share": shape.replace(sizing, "").replace(
                "        held = open_pairs.get", sizing + "        held = open_pairs.get"),
            "sized on the cash": shape.replace(
                "_size_trade(c, d, checkpoint_value, cash,", "_size_trade(c, d, cash, cash,"),
            "the held pair not handed on": shape.replace(
                "                                    held_pair, markets)",
                "                                    None, markets)"),
            "the held pair on the cash": shape.replace(held_line, held_line.replace(
                "_held_pair(c, stake,", "_held_pair(c, cash,")),
            "no held pair built": shape.replace(held_line, ""),
            "no start from the capped fraction": shape.replace(
                "fraction = c['kelly_f_capped']", "fraction = c['kelly_f']"),
            "the trade records another fraction": shape.replace(
                "kelly_fraction=spec.kelly_fraction", "kelly_fraction=c['kelly_f_capped']"),
            "the cash spent without the fees": shape.replace(
                "invested = spec.total_cost_with_fees", "invested = spec.total_cost"),
            "sized at the simulation's own settings": shape.replace(
                "cash, day_settings,\n", "cash, settings,\n"),
            "the day's settings read from another day": shape.replace(
                day_line, "        day_settings = settings_on(c['exit_date'])\n"),
            "the day's settings never read": shape.replace(day_line, ""),
            "the day's settings read after the sizing": shape.replace(day_line, "").replace(
                "        invested = ", day_line + "        invested = "),
        }
        for name, mutant in mutants.items():
            assert mutant != shape, name
            assert _backtest_add_on_problems(mutant), name

    def test_ast_the_backtest_sizing_check_catches_its_mutants(self):
        # _backtest_sizing_problems, run on backtester.py itself and on
        # changed copies of it: each change hands the live code the wrong
        # value, cash, settings or pair, or makes the walk loud
        source = inspect.getsource(backtester)
        assert _backtest_sizing_problems(source) == []
        cents = "    value_cents, cash_cents = _cents(checkpoint_value), _cents(cash)\n"
        walk = ("        pair, refusal = _enrich_pair(pair, *books, value_cents, "
                "settings=settings,\n")
        size = ("    spec = compute_trade(pair, value_cents, settings=settings, "
                "cash_cents=cash_cents, quiet=True)\n")
        floor = "    return math.floor(round(dollars * 100, 6))\n"
        for text in (cents, walk, size, floor):
            assert source.count(text) == 1, text
        mutants = {
            "the value as the cash": source.replace(cents, cents.replace(
                "_cents(checkpoint_value), _cents(cash)", "_cents(cash), _cents(cash)")),
            "the value not in cents": source.replace(cents, cents.replace(
                "_cents(checkpoint_value)", "round(checkpoint_value * 100)")),
            "the walked pair unused": source.replace(walk, walk.replace(
                "pair, refusal =", "walked, refusal =")),
            "the walk on the cash": source.replace(walk, walk.replace(
                "*books, value_cents,", "*books, cash_cents,")),
            "the sizer without the cash": source.replace(size, size.replace(
                "cash_cents=cash_cents, ", "")),
            "a loud sizer": source.replace(size, size.replace("quiet=True", "quiet=False")),
            "cents rounded up": source.replace(floor, floor.replace("floor", "ceil")),
            "cents with no noise guard": source.replace(floor, floor.replace(
                "round(dollars * 100, 6)", "dollars * 100")),
        }
        for name, mutant in mutants.items():
            assert mutant != source, name
            assert _backtest_sizing_problems(mutant), name

    def test_ast_the_live_run_refuses_pairs_on_held_ladders(self):
        # The production run finds the ladders it holds and hands them to both
        # the finder and the portfolio step. A dropped keyword would silently
        # refuse nothing, since both default to an empty set.
        assert _function_calls(main, "_run_prod", "resolve_held_ladders")
        [finder_value] = _keyword_values(main, "_run_prod", "find_time_series_pairs",
                                         "held_ladders")
        assert isinstance(finder_value, ast.Name) and finder_value.id == "held_ladders"
        # The portfolio step gets the same labels, or an empty set when the
        # lookup failed (the finder is not called then, so no time-series spec exists)
        [portfolio_value] = _keyword_values(main, "_run_prod", "select_portfolio",
                                            "held_ladders")
        assert ast.unparse(portfolio_value) in {"held_ladders", "held_ladders or frozenset()"}
        # The run reads its positions with their sides and costs, finds the
        # exact held pairs it may add to through the one definition, and hands
        # them to the time-series finder under their own name: a dropped or
        # renamed keyword would silently add to nothing, since it defaults to none
        assert _function_calls(main, "_run_prod", "get_held_positions")
        assert _function_calls(main, "_run_prod", "held_pairs")
        assert not _function_calls(main, "_run_prod", "get_held_tickers")
        [value] = _keyword_values(main, "_run_prod", "find_time_series_pairs", "add_on_pairs")
        assert isinstance(value, ast.Name) and value.id == "add_on_pairs"
        # ... and the finder reads the pairs it is handed
        tree = ast.parse(inspect.getsource(scanner.find_time_series_pairs))
        assert any(isinstance(n, ast.Name) and n.id == "add_on_pairs"
                   and isinstance(n.ctx, ast.Load) for n in ast.walk(tree))
        # Both rules read the ladder labels through the one definition
        assert _function_calls(scanner, "find_time_series_pairs", "ladder_keys")
        assert _function_calls(strategy, "select_portfolio", "pair_ladder_keys")
        assert _function_calls(scanner, "pair_ladder_keys", "market_ladder_keys")
        assert _function_calls(scanner, "market_ladder_keys", "ladder_keys")
        assert _function_calls(scanner, "market_ladder_keys", "time_series_group_key")

    def test_ast_the_run_lets_back_in_only_the_pairs_it_hands_the_finder(self):
        # main._run_prod lets back into the market list exactly the markets of
        # the add_on_pairs it hands the time-series finder, after the at-cap
        # drop, and blocks every other held market from it
        source = inspect.getsource(main)
        assert _add_on_unblocking_problems(source) == []
        # The check itself: each of these changed copies of _run_prod is caught
        real = "add_on_tickers    = {ticker for key in add_on_pairs for ticker in key}"
        assert source.count(real) == 1
        found = "add_on_pairs = held_pairs(held_positions, held_labels, markets_by_ticker)"
        assert source.count(found) == 1
        mutants = {
            # Built from held_pairs' result, before the at-cap drop
            "from held_pairs": source.replace(
                found,
                "add_on_pairs = found = held_pairs(held_positions, held_labels, "
                "markets_by_ticker)").replace(
                real, "add_on_tickers    = {ticker for key in found for ticker in key}"),
            # The drop moved after the markets are let back in
            "drop after": source.replace(
                real, real + "\n    add_on_pairs = {key: pair for key, pair in "
                "add_on_pairs.items() if key}"),
            # Every held market let back in
            "all held": source.replace(
                "blocked_tickers   = (held_tickers - add_on_tickers) | sold_tickers",
                "blocked_tickers   = (held_tickers - held_tickers) | sold_tickers"),
            # The markets sold this run let back in
            "sold let in": source.replace(
                "blocked_tickers   = (held_tickers - add_on_tickers) | sold_tickers",
                "blocked_tickers   = held_tickers - add_on_tickers"),
            # The finder handed the full held set instead of the blocked one
            "finder held set": source.replace(
                "client, blocked_tickers, markets, settings=settings, held_ladders=held_ladders,",
                "client, held_tickers, markets, settings=settings, held_ladders=held_ladders,"),
        }
        for name, mutant in mutants.items():
            assert mutant != source, name
            assert _add_on_unblocking_problems(mutant), name

    def test_ast_no_run_mode_looks_for_same_title_pairs(self):
        # A live or dev run buys only time-series pairs: scanner has no
        # same-title finder, and main names none anywhere, by a bare name or
        # through scanner
        assert not hasattr(scanner, "find_same_title_pairs")
        assert not hasattr(main, "find_same_title_pairs")
        tree = ast.parse(inspect.getsource(main))
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        names |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        names |= {alias.name for node in ast.walk(tree)
                  if isinstance(node, ast.ImportFrom) for alias in node.names}
        assert "find_same_title_pairs" not in names
        for mode in ("_run_dev", "_run_prod"):
            assert not _function_calls(main, mode, "find_same_title_pairs"), mode
            # Non-vacuous: each run mode does call the time-series finder
            assert _function_calls(main, mode, "find_time_series_pairs"), mode

    def test_ast_the_live_run_sells_before_it_buys(self):
        # main._run_prod plans and sends its sales before the time-series
        # finder runs and before it looks for held pairs to add to, as the
        # backtest sells before it buys; a dry run sends no sale order; the
        # markets it sold stay blocked from the finder; and the held pairs it
        # may add to pass seller.plan_add_ons (the wait and the price move) first
        [plan] = _call_nodes(main, "_run_prod", "plan_sales")
        [sell] = _call_nodes(main, "_run_prod", "sell_positions")
        [settings_value] = [k.value for k in plan.keywords if k.arg == "settings"]
        assert ast.unparse(settings_value) == "settings"
        [dry_run_value] = [k.value for k in sell.keywords if k.arg == "dry_run"]
        assert ast.unparse(dry_run_value) == "args.dry_run"
        assert plan.lineno < sell.lineno
        # Kelly trims are planned once, between the take-profit plans and the one
        # call that sends every sale, on the checked positions value (never the
        # raw one), skipping what the take-profit plans sell
        [trims] = _call_nodes(main, "_run_prod", "plan_trims")
        assert plan.lineno < trims.lineno < sell.lineno
        # Nothing is trimmed while an order rests or the list cannot be read: Kalshi
        # counts a resting order's cash in neither the balance nor the positions value.
        # Read once, between the take-profit plans and the trims
        [resting] = _call_nodes(main, "_run_prod", "get_resting_orders")
        assert plan.lineno < resting.lineno < trims.lineno
        assert [ast.unparse(arg) for arg in resting.args] == ["client"]
        assert not resting.keywords
        trim_keywords = {k.arg: ast.unparse(k.value) for k in trims.keywords}
        assert trim_keywords["settings"] == "settings"
        assert trim_keywords["cash_cents"] == "cash_cents"
        assert trim_keywords["positions_value_cents"] == "checked_value_cents"
        assert trim_keywords["skip"] == "_plan_tickers(plans)"
        # ... with a model scorer only in model mode (a dry run: main() refuses a
        # real-money run in model mode), built on the run's one set of candle
        # reads at its scoring hour; otherwise none, so every trim is sized at
        # the run's k
        assert trim_keywords["model_score"] == "model_score"
        [scorer] = _call_nodes(main, "_run_prod", "HeldScorer")
        assert scorer.lineno < trims.lineno
        assert {k.arg: ast.unparse(k.value) for k in scorer.keywords} == {
            "hour": "model_reads.hour_ts", "series_categories": "series_categories",
            "markets_by_ticker": "markets_by_ticker", "reads": "model_reads"}
        assert [ast.unparse(arg) for arg in scorer.args] == ["client", "model"]
        # ... and on the run's one read of Kalshi's /series listing, which
        # files each held pair under the category per-category k trims it at
        assert trim_keywords["series_categories"] == "series_categories"
        [listing] = _call_nodes(main, "_run_prod", "load_series_categories")
        assert listing.lineno < trims.lineno
        assert _function_calls(main, "_run_prod", "_emptied_tickers")
        later = (_call_nodes(main, "_run_prod", "find_time_series_pairs")
                 + _call_nodes(main, "_run_prod", "held_pairs")
                 + _call_nodes(main, "_run_prod", "execute_trades"))
        assert len(later) == 3
        assert all(sell.lineno < call.lineno for call in later)
        # A live run's positions are read again after the sales through the
        # one positions reader, then the balance (the cash the buys spend and
        # Kalshi's value of what is left), then that value is checked through
        # the one value check, all before held pairs are looked for
        [after] = _call_nodes(main, "_run_prod", "_positions_after_sales")
        [value] = _call_nodes(main, "_run_prod", "_value_after_sales")
        [pairs] = _call_nodes(main, "_run_prod", "held_pairs")
        assert sell.lineno < after.lineno < value.lineno < pairs.lineno
        assert _function_calls(main, "_positions_after_sales", "get_held_positions")
        assert _function_calls(main, "_value_after_sales", "_checked_positions_value")
        balances = _call_nodes(main, "_run_prod", "read_account_balance")
        assert any(after.lineno < call.lineno < value.lineno for call in balances)
        # The markets sold are blocked
        tree = ast.parse(inspect.getsource(main))
        [func] = [n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "_run_prod"]
        [blocked] = [n for n in ast.walk(func) if isinstance(n, ast.Assign)
                     and any(isinstance(t, ast.Name) and t.id == "blocked_tickers"
                             for t in n.targets)]
        assert "sold_tickers" in {n.id for n in ast.walk(blocked.value)
                                  if isinstance(n, ast.Name)}
        # The held pairs a run may add to wait as a trim does: asked once, after
        # held_pairs found them and before the finder, with the run's own
        # settings and moment, its result the add_on_pairs every later step reads
        [add_ons] = _call_nodes(main, "_run_prod", "plan_add_ons")
        [finder] = _call_nodes(main, "_run_prod", "find_time_series_pairs")
        assert pairs.lineno < add_ons.lineno < finder.lineno
        # ... and after the pairs already at their size cap, and those picked for a
        # sale or a trim, are taken out, so it reads and logs only pairs the run may
        # still add to
        drops = [n for n in ast.walk(func) if isinstance(n, ast.Assign)
                 and [ast.unparse(t) for t in n.targets] == ["add_on_pairs"]
                 and isinstance(n.value, ast.DictComp)]
        assert {"full", "picked"} <= {name.id for drop in drops
                                      for name in ast.walk(drop.value)
                                      if isinstance(name, ast.Name)}
        assert all(drop.lineno < add_ons.lineno for drop in drops)
        assert [ast.unparse(arg) for arg in add_ons.args] == [
            "client", "add_on_pairs", "markets_by_ticker"]
        add_on_keywords = {k.arg: ast.unparse(k.value) for k in add_ons.keywords}
        assert add_on_keywords == {"settings": "settings", "now": "datetime.now(UTC)",
                                   "fills": "fills"}
        [assigned] = [n for n in ast.walk(func) if isinstance(n, ast.Assign)
                      and isinstance(n.value, ast.Call)
                      and getattr(n.value.func, "id", None) == "plan_add_ons"]
        assert [ast.unparse(t) for t in assigned.targets] == ["add_on_pairs"]
        # ... so add_on_tickers, built only from add_on_pairs, comes after it
        [tickers] = [n for n in ast.walk(func) if isinstance(n, ast.Assign)
                     and any(isinstance(t, ast.Name) and t.id == "add_on_tickers"
                             for t in n.targets)]
        assert add_ons.lineno < tickers.lineno < blocked.lineno

    def test_ast_rebalancing_stops_near_maturity_through_one_definition(self):
        # "Rebalance until": both live planners leave out a position whose later
        # market closes too soon through seller._too_near_maturity, which counts the
        # days with config.days_to_maturity (as a take-profit sale counts them) and
        # decides with config.days_left_reached, the one shared test. Each planner
        # asks it with the run's own setting, before it reads the account's fills,
        # and plan_add_ons before its early return for "no wait and no minimum"
        from kalshi_betting import seller
        assert seller.days_left_reached is config.days_left_reached
        assert seller.days_to_maturity is config.days_to_maturity
        assert _function_calls(seller, "_too_near_maturity", "days_left_reached")
        assert _function_calls(seller, "_too_near_maturity", "days_to_maturity")
        tree = ast.parse(inspect.getsource(seller))
        for planner in ("plan_trims", "plan_add_ons"):
            [near] = _call_nodes(seller, planner, "_too_near_maturity")
            [fills] = _call_nodes(seller, planner, "get_fill_times")
            assert near.lineno < fills.lineno
            assert ast.unparse(near.args[-1]) == "settings.rebalance_min_days_to_maturity"
        add_ons = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                       and node.name == "plan_add_ons")
        [near] = _calls_to(add_ons, "_too_near_maturity")
        [early] = [node for node in add_ons.body if isinstance(node, ast.If)
                   and ast.unparse(node.test) == "not rebalance_reads_fills(settings)"]
        assert near.lineno < early.lineno
        # Only the two planners ask it
        callers = {func.name for func in ast.walk(tree) if isinstance(func, ast.FunctionDef)
                   and _calls_to(func, "_too_near_maturity")}
        assert callers == {"plan_trims", "plan_add_ons"}

    def test_ast_skip_if_closing_within_decides_through_one_definition(self):
        # "Skip if closing within": the market filter both run modes hand the
        # time-series finder, and _run_prod's add-on step, decide through
        # config.closes_far_enough, the one definition of the rule, with the
        # run's own value of the setting and the run's one moment. The filter
        # sits below every sale, trim, ladder and add-on read of the full
        # market list, after the held-market drop and the horizon cap and
        # before the finder, which reads the filtered list itself, so it holds
        # back purchases only
        assert scanner.closes_far_enough is config.closes_far_enough
        assert main.closes_far_enough is config.closes_far_enough
        assert main.filter_markets_closing_far_enough is scanner.filter_markets_closing_far_enough
        assert _function_calls(scanner, "filter_markets_closing_far_enough",
                               "closes_far_enough")
        tree = ast.parse(inspect.getsource(main))
        funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
                 and n.name in ("_run_prod", "_run_dev")}
        for name, func in funcs.items():
            # The moment, taken once, right after the market fetch
            moments = [n for n in ast.walk(func) if isinstance(n, ast.Assign)
                       and [ast.unparse(t) for t in n.targets] == ["looked_at"]]
            assert [ast.unparse(n.value) for n in moments] == ["datetime.now(UTC)"], name
            [fetch] = _calls_to(func, "fetch_open_events_with_markets")
            assert fetch.lineno < moments[0].lineno, name
            # The filter: once, with the run's bare `settings` and that moment,
            # after the horizon cap and before the finder
            [filt] = _calls_to(func, "filter_markets_closing_far_enough")
            assert [ast.unparse(a) for a in filt.args] == ["markets", "settings"], name
            assert {k.arg: ast.unparse(k.value) for k in filt.keywords} == {
                "now": "looked_at"}, name
            [horizon] = _calls_to(func, "filter_markets_within_horizon")
            [finder] = _calls_to(func, "find_time_series_pairs")
            assert moments[0].lineno < horizon.lineno < filt.lineno < finder.lineno, name
            # ... and its result is the list the finder reads: assigned to
            # `markets`, handed to the finder as that bare name (prod: its
            # third positional argument; dev: its `markets` keyword), and
            # assigned nowhere in between
            [assigned] = [n for n in ast.walk(func) if isinstance(n, ast.Assign)
                          and n.value is filt]
            assert [ast.unparse(t) for t in assigned.targets] == ["markets"], name
            if name == "_run_dev":
                handed = {k.arg: k.value for k in finder.keywords}.get("markets")
            else:
                handed = finder.args[2] if len(finder.args) > 2 else None
            assert isinstance(handed, ast.Name) and handed.id == "markets", name
            rebound = [n.lineno for n in ast.walk(func) if isinstance(n, ast.Name)
                       and n.id == "markets" and isinstance(n.ctx, (ast.Store, ast.Del))
                       and assigned.end_lineno < n.lineno < finder.lineno]
            assert rebound == [], name
        prod = funcs["_run_prod"]
        [filt] = _calls_to(prod, "filter_markets_closing_far_enough")
        # Below the held-market drop, and every read of the full list
        [drop] = [n for n in ast.walk(prod) if isinstance(n, ast.Assign)
                  and [ast.unparse(t) for t in n.targets] == ["markets"]
                  and "blocked_tickers" in ast.unparse(n.value)]
        assert drop.lineno < filt.lineno
        for callee in ("resolve_held_ladders", "plan_sales", "plan_trims", "sell_positions",
                       "held_pairs", "plan_add_ons"):
            assert all(call.lineno < filt.lineno for call in _calls_to(prod, callee)), callee
        # The add-on step: once, after held_pairs builds what the run may add to
        # and before the at-cap drop, the sale drops and plan_add_ons, with
        # each held market's close from the full list, the run's moment and
        # the run's own value of the setting
        [step] = _calls_to(prod, "closes_far_enough")
        [pairs] = _calls_to(prod, "held_pairs")
        [add_ons] = _calls_to(prod, "plan_add_ons")
        [cap] = _calls_to(prod, "held_pair_fraction")
        assert pairs.lineno < step.lineno < cap.lineno < add_ons.lineno
        assert [ast.unparse(a) for a in step.args[1:]] == [
            "looked_at", "settings.buy_min_days_to_close"]
        assert "markets_by_ticker" in ast.unparse(step.args[0])
        assert not step.keywords
        # ... whose verdict takes pairs out of add_on_pairs before the planner reads it
        drops = [n for n in ast.walk(prod) if isinstance(n, ast.Assign)
                 and [ast.unparse(t) for t in n.targets] == ["add_on_pairs"]
                 and "closing" in {x.id for x in ast.walk(n.value) if isinstance(x, ast.Name)}]
        assert len(drops) == 1 and step.lineno < drops[0].lineno < add_ons.lineno
        # The setting's value comes only from the run's settings: no rule site
        # names a constant of it (its default or its choices), so off can never
        # read as 7. main names them only in the flag help (_build_parser)
        for module, allowed in ((main, {"_build_parser"}), (scanner, set())):
            module_tree = ast.parse(inspect.getsource(module))
            for func in ast.walk(module_tree):
                if not isinstance(func, ast.FunctionDef):
                    continue
                named = {n.id for n in ast.walk(func) if isinstance(n, ast.Name)
                         and n.id.startswith("BUY_MIN_DAYS_TO_CLOSE")}
                if func.name not in allowed:
                    assert not named, (module.__name__, func.name, named)
        for func_name in ("_run_prod", "_run_dev", "_no_pairs_msg", "main"):
            reads = {ast.unparse(n) for n in ast.walk(_def_named(inspect.getsource(main),
                                                                func_name))
                     if isinstance(n, ast.Attribute) and n.attr == "buy_min_days_to_close"}
            assert reads <= {"settings.buy_min_days_to_close"}, (func_name, reads)

        # The backtest's half: _find_entry decides through the same function,
        # once per tested day, as the LAST test before a Monday (or, with
        # daily, a day between Mondays a held pair may be added to on) is
        # recorded, with each leg's _buy_rule_close, the day's checkpoint and
        # the run's minimum, skipping only that day (`continue`)
        assert backtester.closes_far_enough is config.closes_far_enough
        find = _def_named(inspect.getsource(backtester), "_find_entry")
        deciding = [c for c in _calls_to(find, "closes_far_enough")
                    if [ast.unparse(a) for a in c.args]
                    == ["buy_closes", "moment", "min_days_to_close"]]
        assert len(deciding) == 1 and not deciding[0].keywords
        [loop] = [n for n in ast.walk(find) if isinstance(n, ast.For)
                  and ast.unparse(n.target) == "(ts, ca, cb)"]
        [moment] = [n for n in loop.body if isinstance(n, ast.Assign)
                    and [ast.unparse(t) for t in n.targets] == ["moment"]]
        assert ast.unparse(moment.value) == "datetime.fromtimestamp(ts, tz=UTC)"
        # The one append files the day as a Monday or as an add-on day: both
        # come after the rule
        [append] = [i for i, n in enumerate(loop.body) if isinstance(n, ast.Expr)
                    and ast.unparse(n.value).startswith(
                        "(mondays if ts in run_days else other_days).append(")]
        assert not [n for n in ast.walk(find) if isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Attribute) and n.func.attr == "append"
                    and ast.unparse(n.func.value) in ("mondays", "other_days")]
        rule = loop.body[append - 1]
        assert isinstance(rule, ast.If) and ast.unparse(rule.test) == (
            "not closes_far_enough(buy_closes, moment, min_days_to_close)")
        assert isinstance(rule.body[-1], ast.Continue) and not rule.orelse
        # Every other closes_far_enough call in _find_entry is inside that
        # branch (the run log's per-leg count), never a second decision
        inside = {id(c) for c in _calls_to(rule, "closes_far_enough")}
        assert all(id(c) in inside for c in _calls_to(find, "closes_far_enough"))
        assert not [n for n in ast.walk(find) if isinstance(n, ast.Return)
                    and n.lineno > rule.lineno and n.lineno <= rule.end_lineno]
        # The minimum is the run's one resolved value, read from the
        # candidates by the one caller and resolved once per run, or the one
        # choice a pass names for itself (the other choices' entries, where
        # 0 is off)
        (value,) = _keyword_values(backtester, "_entries_for_band", "_find_entry",
                                   "min_days_to_close")
        assert ast.unparse(value) == "min_days"
        passes = _def_named(inspect.getsource(backtester), "_entries_for_band")
        [chosen] = [n for n in ast.walk(passes) if isinstance(n, ast.Assign)
                    and [ast.unparse(t) for t in n.targets] == ["min_days"]]
        assert ast.unparse(chosen.value) == (
            "candidates.buy_min_days_to_close if _close_days is None else _close_days or None")
        assert _function_calls(backtester, "_prepare_candidates",
                               "_resolve_buy_min_days_to_close")
        assert _function_calls(backtester, "run_backtest_sweep",
                               "_resolve_buy_min_days_to_close")
        # ... and the default is read nowhere but the resolver (and the
        # setting line's source clause names it only as text)
        backtester_tree = ast.parse(inspect.getsource(backtester))
        named = {func.name for func in ast.walk(backtester_tree)
                 if isinstance(func, ast.FunctionDef)
                 and any(isinstance(n, ast.Name) and n.id == "BUY_MIN_DAYS_TO_CLOSE_DEFAULT"
                         for n in ast.walk(func))}
        assert named == {"_resolve_buy_min_days_to_close"}
        # ... and _find_entry is the only place the backtest applies it: no
        # other backtester code names closes_far_enough or _buy_rule_close
        # (as a call or as a value), and only _buy_rule_close names
        # _wording_close, so the rule cannot be applied a second time
        # elsewhere, on some other close
        parents = {id(child): node for node in ast.walk(backtester_tree)
                   for child in ast.iter_child_nodes(node)}

        def users(name: str) -> set[str]:
            found = set()
            for node in ast.walk(backtester_tree):
                if ((isinstance(node, ast.Name) and node.id == name)
                        or (isinstance(node, ast.Attribute) and node.attr == name)):
                    owner = parents.get(id(node))
                    while owner is not None and not isinstance(
                            owner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        owner = parents.get(id(owner))
                    found.add("<module>" if owner is None else owner.name)
            return found

        assert users("closes_far_enough") == {"_find_entry"}
        assert users("_buy_rule_close") == {"_find_entry"}
        assert users("_wording_close") == {"_buy_rule_close"}

    def test_ast_only_the_other_choices_and_per_category_k_name_a_close_choice(self):
        # _entries_for_band's private _close_days makes one pass apply a
        # "Skip if closing within" choice other than the run's own. Only the
        # code that finds the other choices' entries names it:
        # _close_choice_entries (a band sweep's, once per Tier floors
        # setting) and _sweep_from_candidates' branch for a run without a
        # band sweep, per-category k's own scan in _sweep_from_candidates
        # (its fixed rules: "off", the tier floors off, band 0-1), and the
        # two scans there for the Models tab and the side-by-side rankings
        # (model mode's fixed rules, the same as per-category k's, and the
        # saved settings' own rules), each when no family already holds its
        # entries. Every other pass, the run's own included, leaves it out
        # and applies the run's minimum
        functions = {node.name: node for node in ast.walk(ast.parse(inspect.getsource(backtester)))
                     if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        naming: dict[str, list] = {}
        for name, func in functions.items():
            for call in _calls_to(func, "_entries_for_band"):
                if any(k.arg == "_close_days" for k in call.keywords):
                    naming.setdefault(name, []).append(call)
        assert set(naming) == {"_close_choice_entries", "_sweep_from_candidates"}

        def chosen(call: ast.Call) -> str:
            return next(ast.unparse(k.value) for k in call.keywords if k.arg == "_close_days")

        # _close_choice_entries: its one scan with no minimum (0 is off), and
        # each choice's rescans, looping over the choices it was handed
        assert sorted(chosen(c) for c in naming["_close_choice_entries"]) == ["0", "days"]
        choices = functions["_close_choice_entries"]
        [loop] = [n for n in ast.walk(choices) if isinstance(n, ast.For)
                  and ast.unparse(n.target) == "days"]
        assert ast.unparse(loop.iter) == "close_days"
        # _sweep_from_candidates: one call, inside the branch a run without a
        # band sweep takes for the other choices, once per choice
        sweep = functions["_sweep_from_candidates"]
        [branch] = [n for n in ast.walk(sweep) if isinstance(n, ast.If)
                    and ast.unparse(n.test) == "close_days and (not band_sweep)"]
        [loop] = [n for n in branch.body if isinstance(n, ast.For)]
        assert (ast.unparse(loop.target), ast.unparse(loop.iter)) == ("days", "close_days")
        call, own_scan, model_scan, saved_scan = naming["_sweep_from_candidates"]
        # ... the two for the Models tab and the side-by-side rankings, each
        # inside the branch those replays open: model mode's entries
        # (per-category k's fixed rules), which saved settings with a table
        # trade too, and which K by days is measured on when the saved
        # settings trade a model, and the saved settings' own, each scanned only
        # when no list already holds them
        by_test = {ast.unparse(n.test): _calls_to(n, "_entries_for_band") for n in sweep.body
                   if isinstance(n, ast.If) and _calls_to(n, "_entries_for_band")}
        assert by_test["replays_wanted or table_wanted"] == [model_scan]
        [table] = [n for n in ast.walk(sweep) if isinstance(n, ast.Assign)
                   and [ast.unparse(t) for t in n.targets] == ["table_wanted"]]
        assert ast.unparse(table.value) == (
            "(rankings_wanted or days_wanted) and saved_rule.settings is not None "
            "and (saved_rule.settings.category_k is not None) "
            "or (days_wanted and saved_rule.settings is None)")
        assert by_test["(replays_wanted or rankings_wanted or days_wanted) "
                       "and saved_rule.settings is not None"] == [saved_scan]
        assert ast.unparse(model_scan) == ("_entries_for_band(candidates, no_band, "
                                           "tier_floors=False, _close_days=0)")
        assert ast.unparse(saved_scan) == (
            "_entries_for_band(candidates, band, tier_floors=saved_rule.settings.tier_floors, "
            "_close_days=close or 0)")
        assert call in [c for stmt in loop.body for c in _calls_to(stmt, "_entries_for_band")]
        assert chosen(call) == "days"
        # ... and per-category k's one scan of its own, inside the branch
        # its switch opens, at "off" with the tier floors off at band 0-1
        [category_k] = [n for n in sweep.body if isinstance(n, ast.If)
                        and ast.unparse(n.test) == "category_k_sweep"
                        and _calls_to(n, "_entries_for_band")]
        assert _calls_to(category_k, "_entries_for_band") == [own_scan]
        assert ast.unparse(own_scan) == ("_entries_for_band(candidates, no_band, "
                                         "tier_floors=False, _close_days=0)")
        # ... and the choices it loops over are the resolver's, with the
        # family on only
        [assigned] = [n for n in ast.walk(sweep) if isinstance(n, ast.Assign)
                      and [ast.unparse(t) for t in n.targets] == ["close_days"]]
        assert ast.unparse(assigned.value) == (
            "_resolve_close_choices(candidates.buy_min_days_to_close) if close_sweep else ()")

    def test_ast_the_backtest_reads_ladders_through_the_one_definition(self):
        # The backtest's one-open-trade-per-ladder rule labels each market
        # through the same scanner.ladder_keys the live rule reads, so the two
        # paths cannot disagree about which markets share a ladder
        assert _function_calls(backtester, "_simulate_at_discount", "_ladder_keys_dict")
        assert _function_calls(backtester, "_ladder_keys_dict", "ladder_keys")
        # ... and a question worked out from the market uses the grouping key
        assert _function_calls(backtester, "_ladder_keys_dict", "_ts_group_key")

    def test_keyword_values_finds_every_call(self):
        # The helper the pin above reads: a call without the keyword is a None,
        # so a second, unwired call cannot hide behind the first one
        source = ("def f():\n"
                  "    g(1, k=a)\n"
                  "    g(2)\n")
        module = SimpleNamespace(__name__="snippet")
        values = _keyword_values(module, "f", "g", "k", source=source)
        assert [ast.unparse(v) if v is not None else None for v in values] == ["a", None]


# ── DR-62: Kelly's denominator is the dollars AT RISK, fee included ───────────

# The headline fixture: a time-series pair whose two books have no width, so
# its mid spread (the forecast's input) is its YES-ask gap pB - pA = 0.10, a
# spread the shipped live rule admits (tier floors off, band ceiling 0.5), and
# whose leg sum 0.90 leaves a 10-cent edge. Its TRUE expected value is
# negative once the losing cell's fee is counted, while the fee-less Kelly
# denominator calls it positive (f* -0.0121 against +0.0141 at k 0.75).
_DR62_PA, _DR62_PB, _DR62_NA, _DR62_NB = 0.20, 0.30, 0.80, 0.70


def _fee_less_kelly_fraction(pA: float, pB: float, nB: float, nA: float | None = None) -> float:
    """The PRE-DR-62 time-series Kelly fraction: net_spread over the fee-LESS
    cost (price_a + price_b). Kept only so the tests below can state, in their
    own terms, what the old gate concluded — never what the code now does.
    p reads the four quotes' mid spread, nA defaulting to 1 - pA."""
    nA = 1.0 - pA if nA is None else nA
    net_spread = (1.0 - pA - nB) - fee_per_pair_approx(pA, nB)
    p = time_series_profit_prob(config.time_series_mid_spread(pA, nA, pB, nB))
    return p - (1.0 - p) / (net_spread / (pA + nB))


def _fee_shrunk_n(kelly_f: float, price_a: float, price_b: float, balance: float) -> int:
    """compute_trade's budget-to-contracts step (capped Kelly budget, then the
    exact-fee shrink loop), so a test can size the SAME pair under a different
    Kelly fraction and compare the two counts."""
    budget = balance * min(config.BUDGET_FRACTION, kelly_f)
    n = int(budget / (price_a + price_b))
    fee_a, fee_b = fee_leg_exact(n, price_a), fee_leg_exact(n, price_b)
    while n > 0 and n * (price_a + price_b) + fee_a + fee_b > budget:
        n -= 1
        fee_a, fee_b = fee_leg_exact(n, price_a), fee_leg_exact(n, price_b)
    return n


def _backtester_trades(pA: float, pB: float, nA: float, nB: float) -> list:
    """Replay ONE time-series pair through backtester._simulate_at_discount and
    return the trades it entered (empty when its Kelly gate rejected the pair).

    Goes through the real Pass 1b/Pass 2 code rather than re-deriving the
    formula in the test, which is the whole point: the backtester replays the
    live admission rule, so a divergence here is a divergence nothing else in
    the suite would catch.
    """
    entry_date = date(2026, 1, 5)
    mA = {"ticker": "EA", "title": "A", "result": "yes",
          "close_time": "2026-02-01T00:00:00+00:00",
          "settlement_ts": "2026-02-14T00:00:00+00:00"}
    mB = {"ticker": "EB", "title": "B", "result": "yes",
          "close_time": "2026-02-14T00:00:00+00:00",
          "settlement_ts": "2026-02-14T00:00:00+00:00"}
    rec = {
        "pair_type": "time_series",
        "canon": "dr62 pair",
        "group_key": "dr62",
        "entry": {"mA": mA, "mB": mB, "pA": pA, "pB": pB, "nA": nA, "nB": nB,
                  "entry_date": entry_date, "gap_days": 13},
    }
    return backtester._simulate_at_discount([rec], entry_date, 10_000.0).trades


def _backtester_kelly_fraction(pA: float, pB: float, nA: float, nB: float) -> float:
    """The capped Kelly fraction the backtester puts on that one trade."""
    trades = _backtester_trades(pA, pB, nA, nB)
    assert len(trades) == 1
    return trades[0].kelly_fraction


@pytest.mark.usefixtures("pre_toggle_defaults")
class TestKellyRiskIncludesFees:
    """Kelly's "b" divides by the dollars actually AT RISK, and the fee is one
    of them: a losing pair loses total_cost_with_fees in full, so the fee-less
    denominator made f* > 0 whenever p*net_spread > q*(price_a + price_b) while
    true positive EV needs p*net_spread > q*(price_a + price_b + fee). The gate
    overstated EV by exactly q*fee on every pair (DR-62).

    What the fixed gate guarantees is positive EV under the CONTINUOUS fee
    approximation — nothing about the ceiling-rounded exact fee the trade is
    charged. fee_per_pair_approx sits below fee_leg_exact, so a spec on the
    boundary can still be EV-negative on its own fields at single-digit n; that
    residual is pinned by test_small_n_can_still_be_ev_negative_on_exact_fees
    rather than papered over. Worked under pre_toggle_defaults (k 0.75, a 20% cap)."""

    def test_the_headline_fixture_is_rejected(self):
        # THE pin. Accepted by a fee-less denominator, rejected now.
        assert _fee_less_kelly_fraction(_DR62_PA, _DR62_PB, _DR62_NB, _DR62_NA) > 0
        assert _ts_kelly_fraction(_DR62_PA, _DR62_PB, _DR62_NB, _DR62_NA) < 0
        pair = make_pair(pA=_DR62_PA, pB=_DR62_PB, nA=_DR62_NA, nB=_DR62_NB,
                         pair_type="time_series")
        assert compute_trade(pair, 1_000_000) is None

    def test_the_headline_fixtures_true_ev_is_negative(self):
        # Stated in EV terms rather than in Kelly terms, so the two readings of
        # this pair are side by side: what the old gate implicitly modelled,
        # and what the module's own settlement model says.
        fee = fee_per_pair_approx(_DR62_PA, _DR62_NB)
        net_spread = (1.0 - _DR62_PA - _DR62_NB) - fee
        p = time_series_profit_prob(
            config.time_series_mid_spread(_DR62_PA, _DR62_NA, _DR62_PB, _DR62_NB))
        q = 1.0 - p
        ev_fee_less = p * net_spread - q * (_DR62_PA + _DR62_NB)
        ev_true = p * net_spread - q * (_DR62_PA + _DR62_NB + fee)
        assert ev_fee_less > 0
        assert ev_true < 0
        # The gap between the two readings is exactly q * fee, always
        assert ev_fee_less - ev_true == pytest.approx(q * fee)

    def test_the_overstatement_is_q_times_the_fee_for_any_pair(self):
        # Not a property of the fixture: the two EV expressions differ by q*fee
        # for every price pair and every chance of profit, so a bet that is
        # rarely lost (q = 0.05 here) barely moves, while the time-series bet
        # (q = k * its mid spread) can move far more.
        for price_a, price_b, p in ((0.30, 0.40, 0.775), (0.20, 0.30, 0.95),
                                    (0.16, 0.21, 0.385)):
            fee = fee_per_pair_approx(price_a, price_b)
            net_spread = (1.0 - price_a - price_b) - fee
            q = 1.0 - p
            ev_fee_less = p * net_spread - q * (price_a + price_b)
            ev_true = p * net_spread - q * (price_a + price_b + fee)
            assert ev_fee_less - ev_true == pytest.approx(q * fee)

    def test_a_profitable_pair_is_still_accepted_and_sizes_no_larger(self):
        # The gate is strictly TIGHTER, never looser: the same pair still
        # trades, at the same count or a smaller one.
        pair = make_pair(pA=_TS_PA, pB=_TS_PB, nA=_TS_NA, nB=_TS_NB,
                         pair_type="time_series")
        spec = compute_trade(pair, 1_000_000)
        assert spec is not None
        fee_less_f = _fee_less_kelly_fraction(_TS_PA, _TS_PB, _TS_NB)
        assert spec.kelly_fraction < fee_less_f
        old_n = _fee_shrunk_n(fee_less_f, _TS_PA, _TS_NB, 10_000.0)
        assert 0 < spec.x <= old_n

    @pytest.mark.parametrize("kwargs", [
        {"pA": _TS_PA, "pB": _TS_PB, "nA": _TS_NA, "nB": _TS_NB,
         "pair_type": "time_series"},
    ])
    def test_accepted_specs_have_positive_ev_on_their_own_fields(self, kwargs):
        # A spot-check on THIS fixture, not a property of the gate. The gate
        # prices with fee_per_pair_approx, which UNDERESTIMATES the
        # ceiling-rounded fee_leg_exact that min_payoff and total_cost_with_fees
        # are built from — so the identity only holds at sizes where the two
        # converge. The fixture sizes in the thousands, where the rounding is
        # negligible; test_small_n_can_still_be_ev_negative_on_exact_fees below
        # pins the residual at the other end so it is documented rather than
        # rediscovered.
        spec = compute_trade(make_pair(**kwargs), 1_000_000)
        assert spec is not None
        assert spec.x > 100  # the regime this identity is asserted for
        q = 1.0 - spec.kelly_p
        assert spec.kelly_p * spec.min_payoff - q * spec.total_cost_with_fees > 0

    def test_small_n_can_still_be_ev_negative_on_exact_fees(self):
        # The residual the gate does NOT close, pinned so nobody restates the
        # guarantee as "positive EV on the spec's own fields". Accepted at
        # n = 31, yet p*min_payoff - q*total_cost_with_fees is a quarter-cent
        # NEGATIVE, entirely because the exact per-leg fee is ceiling-rounded
        # above fee_per_pair_approx. compute_trade's check that the exact-fee
        # win pays more than nothing bounds this regime; it does not
        # eliminate it. Both books have no width, so
        # the mid spread is the YES-ask gap 0.13.
        pair = make_pair(pA=0.31, pB=0.44, nA=0.69, nB=0.56,
                         pair_type="time_series")
        spec = compute_trade(pair, 1_000_000)
        assert spec is not None
        assert spec.x == 31
        assert spec.min_payoff > 0  # the backstop that bounds the shortfall
        q = 1.0 - spec.kelly_p
        ev = spec.kelly_p * spec.min_payoff - q * spec.total_cost_with_fees
        assert ev == pytest.approx(-0.0025, abs=1e-3)
        # ...and the approximation the gate priced with says the opposite
        price_a, price_b = leg_prices(spec.pair)
        approx_fee = fee_per_pair_approx(price_a, price_b) * spec.x
        assert approx_fee < spec.total_cost_with_fees - spec.total_cost

    @staticmethod
    def _zero_payoff_case(depth: str, *, no_ask: str = "0.97") -> tuple:
        """
        Price a pair with a YES ask of 0.01 through enrichment, off hand-built order books.

        Market A's NO bid 0.99 is the YES leg's ask of 0.01, and market B's
        YES bid (1 - no_ask) is the NO leg's ask of no_ask, each holding
        `depth` contracts. Each market's YES bid equals its YES ask, so both
        books have no width and the mid spread is the gap between the two
        YES asks (0.02 at the default NO ask). Tier floors are off and the
        band is 0-1, so no spread rule refuses the pair.

        Args:
            depth (str): The contracts on each leg's one level.
            no_ask (str): The NO leg's ask in dollars.

        Returns:
            tuple: (the priced CandidatePair, the LiveSettings it was priced
                with: k 0.40, a 20% size cap).
        """
        early = datetime(2027, 3, 1, tzinfo=UTC)
        yes_b = f"{1.0 - float(no_ask):.4f}"
        pair = CandidatePair(
            market_a=SimpleNamespace(ticker="EARLY", close_time=early),
            market_b=SimpleNamespace(ticker="LATE", close_time=early + timedelta(days=10)),
            pA=0.01, pB=float(yes_b), nA=0.99, nB=float(no_ask), tradeable=True,
            canonical_title="exactly-zero pair", pair_type="time_series")
        ob_a = {"no": [["0.99", depth]], "yes": [["0.01", "100"]]}
        ob_b = {"yes": [[yes_b, depth]], "no": [[no_ask, "50"]]}
        settings = LiveSettings(tier_floors=False, spread_band=(0.0, 1.0),
                                interval_discount=0.40, size_cap=0.20)
        priced, refused = scanner._enrich_pair(pair, ob_a, ob_b, 100_000, settings=settings,
                                               cash_cents=None, log=_silent)
        assert refused is None
        return priced, settings

    def test_a_win_that_pays_exactly_nothing_forms_no_spec(self):
        # One pair at 0.01 + 0.97 costs $0.98, and each leg's fee rounds up to
        # a cent, so a win pays exactly nothing, which float evaluates a hair
        # above zero. At k 0.40 the chance of profit is 1 - 0.40 x 0.02 =
        # 0.992, and Kelly at the approximate fee still wants the pair, so
        # the book's one contract would be bought to lose $1.00 in the
        # in-between cell and win nothing otherwise
        assert 1 * (1.0 - 0.01 - 0.97) - 0.01 - 0.01 > 0
        priced, settings = self._zero_payoff_case("1")
        assert priced.mid_spread == pytest.approx(0.02)
        assert strategy._kelly_p_at(priced, 0.40) == pytest.approx(0.992)
        assert compute_trade(priced, 100_000, settings=settings, quiet=True) is None
        # Control: with 2 contracts on the book a win pays $0.02, and the
        # trade is sized
        priced, settings = self._zero_payoff_case("2")
        spec = compute_trade(priced, 100_000, settings=settings, quiet=True)
        assert spec is not None and spec.x == 2
        assert spec.min_payoff == pytest.approx(0.02)

    def test_the_check_reads_the_count_left_after_the_cash_shrink(self):
        # 5 contracts on the book; the sizer picks 2 pairs, which win $0.02
        # but cost $1.98 with fees. With $1.98 of cash they are bought; with
        # $1.97 the cash shrink drops to 1 pair, whose win pays nothing
        priced, settings = self._zero_payoff_case("5")
        spec = compute_trade(priced, 100_000, settings=settings, cash_cents=198, quiet=True)
        assert spec is not None and spec.x == 2
        assert spec.total_cost_with_fees == pytest.approx(1.98)
        assert compute_trade(priced, 100_000, settings=settings, cash_cents=197,
                             quiet=True) is None

    def test_a_win_of_a_hundredth_of_a_cent_is_still_sized(self):
        # The tolerance takes off float noise only: a NO ask of 0.9699 leaves
        # one pair a real win of $0.0001 after its two 1-cent fees, the
        # smallest a win can be on a whole-contract, hundredth-of-a-cent book.
        # Its expected value at the exact fees is still negative (the DR-62
        # residual: compute_trade checks the win, not the expected value), so
        # this pins only that a real win is never mistaken for noise
        priced, settings = self._zero_payoff_case("1", no_ask="0.9699")
        spec = compute_trade(priced, 100_000, settings=settings, quiet=True)
        assert spec is not None and spec.x == 1
        assert spec.min_payoff == pytest.approx(0.0001, abs=1e-12)

    def test_all_three_sizers_agree_by_value(self):
        # CLAUDE.md's AST pins cover WHICH helper each sizer calls, never the
        # arithmetic around it — so the fee-inclusive denominator is pinned here
        # by value, across strategy, dashboard and the backtester.
        expected = _ts_kelly_fraction(_TS_PA, _TS_PB, _TS_NB)
        live = compute_trade(
            make_pair(pA=_TS_PA, pB=_TS_PB, nA=_TS_NA, nB=_TS_NB,
                      pair_type="time_series"),
            1_000_000,
        )
        assert live is not None
        assert live.kelly_fraction == pytest.approx(expected)
        assert dashboard._kelly_fraction(
            _TS_PA, _TS_NA, _TS_PB, _TS_NB, "time_series") == pytest.approx(expected)
        assert _backtester_kelly_fraction(
            _TS_PA, _TS_PB, _TS_NA, _TS_NB) == pytest.approx(expected)
        # None of the three is the pre-DR-62 value
        assert expected < _fee_less_kelly_fraction(_TS_PA, _TS_PB, _TS_NB)

    def test_the_backtester_also_rejects_the_headline_fixture(self):
        # The backtest replays the live admission rule, which is why no
        # backtest could ever have surfaced this — so the mirror is pinned on
        # the rejection too, not only on the value.
        assert _backtester_trades(_DR62_PA, _DR62_PB, _DR62_NA, _DR62_NB) == []
        # Sanity: the same harness DOES enter the profitable fixture, so the
        # emptiness above is the Kelly gate and not a broken fixture.
        assert len(_backtester_trades(_TS_PA, _TS_PB, _TS_NA, _TS_NB)) == 1

    def test_reported_profit_ratio_keeps_the_fee_less_denominator(self):
        # The split is deliberate: Kelly's b is the fee-INCLUSIVE risk, while
        # TradeSpec.profit_ratio stays return-on-contract-cost so
        # monthly_profit_ratio (select_portfolio's ranking key) and the prod
        # log's Profit Ratio column keep their published meaning.
        spec = compute_trade(
            make_pair(pA=_TS_PA, pB=_TS_PB, nA=_TS_NA, nB=_TS_NB,
                      pair_type="time_series"),
            1_000_000,
        )
        assert spec is not None
        price_a, price_b = leg_prices(spec.pair)
        fee = fee_per_pair_approx(price_a, price_b)
        net_spread = (1.0 - price_a - price_b) - fee
        assert spec.profit_ratio == pytest.approx(net_spread / (price_a + price_b))
        assert spec.profit_ratio != pytest.approx(net_spread / (price_a + price_b + fee))


class TestSelectPortfolio:
    def test_empty_input(self):
        assert select_portfolio([], 100_000, pair_choice=WIDEST) == []

    def test_returns_best_monthly_return_first(self):
        high = make_spec(monthly_profit_ratio=0.20, total_cost=50.0)
        low = make_spec(monthly_profit_ratio=0.05, total_cost=50.0)
        result = select_portfolio([low, high], 100_000, pair_choice=WIDEST)
        assert result[0] is high

    def test_greedy_stops_when_balance_insufficient(self):
        spec = make_spec(total_cost=600.0)
        # Balance of $500 cannot afford a $600 trade
        result = select_portfolio([spec], 50_000, pair_choice=WIDEST)  # $500
        assert result == []

    def test_selects_all_that_fit(self):
        a = make_spec(monthly_profit_ratio=0.20, total_cost=200.0)
        b = make_spec(monthly_profit_ratio=0.10, total_cost=200.0)
        # $500 balance fits both ($400 total cost)
        result = select_portfolio([a, b], 50_000, pair_choice=WIDEST)
        assert len(result) == 2

    def test_equal_returns_keep_the_order_they_came_in(self):
        # The ranking is the monthly return alone, and Python's sort is stable
        # under reverse=True: specs with equal returns come out in the order
        # they were handed in, whichever order that is
        tied = [make_spec(monthly_profit_ratio=0.10, total_cost=10.0) for _ in range(3)]
        best = make_spec(monthly_profit_ratio=0.20, total_cost=10.0)
        worst = make_spec(monthly_profit_ratio=0.05, total_cost=10.0)
        for order in ([0, 1, 2], [2, 0, 1], [1, 2, 0]):
            first, second, third = (tied[i] for i in order)
            got = select_portfolio([first, worst, second, best, third], 100_000, pair_choice=WIDEST)
            assert [id(s) for s in got] == [id(s) for s in (best, first, second, third, worst)]

    def test_partial_selection_when_second_trade_doesnt_fit(self):
        cheap = make_spec(monthly_profit_ratio=0.10, total_cost=100.0)
        expensive = make_spec(monthly_profit_ratio=0.05, total_cost=500.0)
        # Balance = $200: cheap fits, expensive doesn't
        result = select_portfolio([cheap, expensive], 20_000, pair_choice=WIDEST)
        assert cheap in result
        assert expensive not in result

    def test_budget_accounts_for_taker_fees(self):
        # Contract cost alone fits the $500 balance, but the real cash need
        # (cost + both legs' fees) does not — the trade must be skipped, or
        # order submission would be rejected for insufficient funds.
        spec = make_spec(total_cost=498.0, total_cost_with_fees=503.0)
        assert select_portfolio([spec], 50_000, pair_choice=WIDEST) == []
        # Sanity: with fees still inside the balance, it is selected
        spec_ok = make_spec(total_cost=490.0, total_cost_with_fees=499.0)
        assert select_portfolio([spec_ok], 50_000, pair_choice=WIDEST) == [spec_ok]


def _ladder_market(ticker: str, event_ticker: str, title: str) -> SimpleNamespace:
    """A market with just the fields the ladder labels are built from."""
    return SimpleNamespace(ticker=ticker, event_ticker=event_ticker, title=title, subtitle="")


def _ladder_spec(market_a, market_b, *, pair_type: str | None = "time_series",
                 ratio: float = 0.10, cost: float = 10.0,
                 expected: float | None = None) -> TradeSpec:
    """A spec on two given markets, costing `cost` dollars, ranked by `ratio`
    at the "Widest gap" pair choice and by `expected` at the other."""
    pair = SimpleNamespace(pair_type=pair_type, market_a=market_a, market_b=market_b)
    return TradeSpec(pair=pair, x=1, y=1, total_cost=cost, total_cost_with_fees=cost,
                     min_payoff=0.10, profit_ratio=0.05, days_to_close=30,
                     monthly_profit_ratio=ratio, kelly_p=0.90, kelly_fraction=0.10,
                     expected_monthly_return=expected)


# One question asked at four deadlines, all listed in one event
_STAR = "Will SpaceX launch another Starship by %s?"
_R1, _R2, _R3, _R4 = (_ladder_market(f"STAR-{d}", "KXSTAR-14", _STAR % f"March {d}, 2026")
                      for d in (1, 10, 20, 30))
# A question on its own event, sharing no label with the Starship ladder
_OTHER_A = _ladder_market("RAIN-1", "KXRAIN-1", "Will it rain in NYC by March 1, 2026?")
_OTHER_B = _ladder_market("RAIN-2", "KXRAIN-2", "Will it rain in NYC by March 11, 2026?")


class TestSelectPortfolioPairChoice:
    """The run's pair choice decides what select_portfolio ranks by: profit if
    it wins, per 30 days ("Widest gap"), or what a trade is expected to earn on
    the money at risk, per 30 days ("Highest expected return")."""

    @staticmethod
    def _specs(*scores):
        """One spec per (profit if it wins, expected return), each on two
        markets and a question of its own, $10 each."""
        return [_ladder_spec(
            _ladder_market(f"Q{n}-1", f"KXQ{n}A-1", f"Will item {n} ship by March 1, 2026?"),
            _ladder_market(f"Q{n}-2", f"KXQ{n}B-1", f"Will item {n} ship by March 11, 2026?"),
            ratio=ratio, expected=expected) for n, (ratio, expected) in enumerate(scores)]

    def test_each_choice_ranks_by_its_own_score(self):
        specs = self._specs((0.30, 0.01), (0.20, 0.03), (0.10, 0.02))
        assert select_portfolio(specs, 100_000, pair_choice="widest") == specs
        assert select_portfolio(specs, 100_000, pair_choice="expected") == [
            specs[1], specs[2], specs[0]]
        # With cash for one trade, the choice decides which is bought
        for choice, bought in (("widest", specs[0]), ("expected", specs[1])):
            assert select_portfolio(specs, 1_000, pair_choice=choice) == [bought]

    @pytest.mark.parametrize("choice", config.PAIR_CHOICES)
    def test_equal_scores_keep_the_order_they_came_in(self, choice):
        specs = self._specs(*[(0.10, 0.10)] * 4)
        for order in ([0, 1, 2, 3], [3, 1, 0, 2], [2, 3, 1, 0]):
            given = [specs[i] for i in order]
            assert select_portfolio(given, 100_000, pair_choice=choice) == given

    def test_one_question_gives_one_trade_the_highest_expected(self, caplog):
        # Three pairs of one event, as the finder hands them on at this choice:
        # the best is bought, and the two others are on its ladder. Two reuse
        # one of its contracts and one shares only the event
        wide = _ladder_spec(_R1, _R4, ratio=0.30, expected=0.01)
        best = _ladder_spec(_R1, _R2, ratio=0.10, expected=0.05)
        apart = _ladder_spec(_R3, _R4, ratio=0.20, expected=0.04)
        with caplog.at_level(logging.INFO):
            assert select_portfolio([wide, apart, best], 100_000,
                                    pair_choice="expected") == [best]
        assert select_portfolio([wide, apart, best], 100_000, pair_choice="widest") == [wide]

    def test_a_question_s_next_pair_is_bought_when_the_best_does_not_fit(self):
        dear = _ladder_spec(_R1, _R2, expected=0.05, cost=50.0)
        next_best = _ladder_spec(_R3, _R4, expected=0.04, cost=10.0)
        assert select_portfolio([dear, next_best], 2_000, pair_choice="expected") == [next_best]

    def test_a_spec_with_no_score_is_never_picked_by_expected_return(self, caplog):
        scored, bare = _ladder_spec(_R1, _R2, expected=0.01), _ladder_spec(_OTHER_A, _OTHER_B)
        with caplog.at_level(logging.WARNING):
            assert select_portfolio([bare, scored], 100_000, pair_choice="expected") == [scored]
        [record] = caplog.records
        assert "RAIN-1 / RAIN-2" in record.getMessage()
        assert "no expected return to rank it by" in record.getMessage()
        # "Widest gap" does not read the score
        assert len(select_portfolio([bare, scored], 100_000, pair_choice="widest")) == 2

    @pytest.mark.parametrize("wrong", [None, "", "Widest", "win-profit", 1])
    def test_an_unknown_choice_is_refused(self, wrong):
        for specs in ([], self._specs((0.1, 0.1))):
            with pytest.raises(ValueError, match="pair_choice"):
                select_portfolio(specs, 100_000, pair_choice=wrong)

    def test_a_caller_that_leaves_it_out_fails(self):
        with pytest.raises(TypeError, match="pair_choice"):
            select_portfolio([], 100_000)

    @pytest.mark.parametrize("run", ["_run_prod", "_run_dev"])
    def test_ast_both_run_types_pass_the_run_s_own_choice(self, run):
        # A constant, a default or the saved defaults' choice here would rank a
        # one-run override (--pair-choice) by the wrong rule
        values = _keyword_values(main, run, "select_portfolio", "pair_choice")
        assert [ast.unparse(value) for value in values] == ["settings.pair_choice"]
        # ... and the finder reads the choice from the same settings
        finders = _keyword_values(main, run, "find_time_series_pairs", "settings")
        assert finders and {ast.unparse(value) for value in finders} == {"settings"}

    def test_no_other_module_calls_the_picker(self):
        for path in Path(config.__file__).parent.glob("*.py"):
            calls = [node for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
                     if isinstance(node, ast.Call)
                     and getattr(node.func, "id", getattr(node.func, "attr", None))
                     == "select_portfolio"]
            assert len(calls) == (2 if path.name == "main.py" else 0), path.name


class TestSelectPortfolioLadders:
    """select_portfolio picks at most one time-series trade per ladder (one
    question at several deadlines): two markets share a ladder when they share
    an event or ask the same question once the dates are removed. Held
    positions count, and so do specs picked earlier in the run. A spec that
    is not time-series is refused before the ranking and claims nothing."""

    def test_two_time_series_specs_on_one_ladder_take_only_the_better(self, caplog):
        best = _ladder_spec(_R1, _R3, ratio=0.20)
        second = _ladder_spec(_R2, _R4, ratio=0.10)
        # The two share no ticker, so only the ladder rule can stop the second
        with caplog.at_level(logging.INFO):
            assert select_portfolio([second, best], 100_000, pair_choice=WIDEST) == [best]
        assert ("Time-series trades skipped because the account already holds, or "
                "this run already picked, a trade on the same ladder: 1") in caplog.text

    def test_specs_on_different_ladders_are_both_taken(self, caplog):
        star = _ladder_spec(_R1, _R3, ratio=0.20)
        rain = _ladder_spec(_OTHER_A, _OTHER_B, ratio=0.10)
        with caplog.at_level(logging.INFO):
            assert select_portfolio([rain, star], 100_000, pair_choice=WIDEST) == [star, rain]
        # Silent at zero
        assert "on the same ladder" not in caplog.text

    def test_a_held_event_blocks_a_time_series_spec(self):
        star = _ladder_spec(_R1, _R3, ratio=0.20)
        rain = _ladder_spec(_OTHER_A, _OTHER_B, ratio=0.10)
        held = frozenset({("event", "KXSTAR-14")})
        assert select_portfolio([star, rain], 100_000, held_ladders=held,
                                pair_choice=WIDEST) == [rain]

    def test_a_held_event_of_market_b_alone_blocks_a_time_series_spec(self):
        rain = _ladder_spec(_OTHER_A, _OTHER_B, ratio=0.10)
        # Only the later market is in the held event
        held = frozenset({("event", "KXRAIN-2")})
        assert not held & scanner.market_ladder_keys(_OTHER_A)
        assert select_portfolio([rain], 100_000, held_ladders=held, pair_choice=WIDEST) == []

    def test_a_picked_spec_claims_the_ladders_of_its_market_b_too(self):
        first = _ladder_spec(_OTHER_A, _OTHER_B, ratio=0.20)
        # A different question whose later market shares the rain spec's later event
        snow_a = _ladder_market("SNOW-1", "KXSNOW-1", "Will it snow in NYC by March 1, 2026?")
        snow_b = _ladder_market("SNOW-2", "KXRAIN-2", "Will it snow in NYC by March 11, 2026?")
        second = _ladder_spec(snow_a, snow_b, ratio=0.10)
        shared = scanner.pair_ladder_keys(first.pair) & scanner.pair_ladder_keys(second.pair)
        assert shared == frozenset({("event", "KXRAIN-2")})
        assert select_portfolio([first, second], 100_000, pair_choice=WIDEST) == [first]

    @pytest.mark.parametrize("pair_type", _OTHER_PAIR_TYPES, ids=_OTHER_PAIR_TYPE_IDS)
    def test_a_spec_of_another_type_is_refused_and_claims_nothing(self, caplog, pair_type):
        # Ranked first, on the very tickers and ladder of a time-series spec,
        # and costing all the cash: had it claimed a ticker, a ladder or the
        # cash, the time-series spec would be refused
        odd = _ladder_spec(_R1, _R3, pair_type=pair_type, ratio=0.30, cost=1_000.0)
        ts = _ladder_spec(_R1, _R3, ratio=0.10, cost=1_000.0)
        with caplog.at_level(logging.INFO):
            got = select_portfolio([ts, odd], 100_000, pair_choice=WIDEST)
        assert [id(s) for s in got] == [id(ts)]
        # One WARNING, naming the spec (by its tickers: its pair has no
        # title) and its type; the ladder rule refused nothing
        assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == [
            f"Trade on STAR-1 / STAR-20 not picked for the portfolio: its type is "
            f"{pair_type!r}, not a time-series pair, and the bot trades time-series pairs "
            "only"]
        assert "on the same ladder" not in caplog.text
        # Alone, off every held ladder, it is still refused
        assert select_portfolio([odd], 100_000, pair_choice=WIDEST) == []

    @pytest.mark.parametrize("pair_type", _OTHER_PAIR_TYPES, ids=_OTHER_PAIR_TYPE_IDS)
    def test_a_spec_of_another_type_behind_a_pick_on_its_ticker_is_still_refused(
            self, caplog, pair_type):
        # A time-series spec with the better return is picked first; a spec of
        # another type ranked after it shares one of its tickers. The refusal
        # comes before the ranking, so that spec still gets its one WARNING:
        # it is refused for its type, not skipped in silence by the rule
        # against reusing a ticker
        ts = _ladder_spec(_R1, _R3, ratio=0.30)
        odd = _ladder_spec(_R1, _OTHER_B, pair_type=pair_type, ratio=0.10)
        with caplog.at_level(logging.INFO):
            got = select_portfolio([odd, ts], 100_000, pair_choice=WIDEST)
        assert [id(s) for s in got] == [id(ts)]
        assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == [
            f"Trade on STAR-1 / RAIN-2 not picked for the portfolio: its type is "
            f"{pair_type!r}, not a time-series pair, and the bot trades time-series pairs "
            "only"]
        # Control: the same spec as a time-series pair is skipped by the
        # ticker rule, with no line at all (not even the ladder rule's)
        caplog.clear()
        same = _ladder_spec(_R1, _OTHER_B, ratio=0.10)
        with caplog.at_level(logging.INFO):
            got = select_portfolio([same, ts], 100_000, pair_choice=WIDEST)
        assert [id(s) for s in got] == [id(ts)]
        assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
        assert "on the same ladder" not in caplog.text

    def test_a_held_question_blocks_a_time_series_spec(self):
        # The same question listed in another event, one we hold a position in
        elsewhere = _ladder_market("STAR-APR", "KXSTAR-15", _STAR % "April 9, 2026")
        held = scanner.market_ladder_keys(elsewhere)
        assert ("event", "KXSTAR-14") not in held
        star = _ladder_spec(_R1, _R3, ratio=0.20)
        # The only label the two share is the question
        assert {kind for kind, _ in held & scanner.pair_ladder_keys(star.pair)} == {"question"}
        assert select_portfolio([star], 100_000, held_ladders=held, pair_choice=WIDEST) == []
        # control: holding a position on an unrelated ladder blocks nothing
        other = scanner.market_ladder_keys(_OTHER_A)
        assert select_portfolio([star], 100_000, held_ladders=other, pair_choice=WIDEST) == [star]

    def test_a_spec_skipped_for_cash_leaves_its_ladder_free(self):
        # The better spec does not fit the balance, so it never takes the ladder
        too_dear = _ladder_spec(_R1, _R3, ratio=0.20, cost=600.0)
        fits = _ladder_spec(_R2, _R4, ratio=0.10, cost=100.0)
        assert select_portfolio([too_dear, fits], 50_000, pair_choice=WIDEST) == [fits]

    def test_no_held_ladders_is_the_same_as_an_empty_set(self):
        specs = [_ladder_spec(_R1, _R3, ratio=0.20), _ladder_spec(_R2, _R4, ratio=0.10),
                 _ladder_spec(_OTHER_A, _OTHER_B, ratio=0.05)]
        assert select_portfolio(specs, 100_000, pair_choice=WIDEST) == select_portfolio(
            specs, 100_000, held_ladders=frozenset(), pair_choice=WIDEST)


def _add_on_spec(market_a, market_b, *, ratio: float = 0.10) -> TradeSpec:
    """A time-series spec that adds to the pair the account holds on these markets."""
    spec = _ladder_spec(market_a, market_b, ratio=ratio)
    spec.pair.held = HeldPair(sides=tuple(sorted(((market_a.ticker, "yes"),
                                                  (market_b.ticker, "no")))),
                              count=30.0, cost_dollars=18.9, value_dollars=18.0,
                              fees_dollars=0.9)
    return spec


class TestSelectPortfolioAddOns:
    """An add-on to a held pair is exempt from the held ladders (they are its
    own: scanner.held_pairs adds only to a pair no other held market shares a
    ladder with) but not from the picks of this run. Every ordinary
    time-series spec on a held ladder is still refused."""

    _LADDER_LINE = ("Time-series trades skipped because the account already holds, or "
                    "this run already picked, a trade on the same ladder: ")

    def test_an_add_on_on_its_own_held_ladder_is_taken(self, caplog):
        add_on = _add_on_spec(_R1, _R3)
        held = scanner.pair_ladder_keys(add_on.pair)
        with caplog.at_level(logging.INFO):
            assert select_portfolio([add_on], 100_000, held_ladders=held,
                                    pair_choice=WIDEST) == [add_on]
        assert "on the same ladder" not in caplog.text

    @pytest.mark.parametrize("pair_type", _OTHER_PAIR_TYPES, ids=_OTHER_PAIR_TYPE_IDS)
    def test_a_spec_of_another_type_ranked_first_never_blocks_an_add_on(self, caplog,
                                                                        pair_type):
        # Ranked first on the add-on's own ladder: refused before the
        # ranking, it claims no ladder, so the add-on is taken
        odd = _ladder_spec(_R2, _R4, pair_type=pair_type, ratio=0.20)
        add_on = _add_on_spec(_R1, _R3, ratio=0.10)
        held = scanner.pair_ladder_keys(add_on.pair)
        assert scanner.pair_ladder_keys(odd.pair) & held
        with caplog.at_level(logging.INFO):
            assert select_portfolio([add_on, odd], 100_000, held_ladders=held,
                                    pair_choice=WIDEST) == [add_on]
        assert "on the same ladder" not in caplog.text
        # Control: a time-series spec picked first on that ladder (nothing
        # held, so it is taken) does block the add-on
        ts = _ladder_spec(_R2, _R4, ratio=0.20)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            assert select_portfolio([add_on, ts], 100_000, pair_choice=WIDEST) == [ts]
        assert self._LADDER_LINE + "1" in caplog.text

    def test_an_ordinary_spec_on_a_held_ladder_is_still_refused(self, caplog):
        add_on = _add_on_spec(_R1, _R3, ratio=0.10)
        ordinary = _ladder_spec(_R2, _R4, ratio=0.20)
        held = scanner.pair_ladder_keys(add_on.pair)
        with caplog.at_level(logging.INFO):
            assert select_portfolio([ordinary, add_on], 100_000,
                                    held_ladders=held, pair_choice=WIDEST) == [add_on]
        assert self._LADDER_LINE + "1" in caplog.text

    def test_a_held_pair_naming_other_markets_is_no_exemption(self, caplog):
        # A spec on the held Starship ladder carrying a HeldPair of two other
        # markets is not an add-on to it, so the held ladders still refuse it
        spec = _ladder_spec(_R1, _R3, ratio=0.10)
        spec.pair.held = HeldPair(sides=(("ZZ-1", "yes"), ("ZZ-2", "no")), count=1.0,
                                  cost_dollars=1.0, value_dollars=0.9, fees_dollars=0.1)
        held = scanner.pair_ladder_keys(spec.pair)
        with caplog.at_level(logging.INFO):
            assert select_portfolio([spec], 100_000, held_ladders=held, pair_choice=WIDEST) == []
        assert self._LADDER_LINE + "1" in caplog.text

    def test_a_held_pair_bought_the_other_way_round_is_no_exemption(self):
        # The spec's own two markets, but held NO on market A and YES on B:
        # buying it would close the held pair, not add to it
        spec = _ladder_spec(_R1, _R3, ratio=0.10)
        spec.pair.held = HeldPair(sides=((_R1.ticker, "no"), (_R3.ticker, "yes")),
                                  count=30.0, cost_dollars=18.9, value_dollars=18.0,
                                  fees_dollars=0.9)
        held = scanner.pair_ladder_keys(spec.pair)
        assert select_portfolio([spec], 100_000, held_ladders=held, pair_choice=WIDEST) == []

    @staticmethod
    def _lone_spec(new_market, held_market, *, ratio: float = 0.10) -> TradeSpec:
        """A time-series spec adding to a lone held NO leg on held_market (its partner paid out)."""
        spec = _ladder_spec(new_market, held_market, ratio=ratio)
        spec.pair.held = HeldPair(sides=((held_market.ticker, "no"),), count=30.0,
                                  cost_dollars=12.5, value_dollars=13.5, fees_dollars=0.5,
                                  labels=scanner.market_ladder_keys(held_market))
        return spec

    def test_an_add_on_to_a_lone_leg_is_taken_beside_its_own_held_ladders(self, caplog):
        # NO is held on the last rung only; a new rung on the same ladder adds to it
        spec = self._lone_spec(_R2, _R4)
        held = scanner.market_ladder_keys(_R4)
        with caplog.at_level(logging.INFO):
            assert select_portfolio([spec], 100_000, held_ladders=held,
                                    pair_choice=WIDEST) == [spec]
        assert "on the same ladder" not in caplog.text

    def test_a_lone_legs_new_market_on_another_held_ladder_is_refused(self, caplog):
        # Another held market sits on the new rung's ladder, beyond the leg's own
        other = _ladder_market("OTHER-1", "KXOTHER-1", "Will it rain by March 5, 2026?")
        new = _ladder_market("STAR-NEW", "KXOTHER-1", _STAR % "March 12, 2026")
        spec = self._lone_spec(new, _R4)
        held = scanner.market_ladder_keys(_R4) | scanner.market_ladder_keys(other)
        assert scanner.market_ladder_keys(new) & scanner.market_ladder_keys(other)
        with caplog.at_level(logging.INFO):
            assert select_portfolio([spec], 100_000, held_ladders=held, pair_choice=WIDEST) == []
        assert self._LADDER_LINE + "1" in caplog.text
        # CONTROL: with only the leg's own ladders held, it is taken
        assert select_portfolio([spec], 100_000,
                                held_ladders=scanner.market_ladder_keys(_R4),
                                pair_choice=WIDEST) == [spec]

    def test_an_add_on_picked_first_claims_its_ladder(self):
        # Two add-ons on one ladder: held_pairs never builds this, but the
        # second must still wait behind the first's pick
        first = _add_on_spec(_R1, _R3, ratio=0.20)
        second = _add_on_spec(_R2, _R4, ratio=0.10)
        held = scanner.pair_ladder_keys(first.pair) | scanner.pair_ladder_keys(second.pair)
        assert select_portfolio([second, first], 100_000, held_ladders=held,
                                pair_choice=WIDEST) == [first]

    def test_a_shrunk_add_on_keeps_its_held_pair_and_passes_the_send_check(self, caplog):
        # An add-on too big for the cash left is shrunk like any spec and is
        # still an add-on: it keeps its held pair (the trader's check before
        # the NO leg reads it), its own held ladders never block it, and it
        # claims its tickers and ladders like any pick
        held = HeldPair(sides=(("A1", "yes"), ("B1", "no")), count=30.0,
                        cost_dollars=18.9, value_dollars=18.0, fees_dollars=0.9)
        spec = _held_spec(dataclasses.replace(make_booked_pair(_HOLE_LADDER), held=held), 700)
        # A second add-on, ranked below it, whose later market asks the same
        # question ("B"): only the shrunk add-on's pick can stop it, and it
        # needs just a cent
        rival = _ladder_spec(_ladder_market("L-1", "KXL-1", "Will it hail by March 1, 2026?"),
                             _ladder_market("L-2", "KXL-2", "B"), ratio=0.05, cost=0.01)
        rival.pair.held = HeldPair(sides=(("L-1", "yes"), ("L-2", "no")), count=5.0,
                                   cost_dollars=3.0, value_dollars=2.9, fees_dollars=0.1)
        ladders = scanner.pair_ladder_keys(spec.pair)
        assert scanner.pair_ladder_keys(rival.pair) & ladders
        held_ladders = ladders | scanner.pair_ladder_keys(rival.pair)
        with caplog.at_level(logging.INFO):
            got = select_portfolio([rival, spec], 11_421, held_ladders=held_ladders,
                                   pair_choice=WIDEST)
        # 11,420 cents buys the add-on 128 pairs, as it does any spec on this book
        [shrunk] = got
        assert shrunk.x == 128 and shrunk.cash_need_cents == 11_420
        assert pair_held(shrunk.pair) is held
        assert shrunk.kelly_fraction == spec.kelly_fraction
        assert "Shrunk 'booked pair' (A1 / B1) from 700 to 128 contract pairs" in caplog.text
        # The shrunk add-on claimed its ladder, so the second add-on waits behind it
        assert self._LADDER_LINE + "1" in caplog.text
        # Non-vacuous: alone, with the cent that was left, the second add-on is taken
        assert select_portfolio([rival], 1, held_ladders=held_ladders,
                                pair_choice=WIDEST) == [rival]
        # The trader's check before the NO leg passes on the held pair's own
        # positions (-30 NO on B1, +30 YES on A1), and each leg buys the 128
        no_leg, yes_leg = trader._ordered_legs(shrunk)
        assert (no_leg.market.ticker, yes_leg.market.ticker) == ("B1", "A1")
        assert no_leg.count == yes_leg.count == 128
        assert trader._add_on_mismatch(shrunk, no_leg, yes_leg, -30.0, 30.0) is None
        # ... and refuses it once a position has moved
        assert trader._add_on_mismatch(shrunk, no_leg, yes_leg, -20.0, 30.0) is not None


def _held_spec(pair, x: int, *, ratio: float = 0.10, k: float | None = 0.40) -> TradeSpec:
    """A spec of x contract pairs on `pair` whose cash need no cash left can
    meet, so select_portfolio must shrink it. The ranking figures are
    arbitrary but distinct, so a test can check they are kept. k is the
    interval discount a shrink prices a time-series pair's p at: 0.40 keeps
    every count these tests expect positive in expected value at the exact
    fees (on _HOLE_LADDER at pB 0.62 the mid spread is 0.265, the YES-ask gap
    0.33 less half the later book's 0.13 width, so p = 1 - 0.40 x 0.265 =
    0.894)."""
    return TradeSpec(pair=pair, x=x, y=x, total_cost=10_000.0, total_cost_with_fees=10_000.0,
                     min_payoff=1.0, profit_ratio=0.07, days_to_close=12,
                     monthly_profit_ratio=ratio, kelly_p=0.83, kelly_fraction=0.11,
                     interval_discount=k)


# One NO ladder behind a flat YES level, in market order (time-series: YES on
# market_a, NO on market_b). A count over 50 averages into the 0.56 level, and
# its NO limit reaches that level only once the average passes 0.54 (the limit
# is the average rounded up to the cent plus one cent), at 126 pairs: counts
# 51-125 cannot be filled by their own orders.
_HOLE_LADDER = [(0.29, 0.51, 50), (0.29, 0.56, 600), (0.29, 0.57, 50), (0.29, 0.58, 2)]


class TestSelectPortfolioShrinksToCash:
    """select_portfolio spends the cash in whole cents at what each spec's
    orders can draw at their limit prices, shrinks a spec that no longer fits
    to the largest size that does, and skips it only when not one contract
    pair fits."""

    def test_a_booked_spec_comes_back_at_the_largest_count_that_fits(self):
        spec = _held_spec(make_booked_pair(_HOLE_LADDER), 700)
        # At 128 pairs: YES 128 x $0.30 (0.29 + a cent) = $38.40 + the fee at
        # 0.30 (0.07 x 128 x 0.21 = $1.8816, up to $1.89) = 4,029 cents; NO
        # averages (50 x 0.51 + 78 x 0.56) / 128 = 0.5405, limit 0.56: $71.68 +
        # the fee at 0.5405 (0.07 x 128 x 0.5405 x 0.4595 = $2.2253, up to $2.23)
        # = 7,391 cents. 11,420 cents in all.
        [got] = select_portfolio([spec], 11_420, pair_choice=WIDEST)
        assert got.x == got.y == 128
        assert got.cash_need_cents == 11_420
        # A cent less and 127 is the largest that fits
        [got] = select_portfolio([spec], 11_419, pair_choice=WIDEST)
        assert got.x == 127
        # Below 126's 11,242 cents only the counts under the hole fit, and the
        # largest of them is taken
        [got] = select_portfolio([spec], 11_241, pair_choice=WIDEST)
        assert got.x == 50

    def test_the_shrunk_spec_is_the_same_trade_at_its_own_fill(self):
        spec = _held_spec(make_booked_pair(_HOLE_LADDER), 700)
        [got] = select_portfolio([spec], 11_420, pair_choice=WIDEST)
        n = got.x
        # Priced over exactly its own 128 contracts
        assert got.pair.pA == pytest.approx(0.29)
        assert got.pair.nB == pytest.approx((50 * 0.51 + 78 * 0.56) / 128)
        assert got.pair.max_contracts == n
        # Every n-dependent figure recomputed at that price
        fee_a, fee_b = fee_leg_exact(n, got.pair.pA), fee_leg_exact(n, got.pair.nB)
        assert got.total_cost == pytest.approx(n * (got.pair.pA + got.pair.nB))
        assert got.total_cost_with_fees == pytest.approx(got.total_cost + fee_a + fee_b)
        assert got.cost_with_fees_a == pytest.approx(n * got.pair.pA + fee_a)
        assert got.cost_with_fees_b == pytest.approx(n * got.pair.nB + fee_b)
        assert got.min_payoff == pytest.approx(n * (1 - got.pair.pA - got.pair.nB)
                                               - fee_a - fee_b)
        assert got.min_payoff > 0
        # Reachable at its own fill-or-kill limits
        assert strategy._reachable_contracts(got.pair, got.pair.depth_levels, got.pair.pA,
                                             got.pair.nB) >= n
        # The ranking and reporting figures are the spec's own
        for name in ("kelly_p", "kelly_fraction", "profit_ratio", "monthly_profit_ratio",
                     "days_to_close"):
            assert getattr(got, name) == getattr(spec, name), name
        # The input spec is untouched
        assert spec.x == 700 and spec.pair.max_contracts == 702

    def test_a_count_below_a_hole_is_found(self):
        # YES rungs 0.30 x 10, 0.31 x 10, 0.40 x 1000 against a flat NO 0.20.
        # Past 20 pairs a count reaches the 0.40 rung, and its YES limit (the
        # average rounded up to the cent, plus one cent) stays under 0.40 until
        # the average passes 0.38 at 96 pairs: counts 21-95 cannot be filled.
        levels = [(0.30, 0.20, 10), (0.31, 0.20, 10), (0.40, 0.20, 1_000)]
        spec = _held_spec(make_booked_pair(levels, pB=0.85), 1_020)
        # 96 pairs: YES avg 36.5 / 96, limit 0.40: $38.40 + $1.62 of fee =
        # 4,002 cents; NO limit 0.21: $20.16 + $1.12 = 2,128 cents; 6,130 in all
        assert select_portfolio([spec], 6_130, pair_choice=WIDEST)[0].x == 96
        # A cent short of that, nothing between 21 and 95 can stand in: 20
        # pairs (YES avg 0.305, limit 0.32: $6.40 + $0.31; NO $4.20 + $0.24)
        # need 1,115 cents
        [got] = select_portfolio([spec], 6_129, pair_choice=WIDEST)
        assert got.x == 20 and got.cash_need_cents == 1_115
        # 100 pairs need 4,168 + 2,217 = 6,385 cents, 101 need 6,449
        assert select_portfolio([spec], 6_448, pair_choice=WIDEST)[0].x == 100

    def test_the_orders_limits_must_fit_not_just_the_fill(self):
        # A deci-cent book: YES 0.301 and NO 0.451, 100 each, limits one tick
        # (0.001) higher. At the fills 100 pairs cost $75.20 + $1.48 + $1.74 =
        # $78.42, but the orders can draw 3,168 + 4,694 = 7,862 cents
        grid = [PriceRange(start=0.0, end=1.0, step=0.001)]
        pair = make_booked_pair([(0.301, 0.451, 100)], pB=0.55)
        for market in (pair.market_a, pair.market_b):
            market.price_level_structure, market.price_ranges = "deci_cent", grid
        spec = compute_trade(pair, 1_000_000, settings=_live())
        assert spec.x == 100
        assert spec.total_cost_with_fees == pytest.approx(78.42)
        assert spec.cash_need_cents == 7_862
        # $78.42 of cash covers the fills but not the limits: 99 pairs need
        # (99 x 0.302 + $1.47 = $31.368 -> 3,137) + (99 x 0.452 + $1.72 =
        # $46.468 -> 4,647) = 7,784 cents
        [got] = select_portfolio([spec], 7_842, pair_choice=WIDEST)
        assert got.x == 99 and got.cash_need_cents == 7_784
        assert sum(trader._required_cents_by_shard([got]).values()) <= 7_842

    def test_a_hand_built_spec_is_rounded_up_leg_by_leg(self):
        # $9.999 fits $10.00 as a float, but each leg rounds up on its own
        # shard: 501 + 500 = 1,001 cents
        spec = make_spec(total_cost=9.0, total_cost_with_fees=9.999)
        spec.cost_with_fees_a, spec.cost_with_fees_b = 5.0005, 4.9985
        assert select_portfolio([spec], 1_000, pair_choice=WIDEST) == []
        assert select_portfolio([spec], 1_001, pair_choice=WIDEST) == [spec]

    def test_a_bookless_spec_shrinks_at_its_stored_prices(self):
        # At k 0.5 the pair's f* (about 0.46) is over the 20% cap, so the
        # budget is $1,000 x 20% = $200, which buys 317 pairs at 0.30 + 0.30
        pair = _bookless_pair()
        spec = compute_trade(pair, 100_000, settings=_live(k=0.5, cap=0.20))
        assert spec.x == 317
        # Each leg: n x 0.31 plus the fee at 0.31. 77 pairs need 2 x 2,503 =
        # 5,006 cents; 76 need 2 x 2,470 = 4,940
        [got] = select_portfolio([spec], 5_000, pair_choice=WIDEST)
        assert got.x == 76 and got.cash_need_cents == 4_940
        # No book: the pair itself, at its stored prices
        assert got.pair is spec.pair
        assert got.total_cost == pytest.approx(76 * 0.60)

    def test_a_one_contract_spec_is_skipped_and_no_price_is_read(self):
        # A pair that raises on any price read: a spec of one contract pair has
        # nothing smaller to try
        pair = SimpleNamespace(pair_type="time_series", canonical_title="bare",
                               market_a=SimpleNamespace(ticker="X1", event_ticker="KXX-1",
                                                        title="X", subtitle=""),
                               market_b=SimpleNamespace(ticker="X2", event_ticker="KXX-2",
                                                        title="Y", subtitle=""))
        spec = TradeSpec(pair=pair, x=1, y=1, total_cost=6.0, total_cost_with_fees=6.0,
                         min_payoff=0.1, profit_ratio=0.1, days_to_close=30,
                         monthly_profit_ratio=0.1, kelly_p=0.9, kelly_fraction=0.1)
        assert select_portfolio([spec], 500, pair_choice=WIDEST) == []

    def test_the_shrink_is_logged_and_counted(self, caplog):
        spec = _held_spec(make_booked_pair(_HOLE_LADDER), 700)
        with caplog.at_level(logging.INFO):
            select_portfolio([spec], 11_420, pair_choice=WIDEST)
        assert ("Shrunk 'booked pair' (A1 / B1) from 700 to 128 contract pairs to fit the "
                "$114.20 of cash left") in caplog.text
        assert "Trades shrunk to fit the cash left: 1" in caplog.text
        # The summary names the cash the walk set aside
        assert "(up to $114.20 of cash at the orders' limit prices)" in caplog.text
        # Silent at zero
        caplog.clear()
        with caplog.at_level(logging.INFO):
            select_portfolio([spec], 1_000_000, pair_choice=WIDEST)
        assert "shrunk" not in caplog.text.lower()

    def test_a_shrunk_spec_claims_its_tickers_and_ladders(self, caplog):
        # Every later spec needs a cent and the shrink leaves three, so only
        # the ticker and ladder rules can refuse the first two
        shrinks = _held_spec(make_booked_pair(_HOLE_LADDER), 700, ratio=0.30)
        # A time-series spec on the shrunk spec's market_a ticker, sharing no
        # ladder with it, so only the ticker rule can refuse it
        same_ticker = _ladder_spec(
            SimpleNamespace(ticker="A1", event_ticker="KXZ-1", title="Z", subtitle=""),
            _ladder_market("Z-2", "KXZ-2", "Z"), ratio=0.25, cost=0.01)
        assert not scanner.pair_ladder_keys(same_ticker.pair) & scanner.pair_ladder_keys(
            shrinks.pair)
        # A time-series spec whose later market asks the shrunk spec's later
        # market's question ("B")
        on_its_ladder = _ladder_spec(
            _ladder_market("L-1", "KXL-1", "Will it hail by March 1, 2026?"),
            _ladder_market("L-2", "KXL-2", "B"),
            ratio=0.20, cost=0.01)
        # A time-series spec on another ladder, which is taken
        other = _ladder_spec(_OTHER_A, _OTHER_B, ratio=0.10, cost=0.01)
        assert scanner.pair_ladder_keys(on_its_ladder.pair) & scanner.pair_ladder_keys(
            shrinks.pair)
        # 11,420 cents buys the shrunk spec 128 pairs; three are left
        with caplog.at_level(logging.INFO):
            got = select_portfolio([other, on_its_ladder, same_ticker, shrinks], 11_423,
                                   pair_choice=WIDEST)
        assert [s.x for s in got] == [128, 1]
        assert got[1] is other
        # The ladder rule, not the cash, refused the time-series spec
        assert ("Time-series trades skipped because the account already holds, or this "
                "run already picked, a trade on the same ladder: 1") in caplog.text

    def test_the_largest_fit_is_found_above_the_spec_s_own_price(self):
        # The scan starts from what the cash buys at the book's CHEAPEST level:
        # a spec priced above its book (its stored legs 0.40 + 0.40, the book
        # 0.10 + 0.10) still shrinks to the most the book's own price allows,
        # not to the $30 / $0.80 = 37 pairs its stored price suggests
        pair = make_booked_pair([(0.10, 0.10, 1_000)], pA=0.40, nB=0.40, pB=0.95)
        spec = _held_spec(pair, 1_000)
        # 128 pairs: each leg 128 x its 0.11 limit + the fee at 0.11 (0.07 x
        # 128 x 0.11 x 0.89 = $0.8772, up to $0.88) = 1,496 cents, 2,992 in
        # all; 129 pairs need 3,016
        [got] = select_portfolio([spec], 3_000, pair_choice=WIDEST)
        assert got.x == 128 and got.cash_need_cents == 2_992
        assert select_portfolio([spec], 2_991, pair_choice=WIDEST)[0].x == 127

    def test_a_shrink_keeps_a_positive_expected_value_at_the_exact_fees(self):
        # pA 0.01 / nB 0.97 / pB 0.03 at k 0.80: p = 1 - 0.80 x 0.02 = 0.984.
        # One pair costs $0.98 and each leg's fee rounds up to a cent, so a
        # win pays exactly nothing — which float evaluates a hair above zero
        pair = make_booked_pair([(0.01, 0.97, 5_000)], pB=0.03)
        spec = compute_trade(pair, 1_000_000, settings=_live(k=0.80, cap=0.10))
        assert spec.x == 748 and spec.interval_discount == 0.80
        assert 1 * (1.0 - 0.01 - 0.97) - 0.01 - 0.01 > 0
        assert strategy._spec_at_count(spec, 1) is None
        # Up to 7 pairs the rounded-up fees leave the expected value at or
        # below zero (7 pairs: a win pays $0.11 and $6.89 is at risk,
        # 0.984 x 0.11 - 0.016 x 6.89 = -$0.002), so no cash under the
        # 804 cents 8 pairs need buys a trade at all
        for cash in range(0, 804):
            assert select_portfolio([spec], cash, pair_choice=WIDEST) == [], cash
        # 8 pairs: a win pays $0.13 and $7.87 is at risk: +$0.002
        [got] = select_portfolio([spec], 804, pair_choice=WIDEST)
        assert got.x == 8
        p = 1 - 0.80 * (0.03 - got.pair.pA)
        assert p * got.min_payoff > (1 - p) * got.total_cost_with_fees

    def test_a_shrink_to_one_pair_that_loses_in_expectation_is_skipped(self):
        # pA 0.21 / nB 0.45 / pB 0.63 at k 0.80: the mid spread is 0.38 (the
        # YES-ask gap 0.42 less half the later book's 0.08 width), p = 0.696.
        # One pair pays $0.30 and risks $0.70 (0.696 x 0.30 - 0.304 x 0.70 =
        # -$0.004) and needs 72 cents; two pairs pay $0.61 and risk $1.39
        # (+$0.002) and need 143
        pair = make_booked_pair([(0.21, 0.45, 5_000)], pB=0.63)
        assert pair.mid_spread == pytest.approx(0.38)
        spec = compute_trade(pair, 1_000_000, settings=_live(k=0.80, cap=0.10))
        assert spec.kelly_p == pytest.approx(0.696)
        assert select_portfolio([spec], 72, pair_choice=WIDEST) == []
        assert select_portfolio([spec], 142, pair_choice=WIDEST) == []
        assert select_portfolio([spec], 143, pair_choice=WIDEST)[0].x == 2

    def test_a_hand_built_time_series_spec_without_its_k_is_not_shrunk(self):
        # Its p at a smaller size cannot be priced, so it is skipped rather
        # than taken at a size the model never judged
        spec = _held_spec(make_booked_pair(_HOLE_LADDER), 700, k=None)
        assert select_portfolio([spec], 11_420, pair_choice=WIDEST) == []
        # Control: with its k the same spec is shrunk to 128 pairs
        assert select_portfolio([dataclasses.replace(spec, interval_discount=0.40)],
                                11_420, pair_choice=WIDEST)[0].x == 128

    def test_the_shard_funder_never_finds_the_portfolio_short(self):
        # Over random portfolios on random books, grids and shards: what the
        # walk spent covers what trader asks each shard to hold
        rng = random.Random(20260929)
        now = datetime.now(UTC)
        grids = {"cent": ("", None, 0.01),
                 "deci": ("deci_cent", [PriceRange(0.0, 1.0, 0.001)], 0.001)}
        shrunk = checked = 0
        for trial in range(150):
            specs = []
            for i in range(rng.randrange(1, 7)):
                structure, ranges, tick = grids[rng.choice(list(grids))]
                markets = []
                for leg in "AB":
                    markets.append(SimpleNamespace(
                        ticker=f"{leg}{trial}-{i}", title=f"Q{trial}-{i}{leg}", subtitle="",
                        event_ticker=f"KX{leg}{trial}-{i}", exchange_index=rng.randrange(4),
                        close_time=now + timedelta(days=rng.randrange(3, 40)),
                        price_level_structure=structure, price_ranges=ranges))
                a = round(rng.uniform(0.03, 0.45) / tick) * tick
                b = round(rng.uniform(0.03, 0.45) / tick) * tick
                levels = []
                for _ in range(rng.randrange(1, 4)):
                    levels.append((round(a, 4), round(b, 4),
                                   float(rng.choice([2, 7, 40, 150, 900]))))
                    a += rng.randrange(0, 3) * tick
                    b += rng.randrange(0, 3) * tick
                best_a, best_b, _ = levels[0]
                prices = {"pA": best_a, "nB": best_b, "nA": round(1 - best_a, 4),
                          "pB": round(min(0.99, 1 - best_b + rng.randrange(0, 20) * tick), 4)}
                # The forecast's input, at the tops of the books, as
                # enrichment writes it: without it the sizer refuses the pair
                prices["mid_spread"] = config.time_series_mid_spread(
                    prices["pA"], prices["nA"], prices["pB"], prices["nB"])
                pair = CandidatePair(
                    market_a=markets[0], market_b=markets[1], tradeable=True,
                    canonical_title=f"pair {trial}-{i}", pair_type="time_series",
                    max_contracts=int(sum(q for *_, q in levels)), depth_levels=tuple(levels),
                    **prices)
                spec = compute_trade(pair, rng.choice([20_000, 200_000, 5_000_000]),
                                     settings=_live(k=0.6, cap=rng.choice([0.2, 1.0])))
                if spec is not None:
                    specs.append(spec)
            cash = rng.choice([300, 2_000, 10_000, 60_000, 1_000_000])
            selected = select_portfolio(specs, cash, pair_choice=WIDEST)
            shrunk += sum(s not in specs for s in selected)
            checked += len(selected)
            assert sum(s.cash_need_cents for s in selected) <= cash
            assert sum(trader._required_cents_by_shard(selected).values()) <= cash
            for s in selected:
                # Per spec too, whichever shards its legs sit on
                assert s.cash_need_cents >= sum(trader._required_cents_by_shard([s]).values())
        # Non-vacuous: portfolios were selected (a time-series pair's NO leg
        # sits on market B) and some specs were shrunk
        assert checked > 50 and shrunk > 5, (checked, shrunk)


class TestKellyOperandsShareOneSnapshot:
    """_kelly_p's time-series input (pair.mid_spread) must come from the
    enrichment snapshot: the tops of both books enrichment just fetched.

    config.time_series_profit_prob clamps the spread at zero, so a spread that
    is not above zero would return p = 1.0 — a riskless model on what is a
    directional bet, which Kelly then sizes at the cap. Enrichment writes the
    mid spread from the same books it prices the legs on, and drops any pair
    whose later book has no YES ask or either book is crossed, so no pair it
    marks tradeable can reach the clamp (TS-34, DR-78)."""

    @staticmethod
    def _books(*, pA_fill: float, nB_fill: float, pB_ref: float, qty: int = 100):
        """Mock KalshiClient serving EARLY/LATE time-series books, one level each.

        EARLY rests a NO bid of (1 - pA_fill) so its YES ask — the YES leg's
        fill — is pA_fill, and a YES bid at pA_fill, so its book has no width.
        LATE rests a YES bid of (1 - nB_fill) so its NO ask — the NO leg's
        fill — is nB_fill, and a NO bid of (1 - pB_ref) so its YES ask (the
        reference quote) is pB_ref. Books arrive in the raw orderbook_fp wire
        format, which is what _fetch_orderbook parses.
        """
        def fake_orderbook(ticker):
            if ticker == "EARLY":
                ob = {"yes_dollars": [[str(round(pA_fill, 4)), str(qty)]],
                      "no_dollars": [[str(round(1.0 - pA_fill, 4)), str(qty)]]}
            else:
                ob = {"yes_dollars": [[str(round(1.0 - nB_fill, 4)), str(qty)]],
                      "no_dollars": [[str(round(1.0 - pB_ref, 4)), str(qty)]]}
            payload = json.dumps({"orderbook_fp": ob}).encode("utf-8")
            return SimpleNamespace(status=200, data=payload)

        client = MagicMock()
        client.get_market_orderbook_without_preload_content = MagicMock(
            side_effect=fake_orderbook
        )
        return client

    @staticmethod
    def _pair(*, pA: float, pB: float, nB: float, gap_days: int = 10):
        """A real CandidatePair (a dataclass, as dc_replace in enrichment needs)."""
        early_close = datetime(2026, 3, 1, tzinfo=UTC)
        mA = SimpleNamespace(ticker="EARLY", close_time=early_close)
        mB = SimpleNamespace(
            ticker="LATE", close_time=early_close + timedelta(days=gap_days),
        )
        return CandidatePair(
            market_a=mA, market_b=mB,
            pA=pA, pB=pB, nA=round(1.0 - pA, 4),
            tradeable=True,
            canonical_title="will btc exceed $80k",
            pair_type="time_series",
            nB=nB,
        )

    def test_kelly_p_operands_come_from_one_snapshot(self):
        # LATE's book is CROSSED (YES bid 0.70 against a NO bid of 0.55), the
        # only shape that can invert a pair once the reference is refreshed:
        # the fills are pA 0.54 + nB 0.30 = 0.84, inside the 10-day ceiling of
        # 0.85 and profitable after fees, while LATE's fresh YES ask is 0.45.
        pair = self._pair(pA=0.30, pB=0.50, nB=0.30)
        client = self._books(pA_fill=0.54, nB_fill=0.30, pB_ref=0.45)

        # Enrichment is the producer of every pair _kelly_p ever prices
        [enriched] = enrich_with_orderbook_prices(client, [pair], _AMPLE_BALANCE_CENTS)

        # The invariant: a tradeable time-series pair still runs in the
        # direction it qualified in, with a mid spread above zero, so the
        # max(0, spread) clamp is unreachable; an inverted one is dropped
        # before compute_trade sizes it
        if enriched.tradeable:
            assert enriched.pB > enriched.pA
            assert enriched.mid_spread > 0
            assert _kelly_p(enriched, live_settings()) < 1.0
        else:
            assert compute_trade(enriched, 100_000) is None

        # This fixture is the inverted one, so it must take the dropped branch
        assert enriched.tradeable is False

    def test_uninverted_pair_keeps_a_real_loss_probability(self):
        # The control: an UNCROSSED LATE book (YES bid 0.50, NO bid 0.35)
        # leaves the refreshed reference 0.65 above the 0.30 fill, so the pair
        # survives and is priced on a genuine, non-clamped mid spread: the
        # midpoints 0.575 and 0.30, read off this one snapshot
        pair = self._pair(pA=0.30, pB=0.60, nB=0.50)
        client = self._books(pA_fill=0.30, nB_fill=0.50, pB_ref=0.65)
        [enriched] = enrich_with_orderbook_prices(client, [pair], _AMPLE_BALANCE_CENTS)
        assert enriched.tradeable is True
        assert enriched.pB > enriched.pA
        assert enriched.mid_spread == pytest.approx(0.275)
        assert enriched.mid_spread == config.time_series_mid_spread(
            1.0 - 0.70, 1.0 - 0.30, 1.0 - 0.35, 1.0 - 0.50)
        assert _kelly_p(enriched, live_settings()) == pytest.approx(
            time_series_profit_prob(enriched.mid_spread)
        )
        assert _kelly_p(enriched, live_settings()) < 1.0


# ---------------------------------------------------------------------------
# TS-08: the sized count must be depth the V2 FoK limit can actually reach.
# ---------------------------------------------------------------------------
@pytest.mark.usefixtures("pre_toggle_defaults")
class TestReachableDepthSizing:
    """
    A V2 taker order is ONE fill-or-kill limit per leg, so it buys only the
    depth resting at or below that limit — and the limit is a PER-CONTRACT cap
    derived from the leg price, which is the average of a MULTI-LEVEL prefix.
    An average over a ladder sits below the ladder's top level, so the top of
    the very prefix being priced could rest above its own cap and the order was
    killed, reported as "NO leg FoK not filled" and indistinguishable from a
    genuine price move (TS-08).

    Fixtures are time-series pairs, so market_a (the earlier deadline) buys
    YES and market_b (the later) buys NO, and depth_levels are
    (market_a YES price, market_b NO price, qty) in MARKET order. The NO leg
    on market_b is sent first, so a kill there leaves nothing to unwind; the
    YES leg on market_a goes second, and a kill there rolls the NO leg back.
    The later market's YES ask is set to its YES bid (1 - the best NO price),
    so no book is crossed, and k is 0.75 with a 20% cap (pre_toggle_defaults).
    """

    @staticmethod
    def _book(levels, **kwargs) -> CandidatePair:
        """A time-series pair on these levels whose later book has no width."""
        return make_booked_pair(levels, pB=1.0 - levels[0][1], **kwargs)

    @staticmethod
    def _reach(spec, levels):
        """
        Contracts the spec's own submitted order actually reaches.

        Derived from trader._v2_limit_price — the function that builds the real
        order body — NOT from strategy's own helper. The whole finding is that
        the sizer and the order disagreed, so the oracle here has to be the
        order side, independently of whatever the sizer believes.
        """
        from kalshi_betting import trader
        side_a, side_b = leg_sides(spec.pair.pair_type)
        price_a, price_b = leg_prices(spec.pair)

        def cap(kind, price, market):
            wire = trader._v2_limit_price(f"buy_{kind}", price, market)
            return float(1 - wire) if kind == "no" else float(wire)

        cap_a = cap(side_a, price_a, spec.pair.market_a)
        cap_b = cap(side_b, price_b, spec.pair.market_b)
        return sum(q for pa, pb, q in levels if pa <= cap_a + 1e-9 and pb <= cap_b + 1e-9)

    def test_no_leg_ladder_is_sized_to_reachable_depth(self):
        # Priced over all 600 the NO leg on market_b averages (0.32 + 0.37) / 2
        # = 0.345, whose cap is 0.36 (0.345 rounded up to 0.35, plus one tick)
        # — which cannot reach the 0.37 level. Sized at 600, the fill-or-kill
        # would die with nothing to unwind (the NO leg goes first).
        levels = [(0.30, 0.32, 300.0), (0.30, 0.37, 300.0)]
        pair = self._book(levels)
        assert strategy._reachable_contracts(pair, tuple(levels), 0.30, 0.345) == 300
        spec = compute_trade(pair, _AMPLE_BALANCE_CENTS)
        assert spec.x == 300
        assert leg_prices(spec.pair)[1] == pytest.approx(0.32)
        assert self._reach(spec, levels) >= spec.x

    def test_yes_leg_ladder_is_sized_to_reachable_depth(self):
        # The SAME defect with the ladder on the YES leg (market_a): the NO leg
        # is submitted first and FILLS, then the YES leg is killed, so the pair
        # unwinds. A rollback, not a skipped trade. Over all 600 the YES leg
        # averages (0.30 + 0.35) / 2 = 0.325, rounded up to 0.33 and capped at
        # 0.34, which cannot reach the 0.35 level.
        levels = [(0.30, 0.32, 300.0), (0.35, 0.32, 300.0)]
        pair = self._book(levels)
        assert strategy._reachable_contracts(pair, tuple(levels), 0.325, 0.32) == 300
        spec = compute_trade(pair, _AMPLE_BALANCE_CENTS)
        assert spec.x == 300
        assert leg_prices(spec.pair)[0] == pytest.approx(0.30)
        assert self._reach(spec, levels) >= spec.x

    def test_flat_book_is_unchanged(self):
        # GUARD: one level means the prefix average IS that level's price, so
        # the cap always covers it. The gate must be a no-op here.
        levels = [(0.30, 0.32, 600.0)]
        pair = self._book(levels)
        spec = compute_trade(pair, _AMPLE_BALANCE_CENTS)
        assert spec.x == 600

    def test_small_balance_path_is_unchanged(self):
        # GUARD: when the budget cannot size past the cheapest level the
        # prefix price and the cap already agree, so #51's affordability bound
        # masks TS-08 entirely. That is why a thin-balance dry run shows no
        # delta — the fix must not move this case either.
        # Working, for a $500 balance on the first rung (YES 0.30, NO 0.32, so
        # 0.62 a pair): the mid spread is 0.68 - 0.30 = 0.38 and
        # p = 1 - 0.75 * 0.38 = 0.715; the fee approximation is
        # 0.07 * (0.30 * 0.70 + 0.32 * 0.68) = 0.02993, b = (0.38 - 0.02993) /
        # (0.62 + 0.02993) = 0.5386 and f* = 0.715 - 0.285 / 0.5386 = 0.1859,
        # under the 20% cap. Budget $500 * 0.1859 = $92.94 buys
        # floor(92.94 / 0.62) = 149 pairs, but 149 cost $92.38 + $2.20 + $2.27
        # of exact fees = $96.85; 143 cost $88.66 + $2.11 + $2.18 = $92.95,
        # still over; 142 cost $88.04 + $2.09 + $2.17 = $92.30, which fits.
        # max_contracts 161 is the depth cap enrichment writes at this
        # balance: $500 * min(0.20 cap, 1 - 0.75) / $0.62 = 161.3, rounded
        # down. Kelly's own budget, 149 pairs, is lower, so it binds first.
        levels = [(0.30, 0.32, 300.0), (0.30, 0.37, 300.0)]
        pair = self._book(levels, max_contracts=161)
        spec = compute_trade(pair, 500_00)
        assert spec.x == 142
        assert spec.total_cost_with_fees == pytest.approx(92.30)
        assert leg_prices(spec.pair) == pytest.approx((0.30, 0.32))
        assert self._reach(spec, levels) >= spec.x

    def test_the_supported_set_has_a_hole_and_the_search_lands_below_it(self):
        # Reachability is NOT downward-closed, which is why the post-shrink
        # backstop exists. On this book (the ladder on the NO leg, market_b)
        # n<=1000 is supported, 1001..1500 is not (the prefix average ceils to
        # 0.31, capping at 0.32, which cannot reach the 0.33 level), and
        # 1501..1600 is supported again (the average passes 0.31, capping at
        # 0.33). _solve_marginal_size bisects, so it converges to the top of
        # the LOWER island and never lands above the hole — which is precisely
        # why the backstop has never been observed to fire on a real book.
        levels = [(0.30, 0.30, 1000.0), (0.30, 0.33, 600.0)]
        pair = self._book(levels)
        supported = {
            n: strategy._reachable_contracts(
                pair, tuple(levels), *prefix_fill_prices(tuple(levels), n)
            ) >= n
            for n in (1000, 1001, 1500, 1501, 1600)
        }
        assert supported == {1000: True, 1001: False, 1500: False,
                             1501: True, 1600: True}
        spec = compute_trade(pair, 5_000_000)
        assert spec.x == 1000
        assert self._reach(spec, levels) >= spec.x

    def test_post_shrink_backstop_pulls_a_stranded_count_back(self, monkeypatch):
        # Drive the backstop directly. No real book reaches it (see the test
        # above), so the only honest way to exercise it is to hand compute_trade
        # a solved size inside the hole's upper island together with a budget
        # the fees overrun — exactly the shape the shrink loop would produce if
        # the search ever landed there.
        levels = [(0.30, 0.30, 1000.0), (0.30, 0.33, 600.0)]
        pair = self._book(levels)
        price_a, price_b = prefix_fill_prices(tuple(levels), 1600)
        forced = strategy._Sizing(
            n=1600, target=1600, price_a=price_a, price_b=price_b,
            p=strategy._kelly_p_at(pair, live_settings().interval_discount),
            profit_ratio=0.05, kelly_fraction=0.20, budget_dollars=940.0,
        )
        monkeypatch.setattr(strategy, "_solve_marginal_size",
                            lambda *a, **k: forced)
        spec = compute_trade(pair, _AMPLE_BALANCE_CENTS)
        # The fee shrink alone would land in [1001, 1500] — unreachable: 1500
        # pairs at 0.30 + 0.31125 cost $916.88 + fees $22.05 + $22.51 =
        # $961.44, over the $940 budget; 1450 cost $886.31 + $21.32 + $21.76 =
        # $929.39, which fits. The backstop snaps to the reachable prefix instead.
        assert spec.x == 1000
        assert self._reach(spec, levels) >= spec.x

    def test_the_budget_is_checked_again_after_the_backstop_snaps(self, monkeypatch):
        # The snapped count's own cost must fit the budget too. On a real book
        # a snap drops n by at least one contract pair, which outweighs the
        # cent a fee can round up, so this hands the solver's result prices
        # CHEAPER than the book's at 1600 — the one way to make the snapped
        # count overrun. Shrinking at 0.25 / 0.25 lands on 1140, in the hole;
        # re-priced there it is unreachable, the backstop snaps to 1000, and
        # 1000 at 0.30 / 0.30 costs $629.40 against a $600 budget.
        levels = [(0.30, 0.30, 1000.0), (0.30, 0.33, 600.0)]
        pair = self._book(levels)
        forced = strategy._Sizing(
            n=1600, target=1600, price_a=0.25, price_b=0.25,
            p=strategy._kelly_p_at(pair, live_settings().interval_discount),
            profit_ratio=0.05, kelly_fraction=0.20, budget_dollars=600.0,
        )
        monkeypatch.setattr(strategy, "_solve_marginal_size",
                            lambda *a, **k: forced)
        spec = compute_trade(pair, _AMPLE_BALANCE_CENTS)
        # A second shrink at the snapped prices: 953 costs $599.82, 954 $600.46
        assert spec.x == 953
        assert spec.total_cost_with_fees <= 600.0
        assert leg_prices(spec.pair) == pytest.approx((0.30, 0.30))
        assert self._reach(spec, levels) >= spec.x

    def test_reachability_holds_for_every_ladder_and_balance(self):
        # The invariant, swept: whatever compute_trade returns on a booked
        # pair, the order it implies must be able to buy that many contracts.
        ladders = [
            [(0.30, 0.30, 100.0), (0.30, 0.33, 100.0)],
            [(0.30, 0.30, 1000.0), (0.30, 0.33, 600.0)],
            [(0.30, 0.32, 300.0), (0.30, 0.37, 300.0)],
            [(0.30, 0.30, 50.0), (0.30, 0.31, 50.0), (0.30, 0.36, 400.0)],
            [(0.30, 0.25, 10.0), (0.31, 0.26, 20.0), (0.34, 0.27, 40.0)],
            # The ladder on the YES leg too
            [(0.30, 0.30, 100.0), (0.33, 0.30, 100.0)],
            [(0.30, 0.32, 300.0), (0.35, 0.32, 300.0)],
        ]
        sized = 0
        for levels in ladders:
            for balance in (20_000, 500_00, 100_000_00, 1_000_000_000):
                pair = self._book(levels)
                spec = compute_trade(pair, balance)
                if spec is None:
                    continue
                sized += 1
                assert self._reach(spec, levels) >= spec.x, (levels, balance, spec.x)
        # Not empty: every one of the 28 cases sizes
        assert sized == 28, sized


# DR-80: the sized count must be what an unwind of the NO leg could buy back.
# ---------------------------------------------------------------------------
# The 2026-12-02 incident's books. Market A (the earlier contract) rests NO
# bids 0.82 x 139: YES asks of 0.18 for the YES leg. Market B (the later one)
# rests YES bids 0.77 x 139, NO asks of 0.23 for the NO leg, and NO bids
# 0.14 x 6 and 0.10 x 200: YES asks of 0.86 x 6 and 0.90 x 200, the sellers an
# unwind of the NO leg buys from. At a NO price of 0.23 the unwind may pay at
# most 1 - (23 - 12) cents = 0.89 for YES, so only 6 can be bought back.
_INCIDENT_LEVELS = [(0.18, 0.23, 139.0)]
_INCIDENT_B_NO_BIDS = [["0.14", "6"], ["0.10", "200"]]


def _incident_unwind_levels(no_bids=None) -> tuple:
    """Market B's YES asks, as enrichment reads them off its NO bids."""
    return tuple(scanner._bids_to_ask_levels(
        _INCIDENT_B_NO_BIDS if no_bids is None else no_bids))


@pytest.mark.usefixtures("pre_toggle_defaults")
class TestUnwindReachSizing:
    """
    If a pair's YES leg is not filled after its NO leg is, the bot unwinds
    (buys back) the NO leg with a YES bid at the top of the later market's
    grid. The sizer buys no more contract pairs than the later market's YES
    asks at or under the loss cap (ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT below
    the NO price rounded up to a whole cent) could absorb, at the NO price the
    trade pays at its own size (scanner.unwind_reach, DR-80). k is 0.75 with a 20% cap
    (pre_toggle_defaults).
    """

    def test_the_incident_books_size_to_what_the_unwind_could_close(self):
        # Without the unwind's sellers the book alone sizes 139 (the live
        # run bought 139 and closed 6); with them, 6
        free = make_booked_pair(_INCIDENT_LEVELS, pB=0.86)
        assert compute_trade(free, _AMPLE_BALANCE_CENTS).x == 139
        pair = make_booked_pair(_INCIDENT_LEVELS, pB=0.86,
                                unwind_levels=_incident_unwind_levels())
        spec = compute_trade(pair, _AMPLE_BALANCE_CENTS)
        assert spec.x == 6
        assert leg_prices(spec.pair) == pytest.approx((0.18, 0.23))
        # The levels travel on the spec's pair, so the trader's pair carries them
        assert spec.pair.unwind_levels == _incident_unwind_levels()

    def test_a_seller_exactly_on_the_cap_counts(self):
        # A NO bid of 0.11 is a YES ask of exactly 0.89, the cap at a 0.23 NO
        # price: its 50 count, so 56 can be bought back
        levels = _incident_unwind_levels([["0.14", "6"], ["0.11", "50"], ["0.10", "200"]])
        pair = make_booked_pair(_INCIDENT_LEVELS, pB=0.86, unwind_levels=levels)
        assert compute_trade(pair, _AMPLE_BALANCE_CENTS).x == 56

    def test_the_search_lands_on_the_largest_count_whose_own_cap_reaches(self):
        # The NO leg ladders 0.23 x 100 then 0.25 x 100. Up to 100 contracts its
        # average is exactly 23 cents (unwind cap 0.89); from 101 it is above
        # 23 cents, which the floor rounds up to 24 (cap 0.88). The sellers:
        # 120 at 0.88 and 30 at 0.89. So 100 is reachable (150 at or under
        # 0.89), and so is every count up to 120 (120 at or under 0.88), but
        # 121 is not, nor is anything larger: the sizer settles on 120
        levels = [(0.18, 0.23, 100.0), (0.18, 0.25, 100.0)]
        sellers = ((0.88, 120.0), (0.89, 30.0))
        pair = make_booked_pair(levels, pB=0.86, unwind_levels=sellers)
        averages = {n: prefix_fill_prices(tuple(levels), n)[1] for n in (100, 101, 120, 121)}
        assert averages[100] == pytest.approx(0.23) and averages[101] > 0.23
        assert scanner.rollback_floor_cents(averages[100]) == 23 - 12
        assert scanner.rollback_floor_cents(averages[101]) == 24 - 12
        assert scanner.unwind_reach(pair, sellers, 0.18, averages[100]) == 150
        assert scanner.unwind_reach(pair, sellers, 0.18, averages[101]) == 120
        assert scanner.unwind_reach(pair, sellers, 0.18, averages[120]) == 120
        assert scanner.unwind_reach(pair, sellers, 0.18, averages[121]) == 120
        assert compute_trade(pair, _AMPLE_BALANCE_CENTS).x == 120
        # Control: with no unwind check the book alone sizes all 200
        free = make_booked_pair(levels, pB=0.86)
        assert compute_trade(free, _AMPLE_BALANCE_CENTS).x == 200

    def test_a_no_leg_filled_across_two_cents_counts_no_seller_past_the_cap(self):
        # The NO leg fills 1 contract at 0.56, then 1 at 0.57: 2 contracts
        # average 0.565, which the floor rounds up to 57 cents, a cap of 0.55.
        # Buying the NO back from the 5 sellers at 0.56 would lose
        # 0.565 - 0.44 = 12.5 cents a contract, past the 12-cent cap, so at 2
        # contracts only the seller at 0.55 counts and 2 is refused. 1
        # contract pays 0.56, a cap of 0.56, and all 6 sellers count
        levels = [(0.18, 0.56, 1.0), (0.18, 0.57, 1.0)]
        sellers = ((0.55, 1.0), (0.56, 5.0))
        pair = make_booked_pair(levels, pB=0.46, unwind_levels=sellers)
        no_prices = {n: prefix_fill_prices(tuple(levels), n)[1] for n in (1, 2)}
        assert no_prices[2] == pytest.approx(0.565)
        assert scanner.unwind_reach(pair, sellers, 0.18, no_prices[2]) == 1
        assert scanner.unwind_reach(pair, sellers, 0.18, no_prices[1]) == 6
        assert compute_trade(pair, _AMPLE_BALANCE_CENTS).x == 1
        # Buying back from every seller counted at either count loses at most
        # 12 cents a contract
        for n, no_price in no_prices.items():
            cap = float(scanner.unwind_loss_cap_price(no_price, pair.market_b))
            counted = [ask for ask, _ in sellers if ask <= cap + config.PRICE_EPSILON]
            assert all(no_price - (1 - ask) <= 0.12 + 1e-9 for ask in counted), n
        # Control: with no unwind check the book alone sizes both
        free = make_booked_pair(levels, pB=0.46)
        assert compute_trade(free, _AMPLE_BALANCE_CENTS).x == 2

    @staticmethod
    def _valid_counts(pair) -> list:
        """Every count _evaluate_size passes and Kelly funds, found one by one."""
        settings = live_settings()
        return [n for n in range(1, pair.max_contracts + 1)
                if (s := strategy._evaluate_size(pair, pair.depth_levels, n,
                                                 _AMPLE_BALANCE_CENTS, settings,
                                                 k=settings.interval_discount)) is not None
                and s.target >= n]

    def test_a_fill_or_kill_gap_below_the_unwind_limit_does_not_trap_the_search(self):
        # The NO leg ladders 0.40 x 46 then 0.43 x 104. Past 46 contracts the
        # order's limit (its average NO price rounded up, plus slippage) stays
        # under 0.43 until 70, so 47-69 cannot fill (TS-08). The sellers (25 at
        # 0.60, 46 at 0.62, 2 at 0.65) let the unwind close 73 at most. Halving
        # 1-150 with only the unwind check refuses 75, then every count it
        # tries above 46 falls in 47-69, so it settles on 46. The search now
        # clamps to 73 first and prices it: it passes, so it is the answer
        levels = [(0.08, 0.40, 46.0), (0.08, 0.43, 104.0)]
        sellers = ((0.60, 25.0), (0.62, 46.0), (0.65, 2.0))
        pair = make_booked_pair(levels, pB=0.80, unwind_levels=sellers)
        valid = self._valid_counts(pair)
        assert valid == list(range(1, 47)) + list(range(70, 74))
        assert strategy._largest_unwind_closable(
            pair, pair.depth_levels, sellers, pair.max_contracts) == 73
        assert compute_trade(pair, _AMPLE_BALANCE_CENTS).x == 73 == max(valid)
        # Control: with no unwind check the whole book is reachable
        free = make_booked_pair(levels, pB=0.80)
        assert compute_trade(free, _AMPLE_BALANCE_CENTS).x == 150

    @staticmethod
    def _random_book(rng: random.Random) -> tuple:
        """A book whose leg prices never fall along its levels, and the later market's asks."""
        a, b = round(rng.uniform(0.03, 0.15), 2), round(rng.uniform(0.25, 0.45), 2)
        levels = []
        for _ in range(rng.randint(1, 4)):
            levels.append((a, b, float(rng.randint(5, 80))))
            a = round(a + 0.01 * rng.randint(0, 2) * (rng.random() < 0.5), 2)
            b = round(b + 0.01 * rng.randint(1, 4), 2)
        # The cheapest ask sits at or just under the unwind's cap at the top NO price
        ask = round(1 - levels[0][1] + 0.12 - 0.01 * rng.randint(0, 8), 2)
        sellers = []
        for _ in range(rng.randint(1, 4)):
            sellers.append((ask, float(rng.randint(3, 60))))
            ask = round(ask + 0.01 * rng.randint(1, 3), 2)
        return levels, tuple(sellers)

    def test_the_search_matches_brute_force_where_the_unwind_limit_binds(self):
        # Over seeded random books, against every count tried one by one: no
        # valid count exceeds the largest the unwind could close, the count
        # the sizer returns is one of the valid ones and never below what the
        # plain halving search over the whole range finds, and whenever that
        # largest count itself passes every check the sizer returns exactly
        # it, the best valid count. (Otherwise the fill-or-kill reach check
        # can still refuse a band of counts that halving lands under, as it
        # does with no unwind check.)
        settings = live_settings()
        binding = 0
        for seed in range(40):
            levels, sellers = self._random_book(random.Random(seed))
            pair = make_booked_pair(levels, pB=0.80, unwind_levels=sellers)
            valid = self._valid_counts(pair)
            clamp = strategy._largest_unwind_closable(
                pair, pair.depth_levels, sellers, pair.max_contracts)
            assert all(n <= clamp for n in valid), seed
            sized = strategy._solve_marginal_size(pair, pair.depth_levels,
                                                  _AMPLE_BALANCE_CENTS, settings,
                                                  k=settings.interval_discount)
            assert (sized is None) == (not valid), seed
            plain = strategy._halving_search(pair, pair.depth_levels, 1, pair.max_contracts,
                                             _AMPLE_BALANCE_CENTS, settings,
                                             k=settings.interval_discount)
            if sized is not None:
                assert sized.n in valid, seed
                assert plain is None or sized.n >= plain.n, seed
            if valid and max(valid) == clamp:
                binding += 1
                assert sized.n == clamp, seed
        # Not vacuous: the largest closable count is the best in most books
        assert binding >= 20, binding

    def test_no_sellers_means_no_trade(self):
        # () is a book read with no YES asks on the later market: nothing could
        # buy the NO leg back, so no size fits
        pair = make_booked_pair(_INCIDENT_LEVELS, pB=0.86, unwind_levels=())
        assert compute_trade(pair, _AMPLE_BALANCE_CENTS) is None

    def test_no_book_read_sizes_exactly_as_without_the_check(self, monkeypatch):
        # None (the default) is no book read: the check is skipped and never
        # even counted, so the spec is the one the sizer gave before the check
        # existed. validate_pair_price reads the book again before any order
        # and always checks
        def must_not_run(*_args):
            raise AssertionError("unwind_reach ran for a pair with no book read")

        monkeypatch.setattr(strategy, "unwind_reach", must_not_run)
        pair = make_booked_pair(_INCIDENT_LEVELS, pB=0.86)
        assert pair.unwind_levels is None
        spec = compute_trade(pair, _AMPLE_BALANCE_CENTS)
        assert spec.x == 139
        assert leg_prices(spec.pair) == pytest.approx((0.18, 0.23))
        # A MagicMock pair's auto-attribute reads as no book, never as sellers
        assert strategy._unwind_levels(MagicMock()) is None

    def test_enrichment_hands_the_sizer_the_later_markets_no_bids(self, monkeypatch):
        # End to end: enrichment reads market B's NO bids (never market A's,
        # whose YES asks would let all 139 through) and the sizer holds the
        # trade to 6
        close = datetime.now(UTC) + timedelta(days=15)
        mA = SimpleNamespace(ticker="A1", title="A", subtitle="", event_ticker="EV-A",
                             close_time=close, exchange_index=0,
                             price_level_structure="", price_ranges=None)
        mB = SimpleNamespace(ticker="B1", title="B", subtitle="", event_ticker="EV-B",
                             close_time=close + timedelta(days=22), exchange_index=0,
                             price_level_structure="", price_ranges=None)
        pair = CandidatePair(market_a=mA, market_b=mB, pA=0.18, pB=0.86, nA=0.82,
                             nB=0.23, tradeable=True, canonical_title="incident pair",
                             pair_type="time_series")
        books = {"A1": {"yes": [], "no": [["0.82", "139"]]},
                 "B1": {"yes": [["0.77", "139"]], "no": _INCIDENT_B_NO_BIDS}}
        monkeypatch.setattr(scanner, "_fetch_orderbook", lambda client, ticker: books[ticker])
        settings = dataclasses.replace(live_settings(), tier_floors=False,
                                       spread_band=(0.0, 1.0))
        [priced] = enrich_with_orderbook_prices(MagicMock(), [pair], _AMPLE_BALANCE_CENTS,
                                                settings=settings)
        assert priced.tradeable and priced.max_contracts == 139
        assert priced.unwind_levels == _incident_unwind_levels()
        spec = compute_trade(priced, _AMPLE_BALANCE_CENTS, settings=settings)
        assert spec.x == 6


class TestPortfolioSummaryIsFeeInclusive:
    """
    select_portfolio's summary line sums the fee-inclusive cost at the fills
    (total_cost_with_fees), never the fee-less total_cost, so the headline
    figure is cash being committed (TS-12), and names beside it the cash the
    walk set aside at the orders' limit prices.
    """

    def test_summary_sums_the_fee_inclusive_cost(self, caplog):
        # Two time-series specs on different markets, so neither blocks the other
        specs = [
            make_spec(total_cost=10.0, total_cost_with_fees=10.70),
            make_spec(total_cost=20.0, total_cost_with_fees=21.40),
        ]
        with caplog.at_level(logging.INFO):
            select_portfolio(specs, 100_000, pair_choice=WIDEST)
        line = next(r.getMessage() for r in caplog.records
                    if "Portfolio:" in r.getMessage())
        assert "total cost $32.10 incl. fees" in line
        assert "$30.00" not in line
        # These hand-built specs carry no order reserve, so the walk set aside
        # their fee-inclusive costs, rounded up to the cent
        assert "(up to $32.10 of cash at the orders' limit prices)" in line


class TestComputeTradeChargesEachLegItsMultiplier:
    """compute_trade prices each leg's fee at its own market's multiplier
    (scanner.leg_fee_multipliers), and only a confirmed one lowers it."""

    _TS_LEVELS = [(0.30, 0.38, 400.0), (0.31, 0.39, 400.0)]

    @staticmethod
    def _fields(spec):
        # Every field but the pair (whose markets carry the multiplier)
        return {f.name: getattr(spec, f.name) for f in dataclasses.fields(spec)
                if f.name not in ("pair", "fee_multipliers")}

    def _pair(self, mult_a=None, mult_b=None):
        pair = make_booked_pair(self._TS_LEVELS, pB=0.62)
        if mult_a is not None:
            pair.market_a._fee_multiplier = mult_a
        if mult_b is not None:
            pair.market_b._fee_multiplier = mult_b
        return pair

    @pytest.mark.parametrize("mult_a, mult_b", [(None, 0.5), (0.5, None)])
    def test_a_confirmed_half_halves_only_its_own_legs_fee(self, monkeypatch, caplog,
                                                          mult_a, mult_b):
        monkeypatch.setattr(config, "CONFIRMED_FEE_MULTIPLIERS", frozenset({1.0, 0.5}))
        with caplog.at_level(logging.INFO):
            spec = compute_trade(self._pair(mult_a, mult_b), 1_000_000, settings=_live())
        assert spec is not None
        want = (mult_a or 1.0, mult_b or 1.0)
        assert spec.fee_multipliers == want
        price_a, price_b = leg_prices(spec.pair)
        n = spec.x
        fee_a = fee_leg_exact(n, price_a, multiplier=want[0])
        fee_b = fee_leg_exact(n, price_b, multiplier=want[1])
        assert spec.cost_with_fees_a == pytest.approx(n * price_a + fee_a)
        assert spec.cost_with_fees_b == pytest.approx(n * price_b + fee_b)
        assert spec.total_cost_with_fees == pytest.approx(n * (price_a + price_b) + fee_a + fee_b)
        # The halved leg really is cheaper than the full fee there
        halved = 0 if want[0] == 0.5 else 1
        price = (price_a, price_b)[halved]
        assert (fee_a, fee_b)[halved] < fee_leg_exact(n, price, multiplier=1.0)
        assert f"| fee multipliers {want[0]:g}/{want[1]:g}" in caplog.text

    @pytest.mark.parametrize("mult_a, mult_b", [(None, None), (None, 0.5), (0.5, None)])
    @pytest.mark.parametrize("days", [1, 3, 30])
    def test_the_score_reads_each_leg_s_multiplier_and_the_days(self, monkeypatch, mult_a,
                                                               mult_b, days):
        # The expected monthly return a trade is ranked by: its chance over what
        # a contract pair costs with each leg's own fee, per 30 days. A payout a
        # day away counts as one day, not as a week
        monkeypatch.setattr(config, "CONFIRMED_FEE_MULTIPLIERS", frozenset({1.0, 0.5}))
        pair = self._pair(mult_a, mult_b)
        closes = datetime.now(UTC) + timedelta(days=days, hours=1)
        pair.market_a.close_time = closes - timedelta(hours=1)
        pair.market_b.close_time = closes
        spec = compute_trade(pair, 1_000_000, settings=_live())
        assert spec is not None and spec.days_to_close == days
        price_a, price_b = leg_prices(spec.pair)
        fee = fee_per_pair_approx(price_a, price_b, multiplier_a=mult_a or 1.0,
                                  multiplier_b=mult_b or 1.0)
        assert spec.expected_monthly_return == pytest.approx(
            (spec.kelly_p / (price_a + price_b + fee) - 1) * 30 / days, rel=1e-12)

    def test_an_unconfirmed_half_is_charged_in_full(self, caplog):
        full = compute_trade(self._pair(), 1_000_000, settings=_live())
        with caplog.at_level(logging.INFO):
            listed = compute_trade(self._pair(0.5, 0.0), 1_000_000, settings=_live())
        assert full is not None and listed is not None
        assert listed.fee_multipliers == (1.0, 1.0)
        assert self._fields(listed) == self._fields(full)
        assert leg_prices(listed.pair) == leg_prices(full.pair)
        assert "fee multipliers" not in caplog.text


class TestMarketsNoPairCouldUseHaveOneDefinition:
    """The fetch counts (and may leave out) only markets the time-series
    finder's own first filter refuses: both ask scanner.actively_priced, the
    one price test, and production builds the set of markets always kept
    before it reads the markets."""

    def test_one_price_test(self):
        assert _function_calls(scanner, "_filter_active_markets", "actively_priced")
        assert _function_calls(scanner, "never_paired", "actively_priced")
        assert _function_calls(scanner, "fetch_open_events_with_markets", "never_paired")
        # Only actively_priced reads the price bounds
        tree = ast.parse(inspect.getsource(scanner))
        readers = {node.name for node in ast.walk(tree)
                   if isinstance(node, ast.FunctionDef)
                   and any(isinstance(sub, ast.Name)
                           and sub.id in ("_MIN_ACTIVE_PRICE", "_MAX_ACTIVE_PRICE")
                           for sub in ast.walk(node))}
        assert readers == {"actively_priced"}

    def test_prod_keeps_held_and_traded_markets_from_the_fetch(self):
        tree = ast.parse(inspect.getsource(main))
        [func] = [n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "_run_prod"]
        [held] = _calls_to(func, "get_held_positions")
        [kept] = _calls_to(func, "_markets_always_kept")
        [fetch] = _calls_to(func, "fetch_open_events_with_markets")
        assert held.lineno < kept.lineno < fetch.lineno
        keywords = {k.arg: ast.unparse(k.value) for k in fetch.keywords}
        assert keywords["always_keep"] == (
            "always_kept if always_kept is not None else frozenset(held_tickers)")
        assert "ingest_out" in keywords

    def test_the_drop_uses_the_runs_settings_and_counts_what_was_read(self):
        # The closing half of the drop asks the one test of "Skip if closing within"
        assert _function_calls(scanner, "never_paired", "closes_far_enough")
        tree = ast.parse(inspect.getsource(main))
        funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
                 and n.name in ("_run_prod", "_run_dev")}
        for name, func in funcs.items():
            [fetch] = _calls_to(func, "fetch_open_events_with_markets")
            keywords = {k.arg: ast.unparse(k.value) for k in fetch.keywords}
            assert "LEAVE_OUT_UNBUYABLE_MARKETS" in keywords["drop_never_paired"], name
            assert keywords["min_days_to_close"] == "settings.buy_min_days_to_close", name
            assert keywords["now"] == "datetime.now(UTC)", name
            assert keywords["ingest_out"] == "ingest", name
            # Coverage and the blind-run check count every market READ
            [coverage] = _calls_to(func, "_log_shard_coverage")
            assert ast.unparse(coverage.args[1]) == "ingest['read_shards']", name
            [blind] = _calls_to(func, "_blind_run_reason")
            assert ast.unparse(blind.args[0]) == "ingest['read']", name
            assert fetch.lineno < coverage.lineno and fetch.lineno < blind.lineno, name
        # Production never drops when the keep set says keep everything
        [fetch] = _calls_to(funcs["_run_prod"], "fetch_open_events_with_markets")
        assert ast.unparse(next(k.value for k in fetch.keywords
                                if k.arg == "drop_never_paired")) == (
            "LEAVE_OUT_UNBUYABLE_MARKETS and always_kept is not None")

    def test_one_fills_read_serves_the_keep_set_and_both_planners(self):
        from kalshi_betting import seller
        tree = ast.parse(inspect.getsource(main))
        [prod] = [n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "_run_prod"]
        for planner in ("plan_trims", "plan_add_ons"):
            [call] = _calls_to(prod, planner)
            assert {k.arg: ast.unparse(k.value) for k in call.keywords}["fills"] == "fills"
            # Each planner asks the same question the keep set asks
            assert _function_calls(seller, planner, "rebalance_reads_fills")
        assert _function_calls(main, "_markets_always_kept", "rebalance_reads_fills")
        # main reads fills only inside _markets_always_kept
        readers = {f.name for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)
                   and _calls_to(f, "get_fill_times")}
        assert readers == {"_markets_always_kept"}

    def test_one_category_test_for_the_fetch_and_the_finders_list(self):
        tree = ast.parse(inspect.getsource(main))
        funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
                 and n.name in ("_run_prod", "_run_dev")}
        for name, func in funcs.items():
            [listing] = [c for c in _calls_to(func, "load_series_categories")]
            [built] = _calls_to(func, "_market_exclusion")
            [fetch] = _calls_to(func, "fetch_open_events_with_markets")
            [market_filter] = _calls_to(func, "_filter_markets_by_category")
            [horizon] = _calls_to(func, "filter_markets_within_horizon")
            [finder] = _calls_to(func, "find_time_series_pairs")
            assert listing.lineno < built.lineno < fetch.lineno, name
            assert fetch.lineno < market_filter.lineno < horizon.lineno < finder.lineno, name
            assert {k.arg: ast.unparse(k.value) for k in fetch.keywords}["excluded"] == "excluded"
            assert [ast.unparse(a) for a in market_filter.args] == ["markets", "excluded"], name
            # One record of the markets with no listed series: filled by the test
            # wherever it is asked, read by the filter's WARNING
            assert [ast.unparse(k) for k in built.keywords] == ["unlisted_out=unlisted"], name
            assert [ast.unparse(k) for k in market_filter.keywords] == ["unlisted=unlisted"], name
        # The test files a market as a pair is filed, through the one filter
        assert _function_calls(main, "_market_exclusion", "trade_filter")
        assert _function_calls(main, "_market_exclusion", "series_labels")
        assert _function_calls(scanner, "never_paired", "excluded")


# ---------------------------------------------------------------------------
# Each pair sized at its own k (strategy.pair_k)
# ---------------------------------------------------------------------------

# The regression matrix: one pair sized every way the sizer sizes a pair, at
# several run k (the share of the mid spread the forecast counts as the
# chance of a loss) and size caps (the most of the portfolio value one trade
# may stake), with the cash above or below what Kelly would spend
_MATRIX_PATHS = ("book", "bookless")
_MATRIX_KINDS = ("new", "add-on")
_MATRIX_KS = (0.3, 0.6, 0.9, 1.0)
_MATRIX_CAPS = (0.05, 0.25, 1.0)
# The portfolio value every case is sized on: $5,000, in cents
_MATRIX_VALUE_CENTS = 500_000
# The cash, in cents: $4,000 is more than any case's Kelly budget (each under
# 70% of the portfolio value, $3,500) and $60 less than every one
_MATRIX_CASH_CENTS = {"ample": 400_000, "short": 6_000}
# The pair's book in market order, as enrichment writes it: (YES price on the
# earlier market, NO price on the later market, contract pairs at that level),
# 29,000 pairs from $0.10 + $0.10 at the top to $0.17 + $0.18
_MATRIX_LEVELS = ((0.10, 0.10, 300.0), (0.11, 0.11, 700.0), (0.12, 0.13, 2_000.0),
                  (0.14, 0.15, 6_000.0), (0.17, 0.18, 20_000.0))


def _matrix_pair(path: str, kind: str) -> CandidatePair:
    """
    The regression matrix's pair: YES on the earlier market at $0.10 and NO on the later at $0.10.

    Neither market's book has any width (the earlier's YES ask is $0.10 and
    its NO ask $0.90, the later's YES ask $0.90 and its NO ask $0.10), so its
    mid spread (the later market's midpoint minus the earlier one's) is
    $0.80. With path "book" it carries _MATRIX_LEVELS, and max_contracts
    is their whole depth, as enrichment writes a book no budget limits; with
    "bookless" it carries no book and is sized on its stored prices. Kind
    "add-on" adds it to a held pair of 1,500 contracts each, worth $299.10
    with $0.90 of fees paid: a $300 stake, 6% of the $5,000 portfolio value.
    The later market closes 30 days from now, so a spec's days to close is
    29. It carries no category (a test that needs one sets it with
    dataclasses.replace).

    Args:
        path (str): "book" or "bookless".
        kind (str): "new" or "add-on".

    Returns:
        CandidatePair: The pair.
    """
    now = datetime.now(UTC)
    market_a = SimpleNamespace(ticker="MX-A", title="M", close_time=now + timedelta(days=15),
                               exchange_index=0)
    market_b = SimpleNamespace(ticker="MX-B", title="M later",
                               close_time=now + timedelta(days=30), exchange_index=0)
    levels = _MATRIX_LEVELS if path == "book" else ()
    held = (HeldPair(sides=(("MX-A", "yes"), ("MX-B", "no")), count=1_500.0,
                     cost_dollars=300.0, value_dollars=299.10, fees_dollars=0.90)
            if kind == "add-on" else None)
    return CandidatePair(
        market_a=market_a, market_b=market_b, pA=0.10, pB=0.90, nA=0.90, tradeable=True,
        canonical_title="matrix pair", pair_type="time_series",
        max_contracts=int(sum(qty for _a, _b, qty in levels)), nB=0.10, depth_levels=levels,
        held=held, mid_spread=config.time_series_mid_spread(0.10, 0.90, 0.90, 0.10))


def _matrix_cases() -> list[tuple]:
    """
    Every case of the regression matrix, in the order of its pins.

    Returns:
        list[tuple]: (case id, path, kind, k, cap, cash name) per case.
    """
    return [(f"{path}-{kind}-k{k}-cap{cap}-{cash}", path, kind, k, cap, cash)
            for path in _MATRIX_PATHS for kind in _MATRIX_KINDS for k in _MATRIX_KS
            for cap in _MATRIX_CAPS for cash in _MATRIX_CASH_CENTS]


# The fields of a spec the regression matrix pins, in the order of its pins
_MATRIX_SPEC_FIELDS = ("x", "total_cost", "total_cost_with_fees", "min_payoff",
                       "profit_ratio", "monthly_profit_ratio", "kelly_p", "kelly_fraction",
                       "cost_with_fees_a", "cost_with_fees_b", "cash_need_cents")
# The fields of a shrunk spec it pins; select_portfolio's shrink keeps the rest
_MATRIX_SHRINK_FIELDS = ("x", "total_cost", "total_cost_with_fees", "min_payoff",
                         "cost_with_fees_a", "cost_with_fees_b", "cash_need_cents")
# The fields of a spec's pair it pins: the leg prices the count is filled at,
# and that count (a pair with no book keeps its own)
_MATRIX_PAIR_FIELDS = ("pA", "nB", "max_contracts")

# The regression matrix's pins, by _matrix_cases' id: None where compute_trade
# sizes nothing; otherwise the spec's _MATRIX_SPEC_FIELDS then its pair's
# _MATRIX_PAIR_FIELDS, and the same for the spec select_portfolio shrinks it
# to with half its cash need (_MATRIX_SHRINK_FIELDS, then the pair's). They
# are the figures of sizing each pair at the run's one k, which is how a run
# with per-category k off sizes every pair. Whole numbers are exact and the
# rest rounded to 13 significant digits.
_MATRIX_PINS = {
    "book-new-k0.3-cap0.05-ample": (
        (1000, 214.0, 227.38, 772.62, 3.610387196262, 3.734883306478, 0.76, 0.05, 113.69, 113.69,
         25_480, 0.107, 0.107, 1000),
        (500, 104.0, 110.54, 389.46, 55.27, 55.27, 12_740, 0.104, 0.104, 500)),
    "book-new-k0.3-cap0.05-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.76, 0.05, 29.98, 29.98, 6592, 0.1, 0.1,
         282),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 141)),
    "book-new-k0.3-cap0.25-ample": (
        (3000, 714.0, 758.04, 2241.96, 3.140017208217, 3.248293663672, 0.76, 0.25, 368.49, 389.55,
         85_905, 0.1156666666667, 0.1223333333333, 3000),
        (1557, 353.25, 375.19, 1181.81, 184.66, 190.53, 42_948, 0.1116506101477, 0.115228002569,
         1557)),
    "book-new-k0.3-cap0.25-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.76, 0.25, 29.98, 29.98, 6592, 0.1, 0.1,
         282),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 141)),
    "book-new-k0.3-cap1.0-ample": (
        (9000, 2454.0, 2602.35, 6397.65, 2.607035138097, 2.696932901479, 0.76, 0.6623767795993,
         1259.14, 1343.21, 295_501, 0.1318888888889, 0.1407777777778, 9000),
        (4807, 1238.03, 1313.53, 3493.47, 636.74, 676.79, 147_746, 0.1248138131891, 0.132733513626,
         4807)),
    "book-new-k0.3-cap1.0-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.76, 0.6951993903988, 29.98, 29.98, 6592,
         0.1, 0.1, 282),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 141)),
    "book-new-k0.6-cap0.05-ample": (
        (1000, 214.0, 227.38, 772.62, 3.610387196262, 3.734883306478, 0.52, 0.05, 113.69, 113.69,
         25_480, 0.107, 0.107, 1000),
        (500, 104.0, 110.54, 389.46, 55.27, 55.27, 12_740, 0.104, 0.104, 500)),
    "book-new-k0.6-cap0.05-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.52, 0.05, 29.98, 29.98, 6592, 0.1, 0.1,
         282),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 141)),
    "book-new-k0.6-cap0.25-ample": (
        (3000, 714.0, 758.04, 2241.96, 3.140017208217, 3.248293663672, 0.52, 0.25, 368.49, 389.55,
         85_905, 0.1156666666667, 0.1223333333333, 3000),
        (1557, 353.25, 375.19, 1181.81, 184.66, 190.53, 42_948, 0.1116506101477, 0.115228002569,
         1557)),
    "book-new-k0.6-cap0.25-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.52, 0.25, 29.98, 29.98, 6592, 0.1, 0.1,
         282),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 141)),
    "book-new-k0.6-cap1.0-ample": (
        (3000, 714.0, 758.04, 2241.96, 3.140017208217, 3.248293663672, 0.52, 0.3577083853516,
         368.49, 389.55, 85_905, 0.1156666666667, 0.1223333333333, 3000),
        (1557, 353.25, 375.19, 1181.81, 184.66, 190.53, 42_948, 0.1116506101477, 0.115228002569,
         1557)),
    "book-new-k0.6-cap1.0-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.52, 0.3903987807976, 29.98, 29.98, 6592,
         0.1, 0.1, 282),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 141)),
    "book-new-k0.9-cap0.05-ample": (
        (1000, 214.0, 227.38, 772.62, 3.610387196262, 3.734883306478, 0.28, 0.05, 113.69, 113.69,
         25_480, 0.107, 0.107, 1000),
        (500, 104.0, 110.54, 389.46, 55.27, 55.27, 12_740, 0.104, 0.104, 500)),
    "book-new-k0.9-cap0.05-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.28, 0.05, 29.98, 29.98, 6592, 0.1, 0.1,
         282),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 141)),
    "book-new-k0.9-cap0.25-ample": (
        (1000, 214.0, 227.38, 772.62, 3.610387196262, 3.734883306478, 0.28, 0.06810937486369,
         113.69, 113.69, 25_480, 0.107, 0.107, 1000),
        (500, 104.0, 110.54, 389.46, 55.27, 55.27, 12_740, 0.104, 0.104, 500)),
    "book-new-k0.9-cap0.25-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.28, 0.08559817119634, 29.98, 29.98,
         6592, 0.1, 0.1, 282),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 141)),
    "book-new-k0.9-cap1.0-ample": (
        (1000, 214.0, 227.38, 772.62, 3.610387196262, 3.734883306478, 0.28, 0.06810937486369,
         113.69, 113.69, 25_480, 0.107, 0.107, 1000),
        (500, 104.0, 110.54, 389.46, 55.27, 55.27, 12_740, 0.104, 0.104, 500)),
    "book-new-k0.9-cap1.0-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.28, 0.08559817119634, 29.98, 29.98,
         6592, 0.1, 0.1, 282),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 141)),
    "book-new-k1.0-cap0.05-ample": None,
    "book-new-k1.0-cap0.05-short": None,
    "book-new-k1.0-cap0.25-ample": None,
    "book-new-k1.0-cap0.25-short": None,
    "book-new-k1.0-cap1.0-ample": None,
    "book-new-k1.0-cap1.0-short": None,
    "book-add-on-k0.3-cap0.05-ample": None,
    "book-add-on-k0.3-cap0.05-short": None,
    "book-add-on-k0.3-cap0.25-ample": (
        (3000, 714.0, 758.04, 2241.96, 3.140017208217, 3.248293663672, 0.76, 0.19, 368.49, 389.55,
         85_905, 0.1156666666667, 0.1223333333333, 3000),
        (1557, 353.25, 375.19, 1181.81, 184.66, 190.53, 42_948, 0.1116506101477, 0.115228002569,
         1557)),
    "book-add-on-k0.3-cap0.25-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.76, 0.19, 29.98, 29.98, 6592, 0.1, 0.1,
         282),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 141)),
    "book-add-on-k0.3-cap1.0-ample": (
        (9000, 2454.0, 2602.35, 6397.65, 2.607035138097, 2.696932901479, 0.76, 0.6023767795993,
         1259.14, 1343.21, 295_501, 0.1318888888889, 0.1407777777778, 9000),
        (4807, 1238.03, 1313.53, 3493.47, 636.74, 676.79, 147_746, 0.1248138131891, 0.132733513626,
         4807)),
    "book-add-on-k0.3-cap1.0-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.76, 0.6351993903988, 29.98, 29.98, 6592,
         0.1, 0.1, 282),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 141)),
    "book-add-on-k0.6-cap0.05-ample": None,
    "book-add-on-k0.6-cap0.05-short": None,
    "book-add-on-k0.6-cap0.25-ample": (
        (3000, 714.0, 758.04, 2241.96, 3.140017208217, 3.248293663672, 0.52, 0.19, 368.49, 389.55,
         85_905, 0.1156666666667, 0.1223333333333, 3000),
        (1557, 353.25, 375.19, 1181.81, 184.66, 190.53, 42_948, 0.1116506101477, 0.115228002569,
         1557)),
    "book-add-on-k0.6-cap0.25-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.52, 0.19, 29.98, 29.98, 6592, 0.1, 0.1,
         282),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 141)),
    "book-add-on-k0.6-cap1.0-ample": (
        (3000, 714.0, 758.04, 2241.96, 3.140017208217, 3.248293663672, 0.52, 0.2977083853516,
         368.49, 389.55, 85_905, 0.1156666666667, 0.1223333333333, 3000),
        (1557, 353.25, 375.19, 1181.81, 184.66, 190.53, 42_948, 0.1116506101477, 0.115228002569,
         1557)),
    "book-add-on-k0.6-cap1.0-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.52, 0.3303987807976, 29.98, 29.98, 6592,
         0.1, 0.1, 282),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 141)),
    "book-add-on-k0.9-cap0.05-ample": None,
    "book-add-on-k0.9-cap0.05-short": None,
    "book-add-on-k0.9-cap0.25-ample": (
        (409, 83.98, 89.26, 319.74, 3.78746199403, 3.918064131755, 0.28, 0.01796381104208, 44.63,
         44.63, 10_422, 0.1026650366748, 0.1026650366748, 409),
        (222, 44.4, 47.2, 174.8, 23.6, 23.6, 5190, 0.1, 0.1, 222)),
    "book-add-on-k0.9-cap0.25-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.28, 0.02559817119634, 29.98, 29.98,
         6592, 0.1, 0.1, 282),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 141)),
    "book-add-on-k0.9-cap1.0-ample": (
        (409, 83.98, 89.26, 319.74, 3.78746199403, 3.918064131755, 0.28, 0.01796381104208, 44.63,
         44.63, 10_422, 0.1026650366748, 0.1026650366748, 409),
        (222, 44.4, 47.2, 174.8, 23.6, 23.6, 5190, 0.1, 0.1, 222)),
    "book-add-on-k0.9-cap1.0-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.28, 0.02559817119634, 29.98, 29.98,
         6592, 0.1, 0.1, 282),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 141)),
    "book-add-on-k1.0-cap0.05-ample": None,
    "book-add-on-k1.0-cap0.05-short": None,
    "book-add-on-k1.0-cap0.25-ample": None,
    "book-add-on-k1.0-cap0.25-short": None,
    "book-add-on-k1.0-cap1.0-ample": None,
    "book-add-on-k1.0-cap1.0-short": None,
    "bookless-new-k0.3-cap0.05-ample": (
        (1175, 235.0, 249.82, 925.18, 3.937, 4.07275862069, 0.76, 0.05, 124.91, 124.91, 27_462,
         0.1, 0.1, 0),
        (587, 117.4, 124.8, 462.2, 62.4, 62.4, 13_720, 0.1, 0.1, 0)),
    "bookless-new-k0.3-cap0.05-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.76, 0.05, 29.98, 29.98, 6592, 0.1, 0.1,
         0),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 0)),
    "bookless-new-k0.3-cap0.25-ample": (
        (5879, 1175.8, 1249.88, 4629.12, 3.937, 4.07275862069, 0.76, 0.25, 624.94, 624.94, 137_396,
         0.1, 0.1, 0),
        (2939, 587.8, 624.84, 2314.16, 312.42, 312.42, 68_688, 0.1, 0.1, 0)),
    "bookless-new-k0.3-cap0.25-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.76, 0.25, 29.98, 29.98, 6592, 0.1, 0.1,
         0),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 0)),
    "bookless-new-k0.3-cap1.0-ample": (
        (16_349, 3269.8, 3475.8, 12873.2, 3.937, 4.07275862069, 0.76, 0.6951993903988, 1737.9,
         1737.9, 382_086, 0.1, 0.1, 0),
        (8174, 1634.8, 1737.8, 6436.2, 868.9, 868.9, 191_032, 0.1, 0.1, 0)),
    "bookless-new-k0.3-cap1.0-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.76, 0.6951993903988, 29.98, 29.98, 6592,
         0.1, 0.1, 0),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 0)),
    "bookless-new-k0.6-cap0.05-ample": (
        (1175, 235.0, 249.82, 925.18, 3.937, 4.07275862069, 0.52, 0.05, 124.91, 124.91, 27_462,
         0.1, 0.1, 0),
        (587, 117.4, 124.8, 462.2, 62.4, 62.4, 13_720, 0.1, 0.1, 0)),
    "bookless-new-k0.6-cap0.05-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.52, 0.05, 29.98, 29.98, 6592, 0.1, 0.1,
         0),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 0)),
    "bookless-new-k0.6-cap0.25-ample": (
        (5879, 1175.8, 1249.88, 4629.12, 3.937, 4.07275862069, 0.52, 0.25, 624.94, 624.94, 137_396,
         0.1, 0.1, 0),
        (2939, 587.8, 624.84, 2314.16, 312.42, 312.42, 68_688, 0.1, 0.1, 0)),
    "bookless-new-k0.6-cap0.25-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.52, 0.25, 29.98, 29.98, 6592, 0.1, 0.1,
         0),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 0)),
    "bookless-new-k0.6-cap1.0-ample": (
        (9181, 1836.2, 1951.9, 7229.1, 3.937, 4.07275862069, 0.52, 0.3903987807976, 975.95, 975.95,
         214_566, 0.1, 0.1, 0),
        (4590, 918.0, 975.84, 3614.16, 487.92, 487.92, 107_272, 0.1, 0.1, 0)),
    "bookless-new-k0.6-cap1.0-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.52, 0.3903987807976, 29.98, 29.98, 6592,
         0.1, 0.1, 0),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 0)),
    "bookless-new-k0.9-cap0.05-ample": (
        (1175, 235.0, 249.82, 925.18, 3.937, 4.07275862069, 0.28, 0.05, 124.91, 124.91, 27_462,
         0.1, 0.1, 0),
        (587, 117.4, 124.8, 462.2, 62.4, 62.4, 13_720, 0.1, 0.1, 0)),
    "bookless-new-k0.9-cap0.05-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.28, 0.05, 29.98, 29.98, 6592, 0.1, 0.1,
         0),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 0)),
    "bookless-new-k0.9-cap0.25-ample": (
        (2013, 402.6, 427.98, 1585.02, 3.937, 4.07275862069, 0.28, 0.08559817119634, 213.99,
         213.99, 47_046, 0.1, 0.1, 0),
        (1006, 201.2, 213.88, 792.12, 106.94, 106.94, 23_512, 0.1, 0.1, 0)),
    "bookless-new-k0.9-cap0.25-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.28, 0.08559817119634, 29.98, 29.98,
         6592, 0.1, 0.1, 0),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 0)),
    "bookless-new-k0.9-cap1.0-ample": (
        (2013, 402.6, 427.98, 1585.02, 3.937, 4.07275862069, 0.28, 0.08559817119634, 213.99,
         213.99, 47_046, 0.1, 0.1, 0),
        (1006, 201.2, 213.88, 792.12, 106.94, 106.94, 23_512, 0.1, 0.1, 0)),
    "bookless-new-k0.9-cap1.0-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.28, 0.08559817119634, 29.98, 29.98,
         6592, 0.1, 0.1, 0),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 0)),
    "bookless-new-k1.0-cap0.05-ample": None,
    "bookless-new-k1.0-cap0.05-short": None,
    "bookless-new-k1.0-cap0.25-ample": None,
    "bookless-new-k1.0-cap0.25-short": None,
    "bookless-new-k1.0-cap1.0-ample": None,
    "bookless-new-k1.0-cap1.0-short": None,
    "bookless-add-on-k0.3-cap0.05-ample": None,
    "bookless-add-on-k0.3-cap0.05-short": None,
    "bookless-add-on-k0.3-cap0.25-ample": (
        (4468, 893.6, 949.9, 3518.1, 3.937, 4.07275862069, 0.76, 0.19, 474.95, 474.95, 104_420,
         0.1, 0.1, 0),
        (2234, 446.8, 474.96, 1759.04, 237.48, 237.48, 52_210, 0.1, 0.1, 0)),
    "bookless-add-on-k0.3-cap0.25-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.76, 0.19, 29.98, 29.98, 6592, 0.1, 0.1,
         0),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 0)),
    "bookless-add-on-k0.3-cap1.0-ample": (
        (14_938, 2987.6, 3175.82, 11762.18, 3.937, 4.07275862069, 0.76, 0.6351993903988, 1587.91,
         1587.91, 349_112, 0.1, 0.1, 0),
        (7469, 1493.8, 1587.92, 5881.08, 793.96, 793.96, 174_556, 0.1, 0.1, 0)),
    "bookless-add-on-k0.3-cap1.0-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.76, 0.6351993903988, 29.98, 29.98, 6592,
         0.1, 0.1, 0),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 0)),
    "bookless-add-on-k0.6-cap0.05-ample": None,
    "bookless-add-on-k0.6-cap0.05-short": None,
    "bookless-add-on-k0.6-cap0.25-ample": (
        (4468, 893.6, 949.9, 3518.1, 3.937, 4.07275862069, 0.52, 0.19, 474.95, 474.95, 104_420,
         0.1, 0.1, 0),
        (2234, 446.8, 474.96, 1759.04, 237.48, 237.48, 52_210, 0.1, 0.1, 0)),
    "bookless-add-on-k0.6-cap0.25-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.52, 0.19, 29.98, 29.98, 6592, 0.1, 0.1,
         0),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 0)),
    "bookless-add-on-k0.6-cap1.0-ample": (
        (7770, 1554.0, 1651.92, 6118.08, 3.937, 4.07275862069, 0.52, 0.3303987807976, 825.96,
         825.96, 181_590, 0.1, 0.1, 0),
        (3884, 776.8, 825.74, 3058.26, 412.87, 412.87, 90_772, 0.1, 0.1, 0)),
    "bookless-add-on-k0.6-cap1.0-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.52, 0.3303987807976, 29.98, 29.98, 6592,
         0.1, 0.1, 0),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 0)),
    "bookless-add-on-k0.9-cap0.05-ample": None,
    "bookless-add-on-k0.9-cap0.05-short": None,
    "bookless-add-on-k0.9-cap0.25-ample": (
        (601, 120.2, 127.78, 473.22, 3.937, 4.07275862069, 0.28, 0.02559817119634, 63.89, 63.89,
         14_046, 0.1, 0.1, 0),
        (300, 60.0, 63.78, 236.22, 31.89, 31.89, 7012, 0.1, 0.1, 0)),
    "bookless-add-on-k0.9-cap0.25-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.28, 0.02559817119634, 29.98, 29.98,
         6592, 0.1, 0.1, 0),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 0)),
    "bookless-add-on-k0.9-cap1.0-ample": (
        (601, 120.2, 127.78, 473.22, 3.937, 4.07275862069, 0.28, 0.02559817119634, 63.89, 63.89,
         14_046, 0.1, 0.1, 0),
        (300, 60.0, 63.78, 236.22, 31.89, 31.89, 7012, 0.1, 0.1, 0)),
    "bookless-add-on-k0.9-cap1.0-short": (
        (282, 56.4, 59.96, 222.04, 3.937, 4.07275862069, 0.28, 0.02559817119634, 29.98, 29.98,
         6592, 0.1, 0.1, 0),
        (141, 28.2, 29.98, 111.02, 14.99, 14.99, 3296, 0.1, 0.1, 0)),
    "bookless-add-on-k1.0-cap0.05-ample": None,
    "bookless-add-on-k1.0-cap0.05-short": None,
    "bookless-add-on-k1.0-cap0.25-ample": None,
    "bookless-add-on-k1.0-cap0.25-short": None,
    "bookless-add-on-k1.0-cap1.0-ample": None,
    "bookless-add-on-k1.0-cap1.0-short": None,
}


def _check_pinned(obj, names: tuple, values: tuple, where: str) -> None:
    """
    Check an object's fields against pinned literals: whole numbers exactly, the rest to 12 digits.

    Args:
        obj: A TradeSpec, or the CandidatePair it carries.
        names (tuple): The fields, in the order of values.
        values (tuple): The pins. An int pins a whole-number field exactly; a
            float pins a float field to a relative 1e-12.
        where (str): Names the case and the object in a failure.
    """
    assert len(names) == len(values), where
    for name, want in zip(names, values, strict=True):
        got = getattr(obj, name)
        if isinstance(want, int):
            assert type(got) is int and got == want, (where, name, got, want)
        else:
            assert isinstance(got, float) and got == pytest.approx(want, rel=1e-12), (
                where, name, got, want)


def _one_k(k: float, cap: float) -> LiveSettings:
    """
    A run's settings with per-category k off: one k for every pair.

    The nine toggles per-category k holds fixed (config.CATEGORY_K_FIXED_TOGGLES)
    are at those values, as _k_table_on's are, so at the same size cap the
    two differ only in the table and the run's k.

    Args:
        k (float): The run's k, in (0, 1].
        cap (float): The size cap, the most of the portfolio value one trade may stake.

    Returns:
        LiveSettings: The settings.
    """
    return LiveSettings(**config.CATEGORY_K_FIXED_TOGGLES, interval_discount=k, size_cap=cap)


def _k_table_on(table: config.KTable, cap: float, run_k: float = 0.9) -> LiveSettings:
    """
    A run's settings with per-category k on, sizing each pair at the table's k for it.

    Args:
        table (config.KTable): The per-category k table.
        cap (float): The size cap.
        run_k (float): The run's own k, which neither the sizer nor
            enrichment reads while a table is on; 0.9 by default, far from
            most k in these tests' tables, so a pair sized at it would show.

    Returns:
        LiveSettings: The settings, with the eight held toggles at their fixed values.
    """
    return LiveSettings(**config.CATEGORY_K_FIXED_TOGGLES, interval_discount=run_k,
                        size_cap=cap, category_k=table)


class TestOneKSizesAsPinned:
    """With per-category k off every pair is sized at the run's one k:
    compute_trade's spec, and the spec select_portfolio shrinks it to, match
    _MATRIX_PINS field for field over the regression matrix (with a book and
    without, new and adding to a held pair, k 0.3 to 1.0, size caps 5% to
    100%, cash above and below the Kelly budget). So nothing that reads a
    pair's own k moves a figure of a run that has one k."""

    def test_every_case_has_its_pin(self):
        ids = [case[0] for case in _matrix_cases()]
        assert len(ids) == len(set(ids)) == 96
        assert list(_MATRIX_PINS) == ids
        # Non-vacuous: 60 cases size and each shrinks; k 1.0 sizes nothing,
        # and an add-on whose $300 stake is over its 5% share adds nothing
        sized = {case_id: pin for case_id, pin in _MATRIX_PINS.items() if pin is not None}
        assert len(sized) == 60 and all(pin[1] is not None for pin in sized.values())
        assert {case_id for case_id in ids if case_id not in sized} == {
            case_id for case_id, _path, kind, k, cap, _cash in _matrix_cases()
            if k == 1.0 or (kind == "add-on" and cap == 0.05)}

    @pytest.mark.parametrize(("case_id", "path", "kind", "k", "cap", "cash"), _matrix_cases(),
                             ids=[case[0] for case in _matrix_cases()])
    def test_each_spec_is_the_pinned_one(self, case_id, path, kind, k, cap, cash):
        pair = _matrix_pair(path, kind)
        spec = compute_trade(pair, _MATRIX_VALUE_CENTS, settings=_live(k=k, cap=cap),
                             cash_cents=_MATRIX_CASH_CENTS[cash], quiet=True)
        pin = _MATRIX_PINS[case_id]
        if pin is None:
            assert spec is None
            return
        spec_pin, shrink_pin = pin
        assert spec is not None
        n_spec, n_shrink = len(_MATRIX_SPEC_FIELDS), len(_MATRIX_SHRINK_FIELDS)
        _check_pinned(spec, _MATRIX_SPEC_FIELDS, spec_pin[:n_spec], f"{case_id} spec")
        _check_pinned(spec.pair, _MATRIX_PAIR_FIELDS, spec_pin[n_spec:], f"{case_id} pair")
        # The fields not pinned: the same in every case, or the pair's own
        assert spec.y == spec.x and spec.days_to_close == 29
        assert spec.interval_discount == k and spec.fee_multipliers == (1.0, 1.0)
        assert dataclasses.replace(spec.pair, pA=pair.pA, nB=pair.nB,
                                   max_contracts=pair.max_contracts) == pair
        assert {*_MATRIX_SPEC_FIELDS, "pair", "y", "days_to_close", "interval_discount",
                "fee_multipliers", "expected_monthly_return"} == {
            f.name for f in dataclasses.fields(TradeSpec)}
        # The score, from the pinned figures: the chance over what a contract pair
        # costs with its fee estimate, per 30 days
        price = spec.pair.pA + spec.pair.nB
        assert spec.expected_monthly_return == pytest.approx(
            (spec.kelly_p / (price + fee_per_pair_approx(spec.pair.pA, spec.pair.nB)) - 1)
            * 30 / 29, rel=1e-12)
        # The cash is above or below the Kelly budget, as the case says
        budget_cents = _MATRIX_VALUE_CENTS * spec.kelly_fraction
        assert (budget_cents < _MATRIX_CASH_CENTS[cash]) == (cash == "ample")
        # select_portfolio, with half the cash the spec's orders can take,
        # shrinks it to the pinned size and keeps every figure it does not re-price
        [shrunk] = select_portfolio([spec], spec.cash_need_cents // 2, pair_choice=WIDEST)
        _check_pinned(shrunk, _MATRIX_SHRINK_FIELDS, shrink_pin[:n_shrink],
                      f"{case_id} shrunk")
        _check_pinned(shrunk.pair, _MATRIX_PAIR_FIELDS, shrink_pin[n_shrink:],
                      f"{case_id} shrunk pair")
        assert shrunk.y == shrunk.x < spec.x
        for name in ("profit_ratio", "monthly_profit_ratio", "expected_monthly_return",
                     "kelly_p", "kelly_fraction", "days_to_close", "interval_discount",
                     "fee_multipliers"):
            assert getattr(shrunk, name) == getattr(spec, name), name
        assert dataclasses.replace(shrunk.pair, pA=pair.pA, nB=pair.nB,
                                   max_contracts=pair.max_contracts) == pair


class TestATableOfOneKSizesAsThatK:
    """A per-category k table whose every k is 0.55 (each category's cells,
    each band's and the overall one) sizes every pair exactly as a run k of
    0.55 does with the same other settings: the nine toggles the table holds
    fixed (config.CATEGORY_K_FIXED_TOGGLES) at those values on both sides,
    and the same size cap. TradeSpec's own == compares the specs, so every
    field matches exactly: for a pair in the category the table lists and one
    in a category it lacks (its band's k), with a book and without, new and
    adding to a held pair, and through select_portfolio's shrink. The run's
    k beside the table is not read: 0.3 or 0.9 there changes nothing."""

    @pytest.mark.parametrize("run_k", [0.55, 0.3, 0.9])
    @pytest.mark.parametrize("category", ["Politics", "Sports"], ids=["listed", "lacked"])
    def test_every_spec_matches(self, run_k, category):
        table = make_k_table(0.55)
        assert table.smallest_k == table.largest_k == 0.55
        assert [name for name, _cells in table.cells] == ["Politics"]
        sized = 0
        for path, kind, cap, cash in itertools.product(
                _MATRIX_PATHS, _MATRIX_KINDS, _MATRIX_CAPS, _MATRIX_CASH_CENTS.values()):
            where = (path, kind, cap, cash)
            pair = dataclasses.replace(_matrix_pair(path, kind), category=category)
            want = compute_trade(pair, _MATRIX_VALUE_CENTS, settings=_one_k(0.55, cap),
                                 cash_cents=cash, quiet=True)
            got = compute_trade(pair, _MATRIX_VALUE_CENTS,
                                settings=_k_table_on(table, cap, run_k), cash_cents=cash,
                                quiet=True)
            assert got == want, where
            if want is None:
                continue
            sized += 1
            assert got.interval_discount == 0.55, where
            half = want.cash_need_cents // 2
            shrunk = select_portfolio([got], half, pair_choice=WIDEST)
            assert shrunk == select_portfolio([want], half, pair_choice=WIDEST) and shrunk, where
        # Non-vacuous: every new pair sizes, and every add-on but those whose
        # $300 stake is over a 5% share
        assert sized == 20, sized

    def test_random_books_enrich_and_size_alike(self):
        # Random two-sided books through enrichment and the sizer: the same
        # priced pair and the same spec with the table on as at a run k of
        # 0.55, at each case's own size cap and cash
        table = make_k_table(0.55)
        rng = random.Random(20261210)
        sized = 0
        for _ in range(1_500):
            pair, ob_a, ob_b, s, value, cash = _random_ts_case(rng)
            pair = dataclasses.replace(pair, category=rng.choice(("Politics", "Sports")))
            one_k = _one_k(0.55, s.size_cap)
            on = _k_table_on(table, s.size_cap, rng.choice((0.3, 0.75, 1.0)))
            want = scanner._enrich_pair(pair, ob_a, ob_b, value, settings=one_k,
                                        cash_cents=cash, log=_silent)
            got = scanner._enrich_pair(pair, ob_a, ob_b, value, settings=on, cash_cents=cash,
                                       log=_silent)
            assert got == want
            priced, refused = got
            if refused is not None:
                continue
            spec = compute_trade(priced, value, settings=on, cash_cents=cash, quiet=True)
            assert spec == compute_trade(priced, value, settings=one_k, cash_cents=cash,
                                         quiet=True)
            sized += spec is not None
        assert sized > 800, sized


def _each_cell_table() -> config.KTable:
    """
    A per-category k table with a category in each kind of cell of the $0.80 to $1 band.

    _matrix_pair's $0.80 mid spread falls in that band (band 4). There,
    Economics has its own k 0.35 (measured on 40 candidates), Politics a band
    cell (5 candidates, fewer than the table's minimum of 12, so it takes
    the band's k 0.6), Crypto its own k 0, and Weather its own k 1 (it
    measured 1.3, held at 1). Every category's cell in the other bands has
    its own k 0.95, and the other bands' k run from 0.5 to 0.8, so a pair
    read in the wrong band is sized otherwise. Sports is not in the table, so
    a pair in it gets the band's k, 0.6.

    Returns:
        config.KTable: The table.
    """
    def own(count: int, measured: float) -> config.KCell:
        """A cell that uses its own k: what it measured, held at 1 at most."""
        return config.KCell(count=count, measured=measured, k=min(1.0, measured), source="own")

    band_4 = {"Crypto": own(40, 0.0), "Economics": own(40, 0.35),
              "Politics": config.KCell(count=5, measured=0.2, k=0.6, source="band"),
              "Weather": own(40, 1.3)}
    return config.KTable(
        cells=tuple((name, (own(40, 0.95),) * 4 + (cell,)) for name, cell in band_4.items()),
        bands=(own(100, 0.5), own(100, 0.8), own(100, 0.7), own(100, 0.65), own(100, 0.6)),
        overall=own(500, 0.7), min_count=12.0, built_from="one category in each kind of cell")


class TestEachPairIsSizedAtItsOwnK:
    """With per-category k on, compute_trade sizes a pair at the k the run's
    table gives its category in the band of its mid spread (strategy.pair_k,
    config.pair_interval_discount), never at the run's own k, and the spec
    carries that k as its interval_discount, which select_portfolio's shrink
    prices at. One pair in each kind of cell of _each_cell_table: a cell with
    its own k, a band cell, a category the table lacks, a k of 0 (sized at
    the size cap, never above), a k of 1 (never sized), and no category (not
    sized, with its own line)."""

    @pytest.mark.parametrize(("category", "k"),
                             [("Economics", 0.35), ("Politics", 0.6), ("Sports", 0.6)],
                             ids=["own", "band", "lacked"])
    def test_the_pair_is_sized_as_a_run_at_its_cells_k(self, category, k):
        table = _each_cell_table()
        sized = 0
        for path, kind, cap, cash in itertools.product(
                _MATRIX_PATHS, _MATRIX_KINDS, _MATRIX_CAPS, _MATRIX_CASH_CENTS.values()):
            where = (path, kind, cap, cash)
            pair = dataclasses.replace(_matrix_pair(path, kind), category=category)
            got = compute_trade(pair, _MATRIX_VALUE_CENTS, settings=_k_table_on(table, cap),
                                cash_cents=cash, quiet=True)
            want = compute_trade(pair, _MATRIX_VALUE_CENTS, settings=_one_k(k, cap),
                                 cash_cents=cash, quiet=True)
            assert got == want, where
            if got is None:
                continue
            sized += 1
            assert got.interval_discount == k, where
            assert got.kelly_p == pytest.approx(1.0 - k * 0.80), where
            half = got.cash_need_cents // 2
            shrunk = select_portfolio([got], half, pair_choice=WIDEST)
            assert shrunk == select_portfolio([want], half, pair_choice=WIDEST) and shrunk, where
            assert shrunk[0].interval_discount == k, where
        # Non-vacuous: every new pair sizes, and every add-on but those whose
        # $300 stake is over a 5% share
        assert sized == 20, sized

    @pytest.mark.parametrize("path", _MATRIX_PATHS)
    def test_an_add_on_refusal_is_judged_at_its_own_k(self, caplog, path):
        # At its own k 0.95 the add-on's Kelly share (about 3.5% of the
        # portfolio value) is under its $300 stake (6%): it holds its share,
        # and its line says so. Were the refusal judged at the run's k 0.3
        # (a share of about 69%, over the 6% stake) while the size was
        # searched at 0.95, the line would read "no size fits this run"
        line = ("Not adding to held pair 'matrix pair' (MX-A / MX-B): it already holds its "
                "Kelly share (1500 contracts each, worth $299.10 at today's prices, fees paid $0.90, "
                "portfolio value $5000.00)")
        pair = dataclasses.replace(_matrix_pair(path, "add-on"), category="Politics")
        for settings in (_k_table_on(make_k_table(0.95), 1.0, run_k=0.3), _one_k(0.95, 1.0)):
            caplog.clear()
            with caplog.at_level(logging.INFO):
                assert compute_trade(pair, _MATRIX_VALUE_CENTS, settings=settings) is None
            assert [r.getMessage() for r in caplog.records] == [line]

    @pytest.mark.parametrize("cap", _MATRIX_CAPS)
    def test_a_k_of_zero_sizes_at_the_size_cap_and_never_above(self, cap):
        # Crypto's k 0 forecasts a sure win (p = 1), so Kelly's share is the
        # whole portfolio value; the size cap is what holds it
        value_dollars = _MATRIX_VALUE_CENTS / 100.0
        sized = 0
        for path, kind, cash in itertools.product(
                _MATRIX_PATHS, _MATRIX_KINDS, (None, *_MATRIX_CASH_CENTS.values())):
            where = (path, kind, cash)
            pair = dataclasses.replace(_matrix_pair(path, kind), category="Crypto")
            spec = compute_trade(pair, _MATRIX_VALUE_CENTS,
                                 settings=_k_table_on(_each_cell_table(), cap),
                                 cash_cents=cash, quiet=True)
            # A new pair's share is the cap; an add-on's what its stake lacks of it
            share = (cap if kind == "new" else
                     config.held_pair_fraction(cap, pair.held.stake_dollars, value_dollars))
            if share <= 0:
                assert spec is None, where
                continue
            sized += 1
            assert spec is not None, where
            assert spec.interval_discount == 0.0 and spec.kelly_p == 1.0, where
            assert spec.kelly_fraction == share <= cap, where
            budget = value_dollars * share if cash is None else min(
                value_dollars * share, cash / 100.0)
            assert spec.total_cost_with_fees <= budget + 1e-9, where
            if path == "bookless":
                # As many pairs as that budget buys, fees included
                assert spec.x == _shrunk_count(budget, 0.10, 0.10), where
        assert sized == (6 if cap == 0.05 else 12), sized

    @pytest.mark.parametrize("path", _MATRIX_PATHS)
    def test_a_spec_sized_at_k_zero_is_shrunk_at_k_zero(self, path):
        # select_portfolio's shrink prices each smaller count at the k the
        # spec was sized at (TradeSpec.interval_discount), here Crypto's k 0,
        # a sure win at every count. So it keeps the count it keeps at a k
        # of 1e-12, whose forecast is a sure win to within 1e-12. A shrink
        # that read k 0 as no k would keep nothing, and one that priced it
        # at k 0.75 keeps fewer: these prices lose money at 0.75 past the
        # book's top level and, with no book, at the pair's own prices
        quotes = (0.40, 0.60, 0.55, 0.45) if path == "book" else (0.41, 0.60, 0.55, 0.46)
        yes_ask_a, no_ask_a, yes_ask_b, no_ask_b = quotes
        levels = (((0.40, 0.45, 50.0), (0.41, 0.46, 500.0), (0.43, 0.47, 5_000.0))
                  if path == "book" else ())
        now = datetime.now(UTC)
        pair = CandidatePair(
            market_a=SimpleNamespace(ticker="K0-A", title="K", exchange_index=0,
                                     close_time=now + timedelta(days=10)),
            market_b=SimpleNamespace(ticker="K0-B", title="K later", exchange_index=0,
                                     close_time=now + timedelta(days=20)),
            pA=yes_ask_a, pB=yes_ask_b, nA=no_ask_a, nB=no_ask_b, tradeable=True,
            canonical_title="k0 pair", pair_type="time_series",
            max_contracts=int(sum(qty for _a, _b, qty in levels)), depth_levels=levels,
            mid_spread=config.time_series_mid_spread(*quotes), category="Crypto")
        # Crypto's k is 0 in every band of this table
        settings = _k_table_on(_depth_table(with_zero=True), 0.20)
        spec = compute_trade(pair, 1_000_000, settings=settings, cash_cents=1_000_000,
                             quiet=True)
        assert spec is not None and spec.interval_discount == 0.0 and spec.kelly_p == 1.0
        half = spec.cash_need_cents // 2
        [shrunk] = select_portfolio([spec], half, pair_choice=WIDEST)
        assert shrunk.interval_discount == 0.0 and shrunk.kelly_p == 1.0
        assert shrunk.x < spec.x and shrunk.cash_need_cents <= half
        [near] = select_portfolio([dataclasses.replace(spec, interval_discount=1e-12)], half,
                                  pair_choice=WIDEST)
        assert shrunk.x == near.x
        # Non-vacuous: priced at k 0.75, the same shrink keeps fewer, or none
        at_other_k = select_portfolio([dataclasses.replace(spec, interval_discount=0.75)], half,
                                      pair_choice=WIDEST)
        assert not at_other_k or at_other_k[0].x < shrunk.x

    def test_a_k_of_one_never_sizes_the_pair(self):
        # Weather's k 1 (it measured 1.3): the forecast is 1 - the mid
        # spread, and no Kelly share is positive on books with no width.
        # Control: the same pairs in Economics' cell (k 0.35) size
        table = _each_cell_table()
        for path, kind, cap, cash in itertools.product(
                _MATRIX_PATHS, _MATRIX_KINDS, _MATRIX_CAPS, _MATRIX_CASH_CENTS.values()):
            where = (path, kind, cap, cash)
            pair = _matrix_pair(path, kind)
            settings = _k_table_on(table, cap)
            assert compute_trade(dataclasses.replace(pair, category="Weather"),
                                 _MATRIX_VALUE_CENTS, settings=settings, cash_cents=cash,
                                 quiet=True) is None, where
            if kind == "new":
                assert compute_trade(dataclasses.replace(pair, category="Economics"),
                                     _MATRIX_VALUE_CENTS, settings=settings,
                                     cash_cents=cash, quiet=True) is not None, where

    @pytest.mark.parametrize("path", _MATRIX_PATHS)
    def test_a_pair_with_no_category_is_not_sized_and_says_so(self, caplog, path):
        # One line per pair: a new pair's "No k" line, or an add-on's add-on
        # line alone, at INFO, or DEBUG when quiet
        lines = {"new": "No k for 'matrix pair' (MX-A / MX-B) (category none, mid spread "
                        "0.800): not sized",
                 "add-on": "Not adding to held pair 'matrix pair' (MX-A / MX-B): no k "
                           "(category none, mid spread 0.800)"}
        settings = _k_table_on(_each_cell_table(), 1.0)
        for kind, line in lines.items():
            pair = _matrix_pair(path, kind)
            assert pair.category is None
            for quiet, level in ((False, logging.INFO), (True, logging.DEBUG)):
                caplog.clear()
                with caplog.at_level(logging.DEBUG):
                    assert compute_trade(pair, _MATRIX_VALUE_CENTS, settings=settings,
                                         quiet=quiet) is None
                assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
                    (level, line)], (kind, quiet)
            # Control: per-category k off, the same pair is sized at the run's k
            assert compute_trade(pair, _MATRIX_VALUE_CENTS, settings=_one_k(0.9, 1.0),
                                 quiet=True) is not None

    def test_a_category_that_is_not_text_gives_no_k(self, caplog):
        # A test double's auto-attribute is no category: the pair is not
        # sized, and its line says it has none
        pair = make_pair(pA=_TS_PA, pB=_TS_PB, nA=_TS_NA, nB=_TS_NB, pair_type="time_series")
        pair.market_a.ticker, pair.market_b.ticker = "EARLY", "LATE"
        assert not isinstance(pair.category, str)
        settings = _k_table_on(make_k_table(0.5), 1.0)
        with caplog.at_level(logging.INFO):
            assert compute_trade(pair, 1_000_000, settings=settings) is None
        assert [r.getMessage() for r in caplog.records] == [
            "No k for 'test pair' (EARLY / LATE) (category none, mid spread 0.300): not sized"]
        assert strategy._kelly_p(pair, settings) is None
        # Control: named a category the table lists, the same pair is sized
        pair.category = "Politics"
        assert compute_trade(pair, 1_000_000, settings=settings) is not None

    def test_a_pair_refused_before_its_k_is_read_keeps_its_reason(self, caplog, monkeypatch):
        # A pair with no category that an earlier check refuses is refused
        # for that, as with per-category k off, and its k is never looked up
        monkeypatch.setattr(strategy, "pair_k", _must_not_run("pair_k"))
        settings = _k_table_on(_each_cell_table(), 1.0)
        no_forecast = dataclasses.replace(_matrix_pair("book", "new"), mid_spread=None)
        not_tradeable = dataclasses.replace(_matrix_pair("book", "add-on"), tradeable=False)
        for pair, line in (
                (no_forecast, "No forecast for 'matrix pair' (MX-A / MX-B): no usable mid "
                              "spread — skipping"),
                (not_tradeable, "Not adding to held pair 'matrix pair' (MX-A / MX-B): no size "
                                "fits this run")):
            caplog.clear()
            with caplog.at_level(logging.DEBUG):
                assert compute_trade(pair, _MATRIX_VALUE_CENTS, settings=settings) is None
            assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
                (logging.INFO, line)]


def _depth_table(with_zero: bool) -> config.KTable:
    """
    A per-category k table whose cells hold k from 0 (or 0.2) to 1, for random books.

    Economics has its own k in every band (0.2 to 0.4), Politics a band cell
    in every band (3 candidates, under the minimum of 12, so each band's k,
    0.5 to 0.9), Weather its own k 1 everywhere (it measured 1.2) and, with
    with_zero, Crypto its own k 0 everywhere. A category it lacks gets each
    band's k.

    Args:
        with_zero (bool): Whether Crypto's k 0 cells are in the table, which
            makes its smallest k 0 rather than 0.2.

    Returns:
        config.KTable: The table.
    """
    def own(count: int, measured: float) -> config.KCell:
        """A cell that uses its own k: what it measured, held at 1 at most."""
        return config.KCell(count=count, measured=measured, k=min(1.0, measured), source="own")

    bands = tuple(own(100, k) for k in (0.5, 0.6, 0.7, 0.8, 0.9))
    rows = {"Economics": tuple(own(40, k) for k in (0.2, 0.25, 0.3, 0.35, 0.4)),
            "Politics": tuple(config.KCell(count=3, measured=0.1, k=band.k, source="band")
                              for band in bands),
            "Weather": (own(40, 1.2),) * config.CATEGORY_K_BAND_COUNT}
    if with_zero:
        rows["Crypto"] = (own(40, 0.0),) * config.CATEGORY_K_BAND_COUNT
    return config.KTable(cells=tuple(sorted(rows.items())), bands=bands,
                         overall=own(500, 0.7), min_count=12.0, built_from="random books")


# The pinned model of the model-mode sizing tests: a Logit file, named as a
# trained model file is (config.MODEL_FILE_PATTERN), with a made-up digest
_MODEL_PIN = config.ModelPin("logit", "logit-20261216T093000Z-1a2b3c4d.joblib",
                             "1a2b3c4d" + "e" * 56)


def _model_on(cap: float, run_k: float = 0.9) -> LiveSettings:
    """
    A run's settings in model mode, sizing each pair at the k its model score gives it.

    Args:
        cap (float): The size cap.
        run_k (float): The run's own k, which model mode never reads; 0.9 by
            default, far from the k these tests' scores give, so a pair
            sized at it would show.

    Returns:
        LiveSettings: The settings, with the seven toggles model mode holds at
            their fixed values.
    """
    return LiveSettings(**config.MODEL_FIXED_TOGGLES, interval_discount=run_k,
                        size_cap=cap, model=_MODEL_PIN)


class TestModelModeSizing:
    """In model mode compute_trade sizes a pair at the k at which the
    forecast (1 - k x mid spread) equals the pinned model's chance that it
    pays (CandidatePair.model_p, through strategy.pair_k and
    config.pair_interval_discount), so its chance of profit is the model's,
    held within 0.1% and 99.9%. A pair the model scores at or below its cost
    is never bought, a pair with no score is never bought or added to, and
    the lines that turn a pair down name the model's chance."""

    @pytest.mark.parametrize("p", [0.30, 0.55, 0.85, 0.95])
    def test_the_pair_is_sized_as_a_run_at_the_k_its_score_gives(self, p):
        sized = 0
        for path, kind, cap, cash in itertools.product(
                _MATRIX_PATHS, _MATRIX_KINDS, _MATRIX_CAPS, _MATRIX_CASH_CENTS.values()):
            where = (path, kind, cap, cash)
            pair = dataclasses.replace(_matrix_pair(path, kind), model_p=p)
            k = config.model_interval_discount(p, pair.mid_spread)
            got = compute_trade(pair, _MATRIX_VALUE_CENTS, settings=_model_on(cap),
                                cash_cents=cash, quiet=True)
            want = compute_trade(dataclasses.replace(pair, model_p=None),
                                 _MATRIX_VALUE_CENTS, settings=_one_k(k, cap),
                                 cash_cents=cash, quiet=True)
            # The same spec, but that its pair carries the score
            assert (got is None) == (want is None), where
            if got is None:
                continue
            assert got.pair == dataclasses.replace(want.pair, model_p=p), where
            assert dataclasses.replace(got, pair=None) == dataclasses.replace(
                want, pair=None), where
            sized += 1
            # The forecast is the model's chance, to the last bits
            assert got.kelly_p == pytest.approx(p, abs=1e-12), where
            assert got.interval_discount == k, where
            half = got.cash_need_cents // 2
            [shrunk] = select_portfolio([got], half, pair_choice=WIDEST) or [None]
            if shrunk is not None:
                assert shrunk.interval_discount == k, where
                assert shrunk.kelly_p == pytest.approx(p, abs=1e-12), where
        # Non-vacuous: the matrix pair costs $0.20, so every chance here sizes something
        assert sized > 0, sized

    @pytest.mark.parametrize("p", [1.0, 0.9999, 1.5])
    def test_a_chance_near_a_sure_win_is_held_at_99_9_percent(self, p):
        pair = dataclasses.replace(_matrix_pair("bookless", "new"), model_p=p)
        spec = compute_trade(pair, _MATRIX_VALUE_CENTS, settings=_model_on(0.25),
                             cash_cents=None, quiet=True)
        assert spec is not None
        assert spec.kelly_p == pytest.approx(0.999, abs=1e-12)
        # The cap still bounds it
        assert spec.kelly_fraction <= 0.25

    @pytest.mark.parametrize("p", [0.20, 0.10, 0.001, 0.0])
    def test_a_pair_scored_at_or_below_its_cost_is_never_bought(self, caplog, p):
        # A chance of 20% or less is a k of 1 or more on the $0.80 mid
        # spread: no Kelly share is positive at a $0.20 cost plus fees
        for path, cash in itertools.product(_MATRIX_PATHS, _MATRIX_CASH_CENTS.values()):
            pair = dataclasses.replace(_matrix_pair(path, "new"), model_p=p)
            assert config.model_interval_discount(p, pair.mid_spread) >= 1.0 - 1e-12
            caplog.clear()
            with caplog.at_level(logging.INFO):
                assert compute_trade(pair, _MATRIX_VALUE_CENTS, settings=_model_on(1.0),
                                     cash_cents=cash) is None
            # The one line names the model and the chance it gave the pair
            text = config.pair_k_text(_model_on(1.0), None, pair.mid_spread, model_p=p,
                                      gap_days=None)
            assert text.startswith(f"model Logit 1a2b3c4d: p {max(p, 0.001):.3f} (k ")
            assert [r.getMessage() for r in caplog.records] == [
                f"No size fits 'matrix pair' (MX-A / MX-B) this run at {text}"]
        pair = dataclasses.replace(_matrix_pair("bookless", "new"), model_p=0.10)
        assert config.pair_k_text(_model_on(1.0), None, pair.mid_spread, model_p=0.10,
                                  gap_days=None) == (
            "model Logit 1a2b3c4d: p 0.100 (k 1.12 at mid spread 0.800)")

    @pytest.mark.parametrize("score", [None, True, math.nan, math.inf, "0.8",
                                       MagicMock()])
    def test_a_pair_with_no_usable_score_is_never_bought_or_added_to(self, caplog, score):
        for path, kind in itertools.product(_MATRIX_PATHS, _MATRIX_KINDS):
            pair = dataclasses.replace(_matrix_pair(path, kind), model_p=score)
            caplog.clear()
            with caplog.at_level(logging.INFO):
                assert compute_trade(pair, _MATRIX_VALUE_CENTS, settings=_model_on(1.0),
                                     cash_cents=None) is None
            reason = ("model Logit 1a2b3c4d: no score" if score is None else
                      f"model Logit 1a2b3c4d: no usable score (p {score!r} at mid spread "
                      f"{pair.mid_spread!r})")
            want = (f"No k for 'matrix pair' (MX-A / MX-B) ({reason}): not sized"
                    if kind == "new" else
                    f"Not adding to held pair 'matrix pair' (MX-A / MX-B): no k ({reason})")
            assert [r.getMessage() for r in caplog.records] == [want], (path, kind)

    @pytest.mark.parametrize("path", _MATRIX_PATHS)
    def test_an_add_on_that_holds_its_share_names_the_model_s_chance(self, caplog, path):
        # A chance of 24% is k 0.95 on the $0.80 mid spread: the add-on's
        # Kelly share (about 3.5% of the portfolio value) is under its $300
        # stake (6%), as it is at the one k 0.95, and the line says at what
        # chance
        pair = dataclasses.replace(_matrix_pair(path, "add-on"), model_p=0.24)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            assert compute_trade(pair, _MATRIX_VALUE_CENTS, settings=_model_on(1.0)) is None
        assert [r.getMessage() for r in caplog.records] == [
            "Not adding to held pair 'matrix pair' (MX-A / MX-B): it already holds its Kelly "
            "share (1500 contracts each, worth $299.10 at today's prices, fees paid $0.90, "
            "portfolio value $5000.00) at the model's chance p 0.240 (k 0.95 at mid spread "
            "0.800)"]
        # With model mode off the same line ends where it always has
        caplog.clear()
        with caplog.at_level(logging.INFO):
            assert compute_trade(dataclasses.replace(pair, model_p=None), _MATRIX_VALUE_CENTS,
                                 settings=_one_k(0.95, 1.0)) is None
        assert [r.getMessage() for r in caplog.records] == [
            "Not adding to held pair 'matrix pair' (MX-A / MX-B): it already holds its Kelly "
            "share (1500 contracts each, worth $299.10 at today's prices, fees paid $0.90, "
            "portfolio value $5000.00)"]

    def test_an_add_on_no_size_fits_names_the_model_s_chance(self, caplog):
        # A 10% chance: no size fits, and the add-on's line names the chance
        pair = dataclasses.replace(_matrix_pair("bookless", "add-on"), model_p=0.10)
        with caplog.at_level(logging.INFO):
            assert compute_trade(pair, _MATRIX_VALUE_CENTS, settings=_model_on(1.0)) is None
        [line] = [r.getMessage() for r in caplog.records]
        assert line.startswith("Not adding to held pair 'matrix pair' (MX-A / MX-B): ")
        assert line.endswith(" at the model's chance p 0.100 (k 1.12 at mid spread 0.800)")

    def test_a_score_with_model_mode_off_is_refused(self):
        # A score is read only in model mode: with it off, a pair carrying
        # one is a caller's mistake, never sized at the score or at the run's k
        pair = dataclasses.replace(_matrix_pair("bookless", "new"), model_p=0.8)
        with pytest.raises(ValueError, match="while model mode is off"):
            compute_trade(pair, _MATRIX_VALUE_CENTS, settings=_one_k(0.6, 1.0))

    def test_enrichment_reads_as_deep_as_the_cap_alone(self):
        # Model mode's k can be anything above 0, so the bound enrichment
        # reads the books to is the size cap alone, as a k of 0 gives
        for cap in _MATRIX_CAPS:
            assert config.max_kelly_fraction("time_series", _model_on(cap)) == cap


class TestEnrichmentReadsDeepEnough:
    """With per-category k on, enrichment bounds how deep it reads a pair's
    book (max_contracts) at the smallest k the run's table gives any pair
    (config.max_kelly_fraction), not at the run's own k, so it never reads
    less than the pair's own k sizes: on random two-sided books, the count
    compute_trade sizes a pair to at its own k, bounded by the book alone,
    is never above the max_contracts enrichment wrote."""

    @pytest.mark.parametrize("with_zero", [True, False], ids=["k0-cell", "no-k0-cell"])
    def test_max_contracts_covers_every_pairs_own_size(self, with_zero):
        table = _depth_table(with_zero)
        assert table.smallest_k == (0.0 if with_zero else 0.2)
        rng = random.Random(20261211)
        categories = ("Crypto", "Economics", "Politics", "Weather", "Sports")
        sized = deeper = 0
        for _ in range(3_000):
            pair, ob_a, ob_b, s, value, cash = _random_ts_case(rng)
            pair = dataclasses.replace(pair, category=rng.choice(categories))
            # A run k well above the table's, so a bound read at it would be shallow
            run_k = rng.choice((0.8, 0.9, 0.95, 1.0))
            settings = _k_table_on(table, s.size_cap, run_k)
            priced, refused = scanner._enrich_pair(pair, ob_a, ob_b, value, settings=settings,
                                                   cash_cents=cash, log=_silent)
            if refused is not None:
                continue
            depth = int(sum(qty for _a, _b, qty in priced.depth_levels))
            spec = compute_trade(dataclasses.replace(priced, max_contracts=depth), value,
                                 settings=settings, cash_cents=cash, quiet=True)
            if spec is None:
                continue
            sized += 1
            assert spec.x <= priced.max_contracts, (pair.category, run_k, ob_a, ob_b)
            # What enrichment would read with the bound at the run's own k
            top_a, top_b, _qty = priced.depth_levels[0]
            at_run_k = min(depth, max_affordable_pairs(
                value, top_a + top_b, min(s.size_cap, round(1.0 - run_k, 12)),
                cash_cents=cash))
            deeper += spec.x > at_run_k
        # Non-vacuous: many pairs sized, and many of them past where a bound
        # at the run's own k would have stopped reading
        assert sized > 1_200 and deeper > 500, (sized, deeper)


def _two_row_table(own_k: float, low_k: float) -> config.KTable:
    """
    A per-category k table giving Politics own_k and Crypto low_k in every band.

    Each band's k, and the overall k, is own_k too, so a Politics pair (or
    one in a category the table lacks) is sized at own_k, while the table's
    smallest k, which bounds how deep enrichment reads every pair's book
    (config.max_kelly_fraction), is Crypto's low_k.

    Args:
        own_k (float): Politics' k, in [0, 1].
        low_k (float): Crypto's k, in [0, 1]; below own_k in these tests.

    Returns:
        config.KTable: The table.
    """
    def own(count: int, k: float) -> config.KCell:
        """A cell that uses its own k, measured as exactly that k."""
        return config.KCell(count=count, measured=k, k=k, source="own")

    rows = {"Crypto": (own(40, low_k),) * config.CATEGORY_K_BAND_COUNT,
            "Politics": (own(40, own_k),) * config.CATEGORY_K_BAND_COUNT}
    return config.KTable(cells=tuple(sorted(rows.items())),
                         bands=(own(100, own_k),) * config.CATEGORY_K_BAND_COUNT,
                         overall=own(500, own_k), min_count=12.0,
                         built_from="one pair's k and a lower one")


class TestNoPairIsSizedPastItsOwnK:
    """With per-category k on, enrichment reads every pair's book as deep as
    the table's smallest k allows (config.max_kelly_fraction), which can be
    deeper than a pair whose own k is higher could buy. The sizer's search
    (strategy._solve_marginal_size) then runs over that longer range, and on
    a book whose sizes that pass every check do not run unbroken from 1
    upward it can settle on a different count than a run whose one k is the
    pair's own, more contracts or fewer. It never sizes the pair past what
    its own k allows: the count is never above the max_contracts enrichment
    writes for that one-k run, and a pair that run cannot afford one contract
    pair of is never sized."""

    def test_on_random_books_the_count_stays_within_the_pairs_own_bound(self):
        rng = random.Random(20261212)
        sized = deeper = 0
        for _ in range(3_000):
            pair, ob_a, ob_b, s, _value, _cash = _random_ts_case(rng)
            pair = dataclasses.replace(pair, category="Politics")
            # Portfolio values from $200 to $10,000, where the budget, not the
            # book's depth, often sets how deep enrichment reads
            value = rng.choice((20_000, 200_000, 1_000_000))
            cash = rng.choice((None, value, value // 3, 500))
            own_k = rng.choice((0.3, 0.55, 0.75, 0.9, 0.95))
            on = _k_table_on(_two_row_table(own_k, rng.choice((0.0, 0.05, 0.2))), s.size_cap)
            priced, refused = scanner._enrich_pair(pair, ob_a, ob_b, value, settings=on,
                                                   cash_cents=cash, log=_silent)
            if refused is not None:
                continue
            spec = compute_trade(priced, value, settings=on, cash_cents=cash, quiet=True)
            if spec is None:
                continue
            sized += 1
            where = (own_k, s.size_cap, value, cash, ob_a, ob_b)
            assert spec.interval_discount == own_k, where
            # The same pair priced by a run whose one k is the pair's own
            alone, why = scanner._enrich_pair(pair, ob_a, ob_b, value,
                                              settings=_one_k(own_k, s.size_cap),
                                              cash_cents=cash, log=_silent)
            assert why is None and spec.x <= alone.max_contracts, (why, spec.x, where)
            deeper += priced.max_contracts > alone.max_contracts
        # Non-vacuous: many pairs sized, and many of them read deeper than a
        # run at their own k reads
        assert sized > 900 and deeper > 140, (sized, deeper)

    # Two books on which the deeper read moves the count, one each way: the
    # pair's own k, Crypto's lower k, the size cap, the portfolio value and
    # cash in cents, the two books, then the max_contracts and the count of
    # the run whose one k is the pair's own, and the table run's
    _MOVED = (
        (0.3, 0.0, 1.0, 20_000, None,
         {"no": [["0.83", "35"], ["0.8", "26"], ["0.79", "2637"], ["0.76", "9"]],
          "yes": [["0.17", "3582"], ["0.16", "185082"], ["0.15", "2049"], ["0.12", "3400"]]},
         {"yes": [["0.27", "341934"]], "no": [["0.66", "366805"], ["0.64", "38"], ["0.62", "30"]]},
         155, 35, 222, 61),
        (0.75, 0.0, 1.0, 1_000_000, 1_000_000,
         {"no": [["0.76", "231"], ["0.74", "6589"], ["0.72", "3303"]],
          "yes": [["0.24", "247296"], ["0.22", "331965"], ["0.19", "124411"],
                  ["0.17", "1653"], ["0.15", "391719"]]},
         {"yes": [["0.87", "2111"], ["0.84", "254804"]],
          "no": [["0.12", "19"], ["0.1", "159590"], ["0.07", "251440"], ["0.06", "54619"]]},
         6756, 3997, 10123, 2111),
    )

    @pytest.mark.parametrize("case", _MOVED, ids=["more", "fewer"])
    def test_the_count_can_move_either_way_within_that_bound(self, case):
        # The residual config.max_kelly_fraction's docstring describes: the
        # table run settles on more contracts than the one-k run on the
        # first book and fewer on the second, each within the one-k run's
        # max_contracts. A change that sizes every pair exactly as a run at
        # its own k would make the two counts equal here
        own_k, low_k, cap, value, cash, ob_a, ob_b, *want = case
        early = datetime.now(UTC) + timedelta(days=20)
        pair = CandidatePair(
            market_a=SimpleNamespace(ticker="EARLY", close_time=early),
            market_b=SimpleNamespace(ticker="LATE", close_time=early + timedelta(days=10)),
            pA=0.5, pB=0.5, nA=0.5, nB=0.5, tradeable=True, canonical_title="moved pair",
            pair_type="time_series", category="Politics")
        got = []
        for settings in (_one_k(own_k, cap), _k_table_on(_two_row_table(own_k, low_k), cap)):
            priced, refused = scanner._enrich_pair(pair, ob_a, ob_b, value, settings=settings,
                                                   cash_cents=cash, log=_silent)
            assert refused is None
            spec = compute_trade(priced, value, settings=settings, cash_cents=cash, quiet=True)
            assert spec is not None and spec.interval_discount == own_k
            got += [priced.max_contracts, spec.x]
        assert got == want
        bound, _alone_x, _deep, table_x = want
        assert table_x <= bound


# The plan's example of a pair its own k cannot afford: YES on market A at
# 0.30 and NO on market B at 0.40, 100 contracts at each best ask, on books
# one cent wide (a mid spread of 0.31, in the band of 0.2 to 0.4), sized on
# $10 of portfolio value, all of it cash, under a 20% size cap
_NO_SIZE_BOOKS = ({"no": [["0.70", "100"]], "yes": [["0.29", "100"]]},
                  {"yes": [["0.60", "100"]], "no": [["0.39", "100"]]})
_NO_SIZE_CENTS = 1_000
# Where the k of a Politics pair in that band comes from, as the line names it
_NO_SIZE_K_TEXT = "k 0.95 ('Politics' in band 0.2-0.4: the cell's own k)"


def _no_size_settings(on: bool) -> LiveSettings:
    """
    The example's settings, which size a Politics pair at k 0.95 with per-category k on or off.

    On, the table gives Politics k 0.95 in every band and Crypto k 0
    (_two_row_table), so enrichment reads every book as deep as a k of 0
    could buy, and the run's own k beside the table is 0.3, at which the
    example pair would size: a sizer that read the run's k would show. Off,
    the run's one k is 0.95.

    Args:
        on (bool): Whether per-category k is on.

    Returns:
        LiveSettings: The settings, with a 20% size cap.
    """
    if on:
        return _k_table_on(_two_row_table(0.95, 0.0), 0.20, run_k=0.3)
    return _one_k(0.95, 0.20)


def _no_size_pair(held: HeldPair | None = None) -> CandidatePair:
    """
    The example pair, in Politics, as enrichment prices it with per-category k on.

    Enrichment bounds its read of the books at the table's smallest k
    (Crypto's 0): a 20% share of $10, which buys 2 contract pairs, though
    Politics' own k 0.95 affords none.

    Args:
        held (HeldPair | None): The held pair it adds to; None for a new pair.

    Returns:
        CandidatePair: The priced pair.
    """
    early = datetime.now(UTC) + timedelta(days=20)
    pair = CandidatePair(
        market_a=SimpleNamespace(ticker="NS-A", title="A", exchange_index=0, close_time=early),
        market_b=SimpleNamespace(ticker="NS-B", title="B", exchange_index=0,
                                 close_time=early + timedelta(days=10)),
        pA=0.5, pB=0.5, nA=0.5, nB=0.5, tradeable=True, canonical_title="no-size pair",
        pair_type="time_series", category="Politics")
    priced, refused = scanner._enrich_pair(pair, *_NO_SIZE_BOOKS, _NO_SIZE_CENTS,
                                           settings=_no_size_settings(True),
                                           cash_cents=_NO_SIZE_CENTS, log=_silent)
    assert refused is None
    return dataclasses.replace(priced, held=held)


def _in_politics(pair: CandidatePair, held: HeldPair | None) -> CandidatePair:
    """
    A copy of a test pair filed in Politics, adding to `held` (None: a new pair).

    Args:
        pair (CandidatePair): The pair.
        held (HeldPair | None): The held pair it adds to.

    Returns:
        CandidatePair: The copy.
    """
    return dataclasses.replace(pair, category="Politics", held=held)


# compute_trade's five returns that size a pair to nothing once its k is read:
# case -> (the pair, adding to a held pair or not; the sizing step a test
# makes return a fixed result, or None to size as it is; that result's
# fields). The first two refuse on their own at k 0.95; the other three are
# reached only past a sizing step, so the step is made to return what leads
# there: a count whose fees overrun its budget, prices the book cannot fill
# at a count it cannot reach, and two legs whose fees eat the cent they win
_NO_SIZE_CASES = {
    "no count Kelly allows, on a book": (_no_size_pair, None, None),
    "no count Kelly allows, with no book": (
        lambda held: _in_politics(_bookless_pair(0.30, 0.40), held), None, None),
    "fees that eat the budget": (
        lambda held: _in_politics(_bookless_pair(0.30, 0.40), held), "_evaluate_size",
        {"n": 0, "target": 1, "price_a": 0.30, "price_b": 0.40, "budget_dollars": 0.70}),
    "nothing the book can reach": (
        lambda held: _in_politics(make_booked_pair([(0.30, 0.40, 10.0)]), held),
        "_solve_marginal_size",
        {"n": 50, "target": 50, "price_a": 0.20, "price_b": 0.20, "budget_dollars": 19.0}),
    "no profit after the exact fees": (
        lambda held: _in_politics(_bookless_pair(0.30, 0.40), held), "_evaluate_size",
        {"n": 0, "target": 1, "price_a": 0.50, "price_b": 0.49, "budget_dollars": 10.0}),
}


class _Lines(logging.Handler):
    """
    Collect (level, message) of every record logged while it is entered, DEBUG and up.

    Attributes:
        lines (list): The records' (level number, message), in order.
    """

    def __init__(self) -> None:
        """Start with no lines, taking every level."""
        super().__init__(logging.DEBUG)
        self.lines: list = []
        self._root_level = logging.NOTSET

    def emit(self, record: logging.LogRecord) -> None:
        """Keep one record's level and message."""
        self.lines.append((record.levelno, record.getMessage()))

    def __enter__(self) -> "_Lines":
        """Listen on the root logger, at DEBUG."""
        root = logging.getLogger()
        self._root_level = root.level
        root.setLevel(logging.DEBUG)
        root.addHandler(self)
        return self

    def __exit__(self, *exc) -> None:
        """Stop listening and put the root logger's level back."""
        root = logging.getLogger()
        root.removeHandler(self)
        root.setLevel(self._root_level)


def _sized_at_none(pair: CandidatePair, step: str | None, fields: dict | None,
                   settings: LiveSettings, quiet: bool) -> tuple:
    """
    Run compute_trade on one refusal case, with its sizing step made to return its result.

    Args:
        pair (CandidatePair): The case's pair.
        step (str | None): The strategy function made to return a fixed
            sizing; None to size as it is.
        fields (dict | None): That sizing's fields (the rest are fixed:
            p at k 0.95, a 5% profit ratio and a 20% Kelly fraction).
        settings (LiveSettings): The run's toggles.
        quiet (bool): compute_trade's quiet flag.

    Returns:
        tuple: (the spec or None, the (level, message) of every line logged).
    """
    with pytest.MonkeyPatch.context() as patch:
        if step is not None:
            forced = strategy._Sizing(**{"p": strategy._kelly_p_at(pair, 0.95),
                                         "profit_ratio": 0.05, "kelly_fraction": 0.20,
                                         **fields})
            patch.setattr(strategy, step, lambda *args, **kwargs: forced)
        with _Lines() as got:
            spec = compute_trade(pair, _NO_SIZE_CENTS, settings=settings,
                                 cash_cents=_NO_SIZE_CENTS, quiet=quiet)
    return spec, got.lines


def _no_size_problems() -> list[str]:
    """
    Check the no-size line at each of compute_trade's five refusals, and say what is wrong.

    For each case, new and adding to a held pair, with per-category k on and
    off, loud and quiet: nothing may be sized; a new pair with the mode on
    gets exactly one line, "No size fits <pair> this run at <its k and
    its source>", at INFO or DEBUG when quiet, in the words
    config.pair_k_text gives its category and mid spread; a new pair with
    the mode off gets no line at all; an add-on gets its own "Not adding to
    held pair" line alone, the same in both modes (both size it at k 0.95).

    Returns:
        list[str]: One entry per problem; empty when every case is right.
    """
    problems = []
    on, off = _no_size_settings(True), _no_size_settings(False)
    for name, (build, step, fields) in _NO_SIZE_CASES.items():
        for kind in ("new", "add-on"):
            pair = build(None if kind == "new" else _held_pair(value=1.0, count=1.0, fees=0.02))
            for quiet in (False, True):
                level = logging.DEBUG if quiet else logging.INFO
                by_mode = {}
                for mode, settings in (("on", on), ("off", off)):
                    where = f"{name}, {kind}, per-category k {mode}, quiet {quiet}"
                    spec, lines = _sized_at_none(pair, step, fields, settings, quiet)
                    by_mode[mode] = lines
                    if spec is not None:
                        problems.append(f"{where}: sized {spec.x}")
                    if kind == "new" and mode == "on":
                        text = config.pair_k_text(on, pair.category, pair.mid_spread, gap_days=None)
                        want = [(level, f"No size fits {scanner.pair_full_name(pair)} this run "
                                        f"at {text}")]
                        if text != _NO_SIZE_K_TEXT:
                            problems.append(f"{where}: the pair's k reads {text!r}")
                    elif kind == "new":
                        want = []
                    else:
                        want = [line for line in lines
                                if line[1].startswith("Not adding to held pair "
                                                      f"{scanner.pair_full_name(pair)}: ")]
                        if [line[0] for line in want] != [level]:
                            problems.append(f"{where}: add-on lines {want}")
                    if lines != want:
                        problems.append(f"{where}: logged {lines}, want {want}")
                if kind == "add-on" and by_mode["on"] != by_mode["off"]:
                    problems.append(f"{name}, add-on, quiet {quiet}: the modes differ "
                                    f"({by_mode['on']} / {by_mode['off']})")
    return problems


class TestNoSizeLine:
    """With per-category k on, enrichment reads every book as deep as the
    table's smallest k could buy (config.max_kelly_fraction), so a new pair
    whose own k affords nothing passes enrichment and is turned away by the
    sizer. compute_trade then logs one line naming the k and where it came
    from (strategy._log_no_size, in config.pair_k_text's words, the words a
    live Kelly trim's check line uses), at INFO or DEBUG when quiet, at each
    of its five returns that size a pair to nothing; an add-on keeps its own
    line alone, and with the mode off a new pair Kelly turns away logs
    nothing. The plan's example: $10 of portfolio value
    and cash, Politics at k 0.95 and Crypto at k 0, a 20% size cap."""

    def test_the_plans_example_is_turned_away_with_one_line(self, caplog):
        on = _no_size_settings(True)
        # Enrichment's bound is the cap, as Crypto's k 0 caps nothing, and it
        # reads 2 contract pairs of the book
        assert config.max_kelly_fraction("time_series", on) == 0.20
        pair = _no_size_pair()
        assert (pair.max_contracts, pair.depth_levels) == (2, ((pytest.approx(0.30), 0.40,
                                                                100.0),))
        assert pair.mid_spread == pytest.approx(0.31)
        for quiet, level in ((False, logging.INFO), (True, logging.DEBUG)):
            caplog.clear()
            with caplog.at_level(logging.DEBUG):
                assert compute_trade(pair, _NO_SIZE_CENTS, settings=on,
                                     cash_cents=_NO_SIZE_CENTS, quiet=quiet) is None
            assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
                (level, "No size fits 'no-size pair' (NS-A / NS-B) this run at "
                        f"{_NO_SIZE_K_TEXT}")]
        # A category the table has no row for is named with its own source
        caplog.clear()
        with caplog.at_level(logging.INFO):
            assert compute_trade(dataclasses.replace(pair, category="Sports"), _NO_SIZE_CENTS,
                                 settings=on, cash_cents=_NO_SIZE_CENTS) is None
        assert [r.getMessage() for r in caplog.records] == [
            "No size fits 'no-size pair' (NS-A / NS-B) this run at k 0.95 ('Sports' in band "
            "0.2-0.4: the band's k, as the table has no row for this category)"]
        # Controls: the same pair sizes at Crypto's k 0, and at the run's k 0.3,
        # so the line is about the pair's own k
        crypto = compute_trade(dataclasses.replace(pair, category="Crypto"), _NO_SIZE_CENTS,
                               settings=on, cash_cents=_NO_SIZE_CENTS, quiet=True)
        assert crypto is not None and (crypto.x, crypto.interval_discount) == (2, 0.0)
        at_run_k = compute_trade(pair, _NO_SIZE_CENTS, settings=_one_k(0.3, 0.20),
                                 cash_cents=_NO_SIZE_CENTS, quiet=True)
        assert at_run_k is not None and at_run_k.x == 2

    def test_with_the_mode_off_kelly_turns_the_pair_away_silently(self, caplog):
        off = _no_size_settings(False)
        # A run at the one k 0.95 never reaches the sizer with it: enrichment
        # reads the books only as deep as 1 - 0.95 of $10 buys, none
        assert config.max_kelly_fraction("time_series", off) == pytest.approx(0.05)
        unpriced = dataclasses.replace(_no_size_pair(), pA=0.5, pB=0.5, nA=0.5, nB=0.5,
                                       max_contracts=0, depth_levels=(), mid_spread=None)
        _priced, refused = scanner._enrich_pair(unpriced, *_NO_SIZE_BOOKS, _NO_SIZE_CENTS,
                                                settings=off, cash_cents=_NO_SIZE_CENTS,
                                                log=_silent)
        assert refused == "unaffordable"
        # Handed the priced pair all the same, the sizer turns it away and
        # logs nothing, as a run with one k does
        caplog.clear()
        with caplog.at_level(logging.DEBUG):
            assert compute_trade(_no_size_pair(), _NO_SIZE_CENTS, settings=off,
                                 cash_cents=_NO_SIZE_CENTS) is None
        assert caplog.records == []

    def test_each_refusal_logs_the_line_for_a_new_pair_alone(self):
        assert _no_size_problems() == []

    def test_each_of_the_five_returns_is_reached(self, monkeypatch):
        # The cases reach compute_trade's five calls of _log_no_size, one each
        source = inspect.getsource(strategy)
        sites = {call.lineno for call in _calls_to(_def_named(source, "compute_trade"),
                                                   "_log_no_size")}
        assert len(sites) == 5
        reached: dict = {}
        running: list = []
        real = strategy._log_no_size

        def spy(pair, settings, *, level):
            """Note the line of compute_trade that called, under the case being run."""
            reached.setdefault(running[-1], set()).add(sys._getframe(1).f_lineno)
            real(pair, settings, level=level)

        monkeypatch.setattr(strategy, "_log_no_size", spy)
        on = _no_size_settings(True)
        for name, (build, step, fields) in _NO_SIZE_CASES.items():
            running.append(name)
            _sized_at_none(build(None), step, fields, on, False)
        assert all(len(lines) == 1 for lines in reached.values()), reached
        assert {line for lines in reached.values() for line in lines} == sites
        assert len(reached) == 5

    def test_the_check_catches_its_deliberate_mistakes(self, monkeypatch):
        real = strategy._log_no_size

        def fires_with_the_mode_off(pair, settings, *, level):
            """The line with the mode off too, naming the run's k."""
            if strategy.pair_held(pair) is not None:
                return
            text = config.pair_k_text(settings, pair.category, strategy.pair_mid_spread(pair),
                                      gap_days=None)
            logging.log(level, "No size fits %s this run at %s", scanner.pair_full_name(pair),
                        text or f"k {strategy.pair_k(pair, settings):.2f}")

        def for_an_add_on_too(pair, settings, *, level):
            """The line for an add-on as well as its own line."""
            text = config.pair_k_text(settings, pair.category, strategy.pair_mid_spread(pair),
                                      gap_days=None)
            if text is not None:
                logging.log(level, "No size fits %s this run at %s",
                            scanner.pair_full_name(pair), text)

        def always_at_info(pair, settings, *, level):
            """The line at INFO, whatever quiet says."""
            real(pair, settings, level=logging.INFO)

        mistakes = {
            # The sizer reads the run's k (0.3), so the pair sizes and the line is gone
            "the sizer reads the run's k": (
                "pair_k", lambda pair, settings: settings.interval_discount),
            "the line fires with the mode off": ("_log_no_size", fires_with_the_mode_off),
            "the line names the run's k": (
                "pair_k_text", lambda settings, category, mid_spread, model_p=None, *, gap_days: (
                    None if settings.category_k is None
                    else f"k {settings.interval_discount:.2f} ({category!r})")),
            "an add-on gets the line too": ("_log_no_size", for_an_add_on_too),
            "the line ignores quiet": ("_log_no_size", always_at_info),
            "no line at all": ("_log_no_size", lambda pair, settings, *, level: None),
        }
        for name, (target, mistake) in mistakes.items():
            with monkeypatch.context() as patch:
                patch.setattr(strategy, target, mistake)
                assert _no_size_problems(), name

    def test_ast_the_line_reads_the_k_where_the_sizer_does(self):
        # The line names the k pair_k reads, from the same five inputs (the
        # run's settings, the pair's category, its mid spread, its model
        # score and the days between its deadlines), in the one wording a
        # live trim's line uses too
        source = inspect.getsource(strategy)
        [named] = _calls_to(_def_named(source, "_log_no_size"), "pair_k_text")
        [rule] = _calls_to(_def_named(source, "pair_k"), "pair_interval_discount")
        assert [ast.unparse(arg) for arg in named.args] == [
            ast.unparse(arg) for arg in rule.args] == [
            "settings", "getattr(pair, 'category', None)", "pair_mid_spread(pair)"]
        assert [(kw.arg, ast.unparse(kw.value)) for kw in named.keywords] == [
            (kw.arg, ast.unparse(kw.value)) for kw in rule.keywords] == [
            ("model_p", "getattr(pair, 'model_p', None)"),
            ("gap_days", "known_gap_days(pair)")]
        assert strategy.pair_k_text is config.pair_k_text
        assert seller.pair_k_text is config.pair_k_text
