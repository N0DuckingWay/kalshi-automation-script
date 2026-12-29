"""
File: model_lab_fixture.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Writes a made-up pair database for the model-training tests
    (tests/test_model_lab.py), in the pair database's own layout
    (kalshi_betting/pair_db.py's create_tables and finish_layout, the two
    steps its writer runs). A pair here is a time-series pair: YES on
    contract A, whose wording states the earlier deadline, and NO on
    contract B, the later one; it pays $1 unless the event happens between
    the two deadlines. The database is big enough to train small models on
    in a few seconds. keep_checksum writes the checksum of a forecasts file
    a test changed, so that training carries on with it. The database holds
    a signal the models can learn:

      - LADDER_EVENTS events, one starting every EVENT_SPACING_DAYS days
        from FIRST_DEADLINE, each a ladder of three rungs (contracts whose
        stated deadlines are 0, 3 and 6 days after the first) and the three
        pairs its rungs make. Prices follow a steady chance per day that
        the event happens (drawn per event): a rung's price is the chance
        it happens by that rung's deadline. Outcomes follow something the
        prices miss: about half the events are risky, and a risky event
        mostly happens between its first and last deadlines (so most of its
        pairs lose), while a safe one mostly never happens (so its pairs
        pay). Contract B's open interest gives the risk away to a model
        that reads it, so the models can beat a coin. Each event's category
        cycles through Crypto, Economics and Politics, with one tag each.
        The last few events' later deadlines are too recent for test pairs
        (deadline plus 14 days after the last day of data).
      - Every CROSS_EVERY-th event's last rung is paired with the next
        event's last rung (two events of two series, a pair that is not a
        ladder): the two events form one event group. Some of these
        settled A YES with B NO (impossible for nested deadlines): they are
        in the pairs table and left out of the modelling view.
      - One wide event, SOLO_EVENT, with SOLO_RUNGS rungs a day apart, whose
        45 pairs all carry the tag "Solo" on both legs: a one-hot column
        carried by many pairs of one event group only.
      - One long pair, LONG_A / LONG_B, open every hour from 1 Mar 2026
        (before the 8 Mar clock change) to 5 Nov 2026 (after the 1 Nov one).
      - With extra=True, EXTRA_EVENTS more ladders whose later deadlines
        fall where they are test pairs (deadline plus 14 days on or before
        the last day of data) but train no tested month's model.

    Some events' B contract settles NO late (LATE_SETTLE_DAYS after its
    deadline), so the pair waits for its outcome past the 14 days a month's
    model allows. Each event's kind goes with its category (EVENT_TYPES), but
    the wide event alone is a meeting, and each pair's net buying,
    neighbouring pace and volatilities are made-up numbers, empty in some hours
    (pair_features.KEPT_AS_STORED_COLUMNS). Every
    pair's hours run from its event's opening (OPEN_DAYS_BEFORE days or a
    little more before its first deadline) to contract A's close; about one
    hour in eleven is not buyable. The
    snapshot columns this fixture does not fill (most movements and
    volumes) are empty, as columns are in the real database when a quote
    is missing.

Dependencies:
    Imports kalshi_betting.config (the pair database's format and first
    day) and pair_db (create_tables, finish_layout, OnehotColumn, the meta
    keys) and pair_features (the snapshot columns, the model input columns
    and deadline_end_ts), plus numpy. tests/test_model_lab.py and
    tests/test_model_weight_test.py import it.

Notes:
    - Everything is drawn from numpy generators with fixed seeds, so the
      same call always writes the same database, and the extra events
      change nothing about the others.
    - The last day of data is DATA_THROUGH (20 Nov 2026). With the tests'
      gates (at least 20 pairs on 6 event groups), the first tested month
      is March 2026 and the last November 2026.
"""
import hashlib
import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np

from kalshi_betting import config, pair_db, pair_features

# The last day of data the database says it holds
DATA_THROUGH = date(2026, 11, 20)
# The first ladder event's first stated deadline, the days between two
# events, and how many there are
FIRST_DEADLINE = date(2026, 1, 5)
EVENT_SPACING_DAYS = 4
LADDER_EVENTS = 78
# The days after its first deadline each ladder rung's deadline falls
RUNG_OFFSETS_DAYS = (0, 3, 6)
# The fewest days before its first deadline an event's markets open (a
# ladder event opens 0 to 2 days earlier still, by its number)
OPEN_DAYS_BEFORE = 3
# Every this-many-th ladder event's last rung is paired with the next event's
CROSS_EVERY = 5
# Every this-many-th event (counting from the second) has a B contract that
# settles NO this many days after its deadline
LATE_EVERY = 7
LATE_SETTLE_DAYS = 20
# The wide event with one tag no other event carries: its first deadline and rungs
SOLO_EVENT = "KXSOLO-26FEB"
SOLO_FIRST_DEADLINE = date(2026, 2, 20)
SOLO_RUNGS = 10
SOLO_TAG = "Solo"
# The long pair's two tickers, its first hour and its two deadlines
LONG_A = "KXLONG-26NOV-A"
LONG_B = "KXLONG-26NOV-B"
LONG_OPEN = date(2026, 3, 1)
LONG_DEADLINES = (date(2026, 11, 4), date(2026, 11, 6))
# The extra events' first deadlines (with extra=True)
EXTRA_FIRST_DEADLINES = (date(2026, 10, 19), date(2026, 10, 27))
EXTRA_EVENTS = len(EXTRA_FIRST_DEADLINES)
# Each event's category, cycling, with its one tag
CATEGORIES = (("Crypto", "BTC"), ("Economics", "CPI"), ("Politics", "Congress"))
# The event type and the decider of each category's pairs, and of the wide event's
EVENT_TYPES = {"BTC": ("type_price_level", "decided_by_no_one"),
               "CPI": ("type_ipo", "decided_by_one"),
               "Congress": ("type_vote", "decided_by_group"),
               SOLO_TAG: ("type_meeting", "decided_by_group")}
# Half the gap between each contract's ask and bid, in dollars; the fee per
# pair, in dollars; and each contract's fee multiplier
HALF_WIDTH = 0.005
FEE = 0.01
FEE_MULTIPLIER = 1.0
# One hour in this many is not buyable
UNBUYABLE_EVERY = 11

_HOUR = 3_600
_DAY = 86_400


@dataclass
class _Contract:
    """
    One made-up settled contract.

    Attributes:
        ticker (str): Its ticker.
        event_ticker (str): Its event's ticker.
        series (str): Its series.
        category (str): Its Kalshi category.
        tags (tuple[str, ...]): Its tags.
        deadline (date): Its stated deadline.
        open_ts (int): When its market opened, Unix seconds.
        close_ts (int): When it closed.
        settlement_ts (int): When it settled.
        yes (bool): Whether it settled YES.
        hazard (float): Its event's chance of happening, per day, as its price reads it.
        risky (bool): Whether its event was a risky one.
    """
    ticker: str
    event_ticker: str
    series: str
    category: str
    tags: tuple[str, ...]
    deadline: date
    open_ts: int
    close_ts: int
    settlement_ts: int
    yes: bool
    hazard: float
    risky: bool


def _ts(day: date) -> int:
    """
    00:00 UTC on a day, in Unix seconds.

    Args:
        day (date): The day.

    Returns:
        int: The moment.
    """
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp())


def _event(event_ticker: str, series: str, category: str, tags: tuple[str, ...],
           deadlines: list[date], open_day: date, rng: np.random.Generator, *,
           late: bool, never: bool = False) -> list[_Contract]:
    """
    Make one event's contracts: one per stated deadline, settled by when the event happened.

    A risky event (half of them) happens, three times in four, at a random
    moment between its first deadline's end and its last one's; a safe one
    does so one time in ten. Otherwise it never happens. A rung whose
    deadline ends after that moment settles YES and closes then, the others
    settle NO and close when their deadline ends (00:00 UTC the day after
    it). Prices read a steady chance per day (the hazard, drawn here),
    which knows nothing of the risk.

    Args:
        event_ticker (str): The event's ticker.
        series (str): Its series.
        category (str): Its category.
        tags (tuple[str, ...]): Its tags.
        deadlines (list[date]): Its rungs' stated deadlines, earliest first.
        open_day (date): The day its markets opened.
        rng (np.random.Generator): The event's own random numbers.
        late (bool): Whether a rung that settles NO settles LATE_SETTLE_DAYS
            after its deadline (else 2 hours after).
        never (bool): Whether the event never happens.

    Returns:
        list[_Contract]: Its contracts, earliest deadline first.
    """
    hazard = float(rng.uniform(0.01, 0.08))
    risky = bool(rng.random() < 0.5)
    first_end = pair_features.deadline_end_ts(deadlines[0])
    last_end = pair_features.deadline_end_ts(deadlines[-1])
    happens = math.inf
    if not never and rng.random() < (0.75 if risky else 0.1):
        happens = math.ceil(float(rng.uniform(first_end, last_end)) / _HOUR) * _HOUR
    out = []
    for rung, deadline in enumerate(deadlines):
        end = pair_features.deadline_end_ts(deadline)
        yes = happens < end
        close = int(happens) if yes else end
        settle = close + _HOUR if yes else end + (LATE_SETTLE_DAYS * _DAY if late else 2 * _HOUR)
        out.append(_Contract(
            ticker=f"{event_ticker}-R{rung}", event_ticker=event_ticker, series=series,
            category=category, tags=tags, deadline=deadline, open_ts=_ts(open_day),
            close_ts=close, settlement_ts=settle, yes=yes, hazard=hazard, risky=risky))
    return out


def _contracts(extra: bool) -> tuple[list[_Contract], list[tuple[_Contract, _Contract]]]:
    """
    Make every contract and every pair of the database.

    Args:
        extra (bool): Whether to add the extra events.

    Returns:
        tuple[list[_Contract], list[tuple[_Contract, _Contract]]]: The
            contracts, and the pairs as (contract A, contract B).
    """
    contracts: list[_Contract] = []
    pairs: list[tuple[_Contract, _Contract]] = []
    ladders: list[list[_Contract]] = []
    for number in range(LADDER_EVENTS):
        category, tag = CATEGORIES[number % len(CATEGORIES)]
        first = FIRST_DEADLINE + timedelta(days=EVENT_SPACING_DAYS * number)
        rng = np.random.default_rng(1_000 + number)
        series = f"KXFIX{category[:3].upper()}"
        rungs = _event(f"{series}-{number:03d}", series, category, (tag,),
                       [first + timedelta(days=offset) for offset in RUNG_OFFSETS_DAYS],
                       first - timedelta(days=OPEN_DAYS_BEFORE + number % 3), rng,
                       late=number % LATE_EVERY == 1)
        ladders.append(rungs)
    for number, rungs in enumerate(ladders):
        contracts.extend(rungs)
        pairs.extend((rungs[i], rungs[j]) for i in range(len(rungs))
                     for j in range(i + 1, len(rungs)))
        if number % CROSS_EVERY == 0 and number + 1 < len(ladders):
            pairs.append((rungs[-1], ladders[number + 1][-1]))
    solo = _event(SOLO_EVENT, "KXSOLO", "Crypto", (SOLO_TAG,),
                  [SOLO_FIRST_DEADLINE + timedelta(days=day) for day in range(SOLO_RUNGS)],
                  SOLO_FIRST_DEADLINE - timedelta(days=OPEN_DAYS_BEFORE),
                  np.random.default_rng(7),
                  late=False)
    contracts.extend(solo)
    pairs.extend((solo[i], solo[j]) for i in range(len(solo)) for j in range(i + 1, len(solo)))
    long_a, long_b = _event("KXLONG-26NOV", "KXLONG", "Economics", ("CPI",),
                            list(LONG_DEADLINES), LONG_OPEN, np.random.default_rng(8),
                            late=False, never=True)
    long_a.ticker, long_b.ticker = LONG_A, LONG_B
    contracts.extend((long_a, long_b))
    pairs.append((long_a, long_b))
    if extra:
        for number, first in enumerate(EXTRA_FIRST_DEADLINES):
            rungs = _event(f"KXEXTRA-{number:02d}", "KXEXTRA", "Politics", ("Congress",),
                           [first + timedelta(days=offset) for offset in RUNG_OFFSETS_DAYS],
                           first - timedelta(days=OPEN_DAYS_BEFORE),
                           np.random.default_rng(9_000 + number),
                           late=False)
            contracts.extend(rungs)
            pairs.extend((rungs[i], rungs[j]) for i in range(len(rungs))
                         for j in range(i + 1, len(rungs)))
    return contracts, pairs


def _fair(contract: _Contract, hour: int) -> float:
    """
    A contract's fair price at an hour: the chance its event happens by its deadline.

    Args:
        contract (_Contract): The contract.
        hour (int): The hour, Unix seconds (before the event happens).

    Returns:
        float: The chance, 0 to 1.
    """
    days_left = max(pair_features.deadline_end_ts(contract.deadline) - hour, 0) / _DAY
    return 1.0 - math.exp(-contract.hazard * days_left)


def _snapshot_rows(a: _Contract, b: _Contract, rng: np.random.Generator) -> list[dict]:
    """
    Work out a pair's hourly rows, from its later open to contract A's close.

    Args:
        a (_Contract): Contract A.
        b (_Contract): Contract B.
        rng (np.random.Generator): The pair's own random numbers (price noise).

    Returns:
        list[dict]: One row per hour: "ts" and every snapshot column (None where empty).
    """
    rows = []
    first = max(a.open_ts, b.open_ts)
    for number, hour in enumerate(range(first, min(a.close_ts, b.close_ts), _HOUR)):
        noise = rng.normal(0.0, 0.01, size=2)
        a_mid = min(max(_fair(a, hour) + noise[0], 0.02), 0.96)
        b_mid = min(max(_fair(b, hour) + noise[1], a_mid + 0.005), 0.98)
        a_ask, a_bid = round(a_mid + HALF_WIDTH, 6), round(a_mid - HALF_WIDTH, 6)
        b_ask, b_bid = round(b_mid + HALF_WIDTH, 6), round(b_mid - HALF_WIDTH, 6)
        cost = a_ask + (1.0 - b_bid)
        row = dict.fromkeys(pair_features.SNAPSHOT_COLUMNS)
        row.update({
            "a_yes_ask": a_ask, "a_yes_bid": a_bid, "a_no_ask": round(1.0 - a_bid, 6),
            "b_yes_ask": b_ask, "b_yes_bid": b_bid, "b_no_ask": round(1.0 - b_bid, 6),
            "a_quote_age_h": 0.5, "b_quote_age_h": 0.5,
            "ask_spread": b_ask - a_ask, "bid_spread": b_bid - a_bid,
            "mid_spread": b_mid - a_mid, "gate_mid_spread": b_mid - a_mid,
            "cost": cost, "fee": FEE, "break_even": cost + FEE,
            "a_width": 2 * HALF_WIDTH, "b_width": 2 * HALF_WIDTH,
            "a_volume_1d": float(rng.integers(0, 50)),
            "a_open_interest": 500.0,
            "b_open_interest": round(1_000.0 * (0.2 + 0.3 * b.risky)
                                     + float(rng.normal(0, 30)), 1),
            "a_hours_to_deadline": (pair_features.deadline_end_ts(a.deadline) - hour) / _HOUR,
            "b_hours_to_deadline": (pair_features.deadline_end_ts(b.deadline) - hour) / _HOUR,
            "buyable": int(number % UNBUYABLE_EVERY != 5 and cost + FEE < 1.0)})
        # Made up from the hour alone, so the random numbers above stay as they were
        if number % 7:
            row["a_net_buying_1w"] = round(math.sin(number), 3)
            row["b_net_buying_1w"] = round(math.cos(number / 5), 3)
            row["net_buying_diff_1w"] = round(row["b_net_buying_1w"] - row["a_net_buying_1w"], 6)
        if number % 5:
            row["gap_over_neighbour_pace"] = round(math.sin(number / 9) / 10, 4)
        if number % 11:
            for place, name in enumerate(pair_features.VOLATILITY_COLUMNS):
                row[name] = round(0.015 + 0.01 * math.sin(number / (4 + place)), 4)
            for name in ("a", "b", "spread"):
                for shorter, longer in config.PAIR_VOLATILITY_RATIOS:
                    row[f"{name}_volatility_pct_{shorter}_of_{longer}"] = (
                        100 * row[f"{name}_volatility_{shorter}"]
                        / row[f"{name}_volatility_{longer}"])
        row["ts"] = hour
        rows.append(row)
    return rows


def _onehot_name(leg: str, kind: str, label: str) -> str:
    """
    Name a one-hot column: leg, "cat" or "tag", and the label in lower case.

    Args:
        leg (str): "a" or "b".
        kind (str): "category" or "tag".
        label (str): The category or tag.

    Returns:
        str: e.g. "a_cat_crypto".
    """
    return f"{leg}_{'cat' if kind == 'category' else 'tag'}_{label.lower()}"


def write_model_lab_fixture(path: Path, *, extra: bool = False) -> Path:
    """
    Write the made-up pair database (described in this module's docstring) at path.

    Args:
        path (Path): Where to write it; the file must not exist yet, and its
            folder must.
        extra (bool): Whether to add the EXTRA_EVENTS extra ladders.

    Returns:
        Path: path.
    """
    contracts, pairs = _contracts(extra)
    found = set()
    for a, b in pairs:
        for leg, contract in (("a", a), ("b", b)):
            found.add((leg, "category", contract.category))
            found.update((leg, "tag", tag) for tag in contract.tags)
    columns = tuple(pair_db.OnehotColumn(_onehot_name(leg, kind, label), kind, leg, label)
                    for leg, kind, label in sorted(found))
    names = tuple(column.name for column in columns)
    snapshot_names = ("pair_id", "ts", *pair_features.SNAPSHOT_COLUMNS)
    conn = sqlite3.connect(path)
    try:
        # The pair database's one definition of its tables and views, in the
        # two steps its writer runs
        pair_db.create_tables(conn)
        pair_db.finish_layout(conn, columns)
        with conn:
            conn.executemany(
                "INSERT INTO contracts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(c.ticker, c.event_ticker, c.series, f"Will {c.event_ticker} happen?",
                  f"By {c.deadline.isoformat()}", "", c.category, json.dumps(list(c.tags)),
                  c.deadline.isoformat(), c.open_ts, c.close_ts, c.settlement_ts,
                  "yes" if c.yes else "no", int(c.yes), FEE_MULTIPLIER) for c in contracts])
            pair_id = 0
            for number, (a, b) in enumerate(pairs):
                rows = _snapshot_rows(a, b, np.random.default_rng(50_000 + number))
                if not rows:
                    # Never open together (the real writer leaves such a pair out too)
                    continue
                pair_id += 1
                impossible = a.yes and not b.yes
                paid = None if impossible else int(not (b.yes and not a.yes))
                own = {**pair_features.pair_columns(
                    a.deadline, b.deadline, same_event=a.event_ticker == b.event_ticker,
                    event_title=None, title=None), **dict.fromkeys(EVENT_TYPES[a.tags[0]], 1)}
                values = (pair_id, a.ticker, b.ticker, f"{a.series} | rungs", *own.values(),
                          a.category, int(a.yes), int(b.yes), paid, int(impossible),
                          max(a.settlement_ts, b.settlement_ts), rows[0]["ts"], rows[-1]["ts"],
                          len(rows))
                conn.execute(f"INSERT INTO pairs VALUES ({', '.join('?' * len(values))})", values)
                conn.executemany(
                    f"INSERT INTO snapshots ({', '.join(snapshot_names)}) "
                    f"VALUES ({', '.join('?' * len(snapshot_names))})",
                    [(pair_id, *(row[name] for name in snapshot_names[1:])) for row in rows])
                legs = {"a": a, "b": b}
                conn.execute(
                    f"INSERT INTO pair_onehot VALUES ({', '.join('?' * (len(names) + 1))})",
                    (pair_id, *(int(column.label in ({legs[column.leg].category}
                                                     if column.kind == "category"
                                                     else set(legs[column.leg].tags)))
                                for column in columns)))
            meta = dict.fromkeys(pair_db.META_KEYS, "0")
            meta.update({
                pair_db.FORMAT_KEY: config.PAIR_DATA_FORMAT,
                pair_db.MODEL_INPUT_COLUMNS_KEY: json.dumps(
                    list(pair_features.model_input_columns(names))),
                "built_at": f"{DATA_THROUGH.isoformat()}T12:00:00Z",
                "start_date": config.PAIR_DATA_START_DATE.isoformat(),
                "data_through": DATA_THROUGH.isoformat(),
                "corpus_file": "", "corpus_assembled_at": "", "archive_cutoff": ""})
            conn.executemany("INSERT INTO meta (key, value) VALUES (?, ?)", meta.items())
    finally:
        conn.close()
    return path


def keep_checksum(folder: Path) -> None:
    """
    Write the checksum of a forecasts file a test changed, as if training had left it that way.

    Without it the next training makes every forecast again, whatever the test
    changed. For the tests of what training does with a file it carries on
    with: one with rows still to forecast, or one without a table added since.

    Args:
        folder (Path): The models folder the file is in.
    """
    whole = (folder / config.MODEL_PREDICTIONS_FILENAME).read_bytes()
    (folder / config.MODEL_PREDICTIONS_CHECKSUM_FILENAME).write_text(
        hashlib.sha256(whole).hexdigest() + "\n", encoding="ascii")
