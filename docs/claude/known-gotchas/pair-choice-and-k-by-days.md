# Pair choice, the shared ranking and K by days

How the bot picks between several pairs on one question, how the backtest ranks pairs, and how K by days gives a pair a k measured for the days between its two deadlines. **Both live settings size or pick real trades, and both are off as shipped.** The steps for a person are in the guide: [the settings](../../guide/live-trading.md#the-eighteen-settings) and [the Trading tab's menus](../../guide/live-trading.md#the-trading-tabs-dropdown-bar).

## In this file

- [One score for live runs and the backtest](#one-score-for-live-runs-and-the-backtest)
- [How the backtest ranks pairs](#how-the-backtest-ranks-pairs)
- [Pair choice, the live setting](#pair-choice-the-live-setting)
- [Where live runs and the backtest still pick differently](#where-live-runs-and-the-backtest-still-pick-differently)
- [K by days](#k-by-days)
- [How the backtest measures K by days](#how-the-backtest-measures-k-by-days)
- [Counting the days between two deadlines](#counting-the-days-between-two-deadlines)
- [K by days, the live setting](#k-by-days-the-live-setting)
- [K by days on the pages](#k-by-days-on-the-pages)
- [Warnings before a change that can sell held pairs](#warnings-before-a-change-that-can-sell-held-pairs)
- [Changing a measured rule, and undoing either setting](#changing-a-measured-rule-and-undoing-either-setting)
- [Known limits](#known-limits)

## One score for live runs and the backtest

One question can offer several pairs at once ("by March", "by June", "by July"), and a run opens at most one of them. **`config.expected_monthly_return` is the only expected-return score, on both paths.** If each path had its own, a backtest would not measure the live rule.

The score is what a pair is expected to earn on the money at risk, per 30 days:

```text
(profit_prob ÷ (price_sum + fee) − 1) × 30 ÷ max(1, days_to_close)
```

- **`profit_prob`** is the chance the pair is sized with: `1 − k × mid spread` at whichever k applies, or the model's own chance in model mode.
- **`fee`** is `fee_per_pair_approx`, with each contract's own fee multiplier.
- **`days_to_close`** runs to the later contract's close.
- **It is above zero exactly when Kelly's share before any cap is,** so ranking by it never makes a pair tradeable or not.
- **Two callers:** `strategy.compute_trade`, at the average prices of the sized count, and the backtest's `_simulate_at_discount`.
- **A trade later shrunk to fit the cash keeps its score.** Equal scores keep the order they came in.
- **`profit_ratio` and `monthly_profit_ratio` are not this score.** They say what a win earns, not what is expected.

## How the backtest ranks pairs

`backtest.py --rank-by expected|win-profit` sets the ranking. The default is `expected` (`config.RANK_BY_DEFAULT`).

- **`win-profit`** ranks by the profit if the pair wins, on the contracts' cost, per 30 days. It is kept so an old result can be made again. **Backtest figures recorded in these notes before 2026-12-23 used it.**
- **Pass the choice to every simulation as an argument.** No simulation may read it from `config`, because the page's Rebalance, Sell and "Skip if closing within" menus run in other processes.
- **Where it shows:** the log (`Pair ranking (backtest): …`), the Backtest page and the Models page.
- **A stopped page build** is picked up only by a build with the same ranking.

**The two rankings side by side.** Every full backtest also replays the saved live settings twice on the same pairs and days, once under each ranking, and the page shows both in one table (`backtester._ranking_replays`).

- **Excluded pairs are dropped before the replays** (`backtester._live_tradeable_entries`, the live rule on either contract), so no cash goes to a pair a live run would refuse. The filter bar instead drops a finished run's trades.
- **K by days is set aside in both replays,** which use the set k. It has its own comparison, below. Saved per-category k uses its day-by-day tables.
- **When the replays cannot be made,** the page and the log give one line of reason (`Side-by-side rankings: skipped: …`).
- **A rebuild of the page reads no saved setting.** It shows the settings as they were when the backtest ran.

## Pair choice, the live setting

`LiveSettings.pair_choice` has two values (`config.PAIR_CHOICES`):

- **"Widest gap" (`widest`),** the default, and what a missing setting means. The finder keeps each question's one best pair: tradeable first, then the widest `pB − pA`. `strategy.select_portfolio` then ranks by `monthly_profit_ratio`.
- **"Highest expected return" (`expected`).** The finder hands on every tradeable pair of a question, each is priced from its order book and sized, and `select_portfolio` ranks them by `expected_monthly_return`. When no pair of the question is tradeable, the finder still keeps only the best one.

**Rules at both:**

- **No contract is bought twice, and at most one trade is open per question and event** ([DR-76](ladders-and-held-pairs.md#one-open-trade-per-ladder-dr-76)).
- **`select_portfolio` takes `pair_choice` with no default,** so a caller that forgets it fails instead of ranking the wrong way.
- **For one run:** `--pair-choice widest|expected`.
- **In the saved file,** "Widest gap" is never written, so older code can still read the file. Older code refuses a file that holds `expected`.
- **More order books are read at "Highest expected return".** The log counts them: `Pair choice: … | pairs priced from their order books: N`. Each pair's lines name both contracts, since pairs on one question share a title.

## Where live runs and the backtest still pick differently

At "Highest expected return", both paths buy the same pairs in the same order when given the same prices. Guard test: `tests/test_backtester.py::TestLivePicksWhatTheBacktestPicks`. In a real run these differences remain:

- **How often:** the backtest looks for new pairs once a week, live every scheduled hour.
- **Prices:** the backtest reads candle quotes and a [modeled order book](backtest-valuation.md#the-modeled-order-book), live the real one.
- **Where a pair is scored:** the backtest at the top of its book, live at the average prices of the sized count.
- **Counting days:** the backtest counts calendar days in UTC, live whole 24-hour days from the moment of the run. Live counts one day fewer when a contract closes earlier in the day than the run looks. This can change the pick, mostly among pairs that close soon. The guard test does not show it.
- **The last trade the cash can buy:** live sets aside the most a trade's two orders could take (`TradeSpec.cash_need_cents`), the backtest the expected price. So the two can end on a different last pair, usually one more in the backtest.
- **A settled market with no scheduled close on record,** described next.

**A settled market with no scheduled close can mislead the backtest's ranking.** `backtester._maturity_close` counts to the scheduled close when the record has one, else to the day the market really closed, which nobody could have known at the purchase.

- **What goes wrong:** a market whose event happens early closes early, so a pair that lost that way looks like a quick payout and ranks higher. It can make a result look better or worse.
- **It happens under both rankings** and is left as it is on purpose. A live run always reads the scheduled close.
- **K by days' values are safe from it, but the two runs that compare them are not.** Pairs on one event stay in those runs without a scheduled close.

## K by days

K by days (`config.KByDays`) gives a pair one of three k's, by the days between its two deadlines, in place of the one set k. The groups are 0–7, 8–15 and 16–31 days (`config.DEADLINE_GAP_GROUPS`).

- **A group's own k** is the share of its settled pairs that lost, divided by their average mid spread, at most 1. It needs at least 50 pairs (`K_BY_DAYS_MIN_GROUP_PAIRS`) with at least one that lost.
- **Any other group uses the k of all pairs together.** The page and the log say so.
- **A measured k of 0 is refused,** since it would price every pair as sure to pay.
- **A k of 1 leaves nothing to gain.** With all three at 1, a run buys nothing and says so, once for the run and on each pair's line.
- **The values carry the rules they were measured under** (`KDaysRules`), with the pairs and events behind each k. They check themselves when built, so a damaged file is refused.
- **Do not split by days and by mid spread together.** Too few pairs would be left in each cell.

## How the backtest measures K by days

`backtester._k_by_days_results` measures on the pairs the saved live settings would find: their tier floors, spread band, closing rule and exclusions, not the run's own. One flag of the run still counts: values from a run with `--no-same-event-ladders` cannot be saved while live runs pair two deadlines on one event. When the saved settings trade a model, those are the rules model mode holds fixed (with Model rules at "My rules", your own band and closing rule).

**What keeps later results out:**

- **A pair counts 14 days after its later deadline** (`K_BY_DAYS_SETTLE_DAYS`), and never before the day after both contracts settled. A loss can settle early while a win waits for its deadline, so counting at once would count losses first.
- **No day has values until 100 pairs count** (`K_BY_DAYS_MIN_PAIRS`) and at least one of them lost.
- **A pair across two events is left out unless both closes were dates Kalshi set in advance** (`backtester._close_set_ahead`), since an early ending would put it in the wrong group. The page says how many were left out.
- **Never reuse per-category k's day-by-day tables here.** Before 100 pairs settle, those read later results.

**What it compares** (the page's section `K by Days Between Deadlines`):

- **Three forecasts over the same later pairs:** the set k, one measured k for all pairs, and K by days.
- **Two runs of the saved settings** from the first day with values: the set k, and each day's own values. Both rank by expected return whatever the saved Pair choice, because K by days is allowed with nothing else. Any saved per-category k or model is set aside.
- **The final values** use every pair that counted by the last day. They are the only ones that can be saved for live trading, and no run or score on the page uses them.

**When there are no values,** the page and the log give one reason (`K by days: not measured: …`):

- no usable live settings were saved;
- categories or tags are excluded, and Kalshi's category listing could not be read;
- fewer than 100 pairs settled long enough ago, or none of them lost;
- no pair first priced after the first values has settled long enough to compare on;
- the excluded names are too long: the values keep every one, in at most 32,768 bytes (`K_BY_DAYS_MAX_BYTES`, `config.KByDaysTooLarge`), which is about 400 names of 80 characters.

**The file `k_by_days.json`** sits beside the page and is ignored by git (`dashboard._write_k_by_days`). A full run that measured nothing removes it. `--dashboard-only` never removes it for that reason. No live run reads it.

**Two limits remain:**

- **Pairs that really closed more than 32 days apart are never seen.** The backtest pairs markets on their real closes (`backtester._extract_pairs`), so a pair across two events whose first market closed much earlier than planned is in no value and not in the count left out. Nearly every such pair won, so a k tends to read a little high, mostly in the 16–31 day group. A higher k bets less.
- **The 14-day wait covers what is measured and scored, not what the two runs trade.** Near the end of the data, a pair whose later deadline has not passed is in the backtest only if its event happened early. The side-by-side rankings trade such pairs too.

## Counting the days between two deadlines

**`scanner.pair_gap_days` is the only count, and every reader of a k is handed it.** `config.pair_interval_discount`, `held_pair_kelly_prob` and `pair_k_text` take `gap_days` as a keyword with no default, so a caller that forgets it fails. Guard test: `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_every_reader_of_a_k_names_the_pair_s_days`.

- **Two deadlines on one event:** the days their wording states.
- **Two events:** the days between their closing times.
- **A held pair** is counted as it was when it was bought (`scanner.held_pair_gap_days`).
- **A lone leg** (its partner has paid out) keeps its stated days when both deadlines were on one event. Across two events, its days are known only when the partner closed within 1 day of the deadline its wording states (`PAID_OUT_CLOSE_MAX_DAYS`, `scanner.closed_on_its_deadline`; `_lone_gap_days` in the backtest).
- **With K by days off** the days are never looked at, so days that cannot be read change nothing.

## K by days, the live setting

`LiveSettings.k_by_days` holds the values (on) or `None` (off). With it on, a new pair, an add-on and a Kelly trim all read their k from it, and the lowest of its k's sets how deep order books are read.

**A pair whose days cannot be read, or are over 31, gets no k.** It is not bought, added to or trimmed, and one log line says why (`config.no_days_group_text`). The set k is kept but used nowhere.

**What it needs.** `LiveSettings` refuses it otherwise:

- **Pair choice at "Highest expected return".**
- **No per-category k table and no model.**
- **The settings it was measured with:** tier floors, spread band, "Skip if closing within", and excluded categories and tags (in any order and letter case). Any other value is refused (`K by days was measured under other rules: …`).

**What stays free:** the size cap, rebalancing and the set k, since they move no pair in or out.

**One measured rule is checked only when values are saved:** whether two deadlines on one event may pair (`config.TIME_SERIES_SAME_EVENT_LADDERS`). It is a constant, not a setting, so changing it never stops a scheduled run. It also means a run does not notice that its saved values were measured the other way.

**In the saved file,** off is never written. Older code refuses a file that holds the values.

**For one run:**

- **`--k-by-days '<JSON>'`** takes the exact text of `k_by_days.json`. `--no-k-by-days` turns it off.
- **Exit 2 before any request to Kalshi** when the text is not such values (`--k-by-days: …`), or when the run's flags break a measured rule.
- **`--model` turns K by days off for that run.**
- **Runs the defaults server starts** always get one of the two flags (`config.live_settings_argv`), so they trade the values the page showed.

**In the log,** k has three decimals and its group: `at k 0.600 (8-15 days between deadlines: the group's own k)`. A k just under 1 never reads as 1.

## K by days on the pages

**Trading tab:**

- **The menu** offers No, Yes (the saved values or, with none saved, the latest backtest's in `k_by_days.json`) and Yes (new values), the latest backtest's when they differ. A new backtest never changes the saved values.
- **Values are offered only when a save of them would be taken.** A grey note says why not.
- **While it is on,** Pair choice and the menus of the measured rules are held.
- **The confirmation page** shows the three k's, the k of all pairs together and the set k.
- **A link names the values by their digest.** When neither the saved defaults nor the file holds them any more, the page shows the saved defaults with a banner (409). A form posted from a page that is not out of date is refused (400), with nothing saved or run.
- **A link that does not name K by days keeps it,** and is refused if it breaks what the values need.

**Backtest tab:**

- **Neither setting has a menu there,** since every figure the filter bar shows is at one k. The bar passes both on with each choice, so a value not yet saved survives.
- **A choice that moves a measured rule, or picks per-category k or a model, turns K by days off on the Trading tab.** A red note says so. A field only one side names counts as moved, so in doubt it goes off.

**Models page:** the saved settings' column uses the backtest's own count of the days and its day-by-day values, never the final ones and never the pair database's `gap_days`.

- **A From month that begins before the first values** shows `not measured`, not a return of zero.
- **If a day's values with every excluded name pass the size limit,** the run keeps no model results and logs why.

## Warnings before a change that can sell held pairs

With Rebalance on and no model on either side, `config.rebalance_change_warnings` compares the k a held pair is trimmed at before and after, group by group, when K by days is switched on, switched off or given new values. It names the largest rises.

- **Turning it off** also names the pairs it gave no k, which can then be trimmed at the set k: those whose days cannot be read or are over 31, and lone legs whose partner closed away from its deadline.
- **A new Pair choice alone sells nothing,** so it has no warning.

## Changing a measured rule, and undoing either setting

- **To change a measured rule** (spread band, tier floors, "Skip if closing within" or an exclusion): switch K by days off, save, run a full backtest, then switch it on with the new values. The Trading tab refuses to save such a change with K by days still on.
- **To go back to "Widest gap"** with K by days on: switch K by days off first, or change both in one save.
- **Before running code older than these settings:** save "Widest gap" and K by days off. Older code refuses a file with either, and every live run then exits 2.

## Known limits

- **The values rest on few losing pairs, which come in groups,** because one event can lose several pairs at once. Read them with the pair and event counts beside them.
- **A pair with no day it can be counted on** (no readable settlement or deadline) is in no value and no score, and none is counted on the page.
- **A live run cannot know whether a contract will close early.** It buys a pair across two events at its group's k, while the pairs behind that k are only those whose closes were set in advance.
- **How many more order books "Highest expected return" reads, and how much longer a run takes,** has not been measured on a real run.
