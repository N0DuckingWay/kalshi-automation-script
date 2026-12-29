"""
File: v2_probe.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    USER-RUN LIVE VERIFICATION CLI — this module is never imported by the
    trading pipeline and must be invoked by a human, deliberately, from a
    terminal:

        python3 -m kalshi_betting.v2_probe --ticker <TICKER> [--step <name>] [--dest-shard N] [--yes]

    It exists to verify, for about one cent, the one thing about the V2 order
    path that cannot be proven offline. The V2 order path in trader.py is
    complete and unit-tested, but its NO-leg mapping is an unverified
    HYPOTHESIS: V2 has no side="no"/action="buy" vocabulary, so "buy NO at
    <= p" is mapped onto an `ask` (sell YES) at >= 1 - p, and closing that NO
    position onto a `bid` carrying reduce_only=True (trader._V2_LEG_SIDE). If
    the hypothesis is wrong the bot would take the WRONG SIDE of the market,
    not merely a wrong price. This probe submits the smallest possible real
    orders built by the EXACT trader builders the live path uses
    (trader._build_no_order_v2, trader._build_rollback_order_v2) and reports
    whether the account position moved the way the hypothesis predicts. What
    it is verifying is a SIDE mapping, not a price, so the closing bid is
    priced at the top of the market's own grid and crosses any resting YES ask
    (see PRICE OVERRIDE below); reduce_only is what bounds it.

    STRONGLY RECOMMENDED, NOT A HARD GATE. The bot does not wait for this
    probe. trader._confirm_v2_no_mapping() checks the same thing on the first
    real NO fill of each run, but with a full-size position; this probe does
    it for about 1c. If a mapping step FAILS, stop trading until the failure
    is understood: there is no other order path. Only the FAIL lines printed
    after a submission on a ticker the probe first found flat also say to
    flatten that ticker by hand (_REMEDY); main()'s closing line never says
    to flatten on its own, since a position there could be the bot's.

    It also checks the reduce-only ASK that live selling and live trimming
    send to sell a held YES (--step yes-close): it buys 0.01 YES, sells it
    back with that ask, and PASSes only when the account reads flat and the
    sale's reply reports the 0.01 sold. See it PASS before turning live
    selling or live rebalancing on (rebalancing sells through Kelly trims,
    which send the same sale orders).

    *** REAL MONEY. *** Every step here submits live orders (or moves live
    collateral) against the PRODUCTION account. Worst-case exposure is the V2
    minimum fractional count of 0.01 contracts — roughly one cent — but it is
    real, it is not a simulation, and there is no dry-run mode: a probe that
    doesn't submit proves nothing. Every request body and every raw response is
    printed verbatim, and that printed output IS the evidence log behind the
    decision to keep trading on the V2 order path.

Dependencies:
    Imports the auth, config, run_lock, scanner and trader MODULES
    (module-style, so the probe always calls the same functions the live path
    calls and tests can monkeypatch them at their definition site), plus
    api_call_with_retry / fetch_json_page / signed_request_json from _http.py.

    NOTHING IMPORTS THIS MODULE. It is not referenced by main.py, scheduler.py,
    trader.py, or any other pipeline module, and tests/test_v2_probe.py asserts
    that stays true. Adding an import of v2_probe anywhere in the pipeline would
    put real-money probe orders one code path away from the scheduler.

Notes:
    PROD ONLY. auth.build_client("prod") is hardcoded — the sandbox implements
    neither the V2 order endpoint nor exchange sharding, so a sandbox "pass"
    would prove nothing about the mapping this probe exists to verify.

    V2 ONLY. main() exits 2 unless config.ORDER_API_VERSION is "v2"
    (config.order_api_version_error, the same check main.py runs), right
    after parsing its arguments and before anything is printed, logged or
    requested.

    ONE LIVE RUN AT A TIME. main() takes the machine-wide live-run lock
    (run_lock.acquire, the lock every real-money run of main.py takes) after
    its argument checks and before it builds a client, and holds it until the
    step ends, its confirmation prompts included. So the probe never sends an
    order or moves collateral while a live run trades the same account. Its
    record names the probe and its step ("the V2 probe --step yes-close"), so
    a run refused meanwhile, the scheduler and the defaults server name it.
    When another process still holds the lock after config.LIVE_RUN_LOCK_WAIT_SECONDS
    (2 s), the probe prints who holds it and exits 2 without contacting
    Kalshi. While the probe holds it, a real-money run of main.py stops with
    exit 50 (config.EXIT_RUN_IN_PROGRESS) and sends nothing: an hourly run of
    the scheduler daemon that starts then skips its hour, which the scheduler
    counts as done and does not retry. Keep a probe short, or run it between
    scheduled runs.

    CANCEL YOUR RESTING ORDERS ON THE PROBE TICKER FIRST. Every order the
    probe submits carries the builders' self_trade_prevention_type
    (config.V2_SELF_TRADE_PREVENTION_TYPE, "taker_at_cross"), so a probe order
    that would trade against an order this account already has resting on the
    ticker is cancelled at that point instead of filling, and the step's
    verdict then no longer tests what the step is for. The probe checks only
    that the POSITION is flat before it starts; it does not read the account's
    resting orders.

    COUNT OVERRIDE. trader's builders read the whole-contract count from the
    trader._Leg they are handed (rendered "<n>.00") because the bot sizes in
    whole contracts. The probe wants the V2 minimum of 0.01 contracts, so
    _no_buy_body() / _no_close_body() build the body through the real builders
    on a real _Leg (_probe_leg: side "no", count 1) and then override the
    count — see the loud comment in _no_buy_body. trader.py is deliberately
    NOT modified for the probe's benefit: the thing being verified must stay
    byte-identical to the thing that will run.

    PRICE OVERRIDE. _no_close_body() sets a second field, the closing bid's
    price, and _step_unfillable_ask overrides the same field on its own body.
    The close bids the top of the market's own grid
    (trader._v2_top_of_grid_price: 0.99 on a linear-cent grid, 0.999 on
    deci-cent, 0.9999 on a centi-cent edge band), exactly the level the
    unfillable-ask step submits at, because the probe verifies a SIDE
    mapping, not a price. The rollback builder bids that same level for a
    real unwind, so the override changes nothing; it is kept so the probe's
    close never depends on how the builder prices. A close priced any lower
    could be killed by the book (a 12-cent loss floor below the placeholder
    entry of 0.5 would be $0.62, killed whenever the YES ask sits above 62c),
    which would FAIL the mapping gate for a reason unrelated to the mapping
    and leave a real position open (DR-04). reduce_only=True is what bounds
    the bid: it can only close the 0.01 contracts the probe just opened.

    SUBMISSION AND FILL READING. trader._submit_order_v2 classifies fills
    against `int(Decimal(body["count"]))`, which truncates the probe's
    fractional 0.01 to 0 and would misread a kill as a full fill. The probe
    therefore submits through the SAME transport the trader uses
    (_http.signed_request_json — single-shot, retry-free, non-2xx raises) and
    reads fill_count/remaining_count itself via trader._parse_fixed_point,
    keeping the same Decimal comparison and the same "unparseable means
    ambiguous, never a non-fill" semantics. All three order steps use the SAME
    kill test (nothing filled, the full count still remaining).
    _step_no_mapping and _step_yes_close's YES buy sort the counts into THREE
    outcomes: a complete fill, a true kill, and a fill-or-kill invariant
    violation (partial, over-fill, stale remainder) (DR-20);
    _step_unfillable_ask tests for the same true kill and FAILs anything else,
    naming the counts, as it always has. Their REMEDIES still differ, and only
    the kill test is shared: that step's ask is meant to be unfillable, so it
    folds a complete fill into the same FAIL, and it reports the account from a
    single un-refreshed read (a residual, below). All three read
    remaining_count, which trader._v2_fill_status never reads, so they see a
    surprise confined to it that the live path cannot. A 2xx body that is not
    a JSON OBJECT at all (`"accepted"`, `[]`, `123`, `true`, `null`) is
    handled one step earlier, by _non_object_body_fail: the fill readers would raise
    AttributeError out of a real, possibly-filled submission, killing the probe
    before it could read the position or warn about it (DR-58). That guard
    restores the position read and the warning, NOT the reduce-only close —
    an unreadable body proves nothing about the mapping that close rests on,
    so the step ends at FAIL with the position left for a human, exactly as a
    disproven mapping does. A body that IS an object but whose fill counts are
    absent or unparseable leaves the probe in that same state one step later;
    in the NO buy (_step_no_mapping) and the YES buy (_step_yes_close) that
    branch also reports through _recheck_and_report_position: the ledger is
    re-read on the live schedule while it reads flat or unreadable, and
    lookup-failed, position-open and genuinely-flat are three distinct printed
    outcomes (DR-60). Four other branches in that state still read the account
    once or not at all: three in _step_unfillable_ask, and the NO buy's handler
    for any error but the kill response below (_step_yes_close's handlers do
    re-read). They are known limits, listed under DR-60 in
    docs/claude/known-gotchas/orders-and-v2.md, so none of this is a
    module-wide guarantee.

    THE KILL RESPONSE. The exchange answers a fill-or-kill that cannot fill in
    full with an HTTP 409 error whose body carries the code
    fill_or_kill_insufficient_resting_volume (config.V2_FOK_KILL_HTTP_STATUS /
    config.V2_FOK_KILL_ERROR_CODE), not with a 2xx whose fill count is zero:
    the order is rejected before it matches, so nothing filled. All order
    steps recognise it through trader._is_fok_kill — the one definition the
    live path's _submit_order_v2 reads too — and still accept the 2xx shape.
    For the unfillable ask the kill response is the expected outcome (PASS on
    a flat account); for the NO buy and the YES buy it is a kill (NEUTRAL on
    a flat account).
    Either way the position is read, and a read that is not exactly 0 — a
    failed lookup, or a position the kill response cannot explain, since the
    account started flat — is read again on the live schedule until it reads
    flat, before the verdict (_position_after_kill). A first read of exactly 0
    is judged at once. Any other error keeps its FAIL.

    THE RE-READ SCHEDULE. Every re-read below waits on the live bot's pauses,
    config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS (1, 2 and 4 s), through the
    live bot's one re-read loop (trader._reread_position), and stops at the
    first reading that settles what the step asks: after a reported fill, the
    live bot's own rule (trader._position_unsettled: read again while the
    position reads unchanged or not as a finite number); after a close, a
    kill or a sale, a flat reading; in the report tail
    (_recheck_and_report_position, reached when an order or a sale raised
    or its reply could not be read), a reading that shows a position. So a
    ledger that lags is given the same 7 s the live bot gives it, and a verdict rests on the readings the
    live bot would wait for. Each re-read is the retried reader. The buy
    steps' re-reads stop at a failed lookup, but the kill check
    (_position_after_kill), the close and sale checks and the report tail
    (_recheck_and_report_position) keep reading through one, so when the
    positions listing keeps failing (every read refused with HTTP 429) each
    of them can wait about two minutes more: about 255 s in all for the kill
    check, against about 125 s with a single re-read.

    INTERRUPTING. A Ctrl-C while a buy's position is being read again (up to
    7 s of pauses, plus the reads) stops the probe there, after the order
    was sent: the 0.01 position may be open and no FLATTEN line is printed.
    Check the account in the Kalshi UI after any interrupted probe.

    THE CLOSE RE-READ. The positions ledger can lag a fill: on the first live
    run the read straight after the NO buy's fill showed 0.0 and the re-read
    about a second later showed -0.01, and the lone read straight after a close
    that did flatten the account showed -0.01. So a position that is not
    exactly 0 after the reduce-only close is read again on the same schedule
    until it reads flat, and the close's verdict is judged on the last
    reading. How long the ledger can lag is not known, so a ledger that lags
    past the last pause can still FAIL a close that worked.

    CONFIRMATION. Nothing is submitted until the request body has been printed
    and the operator has typed "yes" — unless --yes was passed, which is for a
    second or third run once the operator has already seen the bodies.

    EXIT CODES: 0 = the step PASSED, 1 = something FAILED, 2 = NEUTRAL (no
    conclusion: a TRUE kill with nothing filled and the account flat, no
    liquidity, the OPENING confirmation declined, a skipped transfer step,
    a --dest-shard equal to the source shard included, refused before any
    POST — DR-22, or another run holding the live-run lock, refused before
    any request). A partial or otherwise non-conforming fill-or-kill
    response is a FAIL that names the counts and reads the account, not a
    NEUTRAL: it is the violation the probe exists to catch (DR-20). A prompt
    declined once a position is open is a FAIL too; its message says to
    flatten it by hand. Only a 0 from BOTH mapping steps (--step no-mapping
    and --step unfillable-ask) is evidence that the V2 order path may run
    unsupervised; a 0 from --step yes-close is what live selling and live
    rebalancing wait for. A bad argument, a missing --ticker for an order
    step, or an ORDER_API_VERSION other than "v2", also exits 2 before any
    step runs. An error taking the live-run lock (its file cannot be made or
    opened) ends with a traceback and exit 1, before any request: that 1 is
    no FAIL verdict.
"""
import argparse
import json
import logging
import math
import os
import sys
from collections.abc import Callable
from decimal import ROUND_CEILING, Decimal
from typing import Any

from . import auth, config, run_lock, scanner, trader
from ._http import api_call_with_retry, fetch_json_page, signed_request_json

# The V2 minimum fractional contract count. This lives here rather than in
# config.py on purpose: it is a property of THIS diagnostic (make the exposure
# as close to zero as the exchange allows), not a tunable of the trading
# strategy, and nothing in the pipeline may ever size an order from it.
PROBE_COUNT_STR = "0.01"
PROBE_COUNT = Decimal(PROBE_COUNT_STR)

# Kalshi rounds each order's total fee up to a multiple of one of these dollar
# amounts ($0.0001 for direct exchange members, $0.01 for other accounts) and
# rebates the excess later. Used only by the fee check (_report_fee).
FEE_BALANCE_PRECISIONS = ("0.0001", "0.01")

# Default shards for the transfer step. Source is the shard everything
# historically lived on; the default destination is the first shard Kalshi
# migrated markets to (combos, 2026-08-17) and is overridable via --dest-shard
# now that shards 2 and 3 exist. One cent is the smallest amount that is still
# a non-zero movement in the endpoint's centicent unit after conversion.
_TRANSFER_SOURCE_SHARD = config.DEFAULT_EXCHANGE_INDEX
_TRANSFER_DEST_SHARD_DEFAULT = 1
_TRANSFER_PROBE_CENTS = 1

# Step outcomes. PASS/FAIL are verdicts on the hypothesis; NEUTRAL means the
# step never reached a verdict (and so proves nothing either way).
_PASS = "PASS"
_FAIL = "FAIL"
_NEUTRAL = "NEUTRAL"

_EXIT_CODES = {_PASS: 0, _FAIL: 1, _NEUTRAL: 2}

# What the operator is told to do when a step shows the V2 order path
# misbehaving. _STOP_TRADING says to halt the bot; _REMEDY and every closing
# line main() prints after a FAIL start with it.
# It names every way a real-money run starts (the scheduler daemon, main.py by
# hand, the defaults server's Confirm and trade), since each starts a new
# process whose trader latches are clear.
_STOP_TRADING = (
    "Stop trading until this is understood: stop the scheduler daemon if it is running, "
    "and do not run main.py --mode prod."
    " If the defaults server is running, stop it with Ctrl-C in the terminal running "
    "./start_dashboard.sh or python3 -m kalshi_betting.defaults_server, and do not "
    "press Confirm and trade."
)
# _FLATTEN is printed only where the probe found the ticker flat before it
# submitted, so any position there is the probe's own; elsewhere it could be
# the bot's live trade.
_FLATTEN = (
    "Flatten any position on the probed ticker by hand in the Kalshi UI; there is no "
    "other order path to fall back on."
)
# Both halves, printed by the FAIL lines of _step_no_mapping and _step_yes_close for a
# wrong-side buy, an impossible fill-or-kill reply, or a close or sale that left the
# ticker not flat.
_REMEDY = f"{_STOP_TRADING} {_FLATTEN}"

# Which steps have to PASS, and for what: ends each closing line but the transfer FAIL's.
_BOTH_STEPS_MUST_PASS = (
    "Both --step no-mapping and --step unfillable-ask have to PASS before the V2 order "
    "path should be trusted to run unsupervised."
)
_YES_CLOSE_MUST_PASS = (
    "--step yes-close has to PASS before live selling or rebalancing is turned on."
)
_STEPS_MUST_PASS = f"{_BOTH_STEPS_MUST_PASS} {_YES_CLOSE_MUST_PASS}"
# main()'s closing line after any step PASSes.
_PASS_CLOSING = (
    "Record this output. The V2 order path is only known-good once BOTH --step "
    f"no-mapping and --step unfillable-ask have PASSED. {_YES_CLOSE_MUST_PASS}"
)
# main()'s closing line after an order step (no-mapping, unfillable-ask, yes-close) FAILs.
# It does not say to flatten; the step's own lines say whether a position is open.
_ORDER_FAIL_CLOSING = (
    f"{_STOP_TRADING} Act only on the position warnings printed above: a FAIL before "
    "anything was submitted (a market that could not be read, or a starting position "
    "that was not flat or could not be read) opened nothing, so never flatten a position "
    f"the bot holds because of it. {_STEPS_MUST_PASS}"
)
# main()'s closing line after --step transfer FAILs: check the shard balances.
_TRANSFER_FAIL_CLOSING = (
    f"{_STOP_TRADING} Check each shard's balance in the Kalshi UI before the bot moves "
    "collateral again."
)
# main()'s closing line after any step comes back NEUTRAL (no verdict, so no
# action is needed).
_NEUTRAL_CLOSING = (
    "This result is inconclusive: nothing above shows the V2 order path misbehaving, so "
    "it gives no reason to halt the bot or close a position. Address the reason printed "
    f"above and re-run the step. {_STEPS_MUST_PASS}"
)


def _emit(label: str, payload: Any) -> None:
    """
    Print one labelled JSON block of the evidence log.

    Every request body and every response goes through here, pretty-printed
    with indent=2, because this output is the artifact a human reads when
    deciding whether to trust the V2 order path.

    Args:
        label (str): Short human-readable name for the block, e.g.
            "REQUEST BODY (NO buy)".
        payload (Any): Anything json.dumps can render; non-serializable values
            (e.g. dataclasses) fall back to their str() form rather than
            raising, since a probe must never die while printing evidence.

    Returns:
        None
    """
    print(f"\n----- {label} -----")
    print(json.dumps(payload, indent=2, default=str))


def _confirm(assume_yes: bool, summary: str) -> bool:
    """
    Show a plain-English summary of what is about to be submitted and gate on it.

    This is the only thing standing between the operator and a real order, so it
    runs before every step that submits, after that step's exact request body
    has been printed.

    ONE gate per STEP, not per request. The transfer step confirms the whole
    round trip up front and its RETURN leg has no gate of its own — by the time
    that leg runs the cent is already on the far shard and leaving it there is
    the worse outcome, so the step is deliberately committed once the operator
    approves it. Read "before every submission" as "before every step"; this
    docstring used to say the former and mean the latter (TS-30).

    Args:
        assume_yes (bool): True when --yes was passed, which skips the
            interactive prompt (and says so, so the log still records that no
            human confirmed this particular submission).
        summary (str): Plain-English description of the submission — what
            instrument, which side, what price, what count, what it costs at
            worst.

    Returns:
        bool: True to proceed with the submission, False if the operator
            declined (anything other than exactly "yes").
    """
    print("\n*** ABOUT TO SUBMIT AGAINST THE LIVE PRODUCTION ACCOUNT — REAL MONEY ***")
    print(summary)
    if assume_yes:
        print("--yes passed: proceeding without interactive confirmation.")
        return True
    answer = input('Type "yes" to submit, anything else to abort: ').strip().lower()
    if answer != "yes":
        print("Aborted at the confirmation prompt — nothing was submitted.")
        return False
    return True


def _fetch_market(client: Any, ticker: str) -> tuple:
    """
    Fetch one market by ticker and parse it the way live ingest would.

    Read-only GET, so it goes through the shared retry wrapper. The raw payload
    is returned alongside the parsed market because the probe prints it verbatim
    — the exchange_index, price_level_structure and price_ranges fields the V2
    order path depends on are exactly the ones a human needs to eyeball.

    Args:
        client (Any): Authenticated prod KalshiClient from auth.build_client().
        ticker (str): The market ticker the operator named on the command line.

    Returns:
        tuple: (raw market dict, scanner.ApiMarket) on success, or (None, None)
            when the response carried no market object at all.
    """
    # Raw-response variant + fetch_json_page, per the project-wide rule: the
    # pinned SDK's Market model can no longer deserialize live payloads.
    data = api_call_with_retry(
        fetch_json_page, client.get_market_without_preload_content, ticker=ticker
    )
    raw = data.get("market") or {}
    if not raw:
        return None, None
    # Same parser live ingest uses, so the ApiMarket the probe hands to the
    # trader builders is constructed identically to a real trading candidate
    # (notably exchange_index and the price_ranges tick grid).
    return raw, scanner._market_from_dict(raw, "")


def _probe_leg(market: Any, no_price: float) -> trader._Leg:
    """
    Build the trader._Leg the probe hands to trader's V2 order builders.

    The builders take a _Leg rather than a TradeSpec, so the probe constructs
    the real thing rather than a stand-in: `market` (ticker, tick grid,
    exchange shard — exactly what _build_no_order_v2 /
    _build_rollback_order_v2 read), side "no" (the probe verifies the NO-leg
    mapping and nothing else), `price_dollars` = the scanned NO price, `count`
    1 (a whole-contract placeholder, immediately overridden — see
    _no_buy_body; the rollback builder is handed it as its count) and a
    fixed "NO on v2-probe" label.

    Args:
        market (Any): The scanner.ApiMarket the probe trades.
        no_price (float): Scanned NO price in dollars, from the order book.

    Returns:
        trader._Leg: The NO leg for the probe's order.
    """
    # Cross-module: the same leg type the live path builds in _ordered_legs,
    # so the builders below cannot tell the probe from a real trade
    return trader._Leg(
        market=market, side="no", price_dollars=no_price, count=1, label="NO on v2-probe",
    )


def _no_buy_body(market: Any, no_price: float) -> dict:
    """
    Build the NO-buy request body: the real builder, with a 0.01 count.

    Built through trader._build_no_order_v2 so every other field (side from
    _V2_LEG_SIDE, the tick-aware limit price, time_in_force,
    self_trade_prevention_type, client_order_id, exchange_index, reduce_only,
    post_only) is byte-identical to what the live path would send.

    Args:
        market (Any): The scanner.ApiMarket to trade.
        no_price (float): Scanned NO price in dollars.

    Returns:
        dict: The request body, identical to the live path's except for count.
    """
    # Cross-module: the real NO-leg builder, fed a real _Leg (see _probe_leg)
    body = trader._build_no_order_v2(_probe_leg(market, no_price))
    # !!! DELIBERATE OVERRIDE — DO NOT "FIX" THIS BY CHANGING trader.py !!!
    # The builders read a whole-contract count from the _Leg and render
    # "<n>.00" because the bot sizes in whole contracts. The probe wants the V2
    # fractional minimum of 0.01 contracts (~one cent of exposure), which that
    # contract cannot express. Overriding the one field here keeps trader.py —
    # the code being verified — completely untouched by the verification.
    body["count"] = PROBE_COUNT_STR
    return body


def _no_close_body(market: Any) -> dict:
    """
    Build the reduce-only closing bid: the real rollback builder, 0.01 count,
    priced at the top of the market's own grid.

    Everything that makes this body a CLOSE comes from
    trader._build_rollback_order_v2 — side "bid" (trader._V2_LEG_SIDE's
    "close_no"), reduce_only=True, time_in_force "immediate_or_cancel",
    self_trade_prevention_type, the ticker and the market's own exchange shard
    — so the probe verifies the real unwind body rather than a
    reimplementation of it. TWO fields are then set here: the count (the V2
    fractional minimum, see _no_buy_body) and the price, the top of the
    market's grid. The builder bids that same level today; see the module
    header's PRICE OVERRIDE note for why the probe sets it itself.

    Args:
        market (Any): The scanner.ApiMarket whose NO position is being closed.

    Returns:
        dict: The request body — trader._build_rollback_order_v2's output with
            the count and the price set here.
    """
    leg = _probe_leg(market, 0.5)
    # Cross-module: the real unwind builder fixes the SHAPE of the close
    # (reduce-only YES bid, this market's shard; count overridden below)
    body = trader._build_rollback_order_v2(leg, leg.count)
    # The probe wants a close that fills regardless of price at 0.01
    # contracts, so it bids the top of the market's own grid — the same LEVEL
    # _step_unfillable_ask submits its deliberately unfillable ASK at, on the
    # opposite side. The builder bids this level too; setting it here keeps
    # the close from depending on how the builder prices, since a lower
    # price could be killed by the book and FAIL this gate for a reason
    # unrelated to the mapping (DR-04). reduce_only bounds the exposure to
    # the held 0.01 contracts.
    body["price"] = trader._format_price(trader._v2_top_of_grid_price(market))
    body["count"] = PROBE_COUNT_STR
    return body


def _yes_buy_body(market: Any, yes_price: float) -> dict:
    """
    Build the YES-buy body for --step yes-close: the live YES-leg builder's
    body with a 0.01 count, bidding the top of the market's grid.

    That bid crosses any resting YES ask: the step tests how a held YES is
    sold, not what it costs.

    Args:
        market (Any): The scanner.ApiMarket to trade.
        yes_price (float): Best YES ask in dollars (the price is overridden).

    Returns:
        dict: trader._build_yes_order_v2's body, count and price overridden.
    """
    # Cross-module: the leg type the live path builds, so the builder reads a real leg
    leg = trader._Leg(
        market=market, side="yes", price_dollars=yes_price, count=1, label="YES on v2-probe",
    )
    # Cross-module: the live YES-leg builder, so every field but these two is a live leg's
    body = trader._build_yes_order_v2(leg)
    body["price"] = trader._format_price(trader._v2_top_of_grid_price(market))
    body["count"] = PROBE_COUNT_STR
    return body


def _yes_close_body(market: Any) -> dict:
    """
    Build the sale that closes the probe's 0.01 YES: the body
    trader._build_sale_order_v2 builds for a live sale, with a 0.01 count.

    It is a reduce-only, immediate-or-cancel ask at the lowest level of the
    grid, so it crosses any resting YES bid; reduce_only keeps it from selling
    more than the account holds.

    Args:
        market (Any): The scanner.ApiMarket whose YES position is sold.

    Returns:
        dict: trader._build_sale_order_v2's body with the count overridden.
    """
    # Cross-module: the grid's lowest level, the floor a live sale's price is clamped to
    bottom = scanner.v2_bottom_of_grid_price(market)
    # Cross-module: the live sale builder for a held YES; count 1 is overridden below
    body = trader._build_sale_order_v2(market, "yes", 1, bottom)
    body["count"] = PROBE_COUNT_STR
    return body


def _submit_probe_order(client: Any, body: dict) -> Any:
    """
    Submit one probe order and return the parsed response body.

    Uses _http.signed_request_json against config.V2_ORDER_PATH — the SAME
    transport, path, and single-shot/no-retry contract trader._submit_order_v2
    uses. The probe does not go through _submit_order_v2 itself because that
    function classifies the fill against int(Decimal(count)), which truncates
    the fractional probe count to 0 and would misread a kill as a full fill;
    the probe reads fill_count/remaining_count itself (see _fill_counts).

    Args:
        client (Any): Authenticated prod KalshiClient.
        body (dict): Request body from one of the probe's *_body builders.

    Returns:
        Any: The parsed 2xx response body. Normally a dict (possibly wrapped
            under "order"), but DELIBERATELY not narrowed to one:
            _http.signed_request_json is annotated `-> Any` and does not narrow
            either, so a 2xx body of `"accepted"`, `[]`, `123`, `true` or
            `null` reaches the caller as a str/list/int/bool/None. Every caller
            must therefore check `isinstance(data, dict)` before reading fill
            fields off it — see _non_object_body_fail (DR-58).

    Raises:
        ApiException: On a non-2xx status — never retried.
    """
    logging.info(
        "Submitting V2 probe order: ticker=%s side=%s price=%s count=%s client_order_id=%s",
        body["ticker"], body["side"], body["price"], body["count"], body["client_order_id"],
    )
    return signed_request_json(client, "POST", config.V2_ORDER_PATH, body=body)


def _fill_counts(data: dict) -> tuple:
    """
    Read a V2 response's fill_count and remaining_count as Decimals.

    Parses as trader._parse_fixed_point does (prefer the _fp string variant,
    Decimal never float, tolerate the "order"-wrapped shape), as the live path
    does for the unwind's classification and for sales. The live buy legs
    read more strictly (trader._fill_count_fields: both fields, which must
    agree, and the status on a zero fill), which the probe does not check.
    Unparseable or absent counts return None — the caller must treat that as
    "we cannot tell what happened", never as a non-fill, exactly as
    trader._v2_fill_status raises rather than guesses on the live path.

    Args:
        data (dict): Parsed V2 order response body.

    Returns:
        tuple: (fill_count, remaining_count) as Decimal | None each.
    """
    inner = data.get("order")
    order = inner if isinstance(inner, dict) else data
    return (
        trader._parse_fixed_point(order, "fill_count"),
        trader._parse_fixed_point(order, "remaining_count"),
    )


def _fee_model_price(order: dict, price_str: str) -> tuple[float, str] | None:
    """
    Pick the price to work out the modelled fee at: the order's average fill
    price if the response has a usable one, otherwise the limit price the
    order was sent at.

    Args:
        order (dict): The order object from the V2 response body.
        price_str (str): The limit price the order was submitted at.

    Returns:
        tuple[float, str] | None: The price and which one it is ("average fill
            price" or "limit price"), or None when neither is a number
            strictly between 0 and 1.
    """
    for raw, label in ((order.get("average_fill_price"), "average fill price"),
                       (price_str, "limit price")):
        if isinstance(raw, bool):
            # true/false in the response is not a price
            continue
        try:
            price = float(raw)
        except (TypeError, ValueError, OverflowError):
            continue
        if 0.0 < price < 1.0:
            return price, label
    return None


def _order_rounded_fee_per_contract(price: float, precision: str) -> Decimal:
    """
    Return the modelled fee per contract for the probe's order, rounded the
    way Kalshi rounds an order's fee.

    The order's total fee (TAKER_FEE_RATE × p × (1 − p) × the probe's contract
    count) is rounded up to a multiple of `precision`, then divided by the
    contract count. The arithmetic is exact (Decimal).

    Args:
        price (float): The price the fee is charged at (0 < price < 1).
        precision (str): A dollar amount from FEE_BALANCE_PRECISIONS.

    Returns:
        Decimal: Dollars per contract.
    """
    p = Decimal(str(price))
    step = Decimal(precision)
    total = Decimal(str(config.TAKER_FEE_RATE)) * p * (1 - p) * PROBE_COUNT
    rounded = (total / step).to_integral_value(rounding=ROUND_CEILING) * step
    return rounded / PROBE_COUNT


# The fee multiplier the probe's fee line models at: the full fee. The probe
# reads no /series listing, so it never knows the market's series multiplier
_PROBE_FEE_MULTIPLIER = 1.0


def _report_fee(data: dict, price_str: str) -> None:
    """
    Print the fee the exchange charged per contract next to the bot's fee
    model, also per contract.

    Informational only: it passes or fails nothing. The response's
    average_fee_paid is the average fee per contract across the order's
    fills, including Kalshi's rounding of the order's total fee. The model is
    printed three ways, at the price _fee_model_price picks:
      * TAKER_FEE_RATE × p × (1 − p), before any rounding;
      * config.fee_leg_exact(1, p, multiplier=1.0): one whole contract,
        rounded up to the cent, as the bot's trade sizing uses, at the full
        fee (the line names the multiplier; the probe reads no series listing);
      * rounded as Kalshi rounds this order, at each amount in
        FEE_BALANCE_PRECISIONS (second line). On the probe's tiny order the
        rounding is a large part of the fee, so the figure at the account's
        precision is the one the charge should match.
    p × (1 − p) is the same for a price and its complement, so a YES price
    and the matching NO price give the same fee.

    Args:
        data (dict): The parsed V2 order response. Without an
            average_fee_paid, only a line saying so is printed.
        price_str (str): The limit price the order was submitted at, used when
            the response carries no readable average fill price.

    Returns:
        None
    """
    inner = data.get("order")
    order = inner if isinstance(inner, dict) else data
    charged = order.get("average_fee_paid")
    if charged is None:
        # Says nothing about what filled: this function does not read the
        # fill counts (DR-20)
        print(
            "Fee check: response carried no average_fee_paid, so there is no charged fee "
            "to compare (the raw response body and the verdict below, not this line, say "
            "what filled)."
        )
        return
    model_price = _fee_model_price(order, price_str)
    if model_price is None:
        print(
            f"Fee check: exchange average_fee_paid=${charged} per contract (no readable "
            f"average fill price or limit price {price_str!r} to evaluate the fee model at)"
        )
        return
    price, price_label = model_price
    # Fee per contract before any rounding
    unrounded = config.TAKER_FEE_RATE * price * (1.0 - price)
    # The bot's own fee for one whole contract (what trade sizing uses), at
    # the full fee: the probe reads no series listing, so it has no series
    # fee multiplier for the market
    multiplier = _PROBE_FEE_MULTIPLIER
    whole_contract = config.fee_leg_exact(1, price, multiplier=multiplier)
    print(
        f"Fee check (informational, no verdict), per contract at p={price} ({price_label}): "
        f"exchange average_fee_paid=${charged} per contract | "
        f"model TAKER_FEE_RATE*p*(1-p) = ${unrounded:.6f} per contract before rounding | "
        f"config.fee_leg_exact(1, {price}) = ${whole_contract:.2f} for one whole contract, "
        f"rounded up to the cent | every model figure here is the full fee (fee multiplier "
        f"{multiplier:g}): the probe reads no series listing, so it does not know the "
        "market's series fee multiplier"
    )
    # The model rounded as Kalshi rounds this order, at each amount
    rounded = " or ".join(
        f"${_order_rounded_fee_per_contract(price, step):.4f} per contract at ${step} precision"
        for step in FEE_BALANCE_PRECISIONS
    )
    print(
        "  Kalshi rounds each order's total fee up to the account's balance precision "
        "(rebating the excess later), and average_fee_paid includes that rounding: on "
        f"this {PROBE_COUNT_STR}-contract order the model comes to {rounded}."
    )


def _position_unknown(position: Any) -> bool:
    """
    Say whether a position reading tells nothing: None (the lookup failed) or
    a number that is not finite (the listing sent something like "NaN").

    Args:
        position (Any): A reading from trader._position_count.

    Returns:
        bool: True when the reading is unknown.
    """
    return position is None or not math.isfinite(position)


def _reread_on_schedule(
    client: Any, ticker: str, observed: float | None,
    keep_reading: Callable[[float | None], bool],
) -> float | None:
    """
    Read a position again on the live bot's ledger-lag schedule, printing each re-read.

    Kalshi's positions ledger can trail a fill, so while keep_reading says
    the latest reading settles nothing, this waits the next pause of
    config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS (1, 2 and 4 s, at most 7 s
    in all) and reads the position again, stopping at the first reading
    keep_reading accepts. It goes through trader._reread_position, the one
    re-read loop the live bot's buy-leg checks use, so every probe step
    waits as long as the live bot would before its verdict. Each re-read is
    printed as "Position after re-read: …".

    The retried trader._position_count is used, as in every other probe
    read: the probe is human-supervised with 0.01 contracts at stake and no
    unhedged-window latency budget, so a transient 429 must not read as
    "state unknown". Each read can therefore also spend about 62 s in
    backoff.

    Args:
        client (Any): Authenticated prod KalshiClient.
        ticker (str): The market to read.
        observed (float | None): The reading already taken and printed.
        keep_reading (Callable[[float | None], bool]): True for a reading
            that settles nothing and should be read again. The buy steps
            pass the live bot's own rule (trader._position_unsettled), the
            closing and reporting reads a test of their own.

    Returns:
        float | None: The last reading: the first one keep_reading accepted,
            or the one after the last pause. None means the lookup failed.
    """
    def read() -> float | None:
        """Read the position once more and print it."""
        # Cross-module: the account's ledger is the evidence the step judges
        value = trader._position_count(client, ticker)
        print(f"Position after re-read: {value}")
        return value

    # Cross-module: the live bot's one re-read loop, on its schedule; the
    # probe judges the last reading, as the V2 NO-mapping check does
    return trader._reread_position(read, observed, keep_reading).last


def _recheck_and_report_position(
    client: Any, ticker: str, observed: float | None
) -> float | None:
    """
    Re-read a flat-or-unreadable position on the live schedule, then name which
    of three states the account is in.

    THE SINGLE DEFINITION of the re-read-and-report tail, so that the callers
    that do run it cannot drift apart. The mapping steps reach it from THREE places:
    `_non_object_body_fail` (a 2xx body that is not a JSON object at all —
    DR-58, itself reached from the three readers it guards),
    `_step_no_mapping`'s unreadable-fill-counts branch (a genuine JSON object
    whose `fill_count`/`remaining_count` cannot be read — DR-60), and
    `_step_no_mapping`'s fill-or-kill invariant-violation branch (counts that
    ARE readable but describe a partial fill, an over-fill or a stale
    remainder — DR-20). The first two used to disagree: the first re-read and
    printed three distinct outcomes, while the second decided from a SINGLE
    un-refreshed read and printed nothing at all unless that read was truthy —
    so a lagging ledger and a FAILED lookup both came out as silence while a
    real 0.01 position was open on the production account.
    `_step_yes_close` uses it in the same three places for its YES buy, and
    after either of its submissions raises an error other than the kill response.

    FOUR OTHER BRANCHES sit in the same state and deliberately do NOT call
    this — recorded as residuals, not as coverage: `_step_unfillable_ask`'s own
    unreadable-fill-counts branch, which returns _FAIL above its only
    post-submission position read (that step was explicitly out of DR-60's
    scope; its ask is designed to be unfillable, but its own DR-58 comment
    already argues an unreadable 2xx body is not proof it was killed);
    `_step_unfillable_ask`'s `not killed` branch, the direct sibling of DR-20's
    new one, which names the counts and FAILs but decides its account report
    from a single un-refreshed read and never says FLATTEN; and the
    post-submission EXCEPTION handlers of `_step_unfillable_ask` and of the NO
    buy (`_step_no_mapping`), which likewise decide from a single
    un-refreshed read for any error other than the exchange's kill response
    (that one goes through _position_after_kill). Widening to them is a
    separate change, and the word
    "SINGLE DEFINITION" above is about this tail's ONE implementation, never a
    claim that every such branch runs it.

    The re-reads go on, after each pause of
    config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS (1, 2 and 4 s), while the
    reading is `None` (the lookup itself failed) or an exact `0`, which EXTENDS
    DR-21's read-after-write-lag reasoning rather than restating it: DR-21's
    own re-reads in `_step_no_mapping` stop at a failed lookup because a
    reading that moved is the evidence that step wants. Here neither `None`
    nor `0` is evidence of anything, and collapsing `None` into "flat" is
    precisely the silent branch this exists to prevent. A reading that moved
    is evidence and is NOT re-polled. A non-finite reading counts as None
    (_position_unknown), never as a position.

    The retried `trader._position_count` is used deliberately (never the
    single-shot `_position_count_once`): the probe is a human-supervised tool
    with 0.01 contracts at stake and no unhedged-window latency budget, so a
    transient 429 must not read as "state unknown". This is the same choice
    DR-21's re-reads make, and the same one that must never be copied into
    `trader._confirm_v2_no_mapping`.

    Args:
        client (Any): Authenticated prod KalshiClient.
        ticker (str): The market the order was submitted against.
        observed (float | None): The position the caller already read AND PRINTED —
            `float` (possibly 0) or `None` when that lookup failed. The caller
            prints it because only the caller knows what to call the read;
            this function prints only the re-reads and the verdict.

    Returns:
        float | None: The position it judged (the last re-read, if it made
            any). It prints what it found; the caller owns the verdict, always
            _FAIL.
    """
    # A ledger that reads flat (or fails) straight after a submission is
    # usually read-after-write lag, not proof of a kill: read it again on the
    # live bot's schedule while it still reads flat or unknown, before
    # concluding anything, as DR-21 established.
    observed = _reread_on_schedule(
        client, ticker, observed, lambda p: _position_unknown(p) or p == 0,
    )
    if _position_unknown(observed):
        print(
            f"*** Could not read the position on {ticker}. CHECK IT MANUALLY and "
            "FLATTEN ANYTHING YOU FIND. ***"
        )
    elif observed:
        print(
            f"*** A {observed} position is OPEN on {ticker}. FLATTEN IT MANUALLY in "
            "the Kalshi UI. ***"
        )
    else:
        print(f"The account reads flat on {ticker} — nothing to flatten.")
    return observed


def _non_object_body_fail(client: Any, ticker: str, data: Any, label: str) -> str:
    """
    Report a submitted order whose 2xx body is not a JSON object, and check the
    account.

    It guards the three submission-response readers of fill fields: the NO
    buy, the unfillable ask and the YES buy. The NO close's body is only
    printed, and `_sale_reply_problem` reads the YES sale's reply without raising.

    `_http.signed_request_json` is annotated `-> Any` and does not narrow a 2xx
    body to a dict, so `"accepted"`, `[]`, `123`, `true` or a literal `null` all
    reach the caller as a `str`/`list`/`int`/`bool`/`None`. Every consumer below
    the submission calls `data.get(...)` — `_fill_counts` at each guarded read
    and `_report_fee` after the NO and YES buys — so such a body used to raise an
    uncaught `AttributeError` IMMEDIATELY AFTER A REAL ORDER HAD BEEN
    SUBMITTED: the probe died on a traceback with no position read, no
    flatten-it-manually warning (and, in `_step_no_mapping`, no reduce-only
    close), and a real position was left open with nothing to tell the operator
    it existed (DR-58). The close is NOT restored here — it rests on the very
    mapping this unreadable body proves nothing about, so the position is left
    for a human, as a disproven mapping already leaves it. A 2xx proves the
    order reached the exchange, so it MAY have filled
    — the same reading `trader._execute_transfer` takes of a non-object 2xx
    transfer body (DR-05), and the opposite of the ORDER-submission readers in
    `trader.py`, which must stay loud because raising there routes
    `_execute_one` into its position-DELTA resolution path. No such caller
    exists above the probe, so raising here resolves nothing.

    The position is read here and handed to `_recheck_and_report_position`,
    which re-reads it on the live schedule (1, 2 and 4 s) while it reads flat
    or unreadable and then prints all three outcomes
    distinctly — an unreadable position, an open position, and a genuinely flat
    account. That helper is shared with `_step_no_mapping`'s
    unreadable-fill-counts branch, which is the same epistemic state one step
    later (DR-60); see its docstring for why the re-read fires on `None` too.

    Args:
        client (Any): Authenticated prod KalshiClient.
        ticker (str): The market the order was submitted against.
        data (Any): The non-dict 2xx body, for its type name.
        label (str): Which submission this was, e.g. "NO buy", for the message.

    Returns:
        str: Always _FAIL — the body cannot be read, so nothing is proven and a
            position may be open.
    """
    print(
        f"{_FAIL}: the 2xx {label} response body was {type(data).__name__}, not a JSON "
        "object, so its fill fields cannot be read — the order MAY have filled."
    )
    # Cross-module: the account's ledger is the only remaining evidence about
    # what this order did.
    stranded = trader._position_count(client, ticker)
    print(f"Position after the non-object {label} response: {stranded}")
    # Shared with _step_no_mapping's unreadable-fill-counts branch: the one
    # definition of "re-read a flat-or-unreadable ledger, then say which of the
    # three states the account is in" (DR-60).
    _recheck_and_report_position(client, ticker, stranded)
    return _FAIL


def _kill_response_text(exc: Any) -> str:
    """
    Describe the exchange's fill-or-kill kill response in one line.

    Prints only the status and the body, never str(exc): the SDK's own string
    spreads the whole header dict over several lines, and the body is what
    names the kill.

    Args:
        exc (Any): An exception trader._is_fok_kill accepted.

    Returns:
        str: "HTTP <status> <body>". A body in bytes is decoded as UTF-8, with
            any byte that cannot be decoded replaced.
    """
    body = exc.body
    if isinstance(body, (bytes, bytearray)):
        body = bytes(body).decode("utf-8", errors="replace")
    return f"HTTP {exc.status} {body}"


def _position_after_kill(client: Any, ticker: str, label: str) -> float | None:
    """
    Read the position after the exchange killed a fill-or-kill, re-reading it
    on the live schedule unless it is exactly flat.

    A kill response means the order was rejected before it matched, and all
    order steps refuse to run unless the account starts flat, so the expected
    read is exactly 0 — and a ledger lagging behind a fill could only show that
    flat start. A first read that is not exactly 0 — a failed lookup, or a
    position the kill response cannot explain — is read again after each pause
    of config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS (1, 2 and 4 s) until it
    reads flat, and the last reading is what the caller judges. When a first
    read that named a position is followed by a flat re-read, a note says the
    verdict rests on the re-read, so the anomaly stays in the evidence. A
    first read of exactly 0 is the expected answer and is not re-polled. Every
    read is printed.

    The retried trader._position_count is used, as in every other probe read:
    the probe is human-supervised with 0.01 contracts at stake, so a transient
    429 must not read as "state unknown".

    Args:
        client (Any): Authenticated prod KalshiClient.
        ticker (str): The market the killed order was submitted against.
        label (str): Which order was killed, e.g. "NO buy", for the message.

    Returns:
        float | None: The position the caller judges — the first read when it
            is exactly 0, otherwise the last re-read. None means the lookup
            failed.
    """
    # Cross-module: the account's ledger is the only evidence of what the
    # killed order did.
    first = trader._position_count(client, ticker)
    print(f"Position after the {label} kill response: {first}")
    if first == 0:
        return first
    # A failed lookup or an unexplained position: read it again on the live
    # bot's schedule until it reads flat, before judging, as the DR-21
    # re-read does.
    after = _reread_on_schedule(client, ticker, first, lambda p: p != 0)
    if first is not None and after == 0:
        print(
            f"NOTE: the first read ({first}) was not flat, although a kill response "
            "means nothing filled and the account started flat. The verdict below "
            "rests on the re-read — check the account if in doubt."
        )
    return after


def _step_no_mapping(client: Any, ticker: str, assume_yes: bool, dest_shard: int) -> str:
    """
    THE CORE GATE: verify that an `ask` opens a NO position and reduce_only
    closes it.

    Sequence, all of it against the live account:
      1. Fetch the market and its order book; derive the NO ask price from the
         resting YES bids (buying NO at p == selling YES at 1 - p).
      2. Confirm the account is FLAT on this ticker — the probe's whole verdict
         is "which way did the position move", which is meaningless otherwise.
      3. Submit the NO-buy body built by trader._build_no_order_v2 (side "ask"
         per _V2_LEG_SIDE). A 2xx body that is not a JSON object is a FAIL that
         still checks the account (_non_object_body_fail), never a traceback
         out of the fill readers (DR-58). A body that IS an object but whose
         fill_count/remaining_count cannot be read is the same epistemic state
         one step later — a real order, a 2xx, and no idea what it did — and
         takes the same remedy through the shared
         _recheck_and_report_position: the ledger is read again on the live
         schedule and the account is reported as unreadable, open or
         genuinely flat, where this
         branch used to decide from one un-refreshed read and print nothing at
         all for the first two (DR-60). The verdict stays FAIL. The exchange's
         kill response — HTTP 409 fill_or_kill_insufficient_resting_volume,
         recognised by trader._is_fok_kill — is a kill like a 2xx with nothing
         filled: the position is read (and read again on the live schedule
         when it is not exactly 0, _position_after_kill), NEUTRAL when flat,
         FAIL with a
         FLATTEN warning otherwise. Any other error is a FAIL.
      3a. Classify the readable counts into THREE outcomes, not two: a
         complete fill, a true kill (nothing filled, the full count still
         remaining), and anything else — a partial fill, an over-fill or a
         stale remainder. That third class is a fill-or-kill invariant
         violation, so it FAILs naming the actual counts and reports the
         account through the same _recheck_and_report_position tail. It used
         to collapse into "not filled" and, with a lagging ledger, print
         "killed unfilled and the account is still flat" and exit NEUTRAL
         while a real fraction of a contract was open (DR-20). Judging on
         BOTH counts is deliberately stricter on remaining_count than
         trader._v2_fill_status, which never reads it — see the comment at the test.
      4. Re-read the position. PASS half one iff it went NEGATIVE, which is
         Kalshi's unified-ledger convention for a NO position. A position of
         exactly 0 (or one that is not a finite number) after a reported full
         fill is read again after each pause of
         config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS (1, 2 and 4 s),
         stopping at the first reading that moved, by the live bot's own rule
         (trader._position_unsettled), before any of the sign branches run: an
         unmoved ledger straight after a fill is usually read-after-write lag,
         the same assumption trader._confirm_v2_no_mapping makes (DR-21). A POSITIVE position
         means the hypothesis is WRONG — the ask opened YES exposure — and the
         closing order is then NOT submitted, because its own mapping
         (reduce_only bid nets a NO position to flat) rests on the same
         disproven assumption and would add to the wrong exposure instead.
      5. Submit the closing body from trader._build_rollback_order_v2 (side
         "bid", reduce_only=True, time_in_force "immediate_or_cancel"), priced
         at the top of this market's own grid, so the close crosses whatever
         is resting on the book (see _no_close_body). PASS half two
         iff the position returns to 0. A position that is not exactly 0
         straight after the close is read again on the same schedule until it
         reads flat, and the last reading is judged, because the ledger can
         lag a fill. This is the step's SECOND submission
         and it needs no _non_object_body_fail guard: its 2xx body is only
         handed to _emit (typed Any — it just pretty-prints), and the verdict
         comes from trader._position_count, so there is no data.get(...) on
         it to raise. Add the guard here if a future edit starts reading fill
         fields off close_data (DR-58).

    Args:
        client (Any): Authenticated prod KalshiClient.
        ticker (str): Liquid, cheap market chosen by the operator.
        assume_yes (bool): Skip the interactive confirmations (--yes).
        dest_shard (int): Unused — shared step signature.

    Returns:
        str: _PASS only when the position went negative AND came back to zero;
            _FAIL on any contrary evidence, an error, a 2xx response body that
            cannot be read (a non-object body, or an object whose fill counts
            are missing), a readable response that is neither a complete fill
            nor a true kill (a fill-or-kill invariant violation — DR-20), or a
            position left open — this includes declining the SECOND (closing)
            confirmation, since a real position is open by then and declining
            to close it is not a neutral outcome; _NEUTRAL only when the step
            never reached a verdict with no position at risk: no liquidity, a
            TRUE kill (nothing filled, the full count remaining — or the
            exchange's HTTP 409 kill response) against a genuinely flat
            account, or declining the FIRST (opening) confirmation, before any
            order was submitted.
    """
    print("\n===== STEP: no-mapping (the V2 NO-leg mapping gate) =====")

    raw, market = _fetch_market(client, ticker)
    if market is None:
        print(f"{_FAIL}: no market returned for ticker {ticker!r}.")
        return _FAIL
    _emit("RAW MARKET PAYLOAD", raw)
    print(
        f"Parsed: exchange_index={market.exchange_index} "
        f"price_level_structure={market.price_level_structure!r} "
        f"price_ranges={market.price_ranges}"
    )

    # Same order-book reader the live scanner uses, including its strict
    # container/side-key generation matching.
    book = scanner._fetch_orderbook(client, ticker)
    if book is None:
        print(f"{_NEUTRAL}: order book unavailable for {ticker} — nothing to price against.")
        return _NEUTRAL
    _emit("ORDER BOOK (raw bid arrays)", book)

    # YES bids are exactly the levels a sell-YES (ask) order can hit, and the
    # scanner already expresses them as NO ask levels via the 1-P complement.
    no_levels = scanner._bids_to_ask_levels(book["yes"])
    if not no_levels:
        print(
            f"{_NEUTRAL}: no resting YES bids on {ticker} — an ask has nothing to cross "
            "with. Pick a more liquid ticker."
        )
        return _NEUTRAL
    no_price, no_qty = no_levels[0]
    print(
        f"Best NO ask (from the top YES bid): {no_price:.4f} for {no_qty} contracts "
        f"— i.e. a resting YES bid at {1.0 - no_price:.4f}"
    )

    # Ground truth for the whole verdict: the account must start flat.
    start = trader._position_count(client, ticker)
    print(f"Starting position on {ticker}: {start}")
    if start != 0:
        print(
            f"{_FAIL}: probe must start FLAT on {ticker} (position={start}; None means the "
            "lookup itself failed). Pick another ticker: the position may be one the bot "
            "holds, so never close it for the probe."
        )
        return _FAIL

    # THE HYPOTHESIS UNDER TEST — the same builder the live path would call.
    body = _no_buy_body(market, no_price)
    _emit("REQUEST BODY (NO buy — hypothesis: an ask opens a NO position)", body)
    if not _confirm(
        assume_yes,
        f"Submit a fill-or-kill {body['side'].upper()} (sell YES) on {ticker} for "
        f"{PROBE_COUNT_STR} contracts at a limit of {body['price']} on shard "
        f"{body['exchange_index']}. Under the hypothesis this BUYS {PROBE_COUNT_STR} NO "
        f"at about {no_price:.4f} — worst case about one cent of exposure. The top "
        f"resting YES bid is {1.0 - no_price:.4f}, so this limit should cross and fill.",
    ):
        return _NEUTRAL

    kill = None
    try:
        # Same transport/path/no-retry contract as the live path — one attempt.
        data = _submit_probe_order(client, body)
    except Exception as exc:
        if not trader._is_fok_kill(exc):
            print(f"{_FAIL}: NO-buy submission raised: {exc}")
            after_err = trader._position_count(client, ticker)
            print(f"Position after the error: {after_err}")
            if after_err:
                print(
                    "*** The order may still have filled — a position is open on "
                    f"{ticker}. FLATTEN IT MANUALLY in the Kalshi UI. ***"
                )
            return _FAIL
        kill = exc
    if kill is not None:
        # The exchange's kill response (trader._is_fok_kill, the one definition
        # the live path reads too): nothing crossed, so the mapping is
        # unproven — the same outcome as a 2xx with nothing filled, judged on
        # the account, read again on the live schedule while it is not flat.
        print(f"The exchange killed the fill-or-kill NO buy: {_kill_response_text(kill)}")
        after = _position_after_kill(client, ticker, "NO buy")
        if after == 0:
            print(
                f"{_NEUTRAL}: the fill-or-kill was killed unfilled (HTTP "
                f"{config.V2_FOK_KILL_HTTP_STATUS} {config.V2_FOK_KILL_ERROR_CODE}) and "
                "the account is flat, so the mapping is unproven. Pick a more liquid "
                "ticker and re-run."
            )
            return _NEUTRAL
        print(
            f"{_FAIL}: the exchange reported a kill but the position on {ticker} is "
            f"{after} after 7 s of re-reads (None means the lookup failed). "
            "Do not trust either signal. *** CHECK THE ACCOUNT and FLATTEN ANY POSITION "
            "YOU FIND. ***"
        )
        return _FAIL
    _emit("RAW RESPONSE (NO buy)", data)
    if not isinstance(data, dict):
        # A 2xx body that is not an object cannot be read by _fill_counts /
        # _report_fee below, and letting their .get() raise here would skip the
        # position read AND the reduce-only close, stranding a real position
        # with no operator warning (DR-58).
        return _non_object_body_fail(client, ticker, data, "NO buy")

    fill, remaining = _fill_counts(data)
    # TWO orthogonal questions, never one boolean: `filled` answers "was this a
    # complete fill" and `conforming` answers "is this a shape fill-or-kill is
    # allowed to produce at all". Together they name the three readable
    # outcomes the branches below dispatch on — complete fill, true kill,
    # invariant violation — plus the unreadable one (`filled = None`).
    # Collapsing everything non-full into `filled = False` reported a PARTIAL
    # fill (0.005 filled, 0.005 remaining) as a clean kill, skipped the DR-21
    # re-read — which is gated on `filled` — and printed "killed unfilled and
    # the account is still flat" while a real 0.005 position was open on the
    # production account (DR-20). The sibling step _step_unfillable_ask already
    # classified this way. `conforming` is left True in the unreadable case and
    # is only safe to read because the `filled is None` branch below returns
    # BEFORE it is tested — keep that order, or an unreadable body falls
    # through to the "still flat" NEUTRAL and reintroduces DR-60.
    filled: bool | None
    conforming = True
    if fill is None or remaining is None:
        # Same reading the live path forces: unparseable fill fields mean the
        # outcome is UNKNOWN, not that nothing filled.
        print(f"{_FAIL}: response carried no readable fill_count/remaining_count.")
        filled = None
    else:
        filled = remaining == 0 and fill == PROBE_COUNT
        # A fill-or-kill either fills completely or comes back with the full
        # count still remaining. Anything else is an invariant violation and is
        # exactly what this probe exists to catch before real size flows.
        # ATTRIBUTION, precisely, because the FAIL below quotes it: trader's
        # _v2_fill_status reads the fill count (and, on a buy leg, the
        # status, which it refuses only on a zero fill), so it raises —
        # rather than guess a status — on a PARTIAL or an OVER-fill, where
        # fill_count is neither the requested count nor zero. It never reads
        # remaining_count at all, so a STALE REMAINDER (fill_count == count
        # with a non-zero remaining_count) books as "executed" there, and a
        # kill whose remaining_count is not the full count books as
        # "canceled", unless the reply's status, or its two count fields,
        # contradict that. This test reads BOTH counts, so the probe deliberately
        # holds a STRICTER contract than the live reader on exactly those two
        # shapes: an unexpected remaining_count is itself a finding on the one
        # gate that decides whether the bot stays on V2, and the sibling
        # _step_unfillable_ask has tested both counts since it was written, so
        # the two steps agree about what a kill is.
        conforming = filled or (fill == 0 and remaining == PROBE_COUNT)

    after = trader._position_count(client, ticker)
    print(f"Position after the NO buy: {after}")
    if filled:
        # Read-after-write lag is the usual cause of a position that has not
        # moved, exactly as trader._confirm_v2_no_mapping assumes: read it
        # again here, before any of the sign branches below, on the live
        # check's own schedule and stopping rule (trader._position_unsettled:
        # while it reads unchanged from the start or not as a finite number,
        # stopping at the first reading that moved or a failed lookup), so
        # the verdict rests on the reading the live bot would judge and a
        # re-read that comes back positive (mapping disproven) or None
        # (lookup failed) still takes its own branch instead of falling
        # through (DR-21). This is deliberately NOT
        # _recheck_and_report_position: that helper reports a terminal FAIL,
        # while this re-read feeds the sign branches below, and its gate is
        # narrower (`filled` truthy, and never on a failed first lookup,
        # which has its own `_position_unknown(after)` branch). Collapsing
        # the two would silently change the `filled is True` path.
        after = _reread_on_schedule(
            client, ticker, after, lambda p: trader._position_unsettled(start, p),
        )
    _report_fee(data, body["price"])

    if filled is None:
        # The order went out, the exchange returned 2xx, and the body cannot
        # say what happened — the same state _non_object_body_fail handles one
        # step earlier, so it takes the same remedy (DR-60). This branch used
        # to decide from the single un-refreshed read above (the DR-21 re-read
        # is gated on `filled`, which is falsy here) and to print nothing for
        # either a lagging ledger or a FAILED lookup, while a real 0.01
        # position could be open.
        _recheck_and_report_position(client, ticker, after)
        return _FAIL
    if not conforming:
        # A real order, a 2xx, and a response the fill-or-kill contract says
        # cannot happen: the counts are readable but describe a partial fill,
        # an over-fill or a stale remainder. Never NEUTRAL and never a claim
        # that the account is flat — some of the order may have landed, so the
        # ledger is re-read and reported through the same shared tail the
        # unreadable-body branches use (DR-20).
        print(
            f"{_FAIL}: the fill-or-kill neither filled completely nor came back killed — "
            f"fill_count={fill} remaining_count={remaining} against a count of "
            f"{PROBE_COUNT_STR}. A fill-or-kill may only do one of those two things. The "
            "live path raises rather than guess a status whenever fill_count is neither "
            "the requested count nor zero (trader._v2_fill_status), but it reads no "
            "remaining_count at all — so a surprise confined to that field would pass it "
            "as a clean fill or a clean kill. This probe checks both counts deliberately. "
            f"*** CHECK THE ACCOUNT. *** {_REMEDY}"
        )
        _recheck_and_report_position(client, ticker, after)
        return _FAIL
    if not filled:
        if after == 0:
            print(
                f"{_NEUTRAL}: the fill-or-kill was killed unfilled and the account is still "
                "flat, so the mapping is unproven. Pick a more liquid ticker and re-run."
            )
            return _NEUTRAL
        print(
            f"{_FAIL}: the response reported no fill but the position is {after}. "
            "Do not trust either signal — check the account manually."
        )
        return _FAIL
    if _position_unknown(after):
        # An unknown reading passes no sign test: never fall through to "half one confirmed"
        print(
            f"{_FAIL}: the order filled but the position lookup failed or did not read as "
            f"a number ({after}) — state unknown."
        )
        return _FAIL
    if after > 0:
        print(
            f"{_FAIL}: *** HYPOTHESIS DISPROVEN *** the ask filled and opened a POSITIVE "
            f"(YES) position of {after} on {ticker}. 'ask' does NOT open a NO position, so "
            "trader._V2_LEG_SIDE takes the wrong side of the market. The reduce_only "
            "unwind is NOT being submitted — it rests on the same disproven mapping and "
            f"would add to this exposure. *** A POSITION IS OPEN ON {ticker}. *** {_REMEDY}"
        )
        return _FAIL
    if after == 0:
        print(
            f"{_FAIL}: the response reported a complete fill but the position on {ticker} is "
            "still 0 after 7 s of re-reads. Neither signal is trustworthy — check "
            "the account manually and FLATTEN ANY POSITION YOU FIND."
        )
        return _FAIL

    print(
        f"Half one CONFIRMED: the ask filled and opened a NEGATIVE position ({after}), "
        "which is Kalshi's convention for a NO position."
    )

    # Half two: does a reduce_only bid net that NO position back to flat?
    close_body = _no_close_body(market)
    _emit("REQUEST BODY (NO close — hypothesis: reduce_only bid nets to flat)", close_body)
    if not _confirm(
        assume_yes,
        f"Submit a {close_body['side'].upper()} on {ticker} for "
        f"{PROBE_COUNT_STR} contracts at a limit of {close_body['price']} with "
        f"time_in_force={close_body['time_in_force']} and reduce_only=true, to "
        f"close the {after} position just opened.",
    ):
        print(
            f"{_FAIL}: declined at the prompt while a {after} position is OPEN on {ticker}. "
            "*** FLATTEN IT MANUALLY. ***"
        )
        return _FAIL

    try:
        close_data = _submit_probe_order(client, close_body)
    except Exception as exc:
        print(
            f"{_FAIL}: the closing order raised: {exc}. *** A {after} position may still be "
            f"OPEN on {ticker} — CHECK THE ACCOUNT. ***"
        )
        return _FAIL
    _emit("RAW RESPONSE (NO close)", close_data)

    final = trader._position_count(client, ticker)
    print(f"Position after the close: {final}")
    # The positions ledger can lag a fill, so a close that really flattened
    # the account can still read as the open position (or as a failed
    # lookup). Read it again on the live bot's schedule until it reads flat,
    # and judge the last reading, as the DR-21 re-read after the NO buy does.
    final = _reread_on_schedule(client, ticker, final, lambda p: p != 0)
    if final != 0:
        print(
            f"{_FAIL}: the reduce_only bid did NOT return the position to flat (position="
            f"{final}; None means the lookup failed). *** CHECK THE ACCOUNT MANUALLY. *** "
            f"{_REMEDY}"
        )
        return _FAIL

    print(
        f"{_PASS}: an ask opened a NO position (negative) and a reduce_only bid returned "
        "the account to flat. The buy-NO ask and the NO-closing bid of "
        "trader._V2_LEG_SIDE are confirmed against the live API."
    )
    return _PASS


def _step_unfillable_ask(client: Any, ticker: str, assume_yes: bool, dest_shard: int) -> str:
    """
    Verify fill-or-kill kill semantics (and the ask's price-cap direction).

    Submits an ask at the highest tradeable level of the market's own grid
    (trader._v2_top_of_grid_price — one tick below 1). An ask's limit is the
    MINIMUM proceeds accepted per contract, so demanding almost the full dollar
    to sell one YES is above any realistic resting bid and the order cannot
    fill. Two things are proven at once: that a FoK that cannot fill comes back
    killed (rather than resting, or partially filling), and that the ask's
    limit really is a floor on proceeds — the direction
    trader._v2_limit_price's ceiling quantization assumes. The exchange's kill
    is an HTTP 409 error with the code fill_or_kill_insufficient_resting_volume
    (recognised by trader._is_fok_kill); a 2xx with nothing filled and the full
    count remaining is accepted as a kill too. After the kill response the
    position is read, and read again on the live schedule while it is not
    exactly 0 — a failed lookup, or a position the kill cannot explain
    (_position_after_kill).

    Args:
        client (Any): Authenticated prod KalshiClient.
        ticker (str): Market to submit against.
        assume_yes (bool): Skip the interactive confirmation (--yes).
        dest_shard (int): Unused — shared step signature.

    Returns:
        str: _PASS when the order came back killed — the exchange's kill
            response, or a 2xx with zero filled and the full count remaining —
            and the account is flat; _FAIL if anything filled, any other error
            came back, the account is not flat after a kill response and its
            re-read,
            the response/position disagrees, the 2xx body is not a JSON object
            (unreadable is not proof of a kill — DR-58), or the market could
            not be read at all (no market means no order was even attempted);
            _NEUTRAL
            only if the operator declined the interactive confirmation.
    """
    print("\n===== STEP: unfillable-ask (fill-or-kill kill semantics) =====")

    raw, market = _fetch_market(client, ticker)
    if market is None:
        print(f"{_FAIL}: no market returned for ticker {ticker!r}.")
        return _FAIL
    _emit("RAW MARKET PAYLOAD", raw)

    start = trader._position_count(client, ticker)
    print(f"Starting position on {ticker}: {start}")
    if start != 0:
        print(f"{_FAIL}: probe must start FLAT on {ticker} (position={start}).")
        return _FAIL

    # Top of the market's own grid, via the same helper the live rollback uses:
    # the highest tradeable level (e.g. "0.9900" on a whole-cent market).
    price_str = trader._format_price(trader._v2_top_of_grid_price(market))

    # "Unfillable" is only true while no resting YES bid meets the limit. On a
    # near-settled market the top bid can sit AT the top of the grid — the ask
    # would then genuinely fill (a real position) and the step would misreport
    # broken FoK semantics. Refuse to run rather than manufacture a false FAIL.
    book = scanner._fetch_orderbook(client, ticker)
    if book is None:
        print(f"{_NEUTRAL}: order book unavailable for {ticker} — cannot prove the "
              "ask would be unfillable.")
        return _NEUTRAL
    yes_bids = [Decimal(str(level[0])) for level in (book.get("yes") or [])]
    if yes_bids and max(yes_bids) >= Decimal(price_str):
        print(
            f"{_NEUTRAL}: the top resting YES bid ({max(yes_bids)}) meets the "
            f"top-of-grid limit {price_str} — the ask would actually FILL here. "
            "Pick a market trading well below the top of its grid and re-run."
        )
        return _NEUTRAL

    body = _no_buy_body(market, 0.5)
    # Price override (module header, PRICE OVERRIDE): the deliberately
    # unfillable price replaces the builder's capped one — everything else in
    # the body stays the builder's.
    body["price"] = price_str
    _emit("REQUEST BODY (deliberately unfillable ask)", body)
    if not _confirm(
        assume_yes,
        f"Submit a fill-or-kill ASK on {ticker} for {PROBE_COUNT_STR} contracts at a limit "
        f"of {price_str} — the top of the grid, i.e. demanding almost the full dollar to "
        "sell one YES. No resting bid can meet that, so this MUST come back killed with "
        "nothing filled. Expected exposure: zero.",
    ):
        return _NEUTRAL

    kill = None
    try:
        data = _submit_probe_order(client, body)
    except Exception as exc:
        if not trader._is_fok_kill(exc):
            print(f"{_FAIL}: submission raised: {exc}")
            print(f"Position after the error: {trader._position_count(client, ticker)}")
            return _FAIL
        kill = exc
    if kill is not None:
        # The exchange's kill response (trader._is_fok_kill, the one definition
        # the live path reads too) is the outcome this step expects; the
        # account decides the verdict, read again on the live schedule while
        # it is not flat.
        print(f"The exchange killed the fill-or-kill ask: {_kill_response_text(kill)}")
        after = _position_after_kill(client, ticker, "unfillable ask")
        if after == 0:
            print(
                f"{_PASS}: the exchange rejected the fill-or-kill with HTTP "
                f"{config.V2_FOK_KILL_HTTP_STATUS} {config.V2_FOK_KILL_ERROR_CODE} — its "
                "kill response — so nothing filled, and the account is flat. Kill "
                "semantics and the ask's proceeds-floor direction are confirmed."
            )
            return _PASS
        print(
            f"{_FAIL}: the exchange reported a kill but the position on {ticker} is "
            f"{after} after 7 s of re-reads (None means the lookup failed). "
            "*** CHECK THE ACCOUNT. ***"
        )
        return _FAIL
    _emit("RAW RESPONSE (unfillable ask)", data)
    if not isinstance(data, dict):
        # The ask was MEANT to be unfillable, but an unreadable 2xx body is not
        # proof that it was killed — a 2xx proves only that the order reached
        # the exchange. Check the account instead of raising out of
        # _fill_counts' .get() (DR-58).
        return _non_object_body_fail(client, ticker, data, "unfillable ask")

    fill, remaining = _fill_counts(data)
    if fill is None or remaining is None:
        print(f"{_FAIL}: response carried no readable fill_count/remaining_count.")
        return _FAIL
    killed = fill == 0 and remaining == PROBE_COUNT

    after = trader._position_count(client, ticker)
    print(f"Position after the unfillable ask: {after}")
    if not killed:
        print(
            f"{_FAIL}: the order did NOT come back killed — fill_count={fill} "
            f"remaining_count={remaining} against a count of {PROBE_COUNT_STR}. Either "
            "fill-or-kill does not behave as assumed or an ask's limit is not a floor on "
            "proceeds. *** CHECK THE ACCOUNT. ***"
        )
        return _FAIL
    if after != 0:
        print(
            f"{_FAIL}: the response reported a kill but the position is {after}. "
            "*** CHECK THE ACCOUNT MANUALLY. ***"
        )
        return _FAIL

    print(
        f"{_PASS}: the fill-or-kill came back with nothing filled and the full "
        f"{PROBE_COUNT_STR} remaining, and the account stayed flat. Kill semantics and the "
        "ask's proceeds-floor direction are confirmed."
    )
    return _PASS


def _sale_miss_text(held: Any, final: Any) -> str:
    """
    Say what the YES sale did, when it did not leave the account flat.

    Args:
        held (Any): The YES position the sale was sent to close (positive).
        final (Any): The position after the sale: not 0, possibly None or not finite.

    Returns:
        str: The sentence, naming the position.
    """
    if final is None:
        return "the position lookup failed, so whether anything was sold is unknown."
    if _position_unknown(final):
        return (
            f"the position did not read as a number ({final}), so whether anything was "
            "sold is unknown."
        )
    if final < 0:
        return (
            f"the position is {final}, a NO position: the ask sold past zero, which "
            "reduce_only should have stopped."
        )
    if final > held:
        return (
            f"the position grew from {held} to {final}: the ask added YES instead of "
            "selling it."
        )
    if final == held:
        return f"the position is still {final}: the ask sold nothing."
    return f"the position is {final}: the ask sold only part of the {held} held."


def _sale_reply_problem(data: Any) -> str | None:
    """
    Say how the YES sale's reply fails to report the 0.01 the account shows
    sold; None when it reports fill_count 0.01 and remaining_count 0.

    Live selling and trimming read a sale's count from the reply's fill_count
    when they can (trader._sale_fill_count), so the reply must report this
    sale; remaining_count is checked too. Never raises.

    Args:
        data (Any): The parsed 2xx reply to the sale.

    Returns:
        str | None: A phrase naming what the reply says, or None.
    """
    if not isinstance(data, dict):
        return (
            f"the sale's reply was {type(data).__name__}, not a JSON object, so it does "
            "not say how many sold"
        )
    fill, remaining = _fill_counts(data)
    # A non-finite count is unreadable too: a signalling NaN would raise below
    if fill is None or remaining is None or not (fill.is_finite() and remaining.is_finite()):
        return (
            "the sale's reply carried no readable fill_count/remaining_count "
            f"(fill_count={fill} remaining_count={remaining})"
        )
    if fill != PROBE_COUNT or remaining != 0:
        return (
            f"the sale's reply says fill_count={fill} remaining_count={remaining}, where "
            f"the account shows all {PROBE_COUNT_STR} sold"
        )
    return None


def _step_yes_close(client: Any, ticker: str, assume_yes: bool, dest_shard: int) -> str:
    """
    Verify the reduce-only ask that live selling and trimming send to sell a held YES.

    Against the live account, which must start FLAT on the ticker:
      1. Stop at NEUTRAL, before submitting anything, unless the order book
         shows both a YES ask to buy from and a YES bid to sell back into.
      2. Buy 0.01 YES with a fill-or-kill bid at the top of the grid
         (_yes_buy_body), judged as _step_no_mapping judges its NO buy.
      3. The position must then be POSITIVE (read again on the live schedule
         while a complete fill reads unchanged or not as a finite number);
         anything else is a FAIL and no sale is sent, since it shows no YES
         to sell (a reduce-only ask cannot close a NO position).
      4. Sell it with _yes_close_body. The position must then read exactly 0
         (read again on the live schedule until it does), else FAIL with
         _REMEDY.
      5. With the account flat, the sale's reply must report fill_count 0.01
         and remaining_count 0 (_sale_reply_problem), else FAIL.

    Each submission error is handled after its except clause ends, so a
    position read then cannot inherit the error as its cause (the retried
    read would mistake a fatal lookup error for a network fault and wait out
    its backoff).

    Args:
        client (Any): Authenticated prod KalshiClient.
        ticker (str): A liquid, cheap market the account holds nothing on.
        assume_yes (bool): Skip the interactive confirmations (--yes).
        dest_shard (int): Unused — shared step signature.

    Returns:
        str: _PASS only when the sale left the account flat and its reply reported
            the 0.01 sold. _NEUTRAL only when no position was ever at risk (no
            book, no YES ask or bid, a true kill of the buy on a flat account,
            or the buy's confirmation declined). _FAIL otherwise, a declined
            sale confirmation included.
    """
    print("\n===== STEP: yes-close (the reduce-only ask that sells a held YES) =====")

    raw, market = _fetch_market(client, ticker)
    if market is None:
        print(f"{_FAIL}: no market returned for ticker {ticker!r}.")
        return _FAIL
    _emit("RAW MARKET PAYLOAD", raw)
    print(
        f"Parsed: exchange_index={market.exchange_index} "
        f"price_level_structure={market.price_level_structure!r} "
        f"price_ranges={market.price_ranges}"
    )

    # Ground truth for the whole verdict: the account must start flat.
    start = trader._position_count(client, ticker)
    print(f"Starting position on {ticker}: {start}")
    if start != 0:
        print(
            f"{_FAIL}: probe must start FLAT on {ticker} (position={start}; None means the "
            "lookup itself failed). Pick another ticker: the position may be one the bot "
            "holds, so never close it for the probe."
        )
        return _FAIL

    # Same order-book reader the live scanner uses
    book = scanner._fetch_orderbook(client, ticker)
    if book is None:
        print(f"{_NEUTRAL}: order book unavailable for {ticker} — nothing to price against.")
        return _NEUTRAL
    _emit("ORDER BOOK (raw bid arrays)", book)
    # Cross-module: resting NO bids, read as the YES asks a YES bid can buy
    yes_asks = scanner._bids_to_ask_levels(book["no"], ticker)
    # Cross-module: resting YES bids (read as NO asks), which the sale sells into
    yes_bids_as_no_asks = scanner._bids_to_ask_levels(book["yes"], ticker)
    if not yes_asks:
        print(
            f"{_NEUTRAL}: no resting NO bids on {ticker}, so no YES ask — a YES bid has "
            "nothing to buy. Pick a more liquid ticker."
        )
        return _NEUTRAL
    if not yes_bids_as_no_asks:
        print(
            f"{_NEUTRAL}: no resting YES bids on {ticker} — the YES this step buys could "
            "not be sold back. Pick a more liquid ticker."
        )
        return _NEUTRAL
    yes_price, yes_qty = yes_asks[0]
    top_yes_bid = 1.0 - yes_bids_as_no_asks[0][0]
    print(
        f"Best YES ask (from the top NO bid): {yes_price:.4f} for {yes_qty} contracts; "
        f"best YES bid: {top_yes_bid:.4f}"
    )

    body = _yes_buy_body(market, yes_price)
    _emit("REQUEST BODY (YES buy — a bid opens a YES position)", body)
    if not _confirm(
        assume_yes,
        f"Submit a fill-or-kill {body['side'].upper()} (buy YES) on {ticker} for "
        f"{PROBE_COUNT_STR} contracts at a limit of {body['price']} (the top of the grid) "
        f"on shard {body['exchange_index']}. It buys {PROBE_COUNT_STR} YES at the resting "
        f"ask, about {yes_price:.4f} — worst case about one cent. The step then sells it "
        "back with a reduce-only ask.",
    ):
        return _NEUTRAL

    error = None
    try:
        # Same transport/path/no-retry contract as the live path — one attempt
        data = _submit_probe_order(client, body)
    except Exception as exc:
        error = exc
    if error is not None and trader._is_fok_kill(error):
        # The kill response (trader._is_fok_kill, the live path's one definition):
        # judged on the account, read again on the live schedule unless flat
        print(f"The exchange killed the fill-or-kill YES buy: {_kill_response_text(error)}")
        after = _position_after_kill(client, ticker, "YES buy")
        if after == 0:
            print(
                f"{_NEUTRAL}: the fill-or-kill was killed unfilled (HTTP "
                f"{config.V2_FOK_KILL_HTTP_STATUS} {config.V2_FOK_KILL_ERROR_CODE}) and "
                "the account is flat, so there is nothing to sell. Pick a more liquid "
                "ticker and re-run."
            )
            return _NEUTRAL
        print(
            f"{_FAIL}: the exchange reported a kill but the position on {ticker} is "
            f"{after} after 7 s of re-reads (None means the lookup failed). "
            "Do not trust either signal. *** CHECK THE ACCOUNT and FLATTEN ANY POSITION "
            "YOU FIND. ***"
        )
        return _FAIL
    if error is not None:
        # Any other error: the order may still have filled, so read the account
        print(f"{_FAIL}: YES-buy submission raised: {error}")
        stranded = trader._position_count(client, ticker)
        print(f"Position after the error: {stranded}")
        _recheck_and_report_position(client, ticker, stranded)
        return _FAIL
    _emit("RAW RESPONSE (YES buy)", data)
    if not isinstance(data, dict):
        # Not a JSON object: check the account rather than let .get() raise below
        return _non_object_body_fail(client, ticker, data, "YES buy")

    fill, remaining = _fill_counts(data)
    # `filled`: a complete fill; `conforming`: a reply a fill-or-kill may give.
    # `conforming` stays True on unreadable counts, safe only because the
    # `filled is None` branch below returns before it is tested.
    filled: bool | None
    conforming = True
    if fill is None or remaining is None:
        # Unreadable counts mean the outcome is unknown, never a non-fill
        print(f"{_FAIL}: response carried no readable fill_count/remaining_count.")
        filled = None
    else:
        filled = remaining == 0 and fill == PROBE_COUNT
        # A fill-or-kill fills in full or comes back with the full count remaining
        conforming = filled or (fill == 0 and remaining == PROBE_COUNT)

    after = trader._position_count(client, ticker)
    print(f"Position after the YES buy: {after}")
    if filled:
        # The ledger can lag a fill: read it again before the sign branches
        # below, on the live checks' schedule and stopping rule, as the NO
        # buy's re-read does
        after = _reread_on_schedule(
            client, ticker, after, lambda p: trader._position_unsettled(start, p),
        )
    _report_fee(data, body["price"])

    if filled is None:
        _recheck_and_report_position(client, ticker, after)
        return _FAIL
    if not conforming:
        print(
            f"{_FAIL}: the fill-or-kill neither filled completely nor came back killed — "
            f"fill_count={fill} remaining_count={remaining} against a count of "
            f"{PROBE_COUNT_STR}. A fill-or-kill may only do one of those two things. "
            f"*** CHECK THE ACCOUNT. *** {_REMEDY}"
        )
        _recheck_and_report_position(client, ticker, after)
        return _FAIL
    if not filled:
        if after == 0:
            print(
                f"{_NEUTRAL}: the fill-or-kill was killed unfilled and the account is still "
                "flat, so there is nothing to sell. Pick a more liquid ticker and re-run."
            )
            return _NEUTRAL
        print(
            f"{_FAIL}: the response reported no fill but the position is {after}. "
            "Do not trust either signal — check the account manually."
        )
        return _FAIL
    if _position_unknown(after):
        # An unknown reading shows no YES to sell, so the sale is not sent
        print(
            f"{_FAIL}: the order filled but the position lookup failed or did not read as "
            f"a number ({after}) — state unknown. The sale is NOT being submitted. "
            "*** CHECK THE ACCOUNT and FLATTEN ANY POSITION YOU FIND. ***"
        )
        return _FAIL
    if after < 0:
        print(
            f"{_FAIL}: the bid filled and opened a NEGATIVE (NO) position of {after} on "
            f"{ticker}: a bid did not buy YES, so trader._V2_LEG_SIDE's buy_yes takes the "
            "wrong side of the market. The sale is NOT being submitted — a reduce-only "
            f"ask cannot close a NO position. *** A POSITION IS OPEN ON {ticker}. *** "
            f"{_REMEDY}"
        )
        return _FAIL
    if after == 0:
        print(
            f"{_FAIL}: the response reported a complete fill but the position on {ticker} is "
            "still 0 after 7 s of re-reads. Neither signal is trustworthy — check "
            "the account manually and FLATTEN ANY POSITION YOU FIND."
        )
        return _FAIL

    print(
        f"The buy is CONFIRMED: the bid filled and opened a POSITIVE (YES) position "
        f"({after})."
    )

    # The order under test: the reduce-only ask live selling and live trimming send.
    close_body = _yes_close_body(market)
    _emit("REQUEST BODY (YES sale — the reduce-only ask live selling and trimming send)",
          close_body)
    if not _confirm(
        assume_yes,
        f"Submit an {close_body['side'].upper()} on {ticker} for {PROBE_COUNT_STR} "
        f"contracts at a limit of {close_body['price']} (the bottom of the grid) with "
        f"time_in_force={close_body['time_in_force']} and reduce_only=true, to sell the "
        f"{after} YES just bought into the resting YES bid (about {top_yes_bid:.4f}).",
    ):
        print(
            f"{_FAIL}: declined at the prompt while a {after} position is OPEN on {ticker}. "
            "*** FLATTEN IT MANUALLY. ***"
        )
        return _FAIL

    error = None
    try:
        close_data = _submit_probe_order(client, close_body)
    except Exception as exc:
        error = exc
    if error is not None:
        # The sale may still have filled, so read the account
        print(
            f"{_FAIL}: the reduce-only ask raised: {error}. A {after} YES position may "
            f"still be open on {ticker}."
        )
        stranded = trader._position_count(client, ticker)
        print(f"Position after the error: {stranded}")
        judged = _recheck_and_report_position(client, ticker, stranded)
        if judged != 0:
            # Not flat, or unknown: name what the sale did, as the verdict below does
            print(
                f"The reduce-only ask did NOT return the position to flat — "
                f"{_sale_miss_text(after, judged)} {_REMEDY}"
            )
        return _FAIL
    _emit("RAW RESPONSE (YES sale)", close_data)

    final = trader._position_count(client, ticker)
    print(f"Position after the sale: {final}")
    # The ledger can lag a fill: read it again on the live bot's schedule
    # until it reads flat, and judge the last reading
    final = _reread_on_schedule(client, ticker, final, lambda p: p != 0)
    if final != 0:
        print(
            f"{_FAIL}: the reduce-only ask did NOT return the position to flat — "
            f"{_sale_miss_text(after, final)} *** CHECK THE ACCOUNT MANUALLY. *** {_REMEDY}"
        )
        return _FAIL

    # Flat, so the YES was sold: the reply must now report that sale too
    reply_problem = _sale_reply_problem(close_data)
    if reply_problem is not None:
        print(
            f"{_FAIL}: the reduce-only ask returned the account to flat, so the {after} YES "
            f"was sold and there is nothing to flatten — but {reply_problem}. Live selling "
            "and live trimming take the number a sale sold from its reply's fill_count "
            "when they can read one (trader._sale_fill_count), and read the account only "
            "when they cannot, so do not turn live selling or rebalancing on until this reply "
            "is understood."
        )
        return _FAIL

    print(
        f"{_PASS}: a fill-or-kill bid opened a YES position, a reduce-only "
        "immediate-or-cancel ask sold it back to flat, and the sale's reply reported the "
        f"{PROBE_COUNT_STR} sold. The order live selling and live trimming send for a "
        "held YES (trader._build_sale_order_v2), and the fill_count they read from the "
        "reply, are confirmed against the live API."
    )
    return _PASS


def _transfer_leg(client: Any, source: int, dest: int, label: str) -> str | None | bool:
    """
    Execute one leg of the transfer round trip and report its id.

    Args:
        client (Any): Authenticated prod KalshiClient.
        source (int): exchange_index the funds leave.
        dest (int): exchange_index the funds arrive on.
        label (str): "outbound" or "return", for the printed evidence line.

    Returns:
        str | None | bool: The accepted transfer's id (None if the response
            carried none — the transfer may still be in flight), or the literal
            False when the POST raised. False is distinguishable from a None id
            precisely because None does NOT mean failure here.
    """
    try:
        # The real, single-attempt, never-retried transfer call.
        transfer_id = trader._execute_transfer(client, source, dest, _TRANSFER_PROBE_CENTS)
    except Exception as exc:
        print(
            f"{_FAIL}: the {label} transfer POST raised: {exc}. It is NOT being retried "
            "(the endpoint is not idempotent). *** CHECK THE ACCOUNT — the transfer may "
            "still have landed. ***"
        )
        return False
    print(f"{label.capitalize()} transfer accepted: transfer_id={transfer_id}")
    return transfer_id


def _step_transfer(client: Any, ticker: str, assume_yes: bool, dest_shard: int) -> str:
    """
    Round-trip one cent between shard 0 and another shard to confirm transfers.

    Verifies the two things about trader.ensure_shard_collateral's plumbing that
    only a live call can show: that `amount` really is denominated in centicents
    (trader._cents_to_centicents), and that settlement is asynchronous but lands
    inside config.TRANSFER_SETTLE_TIMEOUT_SECONDS. Uses the real
    trader._execute_transfer and trader._await_transfer_settlement, so a pass
    here is a pass for the code the live path runs.

    Skipped (NEUTRAL, never FAIL) whenever the move is not available: the
    destination IS the source shard (DR-22 — a self-transfer is refused before
    any POST), no per-shard status breakdown at all, no destination shard
    advertised, or intra_exchange_transfers_active false on either endpoint.

    Args:
        client (Any): Authenticated prod KalshiClient.
        ticker (str): Unused — present only so every step shares one dispatch
            signature.
        assume_yes (bool): Skip the interactive confirmation (--yes).
        dest_shard (int): Destination shard for the round trip (--dest-shard,
            default 1). Must differ from _TRANSFER_SOURCE_SHARD; equal is a
            NEUTRAL refusal, and a shard the exchange does not advertise (any
            negative value, or an unknown index) is refused by the advertised-
            shard guard below.

    Returns:
        str: _PASS when the cent lands on the destination shard and comes back;
            _FAIL when a transfer raises or does not settle in time; _NEUTRAL
            when the step is skipped or the operator declines.
    """
    print("\n===== STEP: transfer (inter-shard collateral round trip) =====")

    # Refuse a self-transfer BEFORE any I/O, and before any POST. The two
    # existing guards below (is the shard advertised, are its transfers active)
    # are both satisfied by the source shard by construction, so --dest-shard 0
    # used to POST a real, non-idempotent, never-retried transfer whose source
    # and destination were the same shard. Net-zero, so no money can go
    # missing, but it cannot raise the shard's balance by the probe cent the
    # settlement target demands: the poll burned the full
    # TRANSFER_SETTLE_TIMEOUT_SECONDS and then reported a FALSE "MONEY MAY BE
    # IN FLIGHT" (DR-22). Guarded here rather than in argparse because
    # _step_transfer is what spends the money and is reachable from main()'s
    # step dispatch and from any future caller, not only from the CLI.
    if dest_shard == _TRANSFER_SOURCE_SHARD:
        print(
            f"{_NEUTRAL}: --dest-shard {dest_shard} IS the source shard "
            f"({_TRANSFER_SOURCE_SHARD}), so this would POST a self-transfer that cannot "
            "raise that shard's balance — the settlement poll would then burn "
            f"{config.TRANSFER_SETTLE_TIMEOUT_SECONDS}s and report money in flight that "
            "never moved. Nothing was submitted; pick a different destination shard."
        )
        return _NEUTRAL

    # Same read main.py does before every run; None means single-shard semantics.
    statuses = scanner.fetch_shard_statuses(client)
    if statuses is None:
        print(
            f"{_NEUTRAL}: no per-shard status breakdown from /exchange/status — this account "
            "or environment is pre-sharding, so there is no second shard to transfer to."
        )
        return _NEUTRAL
    _emit("SHARD STATUSES", statuses)
    if dest_shard not in statuses:
        print(
            f"{_NEUTRAL}: the exchange advertises no shard {dest_shard} "
            f"(advertised: {sorted(statuses)}) — nothing to transfer to."
        )
        return _NEUTRAL
    # trader's own gate: never move money to or from a shard whose transfers
    # the exchange reports as inactive.
    if not trader._transfers_active(statuses, _TRANSFER_SOURCE_SHARD) or not (
        trader._transfers_active(statuses, dest_shard)
    ):
        print(
            f"{_NEUTRAL}: intra-exchange transfers are not active on shard "
            f"{_TRANSFER_SOURCE_SHARD} and/or {dest_shard} — skipping."
        )
        return _NEUTRAL

    # The shard-aware balance read the whole run is sized against.
    before = auth.verify_auth(client)
    _emit("BALANCE BY SHARD, CENTS (before)", before)
    if before.get(_TRANSFER_SOURCE_SHARD, 0) < _TRANSFER_PROBE_CENTS:
        print(
            f"{_NEUTRAL}: shard {_TRANSFER_SOURCE_SHARD} holds "
            f"{before.get(_TRANSFER_SOURCE_SHARD, 0)}c — not even one cent to move."
        )
        return _NEUTRAL

    # THE body trader._execute_transfer will send — built by the same function
    # (trader._transfer_body), never hand-copied, so the printed evidence can
    # never diverge from the request actually made.
    preview = trader._transfer_body(_TRANSFER_SOURCE_SHARD, dest_shard, _TRANSFER_PROBE_CENTS)
    _emit("REQUEST BODY (outbound transfer, as trader._execute_transfer builds it)", preview)
    if not _confirm(
        assume_yes,
        f"Move {_TRANSFER_PROBE_CENTS}c ({preview['amount']} centicents) from shard "
        f"{_TRANSFER_SOURCE_SHARD} to shard {dest_shard}, then move it back. "
        "Transfers are NOT retried and NOT idempotent — one attempt each.",
    ):
        return _NEUTRAL

    out_id = _transfer_leg(client, _TRANSFER_SOURCE_SHARD, dest_shard, "outbound")
    if out_id is False:
        return _FAIL
    # Wait for the ASYNCHRONOUS settlement using the real bounded poller: the
    # destination must hold its prior balance plus the cent we sent.
    target_out = {dest_shard: before.get(dest_shard, 0) + _TRANSFER_PROBE_CENTS}
    mid = trader._await_transfer_settlement(client, target_out)
    _emit("BALANCE BY SHARD, CENTS (after outbound)", mid)
    if mid.get(dest_shard, 0) < target_out[dest_shard]:
        print(
            f"{_FAIL}: the outbound transfer did not settle within "
            f"{config.TRANSFER_SETTLE_TIMEOUT_SECONDS}s (transfer_id={out_id}). *** MONEY MAY "
            "BE IN FLIGHT — CHECK THE ACCOUNT. *** Not sending it back; re-run once the "
            "balances have settled."
        )
        return _FAIL
    print(f"Outbound leg settled: {_TRANSFER_PROBE_CENTS}c landed on shard {dest_shard}.")

    # No _confirm here, deliberately. The operator approved the ROUND TRIP at
    # the top of this step, and by now the cent is sitting on the far shard:
    # stopping to ask would strand it there on a declined or unattended prompt,
    # which is strictly worse than completing the trip that was authorised
    # (TS-30).
    back_id = _transfer_leg(client, dest_shard, _TRANSFER_SOURCE_SHARD, "return")
    if back_id is False:
        # The POST raised, so whether the cent came back is unknown: say to look
        # before moving anything, since a move by hand after a transfer that
        # landed would move it twice. A shard missing from the first balance
        # read is printed as unknown, never as 0c.
        held = {
            shard: f"{before[shard]}c" if shard in before else "an unknown amount"
            for shard in (_TRANSFER_SOURCE_SHARD, dest_shard)
        }
        print(
            f"*** DO NOT MOVE ANYTHING YET. The {_TRANSFER_PROBE_CENTS}c may still be on "
            f"shard {dest_shard}, or already back on shard {_TRANSFER_SOURCE_SHARD}. Wait a "
            "few minutes, then check each shard's balance in the Kalshi UI. Before this step, "
            f"rounded down to whole cents, shard {_TRANSFER_SOURCE_SHARD} held "
            f"{held[_TRANSFER_SOURCE_SHARD]} and shard {dest_shard} held {held[dest_shard]}. Move "
            f"{_TRANSFER_PROBE_CENTS}c back by hand only if shard {dest_shard} still holds "
            "it. ***"
        )
        return _FAIL
    target_back = {_TRANSFER_SOURCE_SHARD: before.get(_TRANSFER_SOURCE_SHARD, 0)}
    end = trader._await_transfer_settlement(client, target_back)
    _emit("BALANCE BY SHARD, CENTS (after return)", end)
    if end.get(_TRANSFER_SOURCE_SHARD, 0) < target_back[_TRANSFER_SOURCE_SHARD]:
        print(
            f"{_FAIL}: the return transfer did not settle within "
            f"{config.TRANSFER_SETTLE_TIMEOUT_SECONDS}s (transfer_id={back_id}). *** MONEY MAY "
            "BE IN FLIGHT — CHECK THE ACCOUNT. ***"
        )
        return _FAIL

    print(
        f"{_PASS}: {_TRANSFER_PROBE_CENTS}c round-tripped shard {_TRANSFER_SOURCE_SHARD} -> "
        f"{dest_shard} -> {_TRANSFER_SOURCE_SHARD} (transfer_ids: {out_id}, "
        f"{back_id}). The centicent unit and the asynchronous settle timing are confirmed."
    )
    return _PASS


# Step name -> implementation. Every step shares the (client, ticker,
# assume_yes, dest_shard) signature so main() can dispatch without special
# cases.
_STEPS = {
    "no-mapping": _step_no_mapping,
    "unfillable-ask": _step_unfillable_ask,
    "yes-close": _step_yes_close,
    "transfer": _step_transfer,
}

# Steps that trade, and therefore require the operator to name a market.
_TICKER_STEPS = frozenset({"no-mapping", "unfillable-ask", "yes-close"})


def main(argv: list | None = None) -> int:
    """
    Parse arguments, run one probe step against the live account, and report.

    Exits 2 unless config.ORDER_API_VERSION is "v2"
    (config.order_api_version_error), before anything is printed, logged or
    requested. Then takes the machine-wide live-run lock (run_lock.acquire)
    and holds it until the step ends, so no live run trades the account
    meanwhile; with another run holding it, it prints who and returns 2
    before any request. Then builds a PRODUCTION client (the sandbox has
    neither the V2 order endpoint nor shards), checks credentials with a
    balance read, and runs the selected step. The closing line depends on the outcome:
    _PASS_CLOSING after a PASS,
    _NEUTRAL_CLOSING after a NEUTRAL, _TRANSFER_FAIL_CLOSING after a FAIL of
    --step transfer, _ORDER_FAIL_CLOSING after a FAIL of an order step.

    Args:
        argv (list | None): Argument vector for testing. None reads sys.argv.

    Returns:
        int: 0 when the step PASSED, 1 when it FAILED, 2 when NEUTRAL (no
            verdict: a TRUE kill on a flat account, no liquidity, skipped,
            declined at the opening confirmation, or another run holding the
            live-run lock; a non-conforming
            fill-or-kill response is a FAIL — DR-20). Only a 0 from BOTH
            no-mapping and unfillable-ask is evidence that the V2 order path
            may run unsupervised; a 0 from yes-close is what live selling and
            live rebalancing wait for.

    Raises:
        SystemExit: Status 2 on an invalid argument or on any
            config.ORDER_API_VERSION but "v2", before anything is submitted.
        OSError: When the live-run lock file cannot be made, opened, locked
            or written (run_lock.acquire), before any request.
    """
    parser = argparse.ArgumentParser(
        prog="python3 -m kalshi_betting.v2_probe",
        description=(
            "Live verification probe for the V2 order path's NO-leg mapping and for the "
            "reduce-only ask live selling and live trimming send. SUBMITS REAL ORDERS "
            "against the production account (0.01 contracts, ~1c of exposure). Run by "
            "hand; never wired into the pipeline."
        ),
    )
    parser.add_argument(
        "--ticker",
        help=(
            "Market ticker to probe — pick a LIQUID, CHEAP market you are happy to trade "
            "one cent of. Required for the order steps; there is deliberately no default."
        ),
    )
    parser.add_argument(
        "--step", choices=sorted(_STEPS), default="no-mapping",
        help=(
            "Which check to run. Default: no-mapping (the V2 gate itself). yes-close buys "
            "0.01 YES and sells it with the reduce-only ask live selling and live trimming "
            "send; run it before turning selling or rebalancing on."
        ),
    )
    parser.add_argument(
        "--dest-shard", type=int, default=_TRANSFER_DEST_SHARD_DEFAULT,
        help=(
            "Destination shard for --step transfer (default: 1, the combos shard). Must "
            f"not be the source shard ({_TRANSFER_SOURCE_SHARD}) — a self-transfer is "
            "refused before any POST."
        ),
    )
    parser.add_argument(
        "--yes", action="store_true",
        help="Skip the interactive confirmation before each submission.",
    )
    args = parser.parse_args(argv)
    # Exit 2 unless ORDER_API_VERSION is "v2", before the banner, logging or
    # any request
    problem = config.order_api_version_error()
    if problem:
        parser.error(problem)

    # The scanner/trader/auth calls below log at INFO (order-book key mismatches,
    # transfer acceptance, submissions); without a handler those lines would be
    # dropped, and they belong in the evidence log next to the bodies.
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    print("=" * 78)
    print("KALSHI V2 ORDER-PATH LIVE PROBE — REAL MONEY, PRODUCTION ACCOUNT")
    print(f"step={args.step}  ticker={args.ticker}  worst-case exposure per order: "
          f"{PROBE_COUNT_STR} contracts (about one cent)")
    print("Every request body and response below is the evidence log for trusting "
          "the V2 order path — keep it.")
    print("=" * 78)

    if args.step in _TICKER_STEPS and not args.ticker:
        print(f"--ticker is required for --step {args.step}. Refusing to guess a market.")
        return _EXIT_CODES[_NEUTRAL]

    # The machine-wide lock every real-money run shares, so no live run trades
    # the account while the probe does; None when another process still holds
    # it after config.LIVE_RUN_LOCK_WAIT_SECONDS. The record names the probe,
    # so a run it refuses says what is in the way
    lock_fd = run_lock.acquire(what=f"the V2 probe --step {args.step}")
    if lock_fd is None:
        # The lock file's record names the run in the way
        print(f"Another live trading run is in progress ({run_lock.holder().describe()}). "
              f"The probe stops without contacting Kalshi, so nothing is sent. Run it "
              f"again once that run has ended.")
        return _EXIT_CODES[_NEUTRAL]
    try:
        # Prod client, deliberately: the sandbox has neither V2 orders nor shards.
        client = auth.build_client("prod")
        try:
            # Confirms the credentials work AND records the opening balances.
            balances = auth.verify_auth(client)
        except Exception as exc:
            print(f"{_FAIL}: authentication / balance read failed: {exc}")
            return _EXIT_CODES[_FAIL]
        _emit("BALANCE BY SHARD, CENTS (opening)", balances)

        outcome = _STEPS[args.step](client, args.ticker, args.yes, args.dest_shard)

        print(f"\n================ RESULT: {args.step} -> {outcome} ================")
        # Closing line by outcome and step (see the *_CLOSING constants)
        if outcome == _PASS:
            print(_PASS_CLOSING)
        elif outcome == _NEUTRAL:
            print(_NEUTRAL_CLOSING)
        elif args.step in _TICKER_STEPS:
            print(_ORDER_FAIL_CLOSING)
        else:
            print(_TRANSFER_FAIL_CLOSING)
        return _EXIT_CODES[outcome]
    finally:
        # Released once the step has ended, whatever its outcome; a live run
        # may trade after this
        os.close(lock_fd)


if __name__ == "__main__":
    sys.exit(main())
