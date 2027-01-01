"""
File: glossary.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    The short dictionary of the scores and terms the dashboards show: what
    each one means and why it is useful. Each term is tagged with the pages
    that show it, and a page lists only its own. The backtest dashboard, the
    Data page, the Pairs page and the Models page all render it from here, so
    a term reads the same on each. Reporting only: nothing that trades, sizes
    or backtests reads it.

Dependencies:
    The standard library only (html). dashboard.py imports it for the backtest
    page's Terms link and section, eda.py does the same for the Data page and
    pair_page.py for the Pairs page and model_page.py for the Models page.

Notes:
    Each definition describes how this codebase computes the figure, not the
    textbook version. Change a figure's arithmetic and its entry here in the
    same commit. Every cell is escaped when it is rendered, so a term may
    hold any text; the rows are written as plain text, never as HTML. The
    tier-floor figures in the "Tier floors" entry are typed out here, because
    this module imports only the standard library; a test holds them equal to
    config's MIN_PRICE_DIFF_SHORT_GAP, MIN_PRICE_DIFF_LONG_GAP and
    SHORT_DEADLINE_GAP_DAYS, the 168 hours of the "Quote age" entry equal to
    config's PAIR_FEATURE_MAX_CARRY_HOURS, and the 14 days of the "14-day
    settlement rule" and "Walk-forward testing" entries equal to config's
    MODEL_LABEL_SETTLE_DAYS. The "Single-contract model", "At the 99.9% cap"
    and "Held-back events" entries, the cap's in its name too, type the cap,
    the floor and the tenth of a point of config's MODEL_PROBABILITY_BOUNDS,
    the fifth of MODEL_VALIDATION_SHARE and the 30 groups of
    MODEL_MIN_VALIDATION_EVENTS, held equal the same way. The "Rebalance" entry names
    the menu its wait is picked on, never a number of days. The terms tagged
    for the Pairs page alone describe the pair database's columns as
    pair_features.COLUMN_MEANINGS words them. The terms the Models page shares
    with the backtest page are the backtest page's own entries, tagged for
    both; the calibration curve's entry is on the backtest, Data and Models
    pages.
    The Models page's own entries for the Brier score, the log loss and the
    share paid carry "(models)" in their names, because the entries the
    backtest and Data pages show for the first two describe those pages'
    own figures, and a term's name is its key. The Models page's Terms
    section shows each of them without the "(models)" (term_label), so its
    Terms read as the rows and notes of the page do.
"""

import html

# The four pages that show terms
PAGE_BACKTEST = "backtest"
PAGE_DATA = "data"
PAGE_PAIRS = "pairs"
PAGE_MODELS = "models"
PAGES = (PAGE_BACKTEST, PAGE_DATA, PAGE_PAIRS, PAGE_MODELS)
_BOTH = (PAGE_BACKTEST, PAGE_DATA)
_ALL = (PAGE_BACKTEST, PAGE_DATA, PAGE_PAIRS)
_BACKTEST = (PAGE_BACKTEST,)
_DATA = (PAGE_DATA,)
_PAIRS = (PAGE_PAIRS,)
_MODELS = (PAGE_MODELS,)
_PAIRS_MODELS = (PAGE_PAIRS, PAGE_MODELS)
# The backtest figures the Models page's money rows and notes use as they are
_BACKTEST_MODELS = (PAGE_BACKTEST, PAGE_MODELS)
# The one term the backtest, Data and Models pages share: the calibration curve
_BACKTEST_DATA_MODELS = (PAGE_BACKTEST, PAGE_DATA, PAGE_MODELS)

# (term, what it means, why it is useful, the pages that show it), in display
# order; a page lists only the terms tagged with it
TERMS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("Total return",
     "How much the portfolio value grew or shrank from the starting balance to the "
     "end of the period, as a percent.",
     "The plainest answer to whether it made money.",
     _BACKTEST_MODELS),
    ("Win rate",
     "The share of trades whose profit, after fees, was above zero.",
     "Read with the mean and median return: it shows whether gains come from many "
     "small wins or a few large ones.",
     _BACKTEST_MODELS),
    ("Mean / median return per trade",
     "The average and the middle one of every trade's profit divided by what it "
     "cost with fees; each trade counts once, whatever its size.",
     "A median far below the mean means a few big winners carry the result.",
     _BACKTEST),
    ("Median monthly return",
     "The middle one of the calendar months' returns on the portfolio value; every "
     "month of the period counts, quiet ones too.",
     "A typical month, which one huge month cannot move.",
     _BACKTEST),
    ("Max drawdown",
     "The largest fall of the portfolio value from a high point to a later low, as "
     "a percent of that high; open trades count at market prices.",
     "The worst stretch you would have sat through, so a guide to how much risk "
     "the strategy carries.",
     _BACKTEST_MODELS),
    ("Portfolio value",
     "Cash plus every open trade valued at market (the ask of the side held).",
     "Returns are measured on it and each new trade is sized on it, not on idle "
     "cash alone.",
     _BACKTEST_MODELS),
    ("Sharpe ratio",
     "Average daily return above the 8-week T-bill yield (charged only on money in "
     "open trades), divided by how much daily returns vary, scaled to a year.",
     "Return per unit of risk, so strategies with different swings can be compared.",
     _BACKTEST_MODELS),
    ("Sortino ratio",
     "Like Sharpe, but only the days that fell below the T-bill hurdle count as "
     "risk.",
     "Large gains do not count against the strategy, only the swings that hurt.",
     _BACKTEST_MODELS),
    ("Time-series pair",
     "Two markets asking the same question with different deadlines; the bot buys "
     "Yes on the earlier one and No on the later one.",
     "A bet that the market overstates the chance the event happens between the "
     "deadlines, so it can lose.",
     _ALL),
    ("Ladder / cross-event pair",
     "A ladder pair takes both markets from one event that lists the question at "
     "several deadlines; a cross-event pair takes them from two events.",
     "Rungs of one ladder tend to settle alike, so the two kinds are shown "
     "apart.",
     _ALL),
    ("In-between outcome",
     "A time-series pair whose earlier market settled No and later market Yes: "
     "the event happened between the deadlines, and both legs lose.",
     "The one outcome that costs the whole stake; k and k̂ are about how often "
     "it happens.",
     _ALL),
    ("Mid spread",
     "For a time-series pair, the later market's midpoint price minus the earlier "
     "one's, a midpoint being halfway between a market's Yes ask and Yes bid.",
     "The market's own estimate, after removing the cost of trading, of the chance "
     "the event happens between the deadlines.",
     _ALL),
    ("Contract A and contract B",
     "The two markets of a pair. Contract A is the one whose wording states the "
     "earlier deadline and contract B the one whose wording states the later "
     "deadline, whichever market happened to close first; the pair buys Yes on A "
     "and No on B.",
     "Every column on the Pairs page describes A, B or the pair, so read A as the "
     "earlier question and B as the later one.",
     _PAIRS),
    ("Pair paid",
     "What a pair paid at the end: 1 (it paid $1) when both markets settled Yes or "
     "both settled No, 0 (it paid $0) when the earlier market settled No and the "
     "later one Yes, the in-between outcome.",
     "The result every chart on the Pairs page splits the pairs by: paid or lost.",
     _PAIRS),
    ("Share paid",
     "Of the pairs that paid or lost, the fraction that paid; impossible pairs are "
     "left out. A chart's note says whether each pair counts once or each hourly "
     "row does.",
     "Shows how often a group of pairs pays, to hold against the chance the bot "
     "forecasts, 1 − k × mid spread.",
     _PAIRS),
    ("Impossible pair",
     "A pair whose earlier market settled Yes and later market No, which deadlines "
     "one inside the other rule out. It is kept in the database, counted in the "
     "Overview and left out of every share.",
     "Shows how many pairs break the premise the strategy rests on; there should "
     "be very few.",
     _PAIRS),
    ("Hourly row",
     "One pair at one whole UTC hour: both markets' prices, spreads, volumes and "
     "open interest as of that hour. A pair has a row for every hour from the "
     "first in which both markets had a price record until the first of the two "
     "markets' recorded closes.",
     "A pair that lasts longer has more rows, so a chart that counts rows weights "
     "long-lived pairs more than one that counts pairs.",
     _PAIRS),
    ("Ask spread and bid spread",
     "Ask spread: the later market's Yes ask minus the earlier one's. Bid spread: "
     "the same with the Yes bids. Both are in dollars; with no Yes bid, the bid "
     "spread is empty.",
     "The ask spread is the gap the bot's entry rule reads, what buying costs; the "
     "bid spread is what selling would bring. The mid spread sits halfway between "
     "them.",
     _PAIRS),
    ("Bid-ask width",
     "How far apart a market's Yes bid and Yes ask are, in dollars: the ask minus "
     "the bid. Empty when nobody bids Yes.",
     "A wide gap costs more to trade across, so it shows how easy a market was to "
     "trade.",
     _PAIRS),
    ("Quote age",
     "How many hours old a market's latest price record was at that hour. A record "
     "more than 168 hours old counts as no price at all.",
     "A price nobody has traded or moved for a week says little about the price "
     "now, so it is treated as missing.",
     _PAIRS),
    ("Open interest",
     "How many contracts of a market were held open at that hour, from its latest "
     "price record: bought and not yet settled.",
     "A rough guide to how much money sits in a market, and so how easy it is to "
     "trade in size.",
     _PAIRS),
    ("Hours to deadline",
     "Hours from that hour to the deadline a market's wording states, such as "
     "\"by March 31\". It comes from the wording, never from the market's recorded "
     "close, which comes early once the event happens.",
     "Shows whether pairs near their deadlines pay differently from pairs far from "
     "them.",
     _PAIRS),
    ("Buyable",
     "Whether the bot's rules would have let it buy the pair at that hour: neither "
     "market's quote is crossed (its Yes ask plus its No ask below $1), the mid "
     "spread as the backtest reads it is above 0, and the pair's cost plus fee is "
     "below $1.",
     "Marks the hours when a pair was a real candidate to buy, not just listed.",
     _PAIRS),
    ("Correlation",
     "How closely two columns move together, from −1 (one rises as the other "
     "falls) through 0 (no straight-line link) to 1 (they rise and fall together), "
     "worked out on the rows where both have a value. It shows columns moving "
     "together, not why.",
     "Spots columns that carry the same information and columns that line up with "
     "a pair paying, never proof of a cause.",
     _PAIRS_MODELS),
    ("Model based trading",
     "Yes: the backtest replays a trained model, buying, adding to and selling "
     "down each time-series pair at the model's forecast that it pays, in place of "
     "k. While Yes, spread band 0-1, tier floors off, Skip if closing within off "
     "and no selling are held, as model mode trades with Model rules at All "
     "pairs, and so are the "
     "minimum price movement and the wait after a trade you saved; the size cap, "
     "Rebalance, Rebalance until and the exclusions stay yours to pick. Live runs "
     "trade this way too, once a model is saved on the Trading tab.",
     "Shows how a model's own forecasts would have traded, beside the one-k "
     "scenarios.",
     _BACKTEST),
    ("Model",
     "Which trained model Model based trading replays, from those the training run "
     "made. Logit, Random forest, XGBoost and Neural network are pair models: each "
     "forecasts the chance that a whole pair pays. The Equal average is the average "
     "of those four. Logit (single), Random forest (single), XGBoost (single) and "
     "Neural network (single) are single-contract models: each forecasts the chance "
     "that one contract settles YES, and the pair's chance is worked out from its "
     "forecasts for both contracts. Each model was trained month by month, only on "
     "pairs, or for a single-contract model on contracts, settled before the month "
     "it forecasts; the Models tab compares them.",
     "Lets you compare the models' trading under the same settings.",
     _BACKTEST),
    ("Per-category k",
     "Yes: each time-series pair is sized at its own k, read from a table the "
     "backtest measures: k̂ for the pair's Kalshi category in the band of its mid "
     "spread (0-0.2, 0.2-0.4, up to 0.8-1), or the band's k over every category "
     "where that category has too few past pairs. While Yes, every other setting "
     "but Rebalance and Rebalance until is held: spread band 0-1, tier floors off, "
     "nothing excluded, no selling, any price movement, Skip if closing within "
     "off; the size cap and the wait after a trade still apply, and the single k "
     "is not used. Live runs follow the saved setting.",
     "Shows whether trusting each category's own history beats one k for every "
     "pair.",
     _BACKTEST),
    ("Spread band",
     "The range of gaps between the later market's Yes ask and the earlier one's "
     "that a time-series pair must fall in to be entered.",
     "Shows which gaps earned money and which were noise.",
     _BACKTEST),
    ("Tier floors",
     "On, a pair whose deadlines are 15 days apart or fewer needs a Yes-ask gap of "
     "at least 15 cents and one 16 to 31 days apart at least 30 cents; off, only "
     "the spread band's own floor applies.",
     "A wider deadline gap leaves more room for the event to really happen in "
     "between, so a bigger gap is demanded before disputing it.",
     _BACKTEST),
    ("Kelly fraction",
     "The share of the portfolio value the Kelly rule says to stake on a trade, "
     "from its chance of paying and its price after fees.",
     "Sizes each bet for the fastest long-run growth if the chance of paying is "
     "right; the size cap can hold it smaller.",
     _BACKTEST),
    ("Contract weighting",
     "The rule that splits the account's money among the pairs. Kelly bets more where "
     "the edge is bigger. Equal risk gives every pair the same expected swing. Maximum "
     "Sharpe bets a pair's expected return divided by its risk.",
     "Shows how the same pairs would have done with other bet sizes. Live runs always "
     "size by Kelly.",
     _BACKTEST),
    ("Size cap",
     "The most of the portfolio value one new trade may stake, whatever the Kelly "
     "fraction says.",
     "Limits how much one wrong forecast can cost.",
     _BACKTEST_MODELS),
    ("Rebalance",
     "Yes: every day a held pair is topped up to its Kelly size (its Kelly "
     "fraction of the portfolio value, held to the size cap) when it has room, and "
     "sold down to it when it has grown past it, once the days picked in Wait after "
     "a trade have passed since its last trade. Once a time-series pair's earlier market has paid out $0, the "
     "later market still held is sold down the same way. No: a pair is bought "
     "once and held. Live runs follow the saved setting.",
     "Shows whether keeping every pair at the size Kelly wants beats buying once "
     "and holding.",
     _BACKTEST_MODELS),
    ("Min. price movement",
     "Used only with Rebalance yes. A held pair is topped up or sold down only "
     "once its total price, the side held on each market added together, has "
     "moved at least this many cents, up or down, since its last trade. 10c is "
     "10% of a $1 payout.",
     "Every top-up or sale pays fees, so this shows whether acting on small price "
     "moves is worth it.",
     _BACKTEST),
    ("Rebalance until",
     "Used only with Rebalance yes. Holds back trims and add-ons when the position's "
     "later market matures within the days chosen: a held pair is topped up or sold "
     "down only while its later market closes at least that many days after the run, "
     "counted in whole days on Kalshi's UTC dates. maturity: no days limit.",
     "A top-up or sale close to payout has little time left to pay off its fees, so "
     "this shows whether leaving a position alone in its last days does better.",
     _BACKTEST),
    ("Skip if closing within",
     "The bot doesn't buy a pair, or add to one, when either contract stops "
     "trading within this many days of the moment it looks. Off buys however soon "
     "they close; sales and trims are never held back. Live runs follow the "
     "saved setting.",
     "Contracts about to close leave little time to be wrong and recover, so this "
     "shows whether staying out of them does better.",
     _BACKTEST),
    ("Fills",
     "Whether a trade was priced by walking a modeled order book, whose depth comes "
     "from saved snapshots, or at the top-of-book price in any size.",
     "Walking the book makes a big trade pay more, so it is the more realistic "
     "fill.",
     _BACKTEST),
    ("k",
     "The share of the mid spread the bot believes will really happen in between; "
     "it forecasts a time-series trade's chance of paying as 1 − k × mid spread. "
     "This single k sizes every pair unless Per-category k is Yes, which gives "
     "each pair its own k and leaves this one unused.",
     "Decides how much a time-series trade is trusted.",
     _ALL),
    ("k̂ (empirical k)",
     "What k turned out to be: the share of qualifying time-series pairs (traded or "
     "not) that settled in between, divided by their average mid spread on the "
     "first Monday each qualified.",
     "Checks the setting against what really happened.",
     _BOTH),
    ("k̂ − k",
     "Empirical k minus the scenario's single k, the k its trades were sized at "
     "while Per-category k is No.",
     "Above 0 means the in-between outcome happened more than assumed, so trades "
     "were sized too large; below 0, too small.",
     _BOTH),
    ("95% CI (under k̂)",
     "A range around k̂ that should hold the true value 95 times out of 100, "
     "treating all of one event's pairs as one piece of evidence because they tend "
     "to settle alike; it never goes below 0.",
     "A wide range means too little data to trust k̂ yet.",
     _BOTH),
    ("Brier score",
     "The average squared gap between a forecast chance and the result (1 if it "
     "happened, 0 if not): the backtest page's Calibration Analysis scores each "
     "time-series trade's entry mid spread against whether it settled in between, its "
     "\"Brier score (k × mid)\" card and heatmap score k × mid spread for every "
     "qualifying time-series pair (traded or not), and the Data page scores prices "
     "against whether the market settled Yes.",
     "One number for how well forecasts match outcomes; 0 is perfect, always "
     "saying 50% scores 0.25, and lower is better.",
     _BOTH),
    ("Log loss",
     "Like the Brier score (each time-series trade's entry mid spread, or on the "
     "\"Log loss (k × mid)\" card and heatmap k × mid spread for every qualifying "
     "pair, against whether it settled in between), but a confident forecast that "
     "turns out wrong is punished far more.",
     "Shows whether a forecaster ever claims certainty it has not earned; lower "
     "is better.",
     _BACKTEST),
    ("Calibration curve (reliability chart)",
     "Forecasts grouped into bins, each bin's average forecast plotted against "
     "how often the event really happened.",
     "Points on the diagonal mean the forecasts are fair; points off it show where "
     "they are wrong.",
     _BACKTEST_DATA_MODELS),
    ("Share settled Yes",
     "Of the markets that settled Yes or No, the fraction that settled Yes.",
     "Shows how often a category's questions come true.",
     _DATA),
    ("Favourite–longshot gap",
     "For each price group, the share settled Yes minus the price: the Yes ask a "
     "set time before close (the midpoint is a second figure).",
     "Below 0 at low prices means long shots are overpriced; on the ask it reads a "
     "little low everywhere, since the ask includes the cost of trading.",
     _DATA),
    ("Slippage",
     "A trade's profit minus what it would have made held to a win, in dollars (not "
     "price slippage).",
     "Zero for a trade held to a win; negative for a loss, and almost always for a "
     "trade sold early.",
     _BACKTEST),
    ("Split-half check (H1 / H2)",
     "The same scenario run again from the starting balance on the entries before, "
     "then after, the middle time-series entry date.",
     "A result that holds in both halves is less likely to be luck.",
     _BACKTEST),
    ("Top event (return without it)",
     "The scenario run again with every entry of the event whose trades earned the "
     "most left out.",
     "Shows whether one lucky event carries the whole result.",
     _BACKTEST),
    ("Combo market",
     "A Kalshi multi-leg ticket (series beginning KXMVE) that pays only if every "
     "leg hits.",
     "Most listed markets are combos; the bot never pairs two of them, so they "
     "are shown apart.",
     _DATA),
    ("Accuracy ratio",
     "2 × AUC − 1, where AUC (area under the curve) is the chance that a pair that "
     "paid got a higher forecast than a pair that did not, the two picked at "
     "random. 1 is a perfect ranking, 0 a coin flip and below 0 worse than a coin "
     "flip.",
     "Shows whether a model puts the pairs that pay above the ones that do not, "
     "whatever size its forecasts are.",
     _MODELS),
    ("Precision",
     "Of the hours in which the forecast would have bought the pair (it beat the "
     "pair's break-even), the share whose pair paid. n/a when the forecast would "
     "never have bought.",
     "Shows whether the hours a model likes really pay. It says nothing about the "
     "hours the model skips.",
     _MODELS),
    ("Recall",
     "Of the hours whose pair paid, the share in which the forecast would have "
     "bought the pair.",
     "Shows how many of the paying hours a model would have found. A forecast that "
     "buys every hour has a recall of 100% and a precision no better than the share "
     "paid.",
     _MODELS),
    ("F1 score",
     "Precision and recall in one figure, counted alike: 2 × precision × recall ÷ "
     "(precision + recall). A forecast that would never have bought scores 0.",
     "Shows whether a model has both: the figure is near the lower of the two. 100% is "
     "perfect and higher is better. A forecast that buys every hour can score well when "
     "most pairs paid, so read it beside the share paid.",
     _MODELS),
    ("F0.5 score",
     "Like the F1 score, with precision counted for more: 1.25 × precision × recall ÷ "
     "(0.25 × precision + recall). A forecast that would never have bought scores 0.",
     "Suits a bot that pays for its mistakes: buying a pair that loses costs money, and "
     "missing one that pays does not. 100% is perfect and higher is better.",
     _MODELS),
    ("Brier score (models)",
     "The average of (forecast − result) squared over the hours counted, the "
     "forecast being the chance the model gave and the result 1 for a pair that "
     "paid and 0 for one that did not.",
     "One number for how well a model's forecasts match what happened: 0 is "
     "perfect, always forecasting 50% scores 0.25, and lower is better.",
     _MODELS),
    ("Log loss (models)",
     "The average of minus the natural log of the chance the model gave to what "
     "happened, over the hours counted. A confident forecast that turns out wrong "
     "costs far more than an unsure one.",
     "Shows whether a model claims certainty it has not earned; 0 is perfect and "
     "lower is better.",
     _MODELS),
    ("Share paid (models)",
     "Of the hours counted, the share whose pair paid $1 instead of $0. It is the "
     "same in every column, because no forecast changes it.",
     "The base rate the other rows are read against: a forecast is worth something "
     "only if it does better than knowing the share paid alone.",
     _MODELS),
    ("Break-even",
     "A pair's cost plus its fee, in dollars, for a pair that pays $1. A forecast "
     "chance above it says buying the pair would make money on average, so the "
     "forecast would buy.",
     "Decides which hours a forecast would buy, which Precision, Recall, F1 and F0.5 count.",
     _MODELS),
    ("Event",
     "A group of Kalshi events that pairs join together: pairs that share an event "
     "on either contract fall in one group, and the pairs of a group resolve "
     "together, because one outcome decides them all. The single-contract table "
     "groups single contracts instead: events are also joined when they ask one "
     "question and either have the same deadline or were planned to be open together "
     "long enough that one outcome can settle both.",
     "Pairs on one event are not separate pieces of evidence, so the number of "
     "events, not of rows or pairs, is how many separate outcomes a figure rests "
     "on.",
     _MODELS),
    ("90% range",
     "A range around a figure that should hold the true value 90 times out of 100, "
     "worked out by resampling whole events, because all of one event's rows "
     "resolve together. Left out when there are too few events.",
     "A wide range means too little data to tell the models apart.",
     _MODELS),
    ("14-day settlement rule",
     "Every column trades, and is scored on, only the pairs whose later deadline "
     "plus 14 days falls on or before the last day of data. A YES settles at once "
     "but a NO only after its deadline, so without the rule the newest months "
     "would hold mostly the pairs whose event happened early. The single-contract "
     "table goes by each contract's own deadline in the same way.",
     "Keeps the newest months from looking better or worse than they are: pairs "
     "still waiting to settle are set aside, not guessed.",
     _MODELS),
    ("Walk-forward testing",
     "Each tested month is scored with a model trained only on pairs whose later "
     "deadline passed at least 14 days before that month began, with both "
     "contracts settled, so a model never learned from an hour it is scored on. "
     "Where settings are picked, they are picked inside each month's past too. A "
     "single-contract model learns by the same rule from contracts, each by its own "
     "deadline.",
     "The honest test of a forecast on history: a model trained on later data "
     "would look better than it could have been at the time.",
     _MODELS),
    ("Saved settings",
     "The last column replays your saved live settings, as they were on the day "
     "shown under its name, with the same size cap, rebalancing and exclusions as "
     "the models. It is named by their spread band and k, or Per-category k. "
     "Saved settings that trade a model have no column of their own: that "
     "model's column is marked (saved).",
     "Shows whether a model would have done better than the settings you had saved "
     "on that day.",
     _MODELS),
    ("Hourly entry check",
     "Each model's forecast checked against every pair of the tested months, hour by "
     "hour: whether it ever beat the pair's break-even, so the model would have "
     "bought the pair, and whether the pairs it would have bought paid. A pair counts "
     "once, at its first such hour. The pairs are split by whether a Monday 9am "
     "checkpoint, the only time the replays buy, fell while they were open.",
     "The replays buy only at the weekly checkpoint, while a live run looks every "
     "hour, so this shows whether a model's forecasts would have paid if it could "
     "buy at any hour.",
     _MODELS),
    ("Weight (input column)",
     "An input column's share of everything the model itself leaned on. A price its "
     "forecast starts from is not counted, though Avg. effect and the dots include it. "
     "How a weight is measured depends on the kind of model, so compare weights within "
     "one model.",
     "Shows which facts about a pair a model uses most.",
     _MODELS),
    ("Standard deviation",
     "How far a column's values usually are from their average, over the hours a "
     "model learned from.",
     "Makes one step the same size, for its own column, in every row of the table.",
     _MODELS),
    ("Avg. effect (average marginal effect)",
     "How far a model's forecast chance moves, on average, when one input column goes "
     "up by one standard deviation and nothing else changes. +5.0 pts turns a 60% "
     "forecast into 65%.",
     "Shows which way a column moves a model's forecast, and how far.",
     _MODELS),
    ("Combined avg. effect (combined average marginal effect)",
     "The same step, with every other column moved too, by its correlation with the "
     "first column times its own standard deviation.",
     "Columns seldom change alone, so this is closer to what a model says when that "
     "column is high.",
     _MODELS),
    ("Single-contract model",
     "A model that forecasts one contract's chance of settling YES, learned from "
     "settled contracts, in a pair or not. For a pair, its forecast is 1 − (B − A), "
     "held between 0.1% and 99.9%, where A and B are its chances for the earlier and "
     "the later contract. The bot only ever trades it as pairs.",
     "It learns from far more settled contracts than a pair model learns from pairs; "
     "whether that helps on pairs shows in the first table and in the comparison with "
     "the Kalshi price.",
     _MODELS),
    ("At the 99.9% cap",
     "Share of hours where the forecast is 99.9%, the highest chance a model may give. A "
     "single-contract model gets there when its chance for the earlier contract is above "
     "its chance for the later one, or no more than 0.1 points below it: 1 − (B − A) is "
     "then 99.9% or more. Only hours at which the pair could be bought count.",
     "For those models, a high share means the two answers are often the wrong way round "
     "or almost the same.",
     _MODELS),
    ("Held-back events",
     "The newest events of a month's past, kept out while each choice of a model's "
     "settings is fitted so the choices can be scored on them: about the newest fifth of "
     "what was known before the month, and at least 30 event groups. The model that is "
     "then used learns from them too.",
     "Settings are picked on events the model had not learned from, never on a tested "
     "month.",
     _MODELS),
    ("SHAP value (push)",
     "How many points one input column added to, or took from, one forecast. For one "
     "hour, every column's pushes add up to its forecast less the average forecast. "
     "The Models page shows two types: interventional changes each column on its "
     "own, conditional changes it together with the columns that usually move with it.",
     "Shows how each column acts across many hours, not only on average.",
     _MODELS),
)

# The id of the Terms section and the fragment the header link points at
TERMS_ANCHOR = "terms"

# What the Models page's own entries add to a name that another page's entry
# already has (a term's name is its key); a Terms section leaves it off
_KEY_SUFFIX = " (models)"

_LINK_STYLE = "font-size:13px; font-family:sans-serif;"
# scroll-margin-top keeps a jump to #terms below the page's sticky filter bar
# (dashboard.py's #flt-bar, position:sticky; top:0): the bar's seventeen
# controls (fifteen selects and two check-box menus) wrap onto rows of about
# 35px, with a summary paragraph under them. On a test page in a browser, as
# it opens and with the red note empty, the bar stands about 165px tall in a
# window 1280px wide and about 200px at 1024px, and 220px clears both; at
# 800px it stands about 250px, so in a window that narrow the heading lands
# partly under the bar. A grey or red note on the bar adds lines at any
# width: with the note at another weighting or closing choice it stands
# about 200px to 220px at 1280px, and about 230px to 250px at 1024px. A page
# with no sticky bar just scrolls the heading a little below the top
_SCROLL_MARGIN = "scroll-margin-top:220px;"
_HEAD_STYLE = ("margin:40px 0 0 0; padding:0 0 8px 0; border-bottom:2px solid #E0E0E0; "
               "font-size:22px; font-weight:700; color:#212121; font-family:sans-serif; "
               f"{_SCROLL_MARGIN}")
_TABLE_STYLE = ("font-family:sans-serif; font-size:14px; border-collapse:collapse; "
                "margin:16px 0; width:100%;")
_TH_STYLE = "padding:8px 16px; text-align:left;"
_TD_STYLE = "padding:6px 16px; vertical-align:top; border-top:1px solid #E0E0E0;"


def _check_page(page: str) -> str:
    """
    Check that a page name is one of PAGES.

    Args:
        page (str): PAGE_BACKTEST, PAGE_DATA, PAGE_PAIRS or PAGE_MODELS.

    Returns:
        str: The same name.

    Raises:
        ValueError: If it names no page.
    """
    if page not in PAGES:
        raise ValueError(f"unknown page {page!r}; expected one of {PAGES}")
    return page


def term_label(term: str) -> str:
    """
    The name a Terms section shows for a term.

    A term's name is its key, so an entry the Models page words for itself
    carries a suffix when another page's entry already has the plain name.
    A reader of the Models page should see the plain name, as the page's own
    rows and notes use it.

    Args:
        term (str): A TERMS entry's name.

    Returns:
        str: The name without the " (models)" suffix, or the name itself when
            it has none.
    """
    return term.removesuffix(_KEY_SUFFIX)


def terms_for(page: str) -> tuple[tuple[str, str, str], ...]:
    """
    The terms one page shows, in display order.

    Args:
        page (str): PAGE_BACKTEST, PAGE_DATA, PAGE_PAIRS or PAGE_MODELS.

    Returns:
        tuple[tuple[str, str, str], ...]: (term, what it means, why it helps)
            for every TERMS entry tagged with the page. TERMS is read when
            this is called, not at import.

    Raises:
        ValueError: If the page is not one of PAGES.
    """
    _check_page(page)
    return tuple((term, meaning, reason)
                 for term, meaning, reason, pages in TERMS if page in pages)


def terms_link_html(page: str) -> str:
    """
    The small header link that jumps to the page's Terms section.

    Args:
        page (str): PAGE_BACKTEST, PAGE_DATA, PAGE_PAIRS or PAGE_MODELS, the page the
            link sits on.

    Returns:
        str: An anchor whose href is "#" + TERMS_ANCHOR.

    Raises:
        ValueError: If the page is not one of PAGES.
    """
    _check_page(page)
    return (f'<a href="#{TERMS_ANCHOR}" class="terms-link" style="{_LINK_STYLE}" '
            f'title="What the scores on this page mean and why they help">Terms</a>')


def terms_section_html(page: str) -> str:
    """
    The Terms section: a heading and one short table of the page's terms, what
    each means and why it helps.

    Every cell goes through html.escape, so a term holding markup characters
    shows as text. Each term's name is shown as term_label gives it.

    Args:
        page (str): PAGE_BACKTEST, PAGE_DATA, PAGE_PAIRS or PAGE_MODELS; only that
            page's terms are listed.

    Returns:
        str: HTML for the section; the heading carries id=TERMS_ANCHOR.

    Raises:
        ValueError: If the page is not one of PAGES.
    """
    rows = "".join(
        f"<tr><td style='{_TD_STYLE} font-weight:bold; white-space:nowrap;'>"
        f"{html.escape(term_label(term))}</td>"
        f"<td style='{_TD_STYLE}'>{html.escape(meaning)}</td>"
        f"<td style='{_TD_STYLE}'>{html.escape(reason)}</td></tr>"
        for term, meaning, reason in terms_for(page))
    return (
        f'<div id="{TERMS_ANCHOR}" style="{_HEAD_STYLE}">Terms</div>'
        f'<table style="{_TABLE_STYLE}">'
        f'<tr style="background:#E3F2FD;"><th style="{_TH_STYLE}">Term</th>'
        f'<th style="{_TH_STYLE}">What it means</th>'
        f'<th style="{_TH_STYLE}">Why it helps</th></tr>'
        f"{rows}</table>\n")
