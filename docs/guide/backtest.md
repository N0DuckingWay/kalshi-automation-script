# Backtest and its pages

Part of the project's guide; [README.md](../../README.md) is the overview. Where this page cites `CLAUDE.md` (a decision record, a DR-number or a section such as Key Patterns), it means the project notes: `CLAUDE.md` and the files under `docs/claude/`, where `grep -rln '<words>' docs/claude` finds the paragraph.

### Backtest

```bash
python3 -m kalshi_betting.backtest
```

Runs from 2024-01-01, starting from what your Kalshi account is worth now, pairing same-event ladders at the configured switch (on by the 2026-09-26 decision). The starting balance is the account's portfolio value — its cash on every shard plus what Kalshi says its open positions are worth, the figure live runs size their trades on — read once from the production account before anything is fetched; the simulation holds it all as cash. When Kalshi's reply has no readable positions value the cash alone is used, with a WARNING. If the balance cannot be read (no network, bad credentials), or what it reads comes to nothing (an account worth $0, or no cash beside a positions value that could not be read), the run stops before the fetch with the reason on the terminal (exit 1); `--balance DOLLARS` starts from an amount of your choosing and makes no balance read. A starting balance below the $50 a live run needs before it trades (`config.MIN_BALANCE_CENTS`) draws a WARNING, since the backtest trades from it anyway. The log's `Starting balance` line and the dashboard's header say where the amount came from, e.g. `Starting balance: $500.00 (the account's value at 2026-10-02 21:30 UTC: cash $300.00 + open positions $200.00)`. Unlike a live run, the backtest does not check the positions value against the contracts held: it risks no money, and both parts are shown. Results are cached in `backtest_cache/`. The run ends by pointing at `backtest_dashboard.html` and at how a scenario on it becomes the live defaults, or is traded: run `./start_dashboard.sh` (it starts the live dashboard, whose Backtest tab is the page, and the defaults server), then choose the scenario on the Backtest tab's filter bar, which the Trading tab follows, and use the Trading tab's Confirm and save or Confirm and trade button (see [The Trading tab](live-trading.md#the-trading-tab)).

Options:

```bash
python3 -m kalshi_betting.backtest --start-date 2023-01-01 --balance 50000   # start from $50,000 instead of the account's value (no balance read)
python3 -m kalshi_betting.backtest --no-cache   # instead of reading the disk cache, put the assembled market list together again and fetch every candle again, and the same for the pair database's rebuild (its own market list and candles, so the candles of markets both use are fetched twice)
python3 -m kalshi_betting.backtest --latest-data   # bring a market list put together earlier today up to the minute first (a second backtest on one UTC day otherwise reuses the first one's list); it replaces the saved list, which can stop another backtest still reading it; not with --no-cache
python3 -m kalshi_betting.backtest --max-horizon-days 14
python3 -m kalshi_betting.backtest --interval-discount 0.60   # override k for this run only
python3 -m kalshi_betting.backtest --rank-by win-profit      # buy each Monday's pairs in order of what a win earns, as backtests did before 2026-12-23 (default: expected, the expected return on the money at risk; docs/claude/known-gotchas/pair-choice-and-k-by-days.md)
python3 -m kalshi_betting.backtest --no-sweep   # skip the k-grid re-simulation (the dashboard filter bar's k select offers one point; one k column in the scenario explorer)
python3 -m kalshi_betting.backtest --same-event-ladders     # force same-event deadline ladders ON for this run (the configured default)
python3 -m kalshi_betting.backtest --no-same-event-ladders  # force them OFF for this run (the rule before the 2026-09-26 decision)
python3 -m kalshi_betting.backtest --no-scheduled-close     # read every settled market's realized close for this run (default on: the scheduled close a live run saw, from a rule learned per series from backtest_cache/scheduled_closes/)
python3 -m kalshi_betting.backtest --stale-quote-hours 48   # an entry, a sale or a Kelly trim needs each market to have traded or moved its quote within 48 hours of the checkpoint, for this run (default 24: config.BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS)
python3 -m kalshi_betting.backtest --no-stale-quote-check   # trade on a quote however long it has been unchanged, for this run
python3 -m kalshi_betting.backtest --max-volume-share 5      # a buy or a sale takes at most 5% of the contracts each of its markets traded in the next day, for this run (default 10%: config.BACKTEST_MAX_VOLUME_SHARE; it reads hours a live run cannot see and only makes trades smaller)
python3 -m kalshi_betting.backtest --no-volume-cap           # hold trades only to the modeled book, for this run
python3 -m kalshi_betting.backtest --buy-min-days-to-close 3  # "Skip if closing within" 3 days for this run: buy or add to a pair only at a Monday checkpoint at least 3 days before both its markets close (each market's scheduled close where known, else 00:00 UTC of the last day its wording names, never the close Kalshi recorded; N is 0 for off, 3, 7 or 14; default 7: config.BUY_MIN_DAYS_TO_CLOSE_DEFAULT)
python3 -m kalshi_betting.backtest --no-buy-min-days-to-close  # buy however soon a market closes, for this run
python3 -m kalshi_betting.backtest --spread-min 0.30 --spread-max 0.60   # primary scenario's time-series spread band (backtest only)
python3 -m kalshi_betting.backtest --no-band-sweep           # skip the spread-band grid (and its tier-floors-off runs); the dashboard's scenario explorer has nothing to show, and its filter bar offers the primary band only, with the Tier floors select disabled
python3 -m kalshi_betting.backtest --no-cap-sweep            # skip the per-trade size-cap sweep: the dashboard offers config.BUDGET_FRACTION only (smaller, faster page)
python3 -m kalshi_betting.backtest --no-rebalance-sweep      # skip the dashboard's "Rebalance" and Min. price movement selects (their simulations run only while the dashboard is built, so this makes that step faster and leaves both selects disabled)
python3 -m kalshi_betting.backtest --no-move-sweep           # keep "Rebalance" but skip the dashboard's Min. price movement select (add to or trim a held pair only once its total price has moved a chosen number of cents, up or down, since the last trade on it; simulated only while the dashboard is built)
python3 -m kalshi_betting.backtest --no-maturity-sweep       # keep "Rebalance" but leave out its "Rebalance until" choices (rebalance only while the later market closes at least 1 or 7 days away; simulated only while the dashboard is built; skipping them leaves the dashboard's "Rebalance until" select shut)
python3 -m kalshi_betting.backtest --no-wait-sweep           # keep "Rebalance" but leave out its other waits after a trade (1, 2 and 3 days beside the run's own 7; simulated only while the dashboard is built; skipping them leaves the dashboard's "Wait after a trade" select shut at 7 days; a live run waits by its own saved rebalance_wait_days)
python3 -m kalshi_betting.backtest --no-close-sweep          # skip the other "Skip if closing within" choices (every one of config.BUY_MIN_DAYS_TO_CLOSE_CHOICES but the run's own: the pairs each would buy, found during the run, and each scenario at it, simulated only when a report reads it; the backtest page's "Skip if closing within" menu shows them)
python3 -m kalshi_betting.backtest --no-category-k-sweep     # skip the per-category k option (DR-81; docs/claude/known-gotchas/per-category-k.md). By default the run builds a table of k for each Kalshi category in each band of mid spread from its own candidates (found with the tier floors off, spread band 0-1 and "Skip if closing within" off, each filed under its category by the /series listing; with no listing, one WARNING and no table) and, when config.CATEGORY_K_MIN_TABLE_CANDIDATES (100) of them have settled before its last Monday, simulates four runs during the run (Rebalance no, and Rebalance yes until maturity, 1 day and 7 days before it) at the saved live defaults' size cap and, for the three that rebalance, their wait after a trade (the run's own without them), each Monday at a table built only from the candidates settled before it (the table of every candidate until 100 have), and scores the table's forecast against the run's single k (Brier score and log loss). One INFO line gives the results, kept in the saved run as BacktestSweep.category_k; the backtest page's Per-category k Table section shows the table, its counts and its forecast scores, its filter bar's Per-category k menu shows the four runs' results at Yes (on a page that can show every value they held), and when the four runs exist the build that writes the page also writes the table beside it as k_table.json, which the Trading tab offers and no live run reads. Skipping it saves those four simulations and, when no other family found the entries under those rules, one more entry pass; the page then has no such section, and the run removes an earlier run's k_table.json
python3 -m kalshi_betting.backtest --no-sell-sweep           # skip the dashboard's Sell and Min. days to maturity selects (their simulations run only while the dashboard is built, so this makes that step much faster and leaves both selects disabled)
python3 -m kalshi_betting.backtest --workers 4               # simulate the dashboard's Rebalance, "Skip if closing within" and Sell menus in 4 worker processes (default: what this machine's cores and memory allow, at most 8, and the log says what limited it; 1 runs them in the main process; the page is the same at any count; --sell-workers is its old name)
python3 -m kalshi_betting.backtest --dashboard-only --no-resume  # rebuild the page from the last run, simulating every menu again even if an earlier build of it stopped partway (without --no-resume, --dashboard-only goes on from where that build stopped)
python3 -m kalshi_betting.backtest --no-pair-data            # skip rebuilding the pair database (pair_data.sqlite), which every full run otherwise does before its sweep
python3 -m kalshi_betting.backtest --no-models               # skip training the four models (and the replays of them that the Models page draws), which every full run otherwise does after the pair database's step and before its sweep
python3 -m kalshi_betting.backtest --pair-data-only          # rebuild the pair database, then the Pairs page, and stop: no account read, no backtest, no backtest page, no Data page, no Models page (exit 0 when written, 1 when not; --no-cache, --latest-data and --no-pair-page are the only other flags it uses, and the others are still checked for a valid value, then ignored)
python3 -m kalshi_betting.backtest --dashboard-only           # rebuild backtest_dashboard.html from the last full run, without running the backtest again
python3 -m kalshi_betting.backtest --dashboard-only --no-sell-sweep --no-rebalance-sweep   # the same, quickly: each --no-*-sweep flag drops that family from the saved run
python3 -m kalshi_betting.backtest --new-models-only          # after changing only the models: train and replay just the ones that changed and add them to the last full run's pages (see [Updating only the models](#updating-only-the-models))
python3 -m kalshi_betting.backtest --dashboard-only --accept-changed-simulator        # rebuild even though the simulator's code changed since the run (see below)
python3 -m kalshi_betting.backtest --no-pair-page            # skip the Pairs page (pair_data_page.html) a run builds after the Data page (also with --dashboard-only and --pair-data-only): a few seconds to a minute, by how many hourly rows the pair database holds
python3 -m kalshi_betting.backtest --no-model-page           # skip the Models page (model_dashboard.html, the live dashboard's Models tab) a run builds last, after the Pairs page, from the run's model results (also with --dashboard-only, from the saved run's results; --pair-data-only builds none): a few seconds to a minute
python3 -m kalshi_betting.backtest --no-eda                  # skip the Data page (eda_dashboard.html) a run rebuilds after its own page (also with --dashboard-only): its first build, or one after many new day files, reads each cached day file once and can take several minutes (about 10 on a full cache); later builds take seconds
```

**Rebuilding the dashboard without the backtest.** Right after the sweep, before the page is
built, every full run saves what it hands the dashboard to `backtest_sweep.pkl.gz` in the repo
root (gitignored; each run replaces it): the whole sweep with its lazy families, the start date,
the starting balance and where it came from, Kalshi's /series listing, the primary `k` and the
window's last day. `--dashboard-only` loads that file, reads the T-bill yields again and builds
the page with the same arguments, so a dashboard change can be checked, or a page build that
stopped part way finished, without fetching anything or asking Kalshi for anything. The page's
lazy cells (the size caps, Sell and Rebalance) are still simulated while it is built, so a full
rebuild takes as long as the run's own dashboard step; `--no-sell-sweep`, `--no-rebalance-sweep`,
`--no-move-sweep`, `--no-maturity-sweep`, `--no-wait-sweep`, `--no-close-sweep` and `--no-cap-sweep` drop that family (or that part of it) from the saved run first, giving the page a run with that flag would have built;
`--no-category-k-sweep` drops per-category k's results the same way (`BacktestSweep.category_k`,
whose table the page's Per-category k Table section shows; the run simulated their four runs
already, so no size-cap flag narrows them, and since a rebuild never removes `k_table.json`, an
earlier one is left beside the page, while a rebuild whose saved run holds the four runs writes
it again); and `--workers` applies. The flags that shape a run (`--start-date`, `--balance`, `--no-cache`, `--latest-data`,
`--max-horizon-days`, `--interval-discount`, `--no-sweep`, `--rank-by`, the ladder flags, `--spread-min`,
`--spread-max`, `--no-band-sweep`, the scheduled-close, stale-quote, volume-cap and "Skip if closing
within" flags, `--no-pair-data`, `--pair-data-only`, `--no-models` and `--new-models-only`) are refused with it; it never trains the models,
and the page keeps the saved run's model results. Because those lazy cells are simulated with
the code as it is at the rebuild, the file is stamped with a fingerprint of the simulator's code
(`backtester`, `strategy`, `scanner`, `depth_model`, `historical`, and the parts of `config.py` they
read; comments, docstrings and `dashboard.py` never count), and a rebuild after that code changed
is refused (exit 2): the run's own figures and those cells would come from two different versions
of the code. Run the backtest again, or pass `--accept-changed-simulator` to build the page anyway
(a WARNING names the files that changed). A missing file exits 2; one that cannot be read or loaded
exits 1, and so does one saved in an earlier format (before the one Rebalance family, before
the live category filter became a list of categories to exclude, before per-category k's results
were saved, or before each trade recorded the moment it paid out: run the backtest again). A failed save never stops a run: it logs a WARNING and deletes any earlier run's file,
which would no longer match the page. The file is a Python pickle, and loading one runs code, so
only rebuild from a file this program wrote.

**The pair database.** Every full run also rebuilds `pair_data.sqlite` in the repo root, after it
reads Kalshi's series listing and before its sweep: every potential time-series pair settled since
2024-01-01, one row per pair per hour (see `docs/claude/known-gotchas/pair-data-and-models.md`).
The rebuild reads the database's own list of settled markets (a cache file of its own, put
together from the cached day files the first time and brought up to date on each later day),
fills the candle cache for its markets, reads the trades of every market whose trades are not
saved yet (`backtest_cache/trades/`; the first rebuild has the most to read), and writes the new file beside the old one, swapping it in
only once it is complete. A failed rebuild is one WARNING: the old file stays, and the backtest
goes on with its exit code unchanged. So is a refused one: a candle fill that got no candles for
more than 5% of its markets (`config.PAIR_DATA_MAX_FAILED_SHARE`; most likely Kalshi failing or
limiting the requests), or a build that would keep fewer than 90% of the old file's pairs
(`config.PAIR_DATA_MIN_KEPT_SHARE`). `--no-pair-data` skips the rebuild. `--pair-data-only`
builds the two clients, reads the series listing, rebuilds the database and stops, exiting 0 when
it was written and 1 when not; it uses no other flag but `--no-cache` and `--latest-data` (the others are still
checked for a valid value, then ignored). `--no-cache` reaches the rebuild too: its market list is
put together again in full and its candles fetched again, so the candles of markets both the
rebuild and the backtest use are downloaded twice. No live run reads the database, and the
backtest's own simulations never do: model training reads it read-only (every full run trains
the models right after the rebuild, below, and `python3 -m kalshi_betting.model_lab` can train
them alone). The rebuild shares the backtest's caches. Its candle files
start at the later of 2024-01-01 and each market's open, so they can be wider than a backtest from
a later start date asks for; the backtest keeps only the candles inside its own window
(`backtester._candles_in_window`), so how wide those files are never changes its results. The
sweep's "Peak RSS" lines include the rebuild's peak memory (`--no-pair-data` measures the sweep
alone).

**The models.** Every full run then trains the four models (logistic regression, random forest,
XGBoost and a small neural network) on the pair database on disk, in a separate process whose memory
is given back before the sweep, into `models/` in the repo root, with progress in
`kalshi_model_lab.log` (see [Models](#models)). It trains on the database this run rebuilt, or the
old one when the rebuild was refused or failed, or the one `--no-pair-data` left, and its log line
says which. The first training on an empty `models/` folder took 503 seconds (about 8 minutes, at
most 1,270 MiB of memory) on the 3,209 pairs of 17 December 2026, and a training with nothing new
65 seconds, since a later run trains again only the month models whose data or settings changed,
and the four final models whenever the database's last day of data moved or the saved forecasts
do not match their checksum. The backtest then
replays each trained model, and the saved live settings, from each tested month, for the Models
page's results (`BacktestSweep.models`). No database file, a training that fails, or one refused
because another training run is writing `models/` is one WARNING: the backtest goes on with its
exit code unchanged, and the Models page lists the reason (those results keep it).
`--no-models` skips the training and the replays; `--pair-data-only` and `--dashboard-only` never
train. A full run ends by building the Models page from those results (see [Models page](#models-page);
`--no-model-page` skips it).

**How trades fill.** Kalshi keeps no historical order books, so the backtest builds
one. It fits a table of how many contracts typically rest near the best bid from the
snapshots that `python3 -m kalshi_betting.depth_model snapshot` saves (see
[Depth snapshot](#depth-snapshot-for-the-backtest)), then, for each trade, builds a book
for each market from that table, the market's 24-hour volume and the candle's own prices,
so the top of the book is the quoted price. The live sizing code (`scanner._enrich_pair`,
then `strategy.compute_trade`) walks it: a bigger trade pays a worse average price, and
the live caps, edge cut and fill-or-kill reach all apply. A sale walks the modeled bid
ladder the same way, at the checkpoint and at each daily check before it (each built from
that check's own 24-hour volume), and a position whose ladder at any of them holds fewer
contracts than it does is not sold that Monday. With no usable snapshot, or no volume data
for a market at that moment, a trade fills at the candle's top-of-book price, in any size,
and a sale at the bid, in any size (so does a sale at a bid below 1c or above 99c, which the table has no ladders
for); the log counts the trades bought that way, and the dashboard's header line says how many of the primary scenario's trades
walked a book (in red when no snapshot was usable at all). Results recorded before this
change filled every trade at one candle price, so none is comparable. As the live sizer
requires, `--interval-discount` must be above 0 and each size cap on the 5% grid.

**Every window runs through today.** A market that settled after Kalshi's
archive cutoff (which trailed today by about two months when this was written)
has no history on the archive's candlestick endpoint, so the backtest asks
Kalshi's live endpoint (`/series/{series}/markets/{ticker}/candlesticks`) for it:
first for a market that settled after the cutoff, and as the fallback after a 404
for any other. A window may therefore start at any date, before or after the
cutoff. The live endpoint's per-request limit is assumed to be the same
5,000 candles as the archive's (not verified), and the archive cutoff is still
reported, as information, in the log and under the dashboard's "Period:" line.

**Cached runs are brought up to date.** The assembled market list
(`backtest_cache/settled_markets_*.jsonl.gz`) holds no market that settled after
it was assembled, while the report's period always runs to today. A run on the
UTC day the cache was assembled (or last extended) reuses it with no network
call, unless it is given `--latest-data`, which brings it up to the minute. A run
on a later day always extends it: one read of the archive cutoff,
then the live endpoint's settled days from the cache's last, partial day through
today are fetched — reusing every day slice already on disk, and today's
markets so far when an [hourly data pull](scheduler.md#hourly-data-pull) saved them — and spliced in, in
the order a fresh assembly gives, and only the new markets' event titles are
resolved. A cache whose archive cutoff has since moved past its last day, or one
that records no cutoff (assembled before that was recorded), is re-assembled in
full; a failed cutoff read or a failed extension is a WARNING, and the cache is
then served as it was. The log's closing lines and the dashboard's header say
whether the corpus was assembled, extended, reused from earlier the same day, or
served as an earlier version that could not be brought up to date.
`--no-cache` still forces a full re-assembly. An extension costs every newly
completed settled day once (an
estimate, measured while combo markets were still read: an hour or two of
paging per full day of combo-heavy listings, with days fetched in parallel —
the 7-day window's seven days took 1 h 47 min), plus today's partial day; each completed day is then stored and shared by every
window.

`--interval-discount K` (`0 < K <= 1`) overrides the time-series interval
discount `k` for this backtest run only — it never reaches live trading, which
reads the saved live defaults' `k` unless `main.py`'s own `--interval-discount`
(a separate flag of a separate command) overrides it for one live run. Omit it
(the default) to run at the configured value,
`config.TIME_SERIES_INTERVAL_PROB_DISCOUNT`. `--no-sweep` skips the extra
re-simulation across `config.INTERVAL_DISCOUNT_SWEEP`; with the band sweep on
(the default), each band is simulated at the primary `k` only, so the scenario
explorer's heatmap has a single `k` column. The empirical-`k`
calibration measurement and its log/dashboard report are unaffected by either
flag — see the sizing bullet under [Strategy change (2026-09)](strategy.md#strategy-change-2026-09)
and CLAUDE.md for the full mechanism.

`--same-event-ladders` / `--no-same-event-ladders` overrides
`config.TIME_SERIES_SAME_EVENT_LADDERS` for this backtest run only. Omit both
(the default) to run at the configured value — on by the 2026-09-26 decision. Unlike
`--interval-discount`, it changes *which pairs exist* rather than how they are
priced, so it applies identically to every swept `k` and a run with it on is
**not comparable** to a baseline taken without it. It never reaches the live
finder, which binds that constant at import.

**`--spread-min` / `--spread-max` / `--no-band-sweep` — the scenario explorer
(backtest only; these flags never reach live trading, whose own band is the
saved live defaults', or `main.py`'s own `--spread-min` / `--spread-max` for
one live run).** By default — and on the live path until
the 2026-09-27 decision turned the tier floors off and set a 0–0.5 band — the
time-series finder's own directional price filter is the only gate on a
pair's YES-price gap (`pB − pA`): a floor tiered on the deadline gap, and no
ceiling. `--spread-min X` / `--spread-max Y` (each in `[0, 1]`) layer a
BACKTEST-only spread *band* on top of that for the **primary** scenario —
the floor is `max(deadline-gap tier, X)` and the ceiling is `Y`. The raised
floor also tightens the leg-price-sum ceiling to `1 − max(tier, X)`, exactly
as the live rule's entry floor sets `1 − floor` (`1 − tier` with the tier
floors on; `1.0` at the shipped floor of 0 with them off), so a band is
stricter than a YES-gap floor alone. Either flag may be given alone, and omitting both runs the configured
default band (`config.BACKTEST_DEFAULT_SPREAD_BAND`, `(0.0, 1.0)` — no band,
with the tier floors on: exactly the live rule until the 2026-09-27 decision,
and no longer the live rule since — the run's `Live time-series rule (saved
live defaults)` log line and the dashboard's `Live rule (saved live defaults)`
header line name the cell of the band sweep's grid that holds the saved rule:
on the seed values, band 0–0.5 with the tier floors off. Both lines also say
when the saved `k` or per-trade cap differs from the one this backtest sized
at, which is `config.py`'s, and with no usable live defaults saved they say none are
recorded). The resolved floor must be strictly below the
ceiling (a violation is rejected before anything is logged), and a ceiling at
or below a deadline-gap tier logs a WARNING that it empties that tier. The
band sweep is **on by default**, so a default run also re-simulates every
band of `config.SPREAD_BAND_SWEEP_FLOORS` x `SPREAD_BAND_SWEEP_CEILINGS` (36
bands) crossed with every swept `k` (13 values) — 468 scenarios, plus a
standalone time-series (ladders and cross-event together), same-event-ladder
and cross-event simulation per non-empty cell, a split-half out-of-sample
check, and, for every cell that traded at least one event, a re-simulation
excluding the single most concentrated event — computed over the *same*
fetch, pair extraction and candlestick set as the primary scenario (only the
entry-detection pass and the simulation are repeated per band, and only the
no-band band's entry pass scans every pair — once per tier setting, since
the tier-floors-off runs below have a no-band pass of their own: every other
band rescans just the pairs that entered there at its own tier setting,
which cannot change its entries because a band only ever tightens the entry
tests). An "All trades" cell is every entry at its
band (it is the run's actual result); a "Time-series" cell is every
time-series entry, ladders and cross-event together — and it is the one the
explorer's heatmap, banner and equity curve show, because the band and `k`
act on time-series pairs. The backtest simulates time-series pairs only, so
the two hold the same entries. "Ladders" and "Cross-event" split the
time-series entries further; every population is labelled on the page.
`--no-band-sweep` skips that grid, and the tier-floors-off runs below with
it: the primary scenario still runs, but the dashboard's "Scenario
Explorer" section has no scenarios to show, and its filter bar offers the
primary band only, with the Tier floors select disabled. The heatmap's
metric menu always offers eleven metrics, among them the Sharpe ratio,
`k̂ − k` (each band's pooled empirical `k̂` minus the column's `k`; it and
the `k̂` view are both red where `k̂` exceeds `k`, as on the cards), and the
Brier score and log loss of the forecast `k` × mid spread over the band's
qualifying pairs at the column's `k` (lower is better; `k̂ − k` checks only
that the forecast is right on average, these score it pair by pair). With
the size-cap sweep on (the default, `--no-cap-sweep` the opt-out) the
explorer also offers every per-trade size cap, each cap's figures simulated
as the dashboard is built and shipped in a block of its own. The explorer's
fragility banner — one per size cap — reports how many band x `k` cells were computed, what share of the
time-series cells had a positive return, and the split-half rank correlation
of their returns — the point being that the best of many correlated cells
overstates what you should expect, so read any cell with that banner on
screen rather than from one flattering cell (the banner's "best of N"
counts the cells that have a time-series entry, not the whole grid). A
split-half half with no entries reads "—" rather than a 0% return and is
left out of that correlation. One split date serves every cell — the median
entry date of the primary band's time-series entries (each pair's first
qualifying Monday, which no `k` moves; the lower of the two middle dates on
an even count) — so a half is empty
either when at least half of those entries share the first entry date (the
backtest log warns when that happens) or, at any other band or on the "All"
population, when all of that cell's own entries fall on one side of it. A
pair stays in the half its first qualifying Monday falls in, and a
first-half pair is simulated on its Mondays before the split only, so no
first-half trade is dated in the second period; a first-half pair whose
only Kelly-passing Mondays fall on or after the split trades in neither half.

**Tier floors off (backtest only).** With the band sweep on, every band
where a deadline-gap tier floor binds — a floor below a tier, which on the
shipped grid is floors 0, 0.20 and 0.25, 18 of the 36 bands — is entered and
simulated a second time with the two tier floors (0.15 for deadlines up to
15 days apart, 0.30 for 16–30) not applied. "Off" means the band's own floor
is the only floor: `pB − pA ≥ floor` and `pA + nB ≤ 1 − floor`, the
leg-price-sum ceiling staying tied to the floor exactly as it is for a band.
Nothing else moves: the 30-day deadline-gap cap, the band ceiling, the
live-quote and fee checks, the Kelly gate, same-event ladders and the
primary scenario are the same, and so is every tier-on figure
the run reports. At a floor of 0 both tiers go, leaving `pB > pA` (a Monday
whose spread is not strictly positive has no in-between mass to dispute and
is refused, a check that never bites with the tiers on) and the fee check;
at 0.20 and 0.25 only 16–30-day pairs can change; a band whose floor
is 0.30 or more enters the same pairs either way, so it is not run twice. The
tier-off cells come back beside the tier-on grid, same shape and same split
date, with their own `k̂` per band, at the run's own per-trade size cap —
and, with the size-cap sweep below, at every other cap too (a second, lazy
size-cap sweep over them, seeded from their own results). The dashboard's
filter bar shows them through its Tier floors select: set to off, each band
a tier binds at shows its tier-off "all" run at the `k` chosen — the trade
sections, the header's trade count, the `k̂` chart and the `k̂` cards all
switch to it, at every size cap (without the size-cap sweep, or if its
tier-floors-off half cannot be simulated, at the run's own cap only, and the
bar says any other was never simulated) — and the scenario explorer's own
Tier floors select follows it, switching to the tier-off cells at every `k`
and cap (with the tier floors off it refuses only a cap it holds no
tier-off data for, on its status line) —
while in the bar a band whose floor is
0.30 or more shows its one run under both settings, at every size cap. They have no flag of their own:
`--no-band-sweep` skips them with the grid. A tier-off result is the model's
own extrapolation below the tier thresholds — nothing about it reaches the
live bot, whose own tier floors are the saved live defaults' (off in the seed,
so on the seed values its band 0–0.5 cell here IS the live rule's entry rule;
`main.py --tier-floors` restores them for one live run).

Kalshi serves at most 5,000 hourly candles (~208 days) per candlestick
request and rejects a longer one with HTTP 400, so a ticker's price series —
requested from the later of `--start-date` and the market's own open — is
fetched in as many requests as its window needs and merged; a long window no
longer loses the markets that close late in it. (Until 2026-09-23 it did:
each window was one request opened at `--start-date`, so on the default
`--start-date 2024-01-01` every ticker closing more than ~207 days after the
start got no candles and could never enter.) One caveat: **Picking a
scenario changes nothing the live bot does by itself:** live trading reads its
own toggles — the tier floors and the spread band, `k` and the per-trade
cap, the category/tag filter, rebalancing, selling, "Skip if closing within"
and per-category k — from the saved live defaults
(`live_defaults.json`), and the ladder switch from `config.py`, never from a
backtest run, so applying a chosen scenario live is saving it as the live
defaults (with `./start_dashboard.sh` running, choose it on the Backtest
tab's filter bar, which the dashboard's Trading tab follows, then click
the Trading tab's Confirm and save), or, for one run, `main.py`'s matching flags (see
[Live trading toggles](live-trading.md#live-trading-toggles); leaving out Politics and Sports'
Hockey is `--exclude-category Politics --exclude-tag "Sports · Hockey"`,
which the filter bar's menus show as Politics ticked in the Exclude categories menu
and Sports · Hockey ticked in the Exclude tags menu). The scenario explorer itself is a backtest reporting feature:
`min_price_diff_for_gap()` layers the band's floor through its `spread_min`
keyword and drops the tiers only on an explicit `tier_floors=False`, and no
live module (`scanner.py`, `strategy.py`, `trader.py`, `main.py`) calls it,
a band helper or a toggle constant directly — the live spread rule reads
those toggles through one `config.LiveSettings` per run (see `CLAUDE.md`'s
`test_ast_live_path_reads_toggles_only_through_live_settings`; live sizing
and enrichment's affordability bound read `k` and the per-trade cap from
that same object, and with per-category k on, sizing reads each pair's `k`
from the table it holds and the bound the table's smallest `k`), and its
spread tests agree with the backtest's `_find_entry` on every spread
(`TestLiveBacktestSpreadParity`).

**`--no-cap-sweep` — the per-trade size-cap sweep (backtest only; live
sizing reads the saved live defaults' cap, through its run's `LiveSettings`,
unless `main.py --size-cap` overrides it for one run).** Every simulation above sizes a trade at most at the run's
own per-trade Kelly cap, `config.BUDGET_FRACTION` (a share of the checkpoint's
portfolio value, its cash plus every open trade at cost, and never more than
the cash left: 1.0, no cap, since the 2026-09-27 decision, 20% before it)
— the same per-pair cap live sizing applies, through the one
`config.pair_size_cap`. Each cap below is the cap for every pair the backtest
simulates (time-series pairs only), and "no cap" is no cap at all. The cap sweep is **on by default** and offers every other cap of
`backtester.SIZE_CAP_SWEEP` — 5% to 95% in 5% steps, plus "no cap" (full
Kelly; 100% is the same run, since Kelly's fraction never exceeds 1) — but it
simulates **nothing** during the run: the result carries a lazy
`backtester.CapSweep`, and each (band, `k`) cell is simulated at every cap
only when a report reads it, because keeping every band x `k` x cap x
population result would take gigabytes. Every cap at or above a result's
largest uncapped Kelly fraction (taken over every Monday a pair may be traded
on, not only the one it trades on) sizes its trades identically (each trade at
its Kelly fraction, whatever the cap), so those caps
share one simulation — the run's own result itself when its own cap is at or
above that fraction (always, at the shipped no-cap `BUDGET_FRACTION`), or else
the first larger cap's fresh simulation (a
result sized under a cap BELOW its own peak does not size as the larger caps
do). Over a walked book (see [Backtest](#backtest)) the cap also bounds how deep
the live code averages the book (so a higher cap can even give a smaller trade), so
each point also records `cap_free_from`, and only caps at or above the larger of that
and the peak share a simulation. The
dashboard is that report: its filter bar's Size cap select offers
every cap, so building the page reads — and simulates — every cell, which
adds to the dashboard phase's time and page size. The tier-floors-off runs
above get a size-cap sweep of their own, seeded from their own results and
read the same way (one never seeds the other's cells), so every tier x band x
`k` x cap scenario the page offers is a real simulation; reading every
tier-off cell of the test suite's golden fixture at every cap took about
15 s (7,134 cap results simulated, 10,650 shared; measured 2026-09-27,
under the one-open-trade-per-ladder rule). `--no-cap-sweep` returns no
cap sweep at all, and the dashboard then offers the run's own cap only (the
header says which). The grid lives in `backtester.py` rather than `config.py`
by the operator's instruction for this change.

#### Selling at a share of potential profit

**`--no-sell-sweep` — the dashboard's Sell and Min. days to maturity selects
(the simulation is backtest only; a live run sells at its own saved level by the same rule, see [Turn on live selling](live-trading.md#turn-on-live-selling)).** The filter bar's Sell
select offers "no selling" —
every position held until its markets pay out, as the run simulates it — and a
level from 80% to 100% in steps of 1% (`config.TAKE_PROFIT_LEVELS`; with the
Sell select on, a backtest refuses, before it fetches any market data, levels
that are not distinct shares above 0 and at most 1). At a level,
a position (a pair; in the simulator, with every trade that added to it, though
the dashboard's Sell runs never add) is sold whole at the
first weekly checkpoint (Monday 09:00 Pacific; the backtest sells only at its weekly checkpoints,
while live runs come every hour) where its **realized profit**
has stayed at or above that share of its **potential profit** for 3 days in a
row (`config.TAKE_PROFIT_HOLD_DAYS`):

- realized profit = what selling it then would return − what it cost: each
  market's contracts sold down a modeled bid ladder that starts at the bid of the
  side held (one minus the other side's ask, on an hourly candle that ended within
  the hour before the checkpoint), at the average price reached, less Kalshi's
  taker fee on that sale (with no depth snapshot, no volume data for the market
  at that check, or a bid below 1c or above 99c, the sale is that one bid, in
  any size) — a leg whose market has already paid out counts at its payout, with no
  fee — less the contracts' cost and the entry fees;
- potential profit = what it pays in a win (its contract pairs at $1 each) −
  what it cost.

**Days in a row.** The position is checked once a day, 24 hours apart, the
last check at the checkpoint where it is sold. That check reads the bids there,
as above; each earlier check reads the last quote of the 24 hours before it,
and walks a ladder built from the trading volume of those 24 hours (a leg whose
market has paid out by then counts at its payout). A level reached at the
checkpoint alone, a day below it, or a day with no quote holds the sale back to
a later checkpoint, so a price that jumps for a moment does not trigger a sale.
`TAKE_PROFIT_HOLD_DAYS` is a whole number from 1 (the checkpoint alone) to 7 (live selling reads the same setting, counting the days back from the run's own moment, and refuses any other value too);
with the Sell select on, a backtest refuses any other value before it fetches
any market data.

**A minimum of days before maturity.** The backtester can also hold back a
sale that comes too close to the end: `_simulate_at_discount(sell_at=…,
sell_min_days=N)` sells a position that has reached its level only while at
least N days remain before it **matures** — the day its last market stops
trading, i.e. the latest close date among its markets, counted in calendar
days from the checkpoint's date (the close dates are UTC on every Kalshi
timestamp, and the checkpoint's date is its UTC date). Nearer than that, the
position is not sold; since its days left only shrink, it is then held until
it pays out (unless, with `add_to_held` on in the simulator, an add-on brings in a
market that closes later). N is a whole number of at least 1 and needs a sell level;
without it (the default) there is no minimum. A minimum of 1 day is almost
the same as none: the two differ only when the position's last market closes
on the checkpoint's own UTC date or earlier. Every selling run records, for
each position it sells, the days it had left and its profit at each check
(`SweepPoint.sales`). The sell family carries every option of
`config.TAKE_PROFIT_MIN_DAYS` (1 to 7, 14 and 21 days), which a backtest
checks before it fetches any market data, and the dashboard offers them as
its **Min. days to maturity** select, right after Sell: "1 day" by default,
and shut while Sell says "no selling", since there is then no sale to hold
back. Its hover text gives the rule in full, and the summary line names the
minimum after the level ("… at 85% of its potential profit and at least 3
days before its last market closes").
One look-ahead to know about: the backtest's close date is the date a
settled market actually closed, so for an event decided early the backtest
sees maturity coming sooner than a live trader, reading the scheduled close,
would have.

**Sales come before purchases.** At each checkpoint the backtest first pays
out what settled, then makes its sales, then values the portfolio, and only
then buys — new pairs and add-ons to held pairs alike. So a sale's money is
there for that checkpoint's purchases, and every purchase there is sized on
the portfolio value after the sales.

A leg with no fresh bid at a checkpoint, or whose ladder at any of the checks
holds fewer contracts than the position, cannot be sold there, so its position
is held until the next one. A sold trade ends on the sale day at the sale's
value, and its cash is available from then. A position sold at a checkpoint is
not bought again or added to there; a time-series pair can be bought again on a
later Monday it qualifies on. The checkpoint's check and the sale use the same
value; the equity curve still values an open position at the ask, as before.
The simulator lets selling and adding to held pairs combine: with both on, a
position is sold whole, its add-ons included, and a position not sold may still
be added to. The dashboard's sell family never turns adding or trimming on,
though: its Sell select is set to "no selling" and shut while Rebalance is yes.

Like the size-cap sweep and the Rebalance family, the sell family simulates
nothing during the run.
`BacktestSweep.sell_sweep` (a `backtester.SellSweep`) holds the same entries,
and the dashboard reads every level and minimum of days of every scenario the
bar shows with Rebalance no (band, Tier floors
choice, `k` and size cap) after its walk, in worker processes (`--workers N`,
under "Worker processes" below). It simulates only the settings that differ
(`SellSweep.sold_grid`): a setting at which no position of a scenario's run
would have sold — its level never reached, or reached only nearer to maturity
than the minimum — is that run itself and shows the run's own data, and a
setting at least as strict as one already simulated, when every sale of that
run also meets it, is that run. Each new trade list is written as a file in
`backtest_dashboard_files/<build>/` beside the page, which the page loads when
that setting is chosen, so **keep the folder beside `backtest_dashboard.html`**:
copy or move the two together. Which file each setting shows is kept in the
page, one block per band and Tier floors setting (a band the tier floors never
bind at uses its tier-on block for both), which the page unpacks the first time
a level is chosen there. Each build deletes the folders of earlier builds once it
has replaced the page (never one another backtest is still writing). The
Scenario Explorer and the Interval Discount (k) section never follow either
select, the `k̂` figures do not depend on them, and the dashboard's Trading tab
follows the level and minimum shown as the live sell level and minimum of days
(or `off` for both under no selling). `--no-sell-sweep` skips the family and leaves
both selects disabled.

**Cost of the selects.** With 21 levels and 9 minimums the selects cover 189
settings per scenario, so the Sell part of a dashboard build — its time and
its folder of files — grows with the levels and minimums offered. Three
savings keep it below 189 simulations per scenario: settings no
position reaches, settings that repeat a run already simulated, and size caps
at or above a cell's sharing floor (its peak Kelly fraction, or over a walked
book its `cap_free_from` if larger) sharing one simulation. The build's closing
log line gives its real time, the simulations it ran, the ones it shared across
caps, the settings that repeated an earlier run, those that sold nothing, and
the files' total size. `--no-sell-sweep` skips all of it.

#### Worker processes

Most of a dashboard build is spent simulating three groups of menus: Rebalance
(with Min. price movement, "Rebalance until" and Wait after a trade), the other
"Skip if closing within" choices, and Sell. They are simulated in several
worker processes at once, one cell (a Tier floors setting, a spread band and a
`k`) at a time each, while the main process simulates the size caps. The page
and its files come out the same, byte for byte, whatever the number of workers.

`--workers N` sets the number, also with `--dashboard-only`. By default it is
the smallest of the CPU count less 2, 8, and how many 1 GB workers fit in the
memory left after 4 GB for the system and 3.5 GB for the backtest itself (8 on
a 12-core Mac with 16 GB); the log says which of them limited it. `--workers 1`
runs everything in the main process. The log names each finished cell, the time
so far and an estimate of what is left.

A worker that crashes costs nothing the first time: its cell runs again, alone,
at the end. A second crash costs only the menu it was working on and those
built from it, as a simulation that fails does. When no worker can be used, or
the code on disk changed since the run started, the main process does the rest,
but for any step that already ended a worker: that step would most likely end
the whole build, so the page goes without it, as it would for that one cell.

**Taking up a build that stopped.** Each finished cell is kept in
`backtest_dashboard_files/.kept-<run>-<code>/` until the page is written. If the
build stops (a crash, Ctrl-C, a restart of the Mac), run
`python3 -m kalshi_betting.backtest --dashboard-only`: it simulates only the
cells that were not finished, with the same T-bill rates, and ends in the same
page. The size caps, which the main process simulates, are done again. A folder
belongs to one saved run and one version of the code, so after a new full run,
or a change to any module, a build starts again. `--no-resume` starts again on
purpose, and `--workers 1` keeps nothing. The folder can hold many gigabytes; it
is deleted once the page is in place.

#### Rebalancing held pairs

**`--no-rebalance-sweep` — the dashboard's Rebalance and Min. price movement selects (backtest only; a live run adds to and trims held pairs by its own saved settings).** To rebalance a held pair is to bring it back to its Kelly size, the share of the portfolio value the Kelly rule gives it: at each day's check a pair with room below that size is topped up, and a pair that has grown past that size, or past the size cap, is sold down to it. The filter bar's Rebalance select offers "no" — a pair is bought once and held as it is, as the run simulates it — and "yes": the same scenario re-simulated with both steps on. Every simulation the family runs does both together. The simulator keeps adding (`add_to_held`) and trimming (`trim_to_kelly`) as two internal switches, so the tests of each step alone keep their figures, but no scenario turns one on without the other.

Like the cap sweep, the Rebalance family is **on by default** and simulates **nothing** during the run. The result carries one lazy `backtester.RebalanceSweep` (`BacktestSweep.rebalance_sweep`) over the run's band x `k` x size-cap grid (the run's own cap alone when the cap sweep is off), with the tier floors on and, over the bands a deadline-gap tier binds at, off. No eager run of the backtest rebalances, so each cell is simulated when the dashboard is built — the "all" population only, with no split-half or top-event checks — and ends its curves on the day the run's own curve for that cell ended. The run's figures, simulations and log lines are the same with the flag on or off, apart from the setting lines (`Rebalancing (backtest): …`) and one summary line. Reading every cell adds to the dashboard phase's time and page size; **a real 365-day page has not been measured with the family.**

A pair is topped up the way live sizing sizes an add-on: a pair with an open trade may trade again on a later day that passes every entry test (a later Monday, or a day between two Mondays: see below), with Kelly applied to the whole position, as a share of the portfolio value, the pair's open trades counted at market plus the fees paid for them.

**A rebalancing run checks held pairs every day.** A live run looks at the pairs the account holds at every scheduled run, so a run with the Rebalance family, or with per-category k's runs, gives every quote a checkpoint each day, at the entry checkpoint's time of day (09:00 Los Angeles), and its rebalancing simulations walk every day from the first candidate's to the last payout: each day, after that day's payouts, held pairs are checked for a trim and the portfolio is valued. New pairs are still bought on Mondays alone, and take-profit sales are still made on Mondays alone; a day between two Mondays on which a pair passes every entry test (the Kelly check at that day's quotes, and "Skip if closing within" on that day) may only add to that pair, or to a lone leg, already held, with every check an add-on has on a Monday, and a pair that passes on no Monday is never added to. The log's counts of stale and crossed quotes still count Mondays alone. A simulation that does not rebalance reads the same quotes on Mondays alone, where they hold what weekly quotes hold, so the run's own figures are those of a run without the family; `--no-rebalance-sweep` with `--no-category-k-sweep` keeps the weekly quotes. A daily walk visits seven times as many checkpoints as a weekly one, so the dashboard phase takes longer (not measured; an estimate made before the change put a real 365-day page at several times its weekly build time).

The size a pair may keep when it is sold down is worked out from that day's sale prices. The chance
the pair pays is the one a new trade of it would be sized with (for a
time-series pair, the only kind the backtest simulates, 1 − k × the mid spread
at that day's quotes). One contract pair's sale value is the best bid of each side held,
less the fee. Keeping a pair that could be sold for that value is the same bet
as buying it at that price, so Kelly's share for it is (chance − value) ÷
(1 − value), and the pair may keep the smaller of that share and the size cap,
as a share of the portfolio value. Anything above that is sold, the latest
purchase first, at the prices a modeled order book gives for that many
contracts; a thin book sells fewer. Because buying is sized on the asks and
selling on the bids, a pair between the two sizes is left alone.

A pair is trimmed only when the backtest holds exactly that pair (the same two
markets bought the same way round) and has a fresh bid on both sides of each
market still open. Once the earlier market of a time-series pair has paid out
$0, the later market still held (a lone leg) is trimmed the same way: the
paid-out market counts as its settlement price, so it adds nothing to a sale,
and only the open market's contracts are sold. Any other position with a
paid-out market (a time-series pair whose later market paid out first, or
one whose earlier side won) is left alone. Each added purchase
and each part sold is a trade of its own in the trade counts and tables. While
Rebalance is yes, the Sell select is set to "no selling" and shut (the two are
not simulated together). The dashboard's Trading tab follows the Rebalance
choice, with the Min. price movement shown beside it, as the live defaults'
`rebalance` and `min_price_move` (from a page without the Rebalance view the
bar passes neither, and the Trading tab's stay). The Scenario Explorer, the Interval
Discount (k) section and the k̂ figures do not follow the choice. A live run
trims by the same rule, lone legs included, when its saved `rebalance` is on,
but never a same-title pair (two identically worded markets are no pair
`scanner.held_pair_kind()` reads): see [Trimming a held pair to its Kelly
size](strategy.md#how-it-profits) under How It Profits, and [Turn on live
rebalancing](live-trading.md#turn-on-live-rebalancing).

A pair is also added to or trimmed only when at least 7 calendar days have
passed since the last trade on it: its purchase, an add-on, or an earlier trim
(`REBALANCE_MIN_DAYS_SINCE_TRADE` in `config.py`, the run's own wait; the test
is `config.rebalance_rested`, which reads the two dates and no schedule). Since
a rebalancing run checks every day, the wait decides on which day after a trade
a pair may next be rebalanced. The select's hover text names the number. Buying
a new pair never waits. A live run's add-ons and trims wait its saved
`rebalance_wait_days` ("Wait after a trade": 1, 2, 3 or 7 days), counted from
the last fill on any of the pair's markets in Kalshi's list of the account's
fills (a fill by hand counts), and need that list to reach back that far.

The simulator can also make an add-on or a trim wait for a price move
(`min_move` in `backtester._simulate_at_discount`, used together with adding to
or trimming held pairs). With a minimum set, a held pair is looked at for
trimming, and added to, only once its total price — the price of the side held
on each of its two markets, added — is at least that many dollars above or
below where it stood at the last trade on that pair: its purchase, an add-on,
or an earlier trim. A rise and a fall count alike. For a held market whose
partner has paid out (a lone leg), the price is that one market's. A trade
held back changes nothing at that run, but what a run goes on to buy can
differ, because the cash and the holding are not what they would have been.
Both prices are the asks the backtest already values an open pair at, read the
same way at both moments, so the gap between a market's bid and ask is never
taken for a move.

A backtest can also give a result for each minimum from 5c to 95c, in 5c steps
(`config.MIN_PRICE_MOVES`), for every scenario. Like the family itself,
nothing of it is simulated during the run: each is worked out only when a
report reads it. A minimum that would change nothing is not run again: if every
add-on and every trim a run made came after a move of at least that many
cents, up or down, the run with that minimum makes exactly the same trades, so
the earlier result is used under both names (`RebalanceSweep.move_grid`, whose
repeats are `SameMove`s). A scenario that neither adds nor trims is therefore
run once for all of them.

The filter bar's **Min. price movement** menu, right after Rebalance, picks the
minimum. Its options are "any" (no minimum: Rebalance as described above) and
every 5c step from "5c" to "95c" (10c is 10% of a $1 payout). The menu is open
only while Rebalance is yes; with it no the menu is shut and the page shows the
run without rebalancing. A minimum that changes nothing for a scenario shows the
same result as "any", or as the lower minimum it repeats. While Rebalance is
yes, at any minimum, Sell stays shut at "no selling", and the dashboard's
Trading tab follows the minimum shown ("any", or Rebalance no, proposes none). The
Scenario Explorer, the Interval Discount (k) section and the k̂ figures do not
follow the menu. `--no-move-sweep` skips these simulations and leaves the menu
shut, with a note saying so; Rebalance itself is still built.

The simulations run only while the dashboard is built, one per scenario and
size cap, sharing one simulation across the size caps that cannot change it.
A scenario in which nothing was added or trimmed shows the run without
rebalancing. `--no-rebalance-sweep` skips the family, and with it the minimums,
and leaves both selects disabled.

The family also carries each "Rebalance until" choice, 1 and 7 days before
maturity (`config.REBALANCE_MATURITY_DAYS`), at every minimum: a run that adds
to or trims a held position only while its later market closes at least that
many days away. A choice that would change nothing is not run again: if every
add-on and every trim a run made had at least that many days left (and passed
the minimum), the same result is used under both names
(`RebalanceSweep.maturity_grid`, whose repeats are `SameMaturity`s). The page
reads every one of them as it is built, which costs more wherever a position
rebalances in its last week. The filter bar's **Rebalance until** menu, right
after Min. price movement, picks one: "maturity" (no days limit: the run the
minimum shows), "1 day before" or "7 days before". Like Min. price movement it
is open only while Rebalance is yes, and a choice that changes nothing for a
scenario shows the same result as "maturity". The dashboard's Trading tab
follows the choice shown as `rebalance_min_days_to_maturity` ("maturity", or
Rebalance no, proposes no days limit), and when the saved live defaults have a
limit, a grey note after the Exclude menus says that "maturity" proposes
turning it off. The Scenario
Explorer, the Interval Discount (k) section and the k̂ figures do not follow
the menu. `--no-maturity-sweep` leaves the choices out and the menu shut;
`--no-rebalance-sweep` does too.

The family also carries every other wait after a trade a live run can be set
to (`config.REBALANCE_WAIT_DAYS_CHOICES`: 1, 2 and 3 days beside the run's own
7), at every "Rebalance until" choice and minimum. A wait that would change
nothing is not run again: if every add-on and every trim a run with a shorter
wait made came at least this many days after the last trade on its pair (and
passed the minimum and the days limit), the same result is used under both
names (`RebalanceSweep.wait_grid`, whose repeats are `SameWait`s). The filter
bar's **Wait after a trade** menu, right after Rebalance until, picks one, from
"1 day" to "7 days" (the run's own, selected when the page opens). Like the
two menus before it, it is open only while Rebalance is yes, and only on a page
that shows those two menus' choices; a wait that changes nothing for a
scenario shows the same result as the run's own. The dashboard's Trading tab
follows the wait shown as `rebalance_wait_days` (with Rebalance no it sends
none, and the Trading tab keeps its own, since a wait has no off), and when the
saved live defaults wait another number of days, a grey note says which wait
the Trading tab will propose. The Scenario Explorer, the Interval Discount (k)
section and the k̂ figures do not follow the menu. `--no-wait-sweep` leaves
the other waits out and the menu shut, with a note saying only the run's own
wait was simulated; `--no-rebalance-sweep` does too. A simulation of another
wait that fails is logged as a WARNING, and the menu then offers the run's own
wait alone.

**Feasibility pre-check (BS-11).** Before any network call, `_prepare_candidates()`
— the band- and `k`-independent preparation step `run_backtest()` and
`run_backtest_sweep()` both build on — first refuses, with an error, a
`config.SCHEDULED_RUN` that cannot serve as the entry checkpoint (its run time
falls on another date in UTC, or a clock change skips or repeats it, anywhere
from `--start-date` to ten years past today), then
checks whether the `[--start-date, today]` window contains at least one
entry checkpoint — a Monday, the run's weekday (the only day the replay ever
enters a trade). If not, it logs a warning and the run returns the same empty result the
zero-trade path already produces — instead of spending minutes fetching
millions of settled-market records into a cache that was always going to
produce zero trades.

`--max-horizon-days` only enters trades where the later-closing leg is within the
given number of days of the *simulated* entry checkpoint (each Monday evaluated
during the replay), not today's real date. Optional; omit for no limit.

The settled-market fetch is sharded into one slice per UTC day and fetched with
`SETTLED_FETCH_MAX_WORKERS` (default 8) parallel workers; each worker writes its
own completed slice to `backtest_cache/archive_days/` / `backtest_cache/live_days/`
and then releases it, so the day slices cost no memory however many days the
run spans. The current (partial) UTC day, which is never saved as a slice, is
filtered as it arrives and written to a private temporary file that disappears
with the run; when an [hourly data pull](scheduler.md#hourly-data-pull) saved the day so far, only what settled
since is downloaded, and the list is the same as without that file. The market records are never assembled in memory either: once
every slice is present, the slices are streamed off disk twice (once to count
the markets and collect the event tickers whose titles are resolved, once to
write every market into the assembled `settled_markets_*.jsonl.gz` cache), and
the backtester then streams that file on each of its own walks. The first walk
also counts every record that settled in the window and how many of them the
backtester's eligibility prefilter rejected, so the log reads "N eligible
markets of M records settled ..." instead of calling the survivors settled
markets; those counts are stored in the assembled cache, repeated when a later
run is served from it, and quoted on the backtester's own "Markets to analyze"
line, whose prefilter re-check then reports the zero it finds as expected
rather than as "skipping 0". What still
grows with the run is much smaller, because it holds strings rather than whole
records: the set of market tickers each of those two walks keeps to drop
duplicates, and the event tickers and titles being resolved. One record list
also remains: a sequential fallback's whole result if the sharded fetch ever
falls back to one. An interrupted fetch resumes at day granularity, and
`--no-cache` reuses the day slices (they cannot go stale — see CLAUDE.md), so a
refresh only fetches the current day plus any days not yet on disk. If a day
slice disappears or is damaged while it is being streamed, the run stops with an
error naming the day rather than continuing with a short corpus; re-running
refetches that day.

**Long-lived markets: every created-day is read.** Some markets are created
long before `--start-date` and settle inside the window ("Will GTA 6 be released
by Dec 31, 2025?", created 2023-11). The archive is ordered by creation time and
cannot be filtered by time, so the fetch reads one archive day slice per
created-day from `ARCHIVE_FIRST_CREATED_DATE` (2021-06-01, a month before the
archive's first market) up to the cutoff, and keeps the markets that settled in
the window. The days before a 2025-10-01 start are small — about 3,000 pages,
58 MB of slices, fetched in under 3 minutes on 2026-10-01 — and are reused
from disk like every archive slice until the cutoff moves. Each run also asks the archive once
whether it holds a market created before that first day, and logs a WARNING if
it does. A one-page-at-a-time walk below `--start-date` did this before
2026-10-01; it stopped after 50 pages in a row with nothing in the window and
missed long-dated markets, so assembled `settled_markets_*` caches built before
then can lack them: run the backtest once with `--no-cache` to rebuild them. The
sequential fallback, used only when cursor synthesis fails, still stops after
`ARCHIVE_MAX_BARREN_PAGES` (50) empty pages.

**Prefilter tag bump (P5): delete the old assembled caches by hand.** P5's
eligibility prefilter dropped a market that opened at or after
every Monday-09:00-UTC checkpoint it could be entered at (the checkpoint
before the v3 change below) — those dated from
`--start-date` to the day before its close. It used to compare the opening
DATE, so it kept markets opened later on a checkpoint Monday, which that
Monday's checkpoint can never enter: 30% of the 2026-09-17 window's cache, 59%
of the 2026-07-13 one. For the same settled records, trades and returns are
unchanged and only the eligible-market counts shrink; a re-assembled corpus can
still differ from an old one, as any two assemblies made at different times do
(see the prefilter gotcha in `CLAUDE.md`). Because the predicate names the
assembled cache, its tag moved from `monday-eligibility-v1` to
`monday-checkpoint-v2`, so every
`backtest_cache/settled_markets_*_monday-eligibility-v1.*` file is never read
again and is not deleted by any rebuild. None of them held a usable result: the
three that start before the archive cutoff (2026-05-01, 05-28, 07-13) were
assembled on 2026-08-03, before the subtitle fix, so they group strike-blind;
the one for 2026-08-29 is empty and more than a day old, which the cache lookup
of that day treated as a miss; and the other four start after the cutoff, so
they were 0-trade by construction (until 2026-10-02 the backtest had no candles
for a market settled after the cutoff). Take any before/after baseline you want
from them with
a checkout from before this change, then delete them. The next run of each
start date re-assembles its corpus from the day slices, which are unaffected.
For a window that starts after the cutoff that is one extra assembly, plus any
live day not on disk (the 7-day 2026-09-17 window: 2,382 s fresh against
1,040 s from its cache). For one that starts before it, it is close to a full fetch: on
2026-09-24 none of the archive day slices such a window needs was valid under
the current cutoff, and 35 of its 61 past live days were not on disk. That is
the rebuild the strike-blind caches needed anyway. It is not a complete fix
for them, though: the live slices for 2026-07-25..08-02, 08-29 and 08-30 were
also written before the subtitle fix and are reused unless you delete them
(see the subtitle-drift gotcha in `CLAUDE.md`).

**Prefilter tag bump (v3): the backtest enters at Monday 09:00 Los Angeles time.** The
backtest used to enter every trade at Monday 09:00 UTC; it now enters at
`config.SCHEDULED_RUN`'s instant — Monday 09:00 America/Los_Angeles, 16:00 UTC
under daylight time and 17:00 UTC under standard time — which was the weekly
scheduler's run time until 2026-11-10. The scheduler runs every hour
from 01:00 to 23:00 Pacific (`config.SCHEDULER_RUN_TIMES`), and the backtest still enters
once a week, at `config.SCHEDULED_RUN`. Two replays of the 365-day window on 2026-09-27 (band
0–0.5, tier floors off, k 0.80, cap 0.20) put the difference at roughly +78.4%
at 09:00 UTC against +26.3% at 09:00 Los Angeles. Measured exactly the same day
over one corpus assembled under the new prefilter, that cell went from +58.9%
(09:00 UTC) to +1.9% (09:00 Los Angeles), the primary cell from +116.4% to
+136.3%, and the pooled empirical k̂ (then measured on the YES-ask gap) from
0.891 to 0.958 (see the entry-checkpoint gotcha in `CLAUDE.md`). No backtest
result or dashboard from before this change is
comparable with one after it. The
eligibility prefilter now keeps a market only if it opened before the start of
some reachable checkpoint's candle hour, and the assembled cache is keyed by
the prefilter's version and the schedule together
(`checkpoint-v3-mon0900-America-Los_Angeles`), so editing `config.SCHEDULED_RUN`
re-keys it by itself. The backtest log names the checkpoint and the UTC times
it fell at over the window (`Entry checkpoint (backtest): Monday 09:00
America/Los_Angeles ...: 16:00/17:00 UTC in this window`), and the dashboard
header names it too. Two v2 caches are orphaned:
`backtest_cache/settled_markets_2025-09-24_monday-checkpoint-v2.jsonl.gz`
(841,311,284 bytes) and `settled_markets_2026-09-17_monday-checkpoint-v2.jsonl.gz`
(511,174,809 bytes). Other checkouts still on the v2 tag read them, so delete
them by hand only once none does. The new prefilter keeps everything v2 kept
and more (markets opened on a Monday between 09:00 UTC and the run), so the
next run of each start date re-assembles its corpus from the day slices, which
are unaffected, and fetches candles for the newly eligible markets.

Candlesticks are then fetched with `CANDLESTICK_FETCH_MAX_WORKERS` (default 8)
parallel workers, one independent request per ticker. Cache files are keyed per
ticker, so workers never contend for a path and any ticker already on disk is
skipped. Fetched sequentially this step ran at roughly 4.3 tickers/sec, which made
it the single largest cost of a backtest.

A ticker that settled after the archive cutoff is asked of Kalshi's live
candlestick endpoint first (see "Every window runs through today" above); the
log's `N of M tickers returned no candles` line counts the tickers neither
endpoint had candles for.

### Depth snapshot (for the backtest)

```bash
python3 -m kalshi_betting.depth_model snapshot [--markets N]
```

Saves live order books for the backtest's depth model, a table of how many contracts typically rest near the best bid. It sends read-only requests and places no orders. It samples about 2,000 open markets (`--markets N` for another number) and saves them under `backtest_cache/depth_snapshots/`, then logs how many ladders each cell of the table holds. The model is fitted to every saved snapshot, so more snapshots, especially ones taken near Monday 09:00 PT, make the table better. It reads with your production credentials. A backtest fits every saved snapshot before its fetch; with none usable it fills every trade at the top of the book (see [Backtest](#backtest)).

### Market details: capture closes and check the side data

```bash
python3 -m kalshi_betting.market_details capture-closes
python3 -m kalshi_betting.market_details check
```

Both are read-only and place no orders. `capture-closes` saves every open market's ticker, series and live close time under `backtest_cache/scheduled_closes/` (a few MB), so a later backtest can learn which field gives the close a live run sees (a series' rule is kept only when it reproduces every one of at least 20 distinct markets captured, from at least 2 events, and is applied only to a market whose latest-minus-expected expiration gap is one the rule saw); run it weekly. `check` audits the backtest's side caches (each market's details and trades) and the full hourly candle cache: a market's candle volumes, its trades and its own total volume should agree, each candle's open, high, low and close should be in order, and trade prices, settlement values and timing fields should be sound. It prints the counts and a few examples of each failing check, and exits 1 on any failure. A backtest fetches and checks the side data for its pair markets itself and logs one `Integrity check ... failing` line per check (see [Backtest](#backtest)).

### Data page

```bash
python3 -m kalshi_betting.eda [--workers N]
```

Rebuilds `eda_dashboard.html` (in the repo root, gitignored; the live dashboard's Data tab) from `backtest_cache/` without a backtest, and prints its path. Every backtest, and every `--dashboard-only` rebuild, also rebuilds it at its end, after the backtest page, with that run's k figures (`--no-eda` skips that; a failure there is one WARNING and changes neither the run's exit code nor the backtest page). The first build, or one after many new day files, reads each cached day file once and can take several minutes (about 10 on a full cache); later builds take seconds, and the log says how many files it is reading and how far it has got. If the worker processes have not finished after `config.EDA_BUILD_DEADLINE_SECONDS` (an hour) they are stopped and the files left are read by the next build. A worker spawned from a backtest also imports the backtest's own modules (pandas, plotly and the rest), about 145 MiB each, and a backtest starts at most 4 of them (`config.EDA_MAX_WORKERS`, and never more than its `--workers` count). The page describes everything the cache holds: an inventory of the cache folder; the market universe (markets settled per week by Kalshi category, share settled Yes, lifetimes, settlement lag, tick regimes and shards, with a Non-combo / Combo / All switch, Non-combo by default); price calibration (how a market's price 1 h, 24 h and 7 d before close compares with how it settled, by Yes ask or midpoint, with a Brier score by category; a price counts only where the Yes ask and Yes bid were at most 10c apart, a missing bid counting as 0, so one-sided quotes are left out); the deadline wording census, ladders per month and the k view (mid spread against how often the event fell in between, and k̂ with its 95% interval by gap band and category); data quality (how many records lack a subtitle, an event title or an open time); and a Terms dictionary. The first build reads every day file in the cache, once, and saves a small summary of each under `backtest_cache/eda_days/`; later builds read only the day files that are new or changed. It makes no request to Kalshi, and shows the k figures the last backtest saved (or says none has). `--workers` (default: one less than this machine's CPU count, at most `config.EDA_MAX_WORKERS`) sets how many processes count day files. A step that fails is logged to `kalshi_eda.log` and named at the top of the page, which is still written. The page loads Plotly from the same pinned copy as the dashboard. Reporting only: nothing in trading, sizing or the backtest reads it.

### Pairs page

```bash
python3 -m kalshi_betting.backtest --pair-data-only
```

The Pairs page is `pair_data_page.html` (in the repo root, gitignored; the live dashboard's Pairs tab), a report on the pair database (`pair_data.sqlite`): who pays, the spreads, how prices moved, volume, categories and tags, over time, every column, and how the columns relate. It is built by `pair_page.build_pair_page()`, which opens the database read-only, works every total out in SQL, draws the charts with Plotly (from the same pinned copy as the dashboard) and writes the page. Every full backtest builds it after the backtest page and the Data page (and before the Models page), and so does every `--dashboard-only` rebuild (from the database as it is then); `--pair-data-only` builds it right after rebuilding the database and nothing else. A full run and a rebuild draw the forecast line on its "who pays by mid spread" chart (the bot's `1 − k × mid spread`) at the run's own k, and `--pair-data-only` at the backtest's default k. `--no-pair-page` skips it on every path; a page that cannot be built is one WARNING and changes neither the run's exit code nor the pages built before it. A first build on the real database takes seconds, not minutes: the page reads every total in SQL and one sample of about `config.PAIR_PAGE_SAMPLE_ROWS` (200,000) hourly rows for its distributions, boxes, columns table and correlations, and each section says how many rows it read. It has nine sections (Overview, Who pays, Spreads, Movement, Volume and open interest, Categories and tags, Over time, Columns and Correlations) and ends with the Terms dictionary, and its Overview lists how the database was built: the pairs left out and why, and how the pairs were found (the file of settled contracts they were looked for in, when it was put together, and how many contracts, groups and potential pairs there were). With no database the page says so, and a database that cannot be read gets one line saying why. Reporting only: nothing in trading, sizing or the backtest reads it, and the dashboard only serves the file. `docs/claude/known-gotchas/pair-data-and-models.md` has the detail.

### Models page

```bash
python3 -m kalshi_betting.backtest --dashboard-only
```

The Models page is `model_dashboard.html` (in the repo root, gitignored; the live dashboard's Models tab): the four trained models (logistic regression, random forest, XGBoost and a small neural network) and your saved live settings, tested month by month, side by side. It is built by `model_page.build_model_page()` from the model results the backtest keeps (`BacktestSweep.models`, see [Models](#models)) and the run's Treasury bill yields, and drawn with Plotly (from the same pinned copy as the dashboard). Every full backtest builds it last, after the backtest page, the Data page and the Pairs page, and so does every `--dashboard-only` rebuild (from the saved run's results, so a rebuild shows a page without training anything); `--pair-data-only` runs no backtest and builds none. `--no-model-page` skips it on every path; a page that cannot be built is one WARNING and changes neither the run's exit code nor the pages built before it. A run given `--no-models` has no results, and the page says so; a kind of model that was not trained is listed with its reason. The page has a From menu (the month a replay starts) and a Rows menu (every hour, Monday checkpoints only, or My rules: only the hours at which your saved Spread band, Skip if closing within and excluded categories and tags allow the pair, so you can see how good the forecasts are on the pairs you would trade; the choice is missing when nothing is saved or your saved model buys from all pairs), a table with a column for each model and for your saved settings (the forecast scores: accuracy ratio, precision, recall, F1, F0.5, Brier score, log loss and the share paid; then the money a replay of each made, every column from the same starting value), choosing My rules also switches the money rows and the charts to each model buying only what those rules allow; in the other two views, a second table of each model buying only the pairs your saved Spread band and Skip if closing within allow ("Each model under your own rules", what Model rules "My rules" does on the Trading tab; a line says why when there is none), and nine more sections: how the models were trained beside your settings now, the models against Kalshi's own price, the accuracy test's reports, old events against new events, the hourly entry check, calibration, the input columns each model leaned on, by month, and plain notes on how to read the page. It ends with the Terms dictionary.

**Top 20 input columns** shows what each model looks at. The row of dot charts (SHAP beeswarm plots, one for each model) shows what pushed its forecasts up or down: one dot is one hour of one pair, blue where the column was low and red where it was high, and right of the line means it pushed that forecast up. Rest the pointer on a row to see what its column means, with its formula where one helps. The table under them gives each column's weight (how much the model leaned on it), its average effect (how far the forecast moves when that column goes up by one standard deviation and nothing else changes) and its combined average effect (the same step, with every other column moved by its correlation with that column times its own standard deviation). "see this data for all inputs" opens the same figures for every column; click a header to sort. The effects say how a model answers, not what the market would do.

**Training choices** lists how the models on the page were trained beside what `config.py` is set to: what a forecast starts from, which events calibrate it, the models' settings, whether their input columns are reshaped, how much each training row counts, and whether the average of the four is on. When any differs, a warning at the top of the page says the results are out of date. The page is a file that a backtest writes, so it compares with your settings as they were when it was built. The section also shows the command that brings the figures up to date, `python3 -m kalshi_betting.backtest --new-models-only` (see [Updating only the models](#updating-only-the-models)); it says so when a full backtest is needed instead.

**Your saved settings** on the page are the ones the backtest read when it ran; the page does not follow later saves. The live dashboard does the checking: each time you choose its Models tab, it compares the settings the page was built with against the ones saved now, and lists above the page any that have changed and that the figures depend on. A newer model file of the same kind, newer values in a k table and the pair choice are not listed, because a backtest trains its own models, measures its own k values and ranks pairs by `--rank-by`. A new full backtest brings the figures up to date; `--dashboard-only` does not, since it reuses the last run's settings. The note shows only in the dashboard, not when the file is opened on its own.

**Accuracy tests** shows the reports of `scripts/model_accuracy_test.py` (see [Models](#models)), newest first, each opening with a click: every `.md` file in `model_accuracy_test/`. These tests can cover changes that are switched off, so their figures differ from the rest of the page. A report shows once the page is next built, by a run that has model results (not `--no-models`).

**Models against the Kalshi price** is the section to read first. Kalshi's price is already a forecast (1 minus the gap between the two contracts' middle prices), and a model is worth trading only if it beats that. The section scores every model beside Kalshi's price, a "monthly k" (the one k that month's training pairs give) and your saved k, all on the same rows: the purchases your saved settings would have made (one for each event in the whole test, at the first hour a live run starts and your rules would have bought), those purchases without the test's first hour, and every tested hour. Log loss decides, and lower is better; each score shows its difference from the price and that difference's 90% range, and a range that holds 0 may be luck. The purchases are always picked with your single saved k, whatever else is saved. With no live settings saved there are no purchases, and the section says so.

**Old events against new events** shows whether a model memorized its training events instead of finding a rule that works on new ones. Each month's model is scored on the hours it learned from, on the month it was tested on, and on that month's events it had never seen, beside Kalshi's price on the same hours. A model that beats the price on the first and not on the last has memorized.

**By month** is one table: a row for each tested month, and a column for Kalshi's price, your saved settings and each model. The Show menu above it picks what the cells hold: an accuracy figure, a loss figure, or a return figure. Accuracy and loss count that month's hours only. Return figures always follow your saved rules, and each column is one account that opens on the first tested month and carries on, so a month starts with what the months before it left. Kalshi's price never beats a pair's cost plus fee, so its column makes no trades. With no live settings saved there are no return figures. A line under the table names the months whose ranking calibration reversed. Calibration turns a model's own numbers into chances with a curve fitted on its newest events. When the model was wrong on those, the curve slopes the other way, and the pairs it liked best get its lowest chances.

The page is for reporting only: nothing in trading, sizing or the backtest reads it, and the dashboard only serves the file. `docs/claude/known-gotchas/pair-data-and-models.md` has the detail.

### Updating only the models

```bash
python3 -m kalshi_betting.backtest --new-models-only
```

Use this after you change how the models are trained and nothing else. It keeps your last full backtest, trains only the models that changed, replays those, and adds their results to the Backtest and Models tabs. It takes minutes instead of the hours a full backtest needs. It reads no account, sends no request and changes no live setting. It takes every setting from the last full run, so it refuses every other flag.

**What counts as a change:**

| You changed | What is trained again |
|---|---|
| Nothing | Nothing; it says so and changes nothing |
| Nothing, but the saved forecasts do not match their checksum or have none yet | The final model of every kind. Every forecast is made again too, from the months' models it kept |
| One kind's settings in `MODEL_PARAMS` (or `MODEL_SIZED_PARAMS` while `MODEL_SIZED_TO_EVENTS` is on) | That kind, and the average when it is on |
| `MODEL_PRICE_START`, `MODEL_CALIBRATION`, `MODEL_SIZED_TO_EVENTS`, `MODEL_RESHAPED_INPUTS` or `MODEL_MIN_ONEHOT_EVENTS` | Every kind |
| `MODEL_ROW_WEIGHTS` | Every kind. While `MODEL_SIZED_TO_EVENTS` is on, nothing, because that switch sets the row weights itself |
| `MODEL_TRAIN_MAX_ROWS` | Every kind. With `MODEL_ROW_WEIGHTS` at "pair_capped" it limits only the hours a model is calibrated on, so with `MODEL_CALIBRATION` at "all_events" as well it usually changes nothing |
| `MODEL_CALIBRATION_SHARE` or `MODEL_MIN_CALIBRATION_EVENTS` | Every kind. While `MODEL_CALIBRATION` is "all_events", only if some month has too few events to be calibrated on all of them, since that month uses its newest ones |
| `MODEL_CALIBRATION_FOLDS` or `MODEL_LEAST_SLOPE` | Every kind, while `MODEL_CALIBRATION` is "all_events"; otherwise nothing |
| `MODEL_LAST_STEP_PULL`, `MODEL_RESHAPED_LIMITS`, `MODEL_RESHAPE_LEAST_PRICE`, `MODEL_RESHAPE_LEAST_HOURS`, `MODEL_RESHAPE_SCORE_PULL` or `MODEL_RESHAPE_SCORE_PARTS` | Every kind, while the setting that uses it is on; otherwise nothing |
| The names in `MODEL_RESHAPED_COLUMNS`, or their order | Every kind, while `MODEL_RESHAPED_INPUTS` is on. New wording for a column trains nothing |
| `MODEL_EQUAL_AVERAGE` turned on | Nothing; the average is added |
| A new kind of model | That kind, and the average when it is on |
| The version of a training library, or a bug-fix release of Python (3.11.9 to 3.11.10, say) | Every kind |
| A number in `MODEL_TRAINING_VERSIONS` | That kind, and the average when it is on |

**It checks before it adds anything.** It works one saved model's results out again with today's code, and after training it does the same for every model that did not change (for one of them when none changed). Each must come out exactly as the full run saved it.

**When it needs a full backtest instead.** It stops, says why and gives the command, and never starts one itself. That happens when the code that finds, ranks, sizes or scores trades has changed, when there are new days of data, when a model was removed or the average turned off, when you moved to a newer Python (3.11 to 3.13, say), or when an unchanged model comes out differently. Two settings that are not in the table change more than the models, so they need one too: `MODEL_WEIGHT_MIN_LIFE_HOURS` (also part of the monthly k that every model is compared with) and `MODEL_TEST_SAMPLE_ROWS` (how many test hours the scores count, once a month has more than that). So do `MODEL_SEED` (what every random choice starts from) and `MODEL_PAIR_ROW_CAP`, because the backtest's own code reads those two as well. So do the settings of the scores' ranges and of when testing starts, such as `MODEL_RANGE_LEVEL` and `MODEL_MIN_TRAIN_PAIRS`. It cannot tell when you changed how the pair database is worked out: `PAIR_NET_BUYING_MIN_TRADES`, `PAIR_PACE_MIN_DAYS`, `PAIR_FEATURE_MAX_CARRY_HOURS`, `PAIR_FEATURE_QUOTE_RANGE` or the code of `pair_features.py`, `event_types.py` or `pair_db.py`. The models read those numbers from the database and only a full backtest builds it again, so run one after such a change. It also happens after you train the models by hand (`python3 -m kalshi_betting.model_lab`) with changed settings, or while the saved forecasts have no checksum yet or do not match it, because that makes new final models and replaces the forecasts your last full backtest used. When only the page is out of date, it asks for `--dashboard-only` first. When a killed page build left its folder behind, it says to delete that first.

**What it says to delete before a full backtest.** The pair database (`pair_data.sqlite`), in two cases: when one of its numbers may be wrong, because a full backtest that cannot build it again goes on with the old one; and when another program left a file beside it, because a full backtest cannot replace it then. When the message says to run the update again first, delete it only if the update stops the same way. The saved forecasts (`models/predictions.sqlite`) never have to go for a full backtest: every training compares them with their checksum (a fingerprint of the whole file, kept in `models/predictions.sha256`, which stops fitting once anything in the file changes), and makes them again when the two do not match. Do not delete them without need, because this command compares with them and would then need a full backtest.

**A file such as `pair_data.sqlite-journal` or `predictions.sqlite-wal`** is what a program leaves beside the pair database or the forecasts when it is killed while it was changing them. The message says to close any program that has the file open and run the update again. If the file is still there, delete what the message names. For the pair database that includes the database itself, which may be half changed. For the forecasts it is only the files beside them, because the training checks the forecasts itself.

**What stays as it was.** Whenever it stops, your saved backtest and its pages stay as they were, except in two cases, and the message then says so. It may first have finished an earlier update that was stopped. Or something, such as a full disk, stopped it while it was putting its three new files in place: put that right and run it again, and it finishes. If the models were already trained by then, the Trading tab lists the new file although no page shows its results, so do what the message asks before you choose it.

**What the pages say afterwards.** Both tabs name the newer models above the results, for example "Neural network retrained December 26. Everything else is from the full run of December 25." A later `--dashboard-only` keeps that line, and the next full backtest removes it. It can name a model whose results are the same as before: when you changed a setting, an update was stopped after its training, and you then put the setting back. It names every model when the saved forecasts did not match their checksum, or had none yet, because the training then made every forecast and final model again. The training's log (`kalshi_model_lab.log`) says so. If it names a model and none of this explains it, nor a change to a setting, the code, a library or a file in `models/`, a number in the pair database may have gone bad: delete `pair_data.sqlite`, then run a full backtest. Both tabs are drawn from the same saved run, so if they ever show different results, `--dashboard-only` brings them back in step. If your live settings trade an older file of a model that was just trained again, the Models tab says "older version saved" where it would say "saved". Live runs keep using the exact file you saved until you choose another on the Trading tab.

**One backtest command runs at a time.** Every `kalshi_betting.backtest` command stops at once, naming the other one, while another is running in the same folder. This update needs 3 GB of free disk space. If it is stopped part way, run it again: it finishes or starts over by itself. If you run a full backtest instead, you can delete the `.new-models` folder once that has finished: it holds only what the stopped update left, such as a copy of the old forecasts.

### Models

```bash
python3 -m kalshi_betting.model_lab [--db PATH] [--out DIR]
python3 -m kalshi_betting.model_lab --show-pins
```

The first command trains four kinds of model (logistic regression, random forest, XGBoost and a small neural network) on the pair database already on disk (`pair_data.sqlite`, or `--db`), each forecasting from one hour's prices, volumes and other columns of the pair database the chance that a pair pays, and tests them month by month: each tested month's model learns only from pairs whose outcome was known before that month began, and is scored on that month's hours. It then builds a final model of each kind from every pair known by the last day of data. It makes no request to Kalshi and runs no backtest. It writes into `models/` in the repo root (or `--out`): each kind's final model file, `manifest.json` listing them, the kept forecasts (`predictions.sqlite`) and each tested month's models; a later run trains again only the months whose data or settings changed. A checksum of the forecasts is kept beside them (`predictions.sha256`). If they no longer match it, because the file was damaged or another program changed it, the next run says so and makes every forecast and every final model again, which adds only minutes. The same happens once in a folder that has no checksum yet. `--new-models-only` then needs a full backtest first, so in such a folder run that command, or a full backtest, instead of this one. Its lines go to the terminal and to `kalshi_model_lab.log`, and it ends by printing each kind's final model file, or why that kind has none, the files' paths, its time and its peak memory. It exits 0 when at least one kind has a final model and 1 when none has or the training failed. Every full backtest run trains the models the same way before its sweep (see [Backtest](#backtest)), so this command is for training them without a backtest. On the real pair database of 17 December 2026 (3,209 pairs) the first run took 503 seconds with at most 1,270 MiB of memory, and a second run with nothing new 65 seconds.

`--show-pins` trains nothing: for each kind it prints the newest final model file in `models/` that passes the model check (still the bytes the manifest lists, trained under the library versions installed now) as a ready `--model='…'` argument for `main.py`, or says why that kind has none. That argument trades real money in a production run without `--dry-run`. Only a live run in model mode reads a model file; the backtest reads their kept forecasts when it is handed a training run, which every full backtest run is, unless `--no-models`. `docs/claude/known-gotchas/pair-data-and-models.md` ("The models") has the detail.

Changes to how the models learn are switches in `config.py`. All are off as shipped but one, `MODEL_RESHAPED_INPUTS`, described near the end. With `MODEL_PRICE_START = True` each forecast starts from Kalshi's own price for the pair and moves toward the model's chance only as far as events the model had not learned from support; a model that adds nothing gives the price back. With `MODEL_CALIBRATION = "all_events"` a model is calibrated on every event it learned from, not only the newest: the events are dealt into five parts, and each part is forecast by a model that learned from the other four. That trains six models a month in place of one. With `MODEL_SIZED_TO_EVENTS = True` each model has simpler settings, chosen for how many events there are and not how many hours, and each pair counts about once however long it was open; it needs scikit-learn 1.7 or later. Each of these gives every model a new key, so the next training trains them all, and switching it back uses the old ones again. With `MODEL_EQUAL_AVERAGE = True` there is a fifth forecast, "Equal average", the plain average of the four models' chances: it is on the Models page, in the Model menus and in one file of its own, and the four stay as they were. It is missing whenever one of the four is. With `MODEL_RESHAPED_INPUTS = True`, as shipped, each model reads its inputs in a form that is easier to learn from: a missing bid counts as $0 (1 cent in the column that holds Kalshi's own chance, as everywhere else), huge counts are drawn in with a logarithm, columns that say the same thing are merged, a one-month price move becomes the longest one there are prices for, and a pair's categories become one score, and its tags another, of how past pairs like it did against their price. The Models page says what each new column holds. No accuracy test has yet compared it with the stored columns. This too gives every model a new key, so the first training with it on trains them all; set it to `False` to go back to the stored columns.

Every model also reads 23 columns about the trading, the other deadlines and the kind of event, and no setting turns them off. For each contract, whether the last 7 days' trades were mostly bought on the YES side or the NO side, from 1 (every trade bought YES) to −1 (every trade bought NO), and the difference between the two; empty with fewer than 5 trades. How the pair's price gap compares with what the time between its deadlines would earn at the pace of the deadlines around it, in dollars a contract; empty when Kalshi listed no later deadline for the question. And what the question is about: sixteen kinds of event (an IPO, a bill becoming law, an appointment, someone leaving a job and so on) and who decides when it happens (one person or company, a group that must agree, or nobody), each 1 or 0. The kinds of event are read off the titles by fixed rules (`event_types.py`), so some are wrong and about one question in nine gets none, and a kind of event found on fewer than 5 events is left out of a model. No accuracy test has been run on these columns. A live run that uses a model that reads them also reads each scored contract's trades and the prices of the later deadlines.

`config.MODEL_ROW_WEIGHTS` sets how much each training hour counts. At `"hour"`, as shipped, every hour counts the same, so a pair open for months has more say than one open for days. The other choices give each pair about one vote, spread over the life it was planned to have; two of them then share that vote with the other pairs on the same event. They need scikit-learn 1.7 or later. The command below tests them on past purchases and writes its report to `model_weight_test/`; it changes no setting and saves no model. Run it only when no backtest is running: both are heavy, and it does not check for one.

```bash
caffeinate -ims nice -n 10 python3 -m scripts.model_weight_test --db pair_data.sqlite --settings live_defaults.json
```

A second test asks whether changed models beat Kalshi's own price, on the purchases your saved settings would have made from January to November 2026. It needs the forecasts of a training run on the same pair database, writes its reports to `model_accuracy_test/`, and changes no setting and saves no model. The first command trains nothing and is only for information; the second is the real test; the third tries the average of the four changed models, and runs only after the second one passed. The same past months can bear six tries in all, and running the second command again counts as another one when your saved rules for what to buy have changed: the single k, the price band, the tier floors, "Skip if closing within" or the excluded categories and tags. The reports never name your settings, but other files in that folder do, so share only the reports (`.md`). Expect it to say no: even a model with a modest real edge would pass only about 6 times in 100.

```bash
python3 -m scripts.model_accuracy_test --db pair_data.sqlite --settings live_defaults.json --forecasts models/predictions.sqlite --blend-only
caffeinate -ims nice -n 10 python3 -m scripts.model_accuracy_test --db pair_data.sqlite --settings live_defaults.json --forecasts models/predictions.sqlite
caffeinate -ims nice -n 10 python3 -m scripts.model_accuracy_test --db pair_data.sqlite --settings live_defaults.json --forecasts models/predictions.sqlite --average
```
