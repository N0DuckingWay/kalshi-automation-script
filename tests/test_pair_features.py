"""
File: test_pair_features.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Tests for pair_features.py, the names of the pair database's columns,
    their plain meanings and the one definition of how each is computed.

    The names and meanings: the hourly table's columns, written out here in
    full and in order, and the ones each contract of a pair has; the list of
    columns a model may read, which never holds the pair's number or hour, a
    ticker, an outcome, a time or how long the pair lasted; the one-hot name
    check, which refuses any name that is not lower-case letters, digits and
    underscores starting with a letter, names another column, or repeats; and
    the words the meanings use for a length of time.

    The computing functions: every hourly column worked out by hand on two
    contracts of about ten candles each; no hourly row ever reads a candle
    that ended after its hour (every later candle replaced with garbage
    leaves the row unchanged); the 168-hour limit on a quote's age (a candle
    168 hours old is read, one a second older is not, and the earlier end of
    a movement has its own limit); a quiet market's volumes; how each field
    of a candle is read, and what a hand-built LegHistory must hold; a real
    1-cent YES bid against no bid; each rule of the buyable flag and its
    edges, and that a missing value never reads as buyable; the hours a
    contract has and the ones a pair shares; one contract's own columns
    (contract_columns) against its pair's, to the last bit, also from a list
    of hours that starts earlier; that each contract's one-minute prices are
    worked out once for a pair; an hour's fixed draw (contract_draw); the
    volume rule against the depth model's (depth_model.volume_24h) on random
    candles, and each window's sum exact however large the volumes before it;
    the moment a stated deadline ends, across daylight-saving changes; that
    an unread deadline gives no order; the pair facts, the one-hot values,
    the labels a contract is filed under (contract_labels) and what a pair
    paid; what snapshot_columns returns and refuses; the buyable quote range
    (config.PAIR_FEATURE_QUOTE_RANGE) against the prices the backtest's entry
    step writes out, the floor the candle fetch writes out and the fetch's
    NO-ask cap (config.CANDLE_NO_ASK_CEILING); and the module's package
    imports (config, event_types, historical and scanner only).

Dependencies:
    Imports kalshi_betting.config, pair_features, pair_db (the one-hot
    column type), historical (its usable YES ask rule, and its source, read
    for the NO ask range), backtester (its source only, read for the entry
    step's YES ask range), depth_model (its volume rule, to check this
    module's against it) and tests/pair_data_fixture.py (the test database's
    contracts, whose candles tests/test_pair_db.py and
    tests/test_model_live.py build here).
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
import bisect
import dataclasses
import hashlib
import inspect
import math
import os
import random
import time
from datetime import UTC, date, datetime
from itertools import pairwise
from types import SimpleNamespace

import numpy as np
import pytest

from kalshi_betting import (
    backtester,
    config,
    depth_model,
    event_types,
    historical,
    pair_db,
    pair_features,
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
    "volume_diff_pct_1h", "volume_diff_pct_1d", "volume_diff_pct_1w",
    "volume_abs_diff_pct_1h", "volume_abs_diff_pct_1d", "volume_abs_diff_pct_1w",
    "open_interest_diff_pct", "open_interest_abs_diff_pct",
    "a_net_buying_1w", "b_net_buying_1w", "net_buying_diff_1w", "gap_over_neighbour_pace",
    "a_volatility_1h", "a_volatility_1d", "a_volatility_1w", "a_volatility_1m",
    "b_volatility_1h", "b_volatility_1d", "b_volatility_1w", "b_volatility_1m",
    "spread_volatility_1h", "spread_volatility_1d", "spread_volatility_1w",
    "spread_volatility_1m",
    "a_volatility_pct_1h_of_1d", "a_volatility_pct_1h_of_1w", "a_volatility_pct_1d_of_1w",
    "b_volatility_pct_1h_of_1d", "b_volatility_pct_1h_of_1w", "b_volatility_pct_1d_of_1w",
    "spread_volatility_pct_1h_of_1d", "spread_volatility_pct_1h_of_1w",
    "spread_volatility_pct_1d_of_1w",
    "a_hours_to_deadline", "b_hours_to_deadline",
    "buyable",
)

# The ones each contract of a pair has, under a_ or b_, in that order
_CONTRACT_COLUMNS = (
    "yes_ask", "yes_bid", "no_ask", "quote_age_h", "width",
    "mid_chg_1h", "mid_chg_1d", "mid_chg_1w", "mid_chg_1m",
    "volume_1h", "volume_1d", "volume_1w", "volume_1m",
    "open_interest", "net_buying_1w",
    "volatility_1h", "volatility_1d", "volatility_1w", "volatility_1m",
    "volatility_pct_1h_of_1d", "volatility_pct_1h_of_1w", "volatility_pct_1d_of_1w",
    "hours_to_deadline",
)

# Columns a model must never read: the pair's number and hour, the tickers,
# the outcomes, the times and how long the pair lasted (any could give the
# outcome away), the category and tag text the one-hot columns stand for, and
# a single contract's number, question and draw, its first quoted hour and how
# many hours it was quoted
NEVER_MODEL_INPUTS = frozenset({
    "pair_id", "ts", "ticker", "ticker_a", "ticker_b", "event_ticker", "series",
    "result", "resolved_yes", "a_resolved_yes", "b_resolved_yes", "pair_paid", "impossible",
    "label_known_ts", "open_ts", "close_ts", "settlement_ts",
    "first_ts", "last_ts", "hours",
    "category", "tags", "a_category", "b_category", "a_tags", "b_tags",
    "title", "a_title", "b_title", "event_title", "subtitle", "group_key",
    "contract_id", "question", "first_quoted_ts", "quoted_hours", "draw",
})

# The facts about a whole pair a model may read
_PAIR_FACTS = ("ladder", "gap_days", *event_types.EVENT_TYPE_COLUMNS)

_ONEHOT = ("a_cat_crypto", "a_tag_btc", "b_cat_crypto", "b_tag_btc")


class TestSnapshotColumns:
    """The hourly table's columns, their order and the windows a volatility is measured over."""

    def test_the_columns_written_out(self):
        assert pair_features.SNAPSHOT_COLUMNS == _SNAPSHOT_COLUMNS
        assert len(set(_SNAPSHOT_COLUMNS)) == len(_SNAPSHOT_COLUMNS) == 83

    def test_one_contract_s_columns_written_out(self):
        assert pair_features.CONTRACT_COLUMNS == _CONTRACT_COLUMNS
        assert len(_CONTRACT_COLUMNS) == 23
        # Each contract of a pair has every one, and nothing else is named after it alone
        assert {name for name in _SNAPSHOT_COLUMNS if name.startswith(("a_", "b_"))} == {
            f"{leg}_{name}" for leg in ("a", "b") for name in _CONTRACT_COLUMNS}

    def test_volatility_is_measured_over_the_last_hour_day_week_and_month(self):
        assert config.PAIR_VOLATILITY_WINDOWS == ("1h", "1d", "1w", "1m")
        lengths = dict(config.PAIR_FEATURE_WINDOWS)
        assert all(lengths[suffix] % _HOUR == 0 for suffix in config.PAIR_VOLATILITY_WINDOWS)
        assert config.MINUTE_CANDLE_PERIOD_MINUTES == 1
        assert 0 < config.PAIR_VOLATILITY_MIN_SHARE <= 1
        # The longest window's sums fit in 64 bits even if the gap moved $2 every minute
        moves = max(lengths[suffix] for suffix in config.PAIR_VOLATILITY_WINDOWS) // 60
        assert (moves * 2 * pair_features._VOLATILITY_UNITS_PER_DOLLAR) ** 2 < 2 ** 63


class TestModelInputColumns:
    """The columns a model may read: never an outcome, a ticker, a time or a lifetime."""

    def test_the_order(self):
        assert pair_features.model_input_columns(_ONEHOT) == (
            _SNAPSHOT_COLUMNS + _PAIR_FACTS + _ONEHOT)
        # The one-hot names keep the order given
        assert pair_features.model_input_columns(reversed(_ONEHOT))[-4:] == tuple(
            reversed(_ONEHOT))
        assert pair_features.model_input_columns(()) == _SNAPSHOT_COLUMNS + _PAIR_FACTS

    def test_the_columns_reshaping_hands_on_as_stored(self):
        # The twenty-five hourly ones, then the event types
        assert pair_features.KEPT_AS_STORED_COLUMNS == (
            "a_net_buying_1w", "b_net_buying_1w", "net_buying_diff_1w",
            "gap_over_neighbour_pace",
            "a_volatility_1h", "a_volatility_1d", "a_volatility_1w", "a_volatility_1m",
            "b_volatility_1h", "b_volatility_1d", "b_volatility_1w", "b_volatility_1m",
            "spread_volatility_1h", "spread_volatility_1d", "spread_volatility_1w",
            "spread_volatility_1m",
            "a_volatility_pct_1h_of_1d", "a_volatility_pct_1h_of_1w", "a_volatility_pct_1d_of_1w",
            "b_volatility_pct_1h_of_1d", "b_volatility_pct_1h_of_1w", "b_volatility_pct_1d_of_1w",
            "spread_volatility_pct_1h_of_1d", "spread_volatility_pct_1h_of_1w",
            "spread_volatility_pct_1d_of_1w",
            *event_types.EVENT_TYPE_COLUMNS)
        assert set(pair_features.KEPT_AS_STORED_COLUMNS) <= set(
            pair_features.model_input_columns(()))

    def test_it_never_holds_a_column_that_could_give_the_outcome_away(self):
        for onehot in ((), _ONEHOT):
            assert not NEVER_MODEL_INPUTS & set(pair_features.model_input_columns(onehot))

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


class TestColumnMeanings:
    """The words the column meanings use for a length of time."""

    @pytest.mark.parametrize(("seconds", "words"), [
        (3_600, "hour"), (86_400, "day"), (604_800, "7 days"), (2_592_000, "30 days")])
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
# The trades of the two contracts: (Unix milliseconds, YES price, contracts,
# the side whose ask was paid). A's first is exactly 7 days before _H, so
# outside the window, and B's last is a millisecond after _H
_HAND_TRADES_A = [
    (_at(576) * 1_000, 0.20, 900, "yes"), (_at(600) * 1_000, 0.22, 10, "yes"),
    (_at(650) * 1_000, 0.23, 20, "no"), (_at(700) * 1_000, 0.24, 30, "yes"),
    (_at(742) * 1_000, 0.28, 4.5, "no"), (_at(744) * 1_000, 0.30, 5.5, "yes")]
_HAND_TRADES_B = [
    (_at(577) * 1_000, 0.30, 8, "yes"), (_at(650) * 1_000, 0.33, 2, "no"),
    (_at(719) * 1_000, 0.36, 10, "no"), (_at(735) * 1_000, 0.39, 10, "no"),
    (_at(743) * 1_000, 0.45, 10, "no"), (_at(744) * 1_000 + 1, 0.45, 700, "yes")]
# Contract C, the same question by Apr 30, 2025, which ends at 2025-05-01
# 00:00 UTC, 30 days after B's: its price at _H is 0.55
_HAND_C = [_candle(_at(740), 0.57, 0.53, 1, 10), _candle(_at(746), 0.98, 0.96, 1, 10)]
_HAND_C_DEADLINE = 1_746_057_600
# The one-minute candles: each hourly price up to 743 is reached half an hour before
# its hour ends, and then come those of the hour up to _H, as (minutes after 743, YES
# ask, YES bid). A's last ended after _H, so it is never read
_HAND_MINUTES_A, _HAND_MINUTES_B = (
    [{**candle, "ts": candle["ts"] - _HOUR // 2} for candle in candles
     if candle["ts"] not in (_at(744), _at(745))]
    + [_candle(_at(743) + 60 * m, ask, bid, 1, 1) for m, ask, bid in last]
    for candles, last in (
        (_HAND_A, ((10, 0.32, 0.28), (30, 0.30, 0.28), (61, 0.98, 0.96))),
        (_HAND_B, ((30, 0.47, 0.43), (50, 0.45, 0.41)))))


def _columns(a_candles, b_candles, hours, *, deadlines=_HAND_DEADLINES,
             multipliers=(1.0, 1.0), trades=(None, None), minutes=(None, None),
             later=()) -> dict:
    """
    Work out every hourly column of a pair from its candles.

    Args:
        a_candles (list[dict]): Contract A's candles.
        b_candles (list[dict]): Contract B's candles.
        hours: The hours, Unix seconds.
        deadlines (tuple[date, date]): The two stated deadlines.
        multipliers (tuple[float, float]): The two fee multipliers.
        trades (tuple): The two contracts' TradeHistory, or None each.
        minutes (tuple): The two contracts' one-minute candles, or None each.
        later: The contracts at later deadlines, nearest first.

    Returns:
        dict[str, np.ndarray]: snapshot_columns' answer.
    """
    minutes_a, minutes_b = (None if candles is None else pair_features.leg_history(candles)
                            for candles in minutes)
    return pair_features.snapshot_columns(
        pair_features.leg_history(a_candles), pair_features.leg_history(b_candles),
        np.asarray(hours, dtype=np.int64),
        deadline_a_ts=pair_features.deadline_end_ts(deadlines[0]),
        deadline_b_ts=pair_features.deadline_end_ts(deadlines[1]),
        fee_multiplier_a=multipliers[0], fee_multiplier_b=multipliers[1],
        trades_a=trades[0], trades_b=trades[1],
        minutes_a=minutes_a, minutes_b=minutes_b, later_contracts=later)


def _later(candles, deadline_ts: int, closed_ts: int | None = None):
    """
    A contract at a later deadline than a pair's contract B.

    Args:
        candles (list[dict]): Its candles.
        deadline_ts (int): When its stated deadline ends, Unix seconds.
        closed_ts (int | None): When its market closed; None while open.

    Returns:
        pair_features.LaterContract: The contract.
    """
    return pair_features.LaterContract(pair_features.leg_history(candles), deadline_ts, closed_ts)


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


def _spread_of(moves: list[float], count: int) -> float:
    """
    The standard deviation of a window's moves, most of them no move at all.

    Args:
        moves (list[float]): The moves that were not 0, in dollars.
        count (int): How many moves the window holds, those of 0 included.

    Returns:
        float: Their standard deviation, in dollars.
    """
    return math.sqrt(sum(move * move for move in moves) / count - (sum(moves) / count) ** 2)


class TestHandComputed:
    """Every hourly column, worked out by hand on two contracts of ten candles each."""

    def test_every_column_at_one_hour(self):
        # The fee below is the bot's 7% taker fee rate
        assert config.TAKER_FEE_RATE == 0.07
        # Contract C asks the same question by Apr 30, 2025, 30 days after B
        trades = (pair_features.trade_history(_HAND_TRADES_A),
                  pair_features.trade_history(_HAND_TRADES_B))
        row = _row(_columns(_HAND_A, _HAND_B, [_H], trades=trades,
                            minutes=(_HAND_MINUTES_A, _HAND_MINUTES_B),
                            later=[_later(_HAND_C, _HAND_C_DEADLINE)]))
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
            # B's volume less A's over the average of the two, in percent. A day:
            # 27 against 40 is -13 over 33.5. A week: 40 against 72 is -32 over 56
            "volume_diff_pct_1d": -1_300 / 33.5, "volume_abs_diff_pct_1d": 1_300 / 33.5,
            "volume_diff_pct_1w": -3_200 / 56, "volume_abs_diff_pct_1w": 3_200 / 56,
            # Open interest: 90 against 190 is -100 over 140
            "open_interest_diff_pct": -10_000 / 140, "open_interest_abs_diff_pct": 10_000 / 140,
            # A's trades in (576, 744] hours: 10 + 30 + 5.5 bought as YES, 20 + 4.5
            # as NO, so 21 over 70. B's: 8 as YES, 2 + 10 + 10 + 10 as NO, so -24 over 40
            "a_net_buying_1w": 0.30, "b_net_buying_1w": -0.60, "net_buying_diff_1w": -0.90,
            # The prices are 0.29 (A), 0.43 (B) and 0.55 (C). Before A's deadline
            # "not yet" falls from 1 to 0.71 in 14 days, a pace of 0.0244636 a day;
            # after B's from 0.57 to 0.45 in 30 days, 0.0078796 a day. Their
            # average, 0.0161716, over the 45 days between A and B gives a gap of
            # 0.71 * (1 - exp(-0.7277224)) = 0.3670644, against the real 0.14
            "gap_over_neighbour_pace": 0.14 - 0.71 * (1.0 - math.exp(
                -45 * (-math.log(0.71) / 14 + math.log(0.57 / 0.45) / 30) / 2)),
            # In the last hour A starts at 0.27, its hourly price at 743, and moves up 3 cents
            # after 10 minutes and down 1 after 30. B starts at 0.43, its price at 743, and
            # moves up 2 cents after 30 minutes and back down after 50. The gap is B less A,
            # so A's moves count the other way
            "a_volatility_1h": _spread_of([0.03, -0.01], 60),
            "b_volatility_1h": _spread_of([0.02, -0.02], 60),
            "spread_volatility_1h": _spread_of([-0.03, 0.03, -0.02], 60),
            # Before that A moved 3 cents in hour 100 and 2 cents in each of 600, 700, 730 and
            # 742. B moved 3 cents in 650, 719, 735 and 743 and 2.5 cents in 741. In every
            # other minute neither moved. The day holds 1,440 one-minute moves, the week 10,080
            "a_volatility_1d": _spread_of([0.02] * 2 + [0.03, -0.01], 1_440),
            "a_volatility_1w": _spread_of([0.02] * 4 + [0.03, -0.01], 10_080),
            "b_volatility_1d": _spread_of([0.03, 0.025, 0.03, 0.02, -0.02], 1_440),
            "b_volatility_1w": _spread_of([0.03] * 4 + [0.025, 0.02, -0.02], 10_080),
            "spread_volatility_1d": _spread_of(
                [-0.02] * 2 + [0.03, 0.025, 0.03] + [-0.03, 0.03, -0.02], 1_440),
            "spread_volatility_1w": _spread_of(
                [-0.02] * 4 + [0.03] * 4 + [0.025] + [-0.03, 0.03, -0.02], 10_080),
            # 30 days would hold 43,200, but a price lasts only 168 hours. A's is known from
            # hour 24 to 268, from the middle of hour 400 to 568 and from the middle of 570 to
            # 744, so 244 + 168.5 + 174.5 hours; its jumps in 400 and 570 come after a hole
            # and do not count
            "a_volatility_1m": _spread_of([0.03] + [0.02] * 4 + [0.03, -0.01], 587 * 60),
            # B's from 24 to 190, 300 to 468 and 575 to 744: 166 + 168.5 + 169.5
            "b_volatility_1m": _spread_of([0.03] * 4 + [0.025, 0.02, -0.02], 504 * 60),
            # Both at once from 24 to 190, 400 to 468 and 575 to 744: 166 + 68.5 + 169.5
            "spread_volatility_1m": _spread_of(
                [-0.03] + [-0.02] * 4 + [0.03] * 4 + [0.025] + [-0.03, 0.03, -0.02], 404 * 60),
        }
        # The shorter window's figure in percent of the longer one's
        for name in ("a", "b", "spread"):
            for shorter, longer in (("1h", "1d"), ("1h", "1w"), ("1d", "1w")):
                quotes[f"{name}_volatility_pct_{shorter}_of_{longer}"] = (
                    100 * quotes[f"{name}_volatility_{shorter}"]
                    / quotes[f"{name}_volatility_{longer}"])
        assert quotes["a_volatility_pct_1h_of_1d"] == pytest.approx(364.18, abs=0.01)
        assert quotes["a_volatility_1h"] == pytest.approx(0.0040689, abs=1e-7)
        assert quotes["a_volatility_1d"] == pytest.approx(0.0011173, abs=1e-7)
        assert quotes["gap_over_neighbour_pace"] == pytest.approx(-0.2270644, abs=1e-7)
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
            # Only A traded in the last hour (21 against 0): the furthest apart two can be
            "volume_diff_pct_1h": -200.0, "volume_abs_diff_pct_1h": 200.0,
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

    @staticmethod
    def _trades_after(trades: list[tuple], hour: int, rng: random.Random):
        """
        Drop every trade made after hour and add others after it.

        Args:
            trades (list[tuple]): The trades.
            hour (int): Unix seconds.
            rng (random.Random): The source of the added trades.

        Returns:
            pair_features.TradeHistory: The trades up to hour, then others.
        """
        kept = [trade for trade in trades if trade[0] <= hour * 1_000]
        return pair_features.trade_history(kept + [
            (hour * 1_000 + rng.randint(1, 10**9), 0.5, rng.randint(1, 10**6),
             rng.choice(["yes", "no"])) for _ in range(8)])

    def test_garbage_after_the_hour_changes_nothing(self):
        rng = random.Random(20261216)
        hours = list(range(_at(10), _at(760), _HOUR))
        trades = (_HAND_TRADES_A, _HAND_TRADES_B)
        read = tuple(pair_features.trade_history(t) for t in trades)
        # Each contract's own hourly candles serve as its one-minute ones here:
        # whatever else they are, they always end the hour at the hourly price
        whole = _columns(_HAND_A, _HAND_B, hours, trades=read, minutes=(_HAND_A, _HAND_B),
                         later=[_later(_HAND_C, _HAND_C_DEADLINE)])
        for hour in (_at(10), _at(23), _at(575), _at(719), _at(742), _at(743), _H, _at(745)):
            i = hours.index(hour)
            for _ in range(3):
                mutated = _columns(self._garbage_after(_HAND_A, hour, rng),
                                   self._garbage_after(_HAND_B, hour, rng), [hour],
                                   trades=tuple(self._trades_after(t, hour, rng) for t in trades),
                                   minutes=tuple(self._garbage_after(candles, hour, rng)
                                                 for candles in (_HAND_A, _HAND_B)),
                                   later=[_later(self._garbage_after(_HAND_C, hour, rng),
                                                 _HAND_C_DEADLINE)])
                for name in pair_features.SNAPSHOT_COLUMNS:
                    assert _same(mutated[name], whole[name][i:i + 1]), (hour, name)


class TestNetBuying:
    """Which side of a contract was being bought, from its own trades."""

    @staticmethod
    def _bought(trades, hours=(_H,)) -> list[float | None]:
        """
        Contract A's net buying at each hour.

        Args:
            trades: Its trades, or None when they are not known.
            hours: The hours, Unix seconds.

        Returns:
            list[float | None]: The values, None for a missing one.
        """
        read = None if trades is None else pair_features.trade_history(trades)
        columns = _columns(_HAND_A, _HAND_B, list(hours), trades=(read, None))
        return [_row(columns, i)["a_net_buying_1w"] for i in range(len(hours))]

    @staticmethod
    def _run(sides: str, size: float = 1.0) -> list[tuple]:
        """
        One trade an hour, the last at _H.

        Args:
            sides (str): "y" or "n" for each trade, oldest first.
            size (float): Contracts in each.

        Returns:
            list[tuple]: The trades.
        """
        return [((_H - i * _HOUR) * 1_000, 0.3, size, "yes" if side == "y" else "no")
                for i, side in enumerate(reversed(sides))]

    def test_all_one_way_and_even(self):
        assert self._bought(self._run("yyyyy")) == [1.0]
        assert self._bought(self._run("nnnnnn")) == [-1.0]
        assert self._bought(self._run("ynynyn")) == [0.0]

    def test_a_trade_counts_by_its_size(self):
        trades = [*self._run("nnnn"), (_H * 1_000, 0.3, 12, "yes")]
        assert self._bought(trades) == [0.5]

    def test_fewer_than_five_trades_give_no_value(self):
        assert config.PAIR_NET_BUYING_MIN_TRADES == 5
        assert self._bought(self._run("yyyy")) == [None]
        # None at all: known, but nothing to read
        assert self._bought([]) == [None]
        # A trade that names no side, or no size, is not one of the five
        assert self._bought([*self._run("yyyy"), (_H * 1_000, 0.3, 9, None)]) == [None]
        assert self._bought([*self._run("yyyy"), (_H * 1_000, 0.3, 0, "yes")]) == [None]
        assert self._bought([*self._run("yyyy"), (_H * 1_000, 0.3, None, "yes")]) == [None]

    def test_trades_that_are_not_known_give_no_value(self):
        assert self._bought(None) == [None]

    def test_the_window_opens_after_seven_days_and_closes_on_the_hour(self):
        week = 7 * 24 * _HOUR
        trades = [*self._run("yyyyy"), ((_H - week) * 1_000, 0.3, 100, "no")]
        # Exactly 7 days old is outside; a millisecond later is inside
        assert self._bought(trades) == [1.0]
        trades[-1] = ((_H - week) * 1_000 + 1, 0.3, 5, "no")
        assert self._bought(trades) == [0.0]

    def test_the_difference_needs_both(self):
        both = pair_features.trade_history(self._run("yyyyy"))
        row = _row(_columns(_HAND_A, _HAND_B, [_H], trades=(both, None)))
        assert row["net_buying_diff_1w"] is None and row["a_net_buying_1w"] == 1.0
        other = pair_features.trade_history(self._run("nnnnn"))
        assert _row(_columns(_HAND_A, _HAND_B, [_H], trades=(both, other)))[
            "net_buying_diff_1w"] == -2.0

    def test_the_order_of_the_trades_does_not_matter(self):
        trades = list(_HAND_TRADES_A)
        random.Random(3).shuffle(trades)
        assert self._bought(trades) == self._bought(_HAND_TRADES_A)

    def test_sizes_add_up_exactly_after_a_long_history(self):
        # 400,000 trades of 33,333.33 contracts more than 7 days ago change nothing
        old = [((_H - 8 * 86_400) * 1_000 - i, 0.3, 33_333.33, "yes") for i in range(400_000)]
        assert self._bought(old + self._run("yynnn", 0.01)) == [-0.2]

    @pytest.mark.parametrize("change", [
        {"ts_ms": np.array([2, 1])}, {"ts_ms": np.array([1])}, {"ts_ms": [1, 2]},
    ])
    def test_a_trade_history_is_checked(self, change):
        fields = {"ts_ms": np.array([1, 2]), "yes_bought": np.array([5, 0]),
                  "no_bought": np.array([0, 5]), **change}
        with pytest.raises(ValueError):
            pair_features.TradeHistory(**fields)


class TestGapOverNeighbourPace:
    """The price gap against the one the deadlines around it suggest."""

    _DAY = 86_400
    # Three deadlines 20 days apart, the first 20 days after _H
    _ENDS = (_H + 20 * _DAY, _H + 40 * _DAY, _H + 60 * _DAY)

    def _gap(self, prices, *, later=None, ends=None, hour=_H) -> float | None:
        """
        The column for contracts A, B and C at these prices.

        Args:
            prices: The three prices; each quoted 1 cent either side.
            later: The later contracts; contract C at prices[2] by default.
            ends: When the three deadlines end; _ENDS by default.
            hour (int): The hour, Unix seconds.

        Returns:
            float | None: The value; None when missing.
        """
        ends = ends or self._ENDS
        a, b, c = ([_candle(_H, price + 0.01, price - 0.01, 1, 1)] for price in prices)
        columns = pair_features.snapshot_columns(
            pair_features.leg_history(a), pair_features.leg_history(b),
            np.array([hour], dtype=np.int64), deadline_a_ts=ends[0], deadline_b_ts=ends[1],
            fee_multiplier_a=1.0, fee_multiplier_b=1.0, trades_a=None, trades_b=None,
            minutes_a=None, minutes_b=None, later_contracts=[_later(c, ends[2])] if later is None else later)
        return _row(columns)["gap_over_neighbour_pace"]

    def test_an_even_pace_reads_as_zero(self):
        # The same 10% chance in every 20 days: nothing between A and B stands out
        prices = [1 - 0.9**n for n in (1, 2, 3)]
        assert self._gap(prices) == pytest.approx(0.0, abs=1e-12)

    def test_a_gap_priced_likelier_than_its_neighbours_is_above_zero(self):
        assert self._gap([0.10, 0.40, 0.45]) > 0.2
        # And one priced less likely is below it
        assert self._gap([0.30, 0.32, 0.60]) < -0.2

    def test_no_later_contract_gives_no_value(self):
        assert self._gap([0.10, 0.20, 0.30], later=[]) is None

    def test_a_later_contract_priced_below_b_counts_as_no_pace(self):
        # Later deadlines can only be likelier: a lower price reads as an even one
        assert self._gap([0.10, 0.30, 0.20]) == pytest.approx(self._gap([0.10, 0.30, 0.30]))

    def test_the_nearest_one_with_a_usable_quote_is_read(self):
        def later(price: float, days: int, *, ts: int = _H, closed: int | None = None):
            """A contract at one price whose deadline ends days after _H."""
            return _later([_candle(ts, price + 0.01, price - 0.01, 1, 1)],
                          _H + days * self._DAY, closed)
        prices = [0.10, 0.20, 0.35]
        far = later(0.35, 60)
        want = self._gap(prices)
        # Each of these is nearer than far, and cannot be read at _H: its last
        # candle is too old, or comes later, its market has closed, or its ask is $1
        too_old = later(0.25, 50, ts=_H - 169 * _HOUR)
        not_yet = later(0.25, 50, ts=_H + _HOUR)
        closed = later(0.25, 50, closed=_H)
        no_seller = _later([_candle(_H, 1.0, 0.98, 1, 1)], _H + 50 * self._DAY)
        for unusable in (too_old, not_yet, closed, no_seller):
            assert self._gap(prices, later=[unusable, far]) == pytest.approx(want)
        # One still open is read instead of the further one
        assert self._gap(prices, later=[later(0.25, 50, closed=_H + 1), far]) != pytest.approx(want)

    def test_a_contract_nobody_bids_on_still_has_a_price(self):
        # Contract C with no YES bid: priced on the $0.99 NO ask the candle stores
        no_bid = [_candle(_H, 0.41, 0.0, 1, 1)]
        priced = [_candle(_H, 0.41, 0.01, 1, 1)]
        got, want = (self._gap([0.05, 0.10, 0.0], later=[_later(c, self._ENDS[2])])
                     for c in (no_bid, priced))
        assert got is not None and got == pytest.approx(want)

    def test_less_than_a_day_to_the_first_deadline_gives_no_value(self):
        assert config.PAIR_PACE_MIN_DAYS == 1.0
        ends = (_H + self._DAY, _H + 20 * self._DAY, _H + 40 * self._DAY)
        assert self._gap([0.10, 0.20, 0.30], ends=ends) is not None
        ends = (_H + self._DAY - 1, *ends[1:])
        assert self._gap([0.10, 0.20, 0.30], ends=ends) is None

    def test_it_is_always_between_minus_one_and_one(self):
        rng = random.Random(11)
        for _ in range(200):
            prices = [rng.uniform(0.02, 0.98) for _ in range(3)]
            value = self._gap(prices)
            assert value is not None and -1.0 <= value <= 1.0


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
        {"ts": [_T0, _T0 + _HOUR]},                                 # not an array
        {"yes_ask": np.array([0.30])},                              # one entry short
    ])
    def test_a_hand_built_one_is_checked(self, change):
        # The order is what keeps a row from reading a candle after its hour
        with pytest.raises(ValueError):
            pair_features.LegHistory(**{**self._GOOD, **change})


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

    @pytest.mark.parametrize(("leg", "change"), [
        # A YES ask of $1, which is no usable price and so reads as missing
        ("a", {"yes_ask_close": 1.0}),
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

    def test_no_hour_before_the_end(self):
        a = pair_features.leg_history([_candle(_T0, 0.3, 0.28, 1, 1)])
        assert pair_features.pair_hours(a, a, end_ts=_T0).size == 0
        assert pair_features.pair_hours(a, a, end_ts=_T0 - _HOUR).size == 0
        assert pair_features.pair_hours(a, a, end_ts=_T0 + 1).tolist() == [_T0]

    def test_a_contract_s_own_hours_and_the_ones_two_contracts_share(self):
        early, late, never = (pair_features.leg_history(candles) for candles in (
            [_candle(_T0 + 600, 0.3, 0.28, 1, 1)], [_candle(_T0 + 5_400, 0.45, 0.41, 1, 1)], []))
        end = _T0 + 4 * _HOUR
        # From the first whole hour after its own first candle, 10 minutes past _T0
        own = pair_features.contract_hours(early, end_ts=end)
        assert own.tolist() == [_T0 + _HOUR, _T0 + 2 * _HOUR, _T0 + 3 * _HOUR]
        assert own.dtype == np.int64
        # A pair's start with the contract that came later, here A
        assert pair_features.pair_hours(late, early, end_ts=end).tolist() == own.tolist()[1:]
        # A contract that never had a candle has no hours, and leaves its pair none
        assert pair_features.contract_hours(never, end_ts=end).size == 0
        for a, b in ((early, never), (never, early)):
            assert pair_features.pair_hours(a, b, end_ts=end).size == 0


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
                deadline_b_ts=_H, fee_multiplier_a=1.0, fee_multiplier_b=1.0,
                trades_a=None, trades_b=None, minutes_a=None, minutes_b=None,
                later_contracts=())["a_volume_1d"]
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


def _hourly(prices, *, start: int = 0) -> list[dict]:
    """
    One candle an hour, each with a YES ask and bid 1 cent either side of a price.

    Args:
        prices: The prices, in dollars, one an hour; None for an hour with no candle.
        start (int): The first one's hour after _T0.

    Returns:
        list[dict]: The candles.
    """
    return [_candle(_at(start + i), round(price + 0.01, 4), round(price - 0.01, 4), 1, 1)
            for i, price in enumerate(prices) if price is not None]


def _by_minute(prices: dict[int, float]) -> tuple[list[dict], list[dict]]:
    """
    A contract's hourly and one-minute candles, each quoted 1 cent either side of a price.

    Args:
        prices (dict[int, float]): Minutes after _T0, in order, to the price from
            then on, in dollars.

    Returns:
        tuple[list[dict], list[dict]]: The hourly candles, each the hour's last
            one-minute one, and the one-minute candles.
    """
    minutes = [_candle(_T0 + 60 * minute, round(price + 0.01, 4), round(price - 0.01, 4), 1, 1)
               for minute, price in prices.items()]
    return _hourly_from(minutes), minutes


def _hourly_from(minutes: list[dict]) -> list[dict]:
    """
    The hourly candles that one-minute candles give: the last one of each hour.

    Args:
        minutes (list[dict]): The one-minute candles, oldest first.

    Returns:
        list[dict]: The hourly candles.
    """
    last = {-(-candle["ts"] // _HOUR) * _HOUR: candle for candle in minutes}
    return [{**candle, "ts": hour} for hour, candle in last.items()]


def _figures(a: tuple[list, list], b: tuple[list, list], hour: int) -> dict:
    """
    The row of two contracts at one hour.

    Args:
        a (tuple[list, list]): Contract A's hourly and one-minute candles.
        b (tuple[list, list]): Contract B's.
        hour (int): The hour, in hours after _T0.

    Returns:
        dict: The row (_row).
    """
    return _row(_columns(a[0], b[0], [_at(hour)], minutes=(a[1], b[1])))


# A contract whose price stays at 60 cents, with a candle every 100 hours so that no quote
# grows too old
_STILL = _by_minute(dict.fromkeys(range(0, 60 * 1_000, 6_000), 0.60))
_WINDOW_HOURS = {"1h": 1, "1d": 24, "1w": 168, "1m": 720}


class _SlowPrices:
    """One contract's price at any minute, worked out one reading at a time from its candles."""

    def __init__(self, hourly: list[dict], minutes: list[dict]) -> None:
        """
        Take the contract's candles.

        Args:
            hourly (list[dict]): Its hourly candles.
            minutes (list[dict]): Its one-minute candles.
        """
        self._hourly, self._minutes = (
            ([c["ts"] for c in candles], candles)
            for candles in (sorted(hourly, key=lambda c: c["ts"]),
                            sorted(minutes, key=lambda c: c["ts"])))

    @staticmethod
    def _latest(times: list[int], candles: list[dict], after: int, by: int) -> dict | None:
        """The last candle that ended after one moment and by another; None when there is none."""
        found = bisect.bisect_right(times, by) - 1
        return candles[found] if found >= 0 and times[found] > after else None

    @staticmethod
    def _price(candle: dict | None) -> float | None:
        """Halfway between the YES ask and 1 minus the NO ask; None with no seller."""
        if candle is None or not 0 < candle["yes_ask_close"] < 1:
            return None
        return (candle["yes_ask_close"] + 1 - candle["no_ask_close"]) / 2

    def hour(self, end: int) -> list[float | None]:
        """
        Walk through one hour a minute at a time.

        Args:
            end (int): The hour's end, Unix seconds.

        Returns:
            list[float | None]: The price at its start and after each minute;
                all None when the last is not the hourly price, or when the hour
                has an hourly candle and no one-minute one.
        """
        hourly, minute = (self._latest(*candles, end - _HOUR, end)
                          for candles in (self._hourly, self._minutes))
        if hourly is not None and minute is None:
            return [None] * 61
        # An hourly candle may be 168 hours old at the hour's end, and no older
        opening = self._price(self._latest(*self._hourly, end - 168 * _HOUR - 1, end - _HOUR))
        run = []
        for moment in range(end - _HOUR, end + 1, 60):
            candle = self._latest(*self._minutes, end - _HOUR, moment)
            run.append(opening if candle is None else self._price(candle))
        want = self._price(self._latest(*self._hourly, end - 168 * _HOUR - 1, end))
        if (run[-1] is None) != (want is None) or (want is not None
                                                   and abs(run[-1] - want) > 1e-9):
            return [None] * 61
        return run


def _slow_volatility(contracts: list[_SlowPrices], end: int, hours: int) -> float | None:
    """
    Work out a volatility the slow way.

    Args:
        contracts (list[_SlowPrices]): One contract, or contract A then contract B
            for the gap between them.
        end (int): The window's end, Unix seconds.
        hours (int): The window's length.

    Returns:
        float | None: The standard deviation of the known moves, in dollars; None
            when fewer than half of them are known.
    """
    moves = []
    for back in range(hours):
        runs = [contract.hour(end - back * _HOUR) for contract in contracts]
        readings = [None if None in now else now[-1] - (now[0] if now[1:] else 0)
                    for now in zip(*runs, strict=True)]
        moves += [now - then for then, now in pairwise(readings)
                  if now is not None and then is not None]
    return float(np.std(moves)) if len(moves) >= 30 * hours else None


def _random_pair(rng: random.Random, hours: int = 12, counts: tuple = (5, 60, 400)
                 ) -> tuple[list, list]:
    """
    Two contracts' candles: the one-minute ones, and the hourly ones they give.

    Args:
        rng (random.Random): The source.
        hours (int): How many hours after _T0 they cover.
        counts (tuple): How many one-minute candles a contract may have.

    Returns:
        tuple[list, list]: Each contract's hourly candles, and its one-minute ones
            with a few left out.
    """
    hourly, minutes = [], []
    for _leg in range(2):
        made = []
        for minute in sorted(rng.sample(range(1, 60 * hours), rng.choice(counts))):
            # Now and then nobody offers YES (an ask of $1.00) or bids for it
            ask = 1.0 if rng.random() < 0.05 else rng.randint(3, 97) / 100
            bid = 0.0 if rng.random() < 0.2 else round(max(ask - 0.02, 0.01), 2)
            made.append(_candle(_T0 + 60 * minute, ask, bid, 1, 1))
        hourly.append(_hourly_from(made))
        minutes.append([candle for candle in made if rng.random() > 0.02])
    return hourly, minutes


class TestVolatility:
    """How much a price jumps from minute to minute, over an hour, a day, 7 days and 30 days."""

    def test_a_still_price_reads_exactly_0_over_every_window(self):
        row = _figures(_STILL, _STILL, 730)
        assert [row[name] for name in pair_features.VOLATILITY_COLUMNS] == [0.0] * 12

    def test_a_steady_climb_reads_exactly_0(self):
        # A hundredth of a cent a minute, for a day
        climb = _by_minute({m: 0.40 + 0.0001 * m for m in range(1_501)})
        row = _figures(climb, _STILL, 25)
        for suffix in ("1h", "1d"):
            assert row[f"a_volatility_{suffix}"] == row[f"spread_volatility_{suffix}"] == 0.0

    def test_the_largest_jumps_every_minute_read_the_same_over_every_window(self):
        # A jumps 96 cents up and down and B the other way, so the gap moves $1.92 a minute:
        # nearly the most it can, which the sums must still hold
        a, b = (_by_minute({m: 0.02 + 0.96 * ((m + odd) % 2) for m in range(60 * 721 + 1)})
                for odd in (0, 1))
        row = _figures(a, b, 721)
        for suffix in _WINDOW_HOURS:
            # As many moves up as down in an even number of minutes, so their average is 0
            assert row[f"a_volatility_{suffix}"] == pytest.approx(0.96, abs=1e-12)
            assert row[f"b_volatility_{suffix}"] == pytest.approx(0.96, abs=1e-12)
            assert row[f"spread_volatility_{suffix}"] == pytest.approx(1.92, abs=1e-12)

    def test_two_contracts_that_jump_together_leave_the_gap_still(self):
        a, b = (_by_minute({m: base + 0.02 * (m % 2) for m in range(1_501)})
                for base in (0.40, 0.60))
        row = _figures(a, b, 25)
        for suffix in ("1h", "1d"):
            assert row[f"a_volatility_{suffix}"] == row[f"b_volatility_{suffix}"] > 0.019
            assert row[f"spread_volatility_{suffix}"] == 0.0

    def test_a_jump_inside_an_hour_that_ends_where_it_began_counts_in_every_window(self):
        # The hourly prices never move
        there_and_back = _by_minute({**dict.fromkeys(range(0, 43000, 6000), 0.4),
                                     43_160: 0.50, 43_165: 0.40})
        assert {c["yes_ask_close"] for c in there_and_back[0]} == {0.41}
        row = _figures(there_and_back, _STILL, 720)
        for suffix, hours in _WINDOW_HOURS.items():
            want = _spread_of([0.10, -0.10], 60 * hours)
            assert row[f"a_volatility_{suffix}"] == pytest.approx(want, abs=1e-12)

    @pytest.mark.parametrize(("suffix", "hours"), _WINDOW_HOURS.items())
    def test_half_the_window_s_moves_must_be_known(self, suffix, hours):
        # A contract listed on the way has no price before its first candle. One that comes
        # half a window before the hour leaves half the moves, and a minute later one too few
        half = 60 * hours // 2
        for late, known in ((0, True), (1, False)):
            first = 60 * 721 - half + late
            listed = _by_minute(dict.fromkeys(range(first, 60 * 721 + 1, 6000), 0.4))
            row = _figures(listed, _STILL, 721)
            for name in ("a", "spread"):
                assert row[f"{name}_volatility_{suffix}"] == (0.0 if known else None)
            assert row[f"b_volatility_{suffix}"] == 0.0

    def test_a_minute_with_no_candle_keeps_the_last_price_until_it_is_a_week_old(self):
        # One jump of 10 cents, after 100 hours with no candle: one move in the window
        row = _figures(_by_minute({0: 0.40, 6_010: 0.50}), _STILL, 110)
        assert row["a_volatility_1d"] == pytest.approx(_spread_of([0.10], 1_440), abs=1e-12)
        # After 200 hours the old price has expired, so the jump has nothing to jump from
        row = _figures(_by_minute({0: 0.40, 12_010: 0.50}), _STILL, 215)
        assert row["a_volatility_1d"] == 0.0

    def test_the_hour_a_quote_grows_too_old_has_no_figure(self):
        # A's last candle is 168 hours old at the first hour's end: usable then, and not after.
        # No candle is missing, so each hour counts as complete, with no price in it
        hourly, minutes = _by_minute({0: 0.40})
        hours = [_at(168), _at(169), _at(170)]
        assert pair_features.minutes_complete(
            pair_features.leg_history(hourly), pair_features.leg_history(minutes),
            np.array(hours, dtype=np.int64)).tolist() == [True, True, True]
        columns = _columns(hourly, _STILL[0], hours, minutes=(minutes, _STILL[1]))
        assert columns["a_volatility_1h"][0] == 0.0
        assert np.isnan(columns["a_volatility_1h"][1:]).all()
        assert np.isnan(columns["a_yes_ask"][1:]).all()

    def test_a_missing_bid_counts_as_1_cent(self):
        # The ask stays at 20 cents while the 18 cent bid comes and goes: the price is
        # halfway to 18 cents, then halfway to 1 cent, a jump of 8.5 cents each minute
        minutes = [_candle(_T0 + 60 * m, 0.20, 0.0 if m % 2 else 0.18, 1, 1) for m in range(1_441)]
        row = _figures((_hourly_from(minutes), minutes), _STILL, 24)
        assert row["a_volatility_1h"] == pytest.approx(0.085, abs=1e-12)
        assert row["a_volatility_1d"] == pytest.approx(0.085, abs=1e-12)

    def test_a_move_across_a_minute_nobody_offers_yes_is_not_counted(self):
        # 40 cents, ten minutes with no seller (the candle's ask is $1.00), then 60 cents
        _hourly_prices, minutes = _by_minute({0: 0.40, 1_410: 0.40, 1_420: 0.60})
        gone = [*minutes[:1], {**_candle(0, 1.0, 0.39, 1, 1), "ts": minutes[1]["ts"]}, minutes[2]]
        for candles, want in ((minutes, _spread_of([0.20], 1_440)), (gone, 0.0)):
            row = _figures((_hourly_from(candles), candles), _STILL, 24)
            assert row["a_volatility_1d"] == pytest.approx(want, abs=1e-12)
            assert row["spread_volatility_1d"] == pytest.approx(want, abs=1e-12)

    def test_a_contract_with_no_one_minute_prices_empties_its_own_figures_and_the_gap_s(self):
        for known, other in (("b", "a"), ("a", "b")):
            minutes = {known: _STILL[1], other: None}
            row = _row(_columns(_STILL[0], _STILL[0], [_at(730)],
                                minutes=(minutes["a"], minutes["b"])))
            for suffix in _WINDOW_HOURS:
                assert row[f"{known}_volatility_{suffix}"] == 0.0
                assert row[f"{other}_volatility_{suffix}"] is None
                assert row[f"spread_volatility_{suffix}"] is None

    @pytest.mark.parametrize("left", [0, 1], ids=["none came", "they stop short"])
    def test_an_hour_with_candles_missing_is_left_out_and_never_read_as_calm(self, left):
        # In hour 20 the price rose 5 cents twice, and not all its one-minute candles came
        hourly, minutes = _by_minute({0: 0.40, 310: 0.50, 1_150: 0.55, 1_170: 0.60})
        cut = [*minutes[:2 + left]]
        at_20 = _figures((hourly, cut), _STILL, 20)
        assert at_20["a_volatility_1h"] is None and at_20["spread_volatility_1h"] is None
        assert at_20["b_volatility_1h"] == 0.0
        # The hours after it are read from the hourly price it ended on, and a longer window
        # goes by the moves it still knows: 60 fewer
        after = _figures((hourly, cut), _STILL, 24)
        assert after["a_volatility_1h"] == 0.0
        assert after["a_volatility_1d"] == after["spread_volatility_1d"] == pytest.approx(
            _spread_of([0.10], 1_440 - 60), abs=1e-12)
        whole = _figures((hourly, minutes), _STILL, 24)
        assert whole["a_volatility_1d"] == pytest.approx(
            _spread_of([0.10, 0.05, 0.05], 1_440), abs=1e-12)

    def test_minutes_complete(self):
        def before(prices: dict[int, float]) -> list[dict]:
            """One-minute candles in the hour up to hour 10, by minutes after its start."""
            return _by_minute({540 + minute: price for minute, price in prices.items()})[1]

        gone = _candle(_at(10), 1.0, 0.39, 1, 1)
        cases = [
            # (the hourly candles, the one-minute ones, whether they agree)
            (_hourly([0.40, 0.45], start=9), before({30: 0.45}), True),
            (_hourly([0.40, 0.45], start=9), before({30: 0.44}), False),
            (_hourly([0.40, 0.45], start=9), [], False),
            # The price ended where it began, so only the missing candle tells
            (_hourly([0.40, 0.40], start=9), [], False),
            (_hourly([0.40, 0.40], start=9), before({0: 0.40}), False),
            (_hourly([0.40, 0.40], start=9), before({1: 0.40}), True),
            # No candle at all in the hour, of either kind: nothing changed
            (_hourly([0.40], start=9), [], True),
            # Nobody offers YES at the end: no price in either
            ([*_hourly([0.40], start=9), gone], [{**gone, "ts": _at(10) - 60}], True),
            ([*_hourly([0.40], start=9), gone], [], False),
            # The only one-minute candle is from the hour before
            (_hourly([0.40, 0.45], start=9), before({0: 0.45}), False),
            # Neither kind has a price yet
            ([], [], True)]
        for hourly, minutes, want in cases:
            [got] = pair_features.minutes_complete(
                pair_features.leg_history(hourly), pair_features.leg_history(minutes),
                np.array([_at(10)], dtype=np.int64))
            assert got == want, (hourly, minutes)

    @pytest.mark.parametrize(("rounds", "hours", "counts"), [
        (40, 12, (5, 60, 400)), (5, 900, (400, 3_000, 9_000))], ids=["busy hours", "long lives"])
    def test_it_agrees_with_a_slow_separate_calculation(self, rounds, hours, counts):
        rng = random.Random(20261229)
        windows = {suffix: held for suffix, held in _WINDOW_HOURS.items() if held <= 2 * hours}
        filled = {f"{name}_volatility_{suffix}": 0 for name in ("a", "b", "spread")
                  for suffix in windows}
        empty = 0
        for _ in range(rounds):
            hourly, minutes = _random_pair(rng, hours, counts)
            # Whole hours, and a moment that is not on one
            moments = [_at(h) for h in rng.sample(range(hours // 2, hours + 3), 5)]
            moments.append(moments[0] + rng.randint(1, 3_599))
            columns = _columns(*hourly, moments, minutes=minutes)
            slow = [_SlowPrices(*candles) for candles in zip(hourly, minutes, strict=True)]
            for i, moment in enumerate(moments):
                for name, read in (("a", slow[:1]), ("b", slow[1:]), ("spread", slow)):
                    for suffix, held in windows.items():
                        got = columns[f"{name}_volatility_{suffix}"][i]
                        want = _slow_volatility(read, moment, held)
                        if want is None:
                            assert math.isnan(got), (moment, name, suffix)
                            empty += 1
                        else:
                            assert got == pytest.approx(want, abs=1e-12), (moment, name, suffix)
                            filled[f"{name}_volatility_{suffix}"] += want > 0
        # The comparison above compared numbers, not only empty values
        assert min(filled.values()) > 0 and empty > 0, (filled, empty)

    def test_the_percents_say_how_the_last_hour_and_day_compare_with_before(self):
        # A moves 1 cent and back in every hour for eight days, then stands still for a day
        # and at last moves 2 cents and back in the last hour. B never moves
        minutes = [_candle(_at(hour) + 60 * minute, 0.40 + up, 0.38 + up, 1, 1)
                   for hour in range(8 * 24)
                   for minute, up in ((0, 0.0), (20, 0.01), (40, 0.0))]
        minutes += [_candle(_at(9 * 24) - 60 * left, 0.40 + up, 0.38 + up, 1, 1)
                    for left, up in ((40, 0.02), (20, 0.0))]
        still = [_candle(_at(hour), 0.40, 0.38, 1, 1) for hour in range(0, 9 * 24, 24)]
        row = _row(_columns(_hourly_from(minutes), _hourly_from(still), [_at(9 * 24)],
                            minutes=(minutes, still)))
        hour = _spread_of([0.02, -0.02], 60)
        day = _spread_of([0.02, -0.02], 1_440)
        week = _spread_of([0.02, -0.02] + [0.01, -0.01] * 144, 10_080)
        for name in ("a", "spread"):
            assert row[f"{name}_volatility_pct_1h_of_1d"] == pytest.approx(100 * hour / day)
            assert row[f"{name}_volatility_pct_1h_of_1w"] == pytest.approx(100 * hour / week)
            assert row[f"{name}_volatility_pct_1d_of_1w"] == pytest.approx(100 * day / week)
        # All of the day's jumps came in its last hour; the day was quieter than the week
        assert row["a_volatility_pct_1h_of_1d"] == pytest.approx(100 * math.sqrt(24))
        assert row["a_volatility_pct_1d_of_1w"] < 100 < row["a_volatility_pct_1h_of_1w"]
        # Nothing to compare with when the price never moved
        assert row["b_volatility_1h"] == row["b_volatility_1w"] == 0.0
        for windows in ("1h_of_1d", "1h_of_1w", "1d_of_1w"):
            assert row[f"b_volatility_pct_{windows}"] is None

    def test_a_percent_is_empty_when_either_window_has_no_figure(self):
        # Priced for three days: the hour and the day have a figure, the week has none
        hourly, minutes = _HAND_A[-3:], _HAND_MINUTES_A
        row = _row(_columns(hourly, hourly, [_H], minutes=(minutes, minutes)))
        assert row["a_volatility_1d"] is not None and row["a_volatility_1w"] is None
        assert row["a_volatility_pct_1h_of_1d"] is not None
        assert row["a_volatility_pct_1h_of_1w"] is row["a_volatility_pct_1d_of_1w"] is None
        # The hour has no figure, the day and the week do
        row = _row(_columns(_HAND_A, _HAND_A, [_H], minutes=(minutes[:-3], minutes[:-3])))
        assert row["a_volatility_1h"] is None and row["a_volatility_1d"] is not None
        assert row["a_volatility_pct_1h_of_1d"] is row["a_volatility_pct_1h_of_1w"] is None
        assert row["a_volatility_pct_1d_of_1w"] is not None

    def test_one_hour_alone_reads_the_same_as_among_many(self):
        # A live run asks for one hour and the database's writer for all of them
        hours = list(range(_at(10), _at(760), _HOUR))
        minutes = (_HAND_MINUTES_A, _HAND_MINUTES_B)
        many = _columns(_HAND_A, _HAND_B, hours, minutes=minutes)
        for i in range(0, len(hours), 37):
            alone = _columns(_HAND_A, _HAND_B, [hours[i]], minutes=minutes)
            for name in (*pair_features.VOLATILITY_COLUMNS,
                         *pair_features.VOLATILITY_RATIO_COLUMNS):
                assert _same(alone[name], many[name][i:i + 1]), (i, name)

    def test_a_live_run_s_30_days_of_candles_give_the_stored_figures(self):
        # The writer hands over a contract's whole life; a live run asks for the longest window
        # up to the scoring hour, and Kalshi returns both ends of what it is asked for
        rng = random.Random(7)
        above_0 = 0
        for _ in range(4):
            hourly, minutes = _random_pair(rng, 900, (2_000, 9_000))
            hours = [_at(h) for h in (30, 400, 725, 800, 890)]
            stored = _columns(*hourly, hours, minutes=minutes)
            for i, hour in enumerate(hours):
                live = _columns(*hourly, [hour], minutes=[
                    [c for c in candles if hour - 720 * _HOUR <= c["ts"] <= hour]
                    for candles in minutes])
                for name in (*pair_features.VOLATILITY_COLUMNS,
                             *pair_features.VOLATILITY_RATIO_COLUMNS):
                    assert _same(live[name], stored[name][i:i + 1]), (hour, name)
                    above_0 += bool(stored[name][i] > 0)
        assert above_0 > 100


class TestPercentDifferences:
    """How far apart the two contracts' volumes, and their open interests, are in percent."""

    @staticmethod
    def _of(a: float | None, b: float | None) -> dict:
        """
        One hour's row for two contracts that each have one candle, ending at that hour.

        Args:
            a (float | None): Contract A's volume and open interest; None for unreadable.
            b (float | None): Contract B's.

        Returns:
            dict: The row (_row).
        """
        legs = [[{"ts": _H, "yes_ask_close": 0.5, "volume": count, "open_interest": count}]
                for count in (a, b)]
        return _row(_columns(*legs, [_H]))

    @pytest.mark.parametrize(("a", "b", "want"), [
        (100, 300, 100.0),      # 200 more, over an average of 200
        (300, 100, -100.0),     # the same gap the other way round
        (50, 50, 0.0),
        (0, 0, 0.0),            # neither has any: no difference, not an unknown one
        (0, 7, 200.0),          # only B has any: as far apart as two can be, however few
        (0.01, 0, -200.0),
        (0, 1e12, 200.0),
        (None, 5, None),
        (5, None, None),
        (None, None, None),
    ])
    def test_the_gap_over_the_average_of_the_two(self, a, b, want):
        row = self._of(a, b)
        size = None if want is None else abs(want)
        for suffix in config.PAIR_VOLUME_DIFF_WINDOWS:
            assert row[f"volume_diff_pct_{suffix}"] == want
            assert row[f"volume_abs_diff_pct_{suffix}"] == size
        assert row["open_interest_diff_pct"] == want
        assert row["open_interest_abs_diff_pct"] == size

    def test_swapping_the_contracts_flips_the_sign_and_keeps_the_size(self):
        rng = random.Random(1226)
        for _ in range(200):
            a, b = rng.randint(0, 10**6) / 4, rng.randint(0, 10**6) / 4
            one, other = self._of(a, b), self._of(b, a)
            assert -200.0 <= one["volume_diff_pct_1d"] <= 200.0
            assert one["volume_diff_pct_1d"] == -other["volume_diff_pct_1d"]
            assert one["volume_abs_diff_pct_1d"] == other["volume_abs_diff_pct_1d"]

    def test_open_interest_past_the_age_limit_is_not_compared_but_volume_is(self):
        # Both candles are eight days old: too old for a quote or an open
        # interest, while the week's volumes are known to be nothing
        legs = [[_candle(_H - 8 * 86_400, 0.5, 0.4, 5, count)] for count in (100, 300)]
        row = _row(_columns(*legs, [_H]))
        assert row["open_interest_diff_pct"] is None
        assert row["open_interest_abs_diff_pct"] is None
        assert row["volume_diff_pct_1w"] == row["volume_abs_diff_pct_1w"] == 0.0


class TestDeadlineEndTs:
    """The moment a stated deadline ends: 00:00 UTC on the day after it."""

    def test_values(self):
        # 2025-02-15 00:00 UTC
        assert pair_features.deadline_end_ts(date(2025, 2, 14)) == 1_739_577_600
        # A year's last day ends at the next year's first moment
        assert pair_features.deadline_end_ts(date(2025, 12, 31)) == int(
            datetime(2026, 1, 1, tzinfo=UTC).timestamp())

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

    def test_only_a_date_is_read(self):
        with pytest.raises(ValueError):
            pair_features.deadline_end_ts(datetime(2025, 2, 14, tzinfo=UTC))


class TestStatedOrder:
    """stated_order only reshapes scanner.same_event_ladder's answer."""

    def test_an_unread_deadline_gives_no_order(self):
        assert pair_features.stated_order(None, date(2026, 9, 23)) is None
        assert pair_features.stated_order(date(2026, 9, 23), None) is None
        assert pair_features.stated_order(None, None) is None


class TestPairColumns:
    """The pair facts a model may read: ladder, gap_days and the event types."""

    def test_values(self):
        no_type = dict.fromkeys(event_types.EVENT_TYPE_COLUMNS, 0)
        assert pair_features.pair_columns(
            date(2025, 3, 14), date(2025, 3, 28), same_event=True,
            event_title="When will Anduril officially announce an IPO?",
            title="Will Anduril IPO by Mar 14, 2025?") == {
                "ladder": 1, "gap_days": 14, **no_type, "type_ipo": 1, "decided_by_one": 1}
        assert pair_features.pair_columns(
            date(2025, 2, 14), date(2025, 2, 28), same_event=False,
            event_title=None, title=None) == {"ladder": 0, "gap_days": 14, **no_type}
        # The keys are the pair facts a model may read
        assert tuple(pair_features.pair_columns(
            date(2025, 1, 1), date(2025, 1, 2), same_event=False, event_title="x", title="y")
        ) == pair_features.PAIR_INPUT_COLUMNS == _PAIR_FACTS

    def test_a_deadline_order_other_than_a_before_b_is_refused(self):
        # The wrong way round
        with pytest.raises(ValueError):
            pair_features.pair_columns(date(2025, 3, 28), date(2025, 3, 14), same_event=True,
                                       event_title=None, title=None)

    def test_same_event_must_be_true_or_false(self):
        with pytest.raises(ValueError):
            pair_features.pair_columns(date(2025, 3, 14), date(2025, 3, 28),
                                       same_event=None, event_title=None, title=None)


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

    @pytest.mark.parametrize("leg_labels", [
        {"a": ("Crypto", ("BTC",))},                                   # no b
        {"a": ("Crypto", "BTC"), "b": (None, ())},                     # tags one string
        {"a": (7, ()), "b": (None, ())},                               # category not text
        {"a": ("Crypto", (7,)), "b": (None, ())},                      # a tag not text
        {"a": ("Crypto",), "b": (None, ())},                           # no tags at all
    ])
    def test_bad_labels_are_refused(self, leg_labels):
        with pytest.raises(ValueError):
            pair_features.onehot_row(self._COLUMNS, leg_labels)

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

    @pytest.mark.parametrize("entry", [("Crypto",), ("Crypto", "BTC")])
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


class TestContractColumns:
    """One contract's own hourly columns, which are its half of its pair's rows."""

    @staticmethod
    def _own(candles, hours, *, deadline: date, trades=None, minutes=None) -> dict:
        """
        Work out one contract's columns with no pair in sight.

        Args:
            candles (list[dict]): Its hourly candles.
            hours: The hours, Unix seconds.
            deadline (date): Its stated deadline.
            trades: Its trades; None when they are not known.
            minutes: Its one-minute candles; None when they are not known.

        Returns:
            dict[str, np.ndarray]: contract_columns' answer.
        """
        return pair_features.contract_columns(
            pair_features.leg_history(candles), np.asarray(hours, dtype=np.int64),
            deadline_ts=pair_features.deadline_end_ts(deadline),
            trades=None if trades is None else pair_features.trade_history(trades),
            minutes=None if minutes is None else pair_features.leg_history(minutes))

    @pytest.mark.parametrize(("a", "b"), fx.PAIRS, ids=[a.ticker for a, _b in fx.PAIRS])
    def test_a_pair_s_rows_hold_what_each_contract_has_on_its_own(self, a, b):
        def minutes_of(contract: fx.Contract) -> list[dict] | None:
            """A contract's one-minute candles as the fetch stores them; None when not known."""
            if contract.minutes is None:
                return None
            return _fixture_candles(dataclasses.replace(contract, candles=contract.minutes))

        def trades_of(contract: fx.Contract):
            """A contract's trades as a TradeHistory; None when not known."""
            return None if contract.trades is None else pair_features.trade_history(contract.trades)

        end = min(a.close_ts, b.close_ts, a.settlement_ts, b.settlement_ts)
        hours = pair_features.pair_hours(*(pair_features.leg_history(_fixture_candles(leg))
                                           for leg in (a, b)), end_ts=end)
        pair = _columns(_fixture_candles(a), _fixture_candles(b), hours,
                        deadlines=(a.stated_deadline, b.stated_deadline),
                        trades=(trades_of(a), trades_of(b)),
                        minutes=(minutes_of(a), minutes_of(b)))
        earlier = 0
        for letter, contract in (("a", a), ("b", b)):
            # Its own hours, from its first candle: up to a month before its pair's first
            own_hours = pair_features.contract_hours(
                pair_features.leg_history(_fixture_candles(contract)), end_ts=end)
            earlier += own_hours.size > hours.size
            shared = slice(own_hours.size - hours.size, None)
            assert own_hours[shared].tolist() == hours.tolist()
            own = self._own(_fixture_candles(contract), own_hours,
                            deadline=contract.stated_deadline, trades=contract.trades,
                            minutes=minutes_of(contract))
            for name in pair_features.CONTRACT_COLUMNS:
                # The very same bits, a missing value's included
                assert own[name][shared].tobytes() == pair[f"{letter}_{name}"].tobytes(), (
                    letter, name)
        # In every one of these pairs one contract had prices before the other
        assert earlier == 1

    def test_a_pair_s_rows_with_gaps_hold_what_each_contract_has_on_its_own(self):
        # A's one-minute prices and B's trades are not known, and both contracts go days
        # with no price. The moments start before either has a candle, are in no order, and
        # three of them are not on the hour
        moments = [_at(700) + 1_234, *range(_at(-3), _at(760), _HOUR), _at(20) + 1_234,
                   _at(743) + 1]
        pair = _columns(_HAND_A, _HAND_B, moments,
                        trades=(pair_features.trade_history(_HAND_TRADES_A), None),
                        minutes=(None, _HAND_MINUTES_B))
        for letter, candles, deadline, trades, minutes in (
                ("a", _HAND_A, _HAND_DEADLINES[0], _HAND_TRADES_A, None),
                ("b", _HAND_B, _HAND_DEADLINES[1], None, _HAND_MINUTES_B)):
            own = self._own(candles, moments, deadline=deadline, trades=trades, minutes=minutes)
            for name in pair_features.CONTRACT_COLUMNS:
                assert own[name].tobytes() == pair[f"{letter}_{name}"].tobytes(), (letter, name)

    def test_exactly_its_columns_in_order_and_then_quoted(self):
        own = self._own([
            _candle(_at(0), 0.30, 0.28, 1, 1),
            _candle(_at(1), 1.0, 0.28, 1, 1),  # nobody sells YES
            {**_candle(_at(2), 0.30, 0.28, 1, 1), "no_ask_close": None},
        ], [_at(0), _at(1), _at(2)], deadline=_HAND_DEADLINES[0])
        assert tuple(own) == (*pair_features.CONTRACT_COLUMNS, "quoted")
        for name, values in own.items():
            assert values.shape == (3,), name
            assert values.dtype == (np.int64 if name == "quoted" else np.float64), name
        # A missing ask shows only here: it leaves a pair no gate_mid_spread, so the pair
        # is unbuyable whatever quoted says. TestBuyable tests quoted's other rules
        assert own["quoted"].tolist() == [1, 0, 0]

    def test_each_contract_s_one_minute_prices_are_worked_out_once(self, monkeypatch):
        # A contract's own volatilities and the gap's are read from the same prices. Worked
        # out a second time they would be the same, so only counting the calls shows it
        real, read = pair_features._minute_prices, []

        def noted(hourly, minutes, ends):
            """_minute_prices, noting how many one-minute candles it was given."""
            read.append(minutes.ts.size)
            return real(hourly, minutes, ends)

        monkeypatch.setattr(pair_features, "_minute_prices", noted)
        _columns(_HAND_A, _HAND_B, range(_at(10), _at(760), _HOUR),
                 minutes=(_HAND_MINUTES_A, _HAND_MINUTES_B))
        # Once for A and once for B, which have 12 and 11 of them
        assert read == [len(_HAND_MINUTES_A), len(_HAND_MINUTES_B)] == [12, 11]

    @pytest.mark.parametrize("change", [
        {"hours": np.array([float(_H)])},
        # The trades as they are cached, not as trade_history reads them
        {"trades": _HAND_TRADES_A},
    ])
    def test_bad_arguments_are_refused(self, change):
        arguments = {"hours": np.array([_H]), "deadline_ts": _H, "trades": None,
                     "minutes": None, **change}
        with pytest.raises(ValueError):
            pair_features.contract_columns(
                pair_features.leg_history(_HAND_A), arguments.pop("hours"), **arguments)


def test_contract_draw_is_the_blake2b_rule():
    """contract_draw is the 8-byte BLAKE2b hash of 'TICKER\\0hour', big-endian, over 2^64."""
    digest = hashlib.blake2b(b"KX-A\x001767225600", digest_size=8).digest()
    want = int.from_bytes(digest, "big") / 2 ** 64
    # An hour from a list of hours is numpy's own kind of whole number
    for hour in (1_767_225_600, np.int64(1_767_225_600)):
        assert pair_features.contract_draw("KX-A", hour) == want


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

    def test_changed_windows_are_refused(self, monkeypatch):
        # SNAPSHOT_COLUMNS and COLUMN_MEANINGS were built from the windows at import.
        # The same names, but the hour window two hours long, which the
        # meanings built at import would misstate
        windows = (("1h", 7_200), ("1d", 86_400), ("1w", 604_800), ("1m", 2_592_000))
        assert windows != config.PAIR_FEATURE_WINDOWS
        monkeypatch.setattr(config, "PAIR_FEATURE_WINDOWS", windows)
        with pytest.raises(ValueError, match="PAIR_FEATURE_WINDOWS"):
            _columns(_HAND_A, _HAND_B, [_H])
        # A contract's columns alone are named after them too
        with pytest.raises(ValueError, match="PAIR_FEATURE_WINDOWS"):
            pair_features.contract_columns(
                pair_features.leg_history(_HAND_A), np.array([_H]), deadline_ts=_H,
                trades=None, minutes=None)

    @pytest.mark.parametrize("change", [
        {"hours": np.array([float(_H)])},
        {"a": "not a leg"},
        {"deadline_a_ts": float(_H)},
        {"fee_multiplier_a": float("nan")},
        {"fee_multiplier_a": -0.5},
        {"minutes_b": [_candle(_H, 0.5, 0.4, 1, 1)]},
        {"trades_b": [(_H * 1_000, 0.5, 1, "yes")]},
        {"later_contracts": ["not a contract"]},
        # A deadline that is not after contract B's
        {"later_contracts": [_later(_HAND_B, _H)]},
        # The later of the two given first
        {"later_contracts": [_later(_HAND_B, _H + 7_200), _later(_HAND_B, _H + 3_600)]},
    ])
    def test_bad_arguments_are_refused(self, change):
        leg = pair_features.leg_history(_HAND_A)
        arguments = {"a": leg, "b": leg, "hours": np.array([_H]), "deadline_a_ts": _H,
                     "deadline_b_ts": _H, "fee_multiplier_a": 1.0, "fee_multiplier_b": 1.0,
                     "trades_a": None, "trades_b": None, "minutes_a": None, "minutes_b": None,
                     "later_contracts": (), **change}
        with pytest.raises(ValueError):
            pair_features.snapshot_columns(
                arguments.pop("a"), arguments.pop("b"), arguments.pop("hours"), **arguments)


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
    imports config, event_types (the kind of event a title is about),
    historical (the usable YES ask rule) and scanner (the shared order of
    two stated deadlines), never the backtest, the depth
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
        assert package == {"config", "event_types", "historical", "scanner"}
