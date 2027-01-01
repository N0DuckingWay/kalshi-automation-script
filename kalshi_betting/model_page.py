"""
File: model_page.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    The Models page: a reporting-only look at how the models did (Logit,
    Random forest, XGBoost and Neural network, each once as a pair model and
    once as a single-contract model, and the pair models' plain average when
    it is switched on), each forecasting the chance
    that a time-series pair pays $1, against the saved live settings on
    the backtest's history. The backtest tests every model month by month and
    keeps the results as one backtester.ModelResults; build_model_page()
    turns that object into one self-contained HTML file.

    The page has eleven sections. The first, "Models and your saved settings",
    has two menus, From (the first day of a tested month) and Rows (all
    hours, or only the Monday 9am hours the backtest buys at), a table with a
    column for each model and for the saved settings (the forecast scores
    first, then, when there are single-contract models, three figures on pairs
    they price at the highest chance a model may give, then the money a replay
    of each column made), notes under the table that say what was counted and
    what every column ran with, the single-contract models' scores on one
    contract at a time beside Kalshi's price for it ("Single-contract models
    and Kalshi's price"), a shorter table of each model buying only the pairs
    the saved settings' own rules allow ("Each model under your own rules", or
    why there is none), and two
    charts side by side (account value and profit). Below it come "Training
    choices" (how the models on the page were trained, beside how config.py
    would train them now), "Models
    against the Kalshi price" (every model and three simple forecasts scored on
    the same purchases and hours, beside the price's own forecast), "Accuracy
    tests" (the reports scripts/model_accuracy_test.py wrote, when there are
    any: changed models on past purchases), "Old events
    against new events" (each month's model on the hours it learned from and on
    the new month, which shows a model that memorized its events), "Hourly
    entry check" (would each model have bought a pair at some hour, and did
    those pairs pay), "Calibration" (each model's forecast against how often
    its pairs paid, as a chart), "Top 20 input columns" (a SHAP beeswarm chart
    with a panel for each model, in a row that scrolls sideways, showing what
    pushed that model's forecasts up or down, under a menu, "SHAP type", that
    switches every panel between each column changed alone (interventional) and
    columns that usually move together changed together (conditional); the
    columns each model leaned on most, with what moving one does to its
    forecast; and a pop-up with the same figures for every column; the 20 is
    config.MODEL_IMPORTANCE_TOP), "By month" (one table with a row for each
    tested month and a column for Kalshi's price, the saved settings and each
    model, whose menu picks the figure shown), "By mid spread" (the same
    columns with a row for each 10% band of mid spread, over every tested
    month) and "How to read this page" (plain notes, the final model files and
    the kinds of model with no results). A page with no results, results of
    the wrong shape or no tested month says so in words.

    build_model_page() never raises and never changes the results it is
    given. A section that cannot be built gives one warning line in its place
    while the others still draw, and a page that cannot be written leaves any
    earlier page as it was.

    Every full backtest run and every --dashboard-only rebuild calls
    build_model_page() (backtest.py) as the last of its pages, and
    --no-model-page skips it. --new-models-only (new_models.py) draws the
    page through the same function of backtest.py, with the changed models'
    results in it. The dashboard's Models tab shows the file
    (config.MODEL_PAGE_FILENAME) if one is in the project folder, and does
    not import this module.

Dependencies:
    The standard library, backtester (the results' classes and
    model_results_problems, the one check of their shape), config (the model
    constants, among them MODEL_LABEL_SETTLE_DAYS, MODEL_CALIBRATION_BINS and
    MODEL_IMPORTANCE_TOP, whose figures the page's texts and its cut of the
    input columns read, and the pinned chart library), dashboard
    (_point_kpis, the one definition of the money figures: trades, win rate,
    return, end value, max drawdown, Sharpe and Sortino ratios; and the
    functions behind its last three, for single months; and
    _entry_mid_spread, the mid spread a trade was bought at), event_types (which
    input columns hold only a yes or a no), glossary (the Terms link and
    section), input_definitions (the short definition of each input column
    that a panel's row and the pop-up show), pair_features (COLUMN_MEANINGS,
    what each input column handed on as stored holds) and treasury
    (RiskFreeRates, the Treasury bill yields the two ratios subtract).
    plotly.graph_objects is imported inside one function (_plotly), not at
    the top of the module, so a failed import is caught for one build and a
    test can stand in for it; dashboard loads plotly anyway. It imports no module that places orders, serves the
    dashboard or trains a model. Only backtest.py, to build the page, and
    new_models.py, to read what a page says it could not draw, may import it;
    live_dashboard.py serves the file and does not import it.

Notes:
    - The figures are never worked out here, except for the profit chart's
      percent (a replay's value over its first value), the average over the
      months that opens "Old events against new events", each single month's
      money in "By month" (_month_money, which cuts one replay into months
      with dashboard's own ratio functions), and the page's text.
      The forecast scores are read from the results; the money figures come
      from each column's replay through dashboard._point_kpis, the function
      the backtest page uses, so the two pages define them once.
    - The row sets ("all" hours, "monday" and, with saved rules to keep, the
      hours those rules allow) hold the same replays, in which each model may
      buy any pair. So "All hours" and "Mondays 9am" show the same money rows
      and charts, and only the forecast rows and the "Counted" line differ.
      "My rules" also changes the money: _money_points gives it each model's
      replay under the saved rules (ModelResults.rules_replays).
    - What only the single-contract models bring (the cap rows, their own
      table, the cap figures among the "Checks" choices of the two Show menus
      and the sentences about them) is on the page only when the results hold
      such a model. "Settings picked", the other "Checks" choice of By month,
      is there whenever some tested month's model picked settings, whatever
      the model. A cell reads "–" where a figure does not apply to its
      column, and "n/a" where it does and could not be worked out.
    - Every view and every From month's charts are written into the page, and
      all but the default are hidden. The page's one script switches them,
      opens and sorts the pop-up, shows the definition of the row of a SHAP
      panel under the pointer and switches the panels' dots. It writes the
      hidden attribute, a definition's place and a header's sort direction,
      never text. It asks Plotly to resize the charts it reveals (a chart drawn
      while hidden has no width), and to show one kind's dots and row names in
      the SHAP chart. Without the script, or without Plotly, the default view
      still shows.
    - The models' SHAP dots are one chart with a panel for each model, holding
      the dots of both kinds of SHAP value with one kind hidden. A chart of
      dots takes two of the browser's few graphics slots whatever it shows, and
      a page that runs out of them shows blank charts. Browsers commonly allow
      about 16 on a page, so a chart for each of eight models would use them
      all. Every panel has a row for each column of the longest list on the
      chart.
    - A chart gets plain Python lists, never numpy arrays: plotly 6 would
      write an array as base64 text, which the older Plotly the page loads
      from the CDN (config.LIVE_DASHBOARD_PLOTLY_URL) cannot read.
    - Every string that comes from the results is escaped wherever it lands,
      a title attribute and Plotly's text included.
    - The page is written beside its final name and renamed into place, in a
      folder that must already exist.
    - When the models on the page were trained with other choices than config.py
      holds now, a warning under the title says so. A page is a file, so this
      compares with the settings as they were when the page was built.
    - The page also keeps, in a hidden tag near its start (_settings_tag), the
      saved live settings its backtest read. This module compares them with
      nothing: live_dashboard.py does, each time the Models tab is chosen, and
      shows a warning above the page when they are no longer the saved ones.
    - The eleven sections are the rows of _SECTIONS, in page order, each with
      the id and heading its SEC_* and HEADING_* constants give. Only the
      first, "Top 20 input columns", "By month" and "By mid spread" have
      menus; the rest are tables, notes and charts. A
      page with no tested month builds only the sections marked
      without_views: the first (which says no month was tested), "Accuracy
      tests" (whose reports come from a test of its own) and the last
      (which still lists the kinds of model with no results).
    - To add a section: write build(ctx, reg) -> str, add its _Section to
      _SECTIONS in page order and, if it has no use for a page with no
      tested month, leave without_views False.
"""
import html
import json
import logging
import math
import numbers
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any

from . import (
    backtester,
    config,
    dashboard,
    event_types,
    glossary,
    input_definitions,
    pair_features,
    treasury,
)

# ─── Page text ────────────────────────────────────────────────────────────────

PAGE_TITLE = "Models"
NOT_AVAILABLE = "n/a"
# A cell whose figure does not apply to its column, such as a figure on pairs at
# the cap for a pair model; NOT_AVAILABLE is one that applies and could not be
# worked out
NOT_APPLICABLE = "\u2013"
FACTS_SEPARATOR = " · "
FACTS_DATA = "Data through {day}"
FACTS_TRAINED = "trained {moment} UTC"
FACTS_FIRST = "first tested month {month}"
NO_RESULTS = "There are no model results yet, so there is nothing to show."
BAD_SHAPE = ("The saved model results do not have the shape this page expects, so it shows "
             "nothing. Problems found: {total}.")
BAD_SHAPE_MORE = "{more} more are not listed."
BAD_SHAPE_LISTED = 5
PAGE_FAILED = "The page could not be put together ({reason})."
SECTION_FAILED = "The {section} section could not be built ({reason})."
CHARTS_UNAVAILABLE = "the chart library could not be loaded"
CHARTS_FAILED = "The charts from {month} could not be drawn ({reason})."
NOTHING_TESTED = "No month was tested, so there are no results to compare."
NOT_TRAINED_HEADERS = ("Model", "Why it has no results")

# The sections, in page order: each has an id ("sec-<id>") and a heading. All
# eleven are listed here so each id and heading has one definition; _SECTIONS says
# which of them the page builds
SEC_COMPARE, HEADING_COMPARE = "compare", "Models and your saved settings"
SEC_CHOICES, HEADING_CHOICES = "choices", "Training choices"
SEC_PRICE, HEADING_PRICE = "price", "Models against the Kalshi price"
SEC_TESTS, HEADING_TESTS = "tests", "Accuracy tests"
SEC_LEARNED, HEADING_LEARNED = "learned", "Old events against new events"
SEC_ENTRY, HEADING_ENTRY = "entry", "Hourly entry check"
SEC_CALIBRATION, HEADING_CALIBRATION = "calibration", "Calibration"
SEC_INPUTS = "inputs"
# Built once, when the module loads: the figure is a config constant that does
# not change while a run goes on (the inputs lead and the cut read it when the
# page is built, so only a test that patches it can make the two differ)
HEADING_INPUTS = f"Top {config.MODEL_IMPORTANCE_TOP} input columns"
SEC_MONTHS, HEADING_MONTHS = "months", "By month"
SEC_BANDS, HEADING_BANDS = "bands", "By mid spread"
SEC_NOTES, HEADING_NOTES = "notes", "How to read this page"

# The menus. The first From month is the default and is marked as covering
# every tested month; the row sets' words follow config.MODEL_ROW_SETS
FROM_LABEL = "From"
ROWS_LABEL = "Rows"
FROM_ALL_SUFFIX = " (all tested months)"
ROW_LABELS = {"all": "All hours", "monday": "Mondays 9am",
              config.MODEL_ROW_SET_RULES: config.MODEL_RULES_LABELS[config.MODEL_RULES_MINE]}
ROWS_HELP = ("All hours counts every hour in which a pair could be bought (a fixed-rate sample "
             "of those hours). Mondays 9am counts only the weekly Monday 9am Pacific hour the "
             "backtest buys at.")
# Added to the help above when that choice is in the menu
ROWS_HELP_RULES = (" My rules counts only the All hours rows at which your saved rules allow the "
                   "pair: Spread band {band}, Skip if closing within {close}. Categories "
                   "and tags you exclude are left out. The money rows and charts then show each "
                   "model buying only what those rules allow.{tiers}")
# Added after the two above when the results hold single-contract models, whose
# own table counts contracts
ROWS_HELP_SINGLE = (" The single-contract table counts hours of single contracts instead; the "
                    "note under it says which.")

# The metrics table
METRIC_HEADER = "Metric"
SAVED_MARK = " (saved)"
SAVED_READ = "Your saved settings, read {day}"
SAVED_TRADES_MODEL = "Your saved settings trade this model"
# The same two when that model was trained again after the settings were read, so
# the page shows a newer version than the one they trade
OLDER_MARK = " (older version saved)"
OLDER_TRADES_MODEL = "Your saved settings, read {day}, trade an older version"
RANGE_TITLE = "90% range: {low} to {high}, from resampling whole events"
NO_RANGE_TITLE = "No 90% range: too few events"
PRECISION_MISSING = "{na}: the forecast never said buy in these hours"
NO_FIGURE = "{na}: not enough rows"
# What a column shows in a month it has no result for (backtester.ModelView.not_measured)
NOT_MEASURED = "not measured"
NOT_MEASURED_TITLE = "K by days had no values yet when this month began"

# The heading of the table of every model under the saved settings' own rules; other
# texts name that table by it
RULES_HEAD = "Each model under your own rules"

# The notes under the table
HOW_COUNTED = ("The forecast rows count the hours of the Rows menu. Each model's forecast comes "
               "from a model trained only on earlier pairs (walk-forward testing, explained "
               "under How to read this page).{single}{saved} Precision, Recall, F1 and F0.5 count an "
               "hour as one the forecast would buy when it beats the pair's break-even, its cost plus fee. "
               "Hover over a forecast figure to see its 90% range.")
# Added to the line above when the results hold single-contract models; {low} and {cap}
# are config.MODEL_PROBABILITY_BOUNDS
HOW_COUNTED_SINGLE = (" A single-contract model instead learned from earlier single contracts, "
                      "and its forecast for a pair is 1 − (B − A), held between {low} and {cap}, "
                      "where A and B are its chances that the earlier and the later contract "
                      "settle YES.")
# Added to the line above when the saved settings have a column of their own
HOW_COUNTED_SAVED = (" The saved settings' column is scored on the chance those settings "
                     "forecast (1 minus k times the pair's mid spread, the gap between the two "
                     "contracts' middle prices; with per-category k, the k of the pair's "
                     "category and spread band, or of its spread band alone when its series "
                     "has no category), not on a trained model.")
# ... and when they use K by days
HOW_COUNTED_DAYS = (" With K by days saved, each day uses the k measured only on pairs already "
                    "settled by then, and every column leaves out the hours of pairs it gives "
                    "no k.")
MONEY_ROWS_FIXED = ("The money rows, Trades to Sortino ratio, come from each column's replay "
                    "from the From month on, so they do not change with Rows.")
# The same line when there is a My rules choice: in the other views, then in it
MONEY_ROWS_PAIRS = ("The money rows, Trades to Sortino ratio, come from each column's replay "
                    "from the From month on, in which a model may buy any pair. The table "
                    f"“{RULES_HEAD}” below, and My rules under Rows, show each model buying only "
                    "what your rules allow.")
MONEY_ROWS_RULES = ("The money rows, Trades to Sortino ratio, come from each column's replay "
                    "from the From month on. Here each model buys only the pairs your saved "
                    "rules allow.")
COUNTED = "Counted: {rows} from {events}."
COUNTED_WHY = ("Pairs on one event settle together, so the events, not the rows, are the "
               "number of separate outcomes behind each figure.")
NO_ROWS_COUNTED = "No rows counted in this view, so every forecast figure is n/a."
# The same above the single-contract models' table, which counts hours of its own
NO_PAIR_HOURS_COUNTED = ("No pair hours counted in this view, so every forecast figure in the "
                         "first table is n/a.")
SETTINGS_HEAD = "Every column ran with these settings."
# Where kept_settings["source"] says the settings came from, in words
SETTINGS_SOURCES = {
    "saved live defaults": "your saved live settings",
    "the run's own": "this backtest run's own choices (no saved live settings were used)",
}
SAVED_BAND_NOTE = ("The last column is your saved settings as they were on {day} (not as they "
                   "are now); it trades with the same size cap, rebalancing and exclusions "
                   "as the models.")
SAVED_MODEL_NOTE = ("{model} is your saved model. Its money rows replay each month's "
                    "walk-forward model (see How to read this page), not the saved model "
                    "file, which was trained on later data.")
SAVED_MODEL_MISSING = ("Your saved settings trade the {model} model, which has no results here. "
                       "Reason: {why}")
# Why a saved model has no results when the results give no reason of their own: the
# average was not switched on, or the run was not asked for that single-contract model
SAVED_AVERAGE_OFF = "The average of the four pair models was not switched on for this run."
SAVED_CONTRACT_OFF = "This run was not asked to train that model."
SAVED_RULES_NOTE = ("Your saved settings trade the {model} model on only the pairs your own rules "
                    "allow, so the {model} column in the table “" + RULES_HEAD + "” stands for "
                    "them, not this table's. Its money rows replay each month's walk-forward "
                    "model (see How to read this page), not the saved model file, which was "
                    "trained on later data.")
# The same in the My rules view, whose own table holds those replays
SAVED_RULES_NOTE_HERE = ("Your saved settings trade the {model} model on only the pairs your own "
                         "rules allow, so this table's {model} column stands for them. Its money "
                         "rows replay each month's walk-forward model (see How to read this "
                         "page), not the saved model file, which was trained on later data.")
# In place of the three above when the page shows a newer version of that model
OLDER_MODEL_NOTE = ("Your saved settings, read {day}, trade an older version of the {model} model. "
                    "It was trained again since, so every {model} column on this page shows the "
                    "new version, not the one those settings trade.")
NOTHING_SAVED = ("No live settings are saved, so there is no saved-settings column. Save them "
                 "on the Trading tab, and the next full backtest adds a column for them.")
# The table of every model under the saved settings' own rules (RULES_HEAD)
RULES_INTRO = ("Each model again, buying only the pairs your saved rules allow: Spread band {band}, "
               "Skip if closing within {close}. Everything else is as in the first table. This is "
               f"what Model rules “{config.MODEL_RULES_LABELS[config.MODEL_RULES_MINE]}” does on "
               "the Trading tab.")
RULES_TIERS = ("Your Tier floors are left out: a model trades without them.")
RULES_NONE = ("There is no table of the models under your own rules, and no My rules choice under "
              "Rows: {why}.")

# The first table's three rows on pairs the single-contract models price at the model
# cap, the top of config.MODEL_PROBABILITY_BOUNDS. _cap_rows puts the cap ({cap}) and
# how far below the later chance the earlier one may be and still get there ({gap},
# in points) into them
CAP_LABEL = "At the {cap} cap"
CAP_SIZE_LABEL = "Stake on a capped pair"
CAP_STAKE_LABEL = "Share of buying at the cap"
CAP_TIP = ("Share of hours where the forecast is {cap}, the highest chance a model may give. A "
           "single-contract model gets there when its chance for the earlier contract is above "
           "its chance for the later one, or no more than {gap} points below it: 1 − (B − A) is "
           "then {cap} or more. For those models, a high share means the two answers are often "
           "the wrong way round or almost the same.")
CAP_SIZE_TIP = ("How much of the portfolio this model would put on a pair at the cap, on "
                "average, before your size cap. Kelly sizes a pair that looks almost sure to "
                "pay very large.")
CAP_STAKE_TIP = ("Of everything this model would buy with no size cap, the share that goes to "
                 "pairs at the cap. It can be large when the share of hours is small.")
# Ends the first and the last: which hours they are counted on
CAP_HOURS = (" It counts the same hours as the forecast scores, all of them hours at which the "
             "pair could be bought.")
# The same for the stake, an average over some of those hours only
CAP_SIZE_HOURS = (" It averages only the hours at the cap, out of the hours the forecast scores "
                  "count, all of them hours at which the pair could be bought.")
# The hover text of each one's "n/a"
NO_HOURS_COUNTED = "No hours counted"
NO_CAPPED_HOUR = "No hour reached the cap"
NOTHING_TO_BUY = "This model would buy nothing"
# What a cell of theirs says for a share above 0 that one decimal would write as 0.0%
CAP_SMALL_SHARE = "under 0.1%"
# The hover text of a share of hours
CAP_HOURS_COUNT = "{count:,} of {rows:,} hours"

# The single-contract models' table: their forecasts of one contract at a time
CONTRACT_HEAD = "Single-contract models and Kalshi's price"
CONTRACT_SHARE = "Share settled YES"
CONTRACT_SHARE_TIP = ("Of the hours counted, the share whose contract settled YES: the base rate "
                      "the other rows are read against.")
# The rows under its share: each one's label, the ContractView field it shows and what it means
CONTRACT_COUNT_ROWS = (
    ("Hours", "rows", "How many hours of single contracts are behind each figure."),
    ("Contracts", "contracts", "How many contracts those hours are of."),
    ("Events", "events", "How many groups of events those contracts are in. Contracts that can "
                         "settle together are one group, so this is how many separate results "
                         "are behind each figure."),
)
# What it counted, by the Rows menu's choice
CONTRACT_COUNTED = {
    "all": ("Counted: a fixed sample of every hour a tested contract had prices, whether or not "
            "it was in a pair."),
    "monday": ("Counted: the tested contracts' Monday 9am Pacific checkpoint hours, whether or "
               "not they were in a pair."),
    config.MODEL_ROW_SET_RULES: ("Counted: both contracts of each pair hour the first table "
                                 "counts, each contract hour once."),
}
CONTRACT_NOTE = ("{counted} Each figure is one contract's chance of settling YES. The bot only "
                 "ever trades these models as pairs, on the combined chance in the first table. "
                 "A model can beat the price on single contracts and still lose on pairs, "
                 "because much of what it knows about an event is the same for both contracts "
                 "and cancels. Of these two tables only the first tests pairs; "
                 f"“{HEADING_PRICE}” below compares every model with Kalshi's price on pairs.")
CONTRACT_LEFT_OUT = ("Precision, Recall, F1, F0.5 and the money rows are left out, because they "
                     "judge a decision to buy, and the bot never buys one contract alone.")

TBILL_NET = ("Sharpe and Sortino are net of the 8-week Treasury bill yield on the money in open "
             "trades.")
TBILL_NONE = ("Sharpe and Sortino are not net of any Treasury bill yield: no rates were "
              "available.")

# Under each month's charts
# {days} is config.MODEL_LABEL_SETTLE_DAYS (the settlement rule's days)
SET_ASIDE_NONE = "From {start}, the {days}-day settlement rule set aside no pairs."
SET_ASIDE_ONE = ("From {start}, the {days}-day settlement rule set aside 1 pair: its later "
                 "deadline plus {days} days falls after the last day of data ({end}), so it "
                 "has not settled for certain.")
SET_ASIDE_MANY = ("From {start}, the {days}-day settlement rule set aside {pairs:,} pairs: "
                  "their later deadline plus {days} days falls after the last day of data "
                  "({end}), so they have not all settled.")
SET_ASIDE_SAVED = "Your saved settings would have made {trades} in them."
SET_ASIDE_MODEL = ("The models are tested only on the pairs the rule keeps, so there is no "
                   "saved-settings count.")
CHARTS_START = ("Every line starts with nothing held on the first day of the month, from the "
                "same starting value.")
# Said under every month's charts: a model's replay buys only on a day it has a
# forecast for, and the forecasts stop before the last day of data
LAST_DAYS = ("The last days before {end} can show no new trades in a model's column, whatever "
             "the model would have forecast: a trade needs a forecast, and the forecasts end "
             "at the last hour the pair database holds a row for (it holds only pairs that "
             "have settled, and a pair's rows stop before its markets close).")
PROFIT_MISSING = "Profit is not drawn for {columns}: its account started with no money."

# The lower sections: what a section says when a kind of model has nothing in it
NO_FIGURES_FOR = "No {what} for {models}."

# The models against Kalshi's price
PRICE_EMPTY = "The models were not compared with Kalshi's price, so there is nothing to show here."
PRICE_LEAD = ("Kalshi's price is already a forecast: a pair whose two contracts are 30 cents "
              "apart (middle price to middle price) is priced to lose about 30 times in 100. A "
              "model is worth trading only if it beats that. Every forecast below is scored on "
              "the same rows. Log loss decides: it is the average penalty for the chance a "
              "forecast gave to what really happened, and lower is better.")
# What the three simple forecasts are; the saved k's only when one is saved
PRICE_SIMPLE = ("Kalshi's price is 1 minus the pair's gap. Monthly k is 1 minus k times the gap, "
                "with the one k that month's training pairs give (the table at the end).{saved}")
PRICE_SIMPLE_SAVED = " Your saved k is the same with the single k you saved, {k}."
PRICE_BOUGHT_HEADING = "On the purchases your settings would have made"
PRICE_BOUGHT = ("One purchase for each event in the whole test: the first hour at which a live "
                "run starts and your saved rules would have bought one of its pairs. The rules "
                "are {rules}, and the exclusions you saved. Every forecast is scored on these "
                "same purchases, whatever it would have bought itself.")
PRICE_RULE_BAND = "a gap between the YES asks of {low} to {high} cents"
PRICE_RULE_TIERS = "the tier floors"
PRICE_RULE_CLOSE = "no contract closing within {days} days"
PRICE_RULE_NO_CLOSE = "no limit on how soon a contract closes"
PRICE_RULE_K = "a k of {k}"
# Said when something is saved in place of the single k, which still picks
PRICE_NOT_USED = ("{name} is saved, but the single k of {k} picks these purchases: what it "
                  "learned may come from these same months, which would tilt the test.")
# Added for a model saved at All pairs; at My rules the limits are the person's own
PRICE_NOT_USED_MODEL = (" The gap limits and closing rule are the ones model mode trades with, "
                        "which allow every gap and any closing day.")
PRICE_NONE = "There are no purchases to score: {why}."
PRICE_FIRST = ("{first} of them fall in the first hour of the test at which a live run starts, "
               "when every event already running can be bought at once. The next table leaves "
               "them out.")
PRICE_FIRST_HEADING = "Without the first hour's purchases"
PRICE_HOURS_HEADING = "On every tested hour"
PRICE_HOURS = ("Every hour of the tested months at which a pair could be bought, each counting "
               "the same, so events that ran for long count for more here.")
PRICE_COUNTED = "Scored: {rows} from {events}; {paid} of them paid.{left_out}"
PRICE_LEFT_OUT = " Left out for every forecast, because a model had none there: {left_out:,}."
PRICE_HEADERS = ("Forecast", "Log loss", "Against the price", "Brier score",
                 "Against the price", "Accuracy ratio", "Against the price", "Average miss")
PRICE_TIPS = {
    1: "The average penalty for the chance the forecast gave to what happened. Lower is better.",
    2: "The forecast's log loss less the price's, and its 90% range. Below 0 is better than "
       "the price; a range that holds 0 may be luck.",
    3: "The average of (forecast less outcome) squared. Lower is better.",
    4: "The forecast's Brier score less the price's, and its 90% range. Below 0 is better.",
    5: "How well the forecast ranks pairs that paid above pairs that lost: 1 is perfect, 0 a "
       "coin flip.",
    6: "The forecast's accuracy ratio less the price's, and its 90% range. Above 0 is better.",
    7: "The average forecast less the share that paid. Above 0 is too hopeful, below 0 too "
       "gloomy.",
}
PRICE_DIFFERENCE = "{value} ({low} to {high})"
PRICE_MONTHS_HEADING = "Monthly k"
PRICE_MONTHS = ("The k that each tested month's training pairs give: the share that lost "
                "divided by the average gap, held between 0 and 1. Each pair counts about once, "
                "however many hours it ran. A k of 1 is Kalshi's price.")
PRICE_MONTHS_HEADERS = ("Month", "Monthly k", "Average gap", "Share lost", "Training pairs",
                        "Note")
PRICE_MONTHS_WHY = "Set to 1: {why}"
PRICE_NOT_TRAINED = "Not compared, because they have no results: {models}."

# Old events against new events: each month's model on what it learned from
LEARNED_EMPTY = ("No model was scored on the hours it learned from, so there is nothing to show "
                 "here.")
LEARNED_LEAD = ("A model can memorize its training events instead of finding a rule that also "
                "works on new ones. Each month's model is scored here on the hours it learned "
                "from and on the hours of the month it was tested on, beside Kalshi's price on "
                "the same hours. A model that beats the price on the old events and not on the "
                "new ones has memorized them.")
LEARNED_PARTS_NOTE = ("Learned from: the hours the model learned from, without any events kept "
                      "back to calibrate it. For the neural network they include any events it "
                      "kept back to decide when to stop. New month: the tested month's hours. New "
                      "events: those of them whose event had no pair in the model's training. One "
                      "event can have an early pair in training and a later one in the month, and "
                      "the model can look too good on the later one.{single}")
# {single} above, when the results hold single-contract models
LEARNED_PARTS_SINGLE = (" For a single-contract model, Learned from is scored on the pairs whose "
                        "two contracts it learned from, and New events are those whose event had "
                        "no contract in its training, in a pair or not.")
LEARNED_ALL_HEADING = "Every month together"
LEARNED_ALL = ("The model's log loss less the price's, averaged over every month's hours. Below "
               "0, the model beat the price.")
# What the three sets of hours are called, in the order the results hold them
LEARNED_PARTS = ("Learned from", "New month", "New events")
LEARNED_ALL_HEADERS = ("Model", *LEARNED_PARTS)
LEARNED_HEADERS = ("Month", "Hours scored", "Hours", "Events", "Log loss", "Price's log loss",
                   "Brier score", "Price's Brier score", "Accuracy ratio",
                   "Price's accuracy ratio")
LEARNED_TIPS = {
    2: "How many hours were scored, each counting the same.",
    3: "The events those hours belong to.",
    4: "How far the forecasts were from what happened. Lower is better, and one very wrong "
       "forecast costs a lot.",
    6: "The average squared miss. Lower is better.",
    8: "How well the forecasts rank pairs that paid above pairs that lost: 1 is perfect, 0 is "
       "no better than chance.",
}
LEARNED_MISSING = "scores on the hours it learned from"

# The hourly entry check
ENTRY_EMPTY = "No hourly entry check was saved for any model, so there is nothing to show here."
ENTRY_LEAD = ("The replays behind the money rows buy new pairs only at the weekly Monday 9am "
              "checkpoint, but a live run looks at the market every hour. This check goes "
              "through every pair of the tested months hour by hour and asks whether each "
              "model's forecast ever beat the pair's break-even (its cost plus fee), and "
              "whether the pairs it would have bought paid.")
ENTRY_SETS = (("all", "All pairs"),
              ("monday_eligible", "Open at a Monday 9am checkpoint"),
              ("short_lived", "Open only between checkpoints"))
ENTRY_HEADERS = ("Model", "Which pairs", "Pairs", "Events", "Would buy", "Of those, paid",
                 "Of those, % paid", "Mean forecast")
ENTRY_TIPS = {
    2: "The pairs of the tested months in this group.",
    3: "The events those pairs belong to. Pairs on one event settle together.",
    4: "The pairs with an hour in which the forecast beat the pair's break-even, its cost "
       "plus fee.",
    5: "Of the pairs it would have bought, how many paid $1.",
    6: "The pairs that paid divided by the pairs it would have bought. n/a when it would "
       "have bought none.",
    7: "The average forecast at each bought pair's first hour that beat break-even. n/a "
       "when it would have bought none.",
}
ENTRY_NOTE = ("A pair counts once, at the first hour whose forecast beat its break-even. Of "
              "those, % paid is the number of pairs that paid divided by the number it would "
              "have bought, so it differs from the Share paid row at the top of the page, "
              "which counts every hour of its view. Mean forecast is the average forecast at "
              "those first hours: a model that forecasts fairly has a Mean forecast close to "
              "the share of those pairs that paid. Pairs open at some Monday 9am checkpoint are the ones the replays "
              "could buy; the rest were open only between checkpoints. One event's pairs can "
              "fall in both groups, so the groups' events need not add up to the events of all "
              "pairs.")
ENTRY_MISSING = "hourly entry check"

# Calibration
CALIBRATION_EMPTY = ("No calibration figures were saved for any model, so there is nothing to "
                     "show here.")
# {bins} is config.MODEL_CALIBRATION_BINS (the number of equal slices)
CALIBRATION_LEAD = ("This calibration curve plots each model's forecast against how often its "
                    "pairs paid, one point for each of {bins} equal slices of the tested "
                    "months' sampled hours (the hours the All hours view scores) put in order "
                    "of forecast: points on the dashed diagonal were forecast fairly, points "
                    "above it paid more often than forecast and points below it less often.")
CALIBRATION_HOVER_NOTE = ("Hover over a point to see its rows and the events they come from: a "
                          "slice with few events rests on few separate outcomes.")
CALIBRATION_CHART = "Share paid against forecast, by slice of the hours"
CALIBRATION_DIAGONAL = "Forecast equals share paid"
CALIBRATION_HOVER = ("Forecast %{x:.1%}<br>Share paid %{y:.1%}<br>%{customdata[0]:,} rows from "
                     "%{customdata[1]:,} events<extra>%{fullData.name}</extra>")
CALIBRATION_MISSING = "calibration figures"

# The top input columns
INPUTS_EMPTY = "No input columns were saved for any model, so there is nothing to show here."
# {top} is config.MODEL_IMPORTANCE_TOP (the most columns listed for a model)
INPUTS_LEAD = ("The {top} input columns each model leaned on most, heaviest first. {names}, and a "
               "weight is the column's share of the model's total importance. What a model "
               "leaned on is not proof that leaning on it paid. Rest the pointer on a name to "
               "see what it means.")
# What {names} says, by whether the models reshaped their inputs (config.MODEL_RESHAPED_INPUTS)
INPUTS_NAMES = {False: "The names are the pair database's own column names",
                True: "Each is made from the pair database's columns, as the second table says"}
# Added to the first when a single-contract model's columns are listed: its columns are
# stored under the pair database's names with own_ in front
INPUTS_NAMES_SINGLE = ", with own_ in front for a single-contract model"
# Shown under it when the models were trained with a start from the price
# (config.MODEL_PRICE_START): a weight is measured inside the last step, where the price comes in
INPUTS_PRICE_START = ("A weight covers only the model's own part of a forecast. The price every "
                      "forecast starts from is not in it, but it is in Avg. effect and in the "
                      "dots.")
INPUTS_MEANINGS = ("Column", "What it holds")
INPUTS_RANK = "Rank"
INPUTS_COLUMN = "Column"
INPUTS_WEIGHT = "Weight"
INPUTS_ALONE = "Avg. effect"
INPUTS_TOGETHER = "Combined avg. effect"
# What each figure's header says when the pointer rests on it
INPUTS_TIPS = {
    INPUTS_WEIGHT: ("The column's share of the model's total importance. A price the forecast "
                    "starts from is not counted."),
    INPUTS_ALONE: ("Average marginal effect: how far the forecast chance moves, on average, when "
                   "this column goes up by one standard deviation and nothing else changes."),
    INPUTS_TOGETHER: ("Combined average marginal effect: this column goes up by one standard "
                      "deviation, and every other column moves by its correlation with this one "
                      "times its own standard deviation.")}
INPUTS_EFFECTS = ("Avg. effect moves one column up by one standard deviation and leaves the others "
                  "as they are. Combined avg. effect also moves every other column, by its "
                  "correlation with that column times its own standard deviation. Both are in "
                  "points of the forecast chance that a pair pays: +5.0 pts turns a 60% forecast "
                  "into 65%.{single} They say how the model answers, not what would happen in the "
                  "market.")
# {single} above, when a single-contract model's effects are listed
INPUTS_EFFECTS_SINGLE = (" For a single-contract model, both are in points of the chance that "
                         "one contract settles YES.")
INPUTS_YES_NO = ("For a yes-or-no column, one standard deviation is at most half the step from no to "
                 "yes. Random forest and XGBoost read anything up to half-way as a no, so their "
                 "Avg. effect for it is always 0.0 pts. The dots show what such a column really "
                 "does.")
INPUTS_MISSING = "input columns"
EFFECTS_MISSING = "effects"
# The chart of dots (a SHAP beeswarm summary plot, one panel a model)
# The menu above them: the two ways a column's push is worked out, the first the
# one the page opens on, and the line under the menu that says what each means
SHAP_LABEL = "SHAP type"
SHAP_KINDS = {"interventional": "Interventional (each column alone)",
              "conditional": "Conditional (columns move together)"}
SHAP_NOTES = {
    "interventional": "Each column is changed on its own, so only columns the model really uses "
                      "get a push. It can test mixes of values that never happen together.",
    "conditional": "Each column is changed together with the columns that usually move with it. A "
                   "column the model ignores can still get a push, because it moves with one the "
                   "model uses. These are estimates from similar hours of other events, so single "
                   "dots are less steady."}
SHAP_HEADING = "What pushed each forecast up or down (SHAP)"
SHAP_LEAD = ("One dot is one hour of one pair. Right of the line, the column pushed that hour's "
             "forecast up; left of it, down. The columns with the largest average push are at the "
             "top. Each model's panel has its own scale.")
# Added under it when a single-contract model has a panel
SHAP_SINGLE = ("In a single-contract model's panel, one dot is one hour of one contract, and the "
               "push is on that contract's chance of settling YES. In a pair, a higher chance for "
               "contract A raises the pair's chance and a higher one for contract B lowers it.")
SHAP_COLOURS = ("Low value of the column", "High value", "No value")
SHAP_AXIS = "Push on the forecast (points)"
SHAP_HOVER = "Value %{customdata}<br>Push %{x:.1f} pts<extra></extra>"
SHAP_ROWS = ("Rest the pointer on a row to see what its column means. Contract A has the earlier "
             "deadline, contract B the later. A price is halfway between the best offers to buy "
             "and to sell. In a formula, ln is the natural logarithm.")
INPUT_FORMULA = "Formula:"
SHAP_MISSING = "SHAP values"
# The pop-up with every input column
ALL_INPUTS_LINK = "see this data for all inputs"
ALL_INPUTS_TITLE = "All input columns"
ALL_INPUTS_LEAD = ("Every column the models read. Click a column header to sort by it, and again to "
                   "turn the order round. Rest the pointer on a name to see what it holds.")
ALL_INPUTS_CLOSE = "Close"
ALL_INPUTS_ID = "all-inputs"

# By month
MONTHS_EMPTY = ("No month-by-month figures were saved for any model, so there is nothing to "
                "show here.")
MONTHS_LABEL = "Show"
MONTHS_HEADER = "Month"
# A last month the data does not cover whole
MONTHS_PART = "{month} (to {day})"
# The menu's groups; each figure is a row of the first table, by its key
MONTHS_ACCURACY = ("Accuracy", ("accuracy_ratio", "precision", "recall", "f1", "f0_5"))
MONTHS_LOSS = ("Loss", ("brier_score", "log_loss"))
MONTHS_RETURN = "Return, under your rules"
MONTHS_SCORED = "{rows} from {events}"
MONTHS_FORECAST_NOTE = ("Each month is scored on its own hours only, the same hours in every "
                        "column. Hover over a month for how many, and over a figure for its 90% "
                        "range.")
MONTHS_MONEY_NOTE = ("Every column buys only what your saved rules allow. Each is one account that "
                     "opens on {start} and is never reset, so a month starts with what the "
                     "months before it left. {price} buys nothing: as a forecast it never beats "
                     "a pair's cost plus fee.")
MONTHS_NO_RULES = ("The menu has no return figures: no live settings are saved, so there are no "
                   "rules of yours to trade under.")
MONTHS_REVERSED_NOTE = ("Calibration reversed a model's ranking in: {months}. On the newest "
                        "events, kept back from its training, the pairs it ranked highest did "
                        "worse than the pairs it ranked lowest.")
# The group of both Show menus that only the single-contract models bring
CHECKS_GROUP = "Checks"
# Under each figure on pairs at the cap, by month and by mid spread
CAP_NOTE = ("Each row counts its own hours only. Only the single-contract models have this "
            "figure.")
CAP_SIZE_NOTE = ("Averaged over the row's hours at the cap only. n/a: no hour reached the cap. "
                 "Only the single-contract models have this figure.")
# "Settings picked" by month: the settings training picked for each month's model
PICKED_LABEL = "Settings picked"
PICKED_TIP = "The settings each model used that month, picked on held-back events."
PICKED_MISSING = "No settings were recorded for this month"
# A model that had nothing picked keeps its shipped settings, and one with no settings
# to choose from reads "fixed": PICK_NO_SETTINGS is the reason model_lab records then
PICKED_SHIPPED = "shipped"
PICKED_FIXED = "fixed"
PICKED_FIXED_TIP = "This model has no settings to pick"
PICK_NO_SETTINGS = "it has no settings to pick"
# A network whose training stopped when its held-back events said to
PICKED_OWN_STOP = "own stop"
# What a picked cell says on hover, by the rule the pick records: the lowest score
# ("best"), or the choice closest to the price among those not clearly worse
# ("one_standard_error"), and then what the other rule would have picked
PICK_LOWEST = ("Lowest log loss of {tried} tried: {score} on {events} held-back events, worth "
               "{worth} equal ones. {near}")
PICK_CAUTIOUS = ("Log loss {score} on {events} held-back events, worth {worth} equal ones, of "
                 "{tried} tried. {near}")
PICK_NONE_NEAR = "Every other could be told apart from {than}."
PICK_ONE_NEAR = "1 other could not be told apart from {than}."
PICK_MANY_NEAR = "{near} others could not be told apart from {than}."
PICK_OTHER_CAUTIOUS = " The cautious rule would have taken {other}."
PICK_OTHER_LOWEST = " The lowest score would have taken {other}."
# The note under the table; {fraction} and {events} are config.MODEL_VALIDATION_SHARE
# and config.MODEL_MIN_VALIDATION_EVENTS
PICKED_NOTE = ("Each month's settings were picked on that month's held-back events: about the "
               "newest {fraction} of what was known before the month, and at least {events} event "
               "groups are held back. A cell can show fewer, because only groups with hours to "
               "score count.")
PICKED_BY_LOWEST = (" The setting with the lowest log loss there was taken. Point at a cell to "
                    "see how many other settings could not be told apart from it.")
PICKED_BY_CAUTION = (" Of the settings not clearly worse than the best, the one closest to the "
                     "price was taken. Point at a cell to see how many other settings could not "
                     "be told apart from the best.")
# A share in words; a share with none reads as a percent
_FRACTION_WORDS = {0.5: "half", 0.25: "quarter", 0.2: "fifth", 0.1: "tenth"}

# By mid spread
BANDS_EMPTY = "No figures by mid spread were saved, so there is nothing to show here."
BANDS_LABEL = "Show"
BANDS_HEADERS = ("Mid spread", "Events", "Share paid")
BANDS_TIPS = ("The gap between the two contracts' middle prices, later less earlier.",
              "Pairs on one event settle together, so this is how many separate results the row has.",
              "Of the hours counted, the share whose pair paid.")
BANDS_BAND = "{low}\u2013{high}%"
BANDS_RETURN = "Money, buying any pair"
BANDS_LEAD = ("Every tested month together, split by the pair's mid spread: Kalshi's own chance, in "
              "percent, that the event happens between the two deadlines, which is when the pair "
              "loses. A wider spread is a riskier pair.")
BANDS_FORECAST_NOTE = ("Compare across a row, not down a column: how many pairs pay changes from row "
                       "to row, and that alone moves most scores. Hover over a mid spread for how "
                       "many hours were scored, and over a figure for its 90% range.")
BANDS_MONEY_NOTE = ("A trade counts in the row of its mid spread on the day it was bought. Each model "
                    "could buy any pair{saved}. {price} buys nothing: as a forecast it never beats a "
                    "pair's cost plus fee.")
BANDS_MONEY_SAVED = "; {name} bought only what your saved rules allow"
BANDS_NOT_MEASURED = "K by days had no values yet when the first month began"

# Training choices
CHOICES_LEAD = ("How the models on this page were trained, beside your settings when the page was "
                "built. Changed settings have no results here until the models are trained again.")
CHOICES_HEADERS = ("Choice", "These results", "Your settings")
CHOICES_STALE = ("These results are out of date. Your training settings have changed since these "
                 "models were trained: {what}. Run the command under Training choices to update "
                 "this page.")
# The command that brings only the models up to date, and what it does
CHOICES_COMMAND = ("After you change how the models are trained, run this in the project's folder. "
                   "It trains only the models that changed and adds their results to the last full "
                   "backtest, or says why a full backtest is needed instead.")
CHOICES_CHANGED = "{name}, was \u201c{then}\u201d, now \u201c{now}\u201d"
CHOICES_START = ("Starts from", "Nothing", "Kalshi's price")
CHOICES_CALIBRATED = ("Calibrated on", "Newest events", "Every event")
CHOICES_SETTINGS = ("Model settings", "Standard", "Simpler, for few events")
# What Model settings reads when they were picked month by month (_choice_rows)
CHOICES_PICKED = "Picked each month"
CHOICES_INPUTS = ("Input columns", "As stored", "Reshaped")
CHOICES_AVERAGE = ("Average of the four pair models", "Off", "On")
CHOICES_ROWS = "Training rows"
CHOICES_ROW_LABELS = {"hour": "Every hour equal", "pair_planned": "One vote a pair",
                      "pair_event_root": "One vote a pair, less if its event has more",
                      "pair_event": "One vote a pair, shared by its event",
                      "pair_capped": "A few rows a pair",
                      "pair_leaf": "One vote a pair, larger forest leaves"}

# Accuracy tests
TESTS_LEAD = ("Tests of the models on past purchases, newest first. They are separate from the "
              "backtest's figures on this page, and can cover other months and changes that are "
              "switched off.")
TESTS_EMPTY = "No accuracy test has been run, so there is nothing to show here."
TESTS_WRITTEN = "Written {day}"
TESTS_NO_FOLDER = "The accuracy tests' folder could not be read ({reason})."
TESTS_UNREADABLE = "The report {name} could not be read ({reason})."

# How to read this page
NOTES_WALK = ("Walk-forward testing. A model is trained at the start of each tested month on "
              "the pairs whose later deadline passed at least {days} days before that month "
              "began, with both contracts settled. It is calibrated on {calibrated_on}, then "
              "tested on that month's hours only. {counted}, and the rows "
              "cover only hours in which the pair could be bought.{single}")
# {single} above, when the results hold single-contract models; {days} as above
NOTES_WALK_SINGLE = (" A single-contract model follows the same rule with single contracts, in "
                     "a pair or not: it learns from those whose own deadline passed at least "
                     "{days} days before that month began and that had settled by then. Its rows "
                     "are hours at which the contract had prices, whether or not a pair could be "
                     "bought.")
NOTES_NEWEST = "its newest events"
NOTES_EVERY = "every event it learned from"
NOTES_CHANGE = "Switched on when these models were trained: {what}"
NOTES_MONDAY = ("The Monday checkpoint. The money rows replay the backtest's own simulator, "
                "which buys new pairs at the weekly Monday 9am Pacific checkpoint. Every "
                "model column trades from its first tested month, with nothing held before "
                "the From month.")
NOTES_EVENTS = ("Few separate outcomes. Pairs on one event settle together, so the models "
                "learn from few outcomes{about}.{single} Expect modest results and wide ranges.")
# {single} above, when the results hold single-contract models
NOTES_EVENTS_SINGLE = (" A single-contract model learns from more contracts, paired or not, but "
                       "contracts that can settle together still count as one.")
NOTES_EVENTS_ABOUT = " (about {events:,} training events for the latest tested month's model)"
FINAL_HEADING = "The final model files"
FINAL_NONE = "No final model file was built."
FINAL_LEAD = ("A final model file is built the same way as each tested month's model, but at "
              "the latest date (the last day of data) instead of the start of a month. This "
              "page lists the files. A live run trades with one only once it is picked under "
              "Model on the dashboard's Trading tab and saved.")
FINAL_HEADERS = ("Model", "File", "Trained (UTC)", "Data through")
NOT_TRAINED_HEADING = "Models with no results"
NOT_TRAINED_LEAD = "These kinds of model have no results on this page, for the reason shown."

# ─── Chart looks ──────────────────────────────────────────────────────────────

# Okabe-Ito colours, which stay apart for readers who see colour differently,
# one for each kind of model in every chart and every month. A single-contract
# kind has its pair kind's colour, and its line is dotted (_column_style); the
# saved settings' column is a dark grey dashed line
_KIND_COLORS = {"logit": "#0072B2", "random_forest": "#E69F00", "xgboost": "#009E73",
                "neural_network": "#CC79A7", config.MODEL_AVERAGE_KIND: "#D55E00"}
# A kind of model with no colour of its own yet
_OTHER_KIND_COLOR = "#56B4E9"
_SAVED_COLOR = "#4d4d4d"
_INK = "#0b0b0b"
_GRID = "#e1e0d9"
_PLOT_CONFIG = {"displaylogo": False, "responsive": True}
# A chart's height in pixels, its legend and axis titles included
_CHART_HEIGHT = 380
# The Calibration chart's height in pixels. Its legend sits above the plot and takes four
# rows with nine models at the chart's full width, more on a narrow page, so at the
# account charts' 380 px the plot itself would be under 200 px tall
_CALIBRATION_HEIGHT = 440
# The chart of dots: the height of one input column's row and of everything else,
# in pixels, how many slices of the width dots are stacked in, and how far from
# its row's middle a dot may sit, as a share of the row
_SWARM_ROW, _SWARM_REST, _SWARM_SLICES, _SWARM_REACH = 23, 88, 90, 0.42
# The least width of one model's panel in the row of dot charts, in pixels, names
# included; what one character of a row's name takes in the 11 px fixed-width type the
# names are set in; and the least room a panel's dots and its axis title need
_SWARM_CELL = 420
_SWARM_NAME_PX = 6.7
_SWARM_DOTS = 205
# The chart's element id, and the fixed-width type its rows' names are set in, so their
# width is known when the page is built
_SWARM_CHART = "chart-shap"
_SWARM_FONT = "Menlo, Consolas, monospace"
# A dot's colour, from the column's lowest values to its highest, as SHAP charts
# are usually drawn, and grey where the row has no value
_SWARM_COLOURS = ((0.0, "#257de0"), (0.5, "#9a5bb5"), (1.0, "#ec4647"))
_SWARM_EMPTY = "#a8a8a8"
_MONEY_FORMAT = "%{x|%b %-d, %Y}<br>%{y:$,.0f}<extra>%{fullData.name}</extra>"
_PROFIT_FORMAT = "%{x|%b %-d, %Y}<br>%{y:.1f}%<extra>%{fullData.name}</extra>"
# The longest reason shown for a failure
_REASON_MAX_CHARS = 200

# The class of a table row that begins a group of rows
_GROUP_START = ' class="group-start"'

_MONTH_NAMES = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov",
                "Dec")
_SCRIPT_ID = "model-page-script"

_CSS = """
body { font-family: sans-serif; color: #0b0b0b; background: #ffffff; margin: 0;
       padding: 0 16px 48px 16px; }
main { max-width: 1200px; margin: 0 auto; }
[hidden] { display: none !important; }
h1 { font-size: 26px; margin: 20px 0 4px 0; }
h2 { font-size: 22px; margin: 40px 0 8px 0; padding-bottom: 8px;
     border-bottom: 2px solid #E0E0E0; scroll-margin-top: 16px; }
h3 { font-size: 16px; margin: 16px 0 2px 0; }
p { font-size: 14px; line-height: 1.4; margin: 6px 0; }
.note { color: #52514e; font-size: 13px; }
.warn { background: #fff4d6; border: 1px solid #eda100; padding: 8px 12px;
        border-radius: 4px; }
.menus { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 28px;
         margin: 12px 0 4px 0; }
.menus label { font-size: 14px; font-weight: bold; margin-right: 8px; }
.menus select { font-size: 14px; padding: 4px 8px; }
.scroll { overflow-x: auto; }
table { font-size: 14px; border-collapse: collapse; margin: 12px 0; width: 100%; }
caption { text-align: left; color: #52514e; font-size: 13px; padding: 4px 0; }
th { padding: 6px 12px; text-align: left; background: #E3F2FD; }
td { padding: 5px 12px; vertical-align: top; border-top: 1px solid #E0E0E0; }
td.num, th.num { text-align: right; }
th[title], td[title], th[aria-describedby], td[aria-describedby] { cursor: help; }
tr.money-start th, tr.money-start td, tr.group-start td { border-top: 2px solid #9e9e9e; }
th.group { text-align: center; border-left: 1px solid #ffffff; }
.sub { display: block; font-size: 11px; font-weight: normal; color: #52514e; }
.chart-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
.chart-grid > div { min-width: 0; }
@media (max-width: 899px) { .chart-grid { grid-template-columns: 1fr; } }
.chart-one { max-width: 760px; }
.command { font-size: 13px; background: #f5f5f5; border: 1px solid #E0E0E0; border-radius: 4px;
           padding: 8px 12px; overflow-x: auto; user-select: all; }
details { border: 1px solid #E0E0E0; border-radius: 4px; padding: 8px 12px; margin: 10px 0; }
summary { cursor: pointer; font-size: 14px; line-height: 1.4; }
/* Wider than the text above it, as far as the window allows */
.wide { margin: 0 calc(50% - min(50vw - 24px, 900px)); }
/* The chart of dots keeps its own width, and this box scrolls it sideways */
.swarms { overflow-x: auto; }
.key { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; font-size: 13px;
       color: #52514e; margin: 8px 0; }
.key .ramp { width: 90px; height: 10px; border-radius: 5px; }
.key .dot { width: 10px; height: 10px; border-radius: 5px; margin-left: 16px; }
/* What a row of dots or a table's name means, beside the pointer and never in its way */
.tip { position: fixed; z-index: 5; box-sizing: border-box; width: 330px; padding: 8px 12px;
       background: #ffffff; border: 1px solid #9e9e9e; border-radius: 4px;
       box-shadow: 0 2px 8px rgba(0, 0, 0, 0.25); pointer-events: none; }
.tip p { font-size: 13px; margin: 4px 0 0 0; }
td.num { white-space: nowrap; }
.tight th, .tight td { padding: 5px 7px; font-size: 13px; }
/* A column's name stands clear of the figures of the model before it */
.wide.tight td:not(.num), .wide.tight tr + tr th:not(.num) { padding-left: 18px; }
/* The rank stays in view while the columns beside it scroll under it */
th.rank, td.rank { position: sticky; left: 0; background: #ffffff; }
button.link { background: none; border: 0; padding: 0; font: inherit; font-size: 14px;
              color: #0b57d0; text-decoration: underline; cursor: pointer; }
dialog { width: min(96vw, 1500px); max-height: 90vh; padding: 0; border: 1px solid #9e9e9e;
         border-radius: 6px; }
dialog::backdrop { background: rgba(0, 0, 0, 0.45); }
dialog[open] { display: flex; flex-direction: column; }
.dialog-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px;
              padding: 12px 16px; border-bottom: 1px solid #E0E0E0; }
.dialog-top h3 { margin: 0; }
.dialog-table { overflow: auto; }
.dialog-table table { margin: 0; border-collapse: separate; border-spacing: 0; }
.dialog-table thead { position: sticky; top: 0; z-index: 2; }
.dialog-table tbody th { position: sticky; left: 0; background: #ffffff; font-weight: normal;
                         border-top: 1px solid #E0E0E0; }
th button { font: inherit; background: none; border: 0; padding: 0; cursor: pointer; color: inherit; }
th[aria-sort="ascending"] button::after { content: " \\25B2"; font-size: 10px; }
th[aria-sort="descending"] button::after { content: " \\25BC"; font-size: 10px; }
ul.how { margin: 8px 0; padding-left: 22px; }
ul.how li { font-size: 14px; line-height: 1.4; margin: 6px 0; }
"""

# The page's one script. It switches views, switches the chart of dots between its
# two kinds of dots, opens and sorts the pop-up, and shows what the row of a panel
# of dots, or the name in a table, under the pointer means. It writes the hidden
# attribute, a tip's place and a header's sort direction, never any text, and
# moves a tip into the pop-up when the name is in there. It asks Plotly to resize
# the charts of a view it reveals (a chart drawn while hidden has no width), and
# to show one kind's dots and row names in the chart of dots. It still switches views
# and definitions if Plotly did not load; it only skips those two. It reads the
# menus when it starts, so a browser that kept a menu at its old choice still
# shows what matches. __CONFIG__ is replaced by what the sections registered.
_SCRIPT = """(function () {
  var cfg = __CONFIG__;
  function byId(id) { return document.getElementById(id); }
  function resize(ids) {
    if (typeof Plotly === 'undefined' || !Plotly.Plots) { return; }
    ids.forEach(function (id) {
      var el = byId(id);
      if (el) { try { Plotly.Plots.resize(el); } catch (e) { /* a chart that is not drawn */ } }
    });
  }
  function apply(panel) {
    var chosen = panel.selects.map(function (id) {
      var el = byId(id);
      return el ? el.value : '';
    });
    panel.views.forEach(function (view) {
      var div = byId(view.div);
      if (!div) { return; }
      var match = view.use.every(function (i, n) {
        return view.key[n].split(' ').indexOf(chosen[i]) >= 0;
      });
      div.hidden = !match;
      if (match) { resize(view.charts); }
    });
  }
  function sortRows(body, heads, index) {
    var words = index === 0;
    var was = heads[index].getAttribute('aria-sort');
    var down = was === 'none' ? !words : was === 'ascending';
    var rows = Array.prototype.slice.call(body.rows);
    rows.sort(function (a, b) {
      var x = a.cells[index].getAttribute('data-v');
      var y = b.cells[index].getAttribute('data-v');
      if (x === null || y === null) { return (x === null ? 1 : 0) - (y === null ? 1 : 0); }
      var order = words ? (x < y ? -1 : x > y ? 1 : 0) : x - y;
      return down ? -order : order;
    });
    rows.forEach(function (row) { body.appendChild(row); });
    heads.forEach(function (head, i) {
      head.setAttribute('aria-sort', i !== index ? 'none' : down ? 'descending' : 'ascending');
    });
  }
  cfg.popups.forEach(function (id) {
    var dialog = byId(id), body = byId(id + '-rows'), heads = [];
    byId(id + '-open').addEventListener('click', function () { dialog.showModal(); });
    byId(id + '-close').addEventListener('click', function () { dialog.close(); });
    dialog.addEventListener('close', hideTip);
    for (var i = 0; byId(id + '-head-' + i); i += 1) { heads.push(byId(id + '-head-' + i)); }
    heads.forEach(function (head, index) {
      head.addEventListener('click', function () { sortRows(body, heads, index); });
    });
  });
  // The box showing, and the panel of dots it was put up for (two panels may show one box)
  var shown = null, shownPanel = -1;
  function hideTip() {
    if (shown) { shown.hidden = true; shown = null; }
  }
  // Shows a tip with its top at under, or its bottom at over where the window ends too soon
  function placeTip(tip, host, left, over, under) {
    if (tip.parentNode !== host) { host.appendChild(tip); }
    tip.hidden = false;
    shown = tip;
    var fits = under + tip.offsetHeight <= window.innerHeight;
    tip.style.left = Math.max(Math.min(left, window.innerWidth - tip.offsetWidth - 8), 8) + 'px';
    tip.style.top = Math.max(fits ? under : over - tip.offsetHeight, 8) + 'px';
  }
  function showTip(chart, entry, x, y) {
    var plot = null, panel = -1;
    // The panel under the pointer: the first whose dots end at or right of it
    entry.plots.some(function (id, i) {
      var area = chart.querySelector('.nsewdrag[data-subplot="' + id + '"]');
      if (!area) { return false; }
      plot = area.getBoundingClientRect();
      panel = i;
      return x <= plot.right;
    });
    if (panel < 0) { return; }
    var tips = entry.views[byId(entry.select).value].tips[panel];
    var high = plot.height / tips.length;
    // The rows start a tenth of a row below the plot's top (_swarm_chart's range)
    var row = Math.max(Math.floor((y - plot.top) / high - 0.1), 0);
    var tip = y > plot.bottom ? null : byId(tips[row]);
    if (tip === shown && panel === shownPanel) { return; }
    hideTip();
    if (!tip) { return; }
    var over = plot.top + (row + 0.1) * high - 14;
    shownPanel = panel;
    // The box starts where the strip of names left of the dots does
    placeTip(tip, document.body, plot.left - entry.names_px, over, over + high + 28);
  }
  function draw(entry) {
    var view = entry.views[byId(entry.select).value];
    hideTip();
    if (typeof Plotly === 'undefined' || !Plotly.update) { return; }
    try {
      Plotly.update(byId(entry.chart), {visible: view.visible}, view.names);
    } catch (e) { /* a chart that is not drawn */ }
  }
  cfg.tips.forEach(function (entry) {
    var chart = byId(entry.chart), menu = byId(entry.select);
    chart.addEventListener('mousemove', function (event) {
      showTip(chart, entry, event.clientX, event.clientY);
    });
    chart.addEventListener('mouseleave', hideTip);
    menu.addEventListener('change', function () { draw(entry); });
    // Each chart is drawn showing the first choice of its menu
    if (menu.value !== Object.keys(entry.views)[0]) { draw(entry); }
  });
  var named = document.querySelectorAll('[aria-describedby^="tip-"]');
  Array.prototype.forEach.call(named, function (cell) {
    cell.addEventListener('mouseenter', function () {
      hideTip();
      var tip = byId(cell.getAttribute('aria-describedby')), at = cell.getBoundingClientRect();
      // An open pop-up covers everything outside it, so a tip shown in it must sit inside it
      placeTip(tip, cell.closest('dialog') || document.body, at.left, at.top - 6, at.bottom + 6);
    });
    cell.addEventListener('mouseleave', hideTip);
  });
  if (cfg.tips.length || named.length) { window.addEventListener('scroll', hideTip, true); }
  cfg.panels.forEach(function (panel) {
    panel.selects.forEach(function (id) {
      var el = byId(id);
      if (el) { el.addEventListener('change', function () { apply(panel); }); }
    });
    apply(panel);
  });
})();"""


# ─── Small helpers ────────────────────────────────────────────────────────────

def _esc(value: Any) -> str:
    """
    Escape a value for use as HTML text or inside a double-quoted attribute.

    Args:
        value (Any): Anything; it is shown as text.

    Returns:
        str: The text with &, <, > and quotes escaped.
    """
    return html.escape(str(value), quote=True)


def _plot_text(value: Any) -> str:
    """
    Make a name safe to hand to Plotly as a label or hover text.

    Plotly reads a few HTML tags in its labels (bold, line breaks). A column's
    name can come from the saved settings, so < and > are written as entities,
    which Plotly shows as the plain characters, and & is written as an entity
    too so it is read as an ampersand.

    Args:
        value (Any): The text.

    Returns:
        str: The text with &, < and > escaped (quotes are left alone).
    """
    return html.escape(str(value), quote=False)


def _one_line(exc: BaseException) -> str:
    """
    Describe an exception on one short line.

    Args:
        exc (BaseException): The exception.

    Returns:
        str: "<type>: <first line of its message>", at most _REASON_MAX_CHARS long.
    """
    message = str(exc).strip()
    text = message.splitlines()[0] if message else ""
    line = f"{type(exc).__name__}: {text}" if text else type(exc).__name__
    return line[:_REASON_MAX_CHARS]


def _plotly() -> Any:
    """
    Import plotly's graph objects.

    Imported here, not at the top of the module, so a failure to load it is
    caught for one build (the page then says its charts are unavailable) and a
    test can stand in for it. The dashboard module loads plotly when it is
    imported, so this does not keep plotly out of the process.

    Returns:
        module: plotly.graph_objects.
    """
    import plotly.graph_objects as go  # local: only a page that draws charts needs it
    return go


def _real(value: Any) -> float | None:
    """
    Read a value as a finite real number.

    Args:
        value (Any): Anything.

    Returns:
        float | None: The number as a float, or None for None, a bool, text, a
            NaN or an infinity.
    """
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _is_day(value: Any) -> bool:
    """
    Whether a value is a calendar day (a date that carries no time of day).

    Args:
        value (Any): Anything.

    Returns:
        bool: True for a datetime.date that is not a datetime.
    """
    return isinstance(value, date) and not isinstance(value, datetime)


def _month_text(day: date) -> str:
    """
    Write a day's month as "Sep 2026" (English, whatever the computer's language).

    Args:
        day (date): A day.

    Returns:
        str: The month's short name and the year.
    """
    return f"{_MONTH_NAMES[day.month - 1]} {day.year}"


def _day_text(day: date, through: Any = None) -> str:
    """
    Write a day as "Dec 17", with the year when it is not the data's year.

    Args:
        day (date): The day.
        through (Any): The last day of data, or None; the year is left out when
            the day is in the same year as it.

    Returns:
        str: For example "Dec 17", or "Dec 17, 2025" when the data's year is not 2025.
    """
    text = f"{_MONTH_NAMES[day.month - 1]} {day.day}"
    if _is_day(through) and through.year == day.year:
        return text
    return f"{text}, {day.year}"


def _full_day_text(day: date) -> str:
    """
    Write a day with its year, as "Dec 17, 2026" (English, whatever the computer's language).

    Args:
        day (date): A day.

    Returns:
        str: The day's month name, day of the month and year.
    """
    return f"{_MONTH_NAMES[day.month - 1]} {day.day}, {day.year}"


def _moment_text(moment: datetime) -> str:
    """
    Write a moment as "Dec 17, 2026 15:20", to the minute, in the zone it is held in.

    Args:
        moment (datetime): A moment; the results hold theirs in UTC.

    Returns:
        str: The day with its year, then the hour and minute.
    """
    return f"{_full_day_text(moment)} {moment.hour:02d}:{moment.minute:02d}"


def _noun(count: int, word: str) -> str:
    """
    Write a count and its noun, with a thousands comma.

    Args:
        count (int): The count.
        word (str): The singular noun.

    Returns:
        str: For example "1 row" or "45,880 rows".
    """
    return f"{count:,} {word}" if count == 1 else f"{count:,} {word}s"


def _note(text: str, css: str = "note") -> str:
    """
    A paragraph.

    Args:
        text (str): Its text, escaped here.
        css (str): Its class: "note" (grey) or "warn" (amber box).

    Returns:
        str: HTML.
    """
    return f'<p class="{css}">{_esc(text)}</p>'


def _num_class(index: int, numeric: tuple) -> str:
    """
    The class attribute of a cell in a column that may be right-aligned.

    Args:
        index (int): The column's index.
        numeric (tuple): The indexes of the columns to right-align.

    Returns:
        str: ' class="num"' for a numeric column, else "".
    """
    return ' class="num"' if index in numeric else ""


def _tip(text: str | None) -> str:
    """
    The title attribute that gives a cell its hover text.

    Args:
        text (str | None): The hover text, or None for none.

    Returns:
        str: ' title="..."' with the text escaped, or "" for none.
    """
    return f' title="{_esc(text)}"' if text else ""


def _table(headers: tuple, rows: list[list[str]], *, numeric: tuple = (),
           tips: dict[int, str] | None = None, starts: tuple = ()) -> str:
    """
    A table whose every cell is escaped.

    Args:
        headers (tuple): Column headers.
        rows (list[list[str]]): Rows of cell text.
        numeric (tuple): Indexes of columns to right-align.
        tips (dict[int, str] | None): Hover text for the headers, by column
            index; None for none.
        starts (tuple): Indexes of the rows that begin a new group, which get
            a line above them.

    Returns:
        str: HTML for the table.
    """
    tips = tips or {}
    head = "".join(f'<th scope="col"{_num_class(i, numeric)}{_tip(tips.get(i))}>{_esc(h)}</th>'
                   for i, h in enumerate(headers))
    body = "".join(
        f'<tr{_GROUP_START if n in starts else ""}>'
        + "".join(f"<td{_num_class(i, numeric)}>{_esc(c)}</td>" for i, c in enumerate(row))
        + "</tr>"
        for n, row in enumerate(rows))
    return f'<div class="scroll"><table><tr>{head}</tr>{body}</table></div>'


# ─── How each figure is written ───────────────────────────────────────────────

def _rounded(value: float, digits: int) -> float:
    """
    Round a number, turning a negative zero into zero.

    Args:
        value (float): The number.
        digits (int): The decimals to keep.

    Returns:
        float: The rounded number; never -0.0, so a tiny negative figure is not
            written "-0.00".
    """
    result = round(value, digits)
    return 0.0 if result == 0 else result


def _two(value: float) -> str:
    """
    Write a figure with 2 decimals.

    Args:
        value (float): The figure.

    Returns:
        str: For example "0.31".
    """
    return f"{_rounded(value, 2):.2f}"


def _three(value: float) -> str:
    """
    Write a figure with 3 decimals.

    Args:
        value (float): The figure.

    Returns:
        str: For example "0.187".
    """
    return f"{_rounded(value, 3):.3f}"


def _share(value: float) -> str:
    """
    Write a share between 0 and 1 as a percent with 1 decimal.

    Args:
        value (float): The share.

    Returns:
        str: For example "42.3%".
    """
    return f"{_rounded(value * 100, 1):.1f}%"


def _points(value: float) -> str:
    """
    Write a change in a chance as signed points with 1 decimal.

    Args:
        value (float): The change as a fraction (0.123 is 12.3 points).

    Returns:
        str: For example "+12.3 pts" or "-4.2 pts"; "0.0 pts" for no change.
    """
    points = _rounded(value * 100, 1)
    return "0.0 pts" if points == 0 else f"{points:+.1f} pts"


def _signed_share(value: float) -> str:
    """
    Write a change as a signed percent with 1 decimal.

    Args:
        value (float): The change as a fraction (0.123 is 12.3%).

    Returns:
        str: For example "+12.3%" or "-4.2%"; "0.0%" for no change.
    """
    percent = _rounded(value * 100, 1)
    return "0.0%" if percent == 0 else f"{percent:+.1f}%"


def _dollars(value: float) -> str:
    """
    Write dollars with a thousands comma and no cents.

    Args:
        value (float): The amount.

    Returns:
        str: For example "$1,123" or "-$50".
    """
    whole = round(value)
    return f"-${-whole:,}" if whole < 0 else f"${whole:,}"


def _whole(value: float) -> str:
    """
    Write a count with a thousands comma.

    Args:
        value (float): The count.

    Returns:
        str: For example "1,234".
    """
    return f"{round(value):,}"


@dataclass(frozen=True)
class _Row:
    """
    One row of a table, or one figure of a Show menu.

    Attributes:
        key (str): The row's key: a config.MODEL_METRICS name for a forecast
            row, a _point_kpis key for a money row, the field a figure on pairs
            at the cap is read from (_cap_rows), or "picked".
        label (str): The row's label.
        write (Callable[[float], str]): Writes a figure of this row.
        tip (str): The row label's hover text: what the row means.
        missing (str): The hover text of a cell whose figure could not be
            worked out (empty for a money row, which never has one to explain).
        needs_trades (bool): For a money row, True when the replay's figure
            means nothing without a trade, so it reads n/a for a replay that
            made none.
    """
    key: str
    label: str
    write: Callable[[float], str]
    tip: str
    missing: str = ""
    needs_trades: bool = False


# The forecast rows, in the order of config.MODEL_METRICS (a test holds them equal)
_FORECAST_ROWS = (
    _Row("accuracy_ratio", "Accuracy ratio", _two,
         "How well the forecast ranks the pairs that paid above the pairs that did not: "
         "1 is a perfect ranking, 0 a coin flip and below 0 worse than a coin flip.",
         NO_FIGURE.format(na=NOT_AVAILABLE)),
    _Row("precision", "Precision", _share,
         "Of the hours in which the forecast would have bought the pair (it beat the pair's "
         "cost plus fee), the share whose pair paid.",
         PRECISION_MISSING.format(na=NOT_AVAILABLE)),
    _Row("recall", "Recall", _share,
         "Of the hours whose pair paid, the share in which the forecast would have bought "
         "the pair.",
         NO_FIGURE.format(na=NOT_AVAILABLE)),
    _Row("f1", "F1 score", _share,
         "Precision and recall in one figure, counted alike. It is near the lower of the "
         "two, so a forecast needs both. 100% is perfect; higher is better.",
         NO_FIGURE.format(na=NOT_AVAILABLE)),
    _Row("f0_5", "F0.5 score", _share,
         "Like the F1 score, but precision counts for more: buying a pair that loses costs "
         "money, and missing one that pays does not. 100% is perfect; higher is better.",
         NO_FIGURE.format(na=NOT_AVAILABLE)),
    _Row("brier_score", "Brier score", _three,
         "The average squared gap between the forecast chance and the result (1 if the pair "
         "paid, 0 if not). 0 is perfect; lower is better.",
         NO_FIGURE.format(na=NOT_AVAILABLE)),
    _Row("log_loss", "Log loss", _three,
         "Like the Brier score, but a confident forecast that turns out wrong costs far more. "
         "0 is perfect; lower is better.",
         NO_FIGURE.format(na=NOT_AVAILABLE)),
    _Row("share_paid", "Share paid", _share,
         "Of the hours counted, the share whose pair paid. It is the same in every column: "
         "the base rate the other rows are read against.",
         NO_FIGURE.format(na=NOT_AVAILABLE)),
)

# The scores of the single-contract models' table, in the order of
# config.MODEL_CONTRACT_METRICS, each worded for one contract's chance of settling YES
_CONTRACT_ROWS = (
    _Row("accuracy_ratio", "Accuracy ratio", _two,
         "How well the forecast ranks the contracts that settled YES above the ones that did "
         "not: 1 is a perfect ranking, 0 a coin flip and below 0 worse than a coin flip.",
         NO_FIGURE.format(na=NOT_AVAILABLE)),
    _Row("brier_score", "Brier score", _three,
         "The average squared gap between the forecast chance that a contract settles YES and "
         "the result (1 if it did, 0 if not). 0 is perfect; lower is better.",
         NO_FIGURE.format(na=NOT_AVAILABLE)),
    _Row("log_loss", "Log loss", _three,
         "Like the Brier score, but a confident forecast about a contract that turns out wrong "
         "costs far more. 0 is perfect; lower is better.",
         NO_FIGURE.format(na=NOT_AVAILABLE)),
)


def _cap_share(value: float) -> str:
    """
    Write a share on pairs at the model cap, so that only a share of 0 reads as 0.0%.

    Args:
        value (float): The share, from 0 to 1.

    Returns:
        str: What _share writes, or CAP_SMALL_SHARE for a share above 0 that
            _share would write as "0.0%".
    """
    text = _share(value)
    return CAP_SMALL_SHARE if value > 0 and text == _share(0.0) else text


def _cap_rows() -> tuple[_Row, _Row, _Row]:
    """
    The three figures on pairs at the model cap, in the first table's order.

    Returns:
        tuple[_Row, _Row, _Row]: The share of hours at the cap, the stake on a
            capped pair and the share of buying at the cap, their words built
            from config.MODEL_PROBABILITY_BOUNDS. Each row's key is the field
            of ModelView it shows (the first two are fields of ModelPartScores
            too), and its missing text says why a figure is "n/a".
    """
    cap = config.MODEL_PROBABILITY_BOUNDS[1]
    words = {"cap": _share(cap), "gap": f"{round(100 * (1 - cap), 6):g}"}
    return (_Row("at_cap", CAP_LABEL.format(**words), _cap_share,
                 CAP_TIP.format(**words) + CAP_HOURS, NO_HOURS_COUNTED),
            _Row("cap_size", CAP_SIZE_LABEL, _cap_share, CAP_SIZE_TIP + CAP_SIZE_HOURS,
                 NO_CAPPED_HOUR),
            _Row("cap_stake", CAP_STAKE_LABEL, _cap_share, CAP_STAKE_TIP + CAP_HOURS,
                 NOTHING_TO_BUY))


# The settings picked each month, offered in By month's menu
_PICKED_ROW = _Row("picked", PICKED_LABEL, str, PICKED_TIP, PICKED_MISSING)

# The money rows, worked out from each column's replay (dashboard._point_kpis)
_MONEY_ROWS = (
    _Row("trades", "Trades", _whole,
         "How many trades the replay made from the From month on."),
    _Row("win_rate", "Win rate", _share,
         "The share of those trades that made money after fees.", needs_trades=True),
    _Row("total_return", "Return", _signed_share,
         "How much the account grew or shrank from the first day of the From month to the "
         "last day of data."),
    _Row("final_balance", "End value", _dollars,
         "The account's value on the last day of data, in dollars. Every column starts with "
         "the same amount."),
    _Row("max_drawdown", "Max drawdown", _share,
         "The biggest fall of the account from a high point to a later low.",
         needs_trades=True),
    _Row("sharpe", "Sharpe ratio", _two,
         "Return per unit of risk: average daily return, less the Treasury bill yield when "
         "one is known, divided by how much it varies, scaled to a year.", needs_trades=True),
    _Row("sortino", "Sortino ratio", _two,
         "Like the Sharpe ratio, but only the days that fell short of the Treasury bill "
         "yield count as risk.", needs_trades=True),
)

# The money figures of "By month", in menu order: each month's own part of one replay
_MONTH_MONEY_ROWS = (
    _Row("total_return", "Return", _signed_share,
         "How much the account grew or shrank during the month."),
    _Row("trades", "Trades", _whole, "How many trades were bought in the month."),
    _Row("win_rate", "Win rate", _share,
         "Of the trades bought in the month, the share that made money after fees, whenever they "
         "settled."),
    _Row("final_balance", "End value", _dollars,
         "The account's value at the end of the month, in dollars. Every column starts the first "
         "month with the same amount."),
    _Row("max_drawdown", "Max drawdown", _share,
         "The biggest fall of the account within the month, from a high point to a later low."),
    _Row("sharpe", "Sharpe ratio", _two,
         "Return per unit of risk over the month's days, less the Treasury bill yield when one "
         "is known, scaled to a year. One month is few days, so expect big swings."),
    _Row("sortino", "Sortino ratio", _two,
         "Like the Sharpe ratio, but only the days that fell short of the Treasury bill yield "
         "count as risk. One month is few days, so expect big swings."),
)

# The money figures of "By mid spread", in menu order: the trades of one replay in each band
_BAND_MONEY_ROWS = (
    _Row("return_on_cost", "Return on cost", _signed_share,
         "Profit after fees as a share of what the trades cost, fees included.",
         needs_trades=True),
    _Row("profit", "Profit", _dollars, "What the trades made or lost after fees, in dollars."),
    _Row("trades", "Trades", _whole, "How many trades were bought."),
    _Row("win_rate", "Win rate", _share, "The share of the trades that made money after fees.",
         needs_trades=True),
)


# ─── What every section reads ─────────────────────────────────────────────────

@dataclass
class _Build:
    """
    What one build gives every section.

    Attributes:
        results (Any): The backtester.ModelResults, already checked by
            backtester.model_results_problems.
        risk_free (Any): The treasury.RiskFreeRates the Sharpe and Sortino
            subtract, or None.
        go (Any): plotly.graph_objects, or None when it could not be imported.
        starts (list[date]): The From months, oldest first: each tested
            month that has a view for every row set (_row_sets).
        money (dict[date, dict[str, dict]]): For each From month already
            worked out, each column's money figures (dashboard._point_kpis),
            kept so the month's views share one reading.
        rules_money (dict[date, dict[str, dict]]): The same for the table of
            the models under the saved settings' own rules.
        reports (Path | None): The folder the accuracy test writes its reports
            to, or None for none.
        older (bool): Whether the saved settings trade an older version of
            their model than the one the page shows, so its column says so in
            place of "(saved)".
        drew (bool): Whether a section drew a chart that is not in one of the
            menus' views, so the page must load Plotly even when no menu has
            a panel.
    """
    results: Any
    risk_free: Any
    go: Any
    starts: list[date]
    money: dict[date, dict[str, dict]] = field(default_factory=dict)
    rules_money: dict[date, dict[str, dict]] = field(default_factory=dict)
    reports: Path | None = None
    older: bool = False
    drew: bool = False

    @property
    def mark(self) -> str:
        """What the saved settings' model has after its name."""
        return OLDER_MARK if self.older else SAVED_MARK


class _Reg:
    """What the sections tell the page script: the panels of views its menus switch."""

    def __init__(self) -> None:
        """Start with no panels."""
        self.panels: list[dict] = []
        self.popups: list[str] = []
        # For the chart of dots, one chart with a panel for each model: its id
        # ("chart"), the id of the menu that picks its dots ("select"), each panel's
        # subplot id ("plots"), the width of a panel's strip of names in pixels
        # ("names_px") and, for each of the menu's choices ("views"), which of the
        # chart's traces show ("visible"), each panel's row names as a Plotly layout
        # update ("names") and, for each panel, each row's tip ("tips"), "" for a
        # row with no column
        self.tips: list[dict] = []
        # Whether a table's names have tips, which the script finds on the page by itself
        self.named = False

    def panel(self, selects: list[str], views: list[dict]) -> None:
        """
        Register menus and the views they choose between.

        Args:
            selects (list[str]): The ids of the menus (select elements), in
                the order their choices make a key.
            views (list[dict]): One entry for each view: "div" (its id),
                "use" (which of the menus its key reads, by position),
                "key" (for each menu used, the choice that shows it, or
                several choices separated by spaces) and
                "charts" (the ids of the charts inside it, which are resized
                when it is shown).
        """
        self.panels.append({"selects": selects, "views": views})

    def absorb(self, other: "_Reg") -> None:
        """
        Take another registry's panels.

        Args:
            other (_Reg): A finished section's registry.
        """
        self.panels.extend(other.panels)
        self.popups.extend(other.popups)
        self.tips.extend(other.tips)
        self.named = self.named or other.named

    def script_html(self) -> str:
        """
        The page's script, or nothing when no section registered anything for it to do.

        Returns:
            str: A script element holding _SCRIPT with the panels as JSON
                (with "</" written "<\\/", so no text can end the element), or "".
        """
        if not (self.panels or self.popups or self.tips or self.named):
            return ""
        config_json = json.dumps(
            {"panels": self.panels, "popups": self.popups, "tips": self.tips},
            separators=(",", ":")).replace("</", "<\\/")
        return f'<script id="{_SCRIPT_ID}">{_SCRIPT.replace("__CONFIG__", config_json)}</script>'


@dataclass(frozen=True)
class _Section:
    """
    One section of the page.

    Attributes:
        sec_id (str): Its short name; its HTML id is "sec-<sec_id>".
        heading (str): Its heading.
        build (Callable[[_Build, _Reg], str]): Draws its body as HTML, and
            registers with the _Reg any menus and views its script switches.
        needs_charts (bool): Whether it draws only charts, so it cannot be
            built without plotly.
        without_views (bool): Whether it is still built on a page with no
            tested month (it then says so itself).
    """
    sec_id: str
    heading: str
    build: Callable[[_Build, _Reg], str]
    needs_charts: bool
    without_views: bool


# ─── The first section: models and your saved settings ────────────────────────

def _row_sets(results: Any) -> tuple[str, ...]:
    """
    The choices of the Rows menu, in order, the first the one the page opens on.

    Args:
        results (Any): The backtester.ModelResults, already checked.

    Returns:
        tuple[str, ...]: config.MODEL_ROW_SETS, then
            config.MODEL_ROW_SET_RULES when the saved settings hold rules to
            keep (the results then have its views).
    """
    kept = isinstance(results.rules_replays, backtester.ModelRulesReplays)
    return (*config.MODEL_ROW_SETS, *((config.MODEL_ROW_SET_RULES,) if kept else ()))


def _holds_singles(results: Any) -> bool:
    """
    Whether the results hold a single-contract model, so the page shows what only they bring.

    Args:
        results (Any): The backtester.ModelResults, already checked.

    Returns:
        bool: True when they hold a table of one contract's forecasts, which
            they do exactly when a single-contract model was trained.
    """
    return bool(results.contract_views)


def _view_at(ctx: _Build, start: date, row_set: str) -> Any:
    """
    One view of the results.

    Args:
        ctx (_Build): What the build gives every section.
        start (date): The From month's first day.
        row_set (str): One of _row_sets' choices.

    Returns:
        backtester.ModelView: The view for that month and row set.
    """
    return ctx.results.views[(start, row_set)]


def _money_points(ctx: _Build, view: Any, start: date) -> dict[str, Any]:
    """
    The replay behind each column's money in one view.

    A view's own replays let a model buy any pair. In the My rules view each
    model column takes its replay under the saved rules instead. The saved
    settings' column is in neither mapping's place: its own replay already
    follows those rules.

    Args:
        ctx (_Build): What the build gives every section.
        view (backtester.ModelView): The view.
        start (date): The From month's first day.

    Returns:
        dict[str, Any]: Column -> backtester.SweepPoint, in the view's order,
            without the columns the month has no result for.
    """
    mine = (ctx.results.rules_replays.replays[start]
            if view.row_set == config.MODEL_ROW_SET_RULES else {})
    return {column: mine.get(column, view.replays.get(column)) for column in view.columns
            if column not in view.not_measured}


def _money_figures(ctx: _Build, start: date, row_set: str) -> dict[str, dict | None]:
    """
    Work out each column's money figures for one From month and row set.

    "All hours" and "Mondays 9am" show the same replays, so their figures are
    worked out once and shared; "My rules" shows others (_money_points).

    Args:
        ctx (_Build): What the build gives every section.
        start (date): The From month's first day.
        row_set (str): One of _row_sets' choices.

    Returns:
        dict[str, dict | None]: Column -> dashboard._point_kpis' figures for
            its replay; None for a column the month has no result for.
    """
    key = (start, row_set == config.MODEL_ROW_SET_RULES)
    if key not in ctx.money:
        view = _view_at(ctx, start, row_set)
        points = _money_points(ctx, view, start)
        # The backtest page's own figures (trades, win rate, return, end value,
        # max drawdown and the T-bill-net ratios), so they are defined once
        ctx.money[key] = {column: dashboard._point_kpis(points[column], risk_free=ctx.risk_free)
                          if column in points else None for column in view.columns}
    return ctx.money[key]


def _saved_kind_column(results: Any, columns: tuple) -> str | None:
    """
    The column of a view that stands for the saved settings when they trade a model.

    Args:
        results (Any): The backtester.ModelResults.
        columns (tuple): A view's columns.

    Returns:
        str | None: The saved model's column name, or None when the saved
            settings do not trade a model, trade one that has no column, or
            trade it under their own rules: a view's columns cover all
            pairs, so the saved column is then in the table under your own
            rules (_rules_block).
    """
    if results.saved_model_rules == config.MODEL_RULES_MINE:
        return None
    name = config.MODEL_NAMES.get(results.saved_model_kind)
    return name if name in columns else None


def _read_day(results: Any) -> str:
    """
    The day the run read the saved settings, in words.

    Args:
        results (Any): The backtester.ModelResults, with settings saved.

    Returns:
        str: Such as "Dec 24", with its year when that is not the data's.
    """
    return _day_text(results.saved_read_on, results.data_through)


def _header_cell(ctx: _Build, column: str, marked: str | None) -> str:
    """
    One column's header cell.

    Args:
        ctx (_Build): What the build gives every section.
        column (str): The column's name.
        marked (str | None): The saved settings' model column, if any.

    Returns:
        str: HTML: the name, with a second small line for the saved settings'
            column (the day they were read) or the marked model's column.
    """
    sub = ""
    if column == ctx.results.saved_name:
        sub = f'<span class="sub">{_esc(SAVED_READ.format(day=_read_day(ctx.results)))}</span>'
    elif column == marked:
        says = (OLDER_TRADES_MODEL.format(day=_read_day(ctx.results)) if ctx.older
                else SAVED_TRADES_MODEL)
        sub = f'<span class="sub">{_esc(says)}</span>'
    name = column + ctx.mark if column == marked else column
    return f'<th scope="col" class="num">{_esc(name)}{sub}</th>'


def _not_measured_cell(why: str = NOT_MEASURED_TITLE) -> str:
    """
    The cell of a column that has no result there.

    Args:
        why (str): The hover text; the default is a month's reason.

    Returns:
        str: HTML for the cell, with why on hover.
    """
    return f'<td class="num" title="{_esc(why)}">{NOT_MEASURED}</td>'


def _forecast_cell(row: _Row, cell: tuple, rows_counted: int) -> str:
    """
    One forecast cell: the figure and, on hover, its 90% range.

    Args:
        row (_Row): The forecast row.
        cell (tuple): (value, low, high) from the view's metrics.
        rows_counted (int): The view's rows; with none, every cell is empty
            for that reason.

    Returns:
        str: HTML for the cell: "n/a" for a value that is not a number.
    """
    value, low, high = cell
    number = _real(value)
    if number is None:
        why = NO_FIGURE.format(na=NOT_AVAILABLE) if rows_counted == 0 else row.missing
        return f'<td class="num" title="{_esc(why)}">{NOT_AVAILABLE}</td>'
    low_number, high_number = _real(low), _real(high)
    if low_number is None or high_number is None:
        hover = NO_RANGE_TITLE
    else:
        hover = RANGE_TITLE.format(low=row.write(low_number), high=row.write(high_number))
    return f'<td class="num" title="{_esc(hover)}">{_esc(row.write(number))}</td>'


def _money_cell(row: _Row, figures: dict) -> str:
    """
    One money cell.

    Args:
        row (_Row): The money row.
        figures (dict): The column's dashboard._point_kpis figures.

    Returns:
        str: HTML for the cell: "n/a" for a figure that is not a number, and
            for one that means nothing because the replay made no trade.
    """
    number = _real(figures.get(row.key))
    if number is None or (row.needs_trades and not figures.get("trades")):
        return f'<td class="num">{NOT_AVAILABLE}</td>'
    return f'<td class="num">{_esc(row.write(number))}</td>'


def _cap_cell(row: _Row, part: Any, column: str) -> str:
    """
    One cell of a figure on pairs at the model cap.

    Args:
        row (_Row): The figure's row; its key names the field of `part` shown.
        part (backtester.ModelView | backtester.ModelPartScores): The hours
            the figure is of: a view's, a month's or a band of mid spread's.
            Its field has only the single-contract models' columns.
        column (str): The column.

    Returns:
        str: HTML for the cell: NOT_APPLICABLE for a column with no such
            figure, "n/a" with the row's missing text on hover for one that
            could not be worked out, else the share. A share of hours says on
            hover how many hours it is.
    """
    figures = getattr(part, row.key)
    if column not in figures:
        return f'<td class="num">{NOT_APPLICABLE}</td>'
    value = _real(figures[column])
    if value is None:
        return f'<td class="num" title="{_esc(row.missing)}">{NOT_AVAILABLE}</td>'
    hours = (CAP_HOURS_COUNT.format(count=round(value * part.rows), rows=part.rows)
             if row.key == "at_cap" else None)
    return f'<td class="num"{_tip(hours)}>{_esc(row.write(value))}</td>'


def _marked_column(results: Any, view: Any) -> str | None:
    """
    The model column a view marks "(saved)", if any.

    Args:
        results (Any): The backtester.ModelResults.
        view (backtester.ModelView): The view.

    Returns:
        str | None: In the My rules view, the saved model's column when the
            saved settings trade it under their own rules, since that view's
            money follows them; otherwise _saved_kind_column's answer.
    """
    if (view.row_set == config.MODEL_ROW_SET_RULES
            and results.saved_model_rules == config.MODEL_RULES_MINE):
        name = config.MODEL_NAMES.get(results.saved_model_kind)
        return name if name in view.columns else None
    return _saved_kind_column(results, view.columns)


def _metrics_table(ctx: _Build, view: Any, money: dict[str, dict | None]) -> str:
    """
    The table of one view: the forecast rows, the single-contract models' cap rows, the money rows.

    Args:
        ctx (_Build): What the build gives every section.
        view (backtester.ModelView): The view.
        money (dict[str, dict | None]): Each column's money figures; None
            for a column the month has no result for.

    Returns:
        str: HTML for the table, one column for each of the view's columns.
    """
    marked = _marked_column(ctx.results, view)
    head = (f'<th scope="col">{_esc(METRIC_HEADER)}</th>'
            + "".join(_header_cell(ctx, column, marked) for column in view.columns))
    lines = []
    for row in _FORECAST_ROWS:
        cells = "".join(_not_measured_cell() if column in view.not_measured
                        else _forecast_cell(row, view.metrics[row.key][column], view.rows)
                        for column in view.columns)
        lines.append(f'<tr><th scope="row" title="{_esc(row.tip)}">{_esc(row.label)}</th>'
                     f"{cells}</tr>")
    # The figures on pairs at the cap; a view with no single-contract model has none
    if view.at_cap:
        for row in _cap_rows():
            cells = "".join(_cap_cell(row, view, column) for column in view.columns)
            lines.append(f'<tr><th scope="row" title="{_esc(row.tip)}">{_esc(row.label)}</th>'
                         f"{cells}</tr>")
    for number, row in enumerate(_MONEY_ROWS):
        cells = "".join(_not_measured_cell() if column in view.not_measured
                        else _money_cell(row, money[column]) for column in view.columns)
        css = ' class="money-start"' if number == 0 else ""
        lines.append(f'<tr{css}><th scope="row" title="{_esc(row.tip)}">{_esc(row.label)}</th>'
                     f"{cells}</tr>")
    return f'<div class="scroll"><table><tr>{head}</tr>{"".join(lines)}</table></div>'


def _contract_block(ctx: _Build, start: date, row_set: str) -> str:
    """
    The table of the single-contract models' forecasts of one contract at a time.

    Args:
        ctx (_Build): What the build gives every section.
        start (date): The From month's first day.
        row_set (str): One of _row_sets' choices.

    Returns:
        str: HTML: a heading, a column for each single-contract model and one
            for Kalshi's price for the contract, their scores with each one's
            90% range on hover, the share that settled YES and how many hours,
            contracts and event groups they rest on, what was counted and what
            is left out; "" when the results hold no such model.
    """
    found = ctx.results.contract_views.get((start, row_set))
    if found is None:
        return ""
    # The same column is marked as in the first table above
    marked = _marked_column(ctx.results, _view_at(ctx, start, row_set))
    head = (f'<th scope="col">{_esc(METRIC_HEADER)}</th>'
            + "".join(_header_cell(ctx, column, marked) for column in found.columns))
    rows = [(row.label, row.tip,
             "".join(_forecast_cell(row, found.metrics[row.key][column], found.rows)
                     for column in found.columns)) for row in _CONTRACT_ROWS]
    # The share and the counts are of the hours themselves, so every column reads the same
    share = found.share_yes
    share_cell = (f'<td class="num">{_esc(_share(share))}</td>' if share is not None else
                  f'<td class="num" title="{_esc(NO_FIGURE.format(na=NOT_AVAILABLE))}">'
                  f"{NOT_AVAILABLE}</td>")
    rows.append((CONTRACT_SHARE, CONTRACT_SHARE_TIP, share_cell * len(found.columns)))
    rows += [(label, tip, f'<td class="num">{_count_text(getattr(found, attribute))}</td>'
              * len(found.columns))
             for label, attribute, tip in CONTRACT_COUNT_ROWS]
    lines = "".join(f'<tr><th scope="row" title="{_esc(tip)}">{_esc(label)}</th>{cells}</tr>'
                    for label, tip, cells in rows)
    return (f"<h3>{_esc(CONTRACT_HEAD)}</h3>"
            f'<div class="scroll"><table><tr>{head}</tr>{lines}</table></div>'
            + _note(CONTRACT_NOTE.format(counted=CONTRACT_COUNTED[row_set]))
            + _note(CONTRACT_LEFT_OUT))


def _rules_block(ctx: _Build, start: date) -> str:
    """
    The table of each model's money rows under the saved settings' own rules.

    Args:
        ctx (_Build): What the build gives every section.
        start (date): The From month's first day.

    Returns:
        str: HTML: a heading, the table (the saved model's column marked when
            the saved settings trade it under these rules) and what the rules
            are; one line saying why there is no table; or "" when the
            results hold neither.
    """
    results = ctx.results
    found = results.rules_replays
    if found is None:
        return ""
    if isinstance(found, str):
        return _note(RULES_NONE.format(why=found))
    replays = found.replays[start]
    if start not in ctx.rules_money:
        # The backtest page's own figures, as in the first table
        ctx.rules_money[start] = {name: dashboard._point_kpis(point, risk_free=ctx.risk_free)
                                  for name, point in replays.items()}
    money = ctx.rules_money[start]
    marked = (config.MODEL_NAMES.get(results.saved_model_kind)
              if results.saved_model_rules == config.MODEL_RULES_MINE else None)
    head = (f'<th scope="col">{_esc(METRIC_HEADER)}</th>'
            + "".join(_header_cell(ctx, name, marked) for name in replays))
    lines = "".join(
        f'<tr><th scope="row" title="{_esc(row.tip)}">{_esc(row.label)}</th>'
        + "".join(_money_cell(row, money[name]) for name in replays) + "</tr>"
        for row in _MONEY_ROWS)
    # The rules in the words of the Trading tab's own table
    rules = RULES_INTRO.format(
        band=config.live_setting_text("spread_band", found.spread_band),
        close=config.live_setting_text("buy_min_days_to_close", found.buy_min_days_to_close))
    return (f"<h3>{_esc(RULES_HEAD)}</h3>"
            f'<div class="scroll"><table><tr>{head}</tr>{lines}</table></div>'
            + _note(rules + (" " + RULES_TIERS if found.tier_floors_dropped else "")))


def _times(count: int, unit: str) -> str:
    """
    Write a number of days or cents with its unit.

    Args:
        count (int | float): The number.
        unit (str): The singular unit.

    Returns:
        str: For example "1 day", "7 days" or "12.5 cents".
    """
    return f"{count:g} {unit}" if count == 1 else f"{count:g} {unit}s"


def _settings_note(results: Any) -> str:
    """
    What every column ran with, in words.

    Args:
        results (Any): The backtester.ModelResults.

    Returns:
        str: Plain text: the size cap, the rebalancing, what is excluded, where
            these settings came from, what each day's pairs were bought in
            order of (left out when the results do not record it) and the
            first tested month.
    """
    kept = results.kept_settings
    cap = _real(kept["size_cap"])
    sentences = [SETTINGS_HEAD]
    if cap is None or cap >= 1.0:
        sentences.append("No size cap.")
    else:
        sentences.append(f"Size cap: {round(cap * 100, 2):g}% of the portfolio value per trade.")
    if kept["rebalance"]:
        move = _real(kept["min_price_move"])
        parts = ["Rebalancing: on",
                 "after any price move" if move is None else
                 f"after a price move of at least {_times(round(move * 100, 2), 'cent')}"]
        until = kept["rebalance_min_days_to_maturity"]
        parts.append("until maturity" if until is None
                     else f"until {_times(until, 'day')} before maturity")
        wait = kept["rebalance_wait_days"]
        parts.append("no wait" if not wait else f"wait {_times(wait, 'day')} after a trade")
        sentences.append(", ".join(parts) + ".")
    else:
        sentences.append("Rebalancing: off.")
    excluded = []
    if kept["exclude_categories"]:
        excluded.append("categories " + ", ".join(kept["exclude_categories"]))
    if kept["exclude_tags"]:
        excluded.append("tags " + ", ".join(kept["exclude_tags"]))
    sentences.append("Excluded: " + "; ".join(excluded) + "." if excluded
                     else "Nothing excluded.")
    sentences.append(f"Settings from: {SETTINGS_SOURCES.get(kept['source'], kept['source'])}.")
    if results.rank_by is not None:
        sentences.append(f"Pairs ranked by: {config.RANK_BY_LABELS[results.rank_by]}, "
                         "per 30 days.")
    if _is_day(results.first_month):
        sentences.append(f"First tested month: {_month_text(results.first_month)}.")
    return " ".join(sentences)


def _saved_note(ctx: _Build, columns: tuple, row_set: str) -> str:
    """
    What the saved settings are on this page, in words.

    Args:
        ctx (_Build): What the build gives every section.
        columns (tuple): The view's columns.
        row_set (str): The view's row set, which says whether a model saved
            under its own rules is in this table or in the one under your own
            rules.

    Returns:
        str: One of six sentences: the saved settings have a column of their
            own, they trade a model that has a column, they trade one under
            their own rules (its column is in the table under your own rules),
            they trade an older version of a model than this page shows, they
            trade a model that has no results, or nothing is saved.
    """
    results = ctx.results
    if results.saved_name is not None:
        return SAVED_BAND_NOTE.format(day=_read_day(results))
    kind = results.saved_model_kind
    if kind is not None:
        model = config.MODEL_NAMES[kind]
        if model in columns:
            if ctx.older:
                return OLDER_MODEL_NOTE.format(day=_read_day(results), model=model)
            if results.saved_model_rules != config.MODEL_RULES_MINE:
                return SAVED_MODEL_NOTE.format(model=model)
            return (SAVED_RULES_NOTE_HERE if row_set == config.MODEL_ROW_SET_RULES
                    else SAVED_RULES_NOTE).format(model=model)
        off = SAVED_CONTRACT_OFF if config.is_contract_kind(kind) else SAVED_AVERAGE_OFF
        why = str(results.not_trained.get(kind, off)).strip()
        # The reason is a sentence of its own: close this one with a full stop
        # only when the reason does not already end with one
        return SAVED_MODEL_MISSING.format(model=model, why=why) + ("" if why.endswith(".")
                                                                   else ".")
    return NOTHING_SAVED


def _view_notes(ctx: _Build, view: Any) -> str:
    """
    The notes under one view's table, each only when it applies.

    Args:
        ctx (_Build): What the build gives every section.
        view (backtester.ModelView): The view.

    Returns:
        str: HTML: how the rows are read, the money-rows line, what was
            counted, what every column ran with, what the saved settings are
            and how the two ratios treat the Treasury bill yield.
    """
    if view.rows == 0:
        counted = NO_PAIR_HOURS_COUNTED if _holds_singles(ctx.results) else NO_ROWS_COUNTED
    else:
        counted = (COUNTED.format(rows=_noun(view.rows, "row"),
                                  events=_noun(view.events, "event")) + " " + COUNTED_WHY)
    rates = getattr(ctx.risk_free, "auctions", None)
    saved = ctx.results.saved_name
    single = ""
    if _holds_singles(ctx.results):
        low, cap = config.MODEL_PROBABILITY_BOUNDS
        single = HOW_COUNTED_SINGLE.format(low=_share(low), cap=_share(cap))
    how = HOW_COUNTED.format(
        single=single,
        saved="" if saved is None else HOW_COUNTED_SAVED
        + (HOW_COUNTED_DAYS if saved == config.K_BY_DAYS_LABEL else ""))
    if view.row_set == config.MODEL_ROW_SET_RULES:
        money = MONEY_ROWS_RULES
    elif config.MODEL_ROW_SET_RULES in _row_sets(ctx.results):
        money = MONEY_ROWS_PAIRS
    else:
        money = MONEY_ROWS_FIXED
    return "".join(_note(text) for text in (
        how, money, counted, _settings_note(ctx.results),
        _saved_note(ctx, view.columns, view.row_set),
        TBILL_NET if rates else TBILL_NONE))


def _view_block(ctx: _Build, start: date, row_set: str, shown: bool) -> tuple[str, dict]:
    """
    One view: its table and notes, the single-contract models' table, then the one under your rules.

    Args:
        ctx (_Build): What the build gives every section.
        start (date): The From month's first day.
        row_set (str): One of _row_sets' choices.
        shown (bool): True for the view the page opens on; every other view
            is hidden in the markup.

    Returns:
        tuple[str, dict]: The block's HTML and the entry the script's
            registry needs for it.
    """
    view = _view_at(ctx, start, row_set)
    div = f"view-{start.isoformat()}-{row_set}"
    body = (_metrics_table(ctx, view, _money_figures(ctx, start, row_set))
            + _view_notes(ctx, view) + _contract_block(ctx, start, row_set))
    # In the My rules view the table under your own rules would repeat the first one's money
    if row_set != config.MODEL_ROW_SET_RULES:
        body += _rules_block(ctx, start)
    hidden = "" if shown else " hidden"
    entry = {"div": div, "use": [0, 1], "key": [start.isoformat(), row_set], "charts": []}
    return f'<div id="{div}" class="view"{hidden}>{body}</div>', entry


def _column_style(column: str) -> tuple[str, str]:
    """
    A column's line colour and dash, the same in every chart and every month.

    Args:
        column (str): The column's name.

    Returns:
        tuple[str, str]: (colour, dash): one fixed colour for each kind of
            model, solid; for a single-contract kind its pair kind's colour,
            dotted; dark grey, dashed, for any other column (the saved
            settings').
    """
    for kind, name in config.MODEL_NAMES.items():
        if name == column:
            return (_KIND_COLORS.get(config.model_family(kind), _OTHER_KIND_COLOR),
                    "dot" if config.is_contract_kind(kind) else "solid")
    return _SAVED_COLOR, "dash"


def _equity_lines(points: dict[str, Any]) -> list[tuple[str, list[str], list[float]]]:
    """
    Each column's daily account value, as plain lists.

    Args:
        points (dict[str, Any]): _money_points' replays for one view.

    Returns:
        list[tuple[str, list[str], list[float]]]: For each column in order:
            its name, its dates as ISO text and its portfolio values in
            dollars.
    """
    lines = []
    for column, point in points.items():
        curve = point.equity_df
        dates = [str(day)[:10] for day in curve["date"]]
        values = [float(value) for value in curve["portfolio_value"]]
        lines.append((column, dates, values))
    return lines


def _chart(go: Any, title: str, traces: list, chart_id: str, *, y_title: str,
           y_ticks: dict, x_axis: dict | None = None, height: int = _CHART_HEIGHT,
           layout: dict | None = None) -> str:
    """
    One chart: a heading and the figure.

    The figure carries no copy of Plotly itself (the page loads it once) and
    no template, which keeps each chart small.

    The legend sits below the plot, unless the x axis has a title: then it
    sits above. Below the plot, a legend sits a share of the plot's height
    under it, while an axis title takes a fixed strip there. The figure's
    height is fixed, so each further row of the legend shortens the plot and
    moves the legend up into the title. Above the plot the two never meet, and
    the top margin grows to hold the legend.

    Args:
        go (Any): plotly.graph_objects.
        title (str): The heading above the chart.
        traces (list): The figure's traces; every list in them must be a
            plain Python list (see this module's Notes).
        chart_id (str): The chart's div id.
        y_title (str): The y axis title.
        y_ticks (dict): Extra y axis settings (the tick format).
        x_axis (dict | None): Extra x axis settings for a chart whose x axis
            is not a date axis (its title, range and tick format); None gives
            the date axis the account charts use.
        height (int): The figure's height in pixels, legend and axis titles
            included.
        layout (dict | None): Further layout settings, laid over the ones
            this function sets; None adds none.

    Returns:
        str: HTML.
    """
    bottom = {"gridcolor": _GRID, "automargin": True}
    titled = x_axis is not None and bool(x_axis.get("title", {}).get("text"))
    legend = ({"orientation": "h", "yanchor": "bottom", "y": 1.02, "x": 0} if titled
              else {"orientation": "h", "yanchor": "top", "y": -0.18, "x": 0})
    fig = go.Figure(data=traces)
    fig.update_layout(
        template="none", height=height, margin={"l": 64, "r": 16, "t": 12, "b": 80},
        paper_bgcolor="#ffffff", plot_bgcolor="#ffffff", font={"color": _INK, "size": 12},
        legend=legend,
        xaxis={"type": "date", **bottom} if x_axis is None else {**bottom, **x_axis},
        yaxis={"gridcolor": _GRID, "title": {"text": y_title}, **y_ticks})
    fig.update_layout(layout or {})
    figure = fig.to_html(full_html=False, include_plotlyjs=False, div_id=chart_id,
                         config=_PLOT_CONFIG, default_height=f"{height}px",
                         default_width="100%")
    return f'<div class="chart"><h3>{_esc(title)}</h3>{figure}</div>'


def _charts_block(ctx: _Build, start: date, row_sets: tuple, shown: bool) -> tuple[str, dict]:
    """
    One From month's two charts side by side, and the lines under them.

    One block serves every row set in `row_sets`: "All hours" and "Mondays
    9am" share one, and "My rules", whose replays differ, has its own.

    Args:
        ctx (_Build): What the build gives every section.
        start (date): The From month's first day.
        row_sets (tuple): The Rows choices that show this block.
        shown (bool): True for the block the page opens on.

    Returns:
        tuple[str, dict]: The block's HTML and the entry the script's registry
            needs for it (the ids of its two charts).
    """
    iso = start.isoformat()
    view = _view_at(ctx, start, row_sets[0])
    suffix = f"-{config.MODEL_ROW_SET_RULES}" if view.row_set == config.MODEL_ROW_SET_RULES else ""
    div = f"charts-{iso}{suffix}"
    account_id, profit_id = f"chart-account-{iso}{suffix}", f"chart-profit-{iso}{suffix}"
    marked = _marked_column(ctx.results, view)
    try:
        if ctx.go is None:
            raise RuntimeError(CHARTS_UNAVAILABLE)
        go = ctx.go
        money, percent, skipped = [], [], []
        for column, dates, values in _equity_lines(_money_points(ctx, view, start)):
            color, dash = _column_style(column)
            name = _plot_text(column + ctx.mark if column == marked else column)
            line = {"color": color, "dash": dash, "width": 2}
            money.append(go.Scatter(x=dates, y=values, mode="lines", name=name, line=line,
                                    hovertemplate=_MONEY_FORMAT))
            if values and values[0] > 0:
                gains = [round((value / values[0] - 1.0) * 100.0, 4) for value in values]
                percent.append(go.Scatter(x=dates, y=gains, mode="lines", name=name, line=line,
                                          hovertemplate=_PROFIT_FORMAT))
            else:
                skipped.append(column)
        grid = ('<div class="chart-grid">'
                + _chart(go, "Account value", money, account_id, y_title="Dollars",
                         y_ticks={"tickprefix": "$", "tickformat": ",.0f"})
                + _chart(go, "Profit", percent, profit_id, y_title="Percent",
                         y_ticks={"ticksuffix": "%"})
                + "</div>")
        if skipped:
            grid += _note(PROFIT_MISSING.format(columns=", ".join(skipped)))
        charts = [account_id, profit_id]
    except Exception as exc:
        logging.warning("Models page: the charts from %s could not be drawn", start,
                        exc_info=True)
        grid = _note(CHARTS_FAILED.format(month=_month_text(start), reason=_one_line(exc)),
                     "warn")
        charts = []
    lines = [_note(line) for line in _set_aside_lines(ctx, start, view)]
    hidden = "" if shown else " hidden"
    # A key names every Rows choice that shows the block, space separated
    entry = {"div": div, "use": [0, 1], "key": [iso, " ".join(row_sets)], "charts": charts}
    return f'<div id="{div}" class="view"{hidden}>{grid}{"".join(lines)}</div>', entry


def _set_aside_lines(ctx: _Build, start: date, view: Any) -> list[str]:
    """
    The lines under one month's charts: the pairs the settlement rule set aside, and where
    the models' forecasts end.

    Args:
        ctx (_Build): What the build gives every section.
        start (date): The From month's first day.
        view (backtester.ModelView): A view of the month (its row sets agree
            on the figures read here).

    Returns:
        list[str]: Plain sentences: how many pairs the settlement rule set
            aside in that stretch, what the saved settings would have traded
            in them (when it is known), where every line starts, and why the
            last days of data can hold no trades in a model's column.
    """
    results = ctx.results
    first = _day_text(start, results.data_through)
    last = _day_text(results.data_through, results.data_through)
    # The settlement rule's days, from the one place the backtest reads them too
    days = config.MODEL_LABEL_SETTLE_DAYS
    pairs = view.set_aside_pairs
    if pairs == 0:
        lines = [SET_ASIDE_NONE.format(start=first, days=days)]
    elif pairs == 1:
        lines = [SET_ASIDE_ONE.format(start=first, end=last, days=days)]
    else:
        lines = [SET_ASIDE_MANY.format(start=first, pairs=pairs, end=last, days=days)]
    if view.saved_trades_set_aside is not None:
        lines.append(SET_ASIDE_SAVED.format(trades=_noun(view.saved_trades_set_aside, "trade")))
    elif results.saved_model_kind is not None:
        lines.append(SET_ASIDE_MODEL)
    return lines + [CHARTS_START, LAST_DAYS.format(end=last)]


def _menus_html(ctx: _Build) -> str:
    """
    The two menus and the help under them.

    Args:
        ctx (_Build): What the build gives every section.

    Returns:
        str: HTML: From (one option for each tested month, the first marked
            as covering every tested month and chosen) and Rows.
    """
    from_options = "".join(
        f'<option value="{day.isoformat()}"{" selected" if number == 0 else ""}>'
        f"{_esc(_month_text(day) + (FROM_ALL_SUFFIX if number == 0 else ''))}</option>"
        for number, day in enumerate(ctx.starts))
    row_sets = _row_sets(ctx.results)
    row_options = "".join(
        f'<option value="{_esc(row_set)}"{" selected" if number == 0 else ""}>'
        f"{_esc(ROW_LABELS[row_set])}</option>"
        for number, row_set in enumerate(row_sets))
    rules_help = ""
    if config.MODEL_ROW_SET_RULES in row_sets:
        found = ctx.results.rules_replays
        # The rules in the words of the Trading tab's own table
        rules_help = ROWS_HELP_RULES.format(
            band=config.live_setting_text("spread_band", found.spread_band),
            close=config.live_setting_text("buy_min_days_to_close", found.buy_min_days_to_close),
            tiers=" " + RULES_TIERS if found.tier_floors_dropped else "")
    return (
        '<div class="menus">'
        f'<span><label for="sel-from">{_esc(FROM_LABEL)}</label>'
        f'<select id="sel-from" autocomplete="off">{from_options}</select></span>'
        f'<span><label for="sel-rows">{_esc(ROWS_LABEL)}</label>'
        f'<select id="sel-rows" autocomplete="off">{row_options}</select></span></div>'
        + _note(ROWS_HELP + rules_help
                + (ROWS_HELP_SINGLE if _holds_singles(ctx.results) else "")))


def _not_trained_table(results: Any) -> str:
    """
    A table of the kinds of model with no results, and why.

    Args:
        results (Any): The backtester.ModelResults.

    Returns:
        str: HTML for the table, one row for each kind in
            results.not_trained, in the model kinds' order; "" when every
            kind was trained.
    """
    rows = [[config.MODEL_NAMES[kind], results.not_trained[kind]]
            for kind in config.MODEL_FILE_KINDS if kind in results.not_trained]
    return _table(NOT_TRAINED_HEADERS, rows) if rows else ""


def _compare_section(ctx: _Build, reg: _Reg) -> str:
    """
    The "Models and your saved settings" section.

    Args:
        ctx (_Build): What the build gives every section.
        reg (_Reg): Where the section registers its menus and views.

    Returns:
        str: HTML for the body: the menus, every view and every month's
            charts (all but the default hidden), or, with no tested month,
            one line saying so (the kinds of model with no results are
            listed by the last section, which a page with no tested month
            still shows).
    """
    if not ctx.starts:
        return _note(NOTHING_TESTED)
    first = ctx.starts[0]
    tables, charts, views = [], [], []
    row_sets = _row_sets(ctx.results)
    for start in ctx.starts:
        for row_set in row_sets:
            html_text, entry = _view_block(ctx, start, row_set,
                                           start == first and row_set == row_sets[0])
            tables.append(html_text)
            views.append(entry)
        # The Rows choices that share the replays, then My rules where there is one
        groups = [tuple(name for name in row_sets if name != config.MODEL_ROW_SET_RULES)]
        if config.MODEL_ROW_SET_RULES in row_sets:
            groups.append((config.MODEL_ROW_SET_RULES,))
        for number, group in enumerate(groups):
            html_text, entry = _charts_block(ctx, start, group, start == first and number == 0)
            charts.append(html_text)
            views.append(entry)
    reg.panel(["sel-from", "sel-rows"], views)
    return _menus_html(ctx) + "".join(tables) + "".join(charts)


# ─── The lower sections ───────────────────────────────────────────────────────

def _trained_kinds(results: Any) -> list[str]:
    """
    The kinds of model that were trained.

    Args:
        results (Any): The backtester.ModelResults.

    Returns:
        list[str]: The kinds that have a final model file, in the order of
            config.MODEL_FILE_KINDS.
    """
    named = {entry[0] for entry in results.final_models}
    return [kind for kind in config.MODEL_FILE_KINDS if kind in named]


def _kinds_with(results: Any, table: dict) -> list[str]:
    """
    The trained kinds a per-kind table has something for.

    Args:
        results (Any): The backtester.ModelResults.
        table (dict): One of its per-kind tables (entry_check, calibration,
            importance or history).

    Returns:
        list[str]: The trained kinds, in the order of config.MODEL_FILE_KINDS, whose
            entry in the table is not empty.
    """
    return [kind for kind in _trained_kinds(results) if table.get(kind)]


def _missing_note(results: Any, kinds: list[str], what: str) -> str:
    """
    A line naming the trained kinds a table has nothing for.

    Args:
        results (Any): The backtester.ModelResults.
        kinds (list[str]): The kinds the table does hold (_kinds_with).
        what (str): What the table holds, in a few words ("calibration figures").

    Returns:
        str: HTML: one line such as "No calibration figures for Neural
            network.", or "" when the table holds something for every trained kind.
    """
    absent = [config.MODEL_NAMES[kind] for kind in _trained_kinds(results)
              if kind not in kinds]
    if not absent:
        return ""
    return _note(NO_FIGURES_FOR.format(what=what, models=", ".join(absent)))


def _count_text(value: Any) -> str:
    """
    Write a count with a thousands comma.

    Args:
        value (Any): The count.

    Returns:
        str: For example "1,234", or "n/a" when it is not a number.
    """
    number = _real(value)
    return NOT_AVAILABLE if number is None else _whole(number)


def _figure_text(value: Any, write: Callable[[float], str]) -> str:
    """
    Write a figure that may be missing.

    Args:
        value (Any): The figure.
        write (Callable[[float], str]): Writes a figure that is a number.

    Returns:
        str: The figure as `write` writes it, or "n/a" when it is None or not
            a finite number.
    """
    number = _real(value)
    return NOT_AVAILABLE if number is None else write(number)


# ── The models against Kalshi's price ──

def _forecast_name(forecast: str) -> str:
    """
    A forecast's name on the page.

    Args:
        forecast (str): A key of config.MODEL_YARDSTICK_NAMES or a model kind.

    Returns:
        str: For example "Kalshi's price" or "Random forest".
    """
    return {**config.MODEL_YARDSTICK_NAMES, **config.MODEL_NAMES}[forecast]


def _signed(value: float) -> str:
    """
    Write a difference with its sign and 3 decimals.

    Args:
        value (float): The difference.

    Returns:
        str: For example "+0.012" or "-0.019"; "0.000" for no difference.
    """
    rounded = _rounded(value, 3)
    return "0.000" if rounded == 0 else f"{rounded:+.3f}"


def _difference_text(figures: tuple) -> str:
    """
    Write a score's difference from Kalshi's price, with its 90% range.

    Args:
        figures (tuple): (difference, low, high); low and high are None with
            too few events for a range.

    Returns:
        str: For example "-0.019 (-0.049 to +0.011)", the difference alone
            without a range, or "n/a" without a difference.
    """
    value, low, high = figures
    if _real(low) is None or _real(high) is None:
        return _figure_text(value, _signed)
    return PRICE_DIFFERENCE.format(value=_signed(value), low=_signed(low), high=_signed(high))


def _comparison_html(comparison: Any, forecasts: tuple[str, ...]) -> str:
    """
    One comparison: what was scored, and a row for each forecast.

    Args:
        comparison (Any): A backtester.ForecastComparison.
        forecasts (tuple[str, ...]): The forecasts, in table order.

    Returns:
        str: HTML for the table and the line under it.
    """
    rows = []
    for forecast in forecasts:
        scores = comparison.scores[forecast]
        cells = [_forecast_name(forecast)]
        for score, write in (("log_loss", _three), ("brier_score", _three),
                             ("accuracy_ratio", _two)):
            cells.append(_figure_text(scores[score], write))
            # The price's own difference is always 0, so its cells stay empty
            cells.append("" if forecast == "price" else _difference_text(scores["against"][score]))
        rows.append([*cells, _figure_text(scores["average_gap"], _signed_share)])
    left_out = PRICE_LEFT_OUT.format(left_out=comparison.left_out) if comparison.left_out else ""
    counted = PRICE_COUNTED.format(
        rows=_noun(comparison.rows, "row"), events=_noun(comparison.events, "event"),
        paid=_figure_text(comparison.share_paid, _share), left_out=left_out)
    return (_table(PRICE_HEADERS, rows, numeric=tuple(range(1, len(PRICE_HEADERS))),
                   tips=PRICE_TIPS) + _note(counted))


def _picking_words(rules: dict, model_rules: str) -> tuple[str, str]:
    """
    Say in words what picked the purchases.

    Args:
        rules (dict): backtester.ModelYardstick.rules.
        model_rules (str): The saved "Model rules" choice
            (backtester.ModelResults.saved_model_rules): only at All pairs
            does a saved model allow every gap and any closing day.

    Returns:
        tuple[str, str]: The rules in one phrase, and the line about a saved
            choice that was not used ("" when the single k is what is saved).
    """
    k = f"{rules['k']:g}"
    low, high = (f"{100 * edge:g}" for edge in rules["spread_band"])
    days = rules["buy_min_days_to_close"]
    parts = [PRICE_RULE_K.format(k=k), PRICE_RULE_BAND.format(low=low, high=high)]
    if rules["tier_floors"]:
        parts.append(PRICE_RULE_TIERS)
    parts.append(PRICE_RULE_NO_CLOSE if days is None else PRICE_RULE_CLOSE.format(days=days))
    words = f"{', '.join(parts[:-1])} and {parts[-1]}"
    not_used = rules["not_used"]
    if not_used is None:
        return words, ""
    model = not_used in config.MODEL_NAMES
    name = (f"A model ({config.MODEL_NAMES[not_used]})" if model
            else {"category_k": "Per-category k", "k_by_days": "K by days"}[not_used])
    every_pair = model and model_rules == config.MODEL_RULES_ALL
    return words, (PRICE_NOT_USED.format(name=name, k=k)
                   + (PRICE_NOT_USED_MODEL if every_pair else ""))


def _price_section(ctx: _Build, reg: _Reg) -> str:
    """
    The "Models against the Kalshi price" section.

    Args:
        ctx (_Build): What the build gives every section.
        reg (_Reg): Unused: the section has no menu.

    Returns:
        str: HTML for the body: what the comparison is, the purchases (all of
            them, then without the test's first live run hour) or why there
            are none, every tested hour, and each month's k; or one line
            saying there is no comparison.
    """
    results = ctx.results
    found = results.yardstick
    if found is None:
        return _note(PRICE_EMPTY)
    saved = "" if found.rules is None else PRICE_SIMPLE_SAVED.format(k=f"{found.rules['k']:g}")
    parts = [_note(PRICE_LEAD), _note(PRICE_SIMPLE.format(saved=saved)),
             f"<h3>{_esc(PRICE_BOUGHT_HEADING)}</h3>"]
    if found.purchases is None:
        parts.append(_note(PRICE_NONE.format(why=found.why_no_purchases)))
    else:
        words, not_used = _picking_words(found.rules, results.saved_model_rules)
        parts.append(_note(PRICE_BOUGHT.format(rules=words)))
        if not_used:
            parts.append(_note(not_used))
        parts.append(_comparison_html(found.purchases, found.forecasts))
        parts.append(_note(PRICE_FIRST.format(first=_count_text(found.first_hour_purchases))))
        parts.append(f"<h3>{_esc(PRICE_FIRST_HEADING)}</h3>")
        parts.append(_comparison_html(found.without_first, found.forecasts))
    parts.append(f"<h3>{_esc(PRICE_HOURS_HEADING)}</h3>" + _note(PRICE_HOURS))
    parts.append(_comparison_html(found.hours, found.forecasts))
    absent = [config.MODEL_NAMES[kind] for kind in config.MODEL_FILE_KINDS
              if kind in results.not_trained]
    if absent:
        parts.append(_note(PRICE_NOT_TRAINED.format(models=", ".join(absent))))
    rows = [[_month_text(month), _figure_text(k, _two), _figure_text(gap, _three),
             _figure_text(share, _share), _count_text(pairs),
             "" if why is None else PRICE_MONTHS_WHY.format(why=why)]
            for month, k, gap, share, pairs, _hours, why in found.months]
    parts.append(f"<h3>{_esc(PRICE_MONTHS_HEADING)}</h3>" + _note(PRICE_MONTHS)
                 + _table(PRICE_MONTHS_HEADERS, rows, numeric=(1, 2, 3, 4)))
    return "".join(parts)


# ── Training choices ──

def _rows_choice(changes: tuple[str, ...]) -> str:
    """
    Find how much each training row counted.

    Args:
        changes (tuple[str, ...]): Names from config.MODEL_TRAINING_CHANGES.

    Returns:
        str: One of config.MODEL_ROW_WEIGHT_CHOICES.
    """
    if "sized_to_events" in changes:
        # That change sets the row weights itself
        return "pair_planned"
    return next((name for name in changes if name in config.MODEL_ROW_WEIGHT_NOTES), "hour")


def _choice_rows(changes: tuple[str, ...]) -> list[tuple[str, str]]:
    """
    Put a set of training choices into words.

    Args:
        changes (tuple[str, ...]): Names from config.MODEL_TRAINING_CHANGES.

    Returns:
        list[tuple[str, str]]: Each choice's name and what was chosen, always
            the same six in the same order. Model settings reads "Picked each
            month" when training held events back to pick them.
    """
    def pick(texts: tuple[str, str, str], name: str) -> tuple[str, str]:
        """
        Give one on-or-off choice its words.

        Args:
            texts (tuple[str, str, str]): Its name, then its words when off and when on.
            name (str): Its name in config.MODEL_CHANGES.

        Returns:
            tuple[str, str]: Its name and the words that apply.
        """
        return texts[0], texts[2 if name in changes else 1]

    settings = pick(CHOICES_SETTINGS, "sized_to_events")
    # Training holds events back, and so picks settings, only when the models start from the
    # price, are calibrated on every event and are not sized to events
    if {"price_start", "all_events"} <= set(changes) and "sized_to_events" not in changes:
        settings = (CHOICES_SETTINGS[0], CHOICES_PICKED)
    return [pick(CHOICES_START, "price_start"), pick(CHOICES_CALIBRATED, "all_events"),
            settings, pick(CHOICES_INPUTS, "reshaped_inputs"),
            (CHOICES_ROWS, CHOICES_ROW_LABELS[_rows_choice(changes)]),
            pick(CHOICES_AVERAGE, "equal_average")]


def _choices_compared(results: Any) -> list[tuple[str, str, str]]:
    """
    Set the choices the page's models were trained with beside today's settings.

    Args:
        results (Any): The backtester.ModelResults.

    Returns:
        list[tuple[str, str, str]]: Each choice's name, what the models were
            trained with, and what a training run would use now.
    """
    # What config.py is set to while this page is built, by the names training records
    now = _choice_rows(config.model_training_changes_now())
    return [(name, then, today) for (name, then), (_, today)
            in zip(_choice_rows(results.changes), now, strict=True)]


def _stale_note(results: Any) -> str:
    """
    Warn when the page's models were trained with other choices than today's settings.

    Args:
        results (Any): The backtester.ModelResults.

    Returns:
        str: HTML for one warning naming the choices that differ, or "" when none does.
    """
    differ = [CHOICES_CHANGED.format(name=name, then=then, now=today)
              for name, then, today in _choices_compared(results) if then != today]
    return _note(CHOICES_STALE.format(what="; ".join(differ)), "warn") if differ else ""


def _choices_section(ctx: _Build, reg: _Reg) -> str:
    """
    The "Training choices" section.

    Args:
        ctx (_Build): What the build gives every section.
        reg (_Reg): Unused: the section has no menu.

    Returns:
        str: HTML for the body: a note, a table of the choices, and the
            command that trains only what changed.
    """
    return (_note(CHOICES_LEAD)
            + _table(CHOICES_HEADERS, [list(row) for row in _choices_compared(ctx.results)])
            + _note(CHOICES_COMMAND)
            + f'<pre class="command">{_esc(config.NEW_MODELS_COMMAND)}</pre>')


# ── Accuracy tests ──

def _inline_html(text: str) -> str:
    """
    Write one line of a report, with its bold and code marks.

    Args:
        text (str): The line, in Markdown.

    Returns:
        str: HTML, with everything else in the line escaped.
    """
    marked = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", _esc(text))
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", marked)


def _report_html(lines: list[str]) -> str:
    """
    Turn a report's Markdown into HTML.

    It reads only what the accuracy test writes: "##" headings, "-" lists,
    ">" notes, tables and plain lines. Anything else comes out as plain text.

    Args:
        lines (list[str]): The report's lines, without its title.

    Returns:
        str: The HTML.
    """
    parts, bullets, table = [], [], []

    def finish() -> None:
        """Write out the list or table that has just ended, if there is one."""
        if bullets:
            parts.append('<ul class="how">' + "".join(f"<li>{_inline_html(one)}</li>"
                                                      for one in bullets) + "</ul>")
        if table:
            # The second line of a Markdown table only marks where its header ends
            parts.append(_table(tuple(table[0]), table[2:]))
        bullets.clear()
        table.clear()

    for line in (one.strip() for one in lines):
        if line.startswith("|"):
            if bullets:
                finish()
            table.append([cell.strip() for cell in line.strip("|").split("|")])
            continue
        if line.startswith("- "):
            if table:
                finish()
            bullets.append(line[2:])
            continue
        finish()
        if line.startswith("#"):
            parts.append(f"<h3>{_inline_html(line.lstrip('#').strip())}</h3>")
        elif line.startswith(">"):
            parts.append(f'<p class="warn">{_inline_html(line[1:].strip())}</p>')
        elif line:
            parts.append(f"<p>{_inline_html(line)}</p>")
    finish()
    return "".join(parts)


def _report_time(path: Path) -> float:
    """
    Find when a report was written, to put the newest first.

    Args:
        path (Path): The report.

    Returns:
        float: Seconds since 1970; 0 when the file cannot be read, so it comes
            last and _report_block says why.
    """
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _report_block(path: Path, shown: bool) -> str:
    """
    Draw one report, which opens and closes with a click.

    Args:
        path (Path): The report.
        shown (bool): Whether it starts open.

    Returns:
        str: HTML: its title, its answer (its first bold words, when it has
            any) and its day on the line always shown, then the report. One
            warning when the file cannot be read.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        # The bot's own clock, so the page does not follow the computer's time zone
        day = datetime.fromtimestamp(path.stat().st_mtime, UTC).astimezone(
            config.SCHEDULED_RUN.zone()).date()
    except (OSError, ValueError) as exc:
        return _note(TESTS_UNREADABLE.format(name=path.name, reason=_one_line(exc)), "warn")
    titles = [number for number, line in enumerate(lines) if line.startswith("# ")]
    title = lines.pop(titles[0])[2:].strip() if titles else path.name
    answer = next((found.group(0) for line in lines
                   if (found := re.match(r"\*\*.+?\*\*", line))), "")
    return (f"<details{' open' if shown else ''}><summary>{_esc(title)} {_inline_html(answer)} "
            f'<span class="sub">{_esc(TESTS_WRITTEN.format(day=_full_day_text(day)))}</span>'
            f"</summary>{_report_html(lines)}</details>")


def _tests_section(ctx: _Build, reg: _Reg) -> str:
    """
    The "Accuracy tests" section.

    Args:
        ctx (_Build): What the build gives every section.
        reg (_Reg): Unused: the section has no menu.

    Returns:
        str: HTML for the body: a note and every report in the accuracy
            test's folder, newest first and the newest open; or one line
            saying no test has been run, or why the folder cannot be read.
    """
    try:
        names = [] if ctx.reports is None else os.listdir(ctx.reports)
    except FileNotFoundError:
        names = []
    except OSError as exc:
        return _note(TESTS_NO_FOLDER.format(reason=_one_line(exc)), "warn")
    # A name that starts with a dot is the computer's own file, not a report
    found = sorted((ctx.reports / name for name in names
                    if name.endswith(".md") and not name.startswith(".")),
                   key=lambda path: (-_report_time(path), path.name))
    if not found:
        return _note(TESTS_EMPTY)
    return _note(TESTS_LEAD) + "".join(_report_block(path, number == 0)
                                       for number, path in enumerate(found))


# ── Old events against new events ──

def _learned_averages(checks: tuple) -> list[float | None]:
    """
    Average a model's log loss less the price's over every month's hours, for each set of hours.

    A month counts by its hours, so the average is the log loss of all those
    hours together. A month whose log loss is missing is left out.

    Args:
        checks (tuple): One kind's entries (backtester.ModelResults.month_checks).

    Returns:
        list[float | None]: The averages in LEARNED_PARTS' order, None for a
            set with no hour scored.
    """
    averages: list[float | None] = []
    for place in range(1, 1 + len(LEARNED_PARTS)):
        hours, total = 0, 0.0
        for entry in checks:
            count, _events, model, price = entry[place]
            if model[0] is not None and price[0] is not None:
                hours += count
                total += count * (model[0] - price[0])
        averages.append(total / hours if hours else None)
    return averages


def _learned_section(ctx: _Build, reg: _Reg) -> str:
    """
    The "Old events against new events" section.

    Args:
        ctx (_Build): What the build gives every section.
        reg (_Reg): Unused: the section has no menu.

    Returns:
        str: HTML for the body: a row for each model over every month
            together, then a table for each model with three rows a month
            (the hours it learned from, the new month, and the new month's
            new events); or one line saying there is nothing to show.
    """
    results = ctx.results
    kinds = _kinds_with(results, results.month_checks)
    if not kinds:
        return _note(LEARNED_EMPTY)
    single = LEARNED_PARTS_SINGLE if _holds_singles(results) else ""
    parts = [_note(LEARNED_LEAD), _note(LEARNED_PARTS_NOTE.format(single=single)),
             f"<h3>{_esc(LEARNED_ALL_HEADING)}</h3>", _note(LEARNED_ALL),
             _table(LEARNED_ALL_HEADERS,
                    [[config.MODEL_NAMES[kind],
                      *(NOT_AVAILABLE if average is None else _signed(average)
                        for average in _learned_averages(results.month_checks[kind]))]
                     for kind in kinds], numeric=(1, 2, 3))]
    for kind in kinds:
        rows = []
        for month, *sets, _ranking in results.month_checks[kind]:
            for name, (hours, events, model, price) in zip(LEARNED_PARTS, sets, strict=True):
                # Each score of the model's beside the price's: log loss, Brier, accuracy ratio
                scores = [_figure_text(score, write)
                          for pair, write in zip(zip(model, price, strict=True),
                                                 (_three, _three, _two), strict=True)
                          for score in pair]
                rows.append([_month_text(month), name, _count_text(hours), _count_text(events),
                             *scores])
        parts.append(f"<h3>{_esc(config.MODEL_NAMES[kind])}</h3>")
        parts.append(_table(LEARNED_HEADERS, rows,
                            numeric=tuple(range(2, len(LEARNED_HEADERS))), tips=LEARNED_TIPS))
    parts.append(_missing_note(results, kinds, LEARNED_MISSING))
    return "".join(parts)


# ── Hourly entry check ──

def _entry_rows(results: Any, kinds: list[str]) -> tuple[list[list[str]], tuple]:
    """
    The rows of the hourly entry check: three rows for each kind of model.

    Args:
        results (Any): The backtester.ModelResults.
        kinds (list[str]): The kinds to list, in table order.

    Returns:
        tuple[list[list[str]], tuple]: The rows of cell text, and the indexes
            of the rows that begin a kind's group (all but the first kind's).
    """
    rows: list[list[str]] = []
    starts = []
    for kind in kinds:
        if rows:
            starts.append(len(rows))
        for key, label in ENTRY_SETS:
            part = results.entry_check[kind][key]
            bought, paid = _real(part["bought"]), _real(part["paid"])
            share = (NOT_AVAILABLE if not bought or paid is None
                     else _share(paid / bought))
            rows.append([config.MODEL_NAMES[kind], label, _count_text(part["pairs"]),
                         _count_text(part["events"]), _count_text(part["bought"]),
                         _count_text(part["paid"]), share,
                         _figure_text(part["mean_p"], _share)])
    return rows, tuple(starts)


def _entry_section(ctx: _Build, reg: _Reg) -> str:
    """
    The "Hourly entry check" section.

    Args:
        ctx (_Build): What the build gives every section.
        reg (_Reg): Unused: the section has no menu.

    Returns:
        str: HTML for the body: what the check asks, one table with three
            rows for each model, and how to read it; or one line saying there
            is no check to show.
    """
    results = ctx.results
    kinds = _kinds_with(results, results.entry_check)
    if not kinds:
        return _note(ENTRY_EMPTY)
    rows, starts = _entry_rows(results, kinds)
    return (_note(ENTRY_LEAD)
            + _table(ENTRY_HEADERS, rows, numeric=tuple(range(2, len(ENTRY_HEADERS))),
                     tips=ENTRY_TIPS, starts=starts)
            + _note(ENTRY_NOTE) + _missing_note(results, kinds, ENTRY_MISSING))


# ── Calibration ──

def _calibration_traces(go: Any, results: Any, kinds: list[str]) -> list:
    """
    One line with markers for each model: its forecast against its share paid.

    Args:
        go (Any): plotly.graph_objects.
        results (Any): The backtester.ModelResults.
        kinds (list[str]): The kinds to draw, in legend order.

    Returns:
        list: One trace for each kind, in the kind's colour and dash
            (_column_style), with each slice's rows and events in its hover
            text. Plain lists only.
    """
    traces = []
    for kind in kinds:
        points = []
        for piece in results.calibration[kind]:
            figures = [_real(value) for value in piece]
            if None not in figures:
                points.append(figures)
        color, dash = _column_style(config.MODEL_NAMES[kind])
        traces.append(go.Scatter(
            x=[point[0] for point in points], y=[point[1] for point in points],
            mode="lines+markers", name=_plot_text(config.MODEL_NAMES[kind]),
            line={"color": color, "dash": dash, "width": 2}, marker={"color": color, "size": 7},
            customdata=[[round(point[2]), round(point[3])] for point in points],
            hovertemplate=CALIBRATION_HOVER))
    return traces


def _calibration_section(ctx: _Build, reg: _Reg) -> str:
    """
    The "Calibration" section.

    Args:
        ctx (_Build): What the build gives every section; its chart library
            must have loaded (the section is built only then).
        reg (_Reg): Unused: the section has no menu.

    Returns:
        str: HTML for the body: how to read the chart, the chart (one line for
            each model against a dashed diagonal), or one line saying there
            are no calibration figures to show.
    """
    results = ctx.results
    kinds = _kinds_with(results, results.calibration)
    if not kinds:
        return _note(CALIBRATION_EMPTY)
    go = ctx.go
    traces = _calibration_traces(go, results, kinds)
    # A forecast that matches what happened sits on this line
    traces.append(go.Scatter(x=[0, 1], y=[0, 1], mode="lines", name=CALIBRATION_DIAGONAL,
                             line={"color": "#9e9e9e", "dash": "dash", "width": 1},
                             hoverinfo="skip"))
    percent = {"range": [0, 1], "tickformat": ".0%"}
    chart = _chart(go, CALIBRATION_CHART, traces, "chart-calibration", y_title="Share paid",
                   y_ticks=percent, x_axis={"title": {"text": "Mean forecast"}, **percent},
                   height=_CALIBRATION_HEIGHT)
    # This chart sits in no menu's view, so the page must still load Plotly for it
    ctx.drew = True
    return (_note(CALIBRATION_LEAD.format(bins=config.MODEL_CALIBRATION_BINS))
            + _note(CALIBRATION_HOVER_NOTE)
            + f'<div class="chart-one">{chart}</div>'
            + _missing_note(results, kinds, CALIBRATION_MISSING))


# ── Top input columns ──

# What a single-contract model's column names start with: model_wrappers.OWN_PREFIX,
# typed here because the page imports no module that trains a model
_OWN_PREFIX = "own_"


def _input_meanings(reshaped: bool) -> dict[str, str]:
    """
    What each input column holds, in plain words, by its name.

    Args:
        reshaped (bool): Whether the models reshaped their inputs.

    Returns:
        dict[str, str]: For reshaped inputs, the columns made from the pair
            database's, then those handed on beside them as stored, in the
            order the models read them; else the database's own columns. Then
            the same for a single-contract model's columns, own_ in front.
    """
    stored = pair_features.COLUMN_MEANINGS
    if not reshaped:
        return {**stored,
                **{_OWN_PREFIX + name: stored[name] for name in pair_features.CONTRACT_COLUMNS}}
    return {**config.MODEL_RESHAPED_COLUMNS,
            **{name: stored[name] for name in pair_features.KEPT_AS_STORED_COLUMNS},
            **config.MODEL_CONTRACT_RESHAPED_COLUMNS,
            **{_OWN_PREFIX + name: stored[name]
               for name in pair_features.CONTRACT_KEPT_AS_STORED_COLUMNS}}


def _definition(name: str, reshaped: bool) -> tuple[str, str]:
    """
    A short definition of one input column, and its formula.

    Args:
        name (str): The column.
        reshaped (bool): Whether the models reshaped their inputs.

    Returns:
        tuple[str, str]: What the column is, in a sentence or three, and its
            formula, "" when it needs none. A column with no short definition,
            as most of the pair database's own columns have none, gets the
            longer one of _input_meanings, or "". So does a contract's width
            when the inputs are not reshaped: the short one counts a missing
            bid as $0, and the database leaves the width empty then.
    """
    short = input_definitions.DEFINITIONS.get(name)
    if short is None or (name.endswith("_width") and not reshaped):
        short = _input_meanings(reshaped).get(name, ""), ""
    what, formula = short
    return what, f"{INPUT_FORMULA} {formula}" if formula else ""


class _TipBoxes:
    """
    The hidden boxes that say what a name in the "Top input columns" section means.

    A name has one box, which every panel of dots and table that shows the name
    points at by its id. The page's script shows it beside the pointer.
    """

    def __init__(self, reshaped: bool) -> None:
        """
        Start with no boxes.

        Args:
            reshaped (bool): Whether the models reshaped their inputs, which
                decides what an input column's name means.
        """
        self._reshaped = reshaped
        self._ids: dict[str, str] = {}
        self._boxes: list[str] = []

    def box(self, name: str) -> str:
        """
        The id of a name's box, which is made the first time it is asked for.

        Args:
            name (str): An input column, or a figure's header (INPUTS_TIPS).

        Returns:
            str: The box's id, such as "tip-3". The box of a column with no
                definition holds its name alone.
        """
        if name not in self._ids:
            self._ids[name] = f"tip-{len(self._ids)}"
            lines = "".join(f"<p>{_esc(line)}</p>" for line in self._meaning(name))
            self._boxes.append(f'<div id="{self._ids[name]}" class="tip" role="tooltip" hidden>'
                               f"<strong>{_esc(name)}</strong>{lines}</div>")
        return self._ids[name]

    def attribute(self, name: str) -> str:
        """
        The attribute that gives a table cell holding a name its box.

        Args:
            name (str): An input column, or a figure's header (INPUTS_TIPS).

        Returns:
            str: ' aria-describedby="tip-3"', which a screen reader follows too,
                or "" for a column with no definition.
        """
        return f' aria-describedby="{self.box(name)}"' if self._meaning(name) else ""

    def html(self) -> str:
        """
        Every box asked for so far.

        Returns:
            str: HTML for the hidden boxes.
        """
        return "".join(self._boxes)

    def _meaning(self, name: str) -> list[str]:
        """
        What a name means, as the lines under it in its box.

        Args:
            name (str): An input column, or a figure's header (INPUTS_TIPS).

        Returns:
            list[str]: Its lines; empty for a column with no definition.
        """
        told = (INPUTS_TIPS[name],) if name in INPUTS_TIPS else _definition(name, self._reshaped)
        return [line for line in told if line]


def _effect_cells(figures: tuple | None) -> str:
    """
    One input column's two effects on one model's forecast, as table cells.

    Args:
        figures (tuple | None): (column, weight, effect, combined effect), or
            None when the model has none.

    Returns:
        str: Two cells, each holding its figure as well for the pop-up to sort
            by; "n/a", with no figure, for one that is missing.
    """
    cells = ""
    for value in (figures or (None,) * 4)[2:]:
        number = _real(value)
        held = "" if number is None else f' data-v="{number:.6g}"'
        cells += f'<td class="num"{held}>{_esc(_figure_text(value, _points))}</td>'
    return cells


def _figure_headers(tag: Callable[[str, str], str], boxes: _TipBoxes) -> str:
    """
    The headers of one model's three figures, each with a box that says what it means.

    Args:
        tag (Callable[[str, str], str]): Makes a header cell from its text and
            the attribute that names its box.
        boxes (_TipBoxes): The section's boxes.

    Returns:
        str: HTML for the cells.
    """
    return "".join(tag(name, boxes.attribute(name))
                   for name in (INPUTS_WEIGHT, INPUTS_ALONE, INPUTS_TOGETHER))


def _inputs_table(results: Any, kinds: list[str], boxes: _TipBoxes) -> str:
    """
    The input columns each model leaned on most: rank down the side, four columns for each model.

    Args:
        results (Any): The backtester.ModelResults.
        kinds (list[str]): The kinds to list, in table order.
        boxes (_TipBoxes): The section's boxes, which say what each name means.

    Returns:
        str: HTML for the table: a rank from 1 down, which stays in view when the
            table is scrolled sideways, and for each kind the column's name, its
            weight as a percent and its two effects in points; a cell is blank
            where a kind lists fewer columns than the rows below.
    """
    limit = config.MODEL_IMPORTANCE_TOP
    lists = {kind: list(results.importance[kind])[:limit] for kind in kinds}
    effects = {kind: {entry[0]: entry for entry in results.input_effects.get(kind, ())}
               for kind in kinds}
    depth = max(len(columns) for columns in lists.values())
    header_top = f'<th scope="col" rowspan="2" class="rank">{_esc(INPUTS_RANK)}</th>' + "".join(
        f'<th scope="colgroup" colspan="4" class="group">{_esc(config.MODEL_NAMES[kind])}</th>'
        for kind in kinds)
    second = "".join(
        f'<th scope="col">{_esc(INPUTS_COLUMN)}</th>' + _figure_headers(
            lambda name, tip: f'<th scope="col" class="num"{tip}>{_esc(name)}</th>', boxes)
        for _ in kinds)
    lines = []
    for place in range(depth):
        cells = ""
        for kind in kinds:
            if place < len(lists[kind]):
                name, weight = lists[kind][place]
                cells += (f"<td{boxes.attribute(name)}>{_esc(name)}</td>"
                          f'<td class="num">{_esc(_figure_text(weight, _share))}</td>'
                          + _effect_cells(effects[kind].get(name)))
            else:
                cells += "<td></td>" * 4
        lines.append(f'<tr><td class="num rank">{place + 1}</td>{cells}</tr>')
    return (f'<div class="wide scroll tight"><table><tr>{header_top}</tr><tr>{second}</tr>'
            f'{"".join(lines)}</table></div>')


def _all_inputs_popup(results: Any, kinds: list[str], reg: _Reg, boxes: _TipBoxes) -> str:
    """
    The pop-up the link under the table opens: every input column of every model.

    Args:
        results (Any): The backtester.ModelResults.
        kinds (list[str]): The kinds with effects, in table order.
        reg (_Reg): Told of the pop-up, so the page's script opens, closes and
            sorts it.
        boxes (_TipBoxes): The section's boxes, which say what each name means.

    Returns:
        str: HTML for the closed pop-up: one row for each input
            column, heaviest for the first model first, and for each model
            its weight and two effects, its cells empty for a column it does
            not read. Each cell holds its figure for sorting.
    """
    by_kind = {kind: {entry[0]: entry for entry in results.input_effects[kind]} for kind in kinds}
    names = list(dict.fromkeys(name for entries in by_kind.values() for name in entries))
    count = 0

    def head(name: str, tip: str) -> str:
        """One clickable header, numbered from the left so the script knows its column."""
        nonlocal count
        cell = (f'<th scope="col" aria-sort="none" id="{ALL_INPUTS_ID}-head-{count}"'
                f'{_num_class(count, tuple(range(1, 3 * len(kinds) + 1)))}{tip}>'
                f'<button type="button">{_esc(name)}</button></th>')
        count += 1
        return cell

    second = head(INPUTS_COLUMN, "") + "".join(_figure_headers(head, boxes) for _ in kinds)
    top = "<td></td>" + "".join(
        f'<th scope="colgroup" colspan="3" class="group">{_esc(config.MODEL_NAMES[kind])}</th>'
        for kind in kinds)
    lines = []
    for name in names:
        cells = ""
        for kind in kinds:
            figures = by_kind[kind].get(name)
            if figures is None:
                # A column this model does not read: empty cells, which sort last
                cells += '<td class="num"></td>' * 3
                continue
            weight = _real(figures[1])
            held = "" if weight is None else f' data-v="{weight:.6g}"'
            cells += (f'<td class="num"{held}>{_esc(_figure_text(weight, _share))}</td>'
                      + _effect_cells(figures))
        lines.append(f'<tr><th scope="row" data-v="{_esc(name)}"{boxes.attribute(name)}>'
                     f"{_esc(name)}</th>{cells}</tr>")
    reg.popups.append(ALL_INPUTS_ID)
    return (f'<dialog id="{ALL_INPUTS_ID}" aria-labelledby="{ALL_INPUTS_ID}-title">'
            f'<div class="dialog-top"><div><h3 id="{ALL_INPUTS_ID}-title">'
            f"{_esc(ALL_INPUTS_TITLE)}</h3>{_note(ALL_INPUTS_LEAD)}</div>"
            f'<button type="button" id="{ALL_INPUTS_ID}-close">{_esc(ALL_INPUTS_CLOSE)}</button>'
            f'</div><div class="dialog-table tight"><table><thead><tr>{top}</tr><tr>{second}</tr></thead>'
            f'<tbody id="{ALL_INPUTS_ID}-rows">{"".join(lines)}</tbody></table></div></dialog>')


def _shades(values: list[float | None]) -> list[float | None]:
    """
    Place each value between a column's low and high values, for its dot's colour.

    The 5% lowest values all count as low and the 5% highest as high, so one
    extreme value does not give every other dot one colour. A column that
    hardly varies between those two uses its lowest and highest value.

    Args:
        values (list[float | None]): One column's values; None where a row has none.

    Returns:
        list[float | None]: 0 (low) to 1 (high) for each value, None for None.
    """
    known = sorted(value for value in values if value is not None)
    if not known:
        return [None] * len(values)
    low, high = known[int(0.05 * (len(known) - 1))], known[int(0.95 * (len(known) - 1))]
    if low == high:
        low, high = known[0], known[-1]
    span = (high - low) or 1.0
    return [None if value is None else round(min(max((value - low) / span, 0.0), 1.0), 3)
            for value in values]


def _swarm_heights(pushes: list[float], slice_width: float) -> list[float]:
    """
    Spread one column's dots up and down so dots with about the same push do not hide each other.

    Args:
        pushes (list[float]): Where each dot sits from left to right.
        slice_width (float): Dots in one slice this wide are stacked, one
            above the row's middle, the next below it, and so on.

    Returns:
        list[float]: How far each dot sits from the row's middle, at most
            _SWARM_REACH either way; the same dots always give the same places.
    """
    taken: dict[int, int] = {}
    steps = []
    for push in pushes:
        place = math.floor(push / slice_width) if slice_width > 0 else 0
        turn = taken.get(place, 0)
        taken[place] = turn + 1
        steps.append((turn + 1) // 2 * (1 if turn % 2 else -1))
    furthest = max((abs(step) for step in steps), default=0)
    # A thin row keeps its dots close together instead of filling its whole height
    scale = _SWARM_REACH / max(furthest, 12)
    return [round(step * scale, 3) for step in steps]


def _swarm_traces(go: Any, columns: tuple, visible: bool, axes: tuple[str, str]) -> list:
    """
    The dots of one model's panel for one kind of SHAP value.

    Args:
        go (Any): plotly.graph_objects.
        columns (tuple): ((column, ((value, push), ...)), ...), the largest
            average push first.
        visible (bool): Whether the dots are drawn when the page opens.
        axes (tuple[str, str]): The panel's x and y axes as Plotly names them,
            such as ("x2", "y2").

    Returns:
        list: The traces (one set of dots each), a row for each column: the
            hours where the column has a value, coloured by it, and the hours
            where it has none, in grey. A column with no hour of one sort has
            no trace for it.
    """
    reach = max((abs(push) for _, dots in columns for _, push in dots), default=0.0)
    width = 2 * reach * 100 / _SWARM_SLICES
    traces = []
    for place, (name, dots) in enumerate(columns):
        pushes = [round(push * 100, 2) for _, push in dots]
        shades = _shades([value for value, _ in dots])
        heights = _swarm_heights(pushes, width)
        for empty in (True, False):
            picked = [n for n, shade in enumerate(shades) if (shade is None) is empty]
            if not picked:
                continue
            colour = {"color": _SWARM_EMPTY} if empty else {
                "color": [shades[n] for n in picked], "cmin": 0, "cmax": 1,
                "colorscale": [list(stop) for stop in _SWARM_COLOURS]}
            traces.append(go.Scattergl(
                x=[pushes[n] for n in picked], y=[round(heights[n] - place, 3) for n in picked],
                xaxis=axes[0], yaxis=axes[1], mode="markers", name=_plot_text(name),
                showlegend=False, visible=visible,
                marker={"size": 4, "opacity": 0.8, **colour},
                customdata=[NOT_AVAILABLE if empty else f"{dots[n][0]:.4g}" for n in picked],
                hovertemplate=SHAP_HOVER))
    return traces


def _swarm_chart(go: Any, tables: dict[str, tuple[tuple, tuple]]) -> tuple[str, dict]:
    """
    Every model's SHAP beeswarm in one chart: a panel for each model, side by side.

    A chart of dots takes two of a browser's few graphics slots whatever it
    shows, and browsers commonly allow about 16 on a page, so the models share
    one chart. Both kinds of SHAP value are drawn in it, the conditional dots
    hidden, and the page's script switches which show. Each panel has axes of
    its own, so its own scale, and a row for each column of the longest list on
    the chart. A panel is wide enough for its names, set in a fixed-width type,
    with room left for its dots, so a long column name widens every panel.

    Args:
        go (Any): plotly.graph_objects.
        tables (dict): kind -> (ModelResults.shap[kind], ModelResults.conditional_shap[kind]),
            in the order the panels are drawn.

    Returns:
        tuple[str, dict]: HTML for the chart, and what the script needs to show it:
            "plots" (each panel's subplot id, in order), "names_px" (the width of the
            names' strip, worked out here and nowhere else) and, for each of SHAP_KINDS,
            "visible" (for each trace, whether it shows) and "names" (for each panel's
            y axis, its rows' names, as a Plotly layout update).
    """
    listed = [table for both in tables.values() for table in both]
    rows = max(len(table) for table in listed)
    longest = max(len(name) for table in listed for name, _ in table)
    names_px = math.ceil(_SWARM_NAME_PX * longest) + 12
    cell = max(_SWARM_CELL, names_px + _SWARM_DOTS)
    width, height = cell * len(tables), _SWARM_ROW * rows + _SWARM_REST
    traces, plots, axes, titles = [], [], {}, []
    shown: dict[str, list[bool]] = {view: [] for view in SHAP_KINDS}
    names: dict[str, dict[str, list[str]]] = {view: {} for view in SHAP_KINDS}
    for panel, (kind, both) in enumerate(tables.items()):
        number = "" if panel == 0 else str(panel + 1)
        x, y = f"x{number}", f"y{number}"
        plots.append(x + y)
        for view, table in zip(SHAP_KINDS, both, strict=True):
            drawn = _swarm_traces(go, table, view == "interventional", (x, y))
            traces += drawn
            for other in SHAP_KINDS:
                shown[other] += [other == view] * len(drawn)
            names[view][f"yaxis{number}.ticktext"] = (
                [_plot_text(name) for name, _ in table] + [""] * (rows - len(table)))
        # The panel's strip of names is at its left, its dots and axis title in the rest
        left = panel * cell
        axes[f"xaxis{number}"] = {
            "domain": [(left + names_px) / width, (left + cell - 8) / width], "anchor": y,
            "title": {"text": SHAP_AXIS}, "gridcolor": _GRID, "automargin": True,
            "zeroline": True, "zerolinewidth": 1, "zerolinecolor": "#7a7a7a"}
        axes[f"yaxis{number}"] = {
            "anchor": x, "tickmode": "array", "tickvals": [-n for n in range(rows)],
            "ticktext": names["interventional"][f"yaxis{number}.ticktext"], "zeroline": False,
            "range": [0.6 - rows, 0.6], "gridcolor": _GRID, "automargin": True,
            "fixedrange": True, "tickfont": {"family": _SWARM_FONT, "size": 11}}
        titles.append({"text": f"<b>{_plot_text(config.MODEL_NAMES[kind])}</b>",
                       "xref": "paper", "yref": "paper", "x": (left + 4) / width, "y": 1,
                       "xanchor": "left", "yanchor": "bottom", "yshift": 4,
                       "showarrow": False, "font": {"size": 14}})
    fig = go.Figure(data=traces)
    # No template, which keeps the chart small. Almost no margin at the sides (Plotly adds a
    # few pixels for the numbers under the panels), so each panel is about its own share of
    # the width. The top margin holds the models' names and Plotly's buttons
    fig.update_layout(
        template="none", width=width, height=height, hovermode="closest", annotations=titles,
        margin={"l": 0, "r": 0, "t": 44, "b": 44}, paper_bgcolor="#ffffff",
        plot_bgcolor="#ffffff", font={"color": _INK, "size": 11})
    fig.update_layout(axes)
    # A fixed width: the page scrolls the row rather than squeeze the panels
    figure = fig.to_html(full_html=False, include_plotlyjs=False, div_id=_SWARM_CHART,
                         config={**_PLOT_CONFIG, "responsive": False},
                         default_height=f"{height}px", default_width=f"{width}px")
    told = {view: {"visible": shown[view], "names": names[view]} for view in SHAP_KINDS}
    return figure, {"plots": plots, "names_px": names_px, **told}


def _shap_menu(reg: _Reg) -> str:
    """
    The menu that picks which kind of SHAP value the chart of dots shows, and a line on each kind.

    Args:
        reg (_Reg): Told of the two lines as views of the menu, so the page's
            script shows the chosen kind's.

    Returns:
        str: HTML: the menu, opening on the first of SHAP_KINDS, and each
            kind's line, all but the first hidden.
    """
    options, lines, views = "", "", []
    for number, (name, label) in enumerate(SHAP_KINDS.items()):
        div = f"shap-note-{name}"
        options += (f'<option value="{name}"{" selected" if number == 0 else ""}>'
                    f"{_esc(label)}</option>")
        lines += (f'<div id="{div}"{"" if number == 0 else " hidden"}>'
                  f"{_note(SHAP_NOTES[name])}</div>")
        views.append({"div": div, "use": [0], "key": [name], "charts": []})
    reg.panel(["sel-shap"], views)
    return ('<div class="menus"><span>'
            f'<label for="sel-shap">{_esc(SHAP_LABEL)}</label>'
            f'<select id="sel-shap" autocomplete="off">{options}</select></span></div>' + lines)


def _shap_row(ctx: _Build, reg: _Reg, boxes: _TipBoxes) -> str:
    """
    The chart of dots above the table, a panel for each model, in a row that scrolls sideways.

    Args:
        ctx (_Build): What the build gives every section.
        reg (_Reg): Told of the menu's lines, and of what the chart shows for
            each of the menu's choices and which definition each panel's rows
            then have, so the page's script can switch the dots and show a
            definition when the pointer rests on a row.
        boxes (_TipBoxes): The section's boxes, which hold the definitions.

    Returns:
        str: HTML: a heading, how to read a panel, what the colours mean, the
            menu that picks the kind of SHAP value and the chart, in a box that
            scrolls sideways; one line in their place when the chart library
            did not load, and "" when no model has SHAP values.
    """
    kinds = _kinds_with(ctx.results, ctx.results.shap)
    if not kinds:
        return ""
    if ctx.go is None:
        return _note(CHARTS_UNAVAILABLE, "warn")
    menu = _shap_menu(reg)
    # This chart sits in no menu's view, so the page must still load Plotly for it
    ctx.drew = True
    tables = {kind: (ctx.results.shap[kind], ctx.results.conditional_shap[kind]) for kind in kinds}
    chart, told = _swarm_chart(ctx.go, tables)
    views = {}
    for place, view in enumerate(SHAP_KINDS):
        # For each panel one entry a row, "" where the panel's list has ended
        tips = [[boxes.box(name) for name, _ in both[place]]
                + [""] * (len(labels) - len(both[place]))
                for both, labels in zip(tables.values(), told[view]["names"].values(), strict=True)]
        views[view] = {**told[view], "tips": tips}
    reg.tips.append({"chart": _SWARM_CHART, "select": "sel-shap", "plots": told["plots"],
                     "names_px": told["names_px"], "views": views})
    low, high, none = SHAP_COLOURS
    ramp = ", ".join(colour for _, colour in _SWARM_COLOURS)
    key = (f'<div class="key">{_esc(low)}'
           f'<span class="ramp" style="background: linear-gradient(90deg, {ramp})"></span>'
           f'{_esc(high)}<span class="dot" style="background: {_SWARM_EMPTY}"></span>'
           f"{_esc(none)}</div>")
    single = any(config.is_contract_kind(kind) for kind in kinds)
    return (f"<h3>{_esc(SHAP_HEADING)}</h3>{_note(SHAP_LEAD)}"
            f"{_note(SHAP_SINGLE) if single else ''}{_note(SHAP_ROWS)}{key}{menu}"
            f'<div class="wide swarms">{chart}</div>'
            + _missing_note(ctx.results, kinds, SHAP_MISSING))


def _inputs_section(ctx: _Build, reg: _Reg) -> str:
    """
    The "Top input columns" section (HEADING_INPUTS).

    Args:
        ctx (_Build): What the build gives every section.
        reg (_Reg): Told of the chart's menu, its definitions and the pop-up,
            for the page's script.

    Returns:
        str: HTML for the body: a chart of dots with a panel for each model, in a
            row that scrolls sideways, under the menu that picks the kind of
            SHAP value; what the columns,
            weights and effects are and one table of them; the link to the
            pop-up with every input column; then, for models that reshaped
            their inputs, a table of what each column listed holds; and,
            hidden, the boxes that say what each name means; or one line
            saying there is none to show.
    """
    results = ctx.results
    kinds = _kinds_with(results, results.importance)
    if not kinds:
        return _note(INPUTS_EMPTY)
    reshaped = "reshaped_inputs" in results.changes
    listed = {name for kind in kinds
              for name, _ in results.importance[kind][:config.MODEL_IMPORTANCE_TOP]}
    meanings = [[name, what] for name, what in _input_meanings(reshaped).items()
                if reshaped and name in listed]
    measured = _kinds_with(results, results.input_effects)
    yes_no = any(name in ("a_no_bid", f"{_OWN_PREFIX}no_bid", *event_types.EVENT_TYPE_COLUMNS)
                 for kind in measured for name, *_ in results.input_effects[kind])
    single_listed = any(config.is_contract_kind(kind) for kind in kinds)
    single_measured = any(config.is_contract_kind(kind) for kind in measured)
    # Reshaped columns are named by what they are made from, whichever model reads them
    names = INPUTS_NAMES[reshaped] + (INPUTS_NAMES_SINGLE if single_listed and not reshaped else "")
    effects = INPUTS_EFFECTS.format(single=INPUTS_EFFECTS_SINGLE if single_measured else "")
    boxes = _TipBoxes(reshaped)
    reg.named = True
    return (_shap_row(ctx, reg, boxes)
            + _note(INPUTS_LEAD.format(top=config.MODEL_IMPORTANCE_TOP, names=names))
            + (_note(INPUTS_PRICE_START) if "price_start" in results.changes else "")
            + (_note(effects) if measured else "") + (_note(INPUTS_YES_NO) if yes_no else "")
            + _inputs_table(results, kinds, boxes)
            + (f'<p><button type="button" class="link" id="{ALL_INPUTS_ID}-open">'
               f"{_esc(ALL_INPUTS_LINK)}</button></p>" if measured else "")
            + (_table(INPUTS_MEANINGS, meanings) if meanings else "")
            + _missing_note(results, kinds, INPUTS_MISSING)
            + _missing_note(results, measured, EFFECTS_MISSING)
            + (_all_inputs_popup(results, measured, reg, boxes) if measured else "")
            # Last, once everything above has asked for its boxes
            + boxes.html())


# ── By month ──

def _month_end(start: date) -> date:
    """
    The last day of a month.

    Args:
        start (date): The month's first day.

    Returns:
        date: Its last day.
    """
    return (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def _month_money(point: Any, months: list[date], risk_free: Any) -> dict[date, dict]:
    """
    Cut one replay into months and work out each month's money figures.

    The Treasury bill yield is charged on the money in open trades, which
    can have been bought in an earlier month, so it is worked out over the
    whole replay and then cut, never from one month's days alone.

    Args:
        point (Any): The backtester.SweepPoint, from the first month on.
        months (list[date]): The months' first days, each on or after the
            replay's start.
        risk_free (Any): The treasury.RiskFreeRates, or None.

    Returns:
        dict[date, dict]: Month -> each of _MONTH_MONEY_ROWS' keys -> its
            figure. The win rate is None in a month with no trade bought, and
            the drawdown and two ratios in one that bought nothing and whose
            account never moved.
    """
    curve = point.equity_df
    days = [date.fromisoformat(str(day)[:10]) for day in curve["date"]]
    # The backtest page's own hurdle for its ratios, one yearly rate a day
    hurdle = dashboard._rf_hurdle(risk_free, curve, point.trades)
    found = {}
    for start in months:
        end = _month_end(start)
        rows = [place for place, day in enumerate(days) if start <= day <= end]
        # The day before the month opens it: the curve always holds one
        values = curve["portfolio_value"].iloc[rows[0] - 1:rows[-1] + 1]
        returns = curve["daily_return"].iloc[rows]
        bought = [trade for trade in point.trades if start <= trade.entry_date <= end]
        opening, closing = float(values.iloc[0]), float(values.iloc[-1])
        idle = not bought and values.nunique() == 1
        # Without rates the hurdle is one 0 for every day
        rate = hurdle if risk_free is None else hurdle[rows]
        found[start] = {
            "total_return": (closing - opening) / opening if opening else None,
            "trades": len(bought),
            "win_rate": (sum(trade.profit > 0 for trade in bought) / len(bought) if bought
                         else None),
            "final_balance": closing,
            # The page's other money figures use these same three functions
            "max_drawdown": None if idle else dashboard._max_drawdown(values)[0],
            "sharpe": None if idle else dashboard._sharpe(returns, rf=rate),
            "sortino": None if idle else dashboard._sortino(returns, rf=rate),
        }
    return found


def _months_columns(results: Any, view: Any) -> tuple[str, ...]:
    """
    The columns of the "By month" and "By mid spread" tables, in order.

    Args:
        results (Any): The backtester.ModelResults.
        view (backtester.ModelView): Any of its views.

    Returns:
        tuple[str, ...]: Kalshi's price, the saved settings' own column when
            they have one, then each model.
    """
    saved = tuple(name for name in view.columns if name == results.saved_name)
    return (config.MODEL_YARDSTICK_NAMES["price"], *saved,
            *(name for name in view.columns if name not in saved))


def _months_money(ctx: _Build, columns: tuple[str, ...]) -> dict[str, dict[date, dict]]:
    """
    Every column's money in each month, trading only what the saved rules allow.

    Args:
        ctx (_Build): What the build gives every section.
        columns (tuple[str, ...]): _months_columns' columns.

    Returns:
        dict[str, dict[date, dict]]: Column -> month -> _month_money's
            figures, without the months a column was not measured in.
    """
    rules, money = ctx.results.rules_replays, {}
    for column in columns[1:]:
        for start in ctx.starts:
            view = _view_at(ctx, start, config.MODEL_ROW_SETS[0])
            if column in view.not_measured:
                continue
            # A model's replay under the saved rules. A saved model that buys all
            # pairs has no narrower rules, so each model's own replay follows them
            mine = (rules.replays[start] if isinstance(rules, backtester.ModelRulesReplays)
                    else {})
            # The first month's replay runs to the last day, so it holds every later month
            money[column] = _month_money(mine.get(column, view.replays[column]),
                                         [month for month in ctx.starts if month >= start],
                                         ctx.risk_free)
            break
        else:
            money[column] = {}
    # A forecast at Kalshi's price never beats a pair's cost plus fee, so it holds cash
    opening = float(_view_at(ctx, ctx.starts[0], config.MODEL_ROW_SETS[0]).replays[
        columns[-1]].equity_df["portfolio_value"].iloc[0])
    money[columns[0]] = {start: {"total_return": 0.0, "trades": 0, "win_rate": None,
                                 "final_balance": opening, "max_drawdown": None,
                                 "sharpe": None, "sortino": None} for start in ctx.starts}
    return money


def _months_table(ctx: _Build, columns: tuple[str, ...], cell: Callable[[date, str], str],
                  *, counts: bool) -> str:
    """
    The "By month" table for one figure: a row for each month, a column for each forecast.

    Args:
        ctx (_Build): What the build gives every section.
        columns (tuple[str, ...]): _months_columns' columns.
        cell (Callable[[date, str], str]): Draws the cell of a month and column.
        counts (bool): Whether a month's hover says how many hours were scored.

    Returns:
        str: HTML.
    """
    results = ctx.results
    # These figures follow the saved rules, so a saved model's column stands for the settings
    marked = config.MODEL_NAMES.get(results.saved_model_kind)
    head = (f'<th scope="col">{_esc(MONTHS_HEADER)}</th>'
            + "".join(_header_cell(ctx, column, marked) for column in columns))
    lines = []
    for start in ctx.starts:
        name = _month_text(start)
        if results.data_through < _month_end(start):
            name = MONTHS_PART.format(month=name,
                                      day=_day_text(results.data_through, results.data_through))
        scored = results.month_scores[start]
        title = _tip(MONTHS_SCORED.format(rows=_noun(scored.rows, "hour"),
                                          events=_noun(scored.events, "event"))
                     if counts else None)
        lines.append(f'<tr><th scope="row"{title}>{_esc(name)}</th>'
                     + "".join(cell(start, column) for column in columns) + "</tr>")
    return f'<div class="scroll"><table><tr>{head}</tr>{"".join(lines)}</table></div>'


def _months_section(ctx: _Build, reg: _Reg) -> str:
    """
    The "By month" section.

    Args:
        ctx (_Build): What the build gives every section.
        reg (_Reg): Where the section registers its menu and views.

    Returns:
        str: HTML for the body: a menu of figures and one table that shows
            the figure chosen, by month, for Kalshi's price, the saved
            settings and every model. Every figure's table is in the page
            and all but the first are hidden.
    """
    return _months_block(ctx, reg) if ctx.results.month_scores else _note(MONTHS_EMPTY)


def _plain_number(value: Any) -> str:
    """
    Write a setting's value in full.

    Args:
        value (Any): The value.

    Returns:
        str: A number with a thousands comma and no trailing zeros ("0.00001",
            "1,500"), never in exponent form; anything else as text.
    """
    if _real(value) is None:
        return str(value)
    written = format(Decimal(str(value)), ",f")
    return written.rstrip("0").rstrip(".") if "." in written else written


def _settings_words(settings: Mapping[str, Any]) -> str:
    """
    Name every setting picked, in a few words.

    Args:
        settings (Mapping[str, Any]): Setting -> value, in the grid's order
            (config.MODEL_TUNING_GRIDS).

    Returns:
        str: Such as "25 rounds, depth 2, min. weight 1", "C 0.0001",
            "3 passes" or "own stop".
    """
    words = []
    for name, value in settings.items():
        number = _plain_number(value)
        if name == "n_estimators":
            words.append(f"{number} round{'' if value == 1 else 's'}")
        elif name == "max_depth":
            words.append(f"depth {number}")
        elif name == "min_child_weight":
            words.append(f"min. weight {number}")
        elif name == "passes":
            words.append(PICKED_OWN_STOP if value == config.MODEL_TUNING_EVENT_STOP
                         else f"{number} pass{'' if value == 1 else 'es'}")
        else:
            words.append(f"{name} {number}")
    return ", ".join(words)


def _pick_hover(pick: Any) -> str:
    """
    How the settings picked for one month's model did, and what the other rule would pick.

    Args:
        pick (backtester.ModelPick): A pick with settings.

    Returns:
        str: The score on the held-back events, how many other choices could not
            be told apart from the best, and the other rule's pick.
    """
    cautious = pick.rule == "one_standard_error"
    near = (PICK_NONE_NEAR if pick.near == 0 else PICK_ONE_NEAR if pick.near == 1
            else PICK_MANY_NEAR).format(near=pick.near, than="the best" if cautious else "it")
    told = (PICK_CAUTIOUS if cautious else PICK_LOWEST).format(
        tried=_count_text(pick.tried), score=_figure_text(pick.score, _three),
        events=_count_text(pick.events), worth=_figure_text(pick.worth, _whole), near=near)
    if pick.other is None:
        return told
    other = PICK_OTHER_LOWEST if cautious else PICK_OTHER_CAUTIOUS
    return told + other.format(other=_settings_words(pick.other))


def _picked_cell(pick: Any) -> str:
    """
    The "Settings picked" cell of one tuned model's month.

    Args:
        pick (backtester.ModelPick | None): The month's pick, or None when
            none was recorded.

    Returns:
        str: HTML for the cell: the settings picked, with how they scored on
            hover; "fixed" for a model with none to choose; "shipped" with the
            reason for one that picked nothing; "n/a" when nothing was recorded.
    """
    if pick is None:
        return f'<td class="num" title="{_esc(_PICKED_ROW.missing)}">{NOT_AVAILABLE}</td>'
    if pick.settings:
        shown, hover = _settings_words(pick.settings), _pick_hover(pick)
    elif pick.why_not == PICK_NO_SETTINGS:
        shown, hover = PICKED_FIXED, PICKED_FIXED_TIP
    else:
        why = (pick.why_not or "").strip()
        # The reason is model_lab's, written to follow "because": make it a sentence
        shown = PICKED_SHIPPED
        hover = why[:1].upper() + why[1:] + ("" if not why or why.endswith(".") else ".")
    return f'<td class="num"{_tip(hover)}>{_esc(shown)}</td>'


def _picked_note(results: Any) -> str:
    """
    The note under "Settings picked": how much was held back, and the rule the picks used.

    Args:
        results (Any): The backtester.ModelResults.

    Returns:
        str: Plain text. The rule's words are those of the rule the picks
            record.
    """
    share = config.MODEL_VALIDATION_SHARE
    note = PICKED_NOTE.format(fraction=_FRACTION_WORDS.get(share, f"{share:.0%}"),
                              events=config.MODEL_MIN_VALIDATION_EVENTS)
    rules = {pick.rule for picks in results.picked.values() for pick in picks if pick.rule}
    return note + (PICKED_BY_CAUTION if rules == {"one_standard_error"} else PICKED_BY_LOWEST)


def _figure_menu(reg: _Reg, prefix: str, menu_label: str, groups: list[tuple[str, list[_Row]]],
                 block: Callable[[_Row], str]) -> str:
    """
    A menu of figures and one block for each, of which the page shows the chosen one.

    Args:
        reg (_Reg): Where the menu and its views are registered.
        prefix (str): What the menu's and blocks' ids are named after ("months").
        menu_label (str): The words before the menu.
        groups (list[tuple[str, list[_Row]]]): The menu's groups in order,
            each its words and its figures. The first figure is shown at first.
        block (Callable[[_Row], str]): Draws a figure's table and notes.

    Returns:
        str: HTML: the menu, then every figure's block under a line that says
            what the figure means, all but the first hidden.
    """
    options, blocks, views = "", [], []
    for label, rows in groups:
        options += f'<optgroup label="{_esc(label)}">'
        for row in rows:
            first = not blocks
            div = f"{prefix}-{row.key}"
            options += (f'<option value="{_esc(row.key)}"{" selected" if first else ""}>'
                        f"{_esc(row.label)}</option>")
            blocks.append(f'<div id="{div}"{"" if first else " hidden"}>'
                          + _note(f"{row.label}: {row.tip}") + block(row) + "</div>")
            views.append({"div": div, "use": [0], "key": [row.key], "charts": []})
        options += "</optgroup>"
    menu = f"sel-{prefix}"
    reg.panel([menu], views)
    return (f'<div class="menus"><span><label for="{menu}">{_esc(menu_label)}</label>'
            f'<select id="{menu}" autocomplete="off">{options}</select></span></div>'
            + "".join(blocks))


def _months_block(ctx: _Build, reg: _Reg) -> str:
    """
    The menu of the "By month" table and the table for each of its figures.

    Args:
        ctx (_Build): What the build gives every section.
        reg (_Reg): Where the menu and views are registered.

    Returns:
        str: HTML: the menu, each figure's table with what the figure means
            (all but the first hidden), and which months' rankings
            calibration reversed, if any. The menu ends with a "Checks" group
            when it has a choice: the two figures on pairs at the cap with
            single-contract models, and the settings picked when any month's
            model picked some.
    """
    results = ctx.results
    columns = _months_columns(results, _view_at(ctx, ctx.starts[0], config.MODEL_ROW_SETS[0]))
    forecast_rows = {row.key: row for row in _FORECAST_ROWS}
    groups = [(label, [forecast_rows[key] for key in keys])
              for label, keys in (MONTHS_ACCURACY, MONTHS_LOSS)]
    money, money_note = {}, ""
    if results.saved_read_on is not None:
        groups.append((MONTHS_RETURN, list(_MONTH_MONEY_ROWS)))
        money = _months_money(ctx, columns)
        money_note = MONTHS_MONEY_NOTE.format(start=_full_day_text(ctx.starts[0]),
                                              price=columns[0])
    cap_row, size_row, _stake_row = _cap_rows()
    # The cap figures are the single-contract models' alone; the picks are any tuned model's
    checks = [cap_row, size_row] if _holds_singles(results) else []
    # With none picked in any month, each cell would say only that nothing was
    if any(pick.settings for picks in results.picked.values() for pick in picks
           if pick.month in results.month_scores):
        checks.append(_PICKED_ROW)
    if checks:
        groups.append((CHECKS_GROUP, checks))
    # The models with settings of their own, by column name; the average has none
    tuned = {config.MODEL_NAMES[kind]: kind for kind in config.MODEL_FILE_KINDS
             if kind != config.MODEL_AVERAGE_KIND}

    def forecast(row: _Row, start: date, column: str) -> str:
        """
        Draw one forecast score.

        Args:
            row (_Row): The score.
            start (date): The month.
            column (str): The column.

        Returns:
            str: HTML for the cell.
        """
        if column in _view_at(ctx, start, config.MODEL_ROW_SETS[0]).not_measured:
            return _not_measured_cell()
        scored = results.month_scores[start]
        return _forecast_cell(row, scored.metrics[row.key][column], scored.rows)

    def capped(row: _Row, start: date, column: str) -> str:
        """
        Draw one figure on pairs at the cap.

        Args:
            row (_Row): The figure.
            start (date): The month.
            column (str): The column.

        Returns:
            str: HTML for the cell.
        """
        return _cap_cell(row, results.month_scores[start], column)

    def picked(row: _Row, start: date, column: str) -> str:
        """
        Draw the settings picked for one month's model.

        Args:
            row (_Row): The "Settings picked" row.
            start (date): The month.
            column (str): The column.

        Returns:
            str: HTML for the cell.
        """
        kind = tuned.get(column)
        if kind is None:
            return f'<td class="num">{NOT_APPLICABLE}</td>'
        return _picked_cell(next((pick for pick in results.picked.get(kind, ())
                                  if pick.month == start), None))

    def amount(row: _Row, start: date, column: str) -> str:
        """
        Draw one money figure.

        Args:
            row (_Row): The figure.
            start (date): The month.
            column (str): The column.

        Returns:
            str: HTML for the cell.
        """
        figures = money[column].get(start)
        return _not_measured_cell() if figures is None else _money_cell(row, figures)

    writers = {**dict.fromkeys(forecast_rows, (forecast, MONTHS_FORECAST_NOTE)),
               cap_row.key: (capped, CAP_NOTE), size_row.key: (capped, CAP_SIZE_NOTE),
               _PICKED_ROW.key: (picked, _picked_note(results))}

    def block(row: _Row) -> str:
        """
        Draw one figure's table and the note under it.

        Args:
            row (_Row): The figure.

        Returns:
            str: HTML.
        """
        draw, note = writers.get(row.key, (amount, money_note))
        return (_months_table(ctx, columns, partial(draw, row), counts=draw in (forecast, capped))
                + _note(note))

    # Which months' models calibration turned around, kept with each model's checks
    reversed_in = [f"{_month_text(entry[0])} ({config.MODEL_NAMES[kind]})"
                   for kind in _kinds_with(results, results.month_checks)
                   for entry in results.month_checks[kind] if entry[-1] == "reversed"]
    return (_figure_menu(reg, "months", MONTHS_LABEL, groups, block)
            + ("" if money else _note(MONTHS_NO_RULES))
            + (_note(MONTHS_REVERSED_NOTE.format(months=", ".join(reversed_in)))
               if reversed_in else ""))


# ── By mid spread ──

def _band_money(point: Any) -> list[dict]:
    """
    Add up one replay's trades in each band of mid spread.

    Args:
        point (Any): The backtester.SweepPoint.

    Returns:
        list[dict]: For each band, lowest first, each of _BAND_MONEY_ROWS'
            keys -> its figure. The return and win rate are None in a band
            with no trade.
    """
    bought: list[list] = [[] for _ in range(config.MODEL_SPREAD_BAND_COUNT)]
    for trade in point.trades:
        # The mid spread the trade was sized at, by the backtest page's own rule
        bought[config.model_spread_band(dashboard._entry_mid_spread(trade))].append(trade)
    found = []
    for trades in bought:
        profit = sum(trade.profit for trade in trades)
        spent = sum(trade.total_cost + trade.fees for trade in trades)
        found.append({"trades": len(trades), "profit": profit,
                      "return_on_cost": profit / spent if spent else None,
                      "win_rate": (sum(trade.profit > 0 for trade in trades) / len(trades)
                                   if trades else None)})
    return found


def _bands_section(ctx: _Build, reg: _Reg) -> str:
    """
    The "By mid spread" section.

    Args:
        ctx (_Build): What the build gives every section.
        reg (_Reg): Where the section registers its menu and views.

    Returns:
        str: HTML for the body: a menu of figures and one table that shows
            the figure chosen, a row for each band of mid spread and a column
            for Kalshi's price, the saved settings and every model, over all
            the tested months; or one line saying there is none.
    """
    results = ctx.results
    if not results.band_scores:
        return _note(BANDS_EMPTY)
    # The view that starts at the first month: the same hours and replays, not split
    view = _view_at(ctx, ctx.starts[0], config.MODEL_ROW_SETS[0])
    columns = _months_columns(results, view)
    price, forecast_rows = columns[0], {row.key: row for row in _FORECAST_ROWS}
    money = {column: _band_money(view.replays[column]) for column in columns[1:]
             if column not in view.not_measured}
    # A forecast at Kalshi's price never beats a pair's cost plus fee, so it buys nothing
    money[price] = [{"trades": 0, "profit": 0.0}] * config.MODEL_SPREAD_BAND_COUNT
    marked = _marked_column(results, view)
    names = "".join(_header_cell(ctx, column, marked) for column in columns)
    cap_row, size_row, _stake_row = _cap_rows()
    cap_notes = {cap_row.key: CAP_NOTE, size_row.key: CAP_SIZE_NOTE}

    def block(row: _Row) -> str:
        """
        Draw one figure's table and the note under it.

        Args:
            row (_Row): The figure.

        Returns:
            str: HTML. Only the table of a forecast score, or of a figure on
                pairs at the cap, says how many events and hours a band has,
                since a money figure counts trades instead.
        """
        capped = row.key in cap_notes
        # The cap figures are of the scored hours, so their table keeps Events and Share paid
        scores = capped or row.key in forecast_rows
        head = "".join(
            f'<th scope="col"{_num_class(at, (1, 2))}{_tip(BANDS_TIPS[at])}>{_esc(header)}</th>'
            for at, header in enumerate(BANDS_HEADERS if scores else BANDS_HEADERS[:1]))
        lines = []
        for band, scored in results.band_scores.items():
            low, high = (f"{100 * edge / config.MODEL_SPREAD_BAND_COUNT:g}"
                         for edge in (band, band + 1))
            hours = _tip(_noun(scored.rows, "hour") if scores else None)
            cells = f'<th scope="row"{hours}>{_esc(BANDS_BAND.format(low=low, high=high))}</th>'
            if scores:
                paid = scored.metrics["share_paid"][columns[1]][0]
                cells += (f'<td class="num">{_count_text(scored.events)}</td>'
                          f'<td class="num">{_figure_text(paid, _share)}</td>')
            for column in columns:
                if capped:
                    # A column with no such figure reads "–", measured or not
                    cells += _cap_cell(row, scored, column)
                elif column in view.not_measured:
                    cells += _not_measured_cell(BANDS_NOT_MEASURED)
                elif scores:
                    cells += _forecast_cell(row, scored.metrics[row.key][column], scored.rows)
                else:
                    cells += _money_cell(row, money[column][band])
            lines.append(f"<tr>{cells}</tr>")
        saved = ("" if results.saved_name is None
                 else BANDS_MONEY_SAVED.format(name=results.saved_name))
        return (f'<div class="scroll"><table><tr>{head}{names}</tr>{"".join(lines)}</table></div>'
                + _note(cap_notes[row.key] if capped else BANDS_FORECAST_NOTE if scores
                        else BANDS_MONEY_NOTE.format(saved=saved, price=price)))

    groups = [(label, [forecast_rows[key] for key in keys])
              for label, keys in (MONTHS_ACCURACY, MONTHS_LOSS)]
    checks = [(CHECKS_GROUP, [cap_row, size_row])] if _holds_singles(results) else []
    return _note(BANDS_LEAD) + _figure_menu(
        reg, "bands", BANDS_LABEL,
        [*groups, (BANDS_RETURN, list(_BAND_MONEY_ROWS)), *checks], block)


# ── How to read this page ──

def _latest_training_events(results: Any) -> int | None:
    """
    How many events the newest tested month's model learned from.

    Args:
        results (Any): The backtester.ModelResults.

    Returns:
        int | None: The training events of the latest month in the history of
            the first trained kind that has one, or None when no kind has a
            history.
    """
    for kind in _kinds_with(results, results.history):
        newest = results.history[kind][-1]
        # An entry of the wrong shape gives no count, never a failed section
        events = _real(newest[5]) if isinstance(newest, tuple) and len(newest) == 8 else None
        if events is not None:
            return round(events)
    return None


def _final_files_table(results: Any) -> str:
    """
    The final model files, one row for each trained kind.

    Args:
        results (Any): The backtester.ModelResults.

    Returns:
        str: HTML for the table: model, file name, when it was trained (UTC)
            and the last day of data it learned from.
    """
    rows = []
    for kind, file, _digest, trained_at, data_through in results.final_models:
        rows.append([config.MODEL_NAMES.get(kind, str(kind)), file,
                     _moment_text(trained_at) if isinstance(trained_at, datetime)
                     else NOT_AVAILABLE,
                     _full_day_text(data_through) if _is_day(data_through)
                     else NOT_AVAILABLE])
    return _table(FINAL_HEADERS, rows)


def _notes_section(ctx: _Build, reg: _Reg) -> str:
    """
    The "How to read this page" section.

    Args:
        ctx (_Build): What the build gives every section.
        reg (_Reg): Unused: the section has no menu.

    Returns:
        str: HTML for the body: with a tested month, three plain notes (how
            walk-forward testing works, the Monday checkpoint and pairs that
            resolve together) and one for each change to training that was
            switched on; always the final model files and, when any kind
            of model has no results, those kinds with their reasons.
    """
    results = ctx.results
    parts = []
    if ctx.starts:
        events = _latest_training_events(results)
        about = "" if events is None else NOTES_EVENTS_ABOUT.format(events=events)
        walk_single = events_single = ""
        if _holds_singles(results):
            walk_single = NOTES_WALK_SINGLE.format(days=config.MODEL_LABEL_SETTLE_DAYS)
            events_single = NOTES_EVENTS_SINGLE
        notes = (NOTES_WALK.format(
                     days=config.MODEL_LABEL_SETTLE_DAYS,
                     calibrated_on=NOTES_EVERY if "all_events" in results.changes
                     else NOTES_NEWEST,
                     counted=config.MODEL_ROW_WEIGHT_NOTES[_rows_choice(results.changes)],
                     single=walk_single),
                 *(NOTES_CHANGE.format(what=config.MODEL_TRAINING_CHANGES[name])
                   for name in results.changes),
                 NOTES_MONDAY, NOTES_EVENTS.format(about=about, single=events_single))
        parts.append('<ul class="how">' + "".join(f"<li>{_esc(text)}</li>" for text in notes)
                     + "</ul>")
    parts.append(f"<h3>{_esc(FINAL_HEADING)}</h3>")
    if results.final_models:
        parts.append(_note(FINAL_LEAD) + _final_files_table(results))
    else:
        parts.append(_note(FINAL_NONE))
    # Shown on every page that has such a kind, even one with no tested month
    reasons = _not_trained_table(results)
    if reasons:
        parts.append(f"<h3>{_esc(NOT_TRAINED_HEADING)}</h3>" + _note(NOT_TRAINED_LEAD) + reasons)
    return "".join(parts)


# ─── The page ─────────────────────────────────────────────────────────────────

# The sections the page builds, in page order. A page with no tested month
# builds only the sections marked without_views: the first, which says no
# month was tested, the accuracy tests, which have months of their own, and the last, which still lists the final model files and
# the kinds of model with no results. Only the calibration section draws
# nothing but charts, so it needs the chart library
_SECTIONS: tuple[_Section, ...] = (
    _Section(SEC_COMPARE, HEADING_COMPARE, _compare_section, False, True),
    _Section(SEC_CHOICES, HEADING_CHOICES, _choices_section, False, False),
    _Section(SEC_PRICE, HEADING_PRICE, _price_section, False, False),
    _Section(SEC_TESTS, HEADING_TESTS, _tests_section, False, True),
    _Section(SEC_LEARNED, HEADING_LEARNED, _learned_section, False, False),
    _Section(SEC_ENTRY, HEADING_ENTRY, _entry_section, False, False),
    _Section(SEC_CALIBRATION, HEADING_CALIBRATION, _calibration_section, True, False),
    _Section(SEC_INPUTS, HEADING_INPUTS, _inputs_section, False, False),
    _Section(SEC_MONTHS, HEADING_MONTHS, _months_section, False, False),
    _Section(SEC_BANDS, HEADING_BANDS, _bands_section, False, False),
    _Section(SEC_NOTES, HEADING_NOTES, _notes_section, False, True),
)


def _section_html(section: _Section, ctx: _Build, reg: _Reg) -> str:
    """
    One section of the page; a section that cannot be built says so and the rest go on.

    Args:
        section (_Section): The section.
        ctx (_Build): What the build gives every section.
        reg (_Reg): The page's registry; the section's panels are added only
            when it builds.

    Returns:
        str: HTML for the section: its heading and either its body or one
            warning that names it and says why it could not be built.
    """
    sub = _Reg()
    try:
        if section.needs_charts and ctx.go is None:
            raise RuntimeError(CHARTS_UNAVAILABLE)
        body = section.build(ctx, sub)
        reg.absorb(sub)
    except Exception as exc:
        logging.warning("Models page: the %s section could not be built", section.heading,
                        exc_info=True)
        body = _note(SECTION_FAILED.format(section=section.heading, reason=_one_line(exc)),
                     "warn")
    return (f'<section id="sec-{_esc(section.sec_id)}"><h2>{_esc(section.heading)}</h2>'
            f"{body}</section>")


def _facts_line(results: Any) -> str:
    """
    The line under the title: when the data ends, when the models were trained, the first month.

    Args:
        results (Any): The backtester.ModelResults.

    Returns:
        str: For example "Data through Dec 17, 2026 · trained Dec 17, 2026 15:20 UTC · first
            tested month Sep 2026", with only the parts that exist; "" when none does.
    """
    parts = []
    if _is_day(results.data_through):
        parts.append(FACTS_DATA.format(day=_full_day_text(results.data_through)))
    moment = results.trained_at
    if isinstance(moment, datetime):
        parts.append(FACTS_TRAINED.format(moment=_moment_text(moment)))
    if _is_day(results.first_month):
        parts.append(FACTS_FIRST.format(month=_month_text(results.first_month)))
    return FACTS_SEPARATOR.join(parts)


def _settings_tag(record: dict | None) -> str:
    """
    The hidden tag that says which saved settings the page was built with.

    A reader never sees it. The live dashboard (live_dashboard._page_settings)
    reads it back each time the Models tab is chosen and warns when the
    settings saved by then are different.

    Args:
        record (dict | None): {"read_on": the day the backtest read the saved
            settings, in words, or ""; "settings": each setting's field name
            and its value in words, or None when none were saved}. None for a
            page that shows no results, which has nothing to compare.

    Returns:
        str: The <meta> tag, its record as escaped JSON (null for None).
    """
    return (f'<meta name="{_esc(config.MODEL_PAGE_SETTINGS_META)}" '
            f'content="{_esc(json.dumps(record))}">')


def what_failed(page: str) -> str | None:
    """
    Find what a page this module built says it could not show, if anything.

    build_model_page never raises: it writes the reason on the page instead.
    A caller that must not replace a good page with such a one asks here.

    Args:
        page (str): The page's HTML.

    Returns:
        str | None: The first such sentence, or that the page shows no results;
            None when everything is there.
    """
    for sentence in (PAGE_FAILED, BAD_SHAPE, SECTION_FAILED, CHARTS_FAILED):
        # As the page holds it: escaped, with its blanks filled. A "<" opens a tag there
        pattern = re.sub(r"\\\{\w+\\\}", "[^<]*", re.escape(_esc(sentence)))
        found = re.search(pattern, page)
        if found:
            return html.unescape(found.group(0))
    # The hidden tag holds null only on a page without results
    return NO_RESULTS if _settings_tag(None) in page else None


def _page_html(body: str, *, facts: str = "", script: str = "", plotly: bool = False,
               record: dict | None = None) -> str:
    """
    Wrap a page's body in the page chrome.

    Args:
        body (str): The sections (or the one message).
        facts (str): The line under the title, or "" for none.
        script (str): The page's script element, or "".
        plotly (bool): Whether the page draws charts, so it loads Plotly.
        record (dict | None): The saved settings the page was built with
            (_settings_tag's record), or None when it shows no results.

    Returns:
        str: The whole page: the head (the settings' tag; Plotly from the CDN, pinned, when
            asked), the title, the facts line and the Terms link, then the
            body, the Terms section and the script.
    """
    chart_library = (
        # The same pinned Plotly the other pages load, so the browser fetches it once
        f'<script src="{_esc(config.LIVE_DASHBOARD_PLOTLY_URL)}" '
        f'integrity="{_esc(config.LIVE_DASHBOARD_PLOTLY_SRI)}" crossorigin="anonymous">'
        "</script>" if plotly else "")
    facts_html = f'<p class="note" id="facts">{_esc(facts)}</p>' if facts else ""
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        # Before everything long, so the live dashboard finds it in the first bytes
        f"{_settings_tag(record)}"
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{_esc(PAGE_TITLE)}</title>{chart_library}<style>{_CSS}</style></head>"
        f"<body><main><h1>{_esc(PAGE_TITLE)}</h1>{facts_html}"
        # The link to the Terms section the page ends with
        f"<p>{glossary.terms_link_html(glossary.PAGE_MODELS)}</p>"
        f"{body}"
        # The dictionary's own terms for this page
        f"{glossary.terms_section_html(glossary.PAGE_MODELS)}"
        f"</main>{script}</body></html>\n")


def _message_page(message: str, *, items: list[str] | None = None, css: str = "warn") -> str:
    """
    A page that only says why it shows nothing.

    It still ends with the Terms, so the Terms link works.

    Args:
        message (str): The sentence.
        items (list[str] | None): Lines to list under it, or None.
        css (str): The sentence's class: "note" (grey) or "warn" (amber box).

    Returns:
        str: The page's HTML.
    """
    listing = ("<ul>" + "".join(f"<li>{_esc(item)}</li>" for item in items) + "</ul>"
               if items else "")
    return _page_html(_note(message, css) + listing)


def _unreadable_page(problems: list[str]) -> str:
    """
    A page that says the results do not have the shape it expects, and lists the first problems.

    Args:
        problems (list[str]): Every problem model_results_problems found.

    Returns:
        str: The page's HTML.
    """
    listed = problems[:BAD_SHAPE_LISTED]
    if len(problems) > len(listed):
        listed = listed + [BAD_SHAPE_MORE.format(more=len(problems) - len(listed))]
    return _message_page(BAD_SHAPE.format(total=len(problems)), items=listed)


def _fallback_page(reason: str) -> str:
    """
    A page that only says the build failed.

    Args:
        reason (str): One line saying why.

    Returns:
        str: HTML.
    """
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            f"{_settings_tag(None)}"
            f"<title>{_esc(PAGE_TITLE)}</title><style>{_CSS}</style></head><body><main>"
            f"<h1>{_esc(PAGE_TITLE)}</h1>{_note(PAGE_FAILED.format(reason=reason), 'warn')}"
            "</main></body></html>\n")


def _tested_months(results: Any) -> list[date]:
    """
    The From months of the results: each tested month that has a view for every row set.

    Args:
        results (Any): The backtester.ModelResults, already checked.

    Returns:
        list[date]: The months' first days, oldest first.
    """
    months = {key[0] for key in results.views}
    return sorted(month for month in months
                  if all((month, row_set) in results.views for row_set in _row_sets(results)))


def _render(results: Any, risk_free: Any, reports: Path | None,
            settings_used: Mapping[str, str] | None = None, note: str = "",
            live_model_older: bool = False) -> str:
    """
    Draw the whole page from results.

    Args:
        results (Any): The backtester.ModelResults, or None.
        risk_free (Any): The treasury.RiskFreeRates, or None.
        reports (Path | None): The accuracy test's folder, or None.
        settings_used (Mapping[str, str] | None): As for build_model_page.
        note (str): As for build_model_page.
        live_model_older (bool): As for build_model_page.

    Returns:
        str: The page's HTML: a message for no results, or for results whose
            shape is wrong, else every section.
    """
    if results is None:
        return _message_page(NO_RESULTS, css="note")
    # The layout's one shape check: it never raises, and a problem here means
    # the page cannot rely on the fields it reads below
    problems = backtester.model_results_problems(results)
    if problems:
        logging.warning("Models page: the results do not have the expected shape (%d problems)",
                        len(problems))
        return _unreadable_page(problems)
    go = None
    try:
        go = _plotly()
    except Exception:
        logging.warning("Models page: plotly could not be imported", exc_info=True)
    ctx = _Build(results=results, risk_free=risk_free, go=go, starts=_tested_months(results),
                 reports=reports, older=live_model_older)
    reg = _Reg()
    body = "".join(_section_html(section, ctx, reg) for section in _SECTIONS
                   if ctx.starts or section.without_views)
    if ctx.starts:
        # Above every figure, since it says they are not about today's settings
        body = (_note(note) if note else "") + _stale_note(results) + body
    read_on = results.saved_read_on
    # What the live dashboard compares with the settings saved when it is looked at
    record = {"read_on": _full_day_text(read_on) if _is_day(read_on) else "",
              "settings": None if settings_used is None else dict(settings_used)}
    return _page_html(body, facts=_facts_line(results), script=reg.script_html(), record=record,
                      plotly=go is not None and (bool(reg.panels) or ctx.drew))


def _write_page(out: Path, text: str) -> Path:
    """
    Write the page beside its final name and rename it into place.

    The temporary file is ".<page name>.<process id>.tmp" in the page's own
    folder, which .gitignore lists, so a write stopped part way leaves nothing
    git would add. The folder must already exist.

    Args:
        out (Path): The page's path.
        text (str): Its HTML.

    Returns:
        Path: `out`.

    Raises:
        OSError: When the folder or file cannot be written; any earlier page
            is left as it was. Whatever is raised, the temporary file is removed.
    """
    tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, out)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return out


def build_model_page(results: "backtester.ModelResults | None", *,
                     risk_free_rates: "treasury.RiskFreeRates | None",
                     out_path: Path | str, reports_dir: Path | None = None,
                     settings_used: Mapping[str, str] | None = None, note: str = "",
                     live_model_older: bool = False) -> Path | None:
    """
    Build the Models page from the models' results and write it.

    Reporting only, and it never raises: it reads the results and never
    changes them, and it writes one file, `out_path`, through a temporary file
    beside it. It writes a page in every case but one: no results gives a page
    that says so, results that fail backtester.model_results_problems give a
    page that lists the first problems, and results with no tested month give
    a page that says so and lists the kinds of model with no results. A section
    that fails is logged as one WARNING with its traceback and named on the
    page, and the other sections still draw. A page that cannot be written is
    logged and gives None, and any earlier page is left as it was.

    Args:
        results (backtester.ModelResults | None): The results, or None when
            there are none yet.
        risk_free_rates (treasury.RiskFreeRates | None): The Treasury bill
            yields the Sharpe and Sortino ratios subtract on the money in
            open trades; None subtracts nothing, and the page says so.
        out_path (Path | str): Where to write the page; its folder must exist.
        reports_dir (Path | None): The folder scripts/model_accuracy_test.py
            writes its reports to, whose .md files "Accuracy tests" shows. It
            need not exist; None, or a folder with none, and the section says
            that no test has been run. With no results the page is only a
            message, and shows no reports.
        settings_used (Mapping[str, str] | None): Every saved live setting the
            backtest read, by field name, in config.live_setting_text's words;
            None (default) when none were saved. The page keeps them in a
            hidden tag, so the live dashboard can say when the settings saved
            later are different.
        note (str): A line at the top of the page, for results some of whose
            models are newer than the rest; "" (default) shows none.
        live_model_older (bool): Whether the saved settings trade an older
            version of their model than the one these results hold; the page
            then says so, with the day the settings were read, in place of
            its "(saved)" marks.

    Returns:
        Path | None: The page's path, or None when it could not be written.
    """
    out: Path | None = None
    try:
        out = Path(out_path)
        text = _render(results, risk_free_rates, reports_dir, settings_used, note,
                       live_model_older)
    except Exception as exc:
        logging.warning("Models page: the page could not be put together", exc_info=True)
        if out is None:
            return None
        text = _fallback_page(_one_line(exc))
    try:
        return _write_page(out, text)
    except Exception:
        logging.warning("Models page: the page could not be written to %s", out, exc_info=True)
        return None
