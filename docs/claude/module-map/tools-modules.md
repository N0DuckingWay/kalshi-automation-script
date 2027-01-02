# Tools a person runs: where to look before you change one

This page is for someone about to change one of the programs a person starts by hand. Two of them can move real money: `v2_probe.py` sends small orders, and `defaults_server.py` saves the live settings and starts live runs. The other two only read the account and show it.

What each file does for a reader new to the bot is in [the architecture guide](../../guide/architecture.md). What imports what is on [the dependencies page](dependencies.md).

## In this file

- [`v2_probe.py`: checks the order mapping with real orders](#v2_probepy-checks-the-order-mapping-with-real-orders)
- [`defaults_server.py`: saves the live settings and starts runs](#defaults_serverpy-saves-the-live-settings-and-starts-runs)
- [`live_portfolio.py`: works out the Portfolio tab's figures](#live_portfoliopy-works-out-the-portfolio-tabs-figures)
- [`live_dashboard.py`: serves the dashboard](#live_dashboardpy-serves-the-dashboard)
- [`start_dashboard.sh`: starts both servers](#start_dashboardsh-starts-both-servers)
- [The two training tests in `scripts/`](#the-two-training-tests-in-scripts)

## `v2_probe.py`: checks the order mapping with real orders

It checks, with about 1 cent of real money, that Kalshi reads the bot's orders the way the bot means them. A person runs it from a terminal, and nothing in the bot calls it. It always uses the production account and has no dry run. The commands are in [V2 order probe](../run-commands.md#v2-order-probe).

**Look first at:**

- `main`: the checks before a step, the lock, and the closing line and exit code after it
- `_STEPS`: the four steps by name. Each returns PASS, FAIL or NEUTRAL (exit 0, 1 or 2)
- `_step_no_mapping`, `_step_unfillable_ask`, `_step_yes_close`, `_step_transfer`: the steps
- `_no_buy_body`, `_no_close_body`, `_yes_buy_body`, `_yes_close_body`: the orders. Each starts from the live bot's own builder, so the probe tests what the bot sends
- `_submit_probe_order`: the one place an order is sent, exactly once
- `_reread_on_schedule` and `_recheck_and_report_position`: read the position again, and say what is left open

### What happens before a step

In this order:

1. The arguments are read. A wrong one exits 2.
2. `config.ORDER_API_VERSION` must be `"v2"`, else exit 2.
3. An order step needs `--ticker`, else exit 2.
4. **It takes the live-run lock** (`run_lock.acquire`), the lock a real-money run takes. If a run holds it, the probe names the holder and exits 2 without contacting Kalshi. A lock file that cannot be opened ends it with an error and exit 1, which is not a verdict.
5. It builds the production client and reads the balance. If that fails, it exits 1 with nothing sent.

It holds the lock until the step ends, also while it waits at a question. A scheduled run that starts meanwhile exits 50, and that hour is not tried again (SW-20).

### What each result means

**`no-mapping`** sells 0.01 YES to open a NO position, then closes it with a reduce-only buy.

- **PASS:** the sale opened a NO position, and the close brought the account back to exactly 0.
- **FAIL, nothing sent:** the market could not be read, or the account was not flat at the start or could not be read. The position may be the bot's own, so do not close it.
- **FAIL, mapping wrong:** the order opened a YES position. The probe does not send its closing order, because that order relies on the same mapping.
- **FAIL, unclear:** the reply was not a JSON object (DR-58), had counts that could not be read (DR-60), or was neither a full fill nor a true kill (DR-20). So is a kill on an account that does not read flat, a filled order whose position could not be read, or still reads 0 after 7 seconds, and any other error on sending.
- **FAIL, left open:** you declined the closing order, the closing order failed, or the account did not read flat after it.
- **NEUTRAL:** no order book, no YES bids to sell to, you declined the first order, or the order was killed and the account is flat.

**`unfillable-ask`** sends a fill-or-kill order at a price no buyer meets.

- **PASS:** the order was killed and the account is flat. A kill is the exchange's HTTP 409 reply (`trader._is_fok_kill`) or a normal reply with nothing filled and the whole count remaining.
- **FAIL, nothing sent:** the same cases as for `no-mapping`.
- **FAIL, after sending:** anything filled, another error came back, the reply could not be read, or the account is not flat afterwards.
- **NEUTRAL:** no order book, you declined, or a buyer already meets that price, so the order would really fill.

**`yes-close`** buys 0.01 YES, then sells it with the order live selling and trimming send (`trader._build_sale_order_v2`).

- **PASS:** the account reads exactly 0 and the reply reports 0.01 sold with nothing remaining. Both are needed, because live selling and trimming take the count sold from the reply (`trader._sale_fill_count`).
- **FAIL, nothing sent:** the same cases as for `no-mapping`.
- **FAIL, account flat but the reply is wrong:** nothing needs closing. Keep selling and rebalancing off.
- **FAIL, other:** the buy failed in one of the ways listed for `no-mapping`, it did not give a YES position (the sale is then not sent), or the sale left something open.
- **NEUTRAL:** the book has no YES ask or no YES bid, you declined, or the buy was killed on a flat account.

**`transfer`** moves 1 cent from shard 0 to `--dest-shard` and back.

- **PASS:** both transfers arrived within `config.TRANSFER_SETTLE_TIMEOUT_SECONDS`.
- **FAIL on a request:** it is never sent again, and it may still have gone through.
- **FAIL, the first transfer did not arrive:** nothing is sent back. The money may be on its way.
- **FAIL, the return did not work:** do not move anything yet. The return may still arrive, and moving the cent by hand as well could move it twice. It may be on the other shard, on its way back or already back, so check each shard's balance first. Move it by hand only if it stays on the other shard.
- **NEUTRAL:** the destination is shard 0 (DR-22), the balance has no list of shards, a shard is not listed or has transfers off, shard 0 holds under 1 cent, or you declined. This step asks only once, before both transfers (TS-30).

### What to do next

- **After a PASS:** keep the output. `no-mapping` and `unfillable-ask` must both pass before the bot trades unattended. `yes-close` must pass before a sell level is saved or rebalancing is turned on. The bot does not check that they did.
- **After a FAIL:** [stop trading](../known-gotchas/orders-and-v2.md#if-v2-misbehaves-stop-trading) until you understand it. Act only on the position warnings printed above the closing line, and never close a position the bot may hold. After a `transfer` FAIL, check each shard's balance.
- **After a NEUTRAL:** nothing was proved and nothing needs closing. Fix the reason and run the step again.
- **After Ctrl-C:** a 0.01 position can be left open with no warning. Check the Kalshi site.

### It must never

- **Be imported by the bot.** See [the rule](../what-not-to-do.md#do-not-import-v2_probe-from-any-pipeline-module).
- **Send an order or a transfer twice.**
- **Release the lock before its step ends,** or start without it. See [the lock rule](../what-not-to-do.md#give-the-live-run-lock-only-to-runs-that-send-orders).
- **Let a live builder's price decide a verdict** (DR-04), judge a sign from a position that still reads 0 (DR-21), or close a position on a mapping it has not proved. These and the known limits are in [Rules for its code](../known-gotchas/orders-and-v2.md#rules-for-its-code).
- **Tell a person to close a position it did not first see flat.** `_REMEDY`, which says so, is printed only by lines of `no-mapping` and `yes-close` that had checked the account was flat before the order. The closing line after a FAIL never says it on its own.

### Easy to miss

- **The fee line is information, not a verdict** (`_report_fee`). Kalshi's `average_fee_paid` is per contract, so never multiply it by 0.01.
- **That fee includes Kalshi's rounding up of each order,** to $0.0001 or $0.01 depending on the account (`FEE_BALANCE_PRECISIONS`). Compare it with the rounded figure the probe prints, not the unrounded one.
- **The fee line assumes the full fee.** The probe does not read the market's series, so on a series with a lower fee the figures differ.
- **When the positions list keeps failing,** the second look after a kill can take about 4 minutes in all. Let it finish.
- **A book with nothing for sale up to the top price** can still make the `no-mapping` close fail, though the mapping is right.

## `defaults_server.py`: saves the live settings and starts runs

A small web server on this computer only, at `127.0.0.1:8765`. Its pages save `live_defaults.json`, start live runs and dry runs, and start the scheduler. `./start_dashboard.sh` starts it, and the dashboard shows its pages on the Trading, Scheduler and Run tabs.

**Look first at:**

- `_App.handle`: which address goes to which method
- `_App._post_confirm`: every check behind Dry run, Confirm and save and Confirm and trade, and the one save
- `_App._post_scheduler`: the same for Start scheduler
- `_proposal`: turns a link's or form's fields into settings, or refuses them. `_FIELDS`, `_REQUIRED`, `_REPEATABLE` and `_RETIRED_FIELDS` list the fields
- `_settings_query`: writes settings back into a link. It must stay the mirror of `_proposal`
- `_App._run_blocker`, `_App._scheduler_blocker`, `_model_refusal`: what stops a start
- `_App._attention` and `_result_verdict`: when an earlier run needs a person
- `_App._start_run` and `_App._start_scheduler`: the only two places a process is started
- `_outcome`: the run page's headline. It takes the first rule that applies, so the order of its rules matters
- `_CSP`, `_CONFIRM_JS`, `_BAR_JS`, `_NOTIFY_JS`: what the browser may load, and the only three scripts, each allowed by its hash

### Its addresses

| Address | What it does |
|---|---|
| `GET /` | Lists the pages and the newest runs. It never reads the saved file |
| `GET /confirm` | The trading page: the saved settings, or the ones the link names |
| `GET /saved` | Says a save was written, or that nothing changed |
| `GET /scheduler` | The scheduler page |
| `GET /runs/<id>` | One run's page |
| `GET /trade` | Sends the browser to `/confirm` |
| `GET /checkout` | Which checkout and which code this server runs |
| `POST /confirm`, `POST /scheduler` | The only two that act. Any other POST is 404 |

### Every check before a save or a run

`_App._post_confirm` makes them in this order. A failed check saves and starts nothing.

1. **Size:** the request must state its length and be at most 64 KB (`DEFAULTS_SERVER_MAX_REQUEST_BYTES`). Otherwise 411, 413 or 400.
2. **Host header:** it must name this server, on every request (403). This stops a web page that points its own name at this computer.
3. **Origin header:** it must be this server. A missing one and `null` are refused too (403).
4. **Form:** the body must be a form (400).
5. **Signed fields:** exactly one fingerprint of the saved settings, one nonce (a number used once) and one token (403), and one known action (400).
6. **Token:** it must sign this page's purpose, the fingerprint, the nonce, the raw fields and the model file shown (403). The key is made when the server starts, so a page opened before a restart is refused.
7. **Nonce:** a page already used does nothing again. The browser is sent to what the first press made, or gets 409 if that failed.
8. **Saved file:** it must be readable, or not exist yet (409).
9. **Proposal:** the settings must be valid (400).
10. **Stale page:** the saved settings must still be the ones the page was built on. Otherwise the page is shown again (409).
11. **Model file shown:** the model's fingerprint must still name the file the page showed (409, page shown again).
12. **Model check:** the model must be listed and pass `config.check_model_pin` (409). A proposal with model mode off is never checked, so a broken model can always be turned off.
13. **Blockers, for a run:** see [what stops a start](#what-stops-a-start) (409).
14. **Dry run:** needs saved settings (409).
15. **Attention box, for Confirm and trade:** it must be ticked when an earlier run needs a person (409).

Only then is the nonce marked used. Confirm and save and Confirm and trade write the file, and only when something changes. If the write fails, nothing is traded (500). If the start fails, the page says whether the settings were saved (500).

- **The action is not signed,** because one form has several buttons. Each action's own checks therefore run on every POST.
- **A refusal in steps 8 to 15 leaves the nonce unused,** so the same page works once the cause is fixed, unless the page was shown again.
- **`_App._post_scheduler`** makes the same checks with a purpose of its own (`_SCHEDULER_PURPOSE`), so a token from one page never works on the other. It takes no settings fields. Then come its blockers and the attention box.

### What stops a start

- **Both kinds of run:** a run started from this checkout's server that is still going, also one from before a restart. The server finds it by the lock the run holds on its `output.log` (`_run_alive`).
- **A real-money run:** any live run, or the probe, that holds the live-run lock. When a live run has held it for over 4 hours (`SCHEDULER_JOB_TIMEOUT_SECONDS`), the page says it may be hung. For the probe it says to finish it in its own terminal instead, because stopping it at its close or sale prompt leaves 0.01 contracts open (`run_lock.LockHolder.waiting_note`).
- **The scheduler:** one already running anywhere on this computer, no saved settings, or a saved model file that fails its check (`config.check_model_pin`), which [does not see everything that stops a run](../known-gotchas/pair-data-and-models.md#checking-a-model-file).
- **A server built without a process starter:** it starts nothing. Only `main()` hands it `subprocess.Popen`, so no test can start a run.

**Locks:** the server holds neither machine-wide lock. It only looks at them for an instant (`run_lock.held`, `run_lock.scheduler_held`). Each run takes the live-run lock itself. The one lock the server takes is on a run's `output.log`, which the run then keeps for as long as it lives.

### What a link may ask for

`_proposal` refuses these with a 400 and a reason, unless another answer is named:

- **A missing required field:** tier floors, both ends of the spread band, k or the size cap.
- **An unknown or blank field,** a field given twice (only the excluded names may be), or a number not in plain digits.
- **A retired field** (`_RETIRED_FIELDS`), such as `category` or `same_title_size_cap`. The message says how to get a new link.
- **An excluded name** that does not print, has spaces around it or two spaces in a row (a browser shows them as one), or is given twice. So are more than 400 of a kind (`DEFAULTS_SERVER_MAX_FILTER_NAMES`). A second spelling in other letter case is dropped, because the live filter ignores case.
- **A source note** that is not the backtest page's or the seed's, or the seed's note on other values.
- **A setting that per-category k, K by days or a model holds fixed,** or more than one of those three at once.
- **Anything `config.LiveSettings` refuses.**
- **A k table, K by days values or a model that can no longer be found:** a link opens the saved settings with a note (409). A POST gets a 400, or the saved settings (409) when they changed meanwhile.

**What a left-out field means:**

- **It keeps the saved value** (`_kept`), or takes the seed's value when nothing is saved or the link carries the seed's note.
- **Excluded names are the exception.** A link that names none excludes nothing, whatever is saved.
- **`rebalance=off` without "Rebalance until" clears that limit.** Otherwise a link that only turns rebalancing off would be refused.

**When no form is shown:**

- **The saved file is refused:** `/confirm`, `/saved`, `/scheduler` and both POSTs answer 409 with the reason. The server never runs from that file or saves over it. Fix or delete it first.
- **The saved values do not fit in a link** (`_App._uncarried_file`): 409, with a link to the seed values. Live runs still trade the saved values.

### Starting a run

- **The run gets every setting as a flag** (`config.live_settings_argv`), so it trades what its page showed.
- **Its folder is `live_runs/<UTC start>-<id>/`,** with `run.json` written before the start, `output.log` and `result.json`.
- **It runs in a session of its own,** so Ctrl-C on the server never reaches it.
- **When the server stops,** it logs a WARNING for each run and scheduler still going. It never stops one.

More is in [Trading from the defaults server](../key-patterns/live-defaults-and-dashboard.md#trading-from-the-defaults-server) and [The Scheduler tab](../key-patterns/live-defaults-and-dashboard.md#the-scheduler-tab).

### When an earlier run needs a person

The rules for the red banner and its box are in [The attention warning](../key-patterns/live-defaults-and-dashboard.md#the-attention-warning). Two rules matter when you change the code:

- **It fails closed.** An unexpected error while the runs are read shows the banner.
- **`scheduler_state.json` may raise the banner beside the records, never clear it** (`_state_file_raise`). It may be the only trace of a run whose record could not be written.

### The server must never

- **Import anything of the bot but `config` and `run_lock`,** or be imported. See [the limits](../what-not-to-do.md#limit-what-the-defaults-server-imports-starts-and-stops).
- **Serve the dashboard, or drop a check.** See [Keep the defaults server apart](../what-not-to-do.md#keep-the-defaults-server-apart-and-its-checks-in-place).
- **Stop or kill a run or a scheduler.** A run stopped between two orders can leave one leg open.
- **Write the saved file anywhere but in `_App._post_confirm`.** See [the rule](../what-not-to-do.md#write-live_defaultsjson-only-through-configsave_live_defaults).
- **Send `Referrer-Policy: no-referrer`.** Browsers would then send `Origin: null`, and every save would be refused.
- **Send `X-Frame-Options`, or let another page show its pages in a frame.** Only the dashboard's tab page may (`config.LIVE_DASHBOARD_ORIGINS`). See [the framing rule](../what-not-to-do.md#let-only-the-dashboards-tab-page-frame-the-defaults-servers-pages).
- **Listen for messages from another page.** Its scripts only send them.
- **Move the real-money button,** or leave out a button that does not apply. A disabled one stays in its place, so Confirm and trade is always last.
- **Show a button ready to press.** Each starts off. The script turns it on after the page has been visible for one second (`DEFAULTS_SERVER_CONFIRM_ARM_MS`) and the mouse moves or a key is pressed. This stops a click meant for something else.

### When its port is taken

It starts nothing. It asks the program there for `/checkout`:

- **The same checkout and the same code:** it opens the page and exits 0.
- **Older code:** exit 2. Stop that server and start it again, or its pages would check and start runs with the old code.
- **Another checkout or another program:** exit 2.

The answer is only what that program says about itself, not proof.

### Easy to miss

- **It does not check who is asking.** Any program on this computer can use it. See [Known limits](../key-patterns/live-defaults-and-dashboard.md#known-limits-of-trading-from-the-server).
- **It answers one request at a time.** A connection that sends nothing is dropped after 5 seconds. Never add a read that can wait: the names file is opened with `O_NONBLOCK` for this reason (`_filter_names`).
- **The names file only fills the Exclude menus.** When `backtest_filter_names.json` is missing, over 1 MiB or damaged, the menus list only the names already excluded, with a note.
- **A new settings field** goes into `_FIELDS`, `_proposal`, `_settings_query` and the menus, and `_MAX_FIELDS` must still fit them all.
- **A longer form** must still fit the request limit. Raise `DEFAULTS_SERVER_CONFIRM_FORM_EXTRA_BYTES` with it, because the Backtest page's bar counts on that number.
- **The bar may offer only what `LiveSettings` accepts.** A held setting shows its fixed value alone.
- **The menus for per-category k, K by days and models** have rules of their own: [per-category k](../known-gotchas/per-category-k.md#on-the-trading-tab), [K by days](../known-gotchas/pair-choice-and-k-by-days.md#k-by-days-on-the-pages) and [model mode](../known-gotchas/pair-data-and-models.md#model-mode-on-the-trading-tab).
- **Its log is `kalshi_defaults_server.log`.** An unexpected error answers 500, and the server goes on.
- **Tests that hold these rules** are in `tests/test_defaults_server.py`: `TestIsolation`, `TestActions`, `TestBlockers`, `TestAttention`, `TestTokenAndNonce`, `TestRefusedFile`, `TestFraming`, `TestConfirmScript` and `TestBarScript`.

## `live_portfolio.py`: works out the Portfolio tab's figures

It reads the account from Kalshi and the bot's trade log, tells the bot's trades from your own, and works out the value, the profit and the returns the Portfolio tab shows. `live_dashboard.py` calls it on every page load. No trade, size or setting depends on it.

**Look first at:**

- `build_live_view`: the whole read, step by step
- `read_account`: every fill, settlement, deposit, withdrawal and credit, then the balance and positions
- `read_trade_logs` and `match_bot_fills`: which orders were the bot's
- `build_ledger`: replays every fill and payout, so each contract has an owner and a cost
- `read_marks` and `quote_mid`: what a contract was worth on each day, and now
- `build_history`, `period_stats`, `trade_returns`, `holding_returns`: the figures
- `Breakdown` and `_logged_mid_spread`: the same figures by tag and by mid spread at purchase
- `check_logged_cash`: compares the rebuilt cash with what each run logged
- `append_snapshot`: one line per read in `live_portfolio_log.jsonl`

### The rules

[The Portfolio tab](../key-patterns/live-defaults-and-dashboard.md#the-portfolio-tab) has most of them: whose trade is whose, how a contract is valued, what counts as profit. These matter when you change the code:

- **Read only.** Every request is a GET through `_get`.
- **A record that cannot be read stops the whole read.** Leaving it out would make every later figure wrong with no sign of it.
- **An amount Kalshi does not give is unknown, never $0** (`_settlement_dollars`).
- **Only deposits, withdrawals and credits that were applied count.** Pending and failed ones are not in the balance.
- **The records are read before the balance,** and live fills before archived ones. A fill that moves to the archive meanwhile is then still seen.
- **The account is read again when it changed during the read,** three times at most (`LIVE_READ_ATTEMPTS`). If it never settles, the page says the figures may not be from one moment.
- **A damaged trade-log file or row is a warning.** Its trades then count as Other bets.
- **A sale row is never read as a purchase.** `_SALE_NOTE` must match what `reporter._sale_to_row` writes.
- **The mid spread at purchase comes from the row's prices and its note.** `_NO_PRICE_NOTE` must match what `reporter._result_to_row` writes. If it stops matching, every new purchase is "Not recorded", with no warning.
- **A shard listed twice counts once,** with a warning, as in the bot's own balance reading.
- **An open market's prices are never saved.** Only a finalized market's are.
- **The ledger's cash must add up exactly.** Amounts are `Decimal`, and the last share of a split fee takes what is left. `tests/test_live_portfolio.py::TestLedgerMatchesARunningPosition` checks it on random cases.
- **The backtest page's ratio functions are used as they are** (`dashboard._sharpe`, `dashboard._sortino`), and so is its rule for filing a trade by category.

### What the page warns about

- **Contracts that differ:** the fills and payouts do not add up to what Kalshi says is held in a market.
- **A payout that differs:** Kalshi paid over 1 cent more or less than the contracts should give (`LIVE_PAYOUT_TOLERANCE_DOLLARS`).
- **Something missing:** a purchase in the trade log with no matching order, a market or payout that cannot be found, or prices that could not be read.

### The cash check

For each real run, the cash is rebuilt from Kalshi's records and compared with the "Balance before" the run logged.

- **It matches** when the rebuilt cash is at most half a cent below the logged figure, and less than 1 cent per shard above it. The bot rounds each shard down to the cent.
- **Every shard counts, empty ones too.** With four shards, a gap just under 4 cents still matches.
- **A miss is not a warning.** The notes show only how many runs match and the largest gap. That is the owner's choice: one red line per run had filled the top of the page.
- **A run that sold is checked twice,** once for its sales and once for its purchases, because it logs each.

**What makes it miss, with nothing wrong in the bot:**

- A deposit, withdrawal or credit applied between its own read and the balance read. Those three are not read again.
- A deposit or withdrawal fee that Kalshi charges another way than the page assumes.
- Your own fill on a market the run sold, inside the run's window and before its first sale.
- A run whose log was written in another time zone than Pacific, because the zone could not be loaded.

### What the tab cannot show

- **A run whose trade log could not be written.** Its trades count as Other bets, and there is no logged cash to check.
- **Which of your own sales closed which bot pair,** unless both markets sold within 10 minutes. Otherwise the oldest contracts go first.
- **A return over a period before the bot's first trade.** Until then the page shows the holdings only.
- **A price for a contract that was never priced.** It counts at what it cost.
- **A steady Sharpe or Sortino after only a few days.** With fewer than two whole days there is none.

The full list is in [Known limits of the Portfolio tab](../key-patterns/live-defaults-and-dashboard.md#known-limits-of-the-portfolio-tab).

## `live_dashboard.py`: serves the dashboard

It serves the page with the tabs. It reads the account and the report files, and places no orders. A person starts it, usually with `./start_dashboard.sh`, and nothing imports it.

It listens on two ports of this computer. To a browser, two ports are two separate sites, so a script on a report page cannot read the account:

| Port | Class | What it serves |
|---|---|---|
| 8766 | `PageApp` | The tab page, the account (`/api/live`), what changed since the Models page was built (`/api/models-settings`) and `/health` |
| 8767 | `BacktestApp` | The Backtest, Data, Pairs and Models pages, and the Backtest page's data files |

**Look first at:**

- `main`: the ports, the background threads and what happens when a port is taken
- `PageApp.handle` and `BacktestApp.handle`: every address and every refusal
- `_LiveReader`: one read of the account
- `payload`: turns that read into the text and charts the page shows
- `_shell` and `_SCRIPT_TEMPLATE`: the tab page and its script
- `_PAGE_CSP` and the `_…_FRAME_SANDBOX` constants: what the page and each frame may do
- `_breakdowns`: the value chart and the returns by category, tag and mid spread
- `_bands`, `_tag_bands` and `_spread_bands`: which group gets which color

### It must never

- **Send Kalshi anything but a GET.** `_with_timeouts` refuses every other method before it is sent, and gives each request a time limit.
- **Load code that sends orders, `defaults_server`, or the builders of the Data, Pairs and Models pages** (`eda`, `pair_page`, `model_page`). It shows those pages from disk. `dashboard.py` is loaded, through `live_portfolio.py`, for its ratio functions. `tests/test_live_dashboard.py::TestIsolation` checks this.
- **Read the account for another web page.** `/api/live` and `/api/models-settings` need the page's own header (`LIVE_DASHBOARD_REQUEST_HEADER`) and refuse a request another site made. The tab page itself is refused when another site sent the browser there.
- **Let another website load a report page or its data files** (403, `BacktestApp.handle`). Another site may only send the browser to one. Otherwise it could read the backtest's data by loading a file as a script.
- **Answer a request for another host (403) or any method but GET and HEAD (405).**
- **Let its tab page be shown in a frame,** or a report page in any frame but the tab page's.
- **Give a report page's frame leave to send a form or open a window.** Such a page could then press the trading page's buttons. See [the framing rule](../what-not-to-do.md#let-only-the-dashboards-tab-page-frame-the-defaults-servers-pages).
- **Drop `allow-same-origin` from the Trading and Scheduler frames.** Every press would be refused.
- **Serve a file outside the four pages and the Backtest page's own folder of `.js` files** (`_sidecar`). A link that leads out of that folder is refused.
- **Load a chart library it has not pinned.** Plotly's address and hash are `LIVE_DASHBOARD_PLOTLY_URL` and `LIVE_DASHBOARD_PLOTLY_SRI`. Change them together.

### How the tabs work together

- **A message is believed only when both its sender's address and its window are the expected frame's** (`sentBy`). A settings link in it must also pass `goodQuery`, and a run id must be 16 hexadecimal digits.
- **The trading page is loaded again each time the reader comes to its tab,** and never while a press is on its way (`SENDING`). A reload then would cut off the press.
- **The scheduler page is loaded again on each visit** for the same reason: its button must start off in sight of the reader.
- **A choice on the Backtest tab's bar counts only while that tab is shown and no press on the trading page is on its way.** Otherwise the bar is set back to what the Trading tab shows.
- **A report frame hidden for 5 minutes is emptied** to free memory (`LIVE_DASHBOARD_FRAME_UNLOAD_SECONDS`). The Trading, Scheduler and Run frames never are.
- **Frames are swapped for a fresh copy, not given a new address.** So the browser's Back button is not filled with their loads, and an old page is no longer heard.

### When a read or a start fails

- **One read runs at a time.** A second request waits for the same result, and gets a 503 after 5 minutes (`LIVE_DASHBOARD_BUILD_WAIT_SECONDS`). A read has no time limit of its own.
- **A failed read is a 502 with one line saying why.** The page keeps the last read and says how old it is. The client is made on the first read, so missing keys do not stop the page from opening.
- **Without the Treasury bill yields** the ratios subtract 0%, and the page says so. The first read waits 10 seconds for them at most.
- **When port 8766 is taken** by this checkout's own dashboard with the same code, it opens that page and exits 0. Older code, another checkout or another program, or port 8767 taken, exits 2.
- **It asks whether a port answers before it takes it** (`_port_answers`). On macOS, taking 127.0.0.1 can succeed while another program already listens on every address of that port.

### Easy to miss

- **Every number is formatted in Python.** The page's script only places the text. A new table column needs a plain `sort` value beside it. See [Sorting the tables](../key-patterns/live-defaults-and-dashboard.md#sorting-the-portfolio-tabs-tables).
- **A category keeps its color** because colors follow the order in which categories first appeared. The first six get a color each, and the rest are gray. Tags and mid-spread bands have [rules of their own](../key-patterns/live-defaults-and-dashboard.md#stable-colors-and-saved-files).
- **A new way to break the account down** needs an entry in `BREAKDOWNS` and a `Breakdown` of the same key from `live_portfolio`. The button, both headings, the chart and the table follow from those.
- **Report pages are read from disk on each load,** so a rebuilt page shows after a reload. A page that does not exist yet shows a short note.
- **A program on port 8766 in the dashboard's place** could show the trading page in a frame of its own. See [the known limits](../key-patterns/live-defaults-and-dashboard.md#known-limits-of-trading-from-the-server).
- **Its log is `kalshi_live_dashboard.log`.**

## `start_dashboard.sh`: starts both servers

The script in the project folder that a person runs. Its flags, exit codes and order of starting are in [Dashboard and its two servers](../run-commands.md#dashboard-and-its-two-servers). Keep these when you change it:

- **It refuses to run another checkout's code** (exit 1). Otherwise the page could trade another checkout's settings.
- **It takes its flags only in full.** The servers would read `--se` as `--seed`, but the dashboard would not be told.
- **It stops only processes it started and that still run.** A process number may belong to another program by now.
- **It never stops a trading run or a scheduler.**
- **It must work with bash 3.2,** the version macOS has.

## The two training tests in `scripts/`

A person runs `scripts/model_weight_test.py` and `scripts/model_accuracy_test.py` to test choices in how the models are trained. Nothing imports them but their tests, and the second uses parts of the first. They read the pair database and the saved settings (the second also reads the saved forecasts), and each writes only to a folder of its own.

- **The weight test** asks whether training rows should all count the same (`config.MODEL_ROW_WEIGHTS`). Look first at `run_test`, `pick_purchases` and `pick_winner`.
- **The accuracy test** asks whether three training changes forecast better than Kalshi's own price, each added to a plain version without the two that config.py has on, which picks no settings either. Look first at `versions`, `reasons_against` (the rules for a pass) and `run_main`.
- **Neither may change a setting, save a model or send a request.** A person acts on the result.
- **Train with `model_lab.py`'s own functions.** A copy would test something else than what the bot trains.
- **Some of their files show your settings or purchases.** Keep those out of anything public. [Two tests of the training choices](../run-commands.md#two-tests-of-the-training-choices) names them and gives the commands.
