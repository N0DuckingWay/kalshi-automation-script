"""
File: test_contract_models.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests the training of the four models that forecast one contract at a time
    and trade pairs (config.MODEL_CONTRACT_KINDS): which contracts each month's
    model learns from, and which of their hours and columns, which of their
    events pick its settings and how the events are dealt out to calibrate it,
    which contracts count as one event, that a pair's forecast comes from its
    two contracts' chances, that each model's results are of its own forecasts,
    which single contracts are scored, what a later run keeps, and that the
    models of pairs are the same with and without them. It also tests what the
    final models' effect figures explain, and that a final model file made from
    a pair database of another format is made again. The parts such a model is
    saved in are tested in tests/test_model_wrappers.py.

Dependencies:
    kalshi_betting's backtester (its check of a run's results), config,
    input_effects, model_lab, model_live (the live reader of a model file),
    model_wrappers, pair_db and pair_features, the made-up pair database
    (tests/model_lab_fixture.py), and the small settings and helpers of
    tests/test_model_lab.py. scikit-learn, XGBoost and joblib must be installed.

Notes:
    - Nothing here reads the real pair database or the real models folder.
    - The made-up database gains the tables of single contracts here: every
      contract of its pairs, and the contracts of _alone_contracts, which are
      in no pair.
    - Only October and November 2026 have enough pairs to be tested, and one
      training run (the fixture run) serves most tests: it carries on with the
      folder of a run asked for the models of pairs alone.
"""
import json
import math
import shutil
import sqlite3
import sys
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import joblib
import numpy as np
import pytest

import tests.model_lab_fixture as fixture
from kalshi_betting import (
    backtester,
    config,
    input_effects,
    model_lab,
    model_live,
    model_wrappers,
    pair_db,
    pair_features,
)

from .test_model_lab import _REPLAY_K, _SMALL, _by_hand, _ended_process_number, _rows, _ts

_KINDS = config.MODEL_CONTRACT_BASE
_BOTH = (*config.MODEL_KINDS, *_KINDS)
# The small settings with what config.py ships switched on: models start from the price,
# every event calibrates them, their inputs are reshaped and the newest events pick settings
_SETTINGS = {
    **_SMALL,
    "MODEL_CONTRACT_KINDS": _KINDS,
    "MODEL_PRICE_START": True,
    "MODEL_CALIBRATION": "all_events",
    "MODEL_RESHAPED_INPUTS": True,
    "MODEL_VALIDATION_SHARE": 0.1,
    "MODEL_MIN_VALIDATION_EVENTS": 6,
    "MODEL_TUNING_FOLDS": 3,
    "MODEL_TUNING_RULE": "best",
    "MODEL_TUNING_GRIDS": {
        "logit": {"C": (0.01, 1.0)}, "random_forest": {}, "xgboost": {"max_depth": (1, 3)},
        "neural_network": {}},
    "MODEL_MIN_ONEHOT_EVENTS": 5,
    "MODEL_MIN_TRAIN_PAIRS": 230,
    "MODEL_MIN_TRAIN_CONTRACTS": 150,
    # Few enough that some contract has no hour among them
    "MODEL_TRAIN_MAX_ROWS": 1_000,
    "MODEL_TEST_SAMPLE_CONTRACT_ROWS": 400,
}
_TABLES = ("leg_forecasts", "tested_contracts", "contract_test_rows", "contract_forecasts")
# The month whose training rows the tests that run no whole training use
_MONTH = date(2026, 10, 1)
_HOUR, _DAY = 3_600, 86_400

# The question of each event in no pair that asks what another event asks too
_WEEKLY, _TWICE, _STRIKE = ("what will the speaker say this week", "will it rain on 10 june",
                            "will the strike end")
_SHARED_QUESTIONS = {
    "KXSAY-1": _WEEKLY, "KXSAY-3": _WEEKLY, "KXSAY-4": _WEEKLY, "KXSAY-5": _WEEKLY,
    "KXSAY-6": _WEEKLY, "KXRAIN-JUN10": _TWICE, "KXWEATHER-JUN10": _TWICE,
    "KXSTRIKE-AUG": _STRIKE, "KXSTRIKE-APR": _STRIKE, "KXSTRIKE-JUN": _STRIKE,
    "KXSTRIKE-JUL": _STRIKE}
# Stored without its opening, and stored with neither an opening nor a quoted hour
_NO_OPENING, _NO_HOURS = "KXSTRIKE-LATE", "KXSTRIKE-MUTE"
# The two first quoted long after they opened, the first of them only in its last 19 hours ->
# how many hours after
_QUOTED_LATE = {"KXSTRIKE-EARLY": 245, "KXMEET-3-T": 100}


# ── The made-up single contracts ──────────────────────────────────────────────

def _alone(ticker: str, event: str, tag: str, deadline: date, opened: int, *, yes: bool = False,
           waited: int = _HOUR) -> fixture._Contract:
    """
    Make one contract that is in no pair.

    Args:
        ticker (str): Its ticker.
        event (str): Its event's ticker; its series is the part before the hyphen.
        tag (str): Its one tag, which decides its category and event type.
        deadline (date): Its stated deadline.
        opened (int): When its market opened, Unix seconds.
        yes (bool): Whether it closed on a YES five days after it opened; else
            it closed on a NO when its deadline ended.
        waited (int): How many seconds after its close it was settled.

    Returns:
        fixture._Contract: The contract.
    """
    category = {**{tag: name for name, tag in fixture.CATEGORIES}, fixture.SOLO_TAG: "Crypto"}[tag]
    close = opened + 5 * _DAY if yes else pair_features.deadline_end_ts(deadline)
    return fixture._Contract(
        ticker=ticker, event_ticker=event, series=event.split("-")[0], category=category,
        tags=(tag,), deadline=deadline, open_ts=opened, close_ts=close,
        settlement_ts=close + waited, yes=yes, hazard=0.03, risky=yes)


def _alone_contracts() -> list[fixture._Contract]:
    """
    Make the contracts that are in no pair.

    Returns:
        list[fixture._Contract]: Six weeks of one weekly question on five
            events, each week's planned hours overlapping the next one's by
            exactly a day; one 18-hour question asked by two series; one
            question at four deadlines months apart, whose longest contract
            settled YES before the next two opened, and whose last one was
            never quoted; and eight meetings, a month apart, which carry the
            tag that only one event of the pairs has, and two of which were
            settled at the very moment a month began.
    """
    out = []
    for week, event in enumerate(("KXSAY-1", "KXSAY-1", "KXSAY-3", "KXSAY-4", "KXSAY-5",
                                  "KXSAY-6")):
        last = date(2026, 5, 3) + timedelta(days=7 * week)
        # Each opens 8 days before its deadline ends, a day before the week before it ends
        out.append(_alone(f"KXSAY-W{week}", event, "Congress", last,
                          pair_features.deadline_end_ts(last) - 8 * _DAY))
    rain = date(2026, 6, 10)
    out += [_alone(f"{event}-T", event, "Congress", rain, _ts(rain) + 6 * _HOUR)
            for event in ("KXRAIN-JUN10", "KXWEATHER-JUN10")]
    out += [_alone("KXSTRIKE-LONG", "KXSTRIKE-AUG", "CPI", date(2026, 8, 31),
                   _ts(date(2026, 4, 1)), yes=True),
            _alone("KXSTRIKE-EARLY", "KXSTRIKE-APR", "CPI", date(2026, 4, 20),
                   _ts(date(2026, 4, 10))),
            _alone(_NO_OPENING, "KXSTRIKE-JUN", "CPI", date(2026, 6, 10),
                   _ts(date(2026, 6, 1))),
            _alone(_NO_HOURS, "KXSTRIKE-JUL", "CPI", date(2026, 7, 10), _ts(date(2026, 7, 1)))]
    for month in range(2, 10):
        last = date(2026, month, 10)
        until_next = _ts(date(2026, month + 1, 1)) - pair_features.deadline_end_ts(last)
        out.append(_alone(f"KXMEET-{month}-T", f"KXMEET-{month}", fixture.SOLO_TAG, last,
                          _ts(date(2026, month, 1)), yes=month % 2 == 0,
                          waited=until_next if month in (7, 9) else _HOUR))
    return out


def _hour_rows(contract: fixture._Contract, rng: np.random.Generator) -> list[tuple]:
    """
    Work out a contract's quoted hours, from its opening to its close.

    Its price follows its chance as the pairs' fixture prices it, and its open
    interest gives away whether its event is a risky one. The columns the pairs'
    fixture leaves empty are empty here too.

    Args:
        contract (fixture._Contract): The contract.
        rng (np.random.Generator): Its own random numbers.

    Returns:
        list[tuple]: One row per hour: the hour, its draw and every hourly column.
    """
    rows = []
    for number, hour in enumerate(range(contract.open_ts, contract.close_ts, _HOUR)):
        middle = min(max(fixture._fair(contract, hour) + rng.normal(0.0, 0.01), 0.02), 0.98)
        row = dict.fromkeys(pair_features.CONTRACT_COLUMNS)
        row.update({
            "yes_ask": round(middle + fixture.HALF_WIDTH, 6),
            "yes_bid": round(middle - fixture.HALF_WIDTH, 6),
            "no_ask": round(1.0 - middle + fixture.HALF_WIDTH, 6), "quote_age_h": 0.5,
            "width": 2 * fixture.HALF_WIDTH, "volume_1d": float(rng.integers(0, 50)),
            "open_interest": round(1_000.0 * (0.2 + 0.3 * contract.risky)
                                   + float(rng.normal(0, 30)), 1),
            "hours_to_deadline": (pair_features.deadline_end_ts(contract.deadline) - hour) / _HOUR})
        if number % 7:
            row["net_buying_1w"] = round(np.sin(number), 3)
        rows.append((hour, pair_features.contract_draw(contract.ticker, hour), *row.values()))
    return rows


def _write_single_contracts(path: Path) -> None:
    """
    Add every single contract and its hours to the made-up pair database.

    Args:
        path (Path): The database, as the pairs' fixture wrote it.
    """
    contracts = sorted(fixture._contracts(False)[0] + _alone_contracts(),
                       key=lambda contract: contract.ticker)
    conn = sqlite3.connect(path)
    with conn:
        for number, contract in enumerate(contracts, start=1):
            rows = [] if contract.ticker == _NO_HOURS else _hour_rows(
                contract, np.random.default_rng(70_000 + number))
            rows = rows[_QUOTED_LATE.get(contract.ticker, 0):]
            opened = None if contract.ticker in (_NO_OPENING, _NO_HOURS) else contract.open_ts
            types = [int(name in fixture.EVENT_TYPES[contract.tags[0]])
                     for name in pair_features.EVENT_TYPE_COLUMNS]
            event = contract.event_ticker
            values = (number, contract.ticker, event, contract.series, f"Will {event} happen?",
                      f"By {contract.deadline.isoformat()}", "", contract.category,
                      json.dumps(list(contract.tags)),
                      _SHARED_QUESTIONS.get(event, f"will {event.lower()} happen"),
                      contract.deadline.isoformat(), opened, contract.close_ts,
                      contract.settlement_ts, int(contract.yes), rows[0][0] if rows else None,
                      len(rows), *types)
            conn.execute(f"INSERT INTO single_contracts VALUES ({', '.join('?' * len(values))})",
                         values)
            # The contract, the hour, its draw and the hourly columns
            width = 3 + len(pair_features.CONTRACT_COLUMNS)
            conn.executemany(f"INSERT INTO contract_hours VALUES ({', '.join('?' * width)})",
                             [(number, *row) for row in rows])
    conn.close()


@pytest.fixture(scope="module", autouse=True)
def _small_constants():
    """Patch the training constants for every test of the module."""
    with pytest.MonkeyPatch.context() as patcher:
        for name, value in _SETTINGS.items():
            patcher.setattr(config, name, value)
        yield


@pytest.fixture(scope="module")
def database(tmp_path_factory) -> Path:
    """The made-up pair database with its single contracts, written once for the module."""
    path = fixture.write_model_lab_fixture(tmp_path_factory.mktemp("contracts_db")
                                           / "pairs.sqlite")
    _write_single_contracts(path)
    return path


@pytest.fixture(scope="module")
def constants() -> model_lab._Constants:
    """The run's constants, as the module's settings give them."""
    return model_lab._constants_now()


@pytest.fixture(scope="module")
def conn(database):
    """The made-up database, open read-only."""
    conn = pair_db.open_read_only(database)
    yield conn
    conn.close()


@pytest.fixture(scope="module")
def facts(database, conn) -> model_lab._Database:
    """The pairs' facts, by the training's own reader."""
    return model_lab._read_database(conn, database)


@pytest.fixture(scope="module")
def contracts(conn, facts, constants) -> model_lab._Contracts:
    """The single contracts' facts, by the training's own reader."""
    return model_lab._read_contracts(conn, facts, constants)


@pytest.fixture(scope="module")
def rows(conn, contracts, constants) -> model_lab._TrainingSet:
    """October 2026's training rows of single contracts."""
    return model_lab._contract_training_set(
        conn, contracts, model_lab._contract_plan(contracts, _MONTH, constants), constants)


@pytest.fixture(scope="module")
def pairs_alone(database, tmp_path_factory) -> model_lab.TrainingRun:
    """A training run asked for the models of pairs alone."""
    folder = tmp_path_factory.mktemp("pairs_alone")
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(config, "MODEL_CONTRACT_KINDS", ())
        return model_lab.train(database, folder / "models", log_file=folder / "lab.log")


@pytest.fixture(scope="module")
def run(database, pairs_alone, tmp_path_factory) -> model_lab.TrainingRun:
    """
    The run that adds the single-contract models to that run's folder.

    Its forecasts file is first made one from before there were such models:
    without their four tables.
    """
    folder = tmp_path_factory.mktemp("both")
    shutil.copytree(pairs_alone.out_dir, folder / "models")
    _change(folder / "models" / config.MODEL_PREDICTIONS_FILENAME,
            *(f"DROP TABLE {table}" for table in _TABLES))
    return model_lab.train(database, folder / "models", log_file=folder / "lab.log")


@pytest.fixture
def folder(run, tmp_path) -> Path:
    """A copy of that run's models folder, which a test may change."""
    return Path(shutil.copytree(run.out_dir, tmp_path / "models"))


def _change(path: Path, *statements: str) -> None:
    """Change a forecasts file, and keep its checksum as training would have left it."""
    conn = sqlite3.connect(path)
    with conn:
        for statement in statements:
            conn.execute(statement)
    conn.close()
    fixture.keep_checksum(path.parent)


def _train(database: Path, folder: Path) -> model_lab.TrainingRun:
    """Train into a folder."""
    return model_lab.train(database, folder, log_file=folder.parent / "lab.log")


def _kept(path: Path, kinds=_BOTH) -> dict[str, list[tuple]]:
    """What a forecasts file holds of some kinds: each table's rows, in order."""
    marks = ", ".join("?" * len(kinds))
    return {table: _rows(path, f"SELECT * FROM {table} WHERE kind IN ({marks}) ORDER BY 1, 2, 3, 4",
                         tuple(kinds))
            for table in ("months", "finals", "forecasts", "first_buys", "month_checks",
                          "month_picks", "input_effects", "leg_forecasts", "contract_forecasts")}


def _wrapper(run: model_lab.TrainingRun, kind: str, month: date) -> model_wrappers.PairFromContracts:
    """A month's kept single-contract model."""
    [(name,)] = _rows(run.predictions_file, "SELECT model_file FROM months WHERE kind = ? "
                                            "AND month = ?", (kind, f"{month:%Y-%m}"))
    return joblib.load(run.out_dir / config.MODEL_WALK_FORWARD_DIRNAME / name)["model"]


def _train_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make training fail: a model of pairs alone, to save time, and with any other the test."""
    def refuse(_family: str, training: model_lab._TrainingSet, _constants: model_lab._Constants):
        """Take _fit_picked's place, and train neither."""
        if training.unit == "contract":
            pytest.fail("a single-contract model was trained again")
        raise ValueError("not trained here")

    monkeypatch.setattr(model_lab, "_fit_picked", refuse)


def _assert_same_forecasts(run: model_lab.TrainingRun, again: model_lab.TrainingRun,
                           kinds=_BOTH) -> None:
    """Check that two runs hold the same forecasts of some kinds, made by the same models."""
    before, after = _kept(run.predictions_file, kinds), _kept(again.predictions_file, kinds)
    for table in ("forecasts", "leg_forecasts", "contract_forecasts"):
        was, now = (np.array([[part for part in row if isinstance(part, float)]
                              for row in kept[table]]) for kept in (before, after))
        # A network asked about other hours at once rounds its last places another way
        np.testing.assert_allclose(now, was, rtol=1e-6)
        assert [[part for part in row if not isinstance(part, float)] for row in after[table]] == [
            [part for part in row if not isinstance(part, float)] for row in before[table]]


# ── What a month learns from ──────────────────────────────────────────────────

@pytest.mark.parametrize("cutoff", [date(2026, 8, 1), _MONTH])
def test_a_contract_teaches_only_once_its_own_deadline_and_settlement_are_past(
        database, contracts, constants, cutoff):
    """
    By its own deadline plus 14 days, never its pair's; a result known early waits for it too.

    And only a contract that was ever quoted: the others have no hour to learn from.
    """
    fit = {ticker: (date.fromisoformat(stated) + timedelta(days=14) < cutoff,
                    settled < _ts(cutoff), hours > 0)
           for ticker, stated, settled, hours in _rows(
               database, "SELECT ticker, stated_deadline, settlement_ts, quoted_hours "
                         "FROM single_contracts")}
    plan = model_lab._contract_plan(contracts, cutoff, constants)
    learned = {contracts.ticker[place] for place in plan.pairs}
    assert learned == {ticker for ticker, all_three in fit.items() if all(all_three)}
    # Each of the three conditions leaves some contracts out by itself
    assert {(False, True, True), (True, False, True), (True, True, False)} <= set(fit.values())
    # A result known at the month's first moment is not known before it
    assert _ts(cutoff) in _rows(database, "SELECT settlement_ts FROM single_contracts WHERE "
                                          "ticker = ?", (f"KXMEET-{cutoff.month - 1}-T",))[0]


def test_a_training_row_is_one_contract_at_one_quoted_hour(database, contracts, rows, constants):
    """
    Its columns read by name from the database, its vote one over the contract's planned hours.

    Those run from the contract's first quoted hour, not from its opening, to its deadline's end.
    """
    order = {name: place for place, name in enumerate(rows.plan.columns)}
    held = _rows(database, (
        "SELECT c.ticker, h.ts, c.resolved_yes, c.first_quoted_ts, c.stated_deadline, c.category, "
        "c.tags, " + ", ".join(f"h.{name}" for name in pair_features.CONTRACT_COLUMNS) + ", "
        + ", ".join(f"c.{name}" for name in pair_features.EVENT_TYPE_COLUMNS)
        + " FROM contract_hours AS h JOIN single_contracts AS c USING (contract_id) "
          "WHERE h.draw < ? ORDER BY c.contract_id, h.ts"), (rows.rate,))
    learned = {contracts.ticker[place] for place in rows.plan.pairs}
    held = [row for row in held if row[0] in learned]
    (every,), = _rows(database, "SELECT SUM(quoted_hours) FROM single_contracts WHERE ticker IN "
                                "(SELECT value FROM json_each(?))", (json.dumps(sorted(learned)),))
    assert rows.rate == config.MODEL_TRAIN_MAX_ROWS / every and rows.unit == "contract"
    assert [contracts.ticker[place] for place in rows.pair] == [row[0] for row in held]
    assert rows.paid.tolist() == [row[2] for row in held]
    planned = [max((pair_features.deadline_end_ts(date.fromisoformat(row[4])) - row[3]) / _HOUR,
                   constants.weight_min_life_hours) for row in held]
    assert rows.votes == pytest.approx([1 / hours / rows.rate for hours in planned])
    assert _QUOTED_LATE.keys() <= {row[0] for row in held}
    names = [*(f"own_{name}" for name in pair_features.CONTRACT_COLUMNS),
             *pair_features.EVENT_TYPE_COLUMNS]
    expected = np.array([[np.nan if value is None else value for value in row[7:]]
                         for row in held], dtype=np.float32)
    for place, name in enumerate(names):
        if name in order:
            np.testing.assert_array_equal(rows.inputs[:, order[name]], expected[:, place], name)
    for name, carried in (("own_cat_crypto", [row[5] == "Crypto" for row in held]),
                          ("own_tag_btc", ["BTC" in json.loads(row[6]) for row in held])):
        assert rows.inputs[:, order[name]].tolist() == carried and 0 < sum(carried) < len(carried)
    # Every hourly column, whether or not it is ever filled, then what enough events carry
    assert set(names[:23]) <= set(order) and len(order) == rows.inputs.shape[1]
    assert all(value is None for value in (rows.month_k, rows.validation_k, *rows.fold_k))


def test_each_event_of_contracts_is_held_back_whole_and_dealt_to_one_part(database, contracts,
                                                                          rows):
    """
    Both by the contracts' own stated deadlines, never by when one was quoted or settled.

    The newest events pick the settings, so nothing that picks them may learn from an hour of
    those. Each part's forecasts come from a model that learned from the other parts.
    """
    stated = dict(_rows(database, "SELECT ticker, stated_deadline FROM single_contracts"))
    newest, size = {}, dict.fromkeys(contracts.groups, 0)
    for place in rows.plan.pairs:
        event = contracts.groups[contracts.group[place]]
        newest[event] = max(newest.get(event, ""), stated[contracts.ticker[place]])
        size[event] += 1
    order = sorted(newest, key=lambda event: (newest[event], event))
    # The fewest that hold a tenth of the contracts
    held = order[-7:]
    assert sum(size[event] for event in held) >= 0.1 * len(rows.plan.pairs) > sum(
        size[event] for event in held[1:])
    events = [contracts.groups[event] for event in rows.events]
    assert rows.validation.tolist() == [event in held for event in events]
    part = {event: place % 5 for place, event in enumerate(order)}
    assert rows.folds.tolist() == [part[event] for event in events]


def test_the_newest_contracts_can_be_kept_back_to_calibrate(conn, facts, contracts, constants):
    """The model does not learn from them, so no pair with one of them is checked as one it knew."""
    newest = replace(constants, calibration="newest_events")
    plan = model_lab._contract_plan(contracts, _MONTH, newest)
    taught = model_lab._contract_training_set(conn, contracts, plan, newest)
    assert taught.calibrated and taught.folds is None
    assert taught.held.tolist() == plan.held_groups[taught.events].tolist()
    last = {}
    for group, deadline in zip(contracts.group[plan.pairs], contracts.deadline[plan.pairs],
                               strict=True):
        last[group] = max(last.get(group, 0), deadline)
    assert min(day for group, day in last.items() if plan.held_groups[group]) >= max(
        day for group, day in last.items() if not plan.held_groups[group])
    training = model_lab._training_set(conn, facts, model_lab._plan(facts, _MONTH, newest), newest)
    learned, _ = model_lab._taught_pairs(facts, contracts, training, taught, [0])
    read, knew = ({contracts.ticker[place] for place in taught.pair[part]}
                  for part in (slice(None), ~taught.held))
    legs = [{facts.ticker_a[pair], facts.ticker_b[pair]} for pair in training.pair]
    assert learned.tolist() == [pair <= knew for pair in legs]
    assert 0 < learned.sum() < sum(pair <= read for pair in legs)


def test_a_label_is_read_once_enough_events_of_contracts_carry_it(conn, facts, contracts,
                                                                  constants):
    """Fewer than five events of pairs carry these two, so the models of pairs read neither."""
    read = {cutoff: set(model_lab._contract_plan(contracts, cutoff, constants).columns)
            for cutoff in (date(2026, 5, 1), _MONTH)}
    late = {"own_tag_solo", "type_meeting"}
    assert not late & read[date(2026, 5, 1)] and late <= read[_MONTH]
    assert "own_tag_btc" in read[date(2026, 5, 1)]
    of_pairs = set(model_lab._plan(facts, _MONTH, constants).columns)
    assert not {"a_tag_solo", "b_tag_solo", "type_meeting"} & of_pairs and "a_tag_btc" in of_pairs
    # A pair's row must hold the label for both contracts, under one name
    kind, _, label = facts.onehot_map["b_tag_solo"]
    for other in ("b_tag_solo_2", None):
        one_sided = {name: facts.onehot_map[name] for name in facts.onehot_map
                     if name != "b_tag_solo"} | ({other: (kind, "b", label)} if other else {})
        columns = tuple(other if name == "b_tag_solo" else name for name in facts.columns
                        if other or name != "b_tag_solo")
        found = model_lab._read_contracts(
            conn, replace(facts, onehot_map=one_sided, columns=columns), constants)
        assert set(contracts.columns) - set(found.columns) == {"own_tag_solo"}


# ── Which contracts are one event ─────────────────────────────────────────────

def test_contracts_that_can_resolve_together_are_one_event(database, contracts):
    group = {ticker: contracts.groups[place]
             for ticker, place in zip(contracts.ticker, contracts.group, strict=True)}
    pairs = _rows(database, "SELECT ticker_a, ticker_b, impossible FROM pairs")
    assert all(group[a] == group[b] for a, b, _ in pairs)
    # Also when nothing but a pair that settled impossibly joins the two events
    assert any(a.rsplit("-", 1)[0] != b.rsplit("-", 1)[0] for a, b, impossible in pairs
               if impossible)
    # One question by one deadline from two series, though each was open for 18 hours only
    assert group["KXRAIN-JUN10-T"] == group["KXWEATHER-JUN10-T"]
    # One question at deadlines too far apart for a pair: the two short ones never met, and the
    # long one, planned to last over both, had settled before either opened. The early one was
    # open for 11 days, though quoted only in its last 19 hours. The late one's opening is not
    # known, so its first quoted hour stands in; one with neither joins nobody
    assert len({group[f"KXSTRIKE-{name}"] for name in ("LONG", "EARLY", "LATE")}) == 1
    assert group[_NO_HOURS] != group["KXSTRIKE-LONG"]
    # A question asked again every week is a new one each week: six weeks on five events
    assert len({group[f"KXSAY-W{week}"] for week in range(6)}) == 5
    # Every other contract is in its event's group alone
    assert len({group[f"KXMEET-{month}-T"] for month in range(2, 10)}) == 8


def test_the_hours_two_contracts_must_share_are_a_setting(conn, facts, contracts, constants):
    """The weeks overlap by exactly a day: one hour less joins them all."""
    joined = model_lab._read_contracts(conn, facts,
                                       replace(constants, contract_overlap_hours=23))
    weeks = [contracts.ticker.index(f"KXSAY-W{week}") for week in range(6)]
    assert len(set(contracts.group[weeks].tolist())) == 5
    assert len(set(joined.group[weeks].tolist())) == 1


# ── The models of pairs are untouched ─────────────────────────────────────────

def test_the_models_of_pairs_are_the_same_with_and_without_them(pairs_alone, run):
    """The run asked for every kind works out the same keys, so it trains none of theirs again."""
    pairs = config.MODEL_KINDS
    assert _kept(pairs_alone.predictions_file, pairs) == _kept(run.predictions_file, pairs)
    assert [final for final in run.final_models if final[0] in pairs] == list(
        pairs_alone.final_models)
    for name in ("importance", "history", "calibration", "month_checks", "input_effects", "shap",
                 "conditional_shap", "picked", "entry_check"):
        assert {kind: getattr(run, name)[kind] for kind in pairs} == getattr(pairs_alone, name)
    assert run.settle_dropped == pairs_alone.settle_dropped
    assert {kind: run.months_trained[kind] for kind in pairs} == dict.fromkeys(pairs, ())
    # Asked for none of them, a run makes their tables and leaves them empty
    for table in _TABLES:
        assert _rows(pairs_alone.predictions_file, f"SELECT COUNT(*) FROM {table}") == [(0,)]


@pytest.mark.parametrize("changes, reason", [
    # The months of the run before are cleaned out with the final models
    ({"MODEL_MIN_TRAIN_CONTRACTS": 5_000},
     "it cannot be trained for 2026-10: its 218 single contracts on 66 event groups are fewer "
     "than the 5000 on 6 a model needs"),
    ({"MODEL_ROW_WEIGHTS": "pair_planned"},
     "single-contract models are built for hour weights only")],
    ids=["too few contracts", "other weights"])
def test_a_run_that_cannot_train_them_says_why_and_trains_the_models_of_pairs(
        database, run, folder, monkeypatch, changes, reason):
    for name, value in changes.items():
        monkeypatch.setattr(config, name, value)
    again = _train(database, folder)
    assert again.not_trained == {
        kind: f"The {config.MODEL_NAMES[kind]} model was not trained: {reason}."
        for kind in _KINDS}
    assert [kind for kind, *_ in again.final_models] == list(config.MODEL_KINDS)
    assert set(again.history) == set(again.importance) == set(config.MODEL_KINDS)
    assert not any(_kept(again.predictions_file, _KINDS).values())
    if "MODEL_MIN_TRAIN_CONTRACTS" in changes:
        assert _kept(again.predictions_file, config.MODEL_KINDS) == _kept(
            run.predictions_file, config.MODEL_KINDS)
    assert _problems(again) == []


@pytest.mark.parametrize("fails, unit", [("logit", "pair"), ("contract_logit", "contract")])
def test_a_kind_that_fails_leaves_the_other_seven(database, folder, monkeypatch, fails, unit):
    """Its forecasts of the month before go too: every kind with results covers the same hours."""
    for left in (folder / config.MODEL_WALK_FORWARD_DIRNAME).glob(f"{fails}-2026-11-*"):
        left.unlink()
    real = model_lab._fit_picked

    def fit(family: str, training: model_lab._TrainingSet, constants: model_lab._Constants):
        """Fail for that kind alone: what its rows are about tells the two logits apart."""
        if (family, training.unit) == ("logit", unit):
            raise ValueError("no luck")
        return real(family, training, constants)

    monkeypatch.setattr(model_lab, "_fit_picked", fit)
    again = _train(database, folder)
    [(kind, reason)] = again.not_trained.items()
    assert kind == fails and "no luck" in reason
    assert [kind for kind, *_ in again.final_models] == [kind for kind in _BOTH if kind != fails]
    assert not any(_kept(again.predictions_file, (fails,)).values())
    assert _problems(again) == []


def test_a_missing_library_is_missed_by_both_kinds_that_need_it(monkeypatch):
    monkeypatch.setitem(sys.modules, "xgboost", None)
    assert set(model_lab._libraries_missing(_BOTH)) == {"xgboost", "contract_xgboost"}


def test_a_month_whose_pairs_cannot_be_fitted_trains_neither(database, folder, monkeypatch):
    """Each kind of both sorts says so with one reason."""
    def refuse(*_given):
        """Refuse every month's rows of pairs."""
        raise model_lab._Untrainable("every pair paid")

    monkeypatch.setattr(model_lab, "_training_set", refuse)
    again = _train(database, folder)
    assert again.final_models == () and again.not_trained == {
        kind: f"The {config.MODEL_NAMES[kind]} model was not trained: the training rows of "
              "2026-10 cannot be fitted (every pair paid)." for kind in _BOTH}


# ── The forecasts of pairs ────────────────────────────────────────────────────

def _results(run: model_lab.TrainingRun) -> backtester.ModelResults | None:
    """A run's results as the backtest builds them, with no trade in a replay."""
    saved = replace(config.live_settings(), tier_floors=False, spread_band=(0.0, 1.0),
                    interval_discount=_REPLAY_K, size_cap=0.2)
    return backtester._model_results(
        run, saved=backtester._saved_rule(saved, date(2026, 12, 17), 0.2), entries=[],
        saved_entries=[], start_date=_MONTH, initial_balance=1_000.0, run_k=_REPLAY_K,
        series_categories=None, live=saved)


def _problems(run: model_lab.TrainingRun) -> list[str]:
    """What is wrong with a run's results."""
    return backtester.model_results_problems(_results(run))


def test_every_kind_forecasts_the_same_hours_of_the_same_pairs(run):
    """The run keeps no results for hours that some kinds forecast and others do not."""
    assert not run.not_trained and [kind for kind, *_ in run.final_models] == list(_BOTH)
    hours = {kind: _rows(run.predictions_file, "SELECT ticker_a, ticker_b, ts FROM forecasts "
                                               "WHERE kind = ? ORDER BY 1, 2, 3", (kind,))
             for kind in _BOTH}
    assert len(hours["logit"]) > 1_000 and len(set(map(str, hours.values()))) == 1
    assert run.tested_months == (_MONTH, date(2026, 11, 1))
    assert set(run.history) == set(_BOTH) and set(run.settle_dropped) == set(run.tested_months)
    assert _problems(run) == []


def test_each_models_figures_are_of_its_own_forecasts(run):
    """
    Its score on pairs, its scores on single contracts and how often its chance is at its most.

    Single contracts are scored twice: one at a time, and as the two contracts of each pair hour
    the saved rules allow, which here is every pair hour.
    """
    results, view, asked = _results(run), (_MONTH, "all"), (_ts(_MONTH), "all")
    first, second = results.views[view], results.contract_views[view]
    rules = (_MONTH, config.MODEL_ROW_SET_RULES)
    assert results.views[rules].rows == first.rows
    shown, own = {}, {}
    for kind in _BOTH:
        name = config.MODEL_NAMES[kind]
        pairs = model_lab.scored_rows(run.predictions_file, kind, *asked)
        shown["pairs", kind] = first.metrics["brier_score"][name][0]
        own["pairs", kind] = np.mean((pairs.p - pairs.paid) ** 2)
        if kind in _KINDS:
            alone = model_lab.contract_scored_rows(run.predictions_file, kind, *asked)
            shown["contracts", kind] = second.metrics["brier_score"][name][0]
            own["contracts", kind] = np.mean((alone.p - alone.settled_yes) ** 2)
            both = model_lab.leg_rows(run.predictions_file, kind, *asked)
            shown["cap", kind] = first.at_cap[name]
            cap = config.MODEL_PROBABILITY_BOUNDS[1] - config.PRICE_EPSILON
            own["cap", kind] = np.mean(both.p >= cap)
            # Each contract's hour once, as first met: a contract can be in several pairs
            legs, told = both.contracts, {}
            for contract, ts, p, yes in zip(legs.contract.tolist(), legs.ts.tolist(),
                                            legs.p.tolist(), legs.settled_yes.tolist(),
                                            strict=True):
                if yes >= 0:
                    told.setdefault((contract, ts), (p - yes) ** 2)
            shown["rules", kind] = results.contract_views[rules].metrics["brier_score"][name][0]
            own["rules", kind] = np.mean(list(told.values()))
    assert shown == pytest.approx(own, abs=1e-12)
    # No two models have the same figure, so one shown in place of another is seen
    assert len({(what, round(float(figure), 9)) for (what, _), figure in own.items()}) == len(own)


@pytest.mark.parametrize("kind", _KINDS)
def test_a_pairs_chance_is_made_of_its_two_contracts_chances(run, conn, facts, kind):
    """Both are kept beside it, and are what the contract model says of each contract's columns."""
    told = _rows(run.predictions_file, (
        "SELECT f.p, l.p_a, l.p_b, f.key = l.key, f.ticker_a, f.ticker_b, f.ts "
        "FROM forecasts AS f LEFT JOIN leg_forecasts AS l USING (kind, ticker_a, ticker_b, ts) "
        "WHERE kind = ? ORDER BY f.ticker_a, f.ticker_b, f.ts"), (kind,))
    p, p_a, p_b, same_key = (np.array(column) for column in list(zip(*told, strict=True))[:4])
    assert same_key.all() and p.tolist() == model_wrappers.pair_chance(p_a, p_b).tolist()
    assert len(told) == _rows(run.predictions_file, "SELECT COUNT(*) FROM leg_forecasts "
                                                    "WHERE kind = ?", (kind,))[0][0]
    # Asked by hand about one November hour, each contract's columns by their names
    a, b, ts = max(told, key=lambda row: row[6])[4:]
    contract_model = _wrapper(run, kind, date(2026, 11, 1)).contract_model
    pair_row = dict(zip(facts.columns, conn.execute(
        "SELECT " + ", ".join(f'm."{name}"' for name in facts.columns) + " FROM modelling AS m "
        "JOIN pairs AS p USING (pair_id) WHERE p.ticker_a = ? AND p.ticker_b = ? AND m.ts = ?",
        (a, b, ts)).fetchone(), strict=True))
    [place] = [place for place, row in enumerate(told) if row[4:] == (a, b, ts)]
    for leg, kept in (("a", p_a[place]), ("b", p_b[place])):
        own = [pair_row[model_wrappers.leg_column(name, leg) if name.startswith("own_") else name]
               for name in contract_model.columns]
        [asked] = model_live.forecast(contract_model, np.array(
            [[np.nan if value is None else value for value in own]], dtype=np.float32))
        assert asked == pytest.approx(kept), leg


def test_no_contract_of_a_tested_hour_teaches_that_months_model(run, contracts, rows, constants):
    ends = np.array([pair_features.deadline_end_ts(date.fromordinal(int(day)))
                     for day in contracts.deadline[rows.pair]])
    left = rows.inputs[:, rows.plan.columns.index("own_hours_to_deadline")].astype(np.float64)
    assert (ends - left * _HOUR).max() < _ts(_MONTH)
    for month in run.tested_months:
        plan = model_lab._contract_plan(contracts, month, constants)
        learned = {contracts.ticker[place] for place in plan.pairs}
        of_pairs = {ticker for pair in _rows(
            run.predictions_file, "SELECT DISTINCT ticker_a, ticker_b FROM test_rows "
            "WHERE month = ?", (f"{month:%Y-%m}",)) for ticker in pair}
        alone = {ticker for ticker, in _rows(
            run.predictions_file, "SELECT DISTINCT ticker FROM contract_test_rows "
            "WHERE month = ?", (f"{month:%Y-%m}",))}
        assert of_pairs and alone and not (of_pairs | alone) & learned


def _checked_by_hand(run: model_lab.TrainingRun, kind: str, month: date, conn: sqlite3.Connection,
                     facts: model_lab._Database, contracts: model_lab._Contracts,
                     constants: model_lab._Constants) -> tuple:
    """Score a month's model by hand on a database's pairs whose two contracts both taught it."""
    wrapper, plan = _wrapper(run, kind, month), model_lab._plan(facts, month, constants)
    taught = model_lab._contract_training_set(
        conn, contracts, model_lab._contract_plan(contracts, month, constants), constants)
    learned = {contracts.ticker[place] for place in set(taught.pair.tolist())}
    training = model_lab._training_set(conn, facts, plan, constants)
    both = np.array([{facts.ticker_a[pair], facts.ticker_b[pair]} <= learned
                     for pair in training.pair])
    assert 0 < both.sum() < len(both)
    # A pair's hour, told by the hours left to its first deadline
    left = training.inputs[both, plan.columns.index("a_hours_to_deadline")]
    wanted = {(int(facts.pair_id[pair]), float(hours)) for pair, hours in zip(
        training.pair[both], left, strict=True)}
    # Every column by its name, from the whole row
    read = [row for row in conn.execute(
        "SELECT pair_id, a_hours_to_deadline, pair_paid, gate_mid_spread, "
        + ", ".join(f'"{name}"' for name in wrapper.columns) + " FROM modelling")
            if (row[0], float(np.float32(row[1]))) in wanted]
    assert len(read) == both.sum()
    inputs = np.array([[np.nan if value is None else value for value in row[4:]]
                       for row in read], dtype=np.float32)
    place_of = {int(pair_id): place for place, pair_id in enumerate(facts.pair_id)}
    return _by_hand(
        model_live.forecast(wrapper, inputs), [row[3] for row in read],
        np.array([row[2] for row in read], dtype=bool),
        [facts.group[place_of[row[0]]] for row in read])


def _learned_check(run: model_lab.TrainingRun, kind: str, month: date) -> tuple:
    """How a run says a kind's model of a month scored on the hours it learned from."""
    [found] = [check[1] for check in run.month_checks[kind] if check[0] == month]
    return found


@pytest.mark.parametrize("kind", _KINDS)
def test_a_month_is_checked_on_the_pairs_whose_two_contracts_it_learned_from(
        run, conn, facts, contracts, constants, kind):
    """The model reads columns that the models of pairs leave out of those same hours."""
    for month in run.tested_months:
        apart = {"a_tag_solo", "b_tag_solo", "type_meeting"}
        assert apart <= set(_wrapper(run, kind, month).columns)
        assert not apart & set(model_lab._plan(facts, month, constants).columns)
        assert _learned_check(run, kind, month) == _checked_by_hand(
            run, kind, month, conn, facts, contracts, constants)


def test_a_tested_pair_is_new_when_no_contract_of_its_event_taught_the_model(
        database, run, folder, facts, contracts, constants, monkeypatch):
    """Not when no pair of it did: a first contract can be known before any pair is."""
    asked = {}
    real = model_lab._check_new_months
    monkeypatch.setattr(model_lab, "_check_new_months", lambda conn, kind, months, seen: (
        asked.update({kind: seen}), real(conn, kind, months, seen)))
    _train(database, folder)
    event = dict(zip(contracts.ticker, contracts.group, strict=True))
    for month in run.tested_months:
        taught = set(contracts.group[
            model_lab._contract_plan(contracts, month, constants).pairs].tolist())
        old = {facts.groups[facts.group[place]] for place, ticker in enumerate(facts.ticker_a)
               if event[ticker] in taught}
        for kind in _KINDS:
            assert asked[kind][month] == old
        assert asked["logit"][month] <= old
    assert any(asked["logit"][month] < asked["contract_logit"][month]
               for month in run.tested_months)


# ── The hours of single contracts that are scored ─────────────────────────────

def test_a_contract_is_scored_once_its_result_has_had_time_to_settle(database, run, contracts):
    """On a fixed sample of its hours and its Monday hours, and no contract that is too recent."""
    ends = {f"{month:%Y-%m}": (_ts(month), _ts(model_lab._next_month(month)))
            for month in run.tested_months}
    tested = {ticker: (yes, contracts.groups[contracts.group[contracts.ticker.index(ticker)]])
              for ticker, yes, stated in _rows(
                  database, "SELECT ticker, resolved_yes, stated_deadline FROM single_contracts")
              if date.fromisoformat(stated) + timedelta(days=14) <= fixture.DATA_THROUGH}
    checkpoints = {ts for ts, monday in model_lab._checkpoints(
        run.tested_months[0], fixture.DATA_THROUGH) if monday}
    seen = set()
    for month, (start, end) in ends.items():
        hours = [row for row in _rows(
            database, "SELECT c.ticker, h.ts, h.draw, (h.yes_ask + 1 - h.no_ask) / 2 "
            "FROM contract_hours AS h JOIN single_contracts AS c USING (contract_id) "
            "WHERE h.ts >= ? AND h.ts < ? ORDER BY 1, 2", (start, end)) if row[0] in tested]
        rate = config.MODEL_TEST_SAMPLE_CONTRACT_ROWS / len(hours)
        assert rate < 1
        expected = [(ticker, ts, int(ts in checkpoints), int(draw < rate))
                    for ticker, ts, draw, _ in hours if draw < rate or ts in checkpoints]
        stored = _rows(run.predictions_file, "SELECT ticker, ts, monday, sampled, price "
                       "FROM contract_test_rows WHERE month = ? ORDER BY 1, 2", (month,))
        assert [row[:4] for row in stored] == expected
        price = {row[:2]: row[3] for row in hours}
        assert [row[4] for row in stored] == pytest.approx([price[row[:2]] for row in stored])
        seen |= {row[0] for row in stored}
        # Some contract with an hour in the month is left out as too recent
        assert _rows(database, "SELECT COUNT(DISTINCT c.ticker) FROM contract_hours AS h JOIN "
                     "single_contracts AS c USING (contract_id) WHERE h.ts >= ? AND h.ts < ?",
                     (start, end))[0][0] > len({row[0] for row in hours})
    assert {ticker: (yes, event) for ticker, yes, event in _rows(
        run.predictions_file, "SELECT ticker, settled_yes, event_group FROM tested_contracts")
            } == {ticker: tested[ticker] for ticker in seen}
    # Every kind forecasts each of those hours once, with its month's model
    (count,), = _rows(run.predictions_file, "SELECT COUNT(*) FROM contract_test_rows")
    for kind in _KINDS:
        assert _rows(run.predictions_file, (
            "SELECT COUNT(*) FROM contract_forecasts AS f JOIN contract_test_rows AS t "
            "USING (ticker, ts) JOIN months AS m ON m.kind = f.kind AND m.month = t.month "
            "AND m.key = f.key WHERE f.kind = ?"), (kind,)) == [(count,)] and count > 800


# ── A later run ───────────────────────────────────────────────────────────────

def test_a_second_run_trains_and_measures_nothing(database, run, folder, monkeypatch):
    for module, name in ((model_lab, "_fit_picked"), (model_lab, "_learned_scores"),
                         (input_effects, "average_effects")):
        monkeypatch.setattr(module, name, lambda *given: pytest.fail("worked out again"))
    again = _train(database, folder)
    assert not any(again.months_trained.values()) and again.finals_trained == ()
    # Nor is any model asked about an hour of a pair or of a single contract
    assert again.rows_scored == dict.fromkeys(_BOTH, 0)
    assert _kept(again.predictions_file) == _kept(run.predictions_file)
    for table in ("tested_contracts", "contract_test_rows"):
        assert _rows(again.predictions_file, f"SELECT * FROM {table} ORDER BY 1, 2") == _rows(
            run.predictions_file, f"SELECT * FROM {table} ORDER BY 1, 2")
    for name in ("importance", "history", "month_checks", "input_effects", "shap",
                 "conditional_shap", "picked", "final_models"):
        assert getattr(again, name) == getattr(run, name)
    # The hours of the run before, which it compared its own with, are not left in the file
    assert not _rows(again.predictions_file,
                     "SELECT name FROM sqlite_master WHERE name LIKE 'old%'")


def test_an_hour_whose_data_changed_is_forecast_again(database, run, folder):
    """As are the hours of pairs whose data changed, with both contracts' chances."""
    path = folder / config.MODEL_PREDICTIONS_FILENAME
    [(ticker, ts)] = _rows(path, "SELECT ticker, ts FROM contract_test_rows ORDER BY 1, 2 LIMIT 1")
    [(a, b, hour)] = _rows(path, "SELECT ticker_a, ticker_b, ts FROM leg_forecasts "
                                 "ORDER BY 1, 2, 3 LIMIT 1")
    here, pair = f"ticker = '{ticker}' AND ts = {ts}", (
        f"ticker_a = '{a}' AND ticker_b = '{b}' AND ts = {hour}")
    _change(path, f"UPDATE contract_test_rows SET row_digest = 'other' WHERE {here}",
            f"UPDATE contract_forecasts SET p = 0.123 WHERE {here}",
            f"UPDATE test_rows SET row_digest = 'other' WHERE {pair}",
            f"UPDATE forecasts SET p = 0.123 WHERE {pair}",
            f"UPDATE leg_forecasts SET p_a = 0.123 WHERE {pair}",
            # Left by a model that no longer exists, for hours that are tested no more
            "INSERT INTO contract_forecasts VALUES ('contract_logit', 'KX-GONE', 0, 0.5, 'old')",
            "INSERT INTO leg_forecasts VALUES ('contract_logit', 'KX-A', 'KX-B', 0, 0.5, 0.5, "
            "'old')",
            # A contract that is tested no more
            "INSERT INTO tested_contracts VALUES ('KX-GONE', 1, 'KX-GONE')")
    again = _train(database, folder)
    assert not any(again.months_trained.values())
    # An hour of a pair each, and one of a single contract for the kinds that forecast those
    assert again.rows_scored == {**dict.fromkeys(config.MODEL_KINDS, 1), **dict.fromkeys(_KINDS, 2)}
    _assert_same_forecasts(run, again)
    for table in ("contract_test_rows", "tested_contracts"):
        assert _rows(path, f"SELECT * FROM {table} ORDER BY 1, 2") == _rows(
            run.predictions_file, f"SELECT * FROM {table} ORDER BY 1, 2")


def _changed_pairs(database: Path, folder: Path, statement: str, *given) -> Path:
    """Copy the made-up database into a folder, and change what it says of its pairs."""
    path = Path(shutil.copyfile(database, folder / "pairs.sqlite"))
    conn = sqlite3.connect(path)
    with conn:
        conn.execute(statement, given)
    conn.close()
    return path


def test_a_kept_model_finds_a_pairs_columns_by_name(database, run, folder, facts, tmp_path,
                                                    monkeypatch):
    """Its key says nothing of their order, so it is used again when that changed."""
    _train_nothing(monkeypatch)
    monkeypatch.setattr(pair_features, "SNAPSHOT_COLUMNS", pair_features.SNAPSHOT_COLUMNS[::-1])
    names = pair_features.model_input_columns(
        name for name in facts.columns if name in facts.onehot_map)
    other = _changed_pairs(database, tmp_path, "UPDATE meta SET value = ? WHERE key = ?",
                           json.dumps(names), pair_db.MODEL_INPUT_COLUMNS_KEY)
    again = _train(other, folder)
    assert set(again.not_trained) == set(config.MODEL_KINDS)
    # Every hour of a pair is another row now, and each is forecast as before
    assert again.rows_scored == dict.fromkeys(_KINDS, len(_rows(
        run.predictions_file, "SELECT 1 FROM test_rows")))
    _assert_same_forecasts(run, again, _KINDS)
    for kind in _KINDS:
        for month in run.tested_months:
            assert np.hstack(_learned_check(again, kind, month)) == pytest.approx(
                np.hstack(_learned_check(run, kind, month))), (kind, month)


def test_a_kept_model_is_checked_again_when_the_pairs_changed(database, run, folder, contracts,
                                                              constants, tmp_path, monkeypatch):
    """Its key covers the contracts it learned from, not the pairs' hours it is checked on."""
    _train_nothing(monkeypatch)
    # Of a third of the pairs, no hour before the first tested month can be bought any more
    other = _changed_pairs(
        database, tmp_path,
        "UPDATE snapshots SET buyable = 0 WHERE pair_id % 3 = 0 AND ts < ?", _ts(_MONTH))
    again = _train(other, folder)
    assert set(again.not_trained) == set(config.MODEL_KINDS)
    assert again.rows_scored == dict.fromkeys(_KINDS, 0)
    conn = pair_db.open_read_only(other)
    facts = model_lab._read_database(conn, other)
    for kind in _KINDS:
        for month in run.tested_months:
            found = _learned_check(again, kind, month)
            assert found == _checked_by_hand(again, kind, month, conn, facts, contracts, constants)
            assert found != _learned_check(run, kind, month)
    conn.close()


@pytest.mark.parametrize("change, stays", [
    # Each score one step up, the least a number can move by. A random forest's can: it adds
    # up its trees' answers in the order its threads finish
    (lambda hours, events, scores: (
        hours, events, tuple(math.nextafter(score, 1.0) for score in scores)), True),
    (lambda hours, events, scores: (
        hours, events, tuple(score * 1.000001 for score in scores)), False),
    # One that cannot be worked out any more
    (lambda hours, events, scores: (hours, events, (*scores[:-1], None)), False),
    (lambda hours, events, scores: (hours, events + 1, scores), False)],
    ids=["rounding", "scores", "no_score", "events"])
def test_a_kept_models_check_is_replaced_only_when_more_than_rounding_moved_it(
        database, run, folder, monkeypatch, change, stays):
    """--new-models-only wants a model that did not change to give exactly the saved results."""
    _train_nothing(monkeypatch)
    # Only the models of pairs read it. Each has another key with it, so none says that the
    # month's pairs are the same
    monkeypatch.setattr(config, "MODEL_RESHAPE_LEAST_HOURS", config.MODEL_RESHAPE_LEAST_HOURS + 1)
    real = model_lab._learned_scores

    def moved(*given) -> tuple:
        """Take _learned_scores' place: its figures, the model's own changed."""
        hours, events, scores, of_price = real(*given)
        return *change(hours, events, scores), of_price

    monkeypatch.setattr(model_lab, "_learned_scores", moved)
    again = _train(database, folder)
    for kind in _KINDS:
        assert (again.month_checks[kind] == run.month_checks[kind]) == stays, kind


def test_a_month_trained_again_leaves_no_forecast_of_the_model_before(database, run, folder,
                                                                      monkeypatch):
    """One kind's settings changed: each of its hours is forecast by the new models alone."""
    params = {**config.MODEL_PARAMS, "random_forest": {**config.MODEL_PARAMS["random_forest"],
                                                       "max_depth": 2}}
    monkeypatch.setattr(config, "MODEL_PARAMS", params)
    again = _train(database, folder)
    changed = {"random_forest", "contract_random_forest"}
    assert {kind for kind, months in again.months_trained.items() if months} == changed
    before, after = _kept(run.predictions_file, _KINDS), _kept(again.predictions_file, _KINDS)
    for table in ("forecasts", "leg_forecasts", "contract_forecasts"):
        for kind in _KINDS:
            was, now = ([row for row in kept[table] if row[0] == kind] for kept in (before, after))
            assert len(was) == len(now) and (was == now) == (kind not in changed)
            assert not {row[-1] for row in was} & {row[-1] for row in now} or kind not in changed


def test_a_final_model_from_a_database_of_another_format_is_made_again(database, run, folder,
                                                                       tmp_path, monkeypatch):
    """A live run refuses one that names another; the months, which no live run reads, are kept."""
    monkeypatch.setattr(config, "MODELS_DIR", folder)
    monkeypatch.setattr(config, "PAIR_DATA_FORMAT", "pair-data-of-another-day")
    other = Path(shutil.copyfile(database, tmp_path / "pairs.sqlite"))
    conn = sqlite3.connect(other)
    with conn:
        conn.execute("UPDATE meta SET value = ? WHERE key = ?",
                     (config.PAIR_DATA_FORMAT, pair_db.FORMAT_KEY))
    conn.close()

    def pins(run: model_lab.TrainingRun) -> list[config.ModelPin]:
        """What a live run would be told to load."""
        return [config.ModelPin(kind=kind, file=file, digest=digest)
                for kind, file, digest, *_ in run.final_models]

    for pin in pins(run):
        with pytest.raises(model_live.ModelLoadError, match="learned from a pair database of"):
            model_live.load_pinned_model(pin)
    again = _train(other, folder)
    assert not any(again.months_trained.values()) and set(again.finals_trained) == set(_BOTH)
    for pin in pins(again):
        assert joblib.load(folder / pin.file)["pair_data_format"] == config.PAIR_DATA_FORMAT
        assert model_live.load_pinned_model(pin).pin == pin


def test_a_part_of_a_month_file_left_by_a_stopped_run_is_removed(tmp_path):
    left = tmp_path / (f".contract_logit-2026-10-0123456789abcdef.joblib."
                       f"{_ended_process_number()}.tmp")
    left.write_bytes(b"part of a file")
    model_lab._remove_dead_temporaries(tmp_path)
    assert not left.exists()


# ── The key of a single-contract model ────────────────────────────────────────

def test_a_change_to_what_only_they_read_leaves_every_model_of_pairs_alone(
        conn, facts, rows, constants, monkeypatch):
    training = {False: model_lab._training_set(conn, facts, model_lab._plan(
        facts, _MONTH, constants), constants), True: rows}
    versions = config.installed_model_libraries()

    def keys(constants: model_lab._Constants) -> dict[str, str]:
        """Each kind's key for the month."""
        return {kind: model_lab._model_key(kind, "2026-10", training[config.is_contract_kind(kind)],
                                           constants, versions) for kind in _BOTH}

    before = keys(constants)
    assert len(set(before.values())) == len(_BOTH)

    def changed(constants: model_lab._Constants = constants) -> list[str]:
        """The kinds whose key is another than before."""
        return [kind for kind, key in keys(constants).items() if key != before[kind]]

    assert not changed()
    with monkeypatch.context() as patch:
        patch.setattr(config, "MODEL_CONTRACT_RESHAPED_COLUMNS",
                      dict(list(config.MODEL_CONTRACT_RESHAPED_COLUMNS.items())[:-1]))
        assert changed() == list(_KINDS)
    for name in ("_OWN_PRICE_START_VERSION", "_CONTRACT_RESHAPED_VERSION",
                 "_PAIR_FROM_CONTRACTS_VERSION"):
        with monkeypatch.context() as patch:
            patch.setattr(model_lab, name, "another")
            assert changed() == list(_KINDS), name
    assert changed(replace(constants, contract_overlap_hours=36)) == list(_KINDS)
    # A family's settings are its single-contract model's too
    logit = {**constants.params, "logit": {**constants.params["logit"], "max_iter": 301}}
    assert changed(replace(constants, params=logit)) == ["logit", "contract_logit"]


# ── What a single-contract model is made of ───────────────────────────────────

def test_the_kinds_with_settings_to_try_pick_some_for_every_month(run):
    """On the events of contracts held back, as the models of pairs do on theirs."""
    for kind in ("contract_logit", "contract_xgboost"):
        picks = dict(run.picked[kind])
        assert all(picks[month].settings and picks[month].events for month in run.tested_months)


def test_the_logit_is_fitted_with_the_contracts_price_and_every_month_is_logged(run, contracts,
                                                                                rows):
    wrapper = _wrapper(run, "contract_logit", _MONTH)
    model = wrapper.contract_model
    assert isinstance(model, model_wrappers.OwnPriceStart)
    assert isinstance(model.model[-1], model_wrappers.OffsetLogit)
    assert isinstance(model.model[0], model_wrappers.ContractInputs)
    lines = (run.out_dir.parent / "lab.log").read_text(encoding="utf-8").splitlines()
    for kind in _KINDS:
        for label in ("2026-10", "2026-11", "final model"):
            told = [line for line in lines
                    if f"{config.MODEL_NAMES[kind]} {label}" in line and "trained" in line]
            assert len(told) == 1 and "starts from the contract's own price (level" in told[0]
    # How many events the contracts make, and how much of the scoring one of them decides
    share = {}
    for event, vote in zip(rows.events[rows.validation], rows.votes[rows.validation],
                           strict=True):
        share[event] = share.get(event, 0.0) + vote
    groups = len(set(contracts.group[rows.plan.pairs].tolist()))
    [told] = [line for line in lines if f"{len(rows.plan.pairs)} single contracts on {groups} "
              f"event groups, {len(rows.paid)} of" in line]
    assert f"the biggest group has {max(share.values()) / sum(share.values()):.0%} of" in told


@pytest.mark.parametrize("changes", [{}, {"price_start": False}, {"reshaped_inputs": False}],
                         ids=lambda changes: "+".join(changes) or "as shipped")
@pytest.mark.parametrize("family", config.MODEL_KINDS)
def test_the_effects_ask_the_contract_model_itself(rows, constants, family, changes):
    """With its price moved too, which moves where a forecast starts; one number a row."""
    constants = replace(constants, tuning_grids={}, **changes)
    model = model_lab._fit_picked(family, rows, constants)[0]
    inputs, forecast = model_lab._reads_its_columns(model, rows, constants)
    some = rows.inputs[5:60:3].copy()
    assert forecast(inputs[5:60:3]).shape == (len(some),)
    np.testing.assert_allclose(forecast(inputs[5:60:3]), model_live.forecast(model, some),
                               rtol=1e-5)
    # Every contract 10 cents dearer
    names = rows.plan.columns
    some[:, names.index("own_yes_ask")] += 0.1
    some[:, names.index("own_no_ask")] -= 0.1
    moved = (model_lab._base_model(model).named_steps["reshape"].transform(some)
             if constants.reshaped_inputs else some)
    np.testing.assert_allclose(forecast(moved), model_live.forecast(model, some), rtol=1e-5)


def test_moving_the_price_alone_moves_a_model_that_learned_nothing(rows, constants):
    """Its trees split nothing, so its forecast is the price and one number, and no more."""
    flat = replace(constants, tuning_grids={}, params={
        **constants.params, "xgboost": {**constants.params["xgboost"], "min_child_weight": 1e9}})
    model = model_lab._fit_picked("xgboost", rows, flat)[0]
    effects = {entry[0]: entry[2] for entry in model_lab._input_effects(
        model_lab._shares("xgboost", model, rows, flat), model, rows, flat, {})[0]}
    assert effects.pop("own_price_odds") > 0.05
    assert not any(effects.values())


def test_the_figures_of_a_final_model_explain_the_contract_model(run):
    """Every column it reads once, and both types of SHAP values the same hours."""
    for kind in _KINDS:
        named = [entry[0] for entry in run.input_effects[kind]]
        read = {*config.MODEL_CONTRACT_RESHAPED_COLUMNS,
                *(f"own_{name}" for name in pair_features.CONTRACT_KEPT_AS_STORED_COLUMNS)}
        assert len(named) == len(set(named)) and read <= set(named)
        assert all(name.startswith("own_") or name in pair_features.EVENT_TYPE_COLUMNS
                   for name in named)
        assert run.importance[kind] == tuple(
            entry[:2] for entry in run.input_effects[kind]
            if entry[1] > 0)[:config.MODEL_IMPORTANCE_TOP]
        marginal, conditional = dict(run.shap[kind]), dict(run.conditional_shap[kind])
        both = set(marginal) & set(conditional)
        assert "own_price_odds" in both
        for name in both:
            assert [value for value, _ in marginal[name]] == [
                value for value, _ in conditional[name]], name


def test_deleted_figures_are_worked_out_again_from_the_kept_files(database, run, folder):
    _change(folder / config.MODEL_PREDICTIONS_FILENAME,
            "DELETE FROM input_effects WHERE kind LIKE 'contract_%'")
    again = _train(database, folder)
    assert again.finals_trained == ()
    for name in ("input_effects", "shap", "conditional_shap"):
        assert getattr(again, name) == getattr(run, name)


def test_a_file_says_which_columns_of_a_pair_the_wrapper_reads(run, facts):
    for kind, file, *_ in run.final_models[len(config.MODEL_KINDS):]:
        held = joblib.load(run.out_dir / file)
        assert held["kind"] == kind and held["columns"] == list(held["model"].columns)
        assert set(held["columns"]) <= set(facts.columns)
        assert held["onehot"] == {name: tuple(facts.onehot_map[name]) for name in held["columns"]
                                  if name in facts.onehot_map}
        assert held["onehot"]["b_tag_solo"] == ("tag", "b", fixture.SOLO_TAG)
    # A month's file, and the month's row of the forecasts file, list the same as its wrapper
    for name, columns in _rows(run.predictions_file, "SELECT model_file, columns FROM months "
                               "WHERE kind LIKE 'contract_%'"):
        held = joblib.load(run.out_dir / config.MODEL_WALK_FORWARD_DIRNAME / name)
        assert held["columns"] == json.loads(columns) == list(held["model"].columns)


# ── Read back from the forecasts file ─────────────────────────────────────────

def test_one_single_contract_kind_can_be_read_back_alone(run):
    """Every other kind the results must name is listed as not asked for."""
    again = model_lab.run_from_file(run.predictions_file, ("contract_xgboost",),
                                    settle_dropped=run.settle_dropped, changes=run.changes)
    for name in ("entry_check", "calibration", "importance", "history", "month_checks", "picked",
                 "input_effects", "shap"):
        assert getattr(again, name) == {"contract_xgboost": getattr(run, name)["contract_xgboost"]}
    assert set(again.not_trained) == set(_BOTH) - {"contract_xgboost"}
    assert _problems(again) == []
    # A model of pairs asked for alone names none of the four
    again = model_lab.run_from_file(run.predictions_file, ("logit",),
                                    settle_dropped=run.settle_dropped, changes=run.changes)
    assert set(again.not_trained) == set(config.MODEL_KINDS) - {"logit"}
