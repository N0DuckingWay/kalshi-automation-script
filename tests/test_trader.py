"""Tests for trader.py: V2 order bodies and price/tick math, the rollback and
its one follow-up order, how uncertain outcomes are judged, the collateral transfers,
and the write pacer. All Kalshi calls are mocked, so the tests run offline.

Legs are named by the order they are sent: the NO leg goes first and is the
one the rollback undoes, the YES leg second. make_spec builds a time-series
pair (one question at two deadlines), the only type the trader accepts, so
the NO leg is market_b (TICK-B, the later deadline) and the YES leg market_a
(TICK-A, the earlier one). A spec of another type is built only to check that
nothing is read or sent for it (TestASpecOfAnotherPairTypeIsNeverSent).

_execute_one reads BOTH legs' positions before sending anything (the NO
leg's ticker first) and judges an exception by how a position changed
afterwards. Mocks therefore script get_positions replies in order with
side_effect (see positions_seq); every _execute_one call uses two baseline
reads first. A pair whose starting position on either market cannot be read
sends nothing (TestAPairIsSentOnlyWithBothStartingPositions), so a test of
what a pair sends answers those reads (flat_positions_client).

Every order goes through signed_request_json, which the tests mock.
TestV2IsTheOnlyOrderPath checks, on the syntax tree, that nothing reaches the
SDK's create-order methods, that only config.py reads ORDER_API_VERSION, and
that no code string starts with the retired /portfolio/orders path.

The write pacer (trader._WritePacer) is covered from `class _FakeClock` on.
Single-thread tests use _FakeClock; multi-thread tests use _SimTime,
simulated time that only moves once every thread is blocked, so their times
are exact on any machine.

The sale of held positions (sell_positions: its prices, order bodies and
outcomes) is covered from `_SALE_GRIDS` to the end, against _SaleExchange, a
stand-in order endpoint and positions ledger.
"""
import ast
import copy
import dataclasses
import inspect
import json
import logging
import math
import pickle
import random
import socket
import textwrap
import threading
import time
import uuid
from datetime import UTC, datetime
from decimal import ROUND_FLOOR, Decimal
from json import JSONDecodeError
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

import pytest
from kalshi_python_sync.exceptions import ApiException
from urllib3.exceptions import MaxRetryError, NameResolutionError, ReadTimeoutError

from kalshi_betting import _http, config, seller, trader
from kalshi_betting.config import (
    BUY_SLIPPAGE_TICKS,
    DEFAULT_EXCHANGE_INDEX,
    SALE_HEDGE_SLIPPAGE_TICKS,
    TRANSFER_PATH,
    V2_ORDER_PATH,
)
from kalshi_betting.reporter import SaleResult, TradeResult
from kalshi_betting.scanner import (
    ApiMarket,
    HeldPair,
    PriceRange,
    tick_size_for_price,
    walk_bids,
)
from kalshi_betting.trader import (
    _await_transfer_settlement,
    _build_no_order_v2,
    _build_rollback_order_v2,
    _build_yes_order_v2,
    _ceil_to_tick,
    _cents_to_centicents,
    _execute_one,
    _execute_transfer,
    _format_count,
    _format_price,
    _is_fok_kill,
    _ordered_legs,
    _partition_by_funding,
    _plan_transfers,
    _position_count,
    _required_cents_by_shard,
    _submit_order_v2,
    _transfers_active,
    _unfunded_shards,
    _v2_fill_status,
    _v2_limit_price,
    _v2_top_of_grid_price,
    _WritePacer,
    ensure_shard_collateral,
    execute_trades,
    pre_execution_check,
)

# The pauses before each re-read of a buy leg's position (trader._reread_position):
# all of them when no reading moves, only the first when the first re-read does
PAUSES = list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS)
FIRST_PAUSE = PAUSES[:1]

# Tick grids used by the V2 price-math tests, mirroring the regimes named by
# live `price_level_structure` values (see scanner.tick_size_for_price).
DECI_CENT_BANDS = [PriceRange(start=0.0, end=1.0, step=0.001)]
CENTER_DECI_EDGE_CENTI_BANDS = [
    PriceRange(start=0.0, end=0.01, step=0.0001),
    PriceRange(start=0.01, end=0.99, step=0.001),
    PriceRange(start=0.99, end=1.0, step=0.0001),
]


def _calls_retry_wrapper(fn) -> bool:
    """True when fn's body actually CALLS api_call_with_retry.

    Parses the AST rather than grepping the source text: several of these
    functions explain the no-retry rule in their own docstrings, so a
    substring search reports every one of them as a violation. Only a real
    call node counts.
    """
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    return any(
        isinstance(node, ast.Call)
        and getattr(node.func, "id", None) == "api_call_with_retry"
        for node in ast.walk(tree)
    )


class _StatusError(Exception):
    """Minimal stand-in for an SDK exception carrying an HTTP status.

    Mirrors tests/test_http.py's helper — api_call_with_retry classifies by
    the .status attribute, not by exception type.
    """

    def __init__(self, status: int):
        super().__init__(f"HTTP {status}")
        self.status = status


def make_market(structure: str = "", ranges: list | None = None) -> SimpleNamespace:
    """Market stand-in exposing only the two fields tick_size_for_price reads."""
    return SimpleNamespace(price_level_structure=structure, price_ranges=ranges)


def make_spec(
    x: int = 5,
    y: int | None = None,
    nA: float = 0.65,
    pB: float = 0.60,
    pair_type: str = "time_series",
    pA: float = 0.35,
    nB: float = 0.40,
    structure: str = "",
    ranges: list | None = None,
    shard_a: int = 0,
    shard_b: int = 0,
    cost_a: float = 0.0,
    cost_b: float = 0.0,
    title: str = "test pair",
) -> MagicMock:
    """Factory for a TradeSpec-like mock with the fields trader.py reads.

    `x` and `y` are the contract counts: `x` for market_a and `y` for
    market_b, whichever side each buys (counts follow the market, as in
    strategy.TradeSpec). `y` defaults to `x`; give the two different values
    to see which market's count an order or unwind carries. With the
    time-series default, the NO leg (market_b) buys `y` and the YES leg
    (market_a) buys `x`.

    `pair_type` decides the leg order (see _ordered_legs). The default
    "time_series" makes market_b/TICK-B the NO leg, priced at `nB` ($0.40),
    and market_a/TICK-A the YES leg, priced at `pA` ($0.35); any other type
    is a spec _ordered_legs refuses. The two prices the default pair does not
    trade, `nA` ($0.65) and `pB` ($0.60), differ from the two it does, so a
    leg priced from the wrong field shows in its order body; on each market
    the YES and NO prices add up to $1. All four prices are pinned as REAL
    floats: scanner.leg_prices reads `nB` directly, and a MagicMock
    auto-attribute there would TypeError in the price math.

    Both markets carry explicit tick-structure attributes because the V2 order
    builders price against the market's own grid via scanner.tick_size_for_price;
    the defaults ("" / None) mean "unknown", i.e. the $0.01 fallback grid.

    `shard_a`/`shard_b` pin REAL ints on each market's exchange_index (with
    the time-series default, shard_b is the NO leg's shard and shard_a the
    YES leg's). This must never be left to MagicMock's auto-attributes: an
    auto-attr is a truthy Mock that compares unequal to DEFAULT_EXCHANGE_INDEX
    (so every spec would look non-routable) and is not JSON-serializable in a
    V2 order body.

    `cost_a`/`cost_b` are the per-leg fee-inclusive DOLLAR costs the collateral
    planner sizes transfers from, pinned as REAL floats for the same reason —
    an auto-attr Mock would blow up (or silently mis-size) the ceil-to-cents
    conversion in _required_cents_by_shard.
    """
    pair = MagicMock()
    pair.market_a.ticker = "TICK-A"
    pair.market_a.title = "Market A"
    pair.market_a.price_level_structure = structure
    pair.market_a.price_ranges = ranges
    pair.market_a.exchange_index = shard_a
    pair.market_b.ticker = "TICK-B"
    pair.market_b.title = "Market B"
    pair.market_b.price_level_structure = structure
    pair.market_b.price_ranges = ranges
    pair.market_b.exchange_index = shard_b
    pair.pair_type = pair_type
    pair.pA = pA
    pair.pB = pB
    pair.nA = nA
    pair.nB = nB
    pair.canonical_title = title
    spec = MagicMock()
    spec.pair = pair
    spec.x = x
    spec.y = x if y is None else y
    spec.cost_with_fees_a = cost_a
    spec.cost_with_fees_b = cost_b
    return spec


def _no_leg(spec) -> trader._Leg:
    """The first-submitted NO leg of a spec, exactly as _execute_one resolves it."""
    return _ordered_legs(spec)[0]


def _yes_leg(spec) -> trader._Leg:
    """The second-submitted YES leg of a spec, exactly as _execute_one resolves it."""
    return _ordered_legs(spec)[1]


def _full_unwind_body(spec) -> dict:
    """The first unwind's body for a spec: its NO leg, for that leg's whole count."""
    leg = _no_leg(spec)
    return _build_rollback_order_v2(leg, leg.count)


def shard_status(transfers_active: bool = True) -> dict:
    """One parsed scanner.fetch_shard_statuses() entry."""
    return {
        "trading_active": True,
        "exchange_active": True,
        "intra_exchange_transfers_active": transfers_active,
        "description": "",
    }


def transfer_resp(transfer_id: str = "tr_abc123") -> dict:
    """Parsed POST /portfolio/intra_exchange_instance_transfer body.

    The SDK models no such route, so trader submits it through
    _http.signed_request_json, whose return value is the ALREADY-PARSED JSON
    body — mocks of that helper therefore return a plain dict, not a raw
    RESTResponse stand-in.
    """
    return {"transfer_id": transfer_id}


def v2_resp(fill_count, requested: int = 5) -> dict:
    """Parsed V2 create-order response body (signed_request_json's return).

    It leaves out client_order_id: the unwind refuses a reply whose
    client_order_id is not the one its order was sent with (a fresh uuid4 per
    order), and a scripted list of replies cannot know it. A reply that echoes
    the id (echo_client_order_id) is tested in TestTheUnwindsOneFollowUp.
    """
    return {
        "order": {
            "order_id": "ord-1",
            "fill_count": fill_count,
            "remaining_count": requested - fill_count,
            "ts_ms": 1_700_000_000_000,
        }
    }


# The body the V2 endpoint sent, verbatim, when it killed a fill-or-kill ask
# that could not fill on the production API (2026-09-28).
FOK_KILL_BODY = (
    '{"error":{"code":"fill_or_kill_insufficient_resting_volume",'
    '"message":"fill or kill insufficient resting volume"}}'
)


def fok_kill_error() -> ApiException:
    """The HTTP 409 the V2 endpoint answers a fill-or-kill that cannot fill."""
    return ApiException(status=409, reason="Conflict", body=FOK_KILL_BODY)


def positions_resp(ticker: str | None = None, position: float = 0) -> SimpleNamespace:
    """Raw get_positions response with zero or one market position.

    _position_count parses the raw JSON body (the SDK's MarketPosition model
    can't deserialize live responses anymore), with the count in the
    position_fp string field — mocks mirror that wire format.
    """
    mps = [] if ticker is None else [{"ticker": ticker, "position_fp": str(position)}]
    payload = {"market_positions": mps, "cursor": None}
    return SimpleNamespace(status=200, data=json.dumps(payload).encode("utf-8"))


def positions_seq(*readings) -> MagicMock:
    """Mock get_positions that answers successive calls from a script.

    Each element is either a (ticker, position) tuple, None for "no position
    on file", or an Exception instance to raise for that call. _execute_one
    reads BOTH baselines up front — the NO leg's ticker first, then the YES
    leg's, before either order is submitted, so no blocking call sits in the
    unhedged window between the NO leg's fill and the YES leg's submission —
    and then again after an ambiguous leg, so the script is consumed in that
    order:
        before_no, before_yes, [backstop], [after_no], [no lag re-reads],
        [after_yes], [yes lag re-reads]
    (for make_spec's time-series default that is TICK-B, TICK-A, ...).

    The optional [backstop] slot is the V2 NO-mapping check's own single-shot
    reads (see TestV2NoMappingBackstop); they hit the same client method, so
    they consume script entries like any other, but only on the V2 path and
    only while the mapping is unlatched.

    The optional lag re-read slots (DR-63/DR-64) are consumed only while the
    leg's post-failure delta reads ZERO or its reading is not a finite number
    (SW-06): _execute_one then re-reads that leg's ticker after each pause of
    config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS (1, 2 and 4 s), stopping at
    the first reading that moved or failed (SW-12), before concluding
    "confirmed non-fill". An ambiguous-leg test whose readings never move
    therefore needs one entry for the first read and one for each pause. A
    read past the end of the script fails the test at once (pytest.fail,
    which no handler in the code under test catches), rather than reading
    as a failed lookup: a failed last re-read after an unchanged one is
    judged on that earlier re-read (_unclear_leg_reading), so a short script
    would otherwise still reach the unchanged outcome. Script every read a
    test means to happen, and a failed read as an exception entry.

    A flat return_value cannot express this: before and after would be equal,
    which is precisely the delta-0 "confirmed non-fill" case.
    """
    effects = []
    for reading in readings:
        if isinstance(reading, BaseException):
            effects.append(reading)
        elif reading is None:
            effects.append(positions_resp())
        else:
            effects.append(positions_resp(*reading))
    return MagicMock(side_effect=_scripted_or_fail(effects, "positions_seq"))


def _scripted_or_fail(effects: list, name: str):
    """Answer successive calls from `effects`, failing the test past the end.

    Each entry is returned, or raised when it is an exception. A call after
    the last entry calls pytest.fail, whose exception derives from
    BaseException, so the code under test cannot swallow it as a failed
    read the way it would MagicMock's StopIteration.
    """
    remaining = iter(effects)

    def answer(*args, **kwargs):
        try:
            effect = next(remaining)
        except StopIteration:
            pytest.fail(
                f"{name} ran out: the code read the position more than the"
                f" {len(effects)} times scripted (this call: {args} {kwargs})"
            )
        if isinstance(effect, BaseException):
            raise effect
        return effect

    return answer


def flat_positions_client() -> MagicMock:
    """A client whose every position read answers "no position" (flat).

    _execute_one sends nothing unless both starting positions read as a
    finite number, so a test of what a pair sends needs a client that answers
    those reads; a bare MagicMock's reply cannot be parsed and reads as unread.
    """
    return MagicMock(get_positions_without_preload_content=MagicMock(
        return_value=positions_resp()))


@pytest.fixture(autouse=True)
def _reset_v2_mapping_latch(monkeypatch):
    """Start every test from a fresh process's unlatched NO-mapping state.

    trader._V2_NO_MAPPING_CONFIRMED is a PROCESS-lifetime latch that real
    execution flips, so without this a single test that confirms the mapping
    would silently disable the backstop for every test that runs after it.
    monkeypatch restores the pre-test value at teardown, so the latch can never
    leak across tests in either direction. Its twin, the disproven latch
    (trader._V2_NO_MAPPING_DISPROVEN), is cleared the same way for the whole
    suite by conftest.py.
    """
    monkeypatch.setattr(trader, "_V2_NO_MAPPING_CONFIRMED", False)


@pytest.fixture
def v2_mapping_confirmed(monkeypatch):
    """Pretend the V2 NO-leg mapping has already been confirmed this process.

    _execute_one()'s backstop reads the account position after the first V2
    NO-leg fill (see TestV2NoMappingBackstop). Classes exercising the rollback /
    disambiguation state machine on the V2 wire format aren't testing that
    check and must not have their position mocks consumed by it, so they start
    from the latched state a second trade would see.
    """
    monkeypatch.setattr(trader, "_V2_NO_MAPPING_CONFIRMED", True)


# How the stop-trading remedy names the ways a real-money run starts: the
# scheduler daemon and main.py by hand, and the defaults server, whose Confirm
# and trade starts a new process with its disproof latch clear.
_REMEDY_SCHEDULER_AND_MAIN = (
    "stop the scheduler daemon if it is running, and do not run main.py --mode prod"
)
_REMEDY_DEFAULTS_SERVER = (
    "the defaults server is running, stop it with Ctrl-C in the terminal running"
    " ./start_dashboard.sh or python3 -m kalshi_betting.defaults_server, and do not"
    " press Confirm and trade"
)


# What a disproof's CRITICAL says to do with the NO leg's position when the
# account held nothing on that market before the pair
_FLATTEN_REMEDY = "flatten this position by hand in the Kalshi UI"


def assert_disproof_names_the_remedy(caplog, remedy: str = _FLATTEN_REMEDY) -> None:
    """
    Assert the disproven-mapping CRITICAL says to stop trading and names the remedy.

    The remedy is to flatten the position by hand in the Kalshi UI when the
    account held nothing on the NO leg's market before the pair, and to bring
    it back to what it held otherwise (trader._restore_remedy). Either way the
    CRITICAL names no other order path.

    Args:
        caplog: pytest's log capture.
        remedy (str): The words expected between "and" and "; there is no
            other order path".

    Raises:
        AssertionError: When any of those words is missing.
    """
    criticals = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
    assert len(criticals) == 1, criticals
    message = criticals[0]
    assert "MAPPING DISPROVEN" in message
    assert "Stop trading" in message and "Kalshi UI" in message
    assert "no other order path to fall back on" in message
    # Stopping trading names every way a real-money run starts: the scheduler
    # daemon, main.py by hand and the defaults server's Confirm and trade
    assert _REMEDY_SCHEDULER_AND_MAIN in message
    assert _REMEDY_DEFAULTS_SERVER in message
    assert (
        f"Stop trading until this is understood ({_REMEDY_SCHEDULER_AND_MAIN}; if"
        f" {_REMEDY_DEFAULTS_SERVER}), and {remedy}; there is no other order path to"
        " fall back on."
    ) in message
    assert "legacy" not in message.lower()
    assert "ORDER_API_VERSION" not in message


def assert_ambiguous_stop_names_the_remedy(message: str) -> None:
    """
    Assert an ambiguous NO leg's run-stopping CRITICAL names the whole remedy.

    It must say to stop the bot and flatten by hand in the Kalshi UI, and then
    name every way a real-money run starts: the scheduler daemon, main.py by
    hand, and the defaults server's Confirm and trade.

    Args:
        message (str): The run-stopping CRITICAL's message.

    Raises:
        AssertionError: When any of those words is missing.
    """
    assert "Stop the bot and flatten this position by hand in the Kalshi UI." in message
    assert _REMEDY_SCHEDULER_AND_MAIN in message
    assert _REMEDY_DEFAULTS_SERVER in message
    assert (
        "Stop the bot and flatten this position by hand in the Kalshi UI. To stop the"
        f" bot, {_REMEDY_SCHEDULER_AND_MAIN}; if {_REMEDY_DEFAULTS_SERVER}."
    ) in message


class TestRollbackVerification:
    """_execute_one around the unwind: the unwind's own result is
    checked, a clean fill-or-kill rejection needs no position read, and both
    baselines are read before any order is sent. The NO-mapping check is
    pre-latched so it does not use up the position scripts."""

    @pytest.fixture(autouse=True)
    def _use_v2(self, v2_mapping_confirmed):
        """The V2 NO-leg mapping is already confirmed, as on a second trade."""

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    def test_an_unwind_that_finds_no_sellers_twice_is_rollback_failed(
        self, post, monkeypatch,
    ):
        # Both unwinds find nothing for sale: "rollback_failed", with all 5
        # still open. Each bid at the top of the grid ($0.99 here), whatever
        # the NO leg paid, and the second was for all 5 again
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)
        post.side_effect = [
            v2_resp(5),   # NO leg
            v2_resp(0),   # YES leg rejected
            v2_resp(0),   # the first unwind finds nothing for sale
            v2_resp(0),   # and so does the second
        ]
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(None, None)
        result = _execute_one(client, make_spec(nB=0.62))
        assert result.status == "rollback_failed"
        assert result.error == (
            "YES leg FoK not filled: status=canceled; two unwinds closed 0 of 5 NO"
            " contracts; 5 of 5 NO contracts still open"
        )
        for call in post.call_args_list[2:]:
            body = call.kwargs["body"]
            assert body["price"] == "0.9900"
            assert body["count"] == "5.00"
            assert body["reduce_only"] is True
            assert body["time_in_force"] == "immediate_or_cancel"
        assert post.call_count == 4

    def test_no_leg_fok_rejection_is_failed_without_position_check(self, post):
        # A 2xx with nothing filled is a non-fill: no extra read, no
        # rollback, no YES leg
        post.side_effect = [v2_resp(0)]
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(None, None)
        result = _execute_one(client, make_spec())
        assert result.status == "failed"
        assert "NO leg FoK not filled" in result.error
        assert post.call_count == 1
        # Only the two up-front baselines were read — no ambiguity snapshot
        assert client.get_positions_without_preload_content.call_count == 2

    def test_both_baselines_are_read_before_any_order_is_submitted(self, post):
        # Both baselines are read before the NO leg is sent, so no retried
        # read sits between the NO fill and the YES order
        calls: list[str] = []

        def record_positions(*args, **kwargs):
            calls.append("positions")
            return positions_resp()

        def record_order(*args, **kwargs):
            calls.append("order")
            return v2_resp(5)

        post.side_effect = record_order
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(side_effect=record_positions)

        result = _execute_one(client, make_spec())
        assert result.status == "executed"
        assert calls == ["positions", "positions", "order", "order"]


class TestNoLegExceptionDisambiguation:
    """The NO leg (TICK-B) raised: the outcome follows the position change,
    an existing holding is never read as this order's fill, and an
    unexplained change is never traded against."""

    @pytest.fixture(autouse=True)
    def _use_v2(self, v2_mapping_confirmed):
        """The V2 NO-leg mapping is already confirmed, as on a second trade."""

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    def test_external_no_position_unchanged_is_failed_not_unwound(self, post, monkeypatch):
        # BS-01: the account already holds 10 NO on TICK-B and the order did
        # not fill. The change is 0 on every read (DR-64), so "failed" with
        # no unwind
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)
        post.side_effect = TimeoutError("timeout")
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(
            ("TICK-B", -10),   # before_no
            None,              # before_yes (taken up front, unused here)
            ("TICK-B", -10),   # after_no — unmoved
            ("TICK-B", -10),   # lag re-reads after 1, 2 and 4 s — still unmoved
            ("TICK-B", -10),
            ("TICK-B", -10),
        )
        result = _execute_one(client, make_spec())
        assert result.status == "failed"
        assert post.call_count == 1

    def test_delta_of_our_no_buy_is_unwound(self, post):
        # Exception but the position moved by exactly minus the NO leg's
        # count, spec.y (timeout AFTER the fill) — the half-filled pair must
        # be unwound, not abandoned. The account also held 10 unrelated NO
        # contracts, which the delta correctly ignores.
        post.side_effect = [
            TimeoutError("timeout"),  # NO leg raises after actually filling
            v2_resp(5),               # rollback fills
        ]
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(
            ("TICK-B", -10),   # before_no
            None,              # before_yes (taken up front, unused here)
            ("TICK-B", -15),   # after_no — moved by -5 == -spec.y
        )
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "rolled_back"
        # Exactly one submission attempt for the NO leg, plus the rollback
        assert post.call_count == 2
        assert post.call_args_list[1].kwargs["body"]["reduce_only"] is True
        # The unwind is this pair's 5, never the 15 the account now holds
        assert post.call_args_list[1].kwargs["body"]["count"] == "5.00"

    def test_unattributable_delta_is_manual_review(self, post):
        # An unexplained change: manual_review, no unwind
        post.side_effect = TimeoutError("timeout")
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(
            ("TICK-B", 0),     # before_no
            None,              # before_yes (taken up front, unused here)
            ("TICK-B", -3),    # after_no — -3, but spec.y is 7
        )
        result = _execute_one(client, make_spec(x=7))
        assert result.status == "manual_review"
        assert "delta=-3" in result.error
        # No unwind order was submitted
        assert post.call_count == 1

    def test_snapshot_failure_is_manual_review(self, post):
        # The read failed, so the state is unknown: no unwind. The call count
        # also checks the read runs outside the except block, where the
        # TimeoutError context would make the retry wrapper retry it
        post.side_effect = TimeoutError("timeout")
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(
            None,                            # before_no
            None,                            # before_yes (taken up front)
            RuntimeError("lookup failed"),   # after_no — non-retryable → fail fast
        )
        with patch.object(_http.time, "sleep") as sleep:
            result = _execute_one(client, make_spec())
        assert result.status == "manual_review"
        assert "delta=None" in result.error
        assert post.call_count == 1
        assert client.get_positions_without_preload_content.call_count == 3
        sleep.assert_not_called()


class TestYesLegExceptionDisambiguation:
    """The YES leg (TICK-A) raised: judged by the position change, and never
    unwound on a change the order cannot explain."""

    @pytest.fixture(autouse=True)
    def _use_v2(self, v2_mapping_confirmed):
        """The V2 NO-leg mapping is already confirmed, as on a second trade, so
        the NO leg's fill costs no extra position read."""

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    def test_external_yes_position_unchanged_rolls_back(self, post, monkeypatch):
        # BS-01: the account already holds 5 YES on TICK-A and the YES leg did
        # not fill. The change is 0 on every read (DR-63), so the NO leg is
        # rolled back
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)
        post.side_effect = [
            v2_resp(5),               # NO leg
            TimeoutError("timeout"),  # YES leg raises, truly unfilled
            v2_resp(5),               # rollback fills
        ]
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(
            None,              # before_no
            ("TICK-A", 5),     # before_yes — pre-existing external position
            ("TICK-A", 5),     # after_yes — unmoved
            ("TICK-A", 5),     # lag re-reads after 1, 2 and 4 s — still unmoved
            ("TICK-A", 5),
            ("TICK-A", 5),
        )
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "rolled_back"
        assert post.call_count == 3

    def test_no_position_at_all_rolls_back(self, post, monkeypatch):
        # The ticker is absent on every read, re-reads included: a non-fill,
        # so the NO leg is unwound
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)
        post.side_effect = [
            v2_resp(5),               # NO leg
            TimeoutError("timeout"),  # YES leg raises, truly unfilled
            v2_resp(5),               # rollback fills
        ]
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(
            None, None, None, None, None, None,
        )
        result = _execute_one(client, make_spec())
        assert result.status == "rolled_back"

    def test_unexpected_delta_is_manual_review_without_rollback(self, post):
        # The position moved by +2 but we ordered 7 — unattributable. Never
        # auto-rollback on an outcome we cannot explain.
        post.side_effect = [
            v2_resp(7, 7),            # NO leg
            TimeoutError("timeout"),  # YES leg raises
        ]
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(
            None,
            ("TICK-A", 0),
            ("TICK-A", 2),     # +2, but spec.x is 7
        )
        result = _execute_one(client, make_spec(x=7))
        assert result.status == "manual_review"
        assert "delta=2" in result.error
        # No third (rollback) order was submitted
        assert post.call_count == 2


class TestLedgerLagOnAmbiguousLegs:
    """DR-63/DR-64: a position delta of ZERO is not on its own a confirmed
    non-fill.

    A transport error — urllib3.ProtocolError / ConnectionError /
    ReadTimeoutError, the classes _http._TRANSIENT_NETWORK_ERRORS lists as
    observed live — can be raised milliseconds AFTER the exchange processed and
    FILLED the order, and Kalshi's positions ledger is read-after-write lagged.
    A single post-failure read therefore returns the PRE-fill value, and the
    bot concluded "no fill" on a leg that had filled:

      * YES leg (DR-63): it submitted the reduce-only unwind of a NO leg that
        was in truth hedging a real YES fill — selling the hedge, leaving a
        full-size naked YES position open, and reporting "rolled_back", which
        means flat.
      * NO leg (DR-64): it returned "failed" ("nothing to unwind") with a
        full-size UNHEDGED NO position open. "failed" is not in the set
        main._run_prod maps to EXIT_TRADES_NEED_ATTENTION, so the run exited 0
        and the Excel row read as a pair that never traded.

    Each ambiguous branch re-reads its own ticker after each pause of
    config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS (1, 2 and 4 s), stopping at
    the first reading that moved or failed, and judges the last reading, or
    the latest unchanged re-read when the last one failed or was not a finite
    number (trader._unclear_leg_reading) — the schedule and stopping rule
    _confirm_v2_no_mapping uses (DR-21), through the same loop
    (trader._reread_position with trader._position_unsettled). It does NOT
    touch the absolute-vs-delta rule, which settles which QUANTITY is
    evidence, not how many times it is read.

    The NO-leg re-reads must be SINGLE-SHOT: they sit in the unhedged window
    (the YES leg has not been submitted), where api_call_with_retry's ~62s of
    backoff is the worse outcome. The YES-leg re-reads are the ordinary
    retried read, matching the first read beside them.
    """

    @pytest.fixture(autouse=True)
    def _use_v2(self, v2_mapping_confirmed):
        """The NO-mapping backstop already latched, so it cannot consume these
        cases' position scripts."""

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    @pytest.fixture
    def slept(self, monkeypatch):
        """Record (and skip) the ledger-lag pauses."""
        recorded: list[float] = []
        monkeypatch.setattr(trader.time, "sleep", lambda s: recorded.append(s))
        return recorded

    @pytest.fixture
    def readers(self, monkeypatch):
        """Record which reader each position lookup went through.

        Both readers hit the same client method, so a call count alone cannot
        tell them apart; this wraps the module-level names _execute_one
        resolves at call time and delegates to the real implementations, so
        retry policy is unchanged and only the routing is observed.
        """
        seen: list[tuple[str, str]] = []
        real_once = trader._position_count_once
        real_retried = trader._position_count

        def once(client, ticker):
            seen.append(("once", ticker))
            return real_once(client, ticker)

        def retried(client, ticker):
            seen.append(("retried", ticker))
            return real_retried(client, ticker)

        monkeypatch.setattr(trader, "_position_count_once", once)
        monkeypatch.setattr(trader, "_position_count", retried)
        return seen

    def test_yes_leg_lagging_ledger_is_not_rolled_back(self, post, slept):
        # DR-63: the YES POST reached the exchange and FILLED, then the client
        # saw a transport error. The ledger lags on the first read and catches
        # up on the second, so the pair is complete and the hedge must stay.
        post.side_effect = [v2_resp(5), ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None,              # before_no baseline
            None,              # before_yes baseline
            ("TICK-A", 0),     # after_yes — ledger has not caught up yet
            ("TICK-A", 5),     # lag re-read — the fill is visible: delta +5
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status != "rolled_back"
        assert result.status == "executed"
        # Exactly the two leg submissions — NO unwind of a live hedge
        assert post.call_count == 2
        # The first re-read moved, so it settled the leg after one pause
        assert slept == FIRST_PAUSE
        assert client.get_positions_without_preload_content.call_count == 4

    def test_yes_leg_genuinely_unfilled_still_rolls_back(self, post, slept):
        # Control: the ledger really is unmoved on EVERY reading, so the NO
        # leg is rolled back after the last pause.
        post.side_effect = [v2_resp(5), ConnectionError("Connection broken"),
                            v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-A", 0), ("TICK-A", 0), ("TICK-A", 0), ("TICK-A", 0),
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "rolled_back"
        # NO leg, YES leg, then the unwind
        assert post.call_count == 3
        assert slept == PAUSES

    def test_yes_leg_reread_uses_the_retried_reader(self, post, slept, readers):
        # The hedge is already in place here and the first read beside it is
        # retried, so a transient 429 on the re-read must not escalate a
        # recoverable ambiguity into manual_review.
        post.side_effect = [v2_resp(5), ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-A", 0), ("TICK-A", 5),
        ))
        assert _execute_one(client, make_spec(x=5)).status == "executed"
        assert readers == [
            ("retried", "TICK-B"),   # before_no baseline
            ("retried", "TICK-A"),   # before_yes baseline
            ("retried", "TICK-A"),   # after_yes
            ("retried", "TICK-A"),   # the lag re-read
        ]

    def test_yes_leg_failed_reread_is_manual_review_not_a_rollback(
        self, post, slept
    ):
        # An unreadable re-read is the existing unattributable case: no unwind
        # is submitted, because the YES leg may really have filled.
        post.side_effect = [v2_resp(5), ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-A", 0), RuntimeError("positions endpoint down"),
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "manual_review"
        assert post.call_count == 2

    def test_no_leg_lagging_ledger_is_unwound_not_reported_failed(
        self, post, slept
    ):
        # DR-64: the NO POST reached the exchange and FILLED, then the client
        # saw a transport error. The ledger lags on the first read; the re-read
        # shows our -5, so the now-unhedged leg is unwound instead of being
        # abandoned under a clean "failed".
        post.side_effect = [ConnectionError("Connection broken"), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None,              # before_no baseline
            None,              # before_yes baseline
            ("TICK-B", 0),     # after_no — ledger has not caught up yet
            ("TICK-B", -5),    # lag re-read — our NO buy is visible
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status != "failed"
        assert result.status == "rolled_back"
        # The NO leg's (raising) submission, then the unwind — the YES leg is
        # never sent, exactly as on the pre-existing delta=-count path
        assert post.call_count == 2
        assert slept == FIRST_PAUSE

    def test_no_leg_genuinely_unfilled_still_fails(self, post, slept):
        # Control: unmoved on EVERY reading, so "failed" after the last pause,
        # and nothing is submitted after the raising leg.
        post.side_effect = [ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", 0), ("TICK-B", 0), ("TICK-B", 0), ("TICK-B", 0),
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "failed"
        assert "NO leg error" in result.error
        assert post.call_count == 1
        assert slept == PAUSES

    def test_no_leg_reread_uses_the_single_shot_reader(self, post, slept, readers):
        # Load-bearing: this read sits in the unhedged window — the YES leg has
        # not been submitted, so if the NO leg filled the account is one-sided
        # while we wait, and api_call_with_retry can hold one call for ~62s.
        post.side_effect = [ConnectionError("Connection broken"), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", 0), ("TICK-B", -5),
        ))
        assert _execute_one(client, make_spec(x=5)).status == "rolled_back"
        assert readers == [
            ("retried", "TICK-B"),   # before_no baseline
            ("retried", "TICK-A"),   # before_yes baseline
            ("retried", "TICK-B"),   # after_no (unchanged, still retried)
            ("once", "TICK-B"),      # the lag re-read — SINGLE-SHOT
        ]
        # And specifically: the re-read did not go through the retried reader
        assert ("retried", "TICK-B") not in readers[3:]

    def test_no_leg_reread_carries_no_backoff(self, post, slept):
        # Behavioural counterpart to the routing assertion above: a 429 on the
        # re-read costs exactly ONE request and no sleeps from the retry
        # wrapper, rather than up to six with ~62s of backoff between them.
        #
        # trader.time, _http.time and time are the same module object, so the
        # `slept` fixture records BOTH the ledger-lag pauses and anything
        # api_call_with_retry would sleep — the assertion below is that the
        # pauses are the only ones.
        post.side_effect = [ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", 0), _StatusError(429),
        ))
        result = _execute_one(client, make_spec(x=5))
        # Unreadable re-read -> unknown delta -> manual_review, no order sent,
        # and no further re-read after the failed one
        assert result.status == "manual_review"
        assert "delta=None" in result.error
        assert post.call_count == 1
        assert client.get_positions_without_preload_content.call_count == 4
        assert slept == FIRST_PAUSE

    def test_a_moved_ledger_is_judged_without_a_re_read(self, post, slept):
        # The re-read is triggered only by a ZERO delta or a reading that is
        # not a finite number: a first read that already answers the
        # question must not pay the pause.
        post.side_effect = [ConnectionError("Connection broken"), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", -5),
        ))
        assert _execute_one(client, make_spec(x=5)).status == "rolled_back"
        assert slept == []
        assert client.get_positions_without_preload_content.call_count == 3

    @pytest.mark.parametrize("leg", ["NO", "YES"])
    def test_a_leg_whose_reply_timed_out_is_judged_by_its_position(
        self, post, slept, readers, leg,
    ):
        # SW-02: every request has a time limit, so an order whose reply
        # stalls raises urllib3's ReadTimeoutError after its one send. The
        # order may have filled: the leg's position change decides, and the
        # order is never sent again.
        timed_out = ReadTimeoutError(None, V2_ORDER_PATH, "Read timed out.")
        if leg == "NO":
            # The NO leg had filled: it is unwound, and the YES leg never sent
            post.side_effect = [timed_out, v2_resp(5)]
            held = ("TICK-B", -5)
            expected = "rolled_back"
        else:
            # The YES leg had filled: the pair is complete, and nothing is unwound
            post.side_effect = [v2_resp(5), timed_out]
            held = ("TICK-A", 5)
            expected = "executed"
        client = MagicMock(get_positions_without_preload_content=positions_seq(None, None, held))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == expected
        bodies = [c.kwargs["body"] for c in post.call_args_list]
        # Each leg's order went out once; the NO leg's second POST is its unwind
        assert len(bodies) == 2
        assert len({b["client_order_id"] for b in bodies}) == 2
        assert [b.get("reduce_only", False) for b in bodies] == [False, leg == "NO"]
        assert readers == [
            ("retried", "TICK-B"),                              # before_no baseline
            ("retried", "TICK-A"),                              # before_yes baseline
            ("retried", "TICK-B" if leg == "NO" else "TICK-A"),  # the leg's position after
        ]
        assert slept == []


# Readings the positions listing can send that parse to a number that is not
# finite: float() reads "nan", "inf" and "-inf", which positions_resp writes
# for these values
class TestUnclearLegsReReadOnTheLiveSchedule:
    """SW-12: a buy leg whose reply was unclear is judged by its position
    change, and while that reads unchanged or not as a finite number it is
    read again after each pause of config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS
    (1, 2 and 4 s), stopping at the first reading that moved, the schedule the
    V2 NO-mapping check waits on. A ledger that lags longer than one pause
    would read a filled leg as unfilled: on the YES leg the hedge would be
    sold and the filled YES left naked, on the NO leg the pair would end
    "failed" with the filled NO open.

    The NO leg's re-reads are single-shot and the YES leg's retried. A failed
    read ends the re-reads. When the re-reads end on a failed read or on one
    that is not a finite number, the latest re-read that was a finite number
    decides as the last one would have, if it read unchanged
    (trader._unclear_leg_reading), and the pair's error text says so. So a
    leg is called unfilled only on an unchanged reading taken at least one
    pause (1 s) after the order, the evidence a single re-read after 1 s
    acted on; it can act where that one re-read could not, when the 1 s
    reading was not a finite number and a later one read unchanged, and a
    move the order cannot explain, seen only on a later re-read, goes to
    manual review. When no re-read was a finite number the outcome is
    unknown, manual review on both legs. make_spec's NO leg is on TICK-B and
    its YES leg on TICK-A, both flat before the pair; the mapping is already
    confirmed, so its own check reads nothing here.
    """

    @staticmethod
    def _fallback_lines(caplog) -> list[str]:
        """The WARNING lines naming the earlier re-read a leg was judged on."""
        return [r.getMessage() for r in caplog.records
                if r.levelno == logging.WARNING and "so it is judged on the re-read" in r.getMessage()]

    @pytest.fixture(autouse=True)
    def _use_v2(self, v2_mapping_confirmed):
        """The NO-mapping check already latched, so it reads nothing here."""

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    @pytest.fixture
    def slept(self, monkeypatch):
        """Record (and skip) every pause."""
        recorded: list[float] = []
        monkeypatch.setattr(trader.time, "sleep", lambda s: recorded.append(s))
        return recorded

    # The note a pair judged on an earlier re-read carries in its error text
    FAILED_NOTE = "; judged on the re-read 1s after the first reading (the last re-read failed)"
    NAN_NOTE = ("; judged on the re-read 3s after the first reading (the last re-read"
                " was not a finite number: nan)")

    @pytest.fixture
    def readers(self, monkeypatch):
        """Record which reader each position read went through."""
        seen: list[tuple[str, str]] = []
        real_once, real_retried = trader._position_count_once, trader._position_count

        def once(client, ticker):
            seen.append(("once", ticker))
            return real_once(client, ticker)

        def retried(client, ticker):
            seen.append(("retried", ticker))
            return real_retried(client, ticker)

        monkeypatch.setattr(trader, "_position_count_once", once)
        monkeypatch.setattr(trader, "_position_count", retried)
        return seen

    @staticmethod
    def _unwinds(post) -> list[dict]:
        """The bodies of the reduce-only unwind orders that were sent."""
        return [c.kwargs["body"] for c in post.call_args_list
                if c.kwargs["body"].get("reduce_only")]

    # The NO leg: its reply was unclear, and the YES leg is not sent yet

    def test_no_leg_that_shows_on_the_second_re_read_is_unwound(self, post, slept, readers):
        # Unchanged after the order and after 1 s, filled after 2 s more: the
        # filled NO leg is unwound, and no third pause is waited
        post.side_effect = [ConnectionError("Connection broken"), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", 0), ("TICK-B", 0), ("TICK-B", -5),
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "rolled_back"
        assert [(b["ticker"], b["count"]) for b in self._unwinds(post)] == [("TICK-B", "5.00")]
        assert slept == PAUSES[:2]
        # Both re-reads single-shot: the NO leg may be open and unhedged
        assert readers[2:] == [("retried", "TICK-B"), ("once", "TICK-B"), ("once", "TICK-B")]

    def test_no_leg_unchanged_after_every_pause_is_failed(self, post, slept, readers):
        post.side_effect = [ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, *[("TICK-B", 0)] * (1 + len(PAUSES)),
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "failed"
        assert post.call_count == 1
        assert slept == PAUSES
        assert readers[2:] == [("retried", "TICK-B")] + [("once", "TICK-B")] * len(PAUSES)

    def test_no_leg_not_numbers_then_a_moved_reading_decides(self, post, slept):
        nan = float("nan")
        post.side_effect = [ConnectionError("Connection broken"), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", nan), ("TICK-B", nan), ("TICK-B", -5),
        ))
        assert _execute_one(client, make_spec(x=5)).status == "rolled_back"
        assert slept == PAUSES[:2]

    def test_no_leg_unchanged_then_a_failed_re_read_is_judged_on_the_earlier_one(
        self, post, slept, caplog,
    ):
        # Unchanged after the order and after 1 s, then a failed read: the
        # re-reads stop, and the unchanged re-read after 1 s decides, as the
        # one re-read did before. "failed", nothing more sent
        post.side_effect = [ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", 0), ("TICK-B", 0), RuntimeError("positions endpoint down"),
        ))
        with caplog.at_level(logging.WARNING):
            result = _execute_one(client, make_spec(x=5))
        assert result.status == "failed"
        assert result.error.startswith("NO leg error")
        assert result.error.endswith(self.FAILED_NOTE)
        assert post.call_count == 1
        assert slept == PAUSES[:2]
        assert client.get_positions_without_preload_content.call_count == 5
        assert self._fallback_lines(caplog) == [
            "NO leg (NO on Market B) raised for 'test pair': the last re-read failed,"
            " so it is judged on the re-read after the 1s pause, 1s after the first"
            " reading, which read 0.0"]

    def test_no_leg_unchanged_then_a_last_reading_not_a_number_is_judged_on_the_one_before(
        self, post, slept, caplog,
    ):
        nan = float("nan")
        post.side_effect = [ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, *[("TICK-B", 0)] * len(PAUSES), ("TICK-B", nan),
        ))
        with caplog.at_level(logging.WARNING):
            result = _execute_one(client, make_spec(x=5))
        assert result.status == "failed"
        assert result.error.endswith(self.NAN_NOTE)
        assert post.call_count == 1
        assert slept == PAUSES
        assert self._fallback_lines(caplog) == [
            "NO leg (NO on Market B) raised for 'test pair': the last re-read was not a"
            " finite number: nan, so it is judged on the re-read after the 2s pause, 3s"
            " after the first reading, which read 0.0"]

    def test_no_leg_with_no_finite_re_read_is_manual_review(self, post, slept, caplog):
        # Unchanged after the order, then never a finite number again: the
        # first reading never stands in for a re-read, so the outcome is
        # unknown, and a person checks it
        nan = float("nan")
        post.side_effect = [ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", 0), *[("TICK-B", nan)] * len(PAUSES),
        ))
        with caplog.at_level(logging.WARNING):
            result = _execute_one(client, make_spec(x=5))
        assert result.status == "manual_review"
        assert result.error.startswith("NO leg ambiguous, delta=None:")
        assert post.call_count == 1
        assert slept == PAUSES
        assert self._fallback_lines(caplog) == []

    # The YES leg: its reply was unclear after the NO leg filled

    def test_yes_leg_that_shows_on_the_second_re_read_is_executed(self, post, slept, readers):
        # Unchanged after the order and after 1 s, filled after 2 s more: the
        # pair is complete, and the NO leg, its hedge, is not sold
        post.side_effect = [v2_resp(5), ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-A", 0), ("TICK-A", 0), ("TICK-A", 5),
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "executed"
        assert self._unwinds(post) == []
        assert slept == PAUSES[:2]
        # Retried re-reads, like the read beside them
        assert readers[2:] == [("retried", "TICK-A")] * 3

    def test_yes_leg_unchanged_after_every_pause_is_rolled_back(self, post, slept, readers):
        post.side_effect = [v2_resp(5), ConnectionError("Connection broken"), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, *[("TICK-A", 0)] * (1 + len(PAUSES)),
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "rolled_back"
        assert [(b["ticker"], b["count"]) for b in self._unwinds(post)] == [("TICK-B", "5.00")]
        assert slept == PAUSES
        assert readers[2:] == [("retried", "TICK-A")] * (1 + len(PAUSES))

    def test_yes_leg_not_numbers_then_a_moved_reading_decides(self, post, slept):
        nan = float("nan")
        post.side_effect = [v2_resp(5), ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-A", nan), ("TICK-A", nan), ("TICK-A", 5),
        ))
        assert _execute_one(client, make_spec(x=5)).status == "executed"
        assert self._unwinds(post) == []
        assert slept == PAUSES[:2]

    def test_yes_leg_unchanged_then_a_failed_re_read_is_judged_on_the_earlier_one(
        self, post, slept, monkeypatch, caplog,
    ):
        # The retried reader gives up on the second re-read (its backoff
        # skipped here): the re-reads stop, and the unchanged re-read after
        # 1 s decides, as the one re-read did before. The NO leg is unwound
        # rather than left unhedged for a person
        monkeypatch.setattr(trader, "api_call_with_retry",
                            lambda fn, *a, **k: fn(*a, **k))
        post.side_effect = [v2_resp(5), ConnectionError("Connection broken"), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-A", 0), ("TICK-A", 0), RuntimeError("positions endpoint down"),
        ))
        with caplog.at_level(logging.WARNING):
            result = _execute_one(client, make_spec(x=5))
        assert result.status == "rolled_back"
        assert result.error.endswith(self.FAILED_NOTE)
        assert [(b["ticker"], b["count"]) for b in self._unwinds(post)] == [("TICK-B", "5.00")]
        assert slept == PAUSES[:2]
        assert client.get_positions_without_preload_content.call_count == 5
        assert self._fallback_lines(caplog) == [
            "YES leg (YES on Market A) raised for 'test pair': the last re-read failed,"
            " so it is judged on the re-read after the 1s pause, 1s after the first"
            " reading, which read 0.0"]

    def test_yes_leg_unchanged_then_a_last_reading_not_a_number_is_judged_on_the_one_before(
        self, post, slept, caplog,
    ):
        nan = float("nan")
        post.side_effect = [v2_resp(5), ConnectionError("Connection broken"), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, *[("TICK-A", 0)] * len(PAUSES), ("TICK-A", nan),
        ))
        with caplog.at_level(logging.WARNING):
            result = _execute_one(client, make_spec(x=5))
        assert result.status == "rolled_back"
        assert result.error.endswith(self.NAN_NOTE)
        assert [(b["ticker"], b["count"]) for b in self._unwinds(post)] == [("TICK-B", "5.00")]
        assert slept == PAUSES
        assert self._fallback_lines(caplog) == [
            "YES leg (YES on Market A) raised for 'test pair': the last re-read was not a"
            " finite number: nan, so it is judged on the re-read after the 2s pause, 3s"
            " after the first reading, which read 0.0"]

    def test_yes_leg_with_no_finite_re_read_is_manual_review(self, post, slept, caplog):
        nan = float("nan")
        post.side_effect = [v2_resp(5), ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-A", 0), *[("TICK-A", nan)] * len(PAUSES),
        ))
        with caplog.at_level(logging.WARNING):
            result = _execute_one(client, make_spec(x=5))
        assert result.status == "manual_review"
        assert result.error.startswith("YES leg ambiguous, delta=None:")
        assert self._unwinds(post) == []
        assert slept == PAUSES
        assert self._fallback_lines(caplog) == []

    @pytest.mark.parametrize("leg", ["NO", "YES"])
    def test_a_failed_first_re_read_is_manual_review(self, post, slept, monkeypatch, leg):
        # No re-read came back at all, so nothing stands in for one: the
        # outcome is unknown on either leg, and nothing more is sent
        monkeypatch.setattr(trader, "api_call_with_retry",
                            lambda fn, *a, **k: fn(*a, **k))
        down = RuntimeError("positions endpoint down")
        if leg == "NO":
            post.side_effect = [ConnectionError("Connection broken")]
            reads = (("TICK-B", 0), down)
        else:
            post.side_effect = [v2_resp(5), ConnectionError("Connection broken")]
            reads = (("TICK-A", 0), down)
        client = MagicMock(get_positions_without_preload_content=positions_seq(None, None, *reads))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "manual_review"
        assert result.error.startswith(f"{leg} leg ambiguous, delta=None:")
        assert self._unwinds(post) == []
        assert slept == FIRST_PAUSE

    def test_the_latest_finite_re_read_never_counts_the_first_reading(self):
        # (the pause before it, all the pauses since the first reading, the reading)
        nan = float("nan")
        assert trader._Rereads(last=None, taken=()).latest_finite() is None
        assert trader._Rereads(last=nan, taken=((1.0, nan), (2.0, nan))).latest_finite() is None
        assert trader._Rereads(
            last=None, taken=((1.0, 0.0), (2.0, nan), (4.0, None)),
        ).latest_finite() == (1.0, 1.0, 0.0)
        assert trader._Rereads(
            last=nan, taken=((1.0, 0.0), (2.0, -10.0), (4.0, nan)),
        ).latest_finite() == (2.0, 3.0, -10.0)

    def test_only_an_unchanged_re_read_stands_in_for_the_last(self, caplog):
        # The loop stops at the first reading that moved, so it never hands
        # over a moved re-read followed by more; were one handed over, the
        # moved re-read is not used, and the outcome stays unknown
        nan = float("nan")
        moved_then_nan = trader._Rereads(last=nan, taken=((1.0, 0.0), (2.0, -5.0), (4.0, nan)))
        with caplog.at_level(logging.WARNING):
            reading, note = trader._unclear_leg_reading(moved_then_nan, 0.0, "leg")
        assert math.isnan(reading)
        assert note == ""
        assert self._fallback_lines(caplog) == []
        # With the starting position unknown nothing reads as unchanged
        failed = trader._Rereads(last=None, taken=((1.0, 0.0), (2.0, None)))
        assert trader._unclear_leg_reading(failed, None, "leg") == (None, "")
        # A finite last reading is judged as it is, with no note
        assert trader._unclear_leg_reading(
            trader._Rereads(last=-5.0, taken=((1.0, -5.0),)), 0.0, "leg") == (-5.0, "")
        # An unchanged one stands in, with a note naming when it was read
        assert trader._unclear_leg_reading(failed, 0.0, "leg") == (0.0, self.FAILED_NOTE)

    def test_each_re_read_is_logged_with_its_pause(self, post, slept, caplog):
        post.side_effect = [ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, *[("TICK-B", 0)] * (1 + len(PAUSES)),
        ))
        with caplog.at_level(logging.INFO):
            _execute_one(client, make_spec(x=5))
        lines = [r.getMessage() for r in caplog.records
                 if "the ledger reads unchanged — reading it again in" in r.getMessage()]
        assert [line.split("reading it again in ")[1].split("s ")[0] for line in lines] == [
            f"{pause:g}" for pause in PAUSES]
        assert all(line.startswith("NO leg (") and line.endswith("before calling it a non-fill")
                   for line in lines)

    def test_every_buy_leg_check_waits_through_the_one_shared_loop(self):
        # One schedule and one stopping rule: the mapping check and both
        # unclear-leg checks call the shared loop with the shared rule, and
        # none of them pauses on its own
        def calls(fn):
            tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
            names = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    func = node.func
                    names.append(func.id if isinstance(func, ast.Name)
                                 else f"{getattr(func.value, 'id', '?')}.{func.attr}"
                                 if isinstance(func, ast.Attribute) else "?")
            return names

        mapping = calls(trader._confirm_v2_no_mapping)
        assert mapping.count("_reread_position") == 1
        assert "_position_unsettled" in mapping
        # The mapping check judges its last reading only
        assert "_unclear_leg_reading" not in mapping
        # _execute_legs, the body of _execute_one that holds its two
        # unclear-leg checks; both judge through the one fallback rule
        execute = calls(trader._execute_legs)
        assert execute.count("_reread_position") == 2
        assert execute.count("_position_unsettled") == 2
        assert execute.count("_unclear_leg_reading") == 2
        for names in (mapping, execute):
            assert "time.sleep" not in names
        # The one loop pauses on the config schedule
        assert "V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS" in inspect.getsource(
            trader._reread_position)
        assert not hasattr(trader, "_V2_MAPPING_RECHECK_DELAY_SECONDS")

    @pytest.mark.parametrize("before, reading, again", [
        (0.0, 0.0, True),                  # unchanged
        (-10.0, -10.0, True),              # unchanged on a held market
        (0.0, float("nan"), True),         # not a number
        (0.0, float("inf"), True),
        (0.0, -5.0, False),                # moved
        (0.0, 5.0, False),                 # moved the wrong way: still evidence
        (0.0, None, False),                # a failed read
    ])
    def test_the_stopping_rule(self, before, reading, again):
        assert trader._position_unsettled(before, reading) is again


_NOT_A_NUMBER = [
    pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="inf"),
    pytest.param(float("-inf"), id="minus-inf"),
]


def _raw_reading_warning(ticker: str, raw: str) -> str:
    """The WARNING _read_position logs for a count that is not a finite number."""
    return (f"Kalshi's positions listing gave the position on {ticker} as {raw!r},"
            " which is not a finite number of contracts")


class TestAReadingThatIsNotANumber:
    """SW-06: a position read after an order that comes back as something
    that is not a finite number ("nan" or an infinity in the listing's
    position_fp) says nothing about whether the order filled.

    It is read again exactly as an unchanged reading is, on the same path,
    with the same pauses and the same reader, and a count read after it
    decides as usual, a mapping disproof included. One that is still not a
    finite number leaves the outcome unknown: the YES and NO legs end
    manual_review with nothing more sent, and the V2 NO-leg mapping check
    goes on unlatched. It never leads to an unwind, which after a YES leg
    that really filled would sell its hedge and leave a naked YES position
    reported rolled_back, nor to a mapping disproof, which would stop the
    run on a reading that says nothing.

    make_spec's NO leg is on TICK-B and its YES leg on TICK-A; both markets
    start flat. Unless a test asks for v2_mapping_confirmed, the mapping is
    unconfirmed, as on a process's first NO fill, so a false disproof on the
    NO leg's path would show.
    """

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    @pytest.fixture
    def slept(self, monkeypatch):
        """Record (and skip) every pause."""
        recorded: list[float] = []
        monkeypatch.setattr(trader.time, "sleep", lambda s: recorded.append(s))
        return recorded

    @staticmethod
    def _unwinds(post) -> list[dict]:
        """The bodies of the reduce-only unwind orders that were sent."""
        bodies = [c.kwargs["body"] for c in post.call_args_list]
        return [b for b in bodies if b.get("reduce_only")]

    # The YES leg (TICK-A): its reply was unclear after the NO leg filled

    @pytest.mark.parametrize("bad", _NOT_A_NUMBER)
    def test_yes_leg_not_a_number_then_unchanged_is_rolled_back(
        self, post, slept, v2_mapping_confirmed, bad,
    ):
        # The readings after the pauses are normal ones and unchanged: the
        # YES leg did not fill, so the NO leg is unwound, once, for its count
        post.side_effect = [v2_resp(5), ConnectionError("Connection broken"), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None,              # before_no baseline: flat
            None,              # before_yes baseline: flat
            ("TICK-A", bad),   # after_yes: not a number
            None, None, None,  # the re-reads after 1, 2 and 4 s: still flat
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "rolled_back"
        assert post.call_count == 3
        assert [(b["ticker"], b["count"]) for b in self._unwinds(post)] == [("TICK-B", "5.00")]
        assert slept == PAUSES
        assert client.get_positions_without_preload_content.call_count == 6

    @pytest.mark.parametrize("bad", _NOT_A_NUMBER)
    def test_yes_leg_not_a_number_then_moved_by_its_count_is_executed(
        self, post, slept, v2_mapping_confirmed, bad,
    ):
        # The reading after the pause shows the YES leg's 5 contracts: the
        # pair is complete and the NO leg, its hedge, stays
        post.side_effect = [v2_resp(5), ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-A", bad), ("TICK-A", 5),
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "executed"
        assert post.call_count == 2
        assert self._unwinds(post) == []
        assert slept == FIRST_PAUSE

    @pytest.mark.parametrize("bad", _NOT_A_NUMBER)
    def test_yes_leg_never_a_number_is_manual_review_with_no_unwind(
        self, post, slept, caplog, v2_mapping_confirmed, bad,
    ):
        # Still not a number after the last pause: whether the YES leg filled
        # is unknown, so a person checks it and no unwind is sent, since it
        # could sell the hedge of a YES leg that filled
        post.side_effect = [v2_resp(5), ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, *[("TICK-A", bad)] * (1 + len(PAUSES)),
        ))
        with caplog.at_level(logging.WARNING):
            result = _execute_one(client, make_spec(x=5))
        assert result.status == "manual_review"
        assert result.error.startswith("YES leg ambiguous, delta=None:")
        assert post.call_count == 2
        assert self._unwinds(post) == []
        assert slept == PAUSES
        assert client.get_positions_without_preload_content.call_count == 2 + 1 + len(PAUSES)
        # Each such reading is logged once, with the value Kalshi sent
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert [w for w in warnings if w.startswith("Kalshi's positions listing")] == [
            _raw_reading_warning("TICK-A", str(bad))] * (1 + len(PAUSES))

    def test_yes_leg_failed_read_is_manual_review_without_a_re_read(
        self, post, slept, v2_mapping_confirmed,
    ):
        # Only a reading that came back is read again: a failed read keeps
        # its handling, manual review at once, with no pause and no unwind
        post.side_effect = [v2_resp(5), ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, RuntimeError("positions endpoint down"),
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "manual_review"
        assert result.error.startswith("YES leg ambiguous, delta=None:")
        assert post.call_count == 2
        assert slept == []
        assert client.get_positions_without_preload_content.call_count == 3

    # The NO leg (TICK-B): its reply was unclear, and the YES leg was not sent

    @pytest.mark.parametrize("bad", _NOT_A_NUMBER)
    def test_no_leg_not_a_number_then_unchanged_is_failed(self, post, slept, bad):
        # The readings after the pauses are unchanged: the NO leg did not
        # fill, so nothing is open and nothing more is sent
        post.side_effect = [ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", bad), None, None, None,
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "failed"
        assert "NO leg error" in result.error
        assert post.call_count == 1
        assert slept == PAUSES
        assert trader._V2_NO_MAPPING_DISPROVEN is False

    @pytest.mark.parametrize("bad", _NOT_A_NUMBER)
    def test_no_leg_not_a_number_then_moved_by_minus_its_count_is_unwound(
        self, post, slept, bad,
    ):
        # The reading after the pause shows this pair's 5 NO contracts: the
        # NO leg filled and is unhedged, so it is unwound and the YES leg is
        # never sent
        post.side_effect = [ConnectionError("Connection broken"), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", bad), ("TICK-B", -5),
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "rolled_back"
        assert post.call_count == 2
        assert [(b["ticker"], b["count"]) for b in self._unwinds(post)] == [("TICK-B", "5.00")]
        assert slept == FIRST_PAUSE

    @pytest.mark.parametrize("bad", _NOT_A_NUMBER)
    def test_no_leg_never_a_number_is_manual_review_and_never_a_disproof(
        self, post, slept, caplog, bad,
    ):
        # Still not a number after the last pause: the outcome is unknown, as
        # for a failed read. A person checks it, nothing more is sent, and with
        # the mapping unconfirmed it is not taken as a disproof: a reading
        # that is not a number is no known change, so the run goes on
        post.side_effect = [ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, *[("TICK-B", bad)] * (1 + len(PAUSES)),
        ))
        with caplog.at_level(logging.WARNING):
            result = _execute_one(client, make_spec(x=5))
        assert result.status == "manual_review"
        assert result.error.startswith("NO leg ambiguous, delta=None:")
        assert "treated as disproven" not in result.error
        assert post.call_count == 1
        assert slept == PAUSES
        assert trader._V2_NO_MAPPING_DISPROVEN is False
        assert trader._V2_NO_MAPPING_CONFIRMED is False
        criticals = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        assert len(criticals) == 1
        assert "could NOT be attributed (position delta=None" in criticals[0]
        assert "treated as disproven" not in criticals[0]

    @pytest.mark.parametrize("bad", _NOT_A_NUMBER)
    def test_no_leg_not_a_number_then_a_wrong_way_move_is_a_disproof(self, post, slept, bad):
        # The reading after the pause is a count, and it moved the wrong way
        # (+5, as an ask that opened YES would): with the mapping
        # unconfirmed that is a disproof, as it is without the reading that
        # was not a number before it, and the rest of the run is stopped
        post.side_effect = [ConnectionError("Connection broken")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", bad), ("TICK-B", 5),
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "manual_review"
        assert result.error.startswith("NO leg ambiguous, delta=5.0:")
        assert result.error.endswith(
            "; V2 NO-leg mapping treated as disproven, rest of run stopped")
        assert post.call_count == 1
        assert trader._V2_NO_MAPPING_DISPROVEN is True
        assert slept == FIRST_PAUSE

    @pytest.mark.parametrize("leg", ["NO", "YES"])
    def test_the_re_read_uses_the_reader_its_path_already_uses(
        self, post, slept, monkeypatch, v2_mapping_confirmed, leg,
    ):
        # The NO leg's re-read is single-shot, since a NO position may be
        # open and unhedged while it waits; the YES leg's is retried like the
        # read beside it
        seen: list[tuple[str, str]] = []
        real_once, real_retried = trader._position_count_once, trader._position_count

        def once(client, ticker):
            seen.append(("once", ticker))
            return real_once(client, ticker)

        def retried(client, ticker):
            seen.append(("retried", ticker))
            return real_retried(client, ticker)

        monkeypatch.setattr(trader, "_position_count_once", once)
        monkeypatch.setattr(trader, "_position_count", retried)
        nan = float("nan")
        if leg == "NO":
            post.side_effect = [ConnectionError("Connection broken"), v2_resp(5)]
            reads = (("TICK-B", nan), ("TICK-B", -5))
            expected = ("rolled_back", [("retried", "TICK-B"), ("once", "TICK-B")])
        else:
            post.side_effect = [v2_resp(5), ConnectionError("Connection broken")]
            reads = (("TICK-A", nan), ("TICK-A", 5))
            expected = ("executed", [("retried", "TICK-A"), ("retried", "TICK-A")])
        client = MagicMock(get_positions_without_preload_content=positions_seq(None, None, *reads))
        assert _execute_one(client, make_spec(x=5)).status == expected[0]
        # The two starting reads, then the read after the order and its re-read
        assert seen == [("retried", "TICK-B"), ("retried", "TICK-A"), *expected[1]]

    # The V2 NO-leg mapping check, on the process's first NO fill

    @pytest.mark.parametrize("bad", _NOT_A_NUMBER)
    def test_mapping_check_not_a_number_then_the_right_change_confirms(self, post, slept, bad):
        # The re-read after the first pause shows the NO buy's -5: the
        # mapping is confirmed and the pair completes
        post.side_effect = [v2_resp(5), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", bad), ("TICK-B", -5),
        ))
        assert _execute_one(client, make_spec(x=5)).status == "executed"
        assert trader._V2_NO_MAPPING_CONFIRMED is True
        assert trader._V2_NO_MAPPING_DISPROVEN is False
        assert slept == [config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS[0]]
        assert post.call_count == 2

    @pytest.mark.parametrize("bad", _NOT_A_NUMBER)
    def test_mapping_check_never_a_number_goes_on_unlatched(
        self, post, slept, caplog, monkeypatch, bad,
    ):
        # Not a number on the first reading and on every re-read: the change
        # is unknown, as for a failed read. The pair goes on to its YES leg,
        # nothing is latched, the NO leg is recorded for a later disproof,
        # and no CRITICAL is logged
        noted = MagicMock(wraps=trader._note_unchecked_no_leg)
        monkeypatch.setattr(trader, "_note_unchecked_no_leg", noted)
        pauses = config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS
        post.side_effect = [v2_resp(5), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, *[("TICK-B", bad)] * (1 + len(pauses)),
        ))
        with caplog.at_level(logging.INFO):
            result = _execute_one(client, make_spec(x=5))
        assert result.status == "executed"
        assert post.call_count == 2
        assert trader._V2_NO_MAPPING_CONFIRMED is False
        assert trader._V2_NO_MAPPING_DISPROVEN is False
        noted.assert_called_once_with("TICK-B", 0.0)
        assert trader._V2_UNCHECKED_NO_LEGS == ["TICK-B"]
        assert not [r for r in caplog.records if r.levelno == logging.CRITICAL]
        assert slept == list(pauses)
        assert client.get_positions_without_preload_content.call_count == 2 + 1 + len(pauses)
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert ("V2 NO-leg position on TICK-B did not read as a finite number on the last"
                " re-read — proceeding unlatched; the NO-leg fill itself was confirmed by the"
                " order response, and the check re-arms on the next V2 NO fill"
                ) in warnings

    def test_mapping_check_unchanged_then_not_a_number_is_never_a_disproof(self, post, slept):
        # Unchanged readings, then a last re-read that is not a number: the
        # last reading decides and says nothing, so the change is unknown,
        # never the disproof that a zero on every re-read would be
        pauses = config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS
        post.side_effect = [v2_resp(5), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, *[("TICK-B", 0)] * len(pauses), ("TICK-B", float("nan")),
        ))
        assert _execute_one(client, make_spec(x=5)).status == "executed"
        assert trader._V2_NO_MAPPING_DISPROVEN is False
        assert trader._V2_NO_MAPPING_CONFIRMED is False
        assert trader._V2_UNCHECKED_NO_LEGS == ["TICK-B"]
        assert slept == list(pauses)

    @pytest.mark.parametrize("bad", _NOT_A_NUMBER)
    def test_mapping_check_not_a_number_then_an_unchanged_last_re_read_disproves(
        self, post, slept, caplog, bad,
    ):
        # Readings that are not a number, then an unchanged count on the last
        # re-read: the last re-read decides, and a count still unmoved after
        # every pause contradicts the reported fill, as a zero on every
        # re-read does. The mapping is disproven: the YES leg is not sent,
        # nothing is unwound and the rest of the run is stopped
        pauses = config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS
        post.side_effect = [v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, *[("TICK-B", bad)] * len(pauses), None,
        ))
        with caplog.at_level(logging.CRITICAL):
            result = _execute_one(client, make_spec(x=5))
        assert result.status == "manual_review"
        assert result.error.startswith("V2 NO-leg mapping disproven: position delta 0.0 ")
        assert post.call_count == 1
        assert trader._V2_NO_MAPPING_DISPROVEN is True
        assert trader._V2_NO_MAPPING_CONFIRMED is False
        assert trader._V2_UNCHECKED_NO_LEGS == []
        assert slept == list(pauses)
        assert client.get_positions_without_preload_content.call_count == 2 + 1 + len(pauses)
        criticals = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        assert len(criticals) == 1
        assert "V2 NO-LEG MAPPING DISPROVEN on TICK-B" in criticals[0]

    # The helpers

    @pytest.mark.parametrize("bad", _NOT_A_NUMBER)
    def test_fill_delta_is_unknown_for_a_reading_that_is_not_a_number(self, bad):
        # No caller is ever handed a NaN or an infinity to compare
        assert trader._fill_delta(bad, 5.0) is None
        assert trader._fill_delta(-5.0, bad) is None
        assert trader._fill_delta(bad, bad) is None
        assert trader._fill_delta(None, bad) is None
        assert trader._fill_delta(bad, None) is None

    def test_fill_delta_is_the_change_between_two_counts(self):
        assert trader._fill_delta(-10.0, -15.0) == -5.0
        assert trader._fill_delta(0.0, 0.0) == 0.0
        assert trader._fill_delta(3.0, 8.0) == 5.0
        assert trader._fill_delta(None, 3.0) is None
        assert trader._fill_delta(3.0, None) is None

    @pytest.mark.parametrize("reading, expected", [
        pytest.param(None, False, id="failed-read"),
        pytest.param(0.0, False, id="flat"),
        pytest.param(-30.0, False, id="held-no"),
        pytest.param(float("nan"), True, id="nan"),
        pytest.param(float("inf"), True, id="inf"),
        pytest.param(float("-inf"), True, id="minus-inf"),
    ])
    def test_read_but_not_a_number_is_only_a_reading_that_came_back(self, reading, expected):
        # A failed read (None) is not this case: each check keeps its own
        # handling of one
        assert trader._read_but_not_a_number(reading) is expected

    @pytest.mark.parametrize("raw", ["NaN", "nan", "inf", "-Infinity", "1e999"])
    def test_the_read_logs_a_count_that_is_not_a_number_as_sent(self, caplog, raw):
        # So a person can see what Kalshi sent; the reading is returned as
        # parsed, for the caller to treat as unread
        payload = {"market_positions": [{"ticker": "TICK-B", "position_fp": raw}], "cursor": None}
        reply = SimpleNamespace(status=200, data=json.dumps(payload).encode("utf-8"))
        client = MagicMock(get_positions_without_preload_content=MagicMock(return_value=reply))
        with caplog.at_level(logging.WARNING):
            reading = trader._read_position(client, "TICK-B")
        assert not math.isfinite(reading)
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert warnings == [_raw_reading_warning("TICK-B", raw)]

    def test_the_read_logs_nothing_for_a_count(self, caplog):
        client = MagicMock(get_positions_without_preload_content=MagicMock(
            return_value=positions_resp("TICK-B", -5)))
        with caplog.at_level(logging.WARNING):
            assert trader._read_position(client, "TICK-B") == -5.0
        assert not caplog.records


class TestPositionCountRetry:
    """BS-04: the position read is a read-only GET, so it retries."""

    def test_retries_429_then_succeeds(self):
        # A transient rate-limit on the position lookup must not read as
        # "state unknown" — that would escalate an ambiguous order into a
        # rollback or manual_review for no reason.
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(side_effect=[
            _StatusError(429),
            positions_resp("TICK-A", position=-4),
        ])
        with patch.object(_http.time, "sleep"):
            assert _position_count(client, "TICK-A") == -4
        assert client.get_positions_without_preload_content.call_count == 2

    def test_non_retryable_failure_returns_none(self):
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(
            side_effect=RuntimeError("boom")
        )
        with patch.object(_http.time, "sleep") as sleep:
            assert _position_count(client, "TICK-A") is None
        sleep.assert_not_called()
        assert client.get_positions_without_preload_content.call_count == 1

    def test_missing_ticker_is_confirmed_zero(self):
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(
            return_value=positions_resp()
        )
        assert _position_count(client, "TICK-A") == 0


class TestCentsToCenticents:
    """The transfer endpoint's `amount` is CENTICENTS (1/100 of a cent) — the
    codebase's third money unit. The conversion must exist exactly once, named,
    so no call site ever inlines a bare factor."""

    def test_cents_convert_to_centicents(self):
        # $1.14 = 114 cents = 11,400 centicents
        assert _cents_to_centicents(114) == 11_400

    def test_zero_is_zero(self):
        assert _cents_to_centicents(0) == 0


class TestPlanTransfers:
    """Pure planner: deficits filled greedily from the largest remaining
    surplus, deterministically ordered, partial when surplus runs out."""

    def test_no_deficit_plans_nothing(self):
        assert _plan_transfers({0: 500, 1: 200}, {0: 1000, 1: 1000}) == []

    def test_single_deficit_from_single_surplus(self):
        # Shard 0 is 400 short; shard 1 has 900 spare.
        assert _plan_transfers({0: 500, 1: 100}, {0: 100, 1: 1000}) == [(1, 0, 400)]

    def test_deficit_drawn_from_largest_surplus_first(self):
        # Surpluses: shard 1 = 300, shard 2 = 900. The 500 deficit must come
        # entirely out of shard 2 (one transfer beats two — each POST is a
        # non-idempotent money movement).
        plan = _plan_transfers({0: 500}, {0: 0, 1: 300, 2: 900})
        assert plan == [(2, 0, 500)]

    def test_multiple_sources_for_one_deficit(self):
        # 1000 needed, no single surplus covers it: 600 then 400, largest first.
        plan = _plan_transfers({0: 1000}, {0: 0, 1: 400, 2: 600})
        assert plan == [(2, 0, 600), (1, 0, 400)]

    def test_insufficient_total_surplus_plans_what_is_coverable(self):
        # Only 250 exists to move against a 1000 deficit — the planner moves it
        # anyway and leaves the shard short; the caller detects that from the
        # post-transfer balances and drops only the affected trades.
        plan = _plan_transfers({0: 1000}, {0: 0, 1: 250})
        assert plan == [(1, 0, 250)]
        assert sum(cents for _, _, cents in plan) == 250

    def test_multiple_deficits_processed_in_shard_order(self):
        plan = _plan_transfers({1: 400, 2: 300}, {1: 0, 2: 0, 5: 1000})
        assert plan == [(5, 1, 400), (5, 2, 300)]

    def test_plan_is_deterministic(self):
        required = {0: 900, 3: 500}
        available = {0: 100, 1: 700, 2: 700, 3: 0, 4: 400}
        first = _plan_transfers(required, available)
        assert all(_plan_transfers(required, available) == first for _ in range(5))

    def test_missing_shard_in_available_counts_as_zero(self):
        assert _plan_transfers({7: 300}, {0: 1000}) == [(0, 7, 300)]


class TestRequiredCentsByShard:
    def test_same_shard_legs_sum_onto_one_shard(self):
        spec = make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00)
        assert _required_cents_by_shard([spec]) == {0: 1500}

    def test_cross_shard_spec_splits_requirement_across_both_shards(self):
        # Each leg draws collateral from its OWN market's shard.
        spec = make_spec(shard_a=0, shard_b=1, cost_a=10.00, cost_b=5.00)
        assert _required_cents_by_shard([spec]) == {0: 1000, 1: 500}

    def test_partial_cents_round_up_never_down(self):
        # Flooring would under-fund the shard and get the order rejected for
        # insufficient collateral; the ceiling costs at most a spare cent.
        spec = make_spec(shard_a=0, shard_b=0, cost_a=1.001, cost_b=0.0)
        assert _required_cents_by_shard([spec]) == {0: 101}

    def test_float_noise_does_not_inflate_by_a_cent(self):
        # 0.07 * 100 == 7.000000000000001 in binary floating point; the round()
        # before the ceiling must keep this at 7 cents, not 8.
        spec = make_spec(shard_a=0, shard_b=0, cost_a=0.07, cost_b=0.0)
        assert _required_cents_by_shard([spec]) == {0: 7}

    def test_requirements_accumulate_across_specs(self):
        specs = [
            make_spec(shard_a=0, shard_b=0, cost_a=1.00, cost_b=2.00),
            make_spec(shard_a=0, shard_b=1, cost_a=3.00, cost_b=4.00),
        ]
        assert _required_cents_by_shard(specs) == {0: 600, 1: 400}

    def test_each_leg_rounds_through_the_shared_helper(self):
        # config.leg_cash_cents is the rounding strategy.select_portfolio spends
        # the cash with; every leg's cents are its value, whatever the cost
        rng = random.Random(3)
        for _ in range(2_000):
            cost_a = rng.choice([rng.uniform(0, 500), round(rng.uniform(0, 500), 2),
                                 round(rng.uniform(0, 500), 4)])
            cost_b = rng.choice([rng.uniform(0, 500), round(rng.uniform(0, 500), 2)])
            spec = make_spec(shard_a=0, shard_b=1, cost_a=cost_a, cost_b=cost_b)
            assert _required_cents_by_shard([spec]) == {
                0: config.leg_cash_cents(cost_a), 1: config.leg_cash_cents(cost_b)}
            assert config.leg_cash_cents(cost_a) == math.ceil(round(cost_a * 100, 6))


class TestUnfundedShardsAndPartitioning:
    """The two pure helpers that decide which trades survive a funding
    shortfall. A shard we could not observe holds nothing, and a spec dies if
    EITHER leg's shard is short."""

    def test_covered_requirement_leaves_nothing_unfunded(self):
        assert _unfunded_shards({0: 500, 1: 200}, {0: 500, 1: 999}) == set()

    def test_missing_shard_in_available_is_unfunded(self):
        # Absence is never read as "surely it's fine" — it is zero.
        assert _unfunded_shards({3: 1}, {0: 10_000}) == {3}

    def test_transfers_active_defaults_true_when_statuses_unavailable(self):
        # None = sandbox / pre-sharding shape: nothing to gate on.
        assert _transfers_active(None, 0) is True

    def test_transfers_inactive_flag_is_respected(self):
        statuses = {0: shard_status(True), 1: shard_status(False)}
        assert _transfers_active(statuses, 0) is True
        assert _transfers_active(statuses, 1) is False

    def test_drifted_false_transfers_flag_refuses_the_transfer(self):
        # scanner.fetch_shard_statuses normalises a re-typed "false" (and any
        # value it cannot read) to a real False before it ever reaches here;
        # this pins that the money gate then refuses to move, where the old
        # bool("false") would have returned True and POSTed the transfer.
        statuses = {0: shard_status(False)}
        assert _transfers_active(statuses, 0) is False

    def test_shard_absent_from_statuses_is_treated_as_inactive(self):
        # Refusing a shard the exchange never advertised costs at most a
        # dropped trade; attempting it moves money into an unmodelled state.
        assert _transfers_active({0: shard_status(True)}, 9) is False

    def test_partition_drops_a_spec_if_either_leg_shard_is_short(self):
        both_ok = make_spec(shard_a=0, shard_b=0, title="both ok")
        leg_b_bad = make_spec(shard_a=0, shard_b=1, title="leg b bad")
        leg_a_bad = make_spec(shard_a=1, shard_b=0, title="leg a bad")
        kept, dropped = _partition_by_funding([both_ok, leg_b_bad, leg_a_bad], {1})
        assert kept == [both_ok]
        assert dropped == [leg_b_bad, leg_a_bad]

    def test_partition_with_no_unfunded_shards_keeps_everything(self):
        specs = [make_spec(shard_a=0, shard_b=1), make_spec(shard_a=2, shard_b=2)]
        kept, dropped = _partition_by_funding(specs, set())
        assert kept == specs
        assert dropped == []


class TestExecuteTransfer:
    """One POST, verbatim body, centicent amount, never retried."""

    def test_body_and_path_are_exact(self, monkeypatch):
        post = MagicMock(return_value=transfer_resp("tr_1"))
        monkeypatch.setattr(trader, "signed_request_json", post)
        client = MagicMock()
        assert _execute_transfer(client, 1, 0, 1400) == "tr_1"
        args, kwargs = post.call_args
        assert args[0] is client
        assert args[1] == "POST"
        assert args[2] == TRANSFER_PATH
        assert kwargs["body"] == {
            "source": "event_contract",
            "destination": "event_contract",
            # 1400 cents == 140,000 CENTICENTS — not 1400, not 14.00
            "amount": 140_000,
            "source_exchange_shard": 1,
            "destination_exchange_shard": 0,
        }

    def test_missing_transfer_id_returns_none(self, monkeypatch):
        # "Accepted but id-less" is in-flight, not failed — the caller must not
        # read None as "nothing moved".
        monkeypatch.setattr(trader, "signed_request_json", MagicMock(return_value={}))
        assert _execute_transfer(MagicMock(), 0, 1, 100) is None

    def test_api_exception_propagates_unretried(self, monkeypatch):
        post = MagicMock(side_effect=ApiException(status=500))
        monkeypatch.setattr(trader, "signed_request_json", post)
        with pytest.raises(ApiException):
            _execute_transfer(MagicMock(), 0, 1, 100)
        assert post.call_count == 1


class TestAwaitTransferSettlement:
    """Acceptance is not settlement: the poll re-reads the shard-aware balance
    until every requirement is covered or the bounded deadline passes."""

    @pytest.fixture(autouse=True)
    def _fast_poll(self, monkeypatch):
        """Compress the poll so the async-settlement contract is exercised for
        real (a real monotonic deadline, a real sleep) without the suite paying
        the production 30s bound."""
        monkeypatch.setattr(trader, "TRANSFER_POLL_INTERVAL_SECONDS", 0.001)
        monkeypatch.setattr(trader, "TRANSFER_SETTLE_TIMEOUT_SECONDS", 0.05)

    def test_returns_as_soon_as_every_shard_is_covered(self, monkeypatch):
        reader = MagicMock(side_effect=[{0: 100}, {0: 1500}])
        monkeypatch.setattr(trader, "read_shard_balances", reader)
        assert _await_transfer_settlement(MagicMock(), {0: 1500}) == {0: 1500}
        assert reader.call_count == 2

    def test_timeout_returns_the_last_observed_balances(self, monkeypatch):
        monkeypatch.setattr(trader, "TRANSFER_SETTLE_TIMEOUT_SECONDS", 0)
        reader = MagicMock(return_value={0: 100})
        monkeypatch.setattr(trader, "read_shard_balances", reader)
        assert _await_transfer_settlement(MagicMock(), {0: 1500}) == {0: 100}
        assert reader.call_count == 1

    def test_failed_balance_read_warns_and_observes_nothing(self, monkeypatch, caplog):
        # A read that raises must never be read as success — an unverifiable
        # balance is precisely what this function exists to refuse.
        monkeypatch.setattr(trader, "TRANSFER_SETTLE_TIMEOUT_SECONDS", 0)
        monkeypatch.setattr(
            trader, "read_shard_balances", MagicMock(side_effect=RuntimeError("boom"))
        )
        with caplog.at_level(logging.WARNING, logger="root"):
            assert _await_transfer_settlement(MagicMock(), {0: 1500}) == {}
        assert any("Balance re-read failed" in r.getMessage() for r in caplog.records)


class TestEnsureShardCollateral:
    """Collateral must be on the shard an order settles against before that
    order is submitted. Every failure mode degrades to dropping the affected
    trades — never to submitting them underfunded, and never to a retry."""

    def _patch_io(self, monkeypatch, *, transfer=None, balances=None, settle_timeout=0.05):
        """Patch trader's two outbound calls and return the mocks.

        `transfer` is the signed_request_json stand-in (return_value or
        side_effect already configured); `balances` is read_shard_balances's. The
        settle poll is compressed to milliseconds so the async-settlement
        contract is exercised for real (a real deadline, a real sleep) without
        the suite paying the production 30s bound.
        """
        post = MagicMock(return_value=transfer_resp()) if transfer is None else transfer
        va = MagicMock(return_value={}) if balances is None else balances
        monkeypatch.setattr(trader, "signed_request_json", post)
        monkeypatch.setattr(trader, "read_shard_balances", va)
        monkeypatch.setattr(trader, "TRANSFER_POLL_INTERVAL_SECONDS", 0.001)
        monkeypatch.setattr(trader, "TRANSFER_SETTLE_TIMEOUT_SECONDS", settle_timeout)
        return post, va

    def test_zero_deficit_is_a_no_op(self, monkeypatch):
        # The universal case today: everything is on shard 0 and shard 0 is
        # funded. No transfer, and no balance re-poll either.
        post, va = self._patch_io(monkeypatch)
        portfolio = [make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00)]
        result = ensure_shard_collateral(MagicMock(), portfolio, {0: 100_000}, None)
        assert result == portfolio
        post.assert_not_called()
        va.assert_not_called()

    def test_empty_portfolio_short_circuits(self, monkeypatch):
        post, va = self._patch_io(monkeypatch)
        assert ensure_shard_collateral(MagicMock(), [], {0: 100_000}, None) == []
        post.assert_not_called()
        va.assert_not_called()

    def test_dry_run_plans_but_never_posts(self, monkeypatch, caplog):
        post, va = self._patch_io(monkeypatch)
        portfolio = [make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00)]
        with caplog.at_level(logging.INFO, logger="root"):
            result = ensure_shard_collateral(
                MagicMock(), portfolio, {0: 100, 1: 100_000}, None, dry_run=True
            )
        assert result == portfolio
        post.assert_not_called()
        va.assert_not_called()
        assert any("DRY RUN" in r.getMessage() for r in caplog.records)

    def test_dry_run_with_no_surplus_says_so_and_keeps_the_portfolio(
        self, monkeypatch, caplog
    ):
        post, va = self._patch_io(monkeypatch)
        portfolio = [make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00)]
        with caplog.at_level(logging.INFO, logger="root"):
            result = ensure_shard_collateral(
                MagicMock(), portfolio, {0: 100}, None, dry_run=True
            )
        assert result == portfolio
        post.assert_not_called()
        assert any("no surplus" in r.getMessage() for r in caplog.records)

    def test_funded_deficit_posts_exact_body_and_returns_full_portfolio(self, monkeypatch):
        # Shard 0 needs 1500c but holds 100c; shard 1 has the rest.
        post, va = self._patch_io(
            monkeypatch,
            # Insufficient on the first re-read, sufficient on the second —
            # acceptance is not settlement, so the poll must keep looking.
            balances=MagicMock(side_effect=[{0: 100, 1: 100_000}, {0: 1500, 1: 98_600}]),
        )
        portfolio = [make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00)]
        result = ensure_shard_collateral(
            MagicMock(), portfolio, {0: 100, 1: 100_000}, None
        )
        assert result == portfolio
        assert post.call_count == 1
        args, kwargs = post.call_args
        assert args[1] == "POST"
        assert args[2] == TRANSFER_PATH
        assert kwargs["body"] == {
            "source": "event_contract",
            "destination": "event_contract",
            # 1400 cents == 140,000 CENTICENTS — not 1400, not 14.00
            "amount": 140_000,
            "source_exchange_shard": 1,
            "destination_exchange_shard": 0,
        }
        assert va.call_count == 2

    def test_settle_timeout_drops_only_unfunded_shard_specs(self, monkeypatch, caplog):
        # Transfer accepted but never lands: money is in flight, so the run
        # must shout and drop ONLY the trades that were waiting on it.
        post, va = self._patch_io(
            monkeypatch,
            transfer=MagicMock(return_value=transfer_resp("tr_stuck")),
            balances=MagicMock(return_value={0: 100, 1: 100_000}),
            # Deadline already elapsed: one re-read, then give up.
            settle_timeout=0,
        )
        needy = make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00,
                          title="needy pair")
        funded = make_spec(shard_a=1, shard_b=1, cost_a=1.00, cost_b=1.00,
                           title="funded pair")
        with caplog.at_level(logging.INFO, logger="root"):
            result = ensure_shard_collateral(
                MagicMock(), [needy, funded], {0: 100, 1: 100_000}, None
            )
        assert result == [funded]
        criticals = [r for r in caplog.records if r.levelno == logging.CRITICAL]
        assert criticals, "an unsettled transfer must be logged at CRITICAL"
        blob = " ".join(r.getMessage() for r in criticals)
        assert "tr_stuck" in blob
        assert "IN FLIGHT" in blob

    def test_inactive_transfers_block_the_post_and_drop_affected_specs(
        self, monkeypatch, caplog
    ):
        # Shard 0 (the destination) is not accepting intra-exchange transfers.
        post, va = self._patch_io(monkeypatch)
        statuses = {0: shard_status(False), 1: shard_status(True)}
        needy = make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00,
                          title="needy pair")
        funded = make_spec(shard_a=1, shard_b=1, cost_a=1.00, cost_b=1.00,
                           title="funded pair")
        with caplog.at_level(logging.INFO, logger="root"):
            result = ensure_shard_collateral(
                MagicMock(), [needy, funded], {0: 100, 1: 100_000}, statuses
            )
        assert result == [funded]
        post.assert_not_called()
        # Nothing was sent, so there is nothing to wait for either.
        va.assert_not_called()
        warnings = " ".join(
            r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
        )
        assert "manually" in warnings

    def test_inactive_source_shard_also_blocks_the_post(self, monkeypatch):
        # Same gate from the other end: the SOURCE shard can't send.
        post, va = self._patch_io(monkeypatch)
        statuses = {0: shard_status(True), 1: shard_status(False)}
        portfolio = [make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00)]
        result = ensure_shard_collateral(
            MagicMock(), portfolio, {0: 100, 1: 100_000}, statuses
        )
        assert result == []
        post.assert_not_called()

    def test_none_statuses_still_attempts_the_transfer(self, monkeypatch):
        # No per-shard breakdown (sandbox / pre-sharding shape) means there is
        # nothing to gate on — attempt it and let the POST fail loudly if the
        # endpoint is unsupported.
        post, va = self._patch_io(
            monkeypatch, balances=MagicMock(return_value={0: 1500, 1: 98_600})
        )
        portfolio = [make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00)]
        result = ensure_shard_collateral(
            MagicMock(), portfolio, {0: 100, 1: 100_000}, None
        )
        assert result == portfolio
        assert post.call_count == 1

    def test_failed_post_drops_affected_specs_and_keeps_the_rest(self, monkeypatch, caplog):
        post, va = self._patch_io(
            monkeypatch, transfer=MagicMock(side_effect=RuntimeError("boom"))
        )
        needy = make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00,
                          title="needy pair")
        funded = make_spec(shard_a=1, shard_b=1, cost_a=1.00, cost_b=1.00,
                           title="funded pair")
        with caplog.at_level(logging.INFO, logger="root"):
            result = ensure_shard_collateral(
                MagicMock(), [needy, funded], {0: 100, 1: 100_000}, None
            )
        assert result == [funded]
        errors = " ".join(
            r.getMessage() for r in caplog.records if r.levelno == logging.ERROR
        )
        assert "FAILED" in errors
        # Nothing was accepted, so no settle poll is owed.
        va.assert_not_called()

    def test_failed_post_is_never_retried(self, monkeypatch):
        # A retried transfer moves the money TWICE — the endpoint is not
        # idempotent. Exactly one attempt, no matter what it raises.
        post, _ = self._patch_io(
            monkeypatch, transfer=MagicMock(side_effect=TimeoutError("timeout"))
        )
        portfolio = [make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00)]
        ensure_shard_collateral(MagicMock(), portfolio, {0: 100, 1: 100_000}, None)
        assert post.call_count == 1

    def test_transfer_path_bypasses_the_retry_wrapper_entirely(self):
        # Checked per function: order and transfer POSTs never go through the
        # retry wrapper, while the read-only position lookup does
        for fn in (trader._submit_order_v2, trader._submit_sale_v2, trader._execute_transfer):
            assert not _calls_retry_wrapper(fn), (
                f"{fn.__name__} must not be wrapped in retry/backoff — "
                "a retried submission can double-fill and a retried transfer "
                "moves the money twice"
            )
        # The asymmetry is deliberate and is itself pinned: the read-only
        # position lookup DOES retry (see TestPositionCountRetry).
        assert _calls_retry_wrapper(trader._position_count)

    def test_order_submission_call_sites_bypass_the_retry_wrapper(self):
        # Neither caller of _submit_order_v2 (_execute_one for the two buy
        # legs, _send_unwind for each unwind) nor _rollback_no_leg, which
        # sends at most two unwinds, retries it, and nothing on the sale path
        # retries _submit_sale_v2
        for fn in (trader._execute_one, trader._rollback_no_leg, trader._send_unwind,
                   trader._sell_leg,
                   trader._sell_lone, trader._sell_pair, trader._sell_one, trader._sell_plan,
                   trader.sell_positions):
            assert not _calls_retry_wrapper(fn), (
                f"{fn.__name__} must not wrap an order submission in "
                "retry/backoff — a retried order POST can fill twice"
            )

    def test_cross_shard_spec_funds_both_legs_shards(self, monkeypatch):
        # Legs on different shards: BOTH must be covered or the pair is a
        # half-fill risk, so a shortfall on either one drops the whole spec.
        post, va = self._patch_io(
            monkeypatch, balances=MagicMock(return_value={0: 100, 1: 100_000})
        )
        spec = make_spec(shard_a=0, shard_b=1, cost_a=10.00, cost_b=5.00)
        result = ensure_shard_collateral(
            MagicMock(), [spec], {0: 100, 1: 100_000}, None
        )
        # Shard 0 needs 1000c and only ever holds 100c → the pair is dropped
        # even though shard 1's leg is amply funded.
        assert result == []

    def test_no_surplus_anywhere_drops_without_posting(self, monkeypatch):
        # An empty plan here means "nothing movable", NOT "nothing needed" —
        # the specs must still be dropped rather than sailing through.
        post, va = self._patch_io(monkeypatch)
        portfolio = [make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00)]
        assert ensure_shard_collateral(MagicMock(), portfolio, {0: 100}, None) == []
        post.assert_not_called()
        va.assert_not_called()


class TestV2PriceMath:
    def test_ceil_to_tick_on_grid_unchanged(self):
        # A price already on the grid must not be nudged up a tick — that would
        # widen the cap by one extra tick on every single order.
        assert _ceil_to_tick(Decimal("0.35"), Decimal("0.01")) == Decimal("0.35")
        assert _ceil_to_tick(Decimal("0.501"), Decimal("0.001")) == Decimal("0.501")

    def test_ceil_to_tick_off_grid_rounds_up(self):
        # Ceiling, never nearest/floor: a cap below the scanned price could
        # never fill at the price we scanned.
        assert _ceil_to_tick(Decimal("0.3512"), Decimal("0.01")) == Decimal("0.36")
        assert _ceil_to_tick(Decimal("0.50051"), Decimal("0.001")) == Decimal("0.501")

    def test_buy_yes_limit_adds_n_ticks_above_ceiled_price(self):
        market = make_market()  # unknown structure -> $0.01 fallback grid
        price = _v2_limit_price("buy_yes", 0.35, market)
        assert price == Decimal("0.35") + BUY_SLIPPAGE_TICKS * Decimal("0.01")

    def test_buy_no_limit_is_complement_of_capped_no_price(self):
        # Buying NO is an ASK on the single YES book at 1 - (capped NO price).
        market = make_market()
        price = _v2_limit_price("buy_no", 0.40, market)
        assert price == Decimal("1") - (Decimal("0.40") + BUY_SLIPPAGE_TICKS * Decimal("0.01"))
        assert price == Decimal("0.59")

    def test_linear_cent_cap_is_one_cent_above_the_scanned_price(self):
        # On a 1c grid the cap is the price rounded up to the cent plus
        # BUY_SLIPPAGE_TICKS cents
        market = make_market("linear_cent")
        price = _v2_limit_price("buy_yes", 0.35, market)
        cap_cents = math.ceil(round(0.35 * 100, 6)) + BUY_SLIPPAGE_TICKS
        for count in (1, 5, 17):
            assert price * count * 100 == count * cap_cents

    def test_v2_float_noise_does_not_loosen_the_cap(self):
        # 1.0 - 0.43 is 0.5700000000000001; the cap must still be 0.58, not
        # 0.59 (TS-03)
        market = make_market("linear_cent")
        assert _v2_limit_price("buy_yes", 1.0 - 0.43, market) == Decimal("0.58")
        # buy_no: NO price 0.30000000000000004 -> cap 0.31 -> YES-book ask 0.69
        assert _v2_limit_price("buy_no", 1.0 - 0.70, market) == Decimal("0.69")

    def test_linear_cent_cap_is_one_cent_above_every_whole_cent_ask(self):
        # For every whole-cent bid, the ask 1.0 - bid gets a cap of that ask
        # rounded up to the cent plus BUY_SLIPPAGE_TICKS cents
        market = make_market("linear_cent")
        for cents in range(2, 100):
            p = 1.0 - cents / 100          # the exact form the scanner produces
            cap = _v2_limit_price("buy_yes", p, market)
            assert cap * 100 == math.ceil(round(p * 100, 6)) + BUY_SLIPPAGE_TICKS, cents
        # Except 0.99: one cent above it is $1.00, not a tradeable level, so
        # the cap is the top of the grid
        assert _v2_limit_price("buy_yes", 1.0 - 0.01, market) == Decimal("0.99")

    def test_deci_cent_cap_moves_one_deci_cent_not_one_cent(self):
        market = make_market("deci_cent", DECI_CENT_BANDS)
        assert _v2_limit_price("buy_yes", 0.5, market) == Decimal("0.501")

    def test_centi_cent_edge_band_cap_moves_one_centi_cent(self):
        # 0.995 sits in the 0.99-1.0 step-0.0001 edge band.
        market = make_market("center_deci_edge_centi_cent", CENTER_DECI_EDGE_CENTI_BANDS)
        assert _v2_limit_price("buy_yes", 0.995, market) == Decimal("0.9951")

    def test_cross_band_cap_lands_on_valid_finer_grid(self):
        # 0.9895 is in the 0.01-0.99 step-0.001 band, so the cap steps up to
        # 0.991 — across the band edge into the finer 0.0001 edge band. The
        # grids are nested, so that is still a valid, tradeable price level.
        market = make_market("center_deci_edge_centi_cent", CENTER_DECI_EDGE_CENTI_BANDS)
        price = _v2_limit_price("buy_yes", 0.9895, market)
        assert price == Decimal("0.991")
        assert price % Decimal("0.0001") == 0

    def test_cap_clamped_inside_open_unit_interval_on_grid(self):
        # 0 and 1 are settlement values, not tradeable price levels — and the
        # clamp bounds must be valid levels of THIS market's grid: on a
        # linear-cent market the extremes are 0.99/0.01, not the finest-grid
        # 0.9999/0.0001 (which a cent-tick book would reject as off-grid).
        market = make_market("linear_cent")
        assert _v2_limit_price("buy_yes", 0.999, market) == Decimal("0.99")
        assert _v2_limit_price("buy_no", 0.999, market) == Decimal("0.01")

    def test_cap_stepping_into_coarser_band_requantizes(self):
        # Regression (found in adversarial review): scanned 0.00995 sits in the
        # $0.0001 edge band, but cap = ceil + 1 tick = 0.0101 lands in the
        # $0.001 middle band, where 0.0101 is NOT a valid level. The final
        # price must be re-quantized onto the destination band's grid
        # (ceiling: worst case a killed FoK, never a worse fill).
        market = make_market("center_deci_edge_centi_cent", CENTER_DECI_EDGE_CENTI_BANDS)
        assert _v2_limit_price("buy_yes", 0.00995, market) == Decimal("0.011")

    def test_no_leg_complement_requantized_onto_containing_band(self):
        # Same regression, NO side: 1 - 0.0101 = 0.9899 is off the $0.001 grid
        # of the middle band containing it; must snap up to 0.990 — which is
        # still fillable at the scanned NO price (0.990 <= 1 - 0.00995).
        market = make_market("center_deci_edge_centi_cent", CENTER_DECI_EDGE_CENTI_BANDS)
        assert _v2_limit_price("buy_no", 0.00995, market) == Decimal("0.990")

    def test_format_price_always_four_decimals(self):
        assert _format_price(Decimal("0.56")) == "0.5600"
        assert _format_price(Decimal("0.9951")) == "0.9951"
        assert _format_price(Decimal("0.5")) == "0.5000"

    def test_format_count_fixed_point_string(self):
        assert _format_count(10) == "10.00"
        assert _format_count(1) == "1.00"


class TestV2OrderBuilders:
    def test_no_leg_is_ask_at_one_minus_capped_no_price(self):
        body = _build_no_order_v2(_no_leg(make_spec(x=5, nB=0.40)))
        assert body["ticker"] == "TICK-B"
        assert body["side"] == "ask"
        assert body["price"] == "0.5900"

    def test_yes_leg_is_bid_at_capped_yes_price(self):
        body = _build_yes_order_v2(_yes_leg(make_spec(x=5, pA=0.35)))
        assert body["ticker"] == "TICK-A"
        assert body["side"] == "bid"
        assert body["price"] == "0.3600"

    @pytest.mark.parametrize("structure, bands, top", [
        ("linear_cent", None, "0.9900"),
        ("deci_cent", DECI_CENT_BANDS, "0.9990"),
        ("center_deci_edge_centi_cent", CENTER_DECI_EDGE_CENTI_BANDS, "0.9999"),
    ], ids=["linear-cent", "deci-cent", "centi-cent-edge"])
    @pytest.mark.parametrize("nB", [0.05, 0.23, 0.40, 0.85])
    def test_the_unwind_bids_the_top_of_its_markets_grid(self, structure, bands, top, nB):
        # The unwind buys back from every seller, whatever the price: a
        # reduce-only immediate-or-cancel YES bid at the top of the NO leg's
        # own grid, whatever the NO leg paid, for exactly the count it is
        # handed, on the NO leg's own shard
        spec = make_spec(x=139, nB=nB, structure=structure, ranges=bands, shard_b=3)
        leg = _no_leg(spec)
        for count in (139, 133, 1):
            body = _build_rollback_order_v2(leg, count)
            assert body["ticker"] == "TICK-B"
            assert body["side"] == "bid"
            assert body["price"] == top
            assert body["price"] == _format_price(_v2_top_of_grid_price(leg.market))
            assert body["reduce_only"] is True
            assert body["time_in_force"] == "immediate_or_cancel"
            assert body["exchange_index"] == 3
            assert body["count"] == _format_count(count)

    def test_top_of_grid_price_floors_to_market_grid(self):
        # Regression (found in adversarial review): a flat $0.99 bid cannot
        # cross asks resting in (0.99, 1) on sub-cent regimes. The top-of-grid
        # level — the unwind's bid, and what v2_probe's unfillable-ask step
        # submits — must be THIS market's highest level.
        assert _v2_top_of_grid_price(make_market("linear_cent")) == Decimal("0.99")
        assert _v2_top_of_grid_price(
            make_market("deci_cent", DECI_CENT_BANDS)
        ) == Decimal("0.999")
        assert _v2_top_of_grid_price(
            make_market("center_deci_edge_centi_cent", CENTER_DECI_EDGE_CENTI_BANDS)
        ) == Decimal("0.9999")

    def test_buy_legs_fill_or_kill_and_the_unwind_immediate_or_cancel(self):
        # The two buy legs fill in full or not at all. The unwind is
        # reduce_only, which the V2 endpoint accepts only with
        # immediate_or_cancel, so it closes what it can and cancels the rest.
        spec = make_spec()
        no_body = _build_no_order_v2(_no_leg(spec))
        yes_body = _build_yes_order_v2(_yes_leg(spec))
        rollback_body = _full_unwind_body(spec)
        assert no_body["time_in_force"] == "fill_or_kill"
        assert yes_body["time_in_force"] == "fill_or_kill"
        assert rollback_body["time_in_force"] == "immediate_or_cancel"
        assert rollback_body["reduce_only"] is True
        for body in (no_body, yes_body, rollback_body):
            assert body["post_only"] is False

    # Every value the V2 create-order endpoint documents for the fields it
    # requires (https://docs.kalshi.com/api-reference/orders/create-order-v2).
    # A body missing one is rejected with HTTP 400.
    _V2_REQUIRED_FIELDS = {
        "ticker", "side", "count", "price", "time_in_force", "self_trade_prevention_type",
    }
    _V2_SIDES = {"bid", "ask"}
    _V2_TIME_IN_FORCE = {"fill_or_kill", "good_till_canceled", "immediate_or_cancel"}
    _V2_SELF_TRADE_PREVENTION = {"taker_at_cross", "maker"}

    @staticmethod
    def _all_v2_bodies(spec) -> list[dict]:
        """Every V2 body the trader can send on one spec's markets: the three
        _execute_one sends, and a sale of a held YES and of a held NO."""
        return [
            _build_no_order_v2(_no_leg(spec)),
            _build_yes_order_v2(_yes_leg(spec)),
            _full_unwind_body(spec),
            trader._build_sale_order_v2(spec.pair.market_a, "yes", 5, Decimal("0.45")),
            trader._build_sale_order_v2(spec.pair.market_b, "no", 5, Decimal("0.55")),
        ]

    def test_every_v2_body_carries_the_documented_required_fields(self):
        for body in self._all_v2_bodies(TestTimeSeriesLegOrder._ts_spec()):
            assert self._V2_REQUIRED_FIELDS <= body.keys()
            assert body["side"] in self._V2_SIDES
            assert body["time_in_force"] in self._V2_TIME_IN_FORCE
            assert body["self_trade_prevention_type"] in self._V2_SELF_TRADE_PREVENTION

    def test_reduce_only_only_with_immediate_or_cancel(self):
        # The docs, verbatim: "Orders with reduce_only set to true will be
        # rejected unless time_in_force is immediate_or_cancel."
        for structure, bands in (
            ("linear_cent", None),
            ("deci_cent", DECI_CENT_BANDS),
            ("center_deci_edge_centi_cent", CENTER_DECI_EDGE_CENTI_BANDS),
        ):
            spec = TestTimeSeriesLegOrder._ts_spec(structure=structure, ranges=bands)
            for body in self._all_v2_bodies(spec):
                assert (
                    not body["reduce_only"]
                    or body["time_in_force"] == "immediate_or_cancel"
                )

    def test_self_trade_prevention_type_comes_from_config(self, monkeypatch):
        # The builders read the module binding of the config constant, so a
        # change there reaches every V2 body.
        monkeypatch.setattr(trader, "V2_SELF_TRADE_PREVENTION_TYPE", "maker")
        for body in self._all_v2_bodies(make_spec()):
            assert body["self_trade_prevention_type"] == "maker"

    def test_each_leg_carries_its_own_markets_shard(self):
        # Per-leg routing: a pair's two legs can live on different shards, so
        # each body takes exchange_index from its OWN market — and the rollback
        # routes to the NO leg's market (market B here), the shard the
        # position was opened on. Never -1 (auto-route): a wrong shard must be
        # rejected loudly by the exchange, not silently papered over.
        spec = make_spec(shard_a=2, shard_b=3)
        no_body = _build_no_order_v2(_no_leg(spec))
        yes_body = _build_yes_order_v2(_yes_leg(spec))
        rollback_body = _full_unwind_body(spec)
        assert no_body["exchange_index"] == 3
        assert yes_body["exchange_index"] == 2
        assert rollback_body["exchange_index"] == 3
        for body in (no_body, yes_body, rollback_body):
            assert body["exchange_index"] != -1

    def test_an_off_default_shard_pair_is_submitted_on_each_legs_own_shard(
        self, v2_mapping_confirmed, monkeypatch
    ):
        # A leg off DEFAULT_EXCHANGE_INDEX (the NO leg, on market B) is traded
        # normally, each order on its own market's shard
        post = MagicMock(side_effect=[v2_resp(5), v2_resp(5)])
        monkeypatch.setattr(trader, "signed_request_json", post)
        client = flat_positions_client()
        result = _execute_one(client, make_spec(shard_b=1))
        assert result.status == "executed"
        assert post.call_count == 2
        assert post.call_args_list[0].kwargs["body"]["exchange_index"] == 1
        assert post.call_args_list[1].kwargs["body"]["exchange_index"] == DEFAULT_EXCHANGE_INDEX

    def test_default_shard_spec_carries_the_default_exchange_index(self):
        # The universal case today: everything is on DEFAULT_EXCHANGE_INDEX.
        spec = make_spec()
        for body in (
            _build_no_order_v2(_no_leg(spec)), _build_yes_order_v2(_yes_leg(spec)), _full_unwind_body(spec),
        ):
            assert body["exchange_index"] == DEFAULT_EXCHANGE_INDEX

    def test_client_order_ids_are_unique_uuids(self):
        spec = make_spec()
        ids = [
            _build_no_order_v2(_no_leg(spec))["client_order_id"],
            _build_yes_order_v2(_yes_leg(spec))["client_order_id"],
            _full_unwind_body(spec)["client_order_id"],
            _build_no_order_v2(_no_leg(spec))["client_order_id"],
        ]
        assert len(set(ids)) == len(ids)
        for cid in ids:
            uuid.UUID(cid)  # raises if not a valid UUID string

    def test_counts_serialized_as_fixed_point_strings(self):
        spec = make_spec(x=7)
        assert _build_no_order_v2(_no_leg(spec))["count"] == "7.00"
        assert _build_yes_order_v2(_yes_leg(spec))["count"] == "7.00"
        assert _full_unwind_body(spec)["count"] == "7.00"

    def test_buy_legs_are_not_reduce_only(self):
        # Only the unwind closes exposure; a reduce_only buy leg would never fill.
        spec = make_spec()
        assert _build_no_order_v2(_no_leg(spec))["reduce_only"] is False
        assert _build_yes_order_v2(_yes_leg(spec))["reduce_only"] is False


class TestV2FillStatus:
    def test_full_fill_plain_int_is_executed(self):
        assert _v2_fill_status({"order": {"fill_count": 10}}, 10) == "executed"

    def test_full_fill_fp_string_is_executed(self):
        assert _v2_fill_status({"order": {"fill_count_fp": "10.00"}}, 10) == "executed"

    def test_zero_fill_is_canceled(self):
        assert _v2_fill_status({"order": {"fill_count": 0}}, 10) == "canceled"
        assert _v2_fill_status({"order": {"fill_count_fp": "0.00"}}, 10) == "canceled"

    def test_partial_fill_raises_for_ambiguous_path(self):
        # A partial fill is neither a clean fill nor a clean kill, so it raises.
        # On a buy leg (fill-or-kill) that routes _execute_one into the
        # position lookup; on the immediate-or-cancel unwind, _rollback_no_leg
        # reports it as rollback_failed.
        with pytest.raises(ValueError):
            _v2_fill_status({"order": {"fill_count": 4}}, 10)

    def test_missing_fill_count_raises(self):
        with pytest.raises(ValueError):
            _v2_fill_status({"order": {"order_id": "ord-1"}}, 10)

    def test_wrapped_order_key_unwrapped(self):
        # The inner order object wins over any same-named top-level field.
        data = {"order": {"fill_count": 10}, "fill_count": 0}
        assert _v2_fill_status(data, 10) == "executed"

    def test_flat_response_accepted(self):
        assert _v2_fill_status({"fill_count": 10}, 10) == "executed"


def _recorded_buy_reply(fill: str, remaining: str) -> dict:
    """
    A V2 order reply shaped like the live buy-leg reply, with dummy ids:
    flat, with fill_count and remaining_count as strings, and no status or
    fill_count_fp (the reply v2_probe printed for a fill-or-kill NO buy on
    2026-09-28; see the Fill classification note in
    docs/claude/known-gotchas/orders-and-v2.md).
    """
    return {"average_fee_paid": "0.0100", "average_fill_price": "0.4100",
            "client_order_id": "cid-1", "fill_count": fill, "order_id": "ord-1",
            "remaining_count": remaining, "ts_ms": 1_700_000_000_000}


class TestABuyLegReplyThatContradictsItself:
    """SW-07: a buy leg's reply is checked with the same two checks the
    unwind's reader applies: its two count fields, fill_count_fp and
    fill_count, must not disagree, and neither may be present but unreadable
    (trader._strict_fill_count); and a status, if the reply sends one, must
    fit the count, "canceled" for zero and "executed" for the whole count
    (trader._status_doubt). Kalshi's order statuses are "resting",
    "canceled" and "executed" (the pinned SDK's OrderStatus).

    What a failed check does depends on the count. Two readable count fields
    that disagree, or a field that is not a finite number, always raise. A
    zero fill raises on any doubt, so _execute_one judges the leg by its
    position change instead of unwinding the NO leg at once (a YES leg read
    as killed) or walking away from it (a NO leg read as killed); when the
    reply was honest, that costs two position reads and a pause. A full
    fill is trusted on its count, with one WARNING naming the order and the
    doubt: a raise there would unwind every filled NO leg if Kalshi's reply
    format drifted. A reply with no status, like the live ones recorded,
    reads on its count alone, and the unwind's classification is
    unchanged."""

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    @pytest.fixture
    def slept(self, monkeypatch):
        """Every pause the trader takes, recorded instead of slept."""
        pauses: list = []
        monkeypatch.setattr(trader.time, "sleep", pauses.append)
        return pauses

    @staticmethod
    def _criticals(caplog) -> list[str]:
        """Every CRITICAL line logged."""
        return [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]

    @staticmethod
    def _bodies(post) -> list[dict]:
        """The body of every order sent, in order."""
        return [call.kwargs["body"] for call in post.call_args_list]

    @pytest.mark.parametrize("fp, plain", [
        ("0.00", 5), ("5.00", 0), ("5.00", 4), ("0", "5.00"),
    ])
    @pytest.mark.parametrize("wrapped", [True, False], ids=["wrapped", "flat"])
    def test_count_fields_that_disagree_raise(self, caplog, fp, plain, wrapped):
        order = {"fill_count_fp": fp, "fill_count": plain}
        with caplog.at_level(logging.CRITICAL), pytest.raises(ValueError) as exc_info:
            _v2_fill_status({"order": order} if wrapped else order, 5)
        assert (f"given twice with two values (fill_count_fp={fp!r}, fill_count={plain!r})"
                in str(exc_info.value))
        (line,) = self._criticals(caplog)
        assert "could not be classified" in line
        assert f"fill_count_fp={fp!r}, fill_count={plain!r}" in line

    @staticmethod
    def _warnings(caplog) -> list[str]:
        """Every WARNING line logged."""
        return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]

    @pytest.mark.parametrize("order", [
        pytest.param({"fill_count_fp": "junk", "fill_count": 0}, id="fp-unreadable"),
        pytest.param({"fill_count_fp": None, "fill_count": 0}, id="fp-null"),
        pytest.param({"fill_count_fp": "NaN", "fill_count": "0.00"}, id="fp-nan"),
        pytest.param({"fill_count_fp": "Infinity", "fill_count": 0}, id="fp-infinity"),
        pytest.param({"fill_count_fp": "sNaN", "fill_count": 0}, id="fp-snan"),
        pytest.param({"fill_count_fp": "0.00", "fill_count": "x"}, id="plain-unreadable"),
        pytest.param({"fill_count_fp": "0.00", "fill_count": True}, id="plain-bool"),
        pytest.param({"fill_count_fp": "0.00", "fill_count": "-Infinity"},
                     id="plain-minus-infinity"),
        pytest.param({"fill_count_fp": "0.00", "fill_count": "sNaN"}, id="plain-snan"),
        pytest.param({"fill_count": "junk"}, id="only-field-unreadable"),
    ])
    def test_a_count_field_that_cannot_be_read_beside_a_zero_raises(self, order):
        # A zero fill is a kill only when nothing in the reply doubts it
        with pytest.raises(ValueError, match="missing, unreadable or given twice"):
            _v2_fill_status({"order": order}, 5)

    @pytest.mark.parametrize("key, order", [
        pytest.param("fill_count_fp", {"fill_count_fp": "junk", "fill_count": 5},
                     id="fp-unreadable"),
        pytest.param("fill_count_fp", {"fill_count_fp": None, "fill_count": 5}, id="fp-null"),
        pytest.param("fill_count_fp", {"fill_count_fp": [], "fill_count": "5.00"},
                     id="fp-list"),
        pytest.param("fill_count", {"fill_count_fp": "5.00", "fill_count": "x"},
                     id="plain-unreadable"),
        pytest.param("fill_count", {"fill_count_fp": "5.00", "fill_count": True},
                     id="plain-bool"),
        pytest.param("fill_count", {"fill_count_fp": "5.00", "fill_count": {}}, id="plain-dict"),
    ])
    def test_a_count_field_that_cannot_be_parsed_beside_a_full_count_is_executed(
        self, caplog, key, order,
    ):
        # A full fill is trusted on its readable count, with one WARNING that
        # names the field it could not read
        with caplog.at_level(logging.WARNING):
            assert _v2_fill_status({"order": order}, 5) == "executed"
        (warning,) = self._warnings(caplog)
        assert "taken as a full fill on its readable fill count" in warning
        assert f"its {key} ({order[key]!r}) cannot be read as a count" in warning
        assert "missing, unreadable or given twice" not in warning
        assert "this reply was not checked against the account's position" in warning
        assert self._criticals(caplog) == []

    @pytest.mark.parametrize("order", [
        pytest.param({"fill_count_fp": raw, "fill_count": "5.00"}, id=f"fp-{raw}")
        for raw in ("NaN", "nan", "Infinity", "-Infinity", "inf", "sNaN")
    ] + [
        pytest.param({"fill_count_fp": "5.00", "fill_count": raw}, id=f"plain-{raw}")
        for raw in ("NaN", "Infinity", "-inf", "sNaN")
    ])
    def test_a_count_field_that_is_not_a_finite_number_beside_a_full_count_raises(
        self, caplog, order,
    ):
        # No real count reads as NaN or an infinity, so such a field counts
        # like a second count that disagrees: the position change decides
        with caplog.at_level(logging.WARNING), pytest.raises(
            ValueError, match="missing, unreadable or given twice",
        ):
            _v2_fill_status({"order": order}, 5)
        assert self._warnings(caplog) == []
        assert len(self._criticals(caplog)) == 1

    @pytest.mark.parametrize("status", [
        "resting", "executed", "pending", "open",
        # Not Kalshi's spelling, which is "canceled"
        "cancelled", "Canceled", "", None,
    ])
    @pytest.mark.parametrize("zero", [0, "0.00"])
    def test_a_zero_fill_with_another_status_raises(self, caplog, status, zero):
        reply = {"order": {"fill_count": zero, "status": status}}
        with caplog.at_level(logging.CRITICAL), pytest.raises(ValueError) as exc_info:
            _v2_fill_status(reply, 5)
        assert f"its status {status!r} is not 'canceled' for a fill of {zero} of 5" in str(
            exc_info.value)
        assert len(self._criticals(caplog)) == 1

    @pytest.mark.parametrize("order", [
        {"fill_count": 0, "status": "canceled"},
        {"fill_count_fp": "0.00", "fill_count": "0", "status": "canceled"},
    ])
    def test_a_zero_fill_that_says_canceled_is_canceled(self, order):
        assert _v2_fill_status({"order": order}, 5) == "canceled"

    @pytest.mark.parametrize("reply", [
        pytest.param(_recorded_buy_reply("0.00", "5.00"), id="recorded-shape"),
        pytest.param(v2_resp(0), id="wrapped"),
        pytest.param({"order": {"fill_count_fp": "0.00"}}, id="fp-only"),
    ])
    def test_a_zero_fill_with_no_status_is_canceled(self, reply, caplog):
        # The live replies recorded so far carry no status: such a reply
        # reads on its count alone
        with caplog.at_level(logging.CRITICAL):
            assert _v2_fill_status(reply, 5) == "canceled"
        assert self._criticals(caplog) == []

    @pytest.mark.parametrize("reply", [
        pytest.param(_recorded_buy_reply("5.00", "0.00"), id="recorded-shape"),
        pytest.param({"order": {"fill_count_fp": "5.00", "fill_count": 5}}, id="both-agree"),
        pytest.param({"order": {"fill_count_fp": "5", "fill_count": "5.00"}},
                     id="both-agree-spelled-apart"),
        pytest.param({"order": {"fill_count_fp": "5.00", "fill_count": 5,
                                "status": "executed"}}, id="says-executed"),
    ])
    def test_a_full_fill_that_agrees_with_itself_is_executed(self, reply, caplog):
        with caplog.at_level(logging.WARNING):
            assert _v2_fill_status(reply, 5) == "executed"
        assert self._warnings(caplog) == [] and self._criticals(caplog) == []

    def test_the_recorded_buy_reply_shape_reads_as_before(self, caplog):
        # The live buy-leg reply's shape: a full count is a fill and "0.00" a
        # kill, with nothing logged above INFO
        with caplog.at_level(logging.WARNING):
            assert _v2_fill_status(_recorded_buy_reply("5.00", "0.00"), 5) == "executed"
            assert _v2_fill_status(_recorded_buy_reply("0.00", "5.00"), 5) == "canceled"
        assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []

    @pytest.mark.parametrize("status", ["filled", "Executed", None, "resting", "canceled", "ok"])
    def test_a_full_fill_with_another_status_is_executed_with_one_warning(
        self, caplog, status,
    ):
        # A full fill is trusted on its count: were Kalshi to add a status
        # to every reply, a raise here would unwind every filled NO leg. The
        # WARNING names the order it is about
        label = "ticker=TICK-B side=ask client_order_id=cid-9"
        with caplog.at_level(logging.WARNING):
            assert _v2_fill_status(
                {"order": {"fill_count": 5, "status": status}}, 5, label=label,
            ) == "executed"
        (warning,) = self._warnings(caplog)
        assert warning.startswith(f"V2 order reply for {label} taken as a full fill")
        assert f"its status {status!r} is not 'executed' for a fill of 5 of 5" in warning
        assert "this reply was not checked against the account's position" in warning
        assert self._criticals(caplog) == []

    def test_kalshi_text_in_a_reason_is_capped(self, caplog):
        # A value Kalshi sent is shown as repr() shows it, cut at
        # config.ORDER_REPLY_REPR_MAX_CHARS characters when it is longer
        cap = config.ORDER_REPLY_REPR_MAX_CHARS
        long_status = "z" * 500
        with caplog.at_level(logging.WARNING):
            _v2_fill_status({"order": {"fill_count": 5, "status": long_status}}, 5)
        (warning,) = self._warnings(caplog)
        assert f"its status {repr(long_status)[:cap]}…(truncated) is not 'executed'" in warning
        assert long_status not in warning
        long_count = "9" * 500
        _, doubt = trader._strict_fill_count({"fill_count_fp": "5", "fill_count": long_count})
        assert f"fill_count={repr(long_count)[:cap]}…(truncated))" in doubt
        # A short value is shown whole
        assert trader._status_doubt({"status": "resting"}, Decimal(0), 5) == (
            "its status 'resting' is not 'canceled' for a fill of 0 of 5")

    @pytest.mark.parametrize("reply, outcome", [
        ({"order": {"fill_count_fp": "0.00", "fill_count": 5}}, "canceled"),
        ({"order": {"fill_count": 0, "status": "resting"}}, "canceled"),
        ({"order": {"fill_count": 5, "status": "resting"}}, "executed"),
    ])
    def test_the_unwinds_classification_is_unchanged(self, reply, outcome):
        # The unwind passes part_fill_ok: this reader still classifies it on
        # the first readable count field, and the unwind's own reader then
        # refuses the same reply, so no follow-up is sized from it
        assert _v2_fill_status(reply, 5, part_fill_ok=True) == outcome
        assert trader._unwind_reply_check(outcome, 5, reply, "cid-1")[0] is None

    def test_the_buy_legs_and_the_unwind_share_each_check(self):
        # One definition of each check, called by both readers
        def called(fn):
            tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
            return {node.func.id for node in ast.walk(tree)
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}

        for fn in (trader._v2_fill_status, trader._unwind_reply_check):
            assert {"_strict_fill_count", "_status_doubt"} <= called(fn), fn.__name__

    def test_a_yes_reply_of_zero_that_says_resting_is_unwound_only_after_the_check(
        self, post, slept, v2_mapping_confirmed,
    ):
        # Not a kill: the YES leg's position is read, read again after each
        # pause while unchanged, and only then is the NO leg unwound
        post.side_effect = [v2_resp(5), {"order": {"fill_count": 0, "status": "resting"}},
                            v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, *[("TICK-A", 0)] * (1 + len(PAUSES)),
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "rolled_back"
        assert client.get_positions_without_preload_content.call_count == 2 + 1 + len(PAUSES)
        assert slept == PAUSES
        bodies = self._bodies(post)
        assert [(b["ticker"], b.get("reduce_only", False)) for b in bodies] == [
            ("TICK-B", False), ("TICK-A", False), ("TICK-B", True)]
        assert "its status 'resting' is not 'canceled' for a fill of 0 of 5" in result.error

    def test_a_yes_reply_of_zero_that_says_resting_is_executed_when_the_position_moved(
        self, post, slept, v2_mapping_confirmed,
    ):
        # The YES leg had filled: the pair is complete, and nothing is unwound
        post.side_effect = [v2_resp(5), {"order": {"fill_count": 0, "status": "resting"}}]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-A", 5),
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "executed"
        assert post.call_count == 2
        assert slept == []

    @pytest.mark.parametrize("counts", [
        pytest.param({"fill_count_fp": "0.00", "fill_count": 5}, id="fp-says-none"),
        pytest.param({"fill_count_fp": "5.00", "fill_count": 0}, id="fp-says-all"),
    ])
    def test_a_no_reply_whose_counts_disagree_is_unwound_when_the_position_moved(
        self, post, slept, v2_mapping_confirmed, counts,
    ):
        # The NO leg had filled: it is unwound, and the YES leg is never sent
        post.side_effect = [{"order": counts}, v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", -5),
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "rolled_back"
        assert [(b["ticker"], b.get("reduce_only", False)) for b in self._bodies(post)] == [
            ("TICK-B", False), ("TICK-B", True)]
        assert "given twice with two values" in result.error

    @pytest.mark.parametrize("counts", [
        pytest.param({"fill_count_fp": "0.00", "fill_count": 5}, id="fp-says-none"),
        pytest.param({"fill_count_fp": "5.00", "fill_count": 0}, id="fp-says-all"),
    ])
    def test_a_no_reply_whose_counts_disagree_fails_only_after_the_check(
        self, post, slept, v2_mapping_confirmed, counts,
    ):
        # The NO leg had not filled: "failed" only once its position read
        # unchanged after every pause, and nothing more is sent
        post.side_effect = [{"order": counts}]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, *[("TICK-B", 0)] * (1 + len(PAUSES)),
        ))
        result = _execute_one(client, make_spec(x=5))
        assert result.status == "failed"
        assert "NO leg error" in result.error
        assert client.get_positions_without_preload_content.call_count == 2 + 1 + len(PAUSES)
        assert slept == PAUSES
        assert post.call_count == 1

    def test_a_no_reply_of_a_full_fill_with_another_status_goes_on_to_the_yes_leg(
        self, post, slept, caplog,
    ):
        # The NO leg's reply says it filled, under a status the bot does not
        # know: it is taken as a fill (the first-fill mapping check then reads
        # the NO position at -5), the YES leg goes out, and nothing is unwound
        post.side_effect = [{"order": {"fill_count": 5, "status": "filled"}}, v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", -5),
        ))
        with caplog.at_level(logging.WARNING):
            result = _execute_one(client, make_spec(x=5))
        assert result.status == "executed"
        no_body, yes_body = self._bodies(post)
        assert [(b["ticker"], b.get("reduce_only", False)) for b in (no_body, yes_body)] == [
            ("TICK-B", False), ("TICK-A", False)]
        assert self._criticals(caplog) == []
        (warning,) = [w for w in self._warnings(caplog)
                      if "taken as a full fill on its readable fill count" in w]
        # It names the order the reply answers
        assert (f"for ticker=TICK-B side={no_body['side']}"
                f" client_order_id={no_body['client_order_id']} taken") in warning
        assert slept == []

    def test_a_no_reply_whose_full_count_disagrees_with_its_other_count_is_unwound(
        self, post, slept, v2_mapping_confirmed, caplog,
    ):
        # The residual this rule keeps: two readable counts that disagree
        # raise even when one is the full count, so a NO leg that had filled
        # is judged by its position and unwound. Were Kalshi's two fields to
        # disagree on every fill, every NO leg would be bought and sold back
        post.side_effect = [{"order": {"fill_count_fp": "5.00", "fill_count": 4}}, v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", -5),
        ))
        with caplog.at_level(logging.WARNING):
            result = _execute_one(client, make_spec(x=5))
        assert result.status == "rolled_back"
        assert [(b["ticker"], b.get("reduce_only", False)) for b in self._bodies(post)] == [
            ("TICK-B", False), ("TICK-B", True)]
        (critical,) = self._criticals(caplog)
        assert "could not be classified" in critical
        assert "(fill_count_fp='5.00', fill_count=4)" in critical
        # It names the order the reply answers
        assert "V2 order response for ticker=TICK-B side=" in critical


class TestIsFokKill:
    """_is_fok_kill recognises exactly one response: HTTP 409 whose JSON body
    carries the fill-or-kill kill code under ["error"]["code"]."""

    def test_the_exchanges_kill_response_is_a_kill(self):
        assert _is_fok_kill(fok_kill_error()) is True

    def test_a_bytes_body_is_read_as_utf_8(self):
        exc = ApiException(status=409, reason="Conflict", body=FOK_KILL_BODY.encode())
        assert _is_fok_kill(exc) is True

    def test_the_sdk_exception_for_a_409_response_is_a_kill(self):
        # The exception the live transport really raises: _check_and_parse
        # hands a 409 to ApiException.from_response, which raises the SDK's
        # ConflictException subclass with the decoded body.
        resp = SimpleNamespace(
            status=409, reason="Conflict", data=FOK_KILL_BODY.encode("utf-8"),
            getheaders=lambda: {"content-type": "application/json"},
        )
        with pytest.raises(ApiException) as exc_info:
            _http._check_and_parse(resp)
        assert type(exc_info.value) is not ApiException
        assert _is_fok_kill(exc_info.value) is True

    @pytest.mark.parametrize("exc", [
        ApiException(status=409, reason="Conflict", body=None),
        ApiException(status=409, reason="Conflict"),
        ApiException(
            status=409, reason="Conflict",
            body='{"error":{"code":"insufficient_balance","message":"x"}}',
        ),
        ApiException(status=400, reason="Bad Request", body=FOK_KILL_BODY),
        ApiException(status=409, reason="Conflict", body="not json"),
        ApiException(status=409, reason="Conflict", body=""),
        ApiException(status=409, reason="Conflict", body=b"\xff\xfe"),
        ApiException(status=409, reason="Conflict", body=json.dumps([FOK_KILL_BODY])),
        ApiException(
            status=409, reason="Conflict",
            body='{"error":"fill_or_kill_insufficient_resting_volume"}',
        ),
        ApiException(
            status=409, reason="Conflict",
            body='{"code":"fill_or_kill_insufficient_resting_volume"}',
        ),
        ApiException(status=409, reason="Conflict", body=123),
        ApiException(status="409", reason="Conflict", body=FOK_KILL_BODY),
        Exception(FOK_KILL_BODY),
        TimeoutError("timeout"),
    ], ids=[
        "none-body", "no-body", "another-code", "status-400", "non-json",
        "empty-body", "non-utf8-bytes", "json-list", "error-not-object",
        "code-not-under-error", "int-body", "string-status", "plain-exception",
        "timeout",
    ])
    def test_anything_else_is_not_a_kill(self, exc):
        assert _is_fok_kill(exc) is False

    def test_an_exception_that_is_not_an_api_exception_is_not_a_kill(self):
        # Carrying the kill's status and body is not enough: only the SDK's
        # ApiException comes from the exchange's HTTP response.
        exc = Exception("look-alike")
        exc.status = 409
        exc.body = FOK_KILL_BODY
        assert _is_fok_kill(exc) is False

    def test_a_subclass_with_another_status_is_not_a_kill(self):
        # The SDK's own 400 subclass carrying the kill code is still not the
        # kill: the status and the code must both match.
        from kalshi_python_sync.exceptions import BadRequestException
        exc = BadRequestException(status=400, reason="Bad Request", body=FOK_KILL_BODY)
        assert _is_fok_kill(exc) is False

    def test_the_constants_are_the_observed_response(self):
        # The wire values the exchange sent; config is the one place they live.
        assert config.V2_FOK_KILL_HTTP_STATUS == 409
        assert config.V2_FOK_KILL_ERROR_CODE == "fill_or_kill_insufficient_resting_volume"


class TestSubmitOrderV2KillResponse:
    """_submit_order_v2 returns the kill response to a fill_or_kill body as
    "canceled", single-shot, and re-raises every other error."""

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    @pytest.mark.parametrize("builder, leg", [
        (_build_no_order_v2, _no_leg), (_build_yes_order_v2, _yes_leg),
    ], ids=["no-leg", "yes-leg"])
    def test_a_killed_fill_or_kill_is_canceled(self, post, caplog, builder, leg):
        body = builder(leg(make_spec()))
        assert body["time_in_force"] == "fill_or_kill"
        post.side_effect = fok_kill_error()
        with caplog.at_level(logging.INFO):
            assert _submit_order_v2(MagicMock(), body) == "canceled"
        # One POST: the kill is an answer, never a reason to resubmit
        assert post.call_count == 1
        kill_lines = [r for r in caplog.records if "killed by the exchange" in r.getMessage()]
        assert len(kill_lines) == 1
        assert kill_lines[0].levelno == logging.INFO
        line = kill_lines[0].getMessage()
        for part in (
            "409", "fill_or_kill_insufficient_resting_volume", body["ticker"],
            body["side"], body["price"], body["count"], body["client_order_id"],
        ):
            assert part in line
        # Nothing at WARNING or above: a kill is routine
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    def test_the_same_response_to_the_unwind_raises(self, post):
        # The immediate_or_cancel unwind never gets the fill-or-kill reading:
        # an error on it stays an error, which _rollback_no_leg reports as
        # rollback_failed.
        body = _full_unwind_body(make_spec())
        assert body["time_in_force"] == "immediate_or_cancel"
        err = fok_kill_error()
        post.side_effect = err
        with pytest.raises(ApiException) as exc_info:
            _submit_order_v2(MagicMock(), body)
        assert exc_info.value is err
        assert post.call_count == 1

    @pytest.mark.parametrize("err", [
        ApiException(
            status=409, reason="Conflict",
            body='{"error":{"code":"insufficient_balance","message":"x"}}',
        ),
        ApiException(status=400, reason="Bad Request", body=FOK_KILL_BODY),
        ApiException(status=500, reason="Internal Server Error"),
    ], ids=["409-another-code", "400-kill-code", "500"])
    def test_any_other_error_raises(self, post, err):
        post.side_effect = err
        with pytest.raises(ApiException) as exc_info:
            _submit_order_v2(MagicMock(), _build_no_order_v2(_no_leg(make_spec())))
        assert exc_info.value is err
        assert post.call_count == 1


class TestV2ExecuteOne:
    """_execute_one's outcomes: every status, how many orders are sent, and
    the unwind's body."""

    @pytest.fixture(autouse=True)
    def _use_v2(self, v2_mapping_confirmed):
        """The NO-leg backstop already latched: these cases test the state
        machine, not the first-fill mapping check, and must not have their
        position mocks consumed by it."""

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    def test_v2_both_legs_filled_is_executed(self, post):
        post.side_effect = [v2_resp(5), v2_resp(5)]
        result = _execute_one(flat_positions_client(), make_spec())
        assert result.status == "executed"
        assert post.call_count == 2
        # Every submission goes to the V2 route, by POST
        for call in post.call_args_list:
            assert call.args[1:] == ("POST", V2_ORDER_PATH)

    def test_v2_no_leg_killed_is_failed_no_yes_leg_submitted(self, post):
        post.side_effect = [v2_resp(0)]
        result = _execute_one(flat_positions_client(), make_spec())
        assert result.status == "failed"
        assert post.call_count == 1

    def test_v2_yes_leg_killed_rolls_back_with_reduce_only_bid(self, post):
        post.side_effect = [v2_resp(5), v2_resp(0), v2_resp(5)]
        result = _execute_one(flat_positions_client(), make_spec())
        assert result.status == "rolled_back"
        rollback_body = post.call_args_list[2].kwargs["body"]
        assert rollback_body["ticker"] == "TICK-B"
        assert rollback_body["side"] == "bid"
        assert rollback_body["reduce_only"] is True
        # reduce_only is accepted only with immediate_or_cancel, and every V2
        # body carries the required self-trade-prevention field
        assert rollback_body["time_in_force"] == "immediate_or_cancel"
        assert rollback_body["self_trade_prevention_type"] == "taker_at_cross"
        # The top of the $0.01 grid, whatever the NO leg paid (nB=0.40 here):
        # the bid buys back from every seller, at each one's own price
        assert rollback_body["price"] == "0.9900"
        assert rollback_body["count"] == "5.00"
        # One unwind: it closed all 5
        assert post.call_count == 3

    def test_v2_unfilled_rollback_is_rollback_failed(self, post, monkeypatch):
        # Neither unwind finds anything for sale: all 5 stay open
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)
        post.side_effect = [v2_resp(5), v2_resp(0), v2_resp(0), v2_resp(0)]
        result = _execute_one(flat_positions_client(), make_spec())
        assert result.status == "rollback_failed"
        assert result.error.endswith(
            "; two unwinds closed 0 of 5 NO contracts; 5 of 5 NO contracts still open")
        assert post.call_count == 4

    def test_v2_partial_unwind_is_rollback_failed(self, post, caplog, monkeypatch):
        # The immediate-or-cancel unwind closes 3 of the 5 NO contracts and
        # cancels the rest; the one follow-up, for the other 2, closes
        # nothing. That is never reported as flat: its alert and the error
        # text name the exact counts, 3 closed and 2 still open, read from the
        # two unwinds' own replies, not the "up to" said when one is unknown.
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)
        post.side_effect = [v2_resp(5), v2_resp(0), v2_resp(3), v2_resp(0, 2)]
        with caplog.at_level(logging.CRITICAL):
            result = _execute_one(flat_positions_client(), make_spec())
        assert result.status == "rollback_failed"
        assert result.error.endswith(
            "; two unwinds closed 3 of 5 NO contracts; 2 of 5 NO contracts still open")
        assert post.call_count == 4
        assert post.call_args_list[3].kwargs["body"]["count"] == "2.00"
        orphan = [r.getMessage() for r in caplog.records
                  if r.levelno == logging.CRITICAL and "ORPHANED POSITION" in r.getMessage()]
        assert len(orphan) == 1
        assert "two unwinds closed 3 of the 5 NO contracts this pair bought on TICK-B" in orphan[0]
        assert "so 2 of them are still open" in orphan[0]
        assert "up to" not in orphan[0]

    def test_v2_no_leg_exception_with_position_is_unwound(self, post):
        post.side_effect = [TimeoutError("timeout"), v2_resp(5)]
        client = MagicMock()
        # Delta, not the absolute holding: flat baselines for both legs, then
        # -5 on TICK-B after the exception = exactly our NO buy (spec.y=5).
        # A flat return_value would make before == after, i.e. delta 0.
        client.get_positions_without_preload_content = positions_seq(
            None, None, ("TICK-B", -5),
        )
        assert _execute_one(client, make_spec()).status == "rolled_back"

    def test_v2_no_leg_exception_with_no_position_is_failed(self, post, monkeypatch):
        # The flat return_value answers the DR-64 lag re-reads too — the
        # ledger is unmoved on every reading, so this stays a confirmed
        # non-fill; the pauses are patched out so the suite does not pay the
        # real delay.
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)
        post.side_effect = TimeoutError("timeout")
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(return_value=positions_resp())
        result = _execute_one(client, make_spec())
        assert result.status == "failed"
        assert post.call_count == 1

    def test_v2_yes_leg_exception_with_position_is_executed(self, post):
        post.side_effect = [v2_resp(5), TimeoutError("timeout")]
        client = MagicMock()
        # Delta, not the absolute holding: flat baselines, then +5 on TICK-A
        # after the exception = exactly our YES buy (spec.x=5), so the pair
        # actually completed and rolling NO leg back would REVERSE the hedge.
        client.get_positions_without_preload_content = positions_seq(
            None, None, ("TICK-A", 5),
        )
        result = _execute_one(client, make_spec())
        assert result.status == "executed"
        # No rollback was submitted
        assert post.call_count == 2

    def test_v2_yes_leg_exception_with_unknown_position_is_manual_review(self, post):
        # The read failed, so the state is unknown: no rollback. The call
        # count and sleeps also check the read runs outside the except block,
        # where the TimeoutError context would make the retry wrapper retry it
        post.side_effect = [v2_resp(5), TimeoutError("timeout")]
        client = MagicMock()
        # Both starting positions read flat; the read after the YES leg
        # raised fails
        client.get_positions_without_preload_content = positions_seq(
            None, None, RuntimeError("lookup failed"),
        )
        with patch.object(_http.time, "sleep") as sleep:
            result = _execute_one(client, make_spec())
        assert result.status == "manual_review"
        assert post.call_count == 2
        # The two up-front baselines and one read after the YES leg raised
        assert client.get_positions_without_preload_content.call_count == 3
        sleep.assert_not_called()

    def test_v2_no_leg_kill_response_is_failed_at_once(self, post, monkeypatch, caplog):
        # The exchange's HTTP 409 kill of the NO leg is a confirmed non-fill:
        # the pair ends "failed" with no position read after the submission
        # and no pause, and nothing is logged at ERROR.
        slept: list = []
        monkeypatch.setattr(trader.time, "sleep", lambda s: slept.append(s))
        post.side_effect = [fok_kill_error()]
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(None, None)
        with caplog.at_level(logging.INFO):
            result = _execute_one(client, make_spec())
        assert result.status == "failed"
        assert result.error == "NO leg FoK not filled: status=canceled"
        assert post.call_count == 1
        # The two up-front baselines only
        assert client.get_positions_without_preload_content.call_count == 2
        assert slept == []
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]

    def test_v2_yes_leg_kill_response_rolls_back_at_once(self, post, monkeypatch):
        # The exchange's HTTP 409 kill of the YES leg goes straight to the
        # unwind: no position read after the submission and no pause before
        # the rollback, which is immediate_or_cancel as always.
        slept: list = []
        monkeypatch.setattr(trader.time, "sleep", lambda s: slept.append(s))
        post.side_effect = [v2_resp(5), fok_kill_error(), v2_resp(5)]
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(None, None)
        result = _execute_one(client, make_spec())
        assert result.status == "rolled_back"
        assert result.error == "YES leg FoK not filled: status=canceled"
        assert post.call_count == 3
        rollback_body = post.call_args_list[2].kwargs["body"]
        assert rollback_body["ticker"] == "TICK-B"
        assert rollback_body["reduce_only"] is True
        assert rollback_body["time_in_force"] == "immediate_or_cancel"
        assert client.get_positions_without_preload_content.call_count == 2
        assert slept == []

    def test_v2_exactly_one_post_per_leg_no_retry_on_5xx(self, post, monkeypatch):
        # A 5xx on an order submission must NEVER be retried: a second FoK
        # could fill the leg twice at a different price.
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)
        post.side_effect = ApiException(status=500, reason="server error")
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(return_value=positions_resp())
        result = _execute_one(client, make_spec())
        assert result.status == "failed"
        assert post.call_count == 1

    def test_the_sdk_create_order_endpoint_is_never_called(self, post):
        # All three orders go through signed_request_json; the SDK's
        # create-order methods are never called
        post.side_effect = [v2_resp(5), v2_resp(0), v2_resp(5)]
        client = flat_positions_client()
        assert _execute_one(client, make_spec()).status == "rolled_back"
        assert post.call_count == 3
        for call in post.call_args_list:
            assert call.args[1:] == ("POST", V2_ORDER_PATH)
        for name in ("create_order", "create_order_without_preload_content",
                     "batch_create_orders", "batch_create_orders_without_preload_content"):
            getattr(client, name).assert_not_called()


class TestPartialUnwindCount:
    """How many NO contracts a failed V2 unwind leaves open, as its alert says.

    The V2 unwind is immediate_or_cancel, so its 2xx response can report a
    fill count strictly between zero and the NO leg's count: it closed that
    many and left nothing resting. _rollback_no_leg reads that count from the
    body _submit_order_v2 attaches to its error. A whole number (or a fill of
    zero) gets one follow-up unwind for exactly the rest, after one pause
    (TestTheUnwindsOneFollowUp covers it in full); a fractional one is named
    exactly, with no follow-up. Every other failure leaves the number unknown,
    the alert says "up to" the count, and no further order is sent. The two
    buy legs keep raising on a partial fill into _execute_one's position
    check.
    """

    @pytest.fixture(autouse=True)
    def _use_v2(self, v2_mapping_confirmed):
        """NO-leg mapping already latched (see TestV2ExecuteOne)."""

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    @pytest.fixture
    def slept(self, monkeypatch):
        """Every pause _execute_one takes, recorded instead of slept."""
        pauses: list = []
        monkeypatch.setattr(trader.time, "sleep", pauses.append)
        return pauses

    @staticmethod
    def _orphan_alerts(caplog) -> list[str]:
        """The CRITICAL lines that report an orphaned NO position."""
        return [
            r.getMessage() for r in caplog.records
            if r.levelno == logging.CRITICAL and "ORPHANED POSITION" in r.getMessage()
        ]

    def _unwind(self, post, caplog, rollback_reply, spec=None, second=None):
        """Run one pair whose NO leg fills, whose YES leg is killed, and whose
        unwind answers with `rollback_reply` (a body, or an exception to
        raise), and its follow-up, when one is sent, with `second`. Returns
        the result and the client, whose position reads are scripted for the
        two up-front baselines only."""
        replies = [v2_resp(5), v2_resp(0), rollback_reply]
        post.side_effect = replies if second is None else [*replies, second]
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(None, None)
        with caplog.at_level(logging.CRITICAL):
            result = _execute_one(client, spec or make_spec())
        return result, client

    @pytest.mark.parametrize(
        "body, closed, still_open",
        [
            pytest.param({"order": {"fill_count": 1}}, 1, 4, id="int-1"),
            pytest.param({"order": {"fill_count": 4}}, 4, 1, id="int-4"),
            pytest.param({"order": {"fill_count_fp": "3.00"}}, 3, 2, id="fp-string"),
            # A flat body, not wrapped under "order"
            pytest.param({"fill_count_fp": "3.00"}, 3, 2, id="flat"),
            # Both fields, agreeing (the live reply sent fill_count as "6.00")
            pytest.param(
                {"order": {"fill_count_fp": "3.00", "fill_count": 3}}, 3, 2,
                id="fp-and-int-agree",
            ),
        ],
    )
    def test_a_whole_partial_close_sends_one_follow_up_for_the_rest(
        self, post, caplog, slept, body, closed, still_open,
    ):
        # The follow-up is for exactly the rest, read from the first reply;
        # here it finds nothing for sale, so the rest stays open and both
        # counts are named
        result, client = self._unwind(post, caplog, body, second=v2_resp(0, still_open))
        assert result.status == "rollback_failed"
        assert result.error == (
            f"YES leg FoK not filled: status=canceled; two unwinds closed {closed}"
            f" of 5 NO contracts; {still_open} of 5 NO contracts still open"
        )
        (alert,) = self._orphan_alerts(caplog)
        assert (
            f"two unwinds closed {closed} of the 5 NO contracts this pair bought on"
            f" TICK-B (the first {closed}, the second 0 of the {still_open} left), so"
            f" {still_open} of them are still open"
        ) in alert
        assert "up to" not in alert
        assert post.call_count == 4
        assert post.call_args_list[3].kwargs["body"]["count"] == _format_count(still_open)
        # No position read after the unwinds, and one pause before the second
        assert client.get_positions_without_preload_content.call_count == 2
        assert slept == [config.UNWIND_REMAINDER_PAUSE_SECONDS]

    @pytest.mark.parametrize(
        "body, closed, still_open",
        [
            # Fractional contracts are counted exactly, but a follow-up is
            # sized only from a whole number
            pytest.param({"order": {"fill_count_fp": "2.50"}}, "2.5", "2.5", id="fractional"),
            pytest.param({"order": {"fill_count_fp": "0.01"}}, "0.01", "4.99", id="one-hundredth"),
        ],
    )
    def test_a_fractional_partial_close_names_the_exact_count_still_open(
        self, post, caplog, slept, body, closed, still_open,
    ):
        result, client = self._unwind(post, caplog, body)
        assert result.status == "rollback_failed"
        # The rollback error is the one-line description: the error's type,
        # then its message
        assert result.error.startswith(
            "YES leg FoK not filled: status=canceled; rollback error: "
            "_UnclassifiableV2Response: Unclassifiable V2 order response: fill_count="
        )
        assert result.error.endswith(f"; {still_open} of 5 NO contracts still open")
        (alert,) = self._orphan_alerts(caplog)
        assert (
            f"closed {closed} of the 5 NO contracts this pair bought on TICK-B,"
            f" so {still_open} of them are still open"
        ) in alert
        assert "check the account" in alert
        assert "up to" not in alert
        # No further order, no position read after the unwind, and no pause
        assert post.call_count == 3
        assert client.get_positions_without_preload_content.call_count == 2
        assert slept == []

    def test_a_time_series_partial_close_names_market_b(self, post, caplog, slept):
        # For a time-series pair the NO leg is market_b, so both unwinds — and
        # the alert — are on TICK-B.
        result, client = self._unwind(
            post, caplog, v2_resp(2), spec=make_spec(pair_type="time_series"),
            second=v2_resp(0, 3),
        )
        assert result.status == "rollback_failed"
        assert post.call_args_list[2].kwargs["body"]["ticker"] == "TICK-B"
        assert post.call_args_list[3].kwargs["body"]["ticker"] == "TICK-B"
        (alert,) = self._orphan_alerts(caplog)
        assert "closed 2 of the 5 NO contracts this pair bought on TICK-B" in alert
        assert "so 3 of them are still open" in alert
        assert result.error.endswith("; 3 of 5 NO contracts still open")
        assert post.call_count == 4
        assert client.get_positions_without_preload_content.call_count == 2
        assert slept == [config.UNWIND_REMAINDER_PAUSE_SECONDS]

    def test_a_partial_close_after_an_ambiguous_no_leg_is_counted_too(
        self, post, caplog, slept,
    ):
        # The other way into the unwind: the NO leg's submission raised, and
        # the ledger moved by exactly -5, our NO buy. The partial unwind is
        # counted the same way: one follow-up for the other 3, and no read
        # after either.
        post.side_effect = [TimeoutError("read timed out"), v2_resp(2), v2_resp(0, 3)]
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(
            None, None, ("TICK-B", -5),
        )
        with caplog.at_level(logging.CRITICAL):
            result = _execute_one(client, make_spec())
        assert result.status == "rollback_failed"
        assert result.error.startswith("NO leg ambiguous error: TimeoutError: read timed out;")
        assert result.error.endswith("; 3 of 5 NO contracts still open")
        (alert,) = self._orphan_alerts(caplog)
        assert "closed 2 of the 5 NO contracts this pair bought on TICK-B" in alert
        assert post.call_count == 3
        assert client.get_positions_without_preload_content.call_count == 3
        assert slept == [config.UNWIND_REMAINDER_PAUSE_SECONDS]

    @pytest.mark.parametrize(
        "reply",
        [
            # 2xx objects whose fill count is unreadable or impossible: they
            # reach the count reader, which finds nothing it can use
            pytest.param({"order": {"order_id": "ord-1"}}, id="no-count"),
            pytest.param({"order": {"fill_count": 7}}, id="over-count"),
            pytest.param({"order": {"fill_count": -1}}, id="negative"),
            pytest.param({"order": {"fill_count": "three"}}, id="not-a-number"),
            pytest.param({"order": {"fill_count": True}}, id="bool"),
            pytest.param({"order": {"fill_count_fp": "NaN"}}, id="nan"),
            pytest.param({"order": {"fill_count_fp": "Infinity"}}, id="infinity"),
            pytest.param({"order": [{"fill_count": 3}]}, id="order-not-an-object"),
            # Counts the default 28-digit decimal precision would round: never
            # printed as an exact count that is wrong or a line that is huge
            pytest.param(
                {"order": {"fill_count_fp": "4.9999999999999999999999999999999"}},
                id="too-many-digits",
            ),
            pytest.param({"order": {"fill_count_fp": "1E-40"}}, id="tiny"),
            pytest.param({"order": {"fill_count_fp": "1E-999999999"}}, id="underflow"),
            # Replies that fail before the count reader: the classifier raises
            # something other than its ValueError (a signalling NaN), the body
            # is not a JSON object or not JSON at all, the exchange answered
            # with an error (the 409 kill is read as a clean non-fill only on
            # a fill_or_kill body, and the unwind is not one), or the
            # connection failed
            pytest.param({"order": {"fill_count_fp": "sNaN"}}, id="signalling-nan"),
            pytest.param([{"fill_count": 3}], id="list-body"),
            pytest.param("accepted", id="string-body"),
            pytest.param(3, id="number-body"),
            pytest.param(None, id="null-body"),
            pytest.param(JSONDecodeError("Expecting value", "", 0), id="not-json"),
            pytest.param(ApiException(status=400, reason="Bad Request"), id="http-400"),
            pytest.param(ApiException(status=500, reason="Server Error"), id="http-500"),
            pytest.param(fok_kill_error(), id="http-409-kill"),
            pytest.param(TimeoutError("read timed out"), id="timeout"),
            pytest.param(ConnectionError("connection reset"), id="connection-error"),
        ],
    )
    def test_an_unknown_count_still_says_up_to(self, post, caplog, slept, reply):
        result, client = self._unwind(post, caplog, reply)
        assert result.status == "rollback_failed"
        assert result.error.startswith(
            "YES leg FoK not filled: status=canceled; rollback error: "
        )
        assert "still open" not in result.error
        (alert,) = self._orphan_alerts(caplog)
        assert "up to 5 NO contracts on TICK-B" in alert
        assert "still open" not in alert
        assert len(alert) < 1000
        assert post.call_count == 3
        assert client.get_positions_without_preload_content.call_count == 2
        assert slept == []

    def test_a_carried_body_that_is_not_an_object_still_says_up_to(
        self, monkeypatch, caplog,
    ):
        # The reader checks the carried body's type rather than assuming it:
        # an error carrying something other than a dict leaves the count
        # unknown.
        submitted: list = []

        def submit(client, order, *, pace=None, part_fill_ok=False, reply_out=None):
            submitted.append(order)
            # The reply, handed back as _submit_order_v2 does for the unwind
            reply_out.append([{"fill_count": 3}])
            raise trader._UnclassifiableV2Response("unclassifiable", [{"fill_count": 3}])

        monkeypatch.setattr(trader, "_submit_order_v2", submit)
        with caplog.at_level(logging.CRITICAL):
            result = trader._rollback_no_leg(
                MagicMock(), make_spec(), _no_leg(make_spec()), "YES leg failed",
            )
        assert result.status == "rollback_failed"
        (alert,) = self._orphan_alerts(caplog)
        assert "up to 5 NO contracts on TICK-B" in alert
        assert len(submitted) == 1

    def test_a_count_that_cannot_be_compared_still_says_up_to(
        self, monkeypatch, caplog,
    ):
        # Reading the count never costs the orphan alert: a NO-leg count that
        # a Decimal refuses to compare with (numpy's int64 here) falls back to
        # "up to" instead of raising out of _rollback_no_leg.
        np = pytest.importorskip("numpy")
        submitted: list = []

        def submit(client, order, *, pace=None, part_fill_ok=False, reply_out=None):
            submitted.append(order)
            # The reply, handed back as _submit_order_v2 does for the unwind
            reply_out.append(v2_resp(3))
            raise trader._UnclassifiableV2Response("unclassifiable", v2_resp(3))

        monkeypatch.setattr(trader, "_submit_order_v2", submit)
        spec = make_spec()
        leg = dataclasses.replace(_no_leg(spec), count=np.int64(5))
        with caplog.at_level(logging.CRITICAL):
            result = trader._rollback_no_leg(MagicMock(), spec, leg, "YES leg failed")
        assert result.status == "rollback_failed"
        (alert,) = self._orphan_alerts(caplog)
        assert "up to 5 NO contracts on TICK-B" in alert
        assert len(submitted) == 1

    def test_a_zero_fill_names_the_full_count(self, post, caplog, slept):
        # A 2xx fill count of zero is a clean "canceled", not an unknown: the
        # unwind closed nothing, so the follow-up is for all 5. When it too
        # closes nothing, all 5 are open, and the alert says so.
        result, _ = self._unwind(
            post, caplog, {"order": {"fill_count_fp": "0.00"}},
            second={"order": {"fill_count_fp": "0.00"}},
        )
        assert result.status == "rollback_failed"
        assert result.error == (
            "YES leg FoK not filled: status=canceled; two unwinds closed 0 of 5 NO"
            " contracts; 5 of 5 NO contracts still open"
        )
        (alert,) = self._orphan_alerts(caplog)
        assert "two unwinds closed 0 of the 5 NO contracts this pair bought on TICK-B" in alert
        assert "so 5 of them are still open" in alert
        assert "up to" not in alert
        assert post.call_args_list[3].kwargs["body"]["count"] == "5.00"

    def test_a_full_fill_is_rolled_back(self, post, caplog):
        result, _ = self._unwind(post, caplog, {"order": {"fill_count_fp": "5.00"}})
        assert result.status == "rolled_back"
        assert self._orphan_alerts(caplog) == []

    def test_a_partial_fill_error_carries_the_response(self, post):
        # _submit_order_v2 re-raises _v2_fill_status's error with the body
        # attached. It is still a ValueError with the same message, so a buy
        # leg's caller sees the error it always did.
        body = v2_resp(3)
        post.return_value = body
        with pytest.raises(ValueError) as exc_info:
            _submit_order_v2(MagicMock(), _full_unwind_body(make_spec()))
        err = exc_info.value
        assert isinstance(err, trader._UnclassifiableV2Response)
        assert err.response is body
        assert str(err) == "Unclassifiable V2 order response: fill_count=3, requested=5"
        assert type(err.__cause__) is ValueError

    def test_the_carrying_error_survives_copy_and_pickle(self):
        err = trader._UnclassifiableV2Response("unclassifiable", {"order": {"fill_count": 3}})
        for clone in (copy.copy(err), copy.deepcopy(err), pickle.loads(pickle.dumps(err))):
            assert type(clone) is trader._UnclassifiableV2Response
            assert str(clone) == "unclassifiable"
            assert clone.response == {"order": {"fill_count": 3}}

    def test_a_partial_no_leg_fill_is_still_judged_by_the_position(self, post):
        # A partial fill on the NO leg (a fill-or-kill buy) is not a partial
        # unwind: it raises into the position check, which cannot attribute
        # a -3 move to a 5-contract order, so nothing further is sent.
        post.side_effect = [v2_resp(3)]
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(
            None, None, ("TICK-B", -3),
        )
        result = _execute_one(client, make_spec())
        assert result.status == "manual_review"
        assert "fill_count=3" in result.error
        # The -3 was read on the NO leg's own market, TICK-B
        assert "delta=-3" in result.error
        assert post.call_count == 1

    def test_a_partial_yes_leg_fill_is_never_rolled_back(self, post):
        # A partial fill on the YES leg must not read as a non-fill: the
        # position moved +3, which this 5-contract order cannot explain, so
        # the NO leg is left in place for a human rather than unwound.
        post.side_effect = [v2_resp(5), v2_resp(3)]
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(
            None, None, ("TICK-A", 3),
        )
        result = _execute_one(client, make_spec())
        assert result.status == "manual_review"
        assert "fill_count=3" in result.error
        # The +3 was read on the YES leg's own market, TICK-A
        assert "delta=3" in result.error
        assert post.call_count == 2



class TestTheUnwindsOneFollowUp:
    """After an unwind that closed part of a pair's NO contracts, or none, the
    bot waits config.UNWIND_REMAINDER_PAUSE_SECONDS and sends exactly one more
    unwind for exactly the rest, counted from the first unwind's reply. The
    contract this class pins: at most two unwind POSTs per pair, each sent
    once and never retried, each after its own pacer place; the second only
    after a reply that states a whole-number fill (a fill of zero included),
    never after an error or an unreadable count; the two counts together never
    more than the pair's NO count; never a third order.

    The incident replay is the 2026-12-02 KXGOVTFULLFUND trade: 139 NO
    contracts filled, the YES leg was killed, and the first unwind found only
    6 contracts for sale."""

    @pytest.fixture(autouse=True)
    def _use_v2(self, v2_mapping_confirmed):
        """NO-leg mapping already latched (see TestV2ExecuteOne)."""

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    @pytest.fixture
    def slept(self, monkeypatch):
        """Every pause the trader takes, recorded instead of slept."""
        pauses: list = []
        monkeypatch.setattr(trader.time, "sleep", pauses.append)
        return pauses

    @staticmethod
    def _criticals(caplog) -> list[str]:
        """Every CRITICAL line logged."""
        return [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]

    @staticmethod
    def _unwinds(post) -> list[dict]:
        """The bodies of every unwind sent (the reduce-only orders)."""
        return [call.kwargs["body"] for call in post.call_args_list
                if call.kwargs["body"]["reduce_only"]]

    def _incident(self, post, caplog, *unwind_replies, spec=None):
        """
        Run the incident's pair: NO 139 filled, YES killed by the exchange's
        HTTP 409, then the unwinds answered with `unwind_replies` in order.

        Returns:
            tuple: (TradeResult, client).
        """
        post.side_effect = [v2_resp(139, 139), fok_kill_error(), *unwind_replies]
        client = MagicMock(get_positions_without_preload_content=positions_seq(None, None))
        with caplog.at_level(logging.INFO):
            result = _execute_one(client, spec or make_spec(x=139, nB=0.23))
        return result, client

    def test_the_incident_closed_by_the_follow_up_is_rolled_back(self, post, caplog, slept):
        # (a) The first unwind closes 6 of 139; one pause; the second, for
        # exactly 133, closes them all
        result, client = self._incident(post, caplog, v2_resp(6, 139), v2_resp(133, 133))
        assert result.status == "rolled_back"
        assert result.error == "YES leg FoK not filled: status=canceled"
        first, second = self._unwinds(post)
        assert first["count"] == "139.00"
        assert second == {**first, "count": "133.00",
                          "client_order_id": second["client_order_id"]}
        assert second["client_order_id"] != first["client_order_id"]
        assert (second["ticker"], second["side"], second["price"]) == ("TICK-B", "bid", "0.9900")
        assert second["reduce_only"] is True
        assert second["time_in_force"] == "immediate_or_cancel"
        assert second["exchange_index"] == DEFAULT_EXCHANGE_INDEX
        assert post.call_count == 4
        assert slept == [config.UNWIND_REMAINDER_PAUSE_SECONDS]
        # The count came from the reply, never from the account
        assert client.get_positions_without_preload_content.call_count == 2
        assert self._criticals(caplog) == []
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert (
            "Unwind for 'test pair' closed 6 of the 139 NO contracts this pair bought on"
            " TICK-B, so 133 are still open (the reply's remaining_count: 133) — sending"
            f" one more unwind for those 133 in {config.UNWIND_REMAINDER_PAUSE_SECONDS} s."
        ) in warnings
        assert (
            "Rollback executed for 'test pair' in two orders — sold 139 NO contracts on"
            " TICK-B: the first unwind closed 6 and the second 133"
        ) in warnings
        # The first unwind's readable part fill is a WARNING, not the buy
        # legs' "could not be classified" CRITICAL
        assert not [r for r in caplog.records if "could not be classified" in r.getMessage()]
        assert any("V2 unwind closed part of its count (fill_count=6, requested=139)"
                   in line for line in warnings)

    @pytest.mark.parametrize("second, closed, still_open", [
        pytest.param(v2_resp(100, 133), "106", "33", id="part-filled"),
        pytest.param(v2_resp(0, 133), "6", "133", id="nothing-filled"),
    ])
    def test_the_incident_left_open_by_the_follow_up_is_rollback_failed(
        self, post, caplog, slept, second, closed, still_open,
    ):
        # (b) and (c): the second closes 100 of the 133, or none. The error
        # and the CRITICAL name the total closed and the count still open
        result, _ = self._incident(post, caplog, v2_resp(6, 139), second)
        assert result.status == "rollback_failed"
        assert result.error == (
            f"YES leg FoK not filled: status=canceled; two unwinds closed {closed} of 139"
            f" NO contracts; {still_open} of 139 NO contracts still open"
        )
        second_closed = int(closed) - 6
        assert self._criticals(caplog) == [
            f"ROLLBACK FAILED for 'test pair' — ORPHANED POSITION: two unwinds closed"
            f" {closed} of the 139 NO contracts this pair bought on TICK-B (the first 6,"
            f" the second {second_closed} of the 133 left), so {still_open} of them are"
            " still open (an immediate-or-cancel order leaves nothing resting) — check"
            " the account. Manual review required."
        ]
        assert [body["count"] for body in self._unwinds(post)] == ["139.00", "133.00"]
        assert post.call_count == 4
        assert slept == [config.UNWIND_REMAINDER_PAUSE_SECONDS]

    def test_a_first_unwind_that_closed_nothing_sends_the_follow_up_for_all(
        self, post, caplog, slept,
    ):
        result, _ = self._incident(post, caplog, v2_resp(0, 139), v2_resp(139, 139))
        assert result.status == "rolled_back"
        assert [body["count"] for body in self._unwinds(post)] == ["139.00", "139.00"]
        assert slept == [config.UNWIND_REMAINDER_PAUSE_SECONDS]

    @pytest.mark.parametrize("first", [
        pytest.param(ConnectionError("connection reset"), id="network-error"),
        pytest.param(TimeoutError("read timed out"), id="timeout"),
        pytest.param(ApiException(status=500, reason="Server Error"), id="http-500"),
        pytest.param(JSONDecodeError("Expecting value", "", 0), id="not-json"),
        pytest.param({"order": {"order_id": "ord-1"}}, id="no-count"),
        pytest.param({"order": {"fill_count": 140}}, id="over-count"),
        pytest.param({"order": {"fill_count": -6}}, id="negative"),
        pytest.param({"order": {"fill_count_fp": "NaN"}}, id="nan"),
        pytest.param({"order": {"fill_count_fp": "6.50"}}, id="fractional"),
    ])
    def test_no_follow_up_after_a_reply_that_does_not_say_what_closed(
        self, post, caplog, slept, first,
    ):
        # The rest cannot be counted, so nothing more is sent: one sized as if
        # nothing closed could close contracts the account held before
        result, _ = self._incident(post, caplog, first, v2_resp(139, 139))
        assert result.status == "rollback_failed"
        # The NO leg, the YES leg and the one unwind: three signed POSTs
        assert post.call_count == 3
        assert len(self._unwinds(post)) == 1
        assert slept == []
        (alert,) = [line for line in self._criticals(caplog) if "ORPHANED POSITION" in line]
        if first == {"order": {"fill_count_fp": "6.50"}}:
            assert "closed 6.5 of the 139 NO contracts" in alert
            assert result.error.endswith("; 132.5 of 139 NO contracts still open")
        else:
            assert "up to 139 NO contracts on TICK-B" in alert
            assert "still open" not in result.error

    @pytest.mark.parametrize("second", [
        pytest.param(v2_resp(100, 133), id="part-filled"),
        pytest.param(v2_resp(0, 133), id="nothing-filled"),
        pytest.param(ConnectionError("connection reset"), id="network-error"),
        pytest.param({"order": {"order_id": "ord-1"}}, id="no-count"),
        pytest.param({"order": {"fill_count_fp": "20.5"}}, id="fractional"),
    ])
    def test_never_a_third_unwind(self, post, caplog, slept, second):
        # Whatever the second reply says, nothing follows it, though more
        # replies are waiting to be used
        result, _ = self._incident(
            post, caplog, v2_resp(6, 139), second, v2_resp(133, 133), v2_resp(133, 133),
        )
        assert result.status == "rollback_failed"
        assert post.call_count == 4
        assert [body["count"] for body in self._unwinds(post)] == ["139.00", "133.00"]
        assert slept == [config.UNWIND_REMAINDER_PAUSE_SECONDS]

    def test_a_follow_up_that_does_not_say_what_it_closed_says_up_to(
        self, post, caplog, slept,
    ):
        result, _ = self._incident(post, caplog, v2_resp(6, 139), ConnectionError("reset"))
        assert result.status == "rollback_failed"
        assert result.error == (
            "YES leg FoK not filled: status=canceled; second unwind error:"
            " ConnectionError: reset; the first unwind closed 6 of 139 NO contracts;"
            " up to 133 of 139 NO contracts still open"
        )
        (alert,) = self._criticals(caplog)
        assert alert == (
            "ROLLBACK FAILED for 'test pair' — ORPHANED POSITION: the first unwind closed"
            " 6 of the 139 NO contracts this pair bought on TICK-B; the second, for the 133"
            " left, did not report what it closed, so up to 133 of them are still open (an"
            " unwind can close part of the position before it stops — check the account)."
            " Manual review required. Error: ConnectionError: reset"
        )

    def test_a_fractional_follow_up_is_counted_exactly(self, post, caplog, slept):
        result, _ = self._incident(post, caplog, v2_resp(6, 139),
                                   {"order": {"fill_count_fp": "20.50"}})
        assert result.status == "rollback_failed"
        assert result.error.endswith(
            "; two unwinds closed 26.5 of 139 NO contracts; 112.5 of 139 NO contracts"
            " still open")

    def test_the_pause_is_the_one_trader_binds(self, post, caplog, slept, monkeypatch):
        # One pause, read from trader's own binding of the config value
        assert trader.UNWIND_REMAINDER_PAUSE_SECONDS == config.UNWIND_REMAINDER_PAUSE_SECONDS
        monkeypatch.setattr(trader, "UNWIND_REMAINDER_PAUSE_SECONDS", 2.5)
        self._incident(post, caplog, v2_resp(6, 139), v2_resp(133, 133))
        assert slept == [2.5]

    def test_a_full_first_unwind_takes_no_pause(self, post, caplog, slept):
        result, _ = self._incident(post, caplog, v2_resp(139, 139))
        assert result.status == "rolled_back"
        assert post.call_count == 3
        assert slept == []

    @pytest.mark.parametrize("handed_in", [False, True], ids=["no-place", "pair-place"])
    def test_each_unwind_takes_its_own_hedge_place(
        self, post, monkeypatch, slept, handed_in,
    ):
        # One pacer place right before each of the two POSTs. A place the
        # caller hands in (_execute_one's _PairWrites.hedge) serves the first
        # unwind only, once; the follow-up always takes its own in the hedge
        # lane. With none handed in, both take the hedge lane
        events: list = []
        pacer = MagicMock()
        pacer.acquire_hedge.side_effect = lambda: events.append("hedge") or 0.0
        monkeypatch.setattr(trader, "_ORDER_WRITE_PACER", pacer)
        pace = MagicMock(side_effect=lambda: events.append("pace") or 0.0)
        replies = [v2_resp(6, 139), v2_resp(133, 133)]
        post.side_effect = lambda *a, **k: events.append("post") or replies.pop(0)
        monkeypatch.setattr(trader.time, "sleep", lambda s: events.append("pause"))
        spec = make_spec(x=139)
        result = trader._rollback_no_leg(
            MagicMock(), spec, _no_leg(spec), "why", pace=pace if handed_in else None,
        )
        assert result.status == "rolled_back"
        first_place = "pace" if handed_in else "hedge"
        assert events == [first_place, "post", "pause", "hedge", "post"]
        assert pace.call_count == (1 if handed_in else 0)
        assert pacer.acquire_hedge.call_count == (1 if handed_in else 2)
        pacer.acquire.assert_not_called()

    def test_an_add_on_follow_up_stays_within_this_pairs_contracts(
        self, post, caplog, slept,
    ):
        # 30 NO held on TICK-B before this pair of 10: the two unwinds
        # together close at most this pair's 10, so the 30 stay open
        post.side_effect = [v2_resp(10, 10), fok_kill_error(), v2_resp(4, 10), v2_resp(6, 6)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -30), ("TICK-A", 30),
        ))
        result = _execute_one(client, make_add_on_spec())
        assert result.status == "rolled_back"
        counts = [Decimal(body["count"]) for body in self._unwinds(post)]
        assert counts == [10, 6]
        # The second is the rest of the first's count, never more
        assert 4 + counts[1] <= 10
        assert client.get_positions_without_preload_content.call_count == 2

    @pytest.mark.parametrize("second", [
        pytest.param({"order": {"fill_count": 134}}, id="134-of-133"),
        pytest.param({"order": {"fill_count": -1}}, id="minus-1"),
    ])
    def test_a_second_count_out_of_range_says_up_to(self, post, caplog, slept, second):
        # A second reply counting more than its 133, or less than none, is
        # not believed: "up to 133", and nothing follows it
        result, _ = self._incident(post, caplog, v2_resp(6, 139), second, v2_resp(133, 133))
        assert result.status == "rollback_failed"
        assert post.call_count == 4
        assert result.error.endswith("; up to 133 of 139 NO contracts still open")
        (alert,) = [line for line in self._criticals(caplog) if "ORPHANED" in line]
        assert "so up to 133 of them are still open" in alert

    def test_a_pacer_error_before_the_first_unwind_sends_nothing(
        self, post, monkeypatch, caplog, slept,
    ):
        # The place is taken inside the unwind's one try: an error there
        # sends no POST, no follow-up, and says "up to" the whole count
        pacer = MagicMock()
        pacer.acquire_hedge.side_effect = RuntimeError("pacer broke")
        monkeypatch.setattr(trader, "_ORDER_WRITE_PACER", pacer)
        spec = make_spec()
        with caplog.at_level(logging.CRITICAL):
            result = trader._rollback_no_leg(MagicMock(), spec, _no_leg(spec), "why")
        assert result.status == "rollback_failed"
        post.assert_not_called()
        assert slept == []
        (alert,) = self._criticals(caplog)
        assert "up to 5 NO contracts on TICK-B" in alert
        assert result.error == "why; rollback error: RuntimeError: pacer broke"

    def test_a_pacer_error_before_the_second_unwind_says_up_to_the_rest(
        self, post, monkeypatch, caplog, slept,
    ):
        pacer = MagicMock()
        pacer.acquire_hedge.side_effect = [0.0, RuntimeError("pacer broke")]
        monkeypatch.setattr(trader, "_ORDER_WRITE_PACER", pacer)
        post.side_effect = [v2_resp(6, 139), v2_resp(133, 133), v2_resp(133, 133)]
        spec = make_spec(x=139)
        with caplog.at_level(logging.CRITICAL):
            result = trader._rollback_no_leg(MagicMock(), spec, _no_leg(spec), "why")
        assert result.status == "rollback_failed"
        # Only the first unwind was sent; no third is ever tried
        assert post.call_count == 1
        assert pacer.acquire_hedge.call_count == 2
        assert slept == [config.UNWIND_REMAINDER_PAUSE_SECONDS]
        assert result.error == (
            "why; second unwind error: RuntimeError: pacer broke; the first unwind"
            " closed 6 of 139 NO contracts; up to 133 of 139 NO contracts still open"
        )

    @pytest.mark.parametrize("status", ["resting", "pending", "open", "", None])
    @pytest.mark.parametrize("fill", [0, 6])
    def test_an_unfinished_status_sends_no_follow_up(
        self, post, caplog, slept, status, fill,
    ):
        # A reply whose order is not finished could still fill: its count
        # sizes nothing, so no follow-up, and the alert says "up to"
        first = {"order": {"fill_count": fill, "status": status}}
        result, _ = self._incident(post, caplog, first, v2_resp(139, 139))
        assert result.status == "rollback_failed"
        assert post.call_count == 3
        assert slept == []
        (alert,) = [line for line in self._criticals(caplog) if "ORPHANED" in line]
        assert "up to 139 NO contracts on TICK-B" in alert
        assert f"its status {status!r} is not 'canceled'" in result.error

    @pytest.mark.parametrize("fill", [0, 6])
    def test_a_canceled_status_sends_the_follow_up(self, post, caplog, slept, fill):
        first = {"order": {"fill_count": fill, "status": "canceled"}}
        result, _ = self._incident(
            post, caplog, first, {"order": {"fill_count": 139 - fill, "status": "executed"}},
        )
        assert result.status == "rolled_back"
        assert [b["count"] for b in self._unwinds(post)] == ["139.00", f"{139 - fill}.00"]

    def test_an_executed_status_on_a_part_fill_sends_no_follow_up(self, post, caplog, slept):
        first = {"order": {"fill_count": 6, "status": "executed"}}
        result, _ = self._incident(post, caplog, first, v2_resp(133, 133))
        assert result.status == "rollback_failed"
        assert post.call_count == 3

    @staticmethod
    def _echoing(post, *replies):
        """Answer each POST with the next reply, carrying the client_order_id
        the order was sent with (flat, as the live unwind reply was), unless
        the reply already names one."""
        queue = list(replies)

        def answer(*args, **kwargs):
            reply = queue.pop(0)
            if isinstance(reply, BaseException):
                raise reply
            if "client_order_id" in reply:
                return reply
            return {**reply, "client_order_id": kwargs["body"]["client_order_id"]}

        post.side_effect = answer

    def test_the_live_reply_shape_sends_the_follow_up(self, post, caplog, slept):
        # The live unwind reply of 2026-12-03: flat, fill_count as "6.00", the
        # order's own client_order_id, no status and no fill_count_fp
        def live(fill, remaining):
            return {"average_fee_paid": "0.0100", "average_fill_price": "0.7700",
                    "fill_count": fill, "order_id": "ord-1",
                    "remaining_count": remaining, "ts_ms": 1_764_730_845_000}
        self._echoing(post, v2_resp(139, 139), fok_kill_error(),
                      live("6.00", "133.00"), live("133.00", "0.00"))
        client = MagicMock(get_positions_without_preload_content=positions_seq(None, None))
        with caplog.at_level(logging.INFO):
            result = _execute_one(client, make_spec(x=139, nB=0.23))
        assert result.status == "rolled_back"
        assert [b["count"] for b in self._unwinds(post)] == ["139.00", "133.00"]
        assert any("(the reply's remaining_count: 133.00)" in r.getMessage()
                   for r in caplog.records)

    @pytest.mark.parametrize("where", ["flat", "order"])
    def test_a_mismatched_client_order_id_sends_no_follow_up(
        self, post, caplog, slept, where,
    ):
        # A reply for some other order says nothing about this one
        body = {"fill_count": 6, "client_order_id": "someone-else"}
        first = body if where == "flat" else {"order": body}
        result, _ = self._incident(post, caplog, first, v2_resp(133, 133))
        assert result.status == "rollback_failed"
        assert post.call_count == 3
        assert slept == []
        assert "its client_order_id 'someone-else' is not the one sent" in result.error

    @pytest.mark.parametrize("first", [
        pytest.param({"order": {"fill_count_fp": "6.00", "fill_count": 7}}, id="disagree"),
        pytest.param({"order": {"fill_count_fp": "1.00", "fill_count": 4}}, id="fp-lower"),
        pytest.param({"order": {"fill_count_fp": "junk", "fill_count": 6}}, id="fp-unreadable"),
        pytest.param({"order": {"fill_count_fp": None, "fill_count": 6}}, id="fp-null"),
        pytest.param({"order": {"fill_count_fp": "6.00", "fill_count": "x"}},
                     id="int-unreadable"),
    ])
    def test_count_fields_that_disagree_send_no_follow_up(self, post, caplog, slept, first):
        result, _ = self._incident(post, caplog, first, v2_resp(133, 133))
        assert result.status == "rollback_failed"
        assert post.call_count == 3
        assert slept == []
        (alert,) = [line for line in self._criticals(caplog) if "ORPHANED" in line]
        assert "up to 139 NO contracts on TICK-B" in alert

    @pytest.mark.parametrize("fields", [
        {"fill_count_fp": "6.00", "fill_count": 6},
        {"fill_count_fp": "6", "fill_count": "6.00"},
    ])
    def test_count_fields_that_agree_send_the_follow_up(self, post, caplog, slept, fields):
        result, _ = self._incident(post, caplog, {"order": fields}, v2_resp(133, 133))
        assert result.status == "rolled_back"
        assert [b["count"] for b in self._unwinds(post)] == ["139.00", "133.00"]

    def test_the_buy_legs_refuse_the_same_count_fields(self):
        # The buy legs check the two count fields with the unwind's own
        # reader (TestABuyLegReplyThatContradictsItself), so they refuse two
        # fields that disagree, and a field that cannot be read beside a
        # zero; the lenient reader the sales use still takes fill_count_fp
        # first and skips a field it cannot read
        for order in ({"fill_count_fp": "5.00", "fill_count": 4},
                      {"fill_count_fp": "junk", "fill_count": 0}):
            with pytest.raises(ValueError):
                _v2_fill_status({"order": order}, 5)
        assert trader._parse_fixed_point(
            {"fill_count_fp": "1.00", "fill_count": 4}, "fill_count") == Decimal("1.00")

    def test_the_unwind_code_sends_at_most_two_orders(self):
        # The shape of the code, read from its syntax tree: _send_unwind makes
        # the one _submit_order_v2 call of an unwind, outside any loop, and
        # _rollback_no_leg calls it at exactly two sites, outside any loop,
        # and never calls _submit_order_v2 itself
        def calls(fn, name):
            tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
            return [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                    and getattr(node.func, "id", None) == name]

        def loops(fn):
            tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
            return [node for node in ast.walk(tree)
                    if isinstance(node, (ast.For, ast.While, ast.comprehension))]

        assert len(calls(trader._send_unwind, "_submit_order_v2")) == 1
        assert loops(trader._send_unwind) == []
        assert len(calls(trader._rollback_no_leg, "_send_unwind")) == 2
        assert calls(trader._rollback_no_leg, "_submit_order_v2") == []
        assert loops(trader._rollback_no_leg) == []
        # The one pause sits between the two
        assert len(calls(trader._rollback_no_leg, "sleep")) + len(
            [node for node in ast.walk(ast.parse(textwrap.dedent(
                inspect.getsource(trader._rollback_no_leg))))
             if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "sleep"]
        ) == 1
        # Only the unwind passes part_fill_ok
        for fn in (trader._execute_one, trader._execute_legs, trader._sell_leg,
                   trader._sell_one, trader._sell_plan):
            assert "part_fill_ok" not in inspect.getsource(fn), fn.__name__

    def test_only_the_unwind_logs_a_part_fill_at_warning(self, caplog):
        # The buy legs keep the CRITICAL for a part fill; the unwind's
        # readable one is a WARNING. A count the unwind cannot read stays
        # CRITICAL there too
        with caplog.at_level(logging.WARNING):
            for kwargs in ({}, {"part_fill_ok": True}):
                with pytest.raises(ValueError):
                    _v2_fill_status({"order": {"fill_count": 4}}, 10, **kwargs)
            with pytest.raises(ValueError):
                _v2_fill_status({"order": {"fill_count": 11}}, 10, part_fill_ok=True)
        levels = [r.levelno for r in caplog.records]
        assert levels == [logging.CRITICAL, logging.WARNING, logging.CRITICAL]

    @pytest.mark.parametrize("outcome, reply, expected", [
        ("executed", v2_resp(139, 139), 139),
        ("canceled", v2_resp(0, 139), 0),
        (trader._UnclassifiableV2Response("x", None), v2_resp(6, 139), 6),
        (trader._UnclassifiableV2Response("x", None), {"fill_count_fp": "133.00"}, 133),
        # A fractional part is not a whole count
        (trader._UnclassifiableV2Response("x", None), {"order": {"fill_count_fp": "6.5"}}, None),
        # The count must agree with how the order was read
        (trader._UnclassifiableV2Response("x", None), {"order": {"fill_count": 139}}, None),
        (trader._UnclassifiableV2Response("x", None), {"order": {"fill_count": 0}}, None),
        ("executed", v2_resp(6, 139), None),
        ("canceled", v2_resp(6, 139), None),
        # Some other error, even with a reply that counts a part
        (ValueError("x"), v2_resp(6, 139), None),
        (trader._UnclassifiableV2Response("x", None), {"order": {}}, None),
        (trader._UnclassifiableV2Response("x", None), None, None),
        (trader._UnclassifiableV2Response("x", None), [v2_resp(6, 139)], None),
        (ConnectionError("reset"), None, None),
        ("anything else", v2_resp(6, 139), None),
        # A client_order_id must be this order's
        ("canceled", {"fill_count": 0, "client_order_id": "cid-1"}, 0),
        ("canceled", {"fill_count": 0, "client_order_id": "other"}, None),
    ])
    def test_the_fill_count_is_read_only_from_a_reply_that_states_it(
        self, outcome, reply, expected,
    ):
        assert trader._unwind_fill_count(outcome, 139, reply, "cid-1") == expected

    def test_no_order_body_means_no_count(self):
        # The order was never built, so no reply can be matched to it
        assert trader._unwind_fill_count("canceled", 139, v2_resp(0, 139), None) is None


class TestV2NoMappingBackstop:
    """_confirm_v2_no_mapping: on a process's first V2 NO fill, the NO leg's
    position must change by exactly -no_leg.count (a held NO reads negative).
    Any other change stops the pair at manual_review, with the YES leg not
    sent and the NO leg left in place. The change is measured from
    _execute_one's NO baseline, never the holding: an existing long position
    must not fake a disproof, nor a short one hide a real one. The check's own
    read is single-shot (_position_count_once) but uses the same client
    method, so call counts include it. make_spec's time-series default puts
    the NO leg on TICK-B (market_b); each case starts with the latch False,
    as a fresh process does."""

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    def test_delta_of_minus_x_confirms_the_mapping_and_completes_the_pair(self, post):
        post.side_effect = [v2_resp(5), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None,                    # before_no baseline: flat
            None,                    # before_yes baseline
            ("TICK-B", -5),          # backstop: moved by -5, our 5-contract NO buy
        ))
        assert _execute_one(client, make_spec()).status == "executed"
        # YES leg still went out — the check must not disturb the state machine
        assert post.call_count == 2
        assert trader._V2_NO_MAPPING_CONFIRMED is True

    def test_external_long_position_still_confirms_via_the_delta(self, post):
        # Regression: the account already holds +100 YES on market B from an
        # earlier run or a manual trade. Our 10-contract NO buy nets it to +90,
        # which is POSITIVE — the old absolute-sign test read that as "mapping
        # disproven" and halted the pair at manual_review with a real, unhedged
        # NO-leg position open. The delta (-10) is unambiguous and confirms.
        post.side_effect = [v2_resp(10, 10), v2_resp(10, 10)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", 100),         # before_no: external long YES
            None,                    # before_yes baseline
            ("TICK-B", 90),          # backstop: +100 - 10 = +90
        ))
        assert _execute_one(client, make_spec(x=10)).status == "executed"
        assert post.call_count == 2
        assert trader._V2_NO_MAPPING_CONFIRMED is True

    def test_external_short_position_cannot_mask_a_disproof(self, post, caplog):
        # The mirror-image regression: the account is already -100 on market B,
        # and the fill moved it the WRONG way (+5, i.e. the ask opened YES
        # exposure). The reading is still negative in absolute terms, so the
        # old sign test would have CONFIRMED — and latched that false
        # confirmation for the rest of the process. The delta (+5, not -5)
        # disproves. The remedy brings the position back to -100: flattening
        # it would close the 95 contracts the account held before this pair.
        post.side_effect = [v2_resp(5), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -100),        # before_no: external short
            None,                    # before_yes baseline
            ("TICK-B", -95),         # backstop: moved +5, the wrong direction
        ))
        with caplog.at_level(logging.INFO, logger="root"):
            result = _execute_one(client, make_spec())
        assert result.status == "manual_review"
        assert "mapping disproven" in result.error
        assert any(r.levelno == logging.CRITICAL for r in caplog.records)
        assert_disproof_names_the_remedy(
            caplog,
            "put the position on TICK-B back to 100 NO contracts (-100) by hand in the Kalshi"
            " UI (that is what the account held there before this pair; do not close it to 0)",
        )
        critical = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        assert "flatten" not in critical[0]
        assert trader._V2_NO_MAPPING_CONFIRMED is False
        # YES leg was never submitted, so a false confirmation cannot have latched
        assert post.call_count == 1

    def test_confirmation_latches_for_the_process(self, post):
        post.side_effect = [v2_resp(5)] * 4
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", -5),   # trade 1: baselines + backstop
            None, None,                   # trade 2: baselines only
        ))
        assert _execute_one(client, make_spec()).status == "executed"
        assert _execute_one(client, make_spec()).status == "executed"
        assert post.call_count == 4
        # One BACKSTOP read across two trades: the mapping is a property of the
        # exchange, so it costs one read per PROCESS, not per trade. The other
        # four reads are the two ambiguity baselines _execute_one takes up
        # front on every pair (2 trades x 2 legs) — those are unconditional and
        # unrelated to the backstop.
        assert client.get_positions_without_preload_content.call_count == 5

    def test_latched_state_skips_the_lookup_entirely(self, post, monkeypatch):
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_CONFIRMED", True)
        post.side_effect = [v2_resp(5), v2_resp(5)]
        client = flat_positions_client()
        assert _execute_one(client, make_spec()).status == "executed"
        # Exactly the two up-front ambiguity baselines and nothing else — no
        # third read, i.e. the backstop was skipped entirely.
        assert client.get_positions_without_preload_content.call_count == 2

    def test_wrong_direction_delta_disproves_the_mapping_and_stops_the_pair(
        self, post, caplog
    ):
        post.side_effect = [v2_resp(5), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", 5),    # flat -> +5: the ask opened YES
        ))
        with caplog.at_level(logging.INFO, logger="root"):
            result = _execute_one(client, make_spec())
        assert result.status == "manual_review"
        assert "mapping disproven" in result.error
        assert any(r.levelno == logging.CRITICAL for r in caplog.records)
        assert_disproof_names_the_remedy(caplog)
        # A disproven mapping must NOT latch — nothing was confirmed
        assert trader._V2_NO_MAPPING_CONFIRMED is False

    def test_wrong_magnitude_delta_disproves_the_mapping(self, post):
        # Right direction, wrong size: a -1 move cannot be our 5-contract buy,
        # so the mapping is not proven and the pair must not proceed.
        post.side_effect = [v2_resp(5), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", -1),
        ))
        assert _execute_one(client, make_spec()).status == "manual_review"
        assert trader._V2_NO_MAPPING_CONFIRMED is False

    def test_persistent_zero_delta_disproves_the_mapping(self, post, monkeypatch):
        # An unmoved ledger on EVERY read after a "filled" NO buy is
        # contradictory (fill reported, position unchanged) — still
        # manual_review, but only after the lag re-reads have had their chance.
        slept = []
        monkeypatch.setattr(trader.time, "sleep", lambda s: slept.append(s))
        post.side_effect = [v2_resp(5), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", 0), ("TICK-B", 0), ("TICK-B", 0), ("TICK-B", 0),
        ))
        assert _execute_one(client, make_spec()).status == "manual_review"
        # Two up-front baselines, then the backstop's first read and one
        # re-read after each pause of its schedule
        assert client.get_positions_without_preload_content.call_count == 6
        assert slept == list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS)

    def test_transient_zero_delta_recovers_on_reread_and_latches(self, post, monkeypatch):
        # Regression (adversarial review): an unmoved FIRST read is usually
        # read-after-write lag in the positions ledger, not disproof. The
        # re-read sees the real move, latches, and the pair completes — instead
        # of falsely halting at manual_review with a real unhedged NO-leg
        # position left open on an unattended run.
        slept = []
        monkeypatch.setattr(trader.time, "sleep", lambda s: slept.append(s))
        post.side_effect = [v2_resp(5), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None,                          # before_no baseline
            None,                          # before_yes baseline
            ("TICK-B", 0),                 # lagging first read -> delta 0
            ("TICK-B", -5.0),              # ledger catches up -> delta -5
        ))
        result = _execute_one(client, make_spec())
        assert result.status == "executed"
        assert trader._V2_NO_MAPPING_CONFIRMED is True
        assert slept == [config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS[0]]

    def test_zero_then_failed_reread_proceeds_unlatched(self, post, monkeypatch):
        # A zero delta then a failed re-read is UNKNOWN, not disproven —
        # proceed to YES leg unlatched, same as a failed first read.
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)
        post.side_effect = [v2_resp(5), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None,                          # before_no baseline
            None,                          # before_yes baseline
            ("TICK-B", 0),
            RuntimeError("positions endpoint down"),
        ))
        assert _execute_one(client, make_spec()).status == "executed"
        assert trader._V2_NO_MAPPING_CONFIRMED is False

    def test_disproven_mapping_submits_no_yes_leg_and_no_rollback(self, post):
        post.side_effect = [v2_resp(5), v2_resp(5), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", 5),
        ))
        assert _execute_one(client, make_spec()).status == "manual_review"
        # Only NO leg went out: YES leg is not submitted (it would hedge a
        # position we don't hold) and NO unwind is attempted (the unwind is a
        # bid resting on the same disproven hypothesis).
        assert post.call_count == 1
        only_body = post.call_args_list[0].kwargs["body"]
        assert only_body["ticker"] == "TICK-B"
        assert only_body["side"] == "ask"
        # NO leg's position is left exactly as it is for a human to flatten
        client.create_order_without_preload_content.assert_not_called()

    def test_failed_position_lookup_proceeds_without_latching(self, post, caplog):
        post.side_effect = [v2_resp(5), v2_resp(5)]
        # Both starting positions read flat; the check's own read fails
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, RuntimeError("lookup failed"),
        ))
        with caplog.at_level(logging.INFO, logger="root"):
            assert _execute_one(client, make_spec()).status == "executed"
        # Unknown is not disproven — the fill itself was confirmed by the FoK
        # response, so the pair proceeds and one flaky read cannot stall trading
        assert post.call_count == 2
        assert any(r.levelno == logging.WARNING for r in caplog.records)
        assert trader._V2_NO_MAPPING_CONFIRMED is False

    def test_a_missing_baseline_sends_nothing_and_leaves_the_check_armed(self, post):
        # The NO leg's starting position could not be read, so no change
        # could ever be worked out for it: the pair sends nothing, the check
        # never runs, and the next NO fill still checks the mapping
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            RuntimeError("baseline lookup failed"),   # before_no -> None
            None,                                     # before_yes baseline
        ))
        result = _execute_one(client, make_spec())
        assert result.status == "failed"
        post.assert_not_called()
        # Refused at the NO leg's read: the YES leg's market is not read
        assert client.get_positions_without_preload_content.call_count == 1
        assert trader._V2_NO_MAPPING_CONFIRMED is False
        assert trader._V2_NO_MAPPING_DISPROVEN is False

    def test_the_check_judges_no_absolute_reading_without_a_baseline(self, monkeypatch):
        # Called with no baseline, the check's own read of -5 (what a
        # confirming change from flat would read) is not a change: unknown,
        # so it goes on unlatched and names the NO leg for a later disproof,
        # never judging the absolute reading
        monkeypatch.setattr(trader, "_V2_UNCHECKED_NO_LEGS", [])
        monkeypatch.setattr(trader, "_V2_UNCHECKED_BASELINES", {})
        spec = make_spec()
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -5),
        ))
        assert trader._confirm_v2_no_mapping(client, spec, _no_leg(spec), None) is None
        assert trader._V2_NO_MAPPING_CONFIRMED is False
        assert trader._V2_NO_MAPPING_DISPROVEN is False
        assert trader._V2_UNCHECKED_NO_LEGS == ["TICK-B"]
        assert trader._V2_UNCHECKED_BASELINES == {}

    def test_backstop_read_is_single_shot_and_never_retried(self, post):
        # The backstop's read is the ONLY blocking call inside the window where
        # NO leg is filled and unhedged, so it must not carry
        # api_call_with_retry's ~62s of backoff — and because a failing endpoint
        # never latches, every V2 trade in a 429 storm would pay it. A 429 here
        # costs exactly ONE request and one unlatched pass; a retried read would
        # issue up to six and sleep between them.
        post.side_effect = [v2_resp(5), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, _StatusError(429),
        ))
        with patch.object(_http.time, "sleep") as sleep:
            assert _execute_one(client, make_spec()).status == "executed"
        assert client.get_positions_without_preload_content.call_count == 3
        sleep.assert_not_called()
        assert trader._V2_NO_MAPPING_CONFIRMED is False

    def test_backstop_source_carries_no_retry_wrapper(self):
        # Structural counterpart to the call-count case above: neither the
        # backstop nor the single-shot reader it uses may reach for the
        # backoff wrapper. The retried sibling _position_count still does (see
        # TestPositionCountRetry) — the asymmetry is the point.
        assert not _calls_retry_wrapper(trader._confirm_v2_no_mapping)
        assert not _calls_retry_wrapper(trader._position_count_once)
        assert _calls_retry_wrapper(trader._position_count)

    def test_check_rearms_after_a_failed_lookup(self, post):
        # Unlatched means the NEXT V2 NO fill re-checks: the first trade's
        # lookup fails, the second's succeeds and confirms.
        post.side_effect = [v2_resp(5)] * 4
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None,                              # trade 1: before_no baseline
            None,                              # trade 1: before_yes baseline
            RuntimeError("lookup failed"),     # trade 1: backstop read fails
            None,                              # trade 2: before_no baseline
            None,                              # trade 2: before_yes baseline
            ("TICK-B", -5),                    # trade 2: backstop confirms
        ))
        assert _execute_one(client, make_spec()).status == "executed"
        assert _execute_one(client, make_spec()).status == "executed"
        # 4 baselines (2 trades x 2 legs) + 2 backstop reads — the backstop
        # genuinely RE-ARMED after the first trade's failed lookup
        assert client.get_positions_without_preload_content.call_count == 6
        assert trader._V2_NO_MAPPING_CONFIRMED is True


class _SharedLedgerExchange:
    """A V2 order endpoint and positions ledger that concurrent pairs share.

    Each filled order moves the account's signed position on its ticker: a
    bid by +count, and an ask by ask_sign * count. An ask_sign of -1 is the
    mapping the bot assumes (an ask opens NO, a short YES); +1 is a wrong
    mapping the backstop must disprove. A ticker in `killed` gets the
    exchange's HTTP 409 kill response instead of a fill. A ticker in
    `unreadable` reads fine the first time (the pair's baseline) and fails on
    every later read (the mapping check's). `ask_reply` is what a filled ask
    answers: "fill" (a normal 2xx), "raise" (the fill lands, then the client
    sees a transport error) or "no-fill-count" (the fill lands, then a 2xx
    body the trader cannot classify). `on_post`, if given, is called with
    each body before the exchange handles it.
    """

    def __init__(
        self, *, ask_sign: int = -1, killed=(), unreadable=(), ask_reply: str = "fill",
        on_post=None,
    ):
        self.ask_sign = ask_sign
        self.killed = set(killed)
        self.unreadable = set(unreadable)
        self.ask_reply = ask_reply
        self.on_post = on_post
        self.positions: dict[str, float] = {}
        self.posts: list[dict] = []
        self.reads: list[str] = []
        self._lock = threading.Lock()

    def post(self, client, method, path, body):
        """Stand-in for trader.signed_request_json."""
        with self._lock:
            self.posts.append(dict(body))
        if self.on_post is not None:
            self.on_post(body)
        if body["ticker"] in self.killed:
            raise fok_kill_error()
        count = int(Decimal(body["count"]))
        sign = 1 if body["side"] == "bid" else self.ask_sign
        with self._lock:
            self.positions[body["ticker"]] = (
                self.positions.get(body["ticker"], 0) + sign * count
            )
        if body["side"] == "ask" and self.ask_reply == "raise":
            raise ConnectionError("connection reset after the fill")
        if body["side"] == "ask" and self.ask_reply == "no-fill-count":
            return {"order": {"order_id": "ord-1"}}
        return v2_resp(count, count)

    def read(self, **kwargs):
        """Stand-in for client.get_positions_without_preload_content."""
        ticker = kwargs["ticker"]
        with self._lock:
            earlier = self.reads.count(ticker)
            self.reads.append(ticker)
            position = self.positions.get(ticker, 0)
        if ticker in self.unreadable and earlier:
            raise RuntimeError("positions endpoint down")
        return positions_resp(ticker, position)

    def client(self) -> MagicMock:
        """A client whose position reads come from this ledger."""
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(side_effect=self.read)
        return client


class TestV2MappingDisproofStopsTheRun:
    """Once the backstop disproves the V2 NO-leg mapping, the process sends
    nothing more: _V2_NO_MAPPING_DISPROVEN is set, every later pair stops
    before it reads a position or builds an order (status "failed", nothing
    submitted), and execute_trades runs pairs one at a time until the mapping
    is confirmed or disproven, so a disproof costs one wrong-side position
    instead of one per pair in flight.

    Without the latch, 12 pairs whose NO fills all moved the position the wrong
    way gave 12 manual_review results, 12 NO-leg POSTs and 12 CRITICALs. And
    concurrency alone is enough to lose the protection: on the first live run
    (2026-09-28 02:26) all 7 NO legs were sent before the first mapping check
    finished, so a latch that pairs check only when they start would have
    stopped none of them."""

    @staticmethod
    def _specs(n: int) -> list:
        """n time-series specs on distinct tickers (TICK-A0/TICK-B0, ...)."""
        specs = []
        for i in range(n):
            spec = make_spec(title=f"pair {i}")
            spec.pair.market_a.ticker = f"TICK-A{i}"
            spec.pair.market_b.ticker = f"TICK-B{i}"
            specs.append(spec)
        return specs

    def test_a_disproof_stops_every_later_pair_before_its_no_leg(self, monkeypatch, caplog):
        # Every NO fill moves the position the wrong way. The first pair's
        # check disproves the mapping; the other eleven send nothing and read
        # nothing.
        specs = self._specs(12)
        # The first NO leg waits a moment for any other pair to start. One at
        # a time none can, so it waits the full 0.2 s; were pairs let run
        # together, others would start and send NO legs meanwhile.
        index = {id(spec): i for i, spec in enumerate(specs)}
        another_started = threading.Event()
        seen_during_first_post: list[bool] = []

        def first_post_waits(body):
            if not seen_during_first_post:
                seen_during_first_post.append(another_started.wait(0.2))

        exchange = _SharedLedgerExchange(ask_sign=+1, on_post=first_post_waits)
        monkeypatch.setattr(trader, "signed_request_json", exchange.post)
        real = trader._execute_one

        def run(client, spec):
            if index[id(spec)] > 0:
                another_started.set()
            return real(client, spec)

        monkeypatch.setattr(trader, "_execute_one", run)
        with caplog.at_level(logging.INFO, logger="root"):
            results = execute_trades(exchange.client(), specs, dry_run=False)

        assert seen_during_first_post == [False]

        assert [r.spec for r in results] == specs
        assert results[0].status == "manual_review"
        assert "mapping disproven" in results[0].error
        assert [r.status for r in results[1:]] == ["failed"] * 11
        assert {r.error for r in results[1:]} == {
            "NO leg not sent: V2 NO-leg mapping disproven earlier in this run;"
            " nothing submitted"
        }
        # One order in the whole run: the first pair's NO leg
        assert len(exchange.posts) == 1
        assert exchange.posts[0]["ticker"] == _no_leg(specs[0]).market.ticker
        assert exchange.posts[0]["side"] == "ask"
        # Only the first pair read the account: its two baselines and the check
        assert len(exchange.reads) == 3
        assert trader._V2_NO_MAPPING_DISPROVEN is True
        assert trader._V2_NO_MAPPING_CONFIRMED is False

        disproofs = [
            r for r in caplog.records
            if r.levelno == logging.CRITICAL and "DISPROVEN" in r.getMessage()
        ]
        assert len(disproofs) == 1
        assert "The rest of this run is stopped" in disproofs[0].getMessage()
        assert not [
            r for r in caplog.records
            if r.levelno == logging.CRITICAL and r not in disproofs
        ]
        stopped = [r.getMessage() for r in caplog.records if "Not sending" in r.getMessage()]
        assert len(stopped) == 11
        assert all("A=TICK-A" in m and "B=TICK-B" in m for m in stopped)

    def test_pairs_run_one_at_a_time_until_the_mapping_is_confirmed(self, monkeypatch):
        # Pair 0's NO leg is killed and pair 1's check cannot read the
        # account, so neither settles the mapping and each runs alone: while
        # each is running it waits a moment for the next pair to start, and
        # none does. Pair 2 confirms the mapping, and pairs 3-5 then start
        # together: they can only get past the barrier together, so run one
        # at a time the first of them would wait out its timeout and fail.
        specs = self._specs(6)
        pair2_no = _no_leg(specs[2]).market.ticker
        exchange = _SharedLedgerExchange(
            killed=[_no_leg(specs[0]).market.ticker],
            unreadable=[_no_leg(specs[1]).market.ticker],
        )
        monkeypatch.setattr(trader, "signed_request_json", exchange.post)
        # A roomy pacer, so no pair waits on the write limit in real time
        monkeypatch.setattr(trader, "_ORDER_WRITE_PACER", trader._WritePacer(1000, 100))
        index = {id(spec): i for i, spec in enumerate(specs)}
        started = [threading.Event() for _ in specs]
        next_started_early: dict[int, bool] = {}
        together = threading.Barrier(3, timeout=5)
        real = trader._execute_one

        def run(client, spec):
            i = index[id(spec)]
            started[i].set()
            if i < 2:
                next_started_early[i] = started[i + 1].wait(0.2)
            if i >= 3:
                together.wait()
            return real(client, spec)

        monkeypatch.setattr(trader, "_execute_one", run)
        results = execute_trades(exchange.client(), specs, dry_run=False)

        assert [r.status for r in results] == ["failed"] + ["executed"] * 5
        assert next_started_early == {0: False, 1: False}
        # Pairs 3-5 read nothing until pair 2's check (its second read of its
        # NO ticker) had confirmed the mapping
        reads = exchange.reads
        confirmed_at = [k for k, t in enumerate(reads) if t == pair2_no][1]
        later = {f"TICK-A{i}" for i in (3, 4, 5)} | {f"TICK-B{i}" for i in (3, 4, 5)}
        assert all(k > confirmed_at for k, t in enumerate(reads) if t in later)
        assert trader._V2_NO_MAPPING_CONFIRMED is True
        assert trader._V2_NO_MAPPING_DISPROVEN is False

    def test_the_next_pair_starts_as_soon_as_the_mapping_is_confirmed(self, monkeypatch):
        # Pair 0 confirms the mapping, then its YES leg waits for pair 1 to
        # start. Pair 1 does, while pair 0 is still in its YES leg: the wait
        # ends at the verdict, not at the end of pair 0. Pair 0's NO POST
        # takes a moment, so execute_trades is already waiting on pair 0
        # (the mapping still unverified) when the verdict comes.
        specs = self._specs(2)
        pair1_started = threading.Event()
        yes_saw_pair1: list[bool] = []

        def yes_leg_waits(body):
            if body["side"] == "ask" and body["ticker"] == _no_leg(specs[0]).market.ticker:
                time.sleep(0.2)
            if body["side"] == "bid" and body["ticker"] == _yes_leg(specs[0]).market.ticker:
                yes_saw_pair1.append(pair1_started.wait(5))

        exchange = _SharedLedgerExchange(on_post=yes_leg_waits)
        monkeypatch.setattr(trader, "signed_request_json", exchange.post)
        real = trader._execute_one

        def run(client, spec):
            if spec is specs[1]:
                pair1_started.set()
            return real(client, spec)

        monkeypatch.setattr(trader, "_execute_one", run)
        results = execute_trades(exchange.client(), specs, dry_run=False)
        assert [r.status for r in results] == ["executed", "executed"]
        assert yes_saw_pair1 == [True]

    def test_killed_no_legs_do_not_use_up_the_one_at_a_time_phase(self, monkeypatch):
        # The first three NO legs are killed (no verdict, one round trip
        # each) and the mapping is wrong. Pair 3 still runs alone, disproves
        # the mapping, and the other eight send nothing: one wrong-side
        # position, where a count of three pairs without a verdict started
        # the rest together and opened one per pair in flight.
        specs = self._specs(12)
        killed = [_no_leg(spec).market.ticker for spec in specs[:3]]
        pair3_no = _no_leg(specs[3]).market.ticker
        index = {id(spec): i for i, spec in enumerate(specs)}
        # Pair 3's NO leg waits a moment for a later pair to start. Run alone,
        # none does; started together, they would send NO legs meanwhile.
        later_started = threading.Event()
        seen_during_pair3: list[bool] = []

        def pair3_waits(body):
            if body["ticker"] == pair3_no:
                seen_during_pair3.append(later_started.wait(0.2))

        exchange = _SharedLedgerExchange(ask_sign=+1, killed=killed, on_post=pair3_waits)
        monkeypatch.setattr(trader, "signed_request_json", exchange.post)
        real = trader._execute_one

        def run(client, spec):
            if index[id(spec)] > 3:
                later_started.set()
            return real(client, spec)

        monkeypatch.setattr(trader, "_execute_one", run)
        results = execute_trades(exchange.client(), specs, dry_run=False)
        assert seen_during_pair3 == [False]
        assert [r.status for r in results] == (
            ["failed"] * 3 + ["manual_review"] + ["failed"] * 8
        )
        assert all("not sent" in r.error for r in results[4:])
        assert [b["ticker"] for b in exchange.posts] == (
            killed + [_no_leg(specs[3]).market.ticker]
        )
        wrong_side = [t for t, v in exchange.positions.items() if v]
        assert wrong_side == [_no_leg(specs[3]).market.ticker]

    def test_the_time_budget_ends_the_phase_even_while_a_pair_is_stuck(
        self, monkeypatch, caplog,
    ):
        # Every check fails to read the account, so no pair gives a verdict.
        # Pairs 0 and 1 run alone. Pair 2's NO POST hangs until another pair
        # starts: once the (shortened) budget has passed, execute_trades stops
        # waiting for it, logs one WARNING, and starts pairs 3-5 together.
        monkeypatch.setattr(trader, "V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS", 0.5)
        specs = self._specs(6)
        stuck = _no_leg(specs[2]).market.ticker
        index = {id(spec): i for i, spec in enumerate(specs)}
        pair3_started = threading.Event()
        stuck_released: list[bool] = []

        def hang_until_pair3(body):
            if body["ticker"] == stuck:
                stuck_released.append(pair3_started.wait(5))

        exchange = _SharedLedgerExchange(
            unreadable=[_no_leg(spec).market.ticker for spec in specs],
            on_post=hang_until_pair3,
        )
        monkeypatch.setattr(trader, "signed_request_json", exchange.post)
        monkeypatch.setattr(trader, "_ORDER_WRITE_PACER", trader._WritePacer(1000, 100))
        events: list[tuple[str, int]] = []
        lock = threading.Lock()
        together = threading.Barrier(3, timeout=5)
        real = trader._execute_one

        def run(client, spec):
            i = index[id(spec)]
            with lock:
                events.append(("start", i))
            if i == 3:
                pair3_started.set()
            try:
                if i >= 3:
                    together.wait()
                return real(client, spec)
            finally:
                with lock:
                    events.append(("end", i))

        monkeypatch.setattr(trader, "_execute_one", run)
        with caplog.at_level(logging.INFO, logger="root"):
            results = execute_trades(exchange.client(), specs, dry_run=False)

        assert [r.status for r in results] == ["executed"] * 6
        assert stuck_released == [True]
        assert events[:5] == [("start", 0), ("end", 0), ("start", 1), ("end", 1), ("start", 2)]
        # Pair 3 started while pair 2 was still stuck
        assert events.index(("start", 3)) < events.index(("end", 2))
        warnings = [
            r.getMessage() for r in caplog.records
            if "still unverified after 0.5s of running pairs one at a time" in r.getMessage()
        ]
        assert len(warnings) == 1
        assert trader._V2_NO_MAPPING_CONFIRMED is False
        assert trader._V2_NO_MAPPING_DISPROVEN is False

    def test_a_disproof_names_the_pairs_that_went_ahead_unchecked(self, monkeypatch, caplog):
        # Pair 0's check cannot read the account, so it sends its YES leg on
        # the wrong mapping and reports "executed". Pair 1 disproves the
        # mapping, and its CRITICAL names pair 0's position as well.
        specs = self._specs(4)
        pair0_no = _no_leg(specs[0]).market.ticker
        exchange = _SharedLedgerExchange(ask_sign=+1, unreadable=[pair0_no])
        monkeypatch.setattr(trader, "signed_request_json", exchange.post)
        with caplog.at_level(logging.INFO, logger="root"):
            results = execute_trades(exchange.client(), specs, dry_run=False)
        assert [r.status for r in results] == ["executed", "manual_review", "failed", "failed"]
        assert trader._V2_UNCHECKED_NO_LEGS == [pair0_no]
        disproof = [
            r.getMessage() for r in caplog.records
            if r.levelno == logging.CRITICAL and "DISPROVEN" in r.getMessage()
        ]
        assert len(disproof) == 1
        assert f"check the positions on {pair0_no} too" in disproof[0]
        # Pair 0's two legs and pair 1's NO leg; nothing after the disproof
        assert [b["ticker"] for b in exchange.posts] == [
            pair0_no, _yes_leg(specs[0]).market.ticker, _no_leg(specs[1]).market.ticker,
        ]

    def test_an_ambiguous_disproof_names_the_pairs_that_went_ahead_unchecked(
        self, monkeypatch, caplog,
    ):
        # Pair 0's check cannot read the account, so it goes ahead. Pair 1's
        # NO POST raises after a wrong-way fill, and the CRITICAL of that
        # ambiguous-leg disproof names pair 0's position as well.
        specs = self._specs(3)
        pair0_no = _no_leg(specs[0]).market.ticker
        pair1_no = _no_leg(specs[1]).market.ticker
        exchange = _SharedLedgerExchange(ask_sign=+1, unreadable=[pair0_no])
        post = exchange.post

        def raise_on_pair1(client, method, path, body):
            reply = post(client, method, path, body)
            if body["ticker"] == pair1_no:
                raise ConnectionError("connection reset after the fill")
            return reply

        monkeypatch.setattr(trader, "signed_request_json", raise_on_pair1)
        with caplog.at_level(logging.INFO, logger="root"):
            results = execute_trades(exchange.client(), specs, dry_run=False)
        assert [r.status for r in results] == ["executed", "manual_review", "failed"]
        assert "treated as disproven" in results[1].error
        stop = [
            r.getMessage() for r in caplog.records
            if r.levelno == logging.CRITICAL and "treated as disproven" in r.getMessage()
        ]
        assert len(stop) == 1
        assert f"check the positions on {pair0_no} too" in stop[0]
        assert_ambiguous_stop_names_the_remedy(stop[0])

    @pytest.mark.parametrize("ask_reply", ["raise", "no-fill-count"])
    def test_an_ambiguous_no_leg_that_moved_the_wrong_way_stops_the_run(
        self, monkeypatch, caplog, ask_reply,
    ):
        # The NO POST fills the wrong way and then either raises or answers a
        # body the trader cannot read, so the pair takes the ambiguous path
        # and the mapping check never runs. The position moved by +5, which a
        # NO buy cannot do: the run stops there, with one wrong-side position.
        specs = self._specs(5)
        exchange = _SharedLedgerExchange(ask_sign=+1, ask_reply=ask_reply)
        monkeypatch.setattr(trader, "signed_request_json", exchange.post)
        with caplog.at_level(logging.INFO, logger="root"):
            results = execute_trades(exchange.client(), specs, dry_run=False)
        assert results[0].status == "manual_review"
        assert "treated as disproven" in results[0].error
        assert [r.status for r in results[1:]] == ["failed"] * 4
        assert len(exchange.posts) == 1
        assert trader._V2_NO_MAPPING_DISPROVEN is True
        assert any(
            r.levelno == logging.CRITICAL
            and "the rest of this run is stopped" in r.getMessage()
            for r in caplog.records
        )
        stops = [
            r.getMessage() for r in caplog.records
            if r.levelno == logging.CRITICAL
            and "the rest of this run is stopped" in r.getMessage()
        ]
        assert_ambiguous_stop_names_the_remedy(stops[0])

    @pytest.mark.parametrize(
        "confirmed, after, delta_text",
        [(True, ("TICK-B", 5), "delta=5"), (False, RuntimeError("down"), "delta=None")],
        ids=["already-confirmed", "position-unknown"],
    )
    def test_an_ambiguous_no_leg_stops_the_run_only_on_a_known_move_while_unconfirmed(
        self, monkeypatch, confirmed, after, delta_text,
    ):
        # With the mapping already confirmed, an unexplained move is an
        # unrelated trade, not a disproof; with the position unknown there is
        # no move to judge. Either way the pair stops at manual_review alone,
        # and its error names the change read on the NO leg's own market,
        # TICK-B (+5, or None when that read failed).
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_CONFIRMED", confirmed)
        monkeypatch.setattr(
            trader, "signed_request_json", MagicMock(side_effect=ConnectionError("reset")),
        )
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, after,
        ))
        result = _execute_one(client, make_spec())
        assert result.status == "manual_review"
        assert delta_text in result.error
        assert "treated as disproven" not in result.error
        assert trader._V2_NO_MAPPING_DISPROVEN is False

    def test_a_zero_is_re_read_on_the_schedule_until_it_moves(self, monkeypatch):
        slept = []
        monkeypatch.setattr(trader.time, "sleep", lambda s: slept.append(s))
        monkeypatch.setattr(
            trader, "signed_request_json", MagicMock(side_effect=[v2_resp(5), v2_resp(5)]),
        )
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", 0), ("TICK-B", 0), ("TICK-B", -5),
        ))
        assert _execute_one(client, make_spec()).status == "executed"
        assert trader._V2_NO_MAPPING_CONFIRMED is True
        assert slept == list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS[:2])

    def test_a_failed_re_read_is_unknown_and_on_record(self, monkeypatch):
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)
        monkeypatch.setattr(
            trader, "signed_request_json", MagicMock(side_effect=[v2_resp(5), v2_resp(5)]),
        )
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", 0), ("TICK-B", 0), RuntimeError("positions endpoint down"),
        ))
        assert _execute_one(client, make_spec()).status == "executed"
        assert trader._V2_NO_MAPPING_CONFIRMED is False
        assert trader._V2_NO_MAPPING_DISPROVEN is False
        assert trader._V2_UNCHECKED_NO_LEGS == ["TICK-B"]

    def test_pairs_start_together_once_the_mapping_is_confirmed(self, monkeypatch):
        # A confirmed mapping is not re-checked, so nothing makes a pair wait
        # for another: all four must be running at once to get past the
        # barrier.
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_CONFIRMED", True)
        specs = self._specs(4)
        together = threading.Barrier(4, timeout=5)

        def run(client, spec):
            together.wait()
            return TradeResult(spec=spec, status="executed")

        monkeypatch.setattr(trader, "_execute_one", run)
        results = execute_trades(MagicMock(), specs, dry_run=False)
        assert [r.status for r in results] == ["executed"] * 4

    def test_a_stopped_pair_reads_builds_and_sends_nothing(self, monkeypatch, caplog):
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_DISPROVEN", True)
        post = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", post)
        builder = MagicMock(side_effect=AssertionError("an order was built"))
        monkeypatch.setattr(trader, "_build_no_order_v2", builder)
        client = MagicMock()
        pacer = trader._ORDER_WRITE_PACER
        with caplog.at_level(logging.WARNING, logger="root"):
            result = _execute_one(client, make_spec())
        assert result.status == "failed"
        assert result.error == (
            "NO leg not sent: V2 NO-leg mapping disproven earlier in this run;"
            " nothing submitted"
        )
        builder.assert_not_called()
        post.assert_not_called()
        client.get_positions_without_preload_content.assert_not_called()
        # Not even a place on the write pacer was taken
        assert pacer._held == 0
        assert pacer._tokens == float(config.ORDER_WRITE_BURST)
        assert any(
            r.levelno == logging.WARNING and "Not sending" in r.getMessage()
            for r in caplog.records
        )

    @pytest.mark.parametrize(
        "readings",
        [
            (("TICK-B", 5),),                    # moved the wrong way
            (("TICK-B", -1),),                   # right way, wrong size
            (("TICK-B", 0),) * 4,                # unmoved, even after every re-read
        ],
        ids=["wrong-direction", "wrong-size", "persistent-zero"],
    )
    def test_every_disproof_sets_the_latch(self, monkeypatch, readings):
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)
        post = MagicMock(side_effect=[v2_resp(5)])
        monkeypatch.setattr(trader, "signed_request_json", post)
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, *readings,
        ))
        assert _execute_one(client, make_spec()).status == "manual_review"
        assert trader._V2_NO_MAPPING_DISPROVEN is True
        assert trader._V2_NO_MAPPING_CONFIRMED is False
        assert post.call_count == 1

    @pytest.mark.parametrize(
        "readings, confirmed",
        [
            ((("TICK-B", -5),), True),                                    # confirmed
            ((RuntimeError("positions endpoint down"),), False),          # unknown
            ((("TICK-B", 0), RuntimeError("positions endpoint down")), False),  # zero, then unknown
        ],
        ids=["confirmed", "unknown", "zero-then-unknown"],
    )
    def test_no_other_outcome_sets_the_latch(self, monkeypatch, readings, confirmed):
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)
        monkeypatch.setattr(
            trader, "signed_request_json", MagicMock(side_effect=[v2_resp(5), v2_resp(5)]),
        )
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, *readings,
        ))
        assert _execute_one(client, make_spec()).status == "executed"
        assert trader._V2_NO_MAPPING_DISPROVEN is False
        # Only a -5 read on the NO leg's own market, TICK-B, confirms the
        # mapping; an unknown reading leaves it unconfirmed
        assert trader._V2_NO_MAPPING_CONFIRMED is confirmed

    @pytest.mark.parametrize("confirmed", [False, True], ids=["unverified", "also-confirmed"])
    def test_a_no_fill_after_another_pairs_disproof_stops_before_the_yes_leg(
        self, monkeypatch, caplog, confirmed,
    ):
        # This pair was already past the stop when another pair disproved the
        # mapping (the latch is set while its NO leg is in flight). That
        # cannot happen through execute_trades, which runs pairs one at a time
        # until the mapping is verified; it guards a caller that does not. The
        # disproof outweighs a confirmation from yet another pair.
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_CONFIRMED", confirmed)
        bodies: list[dict] = []

        def post(client, method, path, body):
            bodies.append(body)
            monkeypatch.setattr(trader, "_V2_NO_MAPPING_DISPROVEN", True)
            return v2_resp(5)

        monkeypatch.setattr(trader, "signed_request_json", post)
        client = MagicMock(get_positions_without_preload_content=positions_seq(None, None))
        with caplog.at_level(logging.INFO, logger="root"):
            result = _execute_one(client, make_spec(pair_type="time_series"))
        assert result.status == "manual_review"
        assert "disproven earlier in this run" in result.error
        assert "TICK-B" in result.error          # the time-series NO leg's market
        # The NO leg only: no YES leg, and no unwind on the disproven mapping
        assert [b["side"] for b in bodies] == ["ask"]
        # The two baselines only: no mapping-check read
        assert client.get_positions_without_preload_content.call_count == 2
        assert any(
            r.levelno == logging.CRITICAL and "earlier in this run" in r.getMessage()
            for r in caplog.records
        )

    def test_a_dry_run_is_unaffected_by_the_latch(self, monkeypatch):
        # A dry run never reaches _execute_one, so the latch changes nothing
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_DISPROVEN", True)
        post = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", post)
        client = MagicMock()
        results = execute_trades(client, self._specs(3), dry_run=True)
        assert [r.status for r in results] == ["simulated"] * 3
        post.assert_not_called()
        client.get_positions_without_preload_content.assert_not_called()

    def test_which_states_run_pairs_one_at_a_time(self, monkeypatch):
        assert trader._v2_mapping_unverified() is True
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_CONFIRMED", True)
        assert trader._v2_mapping_unverified() is False
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_CONFIRMED", False)
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_DISPROVEN", True)
        assert trader._v2_mapping_unverified() is False


def make_add_on_spec(
    x: int = 10, held: float = 30.0, sides: tuple | None = None,
) -> MagicMock:
    """
    A spec that adds to a held pair, built on make_spec.

    A time-series pair (NO on TICK-B, YES on TICK-A) of x contracts a side,
    adding by default to a held pair of `held` contracts a side: NO held on
    TICK-B (reads -held) and YES held on TICK-A (reads +held), exactly the
    two legs the spec buys.

    Args:
        x (int): This pair's contracts a side.
        held (float): The contracts held on each market.
        sides (tuple | None): The held pair's (ticker, side) pairs; None holds
            exactly what the spec buys.

    Returns:
        MagicMock: The spec, its pair carrying a real scanner.HeldPair.
    """
    spec = make_spec(x=x)
    no_leg, yes_leg = _ordered_legs(spec)
    if sides is None:
        sides = ((no_leg.market.ticker, "no"), (yes_leg.market.ticker, "yes"))
    spec.pair.held = HeldPair(
        sides=tuple(sorted(sides)), count=held, cost_dollars=18.9,
        value_dollars=18.0, fees_dollars=0.9,
    )
    return spec


# What a time-series add-on's alerts say about the NO market's earlier holding
_HELD_NO_NOTE = (
    " Before this pair the account already held 30 NO contracts (position -30) on"
    " TICK-B. Those are not this pair's: close only this pair's contracts and leave"
    " those alone."
)
# What they say to do with that market after a disproof
_RESTORE_NO = (
    "put the position on TICK-B back to 30 NO contracts (-30) by hand in the Kalshi UI"
    " (that is what the account held there before this pair; do not close it to 0)"
)


class TestAddOnRollbacksTouchOnlyTheNewTrade:
    """A pair that adds to a held pair (30 held a side: NO on TICK-B, YES on
    TICK-A) and buys 10 more a side. Every unwind is this pair's 10 NO
    contracts, reduce-only, sent only after this pair's NO fill is confirmed,
    so the 30 held before are never closed; every alert about a position the
    pair may have moved names that earlier holding, and a disproof says to
    put the position back to it, never to flatten it (that would close the
    30 too). Every TradeResult.error is what an ordinary pair gets."""

    @pytest.fixture(autouse=True)
    def _use_v2(self, v2_mapping_confirmed, monkeypatch):
        """The NO-leg mapping is already confirmed, and pauses take no time."""
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    @staticmethod
    def _criticals(caplog) -> list[str]:
        """Every CRITICAL line logged."""
        return [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]

    def test_a_killed_yes_leg_unwinds_only_this_pairs_contracts(self, post, caplog):
        """Pins that a killed YES leg's unwind is this pair's 10 NO contracts,
        reduce-only, sized from the order and never from a position read, so
        the 30 held before on TICK-B stay open."""
        post.side_effect = [v2_resp(10, 10), fok_kill_error(), v2_resp(10, 10)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -30), ("TICK-A", 30),
        ))
        with caplog.at_level(logging.INFO):
            result = _execute_one(client, make_add_on_spec())
        assert result.status == "rolled_back"
        assert result.error == "YES leg FoK not filled: status=canceled"
        # One unwind, of this pair's 10 NO contracts: the account goes from
        # -40 back to -30, the held pair untouched
        assert post.call_count == 3
        unwind = post.call_args_list[2].kwargs["body"]
        assert (unwind["ticker"], unwind["side"], unwind["count"]) == ("TICK-B", "bid", "10.00")
        assert unwind["reduce_only"] is True
        assert unwind["time_in_force"] == "immediate_or_cancel"
        # No position read after the two baselines: the unwind's size is
        # never read off the account
        assert client.get_positions_without_preload_content.call_count == 2
        assert self._criticals(caplog) == []

    @pytest.mark.parametrize(
        "site",
        [
            # The YES leg is killed after the NO leg filled
            "killed-yes",
            # The NO POST raises after its fill: -30 -> -40, exactly this pair's 10
            "ambiguous-no",
        ],
    )
    @pytest.mark.parametrize(
        "replies, head, tail, error_tail, counts",
        [
            pytest.param(
                (v2_resp(4, 10), v2_resp(0, 6)), "ROLLBACK FAILED for 'test pair' —"
                " ORPHANED POSITION: two unwinds closed 4 of the 10 NO contracts",
                " Manual review required.",
                "; 6 of 10 NO contracts still open", ["10.00", "6.00"], id="partial",
            ),
            pytest.param(
                (ConnectionError("reset"),), "ROLLBACK FAILED for 'test pair' — ORPHANED"
                " POSITION: up to 10 NO contracts on TICK-B",
                " Manual review required. Error: ConnectionError: reset",
                "; rollback error: ConnectionError: reset", ["10.00"], id="unknown",
            ),
            pytest.param(
                (v2_resp(0, 10), v2_resp(0, 10)), "ROLLBACK FAILED for 'test pair' —"
                " ORPHANED POSITION: two unwinds closed 0 of the 10 NO contracts",
                " Manual review required.",
                "; 10 of 10 NO contracts still open", ["10.00", "10.00"], id="zero-fill",
            ),
        ],
    )
    def test_every_orphan_alert_names_the_earlier_holding(
        self, post, caplog, site, replies, head, tail, error_tail, counts,
    ):
        """Pins that every ORPHANED alert, from both places that unwind a NO
        leg, names the earlier holding just before "Manual review required",
        so a person unwinding this pair's 10 contracts never touches the 30
        held."""
        if site == "killed-yes":
            post.side_effect = [v2_resp(10, 10), fok_kill_error(), *replies]
            readings = (("TICK-B", -30), ("TICK-A", 30))
        else:
            post.side_effect = [TimeoutError("timeout"), *replies]
            readings = (("TICK-B", -30), ("TICK-A", 30), ("TICK-B", -40))
        client = MagicMock(get_positions_without_preload_content=positions_seq(*readings))
        with caplog.at_level(logging.CRITICAL):
            result = _execute_one(client, make_add_on_spec())
        assert result.status == "rollback_failed"
        assert result.error.endswith(error_tail)
        (alert,) = [line for line in self._criticals(caplog) if "ORPHANED POSITION" in line]
        assert alert.startswith(head)
        # The earlier holding is named just before "Manual review required"
        assert _HELD_NO_NOTE + tail in alert
        assert "flatten" not in alert
        # The unwinds are the last orders sent: this pair's 10, then the rest
        # its reply named, never more than the 10 together
        unwinds = post.call_args_list[-len(counts):]
        assert [call.kwargs["body"]["count"] for call in unwinds] == counts
        assert all(call.kwargs["body"]["reduce_only"] is True for call in unwinds)
        assert post.call_count == len(counts) + (2 if site == "killed-yes" else 1)

    @pytest.mark.parametrize(
        "replies",
        [(v2_resp(4, 10), v2_resp(0, 6)), (ConnectionError("reset"),),
         (v2_resp(0, 10), v2_resp(0, 10))],
        ids=["partial", "unknown", "zero-fill"],
    )
    def test_the_error_is_what_an_ordinary_pair_gets(self, post, caplog, replies):
        # Only the alerts name the earlier holding: the result's error, which
        # the trade log and the run result record, is unchanged
        errors = []
        for spec, baselines in ((make_add_on_spec(), (("TICK-B", -30), ("TICK-A", 30))),
                                (make_spec(x=10, pair_type="time_series"), (None, None))):
            post.reset_mock()
            post.side_effect = [v2_resp(10, 10), fok_kill_error(), *replies]
            client = MagicMock(get_positions_without_preload_content=positions_seq(*baselines))
            errors.append(_execute_one(client, spec).error)
        assert errors[0] == errors[1]

    def test_a_flat_start_alert_is_unchanged(self, post, caplog):
        # An ordinary pair on markets the account did not hold gets the alert
        # it always had, with nothing added
        post.side_effect = [v2_resp(10, 10), fok_kill_error(), v2_resp(0, 10), v2_resp(0, 10)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(None, None))
        with caplog.at_level(logging.CRITICAL):
            _execute_one(client, make_spec(x=10, pair_type="time_series"))
        assert self._criticals(caplog) == [
            "ROLLBACK FAILED for 'test pair' — ORPHANED POSITION: two unwinds closed 0 of"
            " the 10 NO contracts this pair bought on TICK-B (the first 0, the second 0 of"
            " the 10 left), so 10 of them are still open (an immediate-or-cancel order"
            " leaves nothing resting) — check the account. Manual review required."
        ]

    def test_a_disproof_names_the_holding_to_restore(self, post, caplog, monkeypatch):
        # The first NO fill of the process moves the position +10 (the ask
        # closed 10 held NO rather than opening 10 more): a disproof. The
        # remedy brings TICK-B back to -30; flattening would close the 30 too
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_CONFIRMED", False)
        post.side_effect = [v2_resp(10, 10)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -30), ("TICK-A", 30), ("TICK-B", -20),
        ))
        with caplog.at_level(logging.INFO):
            result = _execute_one(client, make_add_on_spec())
        assert result.status == "manual_review"
        assert result.error == (
            "V2 NO-leg mapping disproven: position delta 10.0 after the NO-leg fill on"
            " TICK-B, expected -10; YES leg not submitted and NO leg not unwound"
        )
        assert_disproof_names_the_remedy(caplog, _RESTORE_NO)
        assert "flatten" not in self._criticals(caplog)[0]
        assert post.call_count == 1

    def test_the_ambiguous_no_leg_stop_names_the_holding_to_restore(
        self, post, caplog, monkeypatch,
    ):
        # The NO POST raises and the position moved +10, which a NO buy
        # cannot do: the run stops, and the CRITICAL says to bring TICK-B
        # back to -30
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_CONFIRMED", False)
        post.side_effect = [ConnectionError("reset after the fill")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -30), ("TICK-A", 30), ("TICK-B", -20),
        ))
        with caplog.at_level(logging.CRITICAL):
            result = _execute_one(client, make_add_on_spec())
        assert result.status == "manual_review"
        assert result.error == (
            "NO leg ambiguous, delta=10.0: ConnectionError: reset after the fill;"
            " V2 NO-leg mapping treated as disproven, rest of run stopped"
        )
        (stop,) = self._criticals(caplog)
        assert (" close an unrelated holding." + _HELD_NO_NOTE
                + " Manual review required: ConnectionError:") in stop
        assert f"Stop the bot and {_RESTORE_NO}. To stop the bot, " in stop
        assert "flatten" not in stop
        assert post.call_count == 1
        assert trader._V2_NO_MAPPING_DISPROVEN is True

    def test_an_ambiguous_no_leg_that_did_not_fill_sends_nothing_more(self, post):
        # The NO POST raises and the position reads -30 after it and after
        # every pause: no fill, so no unwind — the 30 held before are left alone
        post.side_effect = [TimeoutError("timeout")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -30), ("TICK-A", 30), *[("TICK-B", -30)] * (1 + len(PAUSES)),
        ))
        result = _execute_one(client, make_add_on_spec())
        assert result.status == "failed"
        assert result.error == "NO leg error: TimeoutError: timeout"
        assert post.call_count == 1

    def test_an_ambiguous_no_leg_that_filled_unwinds_only_this_pairs_contracts(self, post):
        # The NO POST raises after the fill (-30 -> -40): the unwind is this
        # pair's 10, bringing the account back to -30
        post.side_effect = [TimeoutError("timeout"), v2_resp(10, 10)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -30), ("TICK-A", 30), ("TICK-B", -40),
        ))
        result = _execute_one(client, make_add_on_spec())
        assert result.status == "rolled_back"
        unwind = post.call_args_list[1].kwargs["body"]
        assert (unwind["ticker"], unwind["count"], unwind["reduce_only"]) == (
            "TICK-B", "10.00", True)

    def test_an_unattributable_no_leg_names_the_earlier_holding(self, post, caplog):
        # Mapping confirmed, so an unexplained move is an unrelated trade:
        # manual review, nothing sent, and the alert names the holding
        post.side_effect = [TimeoutError("timeout")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -30), ("TICK-A", 30), ("TICK-B", -33),
        ))
        with caplog.at_level(logging.CRITICAL):
            result = _execute_one(client, make_add_on_spec())
        assert result.status == "manual_review"
        assert result.error == "NO leg ambiguous, delta=-3.0: TimeoutError: timeout"
        (alert,) = self._criticals(caplog)
        assert alert.endswith(
            " close an unrelated holding." + _HELD_NO_NOTE
            + " Manual review required: TimeoutError: timeout"
        )
        assert post.call_count == 1

    def test_the_yes_leg_manual_review_names_both_holdings(self, post, caplog):
        """Pins that the YES leg's "could NOT be attributed" alert names what
        both markets held before the pair, NO market first, so a person
        reviewing it undoes only this pair's contracts on each."""
        post.side_effect = [v2_resp(10, 10), TimeoutError("timeout")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -30), ("TICK-A", 30), ("TICK-A", 33),
        ))
        with caplog.at_level(logging.CRITICAL):
            result = _execute_one(client, make_add_on_spec())
        assert result.status == "manual_review"
        assert result.error == "YES leg ambiguous, delta=3.0: YES leg error: TimeoutError: timeout"
        (alert,) = self._criticals(caplog)
        assert alert.endswith(
            " real fill." + _HELD_NO_NOTE
            + " Before this pair the account already held 30 YES contracts (position 30)"
            " on TICK-A. Those are not this pair's: close only this pair's contracts and"
            " leave those alone."
            " Manual review required: YES leg error: TimeoutError: timeout"
        )
        # The NO leg is left in place: no unwind
        assert post.call_count == 2

    @pytest.mark.parametrize("before, remedy", [
        (-30.0, f"A human must {_RESTORE_NO}."),
        (0.0, "A human must flatten this account position too."),
        (None, "A human must flatten this account position too."),
        (float("nan"), "A human must flatten this account position too."),
    ], ids=["held", "flat", "unknown", "unreadable"])
    def test_a_fill_after_an_earlier_disproof_names_the_remedy(
        self, caplog, monkeypatch, before, remedy,
    ):
        # A NO leg that filled after another pair disproved the mapping: the
        # text is unchanged when the market was flat (or unknown), and names
        # the holding to restore when it was not
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_DISPROVEN", True)
        spec = make_add_on_spec()
        with caplog.at_level(logging.CRITICAL):
            outcome = trader._confirm_v2_no_mapping(MagicMock(), spec, _no_leg(spec), before)
        assert outcome.status == "manual_review"
        (alert,) = self._criticals(caplog)
        assert alert == (
            "V2 NO leg on TICK-B filled after the NO-leg mapping was disproven earlier in"
            f" this run — NOT submitting the YES leg and NOT auto-unwinding. {remedy}"
        )

    def test_the_worker_crash_names_the_held_count(self, monkeypatch, caplog):
        """Pins that an add-on whose worker raised says, in its CRITICAL only,
        that it adds to a held pair of 30 on each market, so a person undoes
        only what this pair added; the recorded error stays an ordinary pair's."""
        specs = [make_add_on_spec(), make_spec(title="ordinary")]
        specs[1].pair.market_a.ticker = "TICK-C"
        specs[1].pair.market_b.ticker = "TICK-D"

        def boom(client, spec):
            raise RuntimeError("boom")

        monkeypatch.setattr(trader, "_execute_one", boom)
        with caplog.at_level(logging.CRITICAL):
            results = execute_trades(MagicMock(), specs, dry_run=False)
        assert [r.status for r in results] == ["manual_review", "manual_review"]
        # The error, which the trade log records, is the same for both
        assert results[0].error == results[1].error == (
            "Unhandled exception in _execute_one: RuntimeError: boom")
        add_on, ordinary = self._criticals(caplog)
        assert add_on == (
            "Unhandled exception executing 'test pair' (A=TICK-A B=TICK-B) — fill state"
            " UNKNOWN (this pair adds to a held pair of 30 contracts on each market: check"
            " both positions and undo only what this pair added), manual review required:"
            " RuntimeError: boom"
        )
        assert ordinary == (
            "Unhandled exception executing 'ordinary' (A=TICK-C B=TICK-D) — fill state"
            " UNKNOWN, manual review required: RuntimeError: boom"
        )

    def test_the_disproof_names_what_an_unchecked_market_held(self, post, caplog, monkeypatch):
        # Pair 0 adds to a held pair and goes ahead unchecked (its mapping
        # check cannot read the account). Pair 1 then disproves the mapping,
        # and its CRITICAL names pair 0's market with what it held before
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_CONFIRMED", False)
        post.side_effect = [v2_resp(10, 10), v2_resp(10, 10), v2_resp(5)]
        first = make_add_on_spec()
        second = make_spec(title="second")
        second.pair.market_a.ticker = "TICK-C"
        second.pair.market_b.ticker = "TICK-D"
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -30), ("TICK-A", 30), RuntimeError("positions down"),
            None, None, ("TICK-D", 5),   # pair 1's NO leg is market_b, TICK-D
        ))
        assert _execute_one(client, first).status == "executed"
        assert trader._V2_UNCHECKED_NO_LEGS == ["TICK-B"]
        assert trader._V2_UNCHECKED_BASELINES == {"TICK-B": -30.0}
        with caplog.at_level(logging.CRITICAL):
            assert _execute_one(client, second).status == "manual_review"
        (alert,) = self._criticals(caplog)
        # Pair 1's own market was flat, so its remedy is to flatten it
        assert_disproof_names_the_remedy(caplog)
        assert alert.endswith(
            " check the positions on TICK-B (held 30 NO contracts before that pair) too."
        )

    def test_a_failed_re_read_after_no_change_records_the_holding(self, post, monkeypatch):
        """Pins the mapping check's second way of letting a pair go ahead
        unchecked (its first reading unchanged, then a re-read that fails):
        the NO market's holding before the pair is recorded beside its
        ticker, so a later disproof names that holding too."""
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_CONFIRMED", False)
        post.side_effect = [v2_resp(10, 10), v2_resp(10, 10)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -30), ("TICK-A", 30), ("TICK-B", -30), RuntimeError("positions down"),
        ))
        assert _execute_one(client, make_add_on_spec()).status == "executed"
        assert trader._V2_UNCHECKED_NO_LEGS == ["TICK-B"]
        assert trader._V2_UNCHECKED_BASELINES == {"TICK-B": -30.0}

    def test_an_unchecked_market_that_was_flat_is_named_bare(self):
        # Only a holding that was not zero, and was read as a number, is
        # recorded beside the ticker
        trader._note_unchecked_no_leg("TICK-X", 0.0)
        trader._note_unchecked_no_leg("TICK-Y", None)
        trader._note_unchecked_no_leg("TICK-W", float("nan"))
        trader._note_unchecked_no_leg("TICK-Z", 12.0)
        assert trader._V2_UNCHECKED_NO_LEGS == ["TICK-X", "TICK-Y", "TICK-W", "TICK-Z"]
        assert trader._V2_UNCHECKED_BASELINES == {"TICK-Z": 12.0}
        assert trader._stop_run_on_v2_mapping_disproof() == (
            " Earlier pairs of this run went ahead after their NO-leg fill could not be"
            " checked, so they rest on the same mapping: check the positions on TICK-X,"
            " TICK-Y, TICK-W, TICK-Z (held 12 YES contracts before that pair) too."
        )


class TestAddOnIsSentOnlyOntoItsPair:
    """The order-time check of an add-on (_add_on_mismatch). Just before the
    NO leg is sent, each leg must buy the side held on its market and both
    positions must still read the held count (-30 on the market held NO, +30
    on the market held YES); otherwise nothing is sent — no POST, no pacer
    place — and the pair is "failed". A position that could not be read is
    refused before this check, as for any pair
    (TestAPairIsSentOnlyWithBothStartingPositions). An ordinary pair never
    reaches the refusal."""

    @pytest.fixture(autouse=True)
    def _use_v2(self, v2_mapping_confirmed):
        """The NO-leg mapping is already confirmed, as on a second trade."""

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    @pytest.fixture
    def pacer(self, monkeypatch):
        """The shared write pacer, wrapped so every place taken is counted."""
        spy = MagicMock(wraps=trader._ORDER_WRITE_PACER)
        monkeypatch.setattr(trader, "_ORDER_WRITE_PACER", spy)
        return spy

    @pytest.mark.parametrize(
        "spec_args, baselines, reason",
        [
            pytest.param({}, (("TICK-B", -20), ("TICK-A", 30)),
                         "TICK-B now holds 20 NO contracts; the held pair had 30 NO"
                         " contracts", id="no-part-closed"),
            pytest.param({}, (("TICK-B", 30), ("TICK-A", 30)),
                         "TICK-B now holds 30 YES contracts; the held pair had 30 NO"
                         " contracts", id="no-flipped"),
            pytest.param({}, (("TICK-B", -30), None),
                         "TICK-A now holds nothing; the held pair had 30 YES contracts",
                         id="yes-closed"),
            pytest.param({}, (("TICK-B", -30), ("TICK-A", 40)),
                         "TICK-A now holds 40 YES contracts; the held pair had 30 YES"
                         " contracts", id="yes-grown"),
            # The held pair holds NO on TICK-A and YES on TICK-B: this pair
            # would buy the other way round
            pytest.param({"sides": (("TICK-A", "no"), ("TICK-B", "yes"))},
                         (("TICK-B", 30), ("TICK-A", -30)),
                         "the account does not hold NO on TICK-B", id="other-way-round"),
            # A held pair on other markets entirely
            pytest.param({"sides": (("TICK-C", "yes"), ("TICK-D", "no"))},
                         (("TICK-B", -30), ("TICK-A", 30)),
                         "the account does not hold NO on TICK-B", id="other-markets"),
            # The NO side matches, the YES leg is on a market held NO too
            pytest.param({"sides": (("TICK-A", "no"), ("TICK-B", "no"))},
                         (("TICK-B", -30), ("TICK-A", -30)),
                         "the account does not hold YES on TICK-A", id="yes-side-wrong"),
        ],
    )
    def test_a_changed_held_pair_sends_nothing(
        self, post, pacer, caplog, spec_args, baselines, reason,
    ):
        """Pins that an add-on whose held pair no longer matches (a side or a
        count) sends nothing at all: no POST and no pacer place, one WARNING
        and a "failed" result naming the reason, so no order can land on a
        changed position."""
        client = MagicMock(get_positions_without_preload_content=positions_seq(*baselines))
        with caplog.at_level(logging.WARNING):
            result = _execute_one(client, make_add_on_spec(**spec_args))
        assert result.status == "failed"
        assert result.error == (
            f"not sent: this does not match the held pair it adds to ({reason}); nothing"
            " submitted")
        # Nothing sent and no pacer place taken
        post.assert_not_called()
        assert pacer.acquire_with_hold.call_count == 0
        assert pacer.acquire_hedge.call_count == 0
        assert pacer.acquire.call_count == 0
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert (f"Not sending 'test pair' (A=TICK-A B=TICK-B): it adds to a pair the account"
                f" holds, but {reason}. Nothing was sent.") in warnings

    @pytest.mark.parametrize(
        "baselines, ticker",
        [
            pytest.param((RuntimeError("down"), ("TICK-A", 30)), "TICK-B", id="no-read-fails"),
            pytest.param((("TICK-B", -30), RuntimeError("down")), "TICK-A", id="yes-read-fails"),
            # A reading that is not a finite number ("nan" or "inf" in the
            # listing's position_fp) is as unread as a failed one
            pytest.param((("TICK-B", float("nan")), ("TICK-A", 30)), "TICK-B", id="no-reads-nan"),
            pytest.param((("TICK-B", -30), ("TICK-A", float("nan"))), "TICK-A", id="yes-reads-nan"),
            pytest.param((("TICK-B", float("-inf")), ("TICK-A", 30)), "TICK-B", id="no-reads-inf"),
            pytest.param((("TICK-B", -30), ("TICK-A", float("inf"))), "TICK-A", id="yes-reads-inf"),
        ],
    )
    def test_an_unread_position_sends_nothing_before_the_held_pair_check(
        self, post, pacer, caplog, baselines, ticker,
    ):
        """Pins that an add-on whose starting position on either market could
        not be read sends nothing, as any pair does: no POST and no pacer
        place, and a "failed" result that names the unread market. The
        starting-position refusal comes first, so its words are the ones
        given, not the held-pair check's."""
        client = MagicMock(get_positions_without_preload_content=positions_seq(*baselines))
        with caplog.at_level(logging.WARNING):
            result = _execute_one(client, make_add_on_spec())
        assert result.status == "failed"
        assert result.error == (
            f"not sent: the position on {ticker} could not be read before the pair;"
            " nothing submitted")
        post.assert_not_called()
        assert pacer.acquire_with_hold.call_count == 0
        assert pacer.acquire_hedge.call_count == 0
        assert pacer.acquire.call_count == 0
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert (f"Not sending 'test pair' (A=TICK-A B=TICK-B): the position on {ticker}"
                " could not be read before the pair. Nothing was sent.") in warnings
        assert not any("it adds to a pair the account holds" in w for w in warnings)

    def test_an_exact_match_is_sent_as_usual(self, post, pacer):
        """Pins that an add-on whose held pair still matches exactly is sent
        like any pair (NO leg first, holding a place for the YES leg), so the
        check refuses only a real mismatch."""
        spec = make_add_on_spec()
        no_leg, yes_leg = _ordered_legs(spec)
        post.side_effect = [v2_resp(10, 10), v2_resp(10, 10)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            (no_leg.market.ticker, -30), (yes_leg.market.ticker, 30),
        ))
        result = _execute_one(client, spec)
        assert result.status == "executed"
        bodies = [c.kwargs["body"] for c in post.call_args_list]
        assert [(b["ticker"], b["side"], b["count"]) for b in bodies] == [
            (no_leg.market.ticker, "ask", "10.00"), (yes_leg.market.ticker, "bid", "10.00")]
        # The NO leg's place, held for the YES leg
        assert pacer.acquire_with_hold.call_count == 1

    @pytest.mark.parametrize("sides, before, reason", [
        # NO held on TICK-B alone (its partner paid out); TICK-A is new and
        # must still hold nothing
        ((("TICK-B", "no"),), (-30.0, 5.0),
         "TICK-A now holds 5 YES contracts; it was not held"),
        ((("TICK-B", "no"),), (-20.0, 0.0),
         "TICK-B now holds 20 NO contracts; the held pair had 30 NO contracts"),
        ((("TICK-B", "no"),), (-30.0, None), "the position on TICK-A could not be read"),
        # YES held on TICK-B: this pair would buy NO there
        ((("TICK-B", "yes"),), (30.0, 0.0), "the account does not hold NO on TICK-B"),
        # Held on a market this pair does not buy at all
        ((("TICK-C", "no"),), (0.0, 0.0), "the pair does not buy the held market TICK-C"),
    ], ids=["new-market-not-flat", "held-changed", "new-market-unread", "other-side",
            "other-market"])
    def test_a_lone_leg_add_on_is_refused_unless_it_still_matches(self, sides, before, reason):
        spec = make_add_on_spec(sides=sides)
        no_leg, yes_leg = _ordered_legs(spec)
        assert trader._add_on_mismatch(spec, no_leg, yes_leg, *before) == reason

    def test_a_lone_leg_add_on_that_still_matches_is_sent(self, post, pacer):
        # NO held on TICK-B alone, TICK-A flat: sent like any pair
        spec = make_add_on_spec(sides=(("TICK-B", "no"),))
        no_leg, yes_leg = _ordered_legs(spec)
        assert trader._add_on_mismatch(spec, no_leg, yes_leg, -30.0, 0.0) is None
        post.side_effect = [v2_resp(10, 10), v2_resp(10, 10)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -30), None))
        assert _execute_one(client, spec).status == "executed"
        assert [c.kwargs["body"]["ticker"] for c in post.call_args_list] == ["TICK-B", "TICK-A"]

    def test_an_ordinary_pair_is_never_refused(self):
        # Not an add-on: whatever the positions read, the check has nothing
        # to say
        spec = make_spec(x=10, pair_type="time_series")
        no_leg, yes_leg = _ordered_legs(spec)
        for before in ((None, None), (-7.0, 3.0), (0.0, 0.0), (float("nan"), None)):
            assert trader._add_on_mismatch(spec, no_leg, yes_leg, *before) is None

    @pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
    def test_a_reading_that_is_not_a_number_is_refused(self, bad):
        """Pins that a position reading that is not a finite number, on
        either market, is refused as unread: NaN compares unequal to
        everything, so the count test alone would let it through."""
        spec = make_add_on_spec()
        no_leg, yes_leg = _ordered_legs(spec)
        assert trader._add_on_mismatch(spec, no_leg, yes_leg, bad, 30.0) == (
            "the position on TICK-B could not be read")
        assert trader._add_on_mismatch(spec, no_leg, yes_leg, -30.0, bad) == (
            "the position on TICK-A could not be read")

    def test_the_check_runs_after_the_disproven_latch(self, post, monkeypatch):
        # A disproof earlier in the run stops the pair first of all: no
        # position is read, so the add-on check never runs
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_DISPROVEN", True)
        client = MagicMock()
        result = _execute_one(client, make_add_on_spec())
        assert result.status == "failed"
        assert result.error.startswith("NO leg not sent: V2 NO-leg mapping disproven")
        client.get_positions_without_preload_content.assert_not_called()
        post.assert_not_called()

    def test_ast_the_check_sits_between_the_baselines_and_the_no_leg(self):
        # By the syntax tree: _execute_legs calls _add_on_mismatch once,
        # after both baseline reads and before its first order submission,
        # and the check reads the held pair only through scanner.pair_held
        tree = ast.parse(textwrap.dedent(inspect.getsource(trader._execute_legs)))
        lines: dict[str, list[int]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                lines.setdefault(node.func.id, []).append(node.lineno)
        (check,) = lines["_add_on_mismatch"]
        assert len(lines["_position_count"]) >= 2
        assert sorted(lines["_position_count"])[1] < check < min(lines["_submit_order_v2"])
        mismatch = ast.parse(textwrap.dedent(inspect.getsource(trader._add_on_mismatch)))
        assert any(isinstance(n, ast.Call) and getattr(n.func, "id", None) == "pair_held"
                   for n in ast.walk(mismatch))

    def test_the_dry_run_line_names_the_held_count(self, caplog):
        """Pins that a dry run's line for an add-on ends "| adds to 30 held",
        and an ordinary pair's line carries no such marker."""
        specs = [make_add_on_spec(), make_spec()]
        for spec in specs:
            spec.total_cost_with_fees = 3.78
            spec.min_payoff = 1.50
        with caplog.at_level(logging.INFO):
            execute_trades(MagicMock(), specs, dry_run=True)
        lines = [r.getMessage() for r in caplog.records if "[DRY RUN]" in r.getMessage()]
        assert lines[0].endswith(" | adds to 30 held")
        assert "adds to" not in lines[1]


class TestAPairIsSentOnlyWithBothStartingPositions:
    """_execute_one sends a pair only when both markets' starting positions
    were read as finite numbers (SW-13). An unclear order outcome is judged
    by how the position changed from them, so with one unread a NO leg whose
    reply was lost could never be judged and would be left for a person. A
    read that failed (after its retries) or a reading that is not a finite
    number ends the pair "failed" with nothing sent: no POST, no pacer place,
    and one WARNING that names the market. make_spec's NO leg is on TICK-B,
    read and checked first, so an unread TICK-B is refused without reading
    TICK-A; its YES leg is on TICK-A."""

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    @pytest.fixture
    def pacer(self, monkeypatch):
        """The shared write pacer, wrapped so every place taken is counted."""
        spy = MagicMock(wraps=trader._ORDER_WRITE_PACER)
        monkeypatch.setattr(trader, "_ORDER_WRITE_PACER", spy)
        return spy

    @staticmethod
    def _assert_nothing_sent(post, pacer) -> None:
        """No order POST and no place on the write pacer."""
        post.assert_not_called()
        assert pacer.acquire_with_hold.call_count == 0
        assert pacer.acquire_hedge.call_count == 0
        assert pacer.acquire.call_count == 0

    @staticmethod
    def _raw_positions(*rows: dict) -> SimpleNamespace:
        """A raw get_positions reply carrying exactly these rows, as sent."""
        payload = {"market_positions": list(rows), "cursor": None}
        return SimpleNamespace(status=200, data=json.dumps(payload).encode("utf-8"))

    @pytest.mark.parametrize(
        "baselines, ticker, reads",
        [
            pytest.param((RuntimeError("down"), None), "TICK-B", 1, id="no-leg-unread"),
            pytest.param((None, RuntimeError("down")), "TICK-A", 2, id="yes-leg-unread"),
            pytest.param((("TICK-B", float("nan")), None), "TICK-B", 1, id="no-leg-nan"),
            pytest.param((None, ("TICK-A", float("nan"))), "TICK-A", 2, id="yes-leg-nan"),
            pytest.param((None, ("TICK-A", float("inf"))), "TICK-A", 2, id="yes-leg-inf"),
            pytest.param((("TICK-B", float("-inf")), None), "TICK-B", 1, id="no-leg-minus-inf"),
        ],
    )
    def test_an_unread_starting_position_sends_nothing(
        self, post, pacer, caplog, baselines, ticker, reads,
    ):
        client = MagicMock(get_positions_without_preload_content=positions_seq(*baselines))
        with caplog.at_level(logging.WARNING):
            result = _execute_one(client, make_spec())
        assert result.status == "failed"
        assert result.error == (
            f"not sent: the position on {ticker} could not be read before the pair;"
            " nothing submitted")
        self._assert_nothing_sent(post, pacer)
        # An unread NO-leg start is refused before the YES leg's market is
        # read; nothing is read after the refusal
        assert client.get_positions_without_preload_content.call_count == reads
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert (f"Not sending 'test pair' (A=TICK-A B=TICK-B): the position on {ticker}"
                " could not be read before the pair. Nothing was sent.") in warnings

    _UNTELLING_ROWS = [
        pytest.param(({"ticker": "TICK-B", "position_fp": True},), id="json-true"),
        pytest.param(({"ticker": "TICK-B", "position_fp": False},), id="json-false"),
        pytest.param(({"ticker": "TICK-B", "position_fp": "-5"},
                      {"ticker": "TICK-B", "position_fp": "-30"}), id="two-rows"),
    ]

    @pytest.mark.parametrize("rows", _UNTELLING_ROWS)
    def test_a_reply_that_does_not_tell_the_position_is_unread(self, post, pacer, rows):
        # A count sent as a JSON true or false, or the market listed on two
        # rows, tells no position: the starting read gives up at once (it is
        # not a network failure, so it is not tried again) and the pair is
        # refused
        client = MagicMock(get_positions_without_preload_content=MagicMock(
            return_value=self._raw_positions(*rows)))
        with patch.object(_http.time, "sleep") as sleep:
            result = _execute_one(client, make_spec())
        assert result.status == "failed"
        assert result.error == (
            "not sent: the position on TICK-B could not be read before the pair;"
            " nothing submitted")
        self._assert_nothing_sent(post, pacer)
        assert client.get_positions_without_preload_content.call_count == 1
        sleep.assert_not_called()

    @pytest.mark.parametrize("rows", _UNTELLING_ROWS)
    def test_such_a_reply_after_the_no_leg_leaves_it_unknown(self, post, rows):
        # The NO leg's POST raises and the read after it gets such a reply:
        # the change cannot be worked out, so manual_review with no unwind,
        # and no disproof of the mapping either
        post.side_effect = [TimeoutError("timeout")]
        replies = iter([positions_resp(), positions_resp()])
        # Both starting reads flat, then such a reply to every read after
        client = MagicMock(get_positions_without_preload_content=MagicMock(
            side_effect=lambda **kwargs: next(replies, None) or self._raw_positions(*rows)))
        with patch.object(trader.time, "sleep"):
            result = _execute_one(client, make_spec())
        assert result.status == "manual_review"
        assert result.error.startswith("NO leg ambiguous, delta=None:")
        assert post.call_count == 1
        assert trader._V2_NO_MAPPING_DISPROVEN is False

    def test_the_v2_mapping_check_is_left_armed(self, post, pacer):
        # A pair that sent nothing settles nothing about the NO-leg mapping
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            RuntimeError("down"), None))
        assert _execute_one(client, make_spec()).status == "failed"
        assert trader._V2_NO_MAPPING_CONFIRMED is False
        assert trader._V2_NO_MAPPING_DISPROVEN is False

    def test_a_held_position_that_reads_as_a_number_is_sent(self, post, v2_mapping_confirmed):
        # Only an unread position refuses a pair: a market the account
        # already holds reads as a finite number and the pair goes out as usual
        post.side_effect = [v2_resp(5), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -12), ("TICK-A", 7)))
        assert _execute_one(client, make_spec()).status == "executed"
        assert post.call_count == 2

    def test_a_dns_outage_that_outlasts_the_retries_sends_nothing(self, post, pacer, monkeypatch):
        # End to end through the retried read: Kalshi's name cannot be looked
        # up for every try of the NO leg's starting read (urllib3 raises
        # MaxRetryError from NameResolutionError). The pair is refused there,
        # without reading the YES leg's market, so it can never go out on a
        # network that recovers just after, with its starting position unknown.
        host = urlsplit(config.PROD_URL).hostname

        def dns_failure() -> MaxRetryError:
            lookup = socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided")
            try:
                try:
                    raise lookup
                except socket.gaierror as exc:
                    raise NameResolutionError(host, None, exc) from exc
            except NameResolutionError as resolution:
                try:
                    raise MaxRetryError(None, "/trade-api/v2/portfolio/positions",
                                        resolution) from resolution
                except MaxRetryError as gave_up:
                    return gave_up

        reads: list[str] = []

        def read_position(client, ticker):
            reads.append(ticker)
            if len(reads) <= _http._MAX_ATTEMPTS:
                raise dns_failure()
            return 0.0

        monkeypatch.setattr(trader, "_read_position", read_position)
        with patch.object(_http.time, "sleep") as sleep:
            result = _execute_one(MagicMock(), make_spec())
        # Every try of the NO leg's read, with its pauses, and no other read
        assert reads == ["TICK-B"] * _http._MAX_ATTEMPTS
        assert sleep.call_count == _http._MAX_ATTEMPTS - 1
        assert result.status == "failed"
        assert result.error == (
            "not sent: the position on TICK-B could not be read before the pair;"
            " nothing submitted")
        self._assert_nothing_sent(post, pacer)

    def test_ast_each_refusal_follows_its_read_and_precedes_every_other_step(self):
        # By the syntax tree: each `if _position_unread(x): return ...` in
        # _execute_legs comes after the _position_count read that set x, and
        # before the add-on check and the first order submission; the NO
        # leg's refusal also comes before the YES leg's read
        tree = ast.parse(textwrap.dedent(inspect.getsource(trader._execute_legs)))
        calls: dict[str, list[int]] = {}
        reads: dict[str, int] = {}
        refusals: dict[str, int] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                calls.setdefault(node.func.id, []).append(node.lineno)
            if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                    and getattr(node.value.func, "id", None) == "_position_count"):
                (target,) = node.targets
                reads[target.id] = node.lineno
            if (isinstance(node, ast.If) and isinstance(node.test, ast.Call)
                    and getattr(node.test.func, "id", None) == "_position_unread"
                    and any(isinstance(n, ast.Return) for n in node.body)):
                (arg,) = node.test.args
                refusals[arg.id] = node.lineno
        assert set(refusals) == {"before_no", "before_yes"}
        first_other_step = min(min(calls["_add_on_mismatch"]), min(calls["_submit_order_v2"]))
        for name, line in refusals.items():
            assert reads[name] < line < first_other_step
        assert refusals["before_no"] < reads["before_yes"]


class TestTheWriteFlags:
    """_PairWrites.sent and _SaleWrites.sent turn True only once a place on
    the write pacer has been given, and the order's POST follows at once; a
    place that was never given (the pacer raised) leaves them False."""

    def test_a_pair_starts_with_nothing_sent(self):
        assert trader._PairWrites(MagicMock()).sent is False

    def test_a_hedge_place_alone_counts_as_sent(self):
        # With no held place (no NO leg's place taken), hedge() takes the
        # hedge lane, and an order follows it
        pacer = MagicMock()
        pacer.acquire_hedge.return_value = 0.25
        writes = trader._PairWrites(pacer)
        assert writes.hedge() == 0.25
        assert writes.sent is True
        pacer.acquire_with_hold.assert_not_called()

    def test_an_opening_place_never_given_sends_nothing(self):
        pacer = MagicMock()
        pacer.acquire_with_hold.side_effect = RuntimeError("pacer broke")
        writes = trader._PairWrites(pacer)
        with pytest.raises(RuntimeError):
            writes.opening()
        assert writes.sent is False

    def test_an_opening_place_given_counts_as_sent(self):
        pacer = MagicMock()
        pacer.acquire_with_hold.return_value = (0.5, MagicMock())
        writes = trader._PairWrites(pacer)
        assert writes.opening() == 0.5
        assert writes.sent is True

    def test_a_sale_place_never_given_sends_nothing(self):
        pacer = MagicMock()
        pacer.acquire.side_effect = RuntimeError("pacer broke")
        writes = trader._SaleWrites(pacer)
        assert writes.sent is False
        with pytest.raises(RuntimeError):
            writes.take()
        assert writes.sent is False

    def test_a_sale_place_given_counts_as_sent(self):
        pacer = MagicMock()
        pacer.acquire.return_value = 0.125
        writes = trader._SaleWrites(pacer)
        assert writes.take() == 0.125
        assert writes.sent is True


class TestEachPairSaysWhetherItSent:
    """A pair's TradeResult says whether it sent an order (sent): True once
    any order of the pair took its place on the write pacer, which it does
    just before its POST, one whose POST raised included; False when the pair
    was stopped before its first order. _execute_one reads it off the pair's
    _PairWrites when the pair ends, so no path that ends a pair sets it, and
    a refusal added later reads "not sent" with nothing to remember. The
    defaults server's attention warning relies on it: a clean run clears the
    warning only when a pair or a sale it lists sent an order."""

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    @pytest.fixture
    def pacer(self, monkeypatch):
        """The shared write pacer, wrapped so every place taken is counted."""
        spy = MagicMock(wraps=trader._ORDER_WRITE_PACER)
        monkeypatch.setattr(trader, "_ORDER_WRITE_PACER", spy)
        return spy

    @pytest.fixture(autouse=True)
    def _no_pauses(self, monkeypatch):
        """The ledger re-reads' and the unwind follow-up's pauses, skipped."""
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)

    @staticmethod
    def _places(pacer) -> int:
        """Every place the pair took on the write pacer."""
        return (pacer.acquire_with_hold.call_count + pacer.acquire_hedge.call_count
                + pacer.acquire.call_count)

    @pytest.mark.parametrize(
        "replies, positions, status",
        [
            pytest.param([v2_resp(5), v2_resp(5)], None, "executed", id="executed"),
            # The NO leg's fill-or-kill order filled nothing: a 2xx reply
            # counting no fill, and Kalshi's HTTP 409 kill
            pytest.param([v2_resp(0)], None, "failed", id="no-leg-unfilled"),
            pytest.param([fok_kill_error()], None, "failed", id="no-leg-killed"),
            pytest.param([v2_resp(5), v2_resp(0), v2_resp(5)], None, "rolled_back",
                         id="rolled-back"),
            pytest.param([v2_resp(5), v2_resp(0), v2_resp(0), v2_resp(0)], None,
                         "rollback_failed", id="rollback-failed"),
            # The YES leg's POST raised and the read after it failed
            pytest.param([v2_resp(5), TimeoutError("timeout")],
                         (None, None, RuntimeError("lookup failed")), "manual_review",
                         id="manual-review"),
            # The NO leg's POST raised and the position never moved: the
            # order may have reached Kalshi, so it counts as sent
            pytest.param(TimeoutError("timeout"), None, "failed", id="no-post-raised"),
            pytest.param([v2_resp(5), TimeoutError("timeout")], (None, None, ("TICK-A", 5)),
                         "executed", id="yes-post-raised"),
        ],
    )
    def test_a_pair_that_took_a_place_for_an_order_says_it_sent(
        self, post, pacer, v2_mapping_confirmed, replies, positions, status,
    ):
        post.side_effect = replies
        client = (flat_positions_client() if positions is None else MagicMock(
            get_positions_without_preload_content=positions_seq(*positions)))
        result = _execute_one(client, make_spec())
        assert result.status == status
        assert result.sent is True
        assert post.call_count >= 1 and self._places(pacer) >= 1

    def test_a_pair_with_an_unread_starting_position_sent_nothing(self, post, pacer):
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            RuntimeError("down")))
        result = _execute_one(client, make_spec())
        assert (result.status, result.sent) == ("failed", False)
        assert result.error.startswith("not sent: the position on TICK-B")
        post.assert_not_called()
        assert self._places(pacer) == 0

    def test_an_add_on_that_no_longer_matches_its_held_pair_sent_nothing(
        self, post, pacer, v2_mapping_confirmed,
    ):
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -20), ("TICK-A", 30)))
        result = _execute_one(client, make_add_on_spec())
        assert (result.status, result.sent) == ("failed", False)
        assert result.error.startswith("not sent: this does not match the held pair")
        post.assert_not_called()
        assert self._places(pacer) == 0

    def test_a_pair_stopped_by_an_earlier_disproof_sent_nothing(
        self, post, pacer, monkeypatch,
    ):
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_DISPROVEN", True)
        result = _execute_one(flat_positions_client(), make_spec())
        assert (result.status, result.sent) == ("failed", False)
        assert result.error.startswith("NO leg not sent:")
        post.assert_not_called()
        assert self._places(pacer) == 0

    def test_execute_trades_keeps_each_pair_s_flag(self, post, v2_mapping_confirmed):
        # The first pair is sent and filled; the second adds to a held pair
        # that no longer matches, so it is stopped before its first order
        post.side_effect = [v2_resp(5), v2_resp(5)]
        sent_spec = make_spec(title="sent")
        refused = make_add_on_spec()
        refused.pair.market_a.ticker = "TICK-C"
        refused.pair.market_b.ticker = "TICK-D"
        readings = {"TICK-A": 0, "TICK-B": 0, "TICK-C": 30, "TICK-D": -20}
        client = MagicMock(get_positions_without_preload_content=MagicMock(
            side_effect=lambda **kw: positions_resp(kw["ticker"], readings[kw["ticker"]])))
        results = execute_trades(client, [sent_spec, refused], dry_run=False)
        assert [(r.status, r.sent) for r in results] == [("executed", True), ("failed", False)]

    def test_a_dry_run_pair_sent_nothing(self, post, pacer):
        [result] = execute_trades(MagicMock(), [make_spec()], dry_run=True)
        assert (result.status, result.sent) == ("simulated", False)
        post.assert_not_called()

    def test_a_pair_whose_worker_raised_counts_as_sent(self, monkeypatch):
        # What it sent before the raise is unknown, so it is not taken as
        # sending nothing
        def boom(client, spec):
            raise RuntimeError("boom")

        monkeypatch.setattr(trader, "_execute_one", boom)
        [result] = execute_trades(MagicMock(), [make_spec()], dry_run=False)
        assert (result.status, result.sent) == ("manual_review", True)

    def test_no_path_that_ends_a_pair_or_a_sale_sets_it_by_hand(self):
        # The flag is copied from the pacer places in one statement each in
        # _execute_one and _sell_one; nothing below them names it, so a new
        # refusal cannot forget it
        def assignments(fn) -> list[str]:
            tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
            return [ast.unparse(node) for node in ast.walk(tree)
                    if isinstance(node, ast.Assign)
                    and any(isinstance(t, ast.Attribute) and t.attr == "sent"
                            for t in node.targets)]

        def keywords(fn) -> list[str]:
            tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
            return [kw.arg for node in ast.walk(tree) if isinstance(node, ast.Call)
                    for kw in node.keywords if kw.arg == "sent"]

        assert assignments(trader._execute_one) == ["result.sent = writes.sent"]
        assert assignments(trader._sell_one) == ["result.sent = writes.sent"]
        for fn in (trader._execute_legs, trader._unread_start_refusal, trader._rollback_no_leg,
                   trader._send_unwind, trader._sell_plan, trader._sell_lone,
                   trader._sell_pair, trader._sell_leg, trader._sale_result,
                   trader._simulate_sale):
            assert assignments(fn) == [] and keywords(fn) == [], fn.__name__


class TestHeldPositionWords:
    """The helpers every alert uses to name what a market held before a pair:
    _flat_before (flat or unknown), _held_words (a signed position in the
    words the Kalshi UI uses), _pre_pair_note and _restore_remedy. A reading
    of zero, a failed read and a reading that is not a finite number all give
    the flat-start text, word for word what an alert says on a market the
    account did not hold; any other reading names the holding exactly."""

    # (reading, flat or unknown, in words)
    _CASES = [
        pytest.param(None, True, "an unreadable position", id="none"),
        pytest.param(0.0, True, "nothing", id="zero"),
        pytest.param(1e-7, True, "nothing", id="noise"),
        pytest.param(1e-6, False, "0.000001 YES contracts", id="one-millionth"),
        pytest.param(1.0, False, "1 YES contract", id="one"),
        pytest.param(12.0, False, "12 YES contracts", id="yes"),
        pytest.param(12.5, False, "12.5 YES contracts", id="fraction"),
        pytest.param(-30.0, False, "30 NO contracts", id="no"),
        pytest.param(-1234567.0, False, "1234567 NO contracts", id="large"),
        pytest.param(float("nan"), True, "an unreadable position", id="nan"),
        pytest.param(float("inf"), True, "an unreadable position", id="inf"),
        pytest.param(float("-inf"), True, "an unreadable position", id="minus-inf"),
    ]

    @pytest.mark.parametrize("reading, flat, words", _CASES)
    def test_flat_before_and_held_words(self, reading, flat, words):
        """Pins which readings count as flat or unknown, and how each is
        said in words."""
        assert trader._flat_before(reading) is flat
        assert trader._held_words(reading) == words

    @pytest.mark.parametrize("reading, flat, words", _CASES)
    def test_the_note_and_the_remedy(self, reading, flat, words):
        """Pins the note and the remedy for every reading: the flat-start
        text (no note, "flatten") exactly when the reading is flat or
        unknown, else the holding in words and as the signed number, and
        never the word "flatten" in a restore."""
        note = trader._pre_pair_note("KX-B", reading)
        remedy = trader._restore_remedy("KX-B", reading)
        if flat:
            assert note == ""
            assert remedy == "flatten this position by hand in the Kalshi UI"
            return
        number = trader.count_text(reading)
        assert note == (
            f" Before this pair the account already held {words} (position {number}) on"
            " KX-B. Those are not this pair's: close only this pair's contracts and leave"
            " those alone.")
        assert remedy == (
            f"put the position on KX-B back to {words} ({number}) by hand in the Kalshi UI"
            " (that is what the account held there before this pair; do not close it to 0)")
        assert "flatten" not in remedy

    @pytest.mark.parametrize("reading, number", [
        (-1234567.0, "-1234567"), (-100000.5, "-100000.5"), (12345.67, "12345.67"),
    ])
    def test_the_named_holding_is_the_exact_number(self, reading, number):
        """Pins that a large or fractional holding is named exactly, never
        rounded to six significant digits as %g would ("-1.23457e+06")."""
        assert f"({number})" in trader._restore_remedy("T", reading)
        assert f"(position {number})" in trader._pre_pair_note("T", reading)


class TestAnOrdinaryPairOnAHeldMarket:
    """An ordinary pair (not an add-on) whose NO market the account already
    held (-95 on TICK-B, the NO leg of make_spec's time-series pair): its
    ORPHANED and "could NOT be attributed" alerts name that holding too, since
    the notes read the position before the pair, not the pair's type."""

    _NOTE = (
        " Before this pair the account already held 95 NO contracts (position -95) on"
        " TICK-B. Those are not this pair's: close only this pair's contracts and leave"
        " those alone."
    )

    @pytest.fixture(autouse=True)
    def _use_v2(self, v2_mapping_confirmed, monkeypatch):
        """The NO-leg mapping is already confirmed, and pauses take no time."""
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    def test_the_orphan_alert_names_the_holding(self, post, caplog):
        """Pins that an ordinary pair's ORPHANED alert names the -95 held on
        its NO market before "Manual review required"."""
        post.side_effect = [v2_resp(5), fok_kill_error(), v2_resp(0), v2_resp(0)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -95), None,
        ))
        with caplog.at_level(logging.WARNING):
            result = _execute_one(client, make_spec())
        assert result.status == "rollback_failed"
        assert result.error == (
            "YES leg FoK not filled: status=canceled; two unwinds closed 0 of 5 NO"
            " contracts; 5 of 5 NO contracts still open")
        criticals = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        assert criticals == [
            "ROLLBACK FAILED for 'test pair' — ORPHANED POSITION: two unwinds closed 0 of"
            " the 5 NO contracts this pair bought on TICK-B (the first 0, the second 0 of"
            " the 5 left), so 5 of them are still open (an immediate-or-cancel order"
            " leaves nothing resting) — check the account." + self._NOTE
            + " Manual review required."
        ]
        # The warning before the follow-up names the holding too
        (before_second,) = [r.getMessage() for r in caplog.records
                            if "sending one more unwind" in r.getMessage()]
        assert before_second.endswith(self._NOTE)

    def test_the_unattributed_no_leg_names_the_holding(self, post, caplog):
        """Pins that an ordinary pair's NO-leg "could NOT be attributed"
        alert names the -95 held before the pair."""
        post.side_effect = [TimeoutError("timeout")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -95), None, ("TICK-B", -98),
        ))
        with caplog.at_level(logging.CRITICAL):
            result = _execute_one(client, make_spec())
        assert result.status == "manual_review"
        (alert,) = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        assert alert.endswith(
            " close an unrelated holding." + self._NOTE
            + " Manual review required: TimeoutError: timeout")

    def test_the_unattributed_yes_leg_names_only_the_held_market(self, post, caplog):
        """Pins that the YES leg's "could NOT be attributed" alert names the
        NO market's -95 and says nothing about the YES market, which was flat."""
        post.side_effect = [v2_resp(5), TimeoutError("timeout")]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            ("TICK-B", -95), None, ("TICK-A", 3),
        ))
        with caplog.at_level(logging.CRITICAL):
            result = _execute_one(client, make_spec())
        assert result.status == "manual_review"
        (alert,) = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        assert alert.endswith(
            " real fill." + self._NOTE
            + " Manual review required: YES leg error: TimeoutError: timeout")


class TestV2IsTheOnlyOrderPath:
    """Syntax-tree checks over the package that keep the retired
    /portfolio/orders endpoint out: no name contains "createorder" (ignoring
    underscores and case), only config.py reads ORDER_API_VERSION, and no
    non-docstring string starts with "/portfolio/orders" or
    "/trade-api/v2/portfolio/orders". Comments and docstrings do not count.
    Each finder is first run on sample snippets so it cannot pass by seeing
    nothing."""

    # Modules the walk must find: a moved package or an empty glob fails
    # rather than passing vacuously
    _EXPECTED = {
        "config.py", "trader.py", "main.py", "scanner.py", "strategy.py",
        "v2_probe.py", "_http.py", "auth.py",
    }

    @classmethod
    def _modules(cls) -> dict[str, ast.Module]:
        package = Path(inspect.getsourcefile(trader)).parent
        found = {
            path.name: ast.parse(path.read_text(encoding="utf-8"))
            for path in sorted(package.glob("*.py"))
        }
        assert cls._EXPECTED <= found.keys(), sorted(found)
        return found

    @staticmethod
    def _names_and_strings(tree: ast.AST):
        """Every identifier in the code (names, attributes, imports and
        aliases), plus the attribute name a getattr/setattr/hasattr/delattr
        call passes as a string."""
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                yield node.id
            elif isinstance(node, ast.Attribute):
                yield node.attr
            elif isinstance(node, ast.ImportFrom):
                yield node.module or ""
                for alias in node.names:
                    yield alias.name
                    yield alias.asname or ""
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    yield alias.name
                    yield alias.asname or ""
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                  and node.func.id in {"getattr", "setattr", "hasattr", "delattr"}
                  and len(node.args) > 1 and isinstance(node.args[1], ast.Constant)
                  and isinstance(node.args[1].value, str)):
                yield node.args[1].value

    @classmethod
    def _create_order_uses(cls, tree: ast.AST) -> list[str]:
        """Every name containing "createorder", ignoring underscores and case
        (CreateOrderRequest, create_order*, batch_create_orders*)."""
        return [
            name for name in cls._names_and_strings(tree)
            if "createorder" in name.replace("_", "").lower()
        ]

    @classmethod
    def _order_api_version_uses(cls, tree: ast.AST) -> list[str]:
        return [name for name in cls._names_and_strings(tree) if name == "ORDER_API_VERSION"]

    # The retired endpoint's path, in the two spellings a request could use
    _RETIRED_ORDER_PATHS = ("/trade-api/v2/portfolio/orders", "/portfolio/orders")

    @staticmethod
    def _docstring_ids(tree: ast.AST) -> set[int]:
        """ids of the string constants that are docstrings: the first
        statement of a module, class or function, when it is a bare string."""
        found = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                first = node.body[0] if node.body else None
                if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                        and isinstance(first.value.value, str)):
                    found.add(id(first.value))
        return found

    @classmethod
    def _retired_order_path_strings(cls, tree: ast.AST) -> list[str]:
        """Every non-docstring string constant (f-string pieces included)
        that starts, after leading whitespace, with the retired path."""
        docstrings = cls._docstring_ids(tree)
        return [
            node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
            and id(node) not in docstrings
            and node.value.lstrip().startswith(cls._RETIRED_ORDER_PATHS)
        ]

    def test_the_finders_see_every_shape(self):
        for snippet in (
            "from kalshi_python_sync.models import CreateOrderRequest",
            "from kalshi_python_sync.models.create_order_request import X",
            "import kalshi_python_sync.models.create_order_request",
            "client.create_order_without_preload_content(create_order_request=o)",
            "client.batch_create_orders(orders)",
            "f = getattr(client, 'create_order')",
            "CreateOrderRequest(ticker='T')",
        ):
            assert self._create_order_uses(ast.parse(snippet)), snippet
        for snippet in (
            "from .config import ORDER_API_VERSION",
            "from .config import OTHER as ORDER_API_VERSION",
            "from .config import ORDER_API_VERSION as other",
            "if config.ORDER_API_VERSION != 'v2': pass",
            "x = ORDER_API_VERSION",
            "getattr(config, 'ORDER_API_VERSION')",
        ):
            assert self._order_api_version_uses(ast.parse(snippet)), snippet
        # Words in a docstring or comment are not code
        prose = ast.parse('"""create_order and CreateOrderRequest, ORDER_API_VERSION"""\n# create_order')
        assert not self._create_order_uses(prose)
        assert not self._order_api_version_uses(prose)

    def test_no_module_reaches_the_sdk_create_order_surface(self):
        hits = {
            name: uses for name, tree in self._modules().items()
            if (uses := self._create_order_uses(tree))
        }
        assert hits == {}

    def test_only_config_references_order_api_version(self):
        referencing = {
            name for name, tree in self._modules().items()
            if self._order_api_version_uses(tree)
        }
        # config.py itself must be found
        assert referencing == {"config.py"}

    def test_the_retired_path_finder_sees_every_shape(self):
        for snippet in (
            'PATH = "/portfolio/orders"',
            'signed_request_json(client, "POST", "/trade-api/v2/portfolio/orders", body=b)',
            'url = f"/portfolio/orders/{order_id}"',
            'x = "  /portfolio/orders/batched"',
            'def f():\n    """Doc."""\n    return "/portfolio/orders"',
        ):
            assert self._retired_order_path_strings(ast.parse(snippet)), snippet
        # A docstring naming the path is prose, not a request path
        for snippet in (
            '"""/portfolio/orders is retired."""',
            'def f():\n    """/portfolio/orders is retired."""',
            'class C:\n    """/trade-api/v2/portfolio/orders"""',
        ):
            assert not self._retired_order_path_strings(ast.parse(snippet)), snippet
        # The startup check's message names the path mid-string, so it is
        # not a hit
        source = textwrap.dedent(inspect.getsource(config.order_api_version_error))
        assert "/portfolio/orders" in source
        assert not self._retired_order_path_strings(ast.parse(source))

    def test_no_code_string_spells_the_retired_order_path(self):
        hits = {
            name: paths for name, tree in self._modules().items()
            if (paths := self._retired_order_path_strings(tree))
        }
        assert hits == {}


class TestSettleAwaitTargeting:
    """Regression (adversarial review): the settle wait targets only shards an
    accepted transfer was headed for — an unfundable deficit shard must not
    burn the timeout or miscast settled transfers as money-in-flight.

    DR-65 is the second half of the same idea, one step later: the in-flight
    VERDICT must come from the settlement observation, not from a shard's
    membership in accepted_cents. A shard whose accepted transfers all landed
    and merely fell short of its deficit gets a shortfall WARNING; only cents
    that were accepted and NOT observed to arrive keep the CRITICAL."""

    def _statuses(self, inactive_shard: int) -> dict:
        st = {i: shard_status() for i in (0, 1, 2)}
        st[inactive_shard] = shard_status(transfers_active=False)
        return st

    def test_await_targets_only_accepted_destinations(self, monkeypatch):
        # Deficits on shards 1 (transferable) and 2 (transfers inactive):
        # shard 2 can never settle, so the await must not include it.
        specs = [
            make_spec(shard_a=0, shard_b=1, cost_a=0.0, cost_b=2.00, title="s1"),
            make_spec(shard_a=0, shard_b=2, cost_a=0.0, cost_b=3.00, title="s2"),
        ]
        balances = {0: 10_000, 1: 0, 2: 0}
        monkeypatch.setattr(
            trader, "signed_request_json", MagicMock(return_value=transfer_resp())
        )
        awaited = {}

        def fake_await(client, required):
            awaited.update(required)
            return {0: 9_800, 1: 200, 2: 0}

        monkeypatch.setattr(trader, "_await_transfer_settlement", fake_await)
        kept = ensure_shard_collateral(
            MagicMock(), specs, balances, self._statuses(inactive_shard=2)
        )
        assert set(awaited) == {1}
        assert [s.pair.canonical_title for s in kept] == ["s1"]

    def test_settled_but_short_transfer_is_a_shortfall_not_money_in_flight(
        self, monkeypatch, caplog
    ):
        # DR-65: shard 3 needs $100 and holds nothing; shards 0 and 1 each hold
        # $50 of surplus, but shard 1 cannot send. The shard-0 leg POSTs and
        # its $50 LANDS — the settle wait targets min(required, prior + moved)
        # = 5000c, sees it on the first read and returns immediately. Shard 3
        # is still short of its full $100, and the in-flight test used to be
        # bare membership in accepted_cents, so the run logged MONEY IS IN
        # FLIGHT while the same line's own `confirmed` map showed the money had
        # arrived. The money that WAS accepted is accounted for; why shard 3 is
        # still short (here: shard 1 could not send, and its own warning says
        # so) is not something the verdict knows or claims.
        specs = [make_spec(shard_a=3, shard_b=3, cost_a=50.00, cost_b=50.00,
                           title="needs shard 3")]
        balances = {0: 5_000, 1: 5_000, 3: 0}
        statuses = {0: shard_status(True), 1: shard_status(False),
                    3: shard_status(True)}
        post = MagicMock(return_value=transfer_resp("tidA"))
        monkeypatch.setattr(trader, "signed_request_json", post)
        monkeypatch.setattr(
            trader, "_await_transfer_settlement",
            lambda client, required: {0: 0, 1: 5_000, 3: 5_000},
        )
        with caplog.at_level(logging.INFO, logger="root"):
            kept = ensure_shard_collateral(MagicMock(), specs, balances, statuses)
        # Only the fundable leg was POSTed; the blocked one warned separately
        assert post.call_count == 1
        assert "MONEY IS IN FLIGHT" not in caplog.text
        assert not [r for r in caplog.records if r.levelno == logging.CRITICAL]
        warnings = " ".join(
            r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
        )
        assert "OBSERVED to land but did not cover" in warnings
        # The shortfall itself is named: 10000c required, 5000c confirmed
        assert "{3: 5000}" in warnings
        # Degradation is unchanged — the underfunded spec is still dropped
        assert kept == []

    def test_accepted_transfer_that_never_lands_still_shouts(
        self, monkeypatch, caplog
    ):
        # Control for the case above, same plan and the same partial coverage —
        # but the accepted $50 is NOT observed on the shard. That is genuinely
        # ambiguous and must keep the CRITICAL.
        specs = [make_spec(shard_a=3, shard_b=3, cost_a=50.00, cost_b=50.00,
                           title="needs shard 3")]
        balances = {0: 5_000, 1: 5_000, 3: 0}
        statuses = {0: shard_status(True), 1: shard_status(False),
                    3: shard_status(True)}
        monkeypatch.setattr(
            trader, "signed_request_json",
            MagicMock(return_value=transfer_resp("tidA")),
        )
        monkeypatch.setattr(
            trader, "_await_transfer_settlement",
            lambda client, required: {0: 0, 1: 5_000, 3: 0},
        )
        with caplog.at_level(logging.INFO, logger="root"):
            kept = ensure_shard_collateral(MagicMock(), specs, balances, statuses)
        criticals = " ".join(
            r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL
        )
        assert "MONEY IS IN FLIGHT" in criticals
        assert "tidA" in criticals
        # A shard counted as in-flight is never ALSO reported as a settled
        # shortfall — the two verdicts partition the unfunded shards an
        # accepted transfer was headed for. (A shard whose transfer was
        # never accepted is in NEITHER set; see
        # test_no_false_money_in_flight_for_never_accepted_shards.)
        assert "OBSERVED to land but did not cover" not in caplog.text
        assert kept == []

    def test_partially_landed_transfer_is_still_in_flight(self, monkeypatch, caplog):
        # Half the accepted cents arrived, so part of the money is genuinely
        # unaccounted for: the CRITICAL must not be softened to a shortfall.
        specs = [make_spec(shard_a=3, shard_b=3, cost_a=50.00, cost_b=50.00,
                           title="needs shard 3")]
        balances = {0: 5_000, 1: 5_000, 3: 0}
        statuses = {0: shard_status(True), 1: shard_status(False),
                    3: shard_status(True)}
        monkeypatch.setattr(
            trader, "signed_request_json",
            MagicMock(return_value=transfer_resp("tidA")),
        )
        monkeypatch.setattr(
            trader, "_await_transfer_settlement",
            lambda client, required: {0: 0, 1: 5_000, 3: 2_500},
        )
        with caplog.at_level(logging.INFO, logger="root"):
            ensure_shard_collateral(MagicMock(), specs, balances, statuses)
        assert "MONEY IS IN FLIGHT" in caplog.text
        assert "OBSERVED to land but did not cover" not in caplog.text

    def test_no_false_money_in_flight_for_never_accepted_shards(self, monkeypatch, caplog):
        # Shard 2's transfer was never accepted (inactive) — its underfunding
        # is a plain drop, never the MONEY IS IN FLIGHT critical.
        specs = [make_spec(shard_a=0, shard_b=2, cost_a=0.0, cost_b=3.00)]
        balances = {0: 10_000, 2: 0}
        monkeypatch.setattr(
            trader, "signed_request_json",
            MagicMock(side_effect=AssertionError("nothing should be POSTed")),
        )
        with caplog.at_level(logging.INFO):
            kept = ensure_shard_collateral(
                MagicMock(), specs, balances, self._statuses(inactive_shard=2)
            )
        assert kept == []
        assert "MONEY IS IN FLIGHT" not in caplog.text


class TestExecuteTradesWorkerIsolation:
    """execute_trades must return one TradeResult per spec, in SUBMISSION order,
    even when one worker thread raises.

    The pool's `with` block already waits for every worker, so orders and
    rollbacks complete regardless; what a swallowed exception destroys is the
    RECORD — the Excel rows, the CRITICAL manual-review alert, and the
    EXIT_TRADES_NEED_ATTENTION exit code main._run_prod derives from these
    statuses.

    Run with the V2 NO-leg mapping unverified (pairs one at a time, since the
    stand-in workers never settle it) and confirmed (pairs concurrently).
    """

    @pytest.fixture(autouse=True, params=["unverified", "confirmed"])
    def _mode(self, request, monkeypatch):
        """Set whether the mapping is already confirmed for each test."""
        monkeypatch.setattr(
            trader, "_V2_NO_MAPPING_CONFIRMED", request.param == "confirmed",
        )

    @staticmethod
    def _specs() -> list:
        """Three specs whose tickers are distinct, so a fake worker can single
        one out by its market_a ticker (make_spec pins the same TICK-A/TICK-B
        on every spec)."""
        specs = []
        for i in (1, 2, 3):
            spec = make_spec(title=f"pair {i}")
            spec.pair.market_a.ticker = f"TICK-A{i}"
            spec.pair.market_b.ticker = f"TICK-B{i}"
            specs.append(spec)
        return specs

    def test_execute_trades_isolates_one_raising_worker(self, monkeypatch, caplog):
        specs = self._specs()

        def fake(client, spec):
            if spec.pair.market_a.ticker == "TICK-A2":
                raise RuntimeError("boom")
            return TradeResult(spec=spec, status="executed")

        monkeypatch.setattr(trader, "_execute_one", fake)
        with caplog.at_level(logging.CRITICAL, logger="root"):
            results = execute_trades(MagicMock(), specs, dry_run=False)

        assert len(results) == 3
        # Submission order is the caller's contract: reporter rows and the
        # summary counts pair results[i] with specs[i].
        assert [r.spec for r in results] == specs
        assert results[0].status == "executed"
        assert results[2].status == "executed"
        assert results[1].status == "manual_review"
        assert "boom" in results[1].error

        criticals = [r for r in caplog.records if r.levelno == logging.CRITICAL]
        assert len(criticals) == 1
        assert "TICK-A2" in criticals[0].getMessage()

    def test_execute_trades_all_ok_unchanged(self, monkeypatch):
        specs = self._specs()
        monkeypatch.setattr(
            trader, "_execute_one",
            lambda client, spec: TradeResult(spec=spec, status="executed"),
        )
        results = execute_trades(MagicMock(), specs, dry_run=False)
        assert [r.spec for r in results] == specs
        assert {r.status for r in results} == {"executed"}


class TestPreExecutionCheckLogging:
    """pre_execution_check must not log a second, reason-less line for a drop
    already logged (with its reason) by validate_pair_price — and must emit
    one INFO summary of how many selected pairs still qualify."""

    def test_each_drop_logged_once_with_summary(self, monkeypatch, caplog):
        keep = make_spec(title="keep me")
        drop = make_spec(title="drop me")

        def fake_validate(client, spec, *, settings):
            # The run's settings are always handed on, by keyword: with none
            # given, config.py's, resolved once by pre_execution_check
            assert isinstance(settings, config.LiveSettings)
            if spec.pair.canonical_title == "drop me":
                logging.warning(
                    "Pre-execution check failed for '%s' — gap no longer qualifies; dropping",
                    spec.pair.canonical_title,
                )
                return False
            return True

        monkeypatch.setattr(trader, "validate_pair_price", fake_validate)

        with caplog.at_level(logging.INFO, logger=""):
            result = pre_execution_check(MagicMock(), [keep, drop])

        assert result == [keep]

        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        drop_warnings = [r for r in warnings if "drop me" in r.getMessage()]
        assert len(drop_warnings) == 1

        infos = [r for r in caplog.records if r.levelno == logging.INFO]
        summary = [
            r for r in infos
            if r.getMessage() == "Pre-execution check: 1 of 2 pair(s) still qualify"
        ]
        assert len(summary) == 1

    def test_exception_path_still_logs_and_drops(self, monkeypatch, caplog):
        keep = make_spec(title="keep me")
        drop = make_spec(title="drop me")

        def fake_validate(client, spec, *, settings):
            assert isinstance(settings, config.LiveSettings)
            if spec.pair.canonical_title == "drop me":
                raise RuntimeError("boom")
            return True

        monkeypatch.setattr(trader, "validate_pair_price", fake_validate)

        with caplog.at_level(logging.INFO, logger=""):
            result = pre_execution_check(MagicMock(), [keep, drop])

        assert result == [keep]

        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        drop_warnings = [
            r for r in warnings if "raised" in r.getMessage() and "drop me" in r.getMessage()
        ]
        assert len(drop_warnings) == 1

        infos = [r for r in caplog.records if r.levelno == logging.INFO]
        summary = [
            r for r in infos
            if r.getMessage() == "Pre-execution check: 1 of 2 pair(s) still qualify"
        ]
        assert len(summary) == 1


class TestPreExecutionCheckSettings:
    """pre_execution_check re-checks every selected spec under ONE rule: the
    run's LiveSettings, handed to every validate_pair_price it submits to the
    pool. A run's override must never apply to one spec's re-check while
    another's reads config.py."""

    @staticmethod
    def _specs(n=4):
        return [make_spec(title=f"spec {i}") for i in range(n)]

    def test_one_settings_object_reaches_every_call(self, monkeypatch):
        explicit = config.LiveSettings(
            tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.8, size_cap=1.0,
        )
        seen = []

        def fake_validate(client, spec, *, settings):
            seen.append(settings)
            return True

        def no_config(*a, **kw):
            raise AssertionError("pre_execution_check read config.py despite explicit settings")

        monkeypatch.setattr(trader, "validate_pair_price", fake_validate)
        monkeypatch.setattr(trader, "live_settings", no_config)
        specs = self._specs()
        # Specs come back in completion order, so compare them as a set
        result = pre_execution_check(MagicMock(), specs, settings=explicit)
        assert {id(s) for s in result} == {id(s) for s in specs}
        assert len(seen) == len(specs)
        assert all(s is explicit for s in seen)

    def test_no_settings_resolves_config_once_for_every_call(self, monkeypatch):
        seen = []
        resolved = []

        def fake_validate(client, spec, *, settings):
            seen.append(settings)
            return True

        def counting_live_settings():
            resolved.append(config.live_settings())
            return resolved[-1]

        monkeypatch.setattr(trader, "validate_pair_price", fake_validate)
        monkeypatch.setattr(trader, "live_settings", counting_live_settings)
        specs = self._specs()
        pre_execution_check(MagicMock(), specs)
        assert len(resolved) == 1
        assert len(seen) == len(specs)
        assert all(s is resolved[0] for s in seen)


class TestASpecOfAnotherPairTypeIsNeverSent:
    """The trader takes time-series pairs only: _ordered_legs, the one place a
    spec's legs are resolved, reads scanner.leg_sides and leg_prices first,
    and both raise ValueError for any other pair type. select_portfolio
    refuses such a spec before the trader is handed it, so only a bug can
    bring one here; should one come, nothing is read or sent for it."""

    # Pair types that are not time-series: the retired same-title label, a
    # missing type, an empty one, an unknown one and a test double's
    # auto-attribute
    _OTHER = ["same_title", None, "", "bogus", MagicMock().pair_type]
    _OTHER_IDS = ["same_title", "none", "empty", "bogus", "mock"]

    @pytest.mark.parametrize("pair_type", _OTHER, ids=_OTHER_IDS)
    def test_its_legs_are_never_resolved(self, pair_type):
        # Not given the NO-on-A, YES-on-B legs or any other: no leg is built
        with pytest.raises(ValueError, match="not a time-series pair type"):
            _ordered_legs(make_spec(pair_type=pair_type))
        # Control: the same spec as a time-series pair has its two legs
        no_leg, yes_leg = _ordered_legs(make_spec())
        assert (no_leg.market.ticker, yes_leg.market.ticker) == ("TICK-B", "TICK-A")

    @pytest.mark.parametrize("pair_type", _OTHER, ids=_OTHER_IDS)
    def test_the_live_path_reads_and_sends_nothing_for_it(
        self, v2_mapping_confirmed, monkeypatch, caplog, pair_type,
    ):
        # A time-series pair on TICK-A/TICK-B, then a pair of another type on
        # TICK-C/TICK-D. The second stops in _ordered_legs before its position
        # reads and its orders, and execute_trades records it as
        # manual_review; the first trades as usual
        other = make_spec(pair_type=pair_type, title="other pair")
        other.pair.market_a.ticker, other.pair.market_b.ticker = "TICK-C", "TICK-D"
        post = MagicMock(side_effect=[v2_resp(5), v2_resp(5)])
        monkeypatch.setattr(trader, "signed_request_json", post)
        pacer = MagicMock(wraps=trader._ORDER_WRITE_PACER)
        monkeypatch.setattr(trader, "_ORDER_WRITE_PACER", pacer)
        reads: list[str] = []

        def read(**kwargs):
            reads.append(kwargs["ticker"])
            return positions_resp()

        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(side_effect=read)
        # Alone: nothing read, built, sent or held on the write pacer
        with caplog.at_level(logging.INFO, logger="root"):
            (alone,) = execute_trades(client, [other], dry_run=False)
        assert alone.status == "manual_review"
        assert "not a time-series pair type" in alone.error
        assert reads == [] and post.call_count == 0
        assert pacer.mock_calls == []
        (critical,) = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        assert "'other pair' (A=TICK-C B=TICK-D)" in critical
        assert "not a time-series pair type" in critical
        # Beside a time-series pair: that pair reads and sends as usual, and
        # nothing touches TICK-C or TICK-D
        results = execute_trades(client, [make_spec(), other], dry_run=False)
        assert [r.status for r in results] == ["executed", "manual_review"]
        assert reads == ["TICK-B", "TICK-A"]
        assert [c.kwargs["body"]["ticker"] for c in post.call_args_list] == ["TICK-B", "TICK-A"]

    @pytest.mark.parametrize("pair_type", _OTHER, ids=_OTHER_IDS)
    def test_a_dry_run_raises_for_it_and_reads_and_sends_nothing(
        self, monkeypatch, caplog, pair_type,
    ):
        # A dry run resolves each spec's legs to log them, with no handler
        # around that call, so a spec of another type raises ValueError out of
        # execute_trades: alone, and after a time-series pair, whose dry-run
        # line is logged first. Nothing is read, sent or held on the write
        # pacer either way
        other = make_spec(pair_type=pair_type, title="other pair")
        other.pair.market_a.ticker, other.pair.market_b.ticker = "TICK-C", "TICK-D"
        post = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", post)
        pacer = MagicMock(wraps=trader._ORDER_WRITE_PACER)
        monkeypatch.setattr(trader, "_ORDER_WRITE_PACER", pacer)
        client = MagicMock()
        for specs in ([other], [make_spec(), other]):
            caplog.clear()
            with caplog.at_level(logging.INFO, logger="root"):
                with pytest.raises(ValueError, match="not a time-series pair type"):
                    execute_trades(client, specs, dry_run=True)
            # One dry-run line for each time-series pair before it, none for it
            dry = [r.getMessage() for r in caplog.records if "[DRY RUN]" in r.getMessage()]
            assert len(dry) == len(specs) - 1
            assert all("Buy 5x NO on Market B" in line for line in dry)
        assert client.mock_calls == []
        post.assert_not_called()
        assert pacer.mock_calls == []

    @pytest.mark.parametrize("ask_sign", [-1, +1], ids=["mapping-holds", "mapping-wrong"])
    @pytest.mark.parametrize("pair_type", _OTHER, ids=_OTHER_IDS)
    def test_handed_first_it_leaves_the_mapping_check_to_the_next_pair(
        self, monkeypatch, pair_type, ask_sign,
    ):
        # A fresh process: the NO-leg side mapping is neither confirmed nor
        # disproven, so execute_trades runs pairs one at a time until a NO
        # fill settles it. A spec of another type handed FIRST neither settles
        # the mapping nor stops it being checked: the time-series pair after
        # it is the one whose NO fill is checked against the ledger, both when
        # the mapping holds (an ask opens NO: ask_sign -1) and when it is
        # wrong (+1), and nothing is read or sent on the refused spec's markets
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_CONFIRMED", False)
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_DISPROVEN", False)
        other = make_spec(pair_type=pair_type, title="other pair")
        other.pair.market_a.ticker, other.pair.market_b.ticker = "TICK-C", "TICK-D"
        exchange = _SharedLedgerExchange(ask_sign=ask_sign)
        monkeypatch.setattr(trader, "signed_request_json", exchange.post)
        results = execute_trades(exchange.client(), [other, make_spec()], dry_run=False)
        assert results[0].status == "manual_review"
        assert "not a time-series pair type" in results[0].error
        # Only the time-series pair read the account: its two baselines, then
        # the mapping check after its NO fill
        assert exchange.reads == ["TICK-B", "TICK-A", "TICK-B"]
        sent = [(body["ticker"], body["side"]) for body in exchange.posts]
        if ask_sign == -1:
            assert results[1].status == "executed"
            assert sent == [("TICK-B", "ask"), ("TICK-A", "bid")]
            assert trader._V2_NO_MAPPING_CONFIRMED is True
            assert trader._V2_NO_MAPPING_DISPROVEN is False
        else:
            assert results[1].status == "manual_review"
            assert "mapping disproven" in results[1].error
            assert sent == [("TICK-B", "ask")]
            assert trader._V2_NO_MAPPING_DISPROVEN is True
            assert trader._V2_NO_MAPPING_CONFIRMED is False


class TestTimeSeriesWireIdentity:
    """Every field (except the random client_order_id) of the three V2
    bodies built for one time-series spec (_spec), as literal values: NO on
    market_b (TICK-B), sent first, YES on market_a (TICK-A), sent second,
    and a reduce-only immediate_or_cancel unwind of the NO leg on TICK-B.

    The two markets sit on different exchange shards and buy different
    contract counts (market_a: shard 2, 5 contracts; market_b: shard 3, 6
    contracts), so each body shows whose shard and whose count it carries:
    the NO leg and the unwind go to shard 3 for 6 contracts, the YES leg to
    shard 2 for 5.

    Each price follows from the order builders on the $0.01 grid that
    make_spec's markets fall back to, with BUY_SLIPPAGE_TICKS of 1 tick: the
    NO leg asks on the YES book at 1 - (0.40 + 0.01) = $0.59, the YES leg
    bids 0.35 + 0.01 = $0.36, and the unwind bids the top of that grid,
    $0.99, so it buys back from every seller whatever the price."""

    # The three bodies, without client_order_id
    _NO_BODY = {
        "ticker": "TICK-B", "side": "ask", "price": "0.5900", "count": "6.00",
        "time_in_force": "fill_or_kill",
        "self_trade_prevention_type": "taker_at_cross", "exchange_index": 3,
        "reduce_only": False, "post_only": False,
    }
    _YES_BODY = {
        "ticker": "TICK-A", "side": "bid", "price": "0.3600", "count": "5.00",
        "time_in_force": "fill_or_kill",
        "self_trade_prevention_type": "taker_at_cross", "exchange_index": 2,
        "reduce_only": False, "post_only": False,
    }
    _ROLLBACK_BODY = {
        "ticker": "TICK-B", "side": "bid", "price": "0.9900", "count": "6.00",
        "time_in_force": "immediate_or_cancel",
        "self_trade_prevention_type": "taker_at_cross", "exchange_index": 3,
        "reduce_only": True, "post_only": False,
    }

    @staticmethod
    def _spec() -> MagicMock:
        """
        make_spec()'s time-series pair, with each market on its own shard
        and buying its own contract count.

        market_a (TICK-A, the YES leg) is on shard 2 and buys 5 contracts;
        market_b (TICK-B, the NO leg) is on shard 3 and buys 6. A body built
        with the other market's shard or count differs from the literal
        bodies above.

        Returns:
            MagicMock: The spec, built by make_spec.
        """
        return make_spec(x=5, y=6, shard_a=2, shard_b=3)

    def test_v2_bodies_are_unchanged(self):
        spec = self._spec()
        no_body = _build_no_order_v2(_no_leg(spec))
        yes_body = _build_yes_order_v2(_yes_leg(spec))
        rollback_body = _full_unwind_body(spec)
        for body in (no_body, yes_body, rollback_body):
            uuid.UUID(body.pop("client_order_id"))
        assert no_body == self._NO_BODY
        assert yes_body == self._YES_BODY
        assert rollback_body == self._ROLLBACK_BODY

    def test_time_series_baselines_read_market_b_then_market_a(
        self, v2_mapping_confirmed, monkeypatch
    ):
        # Both positions are read before anything is sent, the NO leg's
        # market (TICK-B) first. Each leg fills its own count: 6 NO, 5 YES
        monkeypatch.setattr(trader, "signed_request_json",
                            MagicMock(side_effect=[v2_resp(6, requested=6), v2_resp(5)]))
        tickers: list[str] = []

        def record(**kwargs):
            tickers.append(kwargs["ticker"])
            return positions_resp()

        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(side_effect=record)
        assert _execute_one(client, self._spec()).status == "executed"
        assert tickers == ["TICK-B", "TICK-A"]

    def test_the_pair_sends_these_bodies_no_leg_first(
        self, v2_mapping_confirmed, monkeypatch
    ):
        # The YES leg is killed, so the pair sends all three bodies, each
        # exactly as above: the NO leg (6 filled), then the YES leg, then the
        # unwind of those 6. The bodies are compared before the status, so a
        # body with the wrong shard or count shows as the failure
        post = MagicMock(side_effect=[
            v2_resp(6, requested=6), fok_kill_error(), v2_resp(6, requested=6),
        ])
        monkeypatch.setattr(trader, "signed_request_json", post)
        client = MagicMock(get_positions_without_preload_content=positions_seq(None, None))
        result = _execute_one(client, self._spec())
        sent = [dict(call.kwargs["body"]) for call in post.call_args_list]
        for body in sent:
            uuid.UUID(body.pop("client_order_id"))
        assert sent == [self._NO_BODY, self._YES_BODY, self._ROLLBACK_BODY]
        assert result.status == "rolled_back"


class TestTimeSeriesLegOrder:
    """A time_series pair buys NO on the later contract (market_b) and YES on
    the earlier one (market_a), so TICK-B is sent first, read first, unwound
    on failure and checked by the NO-mapping check. Expected prices come from
    each leg's own scanned price, as in TestV2PriceMath."""

    @staticmethod
    def _ts_spec(**overrides) -> MagicMock:
        """Time-series spec: earlier YES ask 0.30 on TICK-A, later NO ask 0.40
        on TICK-B, legs on different shards so routing is observable."""
        kwargs = {"pair_type": "time_series", "pA": 0.30, "nB": 0.40, "shard_a": 2, "shard_b": 3}
        kwargs.update(overrides)
        return make_spec(**kwargs)

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    def test_ordered_legs_puts_no_on_market_b_first(self):
        spec = self._ts_spec()
        no_leg, yes_leg = _ordered_legs(spec)
        assert no_leg.market is spec.pair.market_b
        assert (no_leg.side, no_leg.price_dollars, no_leg.count) == ("no", 0.40, spec.y)
        assert no_leg.label == "NO on Market B"
        assert yes_leg.market is spec.pair.market_a
        assert (yes_leg.side, yes_leg.price_dollars, yes_leg.count) == ("yes", 0.30, spec.x)
        assert yes_leg.label == "YES on Market A"

    def test_legs_are_frozen(self):
        with pytest.raises(AttributeError):
            _no_leg(self._ts_spec()).count = 99

    def test_v2_submits_no_on_market_b_then_yes_on_market_a(
        self, v2_mapping_confirmed, post
    ):
        post.side_effect = [v2_resp(5), v2_resp(5)]
        spec = self._ts_spec()
        assert _execute_one(flat_positions_client(), spec).status == "executed"
        first, second = (c.kwargs["body"] for c in post.call_args_list)
        # NO leg: an ask on TICK-B at 1 - (capped later NO ask), routed to
        # market_b's shard, sized by y (market_b's count)
        assert (first["ticker"], first["side"], first["exchange_index"]) == ("TICK-B", "ask", 3)
        assert first["price"] == _format_price(
            Decimal("1") - (Decimal("0.40") + BUY_SLIPPAGE_TICKS * Decimal("0.01"))
        )
        assert first["count"] == _format_count(spec.y)
        # YES leg: a bid on TICK-A at the capped earlier YES ask, shard 2, x
        assert (second["ticker"], second["side"], second["exchange_index"]) == ("TICK-A", "bid", 2)
        assert second["price"] == _format_price(
            Decimal("0.30") + BUY_SLIPPAGE_TICKS * Decimal("0.01")
        )
        assert second["count"] == _format_count(spec.x)
        for body in (first, second):
            assert body["reduce_only"] is False and body["exchange_index"] != -1

    def test_baselines_read_market_b_then_market_a(self, v2_mapping_confirmed, post):
        post.side_effect = [v2_resp(5), v2_resp(5)]
        tickers: list[str] = []

        def record(**kwargs):
            tickers.append(kwargs["ticker"])
            return positions_resp()

        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(side_effect=record)
        assert _execute_one(client, self._ts_spec()).status == "executed"
        assert tickers == ["TICK-B", "TICK-A"]

    def test_yes_leg_kill_rolls_back_the_no_leg_on_market_b(
        self, v2_mapping_confirmed, post
    ):
        post.side_effect = [v2_resp(5), v2_resp(0), v2_resp(5)]
        spec = self._ts_spec()
        assert _execute_one(flat_positions_client(), spec).status == "rolled_back"
        rollback = post.call_args_list[2].kwargs["body"]
        assert (rollback["ticker"], rollback["side"], rollback["exchange_index"]) == (
            "TICK-B", "bid", 3)
        assert rollback["reduce_only"] is True
        assert rollback["count"] == _format_count(spec.y)
        # The top of the LATER contract's own grid (market_b's), whatever the
        # NO leg paid
        assert rollback["price"] == _format_price(_v2_top_of_grid_price(spec.pair.market_b))

    def test_no_leg_kill_is_failed_before_anything_touches_market_a(
        self, v2_mapping_confirmed, post
    ):
        post.side_effect = [v2_resp(0)]
        result = _execute_one(flat_positions_client(), self._ts_spec())
        assert result.status == "failed"
        assert "NO leg FoK not filled" in result.error
        assert post.call_count == 1
        assert post.call_args_list[0].kwargs["body"]["ticker"] == "TICK-B"

    def test_no_leg_exception_delta_is_judged_on_market_b(
        self, v2_mapping_confirmed, post
    ):
        # The NO leg raised after actually filling: the delta on TICK-B (not
        # TICK-A) is -y, so the NO leg is unwound on TICK-B.
        post.side_effect = [TimeoutError("timeout"), v2_resp(5)]
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(
            None,              # before_no  (TICK-B)
            None,              # before_yes (TICK-A)
            ("TICK-B", -5),    # after_no   (TICK-B) — moved by -y
        )
        assert _execute_one(client, self._ts_spec()).status == "rolled_back"
        assert post.call_args_list[1].kwargs["body"]["ticker"] == "TICK-B"

    def test_backstop_reads_market_b_and_confirms(self, post):
        post.side_effect = [v2_resp(5), v2_resp(5)]
        readings = iter([positions_resp(), positions_resp(), positions_resp("TICK-B", -5)])
        tickers: list[str] = []

        def record(**kwargs):
            tickers.append(kwargs["ticker"])
            return next(readings, None) or pytest.fail("the scripted reads ran out")

        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(side_effect=record)
        assert _execute_one(client, self._ts_spec()).status == "executed"
        # before_no (TICK-B), before_yes (TICK-A), then the backstop on the
        # NO leg's market — TICK-B, never TICK-A
        assert tickers == ["TICK-B", "TICK-A", "TICK-B"]
        assert trader._V2_NO_MAPPING_CONFIRMED is True
        assert post.call_count == 2

    def test_backstop_disproof_on_market_b_stops_after_one_post(self, post, caplog):
        post.side_effect = [v2_resp(5), v2_resp(5), v2_resp(5)]
        client = MagicMock(get_positions_without_preload_content=positions_seq(
            None, None, ("TICK-B", 5),   # flat -> +5 on TICK-B: the ask opened YES
        ))
        with caplog.at_level(logging.INFO, logger="root"):
            result = _execute_one(client, self._ts_spec())
        assert result.status == "manual_review"
        assert "mapping disproven" in result.error and "TICK-B" in result.error
        assert any(r.levelno == logging.CRITICAL for r in caplog.records)
        assert_disproof_names_the_remedy(caplog)
        assert trader._V2_NO_MAPPING_CONFIRMED is False
        # Only the NO leg went out — no YES leg, no unwind
        assert post.call_count == 1
        only = post.call_args_list[0].kwargs["body"]
        assert (only["ticker"], only["side"]) == ("TICK-B", "ask")

    def test_dry_run_lists_the_no_leg_first_with_leg_prices(self, caplog):
        spec = self._ts_spec()
        spec.total_cost = 3.50
        # Deliberately DIFFERENT from total_cost. make_spec returns a MagicMock,
        # so leaving this unset auto-vivifies a child mock and the %.2f format
        # would still render something — the assertion below would pass
        # vacuously against a regression back to total_cost (TS-12).
        spec.total_cost_with_fees = 3.78
        spec.min_payoff = 1.50
        with caplog.at_level(logging.INFO, logger="root"):
            results = execute_trades(MagicMock(), [spec], dry_run=True)
        assert [r.status for r in results] == ["simulated"]
        line = next(r.getMessage() for r in caplog.records if "[DRY RUN]" in r.getMessage())
        # Counts AND prices come from the legs (nB / pA), NO leg first —
        # not from the pair's nA / pB, which are not the traded prices here
        assert "Buy 5x NO on Market B @ 40.00%" in line
        assert "Buy 5x YES on Market A @ 30.00%" in line
        assert line.index("NO on Market B") < line.index("YES on Market A")
        # TS-12: the fee-INCLUSIVE figure, not the 3.50 contract-only total
        assert "Total cost: $3.78 incl. fees" in line
        assert "$3.50" not in line
        assert "Profit if won: $1.50" in line
        assert "Min profit" not in line
        # TS-23: the line names a PAIR order in submission order. "Batch order"
        # implied an atomic two-leg submission; there is no batch endpoint, and
        # the whole rollback machinery exists because the legs go one at a time.
        assert "Pair order (NO leg first" in line
        assert "Batch order" not in line


class TestUnparseableTransferResponse:
    """TS-17: a transfer the exchange ACCEPTED but answered unparseably.

    _check_and_parse validates the status BEFORE parsing, so a parse error out
    of signed_request_json proves a 2xx came back — the transfer was accepted
    and the money has moved. Before the fix that exception propagated into
    ensure_shard_collateral's generic handler, which logged a FAILED POST, left
    the destination out of accepted_cents, SKIPPED the settlement poll entirely
    and therefore never fired the MONEY IS IN FLIGHT critical. Money gone,
    balance never re-read, nothing alerted.
    """

    @staticmethod
    def _parse_error() -> JSONDecodeError:
        return JSONDecodeError("Expecting value", "", 0)

    def test_unparseable_2xx_returns_none_not_raise(self, monkeypatch):
        post = MagicMock(side_effect=self._parse_error())
        monkeypatch.setattr(trader, "signed_request_json", post)
        # None is the value that already means "accepted, in flight" — the
        # contract ensure_shard_collateral implements by NOT branching on it.
        assert _execute_transfer(MagicMock(), 1, 0, 1400) is None
        # Still single-shot: a retried transfer moves the money twice.
        assert post.call_count == 1

    def test_unparseable_2xx_logs_money_in_flight_critical(self, monkeypatch, caplog):
        monkeypatch.setattr(
            trader, "signed_request_json", MagicMock(side_effect=self._parse_error())
        )
        with caplog.at_level(logging.CRITICAL):
            _execute_transfer(MagicMock(), 1, 0, 1400)
        criticals = " ".join(
            r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL
        )
        assert "MONEY IS IN FLIGHT" in criticals
        assert "NOT re-sent" in criticals

    def test_unparseable_2xx_is_awaited_and_specs_survive(self, monkeypatch):
        # End to end: the destination must reach accepted_cents so the settle
        # poll actually runs. Before the fix the poll was skipped and every
        # spec needing that shard was dropped while the funds were in flight.
        post = MagicMock(side_effect=self._parse_error())
        va = MagicMock(return_value={0: 100_000, 1: 100_000})
        monkeypatch.setattr(trader, "signed_request_json", post)
        monkeypatch.setattr(trader, "read_shard_balances", va)
        monkeypatch.setattr(trader, "TRANSFER_POLL_INTERVAL_SECONDS", 0.001)
        monkeypatch.setattr(trader, "TRANSFER_SETTLE_TIMEOUT_SECONDS", 0.05)

        spec = make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00)
        result = ensure_shard_collateral(
            MagicMock(), [spec], {0: 100, 1: 100_000}, None
        )
        assert result == [spec]          # not dropped
        va.assert_called()               # the settle poll DID run
        assert post.call_count == 1      # and was never re-sent

    def test_non_2xx_still_takes_the_failed_path(self, monkeypatch, caplog):
        # ApiException is not a ValueError, so the new handler must not catch
        # it: a genuine non-2xx is still a FAILED POST and still drops specs.
        post = MagicMock(side_effect=ApiException(status=500, reason="boom"))
        va = MagicMock(return_value={0: 100, 1: 100_000})
        monkeypatch.setattr(trader, "signed_request_json", post)
        monkeypatch.setattr(trader, "read_shard_balances", va)
        monkeypatch.setattr(trader, "TRANSFER_POLL_INTERVAL_SECONDS", 0.001)
        monkeypatch.setattr(trader, "TRANSFER_SETTLE_TIMEOUT_SECONDS", 0.05)

        spec = make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00)
        with caplog.at_level(logging.INFO, logger="root"):
            result = ensure_shard_collateral(
                MagicMock(), [spec], {0: 100, 1: 100_000}, None
            )
        assert result == []
        errors = " ".join(
            r.getMessage() for r in caplog.records if r.levelno == logging.ERROR
        )
        assert "FAILED" in errors
        assert post.call_count == 1


class TestNonObject2xxTransferResponse:
    """DR-05: a transfer the exchange ACCEPTED but answered with a non-object body.

    _check_and_parse validates the status BEFORE parsing, so anything that comes
    back from signed_request_json — parsed or not — proves a 2xx and therefore
    that the money has already moved. TS-17 covered the bodies that FAIL to
    parse; these are the ones that parse fine but to something other than a JSON
    object: b'"accepted"' -> str, b'[]' -> list, b'null' -> None, b'123' -> int,
    b'true' -> bool (every JSON type a body can carry that is NOT an object).
    Before the isinstance guard, `data.get("transfer_id")` raised AttributeError
    on every one of them, which landed in ensure_shard_collateral's generic
    `except Exception` handler: logged "FAILED (not retried…)", left the
    destination out of accepted_cents, SKIPPED the settlement poll and never
    fired the MONEY IS IN FLIGHT critical — the same misreport TS-17 fixed, one
    exception type over.

    Every case below drives the REAL _http._check_and_parse over a raw-response
    stand-in, so the value reaching _execute_transfer is produced by production
    parsing code rather than hand-written into the stub.
    """

    # (body bytes, the type name _execute_transfer must name in its critical)
    NON_OBJECT_BODIES = [
        (b'"accepted"', "str"),
        (b"[]", "list"),
        (b"null", "NoneType"),
        (b"123", "int"),
        (b"true", "bool"),
    ]

    class _RawResponse:
        """Minimal RESTResponse stand-in: .status and .data are all
        _check_and_parse reads (it falls back to .read() only when .data is
        None, which never happens here)."""

        def __init__(self, status: int, data: bytes):
            self.status = status
            self.data = data
            self.reason = "OK"

        def getheaders(self) -> dict:
            return {}

    @classmethod
    def _posting(cls, body: bytes) -> MagicMock:
        """A signed_request_json stand-in that runs the REAL 2xx parse over
        `body` — returning the parsed value, or raising exactly as production
        would on an unparseable one — and records each call so the single-shot
        contract can be asserted."""
        return MagicMock(
            side_effect=lambda *a, **kw: _http._check_and_parse(cls._RawResponse(200, body))
        )

    @pytest.mark.parametrize("body,type_name", NON_OBJECT_BODIES)
    def test_non_object_2xx_returns_none_not_raise(self, monkeypatch, body, type_name):
        post = self._posting(body)
        monkeypatch.setattr(trader, "signed_request_json", post)
        # None is the value that already means "accepted, id unknown" — the same
        # contract the id-less-dict and unparseable-body cases return.
        assert _execute_transfer(MagicMock(), 0, 1, 9662) is None
        # Still single-shot: a retried transfer moves the money twice.
        assert post.call_count == 1

    @pytest.mark.parametrize("body,type_name", NON_OBJECT_BODIES)
    def test_non_object_2xx_logs_one_critical_naming_the_type(
        self, monkeypatch, caplog, body, type_name
    ):
        monkeypatch.setattr(trader, "signed_request_json", self._posting(body))
        with caplog.at_level(logging.CRITICAL):
            _execute_transfer(MagicMock(), 0, 1, 9662)
        criticals = [r for r in caplog.records if r.levelno == logging.CRITICAL]
        # Exactly one — the guard logs and returns, so one POST produces one
        # alert; a second record would mean it also fell through to the
        # parse-failure wording (or vice versa).
        assert len(criticals) == 1
        message = criticals[0].getMessage()
        assert "MONEY IS IN FLIGHT" in message
        assert "NOT re-sent" in message
        assert "was not a JSON object" in message
        # Naming the type is what tells the operator this is a payload-shape
        # drift to chase, not a parse failure or an outage.
        assert f"({type_name})" in message
        # $96.62 and the direction, so the account can be reconciled by hand.
        assert "96.62" in message
        assert "shard 0→1" in message

    @pytest.mark.parametrize("body,type_name", NON_OBJECT_BODIES)
    def test_non_object_2xx_is_awaited_and_specs_survive(
        self, monkeypatch, body, type_name
    ):
        # End to end: the destination must reach accepted_cents so the settle
        # poll actually runs. Before the fix the AttributeError skipped the poll
        # and dropped every spec needing that shard while the funds were moving.
        post = self._posting(body)
        balances = MagicMock(return_value={0: 100_000, 1: 100_000})
        monkeypatch.setattr(trader, "signed_request_json", post)
        monkeypatch.setattr(trader, "read_shard_balances", balances)
        monkeypatch.setattr(trader, "TRANSFER_POLL_INTERVAL_SECONDS", 0.001)
        monkeypatch.setattr(trader, "TRANSFER_SETTLE_TIMEOUT_SECONDS", 0.05)

        spec = make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00)
        result = ensure_shard_collateral(
            MagicMock(), [spec], {0: 100, 1: 100_000}, None
        )
        assert result == [spec]          # not dropped
        balances.assert_called()         # the settle poll DID run
        assert post.call_count == 1      # and was never re-sent

    def test_empty_2xx_body_still_takes_the_parse_failure_branch(
        self, monkeypatch, caplog
    ):
        # The isinstance guard sits AFTER the except clause, so an empty body —
        # which never produces a value at all — must keep its TS-17 wording.
        monkeypatch.setattr(trader, "signed_request_json", self._posting(b""))
        with caplog.at_level(logging.CRITICAL):
            assert _execute_transfer(MagicMock(), 0, 1, 9662) is None
        criticals = [r for r in caplog.records if r.levelno == logging.CRITICAL]
        assert len(criticals) == 1
        message = criticals[0].getMessage()
        assert "could not be parsed" in message
        assert "was not a JSON object" not in message

    def test_object_2xx_body_still_yields_the_transfer_id(self, monkeypatch, caplog):
        # The guard must not fire on the normal shape: driven through the same
        # real parser, a JSON object still returns its id and logs no critical.
        monkeypatch.setattr(
            trader, "signed_request_json", self._posting(b'{"transfer_id": "tr_1"}')
        )
        with caplog.at_level(logging.CRITICAL):
            assert _execute_transfer(MagicMock(), 0, 1, 9662) == "tr_1"
        assert [r for r in caplog.records if r.levelno == logging.CRITICAL] == []

    def test_object_2xx_body_without_an_id_is_unchanged(self, monkeypatch, caplog):
        # An id-less OBJECT is the pre-existing "accepted, id unknown" case and
        # is NOT the new branch: same None, but no critical.
        monkeypatch.setattr(trader, "signed_request_json", self._posting(b"{}"))
        with caplog.at_level(logging.CRITICAL):
            assert _execute_transfer(MagicMock(), 0, 1, 9662) is None
        assert [r for r in caplog.records if r.levelno == logging.CRITICAL] == []


class TestTransfersAPersonMustCheck:
    """ensure_shard_collateral names in unconfirmed_out, one line each with its
    amount, shards and ID, every transfer a person must check: one not seen to
    reach its shard in time, and one Kalshi accepted with no transfer ID (its
    reply named none, or could not be read) even when its shard's cash arrived
    (SW-19). A refused transfer, a dry run and a transfer seen to arrive with
    its ID add nothing."""

    @staticmethod
    def _run(monkeypatch, reply, *, landed=True, dry_run=False):
        """
        Fund one trade needing $15.00 on shard 0, which holds $1.00, from shard 1.

        Args:
            monkeypatch (pytest.MonkeyPatch): For the stand-ins.
            reply (Any): What the transfer POST returns, or the exception it raises.
            landed (bool): Keyword-only. Whether the balance read after it shows shard 0 funded.
            dry_run (bool): Keyword-only. Run as a dry run.

        Returns:
            tuple[list, list, Any, MagicMock]: The trades kept, unconfirmed_out,
                the trade, and the POST stand-in.
        """
        post = (MagicMock(side_effect=reply) if isinstance(reply, BaseException)
                else MagicMock(return_value=reply))
        balances = MagicMock(return_value={0: 100_000 if landed else 100, 1: 100_000})
        monkeypatch.setattr(trader, "signed_request_json", post)
        monkeypatch.setattr(trader, "read_shard_balances", balances)
        monkeypatch.setattr(trader, "TRANSFER_POLL_INTERVAL_SECONDS", 0.001)
        monkeypatch.setattr(trader, "TRANSFER_SETTLE_TIMEOUT_SECONDS", 0.05)
        spec = make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00)
        out: list = []
        kept = ensure_shard_collateral(MagicMock(), [spec], {0: 100, 1: 100_000}, None,
                                       dry_run=dry_run, unconfirmed_out=out)
        return kept, out, spec, post

    def test_a_transfer_seen_to_arrive_with_its_id_adds_nothing(self, monkeypatch):
        kept, out, spec, post = self._run(monkeypatch, {"transfer_id": "tr_1"})
        assert kept == [spec] and out == []
        assert post.call_count == 1

    @pytest.mark.parametrize("reply", [{}, {"transfer_id": None}, {"transfer_id": ""},
                                       JSONDecodeError("Expecting value", "", 0), "accepted"],
                             ids=["no id", "a null id", "an empty id", "unreadable",
                                  "not an object"])
    def test_a_transfer_accepted_with_no_id_is_named(self, monkeypatch, reply):
        # The cash arrived, so the trade is kept, but nothing ties it to the transfer
        kept, out, spec, post = self._run(monkeypatch, reply)
        assert kept == [spec]
        assert out == ["$14.00 from shard 1 to shard 0, accepted with no transfer ID: the "
                       "shard's cash arrived, but nothing ties it to this transfer"]
        assert post.call_count == 1

    def test_a_transfer_not_seen_to_arrive_is_named(self, monkeypatch):
        kept, out, _spec, _post = self._run(monkeypatch, {"transfer_id": "tr_1"},
                                            landed=False)
        assert kept == []
        assert out == ["$14.00 from shard 1 to shard 0 (transfer ID tr_1), not seen to "
                       "arrive within 0.05s"]

    def test_a_transfer_with_no_id_not_seen_to_arrive_is_named_once(self, monkeypatch):
        _kept, out, _spec, _post = self._run(monkeypatch, {}, landed=False)
        assert out == ["$14.00 from shard 1 to shard 0 (no transfer ID), not seen to "
                       "arrive within 0.05s"]

    def test_each_transfer_into_a_shard_not_reached_is_named(self, monkeypatch):
        # Two transfers fund shard 0 and neither is seen to arrive: each is
        # named, with its own amount, source shard and ID
        replies = iter([{"transfer_id": "tr_1"}, {"transfer_id": "tr_2"}])
        monkeypatch.setattr(trader, "signed_request_json", lambda *a, **k: next(replies))
        # Neither source shard alone holds the $14.00 shard 0 lacks
        monkeypatch.setattr(trader, "read_shard_balances",
                            MagicMock(return_value={0: 100, 1: 1_000, 2: 500}))
        monkeypatch.setattr(trader, "TRANSFER_POLL_INTERVAL_SECONDS", 0.001)
        monkeypatch.setattr(trader, "TRANSFER_SETTLE_TIMEOUT_SECONDS", 0.05)
        spec = make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00)
        out: list = []
        ensure_shard_collateral(MagicMock(), [spec], {0: 100, 1: 1_000, 2: 500}, None,
                                unconfirmed_out=out)
        assert out == [
            "$10.00 from shard 1 to shard 0 (transfer ID tr_1), not seen to arrive within 0.05s",
            "$4.00 from shard 2 to shard 0 (transfer ID tr_2), not seen to arrive within 0.05s"]

    def test_only_the_shard_a_transfer_was_not_seen_to_reach_is_named(self, monkeypatch):
        # Shard 0's transfer is accepted with an ID but never lands; shard 2's
        # is refused, so no money moved toward it and it is not named
        replies = iter([{"transfer_id": "tr_1"}, ApiException(status=500)])

        def post(*args, **kwargs):
            """Answer each transfer POST in turn: the first accepted, the second refused."""
            reply = next(replies)
            if isinstance(reply, BaseException):
                raise reply
            return reply

        monkeypatch.setattr(trader, "signed_request_json", post)
        monkeypatch.setattr(trader, "read_shard_balances",
                            MagicMock(return_value={0: 100, 1: 100_000, 2: 0}))
        monkeypatch.setattr(trader, "TRANSFER_POLL_INTERVAL_SECONDS", 0.001)
        monkeypatch.setattr(trader, "TRANSFER_SETTLE_TIMEOUT_SECONDS", 0.05)
        first = make_spec(shard_a=0, shard_b=0, cost_a=10.00, cost_b=5.00)
        second = make_spec(shard_a=2, shard_b=2, cost_a=3.00, cost_b=2.00)
        out: list = []
        kept = ensure_shard_collateral(MagicMock(), [first, second],
                                       {0: 100, 1: 100_000, 2: 0}, None, unconfirmed_out=out)
        assert kept == []
        assert out == ["$14.00 from shard 1 to shard 0 (transfer ID tr_1), not seen to "
                       "arrive within 0.05s"]

    def test_a_refused_transfer_adds_nothing(self, monkeypatch):
        kept, out, _spec, _post = self._run(monkeypatch, ApiException(status=500))
        assert kept == [] and out == []

    def test_a_dry_run_adds_nothing(self, monkeypatch):
        kept, out, spec, post = self._run(monkeypatch, {}, dry_run=True)
        assert kept == [spec] and out == []
        post.assert_not_called()


class _FakeClock:
    """A clock and a wait for driving a _WritePacer from one thread.

    Each wait moves the clock on by its timeout. A wait with no timeout would
    never end in one thread, so it fails the test instead of hanging.
    """

    def __init__(self, start: float = 0.0):
        self.now = start
        self.waited: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def wait(self, timeout) -> None:
        if timeout is None:
            raise AssertionError("the pacer would wait forever for a held write to end")
        self.waited.append(timeout)
        self.now += timeout


def _fake_pacer(rate, burst, clock: _FakeClock) -> _WritePacer:
    """A _WritePacer on a single-thread fake clock."""
    return _WritePacer(rate, burst, clock=clock.monotonic, wait=clock.wait)


class _SimStuck(BaseException):
    """Raised in every simulated thread once the simulation cannot move on
    (a BaseException, so no `except Exception` in trader turns it into a
    trade result)."""


class _SimCondition(threading.Condition):
    """The simulation's condition: notify_all() counts every blocked thread as
    running until it blocks again."""

    def __init__(self, sim: "_SimTime"):
        super().__init__()
        self._sim = sim

    def notify_all(self) -> None:
        self._sim._blocked.clear()
        super().notify_all()


class _SimTime:
    """Simulated time for threads that block only through wait() (the
    pacer's) or sleep() (a round trip, a pause).

    Time stands still while any thread runs and jumps to the earliest
    deadline once all are blocked, so times are exact. Threads woken together
    run in OS order, so tests check times, not which thread got which.
    `tasks` pieces of work run on `workers` threads, and each task calls
    done() when it ends. The pacer must share `cond` (see _sim_pacer).
    """

    REAL_LIMIT_SECONDS = 10.0

    def __init__(self, tasks: int, workers: int | None = None):
        self.now = 0.0
        self.cond = _SimCondition(self)
        self._tasks = tasks
        self._workers = tasks if workers is None else workers
        self._blocked: dict[int, float] = {}
        self.stuck = False

    def monotonic(self) -> float:
        return self.now

    def done(self) -> None:
        """One task has ended."""
        with self.cond:
            self._tasks -= 1
            self._advance_if_all_blocked()

    def wait(self, timeout) -> None:
        """The pacer's wait: called with self.cond held."""
        self._block(math.inf if timeout is None else self.now + timeout)

    def sleep(self, seconds: float) -> None:
        with self.cond:
            deadline = self.now + seconds
            while self.now < deadline:
                self._block(deadline)

    def _block(self, deadline: float) -> None:
        if self.stuck:
            raise _SimStuck
        me = threading.get_ident()
        self._blocked[me] = deadline
        if self._advance_if_all_blocked():
            return
        if not self.cond.wait(self.REAL_LIMIT_SECONDS):
            self.stuck = True
            self.cond.notify_all()
        self._blocked.pop(me, None)
        if self.stuck:
            raise _SimStuck

    def _advance_if_all_blocked(self) -> bool:
        running = min(self._workers, self._tasks)
        if not self._blocked or len(self._blocked) < running:
            return False
        nxt = min(self._blocked.values())
        if nxt == math.inf:
            self.stuck = True          # everyone waits on someone: deadlock
        else:
            self.now = max(self.now, nxt)
        self.cond.notify_all()
        return True


def _sim_pacer(rate, burst, sim: _SimTime) -> _WritePacer:
    """A _WritePacer running in the simulation's time."""
    pacer = _WritePacer(rate, burst, clock=sim.monotonic, wait=sim.wait)
    pacer._cond = sim.cond
    return pacer


def _run_sim_threads(sim: _SimTime, bodies) -> None:
    """Run each body on its own thread in the simulation and wait for all."""
    errors: list[BaseException] = []

    def run(body):
        try:
            body()
        except BaseException as exc:   # noqa: BLE001 — reported below
            errors.append(exc)
        finally:
            sim.done()

    threads = [threading.Thread(target=run, args=(b,)) for b in bodies]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not sim.stuck, "the simulation stopped: every thread was waiting for another"
    assert errors == []


def _assert_within_bucket(send_times, rate, burst) -> None:
    """No stretch of time holds more than burst + rate * (its length) sends."""
    times = sorted(send_times)
    for i in range(len(times)):
        for j in range(i, len(times)):
            assert j - i + 1 <= burst + rate * (times[j] - times[i]) + 1e-6, (
                f"{j - i + 1} sends in {times[j] - times[i]:.4f}s: {times}"
            )


class TestWritePacer:
    """The bucket itself: `burst` writes back to back, then one per 1/rate s,
    first come, first served within a lane."""

    def test_the_first_burst_does_not_wait(self):
        clock = _FakeClock()
        pacer = _fake_pacer(4, 3, clock)
        assert [pacer.acquire() for _ in range(3)] == [0.0, 0.0, 0.0]
        assert clock.waited == []

    def test_the_next_caller_waits_one_over_the_rate(self):
        clock = _FakeClock()
        pacer = _fake_pacer(4, 3, clock)
        for _ in range(3):
            pacer.acquire()
        assert pacer.acquire() == pytest.approx(0.25)
        assert clock.waited == [pytest.approx(0.25)]

    def test_a_caller_after_the_line_drains_waits_only_its_own_turn(self):
        # The 4th arrives after the 3rd was served, so it waits one 1/rate, not two
        clock = _FakeClock()
        pacer = _fake_pacer(4, 2, clock)
        assert [pacer.acquire(), pacer.acquire()] == [0.0, 0.0]
        assert pacer.acquire() == pytest.approx(0.25)
        assert pacer.acquire() == pytest.approx(0.25)
        assert clock.now == pytest.approx(0.5)

    def test_tokens_refill_with_elapsed_time(self):
        clock = _FakeClock()
        pacer = _fake_pacer(4, 3, clock)
        for _ in range(3):
            pacer.acquire()
        clock.now = 0.5          # half a second at 4 a second refills 2 tokens
        assert pacer.acquire() == 0.0
        assert pacer.acquire() == 0.0
        assert pacer.acquire() == pytest.approx(0.25)

    def test_the_refill_stops_at_the_burst(self):
        clock = _FakeClock()
        pacer = _fake_pacer(4, 3, clock)
        pacer.acquire()
        clock.now = 1_000.0      # a long idle spell holds a full bucket, no more
        assert [pacer.acquire() for _ in range(3)] == [0.0, 0.0, 0.0]
        assert pacer.acquire() == pytest.approx(0.25)

    def test_the_first_acquire_starts_the_clock(self):
        # Refill starts from the first request's clock reading, whatever clock
        clock = _FakeClock(start=0.0)
        pacer = _fake_pacer(1, 2, clock)
        assert [pacer.acquire(), pacer.acquire()] == [0.0, 0.0]
        assert pacer.acquire() == pytest.approx(1.0)
        clock.now = 10.0
        assert pacer.acquire() == 0.0

    @pytest.mark.parametrize(
        "rate", [0, -1, 0.0, float("nan"), float("inf"), True, "8", None],
    )
    def test_an_invalid_rate_raises(self, rate):
        with pytest.raises(ValueError, match="rate"):
            _WritePacer(rate, 8)

    @pytest.mark.parametrize("burst", [0, -1, 1, 1.5, 8.0, True, "8", None])
    def test_an_invalid_burst_raises(self, burst):
        # 1 too: a pair's NO leg takes two places at once
        with pytest.raises(ValueError, match="burst"):
            _WritePacer(8, burst)

    def test_the_shipped_pacer_uses_the_config_constants(self):
        # conftest replaces the module's pacer, so build the same call afresh
        pacer = _WritePacer(config.ORDER_WRITES_PER_SECOND, config.ORDER_WRITE_BURST)
        assert pacer._rate == float(config.ORDER_WRITES_PER_SECOND)
        assert pacer._burst == float(config.ORDER_WRITE_BURST)
        assert trader.ORDER_WRITES_PER_SECOND == config.ORDER_WRITES_PER_SECOND
        assert trader.ORDER_WRITE_BURST == config.ORDER_WRITE_BURST

    def test_the_module_pacer_is_built_from_the_config_names(self):
        # By syntax tree: bound once, to _WritePacer(ORDER_WRITES_PER_SECOND,
        # ORDER_WRITE_BURST), never literal numbers
        tree = ast.parse(inspect.getsource(trader))
        bindings = []
        for node in tree.body:
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, ast.AnnAssign):
                targets = [node.target]
            else:
                continue
            if any(isinstance(t, ast.Name) and t.id == "_ORDER_WRITE_PACER"
                   for t in targets):
                bindings.append(node)
        assert len(bindings) == 1
        (node,) = bindings
        assert isinstance(node, ast.Assign) and len(node.targets) == 1
        call = node.value
        assert isinstance(call, ast.Call)
        assert isinstance(call.func, ast.Name) and call.func.id == "_WritePacer"
        assert [type(a) for a in call.args] == [ast.Name, ast.Name]
        assert [a.id for a in call.args] == ["ORDER_WRITES_PER_SECOND", "ORDER_WRITE_BURST"]
        assert call.keywords == []

    def test_a_long_wait_is_logged_once(self, caplog):
        clock = _FakeClock()
        pacer = _fake_pacer(2, 2, clock)
        pacer.acquire()
        pacer.acquire()
        with caplog.at_level(logging.INFO):
            assert pacer.acquire() == pytest.approx(0.5)
        lines = [r for r in caplog.records
                 if "Paced an order or transfer write" in r.getMessage()]
        assert len(lines) == 1
        assert lines[0].levelno == logging.INFO
        assert "0.50s" in lines[0].getMessage()

    def test_a_short_wait_is_not_logged(self, caplog):
        clock = _FakeClock()
        pacer = _fake_pacer(8, 2, clock)
        pacer.acquire()
        pacer.acquire()
        with caplog.at_level(logging.INFO):
            assert pacer.acquire() == pytest.approx(0.125)
        assert "Paced an order or transfer write" not in caplog.text

    def test_the_balance_is_read_under_the_lock_and_the_wait_is_handed_the_lock(self):
        # The clock is read inside the locked block, and the wait hook gets
        # the lock so Condition.wait can release it while waiting
        clock = _FakeClock()
        owned_at_clock: list[bool] = []
        owned_at_wait: list[bool] = []

        def locked_clock():
            owned_at_clock.append(pacer._cond._is_owned())
            return clock.monotonic()

        def wait(timeout):
            owned_at_wait.append(pacer._cond._is_owned())
            clock.wait(timeout)

        pacer = _WritePacer(4, 2, clock=locked_clock, wait=wait)
        pacer.acquire()
        pacer.acquire()
        pacer.acquire()
        assert owned_at_clock and all(owned_at_clock)
        assert owned_at_wait == [True]

    def test_a_caller_that_stops_waiting_leaves_the_line(self):
        # An interrupted caller (Ctrl-C) leaves the line, or those behind wait forever
        clock = _FakeClock()
        interrupted = [False]

        def wait(timeout):
            if not interrupted[0]:
                interrupted[0] = True
                raise KeyboardInterrupt
            clock.wait(timeout)

        pacer = _WritePacer(4, 2, clock=clock.monotonic, wait=wait)
        pacer.acquire()
        pacer.acquire()
        with pytest.raises(KeyboardInterrupt):
            pacer.acquire()
        assert not pacer._in_turn and not pacer._hedges
        assert pacer.acquire() == pytest.approx(0.25)

    def test_a_caller_that_stops_waiting_removes_its_own_place_not_another(self):
        # Two identical waiting requests; the second stops. Only its own place
        # may go, or the first waits forever (why _PaceRequest is eq=False).
        sim = _SimTime(tasks=2)
        pacer = _sim_pacer(4, 2, sim)
        pacer.acquire()
        pacer.acquire()                       # bucket empty at t=0
        served: dict[str, float] = {}
        second_arrived = threading.Event()

        def first():
            pacer.acquire()
            served["first"] = sim.now

        def second():
            real_wait = pacer._wait

            def wait_once(timeout):
                pacer._wait = real_wait
                second_arrived.set()
                raise KeyboardInterrupt

            with sim.cond:
                while not pacer._in_turn:     # let the first caller join first
                    sim.cond.wait(0.01)
                pacer._wait = wait_once
            try:
                pacer.acquire()
            except KeyboardInterrupt:
                served["second"] = -1.0

        _run_sim_threads(sim, [first, second])
        assert second_arrived.is_set()
        assert served == {"first": pytest.approx(0.25), "second": -1.0}

    def test_a_held_write_served_just_before_its_caller_stops_goes_back(self):
        # Served by another waiter, then stopped before getting its held write:
        # the pacer takes the held token back
        clock = _FakeClock()

        def wait(timeout):
            clock.wait(timeout)
            pacer._serve(clock.now)           # served, as another waiter would
            raise KeyboardInterrupt

        pacer = _WritePacer(4, 2, clock=clock.monotonic, wait=wait)
        pacer.acquire()
        pacer.acquire()
        with pytest.raises(KeyboardInterrupt):
            pacer.acquire_with_hold()
        assert pacer._held == 0
        assert not pacer._in_turn
        # The held token is back; the one for the unsent POST stays spent
        assert pacer._tokens == pytest.approx(1.0)


class TestHeldWrites:
    """acquire_with_hold: a place now plus one held for later, counted
    against the bucket until sent or released, so a late send stays in bounds."""

    def test_it_takes_two_places(self):
        clock = _FakeClock()
        pacer = _fake_pacer(4, 4, clock)
        wait, held = pacer.acquire_with_hold()
        assert wait == 0.0 and held is not None
        assert [pacer.acquire(), pacer.acquire()] == [0.0, 0.0]
        assert pacer.acquire() == pytest.approx(0.25)

    def test_it_waits_until_two_places_are_free_together(self):
        clock = _FakeClock()
        pacer = _fake_pacer(4, 3, clock)
        pacer.acquire()
        pacer.acquire()
        wait, _ = pacer.acquire_with_hold()   # one token left: needs one more
        assert wait == pytest.approx(0.25)

    def test_a_held_write_is_sent_with_no_wait_on_an_empty_bucket(self):
        clock = _FakeClock()
        pacer = _fake_pacer(4, 2, clock)
        _, held = pacer.acquire_with_hold()   # both tokens gone
        assert held.send() is True
        assert clock.waited == []

    def test_a_held_write_counts_against_the_bucket_until_it_ends(self):
        clock = _FakeClock()
        pacer = _fake_pacer(4, 3, clock)
        _, held = pacer.acquire_with_hold()
        clock.now = 1_000.0      # refills to 3 - 1 held, not 3
        assert [pacer.acquire(), pacer.acquire()] == [0.0, 0.0]
        assert pacer.acquire() == pytest.approx(0.25)
        assert held.send() is True
        # Once sent, the refill may reach 3 again
        clock.now += 1_000.0
        assert [pacer.acquire() for _ in range(3)] == [0.0, 0.0, 0.0]

    def test_a_held_write_sent_late_frees_its_room_only_after_the_refill(self):
        # Hold, idle, send late, then two singles at that instant: the held
        # send and the first single fill the burst of 2, so the second waits.
        # Freeing the hold's room before the refill would let all three go.
        clock = _FakeClock()
        pacer = _fake_pacer(8, 2, clock)
        _, held = pacer.acquire_with_hold()
        clock.now = 10.0
        assert held.send() is True
        assert pacer.acquire() == 0.0
        assert pacer.acquire() == pytest.approx(0.125)

    def test_a_released_write_gives_its_token_back(self):
        clock = _FakeClock()
        pacer = _fake_pacer(4, 2, clock)
        _, held = pacer.acquire_with_hold()
        held.release()
        assert pacer.acquire() == 0.0
        assert pacer.acquire() == pytest.approx(0.25)

    def test_a_hold_ends_once(self):
        clock = _FakeClock()
        pacer = _fake_pacer(4, 4, clock)
        _, released = pacer.acquire_with_hold()
        released.release()
        assert released.send() is False       # the caller must take its own place
        released.release()                    # and a second release adds nothing
        _, sent = pacer.acquire_with_hold()
        assert sent.send() is True
        assert sent.send() is False
        sent.release()                        # a sent write is never given back
        assert pacer._held == 0
        assert pacer._tokens == pytest.approx(4 - 1 - 2)

    def test_at_most_burst_minus_one_writes_are_ever_held(self):
        # A hold needs two free tokens, so room never drops below one: a hedge still goes
        clock = _FakeClock()
        pacer = _fake_pacer(4, 3, clock)
        pacer.acquire_with_hold()
        clock.now += 100.0
        pacer.acquire_with_hold()
        assert pacer._held == 2
        clock.now += 100.0
        assert pacer._tokens + pacer._held <= pacer._burst
        with pytest.raises(AssertionError, match="forever"):
            pacer.acquire_with_hold()         # room for 1, never for 2 until a hold ends
        assert pacer.acquire_hedge() == 0.0   # a single write still goes

    def test_a_hold_waiting_for_room_is_woken_when_another_hold_ends(self):
        sim = _SimTime(tasks=2)
        pacer = _sim_pacer(4, 2, sim)
        served: dict[str, float] = {}

        def first():
            _, held = pacer.acquire_with_hold()   # bucket empty, one held
            sim.sleep(0.5)
            held.release()

        def second():
            sim.sleep(0.1)
            pacer.acquire_with_hold()[1].release()
            served["second"] = sim.now

        _run_sim_threads(sim, [first, second])
        # Released at 0.5: its token plus the refill covers two at once
        assert served["second"] == pytest.approx(0.5)

    def test_a_pair_waiting_for_room_is_woken_when_a_held_write_is_sent(self):
        # Real threads. The second pair can only wait to be woken (room for
        # one, needs two); sending the held write (which adds no token) must
        # still wake it.
        pacer = _WritePacer(20, 2)
        _, held = pacer.acquire_with_hold()
        served = threading.Event()

        def second():
            pacer.acquire_with_hold()[1].release()
            served.set()

        thread = threading.Thread(target=second, daemon=True)
        thread.start()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:     # until the second pair is in line
            with pacer._cond:
                if pacer._in_turn:
                    break
            time.sleep(0.001)
        with pacer._cond:
            assert list(pacer._in_turn), "the second pair never joined the line"
        assert not served.is_set()
        assert held.send() is True
        assert served.wait(timeout=5.0)
        thread.join(timeout=5.0)

    @pytest.mark.parametrize("seed", range(12))
    def test_sends_never_exceed_the_bucket_however_late_held_writes_go(self, seed):
        # Random mixes of holds sent late or released, singles and hedges.
        # Plans are drawn up front so a seed always replays the same plans.
        rng = random.Random(seed)
        rate, burst, callers = 8.0, 4, 8
        plans = [
            [(rng.random() * 0.3, rng.choice(["pair", "pair", "single", "hedge"]),
              rng.random() * 2.0, rng.random() < 0.8) for _ in range(4)]
            for _ in range(callers)
        ]
        sim = _SimTime(tasks=callers)
        pacer = _sim_pacer(rate, burst, sim)
        sends: list[float] = []

        def caller(plan):
            for pause, kind, hold_for, send in plan:
                sim.sleep(pause)
                if kind == "pair":
                    _, held = pacer.acquire_with_hold()
                    sends.append(sim.now)
                    sim.sleep(hold_for)
                    if send:
                        held.send()
                        sends.append(sim.now)
                    else:
                        held.release()
                elif kind == "single":
                    pacer.acquire()
                    sends.append(sim.now)
                else:
                    pacer.acquire_hedge()
                    sends.append(sim.now)

        _run_sim_threads(sim, [lambda plan=plan: caller(plan) for plan in plans])
        assert len(sends) >= callers * 4
        _assert_within_bucket(sends, rate, burst)
        assert pacer._held == 0


class TestHedgeLane:
    """acquire_hedge is served before every waiting in-turn caller."""

    def test_a_hedge_goes_ahead_of_a_waiting_pair(self):
        sim = _SimTime(tasks=3)
        pacer = _sim_pacer(4, 2, sim)
        served: dict[str, float] = {}

        def holder():
            _, held = pacer.acquire_with_hold()   # t=0: bucket empty, one held
            sim.sleep(0.5)
            held.send()

        def pair():
            sim.sleep(0.01)
            pacer.acquire_with_hold()[1].send()
            served["pair"] = sim.now

        def hedge():
            sim.sleep(0.1)
            pacer.acquire_hedge()
            served["hedge"] = sim.now

        _run_sim_threads(sim, [holder, pair, hedge])
        # The hedge came later but gets the next token (0.25); the pair gets
        # room at 0.5 when the hold is sent, and two tokens at 0.75
        assert served["hedge"] == pytest.approx(0.25)
        assert served["pair"] == pytest.approx(0.75)

    def test_without_the_hedge_lane_the_same_write_would_wait_behind_the_pair(self):
        # Control for the test above: taken in turn, it goes after the pair
        sim = _SimTime(tasks=3)
        pacer = _sim_pacer(4, 2, sim)
        served: dict[str, float] = {}

        def holder():
            _, held = pacer.acquire_with_hold()
            sim.sleep(0.5)
            held.send()

        def pair():
            sim.sleep(0.01)
            pacer.acquire_with_hold()[1].send()
            served["pair"] = sim.now

        def in_turn():
            sim.sleep(0.1)
            pacer.acquire()
            served["in_turn"] = sim.now

        _run_sim_threads(sim, [holder, pair, in_turn])
        assert served["pair"] == pytest.approx(0.75)
        assert served["in_turn"] == pytest.approx(1.0)

    def test_hedges_are_served_in_the_order_they_arrive(self):
        clock = _FakeClock()
        pacer = _fake_pacer(4, 2, clock)
        pacer.acquire()
        pacer.acquire()
        assert pacer.acquire_hedge() == pytest.approx(0.25)
        assert pacer.acquire_hedge() == pytest.approx(0.25)

    def test_concurrent_callers_each_get_their_own_place(self):
        # 20 callers at once get 20 distinct places (a lost update repeats a wait)
        rate, burst, callers = 4, 3, 20
        sim = _SimTime(tasks=callers)
        pacer = _sim_pacer(rate, burst, sim)
        waits: list[float] = []

        def caller():
            waits.append(pacer.acquire())

        _run_sim_threads(sim, [caller for _ in range(callers)])
        expected = [0.0] * burst + [k / rate for k in range(1, callers - burst + 1)]
        assert sorted(waits) == [pytest.approx(w) for w in expected]

    def test_real_threads_are_never_served_faster_than_the_bucket(self):
        # Real threads at a high rate, some holding and sending late. Send
        # times come from the pacer's own clock readings, not OS wake-ups.
        rate, burst, callers = 400.0, 4, 16
        local = threading.local()

        def clock():
            now = time.monotonic()
            if getattr(local, "first", None) is None:
                local.first = now
            return now

        pacer = _WritePacer(rate, burst, clock=clock)
        start = threading.Barrier(callers)
        sends: list[float] = []
        lock = threading.Lock()

        def timed(call):
            local.first = None
            result = call()
            return local.first, result

        def run(i):
            start.wait()
            if i % 2:
                arrived, (wait, held) = timed(pacer.acquire_with_hold)
                time.sleep(0.001 * (i % 5))
                sent_at, ok = timed(held.send)
                assert ok
                times = [arrived + wait, sent_at]
            else:
                take = pacer.acquire_hedge if i % 4 == 0 else pacer.acquire
                arrived, wait = timed(take)
                times = [arrived + wait]
            with lock:
                sends.extend(times)

        threads = [threading.Thread(target=run, args=(i,)) for i in range(callers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        assert not any(t.is_alive() for t in threads)
        assert len(sends) == callers + callers // 2
        _assert_within_bucket(sends, rate, burst)
        assert pacer._held == 0


class TestWritesArePaced:
    """Each POST takes exactly one pacer place first and is sent once."""

    @pytest.fixture
    def events(self):
        return []

    @pytest.fixture
    def pacer(self, monkeypatch, events):
        """A stand-in pacer recording "acquire", "hedge", "opening" (a place
        plus a held one), "held" (a held place sent) and "released" in `events`."""
        mock = MagicMock()
        mock.acquire.side_effect = lambda: events.append("acquire") or 0.0
        mock.acquire_hedge.side_effect = lambda: events.append("hedge") or 0.0

        def with_hold():
            events.append("opening")
            held = MagicMock()
            live = [True]

            def send():
                if not live[0]:
                    return False
                live[0] = False
                events.append("held")
                return True

            def release():
                if live[0]:
                    live[0] = False
                    events.append("released")

            held.send.side_effect = send
            held.release.side_effect = release
            return 0.0, held

        mock.acquire_with_hold.side_effect = with_hold
        monkeypatch.setattr(trader, "_ORDER_WRITE_PACER", mock)
        return mock

    @pytest.fixture
    def post(self, monkeypatch, events):
        """signed_request_json, recording each POST in `events`."""
        mock = MagicMock()
        replies: list = []

        def answer(*args, **kwargs):
            events.append("post")
            reply = replies.pop(0)
            if isinstance(reply, BaseException):
                raise reply
            return reply

        mock.side_effect = answer
        mock.replies = replies
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    @staticmethod
    def _too_many_requests() -> ApiException:
        # The body the exchange sends with a 429
        return ApiException(
            status=429, reason="Too Many Requests",
            body='{"error":{"code":"too_many_requests","message":"too many requests"}}',
        )

    def test_a_v2_order_waits_before_its_post(self, pacer, post, events):
        post.replies.append(v2_resp(5))
        assert _submit_order_v2(MagicMock(), _build_no_order_v2(_no_leg(make_spec()))) == "executed"
        assert events == ["acquire", "post"]

    def test_a_v2_order_takes_the_place_it_is_given(self, pacer, post, events):
        # The given place is used instead of one in turn
        post.replies.append(v2_resp(5))
        pace = MagicMock(side_effect=lambda: events.append("given") or 0.0)
        body = _build_no_order_v2(_no_leg(make_spec()))
        assert _submit_order_v2(MagicMock(), body, pace=pace) == "executed"
        assert events == ["given", "post"]
        pacer.acquire.assert_not_called()

    def test_the_v2_log_line_is_written_after_the_wait(self, pacer, post, caplog):
        # So the "Submitting V2 order" line's time is the send time
        logged_before_wait = []
        pacer.acquire.side_effect = lambda: logged_before_wait.append(
            "Submitting V2 order" in caplog.text
        ) or 0.0
        post.replies.append(v2_resp(5))
        with caplog.at_level(logging.INFO):
            _submit_order_v2(MagicMock(), _build_no_order_v2(_no_leg(make_spec())))
        assert logged_before_wait == [False]
        assert "Submitting V2 order" in caplog.text

    def test_a_transfer_waits_before_its_post(self, pacer, post, events):
        post.replies.append(transfer_resp("tr_9"))
        assert _execute_transfer(MagicMock(), 1, 0, 1400) == "tr_9"
        assert events == ["acquire", "post"]

    def test_a_v2_kill_takes_one_place_and_one_post(self, pacer, post, events):
        post.replies.append(fok_kill_error())
        assert _submit_order_v2(MagicMock(), _build_no_order_v2(_no_leg(make_spec()))) == "canceled"
        assert events == ["acquire", "post"]

    def test_a_v2_429_takes_one_place_and_one_post_and_still_raises(
        self, pacer, post, events,
    ):
        # Pacing is not a retry: a 429 still raises
        err = self._too_many_requests()
        post.replies.append(err)
        with pytest.raises(ApiException) as exc_info:
            _submit_order_v2(MagicMock(), _build_yes_order_v2(_yes_leg(make_spec())))
        assert exc_info.value is err
        assert events == ["acquire", "post"]

    def test_a_transfer_429_takes_one_place_and_one_post(self, pacer, post, events):
        post.replies.append(self._too_many_requests())
        with pytest.raises(ApiException):
            _execute_transfer(MagicMock(), 0, 1, 100)
        assert events == ["acquire", "post"]

    def test_an_unwind_takes_the_hedge_lane_by_default(self, pacer, post, events):
        post.replies.append(v2_resp(5))
        spec = make_spec()
        result = trader._rollback_no_leg(MagicMock(), spec, _no_leg(spec), "why")
        assert result.status == "rolled_back"
        assert events == ["hedge", "post"]
        pacer.acquire.assert_not_called()

    def test_a_429_on_the_yes_leg_paces_the_rollback_too(
        self, pacer, post, events, v2_mapping_confirmed, monkeypatch,
    ):
        # YES leg 429'd and unfilled, so the NO leg is unwound: NO takes two
        # places, YES sends the held one, the unwind takes the hedge lane
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)
        post.replies.extend([v2_resp(5), self._too_many_requests(), v2_resp(5)])
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(
            None,   # before_no
            None,   # before_yes
            None,   # after_yes — unmoved
            None,   # lag re-reads after 1, 2 and 4 s — still unmoved
            None,
            None,
        )
        result = _execute_one(client, make_spec())
        assert result.status == "rolled_back"
        # The re-reads take no place: the YES leg sent its held one before them
        assert events == ["opening", "post", "held", "post", "hedge", "post"]
        assert post.call_args_list[2].kwargs["body"]["reduce_only"] is True
        pacer.acquire.assert_not_called()

    def test_an_unclear_no_leg_returns_its_held_place_before_its_re_reads(
        self, pacer, post, events, v2_mapping_confirmed, monkeypatch,
    ):
        # The NO POST raises: its held place for the YES leg is given back
        # before the position is read again after each pause
        monkeypatch.setattr(trader.time, "sleep", lambda s: events.append("pause"))
        post.replies.append(ConnectionError("reset"))
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(
            None, None, *[None] * (1 + len(trader.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS)),
        )
        assert _execute_one(client, make_spec()).status == "failed"
        assert events == ["opening", "post", "released", "pause", "pause", "pause"]

    def test_an_unclear_yes_leg_re_reads_after_sending_its_held_place(
        self, pacer, post, events, v2_mapping_confirmed, monkeypatch,
    ):
        # The YES leg sent the held place; the re-reads take none, and the
        # unwind then takes the hedge lane
        monkeypatch.setattr(trader.time, "sleep", lambda s: events.append("pause"))
        post.replies.extend([v2_resp(5), self._too_many_requests(), v2_resp(5)])
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(
            None, None, *[None] * (1 + len(trader.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS)),
        )
        assert _execute_one(client, make_spec()).status == "rolled_back"
        assert events == ["opening", "post", "held", "post", "pause", "pause", "pause",
                          "hedge", "post"]

    def test_the_unwinds_follow_up_takes_a_place_of_its_own(
        self, pacer, post, events, v2_mapping_confirmed, monkeypatch,
    ):
        # The YES leg is killed; the first unwind closes 2 of 5 and the
        # follow-up the other 3. Each unwind takes one hedge-lane place right
        # before its one POST
        monkeypatch.setattr(trader.time, "sleep", lambda s: events.append("pause"))
        post.replies.extend([v2_resp(5), fok_kill_error(), v2_resp(2), v2_resp(3, 3)])
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(None, None)
        result = _execute_one(client, make_spec())
        assert result.status == "rolled_back"
        assert events == ["opening", "post", "held", "post", "hedge", "post", "pause",
                          "hedge", "post"]
        pacer.acquire.assert_not_called()

    def test_a_dry_run_takes_no_place(self, pacer):
        results = execute_trades(MagicMock(), [make_spec()], dry_run=True)
        assert [r.status for r in results] == ["simulated"]
        pacer.acquire.assert_not_called()
        pacer.acquire_with_hold.assert_not_called()
        pacer.acquire_hedge.assert_not_called()


class TestPairWrites:
    """Which pacer places each _execute_one path takes, read from the places
    held at each POST, the hedge-lane places and the balance afterwards (a
    real pacer that never waits: every case fits in one burst)."""

    BURST = 8

    @pytest.fixture
    def pacer(self, monkeypatch):
        clock = _FakeClock()
        pacer = _fake_pacer(8, self.BURST, clock)
        monkeypatch.setattr(trader, "_ORDER_WRITE_PACER", pacer)
        return pacer

    @pytest.fixture
    def posts(self, monkeypatch):
        """signed_request_json answering from a script, recording each body."""
        bodies: list[dict] = []
        replies: list = []

        held_at_post: list[int] = []

        def answer(client, method, path, body):
            bodies.append(body)
            held_at_post.append(trader._ORDER_WRITE_PACER._held)
            reply = replies.pop(0)
            if isinstance(reply, BaseException):
                raise reply
            return reply

        monkeypatch.setattr(trader, "signed_request_json", answer)
        return SimpleNamespace(bodies=bodies, replies=replies, held_at_post=held_at_post)

    @staticmethod
    def _count_hedges(pacer, monkeypatch) -> list:
        """Record each hedge-lane place the pacer hands out."""
        hedges: list = []
        real = pacer.acquire_hedge
        monkeypatch.setattr(pacer, "acquire_hedge", lambda: hedges.append(1) or real())
        return hedges

    @staticmethod
    def _spent(pacer) -> float:
        """Tokens taken so far (the fake clock never moves, so no refill)."""
        return pacer._burst - pacer._tokens - pacer._held

    def test_a_filled_pair_sends_its_yes_leg_on_the_held_place(
        self, pacer, posts, v2_mapping_confirmed, monkeypatch,
    ):
        posts.replies.extend([v2_resp(5), v2_resp(5)])
        hedges = self._count_hedges(pacer, monkeypatch)
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(return_value=positions_resp())
        result = _execute_one(client, make_spec())
        assert result.status == "executed"
        assert [b["side"] for b in posts.bodies] == ["ask", "bid"]
        # One place held while the NO leg posts, spent by the YES leg
        assert posts.held_at_post == [1, 0]
        assert hedges == []
        assert pacer._held == 0 and self._spent(pacer) == 2

    def test_a_killed_no_leg_gives_the_held_place_back(
        self, pacer, posts, v2_mapping_confirmed,
    ):
        posts.replies.append(fok_kill_error())
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(return_value=positions_resp())
        result = _execute_one(client, make_spec())
        assert result.status == "failed"
        assert pacer._held == 0 and self._spent(pacer) == 1

    def test_a_killed_yes_leg_is_unwound_through_the_hedge_lane(
        self, pacer, posts, v2_mapping_confirmed, monkeypatch,
    ):
        posts.replies.extend([v2_resp(5), fok_kill_error(), v2_resp(5)])
        hedges = self._count_hedges(pacer, monkeypatch)
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(return_value=positions_resp())
        result = _execute_one(client, make_spec())
        assert result.status == "rolled_back"
        assert posts.held_at_post == [1, 0, 0]
        assert hedges == [1]
        assert pacer._held == 0 and self._spent(pacer) == 3

    def test_a_no_leg_whose_fill_was_unclear_gives_its_place_back_before_the_reads(
        self, pacer, posts, v2_mapping_confirmed, monkeypatch,
    ):
        # The NO leg raised: its held place goes back before the (possibly
        # slow) reads; they show it filled, so it is unwound through the hedge lane
        posts.replies.extend([ConnectionError("reset"), v2_resp(5)])
        hedges = self._count_hedges(pacer, monkeypatch)
        held_at_read: list[int] = []
        script = positions_seq(None, None, ("TICK-B", -5))

        def read(**kwargs):
            held_at_read.append(pacer._held)
            return script(**kwargs)

        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(side_effect=read)
        result = _execute_one(client, make_spec())
        assert result.status == "rolled_back"
        assert posts.bodies[-1]["reduce_only"] is True
        assert held_at_read == [0, 0, 0]   # the baselines, and the read after the error
        assert posts.held_at_post == [1, 0]
        assert hedges == [1]
        assert pacer._held == 0 and self._spent(pacer) == 2

    def test_a_no_leg_that_did_not_fill_gives_the_held_place_back(
        self, pacer, posts, v2_mapping_confirmed, monkeypatch,
    ):
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)
        posts.replies.append(ConnectionError("reset"))
        client = MagicMock()
        # Flat before, after and after every pause: the NO leg did not fill
        client.get_positions_without_preload_content = positions_seq(
            None, None, *[None] * (1 + len(PAUSES)),
        )
        result = _execute_one(client, make_spec())
        assert result.status == "failed"
        assert pacer._held == 0 and self._spent(pacer) == 1

    def test_a_disproven_mapping_gives_the_held_place_back(
        self, pacer, posts, monkeypatch,
    ):
        posts.replies.append(v2_resp(5))
        client = MagicMock()
        client.get_positions_without_preload_content = positions_seq(
            None, None, ("TICK-B", 5),     # the NO buy moved the position the wrong way
        )
        result = _execute_one(client, make_spec())
        assert result.status == "manual_review"
        assert len(posts.bodies) == 1
        assert pacer._held == 0 and self._spent(pacer) == 1

    def test_an_exception_escaping_the_pair_gives_the_held_place_back(
        self, pacer, posts, monkeypatch,
    ):
        posts.replies.append(v2_resp(5))
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(return_value=positions_resp())

        def broken(*args, **kwargs):
            raise RuntimeError("unexpected")

        monkeypatch.setattr(trader, "_confirm_v2_no_mapping", broken)
        results = execute_trades(client, [make_spec()], dry_run=False)
        assert [r.status for r in results] == ["manual_review"]
        assert pacer._held == 0 and self._spent(pacer) == 1

    def test_a_pair_never_holds_two_places(self, pacer):
        writes = trader._PairWrites(pacer)
        writes.opening()
        writes.opening()
        assert pacer._held == 1
        writes.close()
        assert pacer._held == 0

    def test_the_second_hedge_write_takes_the_hedge_lane(self, pacer, monkeypatch):
        hedges = self._count_hedges(pacer, monkeypatch)
        writes = trader._PairWrites(pacer)
        writes.opening()
        assert writes.hedge() == 0.0 and hedges == []
        writes.hedge()
        assert hedges == [1]
        writes.close()
        assert pacer._held == 0 and self._spent(pacer) == 3


class TestExecuteTradesArePaced:
    """Whole portfolios through execute_trades in simulated time, at the
    shipped rate and burst: sends stay in bounds, YES legs never wait, and
    unwinds go ahead of waiting NO legs."""

    POST_SECONDS = 0.1
    READ_SECONDS = 0.05

    @staticmethod
    def _specs(n: int) -> list:
        """n specs on distinct tickers, like a real portfolio's."""
        specs = []
        for i in range(n):
            spec = make_spec(title=f"pair {i}")
            spec.pair.market_a.ticker = f"TICK-A{i}"
            spec.pair.market_b.ticker = f"TICK-B{i}"
            specs.append(spec)
        return specs

    def _run(self, monkeypatch, pairs: int, *, kill_yes: bool = False) -> list:
        """Run the pairs; return each POST as (sent, returned, ticker, kind),
        kind being "no", "yes" or "unwind"."""
        rate, burst = config.ORDER_WRITES_PER_SECOND, config.ORDER_WRITE_BURST
        workers = min(config.TRADER_MAX_WORKERS, pairs)
        sim = _SimTime(tasks=pairs, workers=workers)
        monkeypatch.setattr(trader, "_ORDER_WRITE_PACER", _sim_pacer(rate, burst, sim))
        monkeypatch.setattr(trader.time, "sleep", sim.sleep)
        posts: list[tuple[float, float, str, str]] = []
        lock = threading.Lock()

        def post(client, method, path, body):
            sent = sim.now
            kind = ("unwind" if body.get("reduce_only")
                    else "no" if body["side"] == "ask" else "yes")
            sim.sleep(self.POST_SECONDS)
            with lock:
                posts.append((sent, sim.now, body["ticker"], kind))
            if kind == "yes" and kill_yes:
                raise fok_kill_error()
            return v2_resp(5)

        def read(**kwargs):
            sim.sleep(self.READ_SECONDS)
            return positions_resp()

        monkeypatch.setattr(trader, "signed_request_json", post)
        real = trader._execute_one

        def run(client, spec):
            try:
                return real(client, spec)
            finally:
                sim.done()

        monkeypatch.setattr(trader, "_execute_one", run)
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(side_effect=read)
        results = execute_trades(client, self._specs(pairs), dry_run=False)
        assert not sim.stuck
        expected = "rolled_back" if kill_yes else "executed"
        assert [r.status for r in results] == [expected] * pairs
        _assert_within_bucket([p[0] for p in posts], rate, burst)
        return posts

    @staticmethod
    def _by_pair(posts) -> dict:
        """Each pair's POSTs by kind, keyed by the pair's index."""
        pairs: dict = {}
        for sent, returned, ticker, kind in posts:
            index = ticker.split("TICK-")[1][1:]
            pairs.setdefault(index, {})[kind] = (sent, returned)
        return pairs

    @pytest.mark.parametrize("pairs", [7, 14])
    def test_every_yes_leg_goes_out_the_moment_its_no_leg_returns(
        self, monkeypatch, v2_mapping_confirmed, pairs,
    ):
        posts = self._run(monkeypatch, pairs)
        by_pair = self._by_pair(posts)
        assert len(by_pair) == pairs
        for legs in by_pair.values():
            no_returned = legs["no"][1]
            yes_sent = legs["yes"][0]
            assert yes_sent == pytest.approx(no_returned, abs=1e-9)

    def test_the_opening_no_legs_are_spread_to_the_write_limit(
        self, monkeypatch, v2_mapping_confirmed,
    ):
        # All pairs ask at 0.1 (two 0.05 s reads). Four fit in the burst of 8
        # (two places each); each later pair goes 2/8 s after the one before.
        posts = self._run(monkeypatch, 7)
        rate, burst = config.ORDER_WRITES_PER_SECOND, config.ORDER_WRITE_BURST
        start = 2 * self.READ_SECONDS
        first = burst // 2
        expected = [start] * first + [
            start + 2 * k / rate for k in range(1, 7 - first + 1)
        ]
        no_sent = sorted(p[0] for p in posts if p[3] == "no")
        assert no_sent == [pytest.approx(t) for t in expected]

    @pytest.mark.parametrize("pairs", [7, 14])
    def test_every_unwind_goes_ahead_of_the_waiting_no_legs(
        self, monkeypatch, v2_mapping_confirmed, pairs,
    ):
        # Every YES leg is killed. No NO leg may go out between an unwind's
        # request and its POST, and it waits at most 1/rate for itself plus
        # 1/rate per unwind ahead of it.
        posts = self._run(monkeypatch, pairs, kill_yes=True)
        rate = config.ORDER_WRITES_PER_SECOND
        by_pair = self._by_pair(posts)
        no_sent = [legs["no"][0] for legs in by_pair.values()]
        asked = sorted(legs["yes"][1] for legs in by_pair.values())
        for legs in by_pair.values():
            requested = legs["yes"][1]
            sent = legs["unwind"][0]
            assert not [t for t in no_sent if requested < t < sent - 1e-9]
            ahead = sum(1 for t in asked if t <= requested)
            assert sent - requested <= ahead / rate + 1e-9


# Error responses Kalshi's order endpoint sent in live trading, word for word
MISSING_PARAMETERS_BODY = (
    '{"error":{"code":"missing_parameters","message":"missing parameters",'
    '"details":"Key: \'CreateOrderV2Request.SelfTradePreventionType\' '
    "Error:Field validation for 'SelfTradePreventionType' failed on the "
    "'required' tag\"}}"
)
TOO_MANY_REQUESTS_BODY = '{"error":{"code":"too_many_requests","message":"too many requests"}}'
MISSING_PARAMETERS_LINE = (
    "HTTP 400 Bad Request — missing_parameters: missing parameters"
    " (Key: 'CreateOrderV2Request.SelfTradePreventionType' Error:Field"
    " validation for 'SelfTradePreventionType' failed on the 'required' tag)"
)
TOO_MANY_REQUESTS_LINE = "HTTP 429 Too Many Requests — too_many_requests: too many requests"


def sdk_error(status: int, reason: str, body: str) -> ApiException:
    """Return the error an order POST raises for a rejected response, with its
    status, reason, headers and body."""
    resp = SimpleNamespace(
        status=status, reason=reason, data=body.encode("utf-8"),
        getheaders=lambda: {
            "Content-Type": "application/json; charset=utf-8",
            "X-Cache": "Error from cloudfront",
            "Via": "1.1 bf301dc40604cc700e6167cb307dc8ca.cloudfront.net (CloudFront)",
        },
    )
    with pytest.raises(ApiException) as exc_info:
        _http._check_and_parse(resp)
    return exc_info.value


class TestFailedRequestsAreLoggedOnOneLine:
    """A failed order or unwind is logged, and recorded in TradeResult.error,
    as one line: the HTTP status and reason, then Kalshi's error code, message
    and details, with no response headers. A failed position read is logged
    the same way."""

    @pytest.fixture(autouse=True)
    def _no_mapping_read(self, v2_mapping_confirmed, monkeypatch):
        """The check that a NO order opens a NO position is already passed (so
        it makes no extra position read), and pauses take no real time."""
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)

    @pytest.fixture
    def post(self, monkeypatch):
        """Mock of signed_request_json as imported into trader's namespace."""
        mock = MagicMock()
        monkeypatch.setattr(trader, "signed_request_json", mock)
        return mock

    @staticmethod
    def _assert_every_record_is_one_line(caplog):
        assert caplog.records
        for record in caplog.records:
            message = record.getMessage()
            assert "\n" not in message
            assert "cloudfront" not in message
            assert "HTTP response headers" not in message

    def test_the_sdk_text_would_have_listed_the_headers(self):
        # The exception's own text runs over several lines and lists the headers
        text = str(sdk_error(429, "Too Many Requests", TOO_MANY_REQUESTS_BODY))
        assert len(text.splitlines()) >= 4
        assert "cloudfront" in text

    def test_a_rejected_no_leg(self, post, caplog):
        # The NO leg is rejected with a 400 and the position does not move,
        # so the pair ends "failed"
        post.side_effect = [sdk_error(400, "Bad Request", MISSING_PARAMETERS_BODY)]
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(return_value=positions_resp())
        with caplog.at_level(logging.INFO):
            result = _execute_one(client, make_spec())
        assert result.status == "failed"
        assert result.error == f"NO leg error: {MISSING_PARAMETERS_LINE}"
        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert len(errors) == 1 and errors[0].endswith(f"(position unchanged — no fill): {MISSING_PARAMETERS_LINE}")
        self._assert_every_record_is_one_line(caplog)

    def test_a_rejected_yes_leg_and_its_unwind(self, post, caplog):
        # The YES leg is rejected with a 429 and the position does not move,
        # so the NO leg is unwound
        post.side_effect = [
            v2_resp(5), sdk_error(429, "Too Many Requests", TOO_MANY_REQUESTS_BODY), v2_resp(5),
        ]
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(return_value=positions_resp())
        with caplog.at_level(logging.INFO):
            result = _execute_one(client, make_spec())
        assert result.status == "rolled_back"
        assert result.error == f"YES leg error: {TOO_MANY_REQUESTS_LINE}"
        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert len(errors) == 1
        assert errors[0].endswith(f"attempting rollback: YES leg error: {TOO_MANY_REQUESTS_LINE}")
        self._assert_every_record_is_one_line(caplog)

    def test_a_rejected_unwind(self, post, caplog):
        # The YES leg is killed and the unwind is rejected with a 429
        post.side_effect = [
            v2_resp(5), fok_kill_error(), sdk_error(429, "Too Many Requests", TOO_MANY_REQUESTS_BODY),
        ]
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(return_value=positions_resp())
        with caplog.at_level(logging.INFO):
            result = _execute_one(client, make_spec())
        assert result.status == "rollback_failed"
        assert result.error == (
            f"YES leg FoK not filled: status=canceled; rollback error: {TOO_MANY_REQUESTS_LINE}"
        )
        criticals = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        assert len(criticals) == 1
        assert criticals[0].startswith("ROLLBACK FAILED")
        assert criticals[0].endswith(f"Error: {TOO_MANY_REQUESTS_LINE}")
        self._assert_every_record_is_one_line(caplog)

    def test_a_failed_position_read(self, caplog):
        # A 400 is not retried, so both readers fail at once
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(
            side_effect=sdk_error(400, "Bad Request", '{"error":{"code":"bad_request","message":"bad"}}')
        )
        with caplog.at_level(logging.WARNING):
            assert trader._position_count(client, "TICK-A") is None
            assert trader._position_count_once(client, "TICK-A") is None
        assert [r.getMessage() for r in caplog.records] == [
            "Position lookup failed for TICK-A: HTTP 400 Bad Request — bad_request: bad",
            "Single-shot position lookup failed for TICK-A: HTTP 400 Bad Request — bad_request: bad",
        ]

    def test_no_handler_logs_or_records_an_exception_whole(self):
        # Every exception trader.py catches by name is either used only inside
        # a raise statement or passed, as the first argument, only to
        # api_error_summary, _is_fok_kill or _unwind_reply — so no log
        # line or error field contains the exception's own multi-line text
        tree = ast.parse(inspect.getsource(trader))
        allowed = {"api_error_summary", "_is_fok_kill", "_unwind_reply"}
        handlers = [n for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler) and n.name]
        assert len(handlers) >= 10
        for handler in handlers:
            parents = {
                child: node for node in ast.walk(handler) for child in ast.iter_child_nodes(node)
            }
            for node in ast.walk(handler):
                if not (isinstance(node, ast.Name) and node.id == handler.name):
                    continue
                ancestor, in_raise = node, False
                while ancestor is not handler:
                    ancestor = parents[ancestor]
                    in_raise = in_raise or isinstance(ancestor, ast.Raise)
                if in_raise:
                    continue
                parent = parents[node]
                assert (
                    isinstance(parent, ast.Call)
                    and isinstance(parent.func, ast.Name)
                    and parent.func.id in allowed
                    and parent.args[:1] == [node]
                ), f"line {node.lineno}: {handler.name} used as {ast.unparse(parent)}"


# ─── Selling held positions (sell_positions) ──────────────────────────────────

# Tick grids for the sale price tests: (name, price_level_structure, bands).
# "asymmetric" has a fine band at the bottom only, so a NO price and its
# YES-book price (1 minus it) sit on different steps.
_SALE_GRIDS = [
    ("cent", "linear_cent", None),
    ("deci-cent", "deci_cent", DECI_CENT_BANDS),
    ("centi-cent edges", "center_deci_edge_centi_cent", CENTER_DECI_EDGE_CENTI_BANDS),
    ("tapered", "tapered_deci_cent", [
        PriceRange(start=0.0, end=0.05, step=0.001),
        PriceRange(start=0.05, end=0.95, step=0.01),
        PriceRange(start=0.95, end=1.0, step=0.001),
    ]),
    ("asymmetric", "tapered_deci_cent", [
        PriceRange(start=0.0, end=0.1, step=0.001),
        PriceRange(start=0.1, end=1.0, step=0.01),
    ]),
]


def _grid_levels(bands) -> list[Decimal]:
    """Every tradeable level of a grid, lowest first: each band's multiples of
    its step, strictly between 0 and 1 (no bands: the cent grid)."""
    if bands is None:
        return [Decimal(k) / 100 for k in range(1, 100)]
    levels = set()
    for band in bands:
        step = Decimal(str(band.step))
        k = math.ceil(Decimal(str(band.start)) / step)
        while k * step <= Decimal(str(band.end)):
            if 0 < k * step < 1:
                levels.add(k * step)
            k += 1
    return sorted(levels)


class TestTopOfGridFloorsThroughScanner:
    """_v2_top_of_grid_price rounds down with scanner.floor_to_tick, the one
    rounding-down onto a grid, and gives what its own inline floor gave."""

    def test_it_calls_floor_to_tick_and_rounds_nothing_itself(self):
        tree = ast.parse(textwrap.dedent(inspect.getsource(trader._v2_top_of_grid_price)))
        called = {node.func.id for node in ast.walk(tree)
                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        assert "floor_to_tick" in called
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        attrs = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        assert "ROUND_FLOOR" not in names
        assert "to_integral_value" not in attrs

    @pytest.mark.parametrize("name, structure, bands", _SALE_GRIDS)
    def test_it_is_the_grids_highest_level(self, name, structure, bands):
        market = make_market(structure, bands)
        top = _v2_top_of_grid_price(market)
        assert top == _grid_levels(bands)[-1]
        # What the inline floor it replaced gave
        target = Decimal(config.V2_ROLLBACK_BID_PRICE_DOLLARS)
        tick = tick_size_for_price(market, float(target))
        assert top == (target / tick).to_integral_value(rounding=ROUND_FLOOR) * tick


class TestSaleLimit:
    """_sale_limit: a YES is sold by an ask rounded UP onto the grid, a NO by
    a YES bid rounded DOWN, so neither sells below its floor: the walked bid
    less the slippage, in ticks of the grid at that bid."""

    @pytest.mark.parametrize("name, structure, bands", _SALE_GRIDS)
    def test_every_level_sells_at_its_floor_rounded_the_safe_way(
        self, name, structure, bands,
    ):
        market = make_market(structure, bands)
        levels = _grid_levels(bands)
        for i, level in enumerate(levels):
            below = levels[i - 1] if i else level
            above = levels[i + 1] if i + 1 < len(levels) else level
            tick = tick_size_for_price(market, float(level))
            # A held YES walked to `level` is sold by an ask there; with one
            # tick of slippage, by the lowest level at or above level - tick
            # (the floor): never below it, and never more than one level down
            assert trader._sale_limit(market, "yes", float(level), 0) == level, level
            ask = trader._sale_limit(market, "yes", float(level), 1)
            assert ask == min(lv for lv in levels if lv >= level - tick), level
            assert ask >= level - tick and ask in (below, level), level
            # A held NO walked to 1 - level is sold by a YES bid at `level`;
            # with slippage, by the highest level at or below level + tick, so
            # the NO never fetches less than its walked bid less one tick
            assert trader._sale_limit(market, "no", float(1 - level), 0) == level, level
            bid = trader._sale_limit(market, "no", float(1 - level), 1)
            assert bid == max(lv for lv in levels if lv <= level + tick), level
            assert 1 - bid >= (1 - level) - tick and bid in (level, above), level

    @pytest.mark.parametrize("name, structure, bands", _SALE_GRIDS)
    def test_an_off_grid_walked_bid_is_rounded_the_safe_way(self, name, structure, bands):
        market = make_market(structure, bands)
        levels = _grid_levels(bands)
        rng = random.Random(5)
        for _ in range(300):
            walked = rng.uniform(float(levels[0]), float(levels[-1]))
            quantized = Decimal(str(walked)).quantize(Decimal("0.000001"))
            ask = trader._sale_limit(market, "yes", walked, 0)
            # The lowest level at or above the walked bid: the YES never sells below it
            assert ask == min(level for level in levels if level >= quantized), walked
            bid = trader._sale_limit(market, "no", walked, 0)
            # The highest level at or below 1 minus it: the NO never fetches less
            assert bid == max(level for level in levels if level <= 1 - quantized), walked
            assert 1 - bid >= quantized

    def test_an_ask_rounds_up_and_a_no_sales_bid_rounds_down(self):
        market = make_market("linear_cent")
        # 0.4537 lies between two cent levels: the ask goes to the one above
        assert trader._sale_limit(market, "yes", 0.4537, 0) == Decimal("0.46")
        # A NO walked to 0.4537 closes by a YES bid at or below 0.5463: 0.54
        assert trader._sale_limit(market, "no", 0.4537, 0) == Decimal("0.54")

    def test_at_a_band_boundary_the_slippage_is_the_finer_bands_tick(self):
        market = make_market("center_deci_edge_centi_cent", CENTER_DECI_EDGE_CENTI_BANDS)
        # 0.99 begins the 0.0001 band, so one tick below it is 0.9899, which
        # lies inside the 0.001 band; rounded UP onto that band it is 0.99
        # itself, so the YES never sells below 0.9899
        assert trader._sale_limit(market, "yes", 0.99, 1) == Decimal("0.99")
        # 0.01 ends the 0.0001 band below it: one tick down is a level there
        assert trader._sale_limit(market, "yes", 0.01, 1) == Decimal("0.0099")
        # One coarse tick above a boundary: one coarse tick down lands on it
        assert trader._sale_limit(market, "yes", 0.011, 1) == Decimal("0.010")
        # A NO walked to 0.99 trades as a YES bid at 0.01; one 0.0001 tick up
        # is 0.0101, inside the 0.001 band, rounded DOWN to 0.01 itself
        assert trader._sale_limit(market, "no", 0.99, 1) == Decimal("0.010")
        # A NO walked to 0.01 is a YES bid at 0.99, which slips up a level of
        # the 0.0001 band
        assert trader._sale_limit(market, "no", 0.01, 1) == Decimal("0.9901")
        # With no slippage each sells at the walked bid itself
        assert trader._sale_limit(market, "yes", 0.99, 0) == Decimal("0.99")
        assert trader._sale_limit(market, "yes", 0.01, 0) == Decimal("0.01")
        assert trader._sale_limit(market, "no", 0.99, 0) == Decimal("0.01")
        assert trader._sale_limit(market, "no", 0.01, 0) == Decimal("0.99")

    def test_a_cent_market_at_0_01_and_0_99(self):
        market = make_market("linear_cent")
        assert trader._sale_limit(market, "yes", 0.99, 0) == Decimal("0.99")
        assert trader._sale_limit(market, "yes", 0.99, 1) == Decimal("0.98")
        # There is no level below 0.01, so slippage leaves it there
        assert trader._sale_limit(market, "yes", 0.01, 0) == Decimal("0.01")
        assert trader._sale_limit(market, "yes", 0.01, 1) == Decimal("0.01")
        assert trader._sale_limit(market, "no", 0.99, 0) == Decimal("0.01")
        assert trader._sale_limit(market, "no", 0.99, 1) == Decimal("0.02")
        # Nor a level above 0.99
        assert trader._sale_limit(market, "no", 0.01, 0) == Decimal("0.99")
        assert trader._sale_limit(market, "no", 0.01, 1) == Decimal("0.99")

    def test_the_asymmetric_grid_slips_by_the_yes_books_own_step(self):
        # A NO at 0.95 trades as a YES bid at 0.05, on the 0.001 band: one
        # tick of slippage is 0.001, not the 0.01 step at YES price 0.95
        market = make_market("tapered_deci_cent", _SALE_GRIDS[4][2])
        assert trader._sale_limit(market, "no", 0.95, 1) == Decimal("0.051")
        # A NO at 0.90 is a YES bid at 0.10, a boundary: one 0.001 tick up is
        # 0.101, inside the 0.01 band, rounded DOWN to 0.10 itself
        assert trader._sale_limit(market, "no", 0.90, 1) == Decimal("0.10")
        # A NO at 0.02 is a YES bid at 0.98, on the 0.01 band: one tick up
        assert trader._sale_limit(market, "no", 0.02, 1) == Decimal("0.99")

    def test_float_noise_does_not_move_the_price_a_level(self):
        market = make_market("linear_cent")
        # 1 - 0.43 is 0.5700000000000001: still an ask at 0.57, not 0.58, and
        # a NO walked to it is still a YES bid at 0.43, not 0.42
        assert trader._sale_limit(market, "yes", 1.0 - 0.43, 0) == Decimal("0.57")
        assert trader._sale_limit(market, "no", 1.0 - 0.43, 0) == Decimal("0.43")
        # 1 - 0.55 is 0.44999999999999996
        assert trader._sale_limit(market, "yes", 1.0 - 0.55, 0) == Decimal("0.45")
        assert trader._sale_limit(market, "no", 1.0 - 0.55, 0) == Decimal("0.55")

    def test_the_price_stays_within_the_grids_tradeable_levels(self):
        # The clamp moves a price past its floor only when the floor lies
        # beyond the grid's own levels (no bid can rest there on this grid)
        market = make_market("linear_cent")
        assert trader._sale_limit(market, "yes", 0.0001, 0) == Decimal("0.01")
        assert trader._sale_limit(market, "yes", 0.9999, 0) == Decimal("0.99")
        assert trader._sale_limit(market, "no", 0.9999, 0) == Decimal("0.01")
        assert trader._sale_limit(market, "no", 0.0001, 0) == Decimal("0.99")

    def test_a_side_other_than_yes_or_no_is_refused(self):
        with pytest.raises(ValueError):
            trader._sale_limit(make_market(), "maybe", 0.5, 0)


def _sale_market(ticker: str, *, structure: str = "linear_cent", ranges=None,
                 shard: int = 0) -> ApiMarket:
    """A held market as this run's market list carries it."""
    return ApiMarket(
        ticker=ticker, event_ticker="KX-EV", title=f"Will {ticker} happen?", subtitle="",
        status="active", close_time=None, price_level_structure=structure,
        price_ranges=ranges, exchange_index=shard,
    )


def _held(ticker: str, side: str, count: int = 5, **market) -> seller.SaleLeg:
    """A held market of a position."""
    return seller.SaleLeg(ticker=ticker, event_ticker="KX-EV", side=side, count=count,
                          cost_dollars=2.0, market=_sale_market(ticker, **market))


def _paid_out(ticker: str, side: str, count: int = 5) -> seller.SaleLeg:
    """A lone held market's partner that has paid out (nothing to sell)."""
    return seller.SaleLeg(ticker=ticker, event_ticker="KX-EV", side=side, count=count,
                          cost_dollars=2.0, payout_dollars=0.0,
                          paid_at=datetime(2026, 10, 1, tzinfo=UTC))


def _sale_plan(*held, partner=None, title: str = "Test position") -> seller.SalePlan:
    """A SalePlan from (held leg, its bid ladder) pairs, walked as seller walks them."""
    legs = tuple(leg for leg, _ in held) + ((partner,) if partner is not None else ())
    ladders = {leg.ticker: ladder for leg, ladder in held}
    walked = {leg.ticker: walk_bids(ladder, leg.count) for leg, ladder in held}
    assert all(walk is not None for walk in walked.values())
    return seller.SalePlan(
        title=title, legs=legs, count=held[0][0].count, cost_dollars=4.0,
        ladders=ladders, walked=walked, proceeds_dollars=0.0, profits=(),
        days_left=10, level=0.8,
    )


# KX-A: YES held, 5 contracts; its walk for 5 reaches 0.44, leaving 8 on the
# walked bids. KX-B: NO held, 5 contracts; its walk for 5 reaches 0.50,
# leaving none, so KX-B is the thinner book and is sold first.
_LADDER_A = [[0.45, 3], [0.44, 10]]
_LADDER_B = [[0.50, 5], [0.49, 1]]


def _pair_plan(**kwargs) -> seller.SalePlan:
    """The standard exact pair: YES on KX-A, NO on KX-B, 5 contracts each."""
    return _sale_plan((_held("KX-A", "yes", **kwargs), _LADDER_A),
                      (_held("KX-B", "no", **kwargs), _LADDER_B))


class _SaleExchange:
    """A V2 order endpoint and positions ledger for sale orders.

    The ledger starts from `positions` (signed: YES positive, NO negative). A
    filled bid raises a ticker's position and a filled ask lowers it; as a
    reduce_only order, neither fills past zero. `fills` caps what the order
    on a ticker fills (default: all it asks for). `reply` says what that order
    answers: "fill" (a 2xx with the fill count, the default), "raise" (it
    fills, then the client sees a transport error), "no-fill-count" (it fills,
    then a 2xx with no count), "over" (it fills, then a 2xx count above the
    request) or "error" (an HTTP 400; nothing fills). `outside` moves a
    ticker's position by that much right after its order, as a trade outside
    this run would. A ticker in `lag` reads its old position once after its
    order, as a lagging ledger does, and one in `lag_reads` for that many
    reads; one in `unreadable` reads fine before its order and fails after
    it; one in `down` never reads. Every read, pacer place and POST is
    recorded in `events`, in order, and every body in `bodies`.
    """

    def __init__(self, positions, *, fills=None, reply=None, outside=None, lag=(),
                 unreadable=(), down=(), part=None, lag_reads=None, part_reads=None):
        self.positions = dict(positions)
        self.fills = dict(fills or {})
        self.reply = dict(reply or {})
        self.outside = dict(outside or {})
        self.lag = set(lag)
        # Ticker -> how many reads after its order still show its old position
        self.lag_reads = dict(lag_reads or {})
        # Ticker -> the position its first read after its order shows, as a
        # ledger that has recorded only part of the order's fills does
        self.part = dict(part or {})
        # Ticker -> how many reads after its order show that part (default 1)
        self.part_reads = dict(part_reads or {})
        self.unreadable = set(unreadable)
        self.down = set(down)
        self.posted: set = set()
        # Ticker -> [the position its next reads show, how many reads left]
        self.stale: dict = {}
        self.events: list = []
        self.bodies: list = []

    def post(self, client, method, path, body):
        """Stand-in for trader.signed_request_json."""
        assert (method, path) == ("POST", V2_ORDER_PATH)
        assert body["reduce_only"] is True
        ticker = body["ticker"]
        self.events.append(("post", ticker))
        self.bodies.append(dict(body))
        self.posted.add(ticker)
        asked = int(Decimal(body["count"]))
        reply = self.reply.get(ticker, "fill")
        if reply == "error":
            raise sdk_error(400, "Bad Request", '{"error":{"code":"bad_request","message":"bad"}}')
        held = self.positions.get(ticker, 0)
        # reduce_only: an ask closes YES, a bid closes NO, never past zero
        room = held if body["side"] == "ask" else -held
        filled = max(0, min(asked, room, self.fills.get(ticker, asked)))
        if ticker in self.lag:
            self.stale[ticker] = [held, 1]
        if ticker in self.lag_reads:
            self.stale[ticker] = [held, self.lag_reads[ticker]]
        if ticker in self.part:
            self.stale[ticker] = [self.part[ticker], self.part_reads.get(ticker, 1)]
        self.positions[ticker] = (held + (filled if body["side"] == "bid" else -filled)
                                  + self.outside.get(ticker, 0))
        if reply == "raise":
            raise ConnectionError("connection reset after the fill")
        if reply == "no-fill-count":
            return {"order": {"order_id": "ord-1"}}
        if reply == "over":
            return v2_resp(asked + 2, asked)
        return v2_resp(filled, asked)

    def read(self, **kwargs):
        """Stand-in for client.get_positions_without_preload_content."""
        ticker = kwargs["ticker"]
        self.events.append(("read", ticker))
        if ticker in self.down or (ticker in self.unreadable and ticker in self.posted):
            raise RuntimeError("positions endpoint down")
        if ticker in self.stale:
            shown, left = self.stale[ticker]
            if left <= 1:
                del self.stale[ticker]
            else:
                self.stale[ticker][1] = left - 1
            return positions_resp(ticker, shown)
        return positions_resp(ticker, self.positions.get(ticker, 0))


class TestBuildSaleOrderV2:
    """The body that sells held contracts: reduce_only and immediate_or_cancel,
    an ask for a held YES and a YES bid for a held NO."""

    def test_a_yes_sale_is_a_reduce_only_ask(self):
        body = trader._build_sale_order_v2(_sale_market("KX-A", shard=2), "yes", 5,
                                           Decimal("0.45"))
        uuid.UUID(body.pop("client_order_id"))
        assert body == {
            "ticker": "KX-A", "side": "ask", "price": "0.4500", "count": "5.00",
            "time_in_force": "immediate_or_cancel",
            "self_trade_prevention_type": config.V2_SELF_TRADE_PREVENTION_TYPE,
            "exchange_index": 2, "reduce_only": True, "post_only": False,
        }

    def test_a_no_sale_is_a_reduce_only_yes_bid(self):
        body = trader._build_sale_order_v2(_sale_market("KX-B", shard=3), "no", 7,
                                           Decimal("0.5600"))
        uuid.UUID(body.pop("client_order_id"))
        assert body == {
            "ticker": "KX-B", "side": "bid", "price": "0.5600", "count": "7.00",
            "time_in_force": "immediate_or_cancel",
            "self_trade_prevention_type": config.V2_SELF_TRADE_PREVENTION_TYPE,
            "exchange_index": 3, "reduce_only": True, "post_only": False,
        }

    def test_the_sides_come_from_the_one_side_table(self):
        assert trader._V2_LEG_SIDE["close_yes"] == "ask"
        assert trader._V2_LEG_SIDE["close_no"] == "bid"

    def test_a_side_other_than_yes_or_no_is_refused(self):
        with pytest.raises(ValueError):
            trader._build_sale_order_v2(_sale_market("KX-A"), "maybe", 5, Decimal("0.45"))


class TestSaleFillCount:
    """_sale_fill_count reads a sale order's reply: any whole count from 0 to
    the count asked is an answer (a partial fill is normal); anything else is
    unknown (None). It never raises."""

    @pytest.mark.parametrize("data, expected", [
        ({"order": {"fill_count": 5}}, 5),
        ({"order": {"fill_count": 3}}, 3),
        ({"order": {"fill_count": 0}}, 0),
        ({"order": {"fill_count_fp": "4.00"}}, 4),
        ({"fill_count": 2}, 2),
        ({"order": "not an order", "fill_count": 2}, 2),
        ({"order": {"fill_count": 6}}, None),
        ({"order": {"fill_count": -1}}, None),
        ({"order": {"fill_count_fp": "2.5"}}, None),
        ({"order": {"fill_count_fp": "NaN"}}, None),
        ({"order": {"fill_count_fp": "Infinity"}}, None),
        ({"order": {"fill_count": "many"}}, None),
        ({"order": {}}, None),
        ([], None),
        ("accepted", None),
        (None, None),
    ])
    def test_it_reads_a_whole_count_in_range(self, data, expected):
        assert trader._sale_fill_count(data, 5) == expected


class TestSellPositions:
    """sell_positions sells each plan with reduce_only immediate_or_cancel
    orders, one place on the write pacer per POST, never retried; an unclear
    reply is judged by how the account's position moved."""

    @pytest.fixture
    def sleeps(self, monkeypatch):
        """The pauses taken, instead of waiting."""
        taken: list = []
        monkeypatch.setattr(trader.time, "sleep", taken.append)
        return taken

    @staticmethod
    def _sell(monkeypatch, exchange, plans, *, dry_run=False):
        """Run sell_positions against the exchange, with a pacer that records places."""
        monkeypatch.setattr(trader, "signed_request_json", exchange.post)
        pacer = MagicMock()
        pacer.acquire.side_effect = lambda: exchange.events.append(("pace",)) or 0.0
        monkeypatch.setattr(trader, "_ORDER_WRITE_PACER", pacer)
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(side_effect=exchange.read)
        results = trader.sell_positions(client, plans, dry_run=dry_run)
        # Every place is in turn: nothing takes the hedge lane or holds a place
        pacer.acquire_hedge.assert_not_called()
        pacer.acquire_with_hold.assert_not_called()
        return results

    def test_no_plans_send_nothing(self, monkeypatch):
        exchange = _SaleExchange({})
        assert self._sell(monkeypatch, exchange, []) == []
        assert exchange.events == []

    def test_a_held_yes_is_sold_by_an_ask_and_a_held_no_by_a_yes_bid(
        self, monkeypatch, caplog,
    ):
        yes_plan = _sale_plan((_held("KX-A", "yes", shard=2), [[0.45, 10]]),
                              partner=_paid_out("KX-P", "no"))
        no_plan = _sale_plan((_held("KX-B", "no", shard=3), [[0.30, 10]]),
                             partner=_paid_out("KX-Q", "yes"))
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5})
        with caplog.at_level(logging.INFO):
            results = self._sell(monkeypatch, exchange, [yes_plan, no_plan])
        assert [(r.plan, r.status, r.sold, r.error) for r in results] == [
            (yes_plan, "sold", {"KX-A": 5}, None),
            (no_plan, "sold", {"KX-B": 5}, None),
        ]
        assert all(isinstance(r, SaleResult) for r in results)
        # Only the held markets get orders, in the plans' order
        yes_body, no_body = exchange.bodies
        assert (yes_body["ticker"], yes_body["side"], yes_body["price"],
                yes_body["exchange_index"]) == ("KX-A", "ask", "0.4500", 2)
        assert (no_body["ticker"], no_body["side"], no_body["price"],
                no_body["exchange_index"]) == ("KX-B", "bid", "0.7000", 3)
        for body in exchange.bodies:
            assert body["count"] == "5.00"
            assert body["reduce_only"] is True
            assert body["time_in_force"] == "immediate_or_cancel"
            assert body["self_trade_prevention_type"] == config.V2_SELF_TRADE_PREVENTION_TYPE
        assert exchange.positions == {"KX-A": 0, "KX-B": 0}
        lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Sold ")]
        assert lines == [
            "Sold 'Test position': 5 of 5 YES on KX-A sold (ask at 0.4500)",
            "Sold 'Test position': 5 of 5 NO on KX-B sold (YES bid at 0.7000, so"
            " 0.3000 or more a NO contract)",
        ]

    def test_the_read_before_the_post_comes_before_its_pacer_place(self, monkeypatch):
        plan = _sale_plan((_held("KX-A", "yes"), [[0.45, 10]]),
                          partner=_paid_out("KX-P", "no"))
        exchange = _SaleExchange({"KX-A": 5})
        self._sell(monkeypatch, exchange, [plan])
        assert exchange.events == [("read", "KX-A"), ("pace",), ("post", "KX-A")]

    def test_a_full_pair_sells_the_thinner_book_first_then_the_same_count(
        self, monkeypatch, caplog,
    ):
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5})
        plan = _pair_plan()
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [plan])
        assert (result.status, result.sold, result.error) == (
            "sold", {"KX-B": 5, "KX-A": 5}, None)
        first, second = exchange.bodies
        # KX-B leaves nothing on its walked bids: it goes first, at its walked bid
        assert (first["ticker"], first["side"], first["price"], first["count"]) == (
            "KX-B", "bid", "0.5000", "5.00")
        # KX-A's walk for 5 reaches 0.44; one level of slippage below it
        assert (second["ticker"], second["side"], second["price"], second["count"]) == (
            "KX-A", "ask", "0.4300", "5.00")
        assert SALE_HEDGE_SLIPPAGE_TICKS == 1
        assert exchange.positions == {"KX-A": 0, "KX-B": 0}
        [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Sold ")]
        assert line == (
            "Sold 'Test position': 5 of 5 NO on KX-B sold (YES bid at 0.5000, so 0.5000"
            " or more a NO contract), then 5 of 5 YES on KX-A sold (ask at 0.4300)"
        )

    def test_one_pacer_place_right_before_each_post(self, monkeypatch):
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5})
        self._sell(monkeypatch, exchange, [_pair_plan()])
        writes = [event for event in exchange.events if event[0] != "read"]
        assert writes == [("pace",), ("post", "KX-B"), ("pace",), ("post", "KX-A")]
        # Both markets are read before the first place is taken, so no
        # retried read stands between the two orders
        assert exchange.events == [
            ("read", "KX-B"), ("read", "KX-A"),
            ("pace",), ("post", "KX-B"), ("pace",), ("post", "KX-A"),
        ]

    def test_the_real_pacer_gives_one_place_per_post(self, monkeypatch):
        # conftest gives a fresh pacer; count its in-turn places
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5})
        monkeypatch.setattr(trader, "signed_request_json", exchange.post)
        spy = MagicMock(wraps=trader._ORDER_WRITE_PACER.acquire)
        monkeypatch.setattr(trader._ORDER_WRITE_PACER, "acquire", spy)
        client = MagicMock()
        client.get_positions_without_preload_content = MagicMock(side_effect=exchange.read)
        [result] = trader.sell_positions(client, [_pair_plan()], dry_run=False)
        assert result.status == "sold"
        assert spy.call_count == len(exchange.bodies) == 2

    def test_a_partial_first_order_means_the_second_sells_the_same_count(
        self, monkeypatch, caplog,
    ):
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5}, fills={"KX-B": 3})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert (result.status, result.sold) == ("partly_sold", {"KX-B": 3, "KX-A": 3})
        assert result.error == "sold 3 of 5 on each market"
        second = exchange.bodies[1]
        # KX-A's walk for 3 stays on its 0.45 level; one level below it
        assert (second["ticker"], second["count"], second["price"]) == ("KX-A", "3.00", "0.4400")
        # What is left is still an exact pair
        assert exchange.positions == {"KX-A": 2, "KX-B": -2}
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert any("still held, as an exact pair" in w for w in warnings)

    def test_a_second_order_that_falls_short_is_unbalanced(self, monkeypatch, caplog):
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5}, fills={"KX-A": 2})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert (result.status, result.sold) == ("unbalanced", {"KX-B": 5, "KX-A": 2})
        assert result.error == (
            "sold 5 NO on KX-B but only 2 YES on KX-A: KX-B holds nothing,"
            " KX-A holds 3 YES contracts"
        )
        assert exchange.positions == {"KX-A": 3, "KX-B": 0}
        [critical] = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        assert critical.startswith("SALE LEFT A PAIR UNBALANCED for 'Test position'")
        assert "KX-B now holds nothing and KX-A holds 3 YES contracts" in critical
        assert "Sell the extra 3 YES contracts on KX-A by hand in the Kalshi UI" in critical

    def test_a_first_order_that_fills_nothing_sends_no_second(self, monkeypatch):
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5}, fills={"KX-B": 0})
        [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert (result.status, result.sold) == ("not_sold", {"KX-B": 0, "KX-A": 0})
        assert [body["ticker"] for body in exchange.bodies] == ["KX-B"]

    def test_a_raise_with_a_moved_position_counts_the_move(self, monkeypatch, sleeps, caplog):
        plan = _sale_plan((_held("KX-A", "yes"), [[0.45, 10]]),
                          partner=_paid_out("KX-P", "no"))
        exchange = _SaleExchange({"KX-A": 5}, fills={"KX-A": 4}, reply={"KX-A": "raise"})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [plan])
        assert (result.status, result.sold) == ("partly_sold", {"KX-A": 4})
        # The count came from the account, not the reply
        assert result.decided_by_account is True
        # The account is read after the raise and, since it moved less than
        # the whole order, read again after each pause of the schedule; the
        # last reading decides
        assert exchange.events == [("read", "KX-A"), ("pace",), ("post", "KX-A"),
                                   ("read", "KX-A"), ("read", "KX-A"), ("read", "KX-A"),
                                   ("read", "KX-A")]
        assert sleeps == list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS)
        # The error is logged on one line
        assert any(r.getMessage() == (
            "Sale order on KX-A raised, so the account decides how many sold:"
            " ConnectionError: connection reset after the fill") for r in caplog.records)

    def test_a_raise_then_a_lagging_ledger_is_read_again(self, monkeypatch, sleeps):
        plan = _sale_plan((_held("KX-A", "yes"), [[0.45, 10]]),
                          partner=_paid_out("KX-P", "no"))
        exchange = _SaleExchange({"KX-A": 5}, reply={"KX-A": "raise"}, lag={"KX-A"})
        [result] = self._sell(monkeypatch, exchange, [plan])
        # The first read after the order still shows 5; the re-read shows the
        # sale, and no further re-read is made
        assert (result.status, result.sold) == ("sold", {"KX-A": 5})
        assert result.decided_by_account is True
        assert sleeps == [config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS[0]]
        assert exchange.events[-2:] == [("read", "KX-A"), ("read", "KX-A")]

    def test_a_ledger_that_lags_past_the_first_re_read_is_read_again(self, monkeypatch,
                                                                     sleeps):
        # The pair's first order fills all 5 and its reply raises, and the
        # ledger shows nothing sold for two reads after it: the third reading
        # shows the sale, so the second order sells 5 too and the pair stays
        # balanced (one re-read would have read 0 and sent nothing on KX-A,
        # leaving KX-A's 5 YES held alone)
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5}, reply={"KX-B": "raise"},
                                 lag_reads={"KX-B": 2})
        [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert (result.status, result.sold) == ("sold", {"KX-B": 5, "KX-A": 5})
        assert result.decided_by_account is True
        # It stops at the reading that shows the whole count
        assert sleeps == list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS[:2])
        assert [(b["ticker"], b["count"]) for b in exchange.bodies] == [
            ("KX-B", "5.00"), ("KX-A", "5.00")]
        assert exchange.positions == {"KX-A": 0, "KX-B": 0}

    def test_a_ledger_that_lags_through_every_re_read_decides_on_its_last_reading(
        self, monkeypatch, sleeps,
    ):
        # Past the schedule the last reading decides: here it still shows
        # nothing sold, so nothing is sent on KX-A. The sale is marked as
        # decided by the account, which main._run_prod then checks against
        # the positions listing
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5}, reply={"KX-B": "raise"},
                                 lag_reads={"KX-B": 4})
        [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert (result.status, result.sold) == ("not_sold", {"KX-B": 0, "KX-A": 0})
        assert result.decided_by_account is True
        assert sleeps == list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS)
        assert [b["ticker"] for b in exchange.bodies] == ["KX-B"]

    def test_a_reply_that_says_how_many_sold_is_not_decided_by_the_account(
        self, monkeypatch, sleeps,
    ):
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5}, fills={"KX-B": 3})
        [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert (result.status, result.decided_by_account) == ("partly_sold", False)
        assert sleeps == []

    def test_an_error_reply_with_an_unmoved_position_sold_nothing(self, monkeypatch, sleeps):
        plan = _sale_plan((_held("KX-A", "yes"), [[0.45, 10]]),
                          partner=_paid_out("KX-P", "no"))
        exchange = _SaleExchange({"KX-A": 5}, reply={"KX-A": "error"})
        [result] = self._sell(monkeypatch, exchange, [plan])
        assert (result.status, result.sold, result.error) == (
            "not_sold", {"KX-A": 0}, "the sale order filled nothing")
        assert result.decided_by_account is True
        # Read again after each pause before it counts as nothing sold
        assert sleeps == list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS)

    @pytest.mark.parametrize("reply", ["over", "no-fill-count"])
    def test_a_reply_without_a_usable_count_reads_the_account(self, monkeypatch, sleeps,
                                                              reply):
        plan = _sale_plan((_held("KX-A", "yes"), [[0.45, 10]]),
                          partner=_paid_out("KX-P", "no"))
        exchange = _SaleExchange({"KX-A": 5}, reply={"KX-A": reply})
        [result] = self._sell(monkeypatch, exchange, [plan])
        assert (result.status, result.sold) == ("sold", {"KX-A": 5})
        assert result.decided_by_account is True
        assert exchange.events[-1] == ("read", "KX-A")

    def test_an_unreadable_position_is_manual_review_with_no_second_order(
        self, monkeypatch, sleeps, caplog,
    ):
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5}, reply={"KX-B": "raise"},
                                 unreadable={"KX-B"})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert (result.status, result.sold) == ("manual_review", {"KX-A": 0})
        assert [body["ticker"] for body in exchange.bodies] == ["KX-B"]
        # The read after the raise failed at once: read outside the except
        # clause, its error does not carry the transport error as its cause,
        # so it is not retried with pauses as a passing network fault
        assert sleeps == []
        [critical] = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        assert critical.startswith("SALE OUTCOME UNKNOWN for 'Test position'")
        assert "an unknown number of 5 NO on KX-B sold" in critical
        assert "nothing sent on KX-A, which still holds 5 YES contracts" in critical
        assert "Kalshi UI" in critical

    def test_an_unknown_second_order_is_manual_review_naming_both_markets(
        self, monkeypatch, sleeps, caplog,
    ):
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5}, reply={"KX-A": "raise"},
                                 unreadable={"KX-A"})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert (result.status, result.sold) == ("manual_review", {"KX-B": 5})
        [critical] = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        assert "5 of 5 NO on KX-B sold" in critical
        assert "an unknown number of 5 YES on KX-A sold" in critical
        assert "Check both positions in the Kalshi UI" in critical

    def test_a_lone_order_that_cannot_be_judged_is_manual_review(self, monkeypatch, sleeps,
                                                                 caplog):
        plan = _sale_plan((_held("KX-A", "yes"), [[0.45, 10]]),
                          partner=_paid_out("KX-P", "no"))
        exchange = _SaleExchange({"KX-A": 5}, reply={"KX-A": "raise"}, unreadable={"KX-A"})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [plan])
        assert (result.status, result.sold) == ("manual_review", {})
        [critical] = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        assert "check the position on KX-A in the Kalshi UI" in critical

    def test_a_held_no_whose_reply_raised_counts_its_move_toward_zero(
        self, monkeypatch, sleeps,
    ):
        # KX-B (NO, -5) goes first; 3 fill, then the reply raises. The account
        # reads -2: a move of 3 toward zero, so 3 are sold on each market
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5}, fills={"KX-B": 3},
                                 reply={"KX-B": "raise"})
        [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert (result.status, result.sold) == ("partly_sold", {"KX-B": 3, "KX-A": 3})
        assert [(b["ticker"], b["count"]) for b in exchange.bodies] == [
            ("KX-B", "5.00"), ("KX-A", "3.00")]
        assert exchange.positions == {"KX-A": 2, "KX-B": -2}
        # A move short of the whole order is read again after each pause
        # before it counts
        assert sleeps == list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS)

    def test_a_partly_recorded_fill_is_read_again_before_the_second_order(
        self, monkeypatch, sleeps,
    ):
        # KX-B's order fills all 5 but the reply raises, and the first read
        # after it shows only 2 of them (-3): the re-read shows all 5, so the
        # second order sells 5 too and the pair stays balanced
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5}, reply={"KX-B": "raise"},
                                 part={"KX-B": -3})
        [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert (result.status, result.sold) == ("sold", {"KX-B": 5, "KX-A": 5})
        assert [(b["ticker"], b["count"]) for b in exchange.bodies] == [
            ("KX-B", "5.00"), ("KX-A", "5.00")]
        assert sleeps == [config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS[0]]
        assert exchange.positions == {"KX-A": 0, "KX-B": 0}

    def test_a_fill_recorded_in_part_past_the_first_re_read_is_read_again(
        self, monkeypatch, sleeps,
    ):
        # The first two readings after KX-B's order show only 2 of its 5
        # fills: the third shows all 5, so the second order sells 5 (one
        # re-read would have sold 2 on KX-A, leaving 3 YES on KX-A held alone
        # while the run reported a balanced part-sale)
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5}, reply={"KX-B": "raise"},
                                 part={"KX-B": -3}, part_reads={"KX-B": 2})
        [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert (result.status, result.sold) == ("sold", {"KX-B": 5, "KX-A": 5})
        assert [(b["ticker"], b["count"]) for b in exchange.bodies] == [
            ("KX-B", "5.00"), ("KX-A", "5.00")]
        assert sleeps == list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS[:2])
        assert exchange.positions == {"KX-A": 0, "KX-B": 0}

    def test_a_failed_read_after_short_readings_is_manual_review(self, monkeypatch, sleeps):
        # Two readings show only 2 of KX-B's 5 sold, then the positions
        # endpoint fails: no reading is safe to act on, so the count is
        # unknown and nothing is sent on KX-A
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5}, reply={"KX-B": "raise"},
                                 part={"KX-B": -3}, part_reads={"KX-B": 2})
        original = exchange.read
        reads = {"KX-B": 0}

        def read(**kwargs):
            """Fail KX-B's fourth read: the before-read, two short reads, then down."""
            if kwargs["ticker"] == "KX-B":
                reads["KX-B"] += 1
                if reads["KX-B"] == 4:
                    exchange.events.append(("read", "KX-B"))
                    raise RuntimeError("positions endpoint down")
            return original(**kwargs)

        exchange.read = read
        [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert (result.status, result.sold) == ("manual_review", {"KX-A": 0})
        assert result.decided_by_account is True
        assert [b["ticker"] for b in exchange.bodies] == ["KX-B"]
        assert sleeps == list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS[:2])

    def test_a_partial_move_then_a_failed_re_read_is_manual_review(
        self, monkeypatch, sleeps,
    ):
        # The first read after KX-B's order shows a partial move, then the
        # positions endpoint fails: neither reading is safe to act on, so the
        # count is unknown and the second order is not sent
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5}, reply={"KX-B": "raise"},
                                 part={"KX-B": -3})
        original = exchange.read
        reads = {"KX-B": 0}

        def read(**kwargs):
            """Fail KX-B's third read: the before-read, the partial read, then down."""
            if kwargs["ticker"] == "KX-B":
                reads["KX-B"] += 1
                if reads["KX-B"] == 3:
                    exchange.events.append(("read", "KX-B"))
                    raise RuntimeError("positions endpoint down")
            return original(**kwargs)

        exchange.read = read
        [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert result.status == "manual_review"
        assert [b["ticker"] for b in exchange.bodies] == ["KX-B"]

    @pytest.mark.parametrize("reply", ["raise", "no-fill-count"])
    def test_a_held_no_read_again_through_a_lagging_ledger(self, monkeypatch, sleeps, reply):
        # The first read after KX-B's order still shows -5; the re-read shows 0
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5}, reply={"KX-B": reply},
                                 lag={"KX-B"})
        [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert (result.status, result.sold) == ("sold", {"KX-B": 5, "KX-A": 5})
        assert sleeps == [config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS[0]]
        assert exchange.positions == {"KX-A": 0, "KX-B": 0}

    @pytest.mark.parametrize("outside", [
        # A YES bought outside the run: the position moves away from zero
        3,
        # More sold than the order asked for
        -2,
    ])
    def test_a_lone_move_the_order_cannot_explain_is_manual_review(
        self, monkeypatch, sleeps, caplog, outside,
    ):
        plan = _sale_plan((_held("KX-A", "yes"), [[0.45, 10]]),
                          partner=_paid_out("KX-P", "no"))
        exchange = _SaleExchange({"KX-A": 5}, fills={"KX-A": 5 if outside < 0 else 0},
                                 reply={"KX-A": "raise"}, outside={"KX-A": outside})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [plan])
        assert (result.status, result.sold) == ("manual_review", {})
        assert len(exchange.bodies) == 1
        assert any(r.levelno == logging.CRITICAL for r in caplog.records)

    @pytest.mark.parametrize("outside", [2, -9])
    def test_a_first_move_the_order_cannot_explain_sends_no_second(
        self, monkeypatch, sleeps, outside,
    ):
        # KX-B (NO, -5) fills all 5, then reads 2 (a move of 7) or -9 (a move
        # of -4, away from zero): neither is a count the order could have sold
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5}, reply={"KX-B": "raise"},
                                 outside={"KX-B": outside})
        [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert (result.status, result.sold) == ("manual_review", {"KX-A": 0})
        assert [body["ticker"] for body in exchange.bodies] == ["KX-B"]

    @pytest.mark.parametrize("positions, error", [
        ({"KX-A": 5, "KX-B": -3},
         "not sent: KX-B now holds 3 NO contracts; the plan holds 5 NO contracts"),
        ({"KX-A": 3, "KX-B": -5},
         "not sent: KX-A now holds 3 YES contracts; the plan holds 5 YES contracts"),
        ({"KX-A": 5, "KX-B": 5},
         "not sent: KX-B now holds 5 YES contracts; the plan holds 5 NO contracts"),
    ])
    def test_a_pair_whose_holding_changed_sends_nothing(self, monkeypatch, caplog,
                                                        positions, error):
        exchange = _SaleExchange(positions)
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert (result.status, result.sold, result.error) == (
            "not_sold", {"KX-B": 0, "KX-A": 0}, error)
        # Both markets are read; nothing is sent
        assert exchange.events == [("read", "KX-B"), ("read", "KX-A")]
        assert exchange.positions == positions
        assert any(r.levelno == logging.WARNING and r.getMessage() == (
            f"Not sold 'Test position': {error[len('not sent: '):]}; nothing sent")
            for r in caplog.records)

    def test_a_lone_market_that_cannot_be_read_first_sends_nothing(self, monkeypatch):
        plan = _sale_plan((_held("KX-A", "yes"), [[0.45, 10]]),
                          partner=_paid_out("KX-P", "no"))
        exchange = _SaleExchange({"KX-A": 5}, down={"KX-A"})
        [result] = self._sell(monkeypatch, exchange, [plan])
        assert (result.status, result.sold, result.error) == (
            "not_sold", {"KX-A": 0}, "not sent: the position on KX-A could not be read")
        assert exchange.bodies == []

    def test_a_sub_cent_grid_sells_at_its_own_levels(self, monkeypatch):
        grid = {"structure": "center_deci_edge_centi_cent",
                "ranges": CENTER_DECI_EDGE_CENTI_BANDS}
        # A lone YES walked to 0.0098, on the 0.0001 band at the bottom
        lone = _sale_plan((_held("KX-C", "yes", **grid), [[0.0099, 2], [0.0098, 10]]),
                          partner=_paid_out("KX-P", "no"))
        # A pair at the 0.99 boundary: KX-B (NO walked to 0.0099, a YES bid at
        # 0.9901) is the thinner book and goes first; KX-A's walk for 5
        # reaches 0.99, and one 0.0001 tick below it rounds back up to 0.99
        pair = _sale_plan((_held("KX-A", "yes", **grid), [[0.9902, 2], [0.99, 10]]),
                          (_held("KX-B", "no", **grid), [[0.0099, 5]]))
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5, "KX-C": 5})
        results = self._sell(monkeypatch, exchange, [lone, pair])
        assert [r.status for r in results] == ["sold", "sold"]
        assert [(b["ticker"], b["side"], b["price"]) for b in exchange.bodies] == [
            ("KX-C", "ask", "0.0098"), ("KX-B", "bid", "0.9901"), ("KX-A", "ask", "0.9900")]

    def test_a_dry_run_sends_and_reads_nothing(self, monkeypatch, caplog):
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [_pair_plan()], dry_run=True)
        assert (result.status, result.sold, result.error) == (
            "simulated", {"KX-B": 5, "KX-A": 5}, None)
        assert exchange.events == []
        [line] = [r.getMessage() for r in caplog.records if "[DRY RUN]" in r.getMessage()]
        assert line == (
            "[DRY RUN] Would sell 'Test position': 5 NO contracts on KX-B (YES bid at"
            " 0.5000, so 0.5000 or more a NO contract), then 5 YES contracts on KX-A"
            " (ask at 0.4300)"
        )

    def test_nothing_is_sent_once_the_no_leg_mapping_is_disproven(self, monkeypatch):
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_DISPROVEN", True)
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5})
        [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert (result.status, result.sold, result.error) == (
            "not_sold", {"KX-B": 0, "KX-A": 0},
            "not sent: V2 NO-leg mapping disproven earlier in this run")
        assert exchange.events == []

    def test_on_equal_depth_the_first_ticker_goes_first(self, monkeypatch):
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5})
        plan = _sale_plan((_held("KX-B", "no"), [[0.50, 5]]),
                          (_held("KX-A", "yes"), [[0.45, 5]]))
        self._sell(monkeypatch, exchange, [plan])
        assert [body["ticker"] for body in exchange.bodies] == ["KX-A", "KX-B"]

    def test_the_thinner_book_goes_first_whichever_side_it_is(self, monkeypatch):
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5})
        plan = _sale_plan((_held("KX-A", "yes"), [[0.45, 5]]),
                          (_held("KX-B", "no"), [[0.50, 40]]))
        self._sell(monkeypatch, exchange, [plan])
        assert [body["ticker"] for body in exchange.bodies] == ["KX-A", "KX-B"]

    @pytest.mark.parametrize("plan", [
        # No held market
        seller.SalePlan(title="Test position", legs=(_paid_out("KX-P", "no"),), count=5,
                        cost_dollars=2.0, ladders={}, walked={}, proceeds_dollars=0.0,
                        profits=(), days_left=10, level=0.8),
        # A count that is not a whole number
        dataclasses.replace(
            _sale_plan((_held("KX-A", "yes"), [[0.45, 10]])),
            legs=(dataclasses.replace(_held("KX-A", "yes"), count=5.0),)),
        # No walked bid for the held market
        dataclasses.replace(_sale_plan((_held("KX-A", "yes"), [[0.45, 10]])), walked={}),
        # Two held markets on one side
        _sale_plan((_held("KX-A", "yes"), [[0.45, 10]]), (_held("KX-B", "yes"), [[0.45, 10]])),
    ])
    @pytest.mark.parametrize("dry_run", [False, True])
    def test_a_plan_its_orders_cannot_be_built_for_sends_nothing(self, monkeypatch, caplog,
                                                                 plan, dry_run):
        # A dry run checks the plan too, so it reports a sale only where a
        # live run would try one
        exchange = _SaleExchange({"KX-A": 5, "KX-B": 5})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [plan], dry_run=dry_run)
        assert (result.status, result.sold) == ("not_sold", {})
        assert result.error.startswith("not sent: ")
        assert exchange.events == []
        assert not any("[DRY RUN]" in r.getMessage() for r in caplog.records)
        assert any(r.levelno == logging.ERROR and r.getMessage().startswith("Not sold ")
                   for r in caplog.records)

    @pytest.mark.parametrize("change, error", [
        # Which side is held decides whether the order is an ask or a YES bid
        pytest.param({"side": None}, "KX-A has no readable side held", id="no-side"),
        # The market's price steps and shard would be another market's
        pytest.param({"market": _sale_market("KX-Z")}, "KX-A's market is not the one held",
                     id="another-market"),
        # Every order names the exchange shard its market trades on
        pytest.param({"market": _sale_market("KX-A", shard=None)}, "KX-A has no readable shard",
                     id="no-shard"),
        # True is an int in Python, but it is no shard number
        pytest.param({"market": _sale_market("KX-A", shard=True)}, "KX-A has no readable shard",
                     id="true-as-shard"),
    ])
    @pytest.mark.parametrize("pair", [False, True], ids=["lone", "pair"])
    @pytest.mark.parametrize("dry_run", [False, True], ids=["live", "dry"])
    def test_a_market_its_order_cannot_be_built_for_stops_the_sale(
        self, monkeypatch, caplog, change, error, pair, dry_run,
    ):
        # One fault on one held market stops the whole sale before anything is
        # read or sent. In a pair the fault is on KX-A, whose order would go
        # second: KX-B must not be sold alone, which would leave half a pair.
        good = _pair_plan() if pair else _sale_plan((_held("KX-A", "yes"), _LADDER_A),
                                                    partner=_paid_out("KX-P", "no"))
        first, *rest = good.legs
        plan = dataclasses.replace(good, legs=(dataclasses.replace(first, **change), *rest))
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [plan], dry_run=dry_run)
        assert (result.status, result.sold, result.error) == (
            "not_sold", {}, f"not sent: {error}")
        assert exchange.events == []
        assert any(r.levelno == logging.ERROR and error in r.getMessage()
                   for r in caplog.records)

    @pytest.mark.parametrize("ladder", [None, [], [[1.0, 5]], [[0.45, 0]]],
                             ids=["missing", "empty", "price-of-1", "size-of-0"])
    @pytest.mark.parametrize("dry_run", [False, True], ids=["live", "dry"])
    def test_a_pair_with_an_unreadable_bid_ladder_sends_nothing(self, monkeypatch, ladder,
                                                                dry_run):
        # A pair's orders read both markets' bids: they decide which market is
        # sold first and how low the second order may go
        good = _pair_plan()
        ladders = {t: levels for t, levels in {**good.ladders, "KX-A": ladder}.items()
                   if levels is not None}
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5})
        [result] = self._sell(monkeypatch, exchange,
                              [dataclasses.replace(good, ladders=ladders)], dry_run=dry_run)
        assert (result.status, result.sold, result.error) == (
            "not_sold", {}, "not sent: KX-A has no readable bid ladder")
        assert exchange.events == []

    def test_a_lone_market_is_sold_without_a_bid_ladder(self, monkeypatch):
        # A lone market's one order is priced at its walked bid and never
        # reads the ladder, so a missing one must not keep it from being sold
        plan = dataclasses.replace(
            _sale_plan((_held("KX-A", "yes"), _LADDER_A), partner=_paid_out("KX-P", "no")),
            ladders={})
        exchange = _SaleExchange({"KX-A": 5})
        [result] = self._sell(monkeypatch, exchange, [plan])
        assert (result.status, result.sold, result.error) == ("sold", {"KX-A": 5}, None)
        assert [(b["ticker"], b["price"]) for b in exchange.bodies] == [("KX-A", "0.4400")]

    def test_an_unexpected_error_is_recorded_and_the_rest_still_sell(self, monkeypatch, caplog):
        real = trader._sell_one
        broken = _pair_plan()

        def sell_one(client, plan, *, dry_run):
            if plan is broken:
                raise RuntimeError("boom")
            return real(client, plan, dry_run=dry_run)

        monkeypatch.setattr(trader, "_sell_one", sell_one)
        other = _sale_plan((_held("KX-C", "yes"), [[0.45, 10]]),
                           partner=_paid_out("KX-P", "no"))
        exchange = _SaleExchange({"KX-C": 5})
        with caplog.at_level(logging.INFO):
            results = self._sell(monkeypatch, exchange, [broken, other])
        assert [(r.status, r.sold) for r in results] == [
            ("manual_review", {}), ("sold", {"KX-C": 5})]
        assert results[0].error == "unexpected error: RuntimeError: boom"
        assert any(r.levelno == logging.CRITICAL and "UNKNOWN" in r.getMessage()
                   for r in caplog.records)


# Bid ladders for selling 13 a side: KX-A's 13 stay on its 0.45 level (7 left
# there); KX-B's take its whole 0.50 level, so KX-B is thinner and is sold first
_TRIM_LADDER_A = [[0.45, 20], [0.44, 30]]
_TRIM_LADDER_B = [[0.50, 13], [0.49, 5]]


def _trim_plan(sell: int = 13, held: int | None = 30, *, held_b: int | None = None,
               title: str = "Test position") -> seller.SalePlan:
    """A Kelly trim's plan: sells `sell` of the `held` YES on KX-A and NO on KX-B
    (`held_b` on KX-B when given)."""
    a = dataclasses.replace(_held("KX-A", "yes", sell), held=held)
    b = dataclasses.replace(_held("KX-B", "no", sell), held=held if held_b is None else held_b)
    plan = _sale_plan((a, _TRIM_LADDER_A), (b, _TRIM_LADDER_B), title=title)
    return dataclasses.replace(plan, level=None, kind=config.SALE_KIND_KELLY_TRIM)


def _lone_trim_plan(sell: int = 43, held: int = 129, *,
                    title: str = "Test position") -> seller.SalePlan:
    """A Kelly trim of a lone leg, as seller.plan_trims builds it: sells `sell` of the
    `held` NO on KX-B, whose earlier partner KX-P (YES) paid out. The partner is the
    plan's second leg, with no market and no holding, and has no ladder or walk."""
    leg = dataclasses.replace(_held("KX-B", "no", sell), held=held)
    plan = _sale_plan((leg, [[0.86, 100], [0.85, 100]]),
                      partner=_paid_out("KX-P", "yes", sell), title=title)
    return dataclasses.replace(plan, level=None, kind=config.SALE_KIND_KELLY_TRIM)


class TestSellPartOfAHolding:
    """Selling part of a holding (a Kelly trim): a leg's `count` is the contracts
    to sell and `held` the contracts held. Orders are sized on `count`, the
    account must still hold exactly `held`, and what is left is counted from
    `held`."""

    _sell = staticmethod(TestSellPositions._sell)

    @pytest.fixture
    def sleeps(self, monkeypatch):
        """Records each pause instead of sleeping."""
        taken: list = []
        monkeypatch.setattr(trader.time, "sleep", taken.append)
        return taken

    def test_thirteen_of_thirty_are_sold_on_each_market(self, monkeypatch, caplog):
        exchange = _SaleExchange({"KX-A": 30, "KX-B": -30})
        plan = _trim_plan()
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [plan])
        assert (result.plan, result.status, result.sold, result.error) == (
            plan, "sold", {"KX-B": 13, "KX-A": 13}, None)
        assert result.decided_by_account is False
        first, second = exchange.bodies
        # Both orders are sized 13, never the 30 held: the thinner book first at
        # its walked bid, then the other one tick below the bid its walk reaches
        assert (first["ticker"], first["side"], first["price"], first["count"]) == (
            "KX-B", "bid", "0.5000", "13.00")
        assert (second["ticker"], second["side"], second["price"], second["count"]) == (
            "KX-A", "ask", "0.4400", "13.00")
        for body in exchange.bodies:
            assert body["reduce_only"] is True
            assert body["time_in_force"] == "immediate_or_cancel"
        # Seventeen are still held on each side
        assert exchange.positions == {"KX-A": 17, "KX-B": -17}
        # Each market was read once, before the first order, and never after
        assert exchange.events == [
            ("read", "KX-B"), ("read", "KX-A"),
            ("pace",), ("post", "KX-B"), ("pace",), ("post", "KX-A"),
        ]
        [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Sold ")]
        assert line == (
            "Sold 'Test position': 13 of 13 NO (of 30 held) on KX-B sold (YES bid at 0.5000,"
            " so 0.5000 or more a NO contract), then 13 of 13 YES (of 30 held) on KX-A sold"
            " (ask at 0.4400)"
        )

    @pytest.mark.parametrize("positions, error", [
        # Holding exactly what the plan sells is not holding what it was made on
        ({"KX-A": 30, "KX-B": -13},
         "not sent: KX-B now holds 13 NO contracts; the plan holds 30 NO contracts"),
        ({"KX-A": 13, "KX-B": -30},
         "not sent: KX-A now holds 13 YES contracts; the plan holds 30 YES contracts"),
        ({"KX-A": 29, "KX-B": -30},
         "not sent: KX-A now holds 29 YES contracts; the plan holds 30 YES contracts"),
        ({"KX-A": 30, "KX-B": -31},
         "not sent: KX-B now holds 31 NO contracts; the plan holds 30 NO contracts"),
        ({"KX-A": 30, "KX-B": 30},
         "not sent: KX-B now holds 30 YES contracts; the plan holds 30 NO contracts"),
        ({"KX-A": 30},
         "not sent: KX-B now holds nothing; the plan holds 30 NO contracts"),
    ])
    def test_a_holding_that_is_not_the_plans_sends_nothing(self, monkeypatch, caplog,
                                                           positions, error):
        exchange = _SaleExchange(positions)
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [_trim_plan()])
        assert (result.status, result.sold, result.error) == (
            "not_sold", {"KX-B": 0, "KX-A": 0}, error)
        assert exchange.events == [("read", "KX-B"), ("read", "KX-A")]
        assert exchange.bodies == [] and exchange.positions == positions

    def test_a_first_order_that_fills_part_leaves_an_exact_pair(self, monkeypatch, caplog):
        exchange = _SaleExchange({"KX-A": 30, "KX-B": -30}, fills={"KX-B": 10})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [_trim_plan()])
        assert (result.status, result.sold) == ("partly_sold", {"KX-B": 10, "KX-A": 10})
        assert result.error == "sold 10 of 13 on each market"
        assert exchange.bodies[1]["count"] == "10.00"
        assert exchange.positions == {"KX-A": 20, "KX-B": -20}
        # What is still held is counted from the 30 held, not from the 13 asked
        [warning] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert warning == (
            "Partly sold 'Test position': 10 of 13 NO (of 30 held) on KX-B sold (YES bid at"
            " 0.5000, so 0.5000 or more a NO contract), then 10 of 10 YES (of 30 held) on"
            " KX-A sold (ask at 0.4400); the other 20 on each market are still held, as an"
            " exact pair"
        )

    def test_a_second_order_that_falls_short_names_what_each_market_holds(self, monkeypatch,
                                                                          caplog):
        exchange = _SaleExchange({"KX-A": 30, "KX-B": -30}, fills={"KX-A": 9})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [_trim_plan()])
        assert (result.status, result.sold) == ("unbalanced", {"KX-B": 13, "KX-A": 9})
        assert result.error == (
            "sold 13 NO on KX-B but only 9 YES on KX-A: KX-B holds 17 NO contracts,"
            " KX-A holds 21 YES contracts"
        )
        assert exchange.positions == {"KX-A": 21, "KX-B": -17}
        [critical] = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        assert critical.startswith("SALE LEFT A PAIR UNBALANCED for 'Test position'")
        assert "KX-B now holds 17 NO contracts and KX-A holds 21 YES contracts" in critical
        assert "Sell the extra 4 YES contracts on KX-A by hand in the Kalshi UI" in critical

    def test_an_unreadable_reply_is_judged_by_how_far_the_position_moved(self, monkeypatch,
                                                                         sleeps):
        # The first order fills all 13 but its reply is lost: KX-B moving from -30
        # to -17 shows the whole order filled, though the market is far from flat
        exchange = _SaleExchange({"KX-A": 30, "KX-B": -30}, reply={"KX-B": "raise"})
        [result] = self._sell(monkeypatch, exchange, [_trim_plan()])
        assert (result.status, result.sold) == ("sold", {"KX-B": 13, "KX-A": 13})
        assert result.decided_by_account is True
        # The move was the whole order at the first read: no pause, no re-read
        assert sleeps == []
        assert exchange.positions == {"KX-A": 17, "KX-B": -17}

    def test_an_unreadable_reply_after_a_part_fill_sells_the_same_part(self, monkeypatch,
                                                                       sleeps):
        exchange = _SaleExchange({"KX-A": 30, "KX-B": -30}, fills={"KX-B": 10},
                                 reply={"KX-B": "no-fill-count"})
        [result] = self._sell(monkeypatch, exchange, [_trim_plan()])
        assert (result.status, result.sold) == ("partly_sold", {"KX-B": 10, "KX-A": 10})
        assert result.decided_by_account is True
        # Short of the 13 asked, so the account is read again after each pause
        assert sleeps == list(config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS)
        assert exchange.bodies[1]["count"] == "10.00"
        assert exchange.positions == {"KX-A": 20, "KX-B": -20}

    def test_an_unknown_first_order_names_the_whole_holding_left_on_the_other(
        self, monkeypatch, sleeps, caplog,
    ):
        exchange = _SaleExchange({"KX-A": 30, "KX-B": -30}, reply={"KX-B": "raise"},
                                 unreadable={"KX-B"})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [_trim_plan()])
        assert (result.status, result.sold) == ("manual_review", {"KX-A": 0})
        assert [body["ticker"] for body in exchange.bodies] == ["KX-B"]
        [critical] = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
        assert "nothing sent on KX-A, which still holds 30 YES contracts." in critical

    def test_a_move_past_the_order_is_not_a_count_it_sold(self, monkeypatch, sleeps):
        # The reply is lost and the position moved 15, more than the 13 asked
        # (something else traded)
        exchange = _SaleExchange({"KX-A": 30, "KX-B": -30}, reply={"KX-B": "raise"},
                                 outside={"KX-B": 2})
        [result] = self._sell(monkeypatch, exchange, [_trim_plan()])
        assert (result.status, result.sold) == ("manual_review", {"KX-A": 0})
        assert [body["ticker"] for body in exchange.bodies] == ["KX-B"]

    def test_a_dry_run_names_the_part_and_the_holding(self, monkeypatch, caplog):
        exchange = _SaleExchange({"KX-A": 30, "KX-B": -30})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [_trim_plan()], dry_run=True)
        # The plan's count, never the holding, is what a dry run reports as sold
        assert (result.status, result.sold, result.error) == (
            "simulated", {"KX-B": 13, "KX-A": 13}, None)
        assert exchange.events == []
        [line] = [r.getMessage() for r in caplog.records if "[DRY RUN]" in r.getMessage()]
        assert line == (
            "[DRY RUN] Would sell 'Test position': 13 NO contracts (of 30 held) on KX-B (YES"
            " bid at 0.5000, so 0.5000 or more a NO contract), then 13 YES contracts (of 30"
            " held) on KX-A (ask at 0.4400)"
        )

    def test_a_trim_that_sells_the_whole_holding_reads_as_a_whole_sale(self, monkeypatch,
                                                                       caplog):
        # held equal to count: every line is the one a take-profit sale logs
        exchange = _SaleExchange({"KX-A": 13, "KX-B": -13})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [_trim_plan(13, 13)])
        assert (result.status, result.sold) == ("sold", {"KX-B": 13, "KX-A": 13})
        assert exchange.positions == {"KX-A": 0, "KX-B": 0}
        [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Sold ")]
        assert line == (
            "Sold 'Test position': 13 of 13 NO on KX-B sold (YES bid at 0.5000, so 0.5000"
            " or more a NO contract), then 13 of 13 YES on KX-A sold (ask at 0.4400)"
        )
        assert "held)" not in caplog.text

    @pytest.mark.parametrize("held", [12, 0, -30, 30.0, True, "30"])
    @pytest.mark.parametrize("dry_run", [False, True])
    def test_a_holding_that_does_not_cover_the_sale_sends_nothing(self, monkeypatch, caplog,
                                                                  held, dry_run):
        # Fewer contracts held than sold, or a holding that is not a whole number
        exchange = _SaleExchange({"KX-A": 30, "KX-B": -30})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [_trim_plan(13, held)],
                                  dry_run=dry_run)
        assert (result.status, result.sold) == ("not_sold", {})
        assert result.error == ("not sent: KX-A has no whole number of contracts held that"
                                " covers the 13 to sell")
        assert exchange.events == []
        assert not any("[DRY RUN]" in r.getMessage() for r in caplog.records)

    @pytest.mark.parametrize("dry_run", [False, True])
    def test_two_markets_holding_different_numbers_send_nothing(self, monkeypatch, dry_run):
        exchange = _SaleExchange({"KX-A": 30, "KX-B": -40})
        [result] = self._sell(monkeypatch, exchange, [_trim_plan(13, 30, held_b=40)],
                              dry_run=dry_run)
        assert (result.status, result.sold) == ("not_sold", {})
        assert result.error == ("not sent: its two held markets do not hold the same number"
                                " of contracts")
        assert exchange.events == []

    def test_a_lone_market_sold_in_part_counts_what_is_left_from_its_holding(
        self, monkeypatch, caplog,
    ):
        # A lone market can be trimmed too (its partner has paid out): its leg
        # carries the holding, and the trader counts what is left from it
        leg = dataclasses.replace(_held("KX-A", "yes", 4), held=10)
        plan = dataclasses.replace(
            _sale_plan((leg, [[0.45, 10]]), partner=_paid_out("KX-P", "no")),
            level=None, kind=config.SALE_KIND_KELLY_TRIM)
        exchange = _SaleExchange({"KX-A": 10}, fills={"KX-A": 3})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [plan])
        assert (result.status, result.sold, result.error) == (
            "partly_sold", {"KX-A": 3}, "sold 3 of 4")
        assert exchange.bodies[0]["count"] == "4.00"
        [warning] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert warning == (
            "Partly sold 'Test position': 3 of 4 YES (of 10 held) on KX-A sold (ask at"
            " 0.4500); still held: 7 YES contracts on KX-A"
        )
        # Sold in full, six are left and the sale is "sold"
        exchange = _SaleExchange({"KX-A": 10})
        [result] = self._sell(monkeypatch, exchange, [plan])
        assert (result.status, result.sold) == ("sold", {"KX-A": 4})
        assert exchange.positions == {"KX-A": 6}

    def test_a_lone_leg_trim_sends_one_reduce_only_order_for_the_count(self, monkeypatch,
                                                                       caplog):
        # 43 of the 129 NO held on KX-B: one order on KX-B, a reduce-only YES bid
        # (a held NO is sold by buying YES back), sized 43, never the 129 held. The
        # paid-out partner KX-P is neither read nor sold
        exchange = _SaleExchange({"KX-B": -129})
        plan = _lone_trim_plan()
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [plan])
        assert (result.plan, result.status, result.sold, result.error) == (
            plan, "sold", {"KX-B": 43}, None)
        assert result.decided_by_account is False
        [body] = exchange.bodies
        assert (body["ticker"], body["side"], body["count"]) == ("KX-B", "bid", "43.00")
        # A NO bought back at 0.14 or less is a NO sold at 0.86 or more
        assert body["price"] == "0.1400"
        assert body["reduce_only"] is True
        assert body["time_in_force"] == "immediate_or_cancel"
        assert exchange.positions == {"KX-B": -86}
        assert exchange.events == [("read", "KX-B"), ("pace",), ("post", "KX-B")]
        [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Sold ")]
        assert line == ("Sold 'Test position': 43 of 43 NO (of 129 held) on KX-B sold"
                        " (YES bid at 0.1400, so 0.8600 or more a NO contract)")

    def test_a_lone_leg_trim_that_fills_part_leaves_the_rest_held(self, monkeypatch, caplog):
        exchange = _SaleExchange({"KX-B": -129}, fills={"KX-B": 30})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [_lone_trim_plan()])
        assert (result.status, result.sold, result.error) == (
            "partly_sold", {"KX-B": 30}, "sold 30 of 43")
        assert exchange.positions == {"KX-B": -99}
        # What is still held is counted from the 129 held, not from the 43 asked
        [warning] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert warning == ("Partly sold 'Test position': 30 of 43 NO (of 129 held) on KX-B"
                           " sold (YES bid at 0.1400, so 0.8600 or more a NO contract);"
                           " still held: 99 NO contracts on KX-B")

    def test_a_lone_leg_trim_waits_for_the_holding_it_was_made_on(self, monkeypatch):
        exchange = _SaleExchange({"KX-B": -43})
        [result] = self._sell(monkeypatch, exchange, [_lone_trim_plan()])
        assert (result.status, result.sold) == ("not_sold", {"KX-B": 0})
        assert result.error == ("not sent: KX-B now holds 43 NO contracts; the plan holds 129"
                                " NO contracts")
        assert exchange.bodies == [] and exchange.positions == {"KX-B": -43}

    def test_a_dry_run_names_a_lone_legs_part_and_holding(self, monkeypatch, caplog):
        exchange = _SaleExchange({"KX-B": -129})
        with caplog.at_level(logging.INFO):
            [result] = self._sell(monkeypatch, exchange, [_lone_trim_plan()], dry_run=True)
        assert (result.status, result.sold, result.error) == ("simulated", {"KX-B": 43}, None)
        assert exchange.events == []
        [line] = [r.getMessage() for r in caplog.records if "[DRY RUN]" in r.getMessage()]
        assert line == ("[DRY RUN] Would sell 'Test position': 43 NO contracts (of 129 held)"
                        " on KX-B (YES bid at 0.1400, so 0.8600 or more a NO contract)")

    def test_nothing_is_sent_once_the_no_leg_mapping_is_disproven(self, monkeypatch):
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_DISPROVEN", True)
        exchange = _SaleExchange({"KX-A": 30, "KX-B": -30})
        [result] = self._sell(monkeypatch, exchange, [_trim_plan()])
        assert (result.status, result.sold) == ("not_sold", {"KX-B": 0, "KX-A": 0})
        assert exchange.events == []


class TestSaleCountHelpers:
    """The account's evidence for an unclear sale: the move toward zero
    (_contracts_sold), read as a whole count from 0 to what was asked
    (_whole_count), and the check that a market still holds the plan's
    count before any order (_holding_problem)."""

    @pytest.mark.parametrize("before, after, side, expected", [
        (5.0, 2.0, "yes", 3.0),
        (-5.0, -2.0, "no", 3.0),
        (5.0, 8.0, "yes", -3.0),
        (-5.0, -8.0, "no", -3.0),
        (None, 2.0, "yes", None),
        (5.0, None, "no", None),
        (5.0, float("nan"), "yes", None),
        (float("inf"), 2.0, "yes", None),
    ])
    def test_contracts_sold_is_the_move_toward_zero(self, before, after, side, expected):
        assert trader._contracts_sold(before, after, side) == expected

    @pytest.mark.parametrize("value, expected", [
        (0.0, 0), (3.0, 3), (5.0, 5), (3.0000001, 3),
        (-1.0, None), (6.0, None), (2.5, None), (None, None),
    ])
    def test_whole_count_is_a_whole_number_from_zero_to_the_count(self, value, expected):
        assert trader._whole_count(value, 5) == expected

    @pytest.mark.parametrize("side, before, expected", [
        ("yes", 5.0, None),
        ("no", -5.0, None),
        ("yes", 5.0000001, None),
        ("no", 5.0, "KX-A now holds 5 YES contracts; the plan holds 5 NO contracts"),
        ("yes", 4.0, "KX-A now holds 4 YES contracts; the plan holds 5 YES contracts"),
        ("yes", 0.0, "KX-A now holds nothing; the plan holds 5 YES contracts"),
        ("yes", None, "the position on KX-A could not be read"),
        ("no", float("nan"), "the position on KX-A could not be read"),
    ])
    def test_holding_problem_wants_the_plans_count_on_its_side(self, side, before, expected):
        assert trader._holding_problem(_held("KX-A", side), before) == expected

    @pytest.mark.parametrize("side, before, expected", [
        ("yes", 30.0, None),
        ("no", -30.0, None),
        # Exactly the 13 the plan sells is not the 30 it was made on
        ("yes", 13.0, "KX-A now holds 13 YES contracts; the plan holds 30 YES contracts"),
        ("no", -13.0, "KX-A now holds 13 NO contracts; the plan holds 30 NO contracts"),
        ("yes", 31.0, "KX-A now holds 31 YES contracts; the plan holds 30 YES contracts"),
        ("no", 30.0, "KX-A now holds 30 YES contracts; the plan holds 30 NO contracts"),
        ("yes", None, "the position on KX-A could not be read"),
    ])
    def test_holding_problem_wants_the_holding_of_a_part_sale(self, side, before, expected):
        # A plan that sells 13 of 30: the account must still hold the 30
        leg = dataclasses.replace(_held("KX-A", side, 13), held=30)
        assert trader._holding_problem(leg, before) == expected

    def test_plan_holding_is_the_held_count_when_a_leg_carries_one(self):
        whole = _held("KX-A", "yes", 5)
        part = dataclasses.replace(whole, held=30)
        assert (trader._plan_holding(whole), trader._plan_holding(part)) == (5, 30)
        # A leg with no such field at all sells everything it counts
        assert trader._plan_holding(SimpleNamespace(count=7)) == 7
        # The note a log line adds appears only when part is sold
        assert (trader._held_note(whole), trader._held_note(part)) == ("", " (of 30 held)")
        assert trader._held_note(dataclasses.replace(whole, held=5)) == ""


class TestSaleOrdersAreSentOnce:
    """Syntax-tree checks: a sale order is one POST after one pacer place,
    never retried, and the sale path never reads a reply as a buy leg's."""

    _SALE_FUNCTIONS = ("sell_positions", "_sell_one", "_sell_plan", "_sell_lone", "_sell_pair",
                       "_simulate_sale", "_sell_leg", "_submit_sale_v2", "_sale_fill_count",
                       "_plan_holding", "_held_note", "_holding_problem")

    @staticmethod
    def _calls(fn) -> list[ast.Call]:
        return [node for node in ast.walk(ast.parse(textwrap.dedent(inspect.getsource(fn))))
                if isinstance(node, ast.Call)]

    def test_submit_sale_v2_makes_one_post_after_one_pacer_place(self):
        # The place is the caller's pace, a required keyword with no default,
        # so no sale order can be sent without one
        calls = self._calls(trader._submit_sale_v2)
        posts = [c for c in calls
                 if isinstance(c.func, ast.Name) and c.func.id == "signed_request_json"]
        places = [c for c in calls if isinstance(c.func, ast.Name) and c.func.id == "pace"]
        assert len(posts) == 1 and len(places) == 1
        assert places[0].lineno < posts[0].lineno
        tree = ast.parse(textwrap.dedent(inspect.getsource(trader._submit_sale_v2)))
        assert not any(isinstance(node, (ast.For, ast.While, ast.Try)) for node in ast.walk(tree))
        assert not _calls_retry_wrapper(trader._submit_sale_v2)
        pace = inspect.signature(trader._submit_sale_v2).parameters["pace"]
        assert pace.kind is inspect.Parameter.KEYWORD_ONLY
        assert pace.default is inspect.Parameter.empty
        # The one pace every sale order gets: its sale's _SaleWrites.take, one
        # place in turn on the shared pacer
        take = self._calls(trader._SaleWrites.take)
        assert [ast.unparse(c.func) for c in take] == ["self._pacer.acquire"]
        built = [ast.unparse(c) for c in self._calls(trader._sell_one)
                 if isinstance(c.func, ast.Name) and c.func.id == "_SaleWrites"]
        assert built == ["_SaleWrites(_ORDER_WRITE_PACER)"]

    def test_only_submit_sale_v2_posts_on_the_sale_path(self):
        for name in self._SALE_FUNCTIONS:
            if name == "_submit_sale_v2":
                continue
            called = {c.func.id for c in self._calls(getattr(trader, name))
                      if isinstance(c.func, ast.Name)}
            assert "signed_request_json" not in called, name

    def test_the_sale_path_never_reads_a_reply_as_a_buy_leg(self):
        # _v2_fill_status raises on a partial fill, a normal outcome for a sale
        for name in self._SALE_FUNCTIONS:
            called = {c.func.id for c in self._calls(getattr(trader, name))
                      if isinstance(c.func, ast.Name)}
            assert not called & {"_v2_fill_status", "_submit_order_v2"}, name


class TestEachSaleSaysWhetherItSent:
    """A sale's SaleResult says whether a sale order of it went out (sent):
    True once one took its place on the write pacer (_SaleWrites.take), which
    it does just before its POST, one whose POST raised included; False when
    the sale was stopped before its first order. _sell_one reads it off the
    sale's _SaleWrites when the sale ends, so no path that ends a sale sets
    it. A "not_sold" sale can be either: an order that filled nothing sent
    one, a refused plan sent none."""

    @pytest.fixture(autouse=True)
    def _no_pauses(self, monkeypatch):
        """The ledger re-reads' pauses, skipped."""
        monkeypatch.setattr(trader.time, "sleep", lambda s: None)

    @staticmethod
    def _lone() -> seller.SalePlan:
        """A lone held YES on KX-A (5 contracts) whose partner has paid out."""
        return _sale_plan((_held("KX-A", "yes"), [[0.45, 10]]), partner=_paid_out("KX-P", "no"))

    @staticmethod
    def _sell(monkeypatch, exchange, plans, *, dry_run=False) -> list:
        """Run sell_positions as TestSellPositions does, checking each flag against the pacer.

        Plans are sold one at a time, so each plan's places are the pacer
        places recorded between its first event and the next plan's.
        """
        results = []
        for plan in plans:
            start = len(exchange.events)
            [result] = TestSellPositions._sell(monkeypatch, exchange, [plan], dry_run=dry_run)
            places = [e for e in exchange.events[start:] if e == ("pace",)]
            # The flag says exactly whether this sale took a place
            assert result.sent is bool(places)
            results.append(result)
        return results

    @pytest.mark.parametrize(
        "positions, options, status",
        [
            pytest.param({"KX-A": 5}, {}, "sold", id="sold"),
            # The order went out and filled nothing
            pytest.param({"KX-A": 5}, {"fills": {"KX-A": 0}}, "not_sold", id="filled-nothing"),
            # The POST raised after the fill; the account says what sold
            pytest.param({"KX-A": 5}, {"reply": {"KX-A": "raise"}}, "sold", id="post-raised"),
            # An HTTP 400: the POST raised and nothing filled
            pytest.param({"KX-A": 5}, {"reply": {"KX-A": "error"}}, "not_sold",
                         id="post-refused"),
            # The reply does not say how many sold and the account cannot be
            # read after the order: the count is unknown
            pytest.param({"KX-A": 5}, {"reply": {"KX-A": "no-fill-count"},
                                       "unreadable": {"KX-A"}}, "manual_review",
                         id="count-unknown"),
        ],
    )
    def test_a_lone_sale_that_took_a_place_for_its_order_says_it_sent(
        self, monkeypatch, positions, options, status,
    ):
        exchange = _SaleExchange(positions, **options)
        [result] = self._sell(monkeypatch, exchange, [self._lone()])
        assert (result.status, result.sent) == (status, True)
        assert len(exchange.bodies) == 1

    def test_a_pair_sale_says_it_sent(self, monkeypatch):
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5})
        [result] = self._sell(monkeypatch, exchange, [_pair_plan()])
        assert (result.status, result.sent) == ("sold", True)

    @pytest.mark.parametrize(
        "positions, options, error",
        [
            # A held market no longer holds what the plan was made on
            pytest.param({"KX-A": 3}, {}, "not sent: KX-A now holds 3 YES contracts;"
                         " the plan holds 5 YES contracts", id="holding-changed"),
            pytest.param({"KX-A": 5}, {"down": {"KX-A"}},
                         "not sent: the position on KX-A could not be read",
                         id="holding-unread"),
        ],
    )
    def test_a_sale_refused_before_its_order_sent_nothing(
        self, monkeypatch, positions, options, error,
    ):
        exchange = _SaleExchange(positions, **options)
        [result] = self._sell(monkeypatch, exchange, [self._lone()])
        assert (result.status, result.error, result.sent) == ("not_sold", error, False)
        assert exchange.bodies == []

    def test_a_sale_stopped_by_an_earlier_disproof_sent_nothing(self, monkeypatch):
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_DISPROVEN", True)
        exchange = _SaleExchange({"KX-A": 5})
        [result] = self._sell(monkeypatch, exchange, [self._lone()])
        assert (result.status, result.sent) == ("not_sold", False)
        assert result.error == "not sent: V2 NO-leg mapping disproven earlier in this run"

    def test_a_plan_whose_orders_cannot_be_built_sent_nothing(self, monkeypatch):
        three = _sale_plan((_held("KX-A", "yes"), [[0.45, 10]]),
                           (_held("KX-B", "no"), [[0.50, 10]]),
                           (_held("KX-C", "yes"), [[0.40, 10]]))
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5, "KX-C": 5})
        [result] = self._sell(monkeypatch, exchange, [three])
        assert (result.status, result.sent) == ("not_sold", False)
        assert result.error == "not sent: it has 3 held markets, not 1 or 2"

    def test_a_dry_run_sale_sent_nothing(self, monkeypatch):
        exchange = _SaleExchange({"KX-A": 5, "KX-B": -5})
        [result] = self._sell(monkeypatch, exchange, [_pair_plan()], dry_run=True)
        assert (result.status, result.sent) == ("simulated", False)

    def test_a_sale_an_unexpected_error_stopped_counts_as_sent(self, monkeypatch):
        # What it sent before the error is unknown, so it is not taken as
        # sending nothing
        def broken(client, plan, writes, *, dry_run):
            raise RuntimeError("boom")

        monkeypatch.setattr(trader, "_sell_plan", broken)
        [result] = TestSellPositions._sell(monkeypatch, _SaleExchange({"KX-A": 5}),
                                           [self._lone()])
        assert (result.status, result.sent) == ("manual_review", True)
