"""
File: main.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Runs the live trading bot from the command line. Dev mode scans the
    sandbox exchange and writes a simulation to Excel. Prod mode scans the
    real exchange, finds pairs of contracts to trade (time-series pairs: one
    question at two deadlines, bought YES on the earlier market and NO on the
    later), sizes each trade with the Kelly rule (a formula for how much of
    the money to bet), sends the orders and adds the results to the Excel
    trade log. The exit code tells the scheduler how the run went (the EXIT_*
    constants in config.py); an unexpected error exits 1.

    A production run sizes each trade on the account's portfolio value (the
    cash on every exchange shard plus what Kalshi says the open positions are
    worth) but never spends more than the cash. The minimum-balance check
    reads the portfolio value. Dev mode holds nothing, so its virtual
    --sandbox-balance counts as both.

    Kalshi's value of the open positions counts only when the contracts held
    can back it: a contract pays at most $1 if it wins
    (config.CONTRACT_PAYOUT_DOLLARS), so a larger value, or one the positions
    listing cannot be checked against, is refused with a WARNING and the run
    sizes on the cash alone (_checked_positions_value). A value of 0 is always
    kept: it adds nothing. A value more than the listed contracts can be
    worth, or a listing cut short, means the listing may leave out a held
    market, so the run buys no time-series pair (exit 40).

    main() exits 2 before logging starts if config.ORDER_API_VERSION is not
    "v2". A production run that sends orders takes the machine-wide live-run
    lock (run_lock) before it builds a client and holds it until main() ends,
    so two such runs never trade at once; if another run holds it, this one
    exits 50 without making any request. Dry runs and dev runs skip the lock.
    Once it holds the lock, such a run starts config.KEEP_AWAKE_COMMAND
    (macOS's caffeinate) to keep the Mac from idling to sleep until the run's
    process exits (_keep_mac_awake); a run on which it cannot start logs a
    WARNING and goes on, and a run whose caffeinate ended early logs a
    WARNING when it ends.

    With --result-file PATH (prod only) the run deletes any file at PATH, then
    writes a JSON summary there when it ends: its exit code, closing line,
    balances, whether it began sending orders, each sale's outcome, each pair's
    outcome with the Kalshi category and tag it is filed under, its warnings
    and any error. A usage error before logging starts, or a kill signal,
    leaves no file, so a caller reads the exit code first.

    The live settings come from the saved live defaults (live_defaults.json);
    a toggle flag overrides one of them for this run only. With no saved
    file, a refused file or a bad flag, the run exits 2 before logging
    anything; it never falls back to config.py's values. The scheduler passes
    no toggle flags. Between finding pairs and pricing them,
    _filter_by_category trims the list. Model mode (LiveSettings.model, from
    the saved live defaults or --model) runs in every run mode, real-money
    runs and scheduled runs included: main() loads the pinned model file
    right after the settings are resolved, before logging or any request
    (model_live.load_pinned_model; a file it refuses is exit 2, and nothing
    is traded). In model mode each priced pair is scored with the model
    (model_live.score_pairs) and sized at its chance of paying, a pair it
    does not score is not bought, and a production run hands its Kelly
    trims a scorer for each held pair (model_live.HeldScorer); both read
    each market's hourly candles at most once, at one scoring hour per run.

    Every run reads Kalshi's /series listing once, just before the market
    fetch: the category/tag filter and the run summary file each pair under
    its series' category and first tag from it (_pair_labels), and no market
    in an excluded category or tag is bought, as either leg
    (_market_exclusion). With per-category k on, each pair the run may buy
    or add to is also filed under its listed category (_with_categories,
    through historical.listed_category), the row of the run's k table its k
    is read from, and a Kelly trim files each held pair the same way
    (seller.plan_trims); with it off, no pair carries a category
    (CandidatePair.category) and a held pair's category changes nothing.
    With K by days on (LiveSettings.k_by_days) a pair's k is read instead
    from the days between its two deadlines, which scanner counts, and no
    category is read for it.
    The same listing's fee multipliers are read beside it
    (historical.load_series_fee_multipliers) and set on each market as
    _fee_multiplier (_attach_fee_multipliers), which prices that market's
    leg fees (scanner.leg_fee_multipliers) and the fees of a sale on it
    (scanner.market_fee_multiplier) when config.CONFIRMED_FEE_MULTIPLIERS
    holds it; any other multiplier is charged as the full fee. That is why
    every market's multiplier is set before the sale block as well as before
    the finder.

    A production run with sell_at set sells, before it buys, each held position
    (an exact held pair, or a lone held market whose partner has paid out)
    that has stayed at or above that share of its potential profit (what it
    pays if it wins, less its cost); see CLAUDE.md, live selling.

    A production run with rebalance on also sells, before it buys, part
    of each exact held time-series pair (one YES and one NO of equal size on
    one question), or of each lone leg (the later market of a time-series pair,
    still held after the earlier one paid out $0), that has grown past its
    Kelly share of the portfolio value
    (seller.plan_trims, planned right after the take-profit plans and before
    any sale order is sent; never a position the take-profit rule sells). A
    position waits a set number of calendar days after its last trade and, with
    min_price_move set, until its price has moved that far, up or down.
    Nothing is trimmed when a shard's cash or Kalshi's value of the open
    positions cannot be counted (or that value is $0), when an order rests on the
    account (Kalshi counts a resting order's cash in neither the balance nor
    the positions value) or when the resting orders cannot be read: a trim
    sized on too small a value would sell too much. A pair trimmed in part
    stays held, in a dry run too (_emptied_tickers); one trimmed whole does
    not. Either way it is neither bought nor added to that run.

    A production run keeps every market the account holds out of new trades,
    except, when the run's rebalance setting is on, the markets it
    may add to (scanner.held_pairs): the two markets of an exact held pair,
    which the time-series finder lets through only as that same pair, and a
    lone held leg whose partner has paid out, which it lets through only
    beside a market the account does not hold (add_on_pairs). It adds to
    none when Kalshi's value of the open positions was not read or was
    refused, since an add-on is sized on the portfolio value. An add-on
    waits as a trim does (seller.plan_add_ons): the same number of calendar
    days after the last fill on the pair's markets and, with min_price_move
    set, until its price has moved that far, up or down; a pair held back
    stays blocked like any other held market.

    With "Skip if closing within" set (LiveSettings.buy_min_days_to_close),
    both run modes buy nothing that stops trading (closes) sooner than that
    many days after the moment the run reads the markets: a held pair or
    lone leg with a market closing too soon is not added to (and stays
    blocked), and the time-series finder never sees a market closing too
    soon (scanner.filter_markets_closing_far_enough). Both decide through
    config.closes_far_enough, and both sit below every sale and trim, which
    the rule never holds back.

Dependencies:
    Imports auth.py (the client, and the one balance read, which also checks
    the credentials), config.py (constants, exit codes, the order-path check
    and the live-settings helpers), historical.py (Kalshi's series categories,
    which decide the category/tag filter, name each trade's category in
    the run summary and, with per-category k on, file each pair under the
    category its k is read by (listed_category), and each series' fee
    multiplier),
    reporter.py (Excel output and the run summary), _http.py (a one-line
    description of an error), scanner.py (finding markets and pairs, and
    pricing them from the order book), seller.py (which held positions to
    sell, which held positions to trim, and which to add to), strategy.py
    (sizing and choosing trades), trader.py (sending orders) and run_lock.py
    (the one-real-money-run-at-a-time lock), and memory_use.py (the "Peak
    RSS" lines: the run's peak memory after the market fetch, beside the
    numbers of markets read and kept, after pair finding and at the end of
    the run).
    Run as `python3 -m kalshi_betting.main`.

    To add to held pairs it also reads scanner.get_held_positions,
    resolve_held_ladders and held_pairs (the positions, their ladders and the
    exact held pairs and lone held legs a run may add to), scanner.pair_held (which names the
    held pair a trade adds to in the pairs table, the portfolio lines and the
    rescue dump), config.held_pair_fraction (the one definition of an
    add-on's size, which leaves out a held pair with no room left),
    config.count_text (which writes a held count exactly) and
    config.CONTRACT_PAYOUT_DOLLARS (what one contract pays at most, the
    bound of the positions-value check).

Notes:
    Label rule for everything this module logs: "A"/"B" always mean
    market_a/market_b, and the pairs table, _print_portfolio and the rescue
    dump render legs in MARKET order (A then B) with the bought side next to
    each count. The trader's own execution logs list legs in SUBMISSION order
    (the NO leg first) — the two views describe the same trade.

    Both run modes read the exchange's per-shard status breakdown
    (scanner.fetch_shard_statuses) before fetching markets and pass the set of
    trading-inactive shards into the fetch. Markets on every other shard are
    ingested and tagged with their exchange_index — market data is cross-shard.
    The full parsed status dict is kept in a local (`shard_statuses`) because
    prod reads more than trading_active from it: it is handed to
    trader.ensure_shard_collateral(), which refuses to move collateral to or
    from a shard whose intra_exchange_transfers_active is false. Immediately
    after the fetch, `_log_shard_coverage` (wrapping
    scanner.check_shard_coverage) compares that advertised breakdown against
    the shards actually observed in ingested markets (and, in prod, the
    balance breakdown) and logs any gap at CRITICAL or WARNING — see the
    function docstring for the empty-vs-funded severity split. A run only
    claims "Full shard coverage" when the breakdown exists and nothing was
    wrong; the run always continues regardless of what the check finds.
"""
import argparse
import contextlib
import logging
import logging.handlers
import math
import os
import pathlib
import statistics
import sys
import time
from collections import Counter
from dataclasses import replace as dc_replace
from datetime import UTC, datetime
from subprocess import DEVNULL, Popen

from tabulate import tabulate

from . import model_live, run_lock
from ._http import api_error_summary
from .auth import build_client, read_account_balance
from .config import (
    BUY_MIN_DAYS_TO_CLOSE_CHOICES,
    BUY_MIN_DAYS_TO_CLOSE_DEFAULT,
    CATEGORY_FILTER_MAX_NAMED_SERIES,
    CATEGORY_K_FIXED_TOGGLES,
    CONTRACT_PAYOUT_DOLLARS,
    EXIT_NO_TRADEABLE_SHARDS,
    EXIT_OK,
    EXIT_RUN_IN_PROGRESS,
    EXIT_SKIPPED_LOW_BALANCE,
    EXIT_TIME_SERIES_SKIPPED,
    EXIT_TRADES_NEED_ATTENTION,
    K_BY_DAYS_LABEL,
    K_BY_DAYS_MAX_BYTES,
    K_TABLE_MAX_BYTES,
    KEEP_AWAKE_COMMAND,
    LEAVE_OUT_UNBUYABLE_MARKETS,
    LIVE_DEFAULTS_FROM_CONFIG,
    LIVE_PEAK_RSS_WARN_MIB,
    MIN_BALANCE_CENTS,
    MODEL_RULES_ALL,
    MODEL_RULES_CHOICES,
    MODEL_RULES_MINE,
    PAIR_CHOICE_EXPECTED,
    PAIR_CHOICE_WIDEST,
    PAIR_CHOICES,
    PRICE_MOVE_STEP_CENTS,
    PROJECT_ROOT,
    REBALANCE_MATURITY_DAYS,
    REBALANCE_WAIT_DAYS_CHOICES,
    REBALANCE_WAIT_DAYS_DEFAULT,
    SALE_KIND_KELLY_TRIM,
    SALE_READ_BACK_RECHECK_SECONDS,
    SELL_AT_STEP,
    SIZE_CAP_STEP,
    TAG_SCOPE_SEPARATOR,
    V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS,
    LiveDefaultsError,
    LiveDefaultsMissing,
    LiveSettings,
    closes_far_enough,
    count_text,
    describe_live_settings,
    describe_time_series_rule,
    describe_trade_filter,
    fee_leg_exact,
    held_pair_fraction,
    live_defaults,
    live_rule_warnings,
    live_setting_label,
    live_setting_text,
    live_settings,
    load_k_by_days_json,
    load_k_table_json,
    model_fixed_toggles,
    model_pin_from_json,
    order_api_version_error,
    pair_k_text,
    rebalance_change_warnings,
    split_tag,
    trade_filter,
    unconfirmed_fee_multipliers_text,
)
from .historical import (
    infer_category,
    listed_category,
    load_series_categories,
    load_series_fee_multipliers,
    series_labels,
    series_ticker,
)
from .memory_use import log_peak_rss
from .reporter import (
    RunReport,
    RunReportHandler,
    append_to_prod_log,
    report_sales,
    report_trades,
    write_dev_simulation,
    write_run_report,
)
from .scanner import (
    add_archived_fills,
    check_shard_coverage,
    display_title,
    enrich_with_orderbook_prices,
    fetch_open_events_with_markets,
    fetch_shard_statuses,
    filter_markets_closing_far_enough,
    filter_markets_within_horizon,
    find_time_series_pairs,
    get_fill_times,
    get_held_positions,
    get_resting_orders,
    held_pairs,
    inactive_shard_indexes,
    leg_sides,
    listed_fee_multiplier,
    market_event_fee_override,
    market_fee_multiplier,
    pair_held,
    resolve_held_ladders,
    unread_combo_shards,
)
from .seller import (
    FILLS_NOT_READ,
    plan_add_ons,
    plan_sales,
    plan_trims,
    rebalance_reads_fills,
)
from .strategy import compute_trade, select_portfolio
from .trader import (
    ensure_shard_collateral,
    execute_trades,
    pre_execution_check,
    sell_positions,
)


def _truncate(text: str, n: int = 40) -> str:
    """
    Truncate text to at most n characters, appending an ellipsis if truncated.

    Args:
        text (str): Input string to truncate.
        n (int): Maximum number of characters to keep. Defaults to 40.

    Returns:
        str: The original string if len(text) <= n, otherwise text[:n] + "…".
    """
    return text[:n] + "…" if len(text) > n else text



def _format_deadline(dt) -> str:
    """
    Format a market close datetime as a "YYYY-MM-DD" string, or "?" if None.

    Args:
        dt: The market's close time (a datetime), or None.

    Returns:
        str: ISO date string "YYYY-MM-DD" if dt is not None, otherwise "?".
    """
    return dt.strftime("%Y-%m-%d") if dt else "?"


def _bankroll_cents(cash_cents: int, positions_value_cents: int | None) -> int:
    """
    Return the portfolio value: the cash plus what Kalshi says the open
    positions are worth, in cents.

    If the positions' value could not be read, returns the cash alone and logs
    a WARNING; that can only make trades smaller, never larger.

    Args:
        cash_cents (int): The cash on every shard together, in cents.
        positions_value_cents (int | None): The open positions' value in cents; None if unread.

    Returns:
        int: The cash plus the positions' value, or the cash alone when that value is None.
    """
    if positions_value_cents is None:
        logging.warning(
            "Kalshi's balance reply carried no readable portfolio_value — sizing on "
            "cash alone ($%.2f) this run, as if no position were held",
            cash_cents / 100,
        )
        return cash_cents
    return cash_cents + positions_value_cents


def _checked_positions_value(cash_cents: int, positions_value_cents: int | None,
                             held_positions: dict, listing_complete: bool, *,
                             not_shown: list | tuple = (),
                             value_before_sales: int | None = None,
                             after_sales: bool = False,
                             contracts_sold: float = 0.0,
                             why_out: list | None = None) -> int | None:
    """
    Return Kalshi's value of the open positions if the contracts held can back it.

    A contract pays at most config.CONTRACT_PAYOUT_DOLLARS ($1) if it wins, so
    the open positions can be worth at most that much per contract held. The
    value is kept when it is no more than that, counted over a positions
    listing read to its end whose every count can be read. A value of 0 adds
    nothing to the portfolio value and is always kept. An unread value (None)
    is returned as it is, with no word here: _bankroll_cents has already
    counted it as $0 and said so. Any other value is refused: one WARNING
    names it, the contracts held and the reason, and the run sizes on the
    cash alone. The check keeps a value in the wrong unit, or otherwise too
    large, from making every trade too big. After a live run's sales it is
    also refused while a sale does not show yet (not_shown), or when it is not
    below value_before_sales, since it may still count what was sold; with
    no value kept before the sales (after_sales, value_before_sales None)
    nothing shows it has fallen, so it is refused then too.

    A value more than the listed contracts can be worth also means the
    listing may leave out a market the account holds, so _run_prod buys no
    time-series pair that run; why_out tells it so. That is tested on its
    own, over a listing read to its end whose every count can be read, and
    the WARNING then names it, with the contracts counted, ahead of the
    reasons found after the sales (a value not below the one before them,
    or none kept before them to show it fell). After the sales the
    bound also counts contracts_sold, the contracts the sales sold, since a
    value that has not caught up with them yet still counts them. A value
    or a count that is not a number (NaN) is never within the bound.

    Args:
        cash_cents (int): The cash on every shard together, in cents, named in the WARNING.
        positions_value_cents (int | None): Kalshi's value of the open
            positions, in cents; None when the balance reply had none.
        held_positions (dict): scanner.get_held_positions' result, ticker -> HeldPosition.
        listing_complete (bool): Whether that listing was read to its end.
        not_shown (list | tuple): Keyword-only. Markets whose sale the listing does not show yet.
        value_before_sales (int | None): Keyword-only. The value kept at the run's start,
            in cents, for the check after a live run's sales; None before the
            sales, or when no value was kept at the start.
        after_sales (bool): Keyword-only. True for the value read after a live
            run's sales that sold, or may have sold, contracts: with
            value_before_sales None, a value above 0 is then refused.
        contracts_sold (float): Keyword-only. Contracts this run's sales sold,
            added to the listed contracts for the $1-a-contract bound; 0 before the sales.
        why_out (list | None): Keyword-only. When given, "unbacked" is appended
            to it when the value is more than the listed contracts can be worth
            (over a listing read to its end whose every count can be read),
            whatever reason refuses it; nothing is appended otherwise.

    Returns:
        int | None: positions_value_cents when it may count in the portfolio
            value; None when it was not read, or is refused.
    """
    if positions_value_cents is None or positions_value_cents == 0:
        # Not read, or nothing to count: nothing to check
        return positions_value_cents
    counts = [position.count for position in held_positions.values()]
    # The contracts listed, when the listing was read to its end and every count can be read
    listed = (sum(abs(count) for count in counts)
              if listing_complete and None not in counts else None)
    # Rounded to a millionth of a cent, so float noise in the sum of the
    # counts never refuses a value that is exactly at the bound; written as
    # "not within", so a value or count that is not a number is never within.
    # The contracts this run's sales sold count too: a value that has not
    # caught up with the sales still counts them
    unbacked = listed is not None and not (
        positions_value_cents
        <= round((listed + contracts_sold) * CONTRACT_PAYOUT_DOLLARS * 100, 6))
    if unbacked and why_out is not None:
        # The listing may leave out a market the account holds, whichever
        # reason below refuses the value
        why_out.append("unbacked")
    if not listing_complete:
        reason = ("the list of the account's positions was cut short, so not every "
                  "contract held is known")
    elif not_shown:
        reason = (f"the list of the account's positions does not yet show this run's "
                  f"sales on {', '.join(not_shown)}, so the value may still count what "
                  f"was sold")
    elif unbacked:
        # Named ahead of the reasons below, with the contracts it counted, so
        # a person can look for the market the listing may leave out
        held = (f"the {count_text(listed)} contract(s) held and the "
                f"{count_text(contracts_sold)} this run's sales sold" if contracts_sold
                else f"the {count_text(listed)} contract(s) held")
        reason = (f"that is more than {held} can be worth at "
                  f"${CONTRACT_PAYOUT_DOLLARS:.2f} each")
    elif value_before_sales is not None and positions_value_cents >= value_before_sales:
        # Selling turns positions into cash, so the value should have fallen
        reason = (f"this run's sales sold, or may have sold, contracts, yet it is not "
                  f"below the ${value_before_sales / 100:.2f} it was before them, so it "
                  f"may still count what was sold")
    elif None in counts:
        reason = (f"the contract count of {sum(c is None for c in counts)} held "
                  f"market(s) could not be read")
    elif after_sales and value_before_sales is None:
        # Nothing was kept before the sales to show the value has fallen since
        reason = ("this run's sales sold, or may have sold, contracts, and no value was "
                  "kept before them to show it has fallen since, so it may still count "
                  "what was sold")
    else:
        return positions_value_cents
    logging.warning(
        "Kalshi's value of the open positions ($%.2f) is not used: %s — sizing on "
        "cash alone ($%.2f) this run, as if no position were held",
        positions_value_cents / 100, reason, cash_cents / 100,
    )
    return None


# Sale statuses that need a person: a pair left uneven, or an unknown outcome
_SALE_ATTENTION_STATUSES = ("unbalanced", "manual_review")

# Slack for comparing contract counts, which are whole but parsed as floats
_COUNT_TOLERANCE = 1e-6


def _sold_tickers(sales: list, *, dry_run: bool) -> set:
    """
    The held markets this run's sales keep out of every purchase for the rest of the run.

    A dry run: every held market of a "simulated" sale. A live run: every
    market an order sold on, plus every held market of a sale left for a
    person (_SALE_ATTENTION_STATUSES).

    Args:
        sales (list): trader.sell_positions' results.
        dry_run (bool): Keyword-only. True for a run that sends no orders.

    Returns:
        set: Their tickers.
    """
    tickers: set = set()
    for sale in sales:
        if dry_run:
            if sale.status == "simulated":
                tickers |= set(sale.sold)
            continue
        tickers |= {ticker for ticker, count in sale.sold.items() if count}
        if sale.status in _SALE_ATTENTION_STATUSES:
            tickers |= {leg.ticker for leg in getattr(sale.plan, "legs", ())
                        if getattr(leg, "market", None) is not None}
    return tickers


def _planned_tickers(sales: list) -> set:
    """
    Every held market of every position picked for a take-profit sale or a Kelly trim.

    Such a position is not added to this run even when its orders sold
    nothing, so a live run and a dry run of one account offer the same add-ons.

    Args:
        sales (list): trader.sell_positions' results.

    Returns:
        set: Their tickers (a paid-out partner has no market and is left out).
    """
    return {leg.ticker for sale in sales for leg in getattr(sale.plan, "legs", ())
            if getattr(leg, "market", None) is not None}


def _plan_tickers(plans: list) -> frozenset:
    """
    The held markets some sale plans would sell on.

    _run_prod passes the take-profit plans' markets to seller.plan_trims as
    `skip`, so no position is both sold and trimmed in one run.

    Args:
        plans (list): seller.SalePlan objects.

    Returns:
        frozenset: Their tickers (a paid-out partner has no market and is left out).
    """
    return frozenset(leg.ticker for plan in plans for leg in getattr(plan, "legs", ())
                     if getattr(leg, "market", None) is not None)


def _is_trim(sale) -> bool:
    """
    Say whether a sale is a Kelly trim rather than a take-profit sale.

    Args:
        sale: One of trader.sell_positions' results.

    Returns:
        bool: True only when its plan's kind is config.SALE_KIND_KELLY_TRIM.
    """
    return getattr(getattr(sale, "plan", None), "kind", None) == SALE_KIND_KELLY_TRIM


def _emptied_tickers(sales: list) -> set:
    """
    The held markets a dry run's "simulated" sales would leave holding nothing.

    A take-profit sale sells all a market holds; a Kelly trim may sell only
    part, and then the market stays held, as a live run's read-back would show.

    Args:
        sales (list): trader.sell_positions' results in a dry run.

    Returns:
        set: Their tickers (a paid-out partner holds nothing and is left out).
    """
    emptied: set = set()
    for sale in sales:
        if sale.status != "simulated":
            continue
        for leg in getattr(sale.plan, "legs", ()):
            if getattr(leg, "market", None) is None:
                continue
            # SaleLeg.held: the holding, on a trim's leg; None: the plan sells it all
            held = getattr(leg, "held", None)
            if held is None or held == sale.sold.get(leg.ticker):
                emptied.add(leg.ticker)
    return emptied


def _account_decided_short(sales: list) -> list:
    """
    The markets of sales whose count an account reading decided and came up short.

    When a sale's reply does not say how many sold, the account's position
    decides (SaleResult.decided_by_account); a ledger trailing the fills shows
    too few, so one that reads partly sold, not sold or unbalanced may have sold more.

    Args:
        sales (list): A live run's sale results.

    Returns:
        list: Those sales' held tickers, sorted.
    """
    return sorted({ticker for sale in sales
                   if getattr(sale, "decided_by_account", False) is True
                   and sale.status in ("partly_sold", "not_sold", "unbalanced")
                   for ticker in sale.sold}, key=str)


def _sale_attention_note(sales: list) -> str:
    """
    Give the words a run's closing line ends with when a sale needs a person to check it.

    Args:
        sales (list): trader.sell_positions' results.

    Returns:
        str: " Sales that need a person to check: N (see the CRITICAL lines above)."
            when a sale's status is in _SALE_ATTENTION_STATUSES; "" otherwise.
    """
    count = sum(1 for sale in sales if sale.status in _SALE_ATTENTION_STATUSES)
    return (f" Sales that need a person to check: {count} (see the CRITICAL lines above)."
            if count else "")


def _with_simulated_proceeds(sales: list, cash_cents: int,
                             shard_balances: dict) -> tuple[int, dict]:
    """
    Add what a dry run's sales would return to the cash, as if they had filled.

    Each held market of a "simulated" sale adds its count times the average
    bid it was priced at (SalePlan.walked), less the taker fee, floored to the
    whole cent, to the cash total and to its own shard.

    Args:
        sales (list): trader.sell_positions' results in a dry run.
        cash_cents (int): The cash on every shard together, in cents.
        shard_balances (dict): Exchange index -> cash on that shard, in cents.

    Returns:
        tuple[int, dict]: The new cash and a new per-shard dict (the input is unchanged).
    """
    shards = dict(shard_balances)
    added = 0
    for sale in sales:
        if sale.status != "simulated":
            continue
        plan = sale.plan
        for leg in plan.legs:
            if leg.market is None:
                continue  # a paid-out partner has nothing to sell
            count = sale.sold.get(leg.ticker, 0)
            average = plan.walked[leg.ticker][0]
            # Cross-module: the one fee rule, on selling `count` at that price,
            # at the market's own fee multiplier
            dollars = count * average - fee_leg_exact(
                count, average, multiplier=market_fee_multiplier(leg.market))
            # Rounded to 6 places first so float noise never costs a cent, then floored
            cents = max(0, math.floor(round(dollars * 100, 6)))
            shard = leg.market.exchange_index
            shards[shard] = shards.get(shard, 0) + cents
            added += cents
    return cash_cents + added, shards


def _record_sales(sales: list, cash_before_cents: int, cash_after_cents: int,
                  run_note: str) -> None:
    """
    Add this run's sales to the trade log, or dump them to the log if that fails.

    Called before anything is bought, so a filled sale is on record however
    the run ends. A failed write dumps every sale as a CRITICAL RESCUE line and
    raises again, which stops the run before it buys.

    Args:
        sales (list): trader.sell_positions' results; not empty.
        cash_before_cents (int): The cash on every shard before the sales, in cents.
        cash_after_cents (int): The cash after them, in cents (a dry run's is the cash before).
        run_note (str): The trade log banner's note for this run.

    Raises:
        Exception: Whatever writing the trade log raised, after the rescue dump.
    """
    try:
        # Cross-module: one banner row, then one row per sale (reporter._sale_to_row)
        append_to_prod_log([], cash_before_cents / 100, cash_after_cents / 100,
                           run_note=run_note, sales=sales)
    except Exception as exc:
        logging.critical("Failed to write the sales to the trade log: %s — rescue dump "
                         "follows", exc)
        for sale in sales:
            logging.critical("  RESCUE SALE | %s | %s | sold %s | %s",
                             sale.status, getattr(sale.plan, "title", sale.plan),
                             sale.sold, sale.error or "")
        raise


def _listing_misses_sales(sales: list, before: dict, positions: dict, *,
                          listing_complete: bool = True) -> tuple[list, list]:
    """
    Compare the listed positions with what this run's sales recorded as sold there.

    A market an order sold n contracts on should now hold n fewer than at the
    run's start. If the listing shows fewer sold than that, the sale does not
    show yet (the positions ledger trails a fill). If it shows more sold, then
    for a sale whose count an account reading decided
    (SaleResult.decided_by_account; checked even where it recorded 0) that
    reading trailed the fills, and for any other sale it does not show yet.
    Unreadable or unknown counts, and markets missing from a listing cut short, are skipped.

    Args:
        sales (list): A live run's sale results.
        before (dict): The listing read at the start of the run, ticker -> HeldPosition.
        positions (dict): The listing read after the sales, the same shape.
        listing_complete (bool): Keyword-only. Whether that listing was read to its end.

    Returns:
        tuple[list, list]: The markets whose sale does not show yet, and the
            markets of account-decided sales showing more sold; each sorted.
    """
    not_shown, more_sold = set(), set()
    for sale in sales:
        by_account = getattr(sale, "decided_by_account", False) is True
        for ticker, count in sale.sold.items():
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                continue
            if count == 0 and not by_account:
                continue
            held = before.get(ticker)
            now = positions.get(ticker)
            if held is None or held.count is None or (now is not None and now.count is None):
                continue
            if now is None and not listing_complete:
                continue
            # How far the position moved toward zero (a YES count falls, a NO count rises)
            shown = ((held.count - (0.0 if now is None else now.count))
                     * math.copysign(1.0, held.count))
            if shown < count - _COUNT_TOLERANCE:
                not_shown.add(ticker)
            elif shown > count + _COUNT_TOLERANCE:
                (more_sold if by_account else not_shown).add(ticker)
    return sorted(not_shown, key=str), sorted(more_sold, key=str)


def _positions_after_sales(client, sales: list, before: dict,
                           held_listing: dict) -> tuple[dict, list, list]:
    """
    Read the positions again after a live run's sales, waiting while a sale may not show yet.

    Kalshi's positions ledger can trail a fill. When the listing differs from
    what the sales recorded it is read once more after
    config.SALE_READ_BACK_RECHECK_SECONDS; when an account-decided count came
    up short (_account_decided_short) it is read after each pause of
    config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS instead, stopping early once
    a read after a pause shows more sold. A ledger still trailing after the
    last pause leaves a short count standing, unflagged.

    Args:
        client: The production KalshiClient.
        sales (list): The run's sale results.
        before (dict): The positions listing read at the start of the run.
        held_listing (dict): Its "complete" key is set to whether the last read reached the end.

    Returns:
        tuple[dict, list, list]: The last positions read (ticker -> HeldPosition)
            and _listing_misses_sales' two lists for them.
    """
    # Cross-module: the one reader of the positions listing, as at the start of the run
    positions = get_held_positions(client, complete_out=held_listing)
    not_shown, more_sold = _listing_misses_sales(
        sales, before, positions, listing_complete=held_listing.get("complete") is True)
    short = _account_decided_short(sales)
    if short:
        pauses = V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS
    elif not_shown or more_sold:
        pauses = (SALE_READ_BACK_RECHECK_SECONDS,)
    else:
        pauses = ()
    for number, pause in enumerate(pauses):
        if number and more_sold:
            # A read after a pause shows more sold: nothing left to wait for
            break
        if not_shown:
            logging.info("The positions listing does not yet show this run's sales on %s; "
                         "reading it again in %g s", ", ".join(not_shown), pause)
        elif more_sold:
            logging.info("The positions listing shows more sold than this run recorded on "
                         "%s; reading it again in %g s", ", ".join(more_sold), pause)
        else:
            logging.info("This run's sales on %s were counted from the account's "
                         "positions, which can trail a fill; reading the positions "
                         "listing again in %g s to check them", ", ".join(short), pause)
        time.sleep(pause)
        positions = get_held_positions(client, complete_out=held_listing)
        not_shown, more_sold = _listing_misses_sales(
            sales, before, positions, listing_complete=held_listing.get("complete") is True)
    return positions, not_shown, more_sold


def _flag_sales_sold_more(sales: list, more_sold: list, before: dict,
                          positions: dict) -> list:
    """
    Turn each sale the listing shows more sold on than recorded into one a person must check.

    Its count came from an account reading that trailed the fills, so the position may
    now be uneven. Each logs one CRITICAL, saying it replaces every earlier line about it,
    and becomes "manual_review" with an error naming what was recorded and what shows.

    Args:
        sales (list): A live run's sale results.
        more_sold (list): The markets the listing shows more sold on than recorded.
        before (dict): The positions listing read at the start of the run.
        positions (dict): The listing read after the sales.

    Returns:
        list: The sales in order, each flagged one replaced by a "manual_review" copy.
    """
    flagged = []
    for sale in sales:
        tickers = sorted((t for t in sale.sold if t in more_sold), key=str)
        if not tickers:
            flagged.append(sale)
            continue
        parts = []
        for ticker in tickers:
            held = before[ticker].count
            now = positions.get(ticker)
            # Missing only from a complete listing (_listing_misses_sales): holds nothing
            left = 0.0 if now is None else now.count
            side = "YES" if held > 0 else "NO"
            # config.count_text: a contract count written exactly
            parts.append(f"{ticker} held {count_text(abs(held))} {side}: this run recorded "
                         f"{count_text(sale.sold[ticker])} sold, the account now shows "
                         f"{count_text(abs(left))} left "
                         f"({count_text(abs(held) - abs(left))} sold)")
        mismatch = "the account shows more sold than recorded: " + "; ".join(parts)
        logging.critical(
            "SALE RECORDED SHORT for '%s': %s. The count was read from the account's "
            "positions, which trailed the fills, so the position may now be uneven. "
            "This replaces every earlier line about this sale, including any extra it "
            "said to sell by hand: read what each of its markets holds now in the Kalshi "
            "UI before acting; none is traded again this run. Manual review required.",
            getattr(sale.plan, "title", sale.plan), "; ".join(parts),
        )
        error = (mismatch if not sale.error
                 else f"{mismatch} (this replaces what was recorded before the check: "
                      f"{sale.error})")
        flagged.append(dc_replace(sale, status="manual_review", error=error))
    return flagged


def _value_after_sales(cash_cents: int, positions_value_cents: int | None,
                       held_positions: dict, listing_complete: bool,
                       not_shown: list, *,
                       value_before_sales: int | None = None,
                       contracts_sold: float = 0.0,
                       why_out: list | None = None) -> tuple[int | None, int]:
    """
    Check the open positions' value after a live run's sales, and work out the portfolio value.

    Called only after sales that sold, or may have sold, contracts, so the
    value is checked with after_sales: it must have fallen below the value
    kept at the start, and with none kept a value above 0 is refused.

    The portfolio value is the cash plus the value _checked_positions_value
    keeps, or the cash alone. The minimum-balance check is not applied again,
    since a sale only turns a position into cash. Logs one INFO line.

    Args:
        cash_cents (int): The cash on every shard, read after the sales, in cents.
        positions_value_cents (int | None): Kalshi's value of the open
            positions from that same read, in cents; None when not read.
        held_positions (dict): The listing read after the sales, ticker -> HeldPosition.
        listing_complete (bool): Whether that listing was read to its end.
        not_shown (list): Passed on to _checked_positions_value.
        value_before_sales (int | None): Keyword-only. The value kept at the start
            of the run, in cents, passed on to _checked_positions_value; None
            when none was kept, and then any value above 0 is refused.
        contracts_sold (float): Keyword-only. Passed on to _checked_positions_value.
        why_out (list | None): Keyword-only. Passed on to _checked_positions_value.

    Returns:
        tuple[int | None, int]: The value kept (None when not read or refused)
            and the portfolio value, in cents.
    """
    checked_value_cents = _checked_positions_value(
        cash_cents, positions_value_cents, held_positions, listing_complete,
        not_shown=not_shown, value_before_sales=value_before_sales, after_sales=True,
        contracts_sold=contracts_sold, why_out=why_out,
    )
    if positions_value_cents is not None and checked_value_cents is None:
        # Refused (its WARNING is logged): the cash alone, as at the start
        portfolio_value_cents = cash_cents
        counted = "not used (counted as $0.00)"
    else:
        portfolio_value_cents = _bankroll_cents(cash_cents, positions_value_cents)
        counted = ("not read (counted as $0.00)" if positions_value_cents is None
                   else f"${positions_value_cents / 100:.2f}")
    logging.info("After the sales: portfolio value $%.2f = cash $%.2f + open positions %s",
                 portfolio_value_cents / 100, cash_cents / 100, counted)
    return checked_value_cents, portfolio_value_cents


def _check_run_model(settings: LiveSettings, model) -> None:
    """
    Refuse a run handed a loaded model that does not match its settings, before any request.

    _run_dev and _run_prod call it first. main() loads the model a run's
    settings name (model_live.load_pinned_model) and hands it in; a run in
    model mode with no loaded model, a loaded model with model mode off, or
    a model whose pin is not the settings' pin is a mistake in the caller,
    so it raises rather than run, real money included, at the wrong chance
    or none.

    Args:
        settings (LiveSettings): The run's settings.
        model (model_live.LoadedModel | None): The loaded model; None out of model mode.

    Raises:
        ValueError: When the model and the settings disagree.
    """
    if settings.model is None and model is not None:
        raise ValueError("a loaded model was handed in while model mode is off")
    if settings.model is not None and model is None:
        raise ValueError(f"model mode is on ({settings.model.file}) but no loaded model "
                         "was handed in")
    if model is not None and model.pin != settings.model:
        raise ValueError(f"the loaded model ({model.pin.file}) is not the one the run's "
                         f"settings name ({settings.model.file})")


def _log_model_scores(score_report, portfolio: list, settings: LiveSettings) -> None:
    """
    Log what the model scored this run: one line per pair scored and a summary.

    Called in model mode once select_portfolio has picked the trades, so
    each scored pair's line says whether it was picked to buy, picked to
    add to a held pair, or not picked (a dry run or a dev run sends no
    order, so "picked" is what a run would buy). Each line names the
    model, the chance it gave the pair and the k and mid spread that give
    it (config.pair_k_text, the one wording of a model's chance), the mid
    spread of the model's row, the age of each contract's latest quote in
    the row, and how far the quotes have moved since the row. The pairs it
    did not score were each logged by model_live.score_pairs with their
    reason; the summary counts them by reason, and gives the lowest,
    median and highest quote age (hours) and quote move (cents) of the
    pairs scored.

    Args:
        score_report (model_live.ScoreReport): What model_live.score_pairs did.
        portfolio (list): The TradeSpecs select_portfolio picked.
        settings (LiveSettings): The run's settings (model mode on).
    """
    picked = {(spec.pair.market_a.ticker, spec.pair.market_b.ticker) for spec in portfolio}
    bought = added = 0
    for scored in score_report.scored:
        if (scored.ticker_a, scored.ticker_b) not in picked:
            outcome = "not picked"
        elif scored.add_on:
            outcome = "picked to add to"
            added += 1
        else:
            outcome = "picked to buy"
            bought += 1
        # The chance and the k that gives it, in the words the sizer's lines
        # use; a model's chance is read without the days between the deadlines
        chance = pair_k_text(settings, None, scored.live_mid_spread, model_p=scored.p,
                             gap_days=None)
        logging.info(
            "Model score %s/%s: %s; the model's row has mid spread %.3f, quotes %.1f and "
            "%.1f hours old, moved at most %.1f cents since: %s",
            scored.ticker_a, scored.ticker_b, chance, scored.row_mid_spread,
            scored.a_quote_age_h, scored.b_quote_age_h, scored.largest_drift * 100, outcome)
    counts = score_report.reason_counts()
    not_scored = ("; ".join(f"{reason}: {count}" for reason, count in counts.items())
                  if counts else "none")
    ages = [age for scored in score_report.scored
            for age in (scored.a_quote_age_h, scored.b_quote_age_h)]
    moves = [scored.largest_drift * 100 for scored in score_report.scored]

    def spread_text(values: list, unit: str) -> str:
        """Lowest to highest, with the median, e.g. "0.0 to 3.0 hours (median 1.0)"."""
        if not values:
            return "none"
        return (f"{min(values):.1f} to {max(values):.1f} {unit} "
                f"(median {statistics.median(values):.1f})")

    logging.info(
        "Model scoring summary: %d pair(s) scored (%d picked to buy, %d picked to add to); "
        "%d not scored (%s); quote ages %s; quotes moved %s",
        len(score_report.scored), bought, added, len(score_report.not_scored), not_scored,
        spread_text(ages, "hours"), spread_text(moves, "cents"))


def _display_specs(trade_specs: dict, portfolio: list) -> dict:
    """
    Match each selected trade back to the candidate pair it came from, for the
    pairs table.

    Trades are matched by their two tickers, not by object, because
    select_portfolio returns a new, smaller copy of a trade it shrank to fit
    the cash. No two candidates share both tickers.

    Args:
        trade_specs (dict): id(candidate pair) -> TradeSpec, from _compute_trade_specs.
        portfolio (list): The TradeSpecs select_portfolio returned.

    Returns:
        dict: id(candidate pair) -> the selected TradeSpec, for selected pairs only.
    """
    selected = {frozenset((s.pair.market_a.ticker, s.pair.market_b.ticker)): s
                for s in portfolio}
    shown: dict = {}
    for pid, spec in trade_specs.items():
        chosen = selected.get(frozenset((spec.pair.market_a.ticker,
                                         spec.pair.market_b.ticker)))
        if chosen is not None:
            shown[pid] = chosen
    return shown


def _compute_trade_specs(
    candidate_pairs: list, portfolio_value_cents: int, settings: LiveSettings, *,
    cash_cents: int,
) -> dict:
    """
    Size a trade for every candidate pair that qualifies.

    Args:
        candidate_pairs (list): CandidatePair objects to size.
        portfolio_value_cents (int): The portfolio value in cents; each trade bets a share of it.
        settings (LiveSettings): The run's settings, the same ones enrichment used.
        cash_cents (int): Keyword-only. The cash on hand in cents; no trade spends more.

    Returns:
        dict: id(pair) -> TradeSpec for each pair that produced a trade.
    """
    specs: dict = {}
    for pair in candidate_pairs:
        # Size on the portfolio value, spending at most the cash; None if the pair does not qualify
        spec = compute_trade(pair, portfolio_value_cents, settings=settings,
                             cash_cents=cash_cents)
        if spec is not None:
            specs[id(pair)] = spec
    return specs


def _print_portfolio(portfolio: list, label: str) -> None:
    """
    Log a summary of selected portfolio trades to the log file.

    Legs are rendered in MARKET order (A then B) with the side bought on each
    market next to its count — e.g. "5× YES(A) + 5× NO(B)" for a time-series
    pair. The sides come from scanner.leg_sides, never from the pair type by
    hand. Each line also names both tickers: a time-series pair's canonical
    title now ends with the outcome label (scanner.time_series_group_key) and
    the 55-character cut applied below drops it, so two strikes of one daily
    family would otherwise log an identical line (DR-17). "profit if won" is
    spec.min_payoff: the profit in either winning settlement of a time-series
    pair (event by A, or never by B) — the in-between settlement loses the
    whole stake. A trade that adds to a pair the account already holds
    (scanner.pair_held) ends " — adds to N held", N being the contracts held
    on each market; every other line is unchanged.

    Args:
        portfolio (list): List of TradeSpec objects representing the trades
            selected for execution.
        label (str): Header label printed before the trade list (e.g.
            "Executing" or "Dry-run:").

    Returns:
        None

    Raises:
        ValueError: For a spec whose pair type is not "time_series"
            (scanner.leg_sides); select_portfolio refuses such a spec first.
    """
    logging.info("%s %d trade(s):", label, len(portfolio))
    for spec in portfolio:
        # Which side each market's leg buys — the only source of truth for sides
        side_a, side_b = leg_sides(spec.pair.pair_type)
        # Cross-module: the held pair this trade adds to, read by type
        held = pair_held(spec.pair)
        logging.info(
            "  [%s] %s (%s / %s) — %d× %s(A) + %d× %s(B) — "
            "cost $%.2f incl. fees, profit if won $%.2f (%.1f%% return)%s",
            spec.pair.pair_type,
            spec.pair.canonical_title[:55],
            # DR-17: the tickers identify the trade when the title cannot —
            # the 55-character cut above drops the outcome label a time-series
            # canonical title ends with, so two strikes of one daily family
            # produced the same line in the review of a dry run
            spec.pair.market_a.ticker, spec.pair.market_b.ticker,
            spec.x, side_a.upper(), spec.y, side_b.upper(),
            spec.total_cost_with_fees, spec.min_payoff,
            spec.profit_ratio * 100,
            f" — adds to {count_text(held.count)} held" if held is not None else "",
        )


def _no_pairs_msg(sandbox: bool = False, settings: LiveSettings | None = None, *,
                  time_series_searched: bool = True,
                  category_listing_read: bool = True) -> str:
    """
    Build the "no qualifying pairs found" log message with the run's live rule.

    Words the time-series rule as the finder's "Time-series entry rule" line
    does, and names the cumulative-deadline requirement so a reader does not
    blame the price rule for what the wording decided. A set "Skip if closing
    within" (both markets closing at least that many days after the run
    looks) and a set category/tag filter are named too, since either can
    empty the list on its own, but only after a search: a run that asked no
    finder had no list for them to empty.

    With per-category k on and no category listing, the filing step
    (_with_categories) keeps no pair whatever the finder found, so the
    message names the missing listing instead of the entry rule, pointing
    at the WARNING the filing step logged. A production run's listing is
    empty only when Kalshi's /series read and its saved copy both failed; a
    dev run reads only the saved copy, so its message says so and names
    the runs that fetch and save the listing. A run that did not search for
    time-series pairs names only that, the earlier cause, and not the
    listing.

    Args:
        sandbox (bool): True to phrase the message for a dev/sandbox run
            ("... found in sandbox ..."), False for a production run.
            Defaults to False.
        settings (LiveSettings | None): The run's toggles; None reads config.py's.
        time_series_searched (bool): Keyword-only. False says the run did not
            look for time-series pairs, instead of naming their rule.
        category_listing_read (bool): Keyword-only. False says Kalshi's
            category listing could not be read (the run's listing is empty).
            Read only with per-category k on, when no listing means no pair
            is filed and so none is kept. With it off, a missing listing
            matters only to a set category/tag filter, which the message
            names already.

    Returns:
        str: The fully formatted log message, ready to pass to logging.info().

    Raises:
        ValueError: When settings is None and a config.py toggle is invalid.
    """
    # The run's toggles, or config.py's for a caller that hands none
    settings = live_settings() if settings is None else settings
    # With per-category k on and no listing, the filing step kept no pair, so
    # the entry rule decided nothing: neither it nor the clauses after it are named
    unfiled = (time_series_searched and settings.category_k is not None
               and not category_listing_read)
    rule_decided = time_series_searched and not unfiled
    if rule_decided:
        time_series = (
            "time-series: both legs worded as cumulative deadlines "
            "(“by <date>”, two different ones) with the later leg's YES ask above "
            "the earlier's by the run's entry rule — "
            # In the finder's own rule-line words, so the two cannot disagree
            f"{describe_time_series_rule(settings.tier_floors, settings.spread_band)}"
        )
    elif unfiled and sandbox:
        # A dev run reads only the saved copy, which a production run or a
        # backtest fetches and saves
        time_series = ("time-series: none bought this run, because per-category k is "
                       "on and a dev run reads only the saved copy of Kalshi's category "
                       "listing, which could not be read (a production run or a "
                       "backtest fetches and saves it; see the WARNING above)")
    elif unfiled:
        time_series = ("time-series: none bought or added to this run, because "
                       "per-category k is on and Kalshi's category listing could not "
                       "be read (see the WARNING above)")
    else:
        time_series = ("time-series: not searched this run, because the run could not "
                       "tell which ladders the account holds (see the ERROR above)")
    thresholds = time_series
    if rule_decided and settings.buy_min_days_to_close is not None:
        # The run's "Skip if closing within", which held back every market
        # closing sooner than this
        thresholds += (f" — and both markets closing at least "
                       f"{settings.buy_min_days_to_close} days after this run")
    if rule_decided and (settings.exclude_categories is not None
                         or settings.exclude_tags is not None):
        # The run's category/tag filter, in the "Live settings:" line's words
        thresholds += (f" — among pairs filed under the run's category/tag filter "
                       f"({describe_trade_filter(settings)})")
    if sandbox:
        return f"No qualifying pairs found in sandbox ({thresholds})."
    return f"No qualifying pairs found ({thresholds})."


def _pair_labels(pair, series_categories: dict) -> tuple[str, str]:
    """
    Name the Kalshi category and first tag a pair is filed under.

    A pair is filed by market A's series through historical.series_labels,
    the rule the backtest dashboard files a trade by. The live category/tag
    filter keeps a pair by these labels, and the run result records them for
    the defaults server's run page.

    Args:
        pair: A CandidatePair; market_a.event_ticker is read.
        series_categories (dict): Kalshi's /series listing
            (load_series_categories). A series it lacks is filed under its
            ticker-prefix label (infer_category) and "General".

    Returns:
        tuple[str, str]: (category, tag), e.g. ("Sports", "Basketball").
    """
    event = pair.market_a.event_ticker
    # Cross-module: the one filing rule the dashboard and the live filter share
    return series_labels(event, infer_category(event), series_categories)


def _attach_fee_multipliers(markets: list, *, fee_multipliers: dict | None = None) -> None:
    """
    Set on every market the fee multiplier it is listed at.

    Each market gets a _fee_multiplier attribute (scanner.listed_fee_multiplier):
    the multiplier its event's override sets, else its series' multiplier,
    and 1.0 (the full fee) for a series the map lacks, when no map is given,
    or when the market carries no event override that was read
    (_event_fee_override unknown). Every leg's fee reads it through
    scanner.leg_fee_multipliers and every sale's through
    scanner.market_fee_multiplier, and only a multiplier in
    config.CONFIRMED_FEE_MULTIPLIERS lowers a fee, so both run modes call this
    right after the market fetch, before any sale is planned or pair looked
    for. One INFO line counts the markets whose listed multiplier is charged
    in full (silent at zero).

    Args:
        markets (list): The run's markets, before any is dropped; each gets
            a _fee_multiplier attribute.
        fee_multipliers (dict | None): Keyword-only. series ticker -> fee
            multiplier (historical.load_series_fee_multipliers). None gives
            every market the full fee.
    """
    # Each market's listed fee multiplier, for the unconfirmed-multiplier count
    listed: list = []
    for market in markets:
        # Its event ticker; one with none names no series the map lists
        event = getattr(market, "event_ticker", "") or ""
        # Cross-module: the event's override when its event was read with one,
        # else the series' (1.0 when the listing gives none); an override not
        # known (a market not from the run's event listing) is the full fee
        listed_multiplier = listed_fee_multiplier(
            (fee_multipliers or {}).get(series_ticker(event), 1.0),
            market_event_fee_override(market))
        market._fee_multiplier = listed_multiplier
        listed.append(listed_multiplier)
    # Cross-module: one line naming the markets whose listed multiplier is not
    # confirmed, so is charged in full (silent at zero)
    unconfirmed = unconfirmed_fee_multipliers_text(listed)
    if unconfirmed is not None:
        logging.info(unconfirmed)


def _market_exclusion(settings: LiveSettings, series_categories: dict | None, *,
                      unlisted_out: dict | None = None):
    """
    Build the test of whether a market's own series is in an excluded category or tag.

    A run never buys a market in an excluded category or tag, as either leg
    of a pair: the market fetch leaves such markets out as it reads them
    (scanner.never_paired) and _filter_markets_by_category takes any left
    out of the list the time-series finder reads. A market is judged by its
    own series, filed as _pair_labels files a pair (historical.series_labels)
    and kept by config.trade_filter, the one definition of the filter. Fails
    closed, as _filter_by_category does: while anything is excluded, a
    market whose series Kalshi's /series listing lacks (or with no listing
    at all), or whose event ticker is blank, counts as excluded, since its
    real category and tag are not known. The markets refused that way are
    named in unlisted_out, so the run can say so (_filter_markets_by_category).

    Args:
        settings (LiveSettings): The run's toggles (exclude_categories and exclude_tags).
        series_categories (dict | None): Kalshi's /series listing
            (load_series_categories); None or {} when it could not be read.
        unlisted_out (dict | None): Keyword-only. When given, filled as markets
            are asked about: each series the listing lacks -> the set of its
            market tickers. Left empty when there is no listing at all, which
            _filter_by_category's own WARNING says.

    Returns:
        Callable[[Any], bool] | None: excluded(market), True when the run may
            not buy the market; None when no category or tag is excluded.
    """
    if settings.exclude_categories is None and settings.exclude_tags is None:
        return None
    # Cross-module: the one definition of the filter
    keeps = trade_filter(settings)
    listing = series_categories or {}

    def excluded(market) -> bool:
        """
        Say whether a market's series is excluded, or not known to the listing.

        Args:
            market: An ApiMarket (its event_ticker is read).

        Returns:
            bool: True when the run may not buy the market.
        """
        event = getattr(market, "event_ticker", "")
        # Cross-module: the market's literal series, the key the listing files by
        series = series_ticker(event) if isinstance(event, str) and event else ""
        if not series or series not in listing:
            if unlisted_out is not None and listing:
                # A set of tickers, since the fetch and the filter may both ask
                unlisted_out.setdefault(series or "(no event ticker)", set()).add(
                    getattr(market, "ticker", ""))
            return True
        # Cross-module: filed exactly as a pair (and a backtest trade) is filed
        category, tag = series_labels(event, infer_category(event), listing)
        return not keeps(category, tag)

    return excluded


def _filter_markets_by_category(markets: list, excluded, *, unlisted: dict | None = None) -> list:
    """
    Take the markets in an excluded category or tag out of the list the finder reads.

    Applied below every sale, trim and add-on read of the market list, so it
    holds back purchases only. With the market fetch leaving such markets
    out already (config.LEAVE_OUT_UNBUYABLE_MARKETS) it removes only those
    the fetch kept: the markets the run holds or has traded, or every
    market when the fetch kept everything. One INFO line says how many were
    removed (silent with no filter set). One WARNING counts the markets left
    out, here or by the fetch, only because their series is not in Kalshi's
    /series listing (silent at zero): no pair is ever formed from them, so
    _filter_by_category's own WARNING about such pairs cannot name them.

    Args:
        markets (list): ApiMarket objects.
        excluded: The run's test from _market_exclusion, or None for no filter.
        unlisted (dict | None): Keyword-only. The run's unlisted_out from
            _market_exclusion (series -> market tickers), which the fetch and
            this filter fill; None warns of nothing.

    Returns:
        list: markets unchanged when excluded is None, else the markets it
            does not exclude, in their order.
    """
    if excluded is None:
        return markets
    kept = [m for m in markets if not excluded(m)]
    logging.info("Category/tag filter: %d of %d markets left for the finder (a market in an "
                 "excluded category or tag, or one whose series is not listed, is never bought)",
                 len(kept), len(markets))
    if unlisted:
        # The series with the most markets first
        named = sorted(unlisted, key=lambda name: (-len(unlisted[name]), name))
        more = len(named) - CATEGORY_FILTER_MAX_NAMED_SERIES
        logging.warning(
            "Category/tag filter: %d open market(s) left out because their series is not in "
            "Kalshi's /series listing, so their category and tag are not known and may be "
            "ones this run excludes (series: %s%s)",
            sum(len(tickers) for tickers in unlisted.values()),
            ", ".join(named[:CATEGORY_FILTER_MAX_NAMED_SERIES]),
            f", and {more} more" if more > 0 else "")
    return kept


def _filter_by_category(pairs: list, settings: LiveSettings, listing_client, *,
                        series_categories: dict | None = None) -> list:
    """
    Drop the pairs filed under an excluded category or an excluded tag.

    Files each pair by MARKET A's series through historical.series_labels,
    the dashboard's filing rule, and keeps it by config.trade_filter, the one
    definition of the filter: the pair's category is not excluded, and its
    first tag is not excluded, either plainly ("Basketball", under every
    category) or tied to its category ("Sports · Basketball", in that
    category alone). So every category and tag not excluded trades, one the
    backtest never saw included. Names are compared without regard to case.

    Fails CLOSED: with no listing nothing is kept, rather than filing nearly
    every KX ticker as "Other", and its WARNING is the one line saying why,
    since the run exits EXIT_OK. With any category or tag excluded, a pair
    whose market-A series the listing lacks (a series newer than the cached
    listing, say), or whose event ticker is blank, is not kept either: its
    category would come from infer_category's ticker-prefix guess and its tag
    would read "General", so it could trade through the exclusion of its real
    category or tag. One WARNING counts them (silent at zero). An excluded
    category or plain tag that no listed series and no pair of this run
    carries draws a typo WARNING (an excluded name of that kind excludes
    nothing), and so does an excluded tied tag whose category and tag are
    not one series' labels together.

    Args:
        pairs (list): CandidatePairs from the time-series finder, before enrichment.
        settings (LiveSettings): The run's toggles.
        listing_client: A production KalshiClient, or None to read the cached
            /series listing only (dev: the sandbox key never signs a prod request).
        series_categories (dict | None): Keyword-only. Kalshi's /series listing
            when the caller has already read it; None reads it here.

    Returns:
        list: The kept pairs, in their original order — the input list itself,
            with no request, when no filter is set; [] when there is no listing.
    """
    if settings.exclude_categories is None and settings.exclude_tags is None:
        return pairs
    # Kalshi's category and tags per series, the map the dashboard files by,
    # unless the caller has read it already
    if series_categories is None:
        series_categories = load_series_categories(listing_client)
    # The filter in the "Live settings:" line's own words
    wanted = describe_trade_filter(settings)
    if not series_categories:
        where = ("no cached copy exists (a dev run reads the cached copy only — a "
                 "production run or a backtest fetches it)" if listing_client is None
                 else "Kalshi's /series listing could not be read and no cached copy exists")
        logging.warning(
            "Category/tag filter (%s) is set but %s — no pair can be filed, so this "
            "run trades none", wanted, where)
        return []
    # Cross-module: the one definition of the filter (config.trade_filter)
    keeps = trade_filter(settings)
    kept: list = []
    dropped: Counter = Counter()
    # The series of the pairs left out because the listing does not file them
    unlisted: Counter = Counter()
    # Every (category, tag) a pair of this run was filed under, case-folded
    filed: set = set()
    for pair in pairs:
        # Filed exactly as the dashboard files a trade of this event
        category, tag = _pair_labels(pair, series_categories)
        filed.add((category.casefold(), tag.casefold()))
        # With nothing excluded every pair is kept, wherever it was filed
        if settings.exclude_categories is not None or settings.exclude_tags is not None:
            event = pair.market_a.event_ticker
            # Cross-module: market A's literal series, the key the listing files by
            series = series_ticker(event) if isinstance(event, str) else ""
            if not series or series not in series_categories:
                # Filed by a ticker-prefix guess: its real category and tag
                # are not known, and may be ones this run excludes
                unlisted[series or "(no event ticker)"] += 1
                continue
        if keeps(category, tag):
            kept.append(pair)
        else:
            # The pair's category and tag, written as a filter ties a tag
            dropped[f"{category}{TAG_SCOPE_SEPARATOR}{tag}"] += 1
    if unlisted:
        named = [name for name, _ in unlisted.most_common(CATEGORY_FILTER_MAX_NAMED_SERIES)]
        more = len(unlisted) - len(named)
        logging.warning(
            "Category/tag filter: %d candidate pairs left out because their series is not "
            "in Kalshi's /series listing, so their category and tag are not known and may "
            "be ones this run excludes (series: %s%s)", sum(unlisted.values()), ", ".join(named),
            f", and {more} more" if more else "")
    logging.info(
        "Category/tag filter (%s): kept %d of %d candidate pairs%s", wanted,
        len(kept), len(pairs),
        "" if not dropped else " — dropped " + ", ".join(
            f"{name} {n}" for name, n in dropped.most_common()))
    # A name matching no listed label and no pair is almost certainly a typo.
    # Known labels: each listed series' category and first tag, filed as
    # series_labels files them, plus what this run's pairs were filed under
    known = filed | {((c or "Uncategorised").casefold(), (t[0] if t else "General").casefold())
                     for c, t in series_categories.values()}
    known_cats = {c for c, _ in known}
    known_tags = {t for _, t in known}
    for name in settings.exclude_categories or ():
        if name.casefold() not in known_cats:
            logging.warning(
                "Excluded category %r names no category in Kalshi's listing of %d series, "
                "nor any this run's pairs were filed under — check the spelling; it "
                "excludes nothing", name, len(series_categories))
    for name in settings.exclude_tags or ():
        # Cross-module: the category a tag is tied to (None for a plain tag),
        # split as the filter itself splits it
        category, tag = split_tag(name)
        if category is None:
            if tag.casefold() not in known_tags:
                logging.warning(
                    "Excluded tag %r is no series' first tag in Kalshi's listing of %d "
                    "series, nor any this run's pairs were filed under — check the "
                    "spelling; it excludes nothing", name, len(series_categories))
        elif (category.casefold(), tag.casefold()) not in known:
            # A tied tag has to be one series' category and first tag together
            logging.warning(
                "Excluded tag %r is no series' category and first tag in Kalshi's listing "
                "of %d series, nor any this run's pairs were filed under — check the "
                "spelling; it excludes nothing", name, len(series_categories))
    return kept


def _with_categories(pairs: list, settings: LiveSettings, series_categories: dict | None) -> list:
    """
    With per-category k on, file each pair under its Kalshi category (CandidatePair.category).

    The category is the row of the run's k table the pair's k is read from.
    Each pair a run may buy or add to (an add-on comes out of the
    time-series finder as a candidate pair too, with held set) is filed by
    market A's event ticker through historical.listed_category, the one
    filing rule per-category k reads, which never guesses a category from
    the ticker prefix. Both run modes call it right after the category/tag
    filter and before enrichment, whose copies of each pair keep the
    category, so compute_trade sizes each pair at the k the run's table
    gives its category in the band of its mid spread (strategy.pair_k).

    With per-category k off nothing reads a pair's category, so the pairs
    are handed back as they came, unfiled, and nothing is logged: a run
    with the mode off sizes, logs and records exactly what it would
    without this step. With it on and no category listing at all (a
    production run's /series read and its saved copy both failed, or a dev
    run, which reads the saved copy only, found none), nothing is kept, with
    one WARNING: the run buys and adds nothing rather than size pairs it
    cannot file (sales, and trims through their own check, are decided
    before). With it on, the pairs whose series the listing lacks are
    counted in one WARNING, by series (silent at zero); they keep no
    category, and the sizer refuses them.

    Args:
        pairs (list): CandidatePairs from the time-series finder, after the
            category/tag filter.
        settings (LiveSettings): The run's toggles (category_k).
        series_categories (dict | None): Kalshi's /series listing, as the
            run read it (historical.load_series_categories); {} or None when
            it could not be read.

    Returns:
        list: With per-category k on, copies of the pairs, each with its
            category (None when the listing lacks its series), in their
            original order, or [] with no listing; with it off, the pairs
            themselves.
    """
    if settings.category_k is None:
        # Nothing reads the category with the mode off: the pairs as they came
        return pairs
    if not series_categories:
        logging.warning("Per-category k is on but Kalshi's category listing could not be "
                        "read: no pair is bought or added to this run")
        return []
    # Cross-module: the one filing rule per-category k reads (no ticker-prefix guess)
    filed = [dc_replace(pair, category=listed_category(pair.market_a.event_ticker,
                                                        series_categories))
             for pair in pairs]
    # The series of the pairs filed under no category, which the sizer refuses
    unlisted: Counter = Counter()
    for pair in filed:
        if pair.category is None:
            event = pair.market_a.event_ticker
            # Cross-module: market A's literal series, the key the listing files by
            series = series_ticker(event) if isinstance(event, str) else ""
            unlisted[series or "(no event ticker)"] += 1
    if unlisted:
        named = [name for name, _ in unlisted.most_common(CATEGORY_FILTER_MAX_NAMED_SERIES)]
        more = len(unlisted) - len(named)
        logging.warning(
            "Per-category k: %d candidate pair(s) have no category, because their series is "
            "not in Kalshi's /series listing, so the k table gives them no k and they are "
            "not bought or added to (series: %s%s)", sum(unlisted.values()),
            ", ".join(named), f", and {more} more" if more else "")
    return filed


def print_pairs_table(candidate_pairs: list, display_specs: dict) -> None:
    """
    Log a table of every candidate pair, with the planned trade for the
    selected ones.

    Each row shows the two markets, each leg's outcome label and exchange
    shard, each market's close date, the prices, whether the pair is tradeable,
    and for a selected pair the contract counts, profit if won, monthly return
    if it wins, expected monthly return (what it is expected to earn on the
    money it puts at risk, per 30 days) and Kelly fraction (the share of the
    portfolio value Kelly calls for). The counts of a trade that adds to a
    pair the account already holds are followed by "(adds to N held)", N being
    the contracts held on each market.

    Args:
        candidate_pairs (list): Every CandidatePair the scanner returned.
        display_specs (dict): id(pair) -> the selected TradeSpec, at the size it will trade at.

    Returns:
        None

    Raises:
        ValueError: For a selected pair whose type is not "time_series"
            (scanner.leg_sides); compute_trade refuses such a pair, so it
            never has a spec.
    """
    rows = []
    for pair in candidate_pairs:
        spec = display_specs.get(id(pair))
        # Price columns come from the spec's own pair when there is one: that is
        # the marginal fill price for the recommended size, so the prices and
        # the trade on a row always describe the same thing. Candidates with no
        # spec keep the enrichment-stage quote.
        priced = spec.pair if spec else pair
        if spec:
            # Sides rendered next to each count, in market order (A then B)
            side_a, side_b = leg_sides(pair.pair_type)
            trade_str   = f"{spec.x}× {side_a.upper()}(A) + {spec.y}× {side_b.upper()}(B)"
            # Cross-module: a trade adding to a held pair says how much is held
            held = pair_held(spec.pair)
            if held is not None:
                trade_str += f" (adds to {count_text(held.count)} held)"
            profit_str  = f"${spec.min_payoff:.2f}"
            monthly_str = f"{spec.monthly_profit_ratio:.2%}/mo"
            expected_str = ("—" if spec.expected_monthly_return is None
                            else f"{spec.expected_monthly_return:.2%}/mo")
            kelly_str   = f"{spec.kelly_fraction:.1%} (p={spec.kelly_p:.2f})"
        else:
            trade_str   = "—"
            profit_str  = "—"
            monthly_str = "—"
            expected_str = "—"
            kelly_str   = "—"

        rows.append([
            pair.pair_type,
            # display_title prefixes the event title for MVE markets so multi-choice
            # option labels (e.g. "Trump", "Above $80k") carry their event context
            _truncate(display_title(pair.market_a)),
            _truncate(display_title(pair.market_b)),
            # DR-17: the outcome label in its own cells — display_title
            # appends it at the END, so _truncate's 40-character cut on the
            # title cells above drops it first on any title that runs past 40
            # characters, which the daily families this exists for all do
            _truncate(getattr(pair.market_a, "subtitle", "") or "—", 24),
            _truncate(getattr(pair.market_b, "subtitle", "") or "—", 24),
            # Which exchange shard each leg's market is on ("a/b"); each
            # order goes to its own leg's shard
            f"{pair.market_a.exchange_index}/{pair.market_b.exchange_index}",
            _format_deadline(pair.market_a.close_time),
            _format_deadline(pair.market_b.close_time),
            f"{priced.pA:.2%}",
            f"{priced.pB:.2%}",
            # The NO ask of market B — the traded NO-leg price of a time-series
            # pair (depth-weighted after enrichment)
            f"{priced.nB:.2%}",
            "YES ✓" if pair.tradeable else "no",
            trade_str,
            profit_str,
            monthly_str,
            expected_str,
            kelly_str,
        ])

    headers = [
        "Type",
        "Market A", "Market B", "Outcome A", "Outcome B",
        "Shards",
        "A Close", "B Close",
        "pA (YES)", "pB (YES)", "nB (NO)",
        "Tradeable?", "Recommended Trade", "Profit (win)", "Monthly Return",
        "Expected Monthly Return", "Kelly",
    ]
    table = tabulate(rows, headers=headers, tablefmt="rounded_outline")
    for line in table.splitlines():
        logging.info(line)


def _log_shard_coverage(shard_statuses, market_shards: set, balance_shards: set) -> None:
    """
    Run scanner.check_shard_coverage() and emit its findings at the right
    severity, shared by both _run_dev and _run_prod so the logging split
    (critical vs warning vs "full coverage" vs "unassessable") lives in one
    place.

    A run must only ever CLAIM full coverage when every shard the exchange
    advertises was actually scanned; a missing shard is reported loudly but
    never aborts the run — trading continues on whatever was covered. When NO
    advertised shard was scannable (every one explicitly trading-inactive —
    an exchange-wide halt), check_shard_coverage's two loops are empty and it
    returns ([], []), which used to print the same "Full shard coverage" line
    a healthy run prints (TS-01); that case now warns instead. A shard whose
    trading_active is None (flag absent or unreadable, TS-04) counts as
    scannable, matching scanner.inactive_shard_indexes; a re-typed "false"
    does NOT, because scanner.fetch_shard_statuses normalises it to a real
    False first (TS-04b).

    While config.INCLUDE_MVE_MARKETS is off the run reads no combo markets,
    so the shard the exchange keeps for them yields none. That shard
    (scanner.unread_combo_shards) gets one INFO line saying it was not read,
    and is neither reported as a gap nor named among the scanned shards.

    Args:
        shard_statuses (dict | None): Return value of scanner.fetch_shard_statuses().
        market_shards (set): exchange_index values seen among the markets
            ingest read, before any was left out (the fetch's ingest_out["read_shards"]).
        balance_shards (set): exchange_index values holding a nonzero balance.

    Returns:
        None
    """
    if shard_statuses is None:
        logging.info("Per-shard exchange status unavailable — coverage not assessable.")
        return
    # The combo shard yields nothing while combo markets are not read
    # (config.INCLUDE_MVE_MARKETS off); that is the bot's choice, not a gap
    unread = unread_combo_shards(shard_statuses, market_shards)
    for idx in sorted(unread):
        logging.info(
            "Shard %d (%s) not read: it holds only combo markets, which this "
            "bot does not read (config.INCLUDE_MVE_MARKETS is off)",
            idx, shard_statuses[idx].get("description") or "",
        )
    # Pure comparison of advertised vs. observed shards; this function only
    # decides how loudly to log what check_shard_coverage found.
    critical, warnings = check_shard_coverage(
        shard_statuses, market_shards, balance_shards, unread_shards=unread)
    # Coverage may only be CLAIMED over shards that were scannable.
    # check_shard_coverage deliberately skips trading-inactive shards (their
    # ingest drop already warned), so an all-inactive exchange yields ([], [])
    # — which read as success (TS-01). Only a False is inactive (a real bool
    # by now: scanner.fetch_shard_statuses recovers a re-typed "false" into
    # one); None (flag unknown) is scannable, matching inactive_shard_indexes.
    # A combo shard left unread is not scanned either, so it is not named as
    # one in the "Full shard coverage" line below
    scannable = sorted(
        idx for idx, st in shard_statuses.items()
        if st.get("trading_active") is not False and idx not in unread
    )
    for problem in critical:
        # Same severity channel as orphaned positions — this must never be missable.
        logging.critical("SHARD COVERAGE FAILURE: %s", problem)
    for problem in warnings:
        logging.warning("Shard coverage: %s", problem)
    if not scannable:
        if unread:
            # Inactive but for a combo shard left unread: still nothing scanned
            logging.warning(
                "Shard coverage NOT claimable: no advertised shard was scanned "
                "(%d trading-inactive, %d not read because it holds only combo "
                "markets) — markets were ingested from %d shard(s)",
                len(shard_statuses) - len(unread), len(unread), len(market_shards),
            )
        else:
            logging.warning(
                "Shard coverage NOT claimable: all %d advertised shards are "
                "trading-inactive — markets were ingested from %d shard(s)",
                len(shard_statuses), len(market_shards),
            )
    elif not critical and not warnings:
        # Lists the shards actually scanned, not every advertised one — a
        # funded-but-halted shard is no longer folded into "full".
        logging.info("Full shard coverage: shards %s scanned", scannable)


def _needs_every_market(model: "model_live.LoadedModel | None") -> bool:
    """
    Say whether the market fetch must keep every market for this run's model.

    A model that compares a pair's price gap with the prices of the deadlines
    after it (model_live.reads_later_deadlines) reads contracts the run would
    never buy. The fetch leaves such contracts out (scanner.never_paired), and
    the model would then read "no later deadline" where the pair database it
    learned from holds one. The filters after the fetch still keep every one
    of them out of the run's purchases.

    Args:
        model (LoadedModel | None): The run's model; None outside model mode.

    Returns:
        bool: True when the model reads them (one INFO line says so).
    """
    if model is None or not model_live.reads_later_deadlines(model):
        return False
    logging.info("Keeping every market this run: the model compares each pair with the "
                 "contracts at later deadlines, some of which the run would never buy")
    return True


def _markets_always_kept(client, settings: LiveSettings, held_positions: dict,
                         listing_complete: bool) -> tuple[frozenset | None, object]:
    """
    Name the markets the market fetch must keep whatever their price or close, or None to keep all.

    The fetch leaves out markets the run could never buy (scanner.never_paired),
    but selling, trimming, the held-ladder lookup and adding to held pairs
    read other markets from the run's list: every held market and, for a
    lone leg's wait after its last trade (seller._last_fill), any market on
    its ladder the account has traded. So the set is the held tickers, plus,
    when anything is held and a trim or add-on would read the account's fills
    (rebalancing on, with a wait or a minimum price move:
    seller.rebalance_reads_fills), every ticker in those fills. The fills are
    then read here, once, and handed back so both planners use this one read.
    With a minimum price move set and a held market missing from Kalshi's live
    list of fills, its archive of older fills is read too
    (scanner.add_archived_fills), so the move can still be measured from a
    pair's last trade; an archive that cannot be read adds nothing.
    Fails closed: None, meaning keep every market, when the positions listing
    was cut short (a held market may be missing from it) or the fills could
    not be read (the planners then refuse, as when their own read fails).

    Args:
        client: KalshiClient for production, from auth.build_client("prod").
        settings (LiveSettings): The run's settings (rebalance, rebalance_wait_days
            and min_price_move are read).
        held_positions (dict): ticker -> HeldPosition, from scanner.get_held_positions.
        listing_complete (bool): Whether the positions listing was read to its end.

    Returns:
        tuple[frozenset | None, object]: The tickers to keep, or None to keep every
            market (with one INFO line saying why); and the fills read here
            (FillTimes, or None when that read failed), or
            seller.FILLS_NOT_READ when none was needed.

    Raises:
        ValueError: When settings.rebalance_wait_days is not a valid number of days.
    """
    if not listing_complete:
        logging.info("Keeping every market this run: the list of the account's positions "
                     "was cut short, so a held market may be missing from it")
        return None, FILLS_NOT_READ
    keep = set(held_positions)
    fills = FILLS_NOT_READ
    # Cross-module: whether a trim or an add-on would read the fills this run
    if settings.rebalance and held_positions and rebalance_reads_fills(settings):
        # Cross-module: the run's one read-only walk of the account's fills
        fills = get_fill_times(client)
        if fills is None:
            logging.info("Keeping every market this run: the account's fills could not "
                         "be read, so the markets it has traded are not known")
            return None, fills
        # The price move is measured from a pair's last trade. A held market with
        # no fill in the live list may have last traded before that list begins
        if (settings.min_price_move is not None and fills.oldest is not None
                and any(ticker not in fills.latest for ticker in held_positions)):
            # Cross-module: one more read-only walk, of the archive. It comes after
            # the live list, so a fill that moves between the two reads is still seen
            fills = add_archived_fills(client, fills)
        keep |= set(fills.latest)
    return frozenset(keep), fills


def _blind_run_reason(markets_read: int, shard_statuses, inactive_shards: set) -> str | None:
    """
    Decide whether this run scanned NOTHING at all, and name the reason.

    The single definition of "blind run" for BOTH run modes, so dev and prod
    can never silently disagree about what one is. A blind run is any run whose
    market ingest yielded nothing to pair, and it must be reported with
    EXIT_NO_TRADEABLE_SHARDS rather than EXIT_OK: EXIT_OK claims "scanned
    everything, found no edge", which would let scheduler.run_job record the
    scheduled slot as satisfied by a run that never looked at a single book
    (TS-01).

    Two independent causes, checked in that order because the first is the
    more specific diagnosis:

    1. Every advertised exchange shard is trading-inactive (the exchange-wide
       halt observed live 2026-09-03) — ingest dropped every market by design.
       Kept as its OWN disjunct rather than folded into the census below,
       because the two are not equivalent: a halt that still leaves one stray
       market ingested (e.g. one tagged with a shard /exchange/status does not
       advertise) would pass a census test while every advertised book is shut.
    2. Ingest produced zero markets for any other reason — most importantly
       when scanner.fetch_shard_statuses() returned None, which it does on ANY
       internal failure (it is fail-soft by design, and correctly so). That
       makes `shard_statuses` falsy, so cause 1 cannot fire, and an ingest that
       came back empty used to exit EXIT_OK claiming a clean scan (VI-02).

    This must be evaluated on what ingest READ, before anything was left
    out: the fetch's own leaving out of markets the run could never buy,
    and the held-ticker and horizon filters, all legitimately empty the
    list on a healthy exchange (`--max-horizon-days 1` on a quiet week),
    which is "no edge", not blind.

    Args:
        markets_read (int): How many markets ingest read (the fetch's
            ingest_out["read"]), before anything was left out.
        shard_statuses (dict | None): Return value of
            scanner.fetch_shard_statuses(). None (breakdown unavailable) makes
            cause 1 unknowable, which is why cause 2 exists.
        inactive_shards (set): Return value of
            scanner.inactive_shard_indexes(shard_statuses) — only ever a subset
            of the advertised shards, so equality with the advertised set means
            "every one of them".

    Returns:
        str | None: A ready-to-log sentence naming which cause fired, or None
            when the run actually scanned something and is not blind.

    Raises:
        Nothing. This is a pure comparison over already-fetched values; it
        performs no I/O and swallows nothing.
    """
    if shard_statuses and inactive_shards == set(shard_statuses):
        return (
            f"Every advertised exchange shard is trading-inactive "
            f"({sorted(inactive_shards)}) — nothing can be scanned this run"
        )
    if not markets_read:
        return "Ingest produced zero markets — nothing can be scanned this run"
    return None


# argparse destination -> the flag an operator types, for the usage error
_LIVE_FLAGS = (
    ("tier_floors", "--tier-floors/--no-tier-floors"),
    ("spread_min", "--spread-min"),
    ("spread_max", "--spread-max"),
    ("interval_discount", "--interval-discount"),
    ("size_cap", "--size-cap"),
    ("rebalance", "--rebalance/--no-rebalance"),
    ("min_price_move", "--min-price-move"),
    ("no_min_price_move", "--no-min-price-move"),
    ("rebalance_min_days_to_maturity", "--rebalance-min-days-to-maturity"),
    ("no_rebalance_min_days_to_maturity", "--no-rebalance-min-days-to-maturity"),
    ("rebalance_wait_days", "--rebalance-wait-days"),
    ("sell_at", "--sell-at"),
    ("no_sell", "--no-sell"),
    ("sell_min_days", "--sell-min-days"),
    ("no_sell_min_days", "--no-sell-min-days"),
    ("buy_min_days_to_close", "--buy-min-days-to-close"),
    ("no_buy_min_days_to_close", "--no-buy-min-days-to-close"),
    ("pair_choice", "--pair-choice"),
    ("k_by_days", "--k-by-days"),
    ("no_k_by_days", "--no-k-by-days"),
    ("exclude_category", "--exclude-category"),
    ("no_exclude_category", "--no-exclude-category"),
    ("exclude_tag", "--exclude-tag"),
    ("no_exclude_tag", "--no-exclude-tag"),
    ("category_k", "--category-k"),
    ("no_category_k", "--no-category-k"),
    ("model", "--model"),
    ("no_model", "--no-model"),
    ("model_rules", "--model-rules"),
)

# The cap flag, which takes a whole percent where LiveSettings holds a fraction
_LIVE_PERCENT_FLAGS = frozenset({"size_cap"})


def _model_held_text(model_rules: str) -> str:
    """
    Name each toggle model mode holds fixed, with its value, as the "Live settings:" line does.

    --model's help names them, since that flag sets them for the run
    before the other flags.

    Args:
        model_rules (str): "Model rules", one of config.MODEL_RULES_CHOICES,
            which decides whether the spread band and "Skip if closing
            within" are among them.

    Returns:
        str: E.g. "tier floors off, spread band none, ..." for
            config.model_fixed_toggles(model_rules), in its order.
    """
    # Cross-module: each toggle's label and value in the "Live settings:" line's words
    return ", ".join(f"{live_setting_label(name)} {live_setting_text(name, value)}"
                     for name, value in model_fixed_toggles(model_rules).items())


def _resolve_live_settings(args, parser) -> tuple[LiveSettings, LiveSettings]:
    """
    Resolve this run's LiveSettings: the saved live defaults, with each given flag laid over.

    The run's one read of the saved defaults (config.live_defaults; the AST
    pin test_ast_live_path_reads_toggles_only_through_live_settings allows no
    other caller); there is no fallback to config.py's toggle constants.
    LiveSettings re-validates the result, so a flag meets the same rules as a
    saved value, and the result keeps the defaults' origin.
    --exclude-category and --exclude-tag each replace the whole saved list.
    --category, --any-category, --tag and --any-tag, which the exclude flags
    replaced, are refused with the replacement named, in that order; then
    --no-category, which is no flag but a near miss of --no-exclude-category
    and --no-category-k, naming both; and then --same-title-size-cap, whose
    setting is gone (the bot trades time-series pairs only), whatever value
    it is given.
    --no-sell also clears the minimum of days, and --no-rebalance the minimum
    price move and the days to maturity, since none of them is allowed without
    its switch. --buy-min-days-to-close N sets the run's "Skip if closing
    within" days and --no-buy-min-days-to-close turns it off; it needs no
    switch. --rebalance-wait-days N sets the run's "Wait after a trade" days
    (one of config.REBALANCE_WAIT_DAYS_CHOICES); it has no off and needs no
    switch either. --pair-choice sets the run's "Pair choice" (one of
    config.PAIR_CHOICES), beside any other setting.
    --k-by-days JSON sets the run's K by days values, read by
    config.load_k_by_days_json (refused text is exit 2, naming the problem):
    the run then sizes, adds to and trims each pair at the k of the days
    between its deadlines, and keeps its k but uses it nowhere. It needs the
    pair choice "expected" and the settings its values were measured with
    (config.KDaysRules), saved or given; a flag or a saved value that breaks
    one is refused, naming it. --no-k-by-days turns it off.
    --category-k JSON sets the run's per-category k table, read by
    config.load_k_table_json (a refused table is exit 2, naming the problem):
    the run then sizes, adds to and trims each pair at its own k from it, and
    keeps its k (--interval-discount) but uses it nowhere.
    --no-category-k turns per-category k off. A table needs the toggles
    config.CATEGORY_K_FIXED_TOGGLES holds fixed at their values, saved or
    given, so one laid over saved defaults that break them is refused,
    naming each. --model JSON turns model mode on for this run with that
    model pin (config.model_pin_from_json; a refused pin is exit 2, naming
    the problem): every value config.model_fixed_toggles holds fixed is laid
    over the saved defaults first, with the pin, and every other flag after
    them, so the saved size cap, rebalance settings and exclusions carry
    over, and a flag whose value differs from a fixed one is refused by
    LiveSettings, naming each. --interval-discount is kept but unused in
    model mode. --no-model turns model mode off, and Model rules back to
    "all_pairs". --model-rules sets which pairs a model may buy (one of
    config.MODEL_RULES_CHOICES); left out, the saved choice stands. With
    "my_rules" the saved spread band and "Skip if closing within" are not
    among the values laid over, so --model never replaces them. With
    "all_pairs" given over a saved model that keeps them, they are laid over
    as --model lays them. "my_rules" with no model is refused by
    LiveSettings. A saved file that holds a
    setting this version does not have, as one an older version saved can, is
    refused like any other bad file. Runs before logging is set up, so a
    refusal logs nothing and sends no request.

    Args:
        args (argparse.Namespace): The parsed flags; a missing attribute reads
            as not given.
        parser (argparse.ArgumentParser): Used to report a refusal.

    Returns:
        tuple[LiveSettings, LiveSettings]: (this run's settings, the saved
            defaults they were built from), equal when no toggle flag was given.

    Raises:
        SystemExit: Status 2 (parser.error) when no live defaults are saved,
            the saved file is refused, a retired flag is given, or a
            flag's value is invalid (a --model pin that cannot be read included).
    """
    # The include lists became exclude lists: an old flag names its replacement
    # rather than being read the old way
    if getattr(args, "retired_category", None):
        parser.error("--category no longer exists: the category filter is now a list of "
                     "categories NOT to trade, and every other category trades. Use "
                     "--exclude-category NAME (repeatable), or --no-exclude-category to "
                     "exclude none")
    if getattr(args, "retired_any_category", None):
        parser.error("--any-category no longer exists: use --no-exclude-category (exclude "
                     "no category)")
    if getattr(args, "retired_tag", None):
        parser.error("--tag no longer exists: the tag filter is now a list of tags NOT "
                     "to trade, and every other tag trades. Use --exclude-tag NAME "
                     "(repeatable), or --no-exclude-tag to exclude none")
    if getattr(args, "retired_any_tag", None):
        parser.error("--any-tag no longer exists: use --no-exclude-tag (exclude no tag)")
    # Not a flag, but a near miss of two: refused naming both, so it is never
    # read as --no-category-k, which turns per-category k off
    if getattr(args, "refused_no_category", None):
        parser.error("--no-category is not a flag: use --no-exclude-category to exclude no "
                     "category this run, or --no-category-k to turn per-category k off")
    # The same-title cap went with same-title pairs. A defaults server still
    # running older code passes this flag on every run it starts, so the
    # refusal names the remedy as well as the reason
    if getattr(args, "retired_same_title_size_cap", None) is not None:
        parser.error("--same-title-size-cap no longer exists: the bot trades time-series "
                     "pairs only, so there is no same-title cap to set. A defaults server "
                     "still running older code sends it with every run it starts: stop that "
                     "server (Ctrl-C in the terminal running ./start_dashboard.sh or python3 "
                     "-m kalshi_betting.defaults_server) and start ./start_dashboard.sh again")
    try:
        # The saved live defaults: the reference, and the base the flags lay over.
        # There is no fallback: with none saved, the run does not start
        reference = live_defaults()
    except LiveDefaultsMissing as exc:
        parser.error(str(exc))
    except LiveDefaultsError as exc:
        # The defaults server will not save over a file it refuses, so the
        # remedy is to fix the file, or to delete it before saving new ones
        parser.error(f"the saved live defaults are refused ({exc}): fix the file, or delete "
                     f"it and then save new ones through the defaults server, "
                     f"./start_dashboard.sh (or python3 -m kalshi_betting.defaults_server): "
                     f"its --seed, or the dashboard's Trading tab "
                     f"— the server will not save over a file it refuses")
    overrides: dict = {}
    # Model mode first: --model lays every toggle model mode holds fixed, and
    # the pin, over the saved defaults, and the flags below then lay over
    # that, so a flag whose value differs from a fixed one is refused by
    # LiveSettings, naming each (a run the Trading tab starts passes every
    # toggle as a flag). --no-model turns model mode off for this run
    # (argparse keeps the two exclusive)
    # "Model rules" decides which toggles those are, by the flag's choice or
    # else the saved one
    rules = getattr(args, "model_rules", None)
    if rules is not None:
        overrides["model_rules"] = rules
    if getattr(args, "no_model", None):
        overrides["model"] = None
        # My rules exists only with a model, so it goes with the model
        overrides.setdefault("model_rules", MODEL_RULES_ALL)
    elif rules is not None and reference.model is not None:
        # The saved model under the choice given: at all pairs, a spread band
        # and closing rule that a saved "My rules" kept are lifted
        overrides.update(model_fixed_toggles(rules))
    if getattr(args, "model", None) is not None:
        try:
            # The one strict reader of a pin's text, which the saved file's
            # reader shares, so a flag meets the saved file's rules
            pin = model_pin_from_json(args.model)
        except ValueError as exc:
            parser.error(f"--model: {exc}")   # exit 2, before any market data is read
        overrides.update(model_fixed_toggles(
            overrides.get("model_rules", reference.model_rules)))
        overrides["model"] = pin
    if getattr(args, "tier_floors", None) is not None:
        overrides["tier_floors"] = args.tier_floors
    lo, hi = getattr(args, "spread_min", None), getattr(args, "spread_max", None)
    if lo is not None or hi is not None:
        # The side not given keeps the band the flags lay over: the saved one,
        # or model mode's when --model is given
        band = overrides.get("spread_band", reference.spread_band)
        overrides["spread_band"] = (band[0] if lo is None else lo,
                                    band[1] if hi is None else hi)
    if getattr(args, "interval_discount", None) is not None:
        overrides["interval_discount"] = args.interval_discount
    if getattr(args, "size_cap", None) is not None:
        overrides["size_cap"] = args.size_cap / 100
    # --no-rebalance clears the minimum price move and the days to maturity too;
    # --min-price-move and --rebalance-min-days-to-maturity then set one each
    # (LiveSettings refuses either with rebalancing off)
    rebalance = getattr(args, "rebalance", None)
    if rebalance is not None:
        overrides["rebalance"] = rebalance
        if not rebalance:
            overrides["min_price_move"] = None
            overrides["rebalance_min_days_to_maturity"] = None
    if getattr(args, "no_min_price_move", None):
        overrides["min_price_move"] = None
    if getattr(args, "min_price_move", None) is not None:
        # The flag takes whole cents; LiveSettings holds dollars
        overrides["min_price_move"] = args.min_price_move / 100
    if getattr(args, "no_rebalance_min_days_to_maturity", None):
        overrides["rebalance_min_days_to_maturity"] = None
    if getattr(args, "rebalance_min_days_to_maturity", None) is not None:
        overrides["rebalance_min_days_to_maturity"] = args.rebalance_min_days_to_maturity
    # "Wait after a trade": it has no off, so it needs no switch and --no-rebalance
    # leaves it as saved
    if getattr(args, "rebalance_wait_days", None) is not None:
        overrides["rebalance_wait_days"] = args.rebalance_wait_days
    # --no-sell clears the level and the minimum of days; --sell-at and
    # --sell-min-days then set one each (LiveSettings refuses a minimum with no level)
    if getattr(args, "no_sell", None):
        overrides["sell_at"] = None
        overrides["sell_min_days"] = None
    if getattr(args, "sell_at", None) is not None:
        overrides["sell_at"] = args.sell_at / 100
    if getattr(args, "no_sell_min_days", None):
        overrides["sell_min_days"] = None
    if getattr(args, "sell_min_days", None) is not None:
        overrides["sell_min_days"] = args.sell_min_days
    # "Skip if closing within": --no-buy-min-days-to-close turns it off for this
    # run, --buy-min-days-to-close N sets it (argparse keeps the two exclusive)
    if getattr(args, "no_buy_min_days_to_close", None):
        overrides["buy_min_days_to_close"] = None
    if getattr(args, "buy_min_days_to_close", None) is not None:
        overrides["buy_min_days_to_close"] = args.buy_min_days_to_close
    # "Pair choice": it has no off, so it needs no switch
    if getattr(args, "pair_choice", None) is not None:
        overrides["pair_choice"] = args.pair_choice
    # K by days: --no-k-by-days turns it off for this run, --k-by-days sets
    # this run's values (argparse keeps the two exclusive)
    if getattr(args, "no_k_by_days", None):
        overrides["k_by_days"] = None
    if getattr(args, "k_by_days", None) is not None:
        try:
            # The one strict reader of the values' text, which the saved
            # file's reader shares, so a flag meets the saved file's rules
            overrides["k_by_days"] = load_k_by_days_json(args.k_by_days)
        except ValueError as exc:
            parser.error(f"--k-by-days: {exc}")   # exit 2, before any market data is read
    # --exclude-category / --exclude-tag (repeatable) set the filter;
    # --no-exclude-category / --no-exclude-tag clear the saved one (argparse
    # keeps each pair mutually exclusive)
    if getattr(args, "exclude_category", None) is not None:
        overrides["exclude_categories"] = tuple(args.exclude_category)
    elif getattr(args, "no_exclude_category", None):
        overrides["exclude_categories"] = None
    if getattr(args, "exclude_tag", None) is not None:
        overrides["exclude_tags"] = tuple(args.exclude_tag)
    elif getattr(args, "no_exclude_tag", None):
        overrides["exclude_tags"] = None
    # Per-category k: --no-category-k turns it off for this run, --category-k
    # sets this run's table (argparse keeps the two exclusive)
    if getattr(args, "no_category_k", None):
        overrides["category_k"] = None
    if getattr(args, "category_k", None) is not None:
        try:
            # The one strict reader of a table's text, which the saved file's
            # reader shares, so a flag meets the saved file's rules
            overrides["category_k"] = load_k_table_json(args.category_k)
        except ValueError as exc:
            parser.error(f"--category-k: {exc}")   # exit 2, before any market data is read
    try:
        # replace re-validates every field (LiveSettings.__post_init__)
        return dc_replace(reference, **overrides), reference
    except ValueError as exc:
        # Given means not None, never truthy: 0 is a given --spread-min and
        # False a given --no-tier-floors (the --any-* switches default to None)
        given = [(dest, flag) for dest, flag in _LIVE_FLAGS
                 if getattr(args, dest, None) is not None]
        message = (f"invalid live setting for this run "
                   f"({', '.join(flag for _, flag in given)}): {exc}")
        percent = [flag for dest, flag in given if dest in _LIVE_PERCENT_FLAGS]
        if percent:
            # The flag's own unit, from the one grid definition (SIZE_CAP_STEP)
            step = f"{SIZE_CAP_STEP * 100:g}"
            message += (f" ({' and '.join(percent)} take{'s' if len(percent) == 1 else ''} "
                        f"a whole percent, a multiple of {step} from {step} to 100, read "
                        "as that percent / 100)")
        if any(dest == "sell_at" for dest, _ in given):
            # --sell-at's unit, from its grid definition (SELL_AT_STEP)
            sell_step = f"{SELL_AT_STEP * 100:g}"
            message += (f" (--sell-at takes a whole percent, a multiple of {sell_step} "
                        f"from {sell_step} to 100, read as that percent / 100)")
        if any(dest == "min_price_move" for dest, _ in given):
            # --min-price-move's unit, from its grid definition (PRICE_MOVE_STEP_CENTS)
            message += (" (--min-price-move takes whole cents, a multiple of "
                        f"{PRICE_MOVE_STEP_CENTS} from {PRICE_MOVE_STEP_CENTS} to "
                        "100, read as that many cents / 100 dollars)")
        parser.error(message)


def _log_live_settings(settings: LiveSettings, reference: LiveSettings, *,
                       real_money: bool) -> None:
    """
    Log the run's defaults' origin, its toggles, any departure, and every rule warning.

    One INFO line names where the defaults came from; one marks each field
    that departs from reference: "(default: X)" against the saved live
    defaults, "(config: X)" against a reference built from config.py (tests
    and direct calls only). Only a real-money run WARNs about a departure,
    and, with Rebalance yes, when a lower size cap or a higher k would make
    it sell more of the held pairs, or a shorter wait after a trade sell them
    sooner (config.rebalance_change_warnings: the run's single k while
    neither side has a table of k, and otherwise the k a held pair
    is trimmed at, by category and band of mid spread and by days between
    deadlines, naming turning a table off for the pairs it gave no k;
    turning model mode on or off, or a change
    of model, has a sentence of its own).
    Resolves neither object itself (TestLiveSettingsReachEverySite).

    Args:
        settings (LiveSettings): The run's toggles.
        reference (LiveSettings): The defaults the run's toggles were built
            from (the run's own when a run mode was handed none, which marks
            nothing).
        real_money (bool): True for a prod run that submits orders.
    """
    # Where the defaults came from: the saved file, when and from what
    logging.info("Live defaults: %s", reference.origin)
    # Every field, with a mark on each one a flag moved: "(default: X)" (the
    # saved defaults), or "(config: X)" for a reference built from config.py
    logging.info("Live settings: %s", describe_live_settings(settings, reference))
    if real_money and settings != reference:
        if reference.origin == LIVE_DEFAULTS_FROM_CONFIG:
            logging.warning(
                "This PRODUCTION run overrides config.py's live settings (see the "
                "\"(config: …)\" marks on the line above): its trades follow the "
                "flags, not the committed configuration")
        else:
            logging.warning(
                "This PRODUCTION run overrides the saved live defaults (see the "
                "\"(default: …)\" marks on the line above): its trades follow the "
                "flags, not the saved defaults")
    if real_money:
        # With Rebalance yes, a lower cap or a higher k (the run's single k,
        # or the k a held pair is trimmed at in any cell of a per-category k
        # or K by days) can sell more of the held pairs, and a shorter wait after a
        # trade can sell them sooner: warn before any trim is made
        for text in rebalance_change_warnings(reference, settings):
            logging.warning("Live settings: %s", text)
    # A setting that empties part of the strategy or lifts one pair's stake
    for text in live_rule_warnings(settings):
        logging.warning("Live settings: %s", text)


def _run_dev(client, args, settings: LiveSettings | None = None,
             reference: LiveSettings | None = None, *, model=None) -> int:
    """
    Run a dev-mode scan of the sandbox exchange and write a simulation.

    Uses real sandbox market data but never sends orders. It holds no
    positions, so the virtual --sandbox-balance counts as both the portfolio
    value and the cash. Results go to a timestamped Excel file. With
    settings.buy_min_days_to_close set ("Skip if closing within"), the
    time-series finder sees no market that stops trading sooner than that
    many days after the moment the run read the markets
    (scanner.filter_markets_closing_far_enough), as in a production run.
    With config.LEAVE_OUT_UNBUYABLE_MARKETS on, the market fetch itself
    leaves out the markets the run could never buy (no usable YES ask,
    closing too soon, or in an excluded category or tag), so they are not
    kept in memory, unless its model reads them (_needs_every_market); the
    shard coverage check and the blind-run check count every market read.
    With per-category k on, each pair is filed under its Kalshi category
    from the cached /series listing (_with_categories) and sized at the k
    the run's table gives its category in the band of its mid spread, as in
    a production run; with no cached listing the run then buys nothing.
    It logs the process's peak memory (memory_use.log_peak_rss) after the
    market fetch, beside the numbers of markets read and kept, and after pair
    finding.
    In model mode each priced pair is scored with the loaded model
    (model_live.score_pairs, from the sandbox's hourly candles and the
    cached listing, at the scoring hour of the run's start) and sized at
    the model's chance of paying; a pair it does not score is not sized.

    Args:
        client: KalshiClient for the sandbox, from auth.build_client("dev").
        args: Parsed arguments (sandbox_balance, max_horizon_days).
        settings (LiveSettings | None): The run's settings; None means config.py's, for tests.
        reference (LiveSettings | None): The saved defaults they came from; None means settings.
        model (model_live.LoadedModel | None): Keyword-only. The model
            main() loaded for model mode; None out of model mode.

    Returns:
        int: EXIT_NO_TRADEABLE_SHARDS when nothing could be scanned (every
            shard had stopped trading, or no markets came back), else EXIT_OK.

    Raises:
        ValueError: When settings is None and a config.py toggle is invalid,
            or the model and the settings disagree (_check_run_model).
    """
    # Resolved ONCE and handed to every site below that reads a toggle
    settings = live_settings() if settings is None else settings
    reference = settings if reference is None else reference
    # Before any request: the model, if any, is the one the settings name
    _check_run_model(settings, model)
    # The run's start, whose scoring hour every model score reads
    started = datetime.now(UTC)
    sandbox_balance_cents = int(args.sandbox_balance * 100)
    # Dev holds nothing, so the virtual balance is both the portfolio value and the cash
    portfolio_value_cents = cash_cents = sandbox_balance_cents
    logging.info(
        "DEV mode: using real sandbox market data | virtual balance $%.2f",
        args.sandbox_balance,
    )
    # Log the run's toggles; dev never submits, so no departure WARNING
    _log_live_settings(settings, reference, real_money=False)

    # Read the exchange's per-shard status breakdown so ingest can drop shards
    # that aren't trading. Returns None on the sandbox / pre-sharding shape,
    # which degrades to single-shard semantics (keep everything).
    shard_statuses = fetch_shard_statuses(client)
    inactive_shards = inactive_shard_indexes(shard_statuses)

    # Kalshi's /series listing, the cached copy only (the sandbox key never signs
    # a production request): what the category/tag filter files each market
    # and pair by, and per-category k each pair, read before the fetch so the
    # fetch can leave out markets in an excluded category or tag
    series_categories = load_series_categories(None)
    # The markets refused because the listing lacks their series, for one WARNING
    unlisted: dict = {}
    # The run's test of an excluded market; None with no category or tag excluded
    excluded = _market_exclusion(settings, series_categories, unlisted_out=unlisted)
    # What the fetch read, before anything was left out
    ingest: dict = {}
    # Fetch all open sandbox markets — the sandbox public endpoint does not require
    # valid authentication for read operations, so this works with the prod key too.
    # Markets from every shard are ingested and tagged; trading-inactive shards
    # are dropped.
    # Dev holds nothing, so no market is kept for selling or rebalancing; the
    # markets it could never buy (no usable YES ask, closing within the run's
    # "Skip if closing within" days of this moment, or in an excluded
    # category or tag) are left out, unless its model reads them
    markets = fetch_open_events_with_markets(
        client, inactive_shards=inactive_shards,
        drop_never_paired=LEAVE_OUT_UNBUYABLE_MARKETS and not _needs_every_market(model),
        always_keep=frozenset(),
        min_days_to_close=settings.buy_min_days_to_close, now=datetime.now(UTC),
        excluded=excluded, ingest_out=ingest)
    logging.info("Sandbox markets fetched: %d read, %d kept", ingest["read"], len(markets))
    # Log memory beside the numbers of markets read and kept, so growth shows
    # long before a small machine runs out
    log_peak_rss("after the market fetch",
                 f"{ingest.get('read', '?')} markets read, {len(markets)} kept")
    # The moment "Skip if closing within" counts from: taken once, as the
    # markets are read, for the market filter below
    looked_at = datetime.now(UTC)

    # Dev mode has one virtual balance, not a real per-shard breakdown, so
    # there is no balance-shard set to compare against — pass empty and let
    # the market-coverage half of the check still catch a missing shard
    _log_shard_coverage(shard_statuses, ingest["read_shards"], set())

    # A run that ingested nothing simulated nothing. Dev's exit code is not
    # consumed by the scheduler, but the two modes must not disagree about what
    # a blind run is, so both ask the same helper (TS-01, VI-02).
    blind_reason = _blind_run_reason(ingest["read"], shard_statuses, inactive_shards)
    if blind_reason:
        logging.warning("%s", blind_reason)
        return EXIT_NO_TRADEABLE_SHARDS

    # Each series' fee multiplier, from the same cached copy (each leg's fee reads it when confirmed)
    fee_multipliers = load_series_fee_multipliers()
    # Every market's listed fee multiplier, set before the finder prices any pair
    _attach_fee_multipliers(markets, fee_multipliers=fee_multipliers)

    # Everything the fetch kept, before the filters below: a model may look
    # among them for contracts at later deadlines, and for one that does the
    # fetch left none out (_needs_every_market)
    every_market = markets
    # Buy no market in an excluded category or tag, as either leg
    markets = _filter_markets_by_category(markets, excluded, unlisted=unlisted)
    # Optional opt-in cap so the finder only sees markets closing within the
    # requested window — a no-op (returns markets unchanged) when unset
    markets = filter_markets_within_horizon(markets, args.max_horizon_days)
    # Cross-module: pair nothing a market of which stops trading within the
    # run's "Skip if closing within" days (a no-op with the setting off), as a
    # production run does
    markets = filter_markets_closing_far_enough(markets, settings, now=looked_at)

    # Skip held-positions filter — sandbox requires a separate account and credentials.
    # Pass an empty set so _filter_active_markets does not exclude any tickers.
    # The run's settings decide the time-series entry rule (tier floors, band)
    candidate_pairs   = find_time_series_pairs(
        client, held_tickers=set(), markets=markets, settings=settings,
    )
    # Log memory again once pair finding is done, before any order is sent
    log_peak_rss("after pair finding", f"{len(candidate_pairs)} pairs found")
    # Category/tag filter, on the listing read above; no listing client, so the
    # sandbox key never signs a prod request
    candidate_pairs   = _filter_by_category(candidate_pairs, settings, None,
                                            series_categories=series_categories)
    # With per-category k on, file each pair by category, on the same listing:
    # the row of the run's k table its k is read from (off: the pairs pass unfiled)
    candidate_pairs   = _with_categories(candidate_pairs, settings, series_categories)
    # Price each pair from its order book, up to what one trade's budget could buy
    candidate_pairs   = enrich_with_orderbook_prices(
        client, candidate_pairs, portfolio_value_cents, settings=settings,
        cash_cents=cash_cents,
    )

    if not candidate_pairs:
        # BS-26: write_dev_simulation() already logs "Dev simulation written: %s" —
        # this line carries the qualifier (why the file is empty) instead of
        # repeating the artifact path a second time. The thresholds come from
        # _no_pairs_msg, handed the run's settings, so they match the rule the
        # run applied; with per-category k on and no listing, it names the
        # missing listing instead of the rule.
        logging.info(
            "%s Simulation file will contain headers only.",
            _no_pairs_msg(sandbox=True, settings=settings,
                          category_listing_read=bool(series_categories)),
        )
        # Write an empty simulation file so the run is still recorded
        write_dev_simulation([], [], sandbox_balance_cents)
        return EXIT_OK

    score_report = None
    if model is not None:
        # Cross-module: in model mode, each priced pair's chance from the
        # model (read-only candle requests, each market once); a pair it
        # does not score gets no chance, so the sizer leaves it out
        model_reads = model_live.CandleReads(client, model_live.scoring_hour(started))
        model_reads.list_markets(every_market)
        candidate_pairs, score_report = model_live.score_pairs(
            client, candidate_pairs, model, now=started, series_categories=series_categories,
            reads=model_reads)
    # Apply Kelly sizing to each candidate pair using the virtual balance
    trade_specs   = _compute_trade_specs(candidate_pairs, portfolio_value_cents, settings,
                                         cash_cents=cash_cents)
    # Pick trades best-first, by the run's pair choice, within the cash,
    # shrinking one that no longer fits
    portfolio     = select_portfolio(list(trade_specs.values()), cash_cents,
                                     pair_choice=settings.pair_choice)
    if score_report is not None:
        # Each scored pair, whether it was picked, and the summary
        _log_model_scores(score_report, portfolio, settings)
    # The selected trade for each candidate pair, for the pairs table
    display_specs = _display_specs(trade_specs, portfolio)

    logging.info("Kalshi Sandbox Scan — Virtual Balance: $%.2f | Mode: DEV", args.sandbox_balance)
    print_pairs_table(candidate_pairs, display_specs)

    if not portfolio:
        # BS-26: qualifier only — write_dev_simulation() logs the "written" line itself.
        logging.info(
            "No executable trades found — simulation file will "
            "contain candidates only."
        )
        # Write a simulation file showing candidates even though no trades were sized
        write_dev_simulation([], candidate_pairs, sandbox_balance_cents)
        return EXIT_OK

    _print_portfolio(portfolio, "Simulated")

    # Simulate order execution (dry_run=True is always enforced in dev mode)
    # Returns TradeResult objects with status="simulated" — no API orders are placed
    results = execute_trades(client, portfolio, dry_run=True)

    # Write the simulation Excel file: Sheet 1 = simulated trades, Sheet 2 = all
    # candidates. write_dev_simulation() logs "Dev simulation written: %s" itself
    # (BS-26) — don't duplicate that line here.
    write_dev_simulation(results, candidate_pairs, sandbox_balance_cents)
    return EXIT_OK


def _run_prod(client, args, settings: LiveSettings | None = None,
              reference: LiveSettings | None = None, *,
              report: RunReport | None = None, model=None) -> int:
    """
    Run one production scan and trade on the real Kalshi account.

    Reads the balance, skips markets already held, finds time-series pairs,
    sizes each trade with the Kelly rule (a formula for how much to bet),
    sends the orders (the NO leg first, then the YES leg) and adds the
    results to trade_log.xlsx. With --dry-run everything runs except sending
    orders. It logs the process's peak memory (memory_use.log_peak_rss) after
    the market fetch, beside the numbers of markets read and kept, and after
    pair finding, both before any order is sent.

    With settings.sell_at set it sells before it buys: seller.plan_sales picks
    the positions, trader.sell_positions sends the orders, the trade log records
    them, and the buys are sized on what is left (a dry run adds the estimated
    proceeds to the cash). The markets sold, and those of a sale left for a
    person, are not bought; no position picked for sale is added to; nothing
    is sold when a held market was not identified or the listing was cut short.

    With settings.rebalance on and anything held, the same step also
    trims: seller.plan_trims plans part sales of the exact held time-series
    pairs, and of the lone legs (the later market of a time-series pair,
    still held after the earlier one paid out $0), grown past their Kelly
    share (never a position the take-profit rule sells, and never a held
    same-title pair), sized on
    the cash and positions value read at the start, and trader.sell_positions
    sends them after the take-profit sales. Nothing is trimmed, with one
    WARNING, when a held market was not identified, the listing was cut
    short, a shard's cash could not be read, Kalshi's value of the open
    positions is unread, refused or $0, or (checked last) an order rests on
    the account or the resting orders cannot be read. A pair picked for a
    trim is not added to this run and its markets are not bought; one trimmed
    in part stays held, so its ladder stays blocked, while one trimmed whole
    frees its ladder.

    Each trade bets a share of the portfolio value (the cash plus Kalshi's
    value of the open positions) but never spends more than the cash left.
    The minimum-balance check reads the portfolio value; low cash alone only
    logs a WARNING. No new time-series trade is made on a ladder (one question
    at several deadlines) the account holds, and none at all if a held market
    cannot be identified or the positions listing cannot be trusted: cut
    short (at the start, or when read again after the sales), or showing
    fewer contracts than Kalshi's value of the open positions needs (at
    either value check), since it may then leave out a held market.

    Kalshi's value of the open positions counts only if the contracts held
    can back it (_checked_positions_value, once the positions are read); a
    value refused at the start of the run leaves the cash alone as the
    portfolio value, and the minimum-balance check is applied to it again.
    After a live run's sales that sold, or may have sold, contracts, the
    value read again is used only when it has fallen below the one kept at
    the start (_value_after_sales); with none kept, the buys are sized on
    the cash alone.

    With settings.rebalance on, it may also add to an exact held pair
    (scanner.held_pairs: the same two markets, the same side on each) or to a
    lone held leg whose partner has paid out (a new pair buying that market
    on its held side, beside a market not held), sized
    on the whole position (config.held_pair_fraction); only when the
    positions listing was read to its end, every held market was identified
    and Kalshi's value of the open positions was read and kept, and never to
    a pair whose stake (its worth at today's prices plus the fees paid for
    it) already fills its per-trade cap of the portfolio value. Like a trim,
    an add-on waits (seller.plan_add_ons): enough calendar days since the
    last fill on the pair's markets and, with min_price_move, a price move
    of that much, up or down, since that fill; a pair held back, or one
    whose fills or prices cannot be read, is not added to and its markets
    stay blocked.

    With settings.buy_min_days_to_close set ("Skip if closing within"), the
    run buys nothing that stops trading sooner than that many days after
    the moment it read the markets (looked_at, taken once): right after
    held_pairs, a held pair or lone leg with a held market closing too soon
    (or whose close cannot be read) is taken out of the add-ons, before
    anything is read for it, so its markets stay blocked; and after the
    horizon cap, scanner.filter_markets_closing_far_enough takes every
    market closing too soon out of the list the time-series finder reads,
    which also judges a lone leg's new partner. Both ask
    config.closes_far_enough. Sales, trims, the held-ladder lookup and the
    add-on planner read every held market, so the rule never holds back a
    sale or a trim.

    With config.LEAVE_OUT_UNBUYABLE_MARKETS on, the market fetch leaves out
    the markets the run could never buy (scanner.never_paired): no usable
    YES ask, or, with "Skip if closing within" set, a close too soon,
    counted from a moment taken before the fetch (so no later than
    looked_at). It keeps every held market and, when a trim or add-on would
    wait on the account's fills, every market the account has traded: those
    fills are read once, before the fetch (_markets_always_kept, which also
    reads Kalshi's archive of older fills when the price move needs it), and that
    one read is handed to plan_trims and plan_add_ons. It keeps every market
    when the positions list was cut short or the fills could not be read,
    or when the run's model compares pairs with contracts at later deadlines
    (_needs_every_market). The shard coverage check and the blind-run check
    count every market read, before any was left out.

    Every run reads Kalshi's /series listing once, just before the market
    fetch (fetched again each run, so it lists the series Kalshi added
    since the last run; the cached copy only when that fetch fails, and
    then the filter leaves out any pair whose series the copy lacks): the
    category/tag filter
    and, handed a report (--result-file), each trade's category and tag in
    the report read it. With a category or tag excluded, no market whose
    own series is excluded (or not in the listing) is bought, as either
    leg: the fetch leaves such markets out as it reads them, and
    _filter_markets_by_category takes out the held and traded ones it kept,
    below every sale and trim. With per-category k on, the same listing files
    each pair the run may buy or add to, and each held pair a Kelly trim looks
    at, under the category its k is read from (_with_categories,
    seller.plan_trims). Each market's fee multiplier, from the same cache
    file, is set right after (_attach_fee_multipliers), before the sale
    block, whose fees read it as every leg's does. With no listing a trade's
    category is left unknown, and with per-category k on nothing is bought,
    added to or trimmed (nor sold by the take-profit rule, whose sell level
    per-category k holds off, listing or not).

    In model mode, real money or dry run alike, every pair is priced at
    the loaded model's chance of paying instead of a k. Its Kelly trims get a scorer
    for each held pair (model_live.HeldScorer), asked only for a pair past
    its own wait; each priced pair to buy or add to is scored after
    enrichment and before sizing (model_live.score_pairs), and a pair it
    does not score is not bought or added to. Both read each market's
    hourly candles at most once (one model_live.CandleReads), at the
    scoring hour of the run's start, so every score in a run reads the
    same hour.

    Args:
        client: KalshiClient for production, from auth.build_client("prod").
        args: Parsed arguments (dry_run, max_horizon_days).
        settings (LiveSettings | None): The run's settings; None means config.py's, for tests.
        reference (LiveSettings | None): The saved defaults they came from; None means settings.
        report (RunReport | None): Keyword-only. The --result-file summary to fill in.
        model (model_live.LoadedModel | None): Keyword-only. The model
            main() loaded for model mode; None out of model mode.

    Returns:
        int: EXIT_SKIPPED_LOW_BALANCE if the portfolio value (the cash alone
            when Kalshi's value of the open positions is refused) is below
            MIN_BALANCE_CENTS; EXIT_NO_TRADEABLE_SHARDS if nothing could be
            scanned; EXIT_TRADES_NEED_ATTENTION if a trade, a sale or a
            collateral transfer between shards needs a person to check it
            (a transfer accepted with no ID, or not seen to arrive);
            otherwise EXIT_TIME_SERIES_SKIPPED if a held market
            could not be identified, a market was held after the sales that
            was not held when the run started, the positions listing was cut
            short, or Kalshi's value of the open positions was more than the
            listed contracts can be worth; else EXIT_OK.

    Raises:
        ValueError: When settings is None and a config.py toggle is invalid,
            or the model and the settings disagree (_check_run_model).
    """
    # What the run did, for main.py --result-file; without it nothing reads this one
    report = RunReport(dry_run=args.dry_run, started_at=datetime.now(UTC)) if report is None else report
    # Resolved ONCE, before any request, and handed to every site below that reads a toggle
    settings = live_settings() if settings is None else settings
    reference = settings if reference is None else reference
    # Before any request: a loaded model, if there is one, is the one the
    # settings name
    _check_run_model(settings, model)
    # The run's start, whose scoring hour every model score reads
    started = datetime.now(UTC)
    # In model mode, the run's one set of candle reads, at that scoring hour,
    # shared by the trims and the buys so each market is read once and every
    # score reads the same hour (no request until a score asks)
    model_reads = (None if model is None
                   else model_live.CandleReads(client, model_live.scoring_hour(started)))
    logging.warning("Running in PRODUCTION mode — real money will be used!")
    # Log the run's toggles; a departure is a WARNING when orders go out
    _log_live_settings(settings, reference, real_money=not args.dry_run)

    # Read the balance (this also checks the credentials): cash per shard and the positions' value
    account = read_account_balance(client)
    # Cash per shard, for the shard coverage check and the cash transfers below
    shard_balances = account.shard_cash_cents
    # Cash to spend: all shards together, as cash is moved between shards before trading
    cash_cents = sum(shard_balances.values())
    # Shard entries left out of cash_cents; any one stops the Kelly trim, which is
    # sized on this read and would sell too much on short cash
    cash_left_out = account.cash_left_out
    # The portfolio value each trade bets a share of (just the cash if positions are unread)
    positions_value_cents = account.positions_value_cents
    portfolio_value_cents = _bankroll_cents(cash_cents, positions_value_cents)
    # Log all three numbers, marking an unread positions value as not read
    logging.info(
        "Sizing on portfolio value $%.2f = cash $%.2f + open positions %s",
        portfolio_value_cents / 100, cash_cents / 100,
        ("not read (counted as $0.00)" if positions_value_cents is None
         else f"${positions_value_cents / 100:.2f}"),
    )
    report.balance_before = cash_cents / 100
    report.portfolio_value_before = portfolio_value_cents / 100
    if portfolio_value_cents < MIN_BALANCE_CENTS:
        # Don't waste API calls scanning when there's insufficient capital to trade
        message = (f"Portfolio value ${portfolio_value_cents / 100:.2f} (cash "
                   f"${cash_cents / 100:.2f}) is below minimum "
                   f"${MIN_BALANCE_CENTS / 100:.2f} — skipping run.")
        logging.warning("%s", message)
        report.message = message
        return EXIT_SKIPPED_LOW_BALANCE

    # Current open positions, each with its side and cost. A held market is
    # never traded again, except an exact held pair or a lone held leg (its
    # partner paid out) this run's settings add to; held_listing["complete"]
    # says whether the listing was read to its end
    held_listing: dict = {}
    held_positions    = get_held_positions(client, complete_out=held_listing)
    held_tickers      = set(held_positions)
    # Gets "unbacked" from either value check (here and after the sales) that
    # refuses the value as more than the listed contracts can be worth: the
    # listing may then leave out a held market, so no time-series pair is bought
    positions_refusal: list = []
    # Kalshi's value of the open positions counts only if the contracts held
    # can back it; None when it was not read, or is refused (with a WARNING)
    checked_value_cents = _checked_positions_value(
        cash_cents, positions_value_cents, held_positions,
        held_listing.get("complete") is True, why_out=positions_refusal,
    )
    if positions_value_cents is not None and checked_value_cents is None:
        # Refused: size on the cash alone, and apply the minimum to it again
        portfolio_value_cents = cash_cents
        report.portfolio_value_before = cash_cents / 100
        if portfolio_value_cents < MIN_BALANCE_CENTS:
            message = (f"Portfolio value ${portfolio_value_cents / 100:.2f} (cash "
                       f"${cash_cents / 100:.2f}) is below minimum "
                       f"${MIN_BALANCE_CENTS / 100:.2f} — skipping run.")
            logging.warning("%s", message)
            report.message = message
            return EXIT_SKIPPED_LOW_BALANCE
    if cash_cents < MIN_BALANCE_CENTS:
        # Low cash alone does not stop the run; no trade spends more than the cash left
        logging.warning(
            "Cash $%.2f is below the $%.2f minimum but the portfolio value is not: "
            "the run goes on, and no trade spends more than the cash left",
            cash_cents / 100, MIN_BALANCE_CENTS / 100,
        )

    # Read the exchange's per-shard status breakdown so ingest can drop shards
    # that aren't trading. Returns None on the pre-sharding shape, which
    # degrades to single-shard semantics (keep everything). The full dict is
    # kept — ensure_shard_collateral below also reads each shard's
    # intra_exchange_transfers_active off it.
    shard_statuses    = fetch_shard_statuses(client)
    inactive_shards   = inactive_shard_indexes(shard_statuses)

    # Kalshi's /series listing, fetched again every production run, so a
    # series Kalshi added since the last run is filed by its real category
    # and tag (the saved copy is used only when the fetch fails): what the
    # category/tag filter files a market and a pair by, and the run result
    # and per-category k (for a purchase, an add-on or a Kelly trim) a pair.
    # Read before the market fetch, so the fetch can leave out markets in an
    # excluded category or tag, and before the fee multipliers, because its
    # fetch writes the cache file they are read from
    series_categories = load_series_categories(client)
    # The markets refused because the listing lacks their series, for one WARNING
    unlisted: dict = {}
    # The run's test of an excluded market; None with no category or tag excluded
    excluded          = _market_exclusion(settings, series_categories, unlisted_out=unlisted)
    # The markets the fetch keeps whatever their price or close: every held
    # market and, when a trim or add-on would wait on fills, every market the
    # account has traded (the fills read here serve both planners); None keeps all
    always_kept, fills = _markets_always_kept(client, settings, held_positions,
                                              held_listing.get("complete") is True)
    # What the fetch read, before anything was left out
    ingest: dict = {}
    # Fetch all open markets (every shard, tagged — trading-inactive shards
    # are dropped), leaving out those the run could never buy: no usable YES
    # ask, closing within the run's "Skip if closing within" days of this
    # moment, which comes before looked_at, so the closing filter below would
    # leave out each of them too, or in an excluded category or tag. A model
    # that compares pairs with later deadlines reads some of them, so it keeps all
    markets           = fetch_open_events_with_markets(
        client, inactive_shards=inactive_shards,
        drop_never_paired=(LEAVE_OUT_UNBUYABLE_MARKETS and always_kept is not None
                           and not _needs_every_market(model)),
        always_keep=always_kept if always_kept is not None else frozenset(held_tickers),
        min_days_to_close=settings.buy_min_days_to_close, now=datetime.now(UTC),
        excluded=excluded, ingest_out=ingest)
    # Log memory beside the numbers of markets read and kept, so growth shows
    # long before a small machine runs out; logged before the blind-run check,
    # so a blind run has it too
    log_peak_rss("after the market fetch",
                 f"{ingest.get('read', '?')} markets read, {len(markets)} kept")
    # The moment "Skip if closing within" counts from: taken once, as the
    # markets are read, for both the add-on step and the market filter below
    looked_at         = datetime.now(UTC)

    # Verify the exchange's advertised shards were actually covered by this
    # fetch, counting every market it READ: before the fetch left out the
    # markets the run could never buy and before any held-ticker/horizon
    # filtering — a blind spot must be measured against what ingest actually
    # saw, not a subsequently-filtered view of it. Only shards holding money count as
    # funded, per check_shard_coverage's contract.
    _log_shard_coverage(
        shard_statuses,
        ingest["read_shards"],
        {s for s, c in shard_balances.items() if c > 0},
    )

    # An ingest that produced nothing scanned nothing — an exchange-wide halt
    # dropping every market, or an empty ingest whose cause the status
    # breakdown could not name. Either way that is not "no edge this run":
    # return the dedicated code so scheduler.run_job never records the
    # scheduled slot as satisfied (TS-01, VI-02). Evaluated here, before the
    # held-ticker and horizon filters below, so a filter that legitimately
    # empties the list is never mistaken for a blind run.
    blind_reason = _blind_run_reason(ingest["read"], shard_statuses, inactive_shards)
    if blind_reason:
        logging.warning("%s", blind_reason)
        report.message = blind_reason
        return EXIT_NO_TRADEABLE_SHARDS

    # Each series' fee multiplier (each leg's fee, and a paid-out partner's in
    # the sale block, read it when confirmed), read from the cache file the
    # listing above refreshed, with no request of its own: a file without fees
    # gives {} (every market the full fee)
    fee_multipliers = load_series_fee_multipliers()
    # Every market's listed fee multiplier, set before the sale block: every
    # sale's fee reads it, as every leg's does
    _attach_fee_multipliers(markets, fee_multipliers=fee_multipliers)

    # Our positions' ladders, read before held markets are dropped; None
    # means one could not be identified, so no time-series trade this run.
    # Each identified market's own labels land in held_labels, for held_pairs
    held_labels: dict = {}
    held_ladders      = resolve_held_ladders(client, markets, held_tickers,
                                             labels_out=held_labels)
    # Every market by ticker, before held ones are dropped: held_pairs reads
    # each held market's ask from it, to value a held pair at today's prices
    markets_by_ticker = {m.ticker: m for m in markets}
    if model_reads is not None:
        # The same markets, among which a model may look for later deadlines.
        # For a model that does, the fetch left none out (_needs_every_market)
        model_reads.list_markets(markets)
    # The trade-log banners' note: the toggles a flag moved and the saved defaults the
    # run started from, so the workbook tells rows sent under a flag from rows sent
    # under the defaults, and one set of saved defaults from the next
    run_note = (f"settings: {describe_live_settings(settings, reference)}"
                + ("" if reference.origin == LIVE_DEFAULTS_FROM_CONFIG
                   else f" | defaults: {reference.origin}"))

    # Sales, Kelly trims included, come before every purchase: the cash they free
    # funds this run's buys. Holding nothing, a run trims nothing and logs no trim line
    sales: list = []
    sold_tickers: set = set()
    # A dry run's estimated sale proceeds, in the cash it sizes on (0 in a live run)
    simulated_cents = 0
    trimming = settings.rebalance and bool(held_positions)
    if settings.sell_at is not None or trimming:
        if held_ladders is None or held_listing.get("complete") is not True:
            # Fails closed: a held market not identified or not listed could be on the
            # same ladder as any position
            why = ("a market the account holds could not be looked up" if held_ladders is None
                   else "the list of the account's positions was cut short")
            if settings.sell_at is not None:
                logging.warning("Not selling this run: %s", why)
            if trimming:
                logging.warning("Not trimming this run: %s", why)
        else:
            cash_before_sales = cash_cents
            # The run's moment, the last check of every sale and trim planned below
            moment = datetime.now(UTC)
            # Cross-module: the positions the take-profit rule sells (read-only requests)
            plans = plan_sales(client, held_positions, held_labels, markets_by_ticker,
                               settings=settings, now=moment,
                               fee_multipliers=fee_multipliers)
            if trimming:
                # Each gate below fails closed: a trim grows as the value it is sized
                # on shrinks, so a value missing cash or positions would sell too much
                if cash_left_out:
                    # Only the first entry is named, so one odd reply cannot flood the line
                    logging.warning(
                        "Not trimming this run: the balance reply had %s whose cash could not "
                        "be counted (%s), so the cash may be short, and a trim sized on too "
                        "little cash would sell too much",
                        "a shard entry" if len(cash_left_out) == 1
                        else f"{len(cash_left_out)} shard entries",
                        cash_left_out[0] if len(cash_left_out) == 1
                        else f"{cash_left_out[0]}, and {len(cash_left_out) - 1} more")
                elif not checked_value_cents:
                    # Kalshi's value of the open positions not read, refused or $0
                    logging.warning(
                        "Not trimming this run: Kalshi's value of the open positions %s, "
                        "and a trim sized on a value that leaves them out would sell too "
                        "much",
                        "could not be read" if positions_value_cents is None
                        else "was refused" if checked_value_cents is None
                        else "is $0.00")
                # Cross-module: the orders resting on the account (read-only requests),
                # read last, once every other gate has passed. Kalshi counts a resting
                # order's cash in neither its balance nor its value of the open positions
                elif (resting := get_resting_orders(client)) is None or resting > 0:
                    logging.warning(
                        "Not trimming this run: %s, and the cash Kalshi holds for a resting "
                        "order is in neither its balance nor its value of the open "
                        "positions, so a trim sized on those would sell too much",
                        "the account's resting orders could not be read" if resting is None
                        else f"{resting} order(s) rest on the account")
                else:
                    # Cross-module: part sales of the exact held time-series pairs and
                    # lone legs grown past their Kelly share (read-only requests), sized
                    # on the start-of-run cash and value, skipping the take-profit
                    # plans' positions, whose sales go first; with per-category k on,
                    # each held pair is filed by the listing read above to find its k.
                    # In model mode, each held pair past its wait is trimmed at
                    # the model's chance for it instead of a k: the scorer reads
                    # the pair's candles through the run's shared reads, and a
                    # pair it cannot score is not trimmed (None out of model mode)
                    model_score = (None if model is None else model_live.HeldScorer(
                        client, model, hour=model_reads.hour_ts,
                        series_categories=series_categories,
                        markets_by_ticker=markets_by_ticker, reads=model_reads))
                    plans = plans + plan_trims(
                        client, held_positions, held_labels, markets_by_ticker,
                        settings=settings, now=moment, cash_cents=cash_cents,
                        positions_value_cents=checked_value_cents,
                        skip=_plan_tickers(plans), series_categories=series_categories,
                        model_score=model_score, fills=fills)
            if plans and not args.dry_run:
                # Recorded before the first sale order, as before the first buy
                report.submission_started = True
            # Cross-module: one position at a time, each order sent once; a dry run sends none
            sales = sell_positions(client, plans, dry_run=args.dry_run)
            # The sales for the run result; never raises
            report.sales = report_sales(sales)
            sold_tickers = _sold_tickers(sales, dry_run=args.dry_run)
            # A live run reads its account back when anything sold or was left for a
            # person, or when an account reading decided a sale's count (even none)
            read_back = not args.dry_run and (
                bool(sold_tickers)
                or any(getattr(sale, "decided_by_account", False) is True for sale in sales))
            if args.dry_run:
                cash_cents, shard_balances = _with_simulated_proceeds(
                    sales, cash_cents, shard_balances)
                simulated_cents = cash_cents - cash_before_sales
                # A portfolio value read as the cash alone grows with the proceeds
                portfolio_value_cents = max(portfolio_value_cents, cash_cents)
                if sold_tickers:
                    logging.info("Dry run: sizing as if the sales filled — cash $%.2f "
                                 "(+$%.2f)", cash_cents / 100, simulated_cents / 100)
            elif read_back:
                positions_before_sales = held_positions
                # Positions first, then the balance, so it no longer counts what was sold
                try:
                    held_positions, not_shown, more_sold = _positions_after_sales(
                        client, sales, positions_before_sales, held_listing)
                    account = read_account_balance(client)
                except Exception:
                    # The sales go on record before the error stops the run
                    _record_sales(sales, cash_before_sales, cash_before_sales, run_note)
                    raise
                if more_sold:
                    # A sale counted short from a trailing ledger: a person must check it
                    sales = _flag_sales_sold_more(sales, more_sold, positions_before_sales,
                                                  held_positions)
                    report.sales = report_sales(sales)
                    sold_tickers = _sold_tickers(sales, dry_run=False)
                shard_balances = account.shard_cash_cents
                cash_cents = sum(shard_balances.values())
                positions_value_cents = account.positions_value_cents
            if sales:
                report.cash_after_sales = cash_cents / 100
                # On record before any buy (a dry run's banner shows the cash before)
                _record_sales(sales, cash_before_sales,
                              cash_before_sales if args.dry_run else cash_cents, run_note)
            if read_back or (args.dry_run and sold_tickers):
                if not args.dry_run:
                    # The portfolio value the buys are sized on. Contracts were, or may
                    # have been, sold (a sale whose count an account read decided counts
                    # even at 0 sold, since the account can lag), so Kalshi's value of the
                    # open positions is refused when not below the one kept at the start,
                    # or when none was kept
                    checked_value_cents, portfolio_value_cents = _value_after_sales(
                        cash_cents, positions_value_cents, held_positions,
                        held_listing.get("complete") is True, not_shown,
                        value_before_sales=checked_value_cents,
                        # A value that has not caught up with the sales still counts
                        # what they sold, so the $1-a-contract bound counts it too
                        contracts_sold=sum(count for sale in sales
                                           for count in sale.sold.values()),
                        why_out=positions_refusal)
                    # A listing cut short may leave out a market still held, so then every
                    # market held before counts as still held (fails closed)
                    held_tickers = set(held_positions) | (
                        set() if held_listing.get("complete") is True else held_tickers)
                # Dry run: drop only what its sales would empty (a pair trimmed in part
                # stays held); live run: what the new listing shows
                still_held = ((held_tickers - _emptied_tickers(sales)) if args.dry_run
                              else held_tickers)
                unknown = sorted((t for t in still_held if t not in held_labels), key=str)
                if unknown:
                    # Only a position opened elsewhere since the run started is unknown
                    logging.error(
                        "Held market %r was not held when this run started, so its ladder "
                        "is unknown and no time-series trade will be made this run",
                        unknown[0])
                    held_ladders = None
                else:
                    # A sold position's ladders are free; sold_tickers still blocks its markets
                    held_ladders = frozenset().union(*(held_labels[t] for t in still_held))
    # A positions listing cut short (the last one read, after any sales), or a
    # value more than the listed contracts can be worth (at either value
    # check, even when the other passes), may leave out a market the account
    # holds, whose ladder the run then cannot know: buy no time-series pair
    # this run (exit 40), as when a held market cannot be identified. Set
    # after the sales, whose read-back rebuilds held_ladders and would
    # otherwise undo it. The sales and trims above are not changed by it: a
    # listing cut short at the start stops them all, and a value refused at
    # the start stops the Kelly trims while the take-profit sales go ahead
    untrusted = ("the list of the account's positions was cut short"
                 if held_listing.get("complete") is not True
                 else "Kalshi's value of the open positions was more than the contracts in "
                      "the list of the account's positions could be worth"
                 if "unbacked" in positions_refusal
                 else None)
    if untrusted is not None:
        logging.error("No time-series pair this run: %s, so the account may hold a market "
                      "the list leaves out, and the run cannot tell which questions it "
                      "already has a trade on", untrusted)
        held_ladders = None
    # The exit code of every clean return below; a collateral transfer that
    # needs a person (further down) raises it to EXIT_TRADES_NEED_ATTENTION
    clean_exit        = (EXIT_TRADES_NEED_ATTENTION
                         if any(s.status in _SALE_ATTENTION_STATUSES for s in sales)
                         else EXIT_OK if held_ladders is not None
                         else EXIT_TIME_SERIES_SKIPPED)
    # Added to the run's closing line when a sale needs a person
    sale_note         = _sale_attention_note(sales)
    # What this run may add to (exact held pairs, and lone legs whose partner
    # has paid out): only with rebalancing on, and only when every held
    # market was listed and identified, since an unknown one could share a
    # pair's ladder, and being alone on its ladder is what makes adding safe; and only when Kalshi's value of the open
    # positions was read and kept, since an add-on is sized on the portfolio
    # value, which would otherwise leave out what the account holds
    add_on_pairs: dict = {}
    if settings.rebalance:
        if held_ladders is None or held_listing.get("complete") is not True:
            logging.warning("Not adding to held pairs this run: %s",
                            "the list of the account's positions was cut short, "
                            "so a held market may be missing from it"
                            if held_listing.get("complete") is not True
                            else "Kalshi's value of the open positions was more than the "
                                 "contracts listed could be worth, so a held market may be "
                                 "missing from the list"
                            if "unbacked" in positions_refusal
                            else "a market the account holds could not be looked up")
        elif held_positions and checked_value_cents is None:
            logging.warning("Not adding to held pairs this run: %s",
                            "Kalshi's value of the open positions could not be read, "
                            "so the portfolio value counts only the cash"
                            if positions_value_cents is None
                            else "Kalshi's value of the open positions was refused, "
                                 "so the portfolio value counts only the cash")
        else:
            # Cross-module: the one definition of what a run may add to (an
            # exact held pair, both markets alone on one ladder, one YES and
            # one NO of equal size; or a lone leg alone on its ladder, its
            # partner paid out), valued at today's prices from this run's
            # market list
            add_on_pairs = held_pairs(held_positions, held_labels, markets_by_ticker)
            # "Skip if closing within": an add-on buys more of every held market
            # of its pair (or lone leg), so one whose held market closes too
            # soon, or cannot be found in this run's list, is taken out here,
            # before anything is read for it; its markets then stay blocked
            # like any other held market's. A lone leg's new partner is not
            # held: the market filter below judges it. Cross-module: the
            # rule's one test, at the run's one moment
            closing = {key for key in add_on_pairs
                       if not closes_far_enough(
                           (getattr(markets_by_ticker.get(ticker), "close_time", None)
                            for ticker in key),
                           looked_at, settings.buy_min_days_to_close)}
            if closing:
                lone = sum(1 for key in closing if len(key) == 1)
                logging.info("Not adding to %d held pair(s) and %d lone leg(s) this run: a "
                             "held market of each closes within %d days, or its close cannot "
                             "be read (\"Skip if closing within\")", len(closing) - lone, lone,
                             settings.buy_min_days_to_close)
                add_on_pairs = {key: pair for key, pair in add_on_pairs.items()
                                if key not in closing}
            # A pair whose stake (its worth at today's prices plus the fees
            # paid for it) already fills its per-trade cap of the portfolio
            # value can add nothing whatever Kelly says: it would only take
            # its group's one slot and size to nothing, so its markets stay
            # blocked like any other held market's
            full = {key for key, pair in add_on_pairs.items()
                    if held_pair_fraction(settings.size_cap, pair.stake_dollars,
                                          portfolio_value_cents / 100) <= 0}
            if full:
                logging.info("Held pairs already at their size cap, not added to this "
                             "run: %d", len(full))
                add_on_pairs = {key: pair for key, pair in add_on_pairs.items()
                                if key not in full}
            # No position picked for a sale or a Kelly trim is added to (_planned_tickers)
            if sales:
                planned = _planned_tickers(sales) | sold_tickers
                picked = {key for key in add_on_pairs if key & planned}
                if picked:
                    # Counted apart: the pairs picked for a Kelly trim, and the rest
                    trimmed = _planned_tickers([sale for sale in sales if _is_trim(sale)])
                    for_trim = {key for key in picked if key & trimmed}
                    if picked - for_trim:
                        logging.info("Held pairs picked for sale this run, not added to: %d",
                                     len(picked - for_trim))
                    if for_trim:
                        logging.info("Held pairs picked for a Kelly trim this run, not added "
                                     "to: %d", len(for_trim))
                    add_on_pairs = {key: pair for key, pair in add_on_pairs.items()
                                    if key not in picked}
            # Cross-module: an add-on waits as a trim does (enough days since the last
            # fill on its markets) and, with min_price_move, for its price to move that
            # far, up or down (read-only requests: the fills list and hourly candles).
            # A pair held back stays out of add_on_pairs, so its markets stay blocked
            add_on_pairs = plan_add_ons(client, add_on_pairs, markets_by_ticker,
                                        settings=settings, now=datetime.now(UTC),
                                        fills=fills)
    # The markets of those pairs and lone legs stay in (a pair's market pairs
    # only with its own partner, a lone leg only with a market not held);
    # every other held market is dropped
    # (and every market sold this run, which a live run may no longer hold)
    add_on_tickers    = {ticker for key in add_on_pairs for ticker in key}
    blocked_tickers   = (held_tickers - add_on_tickers) | sold_tickers
    markets           = [m for m in markets if m.ticker not in blocked_tickers]
    # Buy no market in an excluded category or tag, as either leg (the fetch
    # kept the held and traded ones, which an add-on could otherwise buy)
    markets           = _filter_markets_by_category(markets, excluded, unlisted=unlisted)

    # Optional opt-in cap so the finder only sees markets closing within the
    # requested window — a no-op (returns markets unchanged) when unset
    markets           = filter_markets_within_horizon(markets, args.max_horizon_days)
    # Cross-module: buy and add to nothing a market of which stops trading within
    # the run's "Skip if closing within" days. Sales, trims, held ladders and
    # add-on planning above read the full list, so only purchases are held back
    markets           = filter_markets_closing_far_enough(markets, settings,
                                                          now=looked_at)

    # Find time-series pairs (the run's entry rule, and no pair on a ladder we
    # hold but one adding to an exact held pair or a lone held leg); none at
    # all when a held market could not be identified or the positions listing
    # could not be trusted
    if held_ladders is None:
        candidate_pairs = []
    else:
        candidate_pairs = find_time_series_pairs(
            client, blocked_tickers, markets, settings=settings, held_ladders=held_ladders,
            add_on_pairs=add_on_pairs,
        )
    # Log memory again once pair finding is done, before any order is sent
    log_peak_rss("after pair finding",
                 "time-series not searched" if held_ladders is None
                 else f"{len(candidate_pairs)} pairs found")
    # Category/tag filter, on the listing read above, before enrichment so a
    # dropped pair costs no book request
    candidate_pairs   = _filter_by_category(candidate_pairs, settings, client,
                                            series_categories=series_categories)
    # With per-category k on, file each pair by category (add-ons too), on the
    # same listing: the row of the run's k table its k is read from (off: the
    # pairs pass unfiled)
    candidate_pairs   = _with_categories(candidate_pairs, settings, series_categories)
    # Price each pair from its order book, up to what one trade's budget could buy
    candidate_pairs   = enrich_with_orderbook_prices(
        client, candidate_pairs, portfolio_value_cents, settings=settings,
        cash_cents=cash_cents,
    )

    if not candidate_pairs:
        # Names the run's entry rule, or says time-series was not searched, or
        # (per-category k on) that the category listing could not be read
        message = (_no_pairs_msg(settings=settings,
                                 time_series_searched=held_ladders is not None,
                                 category_listing_read=bool(series_categories))
                   + sale_note)
        logging.info("%s", message)
        report.message = message
        return clean_exit

    score_report = None
    if model is not None:
        # Cross-module: in model mode, each priced pair's chance from the
        # model, add-ons included (read-only candle requests, each market at
        # most once, shared with the trims); a pair it does not score gets no
        # chance, so the sizer leaves it out
        candidate_pairs, score_report = model_live.score_pairs(
            client, candidate_pairs, model, now=started,
            series_categories=series_categories, reads=model_reads)
    # Size each pair: a share of the portfolio value, spending at most the cash
    trade_specs   = _compute_trade_specs(candidate_pairs, portfolio_value_cents, settings,
                                         cash_cents=cash_cents)
    # Pick trades best-first, by the run's pair choice, within the cash, one
    # time-series trade per ladder
    portfolio     = select_portfolio(list(trade_specs.values()), cash_cents,
                                     pair_choice=settings.pair_choice,
                                     held_ladders=held_ladders or frozenset())
    if score_report is not None:
        # Each scored pair, whether it was picked, and the summary
        _log_model_scores(score_report, portfolio, settings)
    # The selected trade for each candidate pair, for the pairs table
    display_specs = _display_specs(trade_specs, portfolio)

    logging.info("Kalshi Pair Scan — Portfolio value: $%.2f (cash $%.2f) | Mode: PROD",
                 portfolio_value_cents / 100, cash_cents / 100)
    print_pairs_table(candidate_pairs, display_specs)

    if not portfolio:
        message = "No executable trades found." + sale_note
        logging.info("%s", message)
        report.message = message
        return clean_exit

    _print_portfolio(portfolio, "Selected")

    # Re-fetch each pair's books and drop any that moved, under the run's rule
    portfolio = pre_execution_check(client, portfolio, settings=settings)
    if not portfolio:
        message = ("All selected pairs failed pre-execution price check — no trades "
                   "submitted." + sale_note)
        logging.info("%s", message)
        report.message = message
        return clean_exit

    # Move cash onto the shards the trades use; a trade whose shard cannot be
    # funded is dropped, and a transfer a person must check is named here
    transfers_to_check: list = []
    portfolio = ensure_shard_collateral(
        client, portfolio, shard_balances, shard_statuses, dry_run=args.dry_run,
        unconfirmed_out=transfers_to_check,
    )
    transfer_note = ""
    if transfers_to_check:
        logging.error(
            "Collateral transfers between exchange shards that need a person to check "
            "each shard's cash in the Kalshi UI: %s. The run ends needing a person "
            "(exit %d) unless an error stops it first",
            "; ".join(transfers_to_check), EXIT_TRADES_NEED_ATTENTION)
        # A person must check the account, so the run cannot end as if all were well
        clean_exit = EXIT_TRADES_NEED_ATTENTION
        transfer_note = (f" Collateral transfers that need a person to check: "
                         f"{len(transfers_to_check)} (see the ERROR above).")
    if not portfolio:
        message = (
            "No selected pair could be funded on its exchange shard — no trades submitted."
            + sale_note + transfer_note
        )
        logging.info("%s", message)
        report.message = message
        # Never a bare return: sys.exit(None) exits 0, which would hide
        # EXIT_TRADES_NEED_ATTENTION when a sale or a collateral transfer
        # needs a person
        return clean_exit

    # Recorded before the first order is sent, so a result written after an
    # exception or Ctrl-C during execute_trades (whose trades are not yet
    # recorded) still says orders may have been placed
    if not args.dry_run:
        report.submission_started = True

    # Submit orders sequentially per leg, concurrently across pairs (on the V2
    # path, one pair at a time until a NO fill has confirmed the order-side
    # mapping, for at most config.V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS; a
    # disproof stops every pair that starts after it)
    results = execute_trades(client, portfolio, dry_run=args.dry_run)
    # Each pair's outcome for the run result, filed under its Kalshi category
    # and tag when the listing was read (with no listing a category is left
    # unknown rather than filed as "Other"), before the trade log is written;
    # it never raises, so the trade log and its rescue dump are always reached
    report.trades = report_trades(
        results,
        labels_of=(lambda pair: _pair_labels(pair, series_categories))
        if series_categories else None)

    # The cash Kalshi holds before trading: a dry run's estimated proceeds left out
    cash_read_cents = cash_cents - simulated_cents
    # Read the cash after trading for the trade log; if that fails, use the cash before
    try:
        balance_after = sum(read_account_balance(client).shard_cash_cents.values()) / 100
        # Only a balance actually read goes into the run result
        report.balance_after = balance_after
    except Exception as exc:
        logging.error(
            "Post-trade balance fetch failed: %s — logging with pre-trade balance", exc,
        )
        balance_after = cash_read_cents / 100

    # Append this run's results to the cumulative trade_log.xlsx file. If the
    # write fails (e.g. the file is open in Excel), dump every result to the log
    # so the record of real fills is never lost, then re-raise.
    try:
        # append_to_prod_log() already logs "Trade log updated: %s (%d new row(s))"
        # itself (BS-26) — don't duplicate that line here.
        # The separator row shows the cash before and after trading
        append_to_prod_log(results, cash_read_cents / 100, balance_after, run_note=run_note)
    except Exception as exc:
        logging.critical("Failed to write trade log: %s — rescue dump follows", exc)
        for r in results:
            # Cross-module: an add-on's counts sit on top of what the pair
            # already held, so its line names that held count too
            held = pair_held(r.spec.pair)
            # Both counts are printed: x is market A's leg and y is market B's,
            # and for a time-series pair the NO leg (the one that gets unwound)
            # is market B's, so y is the count a human must reconcile first.
            logging.critical(
                "  RESCUE | %s | %s | A=%s B=%s | x=%d y=%d%s cost=$%.2f incl. fees | %s",
                r.status,
                r.spec.pair.canonical_title,
                r.spec.pair.market_a.ticker,
                r.spec.pair.market_b.ticker,
                r.spec.x,
                r.spec.y,
                f" (adds to {count_text(held.count)} held)" if held is not None else "",
                r.spec.total_cost_with_fees,
                r.error or "",
            )
        raise

    if args.dry_run:
        message = "[DRY RUN] No orders were actually submitted." + sale_note
        logging.info("%s", message)
        report.message = message
        return clean_exit

    n_ok       = sum(1 for r in results if r.status == "executed")
    n_rolled   = sum(1 for r in results if r.status == "rolled_back")
    n_orphaned = sum(1 for r in results if r.status == "rollback_failed")
    # "manual_review": the trader could not tell what a leg did (see
    # reporter.TradeResult) and sent no follow-up order. It needs a person as
    # urgently as a failed rollback, so both are counted in one alert. A
    # pair stopped by a disproof of the V2 NO-leg mapping, or because a
    # starting position could not be read, sent nothing and comes back
    # "failed", so it is not counted here; a disproving pair's manual_review
    # is what returns EXIT_TRADES_NEED_ATTENTION.
    n_unknown  = sum(1 for r in results if r.status == "manual_review")
    message = (f"Submitted {n_ok} of {len(results)} order pair(s) successfully. "
               f"{n_rolled} rolled back, {n_orphaned} rollback failure(s), "
               f"{n_unknown} unknown fill state(s).{sale_note}{transfer_note}")
    logging.info("%s", message)
    report.message = message
    if n_orphaned or n_unknown:
        logging.critical(
            "%d pair(s) may have ORPHANED positions and %d pair(s) have an "
            "UNDETERMINED fill state — manual review required (see trade log).",
            n_orphaned, n_unknown,
        )
        # Surface via the process exit code too (BS-14) — the scheduler reads
        # this, not the log file, and needs to distinguish "trades happened
        # but need a human to check" from a clean run.
        return EXIT_TRADES_NEED_ATTENTION

    return clean_exit


def _keep_mac_awake() -> Popen | None:
    """
    Keep the Mac from idling to sleep for as long as this process runs.

    main() calls it once a real-money production run holds the live-run
    lock, before the run builds its client or makes any request. It starts
    config.KEEP_AWAKE_COMMAND (macOS's caffeinate, which asks macOS to stop
    the Mac idling to sleep) with -w and this process's id: caffeinate exits
    once this process does, however it exits, a kill included (man
    caffeinate, -w). The run never waits for it and never stops it; main()
    checks once, at the run's end, whether it ended early. Idle sleep
    between a pair's NO and YES orders would leave the NO leg unhedged until
    the Mac woke. The request does not stop a sleep for a lid close, the
    Apple menu, low battery or any other reason macOS sleeps, and does
    nothing during a dark wake (a wake macOS makes while asleep, screen off,
    for background work): a run going on during one can still be paused
    when macOS sends the Mac back to sleep, until the next wake.

    Keeping the Mac from idling to sleep never stops a run: when the command
    is missing (not macOS) or cannot start, one WARNING says the run can be
    paused by sleep, and the run goes on. A WARNING rather than INFO, so it
    reaches the run result: the bot runs on a Mac, where caffeinate is
    always there, so a failure means this real-money run is not protected.

    Returns:
        Popen | None: The started command, or None when it could not start.
    """
    command = [*KEEP_AWAKE_COMMAND, "-w", str(os.getpid())]
    try:
        # Its own session (start_new_session): a Ctrl-C signals the
        # terminal's foreground process group, which a process in a session
        # of its own is never in, so the request lasts until the run's
        # process has exited. After a Ctrl-C, the pairs already running in
        # the order threads finish their orders and unwinds first (the pool
        # waits for them); a sale or transfer the main thread was sending
        # stops at once.
        process = Popen(command, stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL,
                        close_fds=True, start_new_session=True)
    except OSError as exc:
        logging.warning("Could not keep the Mac from idling to sleep during this run "
                        "(%s: %s): idle sleep can pause it, between a pair's two orders "
                        "too, until the Mac wakes", type(exc).__name__, exc)
        return None
    logging.info("Keeping the Mac from idling to sleep while this run lasts (%s, pid %d)",
                 command[0], process.pid)
    return process


def _build_parser() -> argparse.ArgumentParser:
    """
    Build main.py's command-line parser: every flag, with the "live trading toggles" group.

    main() parses sys.argv with it. A test builds it to parse a list of flags,
    such as config.live_settings_argv's, the way main() would.

    Returns:
        argparse.ArgumentParser: The parser, with nothing parsed yet.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Kalshi Arbitrage Bot — scans for mispriced time-series contract "
            "pairs (one question at two deadlines: a directional bet against "
            "the market's implied chance that the event first happens between "
            "them), sizes them with the Kelly criterion, and submits "
            "fill-or-kill orders."
        ),
    )
    parser.add_argument(
        "--mode", choices=["dev", "prod"], default="dev",
        help="'dev' scans real sandbox markets and simulates; 'prod' uses real account",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="(prod only) Discover and size trades but do not submit orders",
    )
    parser.add_argument(
        "--sandbox-balance", type=float, default=1000.0, metavar="DOLLARS",
        help="Virtual balance in dollars used for trade sizing in dev mode (default: 1000)",
    )
    parser.add_argument(
        "--max-horizon-days", type=int, default=None, metavar="DAYS",
        help="Only consider markets closing within DAYS from now (both modes; default: no limit)",
    )
    parser.add_argument(
        "--result-file", type=pathlib.Path, default=None, metavar="PATH",
        help="(prod only) When the run ends, write what it did (outcome, trades, "
             "warnings) to PATH as JSON, replacing any file there; a usage error "
             "(exit 2, reason on stderr) or a kill signal leaves no file",
    )
    # Every flag defaults to None (not given); LiveSettings alone validates the
    # values — no choices, range check or literal here
    live = parser.add_argument_group(
        "live trading toggles",
        "Override one live default for THIS run only, in either mode "
        "(rebalancing and selling: production runs only). The live "
        "defaults are the ones saved through python3 -m kalshi_betting.defaults_server "
        "(live_defaults.json); a run refuses to start without them. The scheduler "
        "passes none of these flags, so a scheduled run trades exactly the saved defaults.",
    )
    live.add_argument(
        "--tier-floors", action=argparse.BooleanOptionalAction, default=None,
        help="Apply (or, with --no-tier-floors, drop) the deadline-gap tier floors on "
             "time-series pairs (default: the saved live defaults)",
    )
    live.add_argument(
        "--spread-min", type=float, default=None, metavar="X",
        help="Time-series spread-band FLOOR on pB - pA, 0-1 "
             "(default: the saved live defaults)",
    )
    live.add_argument(
        "--spread-max", type=float, default=None, metavar="Y",
        help="Time-series spread-band CEILING on pB - pA, 0-1 "
             "(default: the saved live defaults)",
    )
    # Help ending for --interval-discount and --size-cap: with Rebalance yes, a
    # higher k or a lower cap also sells held time-series pairs and lone legs
    # (a lone leg is the later market of a time-series pair)
    trim_sells = ("With Rebalance yes (saved, or given with --rebalance), a {} "
                  "also sells: each exact held time-series pair, or lone leg whose partner "
                  "has paid out, worth more than its new Kelly size is sold down to it "
                  "before anything is bought, once its wait has passed")
    live.add_argument(
        "--interval-discount", type=float, default=None, metavar="K",
        help="Time-series interval discount k, in (0, 1] "
             "(default: the saved live defaults). "
             + trim_sells.format("higher k"),
    )
    # The cap's grid step in percent (SIZE_CAP_STEP); argparse %-formats help, hence "%%"
    cap_step = f"{SIZE_CAP_STEP * 100:g}"
    live.add_argument(
        "--size-cap", type=int, default=None, metavar="PCT",
        help=f"Per-trade Kelly cap for each time-series pair, in whole percent, in {cap_step}%% "
             "steps; 100 = no cap (default: the saved live defaults). "
             + trim_sells.format("lower cap"),
    )
    # The same-title cap's flag, gone with same-title pairs: hidden, and refused
    # with the reason and the remedy (_resolve_live_settings). It takes any
    # value, a missing one included, so that refusal is what prints, never a
    # type error
    parser.add_argument("--same-title-size-cap", nargs="?", const="", default=None,
                        dest="retired_same_title_size_cap", help=argparse.SUPPRESS)
    live.add_argument(
        "--rebalance", action=argparse.BooleanOptionalAction, default=None,
        help="Rebalance the held pairs this run: before buying, sell part of each "
             "exact held time-series pair, or lone leg whose partner has paid out, that "
             "has outgrown its Kelly size, once the wait after a trade "
             "(--rebalance-wait-days) has passed since "
             "its last trade, and let this run add to a pair the account "
             "already holds (exactly the same two markets, the same side on each, or a "
             "lone leg beside a market not held) "
             "after the same wait, sizing the old and new contracts together as a "
             "share of the portfolio "
             "value (the old ones at today's prices plus the fees paid for them). "
             "--no-rebalance neither trims nor adds to a held pair, and clears the "
             "saved minimum price move and days to maturity too. Production runs "
             "only: a dev run holds nothing (default: the saved live defaults)",
    )
    # The minimum's grid step in whole cents (PRICE_MOVE_STEP_CENTS)
    move_step = PRICE_MOVE_STEP_CENTS
    price_move = live.add_mutually_exclusive_group()
    price_move.add_argument(
        "--min-price-move", type=int, default=None, metavar="CENTS",
        help="The least move, up or down, in whole cents, in a held pair's total price "
             "since the last trade on it before a Kelly trim may sell part of it or an "
             "add-on may buy more of it; a "
             f"multiple of {move_step} from {move_step} to 100. Needs rebalancing on, "
             "saved or given with --rebalance (default: the saved live defaults)",
    )
    price_move.add_argument(
        "--no-min-price-move", action="store_true", default=None,
        help="Set no minimum price move this run, whatever the saved live defaults say",
    )
    # How close to maturity a held position may still be rebalanced; LiveSettings
    # holds it to config.REBALANCE_MATURITY_DAYS
    until_always, *until_days = REBALANCE_MATURITY_DAYS
    rebalance_until = live.add_mutually_exclusive_group()
    rebalance_until.add_argument(
        "--rebalance-min-days-to-maturity", type=int, default=None, metavar="N",
        help="Rebalance (trim or add to) a held position only while its later market "
             "closes at least N days from today (UTC dates): "
             f"{until_always} = always, or {' or '.join(str(d) for d in until_days)}. "
             "Needs rebalancing on, saved or given with --rebalance "
             "(default: the saved live defaults; a saved file that leaves it out "
             f"reads {until_always})",
    )
    rebalance_until.add_argument(
        "--no-rebalance-min-days-to-maturity", action="store_true", default=None,
        help="Rebalance held positions this run however soon their later market "
             "closes, whatever the saved live defaults say",
    )
    # The wait after a trade; LiveSettings holds it to config.REBALANCE_WAIT_DAYS_CHOICES
    wait_choices = [str(d) for d in REBALANCE_WAIT_DAYS_CHOICES]
    live.add_argument(
        "--rebalance-wait-days", type=int, default=None, metavar="N",
        help="Calendar days, on the bot's own clock, that must pass after the last "
             "trade on a held position (by the bot or by hand) before a Kelly trim may "
             "sell part of it or an add-on may buy more of it: "
             f"{', '.join(wait_choices[:-1])} or {wait_choices[-1]}. It has no off, "
             "and with rebalancing off it changes nothing (default: the saved live "
             "defaults; a saved file that leaves it out reads "
             f"{REBALANCE_WAIT_DAYS_DEFAULT})",
    )
    sell_level = live.add_mutually_exclusive_group()
    sell_level.add_argument(
        "--sell-at", type=int, default=None, metavar="PCT",
        help="Sell a held position once it has stayed at or above PCT%% of its potential profit "
             "for config.TAKE_PROFIT_HOLD_DAYS days in a row; a whole percent from 1 to "
             "100. Production runs only (default: the saved live defaults)",
    )
    sell_level.add_argument(
        "--no-sell", action="store_true", default=None,
        help="Sell nothing this run, whatever the saved live defaults say (also clears "
             "the saved minimum of days; cannot be combined with --sell-min-days)",
    )
    sell_days = live.add_mutually_exclusive_group()
    sell_days.add_argument(
        "--sell-min-days", type=int, default=None, metavar="N",
        help="Sell a position only while at least N days (1 or more) remain before "
             "its last market stops trading; needs a sell level, saved or given with "
             "--sell-at (default: the saved live defaults)",
    )
    sell_days.add_argument(
        "--no-sell-min-days", action="store_true", default=None,
        help="Set no minimum of days to maturity this run, whatever the saved live "
             "defaults say",
    )
    # "Skip if closing within": LiveSettings holds it to
    # config.BUY_MIN_DAYS_TO_CLOSE_CHOICES, and the words name those choices
    skip_off, *skip_days = BUY_MIN_DAYS_TO_CLOSE_CHOICES
    skip_closing = live.add_mutually_exclusive_group()
    skip_closing.add_argument(
        "--buy-min-days-to-close", type=int, default=None, metavar="N",
        help="Skip if closing within N days: buy a pair, or add to a held one, only "
             "when every market it would buy stops trading at least N days (24-hour "
             f"spans) after this run looks: {skip_off} = off, or "
             f"{', '.join(str(d) for d in skip_days[:-1])} or {skip_days[-1]}. Never "
             "holds back a sale or a trim (default: the saved live defaults; a saved "
             f"file that leaves it out reads {BUY_MIN_DAYS_TO_CLOSE_DEFAULT})",
    )
    skip_closing.add_argument(
        "--no-buy-min-days-to-close", action="store_true", default=None,
        help="Buy this run however soon a market stops trading, whatever the saved live "
             "defaults say",
    )
    # "Pair choice": which of a question's pairs are priced, and the buying order
    live.add_argument(
        "--pair-choice", choices=PAIR_CHOICES, default=None,
        help=f"How this run chooses pairs: {PAIR_CHOICE_WIDEST} = price only each "
             "question's widest gap and buy in order of profit if it wins; "
             f"{PAIR_CHOICE_EXPECTED} = price every tradeable pair and buy in order of "
             "expected return on the money at risk, per 30 days. Either way at most one "
             "pair per question and event is bought, and no sale or trim changes "
             "(default: the saved live defaults; a saved file that leaves it out reads "
             f"{PAIR_CHOICE_WIDEST})",
    )
    # K by days: a k for each group of days between a pair's two deadlines
    k_by_days = live.add_mutually_exclusive_group()
    k_by_days.add_argument(
        "--k-by-days", default=None, metavar="JSON",
        help=f"Turn {K_BY_DAYS_LABEL} on for this run with these values (a k for each group "
             "of days between a pair's two deadlines): each pair is sized, added to and "
             "trimmed at its group's k, and the run's k (--interval-discount) is kept but "
             "unused. Give their JSON text, as config.k_by_days_text writes it, in one "
             f"argument of at most {K_BY_DAYS_MAX_BYTES} bytes (quote it in a shell). Text "
             f"that is not such values is refused. Needs --pair-choice {PAIR_CHOICE_EXPECTED} "
             "and the tier floors, spread band, \"Skip if closing within\" and excluded "
             "names the values were measured with, saved or given, and no --category-k or "
             "--model (default: the saved live defaults)",
    )
    k_by_days.add_argument(
        "--no-k-by-days", action="store_true", default=None,
        help=f"Turn {K_BY_DAYS_LABEL} off this run, whatever the saved live defaults say",
    )
    # Filed as the backtest dashboard files a trade (_filter_by_category)
    categories = live.add_mutually_exclusive_group()
    categories.add_argument(
        "--exclude-category", action="append", default=None, metavar="NAME",
        help="Buy no market filed under this Kalshi category, as the backtest "
             "dashboard's \"Exclude categories\" menu names it, as either leg of a "
             "pair; every other category "
             "trades, one the backtest never saw included, but a market whose series "
             "Kalshi's /series listing lacks is not bought while any category or tag is "
             "excluded (repeatable; case-insensitive; default: the saved live "
             "defaults). REPLACES the saved excluded categories for this run, so a "
             "category the saved defaults exclude trades this run unless it is listed "
             "again",
    )
    categories.add_argument(
        "--no-exclude-category", action="store_true", default=None,
        help="Exclude no category this run, whatever the saved live defaults say",
    )
    # The include-list flags the two above replaced: hidden, and refused with
    # the replacement named (_resolve_live_settings) rather than read the old way
    parser.add_argument("--category", action="append", default=None,
                        dest="retired_category", help=argparse.SUPPRESS)
    parser.add_argument("--any-category", action="store_true", default=None,
                        dest="retired_any_category", help=argparse.SUPPRESS)
    tags = live.add_mutually_exclusive_group()
    tags.add_argument(
        "--exclude-tag", action="append", default=None, metavar="NAME",
        help="Buy no market whose series' FIRST Kalshi tag is NAME, in any "
             "category, as either leg of a pair; or give \"Category · Tag\", as the backtest dashboard's "
             "\"Exclude tags\" menu names it, to exclude that tag in that one category "
             "alone. Every other tag trades, but a market whose series Kalshi's /series "
             "listing lacks is not bought while any category or tag is excluded "
             "(repeatable; case-insensitive; default: the saved live defaults). "
             "REPLACES the saved excluded tags for this run, so a tag the saved "
             "defaults exclude trades this run unless it is listed again",
    )
    tags.add_argument(
        "--no-exclude-tag", action="store_true", default=None,
        help="Exclude no tag this run, whatever the saved live defaults say",
    )
    # The include-list flags the two above replaced: hidden, and refused with
    # the replacement named (_resolve_live_settings)
    parser.add_argument("--tag", action="append", default=None,
                        dest="retired_tag", help=argparse.SUPPRESS)
    parser.add_argument("--any-tag", action="store_true", default=None,
                        dest="retired_any_tag", help=argparse.SUPPRESS)
    # The toggles a table needs, each at its value, named and worded as the
    # "Live settings:" line names and words them (config.live_setting_label,
    # config.live_setting_text)
    held = ", ".join(f"{live_setting_label(name)} {live_setting_text(name, value)}"
                     for name, value in CATEGORY_K_FIXED_TOGGLES.items())
    category_k = live.add_mutually_exclusive_group()
    category_k.add_argument(
        "--category-k", default=None, metavar="JSON",
        help="Turn per-category k on for this run with this table (a k for each Kalshi "
             "category in each band of mid spread): each pair is sized, added to and "
             "trimmed at its own k from it, and the run's k (--interval-discount) is "
             "kept but unused. Give its JSON text, as "
             "config.k_table_text writes it, in one argument of at most "
             f"{K_TABLE_MAX_BYTES} bytes (quote it in a shell). Text that is not such "
             f"a table is refused. Needs {held}, saved or given (default: the saved live "
             "defaults)",
    )
    category_k.add_argument(
        "--no-category-k", action="store_true", default=None,
        help="Turn per-category k off this run, whatever the saved live defaults say",
    )
    model = live.add_mutually_exclusive_group()
    model.add_argument(
        "--model", default=None, metavar="JSON",
        help="Turn model mode on for this run with this model pin, which names one trained "
             "model file: each pair would be sized, added to and trimmed at that model's "
             "chance of paying, and the run's k (--interval-discount) is kept but unused. "
             "Give the pin's JSON text, {\"kind\": ..., \"file\": ..., \"digest\": ...} "
             "(the kind of model, the file's bare name and the SHA-256 fingerprint of its "
             "bytes), in one argument (quote it in a shell). Text that is not such a pin is "
             "refused. Sets " + _model_held_text(MODEL_RULES_ALL) + " for this run, before "
             "the other flags, but with Model rules at " + MODEL_RULES_MINE + " (saved, or "
             "given with --model-rules) only " + _model_held_text(MODEL_RULES_MINE)
             + "; a flag that gives "
             "one of those another value is refused. A real-money run in model mode "
             "trades real money at the model's chances; a run whose model file is missing "
             "or refused exits 2 before any request (default: the saved live defaults)",
    )
    model.add_argument(
        "--no-model", action="store_true", default=None,
        help="Turn model mode off this run, whatever the saved live defaults say, and "
             f"Model rules back to {MODEL_RULES_ALL}",
    )
    # "Model rules": which pairs a run in model mode may buy
    live.add_argument(
        "--model-rules", choices=MODEL_RULES_CHOICES, default=None,
        help=f"Which pairs a model may buy: {MODEL_RULES_ALL} = every pair it gives a "
             f"chance; {MODEL_RULES_MINE} = only pairs inside the run's spread band whose "
             "markets stop trading late enough for its \"Skip if closing within\", saved or "
             "given. Either way the model's chance prices each pair and the tier floors "
             f"stay off. {MODEL_RULES_MINE} needs a model, saved or given with --model "
             "(default: the saved live defaults; a saved file that leaves it out reads "
             f"{MODEL_RULES_ALL})",
    )
    # No flag, but a near miss of --no-exclude-category and --no-category-k:
    # hidden, and refused naming both (_resolve_live_settings). Without it,
    # argparse would read --no-category, or a shorter start of it down to
    # --no-c, as --no-category-k (the only flag those start); beside it, such
    # a start matches two flags, which argparse refuses as ambiguous (exit 2)
    parser.add_argument("--no-category", action="store_true", default=None,
                        dest="refused_no_category", help=argparse.SUPPRESS)
    return parser


def _setup_logging(log_path: pathlib.Path) -> None:
    """
    Configure root logging with both a console handler and a file handler.

    Uses logging.basicConfig() with two handlers so every log line reaches
    both the terminal (for interactive/foreground runs) and the persistent
    log file (for later inspection, e.g. by the scheduler daemon). The file
    handler is opened with delay=True so merely calling this function — e.g.
    from a test or an import that doesn't go on to log anything — does not
    touch disk; the file is only created on the first emitted record.

    The file handler ROTATES (BS-25): a scheduler daemon runs this process
    every hour, indefinitely, and a plain FileHandler would grow kalshi_arb.log without
    bound (see backtest.py's kalshi_backtest.log for the failure mode that
    motivated this). 5MB across 3 backups is logging infrastructure sized for
    this CLI's own verbosity, not a strategy constant, so it stays inline here
    rather than moving to config.py.

    Args:
        log_path (pathlib.Path): Path to the log file to append to.

    Returns:
        None
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[
            logging.StreamHandler(),
            logging.handlers.RotatingFileHandler(
                log_path, maxBytes=5 * 1024 * 1024, backupCount=3, delay=True,
            ),
        ],
    )


def main() -> None:
    """
    CLI entry point for the Kalshi Arbitrage Bot — the live pipeline that
    scans for directional time-series pairs (one question at two deadlines),
    sizes them, and trades them.

    Parses command-line arguments (--mode, --dry-run, --sandbox-balance,
    --max-horizon-days, and the "live trading toggles" group), exits 2 if
    config.ORDER_API_VERSION is not "v2" (config.order_api_version_error),
    checks --max-horizon-days, resolves the run's settings and the saved live
    defaults they were built from (_resolve_live_settings: with no defaults
    saved, a refused file or a bad flag it exits 2), and, when those
    settings hold a model (model mode, from the saved live defaults or
    --model), loads the pinned model file (model_live.load_pinned_model),
    exiting 2 naming the problem when it refuses the file — all before
    logging is configured or any request is made — then configures
    logging, builds the Kalshi client and runs _run_dev (sandbox simulation) or _run_prod (real
    trading). Once logging is configured it WARNs when --max-horizon-days is
    at or below the run's "Skip if closing within" days (below, no market can
    pass both; at equal, next to none can), and runs on. Ends with sys.exit()
    and the run's return code (the EXIT_* constants in config.py), which the
    scheduler reads. An unhandled exception propagates and exits 1.

    Once logging is configured, it logs the run's peak memory once at the end
    (memory_use.log_peak_rss, "Peak RSS at the end of the run"), however the
    run ends: with its exit code, or "stopped by an error" when an exception
    is on its way out. The line is a WARNING when the peak is at or above
    config.LIVE_PEAK_RSS_WARN_MIB, so it also reaches the --result-file. It
    never raises and never changes the exit code.

    A production run that sends orders (--mode prod without --dry-run) first
    takes the machine-wide live-run lock (run_lock.acquire), before it builds
    the client, and holds it until the run mode returns or raises; the lock is
    released in a finally, so a second call in the same process takes it
    afresh. When another run still holds the lock after
    config.LIVE_RUN_LOCK_WAIT_SECONDS, this run logs a WARNING naming the
    holder and exits EXIT_RUN_IN_PROGRESS (50) without building a client or
    making any request. An error making or opening the lock file propagates
    (exit 1). Dry runs and dev runs send no orders, so they neither take the
    lock nor wait for it. Once a run holds the lock, and before it builds the
    client, it keeps the Mac from idling to sleep until its process exits
    (_keep_mac_awake); a run that cannot do so logs a WARNING and goes on.
    The run never waits for that caffeinate and never stops it; it checks
    once, as it ends and before its result is written, whether caffeinate
    has already exited, and logs a WARNING if it has.

    With --result-file PATH (--mode prod only: in dev it exits 2 right after
    the order-path check, before logging is configured, a client is built or
    any request is made), any file already at PATH is removed right after
    that check, and a reporter.RunReport is filled in as the run goes: the
    run's settings and where its defaults came from, every WARNING-or-worse
    line logged after logging is configured (reporter.RunReportHandler, on
    the root logger), and what _run_prod records. It is written to PATH as
    JSON (reporter.write_run_report) in a finally, so however the run ends
    once logging is configured — with the exit code, or with no exit code
    and a one-line error (_http.api_error_summary) when an exception stops
    it, which still propagates — before the handler is removed and the lock
    released. A usage error that exits 2 before logging is configured (a bad
    flag, no or refused saved live defaults, a model file refused, a non-v2
    order path) and a kill signal leave no
    file, so a caller reads the exit code first. Neither
    filling nor writing it changes the exit code.

    Returns:
        None: This function never returns to its caller — it always ends by
            calling sys.exit(code), which raises SystemExit.
    """
    # Every flag, their help and the live-toggle group (_build_parser)
    parser = _build_parser()
    args = parser.parse_args()
    # Exit 2 unless ORDER_API_VERSION is "v2", before anything is logged, a
    # client is built or an order could be sent
    problem = order_api_version_error()
    if problem:
        parser.error(problem)
    # The run result describes a production run only; refused right after the
    # order-path check, before logging, a client or any request
    if args.result_file is not None and args.mode != "prod":
        parser.error("--result-file is for --mode prod only")
    if args.result_file is not None:
        # An older result at PATH must never pass for this run's: whatever is
        # there when main() ends was written by this run, or nothing is (a
        # usage error below, or a kill signal). A file that cannot be removed
        # is left to the final write, which logs why it cannot replace it.
        with contextlib.suppress(OSError):
            args.result_file.unlink(missing_ok=True)
    if args.max_horizon_days is not None and args.max_horizon_days < 1:
        parser.error("--max-horizon-days must be a positive integer")
    # Read and validated BEFORE logging is configured: no saved live defaults,
    # a refused file or a bad flag exits 2 with nothing logged or requested
    settings, reference = _resolve_live_settings(args, parser)
    # Model mode (any run mode, real money included): the pinned model file,
    # loaded and checked before logging, the lock, a client or any request,
    # so a missing, changed or refused file is exit 2 naming the problem and
    # nothing is traded
    model = None
    if settings.model is not None:
        try:
            # Cross-module: reads the file once, checks its fingerprint and
            # contents, and unpickles only the bytes it checked
            model = model_live.load_pinned_model(settings.model)
        except model_live.ModelLoadError as exc:
            parser.error(f"the model file cannot be used: {exc}")

    # Echo to the console (foreground/interactive runs) as well as the
    # persistent log file (later inspection, scheduler-spawned runs)
    _setup_logging(PROJECT_ROOT / "kalshi_arb.log")

    # With --result-file (prod only): what the run did, filled in as it goes
    # and written in the finally below, however the run ends from here on; the
    # handler copies in every WARNING-or-worse line logged from here on
    report = handler = None
    if args.result_file is not None:
        report = RunReport(dry_run=args.dry_run, started_at=datetime.now(UTC),
                           settings=describe_live_settings(settings, reference),
                           defaults=reference.origin)
        handler = RunReportHandler(report)
        logging.getLogger().addHandler(handler)
    # One production run that sends orders at a time on this machine
    # (run_lock); dry runs and dev runs send none, so they neither take the
    # lock nor wait for it
    lock_fd = None
    code = None
    # The caffeinate a real-money run starts (_keep_mac_awake); None for any
    # other run, or when it could not start
    keep_awake = None
    try:
        if args.mode == "dev" and args.dry_run:
            # _run_dev always calls execute_trades(dry_run=True) regardless of
            # args.dry_run (dev never submits real orders), so --dry-run has no
            # effect in dev mode. Logged (not parser.error'd) after basicConfig so
            # it lands in kalshi_arb.log for anyone diagnosing "why didn't
            # --dry-run change anything" after the fact.
            logging.warning("--dry-run is inert in dev mode — dev never submits orders")

        if args.mode == "prod" and args.sandbox_balance != parser.get_default("sandbox_balance"):
            # Prod sizes on the real account, so warn that --sandbox-balance does nothing
            logging.warning(
                "--sandbox-balance is inert in prod mode — prod sizes on the account's "
                "portfolio value (its cash plus its open positions' value) and spends "
                "only its cash; use --dry-run to avoid submitting orders",
            )

        horizon, min_days = args.max_horizon_days, settings.buy_min_days_to_close
        if horizon is not None and min_days is not None and horizon <= min_days:
            # The horizon keeps the markets closing within its days of the
            # moment it is applied; "Skip if closing within" keeps those
            # closing at least its days after the run's moment, taken a little
            # earlier, as the markets are read. Below, no market passes both;
            # at equal, only one closing in that short gap does. A warning,
            # not a refusal: a refusal would also stop a production run's
            # sales and trims, which a dev run never makes
            if horizon < min_days:
                why = (f"is below this run's \"Skip if closing within\" of {min_days} days: no "
                       f"market closes within {horizon} days and also at least {min_days} days "
                       "after this run, so it buys nothing")
            else:
                why = (f"equals this run's \"Skip if closing within\" of {min_days} days: a "
                       f"market must close at least {min_days} days after this run reads the "
                       f"markets and at most {horizon} days after it applies the horizon, a "
                       "little later, so it buys next to nothing")
            logging.warning("--max-horizon-days %d %s%s", horizon, why,
                            " (its sales and trims are not held back)"
                            if args.mode == "prod" else "")

        if args.mode == "prod" and not args.dry_run:
            # The machine-wide lock every real-money run shares; None when
            # another run still holds it after LIVE_RUN_LOCK_WAIT_SECONDS
            lock_fd = run_lock.acquire()
            if lock_fd is None:
                # The record names the run in the way (run_lock.holder)
                message = (f"Another live trading run is in progress "
                           f"({run_lock.holder().describe()}) — this run stops "
                           f"without contacting Kalshi, so nothing is sent "
                           f"(exit {EXIT_RUN_IN_PROGRESS}).")
                logging.warning("%s", message)
                if report is not None:
                    report.message = message
                code = EXIT_RUN_IN_PROGRESS
            else:
                # Before any request: idle sleep must not pause a run that
                # sends orders. The caffeinate it starts ends when this
                # process does, so it is never stopped
                keep_awake = _keep_mac_awake()
        if code is None:
            client = build_client(args.mode)  # returns KalshiClient authenticated via RSA key from secrets.json

            # Both run modes get the run's settings, the saved defaults they were
            # built from and the loaded model (None out of model mode); a
            # production run also gets the report to fill (None without
            # --result-file)
            if args.mode == "dev":
                code = _run_dev(client, args, settings, reference, model=model)
            else:
                code = _run_prod(client, args, settings, reference, report=report,
                                 model=model)
    except BaseException as exc:
        if report is not None:
            # One line, as the trade log records a failed order, never a traceback
            report.error = api_error_summary(exc)
        raise
    finally:
        # caffeinate exits only once this process does, so one that has
        # already exited ended early (it could not take its request, or
        # someone stopped it) and the run was not protected after that.
        # poll() never blocks; logged before the result is written, so the
        # WARNING reaches it
        if keep_awake is not None and keep_awake.poll() is not None:
            logging.warning("caffeinate ended before this run did (exit code %s): idle "
                            "sleep could pause the run after that", keep_awake.returncode)
        # The run's peak memory, whatever the outcome: logged first, so a
        # WARNING at LIVE_PEAK_RSS_WARN_MIB also reaches the run result. It
        # never raises, so it cannot replace an exception on its way out
        log_peak_rss("at the end of the run",
                     "stopped by an error" if code is None else f"exit {code}",
                     warn_mib=LIVE_PEAK_RSS_WARN_MIB)
        if report is not None:
            # Written before the lock is released, with the exit code, or None
            # when an exception is on its way out (report.error names it);
            # never raises
            write_run_report(args.result_file, report, code)
            logging.getLogger().removeHandler(handler)
        if lock_fd is not None:
            # Released only once the run mode has returned or raised and its
            # result is written; nothing trades after this
            os.close(lock_fd)

    # Only sys.exit() communicates the outcome to a subprocess caller (the
    # scheduler) — a bare return here would always look like exit 0.
    sys.exit(code)


if __name__ == "__main__":
    main()
