"""
File: trader.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Turns TradeSpec objects (from strategy.py) into Kalshi orders and sends
    them. Each pair is two orders ("legs") sent one after the other: the NO
    leg first, then the YES leg only if the NO leg filled. Which market gets
    which side comes only from _ordered_legs() (through scanner.leg_sides /
    scanner.leg_prices, which accept time-series pairs only): the NO leg is
    market_b, the later deadline (by close_time, or by stated deadline for a
    same-event ladder, DR-73). Never hardcode spec.pair.market_a as the NO
    leg. A spec of any other pair type raises ValueError in _ordered_legs
    before anything is read or sent; select_portfolio refuses such a spec
    first, so only a bug can hand one here.

    Both buy legs carry a price limit, so an order against a book that moved
    since the pre-execution check is killed instead of filling at a loss. If
    the YES leg does not fill, the NO leg is undone at once (the "rollback"
    or "unwind") by a YES bid at the top of the market's price grid, which
    buys back from every seller whatever the price: V2 has no market order
    type, and the bid is a ceiling, not the price paid, since the exchange
    fills it against the cheapest asks first. The sizer and the last price
    check before the orders hold every trade to as many contract pairs as the
    later market's sellers could buy back within
    config.ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT (scanner.unwind_reach), so on
    a book that holds still between the two legs the unwind closes the whole
    NO leg within that loss. The unwind's count is always this pair's NO
    count, and it is sent only once this pair's NO order is known to have
    filled, so on a market the account already held it closes only this
    pair's contracts (Kalshi nets every trade on a market into one position).
    When its reply shows it closed only part of them, or none, as a whole
    number of contracts, the bot waits
    config.UNWIND_REMAINDER_PAUSE_SECONDS and sends exactly one more unwind
    for exactly the rest; never a third, and never a second after a reply
    that does not say what was closed. Anything still open after that is
    reported as "rollback_failed", naming how many are still open when the
    replies say. Pairs run in parallel threads
    (ThreadPoolExecutor) — except that until this process has confirmed or
    disproven the NO-leg side mapping they run one at a time (see
    execute_trades) — and every order and collateral-transfer POST first
    waits its turn on _ORDER_WRITE_PACER, a shared rate limiter
    (config.ORDER_WRITES_PER_SECOND, bursts of config.ORDER_WRITE_BURST), so
    the account stays under Kalshi's write limit.

    Every order goes to Kalshi's V2 create-order endpoint, POST
    config.V2_ORDER_PATH (/portfolio/events/orders), the bot's only order
    path; main.py and the human-run order-path probe refuse to start on any
    other config.ORDER_API_VERSION (config.order_api_version_error). Each
    order is a JSON body with a bid or ask side on the market's YES book, a
    dollar-string limit price, a count, the self_trade_prevention_type the
    endpoint requires, and the exchange_index (shard) of that leg's own
    market. The buy legs are fill_or_kill (the whole count fills at once or
    nothing does), and their limit price is their price protection: the
    scanned price rounded up onto the market's tick grid plus
    config.BUY_SLIPPAGE_TICKS ticks (_v2_limit_price). The unwind is
    reduce_only and immediate_or_cancel (it fills what it can at once and
    cancels the rest), the only time-in-force the endpoint accepts with
    reduce_only. Kalshi answers a fill_or_kill order it could not fill with
    an HTTP 409 error, which _submit_order_v2 returns as "canceled"
    (_is_fok_kill).

    A pair can add to a pair the account already holds (scanner.pair_held: the
    same two tickers, the same side on each). Just before its NO leg is sent,
    the trader checks that each leg buys the side held on its market and that
    both positions still read exactly the held count; otherwise it sends
    nothing (_add_on_mismatch). A position that could not be read stops any
    pair, an add-on included, just before that check. Every alert that has the
    position read before the pair — the ORPHANED POSITION and "could NOT be
    attributed" CRITICALs, both disproof CRITICALs and their list of earlier
    unchecked pairs — names what the account held there when that was not
    zero, in plain words ("30 NO contracts", _held_words), and says to put the
    position back to it rather than close it out (_pre_pair_note,
    _restore_remedy): closing it out would close the older contracts too. The
    worker-crash CRITICAL in execute_trades has no such reading; for an add-on
    it names the held pair's count instead.

    An exception from a submission does not prove the order failed (a
    timeout can arrive after the fill), so the outcome is then judged from
    the account's position: by how it CHANGED, never by what it holds. Both
    tickers' positions are read before either order is sent and compared
    with a reading taken after the exception, so an unrelated holding on the
    same ticker is never mistaken for this order. A pair whose starting
    position on either market could not be read (or did not read as a
    finite number) sends nothing.

    The write pacer adds no wait before the YES leg: a pair's NO leg waits for
    two free tokens and holds the second, so the YES leg is sent at once. An
    unwind takes the pacer's hedge lane, ahead of every waiting NO leg, and
    waits at most 1/rate seconds for each unwind in that lane, its own
    included (_PairWrites).

    pre_execution_check() re-fetches order books for each spec in the portfolio
    concurrently and drops any whose prices have moved since the scan, reducing
    the chance of submitting orders against a stale price.

    ensure_shard_collateral() moves cash between shards before trading:
    sizing counts every shard's cash, but each order is paid from its own
    market's shard. It totals what each shard needs, plans transfers from
    shards with spare cash, sends each transfer once to config.TRANSFER_PATH,
    and waits until the money has arrived; trades on a shard it could not
    fund are dropped. main._run_prod calls it right after pre_execution_check.

    sell_positions() sends what seller.plan_sales and seller.plan_trims
    planned, before main._run_prod buys anything: one reduce_only,
    immediate_or_cancel order per held market (see CLAUDE.md, live
    selling). A Kelly trim may sell only part of what a market holds; its
    legs then carry the holding apart from the count to sell (_plan_holding).

    Each pair's TradeResult and each sale's SaleResult records whether it
    sent an order (sent), read when it ends off its places on the write
    pacer (_PairWrites, _SaleWrites).

Dependencies:
    Imports from config.py (the order, transfer and write-pacing settings,
    LiveSettings, live_settings, leg_cash_cents, which rounds a leg's cost up
    to the cent, and count_text, which writes a contract count exactly in an
    alert or a marker); scanner.py (each leg's side and price, pair_held,
    which says which held pair, if any, a pair adds to, pair_full_name, which
    names a dropped pair by its title and its two contracts, the price-grid
    math, validate_pair_price); _http.py (signed requests, retried position reads
    and readers for error replies); auth.py (read_shard_balances);
    reporter.py (TradeResult); strategy.py (TradeSpec); and ApiException from
    the kalshi_python_sync SDK. scanner's ceil_to_tick, v2_limit_price and
    v2_top_of_grid_price are re-exported here as _ceil_to_tick,
    _v2_limit_price and _v2_top_of_grid_price (the unwind's price). Called by main.py
    after select_portfolio() picks the trades.
    Selling also uses config.SALE_HEDGE_SLIPPAGE_TICKS, scanner.walk_bids and
    reporter.SaleResult, and reads seller.py's plans by field (never importing seller).

Notes:
    Never retry an order or a collateral transfer: a resent order can fill
    twice or at a worse price, and a resent transfer moves the money twice.
    _submit_order_v2, _submit_sale_v2 and _execute_transfer call signed_request_json directly
    and must never be wrapped in api_call_with_retry. Each POST first takes
    one place on _ORDER_WRITE_PACER (a YES leg uses the place its NO leg held
    for it); that only delays the request, which is still sent once. An HTTP
    429 raises like any other error reply. The one stated exception is the
    unwind's follow-up (_rollback_no_leg): a new order for the contracts the
    first unwind's reply says are still open, never a resend of the first,
    sized only from that reply and sent at most once per pair. Nor loosen
    auth.build_client's urllib3 retry setting or its TLS-handshake wrapper,
    under which the connection library never sends a POST again
    (tests/test_auth.py::TestClientSendsEachRequestOnce pins both).

    Position reads (_position_count) ARE retried, since a read cannot trade;
    do not make reads and submissions alike in either direction. Two checks
    read single-shot on purpose (_position_count_once), because they run
    while a NO position may be open and unhedged and must not wait through
    retry backoff: _confirm_v2_no_mapping's check and _execute_one's NO-leg
    re-reads. Both readers parse through _read_position.

    A position delta of ZERO across an ambiguous submission is not a confirmed
    non-fill on its own: a transport error can be raised after the exchange
    filled the order, and the ledger is read-after-write lagged. Every such
    branch reads the position again after each pause of
    config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS (1, 2 and 4 s), stopping at
    the first reading that moved, and judges the last reading
    (_reread_position, with the stopping rule _position_unsettled), so the
    bot does not unwind a live hedge (DR-63) or walk away from an unhedged
    fill reporting a clean non-fill (DR-64). When the last re-read failed or
    is not a finite number but an earlier re-read was one, _execute_one's
    two unclear-leg checks (NO and YES) judge that earlier re-read instead
    (_unclear_leg_reading), and only when it read unchanged. So they call a
    leg unfilled only on an unchanged reading taken at least one pause (1 s)
    after the order, the evidence a single re-read after 1 s acted on. They
    can act where that one re-read could not, when the 1 s reading was not a
    finite number and a later one read unchanged, and a move the order
    cannot explain, seen only on a later re-read, goes to manual review. The
    V2 NO-mapping check (_confirm_v2_no_mapping) waits the same way and
    judges its last reading only. A reading that is not a finite number (the
    positions listing sent "nan" or an infinity) gives an unknown change
    (_fill_delta returns None for it, never a number): it is read again like
    an unchanged one, and when no reading after a pause was a finite number
    the outcome is unknown, so it never leads to an unwind or a mapping
    disproof.

    Money units: contract prices are DOLLARS (float, or Decimal in the
    order-price math), balances and order costs are integer CENTS, and the
    transfer endpoint's `amount` is CENTICENTS (1/100 of a cent). Convert to
    centicents only through _cents_to_centicents, never inline.

    The V2 NO-leg mapping (an `ask` on the YES book opening a NO position) is
    doc-derived and cannot be proven offline, so the FIRST V2 NO-leg fill of
    each process is checked against the account's signed position DELTA across
    that fill (_confirm_v2_no_mapping): any movement other than -no_leg.count
    disproves the mapping and stops the pair at "manual_review" with the YES
    leg unsubmitted and the NO leg deliberately left in place. It is a delta,
    never an absolute sign — an unrelated holding in the same ticker would
    otherwise both fake a disproof and mask a real one. A process-lifetime
    latch (_V2_NO_MAPPING_CONFIRMED) keeps the cost at one extra positions
    read per run; the latch is shared across pairs, because it verifies the
    exchange's side mapping, not any particular market. A disproof sets a
    second process-lifetime latch (_V2_NO_MAPPING_DISPROVEN), and every later
    pair of the run is then stopped before anything is read or sent (status
    "failed"). Until one of the two latches is set, execute_trades runs pairs
    one at a time (for at most config.V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS),
    so a disproof costs one wrong-side position rather than one per pair
    already in flight.

    Every order body carries its own leg's market's exchange_index, never the
    -1 "auto-route" value, so each order goes to its own market's shard.

    Position reads use the SDK's raw-response method and parse the JSON
    themselves (_read_position), because the SDK's position model cannot read
    live replies. The SDK has no method for the V2 order route, so the
    _build_*_order_v2 functions build the JSON body and _submit_order_v2 sends
    it through _http.signed_request_json (_submit_sale_v2 sends a sale's).

    All V2 price math is done in Decimal, never float: the endpoint takes
    dollar-string prices, and binary float noise would produce a string the
    exchange rejects as off-grid.
"""
import logging
import math
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import wait as wait_for_futures
from dataclasses import dataclass
from decimal import Decimal, Inexact, localcontext
from json import JSONDecodeError
from typing import Any

from kalshi_python_sync.exceptions import ApiException

from ._http import (
    api_call_with_retry,
    api_error_payload,
    api_error_summary,
    fetch_json_page,
    signed_request_json,
)
from .auth import read_shard_balances
from .config import (
    ORDER_REPLY_REPR_MAX_CHARS,
    ORDER_WRITE_BURST,
    ORDER_WRITES_PER_SECOND,
    PRICE_EPSILON,
    SALE_HEDGE_SLIPPAGE_TICKS,
    TRADER_MAX_WORKERS,
    TRANSFER_PATH,
    TRANSFER_POLL_INTERVAL_SECONDS,
    TRANSFER_SETTLE_TIMEOUT_SECONDS,
    UNWIND_REMAINDER_PAUSE_SECONDS,
    V2_FOK_KILL_ERROR_CODE,
    V2_FOK_KILL_HTTP_STATUS,
    V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS,
    V2_MAPPING_VERDICT_POLL_SECONDS,
    V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS,
    V2_ORDER_PATH,
    V2_SELF_TRADE_PREVENTION_TYPE,
    LiveSettings,
    count_text,
    leg_cash_cents,
    live_settings,
)
from .reporter import SaleResult, TradeResult
from .scanner import (
    _SCANNED_PRICE_QUANTUM,
    ceil_to_tick,
    floor_to_tick,
    leg_prices,
    leg_sides,
    pair_full_name,
    pair_held,
    tick_size_for_price,
    v2_bottom_of_grid_price,
    v2_limit_price,
    v2_top_of_grid_price,
    validate_pair_price,
    walk_bids,
)
from .strategy import TradeSpec

# The V2 buy-cap arithmetic LIVES IN scanner.py and is only re-exported here.
# It moved there so strategy.py could size against the very cap this module
# submits, without importing trader (a real cycle — trader imports both
# scanner and strategy). Duplicating the formula was not an option: TS-08 is
# "the size and the cap disagree", and a second copy guarantees a second
# disagreement. Kept under the historical private names because every call
# site, docstring and test in this module already refers to them that way.
_ceil_to_tick = ceil_to_tick
_v2_limit_price = v2_limit_price

# Tolerance for comparing position deltas against whole-contract expectations.
# Contract counts are always whole numbers on the wire, but the API now sends
# them as the `position_fp` STRING, which _position_count parses with float() —
# so an exact `delta == -no_leg.count` comparison would be at the mercy of decimal
# round-tripping. Any real mismatch is at least one whole contract, many orders
# of magnitude above this epsilon.
_DELTA_EPS = 1e-6

# Side each order leg takes on Kalshi's SINGLE YES order book, where every
# order is quoted in YES terms:
#   buying YES        = bidding for YES at the YES price;
#   buying NO         = ASKING (selling YES you do not hold) at 1 - the NO
#                       price — a short YES position IS a long NO position;
#   closing a held NO = buying that YES short back, i.e. a reduce-only BID.
#   closing a held YES = selling it, i.e. a reduce-only ASK.
# Kept as one table so the mapping is a SINGLE point of correction: if the
# exchange is found to read an order the other way round, only these values
# change — no builder logic moves.
_V2_LEG_SIDE: dict[str, str] = {
    "buy_yes":   "bid",  # buy YES n @ p   -> bid at capped p
    "buy_no":    "ask",  # buy NO n @ p    -> ask at 1 - capped p
    "close_no":  "bid",  # close held NO   -> reduce-only YES bid (unwind or sale)
    "close_yes": "ask",  # sell held YES   -> reduce-only ask on the YES book
}


@dataclass(frozen=True)
class _Leg:
    """
    One submission leg of a pair: which market, which side, at what price.

    Built by _ordered_legs(), the single place a pair type is translated
    into sides and prices (the V2 probe also builds one for each of its test
    orders). The three order builders a pair uses (the NO buy, the YES buy
    and the unwind) and the execution state machine below take a _Leg rather
    than a TradeSpec, so none of them can hardcode "market_a is the NO leg",
    which is false for a time_series pair (its NO leg is market_b).

    Attributes:
        market (Any): The market this leg trades — supplies the ticker, the
            tick grid (price_level_structure / price_ranges) and the
            exchange_index the order routes to.
        side (str): "no" or "yes" — the side BOUGHT on this market.
        price_dollars (float): The scanned, depth-weighted per-contract price
            of that side, in dollars (0, 1). The buy leg's limit price is
            built from it (_v2_limit_price), and a dry run logs it. The
            unwind is never priced from it: it bids at the top of the
            market's grid (_v2_top_of_grid_price), and the loss cap was
            applied when the trade was sized (scanner.unwind_reach).
        count (int): Whole contracts on this leg — spec.x for the market_a
            leg, spec.y for the market_b leg (counts follow the MARKET).
        label (str): Human-readable "<SIDE> on <title or ticker>" for logs.
    """
    market: Any
    side: str
    price_dollars: float
    count: int
    label: str


def _ordered_legs(spec: TradeSpec) -> tuple[_Leg, _Leg]:
    """
    Resolve a spec's two legs into SUBMISSION order: (no_leg, yes_leg).

    The NO leg is always submitted first and is the leg the rollback unwinds;
    the YES leg follows only once the NO leg has filled. Which market carries
    which side comes from scanner.leg_sides and the matching prices from
    scanner.leg_prices, so this function — never a builder — is the only
    source of truth for the side/market assignment. Both helpers accept only
    a time_series pair and give its legs, so the legs are NO on market_b
    (spec.y @ pair.nB), sent first, then YES on market_a (spec.x @ pair.pA).

    Counts follow the MARKET, not the side: spec.x is always market_a's
    contract count and spec.y market_b's (strategy.TradeSpec's invariant), so
    the market_a leg carries x and the market_b leg carries y whichever side
    each buys.

    Args:
        spec (TradeSpec): The trade specification. Reads spec.pair (pair_type,
            market_a, market_b and the quoted prices leg_prices selects from),
            spec.x and spec.y.

    Returns:
        tuple[_Leg, _Leg]: (no_leg, yes_leg). The two legs sit on different
            markets and buy opposite sides by construction — leg_sides returns
            exactly one "no" and one "yes".

    Raises:
        ValueError: For a spec whose pair type is not "time_series"
            (scanner.leg_sides), before any leg is built. select_portfolio
            refuses such a spec first. Should one get here, the live path
            stops before any position read or order and execute_trades
            records the pair as manual_review; a dry run raises out of
            execute_trades.
    """
    # Cross-module: which market buys which side, the time-series legs (YES on
    # market_a, NO on market_b); any other pair type raises here
    side_a, side_b = leg_sides(spec.pair.pair_type)
    # Cross-module: the per-contract prices of exactly those sides, in the
    # same (market_a, market_b) order
    price_a, price_b = leg_prices(spec.pair)
    market_a, market_b = spec.pair.market_a, spec.pair.market_b
    leg_a = _Leg(
        market=market_a, side=side_a, price_dollars=price_a, count=spec.x,
        label=f"{side_a.upper()} on {market_a.title or market_a.ticker}",
    )
    leg_b = _Leg(
        market=market_b, side=side_b, price_dollars=price_b, count=spec.y,
        label=f"{side_b.upper()} on {market_b.title or market_b.ticker}",
    )
    # NO leg first — the unwind side — whichever market it happens to be on
    return (leg_a, leg_b) if leg_a.side == "no" else (leg_b, leg_a)


# Number of decimal places in a V2 dollar-string price. Four places exactly
# represents every grid point of every known regime ($0.01 / $0.001 / $0.0001),
# so quantizing here can never move a price off-grid.
_V2_PRICE_QUANTUM = Decimal("0.0001")

# Process-lifetime latch for the V2 NO-leg mapping backstop in _execute_one().
# False until a V2 NO buy has been observed to move the account position by
# exactly -count (i.e. an `ask` really did open a NO position, as _V2_LEG_SIDE
# hypothesises). One confirmation proves the mapping for every later trade
# this run — so once confirmed the check is skipped and the backstop costs
# one extra positions read per PROCESS, not one per trade. Shared across
# pairs on purpose: it verifies the exchange's side mapping, not any market,
# so one pair's NO fill proves it for every later pair's NO leg, whichever
# market that leg is on. Deliberately not persisted anywhere: a fresh process
# re-verifies, which is cheap and keeps the check honest across restarts and
# API changes.
_V2_NO_MAPPING_CONFIRMED = False

# Process-lifetime latch set when the V2 NO-leg mapping is DISPROVEN, by the
# mapping check or by an ambiguous NO leg whose position moved in a way a NO
# buy cannot explain. From then on no pair in this process sends anything:
# _execute_one stops each later pair before it reads a position or builds an
# order (status "failed", nothing submitted), and a pair whose NO leg filled
# before the stop reached it stops at manual_review before its YES leg. The
# CRITICAL logged at the disproof tells the operator to stop trading and undo
# the position by hand (flatten it, or bring it back to what the account held
# there before the pair — _restore_remedy), so the bot must not keep opening
# positions on the same mapping for the rest of the run. Only a new process
# clears it; like the confirmation latch it is never persisted, so the
# next scheduled run (config.SCHEDULER_RUN_TIMES) starts clear.
# Each run the defaults server's Confirm and trade starts is a new process too,
# so both disproof CRITICALs (the mapping check's and the ambiguous NO leg's)
# name every way a real-money run starts: the scheduler daemon, main.py by
# hand, and that server's button.
_V2_NO_MAPPING_DISPROVEN = False

# NO-leg tickers of pairs that went ahead in this process although the mapping
# check could not read the account, or never read it as a finite number, after
# their NO leg filled (the check's "unknown" outcome). Such a pair sends its
# YES leg as usual, so if a later pair then disproves the mapping, these
# positions rest on the same wrong mapping while the pairs report "executed".
# The disproof's CRITICAL names them so a human checks them too. Appended to
# from worker threads (a list append is atomic under the GIL) and cleared only
# with the process.
_V2_UNCHECKED_NO_LEGS: list[str] = []

# Beside _V2_UNCHECKED_NO_LEGS: for each of those tickers whose position read
# before its pair was a number other than zero (an earlier trade's contracts,
# or the held pair an add-on adds to), that reading. The disproof's CRITICAL
# names it, so a human puts the position back to it rather than flattening the
# older contracts too. Filled from worker threads (a dict assignment is atomic
# under the GIL) and cleared only with the process.
_V2_UNCHECKED_BASELINES: dict[str, float] = {}

# Pacing waits this short or shorter are not logged, so an ordinary queue
# behind a full burst does not bury the execution log.
_PACE_LOG_MIN_WAIT_SECONDS = 0.25

# Float slack on token comparisons: a waiter that wakes a hair short of a
# whole token is served rather than sent back to sleep.
_PACE_TOKEN_EPS = 1e-9


# eq=False so line.remove(request) removes this exact request, never another
# caller's request with the same fields.
@dataclass(eq=False)
class _PaceRequest:
    """
    One caller waiting on a _WritePacer.

    Attributes:
        need (int): Tokens to take: 1, or 2 for a write now plus one held.
        hold (bool): True when one of those tokens is held for later.
        hedge (bool): True for the hedge lane, served before the in-turn line.
        served_at (float | None): Clock reading when served; None while waiting.
    """
    need: int
    hold: bool
    hedge: bool
    served_at: float | None = None


class _HeldWrite:
    """
    A write set aside on a _WritePacer for its holder to send later.

    Its token counts against the bucket until the holder calls send() (the
    POST is going out) or release() (it is not). Only the first call counts.
    """

    def __init__(self, pacer: "_WritePacer") -> None:
        """
        Start a live hold (only _WritePacer._take makes one).

        Args:
            pacer (_WritePacer): The pacer the token is held on.
        """
        self._pacer = pacer
        self._live = True

    def send(self) -> bool:
        """
        Use the held write for a POST about to be sent.

        Returns:
            bool: True if it was still held, so the POST may go with no wait;
                False if it was already used or released, so the caller must
                take a place of its own.
        """
        return self._pacer._end_hold(self, sent=True)

    def release(self) -> None:
        """Give the held write back unsent, if it is still held."""
        self._pacer._end_hold(self, sent=False)


class _WritePacer:
    """
    A thread-safe token bucket that paces the account's order and transfer POSTs.

    Holds up to `burst` tokens and refills at `rate` a second; every POST takes
    a token first. Callers wait their turn, first come, first served, in one
    of two lines: the in-turn line (acquire, acquire_with_hold)
    and the hedge lane (acquire_hedge), which is always served first and is
    what an unwind of a pair's NO leg uses.

    acquire_with_hold takes two tokens: one for a POST now (a pair's NO leg)
    and one held for a POST later (its YES leg). Held tokens count against the
    bucket until sent or released, so the refill stops at `burst` minus the
    held tokens (the bucket's "room"). So in any T seconds at most
    burst + rate*T POSTs go out, however late a held write is sent. A hold
    needs two free tokens, so at most burst - 1 are ever held and a hedge-lane
    write can always be served by the refill alone.

    Waiting releases the lock (Condition.wait). Pacing only delays a request,
    which is still sent exactly once. Tests may pass their own clock and wait.
    """

    def __init__(
        self,
        rate: float,
        burst: int,
        *,
        clock: Callable[[], float] | None = None,
        wait: Callable[[float | None], Any] | None = None,
    ) -> None:
        """
        Build a full bucket.

        Args:
            rate (float): Tokens added per second; a finite number > 0.
            burst (int): Bucket size, i.e. writes allowed back to back; an int
                >= 2, so a pair's two writes fit together.
            clock (Callable[[], float] | None): Monotonic seconds; None uses
                time.monotonic.
            wait (Callable[[float | None], Any] | None): Called with the
                condition held; blocks up to the given seconds (None: until
                woken) and releases the condition meanwhile, as
                Condition.wait does. None uses the condition's own wait.

        Raises:
            ValueError: If rate or burst is out of range (a configuration
                error, so it is raised).
        """
        if (isinstance(rate, bool) or not isinstance(rate, (int, float))
                or not math.isfinite(rate) or rate <= 0):
            raise ValueError(f"write pacer rate must be a finite number > 0, got {rate!r}")
        if isinstance(burst, bool) or not isinstance(burst, int) or burst < 2:
            raise ValueError(
                f"write pacer burst must be an int >= 2 (a pair's two writes"
                f" must fit in the bucket together), got {burst!r}"
            )
        self._rate = float(rate)
        self._burst = float(burst)
        self._tokens = float(burst)  # free tokens, never above burst - held
        self._held = 0               # tokens held by acquire_with_hold
        # Last refill time; None until the first request, so it comes from the
        # pacer's own clock rather than a reading taken at import
        self._stamp: float | None = None
        self._clock = clock
        self._wait = wait
        self._cond = threading.Condition()
        # Waiting callers, first come, first served; hedges go first
        self._hedges: deque[_PaceRequest] = deque()
        self._in_turn: deque[_PaceRequest] = deque()

    def acquire(self) -> float:
        """
        Take a token for a POST now, waiting its turn behind earlier callers.

        Returns:
            float: Seconds waited (0.0 when a token was free).
        """
        return self._take(_PaceRequest(need=1, hold=False, hedge=False))[0]

    def acquire_hedge(self) -> float:
        """
        Take a token for a POST now, ahead of every caller waiting in turn.

        Returns:
            float: Seconds waited (0.0 when a token was free).
        """
        return self._take(_PaceRequest(need=1, hold=False, hedge=True))[0]

    def acquire_with_hold(self) -> tuple[float, _HeldWrite]:
        """
        Take a token for a POST now and hold a second for later, waiting in
        turn until two are free.

        Returns:
            tuple[float, _HeldWrite]: Seconds waited, and the held write (end
                it with send() or release()).
        """
        # A request with hold=True always comes back with its held write
        return self._take(_PaceRequest(need=2, hold=True, hedge=False))  # type: ignore[return-value]

    def _now(self) -> float:
        """
        Read the pacer's clock.

        Returns:
            float: Seconds on the given clock, or on time.monotonic.
        """
        return self._clock() if self._clock is not None else time.monotonic()

    def _refill(self, now: float) -> None:
        """
        Add the tokens earned since the last update, up to burst minus held.
        Call with the lock held.

        Args:
            now (float): The pacer's clock reading.
        """
        if self._stamp is None:
            self._stamp = now
        elif now > self._stamp:
            self._tokens = min(
                self._burst - self._held,
                self._tokens + (now - self._stamp) * self._rate,
            )
            self._stamp = now

    def _head(self) -> _PaceRequest | None:
        """
        Find the next caller to serve (hedge lane first). Call with the lock held.

        Returns:
            _PaceRequest | None: Its request, or None when nobody is waiting.
        """
        if self._hedges:
            return self._hedges[0]
        if self._in_turn:
            return self._in_turn[0]
        return None

    def _serve(self, now: float) -> None:
        """
        Serve callers from the front of the line while tokens cover them, and
        wake the rest if anyone was served. Call with the lock held.

        Stops at the first caller not covered, so nobody behind it goes first.

        Args:
            now (float): The pacer's clock reading.
        """
        self._refill(now)
        served = False
        while (head := self._head()) is not None and (
            self._tokens + _PACE_TOKEN_EPS >= head.need
        ):
            (self._hedges if head.hedge else self._in_turn).popleft()
            self._tokens -= head.need
            if head.hold:
                self._held += 1
            head.served_at = now
            served = True
        if served:
            self._cond.notify_all()

    def _delay(self) -> float | None:
        """
        Work out how long the front caller must wait. Call with the lock held,
        right after _serve.

        Returns:
            float | None: Seconds until the refill covers it; None when nobody
                is waiting, or when only ending a hold can make room for it.
        """
        head = self._head()
        if head is None or self._burst - self._held + _PACE_TOKEN_EPS < head.need:
            return None
        return max(0.0, (head.need - self._tokens) / self._rate)

    def _block(self, timeout: float | None) -> None:
        """
        Wait, with the lock released, until woken or until timeout.

        Args:
            timeout (float | None): Most seconds to wait; None waits until woken.
        """
        if self._wait is not None:
            self._wait(timeout)
        else:
            self._cond.wait(timeout)

    def _take(self, request: _PaceRequest) -> tuple[float, _HeldWrite | None]:
        """
        Join the request's line and wait until it is served.

        Any waiting thread that wakes serves the front of the line, so a
        slow-waking thread never holds the line up.

        Args:
            request (_PaceRequest): What the caller needs.

        Returns:
            tuple[float, _HeldWrite | None]: Seconds waited, and the held write
                when request.hold is True (else None).
        """
        line = self._hedges if request.hedge else self._in_turn
        with self._cond:
            arrived = self._now()
            line.append(request)
            try:
                self._serve(arrived)
                while request.served_at is None:
                    self._block(self._delay())
                    self._serve(self._now())
            except BaseException:
                if request.served_at is None:
                    # Leave the line, so nobody waits behind an empty place
                    line.remove(request)
                    self._cond.notify_all()
                elif request.hold:
                    # Served just before stopping: return the held token,
                    # which nobody else could ever send or release
                    self._refill(self._now())
                    self._held -= 1
                    self._tokens += 1.0
                    self._cond.notify_all()
                raise
            waited = request.served_at - arrived
        held = _HeldWrite(self) if request.hold else None
        if waited > _PACE_LOG_MIN_WAIT_SECONDS:
            logging.info(
                "Paced an order or transfer write to the exchange's write limit:"
                " waited %.2fs"
                " (at most %g writes a second, %d back to back)",
                waited, self._rate, int(self._burst),
            )
        return waited, held

    def _end_hold(self, held: _HeldWrite, *, sent: bool) -> bool:
        """
        End a hold. A sent hold's token is spent; a released one's returns to
        the free tokens. Either way the room grows, so waiters are woken.

        Args:
            held (_HeldWrite): The hold to end.
            sent (bool): True when the holder is about to send the write.

        Returns:
            bool: True if the hold was live and is now ended; False if it had
                already ended (nothing changes).
        """
        with self._cond:
            if not held._live:
                return False
            held._live = False
            # Refill to now under the current room first; freeing the room
            # before refilling would credit idle time to the whole bucket
            now = self._now()
            self._refill(now)
            self._held -= 1
            if not sent:
                self._tokens += 1.0
            self._serve(now)
            self._cond.notify_all()
        return True


# The one pacer shared by every order and transfer POST in this module, from
# every worker thread (see config.ORDER_WRITES_PER_SECOND). Built at import,
# so a bad config value fails the import.
_ORDER_WRITE_PACER = _WritePacer(ORDER_WRITES_PER_SECOND, ORDER_WRITE_BURST)


class _PairWrites:
    """
    One pair's places on the write pacer (used by _execute_one).

    opening() is the NO leg's place: it waits for two free tokens and holds
    the second for the YES leg, so the YES leg never waits while the NO leg is
    unhedged. hedge() is for the YES leg or an unwind: it uses the held place
    if still unsent, otherwise the hedge lane. close() returns an unsent held
    place; _execute_legs calls it as soon as the NO leg's POST raises, since
    checking whether that leg filled can take a minute of retried reads and
    the hold would block other pairs meanwhile.

    sent turns True when opening() or hedge() gives a place. Each order of
    the pair takes its place just before its POST (_submit_order_v2), and the
    first is always the NO leg's, through opening(), so a pair whose sent is
    still False has sent nothing. _execute_one copies it onto the pair's
    TradeResult.
    """

    def __init__(self, pacer: _WritePacer) -> None:
        """
        Start with no place taken and nothing sent.

        Args:
            pacer (_WritePacer): The pacer every write of this pair uses.
        """
        self._pacer = pacer
        self._held: _HeldWrite | None = None
        self.sent = False

    def opening(self) -> float:
        """
        Wait for the NO leg's place and hold one for the YES leg.

        Returns:
            float: Seconds waited.
        """
        # At most one hold per pair
        if self._held is not None:
            self._held.release()
        wait, self._held = self._pacer.acquire_with_hold()
        # The NO leg's POST follows at once
        self.sent = True
        return wait

    def hedge(self) -> float:
        """
        Take a hedge write's place: the held one if unsent, else the hedge lane.

        Returns:
            float: Seconds waited (0.0 on the held place).
        """
        if self._held is not None and self._held.send():
            self.sent = True
            return 0.0
        wait = self._pacer.acquire_hedge()
        self.sent = True
        return wait

    def close(self) -> None:
        """Return an unsent held place to the pacer."""
        if self._held is not None:
            self._held.release()


class _SaleWrites:
    """
    One sale's places on the write pacer (used by _sell_one).

    take() is each sale order's place, taken in turn on the pacer just before
    its POST (_submit_sale_v2). sent turns True when take() gives a place, so
    a sale whose sent is still False has sent nothing. _sell_one copies it
    onto the sale's SaleResult.
    """

    def __init__(self, pacer: _WritePacer) -> None:
        """
        Start with nothing sent.

        Args:
            pacer (_WritePacer): The pacer every sale order uses.
        """
        self._pacer = pacer
        self.sent = False

    def take(self) -> float:
        """
        Wait for a sale order's place, in turn.

        Returns:
            float: Seconds waited.
        """
        wait = self._pacer.acquire()
        # The sale order's POST follows at once
        self.sent = True
        return wait


# The market's highest valid level, defined in scanner (v2_top_of_grid_price);
# re-exported under this name, which the unwind (_build_rollback_order_v2),
# _sale_limit and the human-run order-path check read
_v2_top_of_grid_price = v2_top_of_grid_price


def _format_price(p: Decimal) -> str:
    """
    Serialize a dollar price as the fixed-point string the V2 endpoint expects.

    Always four decimal places (e.g. "0.5600"), which exactly represents every
    grid point of every known tick regime, so the quantization here can never
    move an on-grid price off-grid. Decimal in, string out — a float never
    touches the wire format.

    Args:
        p (Decimal): Price in dollars. Range: [0, 1].

    Returns:
        str: The price as a 4-decimal fixed-point string.
    """
    return str(p.quantize(_V2_PRICE_QUANTUM))


def _format_count(n: int) -> str:
    """
    Serialize a contract count as the fixed-point string the V2 endpoint expects.

    V2 counts are fixed-point strings (e.g. "10.00") because the endpoint also
    supports fractional contracts. The bot still sizes in whole contracts —
    strategy.compute_trade() returns integer counts — so this always emits a
    ".00" fraction. Fractional sizing is a deliberately deferred follow-up.

    Args:
        n (int): Whole contract count for one leg. >= 1.

    Returns:
        str: The count as a fixed-point string with two decimal places.
    """
    return f"{n}.00"


def _build_no_order_v2(leg: _Leg) -> dict:
    """
    Build the V2 request body for the first-submitted leg: buy NO on its market.

    On the single YES book, buying NO is expressed as an ASK (selling YES we do
    not hold — a short YES position is a long NO position), priced at
    1 - (capped NO price). The order is fill_or_kill so it executes in full or
    not at all, and the limit price is the price protection (see
    _v2_limit_price). This side/price conversion is the assumption most needing
    verification at the first live submission — correct it in _V2_LEG_SIDE.

    Args:
        leg (_Leg): The NO leg from _ordered_legs (market_b, the later
            contract of a time_series pair). Uses leg.market for the
            ticker, tick grid and exchange shard, leg.price_dollars for the
            price cap, and leg.count for the contract count.

    Returns:
        dict: JSON body for POST config.V2_ORDER_PATH.
    """
    return {
        "ticker": leg.market.ticker,
        # A new id for each order, made here — lets a human match a log line
        # to an order in the account when a submission outcome is ambiguous.
        # Whether Kalshi refuses a second order with the same id is not known,
        # so it does not make sending an order twice safe
        "client_order_id": str(uuid.uuid4()),
        "side": _V2_LEG_SIDE["buy_no"],
        "price": _format_price(_v2_limit_price("buy_no", leg.price_dollars, leg.market)),
        "count": _format_count(leg.count),
        # fill_or_kill: execute the full count immediately or cancel with no fill
        "time_in_force": "fill_or_kill",
        # Required by the V2 endpoint — see config.V2_SELF_TRADE_PREVENTION_TYPE
        "self_trade_prevention_type": V2_SELF_TRADE_PREVENTION_TYPE,
        # This leg's OWN market's shard, read from the market itself — legs of
        # one pair can live on different shards. Explicit, never the -1
        # auto-route sentinel: if our notion of a market's shard is ever wrong
        # we want the exchange to reject the order loudly rather than silently
        # settle it against a shard we never modelled. An explicit-shard write
        # also bills only that shard's rate-limit bucket, where auto-route bills
        # every nonzero shard's.
        "exchange_index": leg.market.exchange_index,
        # Opening exposure, not closing it
        "reduce_only": False,
        # We are deliberately takers — a post-only order would be rejected
        # rather than crossing the book
        "post_only": False,
    }


def _build_yes_order_v2(leg: _Leg) -> dict:
    """
    Build the V2 request body for the second-submitted leg: buy YES on its market.

    Buying YES is a BID on the YES book at the capped YES price — no complement
    is involved, unlike the NO leg. fill_or_kill with the limit price acting as
    the price protection (see _v2_limit_price). The side/price mapping is the
    assumption most needing verification at the first live submission — correct
    it in _V2_LEG_SIDE.

    Args:
        leg (_Leg): The YES leg from _ordered_legs (market_a, the earlier
            contract of a time_series pair). Uses leg.market for the
            ticker, tick grid and exchange shard, leg.price_dollars for the
            price cap, and leg.count for the contract count.

    Returns:
        dict: JSON body for POST config.V2_ORDER_PATH.
    """
    return {
        "ticker": leg.market.ticker,
        # A new id for each order, made here — see _build_no_order_v2
        "client_order_id": str(uuid.uuid4()),
        "side": _V2_LEG_SIDE["buy_yes"],
        "price": _format_price(_v2_limit_price("buy_yes", leg.price_dollars, leg.market)),
        "count": _format_count(leg.count),
        # fill_or_kill: execute the full count immediately or cancel with no fill
        "time_in_force": "fill_or_kill",
        # Required by the V2 endpoint — see config.V2_SELF_TRADE_PREVENTION_TYPE
        "self_trade_prevention_type": V2_SELF_TRADE_PREVENTION_TYPE,
        # The YES leg's own market's shard — a pair's two markets may sit on
        # different shards. Explicit, never -1 auto-route — see _build_no_order_v2
        "exchange_index": leg.market.exchange_index,
        "reduce_only": False,
        "post_only": False,
    }


def _build_rollback_order_v2(no_leg: _Leg, count: int) -> dict:
    """
    Build the V2 order body that unwinds (closes) a filled NO leg.

    Holding NO is being short YES, so the unwind is a YES bid ("close_no" in
    _V2_LEG_SIDE). Its count is handed in by _send_unwind for
    _rollback_no_leg: this pair's NO count for the first unwind, and what the
    first unwind's reply left open (_unwind_fill_count) for the one
    follow-up; never a position read. reduce_only means it can
    only shrink an existing position, never open one, but on a market the
    account already held it would shrink the older contracts just as
    readily: that is why _execute_one sends it only after this pair's NO
    order is known to have filled, and why the follow-up's count comes only
    from the first reply.

    Its price is the top of the market's own grid (_v2_top_of_grid_price:
    0.99 on a whole-cent market), so it buys back from every seller whatever
    the price. V2 has no market order type, and the bid is a ceiling, not the
    price paid: the exchange fills it against the cheapest asks first, each
    at its resting order's price, and climbs only as far as the count needs.
    The trade was sized so that a book that held still closes it within
    config.ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT (scanner.unwind_reach). It is
    immediate_or_cancel (fills what it can at once and cancels the rest), the
    only time-in-force the endpoint accepts with reduce_only, so it may close
    only part of the count when too few contracts are for sale.

    Args:
        no_leg (_Leg): The NO leg to unwind (market_b, the later contract of
            a time_series pair). Supplies the ticker, the shard and the grid.
        count (int): Whole contracts this order closes, from 1 up to
            no_leg.count.

    Returns:
        dict: JSON body for POST config.V2_ORDER_PATH.
    """
    return {
        "ticker": no_leg.market.ticker,
        # A new id for each order, made here — see _build_no_order_v2; the
        # unwind's reply is trusted only if it names this id or none
        "client_order_id": str(uuid.uuid4()),
        "side": _V2_LEG_SIDE["close_no"],
        # The top of THIS market's grid: the bid buys back from every seller,
        # whatever the price, so a book that moved still closes the position.
        # The trade was sized so a normal book closes it within
        # ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT (scanner.unwind_reach)
        "price": _format_price(_v2_top_of_grid_price(no_leg.market)),
        # This pair's NO count, or what the first unwind's reply left open;
        # never a position read
        "count": _format_count(count),
        # immediate_or_cancel, not fill_or_kill: the exchange rejects a
        # reduce_only order with any other time in force. It fills what is
        # for sale and cancels the rest (nothing is left resting), so it can
        # close only part of its count; _rollback_no_leg sends one follow-up
        # for the rest when the reply says how many that is.
        "time_in_force": "immediate_or_cancel",
        # Required by the V2 endpoint — see config.V2_SELF_TRADE_PREVENTION_TYPE
        "self_trade_prevention_type": V2_SELF_TRADE_PREVENTION_TYPE,
        # The NO leg's own market's shard — the unwind must route to the same
        # shard the NO-leg order opened the position on. Explicit, never -1
        # auto-route — see _build_no_order_v2
        "exchange_index": no_leg.market.exchange_index,
        # Can only reduce an existing position, never open one. On a market
        # the account already held it would reduce the older contracts too,
        # so it is sent only after this pair's NO fill is confirmed
        "reduce_only": True,
        "post_only": False,
    }


def _parse_fixed_point(payload: dict, key: str) -> Decimal | None:
    """
    Read a count field that may arrive as a fixed-point string or a raw number.

    Kalshi's V2 docs show counts both ways — `fill_count` as an integer and
    `fill_count_fp` as a fixed-point string (Get Orders shows the _fp form) —
    while the live order replies recorded so far carry `fill_count` only, as
    a fixed-point string (see the Fill classification note in
    docs/claude/known-gotchas/orders-and-v2.md). The _fp variant is preferred
    when present because it is the newer, non-truncating representation.
    Decimal(str(v)) keeps float noise out. This lenient reader classifies the
    unwind (_v2_fill_status) and reads sales' replies (_sale_fill_count) and
    those of the human-run order-path probe; the buy legs read both count
    fields, which must agree, through _fill_count_fields.

    Args:
        payload (dict): The order object from a V2 response.
        key (str): Base field name, e.g. "fill_count". The f"{key}_fp" variant
            is tried first.

    Returns:
        Decimal | None: The parsed value, or None when neither key is present or
            neither value can be parsed as a number.
    """
    for candidate in (f"{key}_fp", key):
        value = payload.get(candidate)
        if value is None:
            continue
        try:
            return Decimal(str(value))
        except (ArithmeticError, TypeError, ValueError):
            continue
    return None


def _shown_reply_value(value: Any) -> str:
    """
    Show a value from Kalshi's order reply in a reason or a log line, capped.

    The value is whatever Kalshi sent, so its repr() is cut at
    config.ORDER_REPLY_REPR_MAX_CHARS characters and marked "…(truncated)";
    any plausible count or status is shown whole, exactly as repr() shows it.

    Args:
        value (Any): A count field's or the status's value, as parsed from
            the reply's JSON.

    Returns:
        str: repr(value), cut when it is longer than the cap. Never raises.
    """
    text = repr(value)
    if len(text) > ORDER_REPLY_REPR_MAX_CHARS:
        return text[:ORDER_REPLY_REPR_MAX_CHARS] + "…(truncated)"
    return text


def _fill_count_fields(order: dict) -> tuple[Decimal | None, tuple[str, ...]]:
    """
    Read the fill count an order reply's count fields agree on, and name any
    of them that cannot be read.

    A V2 order reply can carry the fill count twice: `fill_count` (a number,
    or a fixed-point string such as "6.00"; the live replies recorded so far
    carry this one only, see the Fill classification note in
    docs/claude/known-gotchas/orders-and-v2.md) and `fill_count_fp` (a
    fixed-point string). This reads each one present. It is the one place
    the two fields are compared: the buy legs' reader (_v2_fill_status)
    calls it for the count, and both that reader and the unwind's
    (_unwind_reply_check) call it through _strict_fill_count for the doubt.

    A field that parses to a number that is not finite (NaN, an infinity)
    counts like two fields that disagree, since no real count reads that
    way: the count is None, whatever the other field says. A field that
    cannot be parsed at all (null, a bool, text, a list or a dict) is only
    named, and the other field's count stands.

    Args:
        order (dict): The order object from the reply.

    Returns:
        tuple[Decimal | None, tuple[str, ...]]: The count the readable fields
            give (the one readable field's, or the two's when they agree), or
            None when no field present can be read as a finite number, two
            readable fields disagree, or a field parses to a number that is
            not finite; and the names of the fields present that cannot be
            read as a finite number, in the order fill_count_fp, fill_count.
            Never raises.
    """
    counts = []
    unreadable = []
    not_finite = False
    for key in ("fill_count_fp", "fill_count"):
        if key not in order:
            continue
        raw = order[key]
        value = None
        # A bool is not a count, though str(True) would not parse anyway
        if raw is not None and not isinstance(raw, bool):
            try:
                value = Decimal(str(raw))
            except (ArithmeticError, TypeError, ValueError):
                value = None
        if value is None:
            unreadable.append(key)
        elif not value.is_finite():
            unreadable.append(key)
            not_finite = True
        else:
            counts.append(value)
    if not_finite or not counts or (len(counts) == 2 and counts[0] != counts[1]):
        return None, tuple(unreadable)
    return counts[0], tuple(unreadable)


def _strict_fill_count(order: dict) -> tuple[Decimal | None, str | None]:
    """
    Read an order reply's fill count, refusing any doubt between its fields.

    Here a count field that is present but cannot be read as a finite
    number, or two readable fields that disagree (_fill_count_fields), means
    the count is unknown. The unwind's reader (_unwind_reply_check) takes its
    count from this, since the unwind's follow-up is sized from it. The buy
    legs (_v2_fill_status) use its reason when they refuse a reply (see
    there). Sales read the fields leniently (_sale_fill_count, through
    _parse_fixed_point, which takes the first readable one).

    Args:
        order (dict): The order object from the reply.

    Returns:
        tuple[Decimal | None, str | None]: The fill count both fields agree
            on (or the one that is present) and None; or None and a short
            plain reason, when neither field is present, either one present
            cannot be read as a finite number, or the two differ. Never
            raises.
    """
    doubt = (
        "its fill count is missing, unreadable or given twice with two"
        f" values (fill_count_fp={_shown_reply_value(order.get('fill_count_fp'))},"
        f" fill_count={_shown_reply_value(order.get('fill_count'))})"
    )
    # The count the readable fields agree on, and the fields that cannot be read
    count, unreadable = _fill_count_fields(order)
    if count is None or unreadable:
        return None, doubt
    return count, None


def _status_doubt(order: dict, fill: Decimal, count: int) -> str | None:
    """
    Say why an order reply's status does not fit its fill count, if it does not.

    Every order this check serves is finished the moment it is answered:
    the buy legs are fill-or-kill and the unwind is immediate-or-cancel, so
    none of them can rest on the book. When the reply's order object carries
    a `status`, it should therefore be "executed" for a fill of the whole
    count and "canceled" for anything less. Kalshi's order statuses are
    "resting", "canceled" and "executed" (the pinned SDK's OrderStatus, and
    scanner._ORDER_STATUSES); any other value, or the wrong one of those
    two, means the reply is not what the bot understands. A reply with no
    `status` passes (the live replies recorded so far had none; see the Fill
    classification note in docs/claude/known-gotchas/orders-and-v2.md). The
    unwind's reader (_unwind_reply_check) does not count a reply that fails
    this; the buy legs (_v2_fill_status) refuse a zero fill that fails it
    and only warn about a full fill that does (see there).

    Args:
        order (dict): The order object from the reply.
        fill (Decimal): The finite fill count read from it
            (_fill_count_fields; on the unwind, through _strict_fill_count).
        count (int): How many contracts the order asked for. >= 1.

    Returns:
        str | None: A short plain reason the status does not fit, or None
            when there is no `status` or it fits. Never raises.
    """
    if "status" not in order:
        return None
    expected = "executed" if fill == count else "canceled"
    if order["status"] == expected:
        return None
    return (f"its status {_shown_reply_value(order['status'])} is not {expected!r}"
            f" for a fill of {fill} of {count}")


def _v2_fill_status(
    data: dict, requested_count: int, *, part_fill_ok: bool = False,
    label: str | None = None,
) -> str:
    """
    Read a V2 order reply as "executed" (all filled) or "canceled" (none).

    _execute_one branches on these two, and the unwind's reader
    (_unwind_fill_count, through _send_unwind) checks them against the reply
    itself. A 2xx reply whose fill count is the whole count is "executed",
    and one whose fill count is zero is "canceled"; so is Kalshi's HTTP 409
    kill of a fill-or-kill order, which _submit_order_v2 converts before
    this runs.

    A buy leg (fill-or-kill, so it fills in full or not at all) is read by
    the count its readable count fields give (_fill_count_fields), and its
    reply is checked with the unwind reader's two checks: that no count
    field is present but unreadable and the two fields do not disagree
    (_strict_fill_count), and that a `status`, if the reply sends one, fits
    the count, "canceled" for zero and "executed" for the whole count
    (_status_doubt). What a failed check does depends on the count, because
    a raise sends the leg to the position check, and what that costs
    differs:
    - Two readable count fields that disagree, or a field that parses to a
      number that is not finite (NaN, an infinity), always raise: the reply
      does not say which happened, and no real count reads that way.
    - A zero fill raises on any doubt (a status other than "canceled", or a
      count field that cannot be read). When the reply was honest, that
      costs four position reads and 7 s of pauses (the position, read
      unchanged, is read again after 1, 2 and 4 s), since the position
      check then reaches the same result; and a kill read wrongly
      would unwind a NO leg whose YES leg had filled, or abandon a NO leg
      that had filled.
    - A full fill is trusted on its count, with one WARNING naming a status
      other than "executed" or a count field that cannot be parsed at all
      (null, a bool, text, a list or a dict). A raise there would, on the
      NO leg, find the position moved by the whole count and unwind it, so
      a drift in Kalshi's reply format (a status the bot does not know,
      sent on every fill) would buy every pair's NO leg and sell it
      straight back, so no pair would ever be completed.
    A reply with no `status` is read on its count alone (the live replies
    recorded so far had none; see the Fill classification note in
    docs/claude/known-gotchas/orders-and-v2.md).

    Anything else (a part fill, no readable fill count, or one of the
    raises above) is raised, never guessed. On a buy leg it is logged at
    CRITICAL, and the exception sends _execute_one to check the account's
    position. On the unwind, where a part fill is a normal outcome (it is
    immediate-or-cancel), the caller passes part_fill_ok: the count is read
    from the first readable count field (_parse_fixed_point), and a fill
    count strictly between zero and the count is logged at WARNING instead;
    _send_unwind then reads that count, with the two checks above and
    stricter ones of its own (_unwind_fill_count), from the reply
    _submit_order_v2 hands it. A missing or out-of-range count is still
    CRITICAL there. Never add a part-fill status here: this reader also
    classifies the buy legs, where a part fill must raise so the position
    change decides.

    Args:
        data (dict): The parsed V2 response body. The order object may be
            wrapped under an "order" key or sent flat; both are accepted.
        requested_count (int): Contract count the order asked for. >= 1.
        part_fill_ok (bool): Keyword-only. True only for the unwind
            (_send_unwind, through _submit_order_v2): the reply's two checks
            are left to the unwind's own reader, and a finite fill count
            strictly between zero and requested_count is logged at WARNING
            rather than CRITICAL. It still raises.
        label (str | None): Keyword-only. Which order the reply answers
            (its ticker, side and client_order_id, from _submit_order_v2),
            named in the CRITICAL line and in a buy leg's full-fill WARNING.
            None names no order.

    Returns:
        str: "executed" when the full count filled, "canceled" when nothing did.

    Raises:
        ValueError: When the fill count is missing, unparseable, or is a
            partial fill, or, on a buy leg, the two count fields disagree, a
            field is not a finite number, or a zero fill comes with a status
            other than "canceled" or a count field that cannot be read —
            deliberately routing a buy leg into the position-lookup
            disambiguation path, and an unwind to _send_unwind's reading of
            what it closed (_unwind_fill_count).
    """
    inner = data.get("order")
    order = inner if isinstance(inner, dict) else data
    # The first readable count field: the unwind is classified on it (its
    # own reader then checks the same reply strictly), and the logs name it
    fill = _parse_fixed_point(order, "fill_count")
    # Which order the reply answers, for the log lines
    named = f" for {label}" if label else ""
    # Why a buy leg's reply is not taken at its word, when it is not
    doubt = None
    if part_fill_ok:
        if fill is not None:
            if fill == requested_count:
                return "executed"
            if fill == 0:
                return "canceled"
            # is_finite first: comparing a NaN Decimal with < raises
            if fill.is_finite() and 0 < fill < requested_count:
                logging.warning(
                    "V2 unwind closed part of its count (fill_count=%s, requested=%d):"
                    " an immediate-or-cancel order fills what is for sale and cancels"
                    " the rest",
                    fill, requested_count,
                )
                raise ValueError(
                    f"Unclassifiable V2 order response: fill_count={fill},"
                    f" requested={requested_count}"
                )
    else:
        # The count the readable count fields give (None when two disagree,
        # one is not a finite number, or none can be read), and the fields
        # that cannot be read
        count, unreadable = _fill_count_fields(order)
        if count is not None and count in (0, requested_count):
            # A status that does not fit the count, with its reason
            status_doubt = _status_doubt(order, count, requested_count)
            if count == requested_count:
                # A full fill is trusted on its count: a raise would unwind a
                # filled NO leg on every pair if the reply format drifted
                doubts = [f"its {key} ({_shown_reply_value(order[key])}) cannot be"
                          " read as a count" for key in unreadable]
                if status_doubt is not None:
                    doubts.append(status_doubt)
                if doubts:
                    logging.warning(
                        "V2 order reply%s taken as a full fill on its readable fill"
                        " count (fill_count=%s, requested=%d) although %s; this reply"
                        " was not checked against the account's position",
                        named, count, requested_count, " and ".join(doubts),
                    )
                return "executed"
            # A zero fill is a kill only when nothing in the reply doubts it:
            # when the reply was honest, the position check reaches the same
            # result after reading the position again for up to 7 seconds (pauses
            # of 1, 2 and 4 s)
            if not unreadable and status_doubt is None:
                return "canceled"
            doubt = "; ".join(reason for reason in (
                _strict_fill_count(order)[1] if unreadable else None, status_doubt,
            ) if reason is not None)
        elif count is None and ("fill_count_fp" in order or "fill_count" in order):
            # Two readable count fields that disagree, a field that is not a
            # finite number, or count fields none of which can be read
            doubt = _strict_fill_count(order)[1]
    because = f"; {doubt}" if doubt is not None else ""
    logging.critical(
        "V2 order response%s could not be classified (fill_count=%s, requested=%d,"
        " response keys=%s, order keys=%s%s) — raising: on a buy leg the account's"
        " position change decides the outcome; on the unwind the pair is"
        " reported rollback_failed.",
        named, fill, requested_count, sorted(data.keys()), sorted(order.keys()), because,
    )
    raise ValueError(
        f"Unclassifiable V2 order response: fill_count={fill},"
        f" requested={requested_count}{because}"
    )


def _is_fok_kill(exc: BaseException) -> bool:
    """
    Tell whether a submission's exception is the V2 endpoint's fill-or-kill kill.

    The V2 create-order endpoint answers a fill_or_kill order that cannot fill
    in full with HTTP config.V2_FOK_KILL_HTTP_STATUS and a JSON body of the
    form {"error": {"code": config.V2_FOK_KILL_ERROR_CODE, "message": ...}}.
    The exchange rejects such an order before it matches, so nothing filled:
    it is a clean kill, not an ambiguous submission. Only that exact status
    AND code count — any other error response says nothing certain about
    whether the order filled, so it must keep reaching the caller's position
    check.

    Args:
        exc (BaseException): The exception a submission raised.

    Returns:
        bool: True only for an ApiException (the SDK raises its
            ConflictException subclass for a 409) whose status is the kill
            status and whose body — a str, or UTF-8 bytes — parses as a JSON
            object carrying the kill code under ["error"]["code"]. False for
            anything else: another status or code, a missing or unparseable
            body, a body that is not a JSON object, or any other exception
            type. Never raises.
    """
    if not isinstance(exc, ApiException):
        return False
    if getattr(exc, "status", None) != V2_FOK_KILL_HTTP_STATUS:
        return False
    # The error details Kalshi sent back
    error = api_error_payload(exc)
    return error is not None and error.get("code") == V2_FOK_KILL_ERROR_CODE


class _UnclassifiableV2Response(ValueError):
    """
    The error _submit_order_v2 raises when _v2_fill_status cannot classify a
    2xx V2 order response, with the parsed response body attached.

    It is a ValueError carrying _v2_fill_status's own message, so a caller
    that treats any exception as an ambiguous submission (the two buy legs in
    _execute_one) sees the same error text it would see from _v2_fill_status
    itself. The unwind (_send_unwind) does not read the attached body: it
    gets the same reply through _submit_order_v2's reply_out, which it needs
    for every outcome, and reads it with _unwind_fill_count. To the unwind
    this error marks a part fill (the order is immediate_or_cancel, so a fill
    count between zero and the full count means it closed part of the
    position), which _unwind_fill_count requires before it counts one.

    Attributes:
        response (Any): The parsed response body _v2_fill_status rejected,
            kept for anyone reading the error. It is a dict, because
            _v2_fill_status reads it with .get before it can raise.
    """

    def __init__(self, message: str, response: Any = None) -> None:
        """
        Build the error from the classifier's message and the rejected body.

        Args:
            message (str): _v2_fill_status's own error message, kept word for
                word so the buy legs record the same error text.
            response (Any): The parsed response body. Defaults to None only so
                copy and pickle can rebuild the error from its message; they
                restore the body afterwards from the instance's attributes.
        """
        super().__init__(message)
        self.response = response


def _submit_order_v2(
    client: Any, body: dict, *, pace: Callable[[], float] | None = None,
    part_fill_ok: bool = False, reply_out: list | None = None,
) -> str:
    """
    Send one V2 order and return "executed" or "canceled".

    The SDK has no method for this route, so the request is signed and sent
    by _http.signed_request_json, which raises ApiException on any non-2xx
    reply. One error reply is returned instead: Kalshi's HTTP 409 kill of a
    fill_or_kill order (_is_fok_kill) means nothing filled, so it is
    "canceled". Any error on the immediate_or_cancel unwind raises.

    Never retried: a resent order can fill twice or at a worse price. It
    waits its turn on the write pacer right before the POST; an HTTP 429
    still raises like any other error. (The unwind's one follow-up, sent by
    _rollback_no_leg, is a second order for a different count, never a
    resend of this one.)

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        body (dict): Request body from a buy-leg or unwind builder (never a sale's).
        pace (Callable[[], float] | None): Keyword-only. Called once, right
            before the POST, to wait for its place on the write pacer (e.g. a
            _PairWrites method from _execute_one). None takes a place in turn
            (_ORDER_WRITE_PACER.acquire).
        part_fill_ok (bool): Keyword-only. True only for the unwind
            (_send_unwind): a reply counting a part fill is logged at WARNING,
            since immediate-or-cancel closes what is for sale, instead of the
            buy legs' CRITICAL (see _v2_fill_status). It is still raised.
        reply_out (list | None): Keyword-only. Given only by the unwind
            (_send_unwind): the parsed reply is appended to it as soon as the
            POST returns, before it is classified, so the unwind can check the
            reply's status, client_order_id and fill-count fields itself. None
            (the buy legs) keeps nothing.

    Returns:
        str: "executed" (full fill) or "canceled" (killed with no fill — a 2xx
            with a fill count of zero (on a buy leg, only when the reply does
            not contradict itself; see _v2_fill_status), or the exchange's
            kill response to a fill_or_kill body).

    Raises:
        ApiException: On any other error reply, and on every error reply to
            the immediate_or_cancel unwind.
        ValueError: A reply whose fill count is missing or partial, or a buy
            leg's reply whose two count fields disagree, one of which is not
            a finite number, or whose zero fill comes with a status other
            than "canceled" or a count field that cannot be read (see
            _v2_fill_status), raised as
            _UnclassifiableV2Response with the reply attached (_execute_one
            then checks the position on a buy leg; _send_unwind reads the
            count on the unwind, from reply_out). A 2xx reply that is not JSON raises
            json.JSONDecodeError, with nothing attached.
        Exception: urllib3's error when the connection fails or no reply
            comes within the client's time limit
            (config.KALSHI_REQUEST_TIMEOUT_SECONDS; a stalled reply raises
            ReadTimeoutError). The order may have filled: _execute_one judges
            a buy leg by the change in its position, and _send_unwind reports
            an unwind with no count, so its pair ends rollback_failed.
    """
    requested = int(Decimal(body["count"]))
    # One pacer place per POST, taken before logging so the log time is the send time
    (pace if pace is not None else _ORDER_WRITE_PACER.acquire)()
    # Log before submitting: the client_order_id is the only handle a human has
    # for finding this order in the account if the outcome turns out ambiguous
    logging.info(
        "Submitting V2 order: ticker=%s side=%s price=%s count=%s client_order_id=%s",
        body["ticker"], body["side"], body["price"], body["count"], body["client_order_id"],
    )
    try:
        # Retry-free by design (see docstring); signed_request_json contains no
        # retry logic of its own precisely so this call site stays single-shot
        data = signed_request_json(client, "POST", V2_ORDER_PATH, body=body)
        if reply_out is not None:
            reply_out.append(data)
    except ApiException as exc:
        # The exchange's kill of a fill-or-kill order is a clean non-fill, not
        # an ambiguous error. Only on a fill_or_kill body: every other error,
        # and any error on the immediate_or_cancel unwind, still raises.
        if body.get("time_in_force") == "fill_or_kill" and _is_fok_kill(exc):
            logging.info(
                "V2 order killed by the exchange (HTTP %d %s), nothing filled:"
                " ticker=%s side=%s price=%s count=%s client_order_id=%s",
                V2_FOK_KILL_HTTP_STATUS, V2_FOK_KILL_ERROR_CODE,
                body["ticker"], body["side"], body["price"], body["count"],
                body["client_order_id"],
            )
            return "canceled"
        raise
    try:
        # Classify the reply, naming the order in any line it logs
        return _v2_fill_status(
            data, requested, part_fill_ok=part_fill_ok,
            label=(f"ticker={body['ticker']} side={body['side']}"
                   f" client_order_id={body['client_order_id']}"),
        )
    except ValueError as exc:
        # Re-raised with the same message, still a ValueError, carrying the
        # body: only the unwind's caller reads it, to count what a partial
        # close left open
        raise _UnclassifiableV2Response(str(exc), data) from exc


def _read_position(client: Any, ticker: str) -> float:
    """
    Fetch and parse the signed contract position for one ticker, once.

    The single place the positions wire format is decoded, so the retried
    (_position_count) and single-shot (_position_count_once) readers can never
    drift apart in how they interpret a page. This function makes ONE call
    (an HTTP GET, which the client's connection library may send once more at
    once if the connection drops or the reply times out; auth.build_client)
    and does not swallow anything — its callers decide what a failure means.
    A count that parses to a number that is not finite ("nan", "inf" and the
    like) is returned as parsed, for the trader's callers to treat as unread
    (_position_unread), and logged here at WARNING with the ticker and the
    value as the reply gave it, once per reading, so a person can see what
    Kalshi sent.

    Uses the raw-response variant + JSON parsing because the pinned SDK's
    MarketPosition model requires legacy integer fields the API stopped
    sending in 2026-07 (the count now arrives as the `position_fp` string) —
    the modeled get_positions call raises ValidationError on any non-empty
    page, which would turn every ambiguous order into manual_review.

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        ticker (str): Market ticker to look up; also the server-side filter, so
            a single page is certain to contain it if a position exists.

    Returns:
        float: Signed contract count (0 when the account holds nothing in this
            ticker; may be fractional because position_fp is float-parsed,
            and not finite when the listing sends something like "nan").

    Raises:
        ValueError: When the listing names the ticker on more than one row, or
            gives its count as a JSON true or false; neither tells the
            position. The error is not a passing network failure, so
            _position_count's retry gives up at once.
        Exception: Any other transport, HTTP (ApiException on non-2xx) or
            parse error. Callers translate this into "state unknown".
    """
    data = fetch_json_page(
        client.get_positions_without_preload_content, ticker=ticker
    )
    rows = [pos for pos in data.get("market_positions") or []
            if pos.get("ticker") == ticker]
    if not rows:
        return 0.0
    if len(rows) > 1:
        # Which row is the position cannot be told (scanner.get_held_positions
        # keeps such a market's count unknown too)
        raise ValueError(f"the positions listing has {len(rows)} rows for {ticker}")
    # position_fp is the signed contract count the API now sends; fall back
    # to the legacy integer field if it ever reappears
    raw = rows[0].get("position_fp")
    if raw is None:
        raw = rows[0].get("position")
    if isinstance(raw, bool):
        # float() would read a JSON true as 1 and false as 0, but neither is
        # a count
        raise ValueError(
            f"the position on {ticker} is a JSON {'true' if raw else 'false'}, not a count")
    count = float(raw)
    if not math.isfinite(count):
        # The trader treats such a reading as unread (_position_unread), never
        # as a count
        logging.warning(
            "Kalshi's positions listing gave the position on %s as %r, which is"
            " not a finite number of contracts",
            ticker, raw,
        )
    return count


def _position_count_once(client: Any, ticker: str) -> float | None:
    """
    Single-shot signed position read for one ticker, never retried with backoff.

    Same parse as _position_count (both go through _read_position) but with no
    backoff at all: one call, then success or None. The client's connection
    library may send that call once more at once, with no pause, if the
    connection drops or the reply times out (auth.build_client), most often on
    a kept-open connection Kalshi closes just as the request goes out (one it
    closed earlier is replaced before anything is sent). A TLS error in the
    reply is never re-sent, nor is a 429 retried, so either fails the read at
    once: that re-read of the NO leg then reads unknown and ends its
    re-reads, and unless an earlier re-read read as a finite number (which
    then decides), the pair ends in manual_review with the NO leg possibly
    unhedged.
    It exists for callers whose latency budget is bounded by something other
    than the read — the same reasoning _await_transfer_settlement uses for its
    single-shot balance reads. Both callers run inside the window where the
    NO leg may be filled and is certainly unhedged, because the YES leg has not been
    submitted yet: _confirm_v2_no_mapping's mapping check, and _execute_one's
    ledger-lag re-reads on an ambiguous NO leg. api_call_with_retry can hold a
    single call for ~62s of sleeps during a 429 storm, and because a failing
    endpoint never latches the mapping, EVERY V2 trade in such a storm would
    pay that stall with a naked NO-leg position open. A failed read costs
    neither caller anything it cannot absorb: the mapping check proceeds
    unlatched and re-arms, and a failed re-read ends the re-reads: the latest
    finite re-read before it decides (_unclear_leg_reading), and with none
    the delta is unknown, which _execute_one handles as manual_review with
    no order submitted.

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        ticker (str): Market ticker to look up.

    Returns:
        float | None: Signed contract count, or None when the single attempt
            failed and the state is unknown.
    """
    try:
        return _read_position(client, ticker)
    except Exception as exc:
        logging.warning(
            "Single-shot position lookup failed for %s: %s",
            ticker, api_error_summary(exc),
        )
        return None


def _position_count(client: Any, ticker: str) -> float | None:
    """
    Fetch the signed contract position for one ticker, or None if the lookup fails.

    Used to disambiguate order-submission exceptions: an exception does not
    prove the order was rejected (a timeout can arrive after the fill), so the
    account's actual position is the ground truth. Kalshi convention: negative
    counts are NO contracts, positive counts are YES contracts.

    The returned number is the account's ABSOLUTE holding, which may include
    contracts this bot never bought (an earlier run, or a manual trade).
    Callers therefore never interpret a single reading: _execute_one snapshots
    before and after each submission and attributes only the DELTA (see
    _fill_delta). A single reading is meaningful only as a baseline.

    Parsing and the wire-format quirks live in _read_position (the pinned SDK's
    MarketPosition model can no longer deserialize live pages); this function
    adds the retry policy on top of it.

    The read goes through api_call_with_retry because it is a read-only GET:
    the project's no-retry rule covers order submission only, and retrying a
    GET cannot duplicate a trade. Without the retry a single transient 429 here
    reads as "state unknown" and escalates a recoverable ambiguity into a
    rollback or manual_review and, before a pair, stops it unsent. The
    single-shot sibling _position_count_once is for the two callers that
    cannot afford the backoff (see its docstring).

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        ticker (str): Market ticker to look up.

    Returns:
        float | None: Signed contract count (0 = confirmed no position; may be
            fractional because position_fp is float-parsed), or None when the
            lookup itself failed on every attempt and the state is unknown.
    """
    try:
        # Retried: read-only GET, so the no-retry rule (order submission only)
        # does not apply, and a transient 429 must not be mistaken for
        # "position unknown" — see _execute_one's ambiguity handling.
        return api_call_with_retry(_read_position, client, ticker)
    except Exception as exc:
        logging.warning(
            "Position lookup failed for %s: %s", ticker, api_error_summary(exc)
        )
        return None


def _fill_delta(before: float | None, after: float | None) -> float | None:
    """
    Signed position change attributable to one order, or None if unknown.

    The account's absolute position is not evidence about a specific order —
    it may already hold contracts in the same ticker from an earlier run or a
    manual trade. The change across the submission is, provided both readings
    are counts. Either reading unread (_position_unread: the lookup failed,
    or the positions listing sent something like "nan" or an infinity, which
    is not a finite number) makes the delta unknowable, and the caller must
    treat that as unknown state rather than as zero. So for any real count
    of contracts the change this gives is a finite number or None, and no
    caller ever compares a NaN, which makes every <, >= and == test false.
    (Two absurd counts near the float limit, such as -1.7e308 and 1.7e308,
    can subtract to an infinity; the buy checks then treat it as a move the
    order cannot explain, and the sale count (_contracts_sold) as unknown.)
    A caller that re-reads a reading that is not a finite number tells it
    apart from a failed read with _read_but_not_a_number.

    Args:
        before (float | None): Signed position immediately before submission,
            or None if that lookup failed. A reading that is not a finite
            number is accepted and gives None.
        after (float | None): Signed position after the ambiguous submission,
            or None if that lookup failed. A reading that is not a finite
            number is accepted and gives None.

    Returns:
        float | None: after - before, or None when either reading is missing
            or not a finite number. Deltas produced by real fills are whole
            contracts, but callers compare with _DELTA_EPS because
            position_fp is float-parsed.
    """
    if _position_unread(before) or _position_unread(after):
        return None
    return after - before


def _position_unread(position: float | None) -> bool:
    """
    Say whether a position reading is missing or not a usable number.

    A read that failed gives None, and the positions listing can send
    something like "nan", which parses to a number that is not finite. Both
    count as unread: _execute_one sends no pair whose starting position on
    either market is unread, _fill_delta gives an unknown change (None) when
    either of its readings is unread, and the remedy texts (_flat_before) word an
    unread reading as they word a flat one.

    Args:
        position (float | None): A signed position as _position_count or
            _position_count_once returned it.

    Returns:
        bool: True when the reading is None or not a finite number.
    """
    return position is None or not math.isfinite(position)


def _read_but_not_a_number(position: float | None) -> bool:
    """
    Say whether a reading came back from Kalshi but is not a finite number.

    The read itself worked, but the positions listing sent something like
    "nan" or an infinity (_read_position logs the value it sent). Such a
    reading says nothing about whether an order filled, any more than an
    unchanged one does, so the checks that judge a buy leg by how its
    position changed read it again, as they read an unchanged one again:
    _execute_one's checks of a NO or YES leg whose reply was unclear, and
    _confirm_v2_no_mapping. A failed read (None) is not this case: each of
    those checks keeps its own handling of one. The sale check (_sell_leg)
    does not read it again: it counts the sale as unknown at once, as for a
    failed read.

    Args:
        position (float | None): A signed position as _position_count or
            _position_count_once returned it.

    Returns:
        bool: True when the reading is a number that is not finite; False
            for None (a failed read) and for every finite number.
    """
    return position is not None and not math.isfinite(position)


def _position_unsettled(before: float | None, reading: float | None) -> bool:
    """
    Say whether a reading taken after a buy leg still says nothing about its fill.

    This is the one stopping rule of the three checks that judge a buy leg
    by how its position changed: _confirm_v2_no_mapping, and _execute_one's
    checks of a NO or YES leg whose reply was unclear. A reading that has
    not moved from the one taken before the order (a change of zero), or
    that came back as something that is not a finite number
    (_read_but_not_a_number), may only mean the positions ledger has not
    caught up with a fill yet, so it is read again (_reread_position). A
    reading that moved (a finite change that is not zero) is evidence, and a
    failed read (None) is not read again: each check keeps its own handling
    of one (_confirm_v2_no_mapping calls it unknown; _execute_one's checks
    judge the latest finite re-read when there is one, _unclear_leg_reading).

    Args:
        before (float | None): The position read before the order was sent.
        reading (float | None): A position read after it, as
            _position_count or _position_count_once returned it.

    Returns:
        bool: True when the reading is unchanged from `before` or is not a
            finite number; False when it moved, or the read failed. Never
            raises.
    """
    delta = _fill_delta(before, reading)
    return (delta is not None and abs(delta) < _DELTA_EPS) or _read_but_not_a_number(reading)


@dataclass(frozen=True)
class _Rereads:
    """
    What _reread_position read: its last reading, and every re-read it took.

    Attributes:
        last (float | None): The last reading taken: the first reading the
            caller passed in when no re-read was made, otherwise the last
            re-read. None is a failed read.
        taken (tuple[tuple[float, float | None], ...]): Each re-read in the
            order it was taken, as (the pause waited before it in seconds,
            the reading). Empty when the first reading settled things.
    """

    last: float | None
    taken: tuple[tuple[float, float | None], ...]

    def latest_finite(self) -> tuple[float, float, float] | None:
        """
        Give the latest re-read that came back as a finite number.

        Only a re-read counts, never the first reading the caller passed
        in: _execute_one's unclear-leg checks fall back on it when a later
        re-read failed or did not read as a finite number
        (_unclear_leg_reading).

        Returns:
            tuple[float, float, float] | None: (the pause waited just before
                that re-read, all the pauses waited before it since the first
                reading, both in seconds, and its reading), or None when no
                re-read was a finite number.
        """
        waited = 0.0
        latest = None
        for pause, reading in self.taken:
            waited += pause
            if reading is not None and math.isfinite(reading):
                latest = (pause, waited, reading)
        return latest


def _reread_position(
    read: Callable[[], float | None],
    reading: float | None,
    keep_reading: Callable[[float | None], bool],
    *,
    announce: Callable[[float, float | None], None] | None = None,
) -> _Rereads:
    """
    Read a position again, on the ledger-lag schedule, until a reading settles it.

    Kalshi's positions ledger can trail a fill (by about a second when it
    was seen live), so a reading taken straight after an order can show
    the order not yet. While keep_reading says the latest reading settles
    nothing, this waits the next pause of
    config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS (1, 2 and 4 s, so at most
    7 s in all) and reads the position again with `read`. It stops at the
    first reading keep_reading accepts, or after the last pause, and gives
    back that last reading for the caller to judge, with every re-read it
    took. A first reading that keep_reading already accepts is given back at
    once, with no pause. Each caller picks its own rule from what comes back:
    the mapping check and the probe judge the last reading, and
    _execute_one's unclear-leg checks judge it unless it failed or is not a
    finite number while an earlier re-read was one (_unclear_leg_reading).

    It is the one re-read loop of the three checks that judge a buy leg by
    its position change (_confirm_v2_no_mapping and _execute_one's two
    unclear-leg checks, all with _position_unsettled as keep_reading), and of
    the human-run order-path probe, whose buy re-reads use
    _position_unsettled too and whose close, kill and report re-reads stop
    on tests of their own.
    The caller chooses the reader. The mapping check and the unclear NO
    leg's check use the single-shot one (_position_count_once), so that a NO
    leg that may be open and unhedged waits less. The unclear YES leg's
    check uses the retried one (_position_count) although the NO leg is
    unhedged there too if the YES leg did not fill: a failed re-read could
    leave that NO leg open until a person acts, or leave an earlier reading,
    taken while the ledger may still have been behind, to decide whether to
    sell it (see the comment in _execute_legs). The probe's re-reads are
    retried too. Each read takes as long as the reader does, on top of the
    pauses: a single-shot read about 2 minutes when Kalshi's reply stalls,
    and a retried one about 62 s of pauses when every try fails at once, or
    about 13 minutes when every try stalls.

    Args:
        read (Callable[[], float | None]): Reads the position once, as
            _position_count or _position_count_once does.
        reading (float | None): The reading already taken after the order.
        keep_reading (Callable[[float | None], bool]): True for a reading
            that settles nothing and should be read again.
        announce (Callable[[float, float | None], None] | None): Keyword-
            only. Called with the pause and the latest reading just before
            each pause, so the caller can log why it waits. None logs
            nothing.

    Returns:
        _Rereads: The last reading taken (the first one keep_reading
            accepted, or the one after the last pause; None is a failed
            read) and every re-read with the pause before it.
    """
    taken: list[tuple[float, float | None]] = []
    for pause in V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS:
        if not keep_reading(reading):
            break
        if announce is not None:
            announce(pause, reading)
        time.sleep(pause)
        reading = read()
        taken.append((pause, reading))
    return _Rereads(last=reading, taken=tuple(taken))


def _unclear_leg_reading(
    rereads: _Rereads, before: float | None, leg: str,
) -> tuple[float | None, str]:
    """
    Pick the reading an unclear buy leg is judged on: the last one, or the
    latest unchanged re-read when the last one says nothing.

    _execute_one's NO-leg and YES-leg checks judge the last reading
    _reread_position took. When that last reading failed (None) or did not
    read as a finite number, and the latest re-read that was a finite
    number (taken after a pause, never the first reading) read unchanged
    from `before`, they judge that re-read instead, exactly as they would
    judge the last one. So the check calls the leg unfilled only on an
    unchanged reading taken at least one pause (1 s) after the order, the
    evidence a single re-read after 1 s acted on: a re-read that fails, or
    comes back as "nan", after one that read unchanged does not turn that
    reading into a manual review with the NO leg left unhedged. It can act
    where that one re-read could not, when the 1 s reading was not a finite
    number and a later one read unchanged; and a move the order cannot
    explain, seen only on a later re-read, goes to manual review. The loop
    stops at the first reading that moved, so the latest finite re-read
    before a failed or non-finite last one is unchanged; a re-read that is
    not unchanged is never used here, so this never acts on a move the last
    reading did not confirm. With no such re-read the last reading stands,
    and the caller treats it as unknown (manual review). The V2 NO-mapping
    check does not use this: it judges its last reading only.

    Args:
        rereads (_Rereads): What _reread_position read for this leg.
        before (float | None): The leg's position read before its order.
        leg (str): Which leg of which pair, for the log line, e.g. "NO leg
            (BUY NO KX-B) raised for 'Will it rain by June?'".

    Returns:
        tuple[float | None, str]: The reading to judge (the last reading, or
            the latest finite re-read when the last one failed or is not a
            finite number and that re-read is unchanged; None when the last
            read failed and no such re-read exists), and a note for the
            pair's error text: empty when the last reading is judged,
            otherwise "; judged on the re-read 3s after the first reading
            (the last re-read failed)" or the like, so the trade log, the
            run's result file and the dashboard's Run tab show it.
    """
    last = rereads.last
    if last is not None and math.isfinite(last):
        return last, ""
    fallback = rereads.latest_finite()
    if fallback is None:
        return last, ""
    pause, waited, reading = fallback
    if not _position_unsettled(before, reading):
        # Only an unchanged reading may stand in for the last one: anything
        # else leaves the outcome unknown
        return last, ""
    why = ("the last re-read failed" if last is None
           else f"the last re-read was not a finite number: {last}")
    logging.warning(
        "%s: %s, so it is judged on the re-read after the %gs pause, %gs after"
        " the first reading, which read %s",
        leg, why, pause, waited, reading,
    )
    return reading, f"; judged on the re-read {waited:g}s after the first reading ({why})"


def _reread_logger(leg: str, purpose: str) -> Callable[[float, float | None], None]:
    """
    Make the INFO line an unclear buy leg logs before each re-read of its position.

    Args:
        leg (str): Which leg of which pair, e.g. "NO leg (BUY NO KX-B) raised
            for 'Will it rain by June?'".
        purpose (str): What the reading decides, e.g. "before calling it a
            non-fill".

    Returns:
        Callable[[float, float | None], None]: An `announce` for
            _reread_position.
    """
    def announce(pause: float, reading: float | None) -> None:
        """Log why the leg's position is read again, and after what pause."""
        logging.info(
            "%s and %s — reading it again in %gs %s",
            leg,
            ("its position did not read as a finite number"
             if _read_but_not_a_number(reading) else "the ledger reads unchanged"),
            pause, purpose,
        )
    return announce


def _flat_before(before: float | None) -> bool:
    """
    Say whether a market read flat before this pair, or could not be read.

    A reading that is not a finite number (the positions listing sent
    something like "nan") counts as unread (_position_unread). The remedy
    texts treat an unread reading like a flat one, so their words are
    exactly what they are for a pair on a market the account did not hold.

    Args:
        before (float | None): The market's signed position read before this
            pair's first order, or None when that read failed.

    Returns:
        bool: True when the reading is None, not a finite number, or within
            _DELTA_EPS of zero.
    """
    return _position_unread(before) or abs(before) < _DELTA_EPS


def _held_words(position: float | None) -> str:
    """
    Say a signed position in plain words, as the Kalshi UI shows it.

    Kalshi signs a position: NO contracts read negative and YES contracts
    positive. So -30 reads "30 NO contracts" and 12 reads "12 YES contracts",
    the numbers written exactly (config.count_text).

    Args:
        position (float | None): A signed position, or None when it could not
            be read.

    Returns:
        str: "nothing" within _DELTA_EPS of zero; "N NO contracts" or "N YES
            contracts" ("1 NO contract" for one) otherwise; "an unreadable
            position" for None or a reading that is not a finite number.
    """
    if _position_unread(position):
        return "an unreadable position"
    if abs(position) < _DELTA_EPS:
        return "nothing"
    # Cross-module: the count written exactly, never rounded as %g does
    count = count_text(abs(position))
    side = "NO" if position < 0 else "YES"
    return f"{count} {side} {'contract' if count == '1' else 'contracts'}"


def _pre_pair_note(ticker: str, before: float | None) -> str:
    """
    Name what the account held on a ticker before this pair, when it was not zero.

    Kalshi nets every trade on a market into one position, so when the account
    already held a market (an earlier trade's contracts, or the held pair an
    add-on adds to), a person handling this pair's alert must close or restore
    only this pair's contracts there, never the older ones. The alerts that
    name a position this pair may have moved carry this sentence.

    Args:
        ticker (str): The market's ticker.
        before (float | None): Its signed position read before this pair's
            first order, or None when that read failed.

    Returns:
        str: "" when the account held nothing there (or that is not known,
            _flat_before); else a sentence that starts with a space, e.g.
            " Before this pair the account already held 30 NO contracts
            (position -30) on KX-B. Those are not this pair's: close only this
            pair's contracts and leave those alone."
    """
    if _flat_before(before):
        return ""
    return (f" Before this pair the account already held {_held_words(before)}"
            f" (position {count_text(before)}) on {ticker}. Those are not this"
            " pair's: close only this pair's contracts and leave those alone.")


def _restore_remedy(ticker: str, before: float | None) -> str:
    """
    Say what a person should do by hand with a position this pair may have moved.

    With nothing held there before the pair, the remedy is to flatten the
    position. With an earlier holding, closing the position out would close
    those older contracts too, so the remedy is to put it back to what it
    was.

    Args:
        ticker (str): The market's ticker.
        before (float | None): Its signed position read before this pair's
            first order, or None when that read failed.

    Returns:
        str: "flatten this position by hand in the Kalshi UI" when the account
            held nothing there before this pair (or that is not known,
            _flat_before); else, e.g., "put the position on KX-B back to 30 NO
            contracts (-30) by hand in the Kalshi UI (that is what the account
            held there before this pair; do not close it to 0)".
    """
    if _flat_before(before):
        return "flatten this position by hand in the Kalshi UI"
    return (f"put the position on {ticker} back to {_held_words(before)}"
            f" ({count_text(before)}) by hand in the Kalshi UI (that is what the"
            " account held there before this pair; do not close it to 0)")


def _unwind_reply_check(
    outcome: str | BaseException, count: int, reply: Any, client_order_id: str | None,
) -> tuple[Decimal | None, str | None]:
    """
    Read how many NO contracts one unwind order closed, and why not when the
    reply cannot be trusted for it.

    _rollback_no_leg sizes its one follow-up unwind from this count, so every
    check fails closed (no count, and no follow-up):
    - the reply must be the JSON object the POST returned (`reply`), with the
      order object flat or under "order";
    - a `client_order_id` in the reply must be the one this order was sent
      with;
    - the fill count must be readable, with its two fields agreeing
      (_strict_fill_count), and from 0 up to `count`;
    - it must match what _submit_order_v2 made of the reply: the whole count
      for "executed", 0 for "canceled", and strictly between for the error
      it raises on a part fill (_UnclassifiableV2Response);
    - a `status` in the order object must be "executed" for a full fill and
      "canceled" for anything less (_status_doubt: immediate-or-cancel
      leaves nothing resting, so "resting", "pending" or any other value
      means the reply is not what this reader understands).
    The buy legs' reader (_v2_fill_status) uses the same two checks,
    through the same two functions: on a full fill it warns about a count
    field that cannot be read, or a status that does not fit, but still
    refuses two readable fields that disagree, or one that is not a finite
    number (see there).
    `remaining_count` is not checked: what the exchange puts there after an
    immediate-or-cancel order cancels its rest is unverified.

    Args:
        outcome (str | BaseException): What _submit_order_v2 returned
            ("executed" or "canceled"), or the error it raised.
        count (int): How many NO contracts that unwind order asked to close.
        reply (Any): The parsed reply body, or None when the POST returned
            none (it raised first, or was never sent).
        client_order_id (str | None): The client_order_id the order was sent
            with; None when the order body was never built.

    Returns:
        tuple[Decimal | None, str | None]: Contracts closed, from 0 up to
            count (a part fill may be fractional), and None; or None and a
            short plain reason the reply was not trusted ("no reply" when
            there was none). Never raises.
    """
    try:
        if reply is None or client_order_id is None:
            return None, "no reply"
        if not isinstance(reply, dict):
            return None, "the reply is not a JSON object"
        inner = reply.get("order")
        order = inner if isinstance(inner, dict) else reply
        # The reply must be for the order this pair sent
        for obj in (reply, order):
            if "client_order_id" in obj and obj["client_order_id"] != client_order_id:
                return None, (
                    f"its client_order_id {obj['client_order_id']!r} is not the"
                    f" one sent ({client_order_id})"
                )
        # The fill count, only when its two fields do not disagree and every
        # count field present is readable
        fill, doubt = _strict_fill_count(order)
        if fill is None:
            return None, doubt
        if not 0 <= fill <= count:
            return None, f"its fill count {fill} is outside 0 to {count}"
        # What _submit_order_v2 made of the same reply must agree
        if isinstance(outcome, BaseException):
            agrees = isinstance(outcome, _UnclassifiableV2Response) and 0 < fill < count
        else:
            agrees = ((outcome == "executed" and fill == count)
                      or (outcome == "canceled" and fill == 0))
        if not agrees:
            return None, f"its fill count {fill} does not match how the order was read"
        # An order whose status says it is not finished is not counted
        doubt = _status_doubt(order, fill, count)
        if doubt is not None:
            return None, doubt
        return fill, None
    except Exception:
        return None, "the reply could not be read"


def _unwind_reply_fill(
    outcome: str | BaseException, count: int, reply: Any, client_order_id: str | None,
) -> Decimal | None:
    """
    Return how many NO contracts one unwind order closed, when its reply says
    so without contradicting itself (the checks are _unwind_reply_check's).

    Args:
        outcome (str | BaseException): What _submit_order_v2 returned
            ("executed" or "canceled"), or the error it raised.
        count (int): How many NO contracts that unwind order asked to close.
        reply (Any): The parsed reply body, or None when there was none.
        client_order_id (str | None): The client_order_id the order was sent
            with; None when the order body was never built.

    Returns:
        Decimal | None: Contracts closed, from 0 up to count (a part fill may
            be fractional); None when the reply does not say, or contradicts
            itself. Never raises.
    """
    return _unwind_reply_check(outcome, count, reply, client_order_id)[0]


def _unwind_fill_count(
    outcome: str | BaseException, count: int, reply: Any, client_order_id: str | None,
) -> int | None:
    """
    Return how many whole NO contracts one unwind order closed, from its reply.

    _rollback_no_leg sizes its one follow-up unwind from this and from
    nothing else, so it answers only when the reply says it exactly
    (_unwind_reply_fill) and the count is a whole number: a full fill closed
    the whole count, a fill of zero closed none, and a part fill closed what
    its reply's fill count says. Anything else is None, and no follow-up is
    sent: a reply that does not say, or contradicts itself, could hide
    contracts already closed, and a follow-up sized as if they were open
    could then close contracts the account held before this pair.

    Args:
        outcome (str | BaseException): What _submit_order_v2 returned
            ("executed" or "canceled"), or the error it raised.
        count (int): How many NO contracts that unwind order asked to close.
        reply (Any): The parsed reply body, or None when there was none.
        client_order_id (str | None): The client_order_id the order was sent
            with; None when the body was never built.

    Returns:
        int | None: Whole contracts closed, from 0 up to count; None when the
            reply does not say, contradicts itself, or says a part that is
            not a whole number. Never raises.
    """
    fill = _unwind_reply_fill(outcome, count, reply, client_order_id)
    if fill is None or fill != fill.to_integral_value():
        return None
    return int(fill)


def _partial_unwind_counts(fill: Decimal | None, count: int) -> tuple[str, str] | None:
    """
    Return how many NO contracts a part fill closed and how many are still
    open, as plain numbers for the alerts.

    Args:
        fill (Decimal | None): The fill count _unwind_reply_fill read from the
            unwind's reply, or None when it read none.
        count (int): How many NO contracts that unwind order asked to close.

    Returns:
        tuple[str, str] | None: Contracts closed and contracts still open
            ("3", "2.5"), only for a fill strictly between zero and the
            count; None otherwise, or when the subtraction would not be
            exact. Never raises.
    """
    try:
        if fill is None or not 0 < fill < count:
            return None
        # Exact arithmetic only: a count too long to subtract exactly is
        # treated as unknown
        with localcontext() as ctx:
            ctx.traps[Inexact] = True
            still_open = count - fill
            return (
                format(fill.normalize(), "f"),
                format(still_open.normalize(), "f"),
            )
    except Exception:
        return None


@dataclass(frozen=True)
class _UnwindReply:
    """
    What one unwind order's reply says it closed, for _rollback_no_leg.

    Attributes:
        filled (int | None): Whole contracts the order closed, from 0 up to
            its count (_unwind_fill_count); None when the reply does not say,
            contradicts itself, or says a part that is not a whole number.
        part (tuple[str, str] | None): For a part fill its reply counts
            (strictly between 0 and the count, whole or not): contracts closed
            and still open, as plain numbers (_partial_unwind_counts); None
            otherwise.
        error (str | None): One-line description of the error the POST
            raised (api_error_summary), which includes a counted part fill;
            None when the reply was a clean full fill or a fill of zero.
        remaining (str | None): The reply's `remaining_count`, as sent, for
            the log only (its meaning after an immediate-or-cancel cancel is
            unverified, so nothing is sized from it); None when absent.
    """

    filled: int | None
    part: tuple[str, str] | None
    error: str | None
    remaining: str | None = None


def _unwind_reply(
    outcome: str | BaseException, count: int, reply: Any, client_order_id: str | None,
) -> _UnwindReply:
    """
    Sum up one unwind order's outcome and reply for _rollback_no_leg.

    Args:
        outcome (str | BaseException): What _submit_order_v2 returned
            ("executed" or "canceled"), or the error the build or the POST
            raised.
        count (int): How many NO contracts that unwind order asked to close.
        reply (Any): The parsed reply body, or None when there was none.
        client_order_id (str | None): The client_order_id the order was sent
            with; None when the body was never built.

    Returns:
        _UnwindReply: What the reply says the order closed. Never raises.
    """
    # Contracts closed, read only from a reply that does not contradict
    # itself, or why the reply was not trusted for it
    fill, doubt = _unwind_reply_check(outcome, count, reply, client_order_id)
    error = api_error_summary(outcome) if isinstance(outcome, BaseException) else None
    if fill is None and isinstance(reply, dict):
        # The reply came back but says nothing the follow-up could be sized from
        error = f"{error}; {doubt}" if error else f"the unwind's reply was not trusted: {doubt}"
    remaining = None
    if isinstance(reply, dict):
        inner = reply.get("order")
        order = inner if isinstance(inner, dict) else reply
        if order.get("remaining_count") is not None:
            remaining = str(order["remaining_count"])
    return _UnwindReply(
        # Whole contracts closed, only when the reply says exactly
        filled=_unwind_fill_count(outcome, count, reply, client_order_id),
        # Closed and still open, when the reply counts a part fill
        part=_partial_unwind_counts(fill, count),
        # The POST's error, and why the reply was not trusted, if it was not
        error=error,
        remaining=remaining,
    )


def _send_unwind(
    client: Any, no_leg: _Leg, count: int, *, pace: Callable[[], float],
) -> _UnwindReply:
    """
    Send one unwind order for a filled NO leg, once, and read what it closed.

    The order is the reduce-only immediate-or-cancel YES bid at the top of the
    market's grid from _build_rollback_order_v2, for exactly `count`
    contracts. It is sent once, never retried (_submit_order_v2), after one
    place on the write pacer. Only _rollback_no_leg calls it, at most twice
    per pair. Its reply is read by _unwind_reply (through _unwind_fill_count),
    which trusts a count only from a reply that does not contradict itself.

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        no_leg (_Leg): The NO leg being unwound (ticker, shard, grid).
        count (int): Whole contracts this order closes, 1 up to no_leg.count.
        pace (Callable[[], float]): Keyword-only. Called once, right before
            the POST, to wait for its place on the write pacer.

    Returns:
        _UnwindReply: What the reply says the order closed. Never raises: an
            error building, pacing or sending the order is reported in it,
            with no count.
    """
    # The reply the POST returned, kept by _submit_order_v2 for this reader
    replies: list = []
    client_order_id = None
    try:
        # A reduce-only bid at the top of this market's grid, for exactly `count`
        body = _build_rollback_order_v2(no_leg, count)
        client_order_id = body["client_order_id"]
        # Signed, single-shot submission (see _submit_order_v2); a part fill
        # is a normal immediate-or-cancel outcome here, so it is a WARNING
        status = _submit_order_v2(
            client, body, pace=pace, part_fill_ok=True, reply_out=replies,
        )
    except Exception as exc:
        # What the reply, if any, says the order closed
        return _unwind_reply(exc, count, replies[0] if replies else None, client_order_id)
    # What the reply says the order closed
    return _unwind_reply(status, count, replies[0] if replies else None, client_order_id)


def _rollback_no_leg(
    client: Any, spec: TradeSpec, no_leg: _Leg, reason: str, *,
    pace: Callable[[], float] | None = None,
    before: float | None = None,
) -> TradeResult:
    """
    Close a filled NO leg after the YES leg failed, and check that it closed.

    The NO leg (see _ordered_legs) is the only leg that can be left open when
    the YES leg fails. The unwind is a reduce-only immediate-or-cancel YES bid
    at the top of the market's grid (_build_rollback_order_v2), so it buys
    back from every seller whatever the price; the trade was sized so a book
    that held still closes it within ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT.
    Being reduce-only, it cannot open a new position, and its count is this
    pair's NO count, so on a market the account already held (before) it can
    close only this pair's contracts and leaves the older ones as they were.

    At most two unwind orders are sent, each once. The first is for the whole
    NO count. A full fill is "rolled_back". When its reply says it closed only
    part of the count, or none, as a whole number of contracts
    (_unwind_fill_count), the bot waits UNWIND_REMAINDER_PAUSE_SECONDS, for
    sellers who pulled their quotes to come back, and sends exactly one more
    unwind for exactly the rest, which with the first fill never exceeds the
    NO count. A full fill of the rest is "rolled_back"; anything else is
    "rollback_failed", and the CRITICAL and the error text name how many
    contracts the two closed and how many are still open, or "up to" that
    many when the second reply does not say. No third order is ever sent.

    When the first reply does not say what it closed as a whole number (the
    POST raised for any other reason, a fill count that is missing,
    fractional or out of range, or a reply that contradicts itself: a status
    other than a finished order's, another order's client_order_id, or two
    count fields that disagree; see _unwind_fill_count), no second order is
    sent, since one sized as
    if nothing had closed could close contracts the account held before this
    pair: the pair is "rollback_failed" and the CRITICAL names the exact count
    still open when the reply gives a fractional part fill, and says "up to"
    the NO count otherwise. Every CRITICAL, and the warning before the second
    order, names what the account held on the market before this pair, when
    anything (_pre_pair_note), which must stay open.

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        spec (TradeSpec): The trade being unwound; carried into the TradeResult.
        no_leg (_Leg): The first-submitted NO leg whose position must be
            closed — supplies the ticker, count and shard.
        reason (str): The upstream failure that triggered the rollback; recorded
            in the TradeResult error field.
        pace (Callable[[], float] | None): Keyword-only. Waits for the first
            unwind's place on the write pacer (_execute_one passes
            _PairWrites.hedge). None takes the hedge lane
            (_ORDER_WRITE_PACER.acquire_hedge), ahead of writes waiting in
            turn. The second unwind always takes its own place in the hedge
            lane.
        before (float | None): Keyword-only. The NO leg's market's position
            read before this pair's NO order, for the alerts only (the
            unwinds' sizes come only from no_leg.count and the first reply);
            None (the default) or 0 adds nothing to them.

    Returns:
        TradeResult: status="rolled_back" when one unwind, or the two
            together, closed all of this pair's NO contracts;
            status="rollback_failed" otherwise (the error text then ends with
            how many NO contracts are still open, when known).
    """
    total = no_leg.count
    title, ticker = spec.pair.canonical_title, no_leg.market.ticker
    # For the alerts only: what the market held before this pair, which the
    # unwinds never touch (their counts are this pair's)
    held_note = _pre_pair_note(ticker, before)
    # The first unwind, for all of this pair's NO contracts, in the pacer's
    # hedge lane unless the caller hands in the pair's own place
    first = _send_unwind(
        client, no_leg, total,
        pace=pace if pace is not None else _ORDER_WRITE_PACER.acquire_hedge,
    )
    if first.filled == total:
        logging.warning(
            "Rollback executed for '%s' — sold %d NO contracts on %s",
            title, total, ticker,
        )
        return TradeResult(spec=spec, status="rolled_back", error=reason)
    if first.filled is None:
        # The reply does not say what it closed as a whole number: no second
        # order, since its count could not be known
        if first.part is not None:
            closed_text, open_text = first.part
            logging.critical(
                "ROLLBACK FAILED for '%s' — ORPHANED POSITION: the unwind's"
                " response reports it closed %s of the %d NO contracts this"
                " pair bought on %s, so %s of them are still open (an"
                " immediate-or-cancel order leaves nothing resting) — check the"
                " account.%s Manual review required. Error: %s",
                title, closed_text, total, ticker, open_text, held_note, first.error,
            )
            return TradeResult(
                spec=spec, status="rollback_failed",
                error=(
                    f"{reason}; rollback error: {first.error}; {open_text} of"
                    f" {total} NO contracts still open"
                ),
            )
        logging.critical(
            "ROLLBACK FAILED for '%s' — ORPHANED POSITION: up to %d NO contracts"
            " on %s (the unwind can close part of the position before it stops —"
            " check the account).%s Manual review required. Error: %s",
            title, total, ticker, held_note, first.error,
        )
        return TradeResult(
            spec=spec, status="rollback_failed",
            error=f"{reason}; rollback error: {first.error}",
        )

    # The first reply says exactly how many whole contracts it closed, from 0
    # up to one short of the count: one more unwind for exactly the rest
    rest = total - first.filled
    logging.warning(
        "Unwind for '%s' closed %d of the %d NO contracts this pair bought on"
        " %s, so %d are still open (the reply's remaining_count: %s) — sending"
        " one more unwind for those %d in %s s.%s",
        title, first.filled, total, ticker, rest,
        first.remaining if first.remaining is not None else "not sent", rest,
        UNWIND_REMAINDER_PAUSE_SECONDS, held_note,
    )
    # A moment for sellers who pulled their quotes when the NO leg filled to
    # come back; the position stays unhedged meanwhile, so it is short
    time.sleep(UNWIND_REMAINDER_PAUSE_SECONDS)
    # The second and last unwind, with its own place in the hedge lane (the
    # pacer is one place per POST)
    second = _send_unwind(client, no_leg, rest, pace=_ORDER_WRITE_PACER.acquire_hedge)
    if second.filled == rest:
        logging.warning(
            "Rollback executed for '%s' in two orders — sold %d NO contracts on"
            " %s: the first unwind closed %d and the second %d",
            title, total, ticker, first.filled, rest,
        )
        return TradeResult(spec=spec, status="rolled_back", error=reason)
    if second.part is None and second.filled is None:
        # The second reply does not say what it closed
        logging.critical(
            "ROLLBACK FAILED for '%s' — ORPHANED POSITION: the first unwind"
            " closed %d of the %d NO contracts this pair bought on %s; the second,"
            " for the %d left, did not report what it closed, so up to %d of"
            " them are still open (an unwind can close part of the position"
            " before it stops — check the account).%s Manual review required."
            " Error: %s",
            title, first.filled, total, ticker, rest, rest, held_note, second.error,
        )
        return TradeResult(
            spec=spec, status="rollback_failed",
            error=(
                f"{reason}; second unwind error: {second.error}; the first unwind"
                f" closed {first.filled} of {total} NO contracts; up to {rest} of"
                f" {total} NO contracts still open"
            ),
        )
    # The second reply counts what it closed: none, or a part of the rest (a
    # counted part fill comes back as an error only because it is not the
    # whole count, so the alert names the counts, not that error)
    second_text, open_text = second.part if second.part is not None else ("0", str(rest))
    closed_text = format((first.filled + Decimal(second_text)).normalize(), "f")
    logging.critical(
        "ROLLBACK FAILED for '%s' — ORPHANED POSITION: two unwinds closed %s of"
        " the %d NO contracts this pair bought on %s (the first %d, the second"
        " %s of the %d left), so %s of them are still open (an"
        " immediate-or-cancel order leaves nothing resting) — check the"
        " account.%s Manual review required.",
        title, closed_text, total, ticker, first.filled, second_text, rest,
        open_text, held_note,
    )
    return TradeResult(
        spec=spec, status="rollback_failed",
        error=(
            f"{reason}; two unwinds closed {closed_text} of {total}"
            f" NO contracts; {open_text} of {total} NO contracts still open"
        ),
    )


def pre_execution_check(client: Any, portfolio: list, *,
                        settings: LiveSettings | None = None) -> list:
    """
    Re-validate order book prices for all specs concurrently before execution.

    Fetches both order books for each spec in parallel and drops any whose gap
    threshold is no longer met or whose available depth is less than the intended
    contract count, or whose fresh book keeps no level with an edge after the
    fee, or (time-series) whose later book has no YES ask, whose spread tops
    the run's band ceiling, or whose later market's YES asks could not buy the
    NO leg's count back within the unwind's loss cap at the NO price about to
    be sent (DR-80) (scanner.validate_pair_price). This reduces the
    window between price observation and order submission, lowering the chance
    of submitting against a stale price. Each drop is logged once, with its
    reason, by validate_pair_price (or by the exception handler here), and
    validate_pair_price also logs each spec's scanned and fresh leg prices;
    this function adds only a summary count.

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        portfolio (list): List of TradeSpec objects selected by select_portfolio().
        settings (LiveSettings | None): Keyword-only; the run's toggles. None
            reads config.py's (tests and direct calls only: a live run always
            hands the run's, built from the saved live defaults).

    Returns:
        list: Filtered list of TradeSpec objects that still pass the price check.
            May be empty if all pairs' prices moved since the scan.

    Raises:
        ValueError: When settings is None and a config.py toggle is invalid.
    """
    if not portfolio:
        return []

    # One rule for every spec's re-check: the run's LiveSettings, or config.py's
    # for a caller that hands none
    settings = live_settings() if settings is None else settings

    valid = []
    with ThreadPoolExecutor(max_workers=min(TRADER_MAX_WORKERS, len(portfolio))) as pool:
        future_to_spec = {
            # Re-check each spec's books under the run's one LiveSettings
            pool.submit(validate_pair_price, client, spec, settings=settings): spec
            for spec in portfolio
        }
        # Iterate as futures complete so one raising thread does not swallow the others;
        # a raised exception is caught per-spec and the spec is dropped like a False check.
        for future in as_completed(future_to_spec):
            spec = future_to_spec[future]
            try:
                ok = future.result()
            except Exception as exc:
                logging.warning(
                    "Pre-execution check raised for %s — dropping: %s",
                    pair_full_name(spec.pair), api_error_summary(exc),
                )
                continue
            if ok:
                valid.append(spec)
            # A False result was already logged, with its reason, by
            # validate_pair_price — don't log the same drop a second time.
    logging.info(
        "Pre-execution check: %d of %d pair(s) still qualify", len(valid), len(portfolio),
    )
    return valid


def _cents_to_centicents(cents: int) -> int:
    """
    Convert whole cents to CENTICENTS, the transfer endpoint's money unit.

    A centicent is 1/100 of a cent (so $1.00 = 100 cents = 10,000 centicents).
    This is the THIRD money unit in the codebase and it exists in exactly one
    place — the `amount` field of POST config.TRANSFER_PATH:

      * integer CENTS        — balances, MIN_BALANCE_CENTS
      * fixed-point DOLLARS  — the *_dollars API strings (auth._dollar_str_to_cents)
      * integer CENTICENTS   — intra-exchange transfer amounts (here, only here)

    The arithmetic is trivial on purpose; the function exists so the unit
    conversion is NAMED at the one call site that needs it. Never inline the
    factor: a missing ×100 moves 1% of the intended collateral (an unexplained
    insufficient-funds rejection later), and a doubled one moves 100× the
    intended amount out of a shard.

    Args:
        cents (int): Amount in whole cents. >= 0.

    Returns:
        int: The same amount expressed in centicents (cents × 100).
    """
    return cents * 100


def _required_cents_by_shard(portfolio: list) -> dict[int, int]:
    """
    Sum each exchange shard's cash requirement across a selected portfolio.

    Every leg draws its cash from the shard its own market lives on, so the
    market_a leg charges spec.pair.market_a.exchange_index (cost_with_fees_a)
    and the market_b leg charges spec.pair.market_b.exchange_index
    (cost_with_fees_b) — whichever side each buys. TradeSpec.cost_with_fees_a
    / cost_with_fees_b are MARKET costs, not side costs, which is what keeps
    this pairing independent of which side each leg buys. A pair whose legs
    share a shard simply adds both costs to that one shard.

    Args:
        portfolio (list): TradeSpec objects selected for execution. Each must
            carry per-leg cash requirements in cost_with_fees_a / cost_with_fees_b
            (dollars, fee-inclusive — see strategy.TradeSpec).

    Returns:
        dict[int, int]: exchange_index -> required cash in whole cents. Shards
            no leg touches are absent (not zero-filled).
    """
    required: dict[int, int] = {}
    for spec in portfolio:
        for market, cost_dollars in (
            (spec.pair.market_a, spec.cost_with_fees_a),
            (spec.pair.market_b, spec.cost_with_fees_b),
        ):
            # Round up to the cent, as portfolio selection does: an order short
            # of cash by even a fraction of a cent is rejected
            cents = leg_cash_cents(cost_dollars)
            required[market.exchange_index] = required.get(market.exchange_index, 0) + cents
    return required


def _unfunded_shards(required: dict[int, int], available: dict[int, int]) -> set[int]:
    """
    Return the shards whose available balance does not cover their requirement.

    Pure comparison — a shard missing from `available` counts as holding zero,
    which is the safe reading (we never assume money we could not observe).

    Args:
        required (dict[int, int]): exchange_index -> required cents.
        available (dict[int, int]): exchange_index -> observed balance in cents.

    Returns:
        set[int]: exchange_index values still short of cash. Empty when every
            requirement is covered.
    """
    return {shard for shard, need in required.items() if available.get(shard, 0) < need}


def _plan_transfers(
    required_by_shard: dict[int, int], available_by_shard: dict[int, int]
) -> list[tuple[int, int, int]]:
    """
    Plan the shard-to-shard transfers that would fund every shard's requirement.

    PURE function — no I/O, no logging, no clock. Deficit per shard is
    max(0, required - available); surplus is max(0, available - required). Each
    deficit is filled greedily from the largest REMAINING surplus first, which
    minimizes the number of transfers (every transfer is a non-idempotent POST,
    so fewer is strictly better).

    Ordering is fully deterministic so the same balances always produce the same
    plan (and so tests can assert on it): deficits are processed in ascending
    shard-index order, and candidate sources are ranked by remaining surplus
    descending, ties broken by ascending shard index.

    When total surplus is less than total deficit, this plans what IS coverable
    and leaves the rest short rather than failing outright — the caller detects
    the still-unfunded shard(s) from the post-transfer balances and drops only
    the trades that depend on them.

    Args:
        required_by_shard (dict[int, int]): exchange_index -> required cents.
        available_by_shard (dict[int, int]): exchange_index -> available cents.

    Returns:
        list[tuple[int, int, int]]: (source_shard, destination_shard, cents)
            transfers to perform, in execution order. Empty when no shard is
            short, and also when nothing can be moved (no surplus anywhere) —
            so an empty plan alone must NOT be read as "everything is funded".
    """
    deficits = sorted(
        (shard, need - available_by_shard.get(shard, 0))
        for shard, need in required_by_shard.items()
        if need - available_by_shard.get(shard, 0) > 0
    )
    remaining_surplus = {
        shard: avail - required_by_shard.get(shard, 0)
        for shard, avail in available_by_shard.items()
        if avail - required_by_shard.get(shard, 0) > 0
    }

    plan: list[tuple[int, int, int]] = []
    for dest, shortfall in deficits:
        # Re-rank per deficit so "largest remaining surplus first" stays true
        # after earlier deficits have drawn a source down.
        for source in sorted(remaining_surplus, key=lambda s: (-remaining_surplus[s], s)):
            if shortfall <= 0:
                break
            take = min(remaining_surplus[source], shortfall)
            if take <= 0:
                continue
            plan.append((source, dest, take))
            remaining_surplus[source] -= take
            shortfall -= take
    return plan


def _transfers_active(shard_statuses: dict | None, shard: int) -> bool:
    """
    Report whether the exchange says intra-shard transfers are usable on a shard.

    shard_statuses=None means the per-shard breakdown was unavailable (sandbox
    or pre-sharding shape, see scanner.fetch_shard_statuses) — there is nothing
    to gate on, so transfers are attempted and the POST itself is allowed to
    fail loudly if the endpoint is unsupported.

    When a breakdown IS available, a shard missing from it is treated as
    inactive: refusing to move money to or from a shard the exchange did not
    advertise costs us at most a dropped trade, while attempting it risks a
    transfer into a shard whose state we cannot reason about.

    Args:
        shard_statuses (dict | None): scanner.fetch_shard_statuses() output.
        shard (int): exchange_index to check.

    Returns:
        bool: True if a transfer touching this shard may be attempted.
    """
    if shard_statuses is None:
        return True
    return bool((shard_statuses.get(shard) or {}).get("intra_exchange_transfers_active"))


def _spec_shards(spec: TradeSpec) -> set[int]:
    """
    Return the set of exchange shards a single trade's two legs settle against.

    Args:
        spec (TradeSpec): The trade specification.

    Returns:
        set[int]: One element when both legs share a shard, two otherwise.
    """
    return {spec.pair.market_a.exchange_index, spec.pair.market_b.exchange_index}


def _partition_by_funding(portfolio: list, unfunded: set[int]) -> tuple[list, list]:
    """
    Split a portfolio into the trades that are fully funded and those that aren't.

    PURE function. A trade is droppable iff ANY of its legs sits on an unfunded
    shard — both legs must be payable, since a funded NO leg with an unpayable
    YES leg is precisely the unhedged half-fill the whole rollback machinery
    exists to avoid.

    Args:
        portfolio (list): TradeSpec objects selected for execution.
        unfunded (set[int]): exchange_index values still short of cash.

    Returns:
        tuple[list, list]: (kept, dropped), each preserving the input order.
    """
    kept: list = []
    dropped: list = []
    for spec in portfolio:
        (dropped if _spec_shards(spec) & unfunded else kept).append(spec)
    return kept, dropped


def _execute_transfer(client: Any, source: int, dest: int, cents: int) -> str | None:
    """
    Submit one intra-exchange collateral transfer and return its transfer id.

    Deliberately NOT wrapped in api_call_with_retry: the transfer endpoint is
    not idempotent, so retrying an ambiguous failure (a timeout that actually
    landed) would move the money a second time. One attempt, and a failure is
    reported to the caller as "this shard did not get funded".

    The SDK has no generated method for this route, so the request goes through
    _http.signed_request_json — a signed POST with a verbatim JSON body, which
    applies the shared non-2xx -> ApiException + JSON-parse contract and, by
    design, contains NO retry logic of its own. That is exactly the single-shot
    contract this call site needs (the same reason _submit_order_v2 uses it).
    The POST first takes a place in turn on _ORDER_WRITE_PACER.

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        source (int): exchange_index the funds leave.
        dest (int): exchange_index the funds arrive on.
        cents (int): Amount to move, in whole CENTS (converted to the
            endpoint's centicents here — see _cents_to_centicents).

    Returns:
        str | None: The accepted transfer's id, or None when the response
            carried none (the transfer may still have been accepted, so the
            caller must treat this as "in flight", not "failed"). A 2xx whose
            body cannot be parsed (TS-17) — or which parses to something other
            than a JSON object, e.g. a bare string, array, number or null
            (DR-05) — also returns None, for the same reason: the status check
            ran first, so the exchange accepted the transfer and the money has
            moved. Both cases log a MONEY IS IN FLIGHT critical.

    Raises:
        ApiException: On a non-2xx status from the transfer endpoint.
        Exception: Any transport-level error — the transfer's fate is then
            unknown and it is NEVER re-sent.
    """
    # Wait for a place under the account's write limit; the transfer is still sent once
    _ORDER_WRITE_PACER.acquire()
    # Retry-free by design (see docstring): signed_request_json signs the path
    # verbatim, raises ApiException on non-2xx, and never retries.
    try:
        data = signed_request_json(client, "POST", TRANSFER_PATH, body=_transfer_body(source, dest, cents))
    except (JSONDecodeError, TypeError) as exc:
        # _check_and_parse validates the status BEFORE parsing, so a parse
        # failure proves the exchange returned 2xx: the transfer was ACCEPTED
        # and the funds have moved. Letting this propagate would land in
        # ensure_shard_collateral's generic handler, which logs a FAILED POST,
        # skips the settlement poll entirely and suppresses the MONEY IN FLIGHT
        # critical — the worst of both worlds. Returning None routes it into
        # the existing id-less-acceptance path instead. Still single-shot: the
        # request is NOT re-sent (TS-17).
        logging.critical(
            "Transfer POST of $%.2f shard %d→%d was ACCEPTED (2xx) but its response "
            "could not be parsed — MONEY IS IN FLIGHT, CHECK THE ACCOUNT. Treating as "
            "accepted with no transfer_id; NOT re-sent. Parse error: %s",
            cents / 100, source, dest, api_error_summary(exc),
        )
        return None
    if not isinstance(data, dict):
        # Same reasoning as the parse-failure branch above: the status check ran
        # first, so the exchange ACCEPTED the transfer — a body that parses to
        # anything but an object (a string, array, number, boolean or null) is
        # an unrecognised acknowledgement, not a rejection. Letting the
        # AttributeError from .get() propagate reported a FAILED POST, skipped
        # the settlement poll and suppressed this critical (DR-05) — the exact
        # misreport TS-17 fixed, one exception type over. Still single-shot:
        # the request is NOT re-sent.
        logging.critical(
            "Transfer POST of $%.2f shard %d→%d was ACCEPTED (2xx) but its response "
            "was not a JSON object (%s) — MONEY IS IN FLIGHT, CHECK THE ACCOUNT. "
            "Treating as accepted with no transfer_id; NOT re-sent.",
            cents / 100, source, dest, type(data).__name__,
        )
        return None
    return data.get("transfer_id")


def _transfer_body(source: int, dest: int, cents: int) -> dict:
    """
    Build the JSON body for one intra-exchange collateral transfer.

    PURE builder, split out of _execute_transfer so anything that needs to show
    the exact request (the live probe CLI's evidence log) can print the body that is
    actually sent rather than a hand-copied duplicate that could drift.

    Args:
        source (int): exchange_index the funds leave.
        dest (int): exchange_index the funds arrive on.
        cents (int): Amount to move, in whole CENTS.

    Returns:
        dict: The request body for POST config.TRANSFER_PATH.
    """
    return {
        # Both endpoints of an intra-exchange transfer are the trading balance;
        # "event_contract" is Kalshi's name for that collateral pool.
        "source": "event_contract",
        "destination": "event_contract",
        # CENTICENTS (1/100 cent) — NOT cents. See _cents_to_centicents.
        "amount": _cents_to_centicents(cents),
        "source_exchange_shard": source,
        "destination_exchange_shard": dest,
    }


def _await_transfer_settlement(client: Any, required: dict[int, int]) -> dict[int, int]:
    """
    Re-read the per-shard balance until every requirement is covered, or time out.

    Transfers are asynchronous — acceptance is not settlement — so this is the
    only thing that proves the collateral actually arrived. Polls every
    config.TRANSFER_POLL_INTERVAL_SECONDS and gives up after
    config.TRANSFER_SETTLE_TIMEOUT_SECONDS (a time.monotonic deadline, immune to
    wall-clock jumps), returning whatever the last read showed so the caller can
    decide which trades are still fundable.

    The balance read is auth.read_shard_balances — the SINGLE-SHOT variant of
    the shard-aware parse the run's opening balance came from, imported at
    module scope (trader.py already sits BELOW auth.py in the dependency order,
    so no cycle). Single-shot matters here: verify_auth wraps its read in
    api_call_with_retry, whose exponential backoff can hold one call for ~60s
    of sleeps during an outage — which would stretch this "bounded" wait far
    past its deadline, since the monotonic deadline is only checked between
    reads. A failed single read just costs one poll interval instead. Tests
    substitute the reader by monkeypatching trader.read_shard_balances.

    A balance read that raises is treated as "nothing observed" (empty dict) and
    retried until the deadline: it is never treated as success, because
    submitting orders against an unverifiable balance is exactly what this
    function exists to prevent.

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        required (dict[int, int]): exchange_index -> required cents; the loop
            ends as soon as every one of these is covered.

    Returns:
        dict[int, int]: The most recent per-shard balance in cents (possibly
            empty if every read failed).
    """
    deadline = time.monotonic() + TRANSFER_SETTLE_TIMEOUT_SECONDS
    balances: dict[int, int] = {}
    while True:
        try:
            # Single-shot shard-aware read (same parse the run started with);
            # never the retry-wrapped verify_auth — see docstring for why.
            balances = read_shard_balances(client)
        except Exception as exc:
            logging.warning(
                "Balance re-read failed while awaiting transfers: %s",
                api_error_summary(exc),
            )
            balances = {}
        if not _unfunded_shards(required, balances):
            return balances
        if time.monotonic() >= deadline:
            return balances
        time.sleep(TRANSFER_POLL_INTERVAL_SECONDS)


def _transfers_to_check(sent: list, in_flight: list) -> list[str]:
    """
    Name each accepted collateral transfer a person must check, one line each.

    ensure_shard_collateral calls this once its settlement poll has ended. A
    transfer to a shard it was not seen to reach (in_flight) may still be on
    its way; one Kalshi accepted with no transfer ID that did reach its shard
    is named too, since nothing ties the cash that arrived to it. A transfer
    seen to arrive with its ID is not named.

    Args:
        sent (list): Each accepted transfer as (source shard, destination
            shard, cents, transfer ID or None), in the order sent.
        in_flight (list): The destination shards an accepted transfer was not
            seen to reach within config.TRANSFER_SETTLE_TIMEOUT_SECONDS.

    Returns:
        list[str]: One line per transfer to check, e.g. "$14.00 from shard 1
            to shard 0 (transfer ID tr_1), not seen to arrive within 30s";
            empty when there is none.
    """
    lines = []
    for source, dest, cents, transfer_id in sent:
        what = f"${cents / 100:.2f} from shard {source} to shard {dest}"
        if dest in in_flight:
            named = f"transfer ID {transfer_id}" if transfer_id else "no transfer ID"
            lines.append(f"{what} ({named}), not seen to arrive within "
                         f"{TRANSFER_SETTLE_TIMEOUT_SECONDS}s")
        elif not transfer_id:
            # An empty ID names it no better than none
            lines.append(f"{what}, accepted with no transfer ID: the shard's cash "
                         f"arrived, but nothing ties it to this transfer")
    return lines


def ensure_shard_collateral(
    client: Any,
    portfolio: list,
    shard_balances: dict[int, int],
    shard_statuses: dict | None,
    dry_run: bool = False,
    *,
    unconfirmed_out: list | None = None,
) -> list:
    """
    Move cash onto the shards the selected trades will draw from.

    The trades are paid for from the cash on all shards together, but each order
    is paid from its own market's shard. This works out what each shard needs,
    moves cash over from shards with spare cash, and waits, up to a time limit,
    until it arrives. It never aborts the run: a trade with a leg on a shard it
    could not fund is dropped and the rest go ahead. A transfer is sent once and
    never retried, since a resent transfer moves the money twice. A sent transfer
    not seen to arrive in time is logged as CRITICAL, naming its transfer IDs.

    Each transfer a person must check is named in unconfirmed_out, one line
    per transfer (_transfers_to_check): one sent to a shard it was not seen to
    reach in time, and one Kalshi accepted with no transfer ID (its reply named
    none, or could not be read), even when the shard's cash did arrive, since
    nothing then ties that cash to it. main._run_prod then exits
    config.EXIT_TRADES_NEED_ATTENTION (20), so the scheduler and the Run page
    say a person must look.

    Args:
        client (Any): A client made by auth.build_client().
        portfolio (list): The TradeSpec objects selected to trade.
        shard_balances (dict[int, int]): Each shard's cash in cents, read before this run's orders.
        shard_statuses (dict | None): scanner.fetch_shard_statuses() output; None tries every transfer.
        dry_run (bool): When True, log the plan but never send a transfer. Defaults to False.
        unconfirmed_out (list | None): Keyword-only. When given, gets one line
            of text for each transfer a person must check, naming its amount,
            shards and transfer ID: one not seen to reach its shard within
            config.TRANSFER_SETTLE_TIMEOUT_SECONDS, and one accepted with no
            transfer ID. Nothing is added in a dry run, for a transfer refused
            or never sent, or for one seen to arrive with its ID.

    Returns:
        list: The trades whose shards all hold their cash, in input order (possibly
            empty); a dry run returns the portfolio unchanged.
    """
    if not portfolio:
        return []

    # Per-leg cash requirements totalled onto the shard each leg settles against
    required = _required_cents_by_shard(portfolio)
    # An empty plan is ambiguous (nothing needed vs. nothing movable), so the
    # fast path keys off the deficit set itself, not off the plan being empty.
    if not _unfunded_shards(required, shard_balances):
        logging.info(
            "All shards sufficiently funded for %d selected trade(s) — no collateral "
            "transfers needed (required by shard: %s)", len(portfolio), required,
        )
        return portfolio

    # Pure, deterministic greedy plan — no I/O happens until the loop below
    plan = _plan_transfers(required, shard_balances)

    if dry_run:
        for source, dest, cents in plan:
            logging.info(
                "DRY RUN: would transfer $%.2f shard %d→%d", cents / 100, source, dest,
            )
        if not plan:
            logging.info("DRY RUN: shard(s) %s under-funded and no surplus to draw on",
                         sorted(_unfunded_shards(required, shard_balances)))
        return portfolio

    accepted: list[str] = []
    # Cents actually accepted for movement INTO each destination shard — the
    # settle wait must target only these, not the full requirement map: a
    # deficit shard whose transfer was skipped (transfers inactive) or whose
    # POST failed can never settle, and waiting on it would burn the whole
    # timeout and then miscast transfers that DID settle as in-flight.
    accepted_cents: dict[int, int] = {}
    # Each accepted transfer as (source, dest, cents, transfer_id), for naming
    # the ones a person must check once the settlement poll has ended
    sent: list[tuple[int, int, int, Any]] = []
    for source, dest, cents in plan:
        if not _transfers_active(shard_statuses, source) or not _transfers_active(
            shard_statuses, dest
        ):
            logging.warning(
                "Intra-exchange transfers are not active on shard %d and/or %d — NOT "
                "moving $%.2f; trades needing shard %d will be dropped. Move the funds "
                "manually in the Kalshi UI to enable them.",
                source, dest, cents / 100, dest,
            )
            continue
        try:
            # Single attempt by design — see _execute_transfer (non-idempotent).
            transfer_id = _execute_transfer(client, source, dest, cents)
        except Exception as exc:
            logging.error(
                "Collateral transfer of $%.2f from shard %d to shard %d FAILED (not "
                "retried — the endpoint is not idempotent): %s",
                cents / 100, source, dest, api_error_summary(exc),
            )
            continue
        accepted.append(str(transfer_id))
        accepted_cents[dest] = accepted_cents.get(dest, 0) + cents
        sent.append((source, dest, cents, transfer_id))
        logging.info(
            "Collateral transfer accepted: $%.2f shard %d→%d (transfer_id=%s) — "
            "asynchronous, awaiting settlement",
            cents / 100, source, dest, transfer_id,
        )

    # What the accepted transfers can actually deliver per shard — the lesser
    # of its requirement and its prior balance plus the cents moved toward it —
    # so an unfundable shard can't stall the wait. This is also the yardstick
    # the in-flight verdict below is measured against, which is why it is
    # defined for both branches rather than only inside the wait.
    awaitable = {
        dest: min(required[dest], shard_balances.get(dest, 0) + moved)
        for dest, moved in accepted_cents.items()
        if dest in required
    }
    if accepted_cents:
        # Acceptance is not settlement: block (bounded) until a fresh balance
        # read proves the money landed before any order relies on it.
        confirmed = _await_transfer_settlement(client, awaitable)
    else:
        # Nothing moved, so the opening balances are still the truth — don't
        # burn the settle timeout waiting for transfers that were never sent.
        confirmed = shard_balances

    unfunded = _unfunded_shards(required, confirmed)
    # The shards an accepted transfer was not seen to reach (the comment above
    # the CRITICAL below says how that is decided); none when all are funded
    in_flight = sorted(
        s for s in unfunded if confirmed.get(s, 0) < awaitable.get(s, 0)
    )
    if unconfirmed_out is not None:
        # One line per transfer a person must check, whether or not the
        # shards ended up funded
        unconfirmed_out.extend(_transfers_to_check(sent, in_flight))
    if not unfunded:
        logging.info("All shard collateral requirements confirmed funded.")
        return portfolio

    # MONEY IS IN FLIGHT means "an accepted transfer was not OBSERVED to land",
    # and that is decided by the SETTLEMENT OBSERVATION, never by a shard's
    # membership in accepted_cents (DR-65). `awaitable` is exactly what the
    # accepted transfers could deliver, so a confirmed balance at or above it
    # proves the money arrived; such a shard reads short only because the plan
    # could not cover its whole deficit — an ordinary degraded outcome, not an
    # ambiguous one. Keying on membership alone fired the critical on a
    # transfer whose arrival the same log line's own `confirmed` map showed.
    #
    # Known residual: "landed" is inferred from a balance THRESHOLD against
    # this run's opening shard_balances, not from the transfer's own status.
    # An unrelated credit to the deficit shard of at least the accepted cents,
    # arriving inside the poll while the transfer is genuinely stuck, would
    # suppress this critical. The inverse (a debit) only over-reports, which
    # is the safe direction, and the settle wait's success condition already
    # carried the same aliasing.
    if in_flight:
        logging.critical(
            "Collateral transfer(s) did not settle within %ss — MONEY IS IN FLIGHT, "
            "CHECK THE ACCOUNT. transfer_ids=%s; shard(s) still under-funded: %s "
            "(required %s, confirmed %s)",
            TRANSFER_SETTLE_TIMEOUT_SECONDS, accepted, in_flight, required, confirmed,
        )
    # Accepted, OBSERVED to land, and still short. Report only that — the code
    # knows the shard is short but nothing about WHY: a planned leg may have
    # been blocked by inactive transfers, its POST may have raised (which the
    # server could still have accepted, leaving that shard out of
    # accepted_cents entirely), or there may simply have been no surplus left.
    # Asserting a cause here, or asserting the negative "nothing is in flight",
    # would be an affirmative denial the observation does not support — and in
    # the raised-POST case a false one. The shortfall is a normal degraded
    # outcome, so it is a warning rather than a money-in-flight alarm.
    settled_short = sorted(
        s for s in unfunded if s in accepted_cents and s not in set(in_flight)
    )
    if settled_short:
        logging.warning(
            "Collateral transfer(s) to shard(s) %s were OBSERVED to land but did "
            "not cover the full requirement. Shortfall in cents by shard: %s "
            "(required %s, confirmed %s). See any transfer warnings/errors above "
            "for what could not be moved. "
            "Trades needing these shards are dropped below.",
            settled_short,
            {s: required[s] - confirmed.get(s, 0) for s in settled_short},
            {s: required[s] for s in settled_short},
            {s: confirmed.get(s, 0) for s in settled_short},
        )

    # Both legs must be payable — a funded NO leg with an unpayable YES leg is
    # the unhedged half-fill the rollback machinery exists to avoid
    kept, dropped = _partition_by_funding(portfolio, unfunded)
    for spec in dropped:
        logging.warning(
            "Dropping %s — leg shard(s) %s include an under-funded shard %s",
            pair_full_name(spec.pair), sorted(_spec_shards(spec)), sorted(unfunded),
        )
    logging.warning(
        "Collateral funding incomplete: %d of %d selected trade(s) dropped.",
        len(dropped), len(portfolio),
    )
    return kept


def _stop_run_on_v2_mapping_disproof() -> str:
    """
    Set the disproven latch, so no later pair of this process sends anything.

    Called wherever the V2 NO-leg side mapping is found disproven: by the
    mapping check (_confirm_v2_no_mapping) and by an ambiguous NO leg whose
    position moved in a way a NO buy cannot explain (_execute_legs).

    Returns:
        str: A sentence to end the disproof's CRITICAL with, naming the NO
            legs that earlier pairs of this process sent while the mapping
            check could not read the account, or never read it as a finite
            number (_V2_UNCHECKED_NO_LEGS). Those
            pairs went ahead as if the mapping held, so their positions rest
            on the same wrong mapping. A ticker the account already held
            before its pair reads, e.g., "KX-B (held 30 NO contracts before
            that pair)" (_V2_UNCHECKED_BASELINES, in _held_words' words), so a
            person restores that holding rather than closing it. An empty
            string when there are none.
    """
    global _V2_NO_MAPPING_DISPROVEN
    _V2_NO_MAPPING_DISPROVEN = True
    if not _V2_UNCHECKED_NO_LEGS:
        return ""
    named = ", ".join(
        f"{ticker} (held {_held_words(_V2_UNCHECKED_BASELINES[ticker])} before that pair)"
        if ticker in _V2_UNCHECKED_BASELINES else ticker
        for ticker in _V2_UNCHECKED_NO_LEGS
    )
    return (
        " Earlier pairs of this run went ahead after their NO-leg fill could"
        " not be checked, so they rest on the same mapping: check the"
        f" positions on {named} too."
    )


def _note_unchecked_no_leg(ticker: str, before_no: float | None) -> None:
    """
    Record a NO leg that went ahead without its mapping check, for a later disproof.

    Called by _confirm_v2_no_mapping when it cannot read the account after the
    NO fill, or its last re-read there is not a finite number. The ticker
    joins _V2_UNCHECKED_NO_LEGS; when the position read
    before the pair was not flat or unknown (_flat_before) it also goes into
    _V2_UNCHECKED_BASELINES, keeping the first reading (a ticker is traded by
    at most one pair of a run, since select_portfolio never picks one twice).

    Args:
        ticker (str): The NO leg's market's ticker.
        before_no (float | None): That market's position read before the
            pair's NO order. _execute_one never passes None now, since it
            sends no pair whose starting position is unread; None (a failed
            read) is still handled, as flat, for any other caller.
    """
    _V2_UNCHECKED_NO_LEGS.append(ticker)
    if not _flat_before(before_no):
        _V2_UNCHECKED_BASELINES.setdefault(ticker, before_no)


def _confirm_v2_no_mapping(
    client: Any, spec: TradeSpec, no_leg: _Leg, before_no: float | None,
) -> TradeResult | None:
    """
    Check, once per process, that a filled V2 NO buy really opened a NO position.

    _V2_LEG_SIDE sends a NO buy as an `ask` on the YES book. This checks that
    against the account: the NO buy of no_leg.count contracts must change the
    signed position on its market by exactly -no_leg.count. It judges the
    CHANGE from the baseline read before the NO leg was sent, never the
    holding itself, because the account may already hold that market.

    _execute_one calls it after the NO leg filled and before the YES leg is
    sent. After one confirmation (_V2_NO_MAPPING_CONFIRMED) it does nothing
    for the rest of the process, for every market and pair, unless the
    mapping has been disproven (below). Its reads (_position_count_once) are
    single-shot, never retried with backoff, because they happen while the NO
    position is unhedged.

    Outcomes:
      * change of -no_leg.count: confirmed; remember it for the rest of the
        run and go on to the YES leg.
      * change unknown (a read failed, or the last re-read was not a finite
        number, as below): warn and go on without remembering it, so the
        next NO fill checks again. The NO leg's ticker is recorded
        (_V2_UNCHECKED_NO_LEGS), with what that market held before this pair
        when that was not zero (_V2_UNCHECKED_BASELINES), so that if a later
        pair disproves the mapping its CRITICAL names this position and that
        holding too.
      * change of zero, or a reading that is not a finite number (the
        positions listing sent something like "nan"; _read_but_not_a_number):
        read again after each pause in
        config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS (1, 2 and 4 s, so up
        to 7 s), since the ledger can lag behind a fill (about 1 s was seen
        live) and such a reading says nothing about the fill. The first
        reading that moved is judged; a failed re-read is the unknown
        outcome above, and so is a last re-read that is not a finite number,
        which is never taken as a disproof. The schedule and the stopping
        rule are the ones _execute_one's unclear-leg checks use
        (_reread_position, _position_unsettled). A wrong mapping moves
        the position the wrong way rather than not at all, so the wait costs
        no extra wrong-side position while pairs run one at a time; it can
        leave this NO leg unhedged up to 7 s, and only when the ledger lags
        or the listing sends a reading that is not a finite number.
      * any other change, an unchanged last re-read included (a zero that
        survives every re-read, or one after readings that were not finite
        numbers): disproven. Set the disproven latch (_V2_NO_MAPPING_DISPROVEN), so
        _execute_one sends nothing for any later pair of this process, and
        return manual_review: the YES leg is not sent and the NO leg is not
        unwound, since the unwind relies on the same side mapping. The
        CRITICAL log says the rest of the run is stopped, and to stop
        trading and undo the position by hand in the Kalshi UI: flatten it
        when the account held nothing on that market before the pair (or
        that reading is unknown), else put it back to what it held
        (_restore_remedy), since closing it out would close the older
        contracts too.

    If the mapping was already disproven in this process when this runs —
    this pair's NO leg filled after another pair's disproof — nothing is
    read: the pair stops at manual_review with the YES leg unsent and the NO
    leg left in place, as the disproving pair did. The disproven latch is
    checked before the confirmed one, so a disproof always wins.

    execute_trades runs pairs one at a time until this check confirms or
    disproves the mapping, so while it does no two pairs reach the check
    together. After its time budget, or for a caller running _execute_one
    concurrently some other way, two pairs can: that only costs an extra
    read, and each pair still stops on its own evidence or on the latch.

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        spec (TradeSpec): The trade whose NO leg just filled; used only for
            the manual_review TradeResult.
        no_leg (_Leg): The NO leg from _ordered_legs: its market's ticker is
            read and no_leg.count is the expected change.
        before_no (float | None): The NO leg's market's position read before
            the NO leg was sent. None (a failed read) makes no change
            knowable, so the check goes on without remembering a result;
            _execute_one never passes None, since it sends nothing when a
            starting position is unread.

    Returns:
        TradeResult | None: None to go on to the YES leg (confirmed, already
            confirmed, or not checkable); a status="manual_review"
            TradeResult when the mapping was disproven, by this pair or
            earlier in this process.
    """
    global _V2_NO_MAPPING_CONFIRMED
    ticker = no_leg.market.ticker
    if _V2_NO_MAPPING_DISPROVEN:
        # Another pair already disproved the mapping and this pair's NO leg
        # filled anyway (it was past _execute_one's stop when the latch was
        # set). Treat it like the disproving pair: its YES leg and any unwind
        # would rest on the same disproven mapping.
        # Held before this pair: name what to restore, since flattening
        # would close those older contracts too
        remedy = (
            "A human must flatten this account position too."
            if _flat_before(before_no)
            else f"A human must {_restore_remedy(ticker, before_no)}."
        )
        logging.critical(
            "V2 NO leg on %s filled after the NO-leg mapping was disproven"
            " earlier in this run — NOT submitting the YES leg and NOT"
            " auto-unwinding. %s",
            ticker, remedy,
        )
        return TradeResult(
            spec=spec, status="manual_review",
            error=(
                f"V2 NO-leg mapping disproven earlier in this run; NO leg on"
                f" {ticker} filled, YES leg not submitted and NO leg not unwound"
            ),
        )
    if _V2_NO_MAPPING_CONFIRMED:
        return None
    # Ground truth for the mapping: how the account's own signed position
    # MOVED across the fill. Single-shot on purpose — see the docstring.
    after = _position_count_once(client, ticker)
    delta = _fill_delta(before_no, after)
    # A reading that came back as something that is not a finite number
    # (Kalshi sent "nan" or an infinity) gives an unknown change (delta
    # None), but unlike a failed read it is read again below, as an unchanged
    # one is
    after_not_a_number = _read_but_not_a_number(after)
    if delta is None and not after_not_a_number:
        logging.warning(
            "Could not verify the V2 NO-leg position delta on %s — proceeding"
            " unlatched; the NO-leg fill itself was confirmed by the order"
            " response, and the check re-arms on the next V2 NO fill",
            ticker,
        )
        # Named in the CRITICAL if a later pair disproves the mapping
        _note_unchecked_no_leg(ticker, before_no)
        return None
    if _position_unsettled(before_no, after):
        # A delta of exactly zero right after a confirmed fill is ambiguous:
        # genuine disproof MOVES the position (the wrong way), while an
        # unchanged ledger can simply be read-after-write lag. Re-reading
        # after each pause in turn separates the two — without it, ledger
        # lag would falsely stop the run with this pair's real NO leg
        # unhedged. A reading that is not a finite number says nothing either
        # way, so it is read again the same way. Stops at the first re-read
        # that moved or failed; otherwise the last re-read decides.
        # Single-shot re-reads, on the schedule and rule every buy-leg check
        # shares. Unlike the unclear-leg checks, this check judges its last
        # reading only, so a failed or non-finite last re-read is unknown.
        after = _reread_position(
            lambda: _position_count_once(client, ticker), after,
            lambda reading: _position_unsettled(before_no, reading),
        ).last
        delta = _fill_delta(before_no, after)
        after_not_a_number = _read_but_not_a_number(after)
        if delta is None and not after_not_a_number:
            logging.warning(
                "V2 NO-leg re-read failed on %s — proceeding unlatched; the"
                " check re-arms on the next fill",
                ticker,
            )
            _note_unchecked_no_leg(ticker, before_no)
            return None
        if after_not_a_number:
            # The last re-read came back as something that is not a finite
            # number: the change is unknown, never a disproof
            logging.warning(
                "V2 NO-leg position on %s did not read as a finite number on"
                " the last re-read — proceeding unlatched; the NO-leg fill"
                " itself was confirmed by the order response, and the check"
                " re-arms on the next V2 NO fill",
                ticker,
            )
            _note_unchecked_no_leg(ticker, before_no)
            return None
    if abs(delta + no_leg.count) < _DELTA_EPS:
        _V2_NO_MAPPING_CONFIRMED = True
        logging.info(
            "V2 NO-leg mapping confirmed live: the NO buy moved the position on"
            " %s by %s (our %d NO buy, short-YES by Kalshi's signed convention)"
            " — not re-checked this process",
            ticker, delta, no_leg.count,
        )
        return None
    # Latch before logging, so no later pair of this process sends anything
    unchecked = _stop_run_on_v2_mapping_disproof()
    logging.critical(
        "V2 NO-LEG MAPPING DISPROVEN on %s — the NO leg's ask did not open NO"
        " exposure: expected a position delta of %d, got %s. NOT submitting the"
        " YES leg and NOT auto-unwinding (the unwind is a bid resting on the"
        " same disproven hypothesis, so it could double the error). The rest"
        " of this run is stopped: no later pair sends any order. Stop"
        " trading until this is understood (stop the scheduler daemon if it is"
        " running, and do not run main.py --mode prod; if the defaults server"
        " is running, stop it with Ctrl-C in the terminal running"
        " ./start_dashboard.sh or python3 -m kalshi_betting.defaults_server,"
        " and do not press Confirm and trade), and %s; there is no other order"
        " path to fall back on.%s",
        ticker, -no_leg.count, delta, _restore_remedy(ticker, before_no), unchecked,
    )
    return TradeResult(
        spec=spec, status="manual_review",
        error=(
            f"V2 NO-leg mapping disproven: position delta {delta} after the"
            f" NO-leg fill on {ticker}, expected {-no_leg.count}; YES leg not"
            f" submitted and NO leg not unwound"
        ),
    )


def _add_on_mismatch(spec: TradeSpec, no_leg: _Leg, yes_leg: _Leg,
                     before_no: float | None, before_yes: float | None) -> str | None:
    """
    Say why an add-on must not be sent, or None when it may (or adds to nothing).

    An add-on is a pair that adds to what the account already holds
    (scanner.pair_held): an exact held pair, or a lone held leg whose partner
    has paid out. On each held market it may buy only the side held there
    (NO on the ticker held NO, YES on the ticker held YES), and only while
    that market still holds exactly the held count (-count on a NO market,
    +count on a YES market), read just before the NO leg is sent. Beside a
    lone leg, the other market is new and must still hold nothing. A
    position that could not be read, or that did not read as a finite number
    (the positions listing sent something like "nan"), counts as changed
    (_execute_one refuses such a pair before calling this). An ordinary pair
    (pair_held is None) is never refused here.

    Args:
        spec (TradeSpec): The trade about to be sent; its pair says which held
            pair, if any, it adds to.
        no_leg (_Leg): Its NO leg (_ordered_legs).
        yes_leg (_Leg): Its YES leg.
        before_no (float | None): The NO leg's market's position read just
            now, or None when the read failed.
        before_yes (float | None): The YES leg's market's position, likewise.

    Returns:
        str | None: A short reason, such as "the account does not hold NO on
            KX-B", "KX-B now holds 20 NO contracts; the held pair had 30 NO
            contracts" or "the position on KX-A could not be read"; None when
            the pair may be sent.
    """
    # Cross-module: the held pair this trade adds to, read by type
    held = pair_held(spec.pair)
    if held is None:
        return None
    held_sides = dict(held.sides)
    for leg in (no_leg, yes_leg):
        # Beside a lone leg, one market is new and holds no side
        if held.lone and leg.market.ticker not in held_sides:
            continue
        if held_sides.get(leg.market.ticker) != leg.side:
            return f"the account does not hold {leg.side.upper()} on {leg.market.ticker}"
    # A lone leg's own market must be one of the two bought
    if not held_sides.keys() & {no_leg.market.ticker, yes_leg.market.ticker}:
        return f"the pair does not buy the held market {held.sides[0][0]}"
    # What each market must still hold: NO contracts read negative, and a new
    # market beside a lone leg nothing. A reading that is not a finite number
    # compares unequal to nothing, so it is refused here as unread rather
    # than let through by the test below
    for leg, before in ((no_leg, before_no), (yes_leg, before_yes)):
        if leg.market.ticker in held_sides:
            expected = -held.count if leg.side == "no" else held.count
        else:
            expected = 0.0
        if _position_unread(before):
            return f"the position on {leg.market.ticker} could not be read"
        if abs(before - expected) >= _DELTA_EPS:
            if leg.market.ticker not in held_sides:
                return (f"{leg.market.ticker} now holds {_held_words(before)};"
                        " it was not held")
            return (f"{leg.market.ticker} now holds {_held_words(before)};"
                    f" the held pair had {_held_words(expected)}")
    return None


def _unread_start_refusal(spec: TradeSpec, ticker: str) -> TradeResult:
    """
    End a pair, unsent, whose starting position on one market could not be read.

    _execute_legs calls it when a starting read failed or did not give a
    finite number (_position_unread), before anything is sent and before any
    place on the write pacer is taken. It logs one WARNING, after the failed
    read's own "Position lookup failed" WARNING when the read raised, or
    after _read_position's WARNING naming the value the reply gave when the
    reading was not a finite number.

    Args:
        spec (TradeSpec): The pair that is not sent.
        ticker (str): The market whose position could not be read.

    Returns:
        TradeResult: status "failed", error "not sent: the position on
            <ticker> could not be read before the pair; nothing submitted".
    """
    logging.warning(
        "Not sending '%s' (A=%s B=%s): the position on %s could not be read"
        " before the pair. Nothing was sent.",
        spec.pair.canonical_title, spec.pair.market_a.ticker,
        spec.pair.market_b.ticker, ticker,
    )
    return TradeResult(
        spec=spec, status="failed",
        error=(f"not sent: the position on {ticker} could not be read before the"
               " pair; nothing submitted"),
    )


def _execute_one(client: Any, spec: TradeSpec) -> TradeResult:
    """
    Send one pair's two orders, undoing the first if the second fails.

    Gets the NO leg and YES leg from _ordered_legs, sends the NO leg
    (fill_or_kill), then, if it filled, the YES leg (fill_or_kill). If the
    YES leg does not fill, it unwinds the NO leg with _rollback_no_leg, which
    checks that the unwind closed it. Every order goes through
    _submit_order_v2. A spec of any pair type but time-series raises
    ValueError at _ordered_legs, before any position is read or any order is
    built.

    A "canceled" reply (including Kalshi's 409 kill) means the order did not
    fill. An exception is uncertain — the order may have filled before a
    timeout — so the outcome is judged by how the account's position on that
    ticker CHANGED from the baselines read for both tickers before the NO
    leg was sent. Reading both first keeps retried reads out of the gap
    between the NO fill and the YES order, while the NO position is
    unhedged. A change of zero is read again after each pause of
    config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS (1, 2 and 4 s), because the
    ledger can lag behind a fill (DR-63/DR-64): the first reading that moved
    decides, and otherwise the reading after the last pause does
    (_reread_position). A reading that comes back as something that is not a
    finite number (the positions listing sent "nan" or an infinity) says no
    more about the order than an unchanged one, so it is read again the same
    way; a failed read is not read again. When the re-reads end on a failed
    read or on one that is not a finite number, the latest re-read that was
    a finite number decides instead, as the last one would have
    (_unclear_leg_reading, which logs it); the first reading never stands in
    for one. The NO leg's re-reads are
    single-shot (_position_count_once), so its unhedged wait is at most 7 s
    of pauses plus the reads. The YES leg's are retried, since a failed
    re-read could leave the NO leg open until a person acts, or make the bot
    sell it while it hedges a YES leg that did fill; each can spend about
    62 s in pauses, or about 13 minutes when Kalshi's replies stall.

    Both starting positions must be read: when either read fails or does not
    give a finite number (_position_unread), nothing is sent and the pair is
    "failed", "not sent: the position on KX-B could not be read before the
    pair; nothing submitted" (_unread_start_refusal), since an unclear
    outcome could then never be judged. The NO leg's market is read and
    checked first, so when it is unread the YES leg's market is not read at
    all. This comes before the add-on check below and before any place on
    the write pacer is taken.

    A pair that adds to a held pair or a lone held leg (scanner.pair_held) is
    checked after those two reads and before anything is sent
    (_add_on_mismatch): unless each held market is bought on its held side
    and still reads the held count (and a new market beside a lone leg reads
    nothing), nothing is sent and the pair is "failed", "not sent:
    this does not match the held pair it adds to (...)". An ordinary pair is
    never refused there.

    NO leg uncertain: zero change on the reading judged (the last re-read,
    or the latest finite re-read when the last failed or was not a finite
    number) → "failed"; exactly -no_leg.count (a held NO reads negative) →
    unwind; anything else, a failed read or a reading not a finite number
    with no finite re-read before it included → "manual_review" with no
    order sent, since an unwind could close a holding this order does not
    own. A pair judged on an earlier re-read says so in its error text
    ("; judged on the re-read 3s after the first reading (the last re-read
    failed)"). Every unwind is this pair's NO count, so on a market the
    account already held it leaves the older contracts as they were, and every alert about such a market names what it held
    before the pair (_pre_pair_note, _restore_remedy).

    YES leg uncertain: exactly +yes_leg.count → "executed"; zero on the
    reading judged (the last re-read, or the latest finite re-read when the
    last failed or was not a finite number, said so in the error text) →
    unwind the NO leg; anything else, including a failed read or a reading
    not a finite number with no finite re-read before it → "manual_review"
    with no order sent, since an unwind could undo a real fill.

    On the first NO fill of the process, _confirm_v2_no_mapping checks the
    NO leg's position change; if that disproves the side mapping, the pair
    stops at "manual_review" before the YES leg is sent. While the mapping
    is unconfirmed, an uncertain NO leg whose position made a known change
    other than 0 or -no_leg.count also counts as a disproof (a wrong mapping
    moves it by +no_leg.count); a reading that is not a finite number is no
    known change.

    Once the mapping has been disproven in this process
    (_V2_NO_MAPPING_DISPROVEN), a pair is stopped first of all, before any
    position is read or any order is built: status "failed", because
    nothing was sent and there is nothing to unwind. The check sits at the
    top rather than just before the NO leg's POST because execute_trades
    runs pairs one at a time until the mapping is settled, so while it does
    no pair can be between the two points when the latch is set; checking
    first also spares each stopped pair its two baseline reads. A pair
    already past this check when another pair sets the latch — possible only
    after execute_trades' time budget
    (config.V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS), or for a caller that
    runs pairs concurrently some other way — still sends its NO leg; if it
    fills, the pair stops at manual_review before its YES leg (see
    _confirm_v2_no_mapping).

    The pair's pacer places come from one _PairWrites: the NO leg waits for
    two tokens and keeps one for the YES leg, and an unwind takes the hedge
    lane ahead of waiting NO legs. An unsent held place is returned as soon
    as the NO leg's POST raises, or when the pair ends. Whether the pair sent
    anything is read off those places when it ends (_PairWrites.sent), never
    set by the path that ended it, so a pair that returns before its first
    order reads as having sent nothing, whichever check returned it; one that
    raises is recorded by execute_trades as sent, since what it sent is
    unknown.

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        spec (TradeSpec): The trade specification to execute.

    Returns:
        TradeResult: status "executed", "failed" (including a pair stopped,
            with nothing sent, because the V2 NO-leg mapping was disproven
            earlier in this process, because a starting position could not
            be read, or because it is an add-on that no longer matched the
            held pair it adds to), "rolled_back", "rollback_failed" or
            "manual_review" (see reporter.TradeResult). Its sent is True
            once the pair took a place on the write pacer for an order (one
            whose POST raised included), False when it sent nothing.

    Raises:
        ValueError: For a spec whose pair type is not "time_series"
            (_ordered_legs), with nothing read or sent; execute_trades
            records the pair as manual_review.
    """
    # However the pair ends, an unsent held place goes back to the pacer
    writes = _PairWrites(_ORDER_WRITE_PACER)
    try:
        result = _execute_legs(client, spec, writes)
    finally:
        writes.close()
    # Whether the pair sent anything comes from its pacer places, which every
    # order takes just before it is sent, never from the path that ended it,
    # so a pair stopped before its first order always reads "not sent"
    result.sent = writes.sent
    return result


def _execute_legs(client: Any, spec: TradeSpec, writes: _PairWrites) -> TradeResult:
    """
    The body of _execute_one (see its docstring for every path).

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        spec (TradeSpec): The trade specification to execute.
        writes (_PairWrites): The pair's pacer places: writes.opening for the
            NO leg, writes.hedge for the YES leg and any unwind.

    Returns:
        TradeResult: As _execute_one.
    """
    # Once a pair has disproven the V2 NO-leg mapping, nothing else is sent in
    # this process: stop before any position read or order build, so the stop
    # costs no API call. Nothing was sent, so "failed" (nothing to unwind);
    # the run still exits EXIT_TRADES_NEED_ATTENTION through the disproving
    # pair's own manual_review result.
    if _V2_NO_MAPPING_DISPROVEN:
        logging.warning(
            "Not sending '%s' (A=%s B=%s) — the V2 NO-leg mapping was disproven"
            " earlier in this run; nothing submitted",
            spec.pair.canonical_title, spec.pair.market_a.ticker,
            spec.pair.market_b.ticker,
        )
        return TradeResult(
            spec=spec, status="failed",
            error=(
                "NO leg not sent: V2 NO-leg mapping disproven earlier in this"
                " run; nothing submitted"
            ),
        )

    # Submission order is resolved in exactly one place (_ordered_legs): the
    # NO leg is always first and is the leg the rollback unwinds.
    no_leg, yes_leg = _ordered_legs(spec)
    order_no  = _build_no_order_v2(no_leg)
    order_yes = _build_yes_order_v2(yes_leg)

    # Read both tickers' positions BEFORE sending anything, so an uncertain
    # outcome is judged by how the position changed, and so no retried read
    # sits between a confirmed NO fill and the YES order. The single-shot
    # reads are _confirm_v2_no_mapping's check (until the run's first
    # confirmation; up to three more reads over 7 s when the ledger reads
    # unchanged or not as a finite number) and the NO leg's re-read after a
    # zero change or a reading that is not a finite number (DR-64, SW-06).
    # The YES leg has no pacer wait either: it uses the place the NO leg held
    # for it (see _PairWrites).
    # Send nothing unless both starting positions were read: an unclear order
    # outcome is judged by how the position changed from them, which an
    # unread one would leave unknowable. Each is refused as soon as it is
    # read, so an unread NO-leg start costs no YES-leg read (about a minute of
    # retries in an outage). No pacer place has been taken yet.
    before_no = _position_count(client, no_leg.market.ticker)
    if _position_unread(before_no):
        return _unread_start_refusal(spec, no_leg.market.ticker)
    before_yes = _position_count(client, yes_leg.market.ticker)
    if _position_unread(before_yes):
        return _unread_start_refusal(spec, yes_leg.market.ticker)

    # An add-on buys only the pair it adds to: the NO leg on the market held
    # NO, the YES leg on the market held YES, and each market still holding
    # what the run read at its start. Anything else sends nothing; an
    # ordinary pair is never refused here
    mismatch = _add_on_mismatch(spec, no_leg, yes_leg, before_no, before_yes)
    if mismatch is not None:
        logging.warning(
            "Not sending '%s' (A=%s B=%s): it adds to a pair the account holds,"
            " but %s. Nothing was sent.",
            spec.pair.canonical_title, spec.pair.market_a.ticker,
            spec.pair.market_b.ticker, mismatch,
        )
        return TradeResult(
            spec=spec, status="failed",
            error=(f"not sent: this does not match the held pair it adds to"
                   f" ({mismatch}); nothing submitted"),
        )

    # Submit the NO leg (single-shot; see _submit_order_v2)
    no_leg_error: str | None = None
    try:
        # Waits for two free tokens and holds the second for the YES leg
        status_no = _submit_order_v2(client, order_no, pace=writes.opening)
        if status_no != "executed":
            # FoK rejection is a confirmed non-fill — safe to walk away
            logging.info(
                "NO leg (%s) not filled (status=%s) — aborting pair",
                no_leg.label, status_no,
            )
            return TradeResult(
                spec=spec, status="failed",
                error=f"NO leg FoK not filled: status={status_no}",
            )
    except Exception as e:
        # One-line description of the error, for the logs and TradeResult.error
        no_leg_error = api_error_summary(e)

    # Disambiguation runs OUTSIDE the except block (mirroring the YES leg
    # below) so the position lookup is not executed while the NO leg's
    # exception is still the active one: anything raised in there would
    # inherit it as __context__, and api_call_with_retry walks that chain — a
    # fatal lookup error would be misread as transient and retried through the
    # full backoff schedule (~62s) before this already-urgent decision could
    # be made.
    if no_leg_error is not None:
        # The YES leg is never sent on this path and the reads below can take a
        # minute, so return the held place now rather than block other pairs
        writes.close()
        # Ambiguous: the order may have filled before the exception (e.g. a
        # timeout after the fill). Attribute by delta against the baseline.
        after_no = _position_count(client, no_leg.market.ticker)
        # Read again before deciding, while the reading is unchanged or came
        # back as something that is not a finite number (Kalshi sent "nan" or
        # an infinity), since neither says whether the NO leg filled: after
        # each pause of config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS (1, 2
        # and 4 s), stopping at the first reading that moved. A failed read
        # (None) is not read again: it is the unknown outcome below.
        #
        # A zero delta is only a CONFIRMED non-fill once the ledger has had a
        # chance to catch up (DR-64). A transport error can be raised
        # milliseconds after the exchange processed — and FILLED — the order,
        # and the positions ledger is read-after-write lagged, so an unmoved
        # reading is ambiguous exactly as it is in _confirm_v2_no_mapping,
        # which waits on the same schedule. Without the re-reads the run
        # walked away reporting "failed — nothing to unwind" while a
        # full-size, UNHEDGED NO position was open, and no status in the
        # EXIT_TRADES_NEED_ATTENTION set escalated it.
        #
        # The re-reads are _position_count_once — SINGLE-SHOT. This is the
        # unhedged window: the YES leg has not been submitted, so if the NO
        # leg did fill the account is one-sided while we wait (up to 7 s of
        # pauses plus the reads), and api_call_with_retry can hold one call
        # for ~62s of backoff. The first read above stays retried.
        leg = f"NO leg ({no_leg.label}) raised for '{spec.pair.canonical_title}'"
        rereads = _reread_position(
            lambda: _position_count_once(client, no_leg.market.ticker), after_no,
            lambda reading: _position_unsettled(before_no, reading),
            announce=_reread_logger(leg, "before calling it a non-fill"),
        )
        # The last reading decides, unless it failed or is not a finite number
        # while the latest finite re-read before it read unchanged: then that
        # re-read decides, so a passing error on a later re-read (a 429, say)
        # does not turn an unchanged reading into a manual review. The note
        # saying so goes into the pair's error text.
        after_no, judged_note = _unclear_leg_reading(rereads, before_no, leg)
        no_leg_error = f"{no_leg_error}{judged_note}"
        # A failed read, or one not a finite number, with no finite re-read
        # before it leaves delta None: the unknown outcome below
        delta = _fill_delta(before_no, after_no)
        if delta is not None and abs(delta) < _DELTA_EPS:
            # Confirmed non-fill: the position still had not moved on the
            # reading judged (the last one, or the latest finite re-read when
            # the last failed), and every one before it was unchanged too or
            # not a finite number
            logging.error(
                "NO leg (%s) submission failed for '%s' (position unchanged —"
                " no fill): %s",
                no_leg.label, spec.pair.canonical_title, no_leg_error,
            )
            return TradeResult(
                spec=spec, status="failed", error=f"NO leg error: {no_leg_error}",
            )
        if delta is not None and abs(delta + no_leg.count) < _DELTA_EPS:
            # Moved by exactly -no_leg.count: our NO buy filled (NO contracts
            # are negative by Kalshi convention). Unwind the now-unhedged leg.
            logging.error(
                "NO leg (%s) raised for '%s' but position moved by %s (our %d"
                " NO buy) — unwinding: %s",
                no_leg.label, spec.pair.canonical_title, delta, no_leg.count,
                no_leg_error,
            )
            return _rollback_no_leg(
                client, spec, no_leg, f"NO leg ambiguous error: {no_leg_error}",
                pace=writes.hedge, before=before_no,
            )
        # Unknown or unexplained change (e.g. an unrelated trade landed in
        # between): send nothing, since an unwind could close a holding this
        # order does not own.
        #
        # A KNOWN change of anything but 0 or -no_leg.count is also what a
        # wrong side mapping makes (an ask that opened YES moves it by
        # +count). While the mapping is not yet confirmed in this process,
        # treat it as a disproof and stop the rest of the run, exactly as the
        # mapping check does: otherwise every later pair whose NO POST also
        # raised would open another wrong-side position without the check
        # ever running. If the change was an unrelated trade, the cost is only
        # the run's remaining trades. An unknown change (delta None: a failed
        # read, or a reading not a finite number, with no finite re-read
        # before it) is no evidence about the mapping, so it never stops the
        # run.
        stops_run = delta is not None and not _V2_NO_MAPPING_CONFIRMED
        stop_note = ""
        if stops_run:
            stop_note = (
                " The V2 NO-leg mapping is not yet confirmed in this process and"
                " a NO buy cannot move the position this way, so the mapping is"
                " treated as disproven: the rest of this run is stopped and no"
                " later pair sends any order. Stop the bot and "
                + _restore_remedy(no_leg.market.ticker, before_no) + "."
                " To stop the bot, stop the scheduler daemon if it is running,"
                " and do not run main.py --mode prod; if the defaults server is"
                " running, stop it with Ctrl-C in the terminal running"
                " ./start_dashboard.sh or python3 -m kalshi_betting.defaults_server,"
                " and do not press Confirm and trade."
                + _stop_run_on_v2_mapping_disproof()
            )
        logging.critical(
            "NO leg (%s) raised for '%s' and the fill could NOT be attributed"
            " (position delta=%s, expected 0 or %d) — NOT unwinding, since a"
            " reduce-only unwind of a position this order may not own could"
            " close an unrelated holding.%s Manual review required: %s%s",
            no_leg.label, spec.pair.canonical_title, delta, -no_leg.count,
            _pre_pair_note(no_leg.market.ticker, before_no), no_leg_error, stop_note,
        )
        error = f"NO leg ambiguous, delta={delta}: {no_leg_error}"
        if stops_run:
            error += "; V2 NO-leg mapping treated as disproven, rest of run stopped"
        return TradeResult(spec=spec, status="manual_review", error=error)

    # The NO leg is now a confirmed fill. On the process's first NO fill,
    # check that it really opened a NO position (_confirm_v2_no_mapping); if
    # not, stop here rather than hedge or unwind a position we do not hold.
    # This must run after the NO-leg outcome is settled and before the YES
    # leg is sent, and it judges the change from the NO baseline.
    backstop = _confirm_v2_no_mapping(client, spec, no_leg, before_no)
    if backstop is not None:
        return backstop

    # Submit the YES leg (single-shot); its baseline was read above
    yes_leg_error: str | None = None
    yes_leg_ambiguous = False
    try:
        # Sent on the place the NO leg held for it: no pacer wait
        status_yes = _submit_order_v2(client, order_yes, pace=writes.hedge)
        if status_yes != "executed":
            yes_leg_error = f"YES leg FoK not filled: status={status_yes}"
    except Exception as e:
        # One-line description of the error
        yes_leg_error = f"YES leg error: {api_error_summary(e)}"
        yes_leg_ambiguous = True

    if yes_leg_error:
        if yes_leg_ambiguous:
            # The exception may have arrived after the fill — attribute by
            # delta before rolling the NO leg back, or we'd reverse a completed
            # hedge.
            after_yes = _position_count(client, yes_leg.market.ticker)
            # Read again before deciding, while the reading is unchanged or
            # came back as something that is not a finite number (Kalshi sent
            # "nan" or an infinity), since neither says whether the YES leg
            # filled: after each pause of
            # config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS (1, 2 and 4 s),
            # stopping at the first reading that moved. A failed read (None)
            # is not read again: it goes straight to manual review below.
            #
            # A zero delta is only a CONFIRMED non-fill once the ledger has
            # had a chance to catch up (DR-63). The YES leg's POST can reach
            # the exchange and FILL milliseconds before the client sees a
            # transport error, and the positions ledger is read-after-write
            # lagged — so an unmoved first reading looked identical to a clean
            # non-fill and sent the reduce-only unwind of a NO leg that was,
            # in truth, hedging a real YES fill. That sold the hedge, left a
            # full-size naked YES position open, and reported it as
            # "rolled_back", which means this pair's NO contracts were sold
            # back and nothing of it is open.
            #
            # These re-reads are retried (_position_count), unlike the NO
            # leg's above, because of what a failed one would cost. If the
            # first re-read fails, the change is unknown: the pair ends in
            # manual_review and the NO leg stays open, perhaps unhedged, until
            # a person acts. If a later one fails, an unchanged re-read taken
            # as little as 1 s after the first reading decides; if the
            # positions list was still behind a YES leg that did fill, the bot
            # would sell the NO leg that hedges it.
            #
            # The cost is time. If the YES leg did not fill, the NO leg is
            # unhedged while these reads hold its unwind back: 7 s of pauses
            # plus the reads, each about 62 s of pauses when every try but the
            # last fails at once, or about 13 minutes when they stall. With
            # the first read above that is about 4 minutes, or 52 when replies
            # stall, long enough for the later market's sellers to leave and
            # the unwind to end rollback_failed. Single-shot re-reads would
            # not help in one long outage: they start only once the first
            # read, retried as well, has worked.
            leg = f"YES leg ({yes_leg.label}) raised for '{spec.pair.canonical_title}'"
            rereads = _reread_position(
                lambda: _position_count(client, yes_leg.market.ticker), after_yes,
                lambda reading: _position_unsettled(before_yes, reading),
                announce=_reread_logger(leg, "before rolling the NO leg back"),
            )
            # The last reading decides, unless it failed or is not a finite
            # number while the latest finite re-read before it read
            # unchanged: then that re-read decides, so a failed later re-read
            # does not turn an unchanged reading into a manual review that
            # leaves the NO leg unhedged. The note saying so goes into the
            # pair's error text, and from there into the unwind's result.
            after_yes, judged_note = _unclear_leg_reading(rereads, before_yes, leg)
            yes_leg_error = f"{yes_leg_error}{judged_note}"
            # A failed read, or one not a finite number, with no finite
            # re-read before it leaves delta None: manual review below, never
            # the rollback
            delta = _fill_delta(before_yes, after_yes)
            if delta is not None and abs(delta - yes_leg.count) < _DELTA_EPS:
                # Moved by exactly +yes_leg.count: our YES buy filled, pair
                # complete
                logging.warning(
                    "YES leg (%s) raised for '%s' but position moved by %s (our"
                    " %d YES buy) — pair is complete: %s",
                    yes_leg.label, spec.pair.canonical_title, delta,
                    yes_leg.count, yes_leg_error,
                )
                return TradeResult(
                    spec=spec, status="executed",
                    error=(
                        "YES leg ambiguous but fill confirmed by position delta:"
                        f" {yes_leg_error}"
                    ),
                )
            if delta is None or abs(delta) >= _DELTA_EPS:
                # Either the state is unknown (the lookup failed, or the
                # reading was not a finite number, with no finite re-read
                # before it) or the position moved by an amount this order
                # cannot explain.
                # Rolling the NO leg back here would be wrong if the YES leg
                # actually did fill (we'd sell the hedge and be left with a
                # naked YES position while the log says "rolled_back",
                # implying nothing of this pair is open). Do NOT
                # auto-rollback; surface for manual review instead.
                logging.critical(
                    "YES leg (%s) raised for '%s' and the fill could NOT be"
                    " attributed (position delta=%s, expected 0 or %d) — NOT"
                    " auto-rolling-back the NO leg to avoid reversing a possible"
                    " real fill.%s Manual review required: %s",
                    yes_leg.label, spec.pair.canonical_title, delta, yes_leg.count,
                    _pre_pair_note(no_leg.market.ticker, before_no)
                    + _pre_pair_note(yes_leg.market.ticker, before_yes),
                    yes_leg_error,
                )
                return TradeResult(
                    spec=spec, status="manual_review",
                    error=f"YES leg ambiguous, delta={delta}: {yes_leg_error}",
                )
            # delta == 0 → confirmed non-fill; fall through to the rollback below
        logging.error(
            "YES leg (%s) failed after the NO leg filled — attempting rollback: %s",
            yes_leg.label, yes_leg_error,
        )
        return _rollback_no_leg(
            client, spec, no_leg, yes_leg_error, pace=writes.hedge, before=before_no,
        )

    logging.info(
        "Both legs filled: '%s'  %dx %s, then %dx %s",
        spec.pair.canonical_title, no_leg.count, no_leg.label,
        yes_leg.count, yes_leg.label,
    )
    return TradeResult(spec=spec, status="executed")


def _v2_mapping_unverified() -> bool:
    """
    Whether this process has yet to settle the V2 NO-leg mapping.

    execute_trades runs pairs one at a time while this is True, for at most
    config.V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS.

    Returns:
        bool: True while this process has neither confirmed nor disproven
            the NO-leg side mapping; False once either latch is set (neither
            is ever cleared within a process).
    """
    return not _V2_NO_MAPPING_CONFIRMED and not _V2_NO_MAPPING_DISPROVEN


def execute_trades(client: Any, specs: list, dry_run: bool = False) -> list:
    """
    Execute each TradeSpec as a sequential two-leg trade, with pairs running
    concurrently across specs once the V2 NO-leg mapping is settled.

    In live mode, each spec is handled by _execute_one(): the NO leg (market_b,
    the later contract of a time_series pair — see _ordered_legs) is
    submitted first, then the YES leg only if the NO leg filled, with a
    top-of-grid rollback of the NO leg if the YES leg fails (at most two
    unwind orders, see _rollback_no_leg).
    Specs run concurrently via ThreadPoolExecutor, and their POSTs share one
    pacer (_ORDER_WRITE_PACER), where a pair's YES leg and unwind go ahead of
    other pairs' NO legs.

    The exception is the time before this process has confirmed or disproven
    the NO-leg side mapping (_confirm_v2_no_mapping): until then a pair runs
    alone, and the next one starts only when it has settled the mapping or
    finished. The mapping is checked on a pair's own NO fill, and concurrent
    pairs all send their NO legs before the first check can finish (on the
    first live run, 2026-09-28, all 7 NO legs went out before the first
    confirmation), so a disproof would otherwise find a wrong-side position
    on every pair already in flight. One at a time, a disproof costs one
    position: its latch stops every later pair before anything is sent
    (status "failed"). The next pair starts the moment the mapping is
    settled, even while the pair that settled it is still sending its YES
    leg or an unwind; once it is confirmed the remaining pairs start
    together, as before.

    A pair can also finish without a verdict: its NO leg killed, its NO POST
    raising (an uncertain leg the check never reaches, unless its position
    moved in a way that disproves the mapping), a starting position unread
    (nothing sent), its worker raising, or the check unable to read the
    account; the next pair then runs alone in turn.
    When position reads keep failing every pair would finish that way behind
    its NO leg's retried starting read: about a minute when the reads fail at
    once, about 13 minutes when every reply stalls. So the phase is bounded
    in time:
    once it has lasted config.V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS, the
    pair still running is no longer waited for, a WARNING is logged, and the
    rest start together, each still checking its own NO fill; a disproof
    after that stops only the pairs that start after it. The bound is time
    rather than a count of such pairs because a killed NO leg costs only a
    round trip and must not use up the protection. The cost is paid once
    per process: usually the first pair's NO POST and mapping check (a few
    round trips, up to 7 s more when the ledger lags or the listing sends a
    reading that is not a finite number), and never more than
    the budget. A stalled order POST raises at the client's time limit
    (config.KALSHI_REQUEST_TIMEOUT_SECONDS), and holds the rest back for at
    most that or the budget, whichever is shorter.

    In dry_run mode, no orders are submitted. The function logs the intended
    trade — both legs in SUBMISSION order (NO leg first), with each leg's own
    count and traded price (nB for the NO leg, pA for the YES leg), ending
    " | adds to N held" for an add-on — and returns TradeResult
    objects with status="simulated", which are still written to the dev
    simulation Excel file by reporter.py.

    Args:
        client (Any): An authenticated KalshiClient produced by auth.build_client().
            Must be pointed at the correct endpoint (prod vs. sandbox).
        specs (list): List of TradeSpec objects from strategy.select_portfolio().
            Each spec encodes one pair with a final integer contract count.
        dry_run (bool): If True, skip actual order submission and return simulated
            results. Defaults to False. Always True in dev/sandbox mode.

    Returns:
        list: List of TradeResult objects (from reporter.py), one per spec. Each
            result has status="executed" (both legs filled), "simulated" (dry
            run), "failed" (NO leg confirmed unfilled, or nothing sent — a
            pair stopped after the V2 NO-leg mapping was disproven, a pair
            whose starting position could not be read, or an add-on that no
            longer matched the held pair it adds to),
            "rolled_back" (YES leg
            confirmed unfilled, this pair's NO contracts sold back),
            "rollback_failed" (NO-leg unwind did not fill, or closed only
            part of this pair's NO contracts — orphaned position), or
            "manual_review" (a
            leg's fill state could not be attributed to this order, or an
            exception escaped the worker — no automated order was submitted in
            response, which includes a spec of a pair type other than
            time-series, stopped by _ordered_legs before any read or order).
            The list is in SUBMISSION order: results[i] corresponds to
            specs[i]. Each result's sent says whether the pair sent an
            order (see _execute_one): False for a simulated pair, True for
            one whose worker raised, since what it sent is unknown.

    Raises:
        ValueError: In dry_run mode only, for a spec whose pair type is not
            "time_series" (_ordered_legs). select_portfolio refuses such a
            spec first.
    """
    # ThreadPoolExecutor(max_workers=0) raises ValueError, so short-circuit empty input
    if not specs:
        return []

    if dry_run:
        results = []
        for spec in specs:
            # Same resolution the live path uses, so the dry-run line shows
            # exactly the legs (sides, counts, prices) that WOULD be submitted,
            # NO leg first
            no_leg, yes_leg = _ordered_legs(spec)
            # Cross-module: an add-on names the held count it adds to
            held = pair_held(spec.pair)
            logging.info(
                "[DRY RUN] Pair order (NO leg first, then YES — there is no batch "
                "endpoint): Buy %dx %s @ %.2f%% | Buy %dx %s @ %.2f%% | "
                "Total cost: $%.2f incl. fees | Profit if won: $%.2f%s",
                no_leg.count, no_leg.label, no_leg.price_dollars * 100,
                yes_leg.count, yes_leg.label, yes_leg.price_dollars * 100,
                spec.total_cost_with_fees, spec.min_payoff,
                f" | adds to {count_text(held.count)} held" if held is not None else "",
            )
            results.append(TradeResult(spec=spec, status="simulated"))
        return results

    with ThreadPoolExecutor(max_workers=min(TRADER_MAX_WORKERS, len(specs))) as pool:
        future_to_spec: dict = {}
        # The one-at-a-time phase ends when the mapping is settled or at this
        # deadline, whichever comes first (see the docstring)
        deadline = time.monotonic() + V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS
        budget_logged = False
        for spec in specs:
            future = pool.submit(_execute_one, client, spec)
            future_to_spec[future] = spec
            # Checked after submitting: once the mapping is settled there is
            # nothing to wait for
            if not _v2_mapping_unverified():
                continue
            if time.monotonic() >= deadline:
                if not budget_logged:
                    logging.warning(
                        "V2 NO-leg mapping still unverified after %gs of"
                        " running pairs one at a time — starting the remaining"
                        " pairs together; each still checks its own NO fill,"
                        " but a disproof now stops only the pairs that start"
                        " after it",
                        V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS,
                    )
                    budget_logged = True
                continue
            # Hold the next pair back until this one settles the mapping,
            # finishes, or the deadline passes. The wait never raises; a
            # worker's exception is collected below.
            while _v2_mapping_unverified() and not future.done():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                wait_for_futures(
                    [future], timeout=min(V2_MAPPING_VERDICT_POLL_SECONDS, remaining),
                )
        results = []
        # Collect per-future so one worker's exception cannot discard every other
        # pair's TradeResult — including confirmed real fills. A list
        # comprehension over .result() re-raised out of execute_trades, and the
        # caller (main._run_prod) reads results only AFTER this returns: the
        # Excel rows, the CRITICAL manual-review summary and the
        # EXIT_TRADES_NEED_ATTENTION exit code were all lost with it. The pool's
        # `with` block still waits for every worker, so the OTHER pairs' orders
        # and rollbacks have already completed by the time we get here — this
        # only preserves the record, it never changes what is bought or sold.
        # The dict preserves insertion (submission) order, which is the order
        # the caller pairs results[i] with specs[i] in.
        for future, spec in future_to_spec.items():
            try:
                results.append(future.result())
            except Exception as exc:
                # The raising pair's own fill state is unattributable (it may
                # have filled the NO leg and died before the YES leg or the
                # rollback), so no order is submitted in response — an unwind
                # could reverse a real fill, the same reasoning behind every
                # other manual_review case in _execute_one. "A"/"B" are MARKET
                # labels (market_a / market_b), not submission legs.
                # An add-on's markets hold older contracts too: name them, so
                # a person undoes only this pair's (read off the spec, never
                # off the exception)
                held = pair_held(spec.pair)
                held_note = (
                    f" (this pair adds to a held pair of {count_text(held.count)}"
                    " contracts on each market: check both positions and undo"
                    " only what this pair added)"
                    if held is not None else ""
                )
                # One-line description in the message and the result;
                # exc_info adds the traceback
                logging.critical(
                    "Unhandled exception executing '%s' (A=%s B=%s) — fill state "
                    "UNKNOWN%s, manual review required: %s",
                    spec.pair.canonical_title,
                    spec.pair.market_a.ticker,
                    spec.pair.market_b.ticker,
                    held_note,
                    api_error_summary(exc),
                    exc_info=True,
                )
                results.append(
                    TradeResult(
                        spec=spec,
                        status="manual_review",
                        error=f"Unhandled exception in _execute_one: {api_error_summary(exc)}",
                        # What the pair sent before it raised is unknown, so it
                        # counts as sent, as an order whose POST raised does
                        sent=True,
                    )
                )

    return results


# ─── Selling held positions (sell_positions and its helpers) ─────────────────


def _sale_limit(market: Any, side: str, lowest_bid: float, slippage_ticks: int) -> Decimal:
    """
    The limit price of a sale order, on the market's own grid.

    The floor is the lowest bid reached selling the sale's count down the
    market's bids, best first (the "walk"), less `slippage_ticks` ticks. A
    held YES is sold by an ask at the floor rounded UP onto the grid, a held
    NO by a YES bid at 1 minus the floor rounded DOWN, so neither sells
    below the floor. The price is then clamped to the grid's lowest and
    highest levels; a clamp can pass the floor only where no bid can rest.

    Args:
        market (Any): The held market (an ApiMarket), whose grid is used.
        side (str): The side held, "yes" or "no".
        lowest_bid (float): The walk's lowest bid, a dollar price of the side held;
            in (0, 1).
        slippage_ticks (int): Ticks below that bid it may fill; 0 or more.

    Returns:
        Decimal: The ask (held YES) or YES bid (held NO), a level of the grid.

    Raises:
        ValueError: For a side other than "yes" or "no".
    """
    if side not in ("yes", "no"):
        raise ValueError(f"side must be 'yes' or 'no', got {side!r}")
    # Six decimals first: no Kalshi price has a seventh, and float noise
    # (1 - 0.43 is 0.5700000000000001) would move the price a tick in the rounding below
    walked = Decimal(str(lowest_bid)).quantize(_SCANNED_PRICE_QUANTUM)
    if side == "yes":
        # Cross-module: the floor, slippage_ticks of the market's ticks below the bid
        # (scanner's lookup); at least 0, so the next tick lookup reads a price in [0, 1]
        floor_price = max(
            walked - slippage_ticks * tick_size_for_price(market, float(walked)),
            Decimal("0"),
        )
        # Cross-module: rounded UP, so the YES never sells below the floor
        price = ceil_to_tick(floor_price, tick_size_for_price(market, float(floor_price)))
    else:
        level = Decimal("1") - walked
        # Cross-module: 1 minus the floor: the YES-book price of the walked NO bid,
        # plus slippage_ticks ticks of the grid there; kept at 1 or less so the
        # next tick lookup reads a price in [0, 1]
        cap = min(
            level + slippage_ticks * tick_size_for_price(market, float(level)),
            Decimal("1"),
        )
        # Cross-module: rounded DOWN, so the NO never sells below the floor
        price = floor_to_tick(cap, tick_size_for_price(market, float(cap)))
    # Cross-module: the grid's lowest tradeable level (a buy leg's lower clamp too)
    bottom = v2_bottom_of_grid_price(market)
    return min(max(price, bottom), _v2_top_of_grid_price(market))


def _build_sale_order_v2(market: Any, side: str, count: int, limit: Decimal) -> dict:
    """
    Build the V2 order body that sells `count` held contracts of one side.

    Args:
        market (Any): The held market (an ApiMarket): ticker and shard.
        side (str): The side held, "yes" or "no".
        count (int): Whole contracts to sell; 1 up to the count held.
        limit (Decimal): The price from _sale_limit.

    Returns:
        dict: JSON body for POST config.V2_ORDER_PATH.

    Raises:
        ValueError: For a side other than "yes" or "no".
    """
    if side not in ("yes", "no"):
        raise ValueError(f"side must be 'yes' or 'no', got {side!r}")
    return {
        "ticker": market.ticker,
        "client_order_id": str(uuid.uuid4()),
        "side": _V2_LEG_SIDE["close_yes" if side == "yes" else "close_no"],
        "price": _format_price(limit),
        "count": _format_count(count),
        # The only time in force the endpoint accepts with reduce_only
        "time_in_force": "immediate_or_cancel",
        # Required by the V2 endpoint — see config.V2_SELF_TRADE_PREVENTION_TYPE
        "self_trade_prevention_type": V2_SELF_TRADE_PREVENTION_TYPE,
        # This market's own shard, never the -1 auto-route — see _build_no_order_v2
        "exchange_index": market.exchange_index,
        # Can only shrink the position held, never open one
        "reduce_only": True,
        "post_only": False,
    }


def _submit_sale_v2(client: Any, body: dict, *, pace: Callable[[], float]) -> Any:
    """
    Send one sale order, never retried (a resent sale could sell twice).

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        body (dict): Request body from _build_sale_order_v2.
        pace (Callable[[], float]): Keyword-only, required. Called once,
            right before the POST, to wait for the order's place on the
            write pacer: the sale's _SaleWrites.take, which records that the
            sale sent an order.

    Returns:
        Any: The parsed reply body (normally a dict carrying the order).

    Raises:
        Exception: Whatever the POST raises: ApiException on an error reply
            (HTTP 429 included), a transport error, or JSONDecodeError.
    """
    # One pacer place per POST, taken before logging so the log time is the send time
    pace()
    # Logged first: its client_order_id finds the order if the outcome is unclear
    logging.info(
        "Submitting V2 sale order: ticker=%s side=%s price=%s count=%s client_order_id=%s",
        body["ticker"], body["side"], body["price"], body["count"], body["client_order_id"],
    )
    # Retry-free by design; signed_request_json has no retry logic of its own
    return signed_request_json(client, "POST", V2_ORDER_PATH, body=body)


def _sale_fill_count(data: Any, requested: int) -> int | None:
    """
    Read how many contracts a sale order sold from its reply.

    A partial fill is normal for an immediate-or-cancel order, so this is
    deliberately not _v2_fill_status, which raises on one.

    Args:
        data (Any): The parsed reply (the order under "order" or at the top).
        requested (int): The contracts the order asked to sell.

    Returns:
        int | None: The whole count sold, 0 to `requested`, or None when the
            reply gives no such count. Never raises.
    """
    try:
        if not isinstance(data, dict):
            return None
        inner = data.get("order")
        order = inner if isinstance(inner, dict) else data
        fill = _parse_fixed_point(order, "fill_count")
        if fill is None or not fill.is_finite() or fill != fill.to_integral_value():
            return None
        if not 0 <= fill <= requested:
            return None
        return int(fill)
    except Exception:
        return None


def _contracts_sold(before: float | None, after: float | None, side: str) -> float | None:
    """
    How far a held position moved toward zero between two readings.

    Args:
        before (float | None): The signed position before (YES positive, NO negative), or None.
        after (float | None): The signed position after, or None.
        side (str): The side held, "yes" or "no".

    Returns:
        float | None: The contracts sold, or None when a reading is missing
            or the move is not finite.
    """
    delta = _fill_delta(before, after)
    if delta is None:
        return None
    # Toward zero: down for a held YES, up for a held NO
    moved = -delta if side == "yes" else delta
    return moved if math.isfinite(moved) else None


def _whole_count(value: float | None, most: int) -> int | None:
    """
    Read a position move as a whole number of contracts from 0 to `most`.

    Args:
        value (float | None): The move (_contracts_sold), or None.
        most (int): The most contracts the order could have sold.

    Returns:
        int | None: The whole count, or None when the value is missing, not
            within _DELTA_EPS of a whole number, or outside 0 to `most`.
    """
    if value is None:
        return None
    whole = round(value)
    if abs(value - whole) >= _DELTA_EPS or not 0 <= whole <= most:
        return None
    return int(whole)


def _plan_holding(leg: Any) -> int:
    """
    The contracts a plan expects the account to hold on one market.

    A Kelly trim's leg carries the holding as `held` (its count is what it
    sells); a take-profit leg sells all it holds, so its count is the holding.

    Args:
        leg (Any): A held market's seller.SaleLeg.

    Returns:
        int: leg.held if set, else leg.count.
    """
    held = getattr(leg, "held", None)
    return leg.count if held is None else held


def _held_note(leg: Any) -> str:
    """
    The " (of N held)" note for a log line about a sale of part of a holding.

    Args:
        leg (Any): A held market's seller.SaleLeg (checked by _sale_problem).

    Returns:
        str: e.g. " (of 30 held)" when the plan sells fewer than the market holds; else "".
    """
    holding = _plan_holding(leg)
    return f" (of {holding} held)" if holding != leg.count else ""


def _holding_problem(leg: Any, before: float | None) -> str | None:
    """
    Say why a held market must not be sold now, or None when it may.

    Just before a position's first order, each held market must still hold
    what the plan was made on (_plan_holding: +N for YES, -N for NO). If one
    changed (a trade by hand, say) or cannot be read, nothing of the
    position is sold.

    Args:
        leg (Any): A held market's seller.SaleLeg (checked by _sale_problem).
        before (float | None): Its signed position read just now, or None.

    Returns:
        str | None: The reason (e.g. "KX-B now holds 3 NO contracts; the plan
            holds 5 NO contracts"), or None when it still holds that.
    """
    holding = _plan_holding(leg)
    expected = holding if leg.side == "yes" else -holding
    if _position_unread(before):
        return f"the position on {leg.ticker} could not be read"
    if abs(before - expected) >= _DELTA_EPS:
        return (f"{leg.ticker} now holds {_held_words(before)};"
                f" the plan holds {_held_words(expected)}")
    return None


def _sell_leg(client: Any, leg: Any, count: int, limit: Decimal,
              before: float, *, pace: Callable[[], float]) -> tuple[int | None, bool]:
    """
    Send one sale order for a held market and find out how many contracts it sold.

    The order is sent once, never retried. A usable fill count in a 2xx
    reply decides; otherwise the account does, by how far the position moved
    toward zero from `before`. The ledger can lag a fill, so while that move
    is short of the whole count the position is read again after each pause
    of config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS; the last reading
    decides, and a failed reading leaves the count unknown.

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        leg (Any): The held market's seller.SaleLeg: ticker, side and market.
        count (int): Whole contracts to sell; at least 1.
        limit (Decimal): The order's price, from _sale_limit.
        before (float): Its signed position before this position's orders.
        pace (Callable[[], float]): Keyword-only. The sale's place on the
            write pacer (_SaleWrites.take), handed to _submit_sale_v2.

    Returns:
        tuple[int | None, bool]: (contracts sold, or None when unknown;
            whether the account decided it, which main._run_prod re-checks).
    """
    ticker = leg.ticker
    body = _build_sale_order_v2(leg.market, leg.side, count, limit)
    try:
        reply = _submit_sale_v2(client, body, pace=pace)
    except Exception as exc:
        # One-line description of the error
        logging.warning(
            "Sale order on %s raised, so the account decides how many sold: %s",
            ticker, api_error_summary(exc),
        )
    else:
        sold = _sale_fill_count(reply, count)
        if sold is not None:
            return sold, False
        logging.warning(
            "Sale order reply on %s did not say how many sold, so the account decides",
            ticker,
        )
    # Read outside the except clause: inside it a failed read would chain the order's
    # error and could be retried as a network fault. The change, not the holding, counts.
    moved = _contracts_sold(before, _position_count(client, ticker), leg.side)
    for pause in V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS:
        if moved is None or moved >= count - _DELTA_EPS:
            break
        time.sleep(pause)
        moved = _contracts_sold(before, _position_count(client, ticker), leg.side)
    sold = _whole_count(moved, count)
    if sold is None:
        logging.warning(
            "Could not tell how many contracts the sale order on %s sold (position"
            " before: %s, moved toward zero by: %s)", ticker, before, moved,
        )
    else:
        logging.info("The account shows the sale order on %s sold %d of %d",
                     ticker, sold, count)
    return sold, True


def _contracts_text(count: int, side: str) -> str:
    """
    Say a number of contracts of one side in plain words.

    Args:
        count (int): Contracts; 0 or more.
        side (str): "yes" or "no".

    Returns:
        str: "nothing", "1 YES contract" or "5 NO contracts".
    """
    return _held_words(count if side == "yes" else -count)


def _limit_text(side: str, limit: Decimal) -> str:
    """
    Say a sale order's limit price in plain words.

    Args:
        side (str): The side held, "yes" or "no".
        limit (Decimal): The price sent (_sale_limit).

    Returns:
        str: "ask at 0.4500", or "YES bid at 0.5600, so 0.4400 or more a NO contract".
    """
    if side == "yes":
        return f"ask at {_format_price(limit)}"
    return (f"YES bid at {_format_price(limit)}, so {_format_price(Decimal('1') - limit)}"
            " or more a NO contract")


def _order_text(leg: Any, sold: int | None, asked: int, limit: Decimal) -> str:
    """
    Describe one sale order and its outcome for a log line.

    Args:
        leg (Any): The held market's seller.SaleLeg.
        sold (int | None): Contracts it sold, or None when not known.
        asked (int): Contracts it asked to sell.
        limit (Decimal): The price sent.

    Returns:
        str: e.g. "3 of 5 YES on KX-A sold (ask at 0.4500)", with " (of 30
            held)" after YES when the plan sells only part of the holding.
    """
    done = "an unknown number" if sold is None else str(sold)
    return (f"{done} of {asked} {leg.side.upper()}{_held_note(leg)} on {leg.ticker} sold"
            f" ({_limit_text(leg.side, limit)})")


def _walked_lowest(plan: Any, ticker: str) -> float | None:
    """
    The lowest bid a plan's walk reached on one held market.

    Args:
        plan (Any): The seller.SalePlan.
        ticker (str): A held market's ticker.

    Returns:
        float | None: SalePlan.walked[ticker][1], or None unless it is in (0, 1).
    """
    try:
        lowest = float(plan.walked[ticker][1])
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        return None
    # A NaN fails this comparison, so it is refused too
    return lowest if 0.0 < lowest < 1.0 else None


def _ladder(plan: Any, ticker: str) -> list | None:
    """
    A held market's bids for the side held, as the plan read them.

    Args:
        plan (Any): The seller.SalePlan.
        ticker (str): A held market's ticker.

    Returns:
        list | None: [[price, quantity], ...], best first, or None when missing,
            empty, or any price is outside (0, 1) or quantity outside (0, inf).
    """
    try:
        levels = [[float(price), float(size)] for price, size in plan.ladders[ticker]]
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    if not levels or not all(0.0 < p < 1.0 and 0.0 < s < math.inf for p, s in levels):
        return None
    return levels


def _sale_problem(plan: Any, leg: Any, *, need_ladder: bool) -> str | None:
    """
    Check that a held market of a plan carries everything its sale order needs.

    Args:
        plan (Any): The seller.SalePlan.
        leg (Any): One of its held markets (a seller.SaleLeg with a market).
        need_ladder (bool): Keyword-only. True for a pair, whose orders read the ladder.

    Returns:
        str | None: Why the market cannot be sold, or None when it can.
    """
    if leg.side not in ("yes", "no"):
        return f"{leg.ticker} has no readable side held"
    count = leg.count
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        return f"{leg.ticker} has no whole count of contracts held"
    # A part sale's holding (SaleLeg.held) must be a whole number, at least the count sold
    held = getattr(leg, "held", None)
    if held is not None and (isinstance(held, bool) or not isinstance(held, int)
                             or held < count):
        return (f"{leg.ticker} has no whole number of contracts held that covers the"
                f" {count} to sell")
    market = leg.market
    if getattr(market, "ticker", None) != leg.ticker:
        return f"{leg.ticker}'s market is not the one held"
    shard = getattr(market, "exchange_index", None)
    if isinstance(shard, bool) or not isinstance(shard, int):
        return f"{leg.ticker} has no readable shard"
    if _walked_lowest(plan, leg.ticker) is None:
        return f"{leg.ticker} has no readable walked bid"
    if need_ladder and _ladder(plan, leg.ticker) is None:
        return f"{leg.ticker} has no readable bid ladder"
    return None


def _depth_left(plan: Any, leg: Any) -> float:
    """
    How many contracts a held market's bids hold past what its sale walks.

    Args:
        plan (Any): The seller.SalePlan.
        leg (Any): One of its held markets (checked by _sale_problem).

    Returns:
        float: Contracts resting at or above the walk's lowest bid, less the
            contracts the plan sells there.
    """
    lowest = _walked_lowest(plan, leg.ticker)
    # PRICE_EPSILON: a level priced at the walked bid itself counts
    depth = sum(size for price, size in _ladder(plan, leg.ticker)
                if price >= lowest - PRICE_EPSILON)
    return depth - leg.count


def _sale_legs(plan: Any) -> tuple[list | None, str | None]:
    """
    The held markets of a plan, in the order their sale orders are sent.

    A position has one held market (its partner has paid out) or two (an
    exact pair: one YES and one NO, selling and holding equal numbers of
    contracts). A pair sells first the market with less depth left past its
    walk (_depth_left; ties by ticker), whose order is likelier to fall
    short; the other is sold to match it.

    Args:
        plan (Any): The seller.SalePlan.

    Returns:
        tuple[list | None, str | None]: (the held markets in sending order,
            None), or (None, why nothing can be sent).
    """
    try:
        held = [leg for leg in plan.legs if leg.market is not None]
    except (AttributeError, TypeError):
        return None, "its markets cannot be read"
    if len(held) not in (1, 2):
        return None, f"it has {len(held)} held markets, not 1 or 2"
    for leg in held:
        problem = _sale_problem(plan, leg, need_ladder=len(held) == 2)
        if problem is not None:
            return None, problem
    if len(held) == 2:
        if held[0].count != held[1].count or held[0].side == held[1].side:
            return None, "its two held markets are not one YES and one NO of equal count"
        # A part sale of a pair: both markets must hold the same number of contracts
        if _plan_holding(held[0]) != _plan_holding(held[1]):
            return None, "its two held markets do not hold the same number of contracts"
        held.sort(key=lambda leg: (_depth_left(plan, leg), leg.ticker))
    return held, None


def _hedge_lowest(plan: Any, leg: Any, count: int) -> float:
    """
    The lowest bid reached selling `count` contracts down a pair's second market.

    Args:
        plan (Any): The seller.SalePlan.
        leg (Any): The pair's second held market (checked by _sale_problem).
        count (int): Contracts the first order sold; at least 1.

    Returns:
        float: The walk's lowest bid for `count` on the plan's ladder, or the
            plan's own walked bid if that ladder is too thin.
    """
    # Cross-module: the same bid walk the plan was priced with
    walk = walk_bids(_ladder(plan, leg.ticker), count)
    return walk[1] if walk is not None else _walked_lowest(plan, leg.ticker)


def _sale_result(plan: Any, status: str, sold: dict, error: str | None,
                 level: int, line: str, *, decided_by_account: bool = False) -> SaleResult:
    """
    Log one position's sale outcome on one line and return its record.

    Args:
        plan (Any): The seller.SalePlan.
        status (str): The SaleResult status.
        sold (dict): Held ticker -> contracts known to be sold.
        error (str | None): The SaleResult error.
        level (int): The logging level of the line.
        line (str): The whole line.
        decided_by_account (bool): Keyword-only. True when the account decided an order's count.

    Returns:
        SaleResult: The record for the run.
    """
    logging.log(level, "%s", line)
    return SaleResult(plan=plan, status=status, sold=sold, error=error,
                      decided_by_account=decided_by_account)


def _sell_lone(client: Any, plan: Any, leg: Any, before: float, *,
               pace: Callable[[], float]) -> SaleResult:
    """
    Sell a lone held market (its partner has paid out) with one order.

    The order sells the plan's count, which for a Kelly trim may be only
    part of the holding (_plan_holding).

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        plan (Any): The seller.SalePlan.
        leg (Any): Its one held market (checked by _sale_problem).
        before (float): Its signed position, read just before this sale.
        pace (Callable[[], float]): Keyword-only. The sale's place on the
            write pacer (_SaleWrites.take).

    Returns:
        SaleResult: "sold", "partly_sold", "not_sold" or "manual_review".
    """
    limit = _sale_limit(leg.market, leg.side, _walked_lowest(plan, leg.ticker), 0)
    sold, by_account = _sell_leg(client, leg, leg.count, limit, before, pace=pace)
    text = _order_text(leg, sold, leg.count, limit)
    if sold is None:
        return _sale_result(
            plan, "manual_review", {},
            f"could not tell how many of {leg.count} {leg.side.upper()} on {leg.ticker} sold",
            logging.CRITICAL,
            f"SALE OUTCOME UNKNOWN for '{plan.title}': {text} — check the position on"
            f" {leg.ticker} in the Kalshi UI. Manual review required.",
            decided_by_account=by_account,
        )
    if sold == 0:
        return _sale_result(plan, "not_sold", {leg.ticker: 0}, "the sale order filled nothing",
                            logging.WARNING, f"Not sold '{plan.title}': {text}",
                            decided_by_account=by_account)
    if sold < leg.count:
        return _sale_result(
            plan, "partly_sold", {leg.ticker: sold}, f"sold {sold} of {leg.count}",
            logging.WARNING,
            f"Partly sold '{plan.title}': {text}; still held:"
            f" {_contracts_text(_plan_holding(leg) - sold, leg.side)} on {leg.ticker}",
            decided_by_account=by_account,
        )
    return _sale_result(plan, "sold", {leg.ticker: sold}, None, logging.INFO,
                        f"Sold '{plan.title}': {text}", decided_by_account=by_account)


def _sell_pair(client: Any, plan: Any, first: Any, other: Any,
               befores: dict[str, float], *, pace: Callable[[], float]) -> SaleResult:
    """
    Sell an exact held pair with two orders, keeping it balanced.

    The first order sells the plan's count on `first` (all it holds, or a
    Kelly trim's part) at no worse than its walked bid; the second sells
    exactly as many on `other`, at most config.SALE_HEDGE_SLIPPAGE_TICKS
    ticks below the bid its walk reaches for that count, so what is left is
    still an exact pair. No second order is sent when the first sells
    nothing or its count is unknown. What a market still holds is the plan's
    holding (_plan_holding) less what sold.

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        plan (Any): The seller.SalePlan.
        first (Any): The held market sold first (_sale_legs' order).
        other (Any): The other held market.
        befores (dict[str, float]): Each held ticker's signed position before the sale.
        pace (Callable[[], float]): Keyword-only. Waits for each order's
            place on the write pacer (_SaleWrites.take), once per order.

    Returns:
        SaleResult: "sold", "partly_sold", "not_sold", "unbalanced" or
            "manual_review".
    """
    count = first.count
    limit_first = _sale_limit(first.market, first.side, _walked_lowest(plan, first.ticker), 0)
    first_sold, first_by_account = _sell_leg(client, first, count, limit_first,
                                             befores[first.ticker], pace=pace)
    first_text = _order_text(first, first_sold, count, limit_first)
    if first_sold is None:
        return _sale_result(
            plan, "manual_review", {other.ticker: 0},
            f"could not tell how many of {count} {first.side.upper()} on {first.ticker} sold;"
            f" nothing sent on {other.ticker}",
            logging.CRITICAL,
            f"SALE OUTCOME UNKNOWN for '{plan.title}': {first_text}; nothing sent on"
            f" {other.ticker}, which still holds"
            f" {_contracts_text(_plan_holding(other), other.side)}."
            " Check both positions in the Kalshi UI: the pair may no longer be balanced."
            " Manual review required.",
            decided_by_account=first_by_account,
        )
    if first_sold == 0:
        return _sale_result(
            plan, "not_sold", {first.ticker: 0, other.ticker: 0},
            "the first sale order filled nothing", logging.WARNING,
            f"Not sold '{plan.title}': {first_text}; nothing sent on {other.ticker}",
            decided_by_account=first_by_account,
        )

    limit_other = _sale_limit(other.market, other.side,
                              _hedge_lowest(plan, other, first_sold), SALE_HEDGE_SLIPPAGE_TICKS)
    other_sold, other_by_account = _sell_leg(client, other, first_sold, limit_other,
                                             befores[other.ticker], pace=pace)
    by_account = first_by_account or other_by_account
    text = f"{first_text}, then {_order_text(other, other_sold, first_sold, limit_other)}"
    if other_sold is None:
        return _sale_result(
            plan, "manual_review", {first.ticker: first_sold},
            f"sold {first_sold} {first.side.upper()} on {first.ticker}; could not tell how"
            f" many of {first_sold} {other.side.upper()} on {other.ticker} sold",
            logging.CRITICAL,
            f"SALE OUTCOME UNKNOWN for '{plan.title}': {text}. Check both positions in the"
            " Kalshi UI: the pair may no longer be balanced. Manual review required.",
            decided_by_account=by_account,
        )
    if other_sold < first_sold:
        left_first = _contracts_text(_plan_holding(first) - first_sold, first.side)
        left_other = _contracts_text(_plan_holding(other) - other_sold, other.side)
        extra = _contracts_text(first_sold - other_sold, other.side)
        return _sale_result(
            plan, "unbalanced", {first.ticker: first_sold, other.ticker: other_sold},
            f"sold {first_sold} {first.side.upper()} on {first.ticker} but only"
            f" {other_sold} {other.side.upper()} on {other.ticker}: {first.ticker} holds"
            f" {left_first}, {other.ticker} holds {left_other}",
            logging.CRITICAL,
            f"SALE LEFT A PAIR UNBALANCED for '{plan.title}': {text}. {first.ticker} now"
            f" holds {left_first} and {other.ticker} holds {left_other}, so the pair is no"
            f" longer balanced. Sell the extra {extra} on {other.ticker} by hand in the"
            " Kalshi UI, or leave them to pay out.",
            decided_by_account=by_account,
        )
    sold = {first.ticker: first_sold, other.ticker: other_sold}
    if first_sold < count:
        return _sale_result(
            plan, "partly_sold", sold, f"sold {first_sold} of {count} on each market",
            logging.WARNING,
            f"Partly sold '{plan.title}': {text}; the other"
            f" {_plan_holding(first) - first_sold} on each"
            " market are still held, as an exact pair",
            decided_by_account=by_account,
        )
    return _sale_result(plan, "sold", sold, None, logging.INFO, f"Sold '{plan.title}': {text}",
                        decided_by_account=by_account)


def _simulate_sale(plan: Any, legs: list) -> SaleResult:
    """
    Log the orders a dry run would send for one position, sending nothing.

    Args:
        plan (Any): The seller.SalePlan.
        legs (list): Its held markets in sending order (_sale_legs).

    Returns:
        SaleResult: "simulated", with the plan's count on every held market as sold.
    """
    first = legs[0]
    limit = _sale_limit(first.market, first.side, _walked_lowest(plan, first.ticker), 0)
    orders = [f"{_contracts_text(first.count, first.side)}{_held_note(first)} on {first.ticker}"
              f" ({_limit_text(first.side, limit)})"]
    if len(legs) == 2:
        other = legs[1]
        limit = _sale_limit(other.market, other.side, _hedge_lowest(plan, other, first.count),
                            SALE_HEDGE_SLIPPAGE_TICKS)
        orders.append(f"{_contracts_text(other.count, other.side)}{_held_note(other)}"
                      f" on {other.ticker} ({_limit_text(other.side, limit)})")
    logging.info("[DRY RUN] Would sell '%s': %s", plan.title, ", then ".join(orders))
    return SaleResult(plan=plan, status="simulated",
                      sold={leg.ticker: leg.count for leg in legs})


def _sell_one(client: Any, plan: Any, *, dry_run: bool) -> SaleResult:
    """
    Sell one position, or log what a dry run would send.

    A plan whose orders cannot be built (_sale_legs) is "not_sold", in a dry
    run too. Before any order, every held market is read and must still hold
    what the plan was made on (_holding_problem); otherwise nothing is sent.
    Whether the sale sent anything is read off its places on the write pacer
    when it ends (_SaleWrites.sent), never set by the path that ended it, so
    a sale that returns before its first order reads as having sent nothing,
    whichever check returned it; one that raises is recorded by
    sell_positions as sent, since what it sent is unknown.

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        plan (Any): The seller.SalePlan.
        dry_run (bool): Keyword-only. True sends and reads nothing.

    Returns:
        SaleResult: The outcome (see sell_positions), its sent True once a
            sale order took its place on the pacer (one whose POST raised
            included), False when nothing was sent.
    """
    writes = _SaleWrites(_ORDER_WRITE_PACER)
    result = _sell_plan(client, plan, writes, dry_run=dry_run)
    result.sent = writes.sent
    return result


def _sell_plan(client: Any, plan: Any, writes: _SaleWrites, *, dry_run: bool) -> SaleResult:
    """
    The body of _sell_one (see its docstring).

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        plan (Any): The seller.SalePlan.
        writes (_SaleWrites): The sale's places on the write pacer: every
            sale order takes one through writes.take.
        dry_run (bool): Keyword-only. True sends and reads nothing.

    Returns:
        SaleResult: As _sell_one, before its sent is set.
    """
    legs, problem = _sale_legs(plan)
    if legs is None:
        return _sale_result(plan, "not_sold", {}, f"not sent: {problem}", logging.ERROR,
                            f"Not sold '{getattr(plan, 'title', plan)}': {problem};"
                            " nothing sent")
    if dry_run:
        return _simulate_sale(plan, legs)
    if _V2_NO_MAPPING_DISPROVEN:
        return _sale_result(
            plan, "not_sold", {leg.ticker: 0 for leg in legs},
            "not sent: V2 NO-leg mapping disproven earlier in this run", logging.WARNING,
            f"Not sold '{plan.title}': the V2 NO-leg mapping was disproven earlier in this"
            " run; nothing sent",
        )
    # Read before any order: the check below, and the baselines _sell_leg judges by
    befores = {leg.ticker: _position_count(client, leg.ticker) for leg in legs}
    for leg in legs:
        changed = _holding_problem(leg, befores[leg.ticker])
        if changed is not None:
            return _sale_result(
                plan, "not_sold", {held.ticker: 0 for held in legs}, f"not sent: {changed}",
                logging.WARNING, f"Not sold '{plan.title}': {changed}; nothing sent",
            )
    if len(legs) == 1:
        return _sell_lone(client, plan, legs[0], befores[legs[0].ticker], pace=writes.take)
    return _sell_pair(client, plan, legs[0], legs[1], befores, pace=writes.take)


def sell_positions(client: Any, plans: list, *, dry_run: bool) -> list[SaleResult]:
    """
    Sell the held contracts each plan names, one plan at a time, in order.

    A plan is a take-profit sale of a whole position, or a Kelly trim, which
    sells an exact held time-series pair, or a lone leg whose partner has
    paid out, down to its Kelly size. main._run_prod calls this before it
    buys anything.
    Each held market gets at most one order (a partner that has paid out
    gets none), sent once, never retried; nothing is sent for a position
    whose markets no longer hold what the plan was made on, or while the V2
    NO-leg mapping stands disproven (_V2_NO_MAPPING_DISPROVEN).

    Args:
        client (Any): Authenticated KalshiClient from auth.build_client().
        plans (list): seller.SalePlan objects, in the order to sell them.
        dry_run (bool): Keyword-only. True sends no request: each plan whose
            orders can be built is logged and reported "simulated".

    Returns:
        list[SaleResult]: One per plan, in order: "sold" (all the plan set out
            to sell), "partly_sold" (a pair's rest is still an exact pair, or a
            lone market's order filled in part), "not_sold" (nothing sold or
            sent), "unbalanced" (a pair's second order sold fewer than its
            first), "manual_review" (an order's count is unknown) or
            "simulated"; "unbalanced" and "manual_review" log a CRITICAL.
            Each result's sent says whether a sale order of it went out (see
            _sell_one): False for a simulated sale, True for one an
            unexpected error stopped, since what it sent is unknown.
    """
    results = []
    for plan in plans:
        try:
            results.append(_sell_one(client, plan, dry_run=dry_run))
        except Exception as exc:
            # A raise must not end the run's sales unrecorded; what sold is unknown
            logging.critical(
                "Unexpected error selling '%s' — what was sold is UNKNOWN; check its"
                " positions in the Kalshi UI. Manual review required: %s",
                getattr(plan, "title", plan), api_error_summary(exc), exc_info=True,
            )
            # What it sent before the error is unknown, so it counts as sent
            results.append(SaleResult(plan=plan, status="manual_review", sold={},
                                      error=f"unexpected error: {api_error_summary(exc)}",
                                      sent=True))
    return results
