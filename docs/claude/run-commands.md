# Run Commands — every command, with its notes

Moved word for word from the "Run Commands" section of the project's `CLAUDE.md` on 2026-10-26, when that file was cut down to a short root that indexes these notes. Where the text below says "this file", it means the project's notes as a whole: `CLAUDE.md` and the files in `docs/claude/`. Section names the code and README use ("Key Patterns", "Known Gotchas", "Module Map") name the folders of `docs/claude/`. Each paragraph is one line, some of them long: find one with `grep -n`, then read that line by number.

All commands must be run from the **repo root**:

```bash
# One-time setup (Python >= 3.11)
pip install -e ".[dev]"

# Sandbox simulation with virtual $1k balance
python3 -m kalshi_betting.main --mode dev --sandbox-balance 1000

# Sandbox simulation, dry-run (no orders submitted)
python3 -m kalshi_betting.main --mode dev --dry-run

# Production live trading, from the saved live defaults (live_defaults.json in the
# repo root: tier floors, spread band, k, per-trade cap, category/tag
# filter, rebalancing with its minimum price movement and "rebalance until" days (with it
# on, a production run trims held pairs before it buys and may add to them), the sell
# level and its minimum of days, and "Skip if closing within" (a saved file that leaves
# it out reads 7 days) — each overridable for one run by the flags below, which
# the run marks
# "(default: X)" on its "Live settings:" line and, when it submits orders under one,
# names in a WARNING). With no saved file, or a refused one (a file an older version
# saved with a setting this version does not have is refused, and the message names the
# setting: edit the file, or delete it and save new defaults through the defaults
# server, which saves nothing over a file it refuses), every live run (prod and
# dev, scheduled or by hand) exits 2 before anything is logged or requested; it never
# falls back to config.py's toggles — read the saved-live-defaults paragraph under Key
# Patterns first, and the 2026-09-27 decision record with its addendum (V0's
# live-contest replay of the rule config.py ships said STOP on drawdown; the operator
# shipped it anyway). Pairs and sizes same-event ladders since the 2026-09-26
# decision — read config.TIME_SERIES_SAME_EVENT_LADDERS too
# Only one production run that sends orders (no --dry-run) trades at a time on this
# machine: while another holds ~/.kalshi_betting/live_run.lock (run_lock.py), this one
# exits 50 before contacting Kalshi. Once it holds the lock, it keeps the Mac from idling
# to sleep until it ends (/usr/bin/caffeinate -i -w <its process id>,
# config.KEEP_AWAKE_COMMAND), and logs a WARNING as it ends if caffeinate ended first; a
# lid close, the Apple menu, low battery, any other reason macOS sleeps, or a dark wake (a
# wake macOS makes while asleep, screen off, for background work) going back to sleep can
# still pause it until the next wake
python3 -m kalshi_betting.main --mode prod

# Production discovery only, no orders
python3 -m kalshi_betting.main --mode prod --dry-run

# Every live run (dev and prod, dry run or not) logs its peak memory, the most RAM the
# process has held so far, in MiB (memory_use.log_peak_rss): "Peak RSS after the market
# fetch: <n> MiB (<read> markets read, <kept> kept)" (the fetch reads every open market
# and keeps only those the run could buy, or must keep for selling and rebalancing), "Peak
# RSS after pair finding: <n> MiB (<count> pairs found)" (or "(time-series not
# searched)"), both before any order, and once at
# the end, however the run ends once logging is set up: "Peak RSS at the end of the run:
# <n> MiB (exit <code>)" (or "(stopped by an error)"). The end line is a WARNING at or
# above config.LIVE_PEAK_RSS_WARN_MIB (1024 MiB, half of a 2 GB host; None turns it off),
# so it also reaches --result-file. The lines go to kalshi_arb.log and the dashboard's
# Run tab; a scheduled run's lines are not copied into kalshi_scheduler.log, which keeps
# the run's stderr only when it fails or times out. No line can raise or change the exit
# code; on a system without a peak-memory reading (Windows) one line says memory is not
# logged. Compare the end line with the markets read and kept over time to see memory
# grow with Kalshi's market count

# Either production run can also write what it did to a JSON file when it ends
# (--mode prod only; exit 2 in dev): the exit code, the line it stopped or finished
# on, the balances, whether it began sending orders, each pair's outcome, its
# WARNING-or-worse lines and any error. Any file already at the path is removed
# first; the result is written however the run ends once logging is set up (for a
# run that sends orders, before the live-run lock is released). A usage error
# (exit 2, before logging) or a kill signal leaves no file, so read the exit code
# first. The file holds balances and trades, so this example writes it outside the
# checkout (run_result.json and its staging file are gitignored as well)
python3 -m kalshi_betting.main --mode prod --dry-run --result-file /tmp/run_result.json

# Production dry run replaying the live rule as it stood before the 2026-09-27
# decision, for this run only (for time-series pairs, the only kind the bot trades).
# It gives all eighteen toggles, because a toggle no flag gives keeps its saved value (--no-rebalance,
# --rebalance-wait-days 7, --no-sell, --no-buy-min-days-to-close, --pair-choice widest, --no-k-by-days, --no-category-k
# and --no-model too, which also sets Model rules back to all pairs, so a saved "yes", a
# saved sell level, a saved "Skip if closing within", a saved per-category k table or a saved model does not leak into a
# replay of a rule that never rebalanced, sold, skipped a market for closing soon or sized at more than one k (and a saved
# model would make the run exit 2); --no-rebalance clears the saved minimum
# price movement and "rebalance until" setting as well, and a saved table would also refuse --tier-floors, so the run
# would exit 2); each flag that
# departs from the saved live defaults is marked "(default: X)" on the "Live
# settings:" line
python3 -m kalshi_betting.main --mode prod --dry-run --tier-floors --spread-min 0 --spread-max 1 --interval-discount 0.75 --size-cap 20 --no-rebalance --rebalance-wait-days 7 --no-sell --no-buy-min-days-to-close --no-exclude-category --no-exclude-tag --pair-choice widest --no-k-by-days --no-category-k --no-model

# Production dry run that rebalances (no orders, nothing saved): before buying, sell part of each
# exact held time-series pair, and of each lone leg whose earlier market paid out $0 (the later
# market of a time-series pair, still held), that has outgrown its Kelly share of the portfolio
# value, by the backtest's rule (config.kelly_trim_count), once the saved wait after a trade
# (rebalance_wait_days, "Wait after a trade": 1, 2, 3 or 7 calendar days, 7 when a saved file
# leaves it out) has passed since the last fill on its markets, a fill by hand included, and only if
# Kalshi's list of the account's fills reaches back that far; and add to the pairs the account
# already holds (exactly the same two markets, the same side on each, or a lone held market whose
# partner has paid out), after the same wait since the last fill on their markets. It trims
# nothing while an order rests on the account (Kalshi holds its cash outside the balance and the
# positions' value a trim is sized on). The log has the
# portfolio value it sizes on (its "Sizing on portfolio value $X = cash $Y + open positions $Z" line
# must show the open positions, with no WARNING refusing them, or the run adds to no held pair and
# trims nothing), each held pair it may add to with its cost, the fees in it and its worth at
# today's prices (`Held pair to add to: ...`), one `Add-on check: ... -> may add` line per held pair
# that has waited long enough (or a `Not adding to ...: <reason>` line for one held back),
# `Held pairs that may be added to this run: N of M`, each add-on marked "adds to N held",
# `Resting orders on the account: N` (read before the fills),
# `Fills read: N on M market(s), <oldest day> to <newest day> (UTC)` (the first time a trading run
# reads that list: check how far back it goes),
# `Kelly trim sizes on $X = cash $Y + open positions $Z (Kalshi's value $A; $B at this run's bids)`
# (a trim is sized on the larger of the two), one `Kelly trim check: ... -> sell N` (or `-> keep`)
# line per pair, a `Not trimming ...: <reason>` line for a pair it leaves alone,
# `Pairs to trim this run: N of M` (and `Lone legs to trim this run (partner paid out): N of M`
# when a lone leg was looked at), a `[DRY RUN] Would sell ...` line per trim (`(of N held)`
# follows each order's count) and, when something would sell,
# `Dry run: sizing as if the sales filled — cash $X (+$Y)`: the buys are then sized on the cash
# those trims would free, and the pairs trimmed stay held and are not added to. A saved file
# without the setting reads it as off. Run `v2_probe --step yes-close` (below) and see it PASS
# before saving rebalance on: with it saved, every live run, the scheduled ones included, trims before
# it buys. First-run order for rebalancing: the paragraph after the live-trimming one under Key
# Patterns
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance
# The same with a minimum price movement of 10c: a pair is trimmed or added to only once its total
# price (the asks of the sides held, added; a lone leg's one market's ask) has moved that far, up or
# down, since its last fill, and its check lines then read `price $0.74 then, $0.87 now (+13c,
# minimum 10c)` (a fall shows as -12c, say). --no-rebalance neither trims nor adds to a held pair
# this run whatever is saved (and clears the saved minimum price movement and "rebalance until"
# setting too)
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance --min-price-move 10
# The same with "Rebalance until": a held pair (or lone leg) whose later market closes in fewer than 7
# days from today (whole UTC dates) is neither trimmed nor added to, and the log says so per position
# before any book or fill is read for it (`Not trimming YES A / NO B: its later market closes in 5
# day(s), and rebalancing stops 7 day(s) before maturity`; `Not adding to ...` for an add-on). 1 is
# the other choice; 0 or --no-rebalance-min-days-to-maturity rebalances however near maturity (the
# default unless saved otherwise). The "Live settings:" line reads `rebalance until 7 days before
# maturity`. The backtest's walk applies the same rule (_simulate_at_discount's
# rebalance_min_days_to_maturity), and its Rebalance family carries the runs, which the
# backtest page's "Rebalance until" menu shows; the dashboard's Trading tab offers the
# choice too (a link naming rebalance=off clears it)
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance --rebalance-min-days-to-maturity 7
# The same with "Wait after a trade" for this run only: a held pair (or lone leg) is trimmed or
# added to once 2 calendar days, on the bot's own clock, have passed since the last fill on its
# markets, instead of the saved wait (seller._rebalance_min_days(settings) checks it before any
# request). The choices are config.REBALANCE_WAIT_DAYS_CHOICES, 1, 2, 3 and 7 days; it has no off,
# --no-rebalance keeps it as saved, and with rebalancing off it changes nothing. The "Live
# settings:" line reads `wait after a trade 2 days`. The backtest's Rebalance family simulates every
# choice (RebalanceSweep.wait_grid), which the backtest page's "Wait after a trade" menu shows; the
# dashboard's Trading tab offers it too
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance --rebalance-wait-days 2
python3 -m kalshi_betting.main --mode prod --dry-run --no-rebalance

# Production dry run that sells (no orders, nothing saved): judge every held position by the
# take-profit rule at 80% of its potential profit, and only while at least 7 days remain
# before its last market stops trading (--sell-min-days is optional). The log has one
# `Take-profit check (sell at 80%): ...` line per position (`-> sell`, or `-> keep` with the
# share it reached at each check read, up to the first one below the level), a `[DRY RUN] Would sell ...` line per sale,
# `Positions to sell this run: N of M` and, when something would sell, `Dry run: sizing as
# if the sales filled — cash $X (+$Y)`: the buys are then sized on the cash those sales
# would free, and the markets sold stay out of them. Run `v2_probe --step yes-close` (below)
# and see it PASS before saving a sell level: with one saved, every live run, the scheduled ones
# included, sells before it buys. --no-sell sells nothing this run whatever is saved (and
# clears the saved minimum of days too). First-run order for selling: the live-selling
# paragraph under Key Patterns
python3 -m kalshi_betting.main --mode prod --dry-run --sell-at 80 --sell-min-days 7
python3 -m kalshi_betting.main --mode prod --dry-run --no-sell

# "Skip if closing within" for this run only: 3, 7 or 14 days (0 is off;
# --no-buy-min-days-to-close turns it off whatever is saved; the two are mutually
# exclusive, and any other number exits 2 naming the flag). It needs no other setting.
# The "Live settings:" line reads `skip if closing within 14 days` next to last, before
# per-category k, marked "(default: X)" when the saved value differs; a saved file that
# leaves the setting out reads 7 days, and a run the Trading tab starts always passes one
# of the two flags. With it set, a run (prod or dev) buys and adds to nothing closing
# sooner than that many 24-hour spans after the moment it reads the markets, and logs
# `Skip if closing within 14 days: kept X of Y markets closing on or after <time> (Z with
# no readable close)`, with Z above 0 also one WARNING `Left out Z market(s) because their
# close time could not be read, …` (a held pair held back from an add-on logs `Not adding
# to N held pair(s) and M lone leg(s) this run: …`); a run left with nothing to buy ends
# as any run that finds no pairs, its "No qualifying pairs found" line adding "and both
# markets closing at least 14 days after this run". Sales and trims are never held back
python3 -m kalshi_betting.main --mode prod --dry-run --buy-min-days-to-close 14
python3 -m kalshi_betting.main --mode prod --dry-run --no-buy-min-days-to-close

# Exclude one Kalshi category this run: every other category trades, one never seen
# included (named as the backtest dashboard's Exclude categories menu names its categories;
# repeatable, and --exclude-tag NAME excludes a series' first tag, a plain name under every
# category; --no-exclude-category / --no-exclude-tag clear an exclusion the saved live
# defaults set). An --exclude-category list replaces every saved excluded category and an
# --exclude-tag list every saved excluded tag. While any category or tag is excluded, a
# pair whose series Kalshi's /series listing lacks is not traded (its category and tag are
# not known), with one WARNING. --category, --any-category, --tag and --any-tag, the old
# include-list flags, exit 2 naming their replacement. --no-category, no flag but a near
# miss of two, exits 2 naming --no-exclude-category and --no-category-k, so it is never read
# as the second; a shorter start (--no-c to --no-categor, or --c to --categor, which also
# start the retired --category) matches two flags and exits 2 as ambiguous
python3 -m kalshi_betting.main --mode prod --dry-run --exclude-category Politics

# Every category but Politics, and of Sports every tag but Hockey: a tag written
# "Category · Tag" is excluded in that one category alone (a plain --exclude-tag Hockey
# would exclude Hockey under every category). The dashboard's menus show this filter as
# Politics ticked in the Exclude categories menu and Sports · Hockey ticked in the Exclude
# tags menu (the page's Live rule line names these boxes)
python3 -m kalshi_betting.main --mode prod --dry-run --exclude-category Politics --exclude-tag "Sports · Hockey"

# Pair choice for this run only (known-gotchas/pair-choice-and-k-by-days.md): "expected" prices every
# tradeable pair of each question and buys in order of expected return on the money at risk, per
# 30 days, as the backtest ranks; "widest" prices only each question's widest pair and buys in
# order of what a win earns. A saved K by days needs "expected", so "widest" beside one exits 2
python3 -m kalshi_betting.main --mode prod --dry-run --pair-choice expected

# K by days for this run only (--k-by-days JSON): each time-series pair is sized, added to and
# trimmed at the k measured for pairs whose two deadlines are as many days apart (0-7, 8-15 or
# 16-30), and the run's k is kept but unused. Give the values' JSON text in one argument, as
# config.k_by_days_text writes it and k_by_days.json holds it, at most 32,768 bytes, quoted for
# the shell. It needs --pair-choice expected and the tier floors, spread band, "Skip if closing
# within" and exclusions the values were measured with, saved or given, and no table or model;
# otherwise the run exits 2 before any request, naming what differs. --no-k-by-days turns it off
# for this run whatever is saved
python3 -m kalshi_betting.main --mode prod --dry-run --pair-choice expected --k-by-days '<the values JSON>'
python3 -m kalshi_betting.main --mode prod --dry-run --no-k-by-days

# Per-category k for this run only (--category-k JSON; DR-81, known-gotchas/per-category-k.md):
# each time-series pair is sized, added to and trimmed at the k a table gives its Kalshi
# category in the band of its mid spread, and the run's k (--interval-discount) is kept but
# unused. Give the table's JSON text in one argument, as config.k_table_text writes it, at
# most 32,768 bytes (config.K_TABLE_MAX_BYTES), quoted for the shell. A backtest builds a table
# from its own candidates (BacktestSweep.category_k; see --no-category-k-sweep below), shows it
# on the backtest page and, when it ran the option's four runs, writes it beside the page as
# k_table.json (config.K_TABLE_FILENAME) in this same compact text, but no command reads that
# file: a live run takes a table only from this flag or the saved defaults. A table needs the nine
# toggles config.CATEGORY_K_FIXED_TOGGLES holds fixed (tier floors off, spread band 0-1, no
# category or tag excluded, no minimum price movement, no sell level or minimum of days,
# "Skip if closing within" off), saved or given, or the run exits 2 naming each one that
# differs; so does a table the strict reader (config.load_k_table_json) refuses,
# and so do both flags together. --no-category-k turns per-category k off this run
# whatever is saved. With it on, the run files each pair under the Kalshi category its
# earlier market's series is listed under (main._with_categories); with no category
# listing it buys, adds to and trims nothing, and its "No qualifying pairs found"
# line names the missing listing. The "Live settings:" line names the table
# (`per-category k on (table <digest>, N categories, k <lowest>-<highest>)`, then
# `(default: off)` while the saved defaults hold no table) and reads the k field
# `k 0.8 (unused: per-category k on)`. The scheduler passes no flag, so scheduled runs
# trade the saved file
python3 -m kalshi_betting.main --mode prod --dry-run --category-k '<the table JSON>'
python3 -m kalshi_betting.main --mode prod --dry-run --no-category-k

# Model mode for this run only: each time-series pair would be sized, added to and trimmed at
# a trained model's chance of paying, in place of k. Give the model pin's JSON text in one
# argument, {"kind": ..., "file": ..., "digest": ...} (config.model_pin_from_json reads it; text
# that is not such a pin exits 2). It sets the seven toggles config.model_fixed_toggles holds fixed
# (tier floors off, spread band 0-1, no sell level or minimum of days, "Skip if closing within"
# off, per-category k off) before the other flags, and a flag that gives one of those another
# value exits 2 naming it. Without --dry-run a production run in model mode trades real
# money, the scheduled runs included while model mode is saved; --no-model turns a saved
# model off for one run and keeps the saved values model mode holds fixed. Every run in model
# mode loads the model file before logging or any request (exit 2 naming the problem when it
# is missing, changed or refused), scores each priced pair with it and, in a production run,
# each held pair a Kelly trim looks at, and logs one line per pair scored and a summary. A shorter start of the two flags that another flag shares (--mo or --mod, which also
# start --mode, or --no-m, which also starts --no-min-price-move) exits 2 as ambiguous
python3 -m kalshi_betting.main --mode prod --dry-run --model '<the pin JSON>'
python3 -m kalshi_betting.main --mode prod --dry-run --no-model
# Model rules for this run only: my_rules = the model buys only pairs inside the spread band that
# "Skip if closing within" allows (both saved, or given with their own flags); all_pairs = every
# pair it gives a chance, which lifts both rules. With my_rules saved, --model keeps the saved band
# and closing rule. my_rules without a model exits 2. Tier floors stay off either way. A model
# saved at all_pairs was saved with the band 0 to 1 and no closing rule, so over one my_rules
# leaves no pair out (the run warns) unless --spread-min, --spread-max and
# --buy-min-days-to-close are given too, as in the second command
python3 -m kalshi_betting.main --mode prod --dry-run --model '<the pin JSON>' --model-rules my_rules
python3 -m kalshi_betting.main --mode prod --dry-run --model-rules my_rules --spread-min 0.30 --spread-max 0.60 --buy-min-days-to-close 14

# Live trading (either mode), only consider markets closing within 14 days from now.
# Below the run's "Skip if closing within" days (say --max-horizon-days 5 under 7) no
# market can pass both, and at exactly that many (--max-horizon-days 7 with 7) only one
# closing in the short time between the run reading the markets and applying the
# horizon can, so the run logs one WARNING once logging starts and goes on: it buys
# nothing, or next to nothing. A production run's warning adds that its sales and
# trims are not held back (a dev run makes none). With --result-file (prod only) the
# warning is among the result's warnings
python3 -m kalshi_betting.main --mode dev --max-horizon-days 14

# Backtest from 2024-01-01, starting from what the account is worth now: its cash on
# every shard plus Kalshi's value of its open positions (the cash alone, with a
# WARNING, when that value is unreadable), read once from the production account
# before the fetch. A read that fails or comes to nothing stops the run (exit 1).
# It also fits the depth model from the saved order-book snapshots (the snapshot command
# below): each trade is then sized over a modeled order book, and the config echo ends
# `fills=walked book (...)`; with none usable every trade fills at the top of the book,
# in any size (`fills=top of book (no usable depth snapshot)`, and a red line on the page)
python3 -m kalshi_betting.backtest --start-date 2024-01-01
# Every run and rebuild keeps the Mac awake until it ends (macOS's caffeinate -ims,
# keep_awake.py), started before anything is fetched. A closed lid still puts the Mac to
# sleep: keep it open and plugged in. The log (kalshi_backtest.log) has a "Step:" line as
# each step ends, with its time, the main process's peak memory so far and the free disk
# space, and a WARNING at the start when under 50 GB is free (config.BACKTEST_MIN_FREE_DISK_GB)

# The same from a $10k starting balance of your choosing (no balance read)
python3 -m kalshi_betting.backtest --start-date 2024-01-01 --balance 10000

# Backtest forcing fresh API fetch (ignores disk cache). The pair database's rebuild gets the
# same choice: it puts its own settled-market list together again in full and fetches its
# markets' candles again, so the database is never built from a cache the run was told not to
# read. The cost: the candles of markets both the rebuild and the backtest use are downloaded
# twice (the rebuild's fill, then the sweep's fetch), and the sweep's fetch, which comes second,
# leaves those markets' candle files at the backtest's own window (from the later of
# --start-date and the market's open); a later cached rebuild that finds a file narrower than
# its request asks Kalshi once more and writes the wider one (a cached run never narrows a file)
python3 -m kalshi_betting.backtest --no-cache

# Backtest with every market settled up to this minute. A second backtest on one UTC day
# otherwise uses the market list the first one put together, with no download. This brings that
# list (and the pair database's) up to date first, downloading only what settled since; if that
# fails, the log says so and the list on hand is used. The new list replaces the saved one, which
# can stop another backtest that is still reading it, so use it when no other one is running in
# this folder. Not with --no-cache, which puts the whole list together again anyway, or
# --dashboard-only (exit 2)
python3 -m kalshi_betting.backtest --latest-data

# Backtest, only enter trades whose later-closing leg is within 14 days of the simulated entry date
python3 -m kalshi_betting.backtest --max-horizon-days 14

# Backtest at a specific time-series interval discount k, above 0 and at most 1 (this backtest run only; live
# sizing reads the saved live defaults' k, or main.py's own --interval-discount for one live run)
python3 -m kalshi_betting.backtest --interval-discount 0.60

# What a Monday's pairs are bought in order of: "expected" (the default: expected return on the
# money at risk, per 30 days) or "win-profit" (what a win earns, per 30 days: the order every
# backtest before 2026-12-23 used). Whichever it is, a full run also replays the saved live
# settings under both, side by side on the page, and measures K by days
# (known-gotchas/pair-choice-and-k-by-days.md), writing its values to k_by_days.json
python3 -m kalshi_betting.backtest --rank-by win-profit

# Backtest without the k-grid re-simulation (dashboard's k selector offers one point; the empirical-k calibration report still runs;
# with the band sweep on — the default — each band is simulated at the primary k only, so the scenario explorer's heatmap has a single k column)
python3 -m kalshi_betting.backtest --no-sweep

# Backtest with same-event deadline ladders forced on/off for THIS run only
# (default: config.TIME_SERIES_SAME_EVENT_LADDERS — ON by the 2026-09-26 decision, so
#  --no-same-event-ladders is the one that departs from a default run; never
#  reaches the live finder, which binds that constant at import)
python3 -m kalshi_betting.backtest --same-event-ladders
python3 -m kalshi_betting.backtest --no-same-event-ladders

# Backtest with each settled market's close read as its realized close for THIS run
# (default: config.BACKTEST_SCHEDULED_CLOSE, on, which reads the scheduled close a
# live run saw wherever a rule learned per series from backtest_cache/scheduled_closes/
# gives one; a series with no rule keeps the realized close either way)
python3 -m kalshi_betting.backtest --no-scheduled-close
python3 -m kalshi_betting.backtest --scheduled-close

# Backtest with the stale-quote check at 48 hours, or off, for THIS run only (default:
# config.BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS, 24 hours — an entry, a sale or a Kelly
# trim at a checkpoint needs each of its markets to have traded, or moved its quote,
# within that long before it; backtest only)
python3 -m kalshi_betting.backtest --stale-quote-hours 48
python3 -m kalshi_betting.backtest --no-stale-quote-check

# Backtest with the volume cap at 5% of each market's next-day traded contracts, or off,
# for THIS run only (default: config.BACKTEST_MAX_VOLUME_SHARE, 10%; it reads hours a live
# run cannot see and only ever makes a trade smaller; backtest only)
python3 -m kalshi_betting.backtest --max-volume-share 5
python3 -m kalshi_betting.backtest --no-volume-cap

# Backtest with "Skip if closing within" at 3 days, or off, for THIS run only (default:
# config.BUY_MIN_DAYS_TO_CLOSE_DEFAULT, 7 days — a pair is bought, or added to, only at a
# Monday checkpoint at least that many days (24-hour spans) before each of its markets
# closes, judged on its scheduled close where one is known, else the start (00:00 UTC) of
# the last day its wording names, never the close Kalshi recorded; N is 0 (off), 3, 7 or
# 14, any other N exits 2 before anything is fetched; run-only, so --dashboard-only
# refuses both; backtest only: a live run reads the saved live defaults). The log names
# it on a "Skip if closing within (backtest): ..." line and, with it on, counts what it
# removed once: "Skip if closing within 3 days (backtest), at band 0-1 with the tier
# floors on: removed M qualifying Monday(s), ...". A --max-horizon-days at or below the
# run's days logs one WARNING (the backtest then buys next to nothing) and the run goes on
python3 -m kalshi_betting.backtest --buy-min-days-to-close 3
python3 -m kalshi_betting.backtest --no-buy-min-days-to-close

# Backtest at a specific PRIMARY-scenario time-series spread band on pB - pA
# (backtest only; the live band is the saved live defaults', or main.py's own
#  --spread-min/--spread-max for one live run, read only through config.LiveSettings — no module outside config/backtester/backtest/dashboard calls
#  config.min_price_diff_for_gap at all)
python3 -m kalshi_betting.backtest --spread-min 0.30 --spread-max 0.60

# Backtest without the band x k x population scenario sweep AND without its
# tier-floors-off re-runs of every band a deadline-gap tier binds at (both are
# ON by default in the CLI; the re-runs have no flag of their own, so this skips
# both); the primary scenario still runs, but the dashboard's Scenario Explorer
# section has no grid to show, and its filter bar offers the primary band only,
# with the Tier floors select disabled
python3 -m kalshi_betting.backtest --no-band-sweep

# Backtest without the per-trade size-cap sweep (the cap sweep is ON by default in
# the CLI but simulates nothing during the run: BacktestSweep.cap_sweep simulates each
# cap other than config.BUDGET_FRACTION lazily, one (band, k) cell at a time, as the
# dashboard's one grid walk reads it for the filter bar, the Interval Discount section
# and the scenario explorer — skipping it gives a far smaller, faster page whose
# Size cap selects offer the run's own cap only — with the tier floors off too, since
# the tier-floors-off runs then have no size-cap sweep of their own either; backtest
# only — live sizing reads its cap from the saved live defaults, or main.py's --size-cap
# for one live run, through the run's LiveSettings)
python3 -m kalshi_betting.backtest --no-cap-sweep

# Backtest without the dashboard's "Rebalance" family (ON by default in the CLI, and lazy like
# the cap sweep: the run simulates nothing — BacktestSweep.rebalance_sweep simulates every
# band x k x cap cell with held pairs both added to and trimmed (add_to_held and trim_to_kelly
# together) when the dashboard reads it, the tier floors on and off, the "all" population
# only, checking held pairs every day: with the family, every quote holds a checkpoint each
# day, and a day between two Mondays may only add to or trim a held pair, new pairs and
# take-profit sales staying on Mondays). Skipping it makes that dashboard step faster and
# leaves the filter bar's Rebalance, Min. price movement, Rebalance until and Wait after a
# trade selects disabled; the quotes go back to weekly only with --no-category-k-sweep as
# well, since per-category k's runs check held pairs every day too; backtest only — a live
# run adds to and trims held pairs by its own saved settings
python3 -m kalshi_betting.backtest --no-rebalance-sweep

# Backtest with the "Rebalance" family but without its minimum price movements (ON by default
# with that family, and lazy the same way: BacktestSweep.rebalance_sweep.min_moves holds every
# value of config.MIN_PRICE_MOVES, 5c to 95c, where a held pair is added to or trimmed only
# once its total price has moved that far, up or down, since the last trade on it; each is
# simulated only when a report reads it, and only where it changes a run). Skipping them skips
# the dashboard's Min. price movement select; Rebalance itself is still built, and
# --no-rebalance-sweep skips both. Backtest only
python3 -m kalshi_betting.backtest --no-move-sweep

# Backtest with the "Rebalance" family but without its "Rebalance until" choices (ON by default
# with that family, and lazy the same way: BacktestSweep.rebalance_sweep.maturity_days holds
# config.REBALANCE_MATURITY_DAYS less "maturity", 1 and 7 days, where a held position is added
# to or trimmed only while its later market closes at least that many days away; each is
# simulated only when a report reads it, at every minimum price movement, and only where it
# changes a run). Skipping them skips the dashboard's "Rebalance until" select (its bar then
# leaves the Trading tab's days limit as it is, unless a choice turns rebalancing off);
# Rebalance itself is still built, and --no-rebalance-sweep skips them too. Backtest only
python3 -m kalshi_betting.backtest --no-maturity-sweep

# Backtest with the "Rebalance" family but without its other waits after a trade (ON by default
# with that family, and lazy the same way: BacktestSweep.rebalance_sweep.wait_days holds
# config.REBALANCE_WAIT_DAYS_CHOICES less the run's own wait, backtester.REBALANCE_MIN_DAYS_SINCE_TRADE,
# so 1, 2 and 3 days; each is simulated only when a report reads it, at every "Rebalance until"
# choice and minimum price movement, and only where it changes a run: RebalanceSweep.wait_grid,
# whose repeats are SameWait). Skipping them leaves the dashboard's "Wait after a trade" select
# shut at the run's own wait, with the note "(only the run's own wait was simulated in this
# backtest)"; its bar then leaves the Trading tab's wait as it is. Rebalance itself is still
# built, and --no-rebalance-sweep skips them too. A live run waits its own saved
# rebalance_wait_days (main.py --rebalance-wait-days for one run). Backtest only
python3 -m kalshi_betting.backtest --no-wait-sweep

# Backtest without the other "Skip if closing within" choices (ON by default in the CLI:
# BacktestSweep.close_sweep, a lazy backtester.CloseSweep, holds for every choice of
# config.BUY_MIN_DAYS_TO_CLOSE_CHOICES but the run's own the pairs it would buy, found during
# the run in a few more entry passes, and simulates each band x k x cap cell at it, tier floors
# on and off, the "all" population only, never adding, trimming or selling, only when a report
# reads it). The backtest page's "Skip if closing within" menu shows them; without them it
# offers the run's own choice alone, shut. Backtest only — a live
# run applies its own saved buy_min_days_to_close (main.py --buy-min-days-to-close for one run)
python3 -m kalshi_betting.backtest --no-close-sweep

# Backtest without the per-category k option (ON by default in the CLI; DR-81,
# known-gotchas/per-category-k.md). By default the run builds a per-category k table
# (a k for each Kalshi category in each band of mid spread) from its own candidates, found
# with the tier floors off, spread band 0-1 and "Skip if closing within" off and each
# filed under its Kalshi category by the /series listing the run reads once; and, once
# config.CATEGORY_K_MIN_TABLE_CANDIDATES (100) of them have settled before its last Monday,
# it simulates four runs during the run (Rebalance no, and Rebalance yes until maturity,
# 1 day and 7 days before it), each Monday, and for the three that rebalance each day
# between, at the table built from the candidates settled before it (the table of every
# candidate until 100 have settled), at the saved live defaults' size cap (or, when the run
# read none, at its own: 100%, which is no cap) and, for those three, their wait after a
# trade (the run's own 7 days without them), and scores the table's forecast against the run's
# single k. One INFO line gives the results, kept in the saved run as
# BacktestSweep.category_k. The backtest page's Per-category k Table section shows the table,
# its counts and its forecast scores, its filter bar's Per-category k menu shows the four runs'
# results at Yes (on a page that can show every value they held), and when the four
# runs exist the build that writes the page also writes the table beside it as k_table.json
# (config.K_TABLE_FILENAME), which the Trading tab offers and no live run reads. Skipping it
# saves the four simulations and, when no other family already found the entries under those
# rules, one more entry pass;
# the page then has no such section, and the run removes an earlier run's k_table.json (a
# --dashboard-only rebuild never removes it). Backtest only — a live run
# sizes from the per-category table saved with its live defaults, if they hold one (main.py
# --category-k for one run)
python3 -m kalshi_betting.backtest --no-category-k-sweep

# Backtest without the dashboard's "Sell" family (ON by default in the CLI, and lazy like the
# cap sweep: the run simulates nothing — the dashboard step then reads every sell level and
# minimum of days to maturity of every scenario the filter bar shows that does not rebalance
# (Sell is shut while Rebalance is yes), in worker processes,
# simulating only the settings that differ, and writes the new trade lists as chunk files
# in backtest_dashboard_files/<build>/ beside the page, with the page's own scenario chunks
# (every one but the run's own), which must be kept with it). Skipping it
# makes that step much faster and leaves the filter bar's Sell and Min. days to maturity selects
# disabled; backtest only — a live run sells only at its own saved sell_at level (--sell-at for one run), not at the dashboard's grid
python3 -m kalshi_betting.backtest --no-sell-sweep

# Backtest simulating the dashboard's Rebalance, "Skip if closing within" and Sell menus in 4
# worker processes. By default the count is the smallest of the CPU count less 2
# (config.WORKER_SPARE_CORES), 8 (config.WORKER_MAX) and how many 1 GB workers fit in the memory
# left after 4 GB for the system and 3.5 GB for the main process; the log names the count and what
# limited it. 1 runs everything in the main process. The page is the same, byte for byte, at any
# count. Also with --dashboard-only. --sell-workers is its old name (give one or the other)
python3 -m kalshi_betting.backtest --workers 4

# A page build that stopped partway (a crash, Ctrl-C, a restart): --dashboard-only goes on from the
# cells it had finished, kept in backtest_dashboard_files/.kept-<run>-<code>/ (resume.py), when the
# saved run and every module of the package are unchanged. --no-resume simulates them all again
python3 -m kalshi_betting.backtest --dashboard-only
python3 -m kalshi_betting.backtest --dashboard-only --no-resume

# Rebuild backtest_dashboard.html without running the backtest again: every full run saves what
# it hands the dashboard to backtest_sweep.pkl.gz in the repo root (gitignored) right after the
# sweep, and this loads it, reads the T-bill yields again and builds the page with the same
# arguments — no fetch, no Kalshi request. The page's lazy cells (size caps, Sell, Rebalance)
# are still simulated while it is built, so it takes as long as the run's own
# dashboard step, less what a build of that run that stopped had finished. --workers applies. The flags that shape a run (--start-date, --balance,
# --no-cache, --latest-data, --max-horizon-days, --interval-discount, --no-sweep, --rank-by, the ladder flags, --spread-min,
# --spread-max, --no-band-sweep, the scheduled-close, stale-quote, volume-cap and "Skip if closing
# within" flags, --no-pair-data, --pair-data-only, --no-models and --new-models-only) are refused
# with it (exit 2). It never trains the models: the Models page is drawn from the model results the saved run
# keeps. It ends by building the Data page, then the Pairs page, then the Models page, as a full
# run does (--no-eda, --no-pair-page and --no-model-page skip them). A missing file exits 2, a damaged one 1
# (a file saved in an earlier format, before the one Rebalance family, before the live category filter became a list of categories to exclude, before per-category k's
# results were saved or before each trade recorded the moment it paid out, counts as damaged: run the backtest again)
python3 -m kalshi_betting.backtest --dashboard-only

# The same, quickly, to check a small dashboard change: each of --no-sell-sweep,
# --no-rebalance-sweep, --no-move-sweep, --no-maturity-sweep, --no-wait-sweep, --no-close-sweep and --no-cap-sweep
# drops that family (or that part of it) from the saved run, giving the page a run with that flag
# would have built (the Sell select alone took 1.4 to 4.6 h on the last 365-day runs);
# --no-category-k-sweep likewise drops per-category k's results (BacktestSweep.category_k),
# which the run simulated already, so no size-cap flag narrows them; the page then has no
# Per-category k Table section, and an earlier k_table.json beside it is left as it was (a
# rebuild never removes that file; without the flag, a rebuild whose saved run holds the four
# runs writes it again)
python3 -m kalshi_betting.backtest --dashboard-only --no-sell-sweep --no-rebalance-sweep

# A rebuild is refused (exit 2) when the simulator's code (backtester, strategy, scanner,
# depth_model, historical, or the parts of config.py they read) changed since the run was saved:
# the lazy cells would then come from the new code and the run's other figures from the old.
# This builds the page anyway, with a WARNING naming the files that changed
python3 -m kalshi_betting.backtest --dashboard-only --accept-changed-simulator

# After a change to the models alone: train only the kinds that changed, replay them, check that
# every other model comes out exactly as the last full run saved it, and add the new results to
# that run's backtest page, Models page and saved run (new_models.py; the notes are "Updating
# only the models" in known-gotchas/pair-data-and-models.md). No request, no account read, no
# live setting read or changed. Refuses every other flag, since its settings are the saved
# run's (exit 2). Any doubt is a refusal (exit 2) that names the reason and the command to run
# instead, with the saved run and pages unchanged; it never starts a full run
python3 -m kalshi_betting.backtest --new-models-only
# Every kalshi_betting.backtest command holds one lock per checkout (config.BACKTEST_LOCK_FILE)
# from start to end; a second one exits 2 at once and names the first

# A backtest (or a --dashboard-only rebuild) without rebuilding the Data page at its end. By
# default the Data page is rebuilt after the backtest page, with at most config.EDA_MAX_WORKERS
# workers: the first build (or one after many new day files) reads each cached day file once
# and can take several minutes (about 10 on a full cache); later builds take seconds. A failure
# there is one WARNING and changes neither the exit code nor the backtest page
python3 -m kalshi_betting.backtest --no-eda
python3 -m kalshi_betting.backtest --dashboard-only --no-eda

# A backtest (or a --dashboard-only rebuild, or a --pair-data-only run) without building the
# Pairs page at its end. By default the Pairs page (pair_data_page.html, the report on the pair
# database that the live dashboard's Pairs tab shows) is built after the Data page, from
# the pair database as it is then (a full run has just rebuilt it unless --no-pair-data), and
# drawn with the run's own k (a --dashboard-only rebuild: the saved run's k; --pair-data-only:
# config.TIME_SERIES_INTERVAL_PROB_DISCOUNT). It reads the database read-only and takes seconds
# on the real one (about 9 s, measured 2026-12-17). A failure there is one WARNING and changes
# neither the exit code nor the pages built before it; with no database the page says so
python3 -m kalshi_betting.backtest --no-pair-page
python3 -m kalshi_betting.backtest --dashboard-only --no-pair-page

# A backtest (or a --dashboard-only rebuild) without building the Models page at its end. By
# default the Models page (model_dashboard.html, config.MODEL_PAGE_FILENAME in the repo root,
# which the live dashboard's Models tab shows) is built last, after the Pairs page, from the
# model results the run's sweep holds (BacktestSweep.models; a --dashboard-only rebuild: the
# saved run's) and the run's Treasury bill yields. With no results (a run given --no-models) it
# says so; a kind of model that was not trained is listed with its reason. It takes seconds to a
# minute. A failure there is one WARNING and changes neither the exit code nor the pages built
# before it. --pair-data-only runs no backtest, so it builds no Models page, and with that run
# the flag is checked and then ignored, as --no-eda is
python3 -m kalshi_betting.backtest --no-model-page
python3 -m kalshi_betting.backtest --dashboard-only --no-model-page

# A backtest without rebuilding the pair database (pair_data.sqlite in the repo root,
# config.PAIR_DATA_FILE: every potential time-series pair settled since 2024-01-01,
# config.PAIR_DATA_START_DATE, one row per pair per hour; see
# known-gotchas/pair-data-and-models.md). By default every full run rebuilds it right after it
# reads Kalshi's series listing and fee multipliers and before it trains the models and runs its
# sweep: the database's own
# settled-market list (its own cache file, put together from the cached day files the first
# time, the longest rebuild, and brought up to date on each later day), the candle fill for its
# markets (from the cache when a file covers the request, else one fetch from Kalshi each), the
# trades of every market whose trades are not in backtest_cache/trades yet (the
# first rebuild has the most to read) and the write, beside the old file and swapped in only once complete. One INFO line before and one
# after (seconds, pairs, hourly rows, size in MiB, peak memory, pairs left out by reason). The
# rebuild shares the run's process and caches: the sweep's "Peak RSS" lines include its peak (use
# this flag to measure the sweep alone), and its candle files, from the later of 2024-01-01 and
# each market's open, can be wider than a later --start-date asks for, but the backtest keeps only
# the candles inside its own window (backtester._candles_in_window), so how wide those files are
# never changes its results (see known-gotchas/pair-data-and-models.md). A failed rebuild
# (a list with no pair, a candle fill that got no candles for more than 5% of its markets,
# config.PAIR_DATA_MAX_FAILED_SHARE, a build that would keep fewer than 90% of the old file's
# pairs, config.PAIR_DATA_MIN_KEPT_SHARE, another refused build, any other error) is one WARNING ending "the old database, if any, is unchanged": the old file stays and
# the backtest goes on, its exit code unchanged. With this flag the run logs one INFO line saying
# the file was left as it was, and the models are trained on that file. Not with
# --pair-data-only (exit 2) or --dashboard-only (exit 2)
python3 -m kalshi_betting.backtest --no-pair-data

# A backtest without training the four models, and without the replays of them that the Models page draws.
# By default every full run trains them right after the pair database's step and before its
# sweep, in a separate process (so their memory is given back before the sweep), on whatever
# pair database is on disk (the one this run rebuilt, the old one a refused or failed rebuild
# kept, or the one --no-pair-data left), into models/ in the repo root, with progress in
# kalshi_model_lab.log; then the backtest replays each trained model and the saved live
# settings from each tested month for the Models page's results (see "The model replays" in
# known-gotchas/pair-data-and-models.md). The training is the one python3 -m
# kalshi_betting.model_lab runs: measured on 2026-12-17 on the 3,209 pairs of that day's
# database, 503 s (about 8 minutes, 1,270 MiB peak) on an empty models folder and 65 s (996 MiB)
# when nothing had changed, since a later run trains again only the month models whose data or
# settings changed and the four final models whenever the database's last day of data moved
# (which a rebuild on a later day does) or the saved forecasts do not match their checksum. One INFO line before (naming which database it trains
# on) and one after (minutes, each kind's months trained and reused, peak memory). No database
# file, a training that fails, or one refused because another training run (the command line,
# say) is writing the models folder is one WARNING: the backtest goes on, its exit code
# unchanged, and the Models page lists the reason (its model results, BacktestSweep.models,
# keep it). With this flag the run logs "Models: not trained this run (--no-models)" and builds
# no model results, so the Models page says there are none. --pair-data-only and --dashboard-only never train;
# --dashboard-only refuses this flag (exit 2)
python3 -m kalshi_betting.backtest --no-models

# Rebuild the pair database and stop: builds the two clients, reads Kalshi's series listing and
# the fee multipliers as a full run does, rebuilds the database and exits — no account read, no
# depth model, no model training, no backtest, no saved inputs, no backtest page and no Data
# page, but then the
# Pairs page, built from the database just written (--no-pair-page skips it; the other pages are
# left as they were). Exits 0 when the database was written and 1
# (with "backtest: the pair database was not rebuilt; kalshi_backtest.log says why") when it was
# not. It always covers every market settled since 2024-01-01; --no-cache (it puts the list's
# markets together again and fetches their candles again, as above) and --latest-data (it brings a
# list from earlier today up to the minute) are the only other flags it uses besides --no-pair-page,
# and every other run flag (--start-date, --balance, the sweep flags) is still checked for a valid
# value first, as on a full run (a bad one is exit 2), then ignored. Not with --no-pair-data or
# --dashboard-only (exit 2)
python3 -m kalshi_betting.backtest --pair-data-only
python3 -m kalshi_betting.backtest --pair-data-only --no-cache

# Look inside the pair database, read-only (sqlite3 is SQLite's own command line); this counts
# the hourly rows a model may learn from (the modelling view leaves out the impossible pairs)
sqlite3 -readonly pair_data.sqlite "SELECT count(*) FROM modelling"

# Train the four models (logistic regression, random forest, XGBoost, neural network) on the
# pair database already on disk and test them month by month (model_lab.py; see "The models"
# in known-gotchas/pair-data-and-models.md), as every full backtest run does before its sweep,
# without the backtest. No request to Kalshi: it reads
# pair_data.sqlite read-only (--db names another file) and writes into models/ in the repo
# root (config.MODELS_DIR, gitignored; --out names another folder, which may be outside the
# repo root): each kind's final model file, the manifest that lists them (manifest.json), the
# kept forecasts (predictions.sqlite) with their checksum (predictions.sha256) and each tested
# month's models (walk_forward/). A later run trains again only the month models whose data or
# settings changed, and the four final models whenever the database's last day of data moved.
# When the forecasts do not match their checksum, it makes every forecast again from the month
# models it kept, and trains the final models again. One run at a time writes a folder: a
# second run on the same folder stops at once with one line saying another run is writing it.
# Its lines go to the terminal and to kalshi_model_lab.log in the repo root; it ends by
# printing each kind's final model file (or why there is none), the files' paths, its time
# and peak memory (503 s and 1,270 MiB on an empty folder, 65 s and 996 MiB with nothing new,
# on the real database of 2026-12-17). Exits 0 when at least one kind
# has a final model and 1 when none has or the training failed (one line names the error; the
# log has the details)
python3 -m kalshi_betting.model_lab
python3 -m kalshi_betting.model_lab --db pair_data.sqlite --out models

# Test whether the models forecast better when long-lived pairs do not dominate their training
# rows (config.MODEL_ROW_WEIGHTS; scripts/model_weight_test.py). Run it only when no backtest is
# running, since both are heavy; it does not check for one. It trains 37 models for each month
# from January to November 2026, two months at a time (--workers), with up to about 1.6 GB of
# memory each: 27 minutes on the real database of 2026-12-19. It reads the two files and writes
# only to model_weight_test/ in the repo root (gitignored; about 1 GB, most of it the copy of
# the database): that copy, the kept forecasts, every purchase
# (purchases.csv), the scores and the report (report.md).
# Keep three files there out of anything public: settings.json names your own settings,
# purchases.csv lists every purchase, and events.csv lists only the events your exclusions leave
# in, which hints at what they are.
# No request to Kalshi, no order, and no saved model or setting changes. A stopped run carries
# on with the months it had not finished; the last run's purchases, scores and report are removed
# when a new run starts. Exits 0 when it finished, whatever the answer, and 1 when it could not
caffeinate -ims nice -n 10 python3 -m scripts.model_weight_test --db pair_data.sqlite --settings live_defaults.json

# Test whether the switched-off changes to model training beat Kalshi's own price
# (scripts/model_accuracy_test.py; its rules are in known-gotchas/pair-data-and-models.md, "The
# accuracy test"). Train the models first (a full backtest, or python3 -m kalshi_betting.model_lab):
# it needs a forecasts file made from this same pair database. Run it only when no backtest is
# running; it does not check for one. It reads the three files and writes only to
# model_accuracy_test/ in the repo root (gitignored; about 1 GB, most of it the copy of the
# database). Keep five files there out of anything public: settings.json, tries.json and
# main_try.json (they name your own settings), and purchases.csv and purchases_average.csv (every
# purchase). The reports name no setting. No request to Kalshi, no order, and no saved model or setting changes.
# Ctrl-C stops it at once, together with the processes that train for it, and the same command
# carries on with what it had not finished. Exits 0 when it finished, whatever the answer, 1 when
# it could not, and 130 after Ctrl-C. Its time on the real database has not been measured.
# 1. For information only, not a try: train nothing and ask what the kept models would have added
#    to the price (blend.md)
python3 -m scripts.model_accuracy_test --db pair_data.sqlite --settings live_defaults.json --forecasts models/predictions.sqlite --blend-only
# 2. The main try: today's models beside the changed ones, January to November 2026 unless
#    --first-month and --last-month say otherwise, two months at a time (--workers), with up to
#    about 1.6 GB of memory each (main_try.md)
caffeinate -ims nice -n 10 python3 -m scripts.model_accuracy_test --db pair_data.sqlite --settings live_defaults.json --forecasts models/predictions.sqlite
# 3. Only after the main try passed: try the average of the four changed models, which also has
#    to beat the changed random forest clearly. It stops when the main try did not pass
#    (average.md)
caffeinate -ims nice -n 10 python3 -m scripts.model_accuracy_test --db pair_data.sqlite --settings live_defaults.json --forecasts models/predictions.sqlite --average
# 4. Only after a try passed, and once about 150 events have settled since (about six months): the
#    same model on those events alone. The day is the day of the try; add --average when the
#    average was the one to use (new_events.md)
caffeinate -ims nice -n 10 python3 -m scripts.model_accuracy_test --db pair_data.sqlite --settings live_defaults.json --forecasts models/predictions.sqlite --new-since 2026-12-31

# Print, for each kind, the newest final model file in models/ that passes the model check
# (config.check_model_pin: still the bytes the manifest lists, trained under the library
# versions installed now) as a ready --model='{"kind": ..., "file": ..., "digest": ...}'
# argument, or say why that kind has none. Trains nothing; takes neither --db nor --out (exit
# 2). Exits 0 when some kind has one and 1 when none has. The argument trades real money in
# a production run without --dry-run
python3 -m kalshi_betting.model_lab --show-pins

# Rebuild the Data page (eda_dashboard.html: what backtest_cache/ holds, price calibration,
# deadline ladders and k, data quality, and a Terms dictionary; the live dashboard's Data tab)
# from the cache, without a backtest. Every backtest, and every --dashboard-only rebuild,
# already rebuilds it after its own page, with that run's k figures (--no-eda skips that). Reads only the day files that are new or changed since the last build, reuses
# the k figures the last backtest saved, makes no request to Kalshi, and prints the page's
# path; --workers defaults to one less than the CPU count, at most config.EDA_MAX_WORKERS
python3 -m kalshi_betting.eda [--workers N]

# Save live order books for the backtest's depth model: read-only, no orders, about 2,000 open markets, saved under backtest_cache/depth_snapshots/ (more snapshots near Monday 09:00 PT make its table better; a backtest fits every saved snapshot before its fetch)
python3 -m kalshi_betting.depth_model snapshot [--markets N]

# Record every open market's live close_time for the backtest's scheduled-close rule: read-only, no orders,
# saved under backtest_cache/scheduled_closes/<UTC stamp>.json.gz (a few MB; run it weekly so the rule keeps learning)
python3 -m kalshi_betting.market_details capture-closes

# Audit the backtest's side caches (market details, trades) and the full hourly candle cache: candle volumes against
# each market's volume_fp against its trades, the order inside each candle, trade prices, settlement values and
# timing fields. Read-only, prints the counts and a few examples of each failing check, exits 1 on any failure
python3 -m kalshi_betting.market_details check

# Scheduler daemon (runs prod every hour from 01:00 to 23:00 Pacific, on the host's clock —
# config.SCHEDULER_RUN_TIMES, from the saved live defaults; the startup check always logs one
# expected CRITICAL for the 02:00 run on the spring clock-change day, which the Pacific clock
# skips, and logs another, with every run skipped, while the host does not keep
# America/Los_Angeles; it logs an ERROR when no live defaults are saved or the file is refused, since
# every run would exit 2. It takes no argument but --log-file-only: any other argument prints the
# usage and exits 2, and --help exits 0, both before anything runs)
python3 -m kalshi_betting.scheduler
# (the dashboard's Scheduler tab starts it too, with --log-file-only, and lists each run's
# trades from scheduled_runs/; one scheduler per machine, a second exits 1)

# The hourly data pull: saves the markets settled since the last pull, so a later backtest has
# less to download (a backtest run from the same folder: each checkout has its own backtest_cache/).
# Reads only, places no trades, takes at most 10 minutes, and stops before its next request when a
# live run starts. The scheduler starts one after each live run that ends with exit code 0 when
# config.HOURLY_DATA_PULL_ENABLED is on; it is off, and while it is off the command does nothing
# without --ignore-setting. Its log is kalshi_data_pull.log. Exit codes: 0 when done or when it had
# a normal reason to stop (the log names it), 1 for an error. How to turn it on: "The scheduler can
# start a data pull" in known-gotchas/scheduler-and-credentials.md
python3 -m kalshi_betting.data_pull --ignore-setting

# The dashboard, the live defaults and trading from a browser. ./start_dashboard.sh starts two
# servers from this checkout and opens http://127.0.0.1:8766/ on the Portfolio tab. The
# live dashboard (127.0.0.1:8766 and :8767, read-only) serves the tab page: Portfolio,
# the account read from Kalshi on every load (value by category over time, returns
# by category, the portfolio value now, Total return, Profit, Sharpe, Sortino, Mean and Median
# trade for All, 1Y, 6M, 3M, 1M, 1W and 1D, and the holdings now; see "The Portfolio tab" under Key Patterns),
# Backtest, backtest_dashboard.html as it is, Trading, the defaults server's trading page
# (127.0.0.1:8765/confirm, where the live defaults are saved and live runs are started),
# Scheduler, the defaults server's scheduler page (127.0.0.1:8765/scheduler, which starts
# the scheduler and lists its runs),
# Data, eda_dashboard.html (what backtest_cache/ holds, rebuilt at the end of each
# backtest), Pairs, pair_data_page.html (the report on the pair database, which
# pair_page.build_pair_page writes, at the end of each backtest or after --pair-data-only; the
# tab shows a short note until a page has been made), Models, model_dashboard.html (the
# comparison of four kinds of model with the saved live settings, which
# model_page.build_model_page writes at the end of each backtest and each --dashboard-only
# rebuild unless --no-model-page; the tab names the command that builds it until that file is
# in the project folder), and Run, the latest run's page,
# shown once a run starts. The Trading tab opens
# on the live defaults in force (with none
# saved, the seed values); its dropdowns, Model rules, Pair choice, K by days and the backtest bar's sixteen settings,
# propose other values (Per-category k: No, Yes for the saved table, or with none saved the backtest's
# latest k_table.json, and Yes (new table) for a newer backtest's), and the Backtest tab's
# filter bar and the Trading tab follow each other. The
# launcher takes only --seed, --no-browser and -h/--help, spelled in full (anything else
# exits 2 before anything starts), runs from its own folder (so from any directory), checks
# that its Python (KALSHI_PYTHON, else python3) can import the live bot and the live
# dashboard from that folder (it refuses a link to the script, or PYTHONSAFEPATH, which
# would import another checkout's copy), then starts the live dashboard and, 2 s later,
# the defaults server, both in the background. --seed opens the trading page proposing the
# seed values instead of the Portfolio tab; --no-browser opens nothing and only logs
# the addresses. When the live dashboard cannot start (its port held by another program, or
# by this checkout's dashboard running older code) and stops within those 2 s, a warning
# says so and the defaults server opens its own trading page (on the seed values with
# --seed); when it stops later (a port holder that never answers, say), a warning names its
# exit status and the defaults server keeps running, opening nothing. Run
# it in the scheduler's checkout before the first live run, in the first-run order of the
# saved-live-defaults paragraph under Key Patterns (--seed proposes Rebalance yes): with no
# saved file, or a refused one, every live run exits 2. Confirm and trade (it saves first when the settings
# change anything; with nothing changed it trades the saved defaults) and Dry run (no
# orders, nothing saved) start `python -m kalshi_betting.main --mode prod` with all eighteen
# toggles as flags, in its own session; each run's folder is under live_runs/, and its page,
# /runs/<id>, opens in the Run tab. Confirm and save with nothing changed writes nothing
# (/saved?unchanged=1), and /trade answers with a redirect to /confirm. Run it again
# while this checkout's servers run and it only opens the page again (nothing started); a
# defaults-server port held by that server running code from before a change to the
# checkout (stop it and start it again), by another checkout's server, or by anything else,
# exits 2 and stops the live dashboard just started. Ctrl-C stops both servers, and so does a
# SIGTERM or SIGHUP sent to the script alone
./start_dashboard.sh [--seed] [--no-browser]
python3 -m kalshi_betting.live_dashboard [--no-browser]             # the live dashboard alone (read-only; its Trading, Scheduler and Run tabs need the defaults server), without the import check
python3 -m kalshi_betting.defaults_server [--seed] [--no-browser]   # the defaults server alone (it opens its own trading page), without the import check

# Live verification of the V2 order mapping + transfer unit (~1c of real money, prod account).
# It holds the live-run lock until its step ends: with a live run trading it stops (exit 2), and
# a scheduled run that starts while it runs stops with exit 50
python3 -m kalshi_betting.v2_probe --ticker <TICKER> [--step no-mapping|unfillable-ask|yes-close|transfer] [--dest-shard N] [--yes]

# Live verification of the reduce-only ask that sells a held YES (about 1c of real money; you run
# it, on a liquid, cheap market you hold nothing on): buys 0.01 YES, sells it back with the order
# live selling and live trimming send, and PASSes only when the account reads flat and the sale's
# reply reports the 0.01 sold. Run it, and see it PASS, before saving a sell level or turning
# rebalancing on
python3 -m kalshi_betting.v2_probe --ticker <TICKER> --step yes-close

# Run tests
python3 -m pytest tests/ -v

# Lint check
python3 -m ruff check kalshi_betting/
```
