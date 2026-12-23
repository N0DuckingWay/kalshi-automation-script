"""Tests for config.py fee helpers, the score pairs are ranked by
(expected_monthly_return), the time-series probability model, the
leg-side tuple, the deadline-gap tier (with the backtest's spread band and
tier-floors switch), the live toggles (LiveSettings and its helpers), the
per-category k table (its cells and bands, its JSON and its one loader of
text), the k rule that reads a pair's k from it and the words a log line
names that k and its source in (pair_k_text), the saved
live defaults (their file's reader and writer, the seed, and the comparison of
two sets of defaults), the backtest's weekly entry checkpoint (ScheduledRun),
the live scheduler's daily run times (DailyRuns), the wait
before a Kelly trim (rebalance_rested, rebalance_min_days, trade_day), the values
config.py ships, conftest's apply_pre_toggle_defaults, the V2 order path's
self-trade-prevention value, the startup check that refuses any order path but
"v2" (order_api_version_error), the order-write pacer's budget, the live-run
lock's exit code, file and waits, the pair database's file, format, start
date, windows and quote age limit (with the files git leaves out for it) and
its writer's candle cache and insert batch sizes, and PROJECT_ROOT."""
import ast
import dataclasses
import enum
import importlib
import importlib.util
import inspect
import json
import logging
import math
import numbers
import os
import pathlib
import random
import re
import sys
import threading
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from decimal import Decimal
from fractions import Fraction
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
import pytest

from kalshi_betting import backtester, config, scanner
from kalshi_betting.config import (
    MAX_DEADLINE_GAP_DAYS,
    MIN_PRICE_DIFF_LONG_GAP,
    MIN_PRICE_DIFF_SHORT_GAP,
    PRICE_EPSILON,
    PROJECT_ROOT,
    SCHEDULED_RUN,
    SCHEDULER_RUN_TIMES,
    SHORT_DEADLINE_GAP_DAYS,
    SPREAD_ABOVE_CEILING,
    SPREAD_BELOW_FLOOR,
    SPREAD_NOT_POSITIVE,
    TAKER_FEE_RATE,
    TIME_SERIES_LEG_SIDES,
    DailyRuns,
    LiveSettings,
    ScheduledRun,
    expected_monthly_return,
    fee_leg_exact,
    fee_per_pair_approx,
    held_pair_fraction,
    kelly_budget,
    leg_cash_cents,
    live_settings,
    max_affordable_pairs,
    max_kelly_fraction,
    min_price_diff_for_gap,
    pair_size_cap,
    time_series_mid_spread,
    time_series_profit_prob,
    time_series_spread_refusal,
)
from kalshi_betting.scanner import leg_prices
from kalshi_betting.strategy import compute_trade

from . import claude_docs

# Modules, never their Test* classes, which pytest would collect twice here
from . import test_backtester as _tb
from . import test_scanner as _ts
from .conftest import apply_pre_toggle_defaults, make_k_by_days, make_k_table, make_model_pin


def _settings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75, size_cap=0.20,
              exclude_categories=None, exclude_tags=None, rebalance=False,
              min_price_move=None, rebalance_min_days_to_maturity=None,
              rebalance_wait_days=7, sell_at=None, sell_min_days=None,
              buy_min_days_to_close=None, category_k=None, model=None,
              pair_choice="widest", k_by_days=None):
    """A LiveSettings with every toggle named, defaulting to the pre-toggle
    values conftest's apply_pre_toggle_defaults pins (no rebalancing, a
    7-day wait after a trade, no selling, no "Skip if closing within",
    per-category k off, model mode off, the "Widest gap" pair choice, K by
    days off)."""
    return LiveSettings(tier_floors=tier_floors, spread_band=spread_band,
                        interval_discount=interval_discount, size_cap=size_cap,
                        exclude_categories=exclude_categories, exclude_tags=exclude_tags,
                        rebalance=rebalance, min_price_move=min_price_move,
                        rebalance_min_days_to_maturity=rebalance_min_days_to_maturity,
                        rebalance_wait_days=rebalance_wait_days,
                        sell_at=sell_at, sell_min_days=sell_min_days,
                        buy_min_days_to_close=buy_min_days_to_close, category_k=category_k,
                        model=model, pair_choice=pair_choice, k_by_days=k_by_days)


# A model pin (model mode) of each part: the kind, the file's bare name and its
# SHA-256, the file named for the kind and the digest's first 8 digits
_PIN_DIGEST = "1a2b3c4d" + "e" * 56
_PIN_FILE = "xgboost-20261216T093000Z-1a2b3c4d.joblib"


def _pin(kind="xgboost", file=_PIN_FILE, digest=_PIN_DIGEST):
    """A ModelPin, valid unless a part is changed."""
    return config.ModelPin(kind=kind, file=file, digest=digest)


def _model_settings(pin=None, **changes):
    """Settings in model mode: _settings at the toggles model mode holds fixed
    (MODEL_FIXED_TOGGLES), with a pin, then changes applied."""
    return _settings(**{**config.MODEL_FIXED_TOGGLES, "model": pin or _pin(), **changes})


# An origin as read_saved_live_defaults writes it: any origin but config.py's
# means the toggles are the saved live defaults
_SAVED_ORIGIN = "live_defaults.json, saved 2026-09-27T21:05:13Z"


class TestProjectRoot:
    def test_resolves_to_repo_root(self):
        assert (PROJECT_ROOT / "kalshi_betting" / "config.py").exists()

    def test_derived_from_file_not_hardcoded(self):
        # PROJECT_ROOT must track config.py's actual location (two levels up:
        # kalshi_betting/config.py -> kalshi_betting/ -> repo root), not a
        # hardcoded absolute path baked in at some point in time.
        assert PROJECT_ROOT == pathlib.Path(config.__file__).resolve().parent.parent


class TestPackagingGuards:
    def test_no_shadow_requirements_file(self):
        # A second dependency list inside the package once pinned the SDK to
        # 3.13.0 — the exact version whose metadata requires Python >= 3.13 and
        # breaks `pip install -e ".[dev]"` on 3.11. pyproject.toml is the single
        # source of truth; this guards against the shadow file reappearing.
        assert not (PROJECT_ROOT / "kalshi_betting" / "requirements.txt").exists()

    def test_sdk_pin_is_3_2_0(self):
        # kalshi-python-sync must stay pinned at 3.2.0: every newer release
        # requires Python >= 3.13, which breaks install (and CI) on 3.11.
        import tomllib

        with open(PROJECT_ROOT / "pyproject.toml", "rb") as fh:
            pyproject = tomllib.load(fh)
        deps = pyproject["project"]["dependencies"]
        sdk_pins = [d for d in deps if d.startswith("kalshi-python-sync")]
        assert sdk_pins == ["kalshi-python-sync==3.2.0"]


class TestFeeLegExact:
    def test_ceiling_rounding(self):
        # ceil(0.07 * 1 * 0.5 * 0.5 * 100) = ceil(1.75) = 2 → 0.02
        assert fee_leg_exact(1, 0.5) == 0.02

    def test_large_n(self):
        # The TRUE fee is exactly 175¢ (0.07 * 100 * 0.5 * 0.5 * 100 = 175).
        # Binary float noise (175.00000000000003) must NOT bump the ceiling to
        # 176¢ — fee_leg_exact rounds before applying the ceiling, matching the
        # fee Kalshi actually charges.
        assert fee_leg_exact(100, 0.5) == 1.75

    def test_minimum_fee_one_cent(self):
        # At extreme prices, fee rounds up to at least 0.01
        assert fee_leg_exact(1, 0.01) == 0.01

    def test_formula_matches_definition(self):
        # Expected mirrors the definition ceil(rate*n*p*(1-p)*100)/100 computed
        # on the true value — round before ceil so float noise on exact-cent
        # amounts (e.g. n=20, p=0.5 → 35¢) doesn't inflate the expectation.
        for n in [1, 5, 20]:
            for p in [0.1, 0.3, 0.5, 0.7, 0.9]:
                expected = math.ceil(round(TAKER_FEE_RATE * n * p * (1 - p) * 100, 6)) / 100
                assert fee_leg_exact(n, p) == pytest.approx(expected)

    def test_symmetric_in_price(self):
        # fee_leg_exact(n, p) == fee_leg_exact(n, 1-p) because p*(1-p) is symmetric
        assert fee_leg_exact(10, 0.3) == fee_leg_exact(10, 0.7)
        assert fee_leg_exact(10, 0.2) == fee_leg_exact(10, 0.8)


class TestFeePairApprox:
    def test_formula_matches_definition(self):
        price_a, price_b = 0.35, 0.45
        expected = TAKER_FEE_RATE * (price_a * (1 - price_a) + price_b * (1 - price_b))
        assert fee_per_pair_approx(price_a, price_b) == pytest.approx(expected)

    def test_is_underestimate_vs_exact(self):
        # The approximation should be <= the sum of two exact leg fees at n=1,
        # because ceiling rounding always rounds up.
        for price_a, price_b in [(0.3, 0.4), (0.2, 0.5), (0.45, 0.35)]:
            approx = fee_per_pair_approx(price_a, price_b)
            exact_sum = fee_leg_exact(1, price_a) + fee_leg_exact(1, price_b)
            assert approx <= exact_sum + 1e-9, (
                f"approx {approx} > exact {exact_sum} for price_a={price_a} price_b={price_b}"
            )

    def test_symmetric(self):
        assert fee_per_pair_approx(0.3, 0.4) == pytest.approx(fee_per_pair_approx(0.4, 0.3))

    def test_side_agnostic_keyword_names(self):
        # The parameters are leg-neutral (price_a/price_b): a time-series pair
        # is priced on (pA, nB), and the names do not say which leg is which
        assert fee_per_pair_approx(price_a=0.30, price_b=0.40) == pytest.approx(
            fee_per_pair_approx(0.30, 0.40)
        )


class TestExpectedMonthlyReturn:
    """expected_monthly_return is what a pair is expected to earn on the money
    it puts at risk, scaled to 30 days: chance it pays / (what its two
    contracts cost + their fees) - 1, times 30, over the days until the later
    contract closes, counted as at least 1."""

    @pytest.mark.parametrize("gap, if_it_wins, expected", [
        (0.30, 0.36, 0.02), (0.40, 0.58, 0.06), (0.60, 1.33, 0.18), (0.80, 3.48, 0.54)])
    def test_worked_example(self, gap, if_it_wins, expected):
        # The earlier contract's middle price is 8 cents and each market has 2
        # cents between its buy and sell prices, at k 0.80. A 30-day pair's
        # monthly figure is its figure per trade
        yes_ask_a = 0.08 + 0.01
        no_ask_b = 1.0 - (0.08 + gap) + 0.01
        cost = yes_ask_a + no_ask_b
        fee = fee_per_pair_approx(yes_ask_a, no_ask_b)
        chance = time_series_profit_prob(gap, k=0.80)
        score = expected_monthly_return(chance, cost, fee, 30)
        assert round(score, 2) == expected
        assert score == pytest.approx(chance / (cost + fee) - 1.0)
        # The profit on the trade's cost if it wins, which is far larger and
        # says nothing of how often it wins
        assert round((1.0 - cost - fee) / cost, 2) == if_it_wins

    def test_is_scaled_to_thirty_days(self):
        month = expected_monthly_return(0.8, 0.70, 0.02, 30)
        assert month == pytest.approx(0.8 / 0.72 - 1.0)
        assert expected_monthly_return(0.8, 0.70, 0.02, 15) == pytest.approx(2 * month)
        assert expected_monthly_return(0.8, 0.70, 0.02, 90) == pytest.approx(month / 3)

    @pytest.mark.parametrize("days", [1, 0, -4])
    def test_counts_at_least_one_day(self, days):
        # A pair closing today, or whose close has just passed, reads as one
        # day: never a division by zero, never a flipped sign
        assert expected_monthly_return(0.8, 0.70, 0.02, days) == pytest.approx(
            30 * (0.8 / 0.72 - 1.0))

    def test_is_above_zero_exactly_when_the_kelly_share_is(self):
        # The sizer's share before any cap is (b*p - (1 - p)) / b, with
        # b = (1 - cost - fee) / (cost + fee). Random prices, chances and days
        rng = random.Random(20261223)
        signs = {True: 0, False: 0}
        for _ in range(20_000):
            price_a, price_b = rng.uniform(0.01, 0.98), rng.uniform(0.01, 0.98)
            fee = fee_per_pair_approx(price_a, price_b)
            cost = price_a + price_b
            if cost + fee >= 1.0:
                # Nothing is won even when it pays: the sizer refuses it first
                continue
            chance = rng.uniform(0.0, 1.0)
            b = (1.0 - cost - fee) / (cost + fee)
            kelly = (b * chance - (1.0 - chance)) / b
            if abs(kelly) < 1e-9:
                continue
            score = expected_monthly_return(chance, cost, fee, rng.randint(1, 400))
            assert (score > 0.0) == (kelly > 0.0), (price_a, price_b, chance)
            signs[kelly > 0.0] += 1
        # Both signs were really tried
        assert min(signs.values()) > 1_000, signs

    def test_a_higher_fee_lowers_it(self):
        # Each contract's own fee multiplier reaches the score through the fee
        full = fee_per_pair_approx(0.30, 0.40)
        half = fee_per_pair_approx(0.30, 0.40, multiplier_a=0.5, multiplier_b=0.5)
        assert half < full
        assert (expected_monthly_return(0.8, 0.70, half, 30)
                > expected_monthly_return(0.8, 0.70, full, 30))

    def test_can_prefer_a_narrower_gap_that_pays_sooner(self):
        wide = expected_monthly_return(0.60, 0.51, 0.02, 90)
        narrow = expected_monthly_return(0.76, 0.71, 0.02, 7)
        assert narrow > wide > 0.0


def _two_midpoints(yes_ask_a, no_ask_a, yes_ask_b, no_ask_b):
    """mid B - mid A, each midpoint taken the plain way: (YES ask + YES bid) / 2,
    the YES bid being 1 - the NO ask."""
    mid_a = (yes_ask_a + (1.0 - no_ask_a)) / 2.0
    mid_b = (yes_ask_b + (1.0 - no_ask_b)) / 2.0
    return mid_b - mid_a


class TestTimeSeriesMidSpread:
    """time_series_mid_spread is the later market's midpoint minus the earlier
    one's, a midpoint being halfway between a market's YES ask and its YES
    bid (1 - its NO ask). It is computed as the ask gap less half the
    difference in the two books' widths (a width being YES ask + NO ask - 1),
    so on books with no width it is the ask gap to the last bit whenever the
    two YES ask + NO ask sums are the same float, and within float noise of
    it otherwise. A missing YES bid (a NO ask of 1.0) puts that market's
    midpoint at half its YES ask."""

    def test_equals_the_ask_gap_on_every_complementary_cent_book(self):
        # Every pair of whole-cent YES asks pA < pB, each market's NO ask its
        # complement: each book's YES ask + NO ask is exactly 1.0 in floating
        # point, so the mid spread is the ask gap to the last bit (the plain
        # two-midpoint form is not, on some)
        checked = plain = 0
        for i in range(1, 100):
            for j in range(i + 1, 100):
                pA, pB = i / 100, j / 100
                nA, nB = (100 - i) / 100, (100 - j) / 100
                assert pA + nA == 1.0 and pB + nB == 1.0, (pA, pB)
                assert time_series_mid_spread(pA, nA, pB, nB) == pB - pA, (pA, pB)
                plain += _two_midpoints(pA, nA, pB, nB) == pB - pA
                checked += 1
        assert checked == 4851
        assert plain < checked

    def test_books_with_no_width_built_as_the_book_reader_builds_them(self):
        # Each ask taken as the book reader takes it, 1 - the other side's
        # bid: a YES bid at i cents and a NO bid at 100 - i cents give a book
        # with no width, but its YES ask + NO ask need not come to exactly
        # 1.0. Where the two books' sums are the same float the mid spread is
        # the ask gap to the last bit; where they are not, it is within about
        # 1e-16 of it
        def quotes(i):
            return 1.0 - float(f"{(100 - i) / 100:.4f}"), 1.0 - float(f"{i / 100:.4f}")

        same_sum = other_sum = 0
        for i in range(1, 100):
            for j in range(i + 1, 100):
                (pA, nA), (pB, nB) = quotes(i), quotes(j)
                spread = time_series_mid_spread(pA, nA, pB, nB)
                if pA + nA == pB + nB:
                    assert spread == pB - pA, (i, j)
                    same_sum += 1
                else:
                    assert abs(spread - (pB - pA)) <= 1.2e-16, (i, j)
                    other_sum += 1
        # Both kinds occur, so both branches above are exercised
        assert same_sum + other_sum == 4851
        assert same_sum and other_sum

    def test_matches_the_two_midpoints_on_random_quotes(self):
        # Any four 4-decimal quotes, crossed books included: the same number
        # as mid B - mid A, to float noise
        rng = random.Random(20261006)
        for _ in range(20_000):
            quotes = [round(rng.uniform(0.0001, 0.9999), 4) for _ in range(4)]
            assert abs(time_series_mid_spread(*quotes) - _two_midpoints(*quotes)) <= 1e-15, quotes

    def test_a_wider_later_book_makes_the_ask_gap_overstate_it(self):
        # A: YES ask 0.30, NO ask 0.72 (YES bid 0.28, midpoint 0.29, width 0.02).
        # B: YES ask 0.62, NO ask 0.42 (YES bid 0.58, midpoint 0.60, width 0.04).
        # The ask gap is 0.32; half the extra 0.02 of B's width comes off it
        assert time_series_mid_spread(0.30, 0.72, 0.62, 0.42) == pytest.approx(0.31)

    def test_no_yes_bid_puts_the_earlier_midpoint_at_half_its_yes_ask(self):
        # A NO ask of 1.0 stands for no YES bid (a bid of 0): mid A = its YES ask / 2
        for pA, pB, nB in ((0.30, 0.60, 0.42), (0.21, 0.55, 0.47), (0.05, 0.31, 0.70)):
            mid_b = (pB + (1.0 - nB)) / 2.0
            assert time_series_mid_spread(pA, 1.0, pB, nB) == pytest.approx(
                mid_b - pA / 2.0, abs=1e-15)


class TestTimeSeriesProfitProb:
    """p = 1 - k * max(0, spread): one minus the believed fraction k of the
    market-implied probability that the event first happens between the two
    deadlines (the single loss cell of a YES-on-earlier / NO-on-later pair),
    read at the midpoints (the mid spread, time_series_mid_spread; DR-78)."""

    @pytest.mark.usefixtures("pre_toggle_defaults")
    def test_flow_through_fixture(self):
        # A mid spread of 0.30 → p = 1 - 0.75 * 0.30 = 0.775 (k 0.75, pre-toggle)
        assert time_series_profit_prob(0.30) == pytest.approx(0.775)

    def test_matches_definition_from_constant(self):
        for spread in (0.15, 0.30, 0.15, 0.40):
            expected = 1.0 - config.TIME_SERIES_INTERVAL_PROB_DISCOUNT * spread
            assert time_series_profit_prob(spread) == pytest.approx(expected)

    def test_it_reads_the_mid_spread_not_the_ask_gap(self):
        # The model takes the spread it is handed: a later book 0.10 wide puts
        # the mid spread 0.05 under the YES-ask gap, and p reads the former
        spread = time_series_mid_spread(0.30, 0.70, 0.60, 0.50)
        assert spread == pytest.approx(0.25)
        assert time_series_profit_prob(spread, k=0.80) == pytest.approx(0.80)
        assert time_series_profit_prob(spread, k=0.80) != pytest.approx(
            1.0 - 0.80 * (0.60 - 0.30))

    def test_clamps_to_one_when_earlier_is_pricier(self):
        # A spread at or below zero (the later midpoint not above the earlier)
        # would model as riskless, never as p > 1: which is why the sizer never
        # asks with one (scanner.pair_mid_spread refuses it)
        assert time_series_profit_prob(-0.30) == 1.0
        assert time_series_profit_prob(0.0) == 1.0

    def test_discount_of_one_is_market_implied(self, monkeypatch):
        # k = 1 takes the market at face value: p = 1 - spread. Under this
        # model Kelly is <= 0 for every pair (see test_strategy's parity class).
        monkeypatch.setattr(config, "TIME_SERIES_INTERVAL_PROB_DISCOUNT", 1.0)
        assert time_series_profit_prob(0.30) == pytest.approx(0.70)

    def test_discount_of_zero_ignores_the_gap(self, monkeypatch):
        monkeypatch.setattr(config, "TIME_SERIES_INTERVAL_PROB_DISCOUNT", 0.0)
        assert time_series_profit_prob(0.30) == 1.0

    def test_discount_constant_value_and_range(self):
        # Pinned so a retune is visible in review; within (0, 1], the range
        # LiveSettings accepts
        assert config.TIME_SERIES_INTERVAL_PROB_DISCOUNT == 0.80
        assert 0.0 < config.TIME_SERIES_INTERVAL_PROB_DISCOUNT <= 1.0

    @pytest.mark.usefixtures("pre_toggle_defaults")
    def test_explicit_k_overrides_the_constant(self):
        # The backtester's calibration sweep passes one k per simulation; the
        # override must win over the config constant — 1 - 0.50 * 0.30 = 0.85 —
        # without mutating it, since the live sizer keeps reading it.
        assert time_series_profit_prob(0.30, k=0.50) == pytest.approx(0.85)
        assert time_series_profit_prob(0.30, k=1.0) == pytest.approx(0.70)
        assert config.TIME_SERIES_INTERVAL_PROB_DISCOUNT == 0.75

    def test_k_none_is_identical_to_omitting_it(self):
        # k=None reads the config constant, so the backtest's default point
        # prices exactly as live sizing does at config.py's k
        for spread in (0.15, 0.30, 0.15, -0.30):
            assert time_series_profit_prob(spread, k=None) == time_series_profit_prob(spread)

    def test_constant_read_at_call_time_and_only_when_k_is_omitted(self, monkeypatch):
        # The None sentinel must resolve inside the body rather than binding at
        # def time: a monkeypatched constant still governs an override-free
        # call (1 - 0.50 * 0.30 = 0.85)...
        monkeypatch.setattr(config, "TIME_SERIES_INTERVAL_PROB_DISCOUNT", 0.50)
        assert time_series_profit_prob(0.30) == pytest.approx(0.85)
        # ...and is ignored entirely once k is supplied (1 - 0.75 * 0.30)
        assert time_series_profit_prob(0.30, k=0.75) == pytest.approx(0.775)


class TestLegSideTuples:
    def test_time_series_buys_yes_on_earlier_no_on_later(self):
        assert TIME_SERIES_LEG_SIDES == ("yes", "no")

    def test_the_time_series_sides_have_exactly_one_no_leg(self):
        # The trader submits "the NO leg" first and unwinds it, so the sides
        # must hold exactly one, and one YES leg to hedge it
        assert sorted(TIME_SERIES_LEG_SIDES) == ["no", "yes"]


class TestV2SelfTradePrevention:
    def test_is_one_of_the_two_values_the_endpoint_accepts(self):
        # The V2 create-order endpoint requires self_trade_prevention_type and
        # accepts only these two values; any other is rejected with HTTP 400
        assert config.V2_SELF_TRADE_PREVENTION_TYPE in {"taker_at_cross", "maker"}


class TestOrderApiVersionError:
    """config.order_api_version_error, the startup check main.py and
    v2_probe run: exactly the str "v2" passes, and any other value gets a
    message that names it and points only at "v2"."""

    # Values the check must refuse
    _REFUSED = ["legacy", "V2", " v2", "v2 ", "", None, 2, b"v2"]

    def test_the_shipped_value_is_v2_and_passes(self):
        assert config.ORDER_API_VERSION == "v2"
        assert config.order_api_version_error() is None

    @pytest.mark.parametrize("value", _REFUSED, ids=repr)
    def test_any_other_value_is_refused_by_name(self, monkeypatch, value):
        monkeypatch.setattr(config, "ORDER_API_VERSION", value)
        message = config.order_api_version_error()
        assert isinstance(message, str) and message
        assert "\n" not in message
        assert repr(value) in message
        assert '"v2"' in message
        assert config.V2_ORDER_PATH in message

    @pytest.mark.parametrize("value", _REFUSED, ids=repr)
    def test_the_message_never_names_another_value_to_switch_to(self, monkeypatch, value):
        monkeypatch.setattr(config, "ORDER_API_VERSION", value)
        message = config.order_api_version_error()
        # Apart from the refused value, the only quoted value and the only
        # suggested setting in the message are "v2"
        rest = message.replace(repr(value), "", 1)
        assert re.findall(r'"([^"]*)"', rest) == ["v2", "v2"]
        assert re.findall(r"ORDER_API_VERSION\s*=+\s*(\S+)", rest) == ['"v2"']
        # "legacy" appears once, naming the retired endpoint, and the message
        # ends on the fix
        prefix = f"config.ORDER_API_VERSION is {value!r}, "
        assert message.startswith(prefix)
        assert message[len(prefix):].lower().count("legacy") == 1
        assert message.endswith('Set ORDER_API_VERSION = "v2" in config.py.')

    def test_it_reads_the_setting_at_call_time(self, monkeypatch):
        monkeypatch.setattr(config, "ORDER_API_VERSION", "legacy")
        assert "'legacy'" in config.order_api_version_error()
        monkeypatch.setattr(config, "ORDER_API_VERSION", "v2")
        assert config.order_api_version_error() is None

    def test_a_str_subclass_equal_to_v2_is_refused(self, monkeypatch):
        # Only the exact str type passes
        class Named(str):
            pass

        monkeypatch.setattr(config, "ORDER_API_VERSION", Named("v2"))
        assert config.order_api_version_error() is not None

    # A source scan for text that sets ORDER_API_VERSION to "legacy".
    # _JOIN_STRINGS joins string literals split across lines (and escaped
    # quotes are read as plain quotes); _SETS_TO_LEGACY finds the name
    # ORDER_API_VERSION followed within 60 characters by a quoted legacy
    _JOIN_STRINGS = re.compile(r"""(["'])[ \t]*\n[ \t]*[rbfuRBFU]{0,2}\1""")
    _SETS_TO_LEGACY = re.compile(r"""ORDER_API_VERSION\b[\s\S]{0,60}?["']legacy["']""",
                                 re.IGNORECASE)

    # Source-text shapes (comments, docstrings and split string literals)
    # that the scan must catch
    _REMEDY_SHAPES = (
        '    FAILS, set config.ORDER_API_VERSION = "legacy" to hold the bot on the\n',
        '    decision to keep ORDER_API_VERSION = "v2" (or to flip it to "legacy").\n',
        r'            "*** CHECK THE ACCOUNT. *** Set config.ORDER_API_VERSION = \"legacy\" to hold "'
        '\n            "the bot on the legacy order path."\n',
        '            "would add to this exposure. *** FLATTEN THE POSITION MANUALLY. *** "\n'
        """            'Set config.ORDER_API_VERSION = "legacy" to hold the bot on the legacy path.'\n""",
        '            f"{final}; None means the lookup failed). *** CHECK THE ACCOUNT MANUALLY. *** "\n'
        """            'Set config.ORDER_API_VERSION = "legacy" to hold the bot on the legacy path.'\n""",
        '        print(\n'
        """            'Set config.ORDER_API_VERSION = "legacy" to hold the bot on the legacy order '\n"""
        '            "path. Both --step no-mapping and --step unfillable-ask have to PASS before "\n',
        '        fully intact and unmodified so flipping ORDER_API_VERSION back to\n'
        '        "legacy" is an instant, code-free rollback if the V2 mapping misbehaves\n',
        '        automatically on a state we cannot model. Remedy: set\n'
        '        config.ORDER_API_VERSION = "legacy", the instant rollback to the\n',
        '        " must flatten this account position; set config.ORDER_API_VERSION ="\n'
        r'        " \"legacy\" to revert to the proven order path.",'
        '\n',
        '            # path is in use (ORDER_API_VERSION="legacy") a pair spanning\n',
    )

    @classmethod
    def _legacy_settings(cls, text: str) -> list[str]:
        """Every place `text` names ORDER_API_VERSION and then, within 60
        characters, a quoted legacy, after joining split string literals."""
        joined = cls._JOIN_STRINGS.sub("", text).replace('\\"', '"').replace("\\'", "'")
        return [m.group(0) for m in cls._SETS_TO_LEGACY.finditer(joined)]

    def test_the_scan_catches_every_shape_the_package_has_used(self):
        # Each sample is caught; an unquoted mention of the retired endpoint
        # is not
        for sample in self._REMEDY_SHAPES:
            assert self._legacy_settings(sample), sample
        for sample in ('ORDER_API_VERSION = "legacy"', "ORDER_API_VERSION='legacy'",
                       'ORDER_API_VERSION == "legacy"', 'order_api_version = "LEGACY"',
                       'flip ORDER_API_VERSION back to\n    "legacy"'):
            assert self._legacy_settings(sample), sample
        # The retired endpoint may still be named, unquoted, beside the switch
        assert not self._legacy_settings(
            'config.ORDER_API_VERSION is None: Kalshi retired the legacy endpoint'
        )

    def test_no_source_text_sets_the_switch_to_legacy(self):
        # No file in the package, comments and docstrings included, tells
        # anyone to set ORDER_API_VERSION to "legacy": that path does not exist
        package = PROJECT_ROOT / "kalshi_betting"
        hits = []
        for path in sorted(package.rglob("*.py")):
            hits += [f"{path.name}: {found!r}"
                     for found in self._legacy_settings(path.read_text(encoding="utf-8"))]
        assert hits == []

class TestOrderWriteBudget:
    """trader's write pacer, built from ORDER_WRITES_PER_SECOND and
    ORDER_WRITE_BURST, must stay inside the account's write budget, or the
    exchange answers the excess with HTTP 429 and does not process it."""

    # Kalshi's Basic usage tier: a write bucket of 100 tokens that refills at
    # 100 tokens a second, and an order or transfer POST costs 10 tokens.
    BASIC_TIER_WRITE_BUCKET_CAPACITY = 100
    BASIC_TIER_WRITE_REFILL_PER_SECOND = 100
    TOKENS_PER_WRITE = 10

    def test_the_burst_fits_the_basic_tier_bucket(self):
        assert (config.ORDER_WRITE_BURST * self.TOKENS_PER_WRITE
                <= self.BASIC_TIER_WRITE_BUCKET_CAPACITY)

    def test_the_rate_fits_the_basic_tier_refill(self):
        assert (config.ORDER_WRITES_PER_SECOND * self.TOKENS_PER_WRITE
                <= self.BASIC_TIER_WRITE_REFILL_PER_SECOND)

    def test_the_pacer_admits_writes_at_all(self):
        # A pair's NO leg takes two places at once (its own and one held for
        # its YES leg), and trader._WritePacer refuses a smaller burst at import
        assert config.ORDER_WRITE_BURST >= 2
        assert config.ORDER_WRITES_PER_SECOND > 0


class TestLiveRunLockSettings:
    """The exit code a run stopped by the live-run lock returns, and where the
    lock lives. tests/conftest.py points config.LIVE_RUN_LOCK_FILE and the
    waits elsewhere for every test, so the shipped values are read from a
    fresh load of config.py."""

    @staticmethod
    def _config_as_shipped(monkeypatch):
        """
        Load config.py afresh, under a name of its own, with no test's patches.

        Args:
            monkeypatch (pytest.MonkeyPatch): Removes the fresh module from
                sys.modules afterwards.

        Returns:
            module: A second copy of config.py, as it ships.
        """
        spec = importlib.util.spec_from_file_location("_config_as_shipped", config.__file__)
        fresh = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, fresh)
        spec.loader.exec_module(fresh)
        return fresh

    def test_run_in_progress_is_an_exit_code_of_its_own(self):
        codes = {name: getattr(config, name) for name in dir(config)
                 if name.startswith("EXIT_")}
        assert config.EXIT_RUN_IN_PROGRESS == 50
        assert list(codes.values()).count(config.EXIT_RUN_IN_PROGRESS) == 1
        # Not the interpreter's crash code or argparse's usage-error code
        assert config.EXIT_RUN_IN_PROGRESS not in (1, 2)

    def test_the_shipped_lock_is_in_the_home_folder(self, monkeypatch):
        shipped = self._config_as_shipped(monkeypatch)
        # One lock for every checkout and worktree trading the account
        assert shipped.LIVE_RUN_LOCK_FILE == (
            pathlib.Path.home() / ".kalshi_betting" / "live_run.lock")
        assert not shipped.LIVE_RUN_LOCK_FILE.is_relative_to(shipped.PROJECT_ROOT)
        # Not vacuous: this test itself sees conftest's redirect
        assert config.LIVE_RUN_LOCK_FILE != shipped.LIVE_RUN_LOCK_FILE

    def test_the_shipped_wait_rides_out_a_check_and_is_far_shorter_than_a_run(
        self, monkeypatch,
    ):
        shipped = self._config_as_shipped(monkeypatch)
        assert 0 < shipped.LIVE_RUN_LOCK_POLL_SECONDS < shipped.LIVE_RUN_LOCK_WAIT_SECONDS
        # Several tries within the wait, and a small part of the job timeout
        assert shipped.LIVE_RUN_LOCK_WAIT_SECONDS >= 10 * shipped.LIVE_RUN_LOCK_POLL_SECONDS
        assert shipped.LIVE_RUN_LOCK_WAIT_SECONDS * 100 < shipped.SCHEDULER_JOB_TIMEOUT_SECONDS


class TestDefaultsServerCheckoutWait:
    """How long a start that finds the defaults server's port taken waits for the answer."""

    def test_the_wait_outlasts_two_idle_browser_connections(self):
        # The running server answers one connection at a time and holds a
        # connection that sends nothing for DEFAULTS_SERVER_SOCKET_TIMEOUT_SECONDS,
        # so the question must be able to wait behind two such connections
        assert (config.DEFAULTS_SERVER_CHECKOUT_TIMEOUT_SECONDS
                > 2 * config.DEFAULTS_SERVER_SOCKET_TIMEOUT_SECONDS)
        # Short enough that a listener that never answers is refused promptly
        assert config.DEFAULTS_SERVER_CHECKOUT_TIMEOUT_SECONDS <= 30


class TestDefaultsServerTradingPage:
    """The constants the defaults server's trading page reads: who may frame it, the backtest
    page's names file, and the choices its Spread band and Size cap menus offer."""

    def test_only_the_live_dashboard_s_tab_page_may_frame_it(self):
        assert config.LIVE_DASHBOARD_ORIGINS == ("http://127.0.0.1:8766",
                                                 "http://localhost:8766")
        # The tab page's own port, under both of its names; never the backtest
        # page's port, nor the defaults server's own
        ports = {origin.rsplit(":", 1)[1] for origin in config.LIVE_DASHBOARD_ORIGINS}
        assert ports == {str(config.LIVE_DASHBOARD_PORT)}
        assert str(config.LIVE_BACKTEST_PORT) not in ports
        assert str(config.DEFAULTS_SERVER_PORT) not in ports

    def test_the_names_file(self):
        assert config.BACKTEST_FILTER_NAMES_FILENAME == "backtest_filter_names.json"
        assert config.BACKTEST_FILTER_NAMES_FORMAT == "backtest-filter-names-v1"
        assert config.BACKTEST_FILTER_NAMES_MAX_BYTES == 1_048_576
        # Ignored by git, as every file a backtest build writes beside its page
        ignored = (pathlib.Path(config.PROJECT_ROOT) / ".gitignore").read_text(encoding="utf-8")
        assert f"/{config.BACKTEST_FILTER_NAMES_FILENAME}" in ignored.splitlines()

    def test_the_longest_query_the_trading_tab_carries(self):
        # The tighter of the server's two limits on GET /confirm?<query>: its
        # own on the path (65,536 bytes less "/confirm?") and its HTTP
        # layer's on the request line (65,536 bytes less the rest of the line)
        assert config.TRADING_QUERY_MAX_BYTES == min(
            config.DEFAULTS_SERVER_MAX_REQUEST_BYTES - len("/confirm?"),
            config.DEFAULTS_SERVER_REQUEST_LINE_MAX_BYTES - len("GET /confirm? HTTP/1.1\r\n"))
        assert config.TRADING_QUERY_MAX_BYTES == 65_512
        # No limit on scanning the backtest page for a marker: the defaults
        # server never reads that page
        assert not hasattr(config, "DASHBOARD_MARKER_SCAN_BYTES")

    def test_the_spread_bands_are_the_backtest_s_grid(self):
        bands = config.DEFAULTS_SERVER_SPREAD_BANDS
        assert bands == tuple((lo, hi) for lo in config.SPREAD_BAND_SWEEP_FLOORS
                              for hi in config.SPREAD_BAND_SWEEP_CEILINGS if lo < hi)
        assert len(bands) == len(set(bands)) == 36
        # Each is a band LiveSettings takes, unchanged
        for band in bands:
            assert _settings(spread_band=band).spread_band == band

    def test_the_size_caps_are_the_backtest_s_grid_as_live_settings_stores_them(self):
        caps = config.DEFAULTS_SERVER_SIZE_CAPS
        assert caps == backtester.SIZE_CAP_SWEEP
        assert caps[0] == config.SIZE_CAP_STEP and caps[-1] == 1.0 and len(caps) == 20
        for cap in caps:
            assert _settings(size_cap=cap).size_cap == cap


class TestKTableFileName:
    """The file the backtest page writes its per-category k table to, beside itself."""

    def test_the_name_and_its_gitignore_line(self):
        assert config.K_TABLE_FILENAME == "k_table.json"
        # Ignored by git, as every file a backtest build writes beside its
        # page, listed after the names file
        ignored = (pathlib.Path(config.PROJECT_ROOT) / ".gitignore").read_text(
            encoding="utf-8").splitlines()
        assert f"/{config.K_TABLE_FILENAME}" in ignored
        assert (ignored.index(f"/{config.K_TABLE_FILENAME}")
                > ignored.index(f"/{config.BACKTEST_FILTER_NAMES_FILENAME}"))
        # ... and so are the temporary files each of the two is written to
        # before it is renamed into place (".<name>.<process id>.tmp")
        for name in (config.K_TABLE_FILENAME, config.BACKTEST_FILTER_NAMES_FILENAME):
            assert f"/.{name}.*.tmp" in ignored


class TestModelRowWeights:
    """How much each training row counts, and the weighting test's own folder."""

    def test_the_choices_and_the_shipped_numbers(self):
        # "hour" comes first: model_lab reads the first choice as the one that
        # weights nothing
        assert config.MODEL_ROW_WEIGHT_CHOICES == (
            "hour", "pair_planned", "pair_event_root", "pair_event", "pair_capped", "pair_leaf")
        assert config.MODEL_ROW_WEIGHTS in config.MODEL_ROW_WEIGHT_CHOICES
        assert config.MODEL_WEIGHT_MIN_LIFE_HOURS == 24
        assert config.MODEL_PAIR_ROW_CAP == 16

    def test_the_file_format_did_not_change_with_them(self):
        # A new format would give every model a new key and make live runs
        # refuse every model file already saved
        assert config.MODEL_FILE_FORMAT == "model-file-v1"

    def test_git_ignores_the_weighting_test_s_folder(self):
        assert config.MODEL_WEIGHT_TEST_DIR == (
            config.PROJECT_ROOT / config.MODEL_WEIGHT_TEST_DIRNAME)
        ignored = (pathlib.Path(config.PROJECT_ROOT) / ".gitignore").read_text(
            encoding="utf-8").splitlines()
        assert f"/{config.MODEL_WEIGHT_TEST_DIRNAME}/" in ignored


class TestPairDataFile:
    """
    The pair database's file, its format text, what git leaves out for it and
    its writer's two sizes.
    """

    def test_the_name_the_path_and_the_format(self):
        assert config.PAIR_DATA_FILENAME == "pair_data.sqlite"
        # The file sits in the checkout's root: config.py sets the path to
        # PROJECT_ROOT / PAIR_DATA_FILENAME (read from its source, since
        # tests/conftest.py's guards have pointed the module's value elsewhere)
        [assigned] = [node.value for node in ast.parse(pathlib.Path(config.__file__).read_text(
            encoding="utf-8")).body
            if isinstance(node, ast.Assign)
            and [getattr(t, "id", None) for t in node.targets] == ["PAIR_DATA_FILE"]]
        assert ast.unparse(assigned) == "PROJECT_ROOT / PAIR_DATA_FILENAME"
        assert config.PAIR_DATA_FORMAT == "pair-data-v1"
        assert config.PAIR_DATA_START_DATE == date(2024, 1, 1)

    def test_the_tests_never_see_the_checkout_s_file(self):
        # tests/conftest.py's per-test guard points the file at this test's own
        # folder, so no test can read or overwrite the real database
        assert config.PAIR_DATA_FILE != config.PROJECT_ROOT / config.PAIR_DATA_FILENAME
        assert config.PAIR_DATA_FILE.name == config.PAIR_DATA_FILENAME

    def test_the_windows_and_the_quote_age_limit(self):
        # An hour, a day, a week and a month of 30 days, in seconds, in this order
        assert config.PAIR_FEATURE_WINDOWS == (
            ("1h", 3_600), ("1d", 86_400), ("1w", 604_800), ("1m", 2_592_000))
        assert config.PAIR_FEATURE_MAX_CARRY_HOURS == 168
        # The range, in dollars, both YES asks of a buyable pair lie in and a
        # candle's NO ask is read in (tests/test_pair_features.py checks it
        # against the prices the backtest's entry step writes out, the floor
        # the candle fetch writes out and the fetch's NO-ask cap,
        # config.CANDLE_NO_ASK_CEILING)
        assert config.PAIR_FEATURE_QUOTE_RANGE == (0.01, 0.99)

    def test_the_writer_s_cache_and_batch_sizes(self):
        # pair_db.write_pair_data holds at most 64 contracts' candles at once and
        # inserts 5,000 hourly rows at a time
        assert config.PAIR_DATA_LEG_CACHE_SIZE == 64
        assert config.PAIR_DATA_INSERT_BATCH_ROWS == 5_000

    def test_the_two_rebuild_refusal_shares(self):
        # A backtest run keeps the old database when the candle fill failed
        # for more than 5% of the list's markets, or when the new file would
        # keep fewer than 90% of the old file's pairs
        assert config.PAIR_DATA_MAX_FAILED_SHARE == 0.05
        assert config.PAIR_DATA_MIN_KEPT_SHARE == 0.90

    def test_git_ignores_the_database_and_every_file_beside_it(self):
        ignored = (pathlib.Path(config.PROJECT_ROOT) / ".gitignore").read_text(
            encoding="utf-8").splitlines()
        name = config.PAIR_DATA_FILENAME
        # The database, SQLite's journal and write-ahead log files beside it,
        # and the temporary files (".<name>.<process id>.tmp") a database is
        # written to before it is renamed into place, with their journals
        for line in (f"/{name}", f"/{name}-journal", f"/{name}-wal", f"/{name}-shm",
                     f"/.{name}.*.tmp", f"/.{name}.*.tmp-journal"):
            assert line in ignored, line


class TestMinPriceDiffForGap:
    def test_short_tier_from_zero_gap(self):
        # Same-day deadlines are the tightest correlation — short tier applies
        assert min_price_diff_for_gap(0) == MIN_PRICE_DIFF_SHORT_GAP

    def test_short_tier_boundary_inclusive(self):
        # A gap of exactly SHORT_DEADLINE_GAP_DAYS (15) still uses the 15% tier
        assert min_price_diff_for_gap(SHORT_DEADLINE_GAP_DAYS) == MIN_PRICE_DIFF_SHORT_GAP

    def test_long_tier_starts_at_sixteen_days(self):
        assert min_price_diff_for_gap(SHORT_DEADLINE_GAP_DAYS + 1) == MIN_PRICE_DIFF_LONG_GAP

    def test_long_tier_at_max_gap(self):
        # 30 days is still an allowed gap (MAX_DEADLINE_GAP_DAYS) — long tier
        assert min_price_diff_for_gap(MAX_DEADLINE_GAP_DAYS) == MIN_PRICE_DIFF_LONG_GAP

    def test_tier_values(self):
        # The tiers the strategy is specified against: 15% short, 30% long
        assert MIN_PRICE_DIFF_SHORT_GAP == 0.15
        assert MIN_PRICE_DIFF_LONG_GAP == 0.30


def _pre_band_tier(gap_days: int) -> float:
    """min_price_diff_for_gap exactly as it stood before the band keyword
    existed — the oracle the neutrality tests compare against. Written out
    here rather than derived from the helper under test, so a change to the
    helper cannot also change what it is checked against."""
    if gap_days <= SHORT_DEADLINE_GAP_DAYS:
        return MIN_PRICE_DIFF_SHORT_GAP
    return MIN_PRICE_DIFF_LONG_GAP


class TestTimeSeriesSpreadBand:
    """The backtest's time-series spread band (floor, ceiling) on pB - pA.

    The floor rides on min_price_diff_for_gap's backtest-only spread_min
    keyword (max of tier and floor), the ceiling on time_series_spread_too_wide,
    and time_series_spread_band resolves and validates the pair. The live path
    passes none of it — every assertion that the no-band call is unchanged is
    what keeps live trading byte-identical while the explorer is built.
    """

    def test_no_band_is_the_pre_band_tier_in_value_and_type(self):
        # Every gap the live path can hand in (and some it cannot: negatives
        # and far past MAX_DEADLINE_GAP_DAYS), by omission AND by an explicit
        # None — the same value, the same type, the very same constant object.
        for g in range(-5, 400):
            expected = _pre_band_tier(g)
            for got in (min_price_diff_for_gap(g), min_price_diff_for_gap(g, spread_min=None)):
                assert type(got) is type(expected)
                assert got == expected
                assert got is expected

    def test_default_band_is_no_band(self):
        # (0.0, 1.0): a zero floor never beats a tier, and no spread a price in
        # [0, 1] can produce sits above a 1.0 ceiling — so a backtest run on the
        # default band applies exactly the live rule.
        assert config.BACKTEST_DEFAULT_SPREAD_BAND == (0.0, 1.0)
        lo, hi = config.time_series_spread_band()
        assert (lo, hi) == (0.0, 1.0)
        for g in range(-5, 400):
            got = min_price_diff_for_gap(g, spread_min=lo)
            assert type(got) is float
            assert got == _pre_band_tier(g)
        for spread in (0.0, 0.15, 0.60, 0.9999, 1.0):
            assert not config.time_series_spread_too_wide(spread, hi)

    def test_floor_is_the_larger_of_tier_and_band_floor(self):
        # Short tier (0.15): a 0.30 floor raises it, a 0.10 floor is inert, and
        # a floor equal to the tier leaves it where it was
        assert min_price_diff_for_gap(7, spread_min=0.30) == 0.30
        assert min_price_diff_for_gap(7, spread_min=0.10) == MIN_PRICE_DIFF_SHORT_GAP
        assert min_price_diff_for_gap(7, spread_min=MIN_PRICE_DIFF_SHORT_GAP) == MIN_PRICE_DIFF_SHORT_GAP
        # Long tier (0.30): a 0.20 floor is inert, a 0.40 floor raises it
        assert min_price_diff_for_gap(20, spread_min=0.20) == MIN_PRICE_DIFF_LONG_GAP
        assert min_price_diff_for_gap(20, spread_min=0.40) == 0.40
        # Across both tiers' boundaries and the whole sweep's floor grid
        for g in (0, SHORT_DEADLINE_GAP_DAYS, SHORT_DEADLINE_GAP_DAYS + 1, MAX_DEADLINE_GAP_DAYS):
            for floor in config.SPREAD_BAND_SWEEP_FLOORS:
                assert min_price_diff_for_gap(g, spread_min=floor) == max(_pre_band_tier(g), floor)

    def test_ceiling_boundary_absorbs_float_noise_on_the_keep_side(self):
        too_wide = config.time_series_spread_too_wide
        # Exactly on the ceiling, and well inside it: kept
        assert not too_wide(0.60, 0.60)
        assert not too_wide(0.30, 0.60)
        # A spread sitting on the documented bound that float arithmetic nudges
        # one ULP above it (TS-09) — the case is only meaningful if the nudge
        # is real, so assert that first
        spread = 0.90 - 0.30
        assert spread > 0.60
        assert not too_wide(spread, 0.60)
        # Two millionths above: past PRICE_EPSILON (1e-6), a genuine refusal
        assert too_wide(0.600002, 0.60)
        assert too_wide(0.61, 0.60)

    def test_no_ceiling_is_never_too_wide(self):
        for spread in (0.0, 0.60, 1.0, 5.0):
            assert config.time_series_spread_too_wide(spread, None) is False

    def test_default_is_resolved_at_call_time(self, monkeypatch):
        # The default is looked up inside the body, not bound at def time, so
        # a patched constant governs an override-free call...
        monkeypatch.setattr(config, "BACKTEST_DEFAULT_SPREAD_BAND", (0.30, 0.60))
        assert config.time_series_spread_band() == (0.30, 0.60)
        assert config.time_series_spread_band(None) == (0.30, 0.60)
        # ...an explicit band still wins over it...
        assert config.time_series_spread_band((0.20, 0.90)) == (0.20, 0.90)
        # ...and the tier helper never reads it, so the live path never sees
        # the backtest's band
        assert min_price_diff_for_gap(7) is MIN_PRICE_DIFF_SHORT_GAP
        assert min_price_diff_for_gap(20) is MIN_PRICE_DIFF_LONG_GAP
        # A patched default is validated like an override
        monkeypatch.setattr(config, "BACKTEST_DEFAULT_SPREAD_BAND", (0.60, 0.30))
        with pytest.raises(ValueError):
            config.time_series_spread_band()

    def test_band_is_returned_as_a_float_tuple(self):
        # (0, 1), (0.0, 1.0) and (-0.0, 1.0) must label the same scenario —
        # a -0.0 floor passes 0.0 <= -0.0 and compares equal to 0.0, so only
        # its sign and its printed form could tell it apart
        for band in ((0, 1), [0, 1], (0.0, 1.0), (-0.0, 1.0)):
            resolved = config.time_series_spread_band(band)
            assert resolved == (0.0, 1.0)
            assert type(resolved) is tuple
            assert all(type(x) is float for x in resolved)
            assert math.copysign(1.0, resolved[0]) == 1.0
            # the form a log line's %g-%g would print
            assert f"{resolved[0]:g}-{resolved[1]:g}" == "0-1"

    def test_validation_is_tier_agnostic(self):
        # A band whose ceiling sits below a tier validates — the helper checks
        # floor < ceiling only, never the EFFECTIVE band max(tier, floor)..ceiling
        # — so a caller accepting an operator-typed ceiling must warn itself.
        # (0.20, 0.25) empties the long tier; (0.0, 0.10) empties both.
        assert config.time_series_spread_band((0.20, 0.25)) == (0.20, 0.25)
        assert min_price_diff_for_gap(20, spread_min=0.20) > 0.25 + config.PRICE_EPSILON
        assert min_price_diff_for_gap(7, spread_min=0.20) < 0.25
        assert config.time_series_spread_band((0.0, 0.10)) == (0.0, 0.10)
        for g in (0, SHORT_DEADLINE_GAP_DAYS, SHORT_DEADLINE_GAP_DAYS + 1, MAX_DEADLINE_GAP_DAYS):
            assert min_price_diff_for_gap(g, spread_min=0.0) > 0.10 + config.PRICE_EPSILON

    @pytest.mark.parametrize("band", [
        (-0.01, 0.60),        # floor below zero
        (0.30, 1.01),         # ceiling above one
        (0.60, 0.60),         # floor == ceiling: an empty band
        (0.60, 0.30),         # floor above ceiling
        (math.nan, 0.60),     # NaN fails every comparison
        (0.30, math.nan),
        (0.10, 0.20, 0.30),   # not a pair
        (0.30,),
    ])
    def test_invalid_band_raises(self, band):
        with pytest.raises(ValueError):
            config.time_series_spread_band(band)

    def test_sweep_grid_is_36_valid_bands_including_the_default(self):
        floors, ceilings = config.SPREAD_BAND_SWEEP_FLOORS, config.SPREAD_BAND_SWEEP_CEILINGS
        assert len(floors) == 6 and len(ceilings) == 6
        # Every combination validates (no floor reaches the lowest ceiling)...
        bands = {config.time_series_spread_band((f, c)) for f in floors for c in ceilings}
        assert len(bands) == 36
        # ...and the default band is a member, so a default run's sweep adds
        # no 37th band: 36 bands x 13 k = 468 scenarios
        assert config.time_series_spread_band() in bands
        assert len(bands) * len(config.INTERVAL_DISCOUNT_SWEEP) == 468
        # No grid band empties a tier: every ceiling clears both tiers even
        # after the largest floor raises them
        assert min(ceilings) > max(floors)
        assert min(ceilings) > max(MIN_PRICE_DIFF_SHORT_GAP, MIN_PRICE_DIFF_LONG_GAP)


class TestTierFloorsOff:
    """min_price_diff_for_gap's BACKTEST-only tier_floors keyword.

    Only an explicit False drops the deadline-gap tier, leaving the band floor
    alone — the rule the backtest's tier-floors-off family is simulated under.
    Every existing call, the live path's included (which may pass no keyword
    at all), keeps its value, its type and its very object.
    """

    def test_the_default_and_an_explicit_true_are_the_pre_band_tier(self):
        # Every gap the live path can hand in (and some it cannot), by
        # omission AND by an explicit True: the very same constant object
        for g in range(-5, 400):
            expected = _pre_band_tier(g)
            for got in (min_price_diff_for_gap(g),
                        min_price_diff_for_gap(g, tier_floors=True),
                        min_price_diff_for_gap(g, spread_min=None, tier_floors=True)):
                assert got is expected
            # ... and a band floor still layers on the tier exactly as before
            for floor in config.SPREAD_BAND_SWEEP_FLOORS:
                assert min_price_diff_for_gap(g, spread_min=floor, tier_floors=True) == max(
                    expected, floor)

    def test_off_is_the_band_floor_alone(self):
        # Every grid floor at every tier boundary: the floor itself, whether
        # it sits below a tier (0, 0.20, 0.25) or above one — never the tier
        for g in (0, SHORT_DEADLINE_GAP_DAYS, SHORT_DEADLINE_GAP_DAYS + 1, MAX_DEADLINE_GAP_DAYS):
            for floor in config.SPREAD_BAND_SWEEP_FLOORS:
                got = min_price_diff_for_gap(g, spread_min=floor, tier_floors=False)
                assert got == floor and type(got) is float
            # No floor at all is a 0.0 floor, as a float
            got = min_price_diff_for_gap(g, tier_floors=False)
            assert got == 0.0 and type(got) is float

    @pytest.mark.parametrize("not_false", [None, 0, MagicMock()])
    def test_only_false_drops_the_tier(self, not_false):
        # A 20-day gap takes the 0.30 tier; a 0.20 floor sits below it. Any
        # value but False itself falls back to the live rule.
        assert min_price_diff_for_gap(20, spread_min=0.2, tier_floors=not_false) == (
            MIN_PRICE_DIFF_LONG_GAP)
        assert min_price_diff_for_gap(20, spread_min=0.2, tier_floors=False) == 0.2

    def test_tier_floors_is_keyword_only(self):
        # A third positional argument cannot throw the switch by accident
        with pytest.raises(TypeError):
            min_price_diff_for_gap(20, 0.2, False)


class TestMaxAffordablePairs:
    """max_affordable_pairs is the single budget -> contracts definition shared
    by the scanner's depth cap and strategy.compute_trade's sizing. The upper-
    bound property below is what lets enrichment price a pair at a size the
    sizer can never exceed."""

    def test_floors_rather_than_rounds(self):
        # $10.00 at a $0.90 pair sum buys 11.11 pairs -> 11, never 12
        assert max_affordable_pairs(5_000, 0.90, 1.0) == 55
        assert max_affordable_pairs(1_000, 0.90, 1.0) == 11

    def test_defaults_to_budget_fraction(self):
        assert (max_affordable_pairs(100_000, 0.50)
                == max_affordable_pairs(100_000, 0.50, config.BUDGET_FRACTION))

    @pytest.mark.usefixtures("pre_toggle_defaults")
    def test_fraction_default_resolves_at_call_time(self, monkeypatch):
        # Bound as a default argument this would freeze at import time, so a
        # test (or an operator edit) of the constant would silently not apply —
        # the same rule, for the same reason, as time_series_profit_prob's k.
        base = max_affordable_pairs(100_000, 0.50)
        monkeypatch.setattr(config, "BUDGET_FRACTION", 0.40)
        assert max_affordable_pairs(100_000, 0.50) == base * 2

    def test_nonpositive_price_sum_returns_zero_not_zerodivision(self):
        # A nonpositive sum means the book carried no usable level; every
        # caller gets 0 rather than having to guard the division itself.
        assert max_affordable_pairs(100_000, 0.0) == 0
        assert max_affordable_pairs(100_000, -0.5) == 0

    def test_budget_too_small_for_one_pair(self):
        assert max_affordable_pairs(100, 0.90, 0.20) == 0

    def test_cash_cents_is_keyword_only(self):
        # A fourth positional argument cannot be read as the cash by accident
        with pytest.raises(TypeError):
            max_affordable_pairs(100_000, 0.50, 0.20, 5_000)

    def test_the_cash_bounds_the_budget(self):
        # $1,000 x 50% = $500 at $0.50 a pair buys 1,000 pairs; $100 of cash
        # buys 200, and cash above the $500 share changes nothing
        assert max_affordable_pairs(100_000, 0.50, 0.50) == 1_000
        assert max_affordable_pairs(100_000, 0.50, 0.50, cash_cents=10_000) == 200
        assert max_affordable_pairs(100_000, 0.50, 0.50, cash_cents=50_000) == 1_000
        assert max_affordable_pairs(100_000, 0.50, 0.50, cash_cents=900_000) == 1_000
        assert max_affordable_pairs(100_000, 0.50, 0.50, cash_cents=0) == 0

    def test_float_identity_with_the_expression_it_replaced(self):
        # With no cash, or cash that does not bind, the count is exactly the one
        # int((bankroll_cents / 100.0) * fraction / price_sum) gave, float for float
        rng = random.Random(20260929)
        grid = [0.05 * i for i in range(1, 21)] + [round(1 - 0.8, 12), 0.19999999999999996]
        for _ in range(20_000):
            bankroll = rng.choice([rng.randrange(0, 10_000), rng.randrange(0, 10**9)])
            price_sum = rng.choice([rng.uniform(0.0001, 1.9999),
                                    round(rng.randrange(1, 200) * 0.01, 2)])
            fraction = rng.choice([rng.random(), rng.choice(grid)])
            old = int((bankroll / 100.0) * fraction / price_sum)
            assert max_affordable_pairs(bankroll, price_sum, fraction) == old
            assert max_affordable_pairs(bankroll, price_sum, fraction,
                                        cash_cents=bankroll) == old

    @pytest.mark.parametrize("k, cap", [
        (0.75, 0.20), (0.40, 1.0), (0.80, 1.0), (0.60, 0.35), (0.40, 0.35),
    ])
    def test_scanner_cap_bounds_the_sizer(self, k, cap):
        # Enrichment bounds its average at max_kelly_fraction over the MINIMUM
        # (best-level) price sum, so its count can never be smaller than the
        # sizer's: checked against compute_trade with the SAME settings.
        settings = config.LiveSettings(
            tier_floors=True, spread_band=(0.0, 1.0), interval_discount=k, size_cap=cap)
        balance = 1_000_000
        now = datetime.now(UTC)

        def pair(pair_type, pA, pB, nA, nB):
            p = MagicMock()
            p.pA, p.pB, p.nA, p.nB = pA, pB, nA, nB
            p.pair_type, p.tradeable, p.max_contracts = pair_type, True, 0
            # No model score, as a pair carries with model mode off (a mock's
            # own attribute would read as one)
            p.model_p = None
            # The forecast's input, as enrichment writes it from the books' tops
            p.mid_spread = (time_series_mid_spread(pA, nA, pB, nB)
                            if pair_type == "time_series" else None)
            p.canonical_title = f"{pair_type} {pA}/{pB}"
            p.market_a.close_time = now + timedelta(days=15)
            p.market_b.close_time = now + timedelta(days=30)
            return p

        # Time-series books are UNCROSSED (pB >= 1 - nB), as enrichment
        # enforces on every pair it keeps
        ts = [pair("time_series", pA, pB, 1 - pA, nB)
              for pA, pB, nB in [(0.10, 0.70, 0.30), (0.05, 0.85, 0.15), (0.20, 0.50, 0.50),
                                 (0.30, 0.60, 0.40), (0.12, 0.33, 0.70)]]
        sized = {"time_series": 0}
        for p in ts:
            spec = compute_trade(p, balance, settings=settings)
            if spec is None:
                continue
            sized[p.pair_type] += 1
            bound = config.max_kelly_fraction(p.pair_type, settings)
            assert spec.kelly_fraction <= bound, (p.canonical_title, spec.kelly_fraction, bound)
            # ... and so the scanner's count bounds the sizer's
            assert spec.x <= max_affordable_pairs(balance, sum(leg_prices(p)), bound)
            # ... and still does when the cash binds both the same way
            for cash in (500, 5_000, 50_000):
                capped = compute_trade(p, balance, settings=settings, cash_cents=cash)
                if capped is not None:
                    assert capped.x <= max_affordable_pairs(
                        balance, sum(leg_prices(p)), bound, cash_cents=cash)
                    assert capped.total_cost_with_fees <= cash / 100 + 1e-9
        # Non-vacuous at every setting
        assert sized["time_series"] > 0, sized


class TestKellyBudget:
    """kelly_budget is the one rule for what a trade may spend: a fraction of
    the portfolio value, never more than the cash on hand."""

    def test_a_share_of_the_bankroll(self):
        assert kelly_budget(1_000.0, 0.20) == pytest.approx(200.0)

    def test_the_cash_binds_when_it_is_smaller(self):
        assert kelly_budget(1_000.0, 0.20, 150.0) == pytest.approx(150.0)
        assert kelly_budget(1_000.0, 0.20, 500.0) == pytest.approx(200.0)
        assert kelly_budget(1_000.0, 0.20, 0.0) == 0.0

    def test_no_cash_returns_the_product_exactly(self):
        # The sizer's budget before the cash existed was bankroll * fraction;
        # with no cash the float must be that product, bit for bit
        rng = random.Random(7)
        for _ in range(1_000):
            bankroll, fraction = rng.uniform(0, 1e7), rng.random()
            assert kelly_budget(bankroll, fraction) == bankroll * fraction

    def test_units_in_are_units_out(self):
        assert kelly_budget(100_000, 0.5, 20_000) == 20_000


class TestLegCashCents:
    """leg_cash_cents is the one dollars -> whole cents rounding for what an
    order leg draws, shared by the shard funder and select_portfolio."""

    def test_rounds_up_to_the_cent(self):
        assert leg_cash_cents(1.001) == 101
        assert leg_cash_cents(1.0) == 100
        assert leg_cash_cents(0.0) == 0

    def test_float_noise_does_not_claim_a_cent(self):
        # 0.07 * 100 is 7.000000000000001
        assert leg_cash_cents(0.07) == 7
        assert leg_cash_cents(0.1 + 0.2) == 30


class TestCreateNewOutput:
    """TS-18: exclusive creation is what makes the callers' "never silently
    dropped" promise a guarantee rather than a probability — two writers racing
    for one name cannot both win, however fine the timestamp in it."""

    def test_suffixes_on_collision(self, tmp_path):
        made = []
        for i in range(3):
            path, fh = config.create_new_output(tmp_path / "trade_log_x.xlsx")
            with fh:
                fh.write(f"run{i}".encode())
            made.append(path)

        assert [p.name for p in made] == [
            "trade_log_x.xlsx",
            "trade_log_x-1.xlsx",
            "trade_log_x-2.xlsx",
        ]
        # Each write survives with its own content — nothing was overwritten.
        assert [p.read_bytes() for p in made] == [b"run0", b"run1", b"run2"]

    def test_propagates_non_collision_errors(self, tmp_path, monkeypatch):
        # Only FileExistsError is retried. A permission failure must surface on
        # the first attempt rather than looping OUTPUT_NAME_MAX_ATTEMPTS times
        # against a cause that will not change. Monkeypatch rather than chmod:
        # a directory-mode test silently passes when run as root.
        calls = []

        def boom(self, *args, **kwargs):
            calls.append(self)
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(pathlib.Path, "open", boom)

        with pytest.raises(PermissionError):
            config.create_new_output(tmp_path / "trade_log_x.xlsx")
        assert len(calls) == 1


class TestSameEventLadderSwitch:
    """DR-73: same-event deadline ladders ship ON (operator decision,
    2026-09-26; they shipped OFF with DR-73).

    The switch changes which pairs exist, and turning it on was measured to
    deploy 98% of a $10,000 balance into 6 trades at -31% market-implied EV
    (see the constant's own comment). It must not change by accident in either
    direction: a change to the shipped value must fail a test rather than
    silently change what the next prod run trades.
    """

    def test_same_event_ladders_ship_on(self):
        assert config.TIME_SERIES_SAME_EVENT_LADDERS is True

    def test_every_module_binding_matches_the_config(self):
        # scanner, backtester and backtest each bind the constant BY VALUE at
        # import, and they are what actually run: the live finder, the
        # backtest's pair extraction and entry, and the CLI echo. A stray
        # re-binding in any of them would change what trades or what a
        # backtest measures while the pin above stays green. Value-independent,
        # so a change to the shipped value still fails only that pin.
        from kalshi_betting import backtest, backtester, scanner
        for module in (scanner, backtester, backtest):
            assert module.TIME_SERIES_SAME_EVENT_LADDERS is \
                config.TIME_SERIES_SAME_EVENT_LADDERS, module.__name__


class TestLiveSettings:
    """LiveSettings validates and normalises on construction, is frozen, and
    re-validates under dataclasses.replace."""

    @pytest.mark.parametrize("bad", [1, 0, None, "True", "false", 1.0])
    def test_tier_floors_must_be_exactly_a_bool(self, bad):
        # min_price_diff_for_gap drops the tier only on an explicit False
        with pytest.raises(ValueError, match="tier_floors"):
            _settings(tier_floors=bad)


    # 1e-7 and 1e-6 round to zero steps (within PRICE_EPSILON of 0); 0.855 sits
    # between two 1% steps
    @pytest.mark.parametrize("bad", [0, 0.0, -0.05, 1.01, 2, 0.855, 0.001, 1e-7, 1e-6,
                                     float("nan"), float("inf"), True, False, "0.85", [0.85]])
    def test_sell_at_off_the_grid_or_out_of_range_is_refused(self, bad):
        with pytest.raises(ValueError, match="sell_at"):
            _settings(sell_at=bad)
        with pytest.raises(ValueError, match="sell_at"):
            dataclasses.replace(_settings(), sell_at=bad)

    @pytest.mark.parametrize("level", [0.01, 0.29, 0.5, 0.8, 0.85, 0.99, 1.0, 1])
    def test_sell_at_on_the_grid_is_accepted_as_a_float(self, level):
        s = _settings(sell_at=level)
        assert s.sell_at == level and type(s.sell_at) is float

    def test_sell_at_is_normalised_onto_the_grid(self):
        # 0.01 * 35 is not the float 0.35; every level from any source is
        # float-equal to its percent over 100, which is how
        # TAKE_PROFIT_LEVELS spells them
        for percent in range(1, 101):
            assert _settings(sell_at=0.01 * percent).sell_at == percent / 100
            assert _settings(sell_at=percent / 100).sell_at == percent / 100
        for level in config.TAKE_PROFIT_LEVELS:
            assert _settings(sell_at=level).sell_at == level

    def test_sell_at_defaults_to_never_selling(self):
        s = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                         size_cap=0.2)
        assert s.sell_at is None and s.sell_min_days is None
        assert _settings().sell_at is None and _settings().sell_min_days is None
        # None is a value, and replace takes it back
        on = _settings(sell_at=0.85, sell_min_days=3)
        assert dataclasses.replace(on, sell_at=None, sell_min_days=None) == _settings()

    @pytest.mark.parametrize("bad", [0, -1, 1.0, 3.0, 2.5, True, False, "3", [3],
                                     float("nan"), float("inf")])
    def test_sell_min_days_must_be_a_whole_number_of_days_one_or_more(self, bad):
        # A bool is an int in Python and a float such as 1.0 an int in JSON's
        # eyes: neither may pass for a day count
        with pytest.raises(ValueError, match="sell_min_days"):
            _settings(sell_at=0.85, sell_min_days=bad)
        with pytest.raises(ValueError, match="sell_min_days"):
            dataclasses.replace(_settings(sell_at=0.85), sell_min_days=bad)

    @pytest.mark.parametrize("days", [1, 2, 7, 14, 21, 365])
    def test_sell_min_days_is_accepted_with_a_level(self, days):
        s = _settings(sell_at=0.85, sell_min_days=days)
        assert s.sell_min_days == days and type(s.sell_min_days) is int

    def test_sell_min_days_without_a_level_is_refused(self):
        with pytest.raises(ValueError, match="sell_min_days needs a sell level"):
            _settings(sell_min_days=3)
        # replace re-validates: taking the level away from a minimum is refused too
        on = _settings(sell_at=0.85, sell_min_days=3)
        with pytest.raises(ValueError, match="sell_min_days needs a sell level"):
            dataclasses.replace(on, sell_at=None)
        # A level without a minimum is fine
        assert dataclasses.replace(on, sell_min_days=None).sell_at == 0.85

    @pytest.mark.parametrize("bad", [1, 0, None, "True", "on", 1.0])
    def test_rebalance_must_be_exactly_a_bool(self, bad):
        # A saved file's JSON 1 or "true" must never read as on
        with pytest.raises(ValueError, match="rebalance must be True or False"):
            _settings(rebalance=bad)
        with pytest.raises(ValueError, match="rebalance must be True or False"):
            dataclasses.replace(_settings(), rebalance=bad)

    def test_rebalancing_defaults_to_off_with_no_minimum(self):
        # A construction that names neither reads rebalancing as off with no
        # minimum (a saved file that leaves them out: TestSavedLiveDefaults)
        s = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                         size_cap=0.2)
        assert s.rebalance is False and s.min_price_move is None
        assert _settings().rebalance is False and _settings().min_price_move is None
        on = _settings(rebalance=True)
        assert on.rebalance is True and on.min_price_move is None
        # replace can turn both back off
        both = _settings(rebalance=True, min_price_move=0.10)
        assert dataclasses.replace(both, rebalance=False, min_price_move=None) == _settings()

    def test_the_old_settings_are_no_fields(self):
        # Rebalance replaced the two switches and the trim minimum: none is a field
        assert not set(config._RETIRED_TOGGLES) & {f.name for f in dataclasses.fields(
            LiveSettings)}
        with pytest.raises(TypeError):
            LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                         size_cap=0.2, add_to_held_pairs=True)

    # 0.07 and 0.125 sit between 5c steps; 1e-7 and 1e-6 round to zero steps;
    # 1.05 is past $1; 10 is ten dollars, not ten cents
    @pytest.mark.parametrize("bad", [
        0, 0.0, -0.05, 0.01, 0.07, 0.125, 0.049, 1.05, 1.01, 2, 10, 100, 1e-7, 1e-6,
        float("nan"), float("inf"), float("-inf"), 1e308, 10 ** 400, True, False,
        "0.10", "10c", [0.10], (0.10,)])
    def test_min_price_move_off_the_5c_grid_or_out_of_range_is_refused(self, bad):
        with pytest.raises(ValueError, match="min_price_move"):
            _settings(rebalance=True, min_price_move=bad)
        with pytest.raises(ValueError, match="min_price_move"):
            dataclasses.replace(_settings(rebalance=True), min_price_move=bad)

    def test_min_price_move_names_its_grid_or_its_type(self):
        # Off the grid names the grid; a non-number (a bool too) asks for dollars
        with pytest.raises(ValueError, match=re.escape(
                "min_price_move must be a multiple of 5c from 5c to $1, got 0.07")):
            _settings(rebalance=True, min_price_move=0.07)
        for bad in (True, "0.10"):
            with pytest.raises(ValueError, match=re.escape(
                    f"min_price_move must be a number of dollars, got {bad!r}")):
                _settings(rebalance=True, min_price_move=bad)

    def test_min_price_move_on_the_grid_is_accepted_as_a_float(self):
        # Every 5c step from 5c to $1, as its cents over 100
        step = config.PRICE_MOVE_STEP_CENTS
        assert step == 5
        for cents in range(step, 101, step):
            s = _settings(rebalance=True, min_price_move=cents / 100)
            assert s.min_price_move == cents / 100 and type(s.min_price_move) is float
        # A whole dollar given as an int reads as the float 1.0
        one = _settings(rebalance=True, min_price_move=1)
        assert one.min_price_move == 1.0 and type(one.min_price_move) is float

    def test_min_price_move_is_normalised_onto_the_grid(self):
        # 0.05 * 3 is 0.15000000000000002; every minimum comes back as its cents
        # over 100, as the dashboard's options (MIN_PRICE_MOVES) spell them
        assert 0.05 * 3 != 0.15
        assert _settings(rebalance=True, min_price_move=0.05 * 3).min_price_move == 0.15
        for steps in range(1, 21):
            assert _settings(rebalance=True,
                             min_price_move=0.05 * steps).min_price_move == steps * 5 / 100
        for move in config.MIN_PRICE_MOVES:
            assert _settings(rebalance=True, min_price_move=move).min_price_move == move
        # Float noise well inside PRICE_EPSILON snaps to the step
        assert _settings(rebalance=True, min_price_move=0.1 + 1e-9).min_price_move == 0.1

    def test_min_price_move_with_rebalancing_off_is_refused(self):
        with pytest.raises(ValueError, match="min_price_move needs rebalance on"):
            _settings(min_price_move=0.10)
        with pytest.raises(ValueError, match="min_price_move needs rebalance on"):
            _settings(rebalance=False, min_price_move=0.10)
        # replace re-validates: turning rebalancing off under a minimum is refused too
        on = _settings(rebalance=True, min_price_move=0.10)
        with pytest.raises(ValueError, match="min_price_move needs rebalance on"):
            dataclasses.replace(on, rebalance=False)
        # Rebalancing with no minimum is fine, and so is turning both off together
        assert dataclasses.replace(on, min_price_move=None).rebalance is True
        assert dataclasses.replace(on, rebalance=False, min_price_move=None) == _settings()

    def test_a_bad_minimum_is_named_before_the_switch_it_needs(self):
        # Off the grid with rebalancing off: the bad value is named first
        with pytest.raises(ValueError, match="multiple of 5c"):
            _settings(min_price_move=0.07)

    def test_rebalance_until_defaults_to_maturity(self):
        # A construction that names no days reads "maturity": always rebalance
        assert LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                            size_cap=0.2).rebalance_min_days_to_maturity is None
        assert _settings().rebalance_min_days_to_maturity is None
        assert _settings(rebalance=True).rebalance_min_days_to_maturity is None

    def test_rebalance_until_takes_the_dashboards_three_choices(self):
        assert config.REBALANCE_MATURITY_DAYS == (0, 1, 7)
        for days in (1, 7):
            s = _settings(rebalance=True, rebalance_min_days_to_maturity=days)
            assert s.rebalance_min_days_to_maturity == days
            assert type(s.rebalance_min_days_to_maturity) is int

    def test_rebalance_until_zero_is_stored_as_maturity(self):
        # 0 days is "always", the same as None, with rebalancing on or off
        for rebalance in (True, False):
            s = _settings(rebalance=rebalance, rebalance_min_days_to_maturity=0)
            assert s.rebalance_min_days_to_maturity is None
            assert s == _settings(rebalance=rebalance)
        # replace re-validates, so it turns a set value back to "maturity" too
        on = _settings(rebalance=True, rebalance_min_days_to_maturity=7)
        assert dataclasses.replace(on, rebalance_min_days_to_maturity=0) == _settings(
            rebalance=True)

    @pytest.mark.parametrize("bad", [
        2, 3, 6, 8, 14, 30, -1, -7, 100, True, False, 1.0, 7.0, 0.0, 0.5, float("nan"),
        float("inf"), "7", "1", "maturity", [7], (7,), 10 ** 400])
    def test_rebalance_until_other_than_zero_one_or_seven_is_refused(self, bad):
        with pytest.raises(ValueError, match=re.escape(
                f"rebalance_min_days_to_maturity must be 0, 1 or 7, got {bad!r}")):
            _settings(rebalance=True, rebalance_min_days_to_maturity=bad)
        with pytest.raises(ValueError, match="rebalance_min_days_to_maturity"):
            dataclasses.replace(_settings(rebalance=True), rebalance_min_days_to_maturity=bad)

    def test_rebalance_until_refuses_a_numpy_integer(self):
        import numpy as np

        # A numpy whole number is not a plain int, as sell_min_days has it
        for bad in (np.int64(1), np.int64(7), np.int64(0), np.uint8(7), np.bool_(True)):
            with pytest.raises(ValueError, match="rebalance_min_days_to_maturity must be"):
                _settings(rebalance=True, rebalance_min_days_to_maturity=bad)

    def test_rebalance_until_with_rebalancing_off_is_refused(self):
        with pytest.raises(ValueError, match=re.escape(
                "rebalance_min_days_to_maturity needs rebalance on, got "
                "rebalance_min_days_to_maturity 7 with rebalance off")):
            _settings(rebalance_min_days_to_maturity=7)
        with pytest.raises(ValueError, match="rebalance_min_days_to_maturity needs rebalance on"):
            _settings(rebalance=False, rebalance_min_days_to_maturity=1)
        # replace re-validates: turning rebalancing off under days is refused too
        on = _settings(rebalance=True, rebalance_min_days_to_maturity=1)
        with pytest.raises(ValueError, match="rebalance_min_days_to_maturity needs rebalance on"):
            dataclasses.replace(on, rebalance=False)
        # Rebalancing with no days is fine, and so is turning both off together
        assert dataclasses.replace(
            on, rebalance_min_days_to_maturity=None).rebalance is True
        assert dataclasses.replace(
            on, rebalance=False, rebalance_min_days_to_maturity=None) == _settings()

    def test_a_bad_rebalance_until_is_named_before_the_switch_it_needs(self):
        # Not 0, 1 or 7 with rebalancing off: the bad value is named first
        with pytest.raises(ValueError, match="must be 0, 1 or 7"):
            _settings(rebalance_min_days_to_maturity=2)

    def test_skip_if_closing_within_defaults_to_off(self):
        # A construction that names no days reads "Off": no minimum
        assert LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                            size_cap=0.2).buy_min_days_to_close is None
        assert _settings().buy_min_days_to_close is None

    @pytest.mark.parametrize("days", [3, 7, 14])
    def test_skip_if_closing_within_takes_the_menu_s_days(self, days):
        # It needs no other setting: with rebalancing and selling off it is kept
        assert config.BUY_MIN_DAYS_TO_CLOSE_CHOICES == (0, 3, 7, 14)
        s = _settings(buy_min_days_to_close=days)
        assert s.buy_min_days_to_close == days and type(s.buy_min_days_to_close) is int
        assert dataclasses.replace(_settings(), buy_min_days_to_close=days) == s

    def test_skip_if_closing_within_zero_is_stored_as_off(self):
        # 0 days is "Off", the same as None, and replace turns a set value back to it
        assert _settings(buy_min_days_to_close=0).buy_min_days_to_close is None
        assert _settings(buy_min_days_to_close=0) == _settings()
        on = _settings(buy_min_days_to_close=7)
        assert dataclasses.replace(on, buy_min_days_to_close=0) == _settings()

    @pytest.mark.parametrize("bad", [
        5, 1, 2, 6, 8, 13, 15, 21, -3, -7, 100, 10 ** 400, True, False, 7.0, 3.0, 0.0,
        float("nan"), float("inf"), "7", "off", [7], (7,)])
    def test_skip_if_closing_within_other_than_its_choices_is_refused(self, bad):
        # A bool is an int in Python and 7.0 a whole number in JSON's eyes:
        # neither may pass for a day count, and the message names the field
        with pytest.raises(ValueError, match=re.escape(
                f"buy_min_days_to_close must be 3, 7 or 14 days, or 0 for off, got {bad!r}")):
            _settings(buy_min_days_to_close=bad)
        with pytest.raises(ValueError, match="buy_min_days_to_close"):
            dataclasses.replace(_settings(), buy_min_days_to_close=bad)

    def test_skip_if_closing_within_refuses_a_numpy_integer(self):
        import numpy as np

        # A numpy whole number is not a plain int, as the other day counts have it
        for bad in (np.int64(7), np.int64(3), np.int64(0), np.uint8(14), np.bool_(True)):
            with pytest.raises(ValueError, match="buy_min_days_to_close must be"):
                _settings(buy_min_days_to_close=bad)

    @pytest.mark.parametrize("doc, stale", [
        ("README.md", "since live trading has no such setting"),
        ("CLAUDE.md", "there is no live setting to save it as"),
        ("CLAUDE.md", "What is missing: a toggle on `LiveSettings`"),
        ("CLAUDE.md", "missing for the minimum: a `trim_min_rise` setting on `LiveSettings`"),
    ])
    def test_the_docs_do_not_say_live_has_no_trim_setting(self, doc, stale):
        # Rebalancing and its minimum are live settings, so neither document may
        # say live trading lacks a trim setting
        assert {"rebalance", "min_price_move"} <= set(config.LIVE_TOGGLE_FIELDS)
        # "CLAUDE.md" is the notes as a whole: the root file and docs/claude/
        text = (claude_docs.notes_text() if doc == "CLAUDE.md" else
                (pathlib.Path(__file__).resolve().parent.parent / doc).read_text(
                    encoding="utf-8"))
        # Whitespace is collapsed, so a sentence wrapped over lines still matches
        assert stale not in " ".join(text.split())

    def test_every_optional_toggle_is_a_field_with_a_default_at_the_end(self):
        # A toggle a saved file may leave out must have a default to read as,
        # and sit after every required toggle, so a positional construction
        # of the required ones still builds
        names = [f.name for f in dataclasses.fields(LiveSettings) if f.compare]
        assert list(config.LIVE_TOGGLE_FIELDS) == names
        optional = list(config._OPTIONAL_TOGGLES)
        assert optional and names[-len(optional):] == optional
        for f in dataclasses.fields(LiveSettings):
            if f.name in optional:
                assert f.default is not dataclasses.MISSING, f.name
                assert config._TOGGLE_DEFAULTS[f.name] == f.default

    @pytest.mark.parametrize("band", [
        (0.5, 0.5), (0.6, 0.5), (-0.1, 0.5), (0.2, 1.1), (float("nan"), 0.5),
        (0.1,), (0.1, 0.2, 0.3), "ab", 0.5, None,
    ])
    def test_band_is_validated_by_the_backtest_band_validator(self, band):
        # None too: the validator would read it as the backtest's default band
        with pytest.raises(ValueError, match="spread"):
            _settings(spread_band=band)

    @pytest.mark.parametrize("k", [0, 0.0, -0.1, 1.01, float("nan"), float("inf"),
                                   True, False, "0.8", None])
    def test_k_outside_zero_one_is_refused(self, k):
        # k = 0 would price every time-series pair as riskless (p = 1)
        with pytest.raises(ValueError, match="interval_discount"):
            _settings(interval_discount=k)

    @pytest.mark.parametrize("k", [1, 1.0, 0.75, 0.8, 1e-9])
    def test_k_in_range_is_accepted_as_a_float(self, k):
        s = _settings(interval_discount=k)
        assert s.interval_discount == k and type(s.interval_discount) is float

    # 1e-7 and 1e-6 round to zero steps (within PRICE_EPSILON of 0)
    @pytest.mark.parametrize("cap", [0, 0.0, 0.37, 1.01, -0.05, float("nan"),
                                     float("inf"), True, False, "0.2", None, 0.051,
                                     1e-7, 1e-6, 0.02])
    def test_cap_off_the_grid_or_out_of_range_is_refused(self, cap):
        with pytest.raises(ValueError, match="size_cap"):
            _settings(size_cap=cap)

    @pytest.mark.parametrize("cap", [0.05, 0.2, 0.35, 0.95, 1.0, 1])
    def test_cap_on_the_grid_is_accepted(self, cap):
        assert _settings(size_cap=cap).size_cap == cap

    def test_the_cap_is_normalised_onto_the_sweep_grid(self):
        # 0.05 * 7 is 0.35000000000000003; a live cap is float-equal to a
        # backtester.SIZE_CAP_SWEEP cell
        from kalshi_betting.backtester import SIZE_CAP_SWEEP
        assert _settings(size_cap=0.35).size_cap == round(0.05 * 7, 2)
        for cap in SIZE_CAP_SWEEP:
            assert _settings(size_cap=cap).size_cap in SIZE_CAP_SWEEP
        assert _settings(size_cap=0.05 * 7).size_cap == 0.35
        assert type(_settings(size_cap=1).size_cap) is float

    def test_the_band_comes_back_as_floats(self):
        s = _settings(spread_band=(0, 1))
        assert s.spread_band == (0.0, 1.0)
        assert all(type(x) is float for x in s.spread_band)
        # -0.0 is normalised to +0.0 by the backtest band's validator
        assert str(_settings(spread_band=(-0.0, 0.5)).spread_band[0]) == "0.0"

    def test_replace_re_validates(self):
        s = _settings()
        with pytest.raises(ValueError):
            dataclasses.replace(s, size_cap=0.37)
        with pytest.raises(ValueError):
            dataclasses.replace(s, interval_discount=0)
        with pytest.raises(ValueError):
            dataclasses.replace(s, spread_band=(0.6, 0.5))
        assert dataclasses.replace(s, size_cap=1.0).size_cap == 1.0

    def test_it_is_frozen(self):
        with pytest.raises(dataclasses.FrozenInstanceError):
            _settings().size_cap = 1.0

    def test_live_settings_reads_config_at_call_time(self, monkeypatch):
        # Every value differs from the shipped one, so a read of the shipped
        # constants cannot pass
        shipped = live_settings()
        monkeypatch.setattr(config, "TIME_SERIES_TIER_FLOORS", True)
        monkeypatch.setattr(config, "TIME_SERIES_SPREAD_BAND", (0.1, 0.6))
        monkeypatch.setattr(config, "TIME_SERIES_INTERVAL_PROB_DISCOUNT", 0.6)
        monkeypatch.setattr(config, "BUDGET_FRACTION", 0.35)
        monkeypatch.setattr(config, "TRADE_EXCLUDE_CATEGORIES", ("Economics",))
        monkeypatch.setattr(config, "TRADE_EXCLUDE_TAGS", ["Oil & Gas"])
        monkeypatch.setattr(config, "REBALANCE", True)
        monkeypatch.setattr(config, "MIN_PRICE_MOVE", 0.10)
        monkeypatch.setattr(config, "REBALANCE_MIN_DAYS_TO_MATURITY", 7)
        monkeypatch.setattr(config, "REBALANCE_MIN_DAYS_SINCE_TRADE", 2)
        monkeypatch.setattr(config, "SELL_AT", 0.85)
        monkeypatch.setattr(config, "SELL_MIN_DAYS", 3)
        monkeypatch.setattr(config, "BUY_MIN_DAYS_TO_CLOSE", 3)
        monkeypatch.setattr(config, "PAIR_CHOICE", config.PAIR_CHOICE_EXPECTED)
        # Values measured under exactly the rules set above
        days = make_k_by_days(tier_floors=True, spread_band=(0.1, 0.6),
                              buy_min_days_to_close=3, exclude_categories=("Economics",),
                              exclude_tags=("Oil & Gas",))
        monkeypatch.setattr(config, "K_BY_DAYS", days)
        expected = _settings(True, (0.1, 0.6), 0.6, 0.35,
                             ("Economics",), ("Oil & Gas",),
                             rebalance=True, min_price_move=0.10,
                             rebalance_min_days_to_maturity=7, rebalance_wait_days=2,
                             sell_at=0.85, sell_min_days=3, buy_min_days_to_close=3,
                             pair_choice="expected", k_by_days=days)
        assert live_settings() == expected
        # A minimum needs rebalancing on, a per-category k table needs nine
        # of these at fixed values and model mode seven, so those three are
        # checked apart
        assert all(getattr(expected, name) != getattr(shipped, name)
                   for name in config.LIVE_TOGGLE_FIELDS
                   if name not in ("rebalance", "category_k", "model"))
        monkeypatch.setattr(config, "REBALANCE", not shipped.rebalance)
        monkeypatch.setattr(config, "MIN_PRICE_MOVE", None)
        monkeypatch.setattr(config, "REBALANCE_MIN_DAYS_TO_MATURITY", None)
        assert live_settings().rebalance is (not shipped.rebalance)
        # Per-category k, with the toggles it holds at their fixed values
        table = make_k_table()
        assert shipped.category_k is None
        for constant, value in (("CATEGORY_K", table), ("TIME_SERIES_TIER_FLOORS", False),
                                ("TIME_SERIES_SPREAD_BAND", (0.0, 1.0)),
                                ("TRADE_EXCLUDE_CATEGORIES", None),
                                ("TRADE_EXCLUDE_TAGS", None), ("MIN_PRICE_MOVE", None),
                                ("SELL_AT", None), ("SELL_MIN_DAYS", None),
                                ("BUY_MIN_DAYS_TO_CLOSE", None), ("K_BY_DAYS", None)):
            monkeypatch.setattr(config, constant, value)
        assert live_settings().category_k == table
        # Model mode, with the toggles it holds at their fixed values
        assert shipped.model is None
        monkeypatch.setattr(config, "CATEGORY_K", None)
        monkeypatch.setattr(config, "MODEL", _pin())
        assert live_settings().model == _pin()

    def test_live_settings_refuses_an_invalid_constant(self, monkeypatch):
        monkeypatch.setattr(config, "BUDGET_FRACTION", 0.37)
        with pytest.raises(ValueError, match="size_cap"):
            live_settings()

    def test_the_shipped_values_resolve(self):
        s = live_settings()
        assert s == LiveSettings(
            tier_floors=config.TIME_SERIES_TIER_FLOORS,
            spread_band=config.TIME_SERIES_SPREAD_BAND,
            interval_discount=config.TIME_SERIES_INTERVAL_PROB_DISCOUNT,
            size_cap=config.BUDGET_FRACTION,
            exclude_categories=config.TRADE_EXCLUDE_CATEGORIES,
            exclude_tags=config.TRADE_EXCLUDE_TAGS,
            rebalance=config.REBALANCE,
            min_price_move=config.MIN_PRICE_MOVE,
            rebalance_min_days_to_maturity=config.REBALANCE_MIN_DAYS_TO_MATURITY,
            sell_at=config.SELL_AT,
            sell_min_days=config.SELL_MIN_DAYS,
            buy_min_days_to_close=config.BUY_MIN_DAYS_TO_CLOSE,
            category_k=config.CATEGORY_K,
            model=config.MODEL,
            pair_choice=config.PAIR_CHOICE,
            k_by_days=config.K_BY_DAYS,
        )
        assert type(s.tier_floors) is bool and type(s.rebalance) is bool

    def test_live_settings_refuses_an_invalid_sell_constant(self, monkeypatch):
        monkeypatch.setattr(config, "SELL_AT", 0.855)
        with pytest.raises(ValueError, match="sell_at"):
            live_settings()
        monkeypatch.setattr(config, "SELL_AT", None)
        monkeypatch.setattr(config, "SELL_MIN_DAYS", 3)
        with pytest.raises(ValueError, match="sell_min_days needs a sell level"):
            live_settings()

    def test_live_settings_refuses_an_invalid_rebalance_constant(self, monkeypatch):
        monkeypatch.setattr(config, "REBALANCE", 1)
        with pytest.raises(ValueError, match="rebalance"):
            live_settings()
        # A minimum off the 5c grid, then one with rebalancing off
        monkeypatch.setattr(config, "REBALANCE", True)
        monkeypatch.setattr(config, "MIN_PRICE_MOVE", 0.07)
        with pytest.raises(ValueError, match="min_price_move must be a multiple of 5c"):
            live_settings()
        monkeypatch.setattr(config, "REBALANCE", False)
        monkeypatch.setattr(config, "MIN_PRICE_MOVE", 0.10)
        with pytest.raises(ValueError, match="min_price_move needs rebalance on"):
            live_settings()
        # The days to maturity: not 0, 1 or 7, then one with rebalancing off
        monkeypatch.setattr(config, "MIN_PRICE_MOVE", None)
        monkeypatch.setattr(config, "REBALANCE", True)
        monkeypatch.setattr(config, "REBALANCE_MIN_DAYS_TO_MATURITY", 2)
        with pytest.raises(ValueError, match="rebalance_min_days_to_maturity must be 0, 1 or 7"):
            live_settings()
        monkeypatch.setattr(config, "REBALANCE", False)
        monkeypatch.setattr(config, "REBALANCE_MIN_DAYS_TO_MATURITY", 7)
        with pytest.raises(ValueError, match="rebalance_min_days_to_maturity needs rebalance on"):
            live_settings()

    def test_live_settings_refuses_an_invalid_skip_if_closing_constant(self, monkeypatch):
        # Not one of the menu's days: refused, naming the field
        monkeypatch.setattr(config, "BUY_MIN_DAYS_TO_CLOSE", 5)
        with pytest.raises(ValueError, match="buy_min_days_to_close must be"):
            live_settings()
        monkeypatch.setattr(config, "BUY_MIN_DAYS_TO_CLOSE", 14)
        assert live_settings().buy_min_days_to_close == 14

    def test_there_is_no_same_title_cap(self):
        # The bot trades time-series pairs only: LiveSettings holds no
        # same-title cap and config.py no constant for one, so nothing can
        # set one, by construction or by replace
        assert "same_title_size_cap" not in {f.name for f in dataclasses.fields(LiveSettings)}
        assert not hasattr(config, "SAME_TITLE_SIZE_CAP")
        assert not hasattr(live_settings(), "same_title_size_cap")
        with pytest.raises(TypeError, match="same_title_size_cap"):
            LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                         size_cap=0.2, same_title_size_cap=0.2)
        with pytest.raises(TypeError, match="same_title_size_cap"):
            dataclasses.replace(_settings(), same_title_size_cap=0.2)

    @pytest.mark.parametrize("field", ["exclude_categories", "exclude_tags"])
    @pytest.mark.parametrize("bad", [
        "Sports",            # a bare str would filter on its characters
        (), [],              # matches nothing: None is "any"
        ("",), ("  ",),      # an empty name, before or after stripping
        # "any" and "none" would read exactly like None
        ("any",), ("Sports", "ANY"), (" Any ",), ("none",), ("Sports", "NONE"),
        ("Sports", None), ("Sports", 7), (b"Sports",),
        {"Sports"},          # a set has no order to render or keep
        7, True,
    ])
    def test_a_filter_must_be_none_or_a_non_empty_tuple_of_names(self, field, bad):
        with pytest.raises(ValueError, match=field):
            _settings(**{field: bad})
        # replace re-validates it too
        with pytest.raises(ValueError, match=field):
            dataclasses.replace(_settings(), **{field: bad})

    @pytest.mark.parametrize("field", ["exclude_categories", "exclude_tags"])
    def test_a_filter_is_normalised_to_a_tuple_of_stripped_names(self, field):
        s = _settings(**{field: [" Sports ", "Oil & Gas"]})
        assert getattr(s, field) == ("Sports", "Oil & Gas")
        assert type(getattr(s, field)) is tuple
        # Order and case are kept (main._filter_by_category ignores case)
        assert getattr(_settings(**{field: ("b", "A")}), field) == ("b", "A")
        assert getattr(_settings(**{field: None}), field) is None

    def test_a_construction_without_the_filters_filters_nothing(self):
        s = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                         size_cap=0.2)
        assert s.exclude_categories is None and s.exclude_tags is None
        assert s.rebalance is False and s.min_price_move is None
        assert s.rebalance_min_days_to_maturity is None
        # The wait has no "off": it defaults to one week
        assert s.rebalance_wait_days == config.REBALANCE_WAIT_DAYS_DEFAULT == 7
        assert s.sell_at is None and s.sell_min_days is None
        assert s.buy_min_days_to_close is None and s.category_k is None
        assert s.model is None
        # The pair choice has no "off" either: it defaults to "Widest gap"
        assert s.pair_choice == config.PAIR_CHOICE_WIDEST == "widest"
        assert s.k_by_days is None
        # Defaulted and last of the toggles, after the four required ones;
        # origin, not a toggle, comes after them
        assert list(config.LIVE_TOGGLE_FIELDS)[:4] == [
            "tier_floors", "spread_band", "interval_discount", "size_cap"]
        assert list(config.LIVE_TOGGLE_FIELDS)[-13:] == [
            "exclude_categories", "exclude_tags", "rebalance", "min_price_move",
            "rebalance_min_days_to_maturity", "rebalance_wait_days", "sell_at",
            "sell_min_days", "buy_min_days_to_close", "category_k", "model", "pair_choice",
            "k_by_days"]
        assert [f.name for f in dataclasses.fields(LiveSettings)][-1] == "origin"
        assert LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                            size_cap=0.2, exclude_categories=("Sports",),
                            exclude_tags=("Hockey",)).exclude_tags == ("Hockey",)

    @pytest.mark.parametrize("name, value", [("TRADE_EXCLUDE_CATEGORIES", "Sports"),
                                             ("TRADE_EXCLUDE_TAGS", ())])
    def test_live_settings_refuses_an_invalid_filter(self, monkeypatch, name, value):
        monkeypatch.setattr(config, name, value)
        with pytest.raises(ValueError, match="exclude_categories" if "CATEG" in name else "exclude_tags"):
            live_settings()


# Pairs as (category, first tag) for TestTradeFilter's truth table
_FILED = (("Economics", "Fed"), ("Economics", "Oil"), ("Sports", "Basketball"),
          ("Sports", "Soccer"), ("Politics", "Fed"), ("Politics", "Basketball"))


class TestFilterNameRefusal:
    """
    config.filter_name_refusal says why one excluded category or tag would be
    refused — by the form check the defaults server reads every link's names
    through (config.check_filter_name, which defaults_server._name calls) or by
    LiveSettings — so the backtest page's filter bar can keep such a name out
    of the proposal it passes the Trading tab. A name it passes is one
    LiveSettings takes.
    """

    @pytest.mark.parametrize("field, name", [
        ("exclude_categories", "Sports"), ("exclude_categories", "Companies"),
        ("exclude_tags", "Golf"), ("exclude_tags", "Sports · Golf"),
        ("exclude_tags", "·Golf"), ("exclude_tags", "Golf (men's) ~ open!")])
    def test_a_name_it_passes_is_taken(self, field, name):
        assert config.filter_name_refusal(field, name) is None
        config.LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.5,
                            size_cap=1.0, **{field: (name,)})

    @pytest.mark.parametrize("field, name, words", [
        ("exclude_categories", "Any", "cannot hold the name"),
        ("exclude_categories", "none", "cannot hold the name"),
        ("exclude_categories", "Arts · Crafts", "is a tag tied to a category"),
        ("exclude_categories", " Sports", "no spaces around it"),
        ("exclude_categories", "Sports\u200b", "one printable name"),
        ("exclude_tags", "Sports · Any", "names no tag"),
        ("exclude_tags", "Sports ·", "must read"),
        ("exclude_tags", "Sports ·  Golf", "two spaces in a row"),
        ("exclude_tags", "NONE", "cannot hold the name")])
    def test_a_name_it_refuses_says_why(self, field, name, words):
        refusal = config.filter_name_refusal(field, name)
        assert refusal is not None and words in refusal, refusal

    def test_the_server_reads_names_through_the_same_check(self):
        from kalshi_betting import defaults_server
        for text in ("Sports ·  Golf", " Golf", "Golf\u200b", "Golf"):
            try:
                expected = config.check_filter_name(text, "exclude_tag")
            except ValueError as exc:
                with pytest.raises(ValueError) as caught:
                    defaults_server._name(text, "exclude_tag")
                assert str(caught.value) == str(exc)
            else:
                assert defaults_server._name(text, "exclude_tag") == expected == text


class TestTradeFilter:
    """config.trade_filter, the one definition of the category/tag filter: a
    pair trades unless its category is excluded or its first tag is excluded,
    where a plain excluded tag applies under every category and a tag tied to
    a category ("Sports · Basketball") under that one alone."""

    @staticmethod
    def _kept(excluded, tags):
        """The pairs of _FILED the filter keeps, in order."""
        keeps = config.trade_filter(_settings(exclude_categories=excluded, exclude_tags=tags))
        return [pair for pair in _FILED if keeps(*pair)]

    def test_the_separator_is_a_spaced_middle_dot(self):
        assert config.TAG_SCOPE_SEPARATOR == " · "

    @pytest.mark.parametrize("name, expected", [
        ("Sports · Basketball", ("Sports", "Basketball")),
        ("Basketball", (None, "Basketball")),
        # Only the spaced middle dot ties a tag
        ("Sports·Basketball", (None, "Sports·Basketball")),
        ("Sports - Basketball", (None, "Sports - Basketball")),
        ("Sports . Basketball", (None, "Sports . Basketball")),
        # Each half is stripped; the split is at the first separator
        ("Sports  ·  Basketball", ("Sports", "Basketball")),
        ("Climate and Weather · Oil & Gas", ("Climate and Weather", "Oil & Gas")),
        ("A · B · C", ("A", "B · C")),
    ])
    def test_split_tag(self, name, expected):
        assert config.split_tag(name) == expected

    @pytest.mark.parametrize("excluded, tags, expected", [
        # No filter keeps everything
        (None, None, list(_FILED)),
        # Excluded categories only: every other category in full
        (("Economics",), None, list(_FILED[2:])),
        (("Economics", "Sports"), None, list(_FILED[4:])),
        # Plain excluded tags only: that tag left out under every category
        (None, ("Basketball",),
         [("Economics", "Fed"), ("Economics", "Oil"), ("Sports", "Soccer"),
          ("Politics", "Fed")]),
        (None, ("Fed", "Soccer"),
         [("Economics", "Oil"), ("Sports", "Basketball"), ("Politics", "Basketball")]),
        # An excluded category and an excluded plain tag both leave pairs out
        (("Politics",), ("Basketball",),
         [("Economics", "Fed"), ("Economics", "Oil"), ("Sports", "Soccer")]),
        (("Sports",), ("Fed",), [("Economics", "Oil"), ("Politics", "Basketball")]),
        # A tied tag leaves out that tag in its own category alone
        (None, ("Sports · Basketball",),
         [("Economics", "Fed"), ("Economics", "Oil"), ("Sports", "Soccer"),
          ("Politics", "Fed"), ("Politics", "Basketball")]),
        (("Economics", "Politics"), ("Sports · Basketball",), [("Sports", "Soccer")]),
        # Every tag of a category left out leaves nothing of it
        (None, ("Sports · Basketball", "Sports · Soccer"),
         [("Economics", "Fed"), ("Economics", "Oil"), ("Politics", "Fed"),
          ("Politics", "Basketball")]),
        # A tied tag never applies under another category
        (("Economics",), ("Sports · Basketball", "Politics · Fed"),
         [("Sports", "Soccer"), ("Politics", "Basketball")]),
        # Plain and tied together: each leaves out its own pairs
        (None, ("Fed", "Sports · Basketball"),
         [("Economics", "Oil"), ("Sports", "Soccer"), ("Politics", "Basketball")]),
        # A tied tag in an excluded category is allowed, and leaves out nothing more
        (("Sports",), ("Sports · Basketball",), [pair for pair in _FILED if pair[0] != "Sports"]),
        # Excluding every category keeps nothing
        (("Economics", "Sports", "Politics"), None, []),
        # An excluded name no pair is filed under excludes nothing
        (("World",), None, list(_FILED)),
        (None, ("Hockey", "World · Fed"), list(_FILED)),
    ])
    def test_the_truth_table(self, excluded, tags, expected):
        assert self._kept(excluded, tags) == expected

    def test_a_category_or_tag_never_seen_trades(self):
        # The point of an exclude list: a category or tag nobody listed still trades
        keeps = config.trade_filter(_settings(exclude_categories=("Politics", "Sports"),
                                              exclude_tags=("Fed", "Economics · Oil")))
        assert keeps("Mentions", "Earnings") and keeps("A brand-new category", "General")
        assert keeps("Economics", "A brand-new tag")
        assert not keeps("Politics", "Fed") and not keeps("sports", "Soccer")
        assert not keeps("World", "fed") and not keeps("ECONOMICS", "oil")

    @pytest.mark.parametrize("excluded, tags", [
        (None, None), (("Economics",), None), (None, ("Basketball",)),
        (("Economics",), ("Sports · Basketball", "Politics · Fed")),
        (("economics", "POLITICS"), ("Fed", "sports · soccer")),
        (("Sports",), ("sports · Soccer", "Basketball")),
    ])
    def test_the_two_field_entry_point_is_the_same_rule(self, excluded, tags):
        # The dashboard holds the recorded fields only; it asks the very rule a run's
        # settings are kept by
        by_settings = config.trade_filter(_settings(exclude_categories=excluded,
                                                    exclude_tags=tags))
        by_fields = config.trade_filter_for(excluded, tags)
        assert all(by_fields(*pair) is by_settings(*pair) for pair in _FILED)
        assert [pair for pair in _FILED if by_fields(*pair)] == self._kept(excluded, tags)

    def test_the_trade_filter_is_built_by_the_two_field_entry_point(self):
        import ast
        import inspect
        tree = ast.parse(inspect.getsource(config.trade_filter))
        called = {n.func.id for n in ast.walk(tree)
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        assert "trade_filter_for" in called

    def test_names_are_compared_without_regard_to_case(self):
        # Both halves of a tied tag, the excluded categories, and the pair's own labels
        assert self._kept(("pOLITICS",), ("SPORTS · basketBALL",)) == [
            ("Economics", "Fed"), ("Economics", "Oil"), ("Sports", "Soccer")]
        keeps = config.trade_filter(
            _settings(exclude_categories=("Politics",), exclude_tags=("Sports · Basketball",)))
        assert not keeps("sports", "BASKETBALL") and not keeps("SPORTS", "basketball")
        assert keeps("ECONOMICS", "anything") and keeps("sports", "SOCCER")
        assert keeps("economics", "basketball")
        assert not keeps("politics", "anything")
        # Casefold, as the filter always compared: "ß" matches "SS"
        assert not config.trade_filter(_settings(exclude_tags=("Fußball",)))("Sports", "FUSSBALL")
        assert not config.trade_filter(
            _settings(exclude_categories=("Fußball",)))("FUSSBALL", "x")

    def test_plain_tags_keep_what_two_exclusions_say(self):
        # With no tied tag the filter is two tests: neither the category nor
        # the tag is excluded, in any case
        rng = random.Random(20261023)
        categories = ("Economics", "Sports", "Politics", "World", "Climate and Weather")
        tags = ("Basketball", "Soccer", "Fed", "General", "Oil & Gas", "Sports", "COVID")

        def recase(name):
            return rng.choice((name, name.upper(), name.lower(), name.swapcase()))

        def draw(pool):
            if rng.random() < 0.25:
                return None
            return tuple(recase(n) for n in rng.sample(pool, rng.randint(1, len(pool))))

        filters = 0
        kept = 0
        for _ in range(2000):
            settings = _settings(exclude_categories=draw(categories), exclude_tags=draw(tags))
            keeps = config.trade_filter(settings)
            out = {c.casefold() for c in settings.exclude_categories or ()}
            out_tags = {t.casefold() for t in settings.exclude_tags or ()}
            for c in categories:
                for t in tags:
                    for category, tag in ((c, t), (recase(c), recase(t))):
                        expected = (category.casefold() not in out
                                    and tag.casefold() not in out_tags)
                        assert keeps(category, tag) is expected, (settings, category, tag)
                        kept += expected
            filters += 1
        # Both verdicts were exercised
        assert filters == 2000 and 0 < kept < 2000 * len(categories) * len(tags) * 2

    def test_tied_tags_keep_what_a_category_by_category_exclusion_says(self):
        # Tied and plain tags, drawn at random, against the rule read per pair:
        # out when its category is excluded, its tag is excluded plainly, or
        # its (category, tag) is excluded tied
        rng = random.Random(20261024)
        categories = ("Economics", "Sports", "Politics", "World")
        tags = ("Basketball", "Soccer", "Fed", "General")
        tied_pool = [f"{c}{config.TAG_SCOPE_SEPARATOR}{t}" for c in categories for t in tags]
        for _ in range(500):
            excluded = (tuple(rng.sample(categories, rng.randint(1, 2)))
                        if rng.random() < 0.5 else None)
            names = rng.sample(tied_pool + list(tags), rng.randint(1, 6))
            names = tuple(rng.choice((n, n.upper(), n.lower())) for n in names)
            keeps = config.trade_filter(_settings(exclude_categories=excluded,
                                                  exclude_tags=names))
            out = {c.casefold() for c in excluded or ()}
            plain = {n.casefold() for n in names if config.split_tag(n)[0] is None}
            tied = {(c.casefold(), t.casefold()) for c, t in map(config.split_tag, names)
                    if c is not None}
            for c in categories:
                for t in tags:
                    expected = not (c.casefold() in out or t.casefold() in plain
                                    or (c.casefold(), t.casefold()) in tied)
                    assert keeps(c, t) is expected, (excluded, names, c, t)

    @pytest.mark.parametrize("excluded", [("Sports",), ("Economics", "sports"), ("SPORTS",)])
    def test_a_tied_tag_in_an_excluded_category_is_allowed(self, excluded):
        # Redundant, never an error: it can leave out nothing the category does not
        s = _settings(exclude_categories=excluded, exclude_tags=("Sports · Basketball",))
        assert s.exclude_tags == ("Sports · Basketball",)
        assert not config.trade_filter(s)("Sports", "Soccer")
        s = _settings(exclude_categories=excluded, exclude_tags=("Fed", "Sports · Basketball"))
        assert s.exclude_tags == ("Fed", "Sports · Basketball")

    @pytest.mark.parametrize("excluded", [None, ("Economics",), ("Economics", "Politics")])
    def test_a_tied_tag_with_its_category_not_excluded_excludes_that_tag(self, excluded):
        s = _settings(exclude_categories=excluded, exclude_tags=("Sports · Basketball",))
        assert s.exclude_tags == ("Sports · Basketball",)
        keeps = config.trade_filter(s)
        assert not keeps("Sports", "Basketball") and keeps("Sports", "Soccer")

    def test_a_tied_tag_is_kept_when_a_field_is_replaced(self):
        s = _settings(exclude_categories=("economics",), exclude_tags=("SPORTS · Basketball",))
        assert s.exclude_tags == ("SPORTS · Basketball",)
        # main.py lays --exclude-category over saved defaults this way: excluding
        # the tied tag's category too is allowed
        for excluded in (("Sports",), ("Economics", "sports"), None):
            assert (dataclasses.replace(s, exclude_categories=excluded).exclude_tags
                    == s.exclude_tags)
        assert dataclasses.replace(s, exclude_tags=None).exclude_tags is None
        # ... and a bad tag is still refused when the field is replaced
        with pytest.raises(ValueError, match="exclude_tags: .* names no tag"):
            dataclasses.replace(s, exclude_tags=("Sports · any",))

    @pytest.mark.parametrize("bad", [
        "Sports · ", " · Basketball", "Sports ·", "· Basketball", " · ", "·",
        "Sports ·  ", "  · Basketball", " ·  · ",
    ])
    def test_a_tied_tag_with_a_blank_half_is_refused(self, bad):
        # Never read as a plain tag, with a category excluded or not
        for excluded in (("Economics",), None):
            with pytest.raises(ValueError, match="exclude_tags: .* must read 'Category · Tag'"):
                _settings(exclude_categories=excluded, exclude_tags=(bad,))
            with pytest.raises(ValueError, match="must read 'Category · Tag'"):
                _settings(exclude_categories=excluded, exclude_tags=("Basketball", bad))

    @pytest.mark.parametrize("bad", ["Sports · any", "Sports · ANY", "Sports ·  Any "])
    def test_a_tied_tag_cannot_name_any(self, bad):
        with pytest.raises(ValueError, match="exclude_tags: .* names no tag; to exclude every "
                                             "tag of 'Sports', exclude the category"):
            _settings(exclude_tags=(bad,))

    def test_a_dot_inside_a_plain_name_is_not_a_tie(self):
        # A tie with a blank half is the dot alone, or a name that starts with
        # the dot and a space or ends with a space and the dot; any other dot
        # is part of a plain tag's name
        s = _settings(exclude_tags=("A·B", "U.S.·ish", "Q·R S"))
        assert s.exclude_tags == ("A·B", "U.S.·ish", "Q·R S")
        assert not config.trade_filter(s)("Sports", "a·b")
        assert config.trade_filter(s)("Sports", "a")

    @pytest.mark.parametrize("plain", ["·Basketball", "Sports·", "·Sports·", "··", "a ·b", "a· b"])
    def test_a_dot_with_no_space_beside_it_at_either_end_is_a_plain_tag(self, plain):
        # The boundary of the blank-half refusal: these have no category
        for excluded in (None, ("Economics",)):
            s = _settings(exclude_categories=excluded, exclude_tags=(plain,))
            assert s.exclude_tags == (plain,)
            assert config.split_tag(plain) == (None, plain)
            keeps = config.trade_filter(s)
            assert not keeps("Sports", plain.upper()) and keeps("Sports", "Basketball")
        # ... while one more space makes each a tie with a blank half
        for bad in ("· Basketball", "Sports ·"):
            with pytest.raises(ValueError, match="must read 'Category · Tag'"):
                _settings(exclude_tags=(bad,))

    @pytest.mark.parametrize("bad", [
        "Sports · Basketball", "Sports · ", " · Basketball", "Sports ·", "· Basketball",
        " · ", "·", "A · B · C", "Sports  ·  Basketball",
    ])
    def test_a_category_written_as_a_tied_tag_is_refused(self, bad):
        # With tags or without: excluding it would read as "Basketball of Sports
        # excluded" while it excluded nothing
        message = (rf"exclude_categories: {re.escape(repr(bad.strip()))} is a tag tied to a "
                   r"category; only a whole category can be excluded")
        for tags in (None, ("Basketball",), ("Politics · Fed",)):
            with pytest.raises(ValueError, match=message):
                _settings(exclude_categories=("Economics", bad), exclude_tags=tags)
            with pytest.raises(ValueError, match=message):
                _settings(exclude_categories=(bad,), exclude_tags=tags)
        # ... and when a field is replaced, as main.py lays --exclude-category over saved
        # defaults
        with pytest.raises(ValueError, match=message):
            dataclasses.replace(_settings(exclude_categories=("Economics",)),
                                exclude_categories=("Economics", bad))

    @pytest.mark.parametrize("name", ["A·B", "·Sports", "Sports·", "U.S. - Politics", "Oil & Gas"])
    def test_a_category_may_hold_a_dot_that_ties_nothing(self, name):
        s = _settings(exclude_categories=(name,))
        assert s.exclude_categories == (name,)
        assert not config.trade_filter(s)(name.upper(), "anything")
        assert config.trade_filter(s)("Sports", "anything")

    def test_a_saved_file_with_a_category_written_as_a_tied_tag_is_refused(self):
        # A file edited by hand, with no tags at all
        record = _with_toggles(exclude_categories=["Economics", "Sports · Basketball"],
                               exclude_tags=None)
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(record))
        for read in (config.read_saved_live_defaults, config.live_defaults):
            with pytest.raises(config.LiveDefaultsError,
                               match="'Sports · Basketball' is a tag tied to a category"):
                read()

    def test_a_save_round_trips_tied_tags(self):
        settings = _settings(exclude_categories=("Economics", "Politics"),
                             exclude_tags=("Sports · Basketball", "Sports · Pro Football"))
        saved = config.save_live_defaults(settings, source="")
        assert saved == settings and saved.exclude_tags == settings.exclude_tags
        again = config.read_saved_live_defaults()
        assert again == settings
        # The file still holds a plain list of names, the tie written as text
        stored = json.loads(config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8"))["settings"]
        assert stored["exclude_categories"] == ["Economics", "Politics"]
        assert stored["exclude_tags"] == ["Sports · Basketball", "Sports · Pro Football"]
        # The read-back filter is the same test
        keeps = config.trade_filter(again)
        assert [pair for pair in _FILED if keeps(*pair)] == [("Sports", "Soccer")]

    def test_a_saved_file_with_a_tied_tag_in_an_excluded_category_is_read(self):
        # Redundant, so allowed in a file too
        record = _with_toggles(exclude_categories=["Sports"],
                               exclude_tags=["Sports · Basketball"])
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(record))
        saved = config.read_saved_live_defaults()
        assert saved.exclude_categories == ("Sports",)
        assert saved.exclude_tags == ("Sports · Basketball",)
        assert config.live_defaults() == saved

    def test_the_argv_spells_a_tied_tag_as_one_flag(self):
        settings = _settings(exclude_categories=("Economics", "Politics"),
                             exclude_tags=("Sports · Basketball", "Fed"))
        # The exclusions come last but for the per-category k and model flags
        assert config.live_settings_argv(settings)[-6:] == [
            "--exclude-category=Economics", "--exclude-category=Politics",
            "--exclude-tag=Sports · Basketball", "--exclude-tag=Fed", "--no-category-k",
            "--no-model"]
        assert config.describe_trade_filter(settings) == (
            "exclude categories Economics, Politics; exclude tags Sports · Basketball, Fed")
        assert config.live_settings_argv(_settings())[-4:] == [
            "--no-exclude-category", "--no-exclude-tag", "--no-category-k", "--no-model"]
        assert config.describe_trade_filter(_settings()) == (
            "exclude categories none; exclude tags none")


class TestTimeSeriesSpreadRefusal:
    """The live spread rule: positivity, the entry floor, then the band's
    ceiling, with backtester._find_entry's order and PRICE_EPSILON placement."""

    def test_positivity_epsilon_sits_on_the_reject_side(self):
        s = _settings(tier_floors=False)
        assert time_series_spread_refusal(PRICE_EPSILON, 5, s) == SPREAD_NOT_POSITIVE
        assert time_series_spread_refusal(0.0, 5, s) == SPREAD_NOT_POSITIVE
        assert time_series_spread_refusal(-0.01, 5, s) == SPREAD_NOT_POSITIVE
        assert time_series_spread_refusal(2 * PRICE_EPSILON, 5, s) is None
        assert time_series_spread_refusal(0.0001, 5, s) is None

    def test_floor_epsilon_sits_on_the_keep_side(self):
        s = _settings()  # tiers on: 0.15 up to 15 days
        assert time_series_spread_refusal(0.15 - 2 * PRICE_EPSILON, 5, s) == SPREAD_BELOW_FLOOR
        assert time_series_spread_refusal(0.15 - PRICE_EPSILON / 2, 5, s) is None
        # 0.35 - 0.20 == 0.14999999999999997: kept on the 0.15 floor (TS-09)
        assert 0.35 - 0.20 < 0.15
        assert time_series_spread_refusal(0.35 - 0.20, 5, s) is None

    def test_ceiling_epsilon_sits_on_the_keep_side(self):
        s = _settings(spread_band=(0.0, 0.6))
        assert time_series_spread_refusal(0.6 + PRICE_EPSILON / 2, 5, s) is None
        assert time_series_spread_refusal(0.6 + 2 * PRICE_EPSILON, 5, s) == SPREAD_ABOVE_CEILING
        # 0.90 - 0.30 == 0.6000000000000001: kept at a 0.60 ceiling
        assert 0.90 - 0.30 > 0.6
        assert time_series_spread_refusal(0.90 - 0.30, 5, s) is None

    @pytest.mark.parametrize("spread, gap, verdict", [
        (0.18, 5, SPREAD_BELOW_FLOOR),     # the band's 0.20 floor, above the tier
        (0.20, 5, None),                   # exactly on it (TS-09)
        (0.25, 16, SPREAD_BELOW_FLOOR),    # the 0.30 long tier, above the floor
        (0.60, 5, None),                   # exactly on the ceiling
        (0.61, 5, SPREAD_ABOVE_CEILING),
    ])
    def test_tiers_on_band_020_060(self, spread, gap, verdict):
        s = _settings(spread_band=(0.2, 0.6))
        assert time_series_spread_refusal(spread, gap, s) == verdict

    def test_tiers_off_floor_zero(self):
        s = _settings(tier_floors=False)
        assert time_series_spread_refusal(0.0001, 20, s) is None
        assert time_series_spread_refusal(0.0, 20, s) == SPREAD_NOT_POSITIVE
        assert time_series_spread_refusal(-0.01, 20, s) == SPREAD_NOT_POSITIVE

    def test_the_floor_is_tested_before_the_ceiling(self):
        # 0.12 at 5 days is under the 0.15 tier AND over the 0.10 ceiling:
        # the floor is tested first, as _find_entry does
        s = _settings(spread_band=(0.0, 0.10))
        assert time_series_spread_refusal(0.12, 5, s) == SPREAD_BELOW_FLOOR
        # ... and positivity before both
        assert time_series_spread_refusal(-0.2, 5, s) == SPREAD_NOT_POSITIVE

    def test_the_floor_is_live_time_series_floor(self):
        for tiers in (True, False):
            for band in ((0.0, 1.0), (0.2, 0.6), (0.35, 0.9)):
                s = _settings(tier_floors=tiers, spread_band=band)
                for gap in (0, 15, 16, 30):
                    floor = config.live_time_series_floor(gap, s)
                    assert floor == min_price_diff_for_gap(
                        gap, spread_min=band[0], tier_floors=tiers)
                    if floor > PRICE_EPSILON:
                        assert time_series_spread_refusal(
                            floor - 2 * PRICE_EPSILON, gap, s) == SPREAD_BELOW_FLOOR


class TestMaxKellyFraction:
    """max_kelly_fraction, enrichment's affordability bound. Compared with ==:
    1 - 0.8 is 0.19999999999999996, and the bound must be exactly 0.20."""

    def test_a_time_series_pair_is_the_cap_and_any_other_type_zero(self):
        s = _settings()
        assert max_kelly_fraction("time_series", s) == 0.20
        # Any other type is never sized
        assert max_kelly_fraction("same_title", s) == 0.0

    def test_no_cap_time_series_is_one_minus_k_rounded(self):
        s = _settings(interval_discount=0.8, size_cap=1.0)
        assert 1.0 - 0.8 != 0.2
        assert max_kelly_fraction("time_series", s) == 0.2

    def test_k_of_one_bounds_time_series_at_zero(self):
        s = _settings(interval_discount=1.0, size_cap=1.0)
        assert max_kelly_fraction("time_series", s) == 0
        # Any other type is 0 at every k
        assert max_kelly_fraction("same_title", s) == 0.0

    @pytest.mark.parametrize("pair_type", [None, "bogus", "", "unknown", "same_title",
                                           "Time_Series", MagicMock().pair_type])
    def test_anything_but_time_series_is_bounded_at_zero(self, pair_type):
        for k in (0.6, 0.8, 1.0):
            for cap in (0.05, 0.2, 1.0):
                s = _settings(interval_discount=k, size_cap=cap)
                assert max_kelly_fraction(pair_type, s) == 0.0, (pair_type, k, cap)

    @pytest.mark.parametrize("pair_type", [None, "bogus", "", "same_title", "Time_Series",
                                           MagicMock().pair_type],
                             ids=["none", "bogus", "empty", "same_title", "capitalised", "mock"])
    def test_another_type_is_zero_by_its_own_rule_whatever_its_cap(self, monkeypatch,
                                                                    pair_type):
        # max_kelly_fraction refuses any other type itself, before it reads a
        # cap: a pair_size_cap that handed every type the per-trade cap would
        # still leave such a pair at 0, while a time-series pair keeps its bound
        monkeypatch.setattr(config, "pair_size_cap", lambda pair_type, size_cap: size_cap)
        for k in (0.6, 0.8, 1.0):
            for cap in (0.05, 0.2, 1.0):
                s = _settings(interval_discount=k, size_cap=cap)
                assert max_kelly_fraction(pair_type, s) == 0.0, (pair_type, k, cap)
                assert max_kelly_fraction("time_series", s) == min(cap, round(1.0 - k, 12))

    def test_the_round_is_what_keeps_the_count(self):
        s = _settings(interval_discount=0.8, size_cap=1.0)
        assert max_affordable_pairs(1_000_000, 0.8, max_kelly_fraction("time_series", s)) == 2500
        # the unrounded bound loses a contract on this round-number book
        assert max_affordable_pairs(1_000_000, 0.8, 1.0 - 0.8) == 2499

    def test_only_the_per_trade_cap_and_k_bound_a_time_series_pair(self):
        # No per-trade cap: 1 - k binds
        s = _settings(interval_discount=0.8, size_cap=1.0)
        assert max_kelly_fraction("time_series", s) == 0.2
        s = _settings(interval_discount=0.6, size_cap=1.0)
        assert max_kelly_fraction("time_series", s) == 0.4
        # A per-trade cap under 1 - k binds instead
        s = _settings(interval_discount=0.75, size_cap=0.1)
        assert max_kelly_fraction("time_series", s) == 0.1
        assert max_kelly_fraction("same_title", s) == 0.0


class TestPairSizeCap:
    """config.pair_size_cap, the one definition of a pair's per-trade cap: the
    per-trade cap for a time-series pair, 0 for any other type."""

    # Every cap the size-cap grid holds, as LiveSettings normalises it
    _GRID = [round(config.SIZE_CAP_STEP * steps, 2)
             for steps in range(1, round(1 / config.SIZE_CAP_STEP) + 1)]

    def test_it_takes_the_pair_type_and_the_per_trade_cap_alone(self):
        assert list(inspect.signature(pair_size_cap).parameters) == ["pair_type", "size_cap"]
        # A third argument (the same-title cap it no longer has) is refused
        with pytest.raises(TypeError):
            pair_size_cap("time_series", 0.2, 0.2)

    def test_a_time_series_pair_gets_the_per_trade_cap_at_every_cell(self):
        assert self._GRID[0] == 0.05 and self._GRID[-1] == 1.0 and len(self._GRID) == 20
        for cap in self._GRID:
            assert pair_size_cap("time_series", cap) == cap
            # ... and the cap a run's settings hold, normalised onto the grid
            assert pair_size_cap("time_series", _settings(size_cap=cap).size_cap) == cap

    @pytest.mark.parametrize("pair_type", ["same_title", "unknown", "", None, "bogus",
                                           "Time_Series", "time-series", MagicMock().pair_type])
    def test_any_other_type_gets_a_cap_of_zero(self, pair_type):
        # A cap of 0 sizes nothing and sells nothing, whatever the per-trade cap
        for cap in self._GRID:
            assert pair_size_cap(pair_type, cap) == 0.0, (pair_type, cap)

    def test_the_shipped_cap_is_on_the_grid(self):
        # It must resolve through LiveSettings, which validates it
        assert live_settings().size_cap == config.BUDGET_FRACTION
        assert config.BUDGET_FRACTION in self._GRID


class TestHeldPairFraction:
    """config.held_pair_fraction, the one definition of an add-on's size.

    Kelly sizes the whole position: a held pair (its held stake, the worth
    plus the fees paid for it) holds at most `fraction` of the portfolio
    value in all, and an add-on never takes a bigger share than a new pair
    would. Its budget is then kelly_budget(portfolio value, that share,
    cash), so it never spends more than the cash either. A wrong answer here
    stakes real money on a pair the account already holds.
    """

    def test_a_pair_holding_little_sizes_as_a_new_pair(self):
        # Nothing held: exactly the new-pair share
        assert held_pair_fraction(0.10, 0.0, 10_000.0) == 0.10
        # A little held and the cash binding: the add-on's budget is exactly a
        # new pair's, all $150 of the cash (10% of $10,000 less $1 is $999)
        little = held_pair_fraction(0.10, 1.0, 10_000.0)
        assert little == 0.10 - 1.0 / 10_000.0
        assert (kelly_budget(10_000.0, little, 150.0)
                == kelly_budget(10_000.0, 0.10, 150.0) == 150.0)

    def test_the_whole_position_binds_when_the_pair_holds_part_of_its_share(self):
        # 10% of a $211 portfolio is $21.10; the pair stakes $8, so the add-on
        # may take $13.10, and $150 of cash does not bind
        share = held_pair_fraction(0.10, 8.0, 211.0)
        assert share == 0.10 - 8.0 / 211.0
        assert kelly_budget(211.0, share, 150.0) == pytest.approx(13.10, abs=1e-12)
        # With $10 of cash the cash binds instead, as it does for any trade
        assert kelly_budget(211.0, share, 10.0) == 10.0

    def test_a_stake_with_its_fees_leans_safe_at_unchanged_prices(self):
        # A pair bought its whole 10% share of $205.00: $19.60 of contracts
        # and $0.90 of fees. At unchanged prices the portfolio value is
        # $204.10, the fees being spent. Its stake with the fees, $20.50, is
        # above 10% of $204.10 ($20.41): nothing is missing
        assert held_pair_fraction(0.10, 19.60 + 0.90, 204.10) < 0
        # With the fees left out of the stake, $0.81 would read as missing,
        # enough for one more contract pair at these prices every run
        share = held_pair_fraction(0.10, 19.60, 204.10)
        assert share > 0
        assert kelly_budget(204.10, share, 184.50) == pytest.approx(0.81, abs=1e-9)

    @pytest.mark.parametrize("held_stake", [21.1000001, 25.0, 211.0])
    def test_a_pair_above_its_kelly_share_adds_nothing(self, held_stake):
        # Just above 10% of $211 (a stake of exactly $21.10 would rest on
        # 21.1 / 211.0 rounding to exactly 0.1 in floating point), and well above
        assert held_pair_fraction(0.10, held_stake, 211.0) <= 0

    @pytest.mark.parametrize("portfolio_value", [0.0, -5.0, math.nan, math.inf])
    def test_no_portfolio_value_adds_nothing(self, portfolio_value):
        # Not a positive, finite value: at +inf the held pair would read as
        # holding none of its share, and the add-on would take all of it
        assert held_pair_fraction(0.10, 0.0, portfolio_value) == 0.0
        assert held_pair_fraction(0.10, 8.0, portfolio_value) == 0.0

    @pytest.mark.parametrize("fraction, held_stake, portfolio_value", [
        (math.nan, 8.0, 211.0),
        (0.10, math.nan, 211.0),
        (0.10, 8.0, math.nan),
        (0.10, math.inf, 211.0),
        (0.10, 8.0, math.inf),
        (0.10, math.inf, math.inf),
    ])
    def test_a_result_that_is_not_a_number_adds_nothing(self, fraction, held_stake,
                                                         portfolio_value):
        # min(fraction, nan) is fraction, which would read garbage as a full
        # share, so the difference is tested before min
        assert held_pair_fraction(fraction, held_stake, portfolio_value) == 0.0

    @pytest.mark.parametrize("fraction, held_stake", [
        (math.inf, 8.0),
        (0.10, -math.inf),
    ])
    def test_an_infinite_share_adds_nothing(self, fraction, held_stake):
        # Each makes the difference +inf, and min would then return the whole
        # fraction (0.10 for the stake, inf for the share): refused before min
        assert held_pair_fraction(fraction, held_stake, 211.0) == 0.0

    @pytest.mark.parametrize("fraction", [0.05, 0.10, 0.25, 1.0])
    def test_nothing_held_and_no_other_position_is_exactly_a_new_pair(self, fraction):
        assert held_pair_fraction(fraction, 0.0, 200.0) == fraction


class TestContractPayout:
    """CONTRACT_PAYOUT_DOLLARS: what one winning contract pays.

    A contract pays $1 if it wins and nothing if it loses, so an open
    position is worth at most $1 per contract held. A production run refuses
    Kalshi's value of the open positions above that bound; a wrong constant
    would let a value in the wrong units size every trade.
    """

    def test_a_contract_pays_one_dollar(self):
        assert config.CONTRACT_PAYOUT_DOLLARS == 1.0
        assert type(config.CONTRACT_PAYOUT_DOLLARS) is float


class TestTakeProfitHoldDays:
    """TAKE_PROFIT_HOLD_DAYS: how many days in a row the backtest's sell rule
    needs a position at its level before selling it (backtest-only).

    Shipped at 3: the checkpoint and the two days before it. It must be a
    whole number from 1 to 7 (backtester._resolve_hold_days refuses anything
    else), so every daily check falls within the week since the previous
    checkpoint.
    """

    def test_three_days_ship(self):
        assert config.TAKE_PROFIT_HOLD_DAYS == 3
        assert type(config.TAKE_PROFIT_HOLD_DAYS) is int


class TestTakeProfitLevelsAndMinDays:
    """TAKE_PROFIT_LEVELS and TAKE_PROFIT_MIN_DAYS: the backtest dashboard's
    sell levels and its minimum-days options (backtest-only).

    The levels are every 1% from 80% to 100%, each the float nearest its
    percent over 100, so a level prints as its percent (0.81 reads "81") and
    equals the literal a test or a reader would write. The day options are
    1 to 7, 14 and 21, ascending whole numbers, none repeated, which
    backtester.run_backtest_sweep checks before its fetch.
    """

    def test_twenty_one_levels_from_80_to_100_percent_ship(self):
        assert len(config.TAKE_PROFIT_LEVELS) == 21
        assert config.TAKE_PROFIT_LEVELS[0] == 0.80 and config.TAKE_PROFIT_LEVELS[-1] == 1.0
        assert config.TAKE_PROFIT_LEVELS == tuple(sorted(set(config.TAKE_PROFIT_LEVELS)))
        for percent, level in zip(range(80, 101), config.TAKE_PROFIT_LEVELS, strict=True):
            assert level == float(f"0.{percent}" if percent < 100 else "1.0")
            assert type(level) is float

    def test_nine_day_options_ship(self):
        assert config.TAKE_PROFIT_MIN_DAYS == (1, 2, 3, 4, 5, 6, 7, 14, 21)
        assert all(type(days) is int for days in config.TAKE_PROFIT_MIN_DAYS)


class TestCandleNoAskCeiling:
    """CANDLE_NO_ASK_CEILING: the highest NO ask a candle can carry, which is
    no quote. historical clamps to it and refuses it; the backtester's alias
    is the same object."""

    def test_one_value_everywhere(self):
        from kalshi_betting import historical

        assert config.CANDLE_NO_ASK_CEILING == 0.99
        assert historical.CANDLE_NO_ASK_CEILING is config.CANDLE_NO_ASK_CEILING
        assert backtester._CANDLE_NO_ASK_CEILING is config.CANDLE_NO_ASK_CEILING


class TestTakeProfitReached:
    """take_profit_reached: the sell rule's one test at a check — a position
    with a potential profit sells once its realized profit reaches sell_at of
    it, less PRICE_EPSILON of float noise. backtester._sells_at decides with
    it, so it is the backtest's rule exactly."""

    def test_at_and_around_the_level(self):
        # 80% of a $10 potential profit is $8
        assert config.take_profit_reached(0.8, 8.0, 10.0) is True
        assert config.take_profit_reached(0.8, 9.5, 10.0) is True
        # Float noise below the level still reaches it ...
        assert config.take_profit_reached(0.8, 8.0 - PRICE_EPSILON, 10.0) is True
        assert config.take_profit_reached(0.8, 8.0 - PRICE_EPSILON / 2, 10.0) is True
        # ... a real shortfall does not
        assert config.take_profit_reached(0.8, 8.0 - 2 * PRICE_EPSILON, 10.0) is False
        assert config.take_profit_reached(0.8, 7.99, 10.0) is False
        # 0.1 + 0.2 is 0.30000000000000004 and 0.3 is a hair below it: both reach 0.3
        assert config.take_profit_reached(0.3, 0.1 + 0.2, 1.0) is True
        assert config.take_profit_reached(1.0, 0.3, 0.1 + 0.2) is True

    @pytest.mark.parametrize("potential", [0.0, -0.0, -0.01, -5.0])
    def test_no_potential_profit_never_sells(self, potential):
        assert config.take_profit_reached(0.8, 100.0, potential) is False
        assert config.take_profit_reached(0.01, 0.0, potential) is False

    def test_it_is_the_backtests_test(self):
        rng = random.Random(1207)
        for _ in range(2000):
            level = rng.choice(config.TAKE_PROFIT_LEVELS)
            potential = rng.uniform(-1.0, 20.0)
            realized = level * potential + rng.choice([-1, 1]) * rng.choice(
                [0.0, PRICE_EPSILON / 2, PRICE_EPSILON, 2 * PRICE_EPSILON, rng.uniform(0, 1)])
            assert (config.take_profit_reached(level, realized, potential)
                    is backtester._sells_at(level, realized, potential))
            assert config.take_profit_reached(level, realized, potential) is (
                potential > 0 and realized >= level * potential - PRICE_EPSILON)

    def test_a_level_reached_is_reached_at_every_lower_level(self):
        rng = random.Random(1208)
        levels = config.TAKE_PROFIT_LEVELS
        for _ in range(500):
            potential = rng.uniform(0.01, 20.0)
            realized = rng.uniform(0.7, 1.05) * potential
            reached = [config.take_profit_reached(level, realized, potential) for level in levels]
            # True for a prefix of the ascending levels, then False
            assert reached == sorted(reached, reverse=True)


class TestReachedEveryCheck:
    """reached_every_check: take_profit_reached at every daily check."""

    def test_every_check_must_reach_the_level(self):
        assert config.reached_every_check(0.8, [(8.0, 10.0), (9.0, 10.0), (8.5, 10.0)]) is True
        assert config.reached_every_check(0.8, [(8.0, 10.0), (7.0, 10.0), (8.5, 10.0)]) is False
        # One check with no potential profit holds the sale back
        assert config.reached_every_check(0.8, [(8.0, 10.0), (1.0, 0.0)]) is False

    @pytest.mark.parametrize("checks", [[], (), iter([])])
    def test_no_checks_never_sells(self, checks):
        # A position that was never valued has shown nothing: fail closed,
        # where all() of nothing would read as a sale
        assert config.reached_every_check(0.8, checks) is False
        assert config.reached_every_check(0.01, checks) is False

    def test_any_iterable_of_checks(self):
        checks = [(8.0, 10.0), (9.0, 10.0)]
        assert config.reached_every_check(0.8, iter(checks)) is True
        assert config.reached_every_check(0.8, tuple(checks)) is True

    def test_it_is_the_backtests_rule(self):
        rng = random.Random(1209)
        for _ in range(500):
            level = rng.choice(config.TAKE_PROFIT_LEVELS)
            checks = [(rng.uniform(-2.0, 10.0), rng.uniform(-1.0, 10.0))
                      for _ in range(rng.randint(1, 4))]
            assert (config.reached_every_check(level, checks)
                    is backtester._reached_every_day(level, checks))


class TestDaysToMaturity:
    """days_to_maturity: whole days from a date to a position's last close
    date — what the sell rule's minimum of days reads. Unknown when any close
    date is (a position whose maturity cannot be read is never sold under a
    minimum)."""

    def test_the_latest_close_date_decides(self):
        day = date(2026, 1, 12)
        assert config.days_to_maturity([date(2026, 1, 20), date(2026, 2, 2)], day) == 21
        assert config.days_to_maturity([date(2026, 2, 2), date(2026, 1, 20)], day) == 21
        assert config.days_to_maturity([date(2026, 1, 13)], day) == 1

    def test_zero_on_the_closing_date_and_negative_after_it(self):
        day = date(2026, 1, 12)
        assert config.days_to_maturity([date(2026, 1, 12), date(2026, 1, 5)], day) == 0
        assert config.days_to_maturity([date(2026, 1, 10), date(2026, 1, 5)], day) == -2

    @pytest.mark.parametrize("closes", [[], [None], [date(2026, 2, 2), None],
                                        [None, date(2026, 2, 2)]])
    def test_unknown_when_any_date_is_or_there_are_none(self, closes):
        assert config.days_to_maturity(closes, date(2026, 1, 12)) is None

    def test_any_iterable_of_dates(self):
        closes = (d for d in [date(2026, 1, 20), date(2026, 2, 2)])
        assert config.days_to_maturity(closes, date(2026, 1, 12)) == 21


class TestDaysLeftReached:
    """days_left_reached: the "Rebalance until" test. Always with no minimum,
    never with an unknown number of days, otherwise at least the minimum."""

    @pytest.mark.parametrize("left", [None, -2, 0, 1, 6, 7, 8, 400])
    def test_no_minimum_always_allows(self, left):
        assert config.days_left_reached(left, None) is True

    @pytest.mark.parametrize("min_days", [1, 7])
    def test_an_unknown_number_of_days_never_allows(self, min_days):
        assert config.days_left_reached(None, min_days) is False

    @pytest.mark.parametrize("left, at_one, at_seven", [
        (-2, False, False), (0, False, False), (1, True, False), (6, True, False),
        # 7 days left still rebalances at 7; 6 does not
        (7, True, True), (8, True, True)])
    def test_at_least_the_minimum(self, left, at_one, at_seven):
        assert config.days_left_reached(left, 1) is at_one
        assert config.days_left_reached(left, 7) is at_seven

    def test_it_reads_days_to_maturity_on_utc_dates(self):
        # A run at 16:00 UTC and a close at 03:59 UTC the next day: one UTC date
        # apart, so 1 day left, though under 12 hours
        left = config.days_to_maturity([date(2026, 1, 13)], date(2026, 1, 12))
        assert left == 1
        assert config.days_left_reached(left, 1) and not config.days_left_reached(left, 7)

    def test_a_datetime_is_refused(self):
        # Two datetimes differ by whole 24-hour spans: a close at 08:00 three
        # calendar days after a 16:00 check would read 2 days, not 3. A
        # datetime is a date by subclass, so it is refused by name
        close = datetime(2026, 1, 15, 8, 0, tzinfo=UTC)
        now = datetime(2026, 1, 12, 16, 0, tzinfo=UTC)
        assert config.days_to_maturity([close.date()], now.date()) == 3
        for closes, day in (([close], now), ([close], now.date()),
                            ([close.date()], now), ([date(2026, 2, 2), close], now.date()),
                            ([None, close], now.date())):
            with pytest.raises(TypeError, match="calendar dates"):
                config.days_to_maturity(closes, day)


class TestClosesFarEnough:
    """closes_far_enough: the "Skip if closing within" test. A purchase passes
    only when every market it buys closes at least the minimum of 24-hour
    spans after the moment the bot looks; exactly the minimum passes. Always
    with no minimum; never with no close, an unknown close or one with no time
    zone; and a moment with no time zone is a caller's mistake."""

    # The moment the bot looks, in UTC
    _NOW = datetime(2026, 11, 14, 15, 30, tzinfo=UTC)

    @pytest.mark.parametrize("closes", [
        [], [None], [datetime(2026, 11, 14)], [_NOW - timedelta(days=30)], ["2027-01-01"],
        [_NOW + timedelta(days=1), _NOW + timedelta(days=60)]])
    def test_no_minimum_always_passes(self, closes):
        assert config.closes_far_enough(closes, self._NOW, None) is True
        # ... even at a moment with no time zone: nothing is compared
        assert config.closes_far_enough(closes, datetime(2026, 11, 14), None) is True

    @pytest.mark.parametrize("min_days", [3, 7, 14])
    def test_exactly_the_minimum_passes_and_a_second_less_fails(self, min_days):
        at = self._NOW + timedelta(days=min_days)
        assert config.closes_far_enough([at], self._NOW, min_days) is True
        assert config.closes_far_enough([at + timedelta(seconds=1)], self._NOW, min_days) is True
        assert config.closes_far_enough([at - timedelta(seconds=1)], self._NOW,
                                        min_days) is False
        # A whole day short fails too
        assert config.closes_far_enough([at - timedelta(days=1)], self._NOW, min_days) is False

    def test_the_earlier_close_decides(self):
        far = self._NOW + timedelta(days=30)
        week = self._NOW + timedelta(days=7)
        assert config.closes_far_enough([week, far], self._NOW, 7) is True
        # The earlier market a second short fails the pair, in either order
        for closes in ([week - timedelta(seconds=1), far], [far, week - timedelta(seconds=1)]):
            assert config.closes_far_enough(closes, self._NOW, 7) is False

    @pytest.mark.parametrize("unread", [
        None, datetime(2027, 1, 1), date(2027, 1, 1), "2027-01-01T00:00:00Z", 1798761600],
        ids=["none", "naive datetime", "a date", "text", "a number"])
    def test_an_unknown_or_naive_close_fails_however_far_off(self, unread):
        far = self._NOW + timedelta(days=60)
        assert config.closes_far_enough([unread], self._NOW, 7) is False
        # ... and fails a pair whose other market closes far enough
        assert config.closes_far_enough([far, unread], self._NOW, 7) is False
        assert config.closes_far_enough([far], self._NOW, 7) is True

    def test_no_close_at_all_fails(self):
        assert config.closes_far_enough([], self._NOW, 7) is False
        assert config.closes_far_enough(iter(()), self._NOW, 3) is False

    def test_any_iterable_of_closes_is_read(self):
        closes = (self._NOW + timedelta(days=d) for d in (8, 9))
        assert config.closes_far_enough(closes, self._NOW, 7) is True

    def test_a_moment_with_no_time_zone_is_refused(self):
        naive = datetime(2026, 11, 14, 15, 30)
        with pytest.raises(ValueError, match="tz-aware now"):
            config.closes_far_enough([self._NOW + timedelta(days=30)], naive, 7)
        with pytest.raises(ValueError, match="tz-aware now"):
            config.closes_far_enough([], naive, 3)

    def test_a_close_in_another_zone_is_compared_as_the_same_moment(self):
        # 7 days after the moment, written in Los Angeles time (PST, UTC-8)
        zone = ZoneInfo("America/Los_Angeles")
        at = (self._NOW + timedelta(days=7)).astimezone(zone)
        assert config.closes_far_enough([at], self._NOW, 7) is True
        assert config.closes_far_enough([at - timedelta(seconds=1)], self._NOW, 7) is False

    @pytest.mark.parametrize("now, wall_hours, between_passes", [
        # Clocks go back an hour on 2026-11-01 in Los Angeles: seven wall-clock
        # days after noon PDT on 2026-10-29 is 169 hours on, so a close half an
        # hour past the 168th hour passes, though a wall-clock rule would refuse it
        (datetime(2026, 10, 29, 12, tzinfo=ZoneInfo("America/Los_Angeles")), 169, True),
        # ... and forward an hour on 2027-03-14: seven wall-clock days after
        # noon PST on 2027-03-10 is 167 hours on, so a close half an hour
        # before the 168th hour fails, though a wall-clock rule would pass it
        (datetime(2027, 3, 10, 12, tzinfo=ZoneInfo("America/Los_Angeles")), 167, False),
    ], ids=["clocks go back", "clocks go forward"])
    def test_a_los_angeles_moment_across_a_clock_change_still_means_168_hours(
            self, now, wall_hours, between_passes):
        # The cutoff is 7 x 24 hours on, whatever zone the moment is written in
        week = now.astimezone(UTC) + timedelta(hours=168)
        assert config.closes_far_enough([week], now, 7) is True
        assert config.closes_far_enough([week - timedelta(seconds=1)], now, 7) is False
        # Seven days added on the Los Angeles wall clock land an hour away
        wall = (now + timedelta(days=7)).astimezone(UTC)
        assert wall - now.astimezone(UTC) == timedelta(hours=wall_hours)
        between = min(wall, week) + timedelta(minutes=30)
        assert config.closes_far_enough([between], now, 7) is between_passes


class TestHeldPairWinProb:
    """config.held_pair_win_prob: the chance a held pair pays, at today's quotes.

    It is the chance a new trade of the pair would be sized with, so a held
    pair and a new one are never judged by two models.
    """

    @pytest.mark.parametrize("pair_type", ["same_title", None, "", "bogus", "Time_Series",
                                           MagicMock().pair_type],
                             ids=["same_title", "none", "empty", "bogus", "capitalised", "mock"])
    def test_any_other_pair_type_has_no_chance_to_read(self, monkeypatch, pair_type):
        # Control: a time-series pair on these quotes has a chance
        quotes = (0.22, 0.80, 0.63, 0.40)
        assert config.held_pair_win_prob("time_series", *quotes, 0.8) is not None
        # Any other type has none, whatever the quotes and k (even ones that
        # are not numbers), and the model is never read for it

        def unread(*args, **kwargs):
            raise AssertionError("the model was read for a pair that is not time-series")

        monkeypatch.setattr(config, "time_series_mid_spread", unread)
        monkeypatch.setattr(config, "time_series_profit_prob", unread)
        for case in (quotes, (0.5, 0.5, 0.5, 0.5), (float("nan"), 0, 0, 0)):
            for k in (0.8, float("nan")):
                assert config.held_pair_win_prob(pair_type, *case, k) is None, (case, k)

    def test_a_time_series_pair_reads_the_mid_spread(self):
        quotes = (0.22, 0.80, 0.63, 0.40)
        expected = config.time_series_profit_prob(config.time_series_mid_spread(*quotes), 0.8)
        assert config.held_pair_win_prob("time_series", *quotes, 0.8) == expected
        # mid A = (0.22 + 0.20) / 2 = 0.21, mid B = (0.63 + 0.60) / 2 = 0.615
        assert expected == pytest.approx(1 - 0.8 * (0.615 - 0.21), abs=1e-12)

    @pytest.mark.parametrize("quotes", [(0.30, 0.65, 0.60, 0.42), (0.30, 0.72, 0.60, 0.35)])
    def test_a_crossed_book_on_either_market_has_no_chance_to_read(self, quotes):
        # YES ask + NO ask under 1: the YES ask sits below the market's own YES bid
        assert config.held_pair_win_prob("time_series", *quotes, 0.8) is None

    @pytest.mark.parametrize("quotes", [(0.60, 0.45, 0.30, 0.75), (0.30, 0.72, 0.30, 0.72)])
    def test_a_mid_spread_not_above_zero_has_no_chance_to_read(self, quotes):
        # The model would read it as a sure win; a new trade is refused here too
        assert config.time_series_mid_spread(*quotes) <= 0
        assert config.held_pair_win_prob("time_series", *quotes, 0.8) is None

    @pytest.mark.parametrize("k", [float("nan"), float("inf")])
    def test_a_k_that_is_not_a_number_has_no_chance_to_read(self, k):
        assert config.held_pair_win_prob("time_series", 0.22, 0.80, 0.63, 0.40, k) is None

    def test_a_book_one_float_step_short_of_uncrossed_is_read(self):
        quotes = (0.3, 1.0 - 0.3 - 1e-12, 0.6, 0.4)
        assert config.held_pair_win_prob("time_series", *quotes, 0.8) is not None

    @pytest.mark.parametrize("place", range(4))
    @pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
    def test_a_quote_that_is_not_a_number_has_no_chance_to_read(self, place, bad):
        quotes = [0.22, 0.80, 0.63, 0.40]
        quotes[place] = bad
        # Without the check a NaN quote reads as a mid spread of zero: a sure win
        assert config.held_pair_win_prob("time_series", *quotes, 0.8) is None


class TestSettledBids:
    """config.settled_bids: the bids a paid-out market reads as, its settlement price.

    A Kelly trim of a lone leg reads the paid-out earlier market this way, so the
    pair arithmetic (held_pair_win_prob, the sale value) runs unchanged, live and
    in the backtest alike.
    """

    def test_each_result_reads_as_its_settlement_price(self):
        assert config.settled_bids("yes") == (1.0, 0.0)
        assert config.settled_bids("no") == (0.0, 1.0)

    @pytest.mark.parametrize("result", ["void", "", "Yes", None, 1])
    def test_any_other_result_is_refused(self, result):
        with pytest.raises(ValueError, match="'yes' or 'no'"):
            config.settled_bids(result)

    def test_a_lone_later_leg_after_the_earlier_market_paid_nothing(self):
        # YES was held on the earlier market A and NO is still held on the later
        # market B. A settled "no", so its asks read 0 (YES) and 1 (NO): the
        # chance is 1 - k x B's midpoint. B: YES ask 0.14, NO ask 0.88, so its
        # YES bid is 0.12 and its midpoint 0.13; at k 0.7 that is 0.909
        yes_bid_a, no_bid_a = config.settled_bids("no")
        chance = config.held_pair_win_prob("time_series", 1.0 - no_bid_a, 1.0 - yes_bid_a,
                                           0.14, 0.88, 0.7)
        assert chance == pytest.approx(1 - 0.7 * 0.13, abs=1e-12)

    def test_the_later_leg_cannot_win_once_the_earlier_market_paid_out_yes(self):
        # The event happened by A's deadline, so B must settle "yes" too and the
        # NO held on B cannot win: no chance to read, so nothing is trimmed
        yes_bid_a, no_bid_a = config.settled_bids("yes")
        assert config.held_pair_win_prob("time_series", 1.0 - no_bid_a, 1.0 - yes_bid_a,
                                         0.14, 0.88, 0.7) is None


class TestKellyHoldFraction:
    """config.kelly_hold_fraction: the share of the portfolio a held pair may keep.

    Keeping a pair that sells for s is the bet of buying it at s, so the
    share is Kelly's for that bet: (p - s) / (1 - s) at a $1 payout.
    """

    def test_it_is_kellys_share_for_a_bet_bought_at_the_sale_value(self):
        # p - q / b with b = (1 - s) / s: 0.9 - 0.1 * 0.6 / 0.4
        assert config.kelly_hold_fraction(0.9, 0.6) == pytest.approx(0.9 - 0.1 * 0.6 / 0.4)
        assert config.kelly_hold_fraction(0.9, 0.6) == pytest.approx(0.75)

    def test_a_better_sale_price_lets_the_pair_keep_less(self):
        shares = [config.kelly_hold_fraction(0.9, s / 100) for s in range(1, 100)]
        assert shares == sorted(shares, reverse=True)
        assert all(0.0 <= share <= 1.0 for share in shares)

    @pytest.mark.parametrize("sale", [0.9, 0.95, 1.0, 1.5])
    def test_nothing_is_kept_once_the_sale_pays_what_holding_is_expected_to(self, sale):
        assert config.kelly_hold_fraction(0.9, sale) == 0.0

    @pytest.mark.parametrize("win, sale", [(1.5, 1.0), (3.0, 2.0), (1.2, 1.1)])
    def test_a_sale_at_or_above_the_payout_keeps_nothing_whatever_the_chance(self, win, sale):
        # Never a division by zero or a share below 0, even for a chance above 1
        assert config.kelly_hold_fraction(win, sale) == 0.0

    @pytest.mark.parametrize("sale", [0.0, -0.01])
    def test_everything_is_kept_when_the_sale_returns_nothing(self, sale):
        assert config.kelly_hold_fraction(0.9, sale) == 1.0

    @pytest.mark.parametrize("win, sale", [(float("nan"), 0.5), (0.9, float("nan")),
                                           (float("inf"), 0.5), (0.9, float("inf"))])
    def test_everything_is_kept_when_a_number_cannot_be_read(self, win, sale):
        assert config.kelly_hold_fraction(win, sale) == 1.0

    def test_it_sits_above_the_share_a_new_trade_would_buy(self):
        # Selling returns less than buying costs, so the size a run sells down
        # to is above the size it buys up to: it never does both at one price
        p, bid, ask = 0.9, 0.58, 0.62
        buy = (p - ask) / (1 - ask)
        assert config.kelly_hold_fraction(p, bid) > buy


def _flat_sale(price: float, depth: int | None = None):
    """A net_sale that sells any count at one net price, up to `depth` pairs."""
    def net_sale(pairs: int) -> float | None:
        if depth is not None and pairs > depth:
            return None
        return pairs * price
    return net_sale


class TestKellyTrimCount:
    """config.kelly_trim_count: how many contract pairs of a held pair to sell.

    The pair keeps at most min(cap, kelly_hold_fraction) of the portfolio
    value, counted at what selling returns; a worse sale price only ever
    lowers the count.
    """

    def test_a_pair_within_its_share_sells_nothing(self):
        # 100 pairs worth $0.60 each are 6% of $1,000, under the 10% cap
        trim = config.kelly_trim_count(100, 1_000.0, 0.9, 0.10, 0.60, _flat_sale(0.60))
        assert trim.sell == 0

    def test_a_pair_past_the_cap_is_sold_down_to_it(self):
        # 300 pairs at $0.60 are 18% of $1,000; 10% keeps floor(100 / 0.60) = 166
        trim = config.kelly_trim_count(300, 1_000.0, 0.9, 0.10, 0.60, _flat_sale(0.60))
        assert trim.sell == 300 - 166
        assert (300 - trim.sell) * 0.60 <= 0.10 * 1_000.0 < (300 - trim.sell + 1) * 0.60

    def test_kelly_binds_when_it_is_below_the_cap(self):
        # p 0.70, sale value 0.60: Kelly's share is 0.10 / 0.40 = 25%, under a 100% cap
        trim = config.kelly_trim_count(1_000, 1_000.0, 0.70, 1.0, 0.60, _flat_sale(0.60))
        assert trim.sell == 1_000 - math.floor(0.25 * 1_000.0 / 0.60 + 1e-9)

    def test_a_pair_with_no_edge_left_is_sold_whole(self):
        # Selling pays 0.96 a pair against a 0.95 chance of $1
        trim = config.kelly_trim_count(40, 1_000.0, 0.95, 1.0, 0.96, _flat_sale(0.96))
        assert trim == config.KellyTrim(40, 0.0)

    def test_a_worse_real_price_sells_fewer(self):
        # At the best bids (0.60) the cap keeps 166 of 300. The sale really
        # nets 0.50 a pair, where 10% of $1,000 keeps 200
        trim = config.kelly_trim_count(300, 1_000.0, 0.9, 0.10, 0.60, _flat_sale(0.50))
        assert trim.sell == 100

    def test_a_much_worse_real_price_sells_nothing(self):
        # At 0.30 a pair the 300 pairs are 9% of the portfolio: within the cap
        trim = config.kelly_trim_count(300, 1_000.0, 0.9, 0.10, 0.60, _flat_sale(0.30))
        assert trim.sell == 0

    def test_a_steep_book_sells_the_most_that_is_wanted_at_its_own_price(self):
        # 50 pairs net 0.60 each, every one after them 0.20. At the best bids
        # the cap wants 134 sold, but 134 would average 0.349 a pair, where
        # the 300 are within the cap. 79 is the most still wanted at its own
        # price (0.453 a pair keeps 220, so wants 80 sold); 80 is not
        def net_sale(pairs):
            return min(pairs, 50) * 0.60 + max(0, pairs - 50) * 0.20
        trim = config.kelly_trim_count(300, 1_000.0, 0.9, 0.10, 0.60, net_sale)
        assert trim.sell == 79
        for pairs, wanted in ((79, True), (80, False)):
            price = net_sale(pairs) / pairs
            keep = math.floor(0.10 * 1_000.0 / price)
            assert (300 - keep >= pairs) is wanted

    def test_a_small_excess_is_sold_though_a_smaller_sale_would_not_be_wanted(self):
        # Two legs at 0.24 and 0.20, each sale's fee rounded up to the cent
        # per leg. The cap wants 20 sold at the best bids. A sale of a few
        # pairs nets too little per pair to be wanted (the two rounded fees
        # weigh on it), so halving from 20 ends on none; 16 is wanted
        def net_sale(pairs):
            return sum(pairs * bid - config.fee_leg_exact(pairs, bid) for bid in (0.24, 0.20))
        top = 0.44 - config.fee_per_pair_approx(0.24, 0.20)
        count, value, cap = 4396, 18_207.29, 0.10
        trim = config.kelly_trim_count(count, value, 0.9, cap, top, net_sale)

        def wanted_at_its_own_price(pairs):
            price = net_sale(pairs) / pairs
            return count - math.floor(cap * value / price) >= pairs
        assert trim.sell > 0 and wanted_at_its_own_price(trim.sell)
        assert not wanted_at_its_own_price(1)
        # ... and it is the largest such count
        assert not any(wanted_at_its_own_price(pairs) for pairs in range(trim.sell + 1, 41))

    def test_a_better_real_price_never_sells_more_than_the_best_bids_asked_for(self):
        trim = config.kelly_trim_count(300, 1_000.0, 0.9, 0.10, 0.60, _flat_sale(0.70))
        assert trim.sell == 300 - 166

    def test_thin_bids_sell_the_most_they_hold(self):
        asked = []

        def net_sale(pairs):
            asked.append(pairs)
            return None if pairs > 37 else pairs * 0.60
        trim = config.kelly_trim_count(300, 1_000.0, 0.9, 0.10, 0.60, net_sale)
        assert trim.sell == 37
        # Found by halving, then a fixed number of counts above: never one
        # count at a time over the whole range
        assert len(asked) <= 12 + config._TRIM_COUNT_SCAN

    def test_bids_that_hold_nothing_sell_nothing(self):
        trim = config.kelly_trim_count(300, 1_000.0, 0.9, 0.10, 0.60, _flat_sale(0.60, depth=0))
        assert trim.sell == 0

    @pytest.mark.parametrize("cap", [0.0, -0.1, float("nan")])
    def test_a_cap_that_is_not_above_zero_sells_nothing(self, cap):
        assert config.kelly_trim_count(300, 1_000.0, 0.9, cap, 0.60, _flat_sale(0.60)) \
            == config.KellyTrim(0, 0.0)

    def test_a_large_position_keeps_a_whole_count_float_division_left_short(self):
        # The cap is exactly the position's share, but cap x value / price
        # comes back as 6116611.999999998: nothing is over the cap
        price = 0.01449163128142346
        trim = config.kelly_trim_count(6116612, 134602.51498764087, 1.0, 0.6585291946712062,
                                       price, lambda pairs: pairs * price)
        assert trim.sell == 0

    @pytest.mark.parametrize("proceeds", [0.0, -1.0, float("nan"), float("inf")])
    def test_a_sale_that_returns_nothing_sells_nothing(self, proceeds):
        trim = config.kelly_trim_count(300, 1_000.0, 0.9, 0.10, 0.60, lambda pairs: proceeds)
        assert trim.sell == 0

    @pytest.mark.parametrize("count, value, win, top", [
        (0, 1_000.0, 0.9, 0.6), (-5, 1_000.0, 0.9, 0.6), (300, 0.0, 0.9, 0.6),
        (300, float("nan"), 0.9, 0.6), (300, float("inf"), 0.9, 0.6),
        (300, 1_000.0, float("nan"), 0.6), (300, 1_000.0, 0.9, 0.0),
        (300, 1_000.0, 0.9, float("nan")), (300, 1_000.0, 0.9, -0.2)])
    def test_inputs_that_cannot_be_read_sell_nothing(self, count, value, win, top):
        def never(pairs):
            raise AssertionError("no sale should be priced")
        assert config.kelly_trim_count(count, value, win, 0.10, top, never) \
            == config.KellyTrim(0, 0.0)

    def test_a_whole_count_a_float_hair_short_is_kept_whole(self):
        # 0.1 * 3 / 0.1 is 3.0000000000000004 or 2.9999999999999996 by turns
        # in floats; three pairs at $0.10 are exactly 10% of $3
        trim = config.kelly_trim_count(3, 3.0, 0.9, 0.10, 0.1, _flat_sale(0.1))
        assert trim.sell == 0

    def test_the_cap_it_names_is_where_the_answer_stops_depending_on_the_cap(self):
        """At every cap at or above cap_free_from the decision is the uncapped one.

        The backtest's size-cap sweep shares one simulation across those
        caps, so a cap_free_from that is too low would show one cap's trades
        under another's name. Seeded cases over prices, sizes, thin and deep
        bids and a real price better or worse than the best bids.
        """
        rng = random.Random(20261010)
        caps = [round(0.05 * i, 2) for i in range(1, 21)]
        trimmed = bound = 0
        for _ in range(2_000):
            count = rng.randint(1, 3_000)
            value = rng.uniform(50.0, 5_000.0)
            win = rng.uniform(0.3, 1.0)
            top = rng.uniform(0.02, 0.99)
            real = top * rng.uniform(0.4, 1.1)
            depth = rng.choice([None, None, rng.randint(0, 3_000)])
            # A ladder: the deeper the sale, the lower its average price
            slope = rng.choice([0.0, real / 6_000.0])

            def net_sale(pairs, real=real, depth=depth, slope=slope):
                if depth is not None and pairs > depth:
                    return None
                return pairs * (real - slope * pairs)
            free = config.kelly_trim_count(count, value, win, 1.0, top, net_sale)
            trimmed += free.sell > 0
            for cap in caps:
                capped = config.kelly_trim_count(count, value, win, cap, top, net_sale)
                if cap >= capped.cap_free_from:
                    assert capped.sell == free.sell, (count, value, win, top, real, depth, cap)
                else:
                    bound += capped.sell != free.sell
        # The cases cover both sides: pairs that are trimmed, and caps that bind
        assert trimmed > 200 and bound > 200


class TestKellyTrimBids:
    """config.kelly_trim_bids: which bids of a held side a live Kelly trim may
    sell into (those within KELLY_TRIM_MAX_BID_DROP, 20c, of the best bid)."""

    def test_the_reach_is_the_backtests_modeled_ladders(self):
        # Live reaches as deep as the backtest's modeled bid ladder, whose last
        # step is the last of DEPTH_MODEL_DISTANCES
        assert config.KELLY_TRIM_MAX_BID_DROP == config.DEPTH_MODEL_DISTANCES[-1] == 0.20
        assert max(config.DEPTH_MODEL_DISTANCES) == config.DEPTH_MODEL_DISTANCES[-1]

    def test_bids_further_below_the_best_bid_are_left_out(self):
        ladder = [[0.42, 1], [0.22, 2], [0.21, 3]]
        assert config.kelly_trim_bids(ladder, 0.20) == [[0.42, 1], [0.22, 2]]
        # A gap: one contract at the best bid, then a stub far below
        assert config.kelly_trim_bids([[0.42, 1.0], [0.02, 100_000.0]], 0.20) == [[0.42, 1.0]]
        # Nothing below the reach: the whole ladder
        assert config.kelly_trim_bids([[0.52, 1], [0.45, 2], [0.32, 2]], 0.20) == [
            [0.52, 1], [0.45, 2], [0.32, 2]]

    def test_it_hands_back_the_very_levels_in_a_new_list(self):
        ladder = [[0.42, 1], [0.30, 2], [0.10, 3]]
        kept = config.kelly_trim_bids(ladder, 0.20)
        assert kept is not ladder and len(ladder) == 3
        assert kept[0] is ladder[0] and kept[1] is ladder[1]

    def test_a_bid_exactly_the_reach_below_is_kept_on_every_whole_cent(self):
        # Float subtraction lands a hair either side of the cent; a bid exactly
        # 20c under the best is kept either way, one a cent lower is not
        assert 0.55 - 0.20 > 0.35 and 0.42 - 0.20 < 0.22
        for cents in range(22, 100):
            best, at, under = cents / 100, (cents - 20) / 100, (cents - 21) / 100
            assert config.kelly_trim_bids([[best, 1], [at, 2], [under, 3]], 0.20) == [
                [best, 1], [at, 2]], cents

    def test_a_tick_past_the_reach_is_left_out_on_the_finest_grid(self):
        # The float allowance is far under Kalshi's finest step ($0.0001)
        assert config.kelly_trim_bids([[0.42, 1], [0.2199, 2]], 0.20) == [[0.42, 1]]
        assert config.kelly_trim_bids([[0.9999, 1], [0.7999, 2], [0.7998, 3]], 0.20) == [
            [0.9999, 1], [0.7999, 2]]

    def test_no_reach_keeps_only_the_best_bids_own_price(self):
        assert config.kelly_trim_bids([[0.42, 1], [0.42, 4], [0.41, 2]], 0) == [
            [0.42, 1], [0.42, 4]]

    def test_the_best_bid_is_always_kept_and_an_empty_ladder_is_empty(self):
        assert config.kelly_trim_bids([[0.05, 7]], 0.20) == [[0.05, 7]]
        assert config.kelly_trim_bids([], 0.20) == []
        assert config.kelly_trim_bids((), 0.20) == []

    @pytest.mark.parametrize("drop", [None, True, False, "0.2", -0.01, float("nan"),
                                      float("inf")])
    def test_a_bad_reach_is_refused(self, drop):
        with pytest.raises(ValueError, match="KELLY_TRIM_MAX_BID_DROP"):
            config.kelly_trim_bids([[0.42, 1]], drop)
        # ... even when there is nothing to cut
        with pytest.raises(ValueError, match="KELLY_TRIM_MAX_BID_DROP"):
            config.kelly_trim_bids([], drop)


class TestMinPriceMoves:
    """config.MIN_PRICE_MOVES: the minimum price moves, up or down, the
    dashboard's Min. price movement select offers, every 5c from 5c to 95c."""

    def test_every_five_cents_from_5c_to_95c(self):
        rises = config.MIN_PRICE_MOVES
        assert isinstance(rises, tuple) and len(rises) == 19
        assert config.PRICE_MOVE_STEP_CENTS == 5
        # Each is the float nearest its cents over 100, so 15c is exactly 0.15
        assert list(rises) == [cents / 100 for cents in range(5, 100, 5)]
        assert rises[0] == 0.05 and rises[2] == 0.15 and rises[-1] == 0.95

    def test_they_are_distinct_ascending_shares_of_a_dollar(self):
        rises = config.MIN_PRICE_MOVES
        assert list(rises) == sorted(set(rises))
        assert all(0.0 < rise <= 1.0 for rise in rises)


class TestPairPriceMove:
    """config.pair_price_move: how far a held pair's total price has moved
    since the last trade on it, signed (above zero for a rise, below for a
    fall), the one place the sign is decided."""

    def test_a_rise_is_above_zero_and_a_fall_below(self):
        assert config.pair_price_move(0.62, 0.87) == pytest.approx(0.25)
        assert config.pair_price_move(0.87, 0.77) == pytest.approx(-0.10)
        assert config.pair_price_move(0.70, 0.70) == 0.0

    def test_it_is_the_price_now_less_the_price_then(self):
        rng = random.Random(20261013)
        for _ in range(200):
            then, now = rng.uniform(0.0, 1.0), rng.uniform(0.0, 1.0)
            assert config.pair_price_move(then, now) == now - then


class TestPriceMoveReached:
    """config.price_move_reached: whether a held pair's price has moved far
    enough, up or down, for a rebalance (an add-on or a Kelly trim). A rise
    and a fall of the same size count alike; a move that is not a number
    holds the rebalance back; a larger minimum never passes what a smaller
    one held back, which is what lets the backtest reuse one run for a
    stricter minimum."""

    def test_no_minimum_passes_anything(self):
        for move in (0.5, 0.0, -0.9, float("nan")):
            assert config.price_move_reached(move, None) is True

    def test_a_move_at_or_above_the_minimum_passes_either_way(self):
        assert config.price_move_reached(0.10, 0.10)
        assert config.price_move_reached(0.33, 0.30)
        assert config.price_move_reached(-0.10, 0.10)
        assert config.price_move_reached(-0.33, 0.30)
        assert not config.price_move_reached(0.08, 0.10)
        assert not config.price_move_reached(-0.08, 0.10)
        assert not config.price_move_reached(0.0, 0.05)

    def test_a_move_exactly_on_the_minimum_passes_through_float_noise(self):
        # 87c less 62c is the 25c minimum, whatever the floats make of it, up or down
        assert config.price_move_reached(config.pair_price_move(0.62, 0.87), 0.25)
        assert config.price_move_reached(config.pair_price_move(0.87, 0.62), 0.25)
        assert config.price_move_reached(config.pair_price_move(0.30, 0.35), 0.05)
        assert config.price_move_reached(config.pair_price_move(0.35, 0.30), 0.05)
        # One real cent short is short, either way
        assert not config.price_move_reached(config.pair_price_move(0.62, 0.86), 0.25)
        assert not config.price_move_reached(config.pair_price_move(0.86, 0.62), 0.25)

    def test_a_fall_of_the_minimum_passes_as_its_rise_does(self):
        for move in (0.01, 0.10, 0.50, 0.95):
            for minimum in config.MIN_PRICE_MOVES:
                assert (config.price_move_reached(-move, minimum)
                        is config.price_move_reached(move, minimum))
        # ... and a large fall passes every minimum on the grid
        assert all(config.price_move_reached(-0.95, m) for m in config.MIN_PRICE_MOVES)

    def test_a_move_or_a_minimum_that_is_not_a_number_holds_the_rebalance_back(self):
        assert not config.price_move_reached(float("nan"), 0.05)
        assert not config.price_move_reached(-float("nan"), 0.05)
        assert not config.price_move_reached(0.50, float("nan"))
        assert not config.price_move_reached(0.50, float("inf"))
        assert not config.price_move_reached(-0.50, float("inf"))

    def test_a_larger_minimum_never_passes_what_a_smaller_one_held_back(self):
        # What lets one run's result stand for a stricter minimum: the test
        # only ever gets harder to pass as the minimum grows, for a fall too
        rng = random.Random(20261013)
        minimums = config.MIN_PRICE_MOVES
        for _ in range(500):
            move = rng.uniform(-1.0, 1.0)
            passed = [config.price_move_reached(move, minimum) for minimum in minimums]
            # Once it fails it fails at every larger minimum
            assert passed == sorted(passed, reverse=True)

    def test_the_rule_reads_only_what_it_is_handed(self):
        # Plain arithmetic on its arguments, so a live seller can call it with
        # its own prices: no name from outside but math, PRICE_EPSILON and the
        # builtin abs
        source = pathlib.Path(config.__file__).read_text()
        tree = ast.parse(source)
        allowed = {"pair_price_move": set(),
                   "price_move_reached": {"math", "PRICE_EPSILON", "abs"}}
        found = 0
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in allowed:
                found += 1
                params = {arg.arg for arg in node.args.args}
                # The body alone: the signature's type names are not reads
                names = {sub.id for statement in node.body for sub in ast.walk(statement)
                         if isinstance(sub, ast.Name)}
                assert names - params <= allowed[node.name], node.name
        assert found == 2


# The message rebalance_min_days refuses a bad number of days with
_BAD_TRIM_DAYS = r"REBALANCE_MIN_DAYS_SINCE_TRADE must be a whole number from 0 to 30, got "


class TestRebalanceRested:
    """config.rebalance_rested and config.rebalance_min_days: the calendar
    days a held pair must go without a trade before a rebalance (a Kelly trim
    or an add-on, live and in the backtest; 7 as shipped).

    The rule compares two plain dates with a checked number of days and reads
    no clock or schedule, so it holds however often runs happen. A missing
    last trade is an error, never "rested".
    """

    def test_seven_days_ship(self):
        assert config.REBALANCE_MIN_DAYS_SINCE_TRADE == 7
        assert type(config.REBALANCE_MIN_DAYS_SINCE_TRADE) is int
        assert config.REBALANCE_MIN_DAYS_SINCE_TRADE_MAX == 30
        assert type(config.REBALANCE_MIN_DAYS_SINCE_TRADE_MAX) is int
        # The shipped wait passes its own check
        assert config.rebalance_min_days(config.REBALANCE_MIN_DAYS_SINCE_TRADE) == 7

    @pytest.mark.parametrize("gap", range(0, 9))
    def test_every_gap_from_0_to_8_days(self, gap):
        # Bought on a Tuesday: not rested the same day or on any of the next
        # six, rested from the next Tuesday on
        last = date(2026, 10, 6)
        assert last.weekday() == 1
        day = last + timedelta(days=gap)
        assert config.rebalance_rested(last, day, 7) is (gap >= 7)

    def test_the_gap_alone_decides_from_any_start_day(self):
        # Every start day of 2027-2028 (a leap day and clock changes among
        # them), gaps up to 32 days, several waits: only the calendar gap decides
        first = date(2027, 1, 1)
        assert date(2028, 2, 29) > first  # 2028 is a leap year
        for offset in range(731):
            last = first + timedelta(days=offset)
            for gap in range(33):
                day = last + timedelta(days=gap)
                for wait in (0, 1, 7, 8, 14, 15, 30):
                    assert config.rebalance_rested(last, day, wait) is (gap >= wait), (
                        last, day, wait)

    @pytest.mark.parametrize("wait", [0, 1, 7, 30])
    @pytest.mark.parametrize("ahead", [1, 2, 7, 8, 30, 365])
    def test_a_last_trade_after_the_day_never_rests(self, ahead, wait):
        # A last trade dated after the day never counts as rested, even with no wait
        day = date(2026, 10, 13)
        assert config.rebalance_rested(day + timedelta(days=ahead), day, wait) is False

    def test_no_wait_rests_from_the_day_of_the_trade(self):
        day = date(2026, 10, 13)
        assert config.rebalance_rested(day, day, 0) is True
        assert config.rebalance_rested(day, day, 1) is False
        assert config.rebalance_rested(day - timedelta(days=1), day, 1) is True

    def test_once_rested_a_pair_stays_rested_and_a_longer_wait_never_rests_sooner(self):
        last = date(2026, 10, 6)
        for wait in range(0, 31):
            rested = [config.rebalance_rested(last, last + timedelta(days=gap), wait)
                      for gap in range(0, 40)]
            # False for the first `wait` days, True from then on
            assert rested == [False] * wait + [True] * (40 - wait)

    def test_the_worked_example(self):
        # Bought on Tuesday the 6th: runs on the 7th through the 12th do not
        # trim it, a run on Tuesday the 13th may
        bought = date(2026, 10, 6)
        for run_day in range(7, 13):
            assert not config.rebalance_rested(bought, date(2026, 10, run_day), 7)
        assert config.rebalance_rested(bought, date(2026, 10, 13), 7)
        # Trimmed on the 13th: a second run that day and runs on the 14th
        # through the 19th leave it alone
        trimmed = date(2026, 10, 13)
        for run_day in range(13, 20):
            assert not config.rebalance_rested(trimmed, date(2026, 10, run_day), 7)
        assert config.rebalance_rested(trimmed, date(2026, 10, 20), 7)
        # An add-on on Friday the 9th instead moves the first day to Friday the 16th
        added = date(2026, 10, 9)
        assert not config.rebalance_rested(added, date(2026, 10, 13), 7)
        assert not config.rebalance_rested(added, date(2026, 10, 15), 7)
        assert config.rebalance_rested(added, date(2026, 10, 16), 7)

    def test_a_missing_last_trade_is_an_error_never_rested(self):
        day = date(2026, 10, 13)
        # Not with the shipped wait, and not with no wait either
        for wait in (7, 0):
            with pytest.raises(TypeError, match="two calendar dates"):
                config.rebalance_rested(None, day, wait)
            with pytest.raises(TypeError, match="two calendar dates"):
                config.rebalance_rested(day, None, wait)

    def test_a_datetime_is_refused(self):
        # Datetimes count 24-hour spans, not calendar days (11pm on the 6th to
        # 9am on the 13th is 6 spans but 7 days), so they are refused
        last = datetime(2026, 10, 6, 23, 0, tzinfo=UTC)
        now = datetime(2026, 10, 13, 9, 0, tzinfo=UTC)
        assert (now - last).days == 6
        assert config.rebalance_rested(last.date(), now.date(), 7) is True
        for last_trade, day in ((last, now), (last, now.date()), (last.date(), now),
                                (last.replace(tzinfo=None), now.date())):
            with pytest.raises(TypeError, match="two calendar dates"):
                config.rebalance_rested(last_trade, day, 7)

    def test_anything_but_a_plain_date_is_refused(self):
        class _Day(date):
            """A date by subclass, as a clock-freezing stand-in might be."""

        good = date(2026, 10, 13)
        for bad in ("2026-10-06", 20261006, 1791244800.0, (2026, 10, 6), _Day(2026, 10, 6),
                    MagicMock(), timedelta(days=7)):
            for last_trade, day in ((bad, good), (good, bad), (bad, bad)):
                with pytest.raises(TypeError, match="two calendar dates"):
                    config.rebalance_rested(last_trade, day, 7)

    @pytest.mark.parametrize("bad", [True, False, 7.0, 7.5, -1, 31, None, "7", float("nan")],
                             ids=repr)
    def test_a_wait_that_is_not_a_checked_whole_number_gets_no_answer(self, bad):
        # Checked on every call: a negative wait would rest a pair traded
        # tomorrow, and True would read as one day
        for last, day in ((date(2026, 10, 6), date(2026, 10, 13)),
                          (date(2026, 10, 13), date(2026, 10, 13)),
                          (date(2026, 10, 14), date(2026, 10, 13))):
            with pytest.raises(ValueError, match=_BAD_TRIM_DAYS):
                config.rebalance_rested(last, day, bad)

    @pytest.mark.parametrize("days", [0, 1, 7, 8, 14, 15, 30])
    def test_min_days_returns_a_whole_number_in_range_as_a_plain_int(self, days):
        checked = config.rebalance_min_days(days)
        assert checked == days and type(checked) is int

    @pytest.mark.parametrize("bad", [True, False, 7.0, 7.5, -1, 31, 1000, None, "7", b"7", [7],
                                     float("nan"), float("inf")], ids=repr)
    def test_min_days_refuses_anything_else(self, bad):
        with pytest.raises(ValueError, match=_BAD_TRIM_DAYS) as refused:
            config.rebalance_min_days(bad)
        # The message shows what was handed in
        assert str(refused.value).endswith(f"got {bad!r}")

    def test_min_days_reads_numpy_numbers_by_kind(self):
        import numpy as np

        # A numpy whole number is a whole number, and comes back a plain int
        for good in (np.int64(7), np.uint8(7), np.int8(7), np.int32(7)):
            checked = config.rebalance_min_days(good)
            assert checked == 7 and type(checked) is int
        for bad in (np.bool_(True), np.float64(7.0), np.int64(31), np.int64(-1)):
            with pytest.raises(ValueError, match=_BAD_TRIM_DAYS):
                config.rebalance_min_days(bad)

    @pytest.mark.parametrize("unit", [None, "ns", "us", "ms", "s", "m", "h", "D", "W", "M", "Y"],
                             ids=str)
    def test_min_days_refuses_a_numpy_duration(self, unit):
        import numpy as np

        # numpy counts a duration (timedelta64) as a whole number, but it is
        # not a plain number of days, so it is refused in any unit
        duration = np.timedelta64(7) if unit is None else np.timedelta64(7, unit)
        assert isinstance(duration, numbers.Integral)
        with pytest.raises(ValueError, match=_BAD_TRIM_DAYS) as refused:
            config.rebalance_min_days(duration)
        assert str(refused.value).endswith(f"got {duration!r}")

    def test_a_wait_written_as_a_month_is_not_read_as_one_day(self):
        import numpy as np

        # A duration gets no answer, so a month is never read as one day
        day = date(2026, 10, 13)
        for wait in (np.timedelta64(1, "M"), np.timedelta64(1, "Y"), np.timedelta64(7, "ns"),
                     np.timedelta64(1), np.timedelta64(1, "D")):
            for last in (day - timedelta(days=1), day - timedelta(days=7), day):
                with pytest.raises(ValueError, match=_BAD_TRIM_DAYS):
                    config.rebalance_rested(last, day, wait)

    def test_min_days_reads_a_whole_number_by_subclass_as_a_plain_int(self):
        class _Days(enum.IntEnum):
            """A whole number by subclass of int."""

            WEEK = 7

        checked = config.rebalance_min_days(_Days.WEEK)
        assert checked == 7 and type(checked) is int

    def test_the_maximum_is_read_when_the_check_runs(self, monkeypatch):
        monkeypatch.setattr(config, "REBALANCE_MIN_DAYS_SINCE_TRADE_MAX", 10)
        assert config.rebalance_min_days(10) == 10
        with pytest.raises(ValueError, match="whole number from 0 to 10, got 11"):
            config.rebalance_min_days(11)

    def test_the_rule_reads_only_what_it_is_handed(self):
        # Each function may read only the names listed: no clock, no weekday,
        # and no schedule but the one handed to trade_day, so the wait holds
        # however often runs happen
        tree = ast.parse(pathlib.Path(config.__file__).read_text())
        allowed = {
            "rebalance_min_days": {"isinstance", "bool", "numbers", "operator", "TypeError",
                                    "ValueError", "REBALANCE_MIN_DAYS_SINCE_TRADE_MAX"},
            "trade_day": {"isinstance", "datetime", "ScheduledRun", "TypeError"},
            "rebalance_rested": {"type", "date", "TypeError", "rested_days_reached"},
            "rested_days_reached": {"rebalance_min_days"},
        }
        # Attributes allowed: trade_day reads only its schedule's zone, and
        # rebalance_min_days only operator.index (which refuses a numpy duration)
        attributes = {("trade_day", "run"): {"zone"},
                      ("rebalance_min_days", "operator"): {"index"}}
        found = 0
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in allowed:
                found += 1
                # The body alone: the signature's type names are not reads
                inside = [sub for statement in node.body for sub in ast.walk(statement)]
                names = [sub for sub in inside if isinstance(sub, ast.Name)]
                # Its parameters and the names it assigns are its own
                own = ({arg.arg for arg in node.args.args}
                       | {sub.id for sub in names if isinstance(sub.ctx, ast.Store)})
                assert {sub.id for sub in names} - own <= allowed[node.name], node.name
                for (function, name), expected in attributes.items():
                    if function == node.name:
                        read = {sub.attr for sub in inside if isinstance(sub, ast.Attribute)
                                and isinstance(sub.value, ast.Name) and sub.value.id == name}
                        assert read == expected, (function, name)
        assert found == 4


_PACIFIC = ZoneInfo("America/Los_Angeles")


def _pacific_day_by_hand(moment: datetime) -> date:
    """
    Work out a 2026 moment's Pacific day by hand, as a check on trade_day.

    Daylight time (UTC-7) runs from 10:00 UTC on 2026-03-08 to 09:00 UTC on
    2026-11-01; standard time (UTC-8) holds otherwise.

    Args:
        moment (datetime): A UTC time in 2026.

    Returns:
        date: The day a Pacific wall clock shows at that moment.
    """
    daylight = (datetime(2026, 3, 8, 10, 0, tzinfo=UTC) <= moment
                < datetime(2026, 11, 1, 9, 0, tzinfo=UTC))
    return (moment.replace(tzinfo=None) - timedelta(hours=7 if daylight else 8)).date()


class TestTradeDay:
    """config.trade_day: the calendar day a moment falls on, in the zone of the
    bot's schedule (Pacific as shipped).

    The trim wait counts these days, so a late-evening Pacific trade counts on
    that evening's day, not the next UTC day. A time with no zone is refused.
    """

    def test_1159pm_and_1201am_pacific_are_two_days(self):
        before = datetime(2026, 10, 13, 23, 59, tzinfo=_PACIFIC)
        after = datetime(2026, 10, 14, 0, 1, tzinfo=_PACIFIC)
        assert config.trade_day(before, SCHEDULED_RUN) == date(2026, 10, 13)
        assert config.trade_day(after, SCHEDULED_RUN) == date(2026, 10, 14)
        # The same two moments as Kalshi stamps them, in UTC (one UTC date)
        before_utc, after_utc = before.astimezone(UTC), after.astimezone(UTC)
        assert before_utc.date() == after_utc.date() == date(2026, 10, 14)
        assert config.trade_day(before_utc, SCHEDULED_RUN) == date(2026, 10, 13)
        assert config.trade_day(after_utc, SCHEDULED_RUN) == date(2026, 10, 14)

    def test_459pm_and_501pm_pacific_are_one_day(self):
        # Under daylight time 5pm Pacific is midnight UTC, so the two straddle it
        before = datetime(2026, 10, 13, 16, 59, tzinfo=_PACIFIC)
        after = datetime(2026, 10, 13, 17, 1, tzinfo=_PACIFIC)
        before_utc, after_utc = before.astimezone(UTC), after.astimezone(UTC)
        assert (before_utc.date(), after_utc.date()) == (date(2026, 10, 13), date(2026, 10, 14))
        for moment in (before, after, before_utc, after_utc):
            assert config.trade_day(moment, SCHEDULED_RUN) == date(2026, 10, 13)
        # Under standard time midnight UTC is 4pm Pacific
        winter_before = datetime(2026, 12, 15, 23, 59, tzinfo=UTC)   # 3:59pm Pacific
        winter_after = datetime(2026, 12, 16, 0, 1, tzinfo=UTC)      # 4:01pm Pacific
        assert config.trade_day(winter_before, SCHEDULED_RUN) == date(2026, 12, 15)
        assert config.trade_day(winter_after, SCHEDULED_RUN) == date(2026, 12, 15)

    @pytest.mark.parametrize(
        ("moment", "expected"),
        [
            # Spring, 2026-03-08: Pacific clocks jump from 2:00am to 3:00am.
            # Midnight Pacific is 08:00 UTC before the change and 07:00 UTC after
            (datetime(2026, 3, 8, 7, 59, tzinfo=UTC), date(2026, 3, 7)),    # 11:59pm Saturday
            (datetime(2026, 3, 8, 8, 1, tzinfo=UTC), date(2026, 3, 8)),     # 12:01am Sunday
            (datetime(2026, 3, 8, 9, 59, tzinfo=UTC), date(2026, 3, 8)),    # 1:59am, before the jump
            (datetime(2026, 3, 8, 10, 1, tzinfo=UTC), date(2026, 3, 8)),    # 3:01am, after it
            (datetime(2026, 3, 9, 6, 59, tzinfo=UTC), date(2026, 3, 8)),    # 11:59pm Sunday
            (datetime(2026, 3, 9, 7, 1, tzinfo=UTC), date(2026, 3, 9)),     # 12:01am Monday
            (datetime(2026, 3, 9, 7, 30, tzinfo=UTC), date(2026, 3, 9)),    # 12:30am Monday ...
            (datetime(2026, 3, 8, 7, 30, tzinfo=UTC), date(2026, 3, 7)),    # ... 11:30pm a day before
            # Autumn, 2026-11-01: 2:00am goes back to 1:00am. Midnight Pacific
            # is 07:00 UTC before the change and 08:00 UTC after
            (datetime(2026, 11, 1, 6, 59, tzinfo=UTC), date(2026, 10, 31)),  # 11:59pm Saturday
            (datetime(2026, 11, 1, 7, 1, tzinfo=UTC), date(2026, 11, 1)),    # 12:01am Sunday
            (datetime(2026, 11, 1, 8, 30, tzinfo=UTC), date(2026, 11, 1)),   # 1:30am, the first time
            (datetime(2026, 11, 1, 9, 30, tzinfo=UTC), date(2026, 11, 1)),   # 1:30am, the second
            (datetime(2026, 11, 2, 7, 59, tzinfo=UTC), date(2026, 11, 1)),   # 11:59pm Sunday
            (datetime(2026, 11, 2, 8, 1, tzinfo=UTC), date(2026, 11, 2)),    # 12:01am Monday
            (datetime(2026, 11, 2, 7, 30, tzinfo=UTC), date(2026, 11, 1)),   # 11:30pm Sunday ...
            (datetime(2026, 11, 1, 7, 30, tzinfo=UTC), date(2026, 11, 1)),   # ... 12:30am that day
        ],
        ids=lambda value: value.isoformat() if isinstance(value, datetime) else None,
    )
    def test_across_both_clock_changes(self, moment, expected):
        assert config.trade_day(moment, SCHEDULED_RUN) == expected
        assert _pacific_day_by_hand(moment) == expected

    def test_a_repeated_wall_time_is_one_day_either_time(self):
        # 1:30am happens twice on the autumn clock-change day
        first = datetime(2026, 11, 1, 1, 30, tzinfo=_PACIFIC)
        second = first.replace(fold=1)
        assert first.astimezone(UTC) != second.astimezone(UTC)
        assert config.trade_day(first, SCHEDULED_RUN) == date(2026, 11, 1)
        assert config.trade_day(second, SCHEDULED_RUN) == date(2026, 11, 1)

    def test_every_hour_of_a_year_matches_the_pacific_wall_clock(self):
        # Each hour of 2026 at 29 minutes past, so no moment sits on a change
        moment = datetime(2026, 1, 1, 0, 29, tzinfo=UTC)
        while moment.year == 2026:
            assert config.trade_day(moment, SCHEDULED_RUN) == _pacific_day_by_hand(moment), moment
            moment += timedelta(hours=1)

    def test_the_same_moment_in_any_zone_is_the_same_day(self):
        moment = datetime(2026, 10, 14, 6, 30, tzinfo=UTC)   # 11:30pm Tuesday Pacific
        zones = [ZoneInfo(name) for name in ("UTC", "America/Los_Angeles", "America/New_York",
                                             "Asia/Tokyo", "Australia/Sydney")]
        zones.append(timezone(timedelta(hours=5, minutes=30)))
        for zone in zones:
            assert config.trade_day(moment.astimezone(zone), SCHEDULED_RUN) == date(2026, 10, 13)

    def test_the_day_is_read_on_the_schedules_zone_and_nothing_else_of_it(self):
        moment = datetime(2026, 10, 14, 0, 30, tzinfo=UTC)   # 5:30pm Tuesday Pacific
        assert config.trade_day(moment, SCHEDULED_RUN) == date(2026, 10, 13)
        assert config.trade_day(moment, ScheduledRun(0, 9, 0, "UTC")) == date(2026, 10, 14)
        assert config.trade_day(moment, ScheduledRun(0, 9, 0, "Asia/Tokyo")) == date(2026, 10, 14)
        # The schedule's weekday and time of day play no part
        for weekday, hour, minute in ((0, 9, 0), (3, 23, 59), (6, 0, 0)):
            run = ScheduledRun(weekday, hour, minute, "America/Los_Angeles")
            assert config.trade_day(moment, run) == date(2026, 10, 13)

    def test_it_returns_a_plain_date_even_from_a_datetime_subclass(self):
        class _Moment(datetime):
            """A datetime by subclass, as a clock-freezing stand-in is."""

        day = config.trade_day(_Moment(2026, 10, 14, 0, 30, tzinfo=UTC), SCHEDULED_RUN)
        # Exactly what rebalance_rested accepts
        assert type(day) is date and day == date(2026, 10, 13)
        assert config.rebalance_rested(day, day, 0) is True

    def test_a_time_with_no_zone_is_refused(self):
        class _NoOffset(tzinfo):
            """A zone object that gives no offset, so the time is still zoneless."""

            def utcoffset(self, dt):
                return None

            def dst(self, dt):
                return None

            def tzname(self, dt):
                return "none"

        for bad in (datetime(2026, 10, 13, 9, 0), datetime(2026, 10, 13, 9, 0, tzinfo=_NoOffset()),
                    date(2026, 10, 13), None, "2026-10-13T16:00:00Z", 1791907200, 1791907200.0):
            with pytest.raises(TypeError, match="trade_day reads a time with a zone"):
                config.trade_day(bad, SCHEDULED_RUN)

    def test_an_unknown_zone_is_an_error(self):
        with pytest.raises(ZoneInfoNotFoundError):
            config.trade_day(datetime(2026, 10, 13, 16, 0, tzinfo=UTC),
                             ScheduledRun(0, 9, 0, "No/Such_Zone"))

    def test_only_a_schedule_can_be_the_bots_clock(self):
        class _NoZone:
            """Has a zone() like a schedule's, but it names no zone."""

            def zone(self):
                return None

        moment = datetime(2026, 10, 14, 0, 30, tzinfo=UTC)
        # Only a real ScheduledRun is accepted: a stand-in whose zone() returns
        # None would put the day in this computer's own time zone
        for bad in (None, "America/Los_Angeles", _PACIFIC, UTC, _NoZone(), MagicMock()):
            with pytest.raises(TypeError, match="trade_day reads the zone of a ScheduledRun"):
                config.trade_day(moment, bad)

    def test_evening_trades_on_either_side_of_midnight_pacific(self):
        def rested(fill: datetime, run: datetime) -> bool:
            return config.rebalance_rested(config.trade_day(fill, SCHEDULED_RUN),
                                            config.trade_day(run, SCHEDULED_RUN), 7)

        # Traded at 11:59pm on Tuesday the 6th: a run just after midnight on
        # Tuesday the 13th may trim, a little under 7 x 24 hours later
        late = datetime(2026, 10, 6, 23, 59, tzinfo=_PACIFIC)
        early_run = datetime(2026, 10, 13, 0, 1, tzinfo=_PACIFIC)
        assert early_run - late < timedelta(days=7)
        assert rested(late, early_run) is True
        assert rested(late, datetime(2026, 10, 12, 23, 59, tzinfo=_PACIFIC)) is False
        # Traded two minutes later, at 12:01am on Wednesday the 7th: no run on
        # Tuesday the 13th may, not even its last minute
        after_midnight = datetime(2026, 10, 7, 0, 1, tzinfo=_PACIFIC)
        assert rested(after_midnight, early_run) is False
        assert rested(after_midnight, datetime(2026, 10, 13, 23, 59, tzinfo=_PACIFIC)) is False
        assert rested(after_midnight, datetime(2026, 10, 14, 0, 1, tzinfo=_PACIFIC)) is True

    def test_an_evening_trade_counts_on_its_pacific_day_not_its_utc_day(self):
        # 5:01pm Pacific on Tuesday the 6th is already Wednesday the 7th in UTC
        fill = datetime(2026, 10, 7, 0, 1, tzinfo=UTC)
        run = datetime(2026, 10, 13, 16, 0, tzinfo=UTC)     # 9am Pacific, Tuesday the 13th
        last, today = config.trade_day(fill, SCHEDULED_RUN), config.trade_day(run, SCHEDULED_RUN)
        assert (last, today) == (date(2026, 10, 6), date(2026, 10, 13))
        assert config.rebalance_rested(last, today, 7) is True
        # On a UTC clock the same two moments are six days apart
        utc_clock = ScheduledRun(0, 9, 0, "UTC")
        assert config.rebalance_rested(config.trade_day(fill, utc_clock),
                                        config.trade_day(run, utc_clock), 7) is False

    def test_a_run_at_any_hour_of_days_1_to_8_after_a_purchase(self):
        # Bought at any hour of Tuesday the 6th; runs at any hour of the 7th
        # through the 14th: only the two dates decide
        for bought_hour in (0, 9, 16, 17, 23):
            fill = datetime(2026, 10, 6, bought_hour, 30, tzinfo=_PACIFIC)
            last = config.trade_day(fill, SCHEDULED_RUN)
            for days_after in range(1, 9):
                for run_hour in (0, 9, 16, 17, 23):
                    run = datetime(2026, 10, 6 + days_after, run_hour, 15, tzinfo=_PACIFIC)
                    today = config.trade_day(run, SCHEDULED_RUN)
                    assert config.rebalance_rested(last, today, 7) is (days_after >= 7), (
                        fill, run)

    def test_the_wait_at_any_two_moments_of_a_year(self):
        # Fills stamped in UTC at any second of 2026, runs up to ten days
        # later: rested exactly when the Pacific dates are 7 or more apart
        rng = random.Random(20261013)
        start = datetime(2026, 1, 1, 8, 0, tzinfo=UTC)
        rested_count = 0
        for _ in range(4000):
            fill = start + timedelta(seconds=rng.randrange(0, 350 * 86_400))
            run = fill + timedelta(seconds=rng.randrange(0, 10 * 86_400))
            rested = config.rebalance_rested(config.trade_day(fill, SCHEDULED_RUN),
                                              config.trade_day(run, SCHEDULED_RUN), 7)
            by_hand = (_pacific_day_by_hand(run) - _pacific_day_by_hand(fill)).days >= 7
            assert rested is by_hand, (fill, run)
            # In elapsed time, rested needs over 6 days less an hour, and 7 days
            # plus an hour is always enough (a clock change moves an hour)
            if rested:
                assert run - fill > timedelta(days=6) - timedelta(hours=1), (fill, run)
            if run - fill >= timedelta(days=7, hours=1):
                assert rested, (fill, run)
            rested_count += rested
        # Both answers are well covered
        assert 500 < rested_count < 3500


class TestDescribeTimeSeriesRule:
    """describe_time_series_rule says "no spread band" for (0, 1) alone and
    names any band with a floor or a ceiling of its own."""

    def test_only_the_no_band_band_reads_as_no_band(self):
        assert config.describe_time_series_rule(True, (0.0, 1.0)).endswith(", no spread band")
        assert config.describe_time_series_rule(False, (0.0, 1.0)).endswith(", no spread band")

    @pytest.mark.parametrize("band, text", [
        ((0.2, 1.0), "spread band 0.2-1 on pB - pA"),   # a floor alone
        ((0.0, 0.6), "spread band 0-0.6 on pB - pA"),   # a ceiling alone
        ((0.0, 0.5), "spread band 0-0.5 on pB - pA"),
        ((0.25, 0.9), "spread band 0.25-0.9 on pB - pA"),
    ])
    def test_a_band_with_a_floor_or_a_ceiling_is_named(self, band, text):
        for tier_floors in (True, False):
            line = config.describe_time_series_rule(tier_floors, band)
            assert line.endswith(", " + text), line
            assert "no spread band" not in line

    def test_the_tier_clause_follows_the_switch(self):
        on = config.describe_time_series_rule(True, (0.0, 1.0))
        off = config.describe_time_series_rule(False, (0.0, 1.0))
        assert on.startswith("tier floors on (≥15% up to 15 days apart, ≥30% for 16-30)")
        assert off.startswith("tier floors off (pB - pA must still be positive)")

    def test_a_band_bound_renders_as_the_live_settings_line_renders_it(self):
        # %g would print 0.3000001 as 0.3; both lines name the band exactly
        band = (0.0, 0.3000001)
        line = config.describe_time_series_rule(True, band)
        assert line.endswith(", spread band 0-0.3000001 on pB - pA"), line
        assert "spread band 0-0.3000001" in config.describe_live_settings(
            _settings(spread_band=band))


class TestDescribeLiveSettings:
    """describe_live_settings marks each field whose RAW value departs from
    the reference, and never prints two different values alike."""

    def test_config_pys_values_render_with_no_mark(self):
        s = _settings()
        assert config.describe_live_settings(s, s) == (
            "tier floors on | spread band none | k 0.75 | per-trade cap 20% | "
            "exclude categories none | exclude tags none | "
            "rebalance no | min price movement any | rebalance until maturity | "
            "wait after a trade 7 days | sell at off | min days to maturity any | "
            "skip if closing within off | per-category k off | model off | "
            "pair choice Widest gap | K by days off")
        assert config.describe_live_settings(s) == config.describe_live_settings(s, s)

    def test_the_shipped_values_render_with_no_mark(self):
        s = live_settings()
        assert "(config:" not in config.describe_live_settings(s, s)

    # One departing value per live toggle (config.LIVE_TOGGLE_FIELDS) and the
    # mark it must carry; a new toggle fails test_every_field_has_a_departure_row
    # until it has a row. _REFERENCE sells and rebalances, since a minimum of
    # days needs a sell level and a minimum price move needs rebalancing; those
    # two depart by turning off. A k table needs the tier floors off and no
    # selling (config.CATEGORY_K_FIXED_TOGGLES), so per-category k departs from
    # _K_REFERENCE instead (_reference_for); so does model mode, whose fixed
    # toggles (config.MODEL_FIXED_TOGGLES) _K_REFERENCE holds too. K by days
    # needs the "Highest expected return" pair choice (_DAYS_REFERENCE)
    _REFERENCE = _settings(sell_at=0.85, rebalance=True)
    _K_REFERENCE = _settings(tier_floors=False, rebalance=True)
    _DAYS_REFERENCE = _settings(pair_choice="expected", rebalance=True)
    _K_TABLE = make_k_table()
    _DAYS = make_k_by_days()
    _DEPARTURES = {
        "tier_floors": (False, "tier floors off (config: on)"),
        "spread_band": ((0.1, 1.0), "spread band 0.1-1 (config: none)"),
        "interval_discount": (0.6, "k 0.6 (config: 0.75)"),
        "size_cap": (0.35, "per-trade cap 35% (config: 20%)"),
        "exclude_categories": (("Economics",), "exclude categories Economics (config: none)"),
        "exclude_tags": (("Oil & Gas", "Energy"), "exclude tags Oil & Gas, Energy (config: none)"),
        "rebalance": (False, "rebalance no (config: yes)"),
        "min_price_move": (0.10, "min price movement 10c (config: any)"),
        "rebalance_min_days_to_maturity": (
            7, "rebalance until 7 days before maturity (config: maturity)"),
        "rebalance_wait_days": (2, "wait after a trade 2 days (config: 7 days)"),
        "sell_at": (None, "sell at off (config: 85% of potential profit)"),
        "sell_min_days": (3, "min days to maturity 3 (config: any)"),
        "buy_min_days_to_close": (3, "skip if closing within 3 days (config: off)"),
        "category_k": (_K_TABLE, f"per-category k on (table {_K_TABLE.digest}, 1 category, "
                                 "k 0.80-0.80) (config: off)"),
        "model": (_pin(), f"model XGBoost (file {_PIN_FILE}, fingerprint 1a2b3c4d…) "
                          "(config: off)"),
        "pair_choice": ("expected",
                        "pair choice Highest expected return (config: Widest gap)"),
        "k_by_days": (_DAYS, f"K by days on (values {_DAYS.digest}, 0-7 days 0.450, "
                             "8-15 days 0.900, 16-30 days 0.600) (config: off)"),
    }

    @classmethod
    def _reference_for(cls, name: str) -> LiveSettings:
        """
        Return the settings a toggle's departure (_DEPARTURES) is laid over.

        Args:
            name (str): The toggle's field name.

        Returns:
            LiveSettings: _K_REFERENCE for per-category k and model mode,
                _DAYS_REFERENCE for K by days, else _REFERENCE.
        """
        if name == "k_by_days":
            return cls._DAYS_REFERENCE
        return cls._K_REFERENCE if name in ("category_k", "model") else cls._REFERENCE

    def test_every_field_has_a_departure_row(self):
        assert set(self._DEPARTURES) == set(config.LIVE_TOGGLE_FIELDS)

    def test_every_departing_field_is_marked_and_no_other(self):
        ref = _settings()
        s = _settings(False, (0.0, 0.5), 0.8, 1.0)
        assert config.describe_live_settings(s, ref) == (
            "tier floors off (config: on) | spread band 0-0.5 (config: none) | "
            "k 0.8 (config: 0.75) | per-trade cap 100% (no cap) (config: 20%) | "
            "exclude categories none | exclude tags none | "
            "rebalance no | min price movement any | rebalance until maturity | "
            "wait after a trade 7 days | sell at off | min days to maturity any | "
            "skip if closing within off | per-category k off | model off | "
            "pair choice Widest gap | K by days off")
        for name in config.LIVE_TOGGLE_FIELDS:
            value, mark = self._DEPARTURES[name]
            reference = self._reference_for(name)
            line = config.describe_live_settings(
                dataclasses.replace(reference, **{name: value}), reference)
            assert line.count("(config:") == 1, line
            assert mark in line, (name, line)

    def test_rebalancing_renders_yes_or_no_and_the_move_in_whole_cents(self):
        # Each 5c step prints as its exact cents (0.55 * 100 is 55.00000000000001)
        assert [c for c in range(5, 101, 5) if c / 100 * 100 != c] == [55]
        assert "| rebalance no | min price movement any | rebalance until maturity |" in (
            config.describe_live_settings(_settings()))
        assert "| rebalance yes | min price movement any | rebalance until maturity |" in (
            config.describe_live_settings(_settings(rebalance=True)))
        for cents in range(5, 101, 5):
            line = config.describe_live_settings(
                _settings(rebalance=True, min_price_move=cents / 100))
            assert (f"| rebalance yes | min price movement {cents}c | rebalance until "
                    "maturity | wait after a trade 7 days | sell at") in line, (cents, line)
        # Turning a minimum on over rebalancing with none marks that one field
        ref = _settings(rebalance=True)
        line = config.describe_live_settings(
            _settings(rebalance=True, min_price_move=0.25), ref)
        assert "| rebalance yes | min price movement 25c (config: any) |" in line
        assert line.count("(config:") == 1
        # Turning rebalancing on with a minimum, over rebalancing off, marks both
        line = config.describe_live_settings(
            _settings(rebalance=True, min_price_move=0.10), _settings())
        assert ("| rebalance yes (config: no) | min price movement 10c (config: any) |"
                in line)
        assert line.count("(config:") == 2

    def test_rebalance_until_renders_maturity_or_its_days(self):
        # None is "maturity" (always rebalance); 1 and 7 name the days before it
        for days, text in ((None, "maturity"), (1, "1 day before maturity"),
                           (7, "7 days before maturity")):
            line = config.describe_live_settings(
                _settings(rebalance=True, rebalance_min_days_to_maturity=days))
            assert (f"| min price movement any | rebalance until {text} | "
                    "wait after a trade 7 days | sell at off |") in line
        # The mark names the reference's value, and only this field departs
        ref = _settings(rebalance=True, rebalance_min_days_to_maturity=7)
        line = config.describe_live_settings(_settings(rebalance=True), ref)
        assert "rebalance until maturity (config: 7 days before maturity)" in line
        assert line.count("(config:") == 1
        line = config.describe_live_settings(
            _settings(rebalance=True, rebalance_min_days_to_maturity=1), ref)
        assert "rebalance until 1 day before maturity (config: 7 days before maturity)" in line
        # A saved-defaults reference marks it "default"
        saved = dataclasses.replace(ref, origin=_SAVED_ORIGIN)
        line = config.describe_live_settings(_settings(rebalance=True), saved)
        assert "rebalance until maturity (default: 7 days before maturity)" in line

    def test_selling_renders_the_exact_whole_percent(self):
        # Off, then each level of the 1% grid as its whole percent: 0.29 * 100
        # is 28.999999999999996, which must never print as anything but 29
        assert "sell at off |" in config.describe_live_settings(_settings())
        for percent in range(1, 101):
            line = config.describe_live_settings(_settings(sell_at=percent / 100))
            assert f"sell at {percent}% of potential profit |" in line, (percent, line)
        line = config.describe_live_settings(_settings(sell_at=0.85, sell_min_days=7))
        assert line.endswith("sell at 85% of potential profit | min days to maturity 7 | "
                             "skip if closing within off | per-category k off | model off | "
                             "pair choice Widest gap | K by days off")

    def test_skip_if_closing_within_renders_off_or_its_days(self):
        # Followed only by per-category k, model mode and the pair choice: None is "off",
        # each of the menu's days names its days
        for days, text in ((None, "off"), (3, "3 days"), (7, "7 days"), (14, "14 days")):
            line = config.describe_live_settings(_settings(buy_min_days_to_close=days))
            assert line.endswith(f"| min days to maturity any | skip if closing within {text} "
                                 "| per-category k off | model off | "
                                 "pair choice Widest gap | K by days off")
        # The mark names the reference's value, and only this field departs
        ref = _settings(buy_min_days_to_close=7)
        line = config.describe_live_settings(_settings(), ref)
        assert line.endswith("skip if closing within off (config: 7 days) | per-category k off | "
                             "model off | pair choice Widest gap | K by days off")
        assert line.count("(config:") == 1
        saved = dataclasses.replace(ref, origin=_SAVED_ORIGIN)
        line = config.describe_live_settings(_settings(buy_min_days_to_close=14), saved)
        assert line.endswith("skip if closing within 14 days (default: 7 days) | "
                             "per-category k off | model off | pair choice Widest gap | "
                             "K by days off")

    def test_k_renders_exactly(self):
        # 0.751 and 0.75 must never print alike: a departure would read as none
        ref = _settings()
        line = config.describe_live_settings(_settings(interval_discount=0.751), ref)
        assert "k 0.751 (config: 0.75)" in line

    def test_k_is_noted_unused_while_per_category_k_is_on(self):
        # A run given a table sizes, adds to and trims every pair at its own k
        # from the table (pair_interval_discount), so the run's single k, which
        # the settings keep, is read by no live sizer or trim: the k row says
        # so after its value and any mark
        table = _varied_table()
        on = _settings(tier_floors=False, interval_discount=0.6, category_k=table)
        line = config.describe_live_settings(on, _settings(tier_floors=False))
        assert "| k 0.6 (config: 0.75) (unused: per-category k on) | per-trade cap" in line
        assert line.endswith(f"| per-category k on (table {table.digest}, 2 categories, "
                             "k 0.30-1.00) (config: off) | model off | "
                             "pair choice Widest gap | K by days off")
        assert line.count("(config:") == 2
        assert line.count("unused") == 1
        assert "| k 0.6 (unused: per-category k on) | per-trade cap" in (
            config.describe_live_settings(on))
        # Turning the mode on marks only its own row; the k row gains the note
        off = dataclasses.replace(on, category_k=None)
        line = config.describe_live_settings(on, off)
        assert line.count("(config:") == 1
        assert "| k 0.6 (unused: per-category k on) | per-trade cap" in line
        # With the mode off the k row carries no note, whatever the reference holds
        line = config.describe_live_settings(off, on)
        assert "unused" not in line
        assert "| k 0.6 | per-trade cap" in line
        # Nothing else differs between the two lines
        assert config.describe_live_settings(on).replace(
            f"on (table {table.digest}, 2 categories, k 0.30-1.00)", "off").replace(
                " (unused: per-category k on)", "") == config.describe_live_settings(off)

    def test_k_is_noted_unused_in_model_mode_and_the_model_named(self):
        # In model mode every pair is sized, added to and trimmed at the k its
        # model score gives it (pair_interval_discount), so the run's k is
        # unused, as with per-category k; the model row names the kind, the
        # file and the first 8 digits of the fingerprint
        on = _model_settings(interval_discount=0.6, rebalance=True)
        off = dataclasses.replace(on, model=None)
        line = config.describe_live_settings(on, off)
        assert "| k 0.6 (unused: model mode on) | per-trade cap" in line
        assert line.endswith(f"| per-category k off | model XGBoost (file {_PIN_FILE}, "
                             "fingerprint 1a2b3c4d…) (config: off) | pair choice Widest gap | "
                             "K by days off")
        assert line.count("(config:") == 1 and line.count("unused") == 1
        # With the mode off the k row carries no note, whatever the reference holds
        line = config.describe_live_settings(off, on)
        assert "unused" not in line and line.endswith(
            f"| model off (config: XGBoost (file {_PIN_FILE}, fingerprint 1a2b3c4d…)) | "
            "pair choice Widest gap | K by days off")
        # Each kind prints by its page name, and two files print differently
        for kind, name in config.MODEL_NAMES.items():
            pin = _pin(kind=kind, file=f"{kind}-20261216T093000Z-1a2b3c4d.joblib")
            assert config.live_setting_text("model", pin) == (
                f"{name} (file {pin.file}, fingerprint 1a2b3c4d…)")
        other = _pin(file="xgboost-20261217T093000Z-1a2b3c4d.joblib")
        assert config.live_setting_text("model", other) != config.live_setting_text(
            "model", _pin())
        assert config.live_setting_text("model", None) == "off"
        assert config.live_setting_label("model") == "model"

    def test_a_band_bound_renders_exactly_when_the_short_form_would_not(self):
        # %g keeps six significant digits: 0.3 and 0.3000001 print alike there
        ref = _settings(spread_band=(0.3, 0.9))
        s = _settings(spread_band=(0.3000001, 0.9))
        line = config.describe_live_settings(s, ref)
        assert "spread band 0.3000001-0.9 (config: 0.3-0.9)" in line

    def test_no_reference_marks_nothing(self):
        line = config.describe_live_settings(_settings(False, (0.0, 0.5), 0.8, 1.0))
        assert "(config:" not in line
        assert line == ("tier floors off | spread band 0-0.5 | k 0.8 | "
                        "per-trade cap 100% (no cap) | "
                        "exclude categories none | exclude tags none | rebalance no | "
                        "min price movement any | rebalance until maturity | "
                        "wait after a trade 7 days | sell at off | min days to maturity any | "
                        "skip if closing within off | per-category k off | model off | "
                        "pair choice Widest gap | K by days off")

    def test_a_filter_renders_its_names_and_none_for_none(self):
        # Each field renders the run's value, then config's in the mark; None is
        # "none" for the excluded categories and the excluded tags alike
        ref = _settings(exclude_categories=("Sports",))
        line = config.describe_live_settings(_settings(exclude_tags=("Basketball", "Soccer")), ref)
        assert "exclude categories none (config: Sports)" in line
        assert "exclude tags Basketball, Soccer (config: none)" in line
        # Case is part of the raw value: a case-only change departs and shows
        line = config.describe_live_settings(_settings(exclude_categories=("sports",)), ref)
        assert "exclude categories sports (config: Sports)" in line

    def test_a_filter_name_holding_a_separator_renders_exactly(self):
        # ("a, b",) and ("a", "b") must never print alike
        one = config.describe_live_settings(_settings(exclude_categories=("a, b",)))
        two = config.describe_live_settings(_settings(exclude_categories=("a", "b")))
        assert "exclude categories 'a, b' |" in one
        assert "exclude categories a, b |" in two
        assert one != two
        for sep in (";", "|"):
            line = config.describe_live_settings(_settings(exclude_tags=(f"x{sep}y", "z")))
            assert f"exclude tags 'x{sep}y', 'z'" in line

    @pytest.mark.parametrize("field", ["exclude_categories", "exclude_tags"])
    def test_only_the_name_any_is_refused_never_a_name_containing_it(self, field):
        # Only the name "any" is refused, never one containing it ("Any Awards")
        s = _settings(**{field: ("Companies", "Any Awards")})
        assert getattr(s, field) == ("Companies", "Any Awards")
        label = {"exclude_categories": "exclude categories", "exclude_tags": "exclude tags"}[field]
        assert f"{label} Companies, Any Awards" in config.describe_live_settings(s)
        assert config.describe_live_settings(s) != config.describe_live_settings(_settings())

    def test_a_saved_defaults_reference_marks_default(self):
        # A reference read from the saved file (any origin but config.py's)
        ref = dataclasses.replace(_settings(), origin=_SAVED_ORIGIN)
        s = _settings(False, (0.0, 0.5), 0.8, 1.0)
        line = config.describe_live_settings(s, ref)
        assert line == (
            "tier floors off (default: on) | spread band 0-0.5 (default: none) | "
            "k 0.8 (default: 0.75) | per-trade cap 100% (no cap) (default: 20%) | "
            "exclude categories none | exclude tags none | "
            "rebalance no | min price movement any | rebalance until maturity | "
            "wait after a trade 7 days | sell at off | min days to maturity any | "
            "skip if closing within off | per-category k off | model off | "
            "pair choice Widest gap | K by days off")
        assert "(config:" not in line
        # Every field's mark follows the reference's origin, one mark per departure
        for name in config.LIVE_TOGGLE_FIELDS:
            value, mark = self._DEPARTURES[name]
            saved = dataclasses.replace(self._reference_for(name), origin=_SAVED_ORIGIN)
            line = config.describe_live_settings(
                dataclasses.replace(saved, **{name: value}), saved)
            assert line.count("(default:") == 1 and "(config:" not in line, line
            assert mark.replace("(config:", "(default:") in line, (name, line)
        # Equal toggles mark nothing, whatever either origin says
        assert "(default:" not in config.describe_live_settings(_settings(), ref)

    def test_a_config_reference_still_marks_config(self):
        # The mark reads the REFERENCE's origin, never the settings'
        ref = _settings()
        assert ref.origin == config.LIVE_DEFAULTS_FROM_CONFIG
        s = dataclasses.replace(_settings(interval_discount=0.6), origin=_SAVED_ORIGIN)
        line = config.describe_live_settings(s, ref)
        assert "k 0.6 (config: 0.75)" in line and "(default:" not in line

    def test_describe_trade_filter_names_the_filter_in_the_same_words(self):
        assert config.describe_trade_filter(_settings()) == "exclude categories none; exclude tags none"
        s = _settings(exclude_categories=("Economics", "Sports"), exclude_tags=("Oil & Gas",))
        assert config.describe_trade_filter(s) == (
            "exclude categories Economics, Sports; exclude tags Oil & Gas")
        line = config.describe_live_settings(s)
        assert "exclude categories Economics, Sports" in line and "exclude tags Oil & Gas" in line


class TestLiveRuleWarnings:
    """live_rule_warnings: settings that empty part of the time-series
    strategy, or let one pair stake more than LIVE_EXPOSURE_WARN_FRACTION."""

    def test_the_shipped_values_warn_nothing(self):
        assert config.live_rule_warnings(live_settings()) == []
        assert config.live_rule_warnings(_settings()) == []

    def test_a_ceiling_on_the_long_tier_keeps_only_that_spread(self):
        (text,) = config.live_rule_warnings(_settings(spread_band=(0.0, 0.30)))
        assert "sits on the 0.3 entry floor" in text and "16-30 days apart" in text

    def test_a_ceiling_below_the_long_tier_empties_it(self):
        (text,) = config.live_rule_warnings(_settings(spread_band=(0.0, 0.29)))
        assert "is below the 0.3 entry floor" in text and "16-30 days apart" in text
        assert "none of them can trade" in text

    def test_a_ceiling_on_the_short_tier(self):
        out = config.live_rule_warnings(_settings(spread_band=(0.0, 0.15)))
        assert len(out) == 2
        assert "sits on the 0.15 entry floor" in out[0] and "0-15 days apart" in out[0]
        assert "is below the 0.3 entry floor" in out[1] and "16-30 days apart" in out[1]

    def test_the_ceiling_is_judged_with_the_live_rules_epsilon(self):
        # Within PRICE_EPSILON under a tier the ceiling still keeps a spread on it
        (text,) = config.live_rule_warnings(
            _settings(spread_band=(0.0, 0.30 - PRICE_EPSILON / 2)))
        assert "sits on" in text

    def test_with_the_tiers_off_the_band_floor_is_the_entry_floor(self):
        # The band floor is the entry floor at every gap, below the ceiling ...
        assert config.live_rule_warnings(_settings(tier_floors=False, spread_band=(0.0, 0.1))) == []
        assert config.live_rule_warnings(
            _settings(tier_floors=False, spread_band=(0.2, 0.200002))) == []
        # ... but within PRICE_EPSILON of it only a spread on the floor trades,
        # judged once for every deadline gap
        (text,) = config.live_rule_warnings(
            _settings(tier_floors=False, spread_band=(0.2, 0.2000001)))
        assert text == ("the spread band's 0.2000001 ceiling sits on the 0.2 entry floor for "
                        "time-series pairs at any deadline gap, so only spreads exactly on "
                        "it can trade")
        # With the tiers on, the same state warns once per tier range
        assert len(config.live_rule_warnings(
            _settings(spread_band=(0.5, 0.5000005)))) == 2
        assert len(config.live_rule_warnings(
            _settings(tier_floors=False, spread_band=(0.5, 0.5000005)))) == 1

    def test_a_ceiling_on_a_floor_of_zero_admits_nothing(self):
        # On a floor of 0 a spread on the floor is not positive: nothing trades
        band = (0.0, PRICE_EPSILON / 2)
        (text,) = config.live_rule_warnings(_settings(tier_floors=False, spread_band=band))
        assert "sits on the 0 entry floor for time-series pairs at any deadline gap" in text
        assert "pB - pA must be positive, so none of them can trade" in text
        assert "only spreads exactly on it" not in text
        # ... as the live rule confirms
        s = _settings(tier_floors=False, spread_band=band)
        assert config.time_series_spread_refusal(0.0, 5, s) == config.SPREAD_NOT_POSITIVE
        assert config.time_series_spread_refusal(band[1], 5, s) == config.SPREAD_NOT_POSITIVE

    def test_a_ceiling_well_above_both_tiers_is_silent(self):
        assert config.live_rule_warnings(_settings(spread_band=(0.2, 0.6))) == []

    def test_a_lifted_cap_at_a_low_k_warns_for_a_time_series_pair(self):
        # --size-cap 60 --interval-discount 0.4: a time-series pair reaches the cap
        out = config.live_rule_warnings(_settings(interval_discount=0.4, size_cap=0.6))
        assert out == [
            "one time-series pair may stake up to 60% of the portfolio value, above the "
            "20% this check accepts",
        ]

    def test_no_cap_at_k_075_warns_once(self):
        # --size-cap 100 at k 0.75: a time-series pair may stake 1 - k = 25%
        (text,) = config.live_rule_warnings(_settings(size_cap=1.0))
        assert "one time-series pair may stake up to 25%" in text

    @pytest.mark.parametrize("cap", [0.05, 0.20, 0.35, 0.60, 1.0])
    @pytest.mark.parametrize("k", [0.4, 0.75, 1.0])
    def test_no_sentence_names_another_pair_type(self, cap, k):
        # Any other type is capped at 0 (pair_size_cap), so only a time-series
        # pair can stake anything to warn about
        for text in config.live_rule_warnings(_settings(interval_discount=k, size_cap=cap)):
            assert "same-title" not in text and "time-series" in text, text

    def test_a_bound_a_hair_over_the_threshold_prints_exactly(self):
        # 1 - 0.7996 = 0.2004: over 20%, and never printed as 20%
        (text,) = config.live_rule_warnings(_settings(interval_discount=0.7996, size_cap=1.0))
        assert "up to 20.04% of the portfolio value" in text

    def test_k_of_one_names_the_dead_time_series_leg(self):
        (text,) = config.live_rule_warnings(_settings(interval_discount=1.0))
        assert text.startswith("k = 1.0: ") and "no time-series trade can size" in text

    def test_a_table_whose_every_k_is_one_is_named_instead_of_k(self):
        # With per-category k on, every pair's k comes from the table: when
        # every k there is 1, the sentence names the table, not the run's k
        on = _settings(tier_floors=False, interval_discount=1.0, category_k=make_k_table(1.0))
        assert config.live_rule_warnings(on) == [
            "every k in the per-category k table is 1.00: time-series Kelly cannot be "
            "positive, so no time-series trade can size"]

    def test_a_table_whose_every_k_is_one_warns_over_a_lower_run_k(self):
        # The bound (max_kelly_fraction) reads the table's smallest k, not the
        # run's own: a run k of 0.75 does not keep the table's pairs sizable
        on = _settings(tier_floors=False, interval_discount=0.75, category_k=make_k_table(1.0))
        assert config.max_kelly_fraction("time_series", on) == 0.0
        assert config.live_rule_warnings(on) == [
            "every k in the per-category k table is 1.00: time-series Kelly cannot be "
            "positive, so no time-series trade can size"]

    def test_a_run_k_of_one_under_a_table_with_a_lower_k_warns_nothing_about_k(self):
        # Under a table the run's own k sizes no pair, so its k = 1 is no
        # warning: at the table's 0.8 the bound is the 20% cap
        on = _settings(tier_floors=False, interval_discount=1.0, category_k=make_k_table(0.8))
        assert config.max_kelly_fraction("time_series", on) == pytest.approx(0.20)
        assert config.live_rule_warnings(on) == []
        # ... and with no cap the stake bound is 1 minus the table's smallest
        # k (0.4 here), never 1 minus the run's
        lifted = dataclasses.replace(on, size_cap=1.0, category_k=make_k_table(0.4))
        assert config.live_rule_warnings(lifted) == [
            "one time-series pair may stake up to 60% of the portfolio value, above the "
            "20% this check accepts"]

    @pytest.mark.parametrize("cap", [0.05, 0.10, 0.20, 0.35, 0.60, 1.0])
    @pytest.mark.parametrize("k", [0.4, 0.75, 0.8, 1.0])
    def test_rebalancing_adds_no_sentence(self, cap, k):
        # Kelly on the whole position keeps a held pair within max_kelly_fraction
        # of the portfolio value, the bound the EXPOSURE sentence already names,
        # and a trim only sells, so rebalancing changes no sentence at any cap or k
        off = _settings(interval_discount=k, size_cap=cap)
        on = dataclasses.replace(off, rebalance=True)
        assert config.live_rule_warnings(on) == config.live_rule_warnings(off)
        moved = dataclasses.replace(on, min_price_move=0.10)
        assert config.live_rule_warnings(moved) == config.live_rule_warnings(off)

    def test_the_threshold_is_the_constant(self, monkeypatch):
        monkeypatch.setattr(config, "LIVE_EXPOSURE_WARN_FRACTION", 0.10)
        (text,) = config.live_rule_warnings(_settings())
        assert "one time-series pair may stake up to 20%" in text and "above the 10%" in text


class TestRebalanceChangeWarnings:
    """rebalance_change_warnings: with Rebalance yes, a lower size cap or a
    higher k can sell more of the held pairs (through a Kelly trim), and a
    shorter wait after a trade can sell them sooner. One sentence names every
    such change, and nothing else is warned about."""

    # A per-trade cap of 20%, k 0.8, rebalancing on
    _NOW = LiveSettings(tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
                        size_cap=0.2, rebalance=True)

    @staticmethod
    def _sentence(named: str) -> list:
        """The sentence for these changes: each reaches a lone leg as well as a pair."""
        return [f"with Rebalance yes, these settings can sell more of the held pairs: "
                f"{named}; each exact held time-series pair, or lone leg whose partner has "
                "paid out, worth more than its new Kelly size is sold down to it before "
                "anything is bought, once the wait since its last trade has passed"]

    def test_each_change_that_sells_is_named(self):
        new = dataclasses.replace
        # The cap is named as the "Live settings:" line names it
        assert config.rebalance_change_warnings(self._NOW, new(self._NOW, size_cap=0.1)) == (
            self._sentence("the per-trade cap goes from 20% to 10%"))
        assert "per-trade cap 10%" in config.describe_live_settings(new(self._NOW, size_cap=0.1))
        assert config.rebalance_change_warnings(
            self._NOW, new(self._NOW, interval_discount=0.85)) == self._sentence(
                "k goes from 0.8 to 0.85, which lowers a time-series pair's chance of paying")
        # Both at once, joined by "and"
        assert config.rebalance_change_warnings(
            self._NOW, new(self._NOW, size_cap=0.1, interval_discount=0.9)) == self._sentence(
                "the per-trade cap goes from 20% to 10% and k goes from 0.8 to 0.9, which "
                "lowers a time-series pair's chance of paying")
        # No cap at all reads as such
        uncapped = new(self._NOW, size_cap=1.0)
        assert config.rebalance_change_warnings(uncapped, new(uncapped, size_cap=0.5)) == (
            self._sentence("the per-trade cap goes from 100% (no cap) to 50%"))

    def test_every_sentence_names_lone_legs_and_no_other_pair_type(self):
        # A lone leg is the later market of a time-series pair, trimmed to the
        # per-trade cap and k like the pair, so both changes reach one; a held
        # pair of any other type is never trimmed, so none is named
        new = dataclasses.replace
        for proposed in (new(self._NOW, size_cap=0.1), new(self._NOW, interval_discount=0.9),
                         new(self._NOW, size_cap=0.05, interval_discount=0.95)):
            [text] = config.rebalance_change_warnings(self._NOW, proposed)
            assert ("each exact held time-series pair, or lone leg whose partner has paid "
                    "out, worth more than") in text
            assert "same-title" not in text

    def test_the_cap_compared_is_the_one_a_time_series_pair_is_trimmed_to(self):
        # Every pair of grid cells: a lower per-trade cap is named, any other is not
        grid = [round(config.SIZE_CAP_STEP * steps, 2) for steps in range(1, 21)]
        for before in grid:
            for after in grid:
                current = dataclasses.replace(self._NOW, size_cap=before)
                proposed = dataclasses.replace(self._NOW, size_cap=after)
                named = bool(config.rebalance_change_warnings(current, proposed))
                assert named is (pair_size_cap("time_series", after)
                                 < pair_size_cap("time_series", before)), (before, after)

    @pytest.mark.parametrize("change", [
        # Rebalancing off in the proposed settings: nothing is trimmed at all
        {"rebalance": False, "size_cap": 0.1},
        # A cap raised, k lowered, or nothing changed: nothing more is sold
        {"size_cap": 0.3}, {"interval_discount": 0.7}, {},
        # Settings that only buy differently
        {"tier_floors": True, "spread_band": (0.0, 1.0)},
        # A minimum price move only holds a trim back
        {"min_price_move": 0.1},
    ])
    def test_nothing_is_said_when_no_more_is_sold(self, change):
        assert config.rebalance_change_warnings(
            self._NOW, dataclasses.replace(self._NOW, **change)) == []

    @pytest.mark.parametrize("before, after", [(7, 1), (7, None), (1, None), (None, 1),
                                               (None, 7), (1, 7)])
    def test_rebalance_until_is_never_named(self, before, after):
        # "Rebalance until" only holds a trim back near maturity and never makes
        # one bigger, so no sentence names it, lowered or raised
        current = dataclasses.replace(self._NOW, rebalance_min_days_to_maturity=before)
        proposed = dataclasses.replace(self._NOW, rebalance_min_days_to_maturity=after)
        assert config.rebalance_change_warnings(current, proposed) == []

    def test_turning_rebalancing_on_is_judged_by_the_settings_it_trims_by(self):
        # Saved off, proposed on with a lower cap: the first trims use the new
        # cap, so it is named
        off = dataclasses.replace(self._NOW, rebalance=False)
        assert config.rebalance_change_warnings(off, dataclasses.replace(self._NOW, size_cap=0.1))

    # Per-category k: with a table on either side, each side's k is compared
    # cell by cell too (a category in one band of mid spread). _varied_table's
    # cells, band by band (Politics, Sports, a category it does not name):
    #   0-0.2: 0.5, 0.4, 0.5    0.2-0.4: 0.3, 0.55, 0.6    0.4-0.6: 0.9, 0.7, 0.7
    #   0.6-0.8: 1.0, 0.8, 1.0  0.8-1: 0.65, 0.65, 0.65
    # _yes_settings rebalances, at k 0.8 and a 10% per-trade cap

    _NO_CATEGORY = ("pairs whose series Kalshi's category listing lacks, never trimmed with "
                    "per-category k on, can be trimmed at k 0.8")

    def test_yes_to_no_names_each_cell_below_the_single_k_and_the_pairs_with_no_category(self):
        on = _yes_settings(_varied_table())
        off = dataclasses.replace(on, category_k=None)
        # 11 cells rise to 0.8; the three largest rises are named (a tie in a
        # band names the category the table names first) and the rest counted.
        # Each table change holds commas, so ", and" starts the next one
        assert config.rebalance_change_warnings(on, off) == self._sentence(
            "k rises in 11 cells of a category and a band of mid spread ('Politics' in band "
            "0.2-0.4 from 0.30 to 0.80, 'Sports' in band 0-0.2 from 0.40 to 0.80, 'Politics' "
            "in band 0-0.2 from 0.50 to 0.80 and 8 more), which lowers a time-series pair's "
            f"chance of paying in those cells, and {self._NO_CATEGORY}")

    @pytest.mark.parametrize("k", [0.8, 0.9, 1.0])
    def test_yes_to_no_names_the_pairs_with_no_category_whatever_the_cells_hold(self, k):
        # Every cell at or above the single k: no cell rises, but a pair whose
        # series has no category, never trimmed with the table, now can be
        on = _yes_settings(make_k_table(k))
        off = dataclasses.replace(on, category_k=None)
        assert config.rebalance_change_warnings(on, off) == self._sentence(self._NO_CATEGORY)

    def test_no_to_yes_names_only_the_cells_above_the_single_k(self):
        on = _yes_settings(_varied_table())
        off = dataclasses.replace(on, category_k=None)
        # A pair with no category is never trimmed with the table, so that
        # row says nothing; three cells rise above 0.8
        assert config.rebalance_change_warnings(off, on) == self._sentence(
            "k rises in 3 cells of a category and a band of mid spread ('Politics' in band "
            "0.6-0.8 from 0.80 to 1.00, any other category in band 0.6-0.8 from 0.80 to 1.00 "
            "and 'Politics' in band 0.4-0.6 from 0.80 to 0.90), which lowers a time-series "
            "pair's chance of paying in those cells")
        # A table at or below the single k everywhere sells nothing more
        low = _yes_settings(make_k_table(0.8))
        assert config.rebalance_change_warnings(dataclasses.replace(low, category_k=None),
                                                low) == []

    def test_a_new_table_that_keeps_the_largest_k_but_raises_one_cell_warns(self):
        before = _varied_table()
        sports = (_own(50, 0.6), *_VARIED_SPORTS[1:])
        after = _varied_table(cells=(("Politics", _VARIED_POLITICS), ("Sports", sports)))
        assert (after.smallest_k, after.largest_k) == (before.smallest_k, before.largest_k)
        assert config.rebalance_change_warnings(
            _yes_settings(before), _yes_settings(after)) == self._sentence(
                "k rises in 1 cell of a category and a band of mid spread ('Sports' in band "
                "0-0.2 from 0.40 to 0.60), which lowers a time-series pair's chance of paying "
                "in that cell")
        # ... and back down sells nothing more
        assert config.rebalance_change_warnings(
            _yes_settings(after), _yes_settings(before)) == []

    def test_a_category_one_table_lacks_reads_its_band_s_k_there(self):
        # The new table names Economics: the old one gave it its band's k
        before = make_k_table(0.7, categories=("Politics",))
        after = make_k_table(0.7, categories=("Economics", "Politics"))
        raised = (_own(40, 0.75),) + after.cells[0][1][1:]
        after = dataclasses.replace(after, cells=(("Economics", raised), after.cells[1]))
        assert config.rebalance_change_warnings(
            _yes_settings(before), _yes_settings(after)) == self._sentence(
                "k rises in 1 cell of a category and a band of mid spread ('Economics' in band "
                "0-0.2 from 0.70 to 0.75), which lowers a time-series pair's chance of paying "
                "in that cell")

    def test_an_identical_table_at_the_same_single_k_never_warns(self):
        on = _yes_settings(_varied_table())
        assert config.rebalance_change_warnings(on, on) == []
        # A table measured elsewhere but holding the same k sells nothing more
        elsewhere = _yes_settings(_varied_table(built_from="another backtest"))
        assert elsewhere != on
        assert config.rebalance_change_warnings(on, elsewhere) == []
        # ... nor does a lower single k under it
        assert config.rebalance_change_warnings(
            on, dataclasses.replace(on, interval_discount=0.6)) == []

    _HIGHER_K = "k goes from 0.8 to 0.95, which lowers a time-series pair's chance of paying"

    def test_an_identical_table_never_warns_at_any_single_k(self):
        # With per-category k on, every live Kelly trim reads the k the table
        # gives the held pair (seller._trim_one, through held_pair_kelly_prob),
        # and the run's single k is kept but unused: under the same table no
        # single k, higher or lower, sells more of a held pair
        on = _yes_settings(_varied_table())
        for k in (0.6, 0.8, 0.95, 1.0):
            assert config.rebalance_change_warnings(
                on, dataclasses.replace(on, interval_discount=k)) == [], k
        # Beside a lower cap, only the cap is named
        assert config.rebalance_change_warnings(
            on, dataclasses.replace(on, interval_discount=0.95, size_cap=0.05)) == (
                self._sentence("the per-trade cap goes from 10% to 5%"))
        # With neither side holding a table, the same higher k is named
        off = dataclasses.replace(on, category_k=None)
        assert config.rebalance_change_warnings(
            off, dataclasses.replace(off, interval_discount=0.95)) == (
                self._sentence(self._HIGHER_K))

    _SHORTER_WAIT = ("the wait after a trade goes from 7 days to 1 day, so a pair can be sold "
                     "down sooner after its last trade")

    def test_a_shorter_wait_is_named_with_a_table_as_without_one(self):
        # Per-category k leaves the wait after a trade free and still applies
        # it, so a shorter one is named under the same table, as under one k
        on = _yes_settings(_varied_table())
        assert on.rebalance_wait_days == 7
        for settings in (on, dataclasses.replace(on, category_k=None)):
            sooner = dataclasses.replace(settings, rebalance_wait_days=1)
            assert config.rebalance_change_warnings(settings, sooner) == (
                self._sentence(self._SHORTER_WAIT))
            # A longer wait only holds a trim back
            assert config.rebalance_change_warnings(sooner, settings) == []
        # Beside a lower cap, joined by "and"; beside cells whose k rises,
        # before them
        assert config.rebalance_change_warnings(
            on, dataclasses.replace(on, rebalance_wait_days=1, size_cap=0.05)) == (
                self._sentence(f"the per-trade cap goes from 10% to 5% and {self._SHORTER_WAIT}"))
        higher = _yes_settings(make_k_table(0.9))
        [text] = config.rebalance_change_warnings(
            _yes_settings(make_k_table(0.5)),
            dataclasses.replace(higher, rebalance_wait_days=1))
        assert f"more of the held pairs: {self._SHORTER_WAIT}, and " in text

    def test_a_higher_single_k_is_not_named_on_turning_per_category_k_on(self):
        # Every cell at or below the old single k, and the new single k kept
        # but unused: no k a held pair is trimmed at rises
        low = _yes_settings(make_k_table(0.5))
        assert config.rebalance_change_warnings(
            dataclasses.replace(low, category_k=None),
            dataclasses.replace(low, interval_discount=0.95)) == []

    def test_turning_per_category_k_off_at_a_higher_single_k_names_the_cells_below_it(self):
        # The old single k was unused, so the change is read cell by cell: the
        # cells below the new single k, then the pairs with no category, the
        # second table change after ", and"
        on = _yes_settings(make_k_table(0.9))
        off = dataclasses.replace(on, category_k=None, interval_discount=0.95)
        assert config.rebalance_change_warnings(on, off) == self._sentence(
            "k rises in 10 cells of a category and a band of mid spread "
            "('Politics' in band 0-0.2 from 0.90 to 0.95, any other category in band 0-0.2 "
            "from 0.90 to 0.95, 'Politics' in band 0.2-0.4 from 0.90 to 0.95 and 7 more), "
            "which lowers a time-series pair's chance of paying in those cells, and pairs "
            "whose series Kalshi's category listing lacks, never trimmed with per-category k "
            "on, can be trimmed at k 0.95")

    def test_a_k_too_close_to_print_apart_is_written_exactly(self):
        # 0.8 and 0.801 both print as 0.80, so both are written exactly
        on = _yes_settings(make_k_table(0.801))
        [text] = config.rebalance_change_warnings(dataclasses.replace(on, category_k=None), on)
        assert ("k rises in 10 cells of a category and a band of mid spread ('Politics' in "
                "band 0-0.2 from 0.8 to 0.801, any other category in band 0-0.2 from 0.8 to "
                "0.801, 'Politics' in band 0.2-0.4 from 0.8 to 0.801 and 7 more)") in text

    def test_a_name_holding_and_or_a_comma_reads_as_one_name(self):
        on = _yes_settings(make_k_table(0.9, categories=("Climate and Weather", "A, B")))
        [text] = config.rebalance_change_warnings(dataclasses.replace(on, category_k=None), on)
        assert ("('A, B' in band 0-0.2 from 0.80 to 0.90, 'Climate and Weather' in band 0-0.2 "
                "from 0.80 to 0.90, any other category in band 0-0.2 from 0.80 to 0.90 and "
                "12 more)") in text

    def test_a_lower_cap_and_the_pairs_with_no_category_are_named_together(self):
        on = _yes_settings(make_k_table(0.9))
        off = dataclasses.replace(on, category_k=None, size_cap=0.05)
        assert config.rebalance_change_warnings(on, off) == self._sentence(
            f"the per-trade cap goes from 10% to 5%, and {self._NO_CATEGORY}")

    def test_the_cells_are_compared_only_with_rebalance_yes(self):
        on = _yes_settings(_varied_table())
        assert config.rebalance_change_warnings(
            on, dataclasses.replace(on, category_k=None, rebalance=False)) == []
        assert config.rebalance_change_warnings(
            dataclasses.replace(on, category_k=None),
            dataclasses.replace(on, rebalance=False)) == []

    @pytest.mark.parametrize("change", [{"min_price_move": 0.1},
                                        {"rebalance_min_days_to_maturity": 7}])
    def test_the_price_move_and_rebalance_until_stay_unnamed_with_a_table(self, change):
        # Both only hold a trim back: with a table on either side, the sentence
        # still names only the cells and the pairs with no category
        on = _yes_settings(make_k_table(0.9))
        off = dataclasses.replace(on, category_k=None, **change)
        assert config.rebalance_change_warnings(on, off) == self._sentence(self._NO_CATEGORY)
        if "rebalance_min_days_to_maturity" in change:
            # Rebalance until may change under the table too
            assert config.rebalance_change_warnings(
                on, dataclasses.replace(on, **change)) == []

    # Model mode: a held pair is trimmed at the pinned model's chance, so no k
    # or table is compared; one sentence of its own names the move
    _MODEL_ON = ("with Rebalance yes, turning model mode on makes the next run trim each "
                 "held pair to the model's chance of paying, which can sell part or all of "
                 "the pairs bought at the fixed k; lone legs (the later market of a pair "
                 "whose earlier market has paid out) are no longer trimmed")
    _MODEL_OFF = ("with Rebalance yes, turning model mode off trims each held pair at k "
                  "again, which can sell positions the model sized")
    _MODEL_CHANGED = ("with Rebalance yes, a change of model re-prices every held pair at "
                      "the new model's chance of paying, which can sell part or all of them")

    def test_turning_model_mode_on_or_off_or_changing_the_model_is_named(self):
        static = dataclasses.replace(self._NOW, spread_band=(0.0, 1.0))
        on = dataclasses.replace(static, model=_pin())
        assert config.rebalance_change_warnings(static, on) == [self._MODEL_ON]
        assert config.rebalance_change_warnings(on, static) == [self._MODEL_OFF]
        other = dataclasses.replace(on, model=_pin(
            kind="logit", file="logit-20261216T093000Z-1a2b3c4d.joblib"))
        assert config.rebalance_change_warnings(on, other) == [self._MODEL_CHANGED]
        # The same model names nothing; nor does any of it without Rebalance yes
        assert config.rebalance_change_warnings(on, dataclasses.replace(on)) == []
        for current, proposed in ((static, on), (on, static), (on, other)):
            assert config.rebalance_change_warnings(
                current, dataclasses.replace(proposed, rebalance=False)) == []

    def test_no_k_or_table_is_compared_while_either_side_is_in_model_mode(self):
        # A k means nothing to a model: a higher k beside model mode, on
        # either side, is not named, and neither is a table turned off
        static = dataclasses.replace(self._NOW, spread_band=(0.0, 1.0))
        on = dataclasses.replace(static, model=_pin())
        assert config.rebalance_change_warnings(
            on, dataclasses.replace(on, interval_discount=0.95)) == []
        assert config.rebalance_change_warnings(
            dataclasses.replace(static, interval_discount=0.5), on) == [self._MODEL_ON]
        table = _yes_settings(_varied_table())
        moved = dataclasses.replace(table, category_k=None, model=_pin())
        # ... and the pairs held were bought at the table's k, not one fixed k
        assert config.rebalance_change_warnings(table, moved) == [
            self._MODEL_ON.replace("bought at the fixed k", "bought at per-category k")]

    def test_turning_model_mode_off_names_the_k_the_held_pairs_are_trimmed_at_next(self):
        # Back to the run's one k, or to the cell a proposed table gives each
        # pair's category, never a fixed k the table does not use
        static = dataclasses.replace(self._NOW, spread_band=(0.0, 1.0))
        on = dataclasses.replace(static, model=_pin())
        assert config.rebalance_change_warnings(on, static) == [self._MODEL_OFF]
        table = _yes_settings(_varied_table())
        modelled = dataclasses.replace(table, category_k=None, model=_pin())
        assert config.rebalance_change_warnings(modelled, table) == [
            "with Rebalance yes, turning model mode off trims each held pair at the k the "
            "per-category k table gives its category, which can sell positions the model "
            "sized"]

    def test_a_lower_cap_or_shorter_wait_is_still_named_beside_model_mode(self):
        # Both still apply in model mode; the first sentence names them, with
        # no lone leg, which model mode never trims
        static = dataclasses.replace(self._NOW, spread_band=(0.0, 1.0))
        on = dataclasses.replace(static, model=_pin())
        lower = dataclasses.replace(on, size_cap=0.1, rebalance_wait_days=2)
        assert config.rebalance_change_warnings(on, lower) == [
            "with Rebalance yes, these settings can sell more of the held pairs: the "
            "per-trade cap goes from 20% to 10% and the wait after a trade goes from 7 days "
            "to 2 days, so a pair can be sold down sooner after its last trade; each exact "
            "held time-series pair worth more than its new Kelly size is sold down to it "
            "before anything is bought, once the wait since its last trade has passed"]
        [first, second] = config.rebalance_change_warnings(
            static, dataclasses.replace(lower, size_cap=0.1))
        assert first.startswith("with Rebalance yes, these settings can sell more of the "
                                "held pairs: the per-trade cap goes from 20% to 10%")
        assert second == self._MODEL_ON
        # Turning model mode off again: the static side trims lone legs too
        [first, second] = config.rebalance_change_warnings(
            lower, dataclasses.replace(static, size_cap=0.05))
        assert "or lone leg whose partner has paid out" in first
        assert second == self._MODEL_OFF


class TestShippedLiveToggles:
    """The live toggles config.py ships, read unpatched end to end: any
    positive time-series spread up to 0.5 is admitted, books price up to a
    leg-price sum of 1.0 with no-edge levels cut, and one time-series pair
    stakes at most 20% (1 - k; any other pair type is capped at 0). Changing
    a toggle means re-pinning this class."""

    _SHIPPED = LiveSettings(tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8,
                            size_cap=1.0, exclude_categories=None, exclude_tags=None,
                            rebalance=True)
    # The values conftest's apply_pre_toggle_defaults pins, for the controls
    _BEFORE = LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                           size_cap=0.2)

    def test_the_shipped_settings(self):
        assert live_settings() == self._SHIPPED
        assert (config.TIME_SERIES_TIER_FLOORS, config.TIME_SERIES_SPREAD_BAND,
                config.TIME_SERIES_INTERVAL_PROB_DISCOUNT, config.BUDGET_FRACTION,
                config.TRADE_EXCLUDE_CATEGORIES, config.TRADE_EXCLUDE_TAGS,
                config.REBALANCE, config.MIN_PRICE_MOVE, config.REBALANCE_MIN_DAYS_TO_MATURITY,
                config.SELL_AT, config.SELL_MIN_DAYS) == (
            False, (0.0, 0.5), 0.80, 1.0, None, None, True, None, None, None, None)
        # ... and the seed proposes rebalancing too, with no minimum price move and
        # no limit on how close to maturity a position is rebalanced
        assert (config.LIVE_DEFAULTS_SEED.rebalance, config.LIVE_DEFAULTS_SEED.min_price_move,
                config.LIVE_DEFAULTS_SEED.rebalance_min_days_to_maturity) == (True, None, None)
        # Per-category k ships off, and the seed proposes it off
        assert config.CATEGORY_K is None and live_settings().category_k is None
        assert config.LIVE_DEFAULTS_SEED.category_k is None

    def test_the_finder_admits_any_positive_spread_up_to_the_ceiling(self, caplog):
        # 0.10 at 10 days and 0.20 at 20 days sit under their tiers and are
        # admitted; 0.55 is over the 0.5 ceiling and refused, and counted
        def scan(gap, pA, pB, settings=None):
            mA, mB = _ts._ts_pair_markets(gap_days=gap, pA=pA, pB=pB)
            return scanner.find_time_series_pairs(MagicMock(), held_tickers=set(),
                                                  markets=[mA, mB], settings=settings)

        for gap, pA, pB in ((10, 0.30, 0.40), (20, 0.30, 0.50)):
            [pair] = scan(gap, pA, pB)
            assert pair.pB - pair.pA == pytest.approx(pB - pA)
            # Control: the pre-toggle rule refuses it at its tier
            assert scan(gap, pA, pB, settings=self._BEFORE) == []
        with caplog.at_level(logging.INFO):
            assert scan(10, 0.30, 0.85) == []
        assert ("Time-series candidates refused above the spread band's 0.5 ceiling "
                "(pB - pA; before the one-best-per-group contest): 1") in caplog.text
        # Control: the pre-toggle rule has no ceiling
        assert len(scan(10, 0.30, 0.85, settings=self._BEFORE)) == 1

    def test_the_price_sum_ceiling_is_one_and_the_fee_cut_is_live(self):
        # TestEnrichmentSpreadRule's fixture: its second level (0.53 + 0.45)
        # sits inside the 1.0 ceiling with an edge under its fee, so it is cut
        pair = _ts._ts_candidate(gap_days=10, pA=0.30, pB=0.56, nB=0.45)
        assert scanner._pair_max_sum(pair, live_settings()) == 1.0
        [enriched] = scanner.enrich_with_orderbook_prices(
            _ts.TestEnrichmentSpreadRule._adversary_client(), [pair], 1_000_000)
        assert enriched.tradeable is True
        assert enriched.depth_levels == (pytest.approx((0.30, 0.45, 100.0)),)
        spec = compute_trade(enriched, 1_000_000)
        assert spec is not None and spec.x == 100
        # With the tiers on, the 0.85 ceiling excludes that level on its own
        assert scanner._pair_max_sum(pair, self._BEFORE) == pytest.approx(0.85)

    def test_every_time_series_spec_stakes_under_20_percent(self):
        # No per-trade cap: 1 - k = 0.20 bounds it on every uncrossed book
        assert max_kelly_fraction("time_series", live_settings()) == 0.2
        now = datetime.now(UTC)
        sized = 0
        for pA in (0.01, 0.05, 0.10, 0.20, 0.30, 0.40):
            for nB in (0.05, 0.15, 0.30, 0.45):
                for extra in (0.0, 0.02, 0.10):
                    pB = round(1.0 - nB + extra, 2)
                    if pB >= 1.0 or pB - pA > 0.5:
                        continue
                    pair = MagicMock()
                    pair.pA, pair.pB, pair.nA, pair.nB = pA, pB, 1 - pA, nB
                    # The forecast's input, as enrichment writes it from the books' tops
                    pair.mid_spread = time_series_mid_spread(pA, 1 - pA, pB, nB)
                    pair.pair_type, pair.tradeable, pair.max_contracts = "time_series", True, 0
                    # No model score, as a pair carries with model mode off
                    pair.model_p = None
                    pair.canonical_title = f"ts {pA}/{pB}/{nB}"
                    pair.market_a.close_time = now + timedelta(days=5)
                    pair.market_b.close_time = now + timedelta(days=15)
                    spec = compute_trade(pair, 1_000_000)
                    if spec is None:
                        continue
                    sized += 1
                    assert spec.kelly_fraction < 0.2, (pA, pB, nB, spec.kelly_fraction)
        assert sized > 0

    def test_no_live_rule_warning_fires(self):
        # Rebalancing on (as shipped) included
        assert live_settings().rebalance is True
        assert config.live_rule_warnings(live_settings()) == []

    def test_a_default_backtest_departs_from_the_live_rule(self, monkeypatch, caplog,
                                                            saved_live_defaults):
        # The shipped toggles saved as the live defaults: the primary follows k
        # and the per-trade cap but keeps band (0, 1) with the tiers on, so the
        # live rule is a grid cell, and the last line says so (no sizing note:
        # the saved k and per-trade cap are the run's own). The shipped defaults rebalance,
        # which no point of a backtest run does, so the line ends with that
        # note (backtester._live_rebalance_note, whose words its own tests pin).
        golden = _tb.TestPrepareEntriesGolden()
        golden._patch(monkeypatch)
        monkeypatch.setattr(backtester, "SPREAD_BAND_SWEEP_FLOORS", (0.0, 0.35))
        monkeypatch.setattr(backtester, "SPREAD_BAND_SWEEP_CEILINGS", (0.5, 1.0))
        with caplog.at_level(logging.INFO):
            res = backtester.run_backtest_sweep(
                MagicMock(), MagicMock(), golden._START, 10_000.0, sweep=False,
                band_sweep=True, tier_off_sweep=True)
        primary = res.primary
        assert (primary.k, primary.size_cap, primary.spread_band, primary.tier_floors) == (
            0.8, 1.0, (0.0, 1.0), True)
        assert (res.live_tier_floors, res.live_spread_band) == (False, (0.0, 0.5))
        assert (res.live_rebalance, res.live_min_price_move) == (True, None)
        note = backtester._live_rebalance_note(res)
        assert note.startswith("; the live defaults rebalance")
        # They price only each question's widest pair, and this run ranked every pair
        assert (res.live_pair_choice, res.rank_by) == ("widest", "expected")
        pairs = backtester._live_pair_choice_note(res)
        assert pairs == ("; the live defaults choose pairs by widest gap, where this run "
                         "ranked every pair by highest expected return")
        rule = config.describe_time_series_rule(False, (0.0, 0.5))
        lines = [r.getMessage() for r in caplog.records
                 if r.getMessage().startswith("Live time-series rule")]
        assert lines == [
            f"Live time-series rule (saved live defaults): {rule} — this run's primary "
            "scenario does not (tier floors on, band 0-1); its grid simulated the live rule "
            "as band 0-0.5 with the tier floors off, which the dashboard's filter bar shows"
            + pairs + note]

    def test_validate_re_checks_the_edge_after_the_fee(self, caplog):
        # At a 1.0 ceiling the fee cut is the one pre-submission edge check: a
        # book that moves a tick against this thin-edge spec (FoK caps 0.02 /
        # 0.98, where every cell loses) is dropped
        balance = 1_000_000
        pair = _ts._ts_candidate(gap_days=10, pA=0.01, pB=0.03, nB=0.97)
        sized_on = _ts._ts_orderbook_client(pA_fill=0.01, nB_fill=0.97, qty=5000, pB_ref=0.03)
        [enriched] = scanner.enrich_with_orderbook_prices(sized_on, [pair], balance)
        spec = compute_trade(enriched, balance)
        assert spec is not None and spec.x == 748
        n, fill_a, fill_b = spec.x, 0.02, 0.98
        assert n * (1 - fill_a - fill_b) - fee_leg_exact(n, fill_a) - fee_leg_exact(n, fill_b) < 0
        moved = _ts._ts_orderbook_client(pA_fill=0.02, nB_fill=0.98, qty=5000, pB_ref=0.03)
        with caplog.at_level(logging.INFO):
            assert scanner.validate_pair_price(moved, spec) is False
        assert "keeps an edge after the fee" in caplog.text
        # Control: the book it was sized on still passes
        assert scanner.validate_pair_price(sized_on, spec) is True


class TestPreToggleDefaults:
    """conftest's apply_pre_toggle_defaults moves config's toggle constants AND
    every by-value copy a package module binds, found by walking the imports so
    a new binder is caught."""

    _TOGGLES = frozenset({
        "TIME_SERIES_TIER_FLOORS", "TIME_SERIES_SPREAD_BAND",
        "TIME_SERIES_INTERVAL_PROB_DISCOUNT", "BUDGET_FRACTION",
        "TRADE_EXCLUDE_CATEGORIES", "TRADE_EXCLUDE_TAGS", "REBALANCE", "MIN_PRICE_MOVE",
        "REBALANCE_MIN_DAYS_TO_MATURITY", "REBALANCE_MIN_DAYS_SINCE_TRADE", "SELL_AT",
        "SELL_MIN_DAYS", "BUY_MIN_DAYS_TO_CLOSE", "CATEGORY_K", "MODEL", "PAIR_CHOICE",
        "K_BY_DAYS"})

    @classmethod
    def _by_value_binders(cls, directory: pathlib.Path) -> list[tuple[str, str, str]]:
        """(module, bound name, toggle) for every `from X import <toggle>` in
        directory's modules."""
        found = []
        for path in sorted(directory.glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.ImportFrom):
                    found += [(path.stem, alias.asname or alias.name, alias.name)
                              for alias in node.names if alias.name in cls._TOGGLES]
        return found

    def test_every_package_binder_reads_the_pre_flip_value(self, monkeypatch):
        binders = self._by_value_binders(pathlib.Path(config.__file__).parent)
        # Not vacuous: the three known binders are among them
        assert {("backtester", "BUDGET_FRACTION"),
                ("backtester", "TIME_SERIES_INTERVAL_PROB_DISCOUNT"),
                ("backtest", "TIME_SERIES_INTERVAL_PROB_DISCOUNT")} <= {
            (module, toggle) for module, _, toggle in binders}
        # config.py ships these at their pre-toggle values, so they are moved off
        # them first: the helper's own pins, not the shipped values, must read back
        monkeypatch.setattr(config, "BUY_MIN_DAYS_TO_CLOSE", 14)
        monkeypatch.setattr(config, "CATEGORY_K", make_k_table())
        monkeypatch.setattr(config, "MODEL", _pin())
        monkeypatch.setattr(config, "REBALANCE_MIN_DAYS_SINCE_TRADE", 2)
        monkeypatch.setattr(config, "PAIR_CHOICE", config.PAIR_CHOICE_EXPECTED)
        monkeypatch.setattr(config, "K_BY_DAYS", make_k_by_days())
        apply_pre_toggle_defaults(monkeypatch)
        assert live_settings() == LiveSettings(
            tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75, size_cap=0.20,
            exclude_categories=None, exclude_tags=None, rebalance=False,
            min_price_move=None, rebalance_min_days_to_maturity=None, rebalance_wait_days=7,
            sell_at=None, sell_min_days=None, buy_min_days_to_close=None, category_k=None,
            pair_choice="widest", k_by_days=None)
        for module, bound, toggle in binders:
            assert getattr(importlib.import_module(f"kalshi_betting.{module}"), bound) == (
                getattr(config, toggle)), (module, toggle)

    def test_no_test_module_binds_a_toggle_by_value(self):
        # A by-value import would freeze the shipped value past every patch
        assert self._by_value_binders(pathlib.Path(__file__).parent) == []


class TestScheduledRun:
    """ScheduledRun, a weekly moment: SCHEDULED_RUN is the backtest's entry
    checkpoint (and DailyRuns.on() builds one per live run). The backtest
    enters every trade at instant(d), so
    instant() must follow daylight-saving rules and date_problems() must flag
    every run date that is not one UTC moment on that same date."""

    def test_the_shipped_schedule_is_monday_0900_los_angeles(self):
        # A change to the backtest's entry time must fail a test, never pass silently
        assert SCHEDULED_RUN == ScheduledRun(0, 9, 0, "America/Los_Angeles")

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"weekday": 7},
            {"weekday": -1},
            {"hour": 24},
            {"minute": 60},
            {"weekday": True},
            {"hour": "9"},
            {"minute": 0.0},
            {"timezone": ""},
            {"timezone": None},
        ],
        ids=lambda kw: "-".join(f"{k}={v!r}" for k, v in kw.items()),
    )
    def test_a_bad_field_is_refused(self, kwargs):
        fields = {"weekday": 0, "hour": 9, "minute": 0, "timezone": "America/Los_Angeles"}
        fields.update(kwargs)
        with pytest.raises(ValueError, match=next(iter(kwargs))):
            ScheduledRun(**fields)

    def test_the_zone_is_resolved_only_on_use(self):
        run = ScheduledRun(0, 9, 0, "No/Such_Zone")  # constructing never looks it up
        with pytest.raises(ZoneInfoNotFoundError):
            run.zone()

    def test_frozen_and_compared_by_value(self):
        run = ScheduledRun(0, 9, 0, "America/Los_Angeles")
        with pytest.raises(dataclasses.FrozenInstanceError):
            run.hour = 10
        assert run == SCHEDULED_RUN
        assert hash(run) == hash(SCHEDULED_RUN)
        assert run != ScheduledRun(0, 9, 0, "UTC")

    def test_accessors(self):
        assert SCHEDULED_RUN.zone() == ZoneInfo("America/Los_Angeles")
        assert SCHEDULED_RUN.weekday_name() == "monday"
        assert SCHEDULED_RUN.at_time() == "09:00"
        assert SCHEDULED_RUN.label() == "Monday 09:00 America/Los_Angeles"
        assert SCHEDULED_RUN.cache_slug() == "mon0900-America-Los_Angeles"
        other = ScheduledRun(6, 7, 5, "Etc/GMT+8")
        assert other.weekday_name() == "sunday"
        assert other.at_time() == "07:05"
        assert other.label() == "Sunday 07:05 Etc/GMT+8"
        assert other.cache_slug() == "sun0705-Etc-GMT+8"

    def test_wall_time_is_the_zones_wall_clock(self):
        wall = SCHEDULED_RUN.wall_time(date(2026, 9, 21))
        assert wall.tzinfo == ZoneInfo("America/Los_Angeles")
        assert (wall.year, wall.month, wall.day, wall.hour, wall.minute) == (2026, 9, 21, 9, 0)

    @pytest.mark.parametrize(
        ("d", "utc_hour"),
        [
            (date(2026, 9, 21), 16),   # daylight time
            (date(2026, 10, 26), 16),  # the last Monday of daylight time
            (date(2026, 11, 2), 17),   # the first Monday of standard time
            (date(2027, 3, 8), 17),    # the last Monday of standard time
            (date(2027, 3, 15), 16),   # the first Monday of daylight time
            (date(2040, 7, 2), 16),    # zoneinfo keeps US daylight time past 2037
        ],
    )
    def test_instant_follows_daylight_saving(self, d, utc_hour):
        assert SCHEDULED_RUN.instant(d) == datetime(d.year, d.month, d.day, utc_hour, 0, tzinfo=UTC)

    def test_the_shipped_schedule_has_no_date_problems(self):
        assert SCHEDULED_RUN.date_problems(date(1990, 1, 1), date(2100, 12, 31)) == []

    def test_a_skipped_wall_time_is_flagged(self):
        # Sunday 02:30 does not exist in Los Angeles on the spring-forward day.
        problems = ScheduledRun(6, 2, 30, "America/Los_Angeles").date_problems(
            date(2026, 1, 1), date(2026, 12, 31))
        assert len(problems) == 1
        assert problems[0].startswith("2026-03-08: ") and "skipped" in problems[0]

    def test_a_repeated_wall_time_is_flagged(self):
        # Sunday 01:30 occurs twice in Los Angeles on the fall-back day.
        problems = ScheduledRun(6, 1, 30, "America/Los_Angeles").date_problems(
            date(2026, 1, 1), date(2026, 12, 31))
        assert len(problems) == 1
        assert problems[0].startswith("2026-11-01: ") and "repeated" in problems[0]

    @pytest.mark.parametrize(
        ("run", "d", "expected"),
        [
            # Spring forward: the clock jumps from 02:00 to 03:00.
            (ScheduledRun(6, 2, 30, "America/Los_Angeles"), date(2026, 3, 8), "skipped"),
            # Fall back: the clock repeats 01:00-02:00.
            (ScheduledRun(6, 1, 30, "America/Los_Angeles"), date(2026, 11, 1), "repeated"),
            # Either side of each change, and a wall time the change never reaches.
            (ScheduledRun(6, 2, 30, "America/Los_Angeles"), date(2026, 3, 1), None),
            (ScheduledRun(6, 1, 30, "America/Los_Angeles"), date(2026, 11, 8), None),
            (ScheduledRun(6, 9, 0, "America/Los_Angeles"), date(2026, 3, 8), None),
            # Southern hemisphere: Sydney springs forward in October, falls back in April.
            (ScheduledRun(6, 2, 30, "Australia/Sydney"), date(2026, 10, 4), "skipped"),
            (ScheduledRun(6, 2, 30, "Australia/Sydney"), date(2026, 4, 5), "repeated"),
        ],
        ids=["la-gap", "la-fold", "la-before-gap", "la-after-fold", "la-0900",
             "sydney-gap", "sydney-fold"],
    )
    def test_clock_change_names_a_skipped_or_repeated_wall_time(self, run, d, expected):
        assert run.clock_change(d) == expected

    @pytest.mark.parametrize(
        "run",
        [
            ScheduledRun(0, 20, 0, "America/Los_Angeles"),  # 03:00Z/04:00Z Tuesday
            ScheduledRun(0, 8, 0, "Asia/Tokyo"),            # 23:00Z Sunday
        ],
        ids=["los-angeles-20h", "tokyo-08h"],
    )
    def test_a_date_shift_is_flagged_on_every_run_date(self, run):
        problems = run.date_problems(date(2026, 9, 1), date(2026, 9, 30))
        assert [p[:10] for p in problems] == ["2026-09-07", "2026-09-14", "2026-09-21", "2026-09-28"]
        assert all("another date in UTC" in p for p in problems)

    def test_midnight_utc_on_the_same_date_passes(self):
        # Tokyo 09:00 is 00:00Z on the same calendar date.
        assert ScheduledRun(0, 9, 0, "Asia/Tokyo").date_problems(
            date(2026, 1, 1), date(2026, 12, 31)) == []

    def test_out_of_range_dates_are_listed_not_raised(self):
        # Tokyo 08:00 on year 1's first Monday is before datetime's range in UTC
        run = ScheduledRun(0, 8, 0, "Asia/Tokyo")
        first = run.date_problems(date(1, 1, 1), date(1, 1, 7))
        assert len(first) == 1 and "outside datetime's range" in first[0]
        last = run.date_problems(date(9999, 12, 20), date.max)
        assert [p[:10] for p in last] == ["9999-12-20", "9999-12-27"]
        assert SCHEDULED_RUN.date_problems(date(9999, 12, 20), date.max) == []
        # No Monday is left before date.max: an empty list, never an overflow
        assert SCHEDULED_RUN.date_problems(date(9999, 12, 28), date.max) == []
        assert SCHEDULED_RUN.date_problems(date.max, date.max) == []


class TestDailyRuns:
    """DailyRuns, when the scheduler starts a live run: every day at each of a
    few wall-clock times in one zone. on(d) hands each run on a date to
    ScheduledRun, so a run's UTC moment and clock changes have one definition."""

    def test_the_shipped_schedule_is_hourly_except_midnight(self):
        # A change to the live run times must fail a test, never pass silently
        assert SCHEDULER_RUN_TIMES == DailyRuns(
            tuple((hour, 0) for hour in range(1, 24)), "America/Los_Angeles")
        # 23 runs a day: 00:00, around Kalshi's nightly maintenance, is left out
        assert len(SCHEDULER_RUN_TIMES.times) == 23 and (0, 0) not in SCHEDULER_RUN_TIMES.times
        # The live runs keep the bot's own clock (the zone trade_day counts days in)
        assert SCHEDULER_RUN_TIMES.timezone == SCHEDULED_RUN.timezone

    def test_only_the_0200_run_is_skipped_and_only_in_spring(self):
        # Pacific clocks change at 02:00: in spring the clock jumps from 01:59 to
        # 03:00, so the 02:00 run time does not exist that day (the scheduler runs
        # it with the 03:00 one); in autumn 01:00 happens twice, which is not a skip
        changes = {d: {run.at_time(): run.clock_change(d) for run in SCHEDULER_RUN_TIMES.on(d)
                       if run.clock_change(d)}
                   for d in (date(2026, 3, 8), date(2026, 11, 1),
                             date(2027, 3, 14), date(2027, 11, 7))}
        assert changes == {
            date(2026, 3, 8): {"02:00": "skipped"},
            date(2026, 11, 1): {"01:00": "repeated"},
            date(2027, 3, 14): {"02:00": "skipped"},
            date(2027, 11, 7): {"01:00": "repeated"},
        }

    @pytest.mark.parametrize(
        "times",
        [
            (),
            [(7, 0)],
            ((7,),),
            ((7, 0, 0),),
            ((24, 0),),
            ((-1, 0),),
            ((7, 60),),
            ((True, 0),),
            (("7", 0),),
            ((7, 0.0),),
            ((21, 0), (7, 0)),
            ((7, 0), (7, 0)),
        ],
        ids=["empty", "a-list", "no-minute", "three-fields", "hour-24", "hour-negative",
             "minute-60", "a-bool", "a-string", "a-float", "out-of-order", "twice"],
    )
    def test_bad_times_are_refused(self, times):
        with pytest.raises(ValueError, match="DailyRuns.times"):
            DailyRuns(times, "America/Los_Angeles")

    @pytest.mark.parametrize("zone", ["", None, 7])
    def test_a_bad_zone_name_is_refused(self, zone):
        with pytest.raises(ValueError, match="DailyRuns.timezone"):
            DailyRuns(((7, 0),), zone)

    def test_the_zone_is_resolved_only_on_use(self):
        runs = DailyRuns(((7, 0),), "No/Such_Zone")  # constructing never looks it up
        with pytest.raises(ZoneInfoNotFoundError):
            runs.zone()

    def test_frozen_and_compared_by_value(self):
        runs = DailyRuns(tuple((hour, 0) for hour in range(1, 24)), "America/Los_Angeles")
        with pytest.raises(dataclasses.FrozenInstanceError):
            runs.times = ((8, 0),)
        assert runs == SCHEDULER_RUN_TIMES
        assert hash(runs) == hash(SCHEDULER_RUN_TIMES)
        assert runs != DailyRuns(((7, 0), (21, 0)), "UTC")

    def test_accessors(self):
        assert SCHEDULER_RUN_TIMES.zone() == ZoneInfo("America/Los_Angeles")
        twice = DailyRuns(((7, 0), (21, 0)), "America/Los_Angeles")
        assert twice.at_times() == ("07:00", "21:00")
        assert twice.times_label() == "07:00 and 21:00"
        assert twice.label() == "every day at 07:00 and 21:00 America/Los_Angeles"
        assert SCHEDULER_RUN_TIMES.at_times()[:2] == ("01:00", "02:00")
        assert SCHEDULER_RUN_TIMES.at_times()[-1] == "23:00"
        one = DailyRuns(((9, 5),), "UTC")
        assert one.times_label() == "09:05" and one.label() == "every day at 09:05 UTC"
        three = DailyRuns(((0, 0), (12, 30), (23, 59)), "Etc/GMT+8")
        assert three.times_label() == "00:00, 12:30 and 23:59"

    def test_on_gives_each_run_of_the_day_as_a_scheduled_run(self):
        # Tuesday 2026-11-10
        assert SCHEDULER_RUN_TIMES.on(date(2026, 11, 10)) == tuple(
            ScheduledRun(1, hour, 0, "America/Los_Angeles") for hour in range(1, 24))

    def test_a_runs_utc_moment_follows_daylight_time(self):
        # 07:00 Pacific is 14:00 UTC under daylight time and 15:00 under standard
        # time; 21:00 Pacific falls on the next UTC date
        twice = DailyRuns(((7, 0), (21, 0)), "America/Los_Angeles")
        summer = [run.instant(date(2026, 7, 1)) for run in twice.on(date(2026, 7, 1))]
        winter = [run.instant(date(2026, 12, 1)) for run in twice.on(date(2026, 12, 1))]
        assert summer == [datetime(2026, 7, 1, 14, 0, tzinfo=UTC),
                          datetime(2026, 7, 2, 4, 0, tzinfo=UTC)]
        assert winter == [datetime(2026, 12, 1, 15, 0, tzinfo=UTC),
                          datetime(2026, 12, 2, 5, 0, tzinfo=UTC)]


class TestLiveSettingsOrigin:
    """LiveSettings.origin says where the toggles' defaults came from; it is
    one printable line and is never compared."""

    def test_it_defaults_to_config_py(self):
        assert config.LIVE_DEFAULTS_FROM_CONFIG == "config.py"
        assert _settings().origin == config.LIVE_DEFAULTS_FROM_CONFIG
        assert live_settings().origin == config.LIVE_DEFAULTS_FROM_CONFIG

    @pytest.mark.parametrize("bad", [
        None, 7, b"config.py", "", "   ",
        "two\nlines", "a\ttab", "zero\u200bwidth", "\u202edirection",
    ])
    def test_a_blank_multi_line_or_non_printable_origin_is_refused(self, bad):
        with pytest.raises(ValueError, match="origin"):
            LiveSettings(tier_floors=True, spread_band=(0.0, 1.0), interval_discount=0.75,
                         size_cap=0.2, origin=bad)
        with pytest.raises(ValueError, match="origin"):
            dataclasses.replace(_settings(), origin=bad)

    def test_equal_toggles_are_equal_and_hash_alike_across_origins(self):
        a = _settings()
        b = dataclasses.replace(a, origin=_SAVED_ORIGIN)
        assert a.origin != b.origin
        assert a == b and hash(a) == hash(b) and len({a, b}) == 1
        # ... while any toggle still tells two apart
        assert a != dataclasses.replace(b, size_cap=0.35)

    def test_replace_keeps_it(self):
        s = dataclasses.replace(_settings(), origin=_SAVED_ORIGIN)
        assert dataclasses.replace(s, size_cap=0.35).origin == _SAVED_ORIGIN
        assert dataclasses.replace(s, exclude_categories=("Sports",)).origin == _SAVED_ORIGIN

    def test_only_the_origin_is_no_toggle(self):
        # The one field equality leaves out: LIVE_TOGGLE_FIELDS is every other one
        assert [f.name for f in dataclasses.fields(LiveSettings) if not f.compare] == ["origin"]

    def test_the_toggle_fields_are_the_seventeen(self):
        assert config.LIVE_TOGGLE_FIELDS == (
            "tier_floors", "spread_band", "interval_discount", "size_cap",
            "exclude_categories", "exclude_tags", "rebalance", "min_price_move",
            "rebalance_min_days_to_maturity", "rebalance_wait_days", "sell_at",
            "sell_min_days", "buy_min_days_to_close", "category_k", "model", "pair_choice",
            "k_by_days")
        assert len(config.LIVE_TOGGLE_FIELDS) == 17
        # The eleven a saved file may leave out, in field order, at the end
        assert config._OPTIONAL_TOGGLES == ("rebalance", "min_price_move",
                                            "rebalance_min_days_to_maturity",
                                            "rebalance_wait_days", "sell_at",
                                            "sell_min_days", "buy_min_days_to_close",
                                            "category_k", "model", "pair_choice",
                                            "k_by_days")
        assert config._TOGGLE_DEFAULTS == {
            "rebalance": False, "min_price_move": None,
            "rebalance_min_days_to_maturity": None, "rebalance_wait_days": 7,
            "sell_at": None, "sell_min_days": None, "buy_min_days_to_close": None,
            "category_k": None, "model": None, "pair_choice": "widest", "k_by_days": None}
        # Two of them a file that leaves them out reads as something other
        # than off: "Skip if closing within" and the wait after a trade read
        # as 7 days there
        assert config._UNSAVED_TOGGLE_VALUES == {"buy_min_days_to_close": 7,
                                                 "rebalance_wait_days": 7}
        assert config.BUY_MIN_DAYS_TO_CLOSE_DEFAULT == 7
        assert config.REBALANCE_WAIT_DAYS_DEFAULT == 7
        assert config.REBALANCE_WAIT_DAYS_CHOICES == (1, 2, 3, 7)
        assert set(config._UNSAVED_TOGGLE_VALUES) <= set(config._OPTIONAL_TOGGLES)
        # The settings an older version saved in their place (or, for the
        # same-title cap, beside them, which nothing replaced), refused when read
        assert config._RETIRED_TOGGLES == ("add_to_held_pairs", "trim_to_kelly",
                                           "trim_min_rise", "categories", "tags",
                                           "same_title_size_cap")
        # Each retirement names what replaced it, or None; the Rebalance one first
        assert config._RETIREMENTS == (
            (("add_to_held_pairs", "trim_to_kelly", "trim_min_rise"),
             "rebalance and min_price_move"),
            (("categories",), "exclude_categories"),
            (("tags",), "exclude_tags"),
            (("same_title_size_cap",), None),
        )
        assert [name for names, _ in config._RETIREMENTS for name in names] == list(
            config._RETIRED_TOGGLES)
        assert [f.name for f in dataclasses.fields(LiveSettings)] == [
            *config.LIVE_TOGGLE_FIELDS, "origin"]

    def test_every_toggle_count_the_package_states_is_the_number_of_toggles(self):
        # Wherever a module's comments, docstrings or messages count the toggles
        # ("the eleven toggles", "eleven live toggles", "eleven toggle names"),
        # the count is the number of toggle fields or the number a saved file
        # must hold. Comment lines are joined first, so a split count is found
        names = ("one two three four five six seven eight nine ten eleven twelve "
                 "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty").split()
        total = len(config.LIVE_TOGGLE_FIELDS)
        required = total - len(config._OPTIONAL_TOGGLES)
        allowed = {names[total - 1], names[required - 1]}
        # Counts below the required number ("these two toggles") name a few
        # toggles, not all of them, and are left alone
        counted = re.compile(r"\b(" + "|".join(names[required - 1:])
                             + r")[\s-]+(?:live\s+)?toggles?\b", re.IGNORECASE)
        stated: dict[str, set[str]] = {}
        for path in sorted(pathlib.Path(config.__file__).parent.glob("*.py")):
            source = re.sub(r"\n[ \t]*#[ \t]*", " ", path.read_text(encoding="utf-8"))
            for match in counted.finditer(source):
                stated.setdefault(match.group(1).lower(), set()).add(path.name)
        # The scan finds the counts config.py and defaults_server.py state
        assert {"config.py", "defaults_server.py"} <= stated.get(names[total - 1], set())
        assert set(stated) <= allowed, {
            word: sorted(files) for word, files in stated.items() if word not in allowed}


class _FrozenDatetime(datetime):
    """datetime whose now() is fixed at 2026-09-27 21:05:13 UTC; tests put it
    in place of config.datetime, so a save stamps a known time."""

    @classmethod
    def now(cls, tz=None):
        """
        Return the fixed instant, in UTC.

        Args:
            tz: Ignored; the instant is always UTC.

        Returns:
            datetime: 2026-09-27 21:05:13 UTC.
        """
        return datetime(2026, 9, 27, 21, 5, 13, tzinfo=UTC)


def _valid_record(**changes) -> dict:
    """
    Build a saved-defaults record the reader accepts, then apply changes.

    Its toggles are LIVE_DEFAULTS_SEED's, saved at 2026-09-27T21:05:13Z with
    no source note and the optional toggles left out (the six-toggle shape
    of a file saved before "Skip if closing within" existed, whose missing
    key reads as 7 days), so it reads as _SEED_REBALANCE_OFF.

    Args:
        **changes: Top-level keys to replace; a value of _DROP removes the key.

    Returns:
        dict: The record, ready for json.dumps.
    """
    record = {
        "format": config.LIVE_DEFAULTS_FORMAT,
        "saved_at": "2026-09-27T21:05:13Z",
        "source": "",
        "settings": {
            "tier_floors": False, "spread_band": [0.0, 0.5], "interval_discount": 0.8,
            "size_cap": 0.1, "exclude_categories": None, "exclude_tags": None,
        },
    }
    for key, value in changes.items():
        if value is _DROP:
            del record[key]
        else:
            record[key] = value
    return record


def _with_toggles(**changes) -> dict:
    """
    Build _valid_record() with toggles in its "settings" block changed.

    Args:
        **changes: Toggles to replace; a value of _DROP removes the toggle.

    Returns:
        dict: The record, ready for json.dumps.
    """
    record = _valid_record()
    for key, value in changes.items():
        if value is _DROP:
            del record["settings"][key]
        else:
            record["settings"][key] = value
    return record


def _older_toggles(**changes) -> dict:
    """
    Build _with_toggles() as an older version saved it: with a same-title cap.

    Every older version required same_title_size_cap (an extra per-trade cap
    on same-title pairs, which this version no longer has), so every file one
    of them saved holds one beside its other settings: here 20%, on the 5%
    grid those versions required. A file this version saves holds none
    (_valid_record), and a file holding another retired setting without the
    cap has no reading (TestSameTitleCapRetirement).

    Args:
        **changes: Toggles to replace; a value of _DROP removes the toggle,
            the cap included.

    Returns:
        dict: The record, ready for json.dumps.
    """
    return _with_toggles(**{"same_title_size_cap": 0.2, **changes})


# Marks a key _valid_record, _with_toggles or _older_toggles should remove
_DROP = object()

# LIVE_DEFAULTS_SEED with rebalancing off (no selling either, and "Skip if
# closing within" at the seed's 7 days): what _valid_record's six-toggle file
# reads as
_SEED_REBALANCE_OFF = dataclasses.replace(config.LIVE_DEFAULTS_SEED, rebalance=False)

# A six-toggle file, with the seed's note, saved at _FrozenDatetime's instant
# before "Skip if closing within" existed: the six required toggles alone,
# every optional one left out, so it reads as _SEED_REBALANCE_OFF (the
# missing skip-if-closing key as 7 days)
_SIX_TOGGLE_BYTES = (
    b'{\n'
    b'  "format": "live-defaults-v1",\n'
    b'  "saved_at": "2026-09-27T21:05:13Z",\n'
    b'  "source": "seed values (config.LIVE_DEFAULTS_SEED)",\n'
    b'  "settings": {\n'
    b'    "tier_floors": false,\n'
    b'    "spread_band": [0.0, 0.5],\n'
    b'    "interval_discount": 0.8,\n'
    b'    "size_cap": 0.1,\n'
    b'    "exclude_categories": null,\n'
    b'    "exclude_tags": null\n'
    b'  }\n'
    b'}\n')

# The exact bytes a save of _SEED_REBALANCE_OFF writes, with the seed's note, at
# _FrozenDatetime's instant: the optional toggles off are left out, but for
# "Skip if closing within", which is always written (here the seed's 7 days)
_SEED_REBALANCE_OFF_BYTES = _SIX_TOGGLE_BYTES.replace(
    b'    "exclude_tags": null\n',
    b'    "exclude_tags": null,\n    "rebalance_wait_days": 7,\n    "buy_min_days_to_close": 7\n')


def _text(record) -> bytes:
    """
    Render a record as the bytes of a saved-defaults file.

    Args:
        record: Any JSON value; json.dumps writes NaN and Infinity as the bare
            words the reader must refuse.

    Returns:
        bytes: The UTF-8 text.
    """
    return json.dumps(record).encode("utf-8")


def _only(directory: pathlib.Path) -> list[str]:
    """
    List what a save left behind in a directory.

    Args:
        directory (pathlib.Path): The directory to list.

    Returns:
        list[str]: The names of its entries, sorted.
    """
    return sorted(p.name for p in directory.iterdir())


class TestSavedLiveDefaults:
    """read_saved_live_defaults and save_live_defaults: the saved live defaults
    file, written atomically, read strictly, refused whole on any flaw. Each
    test writes to its own path (conftest's _isolate_live_defaults)."""

    _SETTINGS = LiveSettings(
        tier_floors=True, spread_band=(0.1, 0.6), interval_discount=0.6, size_cap=0.35,
        exclude_categories=("Sports",), exclude_tags=("Basketball",))

    def test_the_path_is_this_test_s_own(self, tmp_path):
        # conftest's per-test redirect, never the repo's own file
        assert config.LIVE_DEFAULTS_FILE == tmp_path / "live_defaults.json"

    def test_conftest_saves_config_py_s_toggles(self, saved_live_defaults, tmp_path):
        # tests/conftest.py's saved_live_defaults fixture: config.py's toggles,
        # saved into this test's own path, with no source note
        assert config.LIVE_DEFAULTS_FILE == tmp_path / "live_defaults.json"
        saved = config.read_saved_live_defaults()
        assert saved == config.live_settings()
        assert saved.origin.startswith("live_defaults.json, saved ")
        assert " from " not in saved.origin

    def test_a_missing_file_reads_none(self):
        assert not config.LIVE_DEFAULTS_FILE.exists()
        assert config.read_saved_live_defaults() is None

    def test_a_save_round_trips_every_toggle(self):
        # A Category · Tag filter (the dashboard's "Sports · Basketball")
        saved = config.save_live_defaults(self._SETTINGS, source="a note")
        assert saved == self._SETTINGS
        for name in config.LIVE_TOGGLE_FIELDS:
            assert getattr(saved, name) == getattr(self._SETTINGS, name), name
        again = config.read_saved_live_defaults()
        assert again == self._SETTINGS and again.origin == saved.origin
        text = config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8")
        assert '"exclude_categories": ["Sports"],' in text and '"exclude_tags": ["Basketball"],\n' in text
        # "Skip if closing within" off is written as null, last
        assert text.endswith('"buy_min_days_to_close": null\n  }\n}\n')
        # No same-title cap is written: the file holds the toggles' names only
        assert "same_title_size_cap" not in text

    def test_the_written_text_is_pinned(self, monkeypatch):
        # With rebalancing off, its key is left out, byte for byte, and
        # "Skip if closing within" is written last
        monkeypatch.setattr(config, "datetime", _FrozenDatetime)
        config.save_live_defaults(_SEED_REBALANCE_OFF, source=config.LIVE_DEFAULTS_SEED_SOURCE)
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == _SEED_REBALANCE_OFF_BYTES

    def test_an_on_save_writes_the_key_after_the_filters(self, monkeypatch):
        # The seed (rebalancing on, no minimum) writes the toggle, after the
        # six required ones and before "Skip if closing within"
        monkeypatch.setattr(config, "datetime", _FrozenDatetime)
        config.save_live_defaults(config.LIVE_DEFAULTS_SEED,
                                  source=config.LIVE_DEFAULTS_SEED_SOURCE)
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == _SIX_TOGGLE_BYTES.replace(
            b'    "exclude_tags": null\n',
            b'    "exclude_tags": null,\n    "rebalance": true,\n'
            b'    "rebalance_wait_days": 7,\n    "buy_min_days_to_close": 7\n')
        assert config.read_saved_live_defaults() == config.LIVE_DEFAULTS_SEED

    def test_selling_off_leaves_both_sell_keys_out(self, monkeypatch):
        # sell_at and sell_min_days at their defaults are not in the file at
        # all, whether rebalancing is off or on, so every other toggle's line
        # is as it would be without them; "Skip if closing within" comes last
        monkeypatch.setattr(config, "datetime", _FrozenDatetime)
        for settings in (_SEED_REBALANCE_OFF, config.LIVE_DEFAULTS_SEED):
            config.save_live_defaults(settings, source=config.LIVE_DEFAULTS_SEED_SOURCE)
            text = config.LIVE_DEFAULTS_FILE.read_text()
            assert "sell_at" not in text and "sell_min_days" not in text
        assert config.LIVE_DEFAULTS_FILE.read_bytes().endswith(
            b'    "exclude_tags": null,\n    "rebalance": true,\n'
            b'    "rebalance_wait_days": 7,\n    "buy_min_days_to_close": 7\n  }\n}\n')

    def test_a_selling_save_writes_its_keys_last_in_field_order(self, monkeypatch):
        monkeypatch.setattr(config, "datetime", _FrozenDatetime)
        # A level and a minimum, after rebalancing and before "Skip if closing within"
        both = dataclasses.replace(config.LIVE_DEFAULTS_SEED, sell_at=0.85, sell_min_days=3)
        config.save_live_defaults(both, source=config.LIVE_DEFAULTS_SEED_SOURCE)
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == _SIX_TOGGLE_BYTES.replace(
            b'    "exclude_tags": null\n',
            b'    "exclude_tags": null,\n    "rebalance": true,\n'
            b'    "rebalance_wait_days": 7,\n    "sell_at": 0.85,\n    "sell_min_days": 3,\n'
            b'    "buy_min_days_to_close": 7\n')
        assert config.read_saved_live_defaults() == both
        # A level alone leaves the minimum out; rebalancing off leaves its key out too
        level = dataclasses.replace(_SEED_REBALANCE_OFF, sell_at=0.5)
        config.save_live_defaults(level, source=config.LIVE_DEFAULTS_SEED_SOURCE)
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == _SIX_TOGGLE_BYTES.replace(
            b'    "exclude_tags": null\n',
            b'    "exclude_tags": null,\n    "rebalance_wait_days": 7,\n'
            b'    "sell_at": 0.5,\n    "buy_min_days_to_close": 7\n')
        assert config.read_saved_live_defaults() == level
        # Every level of the grid round-trips as the same float
        for percent in range(1, 101):
            wanted = dataclasses.replace(_SEED_REBALANCE_OFF, sell_at=percent / 100,
                                         sell_min_days=percent)
            assert config.save_live_defaults(wanted, source="") == wanted
            assert config.read_saved_live_defaults().sell_at == percent / 100

    def test_a_save_round_trips_the_sell_settings(self):
        settings = dataclasses.replace(self._SETTINGS, sell_at=0.9, sell_min_days=14)
        saved = config.save_live_defaults(settings, source="a note")
        assert saved == settings
        assert (saved.sell_at, saved.sell_min_days) == (0.9, 14)
        assert config.read_saved_live_defaults() == settings

    def test_rebalancing_off_leaves_both_rebalance_keys_out(self, monkeypatch):
        # Both rebalance settings at their defaults are left out of the file:
        # with selling off too it is the six-toggle file plus the two lines
        # that are always written, the wait after a trade and "Skip if closing
        # within" (7 days here, or null for off)
        monkeypatch.setattr(config, "datetime", _FrozenDatetime)
        assert (_SEED_REBALANCE_OFF.rebalance, _SEED_REBALANCE_OFF.min_price_move) == (
            False, None)
        config.save_live_defaults(_SEED_REBALANCE_OFF, source=config.LIVE_DEFAULTS_SEED_SOURCE)
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == _SEED_REBALANCE_OFF_BYTES
        config.save_live_defaults(
            dataclasses.replace(_SEED_REBALANCE_OFF, buy_min_days_to_close=None),
            source=config.LIVE_DEFAULTS_SEED_SOURCE)
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == _SIX_TOGGLE_BYTES.replace(
            b'    "exclude_tags": null\n',
            b'    "exclude_tags": null,\n    "rebalance_wait_days": 7,\n'
            b'    "buy_min_days_to_close": null\n')
        for settings in (_SEED_REBALANCE_OFF,
                         dataclasses.replace(_SEED_REBALANCE_OFF, sell_at=0.85,
                                             sell_min_days=3)):
            config.save_live_defaults(settings, source=config.LIVE_DEFAULTS_SEED_SOURCE)
            text = config.LIVE_DEFAULTS_FILE.read_bytes()
            # The wait after a trade is always written; the other rebalance keys are not
            assert b'"rebalance"' not in text and b"min_price_move" not in text
            assert b"rebalance_min_days_to_maturity" not in text
            assert b'"rebalance_wait_days": 7' in text
        assert config.LIVE_DEFAULTS_FILE.read_bytes().endswith(
            b'    "rebalance_wait_days": 7,\n    "sell_at": 0.85,\n    "sell_min_days": 3,\n'
            b'    "buy_min_days_to_close": 7\n  }\n}\n')

    def test_a_rebalancing_save_writes_its_keys_in_field_order(self, monkeypatch):
        monkeypatch.setattr(config, "datetime", _FrozenDatetime)
        # With a minimum and both sell keys: rebalance, then its minimum, then
        # the sell level and its minimum of days
        everything = dataclasses.replace(config.LIVE_DEFAULTS_SEED, min_price_move=0.10,
                                         sell_at=0.85, sell_min_days=3)
        config.save_live_defaults(everything, source=config.LIVE_DEFAULTS_SEED_SOURCE)
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == _SIX_TOGGLE_BYTES.replace(
            b'    "exclude_tags": null\n',
            b'    "exclude_tags": null,\n    "rebalance": true,\n    "min_price_move": 0.1,\n'
            b'    "rebalance_wait_days": 7,\n    "sell_at": 0.85,\n    "sell_min_days": 3,\n'
            b'    "buy_min_days_to_close": 7\n')
        assert config.read_saved_live_defaults() == everything
        # Every 5c step round-trips as the same float
        for cents in range(5, 101, 5):
            wanted = dataclasses.replace(config.LIVE_DEFAULTS_SEED, min_price_move=cents / 100)
            assert config.save_live_defaults(wanted, source="") == wanted
            assert config.read_saved_live_defaults().min_price_move == cents / 100

    def test_maturity_leaves_the_days_to_maturity_out(self, monkeypatch):
        # The days to maturity at "maturity" (None) are left out of the file, so
        # every other toggle's line is as it would be without the setting
        monkeypatch.setattr(config, "datetime", _FrozenDatetime)
        for settings in (_SEED_REBALANCE_OFF, config.LIVE_DEFAULTS_SEED):
            assert settings.rebalance_min_days_to_maturity is None
            config.save_live_defaults(settings, source=config.LIVE_DEFAULTS_SEED_SOURCE)
            assert b"rebalance_min_days_to_maturity" not in config.LIVE_DEFAULTS_FILE.read_bytes()
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == _SIX_TOGGLE_BYTES.replace(
            b'    "exclude_tags": null\n',
            b'    "exclude_tags": null,\n    "rebalance": true,\n'
            b'    "rebalance_wait_days": 7,\n    "buy_min_days_to_close": 7\n')
        # A 0 given in is stored as None, so it is left out too
        zero = dataclasses.replace(config.LIVE_DEFAULTS_SEED, rebalance_min_days_to_maturity=0)
        config.save_live_defaults(zero, source=config.LIVE_DEFAULTS_SEED_SOURCE)
        assert b"rebalance_min_days_to_maturity" not in config.LIVE_DEFAULTS_FILE.read_bytes()

    def test_a_save_writes_the_days_to_maturity_after_the_minimum_move(self, monkeypatch):
        monkeypatch.setattr(config, "datetime", _FrozenDatetime)
        # Rebalancing, its minimum move, its days to maturity, then the sell keys
        everything = dataclasses.replace(
            config.LIVE_DEFAULTS_SEED, min_price_move=0.10, rebalance_min_days_to_maturity=7,
            sell_at=0.85, sell_min_days=3)
        config.save_live_defaults(everything, source=config.LIVE_DEFAULTS_SEED_SOURCE)
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == _SIX_TOGGLE_BYTES.replace(
            b'    "exclude_tags": null\n',
            b'    "exclude_tags": null,\n    "rebalance": true,\n    "min_price_move": 0.1,\n'
            b'    "rebalance_min_days_to_maturity": 7,\n'
            b'    "rebalance_wait_days": 7,\n    "sell_at": 0.85,\n    "sell_min_days": 3,\n'
            b'    "buy_min_days_to_close": 7\n')
        assert config.read_saved_live_defaults() == everything
        # Alone, it follows rebalance directly
        one = dataclasses.replace(config.LIVE_DEFAULTS_SEED, rebalance_min_days_to_maturity=1)
        config.save_live_defaults(one, source=config.LIVE_DEFAULTS_SEED_SOURCE)
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == _SIX_TOGGLE_BYTES.replace(
            b'    "exclude_tags": null\n',
            b'    "exclude_tags": null,\n    "rebalance": true,\n'
            b'    "rebalance_min_days_to_maturity": 1,\n'
            b'    "rebalance_wait_days": 7,\n    "buy_min_days_to_close": 7\n')
        assert config.read_saved_live_defaults() == one

    @pytest.mark.parametrize("days", [1, 7])
    def test_a_save_round_trips_the_days_to_maturity(self, days):
        settings = dataclasses.replace(self._SETTINGS, rebalance=True,
                                       rebalance_min_days_to_maturity=days)
        saved = config.save_live_defaults(settings, source="a note")
        assert saved == settings and saved.rebalance_min_days_to_maturity == days
        again = config.read_saved_live_defaults()
        assert again == settings and type(again.rebalance_min_days_to_maturity) is int

    def test_a_save_round_trips_the_rebalance_settings(self):
        settings = dataclasses.replace(self._SETTINGS, rebalance=True, min_price_move=0.25)
        saved = config.save_live_defaults(settings, source="a note")
        assert saved == settings
        assert (saved.rebalance, saved.min_price_move) == (True, 0.25)
        assert config.read_saved_live_defaults() == settings

    @pytest.mark.parametrize("settings", [
        _SEED_REBALANCE_OFF, config.LIVE_DEFAULTS_SEED,
        dataclasses.replace(config.LIVE_DEFAULTS_SEED, min_price_move=0.10, sell_at=0.85,
                            sell_min_days=3),
    ])
    def test_the_writer_never_writes_a_retired_key(self, settings):
        # Only the toggles' names reach the file, so a save always
        # writes a file every live run reads
        config.save_live_defaults(settings, source="")
        record = json.loads(config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8"))
        assert set(record["settings"]) <= set(config.LIVE_TOGGLE_FIELDS)
        assert not set(record["settings"]) & set(config._RETIRED_TOGGLES)

    def test_a_minimum_with_rebalancing_off_is_never_written(self):
        # LiveSettings and the saved file's parser both refuse a minimum with
        # rebalancing off, and the file on disk is left as it was
        config.save_live_defaults(config.LIVE_DEFAULTS_SEED, source="")
        before = config.LIVE_DEFAULTS_FILE.read_bytes()
        with pytest.raises(ValueError, match="min_price_move needs rebalance on"):
            dataclasses.replace(_SEED_REBALANCE_OFF, min_price_move=0.10)
        with pytest.raises(ValueError, match="min_price_move needs rebalance on"):
            config._settings_from_bytes(_text(_with_toggles(min_price_move=0.10)))
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == before

    def test_a_six_toggle_file_reads_with_rebalancing_off(self):
        # A file that leaves rebalance out reads as the same settings,
        # rebalancing off with no minimum (nobody confirmed a value for it),
        # whatever config.py or the seed ship
        config.LIVE_DEFAULTS_FILE.write_bytes(_SIX_TOGGLE_BYTES)
        saved = config.read_saved_live_defaults()
        assert saved == _SEED_REBALANCE_OFF and saved.rebalance is False
        assert saved.min_price_move is None
        # ... and it reads selling off, the same way, but "Skip if closing
        # within" as 7 days, the one optional toggle a missing key does not
        # read as off
        assert saved.sell_at is None and saved.sell_min_days is None
        assert saved.buy_min_days_to_close == 7
        assert config.REBALANCE is True
        assert config.LIVE_DEFAULTS_SEED.rebalance is True
        assert saved.origin == ("live_defaults.json, saved 2026-09-27T21:05:13Z from "
                                "seed values (config.LIVE_DEFAULTS_SEED)")

    @pytest.mark.parametrize("value", [False, True])
    def test_a_file_naming_the_toggle_reads_it(self, value):
        # Written either way by hand, the toggle reads as written
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(_with_toggles(rebalance=value)))
        assert config.read_saved_live_defaults() == dataclasses.replace(
            _SEED_REBALANCE_OFF, rebalance=value)

    def test_a_file_that_leaves_selling_out_reads_it_off(self):
        # Neither key is there (a file saved before they existed), so nobody
        # confirmed a value: never selling, whatever config.py ships
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(_with_toggles(rebalance=True)))
        saved = config.read_saved_live_defaults()
        assert saved.sell_at is None and saved.sell_min_days is None
        assert config.SELL_AT is None and config.LIVE_DEFAULTS_SEED.sell_at is None

    def test_a_file_that_leaves_rebalancing_out_reads_it_off(self):
        # Neither key is in the file, so nobody chose to rebalance: it reads
        # as off, whatever config.py ships
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(_with_toggles(sell_at=0.85,
                                                                  sell_min_days=3)))
        saved = config.read_saved_live_defaults()
        assert saved.rebalance is False and saved.min_price_move is None
        assert saved == dataclasses.replace(_SEED_REBALANCE_OFF, sell_at=0.85,
                                            sell_min_days=3)

    @pytest.mark.parametrize("changes, expected", [
        ({"rebalance": False}, {}),
        ({"rebalance": True}, {"rebalance": True}),
        ({"rebalance": True, "min_price_move": 0.1},
         {"rebalance": True, "min_price_move": 0.10}),
        ({"rebalance": True, "min_price_move": 0.25},
         {"rebalance": True, "min_price_move": 0.25}),
        # A whole dollar written as the JSON integer 1
        ({"rebalance": True, "min_price_move": 1},
         {"rebalance": True, "min_price_move": 1.0}),
        # Written as null by hand, the minimum reads as none, on or off
        ({"rebalance": True, "min_price_move": None}, {"rebalance": True}),
        ({"rebalance": False, "min_price_move": None}, {}),
        ({"min_price_move": None}, {}),
    ])
    def test_a_file_naming_the_rebalance_settings_reads_them(self, changes, expected):
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(_with_toggles(**changes)))
        saved = config.read_saved_live_defaults()
        assert saved == dataclasses.replace(_SEED_REBALANCE_OFF, **expected)
        assert type(saved.rebalance) is bool
        assert saved.min_price_move is None or type(saved.min_price_move) is float

    @pytest.mark.parametrize("changes, expected", [
        ({"rebalance": True, "rebalance_min_days_to_maturity": 1},
         {"rebalance": True, "rebalance_min_days_to_maturity": 1}),
        ({"rebalance": True, "rebalance_min_days_to_maturity": 7},
         {"rebalance": True, "rebalance_min_days_to_maturity": 7}),
        ({"rebalance": True, "min_price_move": 0.1, "rebalance_min_days_to_maturity": 7},
         {"rebalance": True, "min_price_move": 0.1, "rebalance_min_days_to_maturity": 7}),
        # Written as 0 or null by hand, it reads "maturity" (none), on or off
        ({"rebalance": True, "rebalance_min_days_to_maturity": 0}, {"rebalance": True}),
        ({"rebalance": True, "rebalance_min_days_to_maturity": None}, {"rebalance": True}),
        ({"rebalance": False, "rebalance_min_days_to_maturity": None}, {}),
        ({"rebalance": False, "rebalance_min_days_to_maturity": 0}, {}),
        ({"rebalance_min_days_to_maturity": None}, {}),
    ])
    def test_a_file_naming_the_days_to_maturity_reads_them(self, changes, expected):
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(_with_toggles(**changes)))
        saved = config.read_saved_live_defaults()
        assert saved == dataclasses.replace(_SEED_REBALANCE_OFF, **expected)
        assert (saved.rebalance_min_days_to_maturity is None
                or type(saved.rebalance_min_days_to_maturity) is int)

    def test_a_file_that_leaves_the_days_out_reads_maturity(self):
        # Nobody chose a limit, so a run rebalances however near maturity a
        # position is, with rebalancing on or off
        for rebalance in (False, True):
            config.LIVE_DEFAULTS_FILE.write_bytes(_text(_with_toggles(rebalance=rebalance)))
            assert config.read_saved_live_defaults().rebalance_min_days_to_maturity is None
        assert config.REBALANCE_MIN_DAYS_TO_MATURITY is None
        assert config.LIVE_DEFAULTS_SEED.rebalance_min_days_to_maturity is None

    @pytest.mark.parametrize("changes, expected", [
        ({"sell_at": 0.85}, {"sell_at": 0.85}),
        ({"sell_at": 0.85, "sell_min_days": 3}, {"sell_at": 0.85, "sell_min_days": 3}),
        ({"sell_at": 1}, {"sell_at": 1.0}),
        # Written as null by hand, a setting reads as off
        ({"sell_at": None, "sell_min_days": None}, {}),
    ])
    def test_a_file_naming_the_sell_settings_reads_them(self, changes, expected):
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(_with_toggles(**changes)))
        assert config.read_saved_live_defaults() == dataclasses.replace(
            _SEED_REBALANCE_OFF, **expected)

    def test_a_file_that_leaves_skip_if_closing_within_out_reads_seven_days(self):
        # The shape of the live defaults the account saved before the setting
        # existed: rebalancing on until 7 days before maturity, no selling and
        # no "buy_min_days_to_close" key. Nobody chose a value for that file,
        # and it reads as the one-week default, not as off
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(_with_toggles(
            rebalance=True, rebalance_min_days_to_maturity=7)))
        assert "buy_min_days_to_close" not in config.LIVE_DEFAULTS_FILE.read_text()
        saved = config.read_saved_live_defaults()
        assert saved.buy_min_days_to_close == 7 == config.BUY_MIN_DAYS_TO_CLOSE_DEFAULT
        # Every other setting as the file has it, and the run's one read agrees
        assert saved == dataclasses.replace(config.LIVE_DEFAULTS_SEED,
                                            rebalance_min_days_to_maturity=7)
        assert config.live_defaults() == saved
        # config.py's own value, which no live run reads, is off
        assert config.BUY_MIN_DAYS_TO_CLOSE is None

    @pytest.mark.parametrize("written, days", [(None, None), (0, None), (3, 3), (7, 7),
                                               (14, 14)])
    def test_a_file_naming_skip_if_closing_within_reads_it(self, written, days):
        # Written as null or 0 it reads as off; a menu's days as those days
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(_with_toggles(
            buy_min_days_to_close=written)))
        assert config.read_saved_live_defaults() == dataclasses.replace(
            _SEED_REBALANCE_OFF, buy_min_days_to_close=days)

    @pytest.mark.parametrize("days", [None, 3, 7, 14])
    def test_skip_if_closing_within_is_always_written(self, days, monkeypatch):
        # Off is written as null, so a file saved with it off never reads back
        # as 7 days; a set value is written as its days. Either way it is the
        # last key, after every other toggle's line
        monkeypatch.setattr(config, "datetime", _FrozenDatetime)
        settings = dataclasses.replace(_SEED_REBALANCE_OFF, buy_min_days_to_close=days)
        saved = config.save_live_defaults(settings, source=config.LIVE_DEFAULTS_SEED_SOURCE)
        assert saved == settings and saved.buy_min_days_to_close == days
        line = b'    "buy_min_days_to_close": ' + (b"null" if days is None
                                                   else str(days).encode()) + b"\n"
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == _SIX_TOGGLE_BYTES.replace(
            b'    "exclude_tags": null\n',
            b'    "exclude_tags": null,\n    "rebalance_wait_days": 7,\n' + line)
        assert config.read_saved_live_defaults() == settings
        # A 0 given in is off, and written as null
        if days is None:
            zero = dataclasses.replace(_SEED_REBALANCE_OFF, buy_min_days_to_close=0)
            config.save_live_defaults(zero, source=config.LIVE_DEFAULTS_SEED_SOURCE)
            assert line in config.LIVE_DEFAULTS_FILE.read_bytes()
            assert config.read_saved_live_defaults().buy_min_days_to_close is None

    def test_a_save_whose_text_dropped_the_off_key_is_refused(self, monkeypatch):
        # Were the writer's text ever to leave the null out, the file would
        # read back as 7 days: its check of that text before writing refuses
        # it, naming what it would read back as, and the file on disk is left
        # as it was
        config.save_live_defaults(config.LIVE_DEFAULTS_SEED, source="")
        before = config.LIVE_DEFAULTS_FILE.read_bytes()
        real = config._saved_text

        def dropping(record: dict) -> str:
            """The real text of the record, without its skip-if-closing key."""
            settings = {name: value for name, value in record["settings"].items()
                        if name != "buy_min_days_to_close"}
            return real({**record, "settings": settings})

        monkeypatch.setattr(config, "_saved_text", dropping)
        off = dataclasses.replace(config.LIVE_DEFAULTS_SEED, buy_min_days_to_close=None)
        with pytest.raises(config.LiveDefaultsError, match="would read back as") as err:
            config.save_live_defaults(off, source="")
        assert "buy_min_days_to_close=7" in str(err.value)
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == before
        assert _only(config.LIVE_DEFAULTS_FILE.parent) == ["live_defaults.json"]
        # Control: the same save with the real text goes through, as off
        monkeypatch.setattr(config, "_saved_text", real)
        assert config.save_live_defaults(off, source="").buy_min_days_to_close is None

    def test_the_origin_names_the_file_the_time_and_the_source(self, monkeypatch):
        monkeypatch.setattr(config, "datetime", _FrozenDatetime)
        saved = config.save_live_defaults(config.LIVE_DEFAULTS_SEED,
                                          source=config.LIVE_DEFAULTS_SEED_SOURCE)
        assert saved.origin == ("live_defaults.json, saved 2026-09-27T21:05:13Z from "
                                "seed values (config.LIVE_DEFAULTS_SEED)")
        # No note, no "from"; surrounding spaces are dropped from a note
        assert config.save_live_defaults(self._SETTINGS, source="").origin == (
            "live_defaults.json, saved 2026-09-27T21:05:13Z")
        assert config.save_live_defaults(self._SETTINGS, source="  a note  ").origin == (
            "live_defaults.json, saved 2026-09-27T21:05:13Z from a note")

    def test_no_staging_file_is_left_after_a_save(self):
        config.save_live_defaults(self._SETTINGS, source="")
        config.save_live_defaults(config.LIVE_DEFAULTS_SEED, source="")
        assert _only(config.LIVE_DEFAULTS_FILE.parent) == ["live_defaults.json"]
        assert config.read_saved_live_defaults() == config.LIVE_DEFAULTS_SEED

    def test_the_staging_name_holds_the_process_id_and_is_gitignored(self, monkeypatch):
        staged = []
        real_replace = os.replace

        def replace_spy(src, dst):
            staged.append(pathlib.Path(src).name)
            real_replace(src, dst)

        monkeypatch.setattr(os, "replace", replace_spy)
        config.save_live_defaults(self._SETTINGS, source="")
        assert staged == [f".live_defaults.json.{os.getpid()}.tmp"]
        ignored = (PROJECT_ROOT / ".gitignore").read_text().splitlines()
        assert "live_defaults.json" in ignored and ".live_defaults.json.*.tmp" in ignored

    def test_a_failed_rename_keeps_the_old_file(self, monkeypatch):
        config.save_live_defaults(config.LIVE_DEFAULTS_SEED, source="")
        before = config.LIVE_DEFAULTS_FILE.read_bytes()

        def refuse(src, dst):
            raise OSError("no rename today")

        monkeypatch.setattr(os, "replace", refuse)
        with pytest.raises(config.LiveDefaultsError, match="could not be written") as err:
            config.save_live_defaults(self._SETTINGS, source="")
        assert str(config.LIVE_DEFAULTS_FILE) in str(err.value)
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == before
        assert _only(config.LIVE_DEFAULTS_FILE.parent) == ["live_defaults.json"]

    def test_a_missing_directory_is_refused(self, tmp_path, monkeypatch):
        path = tmp_path / "missing" / "live_defaults.json"
        monkeypatch.setattr(config, "LIVE_DEFAULTS_FILE", path)
        with pytest.raises(config.LiveDefaultsError, match="could not be written") as err:
            config.save_live_defaults(self._SETTINGS, source="")
        assert str(path) in str(err.value)
        assert not path.parent.exists()

    @pytest.mark.skipif(os.geteuid() == 0, reason="root writes into a read-only directory")
    def test_a_read_only_directory_is_refused(self, tmp_path, monkeypatch):
        directory = tmp_path / "read-only"
        directory.mkdir()
        path = directory / "live_defaults.json"
        monkeypatch.setattr(config, "LIVE_DEFAULTS_FILE", path)
        directory.chmod(0o555)
        try:
            with pytest.raises(config.LiveDefaultsError, match="could not be written"):
                config.save_live_defaults(self._SETTINGS, source="")
            assert _only(directory) == []
        finally:
            directory.chmod(0o755)

    def test_a_failed_directory_flush_says_the_file_was_written(self, monkeypatch):
        def refuse(directory):
            raise OSError("no flush today")

        monkeypatch.setattr(config, "_sync_directory", refuse)
        with pytest.raises(config.LiveDefaultsError, match="written, but its directory"):
            config.save_live_defaults(self._SETTINGS, source="")
        # The rename happened: the new file is in place, and nothing is staged
        assert config.read_saved_live_defaults() == self._SETTINGS
        assert _only(config.LIVE_DEFAULTS_FILE.parent) == ["live_defaults.json"]

    @pytest.mark.parametrize("read_back", [None, _settings()])
    def test_a_read_back_mismatch_raises(self, monkeypatch, read_back):
        monkeypatch.setattr(config, "read_saved_live_defaults", lambda: read_back)
        with pytest.raises(config.LiveDefaultsError, match="read back as") as err:
            config.save_live_defaults(self._SETTINGS, source="")
        assert str(config.LIVE_DEFAULTS_FILE) in str(err.value)

    @pytest.mark.parametrize("source", [7, None, "two\nlines", "zero\u200bwidth",
                                        "x" * (config.LIVE_DEFAULTS_SOURCE_MAX_CHARS + 1)])
    def test_a_bad_source_is_refused_before_anything_is_written(self, monkeypatch, source):
        opened = []
        monkeypatch.setattr(config, "_sync_directory", lambda d: opened.append(d))
        with pytest.raises(config.LiveDefaultsError, match="source") as err:
            config.save_live_defaults(self._SETTINGS, source=source)
        assert str(config.LIVE_DEFAULTS_FILE) in str(err.value)
        assert _only(config.LIVE_DEFAULTS_FILE.parent) == [] and opened == []

    @pytest.mark.parametrize("changes, words", [
        ({"exclude_categories": ("Sports\u200b",)}, "printable"),
        ({"exclude_tags": ("Basket\u202eball",)}, "printable"),
        ({"exclude_categories": tuple(f"Category {i:05d}" for i in range(5000))},
         f"over {config.LIVE_DEFAULTS_MAX_BYTES} bytes"),
    ], ids=["zero-width category", "text-direction tag", "a filter over the size limit"])
    def test_settings_the_reader_would_refuse_are_never_written(self, monkeypatch, changes,
                                                                words):
        # LiveSettings takes these values and the file's rules do not: the good
        # file already in place must survive the attempt untouched
        config.save_live_defaults(config.LIVE_DEFAULTS_SEED, source="")
        before = config.LIVE_DEFAULTS_FILE.read_bytes()
        bad = dataclasses.replace(self._SETTINGS, **changes)
        renamed = []
        monkeypatch.setattr(os, "replace", lambda src, dst: renamed.append(src))
        with pytest.raises(config.LiveDefaultsError, match=re.escape(words)) as err:
            config.save_live_defaults(bad, source="")
        assert str(err.value).startswith(f"{config.LIVE_DEFAULTS_FILE}: not saved: ")
        assert renamed == []
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == before
        assert _only(config.LIVE_DEFAULTS_FILE.parent) == ["live_defaults.json"]

    def test_settings_that_would_read_back_differently_are_never_written(self, monkeypatch):
        config.save_live_defaults(config.LIVE_DEFAULTS_SEED, source="")
        before = config.LIVE_DEFAULTS_FILE.read_bytes()
        real_text = config._saved_text
        # A renderer that writes another valid per-trade cap than the one given
        monkeypatch.setattr(config, "_saved_text", lambda record: real_text(
            {**record, "settings": {**record["settings"], "size_cap": 0.1}}))
        with pytest.raises(config.LiveDefaultsError, match="not saved: it would read back as"):
            config.save_live_defaults(self._SETTINGS, source="")
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == before
        assert _only(config.LIVE_DEFAULTS_FILE.parent) == ["live_defaults.json"]

    def test_the_data_is_flushed_before_the_rename_and_the_directory_after(self, monkeypatch):
        # In order: the staging file's data is fsynced, it is renamed into
        # place, and the directory is flushed with F_FULLFSYNC (a stand-in value
        # here, so the check runs on any platform) and not with plain fsync
        events = []
        real_fsync, real_replace = os.fsync, os.replace

        def fsync_spy(fd):
            """
            Record which file an fsync flushed (by inode), then flush it.

            Args:
                fd (int): The descriptor being flushed.
            """
            events.append(("fsync", os.fstat(fd).st_ino))
            real_fsync(fd)

        def replace_spy(src, dst):
            """
            Record a rename, then make it.

            Args:
                src: The file being renamed.
                dst: The name it takes.
            """
            events.append(("replace",))
            real_replace(src, dst)

        def fcntl_spy(fd, cmd, *args):
            """
            Record which file an fcntl call named (by inode) and its command.

            Args:
                fd (int): The descriptor.
                cmd (int): The fcntl command.
                *args: Ignored.

            Returns:
                int: 0, as a successful fcntl returns.
            """
            events.append(("fcntl", os.fstat(fd).st_ino, cmd))
            return 0

        monkeypatch.setattr(os, "fsync", fsync_spy)
        monkeypatch.setattr(os, "replace", replace_spy)
        monkeypatch.setattr(config.fcntl, "F_FULLFSYNC", 51, raising=False)
        monkeypatch.setattr(config.fcntl, "fcntl", fcntl_spy)
        config.save_live_defaults(self._SETTINGS, source="")
        path = config.LIVE_DEFAULTS_FILE
        # A rename keeps the inode: the file fsynced is the one now in place
        assert events == [("fsync", path.stat().st_ino), ("replace",),
                          ("fcntl", path.parent.stat().st_ino, 51)]

    def test_the_directory_is_flushed_after_the_rename(self, monkeypatch):
        flushed = []

        def spy(directory):
            # Called once the new file is in place under its own name
            flushed.append((directory, config.LIVE_DEFAULTS_FILE.exists()))

        monkeypatch.setattr(config, "_sync_directory", spy)
        config.save_live_defaults(self._SETTINGS, source="")
        assert flushed == [(config.LIVE_DEFAULTS_FILE.parent, True)]

    def test_sync_directory_flushes_a_real_directory(self, tmp_path):
        # F_FULLFSYNC on macOS, fsync elsewhere: either way it returns quietly
        config._sync_directory(tmp_path)

    def test_sync_directory_falls_back_to_fsync(self, tmp_path, monkeypatch):
        synced = []
        real_fsync = os.fsync

        def fsync_spy(fd):
            synced.append(fd)
            real_fsync(fd)

        def refuse(fd, cmd, *args):
            raise OSError("F_FULLFSYNC refused")

        monkeypatch.setattr(os, "fsync", fsync_spy)
        # A filesystem that refuses F_FULLFSYNC ...
        monkeypatch.setattr(config.fcntl, "F_FULLFSYNC", 51, raising=False)
        monkeypatch.setattr(config.fcntl, "fcntl", refuse)
        config._sync_directory(tmp_path)
        assert len(synced) == 1
        # ... and a platform without it
        monkeypatch.delattr(config.fcntl, "F_FULLFSYNC")
        config._sync_directory(tmp_path)
        assert len(synced) == 2

    def test_the_error_is_a_value_error(self):
        assert issubclass(config.LiveDefaultsError, ValueError)
        assert issubclass(config.LiveDefaultsMissing, config.LiveDefaultsError)

    _REFUSED = [
        # The file as a whole
        ("not JSON", b"not json"),
        ("not UTF-8", b'\xff\xfe{"format": 1}'),
        ("over the size limit", _text(_valid_record()) + b" " * config.LIVE_DEFAULTS_MAX_BYTES),
        # Under the size limit, nested past the recursion limit
        ("too deeply nested", b"[" * 60_000),
        ("a JSON array", b"[]"),
        ("a JSON string", b'"live-defaults-v1"'),
        # The top-level keys
        ("a missing key", _text(_valid_record(source=_DROP))),
        ("an extra key", _text(_valid_record(note="hello"))),
        ("a wrong format", _text(_valid_record(format="live-defaults-v2"))),
        ("a saved_at with a space", _text(_valid_record(saved_at="2026-09-27 21:05:13Z"))),
        ("a saved_at without zero padding", _text(_valid_record(saved_at="2026-9-27T21:05:13Z"))),
        ("a saved_at that is a number", _text(_valid_record(saved_at=20260927))),
        ("a source that is a number", _text(_valid_record(source=7))),
        ("a two-line source", _text(_valid_record(source="two\nlines"))),
        ("settings that are a list", _text(_valid_record(settings=[]))),
        # The settings block
        # A toggle that was always there may not be left out; only one added
        # later (rebalance, say) may
        ("a missing toggle", _text(_with_toggles(exclude_tags=_DROP))),
        ("a missing toggle beside the later one",
         _text(_with_toggles(exclude_tags=_DROP, rebalance=False))),
        ("an extra toggle", _text(_with_toggles(origin="config.py"))),
        ("an extra toggle beside the later one",
         _text(_with_toggles(rebalance=True, sell_held_pairs=True))),
        # A setting an older version saved: refused until saved again
        ("an older version's adding switch", _text(_older_toggles(add_to_held_pairs=True))),
        ("an older version's trim settings",
         _text(_older_toggles(trim_to_kelly=True, trim_min_rise=0.1))),
        # Values
        # LiveSettings alone would read these two as the band (0.0, 1.0): only the
        # reader's own spread_band rule refuses them
        ("a band of booleans", _text(_with_toggles(spread_band=[False, True]))),
        ("a band with a boolean ceiling", _text(_with_toggles(spread_band=[0.0, True]))),
        ("a band with nothing between", _text(_with_toggles(spread_band=[0.5, 0.5]))),
        ("a band of three", _text(_with_toggles(spread_band=[0.0, 0.5, 1.0]))),
        ("a band as a string", _text(_with_toggles(spread_band="0-0.5"))),
        ("a NaN", _text(_with_toggles(interval_discount=float("nan")))),
        ("an Infinity", _text(_with_toggles(size_cap=float("inf")))),
        ("a duplicate key", _text(_valid_record()).replace(
            b'"size_cap": 0.1,', b'"size_cap": 0.1, "size_cap": 1.0,')),
        ("k of 0", _text(_with_toggles(interval_discount=0))),
        ("a cap off the grid", _text(_with_toggles(size_cap=0.33))),
        ("tier floors as 1", _text(_with_toggles(tier_floors=1))),
        ("rebalance as 1", _text(_with_toggles(rebalance=1))),
        ("rebalance as a string", _text(_with_toggles(rebalance="true"))),
        ("rebalance as null", _text(_with_toggles(rebalance=None))),
        # Selling: a JSON true is a Python bool, and a float is not a day count
        ("a sell level of true", _text(_with_toggles(sell_at=True))),
        ("a sell level of false", _text(_with_toggles(sell_at=False))),
        ("a sell level of zero", _text(_with_toggles(sell_at=0))),
        ("a sell level above 100%", _text(_with_toggles(sell_at=1.01))),
        ("a sell level between two percents", _text(_with_toggles(sell_at=0.855))),
        ("a sell level as a string", _text(_with_toggles(sell_at="0.85"))),
        ("a sell level that is NaN", _text(_with_toggles(sell_at=float("nan")))),
        ("a sell minimum of true", _text(_with_toggles(sell_at=0.85, sell_min_days=True))),
        ("a sell minimum of false", _text(_with_toggles(sell_at=0.85, sell_min_days=False))),
        ("a sell minimum as a float", _text(_with_toggles(sell_at=0.85, sell_min_days=1.0))),
        ("a sell minimum of zero", _text(_with_toggles(sell_at=0.85, sell_min_days=0))),
        ("a sell minimum as a string", _text(_with_toggles(sell_at=0.85, sell_min_days="3"))),
        ("a sell minimum with no level", _text(_with_toggles(sell_min_days=3))),
        ("a sell minimum with a null level",
         _text(_with_toggles(sell_at=None, sell_min_days=3))),
        # The minimum price move is dollars on the 5c grid from 5c to $1, and
        # needs rebalancing on
        ("a minimum move of true", _text(_with_toggles(rebalance=True, min_price_move=True))),
        ("a minimum move of false",
         _text(_with_toggles(rebalance=True, min_price_move=False))),
        ("a minimum move of zero", _text(_with_toggles(rebalance=True, min_price_move=0))),
        ("a minimum move above a dollar",
         _text(_with_toggles(rebalance=True, min_price_move=1.05))),
        ("a minimum move in cents", _text(_with_toggles(rebalance=True, min_price_move=10))),
        ("a minimum move between two steps",
         _text(_with_toggles(rebalance=True, min_price_move=0.07))),
        ("a minimum move as a string",
         _text(_with_toggles(rebalance=True, min_price_move="0.10"))),
        ("a minimum move that is NaN",
         _text(_with_toggles(rebalance=True, min_price_move=float("nan")))),
        ("a minimum move too large to count",
         _text(_with_toggles(rebalance=True)).replace(
             b'"rebalance": true', b'"rebalance": true, "min_price_move": 1' + b"0" * 400)),
        ("a minimum move with rebalancing left out", _text(_with_toggles(min_price_move=0.10))),
        ("a minimum move with rebalancing off",
         _text(_with_toggles(rebalance=False, min_price_move=0.10))),
        # The days to maturity are 0 (read as none), 1 or 7, and need rebalancing on
        ("rebalance days of true",
         _text(_with_toggles(rebalance=True, rebalance_min_days_to_maturity=True))),
        ("rebalance days of false",
         _text(_with_toggles(rebalance=True, rebalance_min_days_to_maturity=False))),
        ("rebalance days of two",
         _text(_with_toggles(rebalance=True, rebalance_min_days_to_maturity=2))),
        ("rebalance days below zero",
         _text(_with_toggles(rebalance=True, rebalance_min_days_to_maturity=-1))),
        ("rebalance days as a float",
         _text(_with_toggles(rebalance=True, rebalance_min_days_to_maturity=1.0))),
        ("rebalance days as a string",
         _text(_with_toggles(rebalance=True, rebalance_min_days_to_maturity="7"))),
        ("rebalance days with rebalancing left out",
         _text(_with_toggles(rebalance_min_days_to_maturity=7))),
        ("rebalance days with rebalancing off",
         _text(_with_toggles(rebalance=False, rebalance_min_days_to_maturity=1))),
        # Category and tag names
        ("the name any", _text(_with_toggles(exclude_categories=["any"]))),
        ("an empty name", _text(_with_toggles(exclude_tags=[""]))),
        ("a zero-width name", _text(_with_toggles(exclude_categories=["Sports\u200b"]))),
        ("a bare string filter", _text(_with_toggles(exclude_tags="Basketball"))),
    ]

    @pytest.mark.parametrize("label, data", _REFUSED, ids=[label for label, _ in _REFUSED])
    def test_every_refused_file_names_the_file(self, label, data):
        path = config.LIVE_DEFAULTS_FILE
        path.write_bytes(data)
        with pytest.raises(config.LiveDefaultsError) as err:
            config.read_saved_live_defaults()
        assert str(path) in str(err.value), label
        assert not isinstance(err.value, config.LiveDefaultsMissing)

    def test_the_refusals_name_their_cause(self):
        # A few of the rules above, by their words
        path = config.LIVE_DEFAULTS_FILE
        for data, words in [
            (_text(_valid_record()) + b" " * config.LIVE_DEFAULTS_MAX_BYTES, "over 65536 bytes"),
            (b"[" * 60_000, "recursion"),
            (_text(_with_toggles(interval_discount=float("nan"))),
             "NaN is not a number the saved live defaults may hold"),
            (_text(_valid_record()).replace(b'"size_cap": 0.1,',
                                            b'"size_cap": 0.1, "size_cap": 1.0,'), "twice"),
            (_text(_with_toggles(exclude_categories=["Sports\u200b"])), "printable"),
            (_text(_with_toggles(exclude_categories=["any"])), "null in live_defaults.json"),
            (_text(_with_toggles(size_cap=0.33)), "size_cap"),
            (_text(_with_toggles(spread_band=[False, True])),
             '"spread_band" must be [floor, ceiling]'),
            (_text(_with_toggles(spread_band=[0.0, True])),
             '"spread_band" must be [floor, ceiling]'),
            (_text(_with_toggles(rebalance=1)), "rebalance must be True or False"),
            (_text(_with_toggles(exclude_tags=_DROP)),
             "(rebalance, min_price_move, rebalance_min_days_to_maturity, "
             "rebalance_wait_days, sell_at, sell_min_days, buy_min_days_to_close, "
             "category_k, model, pair_choice, k_by_days may be left out, and then each reads "
             "as off, "
             "except rebalance_wait_days, which reads as 7, buy_min_days_to_close, which "
             "reads as 7, and pair_choice, which reads as widest)"),
            (_text(_with_toggles(rebalance_wait_days=True)),
             '"rebalance_wait_days" must be a number of days, got True'),
            (_text(_with_toggles(rebalance_wait_days=5)),
             "rebalance_wait_days must be 1, 2, 3 or 7 days, got 5"),
            (_text(_with_toggles(rebalance_wait_days=7.0)),
             "rebalance_wait_days must be 1, 2, 3 or 7 days, got 7.0"),
            (_text(_with_toggles(rebalance_wait_days=None)),
             "rebalance_wait_days must be 1, 2, 3 or 7 days, got None"),
            (_text(_with_toggles(buy_min_days_to_close=True)),
             '"buy_min_days_to_close" must be a number or null'),
            (_text(_with_toggles(buy_min_days_to_close=False)),
             '"buy_min_days_to_close" must be a number or null'),
            (_text(_with_toggles(buy_min_days_to_close=5)),
             "buy_min_days_to_close must be 3, 7 or 14 days, or 0 for off, got 5"),
            (_text(_with_toggles(buy_min_days_to_close=7.0)),
             "buy_min_days_to_close must be 3, 7 or 14 days, or 0 for off, got 7.0"),
            (_text(_with_toggles(buy_min_days_to_close="7")),
             "buy_min_days_to_close must be 3, 7 or 14 days, or 0 for off, got '7'"),
            (_text(_with_toggles(sell_at=True)), '"sell_at" must be a number or null'),
            (_text(_with_toggles(sell_at=0.85, sell_min_days=False)),
             '"sell_min_days" must be a number or null'),
            (_text(_with_toggles(sell_at=0.85, sell_min_days=1.0)),
             "sell_min_days must be a whole number of days"),
            (_text(_with_toggles(sell_min_days=3)), "sell_min_days needs a sell level"),
            (_text(_with_toggles(sell_at=0.855)), "sell_at must be a multiple of 1%"),
            (_text(_with_toggles(rebalance=True, min_price_move=True)),
             '"min_price_move" must be a number or null'),
            (_text(_with_toggles(rebalance=True, min_price_move=False)),
             '"min_price_move" must be a number or null'),
            (_text(_with_toggles(rebalance=True, min_price_move=0.07)),
             "min_price_move must be a multiple of 5c from 5c to $1"),
            (_text(_with_toggles(rebalance=True, min_price_move="0.10")),
             "min_price_move must be a number of dollars"),
            (_text(_with_toggles(min_price_move=0.10)), "min_price_move needs rebalance on"),
            (_text(_with_toggles(rebalance=False, min_price_move=0.10)),
             "min_price_move needs rebalance on"),
            (_text(_with_toggles(rebalance=True, rebalance_min_days_to_maturity=True)),
             '"rebalance_min_days_to_maturity" must be a number or null'),
            (_text(_with_toggles(rebalance=True, rebalance_min_days_to_maturity=False)),
             '"rebalance_min_days_to_maturity" must be a number or null'),
            (_text(_with_toggles(rebalance=True, rebalance_min_days_to_maturity=2)),
             "rebalance_min_days_to_maturity must be 0, 1 or 7, got 2"),
            (_text(_with_toggles(rebalance=True, rebalance_min_days_to_maturity=1.0)),
             "rebalance_min_days_to_maturity must be 0, 1 or 7, got 1.0"),
            (_text(_with_toggles(rebalance_min_days_to_maturity=7)),
             "rebalance_min_days_to_maturity needs rebalance on"),
            (_text(_older_toggles(add_to_held_pairs=True)),
             "which rebalance and min_price_move replaced"),
        ]:
            path.write_bytes(data)
            with pytest.raises(config.LiveDefaultsError, match=re.escape(words)):
                config.read_saved_live_defaults()

    def test_a_directory_at_the_path_is_refused(self):
        path = config.LIVE_DEFAULTS_FILE
        path.mkdir()
        with pytest.raises(config.LiveDefaultsError,
                           match=re.escape("cannot be read (not a regular file)")) as err:
            config.read_saved_live_defaults()
        assert str(path) in str(err.value)

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symbolic links on this platform")
    def test_a_link_to_nothing_is_refused_not_read_as_missing(self):
        # A link whose target is gone is something at the path: it must be
        # refused, never read as "no defaults saved yet"
        path = config.LIVE_DEFAULTS_FILE
        target = path.with_name("moved-away.json")
        os.symlink(target, path)
        words = "cannot be read (a link to a file that does not exist)"
        with pytest.raises(config.LiveDefaultsError, match=re.escape(words)) as err:
            config.read_saved_live_defaults()
        assert str(path) in str(err.value)
        assert not isinstance(err.value, config.LiveDefaultsMissing)
        with pytest.raises(config.LiveDefaultsError, match=re.escape(words)) as err:
            config.live_defaults()
        assert not isinstance(err.value, config.LiveDefaultsMissing)
        # Control: the same link, once its target exists, reads as the saved defaults
        target.write_bytes(_text(_valid_record()))
        assert config.read_saved_live_defaults() == _SEED_REBALANCE_OFF

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes on this platform")
    def test_a_fifo_at_the_path_is_refused_without_waiting(self):
        # Opening a FIFO for reading normally waits for a writer; the reader
        # must refuse it at once instead of hanging a live run
        path = config.LIVE_DEFAULTS_FILE
        os.mkfifo(path)
        outcome = []

        def read():
            """Read the saved defaults, keeping the refusal's message."""
            try:
                outcome.append(config.read_saved_live_defaults())
            except config.LiveDefaultsError as exc:
                outcome.append(str(exc))

        worker = threading.Thread(target=read, daemon=True)
        worker.start()
        worker.join(10)
        if worker.is_alive():
            # Open the FIFO for writing so the blocked read returns, then fail
            os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))
            worker.join(10)
            pytest.fail("reading a FIFO at the path waited for a writer")
        assert outcome == [f"{path}: cannot be read (not a regular file)"]

    @pytest.mark.skipif(os.geteuid() == 0, reason="root reads an unreadable file")
    def test_an_unreadable_file_is_refused(self):
        path = config.LIVE_DEFAULTS_FILE
        path.write_bytes(_text(_valid_record()))
        path.chmod(0o000)
        try:
            with pytest.raises(config.LiveDefaultsError, match="cannot be read"):
                config.read_saved_live_defaults()
        finally:
            path.chmod(0o644)

    def test_a_file_exactly_at_the_size_limit_is_read(self):
        data = _text(_valid_record())
        config.LIVE_DEFAULTS_FILE.write_bytes(
            data + b" " * (config.LIVE_DEFAULTS_MAX_BYTES - len(data)))
        assert config.read_saved_live_defaults() == _SEED_REBALANCE_OFF

    def test_a_hand_written_record_reads_as_its_toggles(self):
        # Whole numbers and names with surrounding spaces are normalised by LiveSettings
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(_with_toggles(
            spread_band=[0, 1], interval_discount=1, size_cap=1,
            exclude_categories=[" Sports "], exclude_tags=["Basketball"])))
        saved = config.read_saved_live_defaults()
        # The record leaves "Skip if closing within" out, so it reads as 7 days
        assert saved == LiveSettings(tier_floors=False, spread_band=(0.0, 1.0),
                                     interval_discount=1.0, size_cap=1.0,
                                     exclude_categories=("Sports",), exclude_tags=("Basketball",),
                                     buy_min_days_to_close=7)
        assert saved.origin == "live_defaults.json, saved 2026-09-27T21:05:13Z"


class TestLiveDefaults:
    """live_defaults: the saved defaults, which must exist; never config.py's."""

    def test_saved_defaults_are_returned(self):
        config.save_live_defaults(config.LIVE_DEFAULTS_SEED, source="")
        got = config.live_defaults()
        assert got == config.LIVE_DEFAULTS_SEED
        assert got.origin.startswith("live_defaults.json, saved ")

    def test_no_file_raises_missing_naming_the_path_and_both_ways_to_save(self):
        with pytest.raises(config.LiveDefaultsMissing) as err:
            config.live_defaults()
        message = str(err.value)
        assert str(config.LIVE_DEFAULTS_FILE) in message
        assert "save them in the dashboard's Trading tab (start ./start_dashboard.sh)" in message
        assert "python3 -m kalshi_betting.defaults_server --seed" in message
        assert "./start_dashboard.sh --seed" in message
        # It is also a LiveDefaultsError and a ValueError
        assert isinstance(err.value, config.LiveDefaultsError)
        assert isinstance(err.value, ValueError)

    def test_a_refused_file_raises_the_refusal(self):
        config.LIVE_DEFAULTS_FILE.write_bytes(b"not json")
        with pytest.raises(config.LiveDefaultsError) as err:
            config.live_defaults()
        assert not isinstance(err.value, config.LiveDefaultsMissing)

    def test_it_never_reads_config_py(self, monkeypatch):
        # An invalid constant does not reach it, and a valid file is read as saved
        monkeypatch.setattr(config, "BUDGET_FRACTION", 0.37)
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(_valid_record()))
        assert config.live_defaults() == _SEED_REBALANCE_OFF


# A file the previous version's writer wrote, in its exact layout: adding to
# held pairs on, the Kelly trim on with a 10c minimum price rise
_OLD_VERSION_BYTES = (
    b'{\n'
    b'  "format": "live-defaults-v1",\n'
    b'  "saved_at": "2026-10-11T18:22:05Z",\n'
    b'  "source": "backtest dashboard for 2025-10-11 to 2026-10-11",\n'
    b'  "settings": {\n'
    b'    "tier_floors": false,\n'
    b'    "spread_band": [0.0, 0.8],\n'
    b'    "interval_discount": 0.7,\n'
    b'    "size_cap": 0.15,\n'
    b'    "same_title_size_cap": 0.2,\n'
    b'    "categories": null,\n'
    b'    "tags": null,\n'
    b'    "add_to_held_pairs": true,\n'
    b'    "trim_to_kelly": true,\n'
    b'    "trim_min_rise": 0.1\n'
    b'  }\n'
    b'}\n')


def _own(count: int, measured: float) -> config.KCell:
    """
    Build a cell of the per-category k table that uses its own k-hat.

    Args:
        count (int): How many candidates it measured.
        measured (float): Their k-hat; the cell's k is it held at 1 at most.

    Returns:
        config.KCell: The cell.
    """
    return config.KCell(count=count, measured=measured, k=min(1.0, measured), source="own")


# The bands of _varied_table: the top band holds no candidate, so it reads the
# overall k (0.65), and the fourth's k-hat of 1.3 is held at 1
_VARIED_OVERALL = _own(300, 0.65)
_VARIED_BANDS = (_own(90, 0.5), _own(80, 0.6), _own(70, 0.7), _own(60, 1.3),
                 config.KCell(count=0, measured=None, k=0.65, source="overall"))
# Politics: too few candidates in the lowest band (its band's k, 0.5), its own
# k-hat in the next three (0.3, 0.9, and 1.5 held at 1), none in the top band
_VARIED_POLITICS = (config.KCell(count=5, measured=0.2, k=0.5, source="band"),
                    _own(40, 0.3), _own(30, 0.9), _own(20, 1.5),
                    config.KCell(count=0, measured=None, k=0.65, source="band"))
# Sports: its own k-hat but in the middle band (11 candidates, under the 12 a
# cell needs) and the top band (none); 12 candidates in the fourth are enough
_VARIED_SPORTS = (_own(50, 0.4), _own(25, 0.55),
                  config.KCell(count=11, measured=0.95, k=0.7, source="band"), _own(12, 0.8),
                  config.KCell(count=0, measured=None, k=0.65, source="band"))


def _varied_table(**changes) -> config.KTable:
    """
    Build a per-category k table whose cells differ: own, band and overall cells.

    Args:
        **changes: KTable fields to replace (cells, bands, overall, min_count,
            built_from).

    Returns:
        config.KTable: The table: Politics and Sports, min_count 12.
    """
    fields = {"cells": (("Politics", _VARIED_POLITICS), ("Sports", _VARIED_SPORTS)),
              "bands": _VARIED_BANDS, "overall": _VARIED_OVERALL, "min_count": 12.0,
              "built_from": "backtest 2025-12-01 to 2026-12-07"}
    return config.KTable(**{**fields, **changes})


def _yes_settings(table: config.KTable | None = None, **changes) -> LiveSettings:
    """
    Build live settings with per-category k on: the seed's free toggles, the held ones fixed.

    Args:
        table (config.KTable | None): The table; None (default) is make_k_table().
        **changes: Toggles to replace, after the held ones are fixed.

    Returns:
        LiveSettings: The settings.
    """
    return dataclasses.replace(
        config.LIVE_DEFAULTS_SEED, category_k=make_k_table() if table is None else table,
        **{**config.CATEGORY_K_FIXED_TOGGLES, **changes})


class TestKTable:
    """The per-category k table (DR-81): its band rule (category_k_band), its
    cells and their checks (KCell, KTable), its lookup, its JSON
    (k_table_to_json, k_table_text, k_table_from_json) and its digest."""

    @pytest.mark.parametrize("mid_spread, band", [
        # A spread of cent prices a float step under an edge counts above it
        (0.19999999999999998, 1), (0.2, 1), (0.9999, 4), (1.0, 4),
        (0.05, 0), (0.4, 2), (0.6, 3), (0.8, 4), (0.39, 1),
        # No usable spread: none, not finite, or PRICE_EPSILON or less
        (None, None), (float("nan"), None), (float("inf"), None), (0.0, None),
        (PRICE_EPSILON, None), (-0.1, None),
    ])
    def test_the_band_of_a_mid_spread(self, mid_spread, band):
        assert config.category_k_band(mid_spread) == band

    def test_the_json_round_trips(self):
        table = _varied_table()
        obj = config.k_table_to_json(table)
        assert list(obj) == ["format", "built_from", "min_count", "overall", "bands", "cells"]
        assert obj["format"] == config.K_TABLE_FORMAT == "k-table-v1"
        assert list(obj["cells"]) == ["Politics", "Sports"]
        assert obj["bands"][4] == {"count": 0, "measured": None, "k": 0.65, "source": "overall"}
        back = config.k_table_from_json(json.loads(json.dumps(obj)))
        assert back == table and hash(back) == hash(table)
        # The compact text reads back through the one loader of text
        text = config.k_table_text(table)
        assert " " not in text.replace("backtest 2025-12-01 to 2026-12-07", "")
        assert config.load_k_table_json(text) == table
        # A digest is 16 hex digits, the same for the table read back
        assert re.fullmatch(r"[0-9a-f]{16}", table.digest)
        assert back.digest == table.digest

    def test_the_digest_is_stable(self):
        # Pinned: a change to the JSON's shape or to the hash must be a choice
        assert _varied_table().digest == "ec6babce1833be4d"
        assert make_k_table().digest == "2008f350ab437cc5"
        # Rows given in either order are one table, stored in name order
        swapped = _varied_table(cells=(("Sports", _VARIED_SPORTS),
                                       ("Politics", _VARIED_POLITICS)))
        assert swapped == _varied_table() and swapped.digest == _varied_table().digest
        assert [name for name, _ in swapped.cells] == ["Politics", "Sports"]
        # Lists are taken and stored as tuples, so the table stays hashable
        listed = _varied_table(cells=[["Politics", list(_VARIED_POLITICS)],
                                      ["Sports", list(_VARIED_SPORTS)]],
                               bands=list(_VARIED_BANDS))
        assert listed == _varied_table() and hash(listed) == hash(_varied_table())
        # Any change to a k, the minimum count or the line it was built from is
        # another digest (11.5 keeps every cell's source: Sports' 11 and 12)
        assert len({_varied_table().digest, make_k_table(0.7).digest, make_k_table().digest,
                    _varied_table(built_from="another backtest").digest,
                    _varied_table(min_count=11.5).digest}) == 5

    def test_it_is_frozen_and_its_repr_is_one_short_line(self):
        table = _varied_table()
        with pytest.raises(dataclasses.FrozenInstanceError):
            table.min_count = 3.0
        assert repr(table) == (f"KTable({table.digest}, 2 categories, built from "
                               "'backtest 2025-12-01 to 2026-12-07')")

    def test_lookup_gives_the_category_s_cell_or_its_band_s(self):
        table = _varied_table()
        # Politics' own k-hat in band 1, its band's k in band 0
        assert table.lookup("Politics", 0.25) == _VARIED_POLITICS[1]
        assert table.lookup("Politics", 0.1).k == 0.5
        # A category the table lacks reads its band's cell; the match is exact
        assert table.lookup("Economics", 0.25) == _VARIED_BANDS[1]
        assert table.lookup("politics", 0.25) == _VARIED_BANDS[1]
        # The top band held no candidate: every category reads the overall k there
        assert table.lookup("Sports", 0.95).k == table.lookup("Economics", 0.95).k == 0.65
        # No category, or no usable mid spread: no cell
        for category, spread in ((None, 0.25), ("Politics", 0.0), ("Politics", None),
                                 ("Politics", float("nan")), (7, 0.25)):
            assert table.lookup(category, spread) is None

    def test_the_smallest_and_largest_k(self):
        assert (_varied_table().smallest_k, _varied_table().largest_k) == (0.3, 1.0)
        assert (make_k_table(0.4).smallest_k, make_k_table(0.4).largest_k) == (0.4, 0.4)
        # A category the table lacks reads its band's k, which can be the lowest
        # though no category's cell holds it (Politics' lowest band is its own 0.35)
        low_band = _varied_table(bands=(_own(90, 0.1), *_VARIED_BANDS[1:]),
                                 cells=(("Politics", (_own(40, 0.35), *_VARIED_POLITICS[1:])),))
        assert low_band.smallest_k == 0.1

    def test_a_cell_is_normalised(self):
        # numpy's numbers, which a backtest's counts and k-hats may be, are
        # stored as Python's, so equal cells compare and hash alike
        cell = config.KCell(count=np.int64(40), measured=np.float64(1.0), k=1, source="own")
        assert (cell.count, cell.measured, cell.k) == (40, 1.0, 1.0)
        assert type(cell.count) is int and type(cell.measured) is float and type(cell.k) is float
        assert cell == config.KCell(count=40, measured=1.0, k=1.0, source="own")
        assert hash(cell) == hash(config.KCell(count=40, measured=1.0, k=1.0, source="own"))
        # -0.0 is stored as 0.0, so it always prints the same way
        zero = config.KCell(count=3, measured=-0.0, k=-0.0, source="own")
        assert str(zero.k) == str(zero.measured) == "0.0"
        # numpy's true is not a whole number or a number here either
        with pytest.raises(ValueError, match="count must be a whole number"):
            config.KCell(count=np.bool_(True), measured=0.5, k=0.5, source="own")
        with pytest.raises(ValueError, match="k must be a number"):
            config.KCell(count=3, measured=0.5, k=np.bool_(True), source="band")

    @pytest.mark.parametrize("fields, words", [
        ({"count": -1}, "count must be a whole number"),
        ({"count": True}, "count must be a whole number"),
        ({"count": 4.0}, "count must be a whole number"),
        ({"k": 1.5}, "k must be a finite number from 0 to 1"),
        ({"k": -0.1}, "k must be a finite number from 0 to 1"),
        ({"k": float("nan")}, "k must be a finite number from 0 to 1"),
        ({"k": True}, "k must be a number"),
        ({"k": "0.5"}, "k must be a number"),
        ({"measured": None}, "measured must be None exactly when"),
        ({"count": 0}, "measured must be None exactly when"),
        ({"measured": -0.5}, "measured must be a finite number 0 or more"),
        ({"measured": float("inf")}, "measured must be a finite number 0 or more"),
        ({"measured": 10 ** 400, "k": 1.0}, "measured must be a finite number"),
        ({"source": "mine"}, "source must be one of own, band, overall"),
        ({"source": None}, "source must be one of own, band, overall"),
        # An own cell's k is its k-hat held at 1 at most, nothing else
        ({"source": "own", "k": 0.4}, "an own cell's k must be its measured k-hat"),
        ({"source": "own", "measured": 1.5, "k": 0.9}, "an own cell's k must be"),
    ])
    def test_a_bad_cell_is_refused(self, fields, words):
        cell = {"count": 10, "measured": 0.5, "k": 0.5, "source": "band", **fields}
        with pytest.raises(ValueError, match=re.escape(words)):
            config.KCell(**cell)

    @pytest.mark.parametrize("changes, words", [
        # A missing band, in a category's row or in the bands
        ({"cells": (("Politics", _VARIED_POLITICS[:4]),)}, "'Politics' must hold 5 cells"),
        ({"bands": _VARIED_BANDS[:4]}, "bands must hold 5 cells"),
        ({"bands": (*_VARIED_BANDS[:4], "0.65")}, "bands must hold 5 cells"),
        # A name given twice, a blank one, one that does not print, one that is no string
        ({"cells": (("Politics", _VARIED_POLITICS), ("Politics", _VARIED_POLITICS))},
         "the category 'Politics' is given twice"),
        ({"cells": (("  ", _VARIED_POLITICS),)}, "a category's name must be printable text"),
        ({"cells": (("Poli​tics", _VARIED_POLITICS),)},
         "a category's name must be printable text"),
        ({"cells": ((5, _VARIED_POLITICS),)}, "a category's name must be printable text"),
        # Spaces around a name, or two in a row, as an excluded category's name
        # (a lookup matches names exactly, so "Politics " would be a second
        # category beside "Politics")
        ({"cells": (("Politics ", _VARIED_POLITICS),)},
         "a category's name must be one printable name with no spaces around it, "
         "got 'Politics '"),
        ({"cells": ((" Politics", _VARIED_POLITICS),)},
         "a category's name must be one printable name with no spaces around it"),
        ({"cells": (("World  Politics", _VARIED_POLITICS),)},
         "a category's name must not hold two spaces in a row, got 'World  Politics'"),
        ({"cells": {"Politics": _VARIED_POLITICS}}, "cells must be a tuple of (name, cells) rows"),
        ({"cells": (("Politics", _VARIED_POLITICS, 1),)}, "each row of cells must be (name, cells)"),
        # A band cell whose k is not its band's
        ({"cells": (("Politics", (config.KCell(5, 0.2, 0.45, "band"), *_VARIED_POLITICS[1:])),)},
         "a band cell's k must be its band's k 0.5, got 0.45"),
        # Own exactly when a cell has enough candidates
        ({"cells": (("Politics", (_own(5, 0.2), *_VARIED_POLITICS[1:])),)},
         "must be band, got 'own'"),
        ({"cells": (("Politics", (_VARIED_POLITICS[0], config.KCell(40, 0.3, 0.6, "band"),
                                  *_VARIED_POLITICS[2:])),)},
         "must be own, got 'band'"),
        ({"cells": (("Politics", (*_VARIED_POLITICS[:4],
                                  config.KCell(0, None, 0.65, "overall"))),)},
         "must be band, got 'overall'"),
        # A band's cell: own with candidates, overall (at the overall k) without
        ({"bands": (*_VARIED_BANDS[:4], config.KCell(0, None, 0.6, "overall"))},
         "an overall cell's k must be the overall k 0.65, got 0.6"),
        ({"bands": (config.KCell(90, 0.5, 0.5, "band"), *_VARIED_BANDS[1:])},
         "a band's cell must be own with candidates and overall without"),
        ({"bands": (config.KCell(90, 0.5, 0.65, "overall"), *_VARIED_BANDS[1:])},
         "a band's cell must be own with candidates and overall without"),
        ({"overall": config.KCell(0, None, 0.65, "overall")},
         "overall must be an own cell measured on at least one candidate"),
        ({"overall": 0.65}, "overall must be an own cell"),
        ({"min_count": -1.0}, "min_count must be a finite number 0 or more"),
        ({"min_count": float("nan")}, "min_count must be a finite number 0 or more"),
        ({"min_count": True}, "min_count must be a number"),
        ({"built_from": ""}, "built_from must be one printable line"),
        ({"built_from": "two\nlines"}, "built_from must be one printable line"),
        ({"built_from": None}, "built_from must be one printable line"),
        ({"built_from": "x" * config.K_TABLE_MAX_BYTES},
         f"over the {config.K_TABLE_MAX_BYTES}-byte limit"),
    ])
    def test_a_bad_table_is_refused(self, changes, words):
        with pytest.raises(ValueError, match=re.escape(words)):
            _varied_table(**changes)

    def test_a_table_too_large_to_keep_is_its_own_refusal(self):
        # The size is checked last, with its own refusal (a ValueError), so a
        # builder can tell a table too large to keep from one built wrong: the
        # backtest's builder (backtester._category_k_table) builds no table on
        # this one and stops on any other
        assert issubclass(config.KTableTooLarge, ValueError)
        with pytest.raises(config.KTableTooLarge,
                           match=re.escape(f"over the {config.K_TABLE_MAX_BYTES}-byte limit")):
            _varied_table(built_from="x" * config.K_TABLE_MAX_BYTES)
        for changes in ({"built_from": "two\nlines"}, {"min_count": -1.0},
                        {"cells": (("Politics ", _VARIED_POLITICS),)},
                        {"bands": _VARIED_BANDS[:4]}):
            with pytest.raises(ValueError) as refused:
                _varied_table(**changes)
            assert not isinstance(refused.value, config.KTableTooLarge), changes

    def test_k_by_days_values_too_large_to_keep_are_their_own_refusal_too(self):
        # The backtest says that such values were not measured and goes on; it
        # stops on values built wrong
        assert issubclass(config.KByDaysTooLarge, ValueError)
        values = make_k_by_days()
        with pytest.raises(config.KByDaysTooLarge, match=re.escape(
                f"over the {config.K_BY_DAYS_MAX_BYTES}-byte limit")):
            dataclasses.replace(values, built_from="x" * config.K_BY_DAYS_MAX_BYTES)
        with pytest.raises(ValueError) as refused:
            dataclasses.replace(values, built_from="two\nlines")
        assert not isinstance(refused.value, config.KByDaysTooLarge)

    def test_a_table_of_no_category_reads_its_bands(self):
        # A backtest whose candidates' series were all missing from the listing
        table = _varied_table(cells=(), min_count=0.0)
        assert table.lookup("Politics", 0.5) == _VARIED_BANDS[2]
        assert config.load_k_table_json(config.k_table_text(table)) == table


def _table_text(change=None) -> str:
    """
    Write _varied_table's JSON as text, with one change made to the parsed object first.

    Args:
        change (Callable[[dict], None] | None): Changes the object in place;
            None (default) for the table's own compact text (k_table_text).

    Returns:
        str: The JSON text.
    """
    if change is None:
        return config.k_table_text(_varied_table())
    obj = config.k_table_to_json(_varied_table())
    change(obj)
    return json.dumps(obj)


class TestLoadKTableJson:
    """load_k_table_json, the one strict loader of a table's text, and
    k_table_from_json, the reader of a parsed table: every damaged table is a
    ValueError naming its first problem, never a crash."""

    # Each damaged text (made when its test runs) and the words of its refusal
    _DAMAGED = [
        ("a key given twice", lambda: _table_text().replace(
            '"format":', '"format":"k-table-v1","format":', 1),
         "the key 'format' is given twice"),
        # Politics' second band's k (0.3), as a bare word JSON has no number for
        # ... refused in words that name a table, not the saved live defaults
        ("NaN", lambda: _table_text().replace('"k":0.3', '"k":NaN', 1),
         "NaN is not a number a k table may hold"),
        ("Infinity", lambda: _table_text().replace('"k":0.3', '"k":Infinity', 1),
         "Infinity is not a number a k table may hold"),
        ("-Infinity", lambda: _table_text().replace('"k":0.3', '"k":-Infinity', 1),
         "-Infinity is not a number a k table may hold"),
        # A number too large for a float reads as infinite, and KCell refuses it
        ("a k too large for a float", lambda: _table_text().replace('"k":0.3', '"k":1e999', 1),
         "'Politics', band 0.2-0.4: k must be a finite number from 0 to 1, got inf"),
        ("10,000-deep nesting", lambda: "[" * 10_000 + "]" * 10_000, "nested too deeply"),
        ("a list for the table", lambda: "[]", "a k table must be an object, got a list"),
        ("a list for a cell", lambda: _table_text(lambda o: o.update(overall=[300, 0.65])),
         "overall must be an object, got a list"),
        ("no bands", lambda: _table_text(lambda o: o.pop("bands")),
         'the k table lacks "bands"'),
        ("a cell with no k", lambda: _table_text(lambda o: o["cells"]["Politics"][1].pop("k")),
         '\'Politics\', band 0.2-0.4 lacks "k"'),
        ("over the size limit", lambda: _table_text() + " " * config.K_TABLE_MAX_BYTES,
         f"over the {config.K_TABLE_MAX_BYTES}-byte limit"),
        ("another format", lambda: _table_text(lambda o: o.update(format="k-table-v2")),
         "the k table's \"format\" must be 'k-table-v1', got 'k-table-v2'"),
        ("an extra key", lambda: _table_text(lambda o: o.update(note="hello")),
         "the k table holds an unknown key 'note'"),
        ("an extra key in a cell",
         lambda: _table_text(lambda o: o["overall"].update(weight=1)),
         "overall holds an unknown key 'weight'"),
        ("a count of true", lambda: _table_text(lambda o: o["overall"].update(count=True)),
         'overall: "count" must be a whole number, got True'),
        ("a count with a decimal point",
         lambda: _table_text(lambda o: o["cells"]["Politics"][1].update(count=40.0)),
         '\'Politics\', band 0.2-0.4: "count" must be a whole number, got 40.0'),
        ("a k as a string",
         lambda: _table_text(lambda o: o["cells"]["Politics"][1].update(k="0.3")),
         '"k" must be a number, got \'0.3\''),
        ("a k of true", lambda: _table_text(lambda o: o["bands"][1].update(k=True)),
         'bands, band 0.2-0.4: "k" must be a number, got True'),
        ("a measured list", lambda: _table_text(lambda o: o["bands"][0].update(measured=[0.5])),
         'bands, band 0-0.2: "measured" must be a number or null, got [0.5]'),
        ("a source that is no string",
         lambda: _table_text(lambda o: o["bands"][0].update(source=1)),
         '"source" must be a string, got 1'),
        ("a min_count of false", lambda: _table_text(lambda o: o.update(min_count=False)),
         "the k table's \"min_count\" must be a number, got False"),
        ("a built_from that is no string",
         lambda: _table_text(lambda o: o.update(built_from=None)),
         "the k table's \"built_from\" must be a string, got None"),
        # A category named with a space after it, which a lookup would never match
        ("a name with a space after it", lambda: _table_text(lambda o: o.update(
            cells={f"{name} ": row for name, row in o["cells"].items()})),
         "a category's name must be one printable name with no spaces around it, "
         "got 'Politics '"),
        ("a short row", lambda: _table_text(lambda o: o["cells"]["Politics"].pop()),
         "the k table's \"cells\" 'Politics' must be a list of 5 cells, got a list of 4"),
        ("an object for the bands", lambda: _table_text(lambda o: o.update(bands={})),
         "the k table's \"bands\" must be a list of 5 cells, got an object"),
        ("a list for the cells", lambda: _table_text(lambda o: o.update(cells=[])),
         "the k table's \"cells\" must be an object, got a list"),
        ("a number for the table", lambda: "1e999", "a k table must be an object, got a number"),
        ("not JSON", lambda: "not json", "Expecting value"),
    ]

    @pytest.mark.parametrize("label, make, words", _DAMAGED,
                             ids=[label for label, _, _ in _DAMAGED])
    def test_a_damaged_text_is_refused(self, label, make, words):
        with pytest.raises(ValueError, match=re.escape(words)):
            config.load_k_table_json(make())

    def test_nesting_past_any_recursion_limit_is_refused(self):
        # As deep as the size limit allows, with nothing closed
        with pytest.raises(ValueError, match="nested too deeply"):
            config.load_k_table_json("[" * (config.K_TABLE_MAX_BYTES - 1))

    def test_only_text_is_read(self):
        text = config.k_table_text(_varied_table())
        with pytest.raises(ValueError, match="must be given as JSON text, got bytes"):
            config.load_k_table_json(text.encode("ascii"))
        # A lone surrogate (an undecodable byte from a command line) is refused
        with pytest.raises(ValueError, match="not valid Unicode"):
            config.load_k_table_json(text[:-1] + "\ud800}")

    def test_text_at_the_size_limit_is_read(self):
        text = config.k_table_text(_varied_table())
        padded = text + " " * (config.K_TABLE_MAX_BYTES - len(text))
        assert len(padded.encode("utf-8")) == config.K_TABLE_MAX_BYTES
        assert config.load_k_table_json(padded) == _varied_table()
        with pytest.raises(ValueError, match="over the"):
            config.load_k_table_json(padded + " ")

    @pytest.mark.parametrize("error", [KeyError("k"), IndexError("band 5"),
                                       AttributeError("items"), TypeError("not a list")])
    def test_whatever_slips_past_the_checks_is_a_refusal(self, monkeypatch, error):
        def slip(obj):
            """
            Raise the error a check might have missed.

            Args:
                obj: The parsed table (ignored).

            Raises:
                Exception: The parametrized error.
            """
            raise error

        monkeypatch.setattr(config, "_k_table_from_json", slip)
        with pytest.raises(ValueError, match=f"the k table cannot be read \\({type(error).__name__}"):
            config.k_table_from_json({})
        with pytest.raises(ValueError, match="the k table cannot be read"):
            config.load_k_table_json(config.k_table_text(_varied_table()))


class TestReadKTableFile:
    """read_k_table_file: the backtest's table file (config.K_TABLE_FILE), which the Trading
    tab offers, read as strictly as the saved live defaults. A missing file is no table; any
    other file that cannot be used is a ValueError naming it. Each test reads its own path
    (conftest's _isolate_k_table_file)."""

    def test_the_path_is_this_test_s_own_whatever_the_root(self, tmp_path, monkeypatch):
        # conftest's per-test redirect, never the checkout's own file
        assert config.K_TABLE_FILE == tmp_path / config.K_TABLE_FILENAME
        # A table file where the checkout's root would hold one is not seen:
        # the reader follows its own path, not PROJECT_ROOT, which the
        # defaults server's own tests point at their tmp_path
        root = tmp_path / "checkout"
        root.mkdir()
        (root / config.K_TABLE_FILENAME).write_text(config.k_table_text(_varied_table()),
                                                    encoding="utf-8")
        monkeypatch.setattr(config, "PROJECT_ROOT", root)
        assert config.read_k_table_file() is None
        # ... nor is the checkout's own: its root is where config.py's package sits
        checkout = pathlib.Path(config.__file__).resolve().parent.parent
        assert config.K_TABLE_FILE.parent != checkout and tmp_path != checkout

    def test_a_missing_file_reads_none(self):
        assert not config.K_TABLE_FILE.exists()
        assert config.read_k_table_file() is None

    def test_the_backtest_page_s_text_reads_back_as_its_table(self):
        table = _varied_table()
        # As dashboard._write_k_table writes it: the compact text, no newline
        config.K_TABLE_FILE.write_text(config.k_table_text(table), encoding="utf-8",
                                       newline="")
        assert config.read_k_table_file() == table
        assert config.read_k_table_file().digest == table.digest

    def test_a_file_exactly_at_the_size_limit_is_read(self):
        text = config.k_table_text(_varied_table())
        config.K_TABLE_FILE.write_bytes(
            text.encode("ascii") + b" " * (config.K_TABLE_MAX_BYTES - len(text)))
        assert config.read_k_table_file() == _varied_table()

    def test_a_longer_file_is_refused_for_its_length(self):
        # One byte past the limit, cut in the middle of a character too: the
        # length is what is refused
        path = config.K_TABLE_FILE
        text = config.k_table_text(_varied_table()).encode("ascii")
        path.write_bytes(text + b" " * (config.K_TABLE_MAX_BYTES - len(text)) + "é".encode())
        with pytest.raises(ValueError) as err:
            config.read_k_table_file()
        assert str(err.value) == (f"{path}: the k table's text is over the "
                                  f"{config.K_TABLE_MAX_BYTES}-byte limit (K_TABLE_MAX_BYTES)")

    @pytest.mark.parametrize("label, data, words", [
        ("damaged JSON", b"{", "Expecting property name"),
        ("NaN", lambda: _table_text().replace('"k":0.3', '"k":NaN', 1).encode("ascii"),
         "NaN is not a number a k table may hold"),
        ("a key given twice", lambda: _table_text().replace(
            '"format":', '"format":"k-table-v1","format":', 1).encode("ascii"),
         "the key 'format' is given twice"),
        ("another format", lambda: _table_text(
            lambda o: o.update(format="k-table-v2")).encode("ascii"),
         "the k table's \"format\" must be 'k-table-v1', got 'k-table-v2'"),
        ("bytes that are not UTF-8", b"\xff\xfe{}", "can't decode byte 0xff"),
        ("an empty file", b"", "Expecting value"),
    ], ids=["damaged", "nan", "duplicate-key", "another-format", "not-utf-8", "empty"])
    def test_a_file_that_cannot_be_used_is_refused_naming_it(self, label, data, words):
        path = config.K_TABLE_FILE
        path.write_bytes(data() if callable(data) else data)
        with pytest.raises(ValueError, match=re.escape(words)) as err:
            config.read_k_table_file()
        assert str(err.value).startswith(f"{path}: "), label

    def test_a_directory_at_the_path_is_refused(self):
        path = config.K_TABLE_FILE
        path.mkdir()
        with pytest.raises(ValueError) as err:
            config.read_k_table_file()
        assert str(err.value) == f"{path}: cannot be read (not a regular file)"

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symbolic links on this platform")
    def test_a_link_is_read_through_and_a_link_to_nothing_is_refused(self):
        path = config.K_TABLE_FILE
        target = path.with_name("moved-away.json")
        os.symlink(target, path)
        # A link whose target is gone is something at the path: refused, never
        # read as "no table yet"
        with pytest.raises(ValueError) as err:
            config.read_k_table_file()
        assert str(err.value) == f"{path}: cannot be read (a link to a file that does not exist)"
        # The same link, once its target exists, reads as the table there
        target.write_text(config.k_table_text(_varied_table()), encoding="utf-8")
        assert config.read_k_table_file() == _varied_table()

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes on this platform")
    def test_a_fifo_at_the_path_is_refused_without_waiting(self):
        # Opening a FIFO for reading normally waits for a writer; the reader
        # must refuse it at once instead of holding the defaults server
        path = config.K_TABLE_FILE
        os.mkfifo(path)
        outcome = []

        def read():
            """Read the table file, keeping the refusal's message."""
            try:
                outcome.append(config.read_k_table_file())
            except ValueError as exc:
                outcome.append(str(exc))

        worker = threading.Thread(target=read, daemon=True)
        worker.start()
        worker.join(10)
        if worker.is_alive():
            # Open the FIFO for writing so the blocked read returns, then fail
            os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))
            worker.join(10)
            pytest.fail("reading a FIFO at the path waited for a writer")
        assert outcome == [f"{path}: cannot be read (not a regular file)"]

    @pytest.mark.skipif(os.geteuid() == 0, reason="root reads an unreadable file")
    def test_an_unreadable_file_is_refused(self):
        path = config.K_TABLE_FILE
        path.write_text(config.k_table_text(_varied_table()), encoding="utf-8")
        path.chmod(0o000)
        try:
            with pytest.raises(ValueError) as err:
                config.read_k_table_file()
            assert str(err.value).startswith(f"{path}: cannot be read (")
        finally:
            path.chmod(0o644)

    def test_the_file_is_read_again_on_every_call(self):
        # No copy is kept: a new backtest's table is read at the next call
        config.K_TABLE_FILE.write_text(config.k_table_text(make_k_table()), encoding="utf-8")
        assert config.read_k_table_file() == make_k_table()
        config.K_TABLE_FILE.write_text(config.k_table_text(make_k_table(0.7)), encoding="utf-8")
        assert config.read_k_table_file() == make_k_table(0.7)
        config.K_TABLE_FILE.unlink()
        assert config.read_k_table_file() is None


class TestPerCategoryKToggle:
    """LiveSettings.category_k, the per-category k toggle: a table or None,
    with the toggles it holds fixed refused at any other value; live_settings()
    reads CATEGORY_K; pair_interval_discount and held_pair_kelly_prob read a
    pair's k; live_toggle_values writes every toggle as JSON can hold it."""

    @pytest.mark.parametrize("changes, named", [
        ({"tier_floors": True}, "tier_floors"),
        ({"spread_band": (0.0, 0.5)}, "spread_band"),
        ({"exclude_categories": ("Sports",)}, "exclude_categories"),
        ({"exclude_tags": ("Basketball",)}, "exclude_tags"),
        ({"min_price_move": 0.10}, "min_price_move"),
        ({"sell_at": 0.85}, "sell_at"),
        ({"sell_at": 0.85, "sell_min_days": 3}, "sell_min_days"),
        ({"buy_min_days_to_close": 7}, "buy_min_days_to_close"),
    ])
    def test_each_held_toggle_is_refused_by_name(self, changes, named):
        with pytest.raises(ValueError, match=re.escape(
                "per-category k needs tier_floors False, spread_band (0.0, 1.0), "
                "exclude_categories None, exclude_tags None, min_price_move None, "
                "sell_at None, sell_min_days None, buy_min_days_to_close None, k_by_days None; "
                "got ")) as err:
            _yes_settings(**changes)
        got = str(err.value).split("; got ", 1)[1]
        assert f"{named} " in got
        # Every held toggle is named, so this list must name each one tested
        assert set(config.CATEGORY_K_FIXED_TOGGLES) == {
            "tier_floors", "spread_band", "exclude_categories", "exclude_tags",
            "min_price_move", "sell_at", "sell_min_days", "buy_min_days_to_close", "k_by_days"}

    def test_two_held_toggles_are_both_named(self):
        with pytest.raises(ValueError, match=re.escape(
                "; got spread_band (0.0, 0.5), buy_min_days_to_close 7")):
            _yes_settings(spread_band=(0.0, 0.5), buy_min_days_to_close=7)

    def test_the_free_toggles_stay_free(self):
        for changes in ({"rebalance": False}, {"rebalance_min_days_to_maturity": 7},
                        {"interval_discount": 0.5}, {"size_cap": 0.35},
                        {"buy_min_days_to_close": 0}, {"spread_band": (0, 1)}):
            settings = _yes_settings(**changes)
            assert settings.category_k == make_k_table()
        # "Skip if closing within" 0 is stored as off, as the table needs
        assert _yes_settings(buy_min_days_to_close=0).buy_min_days_to_close is None

    @pytest.mark.parametrize("value", [
        "a table", {"format": "k-table-v1"}, 0.8, True, (make_k_table(),)])
    def test_only_a_table_or_none_is_taken(self, value):
        with pytest.raises(ValueError, match="category_k must be a k table or None"):
            _yes_settings(value)

    def test_settings_with_a_table_compare_and_hash_by_value(self):
        a, b, other = _yes_settings(), _yes_settings(make_k_table()), _yes_settings(
            make_k_table(0.7))
        assert a == b and hash(a) == hash(b)
        assert a != other and len({a, b, other}) == 2
        # Turning it off is a change of the toggle, as any other
        assert dataclasses.replace(a, category_k=None) != a
        # Shown by its digest, so the settings print on one short line
        assert f"category_k=KTable({a.category_k.digest}, 1 category, " in repr(a)
        assert "\n" not in repr(a) and len(repr(a)) < 500

    def test_the_seed_and_config_py_are_off(self):
        assert config.CATEGORY_K is None
        assert config.LIVE_DEFAULTS_SEED.category_k is None
        assert live_settings().category_k is None

    def test_live_settings_refuses_a_table_beside_config_py_s_other_values(self, monkeypatch):
        # config.py ships a 0-0.5 spread band, which a table holds at 0-1, so
        # the constant alone is refused, naming that toggle (a table read with
        # the held values: TestLiveSettings.test_live_settings_reads_config_at_call_time)
        monkeypatch.setattr(config, "CATEGORY_K", make_k_table())
        with pytest.raises(ValueError, match=re.escape(
                "; got spread_band (0.0, 0.5)")):
            live_settings()

    def test_the_k_rule_reads_the_run_s_k_while_off(self):
        settings = dataclasses.replace(config.LIVE_DEFAULTS_SEED, interval_discount=0.6)
        for category, spread in (("Politics", 0.25), (None, None), ("Economics", 0.0)):
            assert config.pair_interval_discount(settings, category, spread, gap_days=None) == 0.6

    def test_the_k_rule_reads_the_table_while_on(self):
        settings = _yes_settings(_varied_table())
        assert config.pair_interval_discount(settings, "Politics", 0.25, gap_days=None) == 0.3
        assert config.pair_interval_discount(settings, "Politics", 0.1, gap_days=None) == 0.5
        assert config.pair_interval_discount(settings, "Politics", 0.7, gap_days=None) == 1.0
        assert config.pair_interval_discount(settings, "Economics", 0.25, gap_days=None) == 0.6
        assert config.pair_interval_discount(settings, "Sports", 0.95, gap_days=None) == 0.65
        # No category, or no usable mid spread: no k, so nothing is sized or trimmed
        assert config.pair_interval_discount(settings, None, 0.25, gap_days=None) is None
        assert config.pair_interval_discount(settings, "Politics", 0.0, gap_days=None) is None
        assert config.pair_interval_discount(settings, "Politics", None, gap_days=None) is None

    @pytest.mark.parametrize("gap_days", [0, 7, 8, 30, 31, None])
    def test_the_days_between_the_deadlines_change_no_k(self, gap_days):
        # The run's k, a table's and a model's are each read without them, so
        # days that cannot be read change nothing
        for settings, category, model_p in (
                (config.LIVE_DEFAULTS_SEED, None, None),
                (_yes_settings(_varied_table()), "Politics", None),
                (_model_settings(), None, 0.8)):
            for read in (config.pair_interval_discount, config.pair_k_text):
                assert read(settings, category, 0.25, model_p=model_p, gap_days=gap_days) == (
                    read(settings, category, 0.25, model_p=model_p, gap_days=4))
            assert config.held_pair_kelly_prob(
                "time_series", *self._BAND_1, settings=settings, category=category,
                model_p=model_p, gap_days=gap_days) == config.held_pair_kelly_prob(
                "time_series", *self._BAND_1, settings=settings, category=category,
                model_p=model_p, gap_days=4)

    def test_a_caller_that_leaves_the_days_out_is_an_error(self):
        # They have no default, so no caller can read a k without naming them
        for read in (config.pair_interval_discount, config.pair_k_text):
            with pytest.raises(TypeError, match="gap_days"):
                read(config.LIVE_DEFAULTS_SEED, None, 0.25)
        with pytest.raises(TypeError, match="gap_days"):
            config.held_pair_kelly_prob("time_series", *self._BAND_1, model_p=None,
                                        settings=config.LIVE_DEFAULTS_SEED, category=None)

    # Four asks whose mid spread is 0.25 (band 0.2-0.4) and four whose is 0.45
    # (band 0.4-0.6): A's midpoint 0.30, B's 0.55 or 0.75
    _BAND_1 = (0.30, 0.70, 0.55, 0.45)
    _BAND_2 = (0.30, 0.70, 0.75, 0.25)

    def test_a_held_pair_s_chance_is_read_at_its_own_k(self):
        assert config.time_series_mid_spread(*self._BAND_1) == pytest.approx(0.25)
        assert config.time_series_mid_spread(*self._BAND_2) == pytest.approx(0.45)
        off = dataclasses.replace(config.LIVE_DEFAULTS_SEED, interval_discount=0.6)
        assert config.held_pair_kelly_prob("time_series", *self._BAND_1, settings=off,
                                           category="Politics", model_p=None, gap_days=None) == (
            config.held_pair_win_prob("time_series", *self._BAND_1, 0.6))
        on = _yes_settings(_varied_table())
        # The band the k comes from is the band of these same four asks
        for asks, category, k in ((self._BAND_1, "Politics", 0.3),
                                  (self._BAND_2, "Politics", 0.9),
                                  (self._BAND_1, "Economics", 0.6),
                                  (self._BAND_2, "Sports", 0.7)):
            assert config.held_pair_kelly_prob("time_series", *asks, settings=on,
                                               category=category, model_p=None, gap_days=None) == (
                config.held_pair_win_prob("time_series", *asks, k)), (asks, category)
        # No category: no k, so no chance; nor for a pair the model cannot read
        assert config.held_pair_kelly_prob("time_series", *self._BAND_1, settings=on,
                                           category=None, model_p=None, gap_days=None) is None
        assert config.held_pair_kelly_prob("same_title", *self._BAND_1, settings=on,
                                           category="Politics", model_p=None, gap_days=None) is None
        assert config.held_pair_kelly_prob("time_series", 0.30, 0.60, 0.55, 0.45,
                                           settings=on, category="Politics",
                                           model_p=None, gap_days=None) is None

    @pytest.mark.parametrize("pair_type, asks", [
        # A pair of another type, at quotes a time-series pair could read
        ("same_title", _BAND_1),
        # A quote that is not a finite number, turned away before any mid
        # spread is worked out
        ("time_series", (math.nan, 0.70, 0.55, 0.45)),
        ("time_series", (0.30, 0.70, math.inf, 0.45)),
        ("time_series", (0.30, -math.inf, 0.55, 0.45)),
        # Quotes a time-series pair reads, and a crossed book it refuses
        ("time_series", _BAND_1),
        ("time_series", (0.30, 0.60, 0.55, 0.45)),
    ])
    def test_with_per_category_k_off_it_is_held_pair_win_prob_at_the_run_s_k(
        self, pair_type, asks,
    ):
        off = dataclasses.replace(config.LIVE_DEFAULTS_SEED, interval_discount=0.6)
        for category in ("Politics", None):
            assert config.held_pair_kelly_prob(pair_type, *asks, settings=off,
                                               category=category, model_p=None, gap_days=None) == (
                config.held_pair_win_prob(pair_type, *asks, 0.6)), (pair_type, asks)
        # With it on, a pair it turns away reads as no chance, never a crash
        if pair_type != "time_series" or not all(map(math.isfinite, asks)):
            assert config.held_pair_kelly_prob(pair_type, *asks,
                                               settings=_yes_settings(_varied_table()),
                                               category="Politics", model_p=None,
                                               gap_days=None) is None

    def test_a_k_of_zero_from_a_cell_reads_as_a_sure_pay(self):
        # A cell may measure no in-between mass at all; the run's k never is 0
        zero = make_k_table(0.0)
        assert config.held_pair_kelly_prob("time_series", *self._BAND_1,
                                           settings=_yes_settings(zero),
                                           category="Politics", model_p=None, gap_days=None) == 1.0

    def test_the_toggle_values_are_what_json_can_hold(self):
        table = _varied_table()
        settings = _yes_settings(table, interval_discount=0.6)
        values = config.live_toggle_values(settings)
        assert list(values) == list(config.LIVE_TOGGLE_FIELDS)
        assert values["spread_band"] == [0.0, 1.0]
        assert values["category_k"] == config.k_table_to_json(table)
        assert values["interval_discount"] == 0.6 and values["rebalance"] is True
        json.dumps(values, allow_nan=False)
        named = dataclasses.replace(config.LIVE_DEFAULTS_SEED, exclude_categories=("Sports",),
                                    exclude_tags=("Basketball", "Soccer"))
        off = config.live_toggle_values(named)
        assert off["exclude_categories"] == ["Sports"]
        assert off["exclude_tags"] == ["Basketball", "Soccer"] and off["category_k"] is None


class TestPairKText:
    """config.pair_k_text: the one wording of the k per-category k gives a
    pair and where that k came from, which the sizer's "No size fits" line
    (strategy._log_no_size) and a live Kelly trim's check line
    (seller._trim_one) both print. It names the k the k rule reads
    (pair_interval_discount) to two decimals, the category as Python writes
    text (quotes included), the band of the mid spread, and one of four
    sources; it is None whenever the rule gives no k, and while the mode is
    off, so a line of a run at its one k names no k and no source."""

    _ON = _yes_settings(_varied_table())

    @pytest.mark.parametrize("category, mid_spread, text", [
        # Politics' own k-hat in the band of 0.2 to 0.4
        ("Politics", 0.25, "k 0.30 ('Politics' in band 0.2-0.4: the cell's own k)"),
        # Its own k-hat of 1.5, held at 1
        ("Politics", 0.7, "k 1.00 ('Politics' in band 0.6-0.8: the cell's own k)"),
        # Five candidates in the lowest band, under the 12 a cell needs
        ("Politics", 0.1, "k 0.50 ('Politics' in band 0-0.2: the band's k, as the cell "
                          "holds too few candidates)"),
        ("Sports", 0.45, "k 0.70 ('Sports' in band 0.4-0.6: the band's k, as the cell "
                         "holds too few candidates)"),
        # A category the table has no row for reads each band's own k
        ("Economics", 0.25, "k 0.60 ('Economics' in band 0.2-0.4: the band's k, as the "
                            "table has no row for this category)"),
        ("Economics", 0.1, "k 0.50 ('Economics' in band 0-0.2: the band's k, as the table "
                           "has no row for this category)"),
        # The top band holds no candidate, so every cell in it without its own
        # k reads the overall k, a category's row or not
        ("Politics", 0.95, "k 0.65 ('Politics' in band 0.8-1: the overall k, as the band "
                           "holds no candidates)"),
        ("Economics", 0.95, "k 0.65 ('Economics' in band 0.8-1: the overall k, as the band "
                            "holds no candidates)"),
        # A mid spread on a band's lower edge is in that band, and one of $1 in the top one
        ("Politics", 0.2, "k 0.30 ('Politics' in band 0.2-0.4: the cell's own k)"),
        ("Politics", 0.4, "k 0.90 ('Politics' in band 0.4-0.6: the cell's own k)"),
        ("Politics", 1.0, "k 0.65 ('Politics' in band 0.8-1: the overall k, as the band "
                          "holds no candidates)"),
    ])
    def test_each_source_is_worded_with_the_k_the_rule_reads(self, category, mid_spread, text):
        assert config.pair_k_text(self._ON, category, mid_spread, gap_days=None) == text
        # The k it names is the one the pair is sized and trimmed at
        k = config.pair_interval_discount(self._ON, category, mid_spread, gap_days=None)
        assert text.startswith(f"k {k:.2f} (")

    def test_a_categorys_own_cell_outranks_a_band_with_no_candidates(self):
        # Politics measured its own k in the top band, which as a whole holds
        # none (its own cell is what the rule reads there); a category with
        # no row still reads the overall k in it
        cells = (("Politics", _VARIED_POLITICS[:4] + (_own(40, 0.3),)),
                 ("Sports", _VARIED_SPORTS))
        settings = _yes_settings(_varied_table(cells=cells))
        assert settings.category_k.bands[4].source == "overall"
        assert config.pair_k_text(settings, "Politics", 0.95, gap_days=None) == (
            "k 0.30 ('Politics' in band 0.8-1: the cell's own k)")
        assert config.pair_k_text(settings, "Economics", 0.95, gap_days=None) == (
            "k 0.65 ('Economics' in band 0.8-1: the overall k, as the band holds no "
            "candidates)")

    def test_the_k_is_rounded_to_two_places_and_the_category_quoted_as_python_writes_it(self):
        # A name with an apostrophe is written in double quotes, so the line
        # always shows where the name starts and ends
        cells = (("Pop Culture's", (_own(40, 0.617),) * config.CATEGORY_K_BAND_COUNT),
                 ("Politics", (_own(40, 0.0),) * config.CATEGORY_K_BAND_COUNT))
        settings = _yes_settings(_varied_table(cells=cells))
        assert config.pair_k_text(settings, "Pop Culture's", 0.25, gap_days=None) == (
            "k 0.62 (\"Pop Culture's\" in band 0.2-0.4: the cell's own k)")
        # A k of 0 (a sure win) is a k, never no k
        assert config.pair_k_text(settings, "Politics", 0.25, gap_days=None) == (
            "k 0.00 ('Politics' in band 0.2-0.4: the cell's own k)")

    @pytest.mark.parametrize("category, mid_spread", [
        # No category: the rule gives no k
        (None, 0.25),
        # No usable mid spread, one of 0 or one below 0: no band, so no k
        ("Politics", None), ("Politics", 0.0), ("Politics", -0.1),
    ])
    def test_no_k_is_no_text(self, category, mid_spread):
        assert config.pair_interval_discount(self._ON, category, mid_spread, gap_days=None) is None
        assert config.pair_k_text(self._ON, category, mid_spread, gap_days=None) is None

    def test_with_per_category_k_off_there_is_no_text(self):
        # The run's one k is no source to name: a run with the mode off names
        # no k in its lines, whatever the pair's category or mid spread
        off = dataclasses.replace(config.LIVE_DEFAULTS_SEED, interval_discount=0.6)
        for category, mid_spread in (("Politics", 0.25), ("Economics", 0.95), (None, None)):
            assert config.pair_k_text(off, category, mid_spread, gap_days=None) is None


class TestPerCategoryKSavedFile:
    """The saved live defaults with per-category k: a table is saved inside
    live_defaults.json and read back equal, a file saved with it off holds no
    key for it, a damaged table is refused naming the file, and
    stage_live_defaults runs save_live_defaults' own check without writing."""

    def test_a_yes_file_reads_back_equal(self):
        settings = _yes_settings(_varied_table())
        saved = config.save_live_defaults(settings, source="a note")
        assert saved == settings and saved.category_k == _varied_table()
        assert config.read_saved_live_defaults() == settings
        text = config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8")
        # The table is written last, on its own line, after the held values
        assert '    "buy_min_days_to_close": null,\n    "category_k": {"format": ' in text
        assert text.endswith("}\n  }\n}\n")
        assert json.loads(text)["settings"]["category_k"] == config.k_table_to_json(
            _varied_table())

    def test_a_no_file_holds_no_category_k_key(self):
        for settings in (config.LIVE_DEFAULTS_SEED, TestSavedLiveDefaults._SETTINGS):
            config.save_live_defaults(settings, source="")
            assert "category_k" not in config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8")
            assert config.read_saved_live_defaults().category_k is None

    def test_a_file_saying_null_reads_off(self):
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(_with_toggles(category_k=None)))
        assert config.read_saved_live_defaults() == _SEED_REBALANCE_OFF

    @staticmethod
    def _yes_record(table) -> dict:
        """
        Build a saved record with per-category k on: the held values fixed, the table as given.

        Args:
            table: The "category_k" value, as JSON holds it.

        Returns:
            dict: The record, ready for json.dumps.
        """
        return _with_toggles(spread_band=[0.0, 1.0], buy_min_days_to_close=None,
                             category_k=table)

    def test_a_hand_written_yes_record_reads_as_its_table(self):
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(self._yes_record(
            config.k_table_to_json(_varied_table()))))
        assert config.read_saved_live_defaults() == _yes_settings(_varied_table(),
                                                                  rebalance=False)

    @pytest.mark.parametrize("damage, words", [
        (lambda o: o["cells"]["Politics"][1].update(k=1.5), "k must be a finite number"),
        (lambda o: o.pop("bands"), 'lacks "bands"'),
        (lambda o: o.update(format="k-table-v2"), '"format" must be'),
        (lambda o: o["cells"]["Politics"][0].update(k=0.45), "a band cell's k must be"),
        (lambda o: o["cells"].update(Sports=o["cells"]["Politics"][:3]), "must be a list of 5"),
    ], ids=["a k over 1", "no bands", "another format", "a band cell off its band's k",
            "a short row"])
    def test_a_damaged_table_is_refused_naming_the_file(self, damage, words):
        obj = config.k_table_to_json(_varied_table())
        damage(obj)
        path = config.LIVE_DEFAULTS_FILE
        path.write_bytes(_text(self._yes_record(obj)))
        with pytest.raises(config.LiveDefaultsError, match=re.escape(words)) as err:
            config.read_saved_live_defaults()
        assert str(err.value).startswith(f"{path}: ")
        assert '"category_k": ' in str(err.value)
        assert not isinstance(err.value, config.LiveDefaultsOutdated)

    @pytest.mark.parametrize("value, words", [
        (True, "a k table must be an object, got true or false"),
        ([1, 2], "a k table must be an object, got a list"),
        ("k-table-v1", "a k table must be an object, got a string"),
        (0.8, "a k table must be an object, got a number"),
    ])
    def test_a_table_of_another_json_type_is_refused(self, value, words):
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(self._yes_record(value)))
        with pytest.raises(config.LiveDefaultsError, match=re.escape(words)):
            config.read_saved_live_defaults()

    def test_a_table_beside_other_values_is_refused(self):
        # _valid_record's band 0-0.5, and its missing "Skip if closing within" (7 days)
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(_with_toggles(
            category_k=config.k_table_to_json(_varied_table()))))
        with pytest.raises(config.LiveDefaultsError, match=re.escape(
                "; got spread_band (0.0, 0.5), buy_min_days_to_close 7")):
            config.read_saved_live_defaults()

    def test_an_outdated_file_with_a_table_gets_no_proposal(self):
        # No version that saved a retired setting had per-category k: the file
        # says two things at once
        err = _outdated(_text(_older_toggles(
            add_to_held_pairs=True, trim_to_kelly=True, spread_band=[0.0, 1.0],
            buy_min_days_to_close=None, category_k=config.k_table_to_json(_varied_table()))))
        assert err.proposal is None
        assert ("it also holds a per-category k table (category_k), which no version saved "
                "beside add_to_held_pairs, trim_to_kelly, same_title_size_cap") in str(err)

    def test_an_outdated_file_saying_null_reads_it_off(self):
        # A null category_k is per-category k off, as in any saved file
        err = _outdated(_text(_older_toggles(add_to_held_pairs=True, trim_to_kelly=True,
                                             category_k=None)))
        assert err.proposal == config.LIVE_DEFAULTS_SEED
        assert err.proposal.category_k is None

    @staticmethod
    def _largest_table() -> config.KTable:
        """
        Build the largest table KTable takes: as many categories as fit, then a padded line.

        Returns:
            config.KTable: A table whose compact JSON is exactly K_TABLE_MAX_BYTES.
        """
        names: list[str] = []
        table = make_k_table(categories=())
        while True:
            try:
                bigger = make_k_table(categories=(*names, f"C{len(names):04d}"))
            except ValueError:
                break
            names.append(f"C{len(names):04d}")
            table = bigger
        room = config.K_TABLE_MAX_BYTES - len(config.k_table_text(table))
        return make_k_table(categories=tuple(names), built_from="test table" + "x" * room)

    def test_the_largest_allowed_table_saves(self):
        table = self._largest_table()
        assert len(config.k_table_text(table)) == config.K_TABLE_MAX_BYTES
        assert len(table.cells) > 50
        # A byte more is refused when built, so no table is too large to pass on
        with pytest.raises(ValueError, match="over the"):
            dataclasses.replace(table, built_from=table.built_from + "x")
        settings = _yes_settings(table, size_cap=1.0)
        assert config.save_live_defaults(settings, source="a note") == settings
        assert config.read_saved_live_defaults() == settings
        assert len(config.LIVE_DEFAULTS_FILE.read_bytes()) <= config.LIVE_DEFAULTS_MAX_BYTES
        assert config.load_k_table_json(config.k_table_text(table)) == table

    @pytest.mark.parametrize("changes, source, words", [
        ({"exclude_categories": ("Sports​",)}, "", "printable"),
        ({"exclude_tags": ("Basket‮ball",)}, "", "printable"),
        ({"exclude_categories": tuple(f"Category {i:05d}" for i in range(5000))}, "",
         f"over {config.LIVE_DEFAULTS_MAX_BYTES} bytes"),
        ({}, "two\nlines", "source"),
    ], ids=["zero-width category", "text-direction tag", "a filter over the size limit",
            "a source of two lines"])
    def test_stage_refuses_exactly_what_save_refuses_and_writes_nothing(
            self, monkeypatch, changes, source, words):
        monkeypatch.setattr(config, "datetime", _FrozenDatetime)
        renamed = []
        monkeypatch.setattr(os, "replace", lambda src, dst: renamed.append(src))
        bad = dataclasses.replace(TestSavedLiveDefaults._SETTINGS, **changes)
        with pytest.raises(config.LiveDefaultsError, match=re.escape(words)) as staged:
            config.stage_live_defaults(bad, source=source)
        with pytest.raises(config.LiveDefaultsError) as saved:
            config.save_live_defaults(bad, source=source)
        assert str(staged.value) == str(saved.value)
        assert str(staged.value).startswith(f"{config.LIVE_DEFAULTS_FILE}: not saved: ")
        assert renamed == [] and _only(config.LIVE_DEFAULTS_FILE.parent) == []

    def test_stage_refuses_settings_that_would_read_back_differently(self, monkeypatch):
        real_text = config._saved_text
        # A renderer that drops the table: the text would read back with it off
        monkeypatch.setattr(config, "_saved_text", lambda record: real_text(
            {**record, "settings": {k: v for k, v in record["settings"].items()
                                    if k != "category_k"}}))
        for check in (config.stage_live_defaults, config.save_live_defaults):
            with pytest.raises(config.LiveDefaultsError,
                               match="not saved: it would read back as"):
                check(_yes_settings(), source="")
        assert _only(config.LIVE_DEFAULTS_FILE.parent) == []

    def test_stage_accepts_what_save_accepts_and_writes_nothing(self, monkeypatch):
        monkeypatch.setattr(config, "datetime", _FrozenDatetime)
        for settings in (_yes_settings(_varied_table()), config.LIVE_DEFAULTS_SEED):
            staged = config.stage_live_defaults(settings, source="a note")
            assert staged == settings
            assert staged.origin == ("live_defaults.json, saved 2026-09-27T21:05:13Z "
                                     "from a note")
            assert _only(config.LIVE_DEFAULTS_FILE.parent) == []
        # A file already in place is left exactly as it was
        config.save_live_defaults(config.LIVE_DEFAULTS_SEED, source="")
        before = config.LIVE_DEFAULTS_FILE.read_bytes()
        config.stage_live_defaults(_yes_settings(), source="")
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == before

    def test_save_runs_the_one_save_check(self, monkeypatch):
        # One definition: refusing in the shared check refuses both, before
        # anything is written
        def refuse(settings, source):
            """
            Refuse every save.

            Args:
                settings (LiveSettings): Ignored.
                source (str): Ignored.

            Raises:
                config.LiveDefaultsError: Always.
            """
            raise config.LiveDefaultsError("refused by the one check")

        monkeypatch.setattr(config, "_staged_live_defaults", refuse)
        for check in (config.stage_live_defaults, config.save_live_defaults):
            with pytest.raises(config.LiveDefaultsError, match="refused by the one check"):
                check(config.LIVE_DEFAULTS_SEED, source="")
        assert _only(config.LIVE_DEFAULTS_FILE.parent) == []


def _outdated(data: bytes) -> config.LiveDefaultsOutdated:
    """
    Write data as the saved file and return the refusal its read raises.

    Args:
        data (bytes): The file's bytes.

    Returns:
        config.LiveDefaultsOutdated: What read_saved_live_defaults raised.
    """
    config.LIVE_DEFAULTS_FILE.write_bytes(data)
    with pytest.raises(config.LiveDefaultsOutdated) as err:
        config.read_saved_live_defaults()
    return err.value


class TestModelPin:
    """config.ModelPin, the one trained model file a run in model mode trades
    with: a kind of MODEL_KINDS, a bare file name of MODEL_FILE_PATTERN's form
    tied to the kind and the digest's first 8 digits, and a SHA-256 of 64
    lower-case hex digits, each exactly a str; anything else is refused."""

    def test_a_valid_pin_builds_and_compares_by_value(self):
        pin = _pin()
        assert (pin.kind, pin.file, pin.digest) == ("xgboost", _PIN_FILE, _PIN_DIGEST)
        assert pin == _pin() and hash(pin) == hash(_pin())
        assert pin != _pin(file="xgboost-20261217T093000Z-1a2b3c4d.joblib")
        for kind in config.MODEL_KINDS:
            assert _pin(kind=kind, file=f"{kind}-20261216T093000Z-1a2b3c4d.joblib").kind == kind

    def test_the_file_pattern_is_built_from_the_kinds_with_named_groups(self):
        pattern = config.MODEL_FILE_PATTERN
        assert set(pattern.groupindex) == {"kind", "moment", "prefix"}
        match = pattern.fullmatch(_PIN_FILE)
        assert (match["kind"], match["moment"], match["prefix"]) == (
            "xgboost", "20261216T093000Z", "1a2b3c4d")
        # Every kind, and nothing else, is a kind the pattern takes
        for kind in config.MODEL_KINDS:
            assert pattern.fullmatch(f"{kind}-20261216T093000Z-1a2b3c4d.joblib")
        for name in ("lasso-20261216T093000Z-1a2b3c4d.joblib",
                     "xgboost-20261216T093000Z-1a2b3c4d.joblib.bak",
                     "models/xgboost-20261216T093000Z-1a2b3c4d.joblib",
                     "xgboost-20261216T093000Z-1A2B3C4D.joblib",
                     "xgboost-2026121T093000Z-1a2b3c4d.joblib"):
            assert pattern.fullmatch(name) is None, name
        # ASCII digits only: Unicode digits (which \d would take) are refused
        arabic = "".join(chr(0x0660 + int(d)) for d in "20261216")
        assert pattern.fullmatch(f"xgboost-{arabic}T093000Z-1a2b3c4d.joblib") is None

    @pytest.mark.parametrize("changes, words", [
        ({"kind": "lasso"}, "kind must be one of logit, random_forest, xgboost, "
                            "neural_network"),
        ({"kind": "XGBoost"}, "kind must be one of"),
        ({"digest": _PIN_DIGEST.upper()}, "digest must be 64 lower-case hex digits"),
        ({"digest": _PIN_DIGEST[:-1]}, "digest must be 64 lower-case hex digits"),
        ({"digest": _PIN_DIGEST + "0"}, "digest must be 64 lower-case hex digits"),
        ({"digest": "1a2b3c4d" + "g" * 56}, "digest must be 64 lower-case hex digits"),
        ({"file": "models/" + _PIN_FILE}, "file must be a bare file name"),
        ({"file": "..\\" + _PIN_FILE}, "file must be a bare file name"),
        ({"file": "." + _PIN_FILE}, "file must be a bare file name"),
        ({"file": "logit-20261216T093000Z-1a2b3c4d.joblib"}, "file must be named xgboost-"),
        ({"file": "xgboost-20261216T093000Z-1a2b3c4e.joblib"}, "file must be named xgboost-"),
        ({"file": "xgboost-20261216T0930Z-1a2b3c4d.joblib"}, "file must be named xgboost-"),
        ({"file": "xgboost-20261216T093000Z-1a2b3c4d.pkl"}, "file must be named xgboost-"),
        ({"file": ""}, "file must be named xgboost-"),
    ])
    def test_a_broken_rule_is_refused_by_name(self, changes, words):
        with pytest.raises(ValueError, match=re.escape(words)):
            _pin(**changes)

    class _Text(str):
        """A str subclass: text that is not exactly a str."""

    @pytest.mark.parametrize("field", ["kind", "file", "digest"])
    @pytest.mark.parametrize("value", [None, True, 7, b"xgboost", MagicMock()])
    def test_a_field_that_is_not_text_is_refused(self, field, value):
        with pytest.raises(ValueError, match=re.escape(f"a model pin's {field} must be text")):
            _pin(**{field: value})

    def test_a_str_subclass_is_refused(self):
        for field, value in (("kind", "xgboost"), ("file", _PIN_FILE), ("digest", _PIN_DIGEST)):
            with pytest.raises(ValueError, match="must be text"):
                _pin(**{field: self._Text(value)})

    def test_the_json_object_round_trips_exactly(self):
        pin = _pin()
        obj = config.model_pin_to_json(pin)
        assert obj == {"kind": "xgboost", "file": _PIN_FILE, "digest": _PIN_DIGEST}
        assert list(obj) == ["kind", "file", "digest"]
        assert config.model_pin_from_obj(obj) == pin
        assert config.model_pin_from_json(json.dumps(obj)) == pin
        assert config.model_pin_from_json(json.dumps(obj, separators=(",", ":"))) == pin

    @pytest.mark.parametrize("obj, words", [
        ([_PIN_DIGEST], "a model pin must be an object"),
        ("xgboost", "a model pin must be an object"),
        (None, "a model pin must be an object"),
        ({"kind": "xgboost", "file": _PIN_FILE}, "digest"),
        ({"kind": "xgboost", "file": _PIN_FILE, "digest": _PIN_DIGEST, "extra": 1}, "extra"),
        ({"kind": "xgboost", "file": _PIN_FILE, "digest": None},
         "the model pin's \"digest\" must be a string"),
        ({"kind": True, "file": _PIN_FILE, "digest": _PIN_DIGEST},
         "the model pin's \"kind\" must be a string"),
        ({"kind": "xgboost", "file": 7, "digest": _PIN_DIGEST},
         "the model pin's \"file\" must be a string"),
        ({"kind": "lasso", "file": _PIN_FILE, "digest": _PIN_DIGEST}, "kind must be one of"),
    ])
    def test_the_object_reader_is_strict(self, obj, words):
        with pytest.raises(ValueError, match=re.escape(words)):
            config.model_pin_from_obj(obj)

    @pytest.mark.parametrize("text, words", [
        ("not json", "Expecting value"),
        ('{"kind": "xgboost", "kind": "logit", "file": "f", "digest": "d"}',
         "the key 'kind' is given twice"),
        ('{"kind": NaN, "file": "f", "digest": "d"}', "NaN is not a number a model pin may hold"),
        ('{"kind": "xgboost", "file": "f", "digest": -Infinity}',
         "-Infinity is not a number a model pin may hold"),
        ("[" * 100_000 + "]" * 100_000, "nested too deeply"),
    ])
    def test_the_text_reader_refuses_what_is_not_one_pin(self, text, words):
        with pytest.raises(ValueError, match=re.escape(words)):
            config.model_pin_from_json(text)

    @pytest.mark.parametrize("text", [None, b"{}", 7])
    def test_the_text_reader_takes_text_only(self, text):
        with pytest.raises(ValueError, match="must be given as JSON text"):
            config.model_pin_from_json(text)


class TestModelIntervalDiscount:
    """config.model_interval_discount: the k at which the time-series forecast
    (1 - k x mid spread) equals a model's chance, the chance first held within
    MODEL_PROBABILITY_BOUNDS; None for anything that is not exactly a finite
    float or int, and for a mid spread not above PRICE_EPSILON."""

    @pytest.mark.parametrize("p, mid", [(0.83, 0.12), (0.5, 0.5), (0.999, 0.01), (0.2, 0.3),
                                        (0.001, 0.9), (1, 0.4), (0.7, 1)])
    def test_the_forecast_at_the_k_is_the_chance(self, p, mid):
        k = config.model_interval_discount(p, mid)
        assert k > 0
        # A chance of 1 is held at 99.9%: the forecast is never a sure pay
        held = min(0.999, max(0.001, p))
        assert config.time_series_profit_prob(mid, k) == pytest.approx(held, abs=1e-12)

    def test_the_chance_is_held_within_its_bounds(self):
        assert config.MODEL_PROBABILITY_BOUNDS == (0.001, 0.999)
        for p, held in ((0.0, 0.001), (-3.0, 0.001), (0.0005, 0.001), (1.0, 0.999),
                        (2.5, 0.999), (0.9995, 0.999)):
            k = config.model_interval_discount(p, 0.25)
            assert k == pytest.approx((1.0 - held) / 0.25)
            assert config.time_series_profit_prob(0.25, k) == pytest.approx(held, abs=1e-12)

    def test_the_k_has_no_upper_limit(self):
        # A chance at or below the pair's cost at the mid prices gives a k of
        # 1 or more: such a pair is never bought, and a held one is trimmed at p
        assert config.model_interval_discount(0.6, 0.3) == pytest.approx(4 / 3)
        assert config.model_interval_discount(0.001, 0.01) == pytest.approx(99.9)

    @pytest.mark.parametrize("p, mid", [
        (0.8, 0.0), (0.8, config.PRICE_EPSILON), (0.8, -0.1), (0.8, None), (None, 0.2),
        (math.nan, 0.2), (0.8, math.nan), (math.inf, 0.2), (0.8, math.inf), (-math.inf, 0.2),
        (True, 0.2), (0.8, True), (False, 0.2),
        (np.float64(0.8), 0.2), (0.8, np.float64(0.2)), (np.float32(0.8), 0.2),
        (np.int64(1), 0.2), ("0.8", 0.2), (0.8, "0.2"), (MagicMock(), 0.2), (0.8, MagicMock()),
        (Fraction(4, 5), 0.2), (Decimal("0.8"), 0.2),
    ])
    def test_anything_but_a_finite_float_or_int_and_a_positive_spread_is_no_k(self, p, mid):
        assert config.model_interval_discount(p, mid) is None

    @pytest.mark.parametrize("p, mid", [(10 ** 400, 0.2), (-(10 ** 400), 0.2), (0.8, 10 ** 400)])
    def test_an_int_too_large_to_be_a_float_is_no_k_never_an_error(self, p, mid):
        # math.isfinite raises OverflowError on such an int: it must read as
        # no chance, so a trim or a purchase passes on the pair rather than
        # stopping the run's other pairs
        assert config.model_interval_discount(p, mid) is None
        on = _model_settings()
        assert config.pair_interval_discount(on, None, mid, model_p=p, gap_days=None) is None
        if p != 0.8:
            # A trim reads the mid spread of its own four asks: the score alone decides
            assert config.held_pair_kelly_prob("time_series", 0.40, 0.60, 0.70, 0.35,
                                               settings=on, category=None, model_p=p,
                                               gap_days=None) is None
        assert config.model_chance_text(p, mid) is None
        assert config.pair_k_text(on, None, mid, model_p=p, gap_days=None).startswith(
            "model XGBoost 1a2b3c4d: no usable score (p ")


class TestQuotesHeld:
    """config.quotes_held, model mode's one 2-cent test: each of a pair's four
    asks, and its mid spread, within MODEL_MAX_QUOTE_DRIFT of the model row's;
    a NO ask above 0.99 reads as 0.99 on both sides; anything it cannot read
    fails it, and it never raises. config.quote_drift, the largest of those
    five moves, which it tests, reads alike and gives None for what it cannot
    read."""

    _ROW = (0.30, 0.70, 0.60, 0.40)

    def test_the_drift_is_the_largest_of_the_five_moves(self):
        assert config.quote_drift(self._ROW, self._ROW) == 0.0
        # A 3c move in B's YES ask moves the mid spread 1.5c: the ask's move is the largest
        assert config.quote_drift(self._ROW, (0.30, 0.70, 0.63, 0.40)) == pytest.approx(0.03)
        # Every ask 2c away, the mid spread 4c: the mid spread's move is the largest
        assert config.quote_drift(self._ROW, (0.32, 0.68, 0.58, 0.42)) == pytest.approx(0.04)
        # A missing bid reads alike on both sides
        assert config.quote_drift((0.30, 0.99, 0.60, 0.40), (0.30, 1.0, 0.60, 0.40)) == 0.0

    @pytest.mark.parametrize("bad", [None, (0.3, math.nan, 0.6, 0.4), (0.3, 0.7, 0.6),
                                     "0.3,0.7,0.6,0.4", (0.3, True, 0.6, 0.4), MagicMock()])
    def test_the_drift_of_quotes_it_cannot_read_is_none(self, bad):
        assert config.quote_drift(self._ROW, bad) is None
        assert config.quote_drift(bad, self._ROW) is None

    def test_the_drift_allowed_is_two_cents(self):
        assert config.MODEL_MAX_QUOTE_DRIFT == 0.02
        assert config.quotes_held(self._ROW, self._ROW)
        assert config.quotes_held(self._ROW, list(self._ROW))

    @pytest.mark.parametrize("index", range(4))
    @pytest.mark.parametrize("cents", [-3, 3])
    def test_a_three_cent_move_in_any_one_ask_fails(self, index, cents):
        live = list(self._ROW)
        live[index] = round(live[index] + cents / 100, 2)
        assert not config.quotes_held(self._ROW, tuple(live))
        assert not config.quotes_held(tuple(live), self._ROW)

    @pytest.mark.parametrize("index", range(4))
    @pytest.mark.parametrize("cents", [-2, -1, 1, 2])
    def test_a_move_of_two_cents_or_less_in_one_ask_passes(self, index, cents):
        # A 2c move in one ask moves the mid spread by 1c, so both checks pass,
        # a move of exactly 2 cents included despite float noise
        live = list(self._ROW)
        live[index] = live[index] + cents / 100
        assert config.quotes_held(self._ROW, tuple(live))

    def test_the_mid_spread_is_checked_too(self):
        # Every ask within 2c, but the mid spread 4c off: the score is not used
        live = (0.32, 0.68, 0.58, 0.42)
        assert all(abs(a - b) <= 0.02 + config.PRICE_EPSILON
                   for a, b in zip(self._ROW, live, strict=True))
        assert config.time_series_mid_spread(*self._ROW) == pytest.approx(0.30)
        assert config.time_series_mid_spread(*live) == pytest.approx(0.26)
        assert not config.quotes_held(self._ROW, live)

    def test_a_missing_bid_reads_alike_on_both_sides(self):
        # A market with no YES bid: a NO ask of 1.0 on a live book, 0.99 in a candle
        assert config.CANDLE_NO_ASK_CEILING == 0.99
        assert config.quotes_held((0.30, 0.99, 0.60, 0.40), (0.30, 1.0, 0.60, 0.40))
        assert config.quotes_held((0.30, 0.70, 0.60, 0.99), (0.30, 0.70, 0.60, 1.0))
        assert config.quotes_held((0.30, 0.99, 0.60, 0.99), (0.30, 1.0, 0.60, 1.0))
        # ... but a real 0.96 NO ask is 3c from the ceiling
        assert not config.quotes_held((0.30, 0.96, 0.60, 0.40), (0.30, 1.0, 0.60, 0.40))

    @pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf, None, True, "0.30",
                                     MagicMock(), [0.3]])
    @pytest.mark.parametrize("index", range(4))
    def test_an_ask_that_is_not_a_finite_number_fails_either_side(self, bad, index):
        quotes = list(self._ROW)
        quotes[index] = bad
        assert config.quotes_held(self._ROW, tuple(quotes)) is False
        assert config.quotes_held(tuple(quotes), self._ROW) is False

    @pytest.mark.parametrize("quotes", [None, (), (0.3, 0.7, 0.6), (0.3, 0.7, 0.6, 0.4, 0.1),
                                        "0.3,0.7,0.6,0.4", {0.3: 1}, MagicMock(), 0.3,
                                        iter((0.3, 0.7, 0.6, 0.4))])
    def test_a_side_that_is_not_four_asks_fails_and_never_raises(self, quotes):
        assert config.quotes_held(self._ROW, quotes) is False
        assert config.quotes_held(quotes, self._ROW) is False

    def test_a_numpy_ask_is_a_number(self):
        assert config.quotes_held(tuple(np.float64(q) for q in self._ROW), self._ROW)


class TestModelModeToggle:
    """LiveSettings.model, the model mode toggle: a ModelPin or None, with the
    toggles MODEL_FIXED_TOGGLES holds refused at any other value; the k rule,
    the k bound, the held-pair chance, the k text and the run's flags in
    model mode."""

    @pytest.mark.parametrize("changes, named", [
        ({"tier_floors": True}, "tier_floors"),
        ({"spread_band": (0.0, 0.5)}, "spread_band"),
        ({"sell_at": 0.85}, "sell_at"),
        ({"sell_at": 0.85, "sell_min_days": 3}, "sell_min_days"),
        ({"buy_min_days_to_close": 7}, "buy_min_days_to_close"),
        ({"category_k": make_k_table()}, "category_k"),
    ])
    def test_each_fixed_toggle_is_refused_by_name(self, changes, named):
        with pytest.raises(ValueError, match=re.escape(
                "model mode needs tier_floors False, spread_band (0.0, 1.0), sell_at None, "
                "sell_min_days None, buy_min_days_to_close None, category_k None, "
                "k_by_days None; got ")) as err:
            _model_settings(**changes)
        got = str(err.value).split("; got ", 1)[1]
        assert f"{named} " in got
        assert set(config.MODEL_FIXED_TOGGLES) == {
            "tier_floors", "spread_band", "sell_at", "sell_min_days",
            "buy_min_days_to_close", "category_k", "k_by_days"}

    def test_two_fixed_toggles_are_both_named(self):
        with pytest.raises(ValueError, match=re.escape(
                "; got tier_floors True, spread_band (0.2, 0.8)")):
            _model_settings(tier_floors=True, spread_band=(0.2, 0.8))

    def test_the_free_toggles_stay_free(self):
        for changes in ({"rebalance": True}, {"rebalance": True, "min_price_move": 0.10},
                        {"rebalance": True, "rebalance_min_days_to_maturity": 7},
                        {"rebalance": True, "rebalance_wait_days": 2},
                        {"interval_discount": 0.5}, {"size_cap": 0.35},
                        {"exclude_categories": ("Sports",)}, {"exclude_tags": ("Fed",)},
                        {"buy_min_days_to_close": 0}, {"spread_band": (0, 1)}):
            assert _model_settings(**changes).model == _pin()
        # "Skip if closing within" 0 is stored as off, as model mode needs
        assert _model_settings(buy_min_days_to_close=0).buy_min_days_to_close is None

    @pytest.mark.parametrize("value", [
        "a pin", {"kind": "xgboost", "file": _PIN_FILE, "digest": _PIN_DIGEST},
        ("xgboost", _PIN_FILE, _PIN_DIGEST), 0.8, True, MagicMock(spec=config.ModelPin)])
    def test_only_a_pin_or_none_is_taken(self, value):
        with pytest.raises(ValueError, match="model must be a model pin or None"):
            _model_settings(value)

    def test_settings_with_a_pin_compare_and_hash_by_value(self):
        a, b = _model_settings(), _model_settings(_pin())
        other = _model_settings(_pin(file="xgboost-20261217T093000Z-1a2b3c4d.joblib"))
        assert a == b and hash(a) == hash(b)
        assert a != other and len({a, b, other}) == 2
        assert dataclasses.replace(a, model=None) != a

    def test_the_seed_and_config_py_are_off(self):
        assert config.MODEL is None
        assert config.LIVE_DEFAULTS_SEED.model is None
        assert live_settings().model is None

    def test_live_settings_reads_model_at_call_time(self, monkeypatch):
        # config.py ships a 0-0.5 spread band, which model mode holds at 0-1,
        # so the constant alone is refused, naming that toggle
        monkeypatch.setattr(config, "MODEL", _pin())
        with pytest.raises(ValueError, match=re.escape("; got spread_band (0.0, 0.5)")):
            live_settings()
        monkeypatch.setattr(config, "TIME_SERIES_SPREAD_BAND", (0.0, 1.0))
        assert live_settings().model == _pin()

    def test_the_k_rule_reads_the_model_s_chance(self):
        on = _model_settings(interval_discount=0.6)
        for p, mid in ((0.83, 0.12), (0.4, 0.5), (0.999, 0.3)):
            k = config.pair_interval_discount(on, "Politics", mid, model_p=p, gap_days=None)
            assert k == config.model_interval_discount(p, mid)
            assert config.time_series_profit_prob(mid, k) == pytest.approx(p, abs=1e-12)
        # No score, or no usable mid spread: no k, so nothing is sized or trimmed
        assert config.pair_interval_discount(on, "Politics", 0.2, gap_days=None) is None
        assert config.pair_interval_discount(on, "Politics", None, model_p=0.8,
                                             gap_days=None) is None
        assert config.pair_interval_discount(on, "Politics", 0.0, model_p=0.8,
                                             gap_days=None) is None
        # The run's k is never read in model mode
        assert config.pair_interval_discount(on, None, 0.2, model_p=0.8, gap_days=None) != 0.6

    def test_a_score_with_model_mode_off_is_refused(self):
        off = dataclasses.replace(config.LIVE_DEFAULTS_SEED, interval_discount=0.6)
        with pytest.raises(ValueError, match="while model mode is off"):
            config.pair_interval_discount(off, None, 0.2, model_p=0.8, gap_days=None)
        with pytest.raises(ValueError, match="while model mode is off"):
            config.held_pair_kelly_prob("time_series", 0.30, 0.70, 0.55, 0.45, settings=off,
                                        category=None, model_p=0.8, gap_days=None)
        # A None score is the static run's own k, as always
        assert config.pair_interval_discount(off, None, 0.2, model_p=None, gap_days=None) == 0.6

    def test_the_k_bound_reads_k_zero_so_the_cap_alone_bounds(self):
        for cap in (0.05, 0.35, 1.0):
            on = _model_settings(size_cap=cap, interval_discount=0.8)
            assert config.max_kelly_fraction("time_series", on) == cap
            assert config.max_kelly_fraction("same_title", on) == 0.0
        # With model mode off the run's k still bounds it
        assert config.max_kelly_fraction("time_series", dataclasses.replace(
            _model_settings(size_cap=1.0, interval_discount=0.8), model=None)) == 0.2

    # Four asks whose mid spread is 0.25: A's midpoint 0.30, B's 0.55
    _ASKS = (0.30, 0.70, 0.55, 0.45)

    @pytest.mark.parametrize("p", [0.83, 0.5, 0.1, 0.0005, 0.9999, 1.0, 0.0])
    def test_a_trim_s_chance_is_the_model_s_held_within_its_bounds(self, p):
        on = _model_settings()
        chance = config.held_pair_kelly_prob("time_series", *self._ASKS, settings=on,
                                             category=None, model_p=p, gap_days=None)
        low, high = config.MODEL_PROBABILITY_BOUNDS
        assert chance == pytest.approx(min(high, max(low, p)), abs=1e-12)

    def test_a_held_pair_with_no_score_or_another_type_has_no_chance(self):
        on = _model_settings()
        assert config.held_pair_kelly_prob("time_series", *self._ASKS, settings=on,
                                           category=None, model_p=None, gap_days=None) is None
        assert config.held_pair_kelly_prob("same_title", *self._ASKS, settings=on,
                                           category=None, model_p=0.8, gap_days=None) is None
        # A crossed book is no chance, whatever the model says
        assert config.held_pair_kelly_prob("time_series", 0.30, 0.60, 0.55, 0.45,
                                           settings=on, category=None, model_p=0.8,
                                           gap_days=None) is None
        for bad in (True, np.float64(0.8), "0.8", math.nan):
            assert config.held_pair_kelly_prob("time_series", *self._ASKS, settings=on,
                                               category=None, model_p=bad, gap_days=None) is None

    def test_held_pair_kelly_prob_needs_its_score_named(self):
        with pytest.raises(TypeError, match="model_p"):
            config.held_pair_kelly_prob("time_series", *self._ASKS,
                                        settings=config.LIVE_DEFAULTS_SEED, category=None,
                                        gap_days=None)

    def test_the_k_text_names_the_model_and_its_chance(self):
        on = _model_settings()
        assert config.pair_k_text(on, None, 0.12, model_p=0.83, gap_days=None) == (
            "model XGBoost 1a2b3c4d: p 0.830 (k 1.42 at mid spread 0.120)")
        assert config.pair_k_text(on, "Politics", 0.12,
                                  gap_days=None) == "model XGBoost 1a2b3c4d: no score"
        # The bound a score is held to reads as it is, not rounded up to a certainty
        assert config.pair_k_text(on, None, 0.12, model_p=1.5, gap_days=None) == (
            "model XGBoost 1a2b3c4d: p 0.999 (k 0.01 at mid spread 0.120)")
        # ... and so does a mid spread under a cent
        assert config.pair_k_text(on, None, 0.003, model_p=0.999, gap_days=None) == (
            "model XGBoost 1a2b3c4d: p 0.999 (k 0.33 at mid spread 0.003)")
        assert config.pair_k_text(on, None, 0.0, model_p=0.8, gap_days=None) == (
            "model XGBoost 1a2b3c4d: no usable score (p 0.8 at mid spread 0.0)")
        assert config.pair_k_text(on, None, 0.3, model_p=True, gap_days=None) == (
            "model XGBoost 1a2b3c4d: no usable score (p True at mid spread 0.3)")
        logit = _model_settings(_pin(kind="logit",
                                     file="logit-20261216T093000Z-1a2b3c4d.joblib"))
        assert config.pair_k_text(logit, None, 0.12, model_p=0.83, gap_days=None).startswith(
            "model Logit 1a2b3c4d: p 0.830")
        # The chance's words are model_chance_text's, the one wording a refused
        # add-on's line ends with too
        assert config.pair_k_text(on, None, 0.12, model_p=0.83, gap_days=None) == (
            "model XGBoost 1a2b3c4d: " + config.model_chance_text(0.83, 0.12))
        assert config.model_chance_text(None, 0.12) is None
        assert config.model_chance_text(0.83, 0.0) is None
        # The k it names is the one the pair is sized and trimmed at
        k = config.pair_interval_discount(on, None, 0.12, model_p=0.83, gap_days=None)
        assert f"(k {k:.2f} at mid spread" in config.pair_k_text(on, None, 0.12, model_p=0.83,
                                                                 gap_days=None)

    def test_the_toggle_values_and_the_flags_carry_the_pin(self):
        on = _model_settings(interval_discount=0.6, rebalance=True)
        values = config.live_toggle_values(on)
        assert list(values) == list(config.LIVE_TOGGLE_FIELDS)
        assert values["model"] == config.model_pin_to_json(_pin())
        json.dumps(values, allow_nan=False)
        assert config.live_toggle_values(config.LIVE_DEFAULTS_SEED)["model"] is None
        # A change of model changes the values the defaults server fingerprints
        other = dataclasses.replace(on, model=_pin(
            file="xgboost-20261217T093000Z-1a2b3c4d.joblib"))
        assert config.live_toggle_values(other) != values
        # The run's flags end with the pin's compact JSON, which reads back equal
        argv = config.live_settings_argv(on)
        flag = argv[-1]
        assert "--no-k-by-days" in argv
        assert flag.startswith("--model=") and " " not in flag
        assert config.model_pin_from_json(flag.removeprefix("--model=")) == _pin()
        assert argv[-2] == "--no-category-k"
        assert config.live_settings_argv(config.LIVE_DEFAULTS_SEED)[-1] == "--no-model"


class TestPairChoiceToggle:
    """The live pair choice (which of a question's pairs a run prices, and what
    ranks them): two choices, "Widest gap" when a saved file does not name one,
    written to the file only when it is not that one, so older code still reads
    a file saved with "Widest gap"."""

    def test_the_two_choices_their_words_and_the_shipped_one(self):
        assert config.PAIR_CHOICES == ("widest", "expected")
        assert config.PAIR_CHOICE_LABELS == {
            "widest": "Widest gap", "expected": "Highest expected return"}
        assert config.PAIR_CHOICE == config.LIVE_DEFAULTS_SEED.pair_choice == "widest"
        assert "pair_choice" in config._OPTIONAL_TOGGLES

    @pytest.mark.parametrize("wrong", [None, "", "Widest", "win-profit", True, 1, ["expected"]])
    def test_anything_else_is_refused(self, wrong):
        with pytest.raises(ValueError, match="pair_choice"):
            _settings(pair_choice=wrong)

    @pytest.mark.parametrize("settings", [
        config.LIVE_DEFAULTS_SEED, _settings(rebalance=True, sell_at=0.85)],
        ids=["seed", "rebalancing-and-selling"])
    def test_saving_widest_adds_nothing_to_the_file(self, settings):
        config.save_live_defaults(settings, source="")
        stored = json.loads(config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8"))
        assert "pair_choice" not in stored["settings"]
        assert config.read_saved_live_defaults() == settings
        assert config.read_saved_live_defaults().pair_choice == "widest"

    def test_the_new_choice_reads_back_and_widest_takes_it_out_again(self):
        config.save_live_defaults(_settings(pair_choice="expected"), source="")
        stored = json.loads(config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8"))
        assert stored["settings"]["pair_choice"] == "expected"
        assert config.read_saved_live_defaults() == _settings(pair_choice="expected")
        config.save_live_defaults(_settings(), source="")
        assert "pair_choice" not in config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8")
        assert config.read_saved_live_defaults() == _settings()

    @pytest.mark.parametrize("wrong", [None, "", "Widest gap", 1, True])
    def test_a_damaged_choice_refuses_the_file(self, wrong):
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(_with_toggles(pair_choice=wrong)))
        with pytest.raises(config.LiveDefaultsError, match="pair_choice"):
            config.read_saved_live_defaults()

    @pytest.mark.parametrize("choice", ["widest", "expected"])
    def test_an_outdated_file_with_a_choice_gets_no_proposal(self, choice):
        # No version that saved a retired setting had a pair choice, so the
        # file says two things at once
        err = _outdated(_text(_older_toggles(
            add_to_held_pairs=True, trim_to_kelly=True, pair_choice=choice)))
        assert err.proposal is None
        assert ("it also holds pair_choice, which no version saved beside add_to_held_pairs, "
                "trim_to_kelly, same_title_size_cap") in str(err)

    @pytest.mark.parametrize("held", ["category_k", "model"])
    def test_a_table_and_a_model_hold_neither_choice(self, held):
        # Per-category k and model mode leave the pair choice free: both save
        # and read back beside the new one
        settings = (_model_settings(pair_choice="expected") if held == "model" else
                    dataclasses.replace(_settings(pair_choice="expected"),
                                        category_k=make_k_table(),
                                        **config.CATEGORY_K_FIXED_TOGGLES))
        assert "pair_choice" not in {**config.MODEL_FIXED_TOGGLES,
                                     **config.CATEGORY_K_FIXED_TOGGLES}
        config.save_live_defaults(settings, source="")
        assert config.read_saved_live_defaults() == settings
        assert getattr(config.read_saved_live_defaults(), held) is not None

    @pytest.mark.parametrize("choice", ["widest", "expected"])
    def test_the_run_s_flags_always_name_it(self, choice):
        argv = config.live_settings_argv(_settings(pair_choice=choice))
        assert [flag for flag in argv if "pair-choice" in flag] == [f"--pair-choice={choice}"]


class TestModelModeSavedFile:
    """The saved live defaults in model mode: a pin is saved inside
    live_defaults.json and read back equal, a file saved with it off holds no
    key for it, a damaged pin is refused naming the file, and an outdated
    file holding one has no proposal."""

    def test_a_model_mode_file_reads_back_equal(self, monkeypatch):
        monkeypatch.setattr(config, "datetime", _FrozenDatetime)
        settings = _model_settings(rebalance=True, size_cap=0.35, exclude_tags=("Fed",))
        saved = config.save_live_defaults(settings, source="a note")
        assert saved == settings and saved.model == _pin()
        assert config.read_saved_live_defaults() == settings
        text = config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8")
        # The pin is written last, after the held values
        assert ('    "buy_min_days_to_close": null,\n    "model": {"kind": "xgboost", '
                f'"file": "{_PIN_FILE}", "digest": "{_PIN_DIGEST}"}}\n  }}\n}}\n') in text
        assert json.loads(text)["settings"]["model"] == config.model_pin_to_json(_pin())
        # stage_live_defaults runs the save's own check and accepts it too
        config.stage_live_defaults(settings, source="a note")

    def test_a_file_saved_with_it_off_holds_no_model_key(self):
        for settings in (config.LIVE_DEFAULTS_SEED, TestSavedLiveDefaults._SETTINGS):
            config.save_live_defaults(settings, source="")
            assert '"model"' not in config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8")
            assert config.read_saved_live_defaults().model is None

    def test_a_file_saying_null_reads_off(self):
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(_with_toggles(model=None)))
        assert config.read_saved_live_defaults() == _SEED_REBALANCE_OFF

    @staticmethod
    def _model_record(pin) -> dict:
        """
        Build a saved record in model mode: the held values fixed, the pin as given.

        Args:
            pin: The "model" value, as JSON holds it.

        Returns:
            dict: The record, ready for json.dumps.
        """
        return _with_toggles(spread_band=[0.0, 1.0], buy_min_days_to_close=None, model=pin)

    def test_a_hand_written_model_record_reads_as_its_pin(self):
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(self._model_record(
            config.model_pin_to_json(_pin()))))
        assert config.read_saved_live_defaults() == dataclasses.replace(
            config.LIVE_DEFAULTS_SEED, rebalance=False, spread_band=(0.0, 1.0),
            buy_min_days_to_close=None, model=_pin())

    @pytest.mark.parametrize("damage, words", [
        (lambda o: o.pop("digest"), 'lacks "digest"'),
        (lambda o: o.update(extra=1), "extra"),
        (lambda o: o.update(kind="lasso"), "kind must be one of"),
        (lambda o: o.update(digest=_PIN_DIGEST.upper()), "64 lower-case hex digits"),
        (lambda o: o.update(file="../" + _PIN_FILE), "bare file name"),
        (lambda o: o.update(file="xgboost-20261216T093000Z-00000000.joblib"),
         "file must be named"),
        (lambda o: o.update(kind=1), 'the model pin\'s "kind" must be a string'),
    ], ids=["no digest", "an extra key", "another kind", "an upper-case digest",
            "a folder", "another digest's file", "a number as the kind"])
    def test_a_damaged_pin_is_refused_naming_the_file(self, damage, words):
        obj = config.model_pin_to_json(_pin())
        damage(obj)
        path = config.LIVE_DEFAULTS_FILE
        path.write_bytes(_text(self._model_record(obj)))
        with pytest.raises(config.LiveDefaultsError, match=re.escape(words)) as err:
            config.read_saved_live_defaults()
        assert str(err.value).startswith(f"{path}: ")
        assert '"model": ' in str(err.value)
        assert not isinstance(err.value, config.LiveDefaultsOutdated)

    @pytest.mark.parametrize("value", [True, [1, 2], "xgboost", 0.8])
    def test_a_pin_of_another_json_type_is_refused(self, value):
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(self._model_record(value)))
        with pytest.raises(config.LiveDefaultsError,
                           match=re.escape("a model pin must be an object")):
            config.read_saved_live_defaults()

    def test_a_pin_beside_other_values_is_refused(self):
        # _valid_record's band 0-0.5, and its missing "Skip if closing within" (7 days)
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(_with_toggles(
            model=config.model_pin_to_json(_pin()))))
        with pytest.raises(config.LiveDefaultsError, match=re.escape(
                "; got spread_band (0.0, 0.5), buy_min_days_to_close 7")):
            config.read_saved_live_defaults()

    def test_an_outdated_file_with_a_pin_gets_no_proposal(self):
        err = _outdated(_text(_older_toggles(
            add_to_held_pairs=True, trim_to_kelly=True, spread_band=[0.0, 1.0],
            buy_min_days_to_close=None, model=config.model_pin_to_json(_pin()))))
        assert err.proposal is None
        assert ("it also holds a model pin (model), which no version saved beside "
                "add_to_held_pairs, trim_to_kelly, same_title_size_cap") in str(err)

    def test_an_outdated_file_saying_null_reads_it_off(self):
        err = _outdated(_text(_older_toggles(add_to_held_pairs=True, trim_to_kelly=True,
                                             model=None)))
        assert err.proposal == config.LIVE_DEFAULTS_SEED
        assert err.proposal.model is None


class TestOutdatedSavedFile:
    """A saved file holding a setting an older version saved (add_to_held_pairs,
    trim_to_kelly, trim_min_rise) is refused as LiveDefaultsOutdated, so no run
    trades it, and carries what it reads as now (rebalance on only when both
    old switches were on, the old minimum then) for the defaults server to
    offer. Each file here holds a same-title cap too, as every file an older
    version saved does (_older_toggles), so its message names that retirement
    as well. Each test writes to its own path (conftest's _isolate_live_defaults)."""

    def test_the_old_file_is_refused_and_carries_its_new_form(self):
        # The previous writer's own bytes: both switches on, a 10c minimum
        err = _outdated(_OLD_VERSION_BYTES)
        assert isinstance(err, config.LiveDefaultsError)
        assert not isinstance(err, config.LiveDefaultsMissing)
        # The previous writer's file holds categories and tags too (null: any
        # category, any tag), which exclude_categories and exclude_tags replaced,
        # and a same-title cap, which nothing replaced: all four are named
        assert str(err) == (
            f'{config.LIVE_DEFAULTS_FILE}: "settings" holds add_to_held_pairs, trim_to_kelly '
            "and trim_min_rise, which rebalance and min_price_move replaced, and categories, "
            "which exclude_categories replaced, and tags, which exclude_tags replaced, and "
            "same_title_size_cap, which is no longer used (the bot trades time-series pairs "
            "only): save the live defaults again (start ./start_dashboard.sh; its pages offer "
            "them as rebalance yes, min price movement 10c, no category excluded, no tag "
            "excluded, no same-title cap)")
        assert err.retired == ("add_to_held_pairs", "trim_to_kelly", "trim_min_rise",
                               "categories", "tags", "same_title_size_cap")
        # Every other setting as saved, and no same-title cap; "Skip if
        # closing within", which no older version saved, reads as 7 days, as
        # in any saved file that leaves it out. The origin names the file as a
        # read would
        assert err.proposal == LiveSettings(tier_floors=False, spread_band=(0.0, 0.8),
                                            interval_discount=0.7, size_cap=0.15,
                                            rebalance=True, min_price_move=0.10,
                                            buy_min_days_to_close=7)
        assert err.proposal.origin == (
            "live_defaults.json, saved 2026-10-11T18:22:05Z from backtest dashboard for "
            "2025-10-11 to 2026-10-11")

    def test_live_defaults_refuses_it_too(self):
        # The read every live run makes: refused, never the proposal
        config.LIVE_DEFAULTS_FILE.write_bytes(_OLD_VERSION_BYTES)
        with pytest.raises(config.LiveDefaultsOutdated) as err:
            config.live_defaults()
        assert err.value.proposal.rebalance is True

    def test_both_switches_on_with_no_minimum_proposes_no_minimum(self):
        err = _outdated(_text(_older_toggles(add_to_held_pairs=True, trim_to_kelly=True)))
        assert err.proposal == config.LIVE_DEFAULTS_SEED
        assert str(err).endswith(
            "offer them as rebalance yes, min price movement any, no same-title cap)")

    @pytest.mark.parametrize("old", [
        {"add_to_held_pairs": True},
        {"add_to_held_pairs": True, "trim_to_kelly": False},
        {"trim_to_kelly": True},
        {"trim_to_kelly": True, "trim_min_rise": 0.1},
        {"add_to_held_pairs": False, "trim_to_kelly": True, "trim_min_rise": 0.25},
        {"add_to_held_pairs": False},
        {"trim_to_kelly": False, "trim_min_rise": None},
    ])
    def test_only_one_old_switch_on_proposes_rebalancing_off(self, old):
        # Rebalance does both together, so one old switch alone is not it, and
        # the old minimum goes with it
        err = _outdated(_text(_older_toggles(**old)))
        assert err.proposal == _SEED_REBALANCE_OFF
        assert err.proposal.min_price_move is None
        assert str(err).endswith("offer them as rebalance no, no same-title cap)")

    def test_the_other_settings_are_kept_as_saved(self):
        # Selling and the filter come through unchanged
        err = _outdated(_text(_older_toggles(
            add_to_held_pairs=True, trim_to_kelly=True, trim_min_rise=0.25, sell_at=0.85,
            sell_min_days=3, exclude_categories=["Politics"], exclude_tags=["Sports · Basketball"])))
        assert err.proposal == dataclasses.replace(
            config.LIVE_DEFAULTS_SEED, min_price_move=0.25, sell_at=0.85, sell_min_days=3,
            exclude_categories=("Politics",), exclude_tags=("Sports · Basketball",))

    @pytest.mark.parametrize("old, held", [
        ({"trim_to_kelly": False}, "trim_to_kelly"),
        ({"trim_min_rise": None}, "trim_min_rise"),
        ({"add_to_held_pairs": True, "trim_to_kelly": False},
         "add_to_held_pairs and trim_to_kelly"),
    ])
    def test_the_message_names_only_the_old_settings_the_file_holds(self, old, held):
        err = _outdated(_text(_older_toggles(**old)))
        assert (f'"settings" holds {held}, which rebalance and min_price_move replaced, and '
                "same_title_size_cap, which is no longer used") in str(err)

    @pytest.mark.parametrize("label, old, reason", [
        ("a cap off the grid", {"add_to_held_pairs": True, "size_cap": 0.07},
         "size_cap must be a multiple of 5%"),
        ("a missing setting", {"add_to_held_pairs": True, "exclude_tags": _DROP},
         '"settings" must hold exactly'),
        ("an unknown setting", {"add_to_held_pairs": True, "sell_held_pairs": True},
         '"settings" must hold exactly'),
        ("a band of booleans", {"add_to_held_pairs": True, "spread_band": [False, True]},
         '"spread_band" must be [floor, ceiling]'),
        ("an old switch as 1", {"add_to_held_pairs": 1}, '"add_to_held_pairs" must be true'),
        ("an old switch as null", {"trim_to_kelly": None}, '"trim_to_kelly" must be true'),
        ("an old minimum off the grid", {"trim_to_kelly": True, "trim_min_rise": 0.07},
         "trim_min_rise must be a multiple of 5c"),
        ("an old minimum of true", {"trim_to_kelly": True, "trim_min_rise": True},
         '"trim_min_rise" must be a number or null'),
        ("an old minimum with trimming off",
         {"add_to_held_pairs": True, "trim_to_kelly": False, "trim_min_rise": 0.1},
         '"trim_min_rise" needs trim_to_kelly on'),
        ("old and new names together", {"add_to_held_pairs": True, "rebalance": True},
         "it also holds rebalance, min_price_move, rebalance_min_days_to_maturity or "
         "rebalance_wait_days"),
        ("an old switch beside a minimum move", {"trim_to_kelly": True, "min_price_move": 0.1},
         "it also holds rebalance, min_price_move, rebalance_min_days_to_maturity or "
         "rebalance_wait_days"),
        ("an old switch beside the days to maturity",
         {"add_to_held_pairs": True, "trim_to_kelly": True,
          "rebalance_min_days_to_maturity": 7},
         "it also holds rebalance, min_price_move, rebalance_min_days_to_maturity or "
         "rebalance_wait_days"),
        ("an old switch beside the wait after a trade",
         {"add_to_held_pairs": True, "rebalance_wait_days": 2},
         "it also holds rebalance, min_price_move, rebalance_min_days_to_maturity or "
         "rebalance_wait_days"),
    ])
    def test_a_broken_setting_beside_an_old_one_leaves_no_proposal(self, label, old, reason):
        # Still refused as outdated, but with nothing to offer: the message says
        # why and names the other ways to save
        err = _outdated(_text(_older_toggles(**old)))
        assert err.proposal is None, label
        message = str(err)
        assert "and its other settings are refused too (" in message, label
        assert reason in message, (label, message)
        assert "offer them" not in message
        assert message.endswith("save new ones in its Trading tab, which offers the seed "
                                "values)")

    def test_the_record_rules_come_first(self):
        # A file that breaks a rule outside its settings is an ordinary refusal
        record = json.loads(_OLD_VERSION_BYTES)
        record["format"] = "live-defaults-v2"
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(record))
        with pytest.raises(config.LiveDefaultsError) as err:
            config.read_saved_live_defaults()
        assert not isinstance(err.value, config.LiveDefaultsOutdated)
        assert '"format" must be' in str(err.value)

    def test_one_save_of_the_proposal_replaces_the_file(self):
        # What the defaults server's Confirm and save does: the new file holds
        # no old setting and every run reads it
        proposal = _outdated(_OLD_VERSION_BYTES).proposal
        saved = config.save_live_defaults(proposal, source="")
        assert saved == proposal
        assert config.read_saved_live_defaults() == proposal
        text = config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8")
        stored = json.loads(text)["settings"]
        assert not any(name in stored for name in config._RETIRED_TOGGLES)
        assert ('"rebalance": true,\n    "min_price_move": 0.1,\n'
                '    "rebalance_wait_days": 7,\n'
                '    "buy_min_days_to_close": 7\n') in text


class TestCategoriesRetirement:
    """A saved file holding "categories" (a list of categories to trade, which
    exclude_categories replaced) is refused as LiveDefaultsOutdated. A null
    value (any category) reads exactly as no category excluded; a list of
    names has no exact reading (which categories it leaves out depends on
    every category Kalshi lists), so its proposal excludes none too, and
    old_categories names the list, so every page that offers the proposal
    can say it widens live trading."""

    @staticmethod
    def _current_era(**changes) -> bytes:
        """A file of the era before exclude_categories: categories in place of
        exclude_categories, with rebalance and selling saved, and the
        same-title cap every file of that era held (_older_toggles)."""
        record = _older_toggles(rebalance=True, min_price_move=0.1, sell_at=0.9,
                                sell_min_days=2, **changes)
        settings = record["settings"]
        settings["categories"] = settings.pop("exclude_categories")
        # That version's tags were tags to trade, under the old key
        settings["tags"] = settings.pop("exclude_tags")
        return _text(record)

    def test_a_null_list_proposes_no_category_excluded_and_everything_else(self):
        # That version's file holds tags too (null: any tag), which exclude_tags
        # replaced, and the same-title cap, which nothing replaced: all three
        # retirements at once
        err = _outdated(self._current_era())
        assert err.retired == ("categories", "tags", "same_title_size_cap")
        assert err.proposal == dataclasses.replace(
            config.LIVE_DEFAULTS_SEED, min_price_move=0.1, sell_at=0.9, sell_min_days=2,
            exclude_categories=None)
        assert str(err) == (
            f'{config.LIVE_DEFAULTS_FILE}: "settings" holds categories, which '
            "exclude_categories replaced, and tags, which exclude_tags replaced, and "
            "same_title_size_cap, which is no longer used (the bot trades time-series pairs "
            "only): save the live defaults again (start ./start_dashboard.sh; its pages offer "
            "them as no category excluded, no tag excluded, no same-title cap)")
        # live_defaults refuses it too: no run trades the proposal
        with pytest.raises(config.LiveDefaultsOutdated):
            config.live_defaults()

    def test_a_null_list_with_the_rebalance_settings_applies_both(self):
        # The Rebalance-era writer's bytes: both retirements at once
        err = _outdated(_OLD_VERSION_BYTES)
        assert err.proposal.exclude_categories is None and err.proposal.rebalance is True
        assert err.proposal.min_price_move == 0.10

    @pytest.mark.parametrize("names", [["Sports"], ["Economics", " Politics "]])
    def test_a_list_of_names_proposes_no_exclusion_and_names_the_old_list(self, names):
        # A list of categories to trade has no exact reading as categories to
        # exclude: the proposal is the file's other settings with nothing
        # excluded, and old_categories says it widens live trading
        err = _outdated(self._current_era(exclude_tags=None).replace(
            b'"categories": null', b'"categories": ' + json.dumps(names).encode()))
        old = tuple(name.strip() for name in names)
        assert err.old_categories == old
        assert err.proposal == dataclasses.replace(
            config.LIVE_DEFAULTS_SEED, min_price_move=0.1, sell_at=0.9, sell_min_days=2,
            exclude_categories=None)
        assert str(err) == (
            f'{config.LIVE_DEFAULTS_FILE}: "settings" holds categories, which '
            "exclude_categories replaced, and tags, which exclude_tags replaced, and "
            "same_title_size_cap, which is no longer used (the bot trades time-series pairs "
            f"only): these defaults traded only {', '.join(repr(name) for name in old)}, and "
            "this version saves what NOT to trade instead. Saved again as offered (no "
            "category excluded, no tag excluded, no same-title cap), they trade everything: "
            "exclude each category not to trade before saving (in the dashboard's Trading "
            "tab: start ./start_dashboard.sh)")

    def test_a_null_list_has_no_old_categories(self):
        assert _outdated(self._current_era()).old_categories is None

    @pytest.mark.parametrize("value", [
        b'"Sports"', b"3", b"[]", b'["Sports", "any"]', b'["Sports", ""]', b"[1]",
        b'["Sports \xc2\xb7 Basketball"]', b"{}",
    ])
    def test_a_malformed_list_has_no_proposal(self, value):
        # What the older version refused has no reading now either
        err = _outdated(self._current_era(exclude_tags=None).replace(
            b'"categories": null', b'"categories": ' + value))
        assert err.proposal is None and err.old_categories is None
        assert "and its other settings are refused too" in str(err)

    def test_a_tied_tag_with_null_categories_has_no_proposal(self):
        # The older version accepted a tied tag only with its category listed,
        # so null categories with one was a file it refused
        err = _outdated(self._current_era(exclude_tags=["Sports · Basketball"]))
        assert err.proposal is None and err.old_categories is None
        assert "is tied to 'Sports', which its categories did not list" in str(err)

    def test_a_tied_tag_needs_its_category_listed_as_the_old_version_did(self):
        listed = self._current_era(exclude_tags=["sports · Basketball"]).replace(
            b'"categories": null', b'"categories": ["Sports"]')
        err = _outdated(listed)
        # Tags to trade too, which exclude_tags replaced: offered as excluding none
        assert err.proposal.exclude_tags is None
        assert err.proposal.exclude_categories is None
        assert err.old_categories == ("Sports",)
        assert err.old_tags == ("sports · Basketball",)
        unlisted = self._current_era(exclude_tags=["Sports · Basketball"]).replace(
            b'"categories": null', b'"categories": ["Economics"]')
        assert _outdated(unlisted).proposal is None

    def test_a_list_of_names_beside_the_rebalance_settings_applies_both(self):
        record = json.loads(_OLD_VERSION_BYTES)
        record["settings"]["categories"] = ["Sports"]
        err = _outdated(_text(record))
        assert err.old_categories == ("Sports",)
        assert err.proposal.rebalance is True and err.proposal.exclude_categories is None
        # That file holds a same-title cap too, which nothing replaced
        assert ('"settings" holds add_to_held_pairs, trim_to_kelly and trim_min_rise, '
                "which rebalance and min_price_move replaced, and categories, which "
                "exclude_categories replaced, and tags, which exclude_tags replaced, and "
                "same_title_size_cap, which is no longer used (the bot trades time-series "
                "pairs only): these defaults traded only 'Sports'") in str(err)
        assert ("Saved again as offered (rebalance yes, min price movement 10c, no "
                "category excluded, no tag excluded, no same-title cap), they trade "
                "everything") in str(err)

    def test_both_filters_together_are_refused_with_no_proposal(self):
        record = _older_toggles()
        record["settings"]["categories"] = None
        err = _outdated(_text(record))
        assert err.proposal is None
        assert ("and its other settings are refused too (it also holds exclude_categories, "
                "which no version saved beside categories)") in str(err)

    def test_the_rebalance_conflict_applies_only_to_the_rebalance_settings(self):
        # A file saved after Rebalance but before the category change holds
        # rebalance beside categories:
        # not two things at once, since rebalance replaced nothing there
        err = _outdated(self._current_era())
        assert err.proposal is not None and err.proposal.rebalance is True

    def test_one_save_of_the_proposal_replaces_the_file(self):
        proposal = _outdated(self._current_era()).proposal
        assert config.save_live_defaults(proposal, source="") == proposal
        stored = json.loads(config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8"))["settings"]
        assert "categories" not in stored and stored["exclude_categories"] is None
        assert config.read_saved_live_defaults() == proposal


class TestTagsRetirement:
    """A saved file holding "tags" (a list of tags to trade, which exclude_tags
    replaced) is refused as LiveDefaultsOutdated, as categories was. A null
    value (any tag) reads exactly as no tag excluded; a list of names has no
    exact reading (which tags it leaves out depends on every tag Kalshi
    lists), so its proposal excludes none too, and old_tags names the list,
    so every page that offers the proposal can say it widens live trading.
    Every file the version with exclude_categories saved holds "tags", since
    it was required."""

    @staticmethod
    def _current_era(**changes) -> bytes:
        """A file of the era before exclude_tags: exclude_categories, and tags
        (tags to trade) in place of exclude_tags, with rebalance and selling
        saved, and the same-title cap every file of that era held
        (_older_toggles)."""
        record = _older_toggles(rebalance=True, min_price_move=0.1, sell_at=0.9,
                                sell_min_days=2, **changes)
        settings = record["settings"]
        settings["tags"] = settings.pop("exclude_tags")
        return _text(record)

    @staticmethod
    def _with_tags(value: bytes, **changes) -> bytes:
        """That file with its tags set to value (raw JSON)."""
        return TestTagsRetirement._current_era(**changes).replace(
            b'"tags": null', b'"tags": ' + value)

    def test_a_null_list_proposes_no_tag_excluded_and_everything_else(self):
        err = _outdated(self._current_era(exclude_categories=["Politics"]))
        assert err.retired == ("tags", "same_title_size_cap")
        assert err.proposal == dataclasses.replace(
            config.LIVE_DEFAULTS_SEED, min_price_move=0.1, sell_at=0.9, sell_min_days=2,
            exclude_categories=("Politics",), exclude_tags=None)
        assert err.old_tags is None and err.old_categories is None
        assert str(err) == (
            f'{config.LIVE_DEFAULTS_FILE}: "settings" holds tags, which exclude_tags '
            "replaced, and same_title_size_cap, which is no longer used (the bot trades "
            "time-series pairs only): save the live defaults again (start "
            "./start_dashboard.sh; its pages offer them as no tag excluded, no same-title "
            "cap)")
        # live_defaults refuses it too: no run trades the proposal
        with pytest.raises(config.LiveDefaultsOutdated):
            config.live_defaults()

    @pytest.mark.parametrize("names", [["Basketball"], ["Sports · Basketball", " Fed "]])
    def test_a_list_of_names_proposes_no_exclusion_and_names_the_old_list(self, names):
        err = _outdated(self._with_tags(json.dumps(names).encode()))
        old = tuple(name.strip() for name in names)
        assert err.old_tags == old and err.old_categories is None
        assert err.proposal == dataclasses.replace(
            config.LIVE_DEFAULTS_SEED, min_price_move=0.1, sell_at=0.9, sell_min_days=2,
            exclude_tags=None)
        assert str(err) == (
            f'{config.LIVE_DEFAULTS_FILE}: "settings" holds tags, which exclude_tags '
            "replaced, and same_title_size_cap, which is no longer used (the bot trades "
            "time-series pairs only): these defaults limited trading to the tags "
            f"{', '.join(repr(name) for name in old)} (a 'Category · Tag' limited that "
            "category alone), and this version saves what NOT to "
            "trade instead. Saved again as offered (no tag excluded, no same-title cap), "
            "they trade everything: exclude each tag not to trade before saving (in the "
            "dashboard's Trading tab: start ./start_dashboard.sh)")

    @pytest.mark.parametrize("value", [
        b'"Basketball"', b"3", b"[]", b'["Basketball", "any"]', b'["Basketball", "NONE"]',
        b'["Basketball", ""]', b"[1]", b"{}", b'["Sports \xc2\xb7 any"]',
        b'["Sports \xc2\xb7 "]', b'["\xc2\xb7 Basketball"]', b'["\xc2\xb7"]',
        b'["Basket\\u202eball"]',
    ])
    def test_a_malformed_list_has_no_proposal(self, value):
        # What the older version refused has no reading now either
        err = _outdated(self._with_tags(value))
        assert err.proposal is None and err.old_tags is None
        assert "and its other settings are refused too" in str(err)

    def test_a_tied_tag_in_an_excluded_category_has_no_proposal(self):
        # The older version refused a tied tag whose category it excluded
        err = _outdated(self._with_tags(b'["sports \xc2\xb7 Basketball"]',
                                        exclude_categories=["Sports"]))
        assert err.proposal is None and err.old_tags is None
        assert "is tied to 'sports', which its exclude_categories excluded" in str(err)
        # ... while one in a category it did not exclude was a file it read
        err = _outdated(self._with_tags(b'["Sports \xc2\xb7 Basketball"]',
                                        exclude_categories=["Politics"]))
        assert err.old_tags == ("Sports · Basketball",)
        assert err.proposal.exclude_categories == ("Politics",)

    def test_an_older_file_with_categories_took_the_name_none(self):
        # The version with categories refused only "any"; its tied-tag rule
        # is categories' own (_old_categories)
        record = json.loads(_OLD_VERSION_BYTES)
        record["settings"]["tags"] = ["None", "Fed"]
        err = _outdated(_text(record))
        assert err.old_tags == ("None", "Fed")
        assert err.proposal.exclude_tags is None

    def test_both_old_lists_are_named(self):
        record = json.loads(_OLD_VERSION_BYTES)
        record["settings"]["categories"] = ["Sports", "Economics"]
        record["settings"]["tags"] = ["Sports · Basketball", "Fed"]
        err = _outdated(_text(record))
        assert err.old_categories == ("Sports", "Economics")
        assert err.old_tags == ("Sports · Basketball", "Fed")
        assert err.proposal.exclude_categories is None and err.proposal.exclude_tags is None
        assert ("these defaults traded only the categories 'Sports', 'Economics' and "
                "limited trading to the tags 'Sports · Basketball', 'Fed' (a 'Category · "
                "Tag' limited that category alone), and this version saves what NOT to "
                "trade instead") in str(err)
        assert "exclude each category and tag not to trade before saving" in str(err)

    def test_both_filters_together_are_refused_with_no_proposal(self):
        record = _older_toggles()
        record["settings"]["tags"] = None
        err = _outdated(_text(record))
        assert err.proposal is None
        assert ("and its other settings are refused too (it also holds exclude_tags, "
                "which no version saved beside tags)") in str(err)

    @pytest.mark.parametrize("null", [True, False])
    def test_categories_beside_exclude_tags_is_refused_with_no_proposal(self, null):
        # No version saved categories (the oldest filter) beside exclude_tags,
        # as none saved tags beside exclude_tags: such a file says two things
        # at once and is offered nothing, whatever its categories says
        record = _older_toggles(exclude_tags=["Sports · Basketball"])
        record["settings"]["categories"] = None if null else ["Sports"]
        del record["settings"]["exclude_categories"]
        err = _outdated(_text(record))
        assert err.retired == ("categories", "same_title_size_cap")
        assert err.proposal is None and err.old_categories is None
        assert ("and its other settings are refused too (it also holds exclude_tags, "
                "which no version saved beside categories)") in str(err)

    def test_every_filter_era_a_version_saved_still_has_its_proposal(self):
        # categories beside tags (the oldest filter): both retirements, beside
        # the Rebalance one and the same-title cap that file also holds
        record = json.loads(_OLD_VERSION_BYTES)
        record["settings"]["categories"] = ["Sports"]
        record["settings"]["tags"] = ["Basketball"]
        err = _outdated(_text(record))
        assert err.retired == ("add_to_held_pairs", "trim_to_kelly", "trim_min_rise",
                               "categories", "tags", "same_title_size_cap")
        assert err.proposal is not None
        assert err.old_categories == ("Sports",) and err.old_tags == ("Basketball",)
        # exclude_categories beside tags (a file saved before the tag change)
        err = _outdated(self._with_tags(b'["Basketball"]', exclude_categories=["Politics"]))
        assert err.retired == ("tags", "same_title_size_cap")
        assert err.proposal.exclude_categories == ("Politics",)
        assert err.old_tags == ("Basketball",)
        # The Rebalance settings are not part of the filter: beside this
        # version's filter keys they still read as saved
        err = _outdated(_text(_older_toggles(add_to_held_pairs=True, trim_to_kelly=True,
                                             exclude_tags=["Sports · Basketball"])))
        assert err.proposal.exclude_tags == ("Sports · Basketball",)

    def test_one_save_of_the_proposal_replaces_the_file(self):
        proposal = _outdated(self._with_tags(b'["Basketball"]')).proposal
        assert config.save_live_defaults(proposal, source="") == proposal
        stored = json.loads(config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8"))["settings"]
        assert "tags" not in stored and stored["exclude_tags"] is None
        assert config.read_saved_live_defaults() == proposal


# A file the version before this one wrote, in its exact layout and shaped like
# the live defaults a real account had saved: tier floors off, band 0.2-0.8,
# k 0.85, a 10% per-trade cap, a 20% same-title cap, no category excluded, two
# tied tags excluded (json.dumps writes their middle dot as \u00b7), rebalancing
# on with a 10c minimum price movement until 7 days before maturity, and no
# selling (its keys left out). Its one retired setting is the same-title cap.
# Other test files import it, and the two values below, from here (inside a
# test, so this module loads only when one runs)
_SAME_TITLE_CAP_ERA_BYTES = (
    b'{\n'
    b'  "format": "live-defaults-v1",\n'
    b'  "saved_at": "2026-11-09T22:38:14Z",\n'
    b'  "source": "backtest dashboard for 2024-01-01 to 2026-11-05",\n'
    b'  "settings": {\n'
    b'    "tier_floors": false,\n'
    b'    "spread_band": [0.2, 0.8],\n'
    b'    "interval_discount": 0.85,\n'
    b'    "size_cap": 0.1,\n'
    b'    "same_title_size_cap": 0.2,\n'
    b'    "exclude_categories": null,\n'
    b'    "exclude_tags": ["Climate and Weather \\u00b7 Ski Resorts", '
    b'"Entertainment \\u00b7 General"],\n'
    b'    "rebalance": true,\n'
    b'    "min_price_move": 0.1,\n'
    b'    "rebalance_min_days_to_maturity": 7\n'
    b'  }\n'
    b'}\n')

# What _SAME_TITLE_CAP_ERA_BYTES reads as now: every setting as saved, no
# same-title cap, no selling, and "Skip if closing within" at 7 days (a file
# that leaves it out, as every file of that era does, reads it so)
_SAME_TITLE_CAP_ERA_PROPOSAL = LiveSettings(
    tier_floors=False, spread_band=(0.2, 0.8), interval_discount=0.85, size_cap=0.1,
    exclude_categories=None,
    exclude_tags=("Climate and Weather · Ski Resorts", "Entertainment · General"),
    rebalance=True, min_price_move=0.1, rebalance_min_days_to_maturity=7,
    buy_min_days_to_close=7)

# The one line its refusal says after the file's path
_SAME_TITLE_CAP_ERA_MESSAGE = (
    '"settings" holds same_title_size_cap, which is no longer used (the bot trades '
    "time-series pairs only): save the live defaults again (start ./start_dashboard.sh; "
    "its pages offer them as saved, with no same-title cap)")


class TestSameTitleCapRetirement:
    """A saved file holding "same_title_size_cap" (an extra per-trade cap on
    same-title pairs, which nothing replaced: the bot trades time-series pairs
    only) is refused as LiveDefaultsOutdated, so no run trades it. Its proposal
    is the file's other settings as saved, with no same-title cap, offered for
    one Confirm and save, unless the cap breaks the older version's own rule
    (a multiple of 5% from 5% to 100%, never true or false). Every file an
    older version saved holds the cap, since every one required it, so a file
    holding another retired setting without the cap has no proposal either."""

    @staticmethod
    def _record(**changes) -> dict:
        """The file of _SAME_TITLE_CAP_ERA_BYTES as a record, its toggles changed
        (a value of _DROP removes one)."""
        record = json.loads(_SAME_TITLE_CAP_ERA_BYTES)
        for key, value in changes.items():
            if value is _DROP:
                del record["settings"][key]
            else:
                record["settings"][key] = value
        return record

    def test_the_fixture_is_what_the_older_writer_wrote(self):
        # Byte for byte the older version's layout (config._saved_text), the
        # middle dot escaped as json.dumps writes it
        record = json.loads(_SAME_TITLE_CAP_ERA_BYTES)
        assert config._saved_text(record).encode("utf-8") == _SAME_TITLE_CAP_ERA_BYTES
        assert b"\\u00b7" in _SAME_TITLE_CAP_ERA_BYTES
        assert "sell_at" not in record["settings"] and "sell_min_days" not in record["settings"]

    def test_a_file_holding_the_cap_is_refused_with_its_other_settings_offered(self):
        err = _outdated(_SAME_TITLE_CAP_ERA_BYTES)
        assert isinstance(err, config.LiveDefaultsError)
        assert err.retired == ("same_title_size_cap",)
        assert err.old_categories is None and err.old_tags is None
        assert err.proposal == _SAME_TITLE_CAP_ERA_PROPOSAL
        # Field by field, every setting the file holds but the cap, as saved
        settings = json.loads(_SAME_TITLE_CAP_ERA_BYTES)["settings"]
        for name, value in settings.items():
            if name == "same_title_size_cap":
                continue
            assert getattr(err.proposal, name) == (
                tuple(value) if isinstance(value, list) else value), name
        # ... the two sell settings, per-category k, model mode and K by days it
        # leaves out read as off, the pair choice as "Widest gap", and "Skip if
        # closing within" and the wait after a trade, which it leaves out
        # too, as 7 days each
        assert err.proposal.sell_at is None and err.proposal.sell_min_days is None
        assert err.proposal.category_k is None and err.proposal.model is None
        assert err.proposal.pair_choice == "widest" and err.proposal.k_by_days is None
        assert err.proposal.buy_min_days_to_close == 7
        assert err.proposal.rebalance_wait_days == 7
        assert set(settings) - {"same_title_size_cap"} | {
            "sell_at", "sell_min_days", "rebalance_wait_days",
            "buy_min_days_to_close", "category_k", "model",
            "pair_choice", "k_by_days"} == set(config.LIVE_TOGGLE_FIELDS)
        assert err.proposal.origin == (
            "live_defaults.json, saved 2026-11-09T22:38:14Z from backtest dashboard for "
            "2024-01-01 to 2026-11-05")
        assert str(err) == f"{config.LIVE_DEFAULTS_FILE}: {_SAME_TITLE_CAP_ERA_MESSAGE}"

    def test_no_run_trades_it(self):
        # The read every live run makes refuses it, never the proposal
        config.LIVE_DEFAULTS_FILE.write_bytes(_SAME_TITLE_CAP_ERA_BYTES)
        with pytest.raises(config.LiveDefaultsOutdated) as err:
            config.live_defaults()
        assert err.value.proposal == _SAME_TITLE_CAP_ERA_PROPOSAL

    def test_one_save_of_the_proposal_replaces_the_file(self):
        # The defaults server's Confirm and save: the new file holds no
        # same-title cap, and every run reads it back as the proposal
        proposal = _outdated(_SAME_TITLE_CAP_ERA_BYTES).proposal
        assert config.save_live_defaults(proposal, source="") == proposal
        text = config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8")
        assert "same_title_size_cap" not in text
        assert config.read_saved_live_defaults() == proposal
        assert config.live_defaults() == proposal

    @pytest.mark.parametrize("settings", [
        _SAME_TITLE_CAP_ERA_PROPOSAL, config.LIVE_DEFAULTS_SEED,
        dataclasses.replace(config.LIVE_DEFAULTS_SEED, size_cap=1.0, sell_at=0.85),
    ])
    def test_the_writer_never_writes_the_cap(self, settings):
        config.save_live_defaults(settings, source="")
        stored = json.loads(config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8"))["settings"]
        assert "same_title_size_cap" not in stored
        assert config.read_saved_live_defaults() == settings

    @pytest.mark.parametrize("label, changes, retired, offered", [
        ("tags to trade, null",
         {"exclude_tags": _DROP, "tags": None},
         ("tags", "same_title_size_cap"),
         "no tag excluded, no same-title cap"),
        ("the Rebalance switches",
         {"rebalance": _DROP, "min_price_move": _DROP,
          "rebalance_min_days_to_maturity": _DROP,
          "add_to_held_pairs": True, "trim_to_kelly": True, "trim_min_rise": 0.1},
         ("add_to_held_pairs", "trim_to_kelly", "trim_min_rise", "same_title_size_cap"),
         "rebalance yes, min price movement 10c, no same-title cap"),
        ("categories and tags to trade, null",
         {"exclude_categories": _DROP, "exclude_tags": _DROP,
          "categories": None, "tags": None},
         ("categories", "tags", "same_title_size_cap"),
         "no category excluded, no tag excluded, no same-title cap"),
    ])
    def test_beside_an_older_retirement_both_are_named_and_applied(
            self, label, changes, retired, offered):
        err = _outdated(_text(self._record(**changes)))
        assert err.retired == retired, label
        message = str(err)
        # Each retirement is named, the cap last, as no longer used
        assert message.split(": ", 1)[1].startswith('"settings" holds '), label
        assert (", and same_title_size_cap, which is no longer used (the bot trades "
                "time-series pairs only): save the live defaults again") in message, label
        assert message.endswith(f"its pages offer them as {offered})"), (label, message)
        # Both proposals applied: the older retirement's reading, no same-title
        # cap, and everything else as saved
        proposal = err.proposal
        assert (proposal.tier_floors, proposal.spread_band, proposal.interval_discount,
                proposal.size_cap) == (False, (0.2, 0.8), 0.85, 0.1), label
        if "tags" in retired:
            assert proposal.exclude_tags is None
        if "categories" in retired:
            assert proposal.exclude_categories is None
        if "trim_to_kelly" in retired:
            assert (proposal.rebalance, proposal.min_price_move,
                    proposal.rebalance_min_days_to_maturity) == (True, 0.1, None)
        assert not hasattr(proposal, "same_title_size_cap")

    def test_beside_a_list_of_tags_to_trade_it_says_the_proposal_trades_everything(self):
        err = _outdated(_text(self._record(exclude_tags=_DROP, tags=["Basketball"])))
        assert err.retired == ("tags", "same_title_size_cap")
        assert err.old_tags == ("Basketball",)
        message = str(err)
        assert ("holds tags, which exclude_tags replaced, and same_title_size_cap, which is "
                "no longer used (the bot trades time-series pairs only): these defaults "
                "limited trading to the tags 'Basketball'") in message
        assert "Saved again as offered (no tag excluded, no same-title cap), they trade everything" \
            in message

    @pytest.mark.parametrize("cap", [0.07, 0, 0.0, 1.5, -0.05, 0.051, True, False, "x", "0.2",
                                     None, [0.2]])
    def test_an_old_cap_the_older_version_refused_leaves_no_proposal(self, cap):
        # The older version took a cap on the 5% grid in (0, 1] and nothing
        # else: a value it refused has no reading now either, so the file is
        # still outdated but offers nothing
        err = _outdated(_text(self._record(same_title_size_cap=cap)))
        assert err.retired == ("same_title_size_cap",)
        assert err.proposal is None
        message = str(err)
        assert ('"settings" holds same_title_size_cap, which is no longer used (the bot '
                "trades time-series pairs only), and its other settings are refused too "
                "(same_title_size_cap must be") in message, (cap, message)
        assert "offer them" not in message
        assert message.endswith("save new ones in its Trading tab, which offers the seed "
                                "values)")

    @pytest.mark.parametrize("cap", [0.05, 0.2, 0.95, 1, 1.0])
    def test_an_old_cap_the_older_version_took_reads_as_no_cap(self, cap):
        # Any cap on the grid, a whole 1 included: the proposal is the same
        err = _outdated(_text(self._record(same_title_size_cap=cap)))
        assert err.proposal == _SAME_TITLE_CAP_ERA_PROPOSAL

    def test_a_broken_setting_beside_the_cap_leaves_no_proposal(self):
        # The proposal must pass every check a saved file does
        err = _outdated(_text(self._record(size_cap=0.07)))
        assert err.retired == ("same_title_size_cap",) and err.proposal is None
        assert "size_cap must be a multiple of 5%" in str(err)

    @pytest.mark.parametrize("label, changes, held", [
        ("tags to trade",
         {"exclude_tags": _DROP, "tags": ["Basketball"]},
         "tags, which exclude_tags replaced"),
        ("the Rebalance switches",
         {"rebalance": _DROP, "min_price_move": _DROP,
          "rebalance_min_days_to_maturity": _DROP,
          "add_to_held_pairs": True, "trim_to_kelly": True, "trim_min_rise": 0.1},
         "add_to_held_pairs, trim_to_kelly and trim_min_rise, which rebalance and "
         "min_price_move replaced"),
        ("categories and tags to trade",
         {"exclude_categories": _DROP, "exclude_tags": _DROP,
          "categories": ["Sports"], "tags": None},
         "categories, which exclude_categories replaced, and tags, which exclude_tags "
         "replaced"),
    ])
    def test_an_older_retirement_without_the_cap_leaves_no_proposal(self, label, changes, held):
        # Every older version required the cap, so none saved a file holding
        # an older retired setting without one: it is still outdated, but it
        # offers nothing, whatever it would read as with the cap
        err = _outdated(_text(self._record(same_title_size_cap=_DROP, **changes)))
        assert "same_title_size_cap" not in err.retired, label
        assert err.proposal is None, label
        assert err.old_categories is None and err.old_tags is None, label
        assert str(err) == (
            f'{config.LIVE_DEFAULTS_FILE}: "settings" holds {held}, and its other settings '
            "are refused too (it lacks same_title_size_cap, which every older version "
            "saved): save the live defaults again (start ./start_dashboard.sh and save new "
            "ones in its Trading tab, which offers the seed values)"), label
        # ... while the same file with the cap is offered
        assert _outdated(_text(self._record(**changes))).proposal is not None, label

    @pytest.mark.parametrize("label, changes", [
        ("a cap the older version refused", {"same_title_size_cap": 0.07}),
        ("no cap beside the Rebalance switches",
         {"same_title_size_cap": _DROP, "rebalance": _DROP, "min_price_move": _DROP,
          "rebalance_min_days_to_maturity": _DROP,
          "add_to_held_pairs": True, "trim_to_kelly": True, "trim_min_rise": 0.1}),
    ])
    def test_another_broken_setting_is_named_before_the_cap(self, label, changes):
        # The other settings are checked first, so a broken one there is what
        # the message names, not the old cap
        err = _outdated(_text(self._record(interval_discount=0, **changes)))
        assert err.proposal is None, label
        message = str(err)
        assert ("and its other settings are refused too (interval_discount (k) must be in "
                "(0, 1], got 0)") in message, (label, message)
        assert "same_title_size_cap must be" not in message, label
        assert "it lacks same_title_size_cap" not in message, label

    def test_a_file_without_the_cap_is_not_outdated(self):
        # The same file without the cap is a usable file, and reads as the proposal
        record = self._record(same_title_size_cap=_DROP)
        config.LIVE_DEFAULTS_FILE.write_bytes(_text(record))
        assert config.read_saved_live_defaults() == _SAME_TITLE_CAP_ERA_PROPOSAL


class TestLiveDefaultsSeed:
    """LIVE_DEFAULTS_SEED, the starting values offered for a first save."""

    def test_the_seed_values(self):
        seed = config.LIVE_DEFAULTS_SEED
        assert seed == LiveSettings(tier_floors=False, spread_band=(0.0, 0.5),
                                    interval_discount=0.8, size_cap=0.10, rebalance=True,
                                    buy_min_days_to_close=7)
        assert seed.min_price_move is None
        # "Skip if closing within" at the one-week default
        assert seed.buy_min_days_to_close == config.BUY_MIN_DAYS_TO_CLOSE_DEFAULT
        assert seed.exclude_categories is None and seed.exclude_tags is None
        assert seed.origin == config.LIVE_DEFAULTS_FROM_CONFIG

    def test_the_seed_warns_nothing(self):
        assert config.live_rule_warnings(config.LIVE_DEFAULTS_SEED) == []

    def test_one_pair_stakes_at_most_ten_percent(self):
        assert max_kelly_fraction("time_series", config.LIVE_DEFAULTS_SEED) == 0.10
        # Any other pair type stakes nothing (pair_size_cap caps it at 0)
        assert max_kelly_fraction("same_title", config.LIVE_DEFAULTS_SEED) == 0.0

    def test_the_seed_saves_and_reads_back(self):
        saved = config.save_live_defaults(config.LIVE_DEFAULTS_SEED,
                                          source=config.LIVE_DEFAULTS_SEED_SOURCE)
        assert saved == config.LIVE_DEFAULTS_SEED
        assert config.read_saved_live_defaults() == config.LIVE_DEFAULTS_SEED
        assert saved.origin.endswith(" from " + config.LIVE_DEFAULTS_SEED_SOURCE)


class TestLiveDefaultsSource:
    """live_defaults_source's rules for the saved note, and the two note shapes
    LIVE_DEFAULTS_SOURCE_PATTERN accepts."""

    def test_a_note_is_stripped_and_may_be_empty(self):
        assert config.live_defaults_source("") == ""
        assert config.live_defaults_source("   ") == ""
        assert config.live_defaults_source("  a note ") == "a note"
        at_limit = "x" * config.LIVE_DEFAULTS_SOURCE_MAX_CHARS
        assert config.live_defaults_source(f" {at_limit} ") == at_limit

    @pytest.mark.parametrize("bad", [None, 7, b"note", ["note"], "two\nlines", "a\ttab",
                                     "zero\u200bwidth", "\u202edirection",
                                     "x" * (config.LIVE_DEFAULTS_SOURCE_MAX_CHARS + 1)])
    def test_a_bad_note_is_refused(self, bad):
        with pytest.raises(ValueError, match="source"):
            config.live_defaults_source(bad)

    @pytest.mark.parametrize("note", [
        config.LIVE_DEFAULTS_SEED_SOURCE,
        "backtest dashboard for 2025-09-24 to 2026-09-27",
        "backtest dashboard for 2025-09-24 to 2026-09-27 (same-event ladders off, "
        "config.py on: its pairs are not the live bot's)",
    ])
    def test_the_pattern_accepts_the_two_shapes(self, note):
        assert re.fullmatch(config.LIVE_DEFAULTS_SOURCE_PATTERN, note)
        assert config.live_defaults_source(note) == note

    @pytest.mark.parametrize("note", [
        "",
        "evil words",
        "backtest dashboard for 2025-09-24 to 2026-09-27; and more",
        "backtest dashboard for 2025-09-24",
        "backtest dashboard for 2025-09-24 to 2026-09-27 (same-event ladders maybe, "
        "config.py on: its pairs are not the live bot's)",
        "seed values",
        " " + config.LIVE_DEFAULTS_SEED_SOURCE,
    ])
    def test_the_pattern_refuses_anything_else(self, note):
        assert re.fullmatch(config.LIVE_DEFAULTS_SOURCE_PATTERN, note) is None


class TestLiveSettingsChanges:
    """live_settings_changes: the saved defaults against proposed ones, toggle
    by toggle, in the "Live settings:" line's order and words."""

    def test_labels_and_values_match_describe_live_settings(self):
        current = _settings(exclude_categories=("Sports",), exclude_tags=("Basketball",))
        proposed = _settings(False, (0.0, 0.5), 0.8, 1.0)
        rows = config.live_settings_changes(current, proposed)
        assert [f"{label} {new}" for label, _, new, _ in rows] == \
            config.describe_live_settings(proposed).split(" | ")
        assert [f"{label} {old}" for label, old, _, _ in rows] == \
            config.describe_live_settings(current).split(" | ")
        assert rows == [
            ("tier floors", "on", "off", True),
            ("spread band", "none", "0-0.5", True),
            ("k", "0.75", "0.8", True),
            ("per-trade cap", "20%", "100% (no cap)", True),
            ("exclude categories", "Sports", "none", True),
            ("exclude tags", "Basketball", "none", True),
            ("rebalance", "no", "no", False),
            ("min price movement", "any", "any", False),
            ("rebalance until", "maturity", "maturity", False),
            ("wait after a trade", "7 days", "7 days", False),
            ("sell at", "off", "off", False),
            ("min days to maturity", "any", "any", False),
            ("skip if closing within", "off", "off", False),
            ("per-category k", "off", "off", False),
            ("model", "off", "off", False),
            ("pair choice", "Widest gap", "Widest gap", False),
            ("K by days", "off", "off", False),
        ]

    def test_changed_flags_exactly_the_fields_that_differ(self):
        for name in config.LIVE_TOGGLE_FIELDS:
            value, _ = TestDescribeLiveSettings._DEPARTURES[name]
            ref = TestDescribeLiveSettings._reference_for(name)
            rows = config.live_settings_changes(ref, dataclasses.replace(ref, **{name: value}))
            assert [changed for *_, changed in rows] == [
                other == name for other in config.LIVE_TOGGLE_FIELDS], name
        ref = TestDescribeLiveSettings._REFERENCE
        # Equal toggles change nothing, whatever the origins say
        rows = config.live_settings_changes(dataclasses.replace(ref, origin=_SAVED_ORIGIN), ref)
        assert not any(changed for *_, changed in rows)
        # Case is part of the raw value, as on the "Live settings:" line
        rows = config.live_settings_changes(_settings(exclude_categories=("Sports",)),
                                            _settings(exclude_categories=("sports",)))
        assert rows[4] == ("exclude categories", "Sports", "sports", True)

    def test_no_current_defaults_changes_every_row(self):
        rows = config.live_settings_changes(None, config.LIVE_DEFAULTS_SEED)
        assert len(rows) == len(config.LIVE_TOGGLE_FIELDS) == 17
        assert all(old == "—" and changed for _, old, _, changed in rows)
        assert [new for _, _, new, _ in rows] == [
            "off", "0-0.5", "0.8", "10%", "none", "none", "yes", "any", "maturity",
            "7 days", "off", "any", "7 days", "off", "off", "Widest gap", "off"]
        # No row names a same-title cap
        assert not any("same-title" in label for label, *_ in rows)

    def test_turning_selling_on_shows_as_the_two_sell_rows(self):
        on = dataclasses.replace(config.LIVE_DEFAULTS_SEED, sell_at=0.85, sell_min_days=3)
        rows = config.live_settings_changes(config.LIVE_DEFAULTS_SEED, on)
        assert [row for row in rows if row[3]] == [
            ("sell at", "off", "85% of potential profit", True),
            ("min days to maturity", "any", "3", True)]
        # ... and back off again
        rows = config.live_settings_changes(on, config.LIVE_DEFAULTS_SEED)
        assert [row for row in rows if row[3]] == [
            ("sell at", "85% of potential profit", "off", True),
            ("min days to maturity", "3", "any", True)]

    def test_turning_rebalancing_on_shows_as_the_two_rebalance_rows(self):
        on = dataclasses.replace(config.LIVE_DEFAULTS_SEED, min_price_move=0.10)
        rows = config.live_settings_changes(_SEED_REBALANCE_OFF, on)
        assert [row for row in rows if row[3]] == [
            ("rebalance", "no", "yes", True),
            ("min price movement", "any", "10c", True)]
        # ... and back off again
        rows = config.live_settings_changes(on, _SEED_REBALANCE_OFF)
        assert [row for row in rows if row[3]] == [
            ("rebalance", "yes", "no", True),
            ("min price movement", "10c", "any", True)]
        # A minimum over rebalancing with none changes the one row
        rows = config.live_settings_changes(config.LIVE_DEFAULTS_SEED, on)
        assert [row for row in rows if row[3]] == [("min price movement", "any", "10c", True)]

    def test_choosing_a_rebalance_until_shows_as_its_one_row(self):
        seed = config.LIVE_DEFAULTS_SEED
        for days, text in ((1, "1 day before maturity"), (7, "7 days before maturity")):
            on = dataclasses.replace(seed, rebalance_min_days_to_maturity=days)
            rows = config.live_settings_changes(seed, on)
            assert [row for row in rows if row[3]] == [
                ("rebalance until", "maturity", text, True)]
            # ... and back to maturity again
            rows = config.live_settings_changes(on, seed)
            assert [row for row in rows if row[3]] == [
                ("rebalance until", text, "maturity", True)]
        # Turning rebalancing off clears it: both rows change
        on = dataclasses.replace(seed, rebalance_min_days_to_maturity=7)
        rows = config.live_settings_changes(on, _SEED_REBALANCE_OFF)
        assert [row for row in rows if row[3]] == [
            ("rebalance", "yes", "no", True),
            ("rebalance until", "7 days before maturity", "maturity", True)]

    def test_a_six_toggle_file_shows_turning_rebalancing_on_as_a_change(self):
        # A file that leaves the toggle out reads it as off; the seed proposes on
        rows = config.live_settings_changes(_SEED_REBALANCE_OFF, config.LIVE_DEFAULTS_SEED)
        assert [row for row in rows if row[3]] == [("rebalance", "no", "yes", True)]

    def test_choosing_skip_if_closing_within_shows_as_its_one_row(self):
        # The seed's 7 days against off, then against each other choice
        seed = config.LIVE_DEFAULTS_SEED
        off = dataclasses.replace(seed, buy_min_days_to_close=None)
        rows = config.live_settings_changes(off, seed)
        assert [row for row in rows if row[3]] == [
            ("skip if closing within", "off", "7 days", True)]
        for days in (3, 14):
            rows = config.live_settings_changes(
                seed, dataclasses.replace(seed, buy_min_days_to_close=days))
            assert [row for row in rows if row[3]] == [
                ("skip if closing within", "7 days", f"{days} days", True)]
        # A six-toggle file reads 7 days, so the seed changes nothing there
        config.LIVE_DEFAULTS_FILE.write_bytes(_SIX_TOGGLE_BYTES)
        rows = config.live_settings_changes(config.read_saved_live_defaults(), seed)
        assert [row[0] for row in rows if row[3]] == ["rebalance"]

    def test_turning_per_category_k_on_shows_as_its_row_and_marks_k_unused(self):
        # With a table on, each pair is sized, added to and trimmed at its own
        # k from it, so the side that holds one notes the run's k unused. The
        # note is no change: the k row changes only when the k does
        table = _varied_table()
        on = _yes_settings(table)
        off = dataclasses.replace(on, category_k=None)
        assert off.interval_discount == on.interval_discount == 0.8
        named = f"on (table {table.digest}, 2 categories, k 0.30-1.00)"
        rows = config.live_settings_changes(off, on)
        assert rows[2] == ("k", "0.8", "0.8 (unused: per-category k on)", False)
        assert [row for row in rows if row[3]] == [("per-category k", "off", named, True)]
        # ... and back off again
        rows = config.live_settings_changes(on, off)
        assert rows[2] == ("k", "0.8 (unused: per-category k on)", "0.8", False)
        assert [row for row in rows if row[3]] == [("per-category k", named, "off", True)]
        # A k changed under the mode is a change to the k row alone, noted on both sides
        rows = config.live_settings_changes(on, dataclasses.replace(on, interval_discount=0.6))
        assert [row for row in rows if row[3]] == [
            ("k", "0.8 (unused: per-category k on)", "0.6 (unused: per-category k on)", True)]
        # With nothing saved, every row is the proposal's value, noted
        rows = config.live_settings_changes(None, on)
        assert rows[2] == ("k", "—", "0.8 (unused: per-category k on)", True)
        assert rows[-4:] == [("per-category k", "—", named, True), ("model", "—", "off", True),
                             ("pair choice", "—", "Widest gap", True),
                             ("K by days", "—", "off", True)]
        # The rows are still the "Live settings:" line's words
        assert [f"{label} {new}" for label, _, new, _ in config.live_settings_changes(
            off, on)] == config.describe_live_settings(on).split(" | ")

    def test_turning_model_mode_on_shows_as_its_row_and_marks_k_unused(self):
        # In model mode each pair is sized, added to and trimmed at the k its
        # model score gives it, so the side in model mode notes the run's k
        # unused; the note is no change, as with per-category k
        on = _model_settings(interval_discount=0.8, rebalance=True)
        off = dataclasses.replace(on, model=None)
        named = f"XGBoost (file {_PIN_FILE}, fingerprint 1a2b3c4d…)"
        rows = config.live_settings_changes(off, on)
        assert rows[2] == ("k", "0.8", "0.8 (unused: model mode on)", False)
        assert [row for row in rows if row[3]] == [("model", "off", named, True)]
        rows = config.live_settings_changes(on, off)
        assert rows[2] == ("k", "0.8 (unused: model mode on)", "0.8", False)
        assert [row for row in rows if row[3]] == [("model", named, "off", True)]
        # Another model is a change of the model row alone
        other = _pin(kind="logit", file="logit-20261216T093000Z-1a2b3c4d.joblib")
        rows = config.live_settings_changes(on, dataclasses.replace(on, model=other))
        assert [row for row in rows if row[3]] == [
            ("model", named, f"Logit (file {other.file}, fingerprint 1a2b3c4d…)", True)]
        # The rows are still the "Live settings:" line's words
        assert [f"{label} {new}" for label, _, new, _ in config.live_settings_changes(
            off, on)] == config.describe_live_settings(on).split(" | ")

    def test_turning_k_by_days_on_shows_as_its_row_and_marks_k_unused(self):
        # With K by days on each pair is sized, added to and trimmed at its
        # group's k, so the side that has it on notes the run's k unused; the
        # note is no change, as with per-category k
        on = _days_settings(rebalance=True, interval_discount=0.8)
        off = dataclasses.replace(on, k_by_days=None)
        named = (f"on (values {on.k_by_days.digest}, 0-7 days 0.450, 8-15 days 0.900, "
                 "16-30 days 0.600)")
        rows = config.live_settings_changes(off, on)
        assert rows[2] == ("k", "0.8", "0.8 (unused: K by days on)", False)
        assert [row for row in rows if row[3]] == [("K by days", "off", named, True)]
        rows = config.live_settings_changes(on, off)
        assert rows[2] == ("k", "0.8 (unused: K by days on)", "0.8", False)
        assert [row for row in rows if row[3]] == [("K by days", named, "off", True)]
        # New values are a change of that row alone, told apart by their name
        other = make_k_by_days(built_from="a later backtest")
        rows = config.live_settings_changes(on, dataclasses.replace(on, k_by_days=other))
        [(label, old, new, _)] = [row for row in rows if row[3]]
        assert label == "K by days" and old == named and old != new
        # The rows are still the "Live settings:" line's words
        assert [f"{label} {new}" for label, _, new, _ in config.live_settings_changes(
            off, on)] == config.describe_live_settings(on).split(" | ")

    def test_a_new_table_is_a_change_even_with_the_same_range(self):
        # Two tables with the same count of categories and range of k still
        # read differently, by their digests
        one = make_k_table(0.8, categories=("Politics",))
        other = make_k_table(0.8, categories=("Sports",))
        rows = config.live_settings_changes(_yes_settings(one), _yes_settings(other))
        [(label, old, new, changed)] = [row for row in rows if row[3]]
        assert label == "per-category k" and changed and old != new
        assert old == f"on (table {one.digest}, 1 category, k 0.80-0.80)"
        assert new == f"on (table {other.digest}, 1 category, k 0.80-0.80)"


class TestLiveSettingText:
    """live_setting_text: one toggle's value in the words of the "Live settings:" line and the
    confirmation table, which the defaults server's dropdowns use for their choices."""

    def test_it_words_every_toggle_as_the_table_does(self):
        for name in config.LIVE_TOGGLE_FIELDS:
            value, _ = TestDescribeLiveSettings._DEPARTURES[name]
            reference = TestDescribeLiveSettings._reference_for(name)
            for settings in (reference, dataclasses.replace(reference, **{name: value})):
                rows = config.live_settings_changes(None, settings)
                [new] = [row[2] for row, field in zip(rows, config.LIVE_TOGGLE_FIELDS,
                                                      strict=True) if field == name]
                assert config.live_setting_text(name, getattr(settings, name)) == new, name

    def test_a_k_is_worded_alone_while_the_table_adds_its_note(self):
        # A menu's choice of k is the value alone: the note the confirmation
        # table's k row carries with per-category k on belongs to the settings
        on = _yes_settings()
        [k_row] = [row for row in config.live_settings_changes(None, on) if row[0] == "k"]
        assert config.live_setting_text("interval_discount", on.interval_discount) == "0.8"
        assert k_row[2] == "0.8 (unused: per-category k on)"
        # With it off, the row is the value alone, as the menu words it
        off = dataclasses.replace(on, category_k=None)
        [k_row] = [row for row in config.live_settings_changes(None, off) if row[0] == "k"]
        assert k_row[2] == config.live_setting_text("interval_discount", off.interval_discount)

    def test_every_toggle_is_labelled_as_the_line_labels_it(self):
        # live_setting_label names a toggle as the "Live settings:" line does,
        # so a part of that line is the label and live_setting_text's words
        settings = config.LIVE_DEFAULTS_SEED
        parts = config.describe_live_settings(settings).split(" | ")
        assert parts == [
            f"{config.live_setting_label(name)} "
            f"{config.live_setting_text(name, getattr(settings, name))}"
            for name in config.LIVE_TOGGLE_FIELDS]
        assert config.live_setting_label("min_price_move") == "min price movement"
        assert config.live_setting_label("buy_min_days_to_close") == "skip if closing within"
        assert config.live_setting_label("category_k") == "per-category k"
        for name in ("origin", "k", ""):
            with pytest.raises(KeyError):
                config.live_setting_label(name)

    @pytest.mark.parametrize("field, value, words", [
        ("tier_floors", True, "on"), ("spread_band", (0.0, 1.0), "none"),
        ("spread_band", (0.2, 0.8), "0.2-0.8"), ("interval_discount", 0.85, "0.85"),
        ("size_cap", 1.0, "100% (no cap)"), ("size_cap", 0.05, "5%"),
        ("exclude_categories", None, "none"), ("rebalance", False, "no"),
        ("min_price_move", None, "any"), ("min_price_move", 0.15, "15c"),
        ("rebalance_min_days_to_maturity", None, "maturity"),
        ("rebalance_min_days_to_maturity", 1, "1 day before maturity"),
        ("sell_at", None, "off"), ("sell_at", 0.8, "80% of potential profit"),
        ("sell_min_days", None, "any"), ("sell_min_days", 14, "14"),
        ("buy_min_days_to_close", None, "off"), ("buy_min_days_to_close", 3, "3 days"),
        ("buy_min_days_to_close", 7, "7 days"), ("buy_min_days_to_close", 14, "14 days"),
        ("category_k", None, "off")])
    def test_its_words(self, field, value, words):
        assert config.live_setting_text(field, value) == words

    def test_a_table_is_named_by_its_digest_its_categories_and_its_range_of_k(self):
        # The range is the lowest and highest k any pair could get, to two
        # decimals: a k-hat of 1.5 is held at 1.00, and a cell's measured
        # k-hat below its band's never shows when the cell uses its band's k
        table = _varied_table()
        assert (table.smallest_k, table.largest_k) == (0.3, 1.0)
        assert config.live_setting_text("category_k", table) == (
            f"on (table {table.digest}, 2 categories, k 0.30-1.00)")
        one = make_k_table(0.55)
        assert config.live_setting_text("category_k", one) == (
            f"on (table {one.digest}, 1 category, k 0.55-0.55)")
        # The digest is the table's: 16 hex digits, the same for an equal table
        assert re.fullmatch(r"[0-9a-f]{16}", table.digest)
        assert config.live_setting_text("category_k", _varied_table()) == (
            config.live_setting_text("category_k", table))

    def test_a_name_that_is_not_a_toggle_is_a_key_error(self):
        for name in ("origin", "k", "same_title_size_cap", ""):
            with pytest.raises(KeyError):
                config.live_setting_text(name, 0.8)


class TestCountText:
    """config.count_text writes a contract count or signed position exactly,
    for every add-on marker and every alert that names what the account held
    before a pair: never in %g's six significant digits."""

    @pytest.mark.parametrize("value, text", [
        (30.0, "30"), (-30.0, "-30"), (12.5, "12.5"), (0.01, "0.01"),
        (1234567.0, "1234567"), (-1234567.0, "-1234567"), (-100000.5, "-100000.5"),
        (12345.67, "12345.67"), (1e-6, "0.000001"), (0.0, "0"), (-0.0, "0"),
        (1e-7, "0"), (-1e-7, "0"), (float("nan"), "nan"), (float("inf"), "inf"),
        (float("-inf"), "-inf"),
    ])
    def test_it_writes_the_number(self, value, text):
        """Pins the exact text for whole, fractional, large, tiny and
        non-finite numbers, and that nothing reads "-0"."""
        assert config.count_text(value) == text

    def test_every_two_decimal_count_reads_back_as_itself(self):
        """Pins that every count the exchange can send (a fixed-point string
        with two decimals, as position_fp is) prints as a number that reads
        back as the same float, however large: no count is ever rounded."""
        for cents in (*range(-100_000, 100_001, 7), 123_456_789, -98_765_432_105):
            value = float(f"{cents / 100:.2f}")
            assert float(config.count_text(value)) == value, cents


class TestFeeMultipliers:
    """Each leg's fee is scaled by its own market's series fee multiplier, but
    only for a multiplier config.CONFIRMED_FEE_MULTIPLIERS holds; with the
    multipliers at 1.0 both fee functions are the formula they always were."""

    @staticmethod
    def _old_exact(n, p):
        # The parent commit's fee_leg_exact, verbatim
        return math.ceil(round(config.TAKER_FEE_RATE * n * p * (1.0 - p) * 100, 6)) / 100

    @staticmethod
    def _old_approx(price_a, price_b):
        # The parent commit's fee_per_pair_approx, verbatim
        return config.TAKER_FEE_RATE * (price_a * (1.0 - price_a) + price_b * (1.0 - price_b))

    def test_only_the_full_fee_ships_confirmed(self):
        assert config.CONFIRMED_FEE_MULTIPLIERS == frozenset({1.0})

    def test_bit_identical_at_one_over_a_sweep(self):
        rng = random.Random(406)
        prices = [i / 10_000 for i in range(1, 10_000, 37)] + [rng.random() for _ in range(500)]
        for p in prices:
            for n in (1, 2, 3, 7, 10, 31, 100, 748, 1_000, 25_000):
                assert config.fee_leg_exact(n, p, multiplier=1.0) == self._old_exact(n, p)
                assert config.fee_leg_exact(n, p) == self._old_exact(n, p)
        for _ in range(5_000):
            a, b = rng.random(), rng.random()
            assert config.fee_per_pair_approx(a, b, multiplier_a=1.0, multiplier_b=1.0) \
                == self._old_approx(a, b)

    def test_a_half_multiplier_halves_the_rate(self):
        # 0.07 x 0.5 x 10 x 0.25 = 0.0875, rounded up to the cent
        assert config.fee_leg_exact(10, 0.5, multiplier=0.5) == 0.09
        assert config.fee_leg_exact(10, 0.5) == 0.18
        assert config.fee_per_pair_approx(0.5, 0.5, multiplier_a=0.5, multiplier_b=1.0) \
            == pytest.approx(0.07 * (0.5 * 0.25 + 0.25))
        # Each multiplier goes with its own price, not the other one
        assert config.fee_per_pair_approx(0.1, 0.5, multiplier_a=0.0, multiplier_b=1.0) \
            == pytest.approx(0.07 * 0.25)
        assert config.fee_per_pair_approx(0.1, 0.5, multiplier_a=1.0, multiplier_b=0.0) \
            == pytest.approx(0.07 * 0.09)

    def test_a_zero_multiplier_charges_nothing(self):
        assert config.fee_leg_exact(1_000, 0.37, multiplier=0.0) == 0.0
        assert config.fee_per_pair_approx(0.3, 0.4, multiplier_a=0.0, multiplier_b=0.0) == 0.0

    def test_fee_multiplier_charges_an_unconfirmed_one_in_full(self, monkeypatch):
        for raw in (0.5, 0, 0.0, 2.0, float("nan"), float("inf"), None, "0.5", True, False,
                    MagicMock(), [0.5]):
            assert config.confirmed_fee_multiplier(raw) == 1.0, raw
        assert config.confirmed_fee_multiplier(1) == 1.0
        monkeypatch.setattr(config, "CONFIRMED_FEE_MULTIPLIERS", frozenset({1.0, 0.5, 0.0}))
        assert config.confirmed_fee_multiplier(0.5) == 0.5
        assert config.confirmed_fee_multiplier(0) == 0.0
        assert config.confirmed_fee_multiplier(0.25) == 1.0
        assert config.confirmed_fee_multiplier(False) == 1.0

    def test_the_unconfirmed_count_line(self, monkeypatch):
        assert config.unconfirmed_fee_multipliers_text([1.0, 1.0, None]) is None
        assert config.unconfirmed_fee_multipliers_text(
            [1.0, 0.5, 0.0, 0.0, 0.5, 0.0, "x", True]) == (
            "Fee multipliers listed but not confirmed (charged in full): 5 markets "
            "(multipliers: 0.5 x 2, 0 x 3)")
        # A confirmed multiplier is not counted
        monkeypatch.setattr(config, "CONFIRMED_FEE_MULTIPLIERS", frozenset({1.0, 0.5}))
        assert config.unconfirmed_fee_multipliers_text([0.5, 0.0]) == (
            "Fee multipliers listed but not confirmed (charged in full): 1 markets "
            "(multipliers: 0 x 1)")


# ─── K by days: one measured k for each group of days between the deadlines ───

def _days_settings(table: config.KByDays | None = None, **changes) -> LiveSettings:
    """
    Build settings with K by days on, under the rules make_k_by_days measures by default.

    Args:
        table (config.KByDays | None): The table; None (default) is make_k_by_days().
        **changes: LiveSettings fields to change.

    Returns:
        LiveSettings: _settings() with "Highest expected return" and the
            table on.
    """
    return dataclasses.replace(_settings(), **{
        "pair_choice": "expected",
        "k_by_days": make_k_by_days() if table is None else table, **changes})


class TestKByDays:
    """The table of one k per group of days: what it may hold, and how a pair's k is read from it."""

    _OWN = config.KDaysGroup(pairs=80, events=30, measured=0.45, k=0.45, source="own")
    _ALL = config.KDaysGroup(pairs=80, events=30, measured=0.6, k=0.6, source="own")
    _FEW = config.KDaysGroup(pairs=0, events=0, measured=None, k=0.6, source="all")

    def _table(self, **changes) -> config.KByDays:
        """One group with its own k and two empty ones, with fields replaced."""
        fields = {"groups": (self._OWN, self._FEW, self._FEW), "overall": self._ALL,
                  "min_pairs": 50, "rules": make_k_by_days().rules, "built_from": "test"}
        return config.KByDays(**{**fields, **changes})

    def test_the_groups_cover_every_pair_the_bot_can_buy_once(self):
        assert config.DEADLINE_GAP_GROUPS == ((0, 7), (8, 15), (16, 30))
        days = [day for first, last in config.DEADLINE_GAP_GROUPS for day in range(first, last + 1)]
        assert days == list(range(config.MAX_DEADLINE_GAP_DAYS + 1))
        # No group straddles the two price tiers
        assert config.SHORT_DEADLINE_GAP_DAYS in {last for _, last in config.DEADLINE_GAP_GROUPS}

    def test_the_numbers_the_plan_sets(self):
        assert (config.K_BY_DAYS_MIN_GROUP_PAIRS, config.K_BY_DAYS_MIN_PAIRS,
                config.K_BY_DAYS_SETTLE_DAYS) == (50, 100, 14)
        assert config.K_BY_DAYS_SETTLE_DAYS == config.MODEL_LABEL_SETTLE_DAYS

    @pytest.mark.parametrize("days, k", [(0, 0.45), (7, 0.45), (8, 0.9), (15, 0.9), (16, 0.6),
                                         (30, 0.6), (31, None), (-1, None), (None, None),
                                         (7.0, None), (True, None)])
    def test_a_pair_s_k_is_that_of_its_group_of_days(self, days, k):
        settings = _days_settings()
        assert config.pair_interval_discount(settings, None, 0.25, gap_days=days) == k
        # A held pair's chance is read at the same k, and is none without one
        asks = (0.30, 0.70, 0.55, 0.45)
        assert config.held_pair_kelly_prob(
            "time_series", *asks, settings=settings, category=None, model_p=None,
            gap_days=days) == (None if k is None
                               else config.held_pair_win_prob("time_series", *asks, k))
        # The line names that k and where it came from, or nothing to name
        assert config.pair_k_text(settings, None, 0.25, gap_days=days) == {
            None: None,
            0.45: "k 0.450 (0-7 days between deadlines: the group's own k)",
            0.9: "k 0.900 (8-15 days between deadlines: the group's own k)",
            0.6: "k 0.600 (16-30 days between deadlines: the k of all pairs, as the group has "
                 "too few or none that lost)"}[k]

    def test_the_set_k_and_the_mid_spread_play_no_part_while_it_is_on(self):
        for set_k in (0.5, 1.0):
            settings = _days_settings(interval_discount=set_k)
            for spread in (0.05, 0.25, 0.9, None):
                assert config.pair_interval_discount(settings, "Sports", spread, gap_days=3) == 0.45

    def test_a_model_s_chance_is_refused_while_it_is_on(self):
        with pytest.raises(ValueError, match="while model mode is off"):
            config.pair_interval_discount(_days_settings(), None, 0.25, model_p=0.8, gap_days=3)

    def test_the_largest_share_reads_the_smallest_k(self):
        # The bound on one pair, and so how deep a book is read
        settings = _days_settings(size_cap=1.0, interval_discount=1.0)
        assert config.max_kelly_fraction("time_series", settings) == 0.55
        assert config.max_kelly_fraction("time_series", _days_settings(size_cap=0.2)) == 0.2
        low = make_k_by_days((None, 0.9, 0.3))
        assert low.smallest_k == 0.3
        assert config.max_kelly_fraction("time_series", _days_settings(low, size_cap=1.0)) == 0.7

    def test_every_k_at_1_warns_naming_the_table(self):
        one = _days_settings(make_k_by_days((1.0, 1.0, None), overall=1.0))
        [text] = [w for w in config.live_rule_warnings(one) if "1.00" in w]
        assert text == ("every k in the K by days table is 1.00: time-series Kelly cannot be "
                        "positive, so no time-series trade can size")
        # A set k of 1 alone warns of nothing while the table can size a pair
        assert not any("cannot be positive" in w for w in config.live_rule_warnings(
            _days_settings(interval_discount=1.0)))

    @pytest.mark.parametrize("changes, words", [
        ({"pair_choice": "widest"}, "K by days needs pair_choice 'expected', got 'widest'"),
        ({"k_by_days": "0.45"}, "k_by_days must be a K by days table or None, got '0.45'"),
        ({"spread_band": (0.2, 0.8)},
         "K by days was measured under other rules: spread band none, not 0.2-0.8"),
        ({"tier_floors": False}, "K by days was measured under other rules: tier floors on, not off"),
        ({"buy_min_days_to_close": 7},
         "K by days was measured under other rules: skip if closing within off, not 7 days"),
        ({"exclude_categories": ("Sports",), "exclude_tags": ("Tennis",)},
         "K by days was measured under other rules: exclude categories none, not Sports; "
         "exclude tags none, not Tennis"),
    ], ids=["widest", "not-a-table", "band", "floors", "closing", "excluded"])
    def test_settings_it_does_not_go_with_are_refused(self, changes, words):
        with pytest.raises(ValueError) as err:
            _days_settings(**changes)
        assert str(err.value) == words

    @pytest.mark.parametrize("changes", [
        {"size_cap": 0.5}, {"interval_discount": 0.4}, {"rebalance": True},
        {"rebalance": True, "min_price_move": 0.05, "rebalance_min_days_to_maturity": 7},
        {"rebalance_wait_days": 3}, {"sell_at": 0.9, "sell_min_days": 3}])
    def test_settings_that_move_no_pair_in_or_out_are_free(self, changes):
        assert _days_settings(**changes).k_by_days == make_k_by_days()

    def test_one_source_of_k_at_a_time(self):
        for fixed, source, words in (
                (config.CATEGORY_K_FIXED_TOGGLES, {"category_k": make_k_table()}, "per-category k"),
                (config.MODEL_FIXED_TOGGLES, {"model": make_model_pin()}, "model mode")):
            with pytest.raises(ValueError, match=(
                    f"^{words} needs .*k_by_days None; got .*k_by_days KByDays\\(")):
                _days_settings(**{**fixed, "k_by_days": make_k_by_days()}, **source)

    def test_excluded_names_match_in_any_order_and_case(self):
        table = make_k_by_days(exclude_categories=("Sports", "Politics"), exclude_tags=("Soccer",))
        settings = _days_settings(table, exclude_categories=("politics", "SPORTS"),
                                  exclude_tags=("soccer",))
        assert table.rules.broken_by(settings) == []
        with pytest.raises(ValueError, match="exclude tags Soccer, not none"):
            _days_settings(table, exclude_categories=("Politics", "Sports"))

    def test_the_rule_on_one_event_s_deadlines_never_stops_a_run(self):
        # It is a constant of config.py, not a setting, so only saving checks it
        off = make_k_by_days(same_event_ladders=False)
        assert off.rules.same_event_ladders is False
        assert _days_settings(off).k_by_days is off

    def test_the_seed_and_config_py_are_off(self):
        assert config.K_BY_DAYS is None
        assert config.LIVE_DEFAULTS_SEED.k_by_days is None
        assert config.live_settings().k_by_days is None

    @pytest.mark.parametrize("changes, words", [
        ({"groups": (_OWN, _FEW)}, "groups must hold 3 groups"),
        ({"groups": (_OWN, _FEW, None)}, "groups must hold 3 groups"),
        ({"overall": _FEW}, "overall must be measured on pairs of which at least one lost"),
        ({"overall": None}, "overall must be measured on pairs of which at least one lost"),
        ({"min_pairs": 81}, "0-7 days: a group of 80 pairs with measured 0.45 (at least 81 pairs "
                            "and one that lost use their own k) must be all, got 'own'"),
        ({"min_pairs": 0}, "min_pairs must be a whole number, 1 or more"),
        ({"min_pairs": True}, "min_pairs must be a whole number, 1 or more"),
        ({"groups": (_OWN, _FEW, dataclasses.replace(_FEW, k=0.5))},
         "16-30 days: its k must be the k of all pairs 0.6, got 0.5"),
        ({"overall": dataclasses.replace(_ALL, pairs=81)},
         "the groups' pairs must add up to the 81 pairs of all"),
        ({"overall": dataclasses.replace(_ALL, events=29)},
         "the 29 events of all pairs do not fit the groups'"),
        ({"overall": dataclasses.replace(_ALL, events=31)},
         "the 31 events of all pairs do not fit the groups'"),
        ({"rules": None}, "rules must be the rules it was measured under"),
        ({"built_from": " "}, "built_from must be one printable line"),
        ({"built_from": "a\nb"}, "built_from must be one printable line"),
    ])
    def test_a_table_that_breaks_a_rule_is_refused(self, changes, words):
        self._table()
        with pytest.raises(ValueError, match=re.escape(words)):
            self._table(**changes)

    def test_a_large_group_with_no_losing_pair_uses_the_k_of_all_pairs(self):
        none_lost = config.KDaysGroup(pairs=60, events=20, measured=0.0, k=0.6, source="all")
        overall = dataclasses.replace(self._ALL, pairs=140, events=50)
        table = self._table(groups=(self._OWN, none_lost, self._FEW), overall=overall)
        assert table.lookup(10).k == 0.6
        # ... never a k of 0, which would price its pairs as sure to win
        with pytest.raises(ValueError, match="k must be above 0"):
            dataclasses.replace(none_lost, k=0.0, source="own")

    @pytest.mark.parametrize("changes, words", [
        ({"pairs": -1}, "pairs must be a whole number, 0 or more"),
        ({"pairs": 80.0}, "pairs must be a whole number, 0 or more"),
        ({"pairs": True}, "pairs must be a whole number, 0 or more"),
        ({"events": 0}, "events must be from 1 to the 80 pairs"),
        ({"events": 81}, "events must be from 1 to the 80 pairs"),
        ({"measured": None}, "measured must be None exactly when there are no pairs"),
        ({"pairs": 0, "events": 0}, "measured must be None exactly when there are no pairs"),
        ({"measured": float("nan")}, "measured must be a finite number"),
        ({"k": 1.5, "measured": 1.5}, "k must be a finite number from 0 to 1"),
        ({"k": 0.5}, "an own k must be the measured one held at 1 at most"),
        ({"source": "band"}, "source must be one of own, all"),
        ({"source": ["own"]}, "source must be one of own, all"),
    ])
    def test_a_group_that_breaks_a_rule_is_refused(self, changes, words):
        with pytest.raises(ValueError, match=re.escape(words)):
            dataclasses.replace(self._OWN, **changes)

    def test_a_measured_k_above_1_is_held_at_1(self):
        assert dataclasses.replace(self._OWN, measured=1.4, k=1.0).k == 1.0

    def test_two_tables_with_the_same_values_are_equal_with_one_name(self):
        assert make_k_by_days() == make_k_by_days()
        assert make_k_by_days().digest == make_k_by_days().digest
        assert re.fullmatch(r"[0-9a-f]{16}", make_k_by_days().digest)
        assert make_k_by_days((0.46, 0.9, None)).digest != make_k_by_days().digest
        assert repr(make_k_by_days()) == (f"KByDays({make_k_by_days().digest}, 0-7 days 0.450, "
                                          "8-15 days 0.900, 16-30 days 0.600)")

    def test_a_table_too_long_to_read_back_is_refused(self):
        with pytest.raises(ValueError, match="over the 32768-byte limit"):
            make_k_by_days(built_from="x" * config.K_BY_DAYS_MAX_BYTES)


class TestKByDaysFile:
    """The K by days values as JSON, and the file a backtest leaves them in."""

    _TABLES = {
        "plain": lambda: make_k_by_days(),
        "every rule set": lambda: make_k_by_days(
            (0.2, 1.0, 0.7), tier_floors=False, spread_band=(0.2, 0.8), buy_min_days_to_close=14,
            exclude_categories=("Politics", "Sports"), exclude_tags=("Sports/Soccer", "Fed"),
            same_event_ladders=False),
    }

    @staticmethod
    def _changed(change) -> str:
        """The plain table's JSON text after `change` edits its object in place."""
        obj = config.k_by_days_to_json(make_k_by_days())
        change(obj)
        return json.dumps(obj)

    @pytest.mark.parametrize("name", _TABLES)
    def test_a_table_reads_back_equal(self, name):
        table = self._TABLES[name]()
        text = config.k_by_days_text(table)
        back = config.load_k_by_days_json(text)
        assert back == table and back.digest == table.digest
        assert config.k_by_days_text(back) == text
        config.K_BY_DAYS_FILE.write_text(text, encoding="utf-8")
        assert config.read_k_by_days_file() == table

    def test_the_name_git_leaves_out_and_the_test_isolation(self, tmp_path):
        assert config.K_BY_DAYS_FILENAME == "k_by_days.json"
        ignored = (pathlib.Path(config.PROJECT_ROOT) / ".gitignore").read_text(
            encoding="utf-8").splitlines()
        assert "/k_by_days.json" in ignored and "/.k_by_days.json.*.tmp" in ignored
        assert config.K_BY_DAYS_FILE == tmp_path / config.K_BY_DAYS_FILENAME
        assert config.read_k_by_days_file() is None

    @pytest.mark.parametrize("change, words", [
        (lambda o: o.update(format="k-by-days-v2"), "\"format\" must be 'k-by-days-v1'"),
        (lambda o: o.pop("rules"), 'the K by days table lacks "rules"'),
        (lambda o: o.update(extra=1), "the K by days table holds an unknown key 'extra'"),
        (lambda o: o.update(rules=[]), '"rules" must be an object'),
        (lambda o: o["rules"].pop("exclude_tags"), '"rules" lacks "exclude_tags"'),
        (lambda o: o["rules"].update(tier_floors=1), "tier_floors must be True or False"),
        (lambda o: o["rules"].update(same_event_ladders=1), "same_event_ladders must be"),
        (lambda o: o.update(min_pairs=50.0), '"min_pairs" must be a whole number'),
        (lambda o: o["groups"].pop(), '"groups" must be a list of 3'),
        (lambda o: o["groups"].reverse(), "0-7 days is missing or not in its place"),
        (lambda o: o["groups"][1].update(days=[8, 14]), "8-15 days is missing or not in its place"),
        (lambda o: o["groups"].__setitem__(0, 3), "0-7 days is missing or not in its place"),
        (lambda o: o["groups"][0].pop("events"), '0-7 days lacks "events"'),
        (lambda o: o["groups"][0].update(pairs=200.0), '0-7 days: "pairs" must be a whole number'),
        (lambda o: o["groups"][0].update(k=True), '0-7 days: "k" must be a number'),
        (lambda o: o["groups"][0].update(k=None), '0-7 days: "k" must be a number'),
        (lambda o: o["groups"][0].update(k=0.5), "0-7 days: an own k must be the measured one"),
        (lambda o: o.update(all=None), "all pairs must be an object"),
    ])
    def test_a_damaged_table_is_refused(self, change, words):
        with pytest.raises(ValueError, match=re.escape(words)):
            config.load_k_by_days_json(self._changed(change))

    @pytest.mark.parametrize("text, words", [
        ("{", "Expecting property name"), ("[]", "must be an object"), ("", "Expecting value"),
        ('{"a":1,"a":2}', "given twice"), ('{"a":NaN}', "NaN"),
        ("[" * 200_000, "limit"), (None, "must be given as JSON text"),
        (" " * 32_769, "over the 32768-byte limit"), ("\ud800", "not valid Unicode")])
    def test_text_that_is_no_table_is_refused(self, text, words):
        with pytest.raises(ValueError, match=re.escape(words)):
            config.load_k_by_days_json(text)

    def test_a_file_that_cannot_be_used_is_refused_naming_it(self):
        path = config.K_BY_DAYS_FILE
        for data, words in ((b"{", "Expecting property name"), (b"\xff\xfe{}", "0xff"),
                            (b" " * (config.K_BY_DAYS_MAX_BYTES + 1),
                             "the K by days table's text is over the 32768-byte limit "
                             "(K_BY_DAYS_MAX_BYTES)")):
            path.write_bytes(data)
            with pytest.raises(ValueError, match=re.escape(words)) as err:
                config.read_k_by_days_file()
            assert str(err.value).startswith(f"{path}: ")
        path.unlink()
        path.mkdir()
        with pytest.raises(ValueError, match="not a regular file"):
            config.read_k_by_days_file()
