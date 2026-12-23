"""
File: defaults_server.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    A small local web server that saves the live trading defaults
    (config.LIVE_DEFAULTS_FILE, live_defaults.json), which every live run
    starts from, and starts live trading runs with them. Run by a person,
    deliberately, from a terminal, through the launcher at the checkout's
    root (./start_dashboard.sh [--seed] [--no-browser], which checks that its
    Python can import the live bot and starts the live dashboard too) or directly:

        python3 -m kalshi_betting.defaults_server [--seed] [--no-browser]

    On start it opens one page: with --seed the trading page proposing the
    seed values; otherwise the trading page as it opens on its own, on the
    live defaults in force. When its port is already taken by this
    checkout's own server, running this checkout's current code, it opens
    that page from the running server and exits, starting nothing; when the
    port is held by that server running older code, by another checkout's
    server, or by anything else, it refuses (exit 2). With --no-browser it
    opens no page; the launcher passes it when the live dashboard opens one.

    Its pages:
      - /confirm, the trading page. With no address fields it proposes the
        live defaults in force, exactly as they are, a saved model included
        (or, for a file an older version saved, that file's values in their
        new form; with none saved, the seed values,
        config.LIVE_DEFAULTS_SEED); with fields in its address (from a link,
        --seed, or its own dropdown bar) it proposes those. At its top, a
        bar of eighteen controls, the backtest page's filter bar's in that
        bar's order and words, Pair choice (which that bar has not, since
        a backtest always weighs every pair) and K by days (which it has not
        either, since a backtest measures its own values), shows the
        proposal: first
        model mode's two dropdowns, Model based trading and Model (whether
        to trade at a trained model's forecast of the chance a pair pays, in
        place of k, and which model file), then the other sixteen;
        choosing another value shows the page again proposing it, and
        nothing is written on the way. Under the bar it shows the live
        defaults in force beside the proposed ones with every change
        highlighted, in red what the change can sell or leave in place
        (turning per-category k off keeps the values its table held fixed;
        turning it on with Rebalance yes lifts a minimum price move; model
        mode switches several settings off and lets one trade reach the
        whole size cap; turning it off keeps the values it held fixed), and,
        when the proposal turns per-category k on or changes its table, that
        table whole: a k for each Kalshi category in each band of mid
        spread; with K by days on, its values beside the set k; with model
        mode on, the model to trade with, and how it
        scored when tested month by month. It offers three buttons, always in this order: Dry run
        (runs the live bot with the proposed settings but sends no orders,
        and saves nothing), Confirm and save (writes the proposal, or, when
        nothing changes, writes nothing), and, last and set apart, Confirm
        and trade (saves the proposal when it changes anything, then runs
        the live bot with it, placing real orders). Closing the tab cancels.
        With no live defaults saved, every live run refuses to start, so this
        is also how the first file is made. A file an older version saved
        (one holding a setting this version replaced or no longer has, such
        as add_to_held_pairs, trim_to_kelly and trim_min_rise, which
        rebalance and min_price_move replaced, or the same-title cap, which
        nothing replaced) is refused by every live run too: this page then
        counts nothing as in force, says so above the table, and one Confirm
        and save replaces the file. The other pages (/ and /saved) show a
        notice with a link to this page holding the old file's values in
        their new form. Saved values this page cannot carry as they are (a
        name LiveSettings takes but a link may not hold, such as one with two
        spaces in a row) are not proposed with no address fields: /confirm
        answers instead with a page (409) that says why, has no buttons and
        links to the seed values. GET /trade answers with a redirect here.
      - /scheduler, the dashboard's Scheduler tab: a Start scheduler button,
        which starts the scheduler daemon (python -m kalshi_betting.scheduler)
        after the checks Confirm and trade goes through, and a table with one
        row per scheduled run: its date, time and a short line per trade. A
        red line under the scheduler's state says when the saved model's
        file may not be used, and Start scheduler is then refused, since
        every run it started would stop before any request; with a usable
        model saved, every scheduled run trades real money at its forecasts.
      - /runs/<id> shows one run: while it runs, its progress and the end of
        its output; once it ends, its outcome, read from the result file the
        run wrote (main.py --result-file) and the exit code, with each pair
        and the Kalshi category and tag it is filed under.
      - / lists what the server is for and the newest runs; /saved shows the
        defaults in force after Confirm and save (with ?unchanged=1, after a
        Confirm and save that changed nothing); /checkout answers which
        checkout this server serves and a fingerprint of the code it loaded,
        as JSON (a second start in the same checkout reads it to find its own
        server on the port).

    The live dashboard's tab page shows the trading page as its Trading tab
    and the latest run's page as its Run tab, each in a frame: those two
    pages tell the tab page, through the browser's postMessage, what they
    show (the trading page its proposal, as its address's query, which
    names every field, the model's fingerprint included; a run page its
    run's id), and nothing else. No page of this server listens for
    messages, so nothing another page sends can change what a page proposes
    or press its buttons.

    Each run is its own `python -m kalshi_betting.main --mode prod` process,
    started with all seventeen toggles as explicit flags (config.live_settings_argv)
    so it trades exactly what its page showed, in a new session (so Ctrl-C on
    this server, or closing its terminal, never reaches it), from
    config.PROJECT_ROOT, writing everything it prints to its own folder under
    config.LIVE_RUNS_DIR. The server never places an order itself. The one other
    process it starts is the scheduler daemon, also in a new session; it never
    stops either.

Dependencies:
    Imports config and run_lock only (besides the standard library). From
    config: LiveSettings, live_toggle_values (each toggle's value as the
    saved file writes it, which the fingerprint hashes), LiveDefaultsError
    (a refused saved file),
    LiveDefaultsOutdated (a file an older version saved, which carries what
    it reads as now, offered here for one more save), _RETIREMENTS (the old
    settings each change retired; the notice about such a file reads which
    ones Rebalance replaced) and the saved-defaults helpers
    (read_saved_live_defaults, save_live_defaults, live_settings_changes,
    describe_live_settings, live_rule_warnings, rebalance_change_warnings,
    live_defaults_source), the per-category k table's pieces (KTable,
    whose digest names a table in a link; KCell, one of its cells, and
    k_band_label, a band's label, with which the confirmation page shows a
    table whole; read_k_table_file, the one read of the backtest's latest
    table, and K_TABLE_FILENAME, its name, which a bar note gives;
    CATEGORY_K_FIXED_TOGGLES, the toggles a table holds fixed; and
    stage_live_defaults, the save's own check run alone, which the bar's
    Per-category k menu asks before it offers a table),
    live_settings_argv (a run's flags), live_setting_text (the dropdown bar
    words each choice as the table does, and a red line names each value a
    turned-off table held fixed in those words), check_filter_name and
    filter_name_refusal (the names a
    link may exclude, and the names the bar may list), the seed values and
    their source note, the source-note pattern, the exit codes, the run
    result's format tag, the DEFAULTS_SERVER_* and SCHEDULER_* constants,
    the dropdown bar's choices (DEFAULTS_SERVER_SPREAD_BANDS,
    DEFAULTS_SERVER_SIZE_CAPS, INTERVAL_DISCOUNT_SWEEP,
    BUY_MIN_DAYS_TO_CLOSE_CHOICES, MIN_PRICE_MOVES, REBALANCE_MATURITY_DAYS,
    REBALANCE_WAIT_DAYS_CHOICES, TAKE_PROFIT_LEVELS, TAKE_PROFIT_MIN_DAYS), the
    backtest page's names file (BACKTEST_FILTER_NAMES_*),
    LIVE_DASHBOARD_ORIGINS (the only pages that may frame this server's),
    count_text (a run page writes an add-on's held count exactly),
    SALE_KIND_KELLY_TRIM (a run page marks a Kelly trim), and model mode's
    pieces: ModelPin (the pin a model field's fingerprint is turned back
    into), ModelEntry (one entry of the models folder's list),
    MODEL_FIXED_TOGGLES (the toggles model mode holds fixed, which the bar
    holds at Yes), MODEL_KINDS and MODEL_NAMES (the Model menu's order of
    kinds and each kind's name), MODEL_FILE_PATTERN (when a model file not
    in the list was trained, read from its name),
    read_model_manifest (the one reader of that list, which this server
    calls through the module as config.read_model_manifest, once per
    request) and check_model_pin (the check of a pinned model file before a
    save, trade or dry run; before the bar's Model menu offers a file other
    than the proposal's own; on every trading page in model mode, for the
    proposal's own model, whose failure turns the three buttons into
    placeholders; and on every Scheduler tab load while the saved defaults
    hold a model; called the same way; it reads the list once more for
    itself each time). From run_lock:
    held() and holder(), to refuse a real-money run while another live
    trading run holds the machine's lock, and scheduler_held() and
    scheduler_holder(), to tell whether a scheduler daemon is running, from
    which checkout and since when (for the Scheduler tab, and for the
    attention warning, which counts the newest scheduled run with no end as
    still going only while a scheduler of this checkout that was already
    running when it started still runs).
    It reads config.LIVE_DEFAULTS_FILE, config.PROJECT_ROOT,
    config.LIVE_RUNS_DIR and config.LIVE_RUN_LOCK_FILE through the module at
    call time, so the tests' redirects reach it; read_k_table_file reads
    config.K_TABLE_FILE the same way, and read_model_manifest and
    check_model_pin read config.MODELS_DIR that way too. Nothing imports
    this module: it is a tool a person runs, and tests/test_defaults_server.py
    checks that no other module of the package imports it, and that it
    imports nothing of the package but config and run_lock.

Notes:
    It listens on 127.0.0.1 only, answers one request at a time (so two
    saves or two starts can never interleave) and never serves the
    dashboard: any script on a page served from its own address could press
    its buttons. Every request it can read must name this server in its Host
    header (a DNS-rebinding defence); one it cannot read (a malformed request
    line, say) gets only a refusal page. A POST must also come from this
    server's own page (its Origin header), carry the token that page was
    built with (an HMAC, keyed by this process, over the page's purpose —
    "confirm" or, for the scheduler page, "scheduler" — the fingerprint of the
    defaults in force, a one-time nonce and the proposed fields) and find
    the same defaults still in force; otherwise it is refused, or the page
    is shown again against the defaults now in force. A page's nonce works
    once: a second POST of the same page (a double click, a resubmit) is
    sent to what the first one produced, and nothing is done twice. Which
    button was pressed (the action) is not signed, since one form carries
    several buttons; every action's own checks are made again. Every
    response, a refusal included, is sent as HTTP/1.0 with the same five
    headers. Its Content-Security-Policy lets a browser run only the three
    scripts whose hashes it names, and lets only the live dashboard's tab
    page (config.LIVE_DASHBOARD_ORIGINS, never the backtest page, nor any
    other web page) show this server's pages in a frame; it sends no
    X-Frame-Options, which that policy replaces. The three scripts: the
    arming script enables the buttons only after the page has been visible
    for DEFAULTS_SERVER_CONFIRM_ARM_MS and the mouse moves or a key is
    pressed, so a click aimed at another page cannot land on one, and
    disables them for good once a box of the bar's menus is ticked (the
    table and the form show the ticks only once Apply has asked for the
    page again) and once one is pressed, when it also makes the page inert
    and tells the framing tab page a press is on its way (kalshi-sending),
    so neither the bar nor the tab page loads another page over the
    press; the bar script sends the
    dropdown bar (a separate form that only asks for the trading page
    again, never posts) when a dropdown changes or a menu's Apply is
    pressed, and from that moment makes the whole page inert (nothing on
    it can be clicked, focused or typed into) until the page for the new
    choice replaces it, so a button armed here can never send this page's
    proposal while the bar shows another; and the notifier tells the
    framing tab page what the page shows. None of them changes the buttons'
    form but the arming script, and none listens for messages. Every
    proposal change is a whole new page, whose buttons start disabled and
    wait out the arming delay again. A button that does not apply is still
    shown, disabled, in its place, with the reason beside it, so the
    real-money button is always last and never moves under a habitual
    click. The source note a page proposes must be
    one of the two shapes config.LIVE_DEFAULTS_SOURCE_PATTERN allows, or be
    left out, and the seed's note may label only the seed values, so a
    crafted link cannot choose the note's words. A link names per-category k
    (its category_k field) as off or by a table's digest, never as the
    table itself: the page proposes the saved table, or else the backtest's
    latest (config.K_TABLE_FILE, k_table.json beside the backtest page, read
    when the link arrives), whichever has that digest. A digest neither has
    proposes nothing: the page shows the saved live defaults as they are
    instead, with a banner naming the table (and a POST from a page that is
    not stale is refused). A link that leaves the field out keeps the saved
    choice, and with a table saved it may not move a toggle the table holds
    fixed (config.CATEGORY_K_FIXED_TOGGLES). A link names model mode (its
    model field: trading at a trained model's forecast of the chance a pair
    pays, in place of k) as off or by the model file's fingerprint (the 64
    hex digits of its SHA-256), never as the pin itself: the page proposes
    the saved pin, or else the entry of the models folder's list
    (config.read_model_manifest, read afresh for each request) with that
    fingerprint. A fingerprint neither has proposes nothing, as a gone
    table does, with a banner of its own. A link that leaves the field out
    keeps the saved choice, and with a model saved it may not move a toggle
    model mode holds fixed (config.MODEL_FIXED_TOGGLES). No save, trade or
    dry run with a model goes ahead unless the model is exactly an entry of
    that list and its file passes config.check_model_pin (its fingerprint,
    its place in the list and the library versions it was trained under);
    turning model mode off is never checked; the page signs the file name
    it shows beside the fingerprint, and a POST whose fingerprint now names
    another file (the list was rewritten in between) shows the page again
    instead of saving or running. When the proposal's model file fails
    those checks, the page says why in red and its three buttons are
    placeholders. Dry run works in model mode: the run gets every toggle as
    a flag, the pin as --model=<its JSON>, and main.py sizes it with the
    model's forecasts, and Confirm and trade in model mode trades real money
    at them, as every scheduled run does while model mode is saved. The
    dropdown bar's first two dropdowns
    turn model mode on or off (Model based trading: No or Yes) and pick the
    model file (Model: each kind's newest file in that list, then the saved
    model, marked "(saved)", and the proposal's own, each file other than
    the proposal's own only when it passes those checks and a save of it
    would be taken); picking Yes makes the bar script set every toggle model
    mode holds fixed to its fixed value, and the page for it offers each of
    those toggles that value alone and k its own, while the size cap, the
    pair choice, the four rebalance settings and both exclusions stay free. The dropdown
    bar's Per-category k menu
    offers No, Yes (the saved table, or with none saved the proposal's own
    or else the backtest's latest) and Yes (new table)
    (the backtest's latest, where it differs from the saved one), each table
    only when a save of it would be taken, but for the proposal's own table,
    which is always offered and selected, as every dropdown's own value is;
    picking a table makes the bar script set every toggle the table
    holds fixed to its fixed value and untick every excluded name, and the
    page for it offers each of those toggles that value alone, and k, the
    size cap and the wait after a trade their own. K by days (its k_by_days
    field: a k for each group of days between a pair's two deadlines) is
    named the same way, as off or by its values' digest, which the server
    turns back into the saved values or the backtest's latest
    (config.read_k_by_days_file, read afresh for each request); its menu
    offers No, Yes and Yes (new values), each set of values only when a save
    of it would be taken, which needs Pair choice at "Highest expected
    return" and the settings the values were measured with. While it is on,
    the page offers those settings, Pair choice and k their own value alone,
    and neither per-category k nor a model, so a held setting is changed only
    after No is picked. A link that leaves the field out keeps the saved
    choice, and may then move none of what it needs. A link may name several
    categories and several tags to exclude (an exclude_category or
    exclude_tag field given more than once, at most
    config.DEFAULTS_SERVER_MAX_FILTER_NAMES of each, no name twice; a second
    spelling of one name in another letter case is left out). They are
    checked for form only (each one printable name with no two spaces in a
    row, which a browser would show as one; a category never written as a
    tied tag; a tag tied to a category, "Sports · Basketball", with both
    halves), so a link can still put words of its own there: the page shows
    them as a highlighted change, and a name no Kalshi series is filed under
    matches no pair (it excludes nothing). The headers never
    include "Referrer-Policy: no-referrer": under it a browser sends a POST's
    Origin as "null", and every honest save would be refused.

    These checks tell this server's own pages from other web pages. They do
    not identify local programs: anything on this machine that can connect
    to 127.0.0.1 on the server's port can fetch a page and post it back, and
    so save settings or start a run. Stop the server when you are done.

    A real-money run is refused while a run started from this checkout's
    server is still going (one started before a restart of the server
    included, found by the lock its process holds on its output.log) or
    while another live trading run, or the V2 probe, holds the machine's lock (run_lock.held,
    a momentary check that a starting run's own wait rides out); a dry run
    only while a run started from this checkout's server is still going.
    Confirm and trade is also refused, until a box is ticked, when the newest
    finished real-money run that says anything about the account (this
    server's or the scheduler's, each scheduled run read from its own record
    and result file; a dry run, a run still going, a run that stopped before
    it could send an order, or a clean run none of whose pairs or sales sent
    an order, is passed over) ended needing attention (exit
    config.EXIT_TRADES_NEED_ATTENTION) or without a clean result. The server
    never stops a run: killing one while it sends orders could leave half of
    a pair open.

    The one request it makes itself is to its own port, when a start finds
    that port taken: GET /checkout, with no proxy, no redirect followed, a
    bounded wait and a bounded read. Only an answer naming this checkout
    (config.PROJECT_ROOT, resolved) counts as its own server, and it is
    reused only when the code it loaded matches this checkout's code now
    (a SHA-256 over the package's .py files), so a server left running
    across a code change is restarted rather than trusted with a run;
    anything else gets a refusal. That answer is a claim, not proof: a local
    program listening on the port could make it, as it could already serve
    look-alike pages at the addresses the dashboard opens.

    The trading page's Exclude menus list every name the proposal excludes,
    then the names in the backtest page's names file
    (config.BACKTEST_FILTER_NAMES_FILENAME in PROJECT_ROOT, of which at most
    config.BACKTEST_FILTER_NAMES_MAX_BYTES is read), each name held to the
    rules a link's names are. Without a usable file the menus list only the
    excluded names, and a grey note says why; the page works the same
    either way.
"""
import argparse
import errno
import fcntl
import hashlib
import hmac
import html
import http.client
import json
import logging
import logging.handlers
import math
import os
import re
import secrets
import signal
import subprocess
import sys
import urllib.request
import webbrowser
from base64 import b64encode
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import replace as dc_replace
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode

from . import config, run_lock
from .config import (
    _RETIREMENTS,
    BACKTEST_FILTER_NAMES_FILENAME,
    BACKTEST_FILTER_NAMES_FORMAT,
    BACKTEST_FILTER_NAMES_MAX_BYTES,
    BUY_MIN_DAYS_TO_CLOSE_CHOICES,
    CATEGORY_K_FIXED_TOGGLES,
    DEADLINE_GAP_GROUPS,
    DEFAULTS_SERVER_CHECKOUT_MAX_BYTES,
    DEFAULTS_SERVER_CHECKOUT_TIMEOUT_SECONDS,
    DEFAULTS_SERVER_CONFIRM_ARM_MS,
    DEFAULTS_SERVER_HOST,
    DEFAULTS_SERVER_INDEX_RUNS,
    DEFAULTS_SERVER_MAX_FILTER_NAMES,
    DEFAULTS_SERVER_MAX_REQUEST_BYTES,
    DEFAULTS_SERVER_PORT,
    DEFAULTS_SERVER_RUN_LOG_TAIL_BYTES,
    DEFAULTS_SERVER_RUN_LOG_TAIL_LINES,
    DEFAULTS_SERVER_RUN_REFRESH_SECONDS,
    DEFAULTS_SERVER_SCHEDULED_ROWS,
    DEFAULTS_SERVER_SCHEDULER_REFRESH_SECONDS,
    DEFAULTS_SERVER_SIZE_CAPS,
    DEFAULTS_SERVER_SOCKET_TIMEOUT_SECONDS,
    DEFAULTS_SERVER_SPREAD_BANDS,
    EXIT_NO_TRADEABLE_SHARDS,
    EXIT_OK,
    EXIT_RUN_IN_PROGRESS,
    EXIT_SKIPPED_LOW_BALANCE,
    EXIT_TIME_SERIES_SKIPPED,
    EXIT_TRADES_NEED_ATTENTION,
    INTERVAL_DISCOUNT_SWEEP,
    K_BY_DAYS_FILENAME,
    K_BY_DAYS_LABEL,
    K_TABLE_DIGEST_HEX_DIGITS,
    K_TABLE_FILENAME,
    LIVE_DASHBOARD_ORIGINS,
    LIVE_DEFAULTS_SEED,
    LIVE_DEFAULTS_SEED_SOURCE,
    LIVE_DEFAULTS_SOURCE_PATTERN,
    LIVE_RUN_RESULT_FORMAT,
    MIN_PRICE_MOVES,
    MODEL_FILE_PATTERN,
    MODEL_FIXED_TOGGLES,
    MODEL_KINDS,
    MODEL_NAMES,
    PAIR_CHOICE_EXPECTED,
    PAIR_CHOICE_LABELS,
    PAIR_CHOICES,
    REBALANCE_MATURITY_DAYS,
    REBALANCE_WAIT_DAYS_CHOICES,
    SALE_KIND_KELLY_TRIM,
    SCHEDULED_RUNS_DIRNAME,
    SCHEDULER_JOB_TIMEOUT_SECONDS,
    SCHEDULER_RUN_TIMES,
    SCHEDULER_STATE_FILENAME,
    TAG_SCOPE_SEPARATOR,
    TAKE_PROFIT_LEVELS,
    TAKE_PROFIT_MIN_DAYS,
    KByDays,
    KCell,
    KDaysGroup,
    KTable,
    LiveDefaultsError,
    LiveDefaultsOutdated,
    LiveSettings,
    ModelEntry,
    ModelPin,
    check_filter_name,
    count_text,
    describe_live_settings,
    filter_name_refusal,
    gap_group_label,
    k_band_label,
    live_defaults_source,
    live_rule_warnings,
    live_setting_text,
    live_settings_argv,
    live_settings_changes,
    live_toggle_values,
    read_k_by_days_file,
    read_k_table_file,
    read_saved_live_defaults,
    rebalance_change_warnings,
    save_live_defaults,
    stage_live_defaults,
)

# The fields a confirmation request carries, in the GET query and repeated in
# the POST body; the signed text is built from exactly these, as raw strings.
# category_k (per-category k) comes first, as its menu does in the dropdown
# bar: "off", or the digest of the per-category k table to use
# (config.KTable.digest), which _proposal turns back into that table;
# k_by_days (K by days) is "off" or its values' digest (config.KByDays.digest)
# the same way. model
# (model mode) follows it, since both choose what prices a pair: "off", or the
# fingerprint of the model file to trade with (config.ModelPin.digest, the
# file's SHA-256), which _proposal turns back into that file's pin
_FIELDS = ("category_k", "model", "tier_floors", "spread_min", "spread_max", "k", "size_cap",
           "rebalance", "min_price_move", "rebalance_min_days_to_maturity",
           "rebalance_wait_days", "sell_at", "sell_min_days", "buy_min_days_to_close",
           "pair_choice", "k_by_days", "exclude_category", "exclude_tag", "source")
# The fields a link built by an older version could carry, in the order the
# changes came: add_to_held_pairs, trim_to_kelly and trim_min_rise, which
# rebalance and min_price_move replaced; category (a category to trade), which
# exclude_category replaced; tag (a tag to trade), which exclude_tag replaced;
# and same_title_size_cap (an extra per-trade cap on same-title pairs), which
# nothing replaced, since the bot trades time-series pairs only. A link naming
# one is refused with a message that says which change it predates
_RETIRED_FIELDS = ("add_to_held_pairs", "trim_to_kelly", "trim_min_rise", "category", "tag",
                   "same_title_size_cap")
# The fields a proposal must carry; every other one may be left out
_REQUIRED = ("tier_floors", "spread_min", "spread_max", "k", "size_cap")
# The fields a request may give more than once: one per excluded category or tag named
_REPEATABLE = ("exclude_category", "exclude_tag")
# The largest number of fields a query or form may hold: the seventeen of its
# nineteen fields given once (the two name lists, exclude_category and
# exclude_tag, are counted below), the fingerprint, nonce, token, action,
# acknowledgement and the model file name a page in model mode signs
# (model_file), with one to spare, plus the most categories and tags a link
# may name; more is refused unread
_MAX_FIELDS = 24 + 2 * DEFAULTS_SERVER_MAX_FILTER_NAMES
# A plain decimal number in ASCII digits: no underscores, spaces, digits of
# other scripts, "nan" or "inf"
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", re.ASCII)
# A whole number of days: one to six ASCII digits, with no sign or spaces
_WHOLE_NUMBER = re.compile(r"\d{1,6}", re.ASCII)
# A token or fingerprint: 64 lower-case hex digits (a SHA-256 hex digest). A
# model file's fingerprint (config.ModelPin.digest), as the model field spells
# it, is one too
_HEX64 = re.compile(r"[0-9a-f]{64}", re.ASCII)
# A per-category k table's digest as the category_k field spells it, or that
# of the K by days values as the k_by_days field does: exactly as many
# lower-case hex digits as config.KTable.digest and config.KByDays.digest give
_TABLE_DIGEST = re.compile(rf"[0-9a-f]{{{K_TABLE_DIGEST_HEX_DIGITS}}}", re.ASCII)
# A page's one-time nonce: 32 lower-case hex digits
_HEX32 = re.compile(r"[0-9a-f]{32}", re.ASCII)
# A run's id: 16 lower-case hex digits
_RUN_ID = re.compile(r"[0-9a-f]{16}", re.ASCII)
# A run's folder under config.LIVE_RUNS_DIR: its UTC start time, then its id
_RUN_FOLDER = re.compile(r"\d{8}T\d{6}Z-([0-9a-f]{16})", re.ASCII)
# A Content-Length value: one or more ASCII digits
_DIGITS = re.compile(r"\d+", re.ASCII)
# The media type a browser gives a form it posts
_FORM_TYPE = "application/x-www-form-urlencoded"
# The rotating log file's name in PROJECT_ROOT
_LOG_NAME = "kalshi_defaults_server.log"
# What the trading page's buttons post as "action"
_CONFIRM_ACTIONS = ("save", "trade", "dry_run")
# The purpose every token this server issues signs: the trading page's form,
# the form of that page (the scheduler page's has its own, below)
_CONFIRM_PURPOSE = "confirm"
# The same two for the scheduler page's form, its Start scheduler button
_SCHEDULER_PURPOSE = "scheduler"
_SCHEDULER_ACTIONS = ("start",)
# A scheduled run's record in config.SCHEDULED_RUNS_DIRNAME (scheduler.py writes
# it; the run's result sits beside it as <name>.result.json)
_SCHEDULED_RECORD = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{8}\.json", re.ASCII)
# What a trade's line starts with, by the pair's status
_TRADE_VERBS = {"executed": "Bought", "simulated": "Would buy", "failed": "Not filled:",
                "rolled_back": "Rolled back:", "rollback_failed": "ROLLBACK FAILED:",
                "manual_review": "CHECK BY HAND:"}
# What the line of a "failed" pair that sent no order starts with instead: it
# was stopped before its first order, so no order of it could fill
_NOT_SENT_VERB = "Not sent:"
# What a run that traded nothing, or ended other than cleanly, says, by exit code
_SCHEDULED_EXITS = {
    EXIT_SKIPPED_LOW_BALANCE: "Skipped: balance below the minimum",
    EXIT_TRADES_NEED_ATTENTION: "Needs manual review: check positions and cash",
    EXIT_NO_TRADEABLE_SHARDS: "Nothing scanned",
    EXIT_TIME_SERIES_SKIPPED: "Bought nothing: could not tell what the account holds",
    EXIT_RUN_IN_PROGRESS: "Skipped: another run was trading",
}
# The longest market name a trade's line shows (the whole name is its tooltip)
_LINE_NAME_CHARS = 70
# The red line above the Start scheduler button
_SCHEDULER_MONEY_LINE = ("Start scheduler places real orders: it runs the live bot with the "
                         "saved defaults at every scheduled time, and at once if the latest "
                         "one has no run.")
# The red line under the scheduler's state when the saved defaults' model may
# not be used ({words}: the model as the settings table names it; {why}: the
# first check it fails, _model_refusal)
_SCHEDULER_MODEL_UNUSABLE = ("The saved model {words} cannot be used: {why}. Every scheduled "
                             "run would stop before trading. Pick another model, or No under "
                             "Model based trading, on the Trading tab and save.")
# The query the page a Confirm and save that changed nothing is sent to:
# /saved, saying nothing was written
_UNCHANGED_QUERY = "unchanged=1"
# The files of a run's folder: the result main.py --result-file writes, what
# the run printed, and what the run is (written before it starts)
_RESULT_NAME, _OUTPUT_NAME, _RUN_NAME = "result.json", "output.log", "run.json"
# The ids of the buttons the arming script (_CONFIRM_JS) arms, in page order:
# Dry run, Confirm and save, Confirm and trade, and the scheduler page's Start
# scheduler. A placeholder for a button that
# does not apply has no id, so it is never armed
_ARMED_BUTTONS = ("confirm-dry-run", "confirm", "confirm-trade", "start-scheduler")
# UTC times as a run's folder records them (run_lock and the run result write
# the same format), and the start time at the head of a run folder's name
_TIME = "%Y-%m-%dT%H:%M:%SZ"
_FOLDER_TIME = "%Y%m%dT%H%M%SZ"
# The UTC moment a trained model file's name carries (config.MODEL_FILE_PATTERN's
# "moment" group), when it was trained, to the second
_MODEL_FILE_TIME = "%Y%m%dT%H%M%SZ"

# The scripts the pages run, each allowed by its hash and nothing else.
#
# The arming script, the trading page's: it enables the page's buttons (those
# of _ARMED_BUTTONS present) only after the page has been visible for
# DEFAULTS_SERVER_CONFIRM_ARM_MS and the mouse moves or a key is pressed, and
# disables them again whenever the page is hidden. It disables them for good
# once a box is ticked or unticked in one of the bar's menus (the table and
# the form show the ticks only once Apply has asked for the page again), and
# once the form is sent, so a second click sends nothing. Once the form is
# sent it also makes the whole page inert (nothing on it can be clicked), so
# the bar cannot ask for another page over the press on its way, and, on a
# page shown in the dashboard, tells the tab page a press is on its way
# (kalshi-sending, to each of its two origins), so the tab page does not
# load the Trading frame again before the answer arrives
_CONFIRM_JS = """
(function() {
  var IDS = __IDS__;
  var buttons = IDS.map(function(id) { return document.getElementById(id); })
                   .filter(function(b) { return b; });
  if (!buttons.length) { return; }
  var timer = null;
  var ready = false;
  var sent = false;
  var ticked = false;
  function disableAll() {
    buttons.forEach(function(b) { b.disabled = true; });
  }
  var form = buttons[0].form;
  if (form) {
    form.addEventListener('submit', function() {
      sent = true;
      if (window.parent !== window) {
        __ORIGINS__.forEach(function(origin) {
          window.parent.postMessage({type: 'kalshi-sending'}, origin);
        });
      }
      // Only after the submission has read which button was pressed: a
      // disabled button sends no value
      setTimeout(function() {
        disableAll();
        document.body.inert = true;
      }, 0);
    });
  }
  // A change outside this form: a box of the bar's menus, ticked or
  // unticked, which neither the table nor this form carries until Apply
  // asks for the page again (a dropdown's change asks for it at once)
  document.addEventListener('change', function(e) {
    if (e && e.target && form && e.target.form === form) { return; }
    ticked = true;
    disableAll();
  });
  function watch() {
    if (document.visibilityState === 'visible') {
      if (timer === null && !ready) {
        timer = setTimeout(function() { ready = true; }, ARM_MS);
      }
    } else {
      if (timer !== null) { clearTimeout(timer); timer = null; }
      ready = false;
      disableAll();
    }
  }
  function arm() {
    if (ready && !sent && !ticked && document.visibilityState === 'visible') {
      buttons.forEach(function(b) { b.disabled = false; });
    }
  }
  document.addEventListener('visibilitychange', watch);
  document.addEventListener('mousemove', arm);
  document.addEventListener('keydown', arm);
  watch();
})();
""".replace("__IDS__", json.dumps(list(_ARMED_BUTTONS))).replace(
    "__ORIGINS__", json.dumps(list(LIVE_DASHBOARD_ORIGINS))).replace(
    "ARM_MS", str(DEFAULTS_SERVER_CONFIRM_ARM_MS))

def _query_value(name: str, value: object) -> str:
    """
    Spell one proposal field's value as a confirmation query names it.

    The one spelling, which _settings_query and the dropdown bar's choices
    share, and which _proposal reads back as the same value: a switch as on or
    off, a days-to-maturity limit as its days with "maturity" (None) as 0, an
    unset minimum price movement, sell level, minimum of days or "Skip if
    closing within" days as off, a minimum of days, "Skip if closing within"
    days and the wait after a trade as their digits, per-category k as off or
    its table's digest (config.KTable.digest, which _proposal turns back into
    the table), K by days the same way (config.KByDays.digest), model mode as off or the pinned file's fingerprint
    (config.ModelPin.digest, its 64 hex digits, which _proposal turns back
    into the pin), the pair choice as its own word (one of
    config.PAIR_CHOICES), and every other number as its repr (the exact
    float).

    Args:
        name (str): A proposal field's name (one of _FIELDS, but for
            exclude_category, exclude_tag and source).
        value (object): Its value, as LiveSettings holds it (spread_min and
            spread_max are the band's two ends, k is interval_discount,
            category_k is a KTable or None, k_by_days a KByDays or None,
            model a ModelPin or None).

    Returns:
        str: The field's value in the query.
    """
    if name in ("tier_floors", "rebalance"):
        return "on" if value else "off"
    if name == "rebalance_min_days_to_maturity":
        return str(value or 0)
    if value is None:
        return "off"
    if name in ("category_k", "k_by_days", "model"):
        return value.digest
    if name in ("sell_min_days", "buy_min_days_to_close", "rebalance_wait_days", "pair_choice"):
        return str(value)
    return repr(value)


def _band_value(band: tuple[float, float]) -> str:
    """
    Spell a spread band as the dropdown bar's Spread band choice spells it: its two ends.

    The band dropdown sends no field of its own: the bar script copies its
    choice, "<spread_min>|<spread_max>", into the two hidden fields the
    server reads, each end spelled as the query spells it (_query_value).

    Args:
        band (tuple[float, float]): The band's lower and upper mid-spread ends.

    Returns:
        str: The two ends, joined by "|".
    """
    return f"{_query_value('spread_min', band[0])}|{_query_value('spread_max', band[1])}"


# The dropdowns a per-category k table holds fixed (config.CATEGORY_K_FIXED_TOGGLES,
# the two lists of excluded names aside: the bar script unticks their boxes),
# by the name the bar gives each (the Spread band by its id), with the fixed
# value as the query spells it. The bar script sets each to this value
# whenever its Per-category k menu reads anything but No, so the bar never
# asks for a table with any other value, which the server would refuse
_HELD_FIELDS = {
    "tb-band": _band_value(CATEGORY_K_FIXED_TOGGLES["spread_band"]),
    **{name: _query_value(name, value) for name, value in CATEGORY_K_FIXED_TOGGLES.items()
       if name not in ("spread_band", "exclude_categories", "exclude_tags")},
}

# The dropdowns model mode holds fixed (config.MODEL_FIXED_TOGGLES: per-category
# k and K by days off, tier floors off, the spread band 0-1, no "Skip if
# closing within", no
# sell level and so no minimum of days for it), by the name the bar gives each
# (the Spread band by its id), with the fixed value as the query spells it. The
# bar script sets each to this value whenever Model based trading reads Yes, so
# the bar never asks for a model with any other value, which the server would
# refuse. k, the size cap, the pair choice, the four rebalance dropdowns and
# both Exclude menus are not here: model mode leaves them as picked
_MODEL_HELD_FIELDS = {
    "tb-band": _band_value(MODEL_FIXED_TOGGLES["spread_band"]),
    **{name: _query_value(name, value) for name, value in MODEL_FIXED_TOGGLES.items()
       if name != "spread_band"},
}

# The bar script, the trading page's too: it sends the dropdown bar (the form
# tb-form, which asks for the trading page again by GET and never posts) as
# soon as one of its dropdowns changes; a menu's Apply button sends it too.
# Either way the whole bar goes, every menu's ticks included. Before the bar is
# sent, it first reads Model based trading (tb-modelon, a dropdown that sends
# no field of its own): at Yes it copies the Model menu's choice (tb-model, the
# chosen file's fingerprint; it too sends no field) into the hidden model field
# the server reads, and sets each dropdown model mode holds fixed to its fixed
# value (_MODEL_HELD_FIELDS, written into the script as JSON; Per-category k and
# K by days to No among them), leaving k, the size cap, the pair choice, the four rebalance
# dropdowns and every Exclude tick as they are; at No it sets the model field to off. Then,
# while its Per-category k menu reads anything but No (a table's
# digest), it sets each dropdown a table holds fixed to its fixed value
# (_HELD_FIELDS, written into the script as JSON) and unticks every box of
# the two Exclude menus (a menu may hold no box, one, or several, which the
# form's elements give as undefined, the box itself, or a list), since a table
# excludes nothing. Then it copies the spread band choice into the two fields
# the server reads, and turns off a minimum or limit the other choices do not
# allow (any minimum price movement or days limit with Rebalance no, any
# minimum of days with no sell level), so the bar never asks for a proposal
# the server refuses. Then it makes the whole page inert (the body's inert
# switch: nothing on it can be clicked, focused or typed into) until the page
# for the new choice replaces it. While that page is on its way, a button armed
# on this one would still send this page's proposal, which the bar no longer
# shows. If no page arrives, this one stays inert until it is reloaded. It
# reads and writes the bar's own fields and the body's inert switch, nothing
# else
_BAR_JS = """
(function () {
  var form = document.getElementById('tb-form');
  if (!form) { return; }
  var f = form.elements;
  var HELD = __HELD__;
  var MODEL_HELD = __MODEL_HELD__;
  function untick(name) {
    var boxes = f[name];
    if (!boxes) { return; }
    if (boxes.length === undefined) { boxes = [boxes]; }
    for (var i = 0; i < boxes.length; i++) { boxes[i].checked = false; }
  }
  function settle() {
    var modelOn = f['tb-modelon'];
    if (modelOn && modelOn.value === 'on') {
      f['model'].value = f['tb-model'].value;
      Object.keys(MODEL_HELD).forEach(function (name) { f[name].value = MODEL_HELD[name]; });
    } else if (modelOn) {
      f['model'].value = 'off';
    }
    var table = f['category_k'];
    if (table && table.value !== 'off') {
      Object.keys(HELD).forEach(function (name) { f[name].value = HELD[name]; });
      untick('exclude_category');
      untick('exclude_tag');
    }
    var band = f['tb-band'].value.split('|');
    f['spread_min'].value = band[0];
    f['spread_max'].value = band[1];
    if (f['rebalance'].value === 'off') {
      f['min_price_move'].value = 'off';
      f['rebalance_min_days_to_maturity'].value = '0';
    }
    if (f['sell_at'].value === 'off') { f['sell_min_days'].value = 'off'; }
  }
  function send() {
    settle();
    document.body.inert = true;
  }
  form.addEventListener('submit', send);
  var selects = form.getElementsByTagName('select');
  for (var i = 0; i < selects.length; i++) {
    selects[i].addEventListener('change', function () { send(); form.submit(); });
  }
})();
""".replace("__HELD__", json.dumps(_HELD_FIELDS)).replace(
    "__MODEL_HELD__", json.dumps(_MODEL_HELD_FIELDS))

# The notifier, the trading page's and every run page's: when the page is
# shown in a frame, it sends the page's message (its body's
# data-dashboard-message attribute, JSON) to the frame's parent, addressed to
# each of the live dashboard's tab page's two origins in turn, so the browser
# delivers it only to that tab page. It only sends: no page of this server
# listens for messages
_NOTIFY_JS = """
(function () {
  if (window.parent === window) { return; }
  var text = document.body.getAttribute('data-dashboard-message');
  if (!text) { return; }
  var message = JSON.parse(text);
  __ORIGINS__.forEach(function (origin) { window.parent.postMessage(message, origin); });
})();
""".replace("__ORIGINS__", json.dumps(list(LIVE_DASHBOARD_ORIGINS)))


def _script_hash(script: str) -> str:
    """
    Name one script as the Content-Security-Policy allows it: by the hash of its text.

    Args:
        script (str): The script's text, exactly as a page carries it inside
            its <script> element.

    Returns:
        str: "sha256-" and the base64 SHA-256 of the script's UTF-8 bytes.
    """
    return "sha256-" + b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii")


# The Content-Security-Policy hashes of the three scripts, so the browser runs
# them and nothing else
_CONFIRM_JS_HASH = _script_hash(_CONFIRM_JS)
_BAR_JS_HASH = _script_hash(_BAR_JS)
_NOTIFY_JS_HASH = _script_hash(_NOTIFY_JS)

# The policy every response carries: nothing loads but inline styles and the
# three scripts above, a form may post (or ask for a page) only here, and only
# the live dashboard's tab page, under either of its two addresses, may show a
# page of this server in a frame. That page runs only scripts it pins itself;
# the backtest page, which loads a chart library from the web, may not frame
# one, nor may any other page
_CSP = ("default-src 'none'; style-src 'unsafe-inline'; "
        f"script-src '{_CONFIRM_JS_HASH}' '{_BAR_JS_HASH}' '{_NOTIFY_JS_HASH}'; "
        "form-action 'self'; base-uri 'none'; "
        f"frame-ancestors {' '.join(LIVE_DASHBOARD_ORIGINS)}")

# The type of every page; /checkout alone answers JSON
_HTML_TYPE = "text/html; charset=utf-8"
_JSON_TYPE = "application/json; charset=utf-8"

# The page style: the dashboard's font and heading colour, a changed row in amber
_STYLE = """
body { font-family: sans-serif; max-width: 960px; margin: 0 auto; padding: 24px; color: #212121; }
h1 { color: #1A237E; }
table { border-collapse: collapse; font-size: 14px; margin: 12px 0; }
th, td { border: 1px solid #E0E0E0; padding: 6px 12px; text-align: left; }
th { background: #F5F5F5; }
tr.changed td { background: #FFF8E1; }
.tag { color: #E65100; font-size: 12px; font-weight: 700; }
.note { color: #616161; font-size: 13px; }
.warn { color: #B71C1C; }
.banner { color: #B71C1C; border: 1px solid #B71C1C; padding: 8px 12px; }
.ok { color: #1B5E20; }
ul.trades { margin: 0; padding-left: 0; list-style: none; }
td.when { white-space: nowrap; vertical-align: top; }
.gap { margin-top: 32px; }
.money { color: #B71C1C; font-weight: 700; }
pre { background: #FAFAFA; border: 1px solid #E0E0E0; padding: 8px; font-size: 12px;
      white-space: pre-wrap; overflow-x: auto; }
button { font-size: 15px; padding: 8px 16px; }
#tb-form { position: sticky; top: 0; z-index: 1; background: #FFFFFF; font-size: 14px;
           border-bottom: 1px solid #E0E0E0; padding: 8px 0; line-height: 2.2; }
#tb-form label, #tb-form .menu { margin-right: 12px; white-space: nowrap; }
#tb-form details { display: inline-block; vertical-align: top; }
#tb-form summary { cursor: pointer; }
#tb-form .names { position: absolute; z-index: 2; background: #FFFFFF; max-height: 320px;
                  overflow-y: auto; border: 1px solid #E0E0E0; padding: 6px 10px;
                  line-height: 1.6; }
#tb-form .names label { display: block; }
#tb-form button { font-size: 13px; padding: 2px 10px; }
"""

# The banner shown when a POST finds different defaults in force than the page was built on
_STALE_BANNER = ("The live defaults changed after this page was shown, so nothing was "
                 "saved or traded. The page below is built on the defaults in force now; "
                 "use it again only if you still want to.")

# The banner shown in place of a proposal whose per-category k table is gone:
# {detail} is _TableGone.detail (the field, its digest and any refusal of the
# backtest's table file). The page under it proposes what the trading page
# proposes with no address fields: the saved live defaults as they are
_TABLE_GONE_BANNER = ("The per-category k table asked for ({detail}) is no longer saved, "
                      "nor the backtest's latest: another save or a new backtest replaced it. "
                      "The page below proposes the saved live defaults as they are instead "
                      "(the seed values when none are saved).")

# The same banner for K by days values that are gone (_DaysGone)
_DAYS_GONE_BANNER = (f"The {K_BY_DAYS_LABEL} values asked for ({{detail}}) are no longer saved, "
                     "nor the backtest's latest: another save or a new backtest replaced them. "
                     "The page below proposes the saved live defaults as they are instead "
                     "(the seed values when none are saved).")

# The banner shown in place of a proposal whose model file is not in the
# models folder's list: {detail} is _ModelGone.detail (the field and the first
# 8 digits of its fingerprint). The page under it proposes what the trading
# page proposes with no address fields: the saved live defaults as they are
_MODEL_GONE_BANNER = ("The model file asked for ({detail}) is not in the models folder's list "
                      "of trained model files any more, and it is not the saved one. The page "
                      "below proposes the saved live defaults as they are instead (the seed "
                      "values when none are saved).")

# The banner shown when Confirm and trade is pressed without ticking the
# acknowledgement the last run's attention banner asks for
_ACK_BANNER = ("Nothing was saved or traded: tick “I have read the last run's result and "
               "want to place real orders anyway” first, or use Dry run.")

# The acknowledgement a real-money run needs while the attention banner shows
_ACK_LABEL = "I have read the last run's result and want to place real orders anyway"

# The line under the attention banner saying what takes it away, so a banner
# that outlives several hourly runs is not a puzzle (_result_verdict's rule)
_ATTENTION_CLEARS_NOTE = ("Only a newer real-money run that sends an order or a sale and "
                          "ends cleanly takes this warning away. Runs since then that sent "
                          "nothing (most hourly runs find no pair) leave it in place.")

# How to start a server that can run trades: its own main() hands _App the
# process starter; an _App built without one refuses every run
_NOT_STARTED_TO_TRADE = ("This server was not started to run trades — start it with "
                         "./start_dashboard.sh")

# The reason shown beside Dry run when it does not apply for want of saved
# defaults (main.py refuses to run with none saved)
_SAVE_FIRST = "A dry run needs saved defaults — save these first"

# The dropdown bar's words: each dropdown's label, in the backtest page's
# filter bar's order and words (dashboard._filter_bar_html), then the two
# check-box menus' labels (dashboard._MENU_CAT_LABEL and _MENU_TAG_LABEL)
_BAR_CATEGORY_K_LABEL = "Per-category k"
_BAR_BAND_LABEL = "Spread band"
_BAR_SELECT_LABELS = (("tier_floors", "Tier floors"), ("k", "k"), ("size_cap", "Size cap"),
                      ("buy_min_days_to_close", "Skip if closing within"),
                      ("pair_choice", "Pair choice"),
                      ("rebalance", "Rebalance"), ("min_price_move", "Min. price movement"),
                      ("rebalance_min_days_to_maturity", "Rebalance until"),
                      ("rebalance_wait_days", "Wait after a trade"),
                      ("sell_at", "Sell"), ("sell_min_days", "Min. days to maturity"))
_BAR_MENU_LABELS = (("exclude_category", "Exclude categories"),
                    ("exclude_tag", "Exclude tags"))
# The button that sends a menu's ticks (a menu is sent only when asked, since a
# reader ticks several boxes at once)
_BAR_APPLY = "Apply"
# The grey line under each menu's Apply button: a tick counts only once Apply
# loads the page again, and a tick turns the buttons off until then (the
# arming script, _CONFIRM_JS, disables them for good on this page)
_BAR_APPLY_NOTE = ("Ticks count once you press Apply. Until then Dry run, Confirm and save "
                   "and Confirm and trade stay off.")
# The grey note beside the menus when the backtest page's names file cannot be
# used, after the reason ({why})
_NAMES_NOTE = ("The Exclude menus list only the names excluded here: {why}. Build the "
               "backtest dashboard (python3 -m kalshi_betting.backtest) to list every "
               "category and tag it shows.")
# What an Exclude menu with no names to list says in place of its boxes
_BAR_NO_NAMES = "No names to list."
# The Per-category k menu's three choices: per-category k off; on, with the
# saved table (with none saved, the backtest's latest); and on, with the
# backtest's latest table where it differs from the saved one. Each table is a
# list of k's, one per Kalshi category and mid-spread band, that the backtest
# measured; with one, each pair is sized, added to and trimmed at its own k
_CATEGORY_K_NO = "No"
_CATEGORY_K_YES = "Yes"
_CATEGORY_K_NEW = "Yes (new table)"
# The grey note beside the Per-category k menu when a choice is not offered
# ({choice}), and why ({why}): one of the three reasons below
_CATEGORY_K_NOT_OFFERED = "Per-category k: {choice} is not offered: {why}."
_CATEGORY_K_NO_TABLE = (f"no backtest table yet (a backtest writes {K_TABLE_FILENAME} beside "
                        "its page when it runs per-category k)")
_CATEGORY_K_FILE_REFUSED = "the backtest's table file cannot be used ({refusal})"
_CATEGORY_K_SAVE_REFUSED = "the live defaults could not be saved with it ({refusal})"
# The grey note beside the Per-category k menu while it is on: which menus it
# holds and why (each held one offers its one value), and that it excludes
# nothing
_CATEGORY_K_HELD_NOTE = (
    "Spread band, Tier floors, Skip if closing within, K by days, Min. price movement, Sell "
    "and Min. days to maturity are held while per-category k is on, at the values its table "
    "needs, and nothing is excluded. k is kept but not used: each pair gets its own k from "
    "the table. Size cap still caps each trade, and Wait after a trade still applies, each at "
    "the value picked before. Pair choice, Rebalance and Rebalance until stay free. "
    "Pick No to change the others.")
# The sentence that note ends with when Model based trading offers Yes: picking
# it turns per-category k off (the bar script sets Per-category k to No)
_CATEGORY_K_HELD_MODEL = "Yes under Model based trading turns per-category k off."
# What each Exclude menu says in place of its boxes while per-category k is on
_CATEGORY_K_NOTHING_EXCLUDED = "Nothing is excluded while per-category k is on."

# The K by days menu's three choices, as the Per-category k menu's: off; on,
# with the saved values (with none saved, the backtest's latest); and on, with
# the backtest's latest where they differ from the saved ones
_K_BY_DAYS_NO = "No"
_K_BY_DAYS_YES = "Yes"
_K_BY_DAYS_NEW = "Yes (new values)"
# The grey note beside the K by days menu when a choice is not offered
# ({choice}), and why ({why}): one of the five reasons below
_K_BY_DAYS_NOT_OFFERED = K_BY_DAYS_LABEL + ": {choice} is not offered: {why}."
_K_BY_DAYS_NO_VALUES = (f"no measured values yet (a full backtest writes {K_BY_DAYS_FILENAME} "
                        "beside its page when it can measure them)")
_K_BY_DAYS_FILE_REFUSED = "the backtest's file of them cannot be used ({refusal})"
_K_BY_DAYS_PAIR_CHOICE = ("it needs Pair choice at "
                          f"“{PAIR_CHOICE_LABELS[PAIR_CHOICE_EXPECTED]}”")
_K_BY_DAYS_OTHER_RULES = ("its values were measured under other settings ({rules}): put those "
                          "back, or run a full backtest for new values")
_K_BY_DAYS_SAVE_REFUSED = "the live defaults could not be saved with it ({refusal})"
# The grey note beside the K by days menu while it is on: which menus it holds
# and why (each held one offers its one value), and how to change one
_K_BY_DAYS_HELD_NOTE = (
    "Spread band, Tier floors, Skip if closing within, Pair choice and both Exclude menus are "
    f"held while {K_BY_DAYS_LABEL} is on, at the values it was measured with, and Per-category "
    "k and Model based trading stay off. k is kept but not used: each pair gets the k of the "
    "days between its deadlines. Every other menu stays free. To change a held one, pick No "
    "first; new values for it need a full backtest.")
# What each Exclude menu says while K by days holds it
_K_BY_DAYS_EXCLUDED_NOTE = f"Held while {K_BY_DAYS_LABEL} is on."

# The bar's two model mode dropdowns, first on the bar as on the backtest
# page's filter bar, in that bar's words: "Model based trading" (No or Yes: size, add to and trim
# each pair at a trained model's forecast of the chance it pays, in place of
# k) and "Model" (which trained model file to trade with)
_BAR_MODEL_ON_LABEL = "Model based trading"
_BAR_MODEL_LABEL = "Model"
# The two choices of Model based trading, each with the value its dropdown
# gives (the bar script reads it; the dropdown itself sends no field)
_MODEL_ON_CHOICES = (("off", "No"), ("on", "Yes"))
# A Model menu option's words: the kind's name (config.MODEL_NAMES) and the
# day the file was trained, in UTC ({when}: _MODEL_DAY, "Dec 18"); when two
# options would read alike, each adds its UTC time to the minute
# (_MODEL_DAY_TIME, "Dec 18 11:39 UTC"), and when two still would, to the
# second (_MODEL_DAY_SECOND, "Dec 18 11:39:05 UTC"); two that read alike even
# then each add their fingerprint's first 8 hex digits (_MODEL_OPTION_DIGEST)
_MODEL_OPTION = "{name} · trained {when}"
_MODEL_DAY = "{when:%b} {when.day}"
_MODEL_DAY_TIME = "{when:%b} {when.day} {when:%H:%M} UTC"
_MODEL_DAY_SECOND = "{when:%b} {when.day} {when:%H:%M:%S} UTC"
_MODEL_OPTION_DIGEST = "{words} · {prefix}"
# The mark after the saved live defaults' model
_MODEL_SAVED_MARK = " (saved)"
# What the Model menu holds when no model can be offered: one option, "none",
# whose value is off
_MODEL_NONE = "none"
# The grey note when the models folder's list names no model file: there is
# no list yet, it cannot be read, or it is empty
_MODEL_NO_FILES = ("Model based trading: Yes is not offered: the models folder's list names "
                   "no trained model file (none trained yet, or the list cannot be read; a "
                   "full backtest run trains them into the models folder, or run python3 -m "
                   "kalshi_betting.model_lab).")
# The grey note when a listed model file is not offered ({choice}: its words in
# the Model menu; {why}: the first check it fails, as plain text)
_MODEL_NOT_OFFERED = "Model: {choice} is not offered: {why}."
# The reason a file is not offered when the saved model has its fingerprint
# under another file name ({prefix}: the fingerprint's first 8 hex digits):
# the bar sends only the fingerprint, which then picks the saved model
_MODEL_SAME_AS_SAVED = ("the saved model has the same contents (fingerprint {prefix}) under "
                        "another file name, so picking this one would pick the saved one")
# The grey note beside the two switches while model mode is on: which menus it
# holds (each offers its one value) and why, and which stay as picked
_MODEL_HELD_NOTE = (
    "Per-category k, Spread band, Tier floors, Skip if closing within, K by days, Sell and "
    "Min. days to maturity are held while model-based trading is on, at the values it needs: the model's "
    "forecast of the chance a pair pays replaces k and those settings. k is kept but not "
    "used. Size cap, Pair choice, Rebalance, Min. price movement, Rebalance until, Wait after "
    "a trade and both Exclude menus stay as you pick them. Pick No to change the held ones.")

# The confirmation page's view of a per-category k table that a proposal turns
# on, or puts in place of the saved one (_k_table_html): its heading, the line
# before it ({digest} is the table's, {old} the saved table's), what the table
# is, the header over its band columns, its last row's name, and the marks
# under each k saying where that k comes from
_K_TABLE_HEADING = "Per-category k table"
_K_TABLE_ON = "These settings turn per-category k on with table {digest}."
_K_TABLE_REPLACES = ("These settings replace the saved per-category k table {old} with "
                     "table {digest}.")
_K_TABLE_ABOUT = ("Each time-series pair is sized, added to and trimmed at the k in its "
                  "Kalshi category's row and the column of its mid spread (the later "
                  "market's mid price minus the earlier one's, in dollars), in place of the "
                  "single k. Under each k: how many pairs the backtest measured there, and "
                  "where the k comes from.")
_K_TABLE_BANDS = "Mid spread ($)"
_K_TABLE_ALL = "All categories"
_K_SOURCE_MARKS = {"own": "own k", "band": "band k", "overall": "overall k"}
# The lines under the table: what each mark means ({needed}: the fewest pairs a
# category's cell needs to use its own k; {min_count}: the table's own figure),
# then the overall k, what the table was built from and its digest
_K_TABLE_LEGEND = ("own k: the k the backtest measured in that cell; a category's cell uses "
                   "it only when at least {needed} were measured there (the table's "
                   "min_count is {min_count}). band k: fewer were, so it uses its band's k "
                   "(the {all} row). overall k: none were measured in that band, so it uses "
                   "the overall k.")
_K_TABLE_FACTS = ("Overall k: {k}, measured on {count}. Built from: {built_from}. "
                  "Table {digest}.")
# The red line when a proposal turns per-category k off but keeps values the
# table held fixed ({held}: each as the bar above shows it, "label: value",
# in the bar's order)
_K_OFF_HELD = ("per-category k goes off, but these settings keep the values it held fixed "
               "({held}). They stay until you change them on the bar above")
# The red line when a proposal turns per-category k on with Rebalance yes over
# settings with a minimum price move ({label}: the bar's word for it; {before}
# and {after}: the table's words for the two values)
_K_ON_MOVE = ("{label} goes from {before} to {after} (per-category k holds it there), so "
              "with Rebalance yes, held pairs it was holding back can be trimmed at the "
              "next run")

# The confirmation page's view of the K by days values a proposal trades with
# (_days_html): its heading, the line before the table ({digest} is the
# values', {old} the saved ones'), what the values are, the column headings,
# the rows' names and where a k comes from, then the line under the table
_DAYS_HEADING = K_BY_DAYS_LABEL
_DAYS_ON = f"These settings turn {K_BY_DAYS_LABEL} on with values {{digest}}."
_DAYS_REPLACES = (f"These settings replace the saved {K_BY_DAYS_LABEL} values {{old}} with "
                  "values {digest}.")
_DAYS_KEPT = f"These settings keep the saved {K_BY_DAYS_LABEL} values {{digest}}."
_DAYS_ABOUT = ("Each time-series pair is sized, added to and trimmed at the k of the days "
               "between its two deadlines, in place of your set k. A lower k buys more; at 1 "
               "nothing is bought. A pair whose days cannot be read, or are over "
               f"{DEADLINE_GAP_GROUPS[-1][1]}, is not bought, added to or trimmed.")
_DAYS_COLUMNS = ("Days between deadlines", "k", "Settled pairs", "Events", "k comes from")
_DAYS_ALL = "All pairs together"
_DAYS_SET_K = f"Your set k (not used while {K_BY_DAYS_LABEL} is on)"
_DAYS_SOURCES = {"own": "these pairs", "all": "all pairs"}
_DAYS_FACTS = ("A group with fewer than {needed} settled pairs, or none that lost, uses the k of "
               "all pairs. Built from: {built_from}. Values {digest}.")

# The confirmation page's view of the model a proposal in model mode trades
# with (_model_section_html): its heading, one row per fact (label, then the
# words; {first} is the first tested month, {cal} the groups kept back to
# calibrate it), and what it says instead of the scores when the models
# folder's list no longer names the file
_MODEL_SECTION_HEADING = "Model to trade with"
_MODEL_FACT_KIND = "Kind"
_MODEL_FACT_FILE = "File"
_MODEL_FACT_TRAINED = "Trained at"
_MODEL_FACT_DATA = "Data through"
_MODEL_FACT_FINGERPRINT = "Fingerprint"
_MODEL_FACT_FINGERPRINT_TEXT = "{prefix}… (the first 8 of its 64 hex digits)"
_MODEL_FACT_MONTHS = "Tested months"
_MODEL_FACT_MONTHS_TEXT = "{count}, from {first}, each by a model that learned only from before it"
_MODEL_FACT_NO_MONTHS = "none"
_MODEL_FACT_ACCURACY = "Accuracy ratio"
_MODEL_FACT_ACCURACY_TEXT = "{value} (0 is a coin flip, 1 perfect)"
_MODEL_FACT_BRIER = "Brier score"
_MODEL_FACT_BRIER_TEXT = "{value} (0 is perfect)"
_MODEL_FACT_NO_SCORE = "not measured"
_MODEL_FACT_HOURS = "Test hours"
_MODEL_FACT_TRAINING = "Learned from"
_MODEL_FACT_TRAINING_TEXT = "{pairs} pairs on {events} events"
_MODEL_FACT_CALIBRATED = "Calibrated"
_MODEL_FACT_CALIBRATED_YES = "yes, on {cal} events kept back from its first fit"
_MODEL_FACT_CALIBRATED_NO = "no"
_MODEL_UNLISTED = ("The models folder's list of trained model files no longer names this "
                   "file, so the data it learned from and how its kind scored cannot be "
                   "shown.")
# The line under the facts of a listed model: whose scores they are
_MODEL_SCORES_ABOUT = ("Tested months, accuracy ratio, Brier score and test hours are its "
                       "kind's scores from the month-by-month test: each month was scored "
                       "by a model of this kind that learned only from the months before "
                       "it, not by this file.")
# When a model file was trained, as its Trained at row words it
_MODEL_FACT_TRAINED_TIME = "%Y-%m-%d %H:%M UTC"
# The red line, and each button's reason, when the proposal's model file may
# not be saved, traded or dry-run ({words}: the model as the settings table
# names it; {why}: the first check it fails, _model_refusal)
_MODEL_UNUSABLE = ("The model {words} cannot be used: {why}. Pick another model, or No under "
                   "Model based trading.")
_MODEL_UNUSABLE_BUTTON = "The model cannot be used: {why}"
# The red lines while the proposal is in model mode: what it switches off
# ({held}: each toggle it holds fixed, "label: value", by the bar's label and
# in the bar's order, the value in the settings table's words, so Per-category
# k reads "off" where its menu says No; {k}: the proposal's k), and that one
# trade can reach the whole size cap ({cap}: the cap in the settings table's
# words)
_MODEL_HOLDS_OFF = ("model-based trading switches these off, whatever was saved ({held}); "
                    "k ({k}) is kept but not used: each pair is priced at the model's "
                    "forecast of the chance it pays")
_MODEL_FULL_CAP = ("in model mode one trade can reach your full size cap ({cap}), since "
                   "a model's forecast has no ceiling the way a fixed k has (with a fixed "
                   "k, Kelly never asks for more than 1 − k of the account), and with "
                   "Rebalance yes, add-ons can top a held pair up to it")
# The red line when the saved defaults' model and the proposal's differ
# ({before} and {after}: each as the settings table names it)
_MODEL_CHANGES = "the model changes from {before} to {after}"
# The red line when a proposal turns model mode off but keeps values it held
# fixed ({held}: each as the bar above shows it, "label: value", in the bar's
# order)
_MODEL_OFF_HELD = ("model-based trading goes off, but these settings keep the values it held "
                   "fixed ({held}). They stay until you change them on the bar above")
# The banner when the model a page showed is not the one its fingerprint
# names when its button is pressed: the models folder's list was rewritten
# in between ({digest}: the fingerprint's first 8 digits; {shown} and {now}:
# the two file names)
_MODEL_SHOWN_CHANGED = ("The models folder's list changed after this page was shown: the "
                        "model fingerprint {digest} now names the file {now}, not {shown}, "
                        "so nothing was saved or traded. Check the model below, then press "
                        "a button again.")
# The same banner when the page said nothing of the model file it showed, or
# showed one for a proposal with model mode off
_MODEL_SHOWN_MISSING = ("This page did not say which model file it showed, so nothing was "
                        "saved or traded. Check the model below, then press a button again.")

# The notes that follow the buttons
_DRY_RUN_NOTE = ("Dry run runs the same search and sizing but sends no orders and leaves "
                 "the saved defaults alone. It adds “simulated” rows to trade_log.xlsx.")
_ARMING_NOTE = ("The buttons become clickable a moment after this page is shown, once you "
                "move the mouse or press a key.")

# The notes a run gets about what it was started with
_SAVED_NOTE = "Saved and verified: the file was read back and matches these settings."
# A trade of the saved defaults as they are names the file it ran (its origin:
# the file, its save time and its source note), so the run page records it
_NOTHING_SAVED_NOTE = "The saved live defaults ({origin}); nothing was saved."
_DRY_RUN_SAVED_NOTE = "Not saved: a dry run leaves the live defaults unchanged."

# The warning a run page gives when orders may have been sent before the run ended
_CHECK_POSITIONS = ("Orders may have been placed — check your positions in the Kalshi UI "
                    "and kalshi_arb.log before trading again.")

# What a run page says under "No trade completed"
_EACH_PAIR_BELOW = "Each pair's status and error are listed below."

# The statuses a run result's pairs can have, grouped as the run page lists them
_ATTENTION_STATUSES = ("rollback_failed", "manual_review")
_TRADE_GROUPS = (("Needs attention", _ATTENTION_STATUSES), ("Completed", ("executed",)),
                 ("Would have traded", ("simulated",)))

# Sale statuses that need a person: a pair left uneven, or an unknown outcome
_SALE_ATTENTION_STATUSES = ("unbalanced", "manual_review")

# A sale's status in plain words, as the trade log's Status column words it
_SALE_STATUS_WORDS = {"sold": "sold", "partly_sold": "partly sold", "not_sold": "not sold",
                      "unbalanced": "unbalanced", "manual_review": "check",
                      "simulated": "simulated"}

# What a run page says under its Sales table
_SALE_PROFIT_NOTE = ("Profit is what the sale returns at the bids it was priced at, after "
                     "fees, plus the payout of a partner that has already paid out, less "
                     "what the whole position cost (for a Kelly trim, less what the part "
                     "sold cost); it is shown only when everything the sale set out to "
                     "sell was sold (or, in a dry run, would have been). A Kelly trim sells "
                     "a held pair, or a lone leg whose partner has paid out, down to its "
                     "Kelly size: part of it, or all of it when Kelly keeps none.")

# Added after the title in a Kelly trim's Position cell
_KELLY_TRIM_MARK = " (Kelly trim)"

# The exit code argparse gives a command line it refuses: the run stopped
# before it logged anything, so it sent nothing
_USAGE_EXIT = 2

# The exit code Python gives an exception nothing caught
_ERROR_EXIT = 1

# Exit codes of a real-money run that stopped before sending any order: a bad
# command line, too little money, nothing to scan, or another run in progress.
# The attention warning skips them, since they say nothing about the account
_NO_ORDER_EXITS = frozenset({_USAGE_EXIT, EXIT_SKIPPED_LOW_BALANCE, EXIT_NO_TRADEABLE_SHARDS,
                             EXIT_RUN_IN_PROGRESS})

# The exit codes of a real-money run that finished trading with nothing left
# for a person to check: the newest such run with a pair or a sale that sent
# an order clears the attention warning (_result_verdict)
_CLEAN_EXITS = frozenset({EXIT_OK, EXIT_TIME_SERIES_SKIPPED})

# How the attention warning ends, after "The last real-money run (<which>)":
# for a run that needed a person, and for one that ended without a clean
# result ({why} says how it ended). After a V2 order-mapping disproof every new
# real-money run is a new process that would open another wrong-side position,
# so _ATTENTION_TAIL names every way one starts: the scheduler daemon, main.py
# by hand and this page's Confirm and trade. What to undo by hand is what the
# run's CRITICAL names: a market the account held before the run (a pair it
# added to, or an earlier trade) goes back to what it held, never to 0.
_ATTENTION_TAIL = (" ended needing manual attention ({why}). Read its result first. If it "
                   "reports a V2 order-mapping disproof, stop trading (a new real-money run "
                   "would open another wrong-side position, so stop the scheduler daemon if "
                   "it is running, do not run main.py --mode prod, and do not press Confirm "
                   "and trade), then undo by hand in the Kalshi UI what its CRITICAL names: "
                   "close out a market the account did not hold before the run, and put one "
                   "it did hold back to what it held.")
_UNCLEAN_TAIL = " ended without a clean result ({why}). " + _CHECK_POSITIONS

# The attention warning when the runs' records could not be read at all: it
# fails closed, so a real-money run still needs the box ticked
_OUTCOME_UNREADABLE = ("The outcome of the last real-money run could not be read (see "
                       f"{_LOG_NAME}). " + _CHECK_POSITIONS)


@dataclass(frozen=True)
class _Request:
    """
    One HTTP request, as the application sees it.

    Attributes:
        method (str): "GET" or "POST".
        target (str): The request target, e.g. "/confirm?k=0.8".
        host (str | None): The Host header; None when missing or given twice.
        origin (str | None): The Origin header; None when missing or given twice.
        content_type (str | None): The Content-Type header; None when missing
            or given twice.
        body (bytes): The request body; empty for a GET.
    """
    method: str
    target: str
    host: str | None
    origin: str | None = None
    content_type: str | None = None
    body: bytes = b""


@dataclass(frozen=True)
class _Response:
    """
    One HTTP response: a status, a body and, for a redirect, where to.

    Attributes:
        status (int): The HTTP status code.
        body (str): The HTML page (or, for /checkout, the JSON).
        location (str | None): The Location header of a redirect; None otherwise.
        content_type (str): The Content-Type header; an HTML page unless said otherwise.
    """
    status: int
    body: str
    location: str | None = None
    content_type: str = _HTML_TYPE


@dataclass(frozen=True)
class _Notice:
    """
    One reason or warning a page shows, in two forms.

    Attributes:
        text (str): Plain text, for a log line or a refusal page.
        html (str): The same for a page, escaped, perhaps with a link.
    """
    text: str
    html: str


@dataclass(frozen=True)
class _Slot:
    """
    One button of a page's form, in its fixed place.

    Attributes:
        label (str): The button's text.
        button_id (str): Its id (one of _ARMED_BUTTONS) when it applies.
        action (str): The action it posts when it applies.
        reason (str | None): Why it does not apply, as HTML; None when it
            applies (a real button), else it is shown as a disabled
            placeholder with no id, name or value, the reason beside it.
    """
    label: str
    button_id: str
    action: str
    reason: str | None


@dataclass(frozen=True)
class _Controls:
    """
    What a page's form carries: its signed fields and its buttons.

    Attributes:
        fingerprint (str): _fingerprint of the defaults the page was built on.
        nonce (str): The page's one-time nonce (32 hex digits).
        token (str): The token signing the page's purpose, fingerprint, nonce
            and proposal fields, and the model file the page shows.
        slots (tuple[_Slot, ...]): The buttons in page order; the last is
            Confirm and trade.
        attention (_Notice | None): The warning about the last real-money
            run, or None.
        model_file (str | None): The file name of the model the page shows
            (the proposal's pin), which the form carries as a signed field
            of its own (model_file) so a POST can tell whether its
            fingerprint still names that file; None with model mode off.
        model_refusal (str | None): Why the proposal's model may not be
            saved, traded or dry-run (_model_refusal), as plain text; None
            when it may, or with model mode off. With a reason, the three
            buttons are placeholders.
    """
    fingerprint: str
    nonce: str
    token: str
    slots: tuple
    attention: _Notice | None
    model_file: str | None = None
    model_refusal: str | None = None


@dataclass
class _Run:
    """
    One live trading run the server started, or found in config.LIVE_RUNS_DIR.

    Attributes:
        run_id (str): Its id (16 hex digits), the end of its folder's name.
        folder (Path): Its folder: run.json, output.log and, once it ends, result.json.
        process (subprocess.Popen | None): The process, for a run this server
            started; None for one read from disk (started before this server
            restarted, or by another server of this checkout).
        dry_run (bool): True when it sends no orders; a run whose folder does
            not say is taken as a real-money run.
        settings_text (str): Its settings in the "Live settings:" line's words.
        started_at (datetime | None): When it started, in UTC; None when not recorded.
        saved_note (str): What happened to the live defaults before it started.
        pid (int | None): Its process id; None when not recorded.
        start_error (str | None): Why it could not be started, when it could not.
    """
    run_id: str
    folder: Path
    process: subprocess.Popen | None
    dry_run: bool
    settings_text: str
    started_at: datetime | None
    saved_note: str
    pid: int | None = None
    start_error: str | None = None


@dataclass
class _NonceUse:
    """
    What a page's one-time nonce produced, once its action has been taken.

    Attributes:
        path (str | None): The page the action produced (/saved or /runs/<id>),
            where a second POST of the same page is sent; None when it
            produced none.
        outcome (str): What happened instead, for a second POST's refusal.
    """
    path: str | None
    outcome: str


@dataclass(frozen=True)
class _Result:
    """
    A run's result file (main.py --result-file), as read.

    Attributes:
        state (str): "ok", "missing" or "unreadable".
        record (dict): The file's fields, each type-checked; empty unless state is "ok":
            dry_run, exit_code, finished_at, message, error, submission_started,
            balance_before and balance_after (cash), portfolio_value_before (cash plus
            open positions), trades and sales (each with sent: whether it sent an
            order), cash_after_sales, warnings and warnings_dropped.
    """
    state: str
    record: dict


@dataclass(frozen=True)
class _Outcome:
    """
    How a run page sums a run up.

    Attributes:
        headline (str): The one-line verdict.
        css (str): Its style class ("banner", "warn", "ok" or "").
        detail (str): The paragraphs under it, as HTML.
    """
    headline: str
    css: str
    detail: str


@dataclass(frozen=True)
class _LastRun:
    """
    What one finished real-money run tells about the account, for the attention warning.

    Attributes:
        finished (datetime): When it ended, timezone-aware; the newest run decides.
        verdict (str): "clean" (it finished trading with nothing left to
            check), "attention" (a pair, a sale or a collateral transfer needs
            a person: the run exited 20) or "unclean" (it ended
            without a clean result, so orders may have been placed).
        why (str): How it ended, in words, e.g. "exit 20" or "it wrote no result".
        where (str): Which run, as plain text. A scheduled run has no run
            page: it is named by its start, as its row on the Scheduler tab
            names it, with that tab and the log its result is also in (or,
            read from the scheduler's state file alone, by its finish and
            the log).
        where_html (str): The same, escaped, linking to its page when it has one.
    """
    finished: datetime
    verdict: str
    why: str
    where: str
    where_html: str


@dataclass(frozen=True)
class _FilterNames:
    """
    The categories and tags the backtest page's names file lists, for the trading page's menus.

    Attributes:
        categories (tuple[str, ...]): Every category, in the file's order,
            each once in any letter case; () when the file cannot be used.
        tags (tuple[str, ...]): Every tag ("Category · Tag"), the same way.
        note (str | None): Why the file could not be used (or what of it
            was left out), as plain text for the grey note beside the menus;
            None when every name was read.
    """
    categories: tuple[str, ...]
    tags: tuple[str, ...]
    note: str | None


@dataclass(frozen=True)
class _TableFile:
    """
    What one of the backtest's two table files holds, for the trading page.

    The files are config.K_TABLE_FILE (k_table.json beside the backtest page,
    the per-category k table) and config.K_BY_DAYS_FILE (k_by_days.json, the
    K by days values), which the backtest writes with what its page shows;
    the trading page offers each on its own menu.

    Attributes:
        table (KTable | KByDays | None): The table the file holds; None when
            there is no file or it cannot be used.
        refusal (str | None): Why the file cannot be used (config's message,
            which names the file), as plain text; None when the table was
            read or there is no file at all.
    """
    table: KTable | KByDays | None
    refusal: str | None


class _TableGone(ValueError):
    """
    _proposal's refusal of a category_k digest that names no table it can find.

    Neither the saved live defaults nor the backtest's table file
    (config.K_TABLE_FILE) holds a table with that digest any more: another
    save, or a new backtest, replaced it after the page that sent it was
    built. _proposal raises it only once every other rule has passed, so a
    proposal that breaks another rule is refused for that rule. The request
    handlers tell it from the other refusals: a trading page asked for with
    such a digest (_App._get_confirm), or posted from a page built on live
    defaults that have since changed (_App._post_confirm), shows the saved
    live defaults as they are instead, saying why (_TABLE_GONE_BANNER).

    Attributes:
        field (str): The request field that named it.
        detail (str): The field and its value ("category_k <digest>"), then,
            when the table file could not be used, why, after "; ".
    """
    field = "category_k"

    def __init__(self, digest: str, refusal: str | None) -> None:
        """
        Word the refusal for a digest and, when there is one, the table file's refusal.

        Args:
            digest (str): The field's value, which no table has.
            refusal (str | None): Why the backtest's table file could not be
                used (_TableFile.refusal, already plain text); None when it
                was read or there is none.
        """
        self.detail = f"{self.field} {digest}" + ("" if refusal is None else f"; {refusal}")
        super().__init__(f"this table is no longer the backtest's latest; reload the page "
                         f"({self.detail})")


class _DaysGone(_TableGone):
    """
    _proposal's refusal of a k_by_days digest that names no K by days values it can find.

    As _TableGone, for the K by days values: neither the saved live defaults
    nor the backtest's file (config.K_BY_DAYS_FILE) holds values with that
    digest any more. The page that stands in says so (_DAYS_GONE_BANNER).
    """
    field = "k_by_days"


class _ModelGone(ValueError):
    """
    _proposal's refusal of a model fingerprint that names no model file it can find.

    The model field names a trained model file by its fingerprint (the 64
    hex digits of its SHA-256). This one is neither the saved live
    defaults' pin nor any entry of the models folder's list
    (config.read_model_manifest): another save replaced the saved pin, or
    the list was replaced or removed, after the page that sent it was
    built, or the link was made by hand. _proposal
    raises it only once every other rule has passed, so a proposal that
    breaks another rule is refused for that rule. The request handlers treat
    it as they treat _TableGone: a trading page asked for with such a
    fingerprint (_App._get_confirm), or posted from a page built on live
    defaults that have since changed (_App._post_confirm), shows the saved
    live defaults as they are instead, saying why (_MODEL_GONE_BANNER); a
    POST from a page that is not stale is refused.

    Attributes:
        detail (str): The field and the first 8 digits of its value
            ("model <8 hex digits>").
    """

    def __init__(self, digest: str) -> None:
        """
        Word the refusal for a fingerprint no model file in reach has.

        Args:
            digest (str): The model field's value: 64 lower-case hex digits.
        """
        self.detail = f"model {digest[:8]}"
        super().__init__(f"this model file is not in the models folder's list of trained "
                         f"model files any more; reload the page ({self.detail})")


def _response_headers(response: _Response) -> list[tuple[str, str]]:
    """
    List the headers a response is sent with (Content-Length aside).

    Every response carries the same five: its type, no caching, no type
    sniffing, the same-origin referrer policy (under which a browser still
    sends a POST's real Origin) and the Content-Security-Policy, which also
    says who may frame the page (only the live dashboard's tab page, so no
    X-Frame-Options is sent: a browser that read its DENY would refuse that
    tab page too). A redirect adds its Location.

    Args:
        response (_Response): The response.

    Returns:
        list[tuple[str, str]]: (name, value) pairs, in sending order.
    """
    headers = [
        ("Content-Type", response.content_type),
        ("Cache-Control", "no-store"),
        ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "same-origin"),
        ("Content-Security-Policy", _CSP),
    ]
    if response.location is not None:
        headers.append(("Location", response.location))
    return headers


def _log_safe(text: str) -> str:
    """
    Make text safe to write on one log line.

    Every character that is not printable (a newline, an escape character, a
    text-direction mark) is written as its escape instead, so a crafted
    request cannot add lines to the log or hide what it says.

    Args:
        text (str): The text.

    Returns:
        str: The text with each non-printable character as \\xNN, \\uNNNN or
            \\UNNNNNNNN.
    """
    out = []
    for ch in text:
        if ch.isprintable():
            out.append(ch)
        elif ord(ch) < 0x100:
            out.append(f"\\x{ord(ch):02x}")
        elif ord(ch) < 0x10000:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(f"\\U{ord(ch):08x}")
    return "".join(out)


def _params(text: str) -> dict[str, list[str]]:
    """
    Parse a query string or form body into its fields, strictly.

    Browsers percent-encode every byte of a query or form that is not plain
    ASCII, so any other character is refused, as are a field without "=",
    percent-encoded bytes that are not UTF-8 and more than _MAX_FIELDS
    fields. A field given with nothing after "=" is kept, as "".

    Args:
        text (str): The query string (after "?") or the form body.

    Returns:
        dict[str, list[str]]: Each field name with its values in order; {}
            for "".

    Raises:
        ValueError: If the text breaks one of the rules above (a
            UnicodeDecodeError is a ValueError).
    """
    if not text.isascii():
        raise ValueError("the request holds characters that are not percent-encoded")
    return parse_qs(text, keep_blank_values=True, strict_parsing=True,
                    max_num_fields=_MAX_FIELDS, errors="strict")


def _number(text: str, name: str) -> float:
    """
    Read a field as a plain, finite decimal number.

    Args:
        text (str): The field's value.
        name (str): The field's name, for the message.

    Returns:
        float: The number (a negative zero reads as 0.0).

    Raises:
        ValueError: If the value is not written as plain ASCII digits (with an
            optional leading minus, decimal point and exponent), is infinite,
            or is a non-zero number too small to hold (it would read as 0).
    """
    if not _NUMBER.fullmatch(text):
        raise ValueError(f"{name} must be a plain decimal number, got {text!r}")
    value = float(text)
    mantissa = re.split("[eE]", text)[0]
    if not math.isfinite(value) or (value == 0.0 and any(c in "123456789" for c in mantissa)):
        raise ValueError(f"{name} is out of range, got {text!r}")
    return value + 0.0


def _name(text: str, name: str) -> str:
    """
    Read a category or tag field as one name.

    A name with two spaces in a row is refused, for categories and tags
    alike: a browser shows a run of spaces as one, so on the trading page
    such a name would look exactly like the name spelled with single
    spaces while being a different name to the filter. That also refuses a
    tied tag written with a doubled space ("Sports ·  Basketball").

    Args:
        text (str): The field's value.
        name (str): The field's name, for the message.

    Returns:
        str: The name as given.

    Raises:
        ValueError: If the name is not one printable line (a zero-width or
            text-direction character, say), has spaces around it, or holds
            two spaces in a row.
    """
    # Cross-module: the one check, which the backtest page also asks (through
    # config.filter_name_refusal) of every name its Exclude menus offer, so its
    # filter bar never passes the Trading tab a name refused here
    return check_filter_name(text, name)


def _name_list(params: dict[str, list[str]], field_name: str) -> tuple[str, ...] | None:
    """
    Read every excluded category, or every excluded tag, a request names.

    The live filter compares names without regard to letter case, so a name
    that repeats an earlier one in another case adds nothing and is left out
    (the first spelling is kept). Kalshi spells a few tags two ways under one
    category ("Health · COVID" and "Health · Covid"), and a page that lists
    both may send both. The very same name twice is refused: no page sends
    that.

    Args:
        params (dict[str, list[str]]): The request's fields (_params).
        field_name (str): "exclude_category" or "exclude_tag".

    Returns:
        tuple[str, ...] | None: The names in the order given, each once in
            any letter case, or None when the request has no such field (no
            category or tag excluded).

    Raises:
        ValueError: If a name is not one printable name (_name), or the very
            same name is given twice.
    """
    if field_name not in params:
        return None
    names: list[str] = []
    # Every name as given, and each kept name without regard to case
    given: set[str] = set()
    seen: set[str] = set()
    for text in params[field_name]:
        name = _name(text, field_name)
        if name in given:
            raise ValueError(f"{field_name} {name!r} is given twice")
        given.add(name)
        if name.casefold() in seen:
            continue
        seen.add(name.casefold())
        names.append(name)
    return tuple(names)


def _whole_number(text: str, name: str) -> int:
    """
    Read a field as a plain whole number.

    Args:
        text (str): The field's value.
        name (str): The field's name, for the message.

    Returns:
        int: The number.

    Raises:
        ValueError: If the value is not one to six ASCII digits.
    """
    if not _WHOLE_NUMBER.fullmatch(text):
        raise ValueError(f"{name} must be a whole number of at most six digits, got {text!r}")
    return int(text)


def _kept(name: str, current: LiveSettings | None, source: str) -> object:
    """
    Return the value of a setting a request left out.

    Args:
        name (str): The LiveSettings field's name.
        current (LiveSettings | None): The saved values a left-out field keeps
            (_kept_base: the live defaults in force or, for a file an older
            version saved, its values in their new form), or None if neither
            can be read.
        source (str): The request's source note ("" when it has none).

    Returns:
        object: The saved value, or the seed's when none is saved or source is the seed's note.
    """
    if current is not None and source != LIVE_DEFAULTS_SEED_SOURCE:
        return getattr(current, name)
    return getattr(LIVE_DEFAULTS_SEED, name)


def _kept_base(current: LiveSettings | None,
               outdated: LiveDefaultsOutdated | None) -> LiveSettings | None:
    """
    Return the settings a confirmation request's left-out fields keep.

    The live defaults in force; with a file an older version saved, that
    file's values in their new form (LiveDefaultsOutdated.proposal), so a link
    that names only some fields keeps the rest as the file had them; None when
    neither can be read, so the left-out fields take the seed's. Its
    per-category k table, its K by days values and its model pin are also the
    saved ones a link's category_k and k_by_days digests and its model
    fingerprint are first looked for in
    (_table_named, _days_named, _model_named), so the saved values can always
    be proposed as they are.

    Args:
        current (LiveSettings | None): The live defaults in force, or None.
        outdated (LiveDefaultsOutdated | None): The refusal of a file an older
            version saved, or None.

    Returns:
        LiveSettings | None: What _proposal keeps a left-out field from.
    """
    if current is not None:
        return current
    return None if outdated is None else outdated.proposal


def _backtest_table() -> _TableFile:
    """
    Read the backtest's latest per-category k table: this server's one read of its file; never raises.

    The file (config.K_TABLE_FILE, k_table.json beside the backtest page) is
    read afresh on every call, through config's strict reader, so a page
    offers the table the backtest wrote last, and a proposal naming a table
    by its digest is checked against the file as it is when the proposal
    arrives, not as it was when its page was built.

    Returns:
        _TableFile: The table, or no table with the file's refusal (or with
            none when there is no file).
    """
    try:
        # Cross-module: config's one reader of the file (open without waiting,
        # regular files only, a bounded read, load_k_table_json's strict parse)
        table = read_k_table_file()
    except ValueError as exc:
        return _TableFile(None, _log_safe(str(exc)))
    return _TableFile(table, None)


def _table_named(text: str, current: LiveSettings | None,
                 table_file: _TableFile | None) -> KTable | None:
    """
    Turn a request's category_k field back into the per-category k table it names.

    "off" is no table (per-category k off). Any other value must be a table's
    digest (config.KTable.digest, config.K_TABLE_DIGEST_HEX_DIGITS lower-case
    hex digits): the saved table's, when the saved live defaults hold one
    with that digest; otherwise the backtest's latest table's, from its file
    as read for this request (or read now), when that one has it. A digest
    neither holds is refused, since the table it named has been replaced
    since the page that sent it was built.

    Args:
        text (str): The field's value.
        current (LiveSettings | None): The saved values (_kept_base), whose
            table is the saved one; None when none are saved.
        table_file (_TableFile | None): The backtest's latest table file as
            the request handler read it (_backtest_table), so the proposal
            and the page's Per-category k menu see the same file; None reads
            it now.

    Returns:
        KTable | None: The table, or None for "off".

    Raises:
        ValueError: If the value is neither "off" nor a table's digest.
        _TableGone: If no table the server can find has that digest.
    """
    if text == "off":
        return None
    if not _TABLE_DIGEST.fullmatch(text):
        raise ValueError(f"category_k must be off or a per-category k table's digest, "
                         f"got {text!r}")
    saved = None if current is None else current.category_k
    if saved is not None and saved.digest == text:
        return saved
    latest = table_file if table_file is not None else _backtest_table()
    if latest.table is not None and latest.table.digest == text:
        return latest.table
    raise _TableGone(text, latest.refusal)


def _backtest_days() -> _TableFile:
    """
    Read the backtest's latest K by days values: this server's one read of their file; never raises.

    The file (config.K_BY_DAYS_FILE, k_by_days.json beside the backtest page)
    is read afresh on every call, as _backtest_table reads the per-category k
    table's. A full backtest that could not measure the values removes it.

    Returns:
        _TableFile: The values, or none with the file's refusal (or with none
            when there is no file).
    """
    try:
        # Cross-module: config's one reader of the file, as strict as the
        # per-category k table's
        values = read_k_by_days_file()
    except ValueError as exc:
        return _TableFile(None, _log_safe(str(exc)))
    return _TableFile(values, None)


def _days_named(text: str, current: LiveSettings | None,
                days_file: _TableFile | None) -> KByDays | None:
    """
    Turn a request's k_by_days field back into the K by days values it names.

    As _table_named reads category_k: "off" is K by days off; any other value
    must be the digest (config.KByDays.digest) of the saved values or of the
    backtest's latest.

    Args:
        text (str): The field's value.
        current (LiveSettings | None): The saved values (_kept_base); None
            when none are saved.
        days_file (_TableFile | None): The backtest's latest values' file as
            the request handler read it (_backtest_days); None reads it now.

    Returns:
        KByDays | None: The values, or None for "off".

    Raises:
        ValueError: If the value is neither "off" nor a digest.
        _DaysGone: If no values the server can find have that digest.
    """
    if text == "off":
        return None
    if not _TABLE_DIGEST.fullmatch(text):
        raise ValueError(f"k_by_days must be off or the digest of {K_BY_DAYS_LABEL} values, "
                         f"got {text!r}")
    saved = None if current is None else current.k_by_days
    if saved is not None and saved.digest == text:
        return saved
    latest = days_file if days_file is not None else _backtest_days()
    if latest.table is not None and latest.table.digest == text:
        return latest.table
    raise _DaysGone(text, latest.refusal)


def _gone_words(exc: "_TableGone | _ModelGone") -> tuple[str, str]:
    """
    Name what a proposal asked for that is gone, and the banner that says so.

    Args:
        exc (_TableGone | _ModelGone): _proposal's refusal.

    Returns:
        tuple[str, str]: Its name for the log, and the banner's text, filled in.
    """
    if isinstance(exc, _DaysGone):
        what, banner = f"{K_BY_DAYS_LABEL} values", _DAYS_GONE_BANNER
    elif isinstance(exc, _TableGone):
        what, banner = "per-category k table", _TABLE_GONE_BANNER
    else:
        what, banner = "model file", _MODEL_GONE_BANNER
    return what, banner.format(detail=exc.detail)


def _model_list() -> tuple[ModelEntry, ...]:
    """
    Read the models folder's list of trained model files: the server's own read of it; never raises.

    The list is the manifest model training writes (config.MODELS_DIR /
    config.MODEL_MANIFEST_FILENAME), one entry per final model file: its
    kind, file name and fingerprint, when it was trained and how it scored.
    The server reads it afresh once per request and hands that one reading
    to the proposal, to the page's Model menu (_model_menus) and to its own
    list check before a save or a run (_model_refusal), so they see one
    list; config.check_model_pin, which runs after that check (for the
    menu, once for each file it would offer), reads the list once more for
    itself each time. Training
    may add entries at any time, so a reading is never kept between
    requests.

    Returns:
        tuple[ModelEntry, ...]: The entries, the most recently trained first;
            () when there is no list or it cannot be read.
    """
    # Cross-module: config's one reader of the list (standard library only,
    # never raises: a missing or unreadable file is no entries, a damaged
    # entry is skipped). Called through the module, so it reads the models
    # folder config points at when it is called
    return config.read_model_manifest()


def _model_named(text: str, current: LiveSettings | None,
                 models: tuple[ModelEntry, ...] | None) -> ModelPin | None:
    """
    Turn a request's model field back into the model pin it names.

    "off" is no model (model mode off). Any other value must be a model
    file's fingerprint (config.ModelPin.digest: exactly 64 lower-case hex
    digits): the saved pin, when the saved live defaults hold one with that
    fingerprint (even if the models folder's list no longer names it, so the
    saved values can always be shown); otherwise the pin of the list's entry
    with that fingerprint, built from the entry's kind, file and
    fingerprint. Two entries with that fingerprint but a different kind or
    file are refused, since the field cannot say which one it means. A
    fingerprint neither has is refused with _ModelGone.

    Args:
        text (str): The field's value.
        current (LiveSettings | None): The saved values (_kept_base), whose
            pin is the saved one; None when none are saved.
        models (tuple[ModelEntry, ...] | None): The models folder's list as
            the request handler read it (_model_list), so the proposal and
            the check before a save or a run see one list; None reads it now.

    Returns:
        ModelPin | None: The pin, or None for "off".

    Raises:
        ValueError: If the value is neither "off" nor 64 lower-case hex
            digits, or if two entries of the list share the fingerprint.
        _ModelGone: If neither the saved pin nor any entry of the list has
            that fingerprint.
    """
    if text == "off":
        return None
    if not _HEX64.fullmatch(text):
        raise ValueError("model must be off or a model file's fingerprint (64 lower-case hex "
                         f"digits), got {text!r}")
    saved = None if current is None else current.model
    if saved is not None and saved.digest == text:
        return saved
    listed = models if models is not None else _model_list()
    # Each distinct file the list gives this fingerprint
    named = sorted({(entry.kind, entry.file) for entry in listed if entry.digest == text})
    if len(named) > 1:
        raise ValueError(f"model {text[:8]} names {len(named)} different files in the models "
                         f"folder's list ({', '.join(file for _, file in named)}), so it cannot "
                         "say which one to use")
    if not named:
        raise _ModelGone(text)
    [(kind, file)] = named
    return ModelPin(kind=kind, file=file, digest=text)


def _saved_model_refusal(current: LiveSettings | None) -> str | None:
    """
    Say why the saved live defaults' model file may not be used, or None.

    The Scheduler tab and its Start scheduler press check the saved model as
    a save or a run checks it (_model_refusal), from one reading of the
    models folder's list (_model_list): every scheduled run loads that file
    and stops before any request when it cannot.

    Args:
        current (LiveSettings | None): The live defaults in force, or None.

    Returns:
        str | None: The first check the file fails, in plain words; None
            when it passes, or when no defaults or no model are saved.
    """
    if current is None or current.model is None:
        return None
    return _model_refusal(current.model, _model_list())


def _model_refusal(pin: ModelPin, models: tuple[ModelEntry, ...]) -> str | None:
    """
    Say why a pinned model file may not be saved, traded or dry-run; None when it may.

    Two checks, in order. First, the pin must be exactly an entry of the
    models folder's list as this request read it, by kind, file and
    fingerprint: this server's own rule, which holds whatever
    config.check_model_pin checks. Then the file must pass
    config.check_model_pin: a regular file in the models folder, not a link,
    whose SHA-256 is the pin's fingerprint, listed in the list by its kind,
    file and fingerprint, and trained under the library versions installed
    now (a model saved under other versions may not load, or may forecast
    differently).

    Args:
        pin (ModelPin): The proposal's pin.
        models (tuple[ModelEntry, ...]): The models folder's list as the
            request handler read it (_model_list).

    Returns:
        str | None: The first failure, one plain sentence; None when both pass.
    """
    if not any((entry.kind, entry.file, entry.digest) == (pin.kind, pin.file, pin.digest)
               for entry in models):
        return (f"the model file {pin.file} is not listed in the models folder's list of "
                "trained model files")
    # Cross-module: config's one check of a pinned model file (standard
    # library only; it reads the file's bytes, the list and the installed
    # library versions). Called through the module, so it reads the models
    # folder config points at when it is called
    return config.check_model_pin(pin)


def _proposal(params: dict[str, list[str]], current: LiveSettings | None, *,
              table_file: _TableFile | None = None,
              days_file: _TableFile | None = None,
              models: tuple[ModelEntry, ...] | None = None) -> tuple[LiveSettings, str]:
    """
    Turn a confirmation request's fields into the proposed live defaults.

    Required: tier_floors ("on"/"off"), spread_min, spread_max, k and
    size_cap (a fraction, e.g. 0.2). Optional: rebalance ("on"/"off"),
    min_price_move ("off" or dollars, e.g. 0.1 for 10c),
    rebalance_min_days_to_maturity (0, 1 or 7 days; 0 is "maturity", always
    rebalance), rebalance_wait_days ("Wait after a trade": 1, 2, 3 or 7
    days; it has no off), sell_at ("off" or a share in (0, 1]),
    sell_min_days ("off" or whole days), buy_min_days_to_close ("Skip if
    closing within": "off" or 0 for off, else 3, 7 or 14 days) and
    pair_choice ("widest" or "expected"). One left
    out keeps the saved value (for a file an older version saved, its value
    in the new form; a saved file that leaves buy_min_days_to_close or
    rebalance_wait_days out reads it as 7 days), or
    takes the seed's when none is saved or when the link carries the seed's
    note, so a link with the seed's note that leaves some out still proposes
    exactly the seed, whatever is saved. The one exception: a link that names rebalance=off and
    leaves rebalance_min_days_to_maturity out clears it, so a link that turns
    rebalancing off without naming the limit (what the filter bar of a
    backtest page without the "Rebalance until" choices passes the Trading
    tab while its Rebalance is no and the Trading tab's proposal is not yet
    known, or a link made by hand) is not refused over a saved limit.
    LiveSettings refuses a minimum price movement or a days-to-maturity limit
    with rebalancing off, as it refuses a minimum of days with no sell level;
    the wait after a trade has no off, so rebalance=off leaves it as it is.
    A link that names one of _RETIRED_FIELDS (built before rebalance and
    min_price_move replaced the first three, before exclude_category replaced
    category, before exclude_tag replaced tag, or before the same-title cap,
    same_title_size_cap, was removed) is refused, with a message saying how
    to get a new one. A link naming the same-title cap beside an older
    retired field was built before that older change, so its message is the
    older change's.

    exclude_category and exclude_tag may each repeat, one name per field, at
    most config.DEFAULTS_SERVER_MAX_FILTER_NAMES of each as sent; a missing
    one means none excluded, whatever is saved. The same name twice is
    refused; a second spelling in another letter case is left out. A tag
    tied to a category ("Sports · Basketball") needs both halves, and a
    category may not be written as a tied tag; LiveSettings checks both.

    source is the note the saved file keeps: empty when left out, else one of
    the two shapes config.LIVE_DEFAULTS_SOURCE_PATTERN allows (ASCII digits
    only); the seed's note may label only the seed values.

    category_k (per-category k) is "off" or the digest of a per-category k
    table (_table_named): the saved table when the saved defaults hold one
    with that digest, otherwise the backtest's latest table, from its file
    (table_file), when that one has it; a digest neither holds is refused
    (_TableGone), naming the field, but only once every other rule has
    passed (checked with per-category k off), so a proposal that breaks
    another one is refused for that rule. A table turns per-category k on, and
    LiveSettings then refuses any value but the fixed one of each toggle a
    table holds fixed (config.CATEGORY_K_FIXED_TOGGLES), naming each. Left
    out, the proposal keeps the saved choice, or the seed's (off) when none
    is saved or the link carries the seed's note. With a table kept that
    way, a link that moves any toggle the table holds fixed is refused with
    a message of its own (pick No on the Trading tab first), before
    LiveSettings' own check, so a link made without the option (a backtest
    page's, or one made by hand) never turns it off, nor is turned into
    something it did not say; naming a model is one such move.

    model (model mode: trading at a trained model's forecast of the chance a
    pair pays, in place of k) is "off" or a model file's fingerprint
    (_model_named): the saved pin when the saved defaults hold one with that
    fingerprint, otherwise the pin of the models folder's list entry
    (models) with it; a fingerprint neither has is refused (_ModelGone),
    naming the field, but only once every other rule has passed (checked
    with model mode off). Were both a table and a model gone, the table's
    refusal (_TableGone) would be the one raised, but no link reaches that:
    one naming both is refused first. A model turns model mode on,
    and LiveSettings then refuses any value but the fixed one of each
    toggle model mode holds fixed (config.MODEL_FIXED_TOGGLES), naming each.
    Left out, the proposal keeps the saved choice, or the seed's (off) when
    none is saved or the link carries the seed's note. With a model kept
    that way, a link that moves any toggle model mode holds fixed (naming a
    per-category k table among them) is refused with a message of its own
    (pick No under Model based trading on the Trading tab first), before
    LiveSettings' own check, as for a kept table.

    k_by_days (K by days: a k for each group of days between a pair's two
    deadlines) is "off" or the digest of its values (_days_named): the saved
    ones, otherwise the backtest's latest, from their file (days_file); a
    digest neither holds is refused (_DaysGone), again only once every other
    rule has passed. LiveSettings refuses values without the pair choice
    "expected", or under other settings than they were measured with. Left
    out, the proposal keeps the saved choice, or the seed's (off) when none
    is saved or the link carries the seed's note; a link that would then
    break what the kept values need is refused with a message of its own, as
    for a kept table.

    A link that names two of a
    table, K by days values and a model is refused, since only one of them
    can give a pair its k. Whether
    the model's file may be used is not checked here: _App._post_confirm
    checks it before any save or run (_model_refusal).

    Args:
        params (dict[str, list[str]]): The request's fields (_params).
        current (LiveSettings | None): The saved values a left-out field
            keeps (_kept_base: the live defaults in force or, for a file an
            older version saved, its values in their new form), or None when
            none are saved.
        table_file (_TableFile | None): Keyword-only. The backtest's latest
            per-category k table file, as the request handler read it for
            this request (_backtest_table); None (default) reads it when a
            digest needs it.
        days_file (_TableFile | None): Keyword-only. The backtest's latest K
            by days values' file, likewise (_backtest_days).
        models (tuple[ModelEntry, ...] | None): Keyword-only. The models
            folder's list of trained model files, as the request handler
            read it for this request (_model_list); None (default) reads it
            when a fingerprint needs it.

    Returns:
        tuple[LiveSettings, str]: The proposed defaults and the source note.

    Raises:
        ValueError: Naming the first rule the request breaks: a retired,
            unknown, blank or missing field; a field given more than once (a category
            or tag only past the cap); a malformed value (two spaces in a row
            included); the same category or tag twice; a source of another
            shape; a link without category_k that moves a toggle the saved
            table holds fixed (naming a model included); a link without
            model that moves a toggle the saved model holds fixed; a link
            without k_by_days that breaks what the saved values need; a link
            naming two of a table, K by days values and a model; a model
            fingerprint that two
            entries of the list share; anything LiveSettings refuses; or the
            seed's note on other values.
        _TableGone: If category_k is a digest no table the server can find
            has (a ValueError, raised only when no other rule refuses the
            proposal).
        _DaysGone: If k_by_days is a digest no values the server can find
            have (a _TableGone, raised only when nothing else is refused).
        _ModelGone: If model is a fingerprint no model file the server can
            find has (a ValueError, raised only when no other rule refuses
            the proposal, a gone table's included).
    """
    retired = [field_name for field_name in _RETIRED_FIELDS if field_name in params]
    # The same-title cap was the last of these changes, and a page built before
    # an older one could send it too: a link that also names an older retired
    # field was built before that older change, and is told about it
    older = [field_name for field_name in retired if field_name != "same_title_size_cap"]
    if retired and not older:
        raise ValueError("this link names same_title_size_cap, which is no longer used (the "
                         "bot trades time-series pairs only): open the trading page "
                         "again from the dashboard's Trading tab (./start_dashboard.sh), or "
                         "from this server's home page")
    if older and set(older) <= {"category", "tag"}:
        # Categories or tags to trade, where a link now names the ones to exclude;
        # a link naming both is told about both
        plural = {"category": "categories", "tag": "tags"}
        kinds = " and ".join(plural[name] for name in older)
        filters = (f"the {older[0]} filter is now a list of {kinds}" if len(older) == 1
                   else f"the category and tag filters are now lists of {kinds}")
        raise ValueError(f"this link names {' and '.join(older)}, which "
                         f"{' and '.join('exclude_' + name for name in older)} replaced "
                         f"({filters} NOT to trade): open the trading page again from the "
                         "dashboard's Trading tab (./start_dashboard.sh), or from this "
                         "server's home page")
    if older:
        raise ValueError(f"this link was built before Rebalance (it names {older[0]}): "
                         "open the trading page again from the dashboard's Trading tab "
                         "(./start_dashboard.sh), or from this server's home page")
    unknown = sorted(set(params) - set(_FIELDS))
    if unknown:
        raise ValueError(f"unknown field {unknown[0]!r}")
    for field_name, values in params.items():
        if field_name in _REPEATABLE:
            if len(values) > DEFAULTS_SERVER_MAX_FILTER_NAMES:
                raise ValueError(f"{field_name} is given {len(values)} times, more than "
                                 f"{DEFAULTS_SERVER_MAX_FILTER_NAMES}")
        elif len(values) != 1:
            raise ValueError(f"{field_name} is given {len(values)} times")
        if "" in values:
            raise ValueError(f"{field_name} is blank")
    # The fields given once; the categories and tags are read by _name_list
    value = {field_name: values[0] for field_name, values in params.items()
             if field_name not in _REPEATABLE}
    missing = [field_name for field_name in _REQUIRED if field_name not in value]
    if missing:
        raise ValueError(f"{missing[0]} is missing")
    if value["tier_floors"] not in ("on", "off"):
        raise ValueError(f"tier_floors must be on or off, got {value['tier_floors']!r}")
    source = value.get("source", "")
    if "rebalance" in value:
        if value["rebalance"] not in ("on", "off"):
            raise ValueError(f"rebalance must be on or off, got {value['rebalance']!r}")
        rebalance = value["rebalance"] == "on"
    else:
        rebalance = _kept("rebalance", current, source)
    # "off" means no minimum price movement; a number is dollars (0.1 for 10c)
    if "min_price_move" in value:
        min_price_move = (None if value["min_price_move"] == "off"
                          else _number(value["min_price_move"], "min_price_move"))
    else:
        min_price_move = _kept("min_price_move", current, source)
    # 0 means "maturity" (always rebalance); LiveSettings stores it as None and
    # refuses anything but 1 or 7
    if "rebalance_min_days_to_maturity" in value:
        rebalance_until = _whole_number(value["rebalance_min_days_to_maturity"],
                                        "rebalance_min_days_to_maturity")
    elif "rebalance" in value and not rebalance:
        # A link that says rebalance=off without naming the limit (from the
        # filter bar of a backtest page without the "Rebalance until" choices,
        # or made by hand): the limit goes with the switch rather than refuse
        # the link
        rebalance_until = None
    else:
        rebalance_until = _kept("rebalance_min_days_to_maturity", current, source)
    # "Wait after a trade": whole days, one of config.REBALANCE_WAIT_DAYS_CHOICES
    # (LiveSettings refuses any other). It has no off, so a link that leaves it
    # out keeps the saved value, rebalancing on or off
    if "rebalance_wait_days" in value:
        rebalance_wait_days = _whole_number(value["rebalance_wait_days"],
                                            "rebalance_wait_days")
    else:
        rebalance_wait_days = _kept("rebalance_wait_days", current, source)
    # "off" means never selling, or no minimum of days
    if "sell_at" in value:
        sell_at = None if value["sell_at"] == "off" else _number(value["sell_at"], "sell_at")
    else:
        sell_at = _kept("sell_at", current, source)
    if "sell_min_days" in value:
        sell_min_days = (None if value["sell_min_days"] == "off"
                         else _whole_number(value["sell_min_days"], "sell_min_days"))
    else:
        sell_min_days = _kept("sell_min_days", current, source)
    # "Skip if closing within": "off" or 0 means off (LiveSettings stores 0 as
    # None and refuses anything but config.BUY_MIN_DAYS_TO_CLOSE_CHOICES). The
    # bar's dropdown always names it; a link that leaves it out (one made by
    # hand, or by a backtest page) keeps the saved value
    if "buy_min_days_to_close" in value:
        buy_min_days_to_close = (
            None if value["buy_min_days_to_close"] == "off"
            else _whole_number(value["buy_min_days_to_close"], "buy_min_days_to_close"))
    else:
        buy_min_days_to_close = _kept("buy_min_days_to_close", current, source)
    # "Pair choice": one of config.PAIR_CHOICES (LiveSettings refuses any
    # other). It has no off, so a link that leaves it out keeps the saved one
    pair_choice = (value["pair_choice"] if "pair_choice" in value
                   else _kept("pair_choice", current, source))
    exclude_categories = _name_list(params, "exclude_category")
    exclude_tags = _name_list(params, "exclude_tag")
    # re.ASCII: the pattern's digits are 0-9 only, never a digit of another
    # script (which could show a date out of order on the page)
    if source and not re.fullmatch(LIVE_DEFAULTS_SOURCE_PATTERN, source, re.ASCII):
        raise ValueError("source must be the backtest dashboard's note or the seed's, "
                         f"got {source!r}")
    # The note's own rules (one printable line, not too long), as config's save
    # applies them
    if live_defaults_source(source) != source:
        raise ValueError(f"source must have no spaces around it, got {source!r}")
    # Every toggle but the three that give a pair its k, as LiveSettings takes them
    toggles = {
        "tier_floors": value["tier_floors"] == "on",
        "spread_band": (_number(value["spread_min"], "spread_min"),
                        _number(value["spread_max"], "spread_max")),
        "interval_discount": _number(value["k"], "k"),
        "size_cap": _number(value["size_cap"], "size_cap"),
        "exclude_categories": exclude_categories,
        "exclude_tags": exclude_tags,
        "rebalance": rebalance,
        "min_price_move": min_price_move,
        "rebalance_min_days_to_maturity": rebalance_until,
        "rebalance_wait_days": rebalance_wait_days,
        "sell_at": sell_at,
        "sell_min_days": sell_min_days,
        "buy_min_days_to_close": buy_min_days_to_close,
        "pair_choice": pair_choice,
    }
    # Model mode: "off", or a model file's fingerprint, turned back into the
    # saved pin or the pin of the list's entry with it. A fingerprint neither
    # has is held back until every other rule has passed
    model_gone = None
    if "model" in value:
        try:
            model = _model_named(value["model"], current, models)
        except _ModelGone as exc:
            # The other rules are checked with model mode off, so a proposal
            # that breaks one is refused for it, not for the model
            model, model_gone = None, exc
    else:
        # Left out: the saved choice (or the seed's off) is kept
        model = _kept("model", current, source)
        if model is not None:
            # A link that does not name the option may not move what the kept
            # model holds fixed: checked on the values LiveSettings reads every
            # other rule into first (a 0 for "Skip if closing within" is off),
            # before its own refusal, whose words assume the option was asked
            # for. Per-category k is one of those toggles: a link naming a
            # table's digest moves it, whether or not the table can be found
            # (any other spelling but "off" is refused below, by the field's
            # own check, naming the field)
            held = LiveSettings(**toggles)
            moved = [f"{name} {getattr(held, name)!r}"
                     for name, fixed in MODEL_FIXED_TOGGLES.items()
                     if name != "category_k" and getattr(held, name) != fixed]
            moved += [f"{name} {value[name]}" for name in ("category_k", "k_by_days")
                      if _TABLE_DIGEST.fullmatch(value.get(name, "off"))]
            if moved:
                raise ValueError("model-based trading is on: pick No under Model based trading "
                                 "on the Trading tab first, or reopen this page from the "
                                 f"Trading tab (this link sets {', '.join(moved)})")
    # A digest no table has, held back until every other rule has passed
    gone = None
    if "category_k" in value:
        try:
            # "off", or a table's digest: the saved table, or the backtest's latest
            category_k = _table_named(value["category_k"], current, table_file)
        except _TableGone as exc:
            # The other rules are checked with per-category k off, so a
            # proposal that breaks one is refused for it, not for the table
            category_k, gone = None, exc
    else:
        # Left out: the saved choice (or the seed's off) is kept
        category_k = _kept("category_k", current, source)
        if category_k is not None:
            # A link that does not name the option may not move what the kept
            # table holds fixed: checked on the values LiveSettings reads every
            # other rule into first (a 0 for "Skip if closing within" is off),
            # before its own refusal, whose words assume the option was asked for
            held = LiveSettings(**toggles)
            moved = [f"{name} {getattr(held, name)!r}"
                     for name, fixed in CATEGORY_K_FIXED_TOGGLES.items()
                     if getattr(held, name) != fixed]
            # Model mode needs per-category k off, so a link naming a model
            # (found or not) moves the kept table too
            if value.get("model", "off") != "off":
                moved.append(f"model {value['model'][:8]}")
            # And so does one naming K by days values
            if value.get("k_by_days", "off") != "off":
                moved.append(f"k_by_days {value['k_by_days']}")
            if moved:
                raise ValueError("per-category k is on: pick No on the Trading tab first, or "
                                 "reopen this page from the Trading tab (this link sets "
                                 f"{', '.join(moved)})")
    # A digest no K by days values have, held back in the same way
    days_gone = None
    if "k_by_days" in value:
        try:
            # "off", or the values' digest: the saved ones, or the backtest's latest
            k_by_days = _days_named(value["k_by_days"], current, days_file)
        except _DaysGone as exc:
            # The other rules are checked with K by days off, so a proposal
            # that breaks one is refused for it, not for the values
            k_by_days, days_gone = None, exc
    else:
        # Left out: the saved choice (or the seed's off) is kept
        k_by_days = _kept("k_by_days", current, source)
        if k_by_days is not None:
            # A link that does not name the option may not break what the kept
            # values need: the settings they were measured with, the pair
            # choice "expected", and no other source of a pair's k
            held = LiveSettings(**toggles)
            # Cross-module: each rule the settings do not share, in config's words
            moved = k_by_days.rules.broken_by(held)
            if held.pair_choice != PAIR_CHOICE_EXPECTED:
                moved.append(f"pair_choice {held.pair_choice}")
            moved += [f"{name} {value[name][:16]}" for name in ("category_k", "model")
                      if value.get(name, "off") != "off"]
            if moved:
                raise ValueError(f"{K_BY_DAYS_LABEL} is on: pick No under {K_BY_DAYS_LABEL} on "
                                 "the Trading tab first, or reopen this page from the Trading "
                                 "tab (this link does not keep what it needs: "
                                 f"{'; '.join(moved)})")
    # A link naming two of a table, K by days values and a model asks for two
    # ways of pricing a pair at once, which LiveSettings refuses too; refused
    # here first, in words that name the fields and say what to do (and before
    # one that cannot be found is reported)
    asked = [(words, f"{name} {value[name][:16]}" if name != "model"
              else f"model {value['model'][:8]}")
             for name, words in (("category_k", "per-category k"), ("k_by_days", K_BY_DAYS_LABEL),
                                 ("model", "model-based trading"))
             if value.get(name, "off") != "off"]
    if len(asked) > 1:
        raise ValueError(f"{' and '.join(words for words, _ in asked)} cannot "
                         f"{'both' if len(asked) == 2 else 'all'} be on: pick No "
                         f"under {'one' if len(asked) == 2 else 'two'} of them on the Trading "
                         f"tab (this link sets {' and '.join(field for _, field in asked)})")
    # LiveSettings checks every value (the band, k, the cap on its grid, the
    # names and a tied tag's two halves, a minimum without its switch, the
    # values a per-category k table or a model holds fixed, the settings K by
    # days was measured with) and names the field it refuses
    settings = LiveSettings(**toggles, category_k=category_k, model=model,
                            k_by_days=k_by_days)
    # The seed's note names the seed values, so it may label nothing else
    if source == LIVE_DEFAULTS_SEED_SOURCE and settings != LIVE_DEFAULTS_SEED:
        raise ValueError("the seed values' note may label only the seed values "
                         "(config.LIVE_DEFAULTS_SEED)")
    # A table or a model that cannot be found, once nothing else refuses the
    # proposal. A link cannot leave both gone (naming both is refused above,
    # and a kept one refuses the other's move); were both gone, the table's
    # refusal would be the one raised
    if gone is not None:
        raise gone
    if days_gone is not None:
        raise days_gone
    if model_gone is not None:
        raise model_gone
    return settings, source


def _settings_query(values: LiveSettings, *, source: str = "") -> str:
    """
    Build a trading page's query that proposes exactly these settings.

    The fields come in _FIELDS order. Per-category k (category_k) is written
    first, as off or its table's digest (config.KTable.digest), which
    _proposal turns back into the saved table or the backtest's latest one;
    model mode (model) right after it, as off or the pinned model file's
    fingerprint (config.ModelPin.digest), which _proposal turns back into
    the saved pin or the pin of the models folder's list entry with it.
    Numbers are written as their repr (the exact float, which _proposal reads
    back as the same number), switches as on or off, an unset minimum price
    movement, sell level, minimum of days or "Skip if closing within" days as
    off, an unset days-to-maturity limit ("maturity") as 0, the wait after a
    trade as its days, the pair choice as its own word, K by days as off or
    its values' digest (config.KByDays.digest), and each excluded
    category and each excluded tag as a field of its own, in the values'
    order. Every field is named, so the page proposes these settings whatever
    is saved, as long as the table, the K by days values and the model file
    it names are still ones _proposal can find.

    Args:
        values (LiveSettings): The settings to propose.
        source (str): The source note to carry; "" (default) carries none.

    Returns:
        str: The query string, without the "?".
    """
    # Each field's value as the dropdown bar's choices spell it too
    pairs = [(name, _query_value(name, value)) for name, value in (
        ("category_k", values.category_k),
        ("model", values.model),
        ("tier_floors", values.tier_floors),
        ("spread_min", values.spread_band[0]),
        ("spread_max", values.spread_band[1]),
        ("k", values.interval_discount),
        ("size_cap", values.size_cap),
        ("rebalance", values.rebalance),
        ("min_price_move", values.min_price_move),
        ("rebalance_min_days_to_maturity", values.rebalance_min_days_to_maturity),
        ("rebalance_wait_days", values.rebalance_wait_days),
        ("sell_at", values.sell_at),
        ("sell_min_days", values.sell_min_days),
        ("buy_min_days_to_close", values.buy_min_days_to_close),
        ("pair_choice", values.pair_choice),
        ("k_by_days", values.k_by_days),
    )]
    pairs += [("exclude_category", name) for name in values.exclude_categories or ()]
    pairs += [("exclude_tag", name) for name in values.exclude_tags or ()]
    if source:
        pairs.append(("source", source))
    return urlencode(pairs)


def _seed_query() -> str:
    """
    Build the trading page's query that proposes LIVE_DEFAULTS_SEED.

    The seed's settings as _settings_query spells them (it excludes no
    category or tag), with LIVE_DEFAULTS_SEED_SOURCE as the
    source note.

    Returns:
        str: The query string, without the "?".
    """
    return _settings_query(LIVE_DEFAULTS_SEED, source=LIVE_DEFAULTS_SEED_SOURCE)


def _home_query(current: LiveSettings | None,
                outdated: LiveDefaultsOutdated | None) -> str:
    """
    Build the query the trading page proposes when its address names no field.

    The page then proposes the defaults in force exactly as they are: every
    field named (_settings_query), since _proposal reads a missing excluded
    category or tag as "none excluded", never as "keep the saved ones". Its
    form then carries every field as hidden inputs, exactly as a link naming
    them would, so each button acts on these settings. For a file an older
    version saved, its values in their new form (with "Save the live
    trading defaults again?" over them); with none saved, or an outdated
    file with no reading in the new form, the seed values with the seed's
    note. Saved values that a link's rules refuse, or read as other
    settings, get no page with buttons: _App._get_confirm checks that this
    query reads back as exactly them.

    The saved defaults' own source note is not carried: LiveSettings keeps it
    only inside its origin text, so the page proposes them with no note.
    That changes nothing a button does with them unchanged (Confirm and save
    then writes nothing), and a save of a change made in the dropdown bar is
    one nobody's note describes.

    Args:
        current (LiveSettings | None): The live defaults in force, or None.
        outdated (LiveDefaultsOutdated | None): The refusal of a file an
            older version saved, when that is at the path (current is then
            None); None otherwise.

    Returns:
        str: The query string, without the "?".
    """
    if current is not None:
        return _settings_query(current)
    if outdated is not None and outdated.proposal is not None:
        return _settings_query(outdated.proposal)
    return _seed_query()


def _current_defaults() -> LiveSettings | None:
    """
    Read the live defaults in force: the server's one read of the saved file.

    Returns:
        LiveSettings | None: The saved defaults, or None when none are saved.

    Raises:
        LiveDefaultsOutdated: If the file was saved by an older version (it
            holds a setting this version replaced or no longer has, such as
            the same-title cap); it carries what the file reads as now, which
            the pages offer for one save.
        LiveDefaultsError: If a file exists but is refused for any other reason.
    """
    # config's strict read, the one a live run makes through live_defaults(),
    # but returning None rather than raising when no file is saved
    return read_saved_live_defaults()


def _fingerprint(current: LiveSettings | None,
                 outdated: LiveDefaultsOutdated | None = None) -> str:
    """
    Fingerprint the live defaults in force, so a page built on them can tell they changed.

    The origin names the second the file was saved and its source note, so
    a later save changes the fingerprint even when it writes the same
    values, unless it also has the same note and falls in the same second
    (and then the page still describes the defaults in force). A file an
    older version saved counts as nothing in force, but gets a fingerprint
    of its own (its message, and its proposal's origin and toggles), so a
    page built while it was there is not taken for one built with no file,
    or on another such file.

    Args:
        current (LiveSettings | None): The saved defaults, or None when none
            are saved (or the saved file is outdated).
        outdated (LiveDefaultsOutdated | None): The refusal of a file an
            older version saved, when that is what is at the path; None
            (default) otherwise.

    Returns:
        str: The SHA-256 hex digest of "none", of the outdated file's
            refusal, or of the origin and the seventeen toggles as JSON, each
            toggle as the saved file writes it (config.live_toggle_values: a
            per-category k table, K by days values, or a model pin, as its
            JSON object), so a
            change to one of those alone changes the fingerprint.
    """
    if outdated is not None:
        proposal = outdated.proposal
        # Each toggle in the form the saved file holds it, which JSON can write
        text = "outdated\n" + str(outdated) + "\n" + (
            "none" if proposal is None else json.dumps(
                {"origin": proposal.origin, **live_toggle_values(proposal)}, sort_keys=True))
    elif current is None:
        text = "none"
    else:
        # Each toggle in the form the saved file holds it, which JSON can write
        text = json.dumps({"origin": current.origin, **live_toggle_values(current)},
                          sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _signed_text(purpose: str, fingerprint: str, nonce: str,
                 params: dict[str, list[str]], model_file: str | None = None) -> str:
    """
    Build the text a page's token signs.

    The page's purpose (_CONFIRM_PURPOSE, the trading page's form, or
    _SCHEDULER_PURPOSE, the scheduler page's), the fingerprint of the
    defaults in force, the page's nonce, each on its own line, then every
    proposal field as the request gave it, sorted by field name and
    URL-encoded; a field given more than once (a category or tag) keeps its
    values in the order given. The raw strings are signed, never values
    re-rendered from LiveSettings, so the POST must repeat exactly what the
    page showed. When the page shows a model (model mode on), a last line
    holds its file name, URL-encoded as model_file=<name>: the model field
    names the model by its fingerprint alone, so the file the page showed
    is signed beside it.

    Args:
        purpose (str): The page's purpose (_CONFIRM_PURPOSE or _SCHEDULER_PURPOSE).
        fingerprint (str): _fingerprint of the defaults the page was built on.
        nonce (str): The page's one-time nonce.
        params (dict[str, list[str]]): The request's fields; any other than
            _FIELDS is not signed.
        model_file (str | None): The file name of the model the page shows;
            None (default) when it shows none, which adds no line.

    Returns:
        str: The text to sign.
    """
    pairs = [(name, value) for name in sorted(_FIELDS) for value in params.get(name, ())]
    lines = [purpose, fingerprint, nonce, urlencode(pairs)]
    if model_file is not None:
        lines.append(urlencode([("model_file", model_file)]))
    return "\n".join(lines)


def _page(title: str, body: str, *, scripts: tuple[str, ...] = (), refresh: int | None = None,
          message: dict | None = None) -> str:
    """
    Wrap a page's body in the HTML document every page shares.

    Args:
        title (str): The page title and heading (escaped here).
        body (str): The body's HTML, every dynamic string in it already escaped.
        scripts (tuple[str, ...]): The scripts to add at the end, in order,
            each one of the three _CSP allows by its hash (_CONFIRM_JS,
            _BAR_JS, _NOTIFY_JS); () (default) adds none.
        refresh (int | None): Reload the page after this many seconds (a run
            still going); None (default) never.
        message (dict | None): What the notifier (_NOTIFY_JS) tells the live
            dashboard's tab page this page shows, kept as JSON in the body's
            data-dashboard-message attribute (escaped here); None (default)
            gives the body no such attribute.

    Returns:
        str: The whole HTML document.
    """
    escaped = html.escape(title)
    head = (f"<meta http-equiv=\"refresh\" content=\"{int(refresh)}\">\n"
            if refresh is not None else "")
    body_tag = ("<body>\n" if message is None else
                f"<body data-dashboard-message=\"{html.escape(json.dumps(message))}\">\n")
    return ("<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            + head
            + f"<title>{escaped}</title>\n<style>{_STYLE}</style>\n</head>\n"
            + body_tag
            + f"<h1>{escaped}</h1>\n{body}\n"
            + "".join(f"<script>{script}</script>\n" for script in scripts)
            + "</body>\n</html>\n")


def _where_html(*, saving: bool, trading: bool = False) -> str:
    """
    Say, as HTML, which file holds the live defaults, which runs read it, and where a run starts.

    Args:
        saving (bool): Whether the page offers a save; it then says the save
            writes the file.
        trading (bool): Whether the page can start a run; it then names the
            checkout the run's code, trade log and log come from and the
            machine's live-run lock.

    Returns:
        str: One or two paragraphs naming config.LIVE_DEFAULTS_FILE and
            config.PROJECT_ROOT (and config.LIVE_RUN_LOCK_FILE), read at call time.
    """
    path = html.escape(str(config.LIVE_DEFAULTS_FILE.absolute()))
    root = html.escape(str(config.PROJECT_ROOT.absolute()))
    if saving:
        text = (f"<p>This writes <code>{path}</code>; every live run of the code in "
                f"<code>{root}</code> reads it (the scheduler's too, when it runs "
                "from this checkout).</p>")
    else:
        text = (f"<p>Every live run of the code in <code>{root}</code> reads its defaults "
                f"from <code>{path}</code> (the scheduler's too, when it runs from "
                "this checkout).</p>")
    if trading:
        lock = html.escape(str(config.LIVE_RUN_LOCK_FILE.absolute()))
        text += (f"\n<p>A run started here is <code>python -m kalshi_betting.main --mode "
                 f"prod</code> from <code>{root}</code>: that checkout's code, its trade log "
                 f"and <code>kalshi_arb.log</code>. A real-money run holds the machine's "
                 f"live-run lock, <code>{lock}</code>, while it runs.</p>")
    return text


def _notes_html(*, confirming: bool) -> str:
    """
    List, as HTML, what a save does and does not change.

    Args:
        confirming (bool): Whether the page has buttons; only then does it say
            that nothing happens until one is clicked.

    Returns:
        str: A list of notes.
    """
    path = html.escape(config.LIVE_DEFAULTS_FILE.name)
    notes = (
        *(("Nothing is saved or traded until you click one of the buttons below; closing "
           "this tab cancels.",) if confirming else ()),
        "A live run already under way keeps the settings it started with; the next "
        "run reads the defaults saved by then.",
        "main.py's toggle flags still override any of these for one run.",
        f"{path} is the only source of live defaults: deleting it stops every live run "
        "until defaults are saved again.",
        "The backtest dashboard's figures for a category or tag are that slice's share "
        "of a run over every category, not a run over that category alone.",
    )
    return ("<ul class=\"note\">" + "".join(f"<li>{note}</li>" for note in notes) + "</ul>")


def _slot_html(slot: _Slot) -> str:
    """
    Render one button in its place: the real button, or a disabled placeholder and its reason.

    A real button is a submit button rendered disabled (the arming script,
    _CONFIRM_JS, arms it), with its id and its action as the name "action".
    A placeholder has the same label but no id, name or value, is never
    armed, and is followed by the reason it does not apply.

    Args:
        slot (_Slot): The button.

    Returns:
        str: The button's HTML.
    """
    label = html.escape(slot.label)
    if slot.reason is None:
        return (f"<button type=\"submit\" name=\"action\" value=\"{html.escape(slot.action)}\" "
                f"id=\"{html.escape(slot.button_id)}\" disabled>{label}</button>")
    return (f"<button type=\"button\" disabled>{label}</button> "
            f"<span class=\"note\">{slot.reason}</span>")


def _form_html(target: str, params: dict[str, list[str]], controls: _Controls,
               money_line: str) -> str:
    """
    Build the trading page's form that posts: the hidden fields, then the buttons in their fixed order.

    The hidden fields are the proposal's, then the fingerprint, nonce and
    token, then, while the page shows a model, its file name (model_file).
    The buttons before the last come first; after a visible gap, the red line
    saying the last button places real orders, the acknowledgement box when
    the attention banner shows and that button applies, and the last button.
    So Tab, or a habitual click, never lands on the real-money button because
    another button went missing. The dropdown bar above it is a form of its
    own (_bar_html), which only asks for the page again.

    Args:
        target (str): Where the form posts ("/confirm").
        params (dict[str, list[str]]): The proposal fields to carry, as the
            request gave them (for the page opened with no fields, as
            _home_query names them).
        controls (_Controls): The signed fields and the buttons.
        money_line (str): The red line above the real-money button (plain text).

    Returns:
        str: The form's HTML.
    """
    hidden = [
        f"<input type=\"hidden\" name=\"{html.escape(name)}\" value=\"{html.escape(value)}\">"
        for name in _FIELDS for value in params.get(name, ())
    ]
    hidden += [f"<input type=\"hidden\" name=\"fingerprint\" value=\"{controls.fingerprint}\">",
               f"<input type=\"hidden\" name=\"nonce\" value=\"{controls.nonce}\">",
               f"<input type=\"hidden\" name=\"token\" value=\"{controls.token}\">"]
    if controls.model_file is not None:
        # The model file the page shows, signed beside the fingerprint the
        # model field names it by
        hidden.append(f"<input type=\"hidden\" name=\"model_file\" "
                      f"value=\"{html.escape(controls.model_file)}\">")
    *first, last = controls.slots
    parts = [f"<form method=\"post\" action=\"{target}\">", "".join(hidden),
             "<p>" + " ".join(_slot_html(slot) for slot in first) + "</p>",
             "<div class=\"gap\">",
             f"<p class=\"money\">{html.escape(money_line)}</p>"]
    if controls.attention is not None and last.reason is None:
        parts.append("<p><label><input type=\"checkbox\" name=\"ack_attention\" value=\"1\"> "
                     f"{html.escape(_ACK_LABEL)}</label></p>")
    parts += [f"<p>{_slot_html(last)}</p>", "</div>", "</form>"]
    return "\n".join(parts)


def _buttons_notes_html() -> str:
    """
    Say, as HTML, what Dry run does and when the buttons can be clicked.

    Returns:
        str: Two short notes.
    """
    return (f"<p class=\"note\">{html.escape(_DRY_RUN_NOTE)}</p>\n"
            f"<p class=\"note\">{html.escape(_ARMING_NOTE)}</p>")


def _settings_table(settings: LiveSettings) -> str:
    """
    Show one set of live settings as a Setting | Value table.

    Args:
        settings (LiveSettings): The settings.

    Returns:
        str: The table, one row per toggle in the "Live settings:" line's words.
    """
    # Each toggle's value in the "Live settings:" line's words (compared with
    # nothing, so only the new column is read)
    rows = live_settings_changes(None, settings)
    table = ["<table><tr><th>Setting</th><th>Value</th></tr>"]
    for label, _, value, _ in rows:
        table.append(f"<tr data-setting=\"{html.escape(label)}\"><td>{html.escape(label)}</td>"
                     f"<td>{html.escape(value)}</td></tr>")
    table.append("</table>")
    return "".join(table)


def _outdated_when(outdated: LiveDefaultsOutdated) -> str:
    """
    Say which changes an outdated saved file was saved before.

    The changes came in this order: Rebalance, the category filter becoming a
    list of categories to exclude, the tag filter becoming a list of tags to
    exclude, then the same-title cap's removal. A file saved before one of
    them also holds the old keys of every later one (every file an older
    version saved holds the same-title cap, which every older version
    required). A later change that leaves what the file trades as it was is
    not named: an old category or tag key that was null (any category, any
    tag) reads as nothing excluded, and the same-title cap limited only
    same-title pairs, which this version never trades. So only the earliest
    change is named; a later filter change is named too when its old key
    listed names to trade (its values in their new form then trade every
    category or every tag), and every change the file predates is named when
    it cannot be read in its new form (_outdated_changes).

    Args:
        outdated (LiveDefaultsOutdated): Why the saved file is refused; its
            retired names the old settings it holds.

    Returns:
        str: "before Rebalance", "before the category filter became a list of
            categories to exclude", "before the tag filter became a list of
            tags to exclude", "before the same-title cap was removed", or
            several joined by "and"; "by an older version" when the refusal
            names no retired setting.
    """
    rebalance, categories, tags, same_title_cap = _outdated_changes(outdated)
    changes = []
    if rebalance:
        changes.append("before Rebalance")
    if categories:
        changes.append("before the category filter became a list of categories to exclude")
    if tags:
        changes.append("before the tag filter became a list of tags to exclude")
    if same_title_cap:
        changes.append("before the same-title cap was removed")
    return " and ".join(changes) if changes else "by an older version"


# The retired settings Rebalance replaced (add_to_held_pairs, trim_to_kelly and
# trim_min_rise), as config's list of retirements names them: its first entry,
# which config keeps first
_REBALANCE_RETIREMENTS = _RETIREMENTS[0][0]


def _outdated_changes(outdated: LiveDefaultsOutdated) -> tuple[bool, bool, bool, bool]:
    """
    Say which of the four retirements an outdated saved file's notice names.

    The earliest change the file was saved before is always named. A later
    filter change is named when the file's old list named names to trade; a
    later change of any kind is named when the file has no reading in its new
    form (see _outdated_when).

    Args:
        outdated (LiveDefaultsOutdated): Why the saved file is refused.

    Returns:
        tuple[bool, bool, bool, bool]: Whether to name Rebalance, the change
            of the category filter, the change of the tag filter and the
            removal of the same-title cap.
    """
    retired = getattr(outdated, "retired", ()) or ()
    rebalance = any(name in _REBALANCE_RETIREMENTS for name in retired)
    unreadable = outdated.proposal is None
    categories = "categories" in retired and (
        _old_categories(outdated) is not None or unreadable or not rebalance)
    tags = "tags" in retired and (
        _old_tags(outdated) is not None or unreadable
        or not (rebalance or "categories" in retired))
    same_title_cap = "same_title_size_cap" in retired and (
        unreadable or not (rebalance or "categories" in retired or "tags" in retired))
    return rebalance, categories, tags, same_title_cap


def _old_categories(outdated: LiveDefaultsOutdated) -> tuple[str, ...] | None:
    """
    Name the categories an outdated saved file traded only, when it listed some.

    Args:
        outdated (LiveDefaultsOutdated): Why the saved file is refused.

    Returns:
        tuple[str, ...] | None: Its old categories list (its values in their
            new form then trade every category), or None.
    """
    return getattr(outdated, "old_categories", None)


def _old_tags(outdated: LiveDefaultsOutdated) -> tuple[str, ...] | None:
    """
    Name the tags an outdated saved file limited trading to, when it listed some.

    Args:
        outdated (LiveDefaultsOutdated): Why the saved file is refused.

    Returns:
        tuple[str, ...] | None: Its old tags list (its values in their new
            form then trade every tag), or None.
    """
    return getattr(outdated, "old_tags", None)


def _widening_html(outdated: LiveDefaultsOutdated) -> str:
    """
    Warn, as HTML, that an outdated file's values in their new form trade every category or tag.

    An older version saved the categories, and the tags, to TRADE; this one
    saves the ones to exclude, and a list to trade has no exact reading as
    one to exclude, so the values offered exclude none. Every page that
    offers them shows this, so one Confirm and save never widens live
    trading unseen.

    Args:
        outdated (LiveDefaultsOutdated): Why the saved file is refused.

    Returns:
        str: One red paragraph naming the old categories and how to keep the
            old filter, and one naming the old tags; "" when the file listed
            neither.
    """
    parts = []
    old = _old_categories(outdated)
    if old is not None:
        names = ", ".join(html.escape(name) for name in old)
        parts.append(
            "<p class=\"banner\">The saved defaults traded only these categories: "
            f"{names}. This version saves the categories to EXCLUDE instead, and the "
            "values offered here exclude none, so saving them as they are trades every "
            "category. To keep the old filter, add <code>&amp;exclude_category=&lt;name&gt;"
            "</code> to the address for each category to leave out, or tick those "
            "categories in the Exclude categories menu of the dashboard's Trading tab "
            "before saving (that menu lists every category the backtest dashboard shows "
            "once this version has built the backtest dashboard).</p>")
    old = _old_tags(outdated)
    if old is not None:
        names = ", ".join(html.escape(name) for name in old)
        parts.append(
            "<p class=\"banner\">The saved defaults limited trading to these tags: "
            f"{names} (a \"Category · Tag\" limited that category alone). This version saves the tags to EXCLUDE instead, and the values "
            "offered here exclude none, so saving them as they are trades every tag. To "
            "keep the old filter, add <code>&amp;exclude_tag=&lt;name&gt;</code> to the "
            "address for each tag to leave out (\"Category · Tag\" for a tag of one "
            "category), or tick those tags in the Exclude tags menu of the dashboard's "
            "Trading tab before saving (that menu lists every tag the backtest dashboard "
            "shows once this version has built the backtest dashboard).</p>")
    return "".join(parts)


def _widening_log_text(outdated: LiveDefaultsOutdated) -> str:
    """
    Say, for the start-up WARNING, what an outdated file's values in their new form widen.

    Args:
        outdated (LiveDefaultsOutdated): Why the saved file is refused.

    Returns:
        str: One sentence per old list the file named (its categories, its
            tags), each starting ". "; "" when it named neither.
    """
    text = ""
    old = _old_categories(outdated)
    if old is not None:
        text += (". They traded only " + ", ".join(old) + ": saved as offered they trade "
                 "every category, so add an exclude_category= field for each category to "
                 "leave out")
    old = _old_tags(outdated)
    if old is not None:
        text += (". They limited trading to the tags " + ", ".join(old) + " (a \"Category · "
                 "Tag\" limited that category alone): saved as offered they trade every "
                 "tag, so add an exclude_tag= field for each tag to leave out")
    return text


def _outdated_reading(outdated: LiveDefaultsOutdated) -> str:
    """
    Say how an outdated saved file's settings read now, in the dashboard's words.

    Names only what the retired settings became: the Rebalance choice and
    its minimum for a file saved before Rebalance, "no category excluded"
    when the category change is named, "no tag excluded" when the tag change
    is named and "no same-title cap" when the same-title cap's removal is
    named (_outdated_changes).

    Args:
        outdated (LiveDefaultsOutdated): Why the saved file is refused; its
            proposal (the file's settings in their new form) must not be None.

    Returns:
        str: e.g. "Rebalance yes and Min. price movement 10c" ("any" with no
            minimum), "Rebalance no", "no category excluded", "no tag
            excluded", "no same-title cap" or several joined by "and".
    """
    proposal = outdated.proposal
    rebalance, categories, tags, same_title_cap = _outdated_changes(outdated)
    parts = []
    # A refusal that names no retired setting is read as the Rebalance choice
    if rebalance or not (categories or tags or same_title_cap):
        if not proposal.rebalance:
            parts.append("Rebalance no")
        else:
            move = ("any" if proposal.min_price_move is None
                    else f"{round(proposal.min_price_move * 100)}c")
            parts.append(f"Rebalance yes and Min. price movement {move}")
    if categories:
        parts.append("no category excluded")
    if tags:
        parts.append("no tag excluded")
    if same_title_cap:
        parts.append("no same-title cap")
    return " and ".join(parts)


def _outdated_notice_html(outdated: LiveDefaultsOutdated) -> str:
    """
    Say, as HTML, that the saved file was saved by an older version, with a link to save it again.

    The pages that cannot use such a file (/ and /saved) show it. With a
    proposal, the link opens the trading page holding the file's values
    in their new form (every field named, no source note), where one Confirm
    and save replaces the file; when the file listed categories to trade, a
    second red paragraph says those values trade every category
    (_widening_html). With none (the file's other settings are refused too),
    it links to the seed values and names the dashboard's Trading tab.

    Args:
        outdated (LiveDefaultsOutdated): Why the saved file is refused, with
            what it reads as now.

    Returns:
        str: One red notice paragraph, or two.
    """
    when = html.escape(_outdated_when(outdated))
    if outdated.proposal is None:
        seed = html.escape("/confirm?" + _seed_query())
        return (f"<p class=\"banner\">The saved live defaults were saved {when}, and every "
                f"live run refuses them: {html.escape(str(outdated))}. Save new ones from "
                f"<a href=\"{seed}\">the seed values</a>, or in the dashboard's Trading tab "
                "(<code>./start_dashboard.sh</code>); a save replaces the file.</p>")
    link = html.escape("/confirm?" + _settings_query(outdated.proposal))
    reading = html.escape(_outdated_reading(outdated))
    return (f"<p class=\"banner\">The saved live defaults were saved {when}, so every "
            f"live run refuses them until they are saved again. <a href=\"{link}\">Review their "
            f"values, read as {reading}</a>: one Confirm and save there replaces the file.</p>"
            + _widening_html(outdated))


def _outdated_confirm_html(outdated: LiveDefaultsOutdated, proposed: LiveSettings) -> str:
    """
    Say, as HTML, above the trading page's table, that the saved file was saved by an older version.

    When the page proposes exactly the file's values in their new form, it
    says so; otherwise it says the save replaces the file with the settings
    below, and links to the file's own values when they can be read. When
    the file listed categories to trade, a second red paragraph says its
    values in their new form trade every category (_widening_html).

    Args:
        outdated (LiveDefaultsOutdated): Why the saved file is refused, with
            what it reads as now.
        proposed (LiveSettings): The settings the page proposes.

    Returns:
        str: One red notice paragraph, or two.
    """
    proposal = outdated.proposal
    when = html.escape(_outdated_when(outdated))
    if proposal is not None and proposed == proposal:
        reading = html.escape(_outdated_reading(outdated))
        return (f"<p class=\"banner\">The saved live defaults were saved {when}. "
                f"Below: their values, read as {reading}. Confirm and save to replace the "
                "file.</p>" + _widening_html(outdated))
    if proposal is not None:
        link = html.escape("/confirm?" + _settings_query(proposal))
        reading = html.escape(_outdated_reading(outdated))
        return (f"<p class=\"banner\">The saved live defaults were saved {when}, so "
                "every live run refuses them. Confirm and save replaces the file with the "
                f"settings below; <a href=\"{link}\">their own values</a> read as {reading}."
                "</p>" + _widening_html(outdated))
    return (f"<p class=\"banner\">The saved live defaults were saved {when}, and every "
            f"live run refuses them: {html.escape(str(outdated))}. Confirm and save replaces "
            "the file with the settings below.</p>")


def _strict_constant(text: str) -> object:
    """
    Refuse NaN, Infinity and -Infinity in the names file, which strict JSON does not have.

    Args:
        text (str): The constant json met.

    Raises:
        ValueError: Always.
    """
    raise ValueError(f"it holds {text}, which is not JSON")


def _strict_object(pairs: list[tuple[str, object]]) -> dict:
    """
    Build one JSON object of the names file, refusing a key given twice.

    Args:
        pairs (list[tuple[str, object]]): The object's keys and values, in order.

    Returns:
        dict: The object.

    Raises:
        ValueError: When a key is given twice (strict JSON readers disagree on
            which one wins).
    """
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("it gives a key twice")
    return record


def _file_names(record: dict, key: str, field: str, link_field: str) -> tuple[str, ...]:
    """
    Read one list of the backtest page's names file, holding each name to a link's rules.

    Each name must pass the check a link's name passes (check_filter_name) and
    the rules LiveSettings applies to an excluded name (filter_name_refusal: no
    "any" or "none", a category never written as a tied tag, a tied tag with
    both halves), so ticking any listed name asks for a proposal the server
    takes. A name repeating an earlier one in another letter case is left
    out, as the live filter reads the two as one.

    Args:
        record (dict): The file's JSON object.
        key (str): "categories" or "tags".
        field (str): The LiveSettings field the names would be excluded in
            ("exclude_categories" or "exclude_tags").
        link_field (str): The query field a tick sends ("exclude_category" or
            "exclude_tag").

    Returns:
        tuple[str, ...]: The names in the file's order, each once in any letter case.

    Raises:
        ValueError: When the list is missing or not a list of strings, or a
            name breaks a rule.
    """
    names = record.get(key)
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise ValueError(f"its {key} are not a list of names")
    kept: list[str] = []
    seen: set[str] = set()
    for name in names:
        # Cross-module: the one check a link's names get, then LiveSettings' own rules
        check_filter_name(name, link_field)
        refusal = filter_name_refusal(field, name)
        if refusal is not None:
            raise ValueError(refusal)
        if name.casefold() not in seen:
            seen.add(name.casefold())
            kept.append(name)
    return tuple(kept)


def _filter_names() -> _FilterNames:
    """
    Read the backtest page's names file, for the trading page's Exclude menus; never raises.

    The file (config.BACKTEST_FILTER_NAMES_FILENAME in config.PROJECT_ROOT,
    read at call time) lists every category and every tied tag the backtest
    page's filter bar offers. Only a plain file is read (a link to one is
    followed): a FIFO, a terminal or another device could keep a read
    waiting, and this server answers one request at a time. At most
    BACKTEST_FILTER_NAMES_MAX_BYTES are read, as strict JSON (no NaN or
    Infinity, no key twice); its "format" must be
    BACKTEST_FILTER_NAMES_FORMAT, and every name must be one a link may
    exclude (_file_names). Each list keeps at most
    DEFAULTS_SERVER_MAX_FILTER_NAMES names, the most a link may exclude, and
    the note says when more were left out. It is small, so it is read again
    for every trading page shown.

    Returns:
        _FilterNames: The names, or, when the file is missing, not a plain
            file, longer than the limit, unreadable or damaged in any way, no
            names and a note saying why.
    """
    path = config.PROJECT_ROOT / BACKTEST_FILTER_NAMES_FILENAME
    try:
        if path.exists() and not path.is_file():
            return _FilterNames((), (), _NAMES_NOTE.format(
                why=f"{BACKTEST_FILTER_NAMES_FILENAME} is not a plain file"))
        # Opened without waiting: should a FIFO or a device take the file's
        # place after that check, the open and every read return at once
        # (with nothing, or an error) instead of holding the server
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            data = b""
            while len(data) <= BACKTEST_FILTER_NAMES_MAX_BYTES:
                chunk = os.read(descriptor, BACKTEST_FILTER_NAMES_MAX_BYTES + 1 - len(data))
                if not chunk:
                    break
                data += chunk
        finally:
            os.close(descriptor)
    except FileNotFoundError:
        return _FilterNames((), (), _NAMES_NOTE.format(
            why=f"there is no {BACKTEST_FILTER_NAMES_FILENAME} beside the backtest dashboard"))
    except OSError as exc:
        return _FilterNames((), (), _NAMES_NOTE.format(
            why=f"{BACKTEST_FILTER_NAMES_FILENAME} could not be read ({type(exc).__name__})"))
    if len(data) > BACKTEST_FILTER_NAMES_MAX_BYTES:
        return _FilterNames((), (), _NAMES_NOTE.format(
            why=f"{BACKTEST_FILTER_NAMES_FILENAME} is longer than "
                f"{BACKTEST_FILTER_NAMES_MAX_BYTES} bytes"))
    try:
        record = json.loads(data.decode("utf-8"), parse_constant=_strict_constant,
                            object_pairs_hook=_strict_object)
        if not isinstance(record, dict) or record.get("format") != BACKTEST_FILTER_NAMES_FORMAT:
            raise ValueError(f"it is not a {BACKTEST_FILTER_NAMES_FORMAT} file")
        categories = _file_names(record, "categories", "exclude_categories", "exclude_category")
        tags = _file_names(record, "tags", "exclude_tags", "exclude_tag")
    except (ValueError, RecursionError) as exc:
        # A UnicodeDecodeError or a JSON syntax error is a ValueError too
        return _FilterNames((), (), _NAMES_NOTE.format(
            why=f"{BACKTEST_FILTER_NAMES_FILENAME} cannot be used: "
                f"{_log_safe(str(exc) or type(exc).__name__)}"))
    note = None
    if max(len(categories), len(tags)) > DEFAULTS_SERVER_MAX_FILTER_NAMES:
        note = (f"The Exclude menus list the first {DEFAULTS_SERVER_MAX_FILTER_NAMES} categories "
                f"and the first {DEFAULTS_SERVER_MAX_FILTER_NAMES} tags of "
                f"{BACKTEST_FILTER_NAMES_FILENAME}, the most one page may exclude.")
    return _FilterNames(categories[:DEFAULTS_SERVER_MAX_FILTER_NAMES],
                        tags[:DEFAULTS_SERVER_MAX_FILTER_NAMES], note)


def _bar_choices(grid: tuple, shown: object, *, ordered: bool = True) -> list:
    """
    List one dropdown's values: its grid's, with the value the page shows added when off it.

    Args:
        grid (tuple): The grid's values, as LiveSettings holds them (None for
            "off", "any" or "maturity").
        shown (object): The value the page proposes.
        ordered (bool): Whether to sort the values, None first and then
            from the smallest (True, default), or keep the grid's order with
            an added value last (a switch's on/off order).

    Returns:
        list: Each value once, compared as numbers (so 0.5 on the grid and a
            shown 0.5 are one value).
    """
    values = list(grid)
    if shown not in values:
        values.append(shown)
    if ordered:
        values.sort(key=lambda value: (value is not None, value if value is not None else 0))
    return values


def _bar_select(label: str, name: str, values: list, shown: object, field: str,
                select_id: str | None = None) -> str:
    """
    Render one dropdown of the bar: its label, then a <select> with one option per value.

    Each option's value is the field's value as a confirmation query spells
    it (_query_value), and its text is the setting's words in the table below
    (config.live_setting_text). The option whose spelling is the shown
    value's is selected. This function never renders a select disabled (a
    browser leaves a disabled select out of the form it sends); a choice
    that does not apply is left out of its values instead. On the bar only
    the Model menu, which _model_menus renders and which sends no field, is
    ever disabled.

    Args:
        label (str): The dropdown's label, as the backtest page's bar words it.
        name (str): The query field it sends; "" for the spread band, whose
            choice the bar script copies into spread_min and spread_max.
        values (list): Its values (_bar_choices), as LiveSettings holds them.
        shown (object): The value the page proposes.
        field (str): The LiveSettings field whose words the options use.
        select_id (str | None): The select's id (the spread band's,
            tb-band); None gives it none.

    Returns:
        str: The label and its select, every text escaped.
    """
    def spelling(value: object) -> str:
        """
        Spell one value as the option's value: the query's spelling, or a band's two ends.

        Args:
            value (object): The value.

        Returns:
            str: Its spelling.
        """
        if field == "spread_band":
            return _band_value(value)
        return _query_value(name, value)

    chosen = spelling(shown)
    options = "".join(
        f"<option value=\"{html.escape(spelling(value))}\""
        f"{' selected' if spelling(value) == chosen else ''}>"
        # Cross-module: the words the table under the bar uses for this value
        f"{html.escape(live_setting_text(field, value))}</option>"
        for value in values)
    attributes = (f" id=\"{select_id}\"" if select_id else "") + (
        f" name=\"{name}\"" if name else "")
    return (f"<label>{html.escape(label)}: <select{attributes} autocomplete=\"off\">"
            f"{options}</select></label>")


def _bar_menu(label: str, name: str, listed: tuple[str, ...],
              excluded: tuple[str, ...] | None, *, empty: str = _BAR_NO_NAMES) -> str:
    """
    Render one check-box menu of the bar: a box per name, the excluded ones ticked, and Apply.

    The menu is a <details> element, so it opens on a click and closes again.
    Ticking a box sends nothing by itself: the ticks go with the rest of the
    bar when Apply (a submit button with no name, so it adds no field) is
    pressed, or when any dropdown of the bar changes, which sends the whole
    bar as it stands. Until then the table and the form below show the page's
    own exclusions, so a tick turns the page's buttons off for good (the
    arming script, _CONFIRM_JS), and a grey line under Apply says so. Each
    box sends the name as the query field name. A menu with no names to list
    says so (empty) in place of its boxes, and keeps its Apply button.

    Args:
        label (str): The menu's label, as the backtest page's bar words it.
        name (str): The query field each ticked box sends ("exclude_category"
            or "exclude_tag").
        listed (tuple[str, ...]): The names to list, the excluded ones first
            in the proposal's order (so the ticks are sent in that order).
        excluded (tuple[str, ...] | None): The names the proposal excludes.
        empty (str): Keyword-only. What the menu says when it lists no name
            (_BAR_NO_NAMES, default; _CATEGORY_K_NOTHING_EXCLUDED while
            per-category k is on).

    Returns:
        str: The menu, every name escaped.
    """
    ticked = set(excluded or ())
    boxes = "".join(
        f"<label><input type=\"checkbox\" name=\"{name}\" value=\"{html.escape(entry)}\""
        f"{' checked' if entry in ticked else ''} autocomplete=\"off\"> "
        f"{html.escape(entry)}</label>"
        for entry in listed)
    if not boxes:
        boxes = f"<span class=\"note empty\">{html.escape(empty)}</span>"
    summary = "none" if not excluded else f"{len(excluded)} excluded"
    return (f"<span class=\"menu\">{html.escape(label)}: <details><summary>{summary}</summary>"
            f"<div class=\"names\">{boxes}<button type=\"submit\">{html.escape(_BAR_APPLY)}"
            f"</button><p class=\"note\">{html.escape(_BAR_APPLY_NOTE)}</p></div></details>"
            "</span>")


def _held_menu(label: str, name: str, excluded: tuple[str, ...] | None) -> str:
    """
    Render one Exclude menu while K by days holds it: the names excluded, with no boxes.

    Each name still goes with the bar, in a hidden field, so the page a
    choice asks for excludes the same ones.

    Args:
        label (str): The menu's label (_bar_menu).
        name (str): The query field each name is sent as.
        excluded (tuple[str, ...] | None): The names the proposal excludes.

    Returns:
        str: The menu, every name escaped.
    """
    listed = "".join(f"<label>{html.escape(entry)}</label>" for entry in excluded or ())
    hidden = "".join(f"<input type=\"hidden\" name=\"{name}\" value=\"{html.escape(entry)}\">"
                     for entry in excluded or ())
    summary = "none" if not excluded else f"{len(excluded)} excluded"
    return (f"<span class=\"menu\">{html.escape(label)}: <details><summary>{summary}</summary>"
            f"<div class=\"names\">{listed}<span class=\"note\">"
            f"{html.escape(_K_BY_DAYS_EXCLUDED_NOTE)}</span></div></details>{hidden}</span>")


def _listed(excluded: tuple[str, ...] | None, names: tuple[str, ...]) -> tuple[str, ...]:
    """
    List a menu's names: every one the proposal excludes, in its order, then the file's others.

    The excluded names come first so their ticks are sent in the proposal's
    order, and an unchanged menu proposes the very same list. A file name
    that repeats an excluded one (or an earlier one) in any letter case is
    left out, as the live filter reads the two as one.

    Args:
        excluded (tuple[str, ...] | None): The names the proposal excludes.
        names (tuple[str, ...]): The names file's names (_filter_names).

    Returns:
        tuple[str, ...]: The names to list, each once in any letter case.
    """
    listed: list[str] = []
    seen: set[str] = set()
    for entry in (*(excluded or ()), *names):
        if entry.casefold() not in seen:
            seen.add(entry.casefold())
            listed.append(entry)
    return tuple(listed)


def _yes_refusal(settings: LiveSettings, table: KTable, source: str) -> str | None:
    """
    Say why a save of per-category k on with this table would be refused; None when it would not.

    The bar's Per-category k menu offers a table other than the proposal's
    own only when Confirm and save would take it (the proposal's own is
    always offered, as every dropdown's own value is, and Confirm and save
    runs the same check when it is pressed). What a "Yes" of this proposal
    saves is not the proposal as it stands: the bar script sets every toggle
    a table holds fixed to its fixed value and unticks every excluded name
    before it sends the bar, so the save is this proposal with the table and
    those values (config.CATEGORY_K_FIXED_TOGGLES), its k, size cap, pair
    choice, Rebalance, Rebalance until and wait after a trade as they are. That save goes through
    the very check Confirm and save runs (config.stage_live_defaults), which
    writes nothing.

    Args:
        settings (LiveSettings): The proposal the page shows.
        table (KTable): The table the choice would turn on.
        source (str): The source note a save from the bar would keep ("" for
            none: the bar never keeps the seed's).

    Returns:
        str | None: Why the save would be refused, as plain text; None when
            it would be taken.
    """
    try:
        # The proposal as the bar sends it once this table is picked. It keeps
        # the name settings, since tests/test_strategy.py checks that every
        # settings argument of the package is passed by that name
        settings = dc_replace(settings, category_k=table, **CATEGORY_K_FIXED_TOGGLES)
        # Cross-module: save_live_defaults' own check, run alone (it builds and
        # reads back the file a save would write, and writes nothing)
        stage_live_defaults(settings, source=source)
    except ValueError as exc:
        # A LiveDefaultsError, or LiveSettings' own refusal, is a ValueError
        return _log_safe(str(exc) or type(exc).__name__)
    return None


def _category_k_menu(settings: LiveSettings, source: str, saved: KTable | None,
                     latest: _TableFile) -> str:
    """
    Render the bar's Per-category k menu (No, Yes, Yes (new table)) and why a choice is missing.

    Per-category k on means each pair is sized, added to and trimmed at its
    own k, read from a table of k's by Kalshi category and mid-spread band
    that a backtest measured. "No" turns it off. "Yes" turns it on with the
    saved table, or, with none saved, the proposal's own (when it has one)
    or else the backtest's latest (the table file beside the backtest page,
    latest). "Yes (new table)" turns it on with any other table the proposal
    or the backtest's latest names: in practice the backtest's latest, where
    it differs from the saved one, so a new backtest never changes the live
    defaults until it is picked and saved. Each value is "off" or the
    table's digest, as the query spells it (_query_value), which _proposal
    turns back into the table.

    A table is offered only when a "Yes" save of this proposal with it would
    be taken (_yes_refusal); the proposal's own choice is always offered, as
    every dropdown's is, and selected. A grey note says why a choice is not
    offered: no backtest table yet, the table file's refusal, or the save's.
    Its words are written here rather than through config.live_setting_text,
    which words a table by its digest and cannot tell "Yes" from "Yes (new
    table)"; its markup is the one _bar_select writes for every other
    dropdown. While the proposal is in model mode (a model holds per-category
    k off, config.MODEL_FIXED_TOGGLES), the menu offers No alone and gives no
    note: the note beside the model switches says why (_MODEL_HELD_NOTE).
    With K by days on it offers No alone too (_K_BY_DAYS_HELD_NOTE).

    Args:
        settings (LiveSettings): The proposal the page shows.
        source (str): The page's source note ("" for none).
        saved (KTable | None): The saved live defaults' table; None when none
            is saved or they hold none.
        latest (_TableFile): The backtest's latest table file, as read for
            this page (_backtest_table).

    Returns:
        str: The label and its select, then any note, every text escaped.
    """
    shown = settings.category_k
    if settings.model is not None or settings.k_by_days is not None:
        # Model mode holds per-category k off, and K by days gives a pair its k
        # in the table's place: No alone, as each held dropdown offers its one
        # value
        return _yes_no_select(_BAR_CATEGORY_K_LABEL, "category_k",
                              [(_query_value("category_k", None), _CATEGORY_K_NO)],
                              _query_value("category_k", shown), [])
    # "Yes": the saved table; with none saved, the proposal's own, else the
    # backtest's latest
    yes = saved if saved is not None else (shown if shown is not None else latest.table)
    tables = [] if yes is None else [(yes, _CATEGORY_K_YES)]
    # Every other table the proposal or the backtest's latest names, once
    for table in (shown, latest.table):
        if table is not None and all(table.digest != other.digest for other, _ in tables):
            tables.append((table, _CATEGORY_K_NEW))
    # The source note a save from the bar keeps: never the seed's
    kept = "" if source == LIVE_DEFAULTS_SEED_SOURCE else source
    choices = [(_query_value("category_k", None), _CATEGORY_K_NO)]
    notes = []
    for table, words in tables:
        own = shown is not None and table.digest == shown.digest
        refusal = None if own else _yes_refusal(settings, table, kept)
        if refusal is None:
            choices.append((_query_value("category_k", table), words))
        else:
            notes.append(_CATEGORY_K_NOT_OFFERED.format(
                choice=words, why=_CATEGORY_K_SAVE_REFUSED.format(refusal=refusal)))
    if latest.refusal is not None:
        notes.append(_CATEGORY_K_NOT_OFFERED.format(
            choice=_CATEGORY_K_YES if yes is None else _CATEGORY_K_NEW,
            why=_CATEGORY_K_FILE_REFUSED.format(refusal=latest.refusal)))
    elif yes is None:
        notes.append(_CATEGORY_K_NOT_OFFERED.format(choice=_CATEGORY_K_YES,
                                                    why=_CATEGORY_K_NO_TABLE))
    return _yes_no_select(_BAR_CATEGORY_K_LABEL, "category_k", choices,
                          _query_value("category_k", shown), notes)


def _days_refusal(settings: LiveSettings, values: KByDays, source: str) -> str | None:
    """
    Say why a save of K by days on with these values would be refused; None when it would not.

    The bar's K by days menu offers values other than the proposal's own only
    when Confirm and save would take them. Unlike a per-category k table, the
    values set no other menu: they need Pair choice at "Highest expected
    return" and the settings they were measured with (config.KDaysRules), so
    a proposal without them is told which.

    Args:
        settings (LiveSettings): The proposal the page shows.
        values (KByDays): The values the choice would turn on.
        source (str): The source note a save from the bar would keep.

    Returns:
        str | None: Why the save would be refused, as plain text; None when
            it would be taken.
    """
    if settings.pair_choice != PAIR_CHOICE_EXPECTED:
        return _K_BY_DAYS_PAIR_CHOICE
    # Cross-module: each setting that is not the one they were measured with
    broken = values.rules.broken_by(settings)
    if broken:
        return _K_BY_DAYS_OTHER_RULES.format(rules="; ".join(broken))
    try:
        # It keeps the name settings, since tests/test_strategy.py checks that
        # every settings argument of the package is passed by that name
        settings = dc_replace(settings, k_by_days=values)
        # Cross-module: save_live_defaults' own check, run alone (it writes nothing)
        stage_live_defaults(settings, source=source)
    except ValueError as exc:
        return _K_BY_DAYS_SAVE_REFUSED.format(
            refusal=_log_safe(str(exc) or type(exc).__name__))
    return None


def _k_by_days_menu(settings: LiveSettings, source: str, saved: KByDays | None,
                    latest: _TableFile) -> str:
    """
    Render the bar's K by days menu (No, Yes, Yes (new values)) and why a choice is missing.

    As _category_k_menu: "Yes" is the saved values, or, with none saved, the
    proposal's own or else the backtest's latest; "Yes (new values)" any
    others the proposal or the backtest's latest names, so a new backtest
    never changes the live defaults until its values are picked and saved.
    Values other than the proposal's own are offered only when a save of them
    would be taken (_days_refusal), and a grey note says why not. With
    per-category k or a model on it offers No alone and gives no note: the
    note beside that choice says it holds this menu.

    Args:
        settings (LiveSettings): The proposal the page shows.
        source (str): The page's source note ("" for none).
        saved (KByDays | None): The saved live defaults' values; None when
            none are saved or they hold none.
        latest (_TableFile): The backtest's latest values' file, as read for
            this page (_backtest_days).

    Returns:
        str: The label and its select, then any note, every text escaped.
    """
    shown = settings.k_by_days
    choices = [(_query_value("k_by_days", None), _K_BY_DAYS_NO)]
    if settings.model is not None or settings.category_k is not None:
        return _yes_no_select(K_BY_DAYS_LABEL, "k_by_days", choices,
                              _query_value("k_by_days", shown), [])
    yes = saved if saved is not None else (shown if shown is not None else latest.table)
    offered = [] if yes is None else [(yes, _K_BY_DAYS_YES)]
    # Every other set of values the proposal or the backtest's latest names, once
    for values in (shown, latest.table):
        if values is not None and all(values.digest != other.digest for other, _ in offered):
            offered.append((values, _K_BY_DAYS_NEW))
    # The source note a save from the bar keeps: never the seed's
    kept = "" if source == LIVE_DEFAULTS_SEED_SOURCE else source
    notes = []
    for values, words in offered:
        own = shown is not None and values.digest == shown.digest
        refusal = None if own else _days_refusal(settings, values, kept)
        if refusal is None:
            choices.append((_query_value("k_by_days", values), words))
        else:
            notes.append(_K_BY_DAYS_NOT_OFFERED.format(choice=words, why=refusal))
    if latest.refusal is not None:
        notes.append(_K_BY_DAYS_NOT_OFFERED.format(
            choice=_K_BY_DAYS_YES if yes is None else _K_BY_DAYS_NEW,
            why=_K_BY_DAYS_FILE_REFUSED.format(refusal=latest.refusal)))
    elif yes is None:
        notes.append(_K_BY_DAYS_NOT_OFFERED.format(choice=_K_BY_DAYS_YES,
                                                   why=_K_BY_DAYS_NO_VALUES))
    return _yes_no_select(K_BY_DAYS_LABEL, "k_by_days", choices,
                          _query_value("k_by_days", shown), notes)


def _yes_no_select(label: str, name: str, choices: list[tuple[str, str]], chosen: str,
                   notes: list[str]) -> str:
    """
    Render the Per-category k or K by days menu's markup: its label, its select and its grey notes.

    Args:
        label (str): The menu's label.
        name (str): The query field it sends.
        choices (list[tuple[str, str]]): Each option's value and words, in order.
        chosen (str): The value of the option to select.
        notes (list[str]): The grey notes to show after it, as plain text.

    Returns:
        str: The label and its select, then the notes, every text escaped.
    """
    options = "".join(
        f"<option value=\"{html.escape(value)}\"{' selected' if value == chosen else ''}>"
        f"{html.escape(words)}</option>"
        for value, words in choices)
    return (f"<label>{html.escape(label)}: <select name=\"{name}\" "
            f"autocomplete=\"off\">{options}</select></label>"
            + "".join(f"<span class=\"note\">{html.escape(note)}</span>" for note in notes))


def _model_offer_refusal(settings: LiveSettings, pin: ModelPin, source: str,
                         current: LiveSettings | None,
                         models: tuple[ModelEntry, ...]) -> str | None:
    """
    Say why the bar's Model menu may not offer a model file; None when a save of it is taken.

    The menu offers a file other than the proposal's own only when Confirm
    and save would take this proposal with it (the proposal's own is always
    offered, as every dropdown's own value is). What Yes with this file
    sends is not the proposal as it stands: the bar script sets the hidden
    model field to the file's fingerprint and every toggle model mode holds
    fixed to its fixed value before it sends the bar, so the save is this
    proposal with the pin and those values (config.MODEL_FIXED_TOGGLES), its
    k, size cap, pair choice, four rebalance settings and exclusions as they are. In
    order: the pin must be exactly an entry of the models folder's list as
    this request read it, and its file must pass config.check_model_pin
    (_model_refusal, the check a save or a run makes); the fingerprint the
    option sends must come back as this very pin (_model_named, the
    server's reading of the field); and that save must pass the very check
    Confirm and save runs (config.stage_live_defaults), which writes nothing.

    Args:
        settings (LiveSettings): The proposal the page shows.
        pin (ModelPin): The model file the option would pick.
        source (str): The source note a save from the bar would keep ("" for
            none: the bar never keeps the seed's).
        current (LiveSettings | None): The saved values a left-out field
            keeps (_kept_base), whose pin a fingerprint is first looked for
            in; None when none are saved.
        models (tuple[ModelEntry, ...]): The models folder's list as the
            request handler read it (_model_list).

    Returns:
        str | None: The first failure, as plain text; None when every check passes.
    """
    refusal = _model_refusal(pin, models)
    if refusal is not None:
        return refusal
    try:
        if _model_named(pin.digest, current, models) != pin:
            # The fingerprint is looked for in the saved pin first, so only
            # the saved model under another file name can answer here
            return _MODEL_SAME_AS_SAVED.format(prefix=pin.digest[:8])
        # The proposal as the bar sends it once this file is picked. It keeps
        # the name settings, since tests/test_strategy.py checks that every
        # settings argument of the package is passed by that name
        settings = dc_replace(settings, model=pin, **MODEL_FIXED_TOGGLES)
        # Cross-module: save_live_defaults' own check, run alone (it builds and
        # reads back the file a save would write, and writes nothing)
        stage_live_defaults(settings, source=source)
    except ValueError as exc:
        # A LiveDefaultsError, LiveSettings' own refusal or _model_named's
        # refusal of a fingerprint two files share is a ValueError
        return _log_safe(str(exc) or type(exc).__name__)
    return None


def _model_trained_at(pin: ModelPin, models: tuple[ModelEntry, ...]) -> datetime:
    """
    Read when a model file was trained, in UTC: from its list entry, or from its file name.

    Args:
        pin (ModelPin): The model file's pin.
        models (tuple[ModelEntry, ...]): The models folder's list as read for
            this request.

    Returns:
        datetime: The entry's trained_at when the list holds exactly this
            pin; else the moment its file name carries (ModelPin holds every
            pin's file to config.MODEL_FILE_PATTERN, so it always has one).
    """
    for entry in models:
        if (entry.kind, entry.file, entry.digest) == (pin.kind, pin.file, pin.digest):
            return entry.trained_at
    moment = MODEL_FILE_PATTERN.fullmatch(pin.file)["moment"]
    return datetime.strptime(moment, _MODEL_FILE_TIME).replace(tzinfo=UTC)


def _model_menus(settings: LiveSettings, source: str, saved: ModelPin | None,
                 current: LiveSettings | None,
                 models: tuple[ModelEntry, ...]) -> tuple[str, bool]:
    """
    Render the bar's two model mode dropdowns, Model based trading and Model, and their notes.

    Model mode sizes, adds to and trims each time-series pair at a trained
    model's forecast of the chance it pays, in place of k. "Model based
    trading" offers No (value off) and Yes (value on); "Model" offers one
    option per model file, its value the file's fingerprint (the query's
    spelling of the model field, _query_value). Neither has a name, so
    neither sends a field: the bar script copies the choice into the bar's
    hidden model field (off at No, the Model menu's value at Yes).

    The Model menu lists, kind by kind in config.MODEL_KINDS' order: that
    kind's newest file in the models folder's list; then the saved live
    defaults' model when it is of that kind and is not that file, marked
    "(saved)" (the saved one is marked wherever it is listed); then the
    proposal's own model when it is neither. Each fingerprint is listed
    once. A file other than the proposal's own is offered only when a save
    of Yes with it would be taken (_model_offer_refusal); a grey note says
    why one is not offered. The proposal's own model is always listed and
    selected, as every dropdown's own value is, even when its file fails a
    check (the page then says so; the POST refuses it anyway). While the
    proposal's model is off, the saved model is selected when it is offered,
    else the first offered file, and the Model menu is rendered disabled
    (greyed): a person picks Yes first, and the script then reads the
    Model menu's choice. With no file offered and the proposal's model off,
    Model based trading offers No alone, the Model menu holds one option,
    "none" (value off), and, when the list names no file at all, a grey note
    says how to train one. With K by days on, Model based trading offers No
    alone too: it holds some menus at values model mode does not take
    (_K_BY_DAYS_HELD_NOTE). Each option reads "<kind's name> · trained <Mon
    D>", the day the file was trained in UTC; when two files shown on the
    menu or in a note would read alike, each adds its UTC time to the
    minute, or to the second when the minute is not enough, or else its
    fingerprint's first 8 hex digits.

    Args:
        settings (LiveSettings): The proposal the page shows.
        source (str): The page's source note ("" for none).
        saved (ModelPin | None): The saved live defaults' model; None when
            none is saved or they hold none.
        current (LiveSettings | None): The saved values a left-out field
            keeps (_kept_base), which _model_named reads a fingerprint
            against; None when none are saved.
        models (tuple[ModelEntry, ...]): The models folder's list as the
            request handler read it (_model_list), newest first.

    Returns:
        tuple[str, bool]: The two labels and their selects, then any notes,
            every text escaped; and whether Model based trading offers Yes
            (at least one file is listed), which the Per-category k menu's
            held note says when it does.
    """
    shown = settings.model
    # The source note a save from the bar keeps: never the seed's
    kept = "" if source == LIVE_DEFAULTS_SEED_SOURCE else source
    # Every file the menu considers, kind by kind: the kind's newest, then the
    # saved model, then the proposal's own
    candidates = []
    for kind in MODEL_KINDS:
        newest = next((entry for entry in models if entry.kind == kind), None)
        if newest is not None:
            candidates.append(ModelPin(kind=newest.kind, file=newest.file, digest=newest.digest))
        candidates += [pin for pin in (saved, shown) if pin is not None and pin.kind == kind]
    listed: list[ModelPin] = []
    refused: list[tuple[ModelPin, str]] = []
    for pin in candidates:
        if any(pin.digest == other.digest for other in listed):
            continue
        if shown is not None and pin.digest == shown.digest and pin != shown:
            # The proposal's own model holds this fingerprint, and it is listed
            # at its own turn
            continue
        if pin == shown:
            listed.append(pin)
            continue
        if any(pin == other for other, _ in refused):
            continue
        refusal = _model_offer_refusal(settings, pin, kept, current, models)
        if refusal is None:
            listed.append(pin)
        else:
            refused.append((pin, refusal))
    # Each file's words: the day it was trained, with its time to the minute
    # when two would read alike on the menu or in its notes, to the second
    # when two still would, and its fingerprint's first digits when even
    # that is not enough
    trained = {pin: _model_trained_at(pin, models)
               for pin in [*listed, *(pin for pin, _ in refused)]}

    def at(pin: ModelPin, when_format: str) -> str:
        """
        Word a file by its kind and when it was trained, in UTC, in one of the three formats.

        Args:
            pin (ModelPin): The file's pin.
            when_format (str): _MODEL_DAY, _MODEL_DAY_TIME or _MODEL_DAY_SECOND.

        Returns:
            str: "<kind's name> · trained <when>".
        """
        return _MODEL_OPTION.format(name=MODEL_NAMES[pin.kind],
                                    when=when_format.format(when=trained[pin]))

    def words(pin: ModelPin) -> str:
        """
        Word a file as the Model menu and its notes do.

        Args:
            pin (ModelPin): The file's pin.

        Returns:
            str: Its kind and training day, with as much of its UTC time as
                tells it from every other file shown that reads alike (and
                its fingerprint's first 8 hex digits when the second does
                not), and the saved mark on the saved model.
        """
        for when_format in (_MODEL_DAY, _MODEL_DAY_TIME, _MODEL_DAY_SECOND):
            text = at(pin, when_format)
            if [at(other, when_format) for other in trained].count(text) == 1:
                break
        else:
            text = _MODEL_OPTION_DIGEST.format(words=text, prefix=pin.digest[:8])
        return text + (_MODEL_SAVED_MARK if pin == saved else "")

    if shown is not None:
        chosen = shown
    elif saved is not None and saved in listed:
        chosen = saved
    else:
        chosen = listed[0] if listed else None
    on_choices = (_MODEL_ON_CHOICES if listed and settings.k_by_days is None
                  else _MODEL_ON_CHOICES[:1])
    on_value = "off" if shown is None else "on"
    model_choices = ([(pin.digest, words(pin)) for pin in listed] if listed
                     else [(_query_value("model", None), _MODEL_NONE)])
    model_value = model_choices[0][0] if chosen is None else chosen.digest

    def select(label: str, select_id: str, choices, value: str, disabled: bool) -> str:
        """
        Render one of the two dropdowns: its label and a select with no name.

        Args:
            label (str): The dropdown's label.
            select_id (str): The select's id, by which the bar script reads it.
            choices: Each option's value and words, in order.
            value (str): The value of the option to select.
            disabled (bool): Whether to render the select disabled (greyed).

        Returns:
            str: The label and its select, every text escaped.
        """
        options = "".join(
            f"<option value=\"{html.escape(option)}\"{' selected' if option == value else ''}>"
            f"{html.escape(text)}</option>"
            for option, text in choices)
        return (f"<label>{html.escape(label)}: <select id=\"{select_id}\""
                f"{' disabled' if disabled else ''} autocomplete=\"off\">{options}</select>"
                "</label>")

    notes = [_MODEL_NOT_OFFERED.format(choice=words(pin), why=why) for pin, why in refused]
    if not models and shown is None:
        notes.append(_MODEL_NO_FILES)
    return (select(_BAR_MODEL_ON_LABEL, "tb-modelon", on_choices, on_value, False)
            + select(_BAR_MODEL_LABEL, "tb-model", model_choices, model_value, shown is None)
            + "".join(f"<span class=\"note\">{html.escape(note)}</span>" for note in notes),
            bool(listed))


def _bar_html(settings: LiveSettings, source: str, names: _FilterNames, *,
              saved_table: KTable | None, latest: _TableFile, saved_model: ModelPin | None,
              saved_days: KByDays | None, latest_days: _TableFile,
              current: LiveSettings | None, models: tuple[ModelEntry, ...]) -> str:
    """
    Build the trading page's dropdown bar: a GET form back to /confirm showing the proposal.

    Eighteen controls, the backtest page's filter bar's in that bar's order
    and words, and Pair choice and K by days, which that bar has not: first
    model mode's two dropdowns, Model based trading and
    Model (_model_menus), then Per-category k, Spread band, Tier floors, k,
    Size cap, Skip if closing within, Pair choice, K by days
    (_k_by_days_menu), Rebalance, Min. price movement,
    Rebalance until, Wait after a trade, Sell, Min. days to maturity, then
    the Exclude categories and Exclude tags menus.
    Per-category k offers No, Yes and Yes (new table) (_category_k_menu).
    With per-category k, K by days and model mode off, each other dropdown offers
    config's grid (DEFAULTS_SERVER_SPREAD_BANDS, INTERVAL_DISCOUNT_SWEEP,
    DEFAULTS_SERVER_SIZE_CAPS, BUY_MIN_DAYS_TO_CLOSE_CHOICES,
    MIN_PRICE_MOVES, REBALANCE_MATURITY_DAYS, REBALANCE_WAIT_DAYS_CHOICES,
    TAKE_PROFIT_LEVELS, TAKE_PROFIT_MIN_DAYS) plus the proposal's own value
    when it is off the
    grid, that value selected. Choices that do not apply are not offered:
    with Rebalance no, Min. price movement offers only "any" and Rebalance
    until only "maturity"; with Sell off, Min. days to maturity offers only
    "any". "Skip if closing within" (the bot buys no pair, and adds to none,
    whose markets stop trading within that many days) depends on no other
    dropdown, so with per-category k and model mode off it offers every
    choice of BUY_MIN_DAYS_TO_CLOSE_CHOICES, its 0 as "off" (either one
    holds it at off, below). "Pair choice" (which of a question's pairs the
    bot prices, and the order it buys in) depends on no other dropdown and
    neither holds it, so it offers both its choices unless K by days is on.
    "Wait after a
    trade" has no off and is saved with Rebalance no as well (it then changes
    nothing), so with per-category k off it too offers every choice. Every grid a per-category k
    table or model mode holds a value from holds that fixed value
    (config.CATEGORY_K_FIXED_TOGGLES, config.MODEL_FIXED_TOGGLES), so the
    bar script can set each to it when Yes is picked on either menu.

    With per-category k on (the proposal has a table), the page draws what
    the table holds: each dropdown it holds fixed (Spread band, Tier floors,
    Skip if closing within, Min. price movement, Sell, Min. days to
    maturity) offers its fixed value alone, and k, Size cap and Wait after a
    trade the proposal's own value alone (k is kept but unused; the cap
    still caps each trade, and the wait still holds back each rebalance),
    and both menus list no name, each saying nothing is excluded; a grey
    note beside the Per-category k menu says why (_CATEGORY_K_HELD_NOTE),
    and, while Model based trading offers Yes, that picking it turns
    per-category k off (_CATEGORY_K_HELD_MODEL).
    Pair choice, Rebalance and Rebalance until stay free. With model mode on (the
    proposal has a model), the page draws what model mode holds the same
    way: Per-category k offers No alone, Spread band, Tier floors, Skip if
    closing within, Sell and Min. days to maturity their fixed values
    alone, and k the proposal's own alone (kept but unused); Size cap,
    Rebalance, Min. price movement, Rebalance until and Wait after a trade
    offer their usual choices, and both menus list every name with the
    proposal's ticks, as with model mode off; a grey note beside the two
    model dropdowns says why (_MODEL_HELD_NOTE). With K by days on, what its
    values were measured with is held at the proposal's own: Spread band,
    Tier floors, Skip if closing within and Pair choice offer that value
    alone, as k does (kept but unused), both menus list the excluded names
    with no boxes (_held_menu), and Per-category k and Model based trading
    offer No alone; a grey note beside the K by days menu says why
    (_K_BY_DAYS_HELD_NOTE). No two of the three hold at
    once (LiveSettings refuses them together). Picking No on
    one asks for the page again, which offers every choice once more,
    the held dropdowns at their values until they are changed.

    The spread band dropdown has no name: two hidden fields, spread_min and
    spread_max, carry it (the bar script copies a choice into them). A third
    hidden field, model, carries the proposal's model mode as the query
    spells it (off, or the pinned model file's fingerprint); the two model
    dropdowns have no name either, and the bar script sets the model field
    from them. With per-category k off, each menu lists the names the
    proposal excludes, ticked, then the names file's others (_listed), and
    a grey note says when that file could not be used. A hidden source
    field keeps the page's source note, but never the seed's, which may
    label only the seed values. So the form, sent as a browser sends a GET
    form, names every field, and asks for exactly the proposal the bar
    shows when it is sent (the page's own, with the choices made on the bar
    since).

    It is a form of its own, outside the form that posts: it only asks for
    the page again, never saves or runs anything, and has no button named
    action. Once it is sent, the bar script makes the page inert until the
    page it asked for arrives.

    Args:
        settings (LiveSettings): The proposal the page shows.
        source (str): The page's source note ("" for none).
        names (_FilterNames): The names file's categories and tags.
        saved_table (KTable | None): Keyword-only. The saved live defaults'
            per-category k table; None when none is saved or they hold none.
        latest (_TableFile): Keyword-only. The backtest's latest table file,
            as read for this page (_backtest_table).
        saved_model (ModelPin | None): Keyword-only. The saved live
            defaults' model; None when none is saved or they hold none.
        saved_days (KByDays | None): Keyword-only. The saved live defaults'
            K by days values; None when none are saved or they hold none.
        latest_days (_TableFile): Keyword-only. The backtest's latest values'
            file, as read for this page (_backtest_days).
        current (LiveSettings | None): Keyword-only. The saved values a
            left-out field keeps (_kept_base), which the Model menu's check
            of a file reads its fingerprint against; None when none are saved.
        models (tuple[ModelEntry, ...]): Keyword-only. The models folder's
            list as the request handler read it (_model_list), which the
            Model menu offers.

    Returns:
        str: The bar's HTML, every name escaped.
    """
    band = settings.spread_band
    until = settings.rebalance_min_days_to_maturity
    # With per-category k on, each dropdown a table holds fixed offers its
    # fixed value alone, and k, Size cap and Wait after a trade their own
    # alone; with model mode on, each dropdown model mode holds fixed offers
    # its fixed value alone, and k its own alone
    table_on = settings.category_k is not None
    model_on = settings.model is not None
    # Held by either: tier floors, the band, "Skip if closing within", Sell
    # and its minimum of days, at the same values in both
    held = table_on or model_on
    # K by days holds what its values were measured with, and the pair choice,
    # at the proposal's own values: each such dropdown is given no grid, so
    # _bar_choices offers the value shown alone
    days_on = settings.k_by_days is not None
    fixed = MODEL_FIXED_TOGGLES if model_on else CATEGORY_K_FIXED_TOGGLES
    bands = ((fixed["spread_band"],) if held else () if days_on
             else DEFAULTS_SERVER_SPREAD_BANDS)
    model_menus, offers_model = _model_menus(settings, source, saved_model, current, models)
    parts = ["<form id=\"tb-form\" method=\"get\" action=\"/confirm\" autocomplete=\"off\">",
             model_menus]
    if model_on:
        parts.append(f"<span class=\"note\">{html.escape(_MODEL_HELD_NOTE)}</span>")
    parts.append(_category_k_menu(settings, source, saved_table, latest))
    if table_on:
        # The held note ends by saying Yes under Model based trading turns
        # per-category k off, only while that Yes is offered
        note = (f"{_CATEGORY_K_HELD_NOTE} {_CATEGORY_K_HELD_MODEL}" if offers_model
                else _CATEGORY_K_HELD_NOTE)
        parts.append(f"<span class=\"note\">{html.escape(note)}</span>")
    parts += [_bar_select(_BAR_BAND_LABEL, "", _bar_choices(bands, band), band, "spread_band",
                          select_id="tb-band"),
              f"<input type=\"hidden\" name=\"spread_min\" "
              f"value=\"{_query_value('spread_min', band[0])}\">"
              f"<input type=\"hidden\" name=\"spread_max\" "
              f"value=\"{_query_value('spread_max', band[1])}\">"
              # The proposal's model mode: off, or the pinned file's
              # fingerprint. The bar script sets it from the two model
              # dropdowns, which send no field of their own
              f"<input type=\"hidden\" name=\"model\" "
              f"value=\"{_query_value('model', settings.model)}\">"]
    # Each dropdown's values, as LiveSettings holds them; "maturity" (0 days)
    # and "Skip if closing within" off (0 days) are None there, and a choice
    # that does not apply is not offered
    skip_days = settings.buy_min_days_to_close
    values = {
        "tier_floors": (_bar_choices((fixed["tier_floors"],) if held else () if days_on
                                     else (True, False), settings.tier_floors, ordered=False),
                        settings.tier_floors, "tier_floors"),
        "k": (_bar_choices(() if held or days_on else INTERVAL_DISCOUNT_SWEEP,
                           settings.interval_discount),
              settings.interval_discount, "interval_discount"),
        "size_cap": (_bar_choices(() if table_on else DEFAULTS_SERVER_SIZE_CAPS,
                                  settings.size_cap),
                     settings.size_cap, "size_cap"),
        # Every choice applies unless one is held: the rule reads no other setting
        "buy_min_days_to_close": (
            _bar_choices((fixed["buy_min_days_to_close"],) if held else () if days_on
                         else tuple(days or None for days in BUY_MIN_DAYS_TO_CLOSE_CHOICES),
                         skip_days),
            skip_days, "buy_min_days_to_close"),
        # Both choices apply unless K by days, which needs one of them, is on
        "pair_choice": (_bar_choices(() if days_on else PAIR_CHOICES, settings.pair_choice,
                                     ordered=False),
                        settings.pair_choice, "pair_choice"),
        "rebalance": (_bar_choices((False, True), settings.rebalance, ordered=False),
                      settings.rebalance, "rebalance"),
        "min_price_move": (_bar_choices((CATEGORY_K_FIXED_TOGGLES["min_price_move"],)
                                        if table_on
                                        else (None, *MIN_PRICE_MOVES) if settings.rebalance
                                        else (None,), settings.min_price_move),
                           settings.min_price_move, "min_price_move"),
        "rebalance_min_days_to_maturity": (
            _bar_choices(tuple(days or None for days in REBALANCE_MATURITY_DAYS)
                         if settings.rebalance else (None,), until),
            until, "rebalance_min_days_to_maturity"),
        # The wait has no off, and is kept with rebalancing off for when it is
        # turned on, so every choice always applies; with per-category k on, the
        # proposal's own alone, which still applies
        "rebalance_wait_days": (
            _bar_choices(() if table_on else REBALANCE_WAIT_DAYS_CHOICES,
                         settings.rebalance_wait_days),
            settings.rebalance_wait_days, "rebalance_wait_days"),
        "sell_at": (_bar_choices((fixed["sell_at"],) if held else (None, *TAKE_PROFIT_LEVELS),
                                 settings.sell_at),
                    settings.sell_at, "sell_at"),
        "sell_min_days": (_bar_choices((fixed["sell_min_days"],) if held
                                       else (None, *TAKE_PROFIT_MIN_DAYS)
                                       if settings.sell_at is not None else (None,),
                                       settings.sell_min_days),
                          settings.sell_min_days, "sell_min_days"),
    }
    for name, label in _BAR_SELECT_LABELS:
        choices, shown, field = values[name]
        parts.append(_bar_select(label, name, choices, shown, field))
        if name == "pair_choice":
            # K by days, right after the pair choice it needs
            parts.append(_k_by_days_menu(settings, source, saved_days, latest_days))
            if days_on:
                parts.append(f"<span class=\"note\">{html.escape(_K_BY_DAYS_HELD_NOTE)}</span>")
    excluded = {"exclude_category": settings.exclude_categories,
                "exclude_tag": settings.exclude_tags}
    listed = {"exclude_category": _listed(settings.exclude_categories, names.categories),
              "exclude_tag": _listed(settings.exclude_tags, names.tags)}
    for name, label in _BAR_MENU_LABELS:
        if table_on:
            # A table excludes nothing: no box to tick
            parts.append(_bar_menu(label, name, (), None, empty=_CATEGORY_K_NOTHING_EXCLUDED))
        elif days_on:
            parts.append(_held_menu(label, name, excluded[name]))
        else:
            parts.append(_bar_menu(label, name, listed[name], excluded[name]))
    if source and source != LIVE_DEFAULTS_SEED_SOURCE:
        parts.append(f"<input type=\"hidden\" name=\"source\" value=\"{html.escape(source)}\">")
    # The names file matters only while the menus list its names
    if names.note is not None and not table_on and not days_on:
        parts.append(f"<span class=\"note\">{html.escape(names.note)}</span>")
    parts.append("</form>")
    return "\n".join(parts)


def _k_cell_html(cell: KCell) -> str:
    """
    Render one cell of a per-category k table for the confirmation page: its k, its count and its mark.

    Args:
        cell (KCell): The cell.

    Returns:
        str: One <td>: the k to two decimals (as the "Live settings:" line
            writes a table's range), then, in grey, how many pairs the
            backtest measured in the cell and where its k comes from
            (_K_SOURCE_MARKS).
    """
    count = f"{cell.count:,} pair{'' if cell.count == 1 else 's'}"
    return (f"<td>{cell.k:.2f}<br><span class=\"note\">{count}, "
            f"{html.escape(_K_SOURCE_MARKS[cell.source])}</span></td>")


def _k_table_html(table: KTable, saved: KTable | None) -> str:
    """
    Show a per-category k table whole, for a proposal that turns per-category k on or changes its table.

    Per-category k on sizes, adds to and trims each time-series pair at the k
    a backtest measured in its Kalshi category and band of mid spread, so
    the table is what a save puts in charge of every live trade. The
    settings table above names it only in short (its digest, how many
    categories, the range of its k), so the confirmation page shows it
    whole before it is saved or run: a line saying it turns the option on
    or replaces the saved table (by both digests); one row per category, by
    name, with a column per band of mid spread (config.k_band_label, the
    labels the backtest page's table uses), each cell's k, how many pairs
    the backtest measured there and where its k comes from (its own, its
    band's or the overall k); the band row (every category together); then
    what the marks mean with the table's min_count, the overall k, what the
    table was built from and its digest. Every name and line that came
    from the table (the category names, built_from) is escaped.

    Args:
        table (KTable): The table the proposal turns on.
        saved (KTable | None): The table the saved settings hold, which this
            one replaces; None when they hold none.

    Returns:
        str: A heading, the lines before and after, and the table.
    """
    digest = html.escape(table.digest)
    intro = (_K_TABLE_ON.format(digest=digest) if saved is None
             else _K_TABLE_REPLACES.format(old=html.escape(saved.digest), digest=digest))
    # Cross-module: config's one label for each band, so this page's columns
    # read as the backtest page's and the live log lines do
    bands = [k_band_label(band) for band, _ in enumerate(table.bands)]
    head = ("<tr><th rowspan=\"2\">Category</th>"
            f"<th colspan=\"{len(bands)}\">{html.escape(_K_TABLE_BANDS)}</th></tr><tr>"
            + "".join(f"<th>{html.escape(label)}</th>" for label in bands) + "</tr>")
    rows = "".join(f"<tr><td>{html.escape(name)}</td>"
                   + "".join(_k_cell_html(cell) for cell in row) + "</tr>"
                   for name, row in table.cells)
    band_row = (f"<tr><td><b>{html.escape(_K_TABLE_ALL)}</b></td>"
                + "".join(_k_cell_html(cell) for cell in table.bands) + "</tr>")
    # A category's cell uses its own k with at least one pair measured and at
    # least min_count (a percentile, often a fraction): as a whole count, the
    # next whole number up from min_count, and 1 at least
    needed = max(1, math.ceil(table.min_count))
    min_count = f"{table.min_count:g}"
    if float(min_count) != table.min_count:
        # Six significant digits would hide a sliver above a whole number
        min_count = repr(table.min_count)
    legend = _K_TABLE_LEGEND.format(needed=f"{needed:,} pair{'' if needed == 1 else 's'}",
                                    min_count=min_count, all=_K_TABLE_ALL)
    overall = table.overall
    facts = _K_TABLE_FACTS.format(
        k=f"{overall.k:.2f}",
        count=f"{overall.count:,} pair{'' if overall.count == 1 else 's'}",
        built_from=table.built_from, digest=table.digest)
    return "\n".join([
        f"<h2>{html.escape(_K_TABLE_HEADING)}</h2>",
        f"<p>{intro} {html.escape(_K_TABLE_ABOUT)}</p>",
        f"<table id=\"k-table\">{head}{rows}{band_row}</table>",
        f"<p class=\"note\">{html.escape(legend)}</p>",
        f"<p class=\"note\">{html.escape(facts)}</p>"])


def _days_html(values: KByDays, saved: KByDays | None, set_k: float) -> str:
    """
    Show the K by days values a proposal trades with, beside the set k they replace.

    Shown whenever the proposal has K by days on, changed or not, since the
    settings table names the values only in short: each group of days with
    its k, how many settled pairs and events it was measured on and where its
    k comes from, then the k of all pairs together and the set k, which is
    kept but not used.

    Args:
        values (KByDays): The proposal's values.
        saved (KByDays | None): The values the saved settings hold; None when
            they hold none.
        set_k (float): The proposal's own k (interval_discount).

    Returns:
        str: A heading, the lines before and after, and the table, every
            text escaped.
    """
    if saved is None:
        intro = _DAYS_ON.format(digest=values.digest)
    elif saved == values:
        intro = _DAYS_KEPT.format(digest=values.digest)
    else:
        intro = _DAYS_REPLACES.format(old=saved.digest, digest=values.digest)

    def row(name: str, group: KDaysGroup) -> tuple[str, ...]:
        """
        One row of figures.

        Args:
            name (str): The row's name.
            group (KDaysGroup): Its figures.

        Returns:
            tuple[str, ...]: Its cells, as plain text.
        """
        return (name, f"{group.k:.3f}", f"{group.pairs:,}", f"{group.events:,}",
                _DAYS_SOURCES[group.source])

    # Cross-module: config's one label for each group, as the logs name it
    rows = [row(gap_group_label(days).removesuffix(" days"), group)
            for days, group in zip(DEADLINE_GAP_GROUPS, values.groups, strict=True)]
    rows += [(*row(_DAYS_ALL, values.overall)[:-1], _DAYS_SOURCES["all"]),
             (_DAYS_SET_K, live_setting_text("interval_discount", set_k), "", "", "")]
    head = "".join(f"<th>{html.escape(name)}</th>" for name in _DAYS_COLUMNS)
    body = "".join("<tr>" + "".join(f"<td>{html.escape(cell)}</td>" for cell in cells) + "</tr>"
                   for cells in rows)
    facts = _DAYS_FACTS.format(needed=f"{values.min_pairs:,}", built_from=values.built_from,
                               digest=values.digest)
    return "\n".join([
        f"<h2>{html.escape(_DAYS_HEADING)}</h2>",
        f"<p>{html.escape(intro)} {html.escape(_DAYS_ABOUT)}</p>",
        f"<table id=\"k-by-days\"><tr>{head}</tr>{body}</table>",
        f"<p class=\"note\">{html.escape(facts)}</p>"])


def _category_k_warnings(replaced: LiveSettings | None, settings: LiveSettings) -> list[str]:
    """
    Say what turning per-category k off or on leaves in place that a reader may not expect.

    Two lines, each shown in red on the confirmation page beside
    config.rebalance_change_warnings (which compares the k's cell by cell and
    names neither):
      - turning it off: the toggles the table held fixed
        (config.CATEGORY_K_FIXED_TOGGLES) are not put back, so a proposal
        that turns it off still holds each one it has not moved. The line
        names every one still at its fixed value as the bar above shows it,
        in the bar's order: the bar's label, then the value in the words its
        dropdowns use (config.live_setting_text), so each is easy to find
        there. When the proposal turns model mode on instead, the line
        leaves out the toggles model mode holds (config.MODEL_FIXED_TOGGLES:
        the bar holds them, and _model_warnings' line names them), so it
        names only Min. price movement and the two Exclude menus, and is
        not shown when none of those is still at the table's value.
      - turning it on with Rebalance yes over settings with a minimum price
        move: the table holds Min. price movement at "any", so the minimum
        that held trims back is gone, and held pairs it was holding back can
        be trimmed at the next run. The line names the minimum it replaces.
        Settings with a minimum hold no table (LiveSettings refuses one with
        the other), so such a proposal always turns per-category k on.

    Args:
        replaced (LiveSettings | None): What a save replaces: the defaults in
            force, or for a file an older version saved its values in their
            new form; None when neither exists, so nothing is turned off and
            no minimum is lifted.
        settings (LiveSettings): The proposal.

    Returns:
        list[str]: The lines, without the "Warning: " the page puts first or
            a closing period; empty when neither applies.
    """
    if replaced is None:
        return []
    lines = []
    if replaced.category_k is not None and settings.category_k is None:
        # The bar's label for each toggle, in the bar's order: the band, the
        # dropdowns, then the two Exclude menus (LiveSettings' names for them)
        menus = dict(_BAR_MENU_LABELS)
        labels = [("spread_band", _BAR_BAND_LABEL), *_BAR_SELECT_LABELS,
                  ("exclude_categories", menus["exclude_category"]),
                  ("exclude_tags", menus["exclude_tag"])]
        # Each toggle the table held fixed that the proposal still holds
        # there, but, when the proposal turns model mode on, those model mode
        # holds itself (the bar holds them and _model_warnings names them).
        # Cross-module: config's words for each value, which the bar's
        # dropdowns show too
        model_holds = MODEL_FIXED_TOGGLES if settings.model is not None else {}
        held = [f"{label}: {live_setting_text(name, getattr(settings, name))}"
                for name, label in labels
                if name in CATEGORY_K_FIXED_TOGGLES and name not in model_holds
                and getattr(settings, name) == CATEGORY_K_FIXED_TOGGLES[name]]
        if held:
            lines.append(_K_OFF_HELD.format(held="; ".join(held)))
    if (settings.category_k is not None and settings.rebalance
            and replaced.min_price_move is not None and settings.min_price_move is None):
        lines.append(_K_ON_MOVE.format(
            label=dict(_BAR_SELECT_LABELS)["min_price_move"],
            # Cross-module: the settings table's words for each minimum ("10c", "any")
            before=live_setting_text("min_price_move", replaced.min_price_move),
            after=live_setting_text("min_price_move", settings.min_price_move)))
    return lines


def _model_section_html(pin: ModelPin, models: tuple[ModelEntry, ...]) -> str:
    """
    Show the model a proposal in model mode trades with: what it is and how it scored.

    In model mode every time-series pair is sized, added to and trimmed at
    this model's forecast of the chance the pair pays, so the confirmation
    page shows it before it is saved or run: its kind's name, its file, when
    it was trained (UTC), the last day of data it learned from and the first
    8 digits of its fingerprint, then, from its entry in the models folder's
    list (exactly this kind, file and fingerprint), how its kind scored when
    tested month by month (how many months and from when, its accuracy
    ratio and Brier score with what each number means, the hours they
    count) and what the file learned from (pairs, events, and whether part
    was kept back to calibrate it), with a line under the table saying the
    scores are its kind's: each tested month was scored by a model of this
    kind that learned only from the months before it. A pin the list no
    longer names gets its kind, file and fingerprint and a line saying the
    rest cannot be shown.

    Args:
        pin (ModelPin): The proposal's model.
        models (tuple[ModelEntry, ...]): The models folder's list as read for
            this request (_model_list).

    Returns:
        str: A heading, a table of facts and the line under it (whose
            scores they are, or for an unlisted file why the rest is not
            shown), every text escaped.
    """
    entry = next((entry for entry in models
                  if (entry.kind, entry.file, entry.digest) == (pin.kind, pin.file, pin.digest)),
                 None)
    rows = [(_MODEL_FACT_KIND, MODEL_NAMES[pin.kind]), (_MODEL_FACT_FILE, pin.file)]
    if entry is not None:
        rows += [(_MODEL_FACT_TRAINED, entry.trained_at.strftime(_MODEL_FACT_TRAINED_TIME)),
                 (_MODEL_FACT_DATA, entry.data_through.isoformat())]
    rows.append((_MODEL_FACT_FINGERPRINT, _MODEL_FACT_FINGERPRINT_TEXT.format(
        prefix=pin.digest[:8])))
    if entry is not None:

        def score(value: float | None, text: str) -> str:
            """
            Word one of the model's two scores, or say it was not measured.

            Args:
                value (float | None): The score; None when not measured.
                text (str): The words around a measured score ({value}).

            Returns:
                str: The words.
            """
            return _MODEL_FACT_NO_SCORE if value is None else text.format(value=f"{value:.3f}")

        months = (_MODEL_FACT_NO_MONTHS if entry.first_month is None
                  else _MODEL_FACT_MONTHS_TEXT.format(
                      count=entry.tested_months, first=f"{entry.first_month:%B %Y}"))
        calibrated = (_MODEL_FACT_CALIBRATED_YES.format(cal=f"{entry.calibration_events:,}")
                      if entry.calibrated else _MODEL_FACT_CALIBRATED_NO)
        rows += [(_MODEL_FACT_MONTHS, months),
                 (_MODEL_FACT_ACCURACY, score(entry.accuracy_ratio, _MODEL_FACT_ACCURACY_TEXT)),
                 (_MODEL_FACT_BRIER, score(entry.brier_score, _MODEL_FACT_BRIER_TEXT)),
                 (_MODEL_FACT_HOURS, f"{entry.test_hours:,}"),
                 (_MODEL_FACT_TRAINING, _MODEL_FACT_TRAINING_TEXT.format(
                     pairs=f"{entry.training_pairs:,}", events=f"{entry.training_events:,}")),
                 (_MODEL_FACT_CALIBRATED, calibrated)]
    table = "".join(f"<tr><th>{html.escape(label)}</th><td>{html.escape(text)}</td></tr>"
                    for label, text in rows)
    parts = [f"<h2>{html.escape(_MODEL_SECTION_HEADING)}</h2>",
             f"<table id=\"model-facts\">{table}</table>"]
    parts.append(f"<p class=\"note\">"
                 f"{html.escape(_MODEL_UNLISTED if entry is None else _MODEL_SCORES_ABOUT)}</p>")
    return "\n".join(parts)


def _model_warnings(replaced: LiveSettings | None, settings: LiveSettings) -> list[str]:
    """
    Say what model mode switches off, what it lets one trade reach, and what turning it off or changing the model leaves.

    Up to three lines at once (the first three kinds below need model mode
    on, the last needs it off), each shown in red on the confirmation page beside
    config.rebalance_change_warnings (whose own model lines say what turning
    model mode on or off, or changing the model, can sell with Rebalance
    yes; none of these repeats them):
      - with the proposal in model mode: each toggle model mode holds fixed
        (config.MODEL_FIXED_TOGGLES), by the bar's label and in the bar's
        order, each value in the settings table's words (config.
        live_setting_text: Per-category k reads "off" where its menu says
        No), whatever was saved, and that k is kept but not used;
      - with the proposal in model mode: one trade can reach the whole size
        cap, since a model's forecast has no ceiling (with a fixed k, Kelly
        never asks for more than 1 − k of the account), and with Rebalance
        yes add-ons can top a held pair up to it;
      - when the settings a save replaces hold a model and the proposal
        another: the change of model, each as the settings table names it;
      - when the settings a save replaces hold a model and the proposal
        turns model mode off without a per-category k table: each toggle
        model mode held fixed that the proposal still holds at that value
        (Spread band, Tier floors, Skip if closing within and Sell; not
        Per-category k or K by days, whose off is everyone's usual value, nor
        Min. days to maturity, which follows Sell), so they are not saved for a
        fixed-k run without anything pointing at them. With a table on, the
        table holds those toggles itself.

    Args:
        replaced (LiveSettings | None): What a save replaces: the defaults in
            force, or for a file an older version saved its values in their
            new form; None when neither exists.
        settings (LiveSettings): The proposal.

    Returns:
        list[str]: The lines, without the "Warning: " the page puts first or
            a closing period; empty when none applies.
    """
    # The bar's label for each toggle model mode holds fixed: Per-category k,
    # K by days, the band, then the dropdowns in the bar's order
    labels = [("category_k", _BAR_CATEGORY_K_LABEL), ("k_by_days", K_BY_DAYS_LABEL),
              ("spread_band", _BAR_BAND_LABEL), *_BAR_SELECT_LABELS]
    lines = []
    if settings.model is not None:
        # Cross-module: the settings table's words for each value, which the
        # bar's dropdowns show too, but for Per-category k's No ("off" there)
        held = [f"{label}: {live_setting_text(name, MODEL_FIXED_TOGGLES[name])}"
                for name, label in labels if name in MODEL_FIXED_TOGGLES]
        lines.append(_MODEL_HOLDS_OFF.format(
            held="; ".join(held),
            k=live_setting_text("interval_discount", settings.interval_discount)))
        lines.append(_MODEL_FULL_CAP.format(cap=live_setting_text("size_cap",
                                                                  settings.size_cap)))
    if replaced is None or replaced.model is None:
        return lines
    if settings.model is not None and settings.model != replaced.model:
        lines.append(_MODEL_CHANGES.format(before=live_setting_text("model", replaced.model),
                                           after=live_setting_text("model", settings.model)))
    if settings.model is None and settings.category_k is None:
        # Each toggle model mode held fixed that the proposal still holds
        # there, but Per-category k, K by days and Min. days to maturity
        held = [f"{label}: {live_setting_text(name, getattr(settings, name))}"
                for name, label in labels
                if name in MODEL_FIXED_TOGGLES
                and name not in ("category_k", "k_by_days", "sell_min_days")
                and getattr(settings, name) == MODEL_FIXED_TOGGLES[name]]
        if held:
            lines.append(_MODEL_OFF_HELD.format(held="; ".join(held)))
    return lines


def _confirm_html(current: LiveSettings | None, settings: LiveSettings, source: str,
                  params: dict[str, list[str]], controls: _Controls,
                  banner: str | None, outdated: LiveDefaultsOutdated | None = None,
                  names: _FilterNames | None = None,
                  table_file: _TableFile | None = None, *,
                  days_file: _TableFile | None = None,
                  models: tuple[ModelEntry, ...]) -> str:
    """
    Build the trading page: the dropdown bar, then the defaults in force beside the proposed ones.

    At the top, the dropdown bar (_bar_html), a GET form of its own showing
    the proposal, whose choices ask for this page again proposing another
    value; its Per-category k menu's "Yes" names the saved table (the
    defaults in force, or for a file an older version saved its values in
    their new form), or, with none saved, the proposal's own or else the
    backtest's latest, and its "Yes (new table)" any other table the
    proposal or the backtest's latest names (_category_k_menu); its Model
    menu lists each kind's newest file in the models folder's list, the
    saved model marked "(saved)" and the proposal's own (_model_menus). Under
    it: every changed row is highlighted, the new value in bold with a
    "changed" tag. In red: any live_rule_warnings sentence;
    rebalance_change_warnings' against the settings a save replaces (with
    rebalancing on, a lower size cap or a higher k, cell by cell where
    either side has a per-category k table, sells more of the held pairs
    at the next run, and a shorter wait after a trade sells them sooner);
    _category_k_warnings' against the same settings
    (per-category k turned off while the proposal keeps values its table
    held fixed, naming them, or turned on with Rebalance yes over a minimum
    price move, which the table lifts); and _model_warnings' against the
    same settings (in model mode, what it switches off and that one trade
    can reach the whole size cap; a change of model; model mode turned off
    while the proposal keeps values it held fixed, naming them). With model
    mode on, the model to trade with is shown under those lines, with its
    scores (_model_section_html), and when its file may not be saved,
    traded or dry-run (controls.model_refusal) a red line near the top says
    why and the three buttons are placeholders. The settings a save replaces are
    the defaults in force or, for a file an older version saved, that
    file's values in their new form (outdated.proposal); with neither,
    none. When the proposal turns per-category k on, or puts another table
    in place of the saved one, the table is shown whole under those lines
    (_k_table_html), with what it was built from and its digest, since the
    settings table names it only in short. With K by days on, its values are
    shown there beside the set k (_days_html). With a file an older version
    saved at the path (outdated), nothing counts as in force, so every row
    is compared with nothing, and a red notice above the table says so
    (_outdated_confirm_html). With nothing changed, a sentence says the
    buttons act on the defaults in force as they are. The form that posts
    carries back every proposal field as the request gave it, with the
    fingerprint, nonce and token, through three buttons rendered disabled
    (the arming script arms them): Dry run, Confirm and save, and, set apart
    below a red line, Confirm and trade. A button that does not apply is a
    placeholder with its reason. The body carries the notifier's message, so
    the live dashboard's tab page, when it frames the page, learns the
    proposal (as _settings_query spells it, with the page's source note).

    Args:
        current (LiveSettings | None): The live defaults in force, or None when none are saved.
        settings (LiveSettings): The proposed defaults.
        source (str): The proposed source note ("" for none).
        params (dict[str, list[str]]): The request's fields, carried into the form as given.
        controls (_Controls): The signed fields, the buttons and any attention warning.
        banner (str | None): A notice to show above everything else, or None.
        outdated (LiveDefaultsOutdated | None): The refusal of a file an older
            version saved, when that is at the path (current is then None);
            None (default) otherwise.
        names (_FilterNames | None): The names the bar's Exclude menus list;
            None (default) reads the backtest page's names file
            (_filter_names).
        table_file (_TableFile | None): The backtest's latest per-category k
            table file, which the bar's Per-category k menu offers, as the
            request handler read it for the request (the one _proposal
            turned a digest back into a table from); None (default) reads it
            (_backtest_table).
        days_file (_TableFile | None): Keyword-only. The backtest's latest K
            by days values' file, likewise, for the bar's K by days menu;
            None (default) reads it (_backtest_days).
        models (tuple[ModelEntry, ...]): Keyword-only. The models folder's
            list of trained model files, which the bar's Model menu offers
            and the model section reads its facts from, as the request
            handler read it for the request (the one _proposal turned a
            fingerprint back into a pin from, and controls' check of the
            model used), so the page never reads it a second time.

    Returns:
        str: The HTML page.
    """
    # Each toggle in the "Live settings:" line's words, flagged when it changes
    rows = live_settings_changes(current, settings)
    changes = sum(1 for *_, changed in rows if changed)
    if current is not None:
        title = "Overwrite the live trading defaults?"
    elif outdated is not None:
        title = "Save the live trading defaults again?"
    else:
        title = "Save the first live trading defaults?"
    # The saved table the bar's "Yes" names and the saved model its Model
    # menu marks: a field a link leaves out keeps the saved value
    # (_kept_base), the table and the model included
    base = _kept_base(current, outdated)
    # The dropdown bar: a choice shows this page again proposing it
    parts = [_bar_html(settings, source, names if names is not None else _filter_names(),
                       saved_table=None if base is None else base.category_k,
                       latest=table_file if table_file is not None else _backtest_table(),
                       saved_model=None if base is None else base.model,
                       saved_days=None if base is None else base.k_by_days,
                       latest_days=days_file if days_file is not None else _backtest_days(),
                       current=base, models=models)]
    if banner is not None:
        parts.append(f"<p class=\"banner\">{html.escape(banner)}</p>")
    if controls.model_refusal is not None:
        # The proposal's model may not be saved, traded or dry-run: the three
        # buttons below are placeholders saying so
        parts.append("<p class=\"warn\">" + html.escape(_MODEL_UNUSABLE.format(
            words=live_setting_text("model", settings.model), why=controls.model_refusal))
            + "</p>")
    if controls.attention is not None:
        parts.append(f"<p class=\"banner\">{controls.attention.html}</p>\n"
                     f"<p class=\"note\">{html.escape(_ATTENTION_CLEARS_NOTE)}</p>")
    if outdated is not None:
        parts.append(_outdated_confirm_html(outdated, settings))
    parts.append(_where_html(saving=bool(changes), trading=True))
    if current is not None:
        in_force = html.escape(current.origin)
    elif outdated is not None:
        in_force = ("none — the saved file was saved "
                    f"{html.escape(_outdated_when(outdated))}, and live runs refuse it "
                    "until it is saved again")
    else:
        in_force = "none saved — live runs refuse to start until defaults are saved"
    parts.append(f"<p>Live defaults in force: {in_force}</p>")
    parts.append("<p>New defaults from: "
                 + (html.escape(source) if source else "(no source note)") + "</p>")
    table = ["<table><tr><th>Setting</th><th>Current</th><th>New</th><th></th></tr>"]
    for label, old, new, changed in rows:
        new_cell = f"<b>{html.escape(new)}</b>" if changed else html.escape(new)
        tag = "<span class=\"tag\">changed</span>" if changed else ""
        table.append(f"<tr class=\"{'changed' if changed else 'same'}\" "
                     f"data-setting=\"{html.escape(label)}\"><td>{html.escape(label)}</td>"
                     f"<td>{html.escape(old)}</td><td>{new_cell}</td><td>{tag}</td></tr>")
    table.append("</table>")
    parts.append("".join(table))
    parts.append(f"<p>{changes} of {len(rows)} settings change.</p>")
    # The same warnings a live run on these settings would log
    for warning in live_rule_warnings(settings):
        parts.append(f"<p class=\"warn\">Warning: {html.escape(warning)}.</p>")
    # What a save replaces: the defaults in force or, for a file an older
    # version saved, its values in their new form, which the held pairs were
    # bought and trimmed under
    replaced = current if current is not None else (
        outdated.proposal if outdated is not None else None)
    if replaced is not None:
        # Changes that would sell more of the held pairs with rebalancing on
        for warning in rebalance_change_warnings(replaced, settings):
            parts.append(f"<p class=\"warn\">Warning: {html.escape(warning)}.</p>")
    # Per-category k turned off with the values it held fixed still held, or
    # turned on over a minimum price move, which the table lifts
    for warning in _category_k_warnings(replaced, settings):
        parts.append(f"<p class=\"warn\">Warning: {html.escape(warning)}.</p>")
    # What model mode switches off and lets one trade reach, a change of
    # model, and model mode turned off with the values it held still held
    for warning in _model_warnings(replaced, settings):
        parts.append(f"<p class=\"warn\">Warning: {html.escape(warning)}.</p>")
    # The model the proposal trades with, shown before it is saved or run
    if settings.model is not None:
        parts.append(_model_section_html(settings.model, models))
    # A table the proposal turns on, or puts in place of the saved one, shown
    # whole before it is saved or run
    old_table = None if replaced is None else replaced.category_k
    if settings.category_k is not None and settings.category_k != old_table:
        parts.append(_k_table_html(settings.category_k, old_table))
    # K by days' values beside the set k, whenever the proposal has it on
    if settings.k_by_days is not None:
        parts.append(_days_html(settings.k_by_days,
                                None if replaced is None else replaced.k_by_days,
                                settings.interval_discount))
    if not changes:
        parts.append("<p>These are already the live defaults: Confirm and save writes "
                     "nothing, and Dry run and Confirm and trade run them as they are.</p>")
    parts.append(_notes_html(confirming=True))
    # Confirm and trade saves first only when something changes
    money_line = ("Confirm and trade saves these settings as the live defaults, then runs the "
                  "live bot with them on the production account: it places real orders."
                  if changes else
                  "Confirm and trade runs the live bot with these saved defaults on the "
                  "production account: it places real orders.")
    parts.append(_form_html("/confirm", params, controls, money_line))
    parts.append(_buttons_notes_html())
    # The live dashboard's tab page, when it frames this page, is told the proposal
    return _page(title, "\n".join(parts), scripts=(_CONFIRM_JS, _BAR_JS, _NOTIFY_JS),
                 message={"type": "kalshi-trading",
                          "query": _settings_query(settings, source=source)})


def _saved_html(settings: LiveSettings, *, unchanged: bool = False) -> str:
    """
    Build the page shown after Confirm and save: the live defaults now in force.

    Args:
        settings (LiveSettings): The saved defaults, as read back from the file.
        unchanged (bool): Whether the Confirm and save changed nothing, so
            wrote nothing; the first line then says so. False (default) says
            the file was saved and verified.

    Returns:
        str: The HTML page, linking back to the trading page.
    """
    if unchanged:
        first = ("<p class=\"ok\">Nothing changed: these are already the live defaults, so "
                 "nothing was written.</p>\n"
                 f"<p>Live defaults in force: {html.escape(settings.origin)}</p>")
    else:
        first = (f"<p class=\"ok\">Saved and verified: {html.escape(settings.origin)}. The file "
                 "was read back and every setting matched what was confirmed.</p>")
    parts = [first, _settings_table(settings)]
    # What a live run on these settings will log as a warning
    for warning in live_rule_warnings(settings):
        parts.append(f"<p class=\"warn\">Saved (valid), but note: {html.escape(warning)}.</p>")
    parts += [
        "<p><a href=\"/confirm\">Back to the trading page</a></p>",
        _where_html(saving=False),
        _notes_html(confirming=False),
        "<p>You can close this tab.</p>",
    ]
    return _page("Live trading defaults unchanged" if unchanged else "Live trading defaults saved",
                 "\n".join(parts))


def _message_html(status: int, title: str, text: str) -> str:
    """
    Build a page that reports one outcome: a refusal, an error, or where a redirect goes.

    Args:
        status (int): The HTTP status the page is sent with.
        title (str): The heading.
        text (str): The explanation (escaped here).

    Returns:
        str: The HTML page.
    """
    phrase = HTTPStatus(status).phrase
    body = (f"<p>{html.escape(text)}</p>\n"
            f"<p class=\"note\">HTTP {status} {html.escape(phrase)}</p>")
    return _page(title, body)


def _write_json(path: Path, record: dict) -> None:
    """
    Write a JSON record to a file whole: to a staging file beside it, then renamed over it.

    Args:
        path (Path): The file.
        record (dict): The record.

    Raises:
        OSError: When the staging file cannot be written or renamed (it is
            removed first).
        TypeError, ValueError: When the record cannot be written as JSON.
    """
    staging = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        staging.write_text(json.dumps(record, indent=1), encoding="utf-8")
        os.replace(staging, path)
    except BaseException:
        try:
            staging.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _parse_utc(text) -> datetime | None:
    """
    Read a UTC time as a run's folder and its result record it.

    Args:
        text: The recorded value.

    Returns:
        datetime | None: The time, timezone-aware; None when it is not text
            in _TIME's format.
    """
    if not isinstance(text, str):
        return None
    try:
        return datetime.strptime(text, _TIME).replace(tzinfo=UTC)
    except ValueError:
        return None


def _read_json_file(path: Path):
    """
    Read a JSON file; any failure to read or parse it is a None.

    Args:
        path (Path): The file.

    Returns:
        The parsed value, or None when the file is missing or cannot be read
            or parsed.
    """
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None


def _finite(value) -> float | None:
    """
    Keep a recorded amount only if it is a finite number.

    Args:
        value: The recorded value.

    Returns:
        float | None: The number, or None when it is not a finite int or
            float (a bool is not a number here).
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _text(value) -> str | None:
    """
    Keep a recorded value only if it is text.

    Args:
        value: The recorded value.

    Returns:
        str | None: The value, or None when it is not a str.
    """
    return value if isinstance(value, str) else None


def _int(value) -> int | None:
    """
    Keep a recorded value only if it is an int (a bool is not).

    Args:
        value: The recorded value.

    Returns:
        int | None: The value, or None.
    """
    return value if type(value) is int else None


def _sent(item: dict) -> bool:
    """
    Read whether a pair or a sale in a run result sent an order.

    A run records true for a pair or a sale that sent an order and false for
    one stopped before its first order (reporter.TradeRecord.sent,
    SaleRecord.sent). A result with no sent field (one written by older
    code) reads every pair and sale it lists as sent; a value that is not
    true or false (a damaged file) reads as not sent.

    Args:
        item (dict): The recorded pair or sale.

    Returns:
        bool: True when it records true or has no sent field; False otherwise.
    """
    if "sent" not in item:
        return True
    return item["sent"] is True


def _leg(value) -> dict | None:
    """
    Read one leg of a pair in a run result, each field checked for its type.

    Args:
        value: The recorded leg.

    Returns:
        dict | None: ticker, market, side (str | None), count (int | None)
            and price (float | None); None when the leg is not an object.
    """
    if not isinstance(value, dict):
        return None
    return {"ticker": _text(value.get("ticker")), "market": _text(value.get("market")),
            "side": _text(value.get("side")), "count": _int(value.get("count")),
            "price": _finite(value.get("price"))}


def _sale_leg(value) -> dict | None:
    """
    Read one held market of a sale in a run result, each field checked for its type.

    Args:
        value: The recorded market.

    Returns:
        dict | None: ticker, side, held, sold, price (None if unreadable); None if not an object.
    """
    if not isinstance(value, dict):
        return None
    return {"ticker": _text(value.get("ticker")), "side": _text(value.get("side")),
            "held": _int(value.get("held")), "sold": _int(value.get("sold")),
            "price": _finite(value.get("price"))}


def _sale(value) -> dict | None:
    """
    Read one sale in a run result, each field checked for its type.

    Args:
        value: The recorded sale.

    Returns:
        dict | None: title, status ("unknown" if unreadable), error, profit, kind
            (None if not recorded: a take-profit sale), legs (the readable
            ones, each _sale_leg) and sent (_sent: whether a sale order went
            out); None if not an object.
    """
    if not isinstance(value, dict):
        return None
    legs = value.get("legs") if isinstance(value.get("legs"), list) else []
    return {"title": _text(value.get("title")),
            "status": _text(value.get("status")) or "unknown",
            "error": _text(value.get("error")),
            "profit": _finite(value.get("profit")),
            "kind": _text(value.get("kind")),
            "legs": [leg for leg in (_sale_leg(item) for item in legs) if leg is not None],
            "sent": _sent(value)}


def _read_result(folder: Path) -> _Result:
    """
    Read the result file in a run's folder; see _read_result_file.

    Args:
        folder (Path): The run's folder.

    Returns:
        _Result: As _read_result_file returns.
    """
    return _read_result_file(folder / _RESULT_NAME)


def _read_result_file(path: Path) -> _Result:
    """
    Read a run's result file strictly: the record's type-checked fields, or why there are none.

    The file must be a JSON object in config.LIVE_RUN_RESULT_FORMAT, with a
    bool dry_run and an int or null exit_code; otherwise it is "unreadable".
    Every other field is kept only when it has its type (a pair's fields
    too), so a hand-edited or damaged file never breaks a page.
    A sale's fields are read the same way; a result with no list of sales has none.
    Each pair's and sale's sent says whether it sent an order (_sent: a
    result with no sent field, one written by older code, reads as sent; a
    value that is not true or false reads as not sent).

    Args:
        path (Path): The result file.

    Returns:
        _Result: state "missing" (no file), "unreadable", or "ok" with the record.
    """
    try:
        present = path.exists()
    except OSError:
        present = True
    if not present:
        return _Result("missing", {})
    raw = _read_json_file(path)
    if (not isinstance(raw, dict) or raw.get("format") != LIVE_RUN_RESULT_FORMAT
            or not isinstance(raw.get("dry_run"), bool)
            or not (raw.get("exit_code") is None or type(raw.get("exit_code")) is int)):
        return _Result("unreadable", {})
    trades = []
    listed = raw.get("trades") if isinstance(raw.get("trades"), list) else []
    for trade in listed:
        if not isinstance(trade, dict):
            continue
        trades.append({"status": _text(trade.get("status")) or "unknown",
                       "error": _text(trade.get("error")),
                       "pair_type": _text(trade.get("pair_type")),
                       "a": _leg(trade.get("a")), "b": _leg(trade.get("b")),
                       "cost_with_fees": _finite(trade.get("cost_with_fees")),
                       "profit_if_won": _finite(trade.get("profit_if_won")),
                       "adds_to_held": _finite(trade.get("adds_to_held")),
                       "category": _text(trade.get("category")),
                       "tag": _text(trade.get("tag")),
                       "sent": _sent(trade)})
    listed = raw.get("sales") if isinstance(raw.get("sales"), list) else []
    sales = [sale for sale in (_sale(item) for item in listed) if sale is not None]
    warnings = raw.get("warnings") if isinstance(raw.get("warnings"), list) else []
    dropped = _int(raw.get("warnings_dropped"))
    return _Result("ok", {
        "dry_run": raw["dry_run"],
        "exit_code": raw["exit_code"],
        "finished_at": _parse_utc(raw.get("finished_at")),
        "message": _text(raw.get("message")) or "",
        "error": _text(raw.get("error")),
        "submission_started": raw.get("submission_started") is True,
        "balance_before": _finite(raw.get("balance_before")),
        "balance_after": _finite(raw.get("balance_after")),
        "portfolio_value_before": _finite(raw.get("portfolio_value_before")),
        "trades": trades,
        "sales": sales,
        "cash_after_sales": _finite(raw.get("cash_after_sales")),
        "warnings": [line for line in warnings if isinstance(line, str)],
        "warnings_dropped": dropped if dropped is not None and dropped > 0 else 0,
    })


def _run_alive(folder: Path) -> bool:
    """
    Tell whether a run is still going, from the lock its process holds on its output.log.

    The server locks output.log before it starts the run, and the run's
    process inherits that lock through its output, so the lock is held
    exactly as long as the process lives, however it ends, and across a
    restart of the server.

    Args:
        folder (Path): The run's folder.

    Returns:
        bool: True when output.log is locked by another open of it (the run's
            process); False when it is free, missing or cannot be opened.
    """
    try:
        fd = os.open(folder / _OUTPUT_NAME, os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)  # closed once on every path, which also drops the shared lock


def _log_tail(folder: Path) -> list[str]:
    """
    Read the last lines of a run's output.log, reading only the end of the file.

    Args:
        folder (Path): The run's folder.

    Returns:
        list[str]: At most DEFAULTS_SERVER_RUN_LOG_TAIL_LINES lines, from the
            last DEFAULTS_SERVER_RUN_LOG_TAIL_BYTES bytes (a first line cut by
            that limit is left out); [] when the file cannot be read.
    """
    try:
        with (folder / _OUTPUT_NAME).open("rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            start = max(0, size - DEFAULTS_SERVER_RUN_LOG_TAIL_BYTES)
            handle.seek(start)
            data = handle.read(DEFAULTS_SERVER_RUN_LOG_TAIL_BYTES)
    except OSError:
        return []
    lines = data.decode("utf-8", errors="replace").splitlines()
    if start > 0 and lines:
        lines = lines[1:]
    return lines[-DEFAULTS_SERVER_RUN_LOG_TAIL_LINES:]


def _error_line(lines: list[str]) -> str | None:
    """
    Find the last "…: error: …" line a run printed (its argument parser's refusal).

    Args:
        lines (list[str]): The end of the run's output.

    Returns:
        str | None: The line, or None when there is none.
    """
    for line in reversed(lines):
        if ": error: " in line:
            return line
    return None


def _refused_to_start(lines: list[str]) -> bool:
    """
    Tell from its output whether a run stopped at its argument parser (exit 2, before logging).

    The parser prints its "usage:" line, then "<prog>: error: <why>" as the
    last thing the run prints; a run that logged anything after would not end
    on that line.

    Args:
        lines (list[str]): The end of the run's output.

    Returns:
        bool: True when a line starts with "usage: " and the last non-empty
            line is an error line.
    """
    printed = [line for line in lines if line.strip()]
    return (bool(printed) and ": error: " in printed[-1]
            and any(line.startswith("usage: ") for line in printed))


def _runs_on_disk() -> list[Path]:
    """
    List the run folders under config.LIVE_RUNS_DIR, newest first.

    Returns:
        list[Path]: Every folder named like a run's (its UTC start time, then
            its id), sorted by name, newest first; [] when the folder is
            missing or cannot be read.
    """
    try:
        folders = [p for p in config.LIVE_RUNS_DIR.iterdir()
                   if _RUN_FOLDER.fullmatch(p.name) and p.is_dir()]
    except OSError:
        return []
    return sorted(folders, key=lambda p: p.name, reverse=True)


def _load_run(folder: Path) -> _Run:
    """
    Describe a run from its folder alone (one another server started, or this one before a restart).

    Its run.json says what it is; a run.json that cannot be read makes it a
    real-money run of unknown settings, so its page errs toward checking
    positions.

    Args:
        folder (Path): The run's folder.

    Returns:
        _Run: The run, with no process.
    """
    record = _read_json_file(folder / _RUN_NAME)
    record = record if isinstance(record, dict) else {}
    match = _RUN_FOLDER.fullmatch(folder.name)
    started = _parse_utc(record.get("started_at"))
    if started is None and match is not None:
        # The folder's name starts with the run's UTC start time
        try:
            started = datetime.strptime(folder.name[:16], _FOLDER_TIME).replace(tzinfo=UTC)
        except ValueError:
            started = None
    return _Run(
        run_id=match.group(1) if match else folder.name,
        folder=folder, process=None,
        dry_run=record.get("dry_run") is True,
        settings_text=_text(record.get("settings")) or "not recorded",
        started_at=started,
        saved_note=_text(record.get("saved_note")) or "",
        pid=_int(record.get("pid")),
        start_error=_text(record.get("start_error")),
    )


def _output_time(folder: Path) -> datetime | None:
    """
    Tell when a run last printed anything: its output.log's modification time.

    Args:
        folder (Path): The run's folder.

    Returns:
        datetime | None: The time, in UTC; None when the file cannot be read.
    """
    try:
        return datetime.fromtimestamp((folder / _OUTPUT_NAME).stat().st_mtime, UTC)
    except (OSError, OverflowError, ValueError):
        return None


def _exit_verdict(code: int | None) -> tuple[str, str] | None:
    """
    Say what a finished real-money run's exit code tells about the account.

    Args:
        code (int | None): The exit code; None when none was recorded (a run
            stopped at a time limit, one that could not be started, or a
            damaged record).

    Returns:
        tuple[str, str] | None: (verdict, how it ended in words): "attention"
            for EXIT_TRADES_NEED_ATTENTION, "clean" for _CLEAN_EXITS, and
            "unclean" for anything else (no code, a signal, an error, a code
            no run of main.py returns); None for _NO_ORDER_EXITS, a run that
            stopped before it could send an order.
    """
    if code in _NO_ORDER_EXITS:
        return None
    if code == EXIT_TRADES_NEED_ATTENTION:
        return "attention", f"exit {code}"
    if code in _CLEAN_EXITS:
        return "clean", f"exit {code}"
    if code is None:
        return "unclean", "no exit code was recorded"
    if code < 0:
        return "unclean", f"stopped by a signal (exit {code})"
    return "unclean", f"exit {code}"


def _result_verdict(result: _Result, code: int | None) -> tuple[str, str] | None:
    """
    Say what a finished real-money run's result and exit code tell about the account.

    The one judgement both kinds of run share, for the attention warning: a
    run this server started (_folder_last_run) and a run the scheduler
    started (_scheduled_record_last_run). Each caller first leaves out what
    only it can tell apart (a dry run and a run still going; for a run this
    server started, also one that never started). Then a pair (or a sale) left for a person, or exit
    EXIT_TRADES_NEED_ATTENTION, is "attention"; a run with no readable
    result, stopped by a signal, stopped by an error while or after sending
    orders, or ended with any other code but a clean one, is "unclean"; a
    clean exit (_CLEAN_EXITS) of a run with at least one pair or sale that
    sent an order (its sent, _sent) is "clean". A run that stopped before it
    could send an order (_NO_ORDER_EXITS, or an error before its first
    order), and a clean run none of whose pairs or sales sent an order, say
    nothing about the account, so they neither raise the warning nor clear
    it. That clean run is most hourly runs, which find no pair, and also one
    that lists pairs or sales but stopped each before its first order (a
    position it could not read, an add-on that no longer matched its held
    pair, a held market that no longer held what a sale was planned on). A
    result with no sent field (one written by older code) reads every pair
    and sale it lists as sent; a value that is not true or false (a damaged
    file) reads as not sent (_sent).

    Args:
        result (_Result): The run's result file, as _read_result_file read it.
        code (int | None): The exit code to judge it by: its process's own
            when that is known (it wins over the result's, as on the run
            page), else the one its result records; None when neither is.

    Returns:
        tuple[str, str] | None: (verdict, how it ended in words), or None when
            the run sent no order: it stopped before it could, or it ended
            cleanly with no pair or sale that sent one.
    """
    record = result.record
    trades = record.get("trades", [])
    sale_attention = any(s["status"] in _SALE_ATTENTION_STATUSES
                         for s in record.get("sales", []))
    if (any(t["status"] in _ATTENTION_STATUSES for t in trades) or sale_attention
            or code == EXIT_TRADES_NEED_ATTENTION):
        return ("attention", f"exit {code}" if code == EXIT_TRADES_NEED_ATTENTION
                else "a sale was left for a person to check" if sale_attention
                else "a pair was left for a person to check")
    if result.state != "ok":
        if code in _NO_ORDER_EXITS:
            return None  # its exit code says it stopped before it could send an order
        why = ("its result could not be read" if result.state == "unreadable"
               else "it wrote no result")
        return ("unclean", why if code is None else f"{why}, exit {code}")
    if code is not None and code < 0:
        return _exit_verdict(code)
    if record["submission_started"] and not trades and record["error"] is not None:
        return ("unclean", "it stopped while sending orders")
    if code in (None, _ERROR_EXIT) and not record["submission_started"]:
        return None  # an error before its first order: nothing was sent
    if code is None:
        return ("unclean", "an error stopped it after it began sending orders")
    # None for a code that says it stopped before it could send an order
    verdict = _exit_verdict(code)
    if (verdict is not None and verdict[0] == "clean"
            and not any(item["sent"] for item in (*trades, *record.get("sales", [])))):
        # A clean run none of whose pairs or sales sent an order says nothing,
        # however many it lists
        return None
    return verdict


def _folder_last_run(folder: Path, process: subprocess.Popen | None) -> _LastRun | None:
    """
    Read what one run folder tells about the account, for the attention warning.

    It follows the run page's own summary (_outcome). Left out: a dry run, a
    run still going, one that could not be started, and one its argument
    parser refused. The rest is judged by _result_verdict, which also leaves
    out a run that stopped before it could send an order.

    Args:
        folder (Path): The run's folder (named like a run's).
        process (subprocess.Popen | None): Its process, when this server
            started it; its exit code wins over the result's, as on the run page.

    Returns:
        _LastRun | None: What it tells, or None when it is left out (or has
            no time to place it among the others).
    """
    code = None if process is None else process.poll()
    if process is not None and code is None:
        return None  # still going
    result = _read_result(folder)
    record = result.record
    run = _load_run(folder)
    if run.start_error is not None:
        return None  # nothing ran
    if result.state == "ok":
        if record["dry_run"]:
            return None
        if process is None:
            code = record["exit_code"]
    elif run.dry_run:
        return None
    elif process is None and result.state == "missing" and _run_alive(folder):
        return None  # still going: its process still holds output.log
    refused = (code == _USAGE_EXIT
               or (process is None and code is None and _refused_to_start(_log_tail(folder))))
    if result.state == "missing" and refused:
        return None  # its argument parser refused it before it logged anything
    verdict = _result_verdict(result, code)
    if verdict is None:
        return None  # it stopped before it could send an order
    finished = record.get("finished_at") or _output_time(folder) or run.started_at
    if finished is None:
        return None
    when = f"{finished.astimezone(UTC):%Y-%m-%d %H:%M} UTC"
    run_id = run.run_id
    return _LastRun(finished, verdict[0], verdict[1], f"run {run_id} of {when}",
                    f"<a href=\"/runs/{html.escape(run_id)}\">run {html.escape(run_id)}</a> "
                    f"of {html.escape(when)}")


def _scheduled_record_paths() -> list[Path]:
    """
    List the scheduler's run records, newest first.

    The scheduler writes one record per run it starts into
    config.PROJECT_ROOT / SCHEDULED_RUNS_DIRNAME, named like _SCHEDULED_RECORD
    (the run's UTC start time, then 8 hex digits), so sorting the names sorts
    the runs by when they started. The run's result file beside each record
    (<name>.result.json) is not listed.

    Returns:
        list[Path]: The records, newest first.

    Raises:
        OSError: When the folder cannot be listed (FileNotFoundError when it
            does not exist); each caller decides what that means.
    """
    folder = config.PROJECT_ROOT / SCHEDULED_RUNS_DIRNAME
    return sorted((p for p in folder.iterdir() if _SCHEDULED_RECORD.fullmatch(p.name)),
                  key=lambda p: p.name, reverse=True)


def _scheduled_when(started: datetime) -> tuple[str, str]:
    """
    Say when a scheduled run started, as its row on the Scheduler tab says it.

    The Scheduler tab's table and the attention warning both name a scheduled
    run this way when its record's start time can be read, so the warning
    names the same row a person looks for.

    Args:
        started (datetime): When it started, timezone-aware.

    Returns:
        tuple[str, str]: Its date and its time in config.SCHEDULER_RUN_TIMES'
            zone, e.g. ("Mon Dec 14, 2026", "3:00 PM").
    """
    # The zone the scheduler's run times are set in, so a run reads as the hour it was due
    local = started.astimezone(SCHEDULER_RUN_TIMES.zone())
    return (f"{local:%a %b} {local.day}, {local.year}",
            f"{local.hour % 12 or 12}:{local:%M %p}")


def _scheduled_record(path: Path) -> dict:
    """
    Read one scheduled run's record, as the scheduler wrote it.

    Args:
        path (Path): The record, a file named like _SCHEDULED_RECORD.

    Returns:
        dict: Its contents; an empty dict when it cannot be read or is not a
            JSON object.
    """
    record = _read_json_file(path)
    return record if isinstance(record, dict) else {}


def _scheduled_started(path: Path, record: dict) -> datetime | None:
    """
    Tell when a scheduled run started: its record's start time, else the one its name starts with.

    Args:
        path (Path): The record, a file named like _SCHEDULED_RECORD.
        record (dict): Its contents (_scheduled_record).

    Returns:
        datetime | None: The start, in UTC; None when neither can be read.
    """
    started = _parse_utc(record.get("started_at"))
    if started is not None:
        return started
    # The record's name starts with the run's UTC start time
    try:
        return datetime.strptime(path.name[:16], _FOLDER_TIME).replace(tzinfo=UTC)
    except ValueError:
        return None


def _now() -> datetime:
    """
    Tell the time now, in UTC, for the attention warning's time limit on a run still going.

    One place reads the clock for it, so the tests can set it.

    Returns:
        datetime: The time now, timezone-aware.
    """
    return datetime.now(UTC)


def _scheduler_since() -> datetime | None:
    """
    Tell since when a scheduler of this checkout has been running, for the attention warning.

    A scheduler holds the machine's scheduler lock for as long as it runs,
    this server's own included, and records in the lock file which checkout
    it runs from and when it took the lock (run_lock). Only a scheduler of
    this checkout, running since before a run started, can still be running
    that run; any other answer makes the newest scheduled run with no end
    count as ended, which can only raise the warning, never hide it.

    Returns:
        datetime | None: When it took the lock, in UTC; None when no
            scheduler holds the lock, the one that does runs from another
            checkout, or its record cannot be read.
    """
    # Whether any scheduler holds the machine's scheduler lock now (True when
    # it cannot tell, which the checks below then narrow)
    if not run_lock.scheduler_held():
        return None
    # Which checkout holds it and since when, as the holder wrote on taking it
    holder = run_lock.scheduler_holder()
    if holder.checkout != str(config.PROJECT_ROOT):
        return None
    return _parse_utc(holder.started_at)


def _scheduled_record_last_run(path: Path, *,
                               scheduler_since: datetime | None) -> _LastRun | None:
    """
    Read what one scheduled run tells about the account, for the attention warning.

    The scheduler writes the run's record (path) when it starts the run and
    again when the run ends: with its exit code, or with an error text and
    no code when it stopped the run at its time limit or could not start it.
    The run itself (main.py) writes its result file beside the record
    (<name>.result.json) just before it exits. A recorded end is any finish
    time the scheduler wrote, even one that cannot be read, as the Scheduler
    tab reads it. Left out: a dry run, and a run still going: one with
    neither a recorded end nor a readable result while a scheduler of this
    checkout runs that was already running when the run started, and that
    started no longer ago than SCHEDULER_JOB_TIMEOUT_SECONDS, the time limit
    at which the scheduler stops a run and records its end. A run with
    neither that is not still going ended without the scheduler recording
    its end (its daemon was stopped, or the computer shut down, mid-run;
    a run whose daemon alone was stopped may go on and write its result
    later, which then decides), so it is "unclean". Every other run is judged
    as a run this server started is (_result_verdict), by the exit code the
    scheduler recorded, else the one its result records; a run with no
    readable result adds the scheduler's error text, if any, to how it
    ended. The run is named by its start, as its Scheduler tab row names it,
    with the file its result (or, with no result, its record) is in.

    Args:
        path (Path): The record, a file named like _SCHEDULED_RECORD.
        scheduler_since (datetime | None): Keyword-only. When the scheduler
            of this checkout running now took its lock (_scheduler_since),
            for the newest record only; None for every other record, and
            when no scheduler of this checkout runs.

    Returns:
        _LastRun | None: What it tells, or None when it is left out (or has
            no time to place it among the others).
    """
    record = _scheduled_record(path)
    result_path = path.with_suffix(".result.json")
    result = _read_result_file(result_path)
    if result.state == "ok" and result.record["dry_run"]:
        return None  # a dry run sends no order
    started = _scheduled_started(path, record)
    # Any finish the scheduler wrote, even one whose time cannot be read, means
    # the run has ended, as the Scheduler tab reads it
    ended = record.get("finished_at") is not None
    if result.state != "ok" and not ended:
        if (scheduler_since is not None and started is not None
                and started >= scheduler_since
                and _now() - started <= timedelta(seconds=SCHEDULER_JOB_TIMEOUT_SECONDS)):
            return None  # still going: it neither raises the warning nor clears it
        verdict = ("unclean", "it ended without a recorded end or result"
                   if result.state == "missing"
                   else "it ended without a recorded end, and its result could not be read")
    else:
        # The exit code the scheduler saw wins over the one the result records
        code = _int(record.get("exit_code")) if ended else None
        if code is None and result.state == "ok":
            code = result.record["exit_code"]
        verdict = _result_verdict(result, code)
        if verdict is None:
            return None  # it stopped before it could send an order
        error = _text(record.get("error"))
        if result.state != "ok" and error:
            verdict = (verdict[0], f"{verdict[1]}: {error}")
    finished = (_parse_utc(record.get("finished_at"))
                or (result.record["finished_at"] if result.state == "ok" else None)
                or started)
    if finished is None:
        return None
    if started is None:
        name = "the scheduled run"
    else:
        date_text, time_text = _scheduled_when(started)
        name = f"the scheduled run of {date_text}, {time_text} {SCHEDULER_RUN_TIMES.timezone}"
    # A scheduled run has no run page: the Scheduler tab lists what it did
    # (its newest DEFAULTS_SERVER_SCHEDULED_ROWS runs), its result file keeps
    # it however many runs follow, and its log lines, a disproof CRITICAL
    # included, are in kalshi_arb.log
    kept = path if result.state == "missing" else result_path
    where = (f"{name}, on the Scheduler tab, in {SCHEDULED_RUNS_DIRNAME}/{kept.name} "
             "and in kalshi_arb.log")
    return _LastRun(finished, verdict[0], verdict[1], where, html.escape(where))


def _scheduled_last_run(*, scheduler_since: datetime | None) -> _LastRun | None:
    """
    Read what the scheduler's newest run that says anything tells about the account.

    The runs are read from their records, newest first
    (_scheduled_record_last_run), and the first one that is not left out
    decides: a dry run, a run still going, a run that stopped before it
    could send an order and a clean run none of whose pairs or sales sent an
    order are passed over, so an older run that needed
    attention stays in force until a later run says something about the
    account. Only the newest record can be a run still going (the scheduler
    runs one at a time). The scheduler's state file is read instead when the
    records folder holds no record at all (_state_file_last_run), and beside
    them only to raise the warning, when the records do not, for the last run
    the scheduler started (_state_file_raise).

    Args:
        scheduler_since (datetime | None): Keyword-only. When the scheduler
            of this checkout running now took its lock (_scheduler_since);
            None when none runs.

    Returns:
        _LastRun | None: What it tells, or None when no scheduled run says
            anything about the account.

    Raises:
        OSError: When the records folder exists but cannot be listed; the
            attention warning then fails closed.
    """
    try:
        paths = _scheduled_record_paths()
    except FileNotFoundError:
        paths = []  # no folder: the scheduler has recorded no run here
    if not paths:
        return _state_file_last_run()
    decided = None
    for index, path in enumerate(paths):
        decided = _scheduled_record_last_run(
            path, scheduler_since=scheduler_since if index == 0 else None)
        if decided is not None:
            break
    if decided is not None and decided.verdict != "clean":
        return decided  # the records raise it, naming the run's own record
    # The last run the scheduler started, when the state file alone shows it
    # raises the warning (no record of its own, or one sorted out of order)
    return _state_file_raise(paths[0]) or decided


def _state_file_started() -> datetime | None:
    """
    Tell when the run the scheduler's state file describes started.

    The scheduler stamps the state file with a run's start (naive local
    time) as it claims the run's slot, before it writes the run's record.

    Returns:
        datetime | None: The start, timezone-aware; None when the file or
            its start time cannot be read.
    """
    state = _read_json_file(config.PROJECT_ROOT / SCHEDULER_STATE_FILENAME)
    if not isinstance(state, dict) or not isinstance(state.get("started_at"), str):
        return None
    try:
        # A naive time is read in this computer's own zone, as it was written
        return datetime.fromisoformat(state["started_at"]).astimezone()
    except (ValueError, OverflowError, OSError):
        return None


def _state_file_raise(newest: Path) -> _LastRun | None:
    """
    Read the scheduler's last run from its state file, when that alone shows it raises the warning.

    The scheduler stamps its state file with each run's start as it claims
    the run's slot, before it writes the run's record, and with the run's
    exit code when it ends, so the state file always describes the last run
    the scheduler started. That run may have no record (the scheduler only
    logs a record it cannot write), or its record may sort before older ones
    (records are named by the computer's clock, which can be set back). So
    it raises the warning: when it needed attention (exit
    EXIT_TRADES_NEED_ATTENTION, which its record, when it has one, says
    too); and when it ended without a clean result and started at least a
    second after the newest record (whose own run starts less than a second
    after it in the state file, as the record's start is written to the
    whole second), so it has no record. A clean run, or one that sent no
    order, is never taken from the state file, so a state file misread (a
    naive local time read after this computer's zone changed) can raise the
    warning, never hide it.

    Args:
        newest (Path): The newest scheduled run's record.

    Returns:
        _LastRun | None: The state file's run, when it raises the warning as
            above; otherwise None.
    """
    last = _state_file_last_run()
    if last is None or last.verdict == "clean":
        return None
    if last.verdict == "attention":
        return last
    claimed = _state_file_started()
    started = _scheduled_started(newest, _scheduled_record(newest))
    if claimed is None or started is None or claimed - started < timedelta(seconds=1):
        return None
    return last


def _state_file_last_run() -> _LastRun | None:
    """
    Read what the scheduler's state file says about its last run.

    Read when the scheduler's records folder (SCHEDULED_RUNS_DIRNAME) holds
    no record (a checkout whose scheduler keeps no record per run and writes
    no result file for it, so its one state file is all there is), and for a
    last run the scheduler started that raises the warning (_state_file_raise).
    The scheduler writes config.PROJECT_ROOT / SCHEDULER_STATE_FILENAME in
    naive local time. A run it has not finished, one whose finish time cannot
    be read, one that stopped before it could send an order (_NO_ORDER_EXITS),
    and one that ended cleanly (the state file cannot show whether it sent
    an order, which a run needs to clear the warning) are left out; a
    finished run with no readable exit code
    (stopped at the scheduler's time limit, not started, or a damaged record)
    is "unclean".
    The run is named with its local finish time and kalshi_arb.log, where
    its result is.

    Returns:
        _LastRun | None: What it tells, or None when it is left out.
    """
    state = _read_json_file(config.PROJECT_ROOT / SCHEDULER_STATE_FILENAME)
    if not isinstance(state, dict) or not isinstance(state.get("finished_at"), str):
        return None
    try:
        finished = datetime.fromisoformat(state["finished_at"]).astimezone()
    except (ValueError, OverflowError, OSError):
        return None
    code = _int(state.get("exit_code"))
    verdict = _exit_verdict(code)
    if verdict is None or verdict[0] == "clean":
        # A clean exit alone cannot show the run sent an order or a sale,
        # which a run needs to clear the warning (_result_verdict)
        return None
    why = verdict[1] if code is not None else (
        "the scheduler recorded no exit code: it was stopped at its time limit, could not "
        "be started, or its record is damaged")
    # The state file points at no result file, and a scheduled run has no run
    # page; its result, a disproof CRITICAL included, is in the log main.py writes
    when = f"the scheduled run of {finished:%Y-%m-%d %H:%M}, logged in kalshi_arb.log"
    return _LastRun(finished, verdict[0], why, when, html.escape(when))


def _duration_text(seconds: float) -> str:
    """
    Say a duration in whole hours, minutes and seconds.

    Args:
        seconds (float): The duration.

    Returns:
        str: e.g. "1 h 02 min", "3 min 07 s" or "12 s".
    """
    whole = max(0, int(seconds))
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours} h {minutes:02d} min"
    if minutes:
        return f"{minutes} min {secs:02d} s"
    return f"{secs} s"


def _hang_limit_text() -> str:
    """
    Say how long a run may take before a page calls it possibly hung.

    Returns:
        str: SCHEDULER_JOB_TIMEOUT_SECONDS in words, e.g. "4 h 00 min".
    """
    return _duration_text(SCHEDULER_JOB_TIMEOUT_SECONDS)


def _money(value: float | None) -> str:
    """
    Say an amount in dollars.

    Args:
        value (float | None): The amount; None when not known.

    Returns:
        str: e.g. "$12.30", or "—".
    """
    return "—" if value is None else f"${value:,.2f}"


def _leg_text(leg: dict | None) -> str:
    """
    Say what one leg of a pair bought, as "30 × YES @ 0.2100".

    Args:
        leg (dict | None): The leg (_leg).

    Returns:
        str: The count, side and price, "?" for any not recorded; "—" for no leg.
    """
    if leg is None:
        return "—"
    count = "?" if leg["count"] is None else str(leg["count"])
    side = "?" if leg["side"] is None else leg["side"].upper()
    price = "?" if leg["price"] is None else f"{leg['price']:.4f}"
    return f"{count} × {side} @ {price}"


def _market_text(leg: dict | None) -> str:
    """
    Name one leg's market, with its ticker.

    Args:
        leg (dict | None): The leg (_leg).

    Returns:
        str: "<market> (<ticker>)", whichever of the two is recorded, or "—".
    """
    if leg is None:
        return "—"
    names = [name for name in (leg["market"], leg["ticker"] and f"({leg['ticker']})") if name]
    return " ".join(names) or "—"


def _category_text(trade: dict) -> str:
    """
    Name the Kalshi category and tag a pair is filed under, written as a filter ties a tag.

    Args:
        trade (dict): One pair of a run result (_read_result).

    Returns:
        str: "Sports · Basketball"; the category alone when no tag is
            recorded; "—" when the result records no category (the run had no
            copy of Kalshi's /series listing, or could not file the pair).
    """
    if not trade["category"]:
        return "—"
    if not trade["tag"]:
        return trade["category"]
    return f"{trade['category']}{TAG_SCOPE_SEPARATOR}{trade['tag']}"


def _trades_html(trades: list[dict]) -> str:
    """
    Show a run's pairs as tables: needs attention, completed, would have traded, not completed.

    Each pair shows the Kalshi category and tag its market A's series is filed
    under. A pair's Note is the trader's error, if any, followed by "(adds to N
    held)" for a trade that added to a pair the account already held.

    Args:
        trades (list[dict]): The run result's pairs (_read_result).

    Returns:
        str: The tables' HTML, one per group that has a pair; "" when there are none.
    """
    grouped: list[tuple[str, list[dict]]] = []
    placed = set()
    for label, statuses in _TRADE_GROUPS:
        rows = [t for t in trades if t["status"] in statuses]
        placed |= {id(t) for t in rows}
        grouped.append((label, rows))
    grouped.append(("Not completed", [t for t in trades if id(t) not in placed]))
    parts = []
    head = ("<tr><th>Status</th><th>Type</th><th>Category</th><th>Market A</th><th>Leg A</th>"
            "<th>Market B</th><th>Leg B</th><th>Cost incl. fees</th><th>Profit if won</th>"
            "<th>Note</th></tr>")
    for label, rows in grouped:
        if not rows:
            continue
        body = []
        for t in rows:
            # A trade that added to a held pair says how much was held there
            note = " ".join(part for part in (
                t["error"] or "",
                f"(adds to {count_text(t['adds_to_held'])} held)"
                if (t["adds_to_held"] or 0) > 0 else "",
            ) if part)
            cells = (t["status"], t["pair_type"] or "—", _category_text(t),
                     _market_text(t["a"]), _leg_text(t["a"]), _market_text(t["b"]),
                     _leg_text(t["b"]), _money(t["cost_with_fees"]),
                     _money(t["profit_if_won"]), note)
            body.append("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in cells) + "</tr>")
        parts.append(f"<h2>{html.escape(label)}</h2>\n<table>{head}{''.join(body)}</table>")
    return "\n".join(parts)


def _sold_text(leg: dict) -> str:
    """
    Say what one held market of a sale sold, as "30 of 30 YES on KX-A".

    Args:
        leg (dict): The market (_sale_leg).

    Returns:
        str: That text, with "?" for anything not recorded.
    """
    sold = "?" if leg["sold"] is None else str(leg["sold"])
    held = "?" if leg["held"] is None else str(leg["held"])
    side = "?" if leg["side"] is None else leg["side"].upper()
    return f"{sold} of {held} {side} on {leg['ticker'] or '?'}"


def _only_trims(sales: list[dict]) -> bool:
    """
    Say whether a run's sales are all Kelly trims.

    Args:
        sales (list[dict]): Sales of a run result (_sale).

    Returns:
        bool: True when there is at least one sale and every one is a Kelly trim.
    """
    return bool(sales) and all(s["kind"] == SALE_KIND_KELLY_TRIM for s in sales)


def _sales_html(sales: list[dict], cash_after: float | None, *, dry_run: bool) -> str:
    """
    Show a run's sales as one short table, with the cash they left.

    A Kelly trim's Position cell is marked "(Kelly trim)"; each Sold cell
    reads what sold of what each market held.

    Args:
        sales (list[dict]): The run result's sales (_sale).
        cash_after (float | None): The cash after the sales, in dollars, or None.
        dry_run (bool): Keyword-only. A dry run's cash after the sales is an estimate.

    Returns:
        str: The table's HTML; "" when there are no sales.
    """
    if not sales:
        return ""
    head = "<tr><th>Position</th><th>Status</th><th>Sold</th><th>Profit</th></tr>"
    body = []
    for sale in sales:
        status = _SALE_STATUS_WORDS.get(sale["status"], sale["status"])
        sold = ", ".join(_sold_text(leg) for leg in sale["legs"]) or "—"
        if sale["error"]:
            sold += f" ({sale['error']})"
        profit = (_money(sale["profit"]) if sale["status"] in ("sold", "simulated")
                  else "—")
        position = (sale["title"] or "—") + (
            _KELLY_TRIM_MARK if sale["kind"] == SALE_KIND_KELLY_TRIM else "")
        cells = (position, status, sold, profit)
        body.append("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in cells) + "</tr>")
    parts = [f"<h2>Sales</h2>\n<table>{head}{''.join(body)}</table>",
             f"<p class=\"note\">{html.escape(_SALE_PROFIT_NOTE)}</p>"]
    if cash_after is not None:
        parts.append(f"<p>Cash after the sales {_money(cash_after)}"
                     + (" (estimated: nothing was sent)" if dry_run else "") + "</p>")
    return "\n".join(parts)


def _outcome(run: _Run, exit_code: int | None, result: _Result, lines: list[str]) -> _Outcome:
    """
    Sum up a run that has ended: the first rule of the run page's table that applies.

    Args:
        run (_Run): The run.
        exit_code (int | None): Its exit code: the one its process returned
            (negative for a signal), or its result's for a run read from disk;
            None when not known.
        result (_Result): Its result file, as read.
        lines (list[str]): The end of its output.

    Returns:
        _Outcome: The headline, its style and the paragraphs under it.
    """
    record = result.record
    trades = record.get("trades", [])
    executed = [t for t in trades if t["status"] == "executed"]
    error_line = _error_line(lines)
    real_money = not run.dry_run
    if run.start_error is not None:
        return _Outcome("The run could not be started", "warn",
                        f"<p>{html.escape(run.start_error)}. Nothing ran and no order was "
                        "sent.</p>")
    # 0: a usage error (exit 2) writes no result: the run never started
    refused = (exit_code == _USAGE_EXIT or (exit_code is None and run.process is None
                                  and _refused_to_start(lines)))
    if result.state == "missing" and refused:
        return _Outcome("The run refused to start", "warn",
                        f"<p>{html.escape(error_line or 'No reason was printed.')}</p>"
                        "<p>Nothing was sent.</p>")
    # 1: a pair, a sale or a collateral transfer needs a person
    if (any(t["status"] in _ATTENTION_STATUSES for t in trades)
            or any(s["status"] in _SALE_ATTENTION_STATUSES for s in record.get("sales", []))
            or exit_code == EXIT_TRADES_NEED_ATTENTION):
        return _Outcome("Trades, sales or transfers need your attention", "banner",
                        "<p>Check these positions, and each shard's cash, in the Kalshi "
                        "UI. Do not start another "
                        "real-money run — from this page, the dashboard, a terminal or the "
                        "scheduler — until this is understood.</p>"
                        + (f"<p>{html.escape(record['message'])}</p>"
                           if record.get("message") else ""))
    # 2: no readable result (a kill signal, a crash before logging), or a
    # real-money run stopped while sending orders
    stopped_sending = (result.state == "ok" and real_money and record["submission_started"]
                       and not trades and record["error"] is not None)
    if result.state != "ok" or (exit_code is not None and exit_code < 0) or stopped_sending:
        if stopped_sending:
            headline = "The run stopped while sending orders"
            detail = f"<p>{html.escape(record['error'])}</p>"
        else:
            headline = ("The run's result could not be read" if result.state == "unreadable"
                        else "The run ended without writing a result")
            detail = (f"<p>Exit code: {'not recorded' if exit_code is None else exit_code}"
                      + (" (stopped by a signal)" if exit_code is not None and exit_code < 0
                         else "") + ".</p>")
            if error_line:
                detail += f"<p>{html.escape(error_line)}</p>"
        detail += (f"<p class=\"money\">{html.escape(_CHECK_POSITIONS)}</p>" if real_money
                   else "<p>It was a dry run: no orders were sent.</p>")
        return _Outcome(headline, "banner", detail)
    message = (f"<p>{html.escape(record['message'])}</p>" if record["message"] else "")
    # 3: orders went out, then the run failed
    if executed and exit_code not in (EXIT_OK, EXIT_TIME_SERIES_SKIPPED):
        return _Outcome("Orders were placed, then the run stopped with an error", "warn",
                        f"<p>{html.escape(record['error'] or 'No error was recorded.')}</p>")
    if exit_code in (EXIT_OK, EXIT_TIME_SERIES_SKIPPED):
        note = ("<p>No time-series pair was searched: the run could not tell which "
                "ladders the account holds.</p>" if exit_code == EXIT_TIME_SERIES_SKIPPED
                else "")
        # 7: nothing to trade
        if not trades:
            sales = record.get("sales", [])
            done = [s for s in sales if s["status"] in ("sold", "partly_sold")]
            if done:
                # Kelly trims alone read as "trimmed"
                return _Outcome("Held positions trimmed; no trades to complete"
                                if _only_trims(done) else
                                "Positions sold; no trades to complete", "ok",
                                message + note)
            if sales and all(s["status"] == "simulated" for s in sales):
                return _Outcome("Dry run finished — no orders were sent", "",
                                ("<p>These held positions would have been sold down to "
                                 "their Kelly size (a Kelly trim):</p>" if _only_trims(sales) else
                                 "<p>These positions would have been sold:</p>")
                                + message + note)
            return _Outcome("No trades to complete", "", message + note)
        # 4, 5, 6 (and 8, the same with exit 40's note)
        if executed:
            return _Outcome("Trades completed", "ok",
                            f"<p>{len(executed)} of {len(trades)} pairs placed.</p>"
                            + message + note)
        if all(t["status"] == "simulated" for t in trades):
            return _Outcome("Dry run finished — no orders were sent", "",
                            "<p>These trades would have been placed:</p>" + message + note)
        return _Outcome("No trade completed", "warn",
                        f"<p>{html.escape(_EACH_PAIR_BELOW)}</p>" + message + note)
    # 9: stopped before trading, for a reason of its own
    reasons = {
        EXIT_SKIPPED_LOW_BALANCE: "the portfolio value is below the minimum",
        EXIT_NO_TRADEABLE_SHARDS: ("nothing could be scanned (every exchange shard was "
                                   "closed, or no market was read)"),
        EXIT_RUN_IN_PROGRESS: "another live trading run, or the V2 probe, was in progress",
    }
    if exit_code in reasons:
        return _Outcome(f"Not traded: {reasons[exit_code]}", "", message)
    # 10: its parser refused it, though it wrote a result
    if exit_code == _USAGE_EXIT:
        return _Outcome("The run refused to start", "warn",
                        f"<p>{html.escape(error_line or 'No reason was printed.')}</p>")
    # 11: anything else
    error = record["error"] or "No error was recorded; the end of its output is below."
    return _Outcome("The run stopped with an error", "warn",
                    f"<p>{html.escape(error)}</p>" + message)


def _run_html(run: _Run) -> str:
    """
    Build a run's page: its progress while it runs, its outcome once it has ended.

    Its one script is the notifier, which tells the live dashboard's tab page,
    when that page frames this one, the run's id (as {"type": "kalshi-run",
    "run": <id>}), so its Run tab can show the run.

    Args:
        run (_Run): The run.

    Returns:
        str: The HTML page; one still running reloads itself every
            DEFAULTS_SERVER_RUN_REFRESH_SECONDS.
    """
    result = _read_result(run.folder)
    if run.process is not None:
        exit_code = run.process.poll()
        running = exit_code is None and run.start_error is None
    else:
        exit_code = result.record.get("exit_code")
        running = (result.state == "missing" and run.start_error is None
                   and _run_alive(run.folder))
    lines = _log_tail(run.folder)
    kind = "a dry run: no orders" if run.dry_run else "real orders on the production account"
    started = (f"{run.started_at:%Y-%m-%d %H:%M:%S} UTC" if run.started_at is not None
               else "not recorded")
    about = [f"<p>Run <code>{html.escape(run.run_id)}</code> — {html.escape(kind)}. "
             f"Started {html.escape(started)}"
             + (f", process {run.pid}" if run.pid is not None else "") + ".</p>",
             f"<p>Settings: {html.escape(run.settings_text)}</p>"]
    if run.saved_note:
        about.append(f"<p>{html.escape(run.saved_note)}</p>")
    tail = ("<h2>End of its output</h2>\n<pre>" + html.escape("\n".join(lines)) + "</pre>"
            if lines else "<p class=\"note\">It has printed nothing yet.</p>")
    if running:
        headline = ("Dry run in progress — no orders" if run.dry_run
                    else "Trading run in progress — real orders on the production account")
        css = "" if run.dry_run else " class=\"money\""
        parts = [f"<p{css}>{html.escape(headline)}</p>", *about]
        if run.started_at is not None:
            elapsed = (datetime.now(UTC) - run.started_at).total_seconds()
            parts.append(f"<p>Running for {html.escape(_duration_text(elapsed))}.</p>")
            if elapsed > SCHEDULER_JOB_TIMEOUT_SECONDS:
                who = f"process {run.pid}" if run.pid is not None else "it"
                parts.append(f"<p class=\"warn\">It has been running for over "
                             f"{html.escape(_hang_limit_text())} — it may be hung; check "
                             f"Kalshi before stopping {html.escape(who)}.</p>")
        restarted = (" It was started before this server restarted."
                     if run.process is None else "")
        parts.append("<p class=\"note\">Closing this tab or stopping the server does not "
                     "stop the run. Keep this Mac awake until it finishes." + restarted
                     + "</p>")
        parts.append(tail)
        # The live dashboard's tab page, when it frames this page, is told the run's id
        return _page("Live trading run", "\n".join(parts),
                     refresh=DEFAULTS_SERVER_RUN_REFRESH_SECONDS, scripts=(_NOTIFY_JS,),
                     message={"type": "kalshi-run", "run": run.run_id})
    outcome = _outcome(run, exit_code, result, lines)
    css = f" class=\"{outcome.css}\"" if outcome.css else ""
    parts = [f"<p{css}><b>{html.escape(outcome.headline)}</b></p>", outcome.detail, *about]
    record = result.record
    if record.get("finished_at") is not None:
        parts.append(f"<p>Finished {record['finished_at']:%Y-%m-%d %H:%M:%S} UTC, exit code "
                     f"{'not recorded' if exit_code is None else exit_code}.</p>")
    if record.get("balance_before") is not None and record.get("balance_after") is not None:
        parts.append(f"<p>Balance before {_money(record['balance_before'])} → after "
                     f"{_money(record['balance_after'])}</p>")
    if record.get("portfolio_value_before") is not None:
        # Cash plus open positions, read before trading: what the run sizes on
        # (worded so it also fits a run that stopped at the minimum)
        # A run that sold sizes on what its sales left, so this is the value before them
        parts.append(f"<p>Portfolio value {_money(record['portfolio_value_before'])} "
                     f"(cash {_money(record.get('balance_before'))}) — "
                     + ("before the sales" if record.get("sales")
                        else "what Kelly sizes on") + "</p>")
    # The sales come first, as the run made them before it bought anything
    sales = _sales_html(record.get("sales", []), record.get("cash_after_sales"),
                        dry_run=run.dry_run)
    if sales:
        parts.append(sales)
    trades = _trades_html(record.get("trades", []))
    if trades:
        parts.append(trades)
    warnings = record.get("warnings", [])
    if warnings or record.get("warnings_dropped"):
        parts.append("<h2>Warnings</h2>\n<ul>"
                     + "".join(f"<li>{html.escape(line)}</li>" for line in warnings) + "</ul>")
        if record.get("warnings_dropped"):
            parts.append(f"<p class=\"note\">{record['warnings_dropped']} more warning lines "
                         "were not kept.</p>")
    parts.append(tail)
    return _page("Live trading run", "\n".join(parts), scripts=(_NOTIFY_JS,),
                 message={"type": "kalshi-run", "run": run.run_id})


def _index_html() -> str:
    """
    Build the page at "/": what this server is for and the newest runs, with no form and no script.

    It says where to trade (the live dashboard's Trading tab, or this
    server's own trading page) and links the trading page and the seed
    values. When the saved file was saved by an older version, a red notice
    at the top links to the trading page holding its values in their new
    form (_outdated_notice_html); any other refusal of the file is left to the
    pages that read it.

    Returns:
        str: The HTML page.
    """
    try:
        _current_defaults()
        notice = ""
    except LiveDefaultsOutdated as exc:
        notice = _outdated_notice_html(exc)
    except LiveDefaultsError:
        notice = ""
    intro = ("<p>This server saves the live trading defaults and runs the live bot with "
             "them. Trade from the live dashboard's Trading tab (<code>./start_dashboard.sh"
             "</code> starts both), or from this server's own trading page below: it opens "
             "on the live defaults in force, its dropdowns propose other values, and its "
             "buttons dry-run, save or trade the settings it shows.</p>")
    links = (f"<p><a href=\"/confirm\">Trading page</a> · <a href=\""
             f"{html.escape('/confirm?' + _seed_query())}\">Start from the seed values</a></p>")
    rows = []
    for folder in _runs_on_disk()[:DEFAULTS_SERVER_INDEX_RUNS]:
        run = _load_run(folder)
        result = _read_result(folder)
        if run.start_error is not None:
            state = "never started"
        elif result.state != "missing":
            code = result.record.get("exit_code")
            state = (f"finished (exit {code})" if result.state == "ok" and code is not None
                     else "finished")
        elif _run_alive(folder):
            state = "running"
        else:
            state = "ended without a result"
        started = (f"{run.started_at:%Y-%m-%d %H:%M:%S} UTC" if run.started_at is not None
                   else run.run_id)
        kind = "dry run" if run.dry_run else "real orders"
        rows.append(f"<li><a href=\"/runs/{html.escape(run.run_id)}\">{html.escape(started)}"
                    f"</a> — {kind} — {html.escape(state)}</li>")
    runs = ("<h2>Runs started here</h2>\n<ul>" + "".join(rows) + "</ul>" if rows
            else "<p class=\"note\">No run has been started from this checkout's server.</p>")
    parts = ((notice,) if notice else ()) + (
        intro, links, runs, _where_html(saving=False, trading=True))
    return _page("Live trading defaults", "\n".join(parts))


def _short(text: str) -> str:
    """
    Cut a name to the length a trade's line shows.

    Args:
        text (str): The name.

    Returns:
        str: The name, cut with "…" past _LINE_NAME_CHARS characters.
    """
    return text if len(text) <= _LINE_NAME_CHARS else text[:_LINE_NAME_CHARS - 1] + "…"


def _pair_name(trade: dict) -> str:
    """
    Name a pair briefly: its question, then each leg's outcome label.

    A leg's recorded market reads "<question>: <market> — <outcome label>"; a
    part that is missing falls back to the tickers.

    Args:
        trade (dict): One pair of a run result (_read_result).

    Returns:
        str: e.g. "When will X ship? (Before April / Before May)".
    """
    legs = [leg or {} for leg in (trade["a"], trade["b"])]
    markets = [leg.get("market") or "" for leg in legs]
    question = markets[0].split(": ", 1)[0].split(" — ", 1)[0]
    if not question:
        return " / ".join(leg.get("ticker") or "?" for leg in legs)
    labels = [market.rsplit(" — ", 1)[1] if " — " in market else leg.get("ticker") or "?"
              for market, leg in zip(markets, legs, strict=True)]
    return f"{_short(question)} ({labels[0]} / {labels[1]})"


def _trade_line(trade: dict) -> tuple[str, str]:
    """
    Write one pair of a scheduled run as a short line, with its full wording for a tooltip.

    Args:
        trade (dict): One pair of a run result (_read_result).

    Returns:
        tuple[str, str]: The line, e.g. "Bought 88 × <name> — $66.19", or
            "Not sent: 88 × <name>" for a failed pair stopped before its
            first order, and the two markets in full with the trade's error,
            if any.
    """
    counts = [leg["count"] for leg in (trade["a"], trade["b"])
              if leg is not None and leg["count"] is not None]
    count = f"{counts[0]} × " if counts else ""
    verb = (_NOT_SENT_VERB if trade["status"] == "failed" and not trade["sent"]
            else _TRADE_VERBS.get(trade["status"], f"{trade['status']}:"))
    cost = (f" — {_money(trade['cost_with_fees'])}"
            if trade["status"] in ("executed", "simulated") else "")
    tip = " | ".join(part for part in (_market_text(trade["a"]), _market_text(trade["b"]),
                                       trade["error"]) if part)
    return f"{verb} {count}{_pair_name(trade)}{cost}", tip


def _sale_line(sale: dict) -> tuple[str, str]:
    """
    Write one sale of a scheduled run as a short line, with its full wording for a tooltip.

    Args:
        sale (dict): One sale of a run result (_sale).

    Returns:
        tuple[str, str]: The line, e.g. "Sold: 30 of 30 YES on KX-A — profit
            $3.20", and the position's name with the sale's error, if any.
    """
    status = _SALE_STATUS_WORDS.get(sale["status"], sale["status"])
    sold = ", ".join(_sold_text(leg) for leg in sale["legs"]) or _short(sale["title"] or "?")
    trim = _KELLY_TRIM_MARK if sale["kind"] == SALE_KIND_KELLY_TRIM else ""
    profit = (f" — profit {_money(sale['profit'])}"
              if sale["status"] in ("sold", "simulated") else "")
    tip = " | ".join(part for part in (sale["title"], sale["error"]) if part)
    return f"{status.capitalize()}{trim}: {sold}{profit}", tip


def _scheduled_lines(path: Path, record: dict, *, running: bool) -> list[tuple[str, str]]:
    """
    List what one scheduled run did, a short line each.

    Sales come first (a run sells before it buys), then pairs. A run that did
    neither says "No trades", or why it ended other than cleanly. A run with
    no result file says what its record says.

    Args:
        path (Path): The run's record file.
        record (dict): The record's contents.
        running (bool): Keyword-only. Whether this run may still be going (the
            newest record, with a scheduler alive).

    Returns:
        list[tuple[str, str]]: (line, tooltip) pairs, never empty.
    """
    result_path = path.with_suffix(".result.json")
    raw_result = _read_result_file(result_path)
    if raw_result.state != "ok":
        if record.get("finished_at") is None:
            return [("Running now" if running else
                     "Ended without a result: check your positions", "")]
        error = _text(record.get("error"))
        if error:
            return [(f"Run failed: {error}", "")]
        code = _int(record.get("exit_code"))
        return [(_SCHEDULED_EXITS.get(code, f"Run failed (exit {code}): see the logs"), "")]
    result = raw_result.record
    lines = [_sale_line(sale) for sale in result["sales"]]
    lines += [_trade_line(trade) for trade in result["trades"]]
    code = result["exit_code"]
    if code != EXIT_OK:
        why = _SCHEDULED_EXITS.get(code, "Run stopped by an error: see the logs")
        if result["submission_started"] and code not in _SCHEDULED_EXITS:
            why = "An error stopped it while sending orders: check your positions"
        lines.append((why, result["error"] or result["message"]))
    return lines or [("No trades", result["message"])]


def _run_times_text() -> str:
    """
    Say briefly when the scheduler runs: how many times a day, the first and last, and the zone.

    Returns:
        str: e.g. "23 runs a day, 01:00 to 23:00 America/Los_Angeles".
    """
    times = SCHEDULER_RUN_TIMES.at_times()
    return (f"{len(times)} runs a day, {times[0]} to {times[-1]} "
            f"{SCHEDULER_RUN_TIMES.timezone}")


def _scheduled_table(*, alive: bool) -> str:
    """
    Show the scheduler's runs, newest first, one row each: date, time and trades.

    Args:
        alive (bool): Keyword-only. Whether a scheduler is running.

    Returns:
        str: The table, or a note when no run is recorded. Times are in
            config.SCHEDULER_RUN_TIMES' zone.
    """
    try:
        paths = _scheduled_record_paths()
    except OSError:
        paths = []  # a folder that is missing or cannot be read lists no run
    rows = []
    for index, path in enumerate(paths[:DEFAULTS_SERVER_SCHEDULED_ROWS]):
        record = _read_json_file(path)
        record = record if isinstance(record, dict) else {}
        started = _parse_utc(record.get("started_at"))
        if started is None:
            date_text, time_text = path.name[:8], "?"
        else:
            # The same words the attention warning names a scheduled run with
            date_text, time_text = _scheduled_when(started)
        items = "".join(
            f"<li title=\"{html.escape(tip)}\">{html.escape(line)}</li>"
            for line, tip in _scheduled_lines(path, record, running=alive and index == 0))
        rows.append(f"<tr><td class=\"when\">{html.escape(date_text)}</td>"
                    f"<td class=\"when\">{html.escape(time_text)}</td>"
                    f"<td><ul class=\"trades\">{items}</ul></td></tr>")
    if not rows:
        return "<p class=\"note\">No scheduled run is recorded yet.</p>"
    return ("<table><tr><th>Date</th><th>Time</th><th>Trades</th></tr>"
            + "".join(rows) + "</table>\n"
            f"<p class=\"note\">Times are {html.escape(SCHEDULER_RUN_TIMES.timezone)}. "
            "Hover a line for the full market names.</p>")


class _App:
    """
    The server's routes and checks, apart from any socket.

    One instance lives as long as its server, with a random key made at
    start; a page's token is valid only for the instance that built it, and
    each page's nonce works once. It remembers the runs it started and what
    each used nonce produced.
    """

    def __init__(self, port: int, key: bytes | None = None, *,
                 start_process: Callable[..., subprocess.Popen] | None = None) -> None:
        """
        Set up the routes for a server on a port.

        Args:
            port (int): The port the server listens on; a request's Host and a
                POST's Origin must name it.
            key (bytes | None): The token key; None (default) makes a random one.
            start_process (Callable | None): What starts a run's process, called
                like subprocess.Popen. Only main() passes one (Popen itself);
                with None (default) the server refuses every run, so nothing
                built without it can start main.py.
        """
        self.port = port
        self._key = secrets.token_bytes(32) if key is None else key
        self._hosts = frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})
        self._origins = frozenset(f"http://{host}" for host in self._hosts)
        self._start_process = start_process
        self._runs: dict[str, _Run] = {}
        # The scheduler daemon this server started, if it has
        self._scheduler: subprocess.Popen | None = None
        self._used_nonces: dict[str, _NonceUse] = {}

    def handle(self, request: _Request) -> _Response:
        """
        Answer one request.

        Every request must name this server in its Host header. GET "/" says
        what the server is for and lists the newest runs; GET "/confirm" shows
        the trading page (with no query, proposing the defaults in force) and
        POST "/confirm" saves, trades or dry-runs; GET "/saved" shows the
        defaults in force after a save; GET "/trade" is sent to "/confirm",
        whose first view trades the saved defaults; GET "/runs/<id>" shows a
        run; GET "/checkout" answers
        which checkout this is and the fingerprint of the code this process
        loaded. Anything else, POST "/trade" included, is 404.

        Args:
            request (_Request): The request.

        Returns:
            _Response: The response.
        """
        if request.host is None or request.host.lower() not in self._hosts:
            return self._refuse(403, "Refused", "This server answers only requests addressed "
                                f"to 127.0.0.1:{self.port} or localhost:{self.port}.")
        path, _, query = request.target.partition("?")
        if request.method == "GET":
            if path == "/":
                return _Response(200, _index_html())
            if path == "/confirm":
                return self._get_confirm(query)
            if path == "/saved":
                return self._get_saved(query)
            if path == "/scheduler":
                return self._get_scheduler()
            if path == "/trade":
                # Trading the saved defaults is the trading page's own first view
                return _Response(303, _message_html(303, "Moved", "The trading page is "
                                                    "/confirm."), location="/confirm")
            if path == "/checkout":
                return _Response(200, json.dumps(
                    {"project_root": str(config.PROJECT_ROOT.resolve()), "code": _LOADED_CODE}),
                    content_type=_JSON_TYPE)
            if path.startswith("/runs/"):
                return self._get_run(path[len("/runs/"):])
        elif request.method == "POST":
            if path == "/confirm":
                return self._post_confirm(request)
            if path == "/scheduler":
                return self._post_scheduler(request)
        return self._refuse(404, "Not found", "This server has no such page.")

    def _token(self, purpose: str, fingerprint: str, nonce: str,
               params: dict[str, list[str]], model_file: str | None = None) -> str:
        """
        Sign a page's purpose, the fingerprint it was built on, its nonce, its proposal fields and the model file it shows.

        Args:
            purpose (str): The page's purpose; _CONFIRM_PURPOSE, the trading
                page's form, or _SCHEDULER_PURPOSE, the scheduler page's.
            fingerprint (str): _fingerprint of the defaults the page was built on.
            nonce (str): The page's one-time nonce.
            params (dict[str, list[str]]): The proposal's fields.
            model_file (str | None): The file name of the model the page
                shows; None (default) when it shows none.

        Returns:
            str: The HMAC-SHA-256 of _signed_text, as 64 hex digits.
        """
        return hmac.new(self._key, _signed_text(purpose, fingerprint, nonce, params, model_file)
                        .encode("utf-8"), hashlib.sha256).hexdigest()

    def _refuse(self, status: int, title: str, text: str) -> _Response:
        """
        Log a refusal and build its page.

        Args:
            status (int): The HTTP status.
            title (str): The page's heading.
            text (str): Why, for the page and the log.

        Returns:
            _Response: The message page.
        """
        logging.warning("Refused (%d %s): %s", status, HTTPStatus(status).phrase,
                        _log_safe(text))
        return _Response(status, _message_html(status, title, text))

    def _refused_file(self, exc: LiveDefaultsError) -> _Response:
        """
        Refuse a request because the saved live defaults file cannot be used.

        Args:
            exc (LiveDefaultsError): Why the file is refused (it names the file).

        Returns:
            _Response: A 409 page with no form.
        """
        return self._refuse(
            409, "The saved live defaults are refused",
            f"{exc}. Fix or delete {config.LIVE_DEFAULTS_FILE.absolute()} first; nothing "
            "can be saved over it or traded from here.")

    def _outdated_file(self, exc: LiveDefaultsOutdated) -> _Response:
        """
        Refuse a page or a run because the saved file was saved by an older version.

        Nothing runs from such a file. The page says so and links to the
        trading page that saves its values again (_outdated_notice_html),
        where one Confirm and save replaces it.

        Args:
            exc (LiveDefaultsOutdated): Why the file is refused, with what it
                reads as now.

        Returns:
            _Response: A 409 page with the notice and no form.
        """
        logging.warning("Refused (409 Conflict): the saved live defaults were saved %s: %s",
                        _outdated_when(exc), _log_safe(str(exc)))
        body = "\n".join((_outdated_notice_html(exc), _where_html(saving=False),
                          "<p class=\"note\">HTTP 409 Conflict</p>"))
        return _Response(409, _page("The saved live defaults must be saved again", body))

    def _uncarried_file(self, outdated: LiveDefaultsOutdated | None, why: str, *,
                        current: LiveSettings | None) -> _Response:
        """
        Refuse the trading page with no address fields: the saved values cannot be carried as they are.

        That page proposes the saved values by naming each field, as a link
        would, so its buttons act on exactly them. When a link's rules read
        the saved values differently, or refuse them, those buttons would
        dry-run, save or trade something else, so no form is shown. The page
        says why, says whether live runs use the file, and links to the seed
        values, where one Confirm and save replaces the file. A saved model
        (LiveSettings.model) is carried as its fingerprint, so live defaults
        in force that turn model mode on reach this page only when something
        else in them cannot be carried; live runs still trade them as saved,
        model mode included.

        Args:
            outdated (LiveDefaultsOutdated | None): The refusal of a file an
                older version saved, when that is at the path; None when the
                file holds the live defaults in force.
            why (str): What a link's rules refuse in the saved values, or how
                they would read them differently (plain text).
            current (LiveSettings | None): Keyword-only, required. The live
                defaults in force, or None (an outdated file, or none saved).

        Returns:
            _Response: A 409 page with no form.
        """
        logging.warning("Refused (409 Conflict): the saved live defaults cannot be carried by "
                        "the trading page: %s", _log_safe(why))
        path = html.escape(str(config.LIVE_DEFAULTS_FILE.absolute()))
        seed = html.escape("/confirm?" + _seed_query())
        if outdated is None:
            state = ("The live defaults in force hold something this trading page cannot carry "
                     f"as it is: {html.escape(why)}. Every live run still uses them as saved, "
                     "but this page cannot dry-run, save or trade them unchanged.")
        else:
            state = (f"The saved live defaults were saved {html.escape(_outdated_when(outdated))}, "
                     "so every live run refuses them, and their values in their new form hold "
                     f"something this trading page cannot carry as it is: {html.escape(why)}.")
        body = "\n".join((
            f"<p class=\"banner\">{state} Fix or delete <code>{path}</code> by hand, or open "
            f"<a href=\"{seed}\">the seed values</a>, where one Confirm and save replaces the "
            "file with them.</p>",
            _where_html(saving=False), "<p class=\"note\">HTTP 409 Conflict</p>"))
        return _Response(409, _page("The saved live defaults cannot be shown here", body))

    def _own_run(self) -> _Run | None:
        """
        Find a run started from this checkout's server that is still going.

        A run this server started is still going while its process is. A run
        known only from its folder (started before this server restarted) is
        still going when its page would say so: no result yet, no start
        error, and its output.log still locked by its process (_run_alive).

        Returns:
            _Run | None: The newest such run, or None.
        """
        alive = [run for run in self._runs.values()
                 if run.process is not None and run.process.poll() is None]
        if alive:
            return alive[-1]
        for folder in _runs_on_disk():
            if _RUN_FOLDER.fullmatch(folder.name).group(1) in self._runs:
                continue  # its process, checked above, is the better answer
            try:
                finished = (folder / _RESULT_NAME).exists()
            except OSError:
                finished = True
            if finished or not _run_alive(folder):
                continue
            run = _load_run(folder)
            if run.start_error is None:
                return run
        return None

    def _run_blocker(self, *, dry_run: bool) -> _Notice | None:
        """
        Say why a run cannot start now, or None when it can.

        In order: a server built without a process starter runs nothing; a
        run started from this checkout's server that is still going (_own_run,
        which also finds one started before this server restarted) blocks
        both kinds of run; and, for a real-money run only, another live
        trading run or the V2 probe holding the machine's lock (run_lock.held, a momentary
        check) blocks it, with a warning once that run has held the lock for
        over SCHEDULER_JOB_TIMEOUT_SECONDS, or, for the probe, with how to
        finish it (run_lock.LockHolder.waiting_note).

        Args:
            dry_run (bool): Whether the run would be a dry run.

        Returns:
            _Notice | None: The reason, or None.
        """
        if self._start_process is None:
            return _Notice(_NOT_STARTED_TO_TRADE, html.escape(_NOT_STARTED_TO_TRADE))
        own = self._own_run()
        if own is not None:
            link = f"/runs/{own.run_id}"
            return _Notice(f"A run started from this page is still going ({link})",
                           "A run started from this page is still going "
                           f"(<a href=\"{html.escape(link)}\">{html.escape(link)}</a>)")
        # The machine-wide lock a real-money run or the V2 probe holds (dry
        # runs never take it)
        if not dry_run and run_lock.held():
            # Who holds it, as its record says: for the message only
            holder = run_lock.holder()
            text = f"Another live trading run is in progress ({holder.describe()})"
            page = html.escape(text)
            age = holder.age_seconds()
            note = holder.waiting_note()
            if note:
                # The V2 probe, waiting at a prompt: finishing it frees the lock,
                # and stopping it mid-step leaves a position open
                text += f" — {note}"
                page += f" — <span class=\"money\">{html.escape(note)}</span>"
            elif age is not None and age > SCHEDULER_JOB_TIMEOUT_SECONDS:
                who = f"process {holder.pid}" if holder.pid is not None else "it"
                hung = (f"running for over {_hang_limit_text()} — it may be hung; check "
                        f"Kalshi before stopping {who}")
                text += f" — {hung}"
                page += f" — <span class=\"money\">{html.escape(hung)}</span>"
            return _Notice(text, page)
        return None

    def _attention(self) -> _Notice | None:
        """
        Warn when the last real-money run left something for a person to check; never raises.

        Every finished real-money run of this checkout is read: each run
        folder under config.LIVE_RUNS_DIR (_folder_last_run, which uses the
        exit code this server collected for a run it started) and the
        scheduler's newest run that says anything, from its record and result
        file in SCHEDULED_RUNS_DIRNAME (_scheduled_last_run; the scheduler's
        state file only when no record is there, and beside them only to
        raise the warning, for the last run the scheduler started). A dry
        run, a run still going, a run that stopped before it could send an
        order and a clean run none of whose pairs or sales sent an order
        (even one that lists pairs it stopped before their first order) are
        left out, so they neither raise the warning nor clear it
        (_result_verdict);
        a scheduled run is still going when it is the newest, has neither a
        recorded end nor a result, started within SCHEDULER_JOB_TIMEOUT_SECONDS,
        and a scheduler of this checkout that was already running when it
        started still runs (_scheduler_since). Of the rest the newest decides:
        a clean exit of a run with a pair or a sale that sent an order clears
        it; a run that needed attention (exit
        EXIT_TRADES_NEED_ATTENTION) or that ended without a clean result (no
        result, a signal, an error after it began sending orders, a scheduled
        run stopped at the time limit or ended without the scheduler
        recording its end) raises it. It never raises: a scheduler state file
        that cannot be read is left out (a scheduled run's record that cannot
        be read counts as one with no recorded end), and anything else going
        wrong, a records folder that cannot be listed included, fails closed,
        with a warning that the outcome could not be read.

        Returns:
            _Notice | None: The warning, or None when the newest run that
                decides ended cleanly, or there is none.
        """
        try:
            # Since when a scheduler of this checkout has been running: the
            # newest scheduled run with no end and no result, if it started
            # since then, is still going
            since = _scheduler_since()
            runs = []
            for folder in _runs_on_disk():
                own = self._runs.get(_RUN_FOLDER.fullmatch(folder.name).group(1))
                last = _folder_last_run(folder, None if own is None else own.process)
                if last is not None:
                    runs.append(last)
            scheduled = _scheduled_last_run(scheduler_since=since)
            if scheduled is not None:
                runs.append(scheduled)
            # Ties go to the first listed: the newest run folder, then the scheduler
            newest = max(runs, key=lambda run: run.finished, default=None)
        except Exception:
            # Fails closed: a warning that cannot be worked out still asks for the box
            logging.exception("Could not read the last real-money run's outcome")
            return _Notice(_OUTCOME_UNREADABLE, html.escape(_OUTCOME_UNREADABLE))
        if newest is None or newest.verdict == "clean":
            return None
        template = _ATTENTION_TAIL if newest.verdict == "attention" else _UNCLEAN_TAIL
        tail = template.format(why=newest.why)
        return _Notice(f"The last real-money run ({newest.where}){tail}",
                       f"The last real-money run ({newest.where_html}){html.escape(tail)}")

    def _controls(self, *, fingerprint: str, params: dict[str, list[str]],
                  current: LiveSettings | None, settings: LiveSettings,
                  models: tuple[ModelEntry, ...]) -> _Controls:
        """
        Build the trading page's form: a fresh nonce, its token and its buttons in their fixed order.

        Every render issues a fresh nonce. The buttons are Dry run (a
        placeholder when a run is blocked, or when no defaults are saved,
        since main.py runs nothing then), Confirm and save (a real button:
        with nothing changed it writes nothing and says so) and Confirm and
        trade (a placeholder when a real-money run is blocked). With model
        mode on, the proposal's model file is checked as a POST checks it
        (_model_refusal): when it may not be used, all three are
        placeholders giving that reason (the POST would refuse each), and
        the token signs the model's file name beside the proposal fields, so
        a POST can tell whether the fingerprint still names the file the
        page showed.

        Args:
            fingerprint (str): _fingerprint of the defaults the page is built on.
            params (dict[str, list[str]]): The proposal fields the form carries.
            current (LiveSettings | None): The live defaults in force.
            settings (LiveSettings): The proposal the page shows.
            models (tuple[ModelEntry, ...]): The models folder's list as read
                for this request (_model_list).

        Returns:
            _Controls: The page's form.
        """
        nonce = secrets.token_hex(16)
        dry_block = self._run_blocker(dry_run=True)
        trade_block = self._run_blocker(dry_run=False)
        model_file = None if settings.model is None else settings.model.file
        model_refusal = (None if settings.model is None
                         else _model_refusal(settings.model, models))
        # Each button's reason when the model may not be used: the POST
        # refuses every action then
        unusable = (None if model_refusal is None
                    else html.escape(_MODEL_UNUSABLE_BUTTON.format(why=model_refusal)))
        if unusable is not None:
            dry_reason = unusable
        elif dry_block is not None:
            dry_reason = dry_block.html
        elif current is None:
            dry_reason = html.escape(_SAVE_FIRST)
        else:
            dry_reason = None
        if unusable is not None:
            trade_reason = unusable
        else:
            trade_reason = None if trade_block is None else trade_block.html
        slots = (_Slot("Dry run (no orders; defaults unchanged)", "confirm-dry-run",
                       "dry_run", dry_reason),
                 # With nothing changed it writes nothing and shows the defaults in force
                 _Slot("Confirm and save", "confirm", "save", unusable),
                 _Slot("Confirm and trade", "confirm-trade", "trade", trade_reason))
        return _Controls(fingerprint, nonce,
                         self._token(_CONFIRM_PURPOSE, fingerprint, nonce, params, model_file),
                         slots, self._attention(), model_file=model_file,
                         model_refusal=model_refusal)

    def _render_confirm(self, current: LiveSettings | None, *, settings: LiveSettings,
                        source: str, params: dict[str, list[str]], banner: str | None,
                        outdated: LiveDefaultsOutdated | None,
                        table_file: _TableFile, days_file: _TableFile,
                        models: tuple[ModelEntry, ...]) -> str:
        """
        Build the trading page for a proposal, against the defaults in force.

        Args:
            current (LiveSettings | None): The live defaults in force.
            settings (LiveSettings): The proposed defaults.
            source (str): The proposed source note.
            params (dict[str, list[str]]): The request's proposal fields.
            banner (str | None): A notice to show above everything else.
            outdated (LiveDefaultsOutdated | None): The refusal of a file an
                older version saved, when that is at the path (current is
                then None); None otherwise.
            table_file (_TableFile): The backtest's latest per-category k
                table file, as read for this request (_backtest_table), which
                the bar's Per-category k menu offers.
            days_file (_TableFile): The backtest's latest K by days values'
                file, likewise (_backtest_days), for the K by days menu.
            models (tuple[ModelEntry, ...]): The models folder's list of
                trained model files, as read for this request (_model_list),
                which the bar's Model menu offers, the check of the
                proposal's model reads and the model section shows.

        Returns:
            str: The HTML page.
        """
        controls = self._controls(fingerprint=_fingerprint(current, outdated),
                                  params=params, current=current, settings=settings,
                                  models=models)
        return _confirm_html(current, settings, source, params, controls, banner, outdated,
                             table_file=table_file, days_file=days_file, models=models)

    def _home_page(self, status: int, current: LiveSettings | None,
                   outdated: LiveDefaultsOutdated | None, *, banner: str | None,
                   table_file: _TableFile, days_file: _TableFile,
                   models: tuple[ModelEntry, ...]) -> _Response:
        """
        Show the trading page as it opens with no address fields: the saved values as they are.

        The page proposes the defaults in force (_home_query: every field
        named, so the form carries them all), or, for a file an older
        version saved, its values in their new form, or, with none saved, the
        seed values. The saved values are read back through the rules a
        link's fields are held to (_proposal), and must come back exactly as
        saved: LiveSettings, and so every live run, takes a few names a link
        cannot carry (two spaces in a row, a character that does not print,
        the same name twice or in two letter cases, more than
        DEFAULTS_SERVER_MAX_FILTER_NAMES of them), and a page whose buttons
        would act on anything but the saved values is not shown
        (_uncarried_file says why instead). A saved model pin always comes
        back: the model field names it by its fingerprint, which is looked
        for in the saved values first.

        Args:
            status (int): The status of the page when it is shown: 200 for
                the page itself, 409 when it stands in for a proposal that
                cannot be shown.
            current (LiveSettings | None): The live defaults in force, or None.
            outdated (LiveDefaultsOutdated | None): The refusal of a file an
                older version saved, when that is at the path (current is
                then None); None otherwise.
            banner (str | None): Keyword-only. A notice to show above
                everything else, or None.
            table_file (_TableFile): Keyword-only. The backtest's latest
                per-category k table file, as read for this request.
            days_file (_TableFile): Keyword-only. The backtest's latest K by
                days values' file, likewise.
            models (tuple[ModelEntry, ...]): Keyword-only. The models
                folder's list of trained model files, as read for this
                request (_model_list).

        Returns:
            _Response: The page with that status; 409 when the saved values
                cannot be carried as they are; 400 if the seed values
                themselves were refused.
        """
        # What a left-out field keeps: the defaults in force, an outdated
        # file's values in their new form, or None (the seed's)
        base = _kept_base(current, outdated)
        try:
            params = _params(_home_query(current, outdated))
            settings, source = _proposal(params, base, table_file=table_file,
                                         days_file=days_file, models=models)
        except ValueError as exc:
            if base is not None:
                # The saved values themselves hold something a link cannot carry
                return self._uncarried_file(outdated, str(exc), current=current)
            return self._refuse(400, "These settings cannot be saved", str(exc))
        if base is not None and settings != base:
            # Read through a link's rules, the saved values come back different,
            # so the page's buttons would act on other settings
            differ = "; ".join(f"{label} would read {new} here, not {old}" for label, old, new,
                               changed in live_settings_changes(base, settings) if changed)
            return self._uncarried_file(outdated, differ, current=current)
        return _Response(status, self._render_confirm(current, settings=settings, source=source,
                                                      params=params, banner=banner,
                                                      outdated=outdated, table_file=table_file,
                                                      days_file=days_file, models=models))

    def _get_confirm(self, query: str) -> _Response:
        """
        Show the trading page for the proposal in a query string, or for the defaults in force.

        With no query, the page proposes the saved values exactly as they
        are (_home_page): the defaults in force, or, for a file an older
        version saved, its values in their new form, or, with none saved,
        the seed values. A query whose only fault is a per-category k table
        no longer saved nor the backtest's latest (_TableGone: another save,
        or a new backtest, replaced it since the page that sent the query was
        shown), K by days values gone the same way (_DaysGone), or a model
        file neither saved nor in the models folder's list (_ModelGone),
        gets that same page, with a banner naming the table
        (_TABLE_GONE_BANNER), the values (_DAYS_GONE_BANNER) or the model
        (_MODEL_GONE_BANNER), rather than a refusal: the dashboard's Trading
        tab asks again with the query the trading page last told it, so a
        refusal there would show on every visit until the browser reloads
        the dashboard, while this page tells the tab its own query. The server reads the backtest's two table files
        and the models folder's list once each for the request, so the
        proposal and the page see one of each.

        Args:
            query (str): The query string (after "?"); "" for none.

        Returns:
            _Response: 200 with the page; 400 when the query's proposal is
                refused; 409 when the saved file is refused, when the query
                names a table or a model that is gone (the saved values'
                page), or, with no query or such a table or model, when the
                saved values cannot be carried as they are. A file an older
                version saved counts as nothing in force, so the page can be
                shown and a save replaces it.
        """
        outdated = None
        try:
            current = _current_defaults()
        except LiveDefaultsOutdated as exc:
            # Saved by an older version: nothing is in force, and a save here replaces it
            current, outdated = None, exc
        except LiveDefaultsError as exc:
            return self._refused_file(exc)
        # The backtest's latest per-category k table, read once for this
        # request, so the proposal's digest and the bar's menu see one file
        latest = _backtest_table()
        # Its latest K by days values, read once for this request too
        latest_days = _backtest_days()
        # The models folder's list, read once for this request too
        models = _model_list()
        if not query:
            # The defaults in force proposed as they are (an older file's
            # values in their new form, or the seed's with none saved), so
            # every button acts on them
            return self._home_page(200, current, outdated, banner=None, table_file=latest,
                                   days_file=latest_days, models=models)
        try:
            params = _params(query)
            # A left-out field keeps the saved value, an outdated file's included
            settings, source = _proposal(params, _kept_base(current, outdated),
                                         table_file=latest, days_file=latest_days, models=models)
        except (_TableGone, _ModelGone) as exc:
            # The table, K by days values or model file the query names was
            # replaced since its page was shown: the saved values' page, saying
            # so, which tells the dashboard's Trading tab a query it can ask for
            # again
            what, banner = _gone_words(exc)
            logging.warning("Showing the saved live defaults in place of a proposal whose %s "
                            "is gone: %s", what, _log_safe(str(exc)))
            return self._home_page(409, current, outdated, banner=banner,
                                   table_file=latest, days_file=latest_days, models=models)
        except ValueError as exc:
            return self._refuse(400, "These settings cannot be saved", str(exc))
        return _Response(200, self._render_confirm(current, settings=settings, source=source,
                                                   params=params, banner=None,
                                                   outdated=outdated, table_file=latest,
                                                   days_file=latest_days, models=models))

    def _get_saved(self, query: str) -> _Response:
        """
        Show the live defaults in force: the page Confirm and save sends a browser to.

        Args:
            query (str): The query string (after "?"): "" after a save that
                wrote the file, or _UNCHANGED_QUERY after one that changed
                nothing, so wrote nothing (the page then says so).

        Returns:
            _Response: 200 with the page, 400 for any other query, 404 when
                none are saved, 409 when the saved file is refused (an
                outdated one with a link to save it again).
        """
        if query not in ("", _UNCHANGED_QUERY):
            return self._refuse(400, "Refused", f"This page takes no query but "
                                f"{_UNCHANGED_QUERY}.")
        try:
            settings = _current_defaults()
        except LiveDefaultsOutdated as exc:
            return self._outdated_file(exc)
        except LiveDefaultsError as exc:
            return self._refused_file(exc)
        if settings is None:
            return self._refuse(404, "No live defaults are saved",
                                "No live defaults are saved yet.")
        return _Response(200, _saved_html(settings, unchanged=query == _UNCHANGED_QUERY))

    def _get_run(self, run_id: str) -> _Response:
        """
        Show one run's page, from memory or from its folder.

        Args:
            run_id (str): The id in the address.

        Returns:
            _Response: 200 with the page; 404 for an id that is not 16 hex
                digits or names no single run folder.
        """
        if not _RUN_ID.fullmatch(run_id):
            return self._refuse(404, "Not found", "This server has no such page.")
        run = self._runs.get(run_id)
        if run is None:
            found = [folder for folder in _runs_on_disk() if folder.name.endswith(f"-{run_id}")]
            if len(found) != 1:
                return self._refuse(404, "Not found", "This server knows no such run.")
            run = _load_run(found[0])
        return _Response(200, _run_html(run))

    def _own_scheduler_alive(self) -> bool:
        """
        Tell whether the scheduler this server started is still running.

        Returns:
            bool: True while its process is.
        """
        return self._scheduler is not None and self._scheduler.poll() is None

    def _scheduler_blocker(self, current: LiveSettings | None,
                           model_refusal: str | None) -> _Notice | None:
        """
        Say why a scheduler cannot be started now, or None when it can.

        In order: a server built without a process starter starts nothing; a
        scheduler already running (this server's own, or any holding the
        machine's scheduler lock) blocks a second; with no live defaults
        saved every run it made would refuse to start; and with saved
        defaults in model mode whose model file may not be used every run it
        made would exit 2 before any request.

        Args:
            current (LiveSettings | None): The live defaults in force.
            model_refusal (str | None): Why the saved model's file may not be
                used (_saved_model_refusal), or None when it may, or none is
                saved.

        Returns:
            _Notice | None: The reason, or None.
        """
        if self._start_process is None:
            text = _NOT_STARTED_TO_TRADE
        elif self._own_scheduler_alive() or run_lock.scheduler_held():
            text = "A scheduler is already running"
        elif current is None:
            text = "Save the live defaults first, in the Trading tab"
        elif model_refusal is not None:
            text = ("The saved model file cannot be used, so every scheduled run would stop "
                    "before trading: pick another model, or No under Model based trading, "
                    "in the Trading tab and save")
        else:
            return None
        return _Notice(text, html.escape(text))

    def _scheduler_status_html(self, alive: bool) -> str:
        """
        Say whether a scheduler is running, and how to stop one that is.

        Args:
            alive (bool): Whether one is running.

        Returns:
            str: The paragraphs.
        """
        if not alive:
            if self._scheduler is not None:
                return ("<p class=\"banner\">The scheduler started here has stopped (exit "
                        f"{self._scheduler.poll()}); see <code>kalshi_scheduler.log</code>.</p>")
            return "<p><strong>The scheduler is not running.</strong></p>"
        pid = (self._scheduler.pid if self._own_scheduler_alive()
               else run_lock.scheduler_holder().pid)
        stop = (f" To stop it, run <code>kill {int(pid)}</code> in a terminal, between runs."
                if pid is not None else "")
        return ("<p class=\"ok\"><strong>The scheduler is running.</strong></p>\n"
                f"<p class=\"note\">It keeps running when this server stops.{stop}</p>")

    def _render_scheduler(self, current: LiveSettings | None, *, banner: str | None,
                          outdated: LiveDefaultsOutdated | None) -> str:
        """
        Build the scheduler page: its state, the Start scheduler button and the table of runs.

        Right under the scheduler's state, whether or not one is running: a
        red line when the live defaults in force hold a model whose file may
        not be used (_model_refusal: not exactly an entry of the models
        folder's list, read once for the page, or refused by
        config.check_model_pin). Start scheduler is then refused
        (_scheduler_blocker), since every run it started would stop before
        trading; with a usable model saved it is offered, and every
        scheduled run trades real money at that model's forecasts.

        Args:
            current (LiveSettings | None): The live defaults in force.
            banner (str | None): A notice to show above everything else.
            outdated (LiveDefaultsOutdated | None): The refusal of a file an
                older version saved, when that is at the path.

        Returns:
            str: The HTML page.
        """
        alive = self._own_scheduler_alive() or run_lock.scheduler_held()
        # The saved model is checked as a save or a run checks it, from one
        # reading of the models folder's list for this page
        refusal = _saved_model_refusal(current)
        blocker = self._scheduler_blocker(current, refusal)
        attention = self._attention()
        slot = _Slot("Start scheduler", "start-scheduler", "start",
                     None if blocker is None else blocker.html)
        nonce = secrets.token_hex(16)
        fingerprint = _fingerprint(current, outdated)
        form = [
            "<form method=\"post\" action=\"/scheduler\">",
            f"<input type=\"hidden\" name=\"fingerprint\" value=\"{fingerprint}\">"
            f"<input type=\"hidden\" name=\"nonce\" value=\"{nonce}\">"
            "<input type=\"hidden\" name=\"token\" value=\""
            f"{self._token(_SCHEDULER_PURPOSE, fingerprint, nonce, {})}\">"]
        if blocker is None:
            settings = current  # what every run the scheduler starts will trade
            form.append(f"<p class=\"money\">{html.escape(_SCHEDULER_MONEY_LINE)}</p>")
            form.append(f"<p class=\"note\">{html.escape(_run_times_text())}. "
                        f"Saved defaults: {html.escape(describe_live_settings(settings))}</p>")
            if attention is not None:
                form.append(f"<p class=\"banner\">{attention.html}</p>\n"
                            f"<p class=\"note\">{html.escape(_ATTENTION_CLEARS_NOTE)}</p>\n"
                            "<p><label><input type=\"checkbox\" name=\"ack_attention\" "
                            f"value=\"1\"> {html.escape(_ACK_LABEL)}</label></p>")
        form += [f"<p>{_slot_html(slot)}</p>", "</form>"]
        parts = ([f"<p class=\"banner\">{html.escape(banner)}</p>"] if banner else [])
        if outdated is not None:
            parts.append(_outdated_notice_html(outdated))
        parts.append(self._scheduler_status_html(alive))
        if refusal is not None:
            parts.append("<p class=\"banner\">" + html.escape(_SCHEDULER_MODEL_UNUSABLE.format(
                words=live_setting_text("model", current.model), why=refusal)) + "</p>")
        parts += ["\n".join(form), "<h2>Runs</h2>", _scheduled_table(alive=alive)]
        return _page("Scheduler", "\n".join(parts),
                     scripts=(_CONFIRM_JS,) if blocker is None else (),
                     refresh=DEFAULTS_SERVER_SCHEDULER_REFRESH_SECONDS if alive else None)

    def _get_scheduler(self) -> _Response:
        """
        Show the scheduler page.

        Returns:
            _Response: 200 with the page; 409 when the saved file is refused.
        """
        outdated = None
        try:
            current = _current_defaults()
        except LiveDefaultsOutdated as exc:
            current, outdated = None, exc
        except LiveDefaultsError as exc:
            return self._refused_file(exc)
        return _Response(200, self._render_scheduler(current, banner=None, outdated=outdated))

    def _post_scheduler(self, request: _Request) -> _Response:
        """
        Start the scheduler daemon, after the checks a Confirm and trade goes through.

        In order: the Origin and the form; the fingerprint, nonce, token and
        action, with no other field; a nonce already used; the saved file; the
        defaults still the ones the page was built on (else the page is shown
        again); the blockers; and the last real-money run's attention box.

        Args:
            request (_Request): The POST.

        Returns:
            _Response: 303 to /scheduler; 400, 403, 409 or 500 when refused or
                when the start fails.
        """
        form = self._read_form(request)
        if isinstance(form, _Response):
            return form
        signed = self._signed_fields(form, purpose=_SCHEDULER_PURPOSE,
                                     actions=_SCHEDULER_ACTIONS)
        if isinstance(signed, _Response):
            return signed
        posted_fingerprint, nonce, _, acked, _ = signed
        if form:
            return self._refuse(400, "Refused", f"The form holds fields it should not: "
                                f"{sorted(form)!r}.")
        used = self._used(nonce)
        if used is not None:
            return used
        try:
            current = _current_defaults()
        except LiveDefaultsError as exc:
            return self._refused_file(exc)
        if _fingerprint(current, None) != posted_fingerprint:
            return _Response(409, self._render_scheduler(
                current, banner=_STALE_BANNER, outdated=None))
        blocker = self._scheduler_blocker(current, _saved_model_refusal(current))
        if blocker is not None:
            return self._refuse(409, "Not started", f"{blocker.text}. Nothing was started.")
        if not acked and self._attention() is not None:
            return _Response(409, self._render_scheduler(
                current, banner=_ACK_BANNER, outdated=None))
        use = _NonceUse(None, "the request did not finish")
        self._used_nonces[nonce] = use
        try:
            self._start_scheduler()
        except (OSError, ValueError) as exc:
            logging.error("The scheduler could not be started: %s", _log_safe(str(exc)))
            use.outcome = "the scheduler could not be started"
            return _Response(500, _message_html(500, "The scheduler could not be started",
                                                f"The scheduler could not be started: {exc}."))
        use.path = "/scheduler"
        return _Response(303, _message_html(303, "Started", "The scheduler started; see "
                                            "/scheduler."), location="/scheduler")

    def _start_scheduler(self) -> None:
        """
        Start the scheduler daemon as its own process in a new session.

        With _start_run, one of the two places the server starts a process. It
        runs `python -m kalshi_betting.scheduler --log-file-only` from
        config.PROJECT_ROOT; anything it prints before its log is set up goes
        to daemon.out in the scheduled runs' folder. Its own session keeps
        Ctrl-C on this server, or closing its terminal, from reaching it.

        Raises:
            RuntimeError: When the server was built without a process starter.
            OSError, ValueError: When it cannot be started.
        """
        if self._start_process is None:
            raise RuntimeError(_NOT_STARTED_TO_TRADE)
        folder = config.PROJECT_ROOT / SCHEDULED_RUNS_DIRNAME
        folder.mkdir(parents=True, exist_ok=True)
        argv = [sys.executable, "-m", "kalshi_betting.scheduler", "--log-file-only"]
        with (folder / "daemon.out").open("wb") as output:
            # Its own session: Ctrl-C on this server never reaches the scheduler
            # or a run it is placing orders with
            self._scheduler = self._start_process(
                argv, cwd=config.PROJECT_ROOT, stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        logging.info("Started the scheduler, process %s", self._scheduler.pid)

    def _read_form(self, request: _Request) -> dict[str, list[str]] | _Response:
        """
        Check a POST comes from this server's own page as a form, and read its fields.

        Args:
            request (_Request): The POST.

        Returns:
            dict[str, list[str]] | _Response: The fields, or the refusal: 403
                for another Origin, 400 for a body that is not a readable form.
        """
        if request.origin not in self._origins:
            return self._refuse(403, "Refused", "A save or a run must come from this server's "
                                f"own page; its Origin was {request.origin!r}.")
        media = (request.content_type or "").split(";", 1)[0].strip().lower()
        if media != _FORM_TYPE:
            return self._refuse(400, "Refused", f"A save or a run must be a posted form, not "
                                f"{request.content_type!r}.")
        try:
            return _params(request.body.decode("ascii"))
        except ValueError as exc:
            return self._refuse(400, "Refused", f"The form cannot be read: {exc}")

    def _signed_fields(self, form: dict[str, list[str]], *, purpose: str = _CONFIRM_PURPOSE,
                       actions: tuple[str, ...] = _CONFIRM_ACTIONS,
                       ) -> tuple[str, str, str, bool, str | None] | _Response:
        """
        Take a form's signed fields and action out of it, check them, and check its token.

        Pops fingerprint, nonce, token, action, ack_attention and model_file,
        so what is left is the proposal. Each of the first three must be given
        once, as 64, 32 and 64 hex digits (else 403); the action once, as one
        of _CONFIRM_ACTIONS (else 400); ack_attention at most once, as "1"
        (else 400); model_file at most once (else 400). Then the token must
        sign the page's purpose (the trading page's unless another is given),
        this fingerprint, nonce and proposal, and the model file when one is
        given, for this server (else 403).

        Args:
            form (dict[str, list[str]]): The form's fields; changed in place.
            purpose (str): Keyword-only. The purpose the token must sign.
            actions (tuple[str, ...]): Keyword-only. The actions the form may name.

        Returns:
            tuple[str, str, str, bool, str | None] | _Response: (fingerprint,
                nonce, action, whether the attention box was ticked, the
                model file the page showed or None), or the refusal.
        """
        fingerprints, nonces, tokens = (form.pop("fingerprint", []), form.pop("nonce", []),
                                        form.pop("token", []))
        chosen, acks = form.pop("action", []), form.pop("ack_attention", [])
        model_files = form.pop("model_file", [])
        if not (len(fingerprints) == 1 and len(nonces) == 1 and len(tokens) == 1
                and _HEX64.fullmatch(fingerprints[0]) and _HEX32.fullmatch(nonces[0])
                and _HEX64.fullmatch(tokens[0])):
            return self._refuse(403, "Refused", "The form does not carry this server's "
                                "fingerprint, nonce and token.")
        if len(chosen) != 1 or chosen[0] not in actions:
            return self._refuse(400, "Refused", "The form must name one action of "
                                f"{', '.join(actions)}; it named {chosen!r}.")
        if acks not in ([], ["1"]):
            return self._refuse(400, "Refused", "The acknowledgement box's value cannot be read.")
        if len(model_files) > 1:
            return self._refuse(400, "Refused", "The form names the model file "
                                f"{len(model_files)} times.")
        fingerprint, nonce, token = fingerprints[0], nonces[0], tokens[0]
        model_file = model_files[0] if model_files else None
        expected = self._token(purpose, fingerprint, nonce, form, model_file)
        if not hmac.compare_digest(token.encode("ascii"), expected.encode("ascii")):
            return self._refuse(
                403, "Refused", "This page was issued by another server session or for "
                "another page, or its settings were changed after it was shown — open it "
                "again from the dashboard (or --seed).")
        return fingerprint, nonce, chosen[0], bool(acks), model_file

    def _used(self, nonce: str) -> _Response | None:
        """
        Answer a POST of a page whose button was already used, or None for a fresh page.

        Args:
            nonce (str): The page's nonce.

        Returns:
            _Response | None: A 303 to the page the first POST produced, or a
                409 saying what happened when it produced none; None when the
                nonce was never used.
        """
        use = self._used_nonces.get(nonce)
        if use is None:
            return None
        if use.path is not None:
            logging.info("A page's button was used again; sent to %s", use.path)
            return _Response(303, _message_html(303, "Already done", "This page's button was "
                                                f"already used; see {use.path}."),
                             location=use.path)
        return self._refuse(409, "Already used", f"This page's button was already used — "
                            f"{use.outcome}; open the page again from the dashboard.")

    def _post_confirm(self, request: _Request) -> _Response:
        """
        Save, trade or dry-run the proposal a trading page posted, after every check.

        In order: the Origin must be this server; the body must be a form;
        its fingerprint, nonce, token and action must be readable and the
        token must sign exactly these fields for this server's trading page;
        a nonce already used is sent to what it produced; the saved file must
        be usable (a file an older version saved counts as nothing in force,
        so a save replaces it); the proposal must be valid (a field it leaves
        out keeps the saved value, _kept_base); the defaults in force must
        still be the ones the page was built on (else the page is shown again
        against them). Three refusals wait for that last check: a per-category
        k table, or K by days values, the page names by its digest that
        neither the saved defaults nor the backtest's file holds any more
        (_TableGone, _DaysGone), and a model
        file the page names by its fingerprint that neither the saved
        defaults nor the models folder's list holds (_ModelGone), each raised
        only when no other rule refuses the proposal. When the defaults
        changed since the page was built (another save replaced the table or
        model it named), the page cannot be shown again as it was, so the
        trading page shows the saved values as they are (_home_page), with
        the stale banner and one naming the table or the model; otherwise it
        is refused (400), as a table file replaced by a new backtest since
        the page was built is. Then the model file the page showed (its
        form's model_file, signed with the page) must be the file the
        proposal's model fingerprint names now: when the models folder's
        list was rewritten in between to give that fingerprint another file,
        the page is shown again (409) with the model as it reads now,
        nothing saved or run and the nonce not used. Then, when the proposal
        turns model mode on, for every action: the pin must be exactly an entry of the models
        folder's list and its file must pass config.check_model_pin
        (_model_refusal), else 409, with nothing saved or run and the nonce
        not used, so the same page works again once the file is put right.
        A proposal with model mode off is never checked, so turning model
        mode off works even when the saved pin's file is gone. The server
        reads the backtest's two table files and the models folder's list once
        each for the request, so the proposal, its own list check and any
        page shown again see one of each (config.check_model_pin reads the
        list once more for itself). Then, for "trade" and "dry_run": refused
        while a run is blocked, "dry_run" while no defaults are saved, and
        "trade" while the last real-money run needs attention and its box is
        not ticked — every one of these before anything is saved. Only then is the nonce marked
        used. The saved file is written (the one write of it) only when the
        proposal changes something and the action is "save" or "trade": a
        save or a trade of unchanged settings keeps the file, its save time
        and source note as they are, and a dry run never writes. "save" is
        sent to /saved (to /saved?unchanged=1 when it wrote nothing), and
        "trade" and "dry_run" start the run with the proposal's settings and
        are sent to its page.

        Args:
            request (_Request): The POST.

        Returns:
            _Response: 303 to /saved, /saved?unchanged=1 or /runs/<id>; 400,
                403, 409 or 500 when refused or when the save or the start
                fails.
        """
        form = self._read_form(request)
        if isinstance(form, _Response):
            return form
        signed = self._signed_fields(form)
        if isinstance(signed, _Response):
            return signed
        posted_fingerprint, nonce, action, acked, shown_file = signed
        used = self._used(nonce)
        if used is not None:
            return used
        outdated = None
        try:
            current = _current_defaults()
        except LiveDefaultsOutdated as exc:
            # Saved by an older version: nothing is in force, and a save here
            # replaces it; a run still needs every check below (a dry run
            # needs saved defaults, so it is refused until the save)
            current, outdated = None, exc
        except LiveDefaultsError as exc:
            return self._refused_file(exc)
        base = _kept_base(current, outdated)
        stale = _fingerprint(current, outdated) != posted_fingerprint
        # The backtest's latest per-category k table, read once for this
        # request, so the proposal's digest and any page shown again see one file
        latest = _backtest_table()
        # Its latest K by days values, read once for this request too
        latest_days = _backtest_days()
        # The models folder's list, read once for this request too, so the
        # proposal's fingerprint and the model check below see one list
        models = _model_list()
        try:
            # A left-out field keeps the saved value, an outdated file's included
            settings, source = _proposal(form, base, table_file=latest, days_file=latest_days,
                                         models=models)
        except (_TableGone, _ModelGone) as exc:
            # The page named a per-category k table or K by days values no
            # longer saved nor the backtest's latest, or a model file neither
            # saved nor listed, and broke no other rule
            if not stale:
                return self._refuse(400, "These settings cannot be saved", str(exc))
            # Another save replaced the defaults (and the table or model) the
            # page was built on, so it cannot be shown again as it was: the
            # trading page shows the defaults in force as they are, saying
            # why, never the page's other values with per-category k or model
            # mode switched under them
            what, banner = _gone_words(exc)
            logging.warning("Refused a POST from a page built on other live defaults whose "
                            "%s is gone; showing the defaults in force: %s", what,
                            _log_safe(str(exc)))
            return self._home_page(409, current, outdated, banner=f"{_STALE_BANNER} {banner}",
                                   table_file=latest, days_file=latest_days, models=models)
        except ValueError as exc:
            return self._refuse(400, "These settings cannot be saved", str(exc))
        if stale:
            logging.warning("Refused a POST from a page built on other live defaults; "
                            "showing it again against the defaults in force")
            return _Response(409, self._render_confirm(current, settings=settings, source=source,
                                                       params=form, banner=_STALE_BANNER,
                                                       outdated=outdated, table_file=latest,
                                                       days_file=latest_days, models=models))
        now_file = None if settings.model is None else settings.model.file
        if shown_file != now_file:
            # The page named its model by fingerprint and showed (and signed)
            # one file; the list read now gives that fingerprint another file
            # (the list was rewritten in between), so what would be saved or
            # run is not what the page showed. The page is shown again with
            # the model as it reads now; the nonce stays unused
            banner = (_MODEL_SHOWN_CHANGED.format(digest=settings.model.digest[:8],
                                                  shown=shown_file, now=now_file)
                      if shown_file is not None and now_file is not None
                      else _MODEL_SHOWN_MISSING)
            logging.warning("Refused a POST whose model file is not the one its page showed "
                            "(%s, now %s); showing it again", _log_safe(str(shown_file)),
                            _log_safe(str(now_file)))
            return _Response(409, self._render_confirm(current, settings=settings, source=source,
                                                       params=form, banner=banner,
                                                       outdated=outdated, table_file=latest,
                                                       days_file=latest_days, models=models))
        if settings.model is not None:
            # A model is saved, traded or dry-run only while its file is
            # exactly an entry of the list read for this request and passes
            # config's check of a pinned file; nothing is saved or run, and
            # the nonce stays unused, when it does not. Model mode off is
            # never checked, so a proposal turning it off always goes ahead
            refusal = _model_refusal(settings.model, models)
            if refusal is not None:
                return self._refuse(
                    409, "This model cannot be used",
                    f"The model {live_setting_text('model', settings.model)} cannot be used: "
                    f"{refusal}. Nothing was saved or traded.")
        # Whether any toggle differs from the defaults in force (with none in
        # force, every one does)
        changes = any(changed for *_, changed in live_settings_changes(current, settings))
        dry_run = action == "dry_run"
        if action != "save":
            blocker = self._run_blocker(dry_run=dry_run)
            if blocker is not None:
                return self._refuse(409, "Not started",
                                    f"{blocker.text}. Nothing was saved or traded.")
            if dry_run and current is None:
                return self._refuse(409, "Save these first",
                                    "A dry run needs saved live defaults — save these first. "
                                    "Nothing was saved or traded.")
            if not dry_run and not acked and self._attention() is not None:
                logging.warning("Refused Confirm and trade: the last real-money run needs "
                                "attention and its box was not ticked")
                return _Response(409, self._render_confirm(
                    current, settings=settings, source=source, params=form,
                    banner=_ACK_BANNER, outdated=outdated, table_file=latest,
                    days_file=latest_days, models=models))
        # Every check has passed: from here this page's button counts as used
        use = _NonceUse(None, "the request did not finish")
        self._used_nonces[nonce] = use
        saved = False
        # Written only when something changes: a save or a trade of unchanged
        # settings keeps the file (its save time and source note) as it is,
        # and a dry run never writes
        if changes and not dry_run:
            try:
                # The one write of the saved file: config parses the text as a
                # live run will before writing it, then reads it back
                save_live_defaults(settings, source=source)
            except LiveDefaultsError as exc:
                # The message says what happened: refused before writing, a
                # failed write that left the old file, or a write whose flush
                # failed
                logging.error("Saving the live defaults failed: %s", _log_safe(str(exc)))
                use.outcome = "saving the live defaults failed, so nothing was traded"
                return _Response(500, _message_html(500, "Saving the live defaults failed",
                                                    f"{exc}. Nothing was traded."))
            saved = True
            # Marked "(default: X)" against the defaults this save replaced
            logging.info("Saved live defaults to %s: %s", config.LIVE_DEFAULTS_FILE,
                         _log_safe(describe_live_settings(settings, current or settings)))
        if action == "save":
            use.path = "/saved" if saved else f"/saved?{_UNCHANGED_QUERY}"
            title, text = (("Saved", "The live defaults were saved") if saved
                           else ("Nothing changed", "Nothing changed, so nothing was written"))
            return _Response(303, _message_html(303, title, f"{text}; see {use.path}."),
                             location=use.path)
        if saved:
            note = _SAVED_NOTE
        elif dry_run:
            note = _DRY_RUN_SAVED_NOTE
        else:
            # Nothing changed, so the defaults in force are what runs (current is
            # never None here: with nothing saved, every setting counts as changed)
            note = _NOTHING_SAVED_NOTE.format(origin=current.origin)
        return self._launch(use, settings=settings, dry_run=dry_run, saved_note=note,
                            saved=saved)

    def _launch(self, use: _NonceUse, *, settings: LiveSettings, dry_run: bool,
                saved_note: str, saved: bool) -> _Response:
        """
        Start a run and answer the POST that asked for it.

        Args:
            use (_NonceUse): The page's nonce record, given the run's page on success.
            settings (LiveSettings): The run's settings.
            dry_run (bool): Whether it sends no orders.
            saved_note (str): What happened to the live defaults before it.
            saved (bool): Whether this POST saved new defaults.

        Returns:
            _Response: 303 to the run's page, or 500 when it could not be
                started (naming the saved defaults when they were saved).
        """
        try:
            run = self._start_run(settings=settings, dry_run=dry_run, saved_note=saved_note)
        except (OSError, ValueError) as exc:
            logging.error("The run could not be started: %s", _log_safe(str(exc)))
            use.outcome = ("the run could not be started"
                           + ("; the new defaults were saved" if saved else ""))
            return _Response(500, _message_html(
                500, "The run could not be started",
                f"The run could not be started: {exc}."
                + (" The new defaults were saved." if saved else "")))
        path = f"/runs/{run.run_id}"
        use.path = path
        return _Response(303, _message_html(303, "Started", f"The run started; see {path}."),
                         location=path)

    def _start_run(self, *, settings: LiveSettings, dry_run: bool, saved_note: str) -> _Run:
        """
        Start one live trading run: main.py in production, as its own process in a new session.

        The one place the server starts a process. It makes the run's folder
        under config.LIVE_RUNS_DIR, writes run.json (what the run is) before
        anything starts, locks output.log and starts
        `python -m kalshi_betting.main --mode prod` with all seventeen toggles as
        flags (config.live_settings_argv), --result-file in the folder and,
        for a dry run, --dry-run, from config.PROJECT_ROOT, its output going
        to output.log. The process inherits the lock through its output, so
        _run_alive can tell it is still going however long it runs, even after
        the server restarts.
        Its own session keeps Ctrl-C on this server, or closing its terminal,
        from reaching it.

        Args:
            settings (LiveSettings): The run's settings.
            dry_run (bool): Whether it sends no orders.
            saved_note (str): What happened to the live defaults before it.

        Returns:
            _Run: The run, remembered by this server.

        Raises:
            RuntimeError: When the server was built without a process starter.
            OSError, ValueError: When the folder or the first run.json
                cannot be made (nothing is left behind), or when the process
                cannot be started (run.json then records why, as start_error,
                best effort).
        """
        if self._start_process is None:
            raise RuntimeError(_NOT_STARTED_TO_TRADE)
        run_id = secrets.token_hex(8)
        started = datetime.now(UTC)
        folder = config.LIVE_RUNS_DIR / f"{started.strftime(_FOLDER_TIME)}-{run_id}"
        folder.mkdir(parents=True)
        # All seventeen toggles as flags, so the run trades exactly these settings
        argv = [sys.executable, "-m", "kalshi_betting.main", "--mode", "prod",
                *live_settings_argv(settings), "--result-file", str(folder / _RESULT_NAME)]
        if dry_run:
            argv.append("--dry-run")
        # Named by its words in the "Live settings:" line, as the run logs them
        settings_text = describe_live_settings(settings)
        record = {"run_id": run_id, "dry_run": dry_run, "argv": argv,
                  "settings": settings_text, "started_at": started.strftime(_TIME),
                  "saved_note": saved_note}
        # What the run is, written before it starts: a failure here starts nothing
        try:
            _write_json(folder / _RUN_NAME, record)
        except BaseException:
            try:
                folder.rmdir()
            except OSError:
                pass
            raise
        try:
            with (folder / _OUTPUT_NAME).open("wb") as output:
                # The run inherits this lock through its output, so the lock marks
                # it alive until it ends, however it ends, even across a server restart
                fcntl.flock(output.fileno(), fcntl.LOCK_EX)
                # Its own session: Ctrl-C on this server, or closing its terminal,
                # never reaches a run that is placing orders
                process = self._start_process(
                    argv, cwd=config.PROJECT_ROOT, stdin=subprocess.DEVNULL,
                    stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        except Exception as exc:
            try:
                _write_json(folder / _RUN_NAME, {**record, "start_error": str(exc)})
            except Exception:
                logging.warning("Could not record in %s that the run did not start", folder)
            raise
        run = _Run(run_id=run_id, folder=folder, process=process, dry_run=dry_run,
                   settings_text=settings_text, started_at=started, saved_note=saved_note,
                   pid=process.pid)
        self._runs[run_id] = run
        try:
            _write_json(folder / _RUN_NAME, {**record, "pid": process.pid})
        except Exception as exc:
            # Only the pid is lost; the run is going and its page works without it
            logging.warning("Could not add the process id to %s: %s", folder / _RUN_NAME, exc)
        logging.info("Started a live trading run (%s), process %s: %s; its folder is %s",
                     "dry run" if dry_run else "real orders", process.pid,
                     _log_safe(settings_text), folder)
        return run


class _Handler(BaseHTTPRequestHandler):
    """
    The socket side: reads one request, hands it to the server's _App, sends the answer.

    A connection that sends nothing is dropped after `timeout` seconds, so
    one silent browser connection cannot hold the one-request-at-a-time
    server. A request over DEFAULTS_SERVER_MAX_REQUEST_BYTES (path plus
    body) is refused before its body is read. Methods other than GET and
    POST get 501, and a request the base class cannot read (a malformed or
    over-long request line, unreadable headers) its own 400, 414, 431 or
    505; send_error sends each as this server's refusal page, with the same
    headers as every other answer.
    """

    timeout = DEFAULTS_SERVER_SOCKET_TIMEOUT_SECONDS
    server_version = "KalshiDefaultsServer"
    sys_version = ""

    def do_GET(self) -> None:
        """
        Answer a GET, refusing one whose path is over the size limit (413).

        Returns:
            None
        """
        if len(self.path) > DEFAULTS_SERVER_MAX_REQUEST_BYTES:
            self._send(self._too_large())
            return
        self._serve(b"")

    def do_POST(self) -> None:
        """
        Read a POST's body, within the size limit, and answer it.

        The Content-Length header must be given once, as plain digits: a
        missing one is 411, an unreadable one 400, and one that would take
        the request over DEFAULTS_SERVER_MAX_REQUEST_BYTES 413, all before
        any of the body is read. A body shorter than its stated length is 400.

        Returns:
            None
        """
        lengths = self.headers.get_all("Content-Length") or []
        if not lengths:
            self._send(_Response(411, _message_html(
                411, "Refused", "A save or a run must say how long its form is.")))
            return
        text = lengths[0].strip()
        if len(lengths) > 1 or not _DIGITS.fullmatch(text):
            self._send(_Response(400, _message_html(
                400, "Refused", "The form's length cannot be read.")))
            return
        # A length with more digits (leading zeros aside) than the limit is
        # over it, so int() is never asked to read one (it refuses a string
        # of more than a few thousand digits)
        significant = text.lstrip("0") or "0"
        if len(significant) > len(str(DEFAULTS_SERVER_MAX_REQUEST_BYTES)):
            self._send(self._too_large())
            return
        length = int(significant)
        if len(self.path) + length > DEFAULTS_SERVER_MAX_REQUEST_BYTES:
            self._send(self._too_large())
            return
        body = self.rfile.read(length)
        if len(body) != length:
            self._send(_Response(400, _message_html(
                400, "Refused", "The form ended before its stated length.")))
            return
        self._serve(body)

    def _too_large(self) -> _Response:
        """
        Build the 413 answer to a request over the size limit.

        Returns:
            _Response: The 413 page.
        """
        return _Response(413, _message_html(
            413, "Refused", f"A request may hold at most {DEFAULTS_SERVER_MAX_REQUEST_BYTES} "
            "bytes."))

    def _app(self) -> _App:
        """
        Return the server's _App, making one for its port on first use.

        One made here has no process starter, so it refuses every run; main()
        sets the server's own before serving.

        Returns:
            _App: The one _App of this server.
        """
        app = getattr(self.server, "defaults_app", None)
        if app is None:
            app = _App(self.server.server_address[1])
            self.server.defaults_app = app
        return app

    def _header(self, name: str) -> str | None:
        """
        Read a header given exactly once.

        Args:
            name (str): The header's name.

        Returns:
            str | None: Its value, or None when it is missing or given more than once.
        """
        values = self.headers.get_all(name) or []
        return values[0] if len(values) == 1 else None

    def _serve(self, body: bytes) -> None:
        """
        Answer the request with its body read.

        Any exception out of the application is logged and answered with a
        500 page, so one bad request cannot stop the server.

        Args:
            body (bytes): The request body (empty for a GET).

        Returns:
            None
        """
        request = _Request(method=self.command, target=self.path, host=self._header("Host"),
                           origin=self._header("Origin"),
                           content_type=self._header("Content-Type"), body=body)
        try:
            response = self._app().handle(request)
        except Exception:
            logging.exception("The defaults server failed on %s %s", self.command,
                              _log_safe(self.path))
            response = _Response(500, _message_html(
                500, "Server error", "Something went wrong answering this request; the "
                "server's log has the details."))
        self._send(response)

    def _send(self, response: _Response) -> None:
        """
        Send a response with its status line and headers.

        The base class sends no status line or headers to a request it reads
        as HTTP/0.9 (a request line with no version, or one it could not
        read); every answer here is sent as this server's HTTP/1.0 instead, so
        each carries the five headers. A HEAD answer has no body.

        Args:
            response (_Response): The response.

        Returns:
            None
        """
        if self.request_version == "HTTP/0.9":
            self.request_version = self.protocol_version
        body = response.body.encode("utf-8")
        self.send_response(response.status)
        for name, value in _response_headers(response):
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error(self, code: int, message: str | None = None,
                   explain: str | None = None) -> None:
        """
        Answer a request the base class refuses before the application sees it.

        The base class calls this for a method with no do_ method here (501),
        a malformed or over-long request line (400, 414), headers it cannot
        read (400, 431) and an HTTP version it does not speak (505). The answer
        is this server's refusal page, sent through _send with the same five
        headers as every other, and the connection is then closed.

        Args:
            code (int): The HTTP status.
            message (str | None): The base class's short reason, shown on the
                page (escaped); None shows the status's own phrase.
            explain (str | None): The base class's longer explanation; not shown.

        Returns:
            None
        """
        self.log_error("code %d, message %s", code, message)
        self.close_connection = True
        self._send(_Response(code, _message_html(
            code, "Refused", message or HTTPStatus(code).phrase)))

    def log_message(self, format: str, *args) -> None:
        """
        Log one line about a request through the logging module, made safe first.

        The base class calls it for every request it answers and every error
        it meets; each non-printable character (a newline in a crafted path,
        say) is written as its escape, so one request is always one line.

        Args:
            format (str): The base class's format string.
            *args: Its arguments.

        Returns:
            None
        """
        logging.info("%s", _log_safe(f"{self.address_string()} {format % args}"))


def _setup_logging(log_path: Path | None) -> None:
    """
    Log to the console and, when given one, to a rotating file.

    5 MB across 3 backups, like main.py's and scheduler.py's own logs; the
    file is only created on the first record.

    Args:
        log_path (Path | None): The log file; None logs to the console only
            (a start that found this checkout's server already running
            leaves the log file to that server).

    Returns:
        None
    """
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_path is not None:
        handlers.append(logging.handlers.RotatingFileHandler(
            log_path, maxBytes=5 * 1024 * 1024, backupCount=3, delay=True,
        ))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
    )


def _code_fingerprint() -> str:
    """
    Fingerprint this package's Python code as it is on disk now.

    A SHA-256 over every .py file in the package's own folder, in name
    order, each as its name and then its length and bytes. Only the code
    counts: a change to the docs, the tests or a saved file leaves it as it
    is. A file that cannot be read counts as its name and the error's type,
    and a folder that cannot be listed as no files, so it never raises.

    Returns:
        str: The fingerprint, 64 hex digits.
    """
    digest = hashlib.sha256()
    folder = Path(__file__).resolve().parent
    try:
        files = sorted(folder.glob("*.py"))
    except OSError:
        files = []
    for path in files:
        digest.update(path.name.encode("utf-8") + b"\0")
        try:
            data = path.read_bytes()
        except OSError as exc:
            data = f"unreadable: {type(exc).__name__}".encode()
        digest.update(len(data).to_bytes(8, "big") + data)
    return digest.hexdigest()


# The fingerprint of the code this process loaded, taken when this module is
# imported (for the server, as it starts). GET /checkout reports it, so a
# second start can tell a server left running across a code change
_LOADED_CODE = _code_fingerprint()


@dataclass(frozen=True)
class _RunningServer:
    """
    What the defaults server already on the port says about itself (GET /checkout).

    Attributes:
        project_root (str): The resolved checkout root it serves.
        code (str | None): The fingerprint of the code it loaded
            (_code_fingerprint); None when its answer carries none.
    """
    project_root: str
    code: str | None


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect handler that follows none: an answer must come from the listener itself."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """
        Refuse every redirect, so urllib raises HTTPError for the 3xx instead.

        Args:
            req (urllib.request.Request): The request that was answered.
            fp: The answer's body.
            code (int): The 3xx status.
            msg (str): The status's reason.
            headers: The answer's headers.
            newurl (str): Where the answer points.

        Returns:
            None: Never a new request.
        """
        return None


def _running_checkout(base: str) -> _RunningServer | None:
    """
    Ask the server listening at base which checkout it serves, or None when it gives no such answer.

    One GET of base/checkout, through no proxy and following no redirect,
    with a DEFAULTS_SERVER_CHECKOUT_TIMEOUT_SECONDS timeout on the connection
    and on each read, reading at most DEFAULTS_SERVER_CHECKOUT_MAX_BYTES.
    Only a success status whose body is a JSON object with a non-empty
    string "project_root" counts as an answer; anything else — no listener,
    a timeout, an error or redirect status, a longer body, or a body that is
    not that JSON (one nested too deeply to parse included) — is None. The
    answer's "code" is kept when it is a string, else read as None. It never
    raises.

    Args:
        base (str): The server's address, "http://host:port".

    Returns:
        _RunningServer | None: The resolved checkout root the server names
            and the fingerprint of the code it loaded; None when the listener
            is not a defaults server that answers.
    """
    # No proxy (the address is loopback) and no redirect followed
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects)
    try:
        with opener.open(f"{base}/checkout",
                         timeout=DEFAULTS_SERVER_CHECKOUT_TIMEOUT_SECONDS) as answer:
            body = answer.read(DEFAULTS_SERVER_CHECKOUT_MAX_BYTES + 1)
        if len(body) > DEFAULTS_SERVER_CHECKOUT_MAX_BYTES:
            return None
        record = json.loads(body.decode("utf-8"))
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        return None
    if not isinstance(record, dict):
        return None
    root, code = record.get("project_root"), record.get("code")
    if not isinstance(root, str) or not root:
        return None
    return _RunningServer(project_root=root, code=code if isinstance(code, str) else None)


def _start_page(base: str, *, seed: bool) -> tuple[str, int, str]:
    """
    Choose the page a start opens, and what it logs about that page.

    With seed, the trading page proposing LIVE_DEFAULTS_SEED. Otherwise the
    trading page with no address fields, which proposes the live defaults in
    force (_home_query).

    Args:
        base (str): The server's address, "http://host:port".
        seed (bool): Whether this start was asked to propose the seed values.

    Returns:
        tuple[str, int, str]: The address to open, the log level and the
            message to log about it.
    """
    if seed:
        url = f"{base}/confirm?{_seed_query()}"
        return url, logging.INFO, f"Seed values: open {url} to review and confirm them"
    url = f"{base}/confirm"
    return (url, logging.INFO,
            f"Trading page: open {url} to review the live defaults and trade from them")


def _open_start_page(base: str, *, seed: bool, no_browser: bool) -> None:
    """
    Log the page this start is for and, unless told not to, open it in the browser.

    Args:
        base (str): The server's address, "http://host:port".
        seed (bool): Whether this start was asked to propose the seed values.
        no_browser (bool): Whether to open nothing and only log the address.

    Returns:
        None
    """
    url, level, message = _start_page(base, seed=seed)
    logging.log(level, "%s", message)
    if not no_browser:
        webbrowser.open(url)


def _reuse_running_server(parser: argparse.ArgumentParser, base: str, *, seed: bool,
                          no_browser: bool) -> None:
    """
    Answer a start whose port is taken: reopen this checkout's running server's page, or refuse.

    It binds nothing and starts nothing — no second server, no run. When the
    listener answers GET /checkout with this checkout's resolved root and
    the fingerprint of this checkout's code now (_code_fingerprint), it
    logs that this checkout's server is already running and opens the page
    this start asked for (the seed page with seed; else the trading page),
    unless no_browser. When the listener names another
    checkout, names this one with other code (a server left running across
    a code change, whose pages would check and start runs with that older
    code) or gives no such answer, the start is refused.

    Args:
        parser (argparse.ArgumentParser): main()'s parser, for its error exit.
        base (str): The server's address, "http://host:port".
        seed (bool): Whether this start was asked to propose the seed values.
        no_browser (bool): Whether to open nothing and only log the address.

    Returns:
        None: When this checkout's server is running (the caller then exits 0).

    Raises:
        SystemExit: Status 2 (parser.error) when the port is held by another
            checkout's defaults server, by this checkout's server running
            other code, or by something that is not a defaults server.
    """
    running = _running_checkout(base)
    if running is None:
        parser.error(f"port {DEFAULTS_SERVER_PORT} is in use — stop the other server, "
                     "or change config.DEFAULTS_SERVER_PORT and start ./start_dashboard.sh "
                     "again (the live dashboard reads it when it starts)")
    if running.project_root != str(config.PROJECT_ROOT.resolve()):
        parser.error(f"port {DEFAULTS_SERVER_PORT} is served by the defaults server of "
                     f"{_log_safe(running.project_root)} — stop it (Ctrl-C in its terminal) "
                     "before starting this checkout's")
    if running.code != _code_fingerprint():
        parser.error(f"port {DEFAULTS_SERVER_PORT} is served by this checkout's defaults "
                     "server, but it is running code from before a change to this "
                     "checkout — stop it (Ctrl-C in its terminal) and start it again")
    # The running server keeps its own log file; this short start logs to the terminal
    _setup_logging(None)
    logging.info("This checkout's defaults server is already running at %s/", base)
    _open_start_page(base, seed=seed, no_browser=no_browser)


def main(argv: list[str] | None = None) -> None:
    """
    Run the defaults server until Ctrl-C, or reopen this checkout's server's page.

    It turns Ctrl-C back on first (start_dashboard.sh starts it in the
    background, where a job begins with Ctrl-C ignored), then binds
    DEFAULTS_SERVER_HOST:DEFAULTS_SERVER_PORT. When the port is taken it
    binds nothing and starts nothing: if the listener is this
    checkout's own defaults server running this checkout's current code (its
    GET /checkout names this resolved PROJECT_ROOT and this code's
    fingerprint), it opens the page asked for and returns; if it is that
    server running older code, another checkout's server, or not a defaults
    server, it exits 2 before anything is logged. Otherwise it logs where it
    saves and the live defaults in force. Its _App is built with
    subprocess.Popen as its process starter, the one place that is given, so
    its pages can start runs. With --seed it opens the trading page
    proposing LIVE_DEFAULTS_SEED; otherwise it opens the trading page on the
    live defaults in force. --no-browser only logs the address. When it stops, each run it started that is still
    going gets a WARNING: the run keeps going on its own.

    Args:
        argv (list[str] | None): The arguments; None (default) reads the
            command line.

    Returns:
        None

    Raises:
        SystemExit: Status 2 when the port is held by anything but this
            checkout's defaults server running this checkout's current code,
            or an argument is invalid.
        OSError: When the port cannot be bound for another reason.
    """
    parser = argparse.ArgumentParser(
        prog="python3 -m kalshi_betting.defaults_server",
        description="Serve the pages that save the live trading defaults "
                    "(live_defaults.json), which every live run starts from, and that run "
                    "the live bot with them. When this checkout's server is already "
                    "running, open its page again instead.",
    )
    parser.add_argument(
        "--seed", action="store_true",
        help="Open the trading page proposing the seed values "
             "(config.LIVE_DEFAULTS_SEED) for a first save",
    )
    parser.add_argument(
        "--no-browser", action="store_true",
        help="Open nothing; only log the address to open",
    )
    args = parser.parse_args(argv)
    # start_dashboard.sh starts it in the background, where a job begins with
    # Ctrl-C ignored; Ctrl-C must stop it through the KeyboardInterrupt below,
    # so the runs still going are named
    signal.signal(signal.SIGINT, signal.default_int_handler)
    base = f"http://{DEFAULTS_SERVER_HOST}:{DEFAULTS_SERVER_PORT}"
    try:
        # One request at a time, so two saves or two starts can never interleave
        server = HTTPServer((DEFAULTS_SERVER_HOST, DEFAULTS_SERVER_PORT), _Handler)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise
        _reuse_running_server(parser, base, seed=args.seed, no_browser=args.no_browser)
        return
    # The one process starter any _App is given: this server's pages start runs
    app = _App(DEFAULTS_SERVER_PORT, start_process=subprocess.Popen)
    server.defaults_app = app
    _setup_logging(config.PROJECT_ROOT / _LOG_NAME)
    logging.info("Defaults server at %s/ — it saves the live defaults to %s and trades them "
                 "at %s/confirm. Ctrl-C stops it; stop it when you are done.", base,
                 config.LIVE_DEFAULTS_FILE, base)
    try:
        settings = _current_defaults()
    except LiveDefaultsOutdated as exc:
        # Saved by an older version: every live run refuses it, and a page here saves it again
        if exc.proposal is None:
            logging.warning("The saved live defaults were saved %s, and every "
                            "live run refuses them (%s): open %s/ and save new ones; a save "
                            "replaces the file", _outdated_when(exc), exc, base)
        else:
            logging.warning("The saved live defaults were saved %s, and every "
                            "live run refuses them until they are saved again: open %s/confirm?%s "
                            "to review their values (read as %s) and save them; do not delete "
                            "the file%s", _outdated_when(exc), base, _settings_query(exc.proposal),
                            _outdated_reading(exc), _widening_log_text(exc))
    except LiveDefaultsError as exc:
        logging.warning("The saved live defaults are refused (%s): fix or delete the file "
                        "before saving new ones here", exc)
    else:
        if settings is None:
            logging.info("No live defaults are saved: live runs refuse to start until they are")
        else:
            # Every toggle, in the words a live run's "Live settings:" line uses
            logging.info("Live defaults in force: %s — %s", settings.origin,
                         describe_live_settings(settings))
    _open_start_page(base, seed=args.seed, no_browser=args.no_browser)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logging.info("Defaults server stopped")
    finally:
        server.server_close()
        for run in app._runs.values():
            if run.process is not None and run.process.poll() is None:
                logging.warning("A live trading run started here is still running (process "
                                "%s); it keeps running on its own — its result will be in %s",
                                run.process.pid, run.folder)
        if app._own_scheduler_alive():
            logging.warning("The scheduler started here is still running (process %s); it "
                            "keeps running and trading on its own", app._scheduler.pid)


if __name__ == "__main__":
    main()
