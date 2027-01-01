"""
File: test_model_results.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests the models' results layout (laid out for the Models page that
    model_page.py draws and the dashboard's Models tab shows), for the pair
    models, their average and the single-contract models, which forecast
    whether a time-series pair pays, and for the saved live settings. It
    checks config.py's model constants of the layout (the kinds and their
    names, and how few calibration tenths may pass),
    backtester.model_results_problems (the layout's one shape check: one
    test per rule, each breaking that rule on a fresh copy of the test
    results and checking the problem is named, and that it never raises),
    and the test results themselves (tests/model_results_fixture.py), which
    keep every rule.

Dependencies:
    kalshi_betting.backtester and config, and
    tests/model_results_fixture.py. Offline and quick: nothing here calls
    Kalshi, reads a database or trains a model.

Notes:
    Each rule test builds the test results afresh (they are small and quick
    to build), so no test can change what another reads.
"""
import copy
import io
import math
import pickle
import pickletools
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from typing import Any

import numpy as np
import pandas as pd
import pytest

from kalshi_betting import backtester, config
from kalshi_betting.backtester import ModelResults, ModelView, model_results_problems

from . import model_results_fixture as fx

SEPTEMBER, OCTOBER, NOVEMBER = fx.MONTHS[:3]


class TestTheConstants:
    """config.py's model constants of the layout: the kinds and their names agree, and the
    calibration list may hold fewer tenths only while its rows are too few to fill them all."""

    def test_the_kinds_and_their_names_agree(self):
        assert config.MODEL_KINDS == ("logit", "random_forest", "xgboost", "neural_network")
        assert config.MODEL_CONTRACT_KINDS == (
            "contract_logit", "contract_random_forest", "contract_xgboost",
            "contract_neural_network")
        # A file can also hold the average of the four, or a model of single contracts,
        # whichever of them a run makes
        assert config.MODEL_FILE_KINDS == (
            *config.MODEL_KINDS, "equal_average", *config.MODEL_CONTRACT_BASE)
        assert config.MODEL_NAMES == {
            "logit": "Logit", "random_forest": "Random forest", "xgboost": "XGBoost",
            "neural_network": "Neural network", "equal_average": "Equal average",
            "contract_logit": "Logit (single)", "contract_random_forest": "Random forest (single)",
            "contract_xgboost": "XGBoost (single)",
            "contract_neural_network": "Neural network (single)"}
        # Every kind has a name, given in the kinds' own order, and no two
        # kinds share one (a view keys its columns by these names)
        assert tuple(config.MODEL_NAMES) == config.MODEL_FILE_KINDS
        assert len(set(config.MODEL_NAMES.values())) == len(config.MODEL_FILE_KINDS)

    def test_a_single_contract_kind_uses_the_settings_of_its_pair_kind(self, monkeypatch):
        # A saved one is still such a kind when no run trains it
        monkeypatch.setattr(config, "MODEL_CONTRACT_KINDS", ())
        assert [config.model_family(kind) for kind in config.MODEL_FILE_KINDS] == [
            *config.MODEL_KINDS, "equal_average", *config.MODEL_KINDS]
        assert [kind for kind in config.MODEL_FILE_KINDS if config.is_contract_kind(kind)] == [
            *config.MODEL_CONTRACT_BASE]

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


class TestTheFixture:
    """The test results keep every rule of the layout."""

    @pytest.mark.parametrize("saved", fx.SAVED_CHOICES)
    def test_every_saved_choice_keeps_every_rule(self, saved):
        assert model_results_problems(fx.model_results(saved=saved)) == []

    def test_a_wait_of_0_days_is_no_wait(self):
        # config.rebalance_min_days accepts 0 (no wait), so the run's own
        # settings may carry it, and so may what the Backtest tab's model
        # replays held, which is the kept settings' own
        for saved in fx.SAVED_CHOICES:
            results = fx.model_results(saved=saved)
            results.kept_settings["rebalance_wait_days"] = 0
            results.held_rebalance = (results.held_rebalance[0], 0)
            assert model_results_problems(results) == []

    def test_the_average_is_a_fifth_kind_or_not_there_at_all(self):
        results = fx.model_results(trained=_FIVE)
        assert model_results_problems(results) == []
        assert [kind for kind, *_ in results.final_models] == list(_FIVE)
        # Switched off, it is neither trained nor explained
        for trained in (config.MODEL_KINDS, ("logit",), ()):
            results = fx.model_results(trained=trained)
            assert "equal_average" not in results.not_trained
            assert model_results_problems(results) == []
            # Switched on, it may say why it is missing
            results.not_trained["equal_average"] = "It needs all four models."
            assert model_results_problems(results) == []

    def test_a_run_lists_every_single_contract_kind_it_was_asked_for_or_none(self, monkeypatch):
        results = fx.model_results(trained=config.MODEL_FILE_KINDS)
        assert model_results_problems(results) == []
        assert [kind for kind, *_ in results.final_models] == list(config.MODEL_FILE_KINDS)
        # One of them trained: the other three say why they were not
        results = fx.model_results(trained=(*_FIVE, "contract_xgboost"))
        assert model_results_problems(results) == [] and list(results.not_trained) == [
            "contract_logit", "contract_random_forest", "contract_neural_network"]
        # None asked for: none is trained or explained
        results = fx.model_results()
        assert not results.not_trained and model_results_problems(results) == []
        # A run is asked only for the ones config.py lists, so the others are not missed
        monkeypatch.setattr(backtester, "MODEL_CONTRACT_KINDS", ("contract_logit",
                                                                 "contract_xgboost"))
        results.not_trained.update(contract_logit="It failed.", contract_xgboost="It failed.")
        assert model_results_problems(results) == []

    def test_a_saved_average_that_is_off_is_a_kind_with_no_reason(self):
        results = fx.model_results(saved="model")
        results.saved_model_kind = "equal_average"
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


def _rules_field(results: ModelResults, **changes) -> None:
    """
    Change fields of the results' replays under the saved settings' own rules.

    Args:
        results (ModelResults): The results, changed in place.
        **changes: Fields of ModelRulesReplays and their new values.
    """
    results.rules_replays = replace(results.rules_replays, **changes)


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


def _check(results, **changes) -> None:
    """
    Change logit's first month check.

    Args:
        results (backtester.ModelResults): The results, changed in place.
        **changes: Any of month, learned, new, unseen and ranking -> its new
            value.
    """
    first, *rest = results.month_checks["logit"]
    names = ("month", "learned", "new", "unseen", "ranking")
    results.month_checks["logit"] = (
        tuple(changes.get(name, value) for name, value in zip(names, first, strict=True)), *rest)


def _contract_view(results: ModelResults, **changes) -> None:
    """
    Change the single-contract kinds' own table beside September's "all" view.

    Args:
        results (ModelResults): The results, changed in place.
        **changes: Fields of ContractView and their new values.
    """
    key = (SEPTEMBER, "all")
    results.contract_views[key] = replace(results.contract_views[key], **changes)


def _pick(results: ModelResults, **changes) -> None:
    """
    Change which settings were picked for logit's September model.

    Args:
        results (ModelResults): The results, changed in place.
        **changes: Fields of ModelPick and their new values.
    """
    first, *rest = results.picked["logit"]
    results.picked["logit"] = (replace(first, **changes), *rest)


def _drop_view(results: ModelResults, row_set: str = "monday") -> None:
    """Remove one of September's views, its Monday one unless another is named."""
    del results.views[(SEPTEMBER, row_set)]


def _rules_view_with_no_rules(results: ModelResults) -> None:
    """Give September a view of the hours the saved rules allow, though there are no rules."""
    results.views[(SEPTEMBER, "my_rules")] = replace(_view(results), row_set="my_rules")


def _unshare_replay(results: ModelResults) -> None:
    """Give September's Monday view its own copy of Logit's replay."""
    monday = _view(results, row_set="monday")
    monday.replays["Logit"] = copy.copy(monday.replays["Logit"])


def _share_one_replay(results: ModelResults) -> None:
    """Make Logit's replay serve as XGBoost's too, in every row set of September."""
    for row_set in (*config.MODEL_ROW_SETS, config.MODEL_ROW_SET_RULES):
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


# The four kinds and their average
_FIVE = (*config.MODEL_KINDS, config.MODEL_AVERAGE_KIND)
# The fixture's arguments for results with every kind of model, the single-contract ones too
_EVERY_KIND = {"trained": config.MODEL_FILE_KINDS}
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
    ({}, lambda r: setattr(r, "saved_model_rules", "some_pairs"),
     "saved_model_rules 'some_pairs' is not one of"),
    ({}, lambda r: setattr(r, "saved_model_rules", "my_rules"),
     "saved_model_rules is 'my_rules', though the saved settings trade no model"),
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
    # What each input column does to a model's forecast
    ({}, lambda r: setattr(r, "input_effects", ()), "input_effects is a tuple, not a dict"),
    ({"trained": ("random_forest",)}, lambda r: r.input_effects.update(logit=()),
     "input_effects names 'logit', which is not a trained kind"),
    ({}, lambda r: r.input_effects.update(logit=()),
     "input_effects['logit'] is not a tuple of at least one column"),
    ({}, lambda r: r.input_effects.update(logit=(("cost", 0.5, 0.1),)),
     "1 entries are not (column, weight, effect, combined effect)"),
    ({}, lambda r: r.input_effects.update(logit=(("cost", 0.5, 0.1, 0.1),) * 2),
     "input_effects['logit'] names a column a second time"),
    ({}, lambda r: r.input_effects.update(logit=(("cost", 0.1, 0.1, 0.1),
                                                 ("pace", 0.2, None, None))),
     "pace's weight 0.2 is not a float from 0 to the one before it"),
    ({}, lambda r: r.input_effects.update(logit=(("cost", 0.5, 1.5, 0.1),)),
     "cost's effects [1.5, 0.1] are not floats from -1 to 1"),
    ({}, lambda r: setattr(r, "shap", ()), "shap is a tuple, not a dict"),
    ({}, lambda r: r.shap.update(logit=tuple((f"c{n}", ((1.0, 0.1),)) for n in range(21))),
     "shap['logit'] lists 21 columns, more than 20"),
    ({}, lambda r: r.shap.update(logit=(("cost", ((1.0, 1.1),)),)),
     "cost's dots are not (value or None, push) pairs"),
    ({}, lambda r: r.shap.update(logit=(("cost", ((1.0, 0.1),)), ("pace", ((None, 0.1),) * 2))),
     "shap['logit']: pace has 2 dots, not 1"),
    ({}, lambda r: setattr(r, "conditional_shap", ()), "conditional_shap is a tuple, not a dict"),
    ({}, lambda r: r.conditional_shap.update(
        logit=tuple((f"c{n}", ((1.0, 0.1),)) for n in range(21))),
     "conditional_shap['logit'] lists 21 columns, more than 20"),
    ({}, lambda r: r.conditional_shap.pop("logit"),
     "conditional_shap and shap name different kinds"),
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
    # Each month's model on the hours it learned from and on new ones
    ({}, lambda r: setattr(r, "month_checks", []), "month_checks is a list, not a dict"),
    ({"trained": ("random_forest",)}, lambda r: r.month_checks.update(logit=()),
     "month_checks names 'logit', which is not a trained kind"),
    ({}, lambda r: r.month_checks.update(logit=[]), "month_checks['logit'] is not a tuple of"),
    ({}, lambda r: r.month_checks.update(logit=r.month_checks["logit"][:3]),
     "month_checks['logit']: its months are not the tested months in order"),
    ({}, lambda r: _check(r, learned=(5, 6, (0.1, 0.1, 0.1), (0.1, 0.1, 0.1))), "in their bounds"),
    ({}, lambda r: _check(r, learned=(5, 2, (0.1, 1.1, 0.1), (0.1, 0.1, 0.1))), "in their bounds"),
    ({}, lambda r: _check(r, learned=(5, 2, (0.1, 0.1, 0.1), (0.1, 0.1))), "in their bounds"),
    ({}, lambda r: _check(r, unseen=(10**9, 2, (0.1, 0.1, 0.1), (0.1, 0.1, 0.1))),
     "counts more hours of new events than hours in the month"),
    ({}, lambda r: _check(r, ranking="upside down"), "'upside down' is not one of"),
    # Each month's own scores
    ({}, lambda r: setattr(r, "month_scores", []), "month_scores is a list, not a dict"),
    ({}, lambda r: r.month_scores.pop(date(2026, 10, 1)),
     "month_scores: its months are not the tested months in order"),
    ({}, lambda r: r.month_scores.update({date(2026, 9, 1): 3}), "is a int, not a ModelPartScores"),
    ({}, lambda r: r.month_scores.update({date(2026, 9, 1): replace(
        r.month_scores[date(2026, 9, 1)], events=10**9)}), "no more events than rows"),
    ({}, lambda r: r.month_scores[date(2026, 9, 1)].metrics["log_loss"].pop("Kalshi's price"),
     "its log_loss row has the columns"),
    ({}, lambda r: r.month_scores[date(2026, 9, 1)].metrics["brier_score"].update(
        Logit=(1.5, None, None)), "brier_score of 'Logit'"),
    # The scores in each band of mid spread
    ({}, lambda r: setattr(r, "band_scores", []), "band_scores is a list, not a dict"),
    ({}, lambda r: r.band_scores.pop(9), "band_scores: its bands are not every band in order"),
    ({}, lambda r: setattr(r, "band_scores", {}), "band_scores: its bands are not every band"),
    ({}, lambda r: r.band_scores.update({3: 3}), "band_scores[3] is a int, not a ModelPartScores"),
    ({}, lambda r: r.band_scores[4].metrics["log_loss"].pop("Kalshi's price"),
     "its log_loss row has the columns"),
    # How often a single-contract model's chance for a pair is at its most, and the stake there
    (_EVERY_KIND, lambda r: _view(r).cap_stake.update({"Logit (single)": 1.0000000000000002}),
     "the view from 2026-09-01 (all hours): its cap_stake of 'Logit (single)' is "
     "1.0000000000000002, neither None nor a float from 0 to 1"),
    (_EVERY_KIND, lambda r: r.month_scores[SEPTEMBER].at_cap.pop("XGBoost (single)"),
     "month_scores[datetime.date(2026, 9, 1)]: its at_cap is not a dict of exactly the "
     "single-contract models' columns"),
    # Those models' own table of scores, one contract at a time
    (_EVERY_KIND, lambda r: setattr(r, "contract_views", {}),
     "contract_views does not hold one table for each view"),
    (_EVERY_KIND, lambda r: _contract_view(r, row_set="monday"),
     "contract_views[(datetime.date(2026, 9, 1), 'all')] is not a ContractView of its key's "
     "month and row set"),
    (_EVERY_KIND, lambda r: _contract_view(r, contracts=10**6),
     "its rows 61300, contracts 1000000 and events 356 are not three counts"),
    (_EVERY_KIND, lambda r: _contract_view(r, share_yes=None), "its share_yes is None"),
    (_EVERY_KIND, lambda r: _contract_view(r, metrics={
        **r.contract_views[(SEPTEMBER, "all")].metrics, "precision": {}}),
     "contract_views[(datetime.date(2026, 9, 1), 'all')]: its metrics rows are"),
    # The settings picked for each month's model and for the final one
    ({}, lambda r: setattr(r, "picked", []), "picked is a list, not a dict"),
    ({"trained": ("random_forest",)}, lambda r: r.picked.update(logit=()),
     "picked names 'logit', which is not a trained kind"),
    ({}, lambda r: r.picked.update(logit=r.picked["logit"][::-1]),
     "picked['logit'] is not a tuple of ModelPicks"),
    ({}, lambda r: _pick(r, score=math.inf),
     "picked['logit']: datetime.date(2026, 9, 1)'s pick holds something of the wrong kind"),
    # The changes to training that were switched on
    # The average of the four: beside all of them, or left out
    ({"trained": _FIVE}, lambda r: r.not_trained.update(equal_average="It failed."),
     "the model kind 'equal_average' is in both final_models and not_trained"),
    ({"trained": _FIVE}, lambda r: setattr(r, "final_models", r.final_models[1:]),
     "'equal_average' is in final_models without the four it averages"),
    ({"trained": _FIVE}, lambda r: setattr(
        r, "final_models", (r.final_models[4], *r.final_models[:4])),
     "names 'logit' after 'equal_average', out of the model kinds' order"),
    # The single-contract kinds: two of the four, explained or trained, leave two unsaid
    ({}, lambda r: r.not_trained.update(contract_logit="It failed.", contract_xgboost="It failed."),
     "the model kind 'contract_random_forest' is in neither final_models nor not_trained"),
    ({"trained": config.MODEL_FILE_KINDS}, lambda r: setattr(
        r, "final_models", r.final_models[:7]),
     "the model kind 'contract_xgboost' is in neither final_models nor not_trained"),
    ({}, lambda r: setattr(r, "changes", ["price_start"]), "is not a tuple of names from"),
    ({}, lambda r: setattr(r, "changes", ("price_start", "luck")), "is not a tuple of names from"),
    ({}, lambda r: setattr(r, "changes", ("price_start",) * 2), "each at most once"),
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
    ({}, lambda r: setattr(r, "held_rebalance", (math.nan, 3)),
     "held_rebalance's min_price_move is nan"),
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
    ({}, lambda r: _rekey(r, ("logit", 0.05, "no"), ("logit", np.float64(0.05), "no")),
     "its cap is not a float above 0 and at most 1"),
    ({}, lambda r: _rekey(r, ("logit", 0.05, "no"), ("logit", 0.0, "no")),
     "cap_replays key ('logit', 0.0, 'no'): its cap is not a float above 0"),
    ({}, lambda r: _rekey(r, ("logit", 0.05, "no"), ("logit", 1.5, "no")),
     "cap_replays key ('logit', 1.5, 'no'): its cap is not a float above 0"),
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
    # The hours the saved rules allow: a view exactly when there are rules
    ({}, lambda r: _drop_view(r, "my_rules"),
     "the views from 2026-09-01 lack the row set my_rules"),
    ({"saved": None}, _rules_view_with_no_rules,
     "views has the key (datetime.date(2026, 9, 1), 'my_rules')"),
    ({"saved": "model"}, _rules_view_with_no_rules,
     "views has the key (datetime.date(2026, 9, 1), 'my_rules')"),
    # The models under the saved settings' own rules
    ({}, lambda r: setattr(r, "rules_replays", None),
     "rules_replays is None, neither replays nor why there are none"),
    ({"saved": None}, lambda r: setattr(r, "rules_replays", " "),
     "rules_replays is ' ', neither replays nor why there are none"),
    ({"trained": ()}, lambda r: setattr(r, "rules_replays", "nothing is saved"),
     "rules_replays is set, though views holds no view"),
    ({"saved": "my_rules"}, lambda r: setattr(r, "rules_replays", "a reason"),
     "rules_replays gives a reason for no replays, though the saved settings trade a model"),
    ({"saved": None}, lambda r: setattr(r, "rules_replays", fx.model_results().rules_replays),
     "rules_replays holds replays, though no settings were saved"),
    ({}, lambda r: _rules_field(r, spread_band=(0.8, 0.2)), "rules_replays' spread_band"),
    ({}, lambda r: _rules_field(r, spread_band=(0.2, 0.7)),
     "rules_replays' replays holds something that is not a replay at its spread band"),
    ({}, lambda r: _rules_field(r, buy_min_days_to_close=0),
     "rules_replays' buy_min_days_to_close is 0"),
    ({}, lambda r: _rules_field(r, tier_floors_dropped=None),
     "rules_replays' tier_floors_dropped is not True or False"),
    ({}, lambda r: r.rules_replays.replays.pop(OCTOBER),
     "rules_replays' replays does not hold every From month"),
    ({}, lambda r: r.rules_replays.replays[OCTOBER].pop("Logit"),
     "rules_replays' replays does not hold every From month"),
    ({}, lambda r: r.rules_replays.trades_excluded[OCTOBER].update(Logit=-1),
     "rules_replays' trades_excluded holds something that is not a whole number"),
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
