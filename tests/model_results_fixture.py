"""
File: model_results_fixture.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Builds the test models' results: a small, made-up but realistic
    backtester.ModelResults (the models' and the saved live settings'
    results, laid out for the dashboard's Models tab: ModelView and
    ModelResults in kalshi_betting/backtester.py), so a test, or a page
    drawn from that layout, can read one without training a model.
    model_results(saved=..., trained=...) builds it. Every value is fixed
    here (nothing is random), and each call builds new objects, so a test
    may change what it is handed. Within one call, each view has its own
    dicts, but the views of a month hold the very same replays
    (SweepPoint objects), as the layout asks, so a change to a replay
    itself shows in both. It holds:

      - Data through 17 December 2026, trained at 15:20:00 UTC that day.
        Four tested months, September to December 2026 (first_month is
        1 September 2026), each with both row sets ("all" hours and
        "monday", the Monday 9am Pacific checkpoint hour): eight views. With
        "band", "category_k" and "my_rules" each month has a third,
        "my_rules" (the "all" hours the saved rules allow): twelve.
      - Columns: the trained kinds (the four pair ones by default: Logit,
        Random forest, XGBoost and Neural network; a trained single-contract
        kind has a column too), then the saved settings'
        column. `saved` picks the saved settings: "band" (the default:
        "Band 20–80% · k 0.75", the spread band 20% to 80% with tier floors
        off and k 0.75), "category_k" ("Per-category k"), "model" (model
        mode with the XGBoost model, so XGBoost's column is the saved
        settings and there is no column of their own), "my_rules" (the same
        model at Model rules "My rules": it buys only the pairs the saved
        band, 20% to 80%, and closing rule, 7 days, allow) or None (nothing
        saved, no column of their own).
      - The models under the saved settings' own rules (rules_replays): each
        trained kind from each month, on the pairs whose YES-ask gap lies in
        the saved band. With "model" or None there are no rules to keep, so
        it is the reason in words; with nothing trained it is None.
      - Kept settings: with settings saved, a 10% size cap, rebalancing on
        with a 5-cent minimum price movement, until 7 days before maturity
        and a 3-day wait after a trade, and the Sports category excluded;
        with nothing saved, the run's own (config.BUDGET_FRACTION as the
        cap, rebalancing off, config.REBALANCE_MIN_DAYS_SINCE_TRADE days'
        wait, nothing excluded).
      - Twelve pairs a replay can trade (BETS), each two rungs of one
        event's deadline ladder whose later deadline falls by 3 December
        2026 (so the 14-day settlement rule keeps every one), entered on a
        Monday from 7 September to 30 November and settled by 4 December.
        Eight paid $1 a pair (both contracts YES, or both NO) and four paid
        $0 (A NO with B YES). Two are Sports pairs, which the saved
        exclusion drops (trades_excluded counts them). Each column trades
        its own subset at its own sizes (COLUMN_SKIPS, COLUMN_SIZES). The
        saved settings' column skips the two pairs whose YES-ask gap (B's
        YES ask minus A's) is under 20 cents, so with saved="band" every
        trade of its column lies inside its band of 20 to 80 cents. A
        view's replay holds the column's trades entered from the view's
        start on, with a daily equity curve from $1,000 (built by
        backtester._build_equity_curve, every trade valued at its cost
        while open) from the day before the start to 17 December. No pair
        is entered in December, so December's replays hold no trade and
        their curves stay flat at $1,000.
      - Forecast scores for every row and column: in December's "all" view
        (412 rows, 6 events) every range is None (too few events) and
        Neural network's precision is None (no hour it would buy), with a
        recall of 0; December's "monday" view counts no rows (its pairs
        were open only from 1 to 3 December, which holds no Monday), so
        every figure there is None.
      - For each single-contract kind trained (none by default), how often
        its chance for a pair is the most a forecast may be and what it would
        stake there, in each view, month and band of mid spread. No December
        hour is there, and Neural network (single) would stake nothing in
        December. Those kinds also have one more table for each view
        (contract_views): their scores, and those of Kalshi's price, on one
        contract at a time. Such a kind's scores, trades and checks are not
        those of the pair kind whose settings it uses, a month's cap figures
        are not its views', and a column's scores on single contracts are
        not its scores on pairs, so a test sees when a page shows one in
        place of another.
      - The settings picked for each kind's models (picked), the average's
        aside: one entry for each tested month, then the final model's. A
        kind with no settings to pick says so in each.
      - The hourly first-buy check, calibration (ten tenths), the 20
        heaviest input columns (named from pair_features' columns and the
        test pair database's one-hot columns), history (one entry per
        tested month; Neural network's September model was not
        calibrated), the pairs left out of training (all three outcomes,
        each month), final model files named
        <kind>-20261217T152000Z-<first 8 digits of digest>.joblib with
        SHA-256 digests of fixed text, and a reason for each kind left out
        of `trained`. With trained=() nothing is trained: no views, no
        first month, and empty per-kind tables.
      - The Backtest tab's model replays (cap_replays), unless
        cap_replays=False or nothing was trained (then they and
        held_rebalance are None): each trained kind at two size caps
        (CAP_REPLAY_CAPS, 5% and 10%) and the four rebalancing choices
        ("no", "maturity", "1" and "7"), each over the run's own dates from
        3 August 2026 (CAP_REPLAY_START) to 17 December, flat at $1,000
        until its first trade in September. Each trades the kind's pairs
        with nothing excluded (its Sports pairs included) and one pair no
        other replay holds (CAP_ONLY_BETS: an Entertainment pair whose later
        deadline plus 14 days falls after the last day of data), at a size
        set by the cap and the choice. held_rebalance is the kept settings'
        minimum price movement and wait after a trade.
      - The yardstick, whenever something was trained: every forecast
        compared with Kalshi's price on all the test hours and, unless
        nothing is saved, on 180 purchases, 24 of them in the test's first
        live run hour. December's k is 1, as if none of its training pairs
        had lost.

Dependencies:
    Imports kalshi_betting.backtester (BacktestTrade, SweepPoint,
    ModelView, ContractView, ModelPick, ModelResults and
    _build_equity_curve, the one definition of
    a daily equity curve), config (the model constants, the run's own
    settings, the fee, a pair's mid spread and the payout per contract),
    pair_features (the
    pair database's input column names) and tests/pair_data_fixture.py
    (its one-hot column names). tests/test_model_results.py imports it.

Notes:
    The forecast scores, counts and calibration figures are made up to
    look like a real run's; they are not worked out from the trades or
    from a database. The trades are consistent with themselves: each fee
    is config.fee_leg_exact at the full fee (a multiplier of 1.0) on each
    leg, each profit follows from the prices and the outcome, and each
    trade's balance_at_entry is its replay's portfolio value at the end of
    the day before it entered. Every replay records the run's k, 0.75
    (SweepPoint.k). Each trade records the k it was priced at
    (interval_discount): a band column's 0.75, a per-category k column's
    the k of the pair's category (CATEGORY_KS) and a model column's the k
    that turns the pair's mid spread into that column's made-up forecast
    (forecast and model_k: the pair's cost plus the kind's edge in
    MODEL_EDGES, and (1 - forecast) / mid spread). Every trade's forecast,
    1 - k x mid spread, beats its cost plus fee per pair, so Kelly would
    buy it.
"""
import hashlib
import itertools
import math
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta

from kalshi_betting import backtester, config, pair_features

from . import pair_data_fixture

# The last day of data, when the training ran, and the day the saved settings were read
DATA_THROUGH = date(2026, 12, 17)
TRAINED_AT = datetime(2026, 12, 17, 15, 20, tzinfo=UTC)
SAVED_READ_ON = date(2026, 12, 17)
# The four tested months: each view's From month (ModelView.start)
MONTHS = (date(2026, 9, 1), date(2026, 10, 1), date(2026, 11, 1), date(2026, 12, 1))
# Each replay's starting portfolio value, in dollars
START_BALANCE = 1_000.0
# The saved settings' column names, and the kind the "model" choice trades
BAND_NAME = "Band 20–80% · k 0.75"
CATEGORY_K_NAME = "Per-category k"
SAVED_MODEL_KIND = "xgboost"
# The choices of `saved`
SAVED_CHOICES = ("band", "category_k", "model", "my_rules", None)
# The band and closing rule a model at "My rules" keeps, by the saved choice
OWN_RULES = {"band": ((0.2, 0.8), 7), "category_k": ((0.0, 1.0), None),
             "my_rules": ((0.2, 0.8), 7)}
# The Kalshi category the saved settings exclude
EXCLUDED_CATEGORY = "Sports"
# The run's single k, which every replay records (SweepPoint.k)
RUN_K = 0.75


@dataclass(frozen=True)
class Bet:
    """
    One pair a replay can trade: two rungs of one event's deadline ladder, and how it went.

    Attributes:
        event (str): The event's ticker, shared by both contracts.
        question (str): Both titles' words before their deadline.
        deadline_a (date): The deadline contract A's wording states (the earlier).
        deadline_b (date): The deadline contract B's wording states (the later).
        category (str): The pair's Kalshi category.
        entry (date): The Monday it was bought.
        close_a (date): The day contract A's market closed.
        settled_a (date): The day contract A settled.
        close_b (date): The day contract B's market closed.
        settled_b (date): The day contract B settled.
        yes_ask_a (float): A's YES ask at entry, in dollars: the price of
            its leg (YES on A).
        no_ask_a (float): A's NO ask at entry, in dollars.
        yes_ask_b (float): B's YES ask at entry, in dollars.
        no_ask_b (float): B's NO ask at entry, in dollars: the price of its
            leg (NO on B).
        outcome_a (str): How A settled, "yes" or "no".
        outcome_b (str): How B settled, "yes" or "no".
        contracts (int): The contracts bought on each leg at a column size of 1.
    """
    event: str
    question: str
    deadline_a: date
    deadline_b: date
    category: str
    entry: date
    close_a: date
    settled_a: date
    close_b: date
    settled_b: date
    yes_ask_a: float
    no_ask_a: float
    yes_ask_b: float
    no_ask_b: float
    outcome_a: str
    outcome_b: str
    contracts: int


def _bet(event, question, deadlines, category, entry, closes, quotes, outcomes, contracts):
    """
    Build one Bet from its parts, each date written "YYYY-MM-DD".

    Args:
        event (str): The event's ticker.
        question (str): The titles' words before their deadline.
        deadlines (tuple[str, str]): A's and B's stated deadlines.
        category (str): The Kalshi category.
        entry (str): The Monday it was bought.
        closes (tuple[str, str, str, str]): A's close and settlement days,
            then B's.
        quotes (tuple[float, float, float, float]): A's YES and NO asks,
            then B's, in dollars.
        outcomes (tuple[str, str]): How A and B settled.
        contracts (int): The contracts on each leg at a column size of 1.

    Returns:
        Bet: The pair.
    """
    day = date.fromisoformat
    return Bet(event, question, day(deadlines[0]), day(deadlines[1]), category, day(entry),
               *(day(d) for d in closes), *quotes, *outcomes, contracts)


# The twelve pairs, in the order they were entered. Every YES-ask gap (B's YES
# ask minus A's) but two lies inside the saved band of 20 to 80 cents; the
# two under it, KXBTC150 (9 cents) and KXFARMBILL (13 cents), are the ones the
# saved settings' column does not trade
BETS = (
    _bet("KXBTC150-26", "Will Bitcoin reach $150,000", ("2026-09-30", "2026-10-31"), "Crypto",
         "2026-09-07", ("2026-09-30", "2026-10-01", "2026-10-31", "2026-11-01"),
         (0.06, 0.95, 0.15, 0.86), ("no", "no"), 40),
    _bet("KXFEDCUT-26", "Will the Fed cut rates", ("2026-09-30", "2026-10-31"), "Economics",
         "2026-09-14", ("2026-09-30", "2026-10-01", "2026-10-28", "2026-10-28"),
         (0.08, 0.93, 0.62, 0.40), ("no", "yes"), 25),
    _bet("KXSHUTDOWN-26", "Will the federal government shut down",
         ("2026-10-15", "2026-10-31"), "Politics",
         "2026-09-21", ("2026-10-01", "2026-10-01", "2026-10-01", "2026-10-01"),
         (0.55, 0.46, 0.77, 0.24), ("yes", "yes"), 60),
    _bet("KXBILLSCLINCH-26", "Will the Bills clinch a playoff spot",
         ("2026-11-16", "2026-11-30"), "Sports",
         "2026-10-05", ("2026-11-16", "2026-11-17", "2026-11-30", "2026-12-01"),
         (0.10, 0.91, 0.32, 0.69), ("no", "no"), 30),
    _bet("KXETH6000-26", "Will Ethereum reach $6,000", ("2026-10-31", "2026-11-30"), "Crypto",
         "2026-10-12", ("2026-10-31", "2026-11-01", "2026-11-12", "2026-11-12"),
         (0.07, 0.94, 0.29, 0.72), ("no", "yes"), 35),
    _bet("KXSTARSHIPORBIT-26", "Will Starship reach orbit", ("2026-10-31", "2026-11-30"),
         "Science and Technology",
         "2026-10-19", ("2026-10-24", "2026-10-24", "2026-10-24", "2026-10-24"),
         (0.40, 0.61, 0.63, 0.38), ("yes", "yes"), 50),
    _bet("KXFARMBILL-26", "Will Congress pass a farm bill", ("2026-11-15", "2026-12-01"),
         "Politics",
         "2026-10-26", ("2026-11-15", "2026-11-16", "2026-12-01", "2026-12-02"),
         (0.12, 0.89, 0.25, 0.76), ("no", "no"), 45),
    _bet("KXGASUNDER3-26", "Will the US average gas price fall below $3",
         ("2026-11-15", "2026-11-30"), "Economics",
         "2026-11-02", ("2026-11-09", "2026-11-09", "2026-11-09", "2026-11-09"),
         (0.45, 0.56, 0.67, 0.34), ("yes", "yes"), 55),
    _bet("KXGIANTSCOACH-26", "Will the Giants fire their head coach",
         ("2026-11-22", "2026-12-01"), "Sports",
         "2026-11-09", ("2026-11-22", "2026-11-23", "2026-11-27", "2026-11-27"),
         (0.20, 0.81, 0.43, 0.58), ("no", "yes"), 20),
    _bet("KXSOL400-26", "Will Solana reach $400", ("2026-11-20", "2026-11-30"), "Crypto",
         "2026-11-16", ("2026-11-20", "2026-11-21", "2026-11-30", "2026-12-01"),
         (0.05, 0.96, 0.27, 0.74), ("no", "no"), 60),
    _bet("KXFOLDIPHONE-26", "Will Apple announce a foldable iPhone",
         ("2026-11-27", "2026-12-03"), "Companies",
         "2026-11-23", ("2026-11-27", "2026-11-28", "2026-12-02", "2026-12-02"),
         (0.10, 0.91, 0.34, 0.67), ("no", "yes"), 30),
    _bet("KXCHISNOW-26", "Will Chicago get an inch of snow", ("2026-11-30", "2026-12-03"),
         "Climate and Weather",
         "2026-11-30", ("2026-11-30", "2026-12-01", "2026-12-03", "2026-12-04"),
         (0.20, 0.81, 0.42, 0.59), ("no", "no"), 65),
)

# Which of BETS (by position) each column does not trade, and the size it
# trades the rest at (contracts = round(Bet.contracts x size)); "saved" is
# the saved settings' own column, which skips the two pairs under its band
COLUMN_SKIPS = {"logit": {2, 7}, "random_forest": {4, 10}, "xgboost": {1, 8},
                "neural_network": {5, 9, 11}, "saved": {0, 6}, "equal_average": {4, 10},
                "contract_logit": {2, 7, 9}, "contract_random_forest": {4},
                "contract_xgboost": {1, 4, 8}, "contract_neural_network": {5, 11}}
COLUMN_SIZES = {"logit": 1.0, "random_forest": 1.3, "xgboost": 1.6, "neural_network": 0.7,
                "saved": 1.0, "equal_average": 1.1, "contract_logit": 0.9,
                "contract_random_forest": 1.2, "contract_xgboost": 1.5,
                "contract_neural_network": 0.8}
# Each model column's made-up forecast of a pair: the pair's cost (A's YES
# ask plus B's NO ask) plus this edge, in dollars, which beats the cost plus
# the fee per pair of every bet, so the model would buy each one
MODEL_EDGES = {"logit": 0.04, "random_forest": 0.05, "xgboost": 0.06, "neural_network": 0.045,
               "equal_average": 0.05, "contract_logit": 0.042, "contract_random_forest": 0.052,
               "contract_xgboost": 0.062, "contract_neural_network": 0.047}
# The per-category k column's k for each category
CATEGORY_KS = {"Crypto": 0.8, "Economics": 0.7, "Politics": 0.75, "Sports": 0.75,
               "Science and Technology": 0.7, "Companies": 0.7, "Climate and Weather": 0.8}
# The Backtest tab's model replays (ModelResults.cap_replays): the size caps
# they run at, the run's start date (every replay's first day, before the
# first tested month, so each curve is flat until then) and each rebalancing
# choice's size, as a share of the column's own (COLUMN_SIZES)
CAP_REPLAY_CAPS = (0.05, 0.1)
CAP_REPLAY_START = date(2026, 8, 3)
CAP_REPLAY_CHOICE_SIZES = {"no": 1.0, "maturity": 1.2, "1": 1.15, "7": 1.1}
# A pair only the Backtest tab's model replays trade: its Entertainment
# category no other replay holds, and its later deadline plus 14 days
# (24 December) falls after the last day of data, so the 14-day settlement
# rule sets it aside from the Models tab's replays
CAP_ONLY_BETS = (
    _bet("KXBOXOFFICE-26", "Will a film open to $100 million", ("2026-11-30", "2026-12-10"),
         "Entertainment",
         "2026-11-23", ("2026-11-29", "2026-11-29", "2026-11-29", "2026-11-29"),
         (0.30, 0.71, 0.52, 0.49), ("yes", "yes"), 40),
)
# The 18 input columns of pair_features' own that the importance lists name
# (two one-hot columns of the test pair database make 20)
_IMPORTANT_COLUMNS = (
    "mid_spread", "gate_mid_spread", "b_hours_to_deadline", "a_hours_to_deadline",
    "break_even", "cost", "ask_spread", "bid_spread", "b_yes_bid", "a_yes_ask", "gap_days",
    "mid_spread_chg_1d", "b_mid_chg_1w", "a_volume_1d", "b_open_interest", "a_quote_age_h",
    "ladder", "fee")
_IMPORTANT_ONEHOTS = ("a_cat_crypto", "a_tag_btc")


def _ticker(bet: Bet, deadline: date) -> str:
    """
    Name one of a bet's contracts: its event ticker and its deadline.

    Args:
        bet (Bet): The pair.
        deadline (date): The contract's stated deadline.

    Returns:
        str: e.g. "KXBTC150-26-SEP30".
    """
    return f"{bet.event}-{deadline.strftime('%b').upper()}{deadline.day:02d}"


def _title(bet: Bet, deadline: date) -> str:
    """
    Title one of a bet's contracts: its question and its deadline.

    Args:
        bet (Bet): The pair.
        deadline (date): The contract's stated deadline.

    Returns:
        str: e.g. "Will Bitcoin reach $150,000 by Sep 30, 2026?".
    """
    return f"{bet.question} by {deadline.strftime('%b')} {deadline.day}, {deadline.year}?"


def forecast(bet: Bet, kind: str) -> float:
    """
    One model column's made-up forecast that a bet pays: its cost plus the kind's edge.

    Args:
        bet (Bet): The pair.
        kind (str): The model kind.

    Returns:
        float: The chance the pair pays, from 0 to 1, rounded to 4 decimals.
    """
    return round(bet.yes_ask_a + bet.no_ask_b + MODEL_EDGES[kind], 4)


def model_k(bet: Bet, kind: str) -> float:
    """
    The k a model column's trade of a bet carries: the one that turns its mid spread into the forecast.

    A model column prices each pair at its forecast p, so its trade records
    the k with 1 - k x mid spread = p: (1 - p) / mid spread, with no upper
    limit.

    Args:
        bet (Bet): The pair.
        kind (str): The model kind.

    Returns:
        float: The k, above 0.
    """
    # The pair's mid spread from its four asks, as the backtest's Kelly gate reads it
    mid = config.time_series_mid_spread(bet.yes_ask_a, bet.no_ask_a, bet.yes_ask_b, bet.no_ask_b)
    return (1.0 - forecast(bet, kind)) / mid


def _trade(bet: Bet, size: float, *, kalshi_category: str | None,
           interval_discount: float | None) -> backtester.BacktestTrade:
    """
    Record one bought pair as the backtest records a trade, valued at its cost while open.

    Its balance_at_entry and kelly_fraction are placeholders here, at
    START_BALANCE; _replay sets both from the replay's curve.

    Args:
        bet (Bet): The pair.
        size (float): The column's size: the contracts are Bet.contracts
            times it, rounded, at least 1.
        kalshi_category (str | None): The category the trade records
            (only the per-category k column's trades carry one).
        interval_discount (float | None): The k the trade records.

    Returns:
        backtester.BacktestTrade: The trade.
    """
    n = max(1, round(bet.contracts * size))
    price_a, price_b = bet.yes_ask_a, bet.no_ask_b
    total_cost = n * (price_a + price_b)
    # Each leg's exact fee at the full fee, as a backtest charges it
    fees = (config.fee_leg_exact(n, price_a, multiplier=1.0)
            + config.fee_leg_exact(n, price_b, multiplier=1.0))
    # YES on A and NO on B: a pair pays $1 unless A settled NO and B YES
    lost = (bet.outcome_a, bet.outcome_b) == ("no", "yes")
    actual_payoff = 0.0 if lost else n * config.CONTRACT_PAYOUT_DOLLARS
    expected_payoff = n * config.CONTRACT_PAYOUT_DOLLARS - total_cost - fees
    profit = actual_payoff - total_cost - fees
    exit_date = max(bet.settled_a, bet.settled_b)
    holding_days = (exit_date - bet.entry).days
    profit_ratio = profit / (total_cost + fees)
    # The backtest's own record of a trade, which a replay's trades list holds
    return backtester.BacktestTrade(
        pair_type="time_series", ticker_a=_ticker(bet, bet.deadline_a),
        ticker_b=_ticker(bet, bet.deadline_b), title_a=_title(bet, bet.deadline_a),
        title_b=_title(bet, bet.deadline_b), category=bet.category, entry_date=bet.entry,
        exit_date=exit_date, entry_pA=bet.yes_ask_a, entry_pB=bet.yes_ask_b,
        entry_nA=bet.no_ask_a, entry_nB=bet.no_ask_b, n=n, total_cost=total_cost, fees=fees,
        outcome_a=bet.outcome_a, outcome_b=bet.outcome_b, actual_payoff=actual_payoff,
        profit=profit, profit_ratio=profit_ratio,
        monthly_profit_ratio=profit_ratio * 30 / holding_days,
        kelly_fraction=round(total_cost / START_BALANCE, 4), expected_payoff=expected_payoff,
        slippage=profit - expected_payoff, holding_days=holding_days,
        balance_at_entry=START_BALANCE,
        deadline_gap_days=(bet.deadline_b - bet.deadline_a).days, event_ticker=bet.event,
        same_event_ladder=True,
        subtitle_a=f"By {bet.deadline_a.strftime('%b')} {bet.deadline_a.day}",
        subtitle_b=f"By {bet.deadline_b.strftime('%b')} {bet.deadline_b.day}",
        close_date_a=bet.close_a, close_date_b=bet.close_b, settled_date_a=bet.settled_a,
        settled_date_b=bet.settled_b,
        settled_ts=datetime(exit_date.year, exit_date.month, exit_date.day, 20,
                            tzinfo=UTC).timestamp(),
        fill_price_a=price_a, fill_price_b=price_b, kalshi_category=kalshi_category,
        interval_discount=interval_discount)


def _replay(column: str, start: date, kept: dict, saved: str | None,
            own_band: tuple[float, float] | None = None
            ) -> tuple[backtester.SweepPoint, int]:
    """
    Build one column's replay from a From month's first day, the saved exclusions applied.

    Args:
        column (str): A model kind, or "saved" for the saved settings' column.
        start (date): The From month's first day.
        kept (dict): The kept settings (ModelResults.kept_settings).
        saved (str | None): The saved choice, which sets the saved column's
            band, k and category k.
        own_band (tuple[float, float] | None): For a model under the saved
            settings' own rules, the YES-ask gaps it may buy at; None
            (default) for all pairs.

    Returns:
        tuple[backtester.SweepPoint, int]: The replay, and how many trades
            the exclusions dropped from it.
    """
    bets = [bet for number, bet in enumerate(BETS)
            if number not in COLUMN_SKIPS[column] and bet.entry >= start
            and (own_band is None
                 or own_band[0] <= round(bet.yes_ask_b - bet.yes_ask_a, 4) <= own_band[1])]
    kept_bets = [bet for bet in bets if bet.category not in kept["exclude_categories"]]
    per_category = column == "saved" and saved == "category_k"
    trades = []
    for bet in kept_bets:
        if per_category:
            k_of_trade = CATEGORY_KS[bet.category]
        elif column == "saved":
            k_of_trade = RUN_K
        else:
            k_of_trade = model_k(bet, column)
        trades.append(_trade(bet, COLUMN_SIZES[column],
                             kalshi_category=bet.category if per_category else None,
                             interval_discount=k_of_trade))
    # The one definition of a daily equity curve, run to the last day of data
    curve = backtester._build_equity_curve(trades, start, START_BALANCE, end_date=DATA_THROUGH)
    value_on = dict(zip(curve["date"], curve["portfolio_value"], strict=True))
    trades = [replace(t, balance_at_entry=value_on[t.entry_date - timedelta(days=1)],
                      kelly_fraction=round(
                          t.total_cost / value_on[t.entry_date - timedelta(days=1)], 4))
              for t in trades]
    rebalance = kept["rebalance"]
    band = own_band or (
        (0.2, 0.8) if column == "saved" and saved == "band" else (0.0, 1.0))
    digest = (hashlib.sha256(b"model_results_fixture per-category k table").hexdigest()
              if per_category else None)
    # The backtest's own record of one simulated run, which a view's replays hold
    point = backtester.SweepPoint(
        k=RUN_K, trades=trades, equity_df=curve, spread_band=band, population="all",
        tier_floors=False, size_cap=kept["size_cap"], add_to_held=rebalance,
        trim_to_kelly=rebalance, min_move=kept["min_price_move"],
        moves=() if rebalance else None,
        rebalance_min_days_to_maturity=kept["rebalance_min_days_to_maturity"],
        rebalance_days_left=() if rebalance else None,
        rebalance_wait_days=kept["rebalance_wait_days"] if rebalance else None,
        rebalance_waits=() if rebalance else None, daily_rebalance=rebalance,
        category_k_digest=digest)
    return point, len(bets) - len(kept_bets)


def _rules_replays(trained: tuple[str, ...], saved: str | None, kept: dict
                   ) -> backtester.ModelRulesReplays | str | None:
    """
    Build every trained kind's replay under the saved settings' own rules, or say why there is none.

    Args:
        trained (tuple[str, ...]): The trained kinds, in config.MODEL_FILE_KINDS order.
        saved (str | None): The saved choice.
        kept (dict): The kept settings.

    Returns:
        backtester.ModelRulesReplays | str | None: ModelResults.rules_replays.
    """
    if not trained:
        return None
    if saved not in OWN_RULES:
        return "nothing is saved" if saved is None else "the saved model buys from all pairs"
    band, close = OWN_RULES[saved]
    built = {start: {config.MODEL_NAMES[kind]: _replay(kind, start, kept, saved, band)
                     for kind in trained} for start in MONTHS}
    # The layout's own record of these replays, by From month and column
    return backtester.ModelRulesReplays(
        spread_band=band, buy_min_days_to_close=close, tier_floors_dropped=False,
        replays={start: {name: point for name, (point, _) in row.items()}
                 for start, row in built.items()},
        trades_excluded={start: {name: count for name, (_, count) in row.items()}
                         for start, row in built.items()})


def _cap_replay(kind: str, cap: float, choice: tuple[str, bool, int | None], kept: dict
               ) -> backtester.SweepPoint:
    """
    Build one Backtest tab model replay: one kind at one size cap and rebalancing choice.

    It trades the kind's pairs (BETS less COLUMN_SKIPS, and CAP_ONLY_BETS)
    with nothing excluded, at the kind's size scaled by cap / 0.1 and the
    choice's size, each priced at the kind's forecast, with a daily equity
    curve from $1,000 from the day before CAP_REPLAY_START to the last day
    of data (flat until the first trade, in September).

    Args:
        kind (str): The model kind.
        cap (float): The size cap, one of CAP_REPLAY_CAPS.
        choice (tuple[str, bool, int | None]): (key, rebalance, until), one
            of backtester._rebalance_choices().
        kept (dict): The kept settings, whose minimum price movement and wait
            the rebalancing choices hold.

    Returns:
        backtester.SweepPoint: The replay.
    """
    key, rebalance, until = choice
    bets = [bet for number, bet in enumerate(BETS) if number not in COLUMN_SKIPS[kind]]
    size = COLUMN_SIZES[kind] * (cap / 0.1) * CAP_REPLAY_CHOICE_SIZES[key]
    trades = [_trade(bet, size, kalshi_category=None, interval_discount=model_k(bet, kind))
              for bet in sorted((*bets, *CAP_ONLY_BETS), key=lambda bet: bet.entry)]
    # The one definition of a daily equity curve, over the run's own dates
    curve = backtester._build_equity_curve(trades, CAP_REPLAY_START, START_BALANCE,
                                           end_date=DATA_THROUGH)
    value_on = dict(zip(curve["date"], curve["portfolio_value"], strict=True))
    trades = [replace(t, balance_at_entry=value_on[t.entry_date - timedelta(days=1)],
                      kelly_fraction=round(
                          t.total_cost / value_on[t.entry_date - timedelta(days=1)], 4))
              for t in trades]
    # The backtest's own record of one simulated run, as a model replay stamps it
    return backtester.SweepPoint(
        k=RUN_K, trades=trades, equity_df=curve, spread_band=(0.0, 1.0), population="all",
        tier_floors=False, size_cap=cap, add_to_held=rebalance, trim_to_kelly=rebalance,
        min_move=kept["min_price_move"] if rebalance else None,
        moves=() if rebalance else None, rebalance_min_days_to_maturity=until,
        rebalance_days_left=() if rebalance else None,
        # A walk is handed the saved settings' wait; with nothing saved it is
        # handed none and reads the run's own, the wait held
        rebalance_wait_days=(kept["rebalance_wait_days"]
                             if rebalance and kept["source"] != "the run's own" else None),
        rebalance_waits=() if rebalance else None, daily_rebalance=True)


def _cap_replays(trained: tuple[str, ...], kept: dict
                 ) -> dict[tuple[str, float, str], backtester.SweepPoint]:
    """
    Build every trained kind's Backtest tab model replays, at each cap and rebalancing choice.

    Args:
        trained (tuple[str, ...]): The trained kinds, in config.MODEL_FILE_KINDS order.
        kept (dict): The kept settings.

    Returns:
        dict: ModelResults.cap_replays, keyed (kind, cap, choice key).
    """
    return {(kind, cap, choice[0]): _cap_replay(kind, cap, choice, kept)
            for kind in trained for cap in CAP_REPLAY_CAPS
            for choice in backtester._rebalance_choices()}


def _kept_settings(saved: str | None) -> dict:
    """
    The settings every column ran with: the saved ones, or the run's own when nothing was saved.

    Args:
        saved (str | None): The saved choice.

    Returns:
        dict: ModelResults.kept_settings.
    """
    if saved is None:
        return {"size_cap": config.BUDGET_FRACTION, "rebalance": False, "min_price_move": None,
                "rebalance_min_days_to_maturity": None,
                "rebalance_wait_days": config.REBALANCE_MIN_DAYS_SINCE_TRADE,
                "exclude_categories": (), "exclude_tags": (), "source": "the run's own"}
    return {"size_cap": 0.10, "rebalance": True, "min_price_move": 0.05,
            "rebalance_min_days_to_maturity": 7, "rebalance_wait_days": 3,
            "exclude_categories": (EXCLUDED_CATEGORY,), "exclude_tags": (),
            "source": "saved live defaults"}


def _clipped(value: float, least: float, most: float) -> float:
    """
    Hold a figure to its bounds and round it to 4 decimals.

    Args:
        value (float): The figure.
        least (float): The lowest it may be.
        most (float): The highest it may be.

    Returns:
        float: The figure, held to [least, most], rounded.
    """
    return round(min(max(value, least), most), 4)


# Each forecast row's figure for each column at the September "all" view
# (Logit, Random forest, XGBoost, Neural network, the saved settings, then the
# four single-contract kinds in the first four's order), how much it moves per
# later month, and the half-width of its 90% range
_METRIC_BASES = {
    "accuracy_ratio": ((0.24, 0.31, 0.35, 0.28, 0.12, 0.27, 0.33, 0.38, 0.22), -0.03, 0.09),
    "precision": ((0.84, 0.86, 0.87, 0.85, 0.81, 0.83, 0.88, 0.89, 0.82), -0.01, 0.04),
    "recall": ((0.62, 0.55, 0.58, 0.49, 0.71, 0.66, 0.51, 0.6, 0.47), -0.02, 0.06),
    "f1": ((0.713, 0.671, 0.696, 0.622, 0.757, 0.735, 0.646, 0.717, 0.598), -0.02, 0.05),
    "f0_5": ((0.784, 0.773, 0.791, 0.743, 0.788, 0.789, 0.769, 0.812, 0.714), -0.02, 0.05),
    "brier_score": ((0.168, 0.159, 0.155, 0.163, 0.181, 0.165, 0.157, 0.152, 0.17), 0.004, 0.02),
    "log_loss": ((0.512, 0.489, 0.481, 0.503, 0.547, 0.506, 0.485, 0.474, 0.519), 0.01, 0.05),
}
# Each row's bounds where they are not 0 to 1
_METRIC_LIMITS = {"accuracy_ratio": (-1.0, 1.0), "log_loss": (0.0, math.inf)}


def _metrics(columns: tuple[str, ...], slots: tuple[int, ...], month: int, row_set: str
             ) -> dict[str, dict[str, tuple[float | None, float | None, float | None]]]:
    """
    Make up one view's forecast scores: every row of config.MODEL_METRICS for every column.

    Args:
        columns (tuple[str, ...]): The view's columns.
        slots (tuple[int, ...]): Each column's place in _METRIC_BASES (a
            kind's _slot, 4 for the saved settings).
        month (int): The From month's place in MONTHS (0 for September).
        row_set (str): The view's row set.

    Returns:
        dict: ModelView.metrics.
    """
    december = month == len(MONTHS) - 1
    monday = row_set == "monday"
    # Every score is a little worse on the hours the saved rules allow
    under_rules = 0.03 if row_set == config.MODEL_ROW_SET_RULES else 0.0
    rows: dict[str, dict[str, tuple[float | None, float | None, float | None]]] = {}
    for metric in config.MODEL_METRICS:
        rows[metric] = {}
        least, most = _METRIC_LIMITS.get(metric, (0.0, 1.0))
        for column, slot in zip(columns, slots, strict=True):
            if december and monday:
                # No row in the view: nothing can be worked out
                rows[metric][column] = (None, None, None)
                continue
            if metric == "share_paid":
                value = 0.772 - 0.006 * month + (0.015 if monday else 0.0) - under_rules
                width = 0.035
            else:
                bases, step, width = _METRIC_BASES[metric]
                value = bases[slot] + step * month - (0.02 if monday else 0.0) - under_rules
                width += 0.01 * month + (0.05 if monday else 0.0)
            if december and slot in (3, 8) and metric in ("precision", "recall", "f1", "f0_5"):
                # Neither neural network would buy an hour of December: no precision, the rest 0
                value = None if metric == "precision" else 0.0
            if december:
                # Six events: too few for a range
                rows[metric][column] = (
                    None if value is None else _clipped(value, least, most), None, None)
            else:
                rows[metric][column] = (_clipped(value, least, most),
                                        _clipped(value - width, least, most),
                                        _clipped(value + width, least, most))
    return rows


def _band_scores(trained: tuple[str, ...], saved_name: str | None
                 ) -> dict[int, backtester.ModelPartScores]:
    """
    Make up the scores in each band of mid spread: every column's and Kalshi's price's.

    Args:
        trained (tuple[str, ...]): The trained kinds.
        saved_name (str | None): The saved settings' column name, when they have one.

    Returns:
        dict[int, backtester.ModelPartScores]: ModelResults.band_scores: ten
            bands whose hours add up to the first "all" view's 45,880. The
            last has six events, too few for a range.
    """
    # Made anew for each band, so a test can change one band alone. Each reads one month's
    # figures: the last band December's
    months = {band: _month_scores(trained, saved_name)[MONTHS[3 if band == 9 else band % 3]]
              for band in range(10)}
    return {band: backtester.ModelPartScores(
        rows=1_000 * (band + 1) if band < 9 else 880, events=60 - 6 * band,
        metrics=scores.metrics, at_cap=scores.at_cap, cap_size=scores.cap_size)
        for band, scores in months.items()}


def _month_scores(trained: tuple[str, ...], saved_name: str | None
                  ) -> dict[date, backtester.ModelPartScores]:
    """
    Make up each month's own scores: every column's and Kalshi's price's.

    Args:
        trained (tuple[str, ...]): The trained kinds.
        saved_name (str | None): The saved settings' column name, when they have one.

    Returns:
        dict[date, backtester.ModelPartScores]: ModelResults.month_scores.
    """
    columns = (*(config.MODEL_NAMES[kind] for kind in trained),
               *((saved_name,) if saved_name else ()), config.MODEL_YARDSTICK_NAMES["price"])
    slots = (*(_slot(kind) for kind in trained), *((4,) if saved_name else ()), 4)
    scores = {}
    for month, start in enumerate(MONTHS):
        metrics = _metrics(columns, slots, month, "all")
        if len(MONTHS) - 1 > month:
            # A forecast at the price never beats the cost plus fee, so it buys nothing
            metrics["precision"][columns[-1]] = (None, None, None)
            for metric in ("recall", "f1", "f0_5"):
                metrics[metric][columns[-1]] = (0.0, 0.0, 0.0)
        rows = (10_440, 14_465, 20_563, 412)[month]
        at_cap, cap_size, _ = _cap_figures(trained, month, rows, 3)
        # The layout's own record of one month's scores
        scores[start] = backtester.ModelPartScores(
            rows=rows, events=(96, 88, 101, 6)[month], metrics=metrics, at_cap=at_cap,
            cap_size=cap_size)
    return scores


# For each single-contract kind: the share of September's "all" hours at which its chance for
# the pair is the most a forecast may be, the average stake there, and that stake's share of
# all it would stake
_CAP_BASES = {"contract_logit": (0.021, 0.12, 0.34), "contract_random_forest": (0.018, 0.1, 0.27),
              "contract_xgboost": (0.026, 0.14, 0.41),
              "contract_neural_network": (0.012, 0.08, 0.22)}


def _cap_figures(trained: tuple[str, ...], month: int, rows: int, part: int
                 ) -> tuple[dict[str, float | None], ...]:
    """
    Make up how often each single-contract kind's chance is at its most, and the stake there.

    Args:
        trained (tuple[str, ...]): The trained kinds.
        month (int): The From month's place in MONTHS (0 for September).
        rows (int): How many hours count.
        part (int): Which hours they are: 0 to 2 for the view of that row set
            (in _ROWS' order), 3 for the month's own.

    Returns:
        tuple[dict[str, float | None], ...]: at_cap, cap_size and cap_stake
            (ModelView's), each by the column's name; {} for each when no
            single-contract kind was trained. All are None with no hours. In
            December no hour is there, and Neural network (single) would
            stake nothing at all.
    """
    figures = {}
    for kind in filter(config.is_contract_kind, trained):
        if not rows:
            figures[config.MODEL_NAMES[kind]] = (None, None, None)
        elif month == len(MONTHS) - 1:
            figures[config.MODEL_NAMES[kind]] = (
                0.0, None, None if kind == "contract_neural_network" else 0.0)
        else:
            # No two parts of one column have the same figure
            figures[config.MODEL_NAMES[kind]] = tuple(
                round(base + 0.004 * month + 0.001 * part, 4) for base in _CAP_BASES[kind])
    return tuple({name: values[place] for name, values in figures.items()} for place in range(3))


# Each view's rows and events, by From month: the "all" hours, the Monday 9am hours
# and the "all" hours the saved rules allow
_ROWS = {"all": (45_880, 35_440, 20_975, 412), "monday": (318, 244, 141, 0),
         config.MODEL_ROW_SET_RULES: (15_220, 11_905, 6_840, 95)}
_EVENTS = {"all": (212, 171, 118, 6), "monday": (64, 51, 33, 0),
           config.MODEL_ROW_SET_RULES: (131, 104, 70, 4)}
# By From month: the pairs the 14-day rule set aside, and the saved settings'
# trades in them
_SET_ASIDE_PAIRS = (46, 45, 43, 38)
_SAVED_TRADES_SET_ASIDE = (7, 7, 6, 4)


def _views(trained: tuple[str, ...], saved: str | None, saved_name: str | None,
           kept: dict) -> dict[tuple[date, str], backtester.ModelView]:
    """
    Build every row set's view for each tested month, sharing each month's replays.

    Args:
        trained (tuple[str, ...]): The trained kinds, in config.MODEL_FILE_KINDS order.
        saved (str | None): The saved choice.
        saved_name (str | None): The saved settings' column name, when they have one.
        kept (dict): The kept settings.

    Returns:
        dict: ModelResults.views; {} when nothing was trained.
    """
    if not trained:
        return {}
    # The hours the saved rules allow have a view only when there are rules to keep
    row_sets = (*config.MODEL_ROW_SETS,
                *(() if saved in (None, "model") else (config.MODEL_ROW_SET_RULES,)))
    keys = trained + (("saved",) if saved_name else ())
    columns = tuple(config.MODEL_NAMES[kind] for kind in trained) + (
        (saved_name,) if saved_name else ())
    slots = tuple(_slot(kind) for kind in trained) + ((4,) if saved_name else ())
    views = {}
    for month, start in enumerate(MONTHS):
        built = {column: _replay(key, start, kept, saved)
                 for key, column in zip(keys, columns, strict=True)}
        replays = {column: point for column, (point, _) in built.items()}
        excluded = {column: count for column, (_, count) in built.items()}
        for row_set in row_sets:
            at_cap, cap_size, cap_stake = _cap_figures(
                trained, month, _ROWS[row_set][month], list(_ROWS).index(row_set))
            # One view of the layout; each view has its own dicts, while the
            # row sets of a month hold the very same SweepPoints
            views[(start, row_set)] = backtester.ModelView(
                start=start, end=DATA_THROUGH, row_set=row_set, rows=_ROWS[row_set][month],
                events=_EVENTS[row_set][month], set_aside_pairs=_SET_ASIDE_PAIRS[month],
                saved_trades_set_aside=(_SAVED_TRADES_SET_ASIDE[month] if saved_name
                                        else None),
                columns=columns, metrics=_metrics(columns, slots, month, row_set),
                replays=dict(replays), trades_excluded=dict(excluded), not_measured=(),
                at_cap=at_cap, cap_size=cap_size, cap_stake=cap_stake)
    return views


# The single-contract kinds' own table: each view's contract hours, the contracts they are
# hours of and those contracts' events, by From month as in _ROWS
_CONTRACT_ROWS = {"all": (61_300, 47_900, 28_450, 640), "monday": (502, 391, 226, 0),
                  config.MODEL_ROW_SET_RULES: (24_180, 18_930, 10_760, 171)}
_CONTRACTS = {"all": (1_480, 1_220, 810, 52), "monday": (311, 248, 152, 0),
              config.MODEL_ROW_SET_RULES: (604, 493, 318, 21)}
_CONTRACT_EVENTS = {"all": (356, 291, 204, 14), "monday": (118, 93, 60, 0),
                    config.MODEL_ROW_SET_RULES: (131, 104, 70, 4)}
# How far a column's score on one contract at a time is from its score on pairs
_CONTRACT_MOVES = {"accuracy_ratio": 0.35, "brier_score": -0.045, "log_loss": -0.14}


def _contract_views(trained: tuple[str, ...], views: dict
                    ) -> dict[tuple[date, str], backtester.ContractView]:
    """
    Make up the single-contract kinds' own table for each view: how well each forecasts one contract.

    Args:
        trained (tuple[str, ...]): The trained kinds, in config.MODEL_FILE_KINDS order.
        views (dict): ModelResults.views.

    Returns:
        dict[tuple[date, str], backtester.ContractView]:
            ModelResults.contract_views, in the views' order; {} when no
            single-contract kind was trained.
    """
    singles = tuple(filter(config.is_contract_kind, trained))
    if not singles:
        return {}
    columns = (*(config.MODEL_NAMES[kind] for kind in singles),
               config.MODEL_YARDSTICK_NAMES["price"])
    built = {}
    for start, row_set in views:
        month = MONTHS.index(start)
        rows = _CONTRACT_ROWS[row_set][month]
        scores = _metrics(columns, (*map(_slot, singles), 4), month, row_set)
        # The layout's own record of one such table
        built[(start, row_set)] = backtester.ContractView(
            start=start, end=DATA_THROUGH, row_set=row_set, rows=rows,
            contracts=_CONTRACTS[row_set][month], events=_CONTRACT_EVENTS[row_set][month],
            share_yes=round(0.31 + 0.01 * month, 4) if rows else None, columns=columns,
            metrics={name: {column: tuple(
                None if figure is None else round(figure + _CONTRACT_MOVES[name], 4)
                for figure in cell) for column, cell in scores[name].items()}
                for name in config.MODEL_CONTRACT_METRICS})
    return built


def _slot(kind: str) -> int:
    """
    Number a kind, so that each has made-up figures of its own.

    Args:
        kind (str): One of config.MODEL_FILE_KINDS.

    Returns:
        int: 0 to 3 for a pair kind, its place in config.MODEL_KINDS, and 5
            more than the place of the kind whose settings it uses for a
            single-contract one. The average has Random forest's, so it
            reads that kind's figures; 4 is the saved settings' own.
    """
    place = config.MODEL_KINDS.index("random_forest" if kind == config.MODEL_AVERAGE_KIND
                                     else config.model_family(kind))
    return place + 5 if config.is_contract_kind(kind) else place


def _entry_check(slot: int) -> dict:
    """
    Make up one kind's hourly first-buy check.

    Args:
        slot (int): The kind's number (_slot).

    Returns:
        dict: ModelResults.entry_check[kind]. A single-contract kind would
            buy 30 fewer pairs than the pair kind whose settings it uses in
            each of the two parts, all of them pairs that paid.
    """
    single, place = divmod(slot, 5)
    monday = {"pairs": 610, "events": 139, "bought": (402, 431, 447, 388)[place] - 30 * single,
              "bought_events": (118, 123, 126, 115)[place],
              "paid": (331, 362, 379, 314)[place] - 30 * single,
              "mean_p": (0.861, 0.874, 0.879, 0.856)[place] - 0.005 * single}
    short = {"pairs": 212, "events": 58, "bought": (131, 140, 152, 97)[place] - 30 * single,
             "bought_events": (44, 47, 49, 36)[place],
             "paid": (97, 108, 119, 70)[place] - 30 * single,
             "mean_p": (0.843, 0.852, 0.861, 0.838)[place] - 0.005 * single}
    bought = monday["bought"] + short["bought"]
    whole = {"pairs": 822, "events": 151, "bought": bought,
             "bought_events": (127, 132, 135, 121)[place],
             "paid": monday["paid"] + short["paid"],
             "mean_p": round((monday["mean_p"] * monday["bought"]
                              + short["mean_p"] * short["bought"]) / bought, 4)}
    return {"all": whole, "monday_eligible": monday, "short_lived": short}


def _calibration(slot: int) -> tuple:
    """
    Make up one kind's calibration: ten tenths, lowest forecast first.

    Args:
        slot (int): The kind's number (_slot).

    Returns:
        tuple: ModelResults.calibration[kind].
    """
    misses = (-0.03, 0.02, -0.01, 0.03, -0.02, 0.01, 0.0, -0.015, 0.012, -0.008)
    events = (19, 24, 28, 31, 35, 38, 41, 44, 47, 52)
    tenths = []
    for tenth in range(10):
        mean = round(0.42 + 0.06 * tenth + 0.004 * slot, 4)
        share = _clipped(mean + misses[tenth] * (1 + 0.25 * slot), 0.0, 1.0)
        tenths.append((mean, share, _ROWS["all"][0] // 10, events[tenth]))
    return tuple(tenths)


def input_columns() -> tuple[str, ...]:
    """
    The 20 input columns the importance lists name, each one the pair database's.

    Returns:
        tuple[str, ...]: 18 of pair_features' columns, then two one-hot
            columns of the test pair database.

    Raises:
        AssertionError: If a name is not one of the pair database's model
            input columns, so the fixture never drifts from them.
    """
    # The test pair database's one-hot columns, so two of the names are real ones
    onehots = tuple(column.name for column in pair_data_fixture.onehot_columns())
    # Every column a model may read from that database, which each name must be
    allowed = set(pair_features.model_input_columns(onehots))
    names = _IMPORTANT_COLUMNS + _IMPORTANT_ONEHOTS
    assert set(names) <= allowed, sorted(set(names) - allowed)
    return names


def _importance(slot: int) -> tuple:
    """
    Make up one kind's 20 heaviest input columns, heaviest first.

    Args:
        slot (int): The kind's number (_slot).

    Returns:
        tuple: ModelResults.importance[kind].
    """
    names = input_columns()
    single, place = divmod(slot, 5)
    # Each kind ranks the columns its own way: the list turned by 3 places a kind
    turn = 3 * slot % len(names)
    ranked = names[turn:] + names[:turn]
    heaviest = 0.10 + 0.01 * place - 0.005 * single
    return tuple((name, round(heaviest * 0.86 ** rank, 4)) for rank, name in enumerate(ranked))


def _input_effects(slot: int) -> tuple:
    """
    Make up what every input column does to one kind's forecast: its 20 heaviest and four lighter ones.

    Args:
        slot (int): The kind's number (_slot).

    Returns:
        tuple: ModelResults.input_effects[kind]. The first 20 weights are
            _importance's; the last column has no weight and no effects.
    """
    heaviest = _importance(slot)
    lighter = [name for name in pair_features.model_input_columns(()) if name not in
               input_columns()][:4]
    weights = [*heaviest, *((name, 0.001 * (3 - place)) for place, name in enumerate(lighter))]
    # Up for every second column, and more when the other columns move too
    return tuple((name, weight, *((None, None) if weight == 0 else
                                  (round(weight * (-1) ** place, 4), round(weight * 1.5, 4))))
                 for place, (name, weight) in enumerate(weights))


def _shap(slot: int) -> tuple:
    """
    Make up one kind's SHAP values: 12 hours in each of its 20 heaviest columns.

    Args:
        slot (int): The kind's number (_slot).

    Returns:
        tuple: ModelResults.shap[kind]. The third hour has no value in any column.
    """
    return tuple((name, tuple((None if hour == 2 else float(hour),
                               round((hour - 5.5) * weight / 6, 5)) for hour in range(12)))
                 for name, weight in _importance(slot))


def _conditional_shap(slot: int) -> tuple:
    """
    Make up one kind's conditional SHAP values: _shap's hours and columns, ranked the other way round.

    Args:
        slot (int): The kind's number (_slot).

    Returns:
        tuple: ModelResults.conditional_shap[kind]. Its pushes are half _shap's.
    """
    shap = _shap(slot)
    return tuple((name, tuple((value, round(push / 2, 5)) for value, push in dots))
                 for (name, _), (_, dots) in zip(reversed(shap), shap, strict=True))


def _history(kind: str, slot: int) -> tuple:
    """
    Make up one kind's month-by-month record: one entry per tested month.

    Args:
        kind (str): The kind.
        slot (int): Its number (_slot).

    Returns:
        tuple: ModelResults.history[kind].
    """
    rows = (10_440, 14_465, 20_563, 412)
    training_pairs = (1_812, 1_955, 2_104, 2_236)
    training_events = (268, 287, 301, 318)
    calibration_events = (40, 43, 45, 48)
    single, place = divmod(slot, 5)
    return tuple(
        (start, round((0.27, 0.33, 0.36, 0.30)[place] + 0.01 * single - 0.02 * month, 4),
         round((0.165, 0.157, 0.152, 0.161)[place] - 0.002 * single + 0.003 * month, 4),
         rows[month], training_pairs[month], training_events[month], calibration_events[month],
         not (kind == "neural_network" and month == 0))
        for month, start in enumerate(MONTHS))


def _month_checks(kind: str, slot: int) -> tuple:
    """
    Make up one kind's scores on the hours it learned from and on each new month.

    The model is far better than the price on the hours it learned from and
    a little worse on new events, as a model that memorizes its events is.

    Args:
        kind (str): The kind.
        slot (int): Its number (_slot).

    Returns:
        tuple: ModelResults.month_checks[kind].
    """
    entries = []
    for (start, ratio, brier, rows, _pairs, events, _kept, calibrated) in _history(kind, slot):
        # The first month has no event that was also trained on
        unseen = rows if start == MONTHS[0] else rows - 1_200 if rows > 1_200 else 0
        loss = round(0.52 + 0.01 * slot, 4)
        entries.append((
            start, (150_000 + 10 * slot, events, (round(0.31 - 0.02 * slot, 4), 0.094, 0.81),
                    (0.548, 0.183, 0.12)),
            (rows, 96, (loss, brier, ratio), (0.531, 0.171, 0.14)),
            (unseen, 71 if unseen else 0,
             (round(loss + 0.03, 4), round(brier + 0.01, 4), None) if unseen else (None,) * 3,
             (0.534, 0.172, 0.13) if unseen else (None,) * 3),
            # Random forest's November model was wrong on the events kept back
            None if not calibrated or kind == config.MODEL_AVERAGE_KIND else
            "reversed" if kind == "random_forest" and start == MONTHS[2] else "kept"))
    return tuple(entries)


def _picked(kind: str) -> tuple[backtester.ModelPick, ...]:
    """
    Make up which settings were picked for one kind's models: each tested month's, then the final one's.

    Args:
        kind (str): The kind; not the average, which picks nothing.

    Returns:
        tuple[backtester.ModelPick, ...]: ModelResults.picked[kind].
    """
    grid = config.MODEL_TUNING_GRIDS[config.model_family(kind)]
    models = (*MONTHS, "final")
    if not grid:
        return tuple(backtester.ModelPick(
            month=month, settings={}, score=None, events=0, worth=None, tried=0, near=0,
            other=None, rule=None, why_not="it has no settings to pick") for month in models)
    candidates = [dict(zip(grid, values, strict=True))
                  for values in itertools.product(*grid.values())]
    slot = _slot(kind)
    picks = []
    for number, month in enumerate(models):
        # The first model's best stands alone, so the other rule picks the same settings
        near = number % 3
        picks.append(backtester.ModelPick(
            month=month, settings=candidates[(slot + number) % len(candidates)],
            score=round(0.531 + 0.004 * number + 0.003 * slot, 4), events=54 + 5 * number,
            worth=round(31.5 + 3.2 * number, 1), tried=len(candidates), near=near,
            other=candidates[(slot + number + near) % len(candidates)],
            rule=config.MODEL_TUNING_RULE, why_not=None))
    return tuple(picks)


# Each forecast's made-up scores on the yardstick's purchases: the log loss,
# the Brier score, the accuracy ratio and the average forecast less the share paid
_YARDSTICK_BASES = {
    "price": (0.552, 0.186, 0.110, -0.021), "month_k": (0.541, 0.182, 0.114, 0.034),
    "saved_k": (0.546, 0.184, 0.110, 0.048), "logit": (0.561, 0.189, 0.171, 0.012),
    "random_forest": (0.533, 0.179, 0.236, -0.008), "xgboost": (0.571, 0.193, 0.204, 0.027),
    "neural_network": (0.598, 0.201, 0.095, 0.061),
    "equal_average": (0.540, 0.181, 0.198, 0.023), "contract_logit": (0.557, 0.187, 0.18, 0.018),
    "contract_random_forest": (0.529, 0.177, 0.241, -0.003),
    "contract_xgboost": (0.565, 0.191, 0.212, 0.031),
    "contract_neural_network": (0.587, 0.198, 0.101, 0.054)}


def _comparison(forecasts: tuple[str, ...], rows: int, events: int, left_out: int,
                worse: float = 0.0) -> backtester.ForecastComparison:
    """
    Make up one comparison of the yardstick's forecasts.

    Args:
        forecasts (tuple[str, ...]): The forecasts, in order.
        rows (int): The rows scored.
        events (int): Their events.
        left_out (int): The rows left out for every forecast.
        worse (float): Added to every log loss and Brier score.

    Returns:
        backtester.ForecastComparison: The comparison, each difference taken
            from its own scores.
    """
    price = _YARDSTICK_BASES["price"]
    scores = {}
    for name in forecasts:
        loss, brier, ratio, gap = _YARDSTICK_BASES[name]
        against = {}
        for score, value, base, width in (("log_loss", loss, price[0], 0.03),
                                          ("brier_score", brier, price[1], 0.01),
                                          ("accuracy_ratio", ratio, price[2], 0.12)):
            # The price's difference from itself is 0, with nothing either side
            width = 0.0 if name == "price" else width
            difference = round(value - base, 4)
            against[score] = (difference, round(difference - width, 4),
                              round(difference + width, 4))
        scores[name] = {"log_loss": round(loss + worse, 4),
                        "brier_score": round(brier + worse, 4), "accuracy_ratio": ratio,
                        "average_gap": gap, "against": against}
    return backtester.ForecastComparison(rows=rows, events=events, left_out=left_out,
                                         share_paid=0.744, scores=scores)


def _yardstick(kinds: tuple[str, ...], saved: str | None) -> backtester.ModelYardstick:
    """
    Make up the yardstick: every forecast compared with Kalshi's price.

    Args:
        kinds (tuple[str, ...]): The trained kinds.
        saved (str | None): The saved choice.

    Returns:
        backtester.ModelYardstick: Its months' ks, every test hour and,
            unless nothing is saved, the purchases.
    """
    forecasts = tuple(name for name in config.MODEL_YARDSTICK_NAMES
                      if saved is not None or name != "saved_k") + kinds
    months = tuple(
        (start, k, 0.31, share, pairs, hours, why) for start, (k, share, pairs, hours, why)
        in zip(MONTHS, ((0.79, 0.2449, 1_812, 402_118, None), (0.76, 0.2356, 1_955, 440_902, None),
                        (0.81, 0.2511, 2_104, 481_377, None),
                        (1.0, 0.0, 2_236, 520_016, "no training pair lost")), strict=True))
    hours = _comparison(forecasts, 45_880, 212, 0, 0.004)
    if saved is None:
        return backtester.ModelYardstick(
            forecasts=forecasts, months=months, hours=hours,
            why_no_purchases="no live settings are saved, so there are no rules to pick "
                             "purchases by")
    model = saved == "model"
    return backtester.ModelYardstick(
        forecasts=forecasts, months=months, hours=hours,
        purchases=_comparison(forecasts, 180, 180, 3),
        without_first=_comparison(forecasts, 156, 156, 3, 0.002), first_hour_purchases=24,
        rules={"k": RUN_K, "spread_band": (0.0, 1.0) if model else (0.2, 0.8),
               "tier_floors": False, "buy_min_days_to_close": None if model else 7,
               "not_used": {"category_k": "category_k", "model": SAVED_MODEL_KIND,
                            "my_rules": SAVED_MODEL_KIND}.get(saved)})


def _final_model(kind: str) -> tuple:
    """
    Name one kind's final model file: its name, a SHA-256 of fixed text, and its dates.

    Args:
        kind (str): The kind.

    Returns:
        tuple: (kind, file, digest, trained_at, data_through).
    """
    digest = hashlib.sha256(f"model_results_fixture {kind}".encode()).hexdigest()
    file = f"{kind}-{TRAINED_AT.strftime('%Y%m%dT%H%M%SZ')}-{digest[:8]}.joblib"
    return (kind, file, digest, TRAINED_AT, DATA_THROUGH)


def model_results(*, saved: str | None = "band",
                  trained: tuple[str, ...] = config.MODEL_KINDS,
                  cap_replays: bool = True) -> backtester.ModelResults:
    """
    Build the test models' results (see the module docstring for what they hold).

    Args:
        saved (str | None): The saved settings: "band" (a column named
            BAND_NAME), "category_k" (a column named CATEGORY_K_NAME),
            "model" (model mode with SAVED_MODEL_KIND, no column of their
            own), "my_rules" (the same under the saved band and closing
            rule) or None (nothing saved).
        trained (tuple[str, ...]): The kinds that were trained, any of
            config.MODEL_FILE_KINDS in any order; the rest of the four go to
            not_trained with a reason, and so do the rest of the
            single-contract kinds when one of them is trained (a run lists
            all of those or none). () trains nothing: no views and no
            tested month.
        cap_replays (bool): Whether the Backtest tab's model replays
            (cap_replays and held_rebalance) are filled: True (default)
            fills them whenever some kind was trained; False leaves both
            None, as on a run that replayed none.

    Returns:
        backtester.ModelResults: New results, which
            backtester.model_results_problems finds nothing wrong with.

    Raises:
        ValueError: If saved is not one of SAVED_CHOICES, or trained names
            something that is not a model kind.
    """
    if saved not in SAVED_CHOICES:
        raise ValueError(f"saved must be one of {SAVED_CHOICES}, not {saved!r}")
    unknown = [kind for kind in trained if kind not in config.MODEL_FILE_KINDS]
    if unknown:
        raise ValueError(f"not model kinds: {unknown}")
    kinds = tuple(kind for kind in config.MODEL_FILE_KINDS if kind in trained)
    asked = (*config.MODEL_KINDS, *(
        config.MODEL_CONTRACT_KINDS if any(map(config.is_contract_kind, kinds)) else ()))
    saved_name = {"band": BAND_NAME, "category_k": CATEGORY_K_NAME}.get(saved)
    kept = _kept_settings(saved)
    views = _views(kinds, saved, saved_name, kept)
    slot = {kind: _slot(kind) for kind in kinds}
    # The Backtest tab's model replays, only beside views
    filled = cap_replays and bool(kinds)
    # The layout's whole results, which backtester.model_results_problems checks
    return backtester.ModelResults(
        saved_name=saved_name,
        saved_model_kind=SAVED_MODEL_KIND if saved in ("model", "my_rules") else None,
        saved_model_rules=(config.MODEL_RULES_MINE if saved == "my_rules"
                           else config.MODEL_RULES_ALL),
        rules_replays=_rules_replays(kinds, saved, kept),
        saved_read_on=None if saved is None else SAVED_READ_ON,
        kept_settings=kept, views=views,
        entry_check={kind: _entry_check(slot[kind]) for kind in kinds},
        calibration={kind: _calibration(slot[kind]) for kind in kinds},
        # The average lists no heaviest columns of its own
        importance={kind: _importance(slot[kind]) for kind in kinds
                    if kind != config.MODEL_AVERAGE_KIND},
        input_effects={kind: _input_effects(slot[kind]) for kind in kinds
                       if kind != config.MODEL_AVERAGE_KIND},
        shap={kind: _shap(slot[kind]) for kind in kinds if kind != config.MODEL_AVERAGE_KIND},
        conditional_shap={kind: _conditional_shap(slot[kind]) for kind in kinds
                          if kind != config.MODEL_AVERAGE_KIND},
        history={kind: _history(kind, slot[kind]) for kind in kinds},
        settle_dropped=({start: {"yes/yes": 3 + month, "no/no": 11 + 2 * month,
                                 "no/yes": 2 + month % 2}
                         for month, start in enumerate(MONTHS)} if kinds else {}),
        first_month=MONTHS[0] if kinds else None, data_through=DATA_THROUGH,
        trained_at=TRAINED_AT,
        final_models=tuple(_final_model(kind) for kind in kinds),
        not_trained={kind: (f"The {config.MODEL_NAMES[kind]} model was not trained: its "
                            f"library could not be loaded.")
                     for kind in asked if kind not in kinds},
        cap_replays=_cap_replays(kinds, kept) if filled else None,
        held_rebalance=((kept["min_price_move"], kept["rebalance_wait_days"]) if filled
                        else None),
        yardstick=_yardstick(kinds, saved) if kinds else None,
        month_checks={kind: _month_checks(kind, slot[kind]) for kind in kinds},
        month_scores=_month_scores(kinds, saved_name) if kinds else {},
        band_scores=_band_scores(kinds, saved_name) if kinds else {},
        contract_views=_contract_views(kinds, views),
        # The average picks no settings of its own
        picked={kind: _picked(kind) for kind in kinds if kind != config.MODEL_AVERAGE_KIND})
