# Setup

This page covers installing the bot, giving it your Kalshi keys, what every file it writes is for, and running the tests. [README.md](../../README.md) is the overview of the whole guide.

## In this file

- [Dependencies](#dependencies)
- [Credentials](#credentials)
- [The Kalshi sandbox](#the-kalshi-sandbox)
- [Key files at a glance](#key-files-at-a-glance)
- [Testing](#testing)

## Dependencies

You need Python 3.11 or later. From the repository root:

```bash
pip install -e ".[dev]"          # the bot, the tests and the linter
pip install -e ".[dev,perf]"     # the same, plus a speed-up for backtests
```

`pyproject.toml` lists every package. Three are worth knowing about:

- **`kalshi-python-sync`** (Kalshi's own library) is pinned to `3.2.0`. Do not upgrade it: newer versions need Python 3.13.
- **`scikit-learn` and `xgboost`** train the forecasting models. A full backtest needs them unless you pass `--no-models`. On Linux the smaller `xgboost-cpu` is installed instead; it works the same way.
- **`orjson`** is the `perf` extra. It makes a backtest read Kalshi's market history faster. You can install or remove it at any time without losing the cache.

## Credentials

Create these files in the repository root. All of them are in `.gitignore`. **Never commit them, and never paste their contents into an issue, a pull request or a log.**

`secrets.json` holds the IDs of your API keys:

```json
{
  "Kalshi-api-key": "your-production-api-key-id",
  "dev_api_key": "your-sandbox-api-key-id"
}
```

- **`Kalshi-api-key`:** the ID of your production key, used for every production request.
- **`dev_api_key`** (optional): the ID of a sandbox key. Without it, dev mode uses `Kalshi-api-key`.

The private keys sign the requests:

- **`kalshi_private_key.pem`:** the RSA private key of your production key.
- **`kalshi_demo_private_key.pem`** (optional): the RSA private key of your sandbox key. Without it, dev mode signs with `kalshi_private_key.pem`.

## The Kalshi sandbox

The sandbox is Kalshi's practice site, with play money. Dev mode (`--mode dev`) scans its markets, sizes trades from a virtual balance and never sends an order.

Dev mode needs no sandbox account. It only reads public market data, and never reads a sandbox balance or positions. To give dev mode its own keys, register at [demo.kalshi.co](https://demo.kalshi.co): the sandbox is a separate account, and it answers `401 Unauthorized` to a production key wherever a sign-in is needed.

## Key files at a glance

The bot creates every file below, except the ones marked "you create it" and `start_dashboard.sh`, which is part of the repository. Every file it creates in the repository folder is in `.gitignore`.

### Settings, live runs and the dashboard

```text
<repository root>/
  secrets.json                    you create it: API key IDs
  kalshi_private_key.pem          you create it: the production private key
  kalshi_demo_private_key.pem     you create it (optional): the sandbox private key
  start_dashboard.sh              starts the dashboard and the defaults server
  live_defaults.json              the saved live defaults every live run starts from
  trade_log.xlsx                  every production run's trades and sales
  trade_log_<date>_<time>.xlsx    one run's rows, when trade_log.xlsx was busy
  dev_simulation_<date>_<time>.xlsx  what one dev run would have traded
  live_portfolio_log.jsonl        the cash and holdings at each load of the Portfolio tab
  live_runs/                      one folder per run started from the dashboard
  scheduled_runs/                 a record and a result file per scheduled run
  scheduler_state.json            the scheduler's latest run time and how it ended

~/.kalshi_betting/                in your home folder, shared by every checkout
  live_run.lock                   held while a real-money run or the V2 probe is going
  scheduler.lock                  held while a scheduler is running
```

- **`live_defaults.json`** is written only by Confirm and save, or Confirm and trade, on the dashboard's Trading tab. With no such file, no live run starts (see [Live trading toggles](live-trading.md#live-trading-toggles)).
- **Each folder in `live_runs/`** holds `run.json` (what the run is), `output.log` (everything it printed) and `result.json` (what it did).
- **`./start_dashboard.sh`** uses `python3`. Set `KALSHI_PYTHON` to use another Python.

**Do not share** the trade logs, `live_defaults.json`, `live_portfolio_log.jsonl`, the two run folders or the logs below: they can hold your balances, trades and settings.

### Logs

```text
<repository root>/
  kalshi_arb.log                  live runs
  kalshi_scheduler.log            the scheduler
  kalshi_cron.log                 live runs started by cron, if you use it
  kalshi_defaults_server.log      the defaults server
  kalshi_live_dashboard.log       the dashboard
  kalshi_backtest.log             backtests
  kalshi_eda.log                  the Data page, when built on its own
  kalshi_model_lab.log            model training
  kalshi_data_pull.log            the hourly data pull
  kalshi_data_pull_errors.log     what the last data pull printed if it crashed, else empty
```

### Backtest results and models

```text
<repository root>/
  backtest_dashboard.html         the Backtest page
  backtest_dashboard_files/       the data that page loads as you choose; keep it beside the page
  backtest_filter_names.json      the categories and tags in the Exclude menus
  k_table.json                    the per-category k table the Trading tab offers
  k_by_days.json                  the K by days values the Trading tab offers
  backtest_sweep.pkl.gz           the last full backtest's results
  eda_dashboard.html              the Data page
  pair_data_page.html             the Pairs page
  model_dashboard.html            the Models page
  pair_data.sqlite                the pair database
  models/                         the trained models and their forecasts
  .backtest.lock                  held while a backtest command runs
  .new-models/                    unfinished work of --new-models-only
  model_weight_test/              what scripts/model_weight_test.py writes
  model_accuracy_test/            what scripts/model_accuracy_test.py writes
```

- **`backtest_sweep.pkl.gz`** is what `--dashboard-only` rebuilds the page from, and what `--new-models-only` updates. Every full backtest replaces it.
- **`k_table.json` and `k_by_days.json`** change nothing until you save their values on the Trading tab: no live run reads the files. A full backtest that does not measure them removes them. `--dashboard-only` never does, so it can leave a file from an earlier run beside a page that does not show it.
- **`pair_data.sqlite`** holds every potential time-series pair settled since 1 January 2024, one row per pair per hour. It also holds every contract with a "by <date>" deadline on its own, in a pair or not, one row per hour it had a price. Every full backtest rebuilds it unless you pass `--no-pair-data`; `--pair-data-only` rebuilds it alone. A build that fails, or that would keep fewer than 90% of the old file's pairs, leaves the old file in place.
- **`models/`** holds each kind's final model files, their list (`manifest.json`), the kept forecasts (`predictions.sqlite`) with their checksum (`predictions.sha256`), and each tested month's models (`walk_forward/`). **Never load a model file, or a `backtest_sweep.pkl.gz`, that came from anywhere else:** loading one runs code.
- **The two test folders** hold your own settings and purchases, so do not share them. `model_weight_test/` may be deleted. In `model_accuracy_test/`, keep `tries.json`, which counts the tries used.

Read the pair database without changing it, for example:

```bash
sqlite3 -readonly pair_data.sqlite "SELECT count(*) FROM modelling"
```

### The backtest's cache

`backtest_cache/` holds what the bot has downloaded, so it is not downloaded again.

```text
backtest_cache/
  settled_markets_*.jsonl.gz      settled markets, one file per start date and filter
  archive_days/                   settled markets from Kalshi's archive, by day created
  live_days/                      recently settled markets, by day settled
  open_day/                       today's settled markets, from the hourly data pull
  candlesticks_v3/                hourly prices, one file per market
  candlesticks_1m_v1/             one-minute prices, for the pair database only
  trades/                         every trade of each market in a pair or the pair database
  market_details.jsonl.gz         the same markets' times, strikes and rules text
  event_titles_v2.json            event titles
  event_facts.json                each event's settlement sources
  event_fee_overrides.json        events that set a fee of their own
  series_categories.json          each series' category, tags and fee
  depth_snapshots/                saved live order books
  scheduled_closes/               saved close times of live markets
  treasury_bill_rates.json        T-bill rates, for Sharpe and Sortino
  live_marks/                     the Portfolio tab's prices of settled markets
  eda_days/                       the Data page's own summaries
  .data_pull.lock                 held while a data pull runs
```

- **`series_categories.json`** is downloaded again by every production run, backtest and Portfolio tab load. The category and tag exclusions, per-category k and the fees read it.
- **`depth_snapshots/` and `scheduled_closes/`** grow by one file each time you run `depth_model snapshot` or `market_details capture-closes`. Each one records live markets at that moment, so a deleted file cannot be made again.
- **Left by older versions:** `event_titles.json`, `event_competitions.json`, `candlesticks/` and any `settled_markets_*.json` without `.gz` are no longer read. You may delete them.

## Testing

```bash
python3 -m pytest tests/ -v             # run the test suite
python3 -m ruff check kalshi_betting/   # lint check
```

The tests run offline: none calls the real Kalshi API or starts a live run. Some skip where they cannot run:

- Tests that open a port on this computer skip where a sandbox refuses it.
- Tests of the pages' scripts need `node`, or `jsc`, which comes with macOS.
- Tests of `start_dashboard.sh` need `bash`.

CI (`.github/workflows/ci.yml`) runs both commands on every push to `main` and on pull requests, whatever their base branch. Every check that runs must pass before merging. It skips the full suite and the linter on a pull request that:

- changes at most one file and 50 lines, not counting Markdown and README files;
- changes only Markdown and README files, `ci.yml` and `claude-code-review.yml`; or
- has a clean merge of `main` as its newest commit.

A pull request that edits a Markdown or README file always runs the tests in `tests/test_*_docs.py`, which are the tests that read the documentation.
