"""
File: test_k_by_days_live.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Tests for K by days in live runs: a k for each group of days between a
    pair's two deadlines (config.KByDays), measured by a backtest and saved as
    an optional live setting that is off until someone switches it on. They
    check that a live run and the backtest read the same k for new trades,
    add-ons and trims; that a pair whose days cannot be read is left alone;
    that the setting off changes nothing; which saves and run flags are
    refused; and which changes warn that held pairs may be sold down.

Dependencies:
    kalshi_betting.config and strategy, and the test helpers of
    test_backtester, test_k_by_days, test_main, test_seller and
    test_strategy, which run the pair finder, the seller, main.py's flags and
    the backtest.

Notes:
    The measuring itself, the backtest's runs and its pages are tested in
    test_k_by_days.py, and the Trading tab's menu in test_defaults_server.py.
    Every test pins the live settings (pre_toggle_defaults), so config.py's
    own defaults may change without touching a figure here.
"""
import dataclasses
import json
import logging
from datetime import datetime, timedelta

import pytest

from kalshi_betting import config, strategy

from . import test_backtester as _tb
from . import test_main as _tm
from . import test_seller as _ts
from .conftest import make_k_by_days, make_k_table, make_model_pin
from .test_k_by_days import _Every
from .test_strategy import make_booked_pair

pytestmark = pytest.mark.usefixtures("pre_toggle_defaults")

# Each group's first and last day, and the k _TABLE gives it
_EDGES = [(0, 0.3), (7, 0.3), (8, 0.5), (15, 0.5), (16, 0.7), (30, 0.7)]
_KS = (0.3, 0.5, 0.7)
# The same edges for trims, at higher k's: a held pair is past its Kelly share
# only at a k that leaves it little chance of paying
_TRIM_KS = (0.75, 0.85, 0.95)
_TRIM_EDGES = [(day, _TRIM_KS[_KS.index(k)]) for day, k in _EDGES]


def _with(table: config.KByDays | None, settings: config.LiveSettings | None = None,
          **changes) -> config.LiveSettings:
    """
    Settings with K by days on (or off, for None) at the pair choice it needs.

    Args:
        table (config.KByDays | None): The values; None turns it off.
        settings (config.LiveSettings | None): The settings to change; None
            is the pinned ones.
        **changes: More settings to change.

    Returns:
        config.LiveSettings: The settings.
    """
    return dataclasses.replace(config.live_settings() if settings is None else settings,
                               **{"pair_choice": "expected", "k_by_days": table, **changes})


def _save(settings: config.LiveSettings) -> config.LiveSettings:
    """Save settings as the test's own live defaults, with no source note."""
    return config.save_live_defaults(settings, source="")


class TestTheSettingItself:
    """An optional toggle, off when missing, saved and read whole, refused beside what it cannot go with."""

    def test_off_unless_saved(self, saved_live_defaults):
        assert config.live_settings().k_by_days is None
        record = json.loads(config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8"))
        # Off is not written, so a file an older version can read stays so
        assert "k_by_days" not in record["settings"]
        assert config.read_saved_live_defaults().k_by_days is None

    def test_saved_values_come_back_whole(self):
        table = make_k_by_days()
        saved = _save(_with(table))
        assert saved.k_by_days == table == config.read_saved_live_defaults().k_by_days
        record = json.loads(config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8"))
        assert record["settings"]["k_by_days"] == config.k_by_days_to_json(table)
        # Switched off again, the file is as one that never had it
        _save(_with(None))
        record = json.loads(config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8"))
        assert "k_by_days" not in record["settings"]

    @pytest.mark.parametrize("changes, words", [
        ({"pair_choice": "widest"}, "K by days needs pair_choice 'expected', got 'widest'"),
        ({"tier_floors": False}, "tier floors on, not off"),
        ({"spread_band": (0.2, 0.8)}, "spread band none, not 0.2-0.8"),
        ({"buy_min_days_to_close": 7}, "not 7 days"),
        ({"exclude_categories": ("Sports",)}, "exclude categories none, not Sports"),
        ({"exclude_tags": ("Soccer",)}, "exclude tags none, not Soccer"),
        ({"model": make_model_pin(), **config.MODEL_FIXED_TOGGLES, "k_by_days": make_k_by_days()},
         "k_by_days"),
        ({"category_k": make_k_table(), **config.CATEGORY_K_FIXED_TOGGLES,
          "k_by_days": make_k_by_days()}, "k_by_days"),
    ])
    def test_what_it_cannot_go_with_is_refused(self, changes, words):
        with pytest.raises(ValueError) as caught:
            _with(make_k_by_days(), **changes)
        assert words in str(caught.value), str(caught.value)

    def test_the_one_event_rule_is_checked_only_when_saving(self, monkeypatch):
        # Settings with the other rule can be built and read, so changing that
        # constant never stops a scheduled run; only a new save is refused
        _save(_with(make_k_by_days()))
        monkeypatch.setattr(config, "TIME_SERIES_SAME_EVENT_LADDERS", False)
        settings = config.read_saved_live_defaults()
        assert settings.k_by_days is not None
        with pytest.raises(ValueError, match="pairs within one event"):
            _save(settings)
        assert config.read_saved_live_defaults() == settings

    def test_a_damaged_table_in_the_file_is_refused(self):
        _save(_with(make_k_by_days()))
        record = json.loads(config.LIVE_DEFAULTS_FILE.read_text(encoding="utf-8"))
        record["settings"]["k_by_days"]["groups"][0]["k"] = 1.5
        config.LIVE_DEFAULTS_FILE.write_text(json.dumps(record), encoding="utf-8")
        with pytest.raises(config.LiveDefaultsError, match="k_by_days"):
            config.read_saved_live_defaults()

    def test_the_longest_settings_that_fit_are_saved_and_longer_ones_refused(self):
        # A table keeps its own copy of the excluded names, so they count twice
        def names(count: int) -> tuple[str, ...]:
            """That many tags of 40 characters."""
            return tuple(f"Politics · {n:029d}" for n in range(count))

        fits = names(config.DEFAULTS_SERVER_MAX_FILTER_NAMES)
        saved = _save(_with(make_k_by_days(exclude_tags=fits), exclude_tags=fits))
        assert saved.exclude_tags == saved.k_by_days.rules.exclude_tags == fits
        before = config.LIVE_DEFAULTS_FILE.read_bytes()
        with pytest.raises(ValueError):
            _save(_with(make_k_by_days(exclude_tags=names(900)), exclude_tags=names(900)))
        assert config.LIVE_DEFAULTS_FILE.read_bytes() == before


class TestNewTrades:
    """A live run and the backtest size a new pair at the k of the days between its deadlines."""

    @pytest.mark.parametrize("across", [False, True])
    @pytest.mark.parametrize("gap, k", _EDGES[1:])
    def test_both_sides_buy_the_same_at_the_group_s_k(self, monkeypatch, gap, k, across):
        case = _tb.TestLivePicksWhatTheBacktestPicks()
        table = make_k_by_days(_KS, tier_floors=False)
        first = _tb._LADDER_M1 + timedelta(days=5)
        rungs = (_tb._Rung("SOON", "BTC exceed $80k", "KXBTC-1", first, 0.20, 0.19),
                 _tb._Rung("LATE", "BTC exceed $80k", "KXBTCB-1" if across else "KXBTC-1",
                           first + timedelta(days=gap), 0.60, 0.59))
        # The same pair, scores and count of contracts on both sides
        case._agree(monkeypatch, rungs, [("SOON", "LATE")], changes={"k_by_days": table},
                    k_by_days_tables=_Every(table))
        assert case.point.trades[0].interval_discount == k
        [spec] = case._live(monkeypatch, _tb._LADDER_M1, rungs,
                            case._settings("expected", k_by_days=table))
        assert spec.interval_discount == k

    @pytest.mark.parametrize("seed", range(6))
    def test_random_markets_give_the_same_trades(self, monkeypatch, seed):
        case = _tb.TestLivePicksWhatTheBacktestPicks()
        table = make_k_by_days((0.9, 0.4, 0.7), tier_floors=False)
        rungs = case._random_rungs(seed)
        live = case._tickers(case._live(monkeypatch, _tb._LADDER_M1, rungs,
                                        case._settings("expected", k_by_days=table)))
        both = case._backtest({_tb._LADDER_M1: rungs}, k_by_days_tables=_Every(table))
        assert both[_tb._LADDER_M1] == live != []

    @staticmethod
    def _pair(days: int | None, **changes):
        """A priced pair whose contracts close this many days apart (None: one has no closing time)."""
        pair = make_booked_pair([(0.30, 0.38, 1_000)], pB=0.62)
        pair.market_b.close_time = (None if days is None else
                                    pair.market_a.close_time + timedelta(days=days))
        return dataclasses.replace(pair, **changes)

    @pytest.mark.parametrize("gap, k", _EDGES)
    def test_the_sizer_uses_the_group_s_k_and_names_it(self, caplog, gap, k):
        caplog.set_level(logging.INFO)
        pair = self._pair(gap)
        spec = strategy.compute_trade(pair, 1_000_000, settings=_with(make_k_by_days(_KS)))
        same = strategy.compute_trade(pair, 1_000_000,
                                      settings=_with(None, interval_discount=k))
        assert spec == same and spec.interval_discount == k
        sized = [r.getMessage() for r in caplog.records if "Trade computed" in r.getMessage()]
        # The k and its group on the pair's line, and only with K by days on
        assert f" at k {k:.3f} ({config.gap_group_label(config.DEADLINE_GAP_GROUPS[_KS.index(k)])}"\
            in sized[0]
        assert " at k " not in sized[1]

    @pytest.mark.parametrize("days, why", [
        (31, "31 days between its deadlines, more than K by days covers"),
        (None, "the days between its deadlines cannot be read")])
    def test_a_pair_with_no_group_is_not_sized_and_says_why(self, caplog, monkeypatch, days, why):
        caplog.set_level(logging.INFO)
        # The score needs a closing time, which the unreadable pair lacks
        monkeypatch.setattr(strategy, "expected_monthly_return", lambda *args: 0.01)
        pair = self._pair(days)
        assert strategy.compute_trade(pair, 1_000_000,
                                      settings=_with(make_k_by_days(_KS))) is None
        assert any(why in r.getMessage() for r in caplog.records), caplog.text

    def test_three_equal_values_size_exactly_as_one_k(self):
        for gap in (3, 10, 20):
            pair = self._pair(gap)
            assert strategy.compute_trade(
                pair, 1_000_000,
                settings=_with(make_k_by_days((0.55, 0.55, 0.55), overall=0.55))
            ) == strategy.compute_trade(pair, 1_000_000,
                                        settings=_with(None, interval_discount=0.55))

    def test_three_values_of_1_buy_nothing_and_say_so(self, caplog):
        caplog.set_level(logging.INFO)
        table = make_k_by_days((1.0, 1.0, 1.0), overall=1.0)
        assert strategy.compute_trade(self._pair(5), 1_000_000, settings=_with(table)) is None
        assert any("K by days" in text for text in config.live_rule_warnings(_with(table)))

    def test_a_tiny_k_stays_under_the_size_cap(self):
        table = make_k_by_days((1e-9, 1e-9, 1e-9), overall=1e-9)
        spec = strategy.compute_trade(self._pair(5), 100_000, settings=_with(table, size_cap=0.2))
        assert 0 < spec.total_cost_with_fees <= 0.2 * 1_000


class TestAddOns:
    """An add-on to a held pair is sized at its own group's k, as a new pair is."""

    @staticmethod
    def _held_pair(days: int):
        """The priced pair, 20 contracts of it held."""
        pair = TestNewTrades._pair(days)
        sides = ((pair.market_a.ticker, "yes"), (pair.market_b.ticker, "no"))
        return dataclasses.replace(pair, held=_tb.HeldPair(
            sides=sides, count=20.0, cost_dollars=14.0, value_dollars=13.6, fees_dollars=0.4))

    @pytest.mark.parametrize("gap, k", _EDGES)
    def test_the_same_count_as_at_that_k(self, gap, k):
        pair = self._held_pair(gap)
        spec = strategy.compute_trade(pair, 100_000, settings=_with(make_k_by_days(_KS)))
        assert spec is not None and spec.interval_discount == k
        assert spec == strategy.compute_trade(pair, 100_000,
                                              settings=_with(None, interval_discount=k))

    def test_no_group_means_no_add_on_with_a_reason(self, caplog):
        caplog.set_level(logging.INFO)
        pair = self._held_pair(45)
        assert strategy.compute_trade(pair, 100_000, settings=_with(make_k_by_days(_KS))) is None
        assert "45 days between its deadlines, more than K by days covers" in caplog.text
        # With it off the days are not looked at
        assert strategy.compute_trade(pair, 100_000, settings=_with(None)) is not None


def _day(moment: datetime) -> str:
    """A date as a contract's wording writes it."""
    return f"{moment:%b} {moment.day}, {moment.year}"


def _reworded(case, gap: int, *, across: bool, together: bool = False):
    """
    Move a held case's second deadline, in its wording and its closing time, and in its backtest trade.

    Args:
        case: test_seller's _TrimCase or _LoneTrimCase, just built.
        gap (int): Days from the first deadline to the second.
        across (bool): Whether the two contracts sit on two events.
        together (bool): Whether both close at the first one's time, whatever
            their wording says.

    Returns:
        The case.
    """
    later = _ts._A_CLOSE + timedelta(days=gap)
    changes = {"title": f"Will the rocket launch by {_day(later)}?",
               "close_time": _ts._A_CLOSE if together else later}
    if not across:
        changes["event_ticker"] = _ts._EV_A
    world = case.world
    for listed in (world.markets, world.known):
        listed[_ts._B] = dataclasses.replace(listed[_ts._B], **changes)
    case.trade = dataclasses.replace(case.trade, deadline_gap_days=gap, lone_gap_days=gap,
                                     close_date_b=changes["close_time"].date())
    return case


class TestTrims:
    """A held pair is sold down at its own group's k, live and in the backtest alike."""

    @staticmethod
    def _case():
        """A held pair worth more than its Kelly share of $50 at any of _TRIM_KS' k, under no cap."""
        return _ts._TrimCase(a_now=(0.30, 0.72), b_now=(0.62, 0.40))

    @staticmethod
    def _settings(table: config.KByDays | None, k: float = 0.8) -> config.LiveSettings:
        """Rebalancing on, no size cap, with K by days on or off."""
        return _with(table, _ts._trim_settings(k=k))

    def _live(self, monkeypatch, case, settings) -> list[int]:
        """What a live run sells of each plan, at $50 in all."""
        return [plan.count for plan in case.world.trims(
            monkeypatch, settings, cash_cents=5_000 - case.positions_cents,
            positions_value_cents=case.positions_cents)]

    @pytest.mark.parametrize("across", [False, True])
    @pytest.mark.parametrize("gap, k", _TRIM_EDGES[1:])
    def test_both_sides_sell_the_same_at_the_group_s_k(self, monkeypatch, caplog, gap, k, across):
        caplog.set_level(logging.INFO)
        case = _reworded(self._case(), gap, across=across)
        on = self._settings(make_k_by_days(_TRIM_KS))
        sold = self._live(monkeypatch, case, on)
        assert sold == [case.backtest(5_000, settings=on)[0].sell] and 0 < sold[0] < case.n
        # As at that one k, and each group's k sells another count
        assert sold == self._live(monkeypatch, case, self._settings(None, k))
        assert len({tuple(self._live(monkeypatch, case, self._settings(None, other)))
                    for other in _TRIM_KS}) == 3
        label = config.gap_group_label(config.DEADLINE_GAP_GROUPS[_TRIM_KS.index(k)])
        assert f"k {k:.3f} ({label}" in caplog.text

    def test_one_event_closing_at_one_moment_reads_its_worded_days(self, monkeypatch):
        case = _reworded(self._case(), 10, across=False, together=True)
        on = self._settings(make_k_by_days(_TRIM_KS))
        assert self._live(monkeypatch, case, on) == self._live(
            monkeypatch, case, self._settings(None, 0.85))
        assert self._live(monkeypatch, case, on) == [case.backtest(5_000, settings=on)[0].sell]

    @pytest.mark.parametrize("late, k", [(2, 0.85), (5, 0.75)])
    def test_two_open_events_count_the_days_between_their_closes(self, monkeypatch, late, k):
        """
        An open pair across two events is trimmed even when a close is days off its worded deadline.

        Only a contract that has already paid out has its close checked against
        its wording, since only that close can have come early. Here the first
        contract, still open, closes `late` days after the deadline it states.
        """
        case = _reworded(self._case(), 10, across=True)
        for listed in (case.world.markets, case.world.known):
            listed[_ts._A] = dataclasses.replace(
                listed[_ts._A], close_time=_ts._A_CLOSE + timedelta(days=late))
        case.trade = dataclasses.replace(case.trade, deadline_gap_days=10 - late,
                                         lone_gap_days=None)
        on = self._settings(make_k_by_days(_TRIM_KS))
        sold = self._live(monkeypatch, case, on)
        assert sold == self._live(monkeypatch, case, self._settings(None, k)) != []
        assert sold == [case.backtest(5_000, settings=on)[0].sell]

    @pytest.mark.parametrize("across", [False, True])
    def test_over_30_days_is_left_alone_with_a_reason(self, monkeypatch, caplog, across):
        caplog.set_level(logging.INFO)
        case = _reworded(self._case(), 31, across=across)
        on = self._settings(make_k_by_days(_TRIM_KS))
        assert self._live(monkeypatch, case, on) == []
        assert "31 days between its deadlines, more than K by days covers" in caplog.text
        assert case.backtest(5_000, settings=on)[0].sell == 0
        # With it off, the pair is sold down at the set k as before
        assert self._live(monkeypatch, case, self._settings(None)) != []


class TestTrimsOfALoneLeg:
    """A lone later contract, whose partner paid out $0, is trimmed only when its days are known."""

    @staticmethod
    def _case(gap: int = 10, *, across: bool = True, closed_early: int = 0):
        """The lone contract, its partner closed this many days before its worded deadline."""
        case = _reworded(_ts._LoneTrimCase(b_now=(0.30, 0.72)), gap, across=across)
        for listed in (case.world.lookup, case.world.known):
            listed[_ts._A] = dataclasses.replace(
                listed[_ts._A], close_time=_ts._A_CLOSE - timedelta(days=closed_early))
        return case

    _live = TestTrims._live
    _settings = staticmethod(TestTrims._settings)

    @pytest.mark.parametrize("across, closed_early", [(True, 0), (True, 1), (False, 0),
                                                      (False, 6)])
    def test_known_days_trim_at_their_k(self, monkeypatch, across, closed_early):
        # On one event the worded days are enough, whenever the partner closed.
        # Across two, a partner that closed a day early makes the closes 11
        # days apart, still in the same group
        case = self._case(across=across, closed_early=closed_early)
        on = self._settings(make_k_by_days(_TRIM_KS))
        sold = self._live(monkeypatch, case, on)
        assert sold == self._live(monkeypatch, case, self._settings(None, 0.85)) != []
        assert sold == [case.backtest(5_000, settings=on)[0].sell]

    def test_a_partner_that_closed_early_means_no_trim(self, monkeypatch, caplog):
        caplog.set_level(logging.INFO)
        case = self._case(closed_early=6)
        case.trade = dataclasses.replace(case.trade, lone_gap_days=None)
        on = self._settings(make_k_by_days(_TRIM_KS))
        assert self._live(monkeypatch, case, on) == []
        assert ("the days between its deadlines cannot be read (its partner may have closed more "
                "than 1 day away from the deadline it states)") in caplog.text
        assert case.backtest(5_000, settings=on)[0].sell == 0

    def test_with_it_off_unreadable_days_change_nothing(self, monkeypatch, caplog):
        # The same trim and the same log lines whether the days can be read or not
        caplog.set_level(logging.INFO)
        lines = []
        for early in (0, 6):
            caplog.clear()
            assert self._live(monkeypatch, self._case(closed_early=early),
                              self._settings(None)) != []
            lines.append([r.getMessage() for r in caplog.records])
        assert lines[0] == lines[1] and lines[0]
        assert not any("days between" in line for line in lines[0])


class TestSaleWarnings:
    """The red warning that held pairs may be sold down, for every way K by days can raise a k."""

    _OFF = dict(rebalance=True, interval_discount=0.6)

    @pytest.mark.parametrize("before, after, named", [
        # Switched on: 8-15 days goes from the set 0.6 to 0.9
        (None, (0.45, 0.9, None), "8-15 days from 0.600 to 0.900"),
        # Switched off: 0-7 days goes back up to 0.6
        ((0.45, 0.9, None), None, "0-7 days from 0.450 to 0.600"),
        # New values
        ((0.45, 0.9, None), (0.8, 0.9, None), "0-7 days from 0.450 to 0.800"),
    ])
    def test_each_change_that_raises_a_k_is_warned_about(self, before, after, named):
        def settings(ks):
            """Settings at these values, or with K by days off."""
            return _with(None if ks is None else make_k_by_days(ks), **self._OFF)

        [text] = config.rebalance_change_warnings(settings(before), settings(after))
        assert named in text and "can sell more of the held pairs" in text
        # With Rebalance no nothing is sold down, so nothing is warned about
        assert config.rebalance_change_warnings(
            settings(before), dataclasses.replace(settings(after), rebalance=False)) == []

    def test_switching_off_warns_that_pairs_with_no_k_get_one(self):
        # Every group's k is above the set k, so none rises; pairs over 30
        # days or unreadable, never trimmed until now, can be
        on = _with(make_k_by_days((0.9, 0.9, 0.9), overall=0.9), **self._OFF)
        [text] = config.rebalance_change_warnings(on, _with(None, **self._OFF))
        assert "over 30" in text and "rises" not in text

    def test_no_k_that_rises_is_not_warned_about(self):
        on = _with(make_k_by_days(), **self._OFF)
        lower = _with(make_k_by_days((0.4, 0.9, None)), **self._OFF)
        assert config.rebalance_change_warnings(on, on) == []
        assert config.rebalance_change_warnings(on, lower) == []
        # The set k is not used while it is on, so changing it sells nothing
        assert config.rebalance_change_warnings(
            on, dataclasses.replace(on, interval_discount=0.9)) == []


class TestRunFlags:
    """--k-by-days takes the values themselves; --no-k-by-days turns it off for one run."""

    _TEXT = staticmethod(lambda table: f"--k-by-days={config.k_by_days_text(table)}")

    @staticmethod
    def _refused(seen: dict) -> None:
        """The run stopped before logging, a client or a run mode: nothing was asked of Kalshi."""
        assert seen["code"] == 2
        assert not seen["logging_set_up"] and not seen["client_built"]
        assert "settings" not in seen

    @pytest.mark.parametrize("mode", ["dev", "prod"])
    def test_values_are_laid_over_the_saved_settings(self, monkeypatch, mode):
        saved = _tm._save_live_defaults(pair_choice="expected")
        table = make_k_by_days()
        seen = _tm._main_with(monkeypatch, ["--mode", mode, self._TEXT(table)])
        assert seen["code"] == config.EXIT_OK and seen["reference"] == saved
        assert seen["settings"] == dataclasses.replace(saved, k_by_days=table)

    def test_the_off_flag_keeps_the_rest(self, monkeypatch):
        saved = _tm._save_live_defaults(pair_choice="expected", k_by_days=make_k_by_days())
        seen = _tm._main_with(monkeypatch, ["--mode", "prod", "--no-k-by-days"])
        assert seen["settings"] == dataclasses.replace(saved, k_by_days=None)
        line = config.describe_live_settings(seen["settings"], seen["reference"])
        assert line.count("(default:") == 1 and "| K by days off (default: on (values " in line

    @pytest.mark.parametrize("flags, words", [
        (["--pair-choice", "widest"], "K by days needs pair_choice 'expected'"),
        (["--no-tier-floors"], "K by days was measured under other rules"),
        (["--spread-min", "0.2"], "K by days was measured under other rules"),
        (["--buy-min-days-to-close", "7"], "K by days was measured under other rules"),
        (["--exclude-category", "Sports"], "K by days was measured under other rules"),
    ])
    def test_a_flag_that_breaks_what_it_needs_stops_the_run(self, monkeypatch, capsys, flags,
                                                            words):
        _tm._save_live_defaults(pair_choice="expected", k_by_days=make_k_by_days())
        self._refused(_tm._main_with(monkeypatch, ["--mode", "prod", *flags]))
        assert words in capsys.readouterr().err
        # With K by days off for that run, the same flag is fine
        seen = _tm._main_with(monkeypatch, ["--mode", "prod", *flags, "--no-k-by-days"])
        assert seen["code"] == config.EXIT_OK and seen["settings"].k_by_days is None

    @pytest.mark.parametrize("saved, flags, named", [
        # Turning K by days on needs the other pair choice
        ("widest", lambda table: [TestRunFlags._TEXT(table)], "--k-by-days"),
        # Off or not, and at either pair choice, a cap of 107% is no setting
        ("expected", lambda table: ["--no-k-by-days", "--size-cap", "107"],
         "--size-cap, --no-k-by-days"),
        ("widest", lambda table: ["--pair-choice", "expected", "--size-cap", "107"],
         "--size-cap, --pair-choice")])
    def test_a_refused_run_names_the_flags_it_was_given(self, monkeypatch, capsys, saved, flags,
                                                        named):
        # So whoever typed them can see which ones to look at
        _tm._save_live_defaults(pair_choice=saved)
        self._refused(_tm._main_with(
            monkeypatch, ["--mode", "prod", *flags(make_k_by_days())]))
        assert f"invalid live setting for this run ({named}): " in capsys.readouterr().err

    @pytest.mark.parametrize("text, words", [
        ("", "--k-by-days: "), ("[]", "--k-by-days: "), ("0.45", "--k-by-days: "),
        (config.k_by_days_text(make_k_by_days()).replace('"k":0.45', '"k":NaN', 1),
         "--k-by-days: ")])
    def test_damaged_values_are_refused(self, monkeypatch, capsys, text, words):
        _tm._save_live_defaults(pair_choice="expected")
        self._refused(_tm._main_with(monkeypatch, ["--mode", "prod", f"--k-by-days={text}"]))
        assert words in capsys.readouterr().err

    def test_both_flags_at_once_are_refused(self, monkeypatch, capsys):
        _tm._save_live_defaults(pair_choice="expected")
        self._refused(_tm._main_with(monkeypatch, [
            "--mode", "prod", self._TEXT(make_k_by_days()), "--no-k-by-days"]))
        assert "not allowed with argument" in capsys.readouterr().err

    def test_k_on_its_own_never_sets_a_k(self, monkeypatch, capsys):
        # argparse reads --k as the start of --k-by-days, whose value must be a
        # whole table: a number typed there stops the run, never sizes a trade
        _tm._save_live_defaults(pair_choice="expected")
        self._refused(_tm._main_with(monkeypatch, ["--mode", "prod", "--k", "0.8"]))
        assert "--k-by-days" in capsys.readouterr().err

    def test_a_run_started_with_every_setting_as_a_flag_reads_back_the_same(self, monkeypatch):
        # What the Trading tab's buttons pass
        for table in (None, make_k_by_days()):
            wanted = _with(table)
            _tm._save_live_defaults(tier_floors=False)
            seen = _tm._main_with(monkeypatch, ["--mode", "prod",
                                                *config.live_settings_argv(wanted)])
            assert seen["code"] == config.EXIT_OK
            assert dataclasses.replace(seen["settings"], origin=wanted.origin) == wanted


def test_every_edge_day_is_in_the_group_it_names():
    # _EDGES follows the groups themselves, so a group whose days change fails here
    table = make_k_by_days(_KS)
    assert [(day, table.lookup(day).k) for day, _ in _EDGES] == _EDGES
    assert [days for pair in config.DEADLINE_GAP_GROUPS for days in pair] == [
        day for day, _ in _EDGES]
    assert table.lookup(31) is None and table.lookup(None) is None
