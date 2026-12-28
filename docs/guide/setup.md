# Setup

Part of the project's guide; [README.md](../../README.md) is the overview. Where this page cites `CLAUDE.md` (a decision record, a DR-number or a section such as Key Patterns), it means the project notes: `CLAUDE.md` and the files under `docs/claude/`, where `grep -rln '<words>' docs/claude` finds the paragraph.

### Dependencies

Requires Python >= 3.11.

```bash
pip install -e ".[dev]"
```

If you plan to run backtests, install the optional `perf` extra as well:

```bash
pip install -e ".[dev,perf]"
```

Dependencies are declared in `pyproject.toml`: `kalshi-python-sync` (pinned to `3.2.0` — do not bump, see `CLAUDE.md`), `urllib3` (the connection library under the SDK, which `auth.py` configures directly; the same `>=2.1.0,<3` range the SDK requires), `schedule`, `tabulate`, `cryptography`, `python-dateutil`, `openpyxl`, `plotly`, `pandas`, `numpy`, `scipy`, `yfinance`, `tzdata` (the IANA time-zone database the stdlib `zoneinfo` falls back to on a host without one of its own; it resolves `config.SCHEDULED_RUN`'s zone), and for model training (`model_lab.py`, which every full backtest run starts unless `--no-models`, so a backtest needs them too) `scikit-learn` (with `joblib`, which writes the model files) and XGBoost: `xgboost` everywhere but Linux, and on Linux, where CI runs, the CPU-only `xgboost-cpu`, which installs the same `xgboost` module without the GPU libraries. The `[dev]` extra adds `pytest` and `ruff`. The `[perf]` extra adds `orjson`, which speeds up the backtest's settled-market fetch — that fetch parses tens of millions of JSON records and is CPU-bound on JSON decoding. It is entirely optional: without it the code falls back to the stdlib `json` module, and because `orjson` emits plain JSON the on-disk cache format is identical either way, so installing or removing it never invalidates a cache.

The package to install is named explicitly (`[tool.setuptools.packages.find]` includes only `kalshi_betting*`). Otherwise the `backtest_cache/` directory a backtest leaves at the repo root is auto-discovered as a second package, and `pip install -e` refuses to build.

### Credentials

Create `secrets.json` in the project root with the following structure:

```json
{
  "Kalshi-api-key": "your-production-api-key-id",
  "dev_api_key": "your-sandbox-api-key-id"
}
```

- `Kalshi-api-key` is used for all production API calls.
- `dev_api_key` is optional. If omitted, the sandbox falls back to `Kalshi-api-key` (which will return 401 — see sandbox note below).

Place your RSA private key at:

```
kalshi_private_key.pem
```

(Same directory as `secrets.json`, i.e. the project root defined by `PROJECT_ROOT` in `config.py`.)

Optionally, place a separate sandbox private key at `kalshi_demo_private_key.pem`
in the same directory. `auth.py` uses it for dev-mode signing when present and
falls back to `kalshi_private_key.pem` when it's absent.

### Key files at a glance

```
<project root>/
  secrets.json                    ← API key IDs
  kalshi_private_key.pem          ← RSA private key for request signing
  kalshi_demo_private_key.pem     ← Optional sandbox RSA private key
  trade_log.xlsx                  ← Persistent production trade log (auto-created)
  kalshi_arb.log                  ← Live bot log file (auto-created)
  kalshi_scheduler.log            ← Scheduler daemon's own log (auto-created; rotates 5 MB x 3)
  kalshi_backtest.log             ← Backtest log file (auto-created)
  kalshi_data_pull.log            ← The hourly data pull's log (auto-created; rotates 5 MB x 1)
  kalshi_data_pull_errors.log     ← What the last data pull the scheduler started printed as it
                                    crashed; empty after a normal one
  scheduler_state.json            ← Scheduler's claimed-slot record (auto-created)
  start_dashboard.sh              ← Starts the live dashboard and the defaults server and opens the
                                    page on its Portfolio tab; its Trading tab saves the live
                                    defaults and starts live runs (./start_dashboard.sh [--seed]
                                    [--no-browser]; KALSHI_PYTHON picks the Python)
  kalshi_live_dashboard.log       ← The live dashboard's log (auto-created; rotates 5 MB x 3)
  live_portfolio_log.jsonl        ← One line per load of the Portfolio tab: the cash and every
                                    holding with its value (gitignored)
  live_defaults.json              ← The saved live defaults every live run starts from (gitignored;
                                    written only by Confirm and save or Confirm and trade on the
                                    defaults server's trading page, the dashboard's Trading tab;
                                    no file, no live run — see Live trading toggles)
  kalshi_defaults_server.log      ← The defaults server's log (auto-created; rotates 5 MB x 3)
  live_runs/                      ← One folder per run the defaults server starts (gitignored):
                                    run.json (what the run is), output.log (everything it
                                    printed) and result.json (what it did)
  backtest_dashboard.html         ← Backtest HTML dashboard (rewritten by every run)
  backtest_dashboard_files/       ← The chunks the dashboard loads when a scenario or a Sell level
                                    is chosen, one folder per build (keep it beside the page; each
                                    build deletes the last's)
  backtest_filter_names.json      ← The categories and tags the backtest page's filter bar lists,
                                    which the Trading tab's Exclude menus list too (gitignored;
                                    rewritten by every build of the page)
  k_table.json                    ← The per-category k table, written beside the page when the run
                                    made that option's four runs: the one the backtest page's
                                    Per-category k Table section then shows (gitignored; a full
                                    run without them removes it, a `--dashboard-only` rebuild never
                                    does, so it can leave an earlier run's file beside a page that
                                    shows another table or none; no live run reads it)
  k_by_days.json                  ← K by days' measured values, written beside the page (gitignored;
                                    a full run that measures none removes it; the Trading tab offers
                                    them, and no live run reads it)
  backtest_sweep.pkl.gz           ← What the last full backtest run handed the dashboard
                                    (gitignored; replaced by every run): `--dashboard-only`
                                    rebuilds the page from it, and `--new-models-only`
                                    replaces only the changed models' results in it
  .backtest.lock                  ← Held while a backtest command runs, so a second one stops
                                    (gitignored)
  .new-models/                    ← What `--new-models-only` keeps while it is unfinished
                                    (gitignored; empty between runs)
  pair_data.sqlite                ← The pair database: every potential time-series pair settled
                                    since 2024-01-01 (config.PAIR_DATA_START_DATE), YES on the
                                    earlier deadline and NO on the later, one row per pair per
                                    hour with each contract's prices, the spreads, movements,
                                    volumes and what the pair paid (gitignored; rebuilt by every
                                    full backtest run before its sweep, or alone by
                                    `--pair-data-only`; `--no-pair-data` skips it). Each build is
                                    written into .pair_data.sqlite.<process id>.tmp beside it
                                    and swapped in only once complete; a failed or refused
                                    build (one keeping fewer than 90% of the old file's pairs,
                                    say) leaves the old file. Query it read-only, for example:
                                    sqlite3 -readonly pair_data.sqlite "SELECT count(*) FROM modelling"
  eda_dashboard.html              ← The Data page, what backtest_cache/ holds (gitignored; rebuilt
                                    at the end of each backtest, or by `python3 -m kalshi_betting.eda`)
  pair_data_page.html             ← The Pairs page, a report on pair_data.sqlite (gitignored; rebuilt
                                    at the end of each backtest, and by `--pair-data-only`)
  model_dashboard.html            ← The Models page, the four models and your saved settings tested
                                    month by month (gitignored; rebuilt at the end of each backtest
                                    and each `--dashboard-only`, unless `--no-model-page`)
  models/                         ← What model training writes (gitignored; written by every
                                    full backtest run unless `--no-models`, and by
                                    `python3 -m kalshi_betting.model_lab`): each kind's final
                                    model files, manifest.json listing them, predictions.sqlite
                                    (the forecasts kept for testing), predictions.sha256 (its
                                    checksum: when the two do not match, the next training
                                    makes the forecasts and the
                                    final models again) and walk_forward/ (each
                                    tested month's models). Model files are pickles: loading
                                    one runs code, so never load one from anywhere else
  kalshi_model_lab.log            ← Model training's log, from a backtest run's training and
                                    from the command line alike (auto-created, gitignored)
  model_weight_test/              ← What scripts/model_weight_test.py writes: its copy of the
                                    pair database, its forecasts, every purchase and its report
                                    (auto-created, gitignored; may be deleted)
  model_accuracy_test/            ← The same for scripts/model_accuracy_test.py. Its tries.json
                                    counts the tries used, so keep that file. It, main_try.json
                                    and settings.json name your own settings, and purchases.csv
                                    and purchases_average.csv list every purchase: never share them
  backtest_cache/                ← Disk cache for historical data
    series_categories.json        ← Kalshi's category + tags per series (dashboard breakdowns, the
                                    live category/tag filter and per-category k's filing, live and
                                    in the backtest), plus each series' fee type and fee
                                    multiplier; fetched again by every production
                                    run, backtest and Portfolio tab load
    event_competitions.json       ← Each event's competition label, left by an earlier backtest:
                                    nothing reads or writes it, and it may be deleted
    treasury_bill_rates.json      ← The 8-week T-bill's auction yields (Treasury Fiscal Data), the
                                    dashboard's Sharpe/Sortino risk-free rate; rewritten by every
                                    successful download and read only when the next one fails
    settled_markets_*.jsonl.gz    ← Assembled market corpus (gzipped JSON lines, streamed —
                                    never loaded whole), keyed by start date (and by
                                    eligibility-filter tag when the backtester filters
                                    during assembly, so subsets never mix with full lists:
                                    the pair database's own corpus is the one tagged
                                    pair-data-v1,
                                    and by a trailing `_nomve` when INCLUDE_MVE_MARKETS is
                                    False, the default, since that flag changes which
                                    markets are fetched at all — caches built with combo
                                    markets keep the unmarked name). A
                                    `settled_markets_*.json` left by an older version is
                                    neither read nor deleted, and may be removed by hand
    event_titles_v2.json          ← Cross-run event-title accumulator (merged, not overwritten).
                                    Stores genuine answers only — a title, or "" for a
                                    lookup that failed — never a ticker the lookup cap
                                    deferred. An event_titles.json left by an older
                                    version is neither read nor deleted, and may be
                                    removed by hand
    archive_days/                 ← Per-created-day archive slices (incremental/resumable)
    live_days/                    ← Per-settled-day recent-market slices (incremental/resumable)
    open_day/                     ← Today's settled markets so far, kept by the hourly data pull
                                    (one file a day, deleted six hours after the day ended)
    .data_pull.lock               ← Locked by an hourly data pull while it runs
    candlesticks_v3/              ← Per-ticker hourly candles, gzipped (the hour's whole record: volume, ranges, price, open interest)
    depth_snapshots/              ← Saved live order books for the depth model, one file per
                                    `depth_model snapshot` run
    market_details.jsonl.gz       ← Each settled pair market's extra fields (timing, numbers, strikes,
                                    rules text), one record per line, appended to by each run
    trades/                       ← Every trade of each pair market, one gzipped file per ticker
    scheduled_closes/             ← Captures of live markets' close times
                                    (`market_details capture-closes`), one file per run
    live_marks/                   ← The Portfolio tab's daily prices of finalized markets read
                                    from Kalshi's archive (they never change), one file per market
  kalshi_betting/                 ← Python package

~/.kalshi_betting/                ← In your home folder, shared by every checkout and worktree
  live_run.lock                   ← Locked by a production run that sends orders while it runs,
                                    and records who holds it; one real-money run at a time on
                                    this machine (auto-created)
```

## Testing

```bash
python3 -m pytest tests/ -v      # run the test suite
python3 -m ruff check kalshi_betting/   # lint check
```

Tests run fully offline against `unittest.mock.MagicMock` clients — no real Kalshi API calls. The defaults server's socket tests (`tests/test_defaults_server.py::TestOverASocket` and `::TestBusyPortOverASocket`, which points the server's port at a listener of its own and never asks the real port anything) bind a loopback port and skip where a sandbox refuses that; CI binds. One of them starts a tiny Python child through the real `subprocess.Popen` in place of `main.py` (a dry run's round trip); every other test that starts a run hands the server a stand-in that starts nothing, and no test starts `main.py`. Its page-script tests (`::TestConfirmScript`, `::TestBarScript` and `::TestNotifyScript`) run the trading page's scripts under node or macOS's `jsc`, and skip when neither is present. `tests/test_launcher.py` runs `start_dashboard.sh` with a stand-in for Python that records each call and starts neither server (each server it plays either exits, or keeps running and, like the real ones, stops cleanly on Ctrl-C), checking the flags it refuses before starting anything, which arguments each server gets, the warnings when the live dashboard stops early or late, the exit code, that Ctrl-C, SIGTERM or SIGHUP to the script or its process group, or a failing defaults server, stops both servers, and that a server that has already ended is never signalled (and runs the script's own import check once under the real Python, which imports the live bot and the live dashboard and starts nothing); it skips where there is no bash. The Portfolio tab's tests (`tests/test_live_portfolio.py`, `tests/test_live_dashboard.py`) read stand-ins for Kalshi's replies, never the network; the live dashboard's socket tests skip where a sandbox refuses binding a port, and its page-script tests run under node or `jsc` and skip when neither is present. `.github/workflows/ci.yml` runs both commands on every push to `main` and on pull requests, whatever their base branch. It skips a pull request that changes at most one file and 50 lines, not counting Markdown and README files. A pull request that edits a Markdown or README file always runs the few tests that read them (`tests/test_*_docs.py`). Every check that runs must pass before merging.

---

## Sandbox Note

The Kalshi sandbox endpoint (`https://demo-api.kalshi.co`) requires a **completely separate account** registered at [demo.kalshi.co](https://demo.kalshi.co). Your production API key will return `401 Unauthorized` on the sandbox endpoint — this is intentional by Kalshi.

To use dev mode with real sandbox authentication, register a sandbox account, generate its API key, and add it as `"dev_api_key"` in `secrets.json`. Without a sandbox key, dev mode still fetches real sandbox market data (for scanning) but skips the held-positions and balance checks that require authentication.
