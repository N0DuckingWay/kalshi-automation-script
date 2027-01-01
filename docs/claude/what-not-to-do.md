# What not to do: the full rules

These are the rules no change to the bot may break, each with its reason, what goes wrong without it and its exceptions. The bot trades real money, so read this page in full before you change trading, fee, sizing or order-submission code. `CLAUDE.md` holds the short forms.

A tag such as DR-80 or SW-13 names a recorded finding that the code and tests cite.

## In this file

- [Orders and unwinding](#orders-and-unwinding)
- [Sizing and fees](#sizing-and-fees)
- [The chance a pair pays](#the-chance-a-pair-pays)
- [Finding pairs](#finding-pairs)
- [Ladders and held pairs](#ladders-and-held-pairs)
- [Selling and trimming](#selling-and-trimming)
- [What a run may buy](#what-a-run-may-buy)
- [Live settings](#live-settings)
- [The dashboard and the defaults server](#the-dashboard-and-the-defaults-server)
- [Files, imports and processes](#files-imports-and-processes)
- [Tests](#tests)

## Orders and unwinding

A pair is two fill-or-kill orders: the NO leg on the later contract (`market_b`) goes first, then the YES leg on the earlier one (`market_a`). "Unwinding" means buying the NO leg back when the YES leg did not fill.

### Do not bypass the rollback in `trader._execute_one`

- **The rule:** when the YES leg is confirmed unfilled after the NO leg fills, attempt the unwind immediately. Without it the account holds an unhedged one-sided position on `market_b`.
- **Confirmed, not guessed:** a YES leg is confirmed unfilled by a clean fill-or-kill rejection, or by an error after which the position reading that decides shows no change.
- **Judge an unclear leg only by its position delta:** that is the change in the account's position across this order, never what the account holds. A buy leg's reply is unclear when `trader._v2_fill_status` raises. A full fill doubted only by its status, or by a second count field that cannot be read, is taken at its count with a WARNING (SW-07).
- **Which reading decides (DR-63, SW-12):** a reading that shows no change, or that is not a finite number (SW-06), is read again after pauses of 1, 2 and 4 seconds, stopping at the first reading that moved or failed. The last reading decides. If it failed or is not a finite number, the latest finite re-read decides, and only if it is unchanged.
- **Never the first reading:** a leg is called unfilled only on an unchanged reading taken at least one pause (1 second) after the order, because Kalshi's positions list can lag a fill.
- **Unclear means `manual_review`, with no order sent:** this applies when the position could not be read (a failed lookup, or a reading that is not a finite number, with no finite re-read before it), or when it moved by an amount the order cannot explain, even if only a later re-read shows that move.
- **Why no unwind then:** after the YES leg, an unwind could reverse a real fill. After the NO leg, a reduce-only unwind of a position this order may not own could close an unrelated holding. Do not add an unwind for an unknown NO leg.
- **Never send a pair whose starting positions could not be read (SW-13):** if either market's starting read failed or is not a finite number (`trader._position_unread`), the pair ends `failed`, with nothing sent and no place taken on the write pacer. The delta of the leg on that market could never be worked out.
- **The unwind's count is never a position read:** the first unwind's count is always `no_leg.count`, and its one follow-up's is the rest that the first unwind's reply names (`trader._unwind_fill_count`). Together they never close more than `no_leg.count`. On a market the account held before the pair (an add-on), that count and the confirmation are what keep the unwind off the older contracts.
- **Keep `trader._add_on_mismatch`:** it sends an add-on only while both markets still hold exactly the pair it adds to.

### Do not add retry logic to order submission

- **The rule:** `trader._submit_order_v2`, `trader._submit_sale_v2` and `trader._execute_transfer` (the collateral transfer) each send their POST once, through `_http.signed_request_json`.
- **What goes wrong:** a retry after a fill-or-kill rejection could buy the NO leg twice at different prices and leave it unhedged. A resent sale could sell twice. A retried transfer moves the money twice.
- **Keep the retries on `trader._position_count`:** it is a read-only GET and cannot duplicate a trade. Without the retry, one passing HTTP 429 turns an outcome that could be settled into a rollback or `manual_review`.
- **The one stated exception is the unwind's follow-up, and it is not a retry:** when the first unwind's reply says it closed part of `no_leg.count`, or none, as a whole number of contracts, `trader._rollback_no_leg` waits `config.UNWIND_REMAINDER_PAUSE_SECONDS` (1 second) and sends exactly one more unwind for exactly the rest. It is a new order with its own `client_order_id` and its own pacer place.
- **Limits on the follow-up:** never a third unwind. Never one after a reply that raised for any other reason, or whose fill count is missing, fractional or out of range: a follow-up sized as if nothing had closed could close an add-on's older contracts. Never one sized from a position read. `_rollback_no_leg` calls `_send_unwind` at two sites, outside any loop, and `_send_unwind` calls `_submit_order_v2` once.
- **The write pacer is not a retry:** `trader._ORDER_WRITE_PACER` is exactly one place before the one POST (`acquire`, `acquire_hedge`, or a held write's `send` through `_PairWrites`). Never put it in a loop around the POST, and never let it be a reason to send again after a 429.
- **A held write counts against the bucket until it is sent or released:** the bucket refills only to `burst` minus the held writes. That cap is the only thing that keeps a YES leg sent late inside the write limit.
- **Keep the connection library's retry setting in `auth.build_client`:** never put POST in `allowed_methods`; keep `other` and `status` at 0, `redirect` False and `total` None. With its own default, urllib3 re-sends a POST up to 3 more times when a TLS error hits the reply's status line or headers. Pinned by `tests/test_auth.py::TestClientSendsEachRequestOnce`.
- **Keep the TLS-handshake wrapper (`auth._HandshakeCheckedConnection`):** raise `_http.TLSHandshakeError` only from the handshake, before any byte of a request is sent. urllib3 opens a new connection for a POST after that error.
- **Keep the time limit and the reset on close:** `auth._limit_request_time` gives every request without a limit of its own `config.KALSHI_REQUEST_TIMEOUT_SECONDS`, because the SDK's default waits forever. The `SO_LINGER` socket option (on, 0 seconds) means nothing of a request the bot gave up on is still sent after the connection closes. Both are pinned by `tests/test_auth.py::TestEveryRequestHasATimeLimit`.
- **Test the rule per function:** check the three submission functions, the functions that call `_submit_order_v2` (`_execute_legs`, which `_execute_one` runs for the two buy legs, and `_send_unwind`) and `_rollback_no_leg`. Never write it as "`trader.py` must not import `api_call_with_retry`", since the position reads need it.
- **Pinned by** `tests/test_trader.py::TestTheUnwindsOneFollowUp::test_the_unwind_code_sends_at_most_two_orders`.

### Do not move the 12-cent loss cap back onto the unwind order

- **The rule:** the unwind of a filled NO leg is a `reduce_only`, `immediate_or_cancel` YES bid at the top of the NO leg's own price grid (`trader._v2_top_of_grid_price`: 0.99, 0.999 or 0.9999). It buys back from every seller, whatever the price. The follow-up is sized only from a reply that states a whole-number fill.
- **Why this order type:** Kalshi's V2 orders have no market type, and `reduce_only` allows only `immediate_or_cancel`. The bid is a ceiling, not the price paid: the exchange fills the cheapest asks first, each at its own price.
- **What goes wrong with a capped unwind:** on 2026-12-02 (KXGOVTFULLFUND) the unwind was capped at $0.89, 12 cents of loss on a $0.23 NO. Only 6 YES contracts were for sale under that, so 133 of 139 NO contracts stayed open.
- **Where the 12-cent bound is instead:** on the size (DR-80, [the sizing rule](#do-not-size-a-trade-past-what-its-unwind-could-buy-back)). A book that holds still between the two legs closes within 12 cents. A book that moved closes at whatever it costs.
- **The cost of this choice:** the worst case per unwound contract is its NO price less one tick of the market's grid (1 cent on a whole-cent market), plus fees. That is about what the NO leg loses if held to a losing settlement, but the unwind locks the loss in.
- **What stays open is reported:** anything still open after the one follow-up is `rollback_failed`.
- **The V2 probe sets its own price:** `v2_probe._no_close_body` sets the same top-of-grid level itself, so the probe's close never depends on how the unwind builder prices. Read "V2 order semantics" in [orders-and-v2.md](known-gotchas/orders-and-v2.md) before you change either.

### Never hardcode `market_a` as the NO leg

- **The rule:** never write `spec.pair.market_a` as the NO leg, or NO as `market_a`'s side, anywhere. The NO leg is `market_b`, the later contract.
- **The only sources:** `config.TIME_SERIES_LEG_SIDES`, read through `scanner.leg_sides`, `scanner.leg_prices` and `trader._ordered_legs`, says which side each leg buys, which price it pays, and which leg is sent first and unwound.
- **Time-series pairs only:** all three raise `ValueError` for any other pair type rather than give it sides. Only a bug can hand them one, since every place a pair comes in refuses other types first.
- **More detail:** "Time-series legs and submission order" in [pair-finding.md](key-patterns/pair-finding.md).

## Sizing and fees

### Do not size a trade past what its unwind could buy back

- **The rule (DR-80):** every trade buys at most as many contract pairs as the later market's sellers could close within the loss cap, and this check must not fail open. The unwind order bids at the top of the grid, so this bound on the size is what keeps a normal unwind within 12 cents.
- **What goes wrong:** with only 6 contracts for sale within the cap, a trade of 139 pairs cannot be unwound within it (the 2026-12-02 case [above](#do-not-move-the-12-cent-loss-cap-back-onto-the-unwind-order)).
- **What counts as within the cap:** YES asks at or under `1 − (NO price in cents, rounded UP to a whole cent, − ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT) / 100`. Always round up, never to the nearest cent. A NO leg filled at 0.56 and 0.57 averages 0.565, and must not be sized for sellers whose buy-back loses 12.5 cents.
- **At the sizer:** `strategy._evaluate_size` refuses any size `n` for which `scanner.unwind_reach` is below `n`, right after the reachable-depth check (TS-08). It uses the NO price that `n` itself pays, never enrichment's average over `max_contracts`. It is the backstop for the size search in `strategy._solve_marginal_size`.
- **Just before the order:** `scanner.validate_pair_price` re-reads the book and drops the trade, with a WARNING, when the fresh sellers hold fewer contracts than the NO leg's count. It uses `leg_prices(spec.pair)`, the price the trader sends. A trade that passes logs an "Unwind reach" INFO line.
- **Read the right book:** the sellers are the later market's NO bids, turned into YES asks (`scanner._no_leg_yes_asks`). That market's YES bids feed the NO leg and are the wrong book. Market A's bids are the wrong market.
- **`None` and `()` differ:** enrichment writes the sellers on `CandidatePair.unwind_levels`. `None` means no book was read and skips only the sizer's check; the check before the order is always made. `()` means no sellers, so no size fits. Never read `()` as "unknown" or `None` as "no sellers".
- **One home for the arithmetic:** the 12-cent arithmetic is written once, in `scanner.rollback_floor_cents`, with `unwind_loss_cap_price` and `v2_top_of_grid_price` beside it, since `scanner.py` may not import `trader.py`. `trader.py` reads none of the loss-cap arithmetic; `trader._v2_top_of_grid_price` is only another name for scanner's function.
- **The backtest follows without code of its own:** it prices through `scanner._enrich_pair` over modeled books that include market B's NO bids, and sizes through `compute_trade`. A thin later book shrinks or refuses a backtest trade exactly as live.
- **Pinned by** `tests/test_strategy.py::TestUnwindReachSizing`.

### Do not size on a positions value the held contracts cannot back

- **The rule:** `main._checked_positions_value` is the one check. Kalshi's value of the open positions, when above 0, counts only when it is at most `config.CONTRACT_PAYOUT_DOLLARS` ($1) times the contracts held. The positions listing must have been read to its end, with every count readable. A value of 0 is always kept, since it adds nothing. After a live run's sales, the contracts those sales sold count too, since the value may not have caught up.
- **After a live run's sales:** the value is also refused when the positions listing does not yet show a sale, when the value is not below the one kept before the sales, or when none was kept before them.
- **What a refused value does:** the run sizes on the cash alone and adds to no held pair. At the start of the run it also applies the $50 minimum (`config.MIN_BALANCE_CENTS`) to the cash again; after the sales it does not.
- **More than the listed contracts can be worth:** a value over that bound at either check, at the start or after the sales, also means no time-series pair that run (exit 40; see [the ladder rule](#do-not-let-the-one-open-trade-per-ladder-rule-fail-open)). This holds even when the other check passes, or when the WARNING gives another reason for the refusal.
- **Where the WARNINGs go:** keep this check's WARNING in the check, which `_run_prod` calls once it has read the positions, never in `_bankroll_cents` (a test pins that function's WARNINGs exactly). Keep the low-cash WARNING after the check, so it describes the value the run sizes on.

### Do not change the fee formula in one place only

- **The rule:** update both `fee_per_pair_approx()` and `fee_leg_exact()` in `config.py`. The first filters pairs and the second validates trades, and the backtester uses both.

### Never charge a leg the other leg's fee multiplier

- **The rule:** each leg's fee uses its own market's multiplier, and every fee call names it. Never leave a call to the multiplier's default.
- **Mind the order of the legs:** `fee_per_pair_approx`'s `multiplier_a` goes with its `price_a`, market A's in market order (`scanner.leg_fee_multipliers`). Code in submission order (the NO leg first, which is market B) or in side order maps each leg to its own market.
- **Adding a multiplier:** add one to `config.CONFIRMED_FEE_MULTIPLIERS` only on fills Kalshi charged that match it to the cent.

### Do not take the fee out of Kelly's denominator

- **The rule (DR-62):** Kelly's `b` divides by `price_a + price_b + fee_per_pair_approx(...)`, the dollars a losing pair forfeits, in all three sizers: `strategy._evaluate_size` (`kelly_b`), `backtester._simulate_at_discount` (`kelly_b_entry`) and `dashboard._kelly_fraction` (`b`).
- **What goes wrong:** without the fee, the modeled expected value is too high by exactly the chance of losing times the fee, so a Kelly share above 0 no longer means a positive expected value.
- **How far the guarantee goes:** even with the fee, a share above 0 means a positive expected value only under the approximate fee. At single-digit contract counts the exact fee, rounded up, can still leave an accepted trade slightly negative. Never state the guarantee without that qualifier.
- **Keep it apart from `profit_ratio`:** the ratio without the fee is the reported return on contract cost, and it feeds `select_portfolio`'s ranking key. They are two quantities with two names on purpose.

### Keep enrichment's crossed-book guards and fee truncation

- **Do not restore the scan-time `pB` fallback:** for a time-series pair, enrichment takes the later market's YES ask (`pB`) from the book it has just read and drops the pair without it, never falling back on the price the scan saw.
- **Do not delete a crossed-book guard (DR-78):** enrichment has one for the later book and one for the earlier book, and the backtest's Kelly gate skips a Monday whose quotes are crossed (a YES ask below the same market's YES bid).
- **Why:** that fail-closed price and these guards keep every pair's Kelly share under `1 − k`, at the pair's own k. That makes `config.max_kelly_fraction`, which bounds how deep a book is read, a true bound once the per-trade cap is lifted. The forecast reads both books' midpoints. A crossed book can put the mid spread at or below what a winning pair nets after fees, where Kelly reaches `1 − k`.
- **At a k of 0 only the size cap holds back the Kelly share:** a per-category k cell of 0, which only a table can give, makes the share exactly 1. The cash, the order books and the unwind limit (DR-80) still limit the trade.
- **Which k the bound reads:** the run's k; with a k table or K by days on, the smallest k the table gives. In model mode it reads 0, because a model's k is always above 0 but its smallest value is not known before the pairs are scored. The size cap is then the only bound on how deep a book is read, though each pair's own share still stays under 1 − its own k.
- **Do not drop the fee truncation:** `scanner._levels_with_edge_after_fee` belongs in both enrichment and `validate_pair_price`. In enrichment, with the tier floors off (a floor of 0), it stops levels with no edge from being averaged into a pair and getting it dropped (#51). In `validate_pair_price` it is the only re-check of the edge before the order once the price-sum ceiling is 1.0.
- **Keep the `round(1 − k, 12)` in `max_kelly_fraction`:** in floating point, `1 − 0.8` is `0.19999999999999996`.

## The chance a pair pays

The forecast is `1 − k × mid spread` (`config.time_series_profit_prob`), where the mid spread is the later market's midpoint less the earlier one's.

### Do not price the forecast at anything but the mid spread

- **The rule (DR-78):** never price it at the fills, at the prices a trade paid, or at the gap between the YES asks. The fills set only the cost, the fees and Kelly's `b`.
- **Where each reader gets it:** the live sizer reads `scanner.pair_mid_spread` (`CandidatePair.mid_spread`, which enrichment writes from the tops of the books). The backtest's gate reads `config.time_series_mid_spread` of each Monday's quotes, and the dashboard's scatter reads it of each trade's entry quotes.
- **Measure k on the same basis:** the measured k (`k̂`) divides by the mean mid spread at each pair's first qualifying Monday (`backtester._interval_calibration`), and the dashboard's spread calibration scores each trade's entry mid spread (`dashboard._spread_observations`). Both must describe the quantity `k` multiplies.
- **No usable mid spread means no trade:** keep `compute_trade` refusing such a pair. Otherwise the forecast's clamp at zero would size it as riskless.
- **Pinned by** `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_the_forecast_reads_the_midpoint_spread`.

### Read a pair's k only through `config.pair_interval_discount`

- **The rule (DR-81):** in live code and in the backtest, this one function gives the k a time-series pair is sized, added to or trimmed at. A pair it gives no k is not sized, added to or trimmed. With one rule, the sizer, an add-on, a trim and the sell warning never read one pair's k differently.
- **With every option off:** the run's k (`settings.interval_discount`).
- **With per-category k on:** the k that the run's table (`LiveSettings.category_k`: the saved one, or one given with `--category-k`) holds for the pair's Kalshi category in the band of its mid spread (`KTable.lookup`). A cell with too few candidates, or a category the table lacks, takes its band's k. A band with none takes the overall k. A pair with no category (its series is not in Kalshi's `/series` listing) or no band (no usable mid spread) has no k.
- **With K by days on (`LiveSettings.k_by_days`):** the k of the group that the pair's days between deadlines fall in, and none when the days cannot be read or are over 31. Every reader hands over those days (`gap_days`, no default), counted only by `scanner.pair_gap_days`. See [pair-choice-and-k-by-days.md](known-gotchas/pair-choice-and-k-by-days.md).
- **In model mode:** the k comes from the pair's model probability ([the next rule](#never-price-a-model-mode-pair-at-a-k)).
- **Never fall back to the run's k:** while a table is on, the run's k is kept but unused. With no category listing at all, a run buys, adds to and trims nothing. Falling back to it, or to `config.py`'s, would size a pair at a k nobody chose for it. Each refused pair gets its own log line, listed in [per-category-k.md](known-gotchas/per-category-k.md).
- **Live readers:** the sizer reads it through `strategy.pair_k`, once per pair in `compute_trade`, for a new pair and an add-on alike, and hands that k by keyword to every size it checks and to the trade. A Kelly trim reads it through `config.held_pair_kelly_prob`, at the mid spread of the same four asks it prices the chance at. The sell warning (`config.rebalance_change_warnings`) reads it cell by cell.
- **The one other reader of a cell:** the log wording (`config.pair_k_text`) looks the cell up itself, and `tests/test_config.py::TestPairKText` holds the k it names equal to the rule's.
- **In the backtest's simulation:** `backtester._simulate_at_discount` reads the rule at the settings of the day it acts on (`settings_on(day)`: the simulation's own, with that day's table in them), never at settings built elsewhere. The Kelly gate reads it at each candidate Monday, the sizing through `_size_trade`, and the trims through `_kelly_trim`, which takes that day's settings and never a bare k.
- **A backtest day with no table:** it buys, adds to and trims nothing.
- **The book-depth bound is not a pair's k:** `config.max_kelly_fraction` is one bound for every pair of the run and reads the table's smallest k, so no book is read too shallow for its pair's k. Keep that: the user chose it over a bound at each pair's own k.
- **Pinned by** `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_each_pair_is_sized_at_its_own_k`.

### Never price a model-mode pair at a k

- **The rule (DR-82):** in model mode (`LiveSettings.model`, which names one trained model file) each time-series pair is priced at the model's chance `p` that it pays. Its k comes only from `config.pair_interval_discount` handed that chance. The result is `config.model_interval_discount`, (1 − p) ÷ mid spread with no upper limit, so the sizer and the trim price the pair at exactly p.
- **Where p comes from:** `CandidatePair.model_p` for a purchase or an add-on, `config.ModelScore.p` for a trim, and a model replay's forecast for that day in the backtest.
- **No score means no action:** a pair with no score, or whose score or mid spread gives no k, is not bought, added to or trimmed, and gets its own log line. Never fall back to the run's k, to a per-category k table or to `config.py`'s k: that would size the pair at a chance no model gave it.
- **A trim needs fresh quotes:** a live trim uses a score only while `config.quotes_held` finds the four asks and their mid spread within 2 cents (`config.MODEL_MAX_QUOTE_DRIFT`) of those the model scored.
- **Never trim or add to a lone leg in model mode:** a lone leg is the later market of a pair whose earlier market paid out $0. The models score a pair from both markets' quotes. This holds live (`seller.plan_trims`, `seller.plan_add_ons`) and in the backtest's model replays.
- **Never trade an unchecked file:** every run in model mode, real-money and scheduled runs included, loads the pinned file through `model_live.load_pinned_model`, right after `main()` resolves the settings and before every run mode. It checks the file's fingerprint, library versions and column list, and the run exits 2 when they do not match.
- **More detail:** "Model mode (DR-82)" in [pair-data-and-models.md](known-gotchas/pair-data-and-models.md).
- **Pinned by** `tests/test_strategy.py::TestModelModeSizing` for the price and `tests/test_main.py::TestModelModeLoads` for the file check.

## Finding pairs

The live finder is `scanner.find_time_series_pairs`. The backtest's finder is `backtester._extract_pairs`, with `backtester._find_entry` choosing the entry days. A pairing rule on one path only makes the backtest measure a different strategy from the one that trades.

### Do not describe, price or pay a fourth settlement cell

- **The rule:** a time-series pair settles in one of three ways. A=YES with B=NO is impossible for two cumulative deadlines, so no table, docstring, log line or document may give it a payout of any kind. The backtester excludes and counts such a record as a premise violation.
- **What the three cells pay:** no cell pays both legs. `backtester._settlement_receipt` pays one leg in two of them and nothing in the third, when the event happens between the two deadlines.
- **Other pair types:** `_settlement_receipt` raises `ValueError` for them. No simulated trade gets there, since the backtest refuses every record that is not time-series.

### Do not apply the one-series rule on one path only

- **The rule (DR-02, SW-03):** two markets on two events of one series (`scanner._same_series`) are refused when their wording is identical, or when their event titles match once dates and years are stripped. Do not replace this rule with a close-time gate.
- **Why:** two events of one series are two instances of one recurring fixture (two ball games, two 15-minute price windows, two weeks of "What will Trump say this week?"). Each has its own window, so they are never one question at two deadlines.
- **Why identical wording is not enough:** two weekly events whose market titles differ only by "before <date>" read as two cumulative deadlines 7 days apart, though the earlier week is not inside the later one.
- **Keep the order of the tests:** `_identical_wording` comes before the cumulative-deadline wording check, and the event-title test (`scanner.same_event_title`) comes after it. Each refusal is counted on its own log line, so the title line counts only pairs worded as two cumulative deadlines, and the three wording lines (DR-72) keep their meaning.
- **The backtest mirrors both tests in the same places:** `_identical_wording_dicts` before its wording check and `_same_event_title_dicts` after it, each with `_same_series_dicts`.
- **The accepted cost:** pairs are grouped by event title, so the rule refuses every pair on two events of one series, genuinely nested ones included (`KXDEFAULT-26DEC31` and `-27DEC31`). That is a missed trade, never a wrong one. Two different series that ask one question still pair.
- **Why closeness in time is no substitute here:** when measured, identically worded pairs outside the combo markets settled alike 96.3–98.2% of the time at every close gap, while combo pairs closing 96 seconds apart still disagreed 13.8% of the time. That verdict is about two events of one series only.
- **Pinned by** `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_both_finders_apply_the_one_series_rule`.

### Do not let a snapshot pair through on either path

- **The rule:** `scanner.cumulative_deadline_pair` (over `scanner.deadline_profile`) must gate both finders. A snapshot pair asks about a price ON a date, not BY a date. The two paths share one helper and differ only in how they read a market's fields. If only the live path had the gate, the backtest would replay the defect instead of detecting it, as happened with cross-strike pairs (DR-01) before the paths shared one grouping key.
- **Fail closed:** wording that names no deadline is refused. Buying YES on the earlier contract and NO on the later has no premise unless the earlier deadline lies inside the later one.
- **Do not move it into `backtester._can_ever_enter` for speed:** that function decides which markets the settled-market cache keeps and is named by `config.SETTLED_PREFILTER_CACHE_TAG`. The rule there would silently corrupt every assembled cache.
- **Do not merge its phrasing tables into `_DATE_PATTERNS`:** one erases dates, the other reads the preposition around them.
- **Scope:** the rule is for time-series pairs only.
- **Pinned by** `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_both_finders_apply_the_cumulative_deadline_rule`.

### Do not order or tier a same-event ladder on `close_time`

- **The rule (DR-73):** two contracts of one event that differ in deadline (a ladder) are ordered by the deadlines their wording states (`scanner.stated_deadline`) and gapped by `scanner.same_event_ladder`. That stated gap chooses the minimum-spread tier, is checked against `MAX_DEADLINE_GAP_DAYS` (31 days) and travels on `CandidatePair.stated_gap_days`. Read it downstream only through `scanner.pair_gap_days`.
- **Why:** a settled event closes every rung together. In the archive, 681 of 1,821 same-event pairs have a close gap of zero days, and 13 are in the wrong order by their recorded close. `close_time` would silently move such a pair from the 0.70 price-sum ceiling to 0.85, or swap its legs.
- **Both paths, one switch:** the rule gates `scanner.find_time_series_pairs`, `backtester._extract_pairs` and `backtester._find_entry` on the same `TIME_SERIES_SAME_EVENT_LADDERS`. Otherwise a live run with ladders would be measured by a backtest that refuses every same-event pair.
- **Never gate on `event_ticker` equality alone:** that would hand ladder treatment to any caller, whatever the switch says.
- **Patch the module's own copy:** each module binds the constant by value and reads it when called. A test or harness patches `scanner.`, `backtester.` or `backtest.`, never `config.`, which none of them reads.
- **Fail closed at every step:** refuse the pair on an empty shared event ticker, identical wording, wording that is not two cumulative deadlines, a deadline that names no calendar day, fields that name different days, both rungs naming one day, or a stated gap over the cap.
- **Test `is None` and `is SAME_DAY`, never truthiness:** `SAME_DAY` is a non-empty string.
- **Pinned by** `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_both_finders_apply_the_same_event_ladder_rule`.

### Do not write a second copy of the stated-deadline check for two events

- **The rule (SW-09):** one function, `scanner.cross_event_deadline_check` (built on `same_event_ladder`), checks a pair on two different events against the deadlines its wording states. Apply it on both paths, and do not work out such a pair's order or gap from its stated days anywhere else.
- **Three callers:** `find_time_series_pairs` calls it after the one-series rule's event-title test and before the close-gap cap, with "A closes strictly before B" as the close order. `_extract_pairs` calls it in the same place with no close order (`None`), because it sorts on recorded close dates. `_find_entry` calls it after it orders the legs on `_maturity_close`.
- **When both stated days can be read, it refuses:** one shared day (`REFUSED_STATED_SAME_DAY`), a stated gap over `MAX_DEADLINE_GAP_DAYS` (`REFUSED_STATED_GAP`) and, when a close order is given, stated days that run against the closes, or closes that tie (`REFUSED_STATED_ORDER`).
- **The one way past it:** a leg with no single readable day (`STATED_DEADLINE_UNREAD`: no day, a date that cannot be placed, or two fields that name different days) lets the pair go on, on its close times alone. It is counted on its own log line, never as a refusal.
- **Such a pair is no ladder:** a pair on two events keeps its close gap for its tier and cap, and never sets `stated_gap_days`, which marks a ladder downstream.
- **The one other reader:** `scanner.held_pair_kind` reads back pairs the account already holds. It applies the same one-day and order tests through `same_event_ladder`, with no gap cap and a stricter rule when a day cannot be read ([below](#do-not-give-a-held-same-title-pair-a-kind)).
- **Pinned by** `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_every_finder_checks_cross_event_stated_deadlines_one_way`.

### Do not change `_DATE_PATTERNS` without its test

- **The rule:** run `tests/test_scanner.py::TestNormalizeTitle` after any change to `scanner._DATE_PATTERNS`. A regression there causes missed pairs or false ones, with no error.

## Ladders and held pairs

A ladder is one question asked at several deadlines. Two markets are on one ladder when they share an event, or ask the same question once the dates are removed (`scanner.ladder_keys`). A lone leg is the later market of a held pair whose earlier market paid out $0.

### Do not let the one-open-trade-per-ladder rule fail open

- **The rule (DR-76):** the account holds at most one open time-series trade per ladder. A held market that `scanner.resolve_held_ladders` cannot identify means no time-series pair that run. Never treat it as on no ladder, and never build its question label without its event title: that label would match none of its siblings.
- **An untrusted positions listing means the same (SW-08):** this covers a listing cut short (at the start, or when read back after the sales), and one whose contracts cannot back Kalshi's value of the open positions. Either may leave out a held market.
- **For an untrusted listing, set `held_ladders = None` after the sale block, never before it:** reading the positions back after the sales rebuilds `held_ladders`. The run then exits 40, or 20 when something also needs a person.
- **Hand `held_ladders` to both `find_time_series_pairs` and `select_portfolio`:** both default to an empty set, so a dropped keyword refuses nothing and says nothing.
- **Keep the order of the steps:** resolve the ladders from the market list before held markets are removed from it. Keep the finder's ladder refusal first, before the contest for the best pair of a question, so a runner-up off every held ladder can still trade.
- **One definition of the labels:** `scanner.ladder_keys`. The backtest labels its markets through it too (`backtester._ladder_keys_dict`), and the rule applies on both paths.
- **Keep the backtest's peak Kelly share complete:** `SweepPoint.peak_kelly_fraction` must cover every Monday a pair may be traded on. A peak read off only the traded, first or last Monday makes the results `CapSweep` shares between size caps silently wrong.
- **Pinned by** `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_the_live_run_refuses_pairs_on_held_ladders`.

### Do not let adding to held pairs fail open

- **The rule (DR-77):** a `HeldPair` comes only from `scanner.held_pairs`; never build one anywhere else. It returns one only when its markets (two for an exact pair, one for a lone leg) are alone on their ladder and every held market's ladder is known. The exemptions in the finder and in `select_portfolio` are safe only because of that.
- **When the finder gets no add-ons:** hand it no `add_on_pairs` from a positions listing that stopped early, or from a run that could not identify every held market. The same holds, when anything is held, for a run whose portfolio value counts only the cash because Kalshi's value of the open positions was unread or refused. `main._run_prod` hands `{}` and logs a WARNING.
- **Add only to pairs that `seller.plan_add_ons` passed:** `add_on_tickers` is built from its result alone.
- **The wait and the minimum price movement fail closed:** a fills list that cannot be read keeps no pair. With a wait set, neither does one that is empty or does not reach back far enough.
- **A pair with a missing fact is left out, and its markets stay blocked:** this covers a last fill, a price then or a price now that cannot be read, and under "Rebalance until" a close date that cannot be read. The last fill is looked for in Kalshi's archive too when the live list lacks it. Never read a missing fact as "rested" or as "no minimum".
- **Keep the three checks on the way to the order:** `pair_held` reads by type, the sides are checked with `HeldPair.matches` after a ladder's legs are ordered, and `trader._add_on_mismatch` checks just before the NO leg.
- **Count the fees paid in a held pair's stake:** `HeldPair.stake_dollars` live, and what each of `held["trades"]` spent in the backtest. The portfolio value leaves those fees out. A stake without them would top a held pair up by about one contract pair on every run it passes, each top-up paying a fee of its own.
- **Read the setting only through `LiveSettings.rebalance`:** a saved file that leaves `rebalance` out reads it as off (`config._OPTIONAL_TOGGLES`), because nobody confirmed a value for it.
- **Never take single values from a saved file of another version:** a file that holds a setting this version does not have is refused whole, like any other bad file. A run trades only settings a person saved under today's names.

### Do not give a held same-title pair a kind

- **The rule (DR-79):** `scanner.held_pair_kind` gives two identically worded markets no kind at all, so live trimming (`seller.plan_trims`) never trims a held same-title pair or a lone leg of one. The bot no longer buys such pairs, but the account may still hold some.
- **What goes wrong:** the two can be different games worded alike (a football and a women's volleyball match). `scanner.leg_sides` raises `ValueError` for such a pair, and nothing can price it: `config.held_pair_win_prob` gives a chance of paying to time-series pairs only.
- **Two held markets that may be one respelled question get no kind either:** that is two markets on two events where either one's stated deadline cannot be read and the two close within `config.HELD_PAIR_CLOSE_GAP_SECONDS` (1 hour) of each other (`scanner.closes_apart`). They could be one same-title pair whose wording Kalshi respelled on one market.
- **Set the fee multipliers early:** keep `main._attach_fee_multipliers` right after the market fetch, before the sale block and the time-series finder. It reads the multipliers that came with the run's one `/series` listing, and every sale's fee and every leg's fee reads them. Pinned by `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_both_run_modes_set_every_fee_multiplier_before_they_pair`.
- **The kind is pinned by** `tests/test_scanner.py::TestHeldPairKind`.

## Selling and trimming

"Selling" is the take-profit rule: a held position that has reached the saved sell level is sold whole. "Trimming" sells the part of a held pair above its Kelly share when rebalancing is on.

### Do not let live selling fail open

- **The rule:** a held market is sold only from a plan. Its ladder must be known, its partner (if any) must be the one paid-out market that fits, and the account must still hold the count the plan was made on (`trader._holding_problem`, read just before the position's first order).
- **What means no sale, with a log line:** an unknown ladder, an incomplete positions listing, a missing book or candle, or more than one possible partner.
- **The count is the plan's, never a position read.**
- **Read the reply with `trader._sale_fill_count`, never `_v2_fill_status`:** a part fill is normal for a sale, and `_v2_fill_status` raises on one.
- **Send it once:** a sale goes through `_submit_sale_v2` once, after one pacer place, and is never retried. Keep the position reads that follow a POST that raised outside the `except`.
- **Round each limit the safe way (`trader._sale_limit`):** the YES ask rounds up, and the YES bid that sells a NO rounds down. Swapping either sells below the lowest bid the plan's walk of the book reached.
- **Keep the arithmetic in the shared functions:** `config.take_profit_reached`, `reached_every_check` and `days_to_maturity`; `scanner.walk_bids`; `historical.usable_candle_ask`, `candle_sale_bids` and `bid_before`. `seller.py` imports only `config`, `scanner` and `historical` from the project, and keeps no copy of the fee, the float tolerance or the candle bid rule.
- **A sale's candle reads touch no cache:** `historical.recent_candles` never reads or writes the candle cache under `backtest_cache/`.
- **The seller reads only its own candle fields:** the end time, both asks and the volume. `recent_candles` also keeps each candle's YES bid and open interest, for the pair database and for live model scoring (`model_live`, only through `pair_features.leg_history`). The seller must not read them.
- **Sell before every purchase:** the markets sold stay blocked from the time-series finder and from add-ons for that run (`test_ast_the_live_run_sells_before_it_buys` in `tests/test_strategy.py`).
- **Pinned by** `tests/test_seller.py::TestIsolation`.

### Do not let live trimming fail open

- **The rule:** a pair or lone leg is trimmed only from a plan (`seller.plan_trims`) made while all of these hold:
  - every held market's ladder is known, and the positions listing was read to its end;
  - the cash on every shard was counted (`AccountBalance.cash_left_out` is empty);
  - Kalshi's value of the open positions was read, kept by the check and above $0;
  - no order rests on the account.
- **Resting orders:** Kalshi holds a resting order's cash in neither its balance nor its value of the open positions. `scanner.get_resting_orders` is read last, and only when the other conditions hold. A list that cannot be read counts as one resting order.
- **Never size a trim on a value that leaves positions out:** `main._run_prod` hands over `checked_value_cents`, never the raw `positions_value_cents`. A trim grows as the value it is sized on shrinks, where a purchase only gets smaller, so a value that leaves cash or positions out would sell too much.
- **What the value is:** the cash plus the larger of Kalshi's value and what the held markets fetch at this run's bids (`scanner.held_positions_bid_value`).
- **When every trim of the run stops:** when one pair alone would fetch more at its best bids than all open positions are valued at, or when the pairs whose books were read would do so together. A held same-title pair stops at its kind, before its books are read, so its bids count only in the value above (at the market list's bids), never in this check.
- **Unreadable means no trim and a log line, never a guess:** the fills list, a book, a best bid a candle could not show, a price then, a pair's kind, or the settlements a lone leg's partner is looked for in.
- **Lone legs:** trim one only when its one paid-out partner is found and that partner's side lost. The partner is read at its settlement price (`config.settled_bids`).
- **The chance of paying comes only from `config.held_pair_kelly_prob`:** it uses the k that `config.pair_interval_discount` gives the pair, at the mid spread of the same four asks. With per-category k on, a pair's category is what `historical.listed_category` files it under.
- **Per-category k never falls back on the run's own k:** with no category listing at all, `plan_trims` (whose `series_categories` has no default) logs one WARNING and trims nothing. A pair whose series the listing lacks has no k and is not trimmed, with its own line. See [per-category-k.md](known-gotchas/per-category-k.md).
- **Model mode:** a trim prices an exact held pair only at the pinned model's score for it (`model_score`, which a production run, real money or dry, fills with `model_live.HeldScorer`), only while `config.quotes_held` holds against the books just read, and never at a k. It trims no lone leg ([the model rule](#never-price-a-model-mode-pair-at-a-k)).
- **The order is a sale order:** the count is the plan's, never read off the account. The limit comes from the lowest bid the walk reached, with one pacer place, one POST, no retry and the reply read by `_sale_fill_count`. `trader._holding_problem` still requires the account to hold exactly what the plan was made on (`SaleLeg.held`) before the first order.
- **Plan trims in the one sale block:** right after the take-profit plans and before any sale is sent, and never for a pair the take-profit rule picked.
- **A pair trimmed in part stays held:** its ladder stays blocked, and it is neither bought nor added to that run. A dry run takes out only what its sales would empty (`main._emptied_tickers`).
- **Read the settings only through `LiveSettings`:** `.rebalance`, `.min_price_move` and `.rebalance_min_days_to_maturity`, never the `config.py` constants.

### Do not count the rebalance wait any other way

- **The rule:** decide the wait before a Kelly trim or an add-on only with `config.rebalance_rested`, from one last-trade day per path. Test a recorded count of days only with `config.rested_days_reached`, the rule that `rebalance_rested` decides through.
- **What the wait is:** whole calendar days between two plain dates, today and `config.trade_day` of the last trade, on the bot's own clock (the zone of `config.SCHEDULED_RUN`). It reads no schedule, so it holds however often a run happens.
- **The last-trade day live:** the day of `seller._last_fill`, for a trim (`_trim_one`) and an add-on (`_add_on_one`) alike. It is the latest fill on either market of a pair. For a lone leg it is the latest fill on its own market or on any market of its ladder in the run's list, since the finder pairs a lone leg only with one of those.
- **The fills list must reach back the whole wait:** `plan_trims` and `plan_add_ons` also ask the rule of the list's oldest fill. Whenever a trim or an add-on reads the fills, the market fetch keeps every market the account has traded, so leaving out unbuyable markets never drops one of these.
- **The last-trade day in the backtest:** `_last_trade_day` (the latest purchase or add-on, or a later trim) in `planned_trims`, and the day `_held_pair_move` or `_lone_leg_move` gives for an add-on.
- **An absence never reads as rested:** no `None`, datetime or missing fill reaches the rule. A pair with no fill in the live list, nor in the archive when the run read it, last traded no later than the live list's oldest fill (`FillTimes.oldest`, which the archive never changes). An empty or too-short list trims and adds to nothing.
- **The price move:** it measures from the same last-trade day as the wait, on each path. It counts a fall as it counts a rise (`config.price_move_reached`), so never compare a signed move. With a minimum set, a price that cannot be read means no trim and no add-on, never "no minimum".
- **The backtest's wait grid (`RebalanceSweep.wait_grid`):** it reuses a run for a longer wait only when every add-on and trim in it came at least that wait after its pair's last trade. It tests each recorded count (`SweepPoint.rebalance_waits`) with `config.rested_days_reached`, never with a comparison of its own.
- **Where the number of days comes from:** a live run reads `settings.rebalance_wait_days`, checked by `seller._rebalance_min_days` before any request, never a constant. The backtest uses the wait the run asked for (`_resolve_rebalance_wait`), or else `backtester`'s own copy of `REBALANCE_MIN_DAYS_SINCE_TRADE`. A test patches that copy, never `config`'s.

## What a run may buy

### Decide the category and tag filter only in `config.trade_filter_for`

- **The rule:** `config.trade_filter(settings)`, which `main._filter_by_category` keeps every pair by, delegates to it, and `dashboard._live_filter_ticks` asks it too. The dashboard script's `atomsOf` is its one twin, held to it by `tests/test_dashboard.py::TestMixedSelection::test_the_page_shows_exactly_what_the_live_filter_keeps`.
- **A tied tag is not a plain tag:** an excluded tag written "Category · Tag" excludes only in its own category. An excluded plain tag excludes under every category; every saved file, flag and scheduled run relies on that. `LiveSettings` must keep refusing an excluded category written as a tied tag.
- **What is not excluded trades:** a category or tag that is not excluded keeps trading, whether or not any backtest saw it.
- **Never guess a missing category:** while anything is excluded, `main._filter_by_category` leaves out, with a WARNING, a pair whose series Kalshi's listing lacks. A guess from the ticker's prefix could trade the pair through the exclusion of its real category or tag.
- **Judge each market by its own series, for either leg:** a market whose own series is in an excluded category or tag, or is not in the listing while anything is excluded, is never bought as either leg. Never judge a market by another market's series.
- **One test, `main._market_exclusion`, in two places:** the market fetch leaves such markets out unless the run holds or has traded them (the `excluded` argument of `scanner.never_paired`). `main._filter_markets_by_category` takes any the fetch kept out of the finder's list, after the held-market drop and before the horizon cap, below every sale, trim and add-on read.
- **Never apply it to sales or trims.**
- **Keep the one WARNING that names the series the listing lacks (`unlisted_out`):** those markets never reach a pair, so nothing else in the log says they were skipped.
- **Never read an old saved `categories` or `tags` as a list to exclude:** those were lists of what to trade. A file that holds either is refused whole.
- **Known difference from the dashboard:** the backtest dashboard files each trade by its earlier market alone. A trade whose later market is in an excluded category or tag counts there and does not trade live. On 2026-12-01 no group of markets asking one question mixed series with different categories or tags.
- **Pinned by** `tests/test_main.py::TestMarketExclusion`.

### Apply "Skip if closing within" only to purchases

- **The rule:** `LiveSettings.buy_min_days_to_close` holds back a new pair or an add-on when either market closes sooner than that many 24-hour spans after the run's one moment (`looked_at`, taken once, as the market fetch returns). Decide it only through `config.closes_far_enough`. Never write a second copy of its arithmetic, count calendar dates, or check one leg alone.
- **It never holds back a sale or a trim:** the held-ladder lookup, `plan_sales`, `plan_trims`, `held_pairs` and `plan_add_ons` read every held market and every market the account has traded, which the fetch always keeps. `sell_positions` sends the sales and trims. All of that sits above the filter in `main._run_prod`.
- **Live site 1, the finder's list:** `scanner.filter_markets_closing_far_enough` runs before `find_time_series_pairs`: in `_run_prod` after the held-market drop and the horizon cap, in `_run_dev` after the horizon cap.
- **Live site 2, the add-on step in `_run_prod`:** right after `held_pairs`, before the drop of pairs already at the size cap and before `seller.plan_add_ons`. This step must not fail open.
- **Live site 3, the market fetch (with `config.LEAVE_OUT_UNBUYABLE_MARKETS` on):** `scanner.never_paired` counts from a moment taken just before the fetch, so no later than `looked_at`, and the filter would refuse every market it names. The fetch still keeps a market the run holds or, when a trim or add-on reads the fills, has traded.
- **It fails closed:** a market whose close is missing or has no time zone is not bought, and the filter's own WARNING counts those markets. A held pair or lone leg with a held market that closes too soon, or is missing from the run's list, is not added to, reads no candles, and stays blocked like any other held market.
- **Read a live run's value only from `settings.buy_min_days_to_close`:** no live rule site names `BUY_MIN_DAYS_TO_CLOSE_DEFAULT` or `BUY_MIN_DAYS_TO_CLOSE_CHOICES` (`main.py` names them only in the flag's help text), so "off" can never read as 7 days.
- **Keep type checks on datetimes out of `main.py`:** it uses the `datetime` class only for `datetime.now(UTC)`, because tests swap `main.datetime` for a clock object that is not a class. The type checks live in `config.closes_far_enough`.
- **A short horizon only warns:** `--max-horizon-days` at or below the minimum is one WARNING, live and in a backtest, never a refusal. A refusal would stop a production run's sales and trims too.
- **Pin the clock in tests:** every test that runs `_run_prod` or `_run_dev` with the setting on pins main's clock (`_Clock` in `tests/test_main.py`), since the recorded markets close on fixed dates. Without that a test starts to fail as today's date nears them.
- **The backtest applies it to its trades only in `backtester._find_entry`:** it is the last test of each Monday checkpoint before the Monday is recorded, with `continue`, so an earlier Monday still enters. With `daily` (a run with the Rebalance family or per-category k's runs) it is also the last test of each day between Mondays before that day is listed under `entry["rebalance_days"]`, so an add-on there is held to the rule too. The run log's skip counts cover Mondays alone.
- **Which close the backtest reads (`_buy_rule_close`):** the scheduled close where the record carries one, else 00:00 UTC of the last day the market's wording includes. A leg with neither is never bought.
- **Never let `_buy_rule_close` or `_wording_close` read the recorded close:** that means `close_time`, a `_parse_iso_*` call, or `_maturity_close` without `scheduled_only=True`. A market whose event happened early closed early, so reading that close reads the outcome. Pinned by `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_the_buy_rule_never_reads_the_recorded_close`.
- **Never move it into `_can_ever_enter`, `_extract_pairs` or `scan_end`:** those keep the recorded close.
- **The backtest resolves its minimum once:** `_resolve_buy_min_days_to_close` does so before any fetch and is the one backtester function that names `BUY_MIN_DAYS_TO_CLOSE_DEFAULT`. `_entries_for_band` reads the value only from `_Candidates.buy_min_days_to_close`.
- **The one exception in the backtester:** `_pair_rules_allow` applies the rule to the made-up purchases the models are compared on (`yardstick_purchases`) and to the hours the Models tab's "My rules" rows count (`_rows_under_rules`). Nothing trades those. It takes each contract to close at 00:00 UTC of its stated deadline's day. No other backtester function names `closes_far_enough` or `_buy_rule_close`, and only `_buy_rule_close` names `_wording_close`.
- **Pinned by** `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_skip_if_closing_within_decides_through_one_definition`.

### Leave a market out of the run's list only through `scanner.never_paired`

- **The rule:** with `config.LEAVE_OUT_UNBUYABLE_MARKETS` on, `scanner.fetch_open_events_with_markets` leaves out only the markets `scanner.never_paired` names, and never one the run holds or has traded.
- **What it names:**
  - a market in an excluded category or tag ([the filter above](#decide-the-category-and-tag-filter-only-in-configtrade_filter_for)), whatever its close;
  - a market whose close was read with a time zone and whose YES ask fails `scanner.actively_priced`, the one price test, which the finder's first filter (`_filter_active_markets`) also asks. It applies to either leg, because that filter tests every market before any are paired;
  - a market whose close was read with a time zone and is too soon by `config.closes_far_enough`, when "Skip if closing within" is set.
- **A market with no close time, or one without a time zone, is never left out for its price or its close:** the finder's and the closing filter's WARNINGs still count it.
- **Markets always kept (`main._markets_always_kept`):** every held market and, when anything is held and a trim or add-on would read the fills (`seller.rebalance_reads_fills`), every market in the account's fills. The fills are read there once and handed to `plan_trims` and `plan_add_ons` (`fills=`).
- **The archive of older fills (`scanner.add_archived_fills`):** it is read there too when a minimum price move is set and a held market is missing from the live fills list. Read it always after the live list, whole and with no market filter, since a lone leg's last trade may be on a ladder market no longer held. Never use it in place of a live list that failed or is empty.
- **An archive not read whole adds nothing:** a pair that only the archive knows is then neither trimmed nor added to. An archived fill is no last trade while a held market of the position has a fill in neither list (`seller._last_fill`).
- **It fails closed by keeping every market:** when the positions list was cut short, or the fills could not be read.
- **A model that reads later deadlines keeps every market:** `main._needs_every_market` does this in both run modes for a model that reads `gap_over_neighbour_pace`. That model compares a pair with contracts at later deadlines, many of which the run would never buy. It would otherwise read "no later deadline" where the pair database it learned from holds one.
- **Count what the fetch read, not what it kept:** the shard coverage check and the blind-run check use `ingest_out`. Otherwise a shard whose markets were all left out would read as a coverage gap, and an emptied list as a blind run.
- **The fetch's default keeps every market (`drop_never_paired=False`):** `depth_model` needs them.
- **Pinned by** `tests/test_scanner.py::TestLeavingOutUnpairableMarketsChangesNoPair`.

## Live settings

### Read a live toggle only through `config.LiveSettings`

- **The rule:** the toggles reach the live path as one frozen `LiveSettings` per run. A helper that reads a toggle requires `settings`; never give it a default. With a default, or a second resolution, a run's override applies at one site while another reads `config.py` or the saved file.
- **Who resolves it:** `main._resolve_live_settings` reads the saved live defaults through `config.live_defaults()`, once per run, and lays `main.py`'s toggle flags over them. It is that reader's one live caller. `config.live_settings()`, which reads config.py's own constants, is no live run's source. The only functions that may call it are the entry points listed in the test's `_LIVE_SETTINGS_RESOLVERS`, once, when handed no settings. Only tests and direct calls do that.
- **Helpers that require it:** `scanner._pair_max_sum`, `scanner._enrich_pair`, `strategy._evaluate_size`, `strategy._solve_marginal_size`, `main._compute_trade_specs`, `main._filter_by_category`, `main._with_categories`, `seller.plan_sales`, `seller.plan_trims` and `seller.plan_add_ons`.
- **One object keeps the bound true:** the sizer reads its k and the per-trade cap from the same `settings` as enrichment's affordability bound (`config.max_kelly_fraction`), so the bound always covers the size.
- **Pass `k` and the Kelly fraction explicitly:** `time_series_profit_prob(k=None)` and `max_affordable_pairs(fraction=None)` read `config.py`, so every live call passes the value it sizes at. `_evaluate_size`, `_solve_marginal_size`, `_halving_search` and `_holds_kelly_share` take the pair's `k` by keyword only, with no default.
- **Constants no live module may read:** `TIME_SERIES_TIER_FLOORS`, `TIME_SERIES_SPREAD_BAND`, `TIME_SERIES_INTERVAL_PROB_DISCOUNT`, `BUDGET_FRACTION`, `TRADE_EXCLUDE_CATEGORIES`, `TRADE_EXCLUDE_TAGS`, `REBALANCE`, `MIN_PRICE_MOVE`, `REBALANCE_MIN_DAYS_TO_MATURITY`, `REBALANCE_MIN_DAYS_SINCE_TRADE`, `SELL_AT`, `SELL_MIN_DAYS`, `BUY_MIN_DAYS_TO_CLOSE`, `CATEGORY_K`, `K_BY_DAYS`, `PAIR_CHOICE`, `MODEL` and `MODEL_RULES`.
- **One definition each for the spread rule and a pair's cap:** `config.time_series_spread_refusal` and `config.pair_size_cap`. Never call `min_price_diff_for_gap` or a band helper in a live module, and never work either rule out again there. `tests/test_backtester.py::TestLiveBacktestSpreadParity` holds the spread rule equal to the backtest's `_find_entry` by value.
- **A one-run override is a `main.py` flag, never a patched constant or a second resolution.** Giving both forms of a flag is refused, except for `--tier-floors` and `--rebalance`, where the last one given wins:

```text
--tier-floors | --no-tier-floors
--spread-min, --spread-max
--interval-discount
--size-cap                          (percent, in steps of SIZE_CAP_STEP)
--rebalance | --no-rebalance
--min-price-move | --no-min-price-move
--rebalance-min-days-to-maturity | --no-rebalance-min-days-to-maturity
--rebalance-wait-days
--sell-at | --no-sell
--sell-min-days | --no-sell-min-days
--buy-min-days-to-close | --no-buy-min-days-to-close
--exclude-category | --no-exclude-category
--exclude-tag | --no-exclude-tag
--category-k | --no-category-k
--pair-choice
--k-by-days | --no-k-by-days
--model | --no-model
--model-rules
```

- **What a missing toggle reads as:** an optional toggle that a saved file leaves out reads as off (`config._OPTIONAL_TOGGLES`), with four exceptions. `rebalance_wait_days` and `buy_min_days_to_close` read as 7 days (`config._UNSAVED_TOGGLE_VALUES`), `pair_choice` reads as `widest` and `model_rules` as `all_pairs`.
- **Check the settings before anything else happens (TS-20):** `LiveSettings` validates the result before logging is set up. With no saved defaults, a refused file or a bad flag, the run exits 2 with nothing logged or requested.
- **Say what a run trades:** `main._log_live_settings` takes the settings and the saved defaults, and never resolves either. It logs a `Live defaults: <origin>` line, then one `Live settings:` line that marks each departing field `(default: X)`. It adds a WARNING when a production run that submits orders departs, and every `config.live_rule_warnings` sentence.
- **Mark the workbook too:** `_run_prod` hands the trade log's separator row the same line, ending `| defaults: <origin>`. Only that tells a flag's rows from the saved defaults' rows, and one set of saved defaults from the next.
- **Keep one name, `settings`:** every live call hands over the bare name `settings`, so the saved defaults beside it (`reference`) can never go in its place.
- **The scheduler passes no toggle flag:** a scheduled run trades exactly the saved live defaults and logs no mark.
- **When you add a toggle:** a new compared field of `LiveSettings` joins `config.LIVE_TOGGLE_FIELDS`. Pin its constant in `apply_pre_toggle_defaults` in `tests/conftest.py`, and give `_SETTINGS` in `tests/test_main.py::TestLiveSettingsReachEverySite` a value that differs from it. That test runs a real production dry run and a real dev run and checks that every toggle reaches every site.
- **Pinned by** `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_live_path_reads_toggles_only_through_live_settings`. Its tables `_DEFAULTS_READERS`, `_DEFAULTS_WRITERS` and `_DIRECT_RESOLVERS` (empty) list which functions may read, write or resolve the settings.

### Write `live_defaults.json` only through `config.save_live_defaults`

- **The rule:** the writer parses the text exactly as a live run will before it replaces the file in one step, then reads it back. `defaults_server._App._post_confirm` is its one caller.
- **Add no `config.py` fallback to `main._resolve_live_settings`:** with no saved file a live run must exit 2. Falling back to the toggle constants would trade values nobody confirmed.

## The dashboard and the defaults server

The defaults server (`defaults_server.py`) is a tool a person runs. Its pages write the live defaults every live run trades, and start live runs with real orders. The dashboard (`live_dashboard.py`) shows those pages in frames on its Trading, Scheduler and Run tabs.

### Keep the defaults server apart and its checks in place

- **Do not import `defaults_server` from any pipeline module.**
- **Never let it serve the dashboard:** any script on a page served from its own address could press its buttons, and the dashboard carries scripts.
- **Keep every check in front of a save or a run:**
  - the Host and Origin headers;
  - the token over the page's purpose, the fingerprint of the saved defaults, the nonce and the raw fields, then right after it the check that the nonce is unused;
  - showing a stale page again instead of acting on it;
  - the signed model file: a page in model mode signs the file it shows (`model_file`), and a POST whose model fingerprint now names another file is shown the page again (409, nothing saved or run);
  - the model check: a proposal with a model goes ahead only if its pin is exactly an entry of the models folder's list and its file passes `config.check_model_pin`. Otherwise the answer is 409, nothing is saved or run, and the nonce stays unused. A proposal with model mode off is never checked;
  - the run's blockers (for Confirm and trade and a dry run) and the attention box (for Confirm and trade), before anything is saved. Confirm and save alone starts no run and needs neither;
  - the script that arms the buttons, allowed by its hash in the Content-Security-Policy.
- **Never send `Referrer-Policy: no-referrer`:** under it a browser posts `Origin: null`, and every honest save is refused.
- **Pinned by** `tests/test_defaults_server.py::TestIsolation`.

### Let only the dashboard's tab page frame the defaults server's pages

- **The rule:** the Content-Security-Policy's `frame-ancestors` lets only the live dashboard's tab page (`config.LIVE_DASHBOARD_ORIGINS`: 127.0.0.1:8766 and localhost:8766) show the pages in a frame. The server sends no `X-Frame-Options`, which would refuse that page too.
- **Never the backtest page (port 8767), nor any other page:** the tab page runs only the script it pins by hash and the chart library it pins by integrity hash. The backtest page loads its chart library from the web unpinned.
- **Never give the Backtest, Data, Pairs or Models frame `allow-forms` or `allow-popups`:** the tab page's `frame-src` lets any of its frames load the server's pages, so the backtest page could point its own frame at the trading page. Without `allow-forms`, the trading page's buttons send nothing there. The words are `_FRAME_SANDBOX`, `_DATA_FRAME_SANDBOX`, `_PAIRS_FRAME_SANDBOX` and `_MODELS_FRAME_SANDBOX` in `live_dashboard.py`.
- **The Trading and Scheduler frames need `allow-same-origin` beside `allow-forms`:** otherwise the browser posts the form with `Origin: null` and every press is refused.
- **No page of the server listens for messages:** its pages only send. The notifier posts the trading page's proposal (its query) or a run page's id to those two origins, and the trading page posts that a press is on its way (`kalshi-sending`). So nothing another page sends can change a proposal or press a button. A proposal reaches the trading page only as an address the tab page points its frame at: a whole new page, whose buttons start disabled.
- **A press must land only on the page shown:** the delay before the buttons arm is not enough inside a frame, since a browser counts a page in a hidden frame as visible. These steps cover the rest:
  - The tab page loads the trading page again, in a fresh copy of its frame, each time the reader comes to the Trading tab from another tab.
  - While the trading page is shown, the tab page loads nothing into it but what its Reload button asks for. It also loads nothing on the reader's return while a press is on its way, so that press is never cut off.
  - The tab page takes a choice from the backtest bar only while the Backtest tab is shown, and never while a press is on its way.
  - The trading page's bar script makes the whole page inert (`document.body.inert`) the moment the bar is sent, until the page for the new choice replaces it. A button armed on the old page never sends the proposal the bar has left.
  - The arming script turns the buttons off for good once a box of the bar's menus is ticked, since the ticks reach the table and the form only when Apply asks for the page again. It makes the page inert once its form is sent, so the bar cannot ask for another page over the press.
- **Pinned by** `tests/test_defaults_server.py::TestFraming` for the server and `tests/test_live_dashboard.py::TestPageApp` for every frame's sandbox words.

### Limit what the defaults server imports, starts and stops

- **Imports:** never let it import `main`, `trader` or any other pipeline module. From the project it imports only `config` and `run_lock`.
- **Process starts:** only `_App._start_run` (one run) and `_App._start_scheduler` (the scheduler daemon). The scheduler's start sits behind the same Host, Origin, token, nonce, fingerprint and attention checks as Confirm and trade, and is refused while any scheduler holds the machine's scheduler lock, while no live defaults are saved, or when the saved model file fails its check (`config.check_model_pin`).
- **A session of its own:** each process starts with `start_new_session=True`, so Ctrl-C on the server never reaches a run that is placing orders.
- **Only `main()` passes `subprocess.Popen`:** `start_process` defaults to `None`, which refuses every run, so no `_App` that a test (or `_Handler._app()`'s fallback) builds can start `main.py`.
- **Never stop or kill a run, from the server or its pages:** a run killed mid-trade can leave half of a pair open.
- **A dry run never saves.** Confirm and trade saves only after every blocker and the attention box have passed, and starts nothing when the save fails.
- **A start that finds its port taken binds nothing and starts nothing:** it may only open a page, and only when the listener's `/checkout` answer names this checkout's resolved root and its current code fingerprint. Anything else exits 2.
- **Pinned by** `tests/test_defaults_server.py::TestIsolation` for the imports and `::TestActions` for the starts.

### Spawn the dashboard's workers only under a `__main__` guard

- **The rule:** `generate_dashboard(..., workers=N)` with N above 1 spawns processes (`parallel.WorkerSlots`) that simulate its Rebalance, "Skip if closing within" and Sell menus and the other weightings. A spawned worker imports the caller's main module again, so a script that builds a page at import time would build it again in every worker. `backtest.py` runs `main()` only under its guard. The Data page's builder (`eda.py`) spawns workers too and needs the same guard.
- **Never move them to the fork start method:** fork is unsafe on macOS.
- **Never publish a page apart from its folder of chunk files:** `dashboard._publish_page` renames the page and deletes the older builds' folders together, under the lock, so the page in place always has the chunks it names.

## Files, imports and processes

### Do not import `trader.py` from `scanner.py` or `strategy.py`

- **Why:** `trader.py` imports both, so the import would be circular.

### Do not write output files outside `PROJECT_ROOT`

- **The rule:** all logs, Excel files and HTML dashboards are written relative to `PROJECT_ROOT`.
- **Two exceptions, both machine-wide locks:** the live-run lock (`config.LIVE_RUN_LOCK_FILE`, `~/.kalshi_betting/live_run.lock`) and the scheduler daemon's lock (`config.SCHEDULER_LOCK_FILE`, `~/.kalshi_betting/scheduler.lock`). They sit in the home folder so that every checkout and worktree trading the account shares them.
- **Never move either under `PROJECT_ROOT`:** each checkout would get a lock of its own, and two real-money runs, or two schedulers, could trade at once.
- **Files a caller asks for by name are not the bot's own output:** `main.py --result-file PATH` writes to that path (and to a hidden staging file beside it), and removes any file already there when the run starts. `python3 -m kalshi_betting.model_lab --out DIR` writes the models folder where its caller says, inside the repo root or not. Without `--out` it is `models/` in the repo root, and the training log always goes to `kalshi_model_lab.log` there.

### Give the live-run lock only to runs that send orders

- **Who takes it:** `--mode prod` without `--dry-run`, in `main()` before `build_client`, and the V2 probe (`v2_probe.main`), after its argument checks and before `auth.build_client`. A dry run or a dev run that took it would block a scheduled run.
- **Never release it before the run ends:** each closes the descriptor in a `finally`, after the run mode returns or raises, or once the probe's step ends. Released early, it would let a second real-money run trade the same balance.
- **When the lock is held elsewhere:** a live run exits 50 (`EXIT_RUN_IN_PROGRESS`). The probe prints the holder and exits 2 before any request, so it never sends an order or moves collateral while a live run trades (SW-20).
- **While the probe holds it:** a scheduled run exits 50, and the scheduler counts that hour as done, without a retry.
- **Keep `run_lock.held()` a momentary shared lock, and `acquire()`'s retry longer than one such check:** otherwise a check could stop a run that is starting.
- **A lock file that cannot be made or opened is an error (exit 1), never exit 50:** the scheduler counts 50 as a done slot.

### Keep the hourly data pull read-only and out of a live run's way

- **GETs only, all through the gate:** every request of `data_pull.py` goes through `data_pull._gate`, which refuses every other method and stops the pull while a live run holds the live-run lock.
- **Give the pull no second client, no request that skips the gate and no thread pool:** its time limit is an alarm, which reaches only the main thread.
- **Never let it load a module that trades, sizes, backtests or runs a server,** directly or through another import: `trader`, `seller`, `strategy`, `main`, `backtester`, `backtest`, `scheduler`, `defaults_server`, `live_dashboard` or `v2_probe`. `scanner.py` and `auth.py` do load, through `historical.py`, and may: neither sends an order. `tests/test_data_pull.py::TestItCannotTradeOrGetInTheWay` checks this list.
- **It must never hold up a live run:** `scheduler._start_data_pull` stays the last step of `run_job`, after the final `_save_state` and inside its own `try`. It never waits for the pull it starts, and never reads a pipe from it.
- **More detail:** "The scheduler can start a data pull" in [scheduler-and-credentials.md](known-gotchas/scheduler-and-credentials.md).

### Do not import `v2_probe` from any pipeline module

- **Why:** it is a tool a person runs, and it submits real-money orders. One import would put its orders one code path away from the scheduler. A test asserts this.

## Tests

### Do not add tests that call the real Kalshi API

- **The rule:** use `unittest.mock.MagicMock` for `KalshiClient`. Every test must run offline.
