# Live trading

How to save the live settings, use the dashboard, run the bot by hand, and turn on selling, rebalancing and model trading safely. Real money is at stake: follow each numbered list in order. [README.md](../../README.md) is the overview, and [How it profits](strategy.md) explains what the bot buys.

## In this file

- [Save the live defaults (do this first after upgrading)](#save-the-live-defaults-do-this-first-after-upgrading)
- [The dashboard](#the-dashboard)
- [Run the bot by hand](#run-the-bot-by-hand)
- [Turn on selling, rebalancing and model trading](#turn-on-selling-rebalancing-and-model-trading)
- [Live trading toggles](#live-trading-toggles)

Four words used throughout:

- **Pair:** two contracts on one question with two deadlines, one side of each bought together.
- **Lone leg:** the one contract of a pair still held after the other has paid out.
- **Kelly size:** how much of the account the bot stakes on one pair, worked out from the pair's price and its chance of paying. `k` is the setting that chance comes from.
- **Trim and add-on:** a trim sells the part of a held pair above its Kelly size. An add-on buys more of a held pair that is below it. Together they are "rebalancing".

## Save the live defaults (do this first after upgrading)

```bash
./start_dashboard.sh     # step 1, then open the dashboard's Trading tab (with no file yet, use step 1 of "Turn on live rebalancing")
```

Every live run starts from the saved live defaults, the file `live_defaults.json` in the repo root. A run refuses to start (exit `2`, nothing traded) while none are saved or the file cannot be used. That covers scheduled runs, runs by hand, dry runs and dev runs, with or without setting flags. The bot never falls back to other values.

After pulling a new version, do this in the checkout the scheduler runs from:

1. **Save the live defaults, if none are saved or the saved file is refused.** Stop `./start_dashboard.sh` and start it again (a server still running older code is refused).
   - **No file yet.** Follow [Turn on live rebalancing](#turn-on-live-rebalancing) from its step 1, which saves the starting values with rebalancing off. Do not start with `./start_dashboard.sh --seed`: its values turn Rebalance yes.
   - **A refused file.** The message names each setting this version does not have, or that is missing. The Trading tab shows the reason and no buttons, because the server never saves over a file it refuses. See [When the saved file is refused](#when-the-saved-file-is-refused).
   - **Check the save.** The page that Confirm and save lands on (`/saved`) must name that checkout's `live_defaults.json`. From then on every live run, the scheduled ones included, trades the saved values. A `main.py` flag still overrides a setting for one run.
2. **Rebuild the backtest page.** Run `python3 -m kalshi_betting.backtest --dashboard-only`. If that refuses the saved results because the code or their format changed, run a full backtest with the `--start-date` the page was built from. Without `--start-date` a backtest starts at 2024-01-01, a far longer download. The Trading tab works without this step, but until it is done the Backtest tab may not follow the Trading tab, and the Exclude menus may list only the names already excluded.
3. **Restart the scheduler, if it is running,** so it runs the new code. Do step 1 first: when it starts it can run a missed hour at once. It logs an ERROR at start while the file is missing or refused.

Selling stays off unless the saved file has a sell level, and rebalancing is on only if the file says so. Turn each on later, after the order check in [Turn on live selling](#turn-on-live-selling) or [Turn on live rebalancing](#turn-on-live-rebalancing) passes.

### When the saved file is refused

A file is refused when it is unreadable or malformed, holds a value the bot does not allow, or holds a setting this version does not have. Retired settings are `same_title_size_cap`, `add_to_held_pairs`, `trim_to_kelly`, `trim_min_rise`, `categories` and `tags`.

- **Fix it by hand:** take out each setting the message names and put in any it says is missing.
- **Or start again:** move the file away, keep it to read the old values from, and save new defaults as with no file.
- **Old lists of what to trade:** `categories` and `tags` listed what to trade, and today's settings list what to leave out. There is no exact conversion, so choose what to exclude again.
- **Rebalancing:** do not turn Rebalance yes for an account that did not both add to and trim its held pairs, except by the steps in [Turn on live rebalancing](#turn-on-live-rebalancing).
- **Old links and pages:** a link from an old backtest page is refused with "this link names same_title_size_cap, which is no longer used …" or "this link was built before Rebalance …". Open the trading page again from the Trading tab.

A few values that only a hand edit can produce can be traded but not shown on the Trading tab: a name with two spaces in a row, the same name twice or in two letter cases, or more than 400 names. The tab then has no buttons, says why, and links to the starting values. One Confirm and save there replaces the whole file.

### Before going back to older code

Older code refuses a file that holds a setting it does not know, and then every live run, scheduled or not, exits `2` until defaults are saved again there. Even with everything optional off, this version's file holds `rebalance_wait_days` and `buy_min_days_to_close`, which old enough code refuses.

- **Turn off and save first** whatever the older code lacks: Rebalance, Sell, Per-category k, K by days, Pair choice, Model rules or Model based trading.
- **Always set Model based trading to No and save.** Older code cannot use any model this version trained, and does not know the four single-contract kinds. Picking No does not bring back the settings the model switched off, so set those again on the same bar before you save.
- **Set K by days to No as well** if the older code is from before pairs could be 31 days apart. It accepts only K by days values for 16 to 30 days, and every live run there would exit `2`.
- **Move every checkout that trades together,** and restart the scheduler and `./start_dashboard.sh`.
- **Train again there, with one full backtest, before you choose a model** or use `--dashboard-only`. Older code cannot read this version's pair database, models or saved backtest, and a full backtest makes all three again. `python3 -m kalshi_betting.model_lab` alone stops with an error. Until then the older Trading tab still lists this version's files as the newest, and a live run there refuses them.

## The dashboard

### Start and stop the dashboard

`./start_dashboard.sh` starts two servers on this computer and opens the page:

- **The live dashboard,** `http://127.0.0.1:8766/`: the page with the tabs.
- **The defaults server,** `http://127.0.0.1:8765/`: the pages inside the Trading, Scheduler and Run tabs, where settings are saved and runs are started.

| Option | What it does |
|---|---|
| (none) | Opens the page on its Portfolio tab |
| `--seed` | Opens the trading page proposing the starting values, listed under [Live trading toggles](#live-trading-toggles) |
| `--no-browser` | Opens nothing and prints the addresses |
| `--help` | Lists the options |

Anything else is refused before a server starts. Closing a page saves nothing.

- **Stopping:** Ctrl-C stops both servers (so does a SIGTERM or SIGHUP sent to the script). A trading run already started keeps going. Stop the servers when you are done: any program on this computer that can reach `127.0.0.1:8765` could start a run while they are up.
- **Starting it twice:** if this checkout's servers are already running, the script opens the page and exits.
- **After a pull:** servers running older code are refused (exit `2` for the defaults server, a warning for the live dashboard). Stop them and start again.
- **Another checkout's server** on a port is refused too. Stop it first.
- **Python:** the script uses `python3`, or the one `KALSHI_PYTHON` names. It refuses to start if that Python cannot import the bot from this checkout, since the server would then run another checkout's code. Run the script by its own path, not through a link, and without `PYTHONSAFEPATH` set.
- **If the live dashboard stops within 2 seconds of starting,** the script says so and the defaults server opens its own trading page. If it stops later, the script says so and the defaults server keeps running.

Each server can also run alone: `python3 -m kalshi_betting.live_dashboard [--no-browser]` (read-only; the Trading, Scheduler and Run tabs then need the defaults server) and `python3 -m kalshi_betting.defaults_server [--seed] [--no-browser]` (opens `http://127.0.0.1:8765/confirm`).

### The tabs

- **Portfolio:** the account now, read from Kalshi. See [Portfolio tab](#portfolio-tab).
- **Backtest:** `backtest_dashboard.html`. Its filter bar and the Trading tab [follow each other](#how-the-backtest-tab-and-the-trading-tab-follow-each-other).
- **Trading:** where settings are saved and runs are started. See [The Trading tab](#the-trading-tab).
- **Scheduler:** starts the scheduler and lists its runs. See [Scheduler daemon](scheduler.md).
- **Data:** `eda_dashboard.html`, what the download cache holds. See [Data page](backtest.md#data-page).
- **Pairs:** `pair_data_page.html`, a report on the database of settled pairs. `python3 -m kalshi_betting.backtest --pair-data-only` also rebuilds it. See [Pairs page](backtest.md#pairs-page).
- **Models:** `model_dashboard.html`, which compares the trained models with your saved settings. See [Models page](backtest.md#models-page). The page shows your settings as they were at its backtest. When any have changed since, a note above it lists each one, then and now, and says a new full backtest is needed.
- **Run:** appears once a run starts from the Trading tab, and shows that run.

Each backtest rebuilds the Backtest, Data, Pairs and Models pages. Until one has, the tab names the command that builds its page. A tab with one of these four pages is emptied after 5 minutes hidden, to free memory, and opens again at the backtest's own scenario.

### Portfolio tab

```bash
./start_dashboard.sh                                      # opens http://127.0.0.1:8766/ on the Portfolio tab
python3 -m kalshi_betting.live_dashboard [--no-browser]   # the live dashboard alone
```

The tab reads the account from Kalshi each time the page loads or Refresh is clicked. From the bot's first live trade on, it shows:

- **The headline figures:** the portfolio value now (cash plus holdings, in US dollars), then Total return, Profit, Sharpe, Sortino, Mean trade and Median trade. The periods are All, 1Y, 6M, 3M, 1M, 1W and 1D (since midnight New York time).
- **The account's value over time,** stacked. Buttons above the chart choose what it is split by: **Category**, **Tag** or **Price paid** (what each contract was bought at, in steps of 10 cents). Cash is at the bottom and "Other bets", anything the bot did not buy, at the top.
- **The returns over the period,** in a table split the same way. The **$** and **%** buttons above it switch between dollars and percent. The bars under the table show the same returns.
- **The holdings now,** with each one's dollar and percent return over the period.
- **Notes and warnings.**

Click a column heading of any table to sort by it, and again to turn the order round. Rows showing "—" come last, and the Holdings, Cash and Total rows stay at the bottom.

How the figures are worked out:

- **The bot's purchases** come from `trade_log.xlsx`. Each is matched to the one Kalshi order that made it, inside that run's own time window. The log's times are Pacific time whatever zone the computer is set to.
- **The bot's sales** are never counted as purchases. A pair's two sale orders close that pair's purchase first. A sale of a lone market closes your own contracts in that market first, then the bot's. The cash the log shows before the sales is checked against the cash worked out from Kalshi's records.
- **Holdings** are valued at the midpoint of the best bid and ask (an empty side counts as $0 or $1). With both sides empty, the last trade is used, then the latest earlier daily price, then the cost. A decided market is valued at its payout.
- **Total return** is time-weighted: a deposit or withdrawal is taken out at the moment it lands. Interest and rewards Kalshi pays count as profit, and the notes say how much they came to.
- **Sharpe and Sortino** compare return with its ups and downs. They use whole days only (midnight to midnight, New York), less the 8-week Treasury bill yield on the money held in positions. With fewer than two whole days they show "—".
- **Mean and median trade** count each pair once, open pairs at today's value.
- **A category's return** is its profit over what it put in: its value at the start plus the most cash it had out since. A sale counts as cash back, not as a loss. A tag's and a price step's are worked out the same way.
- **A purchase's tag** is the first tag Kalshi lists for its earlier contract, and "General" when it lists none. Two categories' tags of the same name count as one.
- **The price paid** is each contract's own price, before fees, from Kalshi's record of the order. A pair's two contracts are usually in two different steps: YES bought at 30 cents is under 30–40¢, and NO bought at 55 cents is under 50–60¢. At most one of the two pays out, so read a step as how contracts at that price did, not how pairs did.
- **A holding's return** covers the contracts held when the period starts, at that day's price, and those bought since, at cost with fees. A sale takes the oldest contracts first. The percent is weighted by dollars and by days held.
- **Colors** stay with a category between loads, unless the bot's purchases or their categories change. Six categories have a color of their own, and the rest are drawn together in gray as "More categories". Of the tags, the six with the most money put in have the colors, and the rest are "More tags". The returns table still lists every one. Price steps are always the same blues, darker for a higher price.

The tab is read-only. It sends Kalshi only GET requests and never loads the code that places orders. The backtest, Data, Pairs and Models pages come from a separate address (`127.0.0.1:8767`), so nothing on them can read the account. Each load adds one line to `live_portfolio_log.jsonl`.

Known limits:

- How deposit and withdrawal fees are charged is assumed, not checked.
- A run whose trade-log write failed counts as Other bets.
- A run logged while the computer could not load the Pacific time zone is written in the computer's own zone (its banner names it) but read as Pacific.
- A sale of a bot pair is recognised only when both markets are sold within 10 minutes of each other.
- A record from Kalshi that cannot be read stops the whole read with an error, so no figure is quietly wrong.
- A read has no overall time limit.
- With a short history, Sharpe and Sortino are noisy.

### The Trading tab

```bash
./start_dashboard.sh           # the Trading tab shows http://127.0.0.1:8765/confirm
```

The tab shows the defaults server's trading page, under a note naming that server and a Reload button. The server must be running. The dashboard cannot read or press the page: every save and every run goes through the page's own buttons and checks.

It opens on the saved live defaults, so it reads "0 of 18 settings change". With none saved it proposes the starting values, every setting counts as a change, and Dry run waits for a save.

From top to bottom the page has:

- **The dropdown bar.** Choosing a value loads the page again with that proposal and saves nothing. See [The Trading tab's dropdown bar](#the-trading-tabs-dropdown-bar).
- **The comparison.** The defaults in force beside the proposed ones, with every change highlighted.
- **Red warnings.** Each warning a live run would log about the proposal, for example a price-gap range in which no pair can trade, or one pair staking more than 20% of the portfolio value.
- **Three buttons,** always in this order:
  - **Dry run** runs the bot on the real account with the proposed settings, sends no orders and saves nothing. It adds "simulated" rows to `trade_log.xlsx`. It needs some defaults saved first.
  - **Confirm and save** saves the proposal as the live defaults. With nothing changed it writes nothing and says so.
  - **Confirm and trade,** last and set apart below a red line, places real orders. It saves the proposal first if anything changes, and starts the run only once the file has been written and read back.

If the saved defaults change while the page is open, pressing a button saves and trades nothing and shows the page again. The buttons turn on one second after the page appears, once the mouse moves or a key is pressed. Coming back from another tab loads the page again, unless a button press is still on its way.

### The Trading tab's dropdown bar

The bar has 19 menus. Each offers the values the backtest tests, plus the value in force, and leaves out a choice that cannot apply. For example, Rebalance no leaves only "any" under Min. price movement and "maturity" under Rebalance until, and with no sell level Min. days to maturity offers only "any". [Live trading toggles](#live-trading-toggles) says what each setting does.

- **Model based trading** and **Model** price each pair at a trained model's forecast in place of `k`. The Model menu lists the newest file of each kind that passes the model file checks, for example "XGBoost · trained Dec 18", with the saved one marked "(saved)". A grey note says why one is left out.
  - At Yes the page shows the model, what it learned from and how its kind scored when tested month by month. For a single-contract model it also says how a pair's chance is made. In red it names what model mode switches off, that one trade can reach your whole size cap, and any change of model.
  - When the model file fails those checks, the page says why in red and its buttons are off. The Scheduler tab then refuses to start a scheduler.
  - Once saved, every real-money run trades with that file until you pick No and save. Follow [Turn on model trading](#turn-on-model-trading).
- **Model rules** says which pairs the model may buy. "All pairs" is every pair it gives a chance. "My rules" keeps your own Spread band and Skip if closing within, and puts your saved values of both back. It does not keep your Tier floors, and the page says so in red when your saved settings use them. A red line also warns when your rules would leave no pair out. With no model there is only "All pairs".
- **Per-category k** offers No, Yes (the saved table, or with none saved the latest backtest's `k_table.json`) and Yes (new table), the latest backtest's table where it differs. A new backtest never changes live trading until you pick its table and save.
  - At Yes nine settings are held at the values the table needs, `k` is kept but unused, and nothing is excluded. Size cap and Wait after a trade still apply, but their menus offer only the value they have. Pick No first to change them. Pair choice, Rebalance and Rebalance until stay free.
  - Do not save a table measured before 2026-12-16: it was measured mostly on pairs the bot no longer buys, and nothing refuses it. The page shows the dates after "Built from".
  - The page shows the whole table when a proposal turns it on or changes it. In red it says what turning it off keeps, and that turning it on lifts a minimum price movement.
  - Picking No opens every menu again, but the held settings keep their fixed values until you change them.
- **Pair choice** is "Widest gap" or "Highest expected return".
- **K by days** offers No, Yes (the saved values, or with none saved the latest backtest's `k_by_days.json`) and Yes (new values). Yes needs Pair choice at "Highest expected return" and the settings the values were measured with. A grey note says why Yes is not offered.
  - At Yes, Spread band, Tier floors, Skip if closing within, Pair choice and both Exclude menus are held at those settings. `k` is kept but unused, and Per-category k and Model based trading stay off.
  - To change a held setting, pick No first. New values for it need a full backtest.
- **Exclude categories** and **Exclude tags** send their ticks with their own Apply button. The three buttons are off until Apply has loaded the page again. The menus list every excluded name, then the names in `backtest_filter_names.json`, which each backtest writes. Without that file they list only the excluded names, and a grey note says so.

A link that names no per-category k, K by days, pair choice or model keeps the saved one. A link that moves a setting one of them holds is refused and asks you to pick No first. A link that names a table no longer saved or on file shows the saved defaults with a note.

**Read the highlighted changes before you press Confirm and trade.** A link can open this page with settings someone else chose, and one press would save and trade them. A made-up link can also name a look-alike of a category (one Cyrillic letter, say) in place of the real one, which is then not excluded.

### How the Backtest tab and the Trading tab follow each other

The backtest page's filter bar has no save or trade button. Inside the dashboard, it and the Trading tab show the same settings wherever the backtest page can show them. Opened on its own, the backtest page moves nothing.

- **At the start** both show the Trading tab's first proposal.
- **A choice on the Backtest tab's bar** moves the Trading tab to it, whether or not the backtest simulated that exact scenario. Only the settings you chose change. The Scenario Explorer's own menus never move it. Nothing is saved until you press a button on the Trading tab.
- **Rebalance and Sell shut each other on that bar.** Choosing Rebalance yes also sends no selling, which turns a saved sell level off. Naming a sell level needs Rebalance no first, which turns saved rebalancing off. To have both, choose on the Trading tab.
- **Weighting never reaches the Trading tab.** Live runs always size by Kelly. At another weighting nothing is sent and a red note says so. Opening the Trading tab puts the Backtest tab's bar back on Kelly and on the Trading tab's settings, so what you picked there at another weighting is dropped.
- **Exclude menus:** ticks become live exclusions, and names the page does not list stay excluded. A category with every tag ticked is sent as the whole category. One with some ticked is sent as those tags only, so a tag the backtest never saw trades live.
- **Model based trading Yes** proposes a file of the kind shown: the Trading tab's own if it is that kind, else the one the backtest's replays used. `k`, Min. price movement, Wait after a trade and Model rules stay as the Trading tab has them. The page's model figures cover all pairs, even at "My rules".
- **K by days and Pair choice** have no menu there. A choice that moves a setting K by days was measured with switches K by days off on the Trading tab, and a red note says so.
- **A change on the Trading tab** moves the Backtest tab's bar and redraws it. A red note names each setting the bar cannot show, for example a "Skip if closing within" choice the page has no results for.
- **Grey notes** beside the menus say what the Trading tab will propose in place of the saved defaults.

A choice the Trading tab cannot take is not sent, and the red note says why:

- the backtest did not record that spread band, `k` or size cap;
- the ticks leave no trade in the scenario;
- every tag of a category is ticked while a category whose name differs only in letter case keeps one (live runs read the two as one category);
- the server refuses a name: one reading "any" or "none", or a tag of a category whose name holds " · ";
- the proposal is too long: more than 400 categories or 400 tags, or an address over 65,512 bytes (65,178 as the page sends it back).

### Trade from the browser

```bash
./start_dashboard.sh           # then use the dashboard's Trading tab (on its own: http://127.0.0.1:8765/confirm)
```

```text
Backtest tab's filter bar ◄── same settings, both ways ──► Trading tab (opens on the saved defaults)

Trading tab:
  [dropdown bar]       the page again with the new proposal; nothing saved
  [Dry run]            start a run that sends no orders
  [Confirm and save]   save if changed
  [Confirm and trade]  save if changed, read the file back, start a real-money run

Run tab: the run's page, reloading every 2 seconds until it ends
```

Each run is its own `python -m kalshi_betting.main --mode prod` process, given all eighteen settings as flags. Its files are in `live_runs/<id>/`: `result.json` ([what it did](#run-result-file)) and `output.log` (everything it printed). When it ends, its page shows the outcome (trades completed, a dry run's would-be trades, no trades, not traded and why, or an error), every sale and pair with its category, the warnings, the balances and the end of the log.

**A button that does not apply** is shown disabled with the reason beside it: no saved defaults for a dry run, a run from this server still going, or, for Confirm and trade only, another live run or the order probe holding this computer's [live-run lock](scheduler.md#scheduler-daemon).

**A run is never stopped by the server.** Ctrl-C on the server or closing its terminal leaves it going, and its page works again after a restart (`http://127.0.0.1:8765/` lists the newest runs). Keep the Mac awake until it finishes. A page calls a run possibly hung after four hours: check Kalshi before stopping it by hand. When the V2 probe holds the lock and waits at a question, the page says to finish the probe in its terminal instead, because stopping it there can leave a small position open. A run stopped by a kill signal writes no result, and its page says to check your positions.

**A second click does nothing twice.** It lands on the page the first one produced.

**When the last real-money run needs attention,** the trading page shows a red warning, and Confirm and trade (and Start scheduler) needs a box ticked first. This happens when the last finished real-money run, started here or by the scheduler, exited `20` or ended without a clean result: no result written, stopped by a signal or the time limit, an error after it began sending orders, or, for a scheduled run, an end the scheduler never recorded (it was stopped, or the computer shut down, during the run). Then:

1. **Read that run's result.** For a scheduled run, the warning names it by its start time. Its result is in `scheduled_runs/` and its log lines are in `kalshi_arb.log`.
2. **Check your positions, and each shard's cash,** in the Kalshi UI. Start no other real-money run until you understand what happened: not from this page, not from a terminal, and not by the scheduler. A running scheduler does not stop by itself after such a run, so stop it.
3. **If it reports a V2 order-mapping disproof, stop trading.** That means an order did not do what the bot expects. Stop the scheduler if it is running, do not run `main.py --mode prod`, and do not press Confirm and trade. Then undo by hand in the Kalshi UI what its CRITICAL line names: close out a market the account did not hold before the run, and put one it did hold back to what it held.

The warning clears only when a newer real-money run sends an order or a sale and ends cleanly (exit `0` or `40`), which can take days. Until then the box is needed every time. Runs that stopped before sending anything (exit `2`, `10`, `30` or `50`), clean runs that sent nothing, dry runs and runs still going neither raise nor clear it.

## Run the bot by hand

Run every command from the repo root. Start with the probe, then a dry run, before any run that sends orders.

`main.py` and the scheduler show their log in the terminal as well as in their log file (`kalshi_arb.log` and `kalshi_scheduler.log`). A backtest writes only to `kalshi_backtest.log`.

### Live V2 order-mapping probe (~1 cent of real money)

```bash
python3 -m kalshi_betting.v2_probe --ticker <TICKER> [--step no-mapping|unfillable-ask|yes-close|transfer] [--dest-shard N] [--yes]
```

The probe checks on the real account that Kalshi's order system ("V2") does what the bot expects. A person runs it; the bot never does. Each step risks about one cent.

| Step | What it proves |
|---|---|
| `no-mapping` (default) | A sell order on YES opens a NO position, and a reduce-only buy order closes it |
| `unfillable-ask` | An order that cannot fill at once is canceled whole |
| `yes-close` | A held YES is sold by the order live selling and trimming send |
| `transfer` | A transfer between Kalshi's exchange shards moves the amount intended |

**What must pass, and when:**

- `no-mapping` and `unfillable-ask`, before you let the bot trade unsupervised.
- `yes-close`, before you save a sell level or turn rebalancing on.

**Before you run it:**

- Pick a liquid, cheap market the account holds nothing on, and cancel any order of your own resting there.
- Check that no live run is trading. The probe holds the live-run lock until its step ends, waiting at a question included. If a live run holds the lock, the probe stops with exit `2` before contacting Kalshi. A scheduled run that starts while the probe holds it stops with exit `50` and skips that hour.
- `--ticker` is required for the order steps. `--yes` skips the questions.
- `--dest-shard N` picks where the `transfer` step sends money (1 unless given). It may not be shard 0, the source: that is refused before anything is sent.

**Read the result:**

| Exit code | Result | What to do |
|---|---|---|
| `0` | PASS | Go on |
| `1` | FAIL | Stop trading (the scheduler, the dashboard and `main.py --mode prod`) and read its warnings |
| `2` | NEUTRAL: nothing proven, a bad argument, or the lock was held | Read why and run it again. It is no reason to stop the bot |

- **After a FAIL,** close a position in the Kalshi UI only when the printed warnings say to, and never one the bot holds. When a reply cannot be read or the mapping is disproven, the probe does not send the closing order, because that order relies on the mapping. It names what to close by hand.
- **After a failed `transfer`,** check each shard's cash in the Kalshi UI before you move anything. The transfer may still land, and moving it by hand would then move it twice. When it is the move back that failed, the probe prints what each shard held before the step, to compare with.
- **After an interrupted probe,** check the account in the Kalshi UI: a position of 0.01 contracts may be open.
- **Short waits are normal.** Kalshi's position record can lag an order, so the probe reads it again after 1, 2 and 4 seconds before judging.
- **`yes-close` passes only** when the account reads exactly flat and the sale's reply reports the 0.01 sold with nothing left.
- **The fee line has no verdict.** It compares the fee Kalshi charged per contract with the bot's formula, to show a large surprise. On so small an order Kalshi's rounding is a large part of the fee.

### Dev dry-run (sandbox simulation, no real orders)

```bash
python3 -m kalshi_betting.main --mode dev                           # virtual $1,000 balance
python3 -m kalshi_betting.main --mode dev --sandbox-balance 5000    # another virtual balance
```

Dev mode scans Kalshi's sandbox markets and writes `dev_simulation_<date>.xlsx`. It never sends an order, holds nothing, and still needs saved live defaults. `--mode dev` is the default when `--mode` is left out.

- **`--dry-run` changes nothing in dev mode.** The log says `--dry-run is inert in dev mode`.
- **`--sandbox-balance` changes nothing in production,** and is not a way to limit a real run: the orders would be full size. The log says `--sandbox-balance is inert in prod mode`. Use `--dry-run` to send no orders.

### Production dry-run (discover trades but don't submit)

```bash
python3 -m kalshi_betting.main --mode prod --dry-run
```

This uses the real account and real markets but only reads, so no order is sent. It still adds a row per trade it found to `trade_log.xlsx`, with the status `simulated`. Do this before the first real run and after every change of settings.

### Production (real money)

```bash
python3 -m kalshi_betting.main --mode prod
```

This trades real money at the saved live defaults, unless a flag overrides one for this run. It reads the account and the markets, then makes any sales and trims the settings ask for, then buys. Each pair's two orders go one after the other, and each fills whole or not at all. Results go to `trade_log.xlsx`.

**Before the first run, know what the starting values rest on.** The operator chose them against the bot's own test: replayed week by week, the rule made 50.8% but fell 28.4% from its peak, past the 20% limit that meant "stop". Results also move a lot with the hour of entry. On one set of data the rule returned 1.9% (worst fall 26.4%) entering at 09:00 Los Angeles time, and 58.9% (worst fall 13.2%) at 09:00 UTC. The full record is in [the live defaults notes](../claude/key-patterns/live-defaults-and-dashboard.md). The bot also buys two deadlines of one event ("ladders"); `TIME_SERIES_SAME_EVENT_LADDERS` in `config.py` explains that rule.

- **Sizing** uses the portfolio value: the cash on every shard plus Kalshi's value of the open positions. Spending is limited to the cash. A run stops with exit `10` when the portfolio value is below $50. Cash alone below $50 only logs a WARNING.
- **One real-money run at a time.** While another holds the live-run lock, this one stops with exit `50` before contacting Kalshi. See [the scheduler page](scheduler.md#scheduler-daemon).
- **Sleep:** the run keeps the Mac from idling to sleep. Closing the lid, the Apple menu, a low battery or anything else that puts the Mac to sleep can still pause it until it wakes.
- **Memory:** the log gives the run's peak memory after reading the markets, after finding pairs and at the end. The last line is a WARNING at 1,024 MiB or more (`LIVE_PEAK_RSS_WARN_MIB`), so growth shows before a small machine runs out. It never changes what a run trades.

### What the exit codes mean

| Code | Meaning |
|---|---|
| `0` | The run completed, whether or not it found a pair |
| `1` | An error stopped it |
| `2` | It refused to start: a bad flag, no usable saved defaults, or a model file that cannot be used |
| `10` | The portfolio value was below $50 |
| `20` | A person must check the account and the trade log now |
| `30` | Nothing was scanned |
| `40` | It bought nothing because it could not tell what the account already holds |
| `50` | Another real-money run, or the probe, was in progress |

**After exit `20`,** stop the scheduler if it is running and start no other real-money run until you have checked the account. The CRITICAL and ERROR lines in `kalshi_arb.log` name the markets. The status in `trade_log.xlsx` says what happened:

- **`rollback_failed`:** the first half of a pair was bought, the second was not, and the bot could not sell all of the first half back. Those contracts are still open, with nothing against them. Close them by hand, but only the ones this pair bought.
- **`manual_review`:** the bot could not tell what an order did, so it sent nothing more. Compare the position with what the account held before the run.
- **`unbalanced`:** a sale left one side of a pair larger than the other. The log says what to sell.
- **No such row:** a transfer of cash between shards was not confirmed. Check each shard's cash.

[Exit codes](scheduler.md#exit-codes) says what the scheduler does after each.

### Limit how far out a contract's deadline can be

```bash
python3 -m kalshi_betting.main --mode dev --max-horizon-days 14
```

With `--max-horizon-days N`, in dev or production, the bot buys only from markets closing within N days of now. N is a whole number above 0. Without the flag there is no limit. The log says `Horizon filter: kept N of M markets closing on or before <time>`, where the time is exactly N days from the run, not a midnight.

"Skip if closing within" works the other way: it keeps only markets closing at least that many days out. A limit at or below it leaves nothing, or next to nothing, to buy. The run logs a WARNING and goes on. In production, sales and trims are not held back.

### Run result file

```bash
python3 -m kalshi_betting.main --mode prod --dry-run --result-file /tmp/run_result.json
```

`--result-file PATH` makes a production run, dry or not, write what it did to PATH as one JSON object. The dashboard and the scheduler pass it for every run they start (`scheduled_runs/<run>.result.json` for the scheduler). `--mode dev` refuses it with exit `2`. The file holds balances and trades, so keep it private: the example writes it outside the repo.

**Read the exit code first.** Any file already at PATH is removed at the start, and two endings leave none: a refusal before logging starts (exit `2`, reason in the terminal) and a kill signal. A failure to write the file is logged as an error and never stops the run or changes its exit code.

| Field | What it holds |
|---|---|
| `format`, `mode`, `dry_run` | `live-run-result-v1`, the mode, and whether orders were withheld |
| `started_at`, `finished_at` | Times in UTC |
| `exit_code`, `error` | The exit code, or `null` with the error on one line when an error stopped the run |
| `settings`, `defaults` | The run's settings as logged, and which saved file they came from |
| `message` | The line the run stopped or finished on |
| `balance_before`, `balance_after` | Cash on every shard before and after trading, in dollars; `null` when not read |
| `portfolio_value_before` | Cash plus Kalshi's value of the open positions, or the cash alone when that value was unread or refused |
| `submission_started` | `true` once a real-money run began sending orders. With no `trades` listed, orders may still have gone out |
| `trades` | One entry per pair the run took to its orders |
| `sales` | One entry per held position sold, trimmed or tried |
| `cash_after_sales` | Cash after the sales: read from Kalshi, or an estimate in a dry run; `null` when no sale was tried |
| `warnings`, `warnings_dropped` | Every ERROR and CRITICAL line whole, the first 50 WARNING lines cut at 500 characters, and how many more there were |

- **In `trades`:** each entry has the status, any error, the title, the two markets with the side, count and price they were sized at, the cost with fees, the profit if it wins, `adds_to_held` (contracts already held, for an add-on), and the Kalshi `category` and `tag` (`null` when the listing was not read). What really filled depends on the status.
- **In `sales`:** each entry has the title, status, `kind` (`take_profit` or `kelly_trim`), level, days left, cost, proceeds, profit, the share of potential profit reached, and each market's side, contracts held, contracts sold and price. A trim has no level or share, and its money figures cover only the part it set out to sell.
- **`sent`,** in both, is `true` when an order went to Kalshi or may have.

## Turn on selling, rebalancing and model trading

Each of these is off, or saved off, until you turn it on. Follow the steps in order, one feature at a time. Once saved, each applies to every live run, the scheduled ones included.

### Turn on live selling

```bash
python3 -m kalshi_betting.v2_probe --ticker <TICKER> --step yes-close                 # step 1 (about 1 cent of real money; you run it)
python3 -m kalshi_betting.main --mode prod --dry-run --sell-at 80 --sell-min-days 7   # step 2 (no orders)
```

With a sell level saved, every run first sells each held position that has reached that share of its potential profit, before it buys anything. The starting values save no level. [Selling a held position](strategy.md#selling-a-held-position) explains how a sale is judged and sent.

1. **Verify the sale order.** Run the probe's `yes-close` step on a liquid, cheap market the account holds nothing on, and see it PASS. No other step sends the order that sells a held YES. A held NO is sold by the closing order the `no-mapping` step checks.
2. **Dry-run the rule.** Run the second command. It sends no orders and saves nothing. `--sell-min-days 7` leaves out positions within 7 days of maturity. A low level such as `--sell-at 5` is likelier to show a sale. In `kalshi_arb.log` check:
   - one `Take-profit check (sell at 80%): …` line per held position, ending `-> sell`, or `-> keep` with the share of potential profit it reached at each daily check;
   - a `Not selling …` line, with the reason, for each position it could not judge;
   - `Positions to sell this run: N of M`, then `[DRY RUN] Would sell …` with the orders of each sale;
   - `Dry run: sizing as if the sales filled — cash $X (+$Y)` when something would sell, since the buys are then sized on that cash.
   - Compare each sale with the Kalshi UI: the prices with the order book, and the cash with what the position cost.
3. **Save the level.** On the Trading tab choose a Sell level, and a Min. days to maturity if you want one. Check the highlighted change and press Confirm and save. Everything else, rebalancing included, stays as it is.
   - Choosing it on the Backtest tab's bar instead may turn saved rebalancing off: there, Sell opens only while Rebalance is no.
   - Or use a [settings link](#settings-links) with `sell_at=0.85` (and `sell_min_days=7`).
4. **Check the next run.** Its `Live settings:` line must read `sell at 85% of potential profit` for a level of 85%.

`--no-sell` sells nothing at a level for one run, whatever is saved. It does not stop trims; `--no-rebalance` does. To turn selling off, choose Sell off on the Trading tab and save. The first dry runs are recorded in [the selling notes](../claude/key-patterns/selling-and-rebalancing.md).

### Turn on live rebalancing

```bash
./start_dashboard.sh                                                                  # step 1, then open its link below
python3 -m kalshi_betting.v2_probe --ticker <TICKER> --step yes-close                 # step 2 (about 1 cent of real money; you run it)
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance --min-price-move 10  # step 3 (no orders)
./start_dashboard.sh --seed                                                           # step 4, once step 3 checks out
```

With rebalancing on, a run first trims each held pair that has grown past its Kelly size, and may then add to a held pair below it. A lone leg is trimmed too, when its earlier market paid out $0. The starting values have it on, but a saved file that leaves `rebalance` out reads it as off. [Trimming a held pair](strategy.md#trimming-a-held-pair) and [Adding to a held pair](strategy.md#adding-to-a-held-pair) explain the rules. "Rebalance until", "Wait after a trade" and the minimum price movement hold back trims and add-ons alike.

**While rebalancing is on, some changes of settings sell.** A lower size cap or a higher `k` makes Kelly sizes smaller, so the next run trims each held pair now above its new size, once its wait has passed, before it buys. This is so whether the change is a flag, a save or Confirm and trade.

- A shorter wait after a trade can make those sales come sooner.
- With per-category k or K by days, a higher `k` anywhere in the table does the same. Turning one of them off can also trim pairs it never trimmed. For per-category k, those are pairs whose series Kalshi's category listing lacks. For K by days, they are pairs whose days between deadlines cannot be read or are over 31, and lone legs whose partner closed away from its deadline.
- The trading page shows a red line, `with Rebalance yes, these settings can sell more of the held pairs: …`, before you save. That is the only warning for a saved change: later runs log none. A real-money run logs the same line as a WARNING only when its own flags make the change. Dry-run new settings first.

Turn it on in this order:

1. **Save the live defaults with rebalancing off.** Do not start with `./start_dashboard.sh --seed`, which turns Rebalance yes.
   - Run `./start_dashboard.sh` and open `http://127.0.0.1:8765/confirm?tier_floors=off&spread_min=0.0&spread_max=0.5&k=0.8&size_cap=0.1&rebalance=off`. With no file saved, the Trading tab opens on the starting values, and choosing Rebalance no there proposes the same.
   - Review the table, press Confirm and save, and check that the page it lands on (`/saved`) names that checkout's `live_defaults.json`. From then on every live run trades these values and neither adds to nor trims a held pair.
   - Do not add a `source` note to the link: the server refuses the starting values' note on any other values.
   - If the saved defaults already have rebalancing off, start at step 2. If the file is refused, [fix or replace it](#when-the-saved-file-is-refused) first.
2. **Verify the sale orders.** Run the probe's `yes-close` step on a liquid, cheap market the account holds nothing on, and see it PASS. A trim sends the same orders as [live selling](#turn-on-live-selling).
3. **Dry-run the rule.** Run the third command (leave out `--min-price-move 10` if you want no minimum). It sends no orders and saves nothing. Check each line in [What to check in the rebalancing dry run](#what-to-check-in-the-rebalancing-dry-run) against the Kalshi UI. **Stop here and leave rebalancing off** if:
   - the value of the open positions is missing or refused;
   - a cost or its fees are wrong;
   - a pair's kind, last-trade day or prices are wrong; or
   - the trims would sell more at once than you want (the `+$Y` on the `Dry run: sizing as if the sales filled — cash $X (+$Y)` line).
4. **Save the setting.** Use one of these, then check that the next run's `Live settings:` line reads `rebalance yes | min price movement any`, or the minimum you chose, `min price movement 10c`.
   - Run `./start_dashboard.sh --seed` and press Confirm and save. After step 1 the page shows 1 of 18 settings change. It also sets every other setting to its starting value.
   - Or choose Rebalance yes on the Trading tab, then the Min. price movement and Rebalance until you want, and press Confirm and save. The rest, a saved sell level included, stay as they are.
   - Or use a [settings link](#settings-links) with `rebalance=on` (and `min_price_move=0.1` for a 10-cent minimum).
   - Choosing it on the Backtest tab's bar instead also turns a saved sell level off.
5. **Watch the first live trim.** Read its order lines in `kalshi_arb.log`: two for a pair, one for a lone leg.
   - `Not sold '…': … nothing sent on …` means the first of a pair's orders filled nothing, so nothing was sold. A lone leg's reads `Not sold '…': …` alone.
   - `Sale order on <ticker> raised…` beside it means the request ended in an error: Kalshi refused it, or no answer came back. The bot then reads the account to see what sold.
   - `SALE LEFT A PAIR UNBALANCED` (a CRITICAL; the trade log and the run page say `unbalanced`) means one side sold more than the other. The line says what to sell by hand. A lone leg can never end this way.
   - `SALE OUTCOME UNKNOWN` (a CRITICAL) means the bot could not tell what sold. Check both positions in the Kalshi UI.
   - After a refused order, an unbalanced pair or an unknown outcome, save rebalancing off until you understand it.
   - A WARNING after a small trim that `Kalshi's value of the open positions (…) is not used: this run's sales sold, or may have sold, contracts, yet it is not below …` is expected. That run sizes its buys on the cash alone and adds to nothing.
   - Then do another dry run with `--rebalance` and compare the trimmed pair's `cost $C (fees $F)` with the Kalshi UI, to learn how Kalshi restates a pair's cost after a part sale.

**To turn it off,** choose Rebalance no on the Trading tab and press Confirm and save. By [settings link](#settings-links), give both `rebalance=off` and `min_price_move=off`: a saved minimum with rebalancing off is refused. `--no-rebalance` turns it off for one run. Turn it off before [going back to code](#before-going-back-to-older-code) that does not know the setting.

#### What to check in the rebalancing dry run

These lines are in `kalshi_arb.log`, in about this order:

- **`Sizing on portfolio value $X = cash $Y + open positions $Z`** must show the open positions as a dollar figure, not `not read`, with no WARNING after it that `Kalshi's value of the open positions (…) is not used`. In either case the run trims nothing and adds to nothing, and says so (`Not trimming this run: …`, `Not adding to held pairs this run: …`).
- **`Fills read: N on M market(s), <oldest day> to <newest day> (UTC)`** is Kalshi's recent list of the account's trades. It must reach back at least the days of the wait, or nothing is trimmed or added to.
- **`Archived fills read: …`** appears only with a minimum price movement, when a held market has no trade in the recent list. The run then looks for that trade in Kalshi's archive. If `The archived fills are not used this run: …` follows, or neither list has a trade for the pair, that pair is neither trimmed nor added to.
- **`Resting orders on the account: N`** must be 0, or the run trims nothing: Kalshi counts a resting order's cash in neither the balance nor the positions. Cancel your own resting orders before a run that should trim. If every run warns that `the account's resting orders could not be read`, Kalshi's order list no longer answers, and trimming stays off.
- **`Kelly trim sizes on …`** gives the value trims are sized on. Check how far apart Kalshi's value of the open positions and what they would fetch at this run's bids are.
- **`Kelly trim check: …`** is one line per held pair. Check the pair's kind, the day it last traded and, with a minimum, its price then and now. `$V a pair at the best bids` is the two held sides' best bids added, less the fee, so it is below the bids the Kalshi UI shows. A lone leg's line names its paid-out partner (`(alone: YES <ticker> paid out $0)`) and is priced `a contract`: check that market's settlement, side and count.
- **`Pairs to trim this run: N of M`** (and `Lone legs to trim this run (partner paid out): N of M`), then one `[DRY RUN] Would sell …` line per trim. A `-> sell` counts only if this line counts it. A WARNING that starts `Not trimming any held pair this run, including any marked '-> sell' above: …` cancels every trim of the run.
- **`Held pair to add to: …`** (and `Held market to add to (its partner has paid out): …`) is one line per pair. Check `cost $C (fees $F)` against the pair's trades: count times price, plus fees, both sides together. Check `worth $W at today's prices` against count times the ask of each side held.
- **`Add-on check: … -> may add`** or **`Not adding to …: <reason>`** for each pair, then `Held pairs that may be added to this run: N of M`.

### Turn on model trading

```bash
python3 -m kalshi_betting.model_lab --show-pins                                       # step 1 (no orders)
python3 -m kalshi_betting.main --mode prod --dry-run --model '<the pin JSON>'         # step 3 (no orders)
```

With a model saved, every run sizes, trims and adds to each pair at a trained model's forecast of the chance it pays, in place of `k`. The starting values save none. Every real-money run then trades with that one file until model mode is saved off.

- **Seven settings are held:** tier floors off, spread band 0–1, no sell level, no minimum of days, "Skip if closing within" off, per-category k off and K by days off. With Model rules at "My rules", your own spread band and "Skip if closing within" stay.
- **One trade can reach your whole size cap.** A model's forecast has no ceiling the way a fixed `k` has.
- **A single-contract model can ask for most of the account.** It forecasts each contract alone, and a pair's chance of paying is 1 less (the later contract's chance less the earlier one's), capped at 99.9%. The cap is reached whenever the two forecasts are equal or cross. For a pair that costs 80c with its fee, Kelly then asks for $995 of a $1,000 account, and for one that costs 99c, $900. If the event then happens between the two deadlines, the whole stake is lost. The size cap is the only setting that makes the stake smaller, so save one below 100% before you trade such a model.
- **This has happened on real prices, and some of those pairs lost.** In an offline test on the twelve months of 2026, these models priced 100 different pairs at 99.9% at hours when they could be bought, and 7 of them lost. The models had learned from about a quarter of the single contracts a full download stores, so your figures will differ. Low cap figures on the Models tab do not clear a model, and neither do figures of 0: they are about each month's own model, and a live run trades another file. Never trade one of these models without a size cap.
- **Such a pair can be bought first, with its full stake.** Both Pair choices rank pairs by a score per 30 days. So a pair with a small price gap that closes within days can come before every other pair and take its full stake, up to your size cap. With no size cap that is most of the cash. To keep such pairs out, set Model rules to "My rules" with a number of days at Skip if closing within. "All pairs", where Model rules starts, turns that rule off.
- **With Rebalance yes, it can also sell what you hold.** Turning a model on, turning it off or changing to another one gives every held pair a new Kelly size. The next run can then sell part or all of a pair, once its wait has passed. The Trading tab says so in red.
- **A pair the model does not score** is not bought, added to or trimmed that hour. See [When a pair gets no score](#when-a-pair-gets-no-score). A lone leg is never trimmed or added to.

Turn it on in this order:

1. **Check the model files.** The first command prints, for each kind (logit, random forest, XGBoost, neural network, and the single-contract model of each), the newest file that passes the checks, as a ready `--model='…'` argument. A full backtest trains the models, and so does `python3 -m kalshi_betting.model_lab`. Training never removes old files, so a saved model stays usable.
2. **Compare it with your saved settings.** On the Models tab, read how each kind scored when tested month by month. A model can beat the price on single contracts and still lose on pairs, because much of what it knows about an event is the same for both contracts and cancels. Of the first two tables, only the first tests pairs. Do not choose a model by that table alone. It counts every hour once, so a pair that stayed open for long counts many times, and how pairs are counted changes the picture: in an offline test on the twelve months of 2026 the single-contract models scored better than the pair models in that table, and no better with each pair counted once. So read "Models against the Kalshi price" too: it sets every model beside Kalshi's price on pairs, with a 90% range for each gap, and its first table counts one purchase for each event. A model whose range against the price holds zero has not shown that it knows more than the price. Before trading a single-contract model, also read its three cap figures in the first table (**At the 99.9% cap**, **Stake on a capped pair** and **Share of buying at the cap**): how often it forecasts 99.9%, and how much it would put on such a pair. On the Backtest tab's bar, choose Model based trading Yes and the kind, at the size cap and rebalancing you mean to trade.
3. **Dry-run the model.** Run the second command with the argument from step 1, or press Dry run on the Trading tab. It sends no orders and saves nothing. In `kalshi_arb.log` check:
   - the `Live settings:` line names the model (`model XGBoost (file …, fingerprint …)`);
   - each `Model score …` line: the model's chance for the pair, the price gap it read, how old the quotes were and how far they moved, and whether the pair was picked;
   - the `Model scoring summary:` line: how many pairs were scored, and why the rest were not;
   - each `[DRY RUN] Pair order …` line (what it would buy) and `[DRY RUN] Would sell …` line (what it would trim), against the Kalshi UI.
4. **Save the model.** On the Trading tab choose Model based trading Yes and the Model. Read the red lines, then press Confirm and save. Check that the next run's `Live settings:` line names the model. A running scheduler trades with it from its next run, and names the model when it starts.
5. **Watch the first real run.** Read its `Model score …` lines and its orders in `kalshi_arb.log`, and the result on the Portfolio tab.

**If the model file cannot be used,** every run stops with exit `2` before any request. Train the models again and save the new file, or turn model mode off. There are two cases:

- **The file was deleted, changed, or trained under other library versions** than those installed now (after upgrading scikit-learn or XGBoost, say). The Trading and Scheduler tabs say so in red.
- **The model learned from a pair database of another format,** as every model trained before an update of the bot that changed the format did. Neither tab shows it, and `--show-pins` in step 1 still prints such a file as ready, because they check the file's fingerprint without loading the model. A dry run does, so do one after an update. Train with a full backtest then: `python3 -m kalshi_betting.model_lab` alone cannot read the older pair database.

**To turn it off,** choose Model based trading No on the Trading tab and press Confirm and save. The settings it held keep those values until you change them. The page names in red all but Per-category k, K by days and Min. days to maturity, which are simply off. Set them back on the same bar before saving if you want your earlier values. `--no-model` turns it off for one run, and keeps the held values too.

**To let the model buy only pairs your own rules allow,** set Model rules to "My rules" on the Trading tab, check that Spread band and Skip if closing within read as you want, and press Confirm and save. The model still sets each pair's chance, and tier floors stay off. On the Models tab, "My rules" under Rows and the table "Each model under your own rules" show how each model did that way. To undo it, pick "All pairs" and save.

If the Trading tab warns in red that a link names a model but not Model rules, the Backtest page is older than that menu, and a choice you had not saved is lost. Check Model rules, Spread band and Skip if closing within again, and run a full backtest to renew the page.

For one run, use `--model-rules my_rules`. A model saved at "All pairs" was saved with a band of 0–1 and no closing rule, so give that run your own limits too, or no pair is left out: `--model-rules my_rules --spread-min 0.30 --spread-max 0.60 --buy-min-days-to-close 14`, with the numbers you want.

### When a pair gets no score

A live run keeps no prices or trades between hours. Each hour it asks Kalshi for what the model needs, builds one row for each pair from the answers, and scores that row. When that cannot be done the pair gets no score and the run leaves it alone. The next hourly run asks again.

| What the run needs | The pair gets no score when |
|---|---|
| Kalshi's list of series | It could not be read, or lacks the series of one of the pair's contracts |
| Both deadlines | One cannot be worked out from the contract's wording, both fall on one day, or the contract bought on YES does not have the earlier one |
| Both order books (only for a pair to buy or add to) | They could not be read, or held nothing the bot could buy at a profit. A held pair is scored without this test: with Rebalance yes, it can still be sold down at an hour when nothing could be bought at a profit |
| Prices and trades | A request for them failed, or the one-minute prices came back with gaps |
| Current quotes | A contract has no hourly price from the last 168 hours, or its latest one shows nobody offering YES. Or one of the prices, or the price gap, is more than 2 cents away in the order books |
| A forecast | The model's answer is not a number, or scoring the pair failed |
| For a held pair | One of its contracts has paid out, it is not held as YES on one and NO on the other, or one of its markets is not in the run's list |

- **A failed request is not the same as "no trades".** A contract nobody traded reads as none, and its pair is still scored.
- **`kalshi_arb.log` gives each pair's reason,** in its `Model scoring: not scoring …` and `Not trimming …` lines. When scoring a pair failed, the error is in a WARNING: `Model scoring: … raised …`. When Kalshi's list of series could not be read at all, no pair is scored, and every pair's line says that the list lacks its series.

## Live trading toggles

Eighteen settings decide what a live run trades. A run takes them only from the saved live defaults, plus any flag given for that one run. The values with the same meaning in `config.py` are for the backtest and never reach a live run. These flags never reach a backtest either.

### The eighteen settings

"Starting value" is what `./start_dashboard.sh --seed` proposes.

| Setting on the page | Name in the saved file | Starting value | Other values |
|---|---|---|---|
| Tier floors | `tier_floors` | off | on |
| Spread band | `spread_band` | 0–0.5 | any range within 0–1 |
| k | `interval_discount` | 0.80 | above 0, up to 1 |
| Size cap | `size_cap` | 10% | 5% steps; 100% is no cap |
| Exclude categories | `exclude_categories` | none | up to 400 names |
| Exclude tags | `exclude_tags` | none | up to 400 names |
| Rebalance | `rebalance` | yes | no |
| Min. price movement | `min_price_move` | any | 5-cent steps up to $1 |
| Rebalance until | `rebalance_min_days_to_maturity` | maturity | 1 or 7 days before |
| Wait after a trade | `rebalance_wait_days` | 7 days | 1, 2 or 3 days |
| Sell | `sell_at` | off | a share of potential profit, 1% to 100% |
| Min. days to maturity | `sell_min_days` | any | 1 day or more |
| Skip if closing within | `buy_min_days_to_close` | 7 days | off, 3 or 14 days |
| Per-category k | `category_k` | off | a table from a backtest |
| Model based trading, Model | `model` | off | one trained model file |
| Model rules | `model_rules` | All pairs | My rules |
| Pair choice | `pair_choice` | Widest gap | Highest expected return |
| K by days | `k_by_days` | off | values from a full backtest |

What each one does:

- **Tier floors:** ask for a wider price gap the further apart a pair's deadlines are.
- **Spread band:** the price gap (the later contract's price minus the earlier one's, in dollars) a pair must have to be bought. See [The price gap a pair needs](strategy.md#the-price-gap-a-pair-needs).
- **k:** how likely the bot thinks it is that a pair loses, as a share of its price gap. A lower `k` buys more. With one fixed `k`, no trade stakes more than `1 − k` of the portfolio value: 20% at 0.80. See [The chance of profit](strategy.md#the-chance-of-profit-k).
- **Size cap:** the most one pair may stake, as a share of the portfolio value.
- **Exclude categories and tags:** what not to buy. See [Excluded categories and tags](#excluded-categories-and-tags).
- **Rebalance:** trim and add to held pairs. See [Turn on live rebalancing](#turn-on-live-rebalancing). Production runs only, since a dev run holds nothing.
- **Min. price movement:** the least move, up or down, in a held pair's price since it last traded before a trim or an add-on. It needs Rebalance yes.
- **Rebalance until:** leaves alone a held pair whose later market closes in fewer than this many days, counted in UTC dates. It needs Rebalance yes.
- **Wait after a trade:** the calendar days that must pass since the last trade on a held pair's markets, one by hand included, before a trim or an add-on. Days are counted in Pacific time. It has no off. With Rebalance no it changes nothing.
- **Sell:** sell a held position once it has reached this share of its potential profit, checked daily for 3 days in a row. See [Turn on live selling](#turn-on-live-selling). Production runs only.
- **Min. days to maturity:** sell only while at least this many days remain. It needs a sell level.
- **Skip if closing within:** buy nothing, and add to nothing, whose markets close within this many days of the run looking. It never holds back a sale or a trim.
- **Per-category k:** gives each pair the `k` of its Kalshi category and price-gap band. It holds nine settings: tier floors off, spread band 0–1, no category and no tag excluded, no minimum price movement, no sell level, no minimum of days, "Skip if closing within" off and K by days off. With no category listing the run buys, trims and adds to nothing. More in [the per-category k notes](../claude/known-gotchas/per-category-k.md).
- **Model based trading and Model rules:** see [Turn on model trading](#turn-on-model-trading). Model rules needs a model.
- **Pair choice:** "Widest gap" looks only at the widest pair of each question and buys in order of what a win earns per 30 days. "Highest expected return" looks at every tradeable pair and buys in order of expected return on the money at risk per 30 days. Either way it buys at most one pair per question and event, and no sale or trim changes.
- **K by days:** gives each pair the `k` measured for the number of days between its two deadlines. A pair whose days cannot be read, or are over 31, is not bought, trimmed or added to. It needs "Highest expected return" and the settings it was measured with, and cannot be used with per-category k or a model. More in [the pair choice and K by days notes](../claude/known-gotchas/pair-choice-and-k-by-days.md).

### What a missing setting means in the saved file

`live_defaults.json` belongs to one checkout and is not committed. Save it from the Trading tab rather than by hand.

- **Read as off when left out:** `rebalance`, `min_price_move`, `rebalance_min_days_to_maturity`, `sell_at`, `sell_min_days`, `category_k`, `model` and `k_by_days`. `model_rules` reads as "All pairs" and `pair_choice` as "Widest gap".
- **Read as 7 days when left out, not as off:** `buy_min_days_to_close` and `rebalance_wait_days`. Every save therefore writes both, with `null` for "Skip if closing within" off.
- **Always needed:** `tier_floors`, `spread_band`, `interval_discount`, `size_cap`, `exclude_categories` and `exclude_tags`.

### Settings links

A link to `http://127.0.0.1:8765/confirm?…` opens the trading page with a proposal. It saves nothing until you press a button.

```text
http://127.0.0.1:8765/confirm?tier_floors=off&spread_min=0.0&spread_max=0.5&k=0.8&size_cap=0.1&sell_at=0.85&sell_min_days=7
```

- **Five fields are required:** `tier_floors`, `spread_min`, `spread_max`, `k` and `size_cap`. Set each to the value you want kept.
- **Excluded names must be given again.** A link without `exclude_category` or `exclude_tag` proposes nothing excluded. Each may be repeated, one name per field and at most 400 of each. The same name twice, or a name with two spaces in a row, is refused.
- **Any other setting left out keeps its saved value,** or its starting value with none saved. One exception: `rebalance=off` also clears "Rebalance until". To turn selling off by link, give both `sell_at=off` and `sell_min_days=off`. To turn rebalancing off, give both `rebalance=off` and `min_price_move=off`. A link that leaves out the second one is refused when a saved value for it exists.
- **Refused:** a retired field. The page says to open the trading page again from the Trading tab.

### Flags for one run

Each flag overrides one setting for that run only, in dev or production. A setting no flag gives keeps its saved value. Try flags with `--dry-run` first.

| Setting | Turn on or set | Turn off or clear |
|---|---|---|
| Tier floors | `--tier-floors` | `--no-tier-floors` |
| Spread band | `--spread-min X`, `--spread-max Y` | |
| k | `--interval-discount K` | |
| Size cap | `--size-cap PCT` (multiple of 5, up to 100) | |
| Exclude categories | `--exclude-category NAME` (repeatable) | `--no-exclude-category` |
| Exclude tags | `--exclude-tag NAME` (repeatable) | `--no-exclude-tag` |
| Rebalance | `--rebalance` | `--no-rebalance` |
| Min. price movement | `--min-price-move CENTS` (multiple of 5, up to 100) | `--no-min-price-move` |
| Rebalance until | `--rebalance-min-days-to-maturity N` (0, 1 or 7) | `--no-rebalance-min-days-to-maturity` |
| Wait after a trade | `--rebalance-wait-days N` (1, 2, 3 or 7) | |
| Sell | `--sell-at PCT` (1 to 100) | `--no-sell` |
| Min. days to maturity | `--sell-min-days N` | `--no-sell-min-days` |
| Skip if closing within | `--buy-min-days-to-close N` (0, 3, 7 or 14) | `--no-buy-min-days-to-close` |
| Per-category k | `--category-k JSON` | `--no-category-k` |
| Model | `--model JSON` | `--no-model` |
| Model rules | `--model-rules all_pairs` or `my_rules` | |
| Pair choice | `--pair-choice widest` or `expected` | |
| K by days | `--k-by-days JSON` | `--no-k-by-days` |

```bash
# Trim or add to a held pair only after a 10-cent move, 2 days after its last trade, and not within 7 days of maturity
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance --min-price-move 10 --rebalance-wait-days 2 --rebalance-min-days-to-maturity 7

# Sell at 80% of potential profit while 7 or more days remain
python3 -m kalshi_betting.main --mode prod --dry-run --sell-at 80 --sell-min-days 7

# Buy nothing that closes within 14 days
python3 -m kalshi_betting.main --mode prod --dry-run --buy-min-days-to-close 14

# Buy by highest expected return
python3 -m kalshi_betting.main --mode prod --dry-run --pair-choice expected

# K by days and per-category k with the latest backtest's values (each also needs the settings described below)
python3 -m kalshi_betting.main --mode prod --dry-run --pair-choice expected --k-by-days "$(cat k_by_days.json)"
python3 -m kalshi_betting.main --mode prod --dry-run --category-k "$(cat k_table.json)" --spread-min 0 --spread-max 1 --no-buy-min-days-to-close

# Every category but Politics, and of Sports every tag but Hockey
python3 -m kalshi_betting.main --mode prod --dry-run --exclude-category Politics --exclude-tag "Sports · Hockey"
```

- **Clearing goes further for three flags.** `--no-rebalance` also clears the minimum price movement and "Rebalance until", but keeps the wait. `--no-sell` also clears the minimum of days, so it cannot be used with `--sell-min-days`. `--no-model` also sets Model rules back to "All pairs".
- **Some flags need another setting,** saved or given: `--min-price-move` and `--rebalance-min-days-to-maturity` need rebalancing on, `--sell-min-days` needs a sell level, and `--model-rules my_rules` needs a model.
- **`--exclude-category` and `--exclude-tag` replace every saved name of their kind** for the run. A category the saved defaults exclude trades unless you list it again. The only sign is the `(default: …)` mark in the log.
- **`--k-by-days JSON`** takes the text of `k_by_days.json`, which a full backtest writes, as one quoted argument of at most 32,768 bytes. It needs `--pair-choice expected`, and the tier floors, spread band, "Skip if closing within" and excluded names the values were measured with, saved or given. It cannot be used with `--category-k` or `--model`. `--no-k-by-days` goes back to `k`.
- **`--category-k JSON`** takes the text of `k_table.json` the same way, with the same length limit. The nine settings the table holds must have their fixed values, saved or given, or the run exits `2` and names each one that differs.
- **`--model JSON`** takes the text `--show-pins` prints, `{"kind": …, "file": …, "digest": …}`. It sets the settings model mode holds before the other flags, and a flag that gives one of them another value is refused. With `my_rules`, saved or given, the run's own spread band and "Skip if closing within" stay. `--model-rules all_pairs` over a model saved at "My rules" lifts both.
- **A wrong value exits `2`** with the reason, before anything is logged or requested: a cap off the 5% steps, `k` outside its range, a spread floor at or above its ceiling, an empty name, or the name `any` or `none` (use `--no-exclude-category` or `--no-exclude-tag`).
- **Retired flags exit `2`** and name what replaced them: `--category`, `--any-category`, `--tag`, `--any-tag` and `--same-title-size-cap`. If a run started from the dashboard is refused for the last one, its server is running older code: restart `./start_dashboard.sh`.
- **Spell flags in full.** `--no-category` is refused, because it could mean `--no-exclude-category` or `--no-category-k`. So is any shortened flag that matches two.

### Excluded categories and tags

A pair is bought unless its category or its first tag is excluded. Every other category and tag trades, one the backtest never saw included. Sales and trims are not affected. Neither of a pair's markets may be in an excluded category or tag, each judged by its own series (Kalshi's name for a family of events).

- **Filing:** a series is filed by the category and the first tag Kalshi lists for it, as on the backtest page.
- **A plain tag** (`--exclude-tag Soccer`) is excluded under every category. Some tags sit under several: Soccer is also the first tag of series in Economics and Entertainment.
- **A tied tag** (`--exclude-tag "Sports · Hockey"`: a space, a middle dot, a space) is excluded in that category alone. The backtest page's Exclude tags menu always ties a tag. A dot with no space beside it is an ordinary character of a plain tag.
- **Only a whole category can be excluded as a category:** `--exclude-category "Sports · Basketball"` exits `2`. A tied tag whose category is excluded too is allowed and changes nothing.
- **Letter case does not matter.** Two spellings of a tag that differ only in case are one tag here but two boxes on the backtest page.
- **A name no series carries excludes nothing.** The run logs a WARNING to check the spelling.
- **An unlisted series is not bought while anything is excluded,** since its real category might be an excluded one. One WARNING counts such markets and names up to five series.
- **The listing** is read again on every production run. If that fails, the saved copy (`backtest_cache/series_categories.json`) is used. A dev run reads only the saved copy. With no listing at all and something excluded, the run buys nothing and exits `0`, and a WARNING says why.

To see a filter on the backtest page, tick the same boxes in its Exclude menus: Politics under Exclude categories and Sports · Hockey under Exclude tags for the last example above. The page's "Live rule" line says what to tick for the saved filter.

### What a run logs about its settings

- **`Live defaults:`** names the saved file, and when and from what it was saved.
- **`Live settings:`** names all eighteen. Each one a flag moved is marked `(default: …)`. For example, per-category k reads `per-category k on (table <digest>, N categories, k <lowest>-<highest>)`, with `k 0.8 (unused: per-category k on)`.
- **A WARNING that orders follow the flags** and not the saved defaults, on a real-money run with any setting moved.
- **A WARNING for a setting that stops part of the strategy or raises the risk:** a spread band no pair can meet, `k` at 1 (nothing can be bought), or one pair able to stake more than 20% of the portfolio value.
- **The trade log** carries the same settings line above each production run's rows in `trade_log.xlsx`, ending with the saved file they came from. Rows traded under a flag or older defaults can be told apart there.

The scheduler passes no setting flags, so a scheduled run trades exactly the saved live defaults.
