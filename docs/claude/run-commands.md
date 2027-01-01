# Run commands

Every command of the project with its flags, defaults, refusals and log lines, for whoever changes the code. For the steps to follow when you run the bot, read the guide: [live trading](../guide/live-trading.md), [backtest](../guide/backtest.md), [scheduler](../guide/scheduler.md) and [setup](../guide/setup.md).

Run every command from the repo root. In each command line below, square brackets mark what may be left out.

## In this file

- [Setup, tests and lint](#setup-tests-and-lint)
- [Live runs](#live-runs)
- [Live settings for one run](#live-settings-for-one-run)
- [What rebalancing, selling and skipping log](#what-rebalancing-selling-and-skipping-log)
- [Backtest](#backtest)
- [Backtest flags that shape the run](#backtest-flags-that-shape-the-run)
- [Backtest flags that leave out part of the page](#backtest-flags-that-leave-out-part-of-the-page)
- [Pair database and models in a backtest](#pair-database-and-models-in-a-backtest)
- [Rebuilding the pages without a backtest](#rebuilding-the-pages-without-a-backtest)
- [Training and testing the models](#training-and-testing-the-models)
- [Data page and saved market data](#data-page-and-saved-market-data)
- [Scheduler and hourly data pull](#scheduler-and-hourly-data-pull)
- [Dashboard and its two servers](#dashboard-and-its-two-servers)
- [V2 order probe](#v2-order-probe)

## Setup, tests and lint

```bash
pip install -e ".[dev]"                     # once; Python 3.11 or later
pip install -e ".[dev,perf]"                # the same, with a faster JSON reader for backtests
python3 -m pytest tests/                    # the whole suite, offline
python3 -m ruff check kalshi_betting/       # lint
```

What the tests cover and how CI runs them is in [CI and packaging](ci-and-packaging.md).

## Live runs

```bash
python3 -m kalshi_betting.main --mode dev --sandbox-balance 1000   # sandbox, made-up $1,000 balance
python3 -m kalshi_betting.main --mode prod --dry-run               # production, no orders
python3 -m kalshi_betting.main --mode prod                         # production, REAL MONEY
```

The step-by-step is in [Run the bot by hand](../guide/live-trading.md#run-the-bot-by-hand). The parser is `main._build_parser`.

| Flag | Default | Notes |
|---|---|---|
| `--mode dev` or `prod` | `dev` | `dev` never sends an order |
| `--dry-run` | off | Production only. In dev it does nothing and logs a WARNING |
| `--sandbox-balance DOLLARS` | 1000 | Dev only. In production it does nothing and logs a WARNING |
| `--max-horizon-days DAYS` | none | Both modes. Below 1 exits 2 |
| `--result-file PATH` | none | Production only. In dev it exits 2 |

### Where the settings come from

- **Every live run trades the saved live defaults** (`live_defaults.json` in the repo root), dev runs and scheduled runs included. With no file, or a refused one, it exits 2 before it logs or requests anything (`main._resolve_live_settings`). It never falls back to config.py's toggles.
- **A refused file names the setting it cannot read,** for example one an older version saved. Edit the file, or delete it and save new defaults through the defaults server, which never saves over a file it refuses.
- **How to save them** is in [Save the live defaults](../guide/live-trading.md#save-the-live-defaults-do-this-first-after-upgrading). The decision behind the starting values is in [the live defaults notes](key-patterns/live-defaults-and-dashboard.md).

### What stops a live run before it starts

- **Exit 2, before any log line or request** (TS-20: flags are checked before logging starts, so a refused command leaves no empty run in the log): a wrong flag or value, no usable saved defaults, `config.ORDER_API_VERSION` set to anything but `"v2"`, or a pinned model file that fails its checks (`the model file cannot be used: …`).
- **Exit 50, before it contacts Kalshi:** another run that sends orders, or the V2 probe, holds the machine-wide lock `~/.kalshi_betting/live_run.lock` (`run_lock.acquire`). A lock file that cannot be opened is exit 1, never 50. Dry runs and dev runs take no lock.
- **The other exit codes** are in [What the exit codes mean](../guide/live-trading.md#what-the-exit-codes-mean).

### Sleep, memory and the log

- **Log:** `kalshi_arb.log` in the repo root (5 MB, three old copies kept) and the terminal.
- **Sleep:** once a run that sends orders holds the lock, it keeps the Mac from idling to sleep with `config.KEEP_AWAKE_COMMAND` (`caffeinate -i`, tied to the run's process). It logs `Keeping the Mac from idling to sleep while this run lasts`. A WARNING says when caffeinate could not start or ended first. A closed lid, the Apple menu, low battery or a background wake that ends can still pause the run until the next wake.
- **Memory:** every live run logs the most memory it has held so far (`memory_use.log_peak_rss`): `Peak RSS after the market fetch: N MiB (R markets read, K kept)`, `Peak RSS after pair finding: …` and, however it ends, `Peak RSS at the end of the run: N MiB (exit C)` or `(stopped by an error)`.
- **The memory warning:** the last line is a WARNING at or above `config.LIVE_PEAK_RSS_WARN_MIB` (1024 MiB, half of a 2 GB host; `None` turns it off). No memory line can change the exit code. Compare the end line with the market counts over time to see memory grow with Kalshi's market count.
- **Scheduled runs:** their memory lines are not copied into `kalshi_scheduler.log`, which keeps a run's error output only when it fails or times out.

### Limiting how far out markets close

`--max-horizon-days 14` looks only at markets that close within 14 days of now. Below the run's "Skip if closing within" days no market passes both rules, and at exactly that many almost none does. The run then logs one WARNING and goes on, buying nothing or next to nothing. In production the warning adds that sales and trims are not held back.

### Result file

`--result-file PATH` writes what the run did as JSON: the exit code, the line it stopped or finished on, the balances, whether it began sending orders, each pair's outcome, its warnings and any error.

- **An older file at the path is removed** once the flags are read. The new one is written however the run ends once logging is set up, before the lock is released.
- **Read the exit code first.** A usage error or a kill signal writes no file, and a mistyped flag can leave the older one in place.
- **It holds balances and trades.** Write it outside the checkout. `run_result.json` is in `.gitignore` as well.
- **Every field** is listed in [Run result file](../guide/live-trading.md#run-result-file).

## Live settings for one run

Each flag here overrides one saved setting for that run only, in dev or production. A setting no flag gives keeps its saved value. The scheduler passes none of them. What each setting does is in [The eighteen settings](../guide/live-trading.md#the-eighteen-settings), and [Flags for one run](../guide/live-trading.md#flags-for-one-run) has more examples.

| Setting (`config.LiveSettings`) | Set it | Turn it off |
|---|---|---|
| `tier_floors` | `--tier-floors` | `--no-tier-floors` |
| `spread_band` | `--spread-min X`, `--spread-max Y`, each 0 to 1 | |
| `interval_discount` (k) | `--interval-discount K`, above 0, at most 1 | |
| `size_cap` | `--size-cap PCT`, a multiple of 5; 100 is no cap | |
| `exclude_categories` | `--exclude-category NAME`, repeatable | `--no-exclude-category` |
| `exclude_tags` | `--exclude-tag NAME`, repeatable | `--no-exclude-tag` |
| `rebalance` | `--rebalance` | `--no-rebalance` |
| `min_price_move` | `--min-price-move CENTS`, a multiple of 5 from 5 to 100 | `--no-min-price-move` |
| `rebalance_min_days_to_maturity` | `--rebalance-min-days-to-maturity N`: 0, 1 or 7 | `--no-rebalance-min-days-to-maturity` |
| `rebalance_wait_days` | `--rebalance-wait-days N`: 1, 2, 3 or 7 | none |
| `sell_at` | `--sell-at PCT`, 1 to 100 | `--no-sell` |
| `sell_min_days` | `--sell-min-days N`, 1 or more | `--no-sell-min-days` |
| `buy_min_days_to_close` | `--buy-min-days-to-close N`: 0, 3, 7 or 14 | `--no-buy-min-days-to-close` |
| `pair_choice` | `--pair-choice widest` or `expected` | |
| `k_by_days` | `--k-by-days JSON` | `--no-k-by-days` |
| `category_k` | `--category-k JSON` | `--no-category-k` |
| `model` | `--model JSON` | `--no-model` |
| `model_rules` | `--model-rules all_pairs` or `my_rules` | |

```bash
# Rebalance after a 10-cent move, 2 days after the last trade, not within 7 days of maturity
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance --min-price-move 10 --rebalance-wait-days 2 --rebalance-min-days-to-maturity 7
# Sell at 80% of the potential profit while 7 or more days remain
python3 -m kalshi_betting.main --mode prod --dry-run --sell-at 80 --sell-min-days 7
# Every category but Politics, and of Sports every tag but Hockey
python3 -m kalshi_betting.main --mode prod --dry-run --exclude-category Politics --exclude-tag "Sports · Hockey"
# One fixed rule whatever is saved: all eighteen settings given (--no-model also resets Model rules)
python3 -m kalshi_betting.main --mode prod --dry-run --no-tier-floors --spread-min 0 --spread-max 0.5 --interval-discount 0.8 --size-cap 10 --no-rebalance --rebalance-wait-days 7 --no-sell --no-buy-min-days-to-close --no-exclude-category --no-exclude-tag --pair-choice widest --no-k-by-days --no-category-k --no-model
```

### Rules for these flags

- **Clearing flags that go further:** `--no-rebalance` also clears the minimum price movement and "Rebalance until", but keeps the wait. `--no-sell` also clears the minimum of days. `--no-model` also sets Model rules back to `all_pairs`.
- **`--no-model` keeps the values model mode had set.** After a model saved at `all_pairs`, the run trades the saved k with no tier floors, no spread limit and no "Skip if closing within", unless you give those flags too.
- **Settings that need another one,** saved or given, or the run exits 2: the minimum price movement and "Rebalance until" need rebalancing, `--sell-min-days` needs a sell level, `my_rules` needs a model.
- **Left out of the saved file:** `buy_min_days_to_close` and `rebalance_wait_days` read as 7 days, not as off. `pair_choice` reads as `widest` and `model_rules` as `all_pairs`. `rebalance`, the sell settings, `k_by_days`, `category_k` and `model` read as off.
- **A list of exclusions replaces the saved list** of its kind for that run. A saved excluded category trades again unless you repeat it.
- **A plain tag is excluded under every category;** a tag written `"Category · Tag"` only in that category. While anything is excluded, a pair whose series Kalshi's `/series` listing lacks is not traded, and one WARNING says so. See [Excluded categories and tags](../guide/live-trading.md#excluded-categories-and-tags).
- **With Rebalance on, a higher k or a lower size cap also sells,** because held pairs then exceed their smaller Kelly size. A shorter wait after a trade can sell them sooner. A real-money run whose own flags do this logs a WARNING (`config.rebalance_change_warnings`).
- **Retired flags exit 2 and name what replaced them:** `--category`, `--any-category`, `--tag`, `--any-tag` and `--same-title-size-cap`. The last one from a dashboard run means its server runs older code: restart it.
- **Unclear flags exit 2:** `--no-category` (it could mean `--no-exclude-category` or `--no-category-k`) and any shortened flag that matches two. Spell flags in full.

### K by days, per-category k and model mode

Each takes one quoted JSON argument, sets a pair's k its own way and leaves the run's k unused. No two of them can be on together. The run exits 2 and names every setting that differs from what the choice needs.

- **`--k-by-days JSON`** takes the text of `k_by_days.json`, which a full backtest writes (`config.k_by_days_text`, at most `config.K_BY_DAYS_MAX_BYTES`, 32,768 bytes). It needs `--pair-choice expected` and the tier floors, spread band, "Skip if closing within" and exclusions the values were measured with. See [pair choice and K by days](known-gotchas/pair-choice-and-k-by-days.md).
- **`--category-k JSON`** takes the text of `k_table.json` (`config.k_table_text`, at most `config.K_TABLE_MAX_BYTES`, 32,768 bytes). It needs the nine settings `config.CATEGORY_K_FIXED_TOGGLES` holds: tier floors off, spread band 0 to 1, no category and no tag excluded, no minimum price movement, no sell level, no minimum of days, "Skip if closing within" off and K by days off. With no category listing the run buys, adds to and trims nothing. See [per-category k](known-gotchas/per-category-k.md) (DR-81).
- **No live run reads `k_table.json` or `k_by_days.json` by itself.** A table reaches a live run only through its flag or the saved defaults.
- **`--model JSON`** takes a model pin, `{"kind": …, "file": …, "digest": …}`, as `model_lab --show-pins` prints it. It first sets what model mode holds (`config.model_fixed_toggles`): tier floors off, spread band 0 to 1, no sell level, no minimum of days, "Skip if closing within" off, per-category k off and K by days off. Another flag that gives one of these a different value exits 2. With Model rules `my_rules`, saved or given, the spread band and "Skip if closing within" are left as they are. See Model mode (DR-82) in [pair data and models](known-gotchas/pair-data-and-models.md).
- **Model mode trades real money** in a production run without `--dry-run`, and in every scheduled run while it is saved. The run loads and checks the model file before any request, then logs one line per pair it scores and a summary.
- **`--model-rules my_rules`** keeps the run's own spread band and "Skip if closing within", so the model buys only pairs inside both. `all_pairs` lifts them. A model saved at `all_pairs` was saved with neither limit, so `my_rules` for one run leaves nothing out, and warns, unless you also give `--spread-min`, `--spread-max` and `--buy-min-days-to-close`.

### Log lines about the settings

- `Live defaults: …` names the saved file and what it was saved from.
- `Live settings: …` names all eighteen settings and marks each one a flag moved with `(default: X)`. For example `rebalance until 7 days before maturity`, `wait after a trade 2 days`, `skip if closing within 14 days`, or `per-category k on (table <digest>, N categories, k <lowest>-<highest>)` beside `k 0.8 (unused: per-category k on)`.
- WARNING `This PRODUCTION run overrides the saved live defaults …` when a run that sends orders has any setting moved.
- `No qualifying pairs found (…)` ends a run with nothing to buy. It names the spread rule, the filter and "Skip if closing within", and a missing category listing.

## What rebalancing, selling and skipping log

These are the lines to read in a dry run before a setting is saved. Before you save a sell level or turn rebalancing on, run the [V2 probe](#v2-order-probe)'s `yes-close` step and see it PASS: from then on every live run, scheduled ones included, sells before it buys. Follow the first-run order in [Turn on live selling](../guide/live-trading.md#turn-on-live-selling) and [Turn on live rebalancing](../guide/live-trading.md#turn-on-live-rebalancing). The rules themselves are in [selling and rebalancing](key-patterns/selling-and-rebalancing.md).

### Lines of a run that rebalances

- **`Sizing on portfolio value $X = cash $Y + open positions $Z`** must show the open positions, with no WARNING that refuses them. Otherwise the run adds to no held pair and trims nothing.
- **`Held pair to add to: …`** gives each pair's cost, the fees in it and its worth at today's prices.
- **`Add-on check: … -> may add`** or `Not adding to …: <reason>` is logged for each held pair, then `Held pairs that may be added to this run: N of M`. A trade that adds to one is marked `adds to N held`.
- **`Resting orders on the account: N`** comes before the fills are read. The run trims nothing while an order rests on the account, because Kalshi holds that order's cash outside both the balance and the positions' value.
- **`Fills read: N on M market(s), <oldest day> to <newest day> (UTC)`** shows how far back Kalshi's list of the account's fills reaches. The run trims nothing and adds to no held pair when the list is empty, unreadable, or starts inside the wait after a trade. The log then says `Not adding to held pairs this run: …`. A pair with no fill listed counts as last traded on the list's oldest day.
- **With a minimum price movement** the run also reads Kalshi's archive of older fills when a held market has none in the list (`scanner.add_archived_fills`). A pair with no fill in either is left alone, since its price at its last trade is not known. Its check line also reads `price $0.74 then, $0.87 now (+13c, minimum 10c)`: the asks of the sides held, added. A fall counts as much as a rise.
- **`Kelly trim sizes on $X = cash $Y + open positions $Z (Kalshi's value $A; $B at this run's bids)`** shows that a trim is sized on the larger of the two values.
- **`Kelly trim check: … -> sell N`** (or `-> keep`), or `Not trimming …: <reason>`, is logged for each pair, then `Pairs to trim this run: N of M` and, when one was looked at, `Lone legs to trim this run (partner paid out): N of M`.
- **With "Rebalance until"** a pair too near its end is left alone before any book or fill is read for it: `its later market closes in 5 day(s), and rebalancing stops 7 day(s) before maturity`.
- **"Wait after a trade"** counts whole calendar days on the bot's own clock since the last fill on the pair's markets, a fill by hand included. It has no off, and changes nothing while rebalancing is off.

### Lines of a run that sells

- **`Take-profit check (sell at 80%): …`** is logged for each held position. It ends `-> sell`, or `-> keep` with the share of the profit reached at each check read, up to the first one below the level.
- **`Positions to sell this run: N of M`** follows.
- **A dry run logs `[DRY RUN] Would sell …`** for each sale or trim. When something would sell it also logs `Dry run: sizing as if the sales filled — cash $X (+$Y)`. The purchases are then sized on that cash, and the markets sold stay out of them.

### Lines of a run that skips markets closing soon

- **`Skip if closing within 14 days: kept X of Y markets closing on or after <time> (Z with no readable close)`** is logged by dev and production runs. Days are 24-hour spans from the moment the markets are read. The setting holds back purchases and add-ons, never a sale or a trim.
- **WARNING `Left out Z market(s) because their close time could not be read`** follows when Z is above 0.
- **`Not adding to N held pair(s) and M lone leg(s) this run: …`** names the add-ons it held back.

## Backtest

```bash
python3 -m kalshi_betting.backtest                                             # from 2024-01-01, from the account's value now
python3 -m kalshi_betting.backtest --start-date 2024-01-01 --balance 10000     # from a made-up $10,000
```

The steps, the settings and the page are explained in [the backtest guide](../guide/backtest.md). The parser is `backtest._build_parser`.

- **One backtest command per checkout.** Every `kalshi_betting.backtest` command, a rebuild included, holds `config.BACKTEST_LOCK_FILE` from start to end. A second one exits 2 at once and names the first.
- **Order of a full run:** check the flags; build the Kalshi clients; read the starting balance; fit the depth model; read the series listing and the fee multipliers; rebuild the pair database; train the models in a separate process; run the simulations; save `backtest_sweep.pkl.gz`; then build the Backtest, Data, Pairs and Models pages in that order.
- **Fills:** trades are sized over a modeled order book, and the `Backtest config:` log line ends `fills=walked book (…)`. With no usable depth snapshot every trade fills at the top of the book in any size, the line ends `fills=top of book (no usable depth snapshot)`, and the page shows a red line.
- **Both rankings:** whatever `--rank-by` says, a full run also replays the saved live settings under both rankings. It measures K by days and writes `k_by_days.json`.
- **Log:** only `kalshi_backtest.log` (20 MB, three old copies kept). As each step ends, a `Step:` line gives its time, the main process's peak memory and the free disk space. Under `config.BACKTEST_MIN_FREE_DISK_GB` (50 GB) free, a WARNING says so at the start.
- **Sleep:** the run keeps the Mac awake with `caffeinate -ims` (`keep_awake.keep_mac_awake`). A closed lid still puts it to sleep.
- **A failed pair database, training or page never fails the run.** Each is one WARNING, and the exit code and the pages already built stay as they were.

## Backtest flags that shape the run

They apply to that backtest only. Live runs read the saved live defaults, or their own flags.

| Flag | Default |
|---|---|
| `--start-date YYYY-MM-DD` | 2024-01-01 |
| `--balance DOLLARS` | the account's cash plus Kalshi's value of its open positions |
| `--no-cache` | off: saved downloads are used |
| `--latest-data` | off: the day's first market list is used again |
| `--max-horizon-days DAYS` | none |
| `--interval-discount K` | `config.TIME_SERIES_INTERVAL_PROB_DISCOUNT`, 0.80 |
| `--rank-by expected` or `win-profit` | `expected` (`config.RANK_BY_DEFAULT`) |
| `--no-sweep` | off: every k of the grid is simulated |
| `--spread-min X`, `--spread-max Y` | 0 and 1 (`config.BACKTEST_DEFAULT_SPREAD_BAND`) |
| `--no-band-sweep` | off: every spread band is simulated |
| `--same-event-ladders`, `--no-same-event-ladders` | on (`config.TIME_SERIES_SAME_EVENT_LADDERS`) |
| `--scheduled-close`, `--no-scheduled-close` | on (`config.BACKTEST_SCHEDULED_CLOSE`) |
| `--stale-quote-hours N`, `--no-stale-quote-check` | 24 hours (`config.BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS`) |
| `--max-volume-share PCT`, `--no-volume-cap` | 10% (`config.BACKTEST_MAX_VOLUME_SHARE`) |
| `--buy-min-days-to-close N`, `--no-buy-min-days-to-close` | 7 days (`config.BUY_MIN_DAYS_TO_CLOSE_DEFAULT`) |

- **`--balance`:** without it, a failed or empty account read exits 1. When only the positions' value cannot be read, the run starts from the cash alone and logs a WARNING. A balance under $50 is a WARNING too.
- **`--no-cache`:** puts the settled-market list together again and downloads the candles again, for the pair database as well (every contract in it, its one-minute prices too: 4 to 8 hours, an estimate). Finished day files are still used. Candles both steps need are downloaded twice, and the second download can leave a candle file narrower than the pair database wants. A later cached run then asks Kalshi once more and writes the wider file.
- **`--latest-data`:** brings today's market list, and the pair database's, up to this minute by downloading only what settled since. If that fails, the log says so and the list on hand is used. The new list replaces the saved one, which can stop another backtest that is still reading it. Not with `--no-cache` (exit 2).
- **`--max-horizon-days`:** enters only trades whose later market closes within that many days. At or below the "Skip if closing within" days it logs one WARNING and buys next to nothing.
- **`--rank-by`:** what a Monday's pairs are bought in order of: the expected return on the money at risk per 30 days, or what a win earns per 30 days.
- **`--no-sweep`:** the page's k menu then has one value. The check of k against settled pairs still runs.
- **`--no-band-sweep`:** also skips the runs with the tier floors off. The page then has no scenario explorer grid, one spread band, and a disabled Tier floors menu.
- **`--spread-min` and `--spread-max`:** the floor must be below the ceiling, or the command exits 2. A ceiling at or below a tier floor logs a WARNING naming the tier.
- **`--same-event-ladders`:** pairs two deadlines of one event (DR-73). It never reaches the live finder, which reads the constant when it is imported.
- **`--scheduled-close`:** uses the close a live run would have seen, where `backtest_cache/scheduled_closes/` taught the series a rule. A series with no rule keeps the close Kalshi recorded.
- **`--stale-quote-hours`:** an entry, a sale or a trim needs each of its markets to have traded, or moved its quote, within that long before it.
- **`--max-volume-share`:** caps a trade at that share of each market's contracts traded over the next day. It reads hours a live run cannot see, and only ever makes a trade smaller.
- **`--buy-min-days-to-close`:** 0, 3, 7 or 14 days before each market closes, judged on the scheduled close, else on the start (00:00 UTC) of the last day its wording names. It never reads the close Kalshi recorded. The log counts the Mondays it removed.

## Backtest flags that leave out part of the page

Most of the page's menus are simulated while the page is built, so leaving one out makes the build faster. A menu left out is disabled, or offers the run's own value alone. Without "Rebalance until" or the waits, the page leaves those settings on the Trading tab as they are.

| Flag | What it leaves out |
|---|---|
| `--no-cap-sweep` | Size caps other than the run's own |
| `--no-sell-sweep` | Sell and Min. days to maturity |
| `--no-rebalance-sweep` | Rebalance, Min. price movement, Rebalance until and Wait after a trade |
| `--no-move-sweep` | Min. price movement only |
| `--no-maturity-sweep` | Rebalance until only |
| `--no-wait-sweep` | Waits after a trade other than the run's own (7 days) |
| `--no-close-sweep` | Other "Skip if closing within" choices |
| `--no-weight-sweep` | Weightings other than Kelly (equal risk and maximum Sharpe) |
| `--no-category-k-sweep` | The per-category k table and its four runs |
| `--no-eda` | Building the Data page |
| `--no-pair-page` | Building the Pairs page |
| `--no-model-page` | Building the Models page |

- **`--no-sell-sweep` saves the most time.** The Sell menu alone took 1.4 to 4.6 hours on 365-day runs. Its results are files in `backtest_dashboard_files/` beside the page, and must be kept with it.
- **Daily checks of held pairs:** quotes hold a checkpoint each day while anything in the run rebalances: the Rebalance menu, the per-category k runs, the model replays, or the comparisons of pair rankings and K by days when the saved live defaults rebalance. They go back to weekly only with `--no-rebalance-sweep`, `--no-category-k-sweep` and `--no-models` together, and only when no usable saved live defaults have rebalancing on.
- **`--no-category-k-sweep`:** per-category k is simulated during the run, not while the page is built. It needs `config.CATEGORY_K_MIN_TABLE_CANDIDATES` (100) settled candidates before the last Monday. A full run with this flag also removes an earlier `k_table.json`. A rebuild never removes that file.
- **`--no-eda`:** the Data page's first build reads every cached day file and can take about 10 minutes. Later builds take seconds.

### Worker processes

`--workers N` sets how many processes simulate the Rebalance, "Skip if closing within" and Sell menus and the other weightings (equal risk and maximum Sharpe). The default is the smallest of the CPU count less 2, 8 (`config.WORKER_MAX`), and how many 1 GB workers fit in the memory left after 4 GB for the system and 3.5 GB for the main process. The log names the count and what limited it. The page is the same, byte for byte, at any count. With 1, everything runs in the main process. `--sell-workers` is the old name; give one or the other. More in [Worker processes](../guide/backtest.md#worker-processes).

## Pair database and models in a backtest

```bash
python3 -m kalshi_betting.backtest --no-pair-data                # keep the pair database as it is
python3 -m kalshi_betting.backtest --pair-data-only              # rebuild it and its page, then stop
python3 -m kalshi_betting.backtest --no-models                   # do not train or replay the models
sqlite3 -readonly pair_data.sqlite "SELECT count(*) FROM modelling WHERE buyable = 1"   # count the hourly rows the pair models may learn from
```

`pair_db.py`, `pair_page.py`, `model_page.py` and `new_models.py` have no command line of their own. The file, its rules and the models are described in [pair data and models](known-gotchas/pair-data-and-models.md).

- **Every full run rebuilds `pair_data.sqlite`** (`config.PAIR_DATA_FILE`) before it trains the models. The new file is written beside the old one and swapped in once complete. It always covers every market settled since `config.PAIR_DATA_START_DATE` (2024-01-01), whatever `--start-date` says.
- **A rebuild that fails leaves the old file** and logs one WARNING ending `the old database, if any, is unchanged`. It fails when no pair is found, when more than 5% of the pairs' markets got no candles, or one-minute prices are missing for more than 5% of the time those were open (`config.PAIR_DATA_MAX_FAILED_SHARE`; the contracts in no pair never count), when fewer than 90% of the old file's pairs would remain (`config.PAIR_DATA_MIN_KEPT_SHARE`), or on any other error. The backtest goes on.
- **The first rebuild downloads one-minute prices** for every contract, in a pair or not: about 287,000 requests, 4 to 8 hours (an estimate). The pairs' contracts come first, then the others, and the log's `one-minute price cache progress` lines count each lot's markets. Ctrl-C waits for the few markets being read, which can take some minutes, and loses nothing. Do it with the scheduler stopped (`--pair-data-only`): it uses much of the account's read allowance for a long time, and a live run never repeats the read that settles an unclear leg (`trader._position_count_once`).
- **Memory:** the rebuild shares the run's process, so the run's `Peak RSS` lines include it. Use `--no-pair-data` to measure the simulations alone. The models then train on the file already there.
- **`--pair-data-only`** reads no account and runs no backtest. It exits 0 when the database was written and 1 when it was not. It uses only `--no-cache`, `--latest-data` and `--no-pair-page`; any other run flag is checked for a valid value and then ignored. Not with `--no-pair-data` or `--dashboard-only` (exit 2).
- **Training** runs in its own process on whatever pair database is on disk, writes `models/` and logs to `kalshi_model_lab.log`. A missing database, a failed training, or another training writing the same folder is one WARNING, and the Models page lists the reason.
- **`--no-models`** logs `Models: not trained this run (--no-models)`, and the Models page says there are no results.

## Rebuilding the pages without a backtest

```bash
python3 -m kalshi_betting.backtest --dashboard-only                                         # every page, from the saved run
python3 -m kalshi_betting.backtest --dashboard-only --no-sell-sweep --no-rebalance-sweep    # quick check of a page change
python3 -m kalshi_betting.backtest --dashboard-only --no-resume                             # ignore a stopped build's finished parts
python3 -m kalshi_betting.backtest --new-models-only                                        # after a change to the models alone
```

- **What `--dashboard-only` reads:** the last full run's `backtest_sweep.pkl.gz`. It sends Kalshi nothing and trains nothing. It downloads the Treasury bill yields and the S&P 500 prices again. The menus are simulated again, so it takes as long as the run's own page step. See [Rebuilding the page without a backtest](../guide/backtest.md#rebuilding-the-page-without-a-backtest).
- **Refused with it:** the flags that shape a run (`--start-date`, `--balance`, `--no-cache`, `--latest-data`, `--max-horizon-days`, `--interval-discount`, `--no-sweep`, `--rank-by`, the ladder flags, `--spread-min`, `--spread-max`, `--no-band-sweep`, the scheduled-close, stale-quote, volume-cap and "Skip if closing within" flags, `--no-pair-data`, `--pair-data-only`, `--no-models` and `--new-models-only`) are refused with it (exit 2), because the saved run already has its own values.
- **Flags that still work:** `--workers`, `--no-resume`, the three page flags, and the other `--no-…-sweep` flags of the table above. Each of those drops its part from the saved run, and the page is the one a run with that flag would have built.
- **Exit codes:** a missing saved run exits 2. A damaged one, or one saved in an earlier format, exits 1: run the backtest again.
- **Changed simulator code exits 2.** The saved run remembers the code of `backtester`, `strategy`, `scanner`, `depth_model`, `historical` and the parts of config.py they read. After a change, the menus would come from the new code and the other figures from the old. `--accept-changed-simulator` builds the page anyway, with a WARNING naming the changed files. Without `--dashboard-only` that flag exits 2.
- **A build that stopped part way** (a crash, Ctrl-C, a restart) goes on from its finished parts, kept in `backtest_dashboard_files/.kept-…/` (`resume.py`). It starts again when the saved run, any module of the package, Python or a main library changed, with `--no-resume`, or when it ran with `--workers 1`, which keeps nothing.
- **`--new-models-only`** trains only the kinds of model that changed, replays them, checks that every other model comes out exactly as saved, and adds the results to the saved run and its pages (`new_models.run`). It sends no request and reads or changes no live setting. It refuses every other flag. Any doubt is a refusal (exit 2) that names the reason and the command to run instead, with every file unchanged. See [Updating only the models](../guide/backtest.md#updating-only-the-models).

## Training and testing the models

```bash
python3 -m kalshi_betting.model_lab [--db pair_data.sqlite] [--out models]   # train and test the models
python3 -m kalshi_betting.model_lab --show-pins                              # print each usable model as a --model argument
```

- **Training** reads the pair database and sends Kalshi nothing. It writes each kind's final model file, `manifest.json`, `predictions.sqlite` with its checksum `predictions.sha256`, and `walk_forward/` into `models/` (`config.MODELS_DIR`). It logs to the terminal and `kalshi_model_lab.log`.
- **It picks settings** for logit, XGBoost and the neural network, as pair models and as single-contract models, for each month's model and each final model (`config.MODEL_TUNING_GRIDS`), on the newest events that model may learn from. The log names each pick. See [how](known-gotchas/pair-data-and-models.md#how-a-models-settings-are-picked).
- **A later run trains less:** only the months whose data or settings changed, and the final models when the database's last day of data moved or its format changed. When the saved forecasts do not match their checksum, it makes every forecast again from the month models it kept, and trains the final models again. A first training of every month should take about an hour or two (an estimate): measured offline in steps, eleven of the twelve tested months of 2026 took about 51 minutes together for all eight kinds and the final models 5 to 9 minutes more, at a peak of about 2 GiB (on saved prices, with about a quarter of the single contracts a full download stores and no one-minute prices), and a run with nothing to train took under half a minute with one tested month and about 4 minutes with all twelve.
- **One run at a time writes a folder.** A second one stops at once. It exits 0 when at least one kind has a final model, else 1.
- **`--show-pins`** prints, for each kind, the newest final model that passes `config.check_model_pin`, or why there is none. The average and the single-contract kinds are left out while the list of files names none of theirs. It trains nothing, and exits 2 with `--db` or `--out`, 0 when some kind has one, else 1. The printed argument trades real money in a production run without `--dry-run`.

### Two tests of the training choices

Both scripts are heavy: they train two months at once, and each month may need 2 GiB of memory or more (an estimate). Run them only when no backtest is running; they do not check. They send no request and no order, and change no saved model or setting. The steps are in [the guide](../guide/backtest.md#two-tests-of-the-training-choices), and the rules in [pair data and models](known-gotchas/pair-data-and-models.md).

```bash
# Do the models forecast better when long-lived pairs count for less?
caffeinate -ims nice -n 10 python3 -m scripts.model_weight_test --db pair_data.sqlite --settings live_defaults.json
# Do three training changes beat Kalshi's own price? The main try:
caffeinate -ims nice -n 10 python3 -m scripts.model_accuracy_test --db pair_data.sqlite --settings live_defaults.json --forecasts models/predictions.sqlite
```

- **`scripts/model_weight_test.py`:** `--db` and `--settings` are required, `--workers` sets how many months train at once (2). It writes `report.md` and its data to `model_weight_test/` (about 1 GB). It took 27 minutes on the database of 2026-12-19, with each model calibrated on its newest events only and no settings picked. Calibrating on every event, as shipped, fits each model six times in place of once, and picking settings adds a fit for each choice tried, so expect several times as long (not measured). Keep `settings.json`, `purchases.csv` and `events.csv` out of anything public: they show your settings, purchases or exclusions.
- **`scripts/model_accuracy_test.py`:** `--db`, `--settings` and `--forecasts` are required. The forecasts must come from the same pair database. `--first-month` and `--last-month` (`YYYY-MM`) default to January and November 2026. `--workers` sets how many months train at once (2). It writes to `model_accuracy_test/` (about 1 GB). Keep `settings.json`, `tries.json`, `main_try.json`, `purchases.csv` and `purchases_average.csv` out of anything public.
- **Order of the accuracy test:** `--blend-only` is for information and is not a try (`blend.md`). Then the main try, with no extra flag (`main_try.md`). Then `--average`, which stops unless the main try passed (`average.md`). Then, about 150 settled events after a pass, `--new-since YYYY-MM-DD` with the day of the try, plus `--average` if the average was the one to use (`new_events.md`).
- **A stopped run carries on** with what it had not finished. Both exit 0 when finished, whatever the answer, and 1 when they could not. Both exit 130 after Ctrl-C.

## Data page and saved market data

```bash
python3 -m kalshi_betting.eda [--workers N]                      # rebuild the Data page from the cache
python3 -m kalshi_betting.depth_model snapshot [--markets N]     # save live order books for the depth model
python3 -m kalshi_betting.market_details capture-closes          # record every open market's close time; run it weekly
python3 -m kalshi_betting.market_details check                   # check the saved details, trades and candles
```

- **`eda`:** reads only new or changed day files, uses the k figures the last backtest saved, sends Kalshi nothing and prints the page's path. `--workers` defaults to one less than the CPU count, at most `config.EDA_MAX_WORKERS` (4). Below 1 exits 2. It exits 1 when it made no page.
- **`depth_model snapshot`:** read-only. It saves about 2,000 open markets (`config.DEPTH_SNAPSHOT_MARKETS`) under `backtest_cache/depth_snapshots/`. Snapshots taken near Monday 09:00 Pacific help most, since that is when the backtest buys.
- **`market_details capture-closes`:** read-only. It saves a few MB under `backtest_cache/scheduled_closes/`, which the scheduled-close rule learns from.
- **`market_details check`:** compares candle volumes with each market's volume and trades, and checks candle order, prices, settlement values and times. It prints counts and examples, and exits 1 on any failure.

## Scheduler and hourly data pull

```bash
python3 -m kalshi_betting.scheduler                        # one real-money run an hour, from the saved live defaults
python3 -m kalshi_betting.data_pull --ignore-setting       # one data pull now; no trades
```

- **Run times:** `config.SCHEDULER_RUN_TIMES`, every hour from 01:00 to 23:00 Pacific, on the host's clock. If the latest run time has no record when it starts, it runs at once.
- **Flags:** only `--log-file-only`, which the dashboard's Scheduler tab uses. Any other argument exits 2 and `--help` exits 0, both before anything runs.
- **One scheduler per machine.** A second one exits 1. SIGINT, SIGTERM and SIGHUP end it with exit 0, during a run only once that run is recorded. Started with `nohup`, it ignores SIGHUP and keeps running when its terminal closes. Each run is recorded under `scheduled_runs/`. The log is `kalshi_scheduler.log`.
- **At startup it always logs one expected CRITICAL:** the 02:00 run on the spring clock-change day, an hour the Pacific clock skips. While the host is not on America/Los_Angeles time it logs another and skips every run. With no usable saved defaults it logs an ERROR, since every run would exit 2.
- **How to run it, and its exit codes,** are in [the scheduler guide](../guide/scheduler.md). Its job guard is in [scheduler and credentials](known-gotchas/scheduler-and-credentials.md).
- **`data_pull`** saves the markets settled since the last pull, so a later backtest in the same folder downloads less. It only reads, takes at most 10 minutes (`config.DATA_PULL_TIME_LIMIT_SECONDS`), and stops before its next request when a live run starts. Its log is `kalshi_data_pull.log`.
- **It is off** (`config.HOURLY_DATA_PULL_ENABLED`). While off, the command does nothing without `--ignore-setting`. Once on, the scheduler starts one after each live run that ends with exit 0. It exits 0 when done or when it had a normal reason to stop, which the log names, and 1 for an error. See [Hourly data pull](../guide/scheduler.md#hourly-data-pull).

## Dashboard and its two servers

```bash
./start_dashboard.sh [--seed] [--no-browser]                        # both servers, with an import check
python3 -m kalshi_betting.live_dashboard [--no-browser]             # the dashboard alone, read-only
python3 -m kalshi_betting.defaults_server [--seed] [--no-browser]   # the defaults server alone
```

What each tab shows is in [The tabs](../guide/live-trading.md#the-tabs), and trading from the page in [Trade from the browser](../guide/live-trading.md#trade-from-the-browser).

- **Addresses, this machine only:** the dashboard is at `http://127.0.0.1:8766/` with a second port 8767 for the backtest page (`config.LIVE_DASHBOARD_PORT`, `LIVE_BACKTEST_PORT`). The defaults server is at 8765 (`config.DEFAULTS_SERVER_PORT`).
- **The defaults server can trade real money.** Its pages are the Trading, Scheduler and Run tabs, which stay empty without it. Confirm and trade starts `kalshi_betting.main --mode prod` with every setting as a flag, and Dry run starts the same with `--dry-run`. Each of these runs has a folder under `live_runs/`. The Scheduler tab can start the scheduler, which then trades real money every hour from the saved live defaults.
- **Launcher flags:** only `--seed`, `--no-browser`, `-h` and `--help`, spelled in full. Anything else exits 2 before anything starts. `--seed` opens the trading page on the starting values, which have Rebalance yes. `--no-browser` only logs the addresses.
- **Launcher checks:** it runs from its own folder with `KALSHI_PYTHON`, else `python3`. It exits 1 when that Python is missing or would import another checkout's code, for example through a link to the script or with `PYTHONSAFEPATH` set.
- **Start order:** the dashboard first, then up to 2 seconds later the defaults server. If the dashboard stops with an error, a warning says so and the defaults server carries on. If it failed within those 2 seconds, the defaults server opens its own trading page.
- **Starting it again** while this checkout's servers run only opens the page. A server whose port is held by another program, another checkout or older code exits 2: stop that one and start again. The launcher exits 2 only when that is the defaults server's port. For the dashboard's ports it warns and goes on with the defaults server alone.
- **Stopping the servers does not stop trading.** Ctrl-C, SIGTERM or SIGHUP stops both servers (exit 130, 143 or 129). A trading run already started, and a scheduler started from the Scheduler tab, keep going. A WARNING in the terminal gives each one's process number.

## V2 order probe

```bash
python3 -m kalshi_betting.v2_probe --ticker <TICKER> [--step no-mapping|unfillable-ask|yes-close|transfer] [--dest-shard N] [--yes]
```

It checks with about 1 cent of real money that Kalshi reads the bot's orders as the bot means them. The user runs it, never a script or a test. The steps are in [Live V2 order-mapping probe](../guide/live-trading.md#live-v2-order-mapping-probe-1-cent-of-real-money).

- **`no-mapping`** (the default) checks that a sell order on YES opens a NO position, and that a reduce-only buy order closes it.
- **`unfillable-ask`** checks that an order that cannot fill at once is canceled whole.
- **`yes-close`** buys 0.01 YES and sells it back with the order live selling and trimming send. It PASSes only when the account reads flat and the reply reports 0.01 sold.
- **`transfer`** checks a collateral transfer's unit to shard `--dest-shard` (default 1, never shard 0).
- **Ticker:** the order steps need `--ticker`. Use a liquid, cheap market the account holds nothing on, and cancel your own resting orders there first. The probe does not look for them. A probe order that would meet one is canceled, and the step then tests nothing.
- **`--yes`** skips the confirmation question.
- **Exit codes:** 0 is PASS, 1 is FAIL, and 2 is no verdict, a wrong argument or a lock held by a live run.
- **It holds the live-run lock** until its step ends, so a scheduled run that starts meanwhile stops with exit 50.
- **What must PASS:** `no-mapping` and `unfillable-ask` before the bot trades unattended, and `yes-close` before a sell level is saved or rebalancing is turned on. The bot does not check that any of them passed.
- **After a FAIL, stop trading** until you understand it: stop the scheduler and the defaults server, and do not run `main.py --mode prod`. The bot has no other way to send orders. The probe prints what to check by hand. After a failed `transfer`, look at each shard's cash before moving any: a transfer whose POST raised may still land.
