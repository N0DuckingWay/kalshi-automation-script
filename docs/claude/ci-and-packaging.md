# CI and packaging

How GitHub checks a change to this project, how the package is installed, and what each test file covers. It is for whoever changes the code, the tests or the documents.

## In this file

- [The checks on GitHub](#the-checks-on-github)
- [Which pull requests are tested](#which-pull-requests-are-tested)
- [The four test parts](#the-four-test-parts)
- [Tests that read the documents](#tests-that-read-the-documents)
- [Claude on GitHub](#claude-on-github)
- [Packaging](#packaging)
- [How the tests stay away from real money and real files](#how-the-tests-stay-away-from-real-money-and-real-files)
- [Golden digests of the dashboard](#golden-digests-of-the-dashboard)
- [Tests that need a step from you](#tests-that-need-a-step-from-you)
- [What each test file covers](#what-each-test-file-covers)

## The checks on GitHub

`.github/workflows/ci.yml` runs on every push to `main` and on every pull request, whatever its base branch. The rules on `main` require two checks by these exact names, so never rename them:

- **`Lint (ruff)`** runs `ruff check kalshi_betting/` on Python 3.11.
- **`Test (pytest)`** passes when every test job the size gate asked for passed: all four parts of the suite, the document tests, or both.

Run both by hand first:

```bash
python3 -m pytest tests/
python3 -m ruff check kalshi_betting/
```

| Job | Name on GitHub | What it does |
|---|---|---|
| `gate` | Size gate | Decides whether the suite (`run_ci`) and the document tests (`run_docs`) run |
| `lint` | Lint (ruff) | Lint |
| `docs-test` | Test the documents | Runs `tests/test_*_docs.py` when the pull request edits a document |
| `test-part` | Test part N of 4 | Runs a quarter of the suite |
| `test` | Test (pytest) | Checks the results of the other test jobs |

**The `test` job must keep `always()`.** GitHub counts a skipped required check as passed, so without it a failed part would skip this check and let the change merge. If the gate itself breaks, `test` runs and fails.

**A green pull request may be untested.** GitHub counts a skipped required check as passed.

- **`Test (pytest)` is skipped** only when the gate asks for neither the suite nor the document tests. That is a pull request that edits no document and is one of the three cases below.
- **`Lint (ruff)` is skipped** whenever the gate does not ask for the suite.
- **A clean merge of `main` hides an earlier failure.** When it is the newest commit, the suite is not run, even if the push before it failed or was never tested. Look at the last tested commit before you merge.
- **Run the tests by hand for a small change.** After the merge, the push to `main` runs everything.

## Which pull requests are tested

A push to `main` always runs everything. On a pull request the gate skips lint and the suite in three cases. Markdown and README files count toward none of them.

- **It is small:** at most one file and at most 50 changed lines.
- **It changes only documents or the workflows** `ci.yml` and `claude-code-review.yml`.
- **Its newest commit is a clean merge of `main`.** The gate repeats the merge and compares the result. A merge in which someone fixed a conflict is tested.

A pull request that edits a document always runs the document tests, however small it is.

`tests/test_ci_parts.py::TestWhatAPullRequestRuns` runs the gate's script and the required check's script under bash.

## The four test parts

The suite took about 32 minutes on one machine, so CI runs it on four at once. Each part runs `python3 -m pytest tests/ -v -p tests.ci_parts --part N/4 --part-report part-N.json`. A run without `--part` is the whole suite.

- **How it is split:** `tests/ci_parts.py` splits by test class, because a class can share one slow setup. The slowest class goes first, into the part with the least work. Every part collects the whole suite and works out the same split.
- **How nothing is lost:** each part writes a record of the tests it ran. The `test` job runs `python3 -m tests.ci_parts check part-reports --parts 4`, which fails unless each test ran in exactly one part.
- **Times:** `tests/ci_test_seconds.json` holds how long each slow class takes. A missing or old time never loses a test, but it makes the parts uneven: with old times one part took 47 minutes and another 19. Record them again after adding a slow test file.
- **To change the number of parts,** change the matrix list in `ci.yml` and every `4` beside it. `tests/test_ci_parts.py` checks that they agree.
- **Decision: no choosing of tests by changed file.** By imports alone, most commits to the bot's code would still need at least 71% of the test time, and imports miss the tests that read source files and documents as text.

When the parts drift apart, rewrite the times from a finished run:

```bash
gh run view <id> --log > ci.log
python3 -m tests.ci_parts timings ci.log
```

## Tests that read the documents

An edit to a document or a comment can fail the suite. `tests/claude_docs.py` reads the root `CLAUDE.md` and every file under `docs/claude/` as one text, so a paragraph can move between those files without failing a test.

| Test | What it reads |
|---|---|
| `tests/test_claude_docs.py` | Root `CLAUDE.md`: under 200 lines and at most 40,000 bytes, an index that names every notes file, and no notes file loaded with every request. README, `CLAUDE.md` and every page under `docs/`: `##` sections with no level skipped, no line over 1,500 characters outside code, and links that work |
| `tests/test_rebalance_docs.py` | The first-run order for rebalancing, in the notes and in the guide's "Turn on live rebalancing": its log words and settings count |
| `tests/test_backtest_docs.py` | The list of flags `--dashboard-only` refuses, in three documents, and the "You changed / What is trained again" table in the backtest guide |
| `tests/test_v2_probe.py` | The probe's own header, help and closing line |

**Name such a test for the documents.** CI's document job runs only files named `tests/test_*_docs.py`. A test that reads a Markdown file under another name would not run on a pull request that edits only documents, and `main` would fail right after the merge. Put it in a file with such a name. `TestDocumentTestsAreNamedForIt` in `tests/test_ci_parts.py` fails when another test file reads one through `tests/claude_docs.py`, or holds the name of the `docs` folder, a path into it, `README.md` or `CLAUDE.md` as a string.

## Claude on GitHub

- **`.github/workflows/claude-code-review.yml`** reviews a pull request that changes more than one file or more than 50 lines. Unlike the gate in `ci.yml`, it counts Markdown. It ignores a pull request that changes only the two workflow files.
- **`.github/workflows/claude.yml`** runs Claude on any comment, review or issue that mentions `` `@claude` ``. The action does not tell Claude which file and lines an inline comment is on. So a step before it, `Note where the inline comments are`, writes them to `.git/claude-review-comments.md`, and Claude is told to read that note first.
- **That step must never run anything from a comment.** The repository is public, and the step runs before the action checks who commented. It only reads comments with `jq`.
- **A change to `claude.yml` can only be tried once it is merged,** because the action checks the workflow against `main`.

## Packaging

`pyproject.toml` holds all of it. `pip install -e ".[dev]"` installs what CI needs.

- **Python:** 3.11 or later. CI runs 3.11.
- **Kalshi SDK:** pinned at `kalshi-python-sync==3.2.0`. Do NOT bump it to 3.13.0. That version needs Python 3.13, so the install fails on 3.11 and breaks CI.
- **Package discovery is explicit:** `[tool.setuptools.packages.find]` includes only `kalshi_betting*`. Never remove the table or widen its pattern. Without it, setuptools also takes `backtest_cache/` for a package, and the install fails on every machine that has run a backtest, while CI's fresh checkout never shows it. `tests/test_packaging.py` pins it.
- **Model libraries:** `scikit-learn>=1.7`, because the neural network hands it each hour's weight and an older one cannot take that, and XGBoost 2.1 or later: `xgboost` everywhere but Linux, and the smaller `xgboost-cpu` on Linux, where CI runs. Both give the same `xgboost` module.
- **Optional `perf` extra:** `pip install -e ".[dev,perf]"` adds `orjson`, which reads settled markets faster. It is never required, and the cache files are the same with or without it.

## How the tests stay away from real money and real files

Every test runs offline against `MagicMock` clients. Never add a test that calls the real Kalshi API. `tests/conftest.py` has twenty-five fixtures that run by themselves for every test:

| What they protect | Fixtures |
|---|---|
| Kalshi's event, market and trade reads | `_offline_event_reads_for_the_session`, `_offline_market_details_for_the_session`, `_isolate_market_details` |
| Event titles and the series listing in the cache (DR-51) | `_isolate_event_title_accumulator` |
| The Treasury rates | `_isolate_treasury_rates` |
| The saved live defaults | `_isolate_live_defaults_for_the_session`, `_isolate_live_defaults` |
| `k_table.json` and `k_by_days.json` | `_isolate_k_table_file`, `_isolate_k_by_days_file` |
| The live-run, scheduler and backtest locks, and `live_runs/` | `_isolate_live_runs` |
| The live dashboard's files and the trade log | `_isolate_live_dashboard` |
| The hourly data pull: held off, with its own lock and log | `_isolate_data_pull` |
| The pair database | `_isolate_pair_data_for_the_session`, `_isolate_pair_data` |
| `backtest_cache/` and its candles | `_isolate_cache_folders_for_the_session`, `_isolate_cache_folders` |
| `models/` and the training log | `_isolate_models_dir_for_the_session`, `_isolate_models_dir` |
| One test's order state from the next | `_fresh_order_write_pacer`, `_fresh_v2_mapping_disproof_state` |
| The Mac's sleep setting | `_no_keep_awake_process` |
| Older figures from newer backtest rules | `_stale_quote_check_off_for_the_session`, `_volume_cap_off_for_the_session`, `_skip_closing_off_for_the_session` |
| A live run's log from the memory WARNING | `_peak_memory_warning_off_for_the_session` |

- **Why some come in pairs:** a class's shared setup runs before a single test's fixtures. The session fixture covers that setup, and the per-test one gives each test its own folder.
- **Rules that are switched off:** a test of the stale-quote check, the volume cap, "Skip if closing within" or the memory warning turns it on itself.
- **To undo a fixture in one test,** patch the same name with the test's own `monkeypatch`: the later patch wins. Each fixture's docstring says what it replaces. For the event reads, patch the replaced reader itself (`historical._fetch_event_fee_override` or `_fetch_event_facts`). Patching `historical._historical_get` alone changes nothing, because the stand-in never calls it.
- **Patch the name where it is read.** Some modules copy a constant when they load, so patching `config` changes nothing there. See [Which name to patch in a test](key-patterns/code-rules.md#which-name-to-patch-in-a-test).
- **Stop the clock in a live-run test** that has "Skip if closing within" on (`_Clock` in `tests/test_main.py`). The recorded markets close on fixed dates, so the test would start to fail as they near.
- **A class's shared setup that needs saved defaults** points `config.LIVE_DEFAULTS_FILE` at a folder of its own, never the session's.
- **A test that runs `main.main()` saves live defaults first,** with the `saved_live_defaults` fixture or `save_config_live_defaults()`. Without them the run exits 2.
- **`pre_toggle_defaults`** pins the live settings at the fixed values that older figures were worked out under. A test module must not bind a live setting by value (`tests/test_config.py::TestPreToggleDefaults`).
- **Other helpers:** `make_k_table`, `make_k_by_days`, `make_model_pin` and `pair_data_db` build a valid table, a K by days set, a model pin and a small pair database.
- **A page built with per-category k writes a file.** A test that builds one must point `dashboard.PROJECT_ROOT` at a temporary folder, or it writes `k_table.json` into the checkout.

## Golden digests of the dashboard

Two tests compare the backtest page with SHA-256 digests kept in `tests/fixtures/`, so an unintended change to the page fails.

| Test in `tests/test_dashboard.py` | Pins | Digests | Rendered by |
|---|---|---|---|
| `TestGoldenSections` | Seven sections of the page, nine digests | `dashboard_golden_main.json` | `tests/dashboard_golden.py` |
| `TestParkedChunks` | 20 whole pages and the files beside them | `dashboard_chunks_golden.json` | `tests/dashboard_chunks_golden.py` |

- **A skip is not a pass.** The digests hold only for the libraries they were captured with: plotly 6.9.0, pandas 3.0.3 and numpy 2.4.6, and for the 20 pages also Python 3.11.15, zlib 1.3.2 and orjson 3.11.9. When a digest differs under other versions the test skips and names both. `pyproject.toml` pins none of these exactly.
- **CI cannot fail the 20-page digests.** CI does not install `orjson`, so there a changed page only makes that test skip. After a change to the page, run the command below on a machine with the captured versions. `-rs` prints each skip reason.
- **`TestParkedChunks::test_parking_changes_no_byte` never skips.** It compares two builds in the same environment.
- **For an intended change to a few digests, amend by hand.** Compare the old and new output and check that only the intended part moved. Replace only those digests, and add to the file's `amended` notes what changed and each previous digest. Leave `source_sha` and the other digests alone.
- **A whole re-capture drops the `amended` notes.** Do it only when the reference commit or the libraries change.
- **Never capture from the code under test.** A digest of a page against itself proves nothing. The commands for both ways are in the docstrings of the two modules in the last column.

```bash
python3 -m pytest tests/test_dashboard.py -k "TestGoldenSections or TestParkedChunks" -rs
```

## Tests that need a step from you

- **You changed the code that trains the models:** `tests/test_training_versions.py` fails and names the versions to raise, so that saved models are trained again. Raise them, then run `python3 -m tests.test_training_versions` to rewrite its record, `tests/training_code.json`. If the change cannot alter any model (a renamed variable, say), raise nothing and add `--same-models` to that command. Comments and docstrings do not count. See [After you change the training code](known-gotchas/pair-data-and-models.md#after-you-change-the-training-code), also for code that only some of the models run.
- **You changed the pair database's download filter:** `tests/test_potential_pairs.py::TestTheDownloadFilterName` compares a hash of its code. Set `_PINNED_FILTER_SHA256` in that file to the hash the failure prints. If the filter could now keep a market it used to drop, also give `config.PAIR_DATA_PREFILTER_TAG` a new name and copy it to `_PINNED_FILTER_TAG`. Otherwise the old saved list is used without those markets. With a new name the next backtest builds the list again, which took about 33 minutes once.
- **You run Python 3.12 or later:** `test_dashboard.py::TestKhatBreakdown::test_the_all_group_is_the_pooled_row_exactly` fails there, probably because those versions add decimals more exactly. It passes on 3.11.
- **You run in a sandbox:** tests that open a local port skip when the port is refused. The one worker-process test in `tests/test_eda.py` falls back to a single process and passes without testing the workers. Run both outside the sandbox.
- **You have neither `node` nor macOS's `jsc`:** the tests of the pages' scripts (`tests/js/`) skip.

## What each test file covers

### Live trading

| File | Covers |
|---|---|
| `test_auth.py` | Building the client, reading the balance on each shard, and no hidden resend of an order |
| `test_config.py` | Fees, the forecast, the live settings, the saved defaults file, the tables of k and the shipped values |
| `test_http.py` | Which failed reads are tried again, how a signed request is built, and how a failed request is described |
| `test_main.py` | Whole dev and production runs on made-up Kalshi replies, the flags, the exit codes and the run lock |
| `test_scanner.py` | Titles, deadlines, ladders, pair finding, order books and held pairs |
| `test_strategy.py` | Sizing, choosing pairs, and that live and backtest share one definition of each shared rule |
| `test_trader.py` | Order bodies, limits, unwinds, unclear outcomes, transfers and the order pacer |
| `test_seller.py` | Which positions are sold, trimmed or added to, and that the backtest decides the same |
| `test_reporter.py` | The trade log, its file lock and the run result file |
| `test_run_lock.py` | One real-money run at a time on a machine |
| `test_scheduler.py` | Run times, missed runs, stops, exit codes and the clock check |
| `test_k_by_days_live.py` | K by days in live runs |
| `test_model_live.py` | Loading a pinned model file, every refusal, and scoring a live pair |
| `test_v2_probe.py` | The real-money probe, without sending an order |

### Dashboard servers

| File | Covers |
|---|---|
| `test_defaults_server.py` | The trading, confirmation, scheduler and run pages, saving, and starting runs |
| `test_live_dashboard.py` | The tab page, what it refuses, its script, and that it stays read-only |
| `test_live_portfolio.py` | The Portfolio tab's figures from made-up fills and payouts |
| `test_launcher.py` | `start_dashboard.sh` |

### Backtest

| File | Covers |
|---|---|
| `test_backtest.py` | The command line, the order of a run, and rebuilding from the saved run |
| `test_backtester.py` | The simulation: pairs, entries, sizing, sales, trims and every menu's runs |
| `test_historical.py` | Downloading and caching settled markets, candles and events |
| `test_market_details.py` | Saved market details and trades, their checks, and scheduled closes |
| `test_depth_model.py` | The modeled order book and its snapshots |
| `test_treasury.py` | Treasury bill yields |
| `test_k_by_days.py` | Measuring K by days, and the backtest's use of it |
| `test_parallel.py` | Worker processes that crash, hang or are killed |
| `test_view_workers.py` | The same page, byte for byte, with and without workers |
| `test_resume.py` | Finished parts kept from a stopped page build |
| `test_step_log.py` | The `Step:` log lines and keeping the Mac awake |
| `test_memory_use.py` | The peak-memory log lines |
| `test_data_pull.py` | The hourly data pull, and that it cannot trade or delay a live run |

### Report pages

| File | Covers |
|---|---|
| `test_dashboard.py` | The backtest page, its menus, script, files and digests |
| `test_eda.py` | The Data page |
| `test_pair_page.py` | The Pairs page |
| `test_model_page.py` | The Models page |
| `test_glossary.py` | The pages' Terms sections |
| `test_input_definitions.py` | The short definition and formula of each input column on the Models page |

### Pair database and models

| File | Covers |
|---|---|
| `test_pair_db.py` | The pair database's tables, its writer and its read-only reader |
| `test_pair_features.py` | Each column's name, meaning and value, and that none reads a later hour |
| `test_potential_pairs.py` | The list of every potential pair and single contract, their downloads, and the download filter |
| `test_event_types.py` | The kind of event a title is about, and who decides it |
| `test_model_lab.py` | Training month by month, with every training change off |
| `test_model_changes.py` | Each training change switched on, and the events held back to pick settings on |
| `test_model_tuning.py` | How training picks a model's settings: what each choice learns from, how it is scored and picked, what is kept and where, and when a later run picks again |
| `test_model_wrappers.py` | The parts of a model that the libraries do not have |
| `test_input_effects.py` | What each input column does to a model's forecast, on made-up rows and in a training run |
| `test_contract_models.py` | The single-contract models: which contracts teach a month, their event groups and columns, what they forecast and what is kept, and that the pair models are the same with and without them |
| `test_model_average.py` | The average of the four pair models |
| `test_model_yardstick.py` | Scoring every model against Kalshi's own price |
| `test_model_results.py` | The layout of the results the Models page reads |
| `test_training_versions.py` | That a change to training code trains the models again |
| `test_new_models.py` | `--new-models-only`: its checks and its new results |
| `test_new_models_update.py` | The same command: its pages, and a stop at each step |
| `test_new_models_refusals.py` | The same command: every refusal |
| `test_model_weight_test.py` | `scripts/model_weight_test.py` |
| `test_model_accuracy_test.py` | `scripts/model_accuracy_test.py` |

### The project itself

| File | Covers |
|---|---|
| `test_ci_parts.py` | The size gate, the four parts and the names of the document tests |
| `test_claude_docs.py` | The size and index of `CLAUDE.md` |
| `test_rebalance_docs.py` | The written steps for turning on rebalancing |
| `test_backtest_docs.py` | The documents' lists of backtest flags and of training settings |
| `test_packaging.py` | Package discovery and the model libraries |

### Shared test data

- **Made-up databases and results:** `pair_data_fixture.py` (four pairs), `model_lab_fixture.py` (enough to train on), `model_results_fixture.py` (the Models page's input) and `new_models_fixture.py` (one small full backtest of five months; each month more makes every test that trains slower, so its tests take their dates from its `START`).
- **`tests/fixtures/kalshi_payloads/`** holds saved Kalshi replies, from its live and its archived listings, and `scheduled_closes_sample.json` a sample of saved close times.
