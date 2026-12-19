"""
File: test_pair_features.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Tests for pair_features.py, the names of the pair database's columns,
    their plain meanings and the one definition of how each is computed.

    The names and meanings: the hourly table's columns, written out here in
    full and in order; the list of columns a model may read, which never
    holds the pair's number or hour, a ticker, an outcome, a time or how long
    the pair lasted; the one-hot name check, which refuses any name that is
    not lower-case letters, digits and underscores starting with a letter,
    names another column, or repeats; and the meanings, one plain sentence or
    more for every column, built from config's values rather than typed.

    The computing functions: every hourly column worked out by hand on two
    contracts of about ten candles each; no hourly row ever reads a candle
    that ended after its hour (every later candle replaced with garbage
    leaves the row unchanged); the 168-hour limit on a quote's age (a candle
    168 hours old is read, one a second older is not, and the earlier end of
    a movement has its own limit); a quiet market's volumes; how each field
    of a candle is read, and what a hand-built LegHistory must hold; a real
    1-cent YES bid against no bid; each rule of the buyable flag and its
    edges, and that a missing value never reads as buyable; the hours a pair
    has rows for, including a pair whose contract B closes first; the test
    database's rows (tests/pair_data_fixture.py), which snapshot_columns
    matches value for value; the volume rule against the depth model's
    (depth_model.volume_24h) on random candles, and each window's sum exact
    however large the volumes before it; the moment a stated deadline ends,
    across daylight-saving changes; the order of two stated deadlines
    against scanner.same_event_ladder on every ladder fixture of
    tests/test_scanner.py; the pair facts, the one-hot values, the labels a
    contract is filed under (contract_labels) and what a pair paid; what
    snapshot_columns returns and refuses; the buyable quote
    range (config.PAIR_FEATURE_QUOTE_RANGE) against the prices the
    backtest's entry step writes out, the floor the candle fetch writes out
    and the fetch's NO-ask cap (config.CANDLE_NO_ASK_CEILING); and the
    module's package imports (config, historical and scanner only).

Dependencies:
    Imports kalshi_betting.config, pair_features, pair_db (the one-hot
    column type and kinds), scanner (the shared deadline order and the live
    finder's deadline reader), historical (its usable YES ask rule, and its
    source, read for the NO ask range), backtester (its source only, read for
    the entry step's YES ask range), depth_model (its volume rule, to check this
    module's against it) and tests/pair_data_fixture.py (the test database).
    The meanings' coverage of every real table and view is tested on the
    test database in tests/test_pair_db.py.

Notes:
    SNAPSHOT_COLUMNS is pinned literally below: a change to the hourly
    table's columns or their order fails here, and also needs a new
    config.PAIR_DATA_FORMAT. Hand-computed prices are compared with
    pytest.approx, since sums such as 0.45 - 0.30 carry the usual float
    rounding; counts, ages and hours are compared exactly.
"""
import ast
import inspect
import math
import os
import random
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from kalshi_betting import (
    backtester,
    config,
    depth_model,
    historical,
    pair_db,
    pair_features,
    scanner,
)

from . import pair_data_fixture as fx

# The hourly table's columns after (pair_id, ts), in table order
_SNAPSHOT_COLUMNS = (
    "a_yes_ask", "a_yes_bid", "a_no_ask", "b_yes_ask", "b_yes_bid", "b_no_ask",
    "a_quote_age_h", "b_quote_age_h",
    "ask_spread", "bid_spread", "mid_spread", "gate_mid_spread",
    "cost", "fee", "break_even",
    "a_width", "b_width",
    "a_mid_chg_1h", "a_mid_chg_1d", "a_mid_chg_1w", "a_mid_chg_1m",
    "b_mid_chg_1h", "b_mid_chg_1d", "b_mid_chg_1w", "b_mid_chg_1m",
    "mid_spread_chg_1h", "mid_spread_chg_1d", "mid_spread_chg_1w", "mid_spread_chg_1m",
    "ask_spread_chg_1h", "ask_spread_chg_1d", "ask_spread_chg_1w", "ask_spread_chg_1m",
    "bid_spread_chg_1h", "bid_spread_chg_1d", "bid_spread_chg_1w", "bid_spread_chg_1m",
    "a_volume_1h", "a_volume_1d", "a_volume_1w", "a_volume_1m",
    "b_volume_1h", "b_volume_1d", "b_volume_1w", "b_volume_1m",
    "a_open_interest", "b_open_interest",
    "a_hours_to_deadline", "b_hours_to_deadline",
    "buyable",
)

# Columns a model must never read: the pair's number and hour, the tickers,
# the outcomes, the times and how long the pair lasted (any could give the
# outcome away), and the category and tag text the one-hot columns stand for
NEVER_MODEL_INPUTS = frozenset({
    "pair_id", "ts", "ticker", "ticker_a", "ticker_b", "event_ticker", "series",
    "result", "resolved_yes", "a_resolved_yes", "b_resolved_yes", "pair_paid", "impossible",
    "label_known_ts", "open_ts", "close_ts", "settlement_ts",
    "first_ts", "last_ts", "hours",
    "category", "tags", "a_category", "b_category", "a_tags", "b_tags",
    "title", "a_title", "b_title", "event_title", "subtitle", "group_key",
})

_ONEHOT = ("a_cat_crypto", "a_tag_btc", "b_cat_crypto", "b_tag_btc")


class TestSnapshotColumns:
    """The hourly table's columns, their order and where their names come from."""

    def test_the_columns_written_out(self):
        assert pair_features.SNAPSHOT_COLUMNS == _SNAPSHOT_COLUMNS
        assert len(set(_SNAPSHOT_COLUMNS)) == len(_SNAPSHOT_COLUMNS) == 50

    def test_the_window_names_follow_config_s_windows(self, monkeypatch):
        # The movement and volume names are built from config's window
        # suffixes, in that tuple's order: two windows give two of each
        monkeypatch.setattr(config, "PAIR_FEATURE_WINDOWS", (("2h", 7_200), ("3d", 259_200)))
        rebuilt = pair_features._snapshot_columns()
        assert [name for name in rebuilt if name.startswith("a_mid_chg_")] == [
            "a_mid_chg_2h", "a_mid_chg_3d"]
        assert [name for name in rebuilt if "_volume_" in name] == [
            "a_volume_2h", "a_volume_3d", "b_volume_2h", "b_volume_3d"]
        assert len(rebuilt) == 50 - 7 * 2

    def test_no_snapshot_column_is_a_never_input(self):
        assert not NEVER_MODEL_INPUTS & set(pair_features.SNAPSHOT_COLUMNS)


class TestModelInputColumns:
    """The columns a model may read: never an outcome, a ticker, a time or a lifetime."""

    def test_the_order(self):
        assert pair_features.model_input_columns(_ONEHOT) == (
            _SNAPSHOT_COLUMNS + ("ladder", "gap_days") + _ONEHOT)
        # The one-hot names keep the order given
        assert pair_features.model_input_columns(reversed(_ONEHOT))[-4:] == tuple(
            reversed(_ONEHOT))
        assert pair_features.model_input_columns(()) == _SNAPSHOT_COLUMNS + ("ladder", "gap_days")

    def test_it_never_holds_a_column_that_could_give_the_outcome_away(self):
        for onehot in ((), _ONEHOT):
            assert not NEVER_MODEL_INPUTS & set(pair_features.model_input_columns(onehot))

    def test_every_listed_column_has_a_meaning_or_is_one_hot(self):
        for name in pair_features.model_input_columns(_ONEHOT):
            assert name in pair_features.COLUMN_MEANINGS or name in _ONEHOT, name

    @pytest.mark.parametrize("bad", [
        "A_cat_crypto",           # upper case
        "a cat",                  # a space
        'a_cat_"x',               # a double quote
        "a_cat_x'",               # a single quote
        "a_cat_x;drop",           # a semicolon
        "a-cat",                  # a hyphen
        "",                       # empty
        "1_cat",                  # starts with a digit
        "_cat",                   # starts with an underscore
        "a_cat_é",                # a letter outside a to z
        "pair_id", "ts", "ladder", "gap_days", "a_yes_ask", "buyable",  # other columns
        "pair_paid", "ticker_a", "label", "key",                        # ... of any table
        "rowid", "oid",           # SQLite's own row number
        None, 1,                  # not a string
    ])
    def test_a_bad_one_hot_name_is_refused(self, bad):
        with pytest.raises(ValueError):
            pair_features.model_input_columns(("a_cat_crypto", bad))
        with pytest.raises(ValueError):
            pair_features.checked_onehot_names([bad])

    def test_a_repeated_one_hot_name_is_refused(self):
        with pytest.raises(ValueError, match="twice"):
            pair_features.model_input_columns(("a_cat_crypto", "a_tag_btc", "a_cat_crypto"))

    def test_a_bare_string_is_refused_not_read_letter_by_letter(self):
        with pytest.raises(ValueError, match="collection"):
            pair_features.checked_onehot_names("a_cat_crypto")

    def test_good_names_come_back_in_order(self):
        assert pair_features.checked_onehot_names(iter(_ONEHOT)) == _ONEHOT
        assert pair_features.checked_onehot_names(["a_tag_2024_election"]) == (
            "a_tag_2024_election",)


class TestColumnMeanings:
    """One plain meaning per column, built from config's values."""

    def test_every_snapshot_column_and_every_pair_input_has_one(self):
        for name in (*_SNAPSHOT_COLUMNS, *pair_features.PAIR_INPUT_COLUMNS):
            assert name in pair_features.COLUMN_MEANINGS, name

    def test_each_is_a_plain_sentence(self):
        for name, meaning in pair_features.COLUMN_MEANINGS.items():
            assert isinstance(meaning, str) and meaning.strip() == meaning, name
            assert meaning[0].isupper() or meaning[0].isdigit(), name
            assert meaning.endswith("."), name
            assert "  " not in meaning, name

    def test_the_figures_come_from_config(self):
        meanings = pair_features.COLUMN_MEANINGS
        # The quote age limit and the candles' highest NO ask, as config sets them
        assert f"{config.PAIR_FEATURE_MAX_CARRY_HOURS} hours (7 days)" in meanings[
            "a_quote_age_h"]
        assert f"${config.CANDLE_NO_ASK_CEILING:.2f} when nobody bids YES" in meanings[
            "b_no_ask"]
        assert f"${config.CANDLE_NO_ASK_CEILING:.2f}" in meanings["gate_mid_spread"]
        # The range both YES asks of a buyable pair lie in, and the range a NO
        # ask is read in
        low, high = config.PAIR_FEATURE_QUOTE_RANGE
        assert f"both YES asks lie between ${low:.2f} and ${high:.2f}" in meanings["buyable"]
        assert f"outside ${low:.2f} to ${high:.2f}" in meanings["a_no_ask"]
        # The quote age limit again, at both ends of a movement
        assert f"none more than {config.PAIR_FEATURE_MAX_CARRY_HOURS} hours old" in meanings[
            "bid_spread_chg_1w"]
        # Each window's length in words
        assert "over the last hour" in meanings["a_mid_chg_1h"]
        assert "over the last day" in meanings["mid_spread_chg_1d"]
        assert "over the last 7 days" in meanings["ask_spread_chg_1w"]
        assert "over the last 30 days" in meanings["b_volume_1m"]

    def test_the_outcome_meanings_name_the_three_cells_and_the_impossible_one(self):
        paid = pair_features.COLUMN_MEANINGS["pair_paid"]
        assert "1 when it paid $1" in paid and "0 when it paid $0" in paid
        assert "NULL" in paid and "A YES with B NO" in paid
        assert "never from the market's recorded close" in pair_features.COLUMN_MEANINGS[
            "a_hours_to_deadline"]
        # ... and names the moment deadline_end_ts gives
        assert "00:00 UTC on the day after the last day the deadline includes" in (
            pair_features.COLUMN_MEANINGS["b_hours_to_deadline"])

    @pytest.mark.parametrize(("seconds", "words"), [
        (3_600, "hour"), (7_200, "2 hours"), (86_400, "day"), (604_800, "7 days"),
        (2_592_000, "30 days"), (90, "90 seconds")])
    def test_window_words(self, seconds, words):
        assert pair_features._window_words(seconds) == words


# ---------------------------------------------------------------------------
# The computing functions
# ---------------------------------------------------------------------------

_HOUR = 3_600
# The start of the hand-computed fixture: 2025-01-01 00:00 UTC, in Unix seconds
_T0 = 1_735_689_600
# The hour every column is worked out at by hand: 744 hours (31 days) later,
# 2025-02-01 00:00 UTC
_H = _T0 + 744 * _HOUR


def _candle(ts: int, ask, bid, volume, oi, *, no_ask=None) -> dict:
    """
    Make one candle as historical.fetch_candlesticks stores it.

    Args:
        ts (int): Its end, Unix seconds.
        ask: Its "yes_ask_close".
        bid: Its "yes_bid_close" (0.0 when nobody bids YES).
        volume: Its "volume".
        oi: Its "open_interest".
        no_ask: Its "no_ask_close"; by default what the fetch stores: 1 minus
            a usable bid, held to 0.01-0.99, and 0.99 for no bid.

    Returns:
        dict: The candle.
    """
    if no_ask is None:
        usable = isinstance(bid, float) and 0.0 <= bid < 1.0
        no_ask = max(0.01, min(0.99, 1.0 - bid)) if usable else 0.99
    return {"ts": ts, "yes_ask_close": ask, "yes_bid_close": bid, "no_ask_close": no_ask,
            "volume": volume, "open_interest": oi}


def _at(offset_hours: int) -> int:
    """
    A moment of the hand-computed fixture.

    Args:
        offset_hours (int): Hours after _T0.

    Returns:
        int: Unix seconds.
    """
    return _T0 + offset_hours * _HOUR


# Contract A's ten candles: (hours after _T0, YES ask, YES bid, NO ask as
# stored, volume, open interest). The candle at 730 gives no volume
_HAND_A = [
    _candle(_at(h), ask, bid, vol, oi, no_ask=no)
    for h, ask, bid, no, vol, oi in (
        (0, 0.10, 0.08, 0.92, 5, 100), (20, 0.12, 0.10, 0.90, 7, 110),
        (100, 0.15, 0.13, 0.87, 9, 120), (400, 0.18, 0.16, 0.84, 11, 130),
        (570, 0.20, 0.18, 0.82, 13, 140), (600, 0.22, 0.20, 0.80, 15, 150),
        (700, 0.24, 0.22, 0.78, 17, 160), (730, 0.26, 0.24, 0.76, None, 170),
        (742, 0.28, 0.26, 0.74, 19, 180), (744, 0.30, 0.28, 0.72, 21, 190))]
# Contract B's ten candles; the one at 745 ends after _H and must never be
# read for _H
_HAND_B = [
    _candle(_at(h), ask, bid, vol, oi, no_ask=no)
    for h, ask, bid, no, vol, oi in (
        (10, 0.20, 0.17, 0.83, 2, 50), (22, 0.21, 0.19, 0.81, 3, 55),
        (300, 0.26, 0.23, 0.77, 4, 60), (575, 0.30, 0.27, 0.73, 5, 65),
        (650, 0.33, 0.30, 0.70, 6, 70), (719, 0.36, 0.33, 0.67, 7, 75),
        (735, 0.39, 0.36, 0.64, 8, 80), (741, 0.42, 0.38, 0.62, 9, 85),
        (743, 0.45, 0.41, 0.59, 10, 90), (745, 0.99, 0.98, 0.02, 1_000, 9_999))]
# Contract A's stated deadline, Feb 14, 2025, ends at 2025-02-15 00:00 UTC,
# 14 days (336 hours) after _H; B's, Mar 31, 2025, ends at 2025-04-01 00:00
# UTC, 28 + 31 = 59 days (1,416 hours) after _H
_HAND_DEADLINES = (date(2025, 2, 14), date(2025, 3, 31))


def _columns(a_candles, b_candles, hours, *, deadlines=_HAND_DEADLINES,
             multipliers=(1.0, 1.0)) -> dict:
    """
    Work out every hourly column of a pair from its candles.

    Args:
        a_candles (list[dict]): Contract A's candles.
        b_candles (list[dict]): Contract B's candles.
        hours: The hours, Unix seconds.
        deadlines (tuple[date, date]): The two stated deadlines.
        multipliers (tuple[float, float]): The two fee multipliers.

    Returns:
        dict[str, np.ndarray]: snapshot_columns' answer.
    """
    return pair_features.snapshot_columns(
        pair_features.leg_history(a_candles), pair_features.leg_history(b_candles),
        np.asarray(hours, dtype=np.int64),
        deadline_a_ts=pair_features.deadline_end_ts(deadlines[0]),
        deadline_b_ts=pair_features.deadline_end_ts(deadlines[1]),
        fee_multiplier_a=multipliers[0], fee_multiplier_b=multipliers[1])


def _row(columns: dict, i: int = 0) -> dict:
    """
    One hour's values from snapshot_columns' answer, missing values as None.

    Args:
        columns (dict): snapshot_columns' answer.
        i (int): The hour's position.

    Returns:
        dict: Column name to a float, an int (buyable) or None.
    """
    row = {}
    for name, values in columns.items():
        value = values[i].item()
        row[name] = None if isinstance(value, float) and math.isnan(value) else value
    return row


class TestHandComputed:
    """Every hourly column, worked out by hand on two contracts of ten candles each."""

    def test_every_column_at_one_hour(self):
        # The fee below is the bot's 7% taker fee rate
        assert config.TAKER_FEE_RATE == 0.07
        row = _row(_columns(_HAND_A, _HAND_B, [_H]))
        # At _H, A's latest candle is its own at _H (age 0) and B's the one
        # at 743 (age 1 hour): B's candle at 745 ends after _H and is not read
        quotes = {
            "a_yes_ask": 0.30, "a_yes_bid": 0.28, "a_no_ask": 0.72,
            "b_yes_ask": 0.45, "b_yes_bid": 0.41, "b_no_ask": 0.59,
            # B minus A: 0.45 - 0.30, 0.41 - 0.28, and mid B 0.43 - mid A 0.29
            "ask_spread": 0.15, "bid_spread": 0.13, "mid_spread": 0.14,
            # On the stored NO asks: (0.45 - 0.30) - ((0.45 + 0.59) - (0.30 + 0.72)) / 2
            "gate_mid_spread": 0.14,
            # 0.30 + 0.59; 0.07 * (0.30 * 0.70 + 0.59 * 0.41) = 0.07 * 0.4519;
            # 0.89 + 0.031633
            "cost": 0.89, "fee": 0.031633, "break_even": 0.921633,
            # 0.30 - 0.28 and 0.45 - 0.41
            "a_width": 0.02, "b_width": 0.04,
            # The mids one window earlier, each from that moment's own candles:
            #   743 h: A's candle at 742 (mid 0.27), B's at 743 (mid 0.43)
            #   720 h (a day): A's at 700 (0.23), B's at 719 (0.345)
            #   576 h (7 days): A's at 570 (0.19), B's at 575 (0.285)
            #   24 h (30 days): A's at 20 (0.11), B's at 22 (0.20)
            "a_mid_chg_1h": 0.02, "a_mid_chg_1d": 0.06, "a_mid_chg_1w": 0.10,
            "a_mid_chg_1m": 0.18,
            "b_mid_chg_1h": 0.0, "b_mid_chg_1d": 0.085, "b_mid_chg_1w": 0.145,
            "b_mid_chg_1m": 0.23,
            # mid_spread then: 0.16, 0.115, 0.095, 0.09
            "mid_spread_chg_1h": -0.02, "mid_spread_chg_1d": 0.025,
            "mid_spread_chg_1w": 0.045, "mid_spread_chg_1m": 0.05,
            # ask_spread then: 0.17, 0.12, 0.10, 0.09
            "ask_spread_chg_1h": -0.02, "ask_spread_chg_1d": 0.03,
            "ask_spread_chg_1w": 0.05, "ask_spread_chg_1m": 0.06,
            # bid_spread then: 0.15, 0.11, 0.09, 0.09
            "bid_spread_chg_1h": -0.02, "bid_spread_chg_1d": 0.02,
            "bid_spread_chg_1w": 0.04, "bid_spread_chg_1m": 0.04,
        }
        exact = {
            "a_quote_age_h": 0.0, "b_quote_age_h": 1.0,
            # A's candles ending in (743, 744]: 744 (21). In (720, 744]: 730
            # (no volume, skipped), 742 (19), 744 (21). In (576, 744]: 600,
            # 700, 742, 744 = 15 + 17 + 19 + 21. In (24, 744]: 100, 400, 570,
            # 600, 700, 742, 744 = 9 + 11 + 13 + 15 + 17 + 19 + 21
            "a_volume_1h": 21.0, "a_volume_1d": 40.0, "a_volume_1w": 72.0,
            "a_volume_1m": 105.0,
            # B has no candle in (743, 744] but earlier ones: 0. In (720, 744]:
            # 735, 741, 743 = 8 + 9 + 10. In (576, 744]: 650 to 743 = 6 + 7 +
            # 8 + 9 + 10. In (24, 744]: 300 to 743 = 4 + 5 + 6 + 7 + 8 + 9 + 10
            "b_volume_1h": 0.0, "b_volume_1d": 27.0, "b_volume_1w": 40.0,
            "b_volume_1m": 49.0,
            # From the same candles as the quotes
            "a_open_interest": 190.0, "b_open_interest": 90.0,
            # 14 days and 59 days to the two deadlines' ends
            "a_hours_to_deadline": 336.0, "b_hours_to_deadline": 1_416.0,
            # Both quotes there, YES asks within $0.01-$0.99, neither crossed
            # (0.30 + 0.72 and 0.45 + 0.59 are at least $1), gate 0.14 > 0,
            # break-even 0.921633 < $1
            "buyable": 1,
        }
        assert set(quotes) | set(exact) == set(pair_features.SNAPSHOT_COLUMNS)
        assert not set(quotes) & set(exact)
        for name, want in quotes.items():
            assert row[name] == pytest.approx(want, abs=1e-12), name
        for name, want in exact.items():
            assert row[name] == want, name
        assert type(row["buyable"]) is int

    def test_each_leg_is_charged_its_own_fee_multiplier(self):
        # A at half the fee, B at the full fee: 0.07 * (0.5 * 0.21 + 0.2419);
        # the other way round would give 0.07 * (0.21 + 0.5 * 0.2419)
        row = _row(_columns(_HAND_A, _HAND_B, [_H], multipliers=(0.5, 1.0)))
        assert row["fee"] == pytest.approx(0.024283, abs=1e-12)
        assert row["break_even"] == pytest.approx(0.89 + 0.024283, abs=1e-12)
        row = _row(_columns(_HAND_A, _HAND_B, [_H], multipliers=(1.0, 0.5)))
        assert row["fee"] == pytest.approx(0.0231665, abs=1e-12)


def _same(left: np.ndarray, right: np.ndarray) -> bool:
    """
    Whether two arrays hold the same values, NaN matching NaN.

    Args:
        left (np.ndarray): One array.
        right (np.ndarray): The other.

    Returns:
        bool: True when equal.
    """
    return np.array_equal(left, right, equal_nan=True)


class TestNoCandleFromAfterTheHour:
    """A row never reads a candle that ended after its hour."""

    @staticmethod
    def _garbage_after(candles: list[dict], hour: int, rng: random.Random) -> list[dict]:
        """
        Replace every candle that ended after hour with garbage, and add more.

        Args:
            candles (list[dict]): The candles.
            hour (int): Unix seconds.
            rng (random.Random): The source of garbage.

        Returns:
            list[dict]: The candles up to hour as they were, then garbage.
        """
        def junk(ts: int) -> dict:
            """
            One garbage candle ending at ts.

            Args:
                ts (int): Its end, Unix seconds.

            Returns:
                dict: A candle of random, often unusable, values.
            """
            return {"ts": ts, "yes_ask_close": rng.choice([0.5, 0.01, 0.99, None, "x"]),
                    "yes_bid_close": rng.choice([0.4, 0.0, 0.98, None]),
                    "no_ask_close": rng.choice([0.6, 0.01, 0.99, None]),
                    "volume": rng.choice([10_000, 0, None, float("nan")]),
                    "open_interest": rng.choice([1e6, 0, None])}
        kept = [c for c in candles if c["ts"] <= hour]
        replaced = [junk(c["ts"]) for c in candles if c["ts"] > hour]
        added = [junk(hour + rng.randint(1, 900 * _HOUR)) for _ in range(5)]
        return kept + replaced + added

    def test_garbage_after_the_hour_changes_nothing(self):
        rng = random.Random(20261216)
        hours = list(range(_at(10), _at(760), _HOUR))
        whole = _columns(_HAND_A, _HAND_B, hours)
        for hour in (_at(10), _at(23), _at(575), _at(719), _at(742), _at(743), _H, _at(745)):
            i = hours.index(hour)
            for _ in range(3):
                mutated = _columns(self._garbage_after(_HAND_A, hour, rng),
                                   self._garbage_after(_HAND_B, hour, rng), [hour])
                for name in pair_features.SNAPSHOT_COLUMNS:
                    assert _same(mutated[name], whole[name][i:i + 1]), (hour, name)

    def test_a_candle_ending_exactly_at_the_hour_is_read(self):
        # "At or before": A's candle at _H is A's quote at _H
        assert _row(_columns(_HAND_A, _HAND_B, [_H]))["a_yes_ask"] == 0.30
        # ... and one second earlier it is not yet: A's candle at 742 is read
        assert _row(_columns(_HAND_A, _HAND_B, [_H - 1]))["a_yes_ask"] == 0.28


class TestCarryLimit:
    """A quote is carried forward at most config.PAIR_FEATURE_MAX_CARRY_HOURS."""

    _LIMIT = config.PAIR_FEATURE_MAX_CARRY_HOURS * _HOUR

    def test_a_candle_168_hours_old_is_read_and_one_a_second_older_is_not(self):
        assert config.PAIR_FEATURE_MAX_CARRY_HOURS == 168
        a = [_candle(_T0, 0.30, 0.28, 5, 100)]
        b = [_candle(_T0, 0.45, 0.41, 5, 90)]
        columns = _columns(a, b, [_T0 + self._LIMIT, _T0 + self._LIMIT + 1])
        at_limit, past = _row(columns, 0), _row(columns, 1)
        assert at_limit["a_yes_ask"] == 0.30 and at_limit["b_no_ask"] == pytest.approx(0.59)
        assert at_limit["a_quote_age_h"] == 168.0 and at_limit["buyable"] == 1
        # Past the limit every quote, the open interest and everything built
        # from them are missing; the age still says how old the candle is
        built = ("a_yes_ask", "a_yes_bid", "a_no_ask", "b_yes_ask", "b_yes_bid", "b_no_ask",
                 "a_open_interest", "b_open_interest", "ask_spread", "bid_spread",
                 "mid_spread", "gate_mid_spread", "cost", "fee", "break_even",
                 "a_width", "b_width", "a_mid_chg_1h", "mid_spread_chg_1h")
        for name in built:
            assert at_limit[name] is not None, name
            assert past[name] is None, name
        assert past["a_quote_age_h"] == (self._LIMIT + 1) / _HOUR
        assert past["buyable"] == 0
        # The volume is not a quote: the candle is still in the 30-day window
        assert past["a_volume_1m"] == 5.0 and past["a_volume_1d"] == 0.0

    def test_the_earlier_end_of_a_movement_has_its_own_limit(self):
        # At 500 h A's quote is fresh. Seven days earlier, at 332 h, its
        # latest candle is the one at 200 h, 132 hours old then (though 300
        # at 500 h): read, so the week's movement is there
        b = [_candle(_at(h), 0.60, 0.58, 1, 1) for h in (0, 150, 300, 499)]
        a = [_candle(_at(200), 0.20, 0.18, 1, 1), _candle(_at(500), 0.30, 0.28, 1, 1)]
        row = _row(_columns(a, b, [_at(500)]))
        assert row["a_mid_chg_1w"] == pytest.approx(0.29 - 0.19)
        # With that candle at 163 h instead, it is 169 hours old at 332 h:
        # past the limit there, so the week's movement is missing
        a = [_candle(_at(163), 0.20, 0.18, 1, 1), _candle(_at(500), 0.30, 0.28, 1, 1)]
        row = _row(_columns(a, b, [_at(500)]))
        assert row["a_mid_chg_1w"] is None and row["mid_spread_chg_1w"] is None
        assert row["a_yes_ask"] == 0.30


class TestQuietMarket:
    """A contract nobody trades: its volumes and quotes."""

    def test_no_candle_yet_then_one_then_none_in_the_window(self):
        a = [_candle(_T0, 0.30, 0.28, 0, 100)]
        b = [_candle(_T0 - 10 * _HOUR, 0.45, 0.41, 3, 90)]
        columns = _columns(a, b, [_T0 - _HOUR, _T0, _T0 + 2 * _HOUR, _T0 + 25 * _HOUR])
        before, at, later, next_day = (_row(columns, i) for i in range(4))
        # Before A's first candle: no volume at all (and no quote, no age)
        for suffix, _seconds in config.PAIR_FEATURE_WINDOWS:
            assert before[f"a_volume_{suffix}"] is None, suffix
        assert before["a_yes_ask"] is None and before["a_quote_age_h"] is None
        # Its candle says 0 contracts traded: a real 0, not missing
        assert at["a_volume_1h"] == 0.0 and at["a_volume_1m"] == 0.0
        # Two hours on, no candle in the last hour but an earlier one: 0, and
        # the quote is carried, two hours old
        assert later["a_volume_1h"] == 0.0 and later["a_yes_ask"] == 0.30
        assert later["a_quote_age_h"] == 2.0
        # A day and an hour on, nothing in the last day either
        assert next_day["a_volume_1d"] == 0.0 and next_day["a_volume_1w"] == 0.0
        # B traded 3 contracts 10 hours before _T0: in its day, not its hour
        assert at["b_volume_1h"] == 0.0 and at["b_volume_1d"] == 3.0

    def test_a_window_whose_candles_give_no_volume_is_missing(self):
        a = [_candle(_T0, 0.30, 0.28, 4, 100), _candle(_T0 + _HOUR, 0.30, 0.28, None, 100)]
        row = _row(_columns(a, a, [_T0 + _HOUR]))
        # The hour's one candle gives no volume; the day still has the 4
        assert row["a_volume_1h"] is None and row["a_volume_1d"] == 4.0


class TestOneCentBid:
    """A real 1-cent YES bid is kept; a bid of $0 means nobody bids."""

    def test_a_one_cent_bid_against_no_bid(self):
        b = [_candle(_T0, 0.45, 0.41, 1, 1)]
        # Both candles store the NO ask at $0.99: 1 - 0.01, or no bid
        one_cent = _row(_columns([_candle(_T0, 0.05, 0.01, 1, 1)], b, [_T0]))
        no_bid = _row(_columns([_candle(_T0, 0.05, 0.0, 1, 1)], b, [_T0]))
        assert one_cent["a_no_ask"] == no_bid["a_no_ask"] == 0.99
        assert one_cent["a_yes_bid"] == 0.01 and no_bid["a_yes_bid"] is None
        assert one_cent["a_width"] == pytest.approx(0.04)
        # Mid A 0.03 and mid B 0.43
        assert one_cent["mid_spread"] == pytest.approx(0.40)
        assert one_cent["bid_spread"] == pytest.approx(0.40)
        for name in ("a_width", "mid_spread", "bid_spread"):
            assert no_bid[name] is None, name
        # The Kelly gate reads the stored NO ask either way:
        # (0.45 - 0.05) - ((0.45 + 0.59) - (0.05 + 0.99)) / 2
        assert one_cent["gate_mid_spread"] == no_bid["gate_mid_spread"]
        assert no_bid["gate_mid_spread"] == pytest.approx(0.40)


class TestLegHistory:
    """One contract's candles read into arrays, field by field."""

    def test_it_sorts_drops_unreadable_times_and_keeps_the_later_of_two(self):
        leg = pair_features.leg_history([
            _candle(_at(2), 0.30, 0.28, 1, 1),
            {"ts": None, "yes_ask_close": 0.5},
            {"ts": "1735689600", "yes_ask_close": 0.5},      # text
            {"ts": _T0 + 0.5, "yes_ask_close": 0.5},         # not whole
            {"ts": True, "yes_ask_close": 0.5},
            {"ts": float("inf"), "yes_ask_close": 0.5},
            {"yes_ask_close": 0.5},                          # no time
            "not a candle",
            _candle(_at(0), 0.10, 0.08, 1, 1),
            _candle(_at(1), 0.20, 0.18, 1, 1),
            # A second candle ending at 1 h: the later one in the list is kept
            _candle(_at(1), 0.25, 0.23, 2, 2),
            _candle(float(_at(3)), 0.35, 0.33, 1, 1),        # a whole float
        ])
        assert leg.ts.tolist() == [_at(0), _at(1), _at(2), _at(3)]
        assert leg.ts.dtype == np.int64
        assert leg.yes_ask.tolist() == [0.10, 0.25, 0.30, 0.35]
        assert leg.volume.tolist() == [1.0, 2.0, 1.0, 1.0]

    def test_the_arrays_cannot_be_changed(self):
        leg = pair_features.leg_history([_candle(_T0, 0.30, 0.28, 1, 1)])
        with pytest.raises(ValueError):
            leg.yes_ask[0] = 0.5
        with pytest.raises(AttributeError):
            leg.yes_ask = np.array([0.5])

    def test_no_readable_candle_gives_empty_arrays(self):
        leg = pair_features.leg_history([{"ts": None}])
        assert leg.ts.size == leg.yes_ask.size == leg.open_interest.size == 0
        # ... and no hour, and missing values wherever asked
        assert pair_features.pair_hours(leg, leg, end_ts=_H).size == 0
        row = _row(_columns([], [], [_H]))
        # Every value is missing but the hours to deadline, which come from
        # the wording alone
        timeless = {"buyable", "a_hours_to_deadline", "b_hours_to_deadline"}
        assert all(row[name] is None for name in row if name not in timeless)
        assert row["buyable"] == 0 and row["a_hours_to_deadline"] == 336.0

    @pytest.mark.parametrize(("raw", "read"), [
        (0.45, 0.45), ("0.45", 0.45), (0.995, 0.995), (0.0001, 0.0001),
        (0.0, None), (1.0, None), (1.2, None), (-0.1, None), (None, None),
        (float("nan"), None), ("x", None)])
    def test_the_yes_ask_is_a_price_above_0_and_below_1(self, raw, read):
        [value] = pair_features.leg_history([{"ts": _T0, "yes_ask_close": raw}]).yes_ask
        assert (math.isnan(value) if read is None else value == read), raw
        # The shared rule for a usable candle YES ask
        shared = historical.usable_candle_ask(raw, "yes")
        assert (math.isnan(shared) if read is None else shared == read), raw

    @pytest.mark.parametrize(("raw", "read"), [
        (0.41, 0.41), (0.01, 0.01), (0.0, None), (1.0, None), (None, None),
        (True, None), (float("inf"), None)])
    def test_the_yes_bid_is_the_candle_s_own(self, raw, read):
        [value] = pair_features.leg_history([{"ts": _T0, "yes_bid_close": raw}]).yes_bid
        assert (math.isnan(value) if read is None else value == read), raw

    def test_an_older_candle_without_a_bid_or_open_interest_reads_missing(self):
        leg = pair_features.leg_history([{"ts": _T0, "yes_ask_close": 0.3,
                                          "no_ask_close": 0.72, "volume": 3}])
        assert math.isnan(leg.yes_bid[0]) and math.isnan(leg.open_interest[0])
        assert leg.no_ask[0] == 0.72 and leg.volume[0] == 3.0

    @pytest.mark.parametrize(("raw", "read"), [
        (0.72, 0.72), (0.99, 0.99), (0.01, 0.01), (1.0, None), (0.005, None),
        (None, None), ("x", None)])
    def test_the_no_ask_is_read_as_stored(self, raw, read):
        [value] = pair_features.leg_history([{"ts": _T0, "no_ask_close": raw}]).no_ask
        assert (math.isnan(value) if read is None else value == read), raw

    @pytest.mark.parametrize(("raw", "volume", "oi"), [
        (5, 5.0, 5.0), (0, 0.0, 0.0), (2.5, 2.5, 2.5), (-1, -1.0, None),
        (None, None, None), (True, None, None), ("5", None, None),
        (float("nan"), None, None), (float("inf"), None, None), (10**400, None, None)])
    def test_volume_and_open_interest_must_be_finite_numbers(self, raw, volume, oi):
        leg = pair_features.leg_history([{"ts": _T0, "volume": raw, "open_interest": raw}])
        for got, want in ((leg.volume[0], volume), (leg.open_interest[0], oi)):
            assert (math.isnan(got) if want is None else got == want), raw

    def test_a_yes_ask_too_large_for_a_float_reads_missing(self):
        # float() cannot hold 10**400: the ask reads empty, as the same
        # number does as a bid, and the candle's other quotes still read
        leg = pair_features.leg_history([{"ts": _T0, "yes_ask_close": 10**400,
                                          "yes_bid_close": 0.28, "no_ask_close": 0.72}])
        assert math.isnan(leg.yes_ask[0])
        assert leg.yes_bid[0] == 0.28 and leg.no_ask[0] == 0.72
        [bid] = pair_features.leg_history([{"ts": _T0, "yes_bid_close": 10**400}]).yes_bid
        assert math.isnan(bid)

    # A good hand-built LegHistory: two candles, oldest first
    _GOOD = {"ts": np.array([_T0, _T0 + _HOUR], dtype=np.int64),
             "yes_ask": np.array([0.30, 0.32]), "yes_bid": np.array([0.28, np.nan]),
             "no_ask": np.array([0.72, 0.99]), "volume": np.array([1.0, 2.0]),
             "open_interest": np.array([10.0, 12.0])}

    def test_a_hand_built_one_keeps_read_only_copies(self):
        given = {name: array.copy() for name, array in self._GOOD.items()}
        leg = pair_features.LegHistory(**given)
        assert leg.ts.tolist() == [_T0, _T0 + _HOUR] and leg.yes_ask.tolist() == [0.30, 0.32]
        # Changing an array it was given changes nothing in it
        given["ts"][1] = _T0 - _HOUR
        given["yes_ask"][0] = 0.99
        assert leg.ts.tolist() == [_T0, _T0 + _HOUR] and leg.yes_ask[0] == 0.30
        with pytest.raises(ValueError):
            leg.ts[0] = 0
        # The widest end times a 64-bit whole number holds still compare in order
        extremes = {**self._GOOD, "ts": np.array([-2**63, 2**63 - 1], dtype=np.int64)}
        assert pair_features.LegHistory(**extremes).ts[0] == -2**63

    @pytest.mark.parametrize("change", [
        {"ts": np.array([_T0 + _HOUR, _T0], dtype=np.int64)},       # out of order
        {"ts": np.array([_T0, _T0], dtype=np.int64)},               # two at one moment
        {"ts": np.array([float(_T0), float(_T0 + _HOUR)])},         # not whole numbers
        {"ts": [_T0, _T0 + _HOUR]},                                 # not an array
        {"yes_ask": np.array([0.30])},                              # one entry short
        {"volume": np.array([[1.0, 2.0]])},                         # not flat
        {"open_interest": np.array([10, 12], dtype=np.int64)},      # not floats
        {"no_ask": np.array([0.72, 0.99], dtype=np.float32)},       # not 64-bit
    ])
    def test_a_hand_built_one_is_checked(self, change):
        # The order is what keeps a row from reading a candle after its hour
        with pytest.raises(ValueError):
            pair_features.LegHistory(**{**self._GOOD, **change})

    def test_it_is_equal_only_to_itself(self):
        one, two = pair_features.leg_history(_HAND_A), pair_features.leg_history(_HAND_A)
        assert one == one and one != two
        assert {one: "a"}[one] == "a" and two not in {one}


class TestBuyable:
    """Each rule of the buyable flag, and that a missing value never passes one."""

    # A buyable pair at _T0: A 0.30 / 0.28, B 0.45 / 0.41
    _A = _candle(_T0, 0.30, 0.28, 1, 1)
    _B = _candle(_T0, 0.45, 0.41, 1, 1)

    def _buyable(self, a: dict, b: dict) -> int:
        """
        The buyable flag at _T0 of a pair with one candle on each contract.

        Args:
            a (dict): Contract A's candle.
            b (dict): Contract B's candle.

        Returns:
            int: 1 or 0.
        """
        return _row(_columns([a], [b], [_T0]))["buyable"]

    def test_the_control_is_buyable(self):
        assert self._buyable(self._A, self._B) == 1

    @pytest.mark.parametrize(("leg", "change"), [
        # A missing YES ask or NO ask
        ("a", {"yes_ask_close": 1.0}), ("b", {"no_ask_close": None}),
        ("a", {"yes_ask_close": None}),
        # A crossed book alone: YES ask 0.30 plus NO ask 0.60 is below $1,
        # while the gate (0.08) and the cost with fee (below $1) pass
        ("a", {"no_ask_close": 0.60}),
        # ... and B's: 0.35 + 0.60, with the gate at 0.085 and the cost 0.90
        ("b", {"yes_ask_close": 0.35, "no_ask_close": 0.60}),
        # A YES ask below $0.01, though still a usable price (a NO ask is at
        # most $0.99, so this book is crossed too)
        ("a", {"yes_ask_close": 0.005}),
    ])
    def test_one_failing_rule_makes_it_unbuyable(self, leg, change):
        a = {**self._A, **change} if leg == "a" else self._A
        b = {**self._B, **change} if leg == "b" else self._B
        assert self._buyable(a, b) == 0

    def test_a_yes_ask_above_99_cents_is_unbuyable_though_every_other_rule_passes(self):
        row = _row(_columns([self._A], [{**self._B, "yes_ask_close": 0.995}], [_T0]))
        # A usable price, kept in the column
        assert row["b_yes_ask"] == 0.995
        # Not crossed (0.995 + 0.59), the gate above 0, break-even below $1
        assert row["gate_mid_spread"] > 0 and row["break_even"] < 1
        assert row["buyable"] == 0

    def test_a_gate_mid_spread_at_or_below_zero_is_unbuyable(self):
        # B priced like A: no spread at the mids (and, with neither book
        # crossed, no room under $1 either: a pair whose cost and fee come
        # to less than $1 always has a spread above 0)
        row = _row(_columns([self._A], [{**self._A}], [_T0]))
        assert row["gate_mid_spread"] == 0.0 and row["buyable"] == 0

    def test_a_break_even_at_or_above_one_dollar_is_unbuyable(self):
        # Cost 0.30 + 0.70 = $1.00 before the fee; neither book is crossed
        # (0.32 + 0.70 is above $1) and the gate is 0.02
        row = _row(_columns([self._A], [_candle(_T0, 0.32, 0.30, 1, 1, no_ask=0.70)], [_T0]))
        assert row["gate_mid_spread"] == pytest.approx(0.02)
        assert row["cost"] == pytest.approx(1.0) and row["buyable"] == 0

    def test_a_one_cent_yes_ask_with_no_bid_is_buyable(self):
        # The fetch stores no YES bid as a NO ask of $0.99, so A's YES ask
        # (at the range's floor) plus its NO ask is exactly $1: not crossed,
        # as the entry step's range and the Kelly gate both count it
        row = _row(_columns([_candle(_T0, 0.01, 0.0, 1, 1)], [self._B], [_T0]))
        assert row["a_yes_ask"] == 0.01 and row["a_no_ask"] == 0.99
        assert row["a_yes_ask"] + row["a_no_ask"] == 1.0
        # (0.45 - 0.01) - ((0.45 + 0.59) - (0.01 + 0.99)) / 2 = 0.42; cost
        # 0.01 + 0.59 = 0.60, fee 0.07 * (0.01 * 0.99 + 0.59 * 0.41) = 0.017626
        assert row["gate_mid_spread"] == pytest.approx(0.42)
        assert row["break_even"] == pytest.approx(0.617626)
        assert row["buyable"] == 1

    def test_a_99_cent_yes_ask_is_buyable(self):
        # B at the range's top: YES ask 0.99 and bid 0.98, so its NO ask is
        # 0.02 and 0.99 + 0.02 is not crossed. Gate (0.99 - 0.30) - ((0.99 +
        # 0.02) - (0.30 + 0.72)) / 2 = 0.695; cost 0.30 + 0.02 = 0.32
        row = _row(_columns([self._A], [_candle(_T0, 0.99, 0.98, 1, 1)], [_T0]))
        assert row["b_yes_ask"] == 0.99 and row["b_no_ask"] == pytest.approx(0.02)
        assert row["gate_mid_spread"] == pytest.approx(0.695)
        assert row["cost"] == pytest.approx(0.32)
        assert row["buyable"] == 1

    def test_a_book_a_float_error_short_of_one_dollar_is_not_crossed(self):
        epsilon = config.PRICE_EPSILON
        # A's YES ask 0.30 plus a NO ask half an epsilon short of 0.70: below
        # $1 only by float noise, so not crossed
        a = {**self._A, "no_ask_close": 0.70 - epsilon / 2}
        assert a["yes_ask_close"] + a["no_ask_close"] < 1.0
        assert self._buyable(a, self._B) == 1
        # Twice epsilon short is a crossed book
        assert self._buyable({**self._A, "no_ask_close": 0.70 - 2 * epsilon}, self._B) == 0

    def test_a_missing_value_never_reads_as_buyable(self):
        nan = float("nan")
        for field in ("yes_ask_close", "no_ask_close"):
            for leg in ("a", "b"):
                a = {**self._A, field: nan} if leg == "a" else self._A
                b = {**self._B, field: nan} if leg == "b" else self._B
                assert self._buyable(a, b) == 0, (field, leg)
        # No candle at all on either leg, or one too old
        assert _row(_columns([self._A], [], [_T0]))["buyable"] == 0
        assert _row(_columns([], [], [_T0]))["buyable"] == 0


class TestPairHours:
    """The whole UTC hours a pair has rows for."""

    def test_from_the_first_whole_hour_both_have_a_candle(self):
        a = pair_features.leg_history([_candle(_T0 + 600, 0.3, 0.28, 1, 1)])
        b = pair_features.leg_history([_candle(_T0 + 5_400, 0.45, 0.41, 1, 1)])
        # B's first candle ends at _T0 + 1.5 h: the first whole hour after is _T0 + 2 h
        hours = pair_features.pair_hours(a, b, end_ts=_T0 + 5 * _HOUR)
        assert hours.tolist() == [_T0 + 2 * _HOUR, _T0 + 3 * _HOUR, _T0 + 4 * _HOUR]
        assert hours.dtype == np.int64
        # A first candle on a whole hour starts the rows at that hour
        b = pair_features.leg_history([_candle(_T0 + _HOUR, 0.45, 0.41, 1, 1)])
        assert pair_features.pair_hours(a, b, end_ts=_T0 + 3 * _HOUR).tolist() == [
            _T0 + _HOUR, _T0 + 2 * _HOUR]

    def test_b_closes_an_hour_before_a(self):
        # Two events: B's market closes at 15:30 and A's an hour later; the
        # caller passes the first close, so no row is at or after B's close
        close_b = _T0 + 15 * _HOUR + 1_800
        close_a = close_b + _HOUR
        a = pair_features.leg_history([_candle(_T0 + h * _HOUR, 0.3, 0.28, 1, 1)
                                       for h in range(17)])
        b = pair_features.leg_history([_candle(_T0 + h * _HOUR, 0.45, 0.41, 1, 1)
                                       for h in range(16)])
        hours = pair_features.pair_hours(a, b, end_ts=min(close_a, close_b))
        assert hours[0] == _T0 and hours[-1] == _T0 + 15 * _HOUR
        assert len(hours) == 16 and (hours < close_b).all()

    def test_no_hour_before_the_end(self):
        a = pair_features.leg_history([_candle(_T0, 0.3, 0.28, 1, 1)])
        assert pair_features.pair_hours(a, a, end_ts=_T0).size == 0
        assert pair_features.pair_hours(a, a, end_ts=_T0 - _HOUR).size == 0
        assert pair_features.pair_hours(a, a, end_ts=_T0 + 1).tolist() == [_T0]

    @pytest.mark.parametrize("end", [float(_T0), "1735689600", None, True])
    def test_end_must_be_a_whole_number(self, end):
        a = pair_features.leg_history([_candle(_T0, 0.3, 0.28, 1, 1)])
        with pytest.raises(ValueError):
            pair_features.pair_hours(a, a, end_ts=end)


def _fixture_candles(contract: fx.Contract) -> list[dict]:
    """
    A test-database contract's candles as historical.fetch_candlesticks stores them.

    Args:
        contract (fx.Contract): The contract.

    Returns:
        list[dict]: Its candles; no bid is a YES bid close of 0.0, and the NO
            ask is what the fetch stores (1 minus the bid, held to
            0.01-0.99, or 0.99 for no bid).
    """
    return [_candle(c.ts, c.yes_ask, 0.0 if c.yes_bid is None else c.yes_bid,
                    c.volume, c.open_interest) for c in contract.candles]


class TestAgainstTheTestDatabase:
    """snapshot_columns gives the test database's rows, value for value."""

    @pytest.mark.parametrize("pair", range(len(fx.PAIRS)))
    def test_every_row_and_every_column(self, pair):
        a, b = fx.PAIRS[pair]
        leg_a = pair_features.leg_history(_fixture_candles(a))
        leg_b = pair_features.leg_history(_fixture_candles(b))
        hours = pair_features.pair_hours(leg_a, leg_b, end_ts=min(a.close_ts, b.close_ts))
        columns = pair_features.snapshot_columns(
            leg_a, leg_b, hours,
            deadline_a_ts=pair_features.deadline_end_ts(a.stated_deadline),
            deadline_b_ts=pair_features.deadline_end_ts(b.stated_deadline),
            fee_multiplier_a=a.fee_multiplier, fee_multiplier_b=b.fee_multiplier)
        rows = fx.snapshot_rows(a, b)
        assert hours.tolist() == [row["ts"] for row in rows]
        for i, want in enumerate(rows):
            got = _row(columns, i)
            for name in pair_features.SNAPSHOT_COLUMNS:
                # Equal floats: both use the same formulas, and the test
                # database's volumes are whole contracts, which add up
                # exactly in any order
                assert got[name] == want[name], (a.ticker, want["ts"], name)

    def test_the_rows_cover_every_case_the_test_database_pins(self):
        # 52 rows in all, as tests/test_pair_db.py pins
        assert sum(len(fx.snapshot_rows(a, b)) for a, b in fx.PAIRS) == 52

    def test_the_deadline_moment_is_the_test_database_s(self):
        for contract in fx.CONTRACTS:
            assert pair_features.deadline_end_ts(contract.stated_deadline) == (
                fx._deadline_ts(contract.stated_deadline)), contract.ticker


class TestVolumeRule:
    """The volume rule agrees with depth_model.volume_24h, the backtest's."""

    @staticmethod
    def _random_candles(rng: random.Random, *, quarters: bool) -> list[dict]:
        """
        Random candles, ascending, with some volumes unreadable.

        Args:
            rng (random.Random): The source.
            quarters (bool): Readable volumes in quarter contracts (sums
                exact in any order) rather than any fraction.

        Returns:
            list[dict]: The candles.
        """
        ts = sorted(rng.sample(range(_T0, _T0 + 20 * 86_400), rng.randint(0, 60)))
        candles = []
        for moment in ts:
            volume = rng.choice([
                None, float("nan"), float("inf"), True, "7",
                rng.randint(0, 400) / 4 if quarters else rng.uniform(0, 500),
                rng.randint(0, 400) / 4 if quarters else rng.uniform(0, 500),
                0])
            candles.append({"ts": moment, "yes_ask_close": 0.5, "volume": volume})
        return candles

    def test_the_day_window_is_the_depth_model_s(self):
        assert dict(config.PAIR_FEATURE_WINDOWS)["1d"] == config.DEPTH_VOLUME_WINDOW_SECONDS

    @pytest.mark.parametrize("quarters", [True, False])
    def test_it_agrees_on_random_candles(self, quarters):
        rng = random.Random(1216 if quarters else 2026)
        for _ in range(60):
            candles = self._random_candles(rng, quarters=quarters)
            leg = pair_features.leg_history(candles)
            # Moments before, between, exactly at and a day after candles
            moments = sorted({*rng.sample(range(_T0 - 86_400, _T0 + 22 * 86_400), 40),
                              *(c["ts"] for c in candles[:10]),
                              *(c["ts"] + 86_400 for c in candles[:10])})
            got = pair_features.snapshot_columns(
                leg, leg, np.array(moments, dtype=np.int64), deadline_a_ts=_H,
                deadline_b_ts=_H, fee_multiplier_a=1.0, fee_multiplier_b=1.0)["a_volume_1d"]
            for moment, value in zip(moments, got, strict=True):
                want = depth_model.volume_24h(candles, moment)
                if want is None:
                    assert math.isnan(value), moment
                elif quarters:
                    assert value == want, moment
                else:
                    assert value == pytest.approx(want, rel=1e-12, abs=1e-9), moment

    def test_a_window_s_sum_is_exact_however_large_the_volumes_before_it(self):
        day = 86_400
        moment = _T0 + 40 * day + _HOUR
        # A huge volume 40 days before two small ones: every window up to 30
        # days holds only the small ones, and adds them up exactly
        for huge in (2**53, 1e17):
            candles = [{"ts": _T0, "volume": huge}, {"ts": moment - _HOUR, "volume": 3},
                       {"ts": moment, "volume": 4}]
            row = _row(_columns(candles, candles, [moment]))
            assert row["a_volume_1h"] == 4.0, huge
            assert row["a_volume_1d"] == 7.0 == depth_model.volume_24h(candles, moment), huge
            assert row["a_volume_1m"] == 7.0, huge
        # Fractions on a long history: 30,000 hourly candles of 16,666.67
        # contracts, then one of 0.01, which is the last hour's whole window
        candles = [{"ts": _T0 + i * _HOUR, "volume": 16_666.67} for i in range(30_000)]
        candles.append({"ts": _T0 + 30_000 * _HOUR, "volume": 0.01})
        row = _row(_columns(candles, candles, [_T0 + 30_000 * _HOUR]))
        assert row["a_volume_1h"] == 0.01
        assert row["a_volume_1d"] == pytest.approx(
            depth_model.volume_24h(candles, _T0 + 30_000 * _HOUR), rel=1e-14)


class TestDeadlineEndTs:
    """The moment a stated deadline ends: 00:00 UTC on the day after it."""

    def test_values(self):
        # 2025-02-15 00:00 UTC
        assert pair_features.deadline_end_ts(date(2025, 2, 14)) == 1_739_577_600
        # A year's last day ends at the next year's first moment
        assert pair_features.deadline_end_ts(date(2025, 12, 31)) == int(
            datetime(2026, 1, 1, tzinfo=UTC).timestamp())

    @pytest.mark.parametrize("day", [
        date(2025, 3, 9),    # US clocks go forward
        date(2025, 3, 30),   # European clocks go forward
        date(2025, 11, 2),   # US clocks go back
    ])
    def test_a_daylight_saving_change_moves_nothing(self, day):
        before = pair_features.deadline_end_ts(day - timedelta(days=1))
        assert pair_features.deadline_end_ts(day) - before == 86_400

    def test_the_machine_s_time_zone_changes_nothing(self):
        if not hasattr(time, "tzset"):
            pytest.skip("time.tzset is unavailable on this platform")
        days = [date(2025, 3, 9), date(2025, 11, 2), date(2024, 2, 29)]
        in_utc = [pair_features.deadline_end_ts(day) for day in days]
        saved = os.environ.get("TZ")
        try:
            for zone in ("America/Los_Angeles", "Asia/Kolkata"):
                os.environ["TZ"] = zone
                time.tzset()
                assert [pair_features.deadline_end_ts(day) for day in days] == in_utc
        finally:
            if saved is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = saved
            time.tzset()

    @pytest.mark.parametrize("bad", [
        datetime(2025, 2, 14, tzinfo=UTC), "2025-02-14", None, 20250214])
    def test_only_a_date_is_read(self, bad):
        with pytest.raises(ValueError):
            pair_features.deadline_end_ts(bad)


def _scanner_ladder_deadlines() -> set[date]:
    """
    Every stated deadline the ladder fixtures of tests/test_scanner.py name.

    Read from that file's source, without running it: each _ladder_rung
    call's deadline text (read as a rung's wording, as the live finder reads
    it), each scanner._span_deadline call on a written span, and each
    same_event_ladder call on two written dates.

    Returns:
        set[date]: The readable deadlines.
    """
    tree = ast.parse((Path(__file__).parent / "test_scanner.py").read_text(encoding="utf-8"))
    [title] = [node.value.value for node in tree.body if isinstance(node, ast.Assign)
               and [getattr(t, "id", None) for t in node.targets] == ["_LADDER_TITLE"]]

    def called(node: ast.AST, name: str) -> bool:
        """
        Whether a syntax-tree node is a call of a function of this name.

        Args:
            node (ast.AST): The node.
            name (str): The function's name, bare or after a dot.

        Returns:
            bool: True for such a call.
        """
        return isinstance(node, ast.Call) and name in (
            getattr(node.func, "id", None), getattr(node.func, "attr", None))

    def written_date(node: ast.AST) -> date | None:
        """
        The date a date(year, month, day) call with written numbers names.

        Args:
            node (ast.AST): A syntax-tree node.

        Returns:
            date | None: The date; None for any other node.
        """
        if called(node, "date") and all(isinstance(a, ast.Constant) for a in node.args):
            return date(*(a.value for a in node.args))
        return None

    found: set = set()
    for node in ast.walk(tree):
        if called(node, "_ladder_rung") and len(node.args) >= 2 and isinstance(
                node.args[1], ast.Constant):
            words = {k.arg: k.value.value for k in node.keywords
                     if k.arg in ("event_title", "subtitle") and isinstance(k.value, ast.Constant)}
            rung = SimpleNamespace(title=title % node.args[1].value,
                                   subtitle=words.get("subtitle", ""),
                                   _event_title=words.get("event_title", ""))
            # The live finder's reading of a rung's stated deadline
            found.add(scanner._stated(rung, scanner._market_deadline_profile(rung)))
        elif called(node, "_span_deadline") and node.args and isinstance(
                node.args[0], ast.Constant):
            found.add(scanner._span_deadline(node.args[0].value))
        elif called(node, "same_event_ladder") and len(node.args) == 2:
            found.update(written_date(arg) for arg in node.args)
    return {day for day in found if day is not None}


class TestStatedOrder:
    """stated_order only reshapes scanner.same_event_ladder's answer."""

    def test_it_agrees_with_the_shared_order_on_every_scanner_ladder_fixture(self):
        days = sorted(_scanner_ladder_deadlines())
        # Not vacuous: the fixtures name many different deadlines
        assert len(days) >= 8, days
        for first in days:
            for second in days:
                shared = scanner.same_event_ladder(first, second)
                order = pair_features.stated_order(first, second)
                if first == second:
                    assert shared is scanner.SAME_DAY and order is None
                else:
                    assert order == ((1, 0) if shared[0] else (0, 1))
                    assert order == ((0, 1) if first < second else (1, 0))

    @pytest.mark.parametrize("bad", [None, "2026-09-23", datetime(2026, 9, 23, tzinfo=UTC)])
    def test_an_unread_deadline_gives_no_order(self, bad):
        assert pair_features.stated_order(bad, date(2026, 9, 23)) is None
        assert pair_features.stated_order(date(2026, 9, 23), bad) is None
        assert pair_features.stated_order(bad, bad) is None


class TestPairColumns:
    """The two pair facts a model may read: ladder and gap_days."""

    def test_values(self):
        assert pair_features.pair_columns(date(2025, 3, 14), date(2025, 3, 28),
                                          same_event=True) == {"ladder": 1, "gap_days": 14}
        assert pair_features.pair_columns(date(2025, 2, 14), date(2025, 2, 28),
                                          same_event=False) == {"ladder": 0, "gap_days": 14}
        # The keys are the pair facts a model may read
        assert tuple(pair_features.pair_columns(
            date(2025, 1, 1), date(2025, 1, 2), same_event=False)) == (
            pair_features.PAIR_INPUT_COLUMNS)

    @pytest.mark.parametrize(("deadline_a", "deadline_b"), [
        (date(2025, 3, 28), date(2025, 3, 14)),          # the wrong way round
        (date(2025, 3, 14), date(2025, 3, 14)),          # one day
        (datetime(2025, 3, 14, tzinfo=UTC), date(2025, 3, 28)),
        (None, date(2025, 3, 28)),
    ])
    def test_a_deadline_order_other_than_a_before_b_is_refused(self, deadline_a, deadline_b):
        with pytest.raises(ValueError):
            pair_features.pair_columns(deadline_a, deadline_b, same_event=True)

    @pytest.mark.parametrize("same_event", [1, None, "yes", np.bool_(True)])
    def test_same_event_must_be_true_or_false(self, same_event):
        with pytest.raises(ValueError):
            pair_features.pair_columns(date(2025, 3, 14), date(2025, 3, 28),
                                       same_event=same_event)


class TestOnehotRow:
    """One pair's 0 or 1 for each one-hot column, matched in Kalshi's own words."""

    _COLUMNS = (
        pair_db.OnehotColumn("a_cat_crypto", "category", "a", "Crypto"),
        pair_db.OnehotColumn("a_tag_btc", "tag", "a", "BTC"),
        pair_db.OnehotColumn("a_tag_eth", "tag", "a", "ETH"),
        pair_db.OnehotColumn("b_cat_crypto", "category", "b", "Crypto"),
        pair_db.OnehotColumn("b_tag_btc", "tag", "b", "BTC"),
    )

    def test_values_in_the_columns_order(self):
        row = pair_features.onehot_row(self._COLUMNS, {"a": ("Crypto", ("BTC",)),
                                                       "b": (None, ())})
        assert row.tolist() == [1, 1, 0, 0, 0] and row.dtype == np.int64
        assert pair_features.onehot_row(reversed(self._COLUMNS), {
            "a": ("Crypto", ("BTC",)), "b": (None, ())}).tolist() == [0, 0, 0, 1, 1]

    def test_a_label_matches_exactly(self):
        # Not by case, not by part of a word, not across category and tag
        row = pair_features.onehot_row(self._COLUMNS, {"a": ("crypto", ("BTCUSD", "Crypto")),
                                                       "b": ("Cryptocurrency", ("btc",))})
        assert row.tolist() == [0, 0, 0, 0, 0]

    def test_it_knows_every_kind_the_layout_allows(self):
        assert pair_db.ONEHOT_KINDS == ("category", "tag")
        assert pair_db.ONEHOT_LEGS == ("a", "b")

    def test_the_test_database_s_rows(self):
        columns = fx.onehot_columns()
        for a, b in fx.PAIRS:
            row = pair_features.onehot_row(columns, {"a": (a.category, a.tags),
                                                     "b": (b.category, b.tags)})
            assert row.tolist() == fx._onehot_row(columns, a, b), a.ticker

    @pytest.mark.parametrize("leg_labels", [
        {"a": ("Crypto", ("BTC",))},                                   # no b
        {"a": ("Crypto", ()), "b": (None, ()), "c": (None, ())},       # a third
        {"a": ("Crypto", "BTC"), "b": (None, ())},                     # tags one string
        {"a": (7, ()), "b": (None, ())},                               # category not text
        {"a": ("Crypto", (7,)), "b": (None, ())},                      # a tag not text
        {"a": ("Crypto", None), "b": (None, ())},                      # tags None
        {"a": ("Crypto", (t for t in ["BTC"])), "b": (None, ())},      # a generator
        {"a": ("Crypto",), "b": (None, ())},                           # no tags at all
        {"a": ["Crypto", ("BTC",)], "b": (None, ())},                  # not a tuple
    ])
    def test_bad_labels_are_refused(self, leg_labels):
        with pytest.raises(ValueError):
            pair_features.onehot_row(self._COLUMNS, leg_labels)

    @pytest.mark.parametrize("tags", [["BTC"], {"BTC"}, frozenset({"BTC"})])
    def test_tags_may_be_a_list_or_a_set(self, tags):
        row = pair_features.onehot_row(self._COLUMNS, {"a": ("Crypto", tags), "b": (None, ())})
        assert row.tolist() == [1, 1, 0, 0, 0]

    @pytest.mark.parametrize("column", [
        SimpleNamespace(name="a_x", kind="series", leg="a", label="X"),
        SimpleNamespace(name="c_x", kind="tag", leg="c", label="X")])
    def test_an_unknown_kind_or_leg_is_refused(self, column):
        with pytest.raises(ValueError):
            pair_features.onehot_row([column], {"a": (None, ()), "b": (None, ())})


class TestContractLabels:
    """
    contract_labels files a contract under its series' category and tags,
    the one rule the pair database's writer and live model scoring share.
    """

    def test_a_listed_series(self):
        listing = {"KXBTC": ("Crypto", ["BTC", "", "BTC", "Digital assets"])}
        # "" is no tag, and a repeated tag is kept once, in Kalshi's order
        assert pair_features.contract_labels("KXBTC", listing) == (
            "Crypto", ("BTC", "Digital assets"))

    def test_an_unlisted_series_and_an_empty_category(self):
        assert pair_features.contract_labels("KXNONE", {}) == (None, ())
        assert pair_features.contract_labels("KXBTC", {"KXBTC": ("", ())}) == (None, ())

    @pytest.mark.parametrize("entry", ["Crypto", ("Crypto",), ("Crypto", "BTC"),
                                       (None, ()), ("Crypto", ("BTC", 3))])
    def test_an_entry_that_is_not_category_and_tags_is_refused(self, entry):
        with pytest.raises(ValueError, match=r"series_categories\['KXBTC'\] must be"):
            pair_features.contract_labels("KXBTC", {"KXBTC": entry})


class TestPairPaid:
    """What the pair paid, for the three real outcomes and the impossible one."""

    @pytest.mark.parametrize(("result_a", "result_b", "paid"), [
        ("yes", "yes", 1),   # the event happened by both deadlines: $1
        ("no", "no", 1),     # it happened by neither: $1
        ("no", "yes", 0),    # it happened between the two deadlines: $0
        ("yes", "no", None),  # by the earlier but not the later: impossible
    ])
    def test_each_outcome(self, result_a, result_b, paid):
        assert pair_features.pair_paid(result_a, result_b) == paid
        if paid is not None:
            assert type(pair_features.pair_paid(result_a, result_b)) is int

    @pytest.mark.parametrize("bad", ["YES", "", None, True, "void", 1])
    def test_another_result_is_refused(self, bad):
        with pytest.raises(ValueError):
            pair_features.pair_paid(bad, "yes")
        with pytest.raises(ValueError):
            pair_features.pair_paid("no", bad)


class TestSnapshotColumnsShape:
    """What snapshot_columns returns and what it refuses."""

    def test_exactly_the_snapshot_columns_in_order(self):
        hours = list(range(_at(10), _at(20), _HOUR))
        columns = _columns(_HAND_A, _HAND_B, hours)
        assert tuple(columns) == pair_features.SNAPSHOT_COLUMNS
        for name, values in columns.items():
            assert values.shape == (len(hours),), name
            assert values.dtype == (np.int64 if name == "buyable" else np.float64), name
        assert set(columns["buyable"].tolist()) <= {0, 1}

    def test_no_hours_gives_empty_columns(self):
        columns = _columns(_HAND_A, _HAND_B, [])
        assert tuple(columns) == pair_features.SNAPSHOT_COLUMNS
        assert all(values.size == 0 for values in columns.values())

    @pytest.mark.parametrize("windows", [
        # A new name
        (("2h", 7_200),),
        # The same names, but the hour window two hours long, which the
        # meanings built at import would misstate
        (("1h", 7_200), ("1d", 86_400), ("1w", 604_800), ("1m", 2_592_000)),
    ])
    def test_changed_windows_are_refused(self, monkeypatch, windows):
        # SNAPSHOT_COLUMNS and COLUMN_MEANINGS were built from the windows at import
        assert windows != config.PAIR_FEATURE_WINDOWS
        monkeypatch.setattr(config, "PAIR_FEATURE_WINDOWS", windows)
        with pytest.raises(ValueError, match="PAIR_FEATURE_WINDOWS"):
            _columns(_HAND_A, _HAND_B, [_H])

    @pytest.mark.parametrize("change", [
        {"hours": np.array([float(_H)])},
        {"hours": np.array([[_H]])},
        {"hours": np.array([True])},
        {"a": "not a leg"},
        {"deadline_a_ts": float(_H)},
        {"deadline_b_ts": None},
        {"fee_multiplier_a": float("nan")},
        {"fee_multiplier_b": None},
        {"fee_multiplier_a": True},
        {"fee_multiplier_a": -0.5},
        {"fee_multiplier_b": -1e-9},
    ])
    def test_bad_arguments_are_refused(self, change):
        leg = pair_features.leg_history(_HAND_A)
        arguments = {"a": leg, "b": leg, "hours": np.array([_H]), "deadline_a_ts": _H,
                     "deadline_b_ts": _H, "fee_multiplier_a": 1.0, "fee_multiplier_b": 1.0,
                     **change}
        with pytest.raises(ValueError):
            pair_features.snapshot_columns(
                arguments.pop("a"), arguments.pop("b"), arguments.pop("hours"), **arguments)

    def test_a_fee_multiplier_of_0_charges_no_fee(self):
        row = _row(_columns(_HAND_A, _HAND_B, [_H], multipliers=(0.0, 0.0)))
        assert row["fee"] == 0.0 and row["break_even"] == pytest.approx(0.89)

    def test_the_answer_s_arrays_are_its_own(self):
        # Changing one returned column changes no other, even where a leg
        # has no candle and every value is missing
        columns = _columns([], _HAND_B, [_H])
        columns["a_yes_ask"][0] = 0.5
        assert math.isnan(columns["a_yes_bid"][0]) and math.isnan(columns["a_no_ask"][0])


class TestQuoteRangeParity:
    """config.PAIR_FEATURE_QUOTE_RANGE matches the prices the backtest and the candle fetch use."""

    def test_the_entry_step_s_yes_ask_range(self):
        # backtester._find_entry skips a Monday whose YES ask on either
        # contract lies outside its written range
        tree = ast.parse(inspect.getsource(backtester))
        [entry] = [node for node in ast.walk(tree)
                   if isinstance(node, ast.FunctionDef) and node.name == "_find_entry"]
        ranges = [(node.left.value, node.comparators[1].value) for node in ast.walk(entry)
                  if isinstance(node, ast.Compare) and len(node.comparators) == 2
                  and isinstance(node.left, ast.Constant)
                  and isinstance(node.comparators[1], ast.Constant)
                  and getattr(node.comparators[0], "id", None) in ("p_a_raw", "p_b_raw")]
        assert len(ranges) == 2
        assert set(ranges) == {config.PAIR_FEATURE_QUOTE_RANGE}

    def test_the_candle_fetch_s_no_ask_range(self):
        # historical.fetch_candlesticks holds a NO ask within
        # max(<floor>, min(CANDLE_NO_ASK_CEILING, 1 - YES bid))
        tree = ast.parse(inspect.getsource(historical))
        floors = [node.args[0].value for node in ast.walk(tree)
                  if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "max"
                  and len(node.args) == 2 and isinstance(node.args[0], ast.Constant)
                  and isinstance(node.args[1], ast.Call)
                  and getattr(node.args[1].func, "id", None) == "min"
                  and getattr(node.args[1].args[0], "id", None) == "CANDLE_NO_ASK_CEILING"]
        assert floors == [config.PAIR_FEATURE_QUOTE_RANGE[0]]
        assert config.CANDLE_NO_ASK_CEILING == config.PAIR_FEATURE_QUOTE_RANGE[1]


class TestImports:
    """
    pair_features may sit on the live trading path: from the package it
    imports config, historical (the usable YES ask rule) and scanner (the
    shared order of two stated deadlines), never the backtest, the depth
    model or a dashboard.
    """

    def test_its_package_imports(self):
        tree = ast.parse(inspect.getsource(pair_features))
        package = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level:
                package |= {alias.name for alias in node.names}
                if node.module:
                    package.add(node.module)
            elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
                    "kalshi_betting"):
                package.add(node.module)
            elif isinstance(node, ast.Import):
                package |= {alias.name for alias in node.names
                            if alias.name.startswith("kalshi_betting")}
        assert package == {"config", "historical", "scanner"}
