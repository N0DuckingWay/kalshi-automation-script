# Kalshi Arbitrage Bot

An automated trading bot for the [Kalshi](https://kalshi.com) prediction market. It looks for one kind of mispriced pair of contracts, sizes each trade with the Kelly criterion, and places fill-or-kill orders one leg at a time, undoing the first leg if the second does not fill. A separate backtest replays the same strategy on the history of settled Kalshi markets and builds an interactive HTML report.

> **This bot trades real money.** Production runs (`--mode prod` without `--dry-run`, the scheduler, and the dashboard's Confirm and trade button) send real orders through Kalshi's API. "Arbitrage Bot" is the product's name: the trades it makes are a directional bet, not a risk-free arbitrage, and a trade can lose its whole stake.

This page is the overview. The full guide is in [`docs/guide/`](docs/guide/):

| Page | What it covers |
|---|---|
| [How It Profits](docs/guide/strategy.md) | How a pair can settle, the price-gap rules, fees, sizing, adding to and selling held pairs |
| [Setup](docs/guide/setup.md) | Installing, credentials, every file the bot writes, running the tests, the Kalshi sandbox |
| [Live trading](docs/guide/live-trading.md) | Saving the live defaults, the dashboard, dev and production runs, selling and rebalancing, every live setting |
| [Backtest](docs/guide/backtest.md) | Every backtest flag, the backtest, Data, Pairs and Models pages, model training |
| [Scheduler](docs/guide/scheduler.md) | Run times, catch-up after a missed run, one real-money run at a time, exit codes, the hourly data pull |
| [Architecture](docs/guide/architecture.md) | How the modules depend on each other, the data flows, a description of every module |

The developer notes (the rules no change may break and every known gotcha) are [`CLAUDE.md`](CLAUDE.md) and [`docs/claude/`](docs/claude/).

## In this file

- [How it works](#how-it-works)
- [Setup](#setup)
- [Quick start](#quick-start)
- [Run commands](#run-commands)
- [The dashboard](#the-dashboard)
- [Exit codes](#exit-codes)
- [If something goes wrong](#if-something-goes-wrong)
- [Project layout](#project-layout)
- [Testing](#testing)

## How it works

**The pairs it trades.** A *time-series pair* is one question asked at two deadlines, for example "Will BTC be above $80k by March?" and "… by June?". The earlier contract is market A, the later market B. Both must be worded as cumulative "by \<date\>" deadlines, so that YES on the earlier one implies YES on the later. When the later contract's YES price is far enough above the earlier one's, the bot buys **YES on the earlier contract and NO on the later**. The pair settles one of three ways:

| What happens | Earlier (A) | Later (B) | Result |
|---|---|---|---|
| The event happens by the earlier deadline | YES | YES | YES on A pays: **win** |
| The event never happens by the later deadline | NO | NO | NO on B pays: **win** |
| The event happens between the two deadlines | NO | YES | Both legs pay nothing: **the whole stake is lost** |

A fourth outcome (A YES with B NO) is impossible for a genuine cumulative-deadline pair.

**Sizing.** The bot's chance that a pair pays is `1 − k × mid spread`, where the mid spread is market B's midpoint price less market A's and `k` is a setting (0.8 in the seed defaults). The Kelly criterion turns that chance, the contract cost and Kalshi's fee into a share of the portfolio value (cash plus the value of open positions) to stake, capped per trade. Only the cash is spent.

**Placing orders.** Each pair is two fill-or-kill limit orders (each buys every contract asked for at once, or none), sent one after the other: the NO on the later contract first, then the YES on the earlier. If the NO fills and the YES does not, the bot closes the NO at once. Trades are sized so that, unless the order book moves in between, closing it loses at most 12¢ a contract plus fees. A pair whose outcome the bot cannot prove is flagged for a person to check (`manual_review`), and no further order is sent for it.

**Optional live settings**, all chosen on the dashboard's Trading tab and saved as the live defaults:

- **Sell** at a share of potential profit: before buying, sell each held position that has reached the chosen level.
- **Rebalance**: sell part of a held pair that has grown past its Kelly size, and add to a held pair that has room.
- **What it may buy**: **Skip if closing within** 3, 7 or 14 days, **excluded categories and tags**, **tier floors** (the minimum price gap by deadline distance) and the **spread band** (the smallest and largest gap).
- **How much it stakes**: `k`, the **size cap**, and **per-category k** (a `k` for each Kalshi category and spread band, from the backtest).
- **Pair choice**: buy only each question's widest pair (the seed), or rank every tradeable pair by its expected return per 30 days on the money at risk, as the backtest does.
- **K by days**: a `k` for each group of days between a pair's two deadlines, measured by a full backtest. It needs the expected-return pair choice, and is off unless saved.
- **Model based trading**: size, add to and trim each pair at a trained model's forecast of the chance it pays, in place of `k`. It is off unless saved. Once saved, every real-money run, scheduled ones included, trades with that one model file. It keeps tier floors, selling, per-category k and K by days off. **Model rules** says whether it buys at any gap and closing time ("All pairs") or keeps your own spread band and "Skip if closing within" ("My rules").

The bot does not look for *same-title pairs* (one question listed twice); any the account still holds settle on their own. It skips Kalshi's combo (MVE) markets.

**The backtest** replays the strategy on settled markets, entering trades at a weekly checkpoint (Monday 09:00 Pacific), and builds `backtest_dashboard.html`, where a filter bar picks among scenarios for the settings above. Every full run also rebuilds the *pair database* (`pair_data.sqlite`, every potential pair and every contract with a deadline, hour by hour) and trains eight models that forecast which pairs pay (four learn from pairs, four from one contract at a time), picking the settings of six of them on past events held back for that. A live run trades on one of them only when you save it under Model based trading.

## Setup

Requires Python 3.11 or later.

```bash
pip install -e ".[dev]"          # the bot, the tests and the linter
pip install -e ".[dev,perf]"     # add the optional speed-up for long backtests
```

Do not upgrade the `kalshi-python-sync==3.2.0` pin: newer versions need Python 3.13.

### Credentials

Create these files in the repository root. All of them are in `.gitignore`: **never commit them, and never paste their contents into an issue, a pull request or a log.**

`secrets.json`, holding the IDs of your Kalshi API keys (not the keys themselves):

```json
{
  "Kalshi-api-key": "your-production-api-key-id",
  "dev_api_key": "your-sandbox-api-key-id"
}
```

- `kalshi_private_key.pem`: the RSA private key that signs production requests.
- `dev_api_key` and `kalshi_demo_private_key.pem` are optional: the key ID and private key of a separate account on Kalshi's practice site, the sandbox (`demo.kalshi.co`). Dev mode works without them, since it only reads the sandbox's public market data.

The run logs, `trade_log.xlsx`, `live_defaults.json`, `live_portfolio_log.jsonl`, the run result files and the caches can hold your balances and trades. They are gitignored too; keep them out of anything you share. [Setup](docs/guide/setup.md#key-files-at-a-glance) lists every file.

## Quick start

1. **Install** and add the **credentials** above.
2. **Start the dashboard** and save the live defaults. Until they are saved, every run of the live bot, dev and scheduled runs included, exits with code `2`.

   ```bash
   ./start_dashboard.sh
   ```

   For the first save, follow step 1 of [Turn on live rebalancing](docs/guide/live-trading.md#turn-on-live-rebalancing): the page opens on the seed values, which turn Rebalance on, and that step saves them with it off. Later, open the **Trading** tab, check the proposed settings and click **Confirm and save**.
3. **Look before you trade.** A production dry run reads the real account and markets and sends no orders:

   ```bash
   python3 -m kalshi_betting.main --mode prod --dry-run
   ```

4. **Trade**, from the Trading tab's **Confirm and trade** button, by hand, or on a schedule:

   ```bash
   python3 -m kalshi_betting.main --mode prod      # one real-money run
   python3 -m kalshi_betting.scheduler             # every hour, 01:00 to 23:00 Pacific; the first start can trade at once
   ```

Before saving a sell level or turning rebalancing on, run the probe's `yes-close` step (about one cent of real money) and see it pass. [Live trading](docs/guide/live-trading.md) gives the steps in order.

## Run commands

Run every command from the repository root.

**Live bot**

```bash
python3 -m kalshi_betting.main --mode dev --sandbox-balance 1000   # sandbox scan with a virtual $1,000; never sends orders
python3 -m kalshi_betting.main --mode prod --dry-run               # real account and markets, no orders
python3 -m kalshi_betting.main --mode prod                         # real money, at the saved live defaults
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance   # try one setting for one run (every setting has a flag)
python3 -m kalshi_betting.main --mode prod --dry-run --result-file /tmp/run_result.json   # also write what the run did as JSON
python3 -m kalshi_betting.main --help                              # every flag
```

A production dry run still writes simulated rows to `trade_log.xlsx`. Only one production run that sends orders runs at a time on a machine: another one stops with exit code `50`.

**Dashboard and scheduler**

```bash
./start_dashboard.sh [--seed] [--no-browser]   # the dashboard, at http://127.0.0.1:8766, and the defaults server on port 8765
python3 -m kalshi_betting.scheduler            # the scheduler daemon; it places real orders
```

**Order-path check** (about 1¢ of real money; run it yourself, never from a script)

```bash
python3 -m kalshi_betting.v2_probe --ticker <TICKER> [--step no-mapping|unfillable-ask|yes-close|transfer] [--dest-shard N] [--yes]
```

**Backtest and its pages**

```bash
python3 -m kalshi_betting.backtest --start-date 2025-01-01      # from a start date (default 2024-01-01), starting from the account's value now
python3 -m kalshi_betting.backtest --balance 10000              # start from $10,000 instead (no account read)
python3 -m kalshi_betting.backtest --dashboard-only             # rebuild the report from the last run, without a backtest
python3 -m kalshi_betting.backtest --new-models-only            # update the last run after only the models changed
python3 -m kalshi_betting.backtest --pair-data-only             # rebuild the pair database and the Pairs page only
python3 -m kalshi_betting.backtest --help                       # every flag
python3 -m kalshi_betting.eda                                   # rebuild the Data page from the cache
python3 -m kalshi_betting.model_lab                             # train the models on the pair database
python3 -m kalshi_betting.depth_model snapshot                  # save live order books for the backtest's depth model
python3 -m kalshi_betting.market_details capture-closes         # save live markets' close times for the backtest
```

A backtest logs to `kalshi_backtest.log` only, not the terminal. A full one can take most of a day, and the first also downloads years of market history; later runs read the cache under `backtest_cache/`.

## The dashboard

`./start_dashboard.sh` opens one page with these tabs:

| Tab | What it shows |
|---|---|
| **Portfolio** | The account, read from Kalshi on each load: value, return, profit, Sharpe and Sortino, value and returns by category, tag or price paid, and every holding. Read-only |
| **Backtest** | The backtest report. Its filter bar and the Trading tab follow each other |
| **Trading** | The live defaults in force beside a proposal, every change highlighted, and three buttons: **Dry run**, **Confirm and save**, and **Confirm and trade** (real orders) |
| **Run** | The page of a run started from the Trading tab, once one starts |
| **Scheduler** | Starts the scheduler daemon and lists its runs |
| **Data** | What the backtest cache holds |
| **Pairs** | A report on the pair database |
| **Models** | The models compared with your saved settings |

Both servers listen only on this computer (`127.0.0.1`). Every save and every run goes through the defaults server's own buttons and checks.

## Exit codes

A live run's exit code is the scheduler's only signal of what happened:

| Code | Meaning |
|---|---|
| `0` | Finished (including a run that found nothing to trade) |
| `10` | Skipped: the portfolio value was below $50 |
| `20` | A person must check a trade or sale (`rollback_failed`, `manual_review`, `unbalanced`), or a transfer of cash inside the exchange that was not confirmed |
| `30` | Nothing was scanned: every section of the exchange was inactive, or no market came back |
| `40` | No pair was bought: the run could not tell which pairs the account already holds |
| `50` | Another real-money run, or the V2 probe, held the live-run lock; nothing was sent |
| `2` | Usage error: a bad flag, no saved live defaults, or a saved file or model file that cannot be used |
| `1` | Crash (an unhandled exception) |

[Scheduler](docs/guide/scheduler.md#exit-codes) explains each one in full.

## If something goes wrong

If the order path misbehaves (a CRITICAL line in `kalshi_arb.log`, or a probe step that FAILs), stop trading:

1. Stop the scheduler daemon and the dashboard's servers, run no `--mode prod`, and do not press Confirm and trade. A run already in progress carries on to its end. Do not kill it: stopped between a pair's two orders, it can leave the account holding only one of them. See [Stop it](docs/guide/scheduler.md#stop-it).
2. In the Kalshi website, close out any market the account did not hold before the run, and put any it did hold back to what it held.

There is no other order path to fall back on: Kalshi has retired its older order endpoints.

## Project layout

```text
kalshi_betting/     the package: live bot, backtest, dashboards and tools
tests/              the test suite (offline; no test calls the real Kalshi API)
docs/guide/         the full guide this page summarises
docs/claude/        the developer notes, indexed from CLAUDE.md
scripts/            one-off tests of the forecasting models
start_dashboard.sh  starts the dashboard and the defaults server
```

| Module | Job |
|---|---|
| `main.py` | Runs the live bot once: sells and rebalances if set, finds pairs, sizes them, places orders, logs results |
| `config.py` | Every constant and the live settings |
| `auth.py`, `_http.py` | Signed Kalshi client, retries for read-only calls, raw page fetches |
| `scanner.py` | Fetches open markets and finds time-series pairs |
| `strategy.py` | Prices each pair from the order book and sizes it with Kelly |
| `trader.py` | Places each pair's two orders, unwinds a half-filled pair, sends sales |
| `seller.py` | Plans take-profit sales, Kelly trims and add-ons to held pairs |
| `model_live.py` | Loads the saved model file and scores live pairs with it, when Model based trading is on |
| `reporter.py` | Writes `trade_log.xlsx`, the dev simulation files and the run result file |
| `scheduler.py` | The scheduler daemon |
| `run_lock.py` | The locks that allow one real-money run, one scheduler, one data pull and one backtest at a time |
| `data_pull.py` | Saves newly settled markets after a live run, so a later backtest has less to download (off unless turned on) |
| `defaults_server.py` | The Trading, Scheduler and Run tabs' server: saves the live defaults and starts runs |
| `live_dashboard.py`, `live_portfolio.py` | The dashboard's tab page and the Portfolio tab |
| `v2_probe.py` | The order-path check |
| `backtest.py`, `backtester.py`, `historical.py` | The backtest's command line, simulation and data download |
| `dashboard.py`, `eda.py`, `pair_page.py`, `model_page.py`, `glossary.py`, `input_definitions.py` | The backtest, Data, Pairs and Models pages, their glossary, and what each input column of the models means |
| `pair_db.py`, `pair_features.py`, `event_types.py` | The pair database, its columns, and the kinds of event its pairs and single contracts are about |
| `model_lab.py`, `model_wrappers.py`, `input_effects.py` | Model training, the parts of a model the libraries lack, and what each input column does to a forecast |
| `new_models.py` | Brings the last full backtest up to date when only the models changed (`--new-models-only`) |
| `depth_model.py`, `market_details.py`, `treasury.py` | The backtest's order-book depth model, market side data, and T-bill rates for Sharpe and Sortino |
| `parallel.py`, `resume.py` | Run the backtest page's simulations in several processes, and keep the finished ones so a stopped page build can carry on |
| `keep_awake.py`, `step_log.py`, `memory_use.py` | Keep the Mac awake during a backtest, and log what each step costs and how much memory a run uses |

[Architecture](docs/guide/architecture.md) has the dependency graph, the data flow diagrams and a full description of each module.

## Testing

```bash
python3 -m pytest tests/
python3 -m ruff check kalshi_betting/
```

The tests run offline against mock clients and never touch the real live defaults, caches or logs. CI runs both commands on every push to `main` and on most pull requests. It skips small ones (at most one file and 50 lines changed outside Markdown and README files); [Setup](docs/guide/setup.md#testing) lists the rest. Some tests read this repository's documentation, so editing a sentence in `docs/guide/` or the notes can fail one: a pull request that edits a Markdown or README file always runs most of them.
