"""
File: test_model_weight_test.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests scripts/model_weight_test.py, which tests whether the models
    forecast better when their training rows do not all count the same. It
    checks each rule on a few made-up hours worked out by hand (which pairs
    are bought, how the choices are compared, who wins, the cash replay),
    checks that the script buys the pairs a backtest buys on the same small
    markets, and runs the whole test once on the made-up pair database of
    tests/model_lab_fixture.py.

Dependencies:
    The script, loaded from its path (scripts/ is not a package);
    kalshi_betting's config, model_lab, pair_db and pair_features;
    tests/model_lab_fixture.py; tests/test_model_lab.py's small training
    settings; and tests/test_backtester.py's made-up markets. No request to
    Kalshi.

Notes:
    The whole test is run in this process, one month at a time. Training
    several months at once needs fresh processes, which would not see the
    small settings patched here.
"""

import csv
import hashlib
import importlib.util
import json
import math
import pathlib
import shutil
import sqlite3
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest

from kalshi_betting import backtester, config, model_lab, pair_db, pair_features

from . import test_backtester as backtests
from .model_lab_fixture import DATA_THROUGH, write_model_lab_fixture
from .test_model_lab import _SMALL

_SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "model_weight_test.py"
_spec = importlib.util.spec_from_file_location("model_weight_test", _SCRIPT)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

# Midnight UTC on 1 June 2026, which the made-up hours below are counted from
_START = int(datetime(2026, 6, 1, tzinfo=UTC).timestamp())
_HOUR = 3_600


# Settings that refuse nothing: any gap, no closing limit, nothing excluded
# (K by days also needs the "Highest expected return" pair choice)
_OPEN = config.LiveSettings(tier_floors=False, spread_band=(0.0, 1.0), interval_discount=0.5,
                            size_cap=0.20, pair_choice=config.PAIR_CHOICE_EXPECTED)


def _rows(*hours: tuple, **columns) -> script.Rows:
    """
    Build a few hours at which a pair could be bought.

    Args:
        *hours (tuple): One (pair, event, hour, hour its result is known,
            paid) each, hours counted from _START.
        **columns: Any price column (a number for every row, or one each) in
            place of a 40-cent gap, a cost of 60 cents, a 2-cent fee and 10
            days to go.

    Returns:
        script.Rows: The hours, break_even being cost plus fee.
    """
    pair, event, ts, known, paid = (np.array(values, dtype=np.int64)
                                    for values in zip(*hours, strict=True))

    def column(name: str, usual: float) -> np.ndarray:
        """One price column, the usual number in every row unless given."""
        return np.broadcast_to(np.asarray(columns.get(name, usual), dtype=np.float64),
                               pair.shape).copy()

    cost, fee = column("cost", 0.60), column("fee", 0.02)
    return script.Rows(pair=pair, ts=_START + ts * _HOUR, event=event, gap=column("gap", 0.40),
                       mid=column("mid", 0.38), cost=cost, fee=fee, break_even=cost + fee,
                       days=column("days", 10).astype(np.int64), paid=paid.astype(np.int8),
                       known_ts=_START + known * _HOUR)


def _pick(rows: script.Rows, chance, allowed=None) -> list[int]:
    """The rows the script buys at these chances, every row allowed unless said."""
    allowed = np.ones(len(rows.pair), dtype=bool) if allowed is None else np.array(allowed)
    return script.pick_purchases(rows, np.array(chance, dtype=np.float64), allowed).tolist()


# ── Before anything runs ──────────────────────────────────────────────────────

def test_it_refuses_the_code_of_another_folder(monkeypatch, tmp_path):
    script.refuse_other_code()
    monkeypatch.setattr(script.kalshi_betting, "__file__",
                        str(tmp_path / "kalshi_betting" / "__init__.py"))
    with pytest.raises(script.WeightTestError, match="not from"):
        script.refuse_other_code()


def test_the_choices_are_the_training_s_own():
    assert tuple(script.LABELS) == config.MODEL_ROW_WEIGHT_CHOICES
    assert {script.TODAY, *script.CONTENDERS, *script.REPORTED} == set(script.LABELS)
    assert script.DECIDER in config.MODEL_KINDS


def test_only_the_deciding_model_has_more_than_one_seed():
    many = {(kind, choice) for kind in config.MODEL_KINDS for choice in script.LABELS
            if len(script.seeds_of(kind, choice)) == script.SEED_COUNT == 5}
    assert many == {("random_forest", choice) for choice in
                    ("hour", "pair_planned", "pair_capped", "pair_leaf")}
    assert all(len(script.seeds_of(kind, choice)) == 1 for kind in config.MODEL_KINDS
               for choice in script.LABELS if (kind, choice) not in many)


def test_run_hours_are_the_scheduler_s_each_once():
    hours = script.run_hours(date(2026, 6, 1), date(2026, 6, 1))
    pacific = [datetime.fromtimestamp(ts, config.SCHEDULER_RUN_TIMES.zone()) for ts in hours]
    assert [(moment.hour, moment.minute) for moment in pacific] == [(h, 0) for h in range(1, 24)]
    # The clocks go forward on 8 March: 2 AM and 3 AM are one moment that day
    spring = script.run_hours(date(2026, 3, 8), date(2026, 3, 8))
    assert len(spring) == len(set(spring.tolist())) == 22
    # ... and back on 1 November, when 1 AM comes twice and a run starts at the first
    assert len(script.run_hours(date(2026, 11, 1), date(2026, 11, 1))) == 23


def test_the_settings_are_read_without_their_model(tmp_path):
    from .conftest import make_model_pin
    path = tmp_path / "mine.json"
    with pytest.raises(script.WeightTestError, match="no saved live settings"):
        script.read_settings(path)
    pinned = replace(config.live_settings(), model=make_model_pin(), size_cap=0.15,
                     exclude_tags=("Sports · Basketball",),
                     **config.MODEL_FIXED_TOGGLES)
    config.LIVE_DEFAULTS_FILE = path
    config.save_live_defaults(pinned, source="")
    before = path.read_bytes()
    saved = script.read_settings(path)
    assert saved.model is None and saved == replace(pinned, model=None)
    record = script.settings_record(saved)
    assert json.loads(json.dumps(record)) == record
    assert (record["size_cap"], record["excluded_tags"], record["k_in_use"]) == (
        0.15, ["Sports · Basketball"], "one k")
    assert path.read_bytes() == before


# ── Which hours the rules allow ───────────────────────────────────────────────

class _Facts:
    """The few facts of a pair database the rules read: three pairs of six contracts."""

    ticker_a, ticker_b = ("A1", "A2", "A3"), ("B1", "B2", "B3")
    pair_id = np.array([1, 2, 3])
    deadline_a = np.array([date(2026, 6, 10).toordinal()] * 3)
    deadline_b = np.array([date(2026, 6, 20).toordinal()] * 3)


class _Contracts:
    """A stand-in for the database that answers with the contracts' labels."""

    def __init__(self, **labels) -> None:
        """
        Args:
            **labels: Contract -> (category, tags), Politics with no tag when not named.
        """
        self.labels = {ticker: labels.get(ticker, ("Politics", []))
                       for ticker in _Facts.ticker_a + _Facts.ticker_b}

    def execute(self, sql: str) -> list[tuple]:
        """The contracts' names, categories and tags, as the table holds them."""
        assert "FROM contracts" in sql
        return [(ticker, category, json.dumps(tags))
                for ticker, (category, tags) in self.labels.items()]


def test_either_contract_s_category_or_first_tag_leaves_a_pair_out():
    conn = _Contracts(A1=("Sports", ["Soccer"]), A2=("Politics", ["Congress"]),
                      B2=("Crypto", ["BTC", "Pre-Market"]), B3=(None, []))
    kept, categories = script.kept_pairs(conn, _Facts, _OPEN)
    # With nothing excluded even a contract with no category may be bought
    assert kept.tolist() == [True, True, True] and categories == ["Sports", "Politics", "Politics"]
    # A contract with no category cannot be shown to be allowed
    for changes, wanted in (({"exclude_categories": ("sports",)}, [False, True, False]),
                            ({"exclude_tags": ("BTC",)}, [True, False, False]),
                            ({"exclude_tags": ("Pre-Market",)}, [True, True, False]),
                            ({"exclude_tags": ("General",)}, [False, True, False]),
                            ({"exclude_tags": ("Sports · BTC",)}, [True, True, False])):
        kept, _ = script.kept_pairs(conn, _Facts, replace(_OPEN, **changes))
        assert kept.tolist() == wanted, changes


def test_the_rules_need_a_gap_and_time_before_the_close():
    # Pair 0 is quoted at three gaps on 1 June; pair 1 two days before its
    # first contract's deadline day starts; pair 2 is excluded
    rows = _rows((0, 0, 0, 500, 1), (0, 0, 1, 500, 1), (0, 0, 2, 500, 1), (1, 1, 168, 500, 1),
                 (2, 2, 0, 500, 1), gap=(0.0, 0.05, 1.0, 0.40, 0.40))
    kept, gaps = np.array([True, True, False]), np.array([10, 10, 10])
    saved = replace(_OPEN, spread_band=(0.10, 0.90), buy_min_days_to_close=3)
    wide = script.model_rules(saved)
    # Model mode: any gap above zero, no closing limit
    assert (wide.spread_band, wide.buy_min_days_to_close) == ((0.0, 1.0), None)
    assert script.rules_allow(rows, _Facts, gaps, kept, wide).tolist() == [
        False, True, True, True, False]
    assert script.rules_allow(rows, _Facts, gaps, kept, saved).tolist() == [
        False, False, False, False, False]
    # With no closing limit the saved gap limits alone leave pair 1 in
    assert script.rules_allow(rows, _Facts, gaps, kept, replace(
        saved, buy_min_days_to_close=None)).tolist() == [False, False, False, True, False]


def test_model_rules_keep_the_exclusions_and_drop_k_by_days():
    from .conftest import make_k_by_days
    saved = replace(_OPEN, exclude_categories=("Sports",), tier_floors=True,
                    k_by_days=make_k_by_days(exclude_categories=("Sports",)))
    wide = script.model_rules(saved)
    assert wide.exclude_categories == ("Sports",) and wide.k_by_days is None
    assert (wide.tier_floors, wide.spread_band) == (False, (0.0, 1.0))


def test_each_hour_s_own_k_gives_its_chance():
    from .conftest import make_k_by_days
    rows = _rows((0, 0, 0, 500, 1), (1, 1, 0, 500, 1), (2, 2, 0, 500, 1), mid=(0.2, 0.3, 0.4))
    gaps = np.array([5, 5, 31])
    names = ["Politics", None, "Politics"]
    assert script.k_chances(rows, gaps, names, _OPEN) == pytest.approx([0.9, 0.85, 0.8])
    # K by days has no k for a pair 31 days apart, so that one is never bought
    table = make_k_by_days()
    saved = replace(_OPEN, k_by_days=table, tier_floors=True)
    told = script.k_chances(rows, gaps, names, saved)
    k = table.lookup(5).k
    assert told[:2] == pytest.approx([1 - k * 0.2, 1 - k * 0.3]) and math.isnan(told[2])
    assert _pick(rows, told) == [0, 1]


# ── Picking the purchases ─────────────────────────────────────────────────────

def test_an_event_buys_its_highest_expected_monthly_return():
    # Three pairs of one event at one hour: the second is likelier to pay, the
    # third pays out much sooner
    rows = _rows((0, 0, 0, 90, 1), (1, 0, 0, 90, 1), (2, 0, 0, 90, 1), days=(10, 10, 3))
    chance = np.array([0.70, 0.80, 0.70])
    scores = [script.monthly_return(rows, chance, at) for at in range(3)]
    assert scores == [config.expected_monthly_return(p, 0.60, 0.02, days)
                      for p, days in ((0.70, 10), (0.80, 10), (0.70, 3))]
    assert scores.index(max(scores)) == 2
    assert _pick(rows, chance) == [2]


def test_an_exact_tie_goes_to_the_widest_gap_then_the_first_names():
    rows = _rows((3, 0, 0, 90, 1), (2, 0, 0, 90, 1), (1, 0, 0, 90, 1), gap=(0.40, 0.41, 0.41))
    assert _pick(rows, [0.8, 0.8, 0.8]) == [2]
    assert _pick(rows, [0.8, 0.8, 0.8], [True, True, False]) == [1]


def test_only_a_chance_above_the_price_with_fees_buys():
    rows = _rows(*((pair, pair, 0, 90, 1) for pair in range(4)))
    # The third is above the contracts' cost alone; the last has no forecast
    assert _pick(rows, [0.63, 0.62, 0.61, math.nan]) == [0]
    assert _pick(rows, [0.63] * 4, [False, True, False, True]) == [1, 3]


def test_an_event_is_held_until_its_result_is_known():
    # One event's pair is quoted every hour; its result is known at hour 3.
    # Another event is not blocked by it
    rows = _rows((0, 0, 0, 3, 1), (0, 0, 1, 3, 1), (1, 0, 2, 9, 0), (1, 0, 3, 9, 0),
                 (1, 0, 4, 9, 0), (2, 1, 1, 9, 1))
    assert _pick(rows, [0.7] * 6) == [0, 5, 3]
    # The order the hours are handed over in changes nothing
    mixed = script.Rows(**{name: values[::-1] for name, values in vars(rows).items()})
    assert [5 - at for at in _pick(mixed, [0.7] * 6)] == [0, 5, 3]


def test_the_pick_never_looks_at_the_result():
    rows = _rows(*((pair, pair % 3, hour, 40, pair % 2) for pair in range(6)
                   for hour in range(pair, 20)))
    chance = np.random.default_rng(1).uniform(0.5, 0.9, len(rows.pair))
    assert _pick(rows, chance) == _pick(replace(rows, paid=1 - rows.paid), chance)


@pytest.mark.usefixtures("pre_toggle_defaults")
@pytest.mark.parametrize("seed", range(12))
def test_it_buys_the_backtest_s_pairs_for_the_same_scores(monkeypatch, seed):
    """On small markets that close at 23:00 UTC on their stated deadlines the
    script and a backtest ranking by expected return score the same pairs with
    the same numbers, and buy the same pair on every event, best first."""
    case = backtests.TestLivePicksWhatTheBacktestPicks()
    monday = backtests._LADDER_M1
    rungs = {rung.name: rung for rung in case._random_rungs(seed)}
    seen = {"backtest": set(), "script": set()}
    real = config.expected_monthly_return
    for side, module in (("backtest", backtester), ("script", config)):
        def spy(*args, side=side):
            """The real score, noted with the numbers it was worked out from."""
            seen[side].add((*(round(arg, 9) for arg in args), round(real(*args), 9)))
            return real(*args)

        monkeypatch.setattr(module, "expected_monthly_return", spy)
    bought = case._backtest({monday: list(rungs.values())})[monday]
    seen["script"].clear()
    # The backtest's own pairs, laid out as the script's hours
    listed = [{"ticker": rung.name, "event_ticker": rung.event, "subtitle": "",
               "title": case._title(rung), "result": "no",
               "close_time": f"{rung.closes}T23:00:00+00:00",
               "settlement_ts": f"{rung.closes}T23:00:00+00:00"} for rung in rungs.values()]
    pairs = sorted((a["ticker"], b["ticker"]) for a, b, *_ in backtester._extract_pairs(
        backtester._group_by_normalized_title(listed)))
    legs = [(rungs[a], rungs[b]) for a, b in pairs]
    events = sorted({rung.event for rung in rungs.values()})
    ts = backtests._ck(monday)
    cost = np.array([a.yes_ask + b.no_ask for a, b in legs])
    # The bot's own fee and mid-price gap for each pair
    fee = np.array([config.fee_per_pair_approx(a.yes_ask, b.no_ask, multiplier_a=1.0,
                                               multiplier_b=1.0) for a, b in legs])
    mid = np.array([config.time_series_mid_spread(a.yes_ask, a.no_ask, b.yes_ask, b.no_ask)
                    for a, b in legs])
    # As load_forecasts counts them: whole days to the end of B's stated deadline
    days = [(pair_features.deadline_end_ts(b.closes) - ts) // 86_400 for _, b in legs]
    rows = script.Rows(
        pair=np.arange(len(legs)), ts=np.full(len(legs), ts),
        event=np.array([events.index(a.event) for a, _ in legs]),
        gap=np.array([b.yes_ask - a.yes_ask for a, b in legs]), mid=mid, cost=cost, fee=fee,
        break_even=cost + fee, days=np.maximum(1, days), paid=np.ones(len(legs), dtype=np.int8),
        known_ts=np.full(len(legs), ts + 90 * 86_400))
    chance = np.array([config.time_series_profit_prob(gap, 0.75) for gap in mid])
    picked = [pairs[rows.pair[at]] for at in _pick(rows, chance, rows.gap > config.PRICE_EPSILON)]
    assert picked == bought != []
    assert seen["script"] == seen["backtest"] != set()


# ── Scoring ───────────────────────────────────────────────────────────────────

def _test(rows: script.Rows, chances: dict, bought: dict | None = None) -> script.Test:
    """
    A test on these hours where every model is a random forest with one seed's forecasts.

    Args:
        rows (script.Rows): The hours.
        chances (dict): Choice -> its chance at each hour; today's for any
            choice not named. Every seed has the same.
        bought (dict | None): Choice -> the rows it bought; every row for
            any choice not named.

    Returns:
        script.Test: The test.
    """
    every, bought = np.arange(len(rows.pair)), bought or {}
    runs = [(kind, choice, number) for kind in config.MODEL_KINDS for choice in script.LABELS
            for number in script.seeds_of(kind, choice)]
    return script.Test(
        rows=rows, events=script.Events(rows, np.ones(len(rows.pair), dtype=bool)),
        chances={run: np.array(chances.get(run[1], chances["hour"]), dtype=float) for run in runs},
        bought={run: np.array(bought.get(run[1], every)) for run in runs},
        k_bought={script.K_WIDE: every, script.K_SAVED: every[:0]})


def test_the_main_score_gives_each_side_s_purchases_equal_say():
    # Today bought three rows, the other choice one: each set counts half
    rows = _rows((0, 0, 0, 1, 1), (1, 1, 0, 1, 1), (2, 2, 0, 1, 0), (3, 3, 0, 1, 1))
    test = _test(rows, {"hour": [0.5] * 4, "pair_planned": [0.8, 0.8, 0.8, 0.9]},
                 {"hour": [0, 1, 2], "pair_planned": [3]})
    value, drawn = test.score("random_forest", "hour", "pair_planned")
    on_todays = np.mean([math.log(0.8 / 0.5), math.log(0.8 / 0.5), math.log(0.2 / 0.5)])
    assert value == pytest.approx((on_todays + math.log(0.9 / 0.5)) / 2)
    assert len(drawn) == script.DRAWS == 2_000
    # Swapped round, the score is the same with the other sign
    assert test.score("random_forest", "pair_planned", "hour")[0] == pytest.approx(-value)


def test_a_draw_takes_whole_events_and_every_score_the_same_ones():
    # Two purchases on event 0 and one on event 1: a draw's average must
    # weigh event 0's two together
    rows = _rows((0, 0, 0, 1, 1), (1, 0, 0, 1, 1), (2, 1, 0, 1, 1))
    events = script.Events(rows, np.ones(3, dtype=bool))
    assert events.counts.shape == (2_000, 2) and set(events.counts.sum(axis=1)) == {2.0}
    value, drawn = events.mean(np.arange(3), np.array([1.0, 1.0, 4.0]))
    assert value == pytest.approx(2.0)
    # Event 0 twice gives 1, each event once 2, event 1 twice 4
    assert {round(float(one), 9) for one in drawn} == {1.0, 2.0, 4.0}
    again = script.Events(rows, np.ones(3, dtype=bool))
    assert np.array_equal(events.counts, again.counts)


def test_ranges_judged_together_are_wider_than_one_alone():
    rng = np.random.default_rng(3)
    scores = [(0.3, 0.3 + 0.1 * rng.standard_normal(2_000)),
              (0.02, 0.02 + 0.2 * rng.standard_normal(2_000)),
              (-0.9, -0.9 + 0.3 * rng.standard_normal(2_000))]
    told = script.joint_ranges(scores)
    errors = [np.std(drawn, ddof=1) for _, drawn in scores]
    far = np.max([abs(drawn - value) / error
                  for (value, drawn), error in zip(scores, errors, strict=True)], axis=0)
    reach = np.quantile(far, 0.90)
    for one, (value, _), error in zip(told, scores, errors, strict=True):
        assert (one.low, one.high) == pytest.approx((value - reach * error,
                                                     value + reach * error))
        assert one.p == np.mean(far >= abs(value) / error)
    alone = script.joint_ranges(scores[:1])[0]
    # Three independent scores: about 2.1 standard errors each, not 1.6
    assert alone.high - alone.low < told[0].high - told[0].low
    assert reach == pytest.approx(2.11, abs=0.1)
    assert [one.better for one in told] == [True, False, False]
    assert [one.worse for one in told] == [False, False, True]


def test_a_score_that_cannot_be_judged_has_no_range():
    steady, moving = (0.5, np.full(2_000, 0.5)), (0.5, np.linspace(0, 1, 2_000))
    empty = (math.nan, np.full(2_000, math.nan))
    flat, live, none = script.joint_ranges([steady, moving, empty])
    assert (flat.low, flat.better, none.low, none.worse) == (None, False, None, False)
    assert live.low is not None
    assert script.joint_ranges([empty])[0].low is None and script.plain_range(empty).low is None


def test_profit_is_what_each_dollar_earned_after_fees():
    rows = _rows((0, 0, 0, 1, 1), (1, 1, 0, 1, 0), cost=(0.48, 0.78))
    test = _test(rows, {"hour": [0.9, 0.9]})
    value, _ = test.profit("random_forest", "hour")
    assert value == pytest.approx(((1 / 0.50 - 1) + (0 - 1)) / 2)
    assert test.profit_gain("random_forest", "hour", "pair_planned")[0] == 0


def _scores(purchases: int = 150, **choices) -> script.Scores:
    """
    A random forest's scores with chosen answers.

    Args:
        purchases (int): Every seed's purchases.
        **choices: Choice -> (its score's range, its profit's range), each a
            (low, high) pair; not clear either way when not named.

    Returns:
        script.Scores: The scores.
    """
    def told(at: int) -> dict[str, script.Range]:
        """Each choice's range, from one place of its pair."""
        return {choice: script.Range(sum(choices.get(choice, ((-1, 1), (-1, 1)))[at]) / 2,
                                     *choices.get(choice, ((-1, 1), (-1, 1)))[at], 0.5)
                for choice in script.CONTENDERS}

    return script.Scores(gains=told(0), profits={}, profit_gains=told(1), seeds={
        choice: [{"purchases": purchases}] * 5 for choice in ("hour", *script.CONTENDERS)})


def _judged(monkeypatch, scores: script.Scores, **better: float) -> script.Verdict:
    """The verdict when the choices that passed are apart by these amounts, each range 0.1 wide."""
    level = {choice: better.get(choice, 0.0) for choice in script.CONTENDERS}

    class _Fake:
        """A test whose choices' scores are apart by fixed amounts."""

        @staticmethod
        def score(kind: str, base: str, choice: str) -> tuple[float, float]:
            """How much better choice is than base."""
            return level[choice] - level[base], 0.05

    monkeypatch.setattr(script, "joint_ranges", lambda scores: [
        script.Range(value, value - half, value + half, 0.1) for value, half in scores])
    return script.pick_winner(_Fake(), scores)


def test_nothing_wins_unless_its_whole_range_is_better(monkeypatch):
    assert _judged(monkeypatch, _scores()).winner is None
    assert _judged(monkeypatch, _scores(pair_leaf=((-0.001, 1), (0, 1)))).winner is None
    told = _judged(monkeypatch, _scores(pair_leaf=((0.001, 1), (-1, 1)),
                                        pair_capped=((-1, -0.1), (-1, 1))))
    assert told.winner == "pair_leaf" and told.between == {}
    assert told.reasons == {"pair_planned": "not clearly better than today",
                            "pair_leaf": "passed: clearly better than today",
                            "pair_capped": "clearly worse than today"}


def test_clearly_less_profit_or_too_few_purchases_cannot_win(monkeypatch):
    better = ((0.1, 0.3), (-0.2, -0.01))
    told = _judged(monkeypatch, _scores(pair_planned=better))
    assert told.winner is None and "less profit" in told.reasons["pair_planned"]
    good = _scores(purchases=100, pair_planned=((0.1, 0.3), (0, 1)))
    assert _judged(monkeypatch, good).winner == "pair_planned"
    # One seed of either side with 99 purchases is enough to rule it out
    for side in ("hour", "pair_planned"):
        seeds = {**good.seeds, side: [{"purchases": 150}] * 4 + [{"purchases": 99}]}
        told = _judged(monkeypatch, replace(good, seeds=seeds))
        assert told.winner is None and "only 99" in told.reasons["pair_planned"]


def test_among_several_the_simplest_wins_unless_one_beats_them_all(monkeypatch):
    passes = ((0.1, 0.3), (0, 1))
    every = _scores(pair_planned=passes, pair_leaf=passes, pair_capped=passes)
    assert script.CONTENDERS == ("pair_planned", "pair_leaf", "pair_capped")
    assert _judged(monkeypatch, every).winner == "pair_planned"
    # Better than both others by more than the ranges' width
    told = _judged(monkeypatch, every, pair_capped=0.2, pair_leaf=0.1)
    assert told.winner == "pair_capped" and len(told.between) == 6
    assert told.between[("pair_capped", "pair_leaf")].low == pytest.approx(0.05)
    assert told.between[("pair_leaf", "pair_capped")].high == pytest.approx(-0.05)
    # Better than one of them only
    assert _judged(monkeypatch, every, pair_capped=0.2, pair_leaf=0.18).winner == "pair_planned"
    assert _judged(monkeypatch, _scores(pair_leaf=passes, pair_capped=passes)
                   ).winner == "pair_leaf"


def test_the_k_check_scores_every_choice_on_the_same_purchases():
    rows = _rows((0, 0, 0, 1, 1), (1, 1, 0, 1, 0), (2, 2, 0, 1, 1))
    test = _test(rows, {"hour": [0.5] * 3, "pair_leaf": [0.8] * 3},
                 {"hour": [0], "pair_leaf": [1]})
    told = script.score_k(test)
    wide = told[script.K_WIDE]
    assert wide["purchases"] == 3 and wide["share_paid"] == pytest.approx(2 / 3)
    assert wide["gains"]["pair_leaf"].value == pytest.approx(
        (2 * math.log(0.8 / 0.5) + math.log(0.2 / 0.5)) / 3)
    assert wide["gains"]["pair_planned"].value == 0
    # A k that buys nothing is reported as nothing, not as a failure
    assert told[script.K_SAVED]["purchases"] == 0
    assert script.as_plain(told)[script.K_SAVED]["profit"]["value"] is None


def test_the_first_hour_s_purchases_can_be_left_out():
    rows = _rows((0, 0, 0, 1, 1), (1, 1, 0, 1, 1), (2, 2, 5, 9, 1))
    later = _test(rows, {"hour": [0.9] * 3}).without(_START)
    assert all(places.tolist() == [2] for places in later.bought.values())
    assert later.k_bought[script.K_WIDE].tolist() == [2]


# ── The cash replay ───────────────────────────────────────────────────────────

def test_the_replay_follows_the_cash():
    # Each contract pair costs 62 cents with fees. At a chance of 0.81 Kelly's
    # share is (0.81 - 0.62) / 0.38 = 50%, so a 10% cap decides; at 0.6276, 2%
    rows = _rows((0, 0, 0, 5, 1), (1, 1, 1, 9, 0), (2, 2, 5, 9, 1))
    chance = np.array([0.81, 0.81, 0.6276])
    first = math.floor(1_000 / 0.62)
    # The first is open when the second is bought, and counts at its cost
    second = math.floor(1_000 / 0.62)
    account = 10_000 + first * (1 - 0.62)
    # The first has paid by hour 5; the second is still open at its cost
    third = math.floor(account * 0.02 / 0.62)
    end = account - second * 0.62 + third * (1 - 0.62)
    assert script.replay(rows, chance, np.arange(3), 0.10) == pytest.approx(end)


def test_the_replay_never_spends_more_than_the_cash():
    rows = _rows(*((pair, pair, 0, 5, 0) for pair in range(4)))
    # Four purchases that would each take half the account: the money runs out
    left = script.replay(rows, np.full(4, 0.99), np.arange(4), 0.5)
    assert 0 <= left < 0.62


# ── The whole test, on the made-up database ───────────────────────────────────

@pytest.fixture(scope="module")
def whole_run(tmp_path_factory) -> dict:
    """
    Run the whole test once, on March and April 2026 of the made-up database.

    Returns:
        dict: "folder" (what it wrote), "source" and "settings" (the two
            files it read), "before" (their bytes' SHA-256 beforehand),
            "code" (its exit code) and "home" (the folder above them all).
    """
    home = tmp_path_factory.mktemp("weights")
    with pytest.MonkeyPatch.context() as patcher:
        for name, value in _SMALL.items():
            patcher.setattr(config, name, value)
        patcher.setattr(config, "LIVE_DEFAULTS_FILE", home / "live_defaults.json")
        patcher.setattr(config, "MODEL_WEIGHT_TEST_DIR", home / "test")
        patcher.setattr(script, "LAST_MONTH", date(2026, 4, 1))
        config.save_live_defaults(replace(
            config.live_settings(), size_cap=0.35, exclude_categories=("Economics",)), source="")
        source = write_model_lab_fixture(home / "source.sqlite")
        files = {"source": source, "settings": home / "live_defaults.json"}
        before = {name: hashlib.sha256(path.read_bytes()).hexdigest()
                  for name, path in files.items()}
        code = script.main(["--db", str(source), "--settings", str(files["settings"]),
                            "--workers", "1"])
    return {**files, "folder": home / "test", "before": before, "code": code, "home": home}


@pytest.fixture
def small_run(whole_run, monkeypatch) -> dict:
    """whole_run, with the small settings and its folder patched in for one test."""
    for name, value in _SMALL.items():
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(config, "MODEL_WEIGHT_TEST_DIR", whole_run["folder"])
    monkeypatch.setattr(script, "LAST_MONTH", date(2026, 4, 1))
    return whole_run


def _purchases(folder: pathlib.Path) -> list[dict]:
    """The purchase table's rows, numbers as numbers."""
    with open(folder / script.PURCHASES_NAME, encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    numbers = ("seed", "ts", "gap", "cost", "fee", "break_even", "days", "known_ts", "paid")
    return [{**row, **{name: float(row[name]) for name in numbers}} for row in rows]


def test_it_finishes_and_writes_only_to_its_own_folder(whole_run):
    folder = whole_run["folder"]
    assert whole_run["code"] == 0
    assert {path.name for path in folder.iterdir()} == {
        "pair_data.sqlite", "forecasts", "purchases.csv", "events.csv", "scores.json",
        "report.md", "settings.json", "test.log"}
    assert {path.name for path in (folder / "forecasts").iterdir()} == {
        "2026-03.npz", "2026-04.npz"}
    assert {path.name for path in whole_run["home"].iterdir()} == {
        "source.sqlite", "live_defaults.json", "test"}
    for name, digest in whole_run["before"].items():
        assert hashlib.sha256(whole_run[name].read_bytes()).hexdigest() == digest
    facts = json.loads((folder / "scores.json").read_text())["facts"]
    assert facts["Database SHA-256"] == whole_run["before"]["source"]
    assert facts["Last day of data"] == DATA_THROUGH.isoformat()


def test_the_log_shows_what_each_month_learned_from_before_any_score(whole_run):
    log = (whole_run["folder"] / "test.log").read_text(encoding="utf-8")
    training, scoring = log.split("Picking the purchases")
    assert "Scoring" in scoring
    for month in ("2026-03", "2026-04"):
        for label in script.LABELS.values():
            [line] = [line for line in training.splitlines() if f"{month}  {label}: " in line]
            assert "rows learned from" in line and "leaf size" in line
            assert "no c" in line if label == "A. Today" else " c" in line
        assert f"{month}  " in training and "more than 1.5 votes" in training


def test_the_report_says_where_it_starts_and_names_no_setting(whole_run):
    folder = whole_run["folder"]
    report = (folder / "report.md").read_text(encoding="utf-8")
    assert report.startswith("# Which training rows should count more?\n\n**No version beat")
    assert "January 2026 had too few settled events to learn from, so the test starts in " \
           "March 2026." in report
    for private in ("Economics", "size cap", "size_cap", "gap_limits", "excluded"):
        assert private not in report
        assert private not in (folder / "scores.json").read_text(encoding="utf-8")
        assert private not in (folder / "test.log").read_text(encoding="utf-8")
    assert json.loads((folder / "settings.json").read_text())["size_cap"] == 0.35


def test_every_purchase_follows_the_rules(whole_run):
    rows = _purchases(whole_run["folder"])
    models = [row for row in rows if row["picked_by"] in script.LABELS]
    assert {row["model"] for row in models} == set(config.MODEL_KINDS)
    runs = defaultdict(list)
    for row in models:
        # The chance it was picked at beats the price with fees, held to the bounds
        chance = float(row[f"p_{row['picked_by']}"])
        assert 0.001 <= chance <= 0.999 and chance > row["break_even"] and row["gap"] > 0
        assert float(row["monthly_return"]) == config.expected_monthly_return(
            chance, row["cost"], row["fee"], int(row["days"]))
        # The excluded category's events are never bought
        assert "ECON" not in row["contract_a"] and "ECON" not in row["contract_b"]
        runs[(row["model"], row["picked_by"], row["seed"])].append(row)
    for bought in runs.values():
        free = {}
        for row in bought:
            assert row["ts"] >= free.get(row["event"], 0)
            free[row["event"]] = row["known_ts"]
    hours = set(script.run_hours(date(2026, 2, 27), date(2026, 5, 1)).tolist())
    assert {row["ts"] for row in rows} <= hours


def test_the_scores_can_be_worked_out_again_from_the_purchase_table(whole_run):
    """The main score, its range and its p-value, from the two saved tables alone."""
    folder = whole_run["folder"]
    rows = [row for row in _purchases(folder) if row["model"] == "random_forest"]
    with open(folder / "events.csv", encoding="utf-8", newline="") as handle:
        place = {row["event"]: int(row["place"]) for row in csv.DictReader(handle)}
    size = len(place)
    times = np.random.default_rng(config.MODEL_SEED).multinomial(size, [1 / size] * size, 2_000)

    def loss(row: dict, choice: str) -> float:
        """A choice's log loss on one purchase."""
        chance = float(row[f"p_{choice}"])
        return -math.log(chance if row["paid"] else 1 - chance)

    scores, drawn = {}, {}
    for choice in script.CONTENDERS:
        values, moved = [], []
        for seed in range(1, 6):
            for side in ("hour", choice):
                bought = [row for row in rows if (row["picked_by"], row["seed"]) == (side, seed)]
                gains = np.array([loss(row, "hour") - loss(row, choice) for row in bought])
                weights = times[:, [place[row["event"]] for row in bought]]
                values.append(gains.mean())
                moved.append(weights @ gains / weights.sum(axis=1))
        scores[choice], drawn[choice] = np.mean(values), np.mean(moved, axis=0)
    errors = {choice: drawn[choice].std(ddof=1) for choice in scores}
    far = np.max([abs(drawn[choice] - scores[choice]) / errors[choice] for choice in scores],
                 axis=0)
    reach = np.quantile(far, 0.9)
    told = json.loads((folder / "scores.json").read_text())["scores"]["random_forest"]["gains"]
    for choice, score in scores.items():
        assert told[choice]["value"] == pytest.approx(score)
        assert told[choice]["low"] == pytest.approx(score - reach * errors[choice])
        assert told[choice]["high"] == pytest.approx(score + reach * errors[choice])
        assert told[choice]["p"] == pytest.approx(np.mean(far >= abs(score) / errors[choice]))


def test_today_s_first_seed_is_the_bot_s_own_training(small_run, tmp_path):
    """With seed 1, "hour" gives exactly the forecasts the bot's own training keeps."""
    models = tmp_path / "models"
    model_lab.train(small_run["source"], models, log_file=tmp_path / "log")
    conn = pair_db.open_read_only(small_run["source"])
    db = model_lab._read_database(conn, small_run["source"])
    conn.close()
    with np.load(small_run["folder"] / "forecasts" / "2026-04.npz") as held:
        month = {name: held[name] for name in held.files}
    assert len(month["ts"]) > 200
    kept = sqlite3.connect(f"{(models / config.MODEL_PREDICTIONS_FILENAME).as_uri()}?mode=ro",
                           uri=True)
    for kind in config.MODEL_KINDS:
        told = {(a, b, ts): p for a, b, ts, p in kept.execute(
            "SELECT ticker_a, ticker_b, ts, p FROM forecasts WHERE kind = ?", (kind,))}
        mine = month[f"forecast|{kind}|hour|0"]
        for pair, ts, p in zip(month["pair"].tolist(), month["ts"].tolist(), mine, strict=True):
            assert told[(db.ticker_a[pair], db.ticker_b[pair], ts)] == p
    kept.close()


def test_a_stopped_run_carries_on_and_a_changed_one_starts_again(small_run, tmp_path,
                                                                 monkeypatch):
    folder = tmp_path / "test"
    shutil.copytree(small_run["folder"], folder)
    monkeypatch.setattr(config, "MODEL_WEIGHT_TEST_DIR", folder)
    trained = []

    def note(path, out, month, key, base) -> list[str]:
        """Note the month and put back its forecasts under the new key."""
        trained.append(month)
        shutil.copy(small_run["folder"] / "forecasts" / out.name, out)
        return []

    # Its code is part of the key, so the stand-in is noted under the real one's
    real = script.inspect.getsource
    source_of = script.forecast_month
    monkeypatch.setattr(script, "forecast_month", note)
    monkeypatch.setattr(script.inspect, "getsource",
                        lambda code: real(source_of if code is note else code))
    command = ["--db", str(folder / "pair_data.sqlite"), "--settings",
               str(small_run["settings"]), "--workers", "1"]
    assert script.main(command) == 0 and trained == []
    for name in ("purchases.csv", "scores.json", "report.md"):
        assert (folder / name).read_bytes() == (small_run["folder"] / name).read_bytes()
    # A month whose file is damaged, then every month once a setting changes
    (folder / "forecasts" / "2026-04.npz").write_bytes(b"cut short")
    assert script.main(command) == 0 and trained == [date(2026, 4, 1)]
    trained.clear()
    monkeypatch.setattr(config, "MODEL_PAIR_ROW_CAP", 5)
    assert script.main(command) == 0 and trained == [date(2026, 3, 1), date(2026, 4, 1)]


def test_a_month_that_cannot_be_trained_stops_the_test(small_run, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "MODEL_WEIGHT_TEST_DIR", tmp_path / "test")

    def refuse(*args, **kwargs):
        """A month whose rows all have one outcome."""
        raise model_lab._Untrainable("every one of its rows is of a pair that paid")

    monkeypatch.setattr(model_lab, "_training_set", refuse)
    assert script.main(["--db", str(small_run["source"]), "--settings",
                        str(small_run["settings"]), "--workers", "1"]) == 1
    assert "Stopped: March 2026, A. Today: every one of its rows" in capsys.readouterr().out
    assert not (tmp_path / "test" / "report.md").exists()


def test_a_database_or_settings_it_cannot_read_stop_it(small_run, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "MODEL_WEIGHT_TEST_DIR", tmp_path / "test")
    settings = str(small_run["settings"])
    assert script.main(["--db", str(tmp_path / "none.sqlite"), "--settings", settings]) == 1
    assert "no pair database" in capsys.readouterr().out
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    assert script.main(["--db", str(small_run["source"]), "--settings", str(bad)]) == 1
    assert "Stopped: " in capsys.readouterr().out


def test_days_run_to_the_end_of_the_later_deadline(small_run):
    """Never to the recorded close, which can give the result away."""
    path = small_run["source"]
    conn = pair_db.open_read_only(path)
    db = model_lab._read_database(conn, path)
    conn.close()
    rows, chances = script.load_forecasts(
        sorted((small_run["folder"] / "forecasts").iterdir()), db)
    for at in range(0, len(rows.ts), 97):
        ends = date.fromordinal(int(db.deadline_b[rows.pair[at]])) + timedelta(days=1)
        left = datetime(ends.year, ends.month, ends.day, tzinfo=UTC).timestamp() - rows.ts[at]
        assert rows.days[at] == max(1, left // 86_400)
    assert all(np.all((told >= 0.001) & (told <= 0.999)) for told in chances.values())
    for kind in ("logit", "xgboost", "neural_network"):
        assert chances[(kind, "pair_leaf", 0)] is chances[(kind, "pair_planned", 0)]
