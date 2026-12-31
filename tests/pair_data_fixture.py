"""
File: pair_data_fixture.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Writes the test pair database: a small SQLite file in the pair database's
    own layout (kalshi_betting/pair_db.py's create_tables and finish_layout,
    the two steps its writer runs), so tests can read
    a realistic one without building a real one. A pair here is a time-series
    pair: YES on contract A, whose wording states the earlier deadline, and NO
    on contract B, the later one. It holds four pairs of eight contracts, one
    for each way a pair can settle:

      1. Bitcoin reaching $120,000 by Mar 14 / by Mar 28, 2025: two rungs of
         one event's ladder (Crypto, tag BTC). The event happened on Mar 10,
         before both deadlines, so both settled YES and the pair paid $1.
         Seven hourly rows.
      2. A federal government shutdown by Feb 14 / by Feb 28, 2025: two
         events of two series (Politics, tag Congress, for A; B's series is
         not on Kalshi's list of series, so B has no category and no tags).
         No shutdown, so both settled NO and the pair paid $1. Thirty-one
         hourly rows. Contract B trades only every six hours, so its quotes
         age between candles, and in the last six hours nobody bids YES on
         contract A: there a_yes_bid, mid_spread, bid_spread and a_width are
         empty (NULL), a_no_ask is $0.99, and gate_mid_spread is read from
         that raw NO ask.
      3. Starship reaching orbit by Jun 1 / by Jun 15, 2025: two rungs of one
         event's ladder (Science and Technology, tags Space and SpaceX). It
         reached orbit on Jun 5, between the deadlines: A settled NO and B
         YES, and the pair paid $0. Eight hourly rows. Its two contracts are
         the only ones whose trades and one-minute prices are known, so the
         only ones with a net buying or a volatility. B's one-minute prices
         for the hour to 19:00 stop short of its hourly price, so its moves in
         that hour are not known.
      4. Ethereum reaching $5,000 by May 9 / by May 23, 2025: two events of
         two series (Crypto, tag ETH). A settled YES and B NO, which nested
         deadlines rule out: impossible = 1, pair_paid empty (NULL), kept in
         the pairs table and left out of the modelling view. Six hourly rows;
         B's one recent candle is 164 hours old at the first and 169 at the
         last, so in the last row B's quote is past the 168-hour limit
         (config.PAIR_FEATURE_MAX_CARRY_HOURS) and counts as missing: B's
         quotes and open interest are empty there, and b_quote_age_h still
         reads 169.

    Each row's values are worked out here from each contract's hourly
    candles (CONTRACTS), by the meanings pair_features.COLUMN_MEANINGS gives:
    a quote comes from the latest candle at or before the hour, up to the
    168-hour limit; the spreads, cost, fee (config.fee_per_pair_approx at
    each contract's fee multiplier) and break-even follow from the quotes;
    a net buying sums the contract's trades in its 7-day window (at least 5);
    a volatility is the standard deviation of the minute-to-minute moves in its
    window, of which at least half must be known; a volatility percent is a
    shorter window's in percent of a longer one's, when that one is above 0;
    no contract asks a question at a third deadline, so
    gap_over_neighbour_pace is always empty;
    both mid spreads come from config.time_series_mid_spread; a movement is
    the value at the hour minus the value one window earlier; a volume sums
    the candles in the window; a pair is buyable when both YES asks lie
    within config.PAIR_FEATURE_QUOTE_RANGE, neither quote is crossed, the
    Kelly gate's mid spread is above 0 and cost plus fee is below $1. Hours
    to deadline are measured to the start (00:00 UTC) of the day after the
    stated deadline, the moment pair_features.deadline_end_ts gives, worked
    out separately here so the tests can check one against the other.
    The one-hot columns are named here as leg, kind and Kalshi's label in
    lower case (a_cat_crypto, b_tag_spacex), one for every category and tag
    some pair's contract carries, and every pair has its one-hot row. The
    meta table is complete: format, model_input_columns, the left-out
    counts (impossible is 1, the one impossible pair; the others are
    made-up counts of pairs a build left out), the single-contract counts,
    start and end dates and the rest.

    Each of the eight contracts is also stored on its own: a row of
    single_contracts (numbered in ticker order) and, in contract_hours, one
    row for each whole hour from its first candle up to its close at which
    it has a quoted price (question_of, contract_rows). A contract's values
    are worked out as its a_ or b_ columns in a pair are.

Dependencies:
    Imports kalshi_betting.config (the format, the start date, the windows,
    the quote age limit, the buyable quote range, the fee and mid-spread
    formulas, PRICE_EPSILON),
    event_types (what kind of event a title is about),
    pair_db (create_tables, finish_layout, OnehotColumn, the meta keys),
    pair_features (the snapshot and contract column names, model_input_columns)
    and scanner (the pair finder's grouping key and its question label).
    tests/conftest.py imports it for the
    pair_data_db fixture, and the tests import it to compare what they read
    with what was written.

Notes:
    All eight contracts are charged the full fee (a fee multiplier of 1.0),
    the only multiplier config.CONFIRMED_FEE_MULTIPLIERS holds. The values
    are plain Python floats, so sums such as an ask spread carry the usual
    float rounding (0.06999999999999999); compare them with pytest.approx.
"""
import functools
import hashlib
import json
import math
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from pathlib import Path

from kalshi_betting import config, event_types, pair_db, pair_features, scanner

_HOUR = 3_600


def _ts(text: str) -> int:
    """
    Read a UTC time written as "YYYY-MM-DD HH:MM" as Unix seconds.

    Args:
        text (str): The time, in UTC.

    Returns:
        int: Unix seconds.
    """
    return int(datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=UTC).timestamp())


@dataclass(frozen=True)
class Candle:
    """
    One hourly candle of a contract, as the pair database reads it.

    Attributes:
        ts (int): The end of the candle's hour, in Unix seconds (UTC).
        yes_ask (float): The YES ask at the hour's end, in dollars.
        yes_bid (float | None): The YES bid at the hour's end, in dollars;
            None when nobody bids YES.
        volume (float): Contracts traded in the hour.
        open_interest (float): Contracts held open at the hour's end.
    """
    ts: int
    yes_ask: float
    yes_bid: float | None
    volume: float
    open_interest: float


@dataclass(frozen=True)
class Contract:
    """
    One settled contract of the test database, with its hourly candles.

    Attributes:
        ticker (str): Its Kalshi ticker.
        event_ticker (str): Its event's ticker.
        series (str): Its series' ticker.
        event_title (str): Its event's title.
        title (str): Its own title.
        subtitle (str): Its outcome label.
        category (str | None): Its series' Kalshi category; None when the
            series is not on Kalshi's list of series.
        tags (tuple[str, ...]): Its series' Kalshi tags.
        stated_deadline (date): The deadline its wording states.
        open_ts (int): When its market opened, Unix seconds.
        close_ts (int): When its market closed, Unix seconds.
        settlement_ts (int): When it settled, Unix seconds.
        result (str): "yes" or "no".
        fee_multiplier (float): The share of the standard fee it is charged.
        candles (tuple[Candle, ...]): Its hourly candles, oldest first.
        trades (tuple[tuple, ...] | None): Its trades as (time in Unix
            milliseconds, YES price, contracts, the side whose ask was paid),
            oldest first; None when they are not known in full.
        minutes (tuple[Candle, ...] | None): Its one-minute candles, oldest
            first; None when they are not known.
    """
    ticker: str
    event_ticker: str
    series: str
    event_title: str
    title: str
    subtitle: str
    category: str | None
    tags: tuple[str, ...]
    stated_deadline: date
    open_ts: int
    close_ts: int
    settlement_ts: int
    result: str
    fee_multiplier: float
    candles: tuple[Candle, ...]
    trades: tuple[tuple, ...] | None = None
    minutes: tuple[Candle, ...] | None = None


def _hourly(start: str, asks: list[float], bids: list[float | None],
            volumes: list[float], open_interest: list[float],
            every_hours: int = 1) -> tuple[Candle, ...]:
    """
    Make a run of candles, one every every_hours hours from start.

    Args:
        start (str): The first candle's time, "YYYY-MM-DD HH:MM" UTC.
        asks (list[float]): The YES asks, one per candle.
        bids (list[float | None]): The YES bids, one per candle (None: no bid).
        volumes (list[float]): The volumes, one per candle.
        open_interest (list[float]): The open interests, one per candle.
        every_hours (int): Hours between candles.

    Returns:
        tuple[Candle, ...]: The candles, oldest first.
    """
    first = _ts(start)
    assert len(asks) == len(bids) == len(volumes) == len(open_interest)
    return tuple(Candle(first + i * every_hours * _HOUR, ask, bid, volume, oi)
                 for i, (ask, bid, volume, oi)
                 in enumerate(zip(asks, bids, volumes, open_interest, strict=True)))


def _one(at: str, ask: float, bid: float | None, volume: float, oi: float) -> Candle:
    """
    Make one candle.

    Args:
        at (str): Its time, "YYYY-MM-DD HH:MM" UTC.
        ask (float): Its YES ask, in dollars.
        bid (float | None): Its YES bid, in dollars (None: no bid).
        volume (float): Contracts traded in its hour.
        oi (float): Contracts held open.

    Returns:
        Candle: The candle.
    """
    return Candle(_ts(at), ask, bid, volume, oi)


def _trade(at: str, yes_price: float, contracts: float, side: str) -> tuple:
    """
    Make one trade as the trades cache holds it.

    Args:
        at (str): When it happened, "YYYY-MM-DD HH:MM" UTC.
        yes_price (float): The YES price, in dollars.
        contracts (float): How many contracts.
        side (str): "yes" when someone paid the ask for YES, "no" for NO.

    Returns:
        tuple: (Unix milliseconds, YES price, contracts, side).
    """
    return (_ts(at) * 1_000, yes_price, contracts, side)


def _minutely(day: str, *quotes: tuple[str, float, float]) -> tuple[Candle, ...]:
    """
    Make one-minute candles on one day.

    Args:
        day (str): The day, "YYYY-MM-DD" UTC.
        *quotes (tuple[str, float, float]): Each candle's end ("HH:MM"), YES
            ask and YES bid.

    Returns:
        tuple[Candle, ...]: The candles, oldest first, with no trades in them.
    """
    return tuple(Candle(_ts(f"{day} {at}"), ask, bid, 0, 0) for at, ask, bid in quotes)


_BTC_EVENT = "When will Bitcoin reach $120,000?"
_STARSHIP_EVENT = "When will Starship reach orbit?"

# The eight contracts, two per pair, A (the earlier stated deadline) first
CONTRACTS: tuple[Contract, ...] = (
    # Pair 1: one event's ladder; it happened on Mar 10 at 15:30, so both
    # markets closed then and both settled YES
    Contract(
        "KXBTCREACH-25-MAR14", "KXBTCREACH-25", "KXBTCREACH", _BTC_EVENT,
        "Will Bitcoin reach $120,000 by Mar 14, 2025?", "By Mar 14, 2025",
        "Crypto", ("BTC",), date(2025, 3, 14),
        _ts("2025-01-06 15:00"), _ts("2025-03-10 15:30"), _ts("2025-03-10 16:00"),
        "yes", 1.0,
        (_one("2025-02-07 12:00", 0.08, 0.06, 40, 900),
         _one("2025-03-03 09:00", 0.21, 0.19, 120, 2_400),
         _one("2025-03-09 09:00", 0.44, 0.41, 310, 3_100),
         _one("2025-03-10 08:00", 0.55, 0.52, 150, 3_300),
         *_hourly("2025-03-10 09:00", [0.57, 0.60, 0.66], [0.54, 0.58, 0.63],
                  [180, 260, 420], [3_350, 3_420, 3_600]),
         *_hourly("2025-03-10 13:00", [0.74, 0.86, 0.95], [0.71, 0.83, 0.93],
                  [510, 880, 1_400], [3_800, 4_100, 4_500]))),
    Contract(
        "KXBTCREACH-25-MAR28", "KXBTCREACH-25", "KXBTCREACH", _BTC_EVENT,
        "Will Bitcoin reach $120,000 by Mar 28, 2025?", "By Mar 28, 2025",
        "Crypto", ("BTC",), date(2025, 3, 28),
        _ts("2025-03-10 08:30"), _ts("2025-03-10 15:30"), _ts("2025-03-10 16:05"),
        "yes", 1.0,
        _hourly("2025-03-10 09:00", [0.70, 0.72, 0.76, 0.79, 0.84, 0.92, 0.97],
                [0.66, 0.69, 0.73, 0.76, 0.81, 0.89, 0.95],
                [60, 90, 140, 150, 230, 400, 700],
                [500, 560, 640, 700, 820, 1_000, 1_250])),
    # Pair 2: two events of two series; no shutdown, so both settled NO. A
    # has hourly candles and loses its YES bid for its last six hours; B
    # trades every six hours
    Contract(
        "KXGOVSHUT-25FEB14", "KXGOVSHUT-25FEB14", "KXGOVSHUT",
        "Government shutdown by Feb 14, 2025?",
        "Will the federal government shut down by Feb 14, 2025?", "By Feb 14, 2025",
        "Politics", ("Congress",), date(2025, 2, 14),
        _ts("2025-01-20 15:00"), _ts("2025-02-14 22:00"), _ts("2025-02-15 15:00"),
        "no", 1.0,
        (_one("2025-02-12 12:00", 0.09, 0.07, 75, 5_200),
         *_hourly("2025-02-13 12:00",
                  [0.08] * 6 + [0.07] * 8 + [0.06] * 8 + [0.05] * 6 + [0.03] * 6,
                  [0.06] * 6 + [0.05] * 8 + [0.04] * 8 + [0.02] * 6 + [None] * 6,
                  [30, 25, 20, 18, 22, 40, 35, 30, 28, 26, 15, 12, 10, 9, 14, 20, 24, 30,
                   35, 33, 31, 29, 45, 50, 55, 60, 64, 70, 20, 15, 12, 10, 8, 6],
                  [5_250 + 10 * i for i in range(34)]))),
    Contract(
        "KXGOVSHUTLATE-25FEB28", "KXGOVSHUTLATE-25FEB28", "KXGOVSHUTLATE",
        "Government shutdown by Feb 28, 2025?",
        "Will the federal government shut down by Feb 28, 2025?", "By Feb 28, 2025",
        None, (), date(2025, 2, 28),
        _ts("2025-02-10 15:00"), _ts("2025-02-28 22:00"), _ts("2025-03-01 15:00"),
        "no", 1.0,
        _hourly("2025-02-13 15:00", [0.14, 0.13, 0.13, 0.12, 0.12, 0.11],
                [0.11, 0.10, 0.10, 0.09, 0.09, 0.08],
                [12, 8, 5, 9, 14, 11], [800, 810, 815, 830, 850, 860], every_hours=6)),
    # Pair 3: one event's ladder; Starship reached orbit on Jun 5, between
    # the two deadlines: A settled NO when its deadline passed, B YES
    Contract(
        "KXSTARSHIP-25-JUN01", "KXSTARSHIP-25", "KXSTARSHIP", _STARSHIP_EVENT,
        "Will Starship reach orbit by Jun 1, 2025?", "By Jun 1, 2025",
        "Science and Technology", ("Space", "SpaceX"), date(2025, 6, 1),
        _ts("2025-04-01 14:00"), _ts("2025-06-01 22:00"), _ts("2025-06-02 14:00"),
        "no", 1.0,
        (_one("2025-05-02 14:00", 0.35, 0.31, 60, 1_900),
         _one("2025-05-25 14:00", 0.22, 0.19, 85, 2_600),
         _one("2025-05-31 14:00", 0.12, 0.10, 140, 2_900),
         *_hourly("2025-06-01 13:00", [0.10, 0.09, 0.09, 0.08, 0.07, 0.06, 0.05, 0.04, 0.03],
                  [0.08, 0.07, 0.07, 0.06, 0.05, 0.04, 0.03, 0.02, 0.01],
                  [50, 70, 65, 90, 110, 130, 150, 160, 210],
                  [2_950, 2_960, 2_970, 2_990, 3_020, 3_050, 3_080, 3_100, 3_150])),
        # The first is more than 7 days before the pair's later hours, so it
        # leaves the net buying window during its rows
        (_trade("2025-05-25 16:00", 0.21, 300, "yes"), _trade("2025-05-28 09:30", 0.15, 40, "no"),
         _trade("2025-05-31 13:20", 0.12, 25.5, "yes"), _trade("2025-06-01 12:45", 0.10, 60, "no"),
         _trade("2025-06-01 13:10", 0.09, 14.5, "yes"), _trade("2025-06-01 14:00", 0.09, 80, "no"),
         _trade("2025-06-01 18:15", 0.05, 100, "no")),
        # In the hour to 15:00 only trades happen, at a price that stays put; in
        # the hour to 17:00 the price drops and comes most of the way back
        (*_minutely("2025-05-02", ("13:20", 0.35, 0.31)),
         *_minutely("2025-05-25", ("13:20", 0.22, 0.19)),
         *_minutely("2025-05-31", ("13:20", 0.12, 0.10)),
         *_minutely("2025-06-01", ("12:20", 0.10, 0.08),
                    ("13:05", 0.11, 0.08), ("13:40", 0.09, 0.07), ("14:20", 0.09, 0.07),
                    ("15:30", 0.08, 0.06), ("16:10", 0.05, 0.02), ("16:11", 0.07, 0.05),
                    ("17:59", 0.06, 0.04), ("18:20", 0.05, 0.03), ("19:01", 0.04, 0.02),
                    ("20:15", 0.04, 0.01), ("21:00", 0.03, 0.01)))),
    Contract(
        "KXSTARSHIP-25-JUN15", "KXSTARSHIP-25", "KXSTARSHIP", _STARSHIP_EVENT,
        "Will Starship reach orbit by Jun 15, 2025?", "By Jun 15, 2025",
        "Science and Technology", ("Space", "SpaceX"), date(2025, 6, 15),
        _ts("2025-04-01 14:00"), _ts("2025-06-05 18:00"), _ts("2025-06-05 19:00"),
        "yes", 1.0,
        _hourly("2025-06-01 14:00", [0.34, 0.35, 0.35, 0.37, 0.38, 0.38, 0.40, 0.41],
                [0.31, 0.32, 0.33, 0.34, 0.35, 0.36, 0.37, 0.38],
                [30, 45, 20, 60, 75, 40, 80, 95],
                [1_230, 1_250, 1_255, 1_280, 1_300, 1_310, 1_340, 1_370]),
        # Its fifth trade, the fewest a net buying is read from, comes at 17:00
        (_trade("2025-06-01 13:40", 0.34, 20, "yes"), _trade("2025-06-01 14:20", 0.35, 35, "yes"),
         _trade("2025-06-01 15:05", 0.33, 12, "no"), _trade("2025-06-01 16:50", 0.37, 30, "yes"),
         _trade("2025-06-01 17:00", 0.38, 50, "yes"), _trade("2025-06-01 20:30", 0.38, 90, "no")),
        # Its first price comes a quarter of an hour before its first row, too
        # late for half that hour's moves to be known. The hour to 19:00 has no
        # candle, though its hourly price moved, so some are missing there
        _minutely("2025-06-01", ("13:45", 0.35, 0.31), ("14:00", 0.34, 0.31),
                  ("14:30", 0.35, 0.32), ("15:20", 0.35, 0.33), ("16:05", 0.36, 0.33),
                  ("16:06", 0.37, 0.34), ("17:45", 0.38, 0.35), ("19:30", 0.40, 0.37),
                  ("20:50", 0.43, 0.39), ("20:51", 0.41, 0.38))),
    # Pair 4: two events of two series; A settled YES and B NO, which nested
    # deadlines rule out. B's one recent candle crosses the quote age limit
    # during the pair's rows
    Contract(
        "KXETHREACH-25MAY09", "KXETHREACH-25MAY09", "KXETHREACH",
        "Ethereum above $5,000 by May 9, 2025?",
        "Will Ethereum reach $5,000 by May 9, 2025?", "By May 9, 2025",
        "Crypto", ("ETH",), date(2025, 5, 9),
        _ts("2025-04-14 15:00"), _ts("2025-05-06 14:00"), _ts("2025-05-06 15:00"),
        "yes", 1.0,
        _hourly("2025-05-06 08:00", [0.15, 0.17, 0.20, 0.26, 0.35, 0.52],
                [0.13, 0.15, 0.18, 0.24, 0.32, 0.49],
                [55, 70, 95, 160, 260, 610], [1_400, 1_420, 1_460, 1_520, 1_640, 1_900])),
    Contract(
        "KXETHREACHB-25MAY23", "KXETHREACHB-25MAY23", "KXETHREACHB",
        "Ethereum above $5,000 by May 23, 2025?",
        "Will Ethereum reach $5,000 by May 23, 2025?", "By May 23, 2025",
        "Crypto", ("ETH",), date(2025, 5, 23),
        _ts("2025-04-01 15:00"), _ts("2025-05-24 04:00"), _ts("2025-05-24 15:00"),
        "no", 1.0,
        (_one("2025-04-06 10:00", 0.18, 0.15, 25, 90),
         _one("2025-04-21 12:00", 0.20, 0.16, 10, 150),
         _one("2025-04-29 12:00", 0.24, 0.21, 6, 180))),
)

# The four pairs as (contract A, contract B), in pair_id order (1 to 4)
PAIRS: tuple[tuple[Contract, Contract], ...] = (
    (CONTRACTS[0], CONTRACTS[1]), (CONTRACTS[2], CONTRACTS[3]),
    (CONTRACTS[4], CONTRACTS[5]), (CONTRACTS[6], CONTRACTS[7]))

# The meta table's values other than the format and the column list
META_VALUES: dict[str, str] = {
    "built_at": "2025-07-01T12:00:00Z",
    "start_date": config.PAIR_DATA_START_DATE.isoformat(),
    "data_through": "2025-07-01",
    "impossible": "1",
    "deadline_unread": "2",
    "same_day_deadlines": "1",
    "duplicate": "2",
    "no_close_time": "0",
    "no_settlement_time": "1",
    "bad_result": "0",
    "no_candles": "1",
    "never_open_together": "3",
    "reordered_from_raw_list": "1",
    # All eight contracts, the quoted hours they have between them, and the six
    # whose trades and one-minute prices are not known
    "single_contracts": "8",
    "contract_hours": "1566",
    "contracts_without_candles": "0",
    "contracts_without_minutes": "6",
    "contracts_without_trades": "6",
    "contracts_left_out": "0",
    "pairs_with_other_event_types": "0",
    "grouped_records": "21",
    "corpus_file": "settled_markets_2024-01-01_pair-data-v1_nomve.jsonl.gz",
    "corpus_assembled_at": "2025-07-01T11:40:00Z",
    "archive_cutoff": "2025-05-01T00:00:00Z",
    "corpus_records": "180",
    "eligible_records": "40",
    "groups": "6",
    "potential_pairs": "14",
    "candle_fill_failures": "1",
    "minute_fill_failures": "6",
    "peak_memory_mib": "143",
}


@dataclass(frozen=True)
class _Quote:
    """
    A contract's quote at one hour, read from its latest candle.

    Attributes:
        yes_ask (float): The YES ask, in dollars.
        yes_bid (float | None): The YES bid, None when nobody bids YES.
        no_ask (float): The NO ask as the backtest reads it from a candle.
        age_h (float): Hours since the candle.
        open_interest (float): Contracts held open.
    """
    yes_ask: float
    yes_bid: float | None
    no_ask: float
    age_h: float
    open_interest: float

    @property
    def mid(self) -> float | None:
        """
        Halfway between the YES bid and the YES ask.

        Returns:
            float | None: The mid, in dollars; None without a YES bid.
        """
        return None if self.yes_bid is None else (self.yes_ask + self.yes_bid) / 2


def _quote(contract: Contract, hour: int) -> _Quote | None:
    """
    Read a contract's quote at an hour: its latest candle at or before it, if
    no older than config.PAIR_FEATURE_MAX_CARRY_HOURS.

    Args:
        contract (Contract): The contract.
        hour (int): The hour, Unix seconds.

    Returns:
        _Quote | None: The quote; None when there is no candle at or before
            the hour or the latest one is too old.
    """
    earlier = [c for c in contract.candles if c.ts <= hour]
    if not earlier:
        return None
    candle = earlier[-1]
    age_h = (hour - candle.ts) / _HOUR
    if age_h > config.PAIR_FEATURE_MAX_CARRY_HOURS:
        return None
    # The candle fetch stores a NO ask of 1 minus the YES bid, held to 0.01
    # and the ceiling, and the ceiling itself when nobody bids YES
    no_ask = (config.CANDLE_NO_ASK_CEILING if candle.yes_bid is None
              else max(0.01, min(config.CANDLE_NO_ASK_CEILING, 1.0 - candle.yes_bid)))
    return _Quote(candle.yes_ask, candle.yes_bid, no_ask, age_h, candle.open_interest)


def _age(contract: Contract, hour: int) -> float | None:
    """
    Read how old a contract's latest candle at or before an hour is, past
    the quote age limit too.

    Args:
        contract (Contract): The contract.
        hour (int): The hour, Unix seconds.

    Returns:
        float | None: Hours from that candle to the hour; None when there is
            no candle at or before the hour.
    """
    earlier = [c for c in contract.candles if c.ts <= hour]
    return None if not earlier else (hour - earlier[-1].ts) / _HOUR


def _difference(later: float | None, earlier: float | None) -> float | None:
    """
    Subtract two values that may be missing.

    Args:
        later (float | None): The first value.
        earlier (float | None): The value taken from it.

    Returns:
        float | None: later minus earlier; None when either is missing.
    """
    return None if later is None or earlier is None else later - earlier


def _spreads(a: _Quote | None, b: _Quote | None) -> dict[str, float | None]:
    """
    Work out the pair's spreads at one hour from its two quotes.

    Args:
        a (_Quote | None): Contract A's quote.
        b (_Quote | None): Contract B's quote.

    Returns:
        dict[str, float | None]: ask_spread, bid_spread, mid_spread and
            gate_mid_spread, each None when a quote it needs is missing.
    """
    if a is None or b is None:
        return dict.fromkeys(("ask_spread", "bid_spread", "mid_spread", "gate_mid_spread"))
    both_bids = a.yes_bid is not None and b.yes_bid is not None
    return {
        "ask_spread": b.yes_ask - a.yes_ask,
        "bid_spread": b.yes_bid - a.yes_bid if both_bids else None,
        # On the real bids: a NO ask of 1 minus each YES bid
        "mid_spread": (config.time_series_mid_spread(a.yes_ask, 1.0 - a.yes_bid,
                                                     b.yes_ask, 1.0 - b.yes_bid)
                       if both_bids else None),
        # On the NO asks as the candles store them, as the backtest's Kelly gate reads them
        "gate_mid_spread": config.time_series_mid_spread(a.yes_ask, a.no_ask,
                                                         b.yes_ask, b.no_ask),
    }


def _volume(contract: Contract, hour: int, seconds: int) -> float | None:
    """
    Sum a contract's candle volumes in the window ending at an hour.

    Args:
        contract (Contract): The contract.
        hour (int): The window's end, Unix seconds (included).
        seconds (int): The window's length (its start is excluded).

    Returns:
        float | None: The contracts traded; 0 when it has earlier candles
            but none in the window; None when no candle is at or before the hour.
    """
    if not any(c.ts <= hour for c in contract.candles):
        return None
    return float(sum(c.volume for c in contract.candles if hour - seconds < c.ts <= hour))


def _percent_apart(a: float | None, b: float | None) -> float | None:
    """
    How much larger contract B's count is than contract A's, in percent of their average.

    Args:
        a (float | None): Contract A's volume or open interest.
        b (float | None): Contract B's.

    Returns:
        float | None: Below 0 when A's is the larger; 0 when neither has any;
            None when either is unknown.
    """
    if a is None or b is None:
        return None
    return 0.0 if a == b == 0 else 100 * ((b - a) / ((a + b) / 2))


def _net_buying(contract: Contract, hour: int) -> float | None:
    """
    Which side of a contract was being bought over the 7 days up to an hour.

    Args:
        contract (Contract): The contract.
        hour (int): The hour, Unix seconds.

    Returns:
        float | None: Contracts bought as YES less those bought as NO, over
            the two together; None when its trades are not known or fewer
            than 5 fall in the window.
    """
    if contract.trades is None:
        return None
    recent = [(size, side) for when, _price, size, side in contract.trades
              if (hour - 7 * 24 * _HOUR) * 1_000 < when <= hour * 1_000]
    if len(recent) < 5:
        return None
    yes = sum(size for size, side in recent if side == "yes")
    no = sum(size for size, side in recent if side == "no")
    return (yes - no) / (yes + no)


def _volatility(contracts: tuple[Contract, ...], hour: int, seconds: int) -> float | None:
    """
    How much a price, or the gap between two, jumped from minute to minute up to an hour.

    Args:
        contracts (tuple[Contract, ...]): One contract for its price; contract A
            then contract B for the gap, B's price minus A's.
        hour (int): The window's end, Unix seconds (included).
        seconds (int): The window's length.

    Returns:
        float | None: The standard deviation of its one-minute moves, in dollars;
            None when fewer than half of them are known, or a contract's
            one-minute candles are not. The moves of an hour whose one-minute
            candles end at another price than its hourly candle's are not known.
    """
    def price(quote: _Quote | Candle | None) -> float | None:
        """Halfway between the YES ask and the YES bid; no bid counts as 1 cent."""
        return None if quote is None else (quote.yes_ask + (quote.yes_bid or 0.01)) / 2

    if any(contract.minutes is None for contract in contracts):
        return None
    changes = [{candle.ts: price(candle) for candle in contract.minutes} for contract in contracts]
    moves = []
    for end in range(hour - seconds + _HOUR, hour + 1, _HOUR):
        runs = []
        for contract, changed in zip(contracts, changes, strict=True):
            run = [price(_quote(contract, end - _HOUR))]
            for minute in range(end - _HOUR + 60, end + 1, 60):
                run.append(changed.get(minute, run[-1]))
            runs.append(run if run[-1] == price(_quote(contract, end)) else [None] * len(run))
        readings = runs[0] if len(runs) == 1 else [
            _difference(b, a) for a, b in zip(*runs, strict=True)]
        # In whole units of $0.00005, so the sums below are exact
        moves += [round((now - then) * 20_000) for then, now in pairwise(readings)
                  if now is not None and then is not None]
    count = len(moves)
    if count * 2 < seconds // 60:
        return None
    return math.sqrt(count * sum(m * m for m in moves) - sum(moves) ** 2) / count / 20_000


def _deadline_ts(day: date) -> int:
    """
    The instant this file measures hours to a stated deadline to: 00:00 UTC
    on the day after it, the moment pair_features.deadline_end_ts gives.

    Args:
        day (date): The stated deadline.

    Returns:
        int: Unix seconds.
    """
    after = day + timedelta(days=1)
    return int(datetime(after.year, after.month, after.day, tzinfo=UTC).timestamp())


def _in_quote_range(quote: _Quote) -> bool:
    """
    Whether a quote's YES ask lies within config.PAIR_FEATURE_QUOTE_RANGE.

    Args:
        quote (_Quote): The quote.

    Returns:
        bool: True when it does.
    """
    low, high = config.PAIR_FEATURE_QUOTE_RANGE
    return low - config.PRICE_EPSILON <= quote.yes_ask <= high + config.PRICE_EPSILON


def _not_crossed(quote: _Quote) -> bool:
    """
    Whether a quote is not crossed: its YES ask plus its NO ask is not below $1.

    Args:
        quote (_Quote): The quote.

    Returns:
        bool: True when not crossed.
    """
    return quote.yes_ask + quote.no_ask >= 1.0 - config.PRICE_EPSILON


def snapshot_rows(a: Contract, b: Contract) -> list[dict[str, float | int | None]]:
    """
    Work out a pair's hourly rows: every whole hour from the first both
    contracts have a candle, up to but not including the first of their
    closes and settlements (every contract here settles after it closes, so
    that is the first close).

    Args:
        a (Contract): Contract A (the earlier stated deadline).
        b (Contract): Contract B.

    Returns:
        list[dict]: One dict per hour, oldest first, holding "ts" and every
            name of pair_features.SNAPSHOT_COLUMNS.
    """
    start = max(a.candles[0].ts, b.candles[0].ts)
    end = min(a.close_ts, b.close_ts, a.settlement_ts, b.settlement_ts)
    rows = []
    for hour in range(start, end, _HOUR):
        qa, qb = _quote(a, hour), _quote(b, hour)
        spreads = _spreads(qa, qb)
        row: dict[str, float | int | None] = {"ts": hour}
        for leg, quote in (("a", qa), ("b", qb)):
            row[f"{leg}_yes_ask"] = None if quote is None else quote.yes_ask
            row[f"{leg}_yes_bid"] = None if quote is None else quote.yes_bid
            row[f"{leg}_no_ask"] = None if quote is None else quote.no_ask
        # The age holds even past the limit, where the quotes are empty
        row["a_quote_age_h"] = _age(a, hour)
        row["b_quote_age_h"] = _age(b, hour)
        row.update(spreads)
        if qa is None or qb is None:
            row.update(cost=None, fee=None, break_even=None)
        else:
            cost = qa.yes_ask + qb.no_ask
            # The bot's approximate fee formula, each contract at its own multiplier
            fee = config.fee_per_pair_approx(qa.yes_ask, qb.no_ask,
                                             multiplier_a=a.fee_multiplier,
                                             multiplier_b=b.fee_multiplier)
            row.update(cost=cost, fee=fee, break_even=cost + fee)
        for leg, quote in (("a", qa), ("b", qb)):
            row[f"{leg}_width"] = (None if quote is None or quote.yes_bid is None
                                   else quote.yes_ask - quote.yes_bid)
        for suffix, seconds in config.PAIR_FEATURE_WINDOWS:
            pa, pb = _quote(a, hour - seconds), _quote(b, hour - seconds)
            then = _spreads(pa, pb)
            row[f"a_mid_chg_{suffix}"] = _difference(qa and qa.mid, pa and pa.mid)
            row[f"b_mid_chg_{suffix}"] = _difference(qb and qb.mid, pb and pb.mid)
            for spread in ("mid_spread", "ask_spread", "bid_spread"):
                row[f"{spread}_chg_{suffix}"] = _difference(spreads[spread], then[spread])
        for leg, contract in (("a", a), ("b", b)):
            for suffix, seconds in config.PAIR_FEATURE_WINDOWS:
                row[f"{leg}_volume_{suffix}"] = _volume(contract, hour, seconds)
        row["a_open_interest"] = None if qa is None else qa.open_interest
        row["b_open_interest"] = None if qb is None else qb.open_interest
        for suffix in config.PAIR_VOLUME_DIFF_WINDOWS:
            apart = _percent_apart(row[f"a_volume_{suffix}"], row[f"b_volume_{suffix}"])
            row[f"volume_diff_pct_{suffix}"] = apart
            row[f"volume_abs_diff_pct_{suffix}"] = None if apart is None else abs(apart)
        apart = _percent_apart(row["a_open_interest"], row["b_open_interest"])
        row["open_interest_diff_pct"] = apart
        row["open_interest_abs_diff_pct"] = None if apart is None else abs(apart)
        row["a_net_buying_1w"] = _net_buying(a, hour)
        row["b_net_buying_1w"] = _net_buying(b, hour)
        row["net_buying_diff_1w"] = _difference(row["b_net_buying_1w"], row["a_net_buying_1w"])
        # No contract here asks a pair's question at a deadline after its B's
        row["gap_over_neighbour_pace"] = None
        for name, contracts in (("a", (a,)), ("b", (b,)), ("spread", (a, b))):
            for suffix in ("1h", "1d", "1w", "1m"):
                row[f"{name}_volatility_{suffix}"] = _volatility(
                    contracts, hour, dict(config.PAIR_FEATURE_WINDOWS)[suffix])
            for shorter, longer in (("1h", "1d"), ("1h", "1w"), ("1d", "1w")):
                recent, usual = (row[f"{name}_volatility_{suffix}"] for suffix in (shorter, longer))
                row[f"{name}_volatility_pct_{shorter}_of_{longer}"] = (
                    None if recent is None or not usual else 100 * recent / usual)
        row["a_hours_to_deadline"] = (_deadline_ts(a.stated_deadline) - hour) / _HOUR
        row["b_hours_to_deadline"] = (_deadline_ts(b.stated_deadline) - hour) / _HOUR
        row["buyable"] = int(
            qa is not None and qb is not None and _not_crossed(qa) and _not_crossed(qb)
            and _in_quote_range(qa) and _in_quote_range(qb)
            and spreads["gate_mid_spread"] > config.PRICE_EPSILON
            and row["break_even"] < 1.0 - config.PRICE_EPSILON)
        assert set(row) == {"ts", *pair_features.SNAPSHOT_COLUMNS}
        rows.append(row)
    return rows


def question_of(contract: Contract) -> str:
    """
    Name the question a contract asks, with its dates taken out, in the form two
    listings of one question share.

    Args:
        contract (Contract): The contract.

    Returns:
        str: The "question" label scanner.ladder_keys gives the pair finder's
            grouping key, or the key itself when the label comes out empty.
    """
    key = scanner.time_series_group_key(f"{contract.event_title} | {contract.title}",
                                        contract.subtitle)
    # The finder's own label for a question, which ignores case and small words.
    # backtester._shared_question is the rule this follows
    labels = dict(scanner.ladder_keys("", key))
    return labels.get("question") or key


@functools.cache
def contract_rows(contract: Contract) -> list[dict[str, float | int | None]]:
    """
    Work out one contract's hourly rows: each whole hour from its first candle up
    to but not including the first of its close and settlement at which it has a
    quoted price (a YES ask and a NO ask, the YES ask within the quote range and
    the book not crossed).

    They are worked out once for each contract and kept, because the volatilities
    are slow to work out and many tests write this database. Every call gives the
    same list, so a caller only reads it.

    Args:
        contract (Contract): The contract.

    Returns:
        list[dict]: One dict per quoted hour, oldest first, holding "ts",
            "draw" and every name of pair_features.CONTRACT_COLUMNS.
    """
    rows = []
    end = min(contract.close_ts, contract.settlement_ts)
    windows = dict(config.PAIR_FEATURE_WINDOWS)
    for hour in range(contract.candles[0].ts, end, _HOUR):
        quote = _quote(contract, hour)
        if quote is None or not (_in_quote_range(quote) and _not_crossed(quote)):
            continue
        # The fixed number a share of all hours is chosen by: the 8-byte BLAKE2b
        # hash of the ticker and the hour, read as a whole number, over 2^64
        digest = hashlib.blake2b(f"{contract.ticker}\x00{hour}".encode(), digest_size=8).digest()
        row: dict[str, float | int | None] = {
            "ts": hour, "draw": int.from_bytes(digest, "big") / 2 ** 64,
            "yes_ask": quote.yes_ask, "yes_bid": quote.yes_bid, "no_ask": quote.no_ask,
            "quote_age_h": quote.age_h,
            "width": None if quote.yes_bid is None else quote.yes_ask - quote.yes_bid,
            "open_interest": quote.open_interest,
            "net_buying_1w": _net_buying(contract, hour),
            "hours_to_deadline": (_deadline_ts(contract.stated_deadline) - hour) / _HOUR}
        for suffix, seconds in config.PAIR_FEATURE_WINDOWS:
            before = _quote(contract, hour - seconds)
            row[f"mid_chg_{suffix}"] = _difference(quote.mid, before and before.mid)
            row[f"volume_{suffix}"] = _volume(contract, hour, seconds)
        for suffix in ("1h", "1d", "1w", "1m"):
            row[f"volatility_{suffix}"] = _volatility((contract,), hour, windows[suffix])
        for shorter, longer in (("1h", "1d"), ("1h", "1w"), ("1d", "1w")):
            recent, usual = row[f"volatility_{shorter}"], row[f"volatility_{longer}"]
            row[f"volatility_pct_{shorter}_of_{longer}"] = (
                None if recent is None or not usual else 100 * recent / usual)
        assert set(row) == {"ts", "draw", *pair_features.CONTRACT_COLUMNS}
        rows.append(row)
    return rows


def _onehot_name(leg: str, kind: str, label: str) -> str:
    """
    Name a one-hot column: leg, "cat" or "tag", and the label in lower case.

    Args:
        leg (str): "a" or "b".
        kind (str): "category" or "tag".
        label (str): Kalshi's words, e.g. "Science and Technology".

    Returns:
        str: e.g. "a_cat_science_and_technology".
    """
    word = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
    return f"{leg}_{'cat' if kind == 'category' else 'tag'}_{word}"


def onehot_columns() -> tuple[pair_db.OnehotColumn, ...]:
    """
    List the test database's one-hot columns: one for every category and tag
    some pair's contract A or contract B carries, by leg, then kind, then label.

    Returns:
        tuple[pair_db.OnehotColumn, ...]: The columns, in table order.
    """
    found = set()
    for a, b in PAIRS:
        for leg, contract in (("a", a), ("b", b)):
            if contract.category is not None:
                found.add((leg, "category", contract.category))
            found.update((leg, "tag", tag) for tag in contract.tags)
    return tuple(pair_db.OnehotColumn(_onehot_name(leg, kind, label), kind, leg, label)
                 for leg, kind, label in sorted(found))


def _onehot_row(columns: tuple[pair_db.OnehotColumn, ...], a: Contract,
                b: Contract) -> list[int]:
    """
    Give one pair's 0 or 1 for each one-hot column.

    Args:
        columns (tuple[pair_db.OnehotColumn, ...]): The one-hot columns.
        a (Contract): The pair's contract A.
        b (Contract): Its contract B.

    Returns:
        list[int]: 1 where the column's contract carries its category or tag.
    """
    legs = {"a": a, "b": b}
    values = []
    for column in columns:
        contract = legs[column.leg]
        carried = ({contract.category} if column.kind == "category" else set(contract.tags))
        values.append(int(column.label in carried))
    return values


def write_pair_data_fixture(path: Path) -> Path:
    """
    Write the test pair database (described in this module's docstring) at path.

    Args:
        path (Path): Where to write it; the file must not exist yet, and its
            folder must.

    Returns:
        Path: path.
    """
    columns = onehot_columns()
    names = tuple(column.name for column in columns)
    conn = sqlite3.connect(path)
    try:
        # The pair database's one definition of its tables and views, made
        # in the same two steps its writer runs: the tables whose columns are
        # fixed, then the one-hot table, both indexes and both views
        pair_db.create_tables(conn)
        pair_db.finish_layout(conn, columns)
        with conn:
            conn.executemany(
                "INSERT INTO contracts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(c.ticker, c.event_ticker, c.series, c.event_title, c.title, c.subtitle,
                  c.category, json.dumps(list(c.tags)), c.stated_deadline.isoformat(),
                  c.open_ts, c.close_ts, c.settlement_ts, c.result, int(c.result == "yes"),
                  c.fee_multiplier) for c in CONTRACTS])
            snapshot_names = ("pair_id", "ts", *pair_features.SNAPSHOT_COLUMNS)
            insert_snapshot = (
                f"INSERT INTO snapshots ({', '.join(snapshot_names)}) "
                f"VALUES ({', '.join('?' * len(snapshot_names))})")
            for pair_id, (a, b) in enumerate(PAIRS, start=1):
                rows = snapshot_rows(a, b)
                a_yes, b_yes = a.result == "yes", b.result == "yes"
                impossible = a_yes and not b_yes
                paid = None if impossible else int(not (b_yes and not a_yes))
                # The key the bot's pair finder groups the two contracts on,
                # the same for both
                group_key = scanner.time_series_group_key(f"{a.event_title} | {a.title}",
                                                          a.subtitle)
                assert group_key == scanner.time_series_group_key(
                    f"{b.event_title} | {b.title}", b.subtitle)
                # What kind of event the question is about, by the rules on its words
                event_type = event_types.event_type_columns(a.event_title, a.title)
                values = (pair_id, a.ticker, b.ticker, group_key,
                          int(a.event_ticker == b.event_ticker),
                          (b.stated_deadline - a.stated_deadline).days, *event_type.values(),
                          a.category, int(a_yes), int(b_yes), paid, int(impossible),
                          max(a.settlement_ts, b.settlement_ts),
                          rows[0]["ts"], rows[-1]["ts"], len(rows))
                conn.execute(f"INSERT INTO pairs VALUES ({', '.join('?' * len(values))})", values)
                conn.executemany(insert_snapshot, [
                    (pair_id, *(row[name] for name in snapshot_names[1:])) for row in rows])
                conn.execute(
                    f"INSERT INTO pair_onehot VALUES ({', '.join('?' * (len(names) + 1))})",
                    (pair_id, *_onehot_row(columns, a, b)))
            # Every contract on its own, numbered in ticker order, with its quoted
            # hours. The values go in by position, in the layout's column order
            stored_hours = 0
            ordered = sorted(CONTRACTS, key=lambda contract: contract.ticker)
            for contract_id, c in enumerate(ordered, start=1):
                rows = contract_rows(c)
                stored_hours += len(rows)
                # What kind of event the contract's question is about
                event_type = event_types.event_type_columns(c.event_title, c.title)
                values = (contract_id, c.ticker, c.event_ticker, c.series, c.event_title,
                          c.title, c.subtitle, c.category, json.dumps(list(c.tags)),
                          question_of(c), c.stated_deadline.isoformat(), c.open_ts, c.close_ts,
                          c.settlement_ts, int(c.result == "yes"),
                          rows[0]["ts"] if rows else None, len(rows), *event_type.values())
                conn.execute(
                    f"INSERT INTO single_contracts VALUES ({', '.join('?' * len(values))})",
                    values)
                hour_values = [(contract_id, row["ts"], row["draw"],
                                *(row[name] for name in pair_features.CONTRACT_COLUMNS))
                               for row in rows]
                if hour_values:
                    conn.executemany(
                        "INSERT INTO contract_hours VALUES "
                        f"({', '.join('?' * len(hour_values[0]))})", hour_values)
            assert META_VALUES["contract_hours"] == str(stored_hours)
            # The columns a model may read, in pair_features' one order
            meta = {pair_db.FORMAT_KEY: config.PAIR_DATA_FORMAT,
                    pair_db.MODEL_INPUT_COLUMNS_KEY: json.dumps(
                        list(pair_features.model_input_columns(names))),
                    **META_VALUES}
            assert set(meta) == set(pair_db.META_KEYS)
            conn.executemany("INSERT INTO meta (key, value) VALUES (?, ?)", meta.items())
    finally:
        conn.close()
    return path
