"""
File: test_http.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Offline unit tests for kalshi_betting._http — the shared retry wrapper, the
    raw-response JSON fetcher, the signed arbitrary-method request helper, and
    the readers of a failed request (api_error_payload, api_error_summary).
    Covers the retry classification rules that every market-data call depends
    on (HTTP 429/5xx back off, transient transport failures back off, everything
    else fails fast) plus signed_request_json's URL/header/signature contract
    and its deliberate absence of internal retries, and the un-narrowed return
    contract both public helpers carry: a 2xx body is handed back exactly as the
    JSON parser produced it, object or not (DR-05). The error readers are
    checked to give one line with Kalshi's error code and message and no
    response headers. SW-14: a read whose connection could not be opened (a
    DNS failure, a refused connection or an unreachable network, a connect
    timeout, a failed TLS handshake) is tried again, and so is a read Kalshi
    refused because its signature had expired, once per api_call_with_retry
    call (one page of a paginated read); any other 401 is not.

Dependencies:
    Imports api_call_with_retry, api_error_payload, api_error_summary,
    fetch_json_page, signed_request_json, TLSHandshakeError and
    _is_transient_network_error from kalshi_betting._http, and reads the
    expired-signature status, error code and retry count from
    kalshi_betting.config. Builds urllib3's connect errors and MaxRetryError
    by hand. Uses unittest.mock to stand in for SDK calls — no network access.

Notes:
    time.sleep is patched out in every retry test so the suite doesn't actually
    wait the 2s/4s/8s backoff schedule.
"""
import errno
import inspect
import json
import socket
import ssl
from http.client import IncompleteRead
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from kalshi_python_sync.exceptions import ApiException
from urllib3.exceptions import (
    ConnectTimeoutError,
    MaxRetryError,
    NameResolutionError,
    NewConnectionError,
    ProtocolError,
    ReadTimeoutError,
)

from kalshi_betting import _http, config
from kalshi_betting._http import (
    TLSHandshakeError,
    _is_transient_network_error,
    api_call_with_retry,
    api_error_payload,
    api_error_summary,
    fetch_json_page,
    signed_request_json,
)


class _StatusError(Exception):
    """Minimal stand-in for an SDK exception carrying an HTTP status."""

    def __init__(self, status: int):
        super().__init__(f"HTTP {status}")
        self.status = status


class TestTransientNetworkDetection:
    """_is_transient_network_error's classification of transport failures."""

    def test_direct_protocol_error(self):
        assert _is_transient_network_error(ProtocolError("Connection broken"))

    def test_wrapped_incomplete_read(self):
        # The exact shape observed live: urllib3 raises ProtocolError *from*
        # an http.client.IncompleteRead during resp.read().
        inner = IncompleteRead(partial=b"", expected=100)
        outer = ProtocolError(f"Connection broken: {inner!r}", inner)
        outer.__cause__ = inner
        assert _is_transient_network_error(outer)

    def test_builtin_connection_and_timeout_errors(self):
        assert _is_transient_network_error(ConnectionResetError("reset by peer"))
        assert _is_transient_network_error(TimeoutError("timed out"))
        assert _is_transient_network_error(ReadTimeoutError(None, "url", "read timeout"))

    def test_cause_chain_is_walked(self):
        root = ConnectionResetError("reset by peer")
        middle = OSError("io failed")
        middle.__cause__ = root
        top = RuntimeError("wrapped twice")
        top.__cause__ = middle
        assert _is_transient_network_error(top)

    def test_unrelated_exception_is_not_transient(self):
        assert not _is_transient_network_error(ValueError("bad payload"))
        assert not _is_transient_network_error(KeyError("missing"))

    def test_self_referential_chain_terminates(self):
        # A cycle in the cause chain must not hang the classifier.
        exc = RuntimeError("loop")
        exc.__cause__ = exc
        assert not _is_transient_network_error(exc)


class TestApiCallWithRetry:
    """Retry/backoff behavior of the shared wrapper."""

    def test_returns_immediately_on_success(self):
        fn = MagicMock(return_value={"ok": True})
        assert api_call_with_retry(fn, "arg", key="value") == {"ok": True}
        fn.assert_called_once_with("arg", key="value")

    def test_retries_429_then_succeeds(self):
        fn = MagicMock(side_effect=[_StatusError(429), {"ok": True}])
        with patch.object(_http.time, "sleep") as sleep:
            assert api_call_with_retry(fn) == {"ok": True}
        assert fn.call_count == 2
        sleep.assert_called_once_with(2.0)

    def test_retries_5xx_then_succeeds(self):
        fn = MagicMock(side_effect=[_StatusError(503), _StatusError(500), {"ok": True}])
        with patch.object(_http.time, "sleep") as sleep:
            assert api_call_with_retry(fn) == {"ok": True}
        assert fn.call_count == 3
        # Backoff doubles between attempts.
        assert [c.args[0] for c in sleep.call_args_list] == [2.0, 4.0]

    def test_retries_protocol_error_then_succeeds(self):
        # Regression test for the crash that killed a multi-hour backtest fetch:
        # a status-less ProtocolError used to be re-raised on first occurrence.
        inner = IncompleteRead(partial=b"", expected=100)
        broken = ProtocolError(f"Connection broken: {inner!r}", inner)
        broken.__cause__ = inner
        fn = MagicMock(side_effect=[broken, {"ok": True}])
        with patch.object(_http.time, "sleep") as sleep:
            assert api_call_with_retry(fn) == {"ok": True}
        assert fn.call_count == 2
        sleep.assert_called_once_with(2.0)

    def test_retries_connection_reset_then_succeeds(self):
        fn = MagicMock(side_effect=[ConnectionResetError("reset by peer"), {"ok": True}])
        with patch.object(_http.time, "sleep"):
            assert api_call_with_retry(fn) == {"ok": True}
        assert fn.call_count == 2

    def test_non_retryable_status_fails_fast(self):
        fn = MagicMock(side_effect=_StatusError(400))
        with patch.object(_http.time, "sleep") as sleep:
            with pytest.raises(_StatusError):
                api_call_with_retry(fn)
        fn.assert_called_once()
        sleep.assert_not_called()

    def test_non_network_exception_fails_fast(self):
        fn = MagicMock(side_effect=ValueError("bad payload"))
        with patch.object(_http.time, "sleep") as sleep:
            with pytest.raises(ValueError):
                api_call_with_retry(fn)
        fn.assert_called_once()
        sleep.assert_not_called()

    def test_exhausts_attempts_and_reraises_transient_error(self):
        fn = MagicMock(side_effect=ProtocolError("Connection broken"))
        with patch.object(_http.time, "sleep"):
            with pytest.raises(ProtocolError):
                api_call_with_retry(fn)
        assert fn.call_count == _http._MAX_ATTEMPTS


class TestFetchJsonPage:
    """Raw-response status checking and JSON parsing."""

    @staticmethod
    def _response(status: int, body: bytes) -> MagicMock:
        resp = MagicMock()
        resp.status = status
        resp.data = body
        return resp

    def test_parses_2xx_body(self):
        fetch_fn = MagicMock(return_value=self._response(200, b'{"markets": [1, 2]}'))
        assert fetch_json_page(fetch_fn, limit=10) == {"markets": [1, 2]}
        fetch_fn.assert_called_once_with(limit=10)

    def test_reads_body_when_data_unset(self):
        resp = MagicMock()
        resp.status = 200
        resp.data = None
        resp.read.return_value = b'{"ok": true}'
        assert fetch_json_page(MagicMock(return_value=resp)) == {"ok": True}
        resp.read.assert_called_once()

    def test_non_2xx_raises_api_exception(self):
        # The raw SDK variants don't raise on 4xx/5xx; fetch_json_page restores
        # that so api_call_with_retry can still see a retryable status.
        fetch_fn = MagicMock(return_value=self._response(429, b'{"error": "slow down"}'))
        with pytest.raises(ApiException):
            fetch_json_page(fetch_fn)


class _RecordingAuth:
    """Stand-in for KalshiAuth that records how create_auth_headers was called."""

    def __init__(self):
        self.calls: list[tuple] = []

    def create_auth_headers(self, *args, **kwargs) -> dict:
        self.calls.append((args, kwargs))
        return {"KALSHI-SIG": "x"}


class TestSignedRequestJson:
    """URL building, signing scope, headers, and no-retry contract."""

    _HOST = "https://demo-api.kalshi.co/trade-api/v2"
    _PATH = "/trade-api/v2/portfolio/events/orders"

    @staticmethod
    def _client(host: str, response=None, request_side_effect=None) -> SimpleNamespace:
        """Build a fake KalshiClient exposing configuration/kalshi_auth/rest_client."""
        rest_client = MagicMock()
        if request_side_effect is not None:
            rest_client.request.side_effect = request_side_effect
        else:
            rest_client.request.return_value = response
        return SimpleNamespace(
            configuration=SimpleNamespace(host=host),
            kalshi_auth=_RecordingAuth(),
            rest_client=rest_client,
        )

    @staticmethod
    def _response(status: int, payload: dict) -> SimpleNamespace:
        # reason/getheaders are what ApiException.from_response reads off a real
        # RESTResponse on the non-2xx path, so the stand-in must carry them too.
        return SimpleNamespace(
            status=status,
            data=json.dumps(payload).encode("utf-8"),
            reason="",
            getheaders=lambda: {},
        )

    def test_auth_headers_signed_over_method_and_path_only(self):
        # Kalshi signs timestamp + METHOD + PATH; the body must never reach the
        # signer, or a body change would invalidate an otherwise-valid signature.
        client = self._client(self._HOST, self._response(201, {"order": {"id": "a"}}))
        body = {"count": 3, "ticker": "KX-1"}
        signed_request_json(client, "POST", self._PATH, body=body)

        assert len(client.kalshi_auth.calls) == 1
        args, kwargs = client.kalshi_auth.calls[0]
        assert args == ("POST", self._PATH)
        assert kwargs == {}
        # The body dict is not passed to the signer in any form.
        assert body not in args and body not in kwargs.values()

        _, sent_kwargs = client.rest_client.request.call_args
        assert sent_kwargs["headers"]["KALSHI-SIG"] == "x"

    def test_body_and_content_type_passed_to_rest_client(self):
        client = self._client(self._HOST, self._response(200, {"ok": True}))
        body = {"action": "buy", "count": 2}
        signed_request_json(client, "POST", self._PATH, body=body)

        _, kwargs = client.rest_client.request.call_args
        # The SDK json.dumps-serializes a dict body itself — pass it unchanged.
        assert kwargs["body"] is body
        assert kwargs["headers"]["Content-Type"] == "application/json"

    def test_no_content_type_when_body_is_none(self):
        client = self._client(self._HOST, self._response(200, {"ok": True}))
        signed_request_json(client, "GET", self._PATH)

        _, kwargs = client.rest_client.request.call_args
        assert kwargs["body"] is None
        assert not [k for k in kwargs["headers"] if k.lower() == "content-type"]

    def test_query_params_appended_to_url_not_signature(self):
        client = self._client(self._HOST, self._response(200, {"ok": True}))
        signed_request_json(client, "GET", self._PATH, query={"a": 1, "b": None})

        args, _ = client.rest_client.request.call_args
        assert args[1].endswith("?a=1")          # None-valued params are omitted
        # Query strings are excluded from Kalshi's signature — bare path only.
        assert client.kalshi_auth.calls[0][0] == ("GET", self._PATH)

    def test_non_2xx_raises_apiexception(self):
        # Same contract as fetch_json_page: the raw transport doesn't raise, so
        # the helper must, or an order rejection would parse as a success body.
        client = self._client(self._HOST, self._response(400, {"error": "bad request"}))
        with pytest.raises(ApiException):
            signed_request_json(client, "POST", self._PATH, body={"count": 1})

    def test_2xx_returns_parsed_json(self):
        client = self._client(self._HOST, self._response(201, {"order": {"status": "executed"}}))
        result = signed_request_json(client, "POST", self._PATH, body={"count": 1})
        assert result == {"order": {"status": "executed"}}

    def test_exactly_one_transport_call_no_internal_retry(self):
        # A retried fill-or-kill order leg could double-fill; the helper must
        # never retry on its own (see the CLAUDE.md order-submission rule).
        client = self._client(self._HOST, request_side_effect=ConnectionResetError("reset"))
        with pytest.raises(ConnectionResetError):
            signed_request_json(client, "POST", self._PATH, body={"count": 1})
        assert client.rest_client.request.call_count == 1

    def test_host_taken_from_client_configuration(self):
        client = self._client(self._HOST, self._response(200, {"ok": True}))
        signed_request_json(client, "GET", self._PATH)

        url = client.rest_client.request.call_args[0][1]
        assert url.startswith("https://demo-api.kalshi.co")
        # configuration.host already carries /trade-api/v2 and so does `path`;
        # only scheme+netloc are taken from the host, so it appears exactly once.
        assert url.count("/trade-api/v2") == 1
        assert url == f"https://demo-api.kalshi.co{self._PATH}"


class TestEmpty2xxBodyStillRaises:
    """TS-17: a 2xx with an empty body must keep RAISING, deliberately.

    Returning {} here looks obvious and is dangerous. trader._read_position
    would answer "the account is flat" when the truth is unknown — during the
    window where an unhedged NO leg may be open — and eight cursor-pagination
    loops would read a falsy page as "cleanly finished" and truncate silently,
    including the settled-market archive, which persists its day slices as
    complete. The loud failure is load-bearing; the one call site where it
    costs money is fixed in trader._execute_transfer instead.
    """

    @staticmethod
    def _response(status: int, body: bytes) -> MagicMock:
        resp = MagicMock()
        resp.status = status
        resp.data = body
        return resp

    def test_empty_2xx_body_raises_rather_than_returning_empty(self):
        fetch_fn = MagicMock(return_value=self._response(204, b""))
        with pytest.raises(ValueError):
            fetch_json_page(fetch_fn)

    def test_non_json_2xx_body_raises(self):
        fetch_fn = MagicMock(return_value=self._response(200, b"<html>oops</html>"))
        with pytest.raises(ValueError):
            fetch_json_page(fetch_fn)


class TestExtractStatus:
    """
    TS-28: _extract_status decides whether api_call_with_retry sees a 429/5xx
    at all. Returning None where a status exists turns a retryable failure into
    a fatal one; inventing one does the reverse.
    """

    def test_reads_the_sdk_status_attribute(self):
        assert _http._extract_status(SimpleNamespace(status=429)) == 429

    def test_reads_a_requests_style_status_code(self):
        assert _http._extract_status(SimpleNamespace(status_code=503)) == 503

    def test_prefers_status_over_a_nested_response(self):
        exc = SimpleNamespace(status=429, response=SimpleNamespace(status_code=500))
        assert _http._extract_status(exc) == 429

    def test_falls_back_to_a_nested_response(self):
        exc = SimpleNamespace(response=SimpleNamespace(status_code=502))
        assert _http._extract_status(exc) == 502

    def test_none_when_no_status_is_discoverable(self):
        # The caller treats None as NON-retryable, so this is the fail-closed
        # answer for a transport error that carries no HTTP status at all.
        assert _http._extract_status(ValueError("boom")) is None

    def test_ignores_a_non_integer_status(self):
        # A drifted payload could put a string here; "429" is not a status the
        # backoff logic can compare, and guessing would be worse than None.
        assert _http._extract_status(SimpleNamespace(status="429")) is None

    def test_ignores_a_response_whose_status_code_is_not_an_int(self):
        exc = SimpleNamespace(response=SimpleNamespace(status_code=None))
        assert _http._extract_status(exc) is None


class TestNonObject2xxBodyIsReturnedUnnarrowed:
    """DR-05: a 2xx body that parses to something other than an object comes
    back AS IS — the helpers return Any, not dict.

    _check_and_parse hands back whatever the JSON parser produced, and both
    public helpers were annotated `-> dict` while doing so. The annotation was
    the only thing suggesting callers could `.get()` the result unconditionally;
    trader._execute_transfer did, and a body of b'"accepted"' raised
    AttributeError AFTER the POST had already moved money. These pin the real
    contract the isinstance guard there now relies on: no exception, no
    coercion, no empty dict — the parsed value itself, including the None a
    literal JSON `null` parses to.
    """

    # Every JSON type a 2xx body can carry that is NOT an object.
    NON_OBJECT_BODIES = [
        (b'"accepted"', "accepted"),
        (b"[]", []),
        (b'[{"a": 1}]', [{"a": 1}]),
        (b"null", None),
        (b"123", 123),
        (b"true", True),
    ]

    @staticmethod
    def _response(status: int, body: bytes) -> SimpleNamespace:
        # reason/getheaders are what ApiException.from_response reads off a real
        # RESTResponse; harmless on the 2xx path and required if one ever isn't.
        return SimpleNamespace(
            status=status, data=body, reason="OK", getheaders=lambda: {}
        )

    @pytest.mark.parametrize("body,expected", NON_OBJECT_BODIES)
    def test_fetch_json_page_returns_the_parsed_value(self, body, expected):
        fetch_fn = MagicMock(return_value=self._response(200, body))
        assert fetch_json_page(fetch_fn) == expected

    def test_fetch_json_page_returns_none_for_a_literal_json_null(self):
        # `== None` would pass for several wrong answers; pin identity, because
        # None is precisely what makes a caller's `.get()` an AttributeError.
        fetch_fn = MagicMock(return_value=self._response(200, b"null"))
        assert fetch_json_page(fetch_fn) is None

    @pytest.mark.parametrize("body,expected", NON_OBJECT_BODIES)
    def test_signed_request_json_returns_the_parsed_value(self, body, expected):
        client = SimpleNamespace(
            configuration=SimpleNamespace(host="https://demo-api.kalshi.co/trade-api/v2"),
            kalshi_auth=_RecordingAuth(),
            rest_client=MagicMock(),
        )
        client.rest_client.request.return_value = self._response(200, body)
        result = signed_request_json(
            client, "POST", "/trade-api/v2/portfolio/intra_exchange_instance_transfer",
            body={"amount": 1},
        )
        assert result == expected
        # Single-shot, as always on this helper: one transport call, no retry.
        assert client.rest_client.request.call_count == 1

    def test_annotations_do_not_promise_a_dict(self):
        # The honest annotation is what stops the next caller from assuming
        # .get() is safe; nothing at runtime enforces it, so pin it in the
        # source text. Only the signature is inspected — the docstring's own
        # "a `dict` for every Kalshi endpoint ... observed" wording is prose
        # about practice, not a promise, and must not trip this.
        for fn in (fetch_json_page, signed_request_json):
            source = inspect.getsource(fn)
            signature = source.split('"""')[0]
            assert "-> dict" not in signature
            assert "-> Any" in signature


# Error responses Kalshi's order endpoint sent in live trading, word for word
_MISSING_PARAMETERS_BODY = (
    '{"error":{"code":"missing_parameters","message":"missing parameters",'
    '"details":"Key: \'CreateOrderV2Request.SelfTradePreventionType\' '
    'Error:Field validation for \'SelfTradePreventionType\' failed on the '
    '\'required\' tag"}}'
)
_TOO_MANY_REQUESTS_BODY = '{"error":{"code":"too_many_requests","message":"too many requests"}}'


def _raised_by_the_sdk(status: int, reason: str, body: bytes) -> ApiException:
    """Return the error _check_and_parse raises for a rejected response, with
    its status, reason, headers and body."""
    resp = SimpleNamespace(
        status=status, reason=reason, data=body,
        getheaders=lambda: {
            "Content-Type": "application/json; charset=utf-8",
            "Via": "1.1 bf301dc40604cc700e6167cb307dc8ca.cloudfront.net (CloudFront)",
            "X-Amz-Cf-Id": "tXxaKTerCFYr3xr9TMkS6bDgVOYSG54dbMQrLCM6BNh",
        },
    )
    with pytest.raises(ApiException) as exc_info:
        _http._check_and_parse(resp)
    return exc_info.value


class TestApiErrorSummary:
    """api_error_summary gives one line: the HTTP status and reason, then
    Kalshi's error code, message and details, and no response headers."""

    def test_status_reason_code_message_and_details_on_one_line(self):
        exc = _raised_by_the_sdk(400, "Bad Request", _MISSING_PARAMETERS_BODY.encode())
        assert api_error_summary(exc) == (
            "HTTP 400 Bad Request — missing_parameters: missing parameters"
            " (Key: 'CreateOrderV2Request.SelfTradePreventionType' Error:Field"
            " validation for 'SelfTradePreventionType' failed on the 'required' tag)"
        )

    def test_the_headers_the_sdk_text_carries_are_left_out(self):
        exc = _raised_by_the_sdk(429, "Too Many Requests", _TOO_MANY_REQUESTS_BODY.encode())
        # The exception's own text runs over several lines and lists the headers
        assert len(str(exc).splitlines()) >= 4
        assert "cloudfront" in str(exc)
        summary = api_error_summary(exc)
        assert summary == "HTTP 429 Too Many Requests — too_many_requests: too many requests"
        assert "cloudfront" not in summary and "\n" not in summary

    @pytest.mark.parametrize("body", [
        _TOO_MANY_REQUESTS_BODY,                   # text, as _check_and_parse decodes it
        _TOO_MANY_REQUESTS_BODY.encode(),          # UTF-8 bytes
    ])
    def test_a_text_or_bytes_body_is_read(self, body):
        exc = ApiException(status=429, reason="Too Many Requests", body=body)
        assert api_error_summary(exc) == (
            "HTTP 429 Too Many Requests — too_many_requests: too many requests"
        )

    @pytest.mark.parametrize("body", [None, "", "   ", b"\xff\xfe", 123])
    def test_no_readable_body_adds_nothing(self, body):
        exc = ApiException(status=502, reason="Bad Gateway", body=body)
        assert api_error_summary(exc) == "HTTP 502 Bad Gateway"

    @pytest.mark.parametrize("body, shown", [
        ("<html>\n<body>502 Bad Gateway</body></html>", "<html> <body>502 Bad Gateway</body></html>"),
        ("upstream timed out", "upstream timed out"),
        ("[]", "[]"),
        ('{"message": "not under error"}', '{"message": "not under error"}'),
        ('{"error": "a string, not an object"}', '{"error": "a string, not an object"}'),
        ('{"error": {}}', '{"error": {}}'),
        (b"plain bytes", "plain bytes"),
    ])
    def test_a_body_that_is_not_the_exchange_error_object_is_kept_on_one_line(self, body, shown):
        # A body that is not in Kalshi's error format is shown, flattened onto
        # one line
        exc = ApiException(status=502, reason="Bad Gateway", body=body)
        assert api_error_summary(exc) == f"HTTP 502 Bad Gateway: {shown}"

    def test_only_the_fields_present_are_printed(self):
        code_only = ApiException(status=409, reason="Conflict", body='{"error": {"code": "c"}}')
        assert api_error_summary(code_only) == "HTTP 409 Conflict — c"
        message_only = ApiException(status=409, reason="Conflict", body='{"error": {"message": "m"}}')
        assert api_error_summary(message_only) == "HTTP 409 Conflict — m"
        details_only = ApiException(
            status=409, reason="Conflict", body='{"error": {"code": "", "details": "d"}}',
        )
        assert api_error_summary(details_only) == "HTTP 409 Conflict (d)"
        no_reason = ApiException(status=409, body='{"error": {"code": "c", "message": "m"}}')
        assert api_error_summary(no_reason) == "HTTP 409 — c: m"

    def test_line_breaks_inside_the_body_fields_are_flattened(self):
        body = json.dumps({"error": {"code": "bad\nrequest", "message": "one\r\n  two"}})
        exc = ApiException(status=400, reason="Bad\nRequest", body=body)
        assert api_error_summary(exc) == "HTTP 400 Bad Request — bad request: one two"

    def test_control_characters_become_spaces(self):
        # Control characters in the body become spaces
        body = json.dumps({"error": {"code": "bad", "message": "value \u0007\u001b[0m\u0000 here"}})
        exc = ApiException(status=400, reason="Bad Request", body=body)
        summary = api_error_summary(exc)
        assert summary == "HTTP 400 Bad Request — bad: value [0m here"
        assert summary.isprintable()
        assert api_error_summary(ValueError("a\x1bb\x00c")) == "ValueError: a b c"

    def test_only_a_status_attribute_makes_an_http_summary(self):
        # Only an error with a .status value is described as "HTTP <status>
        # <reason>"; one whose status sits elsewhere is described by its message
        exc = RuntimeError("503 Server Error: upstream said no")
        exc.response = SimpleNamespace(status_code=503)
        assert api_error_summary(exc) == "RuntimeError: 503 Server Error: upstream said no"

    @pytest.mark.parametrize("exc, expected", [
        (TimeoutError("timeout"), "TimeoutError: timeout"),
        (ProtocolError("Connection aborted.", ConnectionResetError(54)),
         "ProtocolError: ('Connection aborted.', ConnectionResetError(54))"),
        (ValueError("Unclassifiable V2 order response: fill_count=3, requested=5\nmore"),
         "ValueError: Unclassifiable V2 order response: fill_count=3, requested=5"),
        (KeyError("order"), "KeyError: 'order'"),
        (ValueError(), "ValueError"),
    ])
    def test_an_error_without_a_status_is_named_with_its_first_line(self, exc, expected):
        assert api_error_summary(exc) == expected

    def test_a_long_description_is_cut_to_the_limit(self):
        body = json.dumps({"error": {"code": "c", "message": "m", "details": "x" * 1000}})
        exc = ApiException(status=400, reason="Bad Request", body=body)
        summary = api_error_summary(exc)
        assert len(summary) == _http._ERROR_SUMMARY_MAX_CHARS
        assert summary.startswith("HTTP 400 Bad Request — c: m (xxx")
        assert summary.endswith("…")
        assert api_error_summary(exc, limit=12) == "HTTP 400 Ba…"
        assert api_error_summary(ValueError("short"), limit=12) == "ValueError:…"
        assert api_error_summary(ValueError("s")) == "ValueError: s"

    def test_it_never_raises(self):
        class ExplodingStatus(Exception):
            @property
            def status(self):
                raise RuntimeError("boom")

        class ExplodingStr(Exception):
            def __str__(self):
                raise RuntimeError("boom")

        class ExplodingBody(ApiException):
            @property
            def body(self):
                raise RuntimeError("boom")

            @body.setter
            def body(self, value):
                pass

        class ExplodingName(type):
            @property
            def __name__(cls):
                raise RuntimeError("boom")

        class Unnamed(Exception, metaclass=ExplodingName):
            pass

        assert api_error_summary(ExplodingStatus()) == "ExplodingStatus"
        assert api_error_summary(ExplodingStr()) == "ExplodingStr"
        # A body that cannot be read leaves the status and reason
        assert api_error_summary(ExplodingBody(status=500, reason="Internal")) == "HTTP 500 Internal"
        assert api_error_summary(Unnamed("x")) == "Exception: x"
        # A class name is printed on one line too
        assert api_error_summary(type("Bad\nName", (Exception,), {})()) == "Bad Name"


class TestApiErrorPayload:
    """api_error_payload returns the error details in Kalshi's response, or
    None when the body is not in that form."""

    def test_the_error_object_is_returned(self):
        exc = ApiException(status=400, reason="Bad Request", body=_MISSING_PARAMETERS_BODY)
        error = api_error_payload(exc)
        assert error["code"] == "missing_parameters"
        assert error["message"] == "missing parameters"
        assert "SelfTradePreventionType" in error["details"]

    @pytest.mark.parametrize("body", [
        None, "", "not json", b"\xff\xfe", 123, "[]", '{"error": "x"}', '{"code": "c"}',
        "[" * 100_000,
    ])
    def test_anything_else_is_none(self, body):
        assert api_error_payload(ApiException(status=400, body=body)) is None

    def test_an_exception_with_no_body_is_none(self):
        assert api_error_payload(TimeoutError("timeout")) is None


def _raised_from(error: BaseException, cause: BaseException | None) -> BaseException:
    """
    Raise an error from the one behind it, as urllib3 does, and return it with its cause set.

    Args:
        error (BaseException): The error urllib3 raises.
        cause (BaseException | None): The error behind it, or None for none.

    Returns:
        BaseException: The error, with __cause__ (and __context__) as raising set them.
    """
    try:
        if cause is None:
            raise error
        try:
            raise cause
        except BaseException as behind:
            raise error from behind
    except BaseException as raised:
        return raised


def _gave_up(reason: BaseException) -> MaxRetryError:
    """
    Make the MaxRetryError urllib3 raises once its reconnects are used up, raised from the last failure.

    Args:
        reason (BaseException): The last connection's error.

    Returns:
        MaxRetryError: The error a read raises to api_call_with_retry.
    """
    return _raised_from(MaxRetryError(None, "/trade-api/v2/portfolio/balance", reason), reason)


def _dns_failure() -> BaseException:
    """
    Make urllib3's error for an address it could not look up.

    Returns:
        NameResolutionError: Raised from socket.gaierror, as urllib3 raises it.
    """
    lookup = socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided, or not known")
    return _raised_from(NameResolutionError("api.elections.kalshi.com", None, lookup), lookup)


def _unreachable() -> BaseException:
    """
    Make urllib3's error for a network with no route to Kalshi.

    Returns:
        NewConnectionError: Raised from a plain OSError, as urllib3 raises it.
    """
    behind = OSError(errno.ENETUNREACH, "Network is unreachable")
    return _raised_from(NewConnectionError(None, f"Failed to establish a new connection: {behind}"), behind)


def _handshake_failed() -> BaseException:
    """
    Make the error auth's connections raise for a TLS handshake that failed.

    Returns:
        TLSHandshakeError: Raised from the TLS layer's own error.
    """
    behind = ssl.SSLEOFError(8, "EOF occurred in violation of protocol")
    return _raised_from(TLSHandshakeError(None, f"TLS handshake failed: {behind}"), behind)


class TestAReadThatCouldNotConnectIsTriedAgain:
    """
    SW-14: once urllib3 has used its reconnects, a read whose connection could
    not be opened raises a MaxRetryError raised from the connect error. Every
    such error is a urllib3 ConnectTimeoutError, which api_call_with_retry
    tries again after a pause, whatever the error behind it.
    """

    _CONNECT_ERRORS = [
        pytest.param(_dns_failure, id="DNS failure"),
        pytest.param(_unreachable, id="unreachable network"),
        pytest.param(lambda: ConnectTimeoutError(None, "Connection timed out. (connect timeout=10)"),
                     id="plain connect timeout"),
        pytest.param(_handshake_failed, id="failed TLS handshake"),
    ]

    @pytest.mark.parametrize("connect_error", _CONNECT_ERRORS)
    def test_the_cause_chain_walk_finds_it_inside_max_retry_error(self, connect_error):
        """urllib3's own wrapper hides the connect error one level down, where the walk looks."""
        assert _is_transient_network_error(_gave_up(connect_error()))

    @pytest.mark.parametrize("connect_error", _CONNECT_ERRORS)
    def test_the_read_succeeds_on_the_next_try(self, connect_error):
        """The first try could not connect; after one pause the next try succeeds."""
        fn = MagicMock(side_effect=[_gave_up(connect_error()), {"ok": True}])
        with patch.object(_http.time, "sleep") as sleep:
            assert api_call_with_retry(fn) == {"ok": True}
        assert fn.call_count == 2
        sleep.assert_called_once_with(_http._INITIAL_DELAY)


def _expired(status: int | None = None, code: str | None = None) -> ApiException:
    """
    Make the error a read raises when Kalshi refuses it, as _check_and_parse raises it.

    Args:
        status (int | None): The HTTP status; None for the expired-signature status.
        code (str | None): The error code in the body; None for the expired-signature code.

    Returns:
        ApiException: The error, with Kalshi's JSON error body.
    """
    status = config.KALSHI_EXPIRED_SIGNATURE_HTTP_STATUS if status is None else status
    code = config.KALSHI_EXPIRED_SIGNATURE_ERROR_CODE if code is None else code
    body = json.dumps({"error": {"code": code, "message": "header timestamp expired"}})
    return _raised_by_the_sdk(status, "Unauthorized", body.encode("utf-8"))


class TestAnExpiredSignatureIsSignedAnew:
    """
    SW-14: urllib3 sends a read again, at once, with its first signature after
    a kept-open connection turns out dead, and Kalshi refuses a signature that
    is too old with an HTTP 401 that names it. api_call_with_retry tries such
    a read again, at most config.KALSHI_EXPIRED_SIGNATURE_RETRIES times per
    call (one page of a paginated read), and every try calls the function
    anew, which signs anew. Any other 401 is never tried again.
    """

    def test_one_try_again_is_allowed(self):
        """The allowance the notes and the code comments describe: one try per call."""
        assert config.KALSHI_EXPIRED_SIGNATURE_RETRIES == 1

    def test_the_constants_are_the_observed_response(self):
        """The wire values Kalshi sent for an expired signature; config is the one place they live."""
        assert config.KALSHI_EXPIRED_SIGNATURE_HTTP_STATUS == 401
        assert config.KALSHI_EXPIRED_SIGNATURE_ERROR_CODE == "header_timestamp_expired"

    def test_an_expired_signature_is_tried_again_and_succeeds(self, caplog):
        """The refused read is tried once more after the usual pause, and that try succeeds."""
        fn = MagicMock(side_effect=[_expired(), {"ok": True}])
        with patch.object(_http.time, "sleep") as sleep, caplog.at_level("WARNING"):
            assert api_call_with_retry(fn) == {"ok": True}
        assert fn.call_count == 2
        sleep.assert_called_once_with(_http._INITIAL_DELAY)
        # The log names the reason, not only the status
        assert config.KALSHI_EXPIRED_SIGNATURE_ERROR_CODE in caplog.text

    def test_a_second_expiry_in_the_same_call_raises_after_one_try_again(self):
        """A fresh signature that is refused too is raised (most often a wrong clock): no more tries."""
        fn = MagicMock(side_effect=[_expired(), _expired(), {"ok": True}])
        with patch.object(_http.time, "sleep") as sleep:
            with pytest.raises(ApiException) as error:
                api_call_with_retry(fn)
        assert error.value.status == config.KALSHI_EXPIRED_SIGNATURE_HTTP_STATUS
        assert fn.call_count == 1 + config.KALSHI_EXPIRED_SIGNATURE_RETRIES
        assert sleep.call_count == config.KALSHI_EXPIRED_SIGNATURE_RETRIES

    def test_a_passing_failure_before_an_expiry_leaves_its_allowance(self):
        """Only expiries count against the allowance: a dropped connection first does not use it."""
        fn = MagicMock(side_effect=[ProtocolError("Connection broken"), _expired(), {"ok": True}])
        with patch.object(_http.time, "sleep"):
            assert api_call_with_retry(fn) == {"ok": True}
        assert fn.call_count == 3

    def test_the_allowance_counts_expiries_in_one_call_whatever_comes_between(self):
        """A passing failure between two expiries does not give the second one a try."""
        fn = MagicMock(side_effect=[_expired(), ProtocolError("Connection broken"), _expired(),
                                    {"ok": True}])
        with patch.object(_http.time, "sleep"):
            with pytest.raises(ApiException):
                api_call_with_retry(fn)
        assert fn.call_count == 3

    def test_each_call_has_its_own_allowance(self):
        """The count starts again for the next read."""
        fn = MagicMock(side_effect=[_expired(), {"ok": 1}, _expired(), {"ok": 2}])
        with patch.object(_http.time, "sleep"):
            assert api_call_with_retry(fn) == {"ok": 1}
            assert api_call_with_retry(fn) == {"ok": 2}
        assert fn.call_count == 4

    @pytest.mark.parametrize("refusal", [
        pytest.param(lambda: _expired(code="authentication_error"), id="another 401 code"),
        pytest.param(lambda: _raised_by_the_sdk(
            config.KALSHI_EXPIRED_SIGNATURE_HTTP_STATUS, "Unauthorized", b"not json"),
            id="a 401 whose body is not Kalshi's error"),
        pytest.param(lambda: _raised_by_the_sdk(
            config.KALSHI_EXPIRED_SIGNATURE_HTTP_STATUS, "Unauthorized", b'{"error": "unauthorized"}'),
            id="a 401 with no error code"),
        pytest.param(lambda: _expired(status=403), id="the code on another status"),
    ])
    def test_any_other_refusal_is_not_tried_again(self, refusal):
        """Only the expired-signature 401 is tried again; anything else raises at once."""
        fn = MagicMock(side_effect=[refusal(), {"ok": True}])
        with patch.object(_http.time, "sleep") as sleep:
            with pytest.raises(ApiException):
                api_call_with_retry(fn)
        fn.assert_called_once()
        sleep.assert_not_called()
