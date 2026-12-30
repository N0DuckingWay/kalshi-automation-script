# Selling, trimming and rebalancing in the backtest

How the backtest sells, trims and adds to the pairs it holds, how each rule differs from the live one, and how the page's Sell and Rebalance menus are simulated, stored and rebuilt. For what a reader of the page sees, start with the guide: [selling early](../../guide/backtest.md#selling-at-a-share-of-potential-profit), [rebalancing](../../guide/backtest.md#rebalancing-held-pairs) and [worker processes](../../guide/backtest.md#worker-processes).

## In this file

- [Words used here](#words-used-here)
- [What gives a wrong page without an error](#what-gives-a-wrong-page-without-an-error)
- [What the live run and the backtest must share](#what-the-live-run-and-the-backtest-must-share)
- [Selling early: the rule](#selling-early-the-rule)
- [When a position is not sold](#when-a-position-is-not-sold)
- [Known limits of selling early](#known-limits-of-selling-early)
- [Trimming a held pair: the rule](#trimming-a-held-pair-the-rule)
- [When a pair is not trimmed](#when-a-pair-is-not-trimmed)
- [What a trim or an add-on waits for](#what-a-trim-or-an-add-on-waits-for)
- [Known limits of trimming](#known-limits-of-trimming)
- [The daily walk](#the-daily-walk)
- [Rebalancing in the model replays](#rebalancing-in-the-model-replays)
- [Where the backtest differs from a live run](#where-the-backtest-differs-from-a-live-run)
- [The Sell and Rebalance families](#the-sell-and-rebalance-families)
- [When one run stands for several settings](#when-one-run-stands-for-several-settings)
- [The Sell and Rebalance menus](#the-sell-and-rebalance-menus)
- [Worker processes](#worker-processes)
- [The files beside the page](#the-files-beside-the-page)
- [Taking up a stopped build](#taking-up-a-stopped-build)
- [Rebuilding from the saved run](#rebuilding-from-the-saved-run)

## Words used here

- **Checkpoint:** the moment the simulation trades, 09:00 Los Angeles time (`backtester.SCHEDULED_RUN`). Mondays only, or every day in a run that rebalances.
- **Position:** every open trade joined by a shared market. That is a pair plus all that was added to it.
- **Lone leg:** for a trim, the later market of a pair, still open after the earlier one paid out $0. For a sale or an add-on, any single market left after its partner paid out.
- **Family:** a group of runs the backtest saves the inputs of but does not simulate. `BacktestSweep` holds them: `CapSweep` (size caps), `SellSweep`, `RebalanceSweep`, `CloseSweep` ("Skip if closing within") and `WeightSweep` ([the other weightings](backtest-sweeps.md#the-other-weightings-in-the-saved-run)). All are simulated while the page is built. `WeightSweep`'s are written beside the page, but no menu shows them.
- **Cell:** one Tier floors setting, spread band and `k`. A band's cells each cover every size cap.
- **Chunk:** the packed trades and curve of one scenario, as the page loads them.
- **Modeled ladder:** the bids `depth_model` estimates below a candle's best bid, from the market's volume. A real book is not on record.

## What gives a wrong page without an error

Each of these either changes figures or empties menus with little or nothing on the page to say so.

- **A changed simulator with `--accept-changed-simulator`.** The run's own figures come from the old code and the menus' figures from the new. Only a WARNING in the log says so ([details](#rebuilding-from-the-saved-run)).
- **A changed saved format with the old tag.** If a class or key in the saved file changes and `config.BACKTEST_SWEEP_FORMAT` does not, an older file loads and is misread.
- **A page moved without its folder.** `backtest_dashboard.html` needs `backtest_dashboard_files/` beside it. Without it only the run's own scenario shows, and each other one names a missing file.
- **A setting the workers are not handed.** Workers simulate with `config`'s value of any setting missing from `_ViewSetup` ([details](#settings-a-worker-is-handed)).
- **A gate that reads the size cap,** or whose value is not recorded on the run. The page then shows one setting's run under another's name ([details](#when-one-run-stands-for-several-settings)).

A script without a `__main__` guard is a different fault: each worker starts the script's work again ([details](#start-them-only-under-a-__main__-guard)).

## What the live run and the backtest must share

Never give one path its own copy of these. If the two drift, the page stops describing what a live run does. AST pins in `tests/test_strategy.py::TestTimeSeriesKellyParity` and the value checks in `tests/test_seller.py::TestTrimParityWithTheBacktest` guard them.

- **Selling:** `config.take_profit_reached` and `config.days_to_maturity`.
- **Trimming:** `config.kelly_trim_count`, `kelly_hold_fraction`, `held_pair_kelly_prob`, `pair_size_cap` and `settled_bids`.
- **Waiting:** `config.rebalance_rested`, `rested_days_reached`, `pair_price_move`, `price_move_reached` and `days_left_reached`.
- **Adding:** `config.held_pair_fraction`.
- **Prices and fees:** `scanner.walk_bids`, `scanner.leg_sides`, `historical.usable_candle_ask`, `historical.candle_sale_bids`, and `config.fee_leg_exact` with each leg's own fee multiplier.
- **Two copies that must change together:** `backtester._resolve_hold_days` and `seller._hold_days` both check `TAKE_PROFIT_HOLD_DAYS`.
- **Two values that must stay equal:** `config.KELLY_TRIM_MAX_BID_DROP` (20 cents) and the last of `config.DEPTH_MODEL_DISTANCES`. Both say how far below the best bid a trim may sell.

## Selling early: the rule

`_simulate_at_discount(sell_at=…)` holds it. A position is sold whole, all its trades together, once its realized profit is at least the level's share of its potential profit.

- **Cost:** the contracts plus the entry fees of every trade in the position.
- **Potential profit:** $1 a pair less the cost. A position with none is never sold.
- **Realized profit:** what selling now returns after the sale's fees, less the cost. A market that has paid out counts at its payout, with no fee.
- **Days in a row:** the level must be reached at the checkpoint and at each daily check before it, `TAKE_PROFIT_HOLD_DAYS` (3) in all. The checks are 24 hours apart, counted back from the checkpoint's own instant, so a clock change moves none.
  - The number must be a whole one from 1 to `TAKE_PROFIT_HOLD_DAYS_MAX` (7), so that every check falls after the Monday before. A bad value stops the run before it downloads anything.
  - The checks value the position as held now, contracts bought since the first check included. Live does the same.
- **Bids at the checkpoint:** a fresh one, from a candle that ended within one candle period. It is never carried forward. The sale walks down the modeled ladder from it.
- **Bids at an earlier check:** the last quote of the 24 hours before it. A candle exactly 24 hours old belongs to the check before. Each check walks a ladder built from its own 24-hour volume.
- **Minimum days:** `sell_min_days` sells only while the latest close date among all the position's markets is at least that many UTC calendar days away. It is tested before the position is valued.
- **When:** only on Mondays, a run that walks daily included, from the first candidate to the last payout. Mondays on which nothing is bought count too.
- **Order of a checkpoint: payouts, sales, trims, valuation, purchases.** The owner requires that proceeds pay for the same day's purchases and add-ons. `tests/test_backtester.py::TestSalesComeBeforePurchases` is the guard.
- **After a sale,** no pair that touches the sold markets is bought or added to at that checkpoint. A later one may buy it again.
- **Measured `k` does not move.** A sold trade keeps its markets' outcomes and settlement dates, so the measured `k` and its calibration read the same pairs.

The log names the setting and counts what happened. The counts appear only when above zero:

- `Selling early (backtest): on — …` or `off — the dashboard's Sell select stays disabled`
- `Positions sold before they paid out (…): N`
- `Pairs bought again after a sale (…): N`
- `Sales held back because a market's quote had not moved or traded for over N hours (…): N`
- `Sales held back by the volume cap (…): N`

## When a position is not sold

It is held to a later checkpoint when any of these is true. None of them stops the run.

- **No quotes** are recorded for one of its markets.
- **No fresh bid** at the checkpoint on a market that has not paid out, or no quote in the 24 hours before an earlier check.
- **The modeled ladder is too thin** at any check to take every contract.
- **The quote is stale:** it has not moved or traded for `BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS` (86,400 seconds, 24 hours). This is tested at the checkpoint, not at the earlier checks.
- **It holds more contracts than the volume cap:** `BACKTEST_MAX_VOLUME_SHARE` (10%) of the next day's trades.
- **Too few days are left** for `sell_min_days`. An unknown close date is never sold under a minimum.

**One case flatters the proceeds:** with no depth model, no volume data, or a bid below 1 cent or above 99 cents, the sale fills at the single best bid with no price drop (`LegQuotes.sale_ladder`). At the checkpoint the volume cap still limits the count. Any count fills at the earlier daily checks, with the cap off, or when the next day's volume cannot be read. A trim fills the same way.

## Known limits of selling early

- **A dip between two daily checks is not seen,** because each check reads one moment.
- **A quiet day holds a sale back,** because hourly candles have gaps.
- **A minimum of days looks ahead for some events.** The close date is the scheduled one when `BACKTEST_SCHEDULED_CLOSE` is on and the series fits a schedule rule (`_maturity_close`). Otherwise it is the actual close. An event decided early then looks close to maturity, so a minimum holds more than a live run would.
- **A minimum of 1 day** differs from none only when the last market closes on or before the checkpoint's date.
- **A sale shows as a step down in the equity curve** by the bid-ask gap and the fees, because open trades are valued at asks.
- **Fees round up to the cent on every trade,** so a position built from several purchases pays up to a cent more a market for each.
- **The last weeks of a run hold only pairs that have already paid out,** because the history holds settled markets only. A pair that would be sold before it settles is missing until it settles.
- **Live selling is a separate implementation** of the same rule, in `seller.py`. The shared functions above are what holds the two together.

## Trimming a held pair: the rule

`_simulate_at_discount(trim_to_kelly=True)` sells the part of a held pair that has grown past its Kelly size (`planned_trims`, `_kelly_trim`).

- **What may be trimmed:** a position on exactly one pair of markets (`_exact_pair`), or a lone leg (`_lone_leg`).
- **The chance it pays** comes from `config.held_pair_kelly_prob` on the four fresh quotes, at the pair's own `k` from that day's `LiveSettings`. A bare `k` raises `TypeError`.
- **What one pair is worth, `v`:** the best bids of the two sides held, less the fee.
- **The size it may keep:** `min(size cap, (p − v) ÷ (1 − v))` of the portfolio's value, divided by `v` and rounded down.
- **The count is then checked against real proceeds** down the modeled ladder with exact fees. A thin or steep ladder sells fewer, never more. Cent rounding can make a small trim sell fewer than it could (`config.kelly_trim_count` says why).
- **The newest purchase is sold first** (`_last_bought_first`).
- **A gap where nothing trades is intended.** Buying sizes on asks and selling on bids, so a pair between the two sizes is left alone.
- **After a trim,** its markets are not bought or added to at that checkpoint. A pair the gates kept from a trim may still be added to if the add-on passes them.
- **A lone leg** follows the same rule. The paid-out market is read at its settlement price (`config.settled_bids`) and adds $0. Only the open market must pass the quote and volume checks. With K by days on, its days are counted again (`lone_gap_days`, the mirror of `scanner.held_pair_gap_days`).

Adding is the other half of rebalancing. Its rules are in [Add-ons in the backtest](ladders-and-held-pairs.md#add-ons-in-the-backtest).

## When a pair is not trimmed

- **It is not one exact pair,** for example after an add-on to a lone leg brought in a third market.
- **It has no quotes,** or a market still open lacks a fresh bid on either side.
- **A quote is stale** (24 hours, as for a sale).
- **A quote is crossed,** or the mid spread (the later market's midpoint price less the earlier one's) is zero or less.
- **It has no `k`:** per-category k gives none, that day has no table, or K by days is on and the days are unknown or over 30.
- **A market has paid out and it is not a lone leg:** the later market paid first, or the earlier one paid $1.
- **The volume cap** cuts the count to its limit, and can cut it to nothing.

## What a trim or an add-on waits for

Both pass the same gates in the same order. Buying a new pair passes none of them.

1. **"Rebalance until"** (`rebalance_min_days_to_maturity`, menu values `config.REBALANCE_MATURITY_DAYS`: 0, 1 and 7). The later market's close date must be at least that many UTC days away (`config.days_left_reached`).
   - A lone leg is judged on its own market only, never on its paid-out partner or the new market an add-on brings (`_rebalance_days_left`).
   - An unknown close date is held back under any minimum.
2. **The wait** (`rebalance_wait_days`, menu values 1, 2, 3 and 7). `config.rebalance_rested` counts from the last trade on the position: the latest entry, add-on or earlier trim (`_last_trade_day`).
   - Each add-on and each trim starts the wait again.
   - The run's own wait is `backtester.REBALANCE_MIN_DAYS_SINCE_TRADE` (7 days, 0 to 30 allowed). It is checked before anything is downloaded, even with `--no-rebalance-sweep`.
3. **The price move** (`min_move`, menu values 5 to 95 cents). The total price of the sides held must have moved that far, up or down, since the checkpoint of the last trade (`config.price_move_reached`).
   - Both prices are asks (`_pair_price`), because many purchases have no bid on record. A lone leg reads the ask of its own market alone, on the side held.
   - A checkpoint that was held back does not move the starting price.
   - When no move can be read, any minimum holds the position back.
   - The simulator accepts a minimum from $0.0001 to $1.

Each gate has its own count in the log, shown only when above zero. The counts are positions per checkpoint that the gate stopped before anything was sized, so they are not trims that would have happened:

- `Held positions not checked for a trim because their later market matures within N day(s) (…): N`
- `Exact pairs the Kelly trim left alone because they traded fewer than N days before (…): N`
- `Held pairs not checked for a trim, a pair counted each day its price had not moved Nc either way since its last trade (…): N`
- `Adds skipped because …`, one line for each gate, one for a pair already at its target size and one for a busy ladder
- `Positions trimmed to their Kelly size (…): N (contract pairs sold: N)`
- `Kelly trims cut or held back by the volume cap (…): N`, and the same for stale quotes

## Known limits of trimming

- **One fresh quote decides a trim.** There is no rule for days in a row, as there is for a sale.
- **A small excess is often not sold,** because the fee rounds up to a cent on each leg.
- **A part sold is a trade of its own,** and so is each add-on. Trade counts rise, and the parts of a split trade sit below the Kelly chart's one-to-one line.
- **Few pairs are trimmed for the forecast alone.** On uncrossed books the share a time-series pair may hold is at least `1 − k`. A trim comes from the size cap, or from a pair that has grown past `1 − k` of the portfolio.

## The daily walk

A simulation that rebalances visits every day at 09:00 Los Angeles time. Every other one visits Mondays only, and its figures are the same whether or not the daily quotes are there.

- **Each day** it takes payouts, trims, values the portfolio and may add to what it holds. New pairs and early sales stay on Mondays.
- **Between Mondays the only purchases are add-ons.** A day whose quotes pass the entry rules is kept in `entry["rebalance_days"]` for that.
- **A pair that passes on no Monday has no record,** so it is never added to between them.
- **Quotes** get a checkpoint every day (`LegQuotes.checkpoint_days` is 1, else 7) when anything in the run rebalances (`_Candidates.daily_rebalance`). That is the Rebalance family, per-category k, the model replays, or a comparison of pair rankings or K by days under saved settings that rebalance. Mixing the two lengths is refused.
- **In the log,** purchases skipped for a stale or crossed quote are counted on Mondays only. Trims held back for a stale quote are counted every day.
- **It costs seven times as many checkpoints.** The build time on a real page has not been measured. Quotes go back to weekly only with `--no-rebalance-sweep`, `--no-category-k-sweep` and `--no-models` together, and only when no usable saved live defaults have rebalancing on.

## Rebalancing in the model replays

A model replay (`model=…`) rebalances as the saved settings do, with the same three gates first. It then differs in what it may touch:

- **Trims and add-ons are priced at that day's forecast** (`config.model_interval_discount`), never at a `k`.
- **A pair with no forecast that day is not trimmed.** It is counted on the log line `Model forecasts missing`.
- **A lone leg is never trimmed or added to,** as in a live run in model mode (DR-82). The same line counts these. A trim counts only once the lone leg has passed the three gates.

The rest of the replays is in [the notes on the pair data and models](pair-data-and-models.md).

## Where the backtest differs from a live run

The live page lists [the live side of each difference](../key-patterns/selling-and-rebalancing.md#where-live-selling-and-trimming-differ-from-the-backtest). This list says which way each one pushes the backtest's result. The directions are read from the code. None has been measured.

### Differences in selling

| Difference | Effect on the backtest |
|---|---|
| It sells on Mondays only; live checks at every hourly run | Sells later, and misses a level reached only in midweek |
| Its earlier checks walk a modeled ladder; live reads one candle bid for any size | Holds large positions more often |
| The stale-quote check and the 10% volume cap are its own | Sells less, and later |
| With no ladder it fills at the best bid, up to the volume cap | Overstates the proceeds |
| Fees are charged per trade and leg; live pays once per market | Slightly understates the proceeds |
| It reads both markets' close dates, some of them actual ones; live reads the held markets' scheduled ones | Holds more under a minimum of days |
| It knows a lone leg's paid-out partner; live must find it among the settlements | Sells more lone legs |
| A paid-out market pays exactly $1 or $0; live uses the payout its settlement reports | Differs only when a settlement reports something else |

The volume cap reads the day after the checkpoint, which a live run could not know. It only ever shrinks a trade.

### Differences in trimming

| Difference | Effect on the backtest |
|---|---|
| Open trades are valued at asks; live uses the larger of Kalshi's value and the bids' value | A higher portfolio value, so it trims less |
| It values the portfolio after the day's sales; live before them | Either way, by the sale's proceeds against its value |
| Its ladder is smooth; a real book can have a gap within the 20 cents | Trims more where live would meet a gap |
| Fees are charged per trade and leg; live pays once per market | Trims slightly less |
| It knows each pair's type; live reads it from the wording and close times, and refuses some pairs (below) | Trims pairs live leaves alone |
| Its wait counts its own trades; live counts fills made by hand too, and for a lone leg those on its whole ladder | Trims sooner |
| Live counts the wait in Los Angeles calendar days | Live can trim a little under 7 × 24 hours later |
| The price move is read from checkpoint candles; live reads order books now and hourly candles then | Either way |
| It always reinvests a trim's proceeds; live may refuse Kalshi's value and size on cash alone | Buys more after a trim |
| Its costs are exact per trade; live cost keeps the sold contracts' fees | Adds a little more to that pair |
| No order ever rests on its account; live trims nothing while one does | Trims more |
| It knows a lone leg's partner; live must find it | Trims more lone legs |
| Stale-quote check and volume cap are its own | Trims less |
| It checks once a day; live at each hourly run | Trims later |

- **Pairs on two events that live never trims** (`scanner.held_pair_kind`): stated days that are the same day or run against the closes, as when buying (SW-09), and, more strictly than when buying, an unread stated day with closes within an hour of each other (`config.HELD_PAIR_CLOSE_GAP_SECONDS`).
- **Per-category k (DR-81):** the backtest prices each day with a table built from pairs settled before that day, where live has one saved table. Until 100 of its measured pairs have settled (`config.CATEGORY_K_MIN_TABLE_CANDIDATES`) it uses the table from the whole run, which looks ahead. A day with no table trims nothing. See [per-category k](per-category-k.md).
- **A sell level with rebalancing on** is allowed live and is not simulated, so no page shows what such a run would do.
- **Whether selling a held NO needs cash on its shard** is not verified live. The backtest assumes it does not.
- **A best YES bid of 1 cent or less** is no bid on either path.
- **A same-title pair** is never trimmed on either path.

### Differences in adding

- **It adds only to pairs that passed on some Monday,** so it adds to fewer than live could.
- **Live adds nothing when Kalshi's value of the open positions is refused.** The backtest's value is always known, so it adds more.
- **Live reads a higher stake after a part sale,** because Kalshi's fees add up per market. It then adds less.
- **An add-on's NO ask can be $0.99 live** and pass a price-move minimum. The backtest's candles stop below that (`config.CANDLE_NO_ASK_CEILING`). No order follows, since such a pair costs at least $1.

## The Sell and Rebalance families

Nothing in them is simulated during the run. The page build simulates each cell it reads.

- **Rebalancing is always both halves.** Every run of `RebalanceSweep` adds and trims together. The two switches are separate only so that a test can try each alone. `TestNoHalfRebalancing` in `tests/test_backtester.py` and `tests/test_dashboard.py` guards it.
- **Neither family has a run at another weighting than Kelly.** `_simulate_at_discount` refuses adding, trimming or selling early [beside one](backtest-sweeps.md#a-run-at-another-weighting).
- **A Sell run never rebalances,** and neither does the run's own result. Besides `RebalanceSweep`, only per-category k, the model replays and the comparisons under saved settings can rebalance.
- **Only all pairs together are simulated,** with no split-half or top-event check. A subset's trims could depend on the cap where the whole run's do not.
- **The curves end on their eager twin's last day** (`end_dates`, `off_end_dates`), never on the day the page is built. Otherwise neighbouring figures would cover different spans.
- **`CapSweep` for a rebalancing run has no ready-made points** (`eager={}`), because no ordinary run makes its trades.
- **The bands and `k` values must be the page grid's own,** and for Rebalance the caps too. Sell needs only to cover the grid's caps, so it survives a lost size-cap sweep. If they do not fit, the menu stays shut and one WARNING says so.
- **What is on:** `backtest.py` builds every family unless a `--no-…-sweep` flag drops it. In `run_backtest_sweep` itself they default to off, and `move_sweep`, `maturity_sweep` or `wait_sweep` without `rebalance_sweep` raises `ValueError` before anything is downloaded.
- **Bad values stop the run before the download:** a level, minimum, move or wait that is repeated or out of range. A repeated sell level would leave a place in the Sell rows unfilled.
- **A run whose dates hold no Monday** has neither family.
- **Sell choices:** `config.TAKE_PROFIT_LEVELS` (80% to 100%, 21 levels), each with one of `config.TAKE_PROFIT_MIN_DAYS` (1 to 7, 14 and 21). That is 189 settings for each scenario. The page always has a minimum, 1 day at the least.
- **In a test, patch the backtester's own names** (`backtester.MIN_PRICE_MOVES`, `TAKE_PROFIT_HOLD_DAYS`, `REBALANCE_MIN_DAYS_SINCE_TRADE`, `REBALANCE_MATURITY_DAYS`). It binds them by value, so patching `config` changes nothing.

The setting lines in the log are `Rebalancing (backtest): on — …` or `off — the dashboard's Rebalance select stays disabled`, then `Rebalancing (backtest): minimum price movements …` and `Rebalancing (backtest): waits after a trade …`.

## When one run stands for several settings

Many settings make the very same trades. The families then reuse one run instead of simulating again (`SameSale`, `SameMove`, `SameMaturity`, `SameWait`). The result is exact, not an estimate, and these conditions keep it so.

- **A run stands for a stricter setting only when every add-on and every trim it made passes that setting,** by the walk's own tests. Checking the trims alone is wrong, because add-ons pass the same gates.
- **This works because those gates only get harder** as the setting gets stricter, and because they read only prices, trade dates and close dates, never the size cap.
- **So a new gate needs three things:** it only gets harder, it does not read the cap, and the value it tested is recorded on `SweepPoint` (as `moves`, `rebalance_days_left` and `rebalance_waits` are). Without them the page shows the wrong run and nothing warns.
- **`start` in `move_grid` and `starts` in `maturity_grid` must be that same run's own records.** Nothing checks this.
- **A move recorded as 0.0 passes no minimum,** and an unknown number of days left stands for no stricter "Rebalance until".
- **`_sale_reach` answers only for the levels it is given,** so hand it every level the menu has. `_sale_cover` needs both of its bounds on the days.
- **`sold_grid` raises `RuntimeError`** when a run it simulated makes no sale, because `_sale_reach` said it would.
- **Size caps share a run** above the largest Kelly share any purchase asked for and the largest cap that shaped a trim (`_sharing_floor`). `KellyTrim.cap_free_from` is therefore recorded for every position looked at, trimmed or not. A run at another weighting shares from [a limit of its own](backtest-sweeps.md#a-run-at-another-weighting).
- **Not measured:** how many price-move minimums a real one-year page simulates, how long that takes and how much it adds to the page's files.

## The Sell and Rebalance menus

The filter bar in `dashboard.py` holds them. The guide lists [every menu of the bar](../../guide/backtest.md#the-filter-bar).

- **Rebalance "yes" shuts Sell at "no selling",** because no such run is simulated.
- **Min. price movement, Rebalance until and Wait after a trade** open only while Rebalance is "yes". They keep their value while shut. Min. days to maturity opens only while a level is chosen.
- **Another "Skip if closing within" choice shuts both,** because its runs neither sell early nor rebalance.
- **Every menu starts at its default when the page loads.** In the dashboard, the bar then takes the Trading tab's proposal, so far as this page can show it.
- **They change the trade sections only.** The measured `k`, the Scenario Explorer and the Interval Discount section never follow them.
- **A shut menu says why:** `(not simulated in this backtest)`, `(not available on this page; see the log)` or, for the wait, `(only the run's own wait was simulated in this backtest)`.

**What a failure costs.** The views build on each other: rebalancing, then price moves, then "Rebalance until", then the wait.

- A step that fails loses that view and those built on it, for every cell. The page never shows a grid with holes.
- A size-cap sweep that is lost takes Rebalance with it (`_warn_rebalance_lost_with_the_cap_sweep`).
- With tier floors off, runs that do not fit the page's grid or cannot be read cost that half alone. A cell that fails while it is simulated costs the view in both halves.
- A Sell task that fails costs its whole spread band, at every `k`, under that Tier floors setting. A Sell build that cannot run at all costs the menu.

**What the Trading tab receives (live settings).** For a menu the reader picked, the bar sends the value it shows. For every other one it sends the Trading tab's own value (`syncPairs` in the page's script). There are two exceptions, and in both the bar sends what it shows for every menu:

- **The Trading tab has sent no settings yet.** "Skip if closing within" is then left out unless the reader picked it.
- **The bar could not draw the Trading tab's last proposal.**

A menu whose view the page lacks never sends a value of its own. From a page with the view, the bar's own values are:

- `rebalance` and `min_price_move`, always together;
- `rebalance_min_days_to_maturity` (`0` means until maturity);
- `rebalance_wait_days`, only while Rebalance is "yes", because a wait has no "off";
- `sell_at` and `sell_min_days` (`off` under "no selling").

**A choice on the bar can turn saved settings off.** The change is only proposed until a person confirms it on the Trading tab.

- Picking "no selling" proposes turning selling off, with its minimum of days.
- Picking Rebalance "no" proposes turning rebalancing off, with its minimum price move and its days limit.
- Picking Rebalance "yes" proposes no selling, on a page with the Sell view, because it shuts Sell.
- Picking Rebalance either way also counts as picking the three menus under it, so they are sent as the bar shows them.
- Model based trading "Yes" and Per-category k "Yes" propose no selling too.
- A menu the reader has not touched keeps the Trading tab's value, apart from these cases and the two exceptions above.

The grey notes beside the menus warn of it. See [the live defaults and the dashboard](../key-patterns/live-defaults-and-dashboard.md).

**For whoever changes the page's script:**

- `chunkAt` has three results: an id, `null` for a run that was never simulated, and `undefined` for a block that is still loading. Do not merge the last two.
- `window.dashScenarioSelect` keeps its four arguments.
- The key under which a chunk is remembered must name the choice (`move<i>`, `maturity<days>_<place>`, `wait…`, `_off`). Python reuses the ids of freed lists, so an id alone can name another run's list.
- The Sell blocks stay out of the base block, because the page unpacks that one when it opens.

## Worker processes

`parallel.WorkerSlots` runs them for the Rebalance, "Skip if closing within" and Sell menus, one menu after another. The other weightings (the same pairs sized by equal risk or maximum Sharpe) run in one job with "Skip if closing within": to that code a weighting is one more choice, named by a word instead of a number of days. One that fails costs that weighting alone.

### How many, and the memory and disk they need

- **The default is the smallest of three figures,** and at least 1 (`parallel.worker_count`):
  - the cores less `WORKER_SPARE_CORES` (2);
  - `WORKER_MAX` (8);
  - the memory left after `WORKER_SYSTEM_MEMORY_GB` (4) and `WORKER_MAIN_MEMORY_GB` (3.5), at `WORKER_MEMORY_GB` (1) each. A machine whose memory cannot be read has no memory limit.
- **An example:** 12 cores and 16 GB give 8 workers.
- **Each worker holds one spread band's data at a time.** Keep it so: that is what the 1 GB rests on.
- **Finished chunks go to disk at once.** Held in memory, a one-year page's chunks take gigabytes.
- **A full disk stops the build** with the previous page still in place (`_ChunkParkError`). In the Sell menu it costs that band alone.

### Start them only under a `__main__` guard

- Workers start by spawning, never by forking, which is unsafe on macOS.
- A spawned worker imports the caller's main module. Any script that calls `generate_dashboard(workers=N)` with N above 1 must do it under `if __name__ == "__main__"`, or each worker starts a backtest of its own.
- The rule is also in [what not to do](../what-not-to-do.md#spawn-the-dashboards-workers-only-under-a-__main__-guard).

### Settings a worker is handed

A worker starts from `config`'s own values. The main process hands it the ones a run or a test may have changed: `SCHEDULED_RUN`, `TAKE_PROFIT_HOLD_DAYS`, `REBALANCE_MIN_DAYS_SINCE_TRADE`, `CONFIRMED_FEE_MULTIPLIERS` and `EQUAL_RISK_PER_PAIR` (`_ViewSetup.install`, `_SellTask`). `_SellTask` lacks the wait and `EQUAL_RISK_PER_PAIR`, because no Sell run uses either.

**Add any other such setting in both places and to `_kept_inputs`.** Otherwise the workers simulate with `config`'s value, or a stopped build is taken up with the old one.

### The same page at any number of workers

- Only the main process numbers the files, in the order of the walk. The page is byte for byte the same at any count (`tests/test_view_workers.py::TestSamePage`).
- `_SellTask` and `_ViewTask` stay separate, because a Sell run never rebalances.
- The code that cuts a family down to one band (`_rebalance_band`, `_close_band`, `_weight_band`) belongs in `dashboard.py`. A change to `backtester.py` makes `--dashboard-only` refuse the saved run.

### When a worker fails

- **It crashes on a task:** the task runs again at the end, alone in a worker, never in the main process.
- **The system kills it:** one worker fewer for the rest of the build, and the log says the machine may be short of memory.
- **Three die in a row with nothing finished, or the code on disk changes:** the workers are given up. The main process does the rest and leaves out the steps that killed a worker (`_spare_view_task`). The Sell menu has no such check: the main process runs every Sell task that no worker took or finished, but never one that itself ended a worker.
- **It hangs:** it is stopped after 2 hours or 10 times the slowest finished task, whichever is longer. Its task then runs once more, as after a crash.
- **The main process goes away:** each worker checks every 5 seconds and ends itself.
- **A family's data cannot be handed over:** one WARNING, and the main process simulates it, which is slower.

## The files beside the page

The page itself holds only its own run's chunk. Every other one is `backtest_dashboard_files/<build id>/chunk-<id>.js`.

- **Copy, move or delete the page and the folder together.**
- **The files load as scripts,** because a browser does not let a page opened from disk `fetch()` a file.
- **Publishing** (`_publish_page`) renames the new page into place and then deletes the older builds' folders, both under a lock. Nothing after the rename may raise, since the page is already live.
- **Another build's folder is spared** while its `.writing` mark is younger than `DASHBOARD_BUILD_STALE_SECONDS` (2 days).
- **Without the lock,** the page is still published, no folder is deleted and a WARNING says so.
- **`.parking-…` folders** hold chunks until the page is written. One left behind is deleted only once its process is gone.
- **If `backtest_dashboard_files/` cannot be made for the walk's chunks, the build stops.** Do not add a fall-back to memory there. The one that exists is for a build folder that cannot be made later: that page holds every chunk itself.

## Taking up a stopped build

`resume.py` keeps each finished cell in `backtest_dashboard_files/.kept-…`, and the next `--dashboard-only` goes on from there.

- **The folder's name** covers the saved run's file, every module of the package, the Python version and the numpy, pandas and plotly versions. A change to any of them starts over.
- **Inside it, a job's name** covers what shapes its cells: dates, categories, caps, the settings above, the pair ranking, the lists the page already has, the bands, the `k` values and the menus' values (`_kept_inputs`).
- **The Treasury bill yields are kept with it,** because every result subtracts them. If they are lost, the finished cells go too.
- **A damaged chunk file is deleted and made again.** Only its first and last bytes are checked.
- **Not kept:** the size caps, anything with `--workers 1`, and anything with `--no-resume`.
- **It is deleted** once a page with its filter bar is in place, or when a build of another saved run opens its own. A page that lost its bar keeps it.
- **If another build is using it,** a WARNING says so and this build keeps nothing.
- **On a full disk,** free some space, or delete the `.kept-…` folders by hand. No other module deletes them.

## Rebuilding from the saved run

`--dashboard-only` builds the page from `backtest_sweep.pkl.gz`, which each full run saves right after its simulations. The guide has [the command and what it refuses](../../guide/backtest.md#rebuilding-the-page-without-a-backtest).

- **Why changed code is refused:** the menus are simulated with the code as it is at the rebuild. After a change to the simulator, they and the run's own figures would come from two versions.
- **What is compared:** a SHA-256 of each of `backtest._SIMULATOR_MODULES` (`backtester`, `strategy`, `scanner`, `depth_model`, `historical`), and of the `config.py` statements they read. A difference exits 2 unless `--accept-changed-simulator` is given.
- **What does not count:** comments, docstrings, layout, `dashboard.py`, and `config.py` values those modules never read.
- **What counts though it changes no figure:** the text of a log message in those modules, and sometimes another Python version.
- **The format tag:** `config.BACKTEST_SWEEP_FORMAT`. A file with another tag exits 1. Change the tag whenever a saved key or a saved class's fields change.
- **What is saved** is the backtest's own classes and the k tables, never a `LiveSettings`.
- **What can differ from the run's page:** the Treasury bill yields are read again, unless a stopped build kept them. The page keeps the run's own last day.
- **A save that fails never stops the run.** It logs a WARNING and deletes the earlier file, which no longer matches the page.
- **Loading the file runs code,** because it is a Python pickle. Load only a file this program wrote.
