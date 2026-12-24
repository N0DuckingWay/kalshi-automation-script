"""
File: test_model_yardstick.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests the yardstick: every trained model, and three simple forecasts,
    scored on the same hours and the same purchases, each beside its
    difference from Kalshi's own price. Covers which hours the saved settings
    would have bought in (one per event, live run hours, the price band, the
    tier floors, "Skip if closing within" and the exclusions of both
    contracts), how ties are broken, what is left out and counted, and that
    the backtest keeps the result with its model results.

Dependencies:
    kalshi_betting.backtester (yardstick_forecasts, yardstick_purchases,
    compare_on, _model_yardstick, _model_results, model_results_problems),
    model_lab (YardstickHours, MonthlyK, compare_forecasts) and config.
    make_k_table, make_k_by_days and make_model_pin come from conftest.py.

Notes:
    Nothing is trained and nothing is read from disk: each test hands over a
    few made-up hours, small enough to work out by hand. What the training
    writes, and the reader that gives these hours, are tested in
    test_model_lab.py; the page's section in test_model_page.py.
"""
import copy
import logging
import math
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest

from kalshi_betting import backtester, config, model_lab

from . import model_results_fixture as fx
from .conftest import make_k_by_days, make_k_table, make_model_pin

# The first tested month, and a deadline for both contracts well after it
MONTH = date(2026, 6, 1)
NEXT_MONTH = date(2026, 7, 1)
LATER = (date(2026, 9, 1), date(2026, 9, 11))
# 9 AM Pacific on 1 June 2026, a scheduled live run hour, and 12 AM, which is not one
NINE = int(datetime(2026, 6, 1, 16, tzinfo=UTC).timestamp())
MIDNIGHT = int(datetime(2026, 6, 1, 7, tzinfo=UTC).timestamp())
HOUR = 3_600
FEE = 0.02


def _settings(**changes) -> config.LiveSettings:
    """Saved settings with a 10 to 90 cent band, no tier floors, k 0.5 and nothing excluded."""
    plain = {"spread_band": (0.10, 0.90), "tier_floors": False, "interval_discount": 0.5,
             "exclude_categories": None, "exclude_tags": None, "buy_min_days_to_close": None}
    return replace(config.live_settings(), **{**plain, **changes})


def _pair(name: str, event: str, *, deadlines=LATER, a=("Crypto", "BTC"), b=("Crypto", "BTC")
          ) -> dict:
    """One pair: its name, its event group, its two deadlines and each contract's (category, tag)."""
    return {"name": name, "event": event, "deadlines": deadlines, "a": a, "b": b}


def _hour(pair: str, ts: int, *, yes_a=0.20, yes_b=0.60, paid=1, **forecasts) -> dict:
    """One hour of a pair: the two YES asks (each NO ask is $1 less the YES ask) and its forecasts."""
    return {"pair": pair, "ts": ts, "yes_a": yes_a, "yes_b": yes_b, "paid": paid,
            "forecasts": forecasts}


def _hours(pairs: list[dict], rows: list[dict], *, ks=(0.8, 0.4)) -> model_lab.YardstickHours:
    """
    Build the test hours the backtester is handed, from pairs and rows written by hand.

    Args:
        pairs (list[dict]): _pair's.
        rows (list[dict]): _hour's, in any order.
        ks (tuple): The k of each tested month, June and July 2026.

    Returns:
        model_lab.YardstickHours: The hours, in the reader's own order.
    """
    pairs = sorted(pairs, key=lambda pair: pair["name"])
    place = {pair["name"]: at for at, pair in enumerate(pairs)}
    rows = sorted(rows, key=lambda row: (row["pair"], row["ts"]))
    groups = tuple(sorted({pair["event"] for pair in pairs}))
    kinds = list(dict.fromkeys(kind for row in rows for kind in row["forecasts"]))
    asks = np.array([[row["yes_a"], 1 - row["yes_a"], row["yes_b"], 1 - row["yes_b"]]
                     for row in rows]).reshape(-1, 4)
    ts = np.array([row["ts"] for row in rows], dtype=np.int64)
    pair = np.array([place[row["pair"]] for row in rows], dtype=np.int64)
    start = int(datetime(2026, 7, 1, tzinfo=UTC).timestamp())
    return model_lab.YardstickHours(
        tickers=tuple((f"{one['name']}-A", f"{one['name']}-B") for one in pairs), groups=groups,
        months=(MONTH, NEXT_MONTH),
        month_k=tuple(model_lab.MonthlyK(k, 0.3, 0.3 * k, 40, 900) for k in ks),
        final_k=None,
        deadline_a=np.array([one["deadlines"][0].toordinal() for one in pairs]),
        deadline_b=np.array([one["deadlines"][1].toordinal() for one in pairs]),
        gap_days=np.array([(one["deadlines"][1] - one["deadlines"][0]).days for one in pairs]),
        category_a=tuple(one["a"][0] for one in pairs), tag_a=tuple(one["a"][1] for one in pairs),
        category_b=tuple(one["b"][0] for one in pairs), tag_b=tuple(one["b"][1] for one in pairs),
        label_known_ts=np.full(len(pairs), 1_900_000_000), pair=pair, ts=ts,
        month=(ts >= start).astype(np.int64),
        group=np.array([groups.index(one["event"]) for one in pairs], dtype=np.int64)[pair],
        live_run=np.isin(ts, model_lab._live_run_hours(date(2026, 5, 31), date(2026, 8, 1))),
        paid=np.array([row["paid"] for row in rows], dtype=np.int8),
        break_even=asks[:, 0] + asks[:, 3] + FEE, asks=asks,
        forecasts={kind: np.array([row["forecasts"].get(kind, np.nan) for row in rows])
                   for kind in kinds})


def _bought(hours, settings, **options) -> list[tuple[str, int]]:
    """What yardstick_purchases picks, as (pair's name, hours after 9 AM on 1 June)."""
    return [(hours.tickers[hours.pair[at]][0][:-2], (int(hours.ts[at]) - NINE) / HOUR)
            for at in backtester.yardstick_purchases(hours, settings, **options)]


# ── The simple forecasts ──────────────────────────────────────────────────────

class TestTheSimpleForecasts:
    """Kalshi's price, the month's k and the saved k, each 1 - k x the gap between middle prices."""

    def test_each_is_one_less_k_times_the_gap(self):
        july = int(datetime(2026, 7, 5, 16, tzinfo=UTC).timestamp())
        hours = _hours([_pair("P", "E")], [_hour("P", NINE, logit=0.7),
                                           _hour("P", july, yes_b=0.50, logit=0.6)])
        found = backtester.yardstick_forecasts(hours, 0.5)
        # Gaps of 40 and 30 cents; June's k is 0.8 and July's 0.4
        assert list(found) == ["price", "month_k", "saved_k", "logit"]
        np.testing.assert_allclose(found["price"], [0.60, 0.70])
        np.testing.assert_allclose(found["month_k"], [1 - 0.8 * 0.4, 1 - 0.4 * 0.3])
        np.testing.assert_allclose(found["saved_k"], [0.80, 0.85])
        assert found["logit"].tolist() == [0.7, 0.6]
        assert tuple(config.MODEL_YARDSTICK_NAMES) == ("price", "month_k", "saved_k")

    def test_nothing_saved_leaves_the_saved_k_out(self):
        hours = _hours([_pair("P", "E")], [_hour("P", NINE, logit=0.7)])
        assert list(backtester.yardstick_forecasts(hours, None)) == ["price", "month_k", "logit"]


# ── Which purchases ───────────────────────────────────────────────────────────

class TestWhichPurchases:
    """The first hour the saved settings would have bought each event, and which of its pairs."""

    def test_one_per_event_at_the_first_hour_it_is_worth_its_price(self):
        # At k 0.5 a 40-cent gap is worth 80 cents against 62; a 12-cent gap costs 90
        # with the fee and is worth 94; an 8-cent gap is under the band
        hours = _hours([_pair("P", "E1"), _pair("Q", "E1"), _pair("R", "E2")], [
            _hour("P", NINE, yes_b=0.28), _hour("P", NINE + HOUR), _hour("P", NINE + 2 * HOUR),
            _hour("Q", NINE + 2 * HOUR, yes_b=0.70), _hour("R", NINE + 3 * HOUR, yes_b=0.32)])
        assert _bought(hours, _settings()) == [("P", 1), ("R", 3)]

    def test_only_at_an_hour_a_live_run_starts(self):
        hours = _hours([_pair("P", "E")], [_hour("P", MIDNIGHT), _hour("P", NINE)])
        assert hours.live_run.tolist() == [False, True]
        assert _bought(hours, _settings()) == [("P", 0)]

    def test_never_when_the_chance_does_not_beat_the_price(self):
        # A k of 1 prices the pair at Kalshi's own chance, which the fee always beats
        hours = _hours([_pair("P", "E")], [_hour("P", NINE)])
        assert _bought(hours, _settings(interval_discount=1.0)) == []

    def test_the_highest_expected_monthly_return_wins_the_hour(self):
        # Both are worth buying. NEAR pays out in about 2 weeks and FAR in 3 months, so
        # NEAR earns more a month though FAR's gap is wider
        near = _pair("NEAR", "E", deadlines=(date(2026, 6, 10), date(2026, 6, 14)))
        hours = _hours([near, _pair("FAR", "E")],
                       [_hour("NEAR", NINE), _hour("FAR", NINE, yes_b=0.65)])
        assert _bought(hours, _settings()) == [("NEAR", 0)]
        scores = [config.expected_monthly_return(1 - 0.5 * gap, 0.2 + 1 - (0.2 + gap), FEE, days)
                  for gap, days in ((0.40, 13), (0.45, 102))]
        assert scores[0] > scores[1] > 0

    def test_the_months_run_to_the_later_deadline(self):
        # Alike but for the later deadline, so the pair that pays out sooner earns more a month
        hours = _hours([_pair("A", "E", deadlines=(date(2026, 9, 1), date(2026, 9, 21))),
                        _pair("B", "E", deadlines=(date(2026, 9, 1), date(2026, 9, 6)))],
                       [_hour("A", NINE), _hour("B", NINE)])
        assert _bought(hours, _settings()) == [("B", 0)]

    def test_ties_go_to_the_widest_ask_gap_and_then_the_names(self, monkeypatch):
        # Two pairs alike in every way but their names
        hours = _hours([_pair("B", "E"), _pair("A", "E")], [_hour("B", NINE), _hour("A", NINE)])
        assert _bought(hours, _settings()) == [("A", 0)]
        # With every score equal, the wider gap is taken whatever its name
        monkeypatch.setattr(backtester, "expected_monthly_return", lambda *_: 1.0)
        hours = _hours([_pair("B", "E"), _pair("A", "E")],
                       [_hour("B", NINE, yes_b=0.65), _hour("A", NINE)])
        assert _bought(hours, _settings()) == [("B", 0)]

    def test_the_band_and_the_tier_floors(self):
        rows = [_hour("P", NINE), _hour("P", NINE + HOUR, yes_b=0.50)]
        hours = _hours([_pair("P", "E")], rows)
        assert _bought(hours, _settings(spread_band=(0.10, 0.35))) == [("P", 1)]
        assert _bought(hours, _settings(spread_band=(0.45, 0.90))) == []
        # A tier floor asks more of deadlines far apart than the band's own floor does
        floor = config.live_time_series_floor(10, _settings(tier_floors=True))
        assert floor > 0.10
        hours = _hours([_pair("P", "E")], [_hour("P", NINE, yes_b=0.20 + floor - 0.01),
                                           _hour("P", NINE + HOUR, yes_b=0.20 + floor + 0.01)])
        assert _bought(hours, _settings(tier_floors=True)) == [("P", 1)]
        assert _bought(hours, _settings()) == [("P", 0)]

    def test_the_tier_floor_is_the_one_for_the_pair_s_own_deadlines(self):
        # 25 days between the deadlines asks for a wider gap than one day does, and a gap
        # between the two floors is enough for neither the pair nor the hour
        saved = _settings(tier_floors=True)
        near, far = (config.live_time_series_floor(days, saved) for days in (1, 25))
        assert far > near + 0.05
        apart = _pair("P", "E", deadlines=(date(2026, 9, 1), date(2026, 9, 26)))
        rows = [_hour("P", NINE, yes_b=0.20 + near + 0.02),
                _hour("P", NINE + HOUR, yes_b=0.20 + far + 0.01)]
        assert _bought(_hours([apart], rows), saved) == [("P", 1)]
        # One day apart, the first hour's gap is enough
        close = _pair("P", "E", deadlines=(date(2026, 9, 1), date(2026, 9, 2)))
        assert _bought(_hours([close], rows), saved) == [("P", 0)]

    def test_skip_if_closing_within_reads_the_start_of_the_deadlines_day(self):
        # A's deadline is 8 June: 00:00 UTC that day is 6 days and 8 hours after 9 AM on
        # 1 June, so a 7-day rule refuses it and a 3-day rule does not
        close = _pair("P", "E", deadlines=(date(2026, 6, 8), date(2026, 6, 30)))
        hours = _hours([close], [_hour("P", NINE)])
        assert _bought(hours, _settings(buy_min_days_to_close=7)) == []
        assert _bought(hours, _settings(buy_min_days_to_close=3)) == [("P", 0)]
        # Exactly the fewest days passes: 5 PM Pacific is 00:00 UTC, 7 days to the hour
        exact = int(datetime(2026, 6, 1, tzinfo=UTC).timestamp())
        hours = _hours([close], [_hour("P", exact), _hour("P", exact + HOUR)])
        assert _bought(hours, _settings(buy_min_days_to_close=7)) == [("P", -16)]

    def test_both_contracts_must_pass_the_exclusions(self):
        pairs = [_pair("A", "E1", a=("Sports", "Golf")), _pair("B", "E2", b=("Sports", "Golf")),
                 _pair("C", "E3", b=("Crypto", "ETH")), _pair("D", "E4", b=(None, "General")),
                 _pair("E", "E5")]
        hours = _hours(pairs, [_hour(pair["name"], NINE) for pair in pairs])
        assert [name for name, _ in _bought(hours, _settings())] == ["A", "B", "C", "D", "E"]
        # While anything is excluded, a contract with no category is left out too
        assert [name for name, _ in _bought(hours, _settings(
            exclude_categories=("Sports",)))] == ["C", "E"]
        assert [name for name, _ in _bought(hours, _settings(
            exclude_tags=("Crypto · ETH",)))] == ["A", "B", "E"]

    @pytest.mark.parametrize("changes", [
        {**config.CATEGORY_K_FIXED_TOGGLES, "category_k": make_k_table(0.99)},
        {**config.MODEL_FIXED_TOGGLES, "model": make_model_pin()}], ids=["category_k", "model"])
    def test_the_single_k_picks_even_when_something_else_is_saved(self, changes):
        saved = _settings(**changes)
        # Per-category k of 0.99 would find nothing worth buying; the saved single k does
        hours = _hours([_pair("P", "E")], [_hour("P", NINE, logit=0.01)])
        assert _bought(hours, saved) == [("P", 0)]
        # Model mode's own band runs from 0 to 100 cents, with no closing rule
        narrow = _hours([_pair("P", "E", deadlines=(date(2026, 6, 2), date(2026, 6, 12)))],
                        [_hour("P", NINE, yes_b=0.26)])
        if saved.model is not None:
            assert _bought(narrow, saved) == [("P", 0)]
        assert _bought(narrow, _settings()) == []

    def test_another_chance_and_a_part_of_the_hours(self):
        hours = _hours([_pair("P", "E1"), _pair("Q", "E2")], [
            _hour("P", NINE, logit=0.5), _hour("P", NINE + HOUR, logit=0.9),
            _hour("Q", NINE), _hour("Q", NINE + HOUR, logit=0.63)])
        chance = hours.forecasts["logit"]
        # A model's own chance buys only where it beats 62 cents, and a missing one never does
        assert _bought(hours, _settings(), chance=chance) == [("P", 1), ("Q", 1)]
        assert _bought(hours, _settings(), among=hours.ts > NINE) == [("P", 1), ("Q", 1)]
        assert _bought(hours, _settings(), among=np.zeros(4, dtype=bool)) == []


# ── The comparison ────────────────────────────────────────────────────────────

def _run_of(monkeypatch, hours, kinds=("logit",)):
    """A training run whose forecasts file gives these hours."""
    from types import SimpleNamespace
    read = []
    monkeypatch.setattr(model_lab, "yardstick_hours",
                        lambda path, wanted: read.append((path, tuple(wanted))) or hours)
    return SimpleNamespace(predictions_file="predictions.sqlite",
                           final_models=tuple((kind, "", "", None, None) for kind in kinds)), read


class TestTheComparison:
    """Every forecast is scored on the same rows, and what is left out is counted."""

    def _hours(self):
        """Three events: E1 and E2 buy in the first live hour, E3 later; E2's model forecast is missing."""
        return _hours([_pair("P", "E1"), _pair("Q", "E2"), _pair("R", "E3"), _pair("S", "E4")], [
            _hour("P", NINE, paid=0, logit=0.5), _hour("P", NINE + HOUR, paid=0, logit=0.4),
            _hour("Q", NINE), _hour("R", NINE + 5 * HOUR, logit=0.9),
            _hour("S", NINE + 6 * HOUR, logit=0.8)])

    def test_the_scores_are_the_hand_worked_ones(self, monkeypatch):
        hours = self._hours()
        run, read = _run_of(monkeypatch, hours)
        found = backtester._model_yardstick(run, _settings())
        assert read == [("predictions.sqlite", ("logit",))]
        assert found.forecasts == ("price", "month_k", "saved_k", "logit")
        # Four purchases; Q's has no Logit forecast, so it is left out for all of them
        bought = found.purchases
        assert (bought.rows, bought.events, bought.left_out) == (3, 3, 1)
        assert bought.share_paid == pytest.approx(2 / 3)
        price, logit = bought.scores["price"], bought.scores["logit"]
        assert price["log_loss"] == pytest.approx(-(math.log(0.4) + 2 * math.log(0.6)) / 3)
        assert logit["log_loss"] == pytest.approx(
            -(math.log(0.5) + math.log(0.9) + math.log(0.8)) / 3)
        assert logit["brier_score"] == pytest.approx((0.25 + 0.01 + 0.04) / 3)
        # The saved k is 0.5, so every 40-cent gap is worth 80 cents
        assert bought.scores["saved_k"]["log_loss"] == pytest.approx(
            -(math.log(0.2) + 2 * math.log(0.8)) / 3)
        assert (price["accuracy_ratio"], logit["accuracy_ratio"]) == (0.0, 1.0)
        assert price["average_gap"] == pytest.approx(0.6 - 2 / 3)
        assert logit["average_gap"] == pytest.approx((0.5 + 0.9 + 0.8) / 3 - 2 / 3)
        difference, low, high = logit["against"]["log_loss"]
        assert difference == pytest.approx(logit["log_loss"] - price["log_loss"])
        assert low <= difference <= high

    def test_the_first_live_hours_purchases_are_counted_and_taken_out(self, monkeypatch):
        run, _ = _run_of(monkeypatch, self._hours())
        found = backtester._model_yardstick(run, _settings())
        # P and Q were bought at 9 AM, the first live hour any pair could be bought in
        assert found.first_hour_purchases == 2
        assert (found.without_first.rows, found.without_first.left_out) == (2, 0)
        assert found.without_first.scores["logit"]["log_loss"] == pytest.approx(
            -(math.log(0.9) + math.log(0.8)) / 2)
        # An hour at which no live run starts is never the first one
        earlier = _hours([_pair("P", "E1")], [_hour("P", MIDNIGHT, logit=0.5),
                                              _hour("P", NINE, logit=0.5)])
        run, _ = _run_of(monkeypatch, earlier)
        assert backtester._model_yardstick(run, _settings()).first_hour_purchases == 1

    def test_every_test_hour_is_scored_too(self, monkeypatch):
        run, _ = _run_of(monkeypatch, self._hours())
        found = backtester._model_yardstick(run, _settings()).hours
        assert (found.rows, found.events, found.left_out) == (4, 3, 1)
        assert found.scores["price"]["log_loss"] == pytest.approx(
            -(2 * math.log(0.4) + 2 * math.log(0.6)) / 4)

    def test_nothing_saved_leaves_the_purchases_out_and_says_so(self, monkeypatch):
        run, _ = _run_of(monkeypatch, self._hours())
        found = backtester._model_yardstick(run, None)
        assert (found.purchases, found.without_first, found.rules) == (None, None, None)
        assert "no live settings are saved" in found.why_no_purchases
        assert found.forecasts == ("price", "month_k", "logit") and found.hours.rows == 4

    @pytest.mark.parametrize("changes, not_used", [
        ({}, None),
        ({**config.CATEGORY_K_FIXED_TOGGLES, "category_k": make_k_table()}, "category_k"),
        ({**config.MODEL_FIXED_TOGGLES, "model": make_model_pin("logit")}, "logit")],
        ids=["k", "category_k", "model"])
    def test_what_picked_them_is_recorded(self, monkeypatch, changes, not_used):
        run, _ = _run_of(monkeypatch, self._hours())
        saved = _settings(**changes)
        rules = backtester._model_yardstick(run, saved).rules
        assert rules == {"k": 0.5, "spread_band": saved.spread_band,
                         "tier_floors": saved.tier_floors,
                         "buy_min_days_to_close": saved.buy_min_days_to_close,
                         "not_used": not_used}

    def test_k_by_days_is_named_as_not_used(self, monkeypatch):
        run, _ = _run_of(monkeypatch, self._hours())
        table = make_k_by_days()
        saved = _settings(k_by_days=table, pair_choice=config.PAIR_CHOICE_EXPECTED,
                          spread_band=table.rules.spread_band,
                          tier_floors=table.rules.tier_floors,
                          buy_min_days_to_close=table.rules.buy_min_days_to_close,
                          exclude_categories=table.rules.exclude_categories,
                          exclude_tags=table.rules.exclude_tags)
        assert backtester._model_yardstick(run, saved).rules["not_used"] == "k_by_days"

    def test_no_test_hour_at_all_is_scored_as_nothing(self, monkeypatch):
        run, _ = _run_of(monkeypatch, _hours([], []), kinds=())
        found = backtester._model_yardstick(run, _settings())
        assert (found.hours.rows, found.purchases.rows, found.first_hour_purchases) == (0, 0, 0)
        assert found.hours.scores["price"]["log_loss"] is None


# ── What the backtest keeps ───────────────────────────────────────────────────

class TestTheLayout:
    """The yardstick travels with the model results, and each broken rule of its shape is named."""

    def test_the_fixtures_yardstick_keeps_every_rule(self):
        for saved in fx.SAVED_CHOICES:
            results = fx.model_results(saved=saved)
            assert results.yardstick is not None
            assert backtester.model_results_problems(results) == []
            assert (results.yardstick.purchases is None) == (saved is None)

    @pytest.mark.parametrize("changes, words", [
        ({"forecasts": ("price", "logit")}, "are not the simple ones and then every trained kind"),
        ({"months": ()}, "months are not the tested months in order"),
        ({"months": ((date(2026, 9, 1), 0.5),)}, "are not (month, k, average gap"),
        ({"hours": None}, "yardstick's hours is a NoneType, not a ForecastComparison"),
        ({"purchases": None}, "yardstick's purchases is a NoneType"),
        ({"first_hour_purchases": -1}, "first_hour_purchases is not a whole number"),
        ({"rules": {"k": 0.5}}, "rules do not name the k"),
        ({"why_no_purchases": "none"}, "holds purchases and says why it has none"),
    ], ids=lambda value: value if isinstance(value, str) else "")
    def test_each_broken_rule_is_named(self, changes, words):
        results = fx.model_results()
        results.yardstick = replace(results.yardstick, **changes)
        problems = backtester.model_results_problems(results)
        assert any(words in problem for problem in problems), problems

    @pytest.mark.parametrize("change, words", [
        (lambda c: replace(c, rows=-1), "are not all whole numbers"),
        (lambda c: replace(c, events=c.rows + 1), "events in"),
        (lambda c: replace(c, share_paid=2.0), "its share_paid 2.0"),
        (lambda c: replace(c, scores={}), "its scores do not name"),
        (lambda c: _scored(c, "log_loss", -1.0), "log_loss is -1.0"),
        (lambda c: _scored(c, "against", {}), "against does not name the log loss"),
        (lambda c: _against(c, (0.1, 0.2, 0.3)), "not a difference inside its range"),
        (lambda c: _against(c, 0.1), "is not a (difference, low, high) tuple"),
    ], ids=["rows", "events", "share", "names", "score", "against", "range", "tuple"])
    def test_each_broken_comparison_is_named(self, change, words):
        results = fx.model_results()
        results.yardstick = replace(results.yardstick,
                                    hours=change(copy.deepcopy(results.yardstick.hours)))
        problems = backtester.model_results_problems(results)
        assert any(words in problem for problem in problems), problems

    def test_a_yardstick_that_cannot_be_read_costs_only_itself(self, monkeypatch, caplog):
        from .test_backtester import _stub_scored, _training_run
        _stub_scored(monkeypatch, {"logit": []}, set())
        monkeypatch.setattr(model_lab, "daily_forecasts", lambda *_: {})

        def refuse(*_):
            """Stand in for a forecasts file with no yardstick tables."""
            raise model_lab.ModelLabError("train again")

        monkeypatch.setattr(model_lab, "yardstick_hours", refuse)
        run = _training_run(("logit",), (MONTH,), MONTH + timedelta(days=60))
        with caplog.at_level(logging.WARNING):
            results = backtester._model_results(
                run, saved=backtester._saved_rule(None, None, 1.0), entries=[],
                saved_entries=None, start_date=MONTH, initial_balance=1_000.0, run_k=0.75,
                series_categories=None)
        assert results is not None and results.yardstick is None and results.views
        assert "could not be compared with Kalshi's price (train again)" in caplog.text

    def test_a_yardstick_that_breaks_its_layout_costs_only_itself(self, monkeypatch, caplog):
        # A comparison over other months than the replays': the replays and
        # their scores stand, and one warning says what is missing and why
        from .test_backtester import _stub_scored, _training_run
        _stub_scored(monkeypatch, {"logit": []}, set())
        monkeypatch.setattr(model_lab, "daily_forecasts", lambda *_: {})
        monkeypatch.setattr(model_lab, "yardstick_hours", lambda *_: _hours(
            [_pair("P", "E")], [_hour("P", NINE, logit=0.7)]))
        run = _training_run(("logit",), (MONTH,), MONTH + timedelta(days=60))
        with caplog.at_level(logging.WARNING):
            results = backtester._model_results(
                run, saved=backtester._saved_rule(None, None, 1.0), entries=[],
                saved_entries=None, start_date=MONTH, initial_balance=1_000.0, run_k=0.75,
                series_categories=None)
        assert results is not None and results.yardstick is None and results.views
        [said] = [record.getMessage() for record in caplog.records]
        assert "could not be compared with Kalshi's price" in said
        assert "yardstick's months are not the tested months in order" in said


def _scored(comparison, score, value):
    """A comparison with one of the price's figures changed."""
    comparison.scores["price"][score] = value
    return comparison


def _against(comparison, figures):
    """A comparison with the price's log-loss difference changed."""
    comparison.scores["price"]["against"]["log_loss"] = figures
    return comparison
