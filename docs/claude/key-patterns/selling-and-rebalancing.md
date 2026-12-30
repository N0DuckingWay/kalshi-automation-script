# Live selling, live trimming and the first-run orders

How a production run sells held positions before it buys: whole, at a saved sell level (live selling, or "take-profit"), and in part, when a pair has outgrown its Kelly size (a trim, part of rebalancing). For whoever changes `seller.py`, the sale half of `trader.py` or the sale block of `main._run_prod`.

The rules that keep both failing closed are in [what-not-to-do.md](../what-not-to-do.md#selling-and-trimming). A person turning either on follows [the live trading guide](../../guide/live-trading.md#turn-on-selling-rebalancing-and-model-trading) or the two first-run orders at the end of this page. Adding to held pairs (DR-77) is in [ladders-and-held-pairs.md](../known-gotchas/ladders-and-held-pairs.md).

## In this file

- [Live selling: the rule](#live-selling-the-rule)
- [How a lone leg's paid-out partner is found](#how-a-lone-legs-paid-out-partner-is-found)
- [The sale orders](#the-sale-orders)
- [What each sale status means](#what-each-sale-status-means)
- [Where selling sits in a run](#where-selling-sits-in-a-run)
- [After the sales](#after-the-sales)
- [How sales are recorded](#how-sales-are-recorded)
- [Live Kelly trimming](#live-kelly-trimming)
- [When a run trims nothing](#when-a-run-trims-nothing)
- [When one position is not trimmed](#when-one-position-is-not-trimmed)
- [Settings changes that sell held pairs](#settings-changes-that-sell-held-pairs)
- [Where live selling and trimming differ from the backtest](#where-live-selling-and-trimming-differ-from-the-backtest)
- [Known limits](#known-limits)
- [First-run order for selling](#first-run-order-for-selling)
- [First-run order for rebalancing](#first-run-order-for-rebalancing)

## Live selling: the rule

With `LiveSettings.sell_at` set, a production run sells each held position that has reached that share of its potential profit, before it buys anything. `seller.plan_sales` decides and sends no order.

- **Off unless saved:** `sell_at` is `None` (never sell) in the seed, in `config.py` and in a saved file that leaves the key out. The scheduler passes no setting, so scheduled runs sell at the saved level. A dev run holds nothing and never sells.
- **What counts as a position:** an exact held pair (YES on one market, NO on the other, equal counts), or a lone leg: one held market whose partner has paid out. `scanner.held_pairs` finds both. The kind of pair is never asked, so a held same-title pair can be sold whole.
- **Potential profit:** the count at $1 a contract, less the cost. The cost is each held market's cost in the positions listing plus the fees paid, plus a paid-out partner's cost and fees. A position with no potential profit is kept.
- **Three checks, 24 hours apart, the last one now** (`config.TAKE_PROFIT_HOLD_DAYS`): the position must be at or above the level at every one. The checks run from now backwards and stop at the first below the level.
- **The check now** walks each held market's real order book for the whole count (`scanner.walk_bids`). A book that holds too few contracts means no sale.
- **An earlier check** reads the market's last hourly candle that ended in the 24 hours before it, as one bid good for any size (`historical.recent_candles`, never cached, then `historical.bid_before`). A partner that had paid out by then counts at its settlement's payout.
- **Fees:** each sale is charged its own market's fee (`config.fee_leg_exact`). A payout carries none.
- **Minimum days to maturity (`sell_min_days`):** the latest close among its held markets must be at least that many days from today, in UTC dates. An unknown close fails. This is checked before any request for the position.
- **Shared arithmetic:** the verdict comes from `config.take_profit_reached` and `config.reached_every_check`, the functions the backtest decides with.

**Never sold, with a `Not selling …` line giving the reason:**

- every position, when any held market's ladder is unknown (`Not selling this run: the ladder of N held market(s) is unknown (…)`);
- three or more held markets on one ladder, two of unequal counts, or one side held twice;
- a count or cost that cannot be read, a cost too small for the count, or a count that is not whole;
- a market missing from this run's market list;
- a lone leg whose partner is missing or that two settled markets fit, and every lone leg when the settlements cannot all be read;
- a book or candle that cannot be read.

**Log lines:** `Take-profit check (sell at N%): … -> sell`, or `-> keep` with the share reached at each check read, one per position that gets as far as its price checks. Then `Positions to sell this run: N of M`.

## How a lone leg's paid-out partner is found

Kalshi's settlements do not say which markets were bought together, so `seller._find_partner` looks for the one settled market that fits. Selling and trimming both use it.

**The partner must be a settled market that:**

- the account no longer holds, and held on the other side when it paid out, with nothing on the held side;
- asks the held market's question (the same label, `scanner.market_for_labels`);
- settled yes or no, at most `config.SALE_PARTNER_MAX_AGE_DAYS` (33) days ago and not after the run's moment;
- settled with the same count or, when none did, with at least the held count.

**How it is read:**

- **Exactly one must fit.** None or two means no sale and no trim.
- **The count held at payout** is the contracts bought on that side less those on the other (`seller._settled_count`), because Kalshi lists a sale before the payout as a purchase of the other side.
- **A record that lists both sides** is used only when its payout matches that net count to within half a cent (`config.SALE_PARTNER_REVENUE_TOLERANCE_DOLLARS`).
- **A partner with more contracts than are held** has its cost and payout scaled to the held count (`seller._partner_leg`). This happens after a trim, a part sale or a sale by hand.
- **Lookups are capped per run:** `config.SALE_PARTNER_MAX_LOOKUPS` (20) for the same count and `config.SALE_PARTNER_MAX_WIDER_LOOKUPS` (20) more for larger ones. Past a cap, the lone leg is not sold or trimmed that run.

## The sale orders

`trader.sell_positions` is called once, before any buy, and sells one position at a time. Take-profit sales go first, then trims, with the same orders.

- **Each held market gets one order,** `reduce_only` and `immediate_or_cancel` (fill what you can now, cancel the rest). A held YES is sold by an ask on the YES book, a held NO by a YES bid ([which side each order takes](../known-gotchas/orders-and-v2.md#which-side-each-order-takes)).
- **The count is the plan's,** never one read from the account: everything held for a take-profit sale, part of it for a trim (`SaleLeg.count` to sell, `SaleLeg.held` held).
- **Before the first order** every held market is read. The account must hold exactly what the plan was made on (`trader._holding_problem`), or nothing is sent.
- **Nothing is sent once the NO-leg mapping is disproven** in this process ([the check](../known-gotchas/orders-and-v2.md#the-no-leg-mapping-check)).
- **The price limit** (`trader._sale_limit`) is the lowest bid the walk reached, on the market's own tick grid. A YES ask rounds up and the YES bid that sells a NO rounds down, so neither sells below the walk.
- **A pair is two orders.** First the market with less depth to spare, for the plan's count, with no slippage. Then exactly as many of the other as the first sold, at most `config.SALE_HEDGE_SLIPPAGE_TICKS` (1) tick below the bid its walk reached. What is left is then still an exact pair.
- **Each order is sent once,** after one place on the write pacer, and never retried. Guard test: `tests/test_trader.py::TestSaleOrdersAreSentOnce`.
- **A part fill is normal,** so a reply is read by `trader._sale_fill_count`, never by the buy path's `_v2_fill_status`, which raises on one.
- **An unclear reply or a failed request is judged by the account:** how far the position moved toward zero. A short move is read again after 1, 2 and 4 seconds ([the schedule](../known-gotchas/orders-and-v2.md#reading-a-lagging-position-again)). A reading that fails leaves the count unknown, and nothing more is sent for that position.
- **Accepted cost:** those pauses and re-reads stand between a pair's two orders while the pair is uneven. Acting on a reading that may lag could sell the wrong count.

## What each sale status means

`reporter.SaleResult` has statuses of its own, apart from the trades'.

| Status | Meaning |
|---|---|
| `sold` | Everything planned was sold |
| `partly_sold` | Part was sold, and what is left is still an exact pair or lone leg |
| `not_sold` | Nothing was sold, or nothing sent; the error says which. A dry run gives it when an order cannot be built |
| `unbalanced` | A pair's second order sold fewer than its first. The CRITICAL (`SALE LEFT A PAIR UNBALANCED`) says what to sell by hand |
| `manual_review` | What sold is not known (`SALE OUTCOME UNKNOWN`), or an unexpected error |
| `simulated` | A dry run |

- **`unbalanced` and `manual_review` make the run exit 20,** even when it buys nothing afterwards. Its closing line ends `Sales that need a person to check: N (see the CRITICAL lines above).`
- **A running scheduler does not stop after exit 20.** It logs an ERROR and starts the next run at its time. A person must stop it.

## Where selling sits in a run

The order in `main._run_prod`, pinned by `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_the_live_run_sells_before_it_buys`:

1. Read the balance and stop below the $50 minimum (`MIN_BALANCE_CENTS`, on the portfolio value). A run below it sells nothing either.
2. Read the positions, Kalshi's category listing, the fills (when something will read them) and the markets. Stop if nothing was scanned (exit 30).
3. Set each market's fee multiplier, and work out the held ladders.
4. Plan the take-profit sales (`plan_sales`), then the trims (`seller.plan_trims`), at one moment.
5. Send them (`trader.sell_positions`).
6. Read the account back and record the sales.
7. Only then add to held pairs, look for new pairs and buy.

- **Selling is skipped, with one `Not selling this run: …` WARNING,** when a held market could not be identified or the positions listing was cut short.
- **What was sold stays out of every purchase of the run.** So do both markets of a sale left for a person.
- **A position the rule picked is never added to, whatever its order did** (`Held pairs picked for sale this run, not added to: N`). A live run and a dry run then offer the same add-ons.
- **A fully sold position's ladder is free again** for a new pair in the same run, as in the backtest.

## After the sales

### A live run

The run reads its positions again, then its balance, when it sold anything, left a sale for a person, or had a count decided by an account reading.

- **A listing that differs from what the sales recorded** is read once more after `config.SALE_READ_BACK_RECHECK_SECONDS` (1 second).
- **When an account-decided sale came up short,** the listing is read again after 1, 2 and 4 seconds instead, because it can trail the fills.
- **If it then shows more sold than was recorded,** the CRITICAL `SALE RECORDED SHORT for '…'` replaces every earlier line about that sale, and the sale becomes `manual_review` (exit 20).
- **The buys are sized on the freed cash plus Kalshi's value of what is left** (`main._value_after_sales`), logged as `After the sales: portfolio value $X = cash $Y + open positions $Z`. The $50 minimum is not checked again.
- **Kalshi's value is refused, and the buys sized on the cash alone,** when it may still count what was sold (SW-15):
  - the listing does not show every sale yet;
  - the value is not below the one kept at the start of the run, or none was kept then;
  - the value fails the usual check against the contracts held, or a count is unreadable.
- **Accepted:** a value that fell by less than was sold is used, though it may still count part of it.
- **With the value refused, nothing is added to a held pair.** When the contracts listed cannot back the value, or the listing was cut short, the run also buys no new pair (exit 40, SW-08).

### A dry run

- It adds each sale's estimated proceeds to the cash and to its market's shard, and logs `Dry run: sizing as if the sales filled — cash $X (+$Y)`.
- Its banner in the trade log shows the cash read as both before and after. The estimate is only in that log line and in the result file's `cash_after_sales`.
- It drops from its held set only what its sales would empty (`main._emptied_tickers`), so a pair trimmed in part stays held.

## How sales are recorded

- **`trade_log.xlsx`** is written before anything is bought: a banner row, then one row per position.
  - Status: `sold`, `partly sold`, `not sold`, `unbalanced`, `check` or `simulated`.
  - Notes: `[sale: YES A / NO B, 84% of potential profit (level 80%), 9 days left, fees=$0.42]`. A trim's says `Kelly trim: 43 of 129 contracts`.
  - The cost and profit cells hold the plan's figures, the profit only when the whole position sold.
- **If that write fails,** the sales are logged as CRITICAL `RESCUE SALE` lines and the run stops before it buys.
- **The Portfolio tab knows a sale row by its Notes prefix, `[sale: `** (`live_portfolio._SALE_NOTE`). Change the two together.
- **`--result-file`** gets `sales`, `cash_after_sales`, and `submission_started`, which is set before the first sale order.

## Live Kelly trimming

With `LiveSettings.rebalance` on, a production run also sells part of each exact held time-series pair, and of each lone leg, that is worth more than its Kelly share. `seller.plan_trims` decides, in the sale block above.

- **On or off:** on in the seed and in `config.py`, off in a saved file that leaves the key out. `main.py --rebalance` or `--no-rebalance` sets one run.
- **The size kept** is the lower of the size cap (`config.pair_size_cap`) and Kelly's own share, of the portfolio value (`config.kelly_trim_count`, the backtest's rule).
- **The value it is sized on** is the cash plus the larger of Kalshi's value of the open positions and what the held markets fetch at this run's bids (`scanner.held_positions_bid_value`). The `Kelly trim sizes on …` line gives both.
- **Only bids within `config.KELLY_TRIM_MAX_BID_DROP` (20 cents) of the best are used,** so a trim never sells into a gap in the book.
- **The chance of paying** comes only from `config.held_pair_kelly_prob`, at the pair's own k: the run's, the table's with per-category k or K by days on, or the model's chance in [model mode](../known-gotchas/pair-data-and-models.md#model-mode-dr-82).
- **A lone leg is trimmed by the pair's own rule.** Its partner is read at its settlement price (`config.settled_bids`), at the partner's category for per-category k. Its price is its own ask alone, and one order is sent.
- **A position the take-profit rule picked is not trimmed.**
- **A pair trimmed in part stays held:** its ladder stays blocked, and it is neither bought nor added to that run (`Held pairs picked for a Kelly trim this run, not added to: N`).
- **Log lines:** one `Kelly trim check: …` per position that gets as far as its sizing, ending `-> keep` or `-> sell N` (the others have a `Not trimming …` line). Then `Pairs to trim this run: N of M` and `Lone legs to trim this run (partner paid out): N of M`.

## When a run trims nothing

A trim grows as the value it is sized on shrinks. A value that leaves out cash or positions would sell too much, so each of these stops every trim, with a WARNING that starts `Not trimming`:

- **A held market could not be identified,** or the positions listing was cut short.
- **The cash on a shard could not be read** (`AccountBalance.cash_left_out`).
- **Kalshi's value of the open positions** was not read, was refused or is $0.
- **An order rests on the account,** or the resting orders could not be read (`scanner.get_resting_orders`). Kalshi counts a resting order's cash in neither the balance nor the positions. It is read only after the three checks above pass, and never in a run with rebalancing off or that holds nothing.
- **The live fills list** is unreadable, empty, or does not reach back the whole wait after a trade. Kalshi's archive of older fills does not count towards that.
- **Per-category k is on and Kalshi's category listing could not be read.**
- **Model mode is on and the run was handed no model scorer,** which only a mistake in the code can cause. A pair the model could not score stops only its own trim.
- **One pair alone, or all of them together, would fetch more than the value the open positions are counted at** (the larger of Kalshi's value and what this run's bids would fetch): `Not trimming any held pair this run, including any marked '-> sell' above: …`.
- **Lone legs only:** the settlements could not all be read.

**What this does to purchases.** A stopped trim does not by itself stop a purchase: a value that is too small only makes the buys smaller. Some of these causes stop purchases too:

- An unidentified held market, a short positions listing, or a listing with too few contracts for Kalshi's value (SW-08) stops new pairs and add-ons.
- A value of the open positions that was not read or was refused, or a fills list that cannot be used, stops add-ons.
- A category listing that could not be read, with per-category k on, stops both.

An account that holds nothing logs no such WARNING and reads no fills.

## When one position is not trimmed

Each is one line with its reason (`seller._trim_one`; its docstring has the order).

- **"Rebalance until":** its later market closes in fewer days than `rebalance_min_days_to_maturity`. An unknown close also holds it back.
- **"Wait after a trade":** too few calendar days since its last fill ([how the wait is counted](../what-not-to-do.md#do-not-count-the-rebalance-wait-any-other-way)).
- **Minimum price movement:** its total price has not moved that far, up or down, since that fill. A price then that cannot be read also holds it back.
- **Its kind cannot be shown** (`scanner.held_pair_kind`): `its two markets cannot be shown to be a time-series pair held this way round, so its chance of paying cannot be read`. A held same-title pair always stops here, before its books are read. Guard test: `tests/test_seller.py::TestPlanTrims::test_an_exact_held_same_title_pair_is_never_trimmed`.
- **A book is unreadable,** or its best bid is one a candle could not show (a YES bid of 1 cent or less).
- **It has no k:** its series is not in Kalshi's category listing (per-category k), or its days between deadlines cannot be read or are over 31 (K by days).
- **Its data cannot be used:** a count that is not whole, a market missing from this run's list, a side with no bid, too few bids within reach, or quotes that give no chance of paying (a crossed book, say).
- **Model mode:** the model gave it no usable score, or a quote moved more than 2 cents since scoring (`config.MODEL_MAX_QUOTE_DRIFT`). Lone legs are never trimmed in model mode.
- **A lone leg:** no partner fits, two fit, the partner's side won (this leg cannot win), or the earlier market is the one still held.

## Settings changes that sell held pairs

With rebalancing on, some changes make the next run sell. `config.rebalance_change_warnings` names them:

- **A lower size cap, or a higher k,** sells more of the held pairs. With per-category k or K by days, a higher k in any cell counts.
- **A shorter wait after a trade** can sell them sooner.
- **Turning per-category k or K by days off** can trim pairs that had no k while it was on.
- **Turning model mode on or off, or changing the model,** re-prices every held pair.
- **Turning rebalancing on is not named,** though the next run may then trim. Dry-run it first ([the steps](#first-run-order-for-rebalancing)).

**Where the warning shows:**

- **A saved change:** only as a red line on the Trading tab, before it is saved. The runs that follow log nothing about it.
- **A change by flag:** a real-money run logs it as a WARNING (`Live settings: with Rebalance yes, these settings can sell more of the held pairs: …`), because it compares its flags with the saved defaults.
- **Confirm and trade** saves first and then passes every setting as a flag. The run's flags therefore equal the saved file and it logs nothing: the red line is the only warning.

## Where live selling and trimming differ from the backtest

Live and the backtest decide with the same functions. These differences are known and not fixed. The backtest's side is in [backtest-selling-and-rebalancing.md](../known-gotchas/backtest-selling-and-rebalancing.md).

### Differences in selling

- **Books:** an earlier check reads one candle bid good for any size, where the backtest walks a modeled ladder when it has depth data. The check now walks the real book.
- **Days to maturity:** live reads the scheduled close of the held markets only. The backtest reads both markets' closes: the scheduled one where the series fits a learned schedule rule, else the actual one (`backtester._maturity_close`). The actual close is earlier for an event decided early.
- **Fees:** charged once per market, where the backtest charges them per trade.
- **When it looks:** live at every run, the backtest on Mondays only.
- **Limits only the backtest has:** no sale on a quote that has not moved or traded for 24 hours, and at most 10% of the next day's volume in one fill (`config.BACKTEST_MAX_VOLUME_SHARE`).
- **A paid-out partner** counts at the payout its settlement reports, or its share of it. The backtest uses $1 or $0 a contract. A partner settled other than yes or no is never used.
- **Ladders:** a ladder with three or more held markets, or two of unequal count, is never sold.
- **Reworded questions:** when a ladder's markets carry different question labels, its lone legs are not sold.
- **Partners are matched, not known** ([how](#how-a-lone-legs-paid-out-partner-is-found)):
  - an orphan (a market that was never half of a pair) can be judged with a settled market that happens to fit;
  - with no same-count partner, any single larger settled market of the question is taken and scaled;
  - a market traded both ways by hand that nets to the held count is taken over a true partner that settled with more.
- **Shared limit:** a held YES whose candle bid is 1 cent or less, or a held NO whose candle YES ask is $1.00, has no bid at an earlier check. A pair whose losing YES leg is near zero is therefore not sold, live or in the backtest.

### Differences in trimming

- **Value:** live adds the larger of Kalshi's value and the bids' value to the cash, read at the start of the run, before the take-profit sales. The backtest uses the day's cash plus its open trades at market, after the day's sales.
- **Books:** live walks the real book within 20 cents of the best bid. The backtest's modeled ladder ends there.
- **Fees:** once per market, where the backtest charges them per trade and leg.
- **When it looks:** live at every run, the backtest once a day.
- **Limits only the backtest has:** the same 24-hour and 10% limits as for a sale.
- **Kind of pair:** live reads it from the wording and close times, and refuses some pairs the finder can buy: those on two events whose stated day cannot be read and that close within an hour of each other. The backtest knows the type.
- **The wait:** live counts every fill, yours by hand included, and for a lone leg a fill on any market of its ladder. It counts calendar days on Pacific time, so a trade late one evening can be trimmed a little under 7 × 24 hours later.
- **The price movement:** live reads the price now from this run's order books and the price then from hourly candles in the 7 days before the last fill (`config.PRICE_THEN_MAX_AGE_DAYS`). The backtest reads its checkpoints' candles.
- **An add-on's price now** can take a NO ask of $0.99 live, which the backtest's candles cannot show. No order follows, since such a pair costs at least $1.
- **Reinvesting:** after a trim, live may refuse Kalshi's value and size the buys on cash alone. The backtest always reinvests the proceeds.
- **Costs after a trim:** Kalshi's fees for a market are cumulative, so the kept contracts carry the sold ones' fees. Later checks read a higher cost, which leans toward holding and buying less.
- **Sell level and rebalancing together:** live allows both, with sales planned first. The backtest page shows one or the other.
- **Resting orders:** live trims nothing while one rests. The backtest has none.
- **Lone legs:** live must find the partner among the settlements. The backtest knows it.
- **Per-category k:** live reads the one saved table. The backtest's per-category runs use each day's table, built from pairs settled before that day. Until 100 pairs have settled it uses the all-time table instead.

## Known limits

- **A ledger that lags for a long time can hide a sale.** If it still trails after about 7 seconds of the trader's re-reads and 7 of the listing's, an account-decided short count stands. The sale reads `not_sold` or `partly_sold`, the run exits 0, and one market may be held alone. Buying accepts the same limit (DR-63, DR-64).
- **A lone leg that was added to** can hold more than any partner settled with. It is then neither trimmed nor sold.
- **An orphan with a settled market that fits** is trimmed as a lone leg.
- **After a trim, the wrong partner can be taken:** another settled market of the question with exactly the kept count is tried before the true, larger one.
- **After a small trim, price moves elsewhere can hide the fall in value.** Kalshi's value is then refused, the buys are sized on cash alone and nothing is added to.
- **A balance reply that leaves out a funded shard altogether is not noticed,** so the run trims on the cash listed.
- **Not verified live:** whether selling a held NO needs cash on its shard. If Kalshi refused it for that, the pair would end `unbalanced` (exit 20).
- **Not verified live:** that Kalshi's list of resting orders includes orders placed in its own website. A list that cannot be read stops trimming, with a WARNING on every run.

## First-run order for selling

Selling is off until a level is saved. A person does this, in order:

1. **Prove the sale order.** Run `python3 -m kalshi_betting.v2_probe --ticker <TICKER> --step yes-close` and see it PASS. It costs about one cent, on a liquid, cheap market the account holds nothing on. No other probe step sends the reduce-only ask that sells a held YES.
2. **Dry-run the level.** Run `python3 -m kalshi_betting.main --mode prod --dry-run --sell-at 80` with the level you intend, and `--sell-min-days` if you want one. Check each `Take-profit check` line against the Kalshi website.
3. **Save the level.** On the Trading tab choose a Sell level, and Min. days to maturity if you want one, then press Confirm and save. The other settings, rebalancing included, stay as they are.
   - The Backtest tab's bar opens Sell only while Rebalance is no, so choosing it there turns saved rebalancing off.
   - By link, name the five required fields and any saved exclusions with `sell_at=0.85` (and `sell_min_days=7`). A link without the exclusions excludes nothing ([settings links](../../guide/live-trading.md#settings-links)).
4. **Check the next run.** Its `Live settings:` line reads `sell at 85% of potential profit`.

**The first dry runs** (2026-10-08, no orders): `--sell-at 80` judged every held position and sold none. `--sell-at 5` would have sold one pair, and its estimated proceeds were checked by hand against the live books.

## First-run order for rebalancing

Nothing is trimmed or added to until `rebalance` is saved on, or `--rebalance` is given for one run. Once saved on, every live run does both, the scheduled ones included, so dry-run new settings first. The guide has [the same steps](../../guide/live-trading.md#turn-on-live-rebalancing) with every log line to check.

1. **Save the live defaults with rebalancing off.** Do not start with `./start_dashboard.sh --seed`: the seed has Rebalance yes.
   - Start `./start_dashboard.sh`, open `http://127.0.0.1:8765/confirm?tier_floors=off&spread_min=0.0&spread_max=0.5&k=0.8&size_cap=0.1&rebalance=off`, review the table and press Confirm and save.
   - Check that `/saved` names the `live_defaults.json` of the checkout that trades.
   - The link excludes nothing. Add `exclude_category` and `exclude_tag` for any exclusions you want kept.
   - The link has no `source` note, because the server refuses the seed's note on any values but the seed's.
   - If the saved file already reads rebalancing as off, start at step 2.
2. **Prove the sale orders.** Run `python3 -m kalshi_betting.v2_probe --ticker <TICKER> --step yes-close` and see it PASS. A trim sends the same two kinds of order as live selling.
3. **Dry-run it.** Run `python3 -m kalshi_betting.main --mode prod --dry-run --rebalance --min-price-move 10`, or leave out the minimum. In `kalshi_arb.log` check:
   - `Sizing on portfolio value $X = cash $Y + open positions $Z` gives the positions as a dollar figure, with no WARNING after it that the value is not used;
   - `Fills read: …` reaches back at least the wait you chose (it can appear twice, for trims and for add-ons);
   - `Resting orders on the account: N` is 0. If the resting orders cannot be read on any run, trimming stays off;
   - `Kelly trim sizes on …` shows how far apart Kalshi's value and the bids' value are;
   - each `Kelly trim check` line has the right kind, last-trade day and prices, and a lone leg's names the right partner. A `-> sell` counts only if `Pairs to trim this run` (or `Lone legs to trim this run`) counts it;
   - each `Held pair to add to: …` line has the right `cost $C (fees $F)`, which is count times price, plus fees, for both markets;
   - each `Add-on check: … -> may add` or `Not adding to …: <reason>` line, then `Held pairs that may be added to this run: N of M`.
   - **Stop here, with rebalancing off,** if the value is missing or refused, a cost, kind, day or price is wrong, or the trims would sell more than you want (`+$Y` on the `Dry run: sizing as if the sales filled` line).
4. **Turn it on,** in one of these ways:
   - Run `./start_dashboard.sh --seed` and press Confirm and save. After step 1 the page shows 1 of 18 settings change. It sets every other setting to the seed's too.
   - Choose Rebalance yes on the Trading tab, then the minimum price movement you want, and press Confirm and save. The rest, a saved sell level included, stay as they are.
   - Use a link with `rebalance=on` (and `min_price_move=0.1` for a 10-cent minimum), the five required fields and any saved exclusions.
   - Choosing it on the Backtest tab's bar instead turns a saved sell level off.
   - Then check that the next run's `Live settings:` line reads `rebalance yes | min price movement any` (or the minimum chosen, `min price movement 10c`).
5. **Read the first live trim's orders** in `kalshi_arb.log`: two for a pair, one for a lone leg.
   - A refused order shows as `Sale order on <ticker> raised…`. Then either `Not sold '…': …` follows (nothing was sold), or `SALE LEFT A PAIR UNBALANCED` when it was the pair's second order. A lone leg can never end unbalanced.
   - After any of these, or `SALE OUTCOME UNKNOWN`, save rebalancing off until it is understood.
   - A WARNING that Kalshi's value of the open positions is not used, `yet it is not below …`, is expected after a small trim. That run buys on cash alone and adds to nothing.
   - Then dry-run with `--rebalance` again and compare the trimmed pair's `cost $C (fees $F)` with the Kalshi website, to learn how Kalshi restates a cost after a part sale.

**To turn it off,** choose Rebalance no on the Trading tab and press Confirm and save. By link, give both `rebalance=off` and `min_price_move=off`: a saved minimum with rebalancing off is refused. `--no-rebalance` does it for one run and clears the minimum too. Turn it off before going back to code that does not know the setting, which refuses the file (every live run exits 2).
