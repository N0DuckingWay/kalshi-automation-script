"""
File: auth.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Logs the bot in to Kalshi. It reads the API key ID from secrets.json and the
    RSA private key from its PEM file, and builds a KalshiClient for either the
    live site or the practice (sandbox) site. Every module that talks to Kalshi
    uses a client made here.

    It also reads the account balance, which doubles as a check that the login
    works. One read gives the cash on each shard (one of the exchange's
    separate sections, each holding its own cash), what Kalshi says the open
    positions are worth, and any entry of the reply's per-shard list whose
    cash could not be counted.

Dependencies:
    Imports file paths, site addresses, DEFAULT_EXCHANGE_INDEX, the two
    connection retry counts (KALSHI_CONNECT_RETRIES, KALSHI_GET_RESENDS) and
    the request time limit (KALSHI_REQUEST_TIMEOUT_SECONDS) from config.py,
    api_call_with_retry, fetch_json_page and TLSHandshakeError from
    _http.py, and from urllib3, the connection library under the Kalshi SDK,
    its retry setting (Retry), its HTTP and HTTPS connection classes (the
    first for its default socket options), its HTTPS pool class and its
    host-name CertificateError.
    Used by main.py (build_client, read_account_balance), historical.py
    (build_client), trader.py (read_shard_balances), backtest.py
    (read_account_balance: a backtest's starting balance when --balance is
    not given), live_portfolio.py (_positions_value_cents, the Live trading
    tab's reading of Kalshi's positions value; read-only) and the human-run
    verification tool (build_client, verify_auth).

Notes:
    - Set the key ID and private key as attributes on the SDK's Configuration,
      never as KalshiClient arguments: the SDK looks for them there.
    - The client's connection library (urllib3) reconnects up to 3 times when
      it could not open the connection, the network connection or its TLS
      handshake (refused, a DNS failure, a connect timeout, a failed, reset or
      stalled handshake), before any byte of a request is sent. It sends a
      GET once more at once, with no pause, if the connection drops or the
      reply times out before its headers arrive (most often a kept-open
      connection Kalshi closes just as the request goes out; one it closed
      earlier is replaced before anything is sent), and never sends an order,
      a sale or a transfer (a POST) again.
      It never retries a TLS error in a reply. Its default would re-send even
      an order after a TLS error while the reply's status line or headers
      were read, so the order could fill twice. Any further retry of a read
      is _http.api_call_with_retry's, which pauses between tries and signs
      each one anew.
    - Every request the client sends has a time limit, config's
      KALSHI_REQUEST_TIMEOUT_SECONDS (10 seconds to connect, 60 for each wait
      for the reply) unless its caller sets its own, so a connection that
      dies without being closed cannot block a run. The SDK's own default is
      to wait forever.
    - Closing a connection resets it (the SO_LINGER socket option, on with 0
      seconds) instead of closing it the usual way, which would keep sending
      whatever of a request is still waiting to go out. So a request the bot
      gave up on is either at Kalshi already, where the position check
      decides what it did, or never arrives.
    - The sandbox needs its own account; the production key is refused there.
    - Read the balance from the raw reply, never the SDK's get_balance(), which
      fails whenever Kalshi leaves out a field it expects.
    - Cash is always returned per shard, with no one-number version, so no
      caller can size on a single shard's cash by mistake.
    - Inside a balance_breakdown entry "balance" is a dollar string, while the
      top-level "balance" and "portfolio_value" are whole cents. Never parse
      them the same way.
    - The positions value is optional: when it cannot be read it is None,
      never an error.
    - A shard entry whose cash cannot be read is left out of the cash and
      named in AccountBalance.cash_left_out. Less cash only makes a purchase
      smaller, but would make a Kelly trim (selling part of a held pair or lone
      leg) sell more, so main.py trims nothing that run.
"""
import json
import logging
import socket
import ssl
import struct
from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal, InvalidOperation

from kalshi_python_sync import KalshiClient
from kalshi_python_sync.configuration import Configuration
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPSConnectionPool
from urllib3.util import Retry
from urllib3.util.ssl_match_hostname import CertificateError

from ._http import TLSHandshakeError, api_call_with_retry, fetch_json_page
from .config import (
    DEFAULT_EXCHANGE_INDEX,
    DEV_PEM_FILE,
    KALSHI_CONNECT_RETRIES,
    KALSHI_GET_RESENDS,
    KALSHI_REQUEST_TIMEOUT_SECONDS,
    PEM_FILE,
    PROD_URL,
    SANDBOX_URL,
    SECRETS_FILE,
)


class _HandshakeCheckedConnection(HTTPSConnection):
    """
    An HTTPS connection whose failed TLS handshake counts as a connection that could not be opened.

    urllib3 files an error in the TLS handshake (a TLS error such as the
    server closing the connection mid-handshake or a failed certificate
    check, a reset, or a stall) with the errors that can come after a request
    was sent, so under build_client's retry setting it would never open a new
    connection for an order after one, though nothing of the order had been
    sent. This connection raises such an error as _http.TLSHandshakeError, a
    NewConnectionError, after which urllib3 opens a new connection for every
    method, as it does after a refused connection.

    That is safe for an order because, in urllib3 2.7.0:
      - HTTPSConnection.connect (connection.py lines 724-850) opens the
        network connection (_new_conn, line 759), a proxy tunnel this client
        never uses (line 776) and the TLS handshake (line 796), and writes no
        byte of a request.
      - HTTPSConnectionPool._validate_conn connects a closed connection
        (connectionpool.py lines 1105-1106), and _make_request calls it (line
        464) before conn.request writes the request (line 493); http.client's
        send also connects before it writes anything.
      - _make_request raises a NewConnectionError on unchanged (lines
        471-488), and urlopen hands it to Retry.increment (line 842).
      - Retry._is_connection_error takes any ConnectTimeoutError, which
        NewConnectionError is, and increment counts it against `connect`
        with no check of the method (util/retry.py lines 389-395, 488-494).
    An error opening the network connection itself (NewConnectionError,
    NameResolutionError, ConnectTimeoutError) is not an OSError and passes
    through unchanged.
    """

    def connect(self) -> None:
        """
        Open the network connection and its TLS handshake, as urllib3 does.

        Raises:
            TLSHandshakeError: The handshake failed (a TLS error, an OSError
                such as a reset or a stall, or a certificate for another host
                name); the connection is closed first.
            NewConnectionError: The network connection could not be opened
                (urllib3's own error, passed on unchanged).
        """
        try:
            super().connect()
        except (ssl.SSLError, OSError, CertificateError) as exc:
            # Drop the half-open socket, so nothing is left to send on
            self.close()
            # A failure to open the connection, which urllib3 reconnects after
            raise TLSHandshakeError(self, f"TLS handshake failed: {exc}") from exc


class _HandshakeCheckedPool(HTTPSConnectionPool):
    """urllib3's HTTPS connection pool, opening _HandshakeCheckedConnection connections."""

    ConnectionCls = _HandshakeCheckedConnection


def _sets_a_time_limit(request_timeout: object) -> bool:
    """
    Say whether the Kalshi SDK turns this _request_timeout into a time limit.

    The SDK's RESTClientObject.request (kalshi_python_sync rest.py lines
    157-168, SDK 3.2.0) turns a positive number into a limit on the whole
    request, and a pair of positive numbers into (seconds to connect, seconds
    for each wait for the reply). For None, 0, False, any other tuple, a list
    or any other type it hands urllib3 no limit, which waits forever. For
    True, a number below 0, or a pair holding 0, a number below 0 or a bool,
    urllib3 refuses the request with ValueError; and a pair holding None
    limits only its other half. None of these is a whole time limit, so each
    gets the default.

    Args:
        request_timeout (object): What a caller passed as _request_timeout.

    Returns:
        bool: True for a positive number of seconds, or a pair of positive
            numbers; False otherwise.
    """
    def seconds(value: object) -> bool:
        """True for a positive number of seconds (a bool is not one)."""
        return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0

    if isinstance(request_timeout, tuple):
        return len(request_timeout) == 2 and all(seconds(v) for v in request_timeout)
    return seconds(request_timeout)


def _limit_request_time(client: KalshiClient) -> None:
    """
    Put a time limit on every request the client sends, unless its caller sets its own.

    Every request to Kalshi goes through the client's rest_client.request:
    the SDK's own methods through ApiClient.call_api (kalshi_python_sync
    api_client.py lines 306-311), and the requests the SDK has no method for
    through _http.signed_request_json and historical._signed_raw_get (the
    /historical archive). The SDK hands urllib3 a time limit only when its
    caller passes one (_request_timeout), and none of this bot's callers but
    the live dashboard does; otherwise it hands every pool_manager.request
    call timeout=None (rest.py line 157 on), which urllib3 reads as "wait
    forever" (connectionpool.py lines 346-356 in urllib3 2.7.0), so a default
    set on the pool would never apply. This puts a request of its own in
    front of the client's one, which fills in the limit and changes no other
    argument. A caller's own limit is kept when the SDK would apply it
    (_sets_a_time_limit); anything else gets KALSHI_REQUEST_TIMEOUT_SECONDS,
    read at each request.

    Args:
        client (KalshiClient): The client build_client has just made.
    """
    rest = client.rest_client
    # The SDK's own request, bound to this client's REST object
    send = rest.request

    def request(method, url, headers=None, body=None, post_params=None, _request_timeout=None):
        """
        Send one request through the SDK, always with a time limit.

        Takes the same arguments as the SDK's RESTClientObject.request, by
        position or by name, and passes every one on unchanged but the limit.

        Returns:
            kalshi_python_sync.rest.RESTResponse: The SDK's reply.
        """
        if not _sets_a_time_limit(_request_timeout):
            _request_timeout = KALSHI_REQUEST_TIMEOUT_SECONDS
        # The SDK's own request does the sending, with every argument as the
        # caller gave it but the limit, so nothing else about a request changes
        return send(
            method, url, headers=headers, body=body, post_params=post_params,
            _request_timeout=_request_timeout,
        )

    rest.request = request


def build_client(mode: str) -> KalshiClient:
    """
    Construct an authenticated KalshiClient for the given operating mode.

    Reads credentials from secrets.json and the RSA PEM file defined in config.py,
    then builds a Configuration object that KalshiClient.__init__ will use to
    create the internal KalshiAuth signer for RSA-based request authentication.

    In dev mode, uses the "dev_api_key" from secrets.json if present, falling
    back to "Kalshi-api-key" otherwise. The sandbox API endpoint is used in dev
    mode; the production endpoint is used in prod mode.

    The client sends an order, a sale or a transfer at most once. Its
    connection library reconnects up to KALSHI_CONNECT_RETRIES (3) times when
    it could not open the connection: the network connection (refused, a DNS
    failure, a connect timeout) or its TLS handshake (a TLS error, a reset or
    a stall, raised as _http.TLSHandshakeError by _HandshakeCheckedConnection),
    before any byte of a request is sent. Once a request has gone out it sends
    a GET once more (KALSHI_GET_RESENDS), at once, if the connection drops or
    the reply times out before its headers arrive, most often on a kept-open
    connection Kalshi closes just as the request goes out (one it closed
    earlier is replaced before anything is sent). It never sends a POST again,
    never retries a TLS error in a reply, and follows no redirect. A request
    that fails raises urllib3's error: most often a MaxRetryError raised from
    the error behind it, but the error itself for a POST whose connection
    dropped or whose reply timed out, and for any failure while a reply's body
    is read (cut short, a TLS error or a timeout there), GET or POST. A
    redirect or a 429 comes back as a reply with its status, which _http's
    status check raises as an ApiException. Read-only callers retry further
    through _http.api_call_with_retry.

    Every request the client sends has a time limit
    (KALSHI_REQUEST_TIMEOUT_SECONDS: 10 seconds to connect, 60 for each wait
    for the reply) unless its caller sets its own (_limit_request_time); a
    reply that does not come in time is a read timeout, as above. Closing a
    connection resets it (SO_LINGER on, with 0 seconds), so nothing of a
    request the bot gave up on is still sent after it closes the connection.

    Args:
        mode (str): Operating mode — "prod" uses the live Kalshi API and the
            "Kalshi-api-key" from secrets.json; "dev" uses the sandbox API and
            the "dev_api_key" (or falls back to "Kalshi-api-key").

    Returns:
        KalshiClient: An authenticated client object ready to call Kalshi API
            raw-response methods such as get_balance_without_preload_content()
            and get_positions_without_preload_content().

    Raises:
        FileNotFoundError: If secrets.json or the PEM file do not exist at the
            paths defined in config.py.
        KeyError: If "Kalshi-api-key" is missing from secrets.json in prod
            mode, or if BOTH "dev_api_key" and "Kalshi-api-key" are missing
            in dev mode (dev_api_key alone is sufficient).
        json.JSONDecodeError: If secrets.json cannot be parsed as JSON.
    """
    raw = SECRETS_FILE.read_text().strip()
    # secrets.json may be missing outer braces — wrap if needed so json.loads
    # always receives a valid JSON object regardless of how the file was saved
    if not raw.startswith("{"):
        raw = "{" + raw + "}"
    secrets  = json.loads(raw)

    if mode == "prod":
        url      = PROD_URL
        key_id   = secrets["Kalshi-api-key"]
        pem_text = PEM_FILE.read_text()
    else:
        url      = SANDBOX_URL
        # Lazy fallback: dev_api_key is optional; only require the prod key
        # when the dev key is absent (a .get() default is evaluated eagerly,
        # so `secrets.get("dev_api_key", secrets["Kalshi-api-key"])` raised
        # KeyError in dev mode even when dev_api_key WAS present)
        if "dev_api_key" in secrets:
            key_id = secrets["dev_api_key"]
        else:
            key_id = secrets["Kalshi-api-key"]
        pem_file = DEV_PEM_FILE if DEV_PEM_FILE.exists() else PEM_FILE
        pem_text = pem_file.read_text()

    cfg = Configuration(host=url)
    # KalshiClient.__init__ detects these attributes via hasattr() and builds
    # KalshiAuth internally — they are NOT standard Configuration constructor params
    cfg.api_key_id      = key_id
    cfg.private_key_pem = pem_text
    # urllib3, the connection library under the SDK, gets a retry setting
    # under which an order, a sale or a transfer reaches Kalshi at most once.
    # Its default would re-send even an order, with the same signature, after
    # a TLS error while the reply's status line or headers were read.
    #   connect: opens a new connection after one that could not be opened
    #     (refused, a DNS failure, a connect timeout, or a failed TLS handshake
    #     through _HandshakeCheckedConnection), which urllib3 raises before any
    #     byte of the request is sent.
    #   read with allowed_methods={"GET"}: the immediate re-send of a GET after
    #     a dropped connection or a read timeout, most often on a kept-open
    #     connection Kalshi closes just as the request goes out; urllib3 raises
    #     such an error at once for any other method.
    # The rest are safety rules, not settings to tune, and tests/test_auth.py
    # pins them: allowed_methods never takes POST; other=0 retries no TLS error
    # in a reply, because urllib3 retries its "other" errors without looking
    # at the method, a POST's included; status=0 and redirect=False never
    # answer a reply by sending again; and total=None keeps a 429 or 503 with
    # a Retry-After header coming back as a reply. Reads are retried with
    # pauses by _http.api_call_with_retry, which signs each try anew.
    cfg.retries = Retry(
        total=None, connect=KALSHI_CONNECT_RETRIES, read=KALSHI_GET_RESENDS,
        other=0, status=0, redirect=False, allowed_methods=frozenset({"GET"}),
    )
    # Closing a connection resets it (SO_LINGER on, with 0 seconds). The usual
    # close keeps sending, for as long as the network takes to come back,
    # whatever of a request is still waiting to go out; a request the bot has
    # given up on (its reply timed out, or its connection failed) could then
    # reach Kalshi after the bot judged it by the position. With the reset it
    # is either at Kalshi already, where the position check sees it, or never
    # arrives. urllib3's own default option is kept: TCP_NODELAY, which sends
    # a small request at once. The SDK hands these options to every
    # connection pool urllib3 makes for this client.
    cfg.socket_options = [
        *HTTPConnection.default_socket_options,
        (socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)),
    ]

    client = KalshiClient(configuration=cfg)
    # Every HTTPS connection the client opens reports a failed TLS handshake
    # as a connection that could not be opened (_HandshakeCheckedConnection).
    # urllib3's PoolManager looks its pool class up in its own attribute each
    # time it makes a pool (poolmanager.py lines 227 and 259 in urllib3
    # 2.7.0); a new table replaces it, leaving urllib3's shared one untouched,
    # and clear() drops any pool made before the change.
    pool_manager = client.rest_client.pool_manager
    pool_manager.pool_classes_by_scheme = {
        **pool_manager.pool_classes_by_scheme, "https": _HandshakeCheckedPool,
    }
    pool_manager.clear()
    # Every request waits at most KALSHI_REQUEST_TIMEOUT_SECONDS (to connect,
    # for the reply) unless its caller sets its own limit
    _limit_request_time(client)
    logging.info("KalshiClient built for mode=%s  url=%s", mode, url)
    return client


def _dollar_str_to_cents(value) -> int | None:
    """
    Convert a fixed-point dollar string (e.g. "1.1407") to whole cents, floored.

    Floors rather than rounds: the bot must never be told it holds sub-cent
    money it cannot actually spend, because Kelly sizing would then overshoot
    the real balance by a cent. Parsing goes through Decimal rather than float
    — binary float parsing would reintroduce exactly the truncation noise the
    *_dollars string fields exist to avoid.

    Args:
        value: The raw field value from the API body. Normally a fixed-point
            string; a float or int is accepted and converted via its str form.
            None or an unparseable value yields None.

    Returns:
        int | None: The value in whole cents (floored toward negative
            infinity), or None if value is missing or unparseable.
    """
    if value is None:
        return None
    try:
        # Decimal(str(...)) keeps the exact decimal digits the API sent; the
        # ROUND_FLOOR quantize is the "never overstate spendable funds" rule.
        return int((Decimal(str(value)) * 100).to_integral_value(rounding=ROUND_FLOOR))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _balance_cents_by_shard(data: dict, *, left_out: list | None = None) -> dict[int, int]:
    """
    Read the spendable cash, in cents, on each shard from a raw /portfolio/balance reply.

    Every shard is returned, since the collateral transfers and the shard
    coverage check need them all. Tiers 2 and 3 apply only when the
    breakdown is missing or none of its entries can be read:

      1. Each readable balance_breakdown entry, keyed by its own
         exchange_index. An entry's "balance" is a DOLLAR string.
      2. Top-level balance_dollars (the total across shards), filed under
         DEFAULT_EXCHANGE_INDEX.
      3. Top-level integer balance, already in CENTS (the sandbox shape),
         filed under DEFAULT_EXCHANGE_INDEX; never run through the dollar
         converter.

    Args:
        data (dict): Parsed JSON body of GET /portfolio/balance.
        left_out (list | None): Keyword-only. If given, gets one short text per
            breakdown entry whose cash is not returned (no readable shard or
            balance, or the earlier of two entries for one shard). Nothing is
            added for tiers 2 and 3, which count every shard.

    Returns:
        dict[int, int]: Cash in whole cents by exchange_index. Callers sum it:
            sizing is across all shards.

    Raises:
        ValueError: If no balance field parses. A deliberate loud failure:
            sizing real trades on an unknown balance is worse than stopping.
    """
    breakdown = data.get("balance_breakdown") or []
    by_shard: dict[int, int] = {}
    # Entries whose cash the loop below does not count, for left_out
    dropped: list[str] = []
    for position, entry in enumerate(breakdown):
        try:
            # A non-dict entry raises AttributeError on .get and a missing /
            # non-numeric exchange_index raises TypeError/ValueError — a
            # malformed entry must never abort the scan of the good ones.
            idx = int(entry.get("exchange_index"))
        except (TypeError, ValueError, AttributeError):
            dropped.append(f"entry {position} " + ("names no readable exchange_index"
                                                   if isinstance(entry, dict)
                                                   else "is not an object"))
            continue
        # Inside a breakdown entry "balance" is a DOLLAR STRING (unlike the
        # top-level "balance", which is integer cents) — hence the dollar
        # converter here. balance_dollars is accepted first in case the
        # field is ever added to the entries.
        # PRESENCE, not truthiness: a numeric 0 or "" in balance_dollars is a
        # real answer, and `or` would discard it and read the stale legacy
        # field instead — reporting a genuinely-empty shard as funded. That is
        # the one OVER-statement this function can produce, in a module whose
        # flooring and drop-with-a-warning rules both exist to guarantee the
        # opposite (TS-16). An unparseable "" now correctly reaches the WARNING
        # branch below instead of silently reading another field.
        raw = entry["balance_dollars"] if "balance_dollars" in entry else entry.get("balance")
        cents = _dollar_str_to_cents(raw)
        if cents is not None:
            if idx in by_shard:
                # A repeated index means the payload shape changed (a
                # per-subaccount split, say): keep the last entry, say so, and
                # leave the earlier entry's cash uncounted.
                logging.warning(
                    "balance_breakdown lists exchange_index %d more than once — "
                    "keeping the last entry; earlier entry discarded", idx,
                )
                dropped.append(f"shard {idx}: an earlier entry, replaced by a later one")
            by_shard[idx] = cents
        else:
            # A readable shard with an unreadable balance: its real cash drops
            # out of sizing, the coverage check and the transfers, so warn, and
            # name it in left_out (main.py then trims nothing this run)
            logging.warning(
                "balance_breakdown entry for shard %d carried no parseable "
                "balance (keys=%s) — that shard's funds are NOT counted",
                idx, sorted(entry),
            )
            dropped.append(f"shard {idx}: no readable balance")
    if by_shard:
        if left_out is not None:
            # Only here: the top-level totals the tiers below fall back to count every shard
            left_out.extend(dropped)
        return by_shard
    if breakdown:
        # Breakdown present but nothing in it parsed: fall through to the
        # aggregate rather than reading $0 (which would falsely trip the
        # MIN_BALANCE_CENTS abort), but say so.
        logging.warning("balance_breakdown had no parseable entries; "
                        "falling back to aggregate balance")
    cents = _dollar_str_to_cents(data.get("balance_dollars"))
    if cents is not None:
        return {DEFAULT_EXCHANGE_INDEX: cents}
    legacy = data.get("balance")
    if isinstance(legacy, int):
        # Top-level legacy field is ALREADY cents — no dollar conversion.
        return {DEFAULT_EXCHANGE_INDEX: legacy}
    raise ValueError(f"Unparseable balance payload: keys={sorted(data)}")


# The largest positions value accepted: 2**53 cents (about $90 trillion). A float
# holds every whole number up to it exactly; anything larger means the field is
# not what this module expects. The second line is the same limit in dollars.
_MAX_POSITIONS_VALUE_CENTS = 2 ** 53
_MAX_POSITIONS_VALUE_DOLLARS = Decimal(_MAX_POSITIONS_VALUE_CENTS) / 100


@dataclass(frozen=True)
class AccountBalance:
    """
    One reading of the account balance: the cash on each shard and what Kalshi
    says the open positions are worth.

    Its fields cannot be replaced, but callers must not edit the cash dict.

    Attributes:
        shard_cash_cents (dict[int, int]): Cash in whole cents, keyed by shard number.
        positions_value_cents (int | None): The open positions' worth in whole cents; None if unreadable.
        cash_left_out (tuple[str, ...]): One short text per balance_breakdown entry
            whose cash is missing from shard_cash_cents (e.g. "shard 0: no
            readable balance"); () when every entry was counted.
    """
    shard_cash_cents: dict[int, int]
    positions_value_cents: int | None
    cash_left_out: tuple[str, ...] = ()

    @property
    def cash_complete(self) -> bool:
        """
        Whether the cash counts every shard entry of the reply.

        Returns:
            bool: False when cash_left_out names an entry, else True.
        """
        return not self.cash_left_out


def _positions_value_cents(data: dict) -> int | None:
    """
    Read what Kalshi says the open positions are worth from a balance reply, in whole cents.

    Uses portfolio_value_dollars (a dollar string, rounded down to the cent) when
    the reply has that key, otherwise portfolio_value (whole cents). The value
    never includes cash. Never raises: a missing, unreadable, negative or
    impossibly large value gives None.

    Args:
        data (dict): The parsed reply from GET /portfolio/balance.

    Returns:
        int | None: The value in whole cents, or None if the reply has no usable value.
    """
    if "portfolio_value_dollars" in data:
        raw = data["portfolio_value_dollars"]
        # Accept only a string or a plain number (True/False count as numbers
        # in Python, so they are refused by name)
        if isinstance(raw, bool) or not isinstance(raw, (str, int, float)):
            return None
        try:
            amount = Decimal(str(raw))
        except (InvalidOperation, ValueError):
            return None
        # Check the range before converting, so a huge number is never turned into cents
        if not amount.is_finite() or not 0 <= amount <= _MAX_POSITIONS_VALUE_DOLLARS:
            return None
        cents = _dollar_str_to_cents(raw)
    else:
        raw = data.get("portfolio_value")
        # Only a real whole number counts; True would otherwise read as one cent
        cents = raw if isinstance(raw, int) and not isinstance(raw, bool) else None
    if cents is None or not 0 <= cents <= _MAX_POSITIONS_VALUE_CENTS:
        return None
    return cents


def read_account_balance(client: KalshiClient) -> AccountBalance:
    """
    Read the account balance: the cash on each shard and what Kalshi says the
    open positions are worth.

    Makes one GET /portfolio/balance, retried on temporary errors, and logs one
    "Auth OK" line with each shard's cash. Bad credentials raise, so this read
    is also the check that the login works.

    Args:
        client (KalshiClient): A client made by build_client().

    Returns:
        AccountBalance: Each shard's cash, the positions' value (None if
            unreadable) and the shard entries left out of that cash.

    Raises:
        ApiException: If Kalshi answers with an error status, e.g. 401 for bad credentials.
        ValueError: If the reply has no readable cash balance.
        Exception: Any other request error, such as a network failure that outlasts the retries.
    """
    # One retried read of the raw reply; an error status raises ApiException
    data = api_call_with_retry(fetch_json_page, client.get_balance_without_preload_content)
    # The cash per shard (ValueError if the reply has none); entries it leaves
    # out are named in left_out
    left_out: list = []
    shard_balances = _balance_cents_by_shard(data, left_out=left_out)
    logging.info(
        "Auth OK — balance by shard: %s (total $%.2f)",
        shard_balances,
        sum(shard_balances.values()) / 100,
    )
    return AccountBalance(shard_balances, _positions_value_cents(data),
                          cash_left_out=tuple(left_out))


def verify_auth(client: KalshiClient) -> dict[int, int]:
    """
    Check that the client's credentials work and return the cash on each shard.

    Makes the same single read as read_account_balance() and keeps only the cash.

    Args:
        client (KalshiClient): A client made by build_client().

    Returns:
        dict[int, int]: Cash in whole cents by shard, e.g. {0: 100000} is $1,000.00 on shard 0.

    Raises:
        ApiException: If Kalshi answers with an error status, e.g. 401 for bad credentials.
        ValueError: If the reply has no readable cash balance.
        Exception: Any other request error, such as a network failure that outlasts the retries.
    """
    # Same read as read_account_balance, keeping only the cash
    return read_account_balance(client).shard_cash_cents


def read_shard_balances(client: KalshiClient) -> dict[int, int]:
    """
    Single-shot per-shard balance read: one call with no retry backoff, and no
    logging of its own (the shared _balance_cents_by_shard parse it calls may
    still emit a WARNING on a malformed or unparseable balance_breakdown).
    The client's connection library may send the call once more at once, with
    no pause, if the connection drops or the reply times out (build_client),
    but not after a TLS error in the reply, which fails the read at once.

    The bounded-poll variant of verify_auth(): trader._await_transfer_settlement
    re-reads the balance every TRANSFER_POLL_INTERVAL_SECONDS against a
    monotonic deadline, and that deadline is only checked BETWEEN reads — so
    the read itself must return (or fail) quickly. verify_auth's
    api_call_with_retry wrapper can hold a single call for ~60s of exponential
    backoff during an outage, silently tripling the "bounded" wait; here a
    transient failure just raises and costs the caller one poll interval.

    Same parse, same shard-aware dict as verify_auth — "landed" is judged
    against exactly the numbers sizing was based on.

    Args:
        client (KalshiClient): An authenticated client produced by build_client().

    Returns:
        dict[int, int]: Spendable balance in whole cents, keyed by exchange_index.

    Raises:
        ApiException: On a non-2xx status.
        ValueError: If the response body carries no parseable balance field.
        Exception: Any other exception raised by the underlying HTTP client
            (e.g. a network error) — this function adds no retry of its own
            (the connection library may re-send it once at once), so a
            failure surfaces with no pause. The
            caller (trader._await_transfer_settlement) catches bare
            Exception here and treats it as "nothing observed", never as
            success.
    """
    return _balance_cents_by_shard(fetch_json_page(client.get_balance_without_preload_content))
