"""
File: input_definitions.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    A short definition of every input column the forecasting models read, in
    everyday words, with its formula where the words alone do not say how it
    is worked out. The Models page shows one when the pointer rests on a row
    of the SHAP chart, or on a name in the pop-up with every input column.

Dependencies:
    Imports config (the settings some formulas use) and event_types (what each
    event type is about). model_page.py reads DEFINITIONS. Nothing that
    trades, trains or backtests does.

Notes:
    - The columns are those left after the models' first step
      (model_wrappers.ReshapedInputs, and ContractInputs for a single-contract
      model, whose columns start with own_): the ones it makes, and the ones it
      hands on as pair_features works them out. Change one there and its
      entry here in the same commit.
    - In a formula, ln is the natural logarithm, and A and B are the earlier
      and the later contract. A price is halfway between the cheapest offer
      to sell YES (the ask) and the best offer to buy it (the bid).
"""
from . import config, event_types

_A, _B = "the earlier contract (A)", "the later contract (B)"
# What a column's name ends in -> the time it looks back over, and when that began
_PERIODS = {"1h": ("the last hour", "an hour ago"), "1d": ("the last day", "a day ago"),
            "1w": ("the last 7 days", "7 days ago"), "1m": ("the last 30 days", "30 days ago"),
            "longest": ("the longest time known, up to 30 days", "at its start")}
_LOG = "Counted so that going from 10 to 100 is about as big a step as from 100 to 1,000."
_YES_NO = "1 = yes, 0 = no."
# Kalshi's price records store no offer to buy YES as this much (pair_features' gate_mid)
_CENT = f"{round(100 * (1 - config.PAIR_FEATURE_QUOTE_RANGE[1]))} cent"


def _single_columns() -> dict[str, tuple[str, str]]:
    """
    Define the columns that come neither once per contract nor once per period.

    The pair models' and, under own_ names, those a single-contract model reads
    of its one contract.

    Returns:
        dict[str, tuple[str, str]]: As DEFINITIONS.
    """
    least = config.MODEL_RESHAPE_LEAST_PRICE
    kept = f"kept between {least:.1%} and {1 - least:.1%}"
    pull = config.MODEL_RESHAPE_SCORE_PULL
    return {
        "price_odds": (
            "The chance that the pair pays, going by Kalshi's prices. 0 means 50%, above 0 more. "
            "Stretched near 0% and 100%, where a small move means more.",
            "ln(c ÷ (1 − c)), where c = 1 − (price of B − price of A), a missing bid counting as "
            f"{_CENT}, {kept}"),
        "a_price_odds": (
            f"The price of {_A}: the market's chance that the event happens by the first deadline. "
            "0 means 50%, above 0 more. Stretched near 0% and 100%.",
            f"ln(p ÷ (1 − p)), where p = (YES ask + YES bid) ÷ 2, a missing bid counting as $0, {kept}"),
        "a_no_bid": (f"Whether nobody is offering to buy YES on {_A}. {_YES_NO}", ""),
        "own_price_odds": (
            "The chance that the contract settles YES, going by Kalshi's prices. 0 means 50%, "
            "above 0 more. Stretched near 0% and 100%, where a small move means more.",
            # Its price reads the stored NO ask, 99 cents when nobody bids
            f"ln(p ÷ (1 − p)), where p = (YES ask + YES bid) ÷ 2, a missing bid counting as {_CENT}, "
            f"{kept}"),
        "own_no_bid": (f"Whether nobody is offering to buy YES on the contract. {_YES_NO}", ""),
        "gap_over_pace": (
            "How much bigger the price gap between the two contracts is than if the event were "
            "equally likely on every day left. Above 0: the days between the two deadlines are "
            "priced as unusually likely.",
            "(B − A) − [1 − (1 − A)^(1 + time between the deadlines ÷ time to A's) − A], where A "
            f"and B are the prices, a missing bid counts as {_CENT} in B − A and as $0 in the rest, "
            f"and A's time counts as at least {config.MODEL_RESHAPE_LEAST_HOURS} hours"),
        "gap_days": ("How many days apart the two deadlines are.", ""),
        "b_turnover": (
            f"How much {_B} traded over the last 7 days, next to how many contracts people hold. "
            "Above 0: more were traded than are held.",
            "ln(1 + contracts traded) − ln(1 + contracts held)"),
        "b_pickup": (
            f"Whether trading in {_B} is speeding up. Above 0: more was traded in the last day than "
            "on an average day of the last 7.",
            "ln(1 + traded in the last day) − ln(1 + traded in the last 7 days ÷ 7)"),
        "longest_hours_log": (
            "How far back prices are known: 1 hour, 1 day, 7 days or 30 days. This is the time the "
            "columns ending in _longest look back over. 0 means no earlier price is known.",
            "ln(1 + hours)"),
        "own_longest_hours_log": (
            "How long a time own_price_move_longest looks back over: 1 hour, 1 day, 7 days or 30 "
            "days. 0 means no such move is known, as when nobody is offering to buy the contract "
            "now.",
            "ln(1 + hours)"),
        "category_score": (
            "Whether past pairs in this pair's category beat their prices (paid more often than "
            "the prices said) by more than past pairs in general. Above 0: by more. 0: by the "
            "same, or no record.",
            f"n ÷ (n + {pull}) × (the category's average − the average of all events), where an "
            "event's figure is how often its pairs paid less the chance their prices gave, and n is "
            "the category's number of events"),
        "tag_score": (
            "The same as category_score, for the pair's tags (Kalshi's finer labels inside a "
            "category).",
            f"the average over its tags of n ÷ (n + {pull}) × (the tag's average − the average of "
            "all events)"),
        "own_category_score": (
            "Whether past contracts in this contract's category settled YES more often than their "
            "prices said, by more than past contracts in general. Above 0: by more. 0: by the "
            "same, or no record.",
            f"n ÷ (n + {pull}) × (the category's average − the average of all events), where an "
            "event's figure is how often its contracts settled YES less their average price, and n "
            "is the category's number of events"),
        "own_tag_score": (
            "The same as own_category_score, for the contract's tags (Kalshi's finer labels inside "
            "a category).",
            f"the average over its tags of n ÷ (n + {pull}) × (the tag's average − the average of "
            "all events)"),
        "net_buying_diff_1w": (
            f"Whether buyers leaned more toward YES on {_B} than on {_A} over the last 7 days. "
            "Above 0: more on B.",
            "b_net_buying_1w − a_net_buying_1w"),
        "gap_over_neighbour_pace": (
            "How much bigger the price gap between the two contracts is than the prices around it "
            "suggest: contract A's, and that of the next later deadline (C). Above 0: the days "
            "between the two deadlines are priced as likelier than the days before and after.",
            "(B − A) − (1 − A) × (1 − e^(−pace × days between the deadlines)), where pace is the "
            "average of −ln(1 − A) ÷ (days to A's deadline) and ln((1 − B) ÷ (1 − C)) ÷ (days from "
            f"B's deadline to C's), the second at least 0, and a missing bid counts as {_CENT}"),
        "open_interest_diff_pct": (
            "Which contract people hold more of. Above 0: the later one (B); below 0: the earlier "
            "one (A). 200 means only B is held, −200 only A.",
            "200 × (B − A) ÷ (B + A), where A and B are the contracts held"),
        "open_interest_abs_diff_pct": (
            "How uneven the numbers of contracts people hold are, whichever is larger. 0 means "
            "equal, 200 that only one of the two is held.",
            "200 × |B − A| ÷ (B + A), where A and B are the contracts held"),
    }


def _contract_columns(leg: str, name: str) -> dict[str, tuple[str, str]]:
    """
    Define the columns each of the two contracts has one of, and a single contract's own.

    Args:
        leg (str): "a", "b" or "own", as the columns' names start.
        name (str): The contract, in words.

    Returns:
        dict[str, tuple[str, str]]: As DEFINITIONS.
    """
    told = {
        "width": (
            f"The gap between the cheapest YES for sale and the best offer to buy one, on {name}, "
            "in dollars. A wide gap makes trading costlier.",
            "YES ask − YES bid, a missing bid counting as $0"),
        "hours_left_log": (
            f"How long is left until the deadline of {name}. {_LOG}", "ln(1 + hours left)"),
        "quote_age_log": (f"How old the latest known prices of {name} are. {_LOG}", "ln(1 + hours)"),
        "open_interest_log": (
            f"How much of {name} people hold now, in number of contracts. {_LOG}",
            "ln(1 + contracts held)"),
        "net_buying_1w": (
            f"Whether people were mostly buying YES or NO on {name} over the last 7 days. 1 means "
            "all YES, −1 all NO, 0 even. Empty with fewer than "
            f"{config.PAIR_NET_BUYING_MIN_TRADES} trades.",
            "(YES contracts bought − NO contracts bought) ÷ (the two together)")}
    for end in ("1h", "1d", "1w", "1m"):
        told[f"volume_{end}_log"] = (
            f"How much {name} was traded in {_PERIODS[end][0]}, in number of contracts. {_LOG}",
            "ln(1 + contracts traded)")
    return {f"{leg}_{column}": entry for column, entry in told.items()}


def _period_columns() -> dict[str, tuple[str, str]]:
    """
    Define the columns that look back over a period, one of each for every period.

    Returns:
        dict[str, tuple[str, str]]: As DEFINITIONS.
    """
    least = config.MODEL_RESHAPE_LEAST_PRICE
    kept = f"kept between {least:.1%} and {1 - least:.1%}"
    told = {}
    for end in ("1h", "1d", "1w"):
        period = _PERIODS[end][0]
        told[f"volume_diff_pct_{end}"] = (
            f"Which contract traded more in {period}. Above 0: the later one (B); below 0: the "
            "earlier one (A). 200 means only B traded, −200 only A, 0 equal or neither.",
            "200 × (B − A) ÷ (B + A), where A and B are the contracts traded")
        told[f"volume_abs_diff_pct_{end}"] = (
            f"How uneven trading in the two contracts was in {period}, whichever traded more. "
            "0 means equal or none, 200 that only one traded.",
            "200 × |B − A| ÷ (B + A), where A and B are the contracts traded")
    for end in ("1h", "1d", "1w", "longest"):
        period, then = _PERIODS[end]
        # With no bid now, ReshapedInputs takes A as having had none then either, but for so
        # short a time as an hour it says nothing
        no_bid = ("Empty when nobody is offering to buy A now." if end == "1h" else
                  "When nobody is offering to buy A now, only its asking prices are compared.")
        told[f"a_price_move_{end}"] = (
            f"How far the price of {_A} moved over {period}. Above 0: it rose. A move near 0% or "
            f"100% counts for more. {no_bid}",
            f"ln(p ÷ (1 − p)) now − the same {then}, where p is the price of A, a missing bid "
            f"counting as $0, {kept}")
        told[f"price_move_{end}"] = (
            f"How far the chance that the pair pays, going by Kalshi's prices, moved over {period}. "
            f"Above 0: it rose. A move near 0% or 100% counts for more. {no_bid}",
            f"ln(c ÷ (1 − c)) now − the same {then}, where c = 1 − (price of B − price of A), a "
            f"missing bid counting as $0, {kept}")
        told[f"width_move_{end}"] = (
            f"How much more the gap between buying and selling prices grew on {_B} than on {_A} "
            f"over {period}, in dollars. Below 0: B's grew less. Empty when either had nobody "
            "offering to buy it, now or then.",
            f"(width of B − width of A) now − the same {then}, where width = YES ask − YES bid")
        # A single contract's move is never worked out from another contract's
        told[f"own_price_move_{end}"] = (
            f"How far the price of the contract moved over {period}. Above 0: it rose. A move near "
            "0% or 100% counts for more. Empty when nobody was offering to buy it, now or then.",
            f"ln(p ÷ (1 − p)) now − the same {then}, where p = (YES ask + YES bid) ÷ 2, {kept}")
    return told


def _volatility_columns() -> dict[str, tuple[str, str]]:
    """
    Define the columns that say how much a price jumped from one minute to the next, and those
    that set a shorter period's figure against a longer one's.

    Returns:
        dict[str, tuple[str, str]]: As DEFINITIONS.
    """
    told = {}
    for start, what, price in (
            ("a", f"the price of {_A}", "p is the price of A"),
            ("b", f"the price of {_B}", "p is the price of B"),
            ("spread", "the price gap between the two contracts", "p = price of B − price of A"),
            ("own", "the price of the contract", "p is the price of the contract")):
        for end in config.PAIR_VOLATILITY_WINDOWS:
            told[f"{start}_volatility_{end}"] = (
                f"How much {what} jumped from one minute to the next over {_PERIODS[end][0]}, in "
                "dollars. 0 means no jumps. An offer that comes or goes counts as a jump too, so it "
                "can be high with no trades at all.",
                f"√(the average of (m − the average m)²), where m is each minute's move in p, "
                f"{price}, and a missing bid counts as {_CENT}")
        for shorter, longer in config.PAIR_VOLATILITY_RATIOS:
            told[f"{start}_volatility_pct_{shorter}_of_{longer}"] = (
                f"How much {what} jumped in {_PERIODS[shorter][0]}, as a percent of how much it "
                f"jumped over {_PERIODS[longer][0]}. Above 100: jumpier than usual. Empty when it "
                "never jumped in the longer time.",
                f"100 × {start}_volatility_{shorter} ÷ {start}_volatility_{longer}")
    return told


def _event_columns() -> dict[str, tuple[str, str]]:
    """
    Define the yes-or-no columns that say what the question is about and who decides it.

    Returns:
        dict[str, tuple[str, str]]: As DEFINITIONS, with no formulas.
    """
    rules = "Told from the words of its title by fixed rules."
    # The two lists event_types builds its own, longer meanings from
    return {
        **{name: (f"Whether the question is about {about}. {_YES_NO} {rules}", "")
           for name, about in event_types._TYPE_MEANINGS.items()},
        **{name: (f"Who decides when the event happens. 1 means {who}. 0 means it does not fit, or "
                  f"the rules cannot tell. {rules}", "")
           for name, who in event_types._DECIDER_MEANINGS.items()}}


# Column name -> (what it is, its formula or "" where the words say it all)
DEFINITIONS: dict[str, tuple[str, str]] = {
    **_single_columns(), **_contract_columns("a", _A), **_contract_columns("b", _B),
    **_contract_columns("own", "the contract"), **_period_columns(), **_volatility_columns(),
    **_event_columns()}
