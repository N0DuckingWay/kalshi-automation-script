"""
File: test_k_by_days.py
Author: Claude
Last edited by: Claude

Purpose:
    Tests K by days in the backtest: one k for each group of days between a
    pair's two deadlines, measured on settled pairs. Covers which pairs it is
    measured on, when each result starts to count, the values each day may use,
    the two runs and three forecasts it is judged by, and how a simulation
    trades with it.

Dependencies:
    Tests kalshi_betting.backtester against made-up settled pairs. Uses
    make_k_by_days, make_k_table and pre_toggle_defaults from conftest.py.

Notes:
    Every pair here is quoted 0.20 / 0.60 with a NO ask of 0.40 on the later
    contract unless a test says otherwise, so its mid spread is 0.40 and a
    group's k is its share of losing pairs divided by 0.40. Nothing here calls
    Kalshi or reads a real file. The table itself, its file and its checks are
    tested in test_config.py; the page in test_dashboard.py.
"""
import logging
import random
from dataclasses import astuple, replace
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from kalshi_betting import backtester, config, model_lab, model_page, scanner

from . import model_results_fixture as fx
from .conftest import make_k_by_days, make_k_table, make_model_pin

START = date(2026, 1, 5)
SPREAD = 0.40


def _market(ticker: str, event: str, deadline: date, result: str, settled: date, *,
            close: date | None = None, scheduled: date | None = None,
            field: str = "latest_expiration_time", worded: bool = True) -> dict:
    """
    One settled market.

    Args:
        ticker (str): Its ticker.
        event (str): Its event's ticker.
        deadline (date): The last day its wording includes.
        result (str): "yes" or "no".
        settled (date): The day it paid out, at noon UTC.
        close (date | None): Keyword-only. The day it really closed; `settled` when None.
        scheduled (date | None): Keyword-only. Its scheduled close; None for none.
        field (str): Keyword-only. The time that close was worked out from.
        worded (bool): Keyword-only. Whether its wording names the deadline.

    Returns:
        dict: The market's record.
    """
    when = f" by {deadline:%B} {deadline.day}, {deadline.year}" if worded else ""
    market = {"ticker": ticker, "event_ticker": event, "title": f"Will it happen{when}?",
              "event_title": f"Will {event} happen?", "subtitle": "", "result": result,
              "close_time": f"{close or settled}T00:00:00+00:00",
              "settlement_ts": f"{settled}T12:00:00+00:00"}
    if scheduled is not None:
        market[backtester._SCHEDULED_CLOSE_KEY] = int(
            datetime(scheduled.year, scheduled.month, scheduled.day, tzinfo=UTC).timestamp())
        market[backtester._SCHEDULED_CLOSE_FIELD_KEY] = field
    return market


def _pair(name: str, monday: date, gap: int, lost: bool, *, series: str = "SER",
          across: bool = False, field: str = "latest_expiration_time", first: int = 7,
          quotes: tuple[float, float, float] = (0.20, 0.60, 0.40), mondays: int = 1) -> dict:
    """
    One settled pair the backtest could buy on a Monday.

    Args:
        name (str): What its tickers start with.
        monday (date): The Monday it first passes.
        gap (int): The days between its two deadlines.
        lost (bool): Whether the event happened between them.
        series (str): Keyword-only. Its series' ticker.
        across (bool): Keyword-only. Two events, with scheduled closes, rather than one.
        field (str): Keyword-only. The time those closes were worked out from.
        first (int): Keyword-only. The days from the Monday to the first deadline.
        quotes (tuple): Keyword-only. The YES asks of both and the later one's NO ask.
        mondays (int): Keyword-only. How many Mondays in a row it passes.

    Returns:
        dict: The prepared entry record.
    """
    early, late = monday + timedelta(days=first), monday + timedelta(days=first + gap)
    events = (f"{series}-{name}A", f"{series}-{name}B") if across else (f"{series}-{name}",) * 2
    # A loss settles the later contract early, as soon as the event happens
    markets = [_market(f"{name}-{leg}", event, deadline, result, settled,
                       scheduled=deadline if across else None, field=field)
               for leg, event, deadline, result, settled in (
                   ("A", events[0], early, "no", early + timedelta(days=1)),
                   ("B", events[1], late, "yes" if lost else "no",
                    early + timedelta(days=2) if lost else late + timedelta(days=1)))]
    p_a, p_b, n_b = quotes
    days = [{"entry_date": monday + timedelta(weeks=week), "pA": p_a, "pB": p_b,
             "nA": round(1.0 - p_a, 4), "nB": n_b, "mA": markets[0], "mB": markets[1],
             "gap_days": gap} for week in range(mondays)]
    return {"pair_type": "time_series", "canon": name, "group_key": name,
            "entry": {**days[0], "later": tuple(days[1:])}}


def _season(weeks: int = 24, *, across: bool = False) -> list[dict]:
    """
    Pairs of every group of days, some of which lost, passing on `weeks` Mondays in a row.

    Each Monday has five pairs 5 days apart (one loses), five 12 days apart
    (one loses every other week) and one 20 days apart (none loses), so the
    groups' k are about 0.5, 0.25 and, with no loss, the k of all pairs.

    Args:
        weeks (int): How many Mondays.
        across (bool): Keyword-only. Pairs across two events rather than on one.

    Returns:
        list[dict]: The records, in scan order.
    """
    return [_pair(f"W{week}G{gap}N{number}", START + timedelta(weeks=week), gap,
                  number == 0 and lost(week), across=across)
            for week in range(weeks)
            for gap, count, lost in ((5, 5, lambda _week: True), (12, 5, lambda w: w % 2 == 0),
                                     (20, 1, lambda _week: False))
            for number in range(count)]


def _live(**changes) -> config.LiveSettings:
    """The pinned settings (k 0.75, tier floors on, any gap) with `changes`."""
    return replace(config.live_settings(), **changes)


def _pairs(entries: list[dict], listing: dict | None = None, *, ladders: bool = True, **changes):
    """backtester._k_by_days_pairs over `entries` under the pinned settings with `changes`."""
    return backtester._k_by_days_pairs(entries, _live(**changes), listing, start_date=START,
                                       same_event_ladders=ladders)


def _results(entries: list[dict], *, live: config.LiveSettings | None = None,
             end: date = date(2026, 9, 1), listing: dict | None = None):
    """backtester._k_by_days_results over `entries`, to `end`."""
    return backtester._k_by_days_results(
        _live() if live is None else live, entries=entries, start_date=START,
        initial_balance=10_000.0, end_date=end, same_event_ladders=True,
        series_categories=listing)


def _observation(day: date, gap: int, lost: bool, *, event: str = "E",
                 implied: float = SPREAD) -> backtester.CalibrationObservation:
    """One measured pair whose result was known on `day`."""
    return backtester.CalibrationObservation(
        gap_days=gap, implied=implied, in_between=lost, event_ticker=event, category="Other",
        known_on=day, entry_on=day - timedelta(days=30))


def _rules(**changes) -> config.KDaysRules:
    """The rules make_k_by_days measures under, with `changes`."""
    return make_k_by_days(**changes).rules


@pytest.mark.usefixtures("pre_toggle_defaults")
class TestWhichPairsCount:
    """Which pairs K by days may use, and the day each one's result starts to count."""

    @pytest.mark.parametrize("scheduled, field, ahead", [
        (date(2026, 3, 1), "latest_expiration_time", True),
        (date(2026, 3, 1), "expected_expiration_time", True),
        # On a settled market close_time is when it really closed
        (date(2026, 3, 1), "close_time", False),
        (None, "latest_expiration_time", False)])
    def test_a_close_must_have_been_set_in_advance(self, scheduled, field, ahead):
        market = _market("T", "E-1", date(2026, 3, 1), "no", date(2026, 3, 2),
                         scheduled=scheduled, field=field)
        assert backtester._close_set_ahead(market) is ahead

    def test_a_close_with_no_recorded_source_counts_as_unknown(self):
        market = _market("T", "E-1", date(2026, 3, 1), "no", date(2026, 3, 2),
                         scheduled=date(2026, 3, 1))
        del market[backtester._SCHEDULED_CLOSE_FIELD_KEY]
        assert not backtester._close_set_ahead(market)

    @pytest.mark.parametrize("field", ["close_time", "latest_expiration_time",
                                       "expected_expiration_time"])
    def test_the_source_is_recorded_beside_the_scheduled_close(self, field):
        market = _market("SER-1-T", "SER-1", date(2026, 3, 1), "no", date(2026, 3, 2))
        timing = (1_000, 1_500, 1_200)
        rules = {"SER": (field, 0, frozenset({300}), 9)}
        epoch = backtester._write_scheduled_close(market, timing, rules)
        assert market[backtester._SCHEDULED_CLOSE_KEY] == epoch
        assert market[backtester._SCHEDULED_CLOSE_FIELD_KEY] == field
        # A record used again keeps neither once there is no rule
        assert backtester._write_scheduled_close(market, timing, {}) is None
        assert not {backtester._SCHEDULED_CLOSE_KEY,
                    backtester._SCHEDULED_CLOSE_FIELD_KEY} & set(market)

    def test_a_pair_on_one_event_needs_no_scheduled_close(self):
        assert backtester._days_known_ahead(_pair("P", START, 5, False))

    @pytest.mark.parametrize("which", ["mA", "mB"])
    def test_a_pair_across_two_events_needs_both(self, which):
        rec = _pair("P", START, 5, False, across=True)
        assert backtester._days_known_ahead(rec)
        rec["entry"][which][backtester._SCHEDULED_CLOSE_FIELD_KEY] = "close_time"
        assert not backtester._days_known_ahead(rec)

    def test_a_result_waits_14_days_past_the_later_deadline(self):
        # A loss settles weeks early, and still waits for its deadline
        rec = _pair("P", START, 20, True)
        observation, _broken = backtester._calibration_observation(rec)
        assert observation.known_on == START + timedelta(days=9)
        assert (backtester._k_days_counts_on(rec, observation.known_on)
                == START + timedelta(days=7 + 20 + config.K_BY_DAYS_SETTLE_DAYS))

    def test_a_late_settlement_counts_the_day_after_it(self):
        settled = START + timedelta(days=200)
        assert (backtester._k_days_counts_on(_pair("P", START, 5, False), settled)
                == settled + timedelta(days=1))

    def test_an_unreadable_deadline_is_read_from_the_scheduled_close(self):
        rec = _pair("P", START, 5, False, across=True)
        late = rec["entry"]["mB"]
        late.update(_market("P-B", "SER-PB", START, "no", START + timedelta(days=13),
                            scheduled=START + timedelta(days=40), worded=False))
        assert (backtester._k_days_counts_on(rec, START + timedelta(days=13))
                == START + timedelta(days=40 + config.K_BY_DAYS_SETTLE_DAYS))
        late.pop(backtester._SCHEDULED_CLOSE_KEY)
        assert backtester._k_days_counts_on(rec, START + timedelta(days=13)) is None

    def test_a_pair_with_no_known_settlement_never_counts(self):
        assert backtester._k_days_counts_on(_pair("P", START, 5, False), None) is None

    def test_left_out_pairs_are_in_nothing_and_are_counted(self):
        ours = [_pair("ONE", START, 5, True), _pair("TWO", START, 12, False, across=True)]
        early = [_pair("X1", START, 5, True, across=True, field="close_time"),
                 _pair("X2", START, 5, False, across=True, field="close_time")]
        found = _pairs([early[0], *ours, early[1]])
        assert found.kept == ours and found.excluded == 0
        assert [o.gap_days for _day, o in found.observations] == [5, 12]
        assert [o.in_between for o in found.left_out] == [True, False]

    def test_excluded_categories_and_tags_are_dropped_first(self):
        listing = {"SER": ("Politics", ("Elections",)), "OUT": ("Sports", ("Soccer",))}
        ours, theirs = _pair("P", START, 5, False), _pair("Q", START, 5, True, series="OUT")
        for changes in ({"exclude_categories": ("Sports",)}, {"exclude_tags": ("Soccer",)}):
            found = _pairs([ours, theirs], listing, **changes)
            assert (found.kept, found.excluded, len(found.observations)) == ([ours], 1, 1)
        # Without the listing nothing is guessed
        assert _pairs([ours], None, exclude_categories=("Sports",)) is None

    def test_the_rules_are_the_saved_ones(self):
        found = _pairs([], {"SER": ("Politics", ())}, ladders=False, tier_floors=False,
                       spread_band=(0.2, 0.8), buy_min_days_to_close=7,
                       exclude_categories=("Sports",), exclude_tags=("Politics · Elections",))
        assert found.tables.rules == config.KDaysRules(
            tier_floors=False, spread_band=(0.2, 0.8), buy_min_days_to_close=7,
            exclude_categories=("Sports",), exclude_tags=("Politics · Elections",),
            same_event_ladders=False)

    def test_a_pair_that_cannot_be_measured_is_still_traded(self):
        broken = _pair("P", START, 5, False)
        broken["entry"]["mA"]["result"] = "yes"
        crossed = _pair("Q", START, 5, False, quotes=(0.60, 0.60, 0.40))
        found = _pairs([broken, crossed])
        assert found.kept == [broken, crossed] and found.observations == []


@pytest.mark.usefixtures("pre_toggle_defaults")
class TestTheValues:
    """What one set of settled pairs measures: each group's k, and when it borrows all pairs' k."""

    _DAY = date(2026, 6, 1)

    def _table(self, *groups):
        """The values measured on (days apart, pairs, losing pairs, mid spread) groups."""
        observations = [_observation(self._DAY, gap, number < lost, event=f"E{number // 2}",
                                     implied=implied)
                        for gap, count, lost, implied in groups for number in range(count)]
        return backtester._k_by_days_table(observations, _rules(), built_from="a test")

    def test_each_k_is_the_share_lost_over_the_average_gap(self):
        table = self._table((3, 60, 12, 0.40), (10, 50, 20, 0.50), (25, 80, 8, 0.25))
        # 12/60 / 0.40, 20/50 / 0.50, 8/80 / 0.25
        assert [group.k for group in table.groups] == pytest.approx([0.5, 0.8, 0.4])
        assert [(group.pairs, group.events, group.source) for group in table.groups] == [
            (60, 30, "own"), (50, 25, "own"), (80, 40, "own")]
        average = (60 * 0.40 + 50 * 0.50 + 80 * 0.25) / 190
        assert table.overall.k == pytest.approx(40 / 190 / average)
        assert (table.overall.pairs, table.overall.events) == (190, 40)
        assert (table.min_pairs, table.built_from) == (config.K_BY_DAYS_MIN_GROUP_PAIRS, "a test")

    @pytest.mark.parametrize("count, lost, source", [(49, 10, "all"), (50, 10, "own"),
                                                      (300, 0, "all")])
    def test_too_few_pairs_or_none_lost_uses_all_pairs(self, count, lost, source):
        table = self._table((3, 100, 20, 0.40), (10, count, lost, 0.40))
        group = table.groups[1]
        assert (group.pairs, group.source) == (count, source)
        assert group.k == (pytest.approx(0.5) if source == "own" else table.overall.k)
        # The empty group too
        assert (table.groups[2].pairs, table.groups[2].source) == (0, "all")

    def test_a_k_is_held_at_1(self):
        table = self._table((3, 60, 45, 0.40), (10, 60, 6, 0.40))
        assert (table.groups[0].k, table.groups[0].measured) == (1.0, pytest.approx(1.875))
        assert table.groups[1].k == pytest.approx(0.25)
        # The k of all pairs together is held the same way, and what was
        # measured is kept beside it as it came out
        both = self._table((3, 60, 45, 0.40)).overall
        assert (both.k, both.measured) == (1.0, pytest.approx(1.875))

    def test_no_losing_pair_measures_nothing(self):
        assert self._table((3, 400, 0, 0.40), (10, 400, 0, 0.40)) is None
        assert self._table() is None

    @pytest.mark.parametrize("gap, group", [(0, 0), (7, 0), (8, 1), (15, 1), (16, 2), (31, 2)])
    def test_the_groups_edges(self, gap, group):
        table = self._table((gap, 60, 12, 0.40))
        assert [found.pairs for found in table.groups] == [60 if place == group else 0
                                                           for place in range(3)]
        assert table.lookup(gap) == table.groups[group]


@pytest.mark.usefixtures("pre_toggle_defaults")
class TestEachDaysValues:
    """The values a day may use are measured only on pairs that counted by that day."""

    def _tables(self, counted):
        """The day-by-day values over (day it counts, pair) items."""
        return backtester._KByDaysTables(counted, _rules(), built_from="test pairs")

    @staticmethod
    def _counted(count: int, *, lost=lambda number: number % 5 == 0):
        """`count` pairs, one counting on each day from 2026-03-01."""
        first = date(2026, 3, 1)
        return [(first + timedelta(days=number),
                 _observation(first + timedelta(days=number - 1), 5 + number % 20, lost(number),
                              event=f"E{number}")) for number in range(count)]

    def test_nothing_before_100_pairs_have_counted(self):
        counted = self._counted(100)
        tables = self._tables(counted)
        hundredth = counted[-1][0]
        assert tables.first_day == hundredth
        assert tables.table_on(hundredth - timedelta(days=1)) is None
        assert tables.table_on(hundredth).overall.pairs == config.K_BY_DAYS_MIN_PAIRS
        assert self._tables(counted[:-1]).first_day is None
        assert self._tables(counted[:-1]).table_on(date(2030, 1, 1)) is None

    def test_nothing_until_one_of_them_lost(self):
        counted = self._counted(130, lost=lambda number: number == 119)
        tables = self._tables(counted)
        assert tables.first_day == counted[119][0]
        assert tables.table_on(counted[118][0]) is None
        assert tables.table_on(counted[119][0]).overall.pairs == 120
        never = self._tables(self._counted(130, lost=lambda _number: False))
        assert never.first_day is None and never.table_on(date(2030, 1, 1)) is None

    def test_a_later_result_never_changes_an_earlier_day(self):
        counted = self._counted(200)
        day = counted[149][0]
        before = self._tables(counted).table_on(day)
        turned = counted[:150] + [(when, replace(o, in_between=not o.in_between, gap_days=3))
                                  for when, o in counted[150:]]
        assert self._tables(turned).table_on(day) == before
        assert self._tables(turned).table_on(day + timedelta(days=40)) != (
            self._tables(counted).table_on(day + timedelta(days=40)))

    def test_the_order_pairs_come_in_changes_nothing(self):
        counted = self._counted(180)
        shuffled = counted[:]
        random.Random(3).shuffle(shuffled)
        day = counted[170][0]
        assert self._tables(shuffled).table_on(day) == self._tables(counted).table_on(day)

    def test_days_with_the_same_pairs_share_one_object(self):
        tables = self._tables(self._counted(120))
        last = date(2026, 3, 1) + timedelta(days=119)
        assert tables.table_on(last) is tables.table_on(last + timedelta(days=300))
        assert tables.table_on(last) is not tables.table_on(last - timedelta(days=1))
        assert tables.table_on(last).built_from == (
            f"test pairs, the 120 that counted by {last.isoformat()}")


class _Every:
    """The same K by days values on every day from `first` on, and none before it."""

    def __init__(self, table: config.KByDays, first: date = date.min) -> None:
        """Keep the values and the first day that has them."""
        self.table, self.first, self.rules = table, first, table.rules

    def table_on(self, day: date) -> config.KByDays | None:
        """The values, or None before the first day."""
        return self.table if day >= self.first else None


def _run(entries, *, tables=None, end=date(2026, 9, 1), **options):
    """One simulation of `entries` from START, at k 0.75 unless told otherwise."""
    return backtester._simulate_at_discount(entries, START, 10_000.0, end_date=end,
                                            k_by_days_tables=tables, **options)


def _same_trades(one, other) -> bool:
    """Whether two runs made the very same trades and the same curve."""
    pd.testing.assert_frame_equal(one.equity_df, other.equity_df, check_exact=True)
    return [astuple(t) for t in one.trades] == [astuple(t) for t in other.trades]


@pytest.mark.usefixtures("pre_toggle_defaults")
class TestTradingWithIt:
    """A simulation handed each day's values buys, adds to and trims at the pair's own group's k."""

    @pytest.mark.parametrize("rebalance", [False, True])
    def test_three_equal_values_trade_exactly_as_one_k(self, rebalance):
        entries = [*_season(8), *(_pair(f"LONG{n}", START + timedelta(weeks=n), 14, False,
                                        first=40, mondays=5) for n in range(4))]
        options = {"add_to_held": rebalance, "trim_to_kelly": rebalance}
        same = _run(entries, tables=_Every(make_k_by_days((0.55, 0.55, 0.55), overall=0.55)),
                    **options)
        one = _run(entries, k=0.55, **options)
        # Only what each trade records for a live-style trim of a lone leg differs
        same.trades = [replace(t, lone_gap_days=None) for t in same.trades]
        assert one.trades and _same_trades(same, one)
        assert (same.k_by_days, one.k_by_days) == (True, False)

    @pytest.mark.parametrize("across", [False, True])
    @pytest.mark.parametrize("gap, k", [(0, 0.3), (7, 0.3), (8, 0.5), (15, 0.5), (16, 0.7),
                                        (30, 0.7)])
    def test_each_pair_is_sized_at_its_own_groups_k(self, gap, k, across):
        table = make_k_by_days((0.3, 0.5, 0.7))
        point = _run([_pair("P", START, gap, False, across=across)], tables=_Every(table))
        (trade,) = point.trades
        assert (trade.interval_discount, trade.deadline_gap_days) == (k, gap)
        alone = _run([_pair("P", START, gap, False, across=across)], k=k)
        assert [t.n for t in alone.trades] == [trade.n]

    def test_a_day_without_values_buys_nothing(self):
        entries = [_pair("P", START, 5, False, first=40, mondays=4)]
        second = START + timedelta(weeks=2)
        point = _run(entries, tables=_Every(make_k_by_days(), first=second))
        assert [t.entry_date for t in point.trades] == [second]
        assert _run(entries, tables=_Every(make_k_by_days(), first=date(2030, 1, 1))).trades == []

    def test_three_values_of_1_buy_nothing(self):
        table = make_k_by_days((1.0, 1.0, 1.0), overall=1.0)
        assert _run(_season(4), tables=_Every(table)).trades == []

    def test_a_tiny_k_never_goes_over_the_size_cap(self):
        table = make_k_by_days((1e-9, 1e-9, 1e-9), overall=1e-9)
        point = _run([_pair("P", START, 5, False)], tables=_Every(table), size_cap=0.2)
        (trade,) = point.trades
        assert 0 < trade.total_cost + trade.fees <= 0.2 * 10_000.0

    @pytest.mark.parametrize("options, named", [
        ({"tier_floors": False}, "tier_floors must be True, got False"),
        ({"spread_band": (0.2, 0.8)}, "spread_band must be (0.0, 1.0), got (0.2, 0.8)"),
        ({"buy_min_days_to_close": 7}, "buy_min_days_to_close must be None, got 7")])
    def test_entries_found_under_other_rules_are_refused(self, options, named):
        with pytest.raises(ValueError, match="K by days") as caught:
            _run([], tables=_Every(make_k_by_days()), **options)
        assert named in str(caught.value)

    def test_a_model_beside_it_is_refused(self):
        # Under rules a model replay takes, so only the two sources of k clash
        model = SimpleNamespace(pin=make_model_pin())
        with pytest.raises(ValueError, match="K by days") as caught:
            _run([], tables=_Every(make_k_by_days(tier_floors=False)), tier_floors=False,
                 model=model)
        assert "model must be None" in str(caught.value)

    def test_two_sources_of_k_are_refused(self):
        class Tables:
            """Per-category k's tables, one for every day."""
            all_time = make_k_table()

            def table_on(self, _day):
                """The one table."""
                return self.all_time

        with pytest.raises(ValueError, match="K by days"):
            _run([], tables=_Every(make_k_by_days(tier_floors=False)), tier_floors=False,
                 day_tables=Tables(), series_categories={"SER": ("Politics", ())})


@pytest.mark.usefixtures("pre_toggle_defaults")
class TestALoneLegsDays:
    """The days a trim of a lone later leg reads its k at match what a live run counts."""

    def _markets(self, gap: int, *, across: bool, closed: int = 0):
        """The two markets of a pair `gap` days apart whose earlier one closed `closed` days late."""
        entry = _pair("P", START, gap, False, across=across)["entry"]
        early, late = entry["mA"], entry["mB"]
        early["close_time"] = f"{START + timedelta(days=7 + closed)}T00:00:00+00:00"
        late["close_time"] = f"{START + timedelta(days=7 + gap)}T00:00:00+00:00"
        return early, late

    @pytest.mark.parametrize("closed, days", [(0, 12), (1, 11), (-1, 13), (2, None), (-2, None)])
    def test_two_events_count_from_a_close_on_its_deadline(self, closed, days):
        early, late = self._markets(12, across=True, closed=closed)
        assert backtester._lone_gap_days(early, late, 12, False) == days

    @pytest.mark.parametrize("closed", [0, -6])
    def test_one_event_keeps_the_worded_days(self, closed):
        early, late = self._markets(12, across=False, closed=closed)
        assert backtester._lone_gap_days(early, late, 12, True) == 12

    def test_an_unreadable_wording_or_close_is_not_known(self):
        early, late = self._markets(12, across=True)
        assert backtester._lone_gap_days({**early, "title": "Will it happen?"}, late, 12,
                                         False) is None
        assert backtester._lone_gap_days({**early, "close_time": None}, late, 12, False) is None
        late.pop(backtester._SCHEDULED_CLOSE_KEY)
        assert backtester._lone_gap_days(early, {**late, "close_time": None}, 12, False) is None

    def test_the_live_rule_is_the_same_one(self):
        # Both read scanner.closed_on_its_deadline
        for closed, on_time in ((-2, False), (-1, True), (0, True), (1, True), (2, False)):
            moment = datetime(2026, 3, 10, 23, tzinfo=UTC) + timedelta(days=closed)
            assert scanner.closed_on_its_deadline(moment, date(2026, 3, 10)) is on_time
        # A time in another zone is read by its day in UTC: 8 PM five hours
        # behind UTC on March 8 is already March 9 there, a day early
        moment = datetime(2026, 3, 8, 20, tzinfo=timezone(timedelta(hours=-5)))
        assert scanner.closed_on_its_deadline(moment, date(2026, 3, 10)) is True

    def test_a_trade_records_them_only_with_k_by_days_on(self):
        entries = [_pair("P", START, 12, False, across=True)]
        (with_it,) = _run(entries, tables=_Every(make_k_by_days())).trades
        (without,) = _run(entries).trades
        # The made-up earlier market closed the day after its deadline
        assert (with_it.lone_gap_days, without.lone_gap_days) == (11, None)


@pytest.mark.usefixtures("pre_toggle_defaults")
class TestTheComparison:
    """_k_by_days_results: the two runs and the three forecasts, or why there are none."""

    def test_both_runs_start_on_the_first_day_with_values(self, caplog):
        entries = _season()
        tables = _pairs(entries).tables
        with caplog.at_level(logging.INFO):
            found = _results(entries)
        assert found.start == tables.first_day > START
        assert tuple(found.runs) == ("set", "days")
        records = backtester._entries_from(entries, found.start)
        set_run = backtester._simulate_at_discount(
            records, found.start, 10_000.0, end_date=found.end,
            **backtester._saved_replay_options(_live(), None))
        assert set_run.trades and _same_trades(found.runs["set"], set_run)
        for point in found.runs.values():
            assert min(t.entry_date for t in point.trades) >= found.start
            assert point.rank_by == config.RANK_BY_EXPECTED
        # Each trade was sized at the k of its own group on its own day
        for trade in found.runs["days"].trades:
            assert trade.interval_discount == tables.table_on(trade.entry_date).lookup(
                trade.deadline_gap_days).k
        assert {t.interval_discount for t in found.runs["set"].trades} == {0.75}
        assert f"K by days: {config.k_by_days_values_text(found.table)}" in caplog.text

    def test_the_final_values_are_never_traded_or_scored(self):
        entries = _season()
        found = _results(entries)
        assert found.table == _pairs(entries).tables.table_on(found.end)
        used = {t.interval_discount for t in found.runs["days"].trades
                if t.entry_date < found.start + timedelta(days=30)}
        assert not used & {group.k for group in found.table.groups}

    def test_the_three_scores_read_only_earlier_results(self):
        entries = _season()
        pairs, found = _pairs(entries), _results(entries)
        later = [o for day, o in pairs.observations
                 if day <= found.end and o.entry_on >= found.start]
        assert found.scored == len(later) > 0

        def brier(k_of) -> float:
            """The mean squared miss of k × mid spread at each pair's k."""
            return sum((k_of(o) * o.implied - o.in_between) ** 2 for o in later) / len(later)

        day = pairs.tables.table_on
        assert found.scores("set")[0] == pytest.approx(brier(lambda o: 0.75))
        assert found.scores("one")[0] == pytest.approx(brier(lambda o: day(o.entry_on).overall.k))
        assert found.scores("days")[0] == pytest.approx(
            brier(lambda o: day(o.entry_on).lookup(o.gap_days).k))
        assert len({found.scores(key) for key in ("set", "one", "days")}) == 3

    def test_the_counts(self):
        early = [_pair(f"X{n}", START, 5, n < 3, across=True, field="close_time")
                 for n in range(4)]
        out = [_pair("Q", START, 5, True, series="OUT")]
        listing = {"SER": ("Politics", ()), "OUT": ("Sports", ())}
        entries = [*early, *_season(), *out]
        found = _results(entries, live=_live(exclude_categories=("Sports",)), listing=listing)
        assert (found.left_out, found.left_out_lost, found.excluded) == (4, 3, 1)
        assert (found.pairs, found.lost) == (24 * 11, 24 + 12)
        # The same pairs are left out of both runs
        traded = {t.ticker_a for point in found.runs.values() for t in point.trades}
        assert not {name for name in traded if name.startswith(("X", "Q"))}

    def test_a_table_or_a_model_or_widest_gap_saved_is_set_aside(self):
        # Their fixed rules are tier floors off and any gap
        fixed = _live(**config.CATEGORY_K_FIXED_TOGGLES)
        plain = _results(_season(), live=fixed)
        table = replace(fixed, category_k=make_k_table())
        widest = replace(fixed, pair_choice=config.PAIR_CHOICE_WIDEST)
        for live in (table, widest):
            found = _results(_season(), live=live)
            assert found.table == plain.table and found.score_sums == plain.score_sums
            assert all(_same_trades(found.runs[key], plain.runs[key]) for key in plain.runs)

    def test_a_model_at_my_rules_states_the_rules_its_pairs_were_found_under(self):
        # With Model rules at "My rules" the run finds pairs by the saved band
        # and closing rule with no tier floors: the values must say those same
        # rules, and must not carry the model or its choice
        band, days = (0.25, 0.5), 3
        mine = replace(
            _live(**config.model_fixed_toggles("my_rules")), model=make_model_pin(),
            model_rules="my_rules", spread_band=band, buy_min_days_to_close=days,
            pair_choice=config.PAIR_CHOICE_EXPECTED)
        found = _results(_season(), live=mine)
        rules = found.table.rules
        assert (rules.spread_band, rules.buy_min_days_to_close, rules.tier_floors) == (
            band, days, False)
        # ... and they are the very values the same rules measure with no model
        plain = replace(mine, model=None, model_rules="all_pairs")
        assert found.table == _results(_season(), live=plain).table
        # Every pair either run bought is one those rules allow
        bought = [t for point in found.runs.values() for t in point.trades]
        assert bought
        for trade in bought:
            assert band[0] <= trade.entry_pB - trade.entry_pA <= band[1]
        # A live run could trade them under the same rules, and under no others
        replace(plain, k_by_days=found.table)
        with pytest.raises(ValueError, match="K by days was measured under other rules"):
            replace(plain, k_by_days=found.table, spread_band=(0.0, 1.0),
                    buy_min_days_to_close=None)

    @pytest.mark.parametrize("entries, end, why", [
        (lambda: _season(3), date(2026, 9, 1),
         "only 33 pairs settled long enough before 2026-09-01, and it takes 100"),
        (lambda: _season(), date(2026, 2, 20),
         "only 26 pairs settled long enough before 2026-02-20, and it takes 100"),
        (lambda: [_pair(f"P{n}", START, 5, False) for n in range(120)], date(2026, 9, 1),
         "none of the 120 pairs that settled lost, so there is no k to measure"),
        (lambda: [_pair(f"P{n}", START, 5, n < 9) for n in range(120)], date(2026, 9, 1),
         "no pair first priced on or after 2026-01-31, when the first values were known, has "
         "settled long enough to compare them on")])
    def test_nothing_is_measured_without_a_comparison(self, entries, end, why, caplog):
        with caplog.at_level(logging.INFO):
            assert _results(entries(), end=end) == why
        assert f"K by days: not measured: {why}" in caplog.text

    def test_names_too_long_to_keep_with_the_values_are_said(self, caplog):
        # The values are kept with every name the saved settings exclude, in a
        # file with a size limit: hundreds of long names pass it, and the page
        # then says so, where stopping would lose the whole backtest
        tags = tuple(f"Politics · {number:03d}{'x' * 77}" for number in range(400))
        listing = {"SER": ("Sports", ())}
        with caplog.at_level(logging.INFO):
            why = _results(_season(), live=_live(exclude_tags=tags), listing=listing)
        assert isinstance(why, str)
        assert why.startswith("the names of the categories and tags the saved live settings "
                              "exclude are too long to keep with the values (")
        assert "32768-byte limit" in why
        assert f"K by days: not measured: {why}" in caplog.text
        # Shorter names are kept with the values, which are measured as usual
        short = tuple(tag[:60] for tag in tags)
        found = _results(_season(), live=_live(exclude_tags=short), listing=listing)
        assert found.table.rules.exclude_tags == short

    def test_unreadable_settings_or_listing_are_said(self):
        assert backtester._k_by_days_results(
            None, entries=[], start_date=START, initial_balance=1.0, end_date=None,
            same_event_ladders=True, series_categories=None) == (
            "no usable live settings were saved")
        assert _results(_season(), live=_live(exclude_tags=("Soccer",))) == (
            "the saved live settings exclude categories or tags, and Kalshi's category listing "
            "could not be read")


@pytest.mark.usefixtures("pre_toggle_defaults")
class TestTheModelsPage:
    """With K by days saved, the Models tab's saved column trades and is
    scored on the values each day could have had, never on the saved ones,
    and says "not measured" for a month that begins before there were any.

    The pairs are _season's, so the first values come on 2026-04-05: April
    begins before them, June after. Every pair is scored at two hours, its
    Monday checkpoint and two days later, at asks whose mid spread is 0.40."""

    _APRIL, _JUNE = date(2026, 4, 1), date(2026, 6, 1)
    _THROUGH = date(2026, 9, 30)
    _NAME = "K by days"

    @staticmethod
    def _saved() -> config.LiveSettings:
        """Settings with K by days on, at values no day of the backtest gives, and a 5% cap.

        The small cap leaves cash in June for the pair _entries adds.
        """
        return _live(k_by_days=make_k_by_days((0.97, 0.98, 0.99), overall=0.96),
                     pair_choice=config.PAIR_CHOICE_EXPECTED, size_cap=0.05)

    def _hours(self, entries) -> list[tuple]:
        """(ticker A, ticker B, hour, paid, event, at its Monday) of each scored hour, in order."""
        found = []
        for rec in entries:
            entry = rec["entry"]
            hour = int(backtester._checkpoint_datetime(entry["entry_date"]).timestamp())
            paid = int(entry["mB"]["result"] == "no")
            found += [(entry["mA"]["ticker"], entry["mB"]["ticker"], ts, paid,
                       entry["mA"]["event_ticker"], ts == hour)
                      for ts in (hour, hour + 2 * 86_400)]
        return sorted(found)

    def _run_of(self, monkeypatch, entries, months) -> model_lab.TrainingRun:
        """A training run of Logit alone over `months`, forecasting 0.8 for every pair."""
        hours = self._hours(entries)
        monkeypatch.setattr(model_lab, "daily_forecasts", lambda _file, _kind: {
            (a, b, ts): 0.8 for a, b, ts, *_rest in hours})

        def rows(_file, _kind, start_ts, row_set):
            """The scored hours from start_ts on."""
            chosen = [h for h in hours
                      if h[2] >= start_ts and (row_set == "all" or h[5])]
            pairs = {name: place for place, name in enumerate(
                dict.fromkeys((h[0], h[1]) for h in chosen))}
            groups = {name: place for place, name in enumerate(
                dict.fromkeys(h[4] for h in chosen))}
            return model_lab.ScoredRows(
                tickers=tuple(pairs), groups=tuple(groups),
                pair=np.array([pairs[h[0], h[1]] for h in chosen], dtype=np.int64),
                ts=np.array([h[2] for h in chosen], dtype=np.int64),
                p=np.full(len(chosen), 0.8), paid=np.array([h[3] for h in chosen], dtype=np.int8),
                break_even=np.full(len(chosen), 0.62),
                group=np.array([groups[h[4]] for h in chosen], dtype=np.int64),
                asks=np.tile(np.array([0.20, 0.80, 0.60, 0.40]), (len(chosen), 1)))

        monkeypatch.setattr(model_lab, "scored_rows", rows)
        # The rules' facts of each pair: what these tests save allows every hour
        pairs = sorted({(h[0], h[1]) for h in hours})
        labels = {name: ("Economics",) * len(pairs) for name in ("category_a", "category_b")}
        labels |= {name: ("General",) * len(pairs) for name in ("tag_a", "tag_b")}
        deadline = np.full(len(pairs), date(2027, 1, 31).toordinal(), dtype=np.int64)
        monkeypatch.setattr(model_lab, "pair_facts", lambda _file: model_lab.PairFacts(
            tickers=tuple(pairs), deadline_a=deadline, deadline_b=deadline + 10,
            gap_days=np.full(len(pairs), 10, dtype=np.int64), **labels))
        pin = make_model_pin("logit")
        trained = datetime(2026, 12, 16, 9, 30, tzinfo=UTC)
        return model_lab.TrainingRun(
            entry_check={"logit": fx._entry_check(0)}, calibration={"logit": fx._calibration(0)},
            importance={"logit": fx._importance(0)},
            history={"logit": tuple((month, 0.3, 0.16, 100, 500, 60, 10, True)
                                    for month in months)},
            settle_dropped={month: dict.fromkeys(config.MODEL_OUTCOMES, 0) for month in months},
            first_month=months[0], data_through=self._THROUGH, trained_at=trained,
            final_models=(("logit", pin.file, pin.digest, trained, self._THROUGH),),
            not_trained={kind: "It was not trained." for kind in config.MODEL_KINDS
                         if kind != "logit"},
            predictions_file="predictions.sqlite", tested_months=months, out_dir=Path("."))

    def _results(self, monkeypatch, entries, saved, months=None):
        """backtester._model_results over `entries` with `saved` as the saved settings."""
        run = self._run_of(monkeypatch, entries, months or (self._APRIL, self._JUNE))
        rule = backtester._saved_rule(saved, date(2026, 12, 17), 1.0)
        results = backtester._model_results(
            run, saved=rule, entries=entries, saved_entries=entries, start_date=START,
            initial_balance=10_000.0, run_k=0.75, series_categories=None)
        assert backtester.model_results_problems(results) == []
        return results

    def _entries(self) -> list[dict]:
        """_season's pairs, and one in June whose days were not known in advance."""
        return [_pair("EARLY", date(2026, 6, 8), 5, True, across=True, field="close_time"),
                *_season()]

    def test_the_replay_reads_each_day_s_own_values(self, monkeypatch):
        entries = self._entries()
        results = self._results(monkeypatch, entries, self._saved())
        tables = _pairs(entries).tables
        view = results.views[(self._JUNE, "all")]
        assert view.columns == ("Logit", self._NAME) and view.not_measured == ()
        point = view.replays[self._NAME]
        assert point.k_by_days and point.trades
        for trade in point.trades:
            assert trade.interval_discount == tables.table_on(trade.entry_date).lookup(
                trade.deadline_gap_days).k
        # The pair K by days leaves out is the models' alone
        assert "EARLY-A" not in {t.ticker_a for t in point.trades}
        assert "EARLY-A" in {t.ticker_a for t in view.replays["Logit"].trades}

    def test_a_month_that_begins_before_the_first_values_is_not_measured(self, monkeypatch):
        entries = self._entries()
        assert self._APRIL < _pairs(entries).tables.first_day < self._JUNE
        results = self._results(monkeypatch, entries, self._saved())
        for row_set in (*config.MODEL_ROW_SETS, config.MODEL_ROW_SET_RULES):
            view = results.views[(self._APRIL, row_set)]
            assert view.not_measured == (self._NAME,)
            assert view.replays[self._NAME] is None and view.replays["Logit"].trades
            assert (view.saved_trades_set_aside, view.trades_excluded[self._NAME]) == (None, 0)
            for metric, row in view.metrics.items():
                assert row["Logit"][0] is not None, metric
                assert (row[self._NAME] == (None, None, None)) is (metric != "share_paid")
            # Every scored hour from April on, the left-out pair's too
            first = backtester._day_start_ts(self._APRIL)
            hours = [h for h in self._hours(entries) if h[2] >= first]
            assert view.rows == sum(row_set != "monday" or h[5] for h in hours) > 0

    def test_names_too_long_to_keep_with_a_day_s_values_leave_no_results(self, monkeypatch,
                                                                         caplog):
        # Saved values whose excluded names just fit their file's size limit:
        # each day's own values say more about their pairs, and no longer fit
        tags = tuple(f"Politics · {number:03d}{'x' * 55}" for number in range(400))
        values = make_k_by_days(exclude_tags=tags)
        spare = config.K_BY_DAYS_MAX_BYTES - len(config.k_by_days_text(values))
        tags = (tags[0] + "x" * spare, *tags[1:])
        values = make_k_by_days(exclude_tags=tags)
        assert len(config.k_by_days_text(values)) == config.K_BY_DAYS_MAX_BYTES
        saved = replace(self._saved(), k_by_days=values, exclude_tags=tags)
        entries = self._entries()
        run = self._run_of(monkeypatch, entries, (self._JUNE,))
        with caplog.at_level(logging.WARNING):
            assert backtester._model_results(
                run, saved=backtester._saved_rule(saved, date(2026, 12, 17), 1.0),
                entries=entries, saved_entries=entries, start_date=START,
                initial_balance=10_000.0, run_k=0.75,
                series_categories={"SER": ("Sports", ())}) is None
        assert "the saved settings (K by days) cannot be replayed" in caplog.text

    def test_the_forecast_reads_each_hour_s_own_day(self, monkeypatch):
        entries = self._entries()
        results = self._results(monkeypatch, entries, self._saved())
        tables = _pairs(entries).tables
        days = {rec["entry"]["mA"]["ticker"]: rec["entry"]["gap_days"] for rec in entries}
        first = backtester._day_start_ts(self._JUNE)
        # Every column is scored on the hours K by days has a k for
        hours = [h for h in self._hours(entries) if h[2] >= first and h[0] != "EARLY-A"]
        view = results.views[(self._JUNE, "all")]
        assert view.rows == len(hours)
        ours = [1.0 - SPREAD * tables.table_on(datetime.fromtimestamp(h[2], UTC).date()).lookup(
            days[h[0]]).k for h in hours]
        for column, p in ((self._NAME, ours), ("Logit", [0.8] * len(hours))):
            brier = sum((chance - h[3]) ** 2 for chance, h in zip(p, hours, strict=True))
            assert view.metrics["brier_score"][column][0] == pytest.approx(brier / len(hours)), column

    def test_nothing_measured_leaves_every_month_not_measured(self, monkeypatch):
        entries = _season(3)
        months = (date(2026, 1, 1),)
        results = self._results(monkeypatch, entries, self._saved(), months)
        view = results.views[(months[0], "all")]
        assert view.not_measured == (self._NAME,) and view.replays["Logit"].trades
        # Nor does the month alone have a score for them, while the price's has one
        scores = results.month_scores[months[0]].metrics["brier_score"]
        assert scores[self._NAME] == (None, None, None)
        assert scores["Logit"][0] is not None and scores["Kalshi's price"][0] is not None

    def test_the_page_says_not_measured_and_never_zero(self, monkeypatch, tmp_path):
        results = self._results(monkeypatch, self._entries(), self._saved())
        out = tmp_path / "models.html"
        assert model_page.build_model_page(results, risk_free_rates=None, out_path=out) == out
        page = out.read_text(encoding="utf-8")

        def block(start: date) -> str:
            """One From month's table and notes, every hour counted."""
            return page.split(f'<div id="view-{start}-all"', 1)[1].split('<div id="', 1)[0]

        rows = len(model_page._FORECAST_ROWS) + len(model_page._MONEY_ROWS)
        assert block(self._APRIL).count(">not measured</td>") == rows
        assert "not measured" not in block(self._JUNE)
        assert "K by days saved, each day uses the k measured only on pairs already settled" in (
            block(self._JUNE))
        assert "could not be" not in page

    def test_other_saved_settings_keep_every_hour_and_column(self, monkeypatch):
        entries = self._entries()
        view = self._results(monkeypatch, entries, _live()).views[(self._JUNE, "all")]
        first = backtester._day_start_ts(self._JUNE)
        assert view.not_measured == ()
        assert view.rows == sum(h[2] >= first for h in self._hours(entries))

    @pytest.mark.parametrize("change, problem", [
        ({"not_measured": ("Logit",)}, "neither () nor the saved settings' own column alone"),
        ({"not_measured": ()}, "is a NoneType, not a SweepPoint")])
    def test_a_broken_view_is_named(self, monkeypatch, change, problem):
        results = self._results(monkeypatch, self._entries(), self._saved())
        for row_set in (*config.MODEL_ROW_SETS, config.MODEL_ROW_SET_RULES):
            for name, value in change.items():
                setattr(results.views[(self._APRIL, row_set)], name, value)
        assert any(problem in line for line in backtester.model_results_problems(results))
