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
    markets, and runs the whole test on the made-up pair database of
    tests/model_lab_fixture.py: once as its models answer, once with
    forecasts changed so that a version wins, and once with next to nothing
    bought. The runs are worked out again here: every version's forecasts by
    the bot's own training, the hours and their facts in SQL, every run's
    purchases hour by hour, every score from the saved purchases, and the
    report's tables.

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
import re
import shutil
import sqlite3
import types
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from kalshi_betting import backtester, config, model_lab, pair_db, pair_features

from . import test_backtester as backtests
from .conftest import make_k_by_days
from .model_lab_fixture import write_model_lab_fixture
from .test_model_lab import _SMALL

_SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "model_weight_test.py"
_spec = importlib.util.spec_from_file_location("model_weight_test", _SCRIPT)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

# Midnight UTC on 1 June 2026, which the made-up hours below are counted from
_START = int(datetime(2026, 6, 1, tzinfo=UTC).timestamp())
_HOUR = 3_600


# How far two forecasts of one model may differ through rounding alone, with room to
# spare: the most seen is about 0.000001
_ROUNDING = 1e-5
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

@pytest.mark.parametrize("older", [False, True])
def test_the_code_of_another_folder_is_refused_before_anything_is_made(monkeypatch, tmp_path,
                                                                       capsys, older):
    """Even code too old to name the test's folder."""
    monkeypatch.setattr(config, "MODEL_WEIGHT_TEST_DIR", tmp_path / "test")
    if older:
        monkeypatch.delattr(config, "MODEL_WEIGHT_TEST_DIR")
    monkeypatch.setattr(script.kalshi_betting, "__file__",
                        str(tmp_path / "kalshi_betting" / "__init__.py"))
    assert script.main(["--db", "none.sqlite", "--settings", "none.json"]) == 1
    assert capsys.readouterr().out.startswith("Stopped: the bot's code was loaded from ")
    assert list(tmp_path.iterdir()) == []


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


def test_the_log_line_says_how_each_choice_keeps_its_rows():
    """c is named for the rows it decides, and E's rows learned from by its cap."""
    def line(choice: str, multiplier: float | None, calibrated: bool = True,
             parts: int | None = None) -> str:
        """
        The line for five rows, without its start: three learned from and two kept back,
        or, with parts, all five learned from and every event calibrating.
        """
        held = calibrated and parts is None
        training = types.SimpleNamespace(
            multiplier=multiplier, rate=0.25, leaf_size=None, calibrated=calibrated,
            why_uncalibrated="too few events", paid=np.ones(5),
            held=np.array([False, False, False, held, held]),
            folds=None if parts is None else np.arange(5) % parts,
            fold_k=() if parts is None else (None,) * parts)
        settings = types.SimpleNamespace(
            pair_row_cap=16, params={script.DECIDER: {"min_samples_leaf": 5}})
        return script.training_line(date(2026, 3, 1), choice, training, settings, 0).partition(
            ": ")[2]

    assert line("hour", None) == ("3 rows learned from, 2 calibrated on, no c (each row kept "
                                  "with a chance of 0.2500), leaf size 5")
    assert line("pair_planned", 45.5) == (
        "3 rows learned from, 2 calibrated on, c 45.5000, leaf size 5")
    assert line("pair_leaf", math.inf) == (
        "3 rows learned from, 2 calibrated on, no c (every row kept), leaf size 5")
    capped = "rows learned from (each kept with a chance of 16 / its pair's planned hours)"
    assert line("pair_capped", 45.5) == (
        f"3 {capped}, 2 calibrated on, c 45.5000 for those alone, leaf size 5")
    assert line("pair_capped", math.inf) == (
        f"3 {capped}, 2 calibrated on, no c (every row kept) for those alone, leaf size 5")
    assert line("pair_capped", 45.5, calibrated=False) == (
        f"5 {capped}, 0 calibrated on, no c, leaf size 5; NOT calibrated: too few events")
    # Every event calibrating, in parts: none is kept back, so no c decides E's rows
    every = "calibrated on every one, in 4 parts"
    assert line("hour", None, parts=4) == (
        f"5 rows learned from, {every}, no c (each row kept with a chance of 0.2500), "
        "leaf size 5")
    assert line("pair_capped", 45.5, parts=4) == f"5 {capped}, {every}, no c, leaf size 5"


def test_a_month_s_key_changes_with_everything_its_forecasts_depend_on(monkeypatch, tmp_path):
    """And with nothing else: a version's wording in the report leaves it alone."""
    base, march = model_lab._constants_now(), date(2026, 3, 1)

    def key() -> str:
        """March's key as things stand."""
        return script.month_key(march, "digest", base)

    keys = [key(), script.month_key(date(2026, 4, 1), "digest", base),
            script.month_key(march, "other", base),
            script.month_key(march, "digest", replace(base, pair_row_cap=5))]
    for owner, name, value in (
            (script, "SEED_COUNT", 4), (script, "DECIDER", "logit"),
            (script, "CONTENDERS", script.CONTENDERS[::-1]),
            (script, "REPORTED", script.REPORTED[::-1]),
            (script, "LABELS", dict(reversed(script.LABELS.items()))),
            (script, "PRICE_COLUMNS", script.PRICE_COLUMNS[::-1]),
            (config, "installed_model_libraries", lambda: {"numpy": "0"}),
            *((script, code, key) for code in ("seeds_of", "run_hours", "forecast_month"))):
        with monkeypatch.context() as patch:
            patch.setattr(owner, name, value)
            keys.append(key())
    package = pathlib.Path(script.kalshi_betting.__file__).parent
    names = ("config", "model_lab", "model_live", "model_wrappers", "pair_db", "pair_features")
    for name in names:
        shutil.copy(package / f"{name}.py", tmp_path)
    monkeypatch.setattr(script.kalshi_betting, "__file__", str(tmp_path / "__init__.py"))
    assert key() == keys[0]
    for name in names:
        held = (tmp_path / f"{name}.py").read_bytes()
        (tmp_path / f"{name}.py").write_bytes(held + b"# changed")
        keys.append(key())
        (tmp_path / f"{name}.py").write_bytes(held)
    assert len(set(keys)) == len(keys)
    monkeypatch.setattr(script, "LABELS", dict.fromkeys(script.LABELS, "Other words"))
    assert key() == keys[0]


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
    saved = replace(_OPEN, exclude_categories=("Sports",), tier_floors=True,
                    k_by_days=make_k_by_days(exclude_categories=("Sports",)))
    wide = script.model_rules(saved)
    assert wide.exclude_categories == ("Sports",) and wide.k_by_days is None
    assert (wide.tier_floors, wide.spread_band) == (False, (0.0, 1.0))


def test_each_hour_s_own_k_gives_its_chance():
    rows = _rows((0, 0, 0, 500, 1), (1, 1, 0, 500, 1), (2, 2, 0, 500, 1), mid=(0.2, 0.3, 0.4))
    gaps = np.array([5, 5, 32])
    names = ["Politics", None, "Politics"]
    assert script.k_chances(rows, gaps, names, _OPEN) == pytest.approx([0.9, 0.85, 0.8])
    # K by days has no k for a pair 32 days apart, so that one is never bought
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
    # The first names have the narrowest gap, so the two rules pick different pairs
    rows = _rows((1, 0, 0, 90, 1), (3, 0, 0, 90, 1), (2, 0, 0, 90, 1), gap=(0.40, 0.41, 0.41))
    assert _pick(rows, [0.8, 0.8, 0.8]) == [2]
    assert _pick(rows, [0.8, 0.8, 0.8], [True, True, False]) == [1]


def test_only_a_chance_above_the_price_with_fees_buys():
    rows = _rows(*((pair, pair, 0, 90, 1) for pair in range(4)))
    # The third is above the contracts' cost alone; the last has no forecast
    assert _pick(rows, [0.63, 0.62, 0.61, math.nan]) == [0]
    assert _pick(rows, [0.63] * 4, [False, True, False, True]) == [1, 3]


def test_nothing_is_bought_when_nothing_beats_its_price_or_is_allowed():
    rows = _rows((0, 0, 0, 90, 1), (1, 1, 1, 90, 1))
    for chance, allowed in (([0.1, 0.1], None), ([math.nan] * 2, None),
                            ([0.9, 0.9], [False, False])):
        assert _pick(rows, chance, allowed) == []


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

    def rule(told: script.Verdict) -> list[str]:
        """The report's lines on which of several versions is taken."""
        return [line for line in script.verdict_lines(told) if "simplest" in line]

    assert script.CONTENDERS == ("pair_planned", "pair_leaf", "pair_capped")
    simplest = _judged(monkeypatch, every)
    assert simplest.winner == "pair_planned"
    # The report says why a version is taken when another may have scored higher
    said = ("- **Several versions passed:** one is taken for its score only if it clearly beats "
            "every other that passed. If none does, the simplest of them is taken. ")
    assert rule(simplest) == [f"{said}Here none does, so it is B. Per pair."]
    # Better than both others by more than the ranges' width
    told = _judged(monkeypatch, every, pair_capped=0.2, pair_leaf=0.1)
    assert told.winner == "pair_capped" and len(told.between) == 6
    assert rule(told) == [f"{said}Here E. Per pair, capped does."]
    assert told.between[("pair_capped", "pair_leaf")].low == pytest.approx(0.05)
    assert told.between[("pair_leaf", "pair_capped")].high == pytest.approx(-0.05)
    # Better than one of them only
    told = _judged(monkeypatch, every, pair_capped=0.2, pair_leaf=0.18)
    assert told.winner == "pair_planned" and rule(told) == rule(simplest)
    assert _judged(monkeypatch, _scores(pair_leaf=passes, pair_capped=passes)
                   ).winner == "pair_leaf"
    # With one that passed, or none, the rule decided nothing
    assert rule(_judged(monkeypatch, _scores(pair_leaf=passes))) == []
    assert rule(_judged(monkeypatch, _scores())) == []


def test_the_k_check_scores_every_choice_on_the_same_purchases():
    rows = _rows((0, 0, 0, 1, 1), (1, 1, 0, 1, 0), (2, 2, 0, 1, 1))
    chances = {"hour": [0.5] * 3, "pair_leaf": [0.8] * 3}
    test = _test(rows, chances, {"hour": [0], "pair_leaf": [1]})
    told = script.score_k(test)
    wide = told[script.K_WIDE]
    assert wide["purchases"] == 3 and wide["share_paid"] == pytest.approx(2 / 3)
    assert wide["gains"]["pair_leaf"].value == pytest.approx(
        (2 * math.log(0.8 / 0.5) + math.log(0.2 / 0.5)) / 3)
    assert wide["gains"]["pair_planned"].value == 0
    # The two that are only reported are scored too, and widen nobody else's range
    moved = script.score_k(_test(rows, {**chances, "pair_event": [0.9, 0.2, 0.3]}))[script.K_WIDE]
    assert moved["gains"]["pair_event"].low is not None
    assert moved["gains"]["pair_leaf"] == wide["gains"]["pair_leaf"]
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

# Changes to the made-up database that make every fact the script reads matter:
# the gap between the mid prices is half the one between the asks, and the data
# ends 14 days after one pair's later deadline and too soon for April's last ones
_CHANGES = ("UPDATE snapshots SET gate_mid_spread = gate_mid_spread / 2",
            "UPDATE meta SET value = '2026-05-10' WHERE key = 'data_through'")
# The saved settings: rules narrower than model mode's, and K by days, with a k
# for each number of days (3, 4 and 6) between a made-up pair's two deadlines
_GAP_GROUPS = ((0, 3), (4, 5), (6, config.MAX_DEADLINE_GAP_DAYS))
_KS = (0.3, 0.6, 1.0)
_RULES = {"tier_floors": False, "spread_band": (0.03, 0.12), "buy_min_days_to_close": 3,
          "exclude_categories": ("Economics",)}
_SIZE_CAP = 0.35
_FOREST = "random_forest"
# The purchases won_run asks of a winner in every seed: one on each of the ten
# events, so every version has too few without the first hour's
_FEWEST = 10
# bare_run's saved gap limits, wider than any made-up pair's gap: the saved rules buy nothing
_NO_GAP = (0.90, 0.95)
# The first of the made-up hours, and one of the events a live run could buy on
_FIRST_HOUR = int(datetime(2026, 3, 1, tzinfo=UTC).timestamp())
_ONE_EVENT = "KXFIXPOL-017"


def _patch_whole(patcher: pytest.MonkeyPatch, folder: pathlib.Path) -> None:
    """Patch in the small training settings, K by days' groups, the last month and the folder."""
    for name, value in {**_SMALL, "DEADLINE_GAP_GROUPS": _GAP_GROUPS}.items():
        patcher.setattr(config, name, value)
    patcher.setattr(config, "MODEL_WEIGHT_TEST_DIR", folder)
    patcher.setattr(script, "LAST_MONTH", date(2026, 4, 1))


def _save_settings(patcher: pytest.MonkeyPatch, path: pathlib.Path, rules: dict) -> None:
    """Save the user's live settings to a file: _SIZE_CAP, K by days with _KS, and these rules."""
    patcher.setattr(config, "LIVE_DEFAULTS_FILE", path)
    config.save_live_defaults(replace(
        config.live_settings(), size_cap=_SIZE_CAP, pair_choice=config.PAIR_CHOICE_EXPECTED,
        k_by_days=make_k_by_days(_KS, **rules), **rules), source="")


@pytest.fixture(scope="module")
def whole_run(tmp_path_factory) -> dict:
    """
    Run the whole test once, on March and April 2026 of the made-up database.

    Returns:
        dict: "folder" (what it wrote), "source" and "settings" (the two
            files it read), "before" (their bytes' SHA-256 beforehand),
            "code" (its exit code), "home" (the folder above them all),
            "fewest" (the purchases a winner needs in every seed) and
            "rules" (the saved rules).
    """
    home = tmp_path_factory.mktemp("weights")
    source = write_model_lab_fixture(home / "source.sqlite")
    conn = sqlite3.connect(source)
    with conn:
        for change in _CHANGES:
            conn.execute(change)
    conn.close()
    files = {"source": source, "settings": home / "live_defaults.json"}
    with pytest.MonkeyPatch.context() as patcher:
        _patch_whole(patcher, home / "test")
        _save_settings(patcher, files["settings"], _RULES)
        before = {name: hashlib.sha256(path.read_bytes()).hexdigest()
                  for name, path in files.items()}
        code = script.main(["--db", str(source), "--settings", str(files["settings"]),
                            "--workers", "1"])
    return {**files, "folder": home / "test", "before": before, "code": code, "home": home,
            "fewest": script.MIN_PURCHASES, "rules": _RULES}


def _run_again(whole_run: dict, home: pathlib.Path, *, fewest: int, change=None,
               **rules) -> dict:
    """
    Run it again on the same months, from a copy of the first run's folder.

    Args:
        whole_run (dict): The first run.
        home (pathlib.Path): An empty folder, for the new run's folder and settings.
        fewest (int): The purchases a winner needs in every seed.
        change (Callable | None): Handed each month's number (from 0), its
            kept arrays, which it may change, and its hours (_hours' facts,
            in the arrays' order).
        **rules: Saved rules in place of _RULES' own.

    Returns:
        dict: As whole_run's.
    """
    folder, settings = home / "test", home / "live_defaults.json"
    shutil.copytree(whole_run["folder"], folder)
    if change is not None:
        facts = {(hour.pair, hour.ts): hour for hour in _hours(whole_run["source"])}
        for month, file in enumerate(sorted((folder / "forecasts").iterdir())):
            with np.load(file) as held:
                kept = {name: held[name] for name in held.files}
            change(month, kept, [facts[key] for key in zip(
                kept["pair"].tolist(), kept["ts"].tolist(), strict=True)])
            np.savez(file, **kept)
    with pytest.MonkeyPatch.context() as patcher:
        _patch_whole(patcher, folder)
        patcher.setattr(script, "MIN_PURCHASES", fewest)
        _save_settings(patcher, settings, {**_RULES, **rules})
        code = script.main(["--db", str(folder / "pair_data.sqlite"), "--settings",
                            str(settings), "--workers", "1"])
    return {**whole_run, "folder": folder, "settings": settings, "code": code, "fewest": fewest,
            "rules": {**_RULES, **rules}}


def _let_e_win(month: int, kept: dict, hours: list[types.SimpleNamespace]) -> None:
    """
    Change a month's kept forecasts so that E's random forest is clearly the best.

    Each random forest forecasts a little above the price today. E gives what
    happened a clearly larger chance than today does, B half as much larger,
    and F a smaller one. The logit model's E is clearly worse than its today.

    Args:
        month (int): The month's number, from 0.
        kept (dict): Its kept arrays, changed here.
        hours (list[types.SimpleNamespace]): Its hours.
    """
    won = np.array([hour.paid for hour in hours], dtype=bool)
    for seed in range(5):
        rng = np.random.default_rng((month, seed))
        today = np.minimum(kept["column|break_even"] + rng.uniform(0.01, 0.06, len(won)), 0.99)
        # The chance it gives what happened, and how much a version moves its log
        right = np.where(won, today, 1 - today)
        step = np.minimum(rng.uniform(0.05, 0.15, len(won)), -np.log(right) / 2)
        for kind, choice, part in (
                (_FOREST, "hour", 0), (_FOREST, "pair_capped", 1), (_FOREST, "pair_leaf", -1),
                (_FOREST, "pair_planned", 0.5), ("logit", "hour", 0),
                ("logit", "pair_capped", -1)):
            if kind == _FOREST or seed == 0:
                told = right * np.exp(part * step)
                kept[f"forecast|{kind}|{choice}|{seed}"] = np.where(won, told, 1 - told)


@pytest.fixture(scope="module")
def won_run(whole_run, tmp_path_factory) -> dict:
    """The same months with some kept forecasts changed, so that a version wins (_let_e_win)."""
    return _run_again(whole_run, tmp_path_factory.mktemp("won"), fewest=_FEWEST,
                      change=_let_e_win)


@pytest.fixture(scope="module")
def bare_run(whole_run, tmp_path_factory) -> dict:
    """
    The same months with next to nothing bought, so that many figures have nothing behind them.

    The forecasts are won_run's, but some never beat a price: one seed of
    E's random forest, all of D's, and the logit model's today. Today's
    random forest beats it on one event alone, so many draws hold none of
    its purchases; C's, and every XGBoost model, in the first hour alone.
    The saved rules leave the user's own k nothing to buy. B is better on
    every purchase and one in every seed is enough to win, so only a score
    with no range stops it.
    """
    def change(month: int, kept: dict, hours: list[types.SimpleNamespace]) -> None:
        """Take away the purchases named above."""
        _let_e_win(month, kept, hours)
        first = np.array([hour.ts == _FIRST_HOUR for hour in hours])
        one = np.array([hour.event == _ONE_EVENT for hour in hours])
        for name in [name for name in kept if name.startswith("forecast|")]:
            _, kind, choice, seed = name.split("|")
            if (kind, choice, seed) == (_FOREST, "pair_capped", "2") or (kind, choice) in (
                    (_FOREST, "pair_event"), ("logit", "hour")):
                kept[name] = np.zeros(len(hours))
            elif kind == "xgboost" or (kind, choice) == (_FOREST, "pair_event_root"):
                kept[name] = np.where(first, 0.99, 0.0)
            elif (kind, choice) == (_FOREST, "hour"):
                kept[name] = np.where(one, kept[name], 0.0)

    return _run_again(whole_run, tmp_path_factory.mktemp("bare"), fewest=1, change=change,
                      spread_band=_NO_GAP)


@pytest.fixture(params=["whole_run", "won_run", "bare_run"])
def either_run(request) -> dict:
    """whole_run, then won_run, then bare_run."""
    return request.getfixturevalue(request.param)


@pytest.fixture
def small_run(whole_run, monkeypatch) -> dict:
    """whole_run, with the small settings and its folder patched in for one test."""
    _patch_whole(monkeypatch, whole_run["folder"])
    return whole_run


def _hours(path: pathlib.Path) -> list[types.SimpleNamespace]:
    """
    Every hour of March and April a live run could buy a test pair at, worked out in SQL.

    Args:
        path (pathlib.Path): The pair database.

    Returns:
        list[types.SimpleNamespace]: The hours, by pair and then by time,
            each with script.Rows' facts, both contracts' names, the days
            between the deadlines, when contract A is taken to close and
            whether the saved settings leave the pair out. The event is
            named by its group's first event.
    """
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    found = conn.execute("""
WITH listed AS (SELECT *, row_number() OVER (ORDER BY ticker_a, ticker_b) - 1 AS pair
                FROM pairs WHERE impossible = 0)
SELECT p.pair, p.ticker_a AS a, p.ticker_b AS b, s.ts, s.ask_spread AS gap,
  s.gate_mid_spread AS mid, s.cost, s.fee, s.break_even,
  max(1, (strftime('%s', cb.stated_deadline, '+1 day') - s.ts) / 86400) AS days,
  ca.resolved_yes OR NOT cb.resolved_yes AS paid,
  max(ca.settlement_ts, cb.settlement_ts) AS known_ts, p.gap_days,
  strftime('%s', ca.stated_deadline) + 0 AS closes, ca.event_ticker AS event,
  'Economics' IN (ca.category, cb.category) AS excluded
FROM listed AS p JOIN contracts AS ca ON ca.ticker = p.ticker_a
  JOIN contracts AS cb ON cb.ticker = p.ticker_b JOIN snapshots AS s ON s.pair_id = p.pair_id
WHERE s.buyable = 1 AND date(cb.stated_deadline, '+14 days') <= '2026-05-10'
  AND s.ts >= strftime('%s', '2026-03-01') + 0 AND s.ts < strftime('%s', '2026-05-01') + 0
ORDER BY p.pair, s.ts""").fetchall()
    # Events that share a pair, put together
    group: dict[str, set[str]] = {}
    for a, b in conn.execute("""
SELECT DISTINCT ca.event_ticker, cb.event_ticker FROM pairs AS p
  JOIN contracts AS ca ON ca.ticker = p.ticker_a JOIN contracts AS cb ON cb.ticker = p.ticker_b
WHERE p.impossible = 0"""):
        together = group.get(a, {a}) | group.get(b, {b})
        group.update(dict.fromkeys(together, together))
    conn.close()
    # Live runs start on every hour of the Pacific day but midnight
    pacific = ZoneInfo("America/Los_Angeles")
    return [types.SimpleNamespace(**{**dict(row), "event": min(group[row["event"]])})
            for row in found if datetime.fromtimestamp(row["ts"], pacific).hour]


def _purchases(folder: pathlib.Path) -> list[dict]:
    """The purchase table's rows, numbers as numbers."""
    with open(folder / script.PURCHASES_NAME, encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    numbers = ("seed", "ts", "gap", "cost", "fee", "break_even", "days", "known_ts", "paid")
    return [{**row, **{name: float(row[name]) for name in numbers}} for row in rows]


def _saved(folder: pathlib.Path) -> dict:
    """The scores as saved: every purchase's, and the rest's under "without_first_hour"."""
    return json.loads((folder / script.SCORES_NAME).read_text(encoding="utf-8"))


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
    facts = _saved(folder)["facts"]
    assert facts["Database SHA-256"] == whole_run["before"]["source"]
    assert facts["Last day of data"] == "2026-05-10"


def test_the_log_shows_what_each_month_learned_from_before_any_score(whole_run):
    log = (whole_run["folder"] / "test.log").read_text(encoding="utf-8")
    training, scoring = log.split("Picking the purchases")
    assert "Scoring" in scoring
    for month in ("2026-03", "2026-04"):
        for label in script.LABELS.values():
            [line] = [line for line in training.splitlines() if f"{month}  {label}: " in line]
            assert "rows learned from" in line and "leaf size" in line
            # Only today's rows are kept at one rate for all
            assert bool(re.search(r", (c [\d,.]+|no c \(every row kept\))( for those alone)?, ",
                                  line)) == (label != "A. Today")
            assert ("no c (each row kept with a chance of " in line) == (label == "A. Today")
        assert f"{month}  " in training and "more than 1.5 votes" in training


def test_the_report_says_where_it_starts_and_names_no_setting(either_run):
    folder = either_run["folder"]
    report = (folder / "report.md").read_text(encoding="utf-8")
    assert report.startswith("# Which training rows should count more?\n\n**")
    assert "January 2026 had too few settled events to learn from, so the test starts in " \
           "March 2026." in report
    for private in ("Economics", "size cap", "size_cap", "gap_limits", "excluded"):
        assert private not in report
        assert private not in (folder / "scores.json").read_text(encoding="utf-8")
        assert private not in (folder / "test.log").read_text(encoding="utf-8")
    assert json.loads((folder / "settings.json").read_text())["size_cap"] == _SIZE_CAP


def test_the_hours_and_every_fact_of_them_are_the_database_s(small_run):
    """Each hour a run could buy a test pair at, with its facts, as SQL alone gives them."""
    path = small_run["source"]
    conn = pair_db.open_read_only(path)
    db = model_lab._read_database(conn, path)
    conn.close()
    rows, chances = script.load_forecasts(
        sorted((small_run["folder"] / "forecasts").iterdir()), db)
    order, hours = np.lexsort((rows.ts, rows.pair)), _hours(path)
    for name in ("pair", "ts", "gap", "mid", "cost", "fee", "break_even", "days", "paid",
                 "known_ts"):
        assert getattr(rows, name)[order].tolist() == [getattr(hour, name) for hour in hours], name
    assert [db.groups[event] for event in rows.event[order]] == [hour.event for hour in hours]
    # March begins with the hours left of 28 February in Pacific time
    assert hours and min(rows.ts) == datetime(2026, 3, 1, tzinfo=UTC).timestamp()
    assert all(np.all((told >= 0.001) & (told <= 0.999)) for told in chances.values())
    # Another seed gives other forecasts, and the larger leaf only another forest
    for choice in ("hour", "pair_planned", "pair_capped", "pair_leaf"):
        assert len({chances[(_FOREST, choice, seed)].tobytes() for seed in range(5)}) == 5
    for kind in ("logit", "xgboost", "neural_network"):
        assert chances[(kind, "pair_leaf", 0)] is chances[(kind, "pair_planned", 0)]


def test_every_purchase_follows_the_rules(whole_run):
    rows = _purchases(whole_run["folder"])
    models = [row for row in rows if row["picked_by"] in script.LABELS]
    assert {row["model"] for row in models} == set(config.MODEL_KINDS)
    # The excluded category's contracts are never bought, though the test's hours hold some
    conn = sqlite3.connect(whole_run["source"])
    excluded = {ticker for ticker, in conn.execute(
        "SELECT ticker FROM contracts WHERE category = 'Economics'")}
    conn.close()
    assert excluded & {hour.a for hour in _hours(whole_run["source"])}
    assert not excluded & {row[leg] for row in rows for leg in ("contract_a", "contract_b")}
    runs = defaultdict(list)
    for row in models:
        # The chance it was picked at beats the price with fees, held to the bounds
        chance = float(row[f"p_{row['picked_by']}"])
        assert 0.001 <= chance <= 0.999 and chance > row["break_even"] and row["gap"] > 0
        assert float(row["monthly_return"]) == config.expected_monthly_return(
            chance, row["cost"], row["fee"], int(row["days"]))
        runs[(row["model"], row["picked_by"], row["seed"])].append(row)
    for bought in runs.values():
        free = {}
        for row in bought:
            assert row["ts"] >= free.get(row["event"], 0)
            free[row["event"]] = row["known_ts"]
    hours = set(script.run_hours(date(2026, 2, 27), date(2026, 5, 1)).tolist())
    assert {row["ts"] for row in rows} <= hours


def test_walking_the_hours_one_by_one_buys_the_same_pairs(either_run):
    """Every run's purchases and the k's, picked again from the kept forecasts and SQL's facts."""
    hours = sorted(_hours(either_run["source"]), key=lambda hour: (hour.ts, hour.pair))
    rules = either_run["rules"]
    told: dict[str, dict] = {}
    for file in sorted((either_run["folder"] / "forecasts").iterdir()):
        with np.load(file) as held:
            keys = list(zip(held["pair"].tolist(), held["ts"].tolist(), strict=True))
            for name in held.files:
                if name.startswith("forecast|"):
                    told.setdefault(name, {}).update(zip(keys, held[name].tolist(), strict=True))

    def walk(chance, saved: bool = False) -> list[tuple]:
        """What is bought at these chances, under model mode's rules or the saved ones."""
        bought, free, at = [], {}, 0
        while at < len(hours):
            now, best = hours[at].ts, {}
            while at < len(hours) and hours[at].ts == now:
                hour, at = hours[at], at + 1
                p = chance(hour)
                if (hour.excluded or p is None or p <= hour.break_even or hour.gap <= 0
                        or free.get(hour.event, 0) > now):
                    continue
                low, high = rules["spread_band"]
                if saved and not (low <= hour.gap <= high and hour.closes - now
                                  >= rules["buy_min_days_to_close"] * 86_400):
                    continue
                score = config.expected_monthly_return(p, hour.cost, hour.fee, hour.days)
                rank = (-score, -hour.gap, hour.pair)
                best[hour.event] = min(best.get(hour.event, (rank, hour)), (rank, hour),
                                       key=lambda one: one[0])
            for _, hour in sorted(best.values(), key=lambda one: one[0]):
                bought.append((hour.ts, hour.a, hour.b))
                free[hour.event] = hour.known_ts
        return bought

    def by_k(hour) -> float | None:
        """The chance the saved k for the pair's days gives it."""
        return next((1 - k * hour.mid for (first, last), k in zip(
            _GAP_GROUPS, _KS, strict=True) if first <= hour.gap_days <= last), None)

    wanted = {}
    for kind in config.MODEL_KINDS:
        for choice in script.LABELS:
            for seed in script.seeds_of(kind, choice):
                source = "pair_planned" if (kind != _FOREST and choice == "pair_leaf") else choice
                chances = told[f"forecast|{kind}|{source}|{seed}"]
                wanted[(kind, choice, seed + 1)] = walk(
                    lambda hour, chances=chances: min(max(chances[(hour.pair, hour.ts)], 0.001),
                                                      0.999))
    for seed in range(1, 6):
        wanted[(_FOREST, script.K_WIDE, seed)] = walk(by_k)
        wanted[(_FOREST, script.K_SAVED, seed)] = walk(by_k, saved=True)
    bought = defaultdict(list)
    for row in _purchases(either_run["folder"]):
        bought[(row["model"], row["picked_by"], row["seed"])].append(
            (row["ts"], row["contract_a"], row["contract_b"]))
    assert bought == {run: places for run, places in wanted.items() if places}
    # The saved rules buy something but in bare_run, and not what any gap would
    by_saved = wanted[(_FOREST, script.K_SAVED, 1)]
    assert by_saved != wanted[(_FOREST, script.K_WIDE, 1)]
    assert bool(by_saved) == (rules["spread_band"] != _NO_GAP)


def _scored_again(rows: list[dict], place: dict[str, int], fewest: int) -> dict:
    """
    Work out every score again from the saved purchases, by its written definition.

    Args:
        rows (list[dict]): The purchases to score (_purchases' rows).
        place (dict[str, int]): Event -> its place in the list the draws are made from.
        fewest (int): The purchases a winner needs in every seed.

    Returns:
        dict: What scores.json should hold for them, NaN for no number.
    """
    size, contenders = len(place), ("pair_planned", "pair_leaf", "pair_capped")
    times = np.random.default_rng(config.MODEL_SEED).multinomial(size, [1 / size] * size, 2_000)
    runs = defaultdict(list)
    for row in rows:
        runs[(row["model"], row["picked_by"], row["seed"])].append(row)

    def seeds(kind: str, choice: str) -> range:
        """The seeds a choice was trained with."""
        return range(1, 6 if kind == _FOREST and choice in ("hour", *contenders) else 2)

    def loss(row: dict, choice: str) -> float:
        """A choice's log loss on one purchase."""
        chance = float(row[f"p_{choice}"])
        return -math.log(chance if row["paid"] else 1 - chance)

    def gain(base: str, choice: str):
        """How much smaller a choice's log loss is than another's, on one purchase."""
        return lambda row: loss(row, base) - loss(row, choice)

    def profit(row: dict) -> float:
        """What a dollar in one purchase earned after fees."""
        return row["paid"] / row["break_even"] - 1

    def mean(bought: list[dict], value) -> tuple:
        """A value's average over some purchases, and over the same ones in every draw."""
        if not bought:
            return math.nan, np.full(2_000, math.nan)
        values = np.array([value(row) for row in bought])
        weights = times[:, [place[row["event"]] for row in bought]]
        with np.errstate(invalid="ignore"):
            return values.mean(), weights @ values / weights.sum(axis=1)

    def average(parts: list[tuple]) -> tuple:
        """Several scores averaged, draw by draw."""
        return np.mean([one for one, _ in parts]), np.mean([drawn for _, drawn in parts], axis=0)

    def score(kind: str, base: str, choice: str) -> tuple:
        """A choice against another, on what each bought."""
        return average([mean(runs[(kind, side, seed)], gain(base, choice))
                        for seed in min(seeds(kind, base), seeds(kind, choice), key=len)
                        for side in (base, choice)])

    def joint(scores: dict) -> dict:
        """Ranges that hold for all these scores together nine times in ten."""
        errors = {name: drawn.std(ddof=1) for name, (_, drawn) in scores.items()}
        usable = [name for name, error in errors.items() if error > 0]
        told = {name: {"value": value, "low": None, "high": None, "p": None}
                for name, (value, _) in scores.items()}
        if usable:
            far = np.max([abs(scores[name][1] - scores[name][0]) / errors[name]
                          for name in usable], axis=0)
            for name in usable:
                value, reach = scores[name][0], np.quantile(far, 0.9) * errors[name]
                told[name].update(low=value - reach, high=value + reach,
                                  p=np.mean(far >= abs(value) / errors[name]))
        return told

    def alone(value: float, drawn: np.ndarray) -> dict:
        """One score with the middle 90% of its draws."""
        low, high = np.percentile(drawn, [5, 95]) if np.isfinite(drawn).all() else (None, None)
        return {"value": value, "low": low, "high": high, "p": None}

    def families(told) -> dict:
        """Scores by choice, those that can win and the two others judged apart."""
        return {**joint({choice: told(choice) for choice in contenders}),
                **joint({choice: told(choice) for choice in ("pair_event_root", "pair_event")})}

    def figures(bought: list[dict], choice: str) -> dict:
        """One seed's own figures."""
        def usual(value) -> float | None:
            """An average, or None with no purchase."""
            return mean(bought, value)[0] if bought else None

        return {"purchases": len(bought), "events": len({row["event"] for row in bought}),
                "share_paid": usual(lambda row: row["paid"]),
                "average_forecast": usual(lambda row: float(row[f"p_{choice}"])),
                "profit_per_dollar": usual(profit),
                "log_loss": usual(lambda row: loss(row, choice))}

    scores = {}
    for kind in config.MODEL_KINDS:
        earned = {(choice, seed): mean(runs[(kind, choice, seed)], profit)
                  for choice in script.LABELS for seed in seeds(kind, choice)}
        scores[kind] = {
            "gains": families(lambda choice, kind=kind: score(kind, "hour", choice)),
            "profits": {choice: alone(*average([earned[(choice, seed)]
                                                for seed in seeds(kind, choice)]))
                        for choice in script.LABELS},
            "profit_gains": {choice: alone(*average([
                tuple(one - other for one, other in zip(
                    earned[(choice, seed)], earned[("hour", seed)], strict=True))
                for seed in seeds(kind, choice)])) for choice in script.LABELS
                             if choice != "hour"},
            "seeds": {choice: [figures(runs[(kind, choice, seed)], choice)
                               for seed in seeds(kind, choice)] for choice in script.LABELS}}

    checks = {}
    for name in ("k, any gap", "k, saved rules"):
        bought = runs[(_FOREST, name, 1)]
        checks[name] = {
            "purchases": len(bought),
            "share_paid": np.mean([row["paid"] for row in bought]) if bought else None,
            "profit": alone(*mean(bought, profit)),
            "gains": families(lambda choice, name=name: average([
                mean(runs[(_FOREST, name, seed)], gain("hour", choice))
                for seed in seeds(_FOREST, choice)]))}

    def account(bought: list[dict], choice: str) -> float:
        """$10,000 followed through one seed's purchases."""
        cash, held = 10_000.0, []
        for row in bought:
            cash += sum(payout for known, _, payout in held if known <= row["ts"])
            held = [one for one in held if one[0] > row["ts"]]
            price, chance = row["break_even"], float(row[f"p_{choice}"])
            share = min(_SIZE_CAP, (chance - price) / (1 - price))
            spend = min(cash, share * (cash + sum(cost for _, cost, _ in held)))
            contracts = math.floor(spend / price + 1e-9)
            cash -= contracts * price
            held.append((row["known_ts"], contracts * price, contracts * row["paid"]))
        return cash + sum(payout for _, _, payout in held)

    deciding, reasons, passed = scores[_FOREST], {}, []
    for choice in contenders:
        bought = min(one["purchases"] for side in ("hour", choice)
                     for one in deciding["seeds"][side])
        told, earned = deciding["gains"][choice], deciding["profit_gains"][choice]
        if bought < fewest:
            reasons[choice] = (f"cannot win: one seed has only {bought} purchases on one side, "
                               f"fewer than {fewest}")
        elif told["low"] is None or told["low"] <= 0:
            reasons[choice] = ("clearly worse than today" if told["low"] is not None
                               and told["high"] < 0 else "not clearly better than today")
        elif earned["high"] is not None and earned["high"] < 0:
            reasons[choice] = "better forecasts, but clearly less profit per dollar"
        else:
            reasons[choice] = "passed: clearly better than today"
            passed.append(choice)
    between, winner = {}, passed[0] if passed else None
    if len(passed) > 1:
        # Each couple once, then turned round
        told = joint({(one, other): score(_FOREST, other, one)
                      for at, one in enumerate(passed) for other in passed[at + 1:]})
        for (one, other), way in told.items():
            between[f"{one} over {other}"] = way
            between[f"{other} over {one}"] = {"value": -way["value"], "low": -way["high"],
                                              "high": -way["low"], "p": way["p"]}
        winner = next((one for one in passed if all(
            between[f"{one} over {other}"]["low"] > 0 for other in passed if other != one)), winner)
    return {"verdict": {"winner": winner, "reasons": reasons, "between": between},
            "scores": scores, "k_checks": checks,
            "cash": {choice: [account(runs[(_FOREST, choice, seed)], choice)
                              for seed in seeds(_FOREST, choice)] for choice in script.LABELS}}


def _assert_same(told: object, wanted: object, where: str = "") -> None:
    """Two sets of scores hold the same names and, but for rounding, the same numbers."""
    if isinstance(wanted, dict):
        assert set(told) == set(wanted), where
        for name, part in wanted.items():
            _assert_same(told[name], part, f"{where}/{name}")
    elif isinstance(wanted, list):
        assert len(told) == len(wanted), where
        for at, part in enumerate(wanted):
            _assert_same(told[at], part, f"{where}/{at}")
    elif isinstance(wanted, float) and math.isnan(wanted):
        assert told is None, where
    else:
        assert told == (pytest.approx(wanted, rel=1e-7, abs=1e-9)
                        if isinstance(wanted, float) else wanted), where


def test_the_scores_can_be_worked_out_again_from_the_purchase_table(either_run):
    """Every score, range, p-value, k check, cash replay and answer, with the first hour and without."""
    folder = either_run["folder"]
    rows, saved = _purchases(folder), _saved(folder)
    with open(folder / "events.csv", encoding="utf-8", newline="") as handle:
        place = {row["event"]: int(row["place"]) for row in csv.DictReader(handle)}
    # Every event a run could buy a pair on, whether one did or not
    hours = _hours(either_run["source"])
    assert list(place) == sorted({hour.event for hour in hours if not hour.excluded})
    first = min(hour.ts for hour in hours)
    rest = [row for row in rows if row["ts"] != first]
    assert len(rest) < len(rows)
    names = ("verdict", "scores", "k_checks", "cash")
    _assert_same({name: saved[name] for name in names},
                 _scored_again(rows, place, either_run["fewest"]))
    _assert_same(saved["without_first_hour"], _scored_again(rest, place, either_run["fewest"]))


def test_a_clear_winner_is_named_with_its_warning_and_the_first_hour_s_part(won_run):
    folder = won_run["folder"]
    saved, report = _saved(folder), (folder / "report.md").read_text(encoding="utf-8")
    assert won_run["code"] == 0
    assert saved["verdict"]["winner"] == "pair_capped"
    assert saved["verdict"]["reasons"] == {
        "pair_planned": "passed: clearly better than today",
        "pair_leaf": "clearly worse than today",
        "pair_capped": "passed: clearly better than today"}
    assert saved["without_first_hour"]["verdict"]["winner"] is None
    top, rest = report.split("\n## Without the first hour\n")
    assert "\n**E. Per pair, capped (`pair_capped`) beat today's.**\n" in top
    assert "No version beat" not in report
    assert ("\n**Careful:** the Logit model's forecasts are clearly worse with it. "
            "Don't trade that model with it.\n") in top
    # What changes without the first hour is said with its reasons
    assert "The answer would be different: A. Today. Why:\n" in rest
    for part, verdict in ((top, saved["verdict"]), (rest, saved["without_first_hour"]["verdict"])):
        for choice, reason in verdict["reasons"].items():
            assert f"\n- **{script.LABELS[choice]}:** {reason}.\n" in part
    assert "\n- **E. Per pair, capped against B. Per pair:** +0." in top
    assert "the simplest of them is taken. Here E. Per pair, capped does.\n" in top


def test_a_version_that_cannot_be_judged_never_wins_and_the_report_says_so(bare_run):
    """With nothing bought by one seed, on one event alone, or by the user's own k."""
    folder = bare_run["folder"]
    saved, report = _saved(folder), (folder / "report.md").read_text(encoding="utf-8")
    assert bare_run["code"] == 0
    assert saved["verdict"] == {"winner": None, "between": {}, "reasons": {
        "pair_planned": "not clearly better than today",
        "pair_leaf": "not clearly better than today",
        "pair_capped": "cannot win: one seed has only 0 purchases on one side, fewer than 1"}}
    forest = saved["scores"][_FOREST]
    # B's score is above 0, but some draws hold none of today's purchases: no range
    planned, capped = (forest["gains"][choice] for choice in ("pair_planned", "pair_capped"))
    assert planned["value"] > 0 and planned["low"] is None
    assert capped["value"] is None and [one["purchases"] > 0 for one in forest["seeds"][
        "pair_capped"]] == [True, True, False, True, True]
    assert all(one["purchases"] == 0 for one in saved["without_first_hour"]["scores"]["xgboost"][
        "seeds"]["hour"])
    assert report.startswith("# Which training rows should count more?\n\n**No version beat")
    assert "\n| k, saved rules | 0 | – | – (–) | – (–) | – (–) | – (–) | – (–) | – (–) |\n" in report
    assert "\n- **–:** " in report and not re.search(r"\b(nan|None|inf)\b", report)


def test_too_few_events_to_buy_on_stops_it_with_the_reason(whole_run, tmp_path, capsys):
    """Every category excluded, or all but one event's pairs left with no gap."""
    capsys.readouterr()

    def one_event(month: int, kept: dict, hours: list[types.SimpleNamespace]) -> None:
        """Leave a gap on one event alone."""
        kept["column|ask_spread"] *= [hour.event == _ONE_EVENT for hour in hours]

    for name, change, rules in (
            ("none", None, {"exclude_categories": ("Crypto", "Economics", "Politics")}),
            ("one", one_event, {})):
        (tmp_path / name).mkdir()
        run = _run_again(whole_run, tmp_path / name, fewest=1, change=change, **rules)
        assert run["code"] == 1
        assert ("Stopped: fewer than two events could be bought on in these months, once your "
                "excluded categories and tags were left out. Comparing versions needs at least "
                "two.\n") in capsys.readouterr().out
        assert not (run["folder"] / "report.md").exists()


def test_no_winner_is_said_with_what_the_test_cannot_see(whole_run):
    report = (whole_run["folder"] / "report.md").read_text(encoding="utf-8")
    assert report.startswith(
        "# Which training rows should count more?\n\n**No version beat today's. Keep every row "
        "counting the same (`hour`).** This test can only see large gains, so a small real one "
        "would usually look like this too.\n")
    assert "The answer would be the same.\n" in report and "Careful" not in report


def test_the_report_explains_its_versions_and_columns(whole_run):
    report = (whole_run["folder"] / "report.md").read_text(encoding="utf-8")
    words = report.split("\n## What the words mean\n")[1].split("\n## ")[0]
    for label in script.LABELS.values():
        assert f"\n| {label} | " in words
    for word in ("Score against today", "Range of the score", "p-value", "Forecast − result",
                 "Profit per $1", "Range of the profit", "Seed", "Cash replay", "–"):
        assert f"\n- **{word}:** " in words
    for word in (script.K_WIDE, script.K_SAVED):
        assert f"\n- **{word}:** " in report
    # No table has two columns, or the facts two rows, of one name
    lines = report.splitlines()
    for header, after in zip(lines, lines[1:], strict=False):
        if after.startswith("| ---"):
            names = [name.strip() for name in header.strip("|").split("|")]
            assert len(set(names)) == len(names), header
    assert report.lower().count("\n| python |") == 1


def test_the_report_shows_the_saved_scores_in_both_parts(either_run):
    """The same tables for every purchase and for the rest, each cell a saved number."""
    saved = _saved(either_run["folder"])
    report = (either_run["folder"] / "report.md").read_text(encoding="utf-8")
    whole, rest = report.split("\n## Without the first hour\n")
    rest, checks = rest.split("\n## A check on what your own k would buy\n")

    def cells(text: str, heading: str) -> list[list[str]]:
        """The rows of the tables under one heading, without their headers."""
        lines = text.split(f"\n### {heading}\n")[1].split("\n#")[0].splitlines()
        return [line[2:-2].split(" | ") for line, after in zip(lines, [*lines[1:], ""], strict=True)
                if line.startswith("| ") and "---" not in line + after]

    def shown(value: float | None, form: str) -> str:
        """A number as the report writes it, or a dash."""
        return "–" if value is None else format(value, form)

    def span(told: dict | None, form: str) -> str:
        """A range as the report writes it, or a dash."""
        return "–" if told is None or told["low"] is None else (
            f"{told['low']:{form}} to {told['high']:{form}}")

    def usual(seeds: list[dict], name: str) -> float | None:
        """A figure's average over the seeds, or None when one has none."""
        values = [one[name] for one in seeds]
        return None if None in values else sum(values) / len(values)

    for text, part in ((whole, saved), (rest, saved["without_first_hour"])):
        for kind in config.MODEL_KINDS:
            decides, scores, lines = kind == _FOREST, part["scores"][kind], []
            for choice, label in script.LABELS.items():
                gain, seeds = scores["gains"].get(choice), scores["seeds"][choice]
                paid, told = usual(seeds, "share_paid"), usual(seeds, "average_forecast")
                profit = scores["profits"][choice]
                lines.append([
                    label, shown(gain and gain["value"], "+.4f"), span(gain, "+.4f"),
                    shown(gain["p"], ".3f") if choice in script.CONTENDERS else "–",
                    f"{usual(seeds, 'purchases'):,.0f}", shown(paid, ".1%"),
                    shown(None if told is None else 100 * (told - paid), "+.1f"),
                    shown(profit["value"], "+.1%"), span(profit, "+.1%")])
            if decides:
                lines += [[script.LABELS[choice], shown(told["value"], "+.1%"), span(told, "+.1%")]
                          for choice, told in scores["profit_gains"].items()]
            assert cells(text, config.MODEL_NAMES[kind] + (
                ", which decides" if decides else ", only reported")) == lines
        assert cells(text, "Random forest, each seed") == [
            [script.LABELS[choice], str(seed), str(one["purchases"]), str(one["events"]),
             shown(one["share_paid"], ".1%"), shown(one["average_forecast"], ".1%"),
             shown(one["profit_per_dollar"], "+.1%")]
            for choice, seeds in part["scores"][_FOREST]["seeds"].items()
            for seed, one in enumerate(seeds, 1)]
        assert cells(text, "Random forest, cash replay") == [
            [script.LABELS[choice], *(f"${value:,.0f}" for value in (
                sum(ends) / len(ends), min(ends), max(ends)))]
            for choice, ends in part["cash"].items()]
    for title, part in (("", saved), (", without the first hour", saved["without_first_hour"])):
        for name, told in part["k_checks"].items():
            line = [name + title, str(told["purchases"]), shown(told["share_paid"], ".1%"),
                    *(f"{shown(one['value'], form)} ({span(one, form)})" for one, form in (
                        (told["profit"], "+.1%"), *((told["gains"][choice], "+.4f")
                                                    for choice in script.LABELS
                                                    if choice != "hour")))]
            assert f"\n| {' | '.join(line)} |\n" in checks


@pytest.mark.parametrize("choice, seed", [
    *((choice, 0) for choice in script.LABELS),
    # Each later seed once, for a version trained with all five
    ("hour", 1), ("pair_planned", 2), ("pair_capped", 3), ("pair_leaf", 4)])
def test_each_version_and_seed_is_the_bot_s_own_training(small_run, tmp_path, monkeypatch,
                                                         choice, seed):
    """A version gives the forecasts the bot's own training keeps with its way of counting rows
    and its seed, and no other version's or seed's random forest gives the same."""
    models = tmp_path / "models"
    monkeypatch.setattr(config, "MODEL_ROW_WEIGHTS", choice)
    monkeypatch.setattr(config, "MODEL_SEED", config.MODEL_SEED + seed)
    model_lab.train(small_run["source"], models, log_file=tmp_path / "log")
    conn = pair_db.open_read_only(small_run["source"])
    db = model_lab._read_database(conn, small_run["source"])
    conn.close()
    # In March every row is kept, so their weights differ; in April the row limit decides
    files = sorted((small_run["folder"] / "forecasts").glob("*.npz"))
    assert [file.stem for file in files] == ["2026-03", "2026-04"]
    months = []
    for file in files:
        with np.load(file) as held:
            months.append({name: held[name] for name in held.files})
        assert len(months[-1]["ts"]) > 200
    kept = sqlite3.connect(f"{(models / config.MODEL_PREDICTIONS_FILENAME).as_uri()}?mode=ro",
                           uri=True)
    # Only the random forest is trained with the later seeds
    for kind in config.MODEL_KINDS if seed == 0 else (_FOREST,):
        told = {(a, b, ts): p for a, b, ts, p in kept.execute(
            "SELECT ticker_a, ticker_b, ts, p FROM forecasts WHERE kind = ?", (kind,))}
        # A larger leaf changes only the random forest, so F's others are B's
        source = "pair_planned" if (kind != _FOREST and choice == "pair_leaf") else choice
        for month in months:
            # The two ask the model about different numbers of rows at once, and on some
            # processors that changes how a forecast's last digits are rounded
            np.testing.assert_allclose(
                month[f"forecast|{kind}|{source}|{seed}"],
                [told[(db.ticker_a[pair], db.ticker_b[pair], ts)]
                 for pair, ts in zip(month["pair"].tolist(), month["ts"].tolist(), strict=True)],
                rtol=0, atol=_ROUNDING)
    kept.close()
    # Every other forest is further away than rounding could take it
    mine = f"forecast|{_FOREST}|{choice}|{seed}"
    others = [name for name in months[-1]
              if name.startswith(f"forecast|{_FOREST}|") and name != mine]
    assert len(others) == 21
    assert all(np.abs(months[-1][mine] - months[-1][other]).max() > 1_000 * _ROUNDING
               for other in others)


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
    # A month whose file was cut in half, then every month once a setting changes
    april = folder / "forecasts" / "2026-04.npz"
    whole = april.read_bytes()
    april.write_bytes(whole[:len(whole) // 2])
    assert script.main(command) == 0 and trained == [date(2026, 4, 1)]
    trained.clear()
    monkeypatch.setattr(config, "MODEL_PAIR_ROW_CAP", 5)
    assert script.main(command) == 0 and trained == [date(2026, 3, 1), date(2026, 4, 1)]
    # Nor is anything else that is not a month's file read as one
    april.write_bytes(b"cut short")
    assert script.kept_lines(april, "any") is None


def test_a_month_that_cannot_be_trained_stops_the_test(small_run, tmp_path, monkeypatch, capsys):
    """And no earlier run's answer is left standing beside it; what can be used again stays."""
    folder = tmp_path / "test"
    shutil.copytree(small_run["folder"], folder)
    monkeypatch.setattr(config, "MODEL_WEIGHT_TEST_DIR", folder)

    def refuse(*args, **kwargs):
        """A month whose rows all have one outcome."""
        raise model_lab._Untrainable("every one of its rows is of a pair that paid")

    monkeypatch.setattr(model_lab, "_training_set", refuse)
    # Another setting, so every month has to be trained again
    monkeypatch.setattr(config, "MODEL_PAIR_ROW_CAP", 5)
    assert script.main(["--db", str(small_run["source"]), "--settings",
                        str(small_run["settings"]), "--workers", "1"]) == 1
    assert "Stopped: March 2026, A. Today: every one of its rows" in capsys.readouterr().out
    assert {path.name for path in folder.iterdir()} == {
        "pair_data.sqlite", "forecasts", "settings.json", "test.log"}
    assert len(list((folder / "forecasts").iterdir())) == 2


def test_a_database_or_settings_it_cannot_read_stop_it(small_run, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "MODEL_WEIGHT_TEST_DIR", tmp_path / "test")
    settings = str(small_run["settings"])
    assert script.main(["--db", str(tmp_path / "none.sqlite"), "--settings", settings]) == 1
    assert "no pair database" in capsys.readouterr().out
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    assert script.main(["--db", str(small_run["source"]), "--settings", str(bad)]) == 1
    assert "Stopped: " in capsys.readouterr().out
