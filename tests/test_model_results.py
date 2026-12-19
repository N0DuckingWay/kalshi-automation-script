"""
File: test_model_results.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests the models' results layout (laid out for the Models page that
    model_page.py draws and the dashboard's Models tab shows), for the four
    kinds of model that forecast whether a time-series pair pays and for the
    saved live settings. It checks config.py's model constants of the layout (the
    kinds, their names, the forecast rows, the row sets, the outcomes, and
    the most tenths and columns), the field lists of backtester.ModelView
    and ModelResults (whatever reads the results reads them by these names,
    so they are pinned by name and order here and in the notes),
    backtester.model_results_problems (the layout's one shape check: one
    test per rule, each breaking that rule on a fresh copy of the test
    results and checking the problem is named, and that it never raises),
    that pickled results name only classes of the backtester, the standard
    library, pandas and numpy and load back unchanged, and the test results
    themselves (tests/model_results_fixture.py), which keep every rule and
    hold what their header says.

Dependencies:
    kalshi_betting.backtester, config and pair_features,
    tests/model_results_fixture.py and tests/claude_docs.py (the project's
    notes as one text, which spell out both field lists). Offline and
    quick: nothing here calls Kalshi, reads a database or trains a model.

Notes:
    Each rule test builds the test results afresh (they are small and quick
    to build), so no test can change what another reads.
"""
import copy
import io
import math
import pickle
import pickletools
import re
import sys
from dataclasses import MISSING, fields, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any

import numpy as np
import pandas as pd
import pytest

from kalshi_betting import backtester, config, pair_features
from kalshi_betting.backtester import ModelResults, ModelView, SweepPoint, model_results_problems

from . import claude_docs
from . import model_results_fixture as fx

# The two field lists, in order: whatever reads the results reads them by
# these names
VIEW_FIELDS = ("start", "end", "row_set", "rows", "events", "set_aside_pairs",
               "saved_trades_set_aside", "columns", "metrics", "replays", "trades_excluded")
RESULTS_FIELDS = ("saved_name", "saved_model_kind", "saved_read_on", "kept_settings", "views",
                  "entry_check", "calibration", "importance", "history", "settle_dropped",
                  "first_month", "data_through", "trained_at", "final_models", "not_trained",
                  "cap_replays", "held_rebalance", "columns_used")
SEPTEMBER, OCTOBER, NOVEMBER, DECEMBER = fx.MONTHS


def _assert_same_point(point: SweepPoint, twin: SweepPoint, where: Any) -> None:
    """
    Assert two replays hold the same values, field by field, the curve included.

    Args:
        point (SweepPoint): One.
        twin (SweepPoint): The other.
        where (Any): Where they are, named if the assertion fails.
    """
    assert point.trades == twin.trades, where
    pd.testing.assert_frame_equal(point.equity_df, twin.equity_df)
    for field in fields(SweepPoint):
        if field.name not in ("trades", "equity_df"):
            assert getattr(point, field.name) == getattr(twin, field.name), (where, field.name)


def _assert_same_results(a: ModelResults, b: ModelResults) -> None:
    """
    Assert two results hold the same values, field by field, curves included.

    Args:
        a (ModelResults): One.
        b (ModelResults): The other.
    """
    for field in fields(ModelResults):
        if field.name not in ("views", "cap_replays"):
            assert getattr(a, field.name) == getattr(b, field.name), field.name
    assert list(a.views) == list(b.views)
    for key, view in a.views.items():
        other = b.views[key]
        for field in fields(ModelView):
            if field.name != "replays":
                assert getattr(view, field.name) == getattr(other, field.name), (key, field.name)
        assert list(view.replays) == list(other.replays)
        for column, point in view.replays.items():
            _assert_same_point(point, other.replays[column], (key, column))
    assert (a.cap_replays is None) == (b.cap_replays is None)
    if a.cap_replays is not None:
        assert list(a.cap_replays) == list(b.cap_replays)
        for key, point in a.cap_replays.items():
            _assert_same_point(point, b.cap_replays[key], key)


class TestTheConstants:
    """config.py's model constants of the layout: the kinds, their names, the forecast rows, the
    row sets, the settlement outcomes, and the most tenths and columns the two lists hold."""

    def test_the_four_kinds_and_their_names_agree(self):
        assert config.MODEL_KINDS == ("logit", "random_forest", "xgboost", "neural_network")
        assert config.MODEL_NAMES == {"logit": "Logit", "random_forest": "Random forest",
                                      "xgboost": "XGBoost", "neural_network": "Neural network"}
        # Every kind has a name, given in the kinds' own order, and no two
        # kinds share one (a view keys its columns by these names)
        assert tuple(config.MODEL_NAMES) == config.MODEL_KINDS
        assert len(set(config.MODEL_NAMES.values())) == len(config.MODEL_KINDS)

    def test_the_forecast_rows_in_table_order(self):
        assert config.MODEL_METRICS == ("accuracy_ratio", "precision", "recall", "brier_score",
                                        "log_loss", "share_paid")

    def test_the_row_sets(self):
        # Every hour a pair could be bought, or only the Monday 9am checkpoint hour
        assert config.MODEL_ROW_SETS == ("all", "monday")

    def test_the_three_outcomes(self):
        # A's result / B's result; A YES with B NO cannot happen for nested deadlines
        assert config.MODEL_OUTCOMES == ("yes/yes", "no/no", "no/yes")
        assert "yes/no" not in config.MODEL_OUTCOMES

    def test_the_backtester_reads_the_same_tuples(self):
        # The backtester binds them by value, so a test that patches one must
        # patch the backtester's binding: here they are the very same objects
        for name in ("MODEL_KINDS", "MODEL_NAMES", "MODEL_METRICS", "MODEL_ROW_SETS",
                     "MODEL_OUTCOMES", "MODEL_CALIBRATION_BINS", "MODEL_IMPORTANCE_TOP"):
            assert getattr(backtester, name) is getattr(config, name), name

    def test_calibration_s_tenths_and_importance_s_columns(self):
        # Ten slices of forecast in calibration, the 20 heaviest columns in importance
        assert config.MODEL_CALIBRATION_BINS == 10
        assert config.MODEL_IMPORTANCE_TOP == 20

    def test_fewer_tenths_pass_while_their_rows_are_fewer_than_the_slices(self):
        # Seven hours make at most seven slices of one hour each
        results = fx.model_results()
        results.calibration["logit"] = tuple((0.5 + number / 100, 1.0, 1, 1)
                                             for number in range(7))
        assert model_results_problems(results) == []
        # Ten hours in nine slices leave one slice short
        results.calibration["logit"] = results.calibration["logit"] + ((0.6, 1.0, 1, 1),
                                                                       (0.6, 1.0, 2, 1))
        assert model_results_problems(results) == [
            "calibration['logit'] has 9 tenths, though its 10 rows fill all 10"]


class TestTheFieldLists:
    """The two classes' fields, by name and order, which whatever reads the results relies on."""

    def test_model_view_s_fields(self):
        assert tuple(field.name for field in fields(ModelView)) == VIEW_FIELDS
        # No field has a default: a view is always built whole
        assert all(field.default is MISSING and field.default_factory is MISSING
                   for field in fields(ModelView))

    def test_model_results_fields(self):
        assert tuple(field.name for field in fields(ModelResults)) == RESULTS_FIELDS
        # Only the last three have a default, None: the Backtest tab's model
        # replays and what they held, which a run with no replays leaves
        # unset, and the column counts, which results saved before them lack
        defaults = {field.name: field.default for field in fields(ModelResults)
                    if field.default is not MISSING}
        assert all(field.default_factory is MISSING for field in fields(ModelResults))
        assert defaults == {"cap_replays": None, "held_rebalance": None, "columns_used": None}

    def test_both_are_mutable_dataclasses(self):
        # Mutable, like CategoryKResults, so a backtest can fill them in parts
        view = fx.model_results().views[(SEPTEMBER, "all")]
        view.rows = view.rows
        assert not ModelView.__dataclass_params__.frozen
        assert not ModelResults.__dataclass_params__.frozen

    @pytest.mark.parametrize("cls, names", [(ModelView, VIEW_FIELDS),
                                            (ModelResults, RESULTS_FIELDS)])
    def test_the_notes_spell_every_field_in_order(self, cls, names):
        # The notes (CLAUDE.md and docs/claude/) write out each class's fields,
        # so a new field must be added there too
        spelled = re.findall(rf"`{cls.__name__}\((\w+(?:=None)?(?:, \w+(?:=None)?)*)\)`",
                             claude_docs.notes_text())
        assert spelled, f"the notes no longer write out {cls.__name__}'s fields"
        for text in spelled:
            assert [part.split("=")[0] for part in text.split(", ")] == list(names)


class TestTheFixture:
    """The test results keep every rule of the layout and hold what their header says."""

    @pytest.mark.parametrize("saved", fx.SAVED_CHOICES)
    def test_every_saved_choice_keeps_every_rule(self, saved):
        assert model_results_problems(fx.model_results(saved=saved)) == []

    @pytest.mark.parametrize("saved", fx.SAVED_CHOICES)
    def test_nothing_trained_means_no_views_and_no_tested_month(self, saved):
        results = fx.model_results(saved=saved, trained=())
        assert model_results_problems(results) == []
        assert results.views == {} and results.first_month is None
        assert results.final_models == ()
        assert list(results.not_trained) == list(config.MODEL_KINDS)
        assert (results.entry_check, results.calibration, results.importance,
                results.history, results.settle_dropped) == ({}, {}, {}, {}, {})

    @pytest.mark.parametrize("trained", [("logit",), ("neural_network", "random_forest"),
                                         ("xgboost", "logit", "neural_network")])
    def test_some_kinds_trained(self, trained):
        results = fx.model_results(trained=trained)
        assert model_results_problems(results) == []
        kinds = tuple(kind for kind in config.MODEL_KINDS if kind in trained)
        assert tuple(entry[0] for entry in results.final_models) == kinds
        assert set(results.not_trained) == set(config.MODEL_KINDS) - set(kinds)
        assert all(why.endswith("could not be loaded.") for why in results.not_trained.values())
        for view in results.views.values():
            assert view.columns == tuple(config.MODEL_NAMES[kind] for kind in kinds) + (
                fx.BAND_NAME,)
        for table in (results.entry_check, results.calibration, results.importance,
                      results.history):
            assert tuple(table) == kinds

    def test_the_columns_and_settings_of_each_saved_choice(self):
        models = tuple(config.MODEL_NAMES.values())
        band = fx.model_results(saved="band")
        assert band.views[(SEPTEMBER, "all")].columns == models + ("Band 20–80% · k 0.75",)
        per_category = fx.model_results(saved="category_k")
        assert per_category.views[(SEPTEMBER, "all")].columns == models + ("Per-category k",)
        model = fx.model_results(saved="model")
        assert model.saved_name is None and model.saved_model_kind == "xgboost"
        assert model.views[(SEPTEMBER, "all")].columns == models
        nothing = fx.model_results(saved=None)
        assert (nothing.saved_name, nothing.saved_model_kind, nothing.saved_read_on) == (
            None, None, None)
        assert nothing.views[(SEPTEMBER, "all")].columns == models
        for saved in (band, per_category, model):
            assert saved.saved_read_on == date(2026, 12, 17)
            assert saved.kept_settings == {
                "size_cap": 0.10, "rebalance": True, "min_price_move": 0.05,
                "rebalance_min_days_to_maturity": 7, "rebalance_wait_days": 3,
                "exclude_categories": ("Sports",), "exclude_tags": (),
                "source": "saved live defaults"}
        assert nothing.kept_settings == {
            "size_cap": config.BUDGET_FRACTION, "rebalance": False, "min_price_move": None,
            "rebalance_min_days_to_maturity": None,
            "rebalance_wait_days": config.REBALANCE_MIN_DAYS_SINCE_TRADE,
            "exclude_categories": (), "exclude_tags": (), "source": "the run's own"}
        # The saved settings' trades set aside: counted with a column of their own
        assert band.views[(SEPTEMBER, "all")].saved_trades_set_aside == 7
        assert model.views[(SEPTEMBER, "all")].saved_trades_set_aside is None
        assert nothing.views[(SEPTEMBER, "all")].saved_trades_set_aside is None

    def test_the_months_and_the_row_sets(self):
        results = fx.model_results()
        assert results.data_through == date(2026, 12, 17)
        assert results.first_month == date(2026, 9, 1)
        assert results.trained_at == datetime.fromisoformat("2026-12-17T15:20:00+00:00")
        assert list(results.views) == [(month, row_set) for month in fx.MONTHS
                                       for row_set in ("all", "monday")]
        assert fx.MONTHS == (date(2026, 9, 1), date(2026, 10, 1), date(2026, 11, 1),
                             date(2026, 12, 1))

    def test_the_september_view_shows_something_in_every_part(self):
        results = fx.model_results()
        view = results.views[(SEPTEMBER, "all")]
        sizes, outcomes = set(), set()
        for point in view.replays.values():
            assert len(point.trades) >= 7
            sizes |= {trade.n for trade in point.trades}
            outcomes |= {trade.actual_payoff > 0 for trade in point.trades}
        # Some paid and some lost, at many sizes
        assert outcomes == {True, False} and len(sizes) > 10
        # Every figure and range is there
        assert all(None not in cell for row in view.metrics.values() for cell in row.values())
        assert all(len(tenths) == 10 for tenths in results.calibration.values())
        assert all(len(ranked) == 20 for ranked in results.importance.values())
        assert all(len(months) == 4 for months in results.history.values())
        assert all(set(outcomes) == set(config.MODEL_OUTCOMES)
                   for outcomes in results.settle_dropped.values())
        # Neural network's September model was not calibrated, the rest were
        assert [entry[7] for kind in config.MODEL_KINDS for entry in results.history[kind]
                ].count(False) == 1

    def test_december_holds_no_trade_and_few_rows(self):
        results = fx.model_results()
        every_hour, monday = (results.views[(DECEMBER, row_set)] for row_set in ("all", "monday"))
        for point in every_hour.replays.values():
            assert point.trades == []
            assert set(point.equity_df["portfolio_value"]) == {fx.START_BALANCE}
        # Too few events for a range; Neural network would buy no hour
        assert (every_hour.rows, every_hour.events) == (412, 6)
        assert all(cell[1:] == (None, None) for row in every_hour.metrics.values()
                   for cell in row.values())
        assert every_hour.metrics["precision"]["Neural network"] == (None, None, None)
        assert every_hour.metrics["recall"]["Neural network"] == (0.0, None, None)
        # No Monday from 1 to 3 December, so no row in the Monday view
        assert not any((DECEMBER + timedelta(days=d)).weekday() == 0 for d in range(3))
        assert (monday.rows, monday.events) == (0, 0)
        assert all(cell == (None, None, None) for row in monday.metrics.values()
                   for cell in row.values())

    def test_the_trades_add_up(self):
        results = fx.model_results()
        # Each column's key in fx.COLUMN_SKIPS
        keys = {name: kind for kind, name in config.MODEL_NAMES.items()} | {
            fx.BAND_NAME: "saved"}
        for (start, _), view in results.views.items():
            for column, point in view.replays.items():
                profit = 0.0
                for trade in point.trades:
                    fees = (config.fee_leg_exact(trade.n, trade.entry_pA, multiplier=1.0)
                            + config.fee_leg_exact(trade.n, trade.entry_nB, multiplier=1.0))
                    assert trade.fees == fees
                    assert trade.total_cost == pytest.approx(
                        trade.n * (trade.entry_pA + trade.entry_nB))
                    assert trade.profit == pytest.approx(
                        trade.actual_payoff - trade.total_cost - trade.fees)
                    assert trade.expected_payoff > 0
                    assert trade.entry_date >= start and trade.entry_date.weekday() == 0
                    assert trade.kelly_fraction <= results.kept_settings["size_cap"]
                    # The saved exclusion keeps every Sports pair out
                    assert trade.category != "Sports"
                    profit += trade.profit
                curve = point.equity_df
                assert curve["date"].iloc[0] == start - timedelta(days=1)
                assert curve["portfolio_value"].iloc[-1] == pytest.approx(
                    fx.START_BALANCE + profit)
                assert view.trades_excluded[column] == sum(
                    1 for number, bet in enumerate(fx.BETS)
                    if bet.category == "Sports" and bet.entry >= start
                    and number not in fx.COLUMN_SKIPS[keys[column]])

    def test_every_bet_keeps_the_14_day_rule_and_its_outcome(self):
        # Each later deadline plus 14 days falls on or before the last day of data
        for bet in fx.BETS:
            assert bet.deadline_b + timedelta(days=14) <= fx.DATA_THROUGH
            assert bet.deadline_a < bet.deadline_b and bet.entry.weekday() == 0
            assert (bet.outcome_a, bet.outcome_b) in (("yes", "yes"), ("no", "no"),
                                                      ("no", "yes"))
        paid = [(bet.outcome_a, bet.outcome_b) != ("no", "yes") for bet in fx.BETS]
        assert (paid.count(True), paid.count(False)) == (8, 4)
        assert [bet.category for bet in fx.BETS].count("Sports") == 2

    def test_each_call_builds_new_objects_with_the_same_values(self):
        a, b = fx.model_results(), fx.model_results()
        assert a.views is not b.views and a.kept_settings is not b.kept_settings
        key = (SEPTEMBER, "all")
        assert a.views[key].replays["Logit"] is not b.views[key].replays["Logit"]
        _assert_same_results(a, b)

    def test_the_final_model_files(self):
        for kind, file, digest, trained_at, data_through in fx.model_results().final_models:
            assert file == f"{kind}-20261217T152000Z-{digest[:8]}.joblib"
            assert re.fullmatch(r"[0-9a-f]{64}", digest)
            assert (trained_at, data_through) == (fx.TRAINED_AT, fx.DATA_THROUGH)

    def test_the_importance_lists_name_the_database_s_input_columns(self):
        names = fx.input_columns()
        assert len(names) == len(set(names)) == 20
        onehots = [name for name in names if name not in pair_features.SNAPSHOT_COLUMNS
                   and name not in pair_features.PAIR_INPUT_COLUMNS]
        assert onehots == ["a_cat_crypto", "a_tag_btc"]
        for ranked in fx.model_results().importance.values():
            assert sorted(name for name, _ in ranked) == sorted(names)
            assert sum(weight for _, weight in ranked) < 1

    def test_it_refuses_an_unknown_choice(self):
        with pytest.raises(ValueError, match="saved must be one of"):
            fx.model_results(saved="everything")
        with pytest.raises(ValueError, match="not model kinds"):
            fx.model_results(trained=("logit", "svm"))

    def test_the_band_column_trades_only_inside_its_band(self):
        # The saved band is 20 to 80 cents of YES-ask gap with tier floors
        # off, so its floor is the band's own bottom
        results = fx.model_results(saved="band")
        traded = 0
        for view in results.views.values():
            point = view.replays[fx.BAND_NAME]
            low, high = point.spread_band
            assert (low, high, point.tier_floors) == (0.2, 0.8, False)
            for trade in point.trades:
                gap = trade.entry_pB - trade.entry_pA
                assert low - config.PRICE_EPSILON <= gap <= high + config.PRICE_EPSILON, (
                    trade.event_ticker, gap)
                traded += 1
        assert traded
        # The two pairs it skips lie under the band
        for number in fx.COLUMN_SKIPS["saved"]:
            bet = fx.BETS[number]
            assert bet.yes_ask_b - bet.yes_ask_a < 0.2 - config.PRICE_EPSILON

    @pytest.mark.parametrize("saved", fx.SAVED_CHOICES)
    def test_every_trade_s_forecast_beats_its_cost_plus_fee(self, saved):
        # Each trade's k, read at its mid spread as the backtest's Kelly gate
        # reads it, gives a chance of paying above its break-even: Kelly would
        # buy every trade the test results hold
        results = fx.model_results(saved=saved)
        kinds = {name: kind for kind, name in config.MODEL_NAMES.items()}
        bets = {bet.event: bet for bet in fx.BETS}
        for view in results.views.values():
            for column, point in view.replays.items():
                for trade in point.trades:
                    mid = config.time_series_mid_spread(trade.entry_pA, trade.entry_nA,
                                                        trade.entry_pB, trade.entry_nB)
                    assert trade.interval_discount is not None
                    p = config.time_series_profit_prob(mid, k=trade.interval_discount)
                    assert p > (trade.total_cost + trade.fees) / trade.n, (column, trade.event_ticker)
                    if column in kinds:
                        # A model column prices the pair at exactly its forecast
                        expected = fx.forecast(bets[trade.event_ticker], kinds[column])
                        assert p == pytest.approx(expected, abs=1e-12)

    def test_each_view_has_its_own_dicts_and_shares_its_month_s_replays(self):
        results = fx.model_results()
        every_hour, monday = (_view(results, row_set=row_set) for row_set in ("all", "monday"))
        assert every_hour.replays is not monday.replays
        assert every_hour.trades_excluded is not monday.trades_excluded
        assert every_hour.metrics is not monday.metrics
        assert all(every_hour.replays[column] is monday.replays[column]
                   for column in every_hour.columns)

    def test_a_wait_of_0_days_is_no_wait(self):
        # config.rebalance_min_days accepts 0 (no wait), so the run's own
        # settings may carry it, and so may what the Backtest tab's model
        # replays held, which is the kept settings' own
        for saved in fx.SAVED_CHOICES:
            results = fx.model_results(saved=saved)
            results.kept_settings["rebalance_wait_days"] = 0
            results.held_rebalance = (results.held_rebalance[0], 0)
            assert model_results_problems(results) == []

    def test_a_saved_model_kind_that_was_not_trained(self):
        # Model mode with XGBoost, which did not train: no column stands for
        # the saved settings, and not_trained says why
        results = fx.model_results(saved="model", trained=("logit", "random_forest"))
        assert model_results_problems(results) == []
        assert results.saved_model_kind == "xgboost" and "xgboost" in results.not_trained
        for view in results.views.values():
            assert view.columns == ("Logit", "Random forest")
            assert view.saved_trades_set_aside is None

    @pytest.mark.parametrize("saved", fx.SAVED_CHOICES)
    def test_the_backtest_tab_s_model_replays(self, saved):
        # Every trained kind at both caps and the four rebalancing choices,
        # each stamped with its key's cap, holding what the kept settings hold
        results = fx.model_results(saved=saved, trained=("logit", "xgboost"))
        choices = [key for key, _rebalance, _until in backtester._rebalance_choices()]
        assert choices == ["no", "maturity", "1", "7"]
        assert list(results.cap_replays) == [(kind, cap, choice)
                                             for kind in ("logit", "xgboost")
                                             for cap in fx.CAP_REPLAY_CAPS
                                             for choice in choices]
        kept = results.kept_settings
        assert results.held_rebalance == (kept["min_price_move"], kept["rebalance_wait_days"])
        first_trade = min(bet.entry for bet in fx.BETS)
        # The k each kind's trade of each pair carries, by the pair's two tickers
        model_ks = {(kind, fx._ticker(bet, bet.deadline_a), fx._ticker(bet, bet.deadline_b)):
                    fx.model_k(bet, kind)
                    for kind in ("logit", "xgboost") for bet in (*fx.BETS, *fx.CAP_ONLY_BETS)}
        assert len(model_ks) == 2 * (len(fx.BETS) + len(fx.CAP_ONLY_BETS))
        for (kind, cap, choice), point in results.cap_replays.items():
            assert type(cap) is float and point.size_cap == cap
            assert point.add_to_held is point.trim_to_kelly is (choice != "no")
            # The run's own dates, flat at the starting balance until the
            # first trade in September
            curve = point.equity_df
            assert curve["date"].iloc[0] == fx.CAP_REPLAY_START - timedelta(days=1)
            assert curve["date"].iloc[-1] == fx.DATA_THROUGH
            before = curve[curve["date"] < first_trade]
            assert len(before) > 30
            assert set(before["portfolio_value"]) == {fx.START_BALANCE}
            # Nothing excluded: the Sports pairs are traded, and so is the
            # pair only these replays hold, which the 14-day rule sets aside
            categories = {trade.category for trade in point.trades}
            assert {"Sports", "Entertainment"} <= categories, (kind, cap, choice)
            # Each trade priced at the kind's forecast: it carries the k that
            # turns its pair's mid spread into that forecast
            for trade in point.trades:
                assert trade.interval_discount == model_ks[
                    (kind, trade.ticker_a, trade.ticker_b)]
        (only,) = fx.CAP_ONLY_BETS
        assert only.deadline_b + timedelta(days=14) > fx.DATA_THROUGH
        assert only.category not in {bet.category for bet in fx.BETS}
        # No view's replay holds that category
        assert not any(trade.category == only.category for view in results.views.values()
                       for point in view.replays.values() for trade in point.trades)
        # A larger cap trades more
        assert (len(results.cap_replays[("logit", 0.1, "no")].trades)
                == len(results.cap_replays[("logit", 0.05, "no")].trades))
        assert (sum(t.n for t in results.cap_replays[("logit", 0.1, "no")].trades)
                > sum(t.n for t in results.cap_replays[("logit", 0.05, "no")].trades))

    @pytest.mark.parametrize("saved", fx.SAVED_CHOICES)
    def test_a_variant_without_the_backtest_tab_s_replays(self, saved):
        # As on a run that replayed none: both None, every rule kept, and
        # everything else the same as the filled results
        bare = fx.model_results(saved=saved, cap_replays=False)
        assert model_results_problems(bare) == []
        assert bare.cap_replays is None and bare.held_rebalance is None
        filled = fx.model_results(saved=saved)
        filled.cap_replays = filled.held_rebalance = None
        _assert_same_results(bare, filled)
        # Nothing trained: nothing replayed either
        untrained = fx.model_results(saved=saved, trained=())
        assert untrained.cap_replays is None and untrained.held_rebalance is None

    def test_with_nothing_saved_the_replays_hold_the_run_s_own_wait(self):
        # The wait held is the run's own; as in a real run, each rebalancing
        # replay's walk is handed no wait and reads that one itself, so its
        # point records none asked for
        results = fx.model_results(saved=None)
        assert results.held_rebalance == (None, config.REBALANCE_MIN_DAYS_SINCE_TRADE)
        point = results.cap_replays[("logit", 0.05, "maturity")]
        assert point.add_to_held is True
        assert (point.min_move, point.rebalance_wait_days) == (None, None)
        assert results.cap_replays[("logit", 0.05, "no")].rebalance_wait_days is None
        # Saved settings hand their own wait to every rebalancing replay
        saved = fx.model_results(saved="band")
        assert saved.cap_replays[("logit", 0.05, "maturity")].rebalance_wait_days == (
            saved.kept_settings["rebalance_wait_days"])


def _view(results: ModelResults, month: date = SEPTEMBER, row_set: str = "all") -> ModelView:
    """
    One view of the results.

    Args:
        results (ModelResults): The results.
        month (date): Its From month.
        row_set (str): Its row set.

    Returns:
        ModelView: The view.
    """
    return results.views[(month, row_set)]


def _cell(results: ModelResults, metric: str, value: tuple, column: str = "Logit") -> None:
    """
    Set one (value, low, high) of September's "all" view.

    Args:
        results (ModelResults): The results.
        metric (str): The forecast row.
        value (tuple): What to put there.
        column (str): The column.
    """
    _view(results).metrics[metric][column] = value


def _final(results: ModelResults, number: int, **changes) -> None:
    """
    Change one entry of final_models (counted from 0).

    Args:
        results (ModelResults): The results.
        number (int): The entry.
        **changes: The parts to change, by name: kind, file, digest,
            trained_at or data_through.
    """
    entry = dict(zip(("kind", "file", "digest", "trained_at", "data_through"),
                     results.final_models[number], strict=True))
    entry.update(changes)
    models = list(results.final_models)
    models[number] = tuple(entry.values())
    results.final_models = tuple(models)


def _part(results: ModelResults, part: str, kind: str = "logit", **changes) -> None:
    """
    Change one part of a kind's hourly first-buy check.

    Args:
        results (ModelResults): The results.
        part (str): "all", "monday_eligible" or "short_lived".
        kind (str): The kind.
        **changes: The keys to change, and their new values.
    """
    results.entry_check[kind][part].update(changes)


def _tenth(results: ModelResults, number: int, value: tuple, kind: str = "logit") -> None:
    """
    Replace one tenth of a kind's calibration (counted from 0).

    Args:
        results (ModelResults): The results.
        number (int): The tenth.
        value (tuple): What to put there.
        kind (str): The kind.
    """
    tenths = list(results.calibration[kind])
    tenths[number] = value
    results.calibration[kind] = tuple(tenths)


def _ranked(results: ModelResults, number: int, value: tuple, kind: str = "logit") -> None:
    """
    Replace one entry of a kind's importance list (counted from 0).

    Args:
        results (ModelResults): The results.
        number (int): The entry.
        value (tuple): What to put there.
        kind (str): The kind.
    """
    ranked = list(results.importance[kind])
    ranked[number] = value
    results.importance[kind] = tuple(ranked)


def _month(results: ModelResults, number: int, kind: str = "logit", **changes) -> None:
    """
    Change one entry of a kind's history (counted from 0).

    Args:
        results (ModelResults): The results.
        number (int): The entry.
        kind (str): The kind.
        **changes: The parts to change, by name.
    """
    names = ("month", "ratio", "brier", "rows", "pairs", "events", "calibration_events",
             "calibrated")
    months = list(results.history[kind])
    entry = dict(zip(names, months[number], strict=True))
    entry.update(changes)
    months[number] = tuple(entry.values())
    results.history[kind] = tuple(months)


def _drop_view(results: ModelResults) -> None:
    """Remove September's Monday view."""
    del results.views[(SEPTEMBER, "monday")]


def _unshare_replay(results: ModelResults) -> None:
    """Give September's Monday view its own copy of Logit's replay."""
    monday = _view(results, row_set="monday")
    monday.replays["Logit"] = copy.copy(monday.replays["Logit"])


def _share_one_replay(results: ModelResults) -> None:
    """Make Logit's replay serve as XGBoost's too, in both row sets of September."""
    for row_set in config.MODEL_ROW_SETS:
        replays = _view(results, row_set=row_set).replays
        replays["XGBoost"] = replays["Logit"]


def _move_key(results: ModelResults, key) -> None:
    """Move September's "all" view to another key."""
    results.views[key] = results.views.pop((SEPTEMBER, "all"))


def _early_trade(results: ModelResults) -> None:
    """Put a trade entered in August into October's Logit replay."""
    point = _view(results, OCTOBER).replays["Logit"]
    point.trades.append(replace(point.trades[0], entry_date=date(2026, 8, 31)))


def _curve_end(results: ModelResults) -> None:
    """Cut the last day off September's Logit replay's curve."""
    point = _view(results).replays["Logit"]
    point.equity_df = point.equity_df.iloc[:-1]


def _curve_columns(results: ModelResults) -> None:
    """Drop the daily_return column of September's Logit replay's curve."""
    point = _view(results).replays["Logit"]
    point.equity_df = point.equity_df.drop(columns=["daily_return"])


def _curve_opens_early(results: ModelResults) -> None:
    """Open September's Logit replay's curve on 1 January 2025, long before the view."""
    point = _view(results).replays["Logit"]
    first = point.equity_df.iloc[:1].assign(date=date(2025, 1, 1))
    point.equity_df = pd.concat([first, point.equity_df], ignore_index=True)


def _curve_two_rows(results: ModelResults) -> None:
    """Keep only the first and last rows of September's Logit replay's curve."""
    point = _view(results).replays["Logit"]
    point.equity_df = point.equity_df.iloc[[0, -1]].reset_index(drop=True)


def _curve_gap(results: ModelResults) -> None:
    """Put a value that is not a number into September's Logit replay's curve."""
    point = _view(results).replays["Logit"]
    curve = point.equity_df.copy()
    curve.iloc[5, curve.columns.get_loc("portfolio_value")] = math.nan
    point.equity_df = curve


def _rekey(results: ModelResults, old: tuple, new: Any) -> None:
    """
    Move one of cap_replays' replays from one key to another.

    Args:
        results (ModelResults): The results.
        old (tuple): The key it is under.
        new (Any): The key to put it under.
    """
    results.cap_replays[new] = results.cap_replays.pop(old)


def _drop_choice(results: ModelResults, cap: float, choice: str) -> None:
    """
    Remove one cap's one rebalancing choice from every kind's Backtest tab replays.

    Args:
        results (ModelResults): The results.
        cap (float): The cap.
        choice (str): The choice's key.
    """
    for kind, _file, _digest, _moment, _day in results.final_models:
        del results.cap_replays[(kind, cap, choice)]


def _late_trade(results: ModelResults) -> None:
    """Put a trade entered in January 2027, after the data ends, into September's Logit replay."""
    point = _view(results).replays["Logit"]
    point.trades.append(replace(point.trades[0], entry_date=date(2027, 1, 4)))


def _opens_apart(results: ModelResults) -> None:
    """Start September's XGBoost replay from $1 more than the other columns' replays."""
    point = _view(results).replays["XGBoost"]
    curve = point.equity_df.copy()
    curve.iloc[0, curve.columns.get_loc("portfolio_value")] += 1.0
    point.equity_df = curve


def _untrain_everything(results: ModelResults) -> None:
    """Mark every kind not trained, keeping the views."""
    results.not_trained = dict.fromkeys(config.MODEL_KINDS, "Its library could not be loaded.")
    results.final_models = ()
    results.entry_check, results.calibration, results.importance, results.history = (
        {}, {}, {}, {})


def _end_before_start(results: ModelResults) -> None:
    """Make the data end on 30 November, with every view ending there too."""
    results.data_through = date(2026, 11, 30)
    for view in results.views.values():
        view.end = date(2026, 11, 30)


class _Unreadable(Exception):
    """An error whose own message cannot be read."""

    def __str__(self):
        """
        Fail to give a message.

        Raises:
            ValueError: Always.
        """
        raise ValueError("no message")


class _Unequal:
    """A value whose comparisons fail: what model_results_problems' last guard is for."""

    def __eq__(self, other):
        """
        Fail to compare.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("cannot compare")

    __ne__ = __eq__
    __hash__ = object.__hash__


class _UnequalUnreadably:
    """A value whose comparisons fail with an error whose own message cannot be read."""

    def __eq__(self, other):
        """
        Fail to compare.

        Raises:
            _Unreadable: Always.
        """
        raise _Unreadable()

    __ne__ = __eq__
    __hash__ = object.__hash__


# One case per rule of model_results_problems: (fixture arguments, the change
# that breaks the rule, words the problem must name)
_RULES = [
    # The kinds
    ({}, lambda r: setattr(r, "final_models", list(r.final_models)),
     "final_models is a list, not a tuple"),
    ({}, lambda r: setattr(r, "final_models", r.final_models[:1] + (("logit",),)
                           + r.final_models[2:]),
     "final_models entry 2 is not a (kind, file, digest, trained_at, data_through) tuple"),
    ({}, lambda r: _final(r, 0, kind="svm"), "final_models entry 1 names 'svm', which is not"),
    ({}, lambda r: _final(r, 1, kind="logit"), "final_models entry 2 names 'logit' a second"),
    ({}, lambda r: setattr(r, "final_models", r.final_models[::-1]),
     "out of the model kinds' order"),
    ({}, lambda r: _final(r, 0, digest="ABC"), "its digest is not 64 lower-case hex digits"),
    ({}, lambda r: _final(r, 0, digest=r.final_models[0][2].upper()),
     "its digest is not 64 lower-case hex digits"),
    ({}, lambda r: _final(r, 0, file="models/" + r.final_models[0][1]), "is not a bare name"),
    ({}, lambda r: _final(r, 0, file=r.final_models[1][1]), "is not a bare name"),
    ({}, lambda r: _final(r, 0, file="logit-20261217T152000Z-00000000.joblib"),
     "is not a bare name"),
    ({}, lambda r: _final(r, 0, file=f"logit-99999999T999999Z-{r.final_models[0][2][:8]}.joblib"),
     "is not a bare name"),
    ({}, lambda r: _final(r, 0, trained_at=fx.TRAINED_AT + timedelta(seconds=1)),
     "is not a bare name <kind>-<its trained_at as YYYYMMDDTHHMMSSZ>"),
    ({}, lambda r: _final(r, 0, trained_at=fx.TRAINED_AT.replace(tzinfo=None)),
     "its trained_at is not a timezone-aware UTC datetime"),
    ({}, lambda r: _final(r, 0, trained_at=fx.TRAINED_AT.replace(
        tzinfo=timezone(timedelta(0), "GMT"))),
     "final_models entry 1 (logit): its trained_at is not a timezone-aware UTC datetime"),
    ({}, lambda r: _final(r, 0, trained_at=pd.Timestamp(fx.TRAINED_AT)),
     "final_models entry 1 (logit): its trained_at is not a timezone-aware UTC datetime"),
    ({}, lambda r: _final(r, 0, data_through=datetime(2026, 12, 17)),
     "its data_through is not a date"),
    ({}, lambda r: _final(r, 0, data_through=date(2026, 12, 16)),
     "its data_through 2026-12-16 is not the results' data_through"),
    ({"trained": ("logit",)}, lambda r: setattr(r, "not_trained", list(r.not_trained)),
     "not_trained is a list, not a dict"),
    ({}, lambda r: r.not_trained.update(svm="no library"), "not_trained names 'svm'"),
    ({"trained": ("logit",)}, lambda r: r.not_trained.update(xgboost=" "),
     "not_trained gives 'xgboost' no reason in words"),
    ({}, lambda r: r.not_trained.update(xgboost="failed"),
     "'xgboost' is in both final_models and not_trained"),
    ({"trained": ("logit",)}, lambda r: r.not_trained.pop("xgboost"),
     "'xgboost' is in neither final_models nor not_trained"),
    # The saved settings
    ({}, lambda r: setattr(r, "saved_name", ""), "saved_name is neither None nor a name"),
    ({}, lambda r: setattr(r, "saved_name", "Logit"), "is a model kind's column name"),
    ({"saved": "model"}, lambda r: setattr(r, "saved_model_kind", "svm"),
     "saved_model_kind 'svm' is not a model kind"),
    ({}, lambda r: setattr(r, "saved_model_kind", "xgboost"),
     "saved_name and saved_model_kind are both set"),
    ({"saved": "model"}, lambda r: setattr(r, "saved_read_on", None),
     "saved_read_on is not a date, though settings were saved"),
    ({}, lambda r: setattr(r, "saved_read_on", datetime(2026, 12, 17)),
     "saved_read_on is not a date"),
    ({"saved": None}, lambda r: setattr(r, "saved_read_on", date(2026, 12, 17)),
     "saved_read_on is set, though nothing was saved"),
    # The kept settings
    ({}, lambda r: setattr(r, "kept_settings", list(r.kept_settings)),
     "kept_settings is a list, not a dict"),
    ({}, lambda r: r.kept_settings.pop("source"), "kept_settings has the keys"),
    ({}, lambda r: r.kept_settings.update(sell_at=0.9), "kept_settings has the keys"),
    ({}, lambda r: r.kept_settings.update(size_cap=0.0), "kept_settings' size_cap"),
    ({}, lambda r: r.kept_settings.update(size_cap=1.5), "kept_settings' size_cap"),
    ({}, lambda r: r.kept_settings.update(size_cap=1), "kept_settings' size_cap"),
    ({}, lambda r: r.kept_settings.update(rebalance=1), "kept_settings' rebalance"),
    ({}, lambda r: r.kept_settings.update(min_price_move=0.0), "kept_settings' min_price_move"),
    ({}, lambda r: r.kept_settings.update(rebalance_min_days_to_maturity=0),
     "kept_settings' rebalance_min_days_to_maturity"),
    ({}, lambda r: r.kept_settings.update(rebalance_wait_days=True),
     "kept_settings' rebalance_wait_days"),
    ({}, lambda r: r.kept_settings.update(rebalance_wait_days=-1),
     "kept_settings' rebalance_wait_days is -1, not a whole number from 0 (no wait)"),
    ({}, lambda r: r.kept_settings.update(
        rebalance_wait_days=config.REBALANCE_MIN_DAYS_SINCE_TRADE_MAX + 1),
     "kept_settings' rebalance_wait_days"),
    ({}, lambda r: r.kept_settings.update(exclude_categories=["Sports"]),
     "kept_settings' exclude_categories"),
    ({}, lambda r: r.kept_settings.update(exclude_tags=("",)), "kept_settings' exclude_tags"),
    ({}, lambda r: r.kept_settings.update(source="saved"), "kept_settings' source"),
    ({}, lambda r: r.kept_settings.update(source="the run's own"),
     "kept_settings' source is \"the run's own\", though settings were saved"),
    ({"saved": "model"}, lambda r: r.kept_settings.update(source="the run's own"),
     "kept_settings' source is \"the run's own\", though settings were saved"),
    ({"saved": None}, lambda r: r.kept_settings.update(source="saved live defaults"),
     "kept_settings' source is 'saved live defaults', though nothing was saved"),
    # The views and their keys
    ({}, lambda r: setattr(r, "views", list(r.views.values())), "views is a list, not a dict"),
    ({}, lambda r: _move_key(r, (date(2026, 9, 2), "all")), "views has the key"),
    ({}, lambda r: _move_key(r, (datetime(2026, 9, 1), "all")), "views has the key"),
    ({}, lambda r: _move_key(r, (SEPTEMBER, "weekend")), "views has the key"),
    ({}, lambda r: _move_key(r, SEPTEMBER), "views has the key"),
    ({}, lambda r: r.views.update({(SEPTEMBER, "all"): "a view"}), "is a str, not a ModelView"),
    ({}, lambda r: setattr(_view(r), "start", OCTOBER), "its start is"),
    ({}, lambda r: setattr(_view(r), "row_set", "monday"), "its row_set is 'monday'"),
    ({}, lambda r: setattr(_view(r), "end", date(2026, 12, 16)),
     "is not the results' data_through"),
    ({}, _end_before_start, "before it starts"),
    ({}, lambda r: setattr(_view(r), "rows", -1), "its rows is -1, not a whole number"),
    ({}, lambda r: setattr(_view(r), "rows", 45_880.0), "its rows is 45880.0"),
    ({}, lambda r: setattr(_view(r), "events", 50_000), "outnumber its rows"),
    ({}, lambda r: setattr(_view(r), "events", 0), "its 45880 rows rest on no event"),
    ({}, lambda r: setattr(_view(r), "set_aside_pairs", True), "its set_aside_pairs is True"),
    ({}, lambda r: setattr(_view(r), "saved_trades_set_aside", -1),
     "neither None nor a whole number"),
    ({"saved": None}, lambda r: setattr(_view(r), "saved_trades_set_aside", 3),
     "its saved_trades_set_aside is set, though the saved settings have no column of their own"),
    ({"saved": "model"}, lambda r: setattr(_view(r), "saved_trades_set_aside", 3),
     "its saved_trades_set_aside is set, though the saved settings have no column of their own"),
    ({}, lambda r: setattr(_view(r), "saved_trades_set_aside", None),
     "though the saved settings have a column"),
    ({}, lambda r: setattr(_view(r), "columns", _view(r).columns[::-1]), "its columns are"),
    ({}, lambda r: setattr(_view(r), "columns", list(_view(r).columns)), "its columns are"),
    ({"saved": "model"}, lambda r: setattr(_view(r), "columns",
                                           _view(r).columns + ("XGBoost (saved)",)),
     "its columns are"),
    ({}, _drop_view, "the views from 2026-09-01 lack the row set monday"),
    ({}, lambda r: setattr(_view(r), "set_aside_pairs", 1),
     "differ in their set_aside_pairs between the all and monday row sets"),
    ({}, lambda r: setattr(_view(r), "trades_excluded", {**_view(r).trades_excluded, "Logit": 0}),
     "differ in their trades_excluded"),
    ({}, _unshare_replay, "do not share one replay of 'Logit'"),
    ({}, _untrain_everything, "views holds views, though no kind was trained"),
    # A view's forecast rows
    ({}, lambda r: setattr(_view(r), "metrics", []), "its metrics are a list, not a dict"),
    ({}, lambda r: _view(r).metrics.pop("log_loss"), "its metrics rows are"),
    ({}, lambda r: _view(r).metrics.update(auc={}), "its metrics rows are"),
    ({}, lambda r: _view(r).metrics.update(recall=[]), "its recall row is a list"),
    ({}, lambda r: _view(r).metrics["recall"].pop("XGBoost"), "its recall row has the columns"),
    ({}, lambda r: _view(r).metrics["recall"].update(SVM=(0.5, None, None)),
     "its recall row has the columns"),
    ({}, lambda r: _cell(r, "precision", (0.8, 0.7)), "is (0.8, 0.7), not a (value, low, high)"),
    ({}, lambda r: _cell(r, "precision", "0.8"), "not a (value, low, high) tuple"),
    ({}, lambda r: _cell(r, "precision", ("0.8", None, None)),
     "holds something other than None or a float from 0.0 to 1.0"),
    ({}, lambda r: _cell(r, "precision", (math.nan, None, None)), "holds something other"),
    ({}, lambda r: _cell(r, "precision", (1, None, None)), "holds something other"),
    ({}, lambda r: _cell(r, "precision", (1.2, None, None)), "from 0.0 to 1.0"),
    ({}, lambda r: _cell(r, "brier_score", (0.2, -0.1, 0.3)), "from 0.0 to 1.0"),
    ({}, lambda r: _cell(r, "accuracy_ratio", (-1.5, None, None)), "from -1.0 to 1.0"),
    ({}, lambda r: _cell(r, "log_loss", (-0.1, None, None)), "from 0.0 to inf"),
    ({}, lambda r: _cell(r, "recall", (0.5, 0.4, None)), "only one end of its range is set"),
    ({}, lambda r: _cell(r, "recall", (None, 0.4, 0.6)), "it has a range but no value"),
    ({}, lambda r: _cell(r, "recall", (0.7, 0.4, 0.6)), "its value 0.7 is not inside its range"),
    ({}, lambda r: _cell(r, "recall", (0.5, 0.6, 0.4)), "its value 0.5 is not inside its range"),
    ({}, lambda r: setattr(_view(r), "rows", 0),
     "it counts no rows, yet its accuracy_ratio of 'Logit' is not (None, None, None)"),
    ({}, lambda r: _cell(r, "share_paid", (0.5, 0.45, 0.55), column="XGBoost"),
     "its share_paid differs between columns"),
    # A view's replays
    ({}, lambda r: setattr(_view(r), "replays", None), "its replays are a NoneType, not a dict"),
    ({}, lambda r: _view(r).replays.pop("XGBoost"), "its replays have the columns"),
    ({}, lambda r: _view(r).replays.update(Logit="a replay"),
     "the replay of 'Logit' is a str, not a SweepPoint"),
    ({}, _curve_columns, "the replay of 'Logit' has no daily equity curve"),
    ({}, lambda r: setattr(_view(r).replays["Logit"], "equity_df", None),
     "the replay of 'Logit' has no daily equity curve"),
    ({}, lambda r: setattr(_view(r).replays["Logit"], "equity_df",
                           _view(r).replays["Logit"].equity_df.iloc[:0]),
     "the replay of 'Logit' has no daily equity curve"),
    ({}, _curve_end, "the replay of 'Logit' ends on"),
    ({}, _curve_opens_early,
     "the replay of 'Logit' is not one row a day from the day before the view's start "
     "(2026-08-31) to its end (2026-12-17)"),
    ({}, _curve_two_rows, "the replay of 'Logit' is not one row a day"),
    ({}, _curve_gap, "the replay of 'Logit' has a portfolio value that is not a finite number"),
    # Every column starts from the same money
    ({}, _opens_apart, "its replays start from different portfolio values"),
    ({}, _early_trade, "holds a trade entered before the view's start 2026-10-01"),
    ({}, _late_trade, "holds a trade entered after the view's end 2026-12-17"),
    ({}, _share_one_replay, "the replays of 'Logit' and 'XGBoost' are one object"),
    ({}, lambda r: _view(r).replays["Logit"].trades.append("a trade"),
     "not a list of BacktestTrades"),
    ({}, lambda r: setattr(_view(r), "trades_excluded", None),
     "its trades_excluded is a NoneType, not a dict"),
    ({}, lambda r: _view(r).trades_excluded.pop("Logit"), "its trades_excluded has the columns"),
    ({}, lambda r: _view(r).trades_excluded.update(Logit=-1),
     "its trades_excluded holds a count that is not"),
    ({"saved": None}, lambda r: _view(r).trades_excluded.update(Logit=2),
     "its trades_excluded counts dropped trades, though kept_settings excludes no category"),
    # The four per-kind tables
    ({}, lambda r: setattr(r, "entry_check", []), "entry_check is a list, not a dict"),
    ({"trained": ("random_forest",)}, lambda r: r.entry_check.update(logit={}),
     "entry_check names 'logit', which is not a trained kind"),
    ({}, lambda r: r.entry_check["logit"].pop("short_lived"),
     "entry_check['logit'] is not a dict of exactly all, monday_eligible, short_lived"),
    ({}, lambda r: r.entry_check["logit"]["all"].pop("mean_p"),
     "entry_check['logit']['all'] is not a dict of exactly pairs, events, bought, "
     "bought_events, paid and mean_p"),
    ({}, lambda r: _part(r, "all", pairs=-822), "pairs not a whole number of at least 0"),
    ({}, lambda r: _part(r, "all", paid=1.5), "paid not a whole number"),
    ({}, lambda r: _part(r, "short_lived", events=300), "its events (300) do not fit its pairs"),
    ({}, lambda r: _part(r, "short_lived", events=0), "its events (0) do not fit its pairs"),
    ({}, lambda r: _part(r, "short_lived", bought=300), "more pairs bought (300)"),
    ({}, lambda r: _part(r, "short_lived", bought_events=100),
     "its bought_events (100) do not fit"),
    ({}, lambda r: _part(r, "short_lived", bought_events=0), "its bought_events (0) do not fit"),
    ({}, lambda r: _part(r, "short_lived", paid=150), "more pairs paid (150)"),
    ({}, lambda r: _part(r, "short_lived", mean_p=None), "its mean_p is None, not a float"),
    ({}, lambda r: _part(r, "short_lived", mean_p=1.2), "its mean_p is 1.2, not a float"),
    ({}, lambda r: _part(r, "short_lived", bought=0, bought_events=0, paid=0),
     "though nothing was bought"),
    ({}, lambda r: _part(r, "all", pairs=823), "pairs (610 and 212) do not add up to all's"),
    ({}, lambda r: _part(r, "all", bought=1), "bought (402 and 131) do not add up to all's"),
    ({}, lambda r: _part(r, "all", paid=1), "paid (331 and 97) do not add up to all's"),
    ({}, lambda r: _part(r, "all", events=100), "all's events (100) are fewer than one part's"),
    ({}, lambda r: _part(r, "all", events=198), "all's events (198)"),
    ({}, lambda r: setattr(r, "calibration", None), "calibration is a NoneType, not a dict"),
    ({"trained": ("random_forest",)}, lambda r: r.calibration.update(logit=()),
     "calibration names 'logit', which is not a trained kind"),
    ({}, lambda r: r.calibration.update(logit=list(r.calibration["logit"])),
     "calibration['logit'] is a list, not a tuple"),
    ({}, lambda r: _tenth(r, 2, (0.5, 0.5, 10)),
     "calibration['logit'] tenth 3 is not a (mean forecast, share paid, rows, events) tuple"),
    ({}, lambda r: _tenth(r, 2, (0.54, 1.5, 4588, 28)),
     "its mean forecast and share paid are not both floats"),
    ({}, lambda r: _tenth(r, 2, (0.54, 0.5, 0, 0)), "tenth 3: its rows are not"),
    ({}, lambda r: _tenth(r, 2, (0.54, 0.5, 10, 11)), "tenth 3: its rows are not"),
    ({}, lambda r: _tenth(r, 2, (0.4, 0.5, 4588, 28)),
     "tenth 3: its mean forecast is below the tenth before it"),
    ({}, lambda r: r.calibration.update(logit=()),
     "calibration['logit'] has 0 tenths, not 1 to 10"),
    ({}, lambda r: r.calibration.update(logit=r.calibration["logit"]
                                        + r.calibration["logit"][-1:]),
     "calibration['logit'] has 11 tenths, not 1 to 10"),
    ({}, lambda r: r.calibration.update(logit=r.calibration["logit"][:9]),
     "calibration['logit'] has 9 tenths, though its"),
    ({}, lambda r: setattr(r, "importance", ()), "importance is a tuple, not a dict"),
    ({"trained": ("random_forest",)}, lambda r: r.importance.update(logit=()),
     "importance names 'logit', which is not a trained kind"),
    ({}, lambda r: r.importance.update(logit=None), "importance['logit'] is a NoneType"),
    ({}, lambda r: _ranked(r, 4, ("cost",)), "entry 5 is not a (column, weight) tuple"),
    ({}, lambda r: _ranked(r, 4, ("", 0.05)), "entry 5: its column is not a name"),
    ({}, lambda r: _ranked(r, 4, ("mid_spread", 0.05)), "entry 5: it names 'mid_spread' a second"),
    ({}, lambda r: _ranked(r, 4, ("cost", 1.5)), "entry 5: its weight 1.5 is not a float"),
    ({}, lambda r: _ranked(r, 4, ("cost", 0.09)), "entry 5: its weight is above the one before"),
    ({}, lambda r: r.importance.update(logit=()),
     "importance['logit'] lists 0 columns, not 1 to 20"),
    ({}, lambda r: r.importance.update(logit=r.importance["logit"] + (("buyable", 0.0),)),
     "importance['logit'] lists 21 columns, not 1 to 20"),
    ({}, lambda r: setattr(r, "history", ()), "history is a tuple, not a dict"),
    ({"trained": ("random_forest",)}, lambda r: r.history.update(logit=()),
     "history names 'logit', which is not a trained kind"),
    ({}, lambda r: r.history.update(logit=list(r.history["logit"])),
     "history['logit'] is a list, not a tuple"),
    ({}, lambda r: r.history.update(logit=r.history["logit"][:1] + ((SEPTEMBER, 0.2),)
                                    + r.history["logit"][2:]),
     "history['logit'] entry 2 is not a (month, accuracy ratio"),
    ({}, lambda r: _month(r, 1, month=date(2026, 10, 2)),
     "entry 2: its month datetime.date(2026, 10, 2) is not a month's first day"),
    ({}, lambda r: _month(r, 1, ratio=1.5), "entry 2: its accuracy ratio 1.5"),
    ({}, lambda r: _month(r, 1, brier=-0.1), "entry 2: its Brier score -0.1"),
    ({}, lambda r: _month(r, 1, rows=-5), "entry 2: its rows, training pairs, training events"),
    ({}, lambda r: _month(r, 1, calibrated=1), "entry 2: its calibrated is 1"),
    ({}, lambda r: r.history.update(logit=r.history["logit"][::-1]),
     "are not the tested months"),
    ({}, lambda r: r.history.update(logit=r.history["logit"][:3]), "are not the tested months"),
    ({}, lambda r: setattr(r, "settle_dropped", []), "settle_dropped is a list, not a dict"),
    ({}, lambda r: r.settle_dropped.update({date(2026, 8, 1): {}}),
     "settle_dropped names datetime.date(2026, 8, 1), which is not a tested month"),
    ({}, lambda r: r.settle_dropped.update({SEPTEMBER: [3]}),
     "settle_dropped[datetime.date(2026, 9, 1)] is a list, not a dict"),
    ({}, lambda r: r.settle_dropped[SEPTEMBER].update({"yes/no": 1}),
     "names the outcome 'yes/no'"),
    ({}, lambda r: r.settle_dropped[SEPTEMBER].update({"no/no": -1}),
     "['no/no'] is -1, not a whole number"),
    # The dates
    ({}, lambda r: setattr(r, "first_month", OCTOBER), "first_month is datetime.date(2026, 10, 1)"),
    ({}, lambda r: setattr(r, "first_month", None), "first_month is None, not the earliest"),
    ({"trained": ()}, lambda r: setattr(r, "first_month", SEPTEMBER),
     "though there are no views"),
    ({}, lambda r: setattr(r, "data_through", None), "data_through is None, though there are"),
    ({}, lambda r: setattr(r, "data_through", "2026-12-17"),
     "data_through is '2026-12-17', neither None nor a date"),
    ({}, lambda r: setattr(r, "trained_at", fx.TRAINED_AT.replace(tzinfo=None)),
     "neither None nor a timezone-aware UTC datetime"),
    ({}, lambda r: setattr(r, "trained_at", fx.TRAINED_AT.replace(
        tzinfo=timezone(timedelta(0), "GMT"))),
     "neither None nor a timezone-aware UTC datetime"),
    ({}, lambda r: setattr(r, "trained_at", pd.Timestamp(fx.TRAINED_AT)),
     "neither None nor a timezone-aware UTC datetime"),
    ({}, lambda r: setattr(r, "trained_at", None),
     "trained_at is None, though final_models holds a file"),
    # The Backtest tab's model replays and what they held
    ({}, lambda r: setattr(r, "cap_replays", []), "cap_replays is neither None nor a dict"),
    ({}, lambda r: setattr(r, "held_rebalance", []), "held_rebalance is neither None nor a tuple"),
    ({}, lambda r: setattr(r, "cap_replays", None),
     "cap_replays and held_rebalance are not both None or both set"),
    ({}, lambda r: setattr(r, "held_rebalance", None),
     "cap_replays and held_rebalance are not both None or both set"),
    ({"cap_replays": False}, lambda r: setattr(r, "held_rebalance", (0.05, 3)),
     "cap_replays and held_rebalance are not both None or both set"),
    ({"trained": ()}, lambda r: (setattr(r, "cap_replays", {}),
                                 setattr(r, "held_rebalance", (0.05, 3))),
     "cap_replays is set, though views holds no view"),
    ({}, lambda r: setattr(r, "held_rebalance", (0.05,)),
     "held_rebalance is not a (min_price_move, rebalance_wait_days) tuple"),
    ({}, lambda r: setattr(r, "held_rebalance", (0.0, 3)),
     "held_rebalance's min_price_move is 0.0, not None or a float above 0"),
    ({}, lambda r: setattr(r, "held_rebalance", (math.nan, 3)),
     "held_rebalance's min_price_move is nan"),
    ({}, lambda r: setattr(r, "held_rebalance", (0.05, True)),
     "held_rebalance's rebalance_wait_days is True, not a whole number"),
    ({}, lambda r: setattr(r, "held_rebalance", (0.05, config.REBALANCE_MIN_DAYS_SINCE_TRADE_MAX
                                                 + 1)),
     "held_rebalance's rebalance_wait_days is 31, not a whole number"),
    ({}, lambda r: setattr(r, "held_rebalance", (0.05, 4)),
     "held_rebalance (0.05, 4) is not kept_settings' minimum price move and wait"),
    ({}, lambda r: setattr(r, "held_rebalance", (None, 3)),
     "held_rebalance (None, 3) is not kept_settings' minimum price move and wait"),
    ({}, lambda r: _rekey(r, ("logit", 0.05, "no"), ("logit", 0.05)),
     "cap_replays key ('logit', 0.05) is not a (kind, cap, choice) tuple"),
    ({"trained": ("random_forest",)},
     lambda r: _rekey(r, ("random_forest", 0.05, "no"), ("logit", 0.05, "no")),
     "cap_replays key ('logit', 0.05, 'no') names 'logit', which is not a trained kind"),
    ({}, lambda r: _rekey(r, ("logit", 0.1, "no"), ("logit", 1, "no")),
     "cap_replays key ('logit', 1, 'no'): its cap is not a float above 0 and at most 1"),
    ({}, lambda r: _rekey(r, ("logit", 0.05, "no"), ("logit", np.float64(0.05), "no")),
     "its cap is not a float above 0 and at most 1"),
    ({}, lambda r: _rekey(r, ("logit", 0.05, "no"), ("logit", 0.0, "no")),
     "cap_replays key ('logit', 0.0, 'no'): its cap is not a float above 0"),
    ({}, lambda r: _rekey(r, ("logit", 0.05, "no"), ("logit", 1.5, "no")),
     "cap_replays key ('logit', 1.5, 'no'): its cap is not a float above 0"),
    ({}, lambda r: _rekey(r, ("logit", 0.05, "no"), ("logit", math.inf, "no")),
     "cap_replays key ('logit', inf, 'no'): its cap is not a float above 0"),
    ({}, lambda r: _rekey(r, ("logit", 0.05, "7"), ("logit", 0.05, "14")),
     "cap_replays key ('logit', 0.05, '14'): its choice is not a rebalancing choice's key "
     "('no', 'maturity', '1', '7')"),
    ({}, lambda r: r.cap_replays.update({("logit", 0.05, "no"): {}}),
     "cap_replays[('logit', 0.05, 'no')] is a dict, not a SweepPoint"),
    ({}, lambda r: r.cap_replays.update({("logit", 0.05, "no"): replace(
        r.cap_replays[("logit", 0.05, "no")], size_cap=0.1)}),
     "cap_replays[('logit', 0.05, 'no')] is stamped with the size cap 0.1, not its key's"),
    ({}, lambda r: setattr(r.cap_replays[("logit", 0.05, "no")], "trades", ()),
     "cap_replays[('logit', 0.05, 'no')]'s trades are a tuple, not a list"),
    ({}, lambda r: r.cap_replays.pop(("xgboost", 0.1, "maturity")),
     "cap_replays holds other caps or choices for 'xgboost' than for 'logit'"),
    ({}, lambda r: r.cap_replays.update({("neural_network", 0.2, "no"): replace(
        r.cap_replays[("neural_network", 0.1, "no")], size_cap=0.2)}),
     "cap_replays holds other caps or choices for 'neural_network' than for 'logit'"),
    ({}, lambda r: _drop_choice(r, 0.05, "7"),
     "cap_replays has no replay at Rebalance yes until 7 day(s) before the close for 'logit' "
     "at the cap 0.05: every cap has every"),
    ({}, lambda r: setattr(r, "cap_replays", {}), "cap_replays holds no replay, though it is set"),
    # The column counts: None, or one count of at least 1 per history entry
    ({}, lambda r: setattr(r, "columns_used", []), "columns_used is a list, not None or a dict"),
    ({"trained": ("logit",)}, lambda r: setattr(r, "columns_used", {"xgboost": (1, 1, 1, 1)}),
     "columns_used names 'xgboost', which has no history"),
    ({}, lambda r: setattr(r, "columns_used", {"logit": [5, 5, 5, 5]}),
     "columns_used['logit'] is a list, not a tuple"),
    ({}, lambda r: setattr(r, "columns_used", {"logit": (5, 5)}),
     "columns_used['logit'] holds 2 counts, not one for each of its 4 history entries"),
    ({}, lambda r: setattr(r, "columns_used", {"logit": (5, 0, 5, 5)}),
     "columns_used['logit']: its counts are not all whole numbers of at least 1"),
    ({}, lambda r: setattr(r, "columns_used", {"logit": (5, True, 5, 5)}),
     "columns_used['logit']: its counts are not all whole numbers of at least 1"),
    # The last guard: a shape no rule foresaw is reported, not raised
    ({}, lambda r: setattr(_view(r), "start", _Unequal()),
     "the results could not be checked to the end (RuntimeError: cannot compare)"),
    ({}, lambda r: setattr(_view(r), "start", _UnequalUnreadably()),
     "the results could not be checked to the end (_Unreadable: its message could not be "
     "read)"),
]


class TestEachRule:
    """model_results_problems names each rule's problem when that rule alone is broken."""

    @pytest.mark.parametrize("arguments, change, words", _RULES,
                             ids=[f"{n:03d}-{words[:48]}" for n, (_, _, words)
                                  in enumerate(_RULES)])
    def test_the_problem_is_named(self, arguments, change, words):
        results = fx.model_results(**arguments)
        assert model_results_problems(results) == []
        change(results)
        problems = model_results_problems(results)
        assert any(words in problem for problem in problems), problems
        assert all(isinstance(problem, str) and problem for problem in problems)

    @pytest.mark.parametrize("results", [
        None, "results", 42, ModelResults(*[None] * 15), ModelResults(*[{}] * 15),
        ModelResults(*[()] * 15)], ids=["None", "text", "number", "all None", "all dicts",
                                        "all tuples"])
    def test_it_never_raises(self, results):
        problems = model_results_problems(results)
        assert problems and all(isinstance(problem, str) for problem in problems)

    def test_not_a_model_results(self):
        assert model_results_problems("results") == ["the results are a str, not a ModelResults"]


def _globals_named(data: bytes) -> set[tuple[str, str]]:
    """
    Read every (module, name) a pickle's GLOBAL and STACK_GLOBAL opcodes load, without loading it.

    A GLOBAL (pickle protocols 0 to 3) carries "module name" itself. A
    STACK_GLOBAL (protocol 4 and up) takes the two strings pushed just
    before it, each pushed as text or fetched back from the pickle's memo,
    so this keeps the memo of every value an opcode pushed (text as itself,
    anything else as None).

    Args:
        data (bytes): The pickle.

    Returns:
        set[tuple[str, str]]: Each module and name it loads.
    """
    named: set[tuple[str, str]] = set()
    pushed: list[str | None] = []
    memo: dict[int, str | None] = {}
    for opcode, arg, _ in pickletools.genops(data):
        name = opcode.name
        if name == "GLOBAL":
            module, _, attribute = arg.partition(" ")
            named.add((module, attribute))
            pushed.append(None)
        elif name == "STACK_GLOBAL":
            module, attribute = pushed[-2], pushed[-1]
            assert isinstance(module, str) and isinstance(attribute, str)
            named.add((module, attribute))
            pushed.append(None)
        elif name == "MEMOIZE":
            memo[len(memo)] = pushed[-1] if pushed else None
        elif name in ("PUT", "BINPUT", "LONG_BINPUT"):
            memo[arg] = pushed[-1] if pushed else None
        elif name in ("GET", "BINGET", "LONG_BINGET"):
            pushed.append(memo.get(arg))
        elif name.endswith("UNICODE") and isinstance(arg, str):
            pushed.append(arg)
        elif opcode.stack_after:
            pushed.append(None)
    return named


def _globals_loaded(data: bytes) -> set[tuple[str, str]]:
    """
    Load a pickle, recording every (module, name) it asks for.

    Args:
        data (bytes): The pickle.

    Returns:
        set[tuple[str, str]]: Each module and name the load looked up.
    """
    named: set[tuple[str, str]] = set()

    class Recording(pickle.Unpickler):
        """An unpickler that writes down each class it looks up."""

        def find_class(self, module, name):
            """
            Record the lookup, then look it up as usual.

            Args:
                module (str): The module.
                name (str): The name in it.

            Returns:
                Any: What the usual lookup finds.
            """
            named.add((module, name))
            return super().find_class(module, name)

    Recording(io.BytesIO(data)).load()
    return named


class TestPickling:
    """Pickled results name only plain classes and load back as they were."""

    # Protocol 3 names each class with GLOBAL, 4 and up with STACK_GLOBAL
    # (protocols below 3 respell standard modules by their Python 2 names)
    @pytest.mark.parametrize("protocol", [3, pickle.HIGHEST_PROTOCOL])
    @pytest.mark.parametrize("saved", fx.SAVED_CHOICES)
    def test_they_name_only_the_backtester_the_standard_library_pandas_and_numpy(
            self, saved, protocol):
        data = pickle.dumps(fx.model_results(saved=saved), protocol=protocol)
        named = _globals_named(data)
        # The scan reads exactly what a real load looks up
        assert named == _globals_loaded(data)
        assert {("kalshi_betting.backtester", name) for name in (
            "ModelResults", "ModelView", "SweepPoint", "BacktestTrade")} <= named
        for module, name in named:
            top = module.split(".")[0]
            assert (module == "kalshi_betting.backtester" or top in sys.stdlib_module_names
                    or top in ("pandas", "numpy")), (module, name)
        # Never config.py's classes: a model is named by a plain tuple
        assert not any(module.startswith("kalshi_betting.") and module
                       != "kalshi_betting.backtester" for module, _ in named)

    @pytest.mark.parametrize("saved", fx.SAVED_CHOICES)
    def test_they_load_back_unchanged(self, saved):
        results = fx.model_results(saved=saved)
        loaded = pickle.loads(pickle.dumps(results, protocol=pickle.HIGHEST_PROTOCOL))
        assert loaded is not results
        assert model_results_problems(loaded) == []
        _assert_same_results(loaded, results)
        # The two row sets of a month still share one replay
        assert (loaded.views[(SEPTEMBER, "all")].replays["Logit"]
                is loaded.views[(SEPTEMBER, "monday")].replays["Logit"])

    def test_results_saved_before_the_column_counts_load_with_none(self):
        # Results pickled before ModelResults had columns_used hold no such
        # attribute: they load with the class's default, None, and keep the layout
        results = fx.model_results()
        del results.__dict__["columns_used"]
        loaded = pickle.loads(pickle.dumps(results, protocol=pickle.HIGHEST_PROTOCOL))
        assert "columns_used" not in loaded.__dict__ and loaded.columns_used is None
        assert model_results_problems(loaded) == []

    def test_column_counts_load_back_and_keep_the_layout(self):
        results = fx.model_results()
        results.columns_used = {kind: (len(config.MODEL_KINDS),) * len(fx.MONTHS)
                                for kind in results.history}
        results.columns_used["neural_network"] = (1,) * len(fx.MONTHS)
        assert model_results_problems(results) == []
        loaded = pickle.loads(pickle.dumps(results, protocol=pickle.HIGHEST_PROTOCOL))
        assert loaded.columns_used == results.columns_used
