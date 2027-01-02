"""
File: config.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Central store for all tunable constants, file paths, and fee-formula helpers
    used throughout the kalshi_betting package. Every threshold that controls
    whether a pair is traded, how large a position is, or how fees are estimated
    lives here so they can be adjusted without touching business logic in other
    modules. Both the live trading pipeline (main.py) and the backtest pipeline
    (backtest.py, backtester.py) import from this file.

Dependencies:
    No project imports. Imported by _http.py, auth.py, scanner.py, strategy.py,
    trader.py, reporter.py, historical.py, backtester.py, dashboard.py,
    backtest.py, seller.py, scheduler.py, treasury.py, run_lock.py,
    data_pull.py,
    depth_model.py, live_portfolio.py, pair_features.py, pair_db.py, model_lab.py and main.py — plus three standalone, human-run tools kept deliberately
    outside the pipeline's import graph: the verification CLI (see
    CLAUDE.md's pipeline-isolation rule), defaults_server.py, the local pages
    that save the live defaults and start live trading runs with them, and
    live_dashboard.py, the read-only local server of the dashboard's tab page
    (its Portfolio, Backtest, Trading, Scheduler, Data, Pairs and Models
    tabs, and a Run tab once a run starts; the Trading, Scheduler and Run
    tabs frame defaults_server.py's pages).

Notes:
    PROJECT_ROOT is derived from __file__ so the package works correctly on any
    machine regardless of where the repo is cloned.
    The sandbox URL (demo-api.kalshi.co) requires a completely separate account
    registered at demo.kalshi.co — the production API key will return 401 there.
    The saved live defaults (LIVE_DEFAULTS_FILE, live_defaults.json in the repo
    root), which every live run starts from, are read and written here too:
    read_saved_live_defaults and live_defaults read the file, and
    save_live_defaults writes it (on defaults_server's Confirm and save, or
    Confirm and trade). The toggle constants here are the backtest's k and
    caps and the fallback live_settings() returns, never a live run's
    defaults. The runs defaults_server starts keep their files under
    LIVE_RUNS_DIR, which the server reads at call time, so tests redirect it.
    The sell rule's tests (take_profit_reached, reached_every_check,
    days_to_maturity) live here, where seller.py may import them, so live
    selling and the backtest apply the same arithmetic. The rule that trims
    a held pair to its Kelly size (held_pair_win_prob, kelly_hold_fraction,
    kelly_trim_count) lives here too, with the two tests a rebalance (an
    add-on to a held pair, or a trim of one) must pass first: that the
    pair's price has moved far enough, up or down, since its last trade
    (pair_price_move, price_move_reached), and that enough days have passed
    since that trade (rebalance_min_days, rebalance_rested). The backtest,
    seller.plan_trims (live trims) and seller.plan_add_ons (live add-ons)
    call them; trade_day is for live rebalancing only, and kelly_trim_bids
    for live trims only. A live run's switch and minimum
    are LiveSettings.rebalance and min_price_move: with rebalance on, a
    production run both trims held pairs (and lone legs: the later market of
    a time-series pair, still held after the earlier one paid out $0) and may
    add to them.
    The share of the account a pair gets under a weighting other than Kelly
    (weighted_share, largest_weighted_share: equal risk and maximum Sharpe)
    lives here too. Live runs size by Kelly alone and read neither.
    Per-category k (DR-81) lives here too: a table the backtest measures, one
    k per Kalshi category in each band of mid spread (KTable, which refuses a
    table too large to keep with its own KTableTooLarge), which a run
    carries as LiveSettings.category_k and the saved file holds as JSON
    (k_table_to_json, k_table_from_json). load_k_table_json is the one strict
    loader of a table's text (k_table_text, the text the backtest page also
    writes beside itself as K_TABLE_FILENAME, which read_k_table_file reads
    back for the defaults server's Trading tab), pair_interval_discount the
    rule that reads a pair's k from it (the run's single k while it is off),
    and pair_k_text the words a log line names that k and its source in.
    Model mode lives here too: a pin naming one trained model file by its
    SHA-256 fingerprint (ModelPin, which a run carries as LiveSettings.model
    and the saved file holds as JSON: model_pin_to_json, model_pin_from_obj,
    model_pin_from_json). In model mode pair_interval_discount gives each
    pair the k at which the forecast is the model's chance of paying
    (model_interval_discount), and quotes_held is the one test that a
    pair's quotes have not moved more than MODEL_MAX_QUOTE_DRIFT since the
    model scored it. Every run mode takes model mode, real-money runs
    included.
    The model training's constants (MODELS_DIR and the files in it,
    MODEL_LABEL_SETTLE_DAYS, the gates, MODEL_PARAMS, MODEL_SEED and the
    rest of the "Model training" block) live here too, read by model_lab.py,
    with installed_model_libraries (the versions of Python and the model
    libraries, read through importlib.metadata, standard library only) and
    ModelEntry, a final model file's manifest entry, whose JSON form
    model_entry_to_json gives and model_entry_from_obj reads.
    read_model_manifest is the one reader that turns the models folder's
    manifest into entries (newest first; a missing or damaged file gives
    nothing and a damaged entry is skipped, never an error; model_lab's
    writer reads the file only to add to it), and check_model_pin checks
    a pinned model file without loading it: a regular file in MODELS_DIR,
    not a link, whose SHA-256 is the pin's, listed in the manifest, trained
    under the installed library versions. Both use the standard library only, so
    the defaults server and the scheduler can call them.
"""
import fcntl
import hashlib
import json
import math
import numbers
import operator
import os
import pathlib
import re
import stat
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, fields
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import BinaryIO, NamedTuple
from uuid import uuid4
from zoneinfo import ZoneInfo

# ── API base URLs ─────────────────────────────────────────────────────────────

# Production Kalshi REST API — requires a live account and real RSA credentials.
PROD_URL    = "https://api.elections.kalshi.com/trade-api/v2"

# Kalshi sandbox API — requires a SEPARATE account at demo.kalshi.co.
# The production API key is NOT accepted here; it will return 401.
SANDBOX_URL = "https://demo-api.kalshi.co/trade-api/v2"

# ── Connection retries and time limits under the Kalshi client ──────────────

# How many times the Kalshi client's connection library (urllib3) opens a new
# connection after one it could not open: refused, a DNS failure, a connect
# timeout or a failed TLS handshake (auth.build_client). Nothing of the request
# has been sent by then, so an order may be sent on the next connection; when
# the last of these fails too, the request fails without ever being sent.
KALSHI_CONNECT_RETRIES = 3

# How many times the connection library sends a GET again, at once and with no
# pause, after its connection dropped or its reply timed out (most often a
# kept-open connection Kalshi closed just as the request went out). It covers
# the single-shot position re-read, which has no retry of its own. A POST (an
# order, a sale or a transfer) is never sent again, whatever this is.
KALSHI_GET_RESENDS = 1

# The longest every request to Kalshi waits, in seconds: (to open the
# connection, TLS handshake included; for the reply). auth.build_client gives
# every request the client sends these unless its caller sets its own.
# Without a limit the connection library waits forever, so a connection that
# dies without being closed (a Wi-Fi change, a dropped route) could block the
# run for good: a filled NO leg would stay unhedged, and the live-run lock
# held, until the scheduler's kill for a run it started, and with no end for
# one started by hand or from the Trading tab. These limits are assumed to
# count only time the Mac is awake, so a run on a sleeping Mac still stops
# while it sleeps. The reply limit is the longest wait between two pieces of
# the reply, not for the whole reply, so a large page that keeps arriving is
# never cut off. A buy leg whose reply times out is an order whose outcome is
# unknown: it is judged by the change in the position, like any other, and
# never sent again. The live dashboard's own client passes its own limits,
# LIVE_KALSHI_TIMEOUT_SECONDS, which are kept.
KALSHI_REQUEST_TIMEOUT_SECONDS = (10, 60)

# How many times _http.api_call_with_retry tries a read again, per call of it
# (one page of a paginated read is one call), after Kalshi refused the read
# because its signature had expired (the reply below). Each request is signed
# with the time it is built, and Kalshi refuses one that reaches it too long
# after that: for example a read the connection library sends again,
# unchanged, after its kept-open connection turned out dead while the
# computer slept. The next try is signed anew, so one try is enough; a second
# expiry in the same call is raised (most often a wrong clock). Any other
# refusal (a wrong key, a bad signature) is never tried again. Orders, sales
# and transfers never go through api_call_with_retry, so none of them is ever
# sent again.
KALSHI_EXPIRED_SIGNATURE_RETRIES = 1

# What Kalshi sends back for a request whose signed time is too old: an HTTP
# 401 whose JSON body reads
# {"error": {"code": KALSHI_EXPIRED_SIGNATURE_ERROR_CODE, "message": ...}}
# (logged on 2026-12-13 as "HTTP 401 Unauthorized — header_timestamp_expired:
# header timestamp expired").
KALSHI_EXPIRED_SIGNATURE_HTTP_STATUS = 401
KALSHI_EXPIRED_SIGNATURE_ERROR_CODE  = "header_timestamp_expired"

# ── Filesystem paths ──────────────────────────────────────────────────────────

# Path to project root (where secrets.json and the PEM key live).
# Derived from __file__ so the package works on any machine after cloning.
PROJECT_ROOT = pathlib.Path(__file__).parent.parent

# Collision-suffix cap for create_new_output(). Past this many outputs competing
# for one name, the helper takes a uuid tail rather than looping further: the cap
# bounds a pathological retry, not how many outputs an operator may keep.
OUTPUT_NAME_MAX_ATTEMPTS = 100

# JSON file with API key IDs. Expected keys: "Kalshi-api-key" (prod) and
# optionally "dev_api_key" (sandbox). See README for the full format.
SECRETS_FILE = PROJECT_ROOT / "secrets.json"

# RSA private key PEM file used to sign Kalshi API requests.
PEM_FILE     = PROJECT_ROOT / "kalshi_private_key.pem"

# RSA private key PEM file for the sandbox (demo) account. Separate from prod
# because the sandbox account is registered independently at demo.kalshi.co.
DEV_PEM_FILE = PROJECT_ROOT / "kalshi_demo_private_key.pem"

# ── Trading parameters ────────────────────────────────────────────────────────

# The largest share of the portfolio value (cash plus open positions) one
# time-series trade may stake: a multiple of SIZE_CAP_STEP from 5% to 100%,
# where 1.0 means no cap. The backtest sizes with it (backtester copies it at
# import); a live run uses the saved live defaults' size_cap instead. At 1.0
# this file's k still holds a time-series pair to 1 - k = 20%
# (max_kelly_fraction), in the backtest and under live_settings(). Any other
# pair type gets a cap of 0 (pair_size_cap), so it is never sized.
BUDGET_FRACTION               = 1.0

# The most passes strategy's search for a pair's contract count may take
# (strategy._halving_search). The search halves the range of counts each pass,
# so 64 is far more than any range needs. If it were ever reached, the search
# logs a WARNING and uses the largest count that passed, or skips the pair if
# none did.
SIZE_SOLVE_MAX_ITERATIONS     = 64

# Tiered minimum YES ask price difference for time-series pairs, keyed by the
# deadline gap between the two legs. The LATER contract's YES ask must
# exceed the earlier's by at least the tier — later/earlier by close_time,
# or by STATED deadline for a same-event ladder (DR-73). That YES-ask gap is
# the entry rule's measure of the market-implied probability that the event
# first happens BETWEEN the two deadlines, the trade's single loss scenario
# (the forecast reads that probability at the midpoints instead,
# time_series_mid_spread). A wider deadline gap leaves more time for
# exactly that, so more of the market's in-between mass is genuine and a
# bigger price gap is demanded before the strategy disputes it:
#   gap <= SHORT_DEADLINE_GAP_DAYS (15 days)  -> MIN_PRICE_DIFF_SHORT_GAP (15%)
#   gap 16..MAX_DEADLINE_GAP_DAYS  (31 days)  -> MIN_PRICE_DIFF_LONG_GAP  (30%)
# Use min_price_diff_for_gap() below to pick the tier — never hardcode these.
MIN_PRICE_DIFF_SHORT_GAP      = 0.15
MIN_PRICE_DIFF_LONG_GAP       = 0.30

# Inclusive boundary (in calendar days) between the two time-series price-gap
# tiers: deadline gaps up to and including this many days use the short tier.
SHORT_DEADLINE_GAP_DAYS       = 15

# The BACKTEST's default time-series spread band (floor, ceiling) on pB - pA —
# (0.0, 1.0) is "no band": the floor is the deadline-gap tier alone and there
# is no ceiling; the LIVE band is TIME_SERIES_SPREAD_BAND. Read ONLY by
# time_series_spread_band(). No module outside config, backtester, backtest and
# dashboard may reference a band helper or constant, import one of those three
# modules or call min_price_diff_for_gap (the live path reaches the floor through
# live_time_series_floor) — pinned by tests/test_strategy.py::
# TestTimeSeriesKellyParity::test_ast_live_path_reads_toggles_only_through_live_settings.
BACKTEST_DEFAULT_SPREAD_BAND  = (0.0, 1.0)

# Band grid for the backtest's band x k scenario sweep, crossed with
# INTERVAL_DISCOUNT_SWEEP: 6 floors x 6 ceilings = 36 bands x 13 k = 468
# scenarios over ONE fetch. Read only by backtester._sweep_from_candidates
# (reached through run_backtest_sweep(band_sweep=True)), which runs one
# _find_entry pass per band — _find_entry applies ONE band per call, its
# spread_band resolved through time_series_spread_band — and then simulates
# every band at every k of the same k grid. Every floor sits below every
# ceiling, so all 36 bands are valid; every ceiling sits above both
# deadline-gap tiers, so no grid band empties a tier (see
# time_series_spread_band); and the default band above is a member, so a
# default run adds no 37th (an off-grid primary band does, as its own exact
# member).
# Cost measured 2026-09-23 on the DR-73 calibration corpus (10,733 time-series
# pairs, 10,530 with candles on both legs, start 2020-01-01, ladders on): ~1 s
# for ONE full time-series _find_entry pass (~91-97 us per pair across
# repeated runs, before and after _find_entry gained the band alike, at no
# band and at 0.30-0.60 and 0.40-0.50 — it scales with the window's pair
# count; 330 entries at no band, 183 at 0.30-0.60) and ~2-11 ms per
# simulation over its 330 entries (best of 3; it falls with the trade count,
# from 94 trades at k = 0.40 to none at k = 1.00). A band sweep pays the full
# pass ONCE (the tier-floors-off family below pays its own), at the no-band
# band, and every other band rescans only the pairs that entered there (every
# band's entries are a subset of the no-band band's — see
# backtester._sweep_from_candidates): on that corpus 330 of the 10,733 pairs,
# 0.056-0.073 s per band against 1.02-1.06 s for the full pass.
# The whole band sweep over that corpus (the production _sweep_from_candidates,
# measured 2026-09-23 with the pre-pass and the time-series population in
# place: 468 "all", 468 time-series, 468 ladder and 468 cross-event points,
# each "all" and time-series point's two halves, and an ex-top re-simulation
# on each of the 423 "all" and 423 time-series points with a traded event —
# the other 45 of each entered no trade — 4,590 simulations in all) took 26.4
# and 26.6 s in two runs, 3.2-3.3 s of it the entry passes (before the
# pre-pass and the time-series population, the 2,763-simulation sweep of the
# same corpus took 52.2 s, 37.7 s of it the entry passes), and kept 1,872 equity
# frames of ~138 KB each (2,460 daily rows), ~258 MB in all. A floor at or
# below a pair's tier is inert for it.
# The tier-floors-off family (run_backtest_sweep(tier_off_sweep=True), which
# backtest.py turns on together with the band sweep) enters and simulates
# again, with min_price_diff_for_gap's tier_floors=False, the 18 bands whose
# floor sits below a deadline-gap tier (floors 0, 0.20 and 0.25): a second
# full pass of its own at the no-band band, with the tiers off, plus 17
# rescans on the shipped grid, then 234 more "all" cells (18 bands x 13 k)
# and up to 234 in each of the other three populations (an empty one is
# skipped, as on the tier-on grid), with a split-half check on each "all" and
# "time_series" point and an ex-top re-simulation on each of those that
# traded an event.
# Measured 2026-09-26 on the same corpus (the production
# _sweep_from_candidates, start 2020-01-01, ladders on, zero API calls; all
# 234 cells of every population non-empty there):
# about 16 s more (42.8-44.4 s with it against 26.9-28.2 s without, over
# four runs each), 6.4-6.5 s of it the entry passes against 3.2-3.3 s (55
# passes against 37), 6,882 simulations against 4,590 — +2,292: 936 points,
# 936 halves and 420 ex-top re-simulations — and 2,808 kept equity frames
# against 1,872 (+936), 387.5 MB of frames against 258.3 MB (+129.2 MB of
# retained equity frames). Peak RSS is not quoted: it varied more between
# repeat runs of one setting than between the two settings. Every tier-on
# cell and k point (trade and win counts, final balance, mean return per
# trade, both halves, the ex-top check) and every band's calibration (the
# pooled row's n, realised rate, mean implied spread and k-hat; each
# bucket's label, tier, n and k-hat) came out identical to both the run
# without it and the code before it existed.
SPREAD_BAND_SWEEP_FLOORS      = (0.0, 0.20, 0.25, 0.30, 0.35, 0.40)
SPREAD_BAND_SWEEP_CEILINGS    = (0.50, 0.60, 0.70, 0.80, 0.90, 1.00)

# The held-pair close bound, in seconds: one hour. held_pair_kind (which
# tells live trimming whether two held markets are a time-series pair held as
# one) gives no kind to two held markets on two events that close within it
# of each other while either one's stated deadline cannot be read, so live
# trimming never trims them. They could be a same-title pair (one question
# listed by two different series, whose two markets close at one moment)
# whose wording Kalshi respelled on one market, which the wording checks
# would read as two deadlines. The hour rests on a recorded finding about
# close times (DR-74): one question listed by two series closes at one
# instant, while two different games close more than an hour apart.
# scanner.closes_apart is its one reader (a gap of exactly the bound counts
# as within it); scanner binds it by value, so a test patches scanner's copy,
# never config's.
HELD_PAIR_CLOSE_GAP_SECONDS = 60 * 60

# How many calendar days a paid-out contract may have closed from the deadline
# its wording states and still be read as having run to that deadline: one
# (a close is read in UTC, so a deadline's last evening in America is the next
# day there). A held contract whose partner on another event has paid out
# counts the days between their two deadlines from the closes only then: a
# partner that closed earlier or later no longer says how far apart they were.
# scanner.closed_on_its_deadline applies it, for a live trim
# (scanner.held_pair_gap_days) and the backtest's (backtester._lone_gap_days)
# alike; seller names it in a log line.
PAID_OUT_CLOSE_MAX_DAYS = 1

# Maximum number of calendar days allowed between the deadlines of the two legs
# in a time-series pair. The wider the gap, the more of the market-implied
# in-between probability (the later market's price minus the earlier one's) is
# genuine rather than mispricing; past a month there is too much room for the event to
# land between the deadlines for the trade to dispute the market's number.
# 31, not 30, because a month can have 31 days: in a ladder with a deadline at
# the end of each month, a limit of 30 would refuse every pair of neighbours
# whose later month is that long. The live finder and the backtest both read
# it, and so does the search for the later deadline that one model input
# compares a pair with (scanner.same_question_later). A change to it changes
# which pairs the pair database holds, the days K by days' last group covers
# and what a saved backtest measured, so it needs a new PAIR_DATA_FORMAT and
# BACKTEST_SWEEP_FORMAT. SALE_PARTNER_MAX_AGE_DAYS moves with it and must stay
# below 35
MAX_DEADLINE_GAP_DAYS         = 31

# The three groups of days between a pair's two deadlines, as inclusive
# (first, last) day counts, that K by days measures one k for each of
# (KByDays) and the backtest's k report counts its candidates in
# (backtester._interval_calibration). The edges come from the constants above,
# so no group straddles the two price tiers, and together the groups cover
# every pair the bot can buy. The shorter tier is split at 7 days because the
# measured k differs within it
DEADLINE_GAP_GROUPS: tuple[tuple[int, int], ...] = (
    (0, 7),
    (8, SHORT_DEADLINE_GAP_DAYS),
    (SHORT_DEADLINE_GAP_DAYS + 1, MAX_DEADLINE_GAP_DAYS),
)

# Whether the LIVE time-series finder may pair two rungs of ONE event's
# cumulative deadline LADDER (DR-73; the backtester mirrors it in DR-73c).
# Kalshi often lists a question's several deadlines as separate markets
# inside a SINGLE event — "Will SpaceX launch another Starship
# by Sep 23, 2026?" and "... by Oct 16, 2026?" are both KXSPACEXSTARSHIP-14 —
# and both finders refused every same-event candidate from the first commit
# until DR-73, on the rationale that a shared event ticker means multi-choice
# OPTIONS. That is true of an MVE event's option labels and false of a dated
# ladder, whose two rungs are the time-series premise itself: the earlier
# deadline's event nests inside the later one's. A ladder pair is ordered and
# tiered on the two STATED deadlines (scanner.stated_deadline /
# same_event_ladder), never on close_time, which a settled or single-instant
# event gives every rung alike.
#
# ON BY OPERATOR DECISION OF 2026-09-26, to make same-event ladder runs the
# default, live and backtest (it shipped False with DR-73). What the switch
# buys and what it puts at risk, measured rather than assumed — read this
# before relying on it. To turn it back off, set it False, re-pin
# tests/test_config.py::TestSameEventLadderSwitch to ship it off and reword
# this header, keeping the evidence below:
#
#   Nesting holds for ladders, and does not for the cross-event pairs. Over 284
#   cached day slices (257 archive, 27 live), 1,821 same-event cumulative
#   pairs read to two different stated deadlines and the impossible
#   A=YES/B=NO cell occurs 0
#   times (0 of the 975 at most 30 days apart). The CROSS-EVENT
#   baseline on the same corpus is 2,872 of 22,080 — 13.01%. The premise
#   violations in the archive come from the CROSS-EVENT pairs this finder admits.
#
#   Live funnel (2026-09-22 snapshot, 113,303 markets, on which the finder
#   emits 0 time-series and 0 same-title pairs with the switch off; tier
#   floors on, no band — for the shipped defaults see CLAUDE.md: "The live
#   defaults of 2026-09-27 — decision record"): 3,354
#   same-event candidates -> 2,840 past the identical-wording check (-502)
#   and the cumulative-wording one (-12 snapshot) -> 2,774 reading as two
#   different calendar days (-31 undated, -35 field conflict) -> 350 within
#   the 30-day stated-gap cap -> 89 past the price tier -> 87
#   past the pA + nB < $1 guard -> 24 pairs emitted, in 24 events and 23
#   series, all tradeable.
#
#   Exposure, at k 0.75 and a 20% cap for every pair (tier floors on, no band;
#   measured with the forecast on the YES-ask gap pB - pA, not the mid spread):
#   strategy.compute_trade + select_portfolio over those 24 pairs at a $10,000
#   balance size 17 trades and SELECT 6, deploying $9,803.66 — 98%
#   of the balance — with an aggregate market-implied EV of -$3,039.94, i.e.
#   -31% of what is deployed. Every one of the 24 is market-EV-negative, and
#   NOT because of k: at market prices this structure's EV per contract pair
#   is pA + (1 - pB) - (pA + nB) = 1 - pB - nB, which is exactly MINUS the
#   LATER leg's own bid-ask spread and contains neither pA nor k. Of the
#   -$3,039.94, -$2,455.23 is that spread (4-9c crossed on 5-12c contracts)
#   and -$584.71 is taker fees; the two sum to the total exactly.
#   Re-calibrating k changes WHICH pairs are selected and how large, never
#   this rate — a spread or liquidity screen is the lever that would. The
#   capital concentrates on the widest spreads, which is Kelly behaving correctly (the haircut is worth
#   0.25 x (pB - pA) in absolute probability, so a 0.94 spread carries a
#   23.5-point claimed edge against a 12c stake) — FOUR of the six sit exactly
#   at that 20% cap and a fifth at f* = 0.17, the five together deploying
#   $9,716.81. The per-trade cap caps each PAIR, not the portfolio, and under
#   the MODEL's own probabilities those five lose together 12.7% of the time
#   IF THE FIVE UNDERLYINGS ARE INDEPENDENT — the figure is the
#   PRODUCT of the five marginal loss probabilities, and nothing here models
#   correlation, which can only raise it (53.5% at market prices, by the same
#   product). Each loses its full stake in that cell. At the account's real
#   balance ($64.44 at the 2026-09-25 prod dry run) the same snapshot selects
#   6 trades deploying $63.84 — 99% of it — at a market-implied EV of -$19.58,
#   leaving the cash under MIN_BALANCE_CENTS: later runs still scan (that
#   minimum reads the portfolio value) but spend only the cash left.
#
#   Selection effect. The one-best-pair-per-group rule picks the LARGEST
#   pB - pA in a group, and a stale quote is by definition one out of line
#   with its neighbours, so the pair containing it has the inflated spread and
#   is the one selected. It is not hypothetical: 45 of the 300 live events
#   holding >= 2 dated cumulative rungs on two or more DISTINCT days price a
#   LATER deadline BELOW an earlier one, which is impossible if the rungs
#   nest, so at least one quote in each is wrong (45 of 484 counting every
#   event with >= 2 dated rungs, the other 184 of which name one day apiece
#   and so cannot be non-monotone at all; 42 of the 251 same-event GROUPS the
#   one-best rule actually contests). Those are counts of EVENTS and GROUPS,
#   not of emitted pairs: on the same snapshot NONE of those 24 emitted pairs
#   has an intervening rung of its own event priced outside [pA, pB], so the
#   guard below would have changed nothing there (at the shipped defaults 1 of
#   the 48 emitted pairs has one: see the decision record). An
#   intervening-rung staleness guard is the natural answer and is deliberately
#   not built here.
#
#   The gate it shipped behind, and its result. (Every k-hat in this paragraph
#   and the next was measured against the YES-ask gap pB - pA, not the mid
#   spread the calibration divides by, DR-78.) DR-73 left the switch off
#   until k-hat was calibrated where the capital goes — the widest
#   (pB - pA > 0.60) band, not pooled, since p and b depend on the spread
#   rather than the gap in days (the earlier 1.114 was measured on snapshot
#   pairs DR-67 refuses and is void) — and was to stay off unless that k-hat
#   was materially below 1: enabling it bets the operator's belief, k, against
#   real scheduled-event information. Entries measured 2026-09-23 with the real
#   _find_entry on the pre-cutoff same-event pairs, banded 2026-09-26 on exact
#   decimal spreads (float band edges, as first recorded, read 0.93 on n=52 for
#   the first run): over the archive extended back to 2021 (start 2020-01-01,
#   299 ladder entries) k-hat is 0.87 above 0.60 (n=71), 0.70 at 0.30-0.60
#   (n=174), 0.56 below 0.30 (n=54), 0.75 pooled; the first, smaller run (start
#   2024-01-01; 178 entries dated 2025-10-27 to 2026-07-20, from 40 events, 0
#   premise violations) read 0.92 above 0.60 (51 entries from 22 events), 0.81
#   pooled — n counts entries, not events. The two runs are not independent:
#   only 22 of the extended archive's 1,448 ladder pairs close before 2025, so
#   both, and the backtest below, largely share one 2025-2026 population (see
#   backtester._stated_deadline_dict for how an archive corpus differs from the
#   live ladder population). Live sizing then assumed k = 0.75, below the k-hat
#   above a 0.60 spread in both runs, so it sized those trades on more edge than
#   was measured; the operator turned the switch on regardless. The live k is
#   0.80, still below both, and the live band's 0.5 ceiling refuses those spreads.
#
#   Backtest. The 365-day window from 2025-09-24 (corpus assembled 2026-09-25
#   11:06 UTC; k 0.75, default band; run 2026-09-26 on main @ ba00633) with
#   ladders on: 61 trades, 45.9% won, +111.8% ($10,000 -> $21,181.24), pooled
#   k-hat 0.889 (over this corpus's 399 entries, all ladders — not the
#   calibration runs above), Sharpe 0.90 (at rf = 0). It rests on one trade: YES on
#   KXFISAEXTEND-26MAY "before Jun 1" at $0.04 and NO on "before Jun 15" at
#   $0.06 (27,347 contracts, $2,916.18, entered 2026-05-04) made +$24,430.82,
#   2.2x the run's whole net gain; that event is 41% of the run's POSITIVE
#   event P&L, and the run re-simulated without its entries returns -92.8%.
#   The median trade lost 100%. Re-simulated alone from $10,000, the entries
#   before 2026-04-20 return +98.9% and those on or after it -15.3%. The max
#   drawdown, -82.2% on 2026-06-12, is read off the cost-basis curve, which
#   carried that winner at its cost until it paid out on 2026-06-15, so it
#   bounds the marked-to-market drawdown in neither direction. Of the 468
#   time-series band x k cells, 20.3% are positive (22.5% of the 423 that
#   traded), and the split-half Spearman of their returns is -0.519. The same
#   window with the switch off: 3 trades, all same-title, +4.8%.
#   Under DR-75 (a pair enters on its first Kelly-passing Monday) the
#   ladders-on run gives 61 trades, 49.2% won, +117.08%, and -90.05% without
#   the top event; its pooled k-hat and the switch-off run are unchanged, and
#   this paragraph's other figures were not re-measured.
#
# BOTH PATHS IMPLEMENT THIS since DR-73c: backtester._extract_pairs forms the
# same pairs from a per-event sub-pass and _find_entry orders and gaps them on
# the same stated deadlines, so a ladder-enabled backtest measures the strategy
# a ladder-enabled live run would trade — with one caveat: they pick the rung
# differently (live: the largest pB - pA per group, before Kelly; backtest:
# the Kelly-passing candidate that ranks highest, by the run's ranking
# (RANK_BY_CHOICES), whose ladder is free, Monday by Monday). So the two paths can replay
# DIFFERENT rungs of the same ladder (on the 2026-09-22 snapshot, with the tier
# floors on and no band, the live funnel narrows 87 eligible ladder candidates
# to 24 emitted, so that contest decides 63 of them). backtest.py's
# --same-event-ladders / --no-same-event-ladders overrides this constant for
# ONE run — --no-same-event-ladders replays the rule as it stood before the
# switch was turned on; scanner.py binds the constant at import, so that
# override never reaches the live finder. The backtest's HTML dashboard also
# renders the resolved setting, not just kalshi_backtest.log:
# dashboard._run_settings_html prints "same-event ladders: on / off / not
# recorded" in the page header (BacktestSweep.same_event_ladders), alongside
# the primary spread band, so a ladder-enabled run's dashboard is no longer
# indistinguishable from a switch-off one. A recorded on/off is also read
# against this switch: "(same as this checkout's config)", or, when the run
# departs from it, a note that it is not a replay of the live rule. The
# pre-fetch echo flags a departure too ("ladders=off (config: on)" or the
# reverse), from backtest.py's binding, and run_backtest_sweep's ladder line
# names it, from backtester's; the header reads backtester's binding through
# BacktestSweep.config_same_event_ladders, which the sweep records.
#
# scanner.py, backtester.py AND backtest.py each bind this by VALUE at import
# (the SCANNER_MAX_PAGES idiom), so a test or harness flipping it at runtime
# must patch the constant on the MODULE it wants to affect — scanner for the
# live finder, backtester for _extract_pairs/_find_entry, backtest for the CLI
# echo — and never on this module, where a patch is a silent no-op: the harness
# looks as if it set the patched value, but every module still runs, and
# reports, the shipped one (since the flip, an "off" harness that patches config
# still pairs ladders, and its logs say "on"). This is NOT the
# config.time_series_profit_prob(k=None) idiom, which works only because that
# helper lives here and reads THIS module's global; the sentinel arguments named
# same_event_ladders resolve their own module's binding at call time, which is
# what makes a run-level override and a module monkeypatch take effect where a
# def-time default would not. For a backtest the supported lever needs no
# patching at all: run_backtest_sweep(same_event_ladders=...) or
# backtest.py --same-event-ladders / --no-same-event-ladders.
TIME_SERIES_SAME_EVENT_LADDERS = True

# ── Time-series strategy model (2026-09 inversion) ────────────────────────────
#
# A time-series pair buys YES on the EARLIER contract (market_a) and NO
# on the LATER one (market_b) — earlier/later by close_time, or by STATED
# deadline for a same-event ladder (DR-73) — when the later contract's YES ask exceeds the
# earlier's by at least the run's entry floor and by no more than its spread
# band's ceiling (the live toggles below), and when BOTH legs are worded as
# cumulative "by <date>" deadlines (scanner.deadline_profile) — only then does
# the earlier deadline's event nest inside the later one's, which is what makes
# the model below meaningful at all. That entry rule screens the YES-ask gap
# (pB - pA). The forecast reads the midpoints instead (DR-78): a market's
# midpoint is halfway between its YES ask and its YES bid, and the
# market-implied probability that the event first happens BETWEEN the two
# deadlines is the mid spread, the later market's midpoint minus the earlier
# one's (time_series_mid_spread), which leaves out the cost of crossing each
# book; that is the trade's single loss scenario (earlier NO, later YES). This
# constant is the fraction of that market-implied in-between mass we believe —
# 0.80 means "the market overstates it by a fifth; prices will converge by
# 20%". It is an operator-tunable ESTIMATE, not a measured quantity: at 1.0
# (take the market at face value) the Kelly fraction is <= 0 for every
# candidate and the strategy never fires; smaller values size more
# aggressively. Measure it against
# settled history with `backtest.py --interval-discount K` (overrides k for
# that backtest run only; live runs price at the saved live defaults' k, which
# main.py --interval-discount K overrides for one run) and
# read the dashboard's "Interval Discount (k) Calibration" section, or the
# calibration block in kalshi_backtest.log, whose empirical k-hat is the
# realised in-between rate divided by the mean mid spread, a fraction of the
# same quantity this constant multiplies — see CLAUDE.md, "Interval-discount
# calibration (2026-09 follow-up)" for the full mechanism.
#
# k also bounds every live time-series stake below 1 - k on the books
# enrichment keeps (max_kelly_fraction); live_rule_warnings warns when a lower k
# lifts min(per-trade cap, 1 - k) above LIVE_EXPOSURE_WARN_FRACTION.
TIME_SERIES_INTERVAL_PROB_DISCOUNT = 0.80

# Grid of k values backtester.run_backtest_sweep() re-simulates so the dashboard
# can offer a k selector without a re-run and, on a band sweep, as the scenario
# explorer's k axis. Spans "size very aggressively" (0.40)
# through "take the market at face value" (1.00, where Kelly is <= 0 for every
# pair and nothing trades — the boundary is informative, so it stays in). Each
# point costs one extra sizing+selection pass over already-fetched candidates —
# on a band sweep, one per point per band (and again at each band the tier
# floors bind, on a tier-floors-off sweep), plus that band's population,
# split-half and ex-top runs (see SPREAD_BAND_SWEEP_FLOORS for the measured
# total); the market fetch and candlestick fetch happen once regardless.
INTERVAL_DISCOUNT_SWEEP = (0.40, 0.45, 0.50, 0.55, 0.60, 0.65,
                           0.70, 0.75, 0.80, 0.85, 0.90, 0.95, 1.00)

# What a backtest can rank a Monday's candidate pairs by, best first, while the
# cash and the ladders last (backtest.py --rank-by), and the choice a run makes
# when it is told nothing:
#   - RANK_BY_EXPECTED: what the pair is expected to earn on the money it puts
#     at risk, per 30 days (expected_monthly_return);
#   - RANK_BY_WIN_PROFIT: what the pair earns if it wins, on what its contracts
#     cost, per 30 days, which leaves out how likely it is to win.
# The choice is handed to every simulation as an argument, never read from here
# by one: the page's Rebalance, Sell and "Skip if closing within" menus are
# simulated in processes of their own, which would not see a changed global.
RANK_BY_EXPECTED   = "expected"
RANK_BY_WIN_PROFIT = "win-profit"
RANK_BY_CHOICES    = (RANK_BY_EXPECTED, RANK_BY_WIN_PROFIT)
RANK_BY_DEFAULT    = RANK_BY_EXPECTED
# What a log line and the pages call each one
RANK_BY_LABELS     = {RANK_BY_EXPECTED: "highest expected return",
                      RANK_BY_WIN_PROFIT: "highest profit if it wins"}

# The rules for how much of the account's portfolio value a pair that passes
# every check gets, before the size cap (pair_size_cap):
#   - WEIGHTING_KELLY: Kelly's fraction, a bigger bet for a bigger edge. The
#     sizer works it out itself (strategy._evaluate_size), and live runs size
#     by nothing else;
#   - WEIGHTING_EQUAL_RISK: the same expected swing in every pair,
#     EQUAL_RISK_PER_PAIR of the portfolio value;
#   - WEIGHTING_MAX_SHARPE: the pair's expected return divided by the variance
#     of that return, so a pair gets more for a bigger edge and less for a
#     bigger risk.
# weighted_share works out the last two. A weighting sets only how much a pair
# gets, never whether it is worth buying: a pair with no edge after its fee
# gets nothing under any of them.
WEIGHTING_KELLY      = "kelly"
WEIGHTING_EQUAL_RISK = "equal-risk"
WEIGHTING_MAX_SHARPE = "max-sharpe"
WEIGHTING_CHOICES    = (WEIGHTING_KELLY, WEIGHTING_EQUAL_RISK, WEIGHTING_MAX_SHARPE)
WEIGHTING_DEFAULT    = WEIGHTING_KELLY
# What a person reads for each one
WEIGHTING_LABELS     = {WEIGHTING_KELLY: "Kelly", WEIGHTING_EQUAL_RISK: "Equal risk",
                        WEIGHTING_MAX_SHARPE: "Maximum Sharpe"}
# The expected swing equal risk gives every pair, as a share of the portfolio
# value (0.08 is 8%): one standard deviation of what the pair's stake returns,
# before the size cap. Chosen to keep the stakes near Kelly's at the k values
# used most, not for the returns it gives. A higher value stakes more on every
# pair in the same proportion, up to the size cap.
EQUAL_RISK_PER_PAIR  = 0.08

# The sell levels the backtest dashboard's Sell select offers, beside "no
# selling": sell a whole position once its realized profit (what selling it at
# the bids would return, after the sale's fees, less what it cost) has stayed at
# or above this share of its potential profit (its contract pairs at
# CONTRACT_PAYOUT_DOLLARS less what it cost) for TAKE_PROFIT_HOLD_DAYS days in a
# row. Every 1% from 80% to 100%, 21 levels, each the float nearest its percent
# over 100 (so 81% is exactly the float 0.81). Distinct shares in (0, 1]. No
# live trading module reads them: a live run sells at its saved sell_at. Read by
# backtester.run_backtest_sweep(sell_sweep=True), which checks them before its
# fetch, and whose lazy SellSweep simulates each level when the dashboard reads
# it. The defaults server's trading page lists them as its Sell choices, for a
# person to pick from; a run trades the LiveSettings it was confirmed with.
TAKE_PROFIT_LEVELS = tuple(percent / 100 for percent in range(80, 101))

# The minimum-days options the backtest dashboard offers beside each sell level:
# a position that has reached its level (TAKE_PROFIT_LEVELS) is sold only if at
# least this many days remain before it matures, and is otherwise held until it
# pays out. A position matures on the date its last market stops trading (the
# latest close date among its markets); the days are UTC calendar days from the
# checkpoint's date to that date, so 1 holds back only a position whose last
# market closes on or before the checkpoint's own date, and 21 sells only one
# with three weeks or more to go. Whole numbers of at least 1, none repeated.
# Like TAKE_PROFIT_LEVELS, no live trading module reads them (a live run uses
# its saved sell_min_days): read by backtester.run_backtest_sweep(sell_sweep=True),
# which checks them before its fetch, and by the SellSweep it returns
# (_simulate_at_discount's sell_min_days). The defaults server's trading page
# lists them as its "Min. days to maturity" choices, for a person to pick from.
TAKE_PROFIT_MIN_DAYS = (1, 2, 3, 4, 5, 6, 7, 14, 21)

# How many days in a row a position must stay at or above its sell level
# before it is sold, so a price that jumps for a moment does not trigger a
# sale. Checks are 24 hours apart: the last at the sale, on the bids then, each
# earlier one on the last quote of the 24 hours before it. A whole number from
# 1 to TAKE_PROFIT_HOLD_DAYS_MAX, validated when backtester and seller read it.
TAKE_PROFIT_HOLD_DAYS = 3

# The most checks TAKE_PROFIT_HOLD_DAYS may ask for: one week, so every check of
# a backtest sale falls after the previous entry checkpoint. Each check values
# the position held at the sale, as live selling values the position held now:
# an add-on a daily-rebalancing backtest bought between two Mondays is valued at
# the checks before it too.
TAKE_PROFIT_HOLD_DAYS_MAX = 7

# The price moves the backtest dashboard's "Min. price movement" select offers
# beside "any". A rebalance (an add-on to a held pair, or a Kelly trim of one)
# is made only once the pair's total price (the price of the side held on each
# of its two markets, added) is at least this many dollars above or below
# where it stood at the last trade on the pair (its purchase, an add-on or a
# trim): a move up and a move down count alike. Every 5c from 5c to 95c, 19
# values, each the float nearest its cents over 100 (so 15c is exactly the
# float 0.15), all distinct and in (0, 1]. No live trading module reads them:
# backtester.run_backtest_sweep(move_sweep=True) reads them, and checks them
# before its fetch. A live run uses its own saved minimum
# (LiveSettings.min_price_move), which _step_move holds to the same step,
# PRICE_MOVE_STEP_CENTS, from 5c to $1; the defaults server's trading page
# lists these values as its "Min. price movement" choices, for a person to
# pick from.
PRICE_MOVE_STEP_CENTS = 5
MIN_PRICE_MOVES = tuple(
    cents / 100 for cents in range(PRICE_MOVE_STEP_CENTS, 100, PRICE_MOVE_STEP_CENTS))

# "Wait after a trade": the calendar days that must pass after the last trade
# of any sort on a held pair (on either of its markets) before it may be
# rebalanced: before a Kelly trim may sell part of it, and before an add-on may
# buy more of it. Days are counted on the bot's own clock (trade_day) and
# rebalance_rested reads no schedule, so with 7 a pair traded on a Tuesday may
# be rebalanced from the next Tuesday on, however often the bot runs. These
# are the choices LiveSettings.rebalance_wait_days accepts, the defaults
# server's Trading page offers and the backtest dashboard's "Wait after a
# trade" menu simulates (the backtest rebalances daily, so each choice can
# differ there).
REBALANCE_WAIT_DAYS_CHOICES = (1, 2, 3, 7)
# What a saved live defaults file that leaves the wait out (one saved before
# the setting existed) reads as: one week, the wait every live run used
# before it could be chosen, and the longest choice, so such a file
# rebalances no sooner than it did when it was saved.
REBALANCE_WAIT_DAYS_DEFAULT = 7

# config.py's own value of the wait, a whole number from 0 (no wait) to the
# maximum below. Read by live_settings() (tests and direct library calls; a
# live run reads the saved live defaults' rebalance_wait_days instead, or
# main.py --rebalance-wait-days N for one run) and by the backtest as the wait
# its runs use when no wait is asked for (backtester binds it by value and
# checks its own copy, so a test patches backtester's binding, never
# config's).
REBALANCE_MIN_DAYS_SINCE_TRADE = 7

# The longest wait allowed (every choice above is within it). A live run
# sees a pair's last trade only as far back as Kalshi's list of the account's
# fills reaches (Kalshi moves older fills to an archive), so the wait must
# stay short enough for that list.
REBALANCE_MIN_DAYS_SINCE_TRADE_MAX = 30

# With a minimum price move set, the oldest (in days) a quote may be for
# seller.plan_trims and seller.plan_add_ons to read a held market's price at
# its pair's last trade (historical.ask_before: the latest usable ask of the
# side held on an hourly candle that ended at or before then). With no usable
# quote in that window the price is unknown and the pair is neither trimmed
# nor added to.
PRICE_THEN_MAX_AGE_DAYS = 7

# How far below a held side's best bid, in dollars, a live Kelly trim may
# sell. seller.plan_trims sizes and prices a trim only on the bids within
# this reach (kelly_trim_bids), so it never sells into a gap in the book:
# with one contract bid at 42c above a stub bid at 2c, only that one contract
# sells. Needed because under a binding size cap the trim rule still wants a
# sale at a very poor price. Equal to the reach of the backtest's modeled bid
# ladder (the last of DEPTH_MODEL_DISTANCES; a test pins the two equal). A
# pair's second sale order may still fill SALE_HEDGE_SLIPPAGE_TICKS below its
# walked bid, as in every live sale. seller.py binds this by value, so a
# test patches seller's, never config's. 0 keeps only the best bid's price.
KELLY_TRIM_MAX_BID_DROP = 0.20

# ── Live trading toggles ──────────────────────────────────────────────────────
#
# Eighteen live toggles (TIME_SERIES_TIER_FLOORS, TIME_SERIES_SPREAD_BAND,
# TRADE_EXCLUDE_CATEGORIES, TRADE_EXCLUDE_TAGS, REBALANCE, MIN_PRICE_MOVE,
# REBALANCE_MIN_DAYS_TO_MATURITY, SELL_AT, SELL_MIN_DAYS,
# BUY_MIN_DAYS_TO_CLOSE, CATEGORY_K, MODEL, MODEL_RULES, PAIR_CHOICE and
# K_BY_DAYS below; k and BUDGET_FRACTION above;
# REBALANCE_MIN_DAYS_SINCE_TRADE, the wait after a trade, above).
# They are NOT the live defaults: a live run starts only from the saved ones
# (LIVE_DEFAULTS_FILE, below) and never falls back to these. k and
# BUDGET_FRACTION are also the backtest's k and
# per-trade cap (backtester binds both by value, backtest binds k), and
# REBALANCE_MIN_DAYS_SINCE_TRADE the backtest's wait when none is asked for. All of them
# are what live_settings() returns: the settings a live entry point
# falls back to when a caller hands it none, which only tests and direct
# library calls do. No live module reads them but through LiveSettings (see
# there). tests/test_config.py::TestShippedLiveToggles pins the values; see
# CLAUDE.md: "The live defaults of 2026-09-27 — decision record".

# Whether the time-series entry rule applies the deadline-gap tier floors
# (MIN_PRICE_DIFF_SHORT_GAP / MIN_PRICE_DIFF_LONG_GAP): True -> pB - pA must
# clear max(tier, band floor); False -> the band floor alone, and pB - pA must
# still be strictly positive. The floor also sets the leg-price-sum ceiling,
# 1 - floor; at 1.0 scanner._levels_with_edge_after_fee is the edge check
# (residual: a book that moves after validate_pair_price can still fill within
# the FoK caps' tick of slippage per leg, and a spec whose edge is thinner than
# that then loses in its win cells too). A live run reads the saved live
# defaults' tier_floors instead, which main.py --tier-floors / --no-tier-floors
# overrides for one run.
TIME_SERIES_TIER_FLOORS = False

# The time-series spread band (floor, ceiling) on pB - pA, validated like
# the backtest's (0 <= floor < ceiling <= 1); (0.0, 1.0) is no band. The floor
# is layered on the tier, or stands alone with the tier floors off. A spread
# above the ceiling is refused at scan time (the two YES asks), in enrichment
# (the top of the refreshed book) and before submission (a fresh book). A live
# run reads the saved live defaults' spread_band instead, and main.py
# --spread-min / --spread-max overrides either bound of it for one run.
TIME_SERIES_SPREAD_BAND = (0.0, 0.5)

# Kalshi categories a pair may NOT trade in ("Politics", ...), or None to
# exclude none: a non-empty tuple of names, matched case-insensitively against
# market A's series category as the dashboard files it (historical.series_labels).
# Every category not listed trades, one the backtest never saw included, which
# is what lets the backtest dashboard's Exclude categories menu be saved as
# live defaults. Each is a category's name alone: one written as a tag tied to a
# category ("Sports · Basketball") is refused, since it belongs among the
# excluded tags.
# Applied by main._filter_by_category, which fails CLOSED: no listing to file
# by means no trades, and with any category excluded a pair whose series the
# listing lacks (so whose category is not known, and may be excluded) is not
# traded either. A live run reads the saved live defaults' exclude_categories
# instead, which main.py --exclude-category NAME (repeatable) /
# --no-exclude-category overrides for one run.
TRADE_EXCLUDE_CATEGORIES: tuple[str, ...] | None = None

# How many series main._filter_by_category names in its one WARNING about the
# pairs it leaves out because their series is not in Kalshi's /series listing
# (the rest are only counted).
CATEGORY_FILTER_MAX_NAMED_SERIES = 5

# Kalshi tags a pair may NOT trade in, or None to exclude none, matched
# case-insensitively against the series' first tag. A plain name ("Basketball")
# is excluded under every category; a tied name ("Sports · Basketball") only in
# its own category. While any tag is excluded, a pair whose series Kalshi's
# /series listing lacks is not traded. A live run reads the saved live
# defaults' exclude_tags instead (main.py --exclude-tag / --no-exclude-tag).
TRADE_EXCLUDE_TAGS: tuple[str, ...] | None = None

# How a filter ties a tag to one category: "Sports · Basketball" (a space, a
# middle dot, a space). The backtest dashboard's Exclude tags menu, the filter's
# log line and the run page print a category and its tag the same way.
TAG_SCOPE_SEPARATOR = " · "

# Whether a live run rebalances the pairs the account holds: on, a production
# run, before it buys, sells part of each exact held time-series pair (two held
# markets alone on one question, one held YES and the other NO, in equal
# counts), or of each lone leg (the later market of a time-series pair, still
# held after the earlier one paid out $0), worth
# more than Kelly allows or more than its size cap (a Kelly trim:
# main._run_prod, through seller.plan_trims), and may add to a pair it holds:
# exactly the same two markets, buying the same side on each
# (scanner.held_pairs: two held markets alone on one ladder, one YES and one
# NO of equal size, both costs readable), or a lone held market whose partner
# has paid out. An add-on is judged by every rule a new pair is. Kelly sizes
# the whole position: the held pair (its worth at today's prices plus the
# fees paid for it) and the add-on together stake at most min(f*, the pair's
# cap) of the portfolio value (cash plus open positions), and the new stake
# is never more than a new pair would stake (held_pair_fraction) nor more
# than the cash. A trim and an add-on each wait some days after the pair's
# last fill (REBALANCE_MIN_DAYS_SINCE_TRADE here; a live run reads the saved
# rebalance_wait_days) and, with MIN_PRICE_MOVE, for its price to move that far
# (seller.plan_trims, seller.plan_add_ons).
# Off: a held pair is neither added to (DR-76) nor trimmed.
# A live run reads the saved live defaults' rebalance instead (a saved file
# that leaves the key out reads it as off), which main.py --rebalance /
# --no-rebalance overrides for one run. The backtest never reads this constant.
REBALANCE = True

# The least move, in dollars, up or down, in a held pair's total price since
# its last trade before a live run rebalances it (a Kelly trim sells part of
# it, or an add-on buys more of it): on the 5c grid
# from 5c to $1, or None for no minimum. Only with REBALANCE on. A live run
# reads the saved live defaults' min_price_move instead (main.py
# --min-price-move CENTS / --no-min-price-move for one run).
MIN_PRICE_MOVE: float | None = None

# How close to maturity a held position may still be rebalanced: 0 (always), 1
# or 7 days. A position is rebalanced only while its later market closes at
# least that many days from today (UTC dates, as a sale counts them).
REBALANCE_MATURITY_DAYS = (0, 1, 7)

# The fewest days a held position's later market may be from its close for a live
# run to rebalance it: None (always), 1 or 7. Only with REBALANCE on. config.py's
# value is the no-settings fallback; a live run reads the saved live defaults'
# rebalance_min_days_to_maturity instead (main.py --rebalance-min-days-to-maturity
# N / --no-rebalance-min-days-to-maturity for one run).
REBALANCE_MIN_DAYS_TO_MATURITY: int | None = None

# "Skip if closing within": the fewest days (24-hour spans) from the moment
# the bot looks to the close (when trading stops) of every market a purchase
# would buy, a new pair or an add-on to a held one. Sales and trims never read
# it. A live run applies it through closes_far_enough, and so does the
# backtest, at each Monday entry checkpoint (backtester._find_entry). The
# choices LiveSettings.buy_min_days_to_close accepts, and backtest.py's
# --buy-min-days-to-close too; 0 is "Off", stored as None.
BUY_MIN_DAYS_TO_CLOSE_CHOICES = (0, 3, 7, 14)
# The one-week default: what a saved live defaults file that leaves the
# setting out (one saved before it existed) reads as, what the seed proposes
# for a first save (LIVE_DEFAULTS_SEED), and the backtest's main value: a
# backtest run applies it unless backtest.py says otherwise for that run
# (backtester binds it by value, so a test patches backtester's binding).
BUY_MIN_DAYS_TO_CLOSE_DEFAULT = 7
# config.py's own value of the toggle, read only by live_settings() (tests and
# direct library calls); a live run reads the saved live defaults instead
# (main.py --buy-min-days-to-close N / --no-buy-min-days-to-close for one run).
BUY_MIN_DAYS_TO_CLOSE: int | None = None

# The share of its potential profit at which a held position is sold, on the
# 1% grid (SELL_AT_STEP) in (0, 1], or None to never sell. A live run reads the
# saved live defaults' sell_at instead (main.py --sell-at / --no-sell for one run).
SELL_AT: float | None = None

# The fewest whole days a position must have left before its last market stops
# trading to be sold (only with a sell level), or None for no minimum. A live run
# reads the saved live defaults' sell_min_days instead (main.py --sell-min-days /
# --no-sell-min-days for one run).
SELL_MIN_DAYS: int | None = None

# The sell level's grid: SELL_AT, the saved sell_at and main.py's --sell-at (in
# whole percent) must each be a multiple of it from 1% to 100%.
SELL_AT_STEP = 0.01

# Why a plan sells held contracts (seller.SalePlan.kind): a take-profit sale
# sells a whole position at its sell level (seller.plan_sales); a Kelly trim
# sells part of a pair (seller.plan_trims). Both go out as the same orders;
# reporter.py and the defaults server's run page read the kind to word a
# sale's row. A sale with no kind recorded reads as take-profit.
SALE_KIND_TAKE_PROFIT = "take_profit"
SALE_KIND_KELLY_TRIM = "kelly_trim"

# The most settled markets live selling (seller.plan_sales) looks up on the
# exchange in one run (one or two read-only requests each) to find a held
# market's paid-out partner (a settled market the account held on the other
# side, asking the same question, with the same count or, when no such market
# fits, at least as many (a lone market partly sold after its partner paid out
# holds fewer), taken as its pair-mate).
# Past this many, held markets still waiting for a partner are not sold that run.
SALE_PARTNER_MAX_LOOKUPS = 20

# The most settled markets one run looks up when no market of a lone held
# market's count fits and seller._find_partner searches those settled with more
# contracts. Counted apart from SALE_PARTNER_MAX_LOOKUPS, so that search never
# uses lookups a same-count partner needs. Past this many, that search finds no
# partner and the held market is not sold that run.
SALE_PARTNER_MAX_WIDER_LOOKUPS = 20

# How far, in dollars, a paid-out partner's payout may sit from what the position
# it held at payout should have paid, when its settlement lists contracts bought
# on both sides (seller._find_partner). The payout is whole cents, so under half
# a cent means an exact match and a 1c gap is always a mismatch; a record whose
# payout does not match its net count cannot be read as one position, so the
# held market is neither sold nor trimmed.
SALE_PARTNER_REVENUE_TOLERANCE_DOLLARS = 0.005

# How many days ago, at most, a held market's partner may have paid out for a
# take-profit sale or a Kelly trim to use it. A pair's deadlines are at most
# MAX_DEADLINE_GAP_DAYS whole days apart, so until the held market's own deadline
# its partner's passed less than one day more than that ago; a late payout only
# makes it more recent. One further day is spare. A few markets trade on for days
# after their stated deadline, and a partner can then be older than this at the
# end. It must stay below 35:
# Kalshi's live market lookup is to reach back only that many days, and one
# settled market that cannot be looked up stops the search. An older settlement
# is never taken for a partner, so an old trade can neither pose as one nor make
# the real one look ambiguous; a real partner older than this is not found, and
# the held market is neither sold nor trimmed.
SALE_PARTNER_MAX_AGE_DAYS = MAX_DEADLINE_GAP_DAYS + 2

# The size cap's grid: BUDGET_FRACTION, the saved live defaults' size cap and
# main.py's --size-cap (in percent) must each be a multiple of it from 5% to
# 100%; LiveSettings normalises the cap onto a backtester.SIZE_CAP_SWEEP cell
# (float-equal).
SIZE_CAP_STEP = 0.05

# The largest share of the portfolio value one pair may stake before
# live_rule_warnings warns. It limits no trade; this file's values and
# LIVE_DEFAULTS_SEED stay within it.
LIVE_EXPOSURE_WARN_FRACTION = 0.20

# ── Per-category k (DR-81) ────────────────────────────────────────────────────
# Per-category k is a table the backtest measures (KTable): one k per Kalshi
# category in each band of mid spread (the later market's mid price minus the
# earlier's, time_series_mid_spread). A live run carries it as
# LiveSettings.category_k, and pair_interval_discount reads a pair's k from it.
# The bands are this wide, in dollars, from 0 to 1: 0-0.2, 0.2-0.4, 0.4-0.6,
# 0.6-0.8 and 0.8-1.0. A mid spread less than PRICE_EPSILON below an edge
# counts in the band above it, so cent prices never cross an edge by float noise.
CATEGORY_K_BAND_WIDTH = 0.20
CATEGORY_K_BAND_COUNT = 5
# A cell (one category in one band) uses its own k-hat (the k the backtest
# measured on the cell's candidate pairs) only when it holds at least this
# percentile of the candidate counts of the cells that hold any; a cell with
# fewer uses its band's k (every category together)
CATEGORY_K_MIN_COUNT_PERCENTILE = 30
# How many candidate pairs must have settled (both markets settled, at times
# the backtest can read, with a mid-spread band) before the backtest's
# per-category k tables walk forward.
# From the first day with this many settled before it, a day's table
# (backtester._DayTables) is built from exactly the candidates settled before
# that day; a day before that reads the all-time table, built from every such
# candidate, since a table from one or two settlements could read k = 0
# everywhere. When fewer than this many settle before a backtest's last
# Monday, no Monday of it would read a walk-forward table, so the backtest
# does not run the per-category k option at all (backtester._category_k_results:
# every figure would rest on outcomes that came later) and keeps only the
# all-time table and its counts
CATEGORY_K_MIN_TABLE_CANDIDATES = 100
# What the other toggles are held at while per-category k is on; LiveSettings
# refuses a table saved or run with any other value. Rebalance, Rebalance
# until, the size cap and the wait after a trade stay free (the pages hold the
# last two at their saved values, which still apply); the run's k is kept but
# unused while the mode is on (each pair is sized, added to and trimmed at its
# own k from the table). K by days is off, since a pair's k comes from one
# table at a time
CATEGORY_K_FIXED_TOGGLES = {
    "tier_floors": False, "spread_band": (0.0, 1.0),
    "exclude_categories": None, "exclude_tags": None, "min_price_move": None,
    "sell_at": None, "sell_min_days": None, "buy_min_days_to_close": None,
    "k_by_days": None,
}
# config.py's own value of the toggle, read only by live_settings() (tests and
# direct library calls): off. Live runs read the saved live defaults. Setting
# it also needs the held toggles at CATEGORY_K_FIXED_TOGGLES' values
CATEGORY_K: "KTable | None" = None
# config.py's own value of the model toggle (model mode, LiveSettings.model:
# the one trained model file a run would size, add to and trim each pair
# with, in place of k), read only by live_settings() (tests and direct
# library calls): off. Live runs read the saved live defaults, where model
# mode trades real money once saved. Setting it also needs the toggles model
# mode holds fixed (model_fixed_toggles) at their values
MODEL: "ModelPin | None" = None
# "Model rules": which pairs a run in model mode may buy:
#   - MODEL_RULES_ALL: every pair the model gives a chance, at any gap between
#     its prices and however soon it closes;
#   - MODEL_RULES_MINE: only pairs inside the run's own spread band whose
#     markets stop trading late enough for its own "Skip if closing within".
# Either way the model's chance prices every pair in place of k, and the tier
# floors, selling, per-category k and K by days stay off (model_fixed_toggles).
# It exists only with a model: LiveSettings refuses MODEL_RULES_MINE without one
MODEL_RULES_ALL     = "all_pairs"
MODEL_RULES_MINE    = "my_rules"
MODEL_RULES_CHOICES = (MODEL_RULES_ALL, MODEL_RULES_MINE)
# What the Trading tab and the log lines call each one
MODEL_RULES_LABELS  = {MODEL_RULES_ALL: "All pairs", MODEL_RULES_MINE: "My rules"}
# config.py's own value of the toggle, read only by live_settings() (tests and
# direct library calls). Live runs read the saved live defaults
MODEL_RULES = MODEL_RULES_ALL
# "Pair choice": which of one question's pairs a live run prices from their
# order books, and the order it buys the pairs it sized in, best first, while
# the cash and the ladders last:
#   - PAIR_CHOICE_WIDEST: only the question's widest pair (the tradeable one
#     with the largest gap between its two YES asks), bought in order of what
#     each earns if it wins, on what its contracts cost, per 30 days;
#   - PAIR_CHOICE_EXPECTED: every tradeable pair of the question, bought in
#     order of what each is expected to earn on the money it puts at risk, per
#     30 days (expected_monthly_return, which a backtest ranks by too).
# Either way a run buys at most one pair on a question and one on an event
PAIR_CHOICE_WIDEST   = "widest"
PAIR_CHOICE_EXPECTED = "expected"
PAIR_CHOICES         = (PAIR_CHOICE_WIDEST, PAIR_CHOICE_EXPECTED)
# What the Trading tab and the log lines call each one
PAIR_CHOICE_LABELS   = {PAIR_CHOICE_WIDEST: "Widest gap",
                        PAIR_CHOICE_EXPECTED: "Highest expected return"}
# config.py's own value of the toggle, read only by live_settings() (tests and
# direct library calls). Live runs read the saved live defaults
PAIR_CHOICE = PAIR_CHOICE_WIDEST
# The format tag a k table's JSON carries (k_table_to_json); a table with any
# other tag is refused
K_TABLE_FORMAT = "k-table-v1"
# The longest k table load_k_table_json takes, as JSON text, in bytes: small
# enough that a saved live defaults file holding a table this size still fits
# LIVE_DEFAULTS_MAX_BYTES with every other setting. KTable refuses a table
# whose compact JSON (k_table_text) is longer, so every table there is can be
# read back through load_k_table_json
K_TABLE_MAX_BYTES = 32_768
# How many lower-case hex digits name a table (KTable.digest, the start of the
# SHA-256 of its compact JSON): 16 digits, 64 bits, enough that two different
# tables never share a name in practice. The Trading tab's links name a table
# by exactly this many digits (defaults_server's category_k field), so a value
# of any other length is refused as no digest at all
K_TABLE_DIGEST_HEX_DIGITS = 16

# ── K by days ─────────────────────────────────────────────────────────────────
# K by days is a table the backtest measures (KByDays): one k for each group of
# days between a pair's two deadlines (DEADLINE_GAP_GROUPS), measured on pairs
# that fit the saved live rules. While it is on, pair_interval_discount reads a
# pair's k from it in place of the run's one k.
# The fewest settled pairs a group needs to use its own measured k; a group
# with fewer, or with no pair that lost yet, uses the k of all pairs together
K_BY_DAYS_MIN_GROUP_PAIRS = 50
# How many pairs must have settled before the backtest's day-by-day values
# begin: no day before that has a k, so nothing is bought with K by days on
K_BY_DAYS_MIN_PAIRS = 100
# The days after a pair's later deadline before its result counts, as the
# trained models wait (MODEL_LABEL_SETTLE_DAYS says why): an event that
# happened settles at once, and one that did not only after its deadline
K_BY_DAYS_SETTLE_DAYS = 14
# Its name on every page, menu and log line
K_BY_DAYS_LABEL = "K by days"
# config.py's own value of the toggle, read only by live_settings() (tests and
# direct library calls): off. Live runs read the saved live defaults
K_BY_DAYS: "KByDays | None" = None
# The format tag a K by days table's JSON carries (k_by_days_to_json)
K_BY_DAYS_FORMAT = "k-by-days-v1"
# The longest K by days table read, as JSON text, in bytes: its rules can name
# hundreds of excluded tags. KByDays refuses a longer one
K_BY_DAYS_MAX_BYTES = 32_768

# ── Saved live defaults ───────────────────────────────────────────────────────

# The live defaults every live run starts from: one JSON record of the eighteen
# live toggles (any of _OPTIONAL_TOGGLES may be left out, and then reads as off,
# pair_choice as PAIR_CHOICE_WIDEST, model_rules as MODEL_RULES_ALL,
# except buy_min_days_to_close, which then reads as BUY_MIN_DAYS_TO_CLOSE_DEFAULT,
# 7 days, and rebalance_wait_days, which then reads as REBALANCE_WAIT_DAYS_DEFAULT,
# 7 days: _UNSAVED_TOGGLE_VALUES),
# saved through defaults_server's confirmation page
# (python3 -m kalshi_betting.defaults_server; its --seed proposes
# LIVE_DEFAULTS_SEED for a first save). save_live_defaults writes it, on that
# page's Confirm and save (or Confirm and trade, which saves before it runs
# the bot), and read_saved_live_defaults / live_defaults read it. A live
# run refuses to start without it; it never falls back to the toggle constants
# above. A file holding any setting but these is refused too.
# main.py's flags still override it for one run. Read at call time through this
# module's global, so tests can point it elsewhere (tests/conftest.py). Operator
# state, like scheduler_state.json: gitignored, in the checkout the scheduler
# runs from.
LIVE_DEFAULTS_FILE = PROJECT_ROOT / "live_defaults.json"

# The format tag the saved file carries; a file with any other is refused.
LIVE_DEFAULTS_FORMAT = "live-defaults-v1"

# The largest saved file read; its record is well under 1 KB with a short
# category/tag filter, tens of KB with hundreds of excluded tags, and under
# 40 KB with a per-category k table of K_TABLE_MAX_BYTES (which excludes
# nothing: CATEGORY_K_FIXED_TOGGLES); a model pin adds about 150 bytes, and
# K by days about 1 KB plus the excluded names a second time (its rules).
LIVE_DEFAULTS_MAX_BYTES = 65_536

# LiveSettings.origin for toggles built from this module's constants.
LIVE_DEFAULTS_FROM_CONFIG = "config.py"

# The longest note the saved file may keep about what it was saved from.
LIVE_DEFAULTS_SOURCE_MAX_CHARS = 300

# The source note written when the defaults are saved from LIVE_DEFAULTS_SEED.
LIVE_DEFAULTS_SEED_SOURCE = "seed values (config.LIVE_DEFAULTS_SEED)"

# The only two note shapes defaults_server's confirmation page accepts, besides
# no note at all: the backtest dashboard's own wording (with an optional note
# when that run's same-event ladder switch differed from config.py's), or the
# seed's (which the page accepts only on the seed values themselves). So a
# crafted link cannot choose the note's words, which the confirmation page
# shows and every later live run logs in its "Live defaults:" line. This
# restricts the note alone: the page checks a category or tag name for form
# only (one printable name), so a link can still put words of its own there,
# shown on the page as a highlighted change and logged by later runs once
# saved; a name no Kalshi series is filed under matches no pair. It is meant
# for re.fullmatch with re.ASCII, as defaults_server applies it: re.match or
# re.search would also accept a valid note followed by any other words, and
# without re.ASCII its \d would also read the digits of other scripts.
# Nothing in this module checks a note against it:
# save_live_defaults and read_saved_live_defaults accept any note
# live_defaults_source allows, an empty one included.
LIVE_DEFAULTS_SOURCE_PATTERN = (
    r"backtest dashboard for \d{4}-\d{2}-\d{2} to \d{4}-\d{2}-\d{2}"
    r"( \(same-event ladders (on|off), config\.py (on|off): its pairs are not "
    r"the live bot's\))?"
    r"|seed values \(config\.LIVE_DEFAULTS_SEED\)")

# ── Defaults server ───────────────────────────────────────────────────────────

# Where defaults_server.py listens: the pages that save the live defaults and
# start live runs with them, which the live dashboard's Trading, Scheduler and
# Run tabs show in frames. Loopback only. The live dashboard builds those frames'
# addresses from these when it starts, so after a change both servers must be
# started again (./start_dashboard.sh); the backtest page names neither.
DEFAULTS_SERVER_HOST = "127.0.0.1"
DEFAULTS_SERVER_PORT = 8765

# The longest request (path plus body) the server reads. A proposal can name
# hundreds of excluded tags (16 to 32 KB for 400); the backtest page's filter
# bar passes the Trading tab none that would not fit, as a query or as the
# trading page's posted form.
DEFAULTS_SERVER_MAX_REQUEST_BYTES = 65_536

# The most excluded categories, and the most excluded tags, one confirmation
# link may name.
DEFAULTS_SERVER_MAX_FILTER_NAMES = 400

# The longest request line http.server reads ("GET <path> HTTP/1.1" and its
# line break), whatever DEFAULTS_SERVER_MAX_REQUEST_BYTES says.
DEFAULTS_SERVER_REQUEST_LINE_MAX_BYTES = 65_536

# The longest proposal (the query after "/confirm?") the live dashboard's
# Trading tab carries to the defaults server's trading page, counted as the
# browser sends it (each apostrophe as %27, three bytes). The address must fit
# both of the limits above: the server's own on a request's path, and its HTTP
# layer's on the request line ("GET /confirm?<query> HTTP/1.1" and its line
# break), the tighter of the two (65,512 bytes). The dashboard's tab page
# refuses a longer proposal, and the backtest page's filter bar never sends one.
TRADING_QUERY_MAX_BYTES = min(
    DEFAULTS_SERVER_MAX_REQUEST_BYTES - len("/confirm?"),
    DEFAULTS_SERVER_REQUEST_LINE_MAX_BYTES - len("GET /confirm? HTTP/1.1\r\n"))

# Bytes the confirmation form adds when posted back, at its longest: the
# fingerprint, nonce and token fields, in model mode the model's file name
# (model_file, 68 bytes with its "&" for the longest kind's name), and the
# longest action and attention box fields. The backtest page's filter bar
# budgets with it (dashboard._sync_max_form_bytes), so a proposal it passes
# the Trading tab still fits DEFAULTS_SERVER_MAX_REQUEST_BYTES when the
# trading page posts it back; a test checks the sum against a real form.
DEFAULTS_SERVER_CONFIRM_FORM_EXTRA_BYTES = 286

# Bytes the backtest page's filter bar leaves unused under the defaults
# server's request limit (DEFAULTS_SERVER_MAX_REQUEST_BYTES) when it budgets
# the trading page's posted form, in case that form grows by a field
DASHBOARD_SAVE_HEADROOM_BYTES = 64

# Seconds the server waits on a silent connection before dropping it: it
# answers one request at a time, and a browser can hold a connection open
# without sending anything.
DEFAULTS_SERVER_SOCKET_TIMEOUT_SECONDS = 5

# How long, in milliseconds, a page of the server must be visible before a
# mouse move or key press enables its buttons: a click aimed at another page
# cannot land on one (the DoubleClickjacking defence).
DEFAULTS_SERVER_CONFIRM_ARM_MS = 1000

# The spread bands and size caps the defaults server's trading page offers in
# its Spread band and Size cap menus: every band of the backtest's grid
# (SPREAD_BAND_SWEEP_FLOORS x SPREAD_BAND_SWEEP_CEILINGS, the floor below the
# ceiling), and every cap on the SIZE_CAP_STEP grid from one step to 100%,
# each rounded to two places as LiveSettings stores a cap (_step_cap, and
# backtester.SIZE_CAP_SWEEP). Its other menus offer INTERVAL_DISCOUNT_SWEEP,
# MIN_PRICE_MOVES, REBALANCE_MATURITY_DAYS, TAKE_PROFIT_LEVELS and
# TAKE_PROFIT_MIN_DAYS, and every menu adds the value the page shows when it is
# off these grids. They are choices for a person only: a run trades the
# LiveSettings a save or a run was confirmed with, never these. The band list
# is its own constant because the live path may not name the backtest's band
# grids (the AST pin in tests/test_strategy.py forbids SPREAD_BAND_SWEEP_FLOORS
# and SPREAD_BAND_SWEEP_CEILINGS in every live module, defaults_server
# included); that pin's rule is about trading, and this copy only lists
# choices: defaults_server names it in its dropdown bar alone and no other
# module names it (tests/test_defaults_server.py checks both)
DEFAULTS_SERVER_SPREAD_BANDS = tuple(
    (floor, ceiling) for floor in SPREAD_BAND_SWEEP_FLOORS
    for ceiling in SPREAD_BAND_SWEEP_CEILINGS if floor < ceiling)
DEFAULTS_SERVER_SIZE_CAPS = tuple(
    round(SIZE_CAP_STEP * steps, 2) for steps in range(1, round(1 / SIZE_CAP_STEP) + 1))

# The one dashboard file every backtest run writes (and overwrites) in
# PROJECT_ROOT; live_dashboard serves it on LIVE_BACKTEST_PORT as the
# Backtest tab.
DASHBOARD_FILENAME = "backtest_dashboard.html"

# The folder beside the dashboard file that holds the data the page loads when
# a reader chooses it: one sub-folder per build (<this folder>/<build
# id>/chunk-<id>.js), holding every scenario's chunk but the run's own (which
# the page itself holds) and the Sell select's. There are far too many blocks
# to put in the page, so the page loads each one through a <script src>
# element when a reader chooses it. Named as a browser's "Save page as" names a
# page's folder; the page shows no scenario but the run's own without it, so
# the two are kept, copied and moved together. Each build deletes the folders
# of earlier builds when it replaces the page.
DASHBOARD_FILES_DIRNAME = "backtest_dashboard_files"

# ─── Exploratory data summaries (eda.py; reporting only) ──────────────────────
# Nothing that trades, sizes or backtests reads any of these; eda.py reads all
# of them (backtest.py reads EDA_MAX_WORKERS too, to cap the Data page's workers).
# The exploratory Data page eda.build_eda_page writes under PROJECT_ROOT, beside
# DASHBOARD_FILENAME: each backtest rebuilds it after its own page (unless
# --no-eda), `python3 -m kalshi_betting.eda` rebuilds it from the cache without
# a backtest, and the live dashboard serves it at /eda/ as its Data tab. Read at
# call time.
EDA_DASHBOARD_FILENAME = "eda_dashboard.html"
# The folder under backtest_cache/ where each day slice's small summary is kept
# (<this folder>/archive/<day>.json and <this folder>/live/<day>.json), so a
# later run reads only the slices that are new or changed.
EDA_SUMMARY_DIRNAME = "eda_days"
# Bump when a summary gains or changes a field: every summary is then rebuilt.
EDA_SUMMARY_VERSION = 2
# The most worker processes the summaries are built in; each reads one slice
# at a time, so memory grows with this number only by the record in hand,
# besides what each worker imports (a worker started from a backtest also
# imports backtest.py's modules, pandas and plotly among them). A backtest
# uses the lower of this and its own --workers count.
EDA_MAX_WORKERS = 4
# How long to wait for the first worker process to answer before counting
# every slice in the calling process instead (a worker that cannot start, for
# example because the calling script lacks an `if __name__ == "__main__":`
# guard, would otherwise be waited on for ever).
EDA_WORKER_START_TIMEOUT_SECONDS = 120
# The longest the worker processes may take to summarise the day slices,
# counted from when they are started. Past it they are stopped, one WARNING
# says so, and every slice not yet summarised is named unreadable ("not
# summarised in time"): nothing is saved for it, so the next build reads it
# again. Every backtest reaches this build, so it must never wait for ever.
# A first build of a full cache took about 10 minutes.
EDA_BUILD_DEADLINE_SECONDS = 3600
# How many newly summarised day slices between two progress lines in the log.
EDA_PROGRESS_EVERY_SLICES = 100
# Bucket edges, in hours, for a market's lifetime (close minus open). A
# lifetime falls in the first bucket below the first edge, in the last at or
# above the last edge, and otherwise in [edge, next edge).
EDA_LIFETIME_EDGES_HOURS = (1, 6, 24, 72, 168, 720)
# Bucket edges, in hours, for the settlement lag (settlement minus close). The
# first edge is 0, so the first bucket holds the markets settled BEFORE their
# listed close (an event decided early).
EDA_LAG_EDGES_HOURS = (0, 1, 6, 24, 72, 168)
# Width, in dollars, of the price bins of the calibration chart: a market's
# midpoint price a set time before close is filed in the bin that holds it,
# and each bin reports how many markets it holds and how many settled Yes.
EDA_CALIBRATION_BIN = 0.05
# How many hours before a market's close its price is read for the calibration
# chart: the last hourly candle that ended at or before close minus this.
EDA_PRICE_LEADS_HOURS = (1, 24, 168)
# A candle price counts for a lead only when its candle ended no more than this
# many hours before the moment the lead names (close minus the lead); an older
# last candle gives no price at that lead (the market had gone quiet).
EDA_PRICE_MAX_AGE_HOURS = 24
# Bump when the per-file candle facts (<cache>/eda_days/candles.json) change
# shape or meaning: only the candle files are read again, never the day slices.
# Version 2 facts carry a per-lead "wide" flag and keep no price for a book
# wider than EDA_MAX_BOOK_WIDTH.
EDA_CANDLE_FACTS_VERSION = 2
# A candle's price counts for the calibration only where its book was at most
# this wide (dollars): the YES ask minus the YES bid, a missing bid counting as
# a bid of 0. A book with an ask and no bid says only that nobody sold below
# the ask, not that the market agreed on a price, so such a price would pull
# the favourites' calibration down (a 99c ask with no bid settled Yes far less
# often than a 99c ask with a bid).
EDA_MAX_BOOK_WIDTH = 0.10
# A point of a time series on the Data page (a category's share settled Yes in
# one month) is drawn only when it holds at least this many markets, so a few
# markets do not make a 0% or 100% spike.
EDA_MIN_MARKETS_PER_POINT = 30
# Width, in dollars, of the mid-spread bins of the k view: a deadline pair's
# mid spread at entry is filed in the bin that holds it, and each bin reports
# how often such pairs settled in between.
EDA_KHAT_SPREAD_BIN = 0.05
# Bump when the saved k view (<cache>/eda_days/khat.json) changes shape: a file
# with another version, or none, is not shown (the page says no backtest has
# saved its k figures until one does).
EDA_KHAT_VERSION = 1

# ─── The Pairs page (pair_page.py; reporting only) ────────────────────────────
# Nothing that trades, sizes or backtests reads any of these; pair_page.py
# reads all of them, and the live dashboard reads PAIR_DATA_PAGE_FILENAME only,
# to serve the page. PAIR_DATA_PAGE_FILENAME names the Pairs page that
# pair_page.build_pair_page writes under PROJECT_ROOT, beside
# EDA_DASHBOARD_FILENAME: it explores the pair database (PAIR_DATA_FILE) and
# says plainly when there is none. The live dashboard serves it at /pairs/ as
# its Pairs tab (read from disk on each request, never built there). Read at
# call time.
PAIR_DATA_PAGE_FILENAME = "pair_data_page.html"
# How many hourly rows of the pair database the page's distributions,
# percentiles and correlations read, at most: the real database holds millions
# of rows, so the page reads every K-th hour of each pair, with K the whole
# number that brings the rows read down to about this many (K is 1, and every
# row is read, when the database holds no more than this). Each such row
# counts once, whatever its pair; the page says how many rows it read.
PAIR_PAGE_SAMPLE_ROWS = 200_000
# How many tags the page's tags chart draws: the tags that appear on the most
# pairs, a pair counted once for a tag whichever of its two contracts carries it.
PAIR_PAGE_TOP_TAGS = 25

# A build folder under DASHBOARD_FILES_DIRNAME still marked as being written
# (its ".writing" file) is left alone while the mark is younger than this many
# seconds — another backtest may be building its page at the same time — and
# deleted by the next build once it is older: that build crashed or was
# killed. Two days, far longer than a build is expected to take (an
# estimate: the 365-day page's Sell select at under an hour).
DASHBOARD_BUILD_STALE_SECONDS = 2 * 86_400

# ── One backtest command at a time, and the update of only the models ─────────

# The file every backtest command in this checkout keeps locked while it runs
# (backtest.main, through run_lock.py): a full run, --pair-data-only,
# --dashboard-only and --new-models-only all write the same results, so two at
# once could undo each other. In the checkout, since each has results of its
# own. Read when used, so tests move it.
BACKTEST_LOCK_FILE = PROJECT_ROOT / ".backtest.lock"
# What to type to rerun the backtest for only the models that changed; the
# Models page shows it, to copy.
NEW_MODELS_COMMAND = "python3 -m kalshi_betting.backtest --new-models-only"
# The folder that command prepares its files in before it swaps them into place,
# in the checkout's own folder so that a swap is a rename.
NEW_MODELS_DIRNAME = ".new-models"
# The free disk it needs beside room for a second copy of the forecasts file as it
# is, in GB (10^9 bytes): for what kinds added to that file take, for a second copy
# of the saved backtest and of both pages, and for the new files beside the page.
NEW_MODELS_SPARE_GB = 3

# The file in PROJECT_ROOT (gitignored) where every full backtest run saves
# what it hands the dashboard, right after the sweep: the BacktestSweep, the
# start date, the starting balance and where it came from, Kalshi's /series
# listing, the primary k and the window's last day. `python3 -m
# kalshi_betting.backtest --dashboard-only` rebuilds the page from it without
# running the backtest again, and --new-models-only puts the results of the
# models that changed since into it (new_models.py). Each full run replaces it.
BACKTEST_SWEEP_FILENAME = "backtest_sweep.pkl.gz"

# The format the saved sweep file is written in: a gzip stream holding one
# line of JSON (this tag, the simulator fingerprint, when it was saved,
# under which Python, and the run's start date) and then the pickled inputs.
# A rebuild refuses a file with any other tag; change it whenever a key of the
# line that its readers need, the pickled inputs' keys or the fields of the
# classes pickled in them (BacktestSweep and the lazy families it holds)
# change, so an older file is refused rather than misread. A key of the line
# that its readers do without needs no new tag, such as models_updated, the
# models --new-models-only brought up to date.
# v24 adds what the results say of the single-contract models: how often each
# one's chance for a pair is the most a forecast may be, and what it would stake
# there (at_cap and cap_size on ModelView and ModelPartScores, cap_stake on
# ModelView), and ModelResults.contract_views, their scores on one contract at a
# time (backtester.ContractView). It also adds ModelResults.picked, the settings
# picked for each month's model and each final one (backtester.ModelPick); a v23
# file lacks them all.
# (v23 added BacktestSweep.weight_sweep, the run's pairs sized by equal risk and
# by maximum Sharpe (backtester.WeightSweep), and the weighting each
# simulation sized by (weighting on SweepPoint and CapSweep); a v22 file
# lacks them.
# v22 added ModelResults.band_scores, every column's and Kalshi's price's
# forecast scores in each band of mid spread; a v21 file lacks it.
# v21 added ModelResults.conditional_shap, the SHAP values that change each
# input column together with those that move with it; a v20 file lacks it.
# v20 changed no field: it marks pairs of up to 31 days between their deadlines
# (MAX_DEADLINE_GAP_DAYS). A v19 file was measured on up to 30, and a page
# rebuilt from it would show its last K by days value as one for 16-31 days.
# v19 added ModelResults.input_effects and ModelResults.shap, what each input
# column does to each final model's forecast; a v18 file lacks them.
# v18 added ModelResults.month_scores, every column's and Kalshi's price's
# forecast scores on each tested month's own hours. v17 added a third view to
# each tested month of ModelResults.views, scored only on the hours the saved
# rules allow (MODEL_ROW_SET_RULES), when there are such rules. v16 added the
# F1 and F0.5 scores to each view's forecast rows (ModelView.metrics,
# config.MODEL_METRICS). v15 added ModelResults.yardstick, every trained
# model compared with Kalshi's own price (backtester.ModelYardstick), and
# ModelResults.month_checks, each month's model scored on the hours it
# learned from, with what calibration did to its ranking, and
# ModelResults.changes, the changes to training that were switched on, and
# "Model rules" (LiveSettings.model_rules): BacktestSweep.live_model_rules, the
# saved live defaults' choice as recorded, and ModelResults.saved_model_rules
# and ModelResults.rules_replays, that choice and the replays of each model on
# only the pairs the saved spread band and closing rule allow; a v14
# file lacks them all. v14 added what the pairs were ranked by
# (rank_by on BacktestSweep, SweepPoint, ModelResults and each lazy family)
# and BacktestSweep.ranking_replays, the saved live settings under each
# ranking (backtester.RankingReplays, or why there is none); and
# BacktestSweep.k_by_days (backtester.KByDaysResults, or why there is none)
# with what goes with it: SweepPoint.k_by_days, BacktestTrade.lone_gap_days
# and ModelView.not_measured; and live_pair_choice and live_k_by_days, the
# saved live defaults' two settings, as recorded. A v13 file's
# sweep lacks them, and its lazy families would simulate under this code's
# default ranking beside results made under the old one, so it is refused.
# v13 added BacktestSweep.live_model, the saved
# live defaults' model pin (model mode) as a plain (kind, file, digest)
# tuple, or None with model mode off, and BacktestSweep.models, the models'
# results (backtester.ModelResults, None unless the run was handed a
# training run); a v12 file's sweep lacks both, so it is refused and the
# next build simulates again. v12 added
# BacktestTrade.settled_ts, the exact
# moment (Unix seconds) a trade's later market paid out; the walk pays the
# trade out, and frees its two markets, at the first checkpoint at or after
# it (each market frees its ladders at its own payout moment). A v11 file
# holds trades without it. v11 added the per-category k fields:
# BacktestSweep.live_category_k (the saved live defaults' per-category k
# table) and BacktestSweep.category_k (the per-category k results,
# backtester.CategoryKResults), CalibrationObservation.known_on and
# entry_on (the day a candidate's outcome became known and the Monday that
# priced it), BacktestTrade.kalshi_category and interval_discount (the
# Kalshi category a trade was filed under and the k it was sized at) and
# SweepPoint.category_k_digest (the table a run sized from). v10 files, from
# before, are refused: an observation unpickled from one lacks both dates,
# so reading, comparing, hashing or printing it raises AttributeError.
# v10: the backtest rebalances held pairs every day, so the entries and
# quotes it saves hold daily checkpoints, backtester.LegQuotes'
# checkpoint_days, and the sweep the waits after a trade.)
BACKTEST_SWEEP_FORMAT = "backtest-sweep-v24"

# The most bytes a rebuild reads for the saved sweep file's first line (the
# JSON one): the real line is a few hundred bytes, so a file that runs past
# this without a line break is not a saved sweep.
BACKTEST_SWEEP_HEADER_MAX_BYTES = 65_536

# When defaults_server finds its port taken, it asks the server already there
# which checkout it serves (GET /checkout): how long it waits, in seconds, for
# the connection and for each read of the answer, and the most of the answer it
# reads (the real one is a short JSON object). The running server answers one
# connection at a time, and a browser can leave connections to it open that
# send nothing, each held for DEFAULTS_SERVER_SOCKET_TIMEOUT_SECONDS before it
# is dropped, so the wait leaves room for two of them ahead of the question;
# a shorter wait would take this checkout's own busy server for a stranger.
DEFAULTS_SERVER_CHECKOUT_TIMEOUT_SECONDS = 2 * DEFAULTS_SERVER_SOCKET_TIMEOUT_SECONDS + 2
DEFAULTS_SERVER_CHECKOUT_MAX_BYTES = 65_536

# Where defaults_server keeps each live trading run it starts: one folder per
# run, named by its UTC start time and its id, holding run.json (what the run
# is, written before it starts), output.log (everything it prints) and
# result.json (what main.py --result-file writes when it ends). Operator state
# like scheduler_state.json, so gitignored. Read at call time, so tests point
# it elsewhere (tests/conftest.py).
LIVE_RUNS_DIR = PROJECT_ROOT / "live_runs"

# How often, in seconds, the page of a run that is still going reloads itself.
DEFAULTS_SERVER_RUN_REFRESH_SECONDS = 2

# The most scheduled runs the Scheduler tab's table lists, newest first (about
# a week of hourly runs), and how often, in seconds, that page reloads itself
# while a scheduler is running.
DEFAULTS_SERVER_SCHEDULED_ROWS = 168
DEFAULTS_SERVER_SCHEDULER_REFRESH_SECONDS = 60

# How much of a run's output.log its page shows: the last this-many lines,
# read from at most its last this-many bytes, so a long log is never read whole.
DEFAULTS_SERVER_RUN_LOG_TAIL_LINES = 25
DEFAULTS_SERVER_RUN_LOG_TAIL_BYTES = 65_536

# How many of the newest run folders the server's index page lists.
DEFAULTS_SERVER_INDEX_RUNS = 10

# ── Live trading dashboard (live_portfolio.py, live_dashboard.py) ─────────────

# Kalshi's largest page for the fills, settlements, positions and markets
# listings the live dashboard reads.
LIVE_PAGE_SIZE = 1000

# Kalshi's largest page for the deposits and withdrawals listings.
LIVE_TRANSFERS_PAGE_SIZE = 500

# Kalshi's largest page for its credit history listing: the money Kalshi pays
# into the account outside any trade, such as interest on the balance or a
# reward. The live dashboard counts each credit as money the account earned.
LIVE_CREDITS_PAGE_SIZE = 1000

# How many markets one /markets or /historical/markets request looks up.
LIVE_MARKET_TICKERS_PER_REQUEST = 100

# A bot run's orders are looked for after the previous real run wrote the
# trade log, and at most this long before this run wrote it: a run writes the
# log just after it sends its orders (a run that sells also writes it after its
# sales, and each write is a log time of its own).
LIVE_BOT_RUN_WINDOW_SECONDS = 6 * 60 * 60

# How far past a run's log time its orders are still looked for, to allow for
# this computer's clock running behind Kalshi's.
LIVE_BOT_RUN_CLOCK_SLACK_SECONDS = 120

# Your own sales of two markets this close together are read as one pair
# sold by hand, and so are the bot's own sale orders (only its purchases are
# matched to the bot), so a held pair's two sale orders close its purchase.
LIVE_MANUAL_PAIR_SECONDS = 10 * 60

# When the account changed while it was being read, it is read again: at most
# this many reads in all; the age the newest fill must reach first (Kalshi's
# balance takes about a second to include a fill); and the pause between reads.
LIVE_READ_ATTEMPTS = 3
LIVE_READ_SETTLE_SECONDS = 5
LIVE_READ_RETRY_PAUSE_SECONDS = 2

# The trade log's Time cell shows the whole second, rounded down, so a run
# wrote its log up to this long after the time the cell shows. A run's last
# orders can land inside that second, after the time shown.
LIVE_TRADE_LOG_TIME_STEP_SECONDS = 1

# A share of one fill's fee, or of the cost of the contracts one close takes,
# is rounded to this many dollars; the last share takes what is left, so the
# shares always add back to the whole exactly. Text, for decimal.Decimal.
LIVE_SHARE_STEP_DOLLARS = "0.000000000001"

# A settlement whose credited amount differs from what the contracts held add
# up to by more than this many dollars is named on the page. Text, for
# decimal.Decimal.
LIVE_PAYOUT_TOLERANCE_DOLLARS = "0.01"

# The live dashboard values each day by Kalshi's daily candles, one per day,
# each closing at midnight in this time zone.
LIVE_CANDLE_DAY_ZONE = "America/New_York"
LIVE_CANDLE_PERIOD_MINUTES = 1440

# Kalshi's limits on one batch candlestick request (GET /markets/candlesticks):
# at most this many markets, and at most this many candles in all.
LIVE_CANDLE_TICKERS_PER_REQUEST = 100
LIVE_CANDLE_MAX_PER_REQUEST = 10_000

# The daily prices of finalized markets read from Kalshi's archive, one JSON
# file per market. Such a market's prices can no longer change, so each is
# read from Kalshi once. Read when used, so tests point it elsewhere.
LIVE_MARKS_CACHE_DIR = PROJECT_ROOT / "backtest_cache" / "live_marks"

# The periods the Portfolio tab shows its statistics for: (label, months
# back from now, days back from now). Both 0 means since the bot's first live
# trade. A period starts at the first daily close (midnight New York time) at
# or after that far back, so "1D" is the day so far since the last midnight
# and "1W" the six whole days before it plus today so far: the account's
# history is valued only at the daily closes, at deposits and withdrawals,
# and at the read.
LIVE_DASHBOARD_PERIODS = (("All", 0, 0), ("1Y", 12, 0), ("6M", 6, 0), ("3M", 3, 0),
                          ("1M", 1, 0), ("1W", 0, 7), ("1D", 0, 1))

# The Portfolio tab's Sharpe and Sortino need at least this many whole days
# (one daily close to the next) in a period; with fewer they show "—".
LIVE_RATIO_MIN_WHOLE_DAYS = 2

# One JSON line per read of the account: when it was read, the cash, Kalshi's
# own value of the positions, and every holding with its value. Read when
# used, so tests point it elsewhere.
LIVE_PORTFOLIO_LOG_FILE = PROJECT_ROOT / "live_portfolio_log.jsonl"

# The live dashboard server's own log. Read when used, so tests point it elsewhere.
LIVE_DASHBOARD_LOG_FILE = PROJECT_ROOT / "kalshi_live_dashboard.log"

# A run's "Balance before" in the trade log matches the cash rebuilt from
# Kalshi's records when the rebuilt cash is at most this far below it ...
LIVE_CASH_CHECK_BELOW_DOLLARS = "0.005"
# ... and less than this much above it for each shard: the logged figure
# rounds each shard's cash down to the cent. Every shard the balance reply
# lists now counts, empty ones too (which shards held cash at a past run is
# not known), so with four shards a gap just under 4 cents still matches; the
# page shows the largest gap beside the count. Text, for decimal.Decimal.
LIVE_CASH_CHECK_ABOVE_PER_SHARD_DOLLARS = "0.01"

# The largest gap the Portfolio tab's cash-check note shows is rounded to
# this: the hundredth of a cent the account keeps its cash to. Text, for
# decimal.Decimal.
LIVE_CASH_SHOWN_STEP_DOLLARS = "0.0001"

# Where live_dashboard.py listens: the tab page and its account data on one
# port, the backtest, Data, Pairs and Models pages on another. Two ports are
# two web origins, so nothing on those four pages (or the chart library they
# load from the web) can read the account, and nothing on either port can
# press the defaults server's buttons (DEFAULTS_SERVER_PORT). Loopback only.
LIVE_DASHBOARD_HOST = "127.0.0.1"
LIVE_DASHBOARD_PORT = 8766
LIVE_BACKTEST_PORT = 8767

# The live dashboard's tab page under its two addresses: 127.0.0.1 and localhost
# name one machine but are two web origins. They are the only pages that may
# show the defaults server's pages (its trading page and its run pages) in a
# frame, and the only pages those pages tell, when framed, what they show.
# The pages on LIVE_BACKTEST_PORT (the backtest, Data, Pairs and Models pages) are neither
LIVE_DASHBOARD_ORIGINS = (f"http://{LIVE_DASHBOARD_HOST}:{LIVE_DASHBOARD_PORT}",
                          f"http://localhost:{LIVE_DASHBOARD_PORT}")

# The file that lists, beside the backtest page in PROJECT_ROOT, every
# category and every tied tag ("Category · Tag") the backtest page's filter
# bar offers: one JSON object, {"format": BACKTEST_FILTER_NAMES_FORMAT,
# "categories": [...], "tags": [...]}. The defaults server reads it, when it is
# there, so its trading page's Exclude menus list the same names; it reads at
# most BACKTEST_FILTER_NAMES_MAX_BYTES (1 MiB) and uses nothing of a file that
# is longer, damaged or of another format
BACKTEST_FILTER_NAMES_FILENAME = "backtest_filter_names.json"
BACKTEST_FILTER_NAMES_FORMAT = "backtest-filter-names-v1"
BACKTEST_FILTER_NAMES_MAX_BYTES = 1_048_576

# The backtest's latest per-category k table (DR-81), written beside the
# backtest page in PROJECT_ROOT, only when the backtest ran the option's four
# runs: the table that page's Per-category k Table section shows when it is
# written, as its compact JSON (k_table_text), which load_k_table_json reads
# back and whose SHA-256 gives the table's digest (KTable.digest). A full
# backtest run that did not run them removes an earlier run's file; a
# --dashboard-only rebuild never removes it, so it can leave an earlier run's
# file beside a page that shows another table or none. The defaults server's
# Trading tab offers the table it holds on its Per-category k menu, and reads
# it again (read_k_table_file) whenever a proposal names that table by its
# digest; only a save there copies the table into the live defaults. No live
# run reads it: a live run sizes only from the table saved with its live
# defaults, or, for one run, from the table its --category-k flag gives
K_TABLE_FILENAME = "k_table.json"
# Where read_k_table_file looks for that file: PROJECT_ROOT, where the backtest
# page is written. Read at call time through this module's global, so tests
# can point it elsewhere (tests/conftest.py points it at each test's tmp_path)
K_TABLE_FILE = PROJECT_ROOT / K_TABLE_FILENAME

# The backtest's latest K by days values, written beside the backtest page in
# PROJECT_ROOT as their compact JSON (k_by_days_text), only when the backtest
# measured them and ran its comparison with the set k. A full backtest run that
# measured none removes an earlier run's file; a --dashboard-only rebuild never
# removes it. No live run and no backtest reads it
K_BY_DAYS_FILENAME = "k_by_days.json"
# Where that file is looked for. Read at call time through this module's
# global, so tests can point it elsewhere (tests/conftest.py)
K_BY_DAYS_FILE = PROJECT_ROOT / K_BY_DAYS_FILENAME

# The pair database: one SQLite file in PROJECT_ROOT that holds settled
# potential time-series pairs (one question at two deadlines), with one row
# for each pair for each whole UTC hour both of its contracts were open. It
# also holds single contracts, each with one row for each whole UTC hour at
# which it had a quoted price.
# pair_db.py defines its tables, writes a whole database (pair_db.write_pair_data)
# and opens it read-only (pair_db.open_read_only); pair_features.py names its
# columns, says what each one means and works each one out
PAIR_DATA_FILENAME = "pair_data.sqlite"
# Where the pair database is: PROJECT_ROOT. Every full backtest run writes it
# here (backtest._refresh_pair_data hands this path to pair_db.write_pair_data
# as its out), and pair_db.open_read_only looks here when it is given no path.
# Read at call time through this module's global, so tests can point it
# elsewhere (tests/conftest.py points it at an empty folder for the whole
# session and at each test's tmp_path)
PAIR_DATA_FILE = PROJECT_ROOT / PAIR_DATA_FILENAME
# The text a pair database's meta table holds under "format".
# pair_db.open_read_only refuses a file that holds any other text there. A
# change to the tables, or to what a column means or how it is measured,
# needs a new value, so an older file is refused instead of read as the new one
PAIR_DATA_FORMAT = "pair-data-v8"
# The first day the pair database covers: 1 January 2024. Fixed here, so the
# span it covers never depends on how far back any one run reads.
# backtester.potential_pairs reads the settled markets from this day on and
# opens every candle request at 00:00 UTC of it at the earliest
PAIR_DATA_START_DATE = date(2024, 1, 1)
# The version name of the pair database's download filter,
# backtester._could_ever_pair (a settled market is kept unless its title or
# outcome label already rules out every pair). The settled markets the
# database's list of potential pairs is built from are cached under this
# name, in the file's name and in its meta block:
#   backtest_cache/settled_markets_<start date>_pair-data-v1_nomve.jsonl.gz
# so that list has a cache file of its own and never replaces the backtest's,
# which is named by SETTLED_PREFILTER_CACHE_TAG. Give it a new name whenever
# _could_ever_pair changes, or the wording rules it reads a market through
# (scanner.deadline_profile and the patterns behind it) change what it keeps,
# as SETTLED_PREFILTER_CACHE_TAG gets one whenever backtester._can_ever_enter
# changes: a filter made looser under the old name would be served a cached
# list missing the markets it now keeps. A new name makes the next backtest
# run put those settled markets together again in full from the cached day
# files (the first time, on 17 December 2026, it took about 33 minutes while
# also downloading every archive day file again and looking up 843,310 event
# titles),
# so the rename stays a person's decision: tests/test_potential_pairs.py's
# TestTheDownloadFilterName pins one SHA-256 over the code of
# _could_ever_pair and of every scanner function and table it reaches
# (comments and docstrings left out) beside this name, and fails on any
# change to that code until someone updates the pinned hash, and renames
# this too when the change can make the filter keep a market it used to
# drop. Its text looks like PAIR_DATA_FORMAT's, but the two name different
# things and are renamed apart (a new database format leaves the cached
# markets as they are, and a new name here leaves the database's format as it
# is)
PAIR_DATA_PREFILTER_TAG = "pair-data-v1"
# The windows the pair database measures each price movement and each
# contract's trading volume over, as (column-name suffix, length in seconds):
# the last hour, day, week (7 days) and month (30 days). Each movement or
# volume column ends in its window's suffix (a_mid_chg_1d, a_volume_1w, ...;
# pair_features.SNAPSHOT_COLUMNS lists them in this order)
PAIR_FEATURE_WINDOWS: tuple[tuple[str, int], ...] = (
    ("1h", 3_600), ("1d", 86_400), ("1w", 604_800), ("1m", 2_592_000))
# The windows the two contracts' trading volumes are compared over, by suffix:
# the last hour, day and week. For each, the pair database holds how much more
# of contract B traded than of contract A, in percent of the average of the two
# (volume_diff_pct_1d, ...), and the same without its sign
# (volume_abs_diff_pct_1d, ...). Each must be a suffix of PAIR_FEATURE_WINDOWS,
# whose volumes are the ones compared
PAIR_VOLUME_DIFF_WINDOWS: tuple[str, ...] = ("1h", "1d", "1w")
# The window the pair database measures each contract's net buying over: how much
# more of what traded was bought as YES than as NO (a_net_buying_1w, ...). A
# suffix of PAIR_FEATURE_WINDOWS: 7 days, long enough for most contracts to have
# traded
PAIR_NET_BUYING_WINDOW = "1w"
# The fewest trades in that window for a contract to have a net buying: with one
# or two trades it would read as all one way, which says nothing
PAIR_NET_BUYING_MIN_TRADES = 5
# The windows the pair database measures volatility over, by suffix: the last
# hour, day, week and month. Volatility is how much something jumps: each
# contract's price (a_volatility_1d, ...) and the gap between the two prices
# (spread_volatility_1m, ...). The month's is the pair's usual level, to hold
# the day's against. Each must be a suffix of PAIR_FEATURE_WINDOWS and a whole
# number of hours. Every window is measured from one minute to the next, on
# one-minute prices (MINUTE_CANDLE_PERIOD_MINUTES), so the figures can be held
# against one another. A live run whose model reads one asks for the longest
# window's minutes for each contract it scores (model_live.CandleReads.minutes)
PAIR_VOLATILITY_WINDOWS: tuple[str, ...] = ("1h", "1d", "1w", "1m")
# The windows whose volatilities the pair database sets against each other, as
# (shorter, longer): the shorter window's figure in percent of the longer one's
# (a_volatility_pct_1h_of_1d, ...). Above 100 means the price has jumped more
# lately than it usually does. Each must be a suffix of PAIR_VOLATILITY_WINDOWS
PAIR_VOLATILITY_RATIOS: tuple[tuple[str, str], ...] = (("1h", "1d"), ("1h", "1w"), ("1d", "1w"))
# The share of a window's moves that must be known for it to have a
# volatility: half. With fewer, a contract listed two days ago would show a
# 30-day figure
PAIR_VOLATILITY_MIN_SHARE = 0.5
# The fewest days left to contract A's deadline for a pace (the chance of the
# event per day) to be read from its price: a price on the last day, spread over
# a few hours, would give a pace nothing else could match
PAIR_PACE_MIN_DAYS = 1.0
# The oldest, in hours, the candle (Kalshi's hourly price record) a pair
# database row reads a contract's quote from may be: 168 hours, 7 days. A
# contract whose latest candle is older counts as having no quote at that hour,
# since a price no one has traded or moved for a week says little about the
# price now
PAIR_FEATURE_MAX_CARRY_HOURS = 168
# The lowest and highest price, in dollars, of a candle quote the backtest's
# entry step can buy on: backtester._find_entry skips a Monday on which either
# contract's YES ask lies outside $0.01-$0.99 as settled or illiquid, and
# historical.fetch_candlesticks always stores a candle's NO ask inside the same
# range. The pair database counts a pair as buyable at an hour only when both
# YES asks lie inside it (pair_features.snapshot_columns), and reads a
# candle's NO ask outside it as missing (pair_features.leg_history).
# _find_entry writes both prices out itself; the candle fetch writes out the
# $0.01 floor and caps at CANDLE_NO_ASK_CEILING, the same value as the top
# here. tests/test_pair_features.py checks that each matches this pair
PAIR_FEATURE_QUOTE_RANGE: tuple[float, float] = (0.01, 0.99)
# How many contracts' candles (hourly and one-minute) and trades the pair database's writer
# (pair_db.write_pair_data) holds at once: 64. The contract used longest ago is
# dropped first, so the writer never holds every market's, and each contract's
# are read once while it stays held. A contract at a later deadline than a pair's
# own, whose candles the pair's pace is compared with, counts among them. The
# writer works through the pairs sorted by
# ticker, so the rungs of one event's ladder, which share contracts, usually
# come one after another: 64 is enough that a ladder's contracts usually stay
# held while its pairs are written (a pair with a contract from elsewhere
# sorted among them can push a rung out, to be read again)
PAIR_DATA_LEG_CACHE_SIZE = 64
# How many rows the pair database's writer inserts at a time: 5,000. Enough
# rows for a quick insert, few enough to keep memory small. In the snapshots
# table (the hourly rows), fewer than twice this many rows wait at once, and
# a row held as Python numbers takes about 2.4 KB, so they stay under about
# 24 MB. The same size batches the pair_onehot rows (one per pair, one value
# per one-hot column): with the roughly 870 one-hot columns Kalshi's
# categories and tags can give, a batch is about 35 MB
PAIR_DATA_INSERT_BATCH_ROWS = 5_000
# The largest share of the potential pairs' markets whose candle fill may fail
# before a backtest run refuses to rebuild the pair database:
# 0.05, 5%. The pairs of the markets a fill got no candles for would be left
# out as no_candles, so past this share backtest._refresh_pair_data keeps the
# old file, with one WARNING. A miss is either a request Kalshi failed or
# limited (not cached, so the next run asks Kalshi again) or a market that
# misses on every run (no close time to end a request at, none served by
# either endpoint, or no candle in its window); should misses of that second
# kind ever pass this share, every rebuild is refused until it is raised.
# The real rebuild of 17 December 2026 got no candles for 22 of its pairs'
# 2,292 markets (about 1%), well inside this share.
# The same share caps the one-minute prices that may be missing, there
# counted by how long the markets without any were open and not by market
# (backtester._fill_minute_candles), because a long-lived market fills more
# hourly rows. It cannot see a market Kalshi answers only in part: such hours
# are found one by one (pair_features.minutes_complete), their moves count as
# not known, and the writer's last log line counts them.
# The contracts in no pair are downloaded after the pairs' and never stop a
# rebuild: when more than this share of them have prices missing, the run logs
# one WARNING (backtest._log_unpaired_fill)
PAIR_DATA_MAX_FAILED_SHARE = 0.05
# The smallest share of the old pair database's pairs a rebuild must keep:
# 0.90, 90%. backtest._refresh_pair_data counts the pairs the old file holds
# (pair_db.stored_pair_count, through the read-only reader) and hands
# pair_db.write_pair_data the least it may keep; a build that would keep fewer
# is refused before it takes the old file's place, and the old file stays, with
# one WARNING. With no old file, or one that cannot be read, there is no such
# floor. Settled markets only ever join the list, so a sound rebuild keeps
# about as many pairs as the last one or more: the real database of
# 17 December 2026 holds 3,209 pairs, so a rebuild of it must keep at least
# 2,889
PAIR_DATA_MIN_KEPT_SHARE = 0.90

# The models' results, laid out for the Models page (model_page.py draws them
# and the dashboard's Models tab shows that page; backtester.ModelResults, one
# ModelView per "From" month and row set, and backtester.model_results_problems,
# the layout's one shape check). A model here forecasts the chance that a
# time-series pair pays, from the pair database's columns. The backtester
# binds its model constants by value:
# for the results' layout, those below (MODEL_CONTRACT_BASE only through
# is_contract_kind), MODEL_FILE_PATTERN, and
# MODEL_CALIBRATION_BINS, MODEL_IMPORTANCE_TOP and MODEL_TRAINING_CHANGE_NAMES in the
# "Model training" block; for the models' replays and scores,
# MODEL_RULES_CHOICES and its two values and MODEL_PROBABILITY_BOUNDS (model
# mode's block), and
# MODEL_LABEL_SETTLE_DAYS and MODEL_SEED (the "Model training" block). A test
# that patches one patches the backtester's
# binding. A change to any of them, a page name included, changes the
# backtest's code fingerprint: the next --dashboard-only then refuses the
# saved sweep until a full backtest run saves a new one (or
# --accept-changed-simulator is passed).
# The four kinds of pair model, in the order every table and menu shows them: a
# logistic regression ("logit"), a random forest, XGBoost (gradient-boosted
# trees) and a small neural network. ModelResults names each kind by these
# words in its final_models, not_trained and per-kind tables
MODEL_KINDS: tuple[str, ...] = ("logit", "random_forest", "xgboost", "neural_network")
# The one more forecast MODEL_EQUAL_AVERAGE adds: the plain average of the four
# pair kinds' chances. It is trained on nothing itself, so it is not in MODEL_KINDS
MODEL_AVERAGE_KIND = "equal_average"
# The single-contract kinds: the same four sorts of model, each forecasting the
# chance that one contract settles YES. Asked about both contracts of a pair, it
# gives the chance the pair pays (model_wrappers.PairFromContracts). A training
# run trains every kind here beside MODEL_KINDS; with none, it trains no model of
# single contracts. A run's results list every kind here, trained or with why
# not, or none of them (backtester._model_kind_problems). Annotated, as
# MODEL_KINDS is: new_models edits only annotated lists of kinds
MODEL_CONTRACT_KINDS: tuple[str, ...] = (
    "contract_logit", "contract_random_forest", "contract_xgboost", "contract_neural_network")
# The kind whose settings, grid and training version each one uses
MODEL_CONTRACT_BASE: dict[str, str] = {
    "contract_logit": "logit", "contract_random_forest": "random_forest",
    "contract_xgboost": "xgboost", "contract_neural_network": "neural_network"}
# Every kind a model file, a saved choice of one or a run's results may name,
# in the order every table and menu shows them. The average is here whether or
# not it is switched on: a choice of it that was saved while it was on must
# still be read once it is off, or every live run would stop. So is every
# single-contract kind, whether or not a run trains it, for the same reason
MODEL_FILE_KINDS: tuple[str, ...] = (*MODEL_KINDS, MODEL_AVERAGE_KIND, *MODEL_CONTRACT_BASE)
# Each kind's name as a page shows it: the header of each trained kind's
# column in a view (ModelView.columns)
MODEL_NAMES: dict[str, str] = {
    "logit": "Logit", "random_forest": "Random forest", "xgboost": "XGBoost",
    "neural_network": "Neural network", MODEL_AVERAGE_KIND: "Equal average",
    "contract_logit": "Logit (single)", "contract_random_forest": "Random forest (single)",
    "contract_xgboost": "XGBoost (single)",
    "contract_neural_network": "Neural network (single)"}


def model_family(kind: str) -> str:
    """
    Name the kind whose settings a kind uses: itself, or a single-contract kind's base.

    Args:
        kind (str): One of MODEL_FILE_KINDS.

    Returns:
        str: That kind, e.g. "xgboost" for "contract_xgboost".
    """
    return MODEL_CONTRACT_BASE.get(kind, kind)


def is_contract_kind(kind: str) -> bool:
    """
    Say whether a kind is a single-contract kind, whatever kinds a run was asked for.

    Args:
        kind (str): One of MODEL_FILE_KINDS.

    Returns:
        bool: True for one of the four single-contract kinds.
    """
    return kind in MODEL_CONTRACT_BASE


# The simple forecasts every model is compared with (backtester.ModelYardstick),
# in table order, each with the name a page shows. Each is the chance that a
# pair pays, worked out from the pair's gap (the later contract's middle price
# less the earlier one's) as 1 - k x gap:
#   price: Kalshi's own price, a k of 1
#   month_k: the k that month's training pairs give (model_lab.monthly_k)
#   saved_k: the single k saved on the Trading tab
MODEL_YARDSTICK_NAMES: dict[str, str] = {
    "price": "Kalshi's price", "month_k": "Monthly k", "saved_k": "Your saved k"}
# What the last step of a month's model, which turns its own forecasts into
# chances, did to the order it ranks pairs in (ModelResults.month_checks). A
# model with no such step has None instead:
#   kept: the pairs it ranked highest still have the highest chances
#   reversed: the pairs it ranked highest have the lowest chances
#   fixed: the step is built so that it cannot reverse the order
MODEL_RANKINGS: tuple[str, ...] = ("kept", "reversed", "fixed")
# The forecast rows of a Models-tab view (ModelView.metrics), in table order.
# "Would buy" means the forecast beats the pair's cost plus fee (its break-even):
#   accuracy_ratio: 2 x AUC - 1, AUC (short for "area under the curve")
#     being the chance a random paying pair's hour gets a higher forecast
#     than a random losing one's: 1 is perfect, 0 a coin flip, below 0 worse
#     than one (-1 to 1)
#   precision: of the hours the forecast would buy, the share whose pair paid
#   recall: of the hours whose pair paid, the share the forecast would buy
#   f1: precision and recall in one figure, counted alike (their harmonic
#     mean, which is near the lower of the two): 1 is perfect (0 to 1)
#   f0_5: the same with precision counted for more (the F-score whose beta is
#     0.5): a buy that loses costs money, a missed one does not (0 to 1)
#   brier_score: the mean of (forecast - outcome) squared, the outcome being 1
#     for a pair that paid and 0 for one that did not: 0 is perfect (0 to 1)
#   log_loss: the mean of minus the natural log of the chance the forecast gave
#     what happened: 0 is perfect (0 or more)
#   share_paid: of the hours counted, the share whose pair paid: the base rate
#     the other rows are read against, the same for every column
# The money figures (trades, win rate, return, end value, max drawdown, Sharpe
# and Sortino ratios) are not stored: they are worked out from each column's
# replay (ModelView.replays)
MODEL_METRICS: tuple[str, ...] = (
    "accuracy_ratio", "precision", "recall", "f1", "f0_5", "brier_score", "log_loss",
    "share_paid")
# The forecast rows of the single-contract models' own table, where one contract at
# a time is forecast (ContractView.metrics): those of MODEL_METRICS that say how good
# a forecast is. Precision, recall, F1 and F0.5 judge what it would buy, and the bot
# never buys one contract alone. ContractView.share_yes is the base rate, in
# share_paid's place
MODEL_CONTRACT_METRICS: tuple[str, ...] = ("accuracy_ratio", "brier_score", "log_loss")
# Which hours a view's forecast rows count: "all", every hour of the view's
# pairs in which the pair could be bought (the scores read a fixed-rate
# sample of them), or "monday", only the weekly checkpoint hour the backtest
# buys at (SCHEDULED_RUN, Monday 9am Pacific)
MODEL_ROW_SETS: tuple[str, ...] = ("all", "monday")
# One more set of hours, there only when the saved settings hold rules a model
# could keep: the "all" hours at which those rules (the spread band, "Skip if
# closing within" and the excluded categories and tags) allowed the pair. It
# is not in MODEL_ROW_SETS, whose sets every result has
MODEL_ROW_SET_RULES = "my_rules"
# The three ways a time-series pair can settle, written as contract A's result
# / contract B's result (A is the contract whose wording states the earlier
# deadline): "yes/yes" and "no/no" pay $1 a pair, "no/yes" (the event happened
# between the two deadlines) pays $0. A YES with B NO cannot happen for nested
# deadlines, so it has no entry. ModelResults.settle_dropped counts pairs by these
MODEL_OUTCOMES: tuple[str, ...] = ("yes/yes", "no/no", "no/yes")

# ── Model mode ────────────────────────────────────────────────────────────────
# Model mode is a live setting (LiveSettings.model, a ModelPin naming one
# trained model file by its SHA-256 fingerprint): each time-series pair is
# sized, added to and trimmed at that model's forecast of the chance the pair
# pays, in place of k (model_interval_discount, through the one k rule,
# pair_interval_discount). Every run mode takes model mode, real-money runs
# included: main.py loads the pinned file first and exits 2 when it cannot.
# The lowest and highest chance a model's forecast is held to before it prices
# a pair: 0.1% and 99.9%, so no forecast reads a pair as certain to pay
# (which would make its k 0, a riskless bet) or certain to lose
MODEL_PROBABILITY_BOUNDS: tuple[float, float] = (0.001, 0.999)
# What model mode holds fixed with Model rules at "All pairs", whatever was
# saved: tier floors off, the spread
# band 0-100%, no selling at a level (and so no minimum of days for it), no
# "Skip if closing within", no per-category k and no K by days (the model
# replaces k).
# LiveSettings refuses a model with any other value here, naming each. The
# size cap, the four rebalance settings (Rebalance, Min. price movement,
# Rebalance until, Wait after a trade) and both exclusions stay the run's own;
# k is kept but unused. Read it through model_fixed_toggles, which leaves out
# the two "My rules" keeps
MODEL_FIXED_TOGGLES = {
    "tier_floors": False, "spread_band": (0.0, 1.0), "sell_at": None,
    "sell_min_days": None, "buy_min_days_to_close": None, "category_k": None,
    "k_by_days": None,
}
# The toggles of the run's own that "My rules" keeps in model mode: the spread
# band and "Skip if closing within"
MODEL_KEPT_TOGGLES = ("spread_band", "buy_min_days_to_close")


def model_fixed_toggles(model_rules: str) -> dict[str, object]:
    """
    Name what model mode holds fixed under one choice of "Model rules", with each value.

    The one answer for everything that turns a model on or checks a run that
    has one: LiveSettings, main.py's --model, the Trading tab's page and
    script, the Backtest tab's link to it, and the backtest's model replays.
    So a place that should keep a person's own spread band and closing rule
    can never overwrite them by reading the longer list.

    Args:
        model_rules (str): One of MODEL_RULES_CHOICES.

    Returns:
        dict[str, object]: A new dict of toggle name -> the value model mode
            needs it at. All seven of MODEL_FIXED_TOGGLES for "All pairs";
            the five without MODEL_KEPT_TOGGLES for "My rules".

    Raises:
        ValueError: If model_rules is no such choice.
    """
    # isinstance first: a JSON list or object is refused here by name
    if not isinstance(model_rules, str) or model_rules not in MODEL_RULES_CHOICES:
        raise ValueError(f"model_rules must be {' or '.join(map(repr, MODEL_RULES_CHOICES))}, "
                         f"got {model_rules!r}")
    kept = MODEL_KEPT_TOGGLES if model_rules == MODEL_RULES_MINE else ()
    return {name: value for name, value in MODEL_FIXED_TOGGLES.items() if name not in kept}


# A trained model file's bare name: "<kind>-<when it was trained, in UTC, as
# YYYYMMDDTHHMMSSZ>-<the first 8 hex digits of the file's SHA-256>.joblib",
# the kind one of MODEL_FILE_KINDS. The one definition of the name: ModelPin checks
# a pin's file against it, and the models' results' shape check
# (backtester.model_results_problems) each final model's file. Its named
# groups are "kind", "moment" (the YYYYMMDDTHHMMSSZ part) and "prefix" (the 8
# hex digits). Meant for fullmatch, so nothing may come before or after it
MODEL_FILE_PATTERN = re.compile(
    r"(?P<kind>" + "|".join(re.escape(kind) for kind in MODEL_FILE_KINDS) + r")"
    r"-(?P<moment>[0-9]{8}T[0-9]{6}Z)-(?P<prefix>[0-9a-f]{8})\.joblib")
# How far, in dollars, each of a pair's four asks and its mid spread may have
# moved between the model's row (the quotes the model scored the pair at) and
# the order books a run has just read, for the score to be used: 2 cents
# (quotes_held). A live Kelly trim in model mode (seller._trim_one) runs that
# check, so a held pair whose quotes moved further is not trimmed on that
# score, and so does the scorer of pairs to buy or add to
# (model_live.score_pairs), which leaves such a pair unscored
MODEL_MAX_QUOTE_DRIFT = 0.02
# How many markets' recent hourly candles model_live reads at once when it
# builds the rows a trained model scores live pairs on: 4 threads. Each
# market is read once per run (historical.recent_candles, about 37 days of
# hourly candles, under 1,000 candles, so one request per market), and
# recent_candles pauses RECENT_CANDLES_RATE_LIMIT_SLEEP_SECONDS (0.05 s)
# after each request, so at most 4 requests are in flight at once, a small
# multiple of the one-at-a-time rate live selling already reads at. In the
# first production dry run in model mode (18 December 2026) the scorer of
# pairs to buy read 126 markets in about 5 seconds (about 25 a second),
# with no HTTP 429 and no retry. One-minute candles take more: 30 days of
# them are up to 9 requests a market (7 on average over 30 open markets on
# 2026-12-29), so at that rate 120 markets would add about 35 seconds. A read Kalshi turns away
# for its rate limit (HTTP 429) is retried with a pause, as every read-only
# request is, and a read that still fails leaves its pairs unscored. A run
# reads them only in model mode
MODEL_SCORE_READ_WORKERS = 4

# ── Model training (model_lab.py) ─────────────────────────────────────────────
# model_lab.py trains the four kinds of pair model (MODEL_KINDS) and the four
# kinds that forecast one contract at a time (MODEL_CONTRACT_KINDS) on the pair
# database and tests them month by month ("walk-forward"): each tested month has
# its own model, which learned only from pairs, or single contracts, whose
# outcome was known before that month began and is scored on that month's hours.
# A final model of each kind is then built the same way from all that are known
# by the last day of data.
# Every full backtest run trains them (backtest._train_models calls
# model_lab.train_in_process into MODELS_DIR, after the pair database's rebuild
# and before the sweep; --no-models skips it) and replays each trained model
# for the Models tab's results. A live run in model mode, real-money or
# not, loads the one file its pin names (model_live.load_pinned_model).
# The models folder's name, and the folder: PROJECT_ROOT / "models". It holds
# each kind's final model files (MODEL_FILE_PATTERN), the list of them
# (MODEL_MANIFEST_FILENAME), the kept forecasts (MODEL_PREDICTIONS_FILENAME)
# with their checksum (MODEL_PREDICTIONS_CHECKSUM_FILENAME) and the month models (MODEL_WALK_FORWARD_DIRNAME). Read at call time
# through this module's global, so tests can point it elsewhere
MODELS_DIRNAME = "models"
MODELS_DIR = PROJECT_ROOT / MODELS_DIRNAME
# The folder, inside the models folder, that keeps each tested month's model
# of each kind: "<kind>-<YYYY-MM>-<first 16 hex digits of its key>.joblib".
# A later training run reuses a month's model while its key (a SHA-256 of
# everything the model learned from and how) is unchanged. Nothing deletes
# an old month's file: delete them by hand when they are no longer wanted
MODEL_WALK_FORWARD_DIRNAME = "walk_forward"
# The SQLite file, inside the models folder, of the forecasts training kept:
# each tested month's model's forecast for every hour its test pairs could
# be bought in that month, and for every pair's row at each day's 9am
# Pacific checkpoint, with each row's facts beside it (its pair's outcome,
# break-even price, event group and four asks). It also holds each month's
# single k, each test pair's deadlines, categories and tags, how each
# month's model scored on the hours it learned from, and the settings picked
# for each model with every choice's score, or why none was picked. For the
# single-contract models it holds four tables more: the chance each gave both
# contracts of every pair it forecast (leg_forecasts), the settled contracts
# they are scored on (tested_contracts), a sample of those contracts' hours and
# every one of theirs at a Monday checkpoint (contract_test_rows), and each
# model's forecast of each hour kept (contract_forecasts). Outside
# model_lab's own training, its ten readers daily_forecasts, scored_rows,
# contract_scored_rows, leg_rows, pair_facts, yardstick_hours,
# forecasts_belong_to, settings_changed_since, same_hours_differ and
# run_from_file are the only code that reads its tables; no other module reads
# its SQL
MODEL_PREDICTIONS_FILENAME = "predictions.sqlite"
# The SHA-256 of the forecasts file as training left it, in a text file beside
# it. A training run carries on with the forecasts file only when the two agree;
# otherwise it makes every forecast again from the months' models and trains the
# final models again. Deleting this file only makes the next training do that
MODEL_PREDICTIONS_CHECKSUM_FILENAME = "predictions.sha256"
# The text the forecasts file's meta table holds under "format": a reader
# refuses a file that holds any other, and a training run starts a new file
# instead of reusing one. Changing a table's columns, or what a value in one
# means, needs a new text. A new table does not: a run adds the table to the
# file it carries on with. A reader that may be given an older file looks for
# the table first and, when it is missing, says to train again or does without
MODEL_PREDICTIONS_FORMAT = "model-predictions-v1"
# The list of final model files, inside the models folder: a JSON object
# holding MODEL_MANIFEST_FORMAT and one entry per final model file
# (model_entry_to_json's object), oldest first. It only ever gains entries.
# It says what was trained, for a page to show; a model file is always
# checked against its own bytes (their SHA-256 fingerprint), never against
# what this list says alone
MODEL_MANIFEST_FILENAME = "manifest.json"
MODEL_MANIFEST_FORMAT = "model-manifest-v1"
# The text every model file model_lab writes (a final model or a month's
# model) holds under "format", and part of every model's key. A new text gives
# every model a new key, and a live run in model mode refuses every file that
# holds the old one, so change it only when a file can no longer be read as
# before. A field its readers may ignore needs no new text: "row_weights",
# which a file holds only when MODEL_ROW_WEIGHTS is not "hour", is one;
# "changes", which a pair model's file holds only when a change of MODEL_CHANGES
# is on and a single-contract model's always, is
# another; and "picked", the settings picked for the model with every choice's
# score, or why none was, which a file of any kind but the average holds, a third.
# Nor does a model built from model_wrappers.py: each part there carries a
# version of its own, and loading refuses a different one
MODEL_FILE_FORMAT = "model-file-v1"
# The log file a training run writes, in PROJECT_ROOT: when it started, one
# line for each tested month and kind (trained or reused), one for the settings
# picked for each model it trained, and how it finished or why it failed.
# model_lab's command line and a backtest run's training
# (backtest._train_models) read MODEL_LAB_LOG_FILE when they run, so tests can
# point it elsewhere
MODEL_LAB_LOG_FILENAME = "kalshi_model_lab.log"
MODEL_LAB_LOG_FILE = PROJECT_ROOT / MODEL_LAB_LOG_FILENAME
# The days after contract B's stated deadline before a pair's outcome counts
# as known: 14. A pair learns a month's model only when its later stated
# deadline plus these days falls before the month began (and both contracts
# had settled by then), and it is a test pair only when its later deadline
# plus these days is on or before the last day of data. A YES settles as soon
# as its event happens, but a NO only after its deadline has passed (half of
# them within about 10 hours, 95% within about 5.5 days), so without these
# days the newest pairs that paid on two NOs would be missing from training
# and from the tests. A single contract follows the same rule by its own stated
# deadline
MODEL_LABEL_SETTLE_DAYS = 14
# The most hourly rows one month's model learns from: 200,000. Each row is
# kept or not by a fixed hash of its two tickers and its hour
# (model_lab.row_draw), or, for a single-contract model, by the draw stored with
# each contract's hour (pair_features.contract_draw). With MODEL_ROW_WEIGHTS at
# "hour" there is one rate for
# the whole month, min(1, this / the month's rows), so every row counts the
# same and a pair gives rows in proportion to the hours it could be bought.
# With any other choice a row that counts more is kept more often, and the
# rates still add up to this many rows, except for the rows "pair_capped"
# learns from: MODEL_PAIR_ROW_CAP alone sets how many of those are kept
MODEL_TRAIN_MAX_ROWS = 200_000
# How much each training row (one hour one pair could be bought) counts:
#   hour: every row the same, so a pair open for months outweighs many short
#     ones
#   pair_planned: 1 / the pair's planned hours, so each pair has about one
#     vote. Planned hours run from the pair's first hourly row to the end of
#     contract A's stated deadline. They are known on the first day; the hours
#     a pair really lasted are not, and would give its result away, since a
#     market closes early when its event happens
#   pair_event_root: pair_planned / the square root of how many of the event
#     group's training pairs could be bought that hour
#   pair_event: pair_planned / that number of pairs
#   pair_capped: every kept row the same, each kept with a chance of
#     MODEL_PAIR_ROW_CAP / the pair's planned hours. The rows kept back to
#     calibrate the model stay as pair_planned has them
#   pair_leaf: pair_planned, with a larger smallest leaf for the random forest
#     (model_lab._leaf_size), so one leaf is not filled by one pair's hours
# Any value but "hour" gives every pair model a new key, so each is trained again,
# and trains no single-contract model: those are built for "hour" alone. So once a
# saved backtest has results for one, such a change needs a full backtest
# (new_models.load_saved_run).
# scripts/model_weight_test.py compares them on past purchases. The Models page
# says which one its models were trained with, in MODEL_ROW_WEIGHT_NOTES' words
MODEL_ROW_WEIGHT_CHOICES: tuple[str, ...] = (
    "hour", "pair_planned", "pair_event_root", "pair_event", "pair_capped", "pair_leaf")
MODEL_ROW_WEIGHTS = "hour"
# The fewest planned hours a pair, or a single contract, is counted as having: 24,
# so one first listed on its deadline day does not count for many times its share.
# The monthly k every model is compared with counts pairs this way whatever
# MODEL_ROW_WEIGHTS says, so a change here needs a full backtest
# (new_models.check_shared_settings). The neural network counts them this way
# too when it decides where to stop (MODEL_PARAMS), so a change gives its models
# a new key whatever else is set. As shipped it gives every kind's models one,
# since the switches that are on (MODEL_CHANGES) count this way too
MODEL_WEIGHT_MIN_LIFE_HOURS = 24
# About how many rows "pair_capped" keeps of a pair that could be bought in
# every hour of its planned life: 16. About 37% of hours can be bought, so a
# usual pair keeps about 6
MODEL_PAIR_ROW_CAP = 16
# What each choice of MODEL_ROW_WEIGHTS means, in the words the Models page uses
# (model_page's "How to read this page", which adds the end of the sentence)
MODEL_ROW_WEIGHT_NOTES: dict[str, str] = {
    "hour": "Every row counts equally",
    "pair_planned": "Each pair counts about once, however many hours it was open",
    "pair_event_root": "Each pair counts about once, and less while other pairs on its event "
                       "could be bought too",
    "pair_event": "Each pair counts about once, shared with the other pairs on its event that "
                  "could be bought at the same hour",
    "pair_capped": f"Every kept row counts equally, with about {MODEL_PAIR_ROW_CAP} rows kept "
                   "at most for each pair",
    "pair_leaf": "Each pair counts about once, and each forecast of the random forest rests on "
                 "more rows"}
# Whether each model starts from Kalshi's own price. The price here is the
# chance the month's single k gives a pair, 1 - k x its gap (model_lab.monthly_k);
# for a single-contract model it is the middle of the contract's own prices.
# With True, XGBoost and the logistic regression learn only what to add to that
# price, and a last step takes the place of calibration for every kind: in
# log-odds, the forecast is the price + a level + a share of the model's
# difference from the price. The level and the share (0 to 1) are fitted on
# events the model did not learn from and pulled toward 0, so a model that adds
# nothing gives the price back (model_wrappers.fit_last_step). True, as shipped;
# with False each model forecasts on its own and is calibrated
# (MODEL_CALIBRATION). Each way gives every model its own key
MODEL_PRICE_START = True
# How hard the last step's level and share are pulled towards 0, where a forecast
# is the price itself: 8 x each one squared is added to the misses it is fitted
# on, one miss per event. Fixed, never chosen from the data
MODEL_LAST_STEP_PULL = 8.0
# Whether each model has settings chosen for how many events there are, not how
# many hours. An event's hours all share its result, so a few hundred events can
# look like tens of thousands of separate facts to a model that counts rows.
# With True, every pair kind takes MODEL_SIZED_PARAMS in place of MODEL_PARAMS,
# rows are chosen and weighted as "pair_planned" does whatever MODEL_ROW_WEIGHTS
# says, and the weights XGBoost and the logistic regression learn with add up to
# the number of events. It gives every pair model a new key, and no single-contract
# model is trained, since those are built for hour weights alone: turning it on then
# needs a full backtest, as another MODEL_ROW_WEIGHTS does. False, as shipped,
# changes nothing
MODEL_SIZED_TO_EVENTS = False
# Whether each model reads its inputs in a form that is easier to learn from. With
# True, every pair model starts with one more step (model_wrappers.ReshapedInputs)
# that turns the pair database's columns into MODEL_RESHAPED_COLUMNS: a missing bid
# counts as a bid of $0 (1 cent in Kalshi's own chance, as everywhere else), huge
# counts are drawn in with a logarithm, columns that say the same thing are merged,
# and a pair's categories become one number and its tags another. A single-contract
# model has a step of its own (model_wrappers.ContractInputs), which makes
# MODEL_CONTRACT_RESHAPED_COLUMNS of its one contract's columns. The step is saved
# inside the model's file, so training, the monthly tests, the backtest's replays
# and live runs all read a row the same way. The pair database stays as it is, and
# so does the outcome a model learns to forecast. True, as shipped, by the user's
# choice: no accuracy test has compared the two ways yet. With False the models read
# the stored columns themselves. Each way gives every model its own key, so the
# first training one way trains them all, and switching back uses the other way's
# again. A live run follows the model file saved for it, never this setting
MODEL_RESHAPED_INPUTS = True
# The numbers that step uses. Fixed, never chosen from results:
#   LEAST_PRICE: a price is held at least half a cent from $0 and from $1 before it
#     becomes log-odds. Half a cent is the mid of a 1-cent ask with no bid
#   LEAST_HOURS: contract A counts as having at least 12 hours left when the steady
#     pace is worked out, since a pace measured over its last hours means nothing
#   SCORE_PULL: a category's score is pulled toward every event's average as if by 20
#     more events, so a category needs 20 events before its own record weighs as much
#   SCORE_PARTS: a model learns with scores that leave out the row's own event: the
#     events are dealt into 5 parts, and each part is scored from the other four
MODEL_RESHAPE_LEAST_PRICE = 0.005
MODEL_RESHAPE_LEAST_HOURS = 12
MODEL_RESHAPE_SCORE_PULL = 20
MODEL_RESHAPE_SCORE_PARTS = 5
# The columns each pair model then reads, in order, each with what it holds in plain
# words (the Models page shows them). "Log-odds" is the natural log of a chance over
# its opposite: 0 for 50%, about 2.2 for 90%. A column "in log form" holds the
# natural log of 1 + the number. No statement here that the simulator reads, itself
# or through another, may use the names of its loops' variables: the check of the
# code behind a saved backtest follows names (backtest._config_closure), and would
# then refuse that backtest after any edit to this list
MODEL_RESHAPED_COLUMNS: dict[str, str] = {
    "price_odds": "Kalshi's own chance that the pair pays, 1 less the price gap, in log-odds",
    "a_price_odds": "Contract A's mid price in log-odds; a missing bid counts as $0",
    "a_no_bid": "1 when nobody bids for contract A, else 0",
    "a_width": "Contract A's YES ask less its YES bid; with no bid, the whole ask",
    "b_width": "Contract B's YES ask less its YES bid; with no bid, the whole ask",
    "gap_over_pace": "The price gap less the gap there would be if the event were equally "
                     "likely on every day left",
    "gap_days": "The days between the two deadlines",
    "a_hours_left_log": "Hours to contract A's deadline, in log form",
    "b_hours_left_log": "Hours to contract B's deadline, in log form",
    "a_quote_age_log": "How many hours old contract A's quotes are, in log form",
    "b_quote_age_log": "How many hours old contract B's quotes are, in log form",
    **{f"{leg}_volume_{suffix}_log": f"Contracts of {leg.upper()} traded in the last {words}, "
                                     "in log form"
       for leg in ("a", "b") for suffix, words in (
           ("1h", "hour"), ("1d", "day"), ("1w", "7 days"), ("1m", "30 days"))},
    "a_open_interest_log": "Contracts of A held open, in log form",
    "b_open_interest_log": "Contracts of B held open, in log form",
    "b_turnover": "Contract B's trades in the last 7 days against its open contracts, as the "
                  "difference of the two in log form",
    "b_pickup": "Contract B's trades in the last day against its usual day of the last 7, as "
                "the difference of the two in log form",
    **{f"volume_{absolute}diff_pct_{suffix}": f"{what} in the last {words}, in percent of the "
                                              f"average of the two: {ends}"
       for absolute, what, ends in (
           ("", "Contract B's trades less contract A's", "200 when only B traded, -200 when only "
                                                         "A did, 0 when neither did"),
           ("abs_", "How far apart the two contracts' trades were", "from 0 when they were equal to "
                                                                    "200 when only one traded"))
       for suffix, words in (("1h", "hour"), ("1d", "day"), ("1w", "7 days"))},
    "open_interest_diff_pct": "Contracts of B held open less those of A, in percent of the average "
                              "of the two: 200 when only B has any, -200 when only A has",
    "open_interest_abs_diff_pct": "How far apart the two contracts' numbers held open are, in "
                                  "percent of the average of the two: from 0 to 200",
    **{f"{measure}_{suffix}": f"{what} over {words}"
       for measure, what in (
           ("a_price_move", "How far contract A's price moved, in log-odds,"),
           ("price_move", "How far Kalshi's chance that the pair pays moved, in log-odds,"),
           ("width_move", "How far contract B's width less contract A's moved, in dollars,"))
       for suffix, words in (("1h", "the last hour"), ("1d", "the last day"),
                             ("1w", "the last 7 days"),
                             ("longest", "the longest time there are prices for, up to 30 days"))},
    "longest_hours_log": "How many hours that longest time is, in log form; 0 when there is none",
    "category_score": "How much more often past pairs of its category paid than their price said, "
                      "less the same for all past pairs, each event counting once and drawn "
                      "toward 0 when there are few; 0 for a category with no record",
    "tag_score": "The same for its tags, averaged over the tags it has"}
# Which way two of them may move XGBoost's forecast with MODEL_SIZED_TO_EVENTS on as
# well: at the same price of contract A, with every other column here unchanged, a
# wider gap never raises it. They stand in for the limits in MODEL_SIZED_PARAMS,
# which name the pair database's columns
MODEL_RESHAPED_LIMITS: dict[str, int] = {"price_odds": 1, "gap_over_pace": -1}
# The reshaped columns a single-contract model reads, each with what it holds (as
# MODEL_RESHAPED_COLUMNS does for a pair model). "own_" means the one contract
# forecast. Every name is written out, so no loop variable joins those above
MODEL_CONTRACT_RESHAPED_COLUMNS: dict[str, str] = {
    "own_price_odds": "The contract's mid price in log-odds; a missing YES bid counts as 1 cent",
    "own_no_bid": "1 when nobody bids for the contract, else 0",
    "own_width": "The contract's YES ask less its YES bid; with no bid, the whole ask",
    "own_hours_left_log": "Hours to the contract's deadline, in log form",
    "own_quote_age_log": "How many hours old the contract's quotes are, in log form",
    "own_volume_1h_log": "Contracts traded in the last hour, in log form",
    "own_volume_1d_log": "Contracts traded in the last day, in log form",
    "own_volume_1w_log": "Contracts traded in the last 7 days, in log form",
    "own_volume_1m_log": "Contracts traded in the last 30 days, in log form",
    "own_open_interest_log": "Contracts held open, in log form",
    "own_price_move_1h": "How far the contract's price moved, in log-odds, over the last hour",
    "own_price_move_1d": "How far the contract's price moved, in log-odds, over the last day",
    "own_price_move_1w": "How far the contract's price moved, in log-odds, over the last 7 days",
    "own_price_move_longest": "How far the contract's price moved, in log-odds, over the longest "
                              "time there are prices for, up to 30 days",
    "own_longest_hours_log": "How many hours that longest time is, in log form; 0 when there is "
                             "none",
    "own_category_score": "How much more often past contracts of its category settled YES than "
                          "their price said, less the same for all past contracts, each event "
                          "counting once and drawn toward 0 when there are few; 0 for a category "
                          "with no record",
    "own_tag_score": "The same for its tags, averaged over the tags it has"}
# Whether a training run adds one more forecast, "Equal average": the plain
# average of the four pair kinds' chances. With True it is in the results, the
# replays and the list of models that can be chosen, saved as one file that
# holds the four models. It needs all four: when one is not trained, neither is
# it. The four models themselves stay as they were. False, as shipped, changes
# nothing
MODEL_EQUAL_AVERAGE = False
# The changes to training that can be switched on, by the name a training run
# and the Models page know them by, each with what it does in plain words
MODEL_CHANGES: dict[str, str] = {
    "price_start": "Each forecast starts from Kalshi's own price for the pair, or for the one "
                   "contract, and moves toward the model's own chance only as far as events it "
                   "had not learned from support.",
    "all_events": "Each model is calibrated on every event it learned from, not only the newest: "
                  "the events are dealt into five parts, and each part is forecast by a model "
                  "that learned from the other four.",
    "sized_to_events": "Each model has simpler settings, chosen for how many events there are "
                       "and not how many hours, and each pair counts about once however many "
                       "hours it was open.",
    "equal_average": "The Equal average is one more forecast: the plain average of the four "
                     "pair models' chances, each counting the same.",
    "reshaped_inputs": "Each model reads its inputs in a form that is easier to learn from: a "
                       "missing bid counts as $0 for a pair model (for a single-contract model "
                       "as 1 cent in the contract's price and as $0 in its width), huge counts "
                       "are drawn in, columns that say the same thing are merged, and a pair's "
                       "or a contract's categories are one number and its tags another."}
# Every name ModelResults.changes may hold: MODEL_CHANGES' and, for a choice of
# MODEL_ROW_WEIGHTS other than "hour", that choice's own name. The backtester
# reads only these names: a rebuild refuses a saved run when any value the
# backtester reads has changed, and new wording must not do that
MODEL_TRAINING_CHANGE_NAMES: tuple[str, ...] = (
    "price_start", "all_events", "sized_to_events", "equal_average", "reshaped_inputs",
    *(name for name in MODEL_ROW_WEIGHT_CHOICES if name != "hour"))
# The same names, each with what it does in plain words, for the Models page
MODEL_TRAINING_CHANGES: dict[str, str] = {
    **MODEL_CHANGES,
    **{name: f"{note}." for name, note in MODEL_ROW_WEIGHT_NOTES.items() if name != "hour"}}


def model_training_changes(*, price_start: bool, calibration: str, sized_to_events: bool,
                           equal_average: bool, reshaped_inputs: bool, row_weights: str
                           ) -> tuple[str, ...]:
    """
    Name every change to training that is switched on, and any row weights but "hour".

    The one definition of these names: a training run records them with its
    results (model_lab), and the Models page compares that record with the
    settings as they are now (model_training_changes_now).

    Args:
        price_start (bool): MODEL_PRICE_START's value.
        calibration (str): MODEL_CALIBRATION's.
        sized_to_events (bool): MODEL_SIZED_TO_EVENTS'. While it is on it sets
            the row weights itself, so they are not named beside it.
        equal_average (bool): MODEL_EQUAL_AVERAGE's.
        reshaped_inputs (bool): MODEL_RESHAPED_INPUTS'.
        row_weights (str): MODEL_ROW_WEIGHTS'.

    Returns:
        tuple[str, ...]: Names from MODEL_TRAINING_CHANGE_NAMES, in its order;
            empty when every change is off and every hour counts the same.
    """
    on = {"price_start": price_start, "all_events": calibration == "all_events",
          "sized_to_events": sized_to_events, "equal_average": equal_average,
          "reshaped_inputs": reshaped_inputs,
          row_weights: row_weights != "hour" and not sized_to_events}
    return tuple(name for name in MODEL_TRAINING_CHANGE_NAMES if on.get(name))


def model_training_changes_now() -> tuple[str, ...]:
    """
    Name every change to training that would be on if training ran now.

    Returns:
        tuple[str, ...]: model_training_changes' names for the settings above.
    """
    return model_training_changes(
        price_start=MODEL_PRICE_START, calibration=MODEL_CALIBRATION,
        sized_to_events=MODEL_SIZED_TO_EVENTS, equal_average=MODEL_EQUAL_AVERAGE,
        reshaped_inputs=MODEL_RESHAPED_INPUTS, row_weights=MODEL_ROW_WEIGHTS)


# The folder, in PROJECT_ROOT, scripts/model_weight_test.py writes to: its copy
# of the pair database, its forecasts, its table of purchases, its report and
# its log. Gitignored, since it also holds a record of the user's own settings
MODEL_WEIGHT_TEST_DIRNAME = "model_weight_test"
MODEL_WEIGHT_TEST_DIR = PROJECT_ROOT / MODEL_WEIGHT_TEST_DIRNAME
# The same for scripts/model_accuracy_test.py, which tests whether changed
# models beat Kalshi's own price. Gitignored for the same reason
MODEL_ACCURACY_TEST_DIRNAME = "model_accuracy_test"
MODEL_ACCURACY_TEST_DIR = PROJECT_ROOT / MODEL_ACCURACY_TEST_DIRNAME
# The first tested month is the first whose model would learn from at least
# 300 pairs on at least 100 event groups (pairs that share an event resolve
# together, so the events are the real count of outcomes); every month after
# it is tested too. With fewer, nothing is tested and no model is trained
MODEL_MIN_TRAIN_PAIRS = 300
MODEL_MIN_TRAIN_EVENTS = 100
# The fewest settled contracts a single-contract model may learn from. They must
# lie on at least MODEL_MIN_TRAIN_EVENTS event groups, as the pairs must
MODEL_MIN_TRAIN_CONTRACTS = 300
# Two contracts of one question count as one event (model_lab._contract_groups)
# when they were planned to be open at the same time for more than this many
# hours: 24. One thing happening can then settle both. A question asked every week
# is usually a new event each week: one week's contract is open beside the next
# one for a few hours at most. But the rule counts to the end of the stated
# deadline, because the real close can give the result away. A market that closed
# as its last day began so counts as open for up to about 20 hours more, which can
# join two weeks. The training log gives the biggest event's share of the votes
# held back to pick settings on, which is high when many weeks were joined
MODEL_CONTRACT_GROUP_OVERLAP_HOURS = 24
# A one-hot column (one Kalshi category or tag on one contract) is an input
# of a month's model only when the pairs it learns from, or the single contracts,
# carry it on at least 5 event groups: a column found on one event alone would
# let the model learn that event's outcome
MODEL_MIN_ONEHOT_EVENTS = 5
# Calibration: a model's forecasts are mapped to how often pairs really paid,
# or single contracts settled YES, on events it did not learn from. With
# MODEL_PRICE_START on, its last step takes this mapping's place, fitted on the
# same events. MODEL_CALIBRATION picks them:
#   newest_events: each month's model learns from its older event groups and
#     is calibrated on its newest ones. The newest groups are kept back until
#     they hold at least 20% of the month's pairs (or single contracts) and at
#     least 30 groups; with too few groups the month's model learns from them
#     all and is not calibrated
#   all_events, the shipped choice: every one of them. The month's events are
#     dealt into MODEL_CALIBRATION_FOLDS (5) parts, each part is forecast by a
#     model that learned from the other four, and the month's model is
#     calibrated on all those forecasts and then learns from every event. It
#     trains six models in place of one. A month whose events cannot be dealt
#     out so does as newest_events
# Each choice gives every model its own key
MODEL_CALIBRATION = "all_events"
MODEL_CALIBRATION_CHOICES: tuple[str, ...] = ("newest_events", "all_events")
MODEL_CALIBRATION_FOLDS = 5
MODEL_CALIBRATION_SHARE = 0.20
MODEL_MIN_CALIBRATION_EVENTS = 30
# The least slope a calibration on every event may have. Above 0, so it keeps the
# order the model ranks pairs in. With MODEL_PRICE_START on, as shipped, the last
# step takes calibration's place and this number has no effect; while every event
# calibrates, a change to it still gives every model a new key
MODEL_LEAST_SLOPE = 0.1
# The seed every model and every random choice of training starts from (any
# fixed number: changing it gives every month's model a new key)
MODEL_SEED = 20_261_216
# Each kind's settings, handed as keywords to its scikit-learn or XGBoost
# estimator, or to model_wrappers.EventStopNetwork for the neural network (the
# seed is MODEL_SEED's). What MODEL_TUNING_GRIDS lists values for is picked for
# each model, on past events held back for that, and what is here stands when
# nothing could be picked. A single-contract kind uses its family's (model_family).
# A change to one gives every month's model of that kind, and of its
# single-contract kind, a new key, so each is trained and scored again:
#   logit: a logistic regression (C is the inverse of its penalty on large
#     weights; max_iter the most steps its solver takes), after empty values
#     are filled with each column's median, with a "was empty" column for
#     each column that has any, and every column is scaled
#   random_forest: 200 decision trees at most 10 splits deep, each leaf
#     holding at least 50 rows, on 4 threads, after the median fill
#   xgboost: 300 rounds of gradient-boosted trees at most 5 splits deep, each
#     round's step 0.05, each tree seeing 80% of the rows and 80% of the
#     columns, on 4 threads (it reads empty values itself)
#   neural_network: two hidden layers of 64 and 32 units with a penalty of
#     0.001 on large weights (alpha), stopping when its forecasts for whole
#     events kept back (held_share, 15% of them) stop improving, or after 20
#     passes through its rows (most_passes), after the same fill and scaling as
#     logit. It learns from 200 rows a step (batch_rows), looks at the events
#     kept back every 50 steps (look_every), and stops after 10 looks in a row
#     (patience) that did not lower their log loss by 0.0001 (least_gain)
MODEL_PARAMS: dict[str, dict] = {
    "logit": {"C": 1.0, "max_iter": 2_000},
    "random_forest": {"n_estimators": 200, "max_depth": 10, "min_samples_leaf": 50,
                      "n_jobs": 4},
    "xgboost": {"n_estimators": 300, "max_depth": 5, "learning_rate": 0.05, "subsample": 0.8,
                "colsample_bytree": 0.8, "tree_method": "hist", "n_jobs": 4},
    # The network that stops on whole events. The stop rule's numbers are
    # MODEL_SIZED_PARAMS' own, copied, never tuned; only "passes" is tuned
    "neural_network": {"hidden_layer_sizes": (64, 32), "alpha": 1e-3, "held_share": 0.15,
                       "batch_rows": 200, "look_every": 50, "patience": 10,
                       "least_gain": 0.0001, "most_passes": 20},
}
# Each kind's settings with MODEL_SIZED_TO_EVENTS on. Chosen once and not tuned:
# picking the best of several would use up the past months a test can still learn
# from. What is not named here is as in MODEL_PARAMS:
#   logit: a penalty 100 times as strong
#   random_forest: trees at most 5 splits deep, each leaf holding at least 5% of
#     the votes, so no leaf rests on a few pairs
#   xgboost: 100 rounds of trees at most 2 splits deep, a stronger pull towards
#     no opinion, and a limit on every price column: -1 for one whose rise means a
#     wider gap (the forecast may only fall as it rises), 1 for one whose fall
#     does. Kalshi's fee can move either way as a gap widens, so it has no limit
#   neural_network: only its penalty on large weights differs. In place of alpha
#     it is penalty / the number of events it learns from
MODEL_SIZED_PARAMS: dict[str, dict] = {
    "logit": MODEL_PARAMS["logit"] | {"C": 0.01},
    "random_forest": MODEL_PARAMS["random_forest"] | {
        "n_estimators": 200, "max_depth": 5, "min_weight_fraction_leaf": 0.05,
        "min_samples_leaf": 1},
    "xgboost": MODEL_PARAMS["xgboost"] | {
        "n_estimators": 100, "max_depth": 2, "learning_rate": 0.05, "reg_lambda": 10,
        "min_child_weight": 1, "subsample": 0.8, "colsample_bytree": 0.8,
        "monotone_constraints": {
            **dict.fromkeys(("ask_spread", "bid_spread", "mid_spread", "gate_mid_spread",
                             "b_yes_ask", "b_yes_bid", "a_no_ask"), -1),
            **dict.fromkeys(("a_yes_ask", "a_yes_bid", "b_no_ask", "cost", "break_even"), 1)}},
    "neural_network": {
        "hidden_layer_sizes": MODEL_PARAMS["neural_network"]["hidden_layer_sizes"],
        "penalty": 2_000, "held_share": 0.15, "batch_rows": 200, "look_every": 50,
        "patience": 10, "least_gain": 0.0001, "most_passes": 20},
}
# The share of a model's known pairs (or single contracts) whose events are held back,
# newest first, to pick its settings on, and the fewest event groups that part may hold
MODEL_VALIDATION_SHARE = 0.20
MODEL_MIN_VALIDATION_EVENTS = 30
# The parts the held-back events are dealt into, so each candidate's last step is fitted
# on held-back events other than the ones it is scored on
MODEL_TUNING_FOLDS = 5
# "best": the candidate with the lowest log loss on the held-back events; an exact tie
# goes to the one whose own forecasts stay closest to Kalshi's price there.
# "one_standard_error", the cautious choice: of the candidates that are not worse than
# the best by more than one standard error of their event-by-event difference, the one
# closest to the price. Each pick records what the other rule would have taken
MODEL_TUNING_RULE = "best"
MODEL_TUNING_RULES = ("best", "one_standard_error")
# The network's choice that keeps its own stop, on events it keeps back itself
MODEL_TUNING_EVENT_STOP = "event_stop"
# What is tried for each kind: setting -> values. A kind's candidates are every
# combination, the first setting changing slowest. The order decides only between
# candidates that tie on the score and on how close they stay to the price.
# min_child_weight is in XGBoost's own unit, the summed hessian of a branch's rows: at
# these prices 1,500 is roughly 6,000 to 17,000 hours, so in a month of fewer than about
# 30,000 rows a candidate with 1,500 splits nothing and gives the price plus one number.
# An empty dict tunes nothing
MODEL_TUNING_GRIDS: dict[str, dict[str, tuple]] = {
    "logit": {"C": (0.00001, 0.0001, 0.001, 1.0)},
    "random_forest": {},
    "xgboost": {"n_estimators": (5, 25, 100, 300), "max_depth": (1, 2, 5),
                "min_child_weight": (1_500, 1)},
    "neural_network": {"passes": (1, 3, 10, MODEL_TUNING_EVENT_STOP)},
}
# Each kind's training version: how many times the code that trains it has
# changed what it learns. A trained model is used again for as long as its rows,
# settings and libraries are the same, and nothing in those says that the code
# changed, so raise a kind's number by 1 with any change to the training code
# that could give that kind another model or other scores. Its models and its
# single-contract kind's are then trained again and no others. Code that only runs
# with a switch of MODEL_CHANGES on has a version word of its own in model_lab.py,
# to change instead. The price start and the reshaped inputs have two: one for the
# pair models and one for the single-contract models. The code that picks settings
# has a word too (_TUNING_VERSION). A change to model_wrappers.EventStopNetwork
# raises the neural network's number here as well as _SIZED_VERSION.
# tests/test_training_versions.py fails when the training code changes and what it
# asks for was not raised. 1 is where every kind starts and is left out of a model's
# key (model_lab._model_key). Each kind is spelled out: a loop over MODEL_KINDS here
# would make every saved backtest look like another version's
# (backtest._config_closure counts a loop's variable as a setting)
MODEL_TRAINING_VERSIONS: dict[str, int] = {
    "logit": 1, "random_forest": 1, "xgboost": 1, "neural_network": 2}
# The most test hours of one tested month the forecast scores count:
# 1,000,000. Every test hour's forecast is kept; when a month has more test
# hours than this, the scores read only those whose row_draw is below
# min(1, this / the month's test hours), the same rule as the training rows.
# A change that leaves other hours in the scores needs a full backtest
# (new_models.check_shared_settings)
MODEL_TEST_SAMPLE_ROWS = 1_000_000
# The most hours of single contracts one tested month's scores of the
# single-contract models count: 100,000. A contract's hour is among them when its
# stored draw is below min(1, this / the month's hours of tested contracts).
# Fewer than for pairs, because such scores are only as sure as there are events,
# a few hundred, however many hours are read. A change to it needs a full backtest
# (new_models.check_shared_settings)
MODEL_TEST_SAMPLE_CONTRACT_ROWS = 100_000
# How many slices calibration cuts a kind's test hours into, lowest forecast
# first, each about the same size: 10 (tenths). Each slice holds its mean
# forecast and the share of its hours whose pair paid, the slices the Models
# page's calibration chart draws (model_page.py reads this figure for its
# words too). The backtester binds it by value
# (its shape check counts each kind's tenths), so a test patches
# backtester's binding, and a change to it changes the backtest's code
# fingerprint
MODEL_CALIBRATION_BINS = 10
# How many equal bands of mid spread, from $0 to $1, the Models page's "By mid
# spread" table scores the models in: 10, so each band is 10 cents (10%) wide.
# model_spread_band puts a pair in its band. Reporting only: per-category k has
# wider bands of its own (CATEGORY_K_BAND_COUNT). The backtester binds it by
# value, so a test patches backtester's binding too
MODEL_SPREAD_BAND_COUNT = 10
# How many of a final model's heaviest input columns the results list: 20.
# The Models page lists that many and words its heading from this figure
# (model_page.py reads it). The backtester binds it by value (its shape check
# counts each kind's columns), so a test patches backtester's binding, and a
# change to it changes the backtest's code fingerprint
MODEL_IMPORTANCE_TOP = 20
# The neural network has no weights per column to read, so its importance is
# measured by shuffling one column at a time and seeing how much its log loss
# worsens (scikit-learn's permutation importance), on at most this many of the
# rows kept back to calibrate it, each column shuffled this many times. With no
# row kept back (every event calibrates it, as shipped, or it is not
# calibrated), those are rows it was trained on
MODEL_PERMUTATION_ROWS = 10_000
MODEL_PERMUTATION_REPEATS = 5
# What each input column does to a final model's forecast (input_effects.py),
# for the Models page. The average effect of moving a column is taken over this
# many of the model's training rows: 20,000, which puts an effect within about a
# tenth of a point of the one over every row
MODEL_EFFECT_ROWS = 20_000
# The page's SHAP chart draws one dot for each of this many of those rows, in
# each of a model's heaviest columns: 400, enough to show a column's spread
MODEL_SHAP_ROWS = 400
# How many random orders each of those rows' columns are changed in, each walked
# both ways, to share out its forecast: 32. More make a dot steadier and take
# longer in proportion
MODEL_SHAP_WALKS = 32
# The chart's other type of SHAP value, the conditional one, changes a column
# together with the columns that usually move with it. It fills the columns not
# shown yet from the hours of other events most like the one explained, looked
# for among this many of the average effects' rows: 5,000, since searching twice
# as many ranks the columns the same and takes longer
MODEL_CONDITIONAL_HOURS = 5_000
# How many of those look-alike hours the forecast is averaged over at each step:
# 10. Fewer make a dot jumpier, and more take in hours that are less alike
MODEL_CONDITIONAL_ALIKE = 10
# How many random orders the columns are shown in, each walked both ways: 16,
# half of MODEL_SHAP_WALKS, since each step asks for ten forecasts in place of one
MODEL_CONDITIONAL_WALKS = 16
# How many of the explained hours share those random orders; each group of this
# many draws orders of its own: 50. With one set of orders for every hour, the
# luck of those few orders would move a column's whole row of dots together,
# and the ranking of the columns with it
MODEL_CONDITIONAL_GROUP = 50
# Added to each column's link with itself when working out what the columns shown
# say about the rest (1 is a column's whole link with itself). 0.01 is enough to
# keep the sums solvable when two columns say the same thing, and changes little
MODEL_CONDITIONAL_RIDGE = 0.01
# Each forecast score's range: the middle 90% of the score over 200
# resamples, each drawing whole event groups (pairs on one event resolve
# together, so a group is one draw). For speed a resample reads each group's
# forecasts in 100 equal bins of chance, so a range's accuracy ratio is that
# of the binned forecasts; the score itself is always worked out exactly
MODEL_RANGE_LEVEL = 0.90
MODEL_BOOTSTRAP_RESAMPLES = 200
MODEL_METRIC_BINS = 100
# The libraries a trained model depends on, by the name Python imports each
# under: a model file records each one's installed version (with Python's own),
# and a live run may use a model only while every version is the same
# (installed_model_libraries reads them)
MODEL_LIBRARIES: tuple[str, ...] = ("numpy", "scipy", "sklearn", "joblib", "xgboost")
# What installed_model_libraries gives for a library that is not installed
MODEL_LIBRARY_MISSING = "not installed"

# The Models page's file name, for the project's root beside the backtest and
# Data pages. model_page.build_model_page writes the page to whatever path its
# caller gives it, and backtest.py, the one caller, reads this name to make
# that path (every full backtest and every --dashboard-only rebuild writes the
# page there, unless --no-model-page, and so does every --new-models-only that
# finds a changed model). The dashboard's Models tab reads it on
# each request to serve the page. model_page.py and the backtester never read
# it, so it is not one of the model constants the backtester binds by
# value (listed above), and changing it leaves the backtest's code fingerprint
# alone.
MODEL_PAGE_FILENAME = "model_dashboard.html"

# The name of the <meta> tag at the top of the Models page that holds the
# saved live settings its backtest read, each in live_setting_text's words.
# model_page.py writes the tag; live_dashboard.py reads it back each time the
# Models tab is chosen and compares it with the settings saved now, so the tab
# can say when the page is out of date. Reporting only: no trade reads it.
MODEL_PAGE_SETTINGS_META = "kalshi-settings-used"

# The most bytes of the Models page read to find that tag. The tag is near the
# start of the page, before its styles and charts, and takes a few thousand
# bytes, more only with very long lists of excluded categories and tags.
MODEL_PAGE_SETTINGS_MAX_BYTES = 262_144

# Seconds the live dashboard waits on a silent connection before dropping it.
# A file being sent (the backtest page can be hundreds of MB) is sent with no
# limit, so a slow reader is never cut off part way.
LIVE_DASHBOARD_SOCKET_TIMEOUT_SECONDS = 30

# The header the Portfolio tab's own script adds when it asks for the account
# (GET /api/live, value "1"). A request without it is refused, so another web
# page cannot make this server read the account.
LIVE_DASHBOARD_REQUEST_HEADER = "X-Live-Dashboard"

# Every Kalshi request the live dashboard's own client sends: (connect, read)
# timeouts in seconds, so one stalled request cannot hold a page load forever.
LIVE_KALSHI_TIMEOUT_SECONDS = (10, 60)

# One read of the account at a time: a request that arrives while a read is
# going waits at most this many seconds for that read's result (503 after).
LIVE_DASHBOARD_BUILD_WAIT_SECONDS = 300

# How often, in seconds, the live dashboard downloads the 8-week T-bill
# yields again (new auctions are weekly).
LIVE_RISK_FREE_REFRESH_SECONDS = 24 * 60 * 60

# A read of the account that starts before the first T-bill download has
# finished waits at most this many seconds for it (then its ratios subtract
# 0%, and the page says so). The download can take minutes when the
# Treasury's server does not answer, so the wait is short.
LIVE_RISK_FREE_FIRST_WAIT_SECONDS = 10

# How many connections each of the live dashboard's two servers lets wait to
# be accepted: a page load and the backtest page's chunk files can arrive
# together, and macOS refuses a connection past the queue outright.
LIVE_DASHBOARD_LISTEN_BACKLOG = 64

# When the live dashboard finds its port taken (a program already answers a
# connection to it, or the port cannot be bound), it asks the server there
# what it is (GET /health): the wait in seconds for the connection and the
# answer, and the most it reads.
LIVE_DASHBOARD_HEALTH_TIMEOUT_SECONDS = 5
LIVE_DASHBOARD_HEALTH_MAX_BYTES = 65_536

# A file the live dashboard sends is copied in blocks of this many bytes.
LIVE_DASHBOARD_FILE_BLOCK_BYTES = 1_048_576

# How long, in seconds, the live dashboard's Backtest, Data, Pairs or Models
# tab may stay hidden before its frame is emptied, so the browser frees the page it held
# (read only by live_dashboard.py, which writes it into the tab page's
# script). Going back to the tab loads the page again, at the run's own
# scenario; going back sooner finds it as it was left.
LIVE_DASHBOARD_FRAME_UNLOAD_SECONDS = 300

# The chart library the Portfolio tab loads: the same Plotly build the backtest
# page loads, and its integrity hash (the sha384 of that file, so the browser
# runs it only when it is exactly that file). The Data page (eda.py), the Pairs
# page (pair_page.py) and the Models page (model_page.py) load the same copy.
LIVE_DASHBOARD_PLOTLY_URL = "https://cdn.plot.ly/plotly-2.30.0.min.js"
LIVE_DASHBOARD_PLOTLY_SRI = "sha384-H7GB7Kme/VbPI/0S4LNq7OixFNVRgRGE8kyqTntBuiXle1KBm8KWLQh/Ah6bXCYW"

# The Portfolio tab gives at most this many categories a color of their own; the
# rest are drawn together in gray as "More categories" (or, when only one is
# left past them, by its own name in that gray). The same number holds for tags
# when the account is shown by tag, and the rest are then "More tags".
LIVE_DASHBOARD_MAX_CATEGORY_BANDS = 6

# How many equal steps the Portfolio tab splits the price paid for a contract into
# ($0 to $1): 10 makes each step 10 cents. live_dashboard._PRICE_RAMP holds one
# color per step, so change the two together.
LIVE_PRICE_BANDS = 10

# Which side each leg of a time-series pair buys, as (side bought on market_a,
# side bought on market_b): YES on the earlier contract (market_a), NO on the
# later (market_b). scanner.leg_sides() is the ONLY reader — never hardcode a
# side elsewhere. The trader always SUBMITS the NO leg first, whichever market
# it sits on: market_b for a time-series pair (see trader._ordered_legs).
TIME_SERIES_LEG_SIDES = ("yes", "no")

# The smallest portfolio value (cash plus open positions), in cents, a
# production run needs. Below $50 the run stops before scanning
# (EXIT_SKIPPED_LOW_BALANCE). Cash alone below $50 only draws a WARNING, and
# the run goes on spending only the cash it has.
MIN_BALANCE_CENTS             = 5000

# What one contract pays if it wins, in dollars (a losing one pays nothing).
# So an open position can be worth at most this much per contract held, and
# a production run refuses Kalshi's value of the open positions when it is
# above this times the contracts the account holds (main._checked_positions_value).
CONTRACT_PAYOUT_DOLLARS       = 1.0

# Warn (never cap/drop) when a backtester pair-extraction group still has more
# than this many members after the eligibility prefilter and (for time-series
# groups) the close-time windowing. Purely observability — lets us confirm
# the O(n^2)-avoidance measures in backtester._extract_pairs are actually
# keeping group sizes tractable at current Kalshi market volumes.
LARGE_GROUP_WARN_THRESHOLD    = 1000

# Whether a live run (production or dev) leaves out, as it reads the market
# list, the markets it could never buy this run: a YES ask that is not a price
# from 1 to 99 cents, or (with the saved "Skip if closing within" setting on)
# a close sooner than that many days away (scanner.never_paired). A run used to
# keep every open market for the whole run, and its memory grows with the
# number of markets Kalshi lists: on 2026-12-01 a dry run read 154,940 open
# markets, of which 23,980 had no usable YES ask and 43,699 closed within 7
# days, with a peak of 602,914,816 bytes (about 575 MiB). Markets the run holds,
# and with rebalancing on the markets it has traded, are always kept, and the
# run keeps everything when its positions list was cut short or its fills could
# not be read (main._markets_always_kept), or when its model compares pairs with
# contracts at later deadlines (main._needs_every_market). Leaving these markets
# out changes no pair, price, size or order. False keeps every market.
LEAVE_OUT_UNBUYABLE_MARKETS   = True

# The description /exchange/status gives the exchange shard that holds only
# combo markets (other shards read, for example, "Default" or "Crypto &
# Commodities"). Combo markets (Kalshi's multivariate, "MVE", markets) are
# parlays that bundle several other markets into one contract paying $1 only
# if every pick hits. Neither the live bot nor the backtest reads them: their
# listing is most of a run's time and none forms a pair
# (docs/claude/overview.md has the measurements). The live fetch reads only
# Kalshi's ordinary events listing, which leaves them out, and every market
# request of the backtest asks for them to be left out (mve_filter="exclude").
# So a trading-active shard with this description that produced no markets is
# not a coverage gap (scanner.unread_combo_shards). Compared ignoring
# case and surrounding spaces. If Kalshi renames it, that shard is reported
# as an empty shard again, as every other one is.
COMBO_SHARD_DESCRIPTION       = "Combos"

# Series-prefix FAMILY that scanner.event_series() collapses onto one series
# (DR-55). Kalshi lists its multi-leg COMBO (parlay) markets under SEVERAL
# series prefixes, not one. A combo ticket's wording names its legs but never
# its date, so one wording recurs across fixture instances and two tickets with
# identical leg wording are two DIFFERENT tickets — exactly the shape the
# DR-02/DR-54 one-series rule exists to refuse. event_series() used to return
# the LITERAL prefix, which DID refuse two combos listed under ONE KXMVE*
# prefix; what it could not see was a pair spanning TWO of them, which read as
# two different series and so was priced as a same-title pair, on a 95% chance
# of the two settling alike (and, identically worded, as a time-series pair).
#
# Census of backtest_cache/event_titles.json (3,996,906 keys, 2,444 distinct
# prefixes), measured 2026-09-16. That file, which the bot no longer writes or
# reads, was mostly "" entries for combo tickers nobody looked up, and
# event_titles_v2.json holds none of those, so the command below reproduces the
# census only on a copy of the old file. Reproduce with:
#   python3 -c "import json,collections;c=collections.Counter(k.split('-')[0] for k in json.load(open('backtest_cache/event_titles.json')));print([(k,v) for k,v in c.most_common() if k.startswith('KXMVE')])"
#   KXMVECROSSCATEGORY            2,960,840
#   KXMVESPORTSMULTIGAMEEXTENDED    906,157
#   KXMVECROSSCATEGORY0              94,230
#   KXMVENBASINGLEGAME                   61
# No KXMV* prefix exists in that file that is not also KXMVE*.
#
# The cross-prefix exposure is measured, not assumed. In
# backtest_cache/live_days/2026-09-14.json.gz (9,009,087 records, 8,939,229 of
# them KXMVE*), 10,643 distinct (event_title, title, subtitle) wordings appear
# under TWO literal KXMVE prefixes — every one of them KXMVECROSSCATEGORY x
# KXMVECROSSCATEGORY0. Those wordings form 26,072 cross-prefix market pairs, of
# which 17,829 co-resolved and 8,243 settled DIFFERENTLY: a 68.4%
# co-resolution rate against the 95% chance a same-title pair was priced on as
# settling alike.
#
# A FAMILY PREFIX rather than an enumerated allowlist, deliberately. Enumerating
# the combo series would BE an allowlist, and the codebase's own prior belief
# ("every combo sits under KXMVECROSSCATEGORY") was already such an allowlist
# with one of the four entries — so an allowlist is exactly the artefact that
# was measurably wrong here, and it rots every time Kalshi adds a combo series
# (KXMVENBASINGLEGAME, 61 keys, does not appear in the 2026-09-14 day slice at
# all — a family that is barely listed today and could be listed in bulk
# tomorrow).
# Over-collapsing is the SAFE direction because _same_series() only ever
# REFUSES a pair: the worst case is a missed trade between two genuinely
# independent KXMVE* series, or — where the refused pair was a group's best
# candidate — a different, still-eligible runner-up promoted in its place,
# never a trade priced on a premise that does not hold. The family literal is
# deliberately narrow: prefix containment among ordinary series is common
# (the same census holds KXART, KXARTISTSTREAMS and KXARTISTVS, which are
# unrelated series), so this must not later be widened to KXMV or to a generic
# containment rule.
MVE_SERIES_FAMILY_PREFIX      = "KXMVE"

# Kalshi taker fee rate. The exact per-leg fee is:
#   ceil(TAKER_FEE_RATE × n_contracts × price × (1 − price) × 100) / 100
# The quadratic P*(1-P) factor means fees are highest near 50¢ and lowest near 1¢/99¢.
# A series may list a fee multiplier (Kalshi's /series listing, fee_multiplier):
# each leg's rate is then TAKER_FEE_RATE × that market's multiplier, but only
# for a multiplier in CONFIRMED_FEE_MULTIPLIERS (confirmed_fee_multiplier() below).
TAKER_FEE_RATE                = 0.07

# The series fee multipliers that are charged as listed. Any other multiplier
# a series lists is charged as 1.0, the full fee, so a listed multiplier never
# lowers a fee until fills Kalshi really charged show it does. Only 1.0 ships:
# the account has no taker fill in a series listing 0.5, and of its 12 taker
# fills in series listing 0, 8 were charged $0 and 4 between $0.00002 and
# $0.008, where the full fee would have been $0.03 to $0.42 — close to free,
# but not $0 to the cent. Adding 0.5 or 0 here is a decision of its own,
# made only on fills (or a probe) that match it to the cent.
CONFIRMED_FEE_MULTIPLIERS: frozenset[float] = frozenset({1.0})

# Largest loss per contract, in cents below the NO leg's entry price, that
# every trade is SIZED for, should its YES leg not fill after its NO leg did.
# The bot then unwinds the NO leg: it buys the YES side back on the later
# market (holding NO is the same as being short YES). That unwind bids at the
# top of the market's price grid (V2_ROLLBACK_BID_PRICE_DOLLARS below), so it
# buys from every seller whatever the price; this cap is what keeps that
# price normal. Its floor is the entry price, rounded up to a whole cent,
# less this, kept within 1..99 cents, and 1 - floor/100 dollars is the
# highest YES price within the cap (scanner.rollback_floor_cents and
# scanner.unwind_loss_cap_price, the one definition).
#
# It bounds the size of every trade, live and in the backtest, where an
# order book was read (DR-80; a pair priced with no book, such as the
# backtest's no-book path, carries no later-market asks and skips this):
# the sizer buys no more contract pairs than the later market's YES asks at or
# under that cap could absorb, at the NO price the trade pays at that size
# (scanner.unwind_reach, read by strategy's sizer), and the last price
# check before the orders (scanner.validate_pair_price) drops a trade whose
# fresh book no longer could. So on a book that holds still between the two
# legs, the unwind closes the whole NO leg within this cap; on a book that
# moved, it closes what it can at a worse price: at worst, per contract, the
# NO price less one tick of the market's grid (1 cent on a whole-cent
# market), plus fees.
#
# The allowance must cover the whole bid-ask spread, because the NO leg was
# bought at the ask and is closed at the bid: the spread alone is lost even
# if prices do not move. 12 cents lets a normal book's sellers close a
# trade's whole count.
ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT = 12

# How far above the scanned price, in ticks of the market's own price grid,
# each buy leg may fill. The V2 order's limit price is its price protection:
# scanned price rounded up onto the grid plus this many ticks (see
# scanner.v2_limit_price, which gets the tick size from
# scanner.tick_size_for_price). One tick lets a book that moved up by one
# tick since the pre-execution check still fill.
BUY_SLIPPAGE_TICKS            = 1

# How many ticks of its grid the second order of a held pair's sale may fill
# below its walked bid (the lowest bid reached selling its count down the book,
# best bid first; trader._sale_limit). That order sells as many contracts as
# the first sold; one tick lets it fill after a one-tick move, keeping the pair
# balanced (where the grid turns coarser just past the bid, rounding takes the
# tick back).
SALE_HEDGE_SLIPPAGE_TICKS     = 1

# Seconds a live run waits before reading its positions listing again when the
# first read after its sales differs from what they recorded
# (main._positions_after_sales); Kalshi's positions ledger can trail a fill by
# about a second. When a sale's count was read from the account and came up
# short, the listing is read on V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS' longer
# pauses instead.
SALE_READ_BACK_RECHECK_SECONDS = 1.0

# Fallback tick size, in dollars, for a market whose tick structure is unknown
# or uniform-cent ("linear_cent", or no price_ranges bands at all). Kalshi's
# tick grids are nested ($0.01 ⊂ $0.001 ⊂ $0.0001), so the coarsest grid is
# always a safe, always-valid fallback. Stored as a dollar STRING and parsed
# with Decimal at the point of use — same rule as the balance parsing in
# auth.py: float literals reintroduce exactly the binary representation noise
# the API's dollar-string fields exist to avoid.
DEFAULT_TICK_SIZE_DOLLARS     = "0.01"

# The extreme tradeable price levels on Kalshi's FINEST grid ($0.0001 ticks,
# the center_deci_edge_centi_cent edge bands). Used by
# scanner._bids_to_ask_levels (and, for the minimum, scanner.held_pairs — see
# below). _bids_to_ask_levels decides with them which ORDER-BOOK LEVELS are
# real quotes: a level's complement outside this range is a settled or
# nonsensical price, not depth.
#
# Deliberately NOT the same bound as scanner's market-eligibility check
# (_MIN_ACTIVE_PRICE/_MAX_ACTIVE_PRICE, still 0.01/0.99), and the two must not
# be unified. Eligibility asks "is this MARKET worth trading at all", where a
# sub-cent YES ask means a near-settled market and admitting it would make a
# 0.9999 quote into a $0.0001 hedge leg. This bound asks "is this LEVEL a real
# quote on a market we already accepted" — and on the deci-cent and
# centi-cent regimes, whose entire point is sub-cent ticks, the old 0.01/0.99
# level bound silently discarded genuine depth (TS-14).
#
# MIN_ACTIVE_PRICE_DOLLARS is also read by scanner.held_pairs: a held contract
# costs at least this much, so a held market whose reported exposure is below
# MIN_ACTIVE_PRICE_DOLLARS x its count has no cost an add-on can be sized on.
MIN_ACTIVE_PRICE_DOLLARS      = 0.0001
MAX_ACTIVE_PRICE_DOLLARS      = 0.9999

# Tolerance for comparing two contract prices for equality-or-better.
#
# Every price in the pipeline is a float parsed from a cent-quantized dollar
# string, so exact arithmetic on them does not hold: 0.35 - 0.20 evaluates to
# 0.14999999999999997, so a bare `< 0.15` would refuse a pair exactly on the
# 15-cent floor (TS-09).
#
# 1e-6 is two orders of magnitude below the FINEST tick any regime uses
# ($0.0001), so it can only absorb representation noise — never a real price
# difference, which is at least one tick. DO NOT TUNE UPWARD: this is an
# ABSOLUTE tolerance, so its weight relative to the quantity being compared
# grows as that quantity shrinks, and a larger value would start admitting
# genuinely sub-threshold pairs at the bottom of the book.
PRICE_EPSILON                 = 1e-6

# The order path the bot sends orders through. "v2" is the only allowed value:
# POST V2_ORDER_PATH below, the only endpoint Kalshi accepts orders on. Its
# orders carry dollar-string limit prices, fixed-point counts, a bid/ask side
# on the YES book and each market's own exchange_index.
#
# main.py and the human-run order-path probe check it at startup, before
# logging is configured or any request is made, and exit 2 on any other
# value (order_api_version_error). If the V2 path misbehaves, stop trading
# and undo by hand in the Kalshi UI what the trader's CRITICAL names (flatten
# a market the account did not hold before the run; bring one it did hold,
# such as a pair it added to, back to what it held); there is no other path.
ORDER_API_VERSION             = "v2"

# Full API path of the V2 create-order endpoint, including the /trade-api/v2
# prefix. A constant (not an inline literal) because the path is signed as part
# of every request — _http.signed_request_json signs timestamp + method + path,
# so the string used to build the URL and the string that is signed must be one
# and the same value.
V2_ORDER_PATH                 = "/trade-api/v2/portfolio/events/orders"

# Self-trade prevention for every V2 order. The V2 create-order endpoint
# REQUIRES this field ("taker_at_cross" | "maker") and rejects a body without
# it. "taker_at_cross" cancels OUR incoming order if it would trade against
# another order on this account; "maker" would cancel the account's resting
# order instead. The bot never leaves an order resting, so the only order it
# could meet is one placed outside the bot (by hand, or by another client on
# this account), and taker_at_cross leaves that order alone. What the endpoint
# reports for the bot's cancelled order has not been observed; the trader
# handles each shape through its existing paths. Nothing filled is an ordinary
# non-fill (on a buy leg, when its reply does not contradict itself;
# trader._v2_fill_status). On a buy leg, part filled or an error response goes to the
# position-delta check (a part fill the account shows ends as manual_review).
# On the unwind, a part fill its 2xx reply counts in whole contracts gets one
# follow-up unwind for the rest, and an error response is rollback_failed.
# On a sale, a part fill is ordinary and an error response goes to the position-delta check.
V2_SELF_TRADE_PREVENTION_TYPE = "taker_at_cross"

# What the V2 create-order endpoint sends when a fill_or_kill order cannot fill
# in full: an HTTP 409 error whose JSON body reads
# {"error": {"code": V2_FOK_KILL_ERROR_CODE, "message": ...}}. The exchange
# rejects such an order before it matches, so nothing filled and nothing rests
# — it is the endpoint's kill. trader._submit_order_v2 reads exactly this
# status AND this code, on a fill_or_kill body only, as a kill ("canceled").
# Every other error response still raises — on a buy leg into the caller's
# position check, on the unwind into rollback_failed — because an error the
# bot cannot name is no proof that nothing filled.
V2_FOK_KILL_HTTP_STATUS       = 409
V2_FOK_KILL_ERROR_CODE        = "fill_or_kill_insufficient_resting_volume"

# Most characters of a value from Kalshi's order reply (a count field or a
# status, as repr() shows it) that the trader repeats in a reason or a log line
# when it does not trust the reply (trader._shown_reply_value); a longer one is
# cut and marked "…(truncated)". The value is whatever Kalshi sent, so without
# a cap one odd reply could make a log line many KB long. 60 characters show
# any plausible count or status whole.
ORDER_REPLY_REPR_MAX_CHARS = 60

# The price, as a dollar string, of the V2 reduce-only bid that unwinds a
# filled NO leg (market_b of a time-series pair, the later contract — see
# trader._ordered_legs) when the YES leg did not fill. A held NO position is a
# short YES, so closing it is a YES BUY (bid).
#
# It is the finest grid's top level ($0.0001 ticks), rounded down onto the
# grid of the market being unwound (scanner.v2_top_of_grid_price): 0.99 on a
# linear-cent market, 0.999 on deci-cent, 0.9999 on a centi-cent edge band. A
# flat 0.99 would miss asks resting between 0.99 and 1 on the finer grids,
# and "1" is a settlement value, not a tradeable level. V2 has no market
# order type, so this is how the unwind buys back at any price: the bid is a
# ceiling, not the price paid, since the exchange fills it against the
# cheapest asks first, each at its resting order's own price. The worst case
# per contract is the NO price less one tick of the market's grid (1 cent on
# a whole-cent market), plus fees; sizing
# (ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT, DR-80) keeps a normal book within
# 12 cents. The human-run order-path check and trader._sale_limit read the
# same level.
V2_ROLLBACK_BID_PRICE_DOLLARS = "0.9999"

# How long the bot waits, in seconds, after an unwind that left part of a
# failed trade's NO leg open, before it sends the one follow-up unwind for
# the rest (trader._rollback_no_leg). An unwind that finds too few sellers
# may have met a book whose sellers pulled their quotes for a moment, as
# market makers can when a fill moves the market; a second gives them time
# to quote again. It is short because the position stays unhedged
# meanwhile, and a book that is still empty after it is left to a person
# (the alert names what is still open).
UNWIND_REMAINDER_PAUSE_SECONDS = 1

# Pauses before each re-read, in seconds, when the V2 NO-leg mapping check
# (trader._confirm_v2_no_mapping) finds the account position UNMOVED, or not a
# finite number, right after a filled NO leg. The positions ledger lags a fill
# (a lag of about 1 s was seen live on 2026-09-28), so an unmoved reading is
# most often lag. The check re-reads after each pause in turn (up to 7 s in
# all) and judges the mapping disproven when the last re-read is a count that
# is still unmoved, which stops the rest of the run. A reading that is not a
# finite number (the listing sent something like "nan") is re-read the same
# way, and a last re-read that is not a finite number leaves the change
# unknown. A wrong side mapping moves the position the WRONG way
# rather than not at all, and while pairs run one at a time (see
# V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS below) no other pair sends anything
# during the wait, so waiting longer on a zero risks no extra wrong-side
# position then. The cost is that a filled NO leg checked while the mapping
# is still unverified can wait up to 7 s unhedged — usually only the first of
# a process, and only when the ledger lags or the listing sends a reading that
# is not a finite number.
# _execute_one's checks of a NO or YES buy leg whose order reply was unclear
# wait on the same pauses, through the same loop and stopping rule
# (trader._reread_position, trader._position_unsettled): while the leg's
# position reads unchanged or not as a finite number they read it again after
# each pause, stop at the first reading that moved (or a read that failed),
# and judge the last reading, or the latest re-read that was a finite number
# when the last one failed or was not, and only if that re-read is
# unchanged (trader._unclear_leg_reading). The NO leg's re-reads are
# single-shot, so after its first (retried) read a NO leg that may be filled
# waits 7 s of pauses plus three re-reads, each bounded by the client's time
# limits (KALSHI_REQUEST_TIMEOUT_SECONDS): a re-read whose reply stalls can
# take about 2 minutes (a 60-second wait, then its one re-send waited for up
# to 60 s more), so three such re-reads come to about 6 minutes with the NO
# leg possibly unhedged. The YES leg's re-reads are retried, because a failed
# one could leave the NO leg open until a person acts, or make the bot sell
# it while it hedges a YES leg that did fill. Each can spend about 62 s in
# pauses when the positions listing answers only on its last try, or about 13
# minutes when its replies stall, so with the first read (retried too) the NO
# leg's unwind can wait about 4 minutes, or about 52 when replies stall. The
# human-run order-path probe re-reads its positions on these
# pauses too, so its verdicts rest on the readings the live bot would wait
# for.
# Live selling re-reads on the same pauses while a sale whose reply gave no count
# shows less than its whole order sold (trader._sell_leg, main._positions_after_sales).
V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS = (1.0, 2.0, 4.0)

# While the V2 NO-leg mapping is neither confirmed nor disproven in a process,
# trader.execute_trades runs pairs one at a time, so a wrong mapping costs one
# wrong-side position rather than one per pair already in flight. A pair can
# finish without a verdict (its NO leg killed or ambiguous, a starting
# position unread so nothing was sent, or the check unable to read the
# account, or never reading it as a finite number), and when position reads
# keep failing every pair would do so
# behind about a minute of retried reads (its NO leg's starting read), so the
# phase is bounded in TIME: once it has lasted this many seconds, the pair still
# running is no longer waited for and the rest start together, each still
# checking its own fill (operator decision, 2026-09-28). A time bound rather
# than a count of pairs without a verdict, because killed NO legs cost one
# round trip each and should not use up the protection: three kills in a row
# under a 3-pair count let a wrong mapping open a wrong-side position on
# every pair started together after them. The clock starts with the run, so
# slow position reads spend it before any NO leg is checked: at 60 s, reads
# that each succeed only after ~35 s (a 429 storm that clears) used the whole
# budget during the first pair's two baseline reads, and a wrong mapping then
# opened 7 wrong-side positions instead of 1 (review measurement,
# 2026-09-28). Three hundred seconds covers a first pair behind such reads
# (~105 s to a verdict) plus two or three killed legs at that speed, and
# dozens of killed legs at normal speed (operator decision, 2026-09-28). When
# every position read fails at once, each pair is refused after its NO leg's
# starting read, about 1 min, so about 5 run alone before the rest start,
# TRADER_MAX_WORKERS (8) at a time: 7 pairs take about 6 min instead of ~2,
# and 30 pairs about 9 min, inside the scheduler's four-hour
# SCHEDULER_JOB_TIMEOUT_SECONDS even after the longest market fetch (about
# 2 hours 30 minutes). When every reply stalls instead, each retried read
# takes about 13 minutes (KALSHI_REQUEST_TIMEOUT_SECONDS), so the first pair
# alone outlasts this budget. A stalled order POST raises at the client's
# time limit (KALSHI_REQUEST_TIMEOUT_SECONDS), and holds the other pairs
# back for at most that or this budget, whichever is shorter.
V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS = 300.0

# How often, in seconds, trader.execute_trades looks at whether the pair
# running alone has settled the V2 NO-leg mapping. The next pair starts as
# soon as it has, without waiting for the rest of that pair (its YES leg, or
# an unwind with its position reads). Short enough to add no noticeable delay,
# long enough that the waiting thread costs nothing.
V2_MAPPING_VERDICT_POLL_SECONDS = 0.05

# The DEFAULT exchange shard. Kalshi splits the exchange into parallel shards,
# numbered by `exchange_index` on markets and in the balance breakdown.
# Orders do not use this constant: every V2 order carries its own market's
# exchange_index. It is:
#   1. the shard assumed when a market payload omits `exchange_index`, so a
#      missing field never drops a market;
#   2. the shard a balance reply with a single total (the sandbox shape) is
#      credited to (auth.py);
#   3. the shard the human-run order-path probe's one-cent collateral-transfer
#      check moves money out of and back into.
DEFAULT_EXCHANGE_INDEX       = 0

# The JSON re-typings of an /exchange/status boolean that scanner._status_flag()
# is allowed to RECOGNISE, matched case-insensitively after .strip(). Kalshi has
# already retyped or dropped required fields on markets, positions, orders,
# events and balance; the retyping that silently INVERTS a halt flag is the
# string "false", because Python's bool("false") is True — a halted shard would
# read as open and keep being scanned and traded. The NULL tokens are the
# stringified spellings of a JSON null, which are truthy strings for the same
# reason and carry no more information than an absent key, so they resolve to
# "unknown" exactly as an absent key does. The empty string is deliberately in
# NONE of these sets: bool("") is already False, and re-reading it as unknown
# would UN-DROP a halted shard.
EXCHANGE_FLAG_FALSE_TOKENS   = frozenset({"false", "f", "no", "n", "off", "0"})
EXCHANGE_FLAG_TRUE_TOKENS    = frozenset({"true", "t", "yes", "y", "on", "1"})
EXCHANGE_FLAG_NULL_TOKENS    = frozenset({"null", "none", "nil", "undefined"})

# Maximum characters of a drifted flag value's repr() in the drift WARNING
# scanner.fetch_shard_statuses() emits. The raw value is whatever the API sent,
# so an unbounded repr of (say) a 300-element array is a multi-KB log line
# repeated every run — the same per-line bloat TS-02 removed from the candlestick
# and event-title paths. 80 characters is enough to identify any plausible
# re-typing of a boolean.
EXCHANGE_FLAG_DRIFT_REPR_MAX_CHARS = 80

# ── Cross-shard collateral transfers ──────────────────────────────────────────

# Full API path of the intra-exchange (shard-to-shard) collateral transfer
# endpoint, used by trader.ensure_shard_collateral() to move cash onto whichever
# shard a selected trade's legs actually settle against. The pinned SDK has no
# generated method for this route, so it is reached through
# _http.signed_request_json(), which signs the path VERBATIM — hence the full
# string including the /trade-api/v2 prefix, not a suffix appended to PROD_URL.
# WARNING: the request body's `amount` field is denominated in CENTICENTS
# (1/100 of a cent), the codebase's THIRD money unit after integer cents and
# fixed-point dollar strings. Convert with trader._cents_to_centicents(), never
# by inlining a factor at the call site.
TRANSFER_PATH = "/trade-api/v2/portfolio/intra_exchange_instance_transfer"

# Seconds to keep waiting for accepted transfers to actually SETTLE. The
# transfer endpoint is ASYNCHRONOUS: a 2xx means "accepted", not "the funds have
# landed", so an order submitted immediately after could still be rejected for
# insufficient collateral on its shard. ensure_shard_collateral() therefore
# re-reads the per-shard balance until every under-funded shard is covered, and
# this bounds that wait. 30s is long enough for an in-flight transfer to land,
# short enough that a stuck transfer doesn't hold the run open while its scanned
# prices go stale; on timeout the affected trades are dropped rather than
# submitted against money that may not be there.
TRANSFER_SETTLE_TIMEOUT_SECONDS = 30

# Seconds between per-shard balance re-reads while waiting for transfers to
# settle. Each poll costs one GET /portfolio/balance, so 2s gives ~15 reads
# inside TRANSFER_SETTLE_TIMEOUT_SECONDS — responsive enough to proceed promptly
# once the funds land, infrequent enough not to spend rate-limit tokens on a hot
# loop while money is in flight.
TRANSFER_POLL_INTERVAL_SECONDS = 2

# ── Scheduler and the backtest's entry checkpoint ─────────────────────────────

# Weekday names, index 0 = Monday, spelled as the `schedule` library's methods.
_WEEKDAY_NAMES = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


@dataclass(frozen=True)
class ScheduledRun:
    """
    A weekly moment: a weekday, a wall-clock time and a time zone.

    Wall-clock means what a clock in that zone reads, so the UTC moment moves
    with daylight-saving time. config.SCHEDULED_RUN is the backtest's: it
    opens simulated trades only at its UTC moments (its ENTRY CHECKPOINTS).
    DailyRuns.on() builds one for each live run the scheduler fires on a
    date. A spring clock change SKIPS the wall times in its jump and
    an autumn one REPEATS them (clock_change()). The zone is looked up only
    in zone(), so importing config needs no tz database. Frozen, so it can
    key backtester._checkpoint_floor's cache.

    Attributes:
        weekday (int): datetime.weekday() of the run, 0 = Monday.
        hour (int): Wall-clock hour, 0-23.
        minute (int): Wall-clock minute, 0-59.
        timezone (str): IANA zone name, e.g. "America/Los_Angeles".
    """
    weekday: int
    hour: int
    minute: int
    timezone: str

    def __post_init__(self) -> None:
        """
        Check each field's type and range, so a bad schedule fails where it is built.

        Raises:
            ValueError: weekday, hour or minute is not an int in range (a bool
                is refused), or timezone is not a non-empty str.
        """
        for name, value, top in (("weekday", self.weekday, 6), ("hour", self.hour, 23),
                                 ("minute", self.minute, 59)):
            if type(value) is not int or not 0 <= value <= top:
                raise ValueError(f"ScheduledRun.{name} must be an int in [0, {top}], got {value!r}")
        if type(self.timezone) is not str or not self.timezone:
            raise ValueError(f"ScheduledRun.timezone must be an IANA zone name, got {self.timezone!r}")

    def zone(self) -> ZoneInfo:
        """
        Look up the IANA time zone named by `timezone`.

        Returns:
            ZoneInfo: The zone.

        Raises:
            zoneinfo.ZoneInfoNotFoundError, ValueError, OSError: The name is
                unknown, malformed (a path) or not a zone file ("America").
        """
        return ZoneInfo(self.timezone)

    def weekday_name(self) -> str:
        """
        Name the run weekday as the `schedule` library spells it (schedule.every().monday).

        Returns:
            str: Lower-case weekday, e.g. "monday".
        """
        return _WEEKDAY_NAMES[self.weekday]

    def at_time(self) -> str:
        """
        Format the run time as "HH:MM", the form `schedule`'s Job.at() takes.

        Returns:
            str: e.g. "09:00".
        """
        return f"{self.hour:02d}:{self.minute:02d}"

    def label(self) -> str:
        """
        Describe the schedule for log lines and the backtest dashboard's header.

        Returns:
            str: e.g. "Monday 09:00 America/Los_Angeles".
        """
        return f"{self.weekday_name().capitalize()} {self.at_time()} {self.timezone}"

    def cache_slug(self) -> str:
        """
        Name the schedule in a file-name-safe form, for the backtest's cache tag.

        Returns:
            str: e.g. "mon0900-America-Los_Angeles".
        """
        return (f"{self.weekday_name()[:3]}{self.hour:02d}{self.minute:02d}"
                f"-{self.timezone.replace('/', '-')}")

    def wall_time(self, d: date) -> datetime:
        """
        Build the run's wall-clock time on date `d` as a datetime carrying the zone.

        When a clock change skips or repeats that time, Python's default applies
        (fold=0: the UTC offset before the change).

        Args:
            d (date): A date in the zone; any weekday.

        Returns:
            datetime: tz-aware, tzinfo = zone().

        Raises:
            zoneinfo.ZoneInfoNotFoundError, ValueError, OSError: As zone().
        """
        return datetime(d.year, d.month, d.day, self.hour, self.minute, tzinfo=self.zone())

    def instant(self, d: date) -> datetime:
        """
        Convert the run's wall-clock time on date `d` to the UTC moment it happens.

        The one definition of when the run happens (date_problems() repeats it inline).

        Args:
            d (date): A date in the zone; any weekday.

        Returns:
            datetime: tz-aware, in UTC.

        Raises:
            zoneinfo.ZoneInfoNotFoundError, ValueError, OSError: As zone().
            OverflowError: The UTC moment is outside datetime's range.
        """
        return self.wall_time(d).astimezone(UTC)

    def clock_change(self, d: date) -> str | None:
        """
        Say whether a clock change skips or repeats the run's wall time on date `d`.

        It compares the UTC offsets before (fold=0) and after (fold=1) a
        change: larger after means skipped, smaller means repeated.

        Args:
            d (date): A date in the zone; any weekday.

        Returns:
            str | None: "skipped", "repeated", or None when it occurs once.

        Raises:
            zoneinfo.ZoneInfoNotFoundError, ValueError, OSError: As zone().
        """
        wall = self.wall_time(d)
        before, after = wall.utcoffset(), wall.replace(fold=1).utcoffset()
        if before == after:
            return None
        return "skipped" if before < after else "repeated"

    def date_problems(self, first: date, last: date) -> list[str]:
        """
        List the run dates in [first, last] whose run is not one UTC moment on that same date.

        The backtest works in UTC dates, so backtester._prepare_candidates()
        refuses the schedule, before fetching, if this list is not empty. Only
        run weekdays are checked; a bad one is listed once, with its first
        problem: out of datetime's range, skipped or repeated by a clock
        change, or on another UTC date. Never raises OverflowError: an
        out-of-range date is listed, and the walk never steps past date.max.

        Args:
            first (date): First date, inclusive.
            last (date): Last date, inclusive.

        Returns:
            list[str]: "YYYY-MM-DD: <problem>" entries in date order.

        Raises:
            zoneinfo.ZoneInfoNotFoundError, ValueError, OSError: As zone().
        """
        zone = self.zone()
        problems: list[str] = []
        ahead = (self.weekday - first.weekday()) % 7
        if (date.max - first).days < ahead:
            return problems
        d = first + timedelta(days=ahead)
        where = f"{self.at_time()} {self.timezone}"
        while d <= last:
            wall = datetime(d.year, d.month, d.day, self.hour, self.minute, tzinfo=zone)
            try:
                utc = wall.astimezone(UTC)
            except OverflowError:
                problems.append(f"{d.isoformat()}: {where} falls outside datetime's range in UTC")
            else:
                change = self.clock_change(d)
                if change is not None:
                    problems.append(f"{d.isoformat()}: {where} is {change} by a clock change")
                elif utc.date() != d:
                    problems.append(
                        f"{d.isoformat()}: {where} is {utc:%Y-%m-%d %H:%M} UTC, "
                        f"on another date in UTC"
                    )
            if (date.max - d).days < 7:
                break
            d += timedelta(days=7)
        return problems


# The backtest's weekly entry checkpoint: Monday 09:00 Los Angeles time (16:00
# UTC under daylight time, 17:00 under standard time). The backtest opens
# simulated trades only at these moments, so a change here moves every
# backtest entry and renames its cached market list. Its zone is also the
# bot's own clock (trade_day, which the live wait rules count days on), the
# zone of the live runs (SCHEDULER_RUN_TIMES) and the zone of every time in
# the trade log (reporter writes them in it and live_portfolio reads them back
# in it, whatever zone this computer is set to). The live scheduler does not run
# at this moment: it runs every day at SCHEDULER_RUN_TIMES. backtester.py,
# seller.py and reporter.py bind this at import: tests patch
# backtester.SCHEDULED_RUN / seller.SCHEDULED_RUN / reporter.SCHEDULED_RUN,
# never config.* (live_portfolio reads config.SCHEDULED_RUN when it runs).
SCHEDULED_RUN = ScheduledRun(weekday=0, hour=9, minute=0, timezone="America/Los_Angeles")


@dataclass(frozen=True)
class DailyRuns:
    """
    When the scheduler starts a live run: every day, at each of a few wall-clock times in one zone.

    scheduler.py fires a run at each time on the host's clock, and checks at
    startup that the host keeps this zone. on(d) gives each run on a date as
    a ScheduledRun, so a run's UTC moment and any clock change on its date
    come from ScheduledRun.instant() and clock_change(), the one definition
    of each. The zone is looked up only in zone().

    Attributes:
        times (tuple[tuple[int, int], ...]): (hour, minute) pairs on a
            24-hour clock, earliest first and none twice, e.g.
            ((7, 0), (21, 0)).
        timezone (str): IANA zone name, e.g. "America/Los_Angeles".
    """
    times: tuple[tuple[int, int], ...]
    timezone: str

    def __post_init__(self) -> None:
        """
        Check the times and the zone name, so a bad schedule fails where it is built.

        Raises:
            ValueError: times is not a non-empty tuple of (hour, minute) int
                pairs in range (a bool is refused), earliest first with none
                twice, or timezone is not a non-empty str.
        """
        if type(self.times) is not tuple or not self.times:
            raise ValueError(
                f"DailyRuns.times must be a non-empty tuple of (hour, minute) pairs, "
                f"got {self.times!r}")
        for pair in self.times:
            if (type(pair) is not tuple or len(pair) != 2
                    or type(pair[0]) is not int or not 0 <= pair[0] <= 23
                    or type(pair[1]) is not int or not 0 <= pair[1] <= 59):
                raise ValueError(
                    f"DailyRuns.times must hold (hour, minute) pairs, hour an int in "
                    f"[0, 23] and minute an int in [0, 59], got {pair!r}")
        if list(self.times) != sorted(set(self.times)):
            raise ValueError(
                f"DailyRuns.times must be earliest first with no time twice, got {self.times!r}")
        if type(self.timezone) is not str or not self.timezone:
            raise ValueError(f"DailyRuns.timezone must be an IANA zone name, got {self.timezone!r}")

    def zone(self) -> ZoneInfo:
        """
        Look up the IANA time zone named by `timezone`.

        Returns:
            ZoneInfo: The zone.

        Raises:
            zoneinfo.ZoneInfoNotFoundError, ValueError, OSError: The name is
                unknown, malformed (a path) or not a zone file ("America").
        """
        return ZoneInfo(self.timezone)

    def at_times(self) -> tuple[str, ...]:
        """
        Format each run time as "HH:MM", the form `schedule`'s Job.at() takes.

        Returns:
            tuple[str, ...]: e.g. ("07:00", "21:00").
        """
        return tuple(f"{hour:02d}:{minute:02d}" for hour, minute in self.times)

    def times_label(self) -> str:
        """
        Name the run times in words, for log lines.

        Returns:
            str: e.g. "07:00 and 21:00", or "07:00" for a single time.
        """
        names = self.at_times()
        return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"

    def label(self) -> str:
        """
        Describe the schedule with its zone, for log lines.

        Returns:
            str: e.g. "every day at 07:00 and 21:00 America/Los_Angeles".
        """
        return f"every day at {self.times_label()} {self.timezone}"

    def on(self, d: date) -> tuple[ScheduledRun, ...]:
        """
        List the runs on date `d`, earliest first, each as a ScheduledRun.

        Args:
            d (date): A date in the zone.

        Returns:
            tuple[ScheduledRun, ...]: One per time, on d's weekday.
        """
        return tuple(ScheduledRun(weekday=d.weekday(), hour=hour, minute=minute,
                                  timezone=self.timezone)
                     for hour, minute in self.times)


# When the scheduler starts a live run: every hour on the hour, 01:00 through
# 23:00 Pacific time (SCHEDULED_RUN's zone, the bot's own clock), on the host's
# clock (scheduler.py). 00:00 is left out because Kalshi's nightly maintenance
# window sits around 00:30 Pacific, when every shard reports trading inactive
# and a run scans nothing. That is 23 runs a day, and the longest gap between
# two runs is 2 hours (23:00 to 01:00).
#
# Pacific clocks change at 02:00. On the spring day the clock jumps from 01:59
# to 03:00, so the 02:00 job comes due at 03:00 together with the 03:00 job:
# the first of them runs the bot for the 03:00 slot and the other is skipped,
# so that day has one run at 03:00 and no 02:00 run. The scheduler's startup
# clock check logs this as a CRITICAL line on every start, because it looks
# two years ahead and always finds a spring change; the line is expected and
# nothing else is wrong. On the autumn day 01:00 happens twice and the daemon
# runs once, at the first.
#
# A run slot that scans nothing is not retried (SCHEDULER_BLIND_MAX_RETRIES is
# 0): the next hourly run is the retry. The backtest does not follow these
# times: it enters trades once a week, at SCHEDULED_RUN. scheduler.py binds
# this at import: tests patch scheduler.SCHEDULER_RUN_TIMES, never config.*.
SCHEDULER_RUN_TIMES = DailyRuns(
    times=tuple((hour, 0) for hour in range(1, 24)), timezone=SCHEDULED_RUN.timezone)

# Maximum seconds a run the scheduler starts may take before it is killed (4
# hours), so a hung run (for example one whose reply keeps trickling in) cannot
# block the scheduler daemon forever. The count is of the computer's awake time
# (the scheduler reads time.monotonic, which stops while the Mac sleeps), so on
# the wall clock a run can last longer. The kill is a hard stop wherever the
# run has got to, even in the middle of sending orders, where it can leave a
# bought leg without its partner, so the limit must cover a slow but healthy
# run: a run reads its markets in about a minute, and trading 30 pairs takes
# about 15 minutes more when every position read fails
# (V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS). It also covers a market listing that
# reaches its page limit (SCANNER_MAX_PAGES), over two hours of reading. The
# scheduler and the dashboard's pages also call a run that has held the live-run
# lock for longer than this possibly hung.
SCHEDULER_JOB_TIMEOUT_SECONDS = 4 * 60 * 60

# The scheduler's record of its latest claimed run slot (scheduler.py), under
# PROJECT_ROOT: the slot, when its run started and finished, its exit code and
# the blind-run retries spent on it.
SCHEDULER_STATE_FILENAME = "scheduler_state.json"

# The folder under PROJECT_ROOT where the scheduler keeps one small record per
# run it starts (when it started, how it ended) beside that run's result file
# (main.py --result-file). The dashboard's Scheduler tab lists them. Operator
# state (it holds trades and balances), so gitignored.
SCHEDULED_RUNS_DIRNAME = "scheduled_runs"

# A run that exits EXIT_NO_TRADEABLE_SHARDS (exchange-wide halt) is retried
# after this many seconds, at most SCHEDULER_BLIND_MAX_RETRIES times per
# slot (TS-01). The cap is 0 while runs are hourly (SCHEDULER_RUN_TIMES): the
# next hourly run is the retry, and a retry chain would put a second run in the
# same hour as the next slot. With runs further apart, a cap of N retries at
# SCHEDULER_BLIND_RETRY_SECONDS spacing must end before the next run, so
# SCHEDULER_BLIND_RETRY_SECONDS * SCHEDULER_BLIND_MAX_RETRIES stays under the
# shortest gap between runs. scheduler_state.json records the attempts.
SCHEDULER_BLIND_RETRY_SECONDS = 3600
SCHEDULER_BLIND_MAX_RETRIES   = 0

# ── Process exit-code contract ────────────────────────────────────────────────
# main.py's process exit code is the only signal the scheduler (a separate
# subprocess, per scheduler.run_job) has for what happened in a run beyond a
# generic pass/fail — a prod run skipped for insufficient balance used to exit
# 0 just like a clean run, so the scheduler logged "Job completed successfully."
# and the WARNING explaining why nothing happened was buried in a log the
# scheduler never reads (BS-14). These codes are shared between main.py
# (which returns/exits them) and scheduler.py (which maps them to distinct log
# levels/messages) — they live in config.py so both modules import the same
# values instead of duplicating magic numbers. An unhandled exception in
# main.py is NOT covered here: it still propagates and the interpreter exits
# 1, same as always.
EXIT_OK                       = 0
# The portfolio value (cash plus open positions) was under MIN_BALANCE_CENTS,
# so the run stopped before scanning.
EXIT_SKIPPED_LOW_BALANCE      = 10
# A person must check the account: a trade came back rollback_failed or
# manual_review, a sale was left unbalanced or of unknown outcome, or a
# collateral transfer between exchange shards was accepted with no transfer ID
# or not seen to arrive in time (trader.ensure_shard_collateral), so money may
# be on its way between shards.
EXIT_TRADES_NEED_ATTENTION    = 20
# NOTHING was scanned this run. Two causes, both reported with this code
# because the scheduler's decision is the same for either: every advertised
# shard reported trading_active=false (an exchange-wide halt or maintenance
# window — observed live 2026-09-03 00:29 PDT), so ingest dropped every market
# (TS-01); or ingest produced zero markets for a reason /exchange/status could
# not name — scanner.fetch_shard_statuses is fail-soft and returns None on ANY
# internal failure, which makes the all-halted test unevaluable exactly when
# something has gone wrong (VI-02). Distinct from EXIT_OK's "scanned
# everything, found no edge": the scheduler never counts the slot as
# satisfied, and with SCHEDULER_BLIND_MAX_RETRIES at 0 it logs an ERROR and
# leaves the retry to the next hourly run (SCHEDULER_RUN_TIMES).
EXIT_NO_TRADEABLE_SHARDS      = 30
# No pair bought: the run could not tell which ladders the account already
# holds, because a held market's ladder could not be identified, a market was
# held after the sales that was not held when the run started, or the list of
# the account's positions was cut short or showed fewer contracts than Kalshi's
# value of the open positions needs (it may then leave out a held market). It
# did scan the markets, so the scheduler logs an ERROR but counts the slot as
# done (a retry would most likely meet the same problem).
EXIT_TIME_SERIES_SKIPPED      = 40
# Another live trading run on this machine, or the V2 probe (the order check
# the user runs by hand), held the run lock (run_lock.py), so this one stopped
# before building a client or making any request. Only those two take the
# lock. The scheduler counts the slot as done and does not retry it (logging
# an ERROR instead of a WARNING when the holder has run for over
# SCHEDULER_JOB_TIMEOUT_SECONDS, or its start is not recorded, and may be
# hung).
EXIT_RUN_IN_PROGRESS          = 50

# ── Live run memory ───────────────────────────────────────────────────────────

# The peak memory, in MiB, at or above which a live run's last memory line
# ("Peak RSS at the end of the run", memory_use.log_peak_rss) is a WARNING
# instead of INFO; None never warns. Memory above the bot's ~90 MiB base grows
# with the number of open markets a run keeps, and a machine that runs out
# stops the run, possibly between a pair's two legs. 1024 MiB is half of a
# 2 GB host, leaving room for the operating system and for memory the host
# counts that the resident set size leaves out. The warning only reports: it
# never changes what a run trades or its exit code.
LIVE_PEAK_RSS_WARN_MIB: float | None = 1024

# ── Live run lock ─────────────────────────────────────────────────────────────

# The file a production run that sends orders, and the V2 probe, keep locked
# while they run (run_lock.py). It lives in the user's home, not the
# checkout, so every checkout and worktree trading this account shares it. Read at call time, so
# tests point it elsewhere (tests/conftest.py).
LIVE_RUN_LOCK_FILE = pathlib.Path.home() / ".kalshi_betting" / "live_run.lock"

# The file the scheduler daemon keeps locked while it is alive (run_lock.py),
# so only one scheduler runs on this machine and the dashboard can tell
# whether one is. Beside the live-run lock, for the same reason: every
# checkout trades the same account. Read at call time, so tests redirect it.
SCHEDULER_LOCK_FILE = pathlib.Path.home() / ".kalshi_betting" / "scheduler.lock"

# How long a run keeps trying a taken lock before it stops with
# EXIT_RUN_IN_PROGRESS, and how often it tries. This is long enough to ride out
# a momentary check of the lock (run_lock.held — the defaults server's check
# before it offers a real-money run), and far shorter than any run.
LIVE_RUN_LOCK_WAIT_SECONDS = 2.0
LIVE_RUN_LOCK_POLL_SECONDS = 0.1

# ── Keeping the Mac from idling to sleep ──────────────────────────────────────

# The command a real-money production run starts once it holds the live-run
# lock (main.py adds "-w" and the run's own process id). macOS's caffeinate
# with -i asks macOS to stop the Mac idling to sleep, and caffeinate exits
# once that process does, however it exits, a kill included (man
# caffeinate, -w): sleep between a pair's NO and YES orders would leave the
# NO leg unhedged until the Mac woke. The request
# (kIOPMAssertPreventUserIdleSystemSleep in Apple's IOKit header IOPMLib.h)
# does not stop a sleep for a lid close, the Apple menu, low battery or any
# other reason macOS sleeps, and does nothing during a dark wake (a wake
# macOS makes while asleep, screen off, for background work): a run that
# starts or goes on during one can still be paused mid-way when macOS sends
# the Mac back to sleep, and the next wake resumes it. Where the command is
# missing (not macOS), the run logs one WARNING and goes on.
KEEP_AWAKE_COMMAND = ("/usr/bin/caffeinate", "-i")

# The command a backtest, a --dashboard-only rebuild or an hourly data pull
# starts before it fetches anything (keep_awake.py adds "-w" and the run's own
# process id, so it ends with the run). It asks for more than a live run does, because a
# backtest lasts hours, not minutes: -i holds off idle sleep, -m keeps the
# disk from idling to sleep and -s holds off sleep of any other kind macOS
# lets a program refuse, while the Mac is plugged in. A closed lid still puts
# the Mac to sleep.
BACKTEST_KEEP_AWAKE_COMMAND = ("/usr/bin/caffeinate", "-ims")

# The free disk space, in GB (billions of bytes), below which a backtest or a
# rebuild logs a WARNING as it starts. A results page with every menu took
# 22 GB in December 2026, and the old page stays until the new one is ready,
# so both are on the disk at once.
BACKTEST_MIN_FREE_DISK_GB = 50

# ── Hourly data pull ──────────────────────────────────────────────────────────

# Whether the scheduler starts a data pull (data_pull.py) after each successful
# live run. A pull saves the markets settled since the last one, so a later
# backtest has less to download; it places no trades. The scheduler reads this
# when it starts, so a change counts from its next start, and each pull reads
# it too and does nothing when it is off. `python3 -m kalshi_betting.data_pull
# --ignore-setting` runs one pull by hand whatever this says. Change it only
# while no backtest is running or waiting to be continued: building its results
# page checks that no file of this package changed, this one included, and
# otherwise goes on more slowly, or starts over.
HOURLY_DATA_PULL_ENABLED = False

# The longest one pull may run, in seconds. One that is not done by then stops;
# the files it finished stay, and the next pull carries on from them.
DATA_PULL_TIME_LIMIT_SECONDS = 10 * 60

# How far back each pull, and a backtest's top-up, reaches, in seconds: both
# download today's settled markets again from one hour before the time the
# saved file runs to (historical.py's open-day file). Kalshi can list a market
# some minutes after the time it settled at. One listed later than this is
# missing from today's file; the download of the finished day brings it in.
DATA_PULL_OVERLAP_SECONDS = 60 * 60

# How much further back than that the request itself starts, in seconds. What
# settled before the overlap is dropped again, so this only has to be more than
# Kalshi's own rounding of settlement times.
DATA_PULL_SEARCH_MARGIN_SECONDS = 5 * 60

# How long after a UTC day ends before a pull saves it for good, in seconds.
# Meant to be long enough for Kalshi to list every market that settled in it: a
# saved day is never downloaded again, so a market listed later than this is
# missing from every later backtest.
DATA_PULL_DAY_SETTLE_SECONDS = 6 * 60 * 60

# The smallest share of an earlier download's markets that a pull's new
# download of the same day may hold. A settled market stays settled, so one
# that holds clearly fewer is a bad reply from Kalshi, not news: the pull does
# not save it and fails, and the next one asks again. Not 1, because Kalshi can
# void a few settled markets.
DATA_PULL_MIN_KEPT_SHARE = 0.9

# How many finished days one pull looks back over for a day not saved yet. A
# longer gap is left to the next backtest, which downloads what it needs.
DATA_PULL_MAX_CATCH_UP_DAYS = 3

# Seconds between a pull's requests to Kalshi: at most five a second.
DATA_PULL_REQUEST_PAUSE_SECONDS = 0.2

# How long a pull waits to connect to Kalshi, and then for each piece of a
# reply, in seconds. Short, because a pull checks for a live run only between
# requests.
DATA_PULL_REQUEST_TIMEOUT_SECONDS = (5, 10)

# How much a pull lowers its own priority (0 changes nothing, 20 is the most),
# so the computer runs a live run or anything else first.
DATA_PULL_NICENESS = 10

# How long the scheduler waits for an old pull it had to kill, in seconds,
# before it carries on.
DATA_PULL_KILL_WAIT_SECONDS = 5

# The file a pull keeps locked while it runs (run_lock.acquire_data_pull), so
# two never save the same files at once. In this checkout's cache folder, since
# every checkout has a cache of its own. Read when used, so tests move it.
DATA_PULL_LOCK_FILE = PROJECT_ROOT / "backtest_cache" / ".data_pull.lock"

# A pull's own log, and what the last one the scheduler started printed as it
# crashed (empty after a normal one). Read when used, so tests move them.
DATA_PULL_LOG_FILE = PROJECT_ROOT / "kalshi_data_pull.log"
DATA_PULL_ERRORS_FILE = PROJECT_ROOT / "kalshi_data_pull_errors.log"

# ── Live run result ───────────────────────────────────────────────────────────

# The "format" key of the JSON record `main.py --result-file` writes when a
# production run ends (reporter.write_run_report), so a reader can tell this
# layout from any later one.
LIVE_RUN_RESULT_FORMAT = "live-run-result-v1"

# The most WARNING lines a run result keeps (the rest are only counted), and
# the most characters it keeps of each one's first line, the last of them "…"
# when the line is cut (reporter.RunReportHandler). They keep the record small
# enough to show on one page when a run logs a burst of retry warnings. They
# never apply to an ERROR or CRITICAL line: those are few (at most a handful
# per pair) and are the lines a person has to act on — a failed rollback, a
# V2 mapping disproof naming every position to check — so each is kept whole.
RUN_REPORT_MAX_WARNINGS = 50
RUN_REPORT_LINE_MAX_CHARS = 500

# ── API pagination ────────────────────────────────────────────────────────────

# Number of items to request per page when paginating market/event endpoints.
# The API rejects limits above 200 with HTTP 400 (observed 2026-07; it used to
# accept 1000), so this must stay <= 200.
MARKET_PAGE_SIZE   = 200

# Number of positions to request per page when paginating the /portfolio/positions endpoint.
POSITION_PAGE_SIZE = 500

# Settlements per page from /portfolio/settlements (scanner.get_settlements);
# 200 is the endpoint's maximum.
SETTLEMENT_PAGE_SIZE = 200

# Fills per page from /portfolio/fills (scanner.get_fill_times); 200 is the
# most the pinned SDK lets one request ask for.
FILLS_PAGE_SIZE = 200

# Kalshi's archive of the account's older fills, which leave the list above after
# some weeks, and the most fills one page of it holds (scanner.add_archived_fills).
# The path is written in full because the full path is what is signed.
HISTORICAL_FILLS_PATH    = "/trade-api/v2/historical/fills"
ARCHIVED_FILLS_PAGE_SIZE = 1000

# Orders per page from /portfolio/orders (scanner.get_resting_orders, which
# counts the orders resting on the account before a run trims); 200 is the
# most the pinned SDK lets one request ask for.
ORDERS_PAGE_SIZE = 200

# The earliest year (UTC) scanner.get_fill_times accepts as a fill's real
# time. Kalshi lists no market older than mid-2021, so an earlier time (year
# 1, or 1970) is a server's stand-in for "no time"; taken as real it would
# make the fills list seem to reach decades back. Such a fill counts as one
# the reader cannot read.
FILLS_EARLIEST_YEAR = 2021

# The most pages one cursor-paged listing walk reads: scanner.py's loops (open
# events, positions, settlements, fills, resting orders), live_portfolio.py's
# account listings and market_details.py's walks (one market's trades, the open
# markets' close times). Each walk also remembers every cursor it has used,
# which catches a stuck or cycling cursor (A, B, A, B, ...); this cap bounds the
# walk regardless (TS-05), and a walk it stops says so in a WARNING or an error.
# Same bound-the-work-then-say-so idiom as EVENT_TITLE_FALLBACK_MAX_LOOKUPS.
#
# At about 2.25 to 2.6 pages a second, 20,000 pages take over two hours. A run
# the scheduler starts is killed after SCHEDULER_JOB_TIMEOUT_SECONDS (4 hours),
# even in the middle of sending orders, so that limit must stay well above the
# longest walk's time. A run started from the dashboard or by hand has no time
# limit.
SCANNER_MAX_PAGES  = 20000

# Number of worker threads used by historical.fetch_all_settled_markets to
# fetch archive day-slices and live settled-day windows in parallel. Currently
# 8. The settled-market history is tens of millions of records at 1000/page
# (the API's hard page-size cap), so a sequential walk takes hours; sharding
# the fetch across workers is what makes it tractable. Note the specific
# figure below is a historical datapoint from a DIFFERENT worker count, not a
# measurement of this constant's current value: at 12 workers, a 2026-07-13
# live run measured ~20 req/s with zero HTTP 429s. Each worker's calls still
# go through api_call_with_retry, so if Kalshi does start throttling, the
# normal exponential backoff applies per worker. Raise cautiously.
SETTLED_FETCH_MAX_WORKERS = 8

# How many compact market dicts one day-slice worker buffers in memory before
# streaming them out to its slice file (historical._DayStreamWriter). A UTC day
# of settled Kalshi markets reached ~4.4–4.8M records in 2026-08, and each
# worker used to hold an entire day in one Python list before serializing it:
# live telemetry from the 2026-08-31 sweep showed RSS sawtoothing 3.4 → 4.3 →
# 7.89 GB on a 16 GB host as workers filled their day buffers concurrently.
# Chunking bounds a worker's buffer at this many records regardless of how big
# the day is, so peak memory scales with (workers x chunk), not with day size.
# Flushes land on API-page boundaries, so the true bound is this plus one page
# (<= 1000 records). Bigger chunks amortize the per-write overhead slightly;
# smaller ones bound memory tighter. 50k records is roughly 50 API pages, i.e.
# a few tens of MB.
SETTLED_FETCH_CHUNK_RECORDS = 50_000

# How old a temporary file in backtest_cache/ must be before a backtest or a
# data pull deletes it (historical.remove_old_temporary_files), in seconds.
# Such a file is left when a run is killed while it saves; a file that is
# still being written changes all the time, so a day is far more than enough.
CACHE_TEMP_FILE_MAX_AGE_SECONDS = 24 * 60 * 60

# Number of worker threads used by the backtester's per-ticker candlestick
# fetch (backtester._fetch_candles_parallel). Currently 8. Each fetch is an
# independent read-only GET routed through api_call_with_retry, so a 429
# degrades to that worker's own exponential backoff rather than failing the
# run. Note the specific figure below is a historical datapoint from a
# DIFFERENT worker count, not a measurement of this constant's current value:
# at 12 workers, a 2026-08-03 live run measured ~20 req/s with zero HTTP 429s.
# Fetching sequentially was live-measured the same day at ~4.3 tickers/sec,
# i.e. ~34 hours for a 3-month window, which makes this loop the dominant cost
# of a backtest. Cache files are keyed per ticker, so two workers can never
# target the same path — _save_json_cache writes atomically (tmp+replace), but
# its tmp name is derived from the destination, so a shared cache path would
# still collide; never introduce a fetch whose cache path is shared across
# workers. Each worker keeps fetch_candlesticks' own rate_limit_sleep default
# (0.15s) between its pages.
CANDLESTICK_FETCH_MAX_WORKERS = 8

# The backtest dashboard simulates its Rebalance, "Skip if closing within" and
# Sell menus and the other weightings (equal risk and maximum Sharpe) in worker
# processes (parallel.py). Processes, not threads: the work is pure-Python
# simulation, which threads would run one at a time. Their default count
# (backtest.py --workers) is the smallest of three limits: the machine's cores
# less WORKER_SPARE_CORES (left for the main process, which works too, and an
# hourly live run); WORKER_MAX; and how many of WORKER_MEMORY_GB fit in the
# memory left after WORKER_SYSTEM_MEMORY_GB for the system and other apps and
# WORKER_MAIN_MEMORY_GB for the main process, which holds the whole run. Each
# worker holds one spread band's trades at a time. On 12 cores and 16 GB
# that is 8. A count of 1 runs everything in the main process (what the tests
# use).
WORKER_SPARE_CORES = 2
WORKER_MAX = 8
WORKER_MEMORY_GB = 1.0
WORKER_SYSTEM_MEMORY_GB = 4.0
WORKER_MAIN_MEMORY_GB = 3.5
# How far below normal priority a worker runs (os.nice), so that a live
# trading run started meanwhile gets the processor first
WORKER_NICE = 10
# How often a worker checks that the main process is still there, in seconds:
# one whose main process was killed ends itself
WORKER_PARENT_CHECK_SECONDS = 5.0
# The longest the main process waits for word from a worker before it looks at
# all of them again, in seconds
WORKER_POLL_SECONDS = 1.0
# After this many workers in a row have died with no task finished between
# them, no more are started: the main process does the rest itself
WORKER_MAX_DEATHS_IN_A_ROW = 3
# A task counts as hung, and its worker is stopped, once it has run this many
# times as long as the slowest task finished so far, and at least two hours
WORKER_HANG_FACTOR = 10
WORKER_HANG_MIN_SECONDS = 2 * 60 * 60
# How often the log names a task that is still running, in seconds
WORKER_STILL_RUNNING_SECONDS = 10 * 60

# GROUPABLE-market count above which backtester._prepare_candidates warns the
# operator about the RAM the grouping/pairing step holds, and the per-record
# estimate the warning multiplies by. Groupable = the eligible markets (those
# passing _can_ever_enter) whose time-series grouping key is shared with another
# eligible market: since SS-1 they are the only records _prepare_candidates
# builds a list of for grouping, because every other eligible record would
# form a single-member group, which the grouping drops.
# The warning used to count every ELIGIBLE record, which matched what was then
# held for grouping; since SS-1 the subset is what stays resident from the
# warning onward, so the eligible count would over-state it. A 7-day window
# (--start-date 2026-09-17) measured 7,260,952 eligible records of which
# 184,255 share a key — the gap between those two numbers is what counting
# eligible records over-stated on that run. Both were measured under the pre-P5
# prefilter (SETTLED_PREFILTER_CACHE_TAG "monday-eligibility-v1"), which also
# admitted markets opened after that window's only checkpoint, and the 184,255
# counted records sharing a same-title key as well as a time-series one; the
# current prefilter admits a subset and the grouping keys records on the
# time-series key alone, so both numbers are smaller now (not re-measured).
#
# fetch_all_settled_markets returns a historical.SettledCorpus that streams
# the assembled settled_markets_*.jsonl.gz cache on every walk, so a fetched
# or streamed-cache corpus is never resident (during its assembly only a
# sequential fallback's result is a list; day slices and the live frontier
# stream off disk, the frontier through an anonymous spool file).
#
# BS-15 hardened the settled-market FETCH to stream day slices to disk, but the
# phase right after it held the whole window as one list and built two group
# maps and two candidate-pair lists over it (the two TS-07 measurements below
# predate SS-1 and describe that shape). This comment is the ONLY place
# that records the two runs below: the warning itself prints only the running
# process's own numbers, so it can never quote a figure from some other run. Two runs on a 16 GB host, both over the
# same 1,089,165-record FIVE-DAY window — the cheapest run the tool supports —
# measured this phase from opposite sides, and neither figure explains the
# other (TS-07):
#   * 2026-09-12, cache MISS: fetch_all_settled_markets assembled the list from
#     the streamed day slices, and the recorded peak for that run is 6.05 GiB.
#     That run predates the "Peak RSS" lines, so its own log carries no RSS
#     line to confirm it — the figure was observed outside the log.
#   * 2026-09-13, cache HIT: fetch_all_settled_markets returned at its
#     use_cache early return ("Loaded 1089165 settled markets from cache") and
#     assembled nothing, yet the run logged "Peak RSS before grouping: 3816
#     MiB" and "Peak RSS after pair extraction: 3977 MiB". Grouping and pair
#     extraction added only 161 MiB to the high-water mark there; the rest was
#     the cache read itself, since historical._load_json_cache does
#     json.loads(path.read_text()) over a 1.43 GB assembled cache file.
#     (Assembled caches are now written as settled_markets_*.jsonl.gz and
#     streamed record by record, so no run reads one whole any more.)
# The warning is the operator's budget line on a smaller host; it never caps or
# drops anything.
#
# BACKTEST_RECORD_BYTES_ESTIMATE is the PARSED footprint of one cached market
# record — what the list of dicts itself costs in memory. It is NOT the
# record's size on disk, and it is NOT a peak-RSS predictor: peak additionally
# covers whatever transients are live at the same instant (on the cache-hit
# path, the whole decoded JSON string that json.loads is reading from; during
# pairing, the group maps and the pair lists). Two measurements taken on the
# real 2026-09-07 assembled cache bracket the value, which is why it stays a
# round estimate: decoding 195,038 sampled records under tracemalloc allocates
# ~3.0 KB per record (the sample averages 1,290 JSON bytes/record against the
# file-wide 1,310, so it is representative), while subtracting that 1.43 GB
# decoded string from the 3,816 MiB pre-grouping peak above leaves no more than
# ~2.4 KB per record actually resident. 2,700 sits between the two. A third
# measurement, on the eligible records of the 2026-09-17 7-day window (99.75%
# MVE combos), found 3,926 B/record under tracemalloc over 60,000 samples, so
# on a combo-heavy corpus this estimate UNDERSTATES the footprint. It is left
# at 2,700 deliberately: it only scales an advisory warning, and moving it
# would change what that line reports on every other corpus.
BACKTEST_MARKETS_RAM_WARN      = 500_000
BACKTEST_RECORD_BYTES_ESTIMATE = 2_700

# Outcome-label (subtitle) coverage below which
# backtester._report_outcome_label_coverage escalates the coverage census from
# INFO to WARNING (DR-66).
#
# The subtitle is the outcome discriminator in the backtest's grouping key,
# the time-series key scanner.time_series_group_key() builds. A record whose
# subtitle is blank keys by title alone, which is exactly the pre-DR-01
# strike-blind grouping the live scanner was fixed to stop using. So a backtest
# over a cache written before the 2026-08-14 yes_sub_title ingest fix silently
# replays that defect: its potential-pair counts, trade counts, return figure
# and — worst — its empirical k-hat recommendation for the real-money constant
# TIME_SERIES_INTERVAL_PROB_DISCOUNT all describe a strategy the shipped code
# does not implement, and nothing in the log or the dashboard said so. The
# census is the signal; the defect it closes is the silence, not the grouping.
#
# The threshold sits in the middle of an enormous measured gap, so its exact
# value is not load-bearing. Measured 2026-09-17 by streaming the assembled
# caches on disk (docs/claude/known-gotchas/backtest-data.md
# gives the same percentages; the census itself prints only the running
# process's own numbers, per TS-07):
#   * settled_markets_2026-05-01_... , written 2026-08-03, i.e. PRE-fix:
#     2,344,886 records, 2,301,327 of them blank — 1.86% coverage.
#   * settled_markets_2026-09-07_... and settled_markets_2026-09-14_... , both
#     written POST-fix: 1,089,165 and 3,138,115 records, and ZERO blank
#     subtitles in either — 100.00% coverage.
# Half is therefore ~48 points below the observed healthy floor and ~48 above
# the observed defective value. Below it, most of the corpus groups on the wrong
# key regardless of what the rest of it does.
#
# event_title coverage is censused on the same INFO line but deliberately does
# NOT escalate, even though a blank event_title drops the event from the
# grouping key — the TS-11 direction. It is legitimately near zero
# on a HEALTHY cache (0.57% and 2.87% on the two post-fix caches above), because
# the corpus is overwhelmingly MVE combo markets, whose titles the bulk
# get_events listings exclude by API design and whose per-ticker lookups are
# deferred whenever a run's unresolved set exceeds
# EVENT_TITLE_FALLBACK_MAX_LOOKUPS (DR-51 — every bulk window at 2026-09
# volume, so expect it lower still after that change). Warning on it would
# fire on every run and train the operator to ignore the line.
#
# Advisory only: the census drops, filters and alters nothing.
BACKTEST_OUTCOME_LABEL_WARN_FRACTION = 0.50

# Annualization bases for the dashboard's risk-adjusted return metrics
# (dashboard._sharpe / _sortino). TWO of them exist because the dashboard's
# Benchmark Comparison table puts two series with DIFFERENT periodicities in
# adjacent rows, and they must never share one factor:
#
#   * The strategy equity curve from backtester._build_equity_curve() has one
#     row per CALENDAR day (it opens one day before start_date and runs through
#     today, weekends and holidays included), i.e. ~365 periods per year.
#   * The ^GSPC benchmark series is yfinance's daily close pct_change, which
#     serves TRADING days only, i.e. ~252 periods per year.
#
# Annualizing a calendar-day series at 252 understates its MAGNITUDE by exactly
# sqrt(365/252) = 1.2035 whenever the risk-free hurdle is 0 — the sign is
# unchanged, so a negative Sharpe reads LESS bad at 252, not better-looking in
# any meaningful sense. Verified on a series any reader can re-run, the negation
# of tests/test_dashboard.py's _RETURNS: sharpe@252 = -2.4820064 vs
# sharpe@365 = -2.9870951, ratio 1.2035002. At rf != 0 it is not a constant
# rescale at all, because the per-period hurdle rf/periods_per_year moves too —
# and a page built with rates (the risk-free block below) has rf != 0, so the
# identity holds only on a page built without them.
#
# dashboard._sharpe/_sortino default to the CALENDAR base: every call site but
# one consumes _build_equity_curve output, and the single trading-day
# consumer is the external ^GSPC row, which passes TRADING_DAYS_PER_YEAR
# explicitly. Defaulting to the majority case is the same fail-safe-default
# rule scanner._shard_index() follows — a future in-module caller inherits the
# correct base rather than the wrong one.
TRADING_DAYS_PER_YEAR: int  = 252
CALENDAR_DAYS_PER_YEAR: int = 365

# ─── Risk-free rate (backtest dashboard only) ─────────────────────────────────
# The dashboard's Sharpe and Sortino subtract, on each day, the yield of this
# Treasury bill's latest auction on or before it (treasury.py) — per day, since
# a multi-year window spans very different rates. A strategy curve is charged
# it only on its capital in open trades (dashboard._rf_hurdle); the ^GSPC row in
# full. REPORTING ONLY: the live bot never imports it.
TREASURY_AUCTIONS_URL: str = (
    "https://api.fiscaldata.treasury.gov/services/api/fiscal_service"
    "/v1/accounting/od/auctions_query"
)
# auctions_query's security_term for the bill (first auctioned 2018-10-16).
RISK_FREE_BILL_TERM: str = "8-Week"
# The auction's stop-out yield on the investment-rate (bond-equivalent) basis, in
# percent: the yield a winning bidder earns. The discount rate (high_discnt_rate)
# is a bank-discount quote that understates it.
RISK_FREE_RATE_FIELD: str = "high_investment_rate"
# Per socket operation, per resolved address — not per request. With
# api_call_with_retry's 6 attempts and 62 s of backoff, an unresponsive host
# with one address costs about 4 minutes before the fallback to the saved copy
TREASURY_API_TIMEOUT_SECONDS: int = 30
# Records per page, and the most pages one download reads (a bound: the whole
# history fits one page)
TREASURY_API_PAGE_SIZE: int = 1000
TREASURY_API_MAX_PAGES: int = 20
# How far apart a curve's largest and smallest daily return must be for the
# dashboard to compute a Sharpe or Sortino at all (dashboard._varies): a curve
# whose returns differ by less than this never really moved, and its ratios
# read 0.0. A tolerance rather than rounding, since rounding can split two
# nearly equal returns across a rounding boundary. 1e-12 of the balance is
# $0.00000001 on $10,000, far below any real day's move and far above the
# float noise the equity curve can carry (~1e-16 of the balance).
FLAT_RETURN_TOLERANCE: float = 1e-12
# The confidence level of the range shown under the backtest dashboard's
# "Empirical k̂" card (dashboard._khat_interval): 0.95 is a 95% interval. The
# card's label, its hover text and the Student-t quantile it uses are all
# built from this one number. Reporting only: nothing sizes, prices or trades
# on it.
KHAT_CONFIDENCE_LEVEL: float = 0.95
# The backtest dashboard's "Brier score" and "Log loss" cards and heatmap
# metrics score the forecast chance that each time-series candidate settles
# in between (k × its mid spread, backtester._in_between_forecast) against
# what happened. Log loss takes the logarithm of that chance (or of 1 minus
# it), which is infinite at 0 or 1, and a candidate whose earlier quote was
# crossed has a mid spread at or below 0, so a forecast of 0. The forecast
# scored is therefore held inside [this, 1 − this]: 0.001 is a tenth of a
# cent, the finest price step Kalshi quotes, so no market quote could state a
# smaller chance. A forecast held at the floor that then lands costs ln(1000),
# about 6.9, in log loss. Both scores use the same held forecast. Reporting
# only: nothing sizes, prices or trades on it.
FORECAST_SCORE_PROB_FLOOR: float = 0.001

# Number of worker threads used by trader.py for both of its pools: the
# pre-execution order-book re-checks (pre_execution_check) and the per-pair
# execution of the selected portfolio (execute_trades). Each pool is sized
# min(this, len(work)), so a small portfolio never over-provisions threads.
# The portfolio is at most a handful of pairs in practice, so this is a
# ceiling rather than a tuned throughput figure; unlike the fetch pools it has
# never been exercised at scale against the live API. Raise cautiously — the
# execution pool submits real orders, so each extra worker is another
# concurrent write against the account. The workers' writes share one pacer
# (ORDER_WRITES_PER_SECOND below), so more workers mean longer waits for a
# pair's NO leg, never faster writes. A pair's YES leg never waits, and an
# unwind waits only behind other unwinds, 1/ORDER_WRITES_PER_SECOND s each
# (trader._PairWrites). On the V2 path the execution pool runs pairs one at a
# time until the process's NO-leg mapping check has given a verdict (for at
# most V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS, above), and concurrently after
# that.
TRADER_MAX_WORKERS = 8

# How fast trader.py sends order and collateral-transfer POSTs, across every
# worker thread together: at most ORDER_WRITE_BURST back to back, then one
# every 1/ORDER_WRITES_PER_SECOND seconds (trader._ORDER_WRITE_PACER, a token
# bucket that refills at this rate up to this burst). Kalshi limits writes per
# account with a token bucket of its own that refills continuously, not per
# window: the Basic tier refills 100 tokens a second into a 100-token bucket
# (GET /account/limits), and an order or transfer POST costs the default 10
# tokens (GET /account/endpoint_costs lists no override for either), so the
# exchange accepts 10 orders a second and 10 back to back. Beyond that it
# answers HTTP 429 and rejects the request outright, unprocessed, which on a
# YES leg means an unhedged NO leg and a rollback, and on the rollback itself
# an open position. In any T seconds the pacer admits at most 8 + 8*T writes,
# never more than the exchange's 10 + 10*T; 8 and 8 leave 20% of that budget
# for writes the bot does not see (another client on the account, a manual
# order). Pacing sets when a request is sent, not when it arrives, so large
# network jitter can still bunch arrivals, and the pacer is per process, so a
# second process writing to the account (a probe's transfer, or a run on
# another computer; run_lock keeps two real-money runs on one machine from
# overlapping) paces itself separately at the full rate. A higher
# usage tier (GET /account/limits names the account's own) allows more; these
# are safe to raise only up to that tier's write budget divided by the order
# cost (10 tokens). The burst must be at least 2: a pair's NO leg also holds
# a place for its YES leg (trader._WritePacer refuses less at import).
ORDER_WRITES_PER_SECOND = 8
ORDER_WRITE_BURST = 8

# Version name of backtester._can_ever_enter(), the backtest's eligibility
# PREFILTER (a per-market test that drops settled markets no simulated trade
# could use). The backtest's market list is cached on disk under this name
# plus SCHEDULED_RUN.cache_slug() (backtester._prefilter_cache_tag), in the
# file name (settled_markets_<start_date>_<tag>_nomve.jsonl.gz) and meta
# block, so a list filtered one way is never served to another. MUST get a
# new version name whenever _can_ever_enter's logic or
# CANDLESTICK_PERIOD_INTERVAL_MINUTES changes, or a stale cache is served
# (_prepare_candidates' re-check WARNs on a stricter prefilter, but a looser
# one goes unnoticed). Past versions: CLAUDE.md's prefilter gotcha.
SETTLED_PREFILTER_CACHE_TAG = "checkpoint-v3"

# Hard cap on the per-ticker event-title fallback in
# historical._load_or_build_event_titles. That fallback exists for the handful
# of archived events the bulk listings no longer carry, and it costs ONE HTTP
# GET per ticker. At current Kalshi volumes a 3-week backtest can reach the
# fallback with hundreds of thousands of unresolved tickers (live-measured
# 2026-08-03: 289,235 unique event_tickers for a 21-day window) — sequentially
# that is many hours with no visible progress, which reads as a hang.
#
# How the cap is spent (DR-51, 2026-09). When every ticker still unresolved
# after the bulk listings fits under the cap, all of them are looked up. When
# they do not, the cap is spent on NON-combo tickers only, and every combo
# ticker — the KXMVE family, MVE_SERIES_FAMILY_PREFIX, read through
# scanner.event_series — is deferred. The non-combo slice is taken in ticker
# order, tickers the accumulator has never answered first, so a later run
# resolves the next slice: with the cache on because answered tickers are no
# longer unresolved, and under --no-cache (which re-resolves every requested
# ticker) because the never-answered ones outrank those it already holds.
# A combo's event title has no measured effect on which pairs form: the
# backtest forms no same-title pairs, and on the 2026-09-08/09 day slices no
# combo record shared the time-series grouping key with any non-combo record
# (CLAUDE.md, DR-67 notes).
# A non-combo title can (TS-11), and the old single sorted list spent the whole
# cap on the tickers sorting before "KXMVE" plus the head of the combo block:
# on the 2026-09-24 7-day run 3,987,139 tickers reached the fallback, 5,000
# were looked up and 3,982,139 skipped, and one non-combo event sorting after
# "KXMVE" (KXNFLEVERYWEEKCOMPETE-27, 34 markets) was skipped with them.
#
# Deferring combos changes an INPUT to grouping, not a rule. A combo the old
# cap reached was looked up and titled: that run's census logged event_title on
# 27,934 of 7,274,215 eligible records, and 18,671 of those were among its
# 18,705 non-combo records, so 9,263 combo records carried a title. A deferred
# combo now stays blank unless the accumulator already holds its title, which
# moves those markets' grouping keys and the backtest's event_title and
# deadline-phrasing census figures (a post-DR-51 fresh backtest's outcome-label
# census is not comparable with a pre-DR-51 one) but not which pairs form: the
# 2026-09-08/09 measurement above was taken on day-slice records, which carry
# no event_title at all (it is patched in at assembly), i.e. with every
# combo's event title already blank.
#
# A deferred ticker is not looked up and nothing is stored for it: it is
# untitled for that run unless the accumulator already holds its title, and a
# later run tries it again. Storing "" for it grew
# backtest_cache/event_titles.json from 3,996,906 to 7,986,570 keys (202 MB to
# 374 MB) in that one run, 7,918,449 of them KXMVE tickers mapped to "", which
# every later fetch loaded whole. Only a genuine answer is stored — a title,
# or "" for a lookup that failed or an event listed without one. Correctness is
# unaffected either way: an untitled market groups by market title alone,
# exactly as after a failed lookup, and the log names how many were deferred.
EVENT_TITLE_FALLBACK_MAX_LOOKUPS = 5_000

# Worker threads for the per-ticker event-title fallback. Each lookup is an
# independent read-only GET, so this is pure I/O overlap — the same rationale
# (and the same retry-per-worker behaviour) as SETTLED_FETCH_MAX_WORKERS.
EVENT_TITLE_FALLBACK_MAX_WORKERS = 8

# Pause, in seconds, that each event-title fallback worker takes after every
# lookup (DR-51) — the same 0.15 s each fetch_candlesticks worker takes between
# pages (its rate_limit_sleep default), against the same API with the same
# worker count. Unpaced, the fallback's 5,000 lookups on the 2026-09-24 7-day
# run took 2m03s (about 41 requests/s) and drew 268 HTTP 429s. Read the
# evidence for what pacing does and does not buy: the candlestick fetch paced
# this way ran at about 24 requests/s (37,326 single-request tickers in 25m56s
# on 2026-09-13) and still drew 429s on 4-5% of its requests, all retried by
# api_call_with_retry, as the 268 were. So this lowers the aggregate rate; it is
# not a guarantee of zero 429s. What removes the storm at bulk-window volume is
# the budget rule above: combo tickers no longer reach the fallback at all.
EVENT_TITLE_FALLBACK_RATE_LIMIT_SLEEP_SECONDS = 0.15

# Most events a backtest reads from Kalshi's /events/{ticker} in one run, for
# each of the two per-event reads: each pair market's event fee multiplier
# override (historical.load_event_fee_overrides) and its settlement facts
# (historical.load_event_facts, report only). Events already in a read's cache
# file do not count, and each answer is cached, so a later run asks only for
# new events. The reads use the event-title fallback's workers and pause
# (EVENT_TITLE_FALLBACK_MAX_WORKERS,
# EVENT_TITLE_FALLBACK_RATE_LIMIT_SLEEP_SECONDS). An event past the cap is
# unknown: its markets are charged the full fee, and the report leaves its
# pairs out of the checks it counts.
EVENT_COMPETITION_MAX_LOOKUPS = 2_000

# Abandon a bulk event listing after this many CONSECUTIVE pages that resolve
# no new titles.
#
# The bulk listings are an O(all events) scan looking for a specific ticker
# set, so they only pay off while they keep hitting wanted tickers. Live-
# measured 2026-08-03 on a 21-day window: the `settled` listing resolved 8,696
# of 289,235 tickers in its first ~500 pages, then just 9 more over the next
# 400 pages — because the overwhelming majority of those tickers were
# auto-generated combo (MVE) events, still read by the backtest then, which
# get_events EXCLUDES by API design and therefore can never return. Without this bail-out the phase keeps
# paging a listing that structurally cannot contain what it is looking for,
# for all three statuses.
EVENT_TITLE_LISTING_MAX_BARREN_PAGES = 50

# Stop the sequential archive walk (historical._fetch_archive_sequential, the
# fallback used only when cursor synthesis fails) after this many CONSECUTIVE
# pages containing zero settlements inside the backtest window.
#
# /historical/markets is ordered by created_time DESC, ticker DESC — NOT by
# settlement time — so no EXACT stop rule exists: a market created arbitrarily
# early can settle arbitrarily late, i.e. inside the window. The walks used to
# stop at the first page whose FIRST record (the newest-CREATED one on that
# page) settled before start_ts, which is not a valid proof that deeper pages
# hold nothing: it silently dropped long-lived in-window settlers, and because
# most Kalshi markets are short-lived it typically fired after one or two
# pages. Since correctness can't be proven, bound the walk by productivity
# instead — the same idiom as EVENT_TITLE_LISTING_MAX_BARREN_PAGES. At the
# archive's 1000-record page cap, 50 consecutive barren pages is ~50k records of
# created-time depth searched past the last page that produced anything. It is still not complete: on 2026-10-01 the same
# rule, applied below a 2025-10-01 start, stopped at page 2,813 and missed 60
# in-window markets created in 2023-2024, beyond two stretches of 56 and 59
# empty pages. The sharded path does not use it; it reads every created-day
# from ARCHIVE_FIRST_CREATED_DATE instead (below).
ARCHIVE_MAX_BARREN_PAGES = 50

# The first UTC created-day the archive phase reads. The archive cannot be asked
# for "created before the window, settled inside it" (/historical/markets
# filters only by tickers, event, series and combos — no time filter), so the
# only complete way to find a long-lived market created before --start-date is
# to read every created-day before it: historical._fetch_archive_phase fetches
# one cached slice per created-day from the earlier of this date and
# start_date up to the archive cutoff, and the assembly keeps the records that
# settled inside the window. The archive's oldest market was created
# 2021-06-30T13:46:45Z (read 2026-10-01); this sits a month below it, and the
# phase checks it on every sharded run with one request, logging a WARNING if
# the archive ever serves a market created earlier. Cost, measured 2026-10-01
# for a 2025-10-01 start: the 1,583 days before the window are 3,001 pages
# (2.97M markets, about 58 MB of slices); the parallel day workers fetched
# those 1,583 slices in 2 min 53 s on 2026-10-01, and they are reused from
# disk until the archive cutoff moves — the same rule as every archive slice. The walk this replaced read the same
# depth one page at a time in about 11 minutes and stopped early (see
# ARCHIVE_MAX_BARREN_PAGES above).
ARCHIVE_FIRST_CREATED_DATE = date(2021, 6, 1)

# Emit a progress log line every this many pages in scanner.py's two longest
# pagination loops (fetch_open_events_with_markets and get_held_positions). A
# live dev-mode run paged 125,538 sandbox markets in 13m27s with zero log lines in kalshi_arb.log — indistinguishable from a
# hang, the exact misdiagnosis class the sharded historical fetcher's
# "[sharded]"/"[windowed]" progress labels exist to prevent (see the
# sharded-fetch gotcha in CLAUDE.md). Purely a logging cadence, not a bound.
SCANNER_PROGRESS_LOG_EVERY_PAGES = 25

# ── Backtest candlestick granularity ────────────────────────────────────────

# Minutes per candle requested from /historical/markets/{ticker}/candlesticks
# for the prices the backtest trades on and the pair database's hourly rows.
# Daily (1440) will not do: it emits a bar only for a market open
# across a UTC midnight, and most Kalshi markets open and close within one
# day, so daily candles would leave most markets with no prices at all.
# Kalshi serves one-minute candles too (MINUTE_CANDLE_PERIOD_MINUTES), which
# only the pair database's volatilities read.
# The backtest's prefilter reads this period too (backtester._checkpoint_floor):
# changing it requires a new SETTLED_PREFILTER_CACHE_TAG.
CANDLESTICK_PERIOD_INTERVAL_MINUTES = 60

# Minutes per candle in the minute prices the pair database measures
# volatility from (PAIR_VOLATILITY_WINDOWS). Kalshi makes a record only for a
# minute in which something happened: about 9 for each hour that has an hourly
# record, checked on 48 contracts on 2026-12-29
MINUTE_CANDLE_PERIOD_MINUTES = 1

# The most candles /historical/markets/{ticker}/candlesticks serves in ONE
# request. A request spanning more is rejected with HTTP 400 "max
# candlesticks: 5000", whatever its candle length: about 208 days of hourly
# candles, or 3.5 days of one-minute ones. Observed during the DR-73 calibration fetch and
# recorded in .git/dr73-calib/fetch_ladder_candles.py. The boundary is
# consistent with that number: across the 3,704 time-series legs of the
# 2026-09-23 calibration corpus, the longest request with a cached series
# spanned 4,993.97 hours, while all 115 requests spanning more than 5,000
# hours (the shortest 5,005.33) came back with no candles and left no cache
# file, which is what a failed request leaves. historical.fetch_candlesticks
# therefore sends any window longer than (this - 1) candle
# periods as consecutive requests of at most (this - 1) periods each,
# overlapping by one period, and merges them ascending by timestamp with the
# overlap's repeats dropped (historical._candle_request_windows /
# _merge_candle_pages); one period short of the cap so a request stays within
# it whether the endpoint counts a span's two ends inclusively or not. A
# window that fits is still ONE request, sent exactly as before. Until that
# paging, a longer window went out as a single
# request whose 400 fetch_candlesticks reads as "no candles" (it fail-softs
# every fetch error to [], never cached), so every market whose window — then
# opened at the backtest's --start-date and run to a day past its close —
# spanned more than about 208 days of hourly candles silently had no price
# series and could never enter a backtest trade. live_portfolio.read_marks
# reads this too, for the daily candles it asks the archive for one market at
# a time.
CANDLESTICK_MAX_CANDLES_PER_REQUEST = 5000

# Version of the fields a cached candle carries. A cache written under an
# older version is fetched again. Version 3 is the whole hourly record: the
# closes and traded volume of version 2, plus each side's open/high/low, the
# traded price block and the hour's open interest. Version 3 files live in their
# own folder (historical._CANDLES_DIR, backtest_cache/candlesticks_v3/, gzipped),
# so the older candlesticks/ folder is never read or written.
CANDLESTICK_CACHE_FIELDS_VERSION = 3
# The same for a cached minute candle, which holds only the six fields
# pair_features.leg_history reads (historical._RECENT_CANDLE_KEYS). It has a
# version of its own because fetching every minute file again takes about
# 287,000 requests, which a change to the hourly fields alone must not cause
MINUTE_CANDLE_CACHE_FIELDS_VERSION = 1

# market_details.py's requests: tickers per request, rows per page, and the
# pause after each request.
MARKET_DETAILS_BATCH_SIZE = 100
MARKET_DETAILS_PAGE_SIZE = 1000
MARKET_DETAILS_REQUEST_PAUSE_SECONDS = 0.15

# The integrity checks: how far two contract totals may differ and still match,
# the slack in seconds around a market's life, and how many examples are logged.
INTEGRITY_VOLUME_TOLERANCE = 0.005
INTEGRITY_LIFE_SLACK_SECONDS = 3600
INTEGRITY_MAX_EXAMPLES = 10

# Whether the backtest uses a market's scheduled close (learned per series) where
# a live run would, instead of its realized close. Backtest only;
# backtest.py --scheduled-close / --no-scheduled-close set it for one run.
BACKTEST_SCHEDULED_CLOSE = True

# How many observed markets a series needs before its scheduled-close rule is
# trusted (market_details.learn_close_rules).
SCHEDULED_CLOSE_MIN_OBSERVATIONS = 20

# How many different events those markets must come from, since one event's
# markets all share one schedule.
SCHEDULED_CLOSE_MIN_EVENTS = 2

# A quote counts only if the market traded or moved within this many seconds of
# the checkpoint (24 h); None turns the check off. Backtest only;
# backtest.py --stale-quote-hours N / --no-stale-quote-check set it for one run.
BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS = 86_400

# The largest share of the next 24 h's traded contracts one fill may take (10%);
# None turns the cap off. It reads the future, so it only ever shrinks trades.
# Backtest only; backtest.py --max-volume-share PCT / --no-volume-cap set it.
BACKTEST_MAX_VOLUME_SHARE = 0.10

# ... and the length of that window after the checkpoint, in seconds.
BACKTEST_VOLUME_SHARE_WINDOW_SECONDS = 86_400

# The highest NO ask a candle can carry: historical.fetch_candlesticks stores a
# candle's NO ask as 1 - its YES bid, held within [0.01, this], so an empty YES-bid
# book reads 0.99 just as a real 1c YES bid does; a NO ask here is therefore no
# usable quote (historical.usable_candle_ask).
CANDLE_NO_ASK_CEILING = 0.99

# Seconds historical.recent_candles pauses after each candlestick request: live
# selling reads a few days of candles per market, one market at a time, so a
# short pause keeps it well inside the account's read limit. Live model
# scoring (model_live) reads through it too, in model mode, on
# MODEL_SCORE_READ_WORKERS threads: about 37 days of hourly candles per market
# and, for a model that reads a volatility, 30 days of one-minute ones.
RECENT_CANDLES_RATE_LIMIT_SLEEP_SECONDS = 0.05

# The backtest's depth model (depth_model.py): a table of how many contracts
# typically rest near the best bid of a live Kalshi book, fitted to saved
# snapshots, from which the backtest builds a synthetic book at each checkpoint.
# Backtest only; no live-trading module reads any of it.
#
# How far below the best bid the table is read, in dollars. Each entry is the
# contracts resting at or within that distance of the best bid.
DEPTH_MODEL_DISTANCES = (0.0, 0.01, 0.02, 0.03, 0.05, 0.10, 0.20)
# Edges of the 24-hour volume buckets, in contracts traded:
# 0 | 1-99 | 100-999 | 1,000-9,999 | 10,000+.
DEPTH_MODEL_VOLUME_EDGES = (1, 100, 1_000, 10_000)
# Edges of the best-bid price bands, in dollars:
# under 5c | 5-20c | 20-50c | 50-80c | 80-95c | 95c and over.
DEPTH_MODEL_PRICE_EDGES = (0.05, 0.20, 0.50, 0.80, 0.95)
# Which quantile of the saved ladders each table cell reports (0.5 = the median).
DEPTH_MODEL_QUANTILE = 0.5
# A cell fitted to fewer ladders than this reads its volume row instead, and a
# volume row fitted to fewer reads the table over all ladders.
DEPTH_MODEL_MIN_LADDERS = 20
# How many open markets one snapshot samples.
DEPTH_SNAPSHOT_MARKETS = 2_000
# Folder under the backtest cache that holds the saved snapshots.
DEPTH_SNAPSHOTS_DIRNAME = "depth_snapshots"
# The trailing window, in seconds, whose traded contracts make a market's
# volume feature.
DEPTH_VOLUME_WINDOW_SECONDS = 86_400
# Threads a snapshot uses to read books and candles.
DEPTH_SNAPSHOT_MAX_WORKERS = 4
# A snapshot logs its progress after every this many markets.
DEPTH_SNAPSHOT_PROGRESS_EVERY = 250


def min_price_diff_for_gap(gap_days: int, spread_min: float | None = None, *,
                           tier_floors: bool = True) -> float:
    """
    Return the minimum time-series YES price gap required for a deadline gap.

    Picks the price-gap tier for a time-series pair based on how many calendar
    days separate the two legs' deadlines: the later leg's YES ask must exceed
    the earlier's by MIN_PRICE_DIFF_SHORT_GAP (15%) when the deadlines are up
    to SHORT_DEADLINE_GAP_DAYS (15 days, inclusive) apart, and by
    MIN_PRICE_DIFF_LONG_GAP (30%) for anything wider. The gap is a distance,
    not a direction — both of the things that measure it,
    scanner.deadline_gap_days() over two close_times and
    scanner.same_event_ladder() over two STATED deadlines (DR-73), are
    order-independent, and the direction (later leg pricier) is enforced by
    the caller's own filter. Downstream of pair formation the gap is read
    through scanner.pair_gap_days(), which returns whichever of the two the
    pair was admitted on. Callers must already have enforced
    gap_days <= MAX_DEADLINE_GAP_DAYS — this helper only selects the tier and
    does not reject over-cap gaps itself.

    spread_min is a band floor layered ON TOP of the tier: max(tier,
    spread_min), or the tier alone for None. Only an explicit
    tier_floors=False drops the tier (the band floor alone, 0.0 with none),
    so a stray value falls back to the tiered rule. The live path reaches
    this only through live_time_series_floor. It does not validate
    spread_min: a caller resolves it through
    time_series_spread_band() first, which does — as backtester._find_entry,
    the one backtest caller that filters on it, does (backtester's other two,
    _interval_calibration's labels and _tier_floors_bind, are handed bands
    already resolved that way), and as LiveSettings does for the live band.

    Args:
        gap_days (int): Calendar days between the two legs' deadlines —
            their close_times for a cross-event pair, their stated deadlines
            for a same-event ladder. Range: 0..MAX_DEADLINE_GAP_DAYS
            (caller-enforced).
        spread_min (float | None): Band floor on pB - pA, dollars in
            [0, 1) — the first element of a band resolved by
            time_series_spread_band(). None (default) means "the tier alone".
        tier_floors (bool): Keyword-only; False drops the tier (default True).

    Returns:
        float: The minimum required YES ask price difference (dollars, 0-1)
            by which the later leg must exceed the earlier one (later by
            close_time, or by stated deadline for a DR-73 ladder): the tier
            when spread_min is None, else the larger of the tier and
            spread_min — or, with tier_floors False, spread_min alone (0.0
            when it is None).
    """
    if tier_floors is False:
        # The band floor alone, as a float even when there is no floor: the
        # tier is not consulted at all (see above)
        return 0.0 if spread_min is None else spread_min
    tier = (MIN_PRICE_DIFF_SHORT_GAP if gap_days <= SHORT_DEADLINE_GAP_DAYS
            else MIN_PRICE_DIFF_LONG_GAP)
    return tier if spread_min is None else max(tier, spread_min)


def time_series_spread_band(band: tuple[float, float] | None = None) -> tuple[float, float]:
    """
    Resolve and validate a time-series spread band (floor, ceiling).

    The band bounds the YES-ask spread pB - pA at which
    backtester._find_entry may enter a time-series candidate: its floor is
    layered on the deadline-gap tier through min_price_diff_for_gap's
    spread_min (so it also sets that pass's leg-price-sum ceiling, 1 minus
    the raised floor), and its ceiling is tested per Monday by
    time_series_spread_too_wide. It validates the backtest's bands and the
    live band (LiveSettings.__post_init__); no live module calls it.

    Validation is deliberately TIER-AGNOSTIC: it guarantees floor < ceiling,
    not a non-empty EFFECTIVE band. The effective floor is max(tier, floor)
    (the floor alone in the backtest's tier-floors-off family, where no tier
    can empty a band), so a ceiling below MIN_PRICE_DIFF_LONG_GAP refuses
    every 16-31-day pair,
    and one below MIN_PRICE_DIFF_SHORT_GAP refuses every pair — e.g.
    (0.20, 0.25) empties the long tier and (0.0, 0.10) empties both; a
    ceiling exactly ON a tier keeps only spreads sitting on that tier. No
    SPREAD_BAND_SWEEP_* band can do this (every grid ceiling sits above both
    tiers); a caller that accepts an operator-typed ceiling should warn when
    it sits at or below a tier, so an emptied tier is not read as a strategy
    result — backtest.main does for the backtest's primary band, and
    live_rule_warnings for the live band.

    The default is resolved at CALL time, never bound as a default argument,
    so a test that monkeypatches BACKTEST_DEFAULT_SPREAD_BAND still takes
    effect — the same idiom as time_series_profit_prob's k. Both elements are
    returned as floats, and a negative-zero floor is normalised to +0.0, so
    bands given as (0, 1), (0.0, 1.0) and (-0.0, 1.0) resolve to the same
    tuple, print the same ("%g-%g" gives "0-1") and label the same scenario.

    Args:
        band (tuple[float, float] | None): (floor, ceiling) override, dollars.
            None (default) reads BACKTEST_DEFAULT_SPREAD_BAND.

    Returns:
        tuple[float, float]: The resolved (floor, ceiling), with
            0 <= floor < ceiling <= 1.

    Raises:
        ValueError: If the band does not unpack to exactly two values, or
            unless 0 <= floor < ceiling <= 1 (a NaN fails every comparison
            and is refused too). This is a caller bug, not a user-input path:
            a CLI that accepts a band validates what the operator typed
            first, with its own parser error.
        TypeError: If the band is not iterable, or an element cannot be
            compared with a float.
    """
    lo, hi = BACKTEST_DEFAULT_SPREAD_BAND if band is None else band
    if not (0.0 <= lo < hi <= 1.0):
        raise ValueError(
            "time-series spread band must satisfy 0 <= floor < ceiling <= 1, "
            f"got ({lo!r}, {hi!r})"
        )
    # + 0.0 turns a -0.0 floor (which passes 0.0 <= -0.0) into +0.0, so it
    # cannot print as "-0"; the ceiling is > floor >= 0, so it is never a zero.
    return float(lo) + 0.0, float(hi)


def time_series_spread_too_wide(spread: float, spread_max: float | None) -> bool:
    """
    Return True when a time-series YES-ask spread exceeds the band's ceiling.

    spread is pB - pA, the YES-ask gap the entry rule screens (the forecast
    reads the mid spread instead, time_series_mid_spread). PRICE_EPSILON is
    absorbed on the KEEP side (TS-09): a spread is
    refused only when it exceeds spread_max by MORE than the tolerance, so
    0.90 - 0.30 == 0.6000000000000001 is kept at a 0.60 ceiling — a pair
    sitting exactly on the documented bound is never dropped for float noise.
    This is the ONE place the ceiling's epsilon lives; callers test the
    result and add no tolerance of their own: backtester._find_entry;
    backtest.main and live_rule_warnings, to warn when a ceiling empties a
    range; and time_series_spread_refusal, through which the live finder,
    enrichment and validate_pair_price reach it. No live module calls it
    directly.

    Args:
        spread (float): pB - pA, dollars.
        spread_max (float | None): The band ceiling, dollars in (0, 1] — the
            second element of a band resolved by time_series_spread_band().
            None means no ceiling.

    Returns:
        bool: True when spread > spread_max + PRICE_EPSILON; always False
            when spread_max is None.
    """
    if spread_max is None:
        return False
    return spread > spread_max + PRICE_EPSILON


def time_series_mid_spread(yes_ask_a: float, no_ask_a: float,
                           yes_ask_b: float, no_ask_b: float) -> float:
    """
    Return a time-series pair's mid spread: the later market's midpoint minus the earlier one's.

    A market's midpoint is halfway between its best YES ask and its best YES
    bid, and its YES bid is 1 minus its best NO ask. The mid spread is the
    market-implied chance, read at the midpoints, that the event first
    happens between the two deadlines. A book's width is its YES ask plus its
    NO ask, minus 1: what buying and selling straight back would cost, a cost
    of trading rather than a view of the odds. The YES-ask gap
    (yes_ask_b - yes_ask_a) is the mid spread plus half the later book's
    width minus half the earlier book's.

    So it is computed as the ask gap minus half the difference in the two
    widths. That is the same number as mid B - mid A, and the ask gap itself,
    to the last bit, whenever the two books' YES ask plus NO ask come to the
    same float, as whole-cent pairs such as 0.30 and 0.70 (which add to
    exactly 1.0) do. On any other book with no width it is within about
    1e-16 of the ask gap.

    A market with no YES bid has no bid to average with: live enrichment
    passes a NO ask of 1.0 for it (a bid of 0), which can only lower its
    midpoint. The backtest's candle quotes never hold a NO ask above 0.99,
    because the candle fetch (historical.fetch_candlesticks) clamps every NO
    ask into 0.01-0.99, so a YES bid there never reads below 0.01. Where live
    enrichment would read the earlier market's bid as 0, or as under a cent,
    the backtest reads that market's midpoint up to 0.005 higher and the mid
    spread up to 0.005 lower.

    It is the time-series forecast's input (time_series_profit_prob), and
    this is its one definition: live enrichment (scanner._enrich_pair) writes
    it on each time-series pair it prices at its fills whose later book has a
    YES ask (CandidatePair.mid_spread), which the live sizer reads; the
    backtest's candidates carry it from that Monday's candle quotes
    (backtester._candidate_pair), and the backtest's Kelly gate
    (backtester._simulate_at_discount) works it out from the same four
    quotes. The backtest's empirical k-hat (backtester._interval_calibration)
    divides the realised in-between rate by it, read at each pair's first
    qualifying Monday's quotes, so k-hat and the forecast's k are fractions
    of one quantity. The dashboard's Kelly scatter and spread calibration
    work it out from each trade's entry quotes (dashboard._entry_mid_spread),
    and dashboard._kelly_fraction from its own four quotes when it is handed
    none. The pair database's hourly table (pair_features.snapshot_columns)
    works out both of its mid spreads with it: mid_spread on each contract's
    real YES bid (1 minus the bid in the NO ask's place), gate_mid_spread on
    the NO asks as the candles store them. The entry rules (the spread rule,
    the band, the floors) read the YES-ask gap instead.

    Args:
        yes_ask_a (float): The earlier market's (market A's) best YES ask, in
            dollars. Earlier and later as the pair orders its legs: by
            close_time, or by stated deadline for a same-event ladder (DR-73);
            the pair database (pair_features) orders every pair by its
            stated deadlines.
        no_ask_a (float): The earlier market's best NO ask, in dollars: 1.0
            when it has no YES bid (live enrichment); never above 0.99 on
            backtest candle quotes.
        yes_ask_b (float): The later market's (market B's) best YES ask, in dollars.
        no_ask_b (float): The later market's best NO ask, in dollars.

    Returns:
        float: mid B - mid A, in dollars.
    """
    return ((yes_ask_b - yes_ask_a)
            - ((yes_ask_b + no_ask_b) - (yes_ask_a + no_ask_a)) / 2.0)


def time_series_profit_prob(spread: float, k: float | None = None) -> float:
    """
    Return the modelled chance that a time-series pair trade pays.

    The trade (YES on the earlier contract, NO on the later one) loses only
    when the event first happens BETWEEN the two deadlines: earlier NO, later
    YES. The market's chance of that is the mid spread (time_series_mid_spread,
    the later market's midpoint minus the earlier one's); the strategy
    believes only the fraction k of it (TIME_SERIES_INTERVAL_PROB_DISCOUNT by
    default). So:

        p = 1 - k * max(0, spread)

    The clamp keeps a spread at or below zero from reading as a negative
    chance of loss, but it would read such a pair as riskless, so no pair is
    sized on one: the live sizer refuses a pair without a mid spread above
    PRICE_EPSILON (scanner.pair_mid_spread), and the backtest's Kelly gate
    passes a Monday only on quotes that put the spread above zero. The prices
    an order pays never enter p; they set the cost, the fees and Kelly's b.
    This is the single definition of the model: strategy._kelly_p_at,
    backtester._simulate_at_discount and dashboard._kelly_fraction all call
    it, so the three can never drift.

    The optional k overrides that constant for one call. No live call passes
    None, which would read this file's constant instead of the run's
    settings (main.py --interval-discount would then be ignored): the sizer
    (strategy._kelly_p_at) passes the k the pair is sized at (strategy.pair_k:
    the run's LiveSettings.interval_discount, with per-category k on the k
    the run's table gives the pair, or in model mode the k at which this
    returns the model's chance, model_interval_discount), and
    held_pair_win_prob the k its caller hands it. None is resolved at call
    time, so a test that monkeypatches the constant takes effect.

    Args:
        spread (float): The pair's mid spread, in dollars
            (time_series_mid_spread).
        k (float | None): Interval-discount override: in [0, 1] as a run's k
            or a per-category k table's cell; above 0 with no upper limit in
            model mode (a k of 1 or more prices the pair at or below its
            cost at the mid prices). None (default) reads
            TIME_SERIES_INTERVAL_PROB_DISCOUNT.

    Returns:
        float: The chance of profit: in [0, 1] for a k and a spread in
            [0, 1]; in model mode, the model's chance held within
            MODEL_PROBABILITY_BOUNDS, to float rounding.
    """
    discount = TIME_SERIES_INTERVAL_PROB_DISCOUNT if k is None else k
    return 1.0 - discount * max(0.0, spread)


def confirmed_fee_multiplier(raw: object) -> float:
    """
    Return the fee multiplier a leg is charged at: the listed one when confirmed, else 1.0.

    A series' listed multiplier (historical.load_series_fee_multipliers) is
    used only when it is a real, finite number (never a bool) found in
    CONFIRMED_FEE_MULTIPLIERS. Anything else — a multiplier not yet checked
    against fills Kalshi charged, a missing one, a value that is not a number —
    is charged as 1.0, the full fee.

    Args:
        raw (object): The multiplier a market carries (its series' listed one).

    Returns:
        float: The multiplier to price that leg's fee at.
    """
    if isinstance(raw, bool) or not isinstance(raw, numbers.Real):
        return 1.0
    value = float(raw)
    if not math.isfinite(value) or value not in CONFIRMED_FEE_MULTIPLIERS:
        return 1.0
    return value


def unconfirmed_fee_multipliers_text(listed: Iterable) -> str | None:
    """
    Return the one line naming markets whose listed fee multiplier is charged in full.

    Counts each listed multiplier that is a real, finite number other than 1.0
    and that confirmed_fee_multiplier() does not confirm (so the market is charged the
    full fee), by multiplier. A live run (main._attach_fee_multipliers) and a
    backtest (backtester._prepare_candidates) log it once each, at INFO.

    Args:
        listed (Iterable): One listed multiplier per market (its series' one,
            or 1.0 for a series that lists none).

    Returns:
        str | None: "Fee multipliers listed but not confirmed (charged in
            full): N markets (multipliers: 0.5 x A, 0 x B)", largest
            multiplier first; None when there is none (silent at zero).
    """
    counts: dict[float, int] = {}
    for raw in listed:
        if isinstance(raw, bool) or not isinstance(raw, numbers.Real):
            continue
        value = float(raw)
        if not math.isfinite(value) or value == 1.0 or confirmed_fee_multiplier(value) != 1.0:
            continue
        counts[value] = counts.get(value, 0) + 1
    if not counts:
        return None
    parts = ", ".join(f"{value:g} x {counts[value]}" for value in sorted(counts, reverse=True))
    return (f"Fee multipliers listed but not confirmed (charged in full): "
            f"{sum(counts.values())} markets (multipliers: {parts})")


def fee_per_pair_approx(price_a: float, price_b: float, *,
                        multiplier_a: float = 1.0, multiplier_b: float = 1.0) -> float:
    """
    Compute a continuous approximation of the total Kalshi taker fee for one pair trade.

    The exact fee (fee_leg_exact) rounds each leg's fee up to a whole cent for
    its whole contract count; this approximation treats the count as a
    continuous quantity, so it is the same per pair at every size. It is used
    where the count is not known yet, and by design in sizing and ranking:
      - to filter: the finder's tradeable flag (scanner.find_time_series_pairs),
        the order-book levels left with an edge after the fee (in
        scanner._enrich_pair, which prices each pair from its order book, and
        in validate_pair_price, the last check before orders, which never
        reads the exact fee), _enrich_pair's profitable flag, the backtest's
        entry check (backtester._find_entry) and the sizers' own test that a
        pair keeps an edge after the fee;
      - as the fee in Kelly's payoff ratio b in all three sizers
        (strategy._evaluate_size, the backtest's Kelly gate in
        backtester._simulate_at_discount and dashboard._kelly_fraction; DR-62);
      - in the return trades are ranked by (TradeSpec.profit_ratio and its
        30-day form, select_portfolio's ranking key; the backtest's
        profit_ratio_entry, or the money at risk in expected_monthly_return);
      - in the Kelly trim's value of a held pair at its best bids, live
        (seller._trim_one) and in the backtest (backtester._kelly_trim).

    The formula is: TAKER_FEE_RATE * (price_a*(1-price_a) + price_b*(1-price_b)),
    which sums the quadratic fee contribution of the two legs, each leg's
    contribution scaled by its own market's fee multiplier. It is
    side-agnostic: pass the per-contract cost of whatever side each leg buys —
    (pA, nB) for a time-series pair, i.e. exactly scanner.leg_prices(pair) —
    and the multipliers in the same MARKET order,
    scanner.leg_fee_multipliers(pair): multiplier_a is market A's, whichever
    side is bought there. With both multipliers 1.0 the arithmetic is exactly
    the formula above, operation for operation. The formula is plain
    arithmetic, so the pair database's hourly fee column
    (pair_features.snapshot_columns) passes it numpy arrays of every hour's
    asks at once.

    Args:
        price_a (float): Cost in dollars of the side bought on the first leg.
            Range: (0, 1).
        price_b (float): Cost in dollars of the side bought on the second leg.
            Range: (0, 1).
        multiplier_a (float): Keyword-only. The fee multiplier of the first
            leg's market (config.confirmed_fee_multiplier of its series' listed one).
        multiplier_b (float): Keyword-only. The same for the second leg.

    Returns:
        float: Approximate total taker fee per contract pair (in dollars).
            It is never above the exact fee per pair (equal when each leg's
            fee comes to whole cents); the gap is at most a cent per leg
            spread over the count, so it is largest at small sizes. It is
            therefore OPTIMISTIC: pairs look slightly more profitable than
            at the exact fee. Once the count n is known, fee_leg_exact sets
            each leg's fee, rounded up to the cent, and the trade's cost,
            its fit in the budget and its win payoff are built from that.
            compute_trade then checks only that the exact-fee win pays
            something, so a trade it sizes near the break-even line can
            still have a slightly negative expected value at its exact fees
            when n is small: a recorded residual (DR-62, in
            docs/claude/key-patterns/sizing.md). select_portfolio's shrink
            (strategy._spec_at_count), which re-prices a trade at a smaller
            count, refuses one whose expected profit at the exact fees is not
            positive, but it runs only on a trade the cash left cannot buy in
            full, so most trades never meet that check.
    """
    if multiplier_a == 1.0 and multiplier_b == 1.0:
        return TAKER_FEE_RATE * (price_a * (1.0 - price_a) + price_b * (1.0 - price_b))
    return TAKER_FEE_RATE * (multiplier_a * (price_a * (1.0 - price_a))
                             + multiplier_b * (price_b * (1.0 - price_b)))


def fee_leg_exact(n: int, p: float, *, multiplier: float = 1.0) -> float:
    """
    Compute the exact Kalshi taker fee for one order leg of n contracts at price p.

    Kalshi applies a ceiling rounding per leg: the fee is rounded up to the nearest
    cent. This means small positions are slightly over-charged relative to the
    continuous approximation. Use this function once the final contract count n is
    known (e.g. in strategy.py and backtester.py).

    Side-agnostic, like fee_per_pair_approx(): p is the cost of the side the
    leg actually buys, whichever market and side that is, and multiplier is
    that same market's fee multiplier. With multiplier 1.0 the arithmetic is
    exactly TAKER_FEE_RATE * n * p * (1 - p), operation for operation.

    Args:
        n (int): Number of contracts for this leg. Should be >= 1.
        p (float): Price in dollars of the side bought on this leg (the YES ask
            for a YES buy, the NO ask for a NO buy). Range: (0, 1).
        multiplier (float): Keyword-only. The fee multiplier of this leg's
            market (config.confirmed_fee_multiplier of its series' listed one).

    Returns:
        float: Taker fee in dollars, rounded up to the nearest cent.
    """
    rate = TAKER_FEE_RATE if multiplier == 1.0 else TAKER_FEE_RATE * multiplier
    # Round to 6 decimals before the ceiling so binary floating-point noise
    # (e.g. 0.07*100*0.25*100 = 175.00000000000003) cannot bump an exact
    # cent amount up an extra cent — Kalshi charges ceil of the TRUE value.
    return math.ceil(round(rate * n * p * (1.0 - p) * 100, 6)) / 100


def expected_monthly_return(profit_prob: float, price_sum: float, fee: float,
                            days_to_close: int) -> float:
    """
    Return what a pair is expected to earn on the money it puts at risk, per 30 days.

    A pair of contracts pays $1 when it wins and nothing when it loses, so a
    pair bought many times over would pay back profit_prob dollars each on
    average, for price_sum + fee dollars put in. The expected return is that
    average payout over the money in, less 1; the monthly figure scales it to
    30 days, so a pair that pays out sooner can beat a wider one that pays out
    later:

        (profit_prob / (price_sum + fee) - 1) * 30 / days to close

    It is the score a backtest ranks a Monday's candidates by when it ranks by
    expected return (RANK_BY_EXPECTED, in backtester._simulate_at_discount),
    and a live run its sized trades at the "Highest expected return" pair
    choice (PAIR_CHOICE_EXPECTED: strategy.compute_trade works it out and
    strategy.select_portfolio ranks by it), so the two order pairs alike.
    It is above zero exactly when Kelly's share of the balance,
    before any cap, is above zero: with b = (1 - price_sum - fee) /
    (price_sum + fee), that share is above zero when profit_prob * (b + 1) is
    above 1, and b + 1 is 1 / (price_sum + fee).

    Args:
        profit_prob (float): The chance the pair pays, the one it is sized
            with (time_series_profit_prob at the pair's k). Range: [0, 1].
        price_sum (float): What the two contracts cost together, in dollars.
            Above 0.
        fee (float): The fees per pair of contracts, in dollars, by the
            estimate the sizers use (fee_per_pair_approx, at each contract's
            own fee multiplier).
        days_to_close (int): Whole days until the later contract closes;
            fewer than 1 counts as 1.

    Returns:
        float: The expected return per 30 days, as a share of the money at
            risk (0.06 is 6%); below zero for a pair expected to lose.
    """
    expected_return = profit_prob / (price_sum + fee) - 1.0
    return expected_return * 30.0 / max(1, days_to_close)


def kelly_budget(bankroll: float, fraction: float, cash: float | None = None) -> float:
    """
    Return what one trade may spend: a share of the portfolio value, never more than the cash.

    The share is taken of the whole portfolio value (cash plus open positions),
    but only cash buys contracts. This is the one place that rule is written;
    live sizing and the backtest both use it. Pass dollars to get dollars, or
    cents to get cents.

    Args:
        bankroll (float): The portfolio value the share is taken of. >= 0.
        fraction (float): The capped Kelly fraction, the share to spend. In [0, 1].
        cash (float | None): The cash on hand; None means the bankroll is all cash.

    Returns:
        float: bankroll * fraction, or the cash if that is smaller.
    """
    budget = bankroll * fraction
    return budget if cash is None else min(budget, cash)


def leg_cash_cents(cost_dollars: float) -> int:
    """
    Return the whole cents one order leg needs: its dollar cost rounded up to the cent.

    Rounds up, never down, since an order a fraction of a cent short of cash is
    rejected. Rounding to 6 decimals first stops float noise from adding a cent.
    Shard funding and portfolio selection share this rounding, so they never
    disagree by a cent.

    Args:
        cost_dollars (float): One leg's cost including fees, in dollars. >= 0.

    Returns:
        int: The smallest whole number of cents that covers it.
    """
    return math.ceil(round(cost_dollars * 100, 6))


def max_affordable_pairs(
    bankroll_cents: int, price_sum: float, fraction: float | None = None, *,
    cash_cents: int | None = None,
) -> int:
    """
    Return how many whole contract pairs one trade's budget can buy.

    The budget is kelly_budget's: a share of the portfolio value, never more
    than the cash. Enrichment calls this to cap how deep it prices a book, and
    the sizer to size the trade, so the two never disagree; enrichment's count
    is an upper bound on the sizer's when both get the same value and cash.
    Live callers must pass fraction, since None reads BUDGET_FRACTION rather
    than the run's own cap.

    Args:
        bankroll_cents (int): The portfolio value, in whole cents. >= 0.
        price_sum (float): The two legs' combined price per contract pair, in dollars.
        fraction (float | None): The share to spend; None reads BUDGET_FRACTION at call time.
        cash_cents (int | None): Keyword-only. The cash on hand in cents; None means it is all cash.

    Returns:
        int: The contract pairs the budget buys; 0 if it buys none or price_sum is 0 or less.
    """
    f = BUDGET_FRACTION if fraction is None else fraction
    if price_sum <= 0:
        # A nonpositive sum means no usable level; "affords nothing" is the
        # right answer and keeps every caller free of a ZeroDivisionError guard
        return 0
    cash = None if cash_cents is None else cash_cents / 100.0
    # The budget in dollars, divided by the price of one contract pair
    return int(kelly_budget(bankroll_cents / 100.0, f, cash) / price_sum)


# Why time_series_spread_refusal refused a spread (None: admitted). Compare
# these with ==, like scanner's REFUSED_* reasons.
SPREAD_NOT_POSITIVE = "not positive"
SPREAD_BELOW_FLOOR = "below floor"
SPREAD_ABOVE_CEILING = "above ceiling"


def _step_cap(value, name: str) -> float:
    """
    Validate a size cap and normalise it onto the SIZE_CAP_STEP grid.

    Normalised with round(SIZE_CAP_STEP * steps, 2), backtester.SIZE_CAP_SWEEP's
    own expression, so a cap from any source is float-equal to a grid cell.

    Args:
        value: The cap, a real number in (0, 1].
        name (str): The field's name, for the error message.

    Returns:
        float: The cap on the grid.

    Raises:
        ValueError: If the value is not a real number, is outside (0, 1], or is
            not a whole number (one or more) of SIZE_CAP_STEPs.
    """
    if isinstance(value, bool) or not isinstance(value, numbers.Real) or not 0.0 < value <= 1.0:
        raise ValueError(f"{name} must be in (0, 1], got {value!r}")
    steps = round(value / SIZE_CAP_STEP)
    # steps < 1: a positive cap within PRICE_EPSILON of 0 would otherwise pass
    # the multiple test as zero steps and return 0.0, on no cell of the grid
    if steps < 1 or abs(value - steps * SIZE_CAP_STEP) > PRICE_EPSILON:
        raise ValueError(f"{name} must be a multiple of {SIZE_CAP_STEP:.0%} "
                         f"from {SIZE_CAP_STEP:.0%} to 100%, got {value!r}")
    return round(SIZE_CAP_STEP * steps, 2)


def _step_share(value, name: str) -> float:
    """
    Validate a sell level and round it onto the SELL_AT_STEP grid.

    Args:
        value: The level, a real number in (0, 1].
        name (str): The field's name, for the error message.

    Returns:
        float: The level, float-equal to its percent over 100 (0.85 for 85%).

    Raises:
        ValueError: If the value is a bool, NaN or not a real number, is outside
            (0, 1], or is not one or more whole SELL_AT_STEPs.
    """
    if isinstance(value, bool) or not isinstance(value, numbers.Real) or not 0.0 < value <= 1.0:
        raise ValueError(f"{name} must be in (0, 1], got {value!r}")
    steps = round(value / SELL_AT_STEP)
    # steps < 1: a level within PRICE_EPSILON of 0 would otherwise return 0.0
    if steps < 1 or abs(value - steps * SELL_AT_STEP) > PRICE_EPSILON:
        raise ValueError(f"{name} must be a multiple of {SELL_AT_STEP:.0%} "
                         f"from {SELL_AT_STEP:.0%} to 100%, got {value!r}")
    return round(SELL_AT_STEP * steps, 2)


def _step_move(value, name: str) -> float:
    """
    Validate a minimum price move and round it onto the 5c grid.

    The grid (PRICE_MOVE_STEP_CENTS) is the dashboard's "Min. price movement"
    step, so a live minimum always equals one of its options, or $1.

    Args:
        value: The minimum in dollars, from one step to 1.
        name (str): The field's name, for the error message.

    Returns:
        float: The minimum, equal to its cents over 100 (0.15 for 15c).

    Raises:
        ValueError: A bool, a non-number, NaN, outside (0, 1], or off the grid.
    """
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ValueError(f"{name} must be a number of dollars, got {value!r}")
    step = PRICE_MOVE_STEP_CENTS
    # NaN, infinities and values outside (0, 1] count as no steps, so nothing
    # too large to round is ever rounded
    steps = round(value * 100 / step) if 0.0 < value <= 1.0 else 0
    # steps < 1 also refuses a minimum within float noise of 0
    if steps < 1 or abs(value - steps * step / 100) > PRICE_EPSILON:
        raise ValueError(f"{name} must be a multiple of {step}c from {step}c to $1, "
                         f"got {value!r}")
    return round(steps * step / 100, 2)


# What None means for each filter, and how to ask for it, for _names' messages:
# (what None reads as, the same as a phrase that follows "to", its main.py
# flag). exclude_categories' None excludes no category; exclude_tags' None no tag.
_FILTER_NONE = {
    "exclude_categories": ("exclude no category", "exclude no category",
                           "--no-exclude-category"),
    "exclude_tags": ("exclude no tag", "exclude no tag", "--no-exclude-tag"),
}


def _names(value, name: str) -> tuple[str, ...] | None:
    """
    Validate a category or tag filter and normalise it to a tuple of names.

    None passes through (no category or tag excluded); anything else must
    be a non-empty tuple or list of strings, each non-empty once stripped. A
    bare str is refused (iterating it would filter on single characters), and
    so is a name reading "any" or "none" in any case (each would render exactly
    like None on the "Live settings:" line and the trade-log note: "exclude
    tags none", "exclude categories none").

    Args:
        value: The filter (TRADE_EXCLUDE_CATEGORIES / TRADE_EXCLUDE_TAGS,
            main.py --exclude-category / --exclude-tag, or the saved live
            defaults file's "exclude_categories" / "exclude_tags").
        name (str): The field's name ("exclude_categories" or "exclude_tags"),
            for the error message.

    Returns:
        tuple[str, ...] | None: The stripped names in order, or None.

    Raises:
        ValueError: If the value is a str, not a tuple or list, empty, or holds
            a non-string or blank name, or a name reading "any" or "none".
    """
    none_reads, none_phrase, none_flag = _FILTER_NONE.get(name, _FILTER_NONE["exclude_tags"])
    if value is None:
        return None
    if isinstance(value, str) or not isinstance(value, (tuple, list)):
        raise ValueError(f"{name} must be None ({none_reads}) or a tuple of names, "
                         f"got {value!r}")
    if not value:
        raise ValueError(f"{name} must name at least one, or be None to {none_phrase}, "
                         f"got {value!r}")
    names = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{name} must hold non-empty names, got {item!r} in {value!r}")
        if item.strip().casefold() in ("any", "none"):
            raise ValueError(
                f"{name} cannot hold the name {item.strip()!r}: to {none_phrase} use null "
                f"in {LIVE_DEFAULTS_FILE.name}, {none_flag} on main.py, or None in config.py")
        names.append(item.strip())
    return tuple(names)


def check_filter_name(text: str, field: str) -> str:
    """
    Check one excluded category or tag as the defaults server reads it from a link.

    A name with two spaces in a row is refused, for categories and tags
    alike: a browser shows a run of spaces as one, so on the confirmation
    page such a name would look exactly like the name spelled with single
    spaces while being a different name to the filter. That also refuses a
    tied tag written with a doubled space ("Sports ·  Basketball").
    defaults_server._name reads every exclude_category and exclude_tag field
    through it, and filter_name_refusal asks it for the backtest page, whose
    filter bar passes the Trading tab only names the server takes, so the two
    never disagree. KTable checks each category name in a per-category k
    table with it too, so a table's category names follow the same rule as
    excluded categories' names.

    Args:
        text (str): The name.
        field (str): The field's name, for the message.

    Returns:
        str: The name as given.

    Raises:
        ValueError: If the name is not one printable line (a zero-width or
            text-direction character, say), has spaces around it, or holds
            two spaces in a row.
    """
    if not text.isprintable() or text != text.strip():
        raise ValueError(f"{field} must be one printable name with no spaces around it, "
                         f"got {text!r}")
    if any(text[i].isspace() and text[i + 1].isspace() for i in range(len(text) - 1)):
        raise ValueError(f"{field} must not hold two spaces in a row, got {text!r}")
    return text


def filter_name_refusal(field: str, name: str) -> str | None:
    """
    Say why one excluded category or tag would be refused, or None.

    The defaults server reads each name of a link through check_filter_name
    and then LiveSettings, which holds it to _names (no "any" or "none") and
    to _check_category_names or _check_tied_tags. Each of those judges a name
    on its own, so one name's verdict is the verdict of any list holding it.
    The backtest page asks this of every category and tag its menus offer
    (dashboard._sync_refused), so its filter bar never passes the Trading tab
    a name the server refuses, and the names file written beside the page
    (which the trading page's Exclude menus list) leaves such names out.

    Args:
        field (str): "exclude_categories" or "exclude_tags".
        name (str): The name as the link would send it (a tag as
            "Category · Tag").

    Returns:
        str | None: The refusal's message, or None when the name is taken.
    """
    try:
        check_filter_name(name, field)
        names = _names((name,), field)
        if field == "exclude_categories":
            _check_category_names(names)
        else:
            _check_tied_tags(names)
    except ValueError as exc:
        return str(exc)
    return None


def split_tag(name: str) -> tuple[str | None, str]:
    """
    Split a filter's tag into the category it is tied to and the tag itself.

    A tag is tied to a category when its name holds TAG_SCOPE_SEPARATOR
    ("Sports · Basketball"); it is split at the first one, and each half is
    stripped. Any other name is a plain tag, which applies under every
    category. LiveSettings' check of tied tags, trade_filter and
    main._filter_by_category's typo check read a tag through this, so all of
    them agree on which tags are tied.

    Args:
        name (str): One name of an exclude_tags filter, as LiveSettings holds it.

    Returns:
        tuple[str | None, str]: ("Sports", "Basketball") for
            "Sports · Basketball"; (None, name) for a plain tag.
    """
    category, sep, tag = name.partition(TAG_SCOPE_SEPARATOR)
    return (category.strip(), tag.strip()) if sep else (None, name)


def _tie_with_a_blank_half(name: str) -> bool:
    """
    Say whether a stripped name is a tied tag with one half missing.

    _names strips each name, which takes one space off the separator of a tied
    tag with a blank half, so split_tag no longer finds the separator in it.
    Such a name is the separator's dot alone ("·"), or starts with the dot and
    a space ("· Basketball"), or ends with a space and the dot ("Sports ·"). A
    dot with no space beside it is an ordinary character of a name:
    "·Basketball", "Sports·" and "A·B" are not ties.

    Args:
        name (str): One name of an exclude_categories or exclude_tags filter,
            already stripped.

    Returns:
        bool: True for the three shapes above.
    """
    return (name == TAG_SCOPE_SEPARATOR.strip()
            or name.startswith(TAG_SCOPE_SEPARATOR.lstrip())
            or name.endswith(TAG_SCOPE_SEPARATOR.rstrip()))


def _check_category_names(exclude_categories: tuple[str, ...] | None) -> None:
    """
    Refuse an excluded category written as a tag tied to a category.

    A category is a name alone. One that holds TAG_SCOPE_SEPARATOR
    ("Sports · Basketball"), or is a tie with a blank half ("·",
    "· Basketball", "Sports ·"), would match no pair, so it would exclude
    nothing while reading as if it excluded part of a category: only a whole
    category can be excluded. Checked on every construction.

    Args:
        exclude_categories (tuple[str, ...] | None): The excluded categories,
            validated by _names.

    Raises:
        ValueError: Naming the first category written that way.
    """
    for name in exclude_categories or ():
        if TAG_SCOPE_SEPARATOR in name or _tie_with_a_blank_half(name):
            raise ValueError(f"exclude_categories: {name!r} is a tag tied to a category; "
                             "only a whole category can be excluded, so give just the "
                             "category name")


def _check_tied_tags(exclude_tags: tuple[str, ...] | None) -> None:
    """
    Refuse an excluded tag whose tie to a category has a blank half or names no tag.

    A tied tag ("Sports · Basketball") excludes one tag of one category, so it
    is refused when either half is blank, or when its tag half reads "any"
    (to exclude every tag of a category, exclude the category). It is never
    read as a plain tag instead. A tie whose blank half _names has already
    stripped (_tie_with_a_blank_half: the dot alone, a name starting with "· "
    or ending with " ·") is refused the same way; a dot with no space beside it
    ("·Basketball", "Sports·") is part of a plain tag's name. A tied tag whose
    category is excluded too is allowed: it excludes nothing more, so it can
    never widen what trades.

    Args:
        exclude_tags (tuple[str, ...] | None): The excluded tags, validated by
            _names.

    Raises:
        ValueError: Naming the first tied tag that breaks a rule above.
    """
    for name in exclude_tags or ():
        category, tag = split_tag(name)
        if category is None:
            if _tie_with_a_blank_half(name):
                raise ValueError(f"exclude_tags: {name!r} must read "
                                 f"'Category{TAG_SCOPE_SEPARATOR}Tag'")
            continue
        if not category or not tag:
            raise ValueError(f"exclude_tags: {name!r} must read "
                             f"'Category{TAG_SCOPE_SEPARATOR}Tag'")
        if tag.casefold() == "any":
            raise ValueError(f"exclude_tags: {name!r} names no tag; to exclude every tag of "
                             f"{category!r}, exclude the category")


def category_k_band(mid_spread: float | None) -> int | None:
    """
    Return the band of the per-category k table (0 to 4) a mid spread falls in.

    The bands are CATEGORY_K_BAND_WIDTH ($0.20) wide, lowest first: band 0
    holds mid spreads up to $0.20 and band 4 those from $0.80 to $1. A mid
    spread less than PRICE_EPSILON below an edge counts in the band above it,
    so a spread of cent prices never falls below an edge by float noise
    (0.19999999999999998 is band 1, as 0.2 is), and $1 is band 4.

    Args:
        mid_spread (float | None): The later market's mid price minus the
            earlier's, in dollars (time_series_mid_spread).

    Returns:
        int | None: The band, 0 to CATEGORY_K_BAND_COUNT - 1; None for no
            usable spread (None, not finite, or PRICE_EPSILON or less).
    """
    if mid_spread is None or not math.isfinite(mid_spread) or mid_spread <= PRICE_EPSILON:
        return None
    return min(CATEGORY_K_BAND_COUNT - 1,
               int((mid_spread + PRICE_EPSILON) // CATEGORY_K_BAND_WIDTH))


def model_spread_band(mid_spread: float) -> int:
    """
    Return which row of the Models page's "By mid spread" table a pair belongs in.

    The bands split $0 to $1 into MODEL_SPREAD_BAND_COUNT equal parts, lowest
    first. A mid spread on an edge counts in the band above it, and one less
    than PRICE_EPSILON below an edge does too, so cent prices never fall below
    an edge by float noise. $1 is in the last band, and a mid spread below $0
    (the later contract priced under the earlier one) in the first. The
    backtest groups the scored hours with it (backtester._model_views) and the
    page the trades (model_page._band_money), so both mean the same bands.
    Reporting only: no trade reads it.

    Args:
        mid_spread (float): The later market's mid price minus the earlier's,
            in dollars (time_series_mid_spread).

    Returns:
        int: The band, 0 to MODEL_SPREAD_BAND_COUNT - 1.
    """
    band = math.floor((mid_spread + PRICE_EPSILON) * MODEL_SPREAD_BAND_COUNT)
    return min(max(band, 0), MODEL_SPREAD_BAND_COUNT - 1)


def k_band_label(band: int) -> str:
    """
    Write a band of the per-category k table as its lowest and highest mid spread, in dollars.

    The one place the bands' edges are written out: _k_band_text puts "band "
    before it for messages and log lines, and the two pages that show a whole
    table head their band columns with it (the backtest page's Per-category k
    Table section, dashboard._category_k_band_label, and the defaults
    server's confirmation page), so every place names a band alike.

    Args:
        band (int): The band, 0 to CATEGORY_K_BAND_COUNT - 1.

    Returns:
        str: E.g. "0.2-0.4" for band 1, "0-0.2" for band 0 and "0.8-1" for band 4.
    """
    return f"{band * CATEGORY_K_BAND_WIDTH:g}-{(band + 1) * CATEGORY_K_BAND_WIDTH:g}"


def _k_band_text(band: int) -> str:
    """
    Name a band of the per-category k table by its mid spreads, for a message or a log line.

    A refused table's message, a sell warning (rebalance_change_warnings) and
    the log lines that name a pair's k (pair_k_text) all name a band this way.

    Args:
        band (int): The band, 0 to CATEGORY_K_BAND_COUNT - 1.

    Returns:
        str: E.g. "band 0.2-0.4" for band 1.
    """
    return f"band {k_band_label(band)}"


def _table_number(value, name: str, *, at_most: float | None = None) -> float:
    """
    Check one number of a per-category k table: finite, 0 or more, and at most a bound.

    Args:
        value: The number as given; a bool is refused, though Python counts
            it as a number.
        name (str): What the number is, for the message.
        at_most (float | None): The largest value allowed; None for no bound.

    Returns:
        float: The number as a float (-0.0 becomes 0.0, so it always prints
            the same way).

    Raises:
        ValueError: If it is not a real number, is not finite (an int too
            large for a float included), is below 0 or is above at_most.
    """
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ValueError(f"{name} must be a number, got {value!r}")
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite number, got {value!r}") from exc
    if not math.isfinite(number) or number < 0 or (at_most is not None and number > at_most):
        bound = "0 or more" if at_most is None else f"from 0 to {at_most:g}"
        raise ValueError(f"{name} must be a finite number {bound}, got {value!r}")
    return number + 0.0


# Where a cell's k comes from (KCell.source): the cell's own k-hat; its band's
# k, for a category cell with too few candidates; or the k of every candidate,
# for a band that holds none
_K_CELL_SOURCES = ("own", "band", "overall")


@dataclass(frozen=True)
class KCell:
    """
    One cell of the per-category k table: the k its pairs are sized and trimmed at, and where it came from.

    Checked and normalised on construction: count is a whole number, 0 or
    more; measured is None exactly when count is 0, and otherwise a finite
    number, 0 or more; k is a number from 0 to 1; source is "own", "band" or
    "overall"; and an "own" cell's k is its measured k-hat held at 1 at most.
    measured and k are stored as floats and count as an int, so equal cells
    compare and hash alike however they were given.

    Attributes:
        count (int): How many candidates the backtest measured in the cell.
        measured (float | None): Their k-hat before the 0-1 bound; None with no candidates.
        k (float): The k the cell's pairs are sized and trimmed at, in [0, 1].
        source (str): "own" (the cell's k-hat), "band" (too few candidates: the
            band's k) or "overall" (a band with none: every candidate's k).

    Raises:
        ValueError: If a field breaks a rule above, naming it.
    """
    count: int
    measured: float | None
    k: float
    source: str

    def __post_init__(self) -> None:
        """
        Check every field and normalise it in place (the object is frozen).

        Raises:
            ValueError: If a field breaks a rule of the class's description.
        """
        count = self.count
        if isinstance(count, bool) or not isinstance(count, numbers.Integral) or count < 0:
            raise ValueError(f"count must be a whole number, 0 or more, got {count!r}")
        object.__setattr__(self, "count", int(count))
        if (self.measured is None) != (self.count == 0):
            raise ValueError("measured must be None exactly when the cell holds no "
                             f"candidates, got count {self.count} with measured "
                             f"{self.measured!r}")
        if self.measured is not None:
            object.__setattr__(self, "measured", _table_number(self.measured, "measured"))
        object.__setattr__(self, "k", _table_number(self.k, "k", at_most=1.0))
        if not isinstance(self.source, str) or self.source not in _K_CELL_SOURCES:
            raise ValueError(f"source must be one of {', '.join(_K_CELL_SOURCES)}, "
                             f"got {self.source!r}")
        # A cell that uses its own k-hat uses exactly that, held at 1 at most
        if self.source == "own" and (self.measured is None
                                     or self.k != min(1.0, self.measured)):
            raise ValueError("an own cell's k must be its measured k-hat held at 1 at most, "
                             f"got k {self.k!r} with measured {self.measured!r}")


class KTableTooLarge(ValueError):
    """
    KTable's refusal of a table whose compact JSON (k_table_text) is over K_TABLE_MAX_BYTES.

    KTable checks the size last, once every other rule holds, and raises this
    for that rule alone, so code that builds a table from measurements can
    tell a table too large to keep from one built wrong: the backtest's table
    builder (backtester._category_k_table) builds no table and logs why on
    this refusal, and stops on any other. It is a ValueError, so every caller
    that stops on a bad table stops on this one too.
    """


@dataclass(frozen=True, repr=False)
class KTable:
    """
    Per-category k: one k per Kalshi category in each mid-spread band, measured by the backtest.

    Frozen and built of tuples, so a LiveSettings holding one stays hashable
    and compares by value. Checked and normalised on construction:
    - overall is an "own" cell with at least one candidate;
    - bands holds CATEGORY_K_BAND_COUNT cells, lowest band first, each "own"
      when it holds candidates and "overall" (at the overall k) when it
      holds none;
    - each category's name is a printable string that is not blank, with no
      spaces around it and never two spaces in a row (check_filter_name, the
      rule the excluded categories' names follow, so a name prints on a page
      as itself), no name appears twice, and the rows are stored sorted by
      name;
    - each category holds CATEGORY_K_BAND_COUNT cells, each "own" when it
      holds at least one candidate and at least min_count of them, and
      otherwise "band" (at its band's k);
    - min_count is a finite number, 0 or more, and built_from one printable
      line;
    - the table's compact JSON (k_table_text) is at most K_TABLE_MAX_BYTES,
      so every table there is can be read back through load_k_table_json.
    Its repr names it by its digest rather than printing every cell, so a
    message that shows a LiveSettings stays one short line.

    Attributes:
        cells (tuple[tuple[str, tuple[KCell, ...]], ...]): Each category the
            backtest saw, sorted by name, with one cell per band, lowest first.
        bands (tuple[KCell, ...]): Each band over every candidate (a series the
            listing lacks included): the k a pair is sized and trimmed at in
            a cell with too few candidates, or in a category the table lacks.
        overall (KCell): Every candidate: the k a pair is sized and trimmed
            at in a band with none.
        min_count (float): The 30th percentile of the non-empty cells' counts
            (CATEGORY_K_MIN_COUNT_PERCENTILE); 0 when no category cell holds
            any.
        built_from (str): What the backtest measured it on, one printable line.

    Raises:
        KTableTooLarge: If every other rule holds but the table's compact JSON
            is over K_TABLE_MAX_BYTES (a ValueError).
        ValueError: If any other part breaks a rule above, naming the first one.
    """
    cells: tuple[tuple[str, tuple[KCell, ...]], ...]
    bands: tuple[KCell, ...]
    overall: KCell
    min_count: float
    built_from: str

    def __post_init__(self) -> None:
        """
        Check every part of the table and normalise it in place (the object is frozen).

        Raises:
            KTableTooLarge: If every other rule holds but the table's compact
                JSON is over K_TABLE_MAX_BYTES (a ValueError).
            ValueError: If any other part breaks a rule of the class's description.
        """
        overall = self.overall
        if not isinstance(overall, KCell) or overall.source != "own" or overall.count < 1:
            raise ValueError("overall must be an own cell measured on at least one "
                             f"candidate, got {overall!r}")
        bands = _k_row(self.bands, "bands")
        for band, cell in enumerate(bands):
            # A band with candidates uses their k-hat; a band with none, every candidate's
            if cell.source == "band" or (cell.source == "overall") != (cell.count == 0):
                raise ValueError(f"bands, {_k_band_text(band)}: a band's cell must be own "
                                 f"with candidates and overall without, got {cell!r}")
            if cell.source == "overall" and cell.k != overall.k:
                raise ValueError(f"bands, {_k_band_text(band)}: an overall cell's k must be "
                                 f"the overall k {overall.k!r}, got {cell.k!r}")
        min_count = _table_number(self.min_count, "min_count")
        if not isinstance(self.cells, (tuple, list)):
            raise ValueError(f"cells must be a tuple of (name, cells) rows, got {self.cells!r}")
        rows = []
        for item in self.cells:
            if not isinstance(item, (tuple, list)) or len(item) != 2:
                raise ValueError(f"each row of cells must be (name, cells), got {item!r}")
            name, row = item
            if not isinstance(name, str) or not name.strip() or not name.isprintable():
                raise ValueError(f"a category's name must be printable text, got {name!r}")
            # No spaces around it and never two in a row, as an excluded
            # category's name: a lookup matches names exactly, so "Politics "
            # would be a second category beside "Politics"
            check_filter_name(name, "a category's name")
            row = _k_row(row, f"{name!r}")
            for band, cell in enumerate(row):
                # A cell uses its own k-hat only with enough candidates
                own = cell.count >= 1 and cell.count >= min_count
                if cell.source != ("own" if own else "band"):
                    raise ValueError(
                        f"{name!r}, {_k_band_text(band)}: a cell with {cell.count} "
                        f"candidates (at least {min_count:g} use their own k-hat) must be "
                        f"{'own' if own else 'band'}, got {cell.source!r}")
                if cell.source == "band" and cell.k != bands[band].k:
                    raise ValueError(f"{name!r}, {_k_band_text(band)}: a band cell's k must "
                                     f"be its band's k {bands[band].k!r}, got {cell.k!r}")
            rows.append((name, row))
        seen: set[str] = set()
        for name, _ in rows:
            if name in seen:
                raise ValueError(f"the category {name!r} is given twice")
            seen.add(name)
        if not isinstance(self.built_from, str) or not self.built_from.strip() \
                or not self.built_from.isprintable():
            raise ValueError(f"built_from must be one printable line, got {self.built_from!r}")
        object.__setattr__(self, "cells", tuple(sorted(rows, key=lambda row: row[0])))
        object.__setattr__(self, "bands", bands)
        object.__setattr__(self, "min_count", min_count)
        # The size last, once every other rule holds, and with its own
        # refusal, so a table too large to keep is told apart from one built wrong
        size = len(k_table_text(self))
        if size > K_TABLE_MAX_BYTES:
            raise KTableTooLarge(f"the table's JSON is {size} bytes, over the "
                                 f"{K_TABLE_MAX_BYTES}-byte limit (K_TABLE_MAX_BYTES)")

    def __repr__(self) -> str:
        """
        Name the table by its digest, its count of categories and where it came from.

        Returns:
            str: E.g. "KTable(3f9a1c2b5d6e7f80, 9 categories, built from ...)".
        """
        count = len(self.cells)
        return (f"KTable({self.digest}, {count} {'category' if count == 1 else 'categories'}, "
                f"built from {self.built_from!r})")

    def lookup(self, category: str | None, mid_spread: float | None) -> KCell | None:
        """
        Return the cell a pair of this category and mid spread reads its k from.

        The category's own cell in the band of the mid spread; for a category
        the table lacks, that band's cell (every category together).

        Args:
            category (str | None): The pair's Kalshi category, matched
                exactly; None when it has none.
            mid_spread (float | None): The pair's mid spread, in dollars
                (time_series_mid_spread).

        Returns:
            KCell | None: The cell; None with no category or no band
                (category_k_band).
        """
        band = category_k_band(mid_spread)
        if band is None or not isinstance(category, str):
            return None
        row = next((cells for name, cells in self.cells if name == category), None)
        return self.bands[band] if row is None else row[band]

    @property
    def smallest_k(self) -> float:
        """
        Return the lowest k any pair could be sized or trimmed at from the table.

        Every category cell and every band's cell (what a category the table
        lacks gets); the overall cell is reached only through a band's cell.
        max_kelly_fraction bounds enrichment's depth with it, so no pair's
        book is read too shallow for its own k.

        Returns:
            float: The lowest k, in [0, 1].
        """
        return min(cell.k for cell in self._reachable_cells())

    @property
    def largest_k(self) -> float:
        """
        Return the highest k any pair could get from the table.

        Returns:
            float: The highest k, in [0, 1], over the cells smallest_k reads.
        """
        return max(cell.k for cell in self._reachable_cells())

    @property
    def digest(self) -> str:
        """
        Return the start of the SHA-256 of the table's compact JSON (k_table_text), in hex.

        It is the first K_TABLE_DIGEST_HEX_DIGITS (16) hex digits. Equal
        tables give the same digest, and any change to a count, a k, a name
        or the line it was built from gives another.

        Returns:
            str: K_TABLE_DIGEST_HEX_DIGITS (16) lowercase hex digits.
        """
        return hashlib.sha256(
            k_table_text(self).encode("ascii")).hexdigest()[:K_TABLE_DIGEST_HEX_DIGITS]

    def _reachable_cells(self) -> list[KCell]:
        """
        List the cells a lookup can return: every category's and every band's.

        Returns:
            list[KCell]: The cells, categories first.
        """
        return [cell for _, row in self.cells for cell in row] + list(self.bands)


def _k_row(row, where: str) -> tuple[KCell, ...]:
    """
    Check one row of the per-category k table: a cell for each band.

    Args:
        row: The row as given (a tuple or a list).
        where (str): Which row it is ("bands" or a category's name), for the message.

    Returns:
        tuple[KCell, ...]: The row as a tuple.

    Raises:
        ValueError: If it is not a tuple or list of CATEGORY_K_BAND_COUNT KCells.
    """
    if not isinstance(row, (tuple, list)) or len(row) != CATEGORY_K_BAND_COUNT \
            or not all(isinstance(cell, KCell) for cell in row):
        raise ValueError(f"{where} must hold {CATEGORY_K_BAND_COUNT} cells, one per band, "
                         f"got {row!r}")
    return tuple(row)


# The keys of a k table's JSON object and of each cell's, in the order
# k_table_to_json writes them
_K_TABLE_KEYS = ("format", "built_from", "min_count", "overall", "bands", "cells")
_K_CELL_KEYS = ("count", "measured", "k", "source")


def _k_cell_json(cell: KCell) -> dict:
    """
    Write one cell of a per-category k table as a JSON object.

    Args:
        cell (KCell): The cell.

    Returns:
        dict: Its count, measured, k and source.
    """
    return {"count": cell.count, "measured": cell.measured, "k": cell.k, "source": cell.source}


def k_table_to_json(table: KTable) -> dict:
    """
    Write a per-category k table as a JSON object: how it is saved and passed on.

    The saved live defaults hold the table in this shape (live_toggle_values),
    and k_table_from_json reads it back as an equal table. The object holds
    "format" (K_TABLE_FORMAT), "built_from", "min_count", "overall" (a cell),
    "bands" (a list of a cell per band, lowest first) and "cells" (each
    category's name, in name order, mapped to its list of a cell per band);
    each cell holds "count", "measured", "k" and "source".

    Args:
        table (KTable): The table.

    Returns:
        dict: The object, which json.dumps writes as it is.
    """
    return {
        "format": K_TABLE_FORMAT,
        "built_from": table.built_from,
        "min_count": table.min_count,
        "overall": _k_cell_json(table.overall),
        "bands": [_k_cell_json(cell) for cell in table.bands],
        "cells": {name: [_k_cell_json(cell) for cell in row] for name, row in table.cells},
    }


def k_table_text(table: KTable) -> str:
    """
    Write a per-category k table as one line of compact JSON, keys sorted, ASCII only.

    The table's one text: its digest (KTable.digest) hashes it, and KTable
    refuses a table whose text is over K_TABLE_MAX_BYTES, so
    load_k_table_json reads every table back from this text.

    Args:
        table (KTable): The table.

    Returns:
        str: k_table_to_json's object as JSON, with no spaces.
    """
    return json.dumps(k_table_to_json(table), sort_keys=True, separators=(",", ":"),
                      allow_nan=False)


def _json_kind(value) -> str:
    """
    Say what kind of JSON value json.loads read, for a refusal's message.

    Args:
        value: The value.

    Returns:
        str: "an object", "a list", "a string", "true or false", "null" or "a number".
    """
    if isinstance(value, dict):
        return "an object"
    if isinstance(value, list):
        return "a list"
    if isinstance(value, str):
        return "a string"
    if isinstance(value, bool):
        return "true or false"
    return "null" if value is None else "a number"


def _exact_keys(obj: dict, keys: tuple[str, ...], where: str) -> None:
    """
    Refuse a JSON object (of a per-category k table, or a model pin) that lacks a key or holds another.

    Args:
        obj (dict): The object.
        keys (tuple[str, ...]): Exactly the keys it must hold.
        where (str): Which object it is, for the message.

    Raises:
        ValueError: Naming the first key missing, or else the first unknown key.
    """
    missing = [key for key in keys if key not in obj]
    if missing:
        raise ValueError(f'{where} lacks "{missing[0]}"')
    unknown = sorted(set(obj) - set(keys))
    if unknown:
        raise ValueError(f"{where} holds an unknown key {unknown[0]!r}")


def _k_cell_from_json(value, where: str) -> KCell:
    """
    Read one cell of a per-category k table from its JSON object.

    Args:
        value: The cell as json.loads read it.
        where (str): Which cell it is, for the message.

    Returns:
        KCell: The cell.

    Raises:
        ValueError: If it is not an object with exactly the cell's keys, a
            count is not a whole number, measured is neither a number nor
            null, k is not a number or source is not a string (each named),
            or KCell refuses it.
    """
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be an object, got {_json_kind(value)}")
    _exact_keys(value, _K_CELL_KEYS, where)
    count, measured, k, source = (value[key] for key in _K_CELL_KEYS)
    # type() refuses a JSON true or false, which Python counts as a number
    if type(count) is not int:
        raise ValueError(f'{where}: "count" must be a whole number, got {count!r}')
    if measured is not None and type(measured) not in (int, float):
        raise ValueError(f'{where}: "measured" must be a number or null, got {measured!r}')
    if type(k) not in (int, float):
        raise ValueError(f'{where}: "k" must be a number, got {k!r}')
    if not isinstance(source, str):
        raise ValueError(f'{where}: "source" must be a string, got {source!r}')
    try:
        return KCell(count=count, measured=measured, k=k, source=source)
    except ValueError as exc:
        raise ValueError(f"{where}: {exc}") from exc


def _k_table_from_json(obj) -> KTable:
    """
    Read a per-category k table from its JSON object, naming the first problem (k_table_from_json).

    Args:
        obj: The table as json.loads read it.

    Returns:
        KTable: The table.

    Raises:
        ValueError: Naming the first problem with its shape, its types or its values.
    """
    if not isinstance(obj, dict):
        raise ValueError(f"a k table must be an object, got {_json_kind(obj)}")
    _exact_keys(obj, _K_TABLE_KEYS, "the k table")
    if obj["format"] != K_TABLE_FORMAT:
        raise ValueError(f'the k table\'s "format" must be {K_TABLE_FORMAT!r}, '
                         f'got {obj["format"]!r}')
    if not isinstance(obj["built_from"], str):
        raise ValueError(f'the k table\'s "built_from" must be a string, '
                         f'got {obj["built_from"]!r}')
    if type(obj["min_count"]) not in (int, float):
        raise ValueError(f'the k table\'s "min_count" must be a number, '
                         f'got {obj["min_count"]!r}')
    bands, cells = obj["bands"], obj["cells"]
    if not isinstance(bands, list) or len(bands) != CATEGORY_K_BAND_COUNT:
        raise ValueError(f'the k table\'s "bands" must be a list of {CATEGORY_K_BAND_COUNT} '
                         f"cells, got {_json_kind(bands)}"
                         + (f" of {len(bands)}" if isinstance(bands, list) else ""))
    if not isinstance(cells, dict):
        raise ValueError(f'the k table\'s "cells" must be an object, got {_json_kind(cells)}')
    rows = []
    for name, row in cells.items():
        if not isinstance(row, list) or len(row) != CATEGORY_K_BAND_COUNT:
            raise ValueError(f'the k table\'s "cells" {name!r} must be a list of '
                             f"{CATEGORY_K_BAND_COUNT} cells, got {_json_kind(row)}"
                             + (f" of {len(row)}" if isinstance(row, list) else ""))
        rows.append((name, tuple(_k_cell_from_json(cell, f"{name!r}, {_k_band_text(band)}")
                                 for band, cell in enumerate(row))))
    return KTable(
        cells=tuple(rows),
        bands=tuple(_k_cell_from_json(cell, f"bands, {_k_band_text(band)}")
                    for band, cell in enumerate(bands)),
        overall=_k_cell_from_json(obj["overall"], "overall"),
        min_count=obj["min_count"],
        built_from=obj["built_from"],
    )


def k_table_from_json(obj) -> KTable:
    """
    Read a per-category k table from its JSON object (k_table_to_json's shape), or refuse it.

    The one reader of a table already parsed: the saved live defaults go
    straight through it (_settings_from_toggles), and load_k_table_json
    parses text into it. It checks the format tag, that every object holds
    exactly its keys, every list its length, and every value its JSON type
    (a JSON true or false is never a number), then KTable and KCell check
    the values. Whatever slips past those checks (a KeyError, IndexError,
    AttributeError or TypeError) is refused too, so a damaged table can only
    ever be a refusal.

    Args:
        obj: The table as json.loads read it.

    Returns:
        KTable: The table, equal to the one k_table_to_json wrote.

    Raises:
        ValueError: Naming the first problem.
    """
    try:
        return _k_table_from_json(obj)
    except (KeyError, IndexError, AttributeError, TypeError) as exc:
        raise ValueError(f"the k table cannot be read ({type(exc).__name__}: {exc})") from exc


def load_k_table_json(text: str) -> KTable:
    """
    Read a per-category k table from its JSON text, or refuse it: the one strict loader of table text.

    Refuses text over K_TABLE_MAX_BYTES (as UTF-8) before parsing it, then
    parses it with the same guards as the saved live defaults: a key given
    twice is refused (_unique_keys, the saved file's own guard), and so are
    NaN, Infinity and -Infinity (_no_table_constant, which refuses what the
    saved file's _no_constant refuses, in words that name a table). Text
    nested too deeply to parse is refused rather than crashing. The parsed
    object goes through k_table_from_json.

    Args:
        text (str): The JSON text, e.g. k_table_text's.

    Returns:
        KTable: The table.

    Raises:
        ValueError: If the text is not a str, cannot be written as UTF-8, is
            over K_TABLE_MAX_BYTES, is not JSON (json.JSONDecodeError is a
            ValueError), breaks a guard above, or k_table_from_json refuses
            what it holds.
    """
    if not isinstance(text, str):
        raise ValueError(f"a k table must be given as JSON text, got {type(text).__name__}")
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValueError(f"the k table's text is not valid Unicode ({exc})") from exc
    if size > K_TABLE_MAX_BYTES:
        raise ValueError(f"the k table's text is {size} bytes, over the {K_TABLE_MAX_BYTES}-byte "
                         "limit (K_TABLE_MAX_BYTES)")
    try:
        obj = json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_no_table_constant)
    except RecursionError as exc:
        raise ValueError("the k table's text is nested too deeply to read") from exc
    return k_table_from_json(obj)


def read_k_table_file() -> KTable | None:
    """
    Read the backtest's latest per-category k table (K_TABLE_FILE), or None when there is none.

    The backtest page writes the table it shows beside itself
    (dashboard._write_k_table, K_TABLE_FILENAME in PROJECT_ROOT). Its one
    reader is the defaults server's Trading tab, which offers that table on
    its Per-category k menu and reads it again whenever a proposal names a
    table by its digest that the saved live defaults do not hold. No live
    run reads it.

    Read as strictly as the saved live defaults (read_saved_live_defaults):
    the file is opened without waiting, so a FIFO (named pipe) at the path is
    refused at once instead of holding the server, which answers one request
    at a time; only a regular file is read (a link to one is followed, a link
    to nothing is refused); at most K_TABLE_MAX_BYTES + 1 bytes are read, so
    a longer file is refused unread past that; and the text goes through
    load_k_table_json, which refuses a key given twice, NaN, Infinity and
    anything KTable refuses.

    Returns:
        KTable | None: The table; None when nothing is at the path (the
            backtest has written no table there yet, or removed it).

    Raises:
        ValueError: Something is at the path but cannot be used: a
            directory, FIFO or other file that is not a regular one, a link
            to a file that does not exist, a file that cannot be read, one
            over K_TABLE_MAX_BYTES, one that is not UTF-8, or one
            load_k_table_json refuses. The message starts with the file's
            path.
    """
    data = _read_table_bytes(K_TABLE_FILE, K_TABLE_MAX_BYTES, "the k table's text",
                             "K_TABLE_MAX_BYTES")
    if data is None:
        return None
    try:
        # A UnicodeDecodeError is a ValueError too
        return load_k_table_json(data.decode("utf-8"))
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError(f"{K_TABLE_FILE}: {exc}") from exc


def _read_table_bytes(path: Path, most: int, text: str, limit_name: str) -> bytes | None:
    """
    Read one small table file the backtest wrote, or None when nothing is at the path.

    The reading read_k_table_file's description promises, shared by every such
    file: opened without waiting, only a regular file (a link to one is
    followed), and never more than one byte past the limit.

    Args:
        path (Path): The file.
        most (int): The most bytes it may hold.
        text (str): What the file holds, for the refusal of a longer one.
        limit_name (str): The limit's constant, for the same refusal.

    Returns:
        bytes | None: The file's bytes; None when nothing is at the path.

    Raises:
        ValueError: Something is at the path but cannot be used, or is over
            the limit. The message starts with the path.
    """
    try:
        # O_NONBLOCK: a FIFO at the path opens at once instead of waiting for a
        # writer, and is refused below; a regular file reads as usual
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError as exc:
        # A link whose target does not exist is something at the path, so it
        # is refused rather than read as "no table yet"
        if os.path.islink(path):
            raise ValueError(
                f"{path}: cannot be read (a link to a file that does not exist)") from exc
        return None
    except OSError as exc:
        raise ValueError(f"{path}: cannot be read ({exc})") from exc
    try:
        # A directory, FIFO or device at the path is not a table file
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"{path}: cannot be read (not a regular file)")
        with os.fdopen(fd, "rb") as handle:
            # The file object now owns the descriptor and closes it
            fd = None
            data = handle.read(most + 1)
    except OSError as exc:
        raise ValueError(f"{path}: cannot be read ({exc})") from exc
    finally:
        if fd is not None:
            os.close(fd)
    # Checked on the bytes, before decoding: a file cut off in the middle of a
    # character must be refused for its length, not for its spelling
    if len(data) > most:
        raise ValueError(f"{path}: {text} is over the {most}-byte limit ({limit_name})")
    return data


# ── K by days: the table and its rules ────────────────────────────────────────

# Where a group's k comes from (KDaysGroup.source): the group's own measured k,
# or the k of all pairs together
_K_DAYS_SOURCES = ("own", "all")


def gap_group_label(days: tuple[int, int]) -> str:
    """
    Write a group of days between two deadlines the one way every page and log line does.

    Args:
        days (tuple[int, int]): The group's first and last day count (DEADLINE_GAP_GROUPS).

    Returns:
        str: E.g. "0-7 days".
    """
    return f"{days[0]}-{days[1]} days"


@dataclass(frozen=True)
class KDaysGroup:
    """
    One measured k of a K by days table: a group of days, or all pairs together.

    Checked and normalised on construction, so equal ones compare and hash
    alike however their numbers were given. How a group's k follows from its
    pairs is checked by KByDays, which knows the fewest pairs a group needs.

    Attributes:
        pairs (int): How many settled pairs it was measured on, 0 or more.
        events (int): How many events those pairs came from: 1 to `pairs`, or
            0 with no pairs. Few events behind many pairs means the pairs
            tend to win or lose together, so the k is less certain.
        measured (float | None): The measured k before the 0-1 limit: the
            share of the pairs that lost, divided by their average mid
            spread. None exactly when there are no pairs.
        k (float): The k used, above 0 and at most 1.
        source (str): "own" (its own measured k) or "all" (the k of all pairs
            together).

    Raises:
        ValueError: If a field breaks a rule above, naming it.
    """
    pairs: int
    events: int
    measured: float | None
    k: float
    source: str

    def __post_init__(self) -> None:
        """
        Check every field and normalise it in place (the object is frozen).

        Raises:
            ValueError: If a field breaks a rule of the class's description.
        """
        for name in ("pairs", "events"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, numbers.Integral) or value < 0:
                raise ValueError(f"{name} must be a whole number, 0 or more, got {value!r}")
            object.__setattr__(self, name, int(value))
        if not min(1, self.pairs) <= self.events <= self.pairs:
            raise ValueError(f"events must be from 1 to the {self.pairs} pairs, or 0 with none, "
                             f"got {self.events}")
        if (self.measured is None) != (self.pairs == 0):
            raise ValueError("measured must be None exactly when there are no pairs, got pairs "
                             f"{self.pairs} with measured {self.measured!r}")
        if self.measured is not None:
            object.__setattr__(self, "measured", _table_number(self.measured, "measured"))
        object.__setattr__(self, "k", _table_number(self.k, "k", at_most=1.0))
        if self.k <= 0.0:
            # At a k of 0 every pair would be priced as one that cannot lose
            raise ValueError(f"k must be above 0, got {self.k!r}")
        if not isinstance(self.source, str) or self.source not in _K_DAYS_SOURCES:
            raise ValueError(f"source must be one of {', '.join(_K_DAYS_SOURCES)}, "
                             f"got {self.source!r}")
        if self.source == "own" and (not self.measured or self.k != min(1.0, self.measured)):
            raise ValueError("an own k must be the measured one held at 1 at most, "
                             f"got k {self.k!r} with measured {self.measured!r}")


@dataclass(frozen=True)
class KDaysRules:
    """
    The rules the pairs behind a K by days table fit: which pairs could be bought.

    A k holds only for the kind of pair it was measured on, so LiveSettings
    refuses the table under any other value of the first five, which are
    LiveSettings toggles of the same names. The sixth is a constant of this
    file, checked only when a table is saved, so that changing it stops no
    scheduled run. The size cap, rebalancing and the run's own k move no pair
    in or out, so they are not rules here.

    Attributes:
        tier_floors (bool): Whether the smallest gaps by days apart applied.
        spread_band (tuple[float, float]): The smallest and largest gap.
        buy_min_days_to_close (int | None): "Skip if closing within"; None is off.
        exclude_categories (tuple[str, ...] | None): Categories left out.
        exclude_tags (tuple[str, ...] | None): Tags left out.
        same_event_ladders (bool): Whether two deadlines on one event could
            pair (TIME_SERIES_SAME_EVENT_LADDERS).

    Raises:
        ValueError: If a value is not one LiveSettings takes.
    """
    tier_floors: bool
    spread_band: tuple[float, float]
    buy_min_days_to_close: int | None
    exclude_categories: tuple[str, ...] | None
    exclude_tags: tuple[str, ...] | None
    same_event_ladders: bool

    def __post_init__(self) -> None:
        """
        Check the values as LiveSettings checks a run's, and store them as it does.

        Raises:
            ValueError: If LiveSettings refuses one, or same_event_ladders is not a bool.
        """
        # The settings' own checks and normal forms, so a rule and the setting
        # it is compared with are always written the same way; k and the cap
        # are no rules here, so any valid pair of them does
        checked = LiveSettings(interval_discount=1.0, size_cap=1.0,
                               **{name: getattr(self, name) for name in _K_DAYS_RULE_TOGGLES})
        for name in _K_DAYS_RULE_TOGGLES:
            object.__setattr__(self, name, getattr(checked, name))
        if type(self.same_event_ladders) is not bool:
            raise ValueError("same_event_ladders must be True or False, "
                             f"got {self.same_event_ladders!r}")

    def broken_by(self, other: "LiveSettings") -> list[str]:
        """
        Name every rule some live settings do not share with these.

        Args:
            other (LiveSettings): The settings compared: a run's, or ones a
                page proposes.

        Returns:
            list[str]: One phrase per difference, e.g. "spread band 0.2-0.8,
                not 0-1" (the rule's value, then the settings'); empty when
                every pair the settings could buy is of the measured kind.
                Excluded names count as the same in any order and any case,
                as the filter reads them.
        """
        out = []
        for name in _K_DAYS_RULE_TOGGLES:
            mine, theirs = getattr(self, name), getattr(other, name)
            if name in ("exclude_categories", "exclude_tags"):
                same = _folded_names(mine) == _folded_names(theirs)
            else:
                same = mine == theirs
            if not same:
                label = next(label for label, field_name, _ in _LIVE_SETTING_FIELDS
                             if field_name == name)
                out.append(f"{label} {live_setting_text(name, mine)}, "
                           f"not {live_setting_text(name, theirs)}")
        return out


# The live toggles that decide which pairs can be bought, in the order KDaysRules
# holds them
_K_DAYS_RULE_TOGGLES = ("tier_floors", "spread_band", "buy_min_days_to_close",
                        "exclude_categories", "exclude_tags")


def _folded_names(names: tuple[str, ...] | None) -> frozenset[str]:
    """
    The excluded names as the trade filter compares them: in any order, ignoring case.

    Args:
        names (tuple[str, ...] | None): Excluded categories or tags; None for none.

    Returns:
        frozenset[str]: The names, case-folded.
    """
    return frozenset(name.casefold() for name in names or ())


class KByDaysTooLarge(ValueError):
    """
    KByDays' refusal of a table whose compact JSON (k_by_days_text) is over K_BY_DAYS_MAX_BYTES.

    The table keeps the name of every category and tag its rules exclude, so
    hundreds of long names pass the limit. KByDays checks the size last and
    raises this for that rule alone, so the backtest can say that such values
    were not measured and go on, and still stop on a table built wrong.
    """


@dataclass(frozen=True, repr=False)
class KByDays:
    """
    K by days: one k for each group of days between a pair's two deadlines, measured by the backtest.

    The backtest builds it (backtester._k_by_days_table) from settled pairs
    that fit the saved live rules, and pair_interval_discount reads a pair's k
    from it. Every rule below is checked on construction, so a table that
    exists is a sound one: a damaged file is refused when it is read.

    Attributes:
        groups (tuple[KDaysGroup, ...]): One per DEADLINE_GAP_GROUPS, in its
            order. A group uses its own k with at least min_pairs pairs and
            one that lost; otherwise the k of all pairs.
        overall (KDaysGroup): All pairs together, always "own": at least one
            of them lost. Its pairs are the groups' added up.
        min_pairs (int): The fewest pairs a group needed for its own k when
            the table was built (K_BY_DAYS_MIN_GROUP_PAIRS then).
        rules (KDaysRules): The rules the pairs were found under.
        built_from (str): One printable line saying which pairs it was built from.

    Raises:
        KByDaysTooLarge: If every other rule holds but its compact JSON
            (k_by_days_text) is over K_BY_DAYS_MAX_BYTES (a ValueError).
        ValueError: If a rule above does not hold.
    """
    groups: tuple[KDaysGroup, ...]
    overall: KDaysGroup
    min_pairs: int
    rules: KDaysRules
    built_from: str

    def __post_init__(self) -> None:
        """
        Check the whole table (the object is frozen).

        Raises:
            KByDaysTooLarge: If every other rule holds but the compact JSON is
                over K_BY_DAYS_MAX_BYTES (a ValueError).
            ValueError: If a rule of the class's description does not hold.
        """
        overall = self.overall
        if not isinstance(overall, KDaysGroup) or overall.source != "own":
            raise ValueError("overall must be measured on pairs of which at least one lost, "
                             f"got {overall!r}")
        if (isinstance(self.min_pairs, bool) or not isinstance(self.min_pairs, numbers.Integral)
                or self.min_pairs < 1):
            raise ValueError(f"min_pairs must be a whole number, 1 or more, got {self.min_pairs!r}")
        object.__setattr__(self, "min_pairs", int(self.min_pairs))
        groups = self.groups
        if (not isinstance(groups, (tuple, list)) or len(groups) != len(DEADLINE_GAP_GROUPS)
                or not all(isinstance(group, KDaysGroup) for group in groups)):
            raise ValueError(f"groups must hold {len(DEADLINE_GAP_GROUPS)} groups, got {groups!r}")
        object.__setattr__(self, "groups", tuple(groups))
        for days, group in zip(DEADLINE_GAP_GROUPS, self.groups, strict=True):
            own = group.pairs >= self.min_pairs and bool(group.measured)
            if group.source != ("own" if own else "all"):
                raise ValueError(f"{gap_group_label(days)}: a group of {group.pairs} pairs with "
                                 f"measured {group.measured!r} (at least {self.min_pairs} pairs "
                                 "and one that lost use their own k) must be "
                                 f"{'own' if own else 'all'}, got {group.source!r}")
            if not own and group.k != overall.k:
                raise ValueError(f"{gap_group_label(days)}: its k must be the k of all pairs "
                                 f"{overall.k!r}, got {group.k!r}")
        if sum(group.pairs for group in self.groups) != overall.pairs:
            raise ValueError(f"the groups' pairs must add up to the {overall.pairs} pairs of all")
        if not (max(group.events for group in self.groups) <= overall.events
                <= sum(group.events for group in self.groups)):
            raise ValueError(f"the {overall.events} events of all pairs do not fit the groups'")
        if not isinstance(self.rules, KDaysRules):
            raise ValueError(f"rules must be the rules it was measured under, got {self.rules!r}")
        if not isinstance(self.built_from, str) or not self.built_from.strip() \
                or not self.built_from.isprintable():
            raise ValueError(f"built_from must be one printable line, got {self.built_from!r}")
        # The size last, once the table is known to be sound
        size = len(k_by_days_text(self))
        if size > K_BY_DAYS_MAX_BYTES:
            raise KByDaysTooLarge(f"the K by days table's JSON is {size} bytes, over the "
                                  f"{K_BY_DAYS_MAX_BYTES}-byte limit (K_BY_DAYS_MAX_BYTES)")

    def __repr__(self) -> str:
        """
        Write the table as its name and three values, for log lines and error messages.

        Returns:
            str: E.g. "KByDays(0123456789abcdef, 0-7 days 0.450, ...)".
        """
        return f"KByDays({self.digest}, {k_by_days_values_text(self)})"

    def lookup(self, gap_days: int | None) -> KDaysGroup | None:
        """
        The group a pair's days between deadlines fall in.

        Args:
            gap_days (int | None): Whole days between the pair's two
                deadlines (scanner.known_gap_days); None when they cannot be read.

        Returns:
            KDaysGroup | None: The group; None for days that cannot be read
                (None, or anything but an int), below 0, or above every group.
        """
        if type(gap_days) is not int:
            return None
        return next((group for (first, last), group
                     in zip(DEADLINE_GAP_GROUPS, self.groups, strict=True)
                     if first <= gap_days <= last), None)

    @property
    def smallest_k(self) -> float:
        """
        The smallest k any pair can be given: the one that allows the largest bet.

        Returns:
            float: Above 0, at most 1.
        """
        return min(group.k for group in self.groups)

    @property
    def digest(self) -> str:
        """
        A short name for exactly this table: the start of the SHA-256 of its compact JSON.

        Returns:
            str: K_TABLE_DIGEST_HEX_DIGITS lower-case hex digits.
        """
        return hashlib.sha256(
            k_by_days_text(self).encode("ascii")).hexdigest()[:K_TABLE_DIGEST_HEX_DIGITS]


def k_by_days_values_text(table: KByDays) -> str:
    """
    Write a K by days table's three values on one line, for log lines, messages and menus.

    Args:
        table (KByDays): The table.

    Returns:
        str: E.g. "0-7 days 0.450, 8-15 days 0.900, 16-31 days 0.900": three
            decimals, so a k that is nearly 1 does not read as 1.
    """
    return ", ".join(f"{gap_group_label(days)} {group.k:.3f}"
                     for days, group in zip(DEADLINE_GAP_GROUPS, table.groups, strict=True))


# The keys of a K by days table's JSON object, of one group in it and of its
# rules; k_by_days_from_json takes exactly these. A group also names its days,
# so a table measured in other groups is refused rather than misread
_K_BY_DAYS_KEYS = ("format", "built_from", "min_pairs", "rules", "all", "groups")
_K_DAYS_GROUP_KEYS = ("pairs", "events", "measured", "k", "source")
_K_DAYS_RULE_KEYS = (*_K_DAYS_RULE_TOGGLES, "same_event_ladders")


def k_by_days_to_json(table: KByDays) -> dict:
    """
    A K by days table as a plain JSON object, which k_by_days_from_json reads back.

    Args:
        table (KByDays): The table.

    Returns:
        dict: Its format tag, what it was built from, the fewest pairs, the
            rules, the k of all pairs and the groups with their days.
    """
    def group_json(group: KDaysGroup) -> dict:
        """
        One measured k as a JSON object.

        Args:
            group (KDaysGroup): The group, or all pairs together.

        Returns:
            dict: Its five values.
        """
        return {name: getattr(group, name) for name in _K_DAYS_GROUP_KEYS}

    return {
        "format": K_BY_DAYS_FORMAT,
        "built_from": table.built_from,
        "min_pairs": table.min_pairs,
        # JSON has no tuples
        "rules": {name: list(value) if isinstance(value, tuple) else value
                  for name in _K_DAYS_RULE_KEYS
                  for value in (getattr(table.rules, name),)},
        "all": group_json(table.overall),
        "groups": [{"days": list(days), **group_json(group)}
                   for days, group in zip(DEADLINE_GAP_GROUPS, table.groups, strict=True)],
    }


def k_by_days_text(table: KByDays) -> str:
    """
    A K by days table's one compact JSON text: what its file holds and its digest is taken of.

    Args:
        table (KByDays): The table.

    Returns:
        str: ASCII JSON with sorted keys and no spaces.
    """
    return json.dumps(k_by_days_to_json(table), sort_keys=True, separators=(",", ":"),
                      allow_nan=False)


def _k_days_group_from_json(value, where: str) -> KDaysGroup:
    """
    Read one measured k of a K by days table from its JSON object.

    Args:
        value: The object, without a group's "days".
        where (str): Which one it is, for the message.

    Returns:
        KDaysGroup: The group.

    Raises:
        ValueError: If a key is missing, unknown or of the wrong kind, or
            KDaysGroup refuses it. The message starts with `where`.
    """
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be an object, got {_json_kind(value)}")
    _exact_keys(value, _K_DAYS_GROUP_KEYS, where)
    # type() refuses a JSON true or false, which Python counts as a number
    for name in ("pairs", "events"):
        if type(value[name]) is not int:
            raise ValueError(f'{where}: "{name}" must be a whole number, got {value[name]!r}')
    for name in ("measured", "k"):
        if type(value[name]) not in (int, float) and not (name == "measured"
                                                          and value[name] is None):
            raise ValueError(f'{where}: "{name}" must be a number, got {value[name]!r}')
    try:
        return KDaysGroup(**value)
    except ValueError as exc:
        raise ValueError(f"{where}: {exc}") from exc


def k_by_days_from_json(obj) -> KByDays:
    """
    Read a K by days table from its JSON object, refusing anything k_by_days_to_json would not write.

    Args:
        obj: What json.loads gave.

    Returns:
        KByDays: The table.

    Raises:
        ValueError: If it is not an object of exactly the right keys and
            kinds, its format or its groups' days are not this version's, or
            a value breaks a rule of KByDays, KDaysGroup or KDaysRules.
    """
    if not isinstance(obj, dict):
        raise ValueError(f"a K by days table must be an object, got {_json_kind(obj)}")
    _exact_keys(obj, _K_BY_DAYS_KEYS, "the K by days table")
    if obj["format"] != K_BY_DAYS_FORMAT:
        raise ValueError(f'the K by days table\'s "format" must be {K_BY_DAYS_FORMAT!r}, '
                         f'got {obj["format"]!r}')
    if type(obj["min_pairs"]) is not int:
        raise ValueError('the K by days table\'s "min_pairs" must be a whole number, '
                         f'got {obj["min_pairs"]!r}')
    rules, groups = obj["rules"], obj["groups"]
    if not isinstance(rules, dict):
        raise ValueError(f'the K by days table\'s "rules" must be an object, '
                         f'got {_json_kind(rules)}')
    _exact_keys(rules, _K_DAYS_RULE_KEYS, 'the K by days table\'s "rules"')
    if not isinstance(groups, list) or len(groups) != len(DEADLINE_GAP_GROUPS):
        raise ValueError(f'the K by days table\'s "groups" must be a list of '
                         f"{len(DEADLINE_GAP_GROUPS)}, got {_json_kind(groups)}")
    read = []
    for days, group in zip(DEADLINE_GAP_GROUPS, groups, strict=True):
        where = gap_group_label(days)
        if not isinstance(group, dict) or group.get("days") != list(days):
            raise ValueError(f'the K by days table\'s "groups" must be those of '
                             f"{', '.join(map(gap_group_label, DEADLINE_GAP_GROUPS))}, "
                             f"in that order; {where} is missing or not in its place")
        read.append(_k_days_group_from_json(
            {name: value for name, value in group.items() if name != "days"}, where))
    return KByDays(groups=tuple(read), overall=_k_days_group_from_json(obj["all"], "all pairs"),
                   min_pairs=obj["min_pairs"], rules=KDaysRules(**rules),
                   built_from=obj["built_from"])


def load_k_by_days_json(text: str) -> KByDays:
    """
    Read a K by days table from JSON text, as strictly as load_k_table_json reads the other table.

    Args:
        text (str): The JSON text.

    Returns:
        KByDays: The table.

    Raises:
        ValueError: If the text is not one, is over K_BY_DAYS_MAX_BYTES, is
            not JSON, gives a key twice, holds NaN or Infinity, or is
            anything k_by_days_from_json refuses.
    """
    if not isinstance(text, str):
        raise ValueError(f"a K by days table must be given as JSON text, got {type(text).__name__}")
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValueError(f"the K by days table's text is not valid Unicode ({exc})") from exc
    if size > K_BY_DAYS_MAX_BYTES:
        raise ValueError(f"the K by days table's text is {size} bytes, over the "
                         f"{K_BY_DAYS_MAX_BYTES}-byte limit (K_BY_DAYS_MAX_BYTES)")
    try:
        obj = json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_no_table_constant)
    except RecursionError as exc:
        raise ValueError("the K by days table's text is nested too deeply to read") from exc
    return k_by_days_from_json(obj)


def read_k_by_days_file() -> KByDays | None:
    """
    Read the backtest's latest K by days values (K_BY_DAYS_FILE), or None when there are none.

    The backtest page writes them beside itself (dashboard._write_k_by_days).
    Read as strictly as the per-category k table's file (read_k_table_file).

    Returns:
        KByDays | None: The table; None when nothing is at the path.

    Raises:
        ValueError: Something is at the path but cannot be used
            (_read_table_bytes), or load_k_by_days_json refuses it. The
            message starts with the file's path.
    """
    data = _read_table_bytes(K_BY_DAYS_FILE, K_BY_DAYS_MAX_BYTES, "the K by days table's text",
                             "K_BY_DAYS_MAX_BYTES")
    if data is None:
        return None
    try:
        # A UnicodeDecodeError is a ValueError too
        return load_k_by_days_json(data.decode("utf-8"))
    except ValueError as exc:
        raise ValueError(f"{K_BY_DAYS_FILE}: {exc}") from exc


# ── Model mode: the pinned model and its chance of paying ─────────────────────

@dataclass(frozen=True)
class ModelPin:
    """
    The one trained model file a live run trades with, named by its SHA-256 fingerprint.

    Model mode (LiveSettings.model) sizes, adds to and trims each time-series
    pair at a trained model's forecast of the chance the pair pays, in place
    of k (model_interval_discount). The pin names the model's file in the
    models folder by its bare name and by the SHA-256 of its bytes, which
    pins the exact file for the loader to check
    (model_live.load_pinned_model, which main.py calls in model mode). The
    saved live defaults hold a pin as model_pin_to_json's object, and
    main.py's --model flag takes that object's JSON text
    (model_pin_from_json). Every run mode takes model mode, real-money
    runs included.

    Attributes:
        kind (str): Which kind of model the file holds: one of MODEL_FILE_KINDS.
        file (str): The file's bare name, no folder: MODEL_FILE_PATTERN,
            "<kind>-<when it was trained, in UTC, as YYYYMMDDTHHMMSSZ>-<the
            first 8 digits of digest>.joblib", for this pin's kind and digest.
        digest (str): The SHA-256 of the file's bytes, as 64 lower-case hex digits.

    Raises:
        ValueError: If a field is not exactly a str (a str subclass, a bool,
            None or a number is refused), the kind is not one of
            MODEL_FILE_KINDS, the digest is not 64 lower-case hex digits, or the
            file is not a bare file name (it holds "/" or "\\", or starts
            with ".") matching MODEL_FILE_PATTERN with this kind and the
            digest's first 8 digits.
    """
    kind: str
    file: str
    digest: str

    def __post_init__(self) -> None:
        """
        Refuse any pin but one naming a model file of a known kind by its exact name and fingerprint.

        Raises:
            ValueError: See the class's Raises, naming the first rule broken.
        """
        for name in ("kind", "file", "digest"):
            value = getattr(self, name)
            # type() refuses a str subclass too, so the pin is plain text
            if type(value) is not str:
                raise ValueError(f"a model pin's {name} must be text, got {value!r}")
        if self.kind not in MODEL_FILE_KINDS:
            raise ValueError(f"a model pin's kind must be one of {', '.join(MODEL_FILE_KINDS)}, "
                             f"got {self.kind!r}")
        if re.fullmatch(r"[0-9a-f]{64}", self.digest) is None:
            raise ValueError("a model pin's digest must be 64 lower-case hex digits (the "
                             f"file's SHA-256), got {self.digest!r}")
        # A bare name in the models folder: no folder of its own, and never a
        # hidden file or a step up out of the folder
        if "/" in self.file or "\\" in self.file or self.file.startswith("."):
            raise ValueError("a model pin's file must be a bare file name in the models "
                             f"folder, got {self.file!r}")
        # The one definition of a model file's name, tied to this pin's kind and digest
        match = MODEL_FILE_PATTERN.fullmatch(self.file)
        if match is None or match["kind"] != self.kind or match["prefix"] != self.digest[:8]:
            raise ValueError(
                f"a model pin's file must be named {self.kind}-<when it was trained, "
                f"YYYYMMDDTHHMMSSZ>-{self.digest[:8]}.joblib (its kind and the first 8 "
                f"digits of its digest), got {self.file!r}")


@dataclass(frozen=True)
class ModelScore:
    """
    The pinned model's score for one held pair: its chance of paying, and the four asks it scored.

    What the scorer a live Kelly trim is handed in model mode
    (seller.plan_trims' model_score) returns for a pair it could score. The
    trim uses the chance only when the four asks it has just read off the
    order books are still within MODEL_MAX_QUOTE_DRIFT of the row's
    (quotes_held), and then sizes the pair at it through the one k rule
    (pair_interval_discount, through held_pair_kelly_prob).

    Attributes:
        p (float): The model's chance the pair pays; model_interval_discount
            holds it within MODEL_PROBABILITY_BOUNDS before it prices the pair.
        row_quotes (tuple[float, float, float, float]): The four asks of the
            model's row, in dollars, in this order: market A's (the earlier
            deadline's) YES ask, A's NO ask, market B's (the later
            deadline's) YES ask, B's NO ask.
    """
    p: float
    row_quotes: tuple[float, float, float, float]


# The keys of a model pin's JSON object, in the order model_pin_to_json writes them
_MODEL_PIN_KEYS = ("kind", "file", "digest")


def model_pin_to_json(pin: ModelPin) -> dict:
    """
    Write a model pin as a JSON object: how the saved live defaults hold it.

    live_toggle_values writes it into the saved file (and the defaults
    server's fingerprint of the saved defaults), and model_pin_from_obj reads
    it back as an equal pin. live_settings_argv hands main.py the same object
    as compact JSON text (--model=...).

    Args:
        pin (ModelPin): The pin.

    Returns:
        dict: {"kind": ..., "file": ..., "digest": ...}, which json.dumps writes as it is.
    """
    return {"kind": pin.kind, "file": pin.file, "digest": pin.digest}


def model_pin_from_obj(obj) -> ModelPin:
    """
    Read a model pin from its JSON object (model_pin_to_json's shape), or refuse it.

    The one reader of a pin already parsed: the saved live defaults go
    straight through it (_settings_from_toggles), and model_pin_from_json
    parses text into it. Strict: the object must hold exactly "kind", "file"
    and "digest", each a JSON string; ModelPin then checks the values.

    Args:
        obj: The pin as json.loads read it.

    Returns:
        ModelPin: The pin, equal to the one model_pin_to_json wrote.

    Raises:
        ValueError: Naming what is wrong: not an object, a key missing or
            one it does not know, a value that is not a string, or a value
            ModelPin refuses.
    """
    if not isinstance(obj, dict):
        raise ValueError(f"a model pin must be an object, got {_json_kind(obj)}")
    _exact_keys(obj, _MODEL_PIN_KEYS, "the model pin")
    for key in _MODEL_PIN_KEYS:
        if type(obj[key]) is not str:
            raise ValueError(f'the model pin\'s "{key}" must be a string, got {obj[key]!r}')
    return ModelPin(kind=obj["kind"], file=obj["file"], digest=obj["digest"])


def _no_pin_constant(name: str):
    """
    Refuse NaN, Infinity and -Infinity in a model pin's text.

    The pin's own form of _no_constant, which guards the saved file:
    model_pin_from_json parses with it, so the refusal names a pin rather
    than the saved live defaults, which a pin given on the command line
    (main.py --model) is not.

    Args:
        name (str): The constant's spelling in the text.

    Raises:
        ValueError: Always.
    """
    raise ValueError(f"{name} is not a number a model pin may hold")


def model_pin_from_json(text: str) -> ModelPin:
    """
    Read a model pin from its JSON text, or refuse it: what main.py's --model flag is read with.

    Parsed with the saved live defaults' guards: a key given twice is
    refused (_unique_keys), and so are NaN, Infinity and -Infinity
    (_no_pin_constant, which names a pin, not the saved file); text nested
    too deeply to parse is refused rather than crashing. The parsed object
    goes through model_pin_from_obj.

    Args:
        text (str): The JSON text, e.g. '{"kind":"logit","file":...,"digest":...}'.

    Returns:
        ModelPin: The pin.

    Raises:
        ValueError: If the text is not a str, is not JSON (json.JSONDecodeError
            is a ValueError), breaks a guard above, or model_pin_from_obj
            refuses what it holds.
    """
    if not isinstance(text, str):
        raise ValueError(f"a model pin must be given as JSON text, got {type(text).__name__}")
    try:
        obj = json.loads(text, object_pairs_hook=_unique_keys,
                         parse_constant=_no_pin_constant)
    except RecursionError as exc:
        raise ValueError("the model pin's text is nested too deeply to read") from exc
    return model_pin_from_obj(obj)


# How a model's moments are written in model files and the manifest: a UTC
# time to the second, YYYY-MM-DDTHH:MM:SSZ
MODEL_MOMENT_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def installed_model_libraries() -> dict[str, str]:
    """
    Read the installed version of Python and of each library a trained model depends on.

    A trained model is a pickled scikit-learn or XGBoost object, which may
    not load, or may forecast differently, under other versions of those
    libraries. model_lab records these versions in every model file and in
    its manifest entry, and a live run may use a model only while every
    version here is the one it was trained under. This is the one reader of
    them, so the training and every check read the same names. Each library
    of MODEL_LIBRARIES is found by the name Python imports it under, mapped
    to the package installed for it (importlib.metadata's
    packages_distributions): XGBoost is the package "xgboost" on a Mac and
    "xgboost-cpu" on Linux, and both give the version of the one installed.
    Standard library only, so the defaults server and the scheduler can
    call it.

    Returns:
        dict[str, str]: "python" -> its version (platform.python_version),
            then each name of MODEL_LIBRARIES, in that order -> its installed
            version, or MODEL_LIBRARY_MISSING when no installed package
            provides it.
    """
    # Imported here, not with the module's other imports, so importing config
    # (as every live run, the scheduler and the defaults server do) never
    # loads the package-metadata reader
    import importlib.metadata
    import platform

    found = {"python": platform.python_version()}
    # Import name -> the installed packages that provide it (one, normally)
    providers = importlib.metadata.packages_distributions()
    for name in MODEL_LIBRARIES:
        version = MODEL_LIBRARY_MISSING
        for package in sorted(providers.get(name, ())):
            try:
                version = importlib.metadata.version(package)
                break
            except importlib.metadata.PackageNotFoundError:
                continue
        found[name] = version
    return found


@dataclass(frozen=True)
class ModelEntry:
    """
    One final model file as the models folder's manifest lists it.

    model_lab writes one entry for each final model file it trains (the
    model each kind would trade with, learned from every pair, or for a
    single-contract kind every contract, known by the
    last day of data), with what a page needs to show it: when it was
    trained and on what data, the library versions it needs, how its kind
    scored month by month, and what it learned from. The manifest is for
    showing what was trained; a model file is always checked against its
    own bytes, never against an entry alone. model_entry_to_json gives an
    entry's JSON object, the form the manifest holds.

    Attributes:
        kind (str): Which kind of model: one of MODEL_FILE_KINDS.
        file (str): The file's bare name in the models folder, of
            MODEL_FILE_PATTERN's form.
        digest (str): The SHA-256 of the file's bytes, as 64 lower-case hex digits.
        trained_at (datetime): When the file was trained, in UTC (tzinfo
            datetime.UTC), to the second, the moment its name carries.
        data_through (date): The last day of data it learned from.
        versions (tuple[tuple[str, str], ...]): (name, version) for Python
            and each library it needs, in installed_model_libraries' order,
            as they were when it was trained.
        tested_months (int): How many months its kind was tested on, each
            by that month's own model (0 or more).
        first_month (date | None): The first tested month's first day; None
            when no month was tested.
        accuracy_ratio (float | None): 2 x AUC - 1 over every tested
            month's test hours together, each scored by its own month's
            model (-1 to 1; 0 is a coin flip); None when it cannot be worked
            out (no hours, or only one outcome among them).
        brier_score (float | None): The mean squared gap between forecast
            and outcome over those same hours (0 to 1; 0 is perfect); None
            with no hours.
        test_hours (int): How many test hours those two scores count.
        training_pairs (int): How many pairs the file learned from; for a
            single-contract kind (is_contract_kind), how many single
            contracts, under the same name.
        training_events (int): How many event groups those pairs (or
            contracts) are on.
        calibration_events (int): How many of those groups calibrated it:
            those kept back from its first fit, or every one of them when it
            was trained with MODEL_CALIBRATION at "all_events"; 0 when it was
            not calibrated.
        calibrated (bool): Whether it was calibrated on those groups.
    """
    kind: str
    file: str
    digest: str
    trained_at: datetime
    data_through: date
    versions: tuple[tuple[str, str], ...]
    tested_months: int
    first_month: date | None
    accuracy_ratio: float | None
    brier_score: float | None
    test_hours: int
    training_pairs: int
    training_events: int
    calibration_events: int
    calibrated: bool

    @property
    def calibrated_on_every_event(self) -> bool:
        """
        Say whether every event it learned from calibrated it too.

        A model calibrated on event groups kept back from its learning never
        is: the groups kept back are never all of them.

        Returns:
            bool: True when it was.
        """
        return self.calibrated and self.calibration_events == self.training_events


def model_entry_to_json(entry: ModelEntry) -> dict:
    """
    Give a model file's manifest entry as the JSON object the manifest holds.

    The one writer of an entry's form: model_lab adds each final model's
    entry to the manifest through it. Times are written MODEL_MOMENT_FORMAT
    and days YYYY-MM-DD, and the versions as an object of name -> version.

    Args:
        entry (ModelEntry): The entry.

    Returns:
        dict: {"kind", "file", "digest", "trained_at", "data_through",
            "versions": {name: version, ...}, "scores": {"tested_months",
            "first_month" (YYYY-MM-DD or None), "accuracy_ratio",
            "brier_score", "test_hours"}, "training": {"pairs", "events",
            "calibration_events", "calibrated"}}.
    """
    return {
        "kind": entry.kind, "file": entry.file, "digest": entry.digest,
        "trained_at": entry.trained_at.astimezone(UTC).strftime(MODEL_MOMENT_FORMAT),
        "data_through": entry.data_through.isoformat(),
        "versions": dict(entry.versions),
        "scores": {"tested_months": entry.tested_months,
                   "first_month": (entry.first_month.isoformat()
                                   if entry.first_month is not None else None),
                   "accuracy_ratio": entry.accuracy_ratio,
                   "brier_score": entry.brier_score, "test_hours": entry.test_hours},
        "training": {"pairs": entry.training_pairs, "events": entry.training_events,
                     "calibration_events": entry.calibration_events,
                     "calibrated": entry.calibrated},
    }


# The keys of a manifest entry's JSON object, and of its "scores" and
# "training" objects, as model_entry_to_json writes them
_MODEL_ENTRY_KEYS = ("kind", "file", "digest", "trained_at", "data_through", "versions",
                     "scores", "training")
_MODEL_ENTRY_SCORE_KEYS = ("tested_months", "first_month", "accuracy_ratio", "brier_score",
                           "test_hours")
_MODEL_ENTRY_TRAINING_KEYS = ("pairs", "events", "calibration_events", "calibrated")


def _entry_count(value, where: str) -> int:
    """
    Read a count of a manifest entry: a whole number of 0 or more.

    Args:
        value: The value as json.loads read it.
        where (str): Which count it is, for the message.

    Returns:
        int: The count.

    Raises:
        ValueError: If it is not a whole number (true and false are refused) or is below 0.
    """
    if type(value) is not int or value < 0:
        raise ValueError(f"the manifest entry's {where} must be a whole number of 0 or more, "
                         f"got {value!r}")
    return value


def _entry_figure(value, low: float, high: float, where: str) -> float | None:
    """
    Read a score of a manifest entry: null, or a finite number from low to high.

    Args:
        value: The value as json.loads read it.
        low (float): The lowest the score can be.
        high (float): The highest the score can be.
        where (str): Which score it is, for the message.

    Returns:
        float | None: The score, or None for null.

    Raises:
        ValueError: If it is not null or a number (true and false are
            refused), or is not finite, or is outside low to high.
    """
    if value is None:
        return None
    if (isinstance(value, bool) or not isinstance(value, numbers.Real)
            or not math.isfinite(value) or not low <= value <= high):
        raise ValueError(f"the manifest entry's {where} must be null or a number from {low:g} "
                         f"to {high:g}, got {value!r}")
    return float(value)


def _entry_day(value, where: str) -> date:
    """
    Read a day of a manifest entry, written YYYY-MM-DD.

    Args:
        value: The value as json.loads read it.
        where (str): Which day it is, for the message.

    Returns:
        date: The day.

    Raises:
        ValueError: If it is not text that is exactly a day written YYYY-MM-DD.
    """
    if type(value) is not str:
        raise ValueError(f"the manifest entry's {where} must be a day written YYYY-MM-DD, "
                         f"got {value!r}")
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError(f"the manifest entry's {where} must be a day written YYYY-MM-DD, "
                         f"got {value!r}")
    return day


def model_entry_from_obj(obj) -> ModelEntry:
    """
    Read one manifest entry from its JSON object (model_entry_to_json's shape), or refuse it.

    The one reader of an entry's form; read_model_manifest reads every
    entry through it and skips those it refuses. Strict: the entry and its
    "scores" and "training" objects must hold exactly the keys
    model_entry_to_json writes; the kind, file and digest must make a
    ModelPin (a known kind, 64 lower-case hex digits, and a file name of
    MODEL_FILE_PATTERN's form for that kind and digest) whose moment is the
    entry's trained_at; trained_at is a UTC time written
    MODEL_MOMENT_FORMAT, and the days are written YYYY-MM-DD; the versions
    are an object of text -> text; every count is a whole number of 0 or
    more; the accuracy ratio is null or from -1 to 1, the Brier score null
    or from 0 to 1; and calibrated is true or false.

    Args:
        obj: The entry as json.loads read it.

    Returns:
        ModelEntry: The entry, equal to the one model_entry_to_json wrote.

    Raises:
        ValueError: Naming the first thing wrong with it.
    """
    if not isinstance(obj, dict):
        raise ValueError(f"a manifest entry must be an object, got {_json_kind(obj)}")
    _exact_keys(obj, _MODEL_ENTRY_KEYS, "the manifest entry")
    for key in ("kind", "file", "digest"):
        if type(obj[key]) is not str:
            raise ValueError(f'the manifest entry\'s "{key}" must be a string, got {obj[key]!r}')
    # The pin's own checks: a known kind, a SHA-256 and a model file name for both
    pin = ModelPin(kind=obj["kind"], file=obj["file"], digest=obj["digest"])
    stamp = obj["trained_at"]
    if type(stamp) is not str:
        raise ValueError(f"the manifest entry's trained_at must be a UTC time written "
                         f"YYYY-MM-DDTHH:MM:SSZ, got {stamp!r}")
    trained_at = datetime.strptime(stamp, MODEL_MOMENT_FORMAT).replace(tzinfo=UTC)
    if trained_at.strftime(MODEL_MOMENT_FORMAT) != stamp:
        raise ValueError(f"the manifest entry's trained_at must be a UTC time written "
                         f"YYYY-MM-DDTHH:MM:SSZ, got {stamp!r}")
    if MODEL_FILE_PATTERN.fullmatch(pin.file)["moment"] != trained_at.strftime("%Y%m%dT%H%M%SZ"):
        raise ValueError(f"the manifest entry's file {pin.file!r} does not carry its trained_at "
                         f"({stamp})")
    data_through = _entry_day(obj["data_through"], "data_through")
    versions = obj["versions"]
    if not isinstance(versions, dict) or not all(
            type(name) is str and type(version) is str for name, version in versions.items()):
        raise ValueError("the manifest entry's versions must be an object of library name -> "
                         "version, both text")
    scores = obj["scores"]
    if not isinstance(scores, dict):
        raise ValueError(f"the manifest entry's scores must be an object, got "
                         f"{_json_kind(scores)}")
    _exact_keys(scores, _MODEL_ENTRY_SCORE_KEYS, "the manifest entry's scores")
    training = obj["training"]
    if not isinstance(training, dict):
        raise ValueError(f"the manifest entry's training must be an object, got "
                         f"{_json_kind(training)}")
    _exact_keys(training, _MODEL_ENTRY_TRAINING_KEYS, "the manifest entry's training")
    if type(training["calibrated"]) is not bool:
        raise ValueError(f"the manifest entry's calibrated must be true or false, got "
                         f"{training['calibrated']!r}")
    first_month = scores["first_month"]
    return ModelEntry(
        kind=pin.kind, file=pin.file, digest=pin.digest, trained_at=trained_at,
        data_through=data_through, versions=tuple(versions.items()),
        tested_months=_entry_count(scores["tested_months"], "tested_months"),
        first_month=(None if first_month is None
                     else _entry_day(first_month, "first_month")),
        accuracy_ratio=_entry_figure(scores["accuracy_ratio"], -1.0, 1.0, "accuracy_ratio"),
        brier_score=_entry_figure(scores["brier_score"], 0.0, 1.0, "brier_score"),
        test_hours=_entry_count(scores["test_hours"], "test_hours"),
        training_pairs=_entry_count(training["pairs"], "training pairs"),
        training_events=_entry_count(training["events"], "training events"),
        calibration_events=_entry_count(training["calibration_events"],
                                        "calibration events"),
        calibrated=training["calibrated"])


def read_model_manifest() -> tuple[ModelEntry, ...]:
    """
    Read the models folder's manifest: every final model file it lists, newest first.

    The one reader that turns the manifest (MODELS_DIR /
    MODEL_MANIFEST_FILENAME, both read when it is called), which model_lab
    writes, into entries; model_lab's writer reads the file only to add to
    it. Standard library
    only. It never raises: a missing file gives (), and so does a file
    that cannot be read, is not UTF-8 JSON, or is not an object holding
    MODEL_MANIFEST_FORMAT and a list of entries; an entry
    model_entry_from_obj refuses is skipped and the rest are kept. The
    manifest says what was trained, for showing; check_model_pin checks a
    model file against its own bytes before trusting it. Its callers are
    check_model_pin (and through it model_live.load_pinned_model),
    model_lab's --show-pins and the defaults server, which reads it once
    itself for each request to its trading page (a POST that shows that
    page again included), to turn a model file's fingerprint in a proposal
    back into that file's pin, to list the files its Model menu offers and
    to check that a pin is exactly one of its entries, and once for each
    load of its Scheduler tab while the saved defaults hold a model; each
    check_model_pin call the server makes reads it once more. new_models.py
    reads it to name the models trained since the last full backtest.

    Returns:
        tuple[ModelEntry, ...]: The entries, the most recently trained first
            (of two trained in the same second, the one listed later first).
    """
    try:
        held = json.loads((MODELS_DIR / MODEL_MANIFEST_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        # Missing, unreadable, not UTF-8 (UnicodeDecodeError is a ValueError) or not JSON
        return ()
    if not (isinstance(held, dict) and held.get("format") == MODEL_MANIFEST_FORMAT
            and isinstance(held.get("models"), list)):
        return ()
    entries = []
    for obj in held["models"]:
        try:
            entries.append(model_entry_from_obj(obj))
        except (ValueError, TypeError):
            continue
    # Newest first; of two trained in the same second, the one listed later
    # (its place in the list breaks the tie)
    ordered = sorted(enumerate(entries), key=lambda item: (item[1].trained_at, item[0]),
                     reverse=True)
    return tuple(entry for _, entry in ordered)


def check_model_pin(pin) -> str | None:
    """
    Check a pinned model file without loading it: say what is wrong, or None.

    A pin names a model file by its bare name and its SHA-256 (ModelPin).
    The file must be MODELS_DIR / pin.file (the folder read when it is
    called), a regular file and not a link, whose resolved path is inside
    the models folder; its bytes' SHA-256 must be pin.digest; the manifest
    (read_model_manifest) must list it, by kind, file and digest; and the
    library versions that entry records must be the installed ones
    (installed_model_libraries), since a model pickled under other versions
    may not load, or may forecast differently. The checks run in that order
    and the first that fails is named. A model trained on a pair database of
    another format passes them all: only model_live.load_pinned_model, which
    loads the file, refuses it. Standard library only. Its callers are the
    scheduler as it starts, model_lab's --show-pins,
    model_live.load_pinned_model, which loads a model file only once this
    check passes (main.py loads one in every run in model mode, real-money
    and scheduled runs included), and the defaults server, which refuses to
    save, trade or dry-run settings with a model whose file fails it, and
    also calls it for each file its Model menu would offer, for the
    proposal's own model on each trading page in model mode, and for the
    saved model on each Scheduler tab load.

    Args:
        pin: The pin to check (anything but a ModelPin fails).

    Returns:
        str | None: None when the file passes every check; else one plain
            sentence saying what is wrong.
    """
    if not isinstance(pin, ModelPin):
        return f"{pin!r} is not a model pin"
    folder = MODELS_DIR
    path = folder / pin.file
    try:
        facts = os.lstat(path)
    except FileNotFoundError:
        return f"the model file {pin.file} is not in the models folder ({folder})"
    except OSError as exc:
        return f"the model file {pin.file} cannot be read ({exc.strerror or exc})"
    if stat.S_ISLNK(facts.st_mode):
        return f"the model file {pin.file} is a link, not a file"
    if not stat.S_ISREG(facts.st_mode):
        return f"the model file {pin.file} is not a regular file"
    try:
        inside = path.resolve(strict=True).parent == folder.resolve(strict=True)
    except OSError as exc:
        return f"the model file {pin.file} cannot be read ({exc.strerror or exc})"
    if not inside:
        return f"the model file {pin.file} is not inside the models folder ({folder})"
    digest = hashlib.sha256()
    try:
        # O_NOFOLLOW refuses a link put in the file's place since the check above
        handle = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(handle, "rb") as file:
            for block in iter(lambda: file.read(1 << 20), b""):
                digest.update(block)
    except OSError as exc:
        return f"the model file {pin.file} cannot be read ({exc.strerror or exc})"
    actual = digest.hexdigest()
    if actual != pin.digest:
        return (f"the model file {pin.file} has changed: its SHA-256 starts {actual[:8]}, "
                f"not {pin.digest[:8]}")
    entry = next((entry for entry in read_model_manifest()
                  if (entry.kind, entry.file, entry.digest) == (pin.kind, pin.file, pin.digest)),
                 None)
    if entry is None:
        return (f"the model file {pin.file} is not listed in the models folder's manifest "
                f"({MODEL_MANIFEST_FILENAME})")
    installed = installed_model_libraries()
    trained = dict(entry.versions)
    names = list(installed) + [name for name in trained if name not in installed]
    differ = [f"{name} {trained.get(name, 'not recorded')} (installed: "
              f"{installed.get(name, MODEL_LIBRARY_MISSING)})"
              for name in names if trained.get(name) != installed.get(name)]
    if differ:
        return (f"the model file {pin.file} was trained under other library versions: "
                f"{', '.join(differ)}")
    return None


def model_interval_discount(probability, mid_spread) -> float | None:
    """
    Return the k at which the time-series forecast equals a model's chance of paying; None if there is none.

    The forecast prices a time-series pair at 1 - k x its mid spread
    (time_series_profit_prob), so k = (1 - p) / mid spread makes the
    sizer and a Kelly trim price the pair at exactly the model's chance p,
    through the same one k rule as a run without a model
    (pair_interval_discount, which calls this in model mode). The chance is
    first held within MODEL_PROBABILITY_BOUNDS (0.1% to 99.9%).

    The k has no upper limit. A k of 1 or more means p is at or below the
    pair's cost at the mid prices: such a pair is never bought (its cost at
    the asks is at least 1 minus its mid spread, so no p that low beats it),
    and a held one is trimmed at p rather than at its mid cost. The k is
    always above 0, since p is at most 99.9%.

    Args:
        probability: The model's chance the pair pays. Exactly a float or an
            int: a bool, a test double, a string or a numpy scalar is no
            chance.
        mid_spread: The pair's mid spread, in dollars (time_series_mid_spread);
            exactly a float or an int, as for probability.

    Returns:
        float | None: The k; None when either value is not exactly a float or
            an int, is not a finite number (an int too large to be a float
            included), or the mid spread is not above PRICE_EPSILON (the
            forecast has nothing to price then). Never raises.
    """
    # Exactly a float or an int: never a bool, a test double or a numpy scalar
    if type(probability) not in (float, int) or type(mid_spread) not in (float, int):
        return None
    try:
        finite = math.isfinite(probability) and math.isfinite(mid_spread)
    except OverflowError:
        # An int too large to be a float is no chance and no spread
        return None
    if not finite or mid_spread <= PRICE_EPSILON:
        return None
    low, high = MODEL_PROBABILITY_BOUNDS
    p = min(high, max(low, probability))
    # 1 - k x mid spread = p, so the sizer and the trim both price the pair at
    # exactly p. No upper limit: a k of 1 or more means p is at or below the
    # pair's cost at the mid prices. Such a pair is never bought (its cost at
    # the asks is at least 1 - mid spread), and a held one is trimmed at p
    # rather than at its mid cost. Always above 0, because p is at most 0.999
    return (1.0 - p) / mid_spread


def _real_ask(value) -> bool:
    """
    Say whether one ask quote_drift is handed is a real, finite number.

    quote_drift is called directly (model_live.score_pairs) and through
    quotes_held, the 2-cent test.

    Args:
        value: The ask.

    Returns:
        bool: True for a finite int, float or other real number (a numpy
            float included); False for a bool, None, a string, NaN, an
            infinity or anything else.
    """
    return (isinstance(value, numbers.Real) and not isinstance(value, bool)
            and math.isfinite(value))


def quote_drift(row, live) -> float | None:
    """
    Say how far a pair's quotes have moved since its model row: the largest of five moves, in dollars.

    The five moves are those of the four asks and of the mid spread, each
    the size of the difference between the model row's value and the
    value now. quotes_held tests the result against MODEL_MAX_QUOTE_DRIFT;
    model_live.score_pairs also names it in its report, so the log can say
    how far the quotes it passed had moved.

    Each side is four asks in this order: market A's (the earlier
    deadline's) YES ask, A's NO ask, market B's (the later deadline's) YES
    ask, B's NO ask, in dollars. A NO ask above CANDLE_NO_ASK_CEILING (0.99:
    a market with no YES bid, which a live book gives as a NO ask of 1.0)
    reads as that ceiling on both sides, as the row's candles already hold
    it, so a missing bid reads alike on both. Each side's mid spread is
    worked out from its own four asks so read (time_series_mid_spread).

    Args:
        row: The model row's four asks (ModelScore.row_quotes).
        live: The four asks just read off the books, in the same order.

    Returns:
        float | None: The largest move, in dollars (0 or more, finite); None
            when either side is not four real, finite numbers (a bool, None,
            a string or anything but a number is unreadable). Never raises.
    """
    try:
        sides = []
        for quotes in (row, live):
            if not isinstance(quotes, (tuple, list)) or len(quotes) != 4 \
                    or not all(_real_ask(quote) for quote in quotes):
                return None
            yes_a, no_a, yes_b, no_b = (float(quote) for quote in quotes)
            # A market with no YES bid: 1.0 on a live book, 0.99 in a candle
            no_a = min(no_a, CANDLE_NO_ASK_CEILING)
            no_b = min(no_b, CANDLE_NO_ASK_CEILING)
            sides.append((yes_a, no_a, yes_b, no_b,
                          time_series_mid_spread(yes_a, no_a, yes_b, no_b)))
        row_values, live_values = sides
        if not all(math.isfinite(value) for value in (*row_values, *live_values)):
            return None
        return max(abs(then - now) for then, now in zip(row_values, live_values, strict=True))
    except Exception:
        # Anything it cannot read gives no drift, so no score is used
        return None


def quotes_held(row, live) -> bool:
    """
    Say whether a pair's quotes now are close enough to its model row's for the model's score to be used.

    The one 2-cent test of model mode: the model's score fits a pair only
    when each of its four asks, and its mid spread, are within
    MODEL_MAX_QUOTE_DRIFT (2 cents) of those the model scored it at
    (quote_drift gives the largest of those five moves). Two callers: a
    live Kelly trim (seller._trim_one), which hands it the score's
    row_quotes and the four asks it has just read off the order books and
    trims a held pair on the score only when it passes; and the scorer of
    pairs to buy or add to (model_live.score_pairs), which hands it the
    model row's four asks and the tops of the order books enrichment read
    (scanner.CandidatePair.top_asks) and gives a pair the model's chance
    only when it passes. It lives here, beside the k rule, so both share it
    without new imports.

    Args:
        row: The model row's four asks (ModelScore.row_quotes), in
            quote_drift's order.
        live: The four asks just read off the books, in the same order (a
            trim's, from the held markets' best bids; a pair to buy's, its
            scanner.CandidatePair.top_asks).

    Returns:
        bool: True only when both sides are four real, finite numbers (a
            bool, None, a string or anything but a number fails) and each of
            the four ask differences and the mid-spread difference is at most
            MODEL_MAX_QUOTE_DRIFT, plus PRICE_EPSILON so a move of exactly 2
            cents passes despite float noise. Never raises: anything it
            cannot read is False.
    """
    # The largest of the five moves; None when either side cannot be read
    drift = quote_drift(row, live)
    # Written as "at most", so a NaN that slipped through still fails
    return drift is not None and drift <= MODEL_MAX_QUOTE_DRIFT + PRICE_EPSILON


@dataclass(frozen=True)
class LiveSettings:
    """
    One live run's strategy toggles, validated and normalised on construction.

    One per run: main._resolve_live_settings builds it from the saved live
    defaults (live_defaults()) and lays main.py's toggle flags over it with
    dataclasses.replace (re-running __post_init__), and each run mode hands
    it, always as the bare name `settings` (never the `reference` beside it,
    the saved defaults themselves), to every site that reads a toggle.
    Internal helpers REQUIRE it; a live entry point handed none resolves
    live_settings() once, which only tests and direct library calls rely on
    (pinned by tests/test_strategy.py's
    test_ast_live_path_reads_toggles_only_through_live_settings and
    tests/test_main.py::TestLiveSettingsReachEverySite).

    Attributes:
        tier_floors (bool): Whether the tier floors apply; a real bool, since
            min_price_diff_for_gap drops the tier only on an explicit False.
        spread_band (tuple[float, float]): (floor, ceiling) on pB - pA,
            0 <= floor < ceiling <= 1.
        interval_discount (float): k, in (0, 1]; at 0 every time-series pair
            would price as riskless (p = 1). Kept but unused while
            per-category k is on (category_k): each pair's k then comes from
            the table (pair_interval_discount).
        size_cap (float): The per-trade Kelly cap for a time-series pair, on
            the SIZE_CAP_STEP grid; 1.0 is no cap. Any other pair type is
            capped at 0 (pair_size_cap).
        exclude_categories (tuple[str, ...] | None): Categories not to trade;
            None (default) excludes none. Every other category trades, one the
            backtest never saw included. Each is a category's name alone: one
            written as a tag tied to a category ("Sports · Basketball") is
            refused.
        exclude_tags (tuple[str, ...] | None): Series first tags not to trade;
            None (default) excludes none. A plain name is excluded under every
            category; a name tied to a category ("Sports · Basketball") is
            excluded in that category alone (trade_filter is the rule). A tied tag whose
            category is excluded too is allowed (it excludes nothing more).
        rebalance (bool): Whether a production run rebalances the pairs the
            account holds: before it buys, it sells part of each exact held
            time-series pair, or lone leg (the later market of a time-series
            pair, still held after the earlier one paid out $0), grown past
            its Kelly size (a Kelly trim), and it may add to
            a pair the account already holds (exactly the same two markets,
            the same side on each, or a lone held market whose partner has
            paid out), with Kelly sizing the whole position. A real bool.
            Default False, which is also what a saved file that leaves it out
            reads as.
        min_price_move (float | None): The least move, up or down, in a held
            pair's total price (a lone leg's: its one market's price) since
            its last trade before it is rebalanced (a Kelly trim, or an
            add-on), in dollars on the 5c grid from 5c to $1 (0.1 for 10c);
            None (default) is no minimum. Refused with rebalance off.
        rebalance_min_days_to_maturity (int | None): How close to maturity a
            held position may still be rebalanced: it is rebalanced only while
            its later market closes at least this many days from today. None
            (default) is "maturity": always rebalance. 1 or 7 days; a 0 given
            in is stored as None. Refused with rebalance off.
        rebalance_wait_days (int): "Wait after a trade": the calendar days
            (on the bot's own clock, trade_day) that must pass after the last
            trade on a held pair, or lone leg, before it is rebalanced (a
            Kelly trim or an add-on): 1, 2, 3 or 7
            (REBALANCE_WAIT_DAYS_CHOICES). A real int: a bool, a float such
            as 7.0 or a numpy integer is refused. Default
            REBALANCE_WAIT_DAYS_DEFAULT, 7 days, which is also what a saved
            file that leaves it out (one saved before the setting existed)
            reads as. Read only while rebalance is on, and allowed with it
            off, where it changes nothing.
        sell_at (float | None): The share of its potential profit at which a
            held position is sold, in (0, 1] on the 1% grid (0.85 for 85%); None
            (default) never sells.
        sell_min_days (int | None): The fewest whole days (an int, 1 or more)
            a position must have left before its last market stops trading to
            be sold; None (default) is no minimum. Refused without sell_at.
        buy_min_days_to_close (int | None): "Skip if closing within": the
            fewest days (24-hour spans) from the moment a run looks to the
            close of every market a purchase would buy, a new pair or an
            add-on to a held one; sales and trims never read it. 3, 7 or 14
            (BUY_MIN_DAYS_TO_CLOSE_CHOICES); a 0 given in is stored as None.
            None (default) is "Off": no minimum. A real int: a bool, a float
            such as 7.0 or a numpy integer is refused. A saved file that
            leaves it out (one saved before the setting existed) reads it as
            BUY_MIN_DAYS_TO_CLOSE_DEFAULT, 7 days, not as off. A live run
            applies it through closes_far_enough; the backtest applies the
            same test at each Monday checkpoint, at its own value of the
            setting (backtester._find_entry), never this field.
        category_k (KTable | None): Per-category k: the table the backtest
            measured, one k per Kalshi category in each band of mid spread,
            which pair_interval_discount reads a pair's k from; None
            (default) is off. While it is on, the toggles in
            CATEGORY_K_FIXED_TOGGLES must hold their values there (tier
            floors off, band 0-1, nothing excluded, no minimum price
            movement, no selling, "Skip if closing within" off, K by days
            off), and any
            other value is refused, naming each; Rebalance, Rebalance until,
            the size cap and the wait after a trade stay free, and k is kept
            but unused while it is on (each pair is sized, added to and
            trimmed at its own k from the table). A saved file that leaves it out reads it as off.
        model (ModelPin | None): Model mode: the one trained model file
            whose forecast of the chance a pair pays each time-series pair
            is sized, added to and trimmed at, in place of k
            (pair_interval_discount, through model_interval_discount); None
            (default) is off. While it is on, the toggles
            model_fixed_toggles(model_rules) names must hold their values
            there (tier floors off, no selling, per-category k and K by days
            off, and, unless model_rules is "my_rules", band 0-1 and "Skip
            if closing within" off), and any other value is
            refused, naming each; the size cap, the four rebalance settings and both
            exclusions stay free, and k is kept but unused. Anything but a
            ModelPin or None is refused. A saved file that leaves it out
            reads it as off. Every run mode takes model mode, real-money
            runs included.
        model_rules (str): "Model rules", one of MODEL_RULES_CHOICES: which
            pairs a run in model mode may buy. "all_pairs" (MODEL_RULES_ALL,
            the default): every pair the model gives a chance. "my_rules"
            (MODEL_RULES_MINE): only pairs inside spread_band that pass
            buy_min_days_to_close, which then keep the run's own values.
            "my_rules" is refused without a model. A saved file that leaves
            it out reads it as "all_pairs".
        pair_choice (str): "Pair choice", one of PAIR_CHOICES. "widest"
            (PAIR_CHOICE_WIDEST, the default): the time-series finder keeps
            each question's widest tradeable pair alone, and the picker
            buys in order of profit if it wins. "expected"
            (PAIR_CHOICE_EXPECTED): the finder keeps every tradeable pair
            of a question, and the picker buys in order of expected monthly
            return (expected_monthly_return). It moves purchases only: no
            sale and no trim reads it. Only K by days needs one value of it
            ("expected"). A saved file that leaves it out reads it as
            "widest".
        k_by_days (KByDays | None): K by days: a table of one measured k for
            each group of days between a pair's two deadlines, which each
            time-series pair is sized, added to and trimmed at in place of k
            (pair_interval_discount); None (default) is off. It is refused
            beside per-category k or a model (one source of a pair's k at a
            time: each holds it off), without pair_choice "expected" (the
            widest pair of a question is often one its long group's k
            refuses), and under other values of the settings its pairs were
            measured with (KDaysRules.broken_by); every other toggle stays
            free, and k is kept but unused. A pair whose days cannot be read,
            or are above every group, has no k: it is not bought, added to or
            trimmed. A saved file that leaves it out reads it as off.
        origin (str): Where these toggles' defaults were read: the saved defaults
            file with when (and from what) it was saved, or LIVE_DEFAULTS_FROM_CONFIG
            for toggles built from this module's constants (the default).
            Not compared: equal toggles are equal wherever they came from, and
            main.py's flags laid over the defaults keep it.

    Raises:
        ValueError: If any field is out of range or of the wrong type; if a
            category is written as a tag tied to a category
            (_check_category_names); if a tied tag has a blank half or
            names "any" as its tag (_check_tied_tags); or if per-category k
            or model mode is on while a toggle it holds fixed has another
            value (K by days on is one); or if model_rules is "my_rules" with
            no model; or if K by days is on with the
            widest gap, or under rules it was not measured with.
    """
    tier_floors: bool
    spread_band: tuple[float, float]
    interval_discount: float
    size_cap: float
    exclude_categories: tuple[str, ...] | None = None
    exclude_tags: tuple[str, ...] | None = None
    rebalance: bool = False
    min_price_move: float | None = None
    rebalance_min_days_to_maturity: int | None = None
    rebalance_wait_days: int = REBALANCE_WAIT_DAYS_DEFAULT
    sell_at: float | None = None
    sell_min_days: int | None = None
    buy_min_days_to_close: int | None = None
    category_k: KTable | None = None
    model: ModelPin | None = None
    model_rules: str = MODEL_RULES_ALL
    pair_choice: str = PAIR_CHOICE_WIDEST
    k_by_days: KByDays | None = None
    origin: str = field(default=LIVE_DEFAULTS_FROM_CONFIG, compare=False)

    def __post_init__(self) -> None:
        """
        Validate every field and normalise it in place (the object is frozen).

        Raises:
            ValueError: If any field is out of range or of the wrong type, a
                category is written as a tied tag, or a tied tag cannot be
                applied (see the class's Raises).
        """
        if type(self.tier_floors) is not bool:
            raise ValueError(f"tier_floors must be True or False, got {self.tier_floors!r}")
        # None first: time_series_spread_band would read it as the backtest's
        # default band. Its TypeError/ValueError become one ValueError naming
        # the field, as every other field reports.
        if self.spread_band is None:
            raise ValueError("spread_band must be (floor, ceiling), got None")
        try:
            band = time_series_spread_band(self.spread_band)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"spread_band must be (floor, ceiling) with 0 <= floor < ceiling <= 1, "
                f"got {self.spread_band!r}: {exc}"
            ) from exc
        object.__setattr__(self, "spread_band", band)
        k = self.interval_discount
        if isinstance(k, bool) or not isinstance(k, numbers.Real) or not 0.0 < k <= 1.0:
            raise ValueError(f"interval_discount (k) must be in (0, 1], got {k!r}")
        object.__setattr__(self, "interval_discount", float(k))
        object.__setattr__(self, "size_cap", _step_cap(self.size_cap, "size_cap"))
        object.__setattr__(self, "exclude_categories",
                           _names(self.exclude_categories, "exclude_categories"))
        object.__setattr__(self, "exclude_tags", _names(self.exclude_tags, "exclude_tags"))
        # Whatever tags are excluded: a category written as a tied tag excludes nothing
        _check_category_names(self.exclude_categories)
        _check_tied_tags(self.exclude_tags)
        # A real bool, as tier_floors: a saved file's JSON 1 must be refused
        if type(self.rebalance) is not bool:
            raise ValueError(f"rebalance must be True or False, got {self.rebalance!r}")
        if self.min_price_move is not None:
            object.__setattr__(self, "min_price_move",
                               _step_move(self.min_price_move, "min_price_move"))
            # A minimum holds a rebalance back, so it means nothing with rebalancing off
            if not self.rebalance:
                raise ValueError("min_price_move needs rebalance on, got min_price_move "
                                 f"{self.min_price_move!r} with rebalance off")
        days = self.rebalance_min_days_to_maturity
        # type() is int refuses a bool, a float such as 1.0 and a numpy integer
        if type(days) is int and days == 0:
            # 0 days is "maturity": always rebalance, which is None
            object.__setattr__(self, "rebalance_min_days_to_maturity", None)
        elif days is not None:
            if type(days) is not int or days not in REBALANCE_MATURITY_DAYS:
                raise ValueError("rebalance_min_days_to_maturity must be "
                                 f"{', '.join(str(d) for d in REBALANCE_MATURITY_DAYS[:-1])}"
                                 f" or {REBALANCE_MATURITY_DAYS[-1]}, got {days!r}")
            # Like the minimum price movement, it holds a rebalance back
            if not self.rebalance:
                raise ValueError("rebalance_min_days_to_maturity needs rebalance on, got "
                                 f"rebalance_min_days_to_maturity {days!r} with rebalance off")
        wait = self.rebalance_wait_days
        # type() is int refuses a bool, a float such as 7.0 and a numpy integer.
        # Allowed with rebalance off, where nothing reads it, so turning
        # rebalancing off keeps the wait a person chose
        if type(wait) is not int or wait not in REBALANCE_WAIT_DAYS_CHOICES:
            raise ValueError("rebalance_wait_days must be "
                             f"{', '.join(str(d) for d in REBALANCE_WAIT_DAYS_CHOICES[:-1])}"
                             f" or {REBALANCE_WAIT_DAYS_CHOICES[-1]} days, got {wait!r}")
        if self.sell_at is not None:
            object.__setattr__(self, "sell_at", _step_share(self.sell_at, "sell_at"))
        if self.sell_min_days is not None:
            # type() is int refuses a bool, a float such as 1.0 and a numpy integer
            if type(self.sell_min_days) is not int or self.sell_min_days < 1:
                raise ValueError("sell_min_days must be a whole number of days, 1 or more, "
                                 f"got {self.sell_min_days!r}")
            if self.sell_at is None:
                raise ValueError("sell_min_days needs a sell level (sell_at), got "
                                 f"sell_min_days {self.sell_min_days!r} with sell_at None")
        days = self.buy_min_days_to_close
        # type() is int refuses a bool, a float such as 7.0 and a numpy integer
        if type(days) is int and days == 0:
            # 0 days is "Off": no minimum, which is None
            object.__setattr__(self, "buy_min_days_to_close", None)
        elif days is not None and (type(days) is not int
                                   or days not in BUY_MIN_DAYS_TO_CLOSE_CHOICES):
            off, *choices = BUY_MIN_DAYS_TO_CLOSE_CHOICES
            raise ValueError("buy_min_days_to_close must be "
                             f"{', '.join(str(d) for d in choices[:-1])} or {choices[-1]} "
                             f"days, or {off} for off, got {days!r}")
        if self.category_k is not None:
            if not isinstance(self.category_k, KTable):
                raise ValueError(f"category_k must be a k table or None, got {self.category_k!r}")
            # Per-category k holds every toggle but Rebalance, Rebalance until,
            # k, the size cap and the wait after a trade at one value; a mix is
            # refused, naming each (read after the checks above, so each value
            # is in its normal form)
            wrong = [f"{name} {getattr(self, name)!r}"
                     for name, value in CATEGORY_K_FIXED_TOGGLES.items()
                     if getattr(self, name) != value]
            if wrong:
                raise ValueError("per-category k needs " + ", ".join(
                    f"{n} {v!r}" for n, v in CATEGORY_K_FIXED_TOGGLES.items())
                    + f"; got {', '.join(wrong)}")
        # Whether or not a model is on: a value that is no choice is refused
        model_fixed = model_fixed_toggles(self.model_rules)
        if self.model is not None:
            # type() refuses a test double built to pass for a pin
            if type(self.model) is not ModelPin:
                raise ValueError(f"model must be a model pin or None, got {self.model!r}")
            # Model mode holds tier floors, selling, per-category k, K by days
            # and, but for "My rules", the band and "Skip if closing within"
            # at one value; a mix is refused, naming each (read after the
            # checks above, so each value is in its normal form)
            wrong = [f"{name} {getattr(self, name)!r}"
                     for name, value in model_fixed.items()
                     if getattr(self, name) != value]
            if wrong:
                raise ValueError("model mode needs " + ", ".join(
                    f"{n} {v!r}" for n, v in model_fixed.items())
                    + f"; got {', '.join(wrong)}")
        elif self.model_rules != MODEL_RULES_ALL:
            raise ValueError(f"model_rules {self.model_rules!r} needs a model, got it with "
                             "model None")
        # isinstance first: a JSON list or object is refused here by name
        if not isinstance(self.pair_choice, str) or self.pair_choice not in PAIR_CHOICES:
            raise ValueError(f"pair_choice must be {' or '.join(map(repr, PAIR_CHOICES))}, "
                             f"got {self.pair_choice!r}")
        if self.k_by_days is not None:
            # type() refuses a test double built to pass for a table
            if type(self.k_by_days) is not KByDays:
                raise ValueError("k_by_days must be a K by days table or None, "
                                 f"got {self.k_by_days!r}")
            # Beside per-category k or a model it is refused above: both hold it off
            if self.pair_choice != PAIR_CHOICE_EXPECTED:
                raise ValueError(f"K by days needs pair_choice {PAIR_CHOICE_EXPECTED!r}, "
                                 f"got {self.pair_choice!r}")
            # A measured k holds only for the kind of pair it was measured on
            # (read after the checks above, so each value is in its normal form)
            broken = self.k_by_days.rules.broken_by(self)
            if broken:
                raise ValueError("K by days was measured under other rules: "
                                 + "; ".join(broken))
        # One printable line: no newline, control, zero-width or text-direction
        # character, so it prints on one log line and cannot pass for other
        # text. Printable is not HTML-safe: a web page must still escape it
        if not isinstance(self.origin, str) or not self.origin.strip() \
                or not self.origin.isprintable():
            raise ValueError(f"origin must be a printable description, got {self.origin!r}")


# The eighteen toggles by field name: every LiveSettings field except origin,
# the one that is not compared
LIVE_TOGGLE_FIELDS = tuple(f.name for f in fields(LiveSettings) if f.compare)


def live_toggle_values(toggles: LiveSettings) -> dict:
    """
    Each live toggle's value in a form JSON can hold: a table of k or a model pin as its own JSON object, a tuple as a list.

    save_live_defaults writes these into live_defaults.json, and the defaults
    server hashes them (defaults_server._fingerprint) to tell whether the saved
    defaults changed under an open page. One mapping, so the two never disagree.
    Its parameter is not named settings: that name is kept for a run's own
    toggles (tests/test_strategy.py pins how a function taking settings is
    called), and the server hands this the saved defaults or a proposal.

    Args:
        toggles (LiveSettings): Any set of live toggles: the defaults being
            saved, the saved defaults, or a proposal.

    Returns:
        dict: Every name in LIVE_TOGGLE_FIELDS, in that order, mapped to its
            value: the per-category k table (category_k) as k_table_to_json's
            object, the model pin (model) as model_pin_to_json's object, the
            K by days table (k_by_days) as k_by_days_to_json's object, the
            spread band and any excluded names as lists, and every other
            value as LiveSettings holds it.
    """
    values = {}
    for name in LIVE_TOGGLE_FIELDS:
        value = getattr(toggles, name)
        if isinstance(value, KTable):
            value = k_table_to_json(value)
        elif isinstance(value, ModelPin):
            value = model_pin_to_json(value)
        elif isinstance(value, KByDays):
            value = k_by_days_to_json(value)
        elif isinstance(value, tuple):
            # JSON has no tuples
            value = list(value)
        values[name] = value
    return values


# Toggles a saved file may leave out. A missing one reads as its LiveSettings
# default (all off, or for pair_choice the widest gap and for model_rules all
# pairs, whatever config.py
# ships), since nobody confirmed a value for it in that file, except a toggle
# in _UNSAVED_TOGGLE_VALUES.
# save_live_defaults leaves one out while it is at its default, except those.
# So a file saved with per-category k off (category_k), with model mode off
# (model), at the widest gap (pair_choice), with K by days off (k_by_days) or
# with Model rules at all pairs (model_rules) holds no key for it
_OPTIONAL_TOGGLES = ("rebalance", "min_price_move", "rebalance_min_days_to_maturity",
                     "rebalance_wait_days", "sell_at", "sell_min_days",
                     "buy_min_days_to_close", "category_k", "model", "model_rules",
                     "pair_choice", "k_by_days")
# The optional toggles a file that leaves them out reads as something other
# than off, and what each then reads as: "Skip if closing within" and "Wait
# after a trade" each read as 7 days in a file saved before the setting
# existed (the wait has no "off": 7 days is what every live run waited before
# it could be chosen). save_live_defaults always writes these keys (null for
# off), so a file saved with one off reads back off, and only a file saved
# before the setting leaves one out.
_UNSAVED_TOGGLE_VALUES = {"rebalance_wait_days": REBALANCE_WAIT_DAYS_DEFAULT,
                          "buy_min_days_to_close": BUY_MIN_DAYS_TO_CLOSE_DEFAULT}
# Each of those toggles' LiveSettings default
_TOGGLE_DEFAULTS = {f.name: f.default for f in fields(LiveSettings)
                    if f.name in _OPTIONAL_TOGGLES}

# The values `python3 -m kalshi_betting.defaults_server --seed` offers for a
# first save of the live defaults: tier floors off, spread band 0-0.5, k 0.80,
# a 10% per-trade cap, no category or tag excluded, rebalancing
# on with no minimum price movement, no limit on how close to maturity (the
# days to maturity read "maturity") and a 7-day wait after a trade
# (REBALANCE_WAIT_DAYS_DEFAULT), no selling, and "Skip if closing within"
# at 7 days (BUY_MIN_DAYS_TO_CLOSE_DEFAULT: a pair is bought or added to only
# when each of its markets stops trading at least 7 days after the run looks).
# One pair stakes at most
# 10% of the portfolio value; an add-on to a held pair stakes no more than a
# new pair would, and keeps the held pair (at today's prices, plus the fees
# paid for it) and the add-on together within 10% of the portfolio value, and
# a Kelly trim sells a held pair, or a lone leg whose partner has paid out,
# down to its Kelly size, at most that share.
# Nothing trades on them
# until they are confirmed and saved to LIVE_DEFAULTS_FILE.
LIVE_DEFAULTS_SEED = LiveSettings(
    tier_floors=False, spread_band=(0.0, 0.5), interval_discount=0.80,
    size_cap=0.10, exclude_categories=None, exclude_tags=None, rebalance=True,
    buy_min_days_to_close=BUY_MIN_DAYS_TO_CLOSE_DEFAULT)


class LiveDefaultsError(ValueError):
    """
    The saved live defaults cannot be used, or could not be saved.

    Reading: something exists at the path but is not a regular file (a link
    to a file that does not exist included), is unreadable, too large, not
    UTF-8, malformed or too deeply nested, holds a value LiveSettings
    refuses, or holds a setting this version does not have.
    Saving: the source note is refused, the settings would make a file the
    reader refuses, the write fails, or the file does not read back as what
    was written. The message names the file. It is a ValueError, so a
    caller handling an invalid constant also stops on it.
    """


class LiveDefaultsMissing(LiveDefaultsError):
    """No live defaults are saved (LIVE_DEFAULTS_FILE does not exist)."""


def live_settings() -> LiveSettings:
    """
    Return config.py's own eighteen toggle constants as LiveSettings, validated.

    Read at call time, so a test that monkeypatches a constant here takes
    effect. It is NOT the live defaults: a live run starts only from the saved
    ones (live_defaults()). It is what a live entry point falls back to when a
    caller hands it no settings — tests and direct library calls only, since
    the AST pin makes every live call path hand the run's settings — and what
    tests save as the defaults they run under (tests/conftest.py). Per-category
    k (CATEGORY_K) ships off; a table set there needs the toggles it holds
    fixed (CATEGORY_K_FIXED_TOGGLES) set to match, or LiveSettings refuses it.
    Model mode (MODEL) ships off too, and a pin set there needs the toggles
    it holds fixed (model_fixed_toggles, at MODEL_RULES) set to match. So
    does K by days (K_BY_DAYS), whose table needs the settings it was
    measured with.

    Returns:
        LiveSettings: Built from this module's toggle constants; its origin is
            LIVE_DEFAULTS_FROM_CONFIG.

    Raises:
        ValueError: If any constant is out of range, if CATEGORY_K, MODEL or
            K_BY_DAYS is set while a toggle it needs at one value has another,
            or if MODEL_RULES is "my_rules" with no MODEL.
    """
    return LiveSettings(
        tier_floors=TIME_SERIES_TIER_FLOORS,
        spread_band=TIME_SERIES_SPREAD_BAND,
        interval_discount=TIME_SERIES_INTERVAL_PROB_DISCOUNT,
        size_cap=BUDGET_FRACTION,
        exclude_categories=TRADE_EXCLUDE_CATEGORIES,
        exclude_tags=TRADE_EXCLUDE_TAGS,
        rebalance=REBALANCE,
        min_price_move=MIN_PRICE_MOVE,
        rebalance_min_days_to_maturity=REBALANCE_MIN_DAYS_TO_MATURITY,
        rebalance_wait_days=REBALANCE_MIN_DAYS_SINCE_TRADE,
        sell_at=SELL_AT,
        sell_min_days=SELL_MIN_DAYS,
        buy_min_days_to_close=BUY_MIN_DAYS_TO_CLOSE,
        category_k=CATEGORY_K,
        model=MODEL,
        model_rules=MODEL_RULES,
        pair_choice=PAIR_CHOICE,
        k_by_days=K_BY_DAYS,
    )


# The saved file's top-level keys, in the order save_live_defaults writes them
_SAVED_KEYS = ("format", "saved_at", "source", "settings")
# How the file stamps when it was saved: UTC, to the second
_SAVED_AT_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def live_defaults_source(source) -> str:
    """
    Check the note the saved live defaults keep about what they were saved from.

    The note becomes part of LiveSettings.origin, so it must be short and one
    printable line (no newline, tab, zero-width or text-direction character):
    it then prints on one log line and cannot pass for other text. Printable
    is not HTML-safe, so a web page that shows it must still escape it.

    Args:
        source: The note; must be a str.

    Returns:
        str: The note with surrounding spaces removed; "" (no note) is allowed.

    Raises:
        ValueError: If it is not a str, is not printable, or is longer than
            LIVE_DEFAULTS_SOURCE_MAX_CHARS once stripped.
    """
    if not isinstance(source, str):
        raise ValueError(f'"source" must be a string, got {source!r}')
    if not source.isprintable():
        raise ValueError(f'"source" must be one printable line, got {source!r}')
    stripped = source.strip()
    if len(stripped) > LIVE_DEFAULTS_SOURCE_MAX_CHARS:
        raise ValueError(f'"source" must be at most {LIVE_DEFAULTS_SOURCE_MAX_CHARS} '
                         f"characters, got {len(stripped)}")
    return stripped


def _unique_keys(pairs: list) -> dict:
    """
    Build a JSON object for json.loads, refusing a key given twice.

    json.loads' default keeps the last of two equal keys without a word; the
    saved defaults, and a per-category k table's text (load_k_table_json),
    must say one thing only.

    Args:
        pairs (list): The object's (key, value) pairs, in file order.

    Returns:
        dict: The object.

    Raises:
        ValueError: If a key appears more than once.
    """
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"the key {key!r} is given twice")
        out[key] = value
    return out


def _no_constant(name: str):
    """
    Refuse NaN, Infinity and -Infinity, which json.loads would otherwise read as floats.

    Args:
        name (str): The constant's spelling in the file.

    Raises:
        ValueError: Always.
    """
    raise ValueError(f"{name} is not a number the saved live defaults may hold")


def _no_table_constant(name: str):
    """
    Refuse NaN, Infinity and -Infinity in a per-category k table's text.

    The table's own form of _no_constant, which guards the saved file:
    load_k_table_json parses with it, so the refusal names a table rather
    than the saved live defaults, which a table given on the command line
    (main.py --category-k) is not.

    Args:
        name (str): The constant's spelling in the text.

    Raises:
        ValueError: Always.
    """
    raise ValueError(f"{name} is not a number a k table may hold")


def _filter_names(value, name: str) -> None:
    """
    Refuse a category or tag name that is not printable, before LiveSettings strips it.

    A zero-width or text-direction character would make two different
    filters look alike on every line that prints them. None and anything that
    is not a list pass through for LiveSettings to judge.

    Args:
        value: The filter as the file holds it (null or a list of names).
        name (str): The field's name ("exclude_categories" or "exclude_tags"),
            for the message.

    Raises:
        ValueError: If a name in the list is a str that is not printable.
    """
    if not isinstance(value, list):
        return
    for item in value:
        if isinstance(item, str) and not item.isprintable():
            raise ValueError(f'"{name}" must hold printable names, got {item!r}')


def _settings_from_toggles(raw, origin: str) -> LiveSettings:
    """
    Turn a saved file's "settings" object into LiveSettings, or refuse it.

    Checks what LiveSettings cannot see in JSON: exactly the eighteen toggle
    names (a toggle in _OPTIONAL_TOGGLES may be left out, and then takes its
    LiveSettings default (off, or for pair_choice the widest gap and for
    model_rules all pairs), except
    buy_min_days_to_close and
    rebalance_wait_days, which a file saved before each existed leaves out
    and which then read as BUY_MIN_DAYS_TO_CLOSE_DEFAULT and
    REBALANCE_WAIT_DAYS_DEFAULT, 7 days each: _UNSAVED_TOGGLE_VALUES), a spread
    band of two real numbers (LiveSettings would read a JSON true as 1), no
    JSON true or false as a sell level, minimum of days, minimum price move,
    rebalance-until days, wait after a trade or skip-if-closing-within days
    (refused here so the error names the field), and printable filter names.
    A per-category k table (category_k, a JSON object; null or left out is
    off) is read through k_table_from_json, which checks its shape and KTable
    its values, a model pin (model, a JSON object; null or left out is
    off) through model_pin_from_obj, which checks its shape and ModelPin its
    values, and a K by days table (k_by_days, a JSON object; null or left out
    is off) through k_by_days_from_json, which checks its shape and KByDays
    its values. LiveSettings then validates every value, the toggles a table
    or a model holds fixed included.

    Args:
        raw: The file's "settings" value, as json.loads returned it.
        origin (str): The origin the settings carry (the file and when it was saved).

    Returns:
        LiveSettings: The toggles.

    Raises:
        ValueError: Naming the first rule the settings break, and any setting
            that is none of the eighteen.
    """
    # Every toggle but the optional ones is required; nothing else is allowed
    required = set(LIVE_TOGGLE_FIELDS) - set(_OPTIONAL_TOGGLES)
    if not isinstance(raw, dict) or not required <= set(raw) <= set(LIVE_TOGGLE_FIELDS):
        # The optional toggles a missing key does not read as off, by name
        missing = {name: _UNSAVED_TOGGLE_VALUES.get(name, _TOGGLE_DEFAULTS[name])
                   for name in _OPTIONAL_TOGGLES}
        exceptions = [f"{name}, which reads as {value}" for name, value in missing.items()
                      if value is not None and value is not False]
        exceptions = ", and ".join([", ".join(exceptions[:-1]), exceptions[-1]]
                                   if len(exceptions) > 1 else exceptions)
        # The settings the file holds that are none of the eighteen, as a file
        # an older version saved can, by name, so its reader sees what to take out
        extra = [repr(name) for name in raw if name not in LIVE_TOGGLE_FIELDS] \
            if isinstance(raw, dict) else []
        held = f"; it holds {', '.join(extra)}, which this version does not have" if extra else ""
        raise ValueError(f'"settings" must hold exactly {", ".join(LIVE_TOGGLE_FIELDS)} '
                         f'({", ".join(_OPTIONAL_TOGGLES)} may be left out, and then '
                         f"each reads as off, except {exceptions}){held}")
    band = raw["spread_band"]
    if not (isinstance(band, list) and len(band) == 2 and all(
            isinstance(x, (int, float)) and not isinstance(x, bool) for x in band)):
        raise ValueError(f'"spread_band" must be [floor, ceiling], got {band!r}')
    # LiveSettings refuses a JSON true or false too; refusing it here names the field
    for name in ("sell_at", "sell_min_days", "min_price_move",
                 "rebalance_min_days_to_maturity", "buy_min_days_to_close"):
        if isinstance(raw.get(name), bool):
            raise ValueError(f'"{name}" must be a number or null, got {raw[name]!r}')
    # The wait has no null (no "off"): a whole number of days
    if isinstance(raw.get("rebalance_wait_days"), bool):
        raise ValueError('"rebalance_wait_days" must be a number of days, got '
                         f"{raw['rebalance_wait_days']!r}")
    for name in ("exclude_categories", "exclude_tags"):
        _filter_names(raw[name], name)
    # The table travels as a JSON object; k_table_from_json checks its shape
    # and KTable its values, and LiveSettings the toggles held with it
    if raw.get("category_k") is not None:
        try:
            raw = {**raw, "category_k": k_table_from_json(raw["category_k"])}
        except ValueError as exc:
            raise ValueError(f'"category_k": {exc}') from exc
    # The pin travels as a JSON object too; model_pin_from_obj checks its
    # shape and ModelPin its values, and LiveSettings the toggles held with it
    if raw.get("model") is not None:
        try:
            raw = {**raw, "model": model_pin_from_obj(raw["model"])}
        except ValueError as exc:
            raise ValueError(f'"model": {exc}') from exc
    # The three values of K by days, with the rules they were measured under
    if raw.get("k_by_days") is not None:
        try:
            raw = {**raw, "k_by_days": k_by_days_from_json(raw["k_by_days"])}
        except ValueError as exc:
            raise ValueError(f'"k_by_days": {exc}') from exc
    # A toggle left out by a file saved before it existed reads as the value
    # chosen for such files, not as off
    unsaved = {name: value for name, value in _UNSAVED_TOGGLE_VALUES.items()
               if name not in raw}
    return LiveSettings(**{**unsaved, **raw, "spread_band": tuple(band)}, origin=origin)


def _saved_settings(record) -> LiveSettings:
    """
    Turn a parsed saved-defaults record into LiveSettings, or refuse it.

    Checks the file's keys and format, the save time and the source note,
    then the settings (_settings_from_toggles).

    Args:
        record: What json.loads returned for the file.

    Returns:
        LiveSettings: The toggles, their origin naming the file, when it was
            saved and (when there is one) the source note.

    Raises:
        ValueError: Naming the first rule the record breaks.
    """
    if not isinstance(record, dict) or set(record) != set(_SAVED_KEYS):
        raise ValueError(f"must be one JSON object with exactly the keys {', '.join(_SAVED_KEYS)}")
    if record["format"] != LIVE_DEFAULTS_FORMAT:
        raise ValueError(f'"format" must be {LIVE_DEFAULTS_FORMAT!r}, got {record["format"]!r}')
    saved_at = record["saved_at"]
    try:
        # Written back in the same format, it must be the same text: strptime
        # alone would take "2026-9-7T1:2:3Z"
        exact = datetime.strptime(saved_at, _SAVED_AT_FORMAT).strftime(_SAVED_AT_FORMAT) == saved_at
    except (TypeError, ValueError) as exc:
        raise ValueError(f'"saved_at" must be a UTC time like 2026-09-27T21:05:13Z, '
                         f"got {saved_at!r}") from exc
    if not exact:
        raise ValueError(f'"saved_at" must be a UTC time like 2026-09-27T21:05:13Z, '
                         f"got {saved_at!r}")
    source = live_defaults_source(record["source"])
    origin = f"{LIVE_DEFAULTS_FILE.name}, saved {saved_at}" + (f" from {source}" if source else "")
    return _settings_from_toggles(record["settings"], origin)


def _settings_from_bytes(data: bytes) -> LiveSettings:
    """
    Parse a saved live defaults file's bytes into LiveSettings, or refuse them.

    The one parse read_saved_live_defaults applies to the file on disk and
    save_live_defaults applies to the text it is about to write, so a save
    can never put in place a file the reader refuses.

    Args:
        data (bytes): The file's bytes.

    Returns:
        LiveSettings: The toggles, their origin naming the file, when it was
            saved and (when there is one) the source note.

    Raises:
        ValueError: The bytes are over LIVE_DEFAULTS_MAX_BYTES, are not UTF-8
            or not JSON (UnicodeDecodeError and JSONDecodeError are
            ValueErrors), hold a repeated key or NaN / Infinity, or break a
            rule of _saved_settings or LiveSettings.
        TypeError: A value's type trips a check that raises TypeError rather
            than ValueError; both callers treat it as a refusal.
        RecursionError: The document is nested too deeply to parse.
    """
    if len(data) > LIVE_DEFAULTS_MAX_BYTES:
        raise ValueError(f"over {LIVE_DEFAULTS_MAX_BYTES} bytes")
    record = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_keys,
                        parse_constant=_no_constant)
    return _saved_settings(record)


def read_saved_live_defaults() -> LiveSettings | None:
    """
    Read the saved live defaults (LIVE_DEFAULTS_FILE), or None when none are saved.

    live_defaults reads through it; scheduler._check_live_defaults,
    defaults_server._current_defaults and live_dashboard._models_settings (to
    show what has changed, never to trade) call it directly.

    Strict, because a live run trades what it returns. The file is one JSON
    object with these keys:
    - "format": LIVE_DEFAULTS_FORMAT;
    - "saved_at": UTC, e.g. 2026-09-27T21:05:13Z;
    - "source": a note (live_defaults_source's rules);
    - "settings": the eighteen toggles by LiveSettings field name. tier_floors is
      true/false, spread_band is [floor, ceiling], interval_discount and
      size_cap are numbers (the cap as a fraction),
      exclude_categories is null (none excluded) or a list of names,
      exclude_tags is null (none excluded) or a list of names, rebalance is
      true/false or left out, which reads as off, and min_price_move is
      dollars (0.1 for 10c), or null or left out for no minimum.
      rebalance_min_days_to_maturity is 1 or 7 (days), or null or left out for
      "maturity" (always rebalance). rebalance_wait_days is 1, 2, 3 or 7
      (days); left out (a file saved before the setting existed) it reads
      as 7 (REBALANCE_WAIT_DAYS_DEFAULT). sell_at (a share, e.g. 0.85) and
      sell_min_days (whole days) are numbers, or null or left out for off.
      buy_min_days_to_close is 3, 7 or 14 (days), or null for off; left out
      (a file saved before the setting existed) it reads as 7
      (BUY_MIN_DAYS_TO_CLOSE_DEFAULT). category_k is a per-category k table
      (k_table_to_json's object), or null or left out for off. model is a
      model pin (model_pin_to_json's object: {"kind", "file", "digest"}),
      or null or left out for off. pair_choice is one of PAIR_CHOICES'
      words; left out it reads as "widest" (PAIR_CHOICE_WIDEST). k_by_days is
      a K by days table (k_by_days_to_json's object), or null or left out for
      off. model_rules is one of MODEL_RULES_CHOICES' words; left out it reads
      as "all_pairs" (MODEL_RULES_ALL), and "my_rules" needs a model.

    Refused on top of that: a repeated key, NaN or Infinity, a file over
    LIVE_DEFAULTS_MAX_BYTES, any value LiveSettings rejects, any setting
    but the eighteen (a file an older version of the bot saved can hold
    one this version does not have), and anything at the path that is not a
    regular file (a directory or a FIFO, say, which is refused without
    waiting on it, or a link to a file that does not exist). A link to a
    regular file is read through.

    Returns:
        LiveSettings | None: The toggles, their origin naming the file and when
            they were saved; None when nothing is at the path.

    Raises:
        LiveDefaultsError: Something exists at the path but breaks a rule
            above; the message names the file.
    """
    path = LIVE_DEFAULTS_FILE
    try:
        # O_NONBLOCK: a FIFO (named pipe) at the path opens at once instead of
        # waiting for a writer, and is refused below; a regular file reads as usual
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError as exc:
        # A link whose target does not exist is something at the path, so it
        # is refused rather than read as "no defaults saved yet"
        if os.path.islink(path):
            raise LiveDefaultsError(
                f"{path}: cannot be read (a link to a file that does not exist)") from exc
        return None
    except OSError as exc:
        raise LiveDefaultsError(f"{path}: cannot be read ({exc})") from exc
    try:
        # A directory, FIFO or device at the path is not a saved file
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise LiveDefaultsError(f"{path}: cannot be read (not a regular file)")
        with os.fdopen(fd, "rb") as handle:
            # The file object now owns the descriptor and closes it
            fd = None
            data = handle.read(LIVE_DEFAULTS_MAX_BYTES + 1)
    except OSError as exc:
        raise LiveDefaultsError(f"{path}: cannot be read ({exc})") from exc
    finally:
        if fd is not None:
            os.close(fd)
    try:
        return _settings_from_bytes(data)
    except (TypeError, ValueError, RecursionError) as exc:
        raise LiveDefaultsError(f"{path}: {exc}") from exc


def live_defaults() -> LiveSettings:
    """
    Return the live defaults a live run starts from: the saved ones, which must exist.

    main._resolve_live_settings is its one live caller, so a live run never
    falls back to this module's constants; the backtest's report
    (backtester._live_settings_for_report) and backtest.py's pre-fetch echo
    also read it, failing soft. With no file saved it raises, naming the two
    ways to save one.

    Returns:
        LiveSettings: The saved defaults (read_saved_live_defaults).

    Raises:
        LiveDefaultsMissing: No file is saved; the message names the file and
            the two ways to create it.
        LiveDefaultsError: The file is refused.
    """
    saved = read_saved_live_defaults()
    if saved is None:
        raise LiveDefaultsMissing(
            f"no live defaults are saved at {LIVE_DEFAULTS_FILE}: save them in the "
            "dashboard's Trading tab (start ./start_dashboard.sh), or start from the seed "
            "values with ./start_dashboard.sh --seed (or "
            "python3 -m kalshi_betting.defaults_server --seed) (live runs never fall back to "
            "config.py's toggles)")
    return saved


def _sync_directory(directory: Path) -> None:
    """
    Flush a directory's entries (a rename just made in it) to disk.

    Uses F_FULLFSYNC where the platform has it (macOS, whose plain fsync does
    not flush the drive's own cache), and plain fsync otherwise or when the
    filesystem refuses F_FULLFSYNC.

    Args:
        directory (Path): The directory to flush.

    Raises:
        OSError: If the directory cannot be opened or flushed.
    """
    fd = os.open(directory, os.O_RDONLY)
    try:
        full_sync = getattr(fcntl, "F_FULLFSYNC", None)
        if full_sync is not None:
            try:
                fcntl.fcntl(fd, full_sync)
                return
            except OSError:
                # Some filesystems (network or FAT volumes) refuse it: fall
                # back to fsync below
                pass
        os.fsync(fd)
    finally:
        os.close(fd)


def _saved_text(record: dict) -> str:
    """
    Render a saved-defaults record as the file's text.

    Valid JSON, laid out for a person to read: one key per line, and each
    toggle's value (the spread band and any names too) on its own key's line.

    Args:
        record (dict): The record, with _SAVED_KEYS in that order and
            "settings" holding the toggles as JSON values.

    Returns:
        str: The text, ending in a newline.

    Raises:
        ValueError: If a value is NaN or infinite (never true of a LiveSettings').
    """
    # json.dumps prints each value (a list included) on one line
    toggles = ",\n".join(f"    {json.dumps(name)}: {json.dumps(v, allow_nan=False)}"
                         for name, v in record["settings"].items())
    top = [f"  {json.dumps(key)}: {json.dumps(record[key], allow_nan=False)}"
           for key in _SAVED_KEYS if key != "settings"]
    top.append(f'  "settings": {{\n{toggles}\n  }}')
    return "{\n" + ",\n".join(top) + "\n}\n"


def _staged_live_defaults(settings: LiveSettings, source: str) -> tuple[str, LiveSettings]:
    """
    Build the saved file's text for settings and check that it reads back as them: the save check.

    The one check before a save, which save_live_defaults runs before it
    writes and stage_live_defaults runs alone. The record holds every toggle
    as live_toggle_values writes it, but that a toggle in _OPTIONAL_TOGGLES is
    left out while it is at its default (except those in
    _UNSAVED_TOGGLE_VALUES, which are always written: buy_min_days_to_close,
    as null for off, since a file that leaves it out reads it as
    BUY_MIN_DAYS_TO_CLOSE_DEFAULT, 7 days; and rebalance_wait_days, which
    has no off), and the save time is now. Its
    text is parsed exactly as read_saved_live_defaults will parse the file,
    and must read back equal to settings: LiveSettings takes some values the
    file's rules refuse (a name that is not printable, a filter too long for
    LIVE_DEFAULTS_MAX_BYTES), and such a file must never replace the one in
    place. K by days is also refused when its values were measured with
    TIME_SERIES_SAME_EVENT_LADDERS set the other way: this one rule is a
    constant of this file, so it is checked only here, and a change of it
    stops no scheduled run.

    Args:
        settings (LiveSettings): The defaults to save.
        source (str): What they were saved from (live_defaults_source's rules).

    Returns:
        tuple[str, LiveSettings]: The file's text, and the settings it reads
            back as (equal to settings; their origin names the file).

    Raises:
        LiveDefaultsError: source is refused, settings would make a file
            read_saved_live_defaults refuses or reads differently, or K by
            days was measured with TIME_SERIES_SAME_EVENT_LADDERS set the
            other way.
    """
    path = LIVE_DEFAULTS_FILE
    try:
        source = live_defaults_source(source)
    except ValueError as exc:
        raise LiveDefaultsError(f"{path}: not saved: {exc}") from exc
    days = settings.k_by_days
    if days is not None and days.rules.same_event_ladders != TIME_SERIES_SAME_EVENT_LADDERS:
        was, now = (("on", "off") if days.rules.same_event_ladders else ("off", "on"))
        raise LiveDefaultsError(
            f"{path}: not saved: K by days was measured with pairs within one event {was}, "
            f"and they are {now} now (config.TIME_SERIES_SAME_EVENT_LADDERS)")
    # JSON has no tuples or tables: the band, any names and any table of k in
    # the form the file holds them
    values = live_toggle_values(settings)
    # An optional toggle is written only when it differs from its default; a
    # read gives a missing one back as that default (_OPTIONAL_TOGGLES). A key
    # that reads as something else when missing is always written
    for name in _OPTIONAL_TOGGLES:
        if name not in _UNSAVED_TOGGLE_VALUES and values[name] == _TOGGLE_DEFAULTS[name]:
            del values[name]
    record = {
        "format": LIVE_DEFAULTS_FORMAT,
        "saved_at": datetime.now(UTC).strftime(_SAVED_AT_FORMAT),
        "source": source,
        "settings": values,
    }
    try:
        text = _saved_text(record)
        staged = _settings_from_bytes(text.encode("utf-8"))
    except (TypeError, ValueError, RecursionError) as exc:
        raise LiveDefaultsError(f"{path}: not saved: {exc}") from exc
    if staged != settings:
        raise LiveDefaultsError(
            f"{path}: not saved: it would read back as {staged!r}, not the settings given")
    return text, staged


def stage_live_defaults(settings: LiveSettings, *, source: str) -> LiveSettings:
    """
    Check that settings would save, writing nothing: save_live_defaults' own check, run alone.

    Builds the record save_live_defaults would write, renders its text,
    parses it exactly as read_saved_live_defaults will, and requires that it
    read back equal to settings (_staged_live_defaults). save_live_defaults
    runs this same check before it writes anything, so whatever one refuses
    the other refuses too, with the same message.

    Args:
        settings (LiveSettings): The defaults a save would write.
        source (str): What they would be saved from (live_defaults_source's rules).

    Returns:
        LiveSettings: The settings as the saved file would read back (equal
            to settings; their origin names the file and the save time).

    Raises:
        LiveDefaultsError: source is refused, or settings would make a file
            read_saved_live_defaults refuses or reads differently.
    """
    return _staged_live_defaults(settings, source)[1]


def save_live_defaults(settings: LiveSettings, *, source: str) -> LiveSettings:
    """
    Write settings as the saved live defaults, and return them as read back.

    Its one caller outside the tests is defaults_server's
    _App._post_confirm, on Confirm and save and on Confirm and trade. The
    record's text is first parsed exactly as read_saved_live_defaults
    will parse it, and must equal settings (the check stage_live_defaults
    runs alone: _staged_live_defaults), so a file the reader would refuse
    is never written. It is then written next to the file under a name holding
    this process id, flushed, and renamed over the file, so a reader at the
    same moment sees the old file or the new one, never part of one. The
    directory is flushed too, so the rename survives a power cut. The file is
    then read back from disk and must equal settings (the eighteen toggles;
    origin is not compared). A toggle in _OPTIONAL_TOGGLES is written only
    when it is not at its default, except one in _UNSAVED_TOGGLE_VALUES
    (buy_min_days_to_close, always written, as null for off, since a file
    that leaves it out reads as BUY_MIN_DAYS_TO_CLOSE_DEFAULT, 7 days; and
    rebalance_wait_days, always written); if the text ever left that null
    out, the check of the text above would read it back as 7 and refuse the
    save. So a file with the other ten optional toggles at their defaults
    holds the six required toggles, rebalance_wait_days and
    buy_min_days_to_close, and one saved with per-category k off holds no
    category_k key, as one saved with model mode off holds no model key,
    one saved at the widest gap no pair_choice key, one saved with K by
    days off no k_by_days key and one saved with Model rules at all pairs no
    model_rules key. Only the eighteen
    toggles' names are written.
    The version before Model rules reads a file saved at all pairs as this one
    does, and refuses one saved at "my_rules" (model_rules is an extra key there).
    The version before Pair choice and K by days reads a file saved at the
    widest gap with K by days off as this one does, and refuses one that names
    the other choice or holds a K by days table (pair_choice and k_by_days are
    extra keys there). The version before model mode likewise reads a
    file saved with both at their defaults and refuses one that holds a pin
    (model is an extra key there), and so does the version before
    per-category k, for a table (category_k). Versions older still refuse the
    always-written rebalance_wait_days as an extra key, and those from before
    same-title pairs were removed also require same_title_size_cap.

    Args:
        settings (LiveSettings): The new defaults.
        source (str): What they were saved from (live_defaults_source's rules).

    Returns:
        LiveSettings: The saved defaults as read back (origin names the file).

    Raises:
        LiveDefaultsError: source is refused, or settings would make a file
            read_saved_live_defaults refuses or reads differently (nothing is
            written in either case); the write fails; or the file on disk does
            not read back as settings.
    """
    path = LIVE_DEFAULTS_FILE
    # The save check (stage_live_defaults runs it alone): the text written is
    # exactly the text that was parsed as the reader will parse it
    text, _ = _staged_live_defaults(settings, source)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    replaced = False
    try:
        with tmp.open("w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        replaced = True
        _sync_directory(path.parent)
    except OSError as exc:
        if replaced:
            raise LiveDefaultsError(
                f"{path}: written, but its directory could not be flushed to disk ({exc}), "
                "so a power cut could still undo the save") from exc
        raise LiveDefaultsError(f"{path}: could not be written ({exc})") from exc
    finally:
        tmp.unlink(missing_ok=True)
    saved = read_saved_live_defaults()
    if saved != settings:
        raise LiveDefaultsError(f"{path}: read back as {saved!r}, not the settings written")
    return saved


def live_time_series_floor(gap_days: int, settings: LiveSettings) -> float:
    """
    Return the live time-series entry floor on pB - pA for a deadline gap.

    max(tier, band floor) with the tier floors on, the band floor alone with
    them off — through min_price_diff_for_gap with backtester._find_entry's
    keywords, so the two paths cannot disagree about a floor. It also sets the
    price-sum ceiling, 1 - floor (scanner._pair_max_sum).

    Args:
        gap_days (int): The deadline gap (scanner.pair_gap_days), 0..MAX_DEADLINE_GAP_DAYS.
        settings (LiveSettings): The run's toggles.

    Returns:
        float: The floor, in dollars.
    """
    return min_price_diff_for_gap(gap_days, spread_min=settings.spread_band[0],
                                  tier_floors=settings.tier_floors)


def time_series_spread_refusal(
    spread: float, gap_days: int, settings: LiveSettings,
) -> str | None:
    """
    Apply the live time-series spread rule: return why a spread pB - pA is refused, or None.

    The one live definition (the finder, enrichment and validate_pair_price),
    in the order and PRICE_EPSILON placement of backtester._find_entry's tests:
    strictly positive (epsilon on the REJECT side, tightening); at or above the
    entry floor (epsilon on the KEEP side, TS-09); at or under the band's
    ceiling (time_series_spread_too_wide, where that epsilon lives).

    Args:
        spread (float): pB - pA, in dollars.
        gap_days (int): The deadline gap (scanner.pair_gap_days).
        settings (LiveSettings): The run's toggles.

    Returns:
        str | None: A SPREAD_* reason, or None when the spread is admitted.
    """
    if spread <= PRICE_EPSILON:
        return SPREAD_NOT_POSITIVE
    if spread < live_time_series_floor(gap_days, settings) - PRICE_EPSILON:
        return SPREAD_BELOW_FLOOR
    if time_series_spread_too_wide(spread, settings.spread_band[1]):
        return SPREAD_ABOVE_CEILING
    return None


def pair_size_cap(pair_type: str, size_cap: float) -> float:
    """
    Return the per-trade Kelly cap for a pair of this type.

    The one definition, shared by strategy._evaluate_size (a new trade or an
    add-on), max_kelly_fraction (enrichment's depth bound and the exposure
    warning), rebalance_change_warnings, seller._trim_one (a live Kelly trim)
    and the backtester (Pass 1's size_cap_for_pair and _kelly_trim), so no
    path caps a pair differently. A time-series pair gets the per-trade cap;
    any other type (anything but the exact string "time_series") gets a cap
    of 0, which sizes nothing and sells nothing: strategy._evaluate_size then
    has a budget of 0 and refuses the pair, and kelly_trim_count sells
    nothing when the cap is not above 0.

    Args:
        pair_type (str): The pair's type.
        size_cap (float): The per-trade cap, in (0, 1].

    Returns:
        float: size_cap for a time-series pair, else 0.0.
    """
    return size_cap if pair_type == "time_series" else 0.0


def held_pair_fraction(fraction: float, held_stake: float, portfolio_value: float) -> float:
    """
    Return the fraction of the portfolio value an add-on to a held pair may take.

    An add-on buys more of a pair the account already holds: the same two
    markets, the same side on each (scanner.HeldPair), or a new pair beside a
    lone held leg whose partner has paid out, buying that market on its held
    side (the lone leg is then "the pair" below). Kelly sizes the whole
    position: the pair should hold `fraction` of the portfolio value in all,
    where `fraction` is what a new pair would get (min(Kelly f*, the pair's
    cap)). The add-on buys what is missing, and never more than a new pair
    would, so max_kelly_fraction still bounds every size the sizer returns.
    Like every trade, it then spends at most the cash: its budget is
    kelly_budget(portfolio_value, this fraction, cash), which is
    min(fraction x portfolio_value - held_stake, cash) when the pair holds
    part of its share. The one definition, read by strategy._evaluate_size,
    backtester._simulate_at_discount and main._run_prod's at-cap check.

    The held stake counts the fees paid for the pair, while the portfolio
    value does not hold them (they are spent). That leans safe: a pair that
    bought its whole share adds nothing more while prices stay where they
    were, where a stake without the fees would let it buy about one more
    contract every run, each paying a fee rounded up to the cent.

    Args:
        fraction (float): The share of the portfolio value a new pair would
            stake: min(f*, pair_size_cap(...)), in [0, 1] (0 for a pair that
            is not time-series).
        held_stake (float): What the held pair already stakes, in dollars: its
            worth plus the fees paid for it (live: HeldPair.stake_dollars, the
            worth at today's prices plus its held markets' fees, one market's
            for a lone leg; the backtest: the pair's open trades, or the lone
            leg alone, at market plus their fees).
        portfolio_value (float): The value the run sizes on, in dollars: cash
            plus open positions.

    Returns:
        float: min(fraction, fraction - held_stake / portfolio_value); 0.0 or
            less when the pair already holds at least its Kelly share, and
            0.0 when the portfolio value is not a positive, finite number or
            that difference is not a finite number (min(fraction, nan) would
            read as the full fraction, so it is tested before min).
    """
    if not (math.isfinite(portfolio_value) and portfolio_value > 0):
        return 0.0
    whole = fraction - held_stake / portfolio_value
    # Tested before min(): min(0.1, nan) is 0.1, the full share
    if not math.isfinite(whole):
        return 0.0
    return min(fraction, whole)


def max_kelly_fraction(pair_type: str, settings: LiveSettings) -> float:
    """
    Return the largest capped Kelly fraction a pair of this type sizes at under settings.

    Enrichment bounds the depth it averages with this, so a lifted cap never
    averages depth no trade can use (#51); it bounds the sizer only because
    both read the run's one LiveSettings. For a time-series pair it is
    pair_size_cap's cap, further bounded by the ceiling on f*:

    time_series: f* = 1 - k*s/(1 - c), where k is the k the pair is sized
        at (strategy.pair_k), s the mid spread (time_series_mid_spread) and
        c = pA + nB + fee at the fills. A crossed book is one whose YES ask
        sits below its own YES bid. On books neither of which is crossed by
        more than PRICE_EPSILON, the later market's midpoint is at least its
        YES bid (1 - its best NO ask, at least 1 - nB) and the earlier
        market's midpoint at most its YES ask (at most pA), each to within
        PRICE_EPSILON / 2. So
        s >= (1 - nB) - pA - PRICE_EPSILON = 1 - c + fee - PRICE_EPSILON,
        which is above 1 - c since the fee exceeds PRICE_EPSILON, and
        f* < 1 - k (f* = 1 at k = 0, which only a cell of a per-category k
        table can hold; the cap alone then bounds the size). That is why
        enrichment drops a pair whose later book has no current YES ask or
        is crossed, or whose earlier book is crossed, and why the backtest's
        Kelly gate skips a Monday whose quotes are crossed on either market.
        The k is the run's (settings.interval_discount) while per-category
        k is off. With it on, each pair is sized at the k the run's table
        gives it (pair_interval_discount), and this bound, one for every
        pair the run prices, reads the smallest k the table gives any pair
        (KTable.smallest_k): 1 minus that is the largest share any pair
        could be sized at, so no pair's book is read too shallow for its
        own k. A pair whose own k is above that smallest k can then have its
        book read deeper than its own k could buy, with three effects, none
        of which sizes it past what its own k allows. Enrichment tests its
        average fill over the deeper read, so its spread and profit checks
        can skip a pair that a read at its own k would keep, never the
        reverse. A pair whose own k cannot afford one contract pair can
        pass enrichment, and the sizer then skips it; for a new pair, one
        line names its k and where that k came from (strategy.compute_trade,
        through strategy._log_no_size: "No size fits <pair> this run at
        k ..."), a line a run with per-category k off never logs. And the
        sizer's search (strategy._solve_marginal_size)
        runs over the longer range: on a book whose sizes that pass every
        check do not run unbroken from 1 upward, it can settle on a
        different count than a run whose one k is the pair's own, more
        contracts or fewer, but never more than a read bounded at the
        pair's own k allows, since it checks every count at that k. The
        bound is 1 - k rounded to 12 places:
        1.0 - 0.8 is 0.19999999999999996, which would shift max_contracts
        down by one on round-number books. At k = 1 (with per-category k
        on, every k the table gives at 1) it is 0, and no time-series trade
        can size. In model mode (settings.model) each pair is sized at the
        k its model score gives it (model_interval_discount), which is
        always above 0 but has no smallest value known before the pairs are
        scored, so the bound reads k as 0 and the run's cap alone bounds
        the share (f* < 1 for every pair, as above). With K by days on
        (settings.k_by_days) it reads the smallest of the table's k values
        (KByDays.smallest_k), for the same reason and with the same three
        effects as per-category k's smallest.
    any other type (anything but the exact string "time_series"): 0. The
        bot trades time-series pairs only, so no other type is ever sized
        (pair_size_cap caps one at 0 too).

    It bounds an add-on to a held pair too (with settings.rebalance on):
    held_pair_fraction never gives an add-on more than a new pair would get,
    and keeps the held pair's whole position, old and new together, within
    that same share of the portfolio value (cash plus open positions, the
    held pair counted at today's prices plus the fees paid for it).

    Args:
        pair_type (str): The pair's type.
        settings (LiveSettings): The run's toggles.

    Returns:
        float: For a time-series pair, the run's cap bounded by the ceiling
            above; 0.0 for any other type.
    """
    if pair_type != "time_series":
        # The bot trades time-series pairs only: no other type is ever sized
        return 0.0
    # The lowest k any pair of the run is sized at: the run's own, with
    # per-category k or K by days on the smallest its table gives any pair, and in model
    # mode 0, since a model's k is above 0 but its smallest value is not
    # known before the pairs are scored
    if settings.model is not None:
        k = 0.0
    else:
        # LiveSettings lets at most one of the two tables be on
        table = settings.k_by_days if settings.category_k is None else settings.category_k
        k = settings.interval_discount if table is None else table.smallest_k
    return min(pair_size_cap(pair_type, settings.size_cap), round(1.0 - k, 12))


def _share_at(weighting: str, p: float, cost: float) -> float:
    """
    Return the share of the portfolio value a weighting's formula gives a pair.

    A pair costs `cost` and pays CONTRACT_PAYOUT_DOLLARS ($1) with chance p,
    else nothing. So for each dollar staked it earns (p - cost) / cost on
    average, with a standard deviation (the usual size of the swing around
    that average) of sqrt(p x (1 - p)) / cost. The two formulas follow:

    equal risk: the share whose swing is EQUAL_RISK_PER_PAIR of the portfolio
        value, which is EQUAL_RISK_PER_PAIR over that standard deviation.
    maximum Sharpe: the average return over its variance (the standard
        deviation squared), which is cost x (p - cost) / (p x (1 - p)).
        Shares in this proportion give a set of unrelated bets the most
        average return for its swing.

    It does not test that the pair has an edge: weighted_share does that
    first, and largest_weighted_share asks for equal risk at a cost of
    exactly p, where there is none.

    Args:
        weighting (str): WEIGHTING_EQUAL_RISK or WEIGHTING_MAX_SHARPE.
        p (float): The pair's chance of paying, in (0, 1].
        cost (float): What one contract pair costs with its fee, in dollars,
            above 0 and at most p.

    Returns:
        float: The share, at most 1.0. 1.0 for a certain win (p of 1), which
            has no risk to divide by, so the size cap alone decides.

    Raises:
        ValueError: If p is below 1 and the weighting is neither of the two
            (Kelly's share is worked out by the sizer, not here).
    """
    variance = p * (1.0 - p)
    if variance <= 0.0:
        # A certain win has no risk to divide by: the size cap decides
        return 1.0
    if weighting == WEIGHTING_EQUAL_RISK:
        return min(1.0, EQUAL_RISK_PER_PAIR * cost / math.sqrt(variance))
    if weighting == WEIGHTING_MAX_SHARPE:
        return min(1.0, cost * (p - cost) / variance)
    raise ValueError(f"no share rule for weighting {weighting!r}")


def weighted_share(weighting: str, p: float, cost: float) -> float:
    """
    Return the share of the portfolio value a pair gets, before the size cap.

    The rule for the two weightings besides Kelly (the WEIGHTING_ constants
    say what each does, _share_at how each is worked out). A pair that costs
    as much as it is expected to pay, or more, gets nothing under either:
    equal risk's formula alone would stake money on it.

    Args:
        weighting (str): WEIGHTING_EQUAL_RISK or WEIGHTING_MAX_SHARPE.
        p (float): The pair's chance of paying, in [0, 1].
        cost (float): What one contract pair costs with its fee, in dollars,
            above 0.

    Returns:
        float: The share, from 0.0 to 1.0: 0.0 when cost is not below p, and
            1.0 for a certain win, which leaves the size to the cap.

    Raises:
        ValueError: If a pair with an edge and a risk (cost below p, p below
            1) is asked for under any other weighting, Kelly included.
    """
    return _share_at(weighting, p, cost) if cost < p else 0.0


def largest_weighted_share(weighting: str, p: float, cost: float) -> float:
    """
    Return the most weighted_share can give a pair at this cost or any higher one.

    A larger trade buys deeper into the order books, so each of its contract
    pairs costs more than one at the best price, and a pair's share can grow
    as its cost does. This is the bound that holds at every size: a size cap
    at or above it never lowers the pair's share.

    Equal risk's share grows with the cost for as long as the pair has an
    edge, so its largest is the one at a cost of p. Maximum Sharpe's grows up
    to a cost of p / 2 and falls after it, so its largest is at p / 2, or at
    the cost given when that is already past it.

    Args:
        weighting (str): WEIGHTING_EQUAL_RISK or WEIGHTING_MAX_SHARPE.
        p (float): The pair's chance of paying, in (0, 1].
        cost (float): The least one contract pair costs with its fee, in
            dollars: above 0 and below p, a pair with an edge.

    Returns:
        float: The largest share, at most 1.0.

    Raises:
        ValueError: If p is below 1 and the weighting is any other, Kelly
            included.
    """
    return _share_at(weighting, p,
                     p if weighting == WEIGHTING_EQUAL_RISK else max(cost, p / 2.0))


# ── Selling a held position early ─────────────────────────────────────────────
#
# A position (a held pair, with everything added to it) is sold once its
# realized profit (what selling it at the bids would return, after the sale's
# fees, less its cost) has been at least a set share of its potential profit
# (what it pays if it wins, less its cost) at every daily check. Live selling
# (seller.plan_sales) decides with the first three functions below, and the backtest
# with take_profit_reached, days_to_maturity and days_left_reached (through
# backtester._sells_at, _days_left and _far_enough), so the two never apply
# different arithmetic. The last, days_left_reached, is also "Rebalance until":
# how near maturity a held position may still be trimmed or added to, read from
# days_to_maturity's answer, live and in the backtest's walk alike.

def take_profit_reached(sell_at: float, realized: float, potential: float) -> bool:
    """
    Whether a position has realized at least `sell_at` of its potential profit at one check.

    Never with no potential profit (potential <= 0). PRICE_EPSILON of slack
    keeps a profit exactly on the level from failing on float noise. True at a
    level means true at every lower one, which the backtest's shortcut over
    many sell levels (backtester._sale_reach) relies on.

    Args:
        sell_at (float): The share of potential profit to sell at, in (0, 1].
        realized (float): Realized profit, in dollars.
        potential (float): Potential profit, in dollars.

    Returns:
        bool: True when the position has reached `sell_at` at this check.
    """
    return potential > 0 and realized >= sell_at * potential - PRICE_EPSILON


def reached_every_check(sell_at: float, profits) -> bool:
    """
    Whether a position reached `sell_at` of its potential profit at every daily check.

    take_profit_reached at each check (TAKE_PROFIT_HOLD_DAYS of them in a
    sale). False with no checks: a position never valued is not sold. The
    backtest applies the same test through its own backtester._reached_every_day,
    which a test pins equal to this one.

    Args:
        sell_at (float): The share of potential profit to sell at, in (0, 1].
        profits: (realized, potential) profit in dollars at each check, any iterable.

    Returns:
        bool: True when there is at least one check and every one reaches `sell_at`.
    """
    checks = list(profits)
    return bool(checks) and all(take_profit_reached(sell_at, realized, potential)
                                for realized, potential in checks)


def days_to_maturity(close_dates, day: date) -> int | None:
    """
    Days from `day` to the date a position's last market stops trading: its days to maturity.

    The latest close date less `day`, in whole calendar days: 0 when the last
    market closes on `day`, negative when it closed before `day`. The sell rule's
    optional minimum of days reads it. Dates only: subtracting two datetimes
    counts whole 24-hour spans, which can be a day short, so pass each Kalshi
    timestamp's UTC date.

    Args:
        close_dates: Each market's close date (a datetime.date), or None when
            unknown, in any iterable.
        day (date): The date the position is checked on.

    Returns:
        int | None: The days left; None when there are no close dates or any
            is unknown (such a position is never sold under a minimum).

    Raises:
        TypeError: When `day` or a close date is a datetime.
    """
    dates = list(close_dates)
    # datetime is a subclass of date, so it must be refused by name
    if isinstance(day, datetime) or any(isinstance(d, datetime) for d in dates):
        raise TypeError("days_to_maturity reads calendar dates, not datetimes: "
                        "pass each timestamp's UTC date")
    if not dates or any(d is None for d in dates):
        return None
    return (max(dates) - day).days


def days_left_reached(left: int | None, min_days: int | None) -> bool:
    """
    Whether a position with `left` whole days to maturity is far enough from it.

    The test behind "Rebalance until" (LiveSettings.rebalance_min_days_to_maturity):
    a held position is rebalanced (a Kelly trim, or an add-on) only while its
    later market closes at least `min_days` days from today. Always True with
    no minimum; never with an unknown number of days, so a position whose
    close date cannot be read is not rebalanced under a minimum. Live
    rebalancing asks it (seller._too_near_maturity), and so does the
    backtest's walk (backtester._simulate_at_discount, on the days
    _rebalance_days_left gives), its take-profit sale's minimum of days
    (backtester._far_enough) and RebalanceSweep.maturity_grid, of the days a
    run recorded, to tell which of its runs are one; a live sale's minimum
    applies the same test in its own code (seller._plan_one).

    Args:
        left (int | None): Whole days from today to the position's latest close
            date (days_to_maturity), or None when a close date is unknown.
        min_days (int | None): The fewest days left that still allow it, or None
            for no minimum.

    Returns:
        bool: True when there is no minimum, or `left` is known and at least `min_days`.
    """
    return min_days is None or (left is not None and left >= min_days)


def closes_far_enough(closes, now: datetime, min_days: int | None) -> bool:
    """
    Whether every market a purchase would buy closes at least `min_days` days after `now`.

    The test behind "Skip if closing within" (LiveSettings.buy_min_days_to_close):
    a pair, new or an add-on, is bought only when each of its markets stops
    trading (its close) at least `min_days` whole 24-hour spans after the
    moment the bot looks, which a live run takes once, when it reads the
    markets. Exactly `min_days` passes. Always True with no minimum; False
    when there is no close or any close is unknown or has no time zone, so a
    purchase whose close cannot be read is not made. Because every close
    must pass, the earliest one decides. Live runs ask it through
    scanner.filter_markets_closing_far_enough (the markets the time-series
    finder may pair) and through main._run_prod's add-on step (the held
    pairs and lone legs a run may add to). The backtest asks it in
    backtester._find_entry, at each Monday entry checkpoint (the moment the
    backtest looks), on each leg's backtester._buy_rule_close: the scheduled
    close a live run would have read where one is carried, else the start
    of the last day the market's wording includes, never the close Kalshi
    recorded. Sales and trims never ask it.

    Args:
        closes: Each market's close (a tz-aware datetime), or None when unknown, in any iterable.
        now (datetime): The moment the bot looks (tz-aware, any zone).
        min_days (int | None): The fewest days, or None for no minimum.

    Returns:
        bool: True when there is no minimum, or every close is known and on or after now + min_days.

    Raises:
        ValueError: When `now` has no time zone (a caller's mistake).
    """
    if min_days is None:
        return True
    if now.tzinfo is None:
        raise ValueError("closes_far_enough needs a tz-aware now")
    # In UTC, so a day is always 24 hours, even across a clock change
    cutoff = now.astimezone(UTC) + timedelta(days=min_days)
    moments = list(closes)
    return bool(moments) and all(
        isinstance(close, datetime) and close.tzinfo is not None and close >= cutoff
        for close in moments)


# ── Trimming a held pair to its Kelly size ────────────────────────────────────
#
# A held pair (the same two markets, one side of each, in equal counts) can
# grow past the share of the portfolio Kelly would give it: its price rises,
# or the rest of the portfolio shrinks. Trimming sells part of it back down.
# A live trim (seller._trim_one) takes a lone leg whose partner has paid out the
# same way: the partner is read at its settlement price (settled_bids), so the
# leg is the position.
# The pair is priced at what selling it returns now (the bids, less the
# sale's fee), not at what buying it costs, so the size a run sells down to
# sits above the size it would buy up to (held_pair_fraction), and a run
# never sells and buys the same pair over the same prices.
#
# The first three functions below are the sizing rule. The backtest
# (backtester._kelly_trim) and live trims (seller._trim_one) share them; they
# live here, not in strategy.py, so seller.py may import them. Then:
# - kelly_trim_bids (live only) drops bids too far below a held side's best
#   bid (the backtest's modeled ladder already ends there);
# - pair_price_move and price_move_reached ask whether the pair's price has
#   moved far enough, up or down, since its last trade for a rebalance (a
#   trim or an add-on) to be considered;
# - rebalance_rested asks whether enough calendar days have passed since
#   that trade (rebalance_min_days checks the number of days; trade_day,
#   live only, turns a time into a day on the bot's clock). It compares two
#   plain dates and reads no schedule, so the answer is the same however
#   often a run happens.

# A whole count that float arithmetic left a hair short still counts as whole:
# this much is added before rounding down, plus this share of the count
# itself, since the error of a float division grows with its result
_TRIM_COUNT_SLACK = 1e-9
_TRIM_COUNT_RELATIVE_SLACK = 1e-12
# How many counts above the one halving settles on kelly_trim_count also
# tries: a fee rounded up to the cent weighs more on a small sale, so a count
# can be wanted where a slightly smaller one is not
_TRIM_COUNT_SCAN = 32


def held_pair_win_prob(pair_type: str, yes_ask_a: float, no_ask_a: float,
                       yes_ask_b: float, no_ask_b: float, k: float) -> float | None:
    """
    Return the chance a held pair pays, read at today's four quotes.

    The same model a new trade is sized with: a time-series pair (market A
    the earlier deadline, B the later) pays unless the event lands between
    its two deadlines, a chance of k times the mid spread
    (time_series_mid_spread, time_series_profit_prob). The bot trades
    time-series pairs only, so any other pair type (anything but the exact
    string "time_series") has no chance this can read, whatever its quotes.

    Both Kelly trims reach this through held_pair_kelly_prob, at the pair's
    own k, and both keep a pair whose chance is None: a live Kelly trim
    (seller._trim_one, only with a pair scanner.held_pair_kind reads as
    time-series) logs one "Not trimming" line and plans no sale, and the
    backtest's (backtester._kelly_trim, on the time-series trades the
    backtest holds) sells nothing. held_pair_kelly_prob hands a None from
    here on to its caller unchanged.

    Args:
        pair_type (str): The pair's type.
        yes_ask_a (float): Market A's best YES ask, in dollars.
        no_ask_a (float): Market A's best NO ask (1 minus its best YES bid).
        yes_ask_b (float): Market B's best YES ask.
        no_ask_b (float): Market B's best NO ask.
        k (float): The share of the mid spread the forecast believes: in
            [0, 1] as a run's k (never 0) or a per-category k table's cell
            (which can be 0); in model mode above 0 with no upper limit, the
            k at which the forecast is the model's chance
            (held_pair_kelly_prob, model_interval_discount).

    Returns:
        float | None: The chance, in [0, 1] (in model mode, the model's
            chance within MODEL_PROBABILITY_BOUNDS). None for any other pair type,
            and for a time-series pair whose chance cannot be read, as a new
            trade of it would not be sized: a quote or k is not a finite
            number, a market's book is crossed (its YES ask sits below its
            own YES bid), or the mid spread is not above zero (the model
            would read that as a sure win; scanner.pair_mid_spread refuses it
            the same way).
    """
    if pair_type != "time_series":
        # The bot trades time-series pairs only: no chance to read
        return None
    quotes = (yes_ask_a, no_ask_a, yes_ask_b, no_ask_b)
    # Tested first: a quote that is not a number would read as a mid spread
    # of zero, which the model takes as a sure win
    if not all(math.isfinite(quote) for quote in (*quotes, k)):
        return None
    if (yes_ask_a + no_ask_a < 1.0 - PRICE_EPSILON
            or yes_ask_b + no_ask_b < 1.0 - PRICE_EPSILON):
        return None
    spread = time_series_mid_spread(yes_ask_a, no_ask_a, yes_ask_b, no_ask_b)
    if not spread > PRICE_EPSILON:
        return None
    return time_series_profit_prob(spread, k)


def pair_interval_discount(settings: LiveSettings, category: str | None,
                           mid_spread: float | None, model_p=None, *,
                           gap_days: int | None) -> float | None:
    """
    Return the k one time-series pair is sized and trimmed at under the run's settings; None if none.

    The run's k (settings.interval_discount) while per-category k, K by days
    and model mode are off, whatever the days between the deadlines. With K
    by days on (settings.k_by_days), the k of the group those days fall in
    (KByDays.lookup): the group's own, or that of all pairs together; None
    when the days cannot be read or are above every group. With
    per-category k on, the k the run's table gives the
    pair's category in the band of its mid spread (KTable.lookup): the
    cell's own k-hat, its band's k, or the overall k; None when the pair has
    no category or no usable mid spread. In model mode (settings.model), the
    k at which the forecast is the model's chance model_p
    (model_interval_discount); None when the pair has no score or no usable
    mid spread. On None the sizer sizes nothing for the pair and a Kelly
    trim trims nothing. The sizer (strategy.compute_trade,
    through strategy.pair_k, for a new pair or an add-on to a held one)
    reads a pair's k here, as do a live Kelly trim (seller._trim_one,
    through held_pair_kelly_prob) and the sell warnings
    (rebalance_change_warnings), so none of them reads it differently. The
    backtest reads it in five places: its simulation's Kelly gate
    (backtester._simulate_at_discount) calls it at each candidate Monday,
    and its sizing (the live sizer, through backtester._size_trade) and
    its Kelly trims (backtester._kelly_trim, through held_pair_kelly_prob)
    read it, each with that day's settings: the simulation's own on a
    single-k run, a copy of them holding that day's per-category k table,
    or in a Models-tab model replay a copy holding the pin of the trained
    model whose forecasts it reads, with that day's forecast for the pair
    as model_p at the gate (the candidate carries it to the sizer as
    CandidatePair.model_p) and at each trim; per-category k's forecast
    scores (backtester._category_k_results) read each scored candidate's k
    here, under the table of the Monday that priced it; and the Models
    tab's scores of the saved settings (backtester._saved_forecasts) read
    each scored hour's k here, under the saved settings or a copy holding
    the table of the hour's month. The log lines that name a
    pair's k (pair_k_text) do not call it: they read the same cell
    themselves, through KTable.lookup, and a test holds the k they name
    equal to this one's.

    Args:
        settings (LiveSettings): The run's toggles (in the backtest, that
            day's: the simulation's own, a copy holding that day's table, or
            in a model replay a copy holding the model's pin; per-category
            k's forecast scores hand settings holding the table of the
            Monday that priced the candidate, and the saved settings' scores
            the saved settings or a copy holding the table of the hour's
            month).
        category (str | None): The pair's Kalshi category; None when it has
            none (its series is not in Kalshi's category listing).
        mid_spread (float | None): The pair's mid spread, in dollars
            (time_series_mid_spread); None when it has none.
        model_p: In model mode, the pinned model's chance that the pair pays
            (scanner.CandidatePair.model_p for a buy, a trim's ModelScore.p,
            and in the backtest only a model replay's forecast for the pair
            that day), or None when the pair has no score. Must be None
            while model mode is off.
        gap_days (int | None): The whole days between the pair's two
            deadlines, counted as scanner.pair_gap_days counts a pair to buy
            (scanner.known_gap_days and held_pair_gap_days; in the backtest,
            the days _find_entry recorded), or None when they cannot be
            read. Only K by days reads them: with it off they are not looked
            at, so None changes no k. It has no default, so every caller
            says what the days are, or that there are none to give.

    Returns:
        float | None: The k: in [0, 1] as the run's k (in (0, 1]) or a
            table's cell; in model mode above 0 with no upper limit. None
            with per-category k on and no category or no band for the pair,
            with K by days on and days it has no group for, and in model
            mode with no score or no usable mid spread.

    Raises:
        ValueError: If model_p is not None while model mode is off: a score
            with no model to read it is a caller's mistake, never a k.
    """
    if settings.model is not None:
        # Model mode: the k at which 1 - k x mid spread is the model's chance
        return model_interval_discount(model_p, mid_spread)
    if model_p is not None:
        raise ValueError(f"a model's chance (model_p {model_p!r}) was given while model "
                         "mode is off")
    if settings.category_k is not None:
        cell = settings.category_k.lookup(category, mid_spread)
        return None if cell is None else cell.k
    if settings.k_by_days is None:
        # The run's one k, before the days are looked at: with K by days off,
        # days that cannot be read change nothing
        return settings.interval_discount
    group = settings.k_by_days.lookup(gap_days)
    return None if group is None else group.k


def model_chance_text(model_p, mid_spread) -> str | None:
    """
    Word the chance a model's score prices a pair at, and the k that gives it, for a log line.

    The one wording of a model's chance: pair_k_text names it after the
    model's name in model mode (the sizer's "No size fits" line and a live
    Kelly trim's check line), and strategy's add-on lines end with it. The
    chance is the one the forecast prices the pair at, 1 - k x mid spread,
    which is the model's own held within MODEL_PROBABILITY_BOUNDS
    (model_interval_discount). The chance and the mid spread are written to
    three decimals, so the bounds (0.001 and 0.999) and a mid spread under
    a cent read as they are; the k to two, as per-category k's lines write it.

    Args:
        model_p: The model's chance the pair pays, as pair_interval_discount
            is handed it.
        mid_spread: The pair's mid spread, in dollars (time_series_mid_spread).

    Returns:
        str | None: E.g. "p 0.830 (k 1.42 at mid spread 0.120)"; None when
            the score or the mid spread gives no k (model_interval_discount's
            None).
    """
    # The k pair_interval_discount gives the pair in model mode, through the same rule
    k = model_interval_discount(model_p, mid_spread)
    if k is None:
        return None
    return f"p {1.0 - k * mid_spread:.3f} (k {k:.2f} at mid spread {mid_spread:.3f})"


def no_days_group_text(gap_days: int | None) -> str:
    """
    Say why the days between a pair's deadlines give it no k while K by days is on, for a log line.

    The one wording, for a pair not bought or added to (strategy._no_k_text)
    and a held one not trimmed (seller._trim_one).

    Args:
        gap_days (int | None): The days KByDays.lookup found no group for;
            None when they cannot be read.

    Returns:
        str: E.g. "45 days between its deadlines, more than K by days covers".
    """
    if gap_days is None:
        return "the days between its deadlines cannot be read"
    return f"{gap_days} days between its deadlines, more than {K_BY_DAYS_LABEL} covers"


def pair_k_text(settings: LiveSettings, category: str | None,
                mid_spread: float | None, model_p=None, *,
                gap_days: int | None) -> str | None:
    """
    Word the k per-category k, K by days or model mode gives a pair, and its source, for a log line.

    The one wording of a pair's k and its source, so the lines that name it
    never word it differently: the sizer's line for a new pair no size fits
    (strategy._log_no_size), the line for a held pair not added to
    (strategy._log_no_add_on) and a live Kelly trim's check line
    (seller._trim_one). In model mode it names the pinned model (its name
    and the first 8 digits of its fingerprint), the chance the pair is
    priced at, and the k and mid spread that give it
    (model_interval_discount, which pair_interval_discount calls), or says
    the pair has no score. With per-category k on it reads the same cell
    pair_interval_discount reads (KTable.lookup), so the k it names is the
    k the pair was sized or trimmed at. That k comes from one of three places:
      - the cell's own k: the k-hat the backtest measured on that category's
        candidate pairs in that band of mid spread;
      - the band's k: every category's candidates in that band together,
        for a category whose cell holds too few candidates or one the table
        has no row for;
      - the overall k: every candidate, for a band that holds none.
    With K by days on it names the group of days the pair falls in, whose k
    is the group's own or that of all pairs together.

    Args:
        settings (LiveSettings): The run's toggles.
        category (str | None): The pair's Kalshi category; None when it has none.
        mid_spread (float | None): The pair's mid spread, in dollars
            (time_series_mid_spread); None when it has none.
        model_p: In model mode, the model's chance the pair pays, as handed
            to pair_interval_discount; None when the pair has no score.
        gap_days (int | None): The days between the pair's deadlines, as
            handed to pair_interval_discount; None when they cannot be read.
            Only K by days' words read them. No default, as there.

    Returns:
        str | None: With per-category k on, e.g. "k 0.62 ('Politics' in
            band 0.2-0.4: the cell's own k)", the k to two decimals; None
            when the table gives the pair no k (pair_interval_discount's
            None). With K by days on, e.g. "k 0.620 (0-7 days between
            deadlines: the group's own k)", the k to three decimals (one
            that is nearly 1 must not read as 1), and None for no k likewise. In
            model mode, e.g. "model Logit 1a2b3c4d: p 0.830 (k
            1.42 at mid spread 0.120)" (model_chance_text's words), or
            "model Logit 1a2b3c4d: no score" when model_p is None, or "...:
            no usable score (p ... at mid spread ...)" when the score or the
            mid spread gives no k. None while all three are off, so a line of a
            run at its one k names no k and no source.
    """
    if settings.model is not None:
        pin = settings.model
        label = f"model {MODEL_NAMES[pin.kind]} {pin.digest[:8]}"
        if model_p is None:
            return f"{label}: no score"
        # The chance, and the k pair_interval_discount gives the pair from it
        chance = model_chance_text(model_p, mid_spread)
        if chance is None:
            return f"{label}: no usable score (p {model_p!r} at mid spread {mid_spread!r})"
        return f"{label}: {chance}"
    if settings.k_by_days is not None:
        group = settings.k_by_days.lookup(gap_days)
        if group is None:
            return None
        days = next(days for days in DEADLINE_GAP_GROUPS if days[0] <= gap_days <= days[1])
        source = ("the group's own k" if group.source == "own"
                  else "the k of all pairs, as the group has too few or none that lost")
        return f"k {group.k:.3f} ({gap_group_label(days)} between deadlines: {source})"
    if settings.category_k is None:
        return None
    table = settings.category_k
    cell = table.lookup(category, mid_spread)
    band = category_k_band(mid_spread)
    if cell is None or band is None:
        return None
    # Whether the table has a row for the category (lookup otherwise reads the band's cell)
    named = any(name == category for name, _ in table.cells)
    if named and cell.source == "own":
        source = "the cell's own k"
    elif table.bands[band].source == "overall":
        # A band with no candidates: its k, which every cell in it without
        # its own reads, is the overall k
        source = "the overall k, as the band holds no candidates"
    elif named:
        source = "the band's k, as the cell holds too few candidates"
    else:
        source = "the band's k, as the table has no row for this category"
    return f"k {cell.k:.2f} ({category!r} in {_k_band_text(band)}: {source})"


def held_pair_kelly_prob(pair_type: str, yes_ask_a: float, no_ask_a: float,
                         yes_ask_b: float, no_ask_b: float, *,
                         settings: LiveSettings, category: str | None,
                         model_p, gap_days: int | None) -> float | None:
    """
    Return held_pair_win_prob at the pair's own k, read at these four asks' mid spread.

    What both Kelly trims read, a live run's (seller._trim_one) and the
    backtest's (backtester._kelly_trim, with that day's settings): the
    chance a held pair pays, which decides how much of it Kelly lets the run
    keep. The pair's
    k is pair_interval_discount's, at the mid spread of the same four asks
    held_pair_win_prob reads, so the band the k comes from and the chance
    it prices always come from one set of quotes. With per-category k off
    it returns exactly what held_pair_win_prob returns at the run's k, for
    any input: a pair of another type, or a quote that is not a finite
    number, reads as no chance before any mid spread is worked out, as
    there. In model mode the k is the one at which the forecast is the
    model's chance model_p, so it returns that chance (held within
    MODEL_PROBABILITY_BOUNDS, to float rounding), or None when the pair has
    no score. model_p and gap_days have no default, so every caller says
    what score, if any, it trims at, and how far apart the pair's deadlines
    are.

    Args:
        pair_type (str): The pair's type.
        yes_ask_a (float): Market A's (the earlier deadline's) best YES ask, in dollars.
        no_ask_a (float): Market A's best NO ask (1 minus its best YES bid).
        yes_ask_b (float): Market B's (the later deadline's) best YES ask.
        no_ask_b (float): Market B's best NO ask.
        settings (LiveSettings): The run's toggles (in the backtest, that
            day's: the simulation's own, or a copy holding that day's table).
        category (str | None): The pair's Kalshi category; None when it has none.
        model_p: In model mode, the model's chance the pair pays (a live
            trim's ModelScore.p, once quotes_held passed; a backtest model
            replay's trim, that day's forecast for the pair), or None when
            the pair has no score. Always None while model mode is off.
        gap_days (int | None): The days between the pair's deadlines, handed
            on to pair_interval_discount (a live trim's from
            scanner.held_pair_gap_days, the backtest's from the trade's own
            deadline_gap_days); None when they cannot be read.

    Returns:
        float | None: The chance, in [0, 1]; None when the pair has no k
            (pair_interval_discount) or held_pair_win_prob reads no chance.

    Raises:
        ValueError: If model_p is not None while model mode is off
            (pair_interval_discount).
    """
    # held_pair_win_prob's own first two refusals, in its order, so a quote it
    # turns away never reaches the mid spread below
    if pair_type != "time_series":
        return None
    if not all(math.isfinite(quote) for quote in (yes_ask_a, no_ask_a, yes_ask_b, no_ask_b)):
        return None
    spread = time_series_mid_spread(yes_ask_a, no_ask_a, yes_ask_b, no_ask_b)
    k = pair_interval_discount(settings, category, spread, model_p=model_p, gap_days=gap_days)
    return None if k is None else held_pair_win_prob(
        pair_type, yes_ask_a, no_ask_a, yes_ask_b, no_ask_b, k)


def settled_bids(result: str) -> tuple[float, float]:
    """
    Return the (YES bid, NO bid) a paid-out market reads as: its settlement price.

    A Kelly trim of a lone leg (the later market of a time-series pair, still
    held after the earlier market paid out) reads the paid-out market this way,
    so the pair arithmetic runs unchanged: held_pair_win_prob takes each ask as
    1 minus the other side's bid (a market that settled "no" has a YES ask of 0
    and a NO ask of 1), and the side held there adds its bid, $0 when that side
    lost, to what selling the pair fetches. The live Kelly trim of a lone leg
    (seller._trim_one) and the backtest's (backtester._fresh_bids) read it.

    Args:
        result (str): How the market settled, "yes" or "no".

    Returns:
        tuple[float, float]: (1.0, 0.0) for "yes", (0.0, 1.0) for "no".

    Raises:
        ValueError: For a result other than "yes" or "no".
    """
    if result == "yes":
        return (1.0, 0.0)
    if result == "no":
        return (0.0, 1.0)
    raise ValueError(f"a settled market's result must be 'yes' or 'no', got {result!r}")


def kelly_hold_fraction(win_prob: float, sale_value: float) -> float:
    """
    Return the share of the portfolio value Kelly lets a held pair keep.

    Keeping one contract pair that could be sold now for sale_value is the
    same bet as buying it at that price: it pays CONTRACT_PAYOUT_DOLLARS with
    chance win_prob and nothing otherwise. Kelly's share for that bet is
    (win_prob x payout - sale_value) / (payout - sale_value). It falls as the
    sale value rises, and is zero once selling returns at least what keeping
    the pair is expected to pay.

    Args:
        win_prob (float): The chance the pair pays (held_pair_win_prob).
        sale_value (float): What selling one contract pair returns now, after
            the sale's fee, in dollars.

    Returns:
        float: The share, in [0, 1]. 1.0 (keep everything) when either number
            is not finite or the sale would return nothing; 0.0 (keep
            nothing) when the sale value is at least win_prob x the payout,
            or at least the payout itself.
    """
    if not (math.isfinite(win_prob) and math.isfinite(sale_value)) or sale_value <= 0:
        return 1.0
    edge = win_prob * CONTRACT_PAYOUT_DOLLARS - sale_value
    # The second test also keeps the division below away from zero
    if edge <= 0 or sale_value >= CONTRACT_PAYOUT_DOLLARS:
        return 0.0
    return min(1.0, edge / (CONTRACT_PAYOUT_DOLLARS - sale_value))


class KellyTrim(NamedTuple):
    """
    What kelly_trim_count decided for one held pair.

    Attributes:
        sell (int): Contract pairs to sell; 0 keeps the whole position.
        cap_free_from (float): A size cap that settles whether the cap
            mattered: when the cap the decision was made under is at or
            above it, the decision is the one made with no cap at all (and
            so the one made under any other cap at or above it). When the
            cap is below it, the cap shaped the decision and the number says
            nothing more. The backtest's size-cap sweep reads it to know
            which caps share one simulation; a caller with one cap can
            ignore it.
    """
    sell: int
    cap_free_from: float


def kelly_trim_count(count: int, portfolio_value: float, win_prob: float, cap: float,
                     top_value: float,
                     net_sale: Callable[[int], float | None]) -> KellyTrim:
    """
    Return how many contract pairs of a held pair to sell so the rest is within its Kelly share.

    The pair may keep min(cap, kelly_hold_fraction) of the portfolio value,
    each contract pair counted at what selling it returns. At one price per
    pair that fixes how many pairs it wants sold. Two steps:
      1. At the best bids (top_value per pair): the pairs it wants sold there
         are the most this ever sells.
      2. A sale of several pairs walks down the bids, so it returns less per
         pair than the best bids do (net_sale). A worse price both raises the
         share Kelly lets the pair keep and makes each pair count for less,
         so fewer pairs are wanted sold. The answer is a sale that is still
         wanted at its own price: selling that many returns a price per pair
         at which the pair wants at least that many sold. A count the bids
         cannot take is never the answer.
    So a thin or steep book sells fewer, never more. The search halves its
    way to a count that is still wanted next to one that is not, then tries
    the _TRIM_COUNT_SCAN counts above it, largest first, because fees
    rounded up to the cent make a few-pair sale cost more per pair than a
    slightly larger one. Whatever count comes back was itself checked. It is
    the largest still-wanted count whenever a larger sale never becomes
    wanted again; where rounding breaks that, it can be a smaller one.

    Why cap_free_from is right: write share for kelly_hold_fraction at a
    price and held for count x that price / portfolio_value. A cap c changes
    how many pairs are wanted sold at that price only when c is below both:
    with c >= share the cap is not the smaller of the two, and with c >= held
    the pair keeps every contract with or without the cap. cap_free_from is
    the largest min(share, held) over every price this call looked at, so
    under a cap at or above it every step went as it would with no cap.

    Args:
        count (int): Contract pairs held.
        portfolio_value (float): The value the run sizes on, in dollars: cash
            plus open positions.
        win_prob (float): The chance the pair pays (held_pair_win_prob), a
            number: a pair whose chance cannot be read is not passed here.
        cap (float): The pair's size cap (pair_size_cap), in [0, 1]: the
            per-trade cap for a time-series pair, 0 for any other type, which
            sells nothing.
        top_value (float): What selling one contract pair at the best bids
            returns, after the fee, in dollars.
        net_sale (Callable[[int], float | None]): pairs -> what selling that
            many returns in all, after fees; None when the bids hold fewer.
            It is asked only about counts from 1 to `count`.

    Returns:
        KellyTrim: The pairs to sell and the cap the decision stops depending
            on. Sells nothing when count is not above 0, when portfolio_value
            or top_value is not a positive, finite number, when win_prob is
            not finite, when cap is not above 0, or when no sale returns
            anything.
    """
    # `not ... > 0` is also true for NaN
    if (count <= 0 or not (math.isfinite(portfolio_value) and portfolio_value > 0)
            or not (math.isfinite(top_value) and top_value > 0)
            or not math.isfinite(win_prob) or not cap > 0):
        return KellyTrim(0, 0.0)
    # min(share, held) at every price looked at (see the docstring)
    levels = []

    def wanted(value: float) -> int:
        """How many pairs the pair wants sold when each counts at `value`."""
        share = kelly_hold_fraction(win_prob, value)
        levels.append(min(share, count * value / portfolio_value))
        kept = min(cap, share) * portfolio_value / value
        keep = math.floor(kept * (1.0 + _TRIM_COUNT_RELATIVE_SLACK) + _TRIM_COUNT_SLACK)
        return max(0, count - keep)

    def still_wanted(pairs: int) -> bool:
        """Whether a sale of `pairs` is still wanted at the price it would get."""
        proceeds = net_sale(pairs)
        if proceeds is None or not (math.isfinite(proceeds) and proceeds > 0):
            return False
        return wanted(proceeds / pairs) >= pairs

    most = wanted(top_value)
    if most == 0 or still_wanted(most):
        return KellyTrim(most, max(levels))
    # Selling nothing is always allowed; `most` is not wanted at its own price
    low, high = 0, most
    while high - low > 1:
        middle = (low + high) // 2
        if still_wanted(middle):
            low = middle
        else:
            high = middle
    # The counts just above, largest first (`most` itself was tried above)
    for pairs in range(min(most - 1, low + _TRIM_COUNT_SCAN), low, -1):
        if still_wanted(pairs):
            return KellyTrim(pairs, max(levels))
    return KellyTrim(low, max(levels))


def kelly_trim_bids(ladder, max_drop: float) -> list:
    """
    Return the bids of a held side that a live Kelly trim may sell into.

    Keeps only the bids within max_drop of the best bid (always kept), so a
    trim never sells into a gap in the book: under a binding size cap the
    rule (kelly_trim_count) would otherwise sell past one 42c bid into a stub
    bid at 2c. A bid exactly max_drop below the best is kept, within float
    noise. seller._trim_one calls it on each held side.

    Args:
        ladder: One side's bids, [[price in dollars, quantity], ...], best
            first, as scanner.bid_ladder returns them.
        max_drop (float): The reach in dollars (KELLY_TRIM_MAX_BID_DROP as the
            calling module holds it); 0 keeps only the best bid's price.

    Returns:
        list: The kept levels (the same level objects), in ladder order;
            empty for an empty ladder.

    Raises:
        ValueError: When max_drop is a bool, or not a finite number at least 0.
    """
    if (isinstance(max_drop, bool) or not isinstance(max_drop, numbers.Real)
            or not math.isfinite(max_drop) or max_drop < 0):
        raise ValueError("KELLY_TRIM_MAX_BID_DROP must be a finite number at least 0, "
                         f"got {max_drop!r}")
    if len(ladder) == 0:
        return []
    lowest = ladder[0][0] - max_drop - PRICE_EPSILON
    return [level for level in ladder if level[0] >= lowest]


def pair_price_move(price_then: float, price_now: float) -> float:
    """
    Return how far a held pair's total price has moved since the last trade on it (now less then).

    A pair's total price is the price of the side held on each of its two
    markets, added: YES on the earlier market plus NO on the later one, for
    a time-series pair. (For a lone leg, one held market whose partner has
    paid out, it is that one market's price.) Both prices must be the same
    kind of quote (two asks, say), so the gap between a market's bid and ask
    never reads as a move. This is the one place the sign is decided: a
    caller hands in the two prices and never subtracts them itself.

    Args:
        price_then (float): The pair's total price at the last trade on it
            (its purchase, an add-on or an earlier trim), in dollars.
        price_now (float): The pair's total price now, in dollars.

    Returns:
        float: price_now less price_then, in dollars: above zero for a rise,
            below zero for a fall.
    """
    return price_now - price_then


def price_move_reached(move: float, min_move: float | None) -> bool:
    """
    Return whether a held pair's price has moved far enough, up or down, for a rebalance.

    A rebalance is an add-on to a held pair or a Kelly trim of one. With a
    minimum set, a pair is added to or trimmed only once its total price is
    at least that far above or below where it stood at the last trade on it:
    a rise and a fall of the same size count alike. The comparison allows
    PRICE_EPSILON of float noise, so a move that is exactly the minimum
    (0.87 - 0.62 against 0.25, or 0.62 - 0.87) passes.

    Args:
        move (float): How far the pair's total price has moved
            (pair_price_move), in dollars; negative for a fall.
        min_move (float | None): The least move a rebalance needs, in
            dollars; None for no minimum.

    Returns:
        bool: True with no minimum, whatever the move. With one: whether the
            move's size is at least the minimum. False when the move or the
            minimum is not a number.
    """
    if min_move is None:
        return True
    # abs of NaN is NaN, which compares False and holds the add-on or trim back
    return math.isfinite(min_move) and abs(move) >= min_move - PRICE_EPSILON


def rebalance_min_days(days, name: str = "REBALANCE_MIN_DAYS_SINCE_TRADE") -> int:
    """
    Check the days a held pair must go without a trade before a rebalance, and return them.

    The wait applies to Kelly trims and to add-ons alike. A live run's wait
    is its settings' rebalance_wait_days (one of REBALANCE_WAIT_DAYS_CHOICES,
    which LiveSettings already checked); the seller checks it here again
    before any request, so a value that slipped past stops the run instead
    of shortening the wait. The backtest checks each wait it simulates here
    too, and rebalance_rested checks the one it is given.

    Args:
        days: A whole number from 0 (no wait) to
            REBALANCE_MIN_DAYS_SINCE_TRADE_MAX. A bool, a float (even 7.0)
            and a numpy duration (timedelta64) are refused.
        name (str): What the error calls the number: the constant or the
            setting it was read from.

    Returns:
        int: The same number of days, as a plain int.

    Raises:
        ValueError: When `days` is anything else.
    """
    whole = None
    if not isinstance(days, bool) and isinstance(days, numbers.Integral):
        try:
            # Not int(): numpy counts a timedelta64 as a whole number, and
            # int() would read one in months or nanoseconds as that many days.
            # operator.index refuses every duration with a TypeError
            whole = operator.index(days)
        except TypeError:
            whole = None
    if whole is None or not 0 <= whole <= REBALANCE_MIN_DAYS_SINCE_TRADE_MAX:
        raise ValueError(f"{name} must be a whole number from 0 to "
                         f"{REBALANCE_MIN_DAYS_SINCE_TRADE_MAX}, got {days!r}")
    return whole


def trade_day(moment: datetime, run: ScheduledRun) -> date:
    """
    Return the calendar day a moment falls on, on the bot's own clock.

    The bot's clock is its schedule's time zone (Pacific for SCHEDULED_RUN),
    so a trade at 5:01pm Pacific belongs to that Pacific day although it is
    already the next day in UTC. rebalance_rested counts days between two
    of these. Only the zone of `run` is read.

    Args:
        moment (datetime): A time with a zone (any zone; Kalshi's are UTC).
        run (ScheduledRun): The schedule whose zone is the bot's clock.

    Returns:
        date: The day, as a plain datetime.date.

    Raises:
        TypeError: `moment` is not a datetime or has no zone, or `run` is not
            a ScheduledRun.
        zoneinfo.ZoneInfoNotFoundError, ValueError, OSError: As ScheduledRun.zone().
        OverflowError: The moment is outside datetime's range in that zone.
    """
    if not isinstance(moment, datetime) or moment.utcoffset() is None:
        raise TypeError(f"trade_day reads a time with a zone, got {moment!r}")
    if not isinstance(run, ScheduledRun):
        raise TypeError(f"trade_day reads the zone of a ScheduledRun, got {run!r}")
    return moment.astimezone(run.zone()).date()


def rebalance_rested(last_trade: date, day: date, min_days: int) -> bool:
    """
    Return whether a held pair has gone enough days without a trade for a rebalance.

    A rebalance is a Kelly trim or an add-on. With 7, a pair
    last traded on a Tuesday may be rebalanced from the next Tuesday on. It
    reads only the two dates, so it holds however often runs happen. A last
    trade dated after `day` never counts as rested. Both dates must be on
    one clock (live: trade_day of each time). A caller that does not know a
    pair's last trade must not ask: None is refused, never read as "never
    traded".

    Args:
        last_trade (date): The day of the pair's last trade of any sort.
        day (date): The day the trim or add-on would happen.
        min_days (int): The wait: a live run's rebalance_wait_days, or the one
            a backtest run uses; 0 for no wait.

    Returns:
        bool: True when `day` is at least `min_days` days after `last_trade`.

    Raises:
        TypeError: Either date is not a plain date (a datetime too: whole
            24-hour spans can be a day short of the calendar days).
        ValueError: `min_days` is not one rebalance_min_days accepts.
    """
    # Exactly a date: a datetime is a date subclass, and None is refused
    if type(last_trade) is not date or type(day) is not date:
        raise TypeError("rebalance_rested reads two calendar dates (trade_day of each "
                        f"time), got {last_trade!r} and {day!r}")
    return rested_days_reached((day - last_trade).days, min_days)


def rested_days_reached(days_since: int, min_days: int) -> bool:
    """
    Return whether a held pair that last traded `days_since` days ago has waited long enough for a rebalance.

    The comparison inside rebalance_rested, on its own so the backtest can
    ask it of a day count a run recorded (SweepPoint.rebalance_waits, read by
    backtester.RebalanceSweep.wait_grid to tell which longer waits give the
    same run) with the very rule a walk asks.

    Args:
        days_since (int): Whole calendar days from the pair's last trade to
            the day of the trim or add-on.
        min_days (int): The wait (REBALANCE_MIN_DAYS_SINCE_TRADE, or a
            choice of REBALANCE_WAIT_DAYS_CHOICES); 0 for no wait.

    Returns:
        bool: True when days_since is at least min_days.

    Raises:
        ValueError: `min_days` is not one rebalance_min_days accepts.
    """
    return days_since >= rebalance_min_days(min_days)


def _exact_number(value: float) -> str:
    """
    Render a number in %g form when that form reads back as the same number, else exactly.

    %g keeps six significant digits, so two values can print alike (0.3 and
    0.3000001); repr keeps a departure visible in describe_live_settings.

    Args:
        value (float): The number to render.

    Returns:
        str: f"{value:g}" when float() of it equals value, else repr(value).
    """
    short = f"{value:g}"
    return short if float(short) == value else repr(value)


def count_text(value: float) -> str:
    """
    Write a number of contracts, or a signed position, exactly for a person to read.

    Kalshi sends counts and positions with at most two decimals ("-30.00").
    This writes the number to six decimal places and drops the trailing
    zeros, so every such number prints as it is ("30", "-30", "12.5",
    "1234567") and two numbers a millionth of a contract or more apart never
    print alike. The %g format would keep only six significant digits, so
    1234567 would print as "1.23457e+06". Every add-on marker ("adds to N
    held") and every alert naming what the account held before a pair
    (trader._held_words) writes its numbers through this.

    Args:
        value (float): The count or signed position.

    Returns:
        str: The number, e.g. "30", "-30", "12.5" or "0.000001"; "0" for
            anything that rounds to zero (never "-0"); "nan", "inf" or
            "-inf" for a value that is not a finite number.
    """
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def describe_time_series_rule(tier_floors: bool, spread_band: tuple[float, float]) -> str:
    """
    Describe the time-series entry rule in words.

    For the finder's rule and refusal lines and main._no_pairs_msg. It takes
    the two fields, not a LiveSettings, so a report from recorded values need
    not invent the rest; bounds render through _exact_number.

    Args:
        tier_floors (bool): Whether the deadline-gap tier floors apply.
        spread_band (tuple[float, float]): The band, already validated.

    Returns:
        str: e.g. "tier floors off (pB - pA must still be positive), spread
            band 0-0.5 on pB - pA".
    """
    lo, hi = spread_band
    if tier_floors:
        tiers = (f"tier floors on (≥{MIN_PRICE_DIFF_SHORT_GAP:.0%} up to "
                 f"{SHORT_DEADLINE_GAP_DAYS} days apart, ≥{MIN_PRICE_DIFF_LONG_GAP:.0%} "
                 f"for {SHORT_DEADLINE_GAP_DAYS + 1}-{MAX_DEADLINE_GAP_DAYS})")
    else:
        tiers = "tier floors off (pB - pA must still be positive)"
    if (lo, hi) == (0.0, 1.0):
        band = "no spread band"
    else:
        band = f"spread band {_exact_number(lo)}-{_exact_number(hi)} on pB - pA"
    return f"{tiers}, {band}"


def _band_text(spread_band: tuple[float, float]) -> str:
    """
    Name a live spread band on the "Live settings:" line.

    Args:
        spread_band (tuple[float, float]): A validated band (LiveSettings').

    Returns:
        str: "none" for (0, 1), else "floor-ceiling" by _exact_number, e.g. "0-0.5".
    """
    lo, hi = spread_band
    if (lo, hi) == (0.0, 1.0):
        return "none"
    return f"{_exact_number(lo)}-{_exact_number(hi)}"


def _percent_text(fraction: float) -> str:
    """
    Show a fraction as a percentage, to six significant digits.

    Args:
        fraction (float): A fraction in [0, 1].

    Returns:
        str: e.g. "20%" or "24.9%"; a bound live_rule_warnings flags never prints as the threshold.
    """
    return f"{fraction * 100:g}%"


def _cap_text(cap: float, no_cap: str) -> str:
    """
    Name a validated size cap as a percentage.

    Args:
        cap (float): A cap on the SIZE_CAP_STEP grid, in (0, 1].
        no_cap (str): What 1.0 means for this cap, in words.

    Returns:
        str: "100% (<no_cap>)" at 1.0, otherwise e.g. "20%".
    """
    if cap >= 1.0:
        return f"100% ({no_cap})"
    return _percent_text(cap)


def _names_text(names: tuple[str, ...] | None) -> str:
    """
    Name a validated category or tag filter.

    Exact where a plain join would print two filters alike: a name holding ",",
    ";" or "|" (each a separator where the filter is printed) switches every
    name to its repr. None renders as "none" (nothing excluded), a name
    _names refuses.

    Args:
        names (tuple[str, ...] | None): A filter as LiveSettings holds it.

    Returns:
        str: "none" for None, else the names joined by ", " (e.g. "Economics, Sports").
    """
    if names is None:
        return "none"
    if any(sep in name for name in names for sep in (",", ";", "|")):
        return ", ".join(repr(name) for name in names)
    return ", ".join(names)


def _sell_at_text(level: float | None) -> str:
    """
    Name a validated sell level on the "Live settings:" line.

    Args:
        level (float | None): LiveSettings.sell_at (on the 1% grid), or None.

    Returns:
        str: "off" for None, else e.g. "85% of potential profit".
    """
    if level is None:
        return "off"
    return f"{round(level * 100)}% of potential profit"


def _move_text(move: float | None) -> str:
    """
    Name a validated minimum price move on the "Live settings:" line.

    Args:
        move (float | None): LiveSettings.min_price_move (on the 5c grid), or None.

    Returns:
        str: "any" for None, else whole cents: "10c" for 0.1, "100c" for 1.0.
    """
    if move is None:
        return "any"
    return f"{round(move * 100)}c"


def _rebalance_until_text(days: int | None) -> str:
    """
    Name a validated "rebalance until" setting on the "Live settings:" line.

    Args:
        days (int | None): LiveSettings.rebalance_min_days_to_maturity (1 or
            7), or None.

    Returns:
        str: "maturity" for None (always rebalance), else e.g. "1 day before
            maturity" or "7 days before maturity".
    """
    if days is None:
        return "maturity"
    return f"{days} day{'' if days == 1 else 's'} before maturity"


def _k_table_text(table: KTable | None) -> str:
    """
    Name the per-category k setting on the "Live settings:" line: off, or its table in short.

    A table is named by its digest (KTable.digest), how many categories it
    holds and the range of the k it gives, never cell by cell, so the line
    stays short however big the table is, and two different tables still
    print differently, by their digests.

    Args:
        table (KTable | None): LiveSettings.category_k: the table, or None for off.

    Returns:
        str: "off" for None, else e.g. "on (table 3f9a1c2b5d6e7f80, 9 categories,
            k 0.00-1.00)": the lowest and highest k any pair could get
            (KTable.smallest_k, KTable.largest_k), to two decimals.
    """
    if table is None:
        return "off"
    count = len(table.cells)
    return (f"on (table {table.digest}, {count} {'category' if count == 1 else 'categories'}, "
            f"k {table.smallest_k:.2f}-{table.largest_k:.2f})")


def _k_by_days_text(table: KByDays | None) -> str:
    """
    Name the K by days setting on the "Live settings:" line: off, or its name and three values.

    Args:
        table (KByDays | None): LiveSettings.k_by_days: the table, or None for off.

    Returns:
        str: "off" for None, else e.g. "on (values 3f9a1c2b5d6e7f80, 0-7 days
            0.450, 8-15 days 0.900, 16-31 days 0.900)". The digits name the
            whole table (KByDays.digest), so two measured on other pairs or
            under other rules print differently even at the same three values.
    """
    if table is None:
        return "off"
    return f"on (values {table.digest}, {k_by_days_values_text(table)})"


def _model_text(pin: ModelPin | None) -> str:
    """
    Name the model mode setting on the "Live settings:" line: off, or the pinned model in short.

    The model is named by its kind's name (MODEL_NAMES), its file and the
    first 8 digits of its fingerprint. Two pins of different files print
    differently by the file's name. A pin's file name must hold the first 8
    digits of its own digest (ModelPin), so two pins with one file name but
    different contents would need two fingerprints that start with the same
    8 digits: about a 1 in 4 billion chance.

    Args:
        pin (ModelPin | None): LiveSettings.model: the pin, or None for off.

    Returns:
        str: "off" for None, else e.g. "XGBoost (file
            xgboost-20261216T093000Z-1a2b3c4d.joblib, fingerprint 1a2b3c4d…)".
    """
    if pin is None:
        return "off"
    return f"{MODEL_NAMES[pin.kind]} (file {pin.file}, fingerprint {pin.digest[:8]}…)"


def _rebalance_wait_text(days: int) -> str:
    """
    Name a validated "wait after a trade" on the "Live settings:" line.

    Args:
        days (int): LiveSettings.rebalance_wait_days (1, 2, 3 or 7).

    Returns:
        str: "1 day" or e.g. "7 days".
    """
    return f"{days} day{'' if days == 1 else 's'}"


# Every live toggle as the "Live settings:" line (describe_live_settings) and
# the comparison of two sets of defaults (live_settings_changes) name it:
# (label, field, renderer), each exact where a short form would print two
# values alike. Each renderer words the value alone (live_setting_text words
# the defaults server's menu choices with it); the note the k row carries
# while per-category k, K by days or model mode is on (_k_unused) is added by
# the two callers.
_LIVE_SETTING_FIELDS = (
    ("tier floors", "tier_floors", lambda v: "on" if v else "off"),
    ("spread band", "spread_band", _band_text),
    ("k", "interval_discount", repr),
    ("per-trade cap", "size_cap", lambda v: _cap_text(v, "no cap")),
    ("exclude categories", "exclude_categories", _names_text),
    ("exclude tags", "exclude_tags", _names_text),
    ("rebalance", "rebalance", lambda v: "yes" if v else "no"),
    ("min price movement", "min_price_move", _move_text),
    ("rebalance until", "rebalance_min_days_to_maturity", _rebalance_until_text),
    ("wait after a trade", "rebalance_wait_days", _rebalance_wait_text),
    ("sell at", "sell_at", _sell_at_text),
    ("min days to maturity", "sell_min_days", lambda v: "any" if v is None else str(v)),
    ("skip if closing within", "buy_min_days_to_close",
     lambda v: "off" if v is None else f"{v} days"),
    ("per-category k", "category_k", _k_table_text),
    ("model", "model", _model_text),
    ("model rules", "model_rules", MODEL_RULES_LABELS.__getitem__),
    ("pair choice", "pair_choice", PAIR_CHOICE_LABELS.__getitem__),
    (K_BY_DAYS_LABEL, "k_by_days", _k_by_days_text),
)

# What the "Live settings:" line and the comparison of two sets of defaults
# add after the k row while per-category k is on: every pair is then sized,
# added to and trimmed at its own k from the table (pair_interval_discount),
# so the run's own k, which the settings keep, is read by no live sizer or trim
_K_UNUSED = "(unused: per-category k on)"
# The same note while model mode is on: every pair's k then comes from its
# model score (model_interval_discount)
_K_UNUSED_MODEL = "(unused: model mode on)"
# The same note while K by days is on: every pair's k then comes from its three values
_K_UNUSED_DAYS = f"(unused: {K_BY_DAYS_LABEL} on)"


def _k_unused(side: LiveSettings) -> str | None:
    """
    Return the note the k row carries on one side's settings, or None when the run's k is read.

    Args:
        side (LiveSettings): A run's or a proposal's toggles.

    Returns:
        str | None: _K_UNUSED_MODEL in model mode, _K_UNUSED with per-category
            k on, _K_UNUSED_DAYS with K by days on (no two of them hold
            together), None otherwise.
    """
    if side.model is not None:
        return _K_UNUSED_MODEL
    if side.category_k is not None:
        return _K_UNUSED
    if side.k_by_days is not None:
        return _K_UNUSED_DAYS
    return None


def trade_filter(settings: LiveSettings) -> Callable[[str, str], bool]:
    """
    Build a run's category/tag filter as one test of a pair's category and tag.

    The rule: keep a pair unless its category is excluded or its first tag is
    excluded, a plain excluded tag ("Basketball") under every category and a
    tied one ("Sports · Basketball") in its own category alone. So every
    category and tag not excluded trades, one the backtest never saw
    included. Names are compared without regard to case. This is the one
    definition of the filter: main._filter_by_category decides every pair
    through it, via trade_filter_for.

    Args:
        settings (LiveSettings): The run's toggles (exclude_categories and
            exclude_tags).

    Returns:
        Callable[[str, str], bool]: keeps(category, tag), True when a pair
            filed under that category and first tag may trade.
    """
    # The same test from the two fields alone, so a caller holding only the recorded
    # filter (the backtest page) asks the very same rule
    return trade_filter_for(settings.exclude_categories, settings.exclude_tags)


def trade_filter_for(exclude_categories: tuple[str, ...] | None,
                     exclude_tags: tuple[str, ...] | None) -> Callable[[str, str], bool]:
    """
    Build the category/tag filter from the two lists alone.

    The body of trade_filter, for a caller that holds the two recorded fields
    (BacktestSweep.live_exclude_categories / live_exclude_tags) rather than a
    LiveSettings. The names are taken as validated.

    Args:
        exclude_categories (tuple[str, ...] | None): Excluded categories;
            None = none excluded.
        exclude_tags (tuple[str, ...] | None): Excluded tags, plain
            ("Basketball", under every category) or tied ("Sports · Basketball",
            in that category alone); None = none excluded.

    Returns:
        Callable[[str, str], bool]: keeps(category, tag), as trade_filter returns.
    """
    excluded = {c.casefold() for c in exclude_categories or ()}
    plain: set[str] = set()
    tied: dict[str, set[str]] = {}
    for name in exclude_tags or ():
        category, tag = split_tag(name)
        if category is None:
            plain.add(tag.casefold())
        else:
            tied.setdefault(category.casefold(), set()).add(tag.casefold())

    def keeps(category: str, tag: str) -> bool:
        """
        Say whether a pair filed under this category and tag may trade.

        Args:
            category (str): The pair's Kalshi category.
            tag (str): The pair's series' first tag.

        Returns:
            bool: True when the filter keeps the pair.
        """
        c, t = category.casefold(), tag.casefold()
        # An excluded category never trades, nor an excluded tag: a plain one
        # under every category, a tied one in its own category
        if c in excluded or t in plain:
            return False
        return t not in tied.get(c, ())

    return keeps


def describe_trade_filter(settings: LiveSettings) -> str:
    """
    Name a run's category/tag filter, as describe_live_settings renders it.

    main._filter_by_category's lines and main._no_pairs_msg use it, so each
    spells the filter as the "Live settings:" line does.

    Args:
        settings (LiveSettings): The run's toggles.

    Returns:
        str: e.g. "exclude categories Politics, Sports; exclude tags none", or
            "exclude categories none; exclude tags none" with nothing excluded.
    """
    return (f"exclude categories {_names_text(settings.exclude_categories)}; "
            f"exclude tags {_names_text(settings.exclude_tags)}")


def describe_live_settings(settings: LiveSettings, reference: LiveSettings | None = None) -> str:
    """
    Name every live toggle on one line, marking each that departs from reference.

    main._log_live_settings logs it on every live run and main._run_prod hands
    it to the prod trade log's separator row, both against the run's reference
    toggles. A field departs when its RAW value differs, and every renderer is
    exact where a short form would print two values alike. While per-category
    k is on, the k field ends with " (unused: per-category k on)" (_K_UNUSED),
    after any mark: every pair's k then comes from the table; in model mode
    it ends with " (unused: model mode on)" (_K_UNUSED_MODEL), as every
    pair's k then comes from its model score, and with K by days on with
    " (unused: K by days on)" (_K_UNUSED_DAYS).

    Args:
        settings (LiveSettings): The run's toggles.
        reference (LiveSettings | None): Toggles to compare against; None
            (default) marks nothing.

    Returns:
        str: e.g. "tier floors off | spread band 0-0.5 | k 0.8 | per-trade cap
            100% (no cap) | exclude categories none | exclude tags none |
            rebalance yes | min price movement any | rebalance until maturity |
            wait after a trade 7 days | sell at off | min days to maturity any |
            skip if closing within off | per-category k off | model off |
            model rules All pairs | pair choice Widest gap | K by days off",
            with " (default: X)" after each field that differs from reference's
            when reference is the saved live defaults (its origin is anything
            but LIVE_DEFAULTS_FROM_CONFIG), " (config: X)" when it was built
            from config.py's constants.
    """
    # The mark names what the reference is: the saved defaults, or config.py
    mark = ("config" if reference is None or reference.origin == LIVE_DEFAULTS_FROM_CONFIG
            else "default")
    parts = []
    for label, name, render in _LIVE_SETTING_FIELDS:
        value = getattr(settings, name)
        text = f"{label} {render(value)}"
        if reference is not None and getattr(reference, name) != value:
            text += f" ({mark}: {render(getattr(reference, name))})"
        note = _k_unused(settings)
        if name == "interval_discount" and note is not None:
            # The run's k stays in the settings, but each pair's k comes from
            # a table or the model's score
            text += f" {note}"
        parts.append(text)
    return " | ".join(parts)


def live_settings_changes(current: LiveSettings | None,
                          proposed: LiveSettings) -> list[tuple[str, str, str, bool]]:
    """
    Compare the live defaults in force with proposed ones, toggle by toggle.

    For a page that asks before new defaults are saved: in the "Live settings:"
    line's order and words (_LIVE_SETTING_FIELDS), and, like that line's marks,
    a toggle changes when its RAW value differs. As on that line, the k row's
    value on a side with per-category k on ends with " (unused: per-category
    k on)" (_K_UNUSED), on a side in model mode with " (unused: model
    mode on)" (_K_UNUSED_MODEL), and on a side with K by days on with
    " (unused: K by days on)" (_K_UNUSED_DAYS); whether the row changes still
    reads k alone.

    Args:
        current (LiveSettings | None): The saved defaults, or None when none are saved.
        proposed (LiveSettings): What a save would write.

    Returns:
        list[tuple[str, str, str, bool]]: (label, current value, proposed value,
            changed), one per toggle. With no current defaults, every current
            value is "—" and every row is changed.
    """

    def words(side: LiveSettings, name: str, render: Callable) -> str:
        """
        Word one side's value of one toggle, with the k row's note while that k is not used.

        Args:
            side (LiveSettings): That side's settings (current or proposed).
            name (str): The toggle's field name.
            render (Callable): The toggle's renderer (_LIVE_SETTING_FIELDS).

        Returns:
            str: The value's words.
        """
        text = render(getattr(side, name))
        note = _k_unused(side)
        if name == "interval_discount" and note is not None:
            # The side's k stays in its settings, but each pair's k comes
            # from a table or the model's score
            text += f" {note}"
        return text

    rows = []
    for label, name, render in _LIVE_SETTING_FIELDS:
        if current is None:
            rows.append((label, "—", words(proposed, name, render), True))
        else:
            rows.append((label, words(current, name, render), words(proposed, name, render),
                         getattr(current, name) != getattr(proposed, name)))
    return rows


def live_setting_text(field: str, value: object) -> str:
    """
    Word one live toggle's value as the "Live settings:" line and the confirmation table do.

    The defaults server's trading page words its menus' choices with it, so a
    choice reads exactly as the table under the menus shows it once chosen.
    It words the value alone: the note the line and the table add after the
    k row while that k is not used (_k_unused) belongs to the
    settings, not to a value of k.

    Args:
        field (str): A LiveSettings toggle's name (one of LIVE_TOGGLE_FIELDS).
        value (object): A value of that toggle, as LiveSettings holds it (None
            for an unset minimum, sell level or days limit, or for per-category
            k, K by days or model mode off).

    Returns:
        str: The words, e.g. "0-0.5" for a spread band, "10%" for a size cap,
            "any" for no minimum price movement or "off" for per-category k
            off.

    Raises:
        KeyError: When field is not a toggle's name.
    """
    for _, name, render in _LIVE_SETTING_FIELDS:
        if name == field:
            return render(value)
    raise KeyError(field)


def live_setting_label(field: str) -> str:
    """
    Name one live toggle as the "Live settings:" line and the confirmation table name it.

    main.py's --category-k help names the toggles a per-category k table
    holds fixed this way, each followed by its value in live_setting_text's
    words, so they read exactly as on that line.

    Args:
        field (str): A LiveSettings toggle's name (one of LIVE_TOGGLE_FIELDS).

    Returns:
        str: Its label, e.g. "min price movement" for min_price_move or "skip
            if closing within" for buy_min_days_to_close.

    Raises:
        KeyError: When field is not a toggle's name.
    """
    for label, name, _ in _LIVE_SETTING_FIELDS:
        if name == field:
            return label
    raise KeyError(field)


def live_settings_argv(settings: LiveSettings) -> list[str]:
    """
    Spell a run's settings as main.py's toggle flags, all eighteen toggles.

    A program that starts main.py with these flags gets a run that trades
    exactly these settings, whatever the saved live defaults say:
    main._resolve_live_settings lays every flag over the saved defaults and
    gets back settings equal to these (tests/test_main.py checks the round
    trip). The cap is written as a whole percent, which LiveSettings' 5% grid
    makes exact. The other numbers are written as their repr, which float()
    reads back exactly. Each excluded category or tag is written as
    --exclude-category=NAME or --exclude-tag=NAME, so a name that begins with
    "-" still reads as a name; no excluded category is written as
    --no-exclude-category and no excluded tag as --no-exclude-tag. Rebalancing is written
    either way (--rebalance / --no-rebalance), so a saved value never decides
    it, and so is its minimum price move in whole cents (--min-price-move=10
    / --no-min-price-move), how close to maturity it still rebalances
    (--rebalance-min-days-to-maturity=7 / --no-rebalance-min-days-to-maturity),
    its wait after a trade (--rebalance-wait-days=7, always written: the wait
    has no "off"), the sell level and its minimum (--sell-at=85 / --no-sell,
    --sell-min-days=7 / --no-sell-min-days), "Skip if closing within"
    (--buy-min-days-to-close=7 / --no-buy-min-days-to-close), "Pair choice"
    (--pair-choice=widest or --pair-choice=expected, always written), K by
    days: its exact values as one argument, --k-by-days= followed by the
    table's compact JSON (k_by_days_text, at most K_BY_DAYS_MAX_BYTES, which
    main.py reads back through load_k_by_days_json as an equal table), or
    --no-k-by-days; and
    per-category k: its table as one argument, --category-k= followed by its
    compact JSON (k_table_text, at most K_TABLE_MAX_BYTES, which main.py reads
    back through load_k_table_json as an equal table), or --no-category-k.
    With a table, the run sizes, adds to and trims each pair at its own k
    from it (pair_interval_discount), and the --interval-discount written
    beside it is kept but unused. Model mode comes last: --model= followed by
    the pin's compact JSON (model_pin_to_json's object, which main.py reads
    back through model_pin_from_json as an equal pin), or --no-model; then
    "Model rules" (--model-rules=all_pairs or --model-rules=my_rules, always
    written, so a saved "my_rules" never decides it). A
    real-money run started with --model=... trades real money at that
    model's forecasts.

    Args:
        settings (LiveSettings): The settings to spell.

    Returns:
        list[str]: The flags, in the order main.py lists them: the tier-floor
            switch, --spread-min, --spread-max, --interval-discount,
            --size-cap, the rebalance switch, its minimum, its days to
            maturity and its wait after a trade, the two sell flags, the
            skip-if-closing-within flag, the pair-choice flag, the K by days
            flag, the excluded-category flags and the excluded-tag flags, then
            the per-category k flag, the model flag and the model-rules flag.
    """
    argv = ["--tier-floors" if settings.tier_floors else "--no-tier-floors",
            f"--spread-min={settings.spread_band[0]!r}",
            f"--spread-max={settings.spread_band[1]!r}",
            f"--interval-discount={settings.interval_discount!r}",
            f"--size-cap={round(settings.size_cap * 100)}",
            "--rebalance" if settings.rebalance else "--no-rebalance"]
    # The minimum price move is a multiple of 5c, so its whole cents are exact
    argv += ([f"--min-price-move={round(settings.min_price_move * 100)}"]
             if settings.min_price_move is not None else ["--no-min-price-move"])
    argv += ([f"--rebalance-min-days-to-maturity={settings.rebalance_min_days_to_maturity}"]
             if settings.rebalance_min_days_to_maturity is not None
             else ["--no-rebalance-min-days-to-maturity"])
    argv.append(f"--rebalance-wait-days={settings.rebalance_wait_days}")
    # The sell level is a multiple of 1%, so its whole percent is exact
    argv += ([f"--sell-at={round(settings.sell_at * 100)}"] if settings.sell_at is not None
             else ["--no-sell"])
    argv += ([f"--sell-min-days={settings.sell_min_days}"]
             if settings.sell_min_days is not None else ["--no-sell-min-days"])
    argv += ([f"--buy-min-days-to-close={settings.buy_min_days_to_close}"]
             if settings.buy_min_days_to_close is not None
             else ["--no-buy-min-days-to-close"])
    argv.append(f"--pair-choice={settings.pair_choice}")
    # The table as one argument, its compact JSON on one line
    argv += ([f"--k-by-days={k_by_days_text(settings.k_by_days)}"]
             if settings.k_by_days is not None else ["--no-k-by-days"])
    argv += ([f"--exclude-category={name}" for name in settings.exclude_categories]
             if settings.exclude_categories is not None else ["--no-exclude-category"])
    argv += ([f"--exclude-tag={name}" for name in settings.exclude_tags]
             if settings.exclude_tags is not None else ["--no-exclude-tag"])
    # The table as one argument, its compact JSON on one line (a category's
    # name may hold spaces, so a shell would need it quoted)
    argv += ([f"--category-k={k_table_text(settings.category_k)}"]
             if settings.category_k is not None else ["--no-category-k"])
    # The pin as one argument too, its compact JSON on one line
    argv += ([f"--model={json.dumps(model_pin_to_json(settings.model), separators=(',', ':'))}"]
             if settings.model is not None else ["--no-model"])
    argv.append(f"--model-rules={settings.model_rules}")
    return argv


def live_rule_warnings(settings: LiveSettings) -> list[str]:
    """
    Name every setting that empties part of the time-series strategy or lifts one pair's exposure.

    main._log_live_settings logs each sentence as a WARNING on every live run.
    The first two cases judge the band's ceiling against the entry floor
    (live_time_series_floor) once per tier's gap range with the tier floors on,
    once for every gap with them off:
      EMPTIED: the ceiling refuses a spread exactly on the floor
          (time_series_spread_too_wide), so no pair in that range can trade;
          it cannot fire with the tiers off, where floor < ceiling.
      ON THE FLOOR: the ceiling is within PRICE_EPSILON of the floor, so only
          spreads on it can trade — none on a floor within PRICE_EPSILON of
          0, where such a spread is not positive.
      EXPOSURE: max_kelly_fraction("time_series") exceeds
          LIVE_EXPOSURE_WARN_FRACTION: one pair's stake, or a held pair's
          whole position, as a share of the portfolio value. Only a
          time-series pair is checked: every other type's bound is 0.
      k = 1: max_kelly_fraction("time_series") is 0, so no time-series trade
          sizes. With per-category k on, that bound reads the smallest k the
          table gives any pair (KTable.smallest_k) instead of the run's own,
          so it is 0 only when every k the table gives is 1, and the
          sentence says that instead of naming the run's own k. K by days'
          table (KByDays.smallest_k) is read and named the same way.
      MY RULES THAT KEEP EVERYTHING: Model rules is "My rules" while the
          band is 0-1 and "Skip if closing within" is off, so every pair
          passes and the run buys as it would at "All pairs".

    Rebalancing (rebalance) adds no sentence. Kelly sizes an add-on on the
    held pair's whole position, which stays within max_kelly_fraction of the
    portfolio value, the bound EXPOSURE already checks, and the add-on itself
    never stakes more than a new pair would; a Kelly trim only sells
    (rebalance_change_warnings covers what a change of settings makes it sell).

    Args:
        settings (LiveSettings): The run's toggles.

    Returns:
        list[str]: One sentence per warning, in the order above; empty if none.
    """
    out = []
    ceiling = settings.spread_band[1]
    if settings.tier_floors:
        # One gap from each tier's range: the entry floor is constant across
        # the range (max(tier, band floor)), so one gap judges all of it
        ranges = ((0, f"time-series pairs 0-{SHORT_DEADLINE_GAP_DAYS} days apart"),
                  (SHORT_DEADLINE_GAP_DAYS + 1,
                   f"time-series pairs {SHORT_DEADLINE_GAP_DAYS + 1}-"
                   f"{MAX_DEADLINE_GAP_DAYS} days apart"))
    else:
        # The band's own floor is the entry floor at every gap
        ranges = ((0, "time-series pairs at any deadline gap"),)
    for gap, scope in ranges:
        floor = live_time_series_floor(gap, settings)
        if time_series_spread_too_wide(floor, ceiling):
            out.append(
                f"the spread band's {_exact_number(ceiling)} ceiling is below the "
                f"{_exact_number(floor)} entry floor for {scope}, so none of them can trade")
        elif abs(ceiling - floor) <= PRICE_EPSILON:
            if floor <= PRICE_EPSILON:
                # A spread on a floor of 0 is not positive, and the live rule
                # refuses that before it tests the floor or the ceiling
                out.append(
                    f"the spread band's {_exact_number(ceiling)} ceiling sits on the "
                    f"{_exact_number(floor)} entry floor for {scope}, and pB - pA must be "
                    "positive, so none of them can trade")
            else:
                out.append(
                    f"the spread band's {_exact_number(ceiling)} ceiling sits on the "
                    f"{_exact_number(floor)} entry floor for {scope}, so only spreads "
                    "exactly on it can trade")
    # The most one time-series pair may stake (pair_size_cap caps every other
    # type at 0, so none of them can stake anything)
    bound = max_kelly_fraction("time_series", settings)
    if bound > LIVE_EXPOSURE_WARN_FRACTION + PRICE_EPSILON:
        out.append(
            f"one time-series pair may stake up to {_percent_text(bound)} of the portfolio "
            f"value, above the {_percent_text(LIVE_EXPOSURE_WARN_FRACTION)} this check "
            "accepts")
    if bound == 0:
        if settings.category_k is not None:
            # With per-category k on, the bound reads the smallest k the
            # table gives any pair, not the run's own, so a bound of 0 means
            # every k the table gives is 1: the sentence names the table
            out.append("every k in the per-category k table is 1.00: time-series Kelly "
                       "cannot be positive, so no time-series trade can size")
        elif settings.k_by_days is not None:
            out.append("every k in the K by days table is 1.00: time-series Kelly "
                       "cannot be positive, so no time-series trade can size")
        else:
            out.append(f"k = {settings.interval_discount!r}: time-series Kelly cannot be "
                       "positive, so no time-series trade can size")
    if settings.model_rules == MODEL_RULES_MINE and all(
            getattr(settings, name) == MODEL_FIXED_TOGGLES[name] for name in MODEL_KEPT_TOGGLES):
        # A saved "My rules" can meet these two values by a link or a flag that
        # sets them for a model, so the person who chose it is told
        kept = " and ".join(f"{live_setting_label(name)} is "
                            f"{live_setting_text(name, getattr(settings, name))}"
                            for name in MODEL_KEPT_TOGGLES)
        out.append(f"model rules is {MODEL_RULES_LABELS[MODEL_RULES_MINE]}, but {kept}, so it "
                   "leaves no pair out: the model buys from every pair, as with "
                   f"{MODEL_RULES_LABELS[MODEL_RULES_ALL]}")
    return out


# How many cells whose k rises the sell warning names one by one; it counts the rest
_K_RISES_NAMED = 3


def _k_cell_rises(current: LiveSettings, proposed: LiveSettings) -> list[tuple]:
    """
    List every kind of held pair whose k rises from one side's settings to the other's.

    For rebalance_change_warnings when either side reads a pair's k from a
    table. A per-category k table splits pairs by category and band of mid
    spread, K by days by the days between their deadlines, so a cell here is
    one of each that either side splits by. The categories are those either
    side's table names, plus one neither names (which a table gives its
    band's k); the bands the CATEGORY_K_BAND_COUNT ones; the groups of days
    DEADLINE_GAP_GROUPS. In each it reads, on both sides, the k a held pair
    there is trimmed at (pair_interval_discount, which a live Kelly trim
    reads through held_pair_kelly_prob), at the mid spread in the middle of
    the band and the first day of the group, so a side with no table reads
    its single k. A pair one side gives no k is left to the caller.

    Args:
        current (LiveSettings): The settings in force.
        proposed (LiveSettings): The run's settings, or what a save would write.

    Returns:
        list[tuple]: (days, band, category, k before, k after) for each cell
            whose k is higher after: days is the group (first, last) or None
            when neither side reads days; band None when neither side has a
            per-category k table; category None for the one neither table
            names. The largest rise first, then by band, by name (the
            unnamed category last) and by days.
    """
    sides = (current, proposed)
    tables = [side.category_k for side in sides if side.category_k is not None]
    names = sorted({name for table in tables for name, _ in table.cells})
    bands = range(CATEGORY_K_BAND_COUNT) if tables else (None,)
    groups = (DEADLINE_GAP_GROUPS if any(side.k_by_days is not None for side in sides)
              else (None,))
    rises = []
    for band in bands:
        # The middle of the band, far from either edge
        mid_spread = None if band is None else (band + 0.5) * CATEGORY_K_BAND_WIDTH
        for name in [*names, None]:
            # A table refuses a blank name, so "" is a category neither table
            # names and reads the band's own k
            category = "" if name is None else name
            for days in groups:
                # Every day of a group has one k. No days when neither side
                # reads them: a k by category and band, and the run's k, are
                # the same however far apart a pair's deadlines are
                gap_days = None if days is None else days[0]
                before = pair_interval_discount(current, category, mid_spread, gap_days=gap_days)
                after = pair_interval_discount(proposed, category, mid_spread, gap_days=gap_days)
                if before is not None and after is not None and after > before:
                    rises.append((days, band, name, before, after))
    rises.sort(key=lambda rise: (rise[3] - rise[4], rise[1] or 0, rise[2] is None, rise[2] or "",
                                 rise[0] or ()))
    return rises


def _k_rises_text(rises: list[tuple]) -> str:
    """
    Word the cells whose k rises, for the sell warning: up to _K_RISES_NAMED and a count.

    Each k is written to two decimals, as the "Live settings:" line writes a
    per-category k table's range, or to three where K by days is read, as
    that line writes its values, unless the two of one cell would then print
    alike; both are then written exactly (_exact_number).

    Args:
        rises (list[tuple]): _k_cell_rises' list, not empty.

    Returns:
        str: E.g. "k rises in 4 cells of a category and a band of mid spread
            ('Politics' in band 0.2-0.4 from 0.30 to 0.80, 'Sports' in band
            0-0.2 from 0.75 to 0.80, any other category in band 0-0.2 from
            0.75 to 0.80 and 1 more), which lowers a time-series pair's
            chance of paying in those cells"; with K by days on either side
            and no per-category k table, "k rises by the days between a
            pair's deadlines (0-7 days from 0.450 to 0.800), which lowers
            those time-series pairs' chance of paying".
    """
    # Neither side has a per-category k table: the groups of days alone
    only_days = rises[0][1] is None
    named = []
    for days, band, name, before, after in rises[:_K_RISES_NAMED]:
        places = 2 if days is None else 3
        old, new = f"{before:.{places}f}", f"{after:.{places}f}"
        if old == new:
            old, new = _exact_number(before), _exact_number(after)
        if only_days:
            where = gap_group_label(days)
        else:
            # A name is quoted, so one holding "and" or a comma still reads as one name
            who = "any other category" if name is None else repr(name)
            where = f"{who} in {_k_band_text(band)}"
            if days is not None:
                where += f" at {gap_group_label(days)}"
        named.append(f"{where} from {old} to {new}")
    if len(rises) > _K_RISES_NAMED:
        named.append(f"{len(rises) - _K_RISES_NAMED} more")
    listed = named[0] if len(named) == 1 else f"{', '.join(named[:-1])} and {named[-1]}"
    if only_days:
        return (f"k rises by the days between a pair's deadlines ({listed}), which lowers "
                "those time-series pairs' chance of paying")
    kinds = ("a category and a band of mid spread" if rises[0][0] is None
             else "a category, a band of mid spread and a group of days between deadlines")
    cells, where = (("1 cell", "that cell") if len(rises) == 1
                    else (f"{len(rises)} cells", "those cells"))
    return (f"k rises in {cells} of {kinds} ({listed}), which "
            f"lowers a time-series pair's chance of paying in {where}")


def rebalance_change_warnings(current: LiveSettings,
                              proposed: LiveSettings) -> list[str]:
    """
    Say when moving from one set of live settings to another also sells held pairs.

    With rebalancing on, a run sells each exact held time-series pair, or
    lone leg (the later market of a time-series pair, still held after the
    earlier one paid out $0), worth more than its Kelly size (the lower of its
    size cap and Kelly's own share, which reads k) down to that size, before
    anything is bought, once its wait has passed (a Kelly trim). So with the
    proposed settings rebalancing, a lower per-trade cap (as pair_size_cap
    applies it to a time-series pair) or a higher k can sell pairs and lone
    legs the current settings would keep, and a shorter wait after a trade
    can sell them sooner, while the current settings would still be waiting.
    A held pair of any other type is
    never trimmed (scanner.held_pair_kind gives it no kind). The price-move
    and Rebalance-until rules only hold a trim back, so no change to them is
    named, not even a minimum price move that turning per-category k on
    lifts (the defaults server's confirmation page says that in a red line
    of its own, defaults_server._category_k_warnings).

    A live Kelly trim reads the k a held pair is trimmed at
    (pair_interval_discount, in seller._trim_one through
    held_pair_kelly_prob): the run's own k while per-category k and K by
    days are off, so
    a higher one is named only when neither side has a table. With
    either on for either side, the k a held pair is trimmed at is
    compared cell by cell instead (_k_cell_rises): every category either
    table names and one neither names, in each band of mid spread, and each
    group of days between deadlines, a side
    with both off reading its single k there. A held pair whose series
    Kalshi's category listing lacks is never trimmed with per-category k on
    and can be with it off, so turning it off is named
    for those pairs whatever the cells hold: this function cannot see which
    pairs are held. Turning K by days off is named the same way for the
    pairs it gives no k: those whose days between deadlines cannot be read
    or are over the last group. An identical table never warns by itself, at
    any single
    k: with one on, the run's own k is kept but unused (a lower cap or
    a shorter wait beside it is still named, since both still apply). The
    cells and the pairs with no k before each hold commas of their own, so
    each follows the changes before it after ", and ".

    In model mode a held pair is trimmed at the pinned model's chance of
    paying (pair_interval_discount, through model_interval_discount), so
    when either side is in model mode no k or k table is compared: a k means
    nothing to a model. Instead, one sentence of its own names the move:
    turning model mode on (the next run trims each held pair to the model's
    chance, which can sell part or all of the pairs bought at the fixed k,
    or at per-category k or K by days when the current settings have it on,
    and lone
    legs are no longer trimmed), turning it off (held pairs are trimmed at
    k again, or at the k the proposed settings' table gives each,
    which can sell positions the model sized), or a change of model
    (every held pair is re-priced at the new model's chance). A lower cap or
    a shorter wait is still named in the first sentence, as both still
    apply.
    main._log_live_settings logs each sentence as a WARNING on a real-money
    run whose flags depart from the saved defaults; the defaults server's
    confirmation page shows each in red.

    Args:
        current (LiveSettings): The settings in force (the saved live defaults).
        proposed (LiveSettings): The run's settings, or what a save would write.

    Returns:
        list[str]: One sentence naming every change of cap, k, table or
            wait, then one for a change of model mode; empty when the
            proposed settings do not rebalance or nothing moves that way.
    """
    if not proposed.rebalance:
        return []
    changes = []
    # The cap a held time-series pair (or lone leg, the later market of one) is
    # trimmed to, as a new trade of it is capped
    before = pair_size_cap("time_series", current.size_cap)
    after = pair_size_cap("time_series", proposed.size_cap)
    if after < before:
        changes.append(f"the per-trade cap goes from {_cap_text(before, 'no cap')} to "
                       f"{_cap_text(after, 'no cap')}")
    table_changes = []
    model_changes = []
    if current.model is not None or proposed.model is not None:
        # Model mode on either side: a held pair is trimmed at the model's
        # chance there, so no k or table is compared
        if current.model is None:
            # The k the held pairs were sized at: the run's one k, or its table's
            bought = ("per-category k" if current.category_k is not None
                      else K_BY_DAYS_LABEL if current.k_by_days is not None
                      else "the fixed k")
            model_changes.append(
                "with Rebalance yes, turning model mode on makes the next run trim each held "
                "pair to the model's chance of paying, which can sell part or all of the pairs "
                f"bought at {bought}; lone legs (the later market of a pair whose earlier "
                "market has paid out) are no longer trimmed")
        elif proposed.model is None:
            # The k the held pairs are trimmed at next: the run's one k, or
            # the one the proposed table gives each pair
            at = ("the k the per-category k table gives its category"
                  if proposed.category_k is not None
                  else "the k K by days gives the days between its deadlines"
                  if proposed.k_by_days is not None else "k again")
            model_changes.append(
                f"with Rebalance yes, turning model mode off trims each held pair at {at}, "
                "which can sell positions the model sized")
        elif proposed.model != current.model:
            model_changes.append(
                "with Rebalance yes, a change of model re-prices every held pair at the new "
                "model's chance of paying, which can sell part or all of them")
    elif all(side.category_k is None and side.k_by_days is None
             for side in (current, proposed)):
        # The run's own k, which every live Kelly trim reads while neither side
        # has a table (pair_interval_discount)
        if proposed.interval_discount > current.interval_discount:
            changes.append(f"k goes from {_exact_number(current.interval_discount)} to "
                           f"{_exact_number(proposed.interval_discount)}, which lowers a "
                           "time-series pair's chance of paying")
    else:
        # The k a held pair is trimmed at, cell by cell; a side without a table
        # reads its single k in every cell
        rises = _k_cell_rises(current, proposed)
        if rises:
            table_changes.append(_k_rises_text(rises))
        # A pair with no category has no k on a side with a per-category k
        # table, so it is never trimmed there, and one whose days K by days
        # has no group for has none on a side with K by days: only a move that
        # turns that table off can give it one
        if current.category_k is not None and proposed.category_k is None:
            at = (f"k {_exact_number(proposed.interval_discount)}" if proposed.k_by_days is None
                  else "the k K by days gives the days between their deadlines")
            table_changes.append("pairs whose series Kalshi's category listing lacks, never "
                                 f"trimmed with per-category k on, can be trimmed at {at}")
        if current.k_by_days is not None and proposed.k_by_days is None:
            at = (f"k {_exact_number(proposed.interval_discount)}" if proposed.category_k is None
                  else "the k the per-category k table gives their category")
            table_changes.append(
                "pairs whose days between deadlines cannot be read or are over "
                f"{DEADLINE_GAP_GROUPS[-1][1]}, and lone legs whose partner closed away from "
                f"its deadline, never trimmed with {K_BY_DAYS_LABEL} on, can be trimmed at {at}")
    # The wait after a trade applies with a table as without one
    if proposed.rebalance_wait_days < current.rebalance_wait_days:
        changes.append("the wait after a trade goes from "
                       f"{_rebalance_wait_text(current.rebalance_wait_days)} to "
                       f"{_rebalance_wait_text(proposed.rebalance_wait_days)}, so a pair "
                       "can be sold down sooner after its last trade")
    if not changes and not table_changes:
        return model_changes
    # Each table change can hold commas of its own: a comma before its "and"
    # marks where it starts
    parts = ([" and ".join(changes)] if changes else []) + table_changes
    named = ", and ".join(parts)
    # Every change reaches a lone leg as well as a pair, but in model mode,
    # which trims no lone leg (the model cannot score one)
    held = ("each exact held time-series pair" if proposed.model is not None
            else "each exact held time-series pair, or lone leg whose partner has paid out,")
    return [f"with Rebalance yes, these settings can sell more of the held pairs: {named}; "
            f"{held} worth "
            "more than its new Kelly size is sold down to it before anything is bought, once "
            "the wait since its last trade has passed", *model_changes]


def order_api_version_error() -> str | None:
    """
    Return an error message if ORDER_API_VERSION is not exactly the str "v2".

    main.main() and the human-run order-path probe's main() call this right
    after parsing their arguments, before logging is configured or any
    request is made, and pass a message to parser.error, which exits 2. Reads
    ORDER_API_VERSION at call time, so a test can monkeypatch it.

    Returns:
        str | None: None if ORDER_API_VERSION is exactly "v2"; otherwise one
            line naming the value and saying to set it to "v2".
    """
    value = ORDER_API_VERSION
    if type(value) is str and value == "v2":
        return None
    return (
        f"config.ORDER_API_VERSION is {value!r}, but \"v2\" (POST {V2_ORDER_PATH}) is the "
        "only order path this bot has: Kalshi retired the legacy /portfolio/orders order "
        "endpoint, so there is nothing to switch to. Set ORDER_API_VERSION = \"v2\" in "
        "config.py."
    )


def create_new_output(path: Path) -> tuple[Path, BinaryIO]:
    """
    Exclusively create `path`, suffixing "-1", "-2", … if that exact name exists.

    Every generated output in this project is named from a local timestamp. Two
    writers that render the same timestamp string resolve to one path, and the
    second truncates the first — silently discarding a run's rows on the very
    path that exists to guarantee they are never dropped (TS-18). Exclusive
    creation (O_EXCL, via Path.open("xb")) makes that impossible rather than
    merely improbable: two processes racing for one name cannot both win,
    however fine the timestamp in it.

    Only FileExistsError is retried. Any other OSError — a permission failure, a
    full disk — propagates on the first attempt rather than being retried
    OUTPUT_NAME_MAX_ATTEMPTS times against a cause that will not change.

    Args:
        path (Path): Desired path. Used verbatim when free; otherwise its stem
            gains a "-N" suffix, so "trade_log_….xlsx" becomes
            "trade_log_…-1.xlsx". The suffix is "-", never "_", so it can never
            be misread as another timestamp component.

    Returns:
        tuple[Path, BinaryIO]: The path actually created and its open binary
            handle, positioned at byte 0. The CALLER closes the handle.

    Raises:
        OSError: If creation fails for any reason other than a name collision,
            or if the final uuid-suffixed attempt also fails.
    """
    for attempt in range(OUTPUT_NAME_MAX_ATTEMPTS):
        candidate = (
            path if attempt == 0
            else path.with_name(f"{path.stem}-{attempt}{path.suffix}")
        )
        try:
            return candidate, candidate.open("xb")
        except FileExistsError:
            continue
    # Pathological. One unguarded attempt on a random name, so an operator gets a
    # real OSError rather than a silent loop.
    final = path.with_name(f"{path.stem}-{uuid4().hex[:8]}{path.suffix}")
    return final, final.open("xb")
