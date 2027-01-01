# Module dependencies: what imports what

Read this before you add an import, move a function to another file, or change a function other files use. It lists who imports each file and the import rules with their reasons.

## In this file

- [The import order](#the-import-order)
- [Imports made inside a function](#imports-made-inside-a-function)
- [Import rules](#import-rules)
- [Rules with one definition](#rules-with-one-definition)
- [Links between files that are not imports](#links-between-files-that-are-not-imports)

## The import order

Every file sits below everything it imports. `*` marks an import made inside a function. "all but six" means every other file in the package except `memory_use.py`, `event_types.py`, `glossary.py`, `input_effects.py`, `__init__.py` and `config.py` itself. The two scripts are `scripts/model_weight_test.py` and `scripts/model_accuracy_test.py`.

The same graph read the other way (what each file imports) is in [the architecture guide](../../guide/architecture.md#module-dependency-graph).

```text
FILE                 IMPORTED BY
config.py            all but six, and the two scripts
memory_use.py        main, data_pull, backtester, pair_db, model_lab, step_log, parallel
event_types.py       pair_features, input_definitions, model_page
glossary.py          dashboard, eda, pair_page, model_page
input_effects.py     model_lab
input_definitions.py model_page

_http.py             auth, scanner, trader, main, v2_probe, historical, treasury, depth_model,
                     market_details, backtest, live_portfolio, live_dashboard
run_lock.py          main, scheduler, defaults_server, v2_probe, data_pull, backtest
keep_awake.py        backtest, data_pull
model_wrappers.py    model_lab*, scripts/model_accuracy_test
step_log.py          dashboard, backtest, new_models
parallel.py          resume, dashboard, backtest
resume.py            dashboard, backtest, new_models

auth.py              trader, main, v2_probe, historical, backtest, live_portfolio
scanner.py           strategy, reporter, trader, seller, main, v2_probe, historical, pair_features,
                     model_live, depth_model, backtester, dashboard, eda
strategy.py          reporter, trader, main, backtester
reporter.py          trader, main, live_portfolio
trader.py            main, v2_probe

historical.py        seller, main, pair_features, model_live, data_pull, treasury, depth_model,
                     market_details, backtester, dashboard, eda, backtest, live_portfolio,
                     live_dashboard
seller.py            main
pair_features.py     model_live, pair_db, model_lab, pair_page, model_page, backtester*, both scripts
model_live.py        main, model_lab
treasury.py          dashboard, model_page, backtest, new_models, live_portfolio, live_dashboard
depth_model.py       backtester, backtest
market_details.py    backtester
pair_db.py           backtester, model_lab, pair_page, backtest, new_models, both scripts
model_lab.py         backtester*, backtest, new_models, both scripts

backtester.py        dashboard, model_page, backtest, new_models, eda*, scripts/model_accuracy_test*
dashboard.py         model_page, backtest, new_models, live_portfolio, eda*
eda.py               backtest
pair_page.py         backtest
model_page.py        backtest, new_models
backtest.py          new_models
new_models.py        backtest*
live_portfolio.py    live_dashboard

main.py, scheduler.py, data_pull.py, v2_probe.py, defaults_server.py, live_dashboard.py
                     nothing: each is a program of its own
```

`scripts/model_accuracy_test.py` also imports `scripts/model_weight_test.py`. Nothing in the package imports either script.

## Imports made inside a function

Move one of these to the top of its file and you get an import loop, or every process pays for a library it does not need.

| Where | Imports | Why it waits |
|---|---|---|
| `backtest._update_models` | `new_models` | `new_models` imports `backtest` at its top: the package's one loop |
| `backtester`, in the functions that replay, score and compare the models | `model_lab` | Only a backtest given a training run needs it |
| `backtester.yardstick_purchases` | `pair_features` | Only the Models page's comparison needs it |
| `eda.khat_view` | `backtester`, `dashboard` | The Data page's worker processes must not load pandas and plotly |
| `eda._plotly`, `model_page._plotly`, `pair_page` | `plotly` (and `pandas` in `pair_page`) | Importing the file stays light |
| `model_lab`, where a model is made or saved | `model_wrappers`, scikit-learn, XGBoost, `joblib` | Importing `model_lab` loads no model library |
| `model_lab.leg_rows` | `model_wrappers` | It works out a pair's chance from its two contracts'. No other reader of the forecasts file needs a model library |
| `model_live.load_pinned_model` | `joblib` | Only a run in model mode opens a model file |

## Import rules

These rules are in [the pipeline-isolation rule](../key-patterns/code-rules.md#the-pipeline-isolation-rule-which-module-may-import-which) and are not repeated here:

- the programs nothing may import (`v2_probe`, `defaults_server`, `live_dashboard`)
- `scanner` and `strategy` never import `trader`
- what `config`, `_http`, `defaults_server` and `data_pull` may import
- the backtest, training and Treasury modules that no live module may import

The rest are below, each with the test that checks it, where there is one.

### Files that live runs load

- **`memory_use.py` imports only the standard library,** so a live run can log its memory without loading the backtest. `tests/test_memory_use.py::TestIsolation`
- **`event_types.py` imports only the standard library,** because live runs in model mode reach it through `pair_features`. `tests/test_event_types.py`
- **`pair_features.py` never imports `backtester`, `depth_model` or a dashboard,** because live runs in model mode build their rows with it. `tests/test_pair_features.py::TestImports`
- **`model_live.py` never imports the backtest, `pair_db`, `model_lab`, `depth_model`, a dashboard or `trader`.** It scores pairs and nothing else. `tests/test_model_live.py::TestImports`
- **`seller.py` imports only `config`, `scanner` and `historical`, and only `main` imports it.** It plans sales and must have no way to send one. `trader` and `reporter` read its `SalePlan` by field name instead of importing it. `tests/test_seller.py::TestIsolation`

### Backtest and training files

- **`depth_model.py` is for the backtest only.** It makes up order books, and a made-up book must never price a real order. It never imports `trader`, `strategy`, `reporter` or `main`. `tests/test_depth_model.py::TestIsolation` `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_no_live_module_imports_the_depth_model` keeps it out of live code.
- **`market_details.py` is for the backtest only, and only `backtester` imports it.** It never imports `scanner`, `trader`, `strategy`, `reporter` or `main`. `tests/test_market_details.py::TestIsolation`
- **The commands of `depth_model` and `market_details` are run by hand and send only GETs,** so saving data can never place an order.
- **`pair_db.py` never imports `backtester`.** `backtester` imports `pair_db` for its record classes, and `backtest._refresh_pair_data` hands the pairs and single contracts from one to the other. `tests/test_pair_db.py::TestImports`
- **`model_lab.py` never imports `backtester`,** which imports it. `tests/test_model_lab.py::test_its_package_imports` No live module imports it: `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_no_live_module_imports_model_lab`
- **Importing `model_lab` must load no model library.** `tests/test_model_lab.py::test_importing_model_lab_loads_no_model_library`
- **`model_wrappers.py` imports only `config` from the project, never `model_lab`.** A saved model built from its classes loads this file in any process that opens it, a live run included. It imports scikit-learn at its top, so import it only inside a function. `tests/test_model_lab.py::test_its_package_imports`
- **`input_effects.py` imports numpy alone,** and only `model_lab` imports it. No test checks this.

### Pages and reports

- **`input_definitions.py` imports only `config` and `event_types`,** and only `model_page` imports it. No test checks this.
- **`glossary.py` imports only the standard library.** `tests/test_glossary.py::TestIsolation`. No module that trades may import it, but no test checks that half.
- **`eda.py` never imports `trader`, `main`, `scheduler`, `seller`, `run_lock`, `defaults_server` or `v2_probe`, and only `backtest` imports it.** `tests/test_eda.py::TestIsolation`
- **`pair_page.py` never imports `eda`, `backtester`, `dashboard` or a live module, and only `backtest` imports it.** `tests/test_pair_page.py::TestIsolation`
- **`model_page.py` imports nothing that places orders, serves a page or trains a model.** Only `backtest` and `new_models` import it. `tests/test_model_page.py::TestIsolation`
- **Only `new_models` imports `backtest`,** and no live module imports `new_models`. `tests/test_eda.py::TestIsolation::test_only_new_models_imports_backtest`
- **`live_portfolio.py` reaches Kalshi only through `historical._historical_get`,** in its own `_get`. That call can only read. `tests/test_live_dashboard.py::TestIsolation`
- **Neither `live_portfolio` nor `live_dashboard` may load `trader`, `main`, `scheduler`, `run_lock`, `defaults_server`, `v2_probe`, `eda`, `backtest`, `pair_page`, `model_page` or `new_models`,** even through another import. The dashboard serves the finished pages from disk. `tests/test_live_dashboard.py::TestIsolation::test_importing_it_loads_no_order_path_module` imports `live_dashboard` in a fresh process and looks at what was loaded.
- **`live_dashboard.py` never imports `pair_db` or `pair_features` itself.** They are still loaded, through `backtester`. `tests/test_live_dashboard.py::TestIsolation::test_it_never_opens_the_pair_database`

## Rules with one definition

Many of the imports exist so that two parts of the bot cannot answer one question differently. Keep the import; never copy the rule.

| Question | The one definition | Used by |
|---|---|---|
| Which series is an event in? (DR-51) | `scanner.event_series` | `historical`, `backtester`, `depth_model`, `eda` |
| What fee does an event override? | `scanner.event_fee_override` | live fetch, `historical` |
| Are two markets one question? (DR-01) | `scanner.time_series_group_key` | live finder, `backtester` |
| Are two events one series listed twice? (SW-03) | `scanner.same_event_title` | live finder, `backtester` |
| May two deadlines pair? (DR-67, DR-72) | `scanner.cumulative_deadline_pair`, `deadline_pair_refusal` | live finder, `backtester` |
| Which rung of a ladder is earlier? (DR-73) | `scanner.same_event_ladder` | live finder, `backtester`, `pair_features` |
| Do two events' stated days agree with their closes? (SW-09) | `scanner.cross_event_deadline_check` | live finder, `backtester` |
| Which ladders is a market on? (DR-76) | `scanner.ladder_keys` | live finder, `backtester` |
| Which side does each leg buy? | `scanner.leg_sides` | `trader`, `reporter`, `backtester` |
| How big is a trade? | `strategy.compute_trade` | `main`, `backtester` |
| Which category and tags is a series under? | `historical.series_labels` | `main`, `dashboard`, `backtester`, `eda`, `live_portfolio` |
| What is each input column of a model? | `pair_features` | `pair_db`, `model_live` |
| How is a fitted model's forecast read? | `model_live.forecast` | `main`'s scoring, `model_lab` |

The table names the main cases. The pairing rules are explained in [Where the rules live and the order they run in](../known-gotchas/time-series-pairing.md#where-the-rules-live-and-the-order-they-run-in).

## Links between files that are not imports

A search for imports will not find these.

- **`scheduler` starts `main` and `data_pull` as programs,** and `defaults_server` starts `main` and `scheduler`. A new flag or exit code in `main` reaches both through the command line only.
- **`backtest` reads the source of `backtester`, `strategy`, `scanner`, `depth_model` and `historical` as text,** with the parts of `config` they use. It makes the fingerprint that decides whether a saved sweep may be redrawn (`backtest._SIMULATOR_MODULES`). A new file that changes simulated trades must be added there.
- **`live_portfolio` reads the trade log `reporter` writes,** by column title, file name and the start of the notes. See [`reporter.py`](live-modules.md#reporterpy-writes-the-trade-log-and-the-run-result).
- **`dashboard` writes `backtest_filter_names.json` and `defaults_server` reads it,** without importing `dashboard`.
- **`live_dashboard` shows `defaults_server`'s pages in frames,** by address only.
