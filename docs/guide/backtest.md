# Backtest and its pages

How to replay the bot's strategy on settled Kalshi markets, what each option does, and how to read the pages it writes: Backtest, Data, Pairs and Models. A backtest never places an order and changes no live setting.

## In this file

- [Backtest](#backtest): running it, what it needs and what it leaves behind
- [Options](#options): every flag, by purpose, with its default
- [Rebuilding the page without a backtest](#rebuilding-the-page-without-a-backtest)
- [How the backtest trades](#how-the-backtest-trades)
- [Market data and caches](#market-data-and-caches)
- [Reading the Backtest page](#reading-the-backtest-page)
- [Selling at a share of potential profit](#selling-at-a-share-of-potential-profit)
- [Rebalancing held pairs](#rebalancing-held-pairs)
- [Worker processes](#worker-processes)
- [Depth snapshot (for the backtest)](#depth-snapshot-for-the-backtest)
- [Market details: capture closes and check the side data](#market-details-capture-closes-and-check-the-side-data)
- [Data page](#data-page)
- [Pairs page](#pairs-page)
- [Models page](#models-page)
- [Updating only the models](#updating-only-the-models)
- [Models](#models)

## Backtest

```bash
python3 -m kalshi_betting.backtest
```

This replays the strategy from 2024-01-01 through today, starting from what your Kalshi account is worth now, and writes the pages. It reads market data and the account's balance with your production credentials, and sends only read requests.

### What to expect

- **Time.** A full run takes most of a day. Most of it goes into simulating the page's menus; the [options that leave menus out](#what-the-page-simulates) shorten it most.
- **The Mac stays awake** while a backtest command runs, but closing the lid still puts it to sleep. Keep it open and plugged in.
- **Little on the screen.** Progress goes to `kalshi_backtest.log`, with each step's time, peak memory and free disk space. Only errors and refusals appear in the terminal.
- **One backtest command runs at a time** in a folder. A second one stops at once (exit 2) and names the first.
- **Memory.** The number of worker processes is chosen to fit this machine's memory (see [Worker processes](#worker-processes)).
- **Disk.** The cache in `backtest_cache/` and the finished cells of an unfinished page can each hold many gigabytes.

### The steps of a full run

1. Read the account's balance (skipped with `--balance`) and fit the [depth snapshots](#depth-snapshot-for-the-backtest).
2. Read Kalshi's list of series, for each market's category and fee.
3. Rebuild the [pair database](#the-pair-database), then [train the models](#models).
4. Fetch the settled markets and their hourly prices, find the pairs, and simulate the main grid of settings.
5. Save the run to `backtest_sweep.pkl.gz`.
6. Build the Backtest page (simulating its remaining menus), then the Data, Pairs and Models pages.

### Starting balance

The starting balance is the account's cash plus what Kalshi says its open positions are worth, the figure live runs size trades on. The simulation holds it all as cash. The `Starting balance` log line and the page's header say where it came from, for example `Starting balance: $500.00 (the account's value at 2026-10-02 21:30 UTC: cash $300.00 + open positions $200.00)`.

- `--balance DOLLARS` starts from an amount you choose and reads no balance.
- If the value of the open positions cannot be read, the cash alone is used, with a WARNING.
- If the balance cannot be read, or comes to nothing, the run stops before fetching anything (exit 1) and gives the reason in the terminal.
- Below $50, the least a live run needs before it trades, there is a WARNING and the backtest goes on.
- A live run also checks the positions' value against the contracts held. The backtest does not, because it risks no money.

### What it leaves behind

All of these are in the repository's top folder, and git ignores them.

| File or folder | What it is |
|---|---|
| `backtest_dashboard.html` | The Backtest page |
| `backtest_dashboard_files/` | Data the page loads as you use its menus. Keep it beside the page, and copy or move the two together |
| `eda_dashboard.html`, `pair_data_page.html`, `model_dashboard.html` | The Data, Pairs and Models pages |
| `backtest_sweep.pkl.gz` | The saved run, for `--dashboard-only` and `--new-models-only` |
| `pair_data.sqlite` | The pair database |
| `models/` | The trained models and their forecasts |
| `k_table.json` | The per-category k table, when the run simulated it. The Trading tab offers it; no live run reads it |
| `k_by_days.json` | The k measured for each group of days between deadlines, when the run could measure it. The Trading tab offers it; no live run reads it |
| `kalshi_backtest.log`, `kalshi_model_lab.log`, `kalshi_eda.log` | The logs of the backtest, the training and the Data page |
| `backtest_cache/` | Downloaded market data |

To see the pages, run `./start_dashboard.sh`. To trade a scenario, choose it in the Backtest tab's filter bar, then save it on [the Trading tab](live-trading.md#the-trading-tab), which follows your choice. **Choosing a scenario changes nothing by itself:** live runs read only the saved live defaults and `main.py`'s own flags (see [Live trading toggles](live-trading.md#live-trading-toggles)).

## Options

Every flag applies to that one command and never reaches live trading. `main.py` has flags with some of the same names; they are separate. A value that is not allowed stops the command (exit 2) before anything is logged.

### Dates, money and downloads

```bash
python3 -m kalshi_betting.backtest --start-date 2025-01-01 --balance 10000
python3 -m kalshi_betting.backtest --latest-data   # include today's newest settlements
python3 -m kalshi_betting.backtest --no-cache      # assemble the market list and prices again
```

| Flag | Default | What it does |
|---|---|---|
| `--start-date YYYY-MM-DD` | 2024-01-01 | First day of the backtest. It always runs through today |
| `--balance DOLLARS` | The account's value | Starting balance, above 0 |
| `--latest-data` | Off | Brings a market list put together earlier today up to the minute. Not with `--no-cache` |
| `--no-cache` | Off | Puts the market list together again and fetches every price again |

- `--latest-data` replaces the saved list, which can stop another program that is still reading it.
- `--no-cache` applies to the pair database too, which has a market list of its own. Prices that both use are then downloaded twice, and every price of every contract in the database again, which can take 4 to 8 hours (an estimate). Finished days already on disk are still reused, because a finished day does not change.

### Trading rules for this run

```bash
python3 -m kalshi_betting.backtest --interval-discount 0.60 --max-horizon-days 14
python3 -m kalshi_betting.backtest --spread-min 0.30 --spread-max 0.60
python3 -m kalshi_betting.backtest --no-same-event-ladders --no-scheduled-close
```

| Flag | Default | What it does |
|---|---|---|
| `--interval-discount K` | 0.80 | The k that sets each pair's chance of profit, above 0 and at most 1 |
| `--rank-by expected` or `win-profit` | `expected` | Which pairs are bought first: by expected return on the money at risk, or by what a win earns |
| `--spread-min X`, `--spread-max Y` | 0 and 1 | The lowest and highest price gap a pair may have |
| `--max-horizon-days N` | No limit | Buys a pair only when its later market closes within N days of the simulated purchase |
| `--same-event-ladders`, `--no-same-event-ladders` | On | Whether two deadlines listed inside one event can form a pair (DR-73) |
| `--buy-min-days-to-close N`, `--no-buy-min-days-to-close` | 7 | "Skip if closing within": 0 (off), 3, 7 or 14 days |
| `--scheduled-close`, `--no-scheduled-close` | On | Whether to use the close time a live run would have seen, where it can be worked out |
| `--stale-quote-hours N`, `--no-stale-quote-check` | 24 | Refuses a price when its market has neither changed its quote nor traded for N hours |
| `--max-volume-share PCT`, `--no-volume-cap` | 10 | The largest share of a market's next-day volume one trade may take, in percent |

- **k** is explained under [The chance of profit (k)](strategy.md#the-chance-of-profit-k).
- **The price gap** is the later market's YES price less the earlier one's. `--spread-min` works on top of the tier floors, the least gap the backtest asks for by default: $0.15 when the deadlines are up to 15 days apart, and $0.30 for 16 to 31 days. The larger of the two floors applies, and it also limits what the pair may cost: at most $1 less the floor. The lowest gap must be below the highest. A highest gap at or below a tier floor gets a WARNING, since no pair at that tier can then qualify.
- **Same-event ladders** change which pairs exist, not how they are priced, so runs with the switch on and off cannot be compared trade by trade.
- **"Skip if closing within"** asks that both markets close at least N days after the simulated purchase. It uses each market's scheduled close where that is known, otherwise the start (00:00 UTC) of the last day its wording names. It never uses the time the market really closed, which a live run could not have known.
- **The volume cap** reads trading that happened after the purchase, which a live run cannot see. It can only make a trade smaller.

### What the page simulates

These are all on by default. Each flag leaves something out, so the run or the page build is shorter and the page smaller.

```bash
# A much quicker page: no Sell and no Rebalance menus
python3 -m kalshi_betting.backtest --no-sell-sweep --no-rebalance-sweep
```

| Flag | What the page then lacks |
|---|---|
| `--no-sweep` | Every k but the run's own |
| `--no-band-sweep` | Every spread band but the run's own, the "Tier floors: off" runs, and the Scenario Explorer's data |
| `--no-cap-sweep` | Every size cap but the run's own (no cap) |
| `--no-sell-sweep` | The Sell and Min. days to maturity menus |
| `--no-rebalance-sweep` | The Rebalance menu and the three menus that go with it |
| `--no-move-sweep` | The Min. price movement menu; Rebalance stays |
| `--no-maturity-sweep` | The "Rebalance until" menu; Rebalance stays |
| `--no-wait-sweep` | Every "Wait after a trade" but 7 days; Rebalance stays |
| `--no-close-sweep` | Every "Skip if closing within" but the run's own |
| `--no-weight-sweep` | Every Weighting but Kelly |
| `--no-category-k-sweep` | The Per-category k menu and table. A full run then also removes an earlier run's `k_table.json` |

`--no-sell-sweep` and `--no-rebalance-sweep` save the most time. A menu that was left out is shown shut or with only the run's own value.

**Leaving menus out can also shut "Yes" for Model based trading and Per-category k**, with a grey note saying why. Both need the spread bands, "Skip if closing within", Rebalance and "Rebalance until", and your saved wait after a trade. Models also need your saved price movement, and per-category k your saved size cap. The quicker page above therefore has neither. A full run made that way also cannot be used for [updating only the models](#updating-only-the-models).

### Workers and stopped builds

| Flag | Default | What it does |
|---|---|---|
| `--workers N` | What this machine allows, at most 8 | How many processes simulate the menus. `--sell-workers` is its old name; give one or the other |
| `--no-resume` | Off | Simulates every menu again, even if an earlier build of the page stopped part way. It has no effect with `--workers 1` |

See [Worker processes](#worker-processes).

### Other pages, the pair database and the models

```bash
python3 -m kalshi_betting.backtest --pair-data-only   # the pair database and its page, nothing else
python3 -m kalshi_betting.backtest --no-models        # no training and no model results
```

| Flag | What it does |
|---|---|
| `--no-eda` | Does not build the Data page |
| `--no-pair-page` | Does not build the Pairs page |
| `--no-model-page` | Does not build the Models page |
| `--no-pair-data` | Does not rebuild the pair database. Not with `--pair-data-only` |
| `--pair-data-only` | Rebuilds the pair database and the Pairs page, then stops |
| `--no-models` | Trains no model. The Models page is still built, says there are no results, and replaces the earlier one |

`--pair-data-only` reads no account and runs no backtest. It exits 0 when the database was written and 1 when it was not. The only other flags it uses are `--no-cache`, `--latest-data` and `--no-pair-page`; the rest are checked for a valid value and then ignored.

### Working from the last run

| Flag | What it does |
|---|---|
| `--dashboard-only` | [Rebuilds the pages](#rebuilding-the-page-without-a-backtest) from the saved run |
| `--accept-changed-simulator` | Lets `--dashboard-only` go on although the simulator's code has changed. Only with `--dashboard-only` |
| `--new-models-only` | [Updates only the models](#updating-only-the-models) that changed. It refuses every other flag |

## Rebuilding the page without a backtest

```bash
python3 -m kalshi_betting.backtest --dashboard-only
# Quicker: leave out the two slowest groups of menus
python3 -m kalshi_betting.backtest --dashboard-only --no-sell-sweep --no-rebalance-sweep
```

Use this after a change to the page's own code, or to finish a page build that stopped. It loads the saved run and builds every page again. It asks Kalshi for nothing and trains no model, but it downloads the Treasury bill yields again (unless a stopped build kept them) and the S&P 500's prices.

The menus that are simulated while the page is built are simulated again, so a full rebuild takes as long as that step of the full run. The `--no-...-sweep` flags for the size caps, Sell, Rebalance, its three menus, "Skip if closing within", the other weightings and per-category k leave those out, and the page flags (`--no-eda`, `--no-pair-page`, `--no-model-page`), `--workers` and `--no-resume` work too. A rebuild keeps an earlier `k_table.json` when the saved run has no per-category k runs, and writes the file again when it has them.

The flags that shape a run (`--start-date`, `--balance`, `--no-cache`, `--latest-data`, `--max-horizon-days`, `--interval-discount`, `--no-sweep`, `--rank-by`, the ladder flags, `--spread-min`, `--spread-max`, `--no-band-sweep`, the scheduled-close, stale-quote, volume-cap and "Skip if closing within" flags, `--no-pair-data`, `--pair-data-only`, `--no-models` and `--new-models-only`) are refused with it, because the saved run already has its own values.

### If a build stopped part way

Run `--dashboard-only`. It goes on from the menus that were already finished and ends in the same page. It starts over when the saved run, any of the program's code, Python or one of the main libraries has changed since, and it always does the size caps again. The finished work is kept in a folder whose name starts with `.kept-`, inside `backtest_dashboard_files/`, and is deleted once the page is in place.

### When a rebuild is refused

| What happened | Exit code | What to do |
|---|---|---|
| No saved run | 2 | Run a full backtest |
| The simulator's code changed since the run | 2 | Run a full backtest, or add `--accept-changed-simulator` |
| A flag that shapes a run was given | 2 | Leave it out |
| The saved run cannot be read, or an older version saved it | 1 | Run a full backtest |

- **Changed code** matters because part of the page would come from the old code and part from the new. Comments and the page's own drawing code do not count; a different Python version can. `--accept-changed-simulator` builds the page anyway, with a WARNING naming what changed.
- **The saved run is a Python pickle file, and loading one runs code.** Only rebuild from a file this program wrote.
- If a run cannot save its file, it logs a WARNING, deletes the earlier file (which would no longer match the page) and goes on.

## How the backtest trades

The backtest uses the live bot's own rules for pairing, fees and sizing, described in [How It Profits](strategy.md#how-it-profits). This section says where a replay has to differ.

- **It buys once a week**, on Monday at 09:00 Los Angeles time, though live runs come every hour from 01:00 to 23:00 Pacific. The page's header names this moment as the entry checkpoint.
- **One open trade per ladder.** As in live runs, one question holds [one open trade at a time](strategy.md#one-open-trade-per-ladder).
- **Fees** follow each market's own fee multiplier, as in live runs.
- **Dates with no Monday to trade on** give an empty result: the run logs a WARNING and does not download the market list for the backtest (BS-11). A run stops with an error when the entry checkpoint in `config.py` falls on another date in UTC, or when a clock change skips or repeats it. Both checks come after the pair database is rebuilt and the models are trained.

### Prices and fills

Kalshi keeps no historical order books, so the backtest models one.

- It learns how many contracts usually rest near the best price from the snapshots you save (see [Depth snapshot](#depth-snapshot-for-the-backtest)). For each trade it builds a book from that, the market's trading in the last 24 hours, and the hourly price. A bigger trade then pays a worse average price.
- **With no usable snapshot, every trade fills at the best price, in any size.** The page's header says so in red. The same happens for one trade when its market has no volume data at that moment; the header counts those.
- A price that has not changed or traded for 24 hours is too old to trade on (`--stale-quote-hours`), and so is one whose YES ask is below its own YES bid. The log counts the Mondays skipped for each reason.
- A trade takes at most 10% of the contracts its market traded in the next day (`--max-volume-share`).

### Scheduled closes

A settled market shows when it really closed, which can be much earlier than the close a live run saw. The backtest works out the scheduled close from the closes you save with [`capture-closes`](#market-details-capture-closes-and-check-the-side-data), and falls back to the real one where it has no rule. The header says how many markets had one.

**Where a market has no rule, selling looks ahead a little:** the minimum of days to maturity then counts to the day the market really stopped trading. For an event decided early, the backtest sees the end coming sooner than a live run would.

## Market data and caches

Everything downloaded is kept in `backtest_cache/`, so later runs download only what is new.

- **The market list is always brought up to today.** The first run of a day adds what settled since the last one. A second run on the same UTC day reuses the list, unless you give `--latest-data`. If an update fails, the run logs a WARNING and uses the list as it was. The log's `Settled-market corpus:` line and the page's header say which happened.
- **An [hourly data pull](scheduler.md#hourly-data-pull)**, when it is on, saves the day so far, so a backtest has less to download.
- **A download that was interrupted** goes on from the first unfinished day.
- **If a saved day is missing or damaged** while it is being read, the run stops with an error naming the day. Run it again, and it downloads that day.
- **Markets with no prices** from Kalshi cannot be traded. The log counts them as `tickers returned no candles`.
- **Combo markets** are not read.
- **Old market lists are not deleted.** A file named `settled_markets_...` for a start date you no longer use can be deleted by hand once no other copy of this repository reads it. The daily files it is built from stay.
- `pip install -e ".[perf]"` makes reading the cached files faster.

### Label coverage

Pairs are found by a market's title together with its outcome label, such as "Above $80,000". When fewer than half the markets have a label, different price levels would be taken for one question, and every result would describe another strategy. A red line at the top of the page and a red banner in its Interval Discount (k) Calibration section then say so, and the log has a WARNING. In that case do not use the page's results.

To repair it, delete `backtest_cache/archive_days/` and `backtest_cache/live_days/`, then run with `--no-cache`. `--no-cache` alone is not enough, since it reuses those daily files. The coverage of event titles, shown beside it, is normally low and is not a warning sign.

### The pair database

Every full run rebuilds `pair_data.sqlite`: every potential pair that settled since 2024-01-01, with one row for each pair and hour. It also holds every contract with a "by <date>" deadline on its own, in a pair or not, with one row for each hour it had a price. The [Pairs page](#pairs-page) reports on the pairs. [The models](#models) learn from this file: the pair models from its pairs, and the single-contract models from its contracts, one at a time. No live run reads the database, and it does not affect the backtest's own trades.

**The first rebuild takes longest: expect 4 to 8 hours (an estimate).** It downloads every trade and every one-minute price of every contract in the database, first those in pairs and then the rest: about 287,000 requests for the one-minute prices alone, and a few GB of disk. You can stop it with Ctrl-C: it first finishes the few markets it is reading, which can take some minutes. What was downloaded is kept, and the next run carries on.

**Best done with the scheduler stopped.** The download uses much of the account's allowance of price requests for hours, and hourly live runs share it. A live run repeats nearly every read that Kalshi refuses. It cannot repeat the one it makes when an order's own answer was unclear, and a refusal there leaves that trade for you to sort out by hand. Stop the scheduler, run `python3 -m kalshi_betting.backtest --pair-data-only`, then start it again. Later backtests download only new markets.

The new file replaces the old one only when it is complete. A rebuild that fails or is refused is one WARNING; the old file stays, and the backtest goes on with the same exit code. It is refused when:

- more than 5% of the pairs' markets got no prices, most likely because Kalshi was failing or limiting requests. Run it again later.
- one-minute prices are missing for more than 5% of the time the pairs' markets were open. Run it again: it asks only for what is missing.
- it would keep fewer than 90% of the old file's pairs. If you changed the pairing rules on purpose, move the old file aside and run again.

Missing prices of a contract in no pair never stop a rebuild. When more than 5% of those contracts have prices missing, the log has a WARNING, and the next run asks again for what Kalshi failed to serve.

## Reading the Backtest page

### The lines at the top

| Line | What it tells you |
|---|---|
| Period, starting balance | The dates, and where the starting money came from |
| Settled-market corpus | Whether the market list was put together, updated or reused, or is an older one that could not be updated |
| Primary spread band | The settings the page opens on: price gap, same-event ladders on or off, size cap, and how pairs were ranked |
| Live rule (saved live defaults) | Your saved live settings, and what to choose in the filter bar to see them |
| Entry checkpoint | When the backtest buys, and its "Skip if closing within" |
| Fills | How many trades used a modeled order book, and from which snapshots |
| Extra data | Scheduled closes, the old-price check, the volume cap, fees, and whether the data checks passed |
| Risk-free rate | The Treasury bill yield the Sharpe and Sortino ratios subtract |

- **Same-event ladders** reads "on" or "off", then whether that matches `config.py`; when it does not, the run does not replay the live rule. "Not recorded" means the run did not say.
- **Live rule** also says when your saved k, size cap, ranking, rebalancing or selling differ from what the page opens on, and when the page cannot show one of them. The page opens on `config.py`'s values, not on yours. With no usable saved defaults it says there are none.
- **Red** means a problem: no order-book snapshot, a failed data check, low label coverage, or no Treasury yields (the ratios then subtract 0%). **Amber** means yields from an earlier download were used.

### The sections

1. **Portfolio Performance**: the headline figures and the value of the account over time, with open trades valued at market.
2. **Returns by contract weighting**: how contracts turned out under Kelly, Equal risk and Maximum Sharpe, side by side (see [Three ways to size a pair](#three-ways-to-size-a-pair)). It is there when the run worked out the other weightings.
3. **Returns Decomposition**: where the profit and loss came from.
4. **Calibration Analysis**: how often the event fell between the two deadlines, against the price gap that said how likely that was.
5. **Interval Discount (k) Calibration**: how the run did at each k, and the measured k. It follows only the filter bar's k and size cap.
6. **Empirical k̂ by Category, Tag and Spread Band**: the measured k for each group (see [The measured k](strategy.md#the-measured-k)).
7. **Per-category k Table**: the table of k for each category and band of price gap (DR-81), when the run built one.
8. **Your Live Settings Under Each Pair Ranking**: your saved live settings, replayed with each of the two ways to rank pairs.
9. **K by Days Between Deadlines**: the k measured for pairs whose deadlines are about as far apart, and how your saved settings would have done with it.
10. **Scenario Explorer**: every spread band and k in one heatmap.
11. **Trade-Level Diagnostics**, **Risk Metrics** and **Benchmark Comparison** (against the S&P 500). The last shows the strategy alone when the S&P 500's prices cannot be downloaded.
12. **Terms**: what the page's words mean.

Sections 8 and 9 use the live settings that were saved when the backtest ran. The filter bar does not change them.

### The filter bar

Every combination the bar offers is a real simulation, except the last two menus. The Trading tab follows what you choose, except Weighting, which is for the backtest only. When it would replace a saved setting, a grey note says what it will propose. Opened as a file outside the dashboard, the page sends nothing.

| Menu | What it chooses |
|---|---|
| Model based trading, Model | Prices each pair at a trained model's forecast instead of a k |
| Per-category k | Sizes each pair at its category's own k |
| Spread band | The lowest and highest price gap |
| Tier floors | Whether the least gap also depends on the days between deadlines |
| k | The k that sets the chance of profit |
| Size cap | The largest share of the account one trade may take: 5% to 95% in steps of 5%, or no cap |
| Weighting | How much of the account each pair gets: Kelly, Equal risk or Maximum Sharpe (see [Three ways to size a pair](#three-ways-to-size-a-pair)) |
| Skip if closing within | Off, 3, 7 or 14 days |
| Rebalance, Min. price movement, Rebalance until, Wait after a trade | See [Rebalancing held pairs](#rebalancing-held-pairs) |
| Sell, Min. days to maturity | See [Selling at a share of potential profit](#selling-at-a-share-of-potential-profit) |
| Exclude categories, Exclude tags | Leaves out what you tick |

What to know before you compare results:

- **Excluding a category or tag** shows what the remaining trades added to the run. It is not a run without the others, which would have had more money for the rest.
- **Rebalancing and selling are never shown together.** With Rebalance at "yes", Sell is shut.
- **At another "Skip if closing within"** than the run's own, there is no rebalancing and no selling, and those menus are shut. Weighting is shut there too.
- **Per-category k "Yes"** shows four runs made at your saved size cap and wait, over every spread band, with the tier floors and "Skip if closing within" off, and no selling. Only Rebalance and Rebalance until can still be changed. It needs at least 100 potential purchases that settled before the last Monday. Each Monday uses a table built only from what had settled by then. Until 100 have settled, it uses the table of the whole run instead, so the earliest Mondays are sized with results a live run could not have known.
- **Model based trading "Yes"** shows a model's replays over every spread band, with the tier floors and "Skip if closing within" off, no selling, and your saved price movement and wait. The size cap, Rebalance, Rebalance until and the exclusions stay free. When there are no replays, a grey note says why.
- **"Tier floors: off"** leaves the band's own lowest gap as the only floor. It changes 18 of the 36 bands, those whose floor is below $0.30.
- **If the page says a file is missing**, reload it. If that does not help, check that the folder `backtest_dashboard_files` is beside the page.

### Three ways to size a pair

The Weighting menu keeps the same pairs and the same rules for buying, and changes only how much each pair gets. The size cap still applies.

| Weighting | How much a pair gets | In practice |
|---|---|---|
| Kelly | More where the edge is bigger | What live runs do. The page opens on it |
| Equal risk | The same expected swing in every pair | Nearly the same number of contracts in every pair |
| Maximum Sharpe | The pair's expected return divided by its risk | Very close to Kelly |

- **It never decides whether to buy.** All three buy a pair only when its chance of paying beats its cost with fees. Bigger bets can still leave too little cash for a later pair.
- **At Equal risk or Maximum Sharpe** there is no rebalancing and no selling, and the run's own "Skip if closing within" applies. Those menus are shut and keep their values. A grey note says so.
- **Some sections stay on Kelly:** the Scenario Explorer, the measured k and the Interval Discount (k) section. In the Kelly chart the dots leave the line, because Kelly did not size those trades.
- **It is for the backtest only.** The Trading tab keeps the settings it had, and a red note says so. What you pick on the other menus meanwhile is sent once you go back to Kelly, also by "Yes" on Per-category k or Model based trading. If you picked nothing, nothing is sent. Opening the Trading tab first puts the whole bar back on Kelly and on that tab's settings, so those picks are dropped.
- **Per-category k and Model based trading** size by Kelly too. "Yes" on either puts the menu on Kelly and shuts it.

**The graph "Returns by contract weighting"** shows all three at once, whatever the Weighting menu says. Contracts are grouped by the return on what the pair cost: Loss, 0–50%, 50–100%, 100–200% and Over 200%. A return on an edge, such as exactly 50%, counts in the higher group.

- **Each bar is a share of that weighting's contracts,** so the bars of one weighting add up to 100%. Point at a bar to see its share of the money, its number of trades and its number of contract pairs.
- **It counts contracts, not trades,** because the size of a pair does not change its percentage return. Counting trades would give nearly the same three bars.
- **It follows** the spread band, tier floors, k, size cap and the two Exclude menus. A line above the bars says what is shown.
- **It leaves out** rebalancing, selling, the other "Skip if closing within" choices, Per-category k and Model based trading. While one of them is on, the graph still shows the plain runs at the bar's band, k and size cap.
- **A weighting with no bars** has no result at that setting, or no trades to count. The line below the bars says which.

### The Scenario Explorer

The heatmap crosses 36 spread bands with 13 values of k (0.40 to 1.00), 468 results in all. Its Metric menu offers eleven figures: average and median result per trade, total return, Sharpe ratio, the return of each half of the period, the number of trades, the measured k, that k less the one used, and two scores of the forecast (Brier score and log loss, where lower is better).

**Do not choose a setting for its single best cell.** The best of hundreds of similar results looks better than what you should expect. The banner above the heatmap helps you judge this. It shows how many cells made money, and whether the cells that did well in the first half of the period also did well in the second. The page also repeats each result without its single largest event, to show how much rested on one outcome.

- A half with no trades reads "—", not 0%.
- "Ladders" are pairs inside one event, and "Cross-event" pairs span two.

## Selling at a share of potential profit

The Sell menu shows what would have happened had the bot sold positions early instead of holding every one until it paid out. A live run sells by the same rule at its own saved level (see [Selling a held position](strategy.md#selling-a-held-position) and [Turn on live selling](live-trading.md#turn-on-live-selling)).

At a level from 80% to 100%, a position is sold whole on the first Monday when its realized profit has been at least that share of its potential profit for 3 days in a row (`TAKE_PROFIT_HOLD_DAYS` in `config.py`).

- **Realized profit** is what selling now would bring in after fees, less what the position cost, fees included. A market that already paid out counts at what it paid.
- **Potential profit** is what the position pays if it wins, less what it cost.
- **Three days in a row** means a price that jumps for a moment sells nothing. A day below the level, or with no price, holds the sale back.
- **Min. days to maturity** (1 to 7, 14 or 21) sells only while the position's last market has at least that many days left. Closer than that, it is held until it pays out.
- **Too few buyers.** A position is held until the next Monday when a market has no fresh bid, or when the modeled book holds fewer contracts than the position.
- **Sales come before purchases**, so the money is there for that Monday's purchases. A pair sold on a Monday is not bought again that day, but can be on a later one.
- The backtest sells only on Mondays, while live runs check every hour.

The menus cover 189 combinations for each scenario, so they add much of the page's build time and files. `--no-sell-sweep` leaves them out.

## Rebalancing held pairs

To rebalance is to bring a held pair back to the size the Kelly rule gives it: a pair below that size is topped up, and one above it, or above the size cap, is partly sold. Rebalance "yes" does both. The rules are the live ones, described in [Trimming a held pair](strategy.md#trimming-a-held-pair) and [Adding to a held pair](strategy.md#adding-to-a-held-pair); see also [Turn on live rebalancing](live-trading.md#turn-on-live-rebalancing).

- **Held pairs are checked every day** at 09:00 Los Angeles time. New pairs are still bought only on Mondays.
- **Buying is sized on ask prices and selling on bid prices**, so a pair between the two sizes is left alone.
- **What can be trimmed:** a pair held as exactly the same two markets, or its later market alone once the earlier one has paid out $0. Each market still open needs a fresh bid. The newest purchase is sold first.
- Each purchase added and each part sold counts as a trade of its own in the tables.

Three more menus open while Rebalance is "yes":

| Menu | Choices | What it does |
|---|---|---|
| Min. price movement | Any, or 5c to 95c | Waits until the pair's total price has moved this much, up or down, since its last trade |
| Rebalance until | Maturity, 1 day before, 7 days before | Stops once the later market closes in fewer days than this, counted in whole UTC dates |
| Wait after a trade | 1, 2, 3 or 7 days | Days that must pass since the pair's last trade. The page opens on 7 |

A choice that would have changed nothing shows the same result as the one it repeats. The Scenario Explorer, the Interval Discount (k) section and the measured k do not follow any of these menus.

Checking every day makes these menus slow to build: by an estimate, never measured, several times as long as weekly checks would take. `--no-rebalance-sweep` leaves all four menus out.

## Worker processes

Most of a page build goes into the Rebalance, "Skip if closing within" and Sell menus. Several worker processes simulate them, and the same pairs sized by equal risk and by maximum Sharpe, at once, at low priority, so the Mac stays usable. The page is the same whatever the number.

- **The default** is the smallest of three figures: the processor's cores less 2, 8, and how many 1 GB workers fit in the memory left after 4 GB for the system and 3.5 GB for the backtest. The log says which one set it.
- **`--workers N`** sets another number, also with `--dashboard-only`. `--workers 1` uses no worker and keeps nothing for a build that stops.
- **The log** names each finished part, with the time so far and an estimate of what is left.
- **A worker that crashes** has its part done again, alone, at the end. If that fails too, the page goes without that menu for that part, and the log says so.
- **The finished parts** can take many gigabytes until the page is written. See [If a build stopped part way](#if-a-build-stopped-part-way).

## Depth snapshot (for the backtest)

```bash
python3 -m kalshi_betting.depth_model snapshot
python3 -m kalshi_betting.depth_model snapshot --markets 500
```

Saves the live order books of about 2,000 open markets (`--markets N` for another number) in `backtest_cache/depth_snapshots/`. The backtest learns from every saved snapshot how many contracts usually rest near the best price. It uses your production credentials, only reads, and places no order.

**Take one before your first backtest**; without any, every trade fills at the best price in any size. More snapshots make the model better, above all ones taken near Monday 09:00 Pacific, when the backtest buys.

## Market details: capture closes and check the side data

```bash
python3 -m kalshi_betting.market_details capture-closes   # run this weekly
python3 -m kalshi_betting.market_details check
```

Neither places an order.

- **`capture-closes`** saves the close time of every open market (a few megabytes) in `backtest_cache/scheduled_closes/`. From these the backtest learns, for each series, how to work out the close a live run would have seen. It trusts a rule only when it fits every market captured, at least 20 of them from at least 2 events. Exit 1 means the capture failed.
- **`check`** looks for faults in the cached data: volumes that disagree with each other, prices out of order, and settlement values or dates that make no sense. It prints a count and a few examples of each, and exits 1 if anything failed. `NOTE` lines are oddities in Kalshi's own data, not failures.

A backtest checks the markets it pairs by itself. It logs `Integrity check` lines and shows the result on the page's "Extra data" line.

## Data page

```bash
python3 -m kalshi_betting.eda
```

Rebuilds `eda_dashboard.html`, the dashboard's Data tab, from the cache, and prints its path. It asks Kalshi for nothing. Every full backtest and every `--dashboard-only` also rebuilds it (`--no-eda` skips that).

The page describes the market data itself, not the strategy:

- **Inventory**: what the cache holds.
- **Market universe**: markets settled per week by category, how long they lived and how many settled Yes. A switch shows ordinary markets (the default), combo markets or all.
- **Price calibration**: how a market's price 1 hour, 24 hours and 7 days before its close compares with how it settled. Only prices with at most 10c between the YES ask and the YES bid count, and a missing bid counts as $0.
- **Deadline ladders and k**: how many questions have several deadlines, and the k figures the last backtest saved.
- **Data quality**: how many records lack a label, an event title or an opening time.
- **Terms**: what the page's words mean.

The first build, or one after many new days, reads each saved day once and can take about 10 minutes on a full cache. Later builds take seconds. `--workers N` sets how many processes read (default: one less than the processor's cores, at most 4). Readers still busy after an hour are stopped, and the next build reads what is left. A step that fails is named at the top of the page and in `kalshi_eda.log`; the page is still written.

## Pairs page

```bash
python3 -m kalshi_betting.backtest --pair-data-only
```

`pair_data_page.html`, the dashboard's Pairs tab, is a report on [the pair database](#the-pair-database). The command above rebuilds the database first. Every full backtest and every `--dashboard-only` builds the page too (`--no-pair-page` skips it), which takes from a few seconds to a minute.

It has nine sections: Overview, Who pays, Spreads, Movement, Volume and open interest, Categories and tags, Over time, Columns, and Correlations. Terms comes last.

- **Overview** says how the database was built, and which pairs were left out and why.
- **Movement** shows how far prices and spreads moved, and how much they jumped on the way (volatility), for pairs that paid beside pairs that lost.
- **The forecast line** on "Who pays" uses the run's own k, or the default k after `--pair-data-only`.
- **Some charts use a sample** of about 200,000 hourly rows. Each section says how many rows it read.
- All times are in UTC.
- With no database, or one that cannot be read, the page says so.

## Models page

`model_dashboard.html`, the dashboard's Models tab, sets the trained models beside your saved live settings, tested month by month. Every full backtest and every `--dashboard-only` builds it last (`--no-model-page` skips it). The [Models](#models) section says what the models are.

If the Data, Pairs or Models page cannot be built, the log has one WARNING; the other pages and the exit code do not change.

### Which settings it compares

- **Your saved settings are the ones the backtest read when it ran.** The page does not follow later saves.
- **The dashboard tells you when they are old.** Each time you open its Models tab, it lists above the page the saved settings that have changed and that the figures depend on. It leaves out a newer model file of the same kind, newer k values and the pair choice. Opened as a file, the page has no such note.
- **To bring them up to date, run a full backtest.** `--dashboard-only` reuses the last run's settings.

### What the sections show

The first section, **Models and your saved settings**, is a table with a column for each model and one for your settings: scores of the forecasts, then what a replay of each earned from the same starting money. Its From menu picks the month to start from, and its Rows menu picks which hours count:

| Rows | What counts |
|---|---|
| All hours | Every hour in which a pair could be bought |
| Mondays 9am | Only the backtest's weekly purchase times |
| My rules | Only hours that your saved spread band, "Skip if closing within" and exclusions allow. The money rows then follow those rules too. Missing when nothing is saved, or when your saved model buys from all pairs |

With "All hours" or "Mondays 9am" chosen, the money rows of the first table let a model buy any pair. The table **Each model under your own rules** shows what each model would have earned buying only the pairs your saved spread band and "Skip if closing within" allow. That is what Model rules "My rules" does on the Trading tab. When there is no such table, a line says why.

With single-contract models, the first table also has a column for each, and three rows on the pairs they price at 99.9%, the highest chance a model may give: **At the 99.9% cap** (the share of hours), **Stake on a capped pair** (the share of the portfolio) and **Share of buying at the cap**. A column that is not a single-contract model's shows "–" in them. In these rows 0.0% means none at all; a tiny share reads "under 0.1%". Rest the pointer on a share of hours to see how many hours it is. Directly under the first table, **Single-contract models and Kalshi's price** scores their forecasts of one contract at a time beside Kalshi's price for it. The Rows menu moves it too:

| Rows | What it counts |
|---|---|
| All hours | A fixed sample of every hour a tested contract had prices, in a pair or not |
| Mondays 9am | Those contracts' Monday 9am checkpoint hours |
| My rules | Both contracts of each pair hour the first table counts, each contract hour once |

A model can beat Kalshi's price on single contracts and still lose on pairs. Of these two tables only the first tests pairs, and **Models against the Kalshi price**, below, compares every model with Kalshi's price on pairs. The single-contract table has no precision, recall, F1, F0.5 or money rows, because the bot never buys one contract alone.

The sections after it:

- **Training choices**: how the models on the page were trained, beside what `config.py` said when the page was built. A warning at the top of the page appears when the two differ, with the command that brings the figures up to date.
- **Models against the Kalshi price**: see below.
- **Accuracy tests**: every report (`.md` file) in `model_accuracy_test/`, newest first. They can test switches that are off, so their figures differ from the rest of the page. A new report appears once the page is built again from a run that has model results.
- **Old events against new events**: whether a model memorized. A model that beats Kalshi's price on the hours it learned from, but not on events it had never seen, has memorized.
- **Hourly entry check**: whether pairs a model would have bought at any hour paid, and how pairs open only between two Mondays did. The replays cannot buy those, but a live run can.
- **Calibration**: whether pairs given, say, a 90% chance really paid 90% of the time.
- **Top 20 input columns**: what each model leaned on most, and what each column does to its forecast ([how to read it](#top-20-input-columns)).
- **By month**: one row for each month. Its Show menu picks an accuracy, loss or return figure, or one of the "Checks": the settings picked each month and, with single-contract models, two figures on pairs at the 99.9% cap.
- **By mid spread**: one row for each 10% of mid spread, over every tested month ([how to read it](#the-by-mid-spread-table)).
- **How to read this page**, then **Terms**.

A model that was not trained is listed with the reason.

### Top 20 input columns

**The dot charts (SHAP)** show what pushed each model's forecasts up or down: one chart with a panel for each model, side by side in a row you can scroll sideways, each panel on its own scale. One dot is one hour of one pair; in a single-contract model's panel, one hour of one contract, and the push is on that contract's chance of settling YES. In a pair, a higher chance for contract A raises the pair's chance and a higher one for contract B lowers it. Right of the line, the column pushed that forecast up. Blue means the column was low, red high and grey empty. Rest the pointer on a row to see what its column means. The **SHAP type** menu switches every panel: **Interventional** changes each column on its own, and **Conditional** changes it together with the columns that usually move with it. A column the model ignores can get a conditional push, because it moves with one the model uses.

**The table under them** has three figures for each column, and its Rank column stays in view when you scroll it sideways:

| Figure | What it says |
|---|---|
| Weight | How much the model itself leaned on the column. The price a forecast starts from is not counted here, but it is in the other two figures and in the dots. Compare weights within one model only |
| Avg. effect | How far the forecast moves, on average, when the column goes up by one standard deviation (its usual distance from its average) and nothing else changes |
| Combined avg. effect | The same step, with the other columns moved as they usually move with it |

- **Rest the pointer on a column's name, or on a figure's header,** to see what it means, here and in the pop-up below.
- **"see this data for all inputs"** opens the same figures for every column. Click a header to sort. A model's cells are empty for a column it does not read.
- **A yes-or-no column always shows an Avg. effect of 0.0** for the random forest and XGBoost. The dots show what it really does.
- **The effects say how a model answers,** not what the market would do.

### Models against the Kalshi price

**Read this section first.** Kalshi's price is already a forecast: 1 less the gap between the two contracts' middle prices. A model is worth trading only if it beats that.

Every model is scored beside Kalshi's price, a "monthly k" worked out from that month's training pairs, and your saved k. Within a table, all of them are scored on the same rows. The section has three such tables:

| Table | What it scores |
|---|---|
| On the purchases your settings would have made | One purchase for each event: the first hour at which a live run starts and your saved rules would have bought |
| Without the first hour's purchases | The same, less the test's first hour, when every event already open could be bought at once |
| On every tested hour | Every hour in which a pair could be bought, so events that ran for long count for more |

A last table, **Monthly k**, lists the k that each month's training pairs give.

- **The purchases are always picked with your single saved k,** whatever else is saved.
- **Log loss decides, and lower is better.** Each score shows its difference from Kalshi's price and that difference's 90% range. A range that holds 0 may be luck.
- With no saved live settings there are no purchases to score, and the section says so. The table of every tested hour is still there.

### The By month table

- Accuracy and loss figures count that month's hours only.
- Return figures follow your saved rules. Each column is one account that carries on from month to month. With no saved live settings there are none, and a line says so.
- Kalshi's price never beats a pair's cost plus its fee, so its column makes no trades.
- A line below the table names months whose ranking the calibration reversed: the model was wrong on the events used to calibrate it, so the pairs it liked best got its lowest chances.
- **"Checks"** holds "Settings picked" when training picked settings for any tested month: the settings each tuned model used that month, with how they scored on hover. With single-contract models it also holds "At the 99.9% cap" and "Stake on a capped pair", each counted on that month's hours.

### The By mid spread table

The mid spread is the gap between the two contracts' middle prices. It is Kalshi's own chance that the event happens between the two deadlines, which is when the pair loses. The columns are Kalshi's price, your saved settings and each model.

- **Compare across a row, not down a column.** Few pairs pay at a wide spread and most pay at a narrow one, and that alone moves most scores from row to row. **Share paid** shows how many did.
- **Check Events first.** Pairs on one event settle together, so a row with few events says little.
- **The money figures** (return on cost, profit, trades and win rate) count each trade in the row of its mid spread on the day it was bought. Each model could buy any pair. Your saved settings bought only what your rules allow.
- With single-contract models, **"Checks"** adds the same two cap figures for each band, counted on that band's hours.

## Updating only the models

```bash
python3 -m kalshi_betting.backtest --new-models-only
```

Use this after you change how the models are trained, and nothing else. It keeps your last full backtest, trains the models that changed, replays them, and adds their results to the Backtest and Models tabs. That takes from a few minutes to about two hours, depending on which models changed (an estimate), where a full backtest takes most of a day. It reads no account, sends no request, changes no live setting and refuses every other flag. It needs free disk space for a second copy of the models' forecasts and 3 GB more: about 6 GB with all eight kinds of model over twelve tested months. With less, it says how much it needs and stops.

### What counts as a change

| You changed | What is trained again |
|---|---|
| Nothing | Nothing; it says so and changes nothing |
| One kind's settings in `MODEL_PARAMS` (or `MODEL_SIZED_PARAMS` while `MODEL_SIZED_TO_EVENTS` is on) | That kind, its single-contract model, and the average when it is on |
| One kind's grid in `MODEL_TUNING_GRIDS` | That kind, its single-contract model, and the average when it is on |
| `MODEL_VALIDATION_SHARE`, `MODEL_MIN_VALIDATION_EVENTS`, `MODEL_TUNING_FOLDS` or `MODEL_TUNING_RULE` | Every kind that has a grid (all but the random forest) and its single-contract model, and the average when it is on |
| `MODEL_PRICE_START`, `MODEL_CALIBRATION`, `MODEL_RESHAPED_INPUTS` or `MODEL_MIN_ONEHOT_EVENTS` | Every kind |
| `MODEL_TRAIN_MAX_ROWS` | Every kind. With `MODEL_ROW_WEIGHTS` at "pair_capped" it limits only the hours a model is calibrated on, so with `MODEL_CALIBRATION` at "all_events" as well it usually changes nothing |
| `MODEL_CALIBRATION_SHARE` or `MODEL_MIN_CALIBRATION_EVENTS` | Every kind. While `MODEL_CALIBRATION` is "all_events", only if some month has too few events to be calibrated on all of them, since that month uses its newest ones |
| `MODEL_CALIBRATION_FOLDS` or `MODEL_LEAST_SLOPE` | Every kind, while `MODEL_CALIBRATION` is "all_events"; otherwise nothing |
| `MODEL_LAST_STEP_PULL`, `MODEL_RESHAPED_LIMITS`, `MODEL_RESHAPE_LEAST_PRICE`, `MODEL_RESHAPE_LEAST_HOURS`, `MODEL_RESHAPE_SCORE_PULL` or `MODEL_RESHAPE_SCORE_PARTS` | Every kind (the pair models alone for `MODEL_RESHAPED_LIMITS` and `MODEL_RESHAPE_LEAST_HOURS`), while the setting that uses it is on; otherwise nothing |
| The names in `MODEL_RESHAPED_COLUMNS`, or their order | Every pair model, while `MODEL_RESHAPED_INPUTS` is on. New wording for a column trains nothing |
| The names in `MODEL_CONTRACT_RESHAPED_COLUMNS`, or their order | Every single-contract model (one that forecasts a single contract), while `MODEL_RESHAPED_INPUTS` is on. New wording for a column trains nothing |
| `MODEL_CONTRACT_GROUP_OVERLAP_HOURS` | Every single-contract model |
| `MODEL_MIN_TRAIN_CONTRACTS` | Nothing, unless the saved run left the single-contract models out because a month had too few contracts: lowered far enough, it adds them. Raised above what some tested month has, it leaves none of them trained, so the update refuses. Only a full backtest gives results at that value |
| `MODEL_EQUAL_AVERAGE` turned on | Nothing; the average is added |
| A new kind of model | That kind, and the average when it is on and the kind forecasts pairs |
| The version of a training library, or a bug-fix release of Python (3.11.9 to 3.11.10, say) | Every kind |
| A number in `MODEL_TRAINING_VERSIONS` | That kind, its single-contract model, and the average when it is on |
| Nothing, but the saved forecasts do not match their checksum or have none yet | Every kind's final model. Every forecast is made again too, from the months' models it kept |

It cannot tell that you changed how the pair database is worked out: `PAIR_NET_BUYING_MIN_TRADES`, `PAIR_VOLATILITY_MIN_SHARE`, `PAIR_PACE_MIN_DAYS`, `PAIR_FEATURE_MAX_CARRY_HOURS`, `PAIR_FEATURE_QUOTE_RANGE`, or the code of `pair_features.py`, `event_types.py` or `pair_db.py`. **Run a full backtest after such a change.**

### When it needs a full backtest

Before adding anything, it works out saved results again with today's code, and they must match exactly. If it cannot go on, it stops (exit 2), gives the reason and the command to run, and never starts a full backtest itself. A full backtest is needed when:

- the code that finds, ranks, sizes or scores trades has changed;
- there are new days of data;
- a model was removed (a single-contract one too), or the average was turned off;
- you moved to a newer Python, such as 3.11 to 3.13;
- a model that did not change comes out differently;
- you trained by hand with changed settings, or while the saved forecasts did not match their checksum or had none yet, which replaced the forecasts of your last full run;
- you changed `MODEL_WEIGHT_MIN_LIFE_HOURS`, `MODEL_TEST_SAMPLE_ROWS`, `MODEL_TEST_SAMPLE_CONTRACT_ROWS`, `MODEL_SEED`, `MODEL_PAIR_ROW_CAP`, `MODEL_RANGE_LEVEL` or `MODEL_MIN_TRAIN_PAIRS`, or a setting like the last two, which decide the scores' ranges and when testing starts;
- you changed `MODEL_ROW_WEIGHTS` or `MODEL_SIZED_TO_EVENTS`, and the saved backtest has results for single-contract models: those are trained only with both as shipped;
- the last full run left out results the models' menus need, for example with `--no-rebalance-sweep`. When only a later rebuild of the page left them out, `--dashboard-only` without those flags is enough.

If only the page is out of date, it asks for `--dashboard-only` first. If a stopped page build left a folder behind, it names what to delete.

### Files it asks you to delete

Do what the message says, in its order. The usual cases:

- **`pair_data.sqlite`**, before a full backtest, when a number in it may be wrong or another program left a file beside it. A full backtest that cannot rebuild it would go on with the old one.
- **A file ending in `-journal` or `-wal`** beside `pair_data.sqlite` or `models/predictions.sqlite` is what a killed program leaves. Close any program that has the file open and run the update again. If it is still there, delete what the message names. For the pair database that includes the database itself, which may be half changed. For the forecasts it is only the file beside them.

The saved forecasts (`models/predictions.sqlite`) never have to go: every training compares them with their checksum (`models/predictions.sha256`, a fingerprint of the whole file) and makes them again when the two do not match. Do not delete them without need, because this command compares with them and would then need a full backtest.

If the message says to run the update again first, delete files only if it then stops the same way.

### If it stops part way

Your saved backtest and its pages stay as they were, with two exceptions that the message names: it may first have finished an earlier update, or it was stopped while putting its new files in place. Fix the cause, such as a full disk, and run it again; it finishes or starts over by itself.

- If the models were already trained, the Trading tab lists the new file before any page shows its results. Follow the message before you choose it.
- The `.new-models` folder holds a stopped update's work. You can delete it after a full backtest has finished.

### What the pages say afterwards

- Both tabs name the newer models above the results, for example "Neural network retrained December 26. Everything else is from the full run of December 25." The line stays until the next full backtest.
- That line names every model when the saved forecasts did not match their checksum, or had none yet, because the training then made every forecast and final model again. `kalshi_model_lab.log` says so.
- If it names a model that neither this nor a change of yours explains, a number in the pair database may have gone bad. Delete `pair_data.sqlite`, then run a full backtest. (It is harmless if an update stopped after its training and you then put a setting back.)
- If the two tabs ever show different results, `--dashboard-only` brings them back in step.
- "Older version saved" means your live settings use an earlier file of a model that has been trained again. Live runs keep using that exact file until you choose another on the Trading tab.

## Models

```bash
python3 -m kalshi_betting.model_lab               # train without a backtest
python3 -m kalshi_betting.model_lab --show-pins   # list the model files a live run could use
```

Eight models forecast the chance that a pair pays, from one hour's prices, volumes and other facts in [the pair database](#the-pair-database):

- **Four pair models** forecast it directly: a logistic regression (shown as "Logit"), a random forest, XGBoost and a small neural network.
- **Four single-contract models** use the same four methods ("Logit (single)" and so on), but each forecasts the chance that one contract settles YES. A pair loses only when its later contract settles YES and its earlier one does not, so the pair's chance of paying is 1 less the later contract's chance plus the earlier one's. With 0.60 for the later contract and 0.50 for the earlier one it is 0.90.

Each tested month has its own models, which learned only from pairs, or single contracts, whose outcome was known before that month began. A final model of each kind then learns from all of them, and that is the file a live run can use (see [Turn on model trading](live-trading.md#turn-on-model-trading)).

### Training

Every full backtest trains the models after it rebuilds the pair database, so the first command is only for training without a backtest. It asks Kalshi for nothing. `--db PATH` reads another database, and `--out DIR` writes to another folder than `models/`.

- **Training picks some of the settings itself.** For logit, XGBoost and the neural network, training tries each combination of the values in `MODEL_TUNING_GRIDS`: each learns from older events and is scored on the newest ones, which hold at least a fifth of the pairs, or single contracts, the model may learn from. The model is then fitted with the one `MODEL_TUNING_RULE` takes: as shipped, the one that forecast those newest events best. The random forest has nothing to pick. No pick reads the month its model is tested on, and each pick is written in `kalshi_model_lab.log`. [The notes](../claude/known-gotchas/pair-data-and-models.md#how-a-models-settings-are-picked) give the rules and the limits.
- **When nothing can be picked,** the model keeps the settings `config.py` gives its kind, and the log says why. That is every model with `MODEL_PRICE_START` at `False`, `MODEL_CALIBRATION` at "newest_events" or `MODEL_SIZED_TO_EVENTS` at `True` (see [the switches](#switches-that-change-how-the-models-learn)). With those three as shipped it can still be a single model, such as one with too few events to hold some back.
- **A single-contract model needs enough contracts to learn from:** at least 300 settled ones on 100 events before every tested month. When one month has fewer, that model has no results in the run, and the log and the Models page say why. The pair models are not affected.
- **Time and memory:** calibrating on every event (`MODEL_CALIBRATION` at "all_events", as shipped) fits each model six times in place of once, and picking settings adds a fit for each choice tried. A first training takes about an hour or two (an estimate). Measured offline in steps, eleven of the twelve tested months of 2026 took about 51 minutes together for all eight models, and the final models 5 to 9 minutes more; memory peaked at about 2 GiB (on a database built from saved prices, with about a quarter of the single contracts a full download stores and no one-minute prices). With nothing to train, a run over all twelve months took about 4 minutes. Later runs train only what changed, and the final models whenever there are new days of data or the pair database has a new format.
- **What it writes:** each kind's final model file, `manifest.json` (the list of them), `predictions.sqlite` (the forecasts), `predictions.sha256` (their checksum) and each month's models. Progress goes to `kalshi_model_lab.log`.
- **If the forecasts no longer match their checksum,** because the file was damaged or another program changed it, the next training says so and makes every forecast and every final model again, which adds only minutes. The same happens once in a folder that has no checksum yet. In such a folder run a full backtest or `--new-models-only` first, not this command: it replaces what `--new-models-only` compares with, which then needs a full backtest.
- **Exit codes:** 0 when at least one kind has a final model, 1 when none has or the training failed.
- **In a backtest,** a training that fails is one WARNING. The backtest goes on, and the Models page gives the reason. The same happens when another training is writing the folder. If the pair database could not be rebuilt, the models learn from the old one, and the log says so.

`--show-pins` trains nothing. For each kind it prints the newest file that passes the model check, as a ready `--model='...'` argument for `main.py`, or says why there is none. The check is that the file is unchanged and that the libraries are the versions it was trained with. **That argument trades real money in a production run without `--dry-run`.**

### Switches that change how the models learn

These are settings in `config.py`. Changing any of them but the average trains every model again; changing back uses the earlier models again. The single-contract models are built for the shipped values of `MODEL_SIZED_TO_EVENTS` and `MODEL_ROW_WEIGHTS` only: with either changed they are not trained, and the Models page says so. A saved backtest that has their results then [needs a full backtest](#when-it-needs-a-full-backtest) in place of an update.

| Setting | As shipped | What the other choice does |
|---|---|---|
| `MODEL_PRICE_START` | `True` | `False` uses the model's own forecast, calibrated. With `True` each forecast starts from Kalshi's price and moves away only as far as other events support, so a model that adds nothing gives the price back |
| `MODEL_CALIBRATION` | `"all_events"` | `"newest_events"` calibrates each model on its newest events only, which it never learns from, and trains one model in place of six |
| `MODEL_SIZED_TO_EVENTS` | `False` | Simpler models, sized to the number of events, where each pair counts about once |
| `MODEL_ROW_WEIGHTS` | `"hour"` | Every hour counts the same, so long-lived pairs weigh more. The other choices give each pair about one vote |
| `MODEL_EQUAL_AVERAGE` | `False` | Adds one more forecast, "Equal average", the plain average of the four pair models. It is missing when any of the four is |
| `MODEL_RESHAPED_INPUTS` | `True` | `False` goes back to the columns as the database stores them |

- **Reshaped inputs** are easier to learn from: a missing bid counts as $0, very large counts are drawn in, columns that say the same thing are merged, and a pair's categories and tags become two scores of how similar pairs did against their price. A single-contract model gets the same from its contract's own columns, named `own_…`, except that a missing YES bid counts as 1 cent in its price (and as $0 in its width). The Models page explains each column. No accuracy test has compared the two forms yet.

### Columns that are always on

Every pair model also reads 44 columns that no setting turns off, and a single-contract model those of them that its one contract has: its net buying, its own volatility and the kind of event. No accuracy test has been run on them.

- **Net buying:** whether each contract's trades in the last 7 days were mostly bought on the YES or the NO side, and the difference between the two. Empty with fewer than 5 trades.
- **The other deadlines:** how the pair's price gap compares with the pace that the neighbouring deadlines' prices suggest. Empty when Kalshi listed no later deadline within 31 days.
- **Volatility:** how much contract A's price, contract B's price and the gap between them jumped from one minute to the next, in dollars, over the last hour, day, 7 days and 30 days. 0.002 means a usual minute's move was about 0.2 cents away from the average one. An offer that comes or goes can count as a jump, so a high figure does not prove that people were trading. Empty when fewer than half of the window's moves are known. An hour whose one-minute prices are all missing, or do not end on its hourly price, is incomplete, so its moves count as not known.
- **Recent against usual volatility:** the last hour's volatility as a percent of the last day's and of the last 7 days', and the last day's as a percent of the last 7 days', for each price and the gap. Above 100 means it has been jumpier than usual lately. Empty when the price never moved in the longer time.
- **The kind of event:** sixteen kinds, such as an IPO or a bill becoming law, and who decides when it happens: one person or company, a group, or no one. Fixed rules read these from the titles, so a few are wrong and some questions get none. A kind found on fewer than 5 events is left out.

A live run whose model reads these columns also reads each scored contract's trades, its one-minute prices of the last 30 days and, for a pair model, the later deadlines' prices. The one-minute prices take up to 9 requests a contract, so such a run takes longer.

### Two tests of the training choices

Both train on past months and score what your saved settings would have bought. They change no setting and save no model. **Run them only when no backtest is running:** they are heavy, and they do not check for one. `caffeinate` keeps the Mac awake.

The first compares the choices of `MODEL_ROW_WEIGHTS` and writes its report to `model_weight_test/`:

```bash
caffeinate -ims nice -n 10 python3 -m scripts.model_weight_test --db pair_data.sqlite --settings live_defaults.json
```

The second asks whether changed models beat Kalshi's own price, by default from January to November 2026. It needs the forecasts of a training on the same database, and writes to `model_accuracy_test/`:

```bash
# For information only: trains nothing
python3 -m scripts.model_accuracy_test --db pair_data.sqlite --settings live_defaults.json --forecasts models/predictions.sqlite --blend-only
# The real test
caffeinate -ims nice -n 10 python3 -m scripts.model_accuracy_test --db pair_data.sqlite --settings live_defaults.json --forecasts models/predictions.sqlite
# The average of the four changed models: only after the real test passed
caffeinate -ims nice -n 10 python3 -m scripts.model_accuracy_test --db pair_data.sqlite --settings live_defaults.json --forecasts models/predictions.sqlite --average
```

- **Expect a no.** In a check on made-up data, a model with a modest real edge passed only about 6 times in 100.
- **After a yes,** add `--new-since YYYY-MM-DD` with the day of the try that passed. It scores the winner only on events whose results came in after that day.
- **The same months can bear six tries in all,** and two were used before this test existed. Running the real test again counts as another try when your saved buying rules have changed: the single k, the spread band, the tier floors, "Skip if closing within" or the exclusions. So does testing other months, newer data or another way of training.
- **Share only the reports** (`.md` files). Other files in both folders hold your own settings and every purchase.
