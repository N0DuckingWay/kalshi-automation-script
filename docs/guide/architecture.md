# Architecture

How the bot is put together: which file does what, which files use which, and the steps of a live run and of a backtest, in order. Read it before you open the code. [README.md](../../README.md) is the overview of the project, and the notes for whoever changes the code are in [docs/claude/](../claude/overview.md).

## In this file

- [The parts](#the-parts)
- [Words this page uses](#words-this-page-uses)
- [Module Dependency Graph](#module-dependency-graph)
- [Live Trading Data Flow](#live-trading-data-flow)
- [Backtest Data Flow](#backtest-data-flow)
- [Module Descriptions](#module-descriptions)
- [Order API version](#order-api-version)

## The parts

The code is one Python package, `kalshi_betting/`. It has four parts that run as separate programs and share the files below them:

- **Live trading:** `main.py` runs once, trades and ends. `scheduler.py` starts it every hour from 01:00 to 23:00 Pacific. This is the only part that trades with real money, apart from one small check a person runs by hand (`v2_probe.py`).
- **Backtest:** `backtest.py` replays the same strategy on markets that have already settled, trains the forecasting models and writes four report pages. It never sends an order.
- **Dashboard:** `live_dashboard.py` shows the account and the report pages in a browser and only reads. `defaults_server.py` serves the pages that save the live settings and start `main.py`. `./start_dashboard.sh` starts both.
- **Hourly data pull:** `data_pull.py` saves newly settled markets for the next backtest. It only reads from Kalshi. The scheduler starts it when `HOURLY_DATA_PULL_ENABLED` is on; it is off by default.

The live bot and the backtest share one definition of each trading rule: how two markets pair, how a trade is sized, when a position is sold, what a fee costs. A change to a shared rule therefore changes both. The one exception is the rule for how far apart two prices must be: each side has its own copy, and a test holds the two to the same answer.

## Words this page uses

- **Pair, leg:** two contracts bought together as one bet, and one of the two. The bot trades one kind, the time-series pair: one question at two deadlines, buying Yes on the earlier contract (market A) and No on the later (market B).
- **Ladder:** one question listed at several deadlines. The bot holds at most one open trade per ladder.
- **Shard:** one of the separate parts of Kalshi's exchange. Each holds its own cash, so a run may have to move cash between them.
- **Kelly size, k:** how much the sizing rule says to put on a trade, and the number that turns a pair's price gap into its chance of paying.
- **Mid spread:** the gap between the two contracts' prices, each taken halfway between its best buying and selling price.
- **Trim, add-on:** selling part of a held pair that has grown past its Kelly size, and buying more of one that has room below it. Together they are called rebalancing.
- **Model mode:** a live setting that prices each pair at a trained model's forecast in place of k.
- **Unwind:** selling back a pair's first leg when the second could not be bought.

## Module Dependency Graph

Each line shows a file and the project files it imports. A file imports only from lines above it, so there are no import cycles. The one exception is marked. `*` means the import happens inside a function, only when it is needed.

Every file but `config.py`, `memory_use.py`, `event_types.py`, `glossary.py`, `input_effects.py` and `__init__.py` also imports `config.py`, so it is not repeated. Those six import nothing from the project.

### The live side

```text
config.py            every setting and constant, and the fee and sizing formulas
memory_use.py        (nothing)
event_types.py       (nothing)

_http.py             (config only)
run_lock.py          (config only)
keep_awake.py        (config only)
auth.py              ← _http
scanner.py           ← _http
strategy.py          ← scanner
reporter.py          ← scanner, strategy
trader.py            ← _http, auth, scanner, strategy, reporter            ** sends orders **
historical.py        ← _http, auth, scanner
seller.py            ← scanner, historical
pair_features.py     ← event_types, historical, scanner
model_live.py        ← historical, pair_features, scanner

main.py              ← _http, auth, historical, memory_use, model_live, reporter,
                       run_lock, scanner, seller, strategy, trader         one live run
scheduler.py         ← run_lock            starts main.py and data_pull.py as programs
data_pull.py         ← historical, keep_awake, memory_use, run_lock
v2_probe.py          ← _http, auth, run_lock, scanner, trader              ** sends orders **
defaults_server.py   ← run_lock            starts main.py and scheduler.py as programs
```

### The backtest and the pages

```text
glossary.py          (nothing)
input_effects.py     (nothing)
input_definitions.py ← event_types
step_log.py          ← memory_use
parallel.py          ← memory_use
resume.py            ← parallel
treasury.py          ← _http, historical
depth_model.py       ← _http, historical, scanner
market_details.py    ← _http, historical
pair_db.py           ← memory_use, pair_features
model_wrappers.py    (config only)
model_lab.py         ← input_effects, memory_use, model_live, pair_db, pair_features,
                       model_wrappers*

backtester.py        ← depth_model, historical, market_details, memory_use, pair_db,
                       scanner, strategy, model_lab*, pair_features*
dashboard.py         ← backtester, glossary, historical, parallel, resume, scanner,
                       step_log, treasury                                  Backtest page
eda.py               ← glossary, historical, scanner, backtester*, dashboard*    Data page
pair_page.py         ← glossary, pair_db, pair_features                    Pairs page
model_page.py        ← backtester, dashboard, event_types, glossary, input_definitions,
                       pair_features, treasury                             Models page

backtest.py          ← _http, auth, backtester, dashboard, depth_model, eda, historical,
                       keep_awake, model_lab, model_page, pair_db, pair_page, parallel,
                       resume, run_lock, step_log, treasury, new_models*
new_models.py        ← backtest, backtester, dashboard, model_lab, model_page, pair_db,
                       resume, step_log, treasury       (the exception: backtest.py loads
                       it back, inside a function, only for --new-models-only)

live_portfolio.py    ← _http, auth, dashboard, historical, reporter, treasury
live_dashboard.py    ← _http, historical, live_portfolio, treasury         the tab page
```

The backtest's worker processes (`parallel.py`) each start a fresh copy of Python that loads `backtest.py` again, so its work must start only under the `if __name__ == "__main__"` guard at the end of that file.

Two scripts outside the package, `scripts/model_weight_test.py` and `scripts/model_accuracy_test.py`, are run by hand to test changes to the models. They import from the package, nothing imports them, and they save no model.

### Import rules that must hold

Tests check most of these rules. The full list, with the reason for each rule, is in [the dependency notes](../claude/module-map/dependencies.md).

- **`config.py` imports no other project file.** Everything else reads it.
- **`scanner.py` and `strategy.py` never import `trader.py`.** `trader.py` imports both, so that would be a cycle. This is why the arithmetic of an order's limit price lives in `scanner.py`: the sizer can then test a trade against the very limit the trader will send.
- **Nothing that trades imports backtest or reporting code:** never `backtester.py`, `depth_model.py`, `market_details.py`, `model_lab.py`, `treasury.py`, `glossary.py` or a page builder. A modeled order book or a report can then never reach a real order.
- **Nothing imports `v2_probe.py`, `defaults_server.py`, `live_dashboard.py` or `data_pull.py`.** Each is a program of its own.
- **`defaults_server.py` imports only `config.py` and `run_lock.py`.** It never places an order itself; it starts `main.py`.
- **`live_dashboard.py` and `live_portfolio.py` never load the code that sends orders,** and the Data, Pairs and Models pages are served from disk without loading the files that build them. `live_portfolio.py` does use `dashboard.py`, for its two risk-ratio formulas (Sharpe and Sortino).
- **`data_pull.py` loads no file that trades.**
- **`seller.py` imports only `config.py`, `scanner.py` and `historical.py`, and only `main.py` imports it.**
- **`pair_features.py` never imports the backtester, the depth model or a dashboard,** because live runs in model mode use it. `pair_db.py` never imports the backtester.
- **The model libraries (scikit-learn, XGBoost, joblib) load only inside the functions that use them,** so a run that uses no model never loads them. `model_wrappers.py` imports scikit-learn at its top, so it is itself loaded only when needed.

## Live Trading Data Flow

This is a production run (`main.py --mode prod`), in order. `[ORDER]` marks where an order is sent and `[CASH]` where cash moves between shards. Everything else only reads from Kalshi. With `--dry-run` no order is sent and no cash moves, and steps 4 and 5 are skipped. The rest runs, with the money the planned sales would bring in added as an estimate, and the simulated trades are still written to `trade_log.xlsx`.

```text
START UP (nothing is logged or requested until step 4)
  1  config.order_api_version_error      refuse any order system but "v2"               exit 2
  2  main._resolve_live_settings         read live_defaults.json once, lay the
                                         run's flags over it                            exit 2
  3  model_live.load_pinned_model        model mode: load and check the model file      exit 2
  4  run_lock.acquire                    real-money run: take the machine's one
                                         live-run lock, waiting up to 2 seconds         exit 50
  5  main._keep_mac_awake                real-money run: stop the Mac from idling to sleep
  6  auth.build_client                   sign in to Kalshi; the run's settings are logged

READ THE ACCOUNT
  7  auth.read_account_balance           cash on each shard, and Kalshi's value of the
                                         open positions; below $50 in total, stop       exit 10
  8  scanner.get_held_positions          every market held, with its side and cost
  9  main._checked_positions_value       keep Kalshi's value only if the contracts held
                                         could be worth it; else size on cash alone

READ THE MARKET
 10  scanner.fetch_shard_statuses        which shards are trading
 11  historical.load_series_categories   Kalshi's list of series: categories, tags, fees
 12  main._markets_always_kept           the markets to keep whatever their price:
                                         held ones, and traded ones when needed
 13  scanner.fetch_open_events_with_     every open market on every trading shard, less
       markets                           those the run could never buy
 14  main._log_shard_coverage            report any shard not read; nothing read, stop   exit 30
 15  main._attach_fee_multipliers        set each market's fee rate
 16  scanner.resolve_held_ladders        which ladders the account already has a trade on

SELL BEFORE BUYING (steps 17-22 only with a sell level saved, or rebalancing on and markets held)
 17  seller.plan_sales                   positions that have reached the sell level
 18  scanner.get_resting_orders          rebalancing: an order waiting on the account
                                         means no trims this run
 19  seller.plan_trims                   rebalancing: held pairs grown past their Kelly size
 20  trader.sell_positions               send the sales, then the trims                 [ORDER]
 21  main._positions_after_sales,        if anything sold: read positions, cash and value
       main._value_after_sales           again, so purchases are sized on what is left
 22  reporter.append_to_prod_log         write the sales to trade_log.xlsx

CHOOSE WHAT TO BUY
 23  scanner.held_pairs,                 rebalancing: the held pairs that may be added to
       seller.plan_add_ons
 24  main and scanner filters            drop every other held market and any market sold,
                                         excluded, past --max-horizon-days or closing too soon
 25  scanner.find_time_series_pairs      find pairs, at most one trade per ladder
 26  main._filter_by_category,           drop pairs in excluded categories and tags;
       main._with_categories             file each pair for per-category k when it is on
 27  scanner.enrich_with_orderbook_      price each pair from its real order books
       prices
 28  model_live.score_pairs              model mode: each pair's chance of paying
 29  strategy.compute_trade              size each pair with the Kelly rule
 30  strategy.select_portfolio           pick the best first until the cash runs out

BUY
 31  trader.pre_execution_check          read the books again, drop pairs that moved
 32  trader.ensure_shard_collateral      move cash to the shards the trades need        [CASH]
 33  trader.execute_trades               No leg first, then the Yes leg; if the Yes leg
                                         does not fill, unwind the No leg               [ORDER]
 34  auth.read_account_balance,          read the cash again and write the trades
       reporter.append_to_prod_log       to trade_log.xlsx

FINISH (however the run ends)
 35  reporter.write_run_report           with --result-file: what the run did, as JSON
 36  release the lock and exit           0, or 10, 20, 30, 40 or 50 for the scheduler
```

What decides whether each stage goes ahead:

- **Settings come only from the saved live defaults.** With no saved file, a refused one or a bad flag, the run stops at step 2. It never falls back to the values in `config.py`. See [Live trading](live-trading.md).
- **Size on the whole account, spend only cash.** Each trade is a share of the portfolio value (cash plus open positions) and never costs more than the cash left. If Kalshi's value of the positions cannot be read or is refused, the run sizes on cash alone, and the $50 minimum is checked again on that. Low cash alone is only a warning.
- **An unclear account means no purchases.** If a held market cannot be identified, the list of positions is cut short, or Kalshi's value is more than the listed contracts could be worth, the run buys no pair and ends with exit code 40, unless something else needs a person (exit code 20).
- **Sales have their own checks.** Nothing is sold or trimmed when a held market cannot be identified or the positions list was cut short at the start of the run. Trims also need every shard's cash, a positions value above $0 and no order waiting on the account, because a trim sized on too small a value would sell too much.
- **What is sold is not bought back.** A market sold in a run is not bought, and a pair picked for a sale or trim is not added to, in that run.
- **"Skip if closing within" holds back purchases only,** never a sale or a trim.
- **In model mode nothing falls back to k.** A pair the model cannot score is not bought, added to or trimmed.
- **Every order is sent once.** No order, sale or cash transfer is ever retried. See [Order API version](#order-api-version).
- **Exit code 20 means a person must look:** a trade or sale whose outcome is unclear, a leg left open, or a cash transfer that Kalshi accepted without an ID or that was not seen to arrive.
- **If `trade_log.xlsx` cannot be written,** for example because it is open in Excel, the run writes the trades or sales to its own log instead (lines containing `RESCUE`) and ends with an error. If that happens while recording sales (step 22), the run buys nothing.

A dev run (`--mode dev`) reads Kalshi's demo exchange and never sends an order. It has no account to read, so it skips steps 4, 5, 7 to 9, 12, 16 to 23, 31, 32 and 35, uses `--sandbox-balance` as both cash and portfolio value, reads no cash at step 34, and writes its simulated trades to a new Excel file.

## Backtest Data Flow

This is a full run (`python3 -m kalshi_betting.backtest`), in order. Nothing here sends an order. One backtest command runs at a time in a folder; a second one exits 2.

```text
SET UP
  1  historical.build_historical_client,  two clients, always the real exchange: settled
       build_prod_live_client             markets exist only there
  2  auth.read_account_balance            the starting balance, unless --balance is given;
                                          if it cannot be read, stop (exit 1)
  3  depth_model.load_depth_model         a table of how many contracts usually wait near
                                          the best price, from saved order-book snapshots
  4  historical.load_series_categories,   Kalshi's list of series: categories, tags, fees
       load_series_fee_multipliers

PAIR DATABASE AND MODELS
  5  backtest._refresh_pair_data          rebuild pair_data.sqlite: every possible pair and
       backtester.potential_pairs           every deadline contract settled since 2024-01-01,
                                            hour by hour, with hourly and one-minute prices
       pair_db.write_pair_data              and trades (--no-pair-data skips it)
  6  backtest._train_models               train the forecasting models in a process of their
       model_lab.train_in_process           own (--no-models skips it)

SIMULATE: backtester.run_backtest_sweep
  7  historical.fetch_all_settled_markets the settled markets, from saved files where possible
  8  group and pair them                  by the live bot's own pairing rules
  9  historical.fetch_candlesticks        hourly prices for each market in a pair
 10  market_details                       each market's full record and trades, with checks
                                          that they agree
 11  _entries_for_band                    for each price-gap range: every Monday, 09:00
                                          Pacific, on which each pair could be bought
 12  _simulate_at_discount                once per range and k: walk the days in order, size
                                          each trade with the live code, sell what is due,
                                          pay out what has settled
 13  prepare the menus' other settings    size caps, rebalancing, selling, closing-soon
                                          choices; most are simulated later, at step 17
 14  four comparisons                     per-category k, the models and the saved live
                                          settings, the two ways to rank pairs, K by days

SAVE AND REPORT
 15  backtest._save_dashboard_inputs      save the run to backtest_sweep.pkl.gz
 16  treasury.load_risk_free_rates        Treasury bill yields, for the risk ratios
 17  dashboard.generate_dashboard         the Backtest page and its folder of files
 18  eda.build_eda_page                   the Data page           (--no-eda skips it)
 19  pair_page.build_pair_page            the Pairs page          (--no-pair-page skips it)
 20  model_page.build_model_page          the Models page         (--no-model-page skips it)
```

What to know about these steps:

- **A failure in a side step does not stop the run.** A pair database that cannot be rebuilt, a training that fails, or a Data, Pairs or Models page that cannot be built is one warning in the log, and the exit code does not change. The old pair database stays in place.
- **A bad pair database is refused.** A rebuild is thrown away if it found no pair, missed the prices of more than 5% of the pairs' markets (or one-minute prices for more than 5% of the time those were open), or would keep fewer than 90% of the pairs in the old file. What is missing for a contract in no pair never counts.
- **Trades are sized over a modeled order book,** because Kalshi keeps no history of real ones. With no saved snapshot, every trade fills at the best price in any size, and the log and page say so.
- **Step 17 can take many hours.** It simulates most menu settings in several worker processes. Finished work is kept until the page is written, so a build that stops can go on with `--dashboard-only`.
- **Keep `backtest_dashboard_files/` with `backtest_dashboard.html`.** The page loads its other scenarios from that folder.
- **The backtest changes no live setting.** It reads the saved live settings to compare against, and what it measures reaches a live run only when a person saves it on the dashboard's Trading tab or passes it to `main.py`.

Three commands run part of this. [Backtest and its pages](backtest.md) has every flag.

- **`--pair-data-only`** runs steps 1, 4 and 5, builds the Pairs page and stops. It exits 1 if the database was not written.
- **`--dashboard-only`** loads the file saved at step 15 and runs steps 16 to 20. It asks Kalshi for nothing and trains nothing. It refuses a run saved by different simulator code (exit 2) unless `--accept-changed-simulator` is given.
- **`--new-models-only`** is for when only the models changed (`new_models.py`). It checks that the saved run, its page, the pair database and the forecasts belong together and still give the same results, trains the models that changed, replays them, and puts the new results on the Backtest and Models pages. If anything is in doubt it stops with exit code 2 and says what to run instead.

## Module Descriptions

One row per file in `kalshi_betting/`. The detail of each is in the comment at its top and in the module notes: [live modules](../claude/module-map/live-modules.md), [backtest modules](../claude/module-map/backtest-modules.md) and [tools](../claude/module-map/tools-modules.md).

### Shared base

| File | What it does |
|---|---|
| `__init__.py` | Marks the folder as a Python package. It holds no code. |
| `config.py` | Every setting, limit, file name and exit code, the fee and sizing formulas, and the reading, checking and saving of the live settings. |
| `_http.py` | Sends requests to Kalshi. Reads are retried when Kalshi is busy; an order or transfer is sent once. |
| `auth.py` | Signs in with the API key and private key, and reads the account's balance. |
| `run_lock.py` | The machine-wide live-run lock, and the locks that keep one scheduler, one data pull and one backtest command running at a time. |
| `memory_use.py` | Measures how much memory a run used, for the log. |
| `keep_awake.py` | Stops the Mac from sleeping during a backtest command or a data pull. |

### Live trading

| File | What it does |
|---|---|
| `main.py` | One live run from start to end: the steps in [Live Trading Data Flow](#live-trading-data-flow). |
| `scanner.py` | Reads markets, held positions and order books, finds pairs, and says which contract each leg buys and at what price. |
| `strategy.py` | Sizes each pair with the Kelly rule and picks which to buy with the cash there is. |
| `seller.py` | Plans which held positions to sell, trim or add to. It sends nothing. |
| `trader.py` | Checks prices one last time, moves cash between shards, and sends every order: buys, sales, trims and unwinds. |
| `reporter.py` | Writes `trade_log.xlsx`, the dev run's Excel file and the run result file. |
| `model_live.py` | For model mode: checks and loads the one saved model file, and scores live pairs with it. |
| `scheduler.py` | Starts a production run every hour, records each one, and reports its exit code in the log. |
| `v2_probe.py` | A check a person runs by hand with about 1¢ of real money, to prove that orders and cash transfers do what the bot expects. |

### Market history and models

| File | What it does |
|---|---|
| `historical.py` | Reads settled markets, hourly and one-minute prices and Kalshi's list of series, and keeps them on disk. Live runs use it for categories and fees. |
| `data_pull.py` | Saves newly settled markets each hour, for the next backtest. Off by default. |
| `market_details.py` | Reads each settled market's full record and trades, and checks that they agree. |
| `treasury.py` | Reads Treasury bill yields from the US Treasury, for the risk ratios. |
| `depth_model.py` | Estimates how many contracts waited at each price, since Kalshi keeps no old order books. |
| `event_types.py` | The word lists that sort pairs and single contracts by the kind of event they are about, for the models. |
| `pair_features.py` | Works out every column a model may read, by the same rule for the backtest and for live runs. |
| `pair_db.py` | Writes and reads the pair database, `pair_data.sqlite`. |
| `model_wrappers.py` | The parts that change a model from its library's standard form, such as the price as a starting point. |
| `model_lab.py` | Trains the models (logistic regression, random forest, XGBoost, neural network, each once on pairs and once on single contracts) and tests them month by month. |
| `input_effects.py` | Works out what each input column does to a trained model's forecast, for the Models page. |

### Backtest and its pages

| File | What it does |
|---|---|
| `backtest.py` | The backtest command: the steps in [Backtest Data Flow](#backtest-data-flow). |
| `backtester.py` | The simulation: finds the pairs that could have been bought, then buys, sells and settles them day by day. |
| `new_models.py` | Updates only the changed models on the last backtest's pages (`--new-models-only`). |
| `dashboard.py` | Builds the Backtest page. The page's own script draws each scenario you choose, and counts the bars of the graph that compares the contract weightings. |
| `eda.py` | Builds the Data page, a look at the saved market history. `python3 -m kalshi_betting.eda` rebuilds it alone. |
| `pair_page.py` | Builds the Pairs page from the pair database. |
| `model_page.py` | Builds the Models page: the models against the saved live settings. |
| `input_definitions.py` | A short definition of every input column the models read, for the Models page. |
| `glossary.py` | The meanings of the scores and terms the pages show, so each reads the same everywhere. |
| `parallel.py` | Splits work across several processes and keeps the results in order. |
| `resume.py` | Keeps the finished work of a page build, so a stopped build can go on. |
| `step_log.py` | Logs when each long step starts and ends, with its time and memory. |

### Dashboard

| File | What it does |
|---|---|
| `live_dashboard.py` | Serves the dashboard's tabs at `http://127.0.0.1:8766`. It reads the account and never trades. |
| `live_portfolio.py` | Works out the Portfolio tab's figures from Kalshi's records and the trade log. |
| `defaults_server.py` | Serves the Trading, Scheduler and Run pages at `http://127.0.0.1:8765`: saves the live settings, and starts runs and the scheduler. |

## Order API version

Kalshi's current order system, called V2 (`POST /portfolio/events/orders`), is the only one the bot uses. Kalshi has retired the older one, so there is nothing to switch back to: `main.py` and `v2_probe.py` exit with code 2 if `ORDER_API_VERSION` in `config.py` is anything but `"v2"`. The full rules are in [the order notes](../claude/known-gotchas/orders-and-v2.md).

### How orders are sent

- **Buying:** each leg is a fill-or-kill order, which buys every contract at once or none. Its price limit is the scanned price rounded up to the market's price step, plus one step. Trades are sized against that same limit.
- **Order of the legs:** the No leg goes first. The Yes leg is sent only once the No leg has filled.
- **Unwinding:** if the Yes leg does not fill, the No leg is sold back at any price, for exactly the contracts this pair bought. If the reply says some are left, the bot waits 1 second and sends one more order for exactly the rest. It never sends a third, and never a second after a reply it cannot read. Anything still open is `rollback_failed`, which a person must close by hand.
- **What an unwind can cost:** a trade is only as big as could be sold back within 12¢ a contract at the prices seen just before buying. If the prices move in between, the worst case is the No price less one price step, plus fees.
- **Sent once:** a retried order could fill twice, so none is ever retried. When a reply is unclear, the bot compares the account's position before and after. If that does not settle it, the pair is `manual_review`, nothing more is sent for it and a person must look.
- **Selling:** sales and trims can only reduce a holding. Each fills what it can at once and cancels the rest.
- **Pace:** at most 8 orders and transfers back to back, then 8 a second. Kalshi's basic account level allows 10. Raise `ORDER_WRITES_PER_SECOND` or `ORDER_WRITE_BURST` only up to your own level's write allowance divided by 10, the cost of one order (`GET /account/limits` shows the allowance).

### The check on the first order

The first No leg that fills in each run is checked against the account, to prove that the order really bought No. Until that check gives an answer, pairs are bought one at a time, for at most 5 minutes; after that they run side by side.

If the check shows the order did something else, the bot sends nothing more for that pair and leaves it as `manual_review`, stops every pair that has not started yet, and exits with code 20. Pairs already running side by side (after the 5 minutes) can still send their No legs, so check every position the run opened. The stop lasts only for that run: the next one starts afresh, so stop trading yourself.

### If orders misbehave

1. Stop the scheduler, and do not start a production run.
2. Stop the defaults server (Ctrl-C in its terminal), and do not press "Confirm and trade".
3. On Kalshi's site, close by hand each position the run opened. In a market you already held before the run, go back to what you held; do not close it all.

After a failed `v2_probe.py` check, follow the warnings it printed: they say what, if anything, is left open.
