"""
File: scanner.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Fetches all open Kalshi markets from the REST API and finds the bot's
    time-series pairs: contracts that ask the same question about the same
    OUTCOME at different deadlines, identified by stripping date tokens from
    their titles and exact-matching the remainder together with the market's
    outcome label (time_series_group_key), traded as a directional bet (YES
    on the earlier contract, NO on the later) when the later contract is
    priced well above the earlier AND both legs' wording states a CUMULATIVE
    deadline ("by <date>") — deadline_phrasing refuses a snapshot family
    ("price ON <date>"), whose probabilities do not nest and which the date
    stripping would otherwise collapse into one group. It then checks the
    live order book to replace best-ask prices with depth-weighted fill
    prices and confirm the edge survives real liquidity. The bot trades
    time-series pairs only: pricing from the order book (_enrich_pair), the
    last price check before an order (validate_pair_price) and the check of
    what an add-on buys (HeldPair.matches) refuse any other pair type, with
    one WARNING each, and the side helpers (leg_sides, leg_prices) raise
    ValueError for one, which only a bug can hand them.

Dependencies:
    Imports constants, the time-series leg sides, fee helpers and the live
    toggles (LiveSettings and the helpers that read it) from config.py, and the
    retry/raw-fetch helpers and api_error_summary (describes a failed
    order-book read in one line) from _http.py. Exports the CandidatePair and
    ApiMarket dataclasses, the leg helpers leg_sides()/leg_prices()/
    deadline_gap_days() (the only source of truth for which side each leg
    buys and what it costs — consumed by strategy.py, trader.py, reporter.py,
    main.py and backtester.py), and the scanning functions consumed by
    main.py and backtester.py (which also imports time_series_group_key,
    event_series, same_event_title (the one-series rule's event-title test),
    leg_sides, deadline_profile/cumulative_deadline_pair, so
    the live scanner and the backtester group time-series candidates AND
    decide their eligibility through one definition each, and
    deadline_pair_refusal with its REFUSED_SNAPSHOT/REFUSED_NO_STATED_DEADLINE/
    REFUSED_SAME_DEADLINE constants and the DEADLINE_CUMULATIVE/
    DEADLINE_SNAPSHOT/DEADLINE_UNKNOWN verdict constants, so the two can agree
    on WHY a candidate was refused (DR-72), and stated_deadline/
    same_event_ladder with the SAME_DAY sentinel, the one definition of a
    same-event deadline ladder's leg order and gap (DR-73),
    cross_event_deadline_check with its STATED_DEADLINE_UNREAD and
    REFUSED_STATED_SAME_DAY/REFUSED_STATED_GAP/REFUSED_STATED_ORDER outcomes,
    the one check of a cross-event pair against the deadlines its wording
    states (SW-09), and ladder_keys, which ladders a market is on).
    markets_by_question and same_question_later find the contracts asking a
    market's question at a later deadline, for model_live.py to compare a
    pair's price gap with; they decide no pair. closes_apart is the one
    definition of the close-time test held_pair_kind applies to two held
    markets whose stated deadline cannot be read.
    pair_gap_days() is the single reader of that gap for everything
    downstream of pair formation (known_gap_days gives the same count, or
    None when it cannot be read, for the k a pair is sized at, and
    held_pair_gap_days for a pair the account holds), and pair_mid_spread() the single reader of
    the mid spread on a time-series pair (the later market's midpoint minus
    the earlier one's, config.time_series_mid_spread), which enrichment writes
    from the two books and the backtest's _candidate_pair from candle quotes,
    and which strategy's time-series forecast reads (DR-78).
    resolve_held_ladders() finds the ladders
    of the markets the account holds, and find_time_series_pairs refuses any
    candidate with a market on one of them, except one that adds to what it
    is told to add to. get_held_positions() reads each held market's side and
    cost (get_held_tickers() is its tickers), and held_pairs() finds what a
    run may add to (HeldPosition, HeldPair, pair_held): exact held pairs, and
    lone legs whose partner has paid out. main._run_prod passes them as
    find_time_series_pairs' keyword-only add_on_pairs when the run's
    rebalance setting is on, which lets such a pair through, and only with
    the side already held on each held market.
    historical.py imports event_series too, so the backtest's event-title
    lookup budget tells a combo ticker from any other exactly as the
    one-series rule does (DR-51). pair_features.py reads same_event_ladder
    and SAME_DAY, so the pair database orders a pair's two contracts by the
    same stated deadlines the live finder and the backtest do.
    The unwind's arithmetic (DR-80): rollback_floor_cents (the lowest NO
    price a trade is sized to unwind at), unwind_loss_cap_price (the highest
    YES price the unwind may pay) and unwind_reach (how many NO contracts the
    later market's sellers could buy back under it) are its one definition,
    read by strategy's sizer and validate_pair_price (trader reads none);
    v2_top_of_grid_price is a market's highest level, which trader
    re-exports for its sales and the order-path probe.
    Live selling's helpers (see CLAUDE.md, live selling): bid_ladder (a held
    market's real bids) and walk_bids (a sale's walk down them, shared with
    the backtest), floor_to_tick and v2_bottom_of_grid_price (sale prices),
    and get_settlements and market_for_labels (paid-out partners).
    Live trimming's helpers, all read-only: for seller.plan_trims,
    get_fill_times (when each market last traded), held_positions_bid_value
    (what the held markets would fetch at this run's bids) and held_pair_kind
    (whether two held markets are a time-series pair, and which is market A;
    two identically worded markets never are); for main._run_prod,
    get_resting_orders (a run trims nothing while an order rests). For
    seller.plan_add_ons, get_fill_times too and listed_ask (a held market's
    ask as this run's market list shows it). pair_full_name names a pair by
    its title and its two contracts in every line about pricing or sizing it
    (two pairs on one question share a title), and pair_log_name names one in
    the WARNING that refuses it for not being time-series, here and in
    strategy.compute_trade and strategy.select_portfolio.
    filter_markets_closing_far_enough applies "Skip if closing within" to the
    market list both run modes hand the time-series finder, through
    config.closes_far_enough, the rule's one definition.
    Depends on the KalshiClient produced by auth.py.

Notes:
    The normalize_title() approach avoids fuzzy matching entirely — it relies on
    the observation that Kalshi titles differ only in date tokens when the same
    question is asked across multiple deadline-indexed markets. The _DATE_PATTERNS
    list must cover all Kalshi date formats to avoid missed pairs or false positives.
    It is only half of the time-series grouping key: the market's outcome label
    (its subtitle) is the other half, because a daily strike family shares one
    title and differs only there — see time_series_group_key().

    The time-series finder never pairs two events of ONE series
    (event_series(): the ticker prefix before the first "-", with every combo
    (KXMVE*) prefix collapsed onto one family — see
    config.MVE_SERIES_FAMILY_PREFIX) whose wording is identical, or whose
    event titles match once dates are stripped (same_event_title). Two events
    of one series are two instances of one recurring fixture — two ball
    games, two 15-minute price windows, two weekly "What will Trump say this
    week?" events, two combo tickets whose wording names their legs but
    never their date — each with its own window, so the earlier market is not
    inside the later one and the cumulative-deadline premise does not apply.
    Since the grouping key holds the event title, the event-title test
    refuses every cross-event pair of one series, genuine nested families
    included (a missed trade, never a wrong one). See
    _same_series()/_identical_wording()/same_event_title() and the notes'
    one-series gotcha (docs/claude/known-gotchas/time-series-pairing.md).

    The time-series finder additionally requires both legs to be CUMULATIVE-
    deadline markets stating two DIFFERENT deadlines (deadline_phrasing,
    cumulative_deadline_pair) — compared as normalized strings, not parsed
    calendar dates, so one deadline spelled two ways reads as two there (the
    stated-deadline checks below refuse it wherever both days can be read)
    and a truncated spelling can read two deadlines as one (see "Known
    residuals of the cumulative-deadline rule", DR-67, in
    docs/claude/known-gotchas/time-series-pairing.md). Kalshi lists SNAPSHOT
    markets too — "Bitcoin
    price ON Sep 15, 2026?" — whose probabilities do not nest, so the trade has
    no premise between two of them; and normalize_title erases a dated snapshot
    title just as readily as a dated deadline one, which is what put such a
    family in one group in the first place. The rule reads WORDING, not market
    class: an MVE market whose sub-contract label is a "by <date>" phrase is
    eligible like any other. It fails closed, and the backtester mirrors it —
    see CLAUDE.md's cumulative-deadline gotcha.

    Reading a cumulative deadline as a CALENDAR DATE is a separate step from
    classifying one: stated_deadline() turns a rung's wording into the last
    day its deadline includes (refusing year-less wording, and refusing when
    two of the market's own fields cannot be naming one day — judged on the
    SET of days each phrase can mean, since Kalshi spells one deadline both
    "before D" and "By D" inside a single market), and
    same_event_ladder() orders two such rungs and measures the gap between
    them — the arithmetic DR-73 needs to pair two rungs of ONE event's
    deadline ladder, where close_time cannot order them because a settled
    event closes every rung at one instant.

    A cross-event pair is ordered and gapped on its close times, but its two
    stated deadlines are checked against them too, where both can be read
    (cross_event_deadline_check, built on same_event_ladder). One day spelled
    two ways and stated days more than MAX_DEADLINE_GAP_DAYS apart are
    refused by the live finder and, through the same function, by the
    backtest's _extract_pairs and _find_entry; a market closing first that
    states the later day (or two closing at one moment) is refused by the
    live finder and _find_entry only, since _extract_pairs does not know the
    close order a live run would have read. A pair with no single readable
    stated day on a leg keeps the close-time order and gap alone. The live
    finder and _extract_pairs count each refusal and each such pair.

    held_pair_kind reads two held markets back as a time-series pair only on
    the time-series finder's own checks. It gives two identically worded
    markets no kind at all, so live trimming never trims a held same-title
    pair. Nor does it read two held markets on two events as a time-series
    pair when a stated deadline cannot be read and the two close within the
    held-pair close bound (HELD_PAIR_CLOSE_GAP_SECONDS, one hour) of each
    other (closes_apart): they could be a same-title pair respelled on one
    market. It does NOT apply the one-series rule's event-title test (SW-03),
    so a held pair of two events of one series sharing an event title
    (bought before that rule) still reads as time-series and can be trimmed;
    it is never added to, because add-ons go through the finder.

    Market fetching deliberately bypasses the SDK's response models: as of
    2026-07 the API stopped sending the legacy integer-cent price fields the
    pinned SDK's Market model requires, so fetch_open_events_with_markets()
    uses the *_without_preload_content raw-response variants and parses JSON
    into ApiMarket itself (see fetch_json_page for the error-handling contract).

    The exchange is sharded. Market data is cross-shard, so ingest TAGS every
    market with its exchange_index (_shard_index) and keeps it; the one
    ingest-time shard exclusion is a shard the exchange reports as not
    trading-active (fetch_shard_statuses -> the caller's inactive_shards).
    check_shard_coverage() is the pure audit that compares the advertised
    shards against the ones a run actually observed, so a shard we silently
    stopped seeing markets on cannot pass unnoticed.
"""
import calendar
import itertools
import logging
import math
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from dataclasses import replace as dc_replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation
from types import SimpleNamespace
from typing import Any

from ._http import (
    api_call_with_retry,
    api_error_summary,
    fetch_json_page,
    signed_request_json,
)
from .config import (
    ARCHIVED_FILLS_PAGE_SIZE,
    BUY_SLIPPAGE_TICKS,
    COMBO_SHARD_DESCRIPTION,
    DEFAULT_EXCHANGE_INDEX,
    DEFAULT_TICK_SIZE_DOLLARS,
    EXCHANGE_FLAG_DRIFT_REPR_MAX_CHARS,
    EXCHANGE_FLAG_FALSE_TOKENS,
    EXCHANGE_FLAG_NULL_TOKENS,
    EXCHANGE_FLAG_TRUE_TOKENS,
    FILLS_EARLIEST_YEAR,
    FILLS_PAGE_SIZE,
    HELD_PAIR_CLOSE_GAP_SECONDS,
    HISTORICAL_FILLS_PATH,
    INCLUDE_MVE_MARKETS,
    MARKET_PAGE_SIZE,
    MAX_ACTIVE_PRICE_DOLLARS,
    MAX_DEADLINE_GAP_DAYS,
    MIN_ACTIVE_PRICE_DOLLARS,
    MVE_MAX_EMPTY_PAGES,
    MVE_SERIES_FAMILY_PREFIX,
    ORDERS_PAGE_SIZE,
    PAID_OUT_CLOSE_MAX_DAYS,
    PAIR_CHOICE_EXPECTED,
    PAIR_CHOICE_LABELS,
    POSITION_PAGE_SIZE,
    PRICE_EPSILON,
    ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT,
    SCANNER_MAX_PAGES,
    SCANNER_PROGRESS_LOG_EVERY_PAGES,
    SETTLEMENT_PAGE_SIZE,
    SPREAD_ABOVE_CEILING,
    SPREAD_BELOW_FLOOR,
    SPREAD_NOT_POSITIVE,
    TIME_SERIES_LEG_SIDES,
    TIME_SERIES_SAME_EVENT_LADDERS,
    V2_ROLLBACK_BID_PRICE_DOLLARS,
    LiveSettings,
    closes_far_enough,
    confirmed_fee_multiplier,
    describe_time_series_rule,
    fee_per_pair_approx,
    kelly_budget,
    live_settings,
    live_time_series_floor,
    max_affordable_pairs,
    max_kelly_fraction,
    time_series_mid_spread,
    time_series_spread_refusal,
)

# ---------------------------------------------------------------------------
# Date patterns stripped from titles before exact-match grouping.
# After stripping, two contracts that differ ONLY in their deadline will
# produce the same normalized string — no fuzzy matching needed. The
# time-series key appends the outcome label to that string so two different
# OUTCOMES cannot share a group (see time_series_group_key).
# ---------------------------------------------------------------------------
_DATE_PATTERNS = [
    # Full month-name dates: "December 1, 2026" / "January 31, 2027"
    r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+\d{4}\b",
    # Full month-name + year only: "December 2026"
    r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}\b",
    # Abbreviated months with date+year: "Dec 1, 2026"
    r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s+\d{1,2},?\s+\d{4}\b",
    # Abbreviated months + year only: "Dec 2026"
    r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s+\d{4}\b",
    # Numeric dates: "01/01/2027"
    r"\b\d{1,2}/\d{1,2}/\d{4}\b",
    # ISO dates: "2026-12-31"
    r"\b\d{4}-\d{2}-\d{2}\b",
    # Deadline preposition + full month name + day, no year: "by June 30".
    # Must sit AHEAD of the "by/before/until/through/after" clause below,
    # whose optional day group matches only when a year follows: from behind,
    # that clause consumes "by June" and strands the day, leaving "30" against
    # "31" to split two titles that differ only in their deadline.
    # Anchored to the preposition deliberately. A bare "<Month> <day>" would
    # also erase the date from SNAPSHOT titles ("... on June 30"), which would
    # put two snapshot markets of one family into a single time-series group —
    # the premise violation DR-67 now screens at pair formation on the legs'
    # wording (this pattern only controls whether the two titles share a
    # group; the backtester's counter is defence in depth behind it).
    # Anchored, this pattern fires only where the clause below already fired
    # and stranded a day, so no title that used to stay apart is merged.
    # The abbreviated spelling ("by Oct 1") is deliberately NOT covered: its
    # own pattern still sits after that clause and still strands the day
    # there, exactly as before this commit.
    r"\b(?:by|before|until|through|after)\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2}\b",
    # "by/before/until/through/after [month] [optional date+year]"
    r"\b(?:by|before|until|through|after)\s+(?:end\s+of\s+)?(?:January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?(?:\s+\d{1,2},?\s+\d{4}|\s+\d{4})?\b",
    # "end of [the] year"
    r"\bend\s+of\s+(?:the\s+)?year\b",
    # Quarters: "Q1 2026", "Q4"
    r"\bQ[1-4](?:\s+\d{4})?\b",
    # "in 2026"
    r"\bin\s+20\d{2}\b",
    # Standalone 4-digit years
    r"\b20\d{2}\b",
    # Short date-like suffixes often embedded in Kalshi sandbox titles:
    # "Apr 02", "Mar 21", "Apr 16" (month abbreviation + day, no year)
    r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}\b",
    # Time expressions: "at 12:00", "at 21:00", "H0650" style
    r"\bat\s+\d{1,2}:\d{2}\b",
    r"\bH\d{4}\b",
]
_COMPILED = [re.compile(p, re.IGNORECASE) for p in _DATE_PATTERNS]

# The unambiguous DATE shapes only — what _normalize_subtitle may strip from an
# outcome label. Every entry is taken BY INDEX from _DATE_PATTERNS and none is
# re-spelled here, so editing a pattern there can never leave a stale copy
# behind: indexes 0-5 are the month-name / abbreviated-month / numeric / ISO
# shapes that carry a year, index 6 is the deadline-anchored month + day shape
# added above, and index 12 is the pre-existing bare abbreviated month + day.
# Deliberately NOT the whole list. Excluded are the bare "by <Month>" clause
# (7), "end of year" (8), quarters (9), "in 20xx" (10), the standalone 20xx
# year (11) and the two time shapes (13, 14). A subtitle is where a bare
# 4-digit strike ("2050 or above") lives, so the year and quarter shapes would
# erase real outcome labels; an hour inside an outcome label may BE the
# outcome; and the bare "by <Month>" clause adds nothing a dated label needs,
# since 0-6 already cover every shape carrying a day or a year. One consequence
# to know: index 12 is unanchored, so a bare "Sep 14" outcome label normalizes
# to "" and two such labels share a key.
_EXPLICIT_DATE_PATTERNS = (
    *_DATE_PATTERNS[0:7],
    _DATE_PATTERNS[12],
)
_COMPILED_EXPLICIT_DATES = [re.compile(p, re.IGNORECASE) for p in _EXPLICIT_DATE_PATTERNS]

# ---------------------------------------------------------------------------
# Cumulative-deadline vs. snapshot phrasing.
#
# A time-series pair buys YES on the earlier contract and NO on the later one.
# That is only coherent when BOTH contracts are cumulative-deadline markets —
# "will X happen BY <date>" — because only then is the event by the earlier
# deadline nested inside the event by the later one. That nesting is what
# rules out the A=YES/B=NO settlement cell entirely, and it is what makes the
# FAIR VALUE of YES-A + NO-B at most $1 — not a guarantee that the quoted asks
# do: a wide book can still quote pA + nB >= 1 on a genuine ladder, which is
# why find_time_series_pairs skips that case explicitly rather than relying on
# nesting to rule it out.
#
# Kalshi also lists SNAPSHOT markets — "what is X ON <date>", "X IN <Month>" —
# which are NOT nested (SOL >= $180 on Sep 14 does not imply SOL >= $180 on
# Sep 18). normalize_title strips a dated snapshot title just as readily as a
# dated deadline one, so such a family lands in ONE time-series group and was
# sized and traded on a premise it does not have. These tables are what
# separates the two.
#
# DELIBERATELY SEPARATE FROM _DATE_PATTERNS, and must stay that way. That list
# exists to ERASE dates so two deadlines of one question collapse onto one
# grouping key; these exist to READ the surrounding preposition and decide what
# KIND of question it is. Merging them would couple two different ordering
# contracts — see CLAUDE.md's normalize_title pattern-order gotcha.
# ---------------------------------------------------------------------------

# Month and weekday spellings used only by the phrasing tables below.
#
# The month fragment takes an OPTIONAL day and an OPTIONAL year so a matched
# span names the WHOLE deadline rather than just its month: _deadline_spans
# compares those spans between two legs, and "by Dec 31" vs "by Dec 20" has to
# read as two different deadlines. The `(?!\d)` on the day group stops it
# eating the first two digits of a bare 4-digit year ("by March 2026" would
# otherwise capture "by March 20"), which would make every deadline in a given
# month look identical and silently refuse genuine pairs.
_DEADLINE_MONTH = (
    r"(?:January|February|March|April|May|June|July|August|September|October|"
    r"November|December|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)"
)
_DEADLINE_WEEKDAY = r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"
# The \b ends the month at a word boundary. Without it the abbreviations
# matched the front of ordinary words: "by Dec(ision)", "produced by
# Mar(vel) Studios" and "endorsed by Mar(co) Rubio" read as cumulative
# deadlines (DR-68). The optional period still follows ("Sept."). \b also
# rejects a digit or underscore directly after the month, so an unspaced
# "by Sep30" reads unknown — the fail-closed direction on this CUMULATIVE
# side (no market on the 2026-09-22 live snapshot is written that way). The
# snapshot entries use _SNAPSHOT_MONTH below, which keeps that unspaced date.
_DEADLINE_MONTH_FULL = rf"{_DEADLINE_MONTH}\b\.?(?:\s+\d{{1,2}}(?!\d))?(?:,?\s+\d{{4}})?"

# The SNAPSHOT (reject) side ends a month at the next LETTER instead of at a
# word boundary. "on Mars", "on declaring", "after Marvel" and "after Mayor"
# are still not dates, but an unspaced "on Sep30" / "after Sep30" still is:
# \b would reject that genuine date too, and narrowing a reject marker for a
# genuine date fails OPEN (snapshot -> cumulative). The tables compile with
# IGNORECASE, so [a-z] covers upper case as well (DR-68).
_SNAPSHOT_MONTH = rf"{_DEADLINE_MONTH}(?![a-z])"

# What may follow a deadline preposition for it to name a POINT IN TIME.
# Requiring one of these is what stops "cut BY 50 bps", "win BY 10 points" and
# "pass BY a 2/3 majority" from reading as deadlines. (That last one is stopped
# by the article "a" alone; the m/d alternative's vote/majority/of lookahead is
# what stops the article-less "pass by 2/3 majority" — DR-68.)
#
# The NOUN forms are not optional extras: _DATE_PATTERNS already strips
# "by end of <Month>", "end of [the] year" and "Q1 2026", so a table that
# accepted only "by <Month>" would refuse markets the grouping key already
# treats as deadline-dated.
#
# A bare CLOCK TIME is deliberately ABSENT. "$82,750 or above by 5pm" must not
# read as a cumulative deadline: the subtitle has top precedence in
# deadline_phrasing, so an intraday snapshot family would otherwise fail OPEN
# through its own sub-contract label instead of falling through to the
# "price on <date>" title where its real shape is spelled.
_DEADLINE_DATE_TOKEN = (
    rf"(?:{_DEADLINE_MONTH_FULL}"
    # A weekday keeps a MONTH-NAME date that follows it. Otherwise "by Friday,
    # Sep 19, 2026" and "by Friday, Sep 26, 2026" both truncate to "by friday",
    # read as one deadline stated twice, and a genuine pair 7 days apart is
    # refused (DR-68). A numeric date after a weekday is still truncated.
    # With no year or a 2-digit one the two titles do not share a group; with
    # a 4-digit year ("by Friday, 9/19/2026") or an ISO date they do, both
    # span "by friday", and the pair is refused as one deadline stated twice —
    # a missed trade, never a false one (DR-67, "Known residuals" in
    # docs/claude/known-gotchas/time-series-pairing.md).
    rf"|{_DEADLINE_WEEKDAY}\b(?:,?\s+{_DEADLINE_MONTH_FULL})?"
    # A calendar m/d (month 1-12, day 1-31), not a fraction or vote share:
    # "by 2/3 vote" and "ratified by 3/4 of states" are quantities, and
    # "by 3/2027" is a month/year, not March 20 (DR-68).
    r"|(?:0?[1-9]|1[0-2])/(?:0?[1-9]|[12]\d|3[01])(?:/(?:\d{4}|\d{2}))?\b"
    r"(?!\s*(?:votes?|majority|supermajority|of)\b)"
    r"|\d{4}-\d{2}-\d{2}"
    # 2020-2099 only: "decrease by 2000" is an amount, not a year (DR-68).
    # Season ranges ("before the 2027-28 season") deliberately stay a
    # deadline: rejecting them refused 63 genuine markets (retirements,
    # relocations, conference moves, a rule change) on the 2026-09-22 live
    # snapshot, as on the 2026-09-21 one. The cost of keeping them is one
    # recorded false positive ("2018-19 through 2025-26"; DR-67, "Known
    # residuals" in docs/claude/known-gotchas/time-series-pairing.md).
    r"|20[2-9]\d\b"
    r"|Q[1-4](?:\s+20\d{2})?\b"
    r"|(?:the\s+)?end\s+of\s+(?:the\s+)?(?:year|month|week|day)"
    r"|year[-\s]?end"
    r"|EOY\b)"
)

# CUMULATIVE: the event may happen at ANY time up to a deadline, so a later
# deadline can only add probability.
#
# Index 0 is load-bearing beyond this table: it is the ONE pattern whose match
# _deadline_spans reuses as a comparable deadline span, read from the field
# that DECIDED the verdict and no other (DR-69). The others establish the kind
# of question without naming a single comparable date, so a leg whose deciding
# field carries only them has no span, and a pair resting on such a leg cannot
# prove its two deadlines differ and is refused — even when a less specific
# field of that leg does name a date.
_CUMULATIVE_DEADLINE_PATTERNS = [
    rf"\b(?:by|before|prior\s+to|no\s+later\s+than|on\s+or\s+before|up\s+to|through|until)"
    rf"\s+(?:the\s+)?(?:end\s+of\s+(?:the\s+)?)?{_DEADLINE_DATE_TOKEN}",
    r"\bwithin\s+\d+\s+(?:hour|day|week|month|year)s?\b",
    r"\bat\s+any\s+(?:time|point)\b",
    # "ever" is deliberately NOT a marker (DR-68): it fired on names ("Worst
    # Neighbor Ever", "Chaco For Ever") and on superlatives ("the hottest year
    # ever"), none of which state a deadline.
]

# SNAPSHOT: a state measured AT one instant, or over a WINDOW that does not
# nest. Two entries deserve their reasoning spelled out:
#   * "after <date>" INVERTS the monotonicity the trade rests on — a later
#     "after" date carries LOWER probability, so the earlier/later leg
#     assignment means the opposite of what it says.
#   * "in <Month>" / "in <Year>" is a window, not a deadline: top-10 in October
#     does not nest inside top-10 in November.
# "after" requires a date token for the same reason "by" does — otherwise
# "Will BTC top $100k by Dec 31, 2026, after the halving?" is wrongly refused.
_SNAPSHOT_PATTERNS = [
    # "on THE Dec 6 CFP rankings" is the same snapshot as "on Dec 6", but only
    # with a day: "on the May ballot" names no instant, and (?!\d) stops the
    # day eating a year ("on the November 2026 ballot"). The month ends at the
    # next letter (_SNAPSHOT_MONTH), so "on Mars" and "on declaring" are not
    # dates while an unspaced "on Sep30" still is (DR-68).
    rf"\bon\s+(?:the\s+{_SNAPSHOT_MONTH}\.?\s*\d{{1,2}}(?!\d)"
    rf"|{_SNAPSHOT_MONTH}\.?\s*\d{{0,2}}|{_DEADLINE_WEEKDAY}"
    r"|\d{1,2}/\d{1,2}|\d{4}-\d{2}-\d{2})",
    rf"\b(?:in|during|for)\s+(?:{_DEADLINE_MONTH}\b|Q[1-4]\b|20\d{{2}}\b)",
    r"\bat\s+(?:the\s+)?(?:close|open|end)\b",
    # The dotted forms end in a period, so a trailing \b required a following
    # WORD character ("at 5 p.m.ET" matched; "at 5 p.m. ET" did not). They now
    # need no boundary; the undotted forms keep theirs (DR-68).
    r"\bat\s+\d{1,2}(?::\d{2})?\s*(?:(?:am|pm|ET|EDT|EST|CT|PT|UTC|GMT)\b|a\.m\.|p\.m\.)",
    r"\bat\s+\d{1,2}:\d{2}\b",
    r"\bas\s+of\b",
    r"\bend\s+of\s+day\b",
    # A REJECT marker, so its DATE alternatives stay as wide as they were
    # before DR-68: narrowing a reject marker for a genuine date fails OPEN
    # (snapshot -> cumulative), the direction this rule must never move for a
    # genuine date. Hence the wide numeric alternatives (any m/d, any 20xx
    # year) beside the tightened token, and _SNAPSHOT_MONTH beside the token's
    # \b-bounded month so an unspaced "after Sep30" still matches. What DOES
    # stop matching, deliberately, is a month-prefixed NON-date word — "after
    # Mayor Adams resigns", "after Marvel's release", "after Decision Day" —
    # which moves such a title snapshot -> cumulative, exactly as "on Mars"
    # does in the "on" entry above (DR-68).
    rf"\bafter\s+(?:the\s+)?(?:{_DEADLINE_DATE_TOKEN}"
    rf"|\d{{1,2}}/\d{{1,2}}(?:/\d{{2,4}})?|20\d{{2}}\b|{_SNAPSHOT_MONTH})",
    r"\bbetween\s+\d",
]

_COMPILED_CUMULATIVE = [re.compile(p, re.IGNORECASE) for p in _CUMULATIVE_DEADLINE_PATTERNS]
_COMPILED_SNAPSHOT = [re.compile(p, re.IGNORECASE) for p in _SNAPSHOT_PATTERNS]
# One alternation per table for _field_phrasing's existence tests (DR-70).
# "Some pattern matches somewhere" equals "the alternation matches somewhere"
# as long as every entry compiles with zero capturing groups and no inline
# flag, which tests/test_scanner.py::TestPhrasingTableInvariants pins. A group
# would renumber any backreference after it; a global inline flag is legal
# only at position 0 of a pattern and every entry is wrapped in (?:...), so
# inside the alternation it fails to compile (Python 3.11+, the project
# floor) and this module would not import. The test forbids scoped inline
# flags too, positive or negative, to keep the rule one line. The two
# searches per field that replace up to twelve (nine snapshot entries, three
# cumulative) measured about 2x on their own: 45.7 -> 23.0 us/record through
# deadline_profile on 200,000 records of the 2026-09-08 day slice
# (2026-09-22); with _deciding_field's duplicate-field skip, 12.3. The
# per-pattern lists stay: _deadline_spans needs index 0 alone, and the tests
# use them as the equivalence reference.
_ANY_CUMULATIVE = re.compile(
    "|".join(f"(?:{p})" for p in _CUMULATIVE_DEADLINE_PATTERNS), re.IGNORECASE,
)
_ANY_SNAPSHOT = re.compile(
    "|".join(f"(?:{p})" for p in _SNAPSHOT_PATTERNS), re.IGNORECASE,
)

# deadline_phrasing()'s three verdicts. Bare module-level strings, like the
# pair_type and TradeResult.status vocabularies — config.py owns the tunable
# constants, not the internal enumerations.
#
# NOTE ON THE NAME: "snapshot" here means a MARKET SHAPE ("what is X on <date>"),
# which is the sense CLAUDE.md, README.md and backtester.py's premise-violation
# WARNING all use. It is unrelated to _enrich_pair's "one snapshot" comment,
# which is about a stale vs. fresh PRICE quote.
DEADLINE_CUMULATIVE = "cumulative"
DEADLINE_SNAPSHOT = "snapshot"
DEADLINE_UNKNOWN = "unknown"

# Minimum ask price to consider a MARKET actively priced (not settled/illiquid).
# Distinct from config.MIN/MAX_ACTIVE_PRICE_DOLLARS (0.0001/0.9999), which
# bounds an order-book LEVEL. Do not unify them: widening this one would admit
# near-settlement markets, turning a 0.9999 YES quote into a $0.0001 hedge leg
# (TS-14, market half — a held operator decision, not an oversight).
_MIN_ACTIVE_PRICE = 0.01
_MAX_ACTIVE_PRICE = 0.99


@dataclass(frozen=True)
class PriceRange:
    """
    One tick-size band from a market's price_ranges array, in dollars.

    Kalshi markets can have a non-uniform tick grid across their price range
    (e.g. finer ticks near 0 and 1, coarser in the middle — "tapered" tick
    structure). Each band names its own step size; a market's full grid is
    the ordered list of bands covering [0, 1]. Read by tick_size_for_price().

    Attributes:
        start (float): Lower bound of this band, in dollars (e.g. 0.0).
        end (float): Upper bound of this band, in dollars (e.g. 1.0).
        step (float): Tick size within this band, in dollars (e.g. 0.001).
    """
    start: float
    end: float
    step: float


def _parse_price_ranges(raw: Any) -> list | None:
    """
    Parse a raw price_ranges array into PriceRange bands, or None if unknown.

    Fail-soft per the return-None convention: a missing, empty, or malformed
    array means "tick structure unknown", never an error — tick_size_for_price()
    then falls back to the default $0.01 grid, which is valid on every regime
    because Kalshi's grids are nested (combo markets moved to the
    center_deci_edge_centi_cent tick regime on 2026-08-17).

    Args:
        raw (Any): The raw `price_ranges` value from a market JSON dict —
            expected to be a list of {"start": str, "end": str, "step": str}
            dollar-string dicts, but may be missing, empty, or malformed.

    Returns:
        list[PriceRange] | None: Parsed bands in their original order, or
            None when raw is not a non-empty list, or when every band in it
            fails to parse. Individual malformed bands within an otherwise
            valid list are skipped rather than failing the whole array.
    """
    if not isinstance(raw, list) or not raw:
        return None
    bands = []
    for band in raw:
        try:
            bands.append(PriceRange(
                start=float(band["start"]), end=float(band["end"]), step=float(band["step"]),
            ))
        except (KeyError, TypeError, ValueError):
            continue
    return bands or None


def tick_size_for_price(market: Any, price_dollars: float) -> Decimal:
    """
    Return the tick size, in dollars, that applies at a given price on a market.

    Kalshi markets no longer share one uniform price grid. Known regimes, named
    by `price_level_structure`: "linear_cent" (uniform $0.01), "deci_cent"
    (uniform $0.001), "tapered_deci_cent" (banded), and
    "center_deci_edge_centi_cent" ($0.0001 below $0.01 and above $0.99, $0.001
    in between). The authoritative grid is the market's own `price_ranges`
    bands; the structure name is only used to short-circuit the uniform-cent
    case. A price sitting exactly on a band boundary belongs to TWO bands, and
    the FINEST step among the bands containing it wins. First-match used to be
    the rule, and it is only "finer" at a band's LOWER edge — at an UPPER edge
    the earlier band is 10x COARSER, which multiplied BUY_SLIPPAGE_TICKS by a
    10x tick exactly there and LOOSENED a buy cap that is a bid (TS-10).

    These grids are NESTED: $0.01 ⊂ $0.001 ⊂ $0.0001, so every point of a
    coarser grid is also a point of any finer one. Later price math relies on
    that — a cap computed as price + n × tick that crosses into a neighbouring
    band still lands on a valid grid point of that band, and the $0.01 fallback
    below is valid on every regime — so this function does not need to
    re-quantize across band edges.

    Returns a Decimal (never a float) because the V2 order endpoint takes
    dollar-string prices: binary float noise in a tick size would propagate
    into a price string the exchange rejects as off-grid.

    Args:
        market (Any): A market object — ApiMarket or any object with
            `price_level_structure` (str) and `price_ranges`
            (list[PriceRange] | None) attributes. Missing attributes are
            treated as unknown, not as an error.
        price_dollars (float): The price at which the tick size is needed, in
            dollars. Range: [0, 1].

    Returns:
        Decimal: The FINEST tick size in dollars among the bands containing
            that price. Falls back to Decimal(config.DEFAULT_TICK_SIZE_DOLLARS)
            when the structure is uniform-cent or unknown, when no band
            contains the price, or when every containing band's step is
            nonpositive — logging a warning in the latter two cases, which
            indicate a payload that drifted from the shapes above.
    """
    default = Decimal(DEFAULT_TICK_SIZE_DOLLARS)
    structure = getattr(market, "price_level_structure", "") or ""
    bands = getattr(market, "price_ranges", None)
    # Uniform-cent markets (and any market whose bands failed to parse — see
    # _parse_price_ranges' fail-soft contract) use the coarse default grid.
    if structure in ("", "linear_cent") or not bands:
        return default

    # Finest containing band wins (see docstring). Scanning every band instead
    # of returning on the first match also means one malformed band no longer
    # discards a valid later one — the old `break` abandoned the whole list.
    finest: Decimal | None = None
    for band in bands:
        try:
            if band.start <= price_dollars <= band.end:
                # Decimal(str(...)), never Decimal(float): the float came from
                # parsing a dollar string and str() round-trips it back exactly.
                step = Decimal(str(band.step))
                if step > 0 and (finest is None or step < finest):
                    finest = step
        except (AttributeError, TypeError, InvalidOperation):
            # This band is unreadable; keep scanning the rest rather than
            # throwing away bands that may well be intact.
            continue
    if finest is not None:
        return finest

    # Only reached when no readable band with a positive step covers this price.
    # This runs for each order leg and each size the sizer tries, so one market
    # can warn many times a run.
    logging.warning(
        "No usable tick band for %s at price %.4f (structure=%r) — falling back to $%s",
        getattr(market, "ticker", "<unknown>"), price_dollars, structure, DEFAULT_TICK_SIZE_DOLLARS,
    )
    return default



# Lowest valid V2 limit price, in dollars. Kalshi prices live in the open unit
# interval — 0 and 1 are settlement values, not tradeable levels — and the
# finest grid in any regime is $0.0001, so this is the extreme valid bottom
# tick. The top of grid is not a module constant: it depends on the market's
# own tick regime and is derived per market by v2_top_of_grid_price() from
# config.V2_ROLLBACK_BID_PRICE_DOLLARS.
_V2_MIN_PRICE = Decimal("0.0001")

# The scanned price is rounded to 6 decimals before it is rounded up onto the
# tick grid, so float noise cannot push it up a whole extra tick (TS-03). No
# Kalshi price has a 7th decimal, so this only removes noise.
_SCANNED_PRICE_QUANTUM = Decimal("0.000001")

def ceil_to_tick(price: Decimal, tick: Decimal) -> Decimal:
    """
    Round a price UP to the next point of a tick grid.

    Used by v2_limit_price for a buy leg's price cap. It rounds up, never
    down, because a cap below the scanned price could never fill.

    Args:
        price (Decimal): Price in dollars to round. Range: [0, 1].
        tick (Decimal): Tick size in dollars for the grid to land on. Must be
            > 0 (tick_size_for_price guarantees this).

    Returns:
        Decimal: The smallest grid point >= price. Returns price unchanged when
            it already sits exactly on the grid.
    """
    return (price / tick).to_integral_value(rounding=ROUND_CEILING) * tick


def floor_to_tick(price: Decimal, tick: Decimal) -> Decimal:
    """
    Round a price DOWN to the nearest point of a tick grid (ceil_to_tick's mirror).

    trader._sale_limit rounds a held NO's YES bid down with it, so the NO never
    sells below its computed price. Quantize a float price to six decimals
    first: Decimal(0.57) is a hair below 0.57 and would floor to 0.56.

    Args:
        price (Decimal): Price in dollars, at most six decimals. Range: [0, 1].
        tick (Decimal): Tick size in dollars. Must be > 0.

    Returns:
        Decimal: The largest grid point <= price (price itself when on the grid).
    """
    return (price / tick).to_integral_value(rounding=ROUND_FLOOR) * tick


def v2_bottom_of_grid_price(market: Any) -> Decimal:
    """
    The lowest tradeable level of one market's own tick grid, in dollars.

    One tick above 0 (0.01 on a linear-cent grid, 0.0001 on a centi-cent edge
    band). Buy legs and sales are kept at or above it; the V2 probe sells at it.

    Args:
        market (Any): Any object exposing price_level_structure / price_ranges.

    Returns:
        Decimal: The lowest valid price level on this market's grid.
    """
    return tick_size_for_price(market, float(_V2_MIN_PRICE))


def v2_top_of_grid_price(market: Any) -> Decimal:
    """
    The highest tradeable level of one market's own tick grid, in dollars.

    config.V2_ROLLBACK_BID_PRICE_DOLLARS is the target on the finest grid
    ($0.0001 ticks); this rounds it down onto the grid of the band that
    contains it. Down, not up, because rounding up would leave the open unit
    interval (1 is a settlement value, not a tradeable level). The result is
    0.99 on a linear-cent grid, 0.999 on deci-cent and 0.9999 on a centi-cent
    edge band; a flat 0.99 would miss asks resting between 0.99 and 1 on the
    finer grids.

    It is the one definition of a market's top level: the unwind of a failed
    trade's NO leg bids at exactly this level (trader._build_rollback_order_v2),
    unwind_loss_cap_price keeps the sizer's cap at or under it,
    trader._sale_limit keeps a sale's price at or under it, and the human-run
    order-path check submits at exactly this level (trader re-exports it as
    _v2_top_of_grid_price, the name the trader's callers and that check read).

    Args:
        market (Any): The market whose grid to use. Any object exposing
            price_level_structure / price_ranges.

    Returns:
        Decimal: The highest valid price level on this market's grid.
    """
    target = Decimal(V2_ROLLBACK_BID_PRICE_DOLLARS)
    return floor_to_tick(target, tick_size_for_price(market, float(target)))


def rollback_floor_cents(no_price_dollars: float) -> int:
    """
    Lowest NO price per contract, in cents, that a trade is sized to unwind at.

    If a pair's YES leg does not fill after its NO leg did, the bot unwinds
    (buys back) the NO leg. This floor is the NO leg's entry price less
    config.ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT (the loss cap), kept within 1..99
    cents: closing the NO at the floor loses at most that much per contract.
    unwind_loss_cap_price turns it into the highest YES price within the cap,
    which bounds the size of every trade (unwind_reach), so a book that holds
    still lets the unwind close the whole NO leg within the cap. (The unwind
    order itself bids at the top of the grid, v2_top_of_grid_price, so a book
    that moved still closes what it can.) This is the one place that
    arithmetic is written.

    The entry price is taken in whole cents rounded UP, so the floor is never
    more than the loss cap below the NO price it is handed (to within a
    millionth of a cent; see the comment below). A NO leg of one
    contract at 0.56 and one at 0.57 pays 0.565 on average; rounded down to
    56 cents, the floor would be 44 cents, and buying the NO back there
    loses 12.5 cents a contract.

    Args:
        no_price_dollars (float): The NO leg's entry price in dollars, (0, 1):
            the price the trade pays at its own size (leg_prices of the sized
            pair, or of a size the sizer is testing).

    Returns:
        int: The floor in cents, always within [1, 99].
    """
    # Up to the whole cent at or above it, so a sub-cent average (0.565)
    # counts as 57 cents, never 56. round(..., 6) first takes off float noise
    # under a millionth of a cent: 0.56 * 100 is 56.00000000000001, which the
    # ceiling alone would push to 57
    entry_cents = math.ceil(round(no_price_dollars * 100, 6))
    return max(1, min(99, entry_cents - ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT))


def unwind_loss_cap_price(no_price_dollars: float, market: Any) -> Decimal:
    """
    Highest YES price at which buying back the NO leg loses at most the loss cap.

    Holding NO is the same as being short YES, so the unwind buys YES on the
    NO leg's market. Closing the NO at rollback_floor_cents is a YES price of
    1 - floor/100 dollars. That price is rounded UP onto the grid of the band
    it falls in, so it is always a valid level (it is a whole-cent price and
    every grid holds whole cents, so today the rounding changes nothing), and
    kept at or under v2_top_of_grid_price, the market's highest level.
    unwind_reach counts the sellers at or under it to size each trade; the
    unwind order itself bids at the top of the grid.

    Args:
        no_price_dollars (float): The NO leg's entry price in dollars, (0, 1).
        market (Any): The NO leg's market, for its tick grid (any object
            exposing price_level_structure / price_ranges).

    Returns:
        Decimal: A valid grid level in dollars, no higher than the market's
            top level.
    """
    # The loss floor mirrored onto the YES book: closing the NO at floor cents
    # is a YES buy-back at (1 - floor) dollars
    cap = Decimal("1") - Decimal(rollback_floor_cents(no_price_dollars)) / Decimal("100")
    # Rounded up onto the grid of the band the cap sits in, so it is a valid level
    cap = ceil_to_tick(cap, tick_size_for_price(market, float(cap)))
    # Never above the highest level this market can quote
    return min(cap, v2_top_of_grid_price(market))


def unwind_reach(pair: Any, unwind_levels: tuple, price_a: float, price_b: float) -> float:
    """
    Contracts an unwind of this pair's NO leg could buy back within the loss cap.

    The unwind buys YES on the NO leg's market from the YES asks resting
    there (unwind_levels, which _no_leg_yes_asks reads off that market's NO
    bids). The unwind order itself bids at the top of the market's grid
    (trader._build_rollback_order_v2), so it buys from every seller; for this
    size bound only the asks at or under unwind_loss_cap_price of the NO
    leg's own entry price count. The sizer buys no more contract pairs than
    this (strategy._evaluate_size), and validate_pair_price drops a trade
    whose fresh book holds fewer than its count (DR-80), so on a book that
    holds still between the two legs the unwind closes the whole NO leg
    within the loss cap.

    Args:
        pair (Any): A time-series pair (CandidatePair, or anything exposing
            pair_type, market_a and market_b): leg_sides says which market
            carries the NO leg, and that market gives the tick grid.
        unwind_levels (tuple): (YES ask in dollars, contracts) on the NO leg's
            market, cheapest first (CandidatePair.unwind_levels).
        price_a (float): market_a's leg price, in dollars, for the size being
            tested.
        price_b (float): market_b's leg price, likewise.

    Returns:
        float: Contracts resting at or under the unwind's loss-cap price.

    Raises:
        ValueError: For any pair type but time-series (leg_sides).
    """
    # leg_sides is the one source of which market carries the NO leg (market_b
    # for a time-series pair); its price is the one the NO order pays
    side_a, _side_b = leg_sides(getattr(pair, "pair_type", None))
    no_price, no_market = ((price_a, pair.market_a) if side_a == "no"
                           else (price_b, pair.market_b))
    cap = float(unwind_loss_cap_price(no_price, no_market))
    # PRICE_EPSILON: an ask exactly on the cap counts (TS-09)
    return sum(qty for ask, qty in unwind_levels if ask <= cap + PRICE_EPSILON)


def v2_limit_price(leg_kind: str, scanned_price_dollars: float, market: Any) -> Decimal:
    """
    Compute the limit price for one V2 buy leg, in dollars.

    A V2 buy leg is a fill-or-kill limit order (it fills in full at once or
    not at all), so this price is its price protection: the order never pays
    more than it. The price is the scanned price, rounded to 6 decimals and
    then up onto the market's tick grid, plus BUY_SLIPPAGE_TICKS ticks for a
    book that moved since the pre-execution check. A NO buy is sent as a YES
    ask at 1 - that cap (see _V2_LEG_SIDE).

    The final price is rounded up again onto the grid of the price band it
    lands in (a market can have several bands with different tick sizes), so
    it is always a valid level. When that band is coarser, this can loosen the
    cap by up to one of its ticks. The result is then kept one tick inside 0
    and 1 on this market's grid.

    Args:
        leg_kind (str): Which KIND of leg is being priced — "buy_yes" or
            "buy_no". Any other value is treated as a YES-style leg (the price
            is used as-is). A plain string, not a _Leg: this helper prices one
            side and knows nothing about which of the pair's markets it is on.
        scanned_price_dollars (float): The scanned depth-weighted per-contract
            price for this leg, in dollars. Range: (0, 1). For "buy_no" this is
            the NO price (the NO leg's _Leg.price_dollars), which is
            complemented into a YES-book ask price.
        market (Any): The market object the leg trades, used only to look up its
            tick grid. Any object exposing price_level_structure / price_ranges.

    Returns:
        Decimal: The limit price in dollars — a valid grid point of the band
            containing it, clamped one tick inside the open unit interval on
            this market's grid.
    """
    # Every scanned level is 1.0 - float(bid) (scanner._bids_to_ask_levels),
    # and 20 of the 99 whole-cent complements land one ULP ABOVE the exact
    # cent (0.43 -> 0.5700000000000001). Un-quantized, _ceil_to_tick steps a
    # whole extra tick and the FoK limit carries 2 x BUY_SLIPPAGE_TICKS of
    # tolerance instead of 1 (TS-03).
    scanned = Decimal(str(scanned_price_dollars)).quantize(_SCANNED_PRICE_QUANTUM)
    # Cross-module: the market's own tick grid is the only authority on what
    # price levels the exchange will accept for this leg
    tick = tick_size_for_price(market, scanned_price_dollars)
    cap = ceil_to_tick(scanned, tick) + BUY_SLIPPAGE_TICKS * tick
    # Buying NO is selling YES on the single YES book, so the YES-side price is
    # the complement of the capped NO price
    price = Decimal("1") - cap if leg_kind == "buy_no" else cap
    # Re-quantize onto the grid of the band the FINAL price sits in (see
    # docstring: ceiling is protective — worst case is a killed FoK)
    final_tick = tick_size_for_price(market, float(price))
    price = ceil_to_tick(price, final_tick)
    # Grid-aware clamp: the extreme valid levels are one tick inside 0 and 1
    # on this market's own grid at each end of the book
    bottom_tick = v2_bottom_of_grid_price(market)
    top_tick = tick_size_for_price(market, float(Decimal("1") - _V2_MIN_PRICE))
    return min(max(price, bottom_tick), Decimal("1") - top_tick)


def v2_effective_cap(leg_kind: str, scanned_price_dollars: float, market: Any) -> Decimal:
    """
    The V2 FoK cap for one buy leg, expressed in that leg's OWN side terms.

    v2_limit_price returns the price that goes on the WIRE, which for a NO leg
    is a YES-book ask of 1 - cap. Callers that need to compare the cap against
    NO-side level prices — strategy's reachability gate, validate_pair_price's
    pre-execution re-check — need the NO price, so this undoes that complement
    and nothing else.

    It exists so those callers never re-derive the cap themselves. TS-08 is
    precisely "the size and the cap disagree", and a second copy of the formula
    guarantees they disagree again; going through v2_limit_price means the
    number tested here is the number the order body will carry, including the
    NO leg's complement round-trip, which can TIGHTEN the effective NO cap on a
    sub-cent grid.

    Args:
        leg_kind (str): "buy_yes" or "buy_no", as for v2_limit_price.
        scanned_price_dollars (float): The leg's per-contract price in dollars
            — for "buy_no" the NO price. Range: (0, 1).
        market (Any): The market the leg trades, for its tick grid.

    Returns:
        Decimal: The highest per-contract price this leg can pay, in the leg's
            own side's terms — a YES price for "buy_yes", a NO price for
            "buy_no". A level priced above it cannot fill under this order.
    """
    wire = v2_limit_price(leg_kind, scanned_price_dollars, market)
    # Buying NO is selling YES, so the NO-side cap is the complement of the
    # YES-book ask that actually gets submitted.
    return Decimal("1") - wire if leg_kind == "buy_no" else wire


@dataclass(frozen=True)
class HeldPosition:
    """
    One market the account holds, as GET /portfolio/positions reports it.

    Attributes:
        ticker (str): The market's ticker.
        count (float | None): Signed contracts (position_fp): positive YES,
            negative NO. None when the listing's value cannot be read, or the
            ticker is listed on more than one row: the market is still held
            (get_held_tickers' conservative rule) but is never part of a pair
            the bot adds to.
        exposure_dollars (float | None): market_exposure_dollars ("Cost of the
            aggregate market position in dollars", Kalshi's API reference), or
            None when absent, unreadable, not finite, negative, too large for
            a float, or the ticker is listed on more than one row.
        fees_dollars (float | None): fees_paid_dollars ("Fees paid on fill
            orders, in dollars"), read the same way.
    """
    ticker: str
    count: float | None
    exposure_dollars: float | None
    fees_dollars: float | None


@dataclass(frozen=True)
class HeldPair:
    """
    A held position a run may add to: an exact pair, or one leg whose partner has paid out.

    Built only by held_pairs, from held markets alone on their ladder (no
    other held market shares a ladder label with them, and every held
    market's ladder is known), with readable costs. Two shapes:

    - An exact pair: two held markets, one held YES and one held NO, of equal
      size. A candidate adds to it only when it names the same two tickers
      with the same side on each (matches).
    - A lone leg: one held market whose partner is gone from the positions
      listing (it paid out). A candidate adds to it when it buys the side
      held on that market and pairs it with a market the account does not
      hold (matches); find_time_series_pairs also checks that the new market
      sits on no other held ladder.

    Its stake (stake_dollars, the worth plus the fees) is what sizing and the
    at-cap check subtract.

    Attributes:
        sides (tuple[tuple[str, str], ...]): (ticker, "yes" | "no") per held
            market, sorted by ticker: two for an exact pair, one for a lone
            leg.
        count (float): Contracts held on each market.
        cost_dollars (float): The held markets' exposure plus fees paid: what
            the account paid for them, named in the logs.
        value_dollars (float): The held markets' worth at today's prices, fees
            left out: each market's contracts times the ask of the side held
            there (its exposure when the market has no usable ask this run).
            For a lone leg, that one market's worth alone.
        fees_dollars (float): The held markets' fees paid
            (HeldPosition.fees_dollars).
        labels (frozenset): The held markets' ladder labels (scanner.ladder_keys),
            read for a lone leg: a new market it pairs with may sit on these
            held ladders and no other. Empty when not given.
    """
    sides: tuple[tuple[str, str], ...]
    count: float
    cost_dollars: float
    value_dollars: float
    fees_dollars: float
    labels: frozenset = frozenset()

    @property
    def lone(self) -> bool:
        """
        Say whether this is a lone leg (one held market whose partner has paid out).

        Returns:
            bool: True for one held market, False for an exact pair.
        """
        return len(self.sides) == 1

    @property
    def stake_dollars(self) -> float:
        """
        Return what the held markets already stake: their worth at today's prices plus the fees paid.

        What sizing and the at-cap check subtract from the pair's Kelly share
        (config.held_pair_fraction): an add-on tops the pair up to that share
        of the portfolio value. The fees count because they were spent on the
        pair and the portfolio value no longer holds them, so a pair that
        bought its whole share adds nothing more at unchanged prices.

        Returns:
            float: value_dollars plus fees_dollars.
        """
        return self.value_dollars + self.fees_dollars

    def matches(self, market_a: Any, market_b: Any, pair_type: str) -> bool:
        """
        Say whether a candidate buys what is held, each held market on its held side.

        The bot trades time-series pairs only, and nothing forms any other
        kind, so a candidate of another type is refused first, with one
        WARNING naming the held tickers and the type, before its markets or
        sides are read.

        Args:
            market_a (Any): The candidate's market A, once its legs are ordered.
            market_b (Any): The candidate's market B.
            pair_type (str): Its type; anything but "time_series" is refused.
                leg_sides says which side each leg buys.

        Returns:
            bool: False for any pair type but time-series. For an exact pair,
                True when the two tickers are this pair's and each leg buys
                the side held on it. For a lone leg, True when one of the two
                tickers is the held market and its leg buys the side held
                there (the other market is new).
        """
        # A candidate of another type is a bug and adds to nothing
        if pair_type != "time_series":
            logging.warning(
                "Not adding to the held position on %s: the candidate's type is %r, "
                "not a time-series pair, and the bot trades time-series pairs only",
                " / ".join(str(ticker) for ticker, _side in self.sides), pair_type)
            return False
        side_a, side_b = leg_sides(pair_type)
        ticker_a = getattr(market_a, "ticker", None)
        ticker_b = getattr(market_b, "ticker", None)
        # One ticker named twice is not two markets
        if ticker_a == ticker_b:
            return False
        bought = {ticker_a: side_a, ticker_b: side_b}
        if self.lone:
            # The held market, bought on the side held there
            ticker, side = self.sides[0]
            return bought.get(ticker) == side
        return dict(self.sides) == bought


def pair_held(pair: Any) -> "HeldPair | None":
    """
    Return the held pair a candidate adds to, or None for an ordinary candidate.

    Read by type, never truthiness: a MagicMock pair's auto-attribute is
    truthy (the rule _depth_levels follows), and must not make an ordinary
    pair an add-on.

    Args:
        pair (Any): A CandidatePair, or anything standing in for one.

    Returns:
        HeldPair | None: pair.held when it is a HeldPair, else None.
    """
    held = getattr(pair, "held", None)
    return held if isinstance(held, HeldPair) else None


def _add_on_for(add_on_pairs: dict, add_on_tickers: set, ticker_a: Any,
                ticker_b: Any) -> HeldPair | None:
    """
    Return what a candidate on two tickers would add to, or None.

    An exact held pair is found by its two tickers. A lone leg (one held
    market whose partner has paid out) is found by its one ticker, and only
    when the candidate's other market is not held itself: a candidate
    touching two held markets that are not one exact pair adds to nothing.
    find_time_series_pairs still checks the sides (HeldPair.matches) and,
    for a lone leg, the new market's ladders.

    Args:
        add_on_pairs (dict): held_pairs' result, frozenset of held tickers ->
            HeldPair.
        add_on_tickers (set): Every ticker in add_on_pairs' keys.
        ticker_a (Any): The candidate's first ticker.
        ticker_b (Any): Its second ticker.

    Returns:
        HeldPair | None: The exact pair or lone leg the candidate would add
            to, or None.
    """
    exact = add_on_pairs.get(frozenset((ticker_a, ticker_b)))
    # A lone leg's key holds one ticker, so one ticker named twice could find one
    if exact is not None and not exact.lone:
        return exact
    found = [(ticker, add_on_pairs.get(frozenset((ticker,)))) for ticker in (ticker_a, ticker_b)]
    found = [(ticker, held) for ticker, held in found if held is not None]
    # Exactly one held market, and the other market new to the account
    if len(found) != 1:
        return None
    ticker, held = found[0]
    other = ticker_b if ticker == ticker_a else ticker_a
    if other in add_on_tickers:
        return None
    return held


@dataclass
class CandidatePair:
    """
    A candidate pair of correlated markets with a detectable price gap.

    Which side each leg buys, and therefore which two of the four quoted
    prices are LEG prices, comes from pair_type — read them through
    leg_sides() / leg_prices(), never by position. Both accept only a
    time-series pair (the only kind find_time_series_pairs forms) and raise
    ValueError for any other pair_type:

      time_series: YES on market_a (the EARLIER contract) at pA, NO on
                   market_b (the later one) at nB. "Earlier" means earlier by
                   close_time for a cross-event pair, and earlier by STATED
                   DEADLINE for a same-event ladder (DR-73), whose rungs a
                   settled event closes at one instant — read the gap through
                   pair_gap_days(), never by re-deriving it from close_time.
                   Three settlement cells
                   exist: event by A's deadline (A=YES, hence B=YES; YES-on-A
                   pays), never by B's (A=NO, B=NO; NO-on-B pays), or in
                   between (A=NO, B=YES; both legs worthless — the one loss
                   cell). A=YES with B=NO is impossible for a
                   cumulative-deadline pair, and find_time_series_pairs now
                   screens both legs' WORDING for that premise (a heuristic,
                   scanner.deadline_phrasing) instead of assuming it. This is
                   a directional bet, not an arbitrage: it profits only if the
                   market overstates the in-between probability (see
                   config.time_series_profit_prob).

    Attributes:
        market_a (Any): The earlier contract — by close_time for a
            cross-event pair, by STATED deadline for a same-event ladder
            (DR-73).
        market_b (Any): The later contract, by the same ordering.
        pA (float): YES ask price of market A in dollars (cost to buy YES on A).
            Range: [0, 1]. A leg price: the YES leg's.
        pB (float): YES ask price of market B in dollars (what a YES contract
            on market B costs). Range: [0, 1]. Not a leg price: the spread
            rule tests it against pA (in the finder, and again on the fresh
            book in enrichment), and the forecast reads mid_spread rather
            than it, though mid_spread reads the same quote at half weight
            (it is one of the two quotes the later market's midpoint
            averages), a quote neither leg buys from.
        nA (float): NO ask price of market A in dollars (what a NO contract on
            market A costs). Range: [0, 1]. Reporting-only (still read so the
            prod log's "nA (NO ask)" column stays meaningful). On the live
            path a time_series pair's nA stays
            the finder's scan-time quote: enrichment refreshes pB but not nA,
            so that column is not the earlier market's NO ask the forecast
            read off its book. Of a run's outputs, only the "Trade computed"
            log line prints the mid spread the forecast read. A backtest
            candidate's nA is that Monday's quote, the one its forecast reads.
        tradeable (bool): True when the two LEG prices sum to less than
            1 - fee_per_pair_approx(leg prices) — i.e. a win scenario pays more
            than the pair costs — and pB > pA. The flag is no settlement
            guarantee: a time-series pair profits only when the in-between
            probability is overstated.
        canonical_title (str): Grouping key used to identify the pair — the
            normalized title+outcome key (scanner.time_series_group_key).
        pair_type (str): Strategy variant: "time_series" for pairs differing
            only in deadline, the only type the bot trades. The side helpers
            (leg_sides, leg_prices) raise ValueError for any other.
        max_contracts (int): How many contracts the pair's written leg prices
            are valid for — the affordability-bounded qualifying depth set by
            enrich_with_orderbook_prices(). 0 means NOT ENRICHED (uncapped);
            enrichment never writes 0, dropping such a pair instead.
        nB (float): NO ask price of market B in dollars (cost to buy NO on B).
            Range: [0, 1]. A leg price: the NO leg's.
        stated_gap_days (int | None): For a same-event ladder (DR-73), the
            calendar-day gap between the two legs' STATED deadlines — the gap
            that ordered the legs, chose the price tier and was checked
            against MAX_DEADLINE_GAP_DAYS at pair formation, carried out
            rather than recomputed because a settled or same-day-closing
            event gives its rungs a close_time gap of zero. None for every
            other pair, meaning "tier this pair on close_time". Read it
            through pair_gap_days(), never by testing truthiness: a genuine
            0-day stated gap is falsy.
        depth_levels (tuple): The pair's qualifying order-book depth as
            (price_a, price_b, qty) triples in MARKET order, ascending by
            combined price — oriented once by enrich_with_orderbook_prices via
            leg_sides, the same source of truth leg_prices follows, so readers
            need no pair-type logic. Empty () before enrichment. This is what
            lets strategy.compute_trade price the exact n it sizes
            (scanner.prefix_fill_prices) instead of reusing one scalar average
            computed over depth the trade could never reach.
        held (HeldPair | None): The held pair (or lone held leg) this
            candidate adds to, set by find_time_series_pairs only for one in
            its add_on_pairs; None for every other pair. Read it through pair_held(), by type.
            Enrichment and compute_trade copy it through dc_replace, so it
            reaches spec.pair.
        mid_spread (float | None): For a time-series pair, the later
            market's midpoint minus the earlier one's
            (config.time_series_mid_spread; a midpoint is halfway between a
            market's YES ask and its YES bid): the market's chance that the
            event lands between the two deadlines, and the time-series
            forecast's one input (strategy._kelly_p_at, DR-78). Enrichment
            writes it from the tops of the two order books it fetched, once it
            has priced the pair at its fills and found a YES ask on the later
            book; the backtest writes it from that Monday's candle quotes.
            None before that. The finder never sets it. Read it through
            pair_mid_spread(), by type: the sizer refuses a time-series pair
            without a usable one.
        category (str | None): The Kalshi category of the series of the
            pair's earlier market, as Kalshi's series listing names it; None
            when nothing has set it, or the listing lacks the series. The
            finder never sets it: a live run with per-category k on files
            every pair it may buy or add to right after the category/tag
            filter (main._with_categories, through historical.listed_category,
            the one filing rule, which never guesses from the ticker prefix),
            and a run with it off sets it on no pair. The backtest sets it on
            each pair it sizes (backtester._candidate_pair, from the category
            the simulation filed the candidate under by the same rule; None
            when the simulation had no listing). With per-category k on,
            the sizer reads the pair's k from the run's table at it
            (strategy.pair_k): its category's cell in the band of its mid
            spread, or that band's k for a category the table does not name;
            a pair with no category has no k and is not sized. With
            per-category k off it changes nothing: every pair is sized at the
            run's one k. Enrichment and compute_trade copy it through
            dc_replace, so it reaches spec.pair.
        unwind_levels (tuple | None): The YES asks on the NO leg's market
            (market_b, the later contract), as (price in dollars, contracts),
            cheapest first: the sellers an unwind of the NO leg buys from
            when the YES leg does not fill (DR-80). Enrichment writes them
            from the book it priced the pair on (_no_leg_yes_asks), and the
            sizer buys no more contract pairs than unwind_reach counts among
            them under the unwind's loss cap. None means no book was read
            (the sizer then has no unwind check; validate_pair_price reads
            the book again before every order and always checks); () means
            the book holds no sellers, which leaves no size to buy.
        model_p (float | None): In model mode (config.LiveSettings.model),
            the pinned model's chance that this pair pays; None when the
            pair has not been scored, which is always so with model mode off
            (config.pair_interval_discount refuses a score then). The sizer
            prices the pair at it (strategy.pair_k hands it to
            pair_interval_discount, which gives the k at which the forecast
            equals it), and a pair in model mode without one is not sized.
            The backtest's model replays set it (backtester's
            _candidate_pair, the model's forecast for the pair that day),
            and so does the live scorer of priced pairs
            (model_live.score_pairs), only for a pair that passes all its
            tests (any live run in model mode, real-money runs included).
            Enrichment and compute_trade copy it
            through dc_replace, so it reaches spec.pair.
        top_asks (tuple | None): The four asks at the tops of the two order
            books enrichment read, in dollars, in this order: market A's
            YES ask, A's NO ask (1.0 when A's book has no YES bid), market
            B's YES ask, B's NO ask: exactly the four quotes enrichment hands
            config.time_series_mid_spread for mid_spread, written in the same
            step. None before enrichment, and on a pair whose later book has
            no YES ask. Model mode's 2-cent check of a pair before it is
            bought or added to on a model's score reads them
            (model_live.score_pairs hands them to config.quotes_held, against
            the four asks of the row the model scored the pair at; no live
            run calls it yet): it reads these tops, never pA and nB (average
            fills over the book) or nA (the finder's quote from the start of
            the run).
    """
    market_a: Any           # EARLIER contract (close_time, or STATED deadline for a DR-73 ladder)
    market_b: Any           # the later one, by the same ordering
    pA: float               # yes_ask_dollars of A (cost to buy YES on A) — a LEG price for time_series
    pB: float               # yes_ask_dollars of B (cost of a YES contract on B) — not a leg price
    nA: float               # no_ask_dollars of A  (cost of a NO contract on A)  — reporting-only
    tradeable: bool         # True when a win scenario pays more than the leg prices + approx fees
    canonical_title: str    # grouping key (scanner.time_series_group_key)
    pair_type: str          # "time_series", the only type the side helpers accept
    max_contracts: int = 0  # qualifying contracts from order book (0 = not yet enriched)
    nB: float = 0.0         # no_ask_dollars of B (cost to buy NO on B) — a LEG price for time_series
    # Qualifying (price_a, price_b, qty) depth in MARKET order, ascending by
    # combined price; () = not enriched. Read via prefix_fill_prices().
    depth_levels: tuple[tuple[float, float, float], ...] = ()
    # DR-73: a same-event ladder's STATED deadline gap, which ordered the legs
    # and chose the tier; None = tier this pair on close_time. Read via
    # pair_gap_days(), never by truthiness (a 0-day stated gap is falsy).
    stated_gap_days: int | None = None
    # The held pair or lone held leg this candidate adds to (set by
    # find_time_series_pairs only for one in its add_on_pairs); None for every
    # other pair. Read via pair_held(), by type.
    held: HeldPair | None = None
    # A time-series pair's later market's YES midpoint minus the earlier
    # one's (config.time_series_mid_spread), the forecast's input: written by
    # enrichment from the tops of both books, and by the backtest from that
    # Monday's candle quotes; None until then. Read via pair_mid_spread(), by
    # type.
    mid_spread: float | None = None
    # The Kalshi category of the earlier market's series, from Kalshi's
    # series listing, set by a live run's filing while per-category k is on
    # (main._with_categories, through historical.listed_category) and by
    # the backtest's _candidate_pair (filed by the same rule); None when
    # nothing has set it (every live pair of a run with the mode off) or the
    # listing lacks the series. With per-category k on, the sizer reads
    # the pair's k from the run's table at it (its cell, or its band's k for
    # a category the table lacks; strategy.pair_k), and a pair with none is
    # not sized. With per-category k off it changes nothing
    category: str | None = None
    # The YES asks on the NO leg's market, (price, qty) cheapest first: what an
    # unwind of the NO leg buys from (DR-80). None = no book was read (the
    # sizer then has no unwind check; validate_pair_price always re-reads it);
    # () = no sellers, so no size fits.
    unwind_levels: tuple[tuple[float, float], ...] | None = None
    # In model mode, the pinned model's chance that the pair pays; None when
    # not scored (always so with model mode off). Set by
    # model_live.score_pairs and the backtest's model replays; read by
    # strategy.pair_k
    model_p: float | None = None
    # The tops of both books as enrichment read them, (A's YES ask, A's NO
    # ask, B's YES ask, B's NO ask) in dollars: the four quotes of its mid
    # spread. None before enrichment. Read by model mode's 2-cent check of a
    # purchase or add-on (model_live.score_pairs, through config.quotes_held)
    top_asks: tuple[float, float, float, float] | None = None


def leg_sides(pair_type: str) -> tuple[str, str]:
    """
    Return which side each leg of a pair buys, as (side on market_a, side on market_b).

    A time-series pair buys YES on the earlier contract (market_a) and NO on
    the later one (market_b), config.TIME_SERIES_LEG_SIDES. The bot trades
    time-series pairs only, and every place a pair comes in refuses any other
    type before this is read (enrichment, the price check before an order,
    the add-on check, sizing and the portfolio pick live; held_pair_kind
    for trims; the backtest's entry refusal; the saved-results format the
    dashboard reads), so any other pair_type — None and a test double's
    auto-attribute included — is a bug, and raises rather than being given
    sides.

    Args:
        pair_type (str): CandidatePair.pair_type; only "time_series" is accepted.

    Returns:
        tuple[str, str]: config.TIME_SERIES_LEG_SIDES, ("yes", "no").

    Raises:
        ValueError: For any pair_type but the exact string "time_series".
    """
    if pair_type != "time_series":
        # Reached only by a bug: every entry point refuses other types first
        raise ValueError(f"not a time-series pair type: {pair_type!r}")
    return TIME_SERIES_LEG_SIDES


def leg_prices(pair: Any) -> tuple[float, float]:
    """
    Return the per-contract cost of the side actually bought on each leg.

    This is the only mapping from a pair's four quoted prices to the two prices
    the pipeline sizes, fees and submits against: (pA, nB) for a time-series
    pair (YES on market_a, NO on market_b, the sides leg_sides gives). Reads nB
    directly rather than defaulting it — a real CandidatePair always carries
    it, and a mock that lacks it should fail loudly instead of pricing a leg at
    a placeholder.

    Args:
        pair (Any): A CandidatePair (or an object exposing pair_type, pA and
            nB). pair_type is read with a default of None, so a pair that
            carries none raises ValueError like any other type but
            time-series, never AttributeError.

    Returns:
        tuple[float, float]: (price of the leg on market_a, price of the leg on
            market_b), dollars in (0, 1).

    Raises:
        ValueError: For any pair_type but the exact string "time_series"
            (see leg_sides).
    """
    pair_type = getattr(pair, "pair_type", None)
    if pair_type != "time_series":
        # Reached only by a bug: every entry point refuses other types first
        raise ValueError(f"not a time-series pair type: {pair_type!r}")
    return pair.pA, pair.nB


def market_fee_multiplier(market: Any) -> float:
    """
    Return the fee multiplier one market's leg is charged at.

    The one reader of a market's _fee_multiplier (set by
    main._attach_fee_multipliers live and backtester._candidate_pair in the
    backtest), read by type: a market that carries none, a test double's
    auto-attribute or anything that is not a number reads 1.0, and a listed
    multiplier counts only when config.CONFIRMED_FEE_MULTIPLIERS holds it
    (config.confirmed_fee_multiplier).

    Args:
        market (Any): A market (ApiMarket, or anything exposing _fee_multiplier).

    Returns:
        float: The multiplier to price this market's leg fee at.
    """
    return confirmed_fee_multiplier(getattr(market, "_fee_multiplier", 1.0))


def leg_fee_multipliers(pair: Any) -> tuple[float, float]:
    """
    Return each leg's fee multiplier, as (market_a's, market_b's), in MARKET order.

    The same order as leg_prices(pair), so fee_per_pair_approx(*leg_prices(pair),
    multiplier_a=a, multiplier_b=b) prices each leg at its own market's
    multiplier. A time-series pair's NO leg is market_b, so it gets market_b's
    multiplier; code that works in submission order (NO leg first) must map
    each leg to its own market, never use this tuple's positions as the legs'.

    Args:
        pair (Any): A CandidatePair (or anything exposing market_a and market_b).

    Returns:
        tuple[float, float]: (market_a's multiplier, market_b's multiplier),
            each through config.confirmed_fee_multiplier.
    """
    return (market_fee_multiplier(getattr(pair, "market_a", None)),
            market_fee_multiplier(getattr(pair, "market_b", None)))


def _side_fee_multipliers(pair: Any) -> tuple[float, float]:
    """
    Return the fee multipliers of the pair's YES leg and NO leg, in that (SIDE) order.

    Enrichment and validate_pair_price work in SIDE order, (yes_price,
    no_price) levels, so each side is mapped here to the market leg_sides
    puts it on. leg_sides accepts only a time-series pair and gives its
    legs, so the YES leg's multiplier is market_a's and the NO leg's is
    market_b's.

    Args:
        pair (Any): A CandidatePair.

    Returns:
        tuple[float, float]: (YES leg's multiplier, NO leg's multiplier).

    Raises:
        ValueError: For any pair type but time-series (leg_sides); both
            callers refuse such a pair before they get here.
    """
    mult_a, mult_b = leg_fee_multipliers(pair)
    side_a, _side_b = leg_sides(getattr(pair, "pair_type", None))
    if side_a == "yes":
        return mult_a, mult_b
    return mult_b, mult_a


def deadline_gap_days(market_a: Any, market_b: Any) -> int:
    """
    Return the whole-day gap between two markets' deadlines, independent of order.

    Uses timedelta.days on the close_time datetimes (the live scanner's
    arithmetic, which the backtester mirrors) on the absolute difference, so
    the result is the same whichever market is passed first. Both markets must
    carry a real datetime close_time — callers run downstream of
    _filter_active_markets, which drops markets without one.

    Args:
        market_a (Any): One leg's market, exposing a datetime close_time.
        market_b (Any): The other leg's market, exposing a datetime close_time.

    Returns:
        int: abs(market_b.close_time - market_a.close_time).days, >= 0.
    """
    return abs(market_b.close_time - market_a.close_time).days


def pair_gap_days(pair: Any) -> int:
    """
    Return the deadline gap a pair's price tier and ceiling must be measured on.

    One reader for the two quantities that can differ: a cross-event
    time-series pair is tiered on its legs' close_time gap
    (deadline_gap_days), while a same-event LADDER is tiered on the STATED
    deadline gap the finder ordered its legs by and already checked against
    MAX_DEADLINE_GAP_DAYS (DR-73). The two are not interchangeable — a
    settled or single-instant event closes every rung of a ladder at the same
    moment, so close_time would report a 0-day gap and silently drop such a
    pair from the 30% tier to the 15% one — so every downstream re-derivation
    of the tier goes through this helper rather than calling
    deadline_gap_days() itself.

    The stated gap is read by TYPE, not truthiness: a genuine 0-day stated gap
    is falsy, and bool is deliberately not accepted (type(True) is bool, not
    int), the same fail-safe-by-type rule strategy._depth_levels() follows —
    anything that is not exactly an int (a MagicMock's auto-attribute, None,
    a float) falls back to close_time.

    Args:
        pair (Any): A CandidatePair, or any object exposing market_a/market_b
            and optionally stated_gap_days.

    Returns:
        int: The pair's deadline gap in whole calendar days, >= 0.
    """
    stated = getattr(pair, "stated_gap_days", None)
    # Exact type, not isinstance: bool is an int subclass, and True would
    # otherwise be read as a one-day stated gap.
    if type(stated) is int:
        return stated
    return deadline_gap_days(pair.market_a, pair.market_b)


def known_gap_days(pair: Any) -> int | None:
    """
    Return the days between a pair's two deadlines (pair_gap_days); None when they cannot be read.

    What a pair's k is read with (config.pair_interval_discount's gap_days):
    strategy.pair_k reads it for a pair to buy or add to, and
    held_pair_gap_days for a pair the account holds, so the two count the
    days one way. A pair the finder formed always has them; None is a close
    time that is missing or no datetime, or one with a time zone beside one
    without, on a pair with no stated days. It never raises, so days that
    cannot be read reach the k rule as "not known".

    Args:
        pair (Any): A CandidatePair, or anything standing in for one.

    Returns:
        int | None: The whole days, 0 or more; None when they cannot be read.
    """
    try:
        gap = pair_gap_days(pair)
    except (AttributeError, TypeError):
        # A close time that is missing, or two that cannot be subtracted
        return None
    # By exact type, as pair_gap_days reads the stated days
    return gap if type(gap) is int else None


def pair_mid_spread(pair: Any) -> float | None:
    """
    Return the mid spread a time-series pair's forecast reads, or None if it has none to use.

    The mid spread is the later market's midpoint minus the earlier one's
    (config.time_series_mid_spread), which enrichment (from the two books)
    and the backtest's _candidate_pair (from candle quotes) write on
    CandidatePair.mid_spread. It is read by type, like pair_gap_days: only a
    real int or float (never a bool, which is an int subclass, nor a
    MagicMock's auto-attribute) that is finite and above PRICE_EPSILON
    counts. Anything else reads as None: the pair was never priced off its
    order books or candle quotes, or its midpoints are not in order (the
    later market's at or below the earlier's), so it states no chance of the
    event landing between the deadlines. A time-series pair with None must
    not be sized: config.time_series_profit_prob's zero clamp would read it
    as riskless, so strategy._kelly_p_at returns no forecast for it and
    compute_trade refuses it.

    Args:
        pair (Any): A CandidatePair, or anything standing in for one.

    Returns:
        float | None: The mid spread in dollars, above PRICE_EPSILON; None
            when there is none to use.
    """
    spread = getattr(pair, "mid_spread", None)
    if isinstance(spread, bool) or not isinstance(spread, (int, float)):
        return None
    spread = float(spread)
    return spread if math.isfinite(spread) and spread > PRICE_EPSILON else None


def normalize_title(title: str) -> str:
    """
    Strip all date and time tokens from a market title, returning a normalized string.

    Removes patterns such as month names, ISO dates, quarters, and relative time
    expressions, then collapses whitespace and lowercases the result. Two markets
    that differ only in their deadline will produce the same normalized string,
    enabling exact-match grouping without fuzzy matching.

    This is the TITLE half of the time-series grouping key only. Callers that
    group time-series candidates must go through time_series_group_key(),
    which appends the market's outcome discriminator — a title alone does not
    separate the strikes of one daily family (DR-01).

    Args:
        title (str): Raw market title from the Kalshi API.

    Returns:
        str: Lowercased, whitespace-collapsed title with all date tokens removed.
    """
    result = title
    for pat in _COMPILED:
        result = pat.sub(" ", result)
    return re.sub(r"\s+", " ", result).strip().lower()


def market_title(market: Any) -> str:
    """
    Return the best available display title for a market object.

    Prefers `.title`, falls back to `.subtitle`, then `.ticker` as a last resort.

    Since the 2026-08 API drift, `.subtitle` is sourced from `yes_sub_title`
    (see `_market_from_dict`), so a title-less market now falls back to its
    outcome label (e.g. a candidate name) rather than dropping through to the
    opaque ticker as it did while subtitle was always "".

    Args:
        market (Any): A Kalshi market API object with `.title`, `.subtitle`, and `.ticker` attributes.

    Returns:
        str: The first non-falsy value among title, subtitle, and ticker.
    """
    return market.title or market.subtitle or market.ticker


def pair_key(market: Any) -> str:
    """
    Combined grouping key — event title joined with market title.

    Used by find_time_series_pairs' grouping key (and by market_ladder_keys
    and held_pair_kind) to ensure two markets with the same option label in
    different unrelated events (e.g. "Trump" in "2024 Election" vs. "Trump" in
    "2024 Time Person of the Year") do NOT get grouped as the same question.
    Falls back to the bare market_title when `_event_title` is missing — this
    keeps backwards-compat for test fixtures and any caller that hasn't been
    migrated to attach event titles, but disables cross-event collision
    protection for that market.

    Args:
        market (Any): A Kalshi market object. May have an `_event_title` attribute
            attached by `fetch_open_events_with_markets`.

    Returns:
        str: "<event_title> | <market_title>" when an event title is attached,
            otherwise just the market title.
    """
    event_title = getattr(market, "_event_title", "") or ""
    if not event_title:
        return market_title(market)
    return f"{event_title} | {market_title(market)}"


def event_series(event_ticker: Any) -> str:
    """
    Return the series identity of a Kalshi event ticker — its prefix before the
    first "-", except that every combo (KXMVE*) prefix collapses onto one family.

    Kalshi event tickers are a series prefix followed by the instance stamp, so
    "KXNPBRFI-26SEP160500FUKORI" -> "KXNPBRFI". Two event tickers that share a
    series are two instances of ONE recurring fixture (two ball games, two
    15-minute price windows, two combo tickets), which is what makes identical
    wording, or one event title, across them two different questions rather
    than one question listed twice — see _same_series, same_event_title,
    find_time_series_pairs' one-series check and the notes' one-series
    gotcha (DR-02, DR-54, SW-03).

    Kalshi lists its multi-leg COMBO (parlay) markets under several prefixes,
    all beginning config.MVE_SERIES_FAMILY_PREFIX ("KXMVE"). The literal prefix
    did refuse two combos listed under ONE of them, but split the family into
    four, so a pair spanning TWO combo prefixes was never seen by the
    one-series rule (DR-55). Any prefix in that family therefore answers with
    the family name, collapsing them onto one series:

        "KXMVECROSSCATEGORY-SHARD1-S6471E4699E9"       -> "KXMVE"
        "KXMVESPORTSMULTIGAMEEXTENDED-SHARD1-S93FF..." -> "KXMVE"

    That is deliberately an over-collapse: a combo ticket's wording names its
    legs but never its date, so two identically-worded tickets are two
    different tickets whichever KXMVE* series they were listed under, and
    _same_series() only ever REFUSES pairs — see
    config.MVE_SERIES_FAMILY_PREFIX for the census and the measured
    cross-prefix co-resolution rate behind the family rule, and for why an
    allowlist was rejected.

    It has a second reader outside pairing: historical._is_combo_event, which
    decides which event-title lookups the backtest spends its capped budget on
    (DR-51), so "combo" means the same thing there as it does to the
    one-series rule.

    Args:
        event_ticker (Any): The market's event_ticker. Anything that is not a
            str is read as unknown.

    Returns:
        str: config.MVE_SERIES_FAMILY_PREFIX when the ticker's prefix starts
            with it; otherwise the prefix before the first "-", stripped of
            surrounding whitespace and upper-cased. "" for an empty,
            all-whitespace, hyphen-leading or non-string ticker — every shape
            _same_series then reads as an unknown series and fails closed on. A
            hyphen-less ticker is its own series (returned stripped and
            upper-cased, and collapsed to the family if it is a KXMVE* one).
    """
    if not isinstance(event_ticker, str):
        return ""
    prefix = event_ticker.split("-", 1)[0].strip().upper()
    # One family for every combo series: their literal prefixes differ, but two
    # identically-worded combo tickets are different tickets regardless (DR-55).
    if prefix.startswith(MVE_SERIES_FAMILY_PREFIX):
        return MVE_SERIES_FAMILY_PREFIX
    return prefix


def _identical_wording(mA: Any, mB: Any) -> bool:
    """
    True when two markets carry the same raw (title, subtitle, event title).

    find_time_series_pairs reads it twice (with _same_series across two
    events, and alone for two rungs of one event), and held_pair_kind reads
    it to give two identically worded held markets no kind.

    Compares the RAW strings, not the date-stripped ones: the point of the test
    is that the deadline does not appear anywhere in the wording, so two
    contracts worded identically cannot be "the same question at two
    deadlines". Unreadable evidence reads as NOT identical rather than as a
    rejection: two values that are not equal are two different wordings (a
    MagicMock's auto-attributes are distinct objects), and every one of the
    three attributes is read through getattr with a "" default — the same
    fail-soft read find_time_series_pairs already uses for .subtitle when it
    builds the grouping key — so a partial stub leaves the pair for the
    ordinary filters instead of raising out of the finder.

    Args:
        mA (Any): First market object (.title, .subtitle, optional ._event_title).
        mB (Any): Second market object, same shape.

    Returns:
        bool: True only when all three strings match exactly.
    """
    return (
        (getattr(mA, "title", "") or "", getattr(mA, "subtitle", "") or "",
         getattr(mA, "_event_title", "") or "")
        == (getattr(mB, "title", "") or "", getattr(mB, "subtitle", "") or "",
            getattr(mB, "_event_title", "") or "")
    )


def _same_series(mA: Any, mB: Any) -> bool:
    """
    True when two markets' event tickers resolve to the same series, or either
    series is unknown.

    The series is event_series()'s verdict, not a literal prefix match: every
    combo (KXMVE*) prefix collapses onto one family, so two combo tickets share
    a series while sharing no literal prefix (DR-55).

    find_time_series_pairs reads it for two markets on two different events
    in two places, refusing the pair as two instances of one recurring
    fixture each time: with _identical_wording before its cumulative-deadline
    wording check (identical wording, DR-02, DR-54), and with
    _same_event_title after that check (event titles that match once dates
    are stripped, SW-03).

    Fails CLOSED: a pair whose fixture identity cannot be read (an empty or
    non-string event_ticker on either side) reads as the same series and is
    therefore refused, since nothing then shows the two events are different
    fixtures.

    Args:
        mA (Any): First market object with an .event_ticker attribute.
        mB (Any): Second market object, same shape.

    Returns:
        bool: True when both markets resolve to the same series, or when either
            is unreadable.
    """
    sa, sb = event_series(mA.event_ticker), event_series(mB.event_ticker)
    return not sa or not sb or sa == sb


def same_event_title(event_title_a: Any, event_title_b: Any) -> bool:
    """
    True when two event titles match once their dates and years are stripped.

    The second test of the one-series rule, and its one definition: the live
    finder reads it through _same_event_title (a market's `_event_title`) and
    the backtest's _extract_pairs through backtester._same_event_title_dicts
    (a cached record's "event_title"), so the two paths compare titles the
    same way (SW-03). Two events of one series that share an
    event title are two instances of one recurring fixture: "What will Trump
    say this week?" is listed once a week, and each week's market has its
    own one-week window. The earlier market is then not inside the later
    one, even when the market titles differ by their date ("... before Oct 5,
    2026?" and "... before Oct 12, 2026?"), so the time-series bet (YES on
    the earlier deadline, NO on the later) has no premise.

    The titles are compared after normalize_title, so "US defaults before
    2027?" and "US defaults before 2028?" match. Anything that is not a
    string reads as "", and two empty titles match: nothing then shows the
    two events are different questions, so the pair is refused (fails
    closed, like _same_series). The answer depends only on the two titles.

    Inside one time-series group the answer is True for every pair but one
    rare shape: the group key is normalize_title("<event title> | <title>"),
    and no date pattern spans the " | ", so two markets of one group have
    the same event title once dates are stripped, and every cross-event pair
    of one series in a group is refused. The exception is a title that
    itself contains " | ", which lets text move between the event title and
    the market title.

    Args:
        event_title_a (Any): The first market's event title.
        event_title_b (Any): The second market's event title.

    Returns:
        bool: True when the two titles match after normalize_title, including
            when both are empty or not strings; False otherwise.
    """
    a = event_title_a if isinstance(event_title_a, str) else ""
    b = event_title_b if isinstance(event_title_b, str) else ""
    # Equal raw titles always normalize equal, so skip the date-stripping
    if a == b:
        return True
    return normalize_title(a) == normalize_title(b)


def _same_event_title(mA: Any, mB: Any) -> bool:
    """
    True when two markets' event titles match once their dates are stripped.

    The live finder's field read for same_event_title.
    find_time_series_pairs asks it of two markets on two different events of
    one series (_same_series) once their wording has passed the
    cumulative-deadline check, and refuses the pair when it answers True:
    two instances of one recurring fixture, each with its own window
    (SW-03).

    Reads `_event_title` through getattr with a "" default, the same
    fail-soft read _identical_wording uses, so a market with no event title
    attached reads as "", and two such markets match (fails closed).

    Args:
        mA (Any): First market object (optional ._event_title).
        mB (Any): Second market object, same shape.

    Returns:
        bool: same_event_title of the two markets' event titles.
    """
    return same_event_title(
        getattr(mA, "_event_title", "") or "",
        getattr(mB, "_event_title", "") or "",
    )


def closes_apart(close_a: Any, close_b: Any) -> bool:
    """
    True when two close times are more than HELD_PAIR_CLOSE_GAP_SECONDS
    apart, or when they cannot be compared.

    The one definition of the held-pair check's close-time test.
    held_pair_kind reads it, through _closes_apart, for two held markets on
    two events when either one's stated deadline cannot be read: closing
    within the bound (one hour), they could be a same-title pair (one
    question listed by two different series, whose two markets close at one
    moment) whose wording Kalshi respelled on one market, so they are not
    read as a time-series pair, and such a pair is never trimmed as one. The
    bound is scanner's own binding of config.HELD_PAIR_CLOSE_GAP_SECONDS,
    read each time this is called.

    Anything that is not a datetime, and a naive/aware mix (whose subtraction
    would raise), reads as "apart": the two cannot be shown to close
    together. held_pair_kind then needs two comparable closes anyway, so a
    close it cannot compare gives no kind.

    Args:
        close_a (Any): The first market's close time; a datetime to be
            comparable.
        close_b (Any): The second market's close time, same shape.

    Returns:
        bool: True when the two closes are more than
            HELD_PAIR_CLOSE_GAP_SECONDS apart (strictly: a gap of exactly the
            bound is NOT apart), or when either is not a datetime, or when one
            is naive and the other aware. False only for two comparable closes
            within the bound.
    """
    if not isinstance(close_a, datetime) or not isinstance(close_b, datetime):
        return True
    # A naive and an aware datetime cannot be subtracted (TypeError); an
    # unreadable gap is not a demonstrated same-moment resolution.
    if (close_a.utcoffset() is None) != (close_b.utcoffset() is None):
        return True
    return abs((close_a - close_b).total_seconds()) > HELD_PAIR_CLOSE_GAP_SECONDS


def _closes_apart(mA: Any, mB: Any) -> bool:
    """
    held_pair_kind's reader of closes_apart over each market's .close_time.

    The attribute is read by TYPE, not presence — closes_apart tests
    isinstance(datetime) — so a MagicMock's auto-attribute, which is not a
    datetime, reads as apart rather than comparing two mocks, and a missing
    attribute reads as None (apart too).

    Args:
        mA (Any): First market object with a .close_time attribute.
        mB (Any): Second market object, same shape.

    Returns:
        bool: closes_apart(mA.close_time, mB.close_time), with a missing
            attribute read as None (and therefore apart).
    """
    return closes_apart(getattr(mA, "close_time", None), getattr(mB, "close_time", None))


# An event's fee override that is not known: the market was not built from an
# event this code read (a market looked up outside the run's list, a test
# double), or the override in the payload could not be read. Charged as the
# full fee, never as the series' multiplier (listed_fee_multiplier).
EVENT_FEE_OVERRIDE_UNKNOWN = "unknown"

# The event fee_type_override values the multiplier model is written for: the
# three taker-quadratic types Kalshi lists for series
_QUADRATIC_FEE_TYPES = frozenset({"quadratic", "quadratic_with_maker_fees",
                                  "quadratic_with_combo_maker_fees"})


def _valid_multiplier(raw: Any) -> float | None:
    """
    A fee multiplier as Kalshi gives one: a real, finite number from 0 to 1, else None.

    The validation historical._parse_fee_multiplier applies to a series' multiplier,
    written here so the event override, which live ingest reads, is checked alike.

    Args:
        raw (Any): The value.

    Returns:
        float | None: The multiplier, or None when it is not one.
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    try:
        value = float(raw)
    except OverflowError:  # a JSON integer of hundreds of digits
        return None
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        return None
    return value


def event_fee_override(event: Any) -> float | None | str:
    """
    The fee multiplier an event sets over its series' own, if any.

    An event can carry fee_multiplier_override (and fee_type_override). None
    means the event was read and sets no override, so its markets are charged
    at their series' multiplier. A multiplier override that is a real, finite
    number from 0 to 1 is returned. Anything that cannot be read — an event
    that is not an object, an override that is not such a number, or a
    fee_type_override that is not one of the quadratic taker types — reads as
    EVENT_FEE_OVERRIDE_UNKNOWN, which listed_fee_multiplier charges as the
    full fee. fetch_open_events_with_markets attaches it
    to each market as _event_fee_override; historical.load_event_fee_overrides
    reads the backtest's with it.

    Args:
        event (Any): One event object from an /events reply.

    Returns:
        float | None | str: The override, None for none, or
            EVENT_FEE_OVERRIDE_UNKNOWN.
    """
    if not isinstance(event, dict):
        return EVENT_FEE_OVERRIDE_UNKNOWN
    fee_type = event.get("fee_type_override")
    if fee_type is not None and (not isinstance(fee_type, str)
                                 or fee_type not in _QUADRATIC_FEE_TYPES):
        return EVENT_FEE_OVERRIDE_UNKNOWN
    raw = event.get("fee_multiplier_override")
    if raw is None:
        return None
    value = _valid_multiplier(raw)
    return EVENT_FEE_OVERRIDE_UNKNOWN if value is None else value


def listed_fee_multiplier(series_listed: Any, event_override: Any) -> float:
    """
    The fee multiplier a market is listed at: its event's override, else its series'.

    The one rule both paths file a market's multiplier by (main._attach_fee_multipliers
    live, backtester._prepare_candidates in the backtest, seller for a paid-out
    partner). An override that is not known (EVENT_FEE_OVERRIDE_UNKNOWN, or
    anything that is neither None nor a valid multiplier) gives 1.0, the full
    fee, never the series' multiplier, so a full-fee event of a reduced series
    is never charged the reduced fee. config.confirmed_fee_multiplier then charges the
    result only when it is confirmed.

    Args:
        series_listed (Any): The series' multiplier (1.0 when unknown).
        event_override (Any): event_fee_override's answer for the event.

    Returns:
        float: The listed multiplier, from 0 to 1.
    """
    if event_override is None:
        value = _valid_multiplier(series_listed)
    else:
        value = _valid_multiplier(event_override)
    return 1.0 if value is None else value


def market_event_fee_override(market: Any) -> float | None | str:
    """
    A market's event fee override, read by type (EVENT_FEE_OVERRIDE_UNKNOWN when it has none).

    Args:
        market (Any): A market (ApiMarket, or anything exposing _event_fee_override).

    Returns:
        float | None | str: What the market carries, or EVENT_FEE_OVERRIDE_UNKNOWN.
    """
    return getattr(market, "_event_fee_override", EVENT_FEE_OVERRIDE_UNKNOWN)


def _field_phrasing(text: Any) -> str | None:
    """
    Classify ONE wording field, or None when it names no deadline shape at all.

    Within a single field a SNAPSHOT marker beats a cumulative one, because the
    snapshot markers name what the contract RESOLVES on while a stray "by" may
    only be describing the route to it. Across fields the precedence is
    different and deliberately so — see deadline_phrasing.

    Args:
        text (Any): One of a market's wording fields (event title, market
            title, or outcome label). Anything that is not a non-empty str
            reads as absent rather than raising — the same fail-safe-by-type
            rule strategy._depth_levels follows, and the case is real:
            historical._market_to_dict stores subtitle as
            `m.get("subtitle") or m.get("yes_sub_title")`, which is None when
            both are absent.

    Returns:
        str | None: DEADLINE_SNAPSHOT or DEADLINE_CUMULATIVE when the field
            carries a marker; None when it carries none, so the caller can fall
            through to a less specific field.
    """
    if not isinstance(text, str) or not text:
        return None
    # Snapshot first: a field naming a measurement instant is a snapshot
    # question regardless of what else it says. Each table is tested with ONE
    # search of its precompiled alternation, which matches exactly when some
    # entry of that table does (DR-70; see _ANY_SNAPSHOT).
    if _ANY_SNAPSHOT.search(text):
        return DEADLINE_SNAPSHOT
    if _ANY_CUMULATIVE.search(text):
        return DEADLINE_CUMULATIVE
    return None


def deadline_phrasing(event_title: Any, title: Any, subtitle: Any) -> str:
    """
    Classify a market's wording as a cumulative deadline, a snapshot, or unknown.

    The single definition of "is this a 'by <date>' market?", shared by the live
    finder and the backtester's mirror (pinned by AST in tests/test_strategy.py)
    so the two paths can never disagree about which pairs are eligible.

    The three fields are scanned SEPARATELY and combined by MOST-SPECIFIC FIELD
    WINS: subtitle, then title, then event title; the first field to yield a
    verdict decides. They are never concatenated — joining them can manufacture
    a match across a field boundary (a title ending "...on" beside a subtitle
    beginning "June 30") and destroys the explanation of where a verdict came
    from.

    The subtitle leads because it is the SUB-CONTRACT — the thing that actually
    resolves — so its own wording is the most authoritative statement of what
    this contract settles on, and it must be able to override a parent event
    title. That is what keeps an MVE market whose sub-contract is a
    "by <date>" label eligible even when its parent event is titled in the
    snapshot style. It does not weaken the snapshot refusals this exists for:
    in the KXBTCD/KXSOLD daily families the subtitle is a bare strike
    ("$82,750 or above") carrying no marker, so the verdict falls straight
    through to the title, which is where "price ON Sep 15, 2026" lives.

    Returns DEADLINE_UNKNOWN when no field names a deadline shape — the
    deadline may still live in the event ticker or the close time, but nothing
    the pair-finders read can prove it, and cumulative_deadline_pair fails
    closed on that.

    Args:
        event_title (Any): The market's parent event title. Non-str reads as absent.
        title (Any): The market's own question text. Non-str reads as absent.
        subtitle (Any): The market's outcome label / sub-contract, ingested from
            `subtitle` with a fallback to `yes_sub_title`. Non-str reads as absent.

    Returns:
        str: DEADLINE_CUMULATIVE, DEADLINE_SNAPSHOT, or DEADLINE_UNKNOWN.
    """
    # The field walk lives in _deciding_field, the one definition shared with
    # deadline_profile, so the verdict and the spans can never be read off
    # different fields (DR-69).
    return _deciding_field(event_title, title, subtitle)[0]


def _deciding_field(event_title: Any, title: Any, subtitle: Any) -> tuple:
    """
    The verdict and the one field that produced it: the classifier's single definition.

    Most specific field first (subtitle, then title, then event title); the
    first field carrying a marker decides. deadline_phrasing returns the
    verdict. deadline_profile also takes the deadline spans from the SAME
    field, so a field that did not decide the verdict cannot lend a leg a span
    (DR-69). Before this change, a spanless subtitle marker could decide
    "cumulative" while the event titles' different "by <date>" phrases made the
    two legs look like two deadlines.

    A field identical to the one scanned just before it is skipped (DR-70):
    the walk only reaches a field when every earlier one carried no marker,
    so re-scanning the same string could only return that same None. Combo
    titles repeat their subtitle verbatim — every one of the 163,898 combo
    records among the first 200,000 of the 2026-09-08 day slice — which is
    why the skip alone measured 45.7 -> 23.9 us/record there (2026-09-22),
    and 12.3 together with _ANY_SNAPSHOT's one-search table test.

    Args:
        event_title (Any): Parent event title; a non-str reads as absent.
        title (Any): The market's question text; a non-str reads as absent.
        subtitle (Any): The outcome label / sub-contract; a non-str reads as absent.

    Returns:
        tuple[str, str | None]: (verdict, deciding field text), or
            (DEADLINE_UNKNOWN, None) when no field names a deadline shape.
    """
    # The duplicate-field skip compares only str against str, so a non-str
    # field still reads as absent and never raises: its __eq__ is never
    # called, neither directly nor reflected from a str comparison, because a
    # non-str field is never kept as `previous` either.
    previous = None
    for text in (subtitle, title, event_title):
        if isinstance(text, str) and text == previous:
            continue
        previous = text if isinstance(text, str) else None
        verdict = _field_phrasing(text)
        if verdict is not None:
            return verdict, text
    return DEADLINE_UNKNOWN, None


def _deadline_spans(text: Any) -> tuple:
    """
    The distinct deadline phrases ONE wording field spells out, normalized.

    Read from _COMPILED_CUMULATIVE[0], the only pattern whose match names a
    comparable point in time. Called on the deciding field only (see
    _deciding_field and DR-69). cumulative_deadline_pair compares these as
    normalized STRINGS: one deadline spelled two ways reads as two deadlines,
    and a truncated span can read two deadlines as one.

    Args:
        text (Any): The deciding field's text, or None. A non-str yields ().

    Returns:
        tuple[str, ...]: Sorted, de-duplicated, lower-cased,
            whitespace-collapsed deadline phrases; () when there are none.
    """
    if not isinstance(text, str) or not text:
        return ()
    return tuple(sorted({
        re.sub(r"\s+", " ", match.group(0)).strip().lower()
        for match in _COMPILED_CUMULATIVE[0].finditer(text)
    }))


def deadline_profile(event_title: Any, title: Any, subtitle: Any) -> tuple:
    """
    A market's phrasing verdict and its deadline spans, computed in one call.

    The memoizable unit: both time-series finders (find_time_series_pairs
    and backtester._extract_pairs) classify each market ONCE into one of
    these and then compare the cheap results pairwise. That is a hard
    requirement rather than a tidy-up — the backtester's pair sweep runs on the
    order of a million comparisons for a single large group, where re-running
    the regex tables per pair makes about 60x more classifier calls than per
    market (2 legs x ~31 in-window neighbours per member on
    TestExtractPairsPerformanceSmoke's 50,000-member group).

    Both paths call this with their own three strings (the live scanner off
    ApiMarket attributes, the backtester off cached dict keys), so the FIELD
    EXTRACTION differs between them but the classification does not.

    The spans come from the SAME field that decided the verdict, never from
    the other two (DR-69): a less specific field that restates, or
    contradicts, the deadline can neither lend a spanless deciding field a
    date nor make two differing deciding fields look alike.

    Args:
        event_title (Any): The market's parent event title.
        title (Any): The market's own question text.
        subtitle (Any): The market's outcome label / sub-contract.

    Returns:
        tuple[str, tuple[str, ...]]: (verdict, deadline spans of the deciding
            field). The spans are () when the verdict is unknown, and also when
            the deciding field established the KIND of question without naming
            a comparable date ("within 30 days", "at any time"), even if a less
            specific field names one — see deadline_phrasing, _deciding_field
            and _deadline_spans.
    """
    verdict, text = _deciding_field(event_title, title, subtitle)
    return verdict, _deadline_spans(text)


def _market_deadline_profile(market: Any) -> tuple:
    """
    deadline_profile() for a live market object, read fail-soft by attribute.

    Args:
        market (Any): An ApiMarket (or any stand-in) exposing .title, .subtitle
            and optionally ._event_title. Every attribute is read through
            getattr with a "" default, the same partial-stub tolerance
            _identical_wording applies.

    Returns:
        tuple[str, tuple[str, ...]]: The market's (verdict, deadline spans).
    """
    return deadline_profile(
        getattr(market, "_event_title", "") or "",
        getattr(market, "title", "") or "",
        getattr(market, "subtitle", "") or "",
    )


# deadline_pair_refusal()'s three refusal reasons, named by the DECIDING
# FIELD'S shape (DR-69) rather than by the pair's whole wording — each
# constant's own docstring below says exactly what it means and, for
# REFUSED_SAME_DEADLINE, the one caveat on reading it. Bare module-level
# strings, the same internal-vocabulary idiom as DEADLINE_CUMULATIVE /
# DEADLINE_SNAPSHOT / DEADLINE_UNKNOWN above — callers import the constants
# and deadline_pair_refusal rather than compare against string literals
# (DR-72).
REFUSED_SNAPSHOT = "snapshot"
"""Either leg's deciding field verdict is DEADLINE_SNAPSHOT: a snapshot
wording ("price ON <date>", "top 10 in October", "after <date>") does not
nest, so the pair has no cumulative-deadline premise regardless of what the
other leg's field says."""

REFUSED_NO_STATED_DEADLINE = "no_stated_deadline"
"""Either leg is not DEADLINE_CUMULATIVE at all (DEADLINE_UNKNOWN — no field
named a deadline shape), OR its deciding field named the KIND of question
without a comparable date ("within 30 days", "at any time" — its
deadline_profile() spans are then empty). Both read as "nothing here to
compare a deadline against"."""

REFUSED_SAME_DEADLINE = "same_deadline"
"""Both legs are cumulative and both name a comparable deadline, but the two
DECIDING fields' span sets are equal: one deadline stated twice, not two
different ones — a same-title shape, not a two-deadline family. Caveat: the
spans compared are normalized strings (_deadline_spans), so a deadline phrase
that TRUNCATES the same way on both legs can read as equal even when the raw
wording differs; this reason cannot distinguish "truly one deadline" from
"two deadlines the parser happened to truncate alike"."""


def deadline_pair_refusal(profile_a: tuple, profile_b: tuple) -> str | None:
    """
    Why a candidate is not a two-cumulative-deadline pair, or None when it is.

    The single definition of time-series eligibility (DR-72): cumulative_
    deadline_pair() is built on this function
    (`deadline_pair_refusal(...) is None`), so the boolean verdict and the
    refusal REASON can never disagree — there is exactly one place a future
    change to the rule has to happen. Precedence is order-independent and
    total, so exactly one of four outcomes always applies:

      1. REFUSED_SNAPSHOT — either leg's DECIDING field verdict is
         DEADLINE_SNAPSHOT. Checked first: a snapshot verdict disproves the
         nesting premise outright regardless of the other leg's field or
         whether either names a comparable date.
      2. REFUSED_NO_STATED_DEADLINE — otherwise, either leg is not
         DEADLINE_CUMULATIVE, or its deciding field's deadline spans are
         empty (DR-69: the spans come from the deciding field alone, never a
         less specific field that happens to name a date).
      3. REFUSED_SAME_DEADLINE — otherwise, both legs are cumulative with
         comparable spans, but the two span sets are equal.
      4. None — both legs are cumulative, both name a comparable deadline,
         and the two span sets differ: a genuine two-cumulative-deadline pair.

    Args:
        profile_a (tuple): First leg's (verdict, spans) from deadline_profile().
        profile_b (tuple): Second leg's, same shape.

    Returns:
        str | None: One of REFUSED_SNAPSHOT, REFUSED_NO_STATED_DEADLINE,
            REFUSED_SAME_DEADLINE, or None when the pair is eligible.
    """
    verdict_a, spans_a = profile_a
    verdict_b, spans_b = profile_b
    if verdict_a == DEADLINE_SNAPSHOT or verdict_b == DEADLINE_SNAPSHOT:
        return REFUSED_SNAPSHOT
    if (
        verdict_a != DEADLINE_CUMULATIVE
        or verdict_b != DEADLINE_CUMULATIVE
        or not spans_a
        or not spans_b
    ):
        return REFUSED_NO_STATED_DEADLINE
    if spans_a == spans_b:
        return REFUSED_SAME_DEADLINE
    return None


def cumulative_deadline_pair(profile_a: tuple, profile_b: tuple) -> bool:
    """
    True when two markets are one question asked at two different CUMULATIVE deadlines.

    The eligibility rule for a time-series pair, applied by BOTH time-series
    finders (find_time_series_pairs and backtester._extract_pairs) on
    precomputed deadline_profile() results. Defined through
    deadline_pair_refusal() (DR-72): True exactly when that function returns
    None, so the two can never disagree about which pairs are eligible. In
    plain terms this requires, in order:

      1. Both legs classify DEADLINE_CUMULATIVE. Fails CLOSED — a leg whose
         wording is a snapshot ("price on <date>", "top 10 in October",
         "after <date>") or names no deadline at all is refused, because the
         YES-on-earlier / NO-on-later trade has no premise without the nesting
         that a cumulative deadline provides. Same direction as _same_series:
         pricing on a premise requires proving it, not merely failing to
         disprove it.
      2. Both legs name at least one comparable deadline span, and the two sets
         DIFFER. The spans are those of each leg's DECIDING field only — the
         field that produced its verdict (DR-69). Identical spans mean one
         deadline stated twice — two listings of the same question, which is a
         same-title shape, not a two-deadline family. Empty spans mean the
         deciding field established the KIND of question ("within 30 days",
         "at any time") without naming a date, even if a less specific field
         names one (DR-69), so the two deadlines cannot be shown to differ and
         the pair is refused. Spans are compared as normalized STRINGS
         (_deadline_spans), not as parsed calendar dates: one deadline spelled
         two ways reads as two deadlines ("Oct 1, 2026" vs "October 1, 2026"),
         and two deadlines truncated to one span read as one — fixed for a
         weekday plus month-name date by DR-68 ("by Friday, Sep 19, 2026" no
         longer truncates to "by friday"), other truncations remain (DR-67,
         "Known residuals" in docs/claude/known-gotchas/time-series-pairing.md).

    Args:
        profile_a (tuple): First leg's (verdict, spans) from deadline_profile().
        profile_b (tuple): Second leg's, same shape.

    Returns:
        bool: True only when both legs are cumulative and the deadlines their
            deciding fields state differ. Order-independent.
    """
    return deadline_pair_refusal(profile_a, profile_b) is None


# ---------------------------------------------------------------------------
# DR-73a: reading a rung's deadline as a CALENDAR DATE.
#
# These tables are NOT the phrasing tables above and must never be merged into
# them, for the same reason _DATE_PATTERNS and the phrasing tables stay apart:
# _CUMULATIVE_DEADLINE_PATTERNS answers "is this a 'by <date>' market?" and
# hands _deadline_spans a normalized PHRASE, which cumulative_deadline_pair
# then compares as an opaque string; the tables here answer the different
# question "which calendar day is the last one that phrase includes?", which
# is what orders two rungs of ONE event's cumulative deadline ladder and
# measures the gap between them (DR-73). Everything below consumes a span
# string that _COMPILED_CUMULATIVE[0] already produced, so this reader can
# never widen what counts as a cumulative deadline — it can only refuse a
# phrase the phrasing table already accepted.
#
# The prepositions split three ways, and the split is the whole point: the
# same named day is the LAST INCLUDED day under "by" and the day AFTER it
# under "before", so a ladder mixing the two is mis-ordered by a day if this
# distinction is dropped. Measured on the 2026-09-22 live snapshot: 1 of the
# 492 events holding >= 2 dated cumulative rungs mixes them (SCOTREF-27; see
# same_event_ladder).

# The named day is the last one INCLUDED ("by Sep 23, 2026" includes Sep 23).
_STATED_INCLUSIVE = frozenset({"by", "no later than", "on or before"})
# The named day is EXCLUDED ("before Sep 23, 2026" ends on Sep 22).
_STATED_EXCLUSIVE = frozenset({"before", "prior to"})
# Inclusive like "by", but a BARE YEAR behind it is refused: DR-67's "Known
# residuals" (docs/claude/known-gotchas/time-series-pairing.md) record
# "2018-19 through 2025-26" reading as the span
# "through 2025", a season range rather than a deadline. Turning that span
# into 2025-12-31 would promote a recorded false-cumulative residual into a
# usable calendar date. Exactly two live markets carry the shape and neither
# is a deadline: KXNBANEWCHAMPION-27-Y spans "through 2025" off a title
# reading "(2018-19 through 2025-26)", which IS that residual; the other,
# KXNCAAWBCONFSTREAK-30BIGEASTCONN-Y, spans "through 2030" off a SUBTITLE
# reading "UConn to win the Big East Tournament through 2030" — a conjunction
# over every season up to that year, anti-monotone in the date and so not a
# deadline either. (Its TITLE's "through the 2029-30 season" spans "through
# the 2029" and is refused by the article guard instead, which is why the
# subtitle is the field to look at.) A DATED "through" stays accepted and is a real
# fiscal-year shape: 14 live rungs span "through june 30, 2027"
# (KXNYCSTAT-HOME27, KXNYCAFFORDABLE-27JUN30), 6 "through april 30, 2027".
_STATED_THROUGH = frozenset({"through"})
# Refused outright: whether the named day is included is simply not stated,
# and the two readings differ by exactly the day that orders a ladder. Neither
# preposition spans any market on the 2026-09-22 live snapshot.
_STATED_AMBIGUOUS = frozenset({"until", "up to"})

# Splits a span into (preposition, article, "end of", date token). The three
# optional pieces are captured rather than skipped because two of them decide
# a refusal: an article with no "end of" means the span TRUNCATED a longer
# phrase ("Before the 2027-28 season" -> "before the 2027", 115 live markets),
# and "end of" is only meaningful behind an inclusive preposition.
_STATED_SPAN = re.compile(
    r"^(before|prior to|by|no later than|on or before|through|until|up to)\s+"
    r"(the\s+)?(end\s+of\s+(?:the\s+)?)?(.+)$"
)

# A weekday in front of the date is noise for this reader — _DEADLINE_DATE_TOKEN
# keeps it so that "by Friday, Sep 19, 2026" spans the whole date instead of
# truncating to "by friday" (DR-68), and the date behind it is what names the
# day.
_STATED_WEEKDAY_PREFIX = re.compile(rf"^{_DEADLINE_WEEKDAY}\b\.?,?\s*", re.IGNORECASE)

# The accepted tokens. Every one states an explicit YEAR, which is the rule
# that makes this reader safe without an anchor date: a year-less deadline
# ("before Nov 4") cannot be placed, and guessing mis-orders a ladder that
# crosses New Year — KXAPCALLSENATE-26AUG20 lists "Before Nov 4" (2026)
# beside a sibling's "Before Jan 5" (2027). Year-less spans therefore read as
# None and the pair fails closed: 69 of the 4,161 live ladder candidate rungs
# on the 2026-09-22 snapshot (42 naming a month and day, 27 a bare month), of
# which 3,951 read to a date in all.
_STATED_MONTH_DAY_YEAR = re.compile(
    rf"^({_DEADLINE_MONTH})\b\.?\s+(\d{{1,2}})(?!\d)\s*,?\s*(\d{{4}})$", re.IGNORECASE
)
_STATED_MONTH_YEAR = re.compile(
    rf"^({_DEADLINE_MONTH})\b\.?\s*,?\s*(\d{{4}})$", re.IGNORECASE
)
# 2020-2099, the same bound _DEADLINE_DATE_TOKEN's bare-year alternative uses.
_STATED_BARE_YEAR = re.compile(r"^(20[2-9]\d)$")
_STATED_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")

# Month spelling -> month number, covering exactly the spellings
# _DEADLINE_MONTH matches (full names, three-letter abbreviations, and the
# four-letter "Sept"). Spelled out rather than read off calendar.month_name /
# calendar.month_abbr: those are _localized_month objects backed by
# strftime("%B"/"%b") and therefore LC_TIME-dependent, and this table is built
# once at import — so one locale.setlocale() anywhere in the process (debugpy's
# launcher calls it, so running under a debugger on a localized host is enough)
# would replace every English key and silently blind _span_deadline to every
# month-named deadline while bare years kept reading. It fails CLOSED (an
# unknown spelling returns None), but invisibly, which is the DR-66 shape the
# rest of DR-73 is careful about. TestStatedDeadline pins this table against
# _DEADLINE_MONTH so the two still cannot drift apart by a typo.
_STATED_MONTH_NUMBERS = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sept": 9, "sep": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}


def _last_included_day(start: date, end: date, inclusive: bool) -> date:
    """
    Collapse a stated deadline's period into the last calendar day it includes.

    The one place the inclusive/exclusive distinction is applied, so every
    token granularity (a named day, a named month, a named year) expresses it
    the same way: the caller says which period the wording NAMES, and this
    returns the last day the deadline covers.

    Args:
        start (date): First day of the named period — the named day itself for
            a day-granularity token, the 1st for a month, January 1st for a year.
        end (date): Last day of the named period — the same day, the month's
            last day, or December 31st.
        inclusive (bool): True for "by"/"no later than"/"on or before"/
            "through" (the named period is covered), False for
            "before"/"prior to" (the deadline stops the day before it starts).

    Returns:
        date: The last calendar day the deadline includes.

    Raises:
        OverflowError: When an exclusive deadline names date.min, so the day
            before it is not representable. Callers catch it and refuse.
    """
    return end if inclusive else start - timedelta(days=1)


def _span_deadline(span: Any) -> date | None:
    """
    Turn ONE deadline span into the last calendar day it includes, or None.

    Consumes a span as _deadline_spans produces it (a match of
    _COMPILED_CUMULATIVE[0], lower-cased and whitespace-collapsed). The
    case/whitespace normalization is repeated here so a hand-written span
    still reads, NOT so raw wording can be passed: _STATED_SPAN is anchored at
    both ends, so the string must BEGIN with the preposition and END with the
    date token. "Will X happen by Dec 31, 2026?" reads as None, and so does
    "by Dec 31, 2026?" on its one character of trailing punctuation. Callers
    hand it spans from _deadline_spans(), never a raw field.

    Refuses — returning None — in seven measured cases, each of which fails
    CLOSED into "this rung has no readable deadline":

      1. A YEAR-LESS token ("before Nov 4"). Nothing in the wording anchors
         the year and guessing mis-orders a ladder crossing New Year; see
         _STATED_MONTH_DAY_YEAR's comment.
      2. An article with no "end of" ("before the 2027"). That span is what a
         season range truncates to ("Before the 2027-28 season"), not a
         deadline. The guard is `article and not end_of` precisely so
         "by the end of 2027" — an unambiguous 2027-12-31 — still reads.
      3. An article IMMEDIATELY IN FRONT OF A BARE YEAR, which _STATED_SPAN
         captures inside the "end of" group rather than in `article`
         ("by the end of the 2030", one live market, KXCANADACUP-30's "by the
         end of the 2030 season"). That is the same season-range truncation
         as (2), reached past its guard because "end of" disarms it; the
         discriminator is the "the" adjacent to the year, so
         "by the end of 2027" still reads and "by end of the 2030" does not.
      4. "until" / "up to", whose inclusivity is not stated.
      5. A bare year behind "through" (see _STATED_THROUGH).
      6. A bare ISO date behind an EXCLUSIVE preposition (see below).
      7. An impossible calendar date ("Feb 30"), "end of" at day granularity,
         or a NUMERIC calendar date ("by 12/31/2026" —
         _DEADLINE_DATE_TOKEN's m/d alternative spans one, so the phrase
         reaches this reader, but no accepted token is numeric-m/d and the
         shape occurs zero times in either candidate population, so refusing
         keeps the reader to the month-name/ISO forms that were measured).

    Why an ISO date is accepted only behind an INCLUSIVE preposition:
    _COMPILED_CUMULATIVE[0] cuts a bare ISO date out of a full timestamp, so
    "before 2026-04-01T14:00:00.000Z" spans "before 2026-04-01" — whose last
    INCLUDED day is the named one (the market is open through 14:00 on it),
    not the day before. The shape is real and it is exactly what DR-73
    targets: KXDIAZOUT-MDC lists FIVE such rungs under one event ticker in
    backtest_cache/archive_days (titles "before 2026-02-01" … "before
    2026-06-01", each closing at 14:00–15:00 UTC on the named day), where a
    blank cached subtitle makes the truncated ISO the DECIDING span, and six
    actively priced markets across KXDIAZOUT-MDC and KXLAIOUT-LCHI carry the
    same wording live (there in a NON-deciding field, which stated_deadline's
    cross-check still reads). Dating those one day early is the one FAIL-OPEN
    direction in this reader — an ISO rung beside a sibling worded "by Apr 1,
    2026" would read as a 1-day ladder instead of the SAME_DAY refusal it is —
    so the exclusive side is refused rather than guessed. An inclusive ISO is
    right under both readings (a timestamp's day and a bare date's day are the
    same day) and stays accepted. No genuine, non-truncated exclusive ISO span
    occurs in either candidate population, so nothing measured is lost.

    Args:
        span (Any): One deadline phrase. A non-str reads as absent rather than
            raising — the same fail-safe-by-type rule strategy._depth_levels
            follows.

    Returns:
        date | None: The last calendar day the deadline includes, or None when
            the span states no placeable day.
    """
    if not isinstance(span, str) or not span:
        return None
    text = re.sub(r"\s+", " ", span).strip().lower()
    match = _STATED_SPAN.match(text)
    if match is None:
        return None
    preposition, article, end_of, token = match.groups()
    if preposition in _STATED_INCLUSIVE or preposition in _STATED_THROUGH:
        inclusive = True
    elif preposition in _STATED_EXCLUSIVE:
        inclusive = False
    else:
        # _STATED_AMBIGUOUS, or a preposition added to _STATED_SPAN without a
        # table entry: fail closed rather than pick a reading.
        return None
    if article and not end_of:
        return None
    if end_of and not inclusive:
        # "before the end of 2027" names the day before an unstated last day.
        return None
    token = _STATED_WEEKDAY_PREFIX.sub("", token, count=1).strip()
    if not token:
        return None

    # Every raise inside this block is a date-construction failure — an
    # impossible calendar day, or a year at the very edge of date's range
    # whose exclusive predecessor is not representable. Both mean the span
    # states no placeable day.
    try:
        month_day_year = _STATED_MONTH_DAY_YEAR.match(token)
        if month_day_year is not None:
            if end_of:
                return None  # "end of" is month/year granularity only.
            month = _STATED_MONTH_NUMBERS.get(month_day_year.group(1))
            if month is None:
                return None
            named = date(
                int(month_day_year.group(3)), month, int(month_day_year.group(2))
            )
            return _last_included_day(named, named, inclusive)

        month_year = _STATED_MONTH_YEAR.match(token)
        if month_year is not None:
            month = _STATED_MONTH_NUMBERS.get(month_year.group(1))
            if month is None:
                return None
            year = int(month_year.group(2))
            first = date(year, month, 1)
            return _last_included_day(
                first, date(year, month, calendar.monthrange(year, month)[1]), inclusive
            )

        bare_year = _STATED_BARE_YEAR.match(token)
        if bare_year is not None:
            if preposition in _STATED_THROUGH:
                return None
            if end_of is not None and end_of.strip().endswith("the"):
                # "by the end of THE 2030" is what "... the 2030-31 season"
                # truncates to (KXCANADACUP-30) — the same season range the
                # article guard above refuses, reached past it because
                # "end of" disarms that guard. The signature is the article
                # ADJACENT to the bare year, which _STATED_SPAN captures
                # inside this group, so the leading-article test cannot see
                # it. "by the end of 2027" keeps its own article and still
                # reads.
                return None
            year = int(bare_year.group(1))
            return _last_included_day(
                date(year, 1, 1), date(year, 12, 31), inclusive
            )

        iso = _STATED_ISO.match(token)
        if iso is not None:
            if end_of or not inclusive:
                # A bare ISO date is indistinguishable from one
                # _COMPILED_CUMULATIVE[0] cut out of a full timestamp, whose
                # last INCLUDED day is the named one rather than the day
                # before it — see the docstring's ISO paragraph and
                # KXDIAZOUT-MDC's five archive rungs. Refuse rather than date
                # an exclusive one a day early, which is this reader's one
                # fail-OPEN direction.
                return None
            named = date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
            return _last_included_day(named, named, inclusive)
    except (ValueError, OverflowError):
        return None
    return None


# Rewrites the exclusive prepositions into "by" so _span_deadline can be asked
# the OTHER question a span answers — which day does it NAME — without a
# second parser. Anchored, so it only ever touches a span's own leading word.
_STATED_EXCLUSIVE_PREFIX = re.compile(r"^(?:before|prior to)\b")


def _span_days(span: Any) -> frozenset:
    """
    Both calendar days one span can be pointing at: the last it INCLUDES and the one it NAMES.

    Kalshi routinely spells ONE deadline both ways inside a single market —
    KXSPACEXSTARSHIP-14-26SEP23 is titled "... before Sep 23, 2026?" and
    sub-titled "By Sep 23, 2026", and closes 2026-09-23T03:59Z, i.e. 23:59 on
    Sep 22 in New York. Read as last-included days alone those are Sep 22 and
    Sep 23, a one-day disagreement; read as alternatives they are one deadline.
    stated_deadline's cross-check therefore compares field SETS and refuses
    only when they are disjoint. The deciding field's own date is still the
    single last-included day _span_deadline returns — this set widens what
    counts as AGREEMENT, never what the helper reports.

    Args:
        span (Any): One deadline phrase, as _deadline_spans produces it. A
            non-str, or one this reader cannot place, yields an empty set.

    Returns:
        frozenset[date]: Zero, one or two days. Empty means the span states no
            placeable day, which the caller treats as silence rather than
            disagreement.
    """
    last = _span_deadline(span)
    if last is None:
        return frozenset()
    text = re.sub(r"\s+", " ", span).strip().lower()
    named = _span_deadline(_STATED_EXCLUSIVE_PREFIX.sub("by", text, count=1))
    return frozenset(day for day in (last, named) if day is not None)


def stated_deadline(
    profile: tuple, event_title: Any, title: Any, subtitle: Any
) -> date | None:
    """
    The last calendar day a CUMULATIVE market's deadline includes, cross-checked.

    DR-69 made deadline_profile read its spans from the DECIDING field alone,
    because a less specific field must not lend a spanless leg a date. That
    precedence was designed to pick a VERDICT. DR-73 reuses it for a DATE that
    sets leg order, the price tier and the 30-day cap, where being wrong is a
    mis-ordered or mis-tiered real-money trade rather than a missed pair — so
    this function additionally reads every OTHER wording field and refuses
    when one of them cannot be pointing at the deciding field's deadline at
    all. That is not a reversal of DR-69: a non-deciding field can only ever
    REFUSE here, never supply the date.

    Agreement is judged on _span_days SETS, not on single last-included days,
    because Kalshi's own ladder template spells one deadline both ways in one
    market ("before Sep 23, 2026" in the title, "By Sep 23, 2026" in the
    subtitle). Compared as last-included days those look a day apart, and
    refusing on it deleted every rung of KXSPACEXSTARSHIP-14 — the widest live
    ladder — so the check asks whether the two fields have ANY reading in
    common and refuses only when they are disjoint.

    It is not hypothetical in either direction. Of the 4,697 actively priced
    cumulative markets on the 2026-09-22 snapshot, 47 read two different
    last-included days across their own fields: 30 name genuinely
    irreconcilable days and are refused — KXSTARSHIPFL-26JUN-26OCT01 puts a
    stale subtitle "Before 2026" -> 2025-12-31 against a title "before Oct 1,
    2026", nine months apart — while 17 are one named day spelled two ways
    (the five KXSPACEXSTARSHIP-14 rungs, EUEXIT-30, EUEXPANSION-30,
    KXSATOSHIBTCYEAR-27, six KXGOVTCUTS-26 strikes and three more) and read
    normally.

    Fails CLOSED, like cumulative_deadline_pair: a non-cumulative verdict, a
    deciding field naming no span, a span this reader cannot place, two
    different days inside the deciding field, or any other field whose
    readings are disjoint from the deciding field's all return None.

    Args:
        profile (tuple): The market's (verdict, spans) from deadline_profile()
            — passed in rather than recomputed, because both time-series
            finders classify each market exactly ONCE and compare the cheap
            results pairwise (DR-70).
        event_title (Any): The market's parent event title. Non-str reads as absent.
        title (Any): The market's own question text. Non-str reads as absent.
        subtitle (Any): The market's outcome label / sub-contract. Non-str reads
            as absent.

    Returns:
        date | None: The last calendar day this market's deadline includes, or
            None when no single day can be read from its wording.
    """
    verdict, spans = profile
    if verdict != DEADLINE_CUMULATIVE or not spans:
        return None
    # The deciding field must name exactly one placeable day. Two spans in the
    # one field that decides is ambiguity in the authoritative place, so it is
    # refused rather than resolved by precedence. The `len != 1` half is the
    # ONLY thing that catches it now: the day-SET cross-check below asks
    # whether each field has a reading in common with the deciding field's
    # own set, and a field is trivially in common with itself, so it passes a
    # two-day deciding field straight through. (Under the pre-fix
    # single-day cross-check this clause was a recorded EQUIVALENT mutant; it
    # is load-bearing again, and separately load-bearing for DETERMINISM,
    # since pop() off a two-element set returns an arbitrary one of them.)
    deciding_days = {_span_deadline(span) for span in spans}
    if None in deciding_days or len(deciding_days) != 1:
        return None
    deadline = deciding_days.pop()
    # The cross-check, on _span_days SETS. A span this reader cannot place
    # yields an EMPTY set and is IGNORED (it names no day to disagree with);
    # only a field with readings entirely disjoint from the deciding field's
    # refuses. Comparing single last-included days instead read Kalshi's own
    # "before D" / "By D" template as a one-day conflict — see _span_days.
    mine = frozenset().union(*(_span_days(span) for span in spans))
    for text in (subtitle, title, event_title):
        for span in _deadline_spans(text):
            other = _span_days(span)
            if other and not (other & mine):
                return None
    return deadline


# same_event_ladder()'s third outcome: both rungs name the same calendar day.
# Distinct from None (a rung whose deadline could not be read) because the two
# have different remedies and the callers count them on separate lines — one
# is a parser gap, the other is two listings of one deadline. A bare
# module-level string, the same internal-vocabulary idiom as DEADLINE_* and
# REFUSED_*; callers compare against the constant, never a literal.
SAME_DAY = "same_day"


def same_event_ladder(deadline_a: Any, deadline_b: Any) -> tuple | str | None:
    """
    Order two rungs of one event's deadline ladder and measure the gap between them.

    Pure arithmetic over two already-read deadlines (see stated_deadline), so
    the live finder and the backtester can share one definition of which rung
    is the earlier one and how far apart the two are. DR-73 tiers and caps a
    same-event ladder on this STATED gap rather than on close_time, because a
    settled event closes every rung at one instant: in the archive 681 of
    1,821 dated same-event pairs (37.4%) have a close gap of zero days and 13
    are ordered the wrong way round by realized close.

    The inclusive/exclusive distinction matters here and is not theoretical:
    1 of the 492 live events holding >= 2 dated cumulative rungs mixes the two
    prepositions (2026-09-22 snapshot) — SCOTREF-27 lists a rung labelled
    "Before 2027" beside ones labelled "By Jan 1, 2028" / "2029" / "2030" — so
    a reader that ignored the split would read those two rungs as 1 day apart
    (2027-12-31 against 2028-01-01) instead of 366 (2026-12-31 against
    2028-01-01), turning a pair MAX_DEADLINE_GAP_DAYS correctly refuses into
    one admitted at the short-gap tier. (Counted over rungs dated from their
    DECIDING field alone: three of SCOTREF-27's four rungs additionally name
    a bare year in their titles — "called before 2028" against a subtitle "By
    Jan 1, 2028" — whose readings are disjoint from the subtitle's, so
    stated_deadline's cross-check refuses them and the mixing count over the
    cross-checked population is 0. That is a fact about the cross-check, not
    about the prepositions.) The SAME_DAY outcome is what stops
    the mirror image of that: two rungs whose wording differs ("by mar 31,
    2027" beside "before apr 1, 2027") but which name the identical last
    included day are one deadline spelled two ways, not a two-rung ladder.

    Args:
        deadline_a (Any): First rung's last included day, from stated_deadline().
            Anything that is not exactly a date reads as unreadable rather than
            raising — the fail-safe-by-type rule strategy._depth_levels follows.
            datetime is a date subclass and is deliberately excluded: mixing
            the two raises TypeError on subtraction.
        deadline_b (Any): Second rung's, same shape.

    Returns:
        tuple[bool, int] | str | None: (swap, gap_days) when the two name
            different days, where swap is True exactly when the SECOND
            argument states the EARLIER deadline and gap_days is the
            order-independent calendar-day gap; the SAME_DAY constant when
            both name the same day; None when either deadline is unreadable.
            Callers must branch on `is None` and `is SAME_DAY`: BOTH non-None
            outcomes are truthy, so `if result: swap, gap = result` unpacks
            the eight characters of the SAME_DAY string and raises ValueError.
    """
    # Exact-type tests, not isinstance: datetime passes isinstance(x, date) and
    # would raise TypeError when subtracted from a date.
    if type(deadline_a) is not date or type(deadline_b) is not date:
        return None
    if deadline_a == deadline_b:
        return SAME_DAY
    return deadline_b < deadline_a, abs((deadline_b - deadline_a).days)


# cross_event_deadline_check()'s outcomes. Bare module-level strings, the
# same idiom as SAME_DAY and the REFUSED_* constants above: callers import the
# constants and compare against them, never against string literals.
STATED_DEADLINE_UNREAD = "stated_deadline_unread"
"""One leg's wording, or both, gives no single readable calendar day (no day,
a date stated_deadline cannot place, or two of the market's fields naming
different days; same_event_ladder gave None). Not a refusal: the caller
orders and gaps the pair on its close times alone, and counts it on a line of
its own."""

REFUSED_STATED_SAME_DAY = "stated_same_day"
"""Both legs state one calendar day ("by Jan 31, 2027" beside "by January 31,
2027"): one question listed twice, which loses the whole stake whenever the
two listings settle differently, not one question at two deadlines."""

REFUSED_STATED_GAP = "stated_gap"
"""The two stated days are more than MAX_DEADLINE_GAP_DAYS (30) apart, however
near the two markets close."""

REFUSED_STATED_ORDER = "stated_order"
"""The stated days run the other way from the closes: the market that closes
first states the later day, or the two close at the same moment, which gives
no order to check the stated days against."""


def cross_event_deadline_check(
    deadline_a: Any, deadline_b: Any, a_closes_first: bool | None
) -> str | None:
    """
    Check a cross-event time-series pair against the deadlines its wording states.

    A cross-event pair (two markets on two different events) is ordered and
    gapped on its close times, while the wording check before it
    (cumulative_deadline_pair) only shows that the two deadline phrases
    differ as text. So one day spelled two ways ("by Jan 31, 2027" beside
    "by January 31, 2027") reads as two deadlines, a pair whose closes are a
    day apart can state days six months apart, and the market that closes
    first can state the later day. This function reads the two stated days
    as calendar days, through same_event_ladder (the same arithmetic a
    same-event ladder is ordered and gapped on), and says which of those
    shapes the pair has. find_time_series_pairs, backtester._extract_pairs
    and backtester._find_entry each call it on their cross-event pairs, so
    the live run and the backtest apply the same rule; held_pair_kind
    applies the same one-day and order tests to held pairs through
    same_event_ladder itself, without the gap cap (and a stricter rule when
    a day cannot be read).

    It fails closed: whenever both days are read, a pair passes only when
    the days differ, sit within MAX_DEADLINE_GAP_DAYS of each other, and
    (when the close order is given) run the same way as the closes. Only a
    leg with no single readable day (no day, a date stated_deadline cannot
    place, or two of the market's fields naming different days) lets the
    caller fall back to ordering and gapping the pair on its close times
    alone.

    Args:
        deadline_a (Any): Market A's stated day (the leg the caller treats as
            the earlier one), from stated_deadline(), which gives None for no
            single readable day. Anything that is not exactly a date, a
            datetime included, reads as unreadable, as in same_event_ladder.
        deadline_b (Any): Market B's stated day, same shape.
        a_closes_first (bool | None): True when market A closes strictly
            before market B, False when it does not (the two closing at the
            same moment included), None when the caller does not know the
            close order here, which skips the order test.

    Returns:
        str | None: STATED_DEADLINE_UNREAD when either leg has no single
            readable day (not a refusal); REFUSED_STATED_SAME_DAY when both name one day;
            REFUSED_STATED_GAP when they are more than MAX_DEADLINE_GAP_DAYS
            apart; REFUSED_STATED_ORDER when the close order is given and B
            states the earlier day or A does not close strictly first; None
            when the pair passes. Callers branch on the constants with `==`
            or `is`, never on truthiness: every outcome but None is a
            non-empty string.
    """
    # The one definition of the stated order and gap: (swap, gap) when both
    # days read and differ (swap: B states the earlier day), SAME_DAY for one
    # day, None when either cannot be read
    ladder = same_event_ladder(deadline_a, deadline_b)
    if ladder is None:
        return STATED_DEADLINE_UNREAD
    if ladder is SAME_DAY:
        return REFUSED_STATED_SAME_DAY
    swap, stated_gap = ladder
    if stated_gap > MAX_DEADLINE_GAP_DAYS:
        return REFUSED_STATED_GAP
    # Only `True` counts as closing first, so anything else the caller hands
    # in refuses rather than passes
    if a_closes_first is not None and (swap or a_closes_first is not True):
        return REFUSED_STATED_ORDER
    return None


def _normalize_subtitle(subtitle: str) -> str:
    """
    Normalize an outcome label for use inside the time-series grouping key.

    Lower-cases, collapses whitespace, strips explicit dates
    (_COMPILED_EXPLICIT_DATES) and trailing punctuation, so that
    "Donald Trump" and "Donald Trump." are one option label and
    "$80,000 by June 30" and "$80,000 by July 31" are one strike at two
    deadlines. Trailing whitespace and punctuation are trimmed together, so
    a label that ends in a stripped date FOLLOWED by punctuation
    ("$80,000 by June 30.") still matches the same label written without
    either.

    Deliberately NOT normalize_title(): that pass strips any bare 20xx token as
    a year, and a subtitle is exactly where a bare 4-digit strike
    ("2050 or above") lives — running it over an outcome label would merge two
    strikes in 2000-2099 into one key, i.e. reintroduce DR-01 through the
    subtitle.

    Args:
        subtitle (str): Raw outcome label (ApiMarket.subtitle, sourced from the
            API's `yes_sub_title` — see _market_from_dict).

    Returns:
        str: Lower-cased, date-stripped, punctuation-trimmed label. "" when
            nothing survives.
    """
    result = subtitle
    for pat in _COMPILED_EXPLICIT_DATES:
        result = pat.sub(" ", result)
    # Trim the whitespace and the punctuation in ONE rstrip, not whitespace
    # first and punctuation second: a stripped date leaves a space in FRONT of
    # any trailing punctuation ("$80,000 by June 30." -> "$80,000 by ."), and
    # trimming the punctuation last would leave that space in the key, so the
    # label would not match the same one written without the period.
    return re.sub(r"\s+", " ", result).strip().rstrip(" .,;:!").lower()


def time_series_group_key(combined_title: str, subtitle: Any) -> str:
    """
    Grouping key for time-series pair detection: the date-stripped
    event_title | title PLUS the market's outcome discriminator.

    Two contracts are "the same question at two deadlines" only when they ask
    about the same OUTCOME. The outcome label — a strike such as "$82,750 or
    above", a temperature band, an MVE option name — lives in the market's
    subtitle (ingested from `subtitle`, falling back to `yes_sub_title`), and
    market_title() reaches `.subtitle` only when `.title` is empty, so a key
    built from the title alone merged every strike of a daily family into one
    group and the best-pair rule then selected the widest strike mismatch
    (DR-01, which "The outcome label keeps strikes apart" in
    docs/claude/known-gotchas/time-series-pairing.md explains). A strike
    spelled inside the TITLE is a separate case, not handled here.

    Single source of truth for BOTH paths — scanner.find_time_series_pairs and
    backtester._group_by_normalized_title must call this, the latter through
    backtester._ts_group_key, which backtester._index_eligible_keys also reads
    (pinned by AST in tests/test_strategy.py; a two-link chain on the
    backtester side). Fail-safe on a non-string subtitle (a MagicMock's
    auto-attribute, None from an old cache record): treated as absent, never
    raised on — the same rule strategy._depth_levels follows.

    Args:
        combined_title (str): The pair_key() of the market — "<event_title> |
            <market_title>", or the bare market title when no event title is
            attached.
        subtitle (Any): The market's outcome label. Anything that is not a str
            is read as absent.

    Returns:
        str: "<normalized title> | <normalized subtitle>", the normalized title
            alone when the subtitle normalizes to nothing, or "" when the title
            itself normalizes to nothing (the caller drops such markets).
    """
    base = normalize_title(combined_title)
    if not base:
        return ""
    sub = _normalize_subtitle(subtitle) if isinstance(subtitle, str) else ""
    return f"{base} | {sub}" if sub else base


# Words and marks that do not change which question a market asks
_LADDER_FILLER_WORDS = re.compile(r"\b(?:the|a|an)\b")
_LADDER_FILLER_MARKS = re.compile(r"[?!:;()\"'`\u2018\u2019\u201c\u201d]")


def _ladder_question(question_key: str) -> str:
    """
    Return the form of a question key that ladder labels compare.

    Two listings of one question can be worded a little differently ("vote
    on the SAVE America Act?" and "vote on SAVE America Act?"). Letter case,
    the words "the", "a" and "an", quote marks and ?!:;() are ignored, so
    they still share a ladder. Numbers, $, %, commas, hyphens and full stops
    are kept, so two strikes or two amounts never merge.

    Args:
        question_key (str): A question with its dates removed.

    Returns:
        str: The comparable form; empty if nothing is left.
    """
    text = unicodedata.normalize("NFKC", question_key).casefold()
    text = _LADDER_FILLER_WORDS.sub(" ", _LADDER_FILLER_MARKS.sub(" ", text))
    return " ".join(text.split())


def ladder_keys(event_ticker: Any, question_key: Any) -> frozenset:
    """
    Return labels naming the ladders a market belongs to.

    A ladder is one question asked at several deadlines: two markets are on
    one ladder if they share an event, or ask the same question once the
    dates are removed (compared through _ladder_question). Labels are tagged
    with their kind, so an event can never match a question. Blank or
    non-text values are ignored.

    Args:
        event_ticker (Any): The market's event ticker.
        question_key (Any): The market's question with its dates removed.

    Returns:
        frozenset: Up to two labels, such as ("event", "KXSENATEREC-26MAY").
    """
    keys = set()
    if isinstance(event_ticker, str) and event_ticker:
        keys.add(("event", event_ticker))
    question = _ladder_question(question_key) if isinstance(question_key, str) else ""
    if question:
        keys.add(("question", question))
    return frozenset(keys)


def market_ladder_keys(market: Any) -> frozenset:
    """
    Return one market's ladder labels; the question is the finder's group key.

    Args:
        market (Any): A market object with an event ticker and titles.

    Returns:
        frozenset: The market's event and question labels.
    """
    name = pair_key(market)
    # A non-text name (a test's fake market) gives no question label
    question = (time_series_group_key(name, getattr(market, "subtitle", "") or "")
                if isinstance(name, str) else "")
    return ladder_keys(getattr(market, "event_ticker", ""), question)


def pair_ladder_keys(pair: Any) -> frozenset:
    """
    Return the ladder labels of both markets in a pair.

    Args:
        pair (Any): A pair with market_a and market_b.

    Returns:
        frozenset: Every label of either market.
    """
    return market_ladder_keys(pair.market_a) | market_ladder_keys(pair.market_b)


def display_title(market: Any) -> str:
    """
    Human-readable label for console and Excel output.

    Returns "<event_title>: <market_title>" when an event title is attached
    (so multivariate option labels like "Trump" or "Above $80k" carry their
    event context for manual spot-checking). Falls back to the bare market
    title for non-MVE markets. The outcome label is appended as
    " — <subtitle>" whenever it is not already the whole label, so two strikes
    of one daily family are distinguishable in the Excel rows instead of
    rendering as the same title twice (DR-17).

    Args:
        market (Any): A Kalshi market object. May have an `_event_title` attribute.

    Returns:
        str: Display label suitable for user-facing tables and Excel rows.
    """
    event_title = getattr(market, "_event_title", "") or ""
    base = market_title(market)
    # Append the outcome label unless it IS the label already — market_title
    # falls back to the subtitle when the title is empty, in which case the
    # two are equal and nothing is appended. The test is exact equality, so a
    # title that merely ENDS with the subtitle ("Biggest Mover: <name>" with
    # subtitle "<name>") renders the name twice; cosmetic only, because
    # display_title feeds Excel cells and the pairs table and is never a
    # grouping key — DR-17
    sub = getattr(market, "subtitle", "") or ""
    if isinstance(sub, str) and sub and sub != base:
        base = f"{base} — {sub}"
    return f"{event_title}: {base}" if event_title else base


def actively_priced(yes_ask: Any) -> bool:
    """
    Say whether a market's YES ask is a price the time-series finder can pair.

    The one price test of which markets the finder looks at: the YES ask must
    read as a number from 1 cent to 99 cents (_MIN_ACTIVE_PRICE to
    _MAX_ACTIVE_PRICE, in dollars). A market at 0 or 100 cents has in effect
    already settled, and one with no ask has nobody selling. It applies to
    both legs alike, since the finder tests every market before it groups
    them into pairs. _filter_active_markets and never_paired both call it.

    Args:
        yes_ask (Any): The YES ask as the API sent it, usually a dollar
            string such as "0.35"; None or anything that does not read as a
            number fails.

    Returns:
        bool: True when the ask reads as a number from 0.01 to 0.99, inclusive.
    """
    try:
        return _MIN_ACTIVE_PRICE <= float(yes_ask) <= _MAX_ACTIVE_PRICE
    except (ValueError, TypeError):
        return False


def never_paired(market: Any, *, min_days_to_close: int | None = None,
                 now: datetime | None = None,
                 excluded: Callable[[Any], bool] | None = None) -> bool:
    """
    Say whether a live run could never buy a market this run, however the run goes.

    The market fetch asks this of every market it reads, so a run need not
    keep in memory markets no pair can use. It is True only when the
    market's close time was read with a time zone and either its YES ask
    fails actively_priced (the time-series finder's first filter,
    _filter_active_markets, then refuses it, whichever leg it would be), or
    "Skip if closing within" is on and the market closes too soon by
    config.closes_far_enough (filter_markets_closing_far_enough then leaves
    it out of the list the finder reads). Every filter before the finder
    drops markets one at a time without reordering the rest, so leaving such
    a market out early changes no pair. `now` is taken before the fetch, so
    it is no later than the moment the closing filter uses: a market left
    out here would be left out there too. A market whose close time is
    missing, or has no time zone, is never named for its price or close:
    two WARNING lines count such markets (the finder's and the closing
    filter's) and must keep seeing them. With `excluded` given (the run's
    category/tag test, main._market_exclusion), a market it excludes is
    named whatever its close: main._filter_markets_by_category takes it out
    of the finder's list before either WARNING counts.

    Args:
        market (Any): An ApiMarket (or anything with close_time and
            yes_ask_dollars).
        min_days_to_close (int | None): Keyword-only. The run's "Skip if
            closing within" days (LiveSettings.buy_min_days_to_close); None
            (the default) tests the price only.
        now (datetime | None): Keyword-only. The moment the days count from
            (tz-aware); needed when min_days_to_close is set.
        excluded (Callable[[Any], bool] | None): Keyword-only. The run's test
            of a market in an excluded category or tag; None (the default)
            excludes nothing.

    Returns:
        bool: True when no pair can use the market this run.

    Raises:
        ValueError: When min_days_to_close is set and now is missing or has
            no time zone.
    """
    if excluded is not None and excluded(market):
        return True
    close = getattr(market, "close_time", None)
    if not (isinstance(close, datetime) and close.tzinfo is not None):
        return False
    if not actively_priced(getattr(market, "yes_ask_dollars", None)):
        return True
    if min_days_to_close is None:
        return False
    if now is None:
        raise ValueError("never_paired needs now when min_days_to_close is set")
    # Cross-module: the one test of "Skip if closing within"
    return not closes_far_enough((close,), now, min_days_to_close)


def _filter_active_markets(
    markets: list,
    excluded_tickers: set | None = None,
    *,
    warn_missing_close: bool = True,
) -> list:
    """
    Filter markets to those that are actively priced, deadline-known, and not
    already held.

    A market is considered actively priced when its YES ask is between 1¢ and 99¢.
    Markets at 0¢ or 100¢ are effectively settled or completely illiquid — trading
    them offers no edge. Markets whose tickers are in excluded_tickers are already
    held in the portfolio and must not be traded again. A market whose close_time
    is None (missing or unparseable in the API payload, see _market_from_dict) is
    also dropped here: this filter is the first thing find_time_series_pairs
    calls, and every downstream consumer treats close_time as a real
    datetime — the close_time sort and deadline-gap arithmetic in the finder,
    _pair_max_sum's tiered ceiling, and strategy.compute_trade's
    days-to-close normalization all raise on None. Dropping such markets keeps
    the finder's "skip bad markets, don't raise" contract.

    Args:
        markets (list): List of Kalshi market API objects to filter.
        excluded_tickers (set | None): Set of ticker strings to skip. If None,
            no tickers are excluded.
        warn_missing_close (bool): Whether to emit the missing-close_time
            summary WARNING. Keyword-only, and True by default, the value
            find_time_series_pairs (the finder every run mode calls once)
            runs it with: a run logs the line ONCE, as CLAUDE.md specifies.
            False drops the same markets without the line; this flag NEVER
            changes which markets are dropped, only whether the drop is
            reported (TS-22).

    Returns:
        list: Subset of markets that have a non-None close_time and a parseable
            YES ask in [0.01, 0.99], and whose ticker is not in
            excluded_tickers. Markets with a missing/unparseable close_time are
            ALWAYS dropped; they are reported once as a single summary WARNING
            with the count (silent when none were dropped, or when
            warn_missing_close is False).
    """
    excluded = excluded_tickers or set()
    active = []
    missing_close_time = 0
    for m in markets:
        if m.ticker in excluded:
            continue
        # An unknown deadline can't be sorted, gap-tiered, or Kelly-normalized;
        # count it for one summary warning rather than logging per market.
        if getattr(m, "close_time", None) is None:
            missing_close_time += 1
            continue
        # The one price test, which the market fetch's never_paired also asks
        if actively_priced(m.yes_ask_dollars):
            active.append(m)
    if missing_close_time and warn_missing_close:
        # Same silent-at-zero idiom as the trading-inactive shard skip count.
        logging.warning(
            "Skipped %d markets with missing/unparseable close_time", missing_close_time
        )
    return active


def filter_markets_within_horizon(markets: list, max_horizon_days: int | None) -> list:
    """
    Filter markets to those closing within a given number of days from now.

    Optional opt-in bet-horizon cap for the live trading path: when set, drops
    any market whose close_time is farther out than max_horizon_days from the
    moment this function runs. Applied upstream of find_time_series_pairs, so
    the finder sees one filtered list and a single cutoff timestamp.

    Args:
        markets (list): List of ApiMarket objects to filter.
        max_horizon_days (int | None): Maximum number of days from now a
            market's close_time may be. If None, no filtering is applied and
            markets is returned unchanged.

    Returns:
        list: Subset of markets whose close_time is <= now + max_horizon_days.
            A market with a missing or unparseable close_time is dropped when
            a horizon is active, since "closes within X days" can't be proven
            true for an unknown deadline. Returns markets unchanged when
            max_horizon_days is None.
    """
    if max_horizon_days is None:
        return markets

    cutoff = datetime.now(UTC) + timedelta(days=max_horizon_days)
    within_horizon = []
    for m in markets:
        try:
            # None close_time or a naive datetime (can't compare to a tz-aware
            # cutoff) both fail this comparison and are dropped, not raised
            if m.close_time is not None and m.close_time <= cutoff:
                within_horizon.append(m)
        except TypeError:
            pass
    # Silent when the flag is absent (the early return above), so this line
    # appears only on a run that actually asked for a horizon. Without it the
    # flag left NO evidence it had taken effect, and a live run whose pair
    # counts differed could not be attributed to it (TS-24). isoformat to the
    # second, not .date(): the cutoff is now + N days, a time of day, and
    # printing only the date implies a midnight boundary it does not have.
    logging.info(
        "Horizon filter: kept %d of %d markets closing on or before %s (--max-horizon-days %d)",
        len(within_horizon), len(markets),
        cutoff.isoformat(timespec="seconds"), max_horizon_days,
    )
    return within_horizon


def filter_markets_closing_far_enough(markets: list, settings: LiveSettings, *,
                                      now: datetime) -> list:
    """
    Keep the markets this run may buy: those closing at least the setting's days after now.

    "Skip if closing within" (LiveSettings.buy_min_days_to_close): a pair, new
    or an add-on, is bought only when both its markets stop trading (close)
    at least that many 24-hour spans after the moment the run looks.
    main._run_prod and _run_dev call it on the list the time-series finder
    reads, after sales, trims, held ladders and add-on planning have used the
    full list, so it holds back new pairs and add-ons only, never a sale or a
    trim. Each market is judged by config.closes_far_enough, the one
    definition of the rule, on its close_time; a market whose close_time is
    missing or has no time zone is dropped, and counted apart in the log line.
    Those markets then never reach the finder, so its WARNING about markets
    with no close_time (_filter_active_markets) cannot count them; this filter
    logs one WARNING with their count instead, silent at zero, so a Kalshi
    reply that stops sending close times still shows among the run's warnings.

    Args:
        markets (list): ApiMarket objects.
        settings (LiveSettings): The run's settings (no default: every caller passes the run's).
        now (datetime): Keyword-only. The moment the run looks (tz-aware).

    Returns:
        list: markets unchanged when the setting is off (and nothing is
            logged), else the markets that pass, in their order, with one
            INFO line saying how many were kept, and one WARNING when any
            market was left out because its close could not be read.

    Raises:
        ValueError: When the setting is on, a market is judged and `now` has
            no time zone (config.closes_far_enough).
    """
    min_days = settings.buy_min_days_to_close
    if min_days is None:
        return markets
    kept = []
    unreadable = 0
    for m in markets:
        close = getattr(m, "close_time", None)
        # Counted for the log lines only; closes_far_enough below decides
        if not (isinstance(close, datetime) and close.tzinfo is not None):
            unreadable += 1
        # Cross-module: the one test of "Skip if closing within", which main's
        # add-on step asks of the held markets too
        if closes_far_enough((close,), now, min_days):
            kept.append(m)
    # The earliest close kept, as closes_far_enough reckons it (in UTC, so a
    # day is 24 hours), written to the second as the horizon filter's line is
    cutoff = now.astimezone(UTC) + timedelta(days=min_days)
    logging.info(
        "Skip if closing within %d days: kept %d of %d markets closing on or after %s "
        "(%d with no readable close)",
        min_days, len(kept), len(markets), cutoff.isoformat(timespec="seconds"), unreadable,
    )
    if unreadable:
        # A WARNING, so it reaches the run result's warnings, as the finder's
        # missing-close WARNING does when the setting is off
        logging.warning(
            "Left out %d market(s) because their close time could not be read, so this run "
            "buys nothing on them (\"Skip if closing within\" needs each market's close)",
            unreadable,
        )
    return kept


def _nonnegative_decimal(raw: Any) -> Decimal | None:
    """
    Read one number from a portfolio reply as an exact Decimal, or None when it cannot be used.

    Parsed from its text with Decimal, so every number reads exactly. Refused
    when absent, a JSON true/false, unreadable, not finite, or negative.

    Args:
        raw (Any): The field's value as the reply sent it.

    Returns:
        Decimal | None: The value, or None.
    """
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None
    if not value.is_finite() or value < 0:
        return None
    return value


def _finite_float(value: Decimal | None) -> float | None:
    """
    Turn a Decimal into a float, or None when there is none or it is too large for a float.

    Args:
        value (Decimal | None): A value from _nonnegative_decimal.

    Returns:
        float | None: The float, or None (an infinite cost would make a size
            or a sale value NaN downstream).
    """
    if value is None:
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _held_dollars(raw: Any) -> float | None:
    """
    Read a dollar amount from the positions listing, or None when it cannot be used.

    Args:
        raw (Any): The field's value as the listing sent it.

    Returns:
        float | None: The amount in dollars, or None.
    """
    return _finite_float(_nonnegative_decimal(raw))


def get_held_positions(client: Any, *, complete_out: dict | None = None) -> dict:
    """
    Fetch every market the account holds a non-zero position in, with its side and cost.

    Iterates through all pages of the portfolio positions endpoint (via
    api_call_with_retry so a transient 429/5xx doesn't abort the run) and
    keeps each market with a non-zero position (signed contract count:
    negative = NO side, positive = YES side), with its exposure and fees
    paid. get_held_tickers() is this function's tickers; held_pairs() reads
    the counts and costs.

    Uses the raw-response variant + JSON parsing because the pinned SDK's
    MarketPosition model requires legacy integer-cent fields the API stopped
    sending in 2026-07 (position counts now arrive as the `position_fp`
    string) — the modeled get_positions call raises ValidationError on any
    non-empty positions page.

    The cursor loop is BOUNDED twice over (TS-05): it remembers every cursor it
    has requested, so a keyset that cycles (A, B, A, B, ...) rather than
    repeating consecutively still stops with a warning, and it stops
    unconditionally at SCANNER_MAX_PAGES. This runs before any pairing, so an
    unbounded walk here means the run never scans at all.

    Args:
        client (Any): An authenticated KalshiClient produced by auth.build_client().
        complete_out (dict | None): Keyword-only. When given, its "complete"
            key is set False at the start and, once the walk ends, True when
            every page was read, or False when a cursor guard or
            SCANNER_MAX_PAGES stopped it early (the listing may then be missing
            held markets, and held_pairs needs every one). A walk that raises
            leaves it False.

    Returns:
        dict: ticker -> HeldPosition for every market held. A position whose
            count cannot be read is kept with count None (held, never added
            to), but only under a non-blank ticker; a NaN, infinite or
            JSON-true count is kept with count None under any ticker; a zero
            count is not held.
            A ticker listed on two rows is kept with count, exposure and fees
            None. The keys are exactly the tickers get_held_tickers returns.
            Empty if no positions exist.
    """
    if complete_out is not None:
        # False until the walk finishes, so a caller that catches an error
        # from it never reads a stale True
        complete_out["complete"] = False
    held: dict = {}
    # Every ticker seen on a row so far, across pages: a ticker listed twice
    # cannot be read as one position
    seen_rows: set = set()
    complete = True
    cursor: str | None = None
    # Every cursor already requested, so a keyset that CYCLES (A, B, A, B, ...)
    # rather than repeating consecutively is still caught — see the guard below.
    seen_cursors: set[str] = set()
    pages = 0
    while True:
        kwargs: dict = {"limit": POSITION_PAGE_SIZE, "count_filter": "position"}
        # Include cursor for pages after the first to continue pagination
        if cursor:
            kwargs["cursor"] = cursor
        # Raw-response call: bypasses the broken MarketPosition model, keeps retry
        data = api_call_with_retry(
            fetch_json_page, client.get_positions_without_preload_content, **kwargs
        )
        pages += 1
        for pos in data.get("market_positions") or []:
            ticker = pos.get("ticker") or ""
            try:
                repeated = ticker in seen_rows
                seen_rows.add(ticker)
            except TypeError:
                # A ticker sent as a JSON list or object names no market: a
                # flat row with one is skipped below, and a held row with one
                # raises TypeError when it is stored in held
                repeated = False
            # position_fp is the signed (possibly fractional) contract count
            # the API now sends; fall back to the legacy integer field for
            # any account still receiving it
            raw = pos.get("position_fp")
            if raw is None:
                raw = pos.get("position")
            try:
                count = float(raw)
            except (ValueError, TypeError):
                # If we can't parse the position, be conservative and treat it
                # as held, but only under a ticker
                if not ticker:
                    continue
                count = None
            else:
                if count == 0:
                    # Not held; but a ticker already held from another row
                    # can no longer be read as one position
                    if repeated and ticker in held:
                        held[ticker] = HeldPosition(ticker, None, None, None)
                    continue
                if not math.isfinite(count) or isinstance(raw, bool):
                    # NaN, infinite or a JSON true reads as "not 0", so it is
                    # held even under a blank ticker; its count is unknown
                    count = None
            if repeated:
                # Held, but never paired: which row is the position?
                held[ticker] = HeldPosition(ticker, None, None, None)
                continue
            held[ticker] = HeldPosition(
                ticker, count, _held_dollars(pos.get("market_exposure_dollars")),
                _held_dollars(pos.get("fees_paid_dollars")))
        if pages % SCANNER_PROGRESS_LOG_EVERY_PAGES == 0:
            logging.info("Positions fetch: %d pages, %d held tickers so far", pages, len(held))
        new_cursor = data.get("cursor")
        # Stuck-cursor guard, widened from "same as the last cursor" to "any
        # cursor already used": the cursor is a keyset position, so a repeat of
        # one we already requested is proof the server isn't advancing — but a
        # keyset that CYCLES with period > 1 never repeats consecutively and
        # used to page forever (TS-05). Same bounded-scan idiom as the
        # MVE_MAX_EMPTY_PAGES bail-out in fetch_open_events_with_markets.
        if new_cursor and (new_cursor == cursor or new_cursor in seen_cursors):
            logging.warning(
                "Positions fetch: cursor did not advance (repeated) on page %d — "
                "stopping pagination to avoid an infinite loop",
                pages,
            )
            complete = False
            break
        # Hard page cap: bounds the walk against any cursor pathology, named or
        # not — the only unbounded scans left in the ingest path were here.
        # Guarded on new_cursor: a stream that ENDS on page SCANNER_MAX_PAGES
        # was not truncated, and must not claim it was.
        if new_cursor and pages >= SCANNER_MAX_PAGES:
            logging.warning(
                "Positions fetch: reached SCANNER_MAX_PAGES (%d) — stopping "
                "pagination; raise the constant if the account genuinely holds more",
                SCANNER_MAX_PAGES,
            )
            complete = False
            break
        if new_cursor:
            seen_cursors.add(new_cursor)
        cursor = new_cursor
        # A None or empty cursor signals the last page
        if not cursor:
            break
    if complete_out is not None:
        complete_out["complete"] = complete
    logging.info("Held positions: %d tickers", len(held))
    return held


def get_held_tickers(client: Any) -> set:
    """
    Fetch all tickers where the account currently holds a non-zero position.

    A view of get_held_positions' keys: that function is the one reader of
    the positions listing (see it for the paging, the cursor bounds and the
    parsing rules), and an unreadable count is treated as held there. Nothing
    in the live run calls this: the production run (main._run_prod) reads
    get_held_positions itself, since it needs each held market's count and
    costs as well as its ticker. This is kept for callers that need only the
    held set.

    Args:
        client (Any): An authenticated KalshiClient produced by auth.build_client().

    Returns:
        set: Set of ticker strings (e.g. {"KXBTC-23DEC-T40000", ...}) where the
            user currently holds a non-zero position: the keys
            get_held_positions returns. Empty set if no positions exist.
    """
    # One reader of the positions listing; the tickers are its keys
    return set(get_held_positions(client))


@dataclass(frozen=True)
class Settlement:
    """
    One market the account traded, as GET /portfolio/settlements reports it once it paid out.

    Live selling values a held market's paid-out partner from it.

    Attributes:
        ticker (str): The market that paid out.
        event_ticker (str): Its event.
        result (str): market_result as Kalshi sends it: "yes", "no", "scalar" or "void".
        yes_count (float): YES contracts bought over the market's life, as Kalshi
            lists them (a sale before the payout is listed as bought on the other
            side); seller._settled_count reads what was held at payout as the
            difference of the two counts.
        no_count (float): The same for NO.
        yes_cost_dollars (float): The YES contracts' cost basis, fees not included.
        no_cost_dollars (float): The same for the NO contracts.
        fees_dollars (float): Fees paid on this market's trades (fee_cost).
        revenue_dollars (float): What it paid out: $1 per winning contract.
        settled_at (datetime): When it paid out, in UTC.
    """
    ticker: str
    event_ticker: str
    result: str
    yes_count: float
    no_count: float
    yes_cost_dollars: float
    no_cost_dollars: float
    fees_dollars: float
    revenue_dollars: float
    settled_at: datetime


def _settlement_amount(record: dict, key: str, legacy_key: str | None, *,
                       legacy_cents: bool) -> float | None:
    """
    Read one count or dollar amount of a settlement, preferring the newer field name.

    The newer fixed-point field (yes_count_fp, yes_total_cost_dollars) is used
    whenever present, even at 0 or unreadable; the older integer (yes_count,
    or yes_total_cost in CENTS) only when the newer is absent. A cents field must be
    a JSON integer: a dollar amount read as cents would be 100 times too small.

    Args:
        record (dict): One settlement as the reply sent it.
        key (str): The newer field name.
        legacy_key (str | None): The older field name, or None.
        legacy_cents (bool): Keyword-only. Whether the older field is in cents.

    Returns:
        float | None: Contracts or dollars; None when neither field is present
            or the one used is not a finite, non-negative number.
    """
    if key in record:
        value = _nonnegative_decimal(record[key])
    elif legacy_key is not None and legacy_key in record:
        raw = record[legacy_key]
        if legacy_cents and (not isinstance(raw, int) or isinstance(raw, bool)):
            return None
        value = _nonnegative_decimal(raw)
        if value is not None and legacy_cents:
            try:
                value = value / 100
            except ArithmeticError:
                # Beyond Decimal's limits: the record is refused, never raised
                return None
    else:
        return None
    return _finite_float(value)


def _settled_at(raw: Any) -> datetime | None:
    """
    Read a settlement's settled_time as a UTC datetime, or None when it cannot be read.

    get_fill_times reads a fill's created_time with it too.

    Args:
        raw (Any): The settled_time (or created_time) value as the reply sent it.

    Returns:
        datetime | None: The time in UTC; None when it has no UTC offset or UTC cannot hold it.
    """
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.utcoffset() is None:
        return None
    try:
        return parsed.astimezone(UTC)
    except (OverflowError, ValueError):
        return None


def _settlement_from_dict(record: Any) -> Settlement | None:
    """
    Build one Settlement from a reply record, or None when any field cannot be read.

    Args:
        record (Any): One entry of the reply's "settlements" list.

    Returns:
        Settlement | None: The settlement, or None.
    """
    if not isinstance(record, dict):
        return None
    ticker = record.get("ticker")
    event_ticker = record.get("event_ticker")
    result = record.get("market_result")
    if not all(isinstance(v, str) and v for v in (ticker, event_ticker, result)):
        return None
    amounts = (
        _settlement_amount(record, "yes_count_fp", "yes_count", legacy_cents=False),
        _settlement_amount(record, "no_count_fp", "no_count", legacy_cents=False),
        _settlement_amount(record, "yes_total_cost_dollars", "yes_total_cost",
                           legacy_cents=True),
        _settlement_amount(record, "no_total_cost_dollars", "no_total_cost",
                           legacy_cents=True),
        # fee_cost has only ever been a dollar string
        _settlement_amount(record, "fee_cost", None, legacy_cents=False),
        _settlement_amount(record, "revenue_dollars", "revenue", legacy_cents=True),
    )
    settled_at = _settled_at(record.get("settled_time"))
    if any(a is None for a in amounts) or settled_at is None:
        return None
    yes_count, no_count, yes_cost, no_cost, fees, revenue = amounts
    return Settlement(ticker, event_ticker, result, yes_count, no_count,
                      yes_cost, no_cost, fees, revenue, settled_at)


def get_settlements(client: Any, *, unreadable_out: dict | None = None,
                    min_ts: int | None = None) -> list[Settlement] | None:
    """
    Fetch every market the account traded that has paid out (GET /portfolio/settlements).

    Each page is a retried, read-only GET on the SDK's raw-response variant
    (the pinned SDK's model no longer fits the reply). Fails closed: returns
    None when a page cannot be read (no "settlements" key included), a cursor
    repeats, or SCANNER_MAX_PAGES cuts the list short, since a short list may
    be missing the paid-out partner live selling looks for. A record that
    cannot be read in full is left out, counted in one WARNING and in
    unreadable_out: it may be that partner.

    Args:
        client (Any): An authenticated KalshiClient from auth.build_client().
        unreadable_out (dict | None): Keyword-only. When given, its "unreadable"
            key gets the number of records left out (0 until a list is returned).
        min_ts (int | None): Keyword-only. A Unix time sent on every page, so
            only markets that paid out after it come back; None asks for all.

    Returns:
        list[Settlement] | None: Every readable settlement, in the reply's
            order; None (with a WARNING) when the list could not be read whole.
    """
    if unreadable_out is not None:
        unreadable_out["unreadable"] = 0
    settlements: list[Settlement] = []
    unreadable = 0
    cursor: str | None = None
    # Every cursor requested, so a cycle (A, B, A, B, ...) is caught too
    seen_cursors: set[str] = set()
    pages = 0
    while True:
        kwargs: dict = {"limit": SETTLEMENT_PAGE_SIZE}
        if min_ts is not None:
            kwargs["min_ts"] = min_ts
        if cursor:
            kwargs["cursor"] = cursor
        try:
            # Raw, retried read-only GET; a non-2xx reply raises here
            data = api_call_with_retry(
                fetch_json_page, client.get_settlements_without_preload_content, **kwargs
            )
        except Exception as exc:
            # One line, never the SDK's multi-line text with every header
            logging.warning("Could not read the account's settlements (page %d): %s",
                            pages + 1, api_error_summary(exc))
            return None
        pages += 1
        rows = data.get("settlements") if isinstance(data, dict) else None
        new_cursor = data.get("cursor") if isinstance(data, dict) else None
        # A null list is a page with none; any other shape fails closed
        if (not isinstance(data, dict) or "settlements" not in data
                or not isinstance(rows, (list, type(None)))
                or not isinstance(new_cursor, (str, type(None)))):
            logging.warning("Could not read the account's settlements: page %d is not "
                            "a list of settlements with a cursor", pages)
            return None
        for row in rows or []:
            settlement = _settlement_from_dict(row)
            if settlement is None:
                unreadable += 1
            else:
                settlements.append(settlement)
        if new_cursor and new_cursor in seen_cursors:
            logging.warning(
                "Settlements fetch: cursor did not advance (repeated) on page %d — "
                "stopping; the list may be incomplete, so no settlement is used this run",
                pages)
            return None
        # A list that ends on the last allowed page was not cut short
        if new_cursor and pages >= SCANNER_MAX_PAGES:
            logging.warning(
                "Settlements fetch: reached SCANNER_MAX_PAGES (%d) — stopping; the list "
                "may be incomplete, so no settlement is used this run", SCANNER_MAX_PAGES)
            return None
        if not new_cursor:
            break
        seen_cursors.add(new_cursor)
        cursor = new_cursor
    if unreadable:
        logging.warning(
            "Settlements: left out %d record(s) that could not be read in full (a missing "
            "ticker, event ticker or result, a count, cost, fee or revenue that is not a "
            "readable non-negative number or, in an older cents field, not a whole number, "
            "or a settled time with no UTC offset)",
            unreadable)
    logging.info("Settlements read: %d (%d unreadable)", len(settlements), unreadable)
    if unreadable_out is not None:
        unreadable_out["unreadable"] = unreadable
    return settlements


@dataclass(frozen=True)
class FillTimes:
    """
    When the account last traded each market, from Kalshi's lists of its fills.

    A fill is one execution of one of the account's orders, placed by the bot
    or by a person. Every time carries its UTC zone (config.trade_day needs one)
    and falls in FILLS_EARLIEST_YEAR or later.

    Attributes:
        latest (dict[str, datetime]): Market ticker -> time of its newest fill,
            from the live list and, when add_archived_fills read it, the
            archive of older fills.
        oldest (datetime | None): Time of the oldest fill in the live list, on
            any market; None for an empty list. A market missing from `latest`
            has not traded since then (see get_fill_times). A time in `latest`
            that came from the archive may be older.
    """
    latest: dict[str, datetime]
    oldest: datetime | None


def _walk_fills(read_page: Callable[..., Any],
                kind: str = "") -> tuple[dict[str, datetime], datetime | None] | None:
    """
    Read one of Kalshi's two lists of the account's fills to its end.

    The live list (get_fill_times) and the archive (add_archived_fills) send
    the same records, so both are read, and refused, by this one rule. It
    relies on no order of the records.

    Fails closed: returns None, with one WARNING, when a page cannot be read,
    a cursor repeats, SCANNER_MAX_PAGES cuts the list short, or any one fill's
    ticker or time cannot be read (that fill could be its market's newest).
    A time before FILLS_EARLIEST_YEAR counts as unreadable: it is a server's
    stand-in for "no time". An empty list is a valid read.

    Args:
        read_page (Callable[..., Any]): Reads one page and returns its parsed
            JSON; called with cursor= for every page after the first. Raises
            when the page cannot be read.
        kind (str): Which list this is, for the log: "" for the live one,
            "archived " for the archive.

    Returns:
        tuple[dict[str, datetime], datetime | None] | None: Each market's newest
            fill time and the list's oldest (None for an empty list), in UTC;
            None (with a WARNING) when the list could not be read whole.
    """
    label = f"{kind}fills".capitalize()
    latest: dict[str, datetime] = {}
    oldest: datetime | None = None
    newest: datetime | None = None
    fills = 0
    cursor: str | None = None
    # Every cursor requested, so a cycle (A, B, A, B, ...) is caught too
    seen_cursors: set[str] = set()
    pages = 0
    while True:
        try:
            data = read_page(**({"cursor": cursor} if cursor else {}))
        except Exception as exc:
            # One line, never the SDK's multi-line text with every header
            logging.warning("Could not read the account's %sfills (page %d): %s",
                            kind, pages + 1, api_error_summary(exc))
            return None
        pages += 1
        rows = data.get("fills") if isinstance(data, dict) else None
        new_cursor = data.get("cursor") if isinstance(data, dict) else None
        # A null list is a page with none; any other shape fails closed
        if (not isinstance(data, dict) or "fills" not in data
                or not isinstance(rows, (list, type(None)))
                or not isinstance(new_cursor, (str, type(None)))):
            logging.warning("Could not read the account's %sfills: page %d is not "
                            "a list of fills with a cursor", kind, pages)
            return None
        for row in rows or []:
            raw_ticker = row.get("ticker") if isinstance(row, dict) else None
            raw_time = row.get("created_time") if isinstance(row, dict) else None
            # An ISO time with a UTC offset, in UTC; anything else is None
            when = _settled_at(raw_time)
            # No ticker, no time, or a server's stand-in for "no time" (year 1, or 1970)
            if (not isinstance(raw_ticker, str) or not raw_ticker or when is None
                    or when.year < FILLS_EARLIEST_YEAR):
                # Fail closed on the first; each value is cut short in the log
                logging.warning(
                    "Could not read the account's %sfills: a fill on page %d has no readable "
                    "market ticker or time (ticker %.80r, created_time %.80r), so when each "
                    "market last traded is not known this run", kind, pages, raw_ticker,
                    raw_time)
                return None
            fills += 1
            if raw_ticker not in latest or when > latest[raw_ticker]:
                latest[raw_ticker] = when
            if oldest is None or when < oldest:
                oldest = when
            if newest is None or when > newest:
                newest = when
        if new_cursor and new_cursor in seen_cursors:
            logging.warning(
                "%s fetch: cursor did not advance (repeated) on page %d — "
                "stopping; the list may be incomplete, so no %sfill time is used this run",
                label, pages, kind)
            return None
        # A list that ends on the last allowed page was not cut short
        if new_cursor and pages >= SCANNER_MAX_PAGES:
            logging.warning(
                "%s fetch: reached SCANNER_MAX_PAGES (%d) — stopping; the list "
                "may be incomplete, so no %sfill time is used this run", label,
                SCANNER_MAX_PAGES, kind)
            return None
        if not new_cursor:
            break
        seen_cursors.add(new_cursor)
        cursor = new_cursor
    if oldest is None or newest is None:
        logging.info("%s read: 0 on 0 market(s)", label)
    else:
        # The days are UTC dates; a caller counts days on the bot's own clock
        logging.info("%s read: %d on %d market(s), %s to %s (UTC)", label, fills, len(latest),
                     oldest.date().isoformat(), newest.date().isoformat())
    return latest, oldest


def get_fill_times(client: Any) -> FillTimes | None:
    """
    Read when the account last traded each market (GET /portfolio/fills).

    Walks every page of the account's live fills list (retried, read-only GETs
    with no time filter) and keeps each market's newest fill time and the
    list's oldest. seller.plan_trims and seller.plan_add_ons read it for the
    wait after a pair's last trade and the minimum price movement. Fails
    closed on anything it cannot read (_walk_fills).

    `oldest` assumes the list holds every fill newer than its oldest one:
    Kalshi moves the oldest fills to an archive (GET /historical/fills, which
    add_archived_fills reads) oldest first, so a market with no fill listed
    has not traded since `oldest`.

    Args:
        client (Any): An authenticated KalshiClient from auth.build_client().

    Returns:
        FillTimes | None: The fill times, in UTC; None (with a WARNING) when
            the list could not be read whole.
    """
    def read_page(**kwargs):
        # Raw, retried read-only GET; a non-2xx reply raises here
        return api_call_with_retry(fetch_json_page, client.get_fills_without_preload_content,
                                   limit=FILLS_PAGE_SIZE, **kwargs)

    walked = _walk_fills(read_page)
    return None if walked is None else FillTimes(latest=walked[0], oldest=walked[1])


def add_archived_fills(client: Any, fills: FillTimes) -> FillTimes:
    """
    Add the account's archived fills to a reading of its live ones (GET /historical/fills).

    Kalshi moves fills some weeks old out of the live list into an archive. A
    held pair whose last trade has moved there would have no last trade, and
    a minimum price move could not be measured. main._markets_always_kept
    calls this when that may be so.

    The whole archive is read (retried, read-only GETs), with no market filter:
    a lone leg's last trade may be on another market of its ladder that the
    account no longer holds. Kalshi copies a fill to the archive before it
    leaves the live list, so with the live list read first no fill is missed.
    Each market keeps the newer of its two times, so a fill in both lists
    changes nothing.

    Fails closed: when the archive cannot be read whole (_walk_fills), none of
    it is used, with one more WARNING.

    Args:
        client (Any): An authenticated KalshiClient from auth.build_client().
        fills (FillTimes): The live list's reading, from get_fill_times just before.

    Returns:
        FillTimes: Each market's newest fill over both lists, with `oldest`
            still the live list's; `fills` itself when the archive could not
            be read whole.
    """
    def read_page(**kwargs):
        # The pinned SDK has no method for the archive: a signed, retried, read-only GET
        return api_call_with_retry(signed_request_json, client, "GET", HISTORICAL_FILLS_PATH,
                                   query={"limit": ARCHIVED_FILLS_PAGE_SIZE, **kwargs})

    walked = _walk_fills(read_page, "archived ")
    if walked is None:
        logging.warning("The archived fills are not used this run: a held pair with no fill in "
                        "the live list is neither trimmed nor added to")
        return fills
    latest = dict(fills.latest)
    for ticker, when in walked[0].items():
        if ticker not in latest or when > latest[ticker]:
            latest[ticker] = when
    # `oldest` says how far back the live list reaches, which the archive does not change
    return FillTimes(latest=latest, oldest=fills.oldest)


# Every status GET /portfolio/orders gives an order (the pinned SDK's OrderStatus)
_ORDER_STATUSES = ("resting", "canceled", "executed")


def get_resting_orders(client: Any) -> int | None:
    """
    Count the orders resting on the account (GET /portfolio/orders).

    A resting order is one placed and not yet filled or canceled. The bot never
    leaves one (its orders fill at once or are canceled), so any was placed by
    hand or by another program. Kalshi holds cash for a resting buy outside both
    the balance and its value of the open positions, the two numbers a trim is
    sized on, so main._run_prod trims nothing while any order rests.

    Pages are retried, read-only GETs asking for status "resting"; only an order
    whose own status is "resting" is counted. Fails closed: returns None, with
    one WARNING, when a page cannot be read, a cursor repeats, SCANNER_MAX_PAGES
    cuts the list short, or an order's status is not resting, canceled or executed.

    Args:
        client (Any): An authenticated KalshiClient from auth.build_client().

    Returns:
        int | None: How many orders rest on the account; None (with a WARNING)
            when the list could not be read whole.
    """
    resting = 0
    cursor: str | None = None
    # Every cursor requested, so a cycle (A, B, A, B, ...) is caught too
    seen_cursors: set[str] = set()
    pages = 0
    while True:
        kwargs: dict = {"status": "resting", "limit": ORDERS_PAGE_SIZE}
        if cursor:
            kwargs["cursor"] = cursor
        try:
            # Raw, retried read-only GET; a non-2xx reply raises here
            data = api_call_with_retry(
                fetch_json_page, client.get_orders_without_preload_content, **kwargs
            )
        except Exception as exc:
            # One line, never the SDK's multi-line text with every header
            logging.warning("Could not read the account's resting orders (page %d): %s",
                            pages + 1, api_error_summary(exc))
            return None
        pages += 1
        rows = data.get("orders") if isinstance(data, dict) else None
        new_cursor = data.get("cursor") if isinstance(data, dict) else None
        # A null list is a page with none; any other shape fails closed
        if (not isinstance(data, dict) or "orders" not in data
                or not isinstance(rows, (list, type(None)))
                or not isinstance(new_cursor, (str, type(None)))):
            logging.warning("Could not read the account's resting orders: page %d is not "
                            "a list of orders with a cursor", pages)
            return None
        for row in rows or []:
            status = row.get("status") if isinstance(row, dict) else None
            if status not in _ORDER_STATUSES:
                # Fail closed on the first; the value is cut short in the log
                logging.warning(
                    "Could not read the account's resting orders: an order on page %d has "
                    "no readable status (%.80r)", pages, status)
                return None
            if status == "resting":
                resting += 1
        if new_cursor and new_cursor in seen_cursors:
            logging.warning(
                "Resting orders fetch: cursor did not advance (repeated) on page %d — "
                "stopping; the list may be incomplete", pages)
            return None
        # A list that ends on the last allowed page was not cut short
        if new_cursor and pages >= SCANNER_MAX_PAGES:
            logging.warning(
                "Resting orders fetch: reached SCANNER_MAX_PAGES (%d) — stopping; the list "
                "may be incomplete", SCANNER_MAX_PAGES)
            return None
        if not new_cursor:
            break
        seen_cursors.add(new_cursor)
        cursor = new_cursor
    logging.info("Resting orders on the account: %d", resting)
    return resting


@dataclass
class ApiMarket:
    """
    Lightweight market object parsed from a raw market JSON dict.

    Stands in for the SDK's Market model, which can no longer deserialize live
    responses: as of 2026-07 the API stopped populating the legacy integer-cent
    price fields (yes_ask, no_bid, ...) that the pinned SDK (3.2.0) types as
    required, so every nested-markets page raises pydantic ValidationError.
    Carries exactly the attributes the pipeline reads off a market object
    (scanner, strategy, trader, reporter, main) — prices stay the raw
    `*_dollars` strings the API sends, matching what downstream float() calls
    already expect.

    Attributes:
        ticker (str): Market ticker, e.g. "KXBTC-24MAR-T80".
        event_ticker (str): Parent event ticker.
        title (str): Market question text.
        subtitle (str): Market subtitle, from the legacy `subtitle` key with a
            fallback to `yes_sub_title` (the API dropped `subtitle` in the
            2026-08 drift). "" when both are absent.
        status (str): SDK-style status string; open markets are "active".
        close_time (datetime | None): Parsed tz-aware close time, or None if
            missing/unparseable.
        yes_ask_dollars: YES ask as a dollar string (e.g. "0.35") or None.
        no_ask_dollars: NO ask as a dollar string or None.
        yes_bid_dollars: YES bid as a dollar string or None.
        price_level_structure (str): Tick regime name, e.g. "linear_cent",
            "tapered_deci_cent", "deci_cent". "" if absent. Read by
            tick_size_for_price(), which trader.py uses to cap V2 order prices.
        price_ranges (list[PriceRange] | None): Parsed tick-size bands (see
            _parse_price_ranges), or None when unknown/unparseable/absent.
            Also read by tick_size_for_price() — the authoritative grid.
        exchange_index (int): The exchange shard this market lives on (see
            _shard_index). Market data is cross-shard, so every shard's
            markets are ingested and tagged with this. Each order is sent to
            its own market's shard (see trader._build_no_order_v2).
            DEFAULT_EXCHANGE_INDEX when the payload omits the field.
        _event_title (str): Parent event title attached for pair_key grouping.
        _event_fee_override (float | None | str): The fee multiplier override
            its event sets (event_fee_override): None for none, and
            EVENT_FEE_OVERRIDE_UNKNOWN (the default, for a market not built
            from an event read in full) charges the full fee.
        _fee_multiplier (float): The fee multiplier the market is listed at
            (listed_fee_multiplier: its event's override, else its series' in
            Kalshi's /series listing, historical.load_series_fee_multipliers),
            set by main._attach_fee_multipliers; 1.0, the full fee, for a series
            the listing does not give one for, an event override not known,
            and until it is set. Read only
            through market_fee_multiplier (leg_fee_multipliers), which charges
            it only when config.CONFIRMED_FEE_MULTIPLIERS holds it.
    """
    ticker: str
    event_ticker: str
    title: str
    subtitle: str
    status: str
    close_time: Any
    yes_ask_dollars: Any = None
    no_ask_dollars: Any = None
    yes_bid_dollars: Any = None
    price_level_structure: str = ""
    price_ranges: Any = None  # list[PriceRange] | None — None = unknown
    exchange_index: int = DEFAULT_EXCHANGE_INDEX
    _event_title: str = field(default="")
    # The event's fee override as read; unknown (the full fee) by default
    _event_fee_override: Any = field(default=EVENT_FEE_OVERRIDE_UNKNOWN)
    # main._attach_fee_multipliers sets it; 1.0 (the full fee) until then
    _fee_multiplier: float = field(default=1.0)


def _market_from_dict(m: dict, event_title: str, *,
                      event_fee_override: Any = EVENT_FEE_OVERRIDE_UNKNOWN) -> ApiMarket:
    """
    Build an ApiMarket from one raw market JSON dict.

    Missing fields become the same falsy defaults the SDK model would have
    produced (None for prices, "" for strings) so downstream filters behave
    identically. close_time is parsed with datetime.fromisoformat, which
    handles the API's trailing-"Z" UTC format on Python >= 3.11.

    Args:
        m (dict): One market from a raw market or event reply.
        event_title (str): Parent event's title, attached as _event_title.
        event_fee_override (Any): Keyword-only. The parent event's fee
            override (event_fee_override), attached as _event_fee_override;
            EVENT_FEE_OVERRIDE_UNKNOWN (the default) when the caller did not
            read the event in full.

    Returns:
        ApiMarket: Parsed market ready for the pair-detection pipeline.
    """
    close_dt = None
    if m.get("close_time"):
        try:
            close_dt = datetime.fromisoformat(m["close_time"])
        except (ValueError, TypeError):
            close_dt = None
    return ApiMarket(
        ticker=m.get("ticker") or "",
        event_ticker=m.get("event_ticker") or "",
        title=m.get("title") or "",
        # The API dropped `subtitle` from market payloads (2026-08 drift);
        # yes_sub_title carries the same intra-title outcome label (e.g. the
        # option name in a multi-choice event) and is the outcome
        # discriminator the time-series grouping key depends on
        # (time_series_group_key). no_sub_title is deliberately NOT used — it
        # is the negated phrasing and would yield asymmetric keys.
        subtitle=m.get("subtitle") or m.get("yes_sub_title") or "",
        status=m.get("status") or "",
        close_time=close_dt,
        yes_ask_dollars=m.get("yes_ask_dollars"),
        no_ask_dollars=m.get("no_ask_dollars"),
        yes_bid_dollars=m.get("yes_bid_dollars"),
        price_level_structure=m.get("price_level_structure") or "",
        price_ranges=_parse_price_ranges(m.get("price_ranges")),
        # Tag the shard, never filter on it: order routing and the collateral
        # planner read it later
        exchange_index=_shard_index(m),
        _event_title=event_title,
        _event_fee_override=event_fee_override,
    )


def _error_text(exc: BaseException) -> str:
    """
    Describe a failed request in one short line.

    The type plus the HTTP status and reason, or else the message's first
    line. Never the whole message, which for an exchange error lists every
    response header.

    Args:
        exc (BaseException): The error to describe.

    Returns:
        str: One line of at most 160 characters, such as
            "NotFoundException (HTTP 404 Not Found)".
    """
    name = type(exc).__name__
    try:
        status = getattr(exc, "status", None)
        if status is not None:
            reason = getattr(exc, "reason", None)
            detail = f"HTTP {status} {reason}" if reason else f"HTTP {status}"
            return f"{name} ({detail})"[:160]
        lines = str(exc).strip().splitlines()
        first = lines[0].strip() if lines else ""
        return f"{name}: {first}"[:160] if first else name
    except Exception:
        # A broken error object still gets named
        return name


def _fetch_held_market(client: Any, ticker: str, event_titles: dict, *,
                       noun: str = "held market") -> ApiMarket | None:
    """
    Ask the exchange for one held market and its event's title.

    The event title is part of the question label, so without it the label
    would not match the market's ladder-mates. `event_titles` is a memo of
    each looked-up event's title, which a caller keeps across its lookups
    (resolve_held_ladders keeps one for each call; seller.plan_sales and
    seller.plan_trims each keep one for each call, in seller._Reads, and pass
    it through market_for_labels): the first lookup of an event reads the
    event and stores its title there, and a later lookup of another market of
    that event reads the title from it, with no second event request.

    Args:
        client (Any): An authenticated Kalshi client.
        ticker (str): The held market's ticker.
        event_titles (dict): Each looked-up event's title (a str), by event
            ticker; a lookup of an event not in it adds that event's title.
        noun (str): Keyword-only. What the failure lines call the market:
            "held market", or "market" for one that may no longer be held.

    Returns:
        ApiMarket | None: The market, or None if it or its event can't be read.
    """
    try:
        # Raw, retried read
        data = api_call_with_retry(
            fetch_json_page, client.get_market_without_preload_content, ticker=ticker
        )
        raw = data.get("market") if isinstance(data, dict) else None
        if not isinstance(raw, dict):
            logging.warning("Could not look up %s %s: the reply had no market", noun, ticker)
            return None
        event_ticker = raw.get("event_ticker")
        if not isinstance(event_ticker, str) or not event_ticker:
            logging.warning("Could not look up %s %s: it has no event ticker", noun, ticker)
            return None
        if event_ticker not in event_titles:
            ev_data = api_call_with_retry(
                fetch_json_page, client.get_event_without_preload_content,
                event_ticker=event_ticker,
            )
            event = ev_data.get("event") if isinstance(ev_data, dict) else None
            if not isinstance(event, dict):
                logging.warning("Could not look up %s %s: the reply for its event "
                                "%s had no event", noun, ticker, event_ticker)
                return None
            # A title-less event reads as "", as in the market list
            event_titles[event_ticker] = event.get("title") or ""
        title = event_titles[event_ticker]
        # Parsed like the market list, so its labels match its ladder-mates'.
        # Its event fee override stays unknown (the full fee): a market
        # looked up outside the run's list is never charged a reduced fee
        return _market_from_dict(raw, title)
    except Exception as exc:
        logging.warning("Could not look up %s %s: %s", noun, ticker, _error_text(exc))
        return None


def market_for_labels(client: Any, ticker: Any, markets_by_ticker: dict,
                      event_titles: dict) -> ApiMarket | None:
    """
    Find a market by ticker: in this run's market list, else from the exchange.

    seller.plan_sales and seller.plan_trims get a paid-out market's ladder
    labels through it. A market missing from the list is looked up as
    resolve_held_ladders looks up a held market (event title included), so its
    labels match its ladder-mates'.

    Args:
        client (Any): An authenticated Kalshi client.
        ticker (Any): The market's ticker; anything but a non-empty string
            names no market.
        markets_by_ticker (dict): This run's markets by ticker, before held ones are removed.
        event_titles (dict): Each looked-up event's title (a str), by event
            ticker; a lookup adds to it. One memo serves every call a caller
            makes, so two markets of one event cost one event request.

    Returns:
        ApiMarket | None: The market, or None when the ticker names none or
            the lookup fails (one WARNING says why).
    """
    if not isinstance(ticker, str) or not ticker:
        return None
    market = markets_by_ticker.get(ticker)
    if market is not None:
        return market
    return _fetch_held_market(client, ticker, event_titles, noun="market")


def resolve_held_ladders(client: Any, markets: list, held_tickers: set, *,
                         labels_out: dict | None = None) -> frozenset | None:
    """
    Return the ladder labels of every market we currently hold.

    Reads this run's market list, and asks the exchange about any held
    market missing from it (one closed but not yet paid out, say). Those
    lookups share one memo of each looked-up event's title, so two held
    markets of one event cost one event request. Returns None if a held
    market can't be identified: the caller must then make no time-series
    trade.

    Args:
        client (Any): An authenticated Kalshi client.
        markets (list): This run's markets, before held ones are removed.
        held_tickers (set): Tickers the account holds a position in.
        labels_out (dict | None): Keyword-only. When given, filled with
            ticker -> that held market's ladder labels as each is identified,
            so held_pairs can join the held markets without looking them up
            again. Incomplete when None is returned.

    Returns:
        frozenset | None: Every held market's labels, or None if one is unknown.
    """
    by_ticker = {m.ticker: m for m in markets}
    # Each looked-up event's title, by event ticker, shared by this call's lookups
    event_titles: dict = {}
    keys: set = set()
    looked_up = 0
    for ticker in sorted(held_tickers, key=str):
        market = None
        if isinstance(ticker, str) and ticker:
            market = by_ticker.get(ticker)
            if market is None:
                market = _fetch_held_market(client, ticker, event_titles)
                looked_up += 1
        if market is None:
            # Stop at the first: the answer is already None
            logging.error(
                "Could not look up held market %r, so no time-series trade will be "
                "made this run (%d held market(s) in all)", ticker, len(held_tickers))
            return None
        labels = market_ladder_keys(market)
        if labels_out is not None:
            labels_out[ticker] = labels
        keys |= labels
    logging.info(
        "Open ladder exposure: %d held market(s) in %d event(s), asking %d question(s) "
        "(%d looked up because this run's market list did not have them)",
        len(held_tickers), sum(k[0] == "event" for k in keys),
        sum(k[0] == "question" for k in keys), looked_up)
    return frozenset(keys)


def _held_leg_worth(position: HeldPosition, side: str, market: Any) -> float:
    """
    Return what one held market's contracts are worth at today's prices, in dollars.

    The contracts times the ask of the side held there (yes_ask_dollars for
    YES, no_ask_dollars for NO): the price an add-on pays for more of the
    same contracts, so the old and new ones are counted alike. When the
    market is not in this run's market list, or its ask is missing, not a
    number, or not strictly between 0 and 1, the contracts count at what they
    cost instead (the listing's exposure, fees left out).

    Args:
        position (HeldPosition): One market of a held pair; its count and
            exposure are readable (held_pairs checks both).
        side (str): The side held there, "yes" or "no".
        market (Any): The market from this run's market list, or None when
            the list does not have it.

    Returns:
        float: The worth in dollars.
    """
    # The ask of the side held, when it is a usable price
    price = listed_ask(market, side)
    if price is not None:
        return abs(position.count) * price
    return position.exposure_dollars


def listed_ask(market: Any, side: str) -> float | None:
    """
    Return one side's ask on a market as this run's market list shows it, in dollars.

    The price of buying more of that side: yes_ask_dollars for YES,
    no_ask_dollars for NO. The one reading of a held market's ask now:
    _held_leg_worth values a held market at it, and seller.plan_add_ons reads
    a held pair's price now from it.

    Args:
        market (Any): The market from this run's market list, or None when
            the list does not have it.
        side (str): "yes" or "no".

    Returns:
        float | None: The ask; None when the market is None, or its ask is
            missing, not a number, or not strictly between 0 and 1 (0 or 1
            is a settled market).
    """
    raw = getattr(market, f"{side}_ask_dollars", None) if market is not None else None
    # The test every quote read from the market list gets
    return _unit_quote(raw)


def held_pairs(positions: dict, labels_by_ticker: dict, markets_by_ticker: dict, *,
               log: bool = True) -> dict:
    """
    Find what a run may add to: exact held pairs, and lone legs whose partner has paid out.

    Held markets are joined when they share a ladder label (resolve_held_ladders'
    labels: a shared event or question, see ladder_keys). Two shapes are
    returned as a HeldPair:

    - A group of exactly two whose counts have opposite signs and equal size
      is an exact pair.
    - A group of one is a lone leg: a held market alone on its ladder, most
      often the later leg of a pair whose earlier leg has paid out (and so
      left the positions listing). A run may pair it with a market the
      account does not hold, buying the side held on it.

    Both need the exposure and fees of every held market in them to be
    readable, and an exposure of at least the finest price times the count.
    Every other shape is never added to and stays blocked as any held market
    is: three or more held markets on one ladder, unequal counts (after a
    partial unwind), one side held twice, an unreadable count or cost. Each
    is valued at today's prices (_held_leg_worth): each market's contracts at
    the ask of the side held there, or at their exposure when the market has
    no usable ask this run. Its stake, what sizing subtracts, is that worth
    plus the fees paid on its held markets (HeldPair.stake_dollars); a lone
    leg's stake is that one market's alone, since its partner's payout is
    already cash.

    The ladder of every held market must be known. When any held market is
    missing from labels_by_ticker, or has no labels, nothing is returned: a
    market whose ladder is unknown could sit on the same ladder, and adding
    there would stack a trade beside it (fails closed).

    Args:
        positions (dict): get_held_positions' result, ticker -> HeldPosition.
        labels_by_ticker (dict): ticker -> ladder labels for every held market
            (resolve_held_ladders' labels_out, after it returned labels).
        markets_by_ticker (dict): ticker -> market for this run's whole market
            list, read before held markets are dropped from it; supplies
            each held market's ask.
        log (bool): Keyword-only. Whether to log what was found (default
            True); seller.plan_sales, reading the positions it may sell, passes False.

    Returns:
        dict: frozenset of the held tickers (two for an exact pair, one for a
            lone leg) -> HeldPair; empty when nothing qualifies or a held
            market's ladder is unknown.
    """
    # A held market with no known ladder could share one with a pair, so no
    # pair can be shown to be alone on its ladder
    if any(not labels_by_ticker.get(ticker) for ticker in positions):
        if log:
            logging.info("Held pairs to add to: none (a held market's ladder is unknown)")
        return {}

    # Union-find over shared labels, in ticker order so the groups are the
    # same on every run
    parent = {ticker: ticker for ticker in positions}

    def root(ticker: str) -> str:
        """
        Return the representative of a ticker's group.

        Args:
            ticker (str): A held ticker.

        Returns:
            str: The ticker that stands for its whole group.
        """
        # Walk up to the group's representative, halving the path as it goes
        while parent[ticker] != ticker:
            parent[ticker] = parent[parent[ticker]]
            ticker = parent[ticker]
        return ticker

    # The first held market seen with each label
    first_with: dict = {}
    for ticker in sorted(positions, key=str):
        for label in labels_by_ticker[ticker]:
            if label in first_with:
                # A label seen before: join this market's group to that market's
                parent[root(ticker)] = root(first_with[label])
            else:
                first_with[label] = ticker
    # The held markets of each group, in ticker order
    groups: dict = defaultdict(list)
    for ticker in sorted(positions, key=str):
        groups[root(ticker)].append(ticker)

    pairs: dict = {}
    for members in groups.values():
        # Two markets can be an exact pair, one a lone leg; more is never added to
        if len(members) not in (1, 2):
            continue
        held = [positions[ticker] for ticker in members]
        # Each held market's exposure and fees, which must all be readable
        costs = tuple(cost for position in held
                      for cost in (position.exposure_dollars, position.fees_dollars))
        # An unreadable count, or an unreadable cost
        if any(position.count is None for position in held) or None in costs:
            continue
        # A held contract costs at least the finest tradeable price, so a
        # smaller exposure cannot be a real cost to size an add-on on (an
        # exposure of "0.00" would let it add its whole share again)
        if any(position.exposure_dollars < MIN_ACTIVE_PRICE_DOLLARS * abs(position.count)
               for position in held):
            continue
        if len(held) == 2:
            a, b = held
            # One YES and one NO, of exactly equal size: 29.99 against 30 is
            # a partial unwind
            if a.count * b.count >= 0 or abs(a.count) != abs(b.count):
                continue
        # The side held on each market: a positive count is YES, a negative NO
        sides = tuple((position.ticker, "yes" if position.count > 0 else "no")
                      for position in held)
        # Each market at today's price of the side held there
        value = sum(_held_leg_worth(position, side, markets_by_ticker.get(position.ticker))
                    for position, (_ticker, side) in zip(held, sides, strict=True))
        # Every fee is readable here (checked above), whatever the asks
        # read, so the stake always counts them
        pairs[frozenset(members)] = HeldPair(
            sides=sides, count=abs(held[0].count), cost_dollars=sum(costs),
            value_dollars=value,
            fees_dollars=sum(position.fees_dollars for position in held),
            labels=frozenset().union(*(labels_by_ticker[ticker] for ticker in members)))

    if not log:
        return pairs
    # Each pair or lone leg, then the counts, zero included
    for key in sorted(pairs, key=sorted):
        pair = pairs[key]
        held_text = " / ".join(f"{side.upper()} {ticker}" for ticker, side in pair.sides)
        if pair.lone:
            logging.info("Held market to add to (its partner has paid out): %s, %g contracts, "
                         "cost $%.2f (fees $%.2f), worth $%.2f at today's prices",
                         held_text, pair.count, pair.cost_dollars, pair.fees_dollars,
                         pair.value_dollars)
        else:
            logging.info("Held pair to add to: %s, %g contracts each, cost $%.2f (fees $%.2f), "
                         "worth $%.2f at today's prices",
                         held_text, pair.count, pair.cost_dollars, pair.fees_dollars,
                         pair.value_dollars)
    lone = sum(1 for pair in pairs.values() if pair.lone)
    logging.info("Held pairs to add to: %d (other held markets, never added to: %d)",
                 len(pairs) - lone,
                 len(positions) - sum(len(pair.sides) for pair in pairs.values()))
    if lone:
        logging.info("Held markets to add to whose partner has paid out: %d", lone)
    return pairs


def _unit_quote(raw: Any) -> float | None:
    """
    Read one quote from the market list as dollars, or None when it is not a usable price.

    The one test of a listed quote: listed_ask (a held market's ask) and
    held_positions_bid_value (its bid) both read through it.

    Args:
        raw (Any): A market's yes_bid_dollars, yes_ask_dollars or no_ask_dollars,
            as listed.

    Returns:
        float | None: The price in dollars; None when it is missing, not a
            number, or not strictly between 0 and 1.
    """
    # A dollar string or a plain number only (Python counts True as the number 1)
    if not isinstance(raw, (str, int, float)) or isinstance(raw, bool):
        return None
    try:
        price = float(raw)
    except (ValueError, OverflowError):
        # Not a number, or an integer too large for a float
        return None
    # 0 or 1 is no quote, and NaN fails both tests
    return price if 0.0 < price < 1.0 else None


def held_positions_bid_value(positions: dict, markets_by_ticker: dict) -> float:
    """
    Return what the held markets would fetch if sold at this run's bids, in dollars.

    Each held market's contracts times the bid for its side, from this run's
    market list (no request is made): yes_bid_dollars for YES held, 1 minus
    yes_ask_dollars for NO held. seller.plan_trims sizes a trim on the larger
    of this and Kalshi's value of the open positions.

    A lower bound: anything it cannot read (a market not listed, a count that
    is not a finite number, a quote not strictly between 0 and 1) counts $0,
    never what the position cost.

    Args:
        positions (dict): get_held_positions' result, ticker -> HeldPosition.
        markets_by_ticker (dict): ticker -> market for this run's whole
            market list, read before held markets are dropped from it.

    Returns:
        float: The total in dollars, 0.0 or more.
    """
    total = 0.0
    for ticker, position in positions.items():
        count = position.count
        # How many contracts are held is not known: count $0
        if (not isinstance(count, (int, float)) or isinstance(count, bool)
                or not math.isfinite(count)):
            continue
        market = markets_by_ticker.get(ticker)
        if market is None:
            continue
        if count > 0:
            # YES held
            bid = _unit_quote(getattr(market, "yes_bid_dollars", None))
        else:
            # NO held: the NO bid is 1 minus the YES ask
            yes_ask = _unit_quote(getattr(market, "yes_ask_dollars", None))
            bid = None if yes_ask is None else 1.0 - yes_ask
        if bid is not None:
            total += abs(count) * bid
    return total


def _stated(market: Any, profile: tuple) -> date | None:
    """
    A market's stated deadline, read as find_time_series_pairs reads a ladder rung's.

    Args:
        market (Any): A market from the market list (.title, .subtitle and
            optionally ._event_title, each read with a "" default).
        profile (tuple): The market's (verdict, spans) from _market_deadline_profile.

    Returns:
        date | None: The last calendar day its deadline includes, or None
            when its wording names no single day (stated_deadline).
    """
    return stated_deadline(profile, getattr(market, "_event_title", "") or "",
                           getattr(market, "title", "") or "",
                           getattr(market, "subtitle", "") or "")


def held_pair_kind(yes_market: Any, no_market: Any) -> tuple[str, Any, Any, int | None] | None:
    """
    Read whether two held markets are a time-series pair, and which is market A.

    The account's positions do not say how a pair was bought, so
    seller.plan_trims reads it back from the markets by
    find_time_series_pairs' own tests. It answers only when the sides held
    are the sides a time-series pair buys (leg_sides): YES on the earlier
    deadline (market A), NO on the later (market B). Anything it cannot show
    is None, never a guess. plan_trims also asks about a lone leg: the held
    market and its paid-out partner (from the run's market list or
    market_for_labels), each on the side it was held.

    Two identically worded markets (same title, subtitle and event title) are
    always None: they state one deadline, and a live run buys no other kind,
    so a held same-title pair is never trimmed (a saved sell level can still
    sell one whole; seller.plan_sales never asks this).

    Both markets need an event ticker: without one, two events cannot be told
    from two rungs of one event, which are ordered by different rules.

    Time-series (find_time_series_pairs' rules): one group key and two
    different cumulative deadlines, then:

    - Two rungs of one event: both stated days read and differ, and the market
      held YES states the earlier one (DR-73).
    - Two events: the market held YES closes strictly first, and stated days
      that both read must differ and agree with the closes, as the finder's
      stated-deadline check (cross_event_deadline_check) demands too. With a
      stated day unread it is narrower than the finder, which then goes by
      the closes alone: the closes must be further apart than the held-pair
      close bound, HELD_PAIR_CLOSE_GAP_SECONDS (one hour; closes_apart), so a
      same-title pair respelled on one market is never read as time-series.

    No price test, no deadline-gap cap (on the closes or on the stated days),
    and TIME_SERIES_SAME_EVENT_LADDERS is
    not read: those decide what may be bought, not what is held. Nor does it
    apply the one-series rule's event-title test (SW-03), so a held pair of
    two events of one series sharing an event title (bought before that
    rule) still reads as time-series and can be trimmed; it is never added
    to, because add-ons go through the finder.

    Args:
        yes_market (Any): The market held YES (for a lone leg, possibly its
            paid-out partner).
        no_market (Any): The market held NO (for a lone leg, possibly its
            paid-out partner).

    Returns:
        tuple[str, Any, Any, int | None] | None: (pair type, market A, market
            B, stated days), the type always "time_series". The stated days
            are the days between the two deadlines the wording states for
            two rungs of one event, as the finder writes them on a pair to
            buy (CandidatePair.stated_gap_days), and None for two events,
            whose days are counted from their closes (held_pair_gap_days).
            None when the two cannot be shown to be a time-series pair held
            that way round, and for two identically worded markets.
    """
    by_side = {"yes": yes_market, "no": no_market}
    # Both event tickers must be known
    if not all(isinstance(market.event_ticker, str) and market.event_ticker
               for market in (yes_market, no_market)):
        return None
    same_event = yes_market.event_ticker == no_market.event_ticker
    if _identical_wording(yes_market, no_market):
        # Identical wording states one deadline, so it is never a time-series
        # pair, and the bot trades no other kind: never trimmed
        return None

    # One question at two cumulative deadlines: the finder's group key first
    keys = [time_series_group_key(pair_key(market), getattr(market, "subtitle", "") or "")
            for market in (yes_market, no_market)]
    if not keys[0] or keys[0] != keys[1]:
        return None
    side_a, side_b = leg_sides("time_series")
    market_a, market_b = by_side[side_a], by_side[side_b]
    profile_a = _market_deadline_profile(market_a)
    profile_b = _market_deadline_profile(market_b)
    if not cumulative_deadline_pair(profile_a, profile_b):
        return None
    # (swap, gap) when both stated days read and differ (swap: B states the
    # earlier day); SAME_DAY for one day; None when either cannot be read
    ladder = same_event_ladder(_stated(market_a, profile_a), _stated(market_b, profile_b))
    if same_event:
        # One event's rungs are ordered on their stated deadlines alone (DR-73)
        if ladder is None or ladder is SAME_DAY or ladder[0]:
            return None
        return "time_series", market_a, market_b, ladder[1]
    # Across events: stated days that both read must differ, A's the earlier
    if ladder is SAME_DAY or (ladder is not None and ladder[0]):
        return None
    # A stated day unread and closes within the held-pair close bound of each
    # other: this could be a same-title pair respelled on one market
    if ladder is None and not _closes_apart(market_a, market_b):
        return None
    close_a = getattr(market_a, "close_time", None)
    close_b = getattr(market_b, "close_time", None)
    # Two comparable close times, A strictly first
    if (not isinstance(close_a, datetime) or not isinstance(close_b, datetime)
            or (close_a.utcoffset() is None) != (close_b.utcoffset() is None)
            or not close_a < close_b):
        return None
    return "time_series", market_a, market_b, None


def markets_by_question(markets: Iterable[Any]) -> dict[str, list]:
    """
    Group markets by the question they ask, whatever deadline each one states.

    The groups are the ones find_time_series_pairs pairs inside
    (time_series_group_key), for same_question_later to look a market up in.

    Args:
        markets (Iterable[Any]): The run's markets.

    Returns:
        dict[str, list]: Each group's key to its markets, in the order given.
            A market whose titles hold nothing but a date is in none.
    """
    groups: dict[str, list] = {}
    for market in markets:
        key = time_series_group_key(pair_key(market), getattr(market, "subtitle", "") or "")
        if key:
            groups.setdefault(key, []).append(market)
    return groups


def same_question_later(market: Any, by_question: Mapping[str, list]) -> list[tuple[Any, date]]:
    """
    Find the markets asking one market's question at a later deadline.

    Live model scoring asks it for a pair's contract B, to compare the pair's
    price gap with the days after B's deadline (model_live.build_row,
    pair_features' gap_over_neighbour_pace). The answer must be the contracts
    the pair database holds for the same B (pair_db._later_deadlines): those B
    makes a pair with as the earlier contract. So it applies the wording tests
    backtester._extract_pairs applies to such a pair, and no price test: two
    different "by <date>" deadlines, both stated days read, the other one
    later by at most MAX_DEADLINE_GAP_DAYS days, never two events of one
    series that share an event title, and two deadlines of one event only
    while TIME_SERIES_SAME_EVENT_LADDERS is on.

    Args:
        market (Any): The market (contract B).
        by_question (Mapping[str, list]): The run's markets
            (markets_by_question).

    Returns:
        list[tuple[Any, date]]: Each such market with its stated deadline,
            nearest deadline first, then by ticker; [] when there is none.
    """
    key = time_series_group_key(pair_key(market), getattr(market, "subtitle", "") or "")
    profile = _market_deadline_profile(market)
    deadline = _stated(market, profile)
    later = []
    for other in by_question.get(key, ()):
        if other.ticker == market.ticker or _identical_wording(market, other):
            continue
        other_profile = _market_deadline_profile(other)
        if not cumulative_deadline_pair(profile, other_profile):
            continue
        other_deadline = _stated(other, other_profile)
        # (whether the other states the earlier day, the days between them);
        # SAME_DAY for one day; None when either day cannot be read
        order = same_event_ladder(deadline, other_deadline)
        if order is None or order is SAME_DAY or order[0] or order[1] > MAX_DEADLINE_GAP_DAYS:
            continue
        if other.event_ticker == market.event_ticker:
            if not TIME_SERIES_SAME_EVENT_LADDERS or not market.event_ticker:
                continue
        elif _same_series(market, other) and _same_event_title(market, other):
            continue
        later.append((other, other_deadline))
    later.sort(key=lambda found: (found[1], found[0].ticker))
    return later


def closed_on_its_deadline(closed: datetime, deadline: date) -> bool:
    """
    Say whether a contract that has paid out closed when its wording said it would.

    A contract can close before its deadline, when the event happens first.
    Its closing time then says nothing about how far its deadline is from
    another contract's. The one test, for a live trim (held_pair_gap_days)
    and the backtest's (backtester._lone_gap_days) alike.

    Args:
        closed (datetime): When it closed; read in UTC when it has a time zone.
        deadline (date): The last day its wording includes.

    Returns:
        bool: True when the two are at most config.PAID_OUT_CLOSE_MAX_DAYS
            calendar days apart.
    """
    closed_on = (closed if closed.utcoffset() is None else closed.astimezone(UTC)).date()
    return abs((closed_on - deadline).days) <= PAID_OUT_CLOSE_MAX_DAYS


def held_pair_gap_days(market_a: Any, market_b: Any, stated_days: int | None, *,
                       paid_out: Any = None) -> int | None:
    """
    Return the days between a held pair's two deadlines, or None when they cannot be read.

    Counted exactly as when a pair is bought (pair_gap_days, through
    known_gap_days): two rungs of one event by the days their wording states,
    two events by their closing times. seller._trim_one reads it for a pair
    held_pair_kind has just read, and hands it to the one rule for a pair's k
    (config.held_pair_kelly_prob).

    A lone leg's partner has paid out, and a contract can close before its
    deadline (when the event happens first, say). Its closing time then says
    nothing about how far apart the two deadlines are, so for two events the
    closes count only when the partner closed within
    config.PAID_OUT_CLOSE_MAX_DAYS calendar days (read in UTC) of the
    deadline its wording states; otherwise, or when that wording names no
    single day, the days are not known. For two rungs of one event the
    stated days are enough.

    Args:
        market_a (Any): Market A, the earlier deadline (for a lone leg, the
            paid-out partner), from held_pair_kind.
        market_b (Any): Market B, the later deadline, from held_pair_kind.
        stated_days (int | None): held_pair_kind's fourth item: the stated
            days for two rungs of one event, None for two events.
        paid_out (Any): Keyword-only. The partner that has paid out, for a
            lone leg; None (the default) while both markets are open.

    Returns:
        int | None: The whole days, 0 or more; None when they cannot be read.
    """
    if stated_days is None and paid_out is not None:
        closed = getattr(paid_out, "close_time", None)
        # The deadline its wording states, read as the finder reads a rung's
        deadline = _stated(paid_out, _market_deadline_profile(paid_out))
        if not isinstance(closed, datetime) or deadline is None:
            return None
        if not closed_on_its_deadline(closed, deadline):
            return None
    # The one count of a pair's days, handed what it reads of a pair
    return known_gap_days(SimpleNamespace(market_a=market_a, market_b=market_b,
                                          stated_gap_days=stated_days))


def _shard_index(m: dict) -> int:
    """
    Read the exchange shard a raw market dict lives on, fail-safe.

    Kalshi partitions the exchange into parallel instances keyed by an integer
    `exchange_index` on every market payload. Market-data endpoints are
    cross-shard (they return every shard's markets, tagged), so this is purely
    a labelling read — it never decides whether a market is kept.

    A missing, null, or unparseable value is reported as DEFAULT_EXCHANGE_INDEX
    rather than raising: absence of the field is the pre-sharding / sandbox
    shape and must never crash ingest. The check is deliberately explicit
    (`is None`, then a guarded `int()`) rather than the falsy idiom
    `int(m.get(...) or DEFAULT_EXCHANGE_INDEX)` — that idiom would conflate an
    explicitly declared shard 0 with a missing field, which is harmless only
    while DEFAULT_EXCHANGE_INDEX is itself 0 and silently wrong the day it
    changes to a non-zero shard.

    Args:
        m (dict): One raw market JSON dict from an events-endpoint payload.

    Returns:
        int: The market's exchange shard index, or DEFAULT_EXCHANGE_INDEX when
            the field is absent, null, or unparseable.
    """
    raw = m.get("exchange_index")
    if raw is None:
        return DEFAULT_EXCHANGE_INDEX
    try:
        return int(raw)
    except (TypeError, ValueError):
        return DEFAULT_EXCHANGE_INDEX


def _status_flag(raw: Any) -> bool | None:
    """
    Normalise one /exchange/status boolean flag, tolerating JSON re-typing.

    fetch_shard_statuses() is the only producer of these status dicts, so this
    is the single place where a re-typed flag can be given back its real
    meaning: a bare bool() of the raw payload value reads the drifted string
    "false" as True, which silently un-halts a shard the exchange has halted
    and lets a collateral POST reach a shard whose transfers are disabled
    (TS-04b).

    The resolution order is: a real bool; the conventional numeric spellings
    0 and 1; then, for strings, the closed token sets in config
    (EXCHANGE_FLAG_NULL_TOKENS / _FALSE_TOKENS / _TRUE_TOKENS, stripped and
    lower-cased). Anything left is UNRECOGNISED and resolves by its truthiness
    in the one direction that cannot break a correct reading: a FALSY
    unrecognised value (0.0, "", [], {}) keeps the False that bool() already
    gave it, because turning that into "unknown" would un-drop a halted shard;
    a TRUTHY unrecognised value (2, "maybe", [1]) becomes None, which every
    trading_active consumer already treats exactly as it treated True (the
    shard stays in the ingest) and which makes the ENABLING flags — stored as
    `_status_flag(...) is True` — fail closed rather than move money on a
    value nobody can read.

    An absent, null or stringified-null flag returns None for the same reason:
    it is unknown, never halted. The caller decides what unknown means for
    each flag (keep the shard for trading_active per TS-04; refuse to move
    money for intra_exchange_transfers_active).

    Args:
        raw (Any): The value as it arrived in the JSON payload, or None when
            the key was absent.

    Returns:
        bool | None: The flag's boolean meaning, or None when it is unknown
            (absent, null, a stringified null, or an unrecognised truthy
            value).

    Raises:
        Nothing. Every input shape, including lists and dicts, resolves to a
        bool or None.
    """
    if raw is None:
        return None
    # Real bools pass through untouched.
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)) and raw in (0, 1):
        # 0/1 are the other conventional JSON spelling of a wire boolean, and
        # this branch gives them exactly the reading bool() already gave them.
        # Without it, 1 would fall through to the unrecognised-truthy rule
        # below and read as unknown, which would make the enabling flags
        # (which demand `is True`) refuse every transfer under an int retyping.
        return bool(raw)
    if isinstance(raw, str):
        token = raw.strip().lower()
        if token in EXCHANGE_FLAG_NULL_TOKENS:
            # A stringified null carries no more information than an absent
            # key, so it resolves the same way: unknown, never halted.
            return None
        if token in EXCHANGE_FLAG_FALSE_TOKENS:
            return False
        if token in EXCHANGE_FLAG_TRUE_TOKENS:
            return True
    # Unrecognised. Falsy keeps the pre-existing bool() reading (un-dropping a
    # halted shard is the one change this must never make); truthy is unknown.
    return False if not raw else None


def _drift_repr(value: Any) -> str:
    """
    Render a drifted flag value for a log line, with a bounded length.

    The value is whatever the API sent, so an unbounded repr() of (for
    instance) a large array would emit a multi-KB line on every run — the
    per-line log bloat TS-02 removed from the candlestick and event-title
    paths.

    Args:
        value (Any): The raw payload value to render.

    Returns:
        str: repr(value), truncated to config.EXCHANGE_FLAG_DRIFT_REPR_MAX_CHARS
            characters with a "(truncated)" marker appended when it was longer.
    """
    text = repr(value)
    if len(text) > EXCHANGE_FLAG_DRIFT_REPR_MAX_CHARS:
        return text[:EXCHANGE_FLAG_DRIFT_REPR_MAX_CHARS] + "…(truncated)"
    return text


def fetch_shard_statuses(client: Any) -> dict | None:
    """
    Read the per-exchange-shard status breakdown from GET /exchange/status.

    Kalshi's sharded exchange reports one status record per shard under
    `exchange_index_statuses`. The pinned SDK's ExchangeStatus pydantic model
    silently DROPS that field (its config ignores extras), so this reads the
    raw body through the `*_without_preload_content` variant instead — the
    same raw-read pattern the events/orders/positions/balance calls already
    use for drift reasons.

    The field is documented as "absent when the per-index breakdown is
    unavailable" — the sandbox and pre-sharding shape. That case, a malformed
    payload, and ANY exception (including the HTTP call itself failing) all
    return None, meaning "assume single-shard semantics". This is deliberately
    fail-soft: an exchange-status hiccup must degrade to the pre-sharding
    behaviour, never abort a scan.

    `trading_active` is deliberately TRI-STATE on the parsed result: True,
    False, or None when the payload carried no such key at all. An absent
    field is "unknown", never "halted" — normalising it to False would mark
    every shard inactive and empty the entire ingest while the exchange is
    open (TS-04), the same fail-safe policy _shard_index applies to a missing
    exchange_index. Only a False halts a shard.

    Every flag here is read through _status_flag(), not bool(): a wire boolean
    that drifts into its string form ("false") is TRUTHY in Python, so the
    bare coercion read a halted shard as open and an un-transferable shard as
    movable (TS-04b). The three flags then differ in what UNKNOWN means, which
    is why the last step is not uniform: `trading_active` stores the tri-state
    verdict as-is, so unknown keeps the shard in the ingest (TS-04), while
    `exchange_active` and `intra_exchange_transfers_active` store
    `_status_flag(...) is True`, so anything but a recognised true — absent,
    null, false, or unreadable — is stored as False. Not moving money is the
    safe direction, and for an absent flag it is also exactly what the
    previous bool() coercion did.

    Args:
        client (Any): An authenticated KalshiClient produced by
            auth.build_client().

    Returns:
        dict | None: Mapping of exchange_index (int) -> {"trading_active":
            bool | None, "exchange_active": bool,
            "intra_exchange_transfers_active": bool, "description": str}.
            `trading_active` is None when the field was absent, null or
            unreadable; the other two flags are True only when the payload
            affirmatively said so. Malformed entries are skipped. None when
            the breakdown is unavailable or anything at all went wrong.
    """
    try:
        # Read-only GET, so api_call_with_retry's 429/5xx backoff is correct
        # here (the no-retry rule applies only to order submission).
        data = api_call_with_retry(
            fetch_json_page, client.get_exchange_status_without_preload_content
        )
        raw = data.get("exchange_index_statuses")
        if not isinstance(raw, list):
            logging.info(
                "per-shard exchange status unavailable — assuming single-shard semantics"
            )
            return None
        statuses: dict = {}
        unknown_active = 0
        drifted: list = []
        for entry in raw:
            try:
                # A non-dict entry raises AttributeError on .get; a missing or
                # non-numeric exchange_index raises TypeError/ValueError. One
                # malformed record must not discard the well-formed ones.
                idx = int(entry.get("exchange_index"))
            except (AttributeError, TypeError, ValueError):
                continue
            # ABSENT is not FALSE. A renamed or dropped field (the documented
            # API-drift class that already hit markets, positions, orders,
            # events and balance) must read as "unknown" and KEEP the shard —
            # normalising it to False empties the entire ingest at exit 0
            # (TS-04). Same fail-safe policy as _shard_index for a missing
            # exchange_index. Only a False halts a shard. A RE-TYPED field is
            # a different case: it still carries a meaning, and _status_flag
            # recovers it rather than bool()-coercing a drifted "false" (which
            # is truthy in Python) into an open shard (TS-04b).
            raw_ta = entry.get("trading_active")
            raw_ea = entry.get("exchange_active")
            raw_tx = entry.get("intra_exchange_transfers_active")
            ta = _status_flag(raw_ta)
            # Counted on the RAW value, not on `ta`: this warning says the key
            # was absent, and a key that is present but unreadable is named
            # individually by the drift warning below instead.
            if raw_ta is None:
                unknown_active += 1
            # `is True` makes unknown fail CLOSED on these two: only a
            # recognised true enables them. For an absent flag that matches
            # the previous bool() reading exactly; for an unreadable one it
            # refuses to move money on a value nobody can interpret.
            ea = _status_flag(raw_ea) is True
            # Read by trader.ensure_shard_collateral() to refuse moving funds
            # to or from a shard where transfers are disabled.
            tx = _status_flag(raw_tx) is True
            for name, raw_value, resolved in (
                ("trading_active", raw_ta, ta),
                ("intra_exchange_transfers_active", raw_tx, tx),
                ("exchange_active", raw_ea, ea),
            ):
                if raw_value is not None and not isinstance(raw_value, bool):
                    # Name the shard, the flag and the (length-bounded) raw
                    # value: a merged count says drift happened but not where,
                    # which is not actionable.
                    drifted.append(
                        f"shard {idx} {name}={_drift_repr(raw_value)} -> {resolved}"
                    )
            statuses[idx] = {
                "trading_active": ta,
                "exchange_active": ea,
                "intra_exchange_transfers_active": tx,
                "description": entry.get("description") or "",
            }
        if drifted:
            # Separate from the unknown-flag counter below: a re-typed flag
            # was READ (and may have just halted a shard), where an absent one
            # was not. Summary line, silent when nothing drifted.
            logging.warning(
                "Exchange status: non-boolean flag value(s) — API drift, read as: %s",
                "; ".join(drifted),
            )
        if unknown_active:
            # Summary WARNING, silent at zero — the drift signal an operator
            # needs, without one line per shard per run.
            logging.warning(
                "Exchange status: %d shard(s) carry no trading_active flag — "
                "treated as tradeable (unknown, not halted)",
                unknown_active,
            )
        if not statuses:
            # An empty list (or one with no parseable entries) is the same
            # "breakdown unavailable" shape as an absent field — returning {}
            # instead of None would falsely CRITICAL every ingested shard in
            # check_shard_coverage and block every collateral transfer.
            logging.info(
                "per-shard exchange status empty — assuming single-shard semantics"
            )
            return None
        return statuses
    except Exception as exc:
        logging.info(
            "per-shard exchange status unavailable — assuming single-shard "
            "semantics (%s)", exc,
        )
        return None


def inactive_shard_indexes(shard_statuses: dict | None) -> set:
    """
    Derive the shards ingest must drop from a fetch_shard_statuses() result.

    The single definition of "trading-inactive" for BOTH run modes — main.py's
    dev and prod paths call this rather than each keeping its own comprehension,
    so the two can never silently disagree about which shards a run scans.

    Args:
        shard_statuses (dict | None): Return value of fetch_shard_statuses().
            None (breakdown unavailable) means no shard is known inactive.

    Returns:
        set: exchange_index values whose trading_active flag is False — a real
            bool by this point, since fetch_shard_statuses normalises a
            re-typed "false" into one (TS-04b). None (flag absent or
            unreadable, TS-04) and True both keep the shard — unknown is not
            halted, and must never empty the ingest.
    """
    return {
        idx for idx, st in (shard_statuses or {}).items()
        if st.get("trading_active") is False
    }


def unread_combo_shards(shard_statuses: dict | None, market_shards: set) -> set:
    """
    Name the shards this run left unread on purpose because they hold only combos.

    While INCLUDE_MVE_MARKETS is off, the live fetch does not read combo
    markets, so the shard the exchange keeps for them (its description is
    COMBO_SHARD_DESCRIPTION, "Combos") yields no markets, and that is the
    bot's own choice rather than a blind spot. main._log_shard_coverage hands
    the result to check_shard_coverage, which leaves these shards out of its
    check. A combo shard that did yield markets (Kalshi moved ordinary markets
    onto it) was read, so it is checked as usual; a trading-inactive one is
    left to the check's own handling of halted shards, so a halt is still
    reported as one; with INCLUDE_MVE_MARKETS on, nothing is left out. A
    shard is never left out on a guess: any other description, a missing
    one, or a status list that could not be read leaves it checked.

    Args:
        shard_statuses (dict | None): Return value of fetch_shard_statuses().
            None (breakdown unavailable) leaves nothing out.
        market_shards (set): exchange_index values seen among this run's
            ingested markets.

    Returns:
        set: exchange_index values of the combo shards that produced no
            markets, empty while INCLUDE_MVE_MARKETS is on.
    """
    if INCLUDE_MVE_MARKETS:
        return set()
    wanted = COMBO_SHARD_DESCRIPTION.strip().casefold()
    return {
        idx for idx, st in (shard_statuses or {}).items()
        # A trading-inactive shard is reported as one, combos or not
        if st.get("trading_active") is not False
        and idx not in market_shards
        and isinstance(st.get("description"), str)
        and st["description"].strip().casefold() == wanted
    }


def check_shard_coverage(
    advertised: dict | None, market_shards: set, balance_shards: set,
    *, unread_shards: set | frozenset = frozenset(),
) -> tuple:
    """
    Compare the shards /exchange/status advertises against what a run actually
    saw, and classify any mismatch as a real blind spot or an expected gap.

    This is a pure function — no I/O, no logging — so the caller decides how
    loudly to report each problem string; see main._log_shard_coverage for the
    logging split (critical vs warning) this function's two return lists map
    onto directly.

    Severity rationale:
        A shard the exchange advertises as `trading_active=True` but that
        produced zero ingested markets is a genuine coverage gap ONLY when it
        also holds account funds — money sitting on a shard whose order book
        we never scanned is a real blind spot, because a time-series pair on
        that shard could exist and go undetected. When no funds are parked
        there, an empty active shard is business-as-usual
        during the shard rollout — it would be wrong to CRITICAL-alert every
        single week on an expected transient state, so that case is a warning
        instead. The same empty-vs-funded split applies to a market or balance
        shard the exchange doesn't even advertise: markets ingested from an
        unadvertised shard mean the payloads and /exchange/status disagree with
        each other, which is always treated as critical (it signals the two
        data sources are out of sync, independent of money); account funds
        sitting on an unadvertised shard are logged as a warning, since funds
        alone (with no market activity to miss) are an accounting curiosity,
        not a missed trading opportunity. A `trading_active=False` advertised
        shard is never flagged at all — fetch_open_events_with_markets() drops
        its markets deliberately, and that drop already logs its own warning.
        The flag is tri-state (TS-04): only a False is skipped here (a real
        bool by this point — fetch_shard_statuses normalises a re-typed
        "false" into one), because a shard whose flag is unknown (None) is
        still scanned at ingest and must therefore still be audited for
        coverage.

    Args:
        advertised (dict | None): The per-shard status breakdown from
            fetch_shard_statuses(), or None when the breakdown was
            unavailable (sandbox / pre-sharding shape). None makes coverage
            unknowable — this function returns ([], []) unconditionally in
            that case, regardless of what market_shards/balance_shards show,
            because an observed shard with no status data to compare against
            is not actionable.
        market_shards (set): The set of exchange_index values actually seen
            among ingested ApiMarket objects for this run.
        balance_shards (set): The set of exchange_index values holding a
            NONZERO balance. Contract: the caller is responsible for this
            filtering — pass `{s for s, c in shard_balances.items() if c > 0}`
            so a shard with a zero-cent breakdown entry (still "present" in
            the raw balance dict) does not count as fund presence here. This
            function only checks set membership; it has no concept of an
            amount.
        unread_shards (set | frozenset): Keyword-only. Shards the run chose
            not to read, from unread_combo_shards (the combo shard while
            INCLUDE_MVE_MARKETS is off). Left out of the check like a
            trading-inactive shard, whether or not they hold funds: no pair
            the bot can form is on them, their cash still counts toward the
            portfolio value, and a collateral transfer can move it while the
            exchange allows transfers on that shard. Empty (the default)
            leaves nothing out.

    Returns:
        tuple[list, list]: (critical, warnings) — human-readable problem
            strings. ([], []) means full coverage (or status unavailable).
    """
    if advertised is None:
        return [], []

    critical: list = []
    warnings: list = []

    for idx, status in advertised.items():
        if idx in unread_shards:
            # Not read by choice (combo markets); main._log_shard_coverage
            # names it on its own INFO line
            continue
        if status.get("trading_active") is False:
            # Deliberately dropped at ingest; fetch_open_events_with_markets
            # already warns about this — not this function's job to repeat it.
            # False only — including one fetch_shard_statuses recovered from
            # a re-typed "false". An unknown flag (None) leaves the shard in
            # the ingest, so its coverage still has to be audited (TS-04).
            continue
        if idx in market_shards:
            continue
        description = status.get("description") or ""
        if idx in balance_shards:
            critical.append(
                f"advertised active shard {idx} ({description}) produced zero "
                "ingested markets but holds account funds"
            )
        else:
            warnings.append(
                f"advertised active shard {idx} ({description}) produced zero "
                "ingested markets (may be legitimately empty)"
            )

    for idx in market_shards - set(advertised):
        critical.append(
            f"markets ingested from shard {idx} which /exchange/status does "
            "not advertise — payloads and status disagree"
        )

    for idx in balance_shards - set(advertised):
        warnings.append(
            f"account funds on shard {idx} which /exchange/status does not "
            "advertise"
        )

    return critical, warnings


def fetch_open_events_with_markets(
    client: Any, inactive_shards: set | None = None, *,
    drop_never_paired: bool = False,
    always_keep: frozenset | set = frozenset(),
    min_days_to_close: int | None = None,
    now: datetime | None = None,
    excluded: Callable[[Any], bool] | None = None,
    ingest_out: dict | None = None,
) -> list:
    """
    Fetch all open Kalshi markets via the events endpoint (with nested markets).

    Iterates the /events endpoint with `with_nested_markets=True` so each event
    response contains its constituent markets. Each market gets the parent event's
    title attached as a `_event_title` attribute — this is the key change that
    allows MVE (multivariate) markets to be safely scanned: pair-grouping uses
    `event_title + market_title`, so an option label two unrelated events
    share (e.g. "Trump") does not put their markets in one time-series group.

    Uses the SDK's raw-response variants + ApiMarket parsing instead of the
    modeled `get_events` call — the pinned SDK's Market model can no longer
    deserialize live responses (see ApiMarket docstring). Page size must be
    <= 200 (MARKET_PAGE_SIZE): the API returns HTTP 400 for larger limits.

    Combo (MVE) markets are left out by default: `get_events` excludes them by
    API design, and the dedicated multivariate events endpoint is read only
    when `INCLUDE_MVE_MARKETS` is True (it is off; config.py says why: that
    listing is most of a run's time and none of its markets forms a pair).
    The shard holding them then yields no markets, which
    `unread_combo_shards` tells the shard coverage check.

    Both cursor loops are BOUNDED twice over (TS-05): each remembers every
    cursor it has requested, so a keyset that cycles (A, B, A, B, ...) rather
    than repeating consecutively still stops with a warning; and each stops
    unconditionally at SCANNER_MAX_PAGES, which bounds the walk against any
    cursor pathology whether or not it was anticipated. The MVE loop keeps its
    independent MVE_MAX_EMPTY_PAGES productivity bail-out unchanged.

    Markets are TAGGED with their exchange shard, not filtered by it. The
    market-data endpoints are cross-shard, so every shard's bids and asks
    reach the pair pipeline and each ApiMarket carries its own
    `exchange_index` (see _shard_index). The ONLY ingest-time shard exclusion
    is `inactive_shards`: nothing on a shard the exchange itself reports as
    not trading-active can be traded, nor should it be left to linger as a
    stale candidate, so those markets are dropped here. Each order is later
    sent to its own market's shard (the exchange_index in the order body).

    Each market read is also asked never_paired: whether the run could
    never buy it (a YES ask that is not a price from 1 to 99 cents, or, with
    `min_days_to_close` set, a close sooner than that many days after `now`,
    on a market whose close time was read; or, with `excluded` given, a
    market in an excluded category or tag). Those markets, less any in
    `always_keep` (the markets the run holds and, with rebalancing on, the
    ones it has traded, which selling and rebalancing read), are counted on
    one INFO line, and left out of the list only when `drop_never_paired` is
    True, so a run does not keep in memory markets no pair can use. The
    default keeps every market.

    Args:
        client (Any): An authenticated KalshiClient produced by auth.build_client().
        inactive_shards (set | None): Exchange shard indexes to drop at ingest
            because the exchange reports trading_active=false for them.
            None/empty (the default, and what a single-shard exchange yields)
            keeps every market.
        drop_never_paired (bool): Keyword-only. True leaves out the markets
            counted as no pair could use; False (the default) only counts them.
        always_keep (frozenset | set): Keyword-only. Tickers never counted or
            left out, whatever their price or close. Empty by default.
        min_days_to_close (int | None): Keyword-only. The run's "Skip if
            closing within" days; None (the default) tests the price only.
        now (datetime | None): Keyword-only. The moment those days count
            from, taken before the fetch (tz-aware); needed with
            min_days_to_close.
        excluded (Callable[[Any], bool] | None): Keyword-only. The run's test
            of a market in an excluded category or tag (main._market_exclusion);
            None (the default) excludes nothing.
        ingest_out (dict | None): Keyword-only. When given, filled with what
            was read, before anything was left out: "read" (int, the markets
            read on trading shards), "read_shards" (set of their
            exchange_index values) and "never_paired" (int, the markets
            counted as no pair could use).

    Returns:
        list: Flat list of ApiMarket objects for all open markets kept, each
            with `_event_title` set to its parent event's full title (may be
            empty string if the event had no title) and `exchange_index` set
            to its shard. May contain thousands of items.

    Raises:
        ValueError: When min_days_to_close is set and now is missing or has
            no time zone.
    """
    if min_days_to_close is not None and (now is None or now.tzinfo is None):
        raise ValueError("fetch_open_events_with_markets needs a tz-aware now "
                         "when min_days_to_close is set")
    markets: list = []
    # Normalize once so both loops below do a plain set membership test
    inactive = inactive_shards or set()
    # Every market read on a trading shard, by shard, before anything is left
    # out: the shard coverage clue logged below, and ingest_out's counts
    read_by_shard: Counter = Counter()
    # Markets no pair could use (never_paired), less those always kept
    unpairable = 0

    def _take(market: ApiMarket) -> None:
        """
        Count one market read and keep it, unless it is to be left out.

        Args:
            market (ApiMarket): A market read on a trading shard.
        """
        nonlocal unpairable
        read_by_shard[market.exchange_index] += 1
        if market.ticker not in always_keep and never_paired(
                market, min_days_to_close=min_days_to_close, now=now, excluded=excluded):
            unpairable += 1
            if drop_never_paired:
                return
        markets.append(market)
    # Counts markets dropped for living on a trading-inactive shard — shared
    # across both the standard and MVE loops below so the summary warning
    # reflects the whole fetch.
    skipped_shard = 0
    # Standard (non-MVE) events with nested markets
    cursor: str | None = None
    # Every cursor already requested, so a keyset that CYCLES (A, B, A, B, ...)
    # rather than repeating consecutively is still caught — see the guard below.
    seen_cursors: set[str] = set()
    pages = 0
    while True:
        kwargs: dict = {
            "status": "open",
            "limit": MARKET_PAGE_SIZE,
            "with_nested_markets": True,
        }
        # Include cursor for pages after the first to continue pagination
        if cursor:
            kwargs["cursor"] = cursor
        # Raw-response call: bypasses the broken Market model, keeps 429/5xx retry
        data = api_call_with_retry(
            fetch_json_page, client.get_events_without_preload_content, **kwargs
        )
        pages += 1
        for ev in data.get("events") or []:
            ev_title = ev.get("title") or ""
            # The fee multiplier the event sets over its series', if any
            ev_fee_override = event_fee_override(ev)
            for m in ev.get("markets") or []:
                # An "open" event can still nest closed/settled/determined markets
                # (e.g. one option in a multi-choice event already resolved while
                # the event stays open) — status="open" on get_events() filters
                # events, not their nested markets. Same "active" check as the
                # MVE branch below; the 1%-99% price filter downstream catches
                # most stale markets too, but this stops them from being paired
                # (and shown as tradeable candidates) in the first place.
                if (m.get("status") or "") != "active":
                    continue
                # A shard the exchange reports as not trading-active has no
                # live book worth pairing — drop before it becomes a candidate
                if _shard_index(m) in inactive:
                    skipped_shard += 1
                    continue
                # Parse into ApiMarket with the parent event title attached so
                # pair_key()/display_title() can find it
                _take(_market_from_dict(m, ev_title, event_fee_override=ev_fee_override))
        if pages % SCANNER_PROGRESS_LOG_EVERY_PAGES == 0:
            logging.info("Open-events fetch: %d pages, %d markets read so far (%d kept)",
                         pages, sum(read_by_shard.values()), len(markets))
        new_cursor = data.get("cursor")
        # Stuck-cursor guard, widened from "same as the last cursor" to "any
        # cursor already used": the cursor is a keyset position, so a repeat of
        # one we already requested already proves the server isn't advancing —
        # but a keyset that CYCLES with period > 1 never repeats consecutively
        # and used to page forever (TS-05). Same bounded-scan idiom as the
        # MVE_MAX_EMPTY_PAGES bail-out below.
        if new_cursor and (new_cursor == cursor or new_cursor in seen_cursors):
            logging.warning(
                "Open-events fetch: cursor did not advance (repeated) on page %d — "
                "stopping pagination to avoid an infinite loop",
                pages,
            )
            break
        # Hard page cap: bounds the walk against any cursor pathology, named or
        # not — the only unbounded scans left in the ingest path were here.
        # Guarded on new_cursor: a stream that ENDS on page SCANNER_MAX_PAGES
        # was not truncated, and must not claim it was.
        if new_cursor and pages >= SCANNER_MAX_PAGES:
            logging.warning(
                "Open-events fetch: reached SCANNER_MAX_PAGES (%d) — stopping "
                "pagination; raise the constant if the exchange genuinely lists more",
                SCANNER_MAX_PAGES,
            )
            break
        if new_cursor:
            seen_cursors.add(new_cursor)
        cursor = new_cursor
        # A None or empty cursor signals the last page
        if not cursor:
            break

    # Multivariate events — fetched only when MVE inclusion is enabled.
    # The /events endpoint excludes these by API design, so they need their own pull.
    if INCLUDE_MVE_MARKETS:
        cursor = None
        # The MVE listing is effectively unbounded (hundreds of thousands of
        # auto-generated collection events), so the pull bails out after
        # MVE_MAX_EMPTY_PAGES consecutive unproductive pages instead of paging
        # for hours. A page is "productive" only if it contributes at least one
        # ACTIVE nested market — a page can be full of nested markets that are
        # all closed/settled/determined (observed live in sandbox: thousands of
        # such pages in a row), and those must NOT reset the counter, or the
        # bail-out never fires. Pages that contribute active markets reset it.
        empty_pages = 0
        mve_pages = 0
        mve_market_count = 0
        # Independent of empty_pages above: that counter bails on unproductive
        # pages, this set catches a keyset that CYCLES (A, B, A, B, ...) while
        # every page stays productive — see the guard below.
        seen_cursors = set()
        while True:
            kwargs = {"limit": MARKET_PAGE_SIZE, "with_nested_markets": True}
            if cursor:
                kwargs["cursor"] = cursor
            data = api_call_with_retry(
                fetch_json_page,
                client.get_multivariate_events_without_preload_content,
                **kwargs,
            )
            mve_pages += 1
            events = data.get("events") or []
            page_active_count = 0
            for ev in events:
                ev_title = ev.get("title") or ""
                ev_fee_override = event_fee_override(ev)
                for m in ev.get("markets") or []:
                    # Only include markets that are still open — MVE response may
                    # include closed/settled options inside an otherwise-open event.
                    # The API status string for an open market is "active"
                    # (allowed values: initialized/active/closed/settled/determined
                    # — there is no "open" status).
                    if (m.get("status") or "") == "active":
                        # Same trading-inactive shard drop as the standard loop
                        # above — the two share one skip counter
                        if _shard_index(m) in inactive:
                            skipped_shard += 1
                            continue
                        _take(_market_from_dict(
                            m, ev_title, event_fee_override=ev_fee_override))
                        mve_market_count += 1
                        page_active_count += 1
            if mve_pages % SCANNER_PROGRESS_LOG_EVERY_PAGES == 0:
                logging.info(
                    "MVE events fetch: %d pages, %d markets so far", mve_pages, mve_market_count
                )
            if page_active_count == 0:
                empty_pages += 1
                if empty_pages >= MVE_MAX_EMPTY_PAGES:
                    logging.warning(
                        "MVE fetch: %d consecutive pages with no active nested "
                        "markets — stopping the MVE pull early (nested markets "
                        "may still be present but none are active/usable; the "
                        "listing itself is effectively unbounded)",
                        empty_pages,
                    )
                    break
            else:
                empty_pages = 0
            new_cursor = data.get("cursor")
            # Stuck-cursor guard, widened from "same as the last cursor" to
            # "any cursor already used": the cursor is a keyset position, so a
            # repeat of one we already requested proves the server isn't
            # advancing — but a keyset that CYCLES with period > 1 never
            # repeats consecutively and used to page forever (TS-05). Same
            # bounded-scan idiom as the empty-pages bail-out just above, which
            # keeps its own independent counter and reset semantics.
            if new_cursor and (new_cursor == cursor or new_cursor in seen_cursors):
                logging.warning(
                    "MVE events fetch: cursor did not advance (repeated) on page %d — "
                    "stopping pagination to avoid an infinite loop",
                    mve_pages,
                )
                break
            # Hard page cap: bounds the walk against any cursor pathology,
            # named or not, independently of the productivity bail-out above.
            # Guarded on new_cursor: a stream that ENDS on page
            # SCANNER_MAX_PAGES was not truncated, and must not claim it was.
            if new_cursor and mve_pages >= SCANNER_MAX_PAGES:
                logging.warning(
                    "MVE events fetch: reached SCANNER_MAX_PAGES (%d) — stopping "
                    "pagination; raise the constant if the exchange genuinely lists more",
                    SCANNER_MAX_PAGES,
                )
                break
            if new_cursor:
                seen_cursors.add(new_cursor)
            cursor = new_cursor
            if not cursor:
                break

    if skipped_shard:
        logging.warning(
            "Skipped %d markets on trading-inactive exchange shards %s",
            skipped_shard, sorted(inactive),
        )
    # Per-shard ingest counts are the only signal of which shards we actually
    # saw markets on — load-bearing for diagnosing a coverage gap after a
    # market category migrates to a new shard. Always logged, even single-shard.
    # Counted over every market read, so a shard whose markets were all left
    # out still shows as read
    logging.info("Ingested markets by shard: %s", dict(sorted(read_by_shard.items())))
    read = sum(read_by_shard.values())
    logging.info("Markets no pair could use: %d of %d read (%s)", unpairable, read,
                 "left out" if drop_never_paired else "kept this run")
    logging.info("Fetched %d open markets, kept %d (MVE included: %s)",
                 read, len(markets), INCLUDE_MVE_MARKETS)
    if ingest_out is not None:
        ingest_out["read"] = read
        ingest_out["read_shards"] = set(read_by_shard)
        ingest_out["never_paired"] = unpairable
    return markets


def find_time_series_pairs(
    client: Any,
    held_tickers: set | None = None,
    markets: list | None = None,
    inactive_shards: set | None = None,
    *,
    settings: LiveSettings | None = None,
    held_ladders: frozenset = frozenset(),
    add_on_pairs: dict | None = None,
) -> list:
    """
    Find time-series candidate pairs (YES on the earlier contract, NO on the later).

    Grouping strategy: EXACT matching over
    `time_series_group_key(pair_key(m), m.subtitle)` — the date-stripped
    `event_title + market_title` key (see `pair_key`) PLUS the market's outcome
    discriminator. If two contracts differ ONLY in their deadline, stripping
    all date tokens from the combined key yields the exact same string; the
    event-title prefix keeps multivariate option labels (e.g. "Trump" appearing
    in unrelated events) from false-positive pairing, and the subtitle keeps
    two different OUTCOMES — two strikes of one daily price family, two
    temperature bands — out of one group, where the best-pair rule below would
    otherwise have paired the widest mismatch (DR-01).

    A pair is eligible when:
      0. Neither market is on a ladder we already hold (held_ladders; see
         ladder_keys), nor is a market of a held pair in add_on_pairs —
         unless the candidate is exactly that held pair, the same two
         tickers, buying the side already held on each market, or adds to a
         lone held leg in add_on_pairs (its partner paid out): the held
         market bought on its held side, beside a market the account does
         not hold that sits on no held ladder but the leg's own
         (HeldPair.matches, checked last, once a ladder's legs are ordered).
         Checked first, so a refused group can still offer its next best
         pair.
      1. Both markets are actively priced: ask price in [1%, 99%]
      2. Different event_tickers (which rules out an MVE event's multi-choice
         option labels) — UNLESS config.TIME_SERIES_SAME_EVENT_LADDERS is on
         and the two markets are two rungs of ONE event's cumulative deadline
         LADDER (DR-73). Kalshi lists a question's several deadlines as
         separate markets inside a single event, and two such rungs are the
         time-series premise itself. That branch demands a shared NON-EMPTY
         event ticker, wording that is not identical, item 4's cumulative
         verdict, and two deadlines that read to two DIFFERENT calendar dates
         (stated_deadline / same_event_ladder) no more than
         MAX_DEADLINE_GAP_DAYS apart — then orders the legs and tiers the
         pair on those STATED deadlines, never on close_time, and carries the
         gap out on CandidatePair.stated_gap_days. The switch is on by the
         operator's 2026-09-26 decision (it shipped off). With it off every
         same-event candidate is skipped and counted, exactly as every version
         before DR-73 did.
      3. NOT identical wording across two events of one series (the
         one-series rule's first test): when the raw (title, subtitle, event
         title) triple matches on both legs AND the two event tickers resolve
         to one series (_same_series, which collapses every combo (KXMVE*)
         prefix onto one family — DR-55), the deadline lives outside the
         wording entirely, so these are two instances of one recurring
         fixture rather than one question at two deadlines and there is no
         cumulative-deadline premise (DR-02, DR-54). Item 4 would refuse
         identical wording too (it states one deadline, or none); this check
         runs first and names the reason. Such candidates are counted and
         reported once after the loop on their own silent-at-zero INFO line
         (M10); backtester._extract_pairs logs its sweep's count on a line
         that differs only in its parenthesis.
      4. Both legs are CUMULATIVE-deadline markets ("will X happen BY
         <date>") stating two DIFFERENT deadlines — cumulative_deadline_pair
         over deadline_phrasing. Kalshi also lists SNAPSHOT markets ("Bitcoin
         price ON Sep 15, 2026?"), whose probabilities do not nest: SOL >= $180
         on Sep 14 does not imply SOL >= $180 on Sep 18, so there is no
         in-between mass to dispute and nesting is what would make the fair
         value of YES-A + NO-B at most $1 — on a snapshot pair it doesn't.
         normalize_title strips a dated snapshot title exactly as it strips a
         dated deadline one, so such a family lands in ONE group here and used
         to be sized and traded. Fails CLOSED: wording that names no deadline
         at all is refused, because nothing the finder reads can prove the
         premise. Each leg's deadlines are read from the one field that
         decided its verdict, never from the other two (DR-69).
      5. NOT two events of one series sharing an event title (the one-series
         rule's second test, SW-03): when the two event tickers resolve to
         one series (_same_series) and their event titles match once dates
         and years are stripped (_same_event_title, over same_event_title),
         the two events are two instances of one recurring fixture, each
         with its own window, so the earlier market is not inside the later
         one. A weekly "What will Trump say this week?" event whose market
         titles differ only by "before <date>" passes item 4 as two
         cumulative deadlines a week apart; this test refuses it. It runs
         after item 4, so its silent-at-zero INFO line counts only pairs
         worded as two cumulative deadlines, and item 4's three wording
         counts keep their meaning; backtester._extract_pairs logs its
         sweep's count on a line that differs only in its parenthesis. The
         grouping key already holds the event title, so this refuses every
         cross-event pair of one series, genuine nested families included
         ("US defaults before 2027?" / "... before 2028?"): a missed trade,
         never a wrong one. Two DIFFERENT series asking one question still
         pair.
      6. A cross-event pair's two STATED deadlines, read as calendar days
         (_stated, once per market), agree with how it is ordered and
         gapped (cross_event_deadline_check, SW-09; backtester._extract_pairs
         and _find_entry call the same function). Item 4 compares the two
         deadline phrases as text and the pair is ordered on its closes, so
         without this "by Jan 31, 2027" beside "by January 31, 2027" (one
         question listed twice, which loses the whole stake if the two
         listings settle differently) would pass, and so would stated days
         181 days apart on markets closing the same day, or a market closing
         first that states the later day. When both days read, the pair is
         refused if they are one day, more than MAX_DEADLINE_GAP_DAYS apart,
         or in the other order from the closes (or the closes tie, giving no
         order), each counted on its own silent-at-zero INFO line. When
         either day cannot be read (year-less or numeric wording, mostly),
         the pair goes on under its close times alone and is counted on a
         line of its own. The pair is still tiered and capped on its close
         gap (item 7) and carries no stated_gap_days.
      7. Deadline gap <= MAX_DEADLINE_GAP_DAYS (30 days), measured
         order-independently by deadline_gap_days() for a cross-event pair and
         by the two STATED deadlines for a same-event ladder — one number
         either way afterwards, through pair_gap_days()
      8. pB - pA strictly positive (B is the LATER contract; this YES-ask gap
         is the entry rule's measure of the in-between mass the strategy
         disputes, while the forecast reads that mass at the midpoints,
         config.time_series_mid_spread) and at or above the run's entry
         floor (config.time_series_spread_refusal). A non-positive spread is
         skipped uncounted; one under the floor is counted.
      9. Skips candidates whose leg ASK prices already sum to $1 or more. A
         win pays only $1, so such a pair cannot profit in any cell. It is not
         impossible: wide books quote it even on genuine ladders
         (KXDEFAULT-28DEC31/-29DEC31 at 0.11 + 0.96 on 2026-09-21). It only
         changes which NON-tradeable row represents a group, because tradeable
         already requires 1 - pA - nB > fee.
     10. pB - pA at or under the spread band's ceiling, refused before the
         group's one-best contest below.

    Per normalized title+outcome key, keeps the single best pair (tradeable
    preferred, then largest pB - pA). At the run's "Highest expected return"
    pair choice (settings.pair_choice) it keeps every tradeable pair of the
    key instead, widest first, for strategy.select_portfolio to choose among
    once each is priced and sized; a key with no tradeable pair still gives
    its single best one, so the run's report reads the same at either choice.
    The key carries the outcome label (DR-01), so one FAMILY can give more
    than one pair: a daily family of N strikes yields up to N, every one on
    the same underlying over the same window (two that share an event are one
    ladder, so the bot never holds both).

    The legs are YES on A at pA and NO on B at nB, so tradeable=True when
    pA + nB < 1 - fee_per_pair_approx(pA, nB) AND pB > pA. A cumulative-deadline
    pair has exactly THREE settlement cells:
      - event by A's deadline: A=YES, hence B=YES — YES-on-A pays $1, win;
      - never by B's deadline: A=NO, B=NO — NO-on-B pays $1, win;
      - in between: A=NO, B=YES — both legs worthless, the full stake
        (pA + nB plus fees) is lost.
    A=YES with B=NO cannot occur for a cumulative-deadline pair (YES by the
    earlier deadline implies YES by the later one). That premise is now
    screened on WORDING at pair formation by item 4 (a heuristic) rather than
    merely assumed; the backtester's premise-violation counter remains as
    defence in depth, since a text classifier over market wording is a
    heuristic, not a proof. The flag therefore says a win pays more than the
    pair costs, NOT that the pair
    cannot lose: this is a directional bet whose expected value is negative
    at market prices unless the market overstates the in-between probability
    (config.time_series_profit_prob).

    Args:
        client (Any): Authenticated KalshiClient, used only when markets is None.
        held_tickers (set | None): Tickers to exclude: the held positions,
            less the markets in add_on_pairs (which must stay in for a pair
            to add to them). None or empty means exclude nothing.
        markets (list | None): Pre-fetched ApiMarket list to scan. When None,
            fetches all open markets via fetch_open_events_with_markets(client).
        inactive_shards (set | None): exchange_index values the exchange
            reports trading_active=false for, forwarded to that fallback fetch
            so this path applies the same single ingest-time shard exclusion
            both run modes do. IGNORED when markets is supplied — which is what
            every caller does today, making the fallback unreachable. None
            excludes no shard.
        settings (LiveSettings | None): Keyword-only. The run's toggles (items 8
            and 10, and the pair choice). None resolves config.live_settings()
            once (tests and direct calls only: a live run hands the run's
            settings).
        held_ladders (frozenset): Keyword-only. Ladder labels of the markets we
            hold, from resolve_held_ladders (item 0). Empty refuses nothing.
        add_on_pairs (dict | None): Keyword-only. What this run may add to,
            from held_pairs: {frozenset of the held tickers: HeldPair}, two
            for an exact pair, one for a lone leg. A matching candidate
            passes item 0 and carries the HeldPair on CandidatePair.held; any
            other candidate touching one of their markets is refused at item
            0. None or empty adds to nothing.

    Returns:
        list: CandidatePair objects, one per normalized title+outcome group
            that produced a pair (at the "Highest expected return" pair
            choice, each of the group's tradeable pairs, widest first),
            each carrying pair_type="time_series". Empty if no group has two
            markets on different event_tickers — or, with
            TIME_SERIES_SAME_EVENT_LADDERS on, two dated rungs of ONE event —
            within the deadline-gap cap that the one-series rule (items 3 and 5) does
            not refuse and whose wording states two different cumulative
            deadlines — the two deadlines compared as normalized strings by
            item 4 and, for a cross-event pair whose two stated days both
            read, as calendar days by item 6 (see the DR-67 Known residuals
            in docs/claude/known-gotchas/time-series-pairing.md). A pair
            formed by the
            same-event ladder branch (item 2, on by the 2026-09-26 decision)
            additionally carries stated_gap_days, the calendar-day gap between
            its two STATED deadlines; every other pair carries None there.
    """
    # Resolved once, so every candidate below is judged under one rule
    settings = live_settings() if settings is None else settings
    # What the run may add to: {frozenset of the held tickers: HeldPair}
    add_on_pairs = add_on_pairs or {}
    # Their markets: one of an exact pair pairs only with its own partner, a
    # lone leg only with a market the account does not hold
    add_on_tickers = {ticker for key in add_on_pairs for ticker in key}
    # Always logged: the admission rule depends on the run's settings (DR-66)
    logging.info("Time-series entry rule: %s",
                 describe_time_series_rule(settings.tier_floors, settings.spread_band))

    if markets is None:
        # Fetch all open markets from the Kalshi API if not supplied by the
        # caller. The exclusion must match main's: nothing on a shard the
        # exchange reports trading_active=false for can be traded, and it must
        # not linger as a stale candidate either. Without the forward this path
        # would ingest and PAIR markets on halted shards — the one ingest-time
        # exclusion that is mandatory (TS-27).
        markets = fetch_open_events_with_markets(client, inactive_shards=inactive_shards)

    # Remove markets already held and those priced at 0¢/100¢ (settled/illiquid)
    active = _filter_active_markets(markets, held_tickers)
    logging.info("Actively priced markets (ask in 1%%–99%%): %d", len(active))

    # Group by exact normalized title + outcome label over the combined
    # (event + market) key. Stripping date tokens means two markets that differ
    # ONLY in their deadline produce the same key; event_title in the key
    # prevents two unrelated MVE events sharing an option label (e.g. "Trump")
    # from being grouped; and the subtitle keeps two different OUTCOMES of one
    # title (e.g. two strikes of a daily crypto family) apart — without it the
    # best-pair rule below picks the widest strike mismatch in the group and
    # sizes it as one cumulative-deadline pair (DR-01).
    by_title: dict = defaultdict(list)
    for m in active:
        norm = time_series_group_key(pair_key(m), getattr(m, "subtitle", "") or "")
        # Skip markets whose title collapses entirely to an empty string after stripping
        if norm:
            by_title[norm].append(m)

    logging.info("Distinct normalized title+outcome keys with >= 1 market: %d", len(by_title))

    # Classify each market's wording ONCE. Two reasons this is not done inside
    # the candidate loop below: a group of N markets produces O(N^2) candidate
    # pairs, so per-pair classification re-runs the regex tables an order of
    # magnitude more often than needed; and the verdict is a property of the
    # market, not of the pair.
    profiles: dict = {m.ticker: _market_deadline_profile(m) for m in active}

    # ALWAYS logged, not only when something is skipped. A rule that can empty
    # the strategy must not be detectable solely by the absence of a warning —
    # "cumulative: 0" is what separates "the exchange lists no cumulative
    # families right now" from "the phrasing tables are broken" (the DR-66
    # lesson applied to this rule).
    phrasing_census: dict = defaultdict(int)
    for verdict, _spans in profiles.values():
        phrasing_census[verdict] += 1
    logging.info(
        "Deadline phrasing of actively priced markets: %d cumulative, %d snapshot, %d unknown",
        phrasing_census[DEADLINE_CUMULATIVE],
        phrasing_census[DEADLINE_SNAPSHOT],
        phrasing_census[DEADLINE_UNKNOWN],
    )

    # DR-73: each rung's STATED deadline as a calendar date, read ONCE per
    # market (DR-70's rule — a group of N markets produces O(N^2) candidate
    # pairs, and one event's deadline ladder is the densest such group there
    # is), never per candidate pair. Not computed at all while the switch is
    # off, so a run with ladders disabled does exactly the work it did before.
    #
    # Each value is a PAIR of readings: the cross-checked deadline
    # stated_deadline() reports, and the same read with the cross-check
    # disarmed — it only ever reads the three FIELD arguments, so passing ""
    # for all three leaves the deciding field's own day. The second is used
    # for nothing but naming WHY a refused candidate was refused: a rung
    # stating no placeable day at all reads None both ways, while one whose
    # own fields name irreconcilable days reads None only with the
    # cross-check on.
    ladder_deadlines: dict = {}
    if TIME_SERIES_SAME_EVENT_LADDERS:
        for m in active:
            profile = profiles[m.ticker]
            ladder_deadlines[m.ticker] = (
                stated_deadline(
                    profile,
                    getattr(m, "_event_title", "") or "",
                    getattr(m, "title", "") or "",
                    getattr(m, "subtitle", "") or "",
                ),
                stated_deadline(profile, "", "", ""),
            )
    # A cross-event leg's stated deadline as a calendar day (None when its
    # wording names no single day), read the same way, by _stated, but only
    # for the markets a cross-event candidate reaches the stated-deadline
    # check with, and once per market: filled as the loop below first needs
    # each one. Kept apart from ladder_deadlines, which is empty while
    # same-event ladders are off.
    cross_event_deadlines: dict = {}

    # Refused before every other check, so counted on no other line
    held_ladder_skips = 0
    # Exact held pairs that would buy the other way round from what is held
    add_on_side_skips = 0
    # Candidates refused because the two legs are not one question at two
    # cumulative deadlines, split by REASON (DR-72) rather than folded into
    # one counter: a snapshot leg, a leg naming no comparable deadline, and
    # two legs naming the SAME deadline are three different findings with
    # three different remedies, and collapsing them hid which one applied.
    # Plus the price-sum skip below. All reported once after the loop
    # (silent at zero). The checks themselves are NOT reordered: the
    # wording check runs strictly before the price-sum check, so this
    # split cannot shift any candidate's count into price_sum_skips.
    snapshot_skips = 0
    no_deadline_skips = 0
    same_deadline_skips = 0
    # Candidates that named two DIFFERENT cumulative deadlines but were
    # refused for being more than MAX_DEADLINE_GAP_DAYS apart — the wording
    # was fine, only the gap wasn't. Reported separately below, since "worded
    # right but too far apart" is a different signal than "not worded as two
    # deadlines at all".
    gap_cap_skips = 0
    price_sum_skips = 0
    # Cross-event candidates refused by the one-series rule's first test
    # (M10): identical wording across two events of one series. Counted
    # where it fires, before the wording check, so a run whose time-series
    # zero it causes logs the cause. (The price-parse `continue` and the
    # non-positive-spread `continue` further down stay uncounted.)
    series_skips = 0
    # Cross-event candidates refused by the one-series rule's second test:
    # two events of one series whose event titles match once dates are
    # stripped (SW-03). Counted where it fires, after the wording check and
    # before the gap cap, so it counts only pairs worded as two cumulative
    # deadlines.
    series_title_skips = 0
    # Cross-event candidates checked against the deadlines their wording
    # states (cross_event_deadline_check), after the one-series rule and
    # before the close-gap cap: one counter per refusal reason, and one for
    # the candidates whose stated days could not be read, which go on under
    # the close-time order and gap (counted here, before the gap cap and the
    # price filters, so some of them are refused later on another line)
    stated_same_day_skips = 0
    stated_gap_skips = 0
    stated_order_skips = 0
    stated_unread = 0
    # The spread rule's counted refusals (below the floor, above the ceiling);
    # a ladder candidate counts on ladder_floor/ceiling_skips instead (DR-73).
    floor_skips = 0
    ceiling_skips = 0
    # DR-73's same-event ladder branch keeps its OWN counters rather than
    # adding to the cross-event ones above. They count a DIFFERENT population — candidates
    # inside one event, which every previous version of this finder refused
    # outright — and folding them in was measured to move snapshot_skips by 12
    # and price_sum_skips by 2 on the 2026-09-22 snapshot, blurring exactly
    # the distinction DR-72 had just split apart. Every one is silent at zero,
    # so a run with the switch off adds a single line (the disabled count).
    ladder_disabled_skips = 0
    ladder_no_event_skips = 0
    ladder_identical_wording_skips = 0
    ladder_snapshot_skips = 0
    ladder_no_deadline_skips = 0
    ladder_same_deadline_skips = 0
    ladder_undated_skips = 0
    ladder_field_conflict_skips = 0
    ladder_same_day_skips = 0
    ladder_gap_cap_skips = 0
    ladder_price_sum_skips = 0
    ladder_floor_skips = 0
    ladder_ceiling_skips = 0

    candidate_pairs: list = []
    for norm_title, members in by_title.items():
        # Need at least two markets in a group to form any pair
        if len(members) < 2:
            continue

        # Sort ascending by close_time so a cross-event candidate's mA is
        # always the earlier-closing contract. A same-event LADDER re-orders
        # its own two legs on their STATED deadlines below (DR-73) — this
        # sort cannot order those, because a ladder's rungs may close at one
        # instant or in the opposite order to their deadlines.
        members_sorted = sorted(members, key=lambda m: m.close_time)
        group_pairs: list = []
        # Members on a held ladder: a held question blocks the whole group, a
        # held event only its own members
        on_held_ladder = (
            {m.ticker for m in members_sorted
             if ladder_keys(m.event_ticker, norm_title) & held_ladders}
            if held_ladders else set()
        )
        if add_on_tickers:
            # A market the run may add to is held, so it is on a held ladder
            # too, and pairs only as an add-on to what is held
            on_held_ladder |= {m.ticker for m in members_sorted
                               if m.ticker in add_on_tickers}

        for i, m_outer in enumerate(members_sorted):
            for m_inner in members_sorted[i + 1:]:
                # Fresh per-candidate locals, NEVER the loop variables: a
                # same-event ladder is ordered by STATED deadline and may swap
                # its legs below, and swapping the OUTER loop variable in
                # place would leak into every later m_inner of this iteration.
                mA, mB = m_outer, m_inner
                # A same-event ladder's gap is its STATED deadline gap; None
                # means "this pair is tiered on close_time" (pair_gap_days).
                stated_gap = None

                # Before the group contest, so the next best pair can win. A
                # candidate adding to an exact held pair or a lone held leg
                # passes here; its sides are checked once its legs are
                # ordered, below. No lookup when there is nothing to add to
                add_on = (_add_on_for(add_on_pairs, add_on_tickers, mA.ticker, mB.ticker)
                          if add_on_pairs else None)
                if add_on is not None and add_on.lone:
                    # A lone leg pairs with a new market, which may sit on the
                    # leg's own held ladders but on no other held ladder
                    new_market = mB if mA.ticker == add_on.sides[0][0] else mA
                    if (ladder_keys(new_market.event_ticker, norm_title)
                            & (held_ladders - add_on.labels)):
                        add_on = None
                if add_on is None and (mA.ticker in on_held_ladder
                                       or mB.ticker in on_held_ladder):
                    held_ladder_skips += 1
                    continue

                if mA.event_ticker == mB.event_ticker:
                    # DR-73: two markets of ONE event. Every previous version
                    # of this finder skipped these outright as "options
                    # within a multi-choice event" — true of an MVE event's
                    # option labels, but NOT of a cumulative deadline LADDER,
                    # where Kalshi lists one question's several deadlines as
                    # separate markets inside a single event ("Will SpaceX
                    # launch another Starship by Sep 23, 2026?" and "... by
                    # Oct 16, 2026?" are both KXSPACEXSTARSHIP-14). Two such
                    # rungs are precisely the time-series premise: the earlier
                    # deadline's event nests inside the later one's. The
                    # switch is ON by the operator's 2026-09-26 decision (it
                    # shipped OFF) —
                    # see config.TIME_SERIES_SAME_EVENT_LADDERS for the nesting
                    # evidence and the exposure that decision accepts.
                    if not TIME_SERIES_SAME_EVENT_LADDERS:
                        # Counts the whole same-event candidate POPULATION,
                        # deliberately ahead of every eligibility check below:
                        # it is the first arrow of the funnel in
                        # config.TIME_SERIES_SAME_EVENT_LADDERS' comment, and
                        # an operator must be able to read that number off a
                        # switch-OFF log. It says what the switch held back,
                        # not that every one of them would have paired.
                        ladder_disabled_skips += 1
                        continue
                    if not mA.event_ticker:
                        # Two markets sharing an EMPTY event ticker share no
                        # event at all, so nothing identifies the ladder they
                        # would belong to. Fails closed, exactly as it did
                        # before this branch existed.
                        ladder_no_event_skips += 1
                        continue
                    if _identical_wording(mA, mB):
                        # Same event AND identical wording: the deadline is
                        # not in the wording, so there is nothing here to
                        # order two rungs by — DR-02's reasoning, reached one
                        # level in. cumulative_deadline_pair below would
                        # refuse it too (identical wording states identical
                        # spans), but refusing it here keeps the ladder
                        # counters about ladders — and it is the LARGEST
                        # single ladder refusal on the 2026-09-22 snapshot
                        # (502 of 3,354), so it gets its own line rather than
                        # vanishing out of the funnel (DR-72's rule).
                        ladder_identical_wording_skips += 1
                        continue
                    if not cumulative_deadline_pair(
                        profiles[mA.ticker], profiles[mB.ticker]
                    ):
                        # The same three DR-72 reasons as the cross-event
                        # branch, on their own counters.
                        reason = deadline_pair_refusal(
                            profiles[mA.ticker], profiles[mB.ticker]
                        )
                        if reason == REFUSED_SNAPSHOT:
                            ladder_snapshot_skips += 1
                        elif reason == REFUSED_NO_STATED_DEADLINE:
                            ladder_no_deadline_skips += 1
                        elif reason == REFUSED_SAME_DEADLINE:
                            ladder_same_deadline_skips += 1
                        continue

                    # Both rungs' deadlines as CALENDAR DATES, read once per
                    # market above. cumulative_deadline_pair compares the two
                    # spans as opaque strings, which establishes that they
                    # DIFFER but not which is earlier nor by how many days —
                    # and close_time answers neither for a ladder, whose rungs
                    # a settled event closes at one instant (in the archive
                    # 681 of 1,821 dated same-event pairs have a close gap of
                    # zero days and 13 are ordered the wrong way round by
                    # realized close).
                    deadline_a, deciding_a = ladder_deadlines[mA.ticker]
                    deadline_b, deciding_b = ladder_deadlines[mB.ticker]
                    ladder = same_event_ladder(deadline_a, deadline_b)
                    if ladder is None:
                        # Two different findings, counted apart: a rung whose
                        # wording states no placeable day (a parser gap —
                        # year-less wording, mostly), and a rung whose own
                        # fields name irreconcilable days (stale wording in
                        # one of them). deciding_* is the same read with the
                        # cross-check disarmed, so it is what separates them.
                        if (deadline_a is None and deciding_a is not None) or (
                            deadline_b is None and deciding_b is not None
                        ):
                            ladder_field_conflict_skips += 1
                        else:
                            ladder_undated_skips += 1
                        continue
                    if ladder is SAME_DAY:
                        # Both rungs name ONE calendar day — one deadline
                        # spelled two ways ("by Mar 31, 2027" beside "before
                        # Apr 1, 2027"), not a two-rung ladder. Compared with
                        # `is`, never truthiness: SAME_DAY is a non-empty
                        # string and so is truthy.
                        ladder_same_day_skips += 1
                        continue
                    swap, stated_gap = ladder
                    if stated_gap > MAX_DEADLINE_GAP_DAYS:
                        # The ladder's OWN gap cap, deliberately inside this
                        # branch so gap_cap_skips below keeps counting exactly
                        # the cross-event candidates it counts today.
                        ladder_gap_cap_skips += 1
                        continue
                    if swap:
                        # market_a must be the EARLIER contract, which for a
                        # ladder means the earlier STATED deadline:
                        # members_sorted ordered this group by close_time,
                        # which a ladder's rungs can share outright.
                        mA, mB = mB, mA
                else:
                    # Identical wording across two events of one series (DR-02,
                    # DR-54): the deadline lives outside the wording, so these are
                    # two instances of one recurring fixture and there is no
                    # cumulative-deadline premise to trade. The wording check
                    # below would refuse identical wording too; this one runs
                    # first and counts it on a line of its own.
                    if _identical_wording(mA, mB) and _same_series(mA, mB):
                        series_skips += 1
                        continue

                    # The pair must be one question asked at two different
                    # CUMULATIVE deadlines. Kalshi also lists SNAPSHOT markets
                    # ("Bitcoin price ON Sep 15, 2026?"), whose probabilities do
                    # not nest — SOL >= $180 on Sep 14 does not imply SOL >= $180
                    # on Sep 18 — so the YES-on-earlier / NO-on-later trade has no
                    # premise there at all, and nesting — which is what would make
                    # the fair value of YES-A + NO-B at most $1 — does not hold on
                    # a snapshot pair. normalize_title strips a dated snapshot
                    # title just as readily as a dated deadline one, so such a
                    # family lands in ONE group here and was previously sized and
                    # traded. Fails CLOSED on wording that names no deadline.
                    if not cumulative_deadline_pair(
                        profiles[mA.ticker], profiles[mB.ticker]
                    ):
                        # Same decision as cumulative_deadline_pair, re-asked for
                        # its REASON (DR-72) — deadline_pair_refusal is the one
                        # definition both calls share, so the verdict here and the
                        # boolean just tested can never disagree.
                        reason = deadline_pair_refusal(
                            profiles[mA.ticker], profiles[mB.ticker]
                        )
                        if reason == REFUSED_SNAPSHOT:
                            snapshot_skips += 1
                        elif reason == REFUSED_NO_STATED_DEADLINE:
                            no_deadline_skips += 1
                        elif reason == REFUSED_SAME_DEADLINE:
                            same_deadline_skips += 1
                        continue

                    # The one-series rule's second test (SW-03): two events of
                    # one series whose event titles match once dates are
                    # stripped are two instances of one recurring fixture, each
                    # with its own window, so the earlier market is not inside
                    # the later one even though both are worded as cumulative
                    # deadlines ("What will Trump say this week?", listed once a
                    # week, its market titles differing only by "before
                    # <date>"). It runs after the wording check, so its count
                    # holds only pairs already worded as two cumulative
                    # deadlines and the three wording counts above keep their
                    # meaning. The group key already holds the event title, so
                    # this refuses every such pair of one series, genuine
                    # nested families included: a missed trade, never a wrong
                    # one. Two series asking one question still pair.
                    if _same_series(mA, mB) and _same_event_title(mA, mB):
                        series_title_skips += 1
                        continue

                    # The deadlines the two legs' wording states, read as
                    # calendar days (SW-09). The wording check above shows
                    # only that the two deadline phrases differ as text, and
                    # the pair is ordered and gapped on its closes, so one
                    # day spelled two ways ("by Jan 31, 2027" beside "by
                    # January 31, 2027": one question listed twice), stated
                    # days more than 30 days apart however near the closes,
                    # and a market closing first that states the later day
                    # would all pass. Each leg's day is read once per market
                    # (DR-70's rule), the first time a candidate needs it.
                    for m in (mA, mB):
                        if m.ticker not in cross_event_deadlines:
                            cross_event_deadlines[m.ticker] = _stated(m, profiles[m.ticker])
                    # The group is sorted on close_time, so mA never closes
                    # after mB; equal closes give False, which gives no order
                    # and refuses a pair whose two days both read
                    stated_check = cross_event_deadline_check(
                        cross_event_deadlines[mA.ticker], cross_event_deadlines[mB.ticker],
                        mA.close_time < mB.close_time)
                    if stated_check == STATED_DEADLINE_UNREAD:
                        # A day that cannot be read leaves the close-time
                        # order and gap below to decide, and is counted
                        stated_unread += 1
                    elif stated_check is not None:
                        if stated_check == REFUSED_STATED_SAME_DAY:
                            stated_same_day_skips += 1
                        elif stated_check == REFUSED_STATED_GAP:
                            stated_gap_skips += 1
                        else:
                            stated_order_skips += 1
                        continue

                    # Deadline gap check: past 30 days too much of the market-implied
                    # in-between probability is genuine for the trade to dispute it.
                    # Order-independent (same helper _pair_max_sum and the backtester use).
                    # Measured on the closes, for every cross-event pair: the
                    # stated days, where both read, were capped just above.
                    gap_days = deadline_gap_days(mA, mB)
                    if gap_days > MAX_DEADLINE_GAP_DAYS:
                        # Wording was fine — the pair passed cumulative_deadline_pair
                        # just above — only the gap wasn't. Counted separately from
                        # the wording refusals above (DR-72): this is the live signal
                        # that cumulative families listed by two different series
                        # exist but sit too far apart to trade (a one-series family
                        # was already counted on the one-series event-title line),
                        # not that the wording screen is failing.
                        gap_cap_skips += 1
                        continue

                # A ladder's gap is its STATED gap, already capped inside the
                # branch above; a cross-event pair re-reads the close_time gap
                # the else branch just checked. One expression, so everything
                # below — the tier, the ceiling, the pair itself — is measured
                # on the same number the admission check used.
                gap_days = stated_gap if stated_gap is not None else deadline_gap_days(mA, mB)

                try:
                    pA = float(mA.yes_ask_dollars)
                    pB = float(mB.yes_ask_dollars)
                    # nA is NOT a leg price here — it is read so the prod log's
                    # "nA (NO ask)" column stays meaningful (reporting only)
                    nA = float(mA.no_ask_dollars)
                    # nB IS a leg price: the cost of the NO bought on the later contract
                    nB = float(mB.no_ask_dollars)
                except (ValueError, TypeError):
                    continue

                # The spread rule, in backtester._find_entry's order and PRICE_EPSILON
                # placement (TS-09).
                # Directional, never abs(): mA is always the EARLIER contract —
                # by close_time for a cross-event pair (the sort above), by
                # STATED deadline for a same-event ladder (swapped inside the
                # branch above); abs() would let a pricier earlier contract win
                # the group's one-pair slot below as an untradeable placeholder.
                refusal = time_series_spread_refusal(pB - pA, gap_days, settings)
                if refusal == SPREAD_NOT_POSITIVE:
                    continue
                if refusal == SPREAD_BELOW_FLOOR:
                    if stated_gap is not None:
                        ladder_floor_skips += 1
                    else:
                        floor_skips += 1
                    continue

                # Skips candidates whose leg ASK prices already sum to $1 or
                # more. A win pays only $1, so such a pair cannot profit in
                # any cell. It is not impossible: wide books quote it even on
                # genuine ladders (KXDEFAULT-28DEC31/-29DEC31 at 0.11 + 0.96
                # on 2026-09-21) — nesting makes the fair value of YES-A +
                # NO-B at most $1, not the quoted asks. It is already IMPLIED
                # by tradeable below (which requires 1 - pA - nB > fee), but
                # only as a flag — a violating pair was still constructed and
                # could win this group's one-pair slot at the sort below,
                # blocking a sound runner-up. Skipping it outright only
                # changes which NON-tradeable row represents such a group.
                #
                # The epsilon runs the OPPOSITE way from the qualifying-level
                # filters in _enrich_pair/validate_pair_price,
                # which ADD it to a keep bound so a level exactly on the bound
                # is not dropped for float noise. This is the REJECT side: the
                # skip condition is strictly pA + nB < 1, so a sum that is
                # really 1.0 but evaluates to 0.9999999 must still be refused.
                # Subtracting tightens by at most PRICE_EPSILON (1e-6), two
                # orders of magnitude below the finest tick, so it can never
                # reject a genuinely sub-$1 pair (TS-09's rule is "never
                # reject for representation noise", and this honours it) — in
                # practice it is defensive and inert on every Kalshi grid
                # (4-dp prices; complementary pairs sum to exactly 1.0).
                if pA + nB >= 1.0 - PRICE_EPSILON:
                    # Counted on the ladder's own line when it is one, so a
                    # ladder run cannot silently inflate the cross-event
                    # count (DR-73).
                    if stated_gap is not None:
                        ladder_price_sum_skips += 1
                    else:
                        price_sum_skips += 1
                    continue

                if refusal == SPREAD_ABOVE_CEILING:
                    # After the $1 guard, so a pair refused by both counts there; before
                    # the one-best contest, as backtester._find_entry refuses the Monday,
                    # so an in-band runner-up can represent the group
                    if stated_gap is not None:
                        ladder_ceiling_skips += 1
                    else:
                        ceiling_skips += 1
                    continue

                # An add-on buys what the account holds, each side on its own
                # ticker; the other way round would close the held pair rather
                # than add to it. Checked here, after a ladder may have swapped
                # its legs
                if add_on is not None and not add_on.matches(mA, mB, "time_series"):
                    add_on_side_skips += 1
                    continue

                # tradeable=True when a win scenario (YES-on-A or NO-on-B paying $1)
                # covers both leg prices plus the approximate fees — the leg prices
                # are pA and nB, not nA/pB. This is not a guarantee against the
                # in-between loss cell; the pB > pA conjunct restates the direction.
                # fee_per_pair_approx returns a continuous estimate of total taker fees.
                tradeable = ((1.0 - pA - nB) > fee_per_pair_approx(
                    pA, nB, multiplier_a=market_fee_multiplier(mA),
                    multiplier_b=market_fee_multiplier(mB))) and (pB > pA)

                group_pairs.append(
                    CandidatePair(
                        market_a=mA,
                        market_b=mB,
                        pA=pA,
                        pB=pB,
                        nA=nA,
                        tradeable=tradeable,
                        canonical_title=norm_title,
                        pair_type="time_series",
                        nB=nB,
                        # None for a cross-event pair (tier it on close_time);
                        # the stated gap for a ladder, so pair_gap_days can
                        # hand every downstream re-derivation the very number
                        # this pair was admitted and tiered on (DR-73).
                        stated_gap_days=stated_gap,
                        # The held pair it adds to, or None
                        held=add_on,
                    )
                )

        if not group_pairs:
            continue

        # Best first: tradeable pairs above non-tradeable ones; within each tier, the
        # largest pB - pA (the YES-ask gap the entry rule screens; the forecast reads the
        # mid spread) first. pB > pA holds for every entry in group_pairs (see the
        # directional filter above), so no abs() is needed.
        group_pairs.sort(key=lambda p: (p.tradeable, p.pB - p.pA), reverse=True)
        if settings.pair_choice == PAIR_CHOICE_EXPECTED and group_pairs[0].tradeable:
            # Every tradeable pair goes on to be priced and sized, widest first:
            # select_portfolio ranks them and buys at most one, since pairs of one
            # group share a question and so a ladder
            candidate_pairs.extend(p for p in group_pairs if p.tradeable)
        else:
            # Only the single best pair per normalized title+outcome group, to avoid
            # flooding the portfolio with many near-identical positions
            candidate_pairs.append(group_pairs[0])

    if held_ladder_skips:
        logging.info(
            "Time-series candidates refused because one of their markets is on a "
            "ladder we already hold (counted before every other check): %d",
            held_ladder_skips,
        )
    if add_on_side_skips:
        logging.info(
            "Time-series candidates refused for buying a held pair's sides the wrong "
            "way round: %d", add_on_side_skips,
        )
    # The one-series rule's first count (M10), silent at zero: the same line
    # backtester._extract_pairs logs for its sweep, whose parenthesis says
    # "within the deadline-gap window" instead, as its DR-72 lines do, so one
    # grep for "two instances of one event series" finds the rule on both
    # paths.
    if series_skips:
        logging.info(
            "Time-series candidates skipped as two instances of one event "
            "series (identical wording, different fixture; counted before the "
            "gap and price filters): %d",
            series_skips,
        )
    # The one-series rule's second count (SW-03), silent at zero, beside the
    # first: the same line backtester._extract_pairs logs for its sweep,
    # apart from its parenthesis, and found by the same grep. Only pairs
    # worded as two cumulative deadlines reach this test, so none of them is
    # also in the three wording counts below.
    if series_title_skips:
        logging.info(
            "Time-series candidates skipped as two instances of one event "
            "series (same event title, each with its own window; worded as two "
            "cumulative deadlines, counted before the gap and price filters): %d",
            series_title_skips,
        )
    # The stated-deadline check's counts (SW-09), each silent at zero: three
    # refusals sharing one prefix, so one grep finds them on both paths
    # (backtester._extract_pairs logs the first two for its sweep, its
    # parenthesis saying "within the deadline-gap window"), and the
    # candidates it could not check, which went on under the close times
    if stated_same_day_skips:
        logging.info(
            "Time-series candidates refused on the deadlines their wording "
            "states (one calendar day spelled two ways; counted before the gap "
            "and price filters): %d",
            stated_same_day_skips,
        )
    if stated_gap_skips:
        logging.info(
            "Time-series candidates refused on the deadlines their wording "
            "states (more than %d days apart, however near their closes; "
            "counted before the gap and price filters): %d",
            MAX_DEADLINE_GAP_DAYS,
            stated_gap_skips,
        )
    if stated_order_skips:
        logging.info(
            "Time-series candidates refused on the deadlines their wording "
            "states (the market that closes first states the later day, or "
            "both close at one moment; counted before the gap and price "
            "filters): %d",
            stated_order_skips,
        )
    if stated_unread:
        logging.info(
            "Time-series candidates with no single readable calendar day in "
            "the wording of one leg or both (no day, a date it cannot place, "
            "or two of a market's fields naming different days), kept on their "
            "close times (not a refusal; counted where the stated-deadline "
            "check runs, before the gap and price filters, which may still "
            "refuse them): %d",
            stated_unread,
        )
    # Three separate INFO lines, each silent at zero (DR-72), split by
    # REASON instead of folded into one "not a cumulative-deadline pair"
    # count so a reader can tell a wording problem (snapshot families, no
    # recognised deadline, one deadline said twice) from a distance problem
    # (the gap-cap line below). All three count candidate pairs within a
    # group, before the gap and price filters run.
    if snapshot_skips:
        logging.info(
            "Time-series candidates refused because a leg's deciding field "
            "is snapshot wording (counted before the gap and price filters): %d",
            snapshot_skips,
        )
    if no_deadline_skips:
        logging.info(
            "Time-series candidates refused because a leg's deciding field "
            "carries no recognised deadline wording or no comparable date "
            "(counted before the gap and price filters): %d",
            no_deadline_skips,
        )
    if same_deadline_skips:
        logging.info(
            "Time-series candidates refused because the two deciding fields "
            "state the same deadline, or truncate to one (counted before the "
            "gap and price filters): %d",
            same_deadline_skips,
        )
    if gap_cap_skips:
        # The live signal that cumulative families listed by two different
        # series exist but close too far apart to trade. This is the
        # close-time gap cap: a one-series family is counted on the
        # one-series event-title line first, and a pair whose stated days
        # are more than MAX_DEADLINE_GAP_DAYS apart on the stated-deadline
        # gap line first, and neither reaches it. Distinct from the wording
        # refusals above, which mean the families themselves were never
        # found to be cumulative at all. Can include wording false
        # positives (a heuristic misread as cumulative that happens to also
        # miss the gap cap).
        logging.info(
            "Time-series candidates worded as two different cumulative "
            "deadlines, refused at the %d-day gap cap (tier and price not "
            "evaluated): %d",
            MAX_DEADLINE_GAP_DAYS,
            gap_cap_skips,
        )
    if price_sum_skips:
        logging.info(
            "Time-series candidates skipped for a leg price sum at or above $1: %d",
            price_sum_skips,
        )
    # Silent at zero. The floor lines print the entry-rule line's own text, so
    # they cannot describe a different floor.
    rule_text = describe_time_series_rule(settings.tier_floors, settings.spread_band)
    if floor_skips:
        logging.info("Time-series candidates refused below the entry floor (%s): %d",
                     rule_text, floor_skips)
    if ceiling_skips:
        logging.info("Time-series candidates refused above the spread band's %g ceiling "
                     "(pB - pA; before the one-best-per-group contest): %d",
                     settings.spread_band[1], ceiling_skips)

    # DR-73's own reporting. Every line below counts candidates INSIDE one
    # event — a population none of the counters above has ever seen — and each
    # is silent at zero, so a run with the switch off adds exactly one line
    # (the disabled count) to this finder's output.
    if ladder_disabled_skips:
        logging.info(
            "Same-event candidates skipped because same-event deadline "
            "ladders are disabled (config.TIME_SERIES_SAME_EVENT_LADDERS): %d",
            ladder_disabled_skips,
        )
    if ladder_no_event_skips:
        logging.info(
            "Same-event ladder candidates refused because the shared event "
            "ticker is empty: %d",
            ladder_no_event_skips,
        )
    if ladder_identical_wording_skips:
        logging.info(
            "Same-event ladder candidates refused because the two rungs' "
            "wording is identical (the deadline is not in the wording): %d",
            ladder_identical_wording_skips,
        )
    if ladder_snapshot_skips:
        logging.info(
            "Same-event ladder candidates refused because a rung's deciding "
            "field is snapshot wording: %d",
            ladder_snapshot_skips,
        )
    if ladder_no_deadline_skips:
        logging.info(
            "Same-event ladder candidates refused because a rung's deciding "
            "field carries no recognised deadline wording or no comparable "
            "date: %d",
            ladder_no_deadline_skips,
        )
    if ladder_same_deadline_skips:
        logging.info(
            "Same-event ladder candidates refused because the two rungs' "
            "deciding fields state the same deadline, or truncate to one: %d",
            ladder_same_deadline_skips,
        )
    if ladder_undated_skips:
        logging.info(
            "Same-event ladder candidates refused because a rung's deadline "
            "states no placeable calendar day (year-less wording, mostly — "
            "see scanner._span_deadline): %d",
            ladder_undated_skips,
        )
    if ladder_field_conflict_skips:
        logging.info(
            "Same-event ladder candidates refused because a rung's own "
            "wording fields name irreconcilable days (stated_deadline's "
            "cross-check): %d",
            ladder_field_conflict_skips,
        )
    if ladder_same_day_skips:
        logging.info(
            "Same-event ladder candidates refused because both rungs name "
            "one calendar day (one deadline spelled two ways): %d",
            ladder_same_day_skips,
        )
    if ladder_gap_cap_skips:
        logging.info(
            "Same-event ladder candidates worded as two different cumulative "
            "deadlines, refused at the %d-day STATED gap cap (tier and price "
            "not evaluated): %d",
            MAX_DEADLINE_GAP_DAYS,
            ladder_gap_cap_skips,
        )
    if ladder_price_sum_skips:
        logging.info(
            "Same-event ladder candidates skipped for a leg price sum at or "
            "above $1: %d",
            ladder_price_sum_skips,
        )
    if ladder_floor_skips:
        logging.info("Same-event ladder candidates refused below the entry floor (%s): %d",
                     rule_text, ladder_floor_skips)
    if ladder_ceiling_skips:
        logging.info("Same-event ladder candidates refused above the spread band's %g "
                     "ceiling: %d", settings.spread_band[1], ladder_ceiling_skips)
    if TIME_SERIES_SAME_EVENT_LADDERS:
        # ALWAYS logged while the switch is on, zero included: a switch that
        # silently produces nothing must be distinguishable from one that is
        # working and finding nothing (DR-66). Counted off the RETURNED pairs,
        # after the one-best-per-group contest, so it says how many ladders
        # actually reach the sizer rather than how many were proposed.
        logging.info(
            "Same-event ladder pairs among the time-series pairs: %d",
            sum(1 for p in candidate_pairs if type(p.stated_gap_days) is int),
        )

    if add_on_pairs:
        # Always logged while the run may add to held pairs, zero included (DR-66)
        logging.info("Time-series pairs that add to a held pair: %d",
                     sum(1 for p in candidate_pairs if pair_held(p) is not None))

    logging.info(
        "Time-series pairs: %d total, %d tradeable",
        len(candidate_pairs),
        sum(1 for p in candidate_pairs if p.tradeable),
    )
    return candidate_pairs


# ─── Order-book depth pricing ─────────────────────────────────────────────────

def _pair_orderbooks(
    no_levels: list[tuple[float, float]],
    yes_levels: list[tuple[float, float]],
) -> list[tuple[float, float, float]]:
    """
    Merge-pair the NO leg's ask levels with the YES leg's ask levels.

    Both lists sorted ascending by price. Two-pointer sweep: at each step take
    min(remaining_no, remaining_yes) contracts and emit (yes_price, no_price, qty).
    Contracts left over in one book with no counterpart in the other are dropped.
    Which market each side comes from is the caller's concern (see
    _leg_ask_levels) — this sweep only knows "the NO leg" and "the YES leg".

    Args:
        no_levels (list[tuple[float, float]]): (price, quantity) levels for
            the NO leg's NO ask (whichever market that leg is on), ascending
            by price.
        yes_levels (list[tuple[float, float]]): (price, quantity) levels for
            the YES leg's YES ask, ascending by price.

    Returns:
        list[tuple[float, float, float]]: (yes_price, no_price, qty) tuples,
            one per matched quantity slice. Empty if either input is empty.
    """
    pairs: list[tuple[float, float, float]] = []
    i, j = 0, 0
    # Default to 0.0 when empty so the while loop below never indexes into it
    rem_no  = no_levels[i][1]  if no_levels  else 0.0
    rem_yes = yes_levels[j][1] if yes_levels else 0.0

    while i < len(no_levels) and j < len(yes_levels):
        qty = min(rem_no, rem_yes)  # contracts matchable at these two price levels
        pairs.append((yes_levels[j][0], no_levels[i][0], qty))
        rem_no  -= qty
        rem_yes -= qty
        if rem_no == 0:
            i += 1  # NO level exhausted, advance to next cheapest
            if i < len(no_levels):
                rem_no = no_levels[i][1]
        if rem_yes == 0:
            j += 1  # YES level exhausted, advance to next cheapest
            if j < len(yes_levels):
                rem_yes = yes_levels[j][1]

    return pairs


def prefix_fill_prices(
    levels: Sequence[tuple[float, float, float]], n: int,
) -> tuple[float, float] | None:
    """
    Quantity-weighted average fill price of the FIRST n contracts of a book.

    The single definition of "what would n contract pairs actually cost", shared
    by enrich_with_orderbook_prices (which prices a pair at the most contracts
    the budget could ever buy) and strategy.compute_trade (which prices the
    exact n it sizes). Averaging the WHOLE qualifying book instead — what this
    replaced — priced every pair against depth no single trade could reach,
    which both inflated the fill price and killed pairs at the profitability
    gate on levels they would never have touched.

    Levels are consumed cheapest-first, taking min(remaining, qty) at each, so
    the result is exactly the volume-weighted price of a marketable order for n
    contracts. Because levels ascend by combined price, the returned sum is
    non-decreasing in n: a larger n can only reach further down the book into
    worse-priced levels.

    Args:
        levels (Sequence[tuple[float, float, float]]): The pair's qualifying
            depth as (price_a, price_b, qty) in MARKET order, ascending by
            combined price — CandidatePair.depth_levels, or the freshly
            oriented levels enrichment is about to store there.
        n (int): Whole contract pairs to price. Range: >= 1.

    Returns:
        tuple[float, float] | None: (avg price on market_a, avg price on
            market_b) in dollars. None when n < 1, or when the levels hold
            fewer than n contracts in total — the caller decides whether that
            is a dropped pair or a smaller size.
    """
    if n < 1:
        return None
    remaining = float(n)
    sum_a = 0.0
    sum_b = 0.0
    for price_a, price_b, qty in levels:
        take = min(remaining, qty)
        if take <= 0:
            # A zero/negative level cannot contribute; _bids_to_ask_levels
            # already drops these, so this only guards hand-built input
            continue
        sum_a += price_a * take
        sum_b += price_b * take
        remaining -= take
        if remaining <= 0:
            break
    if remaining > 0:
        # Fewer than n contracts available. No epsilon is needed: the final
        # take is exactly `remaining` whenever a level can cover it, so
        # remaining reaches exactly 0.0 on every sufficient book.
        return None
    return sum_a / n, sum_b / n


def _pair_ticker(pair: Any, attr: str) -> str:
    """
    Read one of a pair's market tickers without assuming the market is there.

    Used only to name a market in a log line. _leg_ask_levels and
    _no_leg_yes_asks are deliberately tolerant of a bare pair stub that
    carries no market, so a missing market must degrade to a placeholder
    rather than raise inside the scan.

    Args:
        pair (Any): A CandidatePair or any stub exposing market_a/market_b.
        attr (str): "market_a" or "market_b".

    Returns:
        str: The market's ticker, or "<unknown>" when it cannot be read.
    """
    return getattr(getattr(pair, attr, None), "ticker", "<unknown>")


def pair_log_name(pair: Any) -> str:
    """
    Name a pair in a log line: its title in quotes, or its two tickers when it has none.

    The refusals of a pair that is not time-series (_enrich_pair,
    validate_pair_price, strategy.compute_trade and strategy.select_portfolio)
    name the pair with it. Each refusal meets a pair only through a bug, so it
    must name even a malformed one without raising: a pair whose
    canonical_title is not a non-empty string is named by its two tickers
    (_pair_ticker, "<unknown>" for a market that cannot be read).

    Args:
        pair (Any): A CandidatePair, or anything standing in for one.

    Returns:
        str: The canonical title in single quotes, or "<market A's ticker> /
            <market B's ticker>".
    """
    title = getattr(pair, "canonical_title", None)
    if isinstance(title, str) and title:
        return f"'{title}'"
    return f"{_pair_ticker(pair, 'market_a')} / {_pair_ticker(pair, 'market_b')}"


def pair_full_name(pair: Any) -> str:
    """
    Name a pair in a log line by its title and its two contracts.

    Two pairs on one question share a title, and a run at the "Highest
    expected return" pair choice prices and sizes several of them, so every
    line about pricing or sizing one pair names its two contracts too. It
    names even a malformed pair without raising (pair_log_name, _pair_ticker).

    Args:
        pair (Any): A CandidatePair, or anything standing in for one.

    Returns:
        str: "'<title>' (<market A's ticker> / <market B's ticker>)", or the
            two tickers alone for a pair with no title.
    """
    name = pair_log_name(pair)
    if not name.startswith("'"):
        return name
    return f"{name} ({_pair_ticker(pair, 'market_a')} / {_pair_ticker(pair, 'market_b')})"


def _bids_to_ask_levels(bids_raw: list, ticker: str = "<unknown>") -> list[tuple[float, float]]:
    """
    Convert bid levels to ask levels via the complement price (1 − P).

    Applies to both sides: YES bid at P → NO ask at (1−P);
                           NO bid at P → YES ask at (1−P).
    The asks are sorted cheapest first, whatever order the bids arrive in.

    Bounded by config.MIN/MAX_ACTIVE_PRICE_DOLLARS (0.0001/0.9999), the extreme
    tradeable levels on Kalshi's FINEST grid — NOT by the 0.01/0.99
    market-eligibility bound. Those are different questions, and using the
    coarse one here silently discarded real depth on exactly the regimes whose
    point is sub-cent ticks: every level of a deci-cent or centi-cent book
    priced under a cent, or over 99c, vanished before pairing (TS-14).

    A level's quantity must be a positive finite number, as in bid_ladder.
    An infinite one breaks the arithmetic downstream: two infinite levels,
    one on each leg, would never empty in _pair_orderbooks' walk (infinity
    less infinity is NaN, which never equals 0), so that walk would add
    levels without end; and an infinite level on the later market's NO bids
    would let the unwind check (DR-80) count YES sellers for any number of
    NO contracts. A finite size, however large, is taken as the book states it.

    Args:
        bids_raw (list): [[price_str, qty_str], ...] from the orderbook payload.
        ticker (str): The market the book came from, named in the drop
            WARNING only. Defaults to a placeholder for hand-built input.

    Returns:
        list[tuple[float, float]]: [(ask_price, qty), ...] sorted ascending
            (cheapest ask first). A level whose complement price falls outside
            [MIN_ACTIVE_PRICE_DOLLARS, MAX_ACTIVE_PRICE_DOLLARS] or whose qty
            is not a positive finite number (zero, negative, infinite or NaN)
            is dropped, as is a malformed entry (a bad price or qty string, a
            whole number too large for a float, or an entry that cannot be
            read as [price, qty]); one summary WARNING names the total,
            silent at zero.
    """
    levels = []
    dropped = 0
    for entry in bids_raw:
        try:
            bid_price = float(entry[0])
            qty = float(entry[1])
            ask_price = 1.0 - bid_price
            # A NaN price or quantity fails these comparisons, so it is left out too
            if (MIN_ACTIVE_PRICE_DOLLARS <= ask_price <= MAX_ACTIVE_PRICE_DOLLARS
                    and 0.0 < qty < math.inf):
                levels.append((ask_price, qty))
            else:
                dropped += 1
        except (ValueError, TypeError, IndexError, KeyError, OverflowError):
            # KeyError: an entry that is a dict; OverflowError: a whole number
            # too large for a float
            dropped += 1
            continue
    if dropped:
        # Same silent-at-zero summary idiom as the trading-inactive shard skip
        # count. These drops used to be entirely invisible, so a book thinned
        # by a drifted payload read downstream as genuinely thin depth (TS-14).
        logging.warning(
            "Orderbook for %s: dropped %d of %d bid levels as unusable "
            "(complement outside [%s, %s], quantity not a positive finite number, "
            "or unparseable)",
            ticker, dropped, len(bids_raw),
            MIN_ACTIVE_PRICE_DOLLARS, MAX_ACTIVE_PRICE_DOLLARS,
        )
    levels.sort(key=lambda x: x[0])
    return levels


def bid_ladder(book: dict | None, side: str, *, ticker: str = "<unknown>") -> list[list[float]]:
    """
    One side's usable resting bids from an order book, best (highest) first, for walk_bids.

    A level ([price in dollars, quantity]) is kept only when its price is within
    MIN_ACTIVE_PRICE_DOLLARS to MAX_ACTIVE_PRICE_DOLLARS (the extreme levels of
    Kalshi's finest grid) and its quantity is a positive finite number. The rest
    are counted in one WARNING, so a book thinned by a changed payload does not
    pass for a genuinely thin one.

    Args:
        book (dict | None): A book from _fetch_orderbook; None reads as no bids.
        side (str): "yes" or "no": the bids of the side being sold.
        ticker (str): Keyword-only. The market, named in the WARNING only.

    Returns:
        list[list[float]]: [[price, quantity], ...], highest price first
            (equal prices keep their book order); empty when no level is usable.

    Raises:
        ValueError: For a side other than "yes" or "no".
    """
    if side not in ("yes", "no"):
        raise ValueError(f"side must be 'yes' or 'no', got {side!r}")
    if not isinstance(book, dict):
        return []
    raw = book.get(side)
    if not isinstance(raw, (list, tuple)):
        return []
    levels: list[list[float]] = []
    dropped = 0
    for entry in raw:
        try:
            price = float(entry[0])
            size = float(entry[1])
        except (TypeError, ValueError, IndexError, KeyError, OverflowError):
            # OverflowError: an integer too large for a float
            dropped += 1
            continue
        # A NaN price or quantity fails these comparisons, so it is left out too
        if (MIN_ACTIVE_PRICE_DOLLARS <= price <= MAX_ACTIVE_PRICE_DOLLARS
                and 0.0 < size < math.inf):
            levels.append([price, size])
        else:
            dropped += 1
    if dropped:
        logging.warning(
            "Orderbook for %s: left out %d of %d %s bid levels as unusable "
            "(price outside [%s, %s], quantity not a positive finite number, "
            "or unreadable)",
            ticker, dropped, len(raw), side.upper(),
            MIN_ACTIVE_PRICE_DOLLARS, MAX_ACTIVE_PRICE_DOLLARS,
        )
    return sorted(levels, key=lambda level: -level[0])


def walk_bids(ladder: Sequence, contracts: float) -> tuple[float, float] | None:
    """
    Sell `contracts` down a bid ladder, best first: their average price and lowest price reached.

    Each level sells what it holds or what is left, whichever is fewer. The
    one walk for the backtest's modeled ladder (backtester._ladder_average)
    and live selling's real bids (bid_ladder), whose lowest price reached
    prices each sale order (trader._sale_limit).

    Args:
        ladder (Sequence): [[price, quantity], ...], best (highest) price first.
        contracts (float): How many contracts to sell; above 0.

    Returns:
        tuple[float, float] | None: (average price, lowest price reached); the
            average is exactly the best bid when the first level holds them
            all. A later level taking only float noise (under half a millionth
            of a contract) is not reached. None when the ladder is empty or
            short by more than that noise, or `contracts` is not above 0.
    """
    # `not ... > 0` is also true for NaN
    if len(ladder) == 0 or not contracts > 0:
        return None
    left = contracts
    proceeds = 0.0
    used = 0
    lowest = None
    for price, size in ladder:
        take = min(size, left)
        proceeds += take * price
        left -= take
        used += 1
        # A take that rounds to 0 at six decimals is float noise: not a level reached
        if lowest is None or round(take, 6) > 0:
            lowest = price
        if left <= 0:
            break
    if round(left, 6) > 0:
        return None
    return (ladder[0][0] if used == 1 else proceeds / contracts), lowest


def _leg_ask_levels(
    pair: Any,
    ob_a: dict,
    ob_b: dict,
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """
    Derive the (NO leg, YES leg) ask levels a pair would consume from its two books.

    Buying side S on a market consumes that market's OPPOSITE-side resting
    bids: a NO buy fills against the YES bids (NO ask = 1 - YES bid) and a YES
    buy fills against the NO bids (YES ask = 1 - NO bid), both via
    _bids_to_ask_levels. Which market carries which leg comes from
    leg_sides(pair.pair_type), so this is the single place the book sides are
    chosen for enrich_with_orderbook_prices and validate_pair_price, and
    neither hardcodes which market carries the NO leg. leg_sides accepts
    only a time-series pair and gives its legs, YES on A and NO on B, so the
    NO asks come from B's YES bids and the YES asks from A's NO bids.

    Args:
        pair (Any): CandidatePair (or anything exposing pair_type) whose legs
            are being priced.
        ob_a (dict): market_a's parsed order book from _fetch_orderbook —
            {"yes": [[price, qty], ...], "no": [...]} (bids, dollar strings).
        ob_b (dict): market_b's parsed order book, same shape.

    Returns:
        tuple[list, list]: (no_levels, yes_levels), each an ascending
            [(ask_price, qty), ...] list as produced by _bids_to_ask_levels —
            exactly the two arguments _pair_orderbooks takes. Either may be
            empty when the relevant side has no resting bids.

    Raises:
        ValueError: For any pair type but time-series (leg_sides), before
            either book is read; both callers refuse such a pair first.
    """
    # Map each market to the side bought there; the only source of truth for
    # which market carries the NO leg is config.TIME_SERIES_LEG_SIDES, via
    # leg_sides
    side_a, _side_b = leg_sides(getattr(pair, "pair_type", None))
    if side_a == "no":
        # NO on A consumes A's YES bids; YES on B consumes B's NO bids
        return (_bids_to_ask_levels(ob_a["yes"], _pair_ticker(pair, "market_a")),
                _bids_to_ask_levels(ob_b["no"], _pair_ticker(pair, "market_b")))
    # YES on A consumes A's NO bids; NO on B consumes B's YES bids
    return (_bids_to_ask_levels(ob_b["yes"], _pair_ticker(pair, "market_b")),
            _bids_to_ask_levels(ob_a["no"], _pair_ticker(pair, "market_a")))


def _no_leg_yes_asks(pair: Any, ob_a: dict, ob_b: dict) -> list[tuple[float, float]]:
    """
    The YES asks on the market that carries the pair's NO leg, cheapest first.

    A pair buys YES on one market and NO on the other. The NO leg's market's
    YES asks serve two readers. Their best is the pair's reference quote: pB
    for a time-series pair, which the spread rule tests and the mid spread
    reads. And they are the sellers an unwind of the NO leg buys from, since
    closing a held NO is buying YES back (unwind_reach counts them under the
    loss cap, DR-80). _leg_ask_levels reads only one side of each book, which
    leaves this side fetched but unused, so reading it here costs no extra
    request.

    A YES ask is the complement of a resting NO bid, so the asks come from the
    NO leg's market's NO bids via _bids_to_ask_levels. Each caller reads them
    once and takes the reference from the top, so that book side is parsed
    once and its drop WARNING is never doubled.

    Args:
        pair (Any): CandidatePair (or anything exposing pair_type); only
            pair_type is read, via leg_sides, which accepts only
            "time_series".
        ob_a (dict): market_a's parsed book from _fetch_orderbook —
            {"yes": [[price, qty], ...], "no": [...]} (bids, dollar strings).
        ob_b (dict): market_b's parsed book, same shape.

    Returns:
        list[tuple[float, float]]: [(YES ask in dollars, contracts), ...] on
            the NO leg's market (market_b for a time-series pair), cheapest
            first; empty when that side carries no usable resting bids,
            which drops the time-series pair.

    Raises:
        ValueError: For any pair type but time-series (leg_sides), before
            either book is read; both callers refuse such a pair first.
    """
    # leg_sides is the only source of truth for which market carries the NO
    # leg: NO on B for a time-series pair
    side_a, _side_b = leg_sides(getattr(pair, "pair_type", None))
    ob_no_leg = ob_a if side_a == "no" else ob_b
    no_leg_ticker = _pair_ticker(pair, "market_a" if side_a == "no" else "market_b")
    # _bids_to_ask_levels returns ASCENDING asks, so [0] is the best (lowest)
    return _bids_to_ask_levels(ob_no_leg["no"], no_leg_ticker)


# Unit tags for an orderbook side-key candidate set. Dollar sets carry bid prices
# as 0-1 dollar strings (parsed straight by _bids_to_ask_levels); cents sets carry
# integer cents and MUST be converted to dollars before that parser sees them.
_UNIT_DOLLARS = "dollars"
_UNIT_CENTS = "cents"

# Valid inclusive bounds for an integer-cent bid price on the legacy arrays. A
# level outside this range is not a price Kalshi can quote (0 and 100 are the
# settled extremes), so it signals a unit/shape drift rather than a real bid.
_MIN_BID_CENTS = 1
_MAX_BID_CENTS = 99

# Matched wire-format generations for the orderbook response: each container key
# owns an ordered tuple of candidate (yes_key, no_key, unit) side-key sets, and a
# container is NEVER read with another container's sets. Verified against the
# pinned SDK's models/orderbook.py:
#   * `orderbook_fp` — live-observed only (absent from the SDK entirely); serves
#     `yes_dollars`/`no_dollars` dollar-string bid arrays. This is what production
#     receives today, so its handling must stay behaviour-identical.
#   * `orderbook` — the SDK-modeled container. Its model REQUIRES
#     `yes_dollars`/`no_dollars` (dollar strings) and aliases the legacy integer-cent
#     arrays as `"true"`/`"false"` — never `"yes"`/`"no"`, which this table wrongly
#     assumed before. Both shapes are accepted, dollars first, cents second.
# Resolving container and side keys independently (a plain `or` across both
# generations) risked cross-reading a cents array through the dollars parser, so
# the pairing is enforced explicitly in _fetch_orderbook. Order matters within a
# container too: the first candidate set whose BOTH keys are present wins.
#
# CONTEXT: Kalshi removed the legacy integer price fields from its REST/WS
# payloads on 2026-03-12, and production serves `orderbook_fp` only — so the
# `orderbook` container and its cents arrays are not expected on the wire today.
# They are kept as SDK-shape-derived DEFENSE, not as a live code path: the pinned
# SDK still models exactly those shapes, sandbox and future replays may serve
# them, and the alternative to parsing them correctly is not "no code" but a
# silently empty book (BS-12). Nothing here weakens the fail-closed rule — an
# unknown container, or a known container matching none of its own candidate
# sets, still returns None with a mismatch warning.
_ORDERBOOK_SIDE_KEYS: dict[str, tuple[tuple[str, str, str], ...]] = {
    "orderbook_fp": (
        ("yes_dollars", "no_dollars", _UNIT_DOLLARS),
    ),
    "orderbook": (
        ("yes_dollars", "no_dollars", _UNIT_DOLLARS),
        ("true", "false", _UNIT_CENTS),
    ),
}


def _coerce_int_cents(value: Any) -> int | None:
    """
    Coerce one raw legacy-array bid price to an integer number of cents.

    Accepts a genuine int, an integral float (45.0), or a string spelling either
    ("45", "45.0"). Anything fractional, non-numeric, or boolean is rejected —
    a fractional "cent" means the array is really carrying dollars and must not
    be multiplied through the cents path.

    Args:
        value (Any): Raw price element from a legacy `true`/`false` bid level.

    Returns:
        int | None: The value as whole cents, or None if it is not an integral
            number (which the caller treats as a malformed level).
    """
    # bool is an int subclass; True would silently become 1 cent
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        try:
            num = float(value.strip())
        except ValueError:
            return None
        return int(num) if num.is_integer() else None
    return None


def _cents_bids_to_dollar_bids(ticker: str, side_key: str, bids_raw: list) -> list:
    """
    Convert one legacy integer-cent bid array to the dollar form the parser expects.

    _bids_to_ask_levels is dollars-only by contract: it computes 1 - price, so a
    cents value fed to it straight yields a wildly negative ask that its own
    range check silently discards — a full cents book would parse as an empty
    book with no warning at all. This converts cents to dollars first and drops
    (loudly) any level whose price is not a whole cent in [1, 99], so a unit
    drift surfaces as a warning naming the offending value instead of silence.

    Args:
        ticker (str): Market ticker, for the drop warning.
        side_key (str): The side key being converted ("true"/"false"), for the
            drop warning.
        bids_raw (list): Raw bid levels, each expected as [price_cents, qty].

    Returns:
        list: [[price_dollars, qty], ...] in the original order, with malformed
            levels omitted. Returns [] when every level was malformed.
    """
    converted: list = []
    for entry in bids_raw:
        try:
            raw_price = entry[0]
            qty = entry[1]
        except (TypeError, IndexError, KeyError):
            logging.warning(
                "Dropping malformed legacy cents array level for %s side '%s': %r "
                "(level is not a [price, qty] pair)",
                ticker,
                side_key,
                entry,
            )
            continue
        cents = _coerce_int_cents(raw_price)
        if cents is None or not (_MIN_BID_CENTS <= cents <= _MAX_BID_CENTS):
            logging.warning(
                "Dropping malformed legacy cents array level for %s side '%s': price %r "
                "is not a whole cent in [%d, %d]",
                ticker,
                side_key,
                raw_price,
                _MIN_BID_CENTS,
                _MAX_BID_CENTS,
            )
            continue
        converted.append([cents / 100.0, qty])
    return converted


def _fetch_orderbook(client: Any, ticker: str) -> dict | None:
    """
    Fetch the order book for a market.

    The book arrives under one of two matched key generations (see
    _ORDERBOOK_SIDE_KEYS). The container key strictly selects which side-key sets
    are eligible — generations are never mixed:

      * `orderbook_fp` (what production receives today) → `yes_dollars`/`no_dollars`
        dollar-string bid arrays.
      * `orderbook` (the SDK-modeled container) → `yes_dollars`/`no_dollars` dollar
        strings if present, else the legacy `true`/`false` INTEGER-CENT arrays,
        which are converted to dollars here before any parsing.

    A container present but null or empty (`{}`) is an empty book — a market with
    no resting bids, not a shape change. A container that is a non-empty dict but
    matches none of its own candidate side-key sets (or is some other non-dict
    value) signals a Kalshi API shape change and fails closed with a "potential
    orderbook key mismatch" warning, rather than cross-reading another
    generation's keys (which could feed a cents array through the dollars parser).

    Args:
        client (Any): Authenticated KalshiClient exposing the raw-response
            get_market_orderbook_without_preload_content variant.
        ticker (str): Market ticker whose order book to fetch.

    Returns:
        dict | None: {'yes': [[price, qty], ...], 'no': [...]} where 'yes' is YES
            bids and 'no' is NO bids and every price is in DOLLARS (dollar-string
            levels pass through untouched; cents levels are converted). Returns
            None when no recognized container key is present, or when the selected
            container matches none of its candidate side-key sets (a potential key
            mismatch — logged as such).
    """
    try:
        # Raw-response call: the live API returns only the orderbook_fp key,
        # which the pinned SDK's modeled response (orderbook required) rejects
        data = api_call_with_retry(
            fetch_json_page, client.get_market_orderbook_without_preload_content, ticker=ticker
        )
        # Select the container by key PRESENCE (not truthiness) so its matched
        # side keys can be enforced below — an empty book still selects its own
        # container instead of falling through to the other generation.
        container_key = next((k for k in _ORDERBOOK_SIDE_KEYS if k in data), None)
        if container_key is None:
            # No recognized container key at all. Log the keys that WERE present:
            # if the API renames the orderbook key again (as it did when
            # orderbook -> orderbook_fp), every book resolves to None and every
            # pair is silently marked non-tradeable — a 0-trade run with nothing
            # but generic "unavailable" warnings. Naming the actual keys makes
            # that drift diagnosable instead of looking like an empty book.
            logging.warning(
                "No usable orderbook for %s (response keys: %s) — treating as unavailable",
                ticker,
                sorted(data.keys()),
            )
            return None
        ob = data[container_key]
        # The container->side-key mapping below is validated against the pinned
        # SDK's documented Orderbook shapes (models/orderbook.py) by
        # TestFetchOrderbookKeyMapping in tests/test_scanner.py, which exercises
        # every generation, unit, and degenerate container this branch handles.
        if ob is None or ob == {}:
            # Container present but carries no book at all. That is a market with
            # no resting bids on either side, NOT a shape change — return an empty
            # book so the mismatch warning stays reserved for genuine drift.
            return {"yes": [], "no": []}
        selected = None
        if isinstance(ob, dict):
            # First candidate set whose BOTH keys are present wins; a set is only
            # ever taken whole, so units can never be inferred from the wrong keys.
            selected = next(
                (
                    keys
                    for keys in _ORDERBOOK_SIDE_KEYS[container_key]
                    if keys[0] in ob and keys[1] in ob
                ),
                None,
            )
        if selected is None:
            # Container present and non-empty but matches none of ITS OWN candidate
            # side-key sets (or is not even a dict). This is a potential key
            # mismatch — the container and side keys have drifted out of sync, or
            # Kalshi changed the response shape. Fail closed instead of
            # cross-reading another generation's keys (which could feed a cents
            # array through the dollars parser).
            logging.warning(
                "Potential orderbook key mismatch for %s: container '%s' present but matches "
                "none of its expected side-key sets %s (got %s) — check for bugs or changes "
                "to Kalshi's API",
                ticker,
                container_key,
                [(y, n) for y, n, _ in _ORDERBOOK_SIDE_KEYS[container_key]],
                sorted(ob.keys()) if isinstance(ob, dict) else type(ob).__name__,
            )
            return None
        yes_key, no_key, unit = selected
        # Matched side keys are always present; a side with no resting bids
        # arrives as null or [] and must read as an empty (not missing) side.
        yes_raw = list(ob[yes_key] or [])
        no_raw  = list(ob[no_key] or [])
        if unit == _UNIT_CENTS:
            # Convert to dollars HERE — _bids_to_ask_levels is dollars-only, and
            # cents fed through it parse as an empty book with no warning at all
            yes_raw = _cents_bids_to_dollar_bids(ticker, yes_key, yes_raw)
            no_raw  = _cents_bids_to_dollar_bids(ticker, no_key, no_raw)
        return {"yes": yes_raw, "no": no_raw}
    except Exception as exc:
        # One-line description of the error
        logging.warning(
            "Orderbook fetch failed for %s: %s", ticker, api_error_summary(exc)
        )
        return None


def _pair_max_sum(pair: Any, settings: LiveSettings) -> float:
    """
    Return the maximum allowed yes_price + no_price sum for one pair's orderbook
    depth levels — the complement of the pair's minimum price-gap threshold.

    It is read only for time-series pairs: its two callers, _enrich_pair and
    validate_pair_price, refuse any other pair type before they read it. The
    sum is over the two LEG prices (the YES leg's YES ask plus the NO leg's
    NO ask, whichever markets those sit on), and the ceiling is 1 - the run's
    entry floor (config.live_time_series_floor), the leg-price-sum ceiling
    backtester._find_entry applies. With the tier floors on that floor is
    max(tier, band floor); at no band, sum <= 1 - MIN_PRICE_DIFF_SHORT_GAP when the
    deadlines are <= SHORT_DEADLINE_GAP_DAYS apart, sum <= 1 -
    MIN_PRICE_DIFF_LONG_GAP up to MAX_DEADLINE_GAP_DAYS. With them off it is the
    band floor alone. This is the live path's one definition of the price-sum
    ceiling (enrichment and validate_pair_price); _find_entry mirrors it with
    its own 1 - threshold.

    Args:
        pair (CandidatePair): The time-series pair whose ceiling is needed.
        settings (LiveSettings): The run's toggles.

    Returns:
        float: Maximum qualifying yes_price + no_price sum (dollars, 0-1).
    """
    # Tier the ceiling by the same deadline gap used at candidate
    # detection — the STATED gap for a same-event ladder, close_time
    # otherwise (DR-73). Re-deriving it from close_time here would
    # re-tier a ladder the finder already tiered.
    gap_days = pair_gap_days(pair)
    # The floor config.time_series_spread_refusal applies, so the two agree
    return 1.0 - live_time_series_floor(gap_days, settings)


def _levels_with_edge_after_fee(qualifying: list, *, yes_multiplier: float = 1.0,
                                no_multiplier: float = 1.0) -> list:
    """
    Cut a pair's qualifying levels at the first one with no edge left after the fee.

    The edge, 1 - yes - no - fee_per_pair_approx(yes, no), falls as either leg
    price rises, and neither falls along the levels (the _pair_orderbooks
    sweep), so the cut drops only no-edge levels and FoK prefix pricing stays
    valid. It binds only when 1 - max_sum is under 0.035, the largest
    fee_per_pair_approx (as at a time-series floor of 0). The one definition:
    enrichment prices with it (#51), validate_pair_price re-checks with it.

    Args:
        qualifying (list): (yes_price, no_price, qty) levels in SIDE order,
            ascending by combined price, already under the price-sum ceiling.
        yes_multiplier (float): Keyword-only. The YES leg's market's fee
            multiplier (_side_fee_multipliers); every package call passes it.
        no_multiplier (float): Keyword-only. The NO leg's market's.

    Returns:
        list: The longest prefix whose every level keeps an edge after the fee.
    """
    return list(itertools.takewhile(
        lambda lvl: (1.0 - lvl[0] - lvl[1]) > fee_per_pair_approx(
            lvl[0], lvl[1], multiplier_a=yes_multiplier, multiplier_b=no_multiplier),
        qualifying,
    ))


def _cash_binds(portfolio_value_cents: int, bound: float, cash_cents: int | None) -> bool:
    """
    Whether the cash on hand, not the Kelly share of the portfolio value, limits a budget.

    _enrich_pair reads it to say "the $C of cash binds" when it drops a pair
    it cannot afford, and backtester._size_trade reads it to count those
    drops on their own line.

    Args:
        portfolio_value_cents (int): Cash plus open positions' value, in cents.
        bound (float): The largest Kelly share the sizer can return for a
            pair of the run (config.max_kelly_fraction).
        cash_cents (int | None): The cash on hand in cents; None means it is all cash.

    Returns:
        bool: True when that share of the portfolio value is more than the cash.
    """
    return (cash_cents is not None
            and kelly_budget(portfolio_value_cents / 100.0, bound) > cash_cents / 100.0)


# Why _enrich_pair refused a pair. A refused time-series spread is named by
# config's SPREAD_* code instead. NOT_TIME_SERIES: the pair is of another
# type, which the bot never trades, refused before its books are read;
# UNAFFORDABLE: the budget cannot buy one contract pair; THIN_BOOK: it can,
# but the book holds under one contract at the gap.
ENRICH_NOT_TIME_SERIES = "not a time-series pair"
ENRICH_NO_EDGE_AFTER_FEE = "no edge after fee"
ENRICH_NO_QUALIFYING = "no qualifying levels"
ENRICH_UNAFFORDABLE = "unaffordable"
ENRICH_THIN_BOOK = "book too thin"
ENRICH_NO_REFERENCE = "no reference ask"
ENRICH_CROSSED = "crossed book"
ENRICH_UNPROFITABLE = "unprofitable"


def _enrich_pair(
    pair: CandidatePair, ob_a: dict, ob_b: dict, portfolio_value_cents: int, *,
    settings: LiveSettings, cash_cents: int | None, log: Callable[..., Any] = logging.log,
    bound: float | None = None,
) -> tuple[CandidatePair, str | None]:
    """
    Price one pair off its two order books, as live enrichment does.

    The bot trades time-series pairs only, and nothing forms any other kind,
    so a pair of another type is refused first, before either book is read,
    with one WARNING (ENRICH_NOT_TIME_SERIES). A time-series pair has its two
    legs' asks matched level by level; the levels under the pair's price-sum
    ceiling that still have an edge after the fee are kept, and each leg is
    priced at its average fill over the most contracts the largest Kelly
    share could buy (never more than the cash). A time-series pair also needs
    a YES ask on the later book, neither book crossed (a crossed book's YES
    ask sits below its own YES bid), and a spread the run's spread rule
    accepts. Once a time-series pair is priced and the later book has a YES
    ask, it also records the mid spread at the tops of both books
    (CandidatePair.mid_spread, config.time_series_mid_spread), the input the
    sizer's forecast reads, and the four asks it read it from
    (CandidatePair.top_asks: the earlier market's YES ask and NO ask, then
    the later market's), whether or not a check then refuses the pair.
    The mid spread reads the best level of all four sides of the two books (a
    side is one market's YES bids or its NO bids), each at half weight and at
    whatever quantity rests there: the two the legs buy from, and the two
    neither leg buys from — the earlier market's YES bids, which the
    earlier-book crossed check reads too, and the later market's NO bids,
    whose complement is the reference YES ask. validate_pair_price never
    re-checks the mid spread before the orders go out. A pair priced this far
    also carries the later market's YES asks (CandidatePair.unwind_levels,
    from those same NO bids): the sellers an unwind of its NO leg would buy
    from, which the sizer counts under the unwind's loss cap at each size it
    tests (DR-80). When, at the most the pair could buy (at the written
    prices), those asks could buy back fewer NO contracts than that, a
    tradeable pair gets one INFO line giving both numbers. It needs no client:
    enrich_with_orderbook_prices fetches the books and calls it once per pair.

    Args:
        pair (CandidatePair): A tradeable time-series pair; any other pair type
            is refused.
        ob_a (dict): market_a's book, {"yes": YES bids, "no": NO bids}, in dollars.
        ob_b (dict): market_b's book, the same shape.
        portfolio_value_cents (int): Cash plus open positions' value, in cents.
        settings (LiveSettings): Keyword-only. The run's settings.
        cash_cents (int | None): Keyword-only. The cash on hand in cents; None means it is all cash.
        log (Callable): Keyword-only. Takes each of this function's own lines as
            log(level, msg, *args); logging.log by default. The book reader's
            WARNING about unusable bid levels (_bids_to_ask_levels) still goes
            to the logging module.
        bound (float | None): Keyword-only. For the backtest alone: a live
            run never passes one. The largest share of the portfolio value
            the pair could get under a rule other than Kelly's, after the size
            cap: above 0, at most 1. It decides how many contracts the book is
            read for, and must be no smaller than any share the sizer is then
            asked for. None uses the largest Kelly share
            (config.max_kelly_fraction).

    Returns:
        tuple[CandidatePair, str | None]: The re-priced pair, and why it was
            refused (an ENRICH_* code — ENRICH_NOT_TIME_SERIES for a pair of
            another type, returned with only tradeable changed — or config's
            SPREAD_* code for a refused spread; the first check that failed).
            None when it is tradeable.
    """
    # The bot trades time-series pairs only, and nothing forms any other kind:
    # a pair of another type here is a bug, refused before its books are read
    if pair.pair_type != "time_series":
        log(logging.WARNING,
            "Pair %s not priced from its order books: its type is %r, not a "
            "time-series pair, and the bot trades time-series pairs only",
            pair_log_name(pair), pair.pair_type)
        return dc_replace(pair, tradeable=False), ENRICH_NOT_TIME_SERIES

    # Derive the ask levels each leg would consume — each buy fills against
    # the OPPOSITE-side bids of ITS OWN market, and which market carries the
    # NO leg comes from leg_sides (see _leg_ask_levels)
    no_levels, yes_levels = _leg_ask_levels(pair, ob_a, ob_b)

    # Merge-pair the NO and YES depth levels into (yes_price, no_price, qty) tuples
    paired     = _pair_orderbooks(no_levels, yes_levels)

    # Keep only contract pairs whose combined fill price leaves the run's
    # entry floor — see _pair_max_sum for the exact ceiling.
    max_sum    = _pair_max_sum(pair, settings)
    qualifying = [
        (yp, np_, qty)
        for yp, np_, qty in paired
        if yp + np_ <= max_sum + PRICE_EPSILON
    ]

    # Keep the prefix that still has an edge after the fee, as validate_pair_price does
    before = len(qualifying)
    yes_mult, no_mult = _side_fee_multipliers(pair)
    qualifying = _levels_with_edge_after_fee(
        qualifying, yes_multiplier=yes_mult, no_multiplier=no_mult)
    if before and not qualifying:
        log(logging.INFO,
            "No contract pair for %s keeps an edge after the fee — skipping",
            pair_full_name(pair))
        return dc_replace(pair, tradeable=False), ENRICH_NO_EDGE_AFTER_FEE

    if not qualifying:
        # No depth available at the required gap — mark untradeable to skip execution
        log(logging.INFO,
            "No qualifying contract pairs for %s after price gap filter — skipping",
            pair_full_name(pair))
        return dc_replace(pair, tradeable=False), ENRICH_NO_QUALIFYING

    # Orient the levels into MARKET order — (market_a's leg price,
    # market_b's leg price, qty) — so everything downstream reads them the
    # way leg_prices reads the pair's scalars. leg_sides is the only source
    # of truth for which market buys which side.
    side_a, _side_b = leg_sides(pair.pair_type)
    a_is_no = side_a == "no"
    depth_levels = tuple(
        (np_, yp, q) if a_is_no else (yp, np_, q) for yp, np_, q in qualifying
    )

    total_qty = sum(qty for _, _, qty in qualifying)
    # Average only over the most contracts the largest possible Kelly share
    # could buy at the book's best price (never more than the cash), not the
    # whole book. For time-series pairs this limit holds only because of the
    # checks below. With per-category k on, that share is the largest any
    # pair of the run could be sized at (config.max_kelly_fraction reads the
    # table's smallest k), so a pair whose own k is higher can be averaged
    # over more contracts than it could buy (max_kelly_fraction's docstring
    # says what that changes). A bound handed in takes that share's place
    best_a, best_b, _ = depth_levels[0]
    if bound is None:
        bound = max_kelly_fraction(pair.pair_type, settings)
    affordable = max_affordable_pairs(portfolio_value_cents, best_a + best_b, bound,
                                      cash_cents=cash_cents)
    # The smaller of the two first, so a total too large for a whole number
    # (two levels of 1e308 contracts add up to infinity) is capped at
    # affordable, never handed to int()
    cap = int(min(total_qty, affordable))
    fills = prefix_fill_prices(depth_levels, cap)

    if fills is None:
        # cap < 1: the budget cannot afford one contract pair, or the book
        # holds under one contract of qualifying depth. Drop the pair rather
        # than write max_contracts=0, which compute_trade reads as UNCAPPED
        # — the sub-one-contract hole that overloaded sentinel used to have.
        # Both figures are named because they are different faults with
        # different fixes (add funds vs. the book is too thin), and the
        # binding one is whichever is smaller. A bound of 0 gets its own
        # wording: only 1 - k rounding to 0 (k = 1) makes one, since a
        # time-series pair's per-trade cap is never 0. With per-category k
        # or K by days on, the bound reads the smallest k the run's table
        # gives any pair (config.max_kelly_fraction), so the line names the
        # table: every k in it is 1, and the run's own k is not read.
        why = ""
        if bound == 0:
            k_text = ("every k in the per-category k table is 1.00"
                      if settings.category_k is not None
                      else "every k in the K by days table is 1.00"
                      if settings.k_by_days is not None
                      else f"k = {settings.interval_discount:.2f}")
            why = (
                f"; the per-trade bound is 0 ({k_text}: "
                "time-series Kelly cannot be positive)"
            )
        # If the cash, not the portfolio share, limited the budget, say so
        if affordable < 1 and _cash_binds(portfolio_value_cents, bound, cash_cents):
            why += f"; the ${cash_cents / 100:.2f} of cash binds"
        log(logging.INFO,
            "No affordable contract pairs for %s — %.2f contract(s) rest at "
            "the gap and the budget affords %d%s; skipping",
            pair_full_name(pair), total_qty, affordable, why)
        return dc_replace(pair, tradeable=False), (
            ENRICH_UNAFFORDABLE if affordable < 1 else ENRICH_THIN_BOOK)

    # Back to SIDE order ("the YES leg"/"the NO leg") for the code below
    avg_yes, avg_no = (fills[1], fills[0]) if a_is_no else (fills[0], fills[1])

    # The later market's YES asks, read fresh from the book already in hand:
    # the sellers an unwind of the NO leg would buy from (DR-80). Their best
    # is the REFERENCE quote, the later market's YES ask: the spread rule
    # below tests it against the fills, and it is half of that market's
    # midpoint in the mid spread the sizer's forecast reads, so a scan-time
    # value would test and price a quote that has moved.
    unwind_levels = tuple(_no_leg_yes_asks(pair, ob_a, ob_b))
    ref_yes = unwind_levels[0][0] if unwind_levels else None

    # Why the pair is refused, the first check that fails (None: tradeable)
    refused = None
    direction_ok = True
    # pair_gap_days: a same-event ladder is tiered on its STATED gap (DR-73)
    gap = pair_gap_days(pair)
    # The earlier market's best NO ask (1 - its best YES bid), from the
    # YES-bid side of its book: one of the two sides neither leg buys
    # from (the other, the later market's NO bids, gives ref_yes above).
    # Read for its midpoint and the crossed-book check below. 1.0 (a bid
    # of 0) when it has none, which can only lower its midpoint
    a_no_asks = _bids_to_ask_levels(ob_a["yes"], _pair_ticker(pair, "market_a"))
    no_ask_a = a_no_asks[0][0] if a_no_asks else 1.0
    # The earlier market's best YES ask: the top of the YES leg's levels
    yes_ask_a = yes_levels[0][0]
    if ref_yes is None:
        # Nothing prices the in-between mass now: with no YES ask on the
        # later book there is no midpoint for it, so no mid spread for the
        # forecast and no fresh quote for the spread rule. Fail CLOSED.
        # backtester._find_entry does not mirror this (CLAUDE.md: "Known
        # residual of the live spread rule").
        direction_ok = False
        refused = ENRICH_NO_REFERENCE
        log(logging.WARNING,
            "Pair %s dropped: the later contract has no YES ask on its book "
            "(no resting NO bids), so nothing prices its in-between mass now",
            pair_full_name(pair))
    elif ref_yes + no_levels[0][0] < 1.0 - PRICE_EPSILON:
        # no_levels[0][0] is the later market's best NO ask, 1 - its best
        # YES bid; a YES ask below that bid is a crossed book. Its midpoint
        # then sits below its YES bid, and Kelly could exceed 1 - k
        # (config.max_kelly_fraction relies on this check)
        direction_ok = False
        refused = ENRICH_CROSSED
        log(logging.WARNING,
            "Pair %s dropped: the later contract's YES ask %.4f sits below "
            "its own YES bid %.4f — a crossed book",
            pair_full_name(pair), ref_yes, 1.0 - no_levels[0][0])
    elif yes_ask_a + no_ask_a < 1.0 - PRICE_EPSILON:
        # The earlier market's YES ask below its own YES bid (1 - no_ask_a):
        # a crossed book, whose midpoint sits above its YES ask, and Kelly
        # could exceed 1 - k (config.max_kelly_fraction relies on this check)
        direction_ok = False
        refused = ENRICH_CROSSED
        log(logging.WARNING,
            "Pair %s dropped: the earlier contract's YES ask %.4f sits below "
            "its own YES bid %.4f — a crossed book",
            pair_full_name(pair), yes_ask_a, 1.0 - no_ask_a)
    else:
        # Positivity and the floor are tested on the YES-ask gap at the
        # YES leg's fill (the prefix average the order pays), the ceiling
        # on the TOP of the book. Past the guards above, the price-sum
        # ceiling implies the floor to within 2 * PRICE_EPSILON and the
        # edge cut leaves a spread above the fee, so only the ceiling is
        # live here; the other two stay as defence (TS-34).
        basis = f"fresh reference ask {ref_yes:.4f}"
        refusal = time_series_spread_refusal(ref_yes - avg_yes, gap, settings)
        if refusal is None:
            refusal = time_series_spread_refusal(
                ref_yes - qualifying[0][0], gap, settings)
        direction_ok = refusal is None
        refused = refusal
        if refusal == SPREAD_NOT_POSITIVE:
            log(logging.WARNING,
                "Pair %s dropped: the later contract no longer prices above "
                "the YES leg fill %.4f — %s", pair_full_name(pair), avg_yes, basis)
        elif refusal == SPREAD_BELOW_FLOOR:
            log(logging.WARNING,
                "Pair %s dropped: pB - pA %.4f at the YES leg fill is under the "
                "%.2f entry floor — %s", pair_full_name(pair), ref_yes - avg_yes,
                live_time_series_floor(gap, settings), basis)
        elif refusal == SPREAD_ABOVE_CEILING:
            log(logging.WARNING,
                "Pair %s dropped: pB - pA %.4f at the top of the book exceeds "
                "the spread band's %g ceiling — %s", pair_full_name(pair),
                ref_yes - qualifying[0][0], settings.spread_band[1], basis)

    # Re-validate tradeability at the depth-weighted prices (the pair may still be
    # unprofitable if all qualifying contracts are at the edge of the gap threshold).
    profitable = (1.0 - avg_no - avg_yes) > fee_per_pair_approx(
        avg_no, avg_yes, multiplier_a=no_mult, multiplier_b=yes_mult)

    if not profitable:
        # Kept as its own arm so this line only ever reports the profitability
        # verdict — a direction drop has already logged its own WARNING above
        log(logging.INFO,
            "Pair %s unprofitable after depth adjustment: avg_no=%.3f avg_yes=%.3f",
            pair_full_name(pair), avg_no, avg_yes)
        if refused is None:
            refused = ENRICH_UNPROFITABLE

    new_tradeable = profitable and direction_ok

    # Replace the LEG prices and contract count with depth-accurate values:
    # pA (the YES leg, on the earlier market) and nB (the NO leg, on the
    # later one), the fields leg_prices() reads; strategy.py sizes the final
    # Kelly trade on them
    leg_updates = {"pA": avg_yes, "nB": avg_no}
    # pB is the later market's YES ask, not a leg price: written fresh
    # from the book, the quote the spread rule above tested. Left alone
    # when None, which has dropped the pair above.
    if ref_yes is not None:
        leg_updates["pB"] = ref_yes
        # The mid spread at the tops of both books, the input the sizer's
        # forecast reads (DR-78): the later market's YES ask and NO ask,
        # and the earlier one's, read above (config.time_series_mid_spread,
        # the one definition)
        leg_updates["mid_spread"] = time_series_mid_spread(
            yes_ask_a, no_ask_a, ref_yes, no_levels[0][0])
        # The same four asks, in the same order, kept on the pair for model
        # mode's 2-cent check of a purchase or add-on (model_live.score_pairs
        # hands them to config.quotes_held), which compares the tops of the
        # books, never the average fills
        leg_updates["top_asks"] = (yes_ask_a, no_ask_a, ref_yes, no_levels[0][0])
    if new_tradeable:
        # How many NO contracts the later market's YES asks could buy back
        # within the unwind's loss cap at the most this pair could buy (cap
        # contract pairs at the averaged prices just written, DR-80). The
        # sizer checks again at each size it tests, at that size's own
        # price, so this is a measurement, not the trade's limit; it is
        # logged only when it falls short of cap
        reach = unwind_reach(pair, unwind_levels, *fills)
        if reach < cap:
            log(logging.INFO,
                "Pair %s: at the most it could buy, %d contract pair(s) at an "
                "average NO price of %.4f, the YES asks on the later market could "
                "close %.2f NO contract(s) within the %d-cent loss cap trades are sized for",
                pair_full_name(pair), cap, avg_no, reach,
                ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT)
    return dc_replace(
        pair,
        tradeable=new_tradeable,
        # How many contracts the prices just written are valid for — the
        # bound compute_trade's own depth clamp then honours
        max_contracts=cap,
        depth_levels=depth_levels,
        # The sellers an unwind of the NO leg would buy from, which the sizer
        # counts under the loss cap at each size it tests (DR-80); () when
        # there are none, which leaves no size the sizer can buy
        unwind_levels=unwind_levels,
        **leg_updates,
    ), refused


def enrich_with_orderbook_prices(
    client: Any, pairs: list, portfolio_value_cents: int, *,
    settings: LiveSettings | None = None, cash_cents: int | None = None,
) -> list:
    """
    Check each pair against its live order books and price it at what the account could really pay.

    For each tradeable pair, fetches both order books and prices the pair with
    _enrich_pair, which matches the two legs' asks level by level, keeps the
    levels whose combined price leaves the required gap, and stops at the
    first level with no edge left after the fee.
    The leg prices become the average fill price over the contracts this trade
    could afford: at most what the largest possible Kelly share of the
    portfolio value buys at the book's best price, and never more than the
    cash. The kept levels are stored on the pair (depth_levels) so
    compute_trade can price any count, and max_contracts is the number of
    contracts the prices are for. A time-series pair also fails when the later
    market shows no YES ask, either market's YES ask sits below its own YES
    bid (a crossed book), or the spread rule refuses it. A time-series pair
    priced at its fills with a YES ask on the later book also carries its mid
    spread (mid_spread), which the sizer's forecast reads. _enrich_pair
    refuses a pair of any other type, with one WARNING, before it reads the
    books (the bot trades time-series pairs only). A pair that fails a check
    is marked tradeable=False.

    Args:
        client (Any): Kalshi client used to fetch order books (each fetched once per call).
        pairs (list): CandidatePairs; one already marked tradeable=False is passed through unchanged.
        portfolio_value_cents (int): Cash plus open positions' value, in cents; required, as it limits how much of the book is averaged.
        settings (LiveSettings | None): Keyword-only. The run's settings; None reads config.py's (tests only).
        cash_cents (int | None): Keyword-only. The cash on hand in cents; None means it is all cash. Hand compute_trade the same value.

    Returns:
        list: One CandidatePair per input, in order, with prices, tradeable, max_contracts and depth_levels set from the books (and mid_spread, for a time-series pair priced at its fills with a later YES ask, and unwind_levels, the later market's YES asks, for one priced at its fills).
    """
    # Resolved once, so every pair below is judged under one rule
    settings = live_settings() if settings is None else settings

    # Cache order books by ticker to avoid fetching the same book twice
    # when the same market appears in multiple pairs
    ob_cache: dict[str, dict | None] = {}

    def get_ob(ticker: str) -> dict | None:
        if ticker not in ob_cache:
            # Fetch the order book from the Kalshi API and cache the result
            ob_cache[ticker] = _fetch_orderbook(client, ticker)
        return ob_cache[ticker]

    enriched = []
    for pair in pairs:
        # Non-tradeable pairs (failed best-ask check) are passed through unchanged —
        # they still appear in the dev simulation Excel sheet for transparency
        if not pair.tradeable:
            enriched.append(pair)
            continue

        ob_a = get_ob(pair.market_a.ticker)
        ob_b = get_ob(pair.market_b.ticker)

        if ob_a is None or ob_b is None:
            # If either order book is unavailable we cannot validate depth, so
            # mark the pair non-tradeable. Passing best-ask prices through with
            # tradeable=True would let strategy.compute_trade size against unbounded
            # depth (max_contracts=0 is treated as "no cap" downstream) — the
            # opposite of what pre_execution_check is meant to catch.
            logging.warning(
                "Orderbook unavailable for %s — marking non-tradeable",
                pair_full_name(pair),
            )
            enriched.append(dc_replace(pair, tradeable=False))
            continue

        # Price the pair off its two books, a step that needs no client
        priced, _refusal = _enrich_pair(pair, ob_a, ob_b, portfolio_value_cents,
                                        settings=settings, cash_cents=cash_cents)
        enriched.append(priced)

    # The run's pair choice, and how many pairs' books it read: one a question at
    # the widest gap, every tradeable pair of a question at the other
    logging.info("Pair choice: %s | pairs priced from their order books: %d",
                 PAIR_CHOICE_LABELS[settings.pair_choice], sum(1 for p in pairs if p.tradeable))
    tradeable_after = sum(1 for p in enriched if p.tradeable)
    logging.info(
        "Orderbook depth check: %d/%d pairs remain tradeable after price gap filter",
        tradeable_after,
        sum(1 for p in pairs if p.tradeable),
    )
    return enriched


def _log_rechecked_prices(spec: Any, paired: list[tuple[float, float, float]]) -> None:
    """
    Log one trade's scanned leg prices beside the prices its fresh books give now.

    validate_pair_price calls this once per trade, right after it reads both
    order books again and before it decides anything, so every trade the
    re-check sees leaves one INFO line in the run log, whether it then passes
    or is dropped. That line is how a run's log shows a price that moved
    between the scan and the orders without moving far enough to drop the
    trade.

    Both prices are a leg's average over the trade's own contract count
    (spec.x), the way the sizer priced it: the scanned price is the one stored
    on the pair (leg_prices), and the fresh price is prefix_fill_prices over
    the fresh books. The fresh books are read before the gap and fee filters,
    so a trade that is then dropped still shows how far its prices went. The
    line ends "unchanged" when both legs are within config.PRICE_EPSILON of
    their scanned prices; otherwise "moved", with how much more or less one
    contract pair (one contract on each leg) now costs. When the fresh books
    no longer hold the full count, the line says so and gives no fresh price.

    Args:
        spec (Any): The TradeSpec about to be sent; its pair and its count x
            (whole contracts per leg, >= 1).
        paired (list[tuple[float, float, float]]): The fresh books' levels
            from _pair_orderbooks: (YES leg price, NO leg price, contracts),
            prices in dollars, cheapest first.
    """
    pair = spec.pair
    side_a, side_b = leg_sides(pair.pair_type)
    scanned_a, scanned_b = leg_prices(pair)
    # Put each level in market order (market_a's leg first), the order the
    # sizer's prices are stored in; leg_sides says which market buys NO
    a_is_no = side_a == "no"
    levels = [(np_, yp, q) if a_is_no else (yp, np_, q) for yp, np_, q in paired]
    # Each leg's average over the trade's own count, from the fresh books
    fresh = prefix_fill_prices(levels, spec.x)
    leg_a = f"{side_a.upper()} on {pair.market_a.ticker} scanned ${scanned_a:.4f}"
    leg_b = f"{side_b.upper()} on {pair.market_b.ticker} scanned ${scanned_b:.4f}"
    if fresh is None:
        held = sum(q for _, _, q in levels)
        logging.info(
            "Pre-execution prices for '%s', %d contract(s) per leg: %s; %s — the "
            "thinner book now holds only %.1f of them, so there is no fresh price",
            pair.canonical_title, spec.x, leg_a, leg_b, held)
        return
    fresh_a, fresh_b = fresh
    if (abs(fresh_a - scanned_a) <= PRICE_EPSILON
            and abs(fresh_b - scanned_b) <= PRICE_EPSILON):
        verdict = "unchanged"
    else:
        # The change in what one contract on each leg costs together
        change = (fresh_a + fresh_b) - (scanned_a + scanned_b)
        if change > PRICE_EPSILON:
            verdict = f"moved: one contract pair now costs ${change:.4f} more"
        elif change < -PRICE_EPSILON:
            verdict = f"moved: one contract pair now costs ${-change:.4f} less"
        else:
            verdict = "moved: one contract pair costs the same in total"
    logging.info(
        "Pre-execution prices for '%s', %d contract(s) per leg: %s, now $%.4f; "
        "%s, now $%.4f — %s",
        pair.canonical_title, spec.x, leg_a, fresh_a, leg_b, fresh_b, verdict)


def validate_pair_price(client: Any, spec: Any, *, settings: LiveSettings | None = None) -> bool:
    """
    Re-fetch both order books for a TradeSpec immediately before execution and
    confirm the gap threshold still holds at the required contract depth.

    The bot trades time-series pairs only, and nothing forms any other kind,
    so a pair of another type is refused first, before the settings are
    resolved or either book is fetched. Otherwise it returns True only if
    qualifying depth >= spec.x contracts remain at the pair's price-sum
    ceiling (_pair_max_sum), over the levels that keep an edge after the fee
    (_levels_with_edge_after_fee). The pair also fails CLOSED with no YES ask
    on the later book and is refused above the band's ceiling on the fresh
    top of book; the price-sum ceiling implies the floor on an uncrossed
    book. A False result means prices have moved since the scan (or the pair
    is not time-series) and the trade should be skipped. Every False return
    is logged here, once, at WARNING, with its reason — callers must not log
    the drop again.
    Once both books are read, before any price check, it logs one INFO line
    with each leg's scanned and fresh prices (_log_rechecked_prices), so a
    price that moved without dropping the trade still shows in the run log.
    Last, it checks that an unwind of the NO leg could buy all of that leg's
    contracts back within the loss cap from the later market's YES asks on
    the fresh book, at the NO price the trader is about to send (unwind_reach,
    DR-80). The count is the NO leg's (spec.y when market_b buys NO, as
    leg_sides says), the count the trader's unwind closes. A shortfall drops
    the trade with one WARNING; a trade that passes logs one INFO line
    naming the reach.

    Args:
        client: Authenticated KalshiClient from auth.build_client().
        spec: TradeSpec whose pair prices should be re-validated.
        settings (LiveSettings | None): Keyword-only. The run's toggles; None
            resolves config.live_settings() (tests and direct calls only: a
            live run hands the run's settings).

    Returns:
        bool: True if the pair still qualifies; False if it is not a
            time-series pair, prices moved, an unwind could not buy the NO leg
            back within the loss cap, or order books are unavailable.
    """
    # The bot trades time-series pairs only, and nothing forms any other kind:
    # a pair of another type at the last check before its orders is a bug,
    # refused before either book is fetched
    if spec.pair.pair_type != "time_series":
        logging.warning(
            "Pre-execution check failed for %s — its type is %r, not a time-series "
            "pair, and the bot trades time-series pairs only; dropping",
            pair_log_name(spec.pair), spec.pair.pair_type)
        return False

    # The run's toggles, or config's when none are handed in
    settings = live_settings() if settings is None else settings
    pair   = spec.pair
    ob_a   = _fetch_orderbook(client, pair.market_a.ticker)
    ob_b   = _fetch_orderbook(client, pair.market_b.ticker)

    if ob_a is None or ob_b is None:
        logging.warning(
            "Pre-execution orderbook unavailable for %s — dropping",
            pair_full_name(pair),
        )
        return False

    # Same side selection as enrichment: each leg consumes its own market's
    # opposite-side bids, and the NO leg's market comes from leg_sides
    no_levels, yes_levels = _leg_ask_levels(pair, ob_a, ob_b)
    paired     = _pair_orderbooks(no_levels, yes_levels)
    # One INFO line per trade with its scanned and fresh leg prices, before any
    # check, so the log shows a price that moved even when the trade still passes
    _log_rechecked_prices(spec, paired)
    # The scan-time price-sum ceiling: the trade must still qualify now
    max_sum    = _pair_max_sum(pair, settings)
    qualifying = [
        (yp, np_, qty)
        for yp, np_, qty in paired
        if yp + np_ <= max_sum + PRICE_EPSILON
    ]

    if not qualifying:
        # WARNING, not INFO: this is a SELECTED trade being dropped seconds
        # before submission. This is the single log line for the drop —
        # pre_execution_check deliberately does not log a second one.
        logging.warning(
            "Pre-execution check failed for %s — gap no longer qualifies; dropping",
            pair_full_name(pair),
        )
        return False

    # The edge cut enrichment prices with. At a floor of 0 the 1.0 ceiling above checks
    # no edge, so this is then the only edge re-check before submission.
    yes_mult, no_mult = _side_fee_multipliers(pair)
    qualifying = _levels_with_edge_after_fee(
        qualifying, yes_multiplier=yes_mult, no_multiplier=no_mult)
    if not qualifying:
        logging.warning(
            "Pre-execution check failed for %s — no contract pair on the book now "
            "keeps an edge after the fee; dropping", pair_full_name(pair))
        return False

    # The later market's YES asks now: the sellers an unwind of the NO leg
    # would buy from (DR-80), whose best is the reference quote
    unwind_now_levels = tuple(_no_leg_yes_asks(pair, ob_a, ob_b))
    ref_now = unwind_now_levels[0][0] if unwind_now_levels else None
    if ref_now is None:
        # Fail CLOSED, as enrichment does: nothing prices the in-between mass
        logging.warning(
            "Pre-execution check failed for %s — the later contract has no YES "
            "ask on its book now; dropping", pair_full_name(pair))
        return False
    # The band's ceiling on the fresh top of book, as enrichment tests it
    spread = ref_now - qualifying[0][0]
    if (time_series_spread_refusal(spread, pair_gap_days(pair), settings)
            == SPREAD_ABOVE_CEILING):
        logging.warning(
            "Pre-execution check failed for %s — pB - pA %.4f at the top of the "
            "book now exceeds the spread band's %g ceiling; dropping",
            pair_full_name(pair), spread, settings.spread_band[1])
        return False

    # Require enough depth for the full contract count at or under each leg's
    # limit price (TS-08): a fill-or-kill order buys nothing resting above its
    # limit. The limits come from the prices the trader is about to send
    # (leg_prices(spec.pair)), not from a new average of this book.
    side_a, side_b = leg_sides(pair.pair_type)
    price_a, price_b = leg_prices(spec.pair)
    cap_a = float(v2_effective_cap(f"buy_{side_a}", price_a, pair.market_a))
    cap_b = float(v2_effective_cap(f"buy_{side_b}", price_b, pair.market_b))
    # qualifying is in SIDE order (yes, no, qty); orient the caps to match
    cap_yes, cap_no = (cap_b, cap_a) if side_a == "no" else (cap_a, cap_b)
    total_qty = sum(
        qty for yp, np_, qty in qualifying
        if yp <= cap_yes + PRICE_EPSILON and np_ <= cap_no + PRICE_EPSILON
    )

    if total_qty < spec.x:
        logging.warning(
            "Pre-execution check failed for %s — only %.1f contracts reachable at the"
            " FoK limit (need %d); dropping",
            pair_full_name(pair), total_qty, spec.x,
        )
        return False

    # The unwind's reach (DR-80): if the YES leg does not fill, the NO leg is
    # bought back from the later market's YES asks, so the NO leg's count must
    # fit under the loss cap at the NO price the trader is about to send.
    # Counts follow the market (spec.x is market_a's, spec.y market_b's), so
    # the NO leg's count is the one on the market leg_sides gives NO: the
    # count the trader's unwind closes (trader._ordered_legs). A TradeSpec
    # always has y, equal to x for a time-series pair (each leg buys the same
    # count); a bare stub carrying only x reads as x
    no_count = spec.x if side_a == "no" else getattr(spec, "y", spec.x)
    unwind_now = unwind_reach(pair, unwind_now_levels, price_a, price_b)
    if unwind_now < no_count:
        logging.warning(
            "Pre-execution check failed for %s — the YES asks on the later market "
            "could close only %.1f of the %d NO contracts within the %d-cent "
            "loss cap trades are sized for; dropping",
            pair_full_name(pair), unwind_now, no_count,
            ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT)
        return False
    # One INFO line for every trade that passes, so a run's log shows how
    # much room the unwind had (a drop logs only its WARNING above)
    logging.info(
        "Unwind reach for %s: the YES asks on the later market could close %.1f "
        "NO contract(s) within the %d-cent loss cap; the trade holds %d",
        pair_full_name(pair), unwind_now, ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT, no_count)

    return True
