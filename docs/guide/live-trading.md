# Live trading

Part of the project's guide; [README.md](../../README.md) is the overview. Where this page cites `CLAUDE.md` (a decision record, a DR-number or a section such as Key Patterns), it means the project notes: `CLAUDE.md` and the files under `docs/claude/`, where `grep -rln '<words>' docs/claude` finds the paragraph.

## Run Commands

`main.py` and `scheduler.py` echo log output to the terminal as well as their log
file. Every live run logs its peak memory, in MiB, three times: after the market
fetch (beside the numbers of markets read and kept), after pair finding, and at the end of
the run with its exit code. The last line is a WARNING at or above
`config.LIVE_PEAK_RSS_WARN_MIB` (1024 MiB), so on a small machine growth in
Kalshi's market count shows up in `kalshi_arb.log` long before a run runs out of
memory; the lines never change what a run trades or its exit code.
`backtest.py` does not echo to the terminal: it installs only a `RotatingFileHandler` on
`kalshi_backtest.log`, so a backtest run's progress is visible only by tailing
that file, not in the terminal that launched it.

### Save the live defaults (do this first after upgrading)

```bash
./start_dashboard.sh     # step 1, then open the dashboard's Trading tab (or, with no file yet, step 1 of "Turn on live rebalancing")
```

Every live run starts from the saved live defaults, `live_defaults.json`, and
refuses to start (exit `2`) while none are saved, or while the saved file
cannot be used — the scheduled runs included, and hand runs (dry runs,
and runs with toggle flags) too. Every file saved before the same-title cap
was removed holds the old `same_title_size_cap` key, which every older
version required, and is refused, so after pulling this change every live
run exits `2` until the defaults are saved again in the dashboard's Trading
tab, which opens on the old file's values with no same-title cap (see the
fourth bullet of step 1). A file older still also holds the old `tags` key
(saved before the tag filter became a list of tags to exclude) or the old
`categories` key (saved before the category filter became a list of
categories to exclude), and is offered with no category or tag excluded: if
it listed categories or tags to trade, add the ones to exclude before saving
(see the second and third bullets of step 1). After pulling this change
into the checkout the scheduler runs from, in that checkout:

1. **Save the live defaults again, or for the first time.** Stop and start
   `./start_dashboard.sh` (a server still running older code is refused).
   - **A file saved before Rebalance** — one holding `add_to_held_pairs`,
     `trim_to_kelly` or `trim_min_rise`, the three settings `rebalance` and
     `min_price_move` replaced — is refused by every live run until it is
     saved again: nothing trades from it. Open the dashboard's Trading tab:
     under a red notice it shows the file's values in their new form
     (`http://127.0.0.1:8765/` links to the same page): Rebalance yes when
     both old switches were on,
     with the old minimum price rise as its Min. price movement; otherwise
     Rebalance no, with no minimum; every other setting as saved. Check the
     table and click Confirm and save, which replaces the file. The new file
     carries no source note, so its origin names only when it was saved. Do not
     delete the file: the server offers its values only while it is there.
     While it is there, a confirmation link that names only some fields (a
     link made by hand, say) keeps the rest as the file had them. A file
     that both added to held pairs and trimmed reads as Rebalance yes, so its
     runs go on doing both. A file that did only one of the two reads as
     Rebalance no, so its runs stop doing either. Save it that way: Rebalance
     yes would start the half the account never did, Kelly trims (real sale
     orders) for a file that only added and add-ons for one that only trimmed.
     To turn it on, follow [Turn on live
     rebalancing](#turn-on-live-rebalancing) from its step 2: the probe's
     `yes-close` step must PASS and a `--dry-run --rebalance` run must check
     out before step 4 saves Rebalance yes.
   - **A file saved before the category filter became a list of categories
     to exclude** — one holding `categories` (the old list of categories to
     trade, `null` for any),
     which `exclude_categories` (a list of categories not to trade)
     replaced — is refused by every live run until it is saved again, the
     same way. Open the dashboard's Trading tab (or `http://127.0.0.1:8765/`
     and its red notice): it offers the file's values with no category
     excluded and every other setting as saved (a file saved before Rebalance as well gets
     both changes at once, as above). A file whose `categories` was `null`
     traded every category and still does. A file that listed categories to
     trade has no exact reading as a list to exclude, so its values as offered
     trade **every** category: a second red paragraph names the categories
     the old file traded and says how to keep that filter — add
     `&exclude_category=<name>` to the page's address for each category to
     leave out (or do step 2 first, then tick those categories in the
     Trading tab's Exclude categories menu, which lists every category only
     once this version has rebuilt the backtest dashboard). Then click
     Confirm and save,
     which replaces the file; do not delete it. A file whose old
     `categories` the older version would itself have refused (not `null` or
     a list of names, or with a tag tied to a category it did not list) gets
     no offer: the Trading tab opens on the seed values instead, and one
     Confirm and save there replaces the file with them.
   - **A file saved before the tag filter became a list of tags to
     exclude** — every file saved before that change, since each holds
     `tags` (the old list of tags to trade, `null` for any), which
     `exclude_tags` (a list of tags not to trade) replaced — is refused the
     same way. The Trading tab offers its values with no tag excluded
     and every other setting as saved (a file older still gets every change
     at once). A file whose `tags` was `null` traded every tag and still
     does. A file that listed tags to trade (a plain tag limited every
     category to it, a "Category · Tag" that category alone) is offered as
     trading **every** tag: a red paragraph names the tags it limited trading
     to and says how to keep that filter — add `&exclude_tag=<name>` to the
     page's address for each tag to leave out, "Category · Tag" for a tag of
     one category (or do step 2 first, then tick those tags in the Trading
     tab's Exclude tags menu, which lists every tag only once this version
     has rebuilt the backtest dashboard). Then click Confirm and save, which
     replaces the
     file; do not delete it. A file whose old `tags` the older version would
     itself have refused gets no offer.
   - **A file saved before the same-title cap was removed** — every file
     saved before this change, since each holds `same_title_size_cap` (an
     extra per-trade cap on same-title pairs, which every older version
     required), which nothing replaced, since the bot now trades time-series
     pairs only — is refused the same way. Open the dashboard's Trading tab:
     it opens on the file's values with no same-title cap and every other
     setting as saved (a file older still gets every change at once), under a
     red notice saying the saved live defaults were saved before the
     same-title cap was removed (`http://127.0.0.1:8765/` says the same and
     links there). Check
     the table and click Confirm and save, which replaces the file; do not
     delete it. A file whose old cap the older version would itself have
     refused (not a multiple of 5% from 5% to 100%) gets no offer: the
     Trading tab opens on the seed values instead. Code from before this
     change refuses a file this change saves (it requires
     `same_title_size_cap`), so pull in every checkout that trades and
     restart its servers and scheduler daemon together: a defaults server
     still running older code adds a same-title cap flag to every run it
     starts, and `main.py` now refuses that flag (exit `2`).
   - **No file yet.** Follow [Turn on live rebalancing](#turn-on-live-rebalancing)
     from its step 1, which saves the seed values with rebalancing off: the
     seed values that `./start_dashboard.sh --seed` proposes turn Rebalance
     yes, so do not start with them.

   Then check that the page Confirm and save lands on (`/saved`) names that
   checkout's `live_defaults.json`. From then on every live run, the scheduled
   ones included, trades the saved values; a `main.py` flag still overrides
   any toggle for one run.
2. Rebuild the dashboard with the `--start-date` it was built from — for the
   365-day window, `python3 -m kalshi_betting.backtest --start-date 2025-09-24`
   (about 23 minutes and 2.1 GB of memory when that window's corpus is already
   cached; run nothing else heavy beside it). Without `--start-date` the
   backtest runs from 2024-01-01, a far longer fetch. It is a full run:
   `--dashboard-only` refuses a saved sweep from before this change
   (`backtest-sweep-v6` or earlier).
   Until the dashboard is rebuilt, the Backtest tab shows the old page, which
   neither follows the Trading tab nor writes `backtest_filter_names.json`, so
   the Trading tab's Exclude menus list only the names it excludes. The old
   page's "Save as live defaults…" button and "Trade using defaults…" link
   open nothing inside the dashboard, whose Backtest tab may not open a
   window, and opened on its own the old page cannot save: it sends its
   backtest's same-title cap (`same_title_size_cap`), which the defaults
   server refuses ("this link names same_title_size_cap, which is no longer
   used …"), and, on a page that shows adding to held pairs, trimming or
   Rebalance, the settings Rebalance replaced ("this link was built before
   Rebalance …"). The Trading tab works fully without it: its dropdowns offer
   config's choices, and it saves and trades as [The Trading
   tab](#the-trading-tab) describes.
3. If the scheduler daemon is running, restart it after the pull, so it runs
   the new code and names a run stopped by the live-run lock (exit `50`).
   Do step 1 before you start it: on start it can run a missed slot at
   once (and it logs an ERROR at start while the file is missing, refused or
   saved by an older version).

Live selling stays off through all of this unless the saved file sells (the seed saves no sell level), and rebalancing is on only as the saved file says (a first save, in step 1 of [Turn on live rebalancing](#turn-on-live-rebalancing), saves it off). Each is turned on in a later step, after the probe's `yes-close` step passes: see [Turn on live selling](#turn-on-live-selling) and [Turn on live rebalancing](#turn-on-live-rebalancing).

`./start_dashboard.sh` (at the repo root; it runs from its own folder, so it
can be started from anywhere) checks that its Python — `python3`, or the one
`KALSHI_PYTHON` names — can import the live bot and the live dashboard from this checkout (run it by
its own path, not through a link, and without `PYTHONSAFEPATH` set; it
refuses otherwise, since the server would run another checkout's code), then
starts the live dashboard (the page with the Live trading, Backtest, Trading,
Scheduler, Data, Pairs and Models tabs, and a Run tab once a run starts, on `127.0.0.1:8766`; see [Live
trading tab](#live-trading-tab)) and the defaults server, which listens on
`127.0.0.1:8765` and serves the pages the Trading, Scheduler and Run tabs show. With
`--seed` it opens the defaults server's trading page proposing the seed values
(tier floors off, spread band 0–0.5, `k` 0.80, a 10% per-trade cap,
no category or tag excluded, Rebalance yes with no minimum price movement, selling off,
"Skip if closing within" 7 days, per-category k off and model mode off)
instead of the Live trading tab. Click Confirm and save to save them; closing the tab saves nothing. On a first save, follow the order above.
Ctrl-C stops both servers (so does a SIGTERM or SIGHUP sent to the script);
stop them when you are done. Running the script
again while this checkout's servers run starts nothing: it opens the page
again and exits. If the checkout's code has changed since that server started (a pull,
say), it is refused instead (exit `2` for the defaults server; for the live
dashboard, a warning that it did not start): stop the servers and start them
again, so the pages run the new code. A server of another checkout on a port
is refused too — stop it first. The script takes only `--seed`,
`--no-browser` and `--help`, spelled in full, and refuses anything else before
it starts anything; it passes the two flags to
`python3 -m kalshi_betting.defaults_server`, which can also be run directly
(it then opens its own trading page, `http://127.0.0.1:8765/confirm`, on the
live defaults in force). The script lets the defaults server do that too when
the live dashboard stops with an error within 2 s of starting, and says so; if
the live dashboard stops later, the script says so and the defaults server
keeps running without opening anything. `--no-browser` only logs the
addresses to open. Without `--seed` the page opens on its Live trading tab;
its Trading tab opens on the live defaults in force, and is where they are
saved and live runs are started (see [The Trading tab](#the-trading-tab)); its
Backtest tab shows the backtest dashboard, whose filter bar and the Trading
tab follow each other. The trading page shows the defaults in force beside
the proposed ones with every change highlighted, and shows in red each warning
a live run would log about the proposed settings (for example, a deadline-gap
range in which no pair can trade, or one pair staking more than 20% of the
portfolio value). See [Live trading toggles](#live-trading-toggles).

### Live trading tab

```bash
./start_dashboard.sh                                      # opens http://127.0.0.1:8766/ on the Live trading tab
python3 -m kalshi_betting.live_dashboard [--no-browser]   # the live dashboard alone (read-only; the Trading, Scheduler and Run tabs need the defaults server)
```

The page has eight tabs. **Backtest** is `backtest_dashboard.html` as it is
(loaded the first time the tab is clicked). **Trading** is the defaults
server's trading page, where the live defaults are saved and live runs are
started (see [The Trading tab](#the-trading-tab)). **Scheduler** is the
defaults server's scheduler page, which starts the scheduler and lists its
runs, loaded again each time the tab is chosen from another. **Data** is
`eda_dashboard.html`, what `backtest_cache/` holds (see [Data page](backtest.md#data-page)),
loaded the same way as Backtest; each backtest rebuilds it, and until one has, the
tab says how to build it. **Pairs** is `pair_data_page.html`, a report on the pair
database that `pair_page.build_pair_page()` writes (see [Pairs page](backtest.md#pairs-page)),
loaded the same way as Data; each backtest rebuilds it, and so does
`python3 -m kalshi_betting.backtest --pair-data-only`, and until one has, the tab
says how to build it. **Models** is `model_dashboard.html`, the comparison of four
kinds of model with your saved live settings that `model_page.build_model_page()`
writes (see [Models page](backtest.md#models-page)), loaded the same way as Data; each backtest
(and each `--dashboard-only` rebuild) rebuilds it, and until one has, the tab names
the command that builds it. **Run**, shown once a
run starts from the Trading tab, is that run's page.
A Backtest, Data, Pairs or Models tab left hidden for 5 minutes
(`LIVE_DASHBOARD_FRAME_UNLOAD_SECONDS`) is emptied so the browser frees its
page; clicking it again loads the page again, at the backtest's own scenario
(going back sooner finds the page as you left it). **Live trading** reads the account
from Kalshi each time the page loads or Refresh is clicked, and shows, from
the bot's first live trade (Sep 28, 2026):

- The portfolio value now (cash plus holdings, in US dollars), then Total
  return, Profit, Sharpe, Sortino, Mean trade and Median trade, for All, 1Y,
  6M, 3M, 1M, 1W (the last week) and 1D (the day so far, since midnight New
  York time).
- The account's value over time, stacked by category: Cash, up to six
  categories in colors of their own, "More categories" for the rest (a lone
  seventh keeps its own name, in gray), and "Other bets" (anything the bot did
  not buy — your own trades).
- The return of each category over the period.
- The holdings now, with Cash and the totals, and each holding's dollar and
  percent return over the period chosen. The period buttons appear again just
  above this table, and the two rows always show the same choice.
- Notes and warnings.

How the figures are worked out:

- **The bot's purchases** come from the trade log; each is matched to the one
  Kalshi order that made it, inside the run's own time window (the previous
  run's log time, or 6 hours before its own if that is later, to its own),
  then up to two minutes past it. The log's times are Pacific time, the
  bot's own clock, both when the bot writes them and when the tab reads
  them, whatever time zone this computer is set to (each run's banner
  names the zone, PST or PDT), so moving the computer to another zone
  moves no purchase out of its window.
- **The bot's sales** (a run with a sell level saved, or with `rebalance`
  on, sells before it buys; a Kelly trim's rows are sale rows too)
  are rows of their own in the trade log, under a banner of their own; they
  are never counted as purchases or warned about. The sale orders are read
  as sales by hand: a pair's two sale orders close that pair's purchase
  first, so what they bring in goes to it, and a lone held market's sale
  closes your own contracts in that market first, then the bot's. The cash
  logged above the sales is checked against the cash rebuilt just before
  the run's first fill on the markets its sale orders may have filled on
  (never a paid-out partner, a market where nothing sold, or a fill one of
  the bot's purchases made).
- **Holdings** are valued at the midpoint of the best bid and ask (an empty
  side counts at 0 or 1; with both sides empty, the last trade); a decided
  market at its payout.
- **Total return** is time-weighted: a deposit or withdrawal is taken out at
  the moment it lands. **Interest and rewards** Kalshi pays into the account
  (its credit history) count as profit, never taken out; the notes say how
  much they came to since the bot's first trade. **Sharpe and Sortino** use
  whole days only (one daily close, midnight New York, to the next), less the
  8-week T-bill yield on the money held in positions; with fewer than two
  whole days they show "—".
- **Mean and median trade** count each contract pair once (open pairs at
  today's value). A category's return is its profit over what it put in (its
  value at the start plus the most cash it had out since), so a sale counts as
  cash back, never as a loss.
- **A holding's return** over a period splits its contracts into groups: those
  already held when the period starts (at that day's price) and each purchase
  inside it (at what it cost, fees included). A sale takes the oldest contracts
  first; what is left ends at today's price. Return $ adds up each group's
  gain. Return % weights each group by its dollars and by the days it was held
  in the period: the sum of days × contracts × gain per contract over the sum
  of days × contracts × start price. The Holdings total row pools every
  holding's sums the same way.
- **Colors** stay the same from one load to the next: each category keeps the
  color it got when the bot first bought in it, as long as the bot's purchases
  and their categories stay the same (Kalshi filing a series under another
  category, or an older trade log turning up, can move them).

It is read-only: it sends Kalshi GET requests only and never loads the order
path. The tab page and its data are on `127.0.0.1:8766` and the backtest page,
the Data page, the Pairs page and the Models page on `127.0.0.1:8767`, two
separate web origins, so nothing on those pages can read the account. The Trading, Scheduler and Run tabs show the defaults server's own
pages (`127.0.0.1:8765`), which the tab page can neither read nor press: every
save and every run goes through that server's buttons and checks. Each load
adds one line to `live_portfolio_log.jsonl`.
Known limits: how deposit and withdrawal fees are charged is assumed, not checked;
a run whose trade-log write failed counts as Other bets; a run logged while
this computer could not load the Pacific time zone is written in the
computer's own zone (its banner names it) and read as Pacific;
a sale of a bot pair, your own or the bot's, is recognised only when both
markets are sold within 10 minutes; a read has no overall time limit; and with a short history
Sharpe and Sortino are noisy.

### The Trading tab

```bash
./start_dashboard.sh           # starts both servers; the Trading tab shows http://127.0.0.1:8765/confirm
```

The dashboard's **Trading** tab is where the live defaults are saved and live
runs are started. It shows the defaults server's trading page
(`http://127.0.0.1:8765/confirm`) in a frame, under a one-line note naming
that server and a Reload button, so the server must be running
(`./start_dashboard.sh` starts it). The dashboard only points the frame at
the page's address: every save and every run still goes through that page's
own buttons and every check its server makes.

The page opens on the live defaults in force, exactly as saved, so it reads
"0 of 17 settings change" and its three buttons act on the saved defaults.
With none in force it proposes something else: for a file an older version
saved, that file's values in their new form; with none saved, the seed
values. Then every one of the 15 settings reads as a change, Dry run waits
for a save, and Confirm and save writes the file. Saved values the page
cannot carry as they are (a name with two spaces in a row, the same name
twice or in two letter cases, more than 400 names: only a hand-edited file
holds one) get a page with no buttons that says why and links to the seed
values.

- **The dropdown bar** at its top carries two settings of its own, Pair
  choice and K by days (both off until saved on; see
  `docs/claude/known-gotchas/pair-choice-and-k-by-days.md`), and the backtest bar's sixteen
  settings, in its order and words: Model based trading, Model,
  Per-category k, Spread band, Tier floors,
  k, Size cap, Skip if closing within, Rebalance, Min. price movement,
  Rebalance until, Wait after a trade, Sell, Min. days to maturity, Exclude
  categories and Exclude tags. Each dropdown offers the backtest's grid for
  that setting, plus the value shown; a choice that cannot apply is left out
  (with Rebalance no, Min. price movement offers only "any" and Rebalance
  until only "maturity"; with no sell level, Min. days to maturity only
  "any"; Skip if closing within offers off, 3, 7 and 14 days whatever the
  other dropdowns, but off alone while per-category k or Model based trading
  holds it, and Wait after a trade 1, 2, 3 and 7 days, its own value alone
  while per-category k is on: it has no off, and Rebalance no keeps it as it
  is). Choosing a value loads the page again, proposing it, and saves
  nothing; until the new page arrives, nothing on the old one can be clicked.
  The two Exclude menus send their ticks with their Apply button; a tick
  turns the three buttons below off until Apply has loaded the page again,
  since the table and the buttons show the ticks only then. They list
  every name the proposal excludes, then the categories and tags in
  `backtest_filter_names.json`, which each backtest build writes beside its
  page; without that file they list only the excluded names, and a grey note
  says why.
- **Model based trading** (No or Yes) and **Model**, first in the bar, turn
  model mode on and pick the trained model file it trades with: each pair is
  then sized, added to and trimmed at that model's forecast of the chance
  the pair pays, in place of k. The Model menu lists each kind's newest file
  in the models folder (logit, random forest, XGBoost, neural network), the
  saved one marked "(saved)", for example "XGBoost · trained Dec 18", and
  offers a file only when it passes the model file checks; a grey note says
  why one is left out. At Yes, Per-category k, Spread band, Tier floors, Skip
  if closing within, Sell and Min. days to maturity show the values model
  mode holds them at, and k is kept but unused; Size cap, the four rebalance
  settings and both Exclude menus stay yours. The page below shows the model
  and how its kind scored when tested month by month, and in red what model mode
  switches off, that one trade can reach your whole size cap, a change of
  model, and, when you turn model mode off, the values it held that stay
  until you change them. When the model file cannot be used, the page says
  why in red and its three buttons are off, and the Scheduler tab says so in
  red too, and will not start a scheduler. Dry run in model mode searches
  and sizes with the model's forecasts and sends no orders; Confirm and
  trade trades real money with them. Once model mode is saved, every
  real-money run trades with that model file, the scheduled ones included,
  until you pick No under Model based trading and save again. See
  [Turn on model trading](#turn-on-model-trading) for the order to do it in.
- **Per-category k**, next in the bar, offers No; Yes, the per-category k
  table saved with the live defaults (with none saved, the one the latest
  backtest wrote beside its page, `k_table.json`); and Yes (new table), the
  latest backtest's table where it differs from the saved one, so a new
  backtest never changes live trading until you pick its table and save. A
  table is offered only when saving it would be accepted, and a grey note
  says why one is missing. At Yes each pair is sized, added to and trimmed
  at the k of its own Kalshi category and mid-spread band, and the bar
  shows the nine settings the table holds fixed at their fixed values
  alone (K by days off, Spread band 0-1, Tier floors off, Skip if closing
  within off, Min. price movement any, Sell off, Min. days to maturity any,
  nothing excluded), and k, Size cap and Wait after a trade at their own values (k is
  unused; the size cap still caps each trade, and the wait still holds back
  each rebalance); Rebalance and Rebalance until stay free. Picking
  No offers every choice again, the held settings keeping their fixed
  values until you change them. The page below shows the whole table when a
  proposal turns it on or changes it, and in red what turning it off keeps
  and what turning it on with Rebalance yes lifts (a minimum price
  movement). A link that leaves the setting out keeps the saved choice; with
  a table saved, one that moves a held setting is refused, asking you to
  pick No first. A link naming a table that is no longer saved or the
  backtest's latest shows the saved defaults, with a note naming it.
- **Under the bar**, the defaults in force beside the proposed ones with every
  change highlighted, each warning a live run would log about the proposed
  settings in red, and three buttons:
  - **Dry run** runs the live bot with the proposed settings on the
    production account but sends no orders and saves nothing — a preview of
    what they would trade. It needs some defaults saved first.
  - **Confirm and save** saves the proposal as the live defaults. With
    nothing changed it writes nothing and shows the saved defaults, saying
    nothing changed.
  - **Confirm and trade**, last and set apart below a red line, saves the
    proposal when it changes anything, then runs the live bot with it,
    placing real orders; with nothing changed it runs the saved defaults.
- **The Run tab** appears once Dry run or Confirm and trade starts a run, and
  shows that run's page (see [Trade from the browser](#trade-from-the-browser)).
  It is chosen when the run starts, and the Trading tab goes back to the same
  proposal, with fresh buttons.

Coming to the Trading tab from another tab loads its page again, so its
buttons start disabled and become clickable only once you have seen the page
for a second and moved the mouse (a browser counts a page in a hidden tab of
the dashboard as shown). Clicking the tab while it is shown loads nothing, and
nor does coming back to it, or a choice on the Backtest tab's bar (the bar
goes back to the pressed proposal), while a press of one of its buttons is on
its way to the server (the pressed page can no longer be clicked), so the
press is never cut off; Reload loads the page again.

**The Backtest tab and the Trading tab follow each other.** The backtest
dashboard's filter bar has no Save or Trade button. Shown in the Backtest tab,
it and the Trading tab show the same settings wherever the backtest page can
show them, each moving the other through the dashboard (opened on its own,
outside the dashboard, the backtest page moves nothing):

- **Both open on the Trading tab's first proposal**: the live defaults in
  force, or, with none in force, what the Trading tab proposes instead.
- **A choice on the Backtest tab's bar** moves the Trading tab to the bar's
  scenario (spread band, tier floors, `k`, size cap, Skip if closing within,
  rebalance, Min. price movement and Wait after a trade, Sell level and minimum days, and the categories ticked in the
  Exclude categories menu and the tags ticked in the Exclude tags menu as the
  ones to exclude), whether or not the backtest simulated that exact
  scenario, but only while the Backtest tab is shown, and never from the
  Scenario Explorer's own selects. It sends the Sell level and Min. days to
  maturity shown (or `off` for both), and the Rebalance choice with the Min.
  price movement shown (sent as `rebalance` and `min_price_move`: `off` for
  "any", and for the minimum with Rebalance no) and, beside them, the
  "Rebalance until" choice shown (sent as `rebalance_min_days_to_maturity`:
  its days, or `0`, no days limit, for "maturity" and with Rebalance no) and
  the "Wait after a trade" choice shown (sent as `rebalance_wait_days`: its
  days; with Rebalance no it is not sent, and the Trading tab keeps its own,
  since a wait has no off), each only from a page that shows it. It also sends the "Skip if closing within"
  choice (`buy_min_days_to_close`: `off` or its days), only from a page
  that shows the other choices and only once you pick it there; at a choice
  other than the run's own, where the Rebalance and Sell selects are shut, it
  sends none of their settings from the bar, only the Trading tab's own (and,
  before the page has heard the Trading tab's proposal, none of them, so the
  saved ones stay). A choice changes on the Trading tab only
  the settings you chose (choosing Rebalance yes also sends no selling, since
  it shuts Sell; Rebalance no opens Sell again on the Trading tab's sell
  level and minimum of days, which stay as they are), and the
  settings the bar cannot show stay as the Trading tab has them: a value off
  the page's menus, a setting of a view the page lacks (rebalancing on a page
  built without it, say), a category or tag the page does not list, and a
  sell level next to rebalancing. Ticking or unticking a box sends each
  category ticked in the Exclude categories menu, and each category every one
  of whose tags is ticked in the Exclude tags menu, as a category for live
  runs to exclude (`exclude_category`), and each other "Category · Tag" ticked
  as a tag to exclude in that category (`exclude_tag`); they replace the
  Trading tab's exclusions, except names the page does not list, which stay
  excluded. Grey notes beside the menus say what the Trading tab will propose
  in place of the saved defaults (turning saved rebalancing, its days limit or
  selling off, replacing the saved wait after a trade, or replacing the saved
  exclusions they name).
- **Model based trading** follows too. At Yes the bar proposes model mode
  with a file of the kind its Model menu shows: the Trading tab's own file
  when it is of that kind, else the one this backtest's replays come from.
  It also proposes the values model mode holds, your size cap, Rebalance,
  Rebalance until and exclusions, and leaves `k`, Min. price movement and
  Wait after a trade as the Trading tab has them. At No, or at Per-category
  k Yes, it proposes model mode off. A Trading-tab proposal in model mode
  sets the bar to Yes on that file's kind, when the page has replays of it;
  any other file is named in red and the bar shows No.
- **A change on the Trading tab** moves the Backtest tab's bar and redraws
  that scenario. A red note on the bar names each setting it cannot show:
  among them a "Skip if closing within" choice the page has no results for,
  and, at a choice other than the run's own, the Trading tab's rebalancing and
  sell level, which the bar shows only at the run's own choice.
- **A choice the Trading tab cannot take is not sent**, and the red note says
  why: a scenario whose band, `k` or size cap the run did not record, ticks
  that keep no trade of the scenario shown (every category excluded, say),
  every tag of a category ticked while a category whose name differs from it
  only in letter case still keeps a tag (a live filter reads the two as one
  category, so it could not leave out the first whole), a name the server
  refuses (a name reading any or none, or a tag of a category whose name holds
  " · "), or more than one proposal carries (more than 400 categories or 400
  tags, a query over 65,512 bytes after `/confirm?`, each apostrophe counted
  as three bytes, or over 65,187 bytes as the trading page posts it back).

A backtest page built before the Trading tab keeps its old "Save as live
defaults…" button and "Trade using defaults…" link, but inside the dashboard
they open nothing, since the Backtest tab's frame may not open a window. Such a
page neither follows the Trading tab nor writes `backtest_filter_names.json`
until it is rebuilt: `python3 -m kalshi_betting.backtest --dashboard-only` from
a sweep saved in this version's format, or a full backtest with the
`--start-date` it was built from (`--dashboard-only` refuses an older saved
sweep). The Trading tab works fully without it, with config's choices in its
dropdowns and only the excluded names in its Exclude menus. Opened on its own,
a page built before Rebalance replaced the live settings for adding to held
pairs and trimming sends those older settings from its Save button, and the
server refuses such a link ("this link was built before Rebalance …"); one
built before the same-title cap was removed sends that cap
(`same_title_size_cap`), refused too ("this link names same_title_size_cap,
which is no longer used …"). Each refusal says to open the trading page again
from the dashboard's Trading tab.

### Trade from the browser

```bash
./start_dashboard.sh           # then use the dashboard's Trading tab (on its own: http://127.0.0.1:8765/confirm)
```

The defaults server also runs the live bot. Its trading page (the dashboard's
Trading tab; `http://127.0.0.1:8765/confirm` on its own; the seed values with
`--seed`) ends with three buttons, in one fixed order:

- **Dry run** runs the same search and sizing on the proposed settings but
  sends no orders and saves nothing. It adds "simulated" rows to
  `trade_log.xlsx`, and needs saved defaults to exist.
- **Confirm and save** saves the proposed settings; with nothing changed it
  writes nothing and says so.
- **Confirm and trade**, last and set apart below a red line, places real
  orders: when the proposed settings change anything it first saves them, and
  starts the run only once the file has been written and read back; with
  nothing changed it runs the saved defaults as they are, and the run's page
  names the saved file it traded.

`http://127.0.0.1:8765/trade`, the address of the separate trade page the
trading page replaced, now sends the browser to the trading page, which opens
on the saved defaults.

Nothing runs from a saved file an older version wrote (see [Save the live
defaults](#save-the-live-defaults-do-this-first-after-upgrading)): the trading
page counts nothing as in force and offers the file's values in their new
form, and there Dry run waits for that save while Confirm and trade saves
first.

```
./start_dashboard.sh ─► the live dashboard on 127.0.0.1:8766 (Live trading, Backtest, Trading, Scheduler, Data,
                         Pairs and Models tabs, and Run once a run starts; it opens the page) and the defaults server
                         on 127.0.0.1:8765, whose trading page and run pages those tabs show

Backtest tab's filter bar ◄── the same settings, both ways ──► Trading tab = /confirm
                                                                (opens on the saved defaults)
Trading tab:
  [dropdown bar] ─► /confirm?<proposal> (the page again; nothing saved)
  [Dry run] ─────────────────────────────────────────────┐
  [Confirm and save] ─► save if changed ─► /saved        │
  [Confirm and trade] ─► save if changed, read back ─────┴─► start the run ─► Run tab = /runs/<id>

start the run = python -m kalshi_betting.main --mode prod <all seventeen toggles as flags>
                --result-file live_runs/<id>/result.json [--dry-run]
                (its own session, from this checkout; everything it prints → live_runs/<id>/output.log)
/runs/<id>    = reloads every 2 s while it runs, then the outcome: trades completed, a dry
                run's would-be trades, no trades to complete, not traded (and why), or an
                error — with every sale, every pair and its Kalshi category, the warnings, the
                balances, the portfolio value Kelly sizes on and the end of the log
```

A button that does not apply is shown disabled, in its place, with the reason
beside it: no saved defaults for a dry run, a run started from
this server still going (one started before a restart of the server included),
or — for Confirm and trade only — another live trading run, or the V2 probe,
in progress on this machine (the lock described under [Production (real
money)](#production-real-money)). When the last finished real-money run (one
started here, or the scheduler's) ended needing attention (exit `20`), or ended
without a clean result (it wrote no result, was stopped by a signal or at the
scheduler's time limit, hit an error after it began sending orders, or, for a
scheduled run, ended without the scheduler recording its end), the
trading page shows a red warning and Confirm and trade needs a box ticked first; read
that run's result (a scheduled run has no run page: the warning names it by its
start time, as its row on the Scheduler tab does, its result file in
`scheduled_runs/` and `kalshi_arb.log`, where its result is logged), check your
positions in the Kalshi UI,
and if it reports a V2 order-mapping disproof, stop trading (stop the
scheduler daemon if it is running, do not run `main.py --mode prod`, and do
not press Confirm and trade), then undo by hand there what its CRITICAL names:
close out a market the account did not hold before the run, and put one it did
hold back to what it held. A run that
stopped before it could send an order (exit `2`, `10`, `30` or `50`), a run
that ended cleanly without sending any order or sale (most hourly runs find no
pair; a run whose position reads fail just before each pair stops every pair
before its first order, so it sends none either), a run still going and a dry
run are passed over, so they neither raise the warning nor clear it; only a newer run that
sent an order or a sale and ended cleanly (exit `0` or `40`) clears it, so
after a run that needed
attention the box must be ticked for every Confirm and trade (and Start
scheduler) until such a run, which can take days. A line under the warning
says so. Every page's buttons
are enabled a moment after it is shown, once the mouse moves or a key is
pressed, and a second click (or a resubmitted page) does nothing twice: it
lands on the page the first one produced.

Each run is its own `main.py` process in a new session, so Ctrl-C on the
server, or closing its terminal, never stops it; the run's page keeps working
after a restart of the server (the index, `http://127.0.0.1:8765/`, lists the
newest runs). The server never stops a run: keep the Mac awake until it
finishes, and check Kalshi before stopping one by hand that the page calls
possibly hung (over four hours). A run stopped by a kill signal writes no result;
its page says so and, for real money, says to check your positions. The pages
check that a request comes from their own page; they cannot tell one local
program from another, so anything on this machine that can reach
`127.0.0.1:8765` could start a run while the server runs — stop it when you are
done. A link can also open the trading page with settings someone else
chose (valid ones, each change highlighted), and one press of Confirm and trade
would save and trade them, so read the highlighted changes before you press it.
Only the dashboard's tab page (`127.0.0.1:8766` or `localhost:8766`) may show
these pages in a frame; they tell it what they show and take no message from it
or from any other page.

### Live V2 order-mapping probe (~1 cent of real money)

```bash
python3 -m kalshi_betting.v2_probe --ticker <TICKER> [--step no-mapping|unfillable-ask|yes-close|transfer] [--dest-shard N] [--yes]
```

Human-run verification of the V2 order path's NO-leg mapping (an `ask` must open a NO
position and a reduce-only `bid` must close it), fill-or-kill kill semantics, and the
inter-shard transfer's centicent unit — against the production account, for roughly one
cent of worst-case exposure. `--dest-shard N` picks the transfer step's destination and
must not name the source shard (0) — a self-transfer is refused with a NEUTRAL before any
POST. Never wired into the pipeline; run it before trusting the V2 path unsupervised.
It takes the machine-wide live-run lock (see [One real-money run at a time](scheduler.md#scheduler-daemon)) and holds it until its step ends: when a live run is trading it stops with exit 2 before contacting Kalshi, and a scheduled run that starts while it runs stops with exit `50` and skips that hour. `--step yes-close` buys 0.01 YES and sells it back with the reduce-only ask live selling and live trimming send (an immediate-or-cancel ask at the lowest level of the market's grid), and PASSes only when the account then reads exactly flat and the sale's reply reports the 0.01 sold with nothing remaining; run it, and see it PASS, before saving a sell level or turning rebalancing on. The probe's closing line after a PASS, a NEUTRAL or an order step's FAIL now says so.

What is being verified is a *side* mapping, not a price, so the probe prices the closing
bid itself, at the top of the market's own grid (the level the rollback builder bids too).
A bid at a loss floor below the probe's placeholder entry would come out at $0.62 on every
market — a bid structurally killed on any market whose YES ask is above 62c, i.e. a FAIL
unrelated to the mapping with a real position left open. `reduce_only` bounds the
top-of-grid bid to the 0.01 contracts just opened. For the same reason, a position that
reads exactly 0 (or not as a finite number) straight after a reported full fill is read
again after 1, 2 and 4 s, stopping at the first reading that moved, before the probe
judges the sign: an unmoved ledger is usually read-after-write lag, not disproof. These
are the pauses the live bot waits on when an order's reply leaves its outcome unclear, so
the probe judges the readings the live bot would. A position that is not exactly 0
straight after the close is read again on the same pauses until it reads flat before the
close is judged, and so is one after the exchange's HTTP 409 kill response
(`fill_or_kill_insufficient_resting_volume`), which both order steps read as a kill: the
unfillable-ask step passes on it, and the NO buy is neutral, when the account is flat.

A 2xx response body that is not a JSON object at all (`"accepted"`, `[]`, `123`, `true`,
`null`) is a FAIL, not a crash. Both fill readers call `.get()` on the body, so such a
response used to raise an uncaught `AttributeError` immediately after a real order had
been submitted — no position read, no warning, and a real position left open with nothing
to tell the operator it existed. Both submission steps now print a FAIL naming the body
type, read the position (re-reading it after 1, 2 and 4 s while it reads flat *or*
unreadable, so "flat", "open" and "could not read" stay distinguishable), and say exactly
what to flatten in the Kalshi UI. The reduce-only close is deliberately *not* submitted: it rests on the
mapping the unreadable body proves nothing about, so the position is left for a human,
exactly as a disproven mapping leaves it.

After the NO buy the probe also prints an informational fee check, with no verdict:
the exchange's `average_fee_paid`, which Kalshi's API reference defines as the average
fee paid **per contract** for the order's fills, next to the bot's fee model per
contract at the order's average fill price (the limit price when the response carries
none). The model is shown three ways: before rounding (`TAKER_FEE_RATE × p × (1 − p)`);
as `config.fee_leg_exact(1, p)`, one whole contract rounded up to the cent as trade
sizing charges it (at the full fee: the probe reads no series listing, and its line says so); and rounded the way Kalshi rounds an order — its total fee up to
the account's balance precision, $0.0001 (or $0.01 on some accounts), with the excess
rebated later. The exchange's figure includes that rounding, which on the probe's
0.01-contract order is a large share of it: a 0.58 fill was charged $0.0200 per
contract, against $0.0171 before rounding and exactly the $0.0200 the rounded model
gives. Nothing on the line is to be scaled by the contract count. It is there to catch
an order-of-magnitude surprise in the V2 fee, not to pass or fail the run.

### Dev dry-run (sandbox simulation, no real orders)

```bash
python3 -m kalshi_betting.main --mode dev --dry-run
```

Scans the Kalshi sandbox markets with a virtual $1,000 balance and writes a simulation Excel file.
Dev mode never submits real orders regardless of `--dry-run` — the flag is a no-op
here (`main.py` logs `"--dry-run is inert in dev mode"` if you pass it) and is
only meaningful in `--mode prod`; the heading above names the plain `--mode dev`
behavior, not something `--dry-run` changes.

Specify a different virtual balance:

```bash
python3 -m kalshi_betting.main --mode dev --sandbox-balance 5000
```

`--sandbox-balance` is the mirror image of `--dry-run`: meaningful only in dev
(where the virtual balance is both the portfolio value Kelly sizes on and the
cash the portfolio spends), and inert in prod, where sizing always uses the
real account: its portfolio value (the cash on every shard plus Kalshi's value
of the open positions), spending only its cash.
Passing it to `--mode prod` logs `"--sandbox-balance is inert in prod mode"`
rather than silently ignoring it — it is not a way to cap your exposure on a
live run, and someone using it as one would get full-size real orders. Use
`--dry-run` to avoid submitting.

### Production (real money)

```bash
python3 -m kalshi_betting.main --mode prod
```

Fetches the live account balance, scans real markets, submits fill-or-kill orders leg-by-leg, and appends results to `trade_log.xlsx`, all at the saved live defaults (`live_defaults.json`) unless a flag overrides one for this run (see [Live trading toggles](#live-trading-toggles)). **With no live defaults saved, or a saved file that cannot be used, every live run — this one, dev, and the scheduled runs — exits `2` before it logs, connects or requests anything**; it never falls back to `config.py`. Only one production run that sends orders (`--mode prod` without `--dry-run`) trades at a time on this machine: while another holds the live-run lock (a scheduled run, say), this one stops with exit `50` before contacting Kalshi (see [One real-money run at a time](scheduler.md#scheduler-daemon)). While it runs, it keeps the Mac from idling to sleep (macOS's `caffeinate -i`); a lid close, the Apple menu, low battery, any other reason macOS sleeps, or a dark wake (a wake macOS makes while asleep, screen off, for background work) going back to sleep can still pause it until the next wake. Read the 2026-09-27 decision record in `CLAUDE.md`, with its addendum, first (V0's live-contest replay of the rule `config.py` ships said STOP on drawdown, and the backtest evidence for it is anchor-fragile; the operator shipped it anyway). By the 2026-09-26 decision this also pairs and sizes same-event deadline ladders (`config.TIME_SERIES_SAME_EVENT_LADDERS`); read that constant's comment and run the dry run below first.

### Production dry-run (discover trades but don't submit)

```bash
python3 -m kalshi_betting.main --mode prod --dry-run
```

Uses the real account balance and real markets (read-only API calls only — no
orders are submitted), but still writes a simulated row per discovered trade
to `trade_log.xlsx` (status `"simulated"`), same as prod's real-order rows
just without a live fill. Confirmed live behavior — don't assume `--dry-run`
leaves `trade_log.xlsx` untouched.

### Turn on live selling

```bash
python3 -m kalshi_betting.v2_probe --ticker <TICKER> --step yes-close                 # step 1 (about 1 cent of real money; you run it)
python3 -m kalshi_betting.main --mode prod --dry-run --sell-at 80 --sell-min-days 7   # step 2 (no orders)
```

A live run sells at a take-profit level only when a sell level is saved (or `--sell-at PCT` is given for one run); the seed saves none. (With `rebalance` on, a run also sells part of a held pair that has outgrown its Kelly size, in the same step; see [Turn on live rebalancing](#turn-on-live-rebalancing).) Once a level is saved, every run sells before it buys, the scheduled runs included. How a sale is judged and sent is described under [Selling a held position at a share of its potential profit](strategy.md#how-it-profits). Turn it on in this order:

1. **Verify the sale order.** Run the probe's `yes-close` step on a liquid, cheap market the account holds nothing on. It buys 0.01 YES, sells it with the reduce-only ask live selling sends, and PASSes only when the account reads flat and the sale's reply reports the 0.01 sold. A held NO is sold by the same closing bid the `no-mapping` step already verified; no other step has sent the ask that sells a held YES.
2. **Dry-run the rule.** `python3 -m kalshi_betting.main --mode prod --dry-run --sell-at 80` sends no orders and saves nothing (add `--sell-min-days 7` to leave out positions near maturity). In `kalshi_arb.log` it logs one `Take-profit check (sell at 80%): …` line per held position (`-> sell`, or `-> keep` with the share of potential profit it reached at each check read, which stops at the first one below the level), a `Not selling …` line for each position it cannot judge, with the reason, `Positions to sell this run: N of M` and, for each sale, `[DRY RUN] Would sell …` with the orders. When something would sell, the estimated proceeds go onto the cash the buys are sized on (`Dry run: sizing as if the sales filled — cash $X (+$Y)`). Check a sale against the Kalshi UI: the walked prices against the book, the cash against the position's cost. A low level such as `--sell-at 5` is likelier to show a sale. `--no-sell` sells nothing this run, whatever is saved.
3. **Save the level.** In the dashboard's Trading tab choose a Sell level (and a Min. days to maturity) in its dropdown bar; the page shows the change, and Confirm and save saves it. That bar sends every setting as it shows it, so the rest, rebalancing included, stay as they are. Or choose the level on the Backtest tab's filter bar, which the Trading tab follows: from a page with the Rebalance view, Sell names a level only while Rebalance is no, so with rebalancing on the bar shows Rebalance yes and Sell shut, and choosing Rebalance no first also sends rebalancing off, which turns saved rebalancing off; to keep it, choose on the Trading tab or use the link instead. The Trading tab keeps its excluded categories and tags unless a box of the bar's Exclude menus is ticked or unticked. Or open `/confirm?tier_floors=…&spread_min=…&spread_max=…&k=…&size_cap=…&sell_at=0.85` (add `&sell_min_days=7`), keeping the five required fields at the values you want (and `exclude_category` and `exclude_tag` when a filter is saved: a link without them proposes nothing excluded; each may be given more than once, one name per field and at most 400 of each, and a tag may be written `Category · Tag` to exclude it in that one category); it names no rebalance setting, so the saved ones are kept. Check that the next run's `Live settings:` line reads `sell at 85% of potential profit`.

The dry runs made before selling was turned on are recorded in `docs/claude/key-patterns/selling-and-rebalancing.md` ("Measured and first-run order for selling").

### Turn on live rebalancing

```bash
./start_dashboard.sh                                                                  # step 1, then open its link below
python3 -m kalshi_betting.v2_probe --ticker <TICKER> --step yes-close                 # step 2 (about 1 cent of real money; you run it)
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance --min-price-move 10  # step 3 (no orders)
./start_dashboard.sh --seed                                                           # step 4, once step 3 checks out
```

A live run rebalances the pairs the account holds only when `rebalance` is saved on (or `--rebalance` is given for one run): before it buys, it sells part of each exact held time-series pair, and of each lone leg whose partner paid out $0, that has outgrown its Kelly size (a Kelly trim), and it may add to a pair it holds. `config.py` and the seed ship it on, but a saved file that leaves the key out reads it as off. Once it is saved on, every run rebalances, the scheduled runs included (a dev run holds nothing and does neither). How an add-on and a trim are judged and sent is described under [Adding to a pair the account already holds](strategy.md#how-it-profits) and [Trimming a held pair to its Kelly size](strategy.md#how-it-profits). "Rebalance until" (`rebalance_min_days_to_maturity`, off at the default, "maturity"), the 7-day wait and the minimum price movement (`min_price_move`) hold back add-ons and trims alike. While rebalancing is on, a lower per-trade cap or a higher `k` also sells (with per-category k on before or after the change, a higher `k` in any cell of the table; turning per-category k off can also trim the pairs whose series Kalshi's category listing lacks, never trimmed while it is on): each exact held time-series pair, and each such lone leg, now worth more than its new Kelly size is trimmed at the next run (once its wait has passed), before anything is bought, whether the change comes from a flag for one run, a saved setting or Confirm and trade. A real-money run logs it as a `Live settings: with Rebalance yes, these settings can sell more of the held pairs: …` WARNING, and the trading page shows the same line in red; dry-run new settings with `--dry-run` first. Turn it on in this order:

1. **Save the live defaults with rebalancing off.** The seed values turn Rebalance yes, so do not start with `./start_dashboard.sh --seed`. Start the defaults server (`./start_dashboard.sh`) and open `http://127.0.0.1:8765/confirm?tier_floors=off&spread_min=0.0&spread_max=0.5&k=0.8&size_cap=0.1&rebalance=off` (with no file saved, the dashboard's Trading tab opens on the seed values, and choosing Rebalance no in its dropdown bar proposes the same). Review the table, click Confirm and save, and check that the page it lands on (`/saved`) names that checkout's `live_defaults.json`. The link carries no `source` note on purpose: the seed's note may label only the seed values themselves, and the server refuses it on any others. From then on every live run, the scheduled ones included, trades these values and neither adds to nor trims a held pair. The seed caps each trade at 10% of the portfolio value; a `main.py` flag still overrides any toggle for one run. A checkout whose saved defaults already read rebalancing as off (a file that leaves the key out) starts at step 2; one whose file an older version saved (every file saved before the same-title cap was removed) saves it again first (see [Save the live defaults](#save-the-live-defaults-do-this-first-after-upgrading)).
2. **Verify the sale orders.** Run the probe's `yes-close` step on a liquid, cheap market the account holds nothing on, exactly as for [live selling](#turn-on-live-selling): a trim sends the same two order shapes (the reduce-only ask that sells a held YES and the reduce-only YES bid that sells a held NO), and `yes-close` is the step that sends the first of them.
3. **Dry-run the rule.** `python3 -m kalshi_betting.main --mode prod --dry-run --rebalance` sends no orders and saves nothing (add `--min-price-move 10` to also ask for a 10c price move, up or down, since the pair last traded, before an add-on or a trim). This is the first time a trading run reads Kalshi's lists of the account's fills and of the orders resting on it. In `kalshi_arb.log` check: the `Sizing on portfolio value $X = cash $Y + open positions $Z` line, which must show the open positions as a dollar figure (not `not read`), with no `Kalshi's value of the open positions (…) is not used` WARNING after it (either means the run adds to no held pair and trims nothing, and says so: `Not adding to held pairs this run: …`, `Not trimming this run: …`); each `Held pair to add to: …` line (and each `Held market to add to (its partner has paid out): …` line, the same way, for its one market): its `cost $C (fees $F)` against that pair's fills in the Kalshi UI (count × price plus fees for the cost, the fees alone for `$F`, both legs together), and its `worth $W at today's prices` against the asks the Kalshi UI shows (count × the ask of the side held, both legs together); each `Add-on check: … -> may add` line (the day the pair last traded and, with a minimum, its price then and now, against the Kalshi UI) and each `Not adding to …: <reason>` line, which holds that pair back this run, then `Held pairs that may be added to this run: N of M`; the `Resting orders on the account: N` line (a run trims nothing while N is above 0, since Kalshi holds the cash of a resting order outside both its balance and its value of the open positions, so cancel a resting order of your own before a run that should trim; a `Not trimming this run: the account's resting orders could not be read, …` WARNING on every run means `GET /portfolio/orders` no longer answers, and trimming stays off); the `Fills read: N on M market(s), <oldest day> to <newest day> (UTC)` line (it can appear twice, read once for the trims and once for the add-ons; does the list reach back as far as the account's history? it must reach back the 7 days of the wait, or nothing is trimmed or added to; and with a minimum set, a pair whose last fill is older than the list's first day is neither trimmed nor added to until it trades again, since its price then cannot be read: if the list starts after many of your purchases, a minimum leaves those pairs as they are); the `Kelly trim sizes on …` line (how far apart are Kalshi's value of the open positions and what the held markets fetch at this run's bids?); and each `Kelly trim check: …` line against the Kalshi UI (the pair's kind; the day it last traded; `$V a pair at the best bids`, what one contract pair fetches after the fee, which is the two held sides' best bids added, less the fee, so it is below the bids the Kalshi UI shows; and, with a minimum, its price then and now; a pair with no fill listed says so instead; a lone leg's line names its paid-out partner, `(alone: YES <ticker> paid out $0)`, priced `a contract` (its one bid less the fee), so check that market's settlement, side and count in the Kalshi UI), then `Pairs to trim this run: N of M` (and `Lone legs to trim this run (partner paid out): N of M` when a lone leg was looked at) and a `[DRY RUN] Would sell …` line per trim. A `-> sell` verdict stands only when `Pairs to trim this run` counts it: a `Not trimming any held pair this run, including any marked '-> sell' above: …` WARNING cancels every trim of the run. If the value is missing or refused, a cost or its fees are wrong, a pair's kind, last-trade day or prices are wrong, or the trims would sell more at once than you want (the `+$Y` on the `Dry run: sizing as if the sales filled — cash $X (+$Y)` line), stop here and leave rebalancing off.
4. **Save the setting.** Run `./start_dashboard.sh --seed` and click Confirm and save (after step 1 the page shows 1 of 17 settings change; it also sets every other toggle to the seed's), or open the step 1 link with `rebalance=on` in place of `rebalance=off` (add `&min_price_move=0.1` for a 10c minimum). Or, in the dashboard's Trading tab, choose Rebalance yes and then the Min. price movement you want (and the "Rebalance until" choice) in its dropdown bar; the page shows the change, and Confirm and save saves it. That bar sends every setting as it shows it, so a saved sell level and the rest stay as they are. Or choose them on the Backtest tab's filter bar of a page built with the Rebalance view (a page built before the Trading tab does not follow it: rebuild it with `python3 -m kalshi_betting.backtest --start-date <its start>`), which the Trading tab follows: the bar sends `rebalance` and `min_price_move` together (from a page with the "Rebalance until" choices, with `rebalance_min_days_to_maturity` beside them: `0`, no days limit, at "maturity"), and from a page with the Sell view it also sends no selling (Rebalance yes shuts Sell), which turns a saved sell level off; to keep one, choose on the Trading tab or use the link instead. The Trading tab keeps its excluded categories and tags unless a box of the bar's Exclude menus is ticked or unticked. Or open `/confirm?tier_floors=…&spread_min=…&spread_max=…&k=…&size_cap=…&rebalance=on` (and `&min_price_move=0.1`) with the five required fields set to the values you want kept (and `exclude_category` and `exclude_tag` when a filter is saved: a link without them proposes nothing excluded); it names no sell level, so the saved one is kept. Check that the next run's `Live settings:` line reads `rebalance yes | min price movement any` (or the minimum chosen, `min price movement 10c`).
5. **Watch the first live trim.** Read its orders' lines in `kalshi_arb.log` (a pair's two; a lone leg's one). For a pair, a refused NO close shows as `Sale order on <ticker> raised…` on the NO market, then either `Not sold '…': … nothing sent on …` (the NO went first, and nothing was sold) or a `SALE LEFT A PAIR UNBALANCED` CRITICAL (the NO went second; the trade log and the run page call it `unbalanced`). A lone leg's refused order logs `Not sold '…': …` alone (it has one order, so it can never end `unbalanced`). Either way, save rebalancing off until it is understood. A `Kalshi's value of the open positions (…) is not used: this run's sales sold, or may have sold, contracts, yet it is not below …` WARNING after a small trim is expected: that run sizes its buys on the cash alone and adds to nothing. Then run a dry run with `--rebalance` and compare the trimmed pair's `Held pair to add to: … cost $C (fees $F)` line with the Kalshi UI, to learn how Kalshi restates a pair's cost and fees after a part sale.

**To turn it off**, choose Rebalance no in the dashboard's Trading tab (or on the Backtest tab's filter bar of a page that shows it) and click Confirm and save, or open `/confirm?tier_floors=…&spread_min=…&spread_max=…&k=…&size_cap=…&rebalance=off&min_price_move=off` with the five required fields set to the values you want kept (and `exclude_category` and `exclude_tag` when a filter is saved): both fields, since a saved minimum kept with rebalancing off is refused (`--no-rebalance` turns rebalancing off for one run and clears the minimum too). Do this before going back to code from before Rebalance: that code refuses a saved file holding `rebalance` (one saved with Rebalance yes), so every live run, the scheduled ones included, would exit 2 until the defaults were saved again there.

### Turn on model trading

```bash
python3 -m kalshi_betting.model_lab --show-pins                                       # step 1 (no orders)
python3 -m kalshi_betting.main --mode prod --dry-run --model '<the pin JSON>'         # step 3 (no orders)
```

A live run sizes, adds to and trims each pair at a trained model's chance of paying, in place of `k`, only when a model is saved under Model based trading (or `--model` is given for one run). The seed saves none. Once a model is saved, every real-money run trades with that one file, the scheduled runs included, until model mode is saved off. Model mode also holds seven settings at fixed values (tier floors off, spread band 0–1, no sell level or minimum of days, "Skip if closing within" off, per-category k off, K by days off), and one trade can reach your whole size cap, since a model's chance has no ceiling the way a fixed `k` has. Turn it on in this order:

1. **Check the model files.** `python3 -m kalshi_betting.model_lab --show-pins` prints, for each kind of model (logit, random forest, XGBoost, neural network), the newest file that passes the model file checks, as a ready `--model='…'` argument. A full backtest trains the models (or `python3 -m kalshi_betting.model_lab`). Training adds new files and never removes old ones, so a saved model stays usable after the next backtest.
2. **Compare it with the saved settings.** On the dashboard's Models tab, read how each kind scored when tested month by month. On the Backtest tab's filter bar, choose Model based trading Yes and the kind, at the size cap and rebalancing you mean to trade, and compare the replay with the saved live settings.
3. **Dry-run the model.** Run `main.py` with `--dry-run` and the argument from step 1. It sends no orders and saves nothing. In `kalshi_arb.log` check: the `Live settings:` line names the model (`model XGBoost (file …, fingerprint …)`); each `Model score …` line gives the model's chance for a pair, the mid spread its row read, how old the quotes were and how far they moved, and whether the pair was picked; and the `Model scoring summary:` line counts the pairs scored and why the rest were not. Then check each `[DRY RUN] Pair order …` line (what it would buy) and each `[DRY RUN] Would sell …` line (what it would trim) against the Kalshi UI, as for any dry run. The Trading tab's Dry run button does the same from the page.
4. **Save the model.** In the dashboard's Trading tab choose Model based trading Yes and the Model in its dropdown bar. Read the red lines (what model mode switches off, and that one trade can reach your whole size cap), then click Confirm and save. Check that the next run's `Live settings:` line names the model. If the scheduler runs, its next run trades with it; the scheduler daemon names the model when it starts.
5. **Watch the first real run.** Read its `Model score …` lines and its orders in `kalshi_arb.log`, and the run on the Live trading tab. A run whose model file cannot be used (deleted, changed, or trained under library versions other than those installed now, for example after upgrading scikit-learn or XGBoost) stops with exit code 2 before any request, and the Scheduler tab says so in red: train the models again and save the new file, or turn model mode off.

**To turn it off**, choose Model based trading No in the dashboard's Trading tab and click Confirm and save (`--no-model` turns it off for one run). The seven settings model mode held fixed keep those values until you change them; the page names in red all but the three that are simply off (Per-category k, K by days and Min. days to maturity), so set them back on the same bar before saving if you want your earlier values.

**Before going back to code from before model trading** (for example after reverting this change), turn model mode off and save first, as above. Older code refuses every real-money run while model mode is saved, the scheduled ones included (each exits with code 2), and code from before model mode refuses the saved file outright.

### Run result file

```bash
python3 -m kalshi_betting.main --mode prod --dry-run --result-file /tmp/run_result.json
```

A production run, with or without `--dry-run`, given `--result-file PATH`
writes what it did to `PATH` as one JSON object when it ends (`--mode dev`
refuses the flag and exits `2`, right after the order-path check). Any file
already at `PATH` is removed first, and the result is written however the run
ends once logging is set up. Two endings leave no file: a usage error that exits
`2` before logging (a bad flag, no, refused or outdated saved live defaults, a non-`v2`
order path), whose reason is on stderr, and a kill signal — so read the exit
code first. The file holds balances and trades, so the example writes it outside
the checkout; `run_result.json` and its staging file are gitignored as well.
It holds the `format` (`live-run-result-v1`), `mode`, `dry_run`, `started_at`
and `finished_at` (UTC), the `exit_code` (`null` when an exception stopped the
run, with the exception on one line in `error`), the run's `settings` in its
"Live settings:" line's words, where its `defaults` came from, the `message`
(the line the run logged when it stopped without trading, or its closing
"Submitted …" / "[DRY RUN] …" line), `balance_before` and `balance_after` in
dollars — the cash on every shard before and after trading (`null` when not
read) — `portfolio_value_before`, the portfolio value read before trading,
which Kelly sizes on and the $50 minimum reads (that cash plus Kalshi's value
of the open positions, or the cash alone when that value could not be read or
was refused; `null` when the balance was not read), `submission_started`
(`true` once a run that is not a dry run began sending orders — with no
`trades` listed, the run stopped while sending and orders may have been
placed), one entry per pair in `trades`
(its status and error, its title, and for market A and B the ticker, market,
side it buys, and the count and price it was sized at — what filled depends on
the status — then its cost with fees, profit if it wins, and `adds_to_held`:
for a trade that adds to a pair the account already holds, the contracts held
on each market, else `null`, `category` and `tag`: the Kalshi category and
first tag market A's series is filed under, the backtest dashboard's rule, or
`null` when the run had no copy of Kalshi's /series listing, and `sent`:
`true` when an order of the pair went to Kalshi, or may have, and `false` when
it sent none (it was stopped before its first order, or the run was a dry
run)), one entry per held position it sold, trimmed or tried to sell in `sales` (its title, status, `kind` — `take_profit` or `kelly_trim` —, level, days left, cost, proceeds, the profit when all of it sold, the share of potential profit it had reached and, for each held market, its side, the contracts held, the contracts sold and the price; a Kelly trim has no level and no share, and its money figures are those of the part it set out to sell; `sent` as for a pair) with `cash_after_sales` (the cash after the sales: read back from Kalshi in a live run that sold, an estimate in a dry run, `null` when no sale was tried), and every
WARNING-or-worse line it logged in `warnings`: every ERROR and CRITICAL line
whole, and the first 50 WARNING lines, each cut at 500 characters (ending in
"…"), with `warnings_dropped` counting the WARNING lines left out. The file is
replaced whole and written before the live-run lock is released. Writing it can
never stop a run or change its exit code: a failure is logged as an error
instead. The defaults server passes `--result-file` for every run it starts
(see [Trade from the browser](#trade-from-the-browser)), and its run page reads
the file. The scheduler passes it for every run it starts too, as
`scheduled_runs/<run>.result.json`, which the Scheduler tab and the trading
page's attention warning read.

### Live trading toggles

```bash
# Production dry run replaying the live rule as it stood before the 2026-09-27
# decision, for this run only (for time-series pairs, the only kind the bot
# trades). It gives all seventeen toggles, because a toggle no flag gives keeps its
# saved value (--no-rebalance, --rebalance-wait-days 7, --no-sell,
# --no-buy-min-days-to-close, --pair-choice widest, --no-k-by-days, --no-category-k and
# --no-model too, so a saved "yes", a
# saved sell level, a saved "Skip if closing within", a saved per-category k table or a
# saved model does not leak into a replay of a rule that never rebalanced, sold, skipped
# a market for closing soon or sized at more than one k (a saved model would price every
# pair at the model's forecast instead); a saved table would also refuse --tier-floors,
# and the run would exit 2); each flag that departs from the saved live defaults is marked
# "(default: X)"
python3 -m kalshi_betting.main --mode prod --dry-run --tier-floors --spread-min 0 --spread-max 1 --interval-discount 0.75 --size-cap 20 --no-rebalance --rebalance-wait-days 7 --no-sell --no-buy-min-days-to-close --no-exclude-category --no-exclude-tag --pair-choice widest --no-k-by-days --no-category-k --no-model

# Let this run rebalance the pairs the account holds; no orders are sent. It sells part of
# each exact held time-series pair, and each lone leg whose partner paid out $0, that has
# outgrown its Kelly size and adds to a held pair (exactly the
# same two markets, the same side on each) that has room below its Kelly size, each only once
# the saved wait after a trade (1, 2, 3 or 7 calendar days) has passed since the last fill on
# its markets. The log reads the
# portfolio value it sizes on, names each held pair it may add to, with its cost, the fees in
# that cost and its worth at today's prices, and has one Add-on check line and one Kelly trim
# check line per pair. This is step 3 of "Turn on live rebalancing" above
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance

# ... and trim or add to a pair only once its total price has moved at least 10c, up or down, since its last fill
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance --min-price-move 10

# ... and "Rebalance until": a held pair (or lone leg) whose later market closes in fewer than 7 days
# from today (whole UTC dates) is neither trimmed nor added to, and the log says so for each position
# before any book or fill is read for it (`Not trimming YES A / NO B: its later market closes in 5
# day(s), and rebalancing stops 7 day(s) before maturity`, or `Not adding to ...`). 1 is the other
# choice; 0 or --no-rebalance-min-days-to-maturity rebalances however near maturity (the default
# unless saved otherwise). The "Live settings:" line reads `rebalance until 7 days before maturity`.
# The backtest's walk applies the same rule (_simulate_at_discount's rebalance_min_days_to_maturity),
# and its Rebalance family carries the runs, which the backtest page's "Rebalance until" menu
# shows; the dashboard's Trading tab offers the choice too (a link naming rebalance=off clears it)
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance --rebalance-min-days-to-maturity 7

# ... and "Wait after a trade" for this run only: rebalance a held pair (or lone leg) once 2
# calendar days, on the bot's own clock, have passed since the last fill on its markets (a fill
# by hand included) instead of the saved wait. The choices are 1, 2, 3 and 7 days; it has no off,
# and a saved file that leaves it out reads 7 days, the wait every live run used before it could
# be chosen. The "Live settings:" line reads `wait after a trade 2 days`, marked "(default: X)"
# when the saved value differs. With rebalancing off it changes nothing (a run with --no-rebalance
# keeps the saved wait). The backtest page's "Wait after a trade" menu simulates every choice, and
# the dashboard's Trading tab offers it
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance --rebalance-wait-days 2

# Neither add to nor trim a held pair this run, whatever the saved defaults say (also clears the
# saved minimum price movement and "rebalance until" setting; the saved wait after a trade stays)
python3 -m kalshi_betting.main --mode prod --dry-run --no-rebalance

# Let this run sell the held positions that have reached 80% of their potential profit
# (here only while 7 or more days remain before their last market stops trading); no
# orders are sent. This is step 2 of "Turn on live selling" above
python3 -m kalshi_betting.main --mode prod --dry-run --sell-at 80 --sell-min-days 7

# Sell nothing this run, whatever the saved defaults say (also clears the saved minimum of days)
python3 -m kalshi_betting.main --mode prod --dry-run --no-sell

# "Skip if closing within" for this run only: 3, 7 or 14 days (0 is off). The "Live
# settings:" line reads `skip if closing within 14 days`, marked "(default: X)" when the
# saved value differs; a saved file that leaves the setting out reads 7 days
python3 -m kalshi_betting.main --mode prod --dry-run --buy-min-days-to-close 14

# ... or off for this run, whatever the saved defaults say
python3 -m kalshi_betting.main --mode prod --dry-run --no-buy-min-days-to-close

# Exclude one Kalshi category this run: every other category trades
python3 -m kalshi_betting.main --mode prod --dry-run --exclude-category Politics

# Every category but Politics, and of Sports every tag but Hockey (a tag written
# "Category · Tag" is excluded in that one category alone; a plain --exclude-tag Hockey
# would exclude it under every category)
python3 -m kalshi_betting.main --mode prod --dry-run --exclude-category Politics --exclude-tag "Sports · Hockey"

# Exclude no category and no tag this run, whatever the saved defaults exclude
python3 -m kalshi_betting.main --mode prod --dry-run --no-exclude-category --no-exclude-tag

# Per-category k for this run only (DR-81): each time-series pair is sized, added to and
# trimmed at the k a table gives its Kalshi category in the band of its mid spread, and
# the run's k (--interval-discount) is kept but unused. Give the table's JSON text in one
# argument, as config.k_table_text writes it (at most 32,768 bytes, quoted for the
# shell); a command-line backtest builds a table from its own candidates by default
# (--no-category-k-sweep skips it), shows it on the backtest page and, when it ran the
# option's four runs, writes it beside the page as k_table.json in this same compact text,
# but no command reads that file. It needs nine toggles at fixed
# values, saved or given (tier floors off, spread band 0-1, no category or tag
# excluded, no minimum price movement, no sell level or minimum of days, "Skip if
# closing within" off), or the run exits 2 naming each one that differs; so does a
# table the strict reader refuses. With no category listing the run buys, adds to and
# trims nothing. The "Live settings:" line names the table, `per-category k on (table
# <digest>, N categories, k <lowest>-<highest>)`, then `(default: off)` while the saved
# defaults hold no table, and reads `k 0.8 (unused: per-category k on)`
python3 -m kalshi_betting.main --mode prod --dry-run --category-k '<the table JSON>'

# ... or off for this run, whatever the saved defaults say
python3 -m kalshi_betting.main --mode prod --dry-run --no-category-k

# Model mode for this run only: each time-series pair would be sized, added to and
# trimmed at a trained model's chance of paying, in place of k. Give the model pin's
# JSON text in one argument, {"kind": ..., "file": ..., "digest": ...}. It sets tier
# floors off, spread band 0-1, no sell level or minimum of days, "Skip if closing
# within" off and per-category k off before the other flags, and a flag that gives
# one of those another value exits 2. Every run loads the model file (exit 2 before
# logging or any request if it is missing or refused) and scores each pair with it;
# without --dry-run, a production run trades real money at the model's chances
python3 -m kalshi_betting.main --mode prod --dry-run --model '<the pin JSON>'

# ... or off for this run, whatever the saved defaults say
python3 -m kalshi_betting.main --mode prod --dry-run --no-model
```

The live strategy has seventeen toggles: whether the time-series deadline-gap tier
floors apply, the time-series spread band on `pB − pA`, the interval discount
`k`, the per-trade Kelly cap, the Kalshi categories a pair may not trade in (`exclude_categories`, `null` for
none) and the tags it may not trade in (`exclude_tags`, `null` for none), whether a
production run rebalances the pairs the account holds (`rebalance`, off unless
saved on: before it buys, it sells part of each exact held time-series pair, or
lone leg whose partner paid out $0, that has outgrown its Kelly size, and it may add to
a held pair; see [Adding to a pair
the account already holds](strategy.md#how-it-profits) and [Trimming a held pair to its
Kelly size](strategy.md#how-it-profits) above), the least move, up or down, in a held
pair's price a trim or an add-on needs (`min_price_move`, in dollars in 5c
steps from 5c to $1, `null` for none; only with rebalancing on), how close to
maturity a held position may still be rebalanced (`rebalance_min_days_to_maturity`,
"Rebalance until": `null` for always, 1 or 7 days; only with rebalancing on; a trim
or an add-on is held back, first, for a position whose later market closes in fewer
than that many days; the backtest's walk applies the same rule, the backtest page's
filter bar shows it, and the dashboard's Trading tab offers it; Rebalance no
clears it), how long a held position must go without a trade before it may be
rebalanced (`rebalance_wait_days`, "Wait after a trade": 1, 2, 3 or 7 calendar
days, counted on the bot's own clock from the last fill of any sort on its
markets, a fill by hand included; it has no off and is kept with rebalancing off,
when it changes nothing; the backtest page's filter bar simulates every choice,
and the dashboard's Trading tab offers it), the share of
potential profit at which it sells a held position (`sell_at`, `null` for
never; see [Selling a held position](strategy.md#how-it-profits) above), the fewest
days before maturity it may sell at (`sell_min_days`, `null` for no minimum),
"Skip if closing within" (`buy_min_days_to_close`: the fewest days, 3, 7 or 14,
from the moment a run looks to the close of every market a purchase would buy,
a new pair or an add-on; `null` for off; it never holds back a sale or a trim:
each live run, prod and dev, applies it at the moment it reads the markets, to the
held pairs it may add to and to the markets the pair finder reads, as the Live
Trading Data Flow above shows) and per-category k (`category_k`, DR-81: left out
for off, or a table giving the `k` each pair is sized, added to and trimmed at by
its Kalshi category and band of mid spread, which holds nine other toggles fixed;
see `docs/claude/known-gotchas/per-category-k.md`) and model mode (`model`: left out
for off, or a pin naming one trained model file whose chance of paying would replace
`k`, which holds seven other toggles fixed; every run mode takes it, real-money runs
included;
see `docs/claude/known-gotchas/pair-data-and-models.md`), which of a question's
pairs it may buy and in what order (`pair_choice`, "Pair choice": left out for
`widest`, only the question's widest pair, bought in order of what a win earns; or
`expected`, every tradeable pair, bought in order of expected return on the money at
risk per 30 days, as the backtest ranks) and K by days (`k_by_days`: left out for off,
or a `k` for each group of days between a pair's two deadlines, which a full backtest
measures and which needs `expected`; for both see
`docs/claude/known-gotchas/pair-choice-and-k-by-days.md`). **A
live run reads them only from the saved live defaults, `live_defaults.json` in
the repo root** (gitignored operator state, like `scheduler_state.json`, in the
checkout the scheduler runs from). With no file saved, every live run, prod and
dev, scheduled or by hand, exits `2` before it logs, connects or requests
anything, and says how to save one: in the dashboard's Trading tab
(`./start_dashboard.sh`), or from the seed values with
`./start_dashboard.sh --seed` (tier floors off, spread band
0–0.5, `k` 0.80, a 10% per-trade cap, no category
or tag excluded, Rebalance yes with no minimum price movement and a 7-day wait
after a trade, selling off, "Skip if closing within" 7 days, per-category k
off, model mode off, Pair choice "Widest gap" and K by days off). A saved file
that leaves `rebalance` out reads it as **off**: a file saved before the
setting existed (nobody confirmed a value for it), or one saved with it off,
which the writer leaves out. To turn it on for every run, follow the order under
[Turn on live rebalancing](#turn-on-live-rebalancing), which checks a dry run
first; the dashboard's Trading tab offers the choice, and the backtest page's
filter bar passes it to the Trading tab only from a page that shows it.
`min_price_move`, `rebalance_min_days_to_maturity`, `sell_at`,
`sell_min_days`, `category_k`, `model`, `pair_choice` and `k_by_days` are left out
the same way while they are off (no minimum, always, never selling, no minimum of
days, per-category k off, model mode off, Pair choice "Widest gap", K by days off).
**"Skip if closing within" and "Wait after a trade" are the two exceptions:** a
saved file that leaves `buy_min_days_to_close` out (every file saved before the
setting existed) reads it as **7 days**, the one-week default, not as off, so
such a file needs nothing saved again to take it. The writer therefore always
writes that key, as `null` for off, so a file saved with it off reads back off
(the save checks its own text first, and refuses one that would read back
otherwise). Likewise a saved file that leaves `rebalance_wait_days` out (every
file saved before the setting existed) reads it as **7 days**, the wait every
live run used before it could be chosen, and the writer always writes it. So a
file with the other nine off holds the six required toggles,
`rebalance_wait_days` and `buy_min_days_to_close` (code from before
the same-title cap was removed cannot read it, since it requires
`same_title_size_cap`, and code from before "Skip if closing within" refuses
the key); a file that rebalances, sells or holds a k table or a model pin carries
those keys too
(`rebalance` and `min_price_move` right after `exclude_tags`,
`buy_min_days_to_close` last but for a table, `category_k`, and a model pin,
`model`, which follow it in that order),
and code from before them refuses it (code from before "Wait after a trade"
refuses every file this version saves, since each holds
`rebalance_wait_days`). A confirmation link that leaves
`buy_min_days_to_close` out keeps the saved value (the seed's 7 days with none
saved): the Trading tab's dropdown bar has a "Skip if closing within" dropdown
for it. **A file saved before Rebalance** — one holding `add_to_held_pairs`,
`trim_to_kelly` or `trim_min_rise`, the three settings `rebalance` and
`min_price_move` replaced — is refused by every live run (exit `2`, nothing
traded) until it is saved again; the message ends `do not delete the file: a
Confirm and save on those pages replaces it`, the defaults server's pages offer
its values in their new form (see [Save the live
defaults](#save-the-live-defaults-do-this-first-after-upgrading)), and the
scheduler logs an ERROR saying so when it starts. So is **a file saved before
the category filter became a list of categories to exclude** — one holding
`categories` (the old list of categories to trade), which `exclude_categories`
replaced — and **a file saved before the tag filter became a list of tags to
exclude**, which is every file saved before that change, since each holds
`tags` (the old list of tags to trade), which `exclude_tags` replaced: the
defaults server's pages offer its values with no category or tag excluded,
and, when its `categories` or `tags` listed names, say in red that those
values trade every category, or every tag, and how to keep the old filter. So
is **a file saved before the same-title cap was removed**, which is every file
saved before that change, since each holds `same_title_size_cap` (an extra
per-trade cap on same-title pairs), which nothing replaced, since the bot
trades time-series pairs only: the defaults server's pages offer its values
with no same-title cap. A
saved file that cannot be
used for any other reason — unreadable, malformed, or holding a
value the bot refuses — stops every live run the same way, naming the file and
the reason. Fix it, or delete it and then save new defaults: the defaults
server will not save over a file it refuses (its page answers 409 until the
file is fixed or gone). **After this change is deployed, save them in the scheduler's checkout
before the next scheduled run**, in the order under
[Save the live defaults](#save-the-live-defaults-do-this-first-after-upgrading), or it exits `2` and its slot is spent (the
scheduler logs an ERROR when it starts while none usable are saved). A live run never
falls back to `config.py`'s toggle constants (`TIME_SERIES_TIER_FLOORS`,
`TIME_SERIES_SPREAD_BAND`, `TIME_SERIES_INTERVAL_PROB_DISCOUNT`,
`BUDGET_FRACTION`, `TRADE_EXCLUDE_CATEGORIES`, `TRADE_EXCLUDE_TAGS`,
`REBALANCE`, `MIN_PRICE_MOVE`, `REBALANCE_MIN_DAYS_TO_MATURITY`, `REBALANCE_MIN_DAYS_SINCE_TRADE`, `SELL_AT`, `SELL_MIN_DAYS`, `BUY_MIN_DAYS_TO_CLOSE`, `CATEGORY_K`): those are the backtest's `k`, per-trade cap and wait after a trade, and the fallback for library callers
that hand no settings.

**Since the operator decision of 2026-09-27 `config.py` ships tier floors off,
spread band 0–0.5, `k` 0.80 and no per-trade cap (`BUDGET_FRACTION` 1.0),
with no category or tag excluded** (and rebalancing on,
a later toggle; the seed differs in two fields: a 10% per-trade cap and
"Skip if closing within" at 7 days, off in config.py) — before
it, tier floors on,
no band, `k` 0.75, a 20% cap for every pair and no extra same-title cap. (The
decision also capped same-title pairs at 20%; that cap went when the bot
stopped trading them.) One pair still stakes at most 20% of the portfolio
value: a time-series trade sizes under `1 − k` = 0.20 (on books neither of
which is crossed, which the scanner requires). Read the decision
record in `CLAUDE.md` ("The live defaults of 2026-09-27 — decision record")
before a live run. It records the evidence the operator shipped these values
against, verbatim: the 365-day backtest dashboard's cell for this rule (33
trades, +78.4%, max drawdown −9.3%); V0, a weekly live-contest replay of the
rule (77 trades, +50.8%, max drawdown −28.4% against a −20% stop limit —
verdict STOP on drawdown); and the finding that the dashboard's evidence for
this rule is anchor-fragile (the backtest then entered at Monday 09:00 UTC while
the scheduler ran at Monday 09:00 host-local; anchored at 09:00 PT the cell
returns +26.3% with a −24.2% max drawdown, and across 13 anchors the live
replay spans −56% to +51%). The operator shipped them despite V0's STOP and the
anchor finding.
The backtest now enters at what was then the scheduler's own instant, Monday
09:00 Los Angeles (see the v3 prefilter note below); measured exactly over one corpus assembled for it, this rule's
cell returns +1.9% with a −26.4% max drawdown at 09:00 Los Angeles, against
+58.9% / −13.2% at 09:00 UTC on the same corpus.

Each toggle has a flag that
overrides it for **this run only**, in either mode: `--tier-floors` /
`--no-tier-floors`, `--spread-min X` / `--spread-max Y` (either alone keeps
the saved other bound), `--interval-discount K` (in `(0, 1]`),
`--size-cap PCT` (whole percent, in 5% steps; 100 = no cap; with Rebalance
yes, a lower cap or a higher `k` also sells, before anything is bought, part
of each exact held time-series pair, and of each lone leg whose partner paid
out $0, now worth more than its Kelly size, once its wait has passed), `--rebalance` /
`--no-rebalance` (production runs only: a dev run holds nothing;
`--no-rebalance` also clears the minimum price movement and the "rebalance until"
setting), `--min-price-move CENTS` / `--no-min-price-move` (whole cents, a
multiple of 5 from 5 to 100; needs rebalancing on, saved or given),
`--rebalance-min-days-to-maturity N` / `--no-rebalance-min-days-to-maturity`
(rebalance a held position only while its later market closes at least N days
from today, in UTC dates; N is 0 for always, 1 or 7; needs rebalancing on,
saved or given), `--rebalance-wait-days N` ("Wait after a trade": rebalance a
held position only once N calendar days, on the bot's own clock, have passed
since the last fill on its markets; N is 1, 2, 3 or 7; it has no off, and with
rebalancing off it changes nothing), `--sell-at PCT` /
`--no-sell` (a whole percent from 1 to 100; production runs only; `--no-sell`
also clears the minimum of days), `--sell-min-days N` / `--no-sell-min-days`
(needs a sell level, saved or given), `--buy-min-days-to-close N` /
`--no-buy-min-days-to-close` ("Skip if closing within": N is 0 for off, 3, 7 or
14; it needs no other setting), `--category-k JSON` / `--no-category-k`
(per-category k: the table's JSON text in one argument, which the run sizes,
adds to and trims each pair by, keeping `--interval-discount`'s `k` but using it
nowhere; it needs the nine toggles a table holds fixed, saved or given — tier
floors off, spread band 0–1, no category or tag excluded, no minimum price
movement, no sell level or minimum of days, "Skip if closing within" off; with
Rebalance yes, a higher `k` for a held pair's category and band also sells),
`--model JSON` / `--no-model` (model mode: the model pin's JSON text in one
argument, `{"kind": ..., "file": ..., "digest": ...}`, naming one trained model
file whose chance of paying would size, add to and trim each pair in place of
`k`; it sets the seven toggles model mode holds fixed — tier floors off, spread
band 0–1, no sell level or minimum of days, "Skip if closing within" off,
per-category k off — before the other flags, and a flag that gives one of them
another value is refused; every run, real-money runs included, loads the model
file (exit `2` when it is missing, changed or refused) and scores each pair with it,
and `--no-model` turns a saved model off for the run, keeping the saved values
model mode holds fixed) and
`--exclude-category NAME` / `--exclude-tag NAME` (repeatable; a tag may be
written `"Category · Tag"` to exclude it in one category only;
`--no-exclude-category` / `--no-exclude-tag` clear an exclusion the saved
defaults set). A flag not given keeps the saved value. `--exclude-category`
replaces every saved excluded category for the run, so a category the saved
defaults exclude trades this run unless it is listed again, and
`--exclude-tag` replaces every saved excluded tag the same way; there is no
extra warning, but the `Live settings:` line marks the field `(default: …)`.
`--category`, `--any-category`, `--tag` and `--any-tag`, the flags of the old
lists of categories and tags to trade, are refused (exit `2`) with the
replacement named. `--no-category`, which is no flag but a near miss of two, is
refused (exit `2`) naming `--no-exclude-category` and `--no-category-k`, so it
is never read as the second; a shorter start (`--no-c` to `--no-categor`, or
`--c` to `--categor`, which also start the retired `--category`) matches two
flags and is refused as ambiguous (exit `2`), and so does a shorter start the
model flags share with another flag (`--mo` or `--mod`, which also start `--mode`,
or `--no-m`, which also starts `--no-min-price-move`). The old same-title cap flag is refused too (exit `2`),
whatever value it is given: there is no same-title cap any more, and the
message says to restart a defaults server still running older code, which
adds that flag to every run it starts. The values are
validated exactly as the saved ones are, before anything is logged or
requested — a cap off the 5% grid, `k` outside `(0, 1]`, a band floor at or
above its ceiling, an empty category or tag name, the name `any` or `none`
(which would read like `null` on the `Live settings:` line, `exclude categories
none` / `exclude tags none` — use `--no-exclude-category` / `--no-exclude-tag`,
or `null` in `live_defaults.json`), a tied tag whose tag half is `any` or whose
category or tag half is blank, or an excluded category written as a tied tag
(`--exclude-category "Sports · Basketball"`: only a whole category can be
excluded) exits `2` with the reason. A tied tag whose category is excluded too
is allowed: it excludes nothing more. A dot
with no space beside it ("·Basketball", "Sports·") is an ordinary character of
a plain tag, not a tie.

A pair is filed under a category and tag exactly as the backtest dashboard's
Exclude categories and Exclude tags menus file a trade: by market A's own series, looked up in
Kalshi's /series listing (its category, and the series' FIRST tag), or, for a
series the listing lacks, the ticker-prefix label and `General`.

The rule: a pair trades unless its category is excluded or its first tag is
excluded. Every category and tag not excluded trades, one the backtest never
saw included. A plain tag (`--exclude-tag Basketball`) is excluded under every
category; a tag tied to a category (`--exclude-tag "Sports · Hockey"`: a space,
a middle dot, a space) is excluded in that category alone:

```bash
# Every category but Politics, and of Sports every tag but Hockey
python3 -m kalshi_betting.main --mode prod --dry-run --exclude-category Politics --exclude-tag "Sports · Hockey"
```

While any category or tag is excluded, a pair whose series Kalshi's /series
listing does not hold (a series newer than the cached listing, say), or whose
event ticker is blank, is not traded: its category and tag would be a guess
from its ticker prefix, so it could trade through the exclusion of its real
category or tag. One WARNING counts such pairs and names up to five of their
series (`CATEGORY_FILTER_MAX_NAMED_SERIES`); with nothing excluded the filter
does nothing. Names match case-insensitively, a tied tag's two halves
included. A plain tag differs from the dashboard's Exclude tags menu in one
way: it is excluded under **every** category, where the menu's tags are
scoped to one (`--exclude-tag Soccer` alone also excludes the Economics and
Entertainment series whose first tag is Soccer — 62 of the 210 first tags on
Kalshi's 2026-09-25 listing sit under more than one category). And a first tag Kalshi spells in two casings under one category
("Anime Awards" / "Anime awards") is one tag here but two boxes in the menu.

The dashboard's Exclude categories and Exclude tags menus can show exactly this filter
(nothing ticked shows the whole run). The Exclude categories menu leaves out the
categories ticked, as `--exclude-category` does, and the Exclude tags menu the
"Category · Tag" boxes ticked, as a tied `--exclude-tag` does. Suppose the
Exclude categories menu lists Economics, Politics and Sports: tick **Politics**,
then, in the Exclude tags menu, tick **Sports · Hockey** (ticking a tag leaves
out that tag's trades in its own category and does not tick the category; every
other tag counts in full). The page's Live rule line names these boxes for a
saved filter. The page now shows every category but Politics and every Sports
tag but Hockey — what the flags `--exclude-category Politics --exclude-tag
"Sports · Hockey"` above trade — and the dashboard's Trading tab follows
exactly those ticks as the live exclusions (`exclude_category=Politics&exclude_tag=Sports
· Hockey`). The bar passes the Trading tab nothing, and says why in red, while
the ticks keep no trade of the scenario
shown, would tick every tag of a category while a category whose name
differs from it only in letter case still keeps a tag (a live filter reads the
two as one category, so it could not leave out the first whole), would send a
name the server refuses (a name reading any or none, or a
tag of a category whose name holds " · ", which a live filter would read as
another category and tag), or would make a proposal the server does not take
(more than 400 excluded categories or 400 excluded tags, letter-case twins
counted, a query over 65,512 bytes after `/confirm?`, each ' taking three
bytes, or over 65,187 bytes as the trading page posts it back with its own
fields, where each ! ' ( ) ~ takes three bytes). The menus offer only the tags this backtest saw, so a
category with every tag ticked is sent as the category itself (a tag of it the
backtest never saw does not trade either), while one with only some ticked is
sent as those tags, and a tag of it the backtest never saw trades live. A confirmation link may name up to
400 excluded categories and 400 excluded tags; it refuses the very same name
twice, a name with two spaces in a row, and the old `category` and `tag`
fields ("this link names category, which exclude_category replaced …"), and it
leaves out a second spelling of a name in another letter case. Names are
checked for form only, so a hand-made link can name a look-alike of a real
category (say with a Cyrillic letter) in place of the real one, which then is
not excluded: read the page's table before you confirm. The page's own "Live
rule" line says what to tick in each menu to see the filter your saved defaults
hold. The dashboard's Trading tab has the same two menus, listing every name
it excludes and then every name the backtest page's menus list
(`backtest_filter_names.json`, which each backtest build writes beside the
page), and `backtest.py` has no category flag (it simulates everything once and the page
shows the share the menus leave).

Code from before the same-title cap was removed refuses a saved file this
version writes (the file has no `same_title_size_cap`, which that code
requires; code from before the tag filter became a list to exclude requires
`tags` too, and code older still `categories`), and this version refuses one
that code wrote: pull in every checkout that trades, and restart the
scheduler daemon and `./start_dashboard.sh`, together.

A live run never buys a market in an excluded category or tag, as either leg
of a pair, judging each market by its own series. The market fetch leaves such
markets out as it reads them, and a second check takes out the ones it must
keep because the account holds or has traded them, before the time-series
finder looks for pairs. Sales and trims are not affected. With neither set the
filter does nothing. It reads no listing of
its own: every run reads the listing once, just before the market fetch, and
the filter (and, on a run started with `--result-file`, each trade's category
and tag in its result) uses that copy. A production run fetches the listing
again every run (about a second),
so a series Kalshi added since the last run is filed by its real category and
tag. Only when that fetch fails does it use the cached copy
(`backtest_cache/series_categories.json`). It leaves out any market whose
series the listing lacks, since that market's category and tag are not known,
and one WARNING says how many and names their series.
A dev run reads the cached copy only. With no listing at all it keeps no pair (it never
guesses a category) — the run then finds no pair and exits `0`, like any run
that finds none, so the filter's WARNING is the line that says why — and a
name no series carries (for a tied tag, a category and tag no series carries
together) is logged as a likely typo: an excluded category of that kind
excludes nothing.

Every run logs a `Live defaults:` line naming the saved file, when and from
what it was saved, then one `Live settings:` line naming all seventeen, each one a
flag moved away from the saved defaults marked `(default: X)`. A production run
that will submit orders under any such departure also logs a WARNING saying its
trades follow the flags, not the saved defaults (a dry run and a dev run do
not).
A WARNING also names any setting that empties part of the strategy — a band
ceiling below, or within float noise of, the time-series entry floor (with the
tier floors on, the larger of a deadline-gap tier and the band's floor; with
them off, the band's floor alone) — or
lets one pair stake more than 20% of the portfolio value
(`LIVE_EXPOSURE_WARN_FRACTION`), and `k = 1` (with per-category k on, a table
whose every `k` is 1), at which no time-series trade can size. The scheduler passes none of these flags, so a scheduled run trades
exactly the saved live defaults and its line carries no mark. A production run's
separator row in `trade_log.xlsx` carries the same line (`settings: …`), with
the same `(default: X)` marks, ending `| defaults: <the saved file, when and
from what>`, so rows traded under a flag, and rows traded under one set of
saved defaults or the next, can be told apart in the workbook itself.

These flags never reach a backtest, and `backtest.py`'s own `--interval-discount`
/ `--spread-min` / `--spread-max` never reach live trading.

### Limit how far out a contract's deadline can be

```bash
python3 -m kalshi_betting.main --mode dev --max-horizon-days 14
```

Optional in both dev and prod. Only markets closing within the given number of
days from the moment the bot runs are handed to the pair finder. Omit the flag
(the default) to consider all otherwise-eligible markets regardless of deadline.

When the flag is set, the run logs one `Horizon filter: kept N of M markets
closing on or before <cutoff>` line at INFO, so a run whose pair counts differ
from the previous one can be attributed to the horizon rather than to the
market. The cutoff is *now + N days* — a time of day, not a midnight boundary —
and is printed to the second. Nothing is logged when the flag is absent.

"Skip if closing within" works the other way: it keeps only markets closing *at
least* its days after the run looks. A horizon below that many days leaves nothing
both could keep, and one of exactly that many leaves only a market closing in the
short time between the run reading the markets and applying the horizon (which
reads its own clock). Either way the run logs one WARNING (`--max-horizon-days 5 is
below this run's "Skip if closing within" of 7 days: …`, or `--max-horizon-days 7
equals …`) and goes on: it buys nothing, or next to nothing. A production run's
warning ends by saying its sales and trims are not held back; a dev run makes none.
