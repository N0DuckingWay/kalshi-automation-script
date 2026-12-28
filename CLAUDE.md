# Kalshi Arbitrage Bot — Claude Context

This is a **production prediction-market pair-trading bot** (the "Kalshi Arbitrage Bot" is its product name; the time-series pairs it trades are a directional bet, not an arbitrage) that trades real money via RSA-signed Kalshi REST API calls.

This file is the short part of the project's notes: what the bot is, the rules no change may break, the run commands and an index of the rest. The rest is in `docs/claude/`, moved there word for word from this file on 2026-10-26. **Before changing trading, fee, sizing or order-submission code, read `docs/claude/what-not-to-do.md` in full and the notes the index names for the code you are changing.**

**Keep this file short.** Claude Code sends it with every request, and when it changes on disk during a session it sends the whole new file again beside the old copy (open bug anthropics/claude-code#98553). At 1.28 MB it took about 400,000 of a session's 1,000,000 tokens, and two long sessions were lost when it changed under them. New detail goes into `docs/claude/` (see Documentation Standards), and `tests/test_claude_docs.py` fails if this file grows past 40,000 bytes. Do not `@`-import the notes: an imported file loads with this one and costs the same.
---

## What This Is

The bot finds one type of mispriced binary contract pair on Kalshi (time-series pairs), sizes each with the Kelly criterion, and submits fill-or-kill orders leg by leg (there is no batch order endpoint), unwinding the first leg if the second does not fill. With a sell level saved (`LiveSettings.sell_at`), a production run first sells the held positions that have reached it, before it buys anything; with rebalancing on (`LiveSettings.rebalance`), it also sells, in that same step, part of each exact held time-series pair (and of each lone leg whose earlier market paid out $0) that has grown past its Kelly share, and may then add to the pairs the account holds (DR-77). A separate backtest replays the same strategy on the history of settled markets.

- **Time-series pairs:** one question at two deadlines ("BTC above $80k by March?" and "… by June?"); `market_a` is the earlier contract. When `pB − pA` passes the run's live spread rule (`config.time_series_spread_refusal`), the bot buys YES on the earlier contract and NO on the later. It is a directional bet, not an arbitrage: of the three settlement cells, the event happening between the two deadlines loses the whole stake. Kelly's chance of profit is `1 − k × mid spread` (`config.time_series_profit_prob`, DR-78); model mode can put a trained model's forecast in its place (DR-82), live once it is saved on the Trading tab, and in the backtest's model replays. The live finder and the backtest both require both legs to be worded as cumulative "by <date>" deadlines that differ (DR-67), group on title plus outcome label (the label is read from the API's `subtitle`, or `yes_sub_title` when that is missing; `scanner.time_series_group_key`, DR-01), refuse identical wording on two events of one series (DR-02/54), and pair two rungs of one event's deadline ladder (`config.TIME_SERIES_SAME_EVENT_LADDERS`, on since 2026-09-26, DR-73).
- **Same-title pairs** (one question listed by two different series, once bought on a 95% chance that both settle alike) are no longer looked for, bought or backtested, and every place a pair comes in refuses any type but time-series. Any the account still holds settle on their own: rebalancing never trims one (`scanner.held_pair_kind` gives two identically worded markets no kind), though a saved sell level can still sell one whole, and in two rare cases the time-series finder can add to one (the DR-77 residuals).
- **MVE (combo) markets** are not read, live or in the backtest (`INCLUDE_MVE_MARKETS=False` since 2026-11-10: their listing took 36 of a 37-minute live run and none of them forms a pair); the coverage check leaves out the empty "Combos" shard (`scanner.unread_combo_shards`). When turned on they are grouped by event title plus market title, and the one-series rule reads every `KXMVE*` combo series as one series, so two identically worded combos never pair (DR-54/55).

The full description is in `docs/claude/overview.md`.

---

## Where the Detail Is

Every file here but `finding-tags.md`, `writing-for-people.md` and, under `known-gotchas/`, `per-category-k.md`, `pair-choice-and-k-by-days.md` and `pair-data-and-models.md` was moved word for word from this file, and most start with a list of their paragraphs. Read the one for the code you are changing.

| File (under `docs/claude/`) | What it holds |
|---|---|
| `overview.md` | The full "What This Is": time-series pairs and their three settlement cells, the same-title pairs the bot no longer trades, MVE markets |
| `what-not-to-do.md` | The full "What NOT To Do" rules (their short forms are below) |
| `run-commands.md` | Every run command with its notes: live and dry runs, one-run overrides, every backtest flag, the dashboards, the probes |
| `ci-and-packaging.md` | CI, packaging, every test file and fixture, `conftest.py`'s autouse fixtures, the golden dashboard digests, the tests that read these notes |
| `finding-tags.md` | What the finding tags mean that no other notes page explains (the BS and some TS ones) |
| `writing-for-people.md` | How to write code comments, docstrings, commit messages, pull requests and GitHub replies that someone who has not read the code can follow: the rules, plain meanings for the project's terms, before-and-after examples |
| `module-map/live-modules.md` | Module Map rows for `__init__`, `config`, `auth`, `_http`, `scanner`, `strategy`, `trader`, `reporter`, `seller`, `main`, `scheduler`, `run_lock` |
| `module-map/backtest-modules.md` | Module Map rows for `historical`, `treasury`, `depth_model`, `eda`, `pair_page`, `model_page`, `glossary`, `market_details`, `backtester`, `dashboard`, `backtest`, `data_pull`, `pair_features`, `pair_db`, `model_lab`, `new_models` |
| `module-map/tools-modules.md` | Module Map rows for `v2_probe`, `defaults_server`, `live_portfolio`, `live_dashboard` |
| `module-map/dependencies.md` | The dependency order: which module imports which |
| `key-patterns/live-defaults-and-dashboard.md` | The saved live defaults, trading from the defaults server, the Portfolio tab, the 2026-09-27 decision record and its addendum |
| `key-patterns/code-rules.md` | The constants rule and its list of values never to type, dataclasses, returning `None`, the two fee stages and fee multipliers, the retry rule, order and transfer pacing, `PRICE_EPSILON`, `pathlib`, money units, the exit-code contract |
| `key-patterns/selling-and-rebalancing.md` | Live selling and its sale orders, live Kelly trimming, the first-run orders for selling and for rebalancing |
| `key-patterns/pair-finding.md` | Dedup, the live category/tag filter, the live spread rule and its residual, the time-series legs and submission order |
| `key-patterns/sizing.md` | Kelly's denominator (DR-62), sizing on portfolio value, budget fitting, `select_portfolio`, marginal fill pricing, reachable depth (TS-08) |
| `known-gotchas/orders-and-v2.md` | Fee rounding, position deltas, `TradeResult.status`, the FoK price cap, order-book levels, the rollback, tick structure, V2 order semantics, the retired legacy order path |
| `known-gotchas/kalshi-api-and-shards.md` | SDK response-model drift and the order book's keys, exchange shards, coverage, cross-shard sizing, per-leg order routing (`exchange_index`, never `-1`), the balance read, collateral transfers |
| `known-gotchas/scheduler-and-credentials.md` | The scheduler's job guard (DR-59), the hourly data pull it can start (off), the `KalshiClient` patch, `secrets.json`, the backtest's prod credentials, dev mode |
| `known-gotchas/time-series-pairing.md` | The inverted strategy, the cumulative-deadline wording rule (DR-67 to DR-72), same-event ladders (DR-73), the outcome label (DR-01), one series (DR-02/54/55), the held-pair close bound with DR-74's figures, `yes_sub_title` and its drift, MVE event titles, `_DATE_PATTERNS` order |
| `known-gotchas/ladders-and-held-pairs.md` | One open time-series trade per ladder (DR-76, live and backtest), adding to held pairs and lone legs (DR-77) |
| `known-gotchas/forecast.md` | The mid-spread forecast (DR-78) |
| `known-gotchas/per-category-k.md` | Per-category k (DR-81): a k for each Kalshi category and mid-spread band, the one rule for a pair's k, filing by category, the flags, what fails closed |
| `known-gotchas/pair-choice-and-k-by-days.md` | The one score live runs and the backtest rank pairs by (`--rank-by`), "Pair choice", K by days (a k for each group of days between a pair's deadlines): how it is measured, what it needs, what fails closed, the warnings, undoing |
| `known-gotchas/pair-data-and-models.md` | The pair database (`pair_data.sqlite`, settled time-series pairs hour by hour): its tables and views, contract A, what a pair paid, the columns a model may read, the read-only reader and its refusals, the test database, how each column is measured (the rows' hours, one candle per quote and the 168-hour limit, the mid and spreads and buyable, movements and volumes), the writer (its steps, the reasons a pair is left out, the safe swap and the memory rule), the list of potential pairs and the test that pins its download filter's name, the rebuild on every full backtest run, its two flags and its refusals, the Pairs page (`pair_page.py`, a report on the database, built by each backtest after the Data page) with the dashboard's Pairs tab that shows it, the Models page builder (`model_page.py`, which draws the models' results) with the dashboard's Models tab that shows its page, and the models: the models' results layout, model training (`model_lab.py`, run by every full backtest run before its sweep unless `--no-models`) and the models folder, the model replays (the Models tab's results), and Model mode (DR-82) |
| `known-gotchas/backtest-sweeps.md` | Interval-discount calibration and `k̂`, the band × `k` sweep, the tier-floors-off family, the filter bar and scenario explorer, `BacktestSweep`'s fields, the size-cap sweep |
| `known-gotchas/backtest-selling-and-rebalancing.md` | The Rebalance family and its selects, the backtest's take-profit rule, the Sell select's workers and chunk files, rebuilding from the saved sweep, the backtest Kelly trim and its wait, the live trim against it |
| `known-gotchas/backtest-valuation.md` | The equity curve, open trades at market, the modeled order book, Sharpe and Sortino net of the T-bill |
| `known-gotchas/backtest-data.md` | The settled-market fetch and its caches, today's open-day file and the hourly data pull, memory, `min_settled_ts`, cache semantics, the UTC feasibility check, candles through today, hourly candles, the eligibility prefilter, event-title resolution |
| `known-gotchas/backtest-entries.md` | The backtest's weekly entry checkpoint (Monday 09:00 Pacific, not the live run times), the pair-extraction window, the earliest Kelly-passing Monday (DR-75) |

Where the code's comments, README.md or older plans point at a section of this file, the section now lives here: "What This Is" is `overview.md`, "Module Map" is `module-map/`, "Run Commands" is `run-commands.md`, "CI and Packaging" is `ci-and-packaging.md`, "Key Patterns" is `key-patterns/`, "Known Gotchas" is `known-gotchas/` and "What NOT To Do" is `what-not-to-do.md`, all under `docs/claude/`. A tag such as DR-74, TS-08 or BS-14 names a recorded finding: `grep -rln "DR-74" docs/claude` finds its file.

Each paragraph is one line, and some lines are long (the longest, in `backtest-sweeps.md`, is about 98 KB). Find a paragraph with `grep -n 'some words' docs/claude/<file> | cut -c1-200`, then read just that line by its number.

---

## Rules No Change May Break

Short forms, so every session has them. The full text, with the reasons and the tests that pin each rule, is in the file named beside it.

**Orders and money** (`known-gotchas/orders-and-v2.md`, `key-patterns/code-rules.md`, `key-patterns/sizing.md`):

- V2 (`/portfolio/events/orders`) is the only order path: `main.py` and `v2_probe` exit 2 on any `config.ORDER_API_VERSION` but `"v2"`. Kalshi retired the legacy order endpoints in June 2026, so there is nothing to fall back on. If the V2 path misbehaves, stop trading (stop the scheduler daemon, do not run `main.py --mode prod`, stop the defaults server and do not press Confirm and trade), then in the Kalshi UI close out a market the account did not hold before the run and put one it did hold back to what it held.
- Every order, sale and collateral-transfer POST is sent exactly once: one place on the write pacer (`trader._ORDER_WRITE_PACER`), then one `_http.signed_request_json` call, never `api_call_with_retry`. A retried order can fill twice and a retried transfer moves the money twice. One stated exception: after an unwind whose reply shows a whole-number part fill or no fill, one more top-of-grid unwind for exactly the rest, after `config.UNWIND_REMAINDER_PAUSE_SECONDS`, with its own pacer place; never a third, never after an unreadable reply (`trader._rollback_no_leg`). The read-only position and balance reads ARE retried, except `trader._position_count_once` inside the window where a NO leg may be filled and is unhedged, and the transfer-settlement poll's `auth.read_shard_balances`.
- Which side each leg buys, and at what price, comes only from `scanner.leg_sides`, `scanner.leg_prices` and `trader._ordered_legs`, which accept only a time-series pair and raise `ValueError` for any other type. The NO leg is submitted first and is the leg unwound: `market_b`, the later contract. Never hardcode `market_a` as the NO leg.
- A leg whose outcome is unclear is judged by the position DELTA across that order, never by what the account holds; a delta of 0, or a reading that is not a finite number, is read again after pauses of 1, 2 and 4 s (`config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS`), stopping at the first reading that moved or failed; the last reading decides, or, when it failed or is not a finite number, the latest finite re-read if that one read unchanged (`trader._unclear_leg_reading`); an outcome that cannot be attributed is `manual_review`, and nothing is sent (no automatic unwind). A pair whose starting position on either market could not be read, or did not read as a finite number, is never sent (`failed`, nothing submitted; `trader._position_unread`, SW-13).
- The unwind is a `reduce_only`, `immediate_or_cancel` YES bid at the top of the market's grid (`trader._v2_top_of_grid_price`), for exactly this pair's `no_leg.count`, sent only after this order's NO fill is confirmed; never sized from a position read. Its follow-up (above) is for the rest its reply names, so the two never close more than `no_leg.count`. Anything still open after them is `rollback_failed`, never reported as closed. The worst case per unwound contract is its NO price less one tick (1¢ on a whole-cent market), plus fees; sizing (DR-80) keeps a normal book within 12¢.
- Size every trade to what its unwind could buy back within the 12¢ cap (DR-80): `strategy._evaluate_size` gates on `scanner.unwind_reach` over `CandidatePair.unwind_levels` (the later market's YES asks, read off its NO bids), at the NO price the trade pays at that size, and `validate_pair_price` drops a trade whose fresh book cannot; the 12¢ arithmetic lives only in `scanner.rollback_floor_cents`. `unwind_levels=None` means no book was read (no sizer check), `()` means no sellers (no trade).
- The first V2 NO-leg fill of each process is checked against the positions ledger (`trader._confirm_v2_no_mapping`), with single-shot reads, once per process; a disproof is `manual_review` with no unwind. Keep the `_V2_NO_MAPPING_DISPROVEN` latch and `execute_trades`' one-pair-at-a-time phase with its `config.V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS` budget.
- Every buy leg is a fill-or-kill limit capped by `trader._v2_limit_price` (the scanned price ceiled onto the market's tick grid, plus `config.BUY_SLIPPAGE_TICKS` ticks of that grid). The exchange's HTTP 409 `fill_or_kill_insufficient_resting_volume` reply is a kill (`trader._is_fok_kill`).
- Money has three units: contract prices in dollars; balances and order costs in integer cents (but a `balance_breakdown` entry's `balance` is a dollar string, floored); a collateral transfer's `amount` in centicents, converted only by `trader._cents_to_centicents`. Kalshi's `portfolio_value` is the open positions alone, in cents.
- Kelly sizes on the portfolio value (the cash plus Kalshi's value of the open positions, kept only when `main._checked_positions_value` accepts it) and spends only the cash (`config.kelly_budget`). Kelly's `b` divides by the contract cost PLUS the fee (DR-62), in all three sizers. Use `fee_per_pair_approx` to filter and `fee_leg_exact` to validate, never the other way round, and charge each leg its own market's confirmed fee multiplier, named at every fee call.
- The time-series forecast is `config.time_series_profit_prob` of the MID spread (DR-78), never of the fills or the YES-ask gap; the entry rules still read the YES-ask gap.
- In live runs and in the backtest, a pair's k comes only from `config.pair_interval_discount` (DR-81): the run's k, or with per-category k on, the cell of the run's table (in the backtest, that day's table) for its category and mid-spread band; with K by days on, the k of the group its days between deadlines fall in, and none when they cannot be read or are over 30, so it is not bought, added to or trimmed; in model mode, from the pair's model probability (DR-82).
- In model mode (DR-82) a pair's k comes only from `config.pair_interval_discount` with that pair's model probability p (`config.model_interval_discount`: (1 − p) ÷ mid spread, no upper limit, so the sizer and the trim price the pair at exactly p). A pair the model did not score is never bought, added to or trimmed, and nothing falls back to the run's k; a lone leg is never trimmed or added to; a pair's legs are ordered by stated deadline and its features come only from `pair_features`. Every run in model mode, real-money and scheduled runs included, loads the pinned file before any request (`model_live.load_pinned_model`: exit 2 when its fingerprint, library versions or column list do not match) and scores with it (`model_live.score_pairs`, `HeldScorer`); no run trades a file those checks have not passed. Full text: "Model mode (DR-82)" in `known-gotchas/pair-data-and-models.md`.
- Pairs are ranked by expected return only through `config.expected_monthly_return`, on both paths. "Pair choice" and "K by days" are off until saved on, and with both off no live trade, add-on, trim or sale may differ from before them. Hand every reader of a k the pair's days (`gap_days`, no default), counted only by `scanner.pair_gap_days`.
- The live toggles reach live code only through the run's one `config.LiveSettings`, built from the saved `live_defaults.json` and `main.py`'s toggle flags. No saved file, a refused one, or one an older version saved means every live run exits 2; there is no fallback to config.py's toggle constants. Only `config.save_live_defaults`, called from the defaults server's confirmation page, writes that file.
- The exit code is the scheduler's only signal: 0, 10, 20, 30, 40 and 50 (`config.EXIT_*`) each mean something different. Never collapse one into another.

**Code rules** (`key-patterns/code-rules.md`):

- Constants live in `config.py` only; the one named exception is `backtester.SIZE_CAP_SWEEP`. Never type a value config.py defines (the fee rate, the caps, the tier floors, `k`, `PRICE_EPSILON`, the exit codes, the scheduled run time, …); `code-rules.md` lists the values easily confused with one another. Where a module binds a constant by value (for example `scanner.HELD_PAIR_CLOSE_GAP_SECONDS`, `backtester.SCHEDULED_RUN`, `seller.KELLY_TRIM_MAX_BID_DROP`), a test patches that module's binding, not `config`'s.
- Use `@dataclass` for data transfer objects; return `None` for a validation failure and raise only for the unexpected; use `pathlib.Path` for paths; compare prices with `config.PRICE_EPSILON`, never bare.
- New read-only market-data calls go through `_http.api_call_with_retry`, and raw SDK calls (the `*_without_preload_content` variants) through `_http.fetch_json_page`. Make no modeled SDK call: the pinned SDK's response models crash on live payloads.
- A rule the live bot and the backtest share has one definition that both call (the pairing rules, the sell and trim arithmetic, the ladder labels, the fee functions); AST pins in `tests/test_strategy.py` check this. Never apply such a rule on one path only. The time-series spread rule is the exception: the live `config.time_series_spread_refusal` and the backtest's `_find_entry` share its pieces and are held equal by value (`tests/test_backtester.py::TestLiveBacktestSpreadParity`).
- A new data column (in the pair database, a model's inputs, a report or a page) is on from the start, everywhere it applies: never put it behind a switch and never ship it off.

**What NOT To Do** (short forms; the full rules are in `what-not-to-do.md`):

- Keep the rollback logic in `trader._execute_one()`: a YES leg confirmed unfilled after the NO leg fills is unwound at once; an unattributable outcome is `manual_review` with nothing sent; the first unwind's count is `no_leg.count`, the follow-up's the rest its reply names; keep `trader._add_on_mismatch`.
- Add no retry to `trader._submit_order_v2`, `_submit_sale_v2` or `_execute_transfer`, and no third unwind; keep the retries on the read-only `_position_count`; the pacer is one place before one POST, and a held write counts against its bucket until sent or released.
- The unwind is priced at the top of the grid and its size is bounded at the sizer (DR-80): never move the 12¢ cap back onto the unwind order, and never size the follow-up from anything but a reply that states a whole-number fill (IOC is the only time in force `reduce_only` allows).
- Never size a trade past what its unwind could buy back within the loss cap (DR-80), on either path, and never let that check fail open: read the later market's NO bids (never its YES bids, never market A's) at the trade's own NO price, never enrichment's average.
- Never hardcode `spec.pair.market_a` as the NO leg.
- Never describe, price or pay a fourth time-series settlement cell: A=YES with B=NO is impossible and is excluded as a premise violation.
- Apply the one-series rule in `find_time_series_pairs` and, through its dict mirrors, in `backtester._extract_pairs`: two events of one series (`scanner._same_series`) are refused when their wording is identical (`_identical_wording`) or their event titles match once dates are stripped (`scanner.same_event_title`, SW-03); a close-time gate is no substitute for it.
- Keep `held_pair_kind` giving two identically worded markets no kind, and no kind to two held markets on two events that close within an hour of each other (`scanner.closes_apart`) while either one's stated deadline cannot be read, so live trimming never trims a held same-title pair, even one whose wording Kalshi respelled. Keep `main._attach_fee_multipliers` setting every market's fee multiplier right after the market fetch, before the sale block and the time-series finder.
- Apply the cumulative-deadline rule (DR-67) in both time-series finders (`scanner.find_time_series_pairs` and `backtester._extract_pairs`), failing closed; never move it into `_can_ever_enter`, never merge its tables into `_DATE_PATTERNS`.
- Order and tier a same-event ladder (DR-73) on its stated deadlines, never `close_time`, on both paths behind `TIME_SERIES_SAME_EVENT_LADDERS`; read its gap downstream only through `scanner.pair_gap_days`; fail closed at every step; branch on `is None` / `is SAME_DAY`, never truthiness.
- Keep one open time-series trade per ladder (DR-76) failing closed: a held market that cannot be identified, or a positions listing cut short or showing fewer contracts than Kalshi's value of the open positions needs (SW-08), means no time-series pair that run. Hand `held_ladders` to both `find_time_series_pairs` and `select_portfolio` (both default to an empty set, so a dropped keyword refuses nothing), resolved from the market list before held markets are dropped.
- Keep adding to held pairs (DR-77) failing closed: a `HeldPair` comes only from `scanner.held_pairs`, add only to pairs `seller.plan_add_ons` passed, and count the fees paid in a held pair's stake.
- Size on Kalshi's positions value only when the contracts held can back it (`main._checked_positions_value`).
- Decide the category/tag filter only in `config.trade_filter_for`; a tied tag excludes in its own category only and a plain tag under every category, and while anything is excluded a pair whose series the /series listing lacks is left out. A market whose own series is excluded (or unlisted, while anything is excluded) is never bought as either leg: one test (`main._market_exclusion`) for the fetch and the finder's list, never for sales or trims.
- Keep live selling failing closed: a sale's count is the plan's, never a position read; its reply is read by `_sale_fill_count`, never `_v2_fill_status`; the order is sent once; `_sale_limit` rounds the YES ask up and the NO's YES bid down; the rule's arithmetic stays in the shared functions; sales come before purchases, and the markets sold stay out of every purchase.
- Keep live trimming failing closed: size a trim on the checked positions value, take its count from the plan, and trim nothing while an order rests on the account. In model mode a trim prices a pair only at the model's score for that pair, never at a k.
- Count the rebalance wait only with `config.rebalance_rested`, from one last-trade day per path (the backtest's wait grid tests a recorded count only with `config.rested_days_reached`, its rule); a missing fill never reads as rested, and a price move (up or down alike) is tested only with `config.price_move_reached`.
- Apply "Skip if closing within" only through `config.closes_far_enough`, to purchases only (new pairs and add-ons), failing closed. A live run reads its value only from `settings.buy_min_days_to_close` and applies it below every sale and trim in `_run_prod`, but for the market fetch, which leaves out a market closing too soon only when the run neither holds nor has traded it; a test that runs a live run mode with it on pins main's clock. The backtest applies it to its trades only in `_find_entry`, at each Monday checkpoint (and, on a daily-rebalancing run, at each day between Mondays it lists for add-ons), on `_buy_rule_close`, which never reads the recorded close, with the run's value read only from `_Candidates.buy_min_days_to_close`.
- Leave a market out of a live run's market list only through `scanner.never_paired` (the finder's price test `actively_priced`, "Skip if closing within", and the excluded categories and tags), never one the run holds or has traded (`main._markets_always_kept`, which reads the fills, archived ones too when a price move needs them, once for both planners and keeps everything when the positions list was cut short or the fills are unread; `main._needs_every_market` keeps everything for a model that reads later deadlines); feed the shard coverage check and the blind-run check what the fetch read (`ingest_out`), never what it kept.
- Do not import `trader.py` from `scanner.py` or `strategy.py`.
- Write output files only under `PROJECT_ROOT` (the exceptions are the machine-wide live-run lock and scheduler lock, `~/.kalshi_betting/live_run.lock` and `scheduler.lock`, which must never move under `PROJECT_ROOT`: every checkout shares them, or two real-money runs or two schedulers could trade at once).
- Run `tests/test_scanner.py::TestNormalizeTitle` after any change to `_DATE_PATTERNS`.
- Import `defaults_server` from nothing and never let it serve the dashboard; keep every check in front of a save or a run; only the dashboard's tab page may frame its pages, and none of its pages listens for messages.
- Let the defaults server import only `config` and `run_lock`, start a process only in `_App._start_run` (a run) and `_App._start_scheduler` (the scheduler daemon), and never stop either.
- Write `live_defaults.json` only through `config.save_live_defaults`; add no config.py fallback to `main._resolve_live_settings`.
- Only a real-money prod run and the V2 probe take the live-run lock, each holding it until it ends (a scheduled run while the probe holds it exits 50); a lock file that cannot be made or opened is exit 1, never 50.
- Let the hourly data pull (`data_pull.py`) send only GETs, all through its gate, from one thread, and load no trading module; the scheduler starts it last, after the run is recorded, and never waits for it.
- Spawn the dashboard's Sell workers only under a `__main__` guard (never fork), and publish the page with its chunk folder.
- Import `v2_probe` from nothing in the pipeline.
- Add no test that calls the real Kalshi API.
- Change the fee formula only in both `fee_per_pair_approx()` and `fee_leg_exact()`.
- Never charge a leg the other leg's fee multiplier, and never leave a fee call to the multiplier's default; add a multiplier to `config.CONFIRMED_FEE_MULTIPLIERS` only on fills Kalshi charged that match it to the cent.
- Keep the fee in Kelly's denominator, apart from the reported `profit_ratio`.
- Never price a model-mode pair at a k: no fallback to the run's k or a table, never trim or add to a lone leg in model mode, and let no run in model mode trade a file `model_live.load_pinned_model` has not passed (DR-82).
- Read a live toggle only through `config.LiveSettings`, and give no internal helper a default `settings`; every live call passes `k` and the Kelly fraction explicitly (`time_series_profit_prob(k=None)` and `max_affordable_pairs(fraction=None)` read config.py), and a one-run override is a `main.py` flag, never a patched constant.
- Price the time-series forecast at the mid spread only, and keep `compute_trade` refusing a time-series pair with no usable mid spread.
- Keep enrichment's fail-closed reference, both crossed-book guards, the backtest's crossed-Monday skip, the fee truncation (`scanner._levels_with_edge_after_fee`) in both enrichment and `validate_pair_price`, and the `round(1 − k, 12)` in `config.max_kelly_fraction`.

---

## Run Commands

All commands run from the **repo root**. `docs/claude/run-commands.md` has every command, every one-run override and what each run logs.

```bash
# One-time setup (Python >= 3.11)
pip install -e ".[dev]"

# Tests and lint (CI runs both on every push to main and every pull request)
python3 -m pytest tests/
python3 -m ruff check kalshi_betting/

# Sandbox simulation with a virtual $1k balance (dev never submits orders; --dry-run matters only in prod)
python3 -m kalshi_betting.main --mode dev --sandbox-balance 1000
python3 -m kalshi_betting.main --mode dev --dry-run

# Production trades real money, from the saved live defaults (live_defaults.json): with none
# saved, a refused file or one an older version saved, every live run exits 2. One run that
# sends orders at a time on this machine (another holding the live-run lock: exit 50)
python3 -m kalshi_betting.main --mode prod
# Production discovery only, no orders
python3 -m kalshi_betting.main --mode prod --dry-run

# Backtest from a start date, starting from the account's value now (or --balance 10000)
python3 -m kalshi_betting.backtest --start-date 2024-01-01
# Rebuild the backtest dashboard from the last run's saved sweep, without a backtest
python3 -m kalshi_betting.backtest --dashboard-only
# Rebuild the Data page from the cache
python3 -m kalshi_betting.eda

# Scheduler daemon (prod every hour 01:00-23:00 Pacific, on the host's clock, config.SCHEDULER_RUN_TIMES)
python3 -m kalshi_betting.scheduler

# The dashboard (Portfolio, Backtest, Trading, Scheduler, Data, Pairs and Models tabs, and Run once a run starts) and the
# defaults server, whose pages (the Trading and Run tabs) save the live defaults every live run
# trades and can start real-money runs
./start_dashboard.sh [--seed] [--no-browser]

# Live check of the V2 order mapping (about 1c of real money; the user runs it). --step yes-close
# must PASS before selling or rebalancing is turned on. It holds the live-run lock while it runs
python3 -m kalshi_betting.v2_probe --ticker <TICKER> [--step no-mapping|unfillable-ask|yes-close|transfer] [--dest-shard N] [--yes]
```

---

## CI and Tests

CI (`.github/workflows/ci.yml`) runs ruff and pytest on every push to `main`, and on a pull request unless its size gate skips them (small one-file changes, for example); both must pass. The tests run as four parallel parts (`tests/ci_parts.py`), and the required check `Test (pytest)` passes only when every test ran in one of them. Tests run offline against `MagicMock` clients, and `tests/conftest.py`'s autouse fixtures keep every test off the real live defaults, caches, logs and Kalshi. Do not bump the `kalshi-python-sync==3.2.0` pin (3.13.0 needs Python 3.13 and breaks CI), and keep `pyproject.toml`'s package-discovery table. Some tests read these notes, so editing a sentence can fail them; they read this file and every file under `docs/claude/` as one text (`tests/claude_docs.py`), so moving a paragraph between those files does not. Details are in `docs/claude/ci-and-packaging.md`.

---

## Credential Setup

Two files must exist in the **repo root** (not committed — in `.gitignore`):

**`secrets.json`** — API key IDs:
```json
{
  "Kalshi-api-key": "your-prod-key-id-here",
  "dev_api_key": "your-sandbox-key-id-here"
}
```
The `dev_api_key` field is optional; if absent, `auth.py` falls back to `Kalshi-api-key` for sandbox mode.

**`kalshi_private_key.pem`** — RSA private key for production signing.
**`kalshi_demo_private_key.pem`** (optional) — RSA private key for sandbox. Falls back to the prod key if absent.

`PROJECT_ROOT` in `config.py` is derived from `__file__` and always resolves to the repo root, so credentials must live there.

---

## Documentation Standards

**Write code comments, docstrings, commit messages, pull requests and GitHub replies so someone who has not read the code can follow them.** Use plain words and short sentences. Spell out each abbreviation and give each project term's plain meaning the first time (`kalshi_betting/glossary.py` has the dashboards' wording). Name a function, constant or file only where the reader needs it to find or check something, with its job in words beside it, and give every number its unit. Comments and docstrings say what the code does now and how it fits the rest, never its history (that goes in the commit message and the pull request). A commit or pull request title says what changes as a user would see it. A pull request description follows `.github/pull_request_template.md` (What changes, Why, Real money, How it works, Checked); its first three sections name no code and say plainly whether real money is affected. The full guide, with examples, is `docs/claude/writing-for-people.md`.

**Every file must have a header comment block** at the top (after the shebang/encoding if any) following the pattern already established in every module:
```python
"""
File: filename.py
Author: <name>
Last edited by: <name>

Purpose:
    One plain paragraph: what this module does, why it exists and where it
    fits in the bot.

Dependencies:
    What it imports from the project and what imports from it.

Notes:
    Any non-obvious constraints, SDK quirks, or gotchas specific to this file.
"""
```

**Every function must have a Google-style docstring** matching the existing style:
```python
def my_function(arg: type) -> ReturnType:
    """
    One-sentence summary of what the function does.

    Longer explanation if the logic is non-trivial, in plain words: what
    the function is for, who calls it, what it relies on and what it
    promises.

    Args:
        arg (type): Description. Include valid range if numeric.

    Returns:
        type: Description of what's returned and when.

    Raises:
        ExceptionType: When and why this is raised.
    """
```
Functions that return `None` only on failure should document that: `Returns None if <condition>.`

**Every cross-module function call must have an inline comment** explaining the *why*, not just the *what*, in plain words. The existing codebase already follows this for critical calls (see `main.py` and `strategy.py`):
```python
# Price each pair from its order book, up to what one trade's budget could buy
candidate_pairs = enrich_with_orderbook_prices(
    client, candidate_pairs, portfolio_value_cents, settings=settings,
    cash_cents=cash_cents,
)
```
Single-line calls to stdlib or well-known helpers (e.g. `logging.info(...)`, `sorted(...)`) don't need comments unless the arguments are surprising.

**Update the README, the guide in `docs/guide/`, the notes in `docs/claude/` and all relevant comments whenever a change affects behavior.** `README.md` is a short overview for people; the guide's pages hold its detail (strategy, setup, live trading, backtest, scheduler, architecture). Keep both free of secrets and of the real account's figures (balances, deposits, credits, holdings): use made-up example amounts. Specifically:
- If you add, remove, or rename a module: update the Module Dependency Graph and module table in `docs/guide/architecture.md` (and README.md's short module table), the module's row in the `docs/claude/module-map/` file for its area, and `docs/claude/module-map/dependencies.md`.
- If you change a constant in `config.py`: update the comment explaining the constant's purpose and rationale.
- If you add a new CLI argument to `main.py` or `backtest.py`: update the guide page for its area (`docs/guide/live-trading.md` or `docs/guide/backtest.md`; README.md's short Run commands only for a command most readers need) and `docs/claude/run-commands.md` (and this file's short list only when every session needs the command).
- If you change the data flow of the live or backtest pipeline: update the corresponding ASCII diagram in `docs/guide/architecture.md`.
- If you change function signatures or behavior: update the docstring in the same commit, not as a follow-up.

**Record detail in `docs/claude/`, never in this file.** A new gotcha, decision record, measured figure or recorded residual goes into the `docs/claude/` file for its area, one paragraph per line, and a new file there goes into this file's index. Change this file only when a rule every session needs changes, and then change its short form here and its full text in `docs/claude/` in the same commit. Never name a notes file `CLAUDE.md` and never put one under `.claude/rules/` (either is loaded with every request, which is the cost this split removed), and never `@`-import one. `tests/test_claude_docs.py` fails when this file passes 40,000 bytes, when a file under `docs/claude/` is missing from the index, or when the index names a file that does not exist.
