# The saved live defaults, the defaults server and the Portfolio tab

What settings a live run trades, who may save them, how a run is started from the browser, and how the Portfolio tab works out its figures. For whoever changes the settings, `defaults_server.py`, `live_dashboard.py` or `live_portfolio.py`. How to use the pages is in [the live trading guide](../../guide/live-trading.md#the-dashboard).

## In this file

- [Saved live defaults: no file, no live run](#saved-live-defaults-no-file-no-live-run)
- [What the file holds, and what a missing setting means](#what-the-file-holds-and-what-a-missing-setting-means)
- [When the file is refused](#when-the-file-is-refused)
- [The seed](#the-seed)
- [config.py's toggles are not the live defaults](#configpys-toggles-are-not-the-live-defaults)
- [Who may read and write the file](#who-may-read-and-write-the-file)
- [Trading from the defaults server](#trading-from-the-defaults-server)
- [What the Trading tab proposes](#what-the-trading-tab-proposes)
- [The attention warning](#the-attention-warning)
- [The Scheduler tab](#the-scheduler-tab)
- [Known limits of trading from the server](#known-limits-of-trading-from-the-server)
- [The Portfolio tab](#the-portfolio-tab)
- [Two addresses, read-only](#two-addresses-read-only)
- [Known limits of the Portfolio tab](#known-limits-of-the-portfolio-tab)
- [Sorting the Portfolio tab's tables](#sorting-the-portfolio-tabs-tables)
- [The live defaults of 2026-09-27 — decision record](#the-live-defaults-of-2026-09-27--decision-record)

## Saved live defaults: no file, no live run

Every live run starts from `live_defaults.json` in the repo root (`config.LIVE_DEFAULTS_FILE`, not committed) and from nothing else. That covers production, dev, dry, scheduled and hand runs.

- **With no file, or one that is refused, every live run exits 2,** whatever flags it is given. It stops before logging is set up, a client is built or a request is sent. The message names the file and says how to save one.
- **Never add a fallback to config.py's constants.** A run would then trade values nobody confirmed.
- **Order of precedence:** the file, then `main.py`'s setting flags for that one run.
- **The file is read once per run,** in `main._resolve_live_settings`, through `config.live_defaults`. That read travels on as the run's `reference`, so a save during a run cannot change it.
- **What a run logs:** `Live defaults: <origin>` (the file and when it was saved), then `Live settings: …`. A setting a flag moved is marked `(default: X)`. A real-money run moved by a flag also logs a WARNING that it overrides the saved defaults. The trade log's separator row ends `| defaults: <origin>`.
- **A change that can sell more of the held pairs** is a WARNING in a real-money run only when that run's own flags make it. For a saved change, the red line on the Trading tab is the only warning. `config.rebalance_change_warnings` names the changes ([the list](selling-and-rebalancing.md#settings-changes-that-sell-held-pairs)). **Turning rebalancing on is not one of them,** though the next run may then trim, so follow [the first-run order](selling-and-rebalancing.md#first-run-order-for-rebalancing).
- **The scheduler checks the file as it starts** (`scheduler._check_live_defaults`). It logs an ERROR when no usable file is saved, or when the saved model file fails its check (`config.check_model_pin`), and keeps running. Each run then exits 2 and uses up its slot, since only exit 30 is tried again. A model trained on a pair database of another format passes that check, and [only the runs refuse it](../known-gotchas/pair-data-and-models.md#checking-a-model-file).
- **Save in the checkout that trades.** `python3 -m` from another checkout's root saves that checkout's file. From any other folder it saves the file of the checkout pip installed. The server's first log line and `/saved` name the file.

## What the file holds, and what a missing setting means

There are eighteen settings (`config.LIVE_TOGGLE_FIELDS`). [The guide](../../guide/live-trading.md#live-trading-toggles) says what each does.

- **Six are required:** `tier_floors`, `spread_band`, `interval_discount`, `size_cap`, `exclude_categories`, `exclude_tags`.
- **Twelve may be left out** (`config._OPTIONAL_TOGGLES`). Eight then read as off: `rebalance`, `min_price_move`, `rebalance_min_days_to_maturity`, `sell_at`, `sell_min_days`, `category_k` (DR-81), `model`, `k_by_days`. `pair_choice` reads as "Widest gap" and `model_rules` as "All pairs". Nobody confirmed a value for them in that file.
- **Two read as 7 days, not off** (`config._UNSAVED_TOGGLE_VALUES`): `buy_min_days_to_close` and `rebalance_wait_days`. The writer always writes both, with `null` for "Skip if closing within" off, or an off setting would read back as 7.
- **The writer leaves out the other ten** while they are at their default.

`LiveSettings` checks the values, whether they come from the file, a flag or a page:

| Setting | Allowed values |
|---|---|
| `rebalance` | A real true or false |
| `min_price_move` | 5c to $1 in steps of 5c, and only with rebalancing on |
| `rebalance_min_days_to_maturity` | 0 (no limit), 1 or 7, and only with rebalancing on |
| `rebalance_wait_days` | 1, 2, 3 or 7. It has no off, and is kept when rebalancing is off |
| `sell_at` | A share above 0 up to 1, in steps of 1% |
| `sell_min_days` | A whole number from 1, and only with a sell level |
| `buy_min_days_to_close` | 3, 7 or 14, or 0 for off |
| `category_k`, `model`, `k_by_days` | Only beside the settings they were measured or trained with |

- **`rebalance_wait_days`** is how many calendar days a held pair must go without a fill before a trim or an add-on. Live code reads it only through `seller._rebalance_min_days`.
- **The table, the values and the model have their own rules:** [per-category k](../known-gotchas/per-category-k.md), [K by days](../known-gotchas/pair-choice-and-k-by-days.md) and [model mode](../known-gotchas/pair-data-and-models.md#model-mode-dr-82).

## When the file is refused

- **Refused:** anything that is not a regular, readable file of the expected shape. That includes a repeated key, a missing required setting, a value `LiveSettings` does not allow, and a JSON true or false where a number belongs.
- **A setting this version does not have is refused too,** by name: `"settings" must hold exactly …; it holds <names>, which this version does not have`. The retired ones are `add_to_held_pairs`, `trim_to_kelly`, `trim_min_rise`, `categories`, `tags` and `same_title_size_cap`.
- **Nothing guesses what an old file would mean now,** and nothing saves over it. The defaults server's pages answer 409 with no buttons, and a backtest's report records no live rule.
- **To fix it,** edit the file by hand or move it away and save again ([the guide's steps](../../guide/live-trading.md#when-the-saved-file-is-refused)).
- **Older code refuses a newer file** in the same way, so every one of its live runs exits 2. Move every checkout that trades together and restart its scheduler and servers ([before going back to older code](../../guide/live-trading.md#before-going-back-to-older-code)).

## The seed

`config.LIVE_DEFAULTS_SEED` is what the Trading tab proposes when nothing is saved, or with `./start_dashboard.sh --seed`. Nothing trades on it until it is saved.

- **Values:** tier floors off, spread band 0 to 0.5, `k` 0.80, a 10% size cap, nothing excluded, Rebalance yes with no minimum move and a 7-day wait, selling off, "Skip if closing within" 7 days. Per-category k, model mode and K by days are off, and Pair choice is "Widest gap".
- **It turns rebalancing on,** so a first save follows [the first-run order for rebalancing](selling-and-rebalancing.md#first-run-order-for-rebalancing), which starts with it off.
- **At the seed,** one new pair stakes at most 10% of the portfolio value, and `config.live_rule_warnings` has nothing to say.

## config.py's toggles are not the live defaults

- **What they are for:** the backtest's `k`, size cap and wait after a trade, and what `config.live_settings` returns to a test or a direct library call that hands over no settings.
- **Do not turn that function into a read of the saved file.** Hundreds of tests call the finder and the sizer without settings, under patched constants.
- **A backtest therefore sizes at config.py's values,** not the saved ones (per-category k's own runs use the saved size cap). Its report names the saved defaults, `(saved live defaults)`, and says when their sizing differs. With no usable file it says none are recorded, and still runs.
- **A backtest's main run is not the live rule either:** it keeps a spread band of 0 to 1 with tier floors on. The page's `Live rule (saved live defaults)` line says which filter choices show the saved rule.

## Who may read and write the file

The full rules are in [what-not-to-do.md](../what-not-to-do.md#write-live_defaultsjson-only-through-configsave_live_defaults). In short:

- **One writer:** `config.save_live_defaults`, called only from `defaults_server._App._post_confirm`. It checks that its own text reads back to the same settings before it replaces the file, and reads the file again afterwards.
- **Readers:** `main._resolve_live_settings`, `scheduler._check_live_defaults`, `defaults_server._current_defaults`, the live dashboard's Models note (for show) and the backtest's reports.
- **A report never writes it,** or a report could change what live runs trade.
- **Guard:** `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_live_path_reads_toggles_only_through_live_settings`. **Its limit:** it does not follow the file's path once it is bound to a name or handed to one of the server's functions. Beyond that, review has to catch a second writer.
- **In tests,** `tests/conftest.py` points the file at an empty folder. A test that runs `main.main()` saves defaults first. A class fixture that needs them uses a folder of its own, never the session's.

## Trading from the defaults server

The trading page (`/confirm`, the dashboard's Trading tab) saves settings and starts runs. Each run is a process of its own, `python -m kalshi_betting.main --mode prod`, started by `defaults_server._App._start_run`.

- **It trades exactly what its page showed.** Every setting goes along as a flag (`config.live_settings_argv`), so a later save cannot change it.
- **It runs in a new session,** with its result file in its own folder under `live_runs/`. Ctrl-C in the server's terminal does not reach it.
- **It is an ordinary production run:** it takes the live-run lock, and one trade per ladder still holds.
- **Each press starts with clear mapping latches.** After a V2 mapping disproof, [stopping trading](../known-gotchas/orders-and-v2.md#if-v2-misbehaves-stop-trading) therefore includes stopping this server and not pressing Confirm and trade.

Five rules hold it together:

1. **The server never places an order and never imports the pipeline.** It imports `config` and `run_lock` only. It starts a process only through the `start_process` that `main()` hands it, so no test can start a run.
2. **Every check runs before a save or a start.** In order: the page's token, a page already used (a double click does nothing twice), a proposal the server accepts, a stale page, the model file, whatever blocks a run, then the attention box. A refused trade saves nothing.
3. **A failed save means no trade.** The run starts only after the file was written, read back and matched.
4. **Every outcome is readable.** A run's page reads `result.json` strictly beside the exit code, and has wording for every exit code. Exit 2 with no result reads "refused to start". A real-money run that ended without a result, or stopped while sending orders, says to check the positions before trading again.
5. **The real-money button is always last and never moves,** and a press lands only on the page shown. A button that does not apply stays in place, disabled, with its reason. The page goes inert once anything is sent.

- **What blocks a run:** another run from this checkout's server still going, or, for real money, the live-run lock being held.
- **The server never stops a run.** Killing one mid-trade can leave one leg open. Runs have no time limit, and a page calls one possibly hung after `SCHEDULER_JOB_TIMEOUT_SECONDS` (4 hours).
- **Only the dashboard's tab page may frame these pages,** and they never listen for messages ([the rule](../what-not-to-do.md#let-only-the-dashboards-tab-page-frame-the-defaults-servers-pages)).

## What the Trading tab proposes

- **With no query,** the page proposes the saved defaults exactly, and reads "0 of 18 settings change". With none saved it proposes the seed, every setting counts as a change, and Dry run waits for a save.
- **Saved values a link cannot carry** (a name with two spaces in a row, the same name twice or in two letter cases, over 400 names) give a page with no buttons and a link to the seed's values.
- **The bar has nineteen menus:** Model rules, Pair choice and K by days of its own, and sixteen of the backtest page's bar's seventeen. That bar's Weighting is not here, because live runs always size by Kelly. A choice loads the page again and saves nothing.
- **A setting that per-category k, K by days or model mode holds fixed** offers only its fixed value. A link that moves one is refused, and asks for No first.
- **A table, a set of values or a model travels in a link as its fingerprint.** One that is no longer saved or on file shows the saved defaults with a note.
- **A link that leaves a setting out keeps the saved value,** except that it excludes nothing it does not name ([settings links](../../guide/live-trading.md#settings-links)).
- **A model must pass its file check** before any save, trade or dry run. Turning model mode off is never checked.
- **`GET /trade`** sends the browser to `/confirm`.

## The attention warning

A red banner on the trading page, with a box to tick before Confirm and trade or Start scheduler, says an earlier real-money run needs a person.

- **What raises it:** the newest finished real-money run that says anything about the account exited 20, or ended without a clean result (a signal, a time limit, an error after orders began).
- **Which runs it reads:** the server's own (`live_runs/`) and the scheduler's (`scheduled_runs/`). `scheduler_state.json` is used when there is no record, or to raise the banner, never to clear it.
- **Runs it passes over:** dry runs, runs still going, runs that stopped before an order (exit 2, 10, 30 or 50, or an error), and clean runs that sent nothing, such as one whose every pair was refused before its first order (SW-13). Most hourly runs find no pair, and one of those must not hide a problem or clear it.
- **What clears it:** only a newer clean run (exit 0 or 40) in which at least one pair or sale sent an order (`sent` in its result, SW-11). The bot trades rarely, so the box can stay for days.
- **It fails closed.** Anything unexpected while reading the runs shows the banner. One record that cannot be read counts as missing.
- **What it tells the person:** read that run's result. If it reports a V2 mapping disproof, stop trading, then undo by hand what its CRITICAL names.

## The Scheduler tab

The tab shows the server's `/scheduler` page: a Start scheduler button and one row per scheduled run, newest first, up to 168 (`DEFAULTS_SERVER_SCHEDULED_ROWS`).

- **The button passes the same checks as Confirm and trade.** It is disabled while a scheduler runs, while no usable defaults are saved, or while the saved model file fails its check (`config.check_model_pin`), which [does not see everything that stops a run](../known-gotchas/pair-data-and-models.md#checking-a-model-file).
- **One scheduler per computer.** The daemon holds a lock (`config.SCHEDULER_LOCK_FILE`) for its whole life, and a second one exits 1.
- **A failed pair reads "Not sent:"** when its result says no order went out, and "Not filled:" otherwise.
- **Writing a run's record never stops the run.**
- **No page stops a scheduler.** The page says to use `kill`.
- **A daemon from code older than the lock** is invisible to the page. Stop it before pressing the button.
- **Exit 20 does not stop the scheduler.** It logs an ERROR and runs the next slot.

## Known limits of trading from the server

- **It does not check who is asking.** Any program on this computer that reaches `127.0.0.1:8765` can start a run. Stop the server when done.
- **A crafted link** can open the page with valid settings someone else chose, and one press then saves and trades them. The guards are the highlighted changes and the button's place.
- **A look-alike name** in a link (a Cyrillic letter, say) is excluded in place of the real category. Only the run's spelling WARNING says so.
- **Sleep:** a real-money run stops the Mac from idling to sleep, not from sleeping when the lid closes or the battery is low. A dry run does neither.
- **A run stopped by a kill signal writes no result.** Its page says so.
- **The banner reads this checkout only.** A run started in a terminal, or the V2 probe, leaves nothing it can read.
- **A scheduled run whose record could not be written** is known only by its exit code, and only until the next run starts.
- **A daemon stopped mid-run** leaves a record with no end, which raises the banner until the run writes a result. The Scheduler tab can still say "Running now" for it while any scheduler runs.
- **A scheduled run that could not start** also raises the banner, though it sent nothing.
- **A result from older code** has no `sent` field, so each of its pairs reads as sent and can clear the banner. A pair whose worker raised also reads as sent.
- **Reading back over a year of runs that sent nothing** takes about 0.6 seconds a page.
- **A program answering on port 8766** in the dashboard's place could frame the trading page and draw over it.
- **The Backtest, Data, Pairs and Models frames must never get `allow-forms`.** Without it, a backtest page that frames the trading page cannot send its buttons.

## The Portfolio tab

`live_dashboard.py` serves the tab and `live_portfolio.py` works out its figures. It reads the account from Kalshi on every page load. It is reporting only: it trades, sizes and saves nothing, and imports no code that places orders. [The guide](../../guide/live-trading.md#portfolio-tab) says what it shows.

### Whose trade is whose

- **The bot's purchases** come from `trade_log.xlsx` and the fallback copies `reporter.py` writes beside it, never a copy you made.
- **Each leg is matched to one Kalshi order** of the same market, direction and size, in two passes. The first takes the latest order inside its run's window: after the previous run's log time (at most 6 hours back, `LIVE_BOT_RUN_WINDOW_SECONDS`) and up to its own. The second takes the earliest within `LIVE_BOT_RUN_CLOCK_SLACK_SECONDS` (2 minutes) after.
- **A log time is read as the end of its second,** because the log rounds down.
- **A rolled-back row** matches its NO order, then the orders that bought it back.
- **Every other fill is "Other bets":** your own trades and the V2 probe.
- **A sale row** (its note starts `[sale: `) opens a log time of its own and is never read as a purchase. The bot's sale orders are read like sales by hand: two on a held pair within 10 minutes (`LIVE_MANUAL_PAIR_SECONDS`) close that pair first. A lone market's sale closes your own contracts first, then the bot's.
- **The trade log's times are Pacific,** whatever zone the computer is set to. `reporter._log_clock` writes them and `live_portfolio._log_readings` reads them. Change the two together, or every purchase falls outside its window and matches no order.

### How the money is worked out

- **A fill's direction comes from `book_side` alone.** A bid buys YES or closes NO, and an ask sells YES or opens NO. Never read Kalshi's `side` and `action`: a NO purchase arrives with `action` "sell".
- **The cash check:** the fills, replayed in order, must rebuild each run's logged "Balance before" and each market's held count. A held count that differs is a warning on the page. Cash that differs is not: the notes under the holdings say how many runs' logged cash matched.
- **Rebuilt payouts:** Kalshi lists only recent settlements. For an older market still showing contracts, the payout is rebuilt from the market's own result. One that cannot be read is a warning, and its contracts stay held.
- **A settlement's `fee_cost`** is fees already charged. Never subtract it again.
- **A holding is worth,** in this order: its decided result; the midpoint of its quote (an empty side counts as 0 or 1); the last trade when both sides are empty; the latest earlier daily price; its cost.
- **Total return is time-weighted.** The account is valued just before the first bot fill, at each midnight in New York, at each deposit or withdrawal, and now. Each deposit or withdrawal is taken out of the step it lands in, so the gain or loss on new money is never credited to the money already there.
- **Interest and rewards count as earned,** never as deposits. They belong to no category, so the categories' profits add up to the account's profit less those credits.
- **Sharpe and Sortino** use the backtest page's own functions, on whole days only, less the 8-week Treasury bill yield on the share held in positions. With fewer than 2 whole days (`LIVE_RATIO_MIN_WHOLE_DAYS`) they show "—".
- **Mean and median trade** count each contract pair once, over purchases with both orders found. A rolled-back attempt is no pair, but its money counts in its category.
- **A category's return** is its profit over its value at the start plus the most cash it had out since, so a payout put back to work is not counted twice. A purchase is filed by market A's category, as on the backtest page.
- **By tag and by price paid** the same account is worked out again with the bot's contracts filed another way (`live_portfolio.Breakdown`), so a tag's or a price step's value and return follow the category's rules. The moments, the cash and the account's total are the same in all three.
- **A purchase's tag** is market A's first Kalshi tag (`historical.series_labels`), grouped by the tag's name alone: "General" under two categories is one group.
- **By price paid, each contract is filed by its own price,** not by its pair's. The price is the fill's, before fees, and the ledger keeps it with the contract until it is sold or paid out (`LedgerEvent.price`). So a pair's two contracts are usually in two steps of 10 cents (`LIVE_PRICE_BANDS`), and so are parts of one order filled on both sides of an edge. A price on an edge is in the step above it. Your own bets stay in Other bets.

### Stable colors and saved files

- **Colors:** categories are ordered by their first bot purchase, with Other bets last, and take the six colors in that order. A later category never takes an earlier one's color. Kalshi refiling a series, a missing listing or an older log found later can still reorder them.
- **Tags take the six colors by money put in** (`live_dashboard._tag_bands`), because there are far more tags than colors and the first six would leave most of the money in gray. What has been put in never falls, so the six change seldom. The returns table lists every tag.
- **Each step of price paid has one fixed shade of a single blue** (`live_dashboard._PRICE_RAMP`), whichever steps are there. There must be one shade per `config.LIVE_PRICE_BANDS`.
- **Each read adds a line** to `live_portfolio_log.jsonl` (time, cash, positions value, every holding) and to `kalshi_live_dashboard.log`. A line that cannot be written is a WARNING.
- **Only one thing is cached:** the daily prices of finalized markets (`LIVE_MARKS_CACHE_DIR`), which can never change.

## Two addresses, read-only

- **8766 serves the tab page and the account's data.** **8767 serves the Backtest, Data, Pairs and Models pages.** To a browser these are two sites, so nothing on those pages, nor the chart library they load, can read the account or press the defaults server's buttons on 8765.
- **It sends Kalshi GET requests only.** The client refuses any other method before sending, and every request has a timeout.
- **It answers only GET and HEAD, to its own address.** `/api/live` needs the page's own header, and refuses another site.
- **The Trading, Scheduler and Run frames show the defaults server's pages.** The tab page cannot read them or press their buttons. It only points them at addresses, built from messages whose sender and content it has checked.
- **The four page frames are sandboxed:** they cannot move the tab page, open a window or send a form. One whose tab stays hidden for 5 minutes (`LIVE_DASHBOARD_FRAME_UNLOAD_SECONDS`) is emptied. The Trading, Scheduler and Run frames never are.
- **The trading page is loaded again each time the reader comes back to its tab,** because a browser counts a page in a hidden frame as visible, so its buttons could otherwise be live already.

## Known limits of the Portfolio tab

- **A deposit's fee** is assumed to come out of the deposit, and a withdrawal's to be charged on top. Neither is checked. The cash check would show a mismatch.
- **Money that moves between two reads of one load** shows only in the cash check.
- **A run whose trade-log write failed** counts as Other bets. Its orders are only on the RESCUE lines in `kalshi_arb.log`.
- **A run logged while the Pacific time zone could not be loaded** is written in the computer's zone, which its banner names, and read as Pacific.
- **A sale of a bot pair** is recognised only when both markets sell within 10 minutes of each other. Otherwise the oldest contracts go first.
- **A read has no overall time limit.** Retries can stretch it past `LIVE_DASHBOARD_BUILD_WAIT_SECONDS` (5 minutes), and a request that arrives meanwhile gets a 503.
- **A dry run's sale row** that could not be used or that failed is treated as a real run's.
- **Your own fill on a market a run sold,** inside that run's window and before its first sale, can make the cash check read as a miss.
- **With a short history,** Sharpe and Sortino are noisy.

## Sorting the Portfolio tab's tables

- **Give every new column a `sort` value.** Each row carries `sort` beside `cells`: one plain value per column, or None where the cell shows "—". The page never reads a number back out of its text. Guard: `tests/test_live_dashboard.py::TestSortValues::test_every_row_has_one_value_per_cell`.
- **Order:** the first click puts numbers and times largest or latest first and words A to Z. The next click reverses it. Rows with no value come last either way.
- **Total rows have no `sort`** and never move.
- **The chosen order is kept by the heading's name,** so it outlasts a refresh that adds a column. The returns table's first heading changes with the breakdown chosen, but its order is kept by the name it opens with.

## The live defaults of 2026-09-27 — decision record

The operator chose these values on 2026-09-27. They are config.py's values today, and the seed's but for the size cap. A live run trades whatever is saved, so changing a value means saving new defaults.

| Setting | Choice | Figure recorded with it |
|---|---|---|
| Tier floors | Off | The rule before, with tiers on, returned 111.8% on the same backtest but lost 92.8% without its one best event |
| Spread band | 0 to 0.5 | The next band, 0 to 0.6, lost 49.9% with the same other settings, which the record lists as a sign that the result is fragile |
| `k` | 0.80 | Measured `k` at this band was 0.799 over 545 entries |
| Size cap | None in config.py, 10% in the seed | With `k` 0.80 a pair's stake stays under `1 − k`, 20% of the portfolio value |

The record gives no reason in words for the tier floors or the band.

- **`k` is not the same at every distance.** It measured 0.45 for deadlines 0 to 7 days apart, 0.996 for 8 to 15 and 0.994 for 16 to 30. K by days exists for this, and is off until saved.
- **A lower `k` with no size cap lets one pair pass 20%** (`LIVE_EXPOSURE_WARN_FRACTION`). `config.live_rule_warnings` says so on every run and on the Trading tab.

The backtest page it was chosen from showed 78.4% over 365 days (33 trades, worst fall 9.3%). Later backtest changes mean a page built now will not reproduce that.

**The evidence was against it, and the operator shipped it anyway:**

- **A week-by-week replay said stop.** The rule made 50.8% but fell 28.4% from its peak, past its 20% stop limit. Deadlines of one ladder, bought in consecutive weeks, lost together. One open trade per ladder (DR-76) now refuses that.
- **The result depends on the hour of entry.** On one set of data the rule returned 1.9% (worst fall 26.4%) entering Monday 09:00 Los Angeles, and 58.9% (worst fall 13.2%) at 09:00 UTC. Live runs now start every hour from 01:00 to 23:00 Pacific, which neither figure measured.
- **The choice was not a clear winner.** Its cell ranked 53rd of 468, and only 28.2% of the cells with tiers off made money.
- **A wrong quote inside a ladder is not caught.** On one saved market list (2026-09-22) these values found 48 pairs inside single events. One had a deadline between its two priced outside their range, most likely an empty ask (not verified). No check compares a pair with the deadlines between its two (`config.TIME_SERIES_SAME_EVENT_LADDERS`' comment).

The seed differs from the rule tested then in three ways: the 10% size cap, Rebalance yes, and "Skip if closing within" 7 days. None of the figures above measures those.
