"""
File: test_auth.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Offline unit tests for kalshi_betting.auth: client construction (the
    dev-key fallback, BS-19), the dollar-string -> floored-cents converter,
    and the per-shard balance read from the raw reply body (BS-10) —
    _balance_cents_by_shard's fallback chain (per-shard breakdown -> aggregate
    balance_dollars -> legacy integer cents), verify_auth against a faked raw
    response, and read_account_balance, which returns each shard's cash,
    Kalshi's value of the open positions (_positions_value_cents: integer
    cents, a dollar string by presence, or None when unreadable or outside
    0 to 2**53 cents) and the breakdown entries whose cash was left out
    (cash_left_out; cash_complete is True when there are none).

    TestClientSendsEachRequestOnce checks that the client build_client makes
    sends an order at most once: urllib3 (the connection library under the
    Kalshi SDK) reconnects up to 3 times when it could not open the
    connection (the network connection, or its TLS handshake through
    auth._HandshakeCheckedConnection), before any byte of a request is sent,
    sends a GET once more at once after a dropped connection or a read
    timeout, and never sends a POST again, nor retries a TLS error in a reply
    or follows a redirect. So an order POST whose reply hits a TLS error,
    drops or times out goes out once; one whose first connection is refused,
    or whose first TLS handshake fails, goes out once on the next (an unwind
    too, which then closes the position); a read on a kept-open connection
    Kalshi closes just as the request goes out (the single-shot position
    re-read included) still gets its reply; and a read that fails is still
    tried again by _http.api_call_with_retry. It runs the real client, SDK,
    urllib3 pool, handshake check and HTTP parsing against local socket
    pairs, built from a throwaway RSA key made in the test, with every real
    network connection refused.

    TestEveryRequestHasATimeLimit checks, on the same scripted connections,
    that every request the client sends reaches urllib3 with
    config.KALSHI_REQUEST_TIMEOUT_SECONDS unless its caller set its own (the
    live dashboard's included), that an order whose reply stalls raises after
    its one send, that a read whose reply stalls is sent once more and then
    raises, that a NO leg whose order timed out is judged by the change in
    its position (trader._execute_one, with make_spec from test_trader), and
    that every connection carries the socket option that resets it when it
    is closed (SO_LINGER on, with 0 seconds).

    TestAnExpiredSignatureIsSignedAnewOnTheWire checks, on the same scripted
    connections, that a read urllib3 sends again with its first signature,
    and which Kalshi refuses because that signature has expired, is sent a
    third time by _http.api_call_with_retry, signed anew at a later time
    (SW-14). The SDK's signing clock is replaced by one the test moves.

Dependencies:
    Imports the kalshi_betting.auth, kalshi_betting._http,
    kalshi_betting.config, kalshi_betting.data_pull,
    kalshi_betting.live_dashboard and kalshi_betting.trader modules (build_client is called as
    auth.build_client, and its _HandshakeCheckedConnection and
    _HandshakeCheckedPool are checked and built on; _http.time.sleep is
    patched in the retry tests; the retry counts are read from config, and
    auth.KALSHI_REQUEST_TIMEOUT_SECONDS is patched to make a stall short; the
    position reads trader._position_count and _position_count_once, the
    unwind trader._rollback_no_leg, a whole pair through trader._execute_one,
    the live dashboard's live_dashboard._with_timeouts and the hourly data
    pull's data_pull._gate run on the scripted connections), make_spec from tests/test_trader.py, the
    names verify_auth, read_account_balance, AccountBalance,
    _balance_cents_by_shard, _positions_value_cents and _dollar_str_to_cents
    from kalshi_betting.auth, TLSHandshakeError from kalshi_betting._http,
    and DEFAULT_EXCHANGE_INDEX, PROD_URL and V2_ORDER_PATH from
    kalshi_betting.config. The request-once tests also use urllib3's pool
    manager table, connection, pool, retry and error classes (and patch
    urllib3.util.connection.create_connection, so no real network connection
    is made) and the cryptography package (for the throwaway key). The
    expired-signature test replaces the clock of the SDK's own signing module
    (kalshi_python_sync.auth.time) and reads the expired-signature code from
    config. Patches
    kalshi_betting.auth.SECRETS_FILE / PEM_FILE / DEV_PEM_FILE (module-level
    names, imported directly from config.py) with tmp_path fixture files.
    The client-construction tests patch kalshi_betting.auth.KalshiClient with
    a MagicMock so no real client is constructed, and use unittest.mock /
    SimpleNamespace to stand in for the SDK client and its RESTResponse;
    TestClientSendsEachRequestOnce builds a real client whose every
    connection is a local socket pair. No test makes a network connection.

Notes:
    build_client() monkey-patches cfg.api_key_id / cfg.private_key_pem onto a
    real Configuration object (see the CLAUDE.md "KalshiClient monkey-patch
    pattern" gotcha) — that pattern is intentional and must NOT be "fixed";
    the client-construction tests patch KalshiClient itself instead, so
    Configuration is still built for real (proving
    cfg.api_key_id/cfg.private_key_pem get set) but never handed to a live
    client. TestClientSendsEachRequestOnce builds a real client from a
    throwaway key, whose every connection is a local socket pair.

    The same-key-different-units trap is asserted explicitly: inside a
    balance_breakdown entry "balance" is a fixed-point DOLLAR STRING, while the
    TOP-LEVEL "balance" is legacy INTEGER CENTS. A test pins each.

    verify_auth() returns the FULL per-shard dict, not a single scalar — the
    old "shard-0 preferred over aggregate" behavior inverts here: shard-1
    funds are now visible in the result, not excluded from it. Sizing is
    portfolio-wide and lives in main.py (sum(shard_balances.values())), which
    is exercised in test_main.py, not here.

    The balance reply's top-level portfolio_value is integer cents and is the
    open positions' value alone — it never includes cash. The two
    HOLDING_PAYLOADS replies below, taken while positions were held, show it
    sitting under the cash balance, which a figure that included cash could
    not do; the pinned SDK's model describes it as "the current value of all
    positions held".
"""
import dataclasses
import errno
import http.client
import json
import logging
import socket
import ssl
import struct
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from kalshi_python_sync import auth as sdk_auth
from kalshi_python_sync.exceptions import ApiException
from urllib3 import poolmanager as urllib3_poolmanager
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPSConnectionPool
from urllib3.exceptions import (
    MaxRetryError,
    NewConnectionError,
    ProtocolError,
    ReadTimeoutError,
)
from urllib3.exceptions import SSLError as Urllib3SSLError
from urllib3.util import Retry
from urllib3.util import connection as urllib3_socket_connect

from kalshi_betting import _http, auth, config, data_pull, live_dashboard, trader
from kalshi_betting._http import TLSHandshakeError
from kalshi_betting.auth import (
    AccountBalance,
    _balance_cents_by_shard,
    _dollar_str_to_cents,
    _positions_value_cents,
    read_account_balance,
    verify_auth,
)
from kalshi_betting.config import DEFAULT_EXCHANGE_INDEX, PROD_URL, V2_ORDER_PATH

from .test_trader import make_spec


def _write_secrets(tmp_path, payload: dict):
    """
    Write a secrets.json-shaped fixture file and point auth.SECRETS_FILE at it.

    Args:
        tmp_path: pytest tmp_path fixture directory.
        payload (dict): Contents to serialize as the secrets file.

    Returns:
        pathlib.Path: Path to the written file.
    """
    path = tmp_path / "secrets.json"
    path.write_text(json.dumps(payload))
    return path


def balance_resp(status: int, body: dict) -> MagicMock:
    """
    Build a fake raw get_balance_without_preload_content response.

    Mirrors the .status / .data pattern used by fetch_json_page and by the
    fake responses in tests/test_http.py — the raw SDK variants return an
    object with a .status int and a .data bytes body rather than a modeled
    pydantic object.

    Args:
        status (int): HTTP status code.
        body (dict): JSON-serializable response body.

    Returns:
        MagicMock: Object with .status and .data set.
    """
    resp = MagicMock()
    resp.status = status
    resp.data = json.dumps(body).encode("utf-8")
    return resp


class TestBuildClientDevKeyFallback:
    """BS-19: dev_api_key is optional and must not be evaluated eagerly."""

    def test_dev_only_secrets_builds_client(self, tmp_path, monkeypatch):
        # Only dev_api_key present — the old eager .get() default evaluated
        # secrets["Kalshi-api-key"] regardless, raising KeyError even though
        # dev_api_key existed. This must now succeed.
        _write_secrets(tmp_path, {"dev_api_key": "dev-key-123"})
        pem = tmp_path / "kalshi_private_key.pem"
        pem.write_text("prod-pem")
        dev_pem = tmp_path / "kalshi_demo_private_key.pem"  # deliberately absent

        monkeypatch.setattr(auth, "SECRETS_FILE", tmp_path / "secrets.json")
        monkeypatch.setattr(auth, "PEM_FILE", pem)
        monkeypatch.setattr(auth, "DEV_PEM_FILE", dev_pem)

        fake_client_cls = MagicMock()
        with patch.object(auth, "KalshiClient", fake_client_cls):
            auth.build_client("dev")

        # cfg is the sole positional/keyword arg passed to KalshiClient(...)
        cfg = fake_client_cls.call_args.kwargs["configuration"]
        assert cfg.api_key_id == "dev-key-123"
        assert cfg.private_key_pem == "prod-pem"  # falls back to PEM_FILE (no dev PEM)

    def test_missing_dev_key_falls_back_to_prod_key(self, tmp_path, monkeypatch):
        # No dev_api_key at all — dev mode must fall back to Kalshi-api-key
        # rather than raising.
        _write_secrets(tmp_path, {"Kalshi-api-key": "prod-key-456"})
        pem = tmp_path / "kalshi_private_key.pem"
        pem.write_text("prod-pem")
        dev_pem = tmp_path / "kalshi_demo_private_key.pem"

        monkeypatch.setattr(auth, "SECRETS_FILE", tmp_path / "secrets.json")
        monkeypatch.setattr(auth, "PEM_FILE", pem)
        monkeypatch.setattr(auth, "DEV_PEM_FILE", dev_pem)

        fake_client_cls = MagicMock()
        with patch.object(auth, "KalshiClient", fake_client_cls):
            auth.build_client("dev")

        cfg = fake_client_cls.call_args.kwargs["configuration"]
        assert cfg.api_key_id == "prod-key-456"

    def test_neither_key_raises_keyerror(self, tmp_path, monkeypatch):
        _write_secrets(tmp_path, {"some_other_field": "irrelevant"})
        pem = tmp_path / "kalshi_private_key.pem"
        pem.write_text("prod-pem")

        monkeypatch.setattr(auth, "SECRETS_FILE", tmp_path / "secrets.json")
        monkeypatch.setattr(auth, "PEM_FILE", pem)
        monkeypatch.setattr(auth, "DEV_PEM_FILE", tmp_path / "no_such_dev.pem")

        with pytest.raises(KeyError):
            auth.build_client("dev")

    def test_prod_mode_requires_kalshi_api_key(self, tmp_path, monkeypatch):
        # dev_api_key present is irrelevant in prod mode — prod always requires
        # Kalshi-api-key specifically.
        _write_secrets(tmp_path, {"dev_api_key": "dev-key-123"})
        pem = tmp_path / "kalshi_private_key.pem"
        pem.write_text("prod-pem")

        monkeypatch.setattr(auth, "SECRETS_FILE", tmp_path / "secrets.json")
        monkeypatch.setattr(auth, "PEM_FILE", pem)

        with pytest.raises(KeyError):
            auth.build_client("prod")

    def test_prod_mode_builds_client_with_kalshi_api_key(self, tmp_path, monkeypatch):
        _write_secrets(tmp_path, {"Kalshi-api-key": "prod-key-789"})
        pem = tmp_path / "kalshi_private_key.pem"
        pem.write_text("prod-pem-text")

        monkeypatch.setattr(auth, "SECRETS_FILE", tmp_path / "secrets.json")
        monkeypatch.setattr(auth, "PEM_FILE", pem)

        fake_client_cls = MagicMock()
        with patch.object(auth, "KalshiClient", fake_client_cls):
            auth.build_client("prod")

        cfg = fake_client_cls.call_args.kwargs["configuration"]
        assert cfg.api_key_id == "prod-key-789"
        assert cfg.private_key_pem == "prod-pem-text"


# The exact live body observed on this account 2026-08-14. Top-level "balance"
# is integer cents; the breakdown entries carry dollar strings under "balance".
LIVE_PAYLOAD = {
    "balance": 114,
    "balance_breakdown": [
        {"balance": "1.1407", "exchange_index": 0},
        {"balance": "0.0000", "exchange_index": 1},
    ],
    "balance_dollars": "1.1407",
    "portfolio_value": 39796,
    "updated_ts": 1786699278,
}


def _raw_balance_response(payload: dict, status: int = 200) -> SimpleNamespace:
    """Build a raw-response stand-in for get_balance_without_preload_content.

    verify_auth bypasses the SDK's strict balance model and parses the JSON
    body itself, so mocks provide (status, data-bytes) exactly like the SDK's
    RESTResponse.
    """
    return SimpleNamespace(
        status=status,
        data=json.dumps(payload).encode("utf-8"),
        getheaders=lambda: {},
        reason="OK" if status == 200 else "Error",
    )


class TestDollarStrToCents:
    def test_live_fixed_point_string_is_floored(self):
        # "1.1407" is 114.07 cents — flooring must never report the extra cent
        # the account cannot actually spend.
        assert _dollar_str_to_cents("1.1407") == 114

    def test_sub_cent_precision_floors_not_rounds(self):
        # 12345.6 cents rounds to 12346 but must floor to 12345.
        assert _dollar_str_to_cents("123.456") == 12345

    def test_zero(self):
        assert _dollar_str_to_cents("0.0000") == 0

    def test_none_returns_none(self):
        assert _dollar_str_to_cents(None) is None

    def test_garbage_returns_none(self):
        assert _dollar_str_to_cents("garbage") is None

    def test_float_input_handled(self):
        assert _dollar_str_to_cents(1.14) == 114

    def test_int_input_handled(self):
        assert _dollar_str_to_cents(2) == 200


class TestBalanceCentsByShard:
    def test_live_payload_returns_all_shards(self):
        # Every shard is now visible — shard 1's $0.00 is included, not
        # silently excluded the way the old shard-0-only lookup would have.
        assert _balance_cents_by_shard(LIVE_PAYLOAD) == {0: 114, 1: 0}

    def test_multi_shard_both_nonzero(self):
        payload = {
            "balance_breakdown": [
                {"balance": "5.00", "exchange_index": 0},
                {"balance": "100.00", "exchange_index": 1},
            ],
            "balance_dollars": "105.00",
            "balance": 10500,
        }
        # Both shards' funds are visible — unlike the pre-multi-shard reader,
        # shard-1 collateral is no longer dropped from the result.
        assert _balance_cents_by_shard(payload) == {0: 500, 1: 10000}

    def test_no_breakdown_falls_back_to_balance_dollars(self):
        assert _balance_cents_by_shard({"balance_dollars": "42.50"}) == {
            DEFAULT_EXCHANGE_INDEX: 4250
        }

    def test_legacy_integer_payload_is_already_cents(self):
        # Sandbox shape. 5000 means $50.00 — running it through the dollar
        # converter would report $5,000.00.
        assert _balance_cents_by_shard({"balance": 5000}) == {
            DEFAULT_EXCHANGE_INDEX: 5000
        }

    def test_breakdown_with_no_parseable_entries_warns_and_uses_aggregate(self, caplog):
        payload = {
            "balance_breakdown": [{"exchange_index": "not-an-int", "balance": "100.00"}],
            "balance_dollars": "100.00",
        }
        with caplog.at_level(logging.WARNING):
            assert _balance_cents_by_shard(payload) == {DEFAULT_EXCHANGE_INDEX: 10000}
        assert any(
            "balance_breakdown" in rec.message and rec.levelno == logging.WARNING
            for rec in caplog.records
        )

    def test_malformed_entries_do_not_break_good_entries(self):
        payload = {
            "balance_breakdown": [
                "not-a-dict",
                None,
                {"exchange_index": None, "balance": "9.99"},
                {"exchange_index": "abc", "balance": "8.88"},
                {"balance": "7.77"},
                {"balance": "3.50", "exchange_index": DEFAULT_EXCHANGE_INDEX},
                {"balance": "6.25", "exchange_index": 1},
            ],
            "balance_dollars": "999.00",
        }
        # Only the two well-formed entries survive; the malformed ones are
        # skipped without aborting the scan of the good ones.
        assert _balance_cents_by_shard(payload) == {
            DEFAULT_EXCHANGE_INDEX: 350,
            1: 625,
        }

    def test_unparseable_entry_balance_is_skipped(self):
        # The only entry present is unparseable, so the breakdown yields
        # nothing and falls all the way through to the aggregate.
        payload = {
            "balance_breakdown": [{"balance": "garbage", "exchange_index": 0}],
            "balance_dollars": "12.00",
        }
        assert _balance_cents_by_shard(payload) == {DEFAULT_EXCHANGE_INDEX: 1200}

    def test_one_unparseable_entry_among_others_is_just_dropped(self):
        # A mix of one bad entry and one good entry: the good entry alone
        # is returned — no fallback to the aggregate, since something parsed.
        payload = {
            "balance_breakdown": [
                {"balance": "garbage", "exchange_index": 0},
                {"balance": "2.00", "exchange_index": 1},
            ],
            "balance_dollars": "999.00",
        }
        assert _balance_cents_by_shard(payload) == {1: 200}

    def test_left_out_names_each_entry_whose_cash_is_not_counted(self):
        payload = {
            "balance_breakdown": [
                "not-a-dict",
                {"exchange_index": None, "balance": "9.99"},
                {"exchange_index": 0, "balance": "garbage"},
                {"exchange_index": 1, "balance": "1.00"},
                {"exchange_index": 1, "balance": "2.00"},
                {"exchange_index": 2, "balance": "3.00"},
            ],
            "balance_dollars": "999.00",
        }
        left_out: list = []
        # Passing the list adds the report and never changes the cash returned
        assert (_balance_cents_by_shard(payload, left_out=left_out)
                == _balance_cents_by_shard(payload) == {1: 200, 2: 300})
        assert left_out == ["entry 0 is not an object",
                            "entry 1 names no readable exchange_index",
                            "shard 0: no readable balance",
                            "shard 1: an earlier entry, replaced by a later one"]

    @pytest.mark.parametrize("named, expected", [
        # Shard 0 has cash of its own, which the nameless entry must not replace
        ([{"exchange_index": 0, "balance": "3.50"}, {"exchange_index": 1, "balance": "2.00"}],
         {0: 350, 1: 200}),
        # Shard 0 is not listed, so the nameless entry must not make it appear
        ([{"exchange_index": 1, "balance": "2.00"}], {1: 200}),
    ])
    def test_an_entry_that_names_no_shard_is_left_out_not_read_as_shard_0(self, named, expected):
        # A shard is one of the exchange's separate pools of cash, and a trade
        # is paid from its own market's shard. Filing this cash under shard 0
        # by guess would claim money there that may sit elsewhere, so it is not
        # counted, and left_out names the entry: a run told that some cash is
        # missing trims no holding.
        payload = {"balance_breakdown": [*named, {"balance": "7.77"}],
                   "balance_dollars": "999.00"}
        left_out: list = []
        assert _balance_cents_by_shard(payload, left_out=left_out) == expected
        assert left_out == [f"entry {len(named)} names no readable exchange_index"]

    @pytest.mark.parametrize("payload", [
        # Nothing in the breakdown parsed, so the aggregate is returned
        {"balance_breakdown": [{"exchange_index": "x", "balance": "1.00"}],
         "balance_dollars": "5.00"},
        {"balance_dollars": "5.00"},
        {"balance": 500},
    ])
    def test_left_out_stays_empty_when_the_aggregate_is_returned(self, payload):
        # The aggregate counts every shard, so no shard's cash is missing from it
        left_out: list = []
        assert _balance_cents_by_shard(payload, left_out=left_out) == {
            DEFAULT_EXCHANGE_INDEX: 500}
        assert left_out == []

    def test_empty_payload_raises(self):
        with pytest.raises(ValueError):
            _balance_cents_by_shard({})

    def test_nonsense_payload_raises(self):
        with pytest.raises(ValueError):
            _balance_cents_by_shard({"nonsense": 1})

    def test_non_int_legacy_balance_raises(self):
        # A bool is an int subclass but a string is not — a stringy top-level
        # balance is not silently treated as cents.
        with pytest.raises(ValueError):
            _balance_cents_by_shard({"balance": "114"})


class TestVerifyAuth:
    def test_returns_full_shard_dict_from_raw_response(self):
        client = MagicMock()
        client.get_balance_without_preload_content = MagicMock(
            return_value=_raw_balance_response(LIVE_PAYLOAD)
        )

        result = verify_auth(client)

        assert result == {0: 114, 1: 0}
        assert isinstance(result, dict)
        # The modeled call must not be used — it deserializes through the
        # pinned SDK's strict pydantic balance model.
        client.get_balance.assert_not_called()
        client.get_balance_without_preload_content.assert_called_once()

    def test_log_line_contains_per_shard_breakdown_and_total(self, caplog):
        client = MagicMock()
        client.get_balance_without_preload_content = MagicMock(
            return_value=_raw_balance_response(LIVE_PAYLOAD)
        )
        with caplog.at_level(logging.INFO):
            verify_auth(client)
        assert any(
            "0: 114" in rec.message and "1: 0" in rec.message and "1.14" in rec.message
            for rec in caplog.records
        )

    def test_legacy_sandbox_payload(self):
        client = MagicMock()
        client.get_balance_without_preload_content = MagicMock(
            return_value=_raw_balance_response({"balance": 100000})
        )
        assert verify_auth(client) == {DEFAULT_EXCHANGE_INDEX: 100000}

    def test_non_2xx_raises_api_exception(self):
        # fetch_json_page must convert non-2xx statuses into ApiException so
        # bad credentials still fail loudly rather than parsing an error body.
        client = MagicMock()
        client.get_balance_without_preload_content = MagicMock(
            return_value=_raw_balance_response({"error": "unauthorized"}, status=401)
        )
        with pytest.raises(ApiException):
            verify_auth(client)


class TestUnparseableEntryBalanceWarns:
    def test_dropped_shard_funds_are_never_invisible(self, caplog):
        # Regression (adversarial review): an entry with a parseable index but
        # an unparseable balance silently vanished that shard's real funds
        # from sizing, the coverage audit, and the transfer planner. The drop
        # is still the safe behavior (under-sizing), but it must be LOUD.
        import logging as _logging
        payload = {
            "balance_breakdown": [
                {"exchange_index": 0, "balance": "10.0000"},
                {"exchange_index": 2, "amount_dollars": "500.0000"},  # drifted key
            ]
        }
        with caplog.at_level(_logging.WARNING):
            out = _balance_cents_by_shard(payload)
        assert out == {0: 1000}
        assert "shard 2" in caplog.text
        assert "NOT counted" in caplog.text


class TestVerifyAuthRetryAndDrift:
    """verify_auth's transport-level behaviour, distinct from the payload-shape
    coverage in TestVerifyAuth above: the api_call_with_retry wrapper it goes
    through, and the loud failure required of an unrecognized response shape.

    Both cases assert the SHARD DICT return type — verify_auth is no longer
    scalar-returning, so a 429 that recovers must yield {shard: cents}, not an
    int."""

    def test_retries_429_then_succeeds(self):
        # A transient 429 on a read-only GET must be retried, not fatal —
        # verify_auth is wrapped in api_call_with_retry (unlike order
        # submission and read_shard_balances, both deliberately single-shot).
        client = MagicMock()
        client.get_balance_without_preload_content = MagicMock(
            side_effect=[
                balance_resp(429, {"error": "slow down"}),
                balance_resp(200, {"balance": 100000}),
            ]
        )
        with patch.object(_http.time, "sleep") as sleep:
            assert auth.verify_auth(client) == {DEFAULT_EXCHANGE_INDEX: 100000}
        assert client.get_balance_without_preload_content.call_count == 2
        sleep.assert_called_once_with(2.0)

    def test_unknown_shape_raises(self):
        # No recognizable balance field at all — must fail loudly rather than
        # silently returning a wrong number. _balance_cents_by_shard raises
        # ValueError once every fallback tier has been exhausted.
        client = MagicMock()
        client.get_balance_without_preload_content = MagicMock(
            return_value=balance_resp(200, {"totally_unexpected_field": 1})
        )
        with patch.object(_http.time, "sleep"):
            with pytest.raises(ValueError):
                auth.verify_auth(client)


class TestBalanceFieldChosenByPresence:
    """TS-16: the breakdown field is chosen by PRESENCE, not truthiness.

    `entry.get("balance_dollars") or entry.get("balance")` discarded a numeric
    zero and read the stale legacy field instead, reporting a genuinely-empty
    shard as funded. That is the one OVER-statement this function can produce,
    in a module whose flooring rule and drop-with-a-warning rule both exist to
    guarantee the opposite. It feeds Kelly sizing, the MIN_BALANCE_CENTS gate,
    the shard-coverage audit and the transfer planner.
    """

    def test_numeric_zero_balance_dollars_is_honoured_not_skipped(self):
        payload = {"balance_breakdown": [
            {"exchange_index": 0, "balance_dollars": 0, "balance": "5.00"},
        ]}
        assert _balance_cents_by_shard(payload) == {0: 0}

    def test_float_zero_balance_dollars_is_honoured(self):
        payload = {"balance_breakdown": [
            {"exchange_index": 0, "balance_dollars": 0.0, "balance": "5.00"},
        ]}
        assert _balance_cents_by_shard(payload) == {0: 0}

    def test_empty_balance_dollars_reaches_the_warning_not_the_legacy_field(self, caplog):
        # "" is unparseable, not zero — it must drop the shard LOUDLY through
        # the existing warning rather than silently reading another field.
        payload = {
            "balance_breakdown": [
                {"exchange_index": 0, "balance_dollars": "", "balance": "5.00"},
            ],
            "balance_dollars": "7.00",
        }
        with caplog.at_level(logging.WARNING):
            out = _balance_cents_by_shard(payload)
        assert out == {DEFAULT_EXCHANGE_INDEX: 700}
        assert "NOT counted" in caplog.text

    def test_string_zero_still_reads_as_zero(self):
        # Regression guard: the string form was always correct (it is truthy),
        # which is exactly why the live payload never exposed the bug.
        payload = {"balance_breakdown": [
            {"exchange_index": 0, "balance_dollars": "0.0000"},
        ]}
        assert _balance_cents_by_shard(payload) == {0: 0}

    def test_duplicate_exchange_index_warns_and_keeps_last(self, caplog):
        # Last-win matches the previous behaviour and is as defensible as
        # first-win; being SILENT about a changed payload shape is not.
        payload = {"balance_breakdown": [
            {"exchange_index": 0, "balance": "1.00"},
            {"exchange_index": 0, "balance": "9.00"},
        ]}
        with caplog.at_level(logging.WARNING):
            out = _balance_cents_by_shard(payload)
        assert out == {0: 900}
        assert "more than once" in caplog.text

    def test_dollar_converter_distinguishes_zero_from_unparseable(self):
        # The converter was never the problem — pin that, so the fix can't be
        # "corrected" back into the caller.
        assert _dollar_str_to_cents(0) == 0
        assert _dollar_str_to_cents(0.0) == 0
        assert _dollar_str_to_cents("") is None


# The top-level fields of two live balance replies from this account while it
# held open positions. Their balance_breakdown was left out when they were
# printed, so here the cash comes from the balance_dollars aggregate on the
# default shard. portfolio_value sits below the cash: it is the positions'
# value alone.
HOLDING_PAYLOADS = [
    (
        {"balance": 13245, "balance_dollars": "132.4521",
         "portfolio_value": 7850, "updated_ts": 1790587734},
        13245, 7850,
    ),
    (
        {"balance": 11615, "balance_dollars": "116.1584",
         "portfolio_value": 9527, "updated_ts": 1790613502},
        11615, 9527,
    ),
]


def _balance_client(payload: dict) -> MagicMock:
    """
    Build a client stand-in whose raw balance call answers `payload` with 200.

    Args:
        payload (dict): The JSON body the balance read returns.

    Returns:
        MagicMock: A client whose get_balance_without_preload_content returns
            a raw 200 response carrying `payload`.
    """
    client = MagicMock()
    client.get_balance_without_preload_content = MagicMock(
        return_value=_raw_balance_response(payload)
    )
    return client


class TestReadAccountBalance:
    """read_account_balance: one retried GET /portfolio/balance that returns
    each shard's cash and Kalshi's value of the open positions.

    The value is meant to be added to the cash to get the amount trades are
    sized on, so it must be read in the right unit (integer cents, or a
    dollar string floored like every balance), must never be mistaken for a
    cash figure, and must come back None — never 0, never an error, never a
    slow conversion — when the reply carries nothing readable, so the caller
    can fall back to cash alone.
    verify_auth makes this same read and returns only the cash, so both keep
    one log line and one request."""

    def test_the_live_reply_gives_cash_by_shard_and_the_positions_value(self):
        # The cash parse is unchanged; portfolio_value comes back as is, in cents
        client = _balance_client(LIVE_PAYLOAD)
        assert read_account_balance(client) == AccountBalance({0: 114, 1: 0}, 39796)

    @pytest.mark.parametrize("payload, cash, positions", HOLDING_PAYLOADS)
    def test_replies_holding_positions_read_the_value_as_sent(
        self, payload, cash, positions,
    ):
        # The value sits below the cash, so it cannot include it: it is read
        # as sent and never added to or taken from the cash
        result = read_account_balance(_balance_client(payload))
        assert result.shard_cash_cents == {DEFAULT_EXCHANGE_INDEX: cash}
        assert result.positions_value_cents == positions
        assert positions < cash

    def test_one_get_on_the_raw_variant(self):
        # The modeled get_balance deserializes through the SDK's strict model
        client = _balance_client(LIVE_PAYLOAD)
        read_account_balance(client)
        client.get_balance_without_preload_content.assert_called_once()
        client.get_balance.assert_not_called()

    def test_the_auth_ok_line_is_unchanged_and_logged_once(self, caplog):
        with caplog.at_level(logging.INFO):
            read_account_balance(_balance_client(LIVE_PAYLOAD))
        lines = [r.getMessage() for r in caplog.records
                 if r.getMessage().startswith("Auth OK")]
        assert lines == ["Auth OK — balance by shard: {0: 114, 1: 0} (total $1.14)"]

    def test_verify_auth_is_the_same_read_returning_only_the_cash(self, caplog):
        # One request and one "Auth OK" line, whichever function is called
        client = _balance_client(LIVE_PAYLOAD)
        with caplog.at_level(logging.INFO):
            assert verify_auth(client) == {0: 114, 1: 0}
        client.get_balance_without_preload_content.assert_called_once()
        lines = [r.getMessage() for r in caplog.records
                 if r.getMessage().startswith("Auth OK")]
        assert lines == ["Auth OK — balance by shard: {0: 114, 1: 0} (total $1.14)"]

    def test_verify_auth_returns_the_cash_of_read_account_balance(self, monkeypatch):
        # One definition of the read: verify_auth hands back exactly the cash
        # dict read_account_balance built, not a second parse of its own
        cash = {0: 1, 3: 2}
        monkeypatch.setattr(auth, "read_account_balance",
                            lambda client: AccountBalance(cash, 5))
        assert verify_auth(MagicMock()) is cash

    def test_a_429_is_retried(self):
        # A read-only GET: a transient 429 must not end the run before it scans
        client = MagicMock()
        client.get_balance_without_preload_content = MagicMock(
            side_effect=[
                balance_resp(429, {"error": "slow down"}),
                balance_resp(200, LIVE_PAYLOAD),
            ]
        )
        with patch.object(_http.time, "sleep") as sleep:
            assert read_account_balance(client) == AccountBalance({0: 114, 1: 0}, 39796)
        assert client.get_balance_without_preload_content.call_count == 2
        sleep.assert_called_once_with(2.0)

    def test_bad_credentials_raise(self):
        client = MagicMock()
        client.get_balance_without_preload_content = MagicMock(
            return_value=_raw_balance_response({"error": "unauthorized"}, status=401)
        )
        with pytest.raises(ApiException):
            read_account_balance(client)

    def test_unparseable_cash_raises_whatever_the_positions_value(self):
        # Sizing on an unknown cash balance is worse than stopping the run
        client = _balance_client({"portfolio_value": 500, "nonsense": 1})
        with pytest.raises(ValueError):
            read_account_balance(client)

    def test_an_unreadable_positions_value_does_not_fail_the_read(self, caplog):
        # The cash parsed, so the read succeeds with no value and no WARNING:
        # the caller decides what sizing on cash alone means
        client = _balance_client({"balance": 100, "portfolio_value_dollars": "Infinity"})
        with caplog.at_level(logging.INFO):
            result = read_account_balance(client)
        assert result == AccountBalance({DEFAULT_EXCHANGE_INDEX: 100}, None)
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    def test_the_result_is_frozen(self):
        result = read_account_balance(_balance_client(LIVE_PAYLOAD))
        with pytest.raises(dataclasses.FrozenInstanceError):
            result.positions_value_cents = 0

    @pytest.mark.parametrize("breakdown, left_out", [
        ([{"exchange_index": 0, "balance": "40.0000"},
          {"exchange_index": 1, "balance": "20.0000"}], ()),
        ([{"exchange_index": 0, "balance": "forty"},
          {"exchange_index": 1, "balance": "20.0000"}], ("shard 0: no readable balance",)),
        ([{"exchange_index": None, "balance": "40.0000"},
          {"exchange_index": 1, "balance": "20.0000"}],
         ("entry 0 names no readable exchange_index",)),
        (["not-a-dict", {"exchange_index": 1, "balance": "20.0000"}],
         ("entry 0 is not an object",)),
        ([{"exchange_index": 0, "balance": "40.0000"},
          {"exchange_index": 0, "balance": "20.0000"}],
         ("shard 0: an earlier entry, replaced by a later one",)),
        # Two left out, each named, in the reply's order
        ([{"exchange_index": 0, "balance": "forty"}, "not-a-dict",
          {"exchange_index": 1, "balance": "20.0000"}],
         ("shard 0: no readable balance", "entry 1 is not an object")),
        # Nothing parsed: the aggregate, which counts every shard, is read
        ([{"exchange_index": "x", "balance": "40.0000"}], ()),
        # No breakdown at all: the aggregate again
        ([], ()),
    ], ids=["clean", "balance unreadable", "index unreadable", "not an object",
            "index repeated", "two left out", "aggregate after nothing parsed",
            "no breakdown"])
    def test_cash_complete_says_whether_every_entry_was_counted(self, breakdown, left_out):
        # A trim sized on cash that misses a shard would sell too much, so the
        # read names each entry whose cash it left out (the run then trims nothing)
        account = read_account_balance(_balance_client(
            {"balance_dollars": "60.0000", "balance_breakdown": breakdown}))
        assert account.cash_left_out == left_out
        assert account.cash_complete is (not left_out)

    def test_the_live_reply_and_the_sandbox_shape_count_every_shard(self):
        assert read_account_balance(_balance_client(LIVE_PAYLOAD)).cash_complete is True
        assert read_account_balance(_balance_client({"balance": 5000})).cash_complete is True
        # Built from two arguments it counts as complete, so tests comparing a
        # read with AccountBalance(cash, value) still hold
        assert AccountBalance({0: 1}, None).cash_complete is True
        assert AccountBalance({0: 1}, None).cash_left_out == ()

    def test_integer_cents_are_read_as_is_and_zero_is_an_answer(self):
        assert _positions_value_cents({"portfolio_value": 39796}) == 39796
        # Nothing held reads 0, not None: a real answer, not a missing one
        assert _positions_value_cents({"portfolio_value": 0}) == 0

    @pytest.mark.parametrize("dollars, cents", [
        ("78.5099", 7850),   # floored, never rounded up to 7851
        ("0", 0),
        ("0.0000", 0),
        (0, 0),              # a falsy answer is still an answer
        ("132.4521", 13245),
    ])
    def test_the_dollar_string_wins_by_presence(self, dollars, cents):
        # The integer field beside it is ignored whenever the dollar key is present
        payload = {"portfolio_value_dollars": dollars, "portfolio_value": 1}
        assert _positions_value_cents(payload) == cents

    @pytest.mark.parametrize("dollars", [
        "", None, "garbage", "-1.00", "-0.01", True, False, "NaN", "sNaN",
        "Infinity", "-Infinity", "1e999999", "-1e999999", float("inf"),
        float("nan"), [7850], {"v": "78.50"},
        "1e400", 1e308,            # finite, but beyond the bound
        "1e999990",                # far beyond it: no million-digit integer is built
        "90071992547409.93",       # one cent above 2**53 cents
    ])
    def test_an_unreadable_dollar_string_is_none_and_never_falls_back(self, dollars):
        # Chosen by presence: an unreadable dollar value is no value, and the
        # integer field is not consulted, so one reply's two spellings are
        # never mixed; a non-finite, overflowing or out-of-range value, or
        # one that is not a string or a plain number, raises nothing
        payload = {"portfolio_value_dollars": dollars, "portfolio_value": 500}
        assert _positions_value_cents(payload) is None

    def test_the_bound_is_2_to_the_53_cents_on_both_spellings(self):
        # Every whole number of cents up to 2**53 is exact in a float; the
        # bound itself is accepted and one cent more is not
        bound = 2 ** 53
        assert _positions_value_cents({"portfolio_value": bound}) == bound
        assert _positions_value_cents({"portfolio_value": bound + 1}) is None
        assert _positions_value_cents({"portfolio_value": 10 ** 400}) is None
        assert _positions_value_cents(
            {"portfolio_value_dollars": "90071992547409.92"}) == bound
        # Negative zero is zero, and a whole dollar amount spelled as a number reads
        assert _positions_value_cents({"portfolio_value_dollars": "-0.00"}) == 0
        assert _positions_value_cents({"portfolio_value_dollars": 78}) == 7800

    @pytest.mark.parametrize("dollars", ["1e999990", "1e400", "-1e999999", "Infinity"])
    def test_an_out_of_range_dollar_value_is_refused_before_any_conversion(
        self, dollars, monkeypatch,
    ):
        # Converting "1e999990" to cents would build an integer of a million
        # digits, which takes many seconds; the range check comes first, so
        # the converter is never reached
        def must_not_convert(value):
            raise AssertionError(f"converted {value!r}")
        monkeypatch.setattr(auth, "_dollar_str_to_cents", must_not_convert)
        assert _positions_value_cents({"portfolio_value_dollars": dollars}) is None

    def test_a_deeply_nested_dollar_value_is_never_turned_into_text(self):
        # Turning a deeply nested list into text raises RecursionError; the
        # reader refuses a list by its type first, so the value is None and the
        # balance read around it still returns the cash
        nested: list = []
        for _ in range(100_000):
            nested = [nested]
        assert _positions_value_cents({"portfolio_value_dollars": nested}) is None
        # The body is handed over already parsed: no JSON text can nest this deep
        client = MagicMock()
        with patch.object(auth, "fetch_json_page", return_value={
            "balance": 100, "portfolio_value_dollars": nested,
        }):
            assert verify_auth(client) == {DEFAULT_EXCHANGE_INDEX: 100}
            assert read_account_balance(client) == AccountBalance(
                {DEFAULT_EXCHANGE_INDEX: 100}, None)

    @pytest.mark.parametrize("body", [
        {"balance": 100, "portfolio_value_dollars": "1e999990"},
        {"balance": 100, "portfolio_value_dollars": "Infinity"},
        {"balance": 100, "portfolio_value": 2 ** 60},   # a whole number past the bound
    ])
    def test_verify_auth_returns_the_cash_whatever_the_positions_value(self, body):
        # verify_auth reads the positions value only to discard it, so no
        # value in that field can fail or slow down the cash it returns
        assert verify_auth(_balance_client(body)) == {DEFAULT_EXCHANGE_INDEX: 100}

    @pytest.mark.parametrize("payload", [
        {},
        {"portfolio_value": None},
        {"portfolio_value": "397.96"},   # a string where integer cents belong
        {"portfolio_value": "7850"},
        {"portfolio_value": 7850.0},
        {"portfolio_value": True},       # an int subclass, not one cent
        {"portfolio_value": False},
        {"portfolio_value": -1},
        {"portfolio_value": [7850]},
        {"portfolio_value": {}},
    ])
    def test_an_unreadable_integer_field_is_none(self, payload):
        assert _positions_value_cents(payload) is None


# ---------------------------------------------------------------------------
# The client sends an order at most once (SW-01)
# ---------------------------------------------------------------------------

# A scripted step: the server closes its side of the connection without replying
_DROP = "drop"
# A scripted step: the connection is refused, so nothing is sent on it
_REFUSE = "refuse"
# A scripted step: the server takes the request and never answers, keeping the connection open
_STALL = "stall"
# How long the scripted server holds a _STALL connection open before closing it
_STALL_BACKSTOP_SECONDS = 5.0


def _close_quietly(server):
    """
    Shut a stalled server end, ignoring one the test already closed.

    Args:
        server (socket.socket): The server end of a scripted connection.
    """
    try:
        server.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class _FailedHandshake:
    """
    A scripted step: the network connection opens, and its TLS handshake fails.

    Attributes:
        error (BaseException): What the TLS layer raises, inside the real
            auth._HandshakeCheckedConnection.connect, before any byte of a
            request is sent.
    """

    def __init__(self, error: BaseException) -> None:
        """
        Keep the error the handshake will raise.

        Args:
            error (BaseException): A fresh error for this one handshake.
        """
        self.error = error


def _handshake_cut_off() -> ssl.SSLEOFError:
    """
    Make the error the TLS layer raises when the server closes the connection mid-handshake.

    Returns:
        ssl.SSLEOFError: A fresh error each call.
    """
    return ssl.SSLEOFError(8, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol")


def _handshake_reset() -> ConnectionResetError:
    """
    Make the error a socket raises when the server resets the connection mid-handshake.

    Returns:
        ConnectionResetError: A fresh error each call.
    """
    return ConnectionResetError(errno.ECONNRESET, "Connection reset by peer")


def _handshake_stalled() -> TimeoutError:
    """
    Make the error a socket raises when the server stops answering mid-handshake.

    Returns:
        TimeoutError: A fresh error each call (socket.timeout is the same class).
    """
    return TimeoutError("_ssl.c:1011: The handshake operation timed out")


def _certificate_refused() -> ssl.SSLCertVerificationError:
    """
    Make the error the TLS layer raises when the server's certificate fails its check.

    Returns:
        ssl.SSLCertVerificationError: A fresh error each call.
    """
    return ssl.SSLCertVerificationError(
        1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate")


def _reply(status: str, body: dict, headers: dict | None = None) -> bytes:
    """
    Build the raw bytes of one HTTP/1.1 reply with a JSON body.

    Args:
        status (str): The status line's code and reason, e.g. "200 OK".
        body (dict): The JSON body.
        headers (dict | None): Extra headers, e.g. a redirect's Location.

    Returns:
        bytes: The reply exactly as a server would send it.
    """
    raw = json.dumps(body).encode("utf-8")
    lines = [f"HTTP/1.1 {status}", "Content-Type: application/json",
             f"Content-Length: {len(raw)}"]
    lines += [f"{name}: {value}" for name, value in (headers or {}).items()]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + raw


def _tls_error() -> ssl.SSLError:
    """
    Make the error the TLS layer raises when a reply arrives corrupted.

    Returns:
        ssl.SSLError: A fresh error each call, so no test re-raises another's.
    """
    return ssl.SSLError(1, "[SSL: DECRYPTION_FAILED_OR_BAD_RECORD_MAC] decryption failed or bad record mac")


def _read_timeout() -> TimeoutError:
    """
    Make the error a socket raises when the reply does not come in time.

    Returns:
        TimeoutError: A fresh error each call (socket.timeout is the same class).
    """
    return TimeoutError("timed out")


def _cut_short() -> bytes:
    """
    Make a reply whose body stops after 5 of the 100 bytes its header promises.

    Returns:
        bytes: The reply's raw bytes.
    """
    return b'HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n{"bal'


def _cause_chain(exc: BaseException) -> list[BaseException]:
    """
    List an error and the errors behind it, as _http's transient-error check walks them.

    Follows __cause__, else __context__, for at most _http._CAUSE_CHAIN_DEPTH
    errors, which is as far as that check looks.

    Args:
        exc (BaseException): The error a request raised.

    Returns:
        list[BaseException]: The error first, then each one behind it.
    """
    chain: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and len(chain) < _http._CAUSE_CHAIN_DEPTH and not any(
        current is seen for seen in chain
    ):
        chain.append(current)
        current = current.__cause__ or current.__context__
    return chain


class _Wire:
    """
    Kalshi's server, played over local sockets for one real client.

    Every connection the client's urllib3 pool opens is one end of a fresh
    local socket pair, and the far end plays the next scripted step, which
    answers the one request sent on that connection:

        bytes: the server's whole reply, after which it sends nothing more.
        _DROP: the server closes its sending side without replying.
        _STALL: the server takes the request and never answers, with the
            connection left open, so only the client's time limit ends the wait.
        _REFUSE: the connection is refused. urllib3's own connect step runs
            and raises what it raises for a closed port (the wire_for fixture
            refuses every real socket connection), and no pair is opened.
        _FailedHandshake: the pair opens, and the TLS handshake over it raises
            the step's error, inside the real _HandshakeCheckedConnection.
        an exception: the request really goes out on the socket, then reading
            the reply raises it. A plain socket cannot make a TLS error, so
            the error the TLS layer would raise is raised in its place.
        a tuple of those: the server keeps the connection open, and each
            request sent on it is answered by the tuple's next item. A tuple
            ending in _DROP plays a kept-open connection that the server
            closes as the next request arrives, after urllib3 has checked it
            and found it open.

    Only the network connection and the TLS handshake under
    auth._HandshakeCheckedConnection are replaced: that connection class, the
    SDK's request code, the urllib3 pool with the retry setting build_client
    gave it, and the HTTP parsing all run for real. No socket ever leaves this process, and a
    connection past the last step, or a request past a connection's last
    answer, fails the test.

    Attributes:
        steps (list): The steps not yet played, one per connection.
        server_ends (list[socket.socket]): The server's end of each pair.
        connections (int): How many connections the client tried to open.
        manager: The client's urllib3 pool manager the wire is installed in.
        pool_timeouts (list): The urllib3 Timeout each request reached the
            pool with, one per try (a re-send counts again).
        connect_timeouts (list): The connection's time limit, in seconds, as
            each connection was opened (urllib3 sets it to the connect limit).
        read_timeouts (list): The connection's time limit, in seconds, as each
            reply was read (urllib3 sets it to the reply limit).
        received (bytes): Everything the server received, as requests() reads it.
    """

    def __init__(self, client, steps: list) -> None:
        """
        Install the scripted connections in the client's pool manager.

        Args:
            client: A KalshiClient from auth.build_client that has sent nothing yet.
            steps (list): The steps to play, in order.
        """
        self.steps = list(steps)
        self.server_ends: list[socket.socket] = []
        self.connections = 0
        self.pool_timeouts: list = []
        self.connect_timeouts: list = []
        self.read_timeouts: list = []
        self.received = b""
        self.timers: list = []
        wire = self

        class _ScriptedTransport(HTTPSConnection):
            """What urllib3's own connect would do, played over a local socket pair."""

            def connect(self) -> None:
                """
                Open a local socket pair in place of the network and take the next step.

                Raises:
                    AssertionError: If every step has been played already.
                    NewConnectionError: On a _REFUSE step, from urllib3's own connect step.
                    BaseException: On a _FailedHandshake step, its error.
                """
                assert wire.steps, "the client opened a connection the script did not expect"
                step = wire.steps.pop(0)
                wire.connections += 1
                # urllib3 has set the connection's time limit to the connect limit
                wire.connect_timeouts.append(self.timeout)
                if step == _REFUSE:
                    # urllib3's own connect step, whose socket connection the
                    # wire_for fixture refuses: it raises NewConnectionError
                    self._new_conn()
                self.sock, self._server = socket.socketpair()
                wire.server_ends.append(self._server)
                if isinstance(step, _FailedHandshake):
                    # The network connection opened; the TLS handshake over it fails
                    raise step.error
                # No TLS on a local pair; mark it checked so urllib3 does not warn
                self.is_verified = True
                # A tuple answers several requests on this connection; any other step one
                self._answers = list(step) if isinstance(step, tuple) else [step]

            def getresponse(self):
                """
                Play this connection's next answer, now that the request is out, and read it for real.

                Returns:
                    urllib3.response.HTTPResponse: The reply, parsed by http.client.

                Raises:
                    AssertionError: If the connection has no answer left for this request.
                    BaseException: The answer's error, when the answer is one.
                """
                assert self._answers, "the client sent a request the script did not expect"
                answer = self._answers.pop(0)
                # urllib3 has set the connection's time limit to the reply limit,
                # which the real getresponse below puts on the socket
                wire.read_timeouts.append(self.timeout)
                if isinstance(answer, BaseException):
                    raise answer
                if isinstance(answer, bytes):
                    self._server.sendall(answer)
                if not self._answers and answer != _STALL:
                    # The server sends nothing more on this connection (on _DROP, not even a reply)
                    self._server.shutdown(socket.SHUT_WR)
                if answer == _STALL:
                    # Backstop: a client with no time limit gets the connection
                    # closed after _STALL_BACKSTOP_SECONDS, so the test fails
                    # (the wrong error) instead of hanging the suite
                    timer = threading.Timer(_STALL_BACKSTOP_SECONDS, _close_quietly, (self._server,))
                    timer.daemon = True
                    wire.timers.append(timer)
                    timer.start()
                return super().getresponse()

        class _ScriptedConnection(auth._HandshakeCheckedConnection, _ScriptedTransport):
            """build_client's connection class, its own connect wrapping the scripted one."""

        class _Pool(auth._HandshakeCheckedPool):
            """build_client's HTTPS pool, opening scripted connections."""

            ConnectionCls = _ScriptedConnection

            def urlopen(self, method, url, *args, **kwargs):
                """
                Note the time limit this try reached the pool with, then send it as urllib3 does.

                Returns:
                    urllib3.response.HTTPResponse: urllib3's own reply.
                """
                wire.pool_timeouts.append(kwargs.get("timeout"))
                return super().urlopen(method, url, *args, **kwargs)

        self.manager = client.rest_client.pool_manager
        # The pool build_client installed, which the scripted one stands in for
        assert self.manager.pool_classes_by_scheme["https"] is auth._HandshakeCheckedPool
        self.manager.clear()
        # A new table on this one manager; urllib3's shared table is left alone
        self.manager.pool_classes_by_scheme = {**self.manager.pool_classes_by_scheme, "https": _Pool}

    def requests(self) -> list[str]:
        """
        List the requests the server received since the last call, in order.

        Returns:
            list[str]: Each request's method and path, e.g. "POST /trade-api/v2/portfolio/events/orders".
        """
        seen: list[str] = []
        for server in self.server_ends:
            server.setblocking(False)
            data = b""
            try:
                while chunk := server.recv(65536):
                    data += chunk
            except BlockingIOError:
                pass
            server.setblocking(True)
            self.received += data
            seen += [line.split(b" HTTP/1.1")[0].decode("ascii")
                     for line in data.split(b"\r\n") if line.endswith(b" HTTP/1.1")]
        return seen

    def close(self) -> None:
        """Close the client's pooled connections and the server's end of every pair."""
        for timer in self.timers:
            timer.cancel()
        self.manager.clear()
        for server in self.server_ends:
            server.close()


@pytest.fixture(scope="module")
def throwaway_pem() -> str:
    """
    Make an RSA private key for these tests alone, as PEM text.

    Returns:
        str: The key; it signs requests that never leave the process.
    """
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode("ascii")


@pytest.fixture
def built_client(tmp_path, monkeypatch, throwaway_pem):
    """
    Build a real production client with auth.build_client from fake credentials.

    secrets.json and the key file are written to tmp_path, so the real ones
    are never read.

    Returns:
        KalshiClient: The client, which has sent nothing.
    """
    _write_secrets(tmp_path, {"Kalshi-api-key": "test-key-id"})
    pem = tmp_path / "test_private_key.pem"
    pem.write_text(throwaway_pem)
    monkeypatch.setattr(auth, "SECRETS_FILE", tmp_path / "secrets.json")
    monkeypatch.setattr(auth, "PEM_FILE", pem)
    monkeypatch.setattr(auth, "DEV_PEM_FILE", tmp_path / "absent.pem")
    return auth.build_client("prod")


@pytest.fixture
def wire_for(monkeypatch):
    """
    Give a test a way to script the server under a client; close every socket after it.

    Every real network connection urllib3 tries during the test is refused,
    the way a closed port refuses it, so nothing can leave the process and a
    _REFUSE step fails exactly as a refused connection does.

    Returns:
        Callable: wire_for(client, steps) installs a _Wire and returns it.
    """
    def refuse(address, *args, **kwargs):
        """
        Refuse a network connection, as a closed port does.

        Args:
            address (tuple): The (host, port) urllib3 tried to connect to.

        Raises:
            ConnectionRefusedError: Always.
        """
        raise ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")

    monkeypatch.setattr(urllib3_socket_connect, "create_connection", refuse)
    wires: list[_Wire] = []

    def make(client, steps: list) -> _Wire:
        """
        Install a _Wire playing these steps under this client.

        Args:
            client: A client from auth.build_client that has sent nothing yet.
            steps (list): The steps to play, one per connection.

        Returns:
            _Wire: The installed wire.
        """
        wire = _Wire(client, steps)
        wires.append(wire)
        return wire

    yield make
    for wire in wires:
        wire.close()


class TestClientSendsEachRequestOnce:
    """
    SW-01: urllib3's default retry setting re-sent a POST whose reply's status
    line or headers hit a TLS error, an order or a transfer included, up to 3
    more times with the same signature. build_client lets it reconnect up to
    3 times when it could not open the connection (the network connection or
    its TLS handshake), before any byte of a request is sent, and send a GET
    once more at once after a dropped connection or a read timeout, but never
    send a POST again or retry a TLS error in a reply; further retries of a
    read are _http.api_call_with_retry's, which pauses and signs each try anew.
    """

    _BALANCE = "GET /trade-api/v2/portfolio/balance"
    _POSITIONS = "GET /trade-api/v2/portfolio/positions?ticker=TEST-TICKER"

    def test_the_pool_reconnects_and_sends_only_a_get_again_once(self, built_client):
        """The retry setting and the handshake-checked pool reach urllib3 for Kalshi's address."""
        manager = built_client.rest_client.pool_manager
        retries = manager.connection_pool_kw["retries"]
        assert isinstance(retries, Retry)
        # Reconnects when the connection could not be opened, for any method
        assert retries.connect == config.KALSHI_CONNECT_RETRIES == 3
        # One immediate re-send after a dropped connection or a read timeout, for a GET only
        assert retries.read == config.KALSHI_GET_RESENDS == 1
        assert retries.allowed_methods == frozenset({"GET"})
        # Nothing else is ever sent again
        assert retries.total is None
        assert retries.other == 0
        assert retries.status == 0
        assert retries.redirect == 0 and retries.raise_on_redirect is False
        # The pool urllib3 makes for the live site carries both (no connection is opened)
        pool = manager.connection_from_url(PROD_URL)
        assert pool.retries is retries
        assert type(pool) is auth._HandshakeCheckedPool
        assert pool.ConnectionCls is auth._HandshakeCheckedConnection
        # urllib3's own table, which every other pool manager reads, is untouched
        assert urllib3_poolmanager.pool_classes_by_scheme["https"] is HTTPSConnectionPool

    def test_an_order_whose_first_connection_is_refused_is_sent_once_on_the_next(
        self, built_client, wire_for,
    ):
        """A refused connection sent nothing, so urllib3 reconnects and the order goes out once."""
        wire = wire_for(built_client, [_REFUSE, _reply("200 OK", {"order": {"fill_count": "1"}})])
        reply = _http.signed_request_json(built_client, "POST", V2_ORDER_PATH,
                                          body={"ticker": "TEST-TICKER", "count": "1"})
        assert reply == {"order": {"fill_count": "1"}}
        assert wire.connections == 2
        assert wire.requests() == [f"POST {V2_ORDER_PATH}"]

    def test_an_order_whose_connection_is_refused_4_times_is_never_sent(
        self, built_client, wire_for,
    ):
        """After 3 reconnects urllib3 gives up, having sent nothing."""
        spare = _reply("200 OK", {"order": {}})
        wire = wire_for(built_client, [_REFUSE] * 4 + [spare])
        with pytest.raises(MaxRetryError) as error:
            _http.signed_request_json(built_client, "POST", V2_ORDER_PATH, body={"count": "1"})
        # urllib3's own error passes through the handshake check unchanged
        assert type(error.value.reason) is NewConnectionError
        assert isinstance(error.value.reason.__cause__, ConnectionRefusedError)
        assert wire.connections == 4
        assert wire.steps == [spare]
        assert wire.requests() == []

    @pytest.mark.parametrize("handshake_error", [
        pytest.param(_handshake_cut_off, id="server closes the connection mid-handshake"),
        pytest.param(_handshake_reset, id="handshake reset"),
        pytest.param(_handshake_stalled, id="handshake stalls"),
    ])
    def test_an_order_whose_first_handshake_fails_is_sent_once_on_the_next(
        self, built_client, wire_for, handshake_error,
    ):
        """A failed TLS handshake sent nothing, so urllib3 reconnects and the order goes out once."""
        wire = wire_for(built_client, [_FailedHandshake(handshake_error()),
                                       _reply("200 OK", {"order": {"fill_count": "1"}})])
        reply = _http.signed_request_json(built_client, "POST", V2_ORDER_PATH,
                                          body={"ticker": "TEST-TICKER", "count": "1"})
        assert reply == {"order": {"fill_count": "1"}}
        assert wire.connections == 2
        assert wire.requests() == [f"POST {V2_ORDER_PATH}"]

    @pytest.mark.parametrize("handshake_error, cause", [
        pytest.param(_handshake_cut_off, ssl.SSLEOFError, id="server closes the connection mid-handshake"),
        pytest.param(_handshake_reset, ConnectionResetError, id="handshake reset"),
        pytest.param(_handshake_stalled, TimeoutError, id="handshake stalls"),
        pytest.param(_certificate_refused, ssl.SSLCertVerificationError, id="certificate fails its check"),
    ])
    def test_an_order_whose_handshake_fails_4_times_is_never_sent(
        self, built_client, wire_for, handshake_error, cause,
    ):
        """After 3 reconnects urllib3 gives up, having sent nothing, and a read would try again."""
        spare = _reply("200 OK", {"order": {}})
        wire = wire_for(built_client, [_FailedHandshake(handshake_error()) for _ in range(4)] + [spare])
        with pytest.raises(MaxRetryError) as error:
            _http.signed_request_json(built_client, "POST", V2_ORDER_PATH, body={"count": "1"})
        assert isinstance(error.value.reason, TLSHandshakeError)
        assert isinstance(error.value.reason.__cause__, cause)
        assert wire.connections == 4
        assert wire.steps == [spare]
        assert wire.requests() == []
        assert _http._is_transient_network_error(error.value)

    def test_an_unwind_whose_first_handshake_is_cut_off_still_closes_the_position(
        self, built_client, wire_for,
    ):
        """The unwind goes out once, on the next connection, and the pair is rolled back."""
        no_leg = trader._Leg(
            market=SimpleNamespace(ticker="TEST-TICKER", title="Test market", price_level_structure="",
                                   price_ranges=None, exchange_index=DEFAULT_EXCHANGE_INDEX),
            side="no", price_dollars=0.40, count=5, label="NO on Test market",
        )
        spec = SimpleNamespace(pair=SimpleNamespace(canonical_title="test pair"))
        # The exchange closed all 5 contracts (a reply that names no client_order_id)
        closed = _reply("201 Created", {"order": {"order_id": "ord-1", "fill_count": 5,
                                                  "remaining_count": 0, "ts_ms": 1_700_000_000_000}})
        wire = wire_for(built_client, [_FailedHandshake(_handshake_cut_off()), closed])
        result = trader._rollback_no_leg(built_client, spec, no_leg, "the YES leg did not fill")
        assert result.status == "rolled_back"
        assert wire.connections == 2
        assert wire.requests() == [f"POST {V2_ORDER_PATH}"]

    @pytest.mark.parametrize("failure, raised", [
        pytest.param(_tls_error, MaxRetryError, id="TLS error while the reply is read"),
        pytest.param(lambda: _DROP, ProtocolError, id="server closes with no reply"),
        pytest.param(_read_timeout, ReadTimeoutError, id="reply times out"),
    ])
    def test_an_order_post_that_fails_is_sent_exactly_once(
        self, built_client, wire_for, failure, raised,
    ):
        """An order POST goes out once and raises, whatever breaks its reply."""
        # Had the client sent it again, the next connection's reply would have succeeded
        wire = wire_for(built_client, [failure()] + [_reply("200 OK", {"order": {}})] * 3)
        with pytest.raises(raised) as error:
            _http.signed_request_json(built_client, "POST", V2_ORDER_PATH,
                                      body={"ticker": "TEST-TICKER", "count": "1"})
        assert wire.requests() == [f"POST {V2_ORDER_PATH}"]
        assert wire.connections == 1
        if raised is MaxRetryError:
            # urllib3 gave up at once, on the TLS error itself
            assert isinstance(error.value.reason, Urllib3SSLError)

    def test_an_order_on_a_kept_open_connection_the_server_closed_is_not_sent_again(
        self, built_client, wire_for,
    ):
        """The case a GET is sent again for raises at once for an order, which goes out once."""
        spare = _reply("200 OK", {"order": {}})
        wire = wire_for(built_client, [(_reply("200 OK", {"balance": 1}), _DROP), spare])
        # A read leaves its connection open in the pool, and the order is sent on it
        _http.fetch_json_page(built_client.get_balance_without_preload_content)
        assert wire.requests() == [self._BALANCE]
        with pytest.raises(ProtocolError):
            _http.signed_request_json(built_client, "POST", V2_ORDER_PATH,
                                      body={"ticker": "TEST-TICKER", "count": "1"})
        assert wire.requests() == [f"POST {V2_ORDER_PATH}"]
        assert wire.connections == 1
        assert wire.steps == [spare]

    def test_a_redirect_is_never_followed(self, built_client, wire_for):
        """A redirect reply comes back to the status check, and nothing is sent again."""
        moved = _reply("307 Temporary Redirect", {},
                       headers={"Location": f"{PROD_URL}/portfolio/events/orders/elsewhere"})
        wire = wire_for(built_client, [moved, _reply("200 OK", {"order": {}})])
        with pytest.raises(ApiException) as error:
            _http.signed_request_json(built_client, "POST", V2_ORDER_PATH, body={"count": "1"})
        assert error.value.status == 307
        assert wire.requests() == [f"POST {V2_ORDER_PATH}"]

    def test_a_429_with_retry_after_comes_back_as_a_reply(self, built_client, wire_for):
        """urllib3 does not wait out Retry-After and send the read again; the 429 reaches the caller."""
        slow_down = _reply("429 Too Many Requests", {"error": {"code": "too_many_requests"}},
                           headers={"Retry-After": "1"})
        wire = wire_for(built_client, [slow_down, _reply("200 OK", {"balance": 1})])
        with pytest.raises(ApiException) as error:
            _http.fetch_json_page(built_client.get_balance_without_preload_content)
        assert error.value.status == 429
        assert wire.requests() == [self._BALANCE]

    @pytest.mark.parametrize("first_connection, warm_up", [
        pytest.param(lambda: _DROP, False, id="server closes with no reply"),
        pytest.param(_read_timeout, False, id="reply times out"),
        pytest.param(lambda: (_reply("200 OK", {"balance": 1}), _DROP), True,
                     id="kept-open connection closed as the request goes out"),
    ])
    def test_a_get_whose_connection_drops_is_sent_once_more_at_once(
        self, built_client, wire_for, first_connection, warm_up,
    ):
        """urllib3 sends the read again on a new connection, with no pause, and it succeeds."""
        wire = wire_for(built_client, [first_connection(), _reply("200 OK", {"balance": 4242})])
        if warm_up:
            # An earlier read leaves the first connection open in the pool
            _http.fetch_json_page(built_client.get_balance_without_preload_content)
            assert wire.requests() == [self._BALANCE]
        with patch.object(_http.time, "sleep") as slept:
            balance = read_account_balance(built_client)
        assert balance.shard_cash_cents == {DEFAULT_EXCHANGE_INDEX: 4242}
        assert wire.requests() == [self._BALANCE] * 2
        assert wire.connections == 2
        # The second send was urllib3's, not api_call_with_retry's, which would have paused
        slept.assert_not_called()

    def test_the_ledger_re_read_gets_its_value_after_its_kept_open_connection_drops(
        self, built_client, wire_for,
    ):
        """The single-shot position re-read survives a kept-open connection closed as the request goes out."""
        def positions(count: str) -> bytes:
            """
            Build a positions reply holding count contracts of the test market.

            Args:
                count (str): The signed contract count, as the API sends it.

            Returns:
                bytes: The reply's raw bytes.
            """
            return _reply("200 OK", {"market_positions": [
                {"ticker": "TEST-TICKER", "position_fp": count}]})

        wire = wire_for(built_client, [(positions("0"), _DROP), positions("-5")])
        with patch.object(_http.time, "sleep") as slept:
            # The read before the order, which leaves its connection open in the pool
            before = trader._position_count(built_client, "TEST-TICKER")
            # The re-read after the order raised, sent first on that connection
            after = trader._position_count_once(built_client, "TEST-TICKER")
        assert (before, after) == (0.0, -5.0)
        assert wire.requests() == [self._POSITIONS] * 3
        assert wire.connections == 2
        slept.assert_not_called()

    @pytest.mark.parametrize("failure, sends, raised, found", [
        pytest.param(lambda: _DROP, 2, MaxRetryError, ProtocolError,
                     id="server closes with no reply, twice"),
        pytest.param(_read_timeout, 2, MaxRetryError, ReadTimeoutError, id="reply times out, twice"),
        pytest.param(_cut_short, 1, ProtocolError, http.client.IncompleteRead, id="reply cut short"),
        pytest.param(_tls_error, 1, MaxRetryError, Urllib3SSLError, id="TLS error while the reply is read"),
    ])
    def test_a_read_that_fails_is_still_found_transient(
        self, built_client, wire_for, failure, sends, raised, found,
    ):
        """urllib3 gives up on a read after its one re-send, or at once, and the retry check sees why."""
        spare = _reply("200 OK", {"balance": 1})
        wire = wire_for(built_client, [failure() for _ in range(sends)] + [spare])
        with pytest.raises(raised) as error:
            _http.fetch_json_page(built_client.get_balance_without_preload_content)
        assert wire.requests() == [self._BALANCE] * sends
        assert wire.steps == [spare]
        assert any(isinstance(cause, found) for cause in _cause_chain(error.value))
        assert _http._is_transient_network_error(error.value)

    @pytest.mark.parametrize("failure, sends_per_try", [
        pytest.param(lambda: _DROP, 2, id="server closes with no reply"),
        pytest.param(_read_timeout, 2, id="reply times out"),
        pytest.param(_tls_error, 1, id="TLS error while the reply is read"),
    ])
    def test_a_read_that_fails_is_retried_after_a_pause_and_then_succeeds(
        self, built_client, wire_for, failure, sends_per_try,
    ):
        """The balance read's first try fails, and api_call_with_retry's second succeeds."""
        steps = [failure() for _ in range(sends_per_try)] + [_reply("200 OK", {"balance": 4242})]
        wire = wire_for(built_client, steps)
        with patch.object(_http.time, "sleep") as slept:
            balance = read_account_balance(built_client)
        assert balance.shard_cash_cents == {DEFAULT_EXCHANGE_INDEX: 4242}
        # The first try's sends (urllib3 sends a dropped or timed-out GET twice), then the second try's one
        assert wire.requests() == [self._BALANCE] * (sends_per_try + 1)
        # The second try came from api_call_with_retry, after its first pause
        slept.assert_called_once_with(_http._INITIAL_DELAY)


# ---------------------------------------------------------------------------
# Every request to Kalshi has a time limit (SW-02)
# ---------------------------------------------------------------------------

def _positions_reply(ticker: str, count: str) -> bytes:
    """
    Build a positions reply holding count contracts of one market.

    Args:
        ticker (str): The market.
        count (str): The signed contract count, as the API sends it ("0" holds nothing).

    Returns:
        bytes: The whole HTTP reply.
    """
    return _reply("200 OK", {"market_positions": [{"ticker": ticker, "position_fp": count}],
                             "cursor": None})


def _limits(timeout) -> tuple:
    """
    Read a urllib3 Timeout as (seconds to connect, seconds for each wait for the reply, whole request).

    Args:
        timeout (urllib3.util.Timeout): What a request reached the pool with.

    Returns:
        tuple: The three limits; None where there is none.
    """
    return (timeout.connect_timeout, timeout.read_timeout, timeout.total)


class TestEveryRequestHasATimeLimit:
    """
    SW-02: the Kalshi SDK hands urllib3 no time limit unless its caller passes
    one, and urllib3 then waits forever, so a connection that dies without
    being closed would block a run (a filled NO leg unhedged, the live-run
    lock held). build_client gives every request the client sends
    config.KALSHI_REQUEST_TIMEOUT_SECONDS (10 seconds to connect, 60 for each
    wait for the reply) unless its caller sets its own, and resets a
    connection it closes (SO_LINGER on, with 0 seconds), so nothing of a
    request it gave up on is still sent afterwards. These tests read what
    urllib3's pool and connection received, on the real client.
    """

    _BALANCE = "GET /trade-api/v2/portfolio/balance"
    _ORDER = f"POST {V2_ORDER_PATH}"

    def test_a_read_and_an_order_reach_urllib3_with_the_time_limit(self, built_client, wire_for):
        """An SDK read and a signed order each reach the pool and the connection with the default limit."""
        connect, read = config.KALSHI_REQUEST_TIMEOUT_SECONDS
        # The values the notes and docstrings state: 10 seconds to connect, 60 for each wait
        assert (connect, read) == (10, 60)
        wire = wire_for(built_client, [_reply("200 OK", {"balance": 4242}),
                                       _reply("201 Created", {"order": {"fill_count": "1"}})])
        assert auth.read_shard_balances(built_client) == {DEFAULT_EXCHANGE_INDEX: 4242}
        _http.signed_request_json(built_client, "POST", V2_ORDER_PATH, body={"count": "1"})
        assert wire.requests() == [self._BALANCE, self._ORDER]
        assert [_limits(t) for t in wire.pool_timeouts] == [(connect, read, None)] * 2
        # What urllib3 put on each connection to open it and to read its reply
        assert wire.connect_timeouts == [connect, connect]
        assert wire.read_timeouts == [read, read]

    @pytest.mark.parametrize("given, connect, read, total", [
        pytest.param((3, 7), 3, 7, None, id="a (connect, read) pair"),
        pytest.param(5, 5, 5, 5, id="seconds for the whole request"),
    ])
    def test_a_caller_s_own_limit_is_kept(self, built_client, wire_for, given, connect, read, total):
        """A limit the caller passes reaches urllib3 in place of the default."""
        wire = wire_for(built_client, [_reply("200 OK", {"balance": 1})])
        built_client.rest_client.request("GET", f"{PROD_URL}/portfolio/balance", headers={},
                                         _request_timeout=given)
        (timeout,) = wire.pool_timeouts
        assert timeout.total == total
        assert wire.connect_timeouts == [connect]
        # Seconds left of the whole request's limit, for a single number
        assert wire.read_timeouts[0] == pytest.approx(read, abs=1)

    @pytest.mark.parametrize("given", [
        pytest.param(None, id="none given"),
        pytest.param(0, id="zero, which the SDK reads as no limit"),
        pytest.param((10,), id="a pair cut short, which the SDK ignores"),
        pytest.param((0, 60), id="no seconds to connect"),
        pytest.param((None, 60), id="a pair that limits only the reply"),
        pytest.param(-1, id="seconds below 0, which urllib3 refuses"),
        pytest.param(True, id="a bool, not a number of seconds"),
    ])
    def test_a_request_without_a_limit_the_sdk_applies_gets_the_default(
        self, built_client, wire_for, given,
    ):
        """Anything the SDK would not turn into a time limit (no limit, or one urllib3 refuses) gets KALSHI_REQUEST_TIMEOUT_SECONDS."""
        connect, read = config.KALSHI_REQUEST_TIMEOUT_SECONDS
        wire = wire_for(built_client, [_reply("200 OK", {"balance": 1})])
        built_client.rest_client.request("GET", f"{PROD_URL}/portfolio/balance", headers={},
                                         _request_timeout=given)
        assert [_limits(t) for t in wire.pool_timeouts] == [(connect, read, None)]

    def test_closing_a_connection_resets_it(self, built_client):
        """
        Every connection the client opens carries SO_LINGER on with 0 seconds, beside urllib3's own option.

        With it, closing a connection after a read timeout resets it instead of
        delivering what is left of the request later. The scripted socket pairs
        the other tests use never apply socket options, so this test reads the
        setting where urllib3 keeps it, not its effect on the wire.
        """
        linger_reset = (socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        manager = built_client.rest_client.pool_manager
        options = manager.connection_pool_kw["socket_options"]
        assert options == [*HTTPConnection.default_socket_options, linger_reset]
        # The pool urllib3 makes for the live site hands them to each connection (none is opened)
        pool = manager.connection_from_url(PROD_URL)
        assert type(pool) is auth._HandshakeCheckedPool
        assert pool.conn_kw["socket_options"] == options

    def test_the_live_dashboard_s_own_limit_still_wins(self, built_client, wire_for, monkeypatch):
        """The dashboard's client passes its own limit on every read, and that one reaches urllib3."""
        # A value unlike the default, so the test shows whose limit was used
        monkeypatch.setattr(config, "LIVE_KALSHI_TIMEOUT_SECONDS", (4, 9))
        client = live_dashboard._with_timeouts(built_client)
        wire = wire_for(client, [_reply("200 OK", {"balance": 1})])
        _http.fetch_json_page(client.get_balance_without_preload_content)
        assert [_limits(t) for t in wire.pool_timeouts] == [(4, 9, None)]
        assert wire.connect_timeouts == [4]
        assert wire.read_timeouts == [9]

    def test_the_data_pull_can_read_but_never_send_an_order(
        self, built_client, wire_for, monkeypatch,
    ):
        """Through the data pull's gate a read goes out with the pull's own limit, and no order or cancel does."""
        monkeypatch.setattr(config, "DATA_PULL_REQUEST_TIMEOUT_SECONDS", (4, 9))
        monkeypatch.setattr(config, "DATA_PULL_REQUEST_PAUSE_SECONDS", 0)
        data_pull._gate(built_client, time.monotonic() + 60)
        wire = wire_for(built_client, [_reply("200 OK", {"markets": [], "cursor": ""})])
        _http.fetch_json_page(built_client.get_markets_without_preload_content, status="settled")
        assert [_limits(t) for t in wire.pool_timeouts] == [(4, 9, None)]
        assert wire.requests() == ["GET /trade-api/v2/markets?status=settled"]
        for send in (
            lambda: _http.signed_request_json(built_client, "POST", V2_ORDER_PATH,
                                              body={"count": "1"}),
            lambda: built_client.cancel_order_without_preload_content("an-order"),
        ):
            with pytest.raises(RuntimeError, match="only reads"):
                send()
        # Each call gives what was sent since the last one
        assert wire.requests() == []

    def test_an_order_whose_reply_stalls_raises_after_one_send(self, built_client, wire_for, monkeypatch):
        """The POST goes out once, the reply never comes, and the limit ends the wait with no second send."""
        monkeypatch.setattr(auth, "KALSHI_REQUEST_TIMEOUT_SECONDS", (10, 0.2))
        spare = _reply("201 Created", {"order": {"fill_count": "1"}})
        wire = wire_for(built_client, [_STALL, spare])
        started = time.monotonic()
        with pytest.raises(ReadTimeoutError):
            _http.signed_request_json(built_client, "POST", V2_ORDER_PATH, body={"count": "1"})
        # The 0.2-second limit, not a wait for ever
        assert time.monotonic() - started < 5
        assert wire.requests() == [self._ORDER]
        assert wire.connections == 1
        assert wire.steps == [spare]
        assert wire.read_timeouts == [0.2]

    def test_a_read_whose_reply_stalls_is_sent_once_more_then_raises(
        self, built_client, wire_for, monkeypatch,
    ):
        """urllib3 sends the GET once more at once; when that reply stalls too, the read raises."""
        monkeypatch.setattr(auth, "KALSHI_REQUEST_TIMEOUT_SECONDS", (10, 0.2))
        spare = _reply("200 OK", {"balance": 1})
        wire = wire_for(built_client, [_STALL, _STALL, spare])
        with pytest.raises(MaxRetryError) as error:
            auth.read_shard_balances(built_client)
        assert isinstance(error.value.reason, ReadTimeoutError)
        assert wire.requests() == [self._BALANCE] * 2
        assert wire.connections == 2
        assert wire.steps == [spare]
        # A read that times out is one api_call_with_retry tries again, with its pauses
        assert _http._is_transient_network_error(error.value)

    @pytest.mark.parametrize("held_after, status, after", [
        pytest.param("-5", "rolled_back", [f"POST {V2_ORDER_PATH}"],
                     id="the order had filled: the NO leg is unwound"),
        pytest.param("0", "failed", ["GET /trade-api/v2/portfolio/positions?ticker=TICK-B"] * 3,
                     id="the order had not filled: the ledger is read again after 1, 2 and 4 s"),
    ])
    def test_a_no_leg_whose_reply_stalls_is_judged_by_its_position(
        self, built_client, wire_for, monkeypatch, held_after, status, after,
    ):
        """The NO leg's POST times out, is never sent again, and the change in its position decides."""
        monkeypatch.setattr(auth, "KALSHI_REQUEST_TIMEOUT_SECONDS", (10, 0.2))
        # The NO-leg mapping is already confirmed, so its check reads nothing here
        monkeypatch.setattr(trader, "_V2_NO_MAPPING_CONFIRMED", True)
        # The ledger-lag pauses before the re-reads are skipped
        monkeypatch.setattr(trader.time, "sleep", lambda seconds: None)
        unwound = _reply("201 Created", {"order": {"order_id": "ord-1", "fill_count": 5,
                                                   "remaining_count": 0, "ts_ms": 1_700_000_000_000}})
        wire = wire_for(built_client, [
            _positions_reply("TICK-B", "0"),       # the NO leg's market before the pair
            _positions_reply("TICK-A", "0"),       # the YES leg's market before the pair
            _STALL,                                # the NO leg's order: no reply
            _positions_reply("TICK-B", held_after),
            *([unwound] if status == "rolled_back" else [_positions_reply("TICK-B", "0")] * 3),
        ])
        result = trader._execute_one(built_client, make_spec(x=5))
        assert result.status == status
        # The order's reply was cut off by the 0.2-second limit, not the backstop
        assert "Read timed out" in result.error, result.error
        assert wire.read_timeouts[2] == 0.2
        positions = "GET /trade-api/v2/portfolio/positions?ticker="
        assert wire.requests() == [f"{positions}TICK-B", f"{positions}TICK-A", self._ORDER,
                                   f"{positions}TICK-B", *after]
        # The NO leg's order reached the server once; any other POST is the unwind
        assert wire.received.count(b'"time_in_force": "fill_or_kill"') == 1
        assert wire.received.count(b'"reduce_only": true') == (1 if status == "rolled_back" else 0)
        assert wire.steps == []


def _header_values(raw: bytes, name: str) -> list[str]:
    """
    List one header's value in every request the server received, in order.

    Args:
        raw (bytes): The requests as the server received them (_Wire.received).
        name (str): The header's name, matched without regard to case.

    Returns:
        list[str]: The header's value in each request that carries it.
    """
    wanted = name.lower().encode("ascii") + b":"
    return [line[len(wanted):].strip().decode("ascii")
            for line in raw.split(b"\r\n") if line.lower().startswith(wanted)]


class TestAnExpiredSignatureIsSignedAnewOnTheWire:
    """
    SW-14, as on 2026-12-13: a read went out on a kept-open connection, the
    computer slept, the connection turned out dead, urllib3 sent the read
    again at once with its first signature, and Kalshi refused it because the
    signed time was too old. _http.api_call_with_retry tries such a read
    again, and its next try builds and signs the request anew.
    """

    _BALANCE = "GET /trade-api/v2/portfolio/balance"

    def test_the_read_is_sent_a_third_time_with_a_new_signature(
        self, built_client, wire_for, monkeypatch,
    ):
        """The re-send repeats the stale signature; the retry is signed anew, at a later time."""
        # The SDK signs with its own module's clock, which the test moves by hand
        clock = [1_700_000_000.0]
        monkeypatch.setattr(sdk_auth, "time", SimpleNamespace(time=lambda: clock[0]))
        expired = _reply("401 Unauthorized", {"error": {
            "code": config.KALSHI_EXPIRED_SIGNATURE_ERROR_CODE, "message": "header timestamp expired"}})
        wire = wire_for(built_client, [
            # Answers one read, stays open in the pool, and is found dead at the next
            (_reply("200 OK", {"balance": 1}), _DROP),
            expired,                                  # urllib3's re-send, with the old signature
            _reply("200 OK", {"balance": 4242}),      # api_call_with_retry's next try
        ])
        _http.fetch_json_page(built_client.get_balance_without_preload_content)
        assert wire.requests() == [self._BALANCE]
        # The computer sleeps for 17 minutes between the two reads, as on 2026-12-13
        clock[0] += 17 * 60
        signed_at = clock[0]

        def pause(seconds):
            """Let the retry's pause pass on the signing clock."""
            clock[0] += seconds

        with patch.object(_http.time, "sleep", side_effect=pause) as slept:
            balance = read_account_balance(built_client)
        assert balance.shard_cash_cents == {DEFAULT_EXCHANGE_INDEX: 4242}
        assert wire.requests() == [self._BALANCE] * 3
        assert wire.connections == 3
        slept.assert_called_once_with(_http._INITIAL_DELAY)
        # The warm-up read, the read the dead connection took, urllib3's re-send, the retry
        stamps = _header_values(wire.received, "KALSHI-ACCESS-TIMESTAMP")
        signatures = _header_values(wire.received, "KALSHI-ACCESS-SIGNATURE")
        assert len(stamps) == len(signatures) == 4
        first, resent, retried = (int(stamp) for stamp in stamps[1:])
        assert first == resent == int(signed_at * 1000)
        # The proof that the retry was signed anew: it carries a later time.
        # (Two signatures always differ, as RSA-PSS adds a random salt, so
        # comparing the retry's signature would prove nothing.)
        assert retried == int((signed_at + _http._INITIAL_DELAY) * 1000)
        # urllib3's re-send is the same bytes again, signature included
        assert signatures[2] == signatures[1]
