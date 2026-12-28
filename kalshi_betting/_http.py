"""
File: _http.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Shared HTTP helpers for Kalshi SDK calls: a retry wrapper (429/5xx,
    transient connection failures, a connection that could not be opened and,
    once per call, an expired signature, with exponential backoff), a
    raw-response JSON fetcher for the SDK's `*_without_preload_content`
    endpoint variants, and signed_request_json() — a signed arbitrary-method
    (GET/POST/...) raw request for API routes the pinned SDK has no generated
    method for. Both the live scanner and the historical fetch pipeline import
    from here so backoff behavior stays consistent and there is no scanner →
    historical reverse import. It also describes failed requests:
    api_error_payload() reads the error details Kalshi sends back, and
    api_error_summary() turns a failed request into one short line of text for
    trader.py and scanner.py to log. main.py records one the same way: the
    exception that stopped a production run started with --result-file, in that
    run's result. backtest.py stops with one when the account balance it starts
    from cannot be read.

Dependencies:
    Imports only config.py from the project (the expired-signature retry count
    and the reply that names an expired signature), which imports nothing from
    the project, so auth.py, scanner.py, trader.py, and historical.py can all
    import from it without introducing cycles (the standalone, human-run
    verification CLI kept deliberately outside the pipeline's import graph also
    imports from here — see CLAUDE.md's pipeline-isolation rule). Imports
    ApiException from the kalshi_python_sync SDK to re-raise raw-response HTTP
    errors with the same exception types the modeled calls used, and
    (optionally) urllib3's exception types to recognize transport-level drops.
    Defines TLSHandshakeError, which auth.py's connections raise when a TLS
    handshake fails.

Notes:
    The Kalshi SDK's ApiException exposes .status; requests-based errors expose
    .response.status_code. We look for either. A status-less exception is
    retryable only if it is a recognized transient connection failure (see
    _TRANSIENT_NETWORK_ERRORS), a connection that could not be opened
    included (a DNS failure, a refused connection or an unreachable network,
    a connect timeout, a failed TLS handshake); anything else is re-raised
    immediately. Of the statuses, 429, 500, 502, 503 and 504 are retried, and
    so is a 401 that names an expired signature, once per api_call_with_retry
    call, which is one page of a paginated read
    (config.KALSHI_EXPIRED_SIGNATURE_RETRIES): the next try is signed anew.
    Any other 401 is re-raised at once.

    fetch_json_page() exists because of 2026-07 API drift: several endpoints
    stopped sending the legacy integer-cent fields the pinned SDK's response
    models type as required, so modeled calls raise pydantic ValidationError.
    Raw-response variants bypass the models — but they also skip the SDK's
    status check, which fetch_json_page restores.

    signed_request_json() does the same for routes the SDK has no method for:
    trader.py sends every order to the V2 order endpoint
    /portfolio/events/orders through it, and the collateral transfer to
    config.TRANSFER_PATH. It shares fetch_json_page's status check and JSON
    parse (_check_and_parse). It never retries, and the client's connection
    library never sends a POST again (it reconnects, up to 3 times, only when
    it could not open the connection, the network connection or its TLS
    handshake, before any byte of the request is sent; auth.build_client sets
    this): a resent order can fill twice and a resent transfer moves the money
    twice. Read-only callers wrap it in api_call_with_retry themselves. Every
    request either helper sends has the client's time limit
    (config.KALSHI_REQUEST_TIMEOUT_SECONDS, set by auth.build_client), or on
    the live dashboard's client that client's own
    (config.LIVE_KALSHI_TIMEOUT_SECONDS), so a stalled connection raises
    instead of waiting forever.

    Neither helper checks the type of a 2xx body, so both return `Any`: a
    body of `"accepted"`, `[]`, `123`, `true` or `null` (None) reaches the
    caller as-is, and a caller that calls `.get()` on it or indexes it
    raises. That loud failure is intended almost everywhere, orders
    included: a buy leg that raises is settled from the account's positions
    by trader._execute_one, and an unwind that raises is reported
    rollback_failed. trader._execute_transfer is the
    exception and checks the type itself, because nothing reconciles a
    transfer afterwards (DR-05). A few read-only lookups also check it.
"""
import json
import logging
import time
from collections.abc import Callable
from http.client import IncompleteRead
from typing import Any
from urllib.parse import urlencode, urlparse

from kalshi_python_sync.exceptions import ApiException

from .config import (
    KALSHI_EXPIRED_SIGNATURE_ERROR_CODE,
    KALSHI_EXPIRED_SIGNATURE_HTTP_STATUS,
    KALSHI_EXPIRED_SIGNATURE_RETRIES,
)

# Optional acceleration: the backtest's settled-market fetch parses tens of
# millions of JSON records and is CPU-bound on exactly this call. orjson is an
# optional extra (`pip install -e ".[perf]"`); the stdlib fallback is fully
# equivalent, just slower. Both accept bytes or str.
try:
    import orjson

    _json_loads: Callable[[Any], Any] = orjson.loads
except ImportError:
    _json_loads = json.loads

# HTTP status codes worth retrying: 429 (rate limit) plus common transient 5xx errors.
# 500 / 502 / 503 / 504 sometimes appear during Kalshi maintenance or upstream blips.
_RETRYABLE_STATUS: frozenset[int] = frozenset({429, 500, 502, 503, 504})

# Connection failures that carry no HTTP status but are as temporary as a 503:
# the connection could not be opened, dropped, timed out or hit a TLS error
# (urllib3's SSLError) before or while the reply arrived. api_call_with_retry
# retries them, with pauses. Below it, the Kalshi client's connection library
# reconnects up to 3 times when it could not open the connection (the network
# connection, or its TLS handshake: TLSHandshakeError below), before any byte
# of a request is sent, and sends a GET once more at once after a dropped
# connection or a read timeout; it never retries a TLS error in a reply and
# never sends a POST again (auth.build_client). A GET that drops or times out
# twice reaches this check as a MaxRetryError raised from the second failure,
# and one whose 4 connections could not be opened as a MaxRetryError raised
# from the last connect error. urllib3's ConnectTimeoutError is the parent
# class of every connect error: a DNS failure (NameResolutionError), a
# refused connection or an unreachable network (NewConnectionError), a failed
# TLS handshake (TLSHandshakeError, a NewConnectionError that
# auth._HandshakeCheckedConnection raises) and a plain connect timeout.
# Listing the parent class covers each of them whatever error lies behind it:
# a DNS failure is raised from socket.gaierror and an unreachable network from
# a plain OSError, which no other entry here matches.
# Retrying here is safe because every caller of api_call_with_retry is a
# read-only GET; orders never go through it (see trader._submit_order_v2). A
# certificate that fails its check is a TLS error too, so it is also tried
# again: a read whose TLS handshake always fails gives up only after about 62
# seconds of pauses (24 handshakes, 4 on each of the 6 tries), not at once.
_urllib3_transient: tuple[type[BaseException], ...]
try:
    # urllib3 ships as a dependency of the Kalshi SDK's rest client, but guard
    # the import so this module stays importable if that ever changes.
    from urllib3.exceptions import (
        ConnectTimeoutError,
        NewConnectionError,
        ProtocolError,
        ReadTimeoutError,
        SSLError,
    )

    class TLSHandshakeError(NewConnectionError):
        """
        The TLS handshake of a new connection failed, so nothing of the request was sent.

        auth.build_client's connections raise it in place of the handshake's
        own error (a TLS error, a reset or a stall). As a NewConnectionError it
        is a failure to open the connection, which urllib3 reconnects after
        for every method, an order included, just as for a refused connection.
        """

    # ConnectTimeoutError covers TLSHandshakeError too (see the comment above)
    _urllib3_transient = (ProtocolError, ReadTimeoutError, SSLError, ConnectTimeoutError)
except ImportError:  # pragma: no cover - urllib3 is always present in practice
    _urllib3_transient = ()

_TRANSIENT_NETWORK_ERRORS: tuple[type[BaseException], ...] = (
    *_urllib3_transient,
    IncompleteRead,     # truncated response body
    ConnectionError,    # builtin: reset / aborted / refused
    TimeoutError,       # builtin: socket timeout (socket.timeout is an alias)
)

# How far up an exception's __cause__/__context__ chain to look for a transient
# transport error. urllib3 raises most failed requests as a MaxRetryError
# from the error behind it (a ProtocolError, ReadTimeoutError or SSLError, a
# connect error raised from the operating system's own, or a
# TLSHandshakeError raised from the handshake's own error), wraps
# IncompleteRead in ProtocolError, and callers may wrap further; a shallow
# bounded walk catches those without risking a pathological loop on a deeply
# chained exception.
_CAUSE_CHAIN_DEPTH = 5

# Retry policy: 6 attempts total (1 initial + 5 retries), backoff doubling
# 2s/4s/8s/16s/32s between attempts. _MAX_DELAY is a defensive ceiling on the
# doubling, not a delay this policy actually reaches — with 5 retries the
# largest computed sleep is 32s; the cap only matters if _MAX_ATTEMPTS grows.
_MAX_ATTEMPTS = 6
_INITIAL_DELAY = 2.0
_MAX_DELAY = 60.0

# The longest description api_error_summary returns by default; anything
# longer is cut.
_ERROR_SUMMARY_MAX_CHARS = 300


def _extract_status(exc: BaseException) -> int | None:
    """
    Best-effort extraction of an HTTP status code from an exception.

    Kalshi's generated SDK raises ApiException with a .status attribute; libraries
    built on requests raise errors with .response.status_code. Returns None when
    no status can be found — the caller should treat that as non-retryable.

    Args:
        exc (BaseException): Exception raised by the API client.

    Returns:
        int | None: HTTP status code if discoverable, otherwise None.
    """
    for attr in ("status", "status_code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int):
            return value
    response = getattr(exc, "response", None)
    if response is not None:
        code = getattr(response, "status_code", None)
        if isinstance(code, int):
            return code
    return None


def _is_transient_network_error(exc: BaseException) -> bool:
    """
    Report whether an exception is a transient transport-level failure.

    Checks the exception itself and up to _CAUSE_CHAIN_DEPTH levels of its
    __cause__/__context__ chain, because the transport error that actually
    matters is often wrapped (urllib3 raises ProtocolError *from* an
    http.client.IncompleteRead). These carry no HTTP status, so
    _extract_status() returns None for them and they would otherwise be
    treated as fatal.

    Args:
        exc (BaseException): Exception raised by the API client.

    Returns:
        bool: True if the exception (or a shallow cause of it) is one of
            _TRANSIENT_NETWORK_ERRORS and the call is worth retrying.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    for _ in range(_CAUSE_CHAIN_DEPTH):
        if current is None or id(current) in seen:
            return False
        if isinstance(current, _TRANSIENT_NETWORK_ERRORS):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


def _check_and_parse(resp: Any) -> Any:
    """
    Apply the status check and JSON parse shared by every raw-response call.

    The SDK's `*_without_preload_content` variants (and a hand-built
    rest_client.request call) return the RESTResponse untouched: no response
    model, and no status check either. This restores the original error
    behavior by raising ApiException.from_response on non-2xx, which is what
    lets api_call_with_retry keep seeing retryable 429/5xx statuses exactly as
    it did for the modeled calls.

    Args:
        resp (Any): A RESTResponse-like object exposing .status and either a
            .data attribute or a .read() method for the body bytes.

    Returns:
        Any: The parsed JSON response body — a `dict` for every Kalshi
            endpoint response observed in practice, but the underlying JSON
            parser (orjson.loads or the stdlib json.loads) doesn't enforce
            that, so the type is not narrowed to `dict` here.

    Raises:
        ApiException: (or a status-specific subclass) when the HTTP status is
            not 2xx.
        ValueError: (json.JSONDecodeError, or TypeError for a null body) when
            the status IS 2xx but the body is empty or is not JSON. Because the
            status check runs first, this can only mean the request itself
            SUCCEEDED — which matters at any call site where that implies work
            was already done server-side (see trader._execute_transfer).
    """
    # RESTResponse.data may be unread until .read() is called, depending on
    # how the underlying urllib3 response was created
    body = getattr(resp, "data", None)
    if body is None and hasattr(resp, "read"):
        body = resp.read()
    if not 200 <= resp.status < 300:
        raise ApiException.from_response(
            http_resp=resp,
            body=body.decode("utf-8") if isinstance(body, bytes) else body,
            data=None,
        )
    return _json_loads(body)


def _body_text(exc: BaseException) -> str | None:
    """
    Return the exception's .body (the response body of a failed request) as
    text, decoding bytes as UTF-8.

    Args:
        exc (BaseException): The exception a request raised.

    Returns:
        str | None: The body, or None when there is none or it is not UTF-8
            text. Never raises.
    """
    try:
        body = getattr(exc, "body", None)
        if isinstance(body, (bytes, bytearray)):
            body = bytes(body).decode("utf-8")
    except Exception:
        return None
    return body if isinstance(body, str) else None


def api_error_payload(exc: BaseException) -> dict | None:
    """
    Return the error details Kalshi sent back with a rejected request.

    Kalshi's error response looks like
    {"error": {"code": ..., "message": ..., "details": ...}}; this returns the
    inner object. trader._is_fok_kill and _signature_expired check its code,
    and api_error_summary prints it.

    Args:
        exc (BaseException): The exception a request raised.

    Returns:
        dict | None: The error details, or None when the response carries none
            in that form. Never raises.
    """
    body = _body_text(exc)
    if body is None:
        return None
    try:
        # The standard-library parser, so the result is the same with or
        # without the optional orjson installed
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return None
    error = payload.get("error") if isinstance(payload, dict) else None
    return error if isinstance(error, dict) else None


def _one_line(value: Any) -> str:
    """
    Return a value's text on one line of printable characters.

    Line breaks, tabs and other unprintable characters become spaces and
    repeated spaces are merged, so the text is safe in a log line or a
    spreadsheet cell.

    Args:
        value (Any): The value to render.

    Returns:
        str: The value's text on one line, stripped at both ends.
    """
    text = "".join(ch if ch.isprintable() else " " for ch in str(value))
    return " ".join(text.split())


def api_error_summary(exc: BaseException, limit: int = _ERROR_SUMMARY_MAX_CHARS) -> str:
    """
    Describe a failed request in one short line of text.

    For an HTTP error (the exception's .status is set), the line is the status
    and reason, then whichever of Kalshi's error code, message and details it
    sent:
        HTTP 400 Bad Request — missing_parameters: missing parameters (Key: ...)
    If none of those three was sent, the response body itself follows a
    colon, on one line. For any other error, the line is the error's type and
    the first line of its message, e.g. "TimeoutError: read timed out".

    trader.py logs and records failed orders, unwinds, reads and transfers
    this way, and scanner.py failed order-book reads, instead of the
    exception's own text, which runs over several lines and lists every
    response header.
    main.py records the exception that stopped a production run this way
    too, in the result that --result-file writes.

    Args:
        exc (BaseException): The exception to describe.
        limit (int): The most characters to return; a longer description is
            cut and ends in "…".

    Returns:
        str: One line of printable text, at most `limit` characters. Never
            raises.
    """
    try:
        name = _one_line(type(exc).__name__) or "Exception"
    except Exception:
        name = "Exception"
    try:
        status = getattr(exc, "status", None)
        if status is not None:
            reason = getattr(exc, "reason", None)
            text = f"HTTP {_one_line(status)}"
            if reason:
                text += f" {_one_line(reason)}"
            error = api_error_payload(exc)
            parts = [] if error is None else [
                _one_line(error[key]) for key in ("code", "message")
                if error.get(key) not in (None, "")
            ]
            details = None if error is None else error.get("details")
            if parts:
                text += " — " + ": ".join(parts)
            if details not in (None, ""):
                text += f" ({_one_line(details)})"
            if not parts and details in (None, ""):
                # Not Kalshi's error format: show the body itself
                body = _one_line(_body_text(exc) or "")
                if body:
                    text += f": {body}"
        else:
            lines = str(exc).strip().splitlines()
            first = _one_line(lines[0]) if lines else ""
            text = f"{name}: {first}" if first else name
    except Exception:
        # An error whose details cannot be read is named by its type
        text = name
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…" if limit > 0 else ""


def fetch_json_page(fetch_fn: Any, **kwargs) -> Any:  # whatever the 2xx body parses to; _check_and_parse does not narrow (a literal null is None)
    """
    Call a `*_without_preload_content` SDK method and parse the JSON body.

    The raw-response variants bypass the SDK's response models (which 2026-07
    API drift broke — see module Notes) but they ALSO skip the SDK's status
    check and return 4xx/5xx bodies without raising. This helper restores the
    original error behavior by raising ApiException.from_response on non-2xx
    statuses, so api_call_with_retry keeps retrying 429/5xx exactly as it did
    for the modeled calls.

    Args:
        fetch_fn: A bound `*_without_preload_content` method on KalshiClient.
        **kwargs: Query parameters forwarded to the SDK method.

    Returns:
        Any: The parsed JSON body, not type-checked (see the module Notes).
            Every caller is a read-only GET, so a body that makes the caller
            raise has changed nothing on the account.

    Raises:
        ApiException: (or a status-specific subclass) when the HTTP status is
            not 2xx.
        ValueError: (json.JSONDecodeError, or TypeError for a null body) when
            the status IS 2xx but the body is empty or is not JSON. Because the
            status check runs first, this can only mean the request itself
            SUCCEEDED — which matters at any call site where that implies work
            was already done server-side (see trader._execute_transfer).
    """
    resp = fetch_fn(**kwargs)
    # Shared with signed_request_json so the non-2xx → ApiException contract
    # has exactly one definition
    return _check_and_parse(resp)


def signed_request_json(
    client: Any,
    method: str,
    path: str,
    *,
    query: dict | None = None,
    body: dict | None = None,
) -> Any:  # whatever the 2xx body parses to; _check_and_parse does not narrow (a literal null is None)
    """
    Perform a signed request of any HTTP method against an arbitrary API path.

    The pinned SDK has no generated method for the V2 order endpoint
    (/portfolio/events/orders, used by trader._submit_order_v2), the
    intra-exchange collateral transfer endpoint (used by
    trader._execute_transfer) or the archive of the account's older fills
    (/historical/fills, read by scanner.add_archived_fills), and its modeled
    calls deserialize through response models that live API drift keeps
    breaking. (The archive's settled markets and their candles are reached
    through a separate, dedicated helper, historical._signed_raw_get, not this
    function.) This helper signs the
    request the way every SDK call is signed (KalshiAuth:
    RSA-PSS over timestamp + method + path — method-agnostic, query string
    stripped, body NOT part of the signature), executes it with the client's own
    rest client, and applies the shared status-check + JSON-parse contract.

    Contains NO retry logic by design. Order submission calls this directly:
    retrying a rejected fill-or-kill leg could submit it twice at different
    prices and leave an unhedged position, so retries are the caller's decision
    (read-only callers wrap it in api_call_with_retry).

    The request has the client's time limit (config.KALSHI_REQUEST_TIMEOUT_SECONDS:
    10 seconds to connect, 60 for each wait for the reply; auth.build_client).
    A reply that does not come in time raises, and for an order that means
    its outcome is unknown, not that it was refused: Kalshi may have filled it.

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        method (str): HTTP method, e.g. "GET" or "POST". Case-insensitive; it
            is upper-cased before signing so the signature matches the request.
        path (str): FULL API path including the /trade-api/v2 prefix (e.g.
            "/trade-api/v2/portfolio/events/orders"). This is what gets signed,
            matching how the SDK itself signs.
        query (dict | None): Query parameters; None values are omitted. Not
            part of the signature.
        body (dict | None): JSON request body. When not None, a
            Content-Type: application/json header is sent and the SDK's rest
            client json.dumps-serializes the dict.

    Returns:
        Any: The parsed JSON response body — a `dict` for every Kalshi endpoint
            response observed in practice, but not narrowed: _check_and_parse
            returns whatever the JSON parser produced, so a body of `"ok"`,
            `[]`, `123`, `true` or a literal `null` (which parses to None)
            reaches the caller as-is. trader._execute_transfer guards on
            isinstance(..., dict) for exactly that reason — by the time the
            body is read, the 2xx has already moved the money and nothing
            reconciles a transfer after the fact (DR-05). The other
            money-moving caller, trader._submit_order_v2, deliberately stays
            loud: its exception routes trader._execute_one into the
            ambiguous-submission path, where the account position decides.

    Raises:
        ApiException: (or a status-specific subclass) when the HTTP status is
            not 2xx.
        ValueError: (json.JSONDecodeError, or TypeError for a null body) when
            the status IS 2xx but the body is empty or is not JSON. Because the
            status check runs first, this can only mean the request itself
            SUCCEEDED — which matters at any call site where that implies work
            was already done server-side (see trader._execute_transfer).
        Exception: urllib3's error when the connection fails or the reply
            does not come within the time limit (a ReadTimeoutError for a POST
            whose reply stalled; see auth.build_client for which errors come
            wrapped in a MaxRetryError). The request may have reached Kalshi.
    """
    verb = method.upper()
    # configuration.host already includes the /trade-api/v2 prefix, and `path`
    # carries it too (it must, to be signed correctly) — so take only the
    # scheme+netloc from the host to avoid emitting the prefix twice.
    parsed_host = urlparse(client.configuration.host)
    encoded = urlencode({k: v for k, v in (query or {}).items() if v is not None})
    url = f"{parsed_host.scheme}://{parsed_host.netloc}{path}" + (f"?{encoded}" if encoded else "")

    headers = {"accept": "application/json"}
    if body is not None:
        # The SDK's rest client only json.dumps a dict body when the content
        # type is JSON (or absent); set it explicitly so intent is on the wire.
        headers["Content-Type"] = "application/json"
    # Query strings are excluded from the signature by Kalshi's auth scheme, and
    # so is the body — only timestamp + method + path are signed
    headers.update(client.kalshi_auth.create_auth_headers(verb, path))

    resp = client.rest_client.request(verb, url, headers=headers, body=body)
    # Same status-check + parse tail as fetch_json_page (see _check_and_parse)
    return _check_and_parse(resp)


def _signature_expired(exc: BaseException) -> bool:
    """
    Say whether Kalshi refused a request because its signature had expired.

    Every request is signed with the time it is built, and Kalshi refuses one
    whose signed time is too old with an HTTP 401 that names
    config.KALSHI_EXPIRED_SIGNATURE_ERROR_CODE. That can happen whenever a
    request reaches Kalshi long after it was signed, for example when the
    connection library sends a read again, unchanged, after its kept-open
    connection turned out dead while the computer slept; api_call_with_retry
    then tries the read again, signed anew. The error code is read the way
    api_error_summary reads it, through api_error_payload.

    Args:
        exc (BaseException): The exception a request raised.

    Returns:
        bool: True for an HTTP 401 whose error code is the expired-signature
            code; False for anything else, another 401 included. Never raises.
    """
    if _extract_status(exc) != KALSHI_EXPIRED_SIGNATURE_HTTP_STATUS:
        return False
    # The error details Kalshi sent back, read as api_error_summary reads them
    error = api_error_payload(exc)
    return error is not None and error.get("code") == KALSHI_EXPIRED_SIGNATURE_ERROR_CODE


def api_call_with_retry(fn: Callable, *args, **kwargs):
    """
    Call a Kalshi SDK function with exponential backoff on retryable errors.

    Retryable = HTTP 429, 500, 502, 503 or 504 as reported by the exception,
    OR a transient transport-level failure with no status at all (connection
    reset, truncated body, read timeout, TLS error, or, on a Kalshi read, a
    connection that could not be opened: a DNS failure, a refused connection
    or an unreachable network, a connect timeout or a failed TLS handshake —
    see _is_transient_network_error), OR an HTTP 401 that says the request's
    signature had expired (_signature_expired), at most
    config.KALSHI_EXPIRED_SIGNATURE_RETRIES times per call of this function,
    which is one page of a paginated read. Every try calls fn anew, and on a
    Kalshi read fn builds and signs its request each time it is called (the
    SDK's methods, fetch_json_page over them, and historical._signed_raw_get
    all do), so the next try carries a fresh signature. A second expiry in
    the same call is re-raised (most often a wrong clock; a slow try can also
    expire again, since the connection library's re-send and reconnects reuse
    the try's first signature). The one read that is not Kalshi's,
    treasury._get_json, signs nothing, and its DNS failure comes as urllib's
    URLError over a socket.gaierror, which is not retried. Below this
    wrapper, the client's connection library
    reconnects up to 3 times when it could not open the connection (the
    network connection or its TLS handshake), before any byte of the request
    is sent, and sends a GET once more at once, with the same signature, after
    a dropped connection or a read timeout (auth.build_client); every other
    retry of a read is this one's, with its pauses. Any other exception, any
    other 401 included, is re-raised on the first occurrence. On the final
    attempt, even a retryable error is re-raised so callers see a real failure
    rather than an infinite loop.

    Only read-only market-data calls go through this wrapper; order submission
    deliberately does not (retrying a fill-or-kill order could double-fill a
    leg), so retrying transport errors here cannot duplicate a trade.

    Args:
        fn (Callable): The API function to invoke (e.g. client.get_markets).
        *args: Positional arguments forwarded to fn.
        **kwargs: Keyword arguments forwarded to fn.

    Returns:
        Whatever fn returns on success.

    Raises:
        Exception: The original exception if it is not retryable, or if all
            attempts have been exhausted.
    """
    delay = _INITIAL_DELAY
    # Tries made again so far in this call because the signature had expired
    expired_retries = 0
    for attempt in range(_MAX_ATTEMPTS):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            status = _extract_status(exc)
            # A status-less exception may still be a transient connection drop;
            # those carry no HTTP code but are exactly as worth retrying as 503.
            transient = status is None and _is_transient_network_error(exc)
            # An expired signature is fixed by signing anew, which the next try
            # does; a second expiry in the same call is raised (most often a
            # wrong clock)
            expired = (_signature_expired(exc)
                       and expired_retries < KALSHI_EXPIRED_SIGNATURE_RETRIES)
            retryable = status in _RETRYABLE_STATUS or transient or expired
            last_attempt = attempt >= _MAX_ATTEMPTS - 1
            if not retryable or last_attempt:
                raise
            if expired:
                expired_retries += 1
            if transient:
                reason = f"{type(exc).__name__}: {exc}"
            elif expired:
                reason = f"status={status} {KALSHI_EXPIRED_SIGNATURE_ERROR_CODE}"
            else:
                reason = f"status={status}"
            logging.warning(
                "Retryable API error (%s) — sleeping %.0fs (attempt %d/%d)",
                reason, delay, attempt + 1, _MAX_ATTEMPTS - 1,
            )
            time.sleep(delay)
            delay = min(delay * 2, _MAX_DELAY)
