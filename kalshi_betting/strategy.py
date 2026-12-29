"""
File: strategy.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Decides how many contracts to buy for each candidate pair, and which
    trades to take. Each trade is sized with the Kelly rule (a formula that
    turns a trade's edge and its chance of paying into the share of the money
    to bet). That share is taken of the portfolio value, meaning cash plus
    what the open positions are worth, but only cash buys contracts, so no
    trade's budget is more than the cash on hand. select_portfolio then picks
    trades best-first and shrinks any trade that no longer fits the cash left:
    by profit if it wins, or at the "Highest expected return" pair choice by
    what each is expected to earn on the money it puts at risk, each per 30 days.
    A time-series trade's chance of paying is forecast from the market's odds
    at the midpoints (a midpoint is halfway between a market's YES ask and
    its YES bid): the mid spread enrichment writes on the pair (DR-78), never
    the prices an order pays, which set the cost, the fees and Kelly's b.
    Where the later market's order book was read, no trade buys more
    contract pairs than its YES asks could buy back within the unwind's loss
    cap if the YES leg does not fill (scanner.unwind_reach over
    CandidatePair.unwind_levels, DR-80); a pair priced with no book (its
    unwind_levels None) is sized without that check.

Dependencies:
    Imports config (fees, budget and size-cap rules, the chance-of-profit
    model, LiveSettings, pair_interval_discount, the rule that gives each
    pair its k, pair_k_text, the words a line names that k and its source
    in, model_chance_text, the words for the chance a model's score prices
    a pair at in model mode, which a refusal line names, held_pair_fraction,
    which sizes a trade that adds to a pair the account holds,
    expected_monthly_return, the score a backtest ranks by too, and
    count_text for the "adds to N held" marker) and scanner (CandidatePair,
    pair_held, pair_mid_spread, the forecast's input,
    pair_full_name, which names a pair and its two contracts in its log
    lines, pair_log_name, which names a refused pair in its log line, unwind_reach,
    which counts an unwind's sellers under its loss cap, and order-book
    pricing helpers). main calls
    compute_trade and select_portfolio; trader and reporter read TradeSpec.

Notes:
    compute_trade and select_portfolio take time-series pairs only: any other
    pair type is refused first, with one WARNING, since nothing forms one.
    Prices here are leg prices (scanner.leg_prices): (pA, nB), YES on the
    earlier market and NO on the later — the time-series legs.
    cost_with_fees_a/_b are per market, not per side; trader funds each market's shard from them.
    cash_need_cents is never below what shard funding asks for, so the cash set aside covers it in total.
    backtester and dashboard copy the Kelly formula, and backtester the ticker and ladder rules.
    Change every copy together.
    Each pair is sized at its own k (the time-series model's discount, pair_k:
    the run's k, or with per-category k on, the k the run's table gives the
    pair's category in the band of its mid spread, or with K by days on, the
    k its table gives the days between the pair's deadlines) and at the run's
    per-trade
    cap, both from the LiveSettings each call is handed, or config.py's when
    none is. With either on, a pair the table gives no k (one with no
    category, or with days it does not cover) is not sized, and a new pair no
    size fits at its k gets one
    line naming that k and where it came from (_log_no_size). In model mode
    (LiveSettings.model) each pair is sized at the k at which the forecast
    equals the pinned model's chance that it pays (CandidatePair.model_p,
    through pair_interval_discount); a pair with no score is not sized, and
    the lines that refuse a pair name the model's chance.
    An add-on is a candidate that buys more of a pair the account already holds
    (CandidatePair.held, read through scanner.pair_held). Kelly sizes the whole
    position: the add-on takes only what the held pair's stake (its worth at
    today's prices plus the fees paid for it) is missing of its Kelly share of
    the portfolio value, and never more than a new pair would
    (config.held_pair_fraction).
    compute_trade can be handed another rule for a pair's share of the
    portfolio value (share_rule). It is for the backtest alone: live runs
    never pass one and size by Kelly. A share rule changes only how much a
    pair gets. Kelly still decides whether the pair is worth buying, and
    every limit on size applies as it does to a Kelly trade.
"""
import logging
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import replace as dc_replace
from datetime import UTC, datetime
from typing import NamedTuple

from .config import (
    PAIR_CHOICE_EXPECTED,
    PAIR_CHOICES,
    PRICE_EPSILON,
    SIZE_SOLVE_MAX_ITERATIONS,
    LiveSettings,
    count_text,
    expected_monthly_return,
    fee_leg_exact,
    fee_per_pair_approx,
    held_pair_fraction,
    kelly_budget,
    leg_cash_cents,
    live_settings,
    max_affordable_pairs,
    model_chance_text,
    no_days_group_text,
    pair_interval_discount,
    pair_k_text,
    pair_size_cap,
    time_series_profit_prob,
)
from .scanner import (
    CandidatePair,
    known_gap_days,
    leg_fee_multipliers,
    leg_prices,
    leg_sides,
    pair_full_name,
    pair_held,
    pair_ladder_keys,
    pair_log_name,
    pair_mid_spread,
    prefix_fill_prices,
    unwind_reach,
    v2_effective_cap,
)


@dataclass
class TradeSpec:
    """
    One sized trade for a candidate pair, ready to send to the exchange.

    Attributes:
        pair (CandidatePair): The candidate, re-priced at the chosen size when it has a book.
        x (int): Contracts bought on market_a. Always equals y.
        y (int): Contracts bought on market_b.
        total_cost (float): What the contracts cost in dollars, fees left out.
        total_cost_with_fees (float): total_cost plus both legs' fees, at the fill prices.
        min_payoff (float): Profit if the trade wins, after fees; above config.PRICE_EPSILON
            (a millionth of a dollar) on every spec returned, so never a win of exactly nothing.
        profit_ratio (float): Win profit over contract cost; used to rank trades, not to size them.
        days_to_close (int): Days until the later market closes, at least 1.
        monthly_profit_ratio (float): profit_ratio scaled to 30 days; select_portfolio's
            ranking key at the "Widest gap" pair choice.
        kelly_p (float): The model's chance the trade pays, in (0, 1].
        kelly_fraction (float): The share of the portfolio value Kelly calls for, after the
            size cap; for an add-on, reduced by config.held_pair_fraction to what the whole
            position is missing. The trade may spend less when cash is short. A trade sized
            by compute_trade's share_rule holds that rule's share here instead of Kelly's.
        cost_with_fees_a (float): market_a's leg cost with its fee; trader funds that market's shard from it.
        cost_with_fees_b (float): market_b's leg cost with its fee. Both default to 0.0.
        cash_need_cents (int | None): Most cash the two orders can take, in whole cents; None if built by hand.
        interval_discount (float | None): The k (time-series discount) the spec was sized at:
            the pair's own k (pair_k: the run's k, or with per-category k on, the k the run's
            table gives the pair), in [0, 1]; in model mode the k at which the forecast is
            the model's chance, above 0 with no upper limit; select_portfolio's shrink
            (_spec_at_count) prices the smaller trade at it. None only for a spec built by
            hand without one, which is never shrunk.
        fee_multipliers (tuple[float, float]): The fee multiplier each leg was priced at,
            (market_a's, market_b's) in market order (scanner.leg_fee_multipliers). (1.0, 1.0)
            is the full fee on both.
        expected_monthly_return (float | None): What the trade is expected to earn on the
            money it puts at risk, per 30 days (config.expected_monthly_return, at kelly_p
            and the average prices of the size compute_trade chose); select_portfolio's
            ranking key at the "Highest expected return" pair choice. A trade shrunk later
            to fit the cash keeps it. None only for a spec built by hand without one,
            which that choice never picks.
    """
    pair: CandidatePair
    x: int
    y: int
    total_cost: float
    total_cost_with_fees: float
    min_payoff: float
    profit_ratio: float
    days_to_close: int
    monthly_profit_ratio: float
    kelly_p: float
    kelly_fraction: float
    cost_with_fees_a: float = 0.0
    cost_with_fees_b: float = 0.0
    cash_need_cents: int | None = None
    interval_discount: float | None = None
    fee_multipliers: tuple[float, float] = (1.0, 1.0)
    expected_monthly_return: float | None = None


def _depth_levels(pair: CandidatePair) -> tuple:
    """
    Return the pair's stored book levels, or () if it has none.

    Checked by type, not truthiness: a MagicMock pair's auto-attribute is
    truthy, and a pair without a readable book must be priced on its scalar
    leg prices instead.

    Returns:
        tuple: (price_a, price_b, qty) levels in market order, or ().
    """
    levels = getattr(pair, "depth_levels", None)
    return tuple(levels) if isinstance(levels, (tuple, list)) else ()


def _unwind_levels(pair: CandidatePair) -> tuple | None:
    """
    Return the pair's recorded unwind sellers, or None when no book was read.

    CandidatePair.unwind_levels are the YES asks on the NO leg's market that
    an unwind of the NO leg would buy from (DR-80). Read by type, as
    _depth_levels reads its levels: a MagicMock pair's auto-attribute is not
    a book, so it reads as None (no unwind check), never as sellers.

    Args:
        pair (CandidatePair): The pair being sized.

    Returns:
        tuple | None: (YES ask, contracts) levels, cheapest first; () when
            the book held no sellers; None when the pair carries no book.
    """
    levels = getattr(pair, "unwind_levels", None)
    return tuple(levels) if isinstance(levels, (tuple, list)) else None


def pair_k(pair: CandidatePair, settings: LiveSettings) -> float | None:
    """
    Return the k (the time-series model's discount) a pair is sized at; None when it has none.

    config.pair_interval_discount at the pair's category
    (CandidatePair.category), mid spread (scanner.pair_mid_spread), model
    score (CandidatePair.model_p) and days between its deadlines
    (scanner.known_gap_days): the run's k while per-category k, K by days
    and model mode are off; with per-category k on, the k the run's table gives
    the pair's category in the band of its mid spread; with K by days on, the
    k its table gives those days (None when they cannot be read or are more
    than it covers); in model mode, the k
    at which the forecast equals the pinned model's chance that the pair
    pays (config.model_interval_discount), so the pair is priced at exactly
    that chance. None with per-category k on for a pair with no category or
    no usable mid spread (a live run with it on files each pair's category
    before it is sized: main._with_categories), and in model mode for a pair
    with no score or no usable mid spread. compute_trade reads it once per
    pair, and prices every size it checks, and the spec it returns, at it.

    Args:
        pair (CandidatePair): Supplies category, mid_spread, model_p and the
            days between its deadlines.
        settings (LiveSettings): The run's toggles.

    Returns:
        float | None: The k: in [0, 1] as the run's k (in (0, 1]) or a
            table's cell; in model mode above 0 with no upper limit (a k of
            1 or more is a pair priced at or below its cost at the mid
            prices, which no size fits). None when the run's rule gives the
            pair no k.
    """
    # The one rule for a pair's k, which a live Kelly trim (through
    # config.held_pair_kelly_prob) and the sell warnings read too, so the
    # sizer, the trims and the warnings never read a pair's k differently
    return pair_interval_discount(settings, getattr(pair, "category", None),
                                  pair_mid_spread(pair), model_p=getattr(pair, "model_p", None),
                                  gap_days=known_gap_days(pair))


def _kelly_p(pair: CandidatePair, settings: LiveSettings) -> float | None:
    """
    The pair's chance of profit at its own k; None when it has no k or no forecast.

    _kelly_p_at at the k pair_k gives the pair; see it for the model. Only
    tests call it. A pair that is not time-series has no forecast and is
    refused first, before its k or its mid spread is read, as compute_trade
    refuses it. With per-category k on, a pair the table gives no k has no
    chance of profit here, and in model mode neither has a pair with no
    score: it never falls back to the run's single k or config.py's.

    Args:
        pair (CandidatePair): Supplies pair_type and, for time_series,
            category, mid_spread and model_p.
        settings (LiveSettings): The run's toggles; read for the pair's k.

    Returns:
        float | None: p, the "p" in compute_trade's Kelly formula; None for a
            pair that is not time-series, a time-series pair without a
            usable mid spread, or one the run's rule gives no k (per-category
            k with no category, model mode with no score).
    """
    # The bot trades time-series pairs only: nothing to forecast on
    if pair.pair_type != "time_series":
        return None
    k = pair_k(pair, settings)
    return None if k is None else _kelly_p_at(pair, k)


def _kelly_p_at(pair: CandidatePair, k: float | None) -> float | None:
    """
    The pair's chance of profit: the forecast the Kelly formula sizes on.

    It reads the market's odds, not what an order pays, so it is the same at
    every order size. The prices paid set the cost, the fees and Kelly's b.

    time_series: 1 - k * the mid spread (config.time_series_profit_prob). The
    mid spread is the later market's midpoint minus the earlier one's, a
    midpoint being halfway between a market's YES ask and its YES bid; it is
    the market's chance that the event lands between the two deadlines, the
    trade's one losing outcome given the cumulative-deadline premise (screened
    by wording, DR-67), and the model believes the fraction k of it (at k = 1
    nothing trades on uncrossed books). Enrichment writes it from the tops of
    both books (scanner.pair_mid_spread reads it). A pair without one, or
    with one at or below PRICE_EPSILON, has no forecast: None, and the
    caller must not size the pair, since the model's zero clamp would read it
    as riskless.

    Any other pair type (anything but the exact string "time_series") has no
    forecast: None. The bot trades time-series pairs only, and no sizing step
    hands it one: compute_trade refuses any other type before it sizes
    anything, and select_portfolio before it shrinks a spec (_spec_at_count).

    Args:
        pair (CandidatePair): Supplies pair_type and, for time_series, mid_spread.
        k (float | None): The time-series discount the pair is sized at, in
            [0, 1] (in model mode above 0 with no upper limit: the k at which
            this returns the model's chance, pair_k). None reads config.py's
            TIME_SERIES_INTERVAL_PROB_DISCOUNT (time_series_profit_prob's default);
            no caller passes None: each hands it the pair's own k (pair_k) or the k
            a spec was sized at.

    Returns:
        float | None: The chance of profit, in (0, 1]; None for a pair that is
            not time-series, or a time-series pair without a usable mid spread.
    """
    if pair.pair_type == "time_series":
        # Read by type: None means nothing to forecast on
        spread = pair_mid_spread(pair)
        # Single shared definition of the time-series model — backtester and
        # dashboard call the same helper so the three sizers cannot drift
        return None if spread is None else time_series_profit_prob(spread, k=k)
    # The bot trades time-series pairs only: nothing to forecast on
    return None


class _Sizing(NamedTuple):
    """
    One contract count, priced and checked at its own fill price.

    Attributes:
        n (int): The count this was checked at; 0 when the pair has no book.
        target (int): How many the budget buys at that price, capped at the book's depth.
        price_a (float): market_a's leg price at n, in dollars.
        price_b (float): market_b's leg price at n, in dollars.
        p (float): The chance of profit (_kelly_p_at), the same at every n.
        profit_ratio (float): Win profit over contract cost; for ranking, not sizing.
        kelly_fraction (float): Kelly fraction, or the share rule's share when one was
            handed over, after the size cap; for an add-on, after
            config.held_pair_fraction too.
        budget_dollars (float): What the trade may spend: its share of the portfolio value, at most the cash.
    """
    n: int
    target: int
    price_a: float
    price_b: float
    p: float
    profit_ratio: float
    kelly_fraction: float
    budget_dollars: float


def _reachable_contracts(
    pair: CandidatePair, levels: tuple, price_a: float, price_b: float,
) -> float:
    """
    Contract pairs a V2 fill-or-kill at these leg prices can actually buy.

    Each leg is one FoK limit and only reaches depth at or below its cap. The
    cap comes from the leg's AVERAGE price, which on a multi-level prefix sits
    below the prefix's top level, so the top can be out of reach (TS-08). Caps
    come from scanner.v2_effective_cap, the arithmetic the order body uses —
    never re-derive them here.

    Args:
        pair (CandidatePair): Supplies pair_type and both markets' tick grids.
        levels (tuple): depth_levels — market order, ascending combined price.
        price_a (float): market_a's leg price for the size being tested.
        price_b (float): market_b's leg price, likewise.

    Returns:
        float: Contract pairs resting at or below both caps.
    """
    # leg_sides maps market to side; levels are already in market order
    side_a, side_b = leg_sides(pair.pair_type)
    cap_a = float(v2_effective_cap(f"buy_{side_a}", price_a, pair.market_a))
    cap_b = float(v2_effective_cap(f"buy_{side_b}", price_b, pair.market_b))
    # PRICE_EPSILON: a level exactly on the cap must count (TS-09)
    return sum(
        qty for pa, pb, qty in levels
        if pa <= cap_a + PRICE_EPSILON and pb <= cap_b + PRICE_EPSILON
    )


def _evaluate_size(
    pair: CandidatePair, levels: tuple, n: int, portfolio_value_cents: int,
    settings: LiveSettings, *, k: float, cash_cents: int | None = None,
    refusal_out: dict | None = None,
    share_rule: Callable[[float, float], float] | None = None,
) -> _Sizing | None:
    """
    Price n contract pairs off the book and return how many the budget then buys.

    Every sizing check runs here, at n's own price; the chance of profit p
    (_kelly_p_at, at the k the pair is sized at) is the same at every n.
    With no book, the pair's stored leg prices are used and n is ignored.
    For an add-on (scanner.pair_held), Kelly sizes the whole position: the
    capped fraction becomes config.held_pair_fraction's, what the held pair's
    stake (its worth at today's prices plus the fees paid for it,
    HeldPair.stake_dollars) is missing of that share of the portfolio value.

    A share rule takes the place of Kelly's fraction only once that fraction
    has come out above 0, so it never decides whether to buy. The size cap,
    the held stake, the cash and the book's depth then limit its share as
    they limit Kelly's.

    Args:
        pair (CandidatePair): The pair being sized.
        levels (tuple): The pair's book levels; () means use the stored prices.
        n (int): Contract pairs to price; ignored when levels is empty.
        portfolio_value_cents (int): The value the Kelly share is taken of, in cents.
        settings (LiveSettings): The run's settings (the per-trade cap).
        k (float): Keyword-only, required. The k the pair is sized at, in
            [0, 1] (in model mode above 0 with no upper limit): compute_trade
            reads it once (pair_k: the run's k, with per-category k on the k
            the run's table gives the pair, in model mode the k the model's
            chance gives it) and hands it to every size it checks.
        cash_cents (int | None): Keyword-only. The cash on hand in cents; None means it is all cash.
        refusal_out (dict | None): Keyword-only. When given, its "holds_kelly_share" key is
            set True if an add-on's held pair already holds its Kelly share at this price
            (the refusal compute_trade's log line names); nothing else sets it.
        share_rule (Callable[[float, float], float] | None): Keyword-only. Another rule
            for the pair's share of the portfolio value, as compute_trade was handed it:
            called with p and with what one contract pair costs at n's prices, its fee
            included, in dollars. None keeps Kelly's fraction.

    Returns:
        _Sizing | None: The result, or None if any check fails (such as no edge after fees,
            too little budget or depth, an order that cannot reach n, an unwind of the NO
            leg that could not buy n back within its loss cap, a time-series pair with no
            mid spread, or an add-on whose held pair already holds its Kelly share).
    """
    if levels:
        fills = prefix_fill_prices(levels, n)
        if fills is None:
            # Depth ran out below n — the caller searches smaller sizes
            return None
        price_a, price_b = fills
    else:
        # The two prices the legs actually cost — which two of the pair's four
        # quotes they are comes from leg_prices, the single source of truth
        price_a, price_b = leg_prices(pair)

    # 0 or 1 means a settled market and breaks the fee formula
    if price_b <= 0.0 or price_b >= 1.0 or price_a <= 0.0 or price_a >= 1.0:
        return None

    if levels:
        # A fill-or-kill order only buys depth at or under its own limit
        # (TS-08); if n is out of reach, return None so the search tries less
        if _reachable_contracts(pair, levels, price_a, price_b) < n:
            return None
        # An unwind of the NO leg must be able to buy all n back within its
        # loss cap (DR-80). A larger n pays the same or a higher NO price,
        # which lowers the cap and so the reach, so the counts this check
        # allows are every count up to one size: _solve_marginal_size finds
        # that size first (_largest_unwind_closable) and searches no higher,
        # and this check stays as the backstop for each count it prices. None (no book
        # read) skips it; validate_pair_price always makes it before the
        # orders go out
        unwind = _unwind_levels(pair)
        # Cross-module: scanner's count of the sellers under the loss cap, the
        # one definition validate_pair_price checks the fresh book with
        if unwind is not None and unwind_reach(pair, unwind, price_a, price_b) < n:
            return None

    # Net edge after the continuous fee approximation, each leg at its own
    # market's fee multiplier (market order, as leg_prices)
    mult_a, mult_b = leg_fee_multipliers(pair)
    fee_approx = fee_per_pair_approx(price_a, price_b, multiplier_a=mult_a,
                                     multiplier_b=mult_b)
    net_spread = (1.0 - price_a - price_b) - fee_approx
    if net_spread <= 0:
        return None

    # Reported return on contract cost (ranking + prod log) — not Kelly's b
    profit_ratio = net_spread / (price_a + price_b)

    # The forecast at the k the pair is sized at: the same at every size,
    # since it reads the market's odds (the mid spread), not the prices this
    # size pays
    p = _kelly_p_at(pair, k)
    if p is None:
        # A time-series pair with no mid spread has nothing to forecast on
        return None
    q = 1.0 - p
    # Kelly's b is the payoff per dollar AT RISK, and a losing pair loses its
    # fees too, so the fee is in the denominator (DR-62). Deliberately a
    # different quantity from profit_ratio; do not merge them.
    kelly_b = net_spread / (price_a + price_b + fee_approx)

    # f* > 0 means positive EV under the CONTINUOUS fee approximation. Exact
    # fees can still leave a boundary spec slightly EV-negative at small n:
    # compute_trade checks only that the exact-fee win pays more than
    # nothing, not the expected value at the exact fees.
    kelly_fraction = p - q / kelly_b
    if kelly_fraction <= 0:
        # No positive EV once fees are counted
        return None
    if share_rule is not None:
        # Another rule sets how much the pair gets (the backtest's alone: a
        # live run passes none). It comes after the test above, so a pair with
        # no edge is refused whatever the rule would give it. The cost it is
        # handed counts the fee, which a losing pair loses too
        kelly_fraction = share_rule(p, price_a + price_b + fee_approx)

    # The one cap definition, shared with the backtester and enrichment's bound
    # (compute_trade refuses a pair that is not time-series before it gets here)
    kelly_fraction_capped = min(pair_size_cap(pair.pair_type, settings.size_cap),
                                kelly_fraction)
    held = pair_held(pair)
    if held is not None:
        # An add-on: Kelly sizes the whole position, so this trade takes only
        # what the held pair's stake (its worth at today's prices plus the
        # fees paid for it) is missing of that share of the portfolio value,
        # and never more than a new pair would (the one definition). The
        # budget below then also keeps it within the cash.
        kelly_fraction_capped = held_pair_fraction(
            kelly_fraction_capped, held.stake_dollars, portfolio_value_cents / 100.0)
        if kelly_fraction_capped <= 0:
            # The held pair already holds its Kelly share at this price
            if refusal_out is not None:
                refusal_out["holds_kelly_share"] = True
            return None

    cash = None if cash_cents is None else cash_cents / 100.0
    # The trade's budget: its share of the portfolio value, at most the cash
    budget_dollars = kelly_budget(portfolio_value_cents / 100.0, kelly_fraction_capped, cash)
    # Same budget -> contracts helper the scanner's depth cap uses, so that cap bounds this count
    target = max_affordable_pairs(portfolio_value_cents, price_a + price_b,
                                  kelly_fraction_capped, cash_cents=cash_cents)

    # Respect the order book depth limit set by scanner.enrich_with_orderbook_prices()
    if pair.max_contracts > 0:
        target = min(target, pair.max_contracts)
    if target < 1:
        # Can't afford one contract pair; forcing n=1 would exceed the Kelly budget
        return None

    return _Sizing(
        n=n, target=target, price_a=price_a, price_b=price_b, p=p,
        profit_ratio=profit_ratio, kelly_fraction=kelly_fraction_capped,
        budget_dollars=budget_dollars,
    )


def _largest_unwind_closable(
    pair: CandidatePair, levels: tuple, unwind: tuple, hi: int,
) -> int:
    """
    Largest count up to hi that an unwind of the NO leg could buy back within its loss cap.

    A count n is allowed when the later market's YES asks at or under the
    unwind's loss-cap price, taken at the NO price n itself pays
    (prefix_fill_prices), hold at least n contracts (scanner.unwind_reach,
    DR-80). Along the book's levels neither leg's price falls, so a larger n
    pays the same or a higher NO price, which lowers the cap and the asks
    under it: the allowed counts are every count up to one size. Halving the
    range finds that size. _evaluate_size still checks each count it prices,
    so a hand-built book whose NO prices fall along the levels can only make
    the search land lower, never on a count the unwind could not close.

    Args:
        pair (CandidatePair): A time-series pair (its NO leg's market and price).
        levels (tuple): The pair's book levels (depth_levels), market order.
        unwind (tuple): The later market's YES asks, (price, contracts),
            cheapest first (CandidatePair.unwind_levels).
        hi (int): The largest count to consider (pair.max_contracts).

    Returns:
        int: The largest allowed count, or 0 when not even one contract pair is.
    """
    lo, best = 1, 0
    while lo <= hi:
        mid = (lo + hi) // 2
        # The leg prices mid contract pairs pay; None when the book is too thin
        fills = prefix_fill_prices(levels, mid)
        # Cross-module: scanner's count of the asks under the loss cap at mid's NO price
        if fills is not None and unwind_reach(pair, unwind, *fills) >= mid:
            best, lo = mid, mid + 1
        else:
            hi = mid - 1
    return best


def _halving_search(
    pair: CandidatePair, levels: tuple, lo: int, hi: int, portfolio_value_cents: int,
    settings: LiveSettings, *, k: float, cash_cents: int | None = None,
    share_rule: Callable[[float, float], float] | None = None,
) -> _Sizing | None:
    """
    Halve the range lo..hi toward the largest count _evaluate_size passes and Kelly funds.

    Each count tried that fails a check, or that Kelly would not fund in
    full, sends the search lower; each that passes sends it higher. It can
    land low when a check refuses a band of counts in the middle (the
    fill-or-kill reach check, TS-08, can), but every count it returns has
    been checked.

    Args:
        pair (CandidatePair): The pair being sized.
        levels (tuple): The pair's book levels (not empty).
        lo (int): The smallest count to try, at least 1.
        hi (int): The largest count to try.
        portfolio_value_cents (int): The value the Kelly share is taken of, in cents.
        settings (LiveSettings): The run's settings (the per-trade cap).
        k (float): Keyword-only, required. The k the pair is sized at
            (compute_trade's pair_k), handed to every count it checks.
        cash_cents (int | None): Keyword-only. The cash on hand in cents; None means it is all cash.
        share_rule (Callable[[float, float], float] | None): Keyword-only. Another rule
            for the pair's share of the portfolio value, handed to every count it checks;
            None keeps Kelly's.

    Returns:
        _Sizing | None: The largest checked count it found, or None if none passed.
    """
    best: _Sizing | None = None
    for _ in range(SIZE_SOLVE_MAX_ITERATIONS):
        if lo > hi:
            return best
        mid = (lo + hi) // 2
        sized = _evaluate_size(pair, levels, mid, portfolio_value_cents, settings,
                               k=k, cash_cents=cash_cents, share_rule=share_rule)
        if sized is None or sized.target < mid:
            # Too big: a gate fails at this price, or Kelly won't fund this many
            hi = mid - 1
        else:
            best = sized
            lo = mid + 1
    # Unreachable (bisection closes in ~log2 passes); best is verified, so return it
    logging.warning(
        "Marginal size for %s did not converge in %d passes — using the largest "
        "count verified so far",
        pair_full_name(pair), SIZE_SOLVE_MAX_ITERATIONS,
    )
    return best


def _solve_marginal_size(
    pair: CandidatePair, levels: tuple, portfolio_value_cents: int, settings: LiveSettings,
    *, k: float, cash_cents: int | None = None,
    share_rule: Callable[[float, float], float] | None = None,
) -> _Sizing | None:
    """
    Find the largest contract count whose own fill price still justifies buying it.

    Searches 1 to pair.max_contracts by repeatedly halving the range
    (_halving_search). It can land low, but every count it returns has been
    checked by _evaluate_size, each at the same k. Where it lands depends on
    that range, not only on the checks: with per-category k on, enrichment
    writes max_contracts at the smallest k the run's table holds, so a pair
    whose own k is higher can settle on a different count than in a run
    whose one k is its own, never more than its own k allows
    (config.max_kelly_fraction says why).

    When the pair carries the later market's YES asks (unwind_levels), it
    first finds the largest count an unwind of the NO leg could buy back
    within its loss cap (_largest_unwind_closable, DR-80); no larger count is
    allowed. That count is priced first: if every other check passes there,
    it is the answer, the best count there is. This matters because the
    counts the unwind allows are all the counts up to one size, while the
    fill-or-kill reach check (TS-08) can refuse a band of counts in the
    middle, and halving over a range whose top the unwind refuses can drop
    into that band and settle far lower. When that count fails another check,
    the larger of two halving searches stands: one below it, and the plain
    one over the whole range (whose counts above it the unwind check inside
    _evaluate_size refuses), so the result is never below what the plain
    search alone finds. With no unwind levels only the plain search runs.

    Args:
        pair (CandidatePair): The pair being sized; max_contracts bounds the search.
        levels (tuple): The pair's book levels (not empty).
        portfolio_value_cents (int): The value the Kelly share is taken of, in cents.
        settings (LiveSettings): The run's settings (the per-trade cap).
        k (float): Keyword-only, required. The k the pair is sized at
            (compute_trade's pair_k), handed to every count it checks.
        cash_cents (int | None): Keyword-only. The cash on hand in cents; None means it is all cash.
        share_rule (Callable[[float, float], float] | None): Keyword-only. Another rule
            for the pair's share of the portfolio value, handed to every count it checks;
            None keeps Kelly's.

    Returns:
        _Sizing | None: The largest checked count, or None if no count works.
    """
    unwind = _unwind_levels(pair)
    if unwind is None:
        return _halving_search(pair, levels, 1, pair.max_contracts, portfolio_value_cents,
                               settings, k=k, cash_cents=cash_cents, share_rule=share_rule)
    # No count above what the unwind could buy back is allowed (DR-80)
    clamp = _largest_unwind_closable(pair, levels, unwind, pair.max_contracts)
    if clamp < 1:
        return None
    # The largest allowed count, priced first: if it passes, nothing larger can
    top = _evaluate_size(pair, levels, clamp, portfolio_value_cents, settings,
                         k=k, cash_cents=cash_cents, share_rule=share_rule)
    if top is not None and top.target >= clamp:
        return top
    # Below it, the larger of the search under the clamp and the plain search
    found = [_halving_search(pair, levels, 1, hi, portfolio_value_cents, settings,
                             k=k, cash_cents=cash_cents, share_rule=share_rule)
             for hi in (clamp - 1, pair.max_contracts)]
    found = [sized for sized in found if sized is not None]
    return max(found, key=lambda sized: sized.n) if found else None


def _holds_kelly_share(
    pair: CandidatePair, levels: tuple, portfolio_value_cents: int, settings: LiveSettings,
    *, k: float, cash_cents: int | None,
) -> bool:
    """
    Say whether an add-on is refused because its held pair already holds its Kelly share.

    Prices the smallest size (one contract pair off the book, or the pair's
    stored prices with no book) through _evaluate_size, the one set of
    checks, at the k compute_trade sized the pair at, and reports whether
    config.held_pair_fraction is what refused it there. A book search that
    refuses every size ends on that smallest size, so this names the reason
    it met last. An ordinary pair answers False without pricing anything.

    Args:
        pair (CandidatePair): The pair compute_trade could not size.
        levels (tuple): The pair's book levels; () means use the stored prices.
        portfolio_value_cents (int): The value the Kelly share is taken of, in cents.
        settings (LiveSettings): The run's settings (the per-trade cap).
        k (float): Keyword-only, required. The k compute_trade sized the pair at (pair_k).
        cash_cents (int | None): Keyword-only. The cash on hand in cents, as compute_trade
            got it; None means it is all cash.

    Returns:
        bool: True only for an add-on whose held pair's stake (its worth at today's prices
            plus the fees paid for it) is at least its Kelly share of the portfolio value
            at the smallest size's price.
    """
    if pair_held(pair) is None:
        return False
    refusal: dict = {}
    _evaluate_size(pair, levels, 1 if levels else 0, portfolio_value_cents, settings,
                   k=k, cash_cents=cash_cents, refusal_out=refusal)
    return refusal.get("holds_kelly_share", False)


def _no_k_text(pair: CandidatePair, settings: LiveSettings) -> str:
    """
    Name what a pair's k was looked up at, for the line refusing it.

    compute_trade's refusal of a pair the run's rule gives no k (pair_k)
    names it, for a new pair and for an add-on alike, so the two lines
    never word it differently. compute_trade has already refused a pair
    with no usable mid spread. With per-category k on, the table then had a
    band to read, and only a pair with no category gets no k there: the
    line names the category and the mid spread. With K by days on, the line
    says why the days between the deadlines give no k. In model mode only a pair
    with no score (or a score that is not a usable chance) gets no k: the
    line names the model and says so, in config.pair_k_text's words.

    Args:
        pair (CandidatePair): The pair compute_trade could not size.
        settings (LiveSettings): The run's toggles (model).

    Returns:
        str: E.g. "category none, mid spread 0.300" (a category the pair
            carries is quoted: "category 'Politics', ..."); in model mode
            e.g. "model Logit 1a2b3c4d: no score".
    """
    if settings.model is not None:
        # Cross-module: the one wording of a pair's model score, as a live
        # trim's line words it
        return pair_k_text(settings, getattr(pair, "category", None), pair_mid_spread(pair),
                           model_p=getattr(pair, "model_p", None), gap_days=known_gap_days(pair))
    if settings.k_by_days is not None:
        # Cross-module: the days its k was looked up at, as pair_k counts them
        # in the words a live trim's line uses
        return no_days_group_text(known_gap_days(pair))
    category = getattr(pair, "category", None)
    named = repr(category) if isinstance(category, str) else "none"
    # Read by type, as compute_trade reads it; never None here (see above),
    # but a log line must never raise
    spread = pair_mid_spread(pair)
    spread_text = "none" if spread is None else f"{spread:.3f}"
    return f"category {named}, mid spread {spread_text}"


def _model_p_text(pair: CandidatePair) -> str:
    """
    Name the model's chance a pair was sized at, for a line refusing it; "" with no score.

    In model mode compute_trade sizes a pair at the k at which the forecast
    equals the pinned model's chance that it pays (CandidatePair.model_p).
    The lines that turn down such a pair after its k is read (an add-on
    that already holds its Kelly share, or one no size fits) end with that
    chance, so a run in model mode says what it priced the pair at. With
    model mode off a pair carries no score (config.pair_interval_discount
    refuses one then), so the lines read as they always have.

    Args:
        pair (CandidatePair): The pair compute_trade could not size.

    Returns:
        str: E.g. " at the model's chance p 0.830 (k 1.42 at mid spread
            0.120)" (config.model_chance_text's words): p is the chance the
            forecast prices the pair at (the model's own, within 0.1% and
            99.9%). "" when the pair has no score or no usable mid spread.
    """
    # Cross-module: the chance and the k the one rule gives the pair from its
    # score, in the words a trim's line uses (None for no score, or one that
    # is not a chance, as pair_k read it)
    chance = model_chance_text(getattr(pair, "model_p", None), pair_mid_spread(pair))
    return "" if chance is None else f" at the model's chance {chance}"


def _priced_at_text(pair: CandidatePair, settings: LiveSettings) -> str:
    """
    Name what an add-on that sizes to nothing was priced at, to end its line; "" at the run's one k.

    Args:
        pair (CandidatePair): The pair compute_trade could not size.
        settings (LiveSettings): The run's toggles (k_by_days).

    Returns:
        str: With K by days on, the k and its group of days, e.g. " at k
            0.450 (0-7 days between deadlines: the group's own k)"
            (config.pair_k_text's words), "" when the days give none; in
            model mode the model's chance (_model_p_text); "" otherwise.
    """
    if settings.k_by_days is None:
        return _model_p_text(pair)
    # Cross-module: the pair's k and its group of days, read as pair_k reads the k
    text = pair_k_text(settings, getattr(pair, "category", None), pair_mid_spread(pair),
                       model_p=getattr(pair, "model_p", None), gap_days=known_gap_days(pair))
    return "" if text is None else f" at {text}"


def _log_no_add_on(pair: CandidatePair, settings: LiveSettings, holds_kelly_share: bool, *,
                   portfolio_value_cents: int, level: int = logging.INFO,
                   no_forecast: bool = False, no_k: str | None = None) -> None:
    """
    Log why compute_trade adds nothing to a held pair; an ordinary pair logs nothing.

    An add-on to a held pair (scanner.pair_held) that sizes to nothing gets
    one line (INFO unless the caller passes level), so a run that found a
    held pair and added nothing says why. compute_trade calls this once, at
    the return that refuses the pair; the sizes its search tries on the way
    are never logged. The Kelly-share line names the two parts of the pair's
    stake, its worth at today's prices and the fees paid for it, beside the
    portfolio value. In model mode the Kelly-share and "no size fits" lines
    end with the model's chance the pair was sized at, and with K by days on
    with its k and its group of days (_priced_at_text).

    Args:
        pair (CandidatePair): The pair compute_trade was asked to size.
        settings (LiveSettings): The run's toggles (k_by_days).
        holds_kelly_share (bool): True when the held pair already holds its
            Kelly share (_holds_kelly_share); any other refusal (not
            tradeable, a book no order can reach, fees that eat the budget, no
            profit after exact fees, no cash) is "no size fits this run".
        portfolio_value_cents (int): Keyword-only. The value compute_trade sized on, in
            cents; the Kelly-share line names it.
        level (int): Keyword-only. The line's log level; INFO by default.
        no_forecast (bool): Keyword-only. True when a time-series add-on has
            no usable mid spread, so there is no chance of profit to size it
            on; its line says so instead of "no size fits this run".
        no_k (str | None): Keyword-only. When the run's rule gives a
            time-series add-on no k (pair_k: with per-category k on it has
            no category; with K by days on the table covers no such days; in
            model mode it has no score), what the k was
            looked up at (_no_k_text), which its line names instead of "no
            size fits this run"; None (default) otherwise.
    """
    held = pair_held(pair)
    if held is None:
        return
    if holds_kelly_share:
        logging.log(
            level,
            "Not adding to held pair %s: it already holds its Kelly share "
            "(%g contracts each, worth $%.2f at today's prices, fees paid $%.2f, "
            "portfolio value $%.2f)%s",
            pair_full_name(pair), held.count, held.value_dollars, held.fees_dollars,
            portfolio_value_cents / 100, _priced_at_text(pair, settings),
        )
    elif no_forecast:
        logging.log(level, "Not adding to held pair %s: no forecast (no usable "
                    "mid spread)", pair_full_name(pair))
    elif no_k is not None:
        logging.log(level, "Not adding to held pair %s: no k (%s)",
                    pair_full_name(pair), no_k)
    else:
        logging.log(level, "Not adding to held pair %s: no size fits this run%s",
                    pair_full_name(pair), _priced_at_text(pair, settings))


def _log_no_size(pair: CandidatePair, settings: LiveSettings, *, level: int) -> None:
    """
    Log the k a new pair no size fits was sized at, unless that is the run's one k.

    compute_trade calls this at each return that sizes a pair to nothing
    once its k is read (no count Kelly allows, or none its unwind could buy
    back within the loss cap, fees that eat the budget, nothing the book can
    reach, no profit after the exact fees), right before _log_no_add_on, which gives an add-on its own line. With
    per-category k or K by days on, a new pair refused there gets one line naming its k
    and where that k came from (config.pair_k_text, the words a live Kelly
    trim's line uses too): enrichment reads every book as deep as the
    table's smallest k could buy (config.max_kelly_fraction), so a pair
    whose own k affords nothing passes enrichment and is refused only here.
    In model mode the line names the model, the chance it gives the pair
    and the k that chance is priced at (config.pair_k_text), so a pair the
    model scores at or below its cost says why it was turned down. With
    all three off, a new pair Kelly turns away gets no line.

    Args:
        pair (CandidatePair): The pair compute_trade could not size.
        settings (LiveSettings): The run's toggles (category_k, k_by_days
            and model).
        level (int): Keyword-only, required. The line's log level:
            compute_trade's `info` (DEBUG when quiet).
    """
    # Cross-module: whether the pair adds to a held one, read by type; an
    # add-on says why on its own line (_log_no_add_on)
    if pair_held(pair) is not None:
        return
    # Cross-module: the pair's k and its source, read as pair_k reads the k
    # (in model mode, from the pair's score); None while per-category k, K by
    # days and model mode are off, when no line is logged
    text = pair_k_text(settings, getattr(pair, "category", None), pair_mid_spread(pair),
                       model_p=getattr(pair, "model_p", None), gap_days=known_gap_days(pair))
    if text is not None:
        logging.log(level, "No size fits %s this run at %s", pair_full_name(pair), text)


def _order_cash_cents(pair: CandidatePair, n: int, price_a: float, price_b: float) -> int:
    """
    Return the most cash, in whole cents, a pair's two orders can take.

    Each leg's order may pay up to its limit price (the highest price the order
    will pay) on every contract, plus the exchange fee. Per leg this takes n
    times the higher of the limit and the fill price, plus the largest fee at
    any price between the two, rounded up to the cent as shard funding rounds
    it. So it is never less than what trader asks the shards to hold for these legs.
    The reserve is checked against the account's total cash, not each shard's.

    Args:
        pair (CandidatePair): Supplies which side each leg buys and each market's price grid.
        n (int): Contract pairs; each leg buys n. At least 1.
        price_a (float): market_a's leg price, in dollars.
        price_b (float): market_b's leg price, in dollars.

    Returns:
        int: Whole cents both orders can take together.
    """
    total = 0
    # Each leg: the side it buys, its fill price, its market and that market's
    # fee multiplier, all in market order
    for side, price, market, multiplier in zip(
            leg_sides(pair.pair_type), (price_a, price_b),
            (pair.market_a, pair.market_b), leg_fee_multipliers(pair), strict=True):
        # The leg's limit price, from the same function the order itself uses
        cap = float(v2_effective_cap(f"buy_{side}", price, market))
        low, high = min(cap, price), max(cap, price)
        # The fee at the price between the two nearest 50c, where the fee is largest
        fee = fee_leg_exact(n, min(max(0.5, low), high), multiplier=multiplier)
        # Rounded up to the cent, as shard funding rounds it
        total += leg_cash_cents(n * high + fee)
    return total


def _priced_pair(pair: CandidatePair, n: int, price_a: float, price_b: float) -> CandidatePair:
    """
    Return a copy of a pair with its leg prices set for n contract pairs.

    Anything that later reads the pair's leg prices (the trader's order
    prices, the trade log) gets the price of the n actually sent.
    max_contracts becomes n; the book and the other quotes are kept.

    Args:
        pair (CandidatePair): A pair with a book.
        n (int): The contract pairs the prices are for.
        price_a (float): market_a's leg price at n, in dollars.
        price_b (float): market_b's leg price at n, in dollars.

    Returns:
        CandidatePair: The re-priced copy; the input is unchanged.
    """
    side_a, _side_b = leg_sides(pair.pair_type)
    leg_updates = (
        {"pA": price_a, "nB": price_b} if side_a == "yes"
        else {"nA": price_a, "pB": price_b}
    )
    return dc_replace(pair, max_contracts=n, **leg_updates)


def compute_trade(
    pair: CandidatePair, portfolio_value_cents: int, *, settings: LiveSettings | None = None,
    cash_cents: int | None = None, quiet: bool = False,
    share_rule: Callable[[float, float], float] | None = None,
) -> TradeSpec | None:
    """
    Size a candidate pair into a TradeSpec, or return None if it is not worth trading.

    The bot trades time-series pairs only, and nothing forms any other kind,
    so a pair of another type is refused first, before the settings are
    resolved or anything is priced, with one WARNING (warnings are unchanged
    when quiet) and no add-on line, so an add-on of another type is never
    logged as holding its Kelly share.

    With a book, the count and its price are found together (_solve_marginal_size);
    without one, the pair's stored prices are used. The count is then lowered
    until the cost plus fees fits the trade's budget: its Kelly share of the
    portfolio value, never more than the cash on hand. With a book, a lowered
    count is priced again at its own fill and lowered again until it fits at
    those prices. Fees count as money at risk when sizing. Pass the same value, cash and settings enrichment got, or
    enrichment's depth limit no longer bounds the size.

    A time-series pair's chance of profit is read from its mid spread
    (_kelly_p_at), the same at every size. A time-series pair without a
    usable mid spread (scanner.pair_mid_spread: missing, not a finite number,
    or not above PRICE_EPSILON; on the live path, a pair never priced off its
    order books) is refused with one INFO line (DEBUG when quiet); for an
    add-on that line is its add-on line, naming the missing forecast.

    The pair is sized at its own k (pair_k), read once, after the checks
    above, so a pair refused there keeps its reason: the run's k while
    per-category k, K by days and model mode are off; with per-category k
    on, the k the run's table gives the pair's category in the band of its mid
    spread; with K by days on, the k its table gives the days between the
    pair's deadlines; in model mode (LiveSettings.model), the k at which the forecast
    equals the pinned model's chance that the pair pays
    (CandidatePair.model_p), so the pair is priced at exactly that chance.
    Every size it checks, and the spec it returns
    (TradeSpec.interval_discount, which a later shrink prices at), use that
    k. A pair the run's rule gives no k is refused with one INFO line (DEBUG
    when quiet): with per-category k on, one with no category, "No k for
    <pair> (category none, mid spread 0.300): not sized"; with K by days
    on, one whose days cannot be read or are more than the table covers, "No
    k for <pair> (45 days between its deadlines, more than K by days
    covers): not sized"; in model mode,
    one with no score, or a score that is not a usable chance, "No k for
    <pair> (model Logit 1a2b3c4d: no score): not sized". <pair> is the
    pair's title and its two contracts (scanner.pair_full_name). For an
    add-on that line is its add-on line, "Not adding to held pair <pair>:
    no k (...)". With per-category k, K by days or model mode on, a new pair that has a k
    but no size fits (no count Kelly allows at that k, or none its unwind
    could buy back within the loss cap, fees that eat the budget, nothing
    the book can reach, no profit after the exact fees) is refused with one
    INFO line (DEBUG when quiet) naming its k and where that k came from
    (_log_no_size): "No size fits <pair> this run at k 0.62 ('Politics'
    in band 0.2-0.4: the cell's own k)", or in model mode "... at model
    Logit 1a2b3c4d: p 0.830 (k 1.42 at mid spread 0.120)", so a pair the
    model scores at or below its cost says why it was turned down. With
    all three off, such a pair is refused with no line. With K by days on, the
    line of a trade it sizes ends with the trade's k and its group of days.

    An add-on to a held pair (pair.held, read through scanner.pair_held) is
    sized on its whole position: the capped Kelly fraction becomes
    config.held_pair_fraction's, what the held pair's stake (its worth at
    today's prices plus the fees paid for it) is missing of that share of the
    portfolio value, never more than a new pair would get. When compute_trade
    returns None for an add-on it logs one INFO line saying why (DEBUG when quiet).

    Args:
        pair (CandidatePair): Must be tradeable; max_contracts 0 means no depth limit.
        portfolio_value_cents (int): Cash plus open positions' value, in cents (the cash alone if nothing is held).
        settings (LiveSettings | None): Keyword-only. The run's settings; None reads config.py's (tests only).
        cash_cents (int | None): Keyword-only. The cash on hand in cents; None means it is all cash.
        quiet (bool): Keyword-only. True logs the "Trade computed" and add-on lines at
            DEBUG instead of INFO (the backtest sizes many trades); warnings are unchanged.
        share_rule (Callable[[float, float], float] | None): Keyword-only. For the backtest
            alone: a live run never passes one. Another rule for the pair's share of the
            portfolio value, called with its chance of paying and with what one contract
            pair costs with its fee, in dollars, and returning the share before the size
            cap. A pair Kelly gives nothing is still not bought. The spec's kelly_fraction
            then holds this rule's share after the cap. An add-on's refusal line still
            reads the pair's Kelly share. None sizes by Kelly.

    Returns:
        TradeSpec | None: The sized trade, or None if the pair is not a time-series pair, is
            not tradeable, has no mid spread to forecast on, has no k (per-category k on and
            no category, K by days on and days it does not cover, or model mode on and no
            usable score), no size is worth buying, or
            it is an add-on whose held pair already holds its Kelly share.

    Raises:
        AttributeError/TypeError: If a market's close_time is None (only a hand-built pair can have one).
        ValueError: If settings is None and a config.py setting is invalid.
    """
    # The bot trades time-series pairs only, and nothing forms any other kind:
    # a pair of another type here is a bug, refused before anything else
    # (even an add-on's line, whose reason would be false)
    if pair.pair_type != "time_series":
        # Named by its title, or by its tickers when it has none, without raising
        logging.warning(
            "Pair %s not sized: its type is %r, not a time-series pair, and the bot "
            "trades time-series pairs only", pair_log_name(pair), pair.pair_type)
        return None
    # Resolved once, so every size this call evaluates reads one k and cap
    settings = live_settings() if settings is None else settings
    # The level of this call's INFO lines
    info = logging.DEBUG if quiet else logging.INFO
    if not pair.tradeable:
        _log_no_add_on(pair, settings, holds_kelly_share=False,
                       portfolio_value_cents=portfolio_value_cents, level=info)
        return None
    # scanner.pair_mid_spread reads the forecast's input by type: None when
    # the pair carries no usable one (missing, not a finite number, or not
    # above PRICE_EPSILON)
    if pair_mid_spread(pair) is None:
        # Nothing to forecast on. An add-on says so on its add-on line
        # instead, so every refused pair gets one line
        if pair_held(pair) is None:
            logging.log(info, "No forecast for %s: no usable mid spread — skipping",
                        pair_full_name(pair))
        _log_no_add_on(pair, settings, holds_kelly_share=False,
                       portfolio_value_cents=portfolio_value_cents, level=info,
                       no_forecast=True)
        return None
    # The k this pair is sized at (pair_k): the run's k, with per-category
    # k on the k the run's table gives its category in the band of its mid
    # spread, with K by days on the k of the days between its deadlines,
    # and in model mode the k at which the forecast is the model's
    # chance for it. Read once, after the checks above so a pair they refuse
    # keeps its reason, and handed to every size below and to the spec
    k = pair_k(pair, settings)
    if k is None:
        # Per-category k is on and the table gives the pair no k (it has no
        # category), K by days is on and covers no such days, or model mode is
        # on and the pair has no score: nothing
        # to size it at. An add-on says so on its add-on line instead, so
        # every refused pair gets one line
        if pair_held(pair) is None:
            logging.log(info, "No k for %s (%s): not sized", pair_full_name(pair),
                        _no_k_text(pair, settings))
        _log_no_add_on(pair, settings, holds_kelly_share=False,
                       portfolio_value_cents=portfolio_value_cents, level=info,
                       no_k=_no_k_text(pair, settings))
        return None

    # Book levels from enrichment; () means size on the scalar leg prices
    levels = _depth_levels(pair)

    if levels:
        sized = _solve_marginal_size(pair, levels, portfolio_value_cents, settings,
                                     k=k, cash_cents=cash_cents, share_rule=share_rule)
        if sized is None:
            # With per-category k, K by days or model mode on, a new pair's line
            # names the k no size fits at (in model mode, the model's chance too)
            _log_no_size(pair, settings, level=info)
            # For an add-on, say whether its Kelly share or something else refused it
            _log_no_add_on(pair, settings,
                           _holds_kelly_share(pair, levels, portfolio_value_cents,
                                              settings, k=k, cash_cents=cash_cents),
                           portfolio_value_cents=portfolio_value_cents, level=info)
            return None
        # The size whose OWN fill price justifies it, and that price
        n = sized.n
    else:
        sized = _evaluate_size(pair, levels, 0, portfolio_value_cents, settings,
                               k=k, cash_cents=cash_cents, share_rule=share_rule)
        if sized is None:
            # With per-category k, K by days or model mode on, a new pair's line
            # names the k no size fits at (in model mode, the model's chance too)
            _log_no_size(pair, settings, level=info)
            # For an add-on, say whether its Kelly share or something else refused it
            _log_no_add_on(pair, settings,
                           _holds_kelly_share(pair, levels, portfolio_value_cents,
                                              settings, k=k, cash_cents=cash_cents),
                           portfolio_value_cents=portfolio_value_cents, level=info)
            return None
        # No book (e.g. the bare pair the backtester's Kelly-parity test builds):
        # the single-shot sizing, which must stay unchanged
        n = sized.target

    price_a, price_b = sized.price_a, sized.price_b
    p                = sized.p
    profit_ratio     = sized.profit_ratio
    kelly_fraction_capped = sized.kelly_fraction
    budget_dollars   = sized.budget_dollars

    # Each leg's fee multiplier, in market order (as price_a, price_b)
    mult_a, mult_b = leg_fee_multipliers(pair)
    # The count the current leg prices are the fill for (unused with no book)
    priced_n = n
    while True:
        # budget_dollars covers contracts only; shrink n until the fees fit too
        fee_a = fee_leg_exact(n, price_a, multiplier=mult_a)
        fee_b = fee_leg_exact(n, price_b, multiplier=mult_b)
        while n > 0 and n * (price_a + price_b) + fee_a + fee_b > budget_dollars:
            n -= 1
            fee_a = fee_leg_exact(n, price_a, multiplier=mult_a)
            fee_b = fee_leg_exact(n, price_b, multiplier=mult_b)
        if n < 1:
            # Fees ate the entire Kelly budget — no contract count fits
            _log_no_size(pair, settings, level=info)
            _log_no_add_on(pair, settings, holds_kelly_share=False,
                           portfolio_value_cents=portfolio_value_cents, level=info)
            return None
        if not levels or n == priced_n:
            # The cost at the prices n is actually filled at fits the budget
            break

        # n moved: re-price at the count actually submitted (trader reads this
        # price for the FoK limit, and the pre-execution check for the
        # unwind's reach). profit_ratio and the
        # Kelly fraction stay at pre-shrink values — reporting/ranking only;
        # p is the same at every size.
        fills = prefix_fill_prices(levels, n)
        if fills is not None:
            price_a, price_b = fills
            fee_a = fee_leg_exact(n, price_a, multiplier=mult_a)
            fee_b = fee_leg_exact(n, price_b, multiplier=mult_b)

        # BACKSTOP: the shrink changed n outside _evaluate_size, and a smaller
        # n is not always reachable, so check it again (TS-08). Keep it even if
        # it never fires. Each pass stops or lowers n; if nothing is reachable
        # the pair is dropped.
        while n >= 1:
            reachable = _reachable_contracts(pair, levels, price_a, price_b)
            if reachable >= n:
                break
            n = int(reachable)
            if n < 1:
                break
            fills = prefix_fill_prices(levels, n)
            if fills is None:
                break
            price_a, price_b = fills
            fee_a = fee_leg_exact(n, price_a, multiplier=mult_a)
            fee_b = fee_leg_exact(n, price_b, multiplier=mult_b)
        if n < 1:
            # Nothing the cap can reach
            _log_no_size(pair, settings, level=info)
            _log_no_add_on(pair, settings, holds_kelly_share=False,
                           portfolio_value_cents=portfolio_value_cents, level=info)
            return None
        # A cheaper leg can cost a cent more in exact fee (p(1 - p) grows
        # toward 0.5), so the re-priced cost can overrun the budget again:
        # shrink once more at these prices. n only falls, so this ends.
        priced_n = n

    # Exact-fee win payoff; ceiling rounding can erase it at small n. The
    # tiny tolerance treats float noise above 0 as 0, as _spec_at_count's
    # payoff check does: one pair at 0.01 + 0.97 with a 1-cent fee on each
    # leg wins exactly nothing, which evaluates to 1.7e-17 dollars
    min_payoff = n * (1.0 - price_a - price_b) - fee_a - fee_b
    if min_payoff <= PRICE_EPSILON:
        _log_no_size(pair, settings, level=info)
        _log_no_add_on(pair, settings, holds_kelly_share=False,
                       portfolio_value_cents=portfolio_value_cents, level=info)
        return None

    total_cost = n * (price_a + price_b)
    # Fees are cash out the door at execution — the portfolio budget must cover them
    total_cost_with_fees = total_cost + fee_a + fee_b

    # Per-MARKET costs, for trader.ensure_shard_collateral's per-shard funding
    cost_with_fees_a = n * price_a + fee_a
    cost_with_fees_b = n * price_b + fee_b
    # The most cash the two orders can take; select_portfolio sets this aside
    cash_need_cents = _order_cash_cents(pair, n, price_a, price_b)

    # Days until the LATER close (capital is tied up until both resolve); naive datetimes are treated as UTC
    now = datetime.now(UTC)
    close_a = pair.market_a.close_time
    close_b = pair.market_b.close_time
    if close_a.tzinfo is None:
        close_a = close_a.replace(tzinfo=UTC)
    if close_b.tzinfo is None:
        close_b = close_b.replace(tzinfo=UTC)
    days_to_close = max(1, (max(close_a, close_b) - now).days)
    # 30-day equivalent so short and long trades rank fairly
    monthly_profit_ratio = profit_ratio * 30.0 / days_to_close
    # What the trade is expected to earn on the money it puts at risk, per 30
    # days: the one score a backtest ranks by too, at the chance this trade is
    # sized with, its own average prices and the sizing check's fee estimate
    expected_monthly = expected_monthly_return(
        p, price_a + price_b,
        fee_per_pair_approx(price_a, price_b, multiplier_a=mult_a, multiplier_b=mult_b),
        days_to_close)

    # The side each leg buys (scanner.leg_sides), named beside its price
    side_a, side_b = leg_sides(pair.pair_type)
    # The held pair this trade adds to, if any; the _priced_pair copy below
    # keeps it, so it reaches spec.pair
    held = pair_held(pair)
    # The line names the mid spread p was read from (scanner.pair_mid_spread;
    # never None here, the check above refused that)
    mid_text = f" (mid spread {pair_mid_spread(pair):.3f})"
    logging.log(
        info,
        "Trade computed: %s [%s] | %s(A)@%.2f + %s(B)@%.2f | p=%.2f%s kelly=%.1f%% n=%d "
        "cost=$%.2f profit_ratio=%.2f%% monthly=%.2f%% expected monthly=%.2f%%%s%s%s",
        pair_full_name(pair),
        pair.pair_type,
        side_a.upper(),
        price_a,
        side_b.upper(),
        price_b,
        p,
        mid_text,
        kelly_fraction_capped * 100,
        n,
        total_cost,
        profit_ratio * 100,
        monthly_profit_ratio * 100,
        expected_monthly * 100,
        # Only an add-on's line gains this, so every other line reads as before
        f" | adds to {count_text(held.count)} held" if held is not None else "",
        # Only a pair priced at a reduced fee gains this, so every other line reads as before
        (f" | fee multipliers {mult_a:g}/{mult_b:g}"
         if (mult_a, mult_b) != (1.0, 1.0) else ""),
        # Only with K by days on: the k this trade was sized at and its group of
        # days, in the words a trim's line uses (config.pair_k_text)
        "" if settings.k_by_days is None else " |" + _priced_at_text(pair, settings),
    )
    if levels:
        # Write the solved prices back through leg_sides, so every reader of
        # leg_prices(spec.pair) — trader, prod log — gets the marginal price.
        pair = _priced_pair(pair, n, price_a, price_b)

    return TradeSpec(
        pair=pair,
        x=n,
        y=n,
        total_cost=total_cost,
        total_cost_with_fees=total_cost_with_fees,
        min_payoff=min_payoff,
        profit_ratio=profit_ratio,
        days_to_close=days_to_close,
        monthly_profit_ratio=monthly_profit_ratio,
        kelly_p=p,
        kelly_fraction=kelly_fraction_capped,
        cost_with_fees_a=cost_with_fees_a,
        cost_with_fees_b=cost_with_fees_b,
        cash_need_cents=cash_need_cents,
        # The pair's own k, which p was read at and a shrink (_spec_at_count)
        # re-prices p with
        interval_discount=k,
        fee_multipliers=(mult_a, mult_b),
        expected_monthly_return=expected_monthly,
    )


def _cash_need(spec: TradeSpec) -> int:
    """
    Return the whole cents select_portfolio takes from the cash for one spec.

    Uses the spec's cash_need_cents. A spec built by hand without it falls
    back to its cost with fees, rounded up to the cent both as a whole and
    leg by leg, whichever is more.

    Args:
        spec (TradeSpec): The spec to price.

    Returns:
        int: Whole cents, 0 or more.
    """
    need = spec.cash_need_cents
    # A real int only (Python counts True and False as ints)
    if isinstance(need, int) and not isinstance(need, bool):
        return need
    # Round up as shard funding does, so this never takes less than it asks for
    return max(leg_cash_cents(spec.total_cost_with_fees),
               leg_cash_cents(spec.cost_with_fees_a) + leg_cash_cents(spec.cost_with_fees_b))


def _spec_at_count(spec: TradeSpec, n: int) -> TradeSpec | None:
    """
    Return the same trade at n contract pairs, priced at n's own fill price.

    Costs, fees and the win payoff are worked out again for n; the ranking
    figures (kelly_p, kelly_fraction, the profit ratios, days_to_close) keep
    the spec's values. The Kelly, spread and edge checks are not repeated,
    since buying fewer contracts never raises the price per contract and the
    chance of profit (_kelly_p_at, read from the mid spread at the k the
    spec was sized at, spec.interval_discount: the pair's own k) is the same
    at every size. What can fail at a smaller n is checked: the book must hold n,
    each order must reach n at its own limit price, a win must still pay after
    fees, and the expected profit must stay positive with the real, rounded-up
    fees.

    Args:
        spec (TradeSpec): A spec from compute_trade.
        n (int): The contract pairs wanted. At least 1.

    Returns:
        TradeSpec | None: A new spec at n, or None if a check fails or the spec has no
            interval_discount or no mid spread.
    """
    pair = spec.pair
    k = spec.interval_discount
    if not isinstance(k, (int, float)) or isinstance(k, bool):
        # Without its k, the spec cannot be re-priced
        return None
    levels = _depth_levels(pair)
    if levels:
        # Each leg's average price over the first n contracts of the book
        fills = prefix_fill_prices(levels, n)
        if fills is None:
            # The book holds fewer than n contracts
            return None
        price_a, price_b = fills
        # Each order only buys contracts priced at or under its limit
        if _reachable_contracts(pair, levels, price_a, price_b) < n:
            return None
    else:
        # No book: use the pair's stored leg prices
        price_a, price_b = leg_prices(pair)

    # Each leg's fee, rounded up to the cent, at its own market's fee multiplier
    mult_a, mult_b = leg_fee_multipliers(pair)
    fee_a = fee_leg_exact(n, price_a, multiplier=mult_a)
    fee_b = fee_leg_exact(n, price_b, multiplier=mult_b)
    # Win profit after fees; the tiny tolerance treats float noise above 0 as 0
    min_payoff = n * (1.0 - price_a - price_b) - fee_a - fee_b
    if min_payoff <= PRICE_EPSILON:
        return None
    total_cost = n * (price_a + price_b)
    total_cost_with_fees = total_cost + fee_a + fee_b
    # The chance of profit, the same at every size; None: no mid spread
    p = _kelly_p_at(pair, k)
    if p is None or p * min_payoff <= (1.0 - p) * total_cost_with_fees:
        # Nothing to forecast on, or the expected profit is not positive
        # with the real, rounded-up fees
        return None
    return dc_replace(
        spec,
        pair=_priced_pair(pair, n, price_a, price_b) if levels else pair,
        x=n,
        y=n,
        total_cost=total_cost,
        total_cost_with_fees=total_cost_with_fees,
        min_payoff=min_payoff,
        cost_with_fees_a=n * price_a + fee_a,
        cost_with_fees_b=n * price_b + fee_b,
        cash_need_cents=_order_cash_cents(pair, n, price_a, price_b),
    )


def _shrink_to_cash(spec: TradeSpec, available_cents: int) -> TradeSpec | None:
    """
    Return the largest smaller version of a spec whose orders fit the cash left.

    Tries each count downward from the most the cash could buy at the book's
    cheapest price, and returns the first one that _spec_at_count accepts and
    whose cash need fits. Each count is checked on its own, since a smaller
    count can fail where a larger one passed.

    Args:
        spec (TradeSpec): A spec that needs more cash than is left.
        available_cents (int): The cash left, in whole cents.

    Returns:
        TradeSpec | None: The spec at the largest count below spec.x that fits, or None if none does.
    """
    if spec.x <= 1:
        # Nothing smaller to try
        return None
    levels = _depth_levels(spec.pair)
    # Cheapest price of one contract pair: the book's best level, or the stored prices
    cheapest = (levels[0][0] + levels[0][1]) if levels else sum(leg_prices(spec.pair))
    if cheapest <= 0:
        return None
    # More than this would cost more than the cash even at the cheapest price
    upper = min(spec.x - 1, int((available_cents / 100.0) / cheapest))
    for n in range(upper, 0, -1):
        shrunk = _spec_at_count(spec, n)
        if shrunk is not None and shrunk.cash_need_cents <= available_cents:
            return shrunk
    return None


def select_portfolio(specs: list, cash_cents: int, *, pair_choice: str,
                     held_ladders: frozenset = frozenset()) -> list:
    """
    Pick trades best-first without spending more than the cash.

    The bot trades time-series pairs only, and nothing forms any other kind,
    so a spec whose pair is of another type is refused first, before the
    ranking, with one WARNING each, and claims no ticker, ladder or cash.
    The rest are taken best first, by the run's pair choice: at "Widest gap"
    by profit if it wins, per 30 days (TradeSpec.monthly_profit_ratio); at
    "Highest expected return" by what each is expected to earn on the money
    it puts at risk, per 30 days (TradeSpec.expected_monthly_return, the
    score a backtest ranks by too), where a spec with no score, which only
    one built by hand lacks, is refused like one of another type. Specs that
    score equal keep the order they were handed in (the finder hands over a
    question's pairs widest first). A spec is skipped if it reuses a
    ticker already picked, or if it is on a ladder (one question asked at
    several deadlines) the account holds or this run already picked. Each
    spec takes its cash_need_cents from the cash left; one that no longer
    fits is shrunk to the largest size that does, or skipped if not even one
    contract pair fits, and the walk goes on. The backtester copies the
    ticker and ladder rules; change both together.

    Markets the account holds are kept out upstream (main._run_prod),
    except the markets the run adds to: the two of a held pair, or one lone
    held leg whose partner has paid out. Such an add-on (its pair.held, read
    through scanner.pair_held, is held on the spec's own markets with the
    side bought on each: HeldPair.matches) is blocked only by the ladders of
    specs picked earlier in this run: the held ladders it meets are its own,
    since scanner.held_pairs lets a run add only to markets no other held
    market shares a ladder with. A lone leg's new market is also blocked by
    any other held ladder it meets. A shrunk add-on is still an add-on: it
    keeps its held pair and claims its tickers and ladders like any pick.

    Args:
        specs (list): TradeSpecs from compute_trade.
        cash_cents (int): The cash to spend, in whole cents, all shards together.
        pair_choice (str): Keyword-only, required. The run's LiveSettings.pair_choice, one of
            config.PAIR_CHOICES. It has no default, so a caller that forgets it fails
            rather than ranking by the wrong rule.
        held_ladders (frozenset): Keyword-only. Ladder labels of the markets we hold; empty for none.

    Returns:
        list: The picked specs in ranking order, a shrunk spec in place of the original; may be empty.

    Raises:
        ValueError: If pair_choice is not one of config.PAIR_CHOICES.
    """
    if pair_choice not in PAIR_CHOICES:
        raise ValueError(f"pair_choice must be {' or '.join(map(repr, PAIR_CHOICES))}, "
                         f"got {pair_choice!r}")
    by_expected = pair_choice == PAIR_CHOICE_EXPECTED
    # The bot trades time-series pairs only, and nothing forms any other kind:
    # a spec of another type here is a bug, refused before the ranking so it
    # claims no ticker, ladder or cash
    time_series_specs = []
    for spec in specs:
        if spec.pair.pair_type != "time_series":
            # Named by its title, or by its tickers when it has none, without raising
            logging.warning(
                "Trade on %s not picked for the portfolio: its type is %r, not a "
                "time-series pair, and the bot trades time-series pairs only",
                pair_log_name(spec.pair), spec.pair.pair_type)
            continue
        if by_expected and spec.expected_monthly_return is None:
            # compute_trade scores every trade it returns, so a spec without a
            # score is a bug: it cannot be ranked, and is never guessed at
            logging.warning("Trade on %s not picked for the portfolio: it has no expected "
                            "return to rank it by", pair_full_name(spec.pair))
            continue
        time_series_specs.append(spec)

    # Cash left to spend, in whole cents
    available = cash_cents

    # Best first by the run's pair choice, each return per 30 days (best capital
    # efficiency). Python's sort is stable under reverse=True, so specs with
    # equal returns keep the order they were handed in
    specs_sorted = sorted(
        time_series_specs, reverse=True,
        key=lambda s: s.expected_monthly_return if by_expected else s.monthly_profit_ratio)
    selected = []
    used_tickers: set[str] = set()
    # Ladders we already hold, plus those of the specs picked earlier in this
    # run; an add-on to a held pair is blocked by the picks alone (the held
    # ladders it meets are the ones it adds to)
    used_ladders: set = set(held_ladders)
    picked_ladders: set = set()
    ladder_skips = 0
    shrinks = 0
    for spec in specs_sorted:
        ta = spec.pair.market_a.ticker
        tb = spec.pair.market_b.ticker
        # Skip trades that would re-use a ticker already committed to a higher-priority pair
        if ta in used_tickers or tb in used_tickers:
            continue
        keys = pair_ladder_keys(spec.pair)
        # At most one open time-series trade per ladder; an add-on meets only
        # this run's earlier picks, and only when what it carries is held on
        # the spec's own markets, each bought on its held side
        held = pair_held(spec.pair)
        is_add_on = held is not None and held.matches(
            spec.pair.market_a, spec.pair.market_b, spec.pair.pair_type)
        blocking = picked_ladders if is_add_on else used_ladders
        if is_add_on and held.lone:
            # A lone held leg's new market may meet the leg's own held ladders
            # and no other held one
            blocking = picked_ladders | (set(held_ladders) - held.labels)
        if keys & blocking:
            ladder_skips += 1
            continue
        need = _cash_need(spec)
        if need > available:
            # Too big for the cash left: shrink it, or skip it if nothing fits
            shrunk = _shrink_to_cash(spec, available)
            if shrunk is None:
                continue
            logging.info(
                "Shrunk %s from %d to %d contract pairs to fit the $%.2f of cash left",
                pair_full_name(spec.pair), spec.x, shrunk.x, available / 100,
            )
            spec, need = shrunk, shrunk.cash_need_cents
            shrinks += 1
        selected.append(spec)
        available -= need
        used_tickers.add(ta)
        used_tickers.add(tb)
        used_ladders |= keys
        picked_ladders |= keys
    if ladder_skips:
        logging.info(
            "Time-series trades skipped because the account already holds, or this "
            "run already picked, a trade on the same ladder: %d",
            ladder_skips,
        )
    if shrinks:
        logging.info("Trades shrunk to fit the cash left: %d", shrinks)
    logging.info(
        # Cost with fees at the fill prices, and the cash set aside at the limit prices
        "Portfolio: %d trades selected, total cost $%.2f incl. fees "
        "(up to $%.2f of cash at the orders' limit prices)",
        len(selected),
        sum(s.total_cost_with_fees for s in selected),
        (cash_cents - available) / 100,
    )
    return selected
