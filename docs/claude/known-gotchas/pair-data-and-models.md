# The pair database and the models trained on it

The pair database, `pair_data.sqlite`, holds every settled pair of contracts that asked one question at two deadlines, hour by hour. The models learn from it to forecast the chance that such a pair pays: four from its pairs, and four from one contract at a time. A live run can use one of those forecasts in place of k, the number that turns a price gap into a chance (model mode, DR-82).

These notes are for whoever changes that code. For what the commands do and what the pages show, read the guide: [the pair database](../../guide/backtest.md#the-pair-database), [the Pairs page](../../guide/backtest.md#pairs-page) and [the models](../../guide/backtest.md#models).

The page has three parts:

- **The database:** from [The pair database](#the-pair-database) to [The rebuild on every full backtest](#the-rebuild-on-every-full-backtest), and its report, [the Pairs page](#the-pairs-page).
- **The models:** [how their results are laid out](#the-models-results-layout), [how they are trained](#the-models), [how a backtest replays them](#the-model-replays), [how to update only them](#updating-only-the-models) and [their page](#the-models-page).
- **Live use:** [model mode](#model-mode-dr-82) and [its choices on the Trading tab](#model-mode-on-the-trading-tab).

In this file:

- [The pair database](#the-pair-database)
- [Contract A, and what a pair paid](#contract-a-and-what-a-pair-paid)
- [Tables, views and checks](#tables-views-and-checks)
- [What a model may read](#what-a-model-may-read)
- [Adding or changing a column](#adding-or-changing-a-column)
- [How the hourly columns are measured](#how-the-hourly-columns-are-measured)
- [Event types and deciders](#event-types-and-deciders)
- [Category and tag columns](#category-and-tag-columns)
- [Opening the database](#opening-the-database)
- [Writing the database](#writing-the-database)
- [The list of potential pairs](#the-list-of-potential-pairs)
- [The rebuild on every full backtest](#the-rebuild-on-every-full-backtest)
- [The models' results layout](#the-models-results-layout)
- [The models](#the-models)
- [Model mode (DR-82)](#model-mode-dr-82)
- [The model replays](#the-model-replays)
- [Updating only the models](#updating-only-the-models)
- [The Pairs page](#the-pairs-page)
- [The Models page](#the-models-page)
- [Model mode on the Trading tab](#model-mode-on-the-trading-tab)

## The pair database

One SQLite file holds every potential pair that settled since 1 January 2024. A pair is YES on contract A, the earlier deadline, and NO on contract B, the later one. "Potential" means the two contracts could have been paired, whether or not the bot traded them. It also holds every contract worded as a dated deadline [on its own](#single-contracts), in a pair or not, hour by hour, in two more tables.

- **Where it is:** `config.PAIR_DATA_FILE`, which is `pair_data.sqlite` in the repo root. Git ignores it and every file that SQLite or the writer can leave beside it.
- **First day covered:** `config.PAIR_DATA_START_DATE` (2024-01-01), whatever `--start-date` a backtest is given.
- **Who writes it:** every full backtest run, before its sweep, and `python3 -m kalshi_betting.backtest --pair-data-only`. See [The rebuild](#the-rebuild-on-every-full-backtest).
- **Who reads it:** the models' training, the Pairs page and `--new-models-only`. No live run reads it. The backtest's own simulations never read it either; the model replays read the forecasts that training made from it.
- **Tests never touch the real file.** Automatic fixtures in `tests/conftest.py` point the database, the backtest cache and the candle cache at temporary folders. Read `config.PAIR_DATA_FILE` when it is used and never copy its value into another module, or those fixtures stop working.

| Module | Its job |
|---|---|
| `pair_features.py` | Names every column, says what it means and works it out |
| `event_types.py` | Reads the kind of event, and who decides it, off the titles |
| `pair_db.py` | Lays out the tables, writes a whole database, opens one read-only |
| `backtester.potential_pairs` | Builds the lists of pairs and single contracts the writer takes, and downloads their prices and trades |
| `backtest._refresh_pair_data` | Hands both lists to the writer |

**Keep these imports as they are** (each module's `TestImports` pins them). `pair_features` may import only `config`, `event_types`, `historical` and `scanner` from the package, because live runs use it to build a model's row. It must never import the backtester, the depth model or a dashboard. `pair_db` never imports the backtester.

To count the hourly rows the pair models may learn from, without changing the file:

```bash
sqlite3 -readonly pair_data.sqlite "SELECT count(*) FROM modelling WHERE buyable = 1"
```

## Contract A, and what a pair paid

### Contract A is the earlier stated deadline

- **Contract A is the one whose wording states the earlier deadline,** never the one whose market closed first. Columns that start with `a_` describe A, and those that start with `b_` describe B.
- **The order has one definition.** `pair_features.stated_order` reshapes the answer of `scanner.same_event_ladder`, which the live finder and the backtest share. Never compare two deadlines anywhere else (`tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_both_finders_apply_the_same_event_ladder_rule`).
- **There is no order** when a deadline cannot be read or both fall on one day. Such a pair is left out.
- **A deadline ends at 00:00 UTC on the day after the stated day.** "By Mar 14, 2025" ends at 00:00 UTC on 15 March 2025. `pair_features.deadline_end_ts` is the only place that works this out. The hours to a deadline are below 0 once it has passed.
- **Never measure the time left to a market's recorded close.** A "by <date>" market closes early once its event happens, so its close gives the outcome away.

### What the pair paid

| Contract A | Contract B | `pair_paid` | Why |
|---|---|---|---|
| YES | YES | 1 | The event happened before both deadlines |
| NO | NO | 1 | It did not happen by either deadline |
| NO | YES | 0 | It happened between the two deadlines |
| YES | NO | empty | Impossible: an event that happened by the earlier date also happened by the later one |

**An impossible pair is stored but never modelled.** It has `impossible` = 1, keeps its hourly rows, is counted in the meta table and is left out of the `modelling` view. `pair_features.pair_paid` holds the rule and refuses any result but `'yes'` or `'no'`.

## Tables, views and checks

For any column's meaning, unit and way of measuring, read `pair_features.COLUMN_MEANINGS`. It covers every column of every table and view except the one-hot ones, and a test checks that none is missing.

| Table | One row for each | Holds |
|---|---|---|
| `meta` | Fact about the whole file | A key and a text value |
| `contracts` | Contract | Titles, category, tags, stated deadline, times, result, fee multiplier |
| `pairs` | Pair | Its two contracts, pair facts, outcome, first and last hour |
| `snapshots` | Pair and whole UTC hour | The 83 hourly columns |
| `onehot_columns` | One-hot column | Which category or tag it stands for, on which contract |
| `pair_onehot` | Pair | 0 or 1 for each category and tag |
| `single_contracts` | Contract stored on its own | Titles, category, tags, question, stated deadline, times, result, event types, quoted hours |
| `contract_hours` | Single contract and quoted whole UTC hour | The contract's own hourly columns and a draw |

- **`pair_hours` is the view for reading.** It has every hourly row, impossible pairs included, with titles, categories, tags and outcomes.
- **`modelling` is the view for pair models.** It leaves out impossible pairs. It holds four columns to find a row by, then the columns a model may read, then the outcomes. The pair models learn only from its rows with `buyable` = 1, the hours in which the pair could be bought. The single-contract models learn from `contract_hours`.
- **Times in `contracts` are for reference; training reads three of those in `single_contracts`.** The opening, or else the first quoted hour, helps decide which contracts are one event. The settlement decides which months a contract teaches. The first quoted hour goes into its vote. All of these times are whole Unix seconds, with any fraction dropped, not rounded.
- **The meta keys are `pair_db.META_KEYS`,** each with its meaning. Every value is text. The reader checks only `format`. The ten facts about the market data (`pair_db.PROVENANCE_KEYS`) come from the writer's caller, because the writer never sees that data.

### What the tables refuse

`pair_db._layout_statements` writes the whole layout, with its checks. SQLite refuses a row that contradicts itself: a payout that does not follow from the two results, a gap of 0 days or less, a flag that is not 0 or 1, or text or bytes where a number belongs.

- **Hand SQLite plain Python numbers.** It stores most numpy numbers as raw bytes. A missing value (NaN) is stored as empty (NULL).
- **The single contracts' tables are checked the same way,** and hold one row for each ticker and one for each contract and hour.
- **Every pair needs exactly one `pair_onehot` row,** impossible pairs included. `modelling` joins that row, so a pair without one would vanish from the view with no error.
- **Whoever writes a database must match hourly rows to pairs.** Each hourly row must belong to a stored pair, and each pair's `first_ts`, `last_ts` and `hours` must match its rows. The reader does not check this, because reading millions of rows on every open would be slow.
- **The layout is made in two steps:** `create_tables`, then `finish_layout` once the one-hot columns are known. The two indexes, on the hourly rows' times and on the single contracts' draws, are built last, which is faster than keeping them up to date row by row.

## What a model may read

**Nothing a model reads may give the outcome away.** `pair_features.model_input_columns` is the list: the 83 hourly columns, the 21 pair facts, then the one-hot columns. The meta table stores that list and `modelling` shows its columns in the same order.

These are never on the list:

- **Outcomes:** `pair_paid`, `impossible`, either contract's result.
- **Times:** the row's hour, and any open, close or settlement time.
- **How long the pair lasted:** `first_ts`, `last_ts`, `hours`. A pair whose event happens early closes early, so it has fewer rows.
- **Names and text:** the pair's number, tickers, titles, and the category, tag and grouping text.
- **A single contract's own facts:** its number, its question, each hour's draw, and its first quoted hour and count of quoted hours.

`NEVER_MODEL_INPUTS` in `tests/test_pair_features.py` holds the forbidden names. Add any new outcome or time column to it.

Three more rules keep the future out of a row:

- **A row reads only candles that ended, and trades made, at or before its hour** (`tests/test_pair_features.py::TestNoCandleFromAfterTheHour`).
- **A pair's rows stop before either market closed or settled.** See [A pair's hours](#a-pairs-hours).
- **A contract at a third deadline counts only when its deadline is old enough.** See [The pace of the neighbouring deadlines](#the-pace-of-the-neighbouring-deadlines).

## Adding or changing a column

**A new column is always on.** Give it no setting, flag or switch ([the rule](../key-patterns/code-rules.md#new-data-columns)). To add one, do every step, in this order:

1. **Name it** in `pair_features.py`: `_snapshot_columns` for an hourly column, `PAIR_INPUT_COLUMNS` for a fact about the pair. An hourly column that each contract has on its own is named there twice, with `a_` and with `b_`. `CONTRACT_COLUMNS` takes it from there, so the database also stores it in `contract_hours`, under its name without `a_` or `b_`. The database stores every pair fact but `gap_days` as 0 or 1 (`pair_db.create_tables`). A new event type or decider goes in `event_types.py` instead, with its meaning and its rule, and joins both lists by itself.
2. **Give its meaning,** with its unit and how it is measured, in `COLUMN_MEANINGS`. A column that each contract has on its own needs three: one for each of its two names in step 1, and one for its name without `a_` or `b_`, in `_single_contract_meanings`.
3. **Work it out** in one place: `contract_columns` for an hourly column each contract has on its own, `snapshot_columns` for one that compares the two, or `pair_columns` for a fact about the pair. The database's writer and live scoring (`model_live.build_row`) both call the last two, and `snapshot_columns` calls the first for each contract, so there is no second copy of the sum. The writer also calls the first for each single contract. If the column needs data they are not yet given, hand that data over in every caller.
4. **Make live runs read what it needs.** A live run reads one-minute prices only for a model that reads one of `VOLATILITY_COLUMNS` or `VOLATILITY_RATIO_COLUMNS`, trades only for one that reads one of `TRADE_COLUMNS`, and later deadlines only for one that reads `NEIGHBOUR_COLUMN` (`model_live.reads_minutes`, `reads_trades`, `reads_later_deadlines`). Cover the new column there if it uses any of them. When a live read fails, give the pair no score, as `TRADES_UNREAD` does. Never pass the failure on as an empty value.
5. **Make the models read it.** With `config.MODEL_RESHAPED_INPUTS` on, as shipped, a stored column reaches a model in one of two ways only. Choose one:
   - **As it is stored:** add it to `pair_features.KEPT_AS_STORED_COLUMNS`. A pair fact there is still left out of a month's model when too few events have it ([the columns a model reads](#the-columns-a-model-reads)).
   - **Reshaped:** work it out in `model_wrappers.ReshapedInputs._reshape`, and add the name it makes, with its meaning, to `config.MODEL_RESHAPED_COLUMNS`. A name missing from that list is dropped without a word. For the single-contract models, do the same in `ContractInputs._reshape` and `config.MODEL_CONTRACT_RESHAPED_COLUMNS`.
6. **Write its short definition** in `input_definitions.py`, for every name the models read, with a formula where words alone do not say how it is worked out. A new event type or decider gets one by itself. `tests/test_input_definitions.py` fails for a name without one.
7. **Change `_RESHAPED_VERSION`** in `model_lab.py`, and `_CONTRACT_RESHAPED_VERSION` for a column the single-contract models read, so no model trained without the column is used again. For a change to `ReshapedInputs`, see also [After you change the training code](#after-you-change-the-training-code).
8. **Give `config.PAIR_DATA_FORMAT` a new value.** `tests/test_pair_db.py::TestRefusals::test_another_format_is_refused` lists the next number as a wrong format, so move that list on too.
9. **Update the tests that hold their own copy:**
   - The made-up databases: `tests/pair_data_fixture.py`, which works out every value apart from `pair_features`, and `tests/model_lab_fixture.py`.
   - The lists and counts of columns in `tests/test_pair_features.py`, `test_pair_db.py`, `test_pair_page.py`, `test_model_changes.py`, `test_model_wrappers.py` and `test_model_live.py`.
   - `test_model_wrappers.py::test_every_stored_column_is_read_or_left_out_on_purpose` fails for a column the reshaping step does not read. Adding the name to its `left_out` set passes the test but gives the column to no model.
10. **Record the training code** with `python3 -m tests.test_training_versions`, then run all the tests.
11. **Update the counts of columns** in these notes and in `docs/guide/`.
12. **Run a full backtest.** It rebuilds the database, trains the models again and replays them. `--new-models-only` cannot do this, because it does not rebuild the database.
    - **For newly trained models alone, two shorter commands are enough:** `python3 -m kalshi_betting.backtest --pair-data-only`, then `python3 -m kalshi_betting.model_lab`. A live run can use the files they make.
    - **What that leaves out:** the Backtest and Models tabs keep their older results, and `--new-models-only` is refused until the next full backtest.
13. **If live runs use model mode, save a newly trained model** on the Trading tab. Until then they exit 2.

**Any change to a table, to what a column means, to how it is measured or to an event-type rule needs a new `PAIR_DATA_FORMAT`.** An old file is then refused, not misread. Two things follow:

- **Every saved model of the old format is refused.** A live run in model mode exits 2 until you save a model trained on the new format, or turn model mode off, on the Trading tab.
- **The first rebuild after the change has no smallest number of pairs to keep,** because the old file can no longer be read. Check its counts yourself.

## How the hourly columns are measured

`COLUMN_MEANINGS` and two docstrings in `pair_features.py` define every column: `contract_columns` for one contract's own, `snapshot_columns` for the ones that compare a pair's two. This section covers the parts that are easy to get wrong.

### A pair's hours

- **First hour:** the first whole UTC hour by which both contracts have a candle (one hour of a market's prices).
- **Last hour:** the last one before the first of four times: the two recorded closes and the two settlements (`pair_db._rows_end_ts`). Both kinds of time count because a record can carry a close later than its settlement, and rows after a settlement would give the outcome away.
- **Rows after A's deadline are kept,** and models learn from them. A market can stay open past its stated deadline, so `a_hours_to_deadline` can be below 0.
- **A pair with no such hour has no rows** and is left out.

### One candle for each quote

- **All of a contract's quotes at an hour come from one candle:** its latest that ended at or before that hour. Never take one price from one candle and another price from another. The backtest reads a Monday's prices the same way.
- **A candle more than 168 hours old counts as no quote** (`config.PAIR_FEATURE_MAX_CARRY_HOURS`). The prices, the open interest and all that is built on them are empty. The quote age still shows the candle's age. Exactly 168 hours is still used.
- **YES ask:** used only above $0 and below $1. An ask of $1 means nobody sells YES. `historical.usable_candle_ask` is the shared rule.
- **YES bid:** used only above $0 and below $1, so a real 1-cent bid counts. A bid of $0 means nobody bids, and reads as empty.
- **NO ask:** used exactly as the candle stores it, because the backtest's Kelly gate reads it that way. It is $0.99 (`config.CANDLE_NO_ASK_CEILING`) when nobody bids YES. Do not read it with `usable_candle_ask`, which takes a $0.99 NO ask for no quote.
- **Every price comparison allows `config.PRICE_EPSILON`** for rounding noise.

### The two mid spreads

A mid is halfway between a contract's YES ask and YES bid. A mid spread is B's mid less A's. Two columns hold one, and they differ when nobody bids:

| Column | Reads | When a contract has no YES bid |
|---|---|---|
| `mid_spread` | The real bids | Empty |
| `gate_mid_spread` | The NO asks as stored | Has a value, from a NO ask of $0.99 |

Both come from `config.time_series_mid_spread`, the bot's one formula. `gate_mid_spread` is what the backtest's Kelly gate reads, and `buyable` and the pace column use it.

### When an hour counts as buyable

`buyable` is 1 only when all of these hold. A missing value fails every test, so it never reads as buyable.

- Both contracts have a YES ask and a NO ask.
- Both YES asks are from $0.01 to $0.99 (`config.PAIR_FEATURE_QUOTE_RANGE`), both ends included.
- Neither book is crossed: a contract's YES ask plus its NO ask is at least $1.
- `gate_mid_spread` is above 0.
- The cost plus the approximate fee is below $1. Each contract is charged its own fee multiplier.

These copy the tests of the backtest's entry step, which writes $0.01 and $0.99 itself. Change both together (`tests/test_pair_features.py::TestQuoteRangeParity`).

### Movements and volumes

- **The windows** are the last hour, day, 7 days and 30 days (`config.PAIR_FEATURE_WINDOWS`).
- **A movement** is the value now less the value one window earlier. The earlier value is read by the same rules at that earlier moment, its own 168-hour limit included. If either is empty, so is the movement.
- **A volume** adds up the candles that ended inside the window. It is 0 when the contract had candles before but none in the window. It is empty when there was no candle at all yet, or when every candle in the window lacks a usable volume. Volume has no age limit.
- **The volume rule is written twice,** here and in `depth_model.volume_24h`, because a module on the live path may not import the depth model. Change both together (`tests/test_pair_features.py::TestVolumeRule`).

### Percent differences

These columns say how far apart the two contracts' volumes, or open interests, are: B less A, in percent of the average of the two. A second column with `abs_` in its name drops the sign.

- **What is compared:** the volumes over the last hour, day and 7 days (`config.PAIR_VOLUME_DIFF_WINDOWS`), not 30 days, and the open interest at the hour itself.
- **The range is -200 to 200.** 200 means only B had any, and -200 only A. Two equal numbers give 0, two zeros included.
- **Why the average and not A's own number:** A often has no trades, and a percentage of nothing has no value.
- **Open limit:** the figure does not say how many contracts there were. One trade against none reads 200, as a thousand against none does. The volume and open interest columns hold the counts.
- **Often 0:** in the database of 25 December 2026, the two volumes over the last hour were equal in about 79% of the buyable hours, mostly with no trades on either side.
- **No accuracy test has been run on these columns.**

### Net buying

Net buying says which side of a contract buyers were paying up for over the last 7 days (`config.PAIR_NET_BUYING_WINDOW`). It runs from -1 (every contract was bought as NO) to 1 (every one was bought as YES).

- **It is not open interest.** Each open contract has one YES holder and one NO holder, so open interest is always the same on both sides.
- **The side is the one Kalshi says paid the asking price:** `taker_outcome_side`, or the older `taker_side` when that is missing. `historical.parse_trade` is the only reader of a trade, for the backtest and live runs alike.
- **It is empty below 5 trades in the window** (`config.PAIR_NET_BUYING_MIN_TRADES`), and when the contract's trades are not known in full. Never work it out from part of the trades: the result would look like an answer.
- **It counts the bot's own trades too.**
- **A live run asks Kalshi for trades only when its model reads one of the three net buying columns.** It never caches them.

### The pace of the neighbouring deadlines

`gap_over_neighbour_pace` says how much wider a pair's price gap is than the prices around it suggest. Above 0 means the days between A and B are priced as likelier than the days before and after.

1. A contract's price is the chance that the event has happened by its deadline. So prices at two deadlines give a daily rate for the days between them.
2. One rate runs from now to A's deadline. The other runs from B's deadline to C's, where C asks the same question at a later deadline.
3. The average of the two rates, over the days between A and B, gives the gap to expect. The column is `gate_mid_spread` less that gap, in dollars.

Example: A costs 19¢ with 81 days left, B 34¢ with a deadline 12 days later, and C 39¢ with one 16 days after that. The two rates average 0.0038 a day, so the expected gap is 3.6¢. The real gap is 15¢, so the column is 11.4¢.

- **Which contract is C:** the nearest later deadline, at most 31 days after B's (`config.MAX_DEADLINE_GAP_DAYS`, the limit for any pair), whose market is still open and whose current YES ask is from $0.01 to $0.99.
- **When it is empty:** there is no such contract, a price is missing, or less than 1 day is left to A's deadline (`config.PAIR_PACE_MIN_DAYS`).
- **A price of C below B's** reads as no chance on the days between, because it cannot truly be so.
- **Never let C count just because it is in the database.** The database holds only settled contracts. One whose deadline is still ahead is there only because its event already happened, so its mere presence would tell a model how the pair ended. C therefore counts only when its deadline was at least 14 days before the data was gathered (`config.MODEL_LABEL_SETTLE_DAYS`, `pair_db._later_deadlines`).
- **A later contract with no candles is passed over for the next one.** The column must not go empty because of it. Such a contract often closed soon after it was listed, and that was not yet known at the earlier hours.
- **How often it has a value:** in the database of 25 December 2026, 1,825 of 3,337 pairs had a usable later contract. Another 340 had only ones that were too recent.
- **Live runs must find the same C.** `scanner.same_question_later` applies the finder's own wording, deadline and one-series tests (`tests/test_potential_pairs.py::TestLaterDeadlinesLiveAndStored`). It runs only when the model reads this column. Such a run also keeps every market it fetches (`main._needs_every_market`), because it needs contracts it would never buy.
- **Open limit:** for contracts on two events, the database lists C only if it closed within 32 days of B, by recorded close. A live run cannot test that, so the two can differ.

### Volatility

Volatility says how much something jumped on the way: contract A's price, contract B's price, or the gap between them (`a_volatility_1h`, …, `spread_volatility_1m`). A movement cannot say it: a price that goes 40¢, 48¢, 40¢ and one that stays at 40¢ both moved 0.

- **The figure** is the standard deviation of the one-minute moves in the window, in dollars. 0.002 means a usual minute's move was about 0.2¢ away from the average one. It is not scaled to an hour, a day or a year.
- **The windows** are the last hour, day, 7 days and 30 days (`config.PAIR_VOLATILITY_WINDOWS`). All are measured from minute to minute, so they compare as they stand, and the 30-day one is the pair's usual level. See [how the minutes are read](#volatility-from-one-minute-prices).
- **The price is the one behind `gate_mid_spread`,** where a missing bid counts as 1¢. So there is a figure when nobody bids, and it can disagree with the movement columns, which read real bids. The gap is measured move by move, never worked out from the two contracts' own figures.
- **It is empty** when fewer than half of the window's moves are known (`config.PAIR_VOLATILITY_MIN_SHARE`). So a 30-day figure can rest on 15 days.
- **A minute in which nobody offers YES has no price,** so a move into it, out of it or across it is not counted. A price that stands at 2¢, has no seller for an hour and comes back at 50¢ can read 0 (`tests/test_pair_features.py::TestVolatility`).
- **Much of it is not trading.** A bid that comes or goes, or an ask that shifts, counts as a move. An order that leaves and comes back within a minute or two counts twice. In real pairs, 70% to 73% of the squared moves from hour to hour came from hours in which the contract did not trade; the share was not measured for one-minute moves. Never read a high figure as proof of trading, nor as a sign of a market nobody trades: the highest 1-day figures came with more trading than the rest.
- **Sums are exact,** in whole units of $0.00005, so a live run, which reads only the last 30 days, gets the database's figure to the last digit however long the contract's history. Keep them whole numbers. The unit is half of Kalshi's smallest price step, $0.0001, because a price is halfway between two quotes; a finer one could overflow 64 bits over 30 days.
- **Nine more columns set a shorter window against a longer one,** in percent: the hour of the day, the hour of the 7 days and the day of the 7 days (`config.PAIR_VOLATILITY_RATIOS`), for each price and the gap (`a_volatility_pct_1h_of_1d`, …). Above 100 means jumpier than usual. They are empty when either figure is, and when the longer one is 0: a price that never moved gives nothing to compare with, and a filled-in 0 or 100 would claim something. They cannot grow without limit: the most they can reach is about 690, 1,830 and 360, when all the longer window's jumps fell in the shorter one and half its moves are known.
- **No accuracy test has been run on these columns.**

### Volatility from one-minute prices

Each hour gives 60 one-minute moves, on Kalshi's [one-minute prices](backtest-data.md#one-minute-prices). A window adds up the hours it holds.

- **A minute with no record is a minute in which nothing changed,** so the last price stands. A quiet hour reads 0.
- **Every hour opens at the hourly price,** which stands until the hour's first one-minute record. So each hour stands alone, and a fault in one never reaches the next. A live run needs the records of its 30 days and none before.
- **Missing records would look like calm, so they are tested for.** The price after the hour's last record must equal the hourly price at its end, and an hour with an hourly record must have a one-minute one (`pair_features.minutes_complete`). All 76,506 hourly records checked on 29 December 2026 had one. The second test catches an empty reply for an hour whose price ended where it began. When either fails, the database counts none of that hour's 60 moves. A live run gives the pair no score when any hour of its 30 days fails. Never fill the hour in.
- **What the tests cannot see:** records missing from an hour that still has one, when its last price is right. So a reply with a record that cannot be read counts as a failed read, in the download and live. In a test build of 363 real pairs (66,234 hourly rows, 29 December 2026) every hour passed the test, as did the last 30 days of 30 contracts open that day.
- **It says something the movements do not.** In 16% of the hours in which a contract A's price moved, it ended where it began (37 real pairs, 29 December 2026).

## Event types and deciders

`event_types.py` reads a contract's titles and sets 19 facts to 0 or 1: 16 kinds of event, such as `type_ipo`, and 3 that say who decides it. A pair's come from contract A's titles, and a single contract's from its own (`pair_features.contract_event_types`).

| Column | Meaning | Example |
|---|---|---|
| `decided_by_one` | One person or company can make it happen | An IPO, a resignation |
| `decided_by_group` | Several have to agree | A bill, a court ruling |
| `decided_by_no_one` | Nobody decides it | A price level, the weather |

- **A question gets at most one type and one decider.** The first rule that matches wins, so keep a narrow rule above a wider one.
- **A question no rule recognizes gets 0 in all 19.** Never guess.
- **The rules read only titles,** never a price, a date, a category or a result, so they cannot give the outcome away.
- **A changed rule changes stored values,** so it needs a new `config.PAIR_DATA_FORMAT`.

**The rules are sometimes wrong.** Each count below was made on market series the rules had not been written from:

| Checked on | Wrong type | No type |
|---|---|---|
| 180 series, first check | 6 (3%) | 41 (23%) |
| 250 random series, after the rules were improved with those 180 | About 8 (3%) | About half |

In the second check, one or two deciders were doubtful as well. On the pair database's own 444 questions, 49 (11%) got no label. The date of that count is not recorded.

## Category and tag columns

Each Kalshi category and tag becomes a 0-or-1 column, once for contract A and once for contract B. "Science and Technology" on contract A is `a_cat_science_and_technology`.

- **Labels come from Kalshi's series listing through `pair_features.contract_labels`.** Never use `historical.series_labels` here. It keeps only the first tag, and files a series with none under words that are not Kalshi's.
- **A series missing from the listing** gives an empty category and no tags.
- **Two labels can shorten to one name.** The first in sorted order keeps it, and the next gets `_2`. To see what a column stands for, look in the `onehot_columns` table, not at its name.
- **Names are checked before they go into SQL** (`pair_features.checked_onehot_names`): lower-case letters, digits and underscores, and never the name of another column.
- **SQLite allows 2,000 columns in a table or view.** Kalshi's categories and tags could give about 870 (a count whose date is not recorded). A database that would pass the limit is refused before anything is replaced.

## Opening the database

**Open the database only with `pair_db.open_read_only`.** It cannot change the file, create one or attach a second one. The caller closes the connection.

It raises `PairDataError`, naming the file, when:

- the file is missing or is not a regular file;
- a `-journal` or `-wal` file sits beside it, because SQLite could read that as part of the database;
- it is in write-ahead-log mode, because opening it would create files beside it;
- SQLite cannot open or read it, or it is not a SQLite database;
- it has no `format`, or not today's `config.PAIR_DATA_FORMAT`;
- a pair has no `pair_onehot` row;
- a pair disagrees with its contracts: a missing contract, another result, ladder flag or category, or a `gap_days` that is not the days between the stated deadlines.

It never reads the hourly rows, so it cannot tell you that they are wrong.

## Writing the database

`pair_db.write_pair_data` builds a whole database from a list of pairs, a list of single contracts and three readers: hourly candles, one-minute candles and trades. It judges the pairs and contracts, never the market data: it reads no market record and parses no date.

### Which pairs are left out

A pair is left out under the first of these reasons it fails, in this order (`pair_db.LEFT_OUT_KEYS`). The counts are in the meta table and on the Pairs page. Stored pairs plus these counts equal the pairs in the list.

| Reason | What it means |
|---|---|
| `deadline_unread` | A stated deadline could not be read |
| `same_day_deadlines` | Both deadlines fall on one day |
| `duplicate` | The same two contracts came earlier in the list, in either order |
| `no_close_time` | A contract has no recorded close |
| `no_settlement_time` | A contract has no settlement time |
| `bad_result` | A result is neither yes nor no |
| `no_candles` | A contract's candles are missing or cannot be read |
| `never_open_together` | No whole hour in which both contracts had a candle and neither had closed or settled |

`impossible` is counted beside them, but those pairs are stored.

### Single contracts

Each contract handed over on its own is counted once: stored, in `contracts_without_candles` when its hourly candles are missing or cannot be read, or in `contracts_left_out` for its own record. Neither stops the build.

- **A backtest hands over every contract the exact test keeps** ([the two filters](#the-two-filters)), each once, the pairs' contracts included.
- **Its question is stored in the form two listings of it share** (`backtester._shared_question`). Kalshi sometimes lists one question twice in slightly different words ("vote on SAVE America Act", "vote on the SAVE America Act"). The stored form is the one the one-trade-per-ladder rule compares (`scanner.ladder_keys`): it ignores case, "the", "a" and "an", quote marks and ?!:;(), and keeps every number. A question with nothing left keeps its own words. **Known limit:** "Before Mar 20" and "By Mar 24" of one question count as two questions.
- **Left out for its record:** no question, no stated deadline read from its wording or one of 31 December 9999 (the last day a date can hold, and its hours to deadline would run to the day after it), a result that is neither yes nor no, no close time, no settlement time, or a time after the day the data was gathered.
- **Stored hours are quoted hours only,** from its first candle up to the first of its close and its settlement: a YES ask from $0.01 to $0.99 and a NO ask, the two together at least $1 (`contract_columns`' `quoted`). A contract with candles but no quoted hour is stored with `quoted_hours` 0.
- **A ticker handed over twice is one contract,** its first record.
- **Its event types are its own,** and the meta count `pairs_with_other_event_types` counts the stored pairs whose two contracts' types differ.
- **No fee is stored:** the pair search writes a series' fee multiplier only on the pairs' contracts.

### What stops the whole build

- **Two different records of one ticker.** A contract has one row, so every pair must agree on it.
- **A pair's contract with a time after the day the data was gathered.** This catches a time in milliseconds, which would stretch one pair to hundreds of millions of rows. **Open limit:** one settled market whose record keeps a later close refuses every rebuild until that day has passed. The WARNING names the contract, and the old file stays. A single contract with such a time is only counted.
- **Too few pairs** (`TooFewPairsError`), when the caller gave a smallest number.
- **Candles, trades or a series entry of the wrong kind,** too many one-hot columns, or a file SQLite left beside the database.
- **A call that is wrong in itself** raises `ValueError` before anything is written.

The writer does not refuse a build in which every pair is left out. Its caller must, as the backtest does.

### The safe swap

**A reader finds the whole old database or the whole new one, never part of one.** Keep every step:

1. The writer builds in a temporary file in the same folder, `.pair_data.sqlite.<process id>.tmp`.
2. It flushes that file to the disk, because SQLite was told not to wait for the disk.
3. It renames the file over the old one, in one step.

- **On any failure, Ctrl-C included,** the temporary file is removed and the old database is unchanged.
- **It refuses to start, and again to swap, while a `-journal`, `-wal` or `-shm` file sits beside the old database.** SQLite could read it as part of the new one. Delete that file only when no program has the database open.
- **A build that was killed leaves a temporary file, which can be gigabytes.** The next build removes it, but only when its process has ended. It never touches the file of a running process, because two backtests can build at once.

### The memory rule

**The writer never holds every market's candles, every market's trades or every hourly row.** Keep it so, because the hourly table has millions of rows.

- **It keeps 64 contracts' candles and 64 contracts' trades** (`config.PAIR_DATA_LEG_CACHE_SIZE`), and drops the one used longest ago. Pairs are worked through in ticker order, so a ladder's contracts are usually read once.
- **It inserts 5,000 rows at a time** (`config.PAIR_DATA_INSERT_BATCH_ROWS`), so under about 17 MB of hourly rows wait. A batch of one-hot rows can reach about 35 MB.
- **Single contracts are worked through one at a time,** after the pairs, so only one contract's hours are worked out at once.

### Reading its log

The last line, `Pair database: wrote ...`, gives the size, the time, the peak memory and every count of the pairs but one. The line before it, `Pair database: single contracts: ...`, gives the single contracts' counts and that one: the stored pairs whose two contracts' event types differ. Five of the last line's counts, all about the pairs and none about the single contracts, are only in the log:

- contracts whose recorded close is later than their settlement;
- contracts whose trades are not known in full, so their net buying is empty;
- contracts with no one-minute prices, so their volatilities are empty;
- hourly rows whose one-minute prices are incomplete, so that hour's moves are not known;
- pairs with a contract at a later deadline to compare with.

The same pairs, single contracts, candles, trades, series listing and last day of data give the same tables. Only the build time and the peak memory differ. A later last day can fill in more of the pace column, because more later deadlines are then old enough to count.

## The list of potential pairs

`backtester.potential_pairs` finds every pair and every single contract the database could hold and downloads their hourly candles, one-minute candles and trades. It shares the backtest's search (`_search_settled_pairs`), so every pairing rule is the same. It differs in these ways:

| | The database's list | The backtest's pairs |
|---|---|---|
| Starts | 1 January 2024, always | At `--start-date` |
| Market test | Wording only | Must also be open at a Monday checkpoint |
| Same-event ladders | As `config.py` ships them | Also follows `--no-same-event-ladders` |
| Scheduled closes | Never read | Read, unless switched off |

- **Short-lived pairs are kept.** A pair that opens and closes between two Mondays is in the list, though the backtest never sees it. Live runs look for pairs many times a day, so they can buy one. In December 2026 about 27% of the list's pairs were ones the backtest's own search never formed.
- **Every pair the backtest finds is in the list,** given the same start date and markets (`tests/test_potential_pairs.py::TestTheListHoldsEveryBacktestPair`).
- **A pair with a contract that has no ticker or event ticker is left out,** with one WARNING that gives the count. So is such a contract on its own, with a WARNING of its own.
- **Never read a scheduled close here.** The database orders pairs by stated deadline and ends their rows at recorded times. `tests/test_strategy.py` pins this.
- **Its log lines start with `Pair database list:`,** so they cannot be mistaken for the backtest's.

### The two filters

**The download filter must never drop a market that the exact test would keep.** They run at different times, because the download comes before the event titles are known.

| | Download filter | Exact test |
|---|---|---|
| Function | `backtester._could_ever_pair` | `backtester._could_pair_exactly` |
| Runs | While the market list is put together, without event titles | Twice over that list, with event titles |
| Drops a market when | Its own wording is known, and is not a "by <date>" deadline that names a date | Its wording is anything but such a deadline |
| Unsure | Keeps it | Drops it |

- **Why the first is safe (DR-69):** one field decides how a market's wording is read, the first of the outcome label, the title and the event title that names a deadline. If the label or title decided, the event title cannot change the answer. If neither did, the market is kept.
- **Why the second loses no pair:** the pair finder asks the same of each market in every pair it forms.
- **The guard** is `tests/test_potential_pairs.py::TestTheTwoFilters`.

### The list's own file, and when to rename its tag

The markets are saved in `backtest_cache/settled_markets_2024-01-01_pair-data-v1_nomve.jsonl.gz`. The `pair-data-v1` part is `config.PAIR_DATA_PREFILTER_TAG`, which keeps this file apart from [the backtest's own list](backtest-data.md#the-assembled-market-list-and-its-file-name).

- **Rename the tag when the download filter, or a wording rule it uses, can keep a market it used to drop.** Under the old name, the saved list would be used without those markets, and nothing would say so.
- **Leave the name when the filter only drops more,** or keeps exactly what it kept.
- **A test makes you decide.** `tests/test_potential_pairs.py::TestTheDownloadFilterName` compares a hash of the filter's code and of every scanner function and table it reaches. It fails on any change but to comments and docstrings, and says what to do. A second test there refuses code in `backtester.py` or `scanner.py` that changes such a table outside the statement that creates it, because the hash would not see that change.
- **What a rename costs:** the next backtest puts the whole list together again. That took about 33 minutes on 17 December 2026, when every archive day also had to be downloaded again.
- **This tag is not `PAIR_DATA_FORMAT`.** The tag names a list of markets, and the format names the database's columns. Change each for its own reason.

### Candles and trades

- **The pairs' contracts are downloaded first, then the contracts in no pair** (`backtester._fill_contracts`, called once for each). What the first download missed can stop a build; what the second missed never does. Keep the two apart, and take the shares a build is refused on from the first alone.
- **What the second download missed** is one line that starts `Pair database list: the second download`. It is a WARNING when more than 5% of those contracts have no hourly or no one-minute prices (`config.PAIR_DATA_MAX_FAILED_SHARE`).
- **Two open limits of the second download.** It runs even when the first already missed too much for a build, because a build is refused only once both are done; what it saves is used by the next run. And should more than 5% of the contracts in no pair never have prices at Kalshi, its WARNING would be logged on every run; how many do is not measured.
- **The second download is by far the larger the first time:** hourly prices for 14,693 contracts, the trades of about 13,400 and about 244,000 requests for one-minute prices (worked out from the saved files in December 2026). How long that takes is under [one-minute prices](backtest-data.md#one-minute-prices).
- **Candles** go into the cache the backtest uses, one file for each market. See [when a saved candle file is reused](backtest-data.md#when-a-saved-candle-file-is-reused). A market whose request failed is not saved as empty, so the next build asks again.
- **Trades** go into `backtest_cache/trades/`. A file is written only when the trades add up to the market's total volume, so a saved file always holds every trade. It is never downloaded again, even with `--no-cache`, because a settled market trades no more.
- **A market gets no file and an empty net buying** when its trades cannot be read to the end, do not add up to its volume, or its volume cannot be read. Each of the two downloads counts its own such markets in one WARNING, and the next build asks again. It never stops a build.

## The rebuild on every full backtest

`backtest._refresh_pair_data` rebuilds the file after Kalshi's series listing is read and before the models train. Keep it after the listing: the list of pairs reads each series' fee multiplier from the file that download has just written. **A failed rebuild never stops the backtest or changes its exit code.** It is one WARNING that starts `Pair database not rebuilt`, and the old file stays. Ctrl-C still stops the run.

### When a rebuild is refused

- **The list has no pair,** or none of the pairs' markets got candles.
- **More than 5% of the pairs' markets got no candles** (`config.PAIR_DATA_MAX_FAILED_SHARE`). On 17 December 2026 it was 22 of 2,292, about 1%. **Open limit:** some markets miss on every run. If those alone ever pass 5%, every rebuild is refused until you raise the share.
- **The one-minute prices are missing for more than 5% of the time the pairs' markets were open** (the same setting). It goes by time and not by market, because a long-lived market fills more rows. What was downloaded is kept, so the next run asks only for the rest. It counts markets that got no one-minute price at all. A market Kalshi answers only in part is not refused: the moves of its hours that do not end on the hourly price count as not known, and the build's last log line counts those hours.
- **It would keep fewer than 90% of the old file's pairs** (`config.PAIR_DATA_MIN_KEPT_SHARE`). Settled markets only ever join the list, so a sound rebuild keeps about as many or more. If you changed the pairing rules on purpose, move the old file aside and run again.
- **The old file's pairs cannot be counted** because of an unexpected error.
- **The writer refuses it.** See [What stops the whole build](#what-stops-the-whole-build).

Neither 5% counts the contracts in no pair. [What is missing for those](#candles-and-trades) is only logged.

With no old file, or one that is damaged or of another format, there is no smallest number of pairs to keep. The first log line says which applies.

### Flags

| Flag | Effect on the database |
|---|---|
| `--no-pair-data` | Leaves the file as it is |
| `--pair-data-only` | Rebuilds it and the Pairs page, then stops. Exits 1 if the database was not written |
| `--no-cache` | Puts its market list together again and downloads its hourly and one-minute prices again |
| `--latest-data` | Brings its market list up to this minute first |

- **`--pair-data-only` uses only `--no-cache`, `--latest-data` and `--no-pair-page`.** Other flags are checked and then ignored. A Pairs page that fails does not change its exit code.
- **These exit 2:** `--no-pair-data` with `--pair-data-only`, either of them with `--dashboard-only`, `--latest-data` with `--no-cache`, and `--accept-changed-simulator` with `--pair-data-only`.

### Side effects on the backtest

- **The backtest's trades do not depend on the database.** The rebuild can leave wider candle files behind, but the backtest keeps only the candles inside its own window (`tests/test_backtester.py::TestAWiderCandleCacheChangesNoBacktest`).
- **The rebuild also fills the shared files of event fees and event titles.** Until those files are complete, the backtest that follows can know more fees and titles than a `--no-pair-data` run would.
- **`--no-cache` downloads the candles of shared markets twice,** once for each list. The second download can leave a narrower file, so the next cached rebuild asks Kalshi once more.
- **The backtest's `Peak RSS` lines include the rebuild's memory.** Use `--no-pair-data` to measure the backtest alone.
- **The Data page can list new candle files under "No market in the day files".** It links a candle file to its market only when it next summarises that market's day.
- **A change to the list's code also makes `--dashboard-only` refuse older saved results** (exit 2), because `backtester.py` is part of the simulator's fingerprint. Run a full backtest. `--accept-changed-simulator` builds the page anyway, with a WARNING.

## The models' results layout

A full backtest compares the trained models with your saved live settings and keeps the comparison in its saved results. The Models page and the Backtest tab's model menus are drawn from it. No live run builds or reads it.

- **Where it is:** `BacktestSweep.models` holds one `backtester.ModelResults`. Its `views` hold one `ModelView` for each tested month and each set of rows. The two docstrings give every field's shape and bounds.
- **Several classes of its parts have docstrings too:** `ModelPartScores` (each month alone, and each band of mid spread), `ContractView` (the single-contract models on one contract at a time), `ModelPick` (the settings picked for one model), `ModelYardstick` (against Kalshi's price), `ModelRulesReplays` (under your own rules) and `RankingReplays`.
- **A trained kind has exactly one entry in `final_models`.** Every other kind is in `not_trained` with a reason in plain words. Only the average of the four and the single-contract kinds may be in neither, when nobody asked for them.
- **The single-contract kinds are listed all or none.** When any kind of `config.MODEL_CONTRACT_KINDS` is in `final_models` or `not_trained`, each of them must be in exactly one of the two. Otherwise the results of every model are dropped.
- **Some figures are for the single-contract models alone:** `at_cap`, `cap_size` and `cap_stake` name each of their columns and no other, and `contract_views` holds one table for each view. With none of them trained all are empty. What each says is under [the single-contract models](#the-single-contract-models).
- **`backtester.model_results_problems` is the one check of the layout.** It never raises. It returns one sentence for each problem, and results with a problem are not kept.
- **The check cannot tell that a figure is right.** It works nothing out again from the replays or the database. It only sees that a figure has the shape and the bounds of one.

### Rules for changing the layout

- **Name no class of `config.py` in the results.** Use plain tuples, dicts, strings, numbers and dates, or a class of `backtester.py`, so a saved backtest loads without other classes. Guard test: `tests/test_model_results.py`.
- **A new or changed field needs a new `config.BACKTEST_SWEEP_FORMAT`** (now `backtest-sweep-v24`: with the single-contract models' own figures, and the settings picked for each model). Older saved backtests are then refused.
- **Changing these classes, their check or the `MODEL_*` constants the backtester reads makes `--dashboard-only` refuse the last saved backtest,** a model's name on the page included. They are part of the simulator's fingerprint. Run a full backtest, or add `--accept-changed-simulator` when the change cannot alter a result.
- **In a test, patch the backtester's own name** (`backtester.MODEL_KINDS`, say), not config's. The backtester copies these constants when it is imported.

## The models

`kalshi_betting/model_lab.py` trains the models on [the pair database](#the-pair-database). Each forecasts, from one hour's columns, the chance that a pair pays $1. The commands, options and switches are in [the guide](../../guide/backtest.md#models). What this page says of pairs holds for the [single-contract models](#the-single-contract-models)' contracts too, except where that section says otherwise.

- **The four pair models** (`config.MODEL_KINDS`): a logistic regression ("Logit"), a random forest, XGBoost (trees built one after another, each correcting the last) and a small neural network. Their settings are in `config.MODEL_PARAMS`, except that those `config.MODEL_TUNING_GRIDS` lists values for are picked for each model, on past events held back for that ([how](#how-a-models-settings-are-picked)).
- **The neural network decides when to stop by whole event groups it does not learn from** (`model_wrappers.EventStopNetwork`). It keeps back 15% of the groups it is given, looks at its forecasts for them as it learns, and ends as it was when it forecast them best. The hours of one group share their result, so single hours kept back would mostly be ones it has as good as seen. Each pair kept back has about one vote on where it stops, by its planned hours. When the setting picked for it is a number of passes, it keeps no group back and goes through its rows that many times.
- **The four single-contract models** (`config.MODEL_CONTRACT_KINDS`) use the same four methods, but each forecasts [the chance that one contract settles YES](#the-single-contract-models), and the pair's chance is worked out from its two contracts'.
- **Each is tested month by month.** Every tested month has its own model of each kind. It learned only from pairs, or single contracts, whose outcome was known before that month began, and it is scored on that month's hours.
- **Then one final model of each kind** learns from every pair, or every single contract, known by the last day of data. That is the file a live run can trade.
- **A kind that fails does not stop the others.** If its library cannot be loaded or its training fails, it is listed as not trained, with the reason. The exception is a month whose pairs' training hours cannot be fitted at all, such as when every one is of a pair that paid. Every kind is then listed as not trained.
- **Training sends Kalshi nothing** and opens the pair database read-only.
- **No live module imports `model_lab.py`.** Guard test: `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_no_live_module_imports_model_lab`.
- **Only the code that uses scikit-learn, XGBoost and joblib imports them,** inside its functions, so importing `model_lab` stays quick. On Linux, where CI runs, the package is `xgboost-cpu`.

### The models folder, and which files are trusted

Training writes everything into `models/` (`config.MODELS_DIR`), which git ignores.

| File | What it holds | Checked when read? |
|---|---|---|
| `<kind>-<UTC time>-<8 hex digits>.joblib` | A final model. The digits start its SHA-256 (a fingerprint of the file's bytes) | Yes, every byte |
| `manifest.json` | The list of final models, for showing | Each entry's form |
| `predictions.sqlite` | Every forecast of every tested month | By a training: every byte, against the checksum. By any other reader: its format only |
| `predictions.sha256` | The checksum of `predictions.sqlite`: its SHA-256, on one line | |
| `walk_forward/<kind>-<YYYY-MM>-<16 hex digits>.joblib` | A tested month's model. The digits start its key | Format, kind and key, not its bytes |
| `.model_lab.lock` | Held while a training writes the folder | |

- **A training keeps the old forecasts only when they match their checksum.** See [the forecasts file's checksum](#the-forecasts-files-checksum).
- **`config.MODEL_FILE_PATTERN` is the one definition of a final file's name.** The digits in the name are only the start of the SHA-256; the checks compare all of it.
- **A model file is a pickle, and loading one runs code.** Never load one from elsewhere and never share the folder.
- **The manifest never proves a file is good.** A final file is always checked against its own bytes as well.
- **The manifest only gains entries, and nothing deletes an old model file.** A saved model therefore stays usable after later trainings. Unused files stay until you delete them by hand. Never delete the file your saved settings name: every live run would then exit 2.
- **A manifest that cannot be read is moved aside** as `manifest.json.unreadable-<UTC time>-<process id>`, with one WARNING, and a new one is started. If it cannot be moved, the training fails and writes nothing over it.
- **A failure leaves the old files as they were.** Each file but the checksum is written whole under a temporary name and then renamed. The next run removes a stopped run's temporary files, and no others, since `--out` may name a folder that holds other files.
- **One training at a time writes a folder.** A second one stops at once and changes nothing.

### What each month may learn from

**A pair teaches a month's model only when its outcome was known before the month began.** All times are UTC, and a month begins at 00:00 on its first day. Both of these must hold:

1. Contract B's stated deadline plus 14 days (`config.MODEL_LABEL_SETTLE_DAYS`) falls before the month.
2. Both contracts had settled before the month began.

- **Why 14 days:** a YES settles as soon as its event happens, and a NO only after its deadline: half within about 10 hours, 95% within about 5.5 days (what these were measured on is not recorded). Without the wait, the newest pairs in training and in the tests would mostly be those whose event happened early, and those pay.
- **A pair past the 14 days that has still not settled** is left out of that month and counted on the Models page, by how it settled later.
- **Why a forecast never comes from a model that learned from its own pair:** a pair's rows end before its first settlement, so every row of a training pair is older than the month.
- **The tests use the same wait.** A pair is tested only if its later deadline plus 14 days is on or before the last day of data. A test month scores the hours in which its test pairs could be bought.
- **The first tested month** is the first that can learn from at least 300 pairs (`config.MODEL_MIN_TRAIN_PAIRS`) on at least 100 event groups (`config.MODEL_MIN_TRAIN_EVENTS`). Every later month is tested too. If no month qualifies, nothing is written and every kind is listed as not trained.
- **The final models follow the same rule,** with the day after the last day of data in place of the month. A final model that fails the 300 and 100 is not written.

Guard tests: `tests/test_model_lab.py::test_training_pairs_were_known_and_settled_before_the_cutoff` and `::test_every_forecast_comes_from_its_own_months_model`.

### Event groups

**Pairs that share an event on either contract are one group, and so is every pair joined to them that way.** Pairs on one event settle together, so the groups are the separate outcomes, not the pairs or the hours.

Count groups, never pairs or hours, for anything that says how much evidence there is: the 100 a month needs, the split for calibration, the 5 a category column needs and every 90% range.

### Which hours a model learns from

- **Only hours in which the pair could be bought.** A model is only ever asked about pairs the bot could buy.
- **At most about 200,000 hours a month** (`config.MODEL_TRAIN_MAX_ROWS`). A fixed hash of the two tickers and the hour picks them, so the same database always gives the same hours.
- **Every test hour is scored,** unless a month has more than 1,000,000 (`config.MODEL_TEST_SAMPLE_ROWS`). Then the same kind of hash picks which.
- **Hours after contract A's deadline are kept** while A's market is still open. A live run sees such hours too, and nothing in them comes from after the hour.
- **Read each pair's hours by the pair's own key, never through the `pair_hours` view.** On a whole read that view was about 14 times slower (16 December 2026). The one exception is each day's 9am Pacific hours, which are quicker by time.

### How much each hour counts

`config.MODEL_ROW_WEIGHTS` decides this. As shipped (`"hour"`) every hour counts the same, so a pair open for months has far more say than one open for days. The comments in `config.py` describe the other choices, which give each pair about one vote.

- **Never weight by the hours a pair really lasted; use its planned hours** (from its first hour to the end of contract A's deadline, at least 24). A market closes early when its event happens, and before A's deadline that means the pair paid. The real length therefore gives the result away and makes forecasts too high.
- **Why `"hour"` is still the default:** `scripts/model_weight_test.py` found no choice clearly better. It used purchases from January to November 2026 on the database of 19 December 2026. All three choices that could win gave the random forest larger errors, `"pair_planned"` clearly so.
- **Read that result as "no gain found", not as "always worse".** The test sees only large differences, and most of the gap came from one month.

### The columns a model reads

Each month's model reads the database's model input columns, and its file holds its own list, in order.

- **A category, tag, event type or decider column needs at least 5 event groups** (`config.MODEL_MIN_ONEHOT_EVENTS`) among the month's training pairs. A column found on one event alone would tell the model that event's result. Which columns pass can change from month to month.
- **Empty values** are filled with the column's middle value for all kinds but XGBoost, which reads them as they are. Logit and the neural network also get a "was empty" column for each column with gaps.

**Columns that are always on.** Every pair model also reads the 44 columns of `pair_features.KEPT_AS_STORED_COLUMNS`: net buying, the pace of the neighbouring deadlines, the volatilities, the event types and the deciders. A single-contract model reads the 27 of them that hold for its one contract. No setting turns them off (the user's choice, 26 December 2026).

- **No accuracy test has compared models with and without them.** A test of models that read them counts as one more try, never as an earlier try run again. Judge them only on events settled since they were chosen, never on the data they were chosen beside.
- **They make a live run read more:** each scored contract's trades of the last 7 days, its one-minute prices of the last 30 days and, for a pair model, the later deadlines' candles. See [what a score needs](#when-a-pair-gets-no-score).

### Calibration

Calibration moves a model's forecasts to match how often such pairs really paid. With the price start on, as shipped, its last step takes calibration's place. `config.MODEL_CALIBRATION` picks the events either one is fitted on: every event group (`"all_events"`, as shipped), or only the newest (`"newest_events"`), which the month's model then never learns from.

- **What is kept back** under `"newest_events"`, and in a month whose events cannot be dealt into parts: the newest groups, until they hold at least 20% of the training pairs (`config.MODEL_CALIBRATION_SHARE`) and at least 30 groups (`config.MODEL_MIN_CALIBRATION_EVENTS`). No group kept back has an hour the model learned from.
- **When a month runs uncalibrated:** when fewer groups would be left to learn from than were kept back, or when either part holds only pairs that paid or only pairs that did not. The model then learns from every group, and the results say it was not calibrated.
- **Known limit, with the price start off: calibration can reverse a model's ranking.** If the model was wrong on the events kept back, the pairs it liked best get its lowest chances. The Models page names such months under its By month table.

### How a model's settings are picked

`config.MODEL_TUNING_GRIDS` lists values to try for some of a kind's settings, and training picks one combination of them for every month's model and each final model (`model_lab._tune`). As shipped they are logit's `C`; XGBoost's `n_estimators`, `max_depth` and `min_child_weight`; and the neural network's number of passes through its rows, or its own stop on events it keeps back itself ([how](#the-models)). The random forest has nothing to pick.

- **A pick reads only what its model may learn from.** The newest event groups of the model's training pairs, by their later stated deadline, are held back: at least 20% of the pairs (`config.MODEL_VALIDATION_SHARE`) and at least 30 groups (`config.MODEL_MIN_VALIDATION_EVENTS`), and never more groups than are left. So no pick reads the month its model is tested on.
- **Scoring a choice:** it learns from the other pairs alone, starting from their k, and its forecasts of the held-back hours are scored by log loss, each pair counting about once, by its planned hours. The held-back events are dealt into 5 parts (`config.MODEL_TUNING_FOLDS`), and each part's forecasts go through a last step fitted on the other four.
- **Which is taken** (`config.MODEL_TUNING_RULE`): `"best"`, as shipped, takes the lowest score. `"one_standard_error"` takes, of the choices no worse than the best by more than one standard error of their gap to it, the one whose own forecasts stay closest to Kalshi's price. Either way a tie goes to the one closest to the price, then to the earlier in the grid.
- **Then the model learns from every event with those settings,** the held-back ones included, and is calibrated like any other.
- **When nothing can be picked** the model keeps its shipped settings and its pick says why (`model_lab._why_untuned`). Three [switches](#the-switches-that-change-training) do this to every model: `MODEL_PRICE_START` off, `MODEL_CALIBRATION` at `"newest_events"`, and `MODEL_SIZED_TO_EVENTS` on, which sets the settings itself. Otherwise it happens to single models, such as one with too few event groups to hold some back, or one not calibrated on every event. A choice that cannot be fitted is logged and skipped; when none can be scored, the shipped settings stand.
- **What is kept of a pick:** the settings picked, every choice's score, how many choices are not clearly worse than the best and what the other rule would have taken, in the model's file, in `predictions.sqlite` (table `month_picks`) and in `TrainingRun.picked`. The saved backtest (`ModelResults.picked`) and the log give all of this but the other choices' scores.
- **The pick is not part of a model's key.** The key holds [what decides it](#what-is-trained-again), so a kept model is used again without picking, and a later training picks again only for a model it has to train again. Changing `config.MODEL_TUNING_RULE` changes the key of every model with settings to pick, so each is trained again.

Known limits:

- **A pick and a table can disagree.** A pick counts each pair about once, by its planned hours. Most of the Models tab's score tables count every hour alike, and its purchase tables count one purchase for each event.
- **A choice is compared through a weaker last step than the final model gets:** one fitted on four fifths of the held-back events.
- **With few events held back, the lowest score is often lowest by chance,** so picks move from month to month, sometimes on one or two events or one large ladder. The 12 tested months of 2026 held back 30 to 82 event groups, 20% to 28% of a month's pairs (measured offline on a database of about 3,600 pairs). Only groups with training hours are scored, so a pick can rest on fewer than 30, such as 22 in January (the same measurement). The last step still pulls every forecast toward the price. Neighbouring months can hold back many of the same events, so alike picks are not separate answers.

### The switches that change training

The guide lists [the switches and what each does](../../guide/backtest.md#switches-that-change-how-the-models-learn). The comments in `config.py` give the numbers behind them. As shipped, the price start, calibrating on every event and reshaped inputs are on.

- **Switching back uses the earlier models again.** Each switch adds its name, its version word and its numbers to a model's key.
- **A live run follows the model file it pins, never these switches.** A file trained either way loads and scores.
- **Never tune the numbers behind a switch:** `MODEL_LAST_STEP_PULL`, `MODEL_SIZED_PARAMS`, and the four of the reshaped inputs (`MODEL_RESHAPE_LEAST_PRICE`, `MODEL_RESHAPE_LEAST_HOURS`, `MODEL_RESHAPE_SCORE_PULL` and `MODEL_RESHAPE_SCORE_PARTS`). They were fixed before any result was looked at, and stay fixed: picking the best of several uses up the past months that a test can still learn from. Only what `config.MODEL_TUNING_GRIDS` lists is [picked](#how-a-models-settings-are-picked), for each model on a part of its own past held back for that, never on the month it is tested on.
- **Put a class that a saved model needs in `model_wrappers.py`, never in `model_lab.py`.** A saved file names its classes by module, and a live run must not import the training code.

What to know about each switch:

- **Starting from Kalshi's price (`MODEL_PRICE_START`):** the price here is 1 − [the monthly k](#the-monthly-k) × the pair's gap. A last step, fitted on events the model did not learn from (every group when every event calibrates, as shipped; otherwise the groups kept back), decides how much of the model's difference from it to keep, from none to all. It cannot reverse a ranking. With nothing to fit it on, the forecast is the price. A month whose pairs have no price gap at all stops the training: every kind is then listed as not trained. It starts from this one k even when K by days is saved.
- **XGBoost needs that starting price at every forecast too.** Without it, it silently starts from its own value.
- **Calibrating on every event (`MODEL_CALIBRATION = "all_events"`, as shipped):** the event groups are dealt into 5 parts, and each part is forecast by a model that learned from the other four. That is six trainings a month in place of one. A month that cannot be split that way (too few groups, or a part whose other four hold one outcome or no price gap) falls back to `"newest_events"`, and the log says so. With the price start off, its slope is held at 0.1 or more, so it cannot reverse a ranking either.
- **Models sized to events (`MODEL_SIZED_TO_EVENTS`):** simpler models, each trained as if `MODEL_ROW_WEIGHTS` were `"pair_planned"`, whatever that setting says. An event's hours all share its result, so a model that counts hours takes a few hundred events for tens of thousands of facts. Of the neural network's settings only its penalty on large weights changes: it gets smaller the more events there are to learn from.
- **Its limit on XGBoost** says that a wider gap never raises the forecast, everything else the same. The fee has no limit, so where the fee moves with the gap a forecast can still rise a little.
- **The average of the four pair models (`MODEL_EQUAL_AVERAGE`):** one more forecast, which learns nothing itself. It is missing for a month, or as a final file, whenever one of the four is. Switching it on trains nothing. A saved choice of it keeps trading with the switch off, as long as its file is there: refusing it would stop every live run.

### Reshaped inputs

With `config.MODEL_RESHAPED_INPUTS` on, each pair model first turns the stored columns into the 46 of `config.MODEL_RESHAPED_COLUMNS` (`model_wrappers.ReshapedInputs`), and reads the 44 always-on columns as they are. The step is saved inside the model's file, so the tests, the replays and live runs all hand over the same stored columns.

- **No accuracy test has compared the two forms.** The user turned it on on 26 December 2026. `False` goes back to the stored columns.
- **Why it exists:** nobody was bidding for contract A in 12.2% of the hours a final model learned from, and filling the gap with a middle value gives those hours an ordinary bid. The stored columns also repeat each other: 15 price columns hold 5 separate facts. (Database of 25 December 2026, 199,802 hours of 2,481 pairs.)
- **No bid counts as a bid of $0** when there is a YES ask, and the column `a_no_bid` says so. The one exception is `price_odds`, which reads a missing bid as 1 cent, because every model is compared with that price.
- **A price move with no bid at one end is worked out from contract B's prices.** For a day or longer that was closer to the real move than "no move". For one hour it was worse, so when nobody bids now, a window shorter than a day stays empty. (Measured on 700 real pairs.)
- **Categories and tags become two scores** of how much more often such events paid than their price said. A category with no record scores 0. Only the hours a model is given to learn from teach it these scores, never those kept back to calibrate it. The events the neural network keeps back to decide when to stop do teach them.
- **Do not score a training hour from a table that leaves out only its own event.** The difference would give its result away. Whole parts of events are left out instead.
- **A new stored column must be placed on purpose.** `tests/test_model_wrappers.py::test_every_stored_column_is_read_or_left_out_on_purpose` fails until it is read or named as left out.
- **With "sized to events" on too,** a wider gap can still raise XGBoost's forecast a little, because the move columns have no limit.
- **On the Models page** the neural network's two category scores can look somewhat heavier than they are for a model with no rows kept back to calibrate it (every event calibrates it, as shipped, or it is not calibrated).
- **A single-contract model has its own form of the step** (`model_wrappers.ContractInputs`). Such a model gives the chance that one contract settles YES, and a pair's chance is worked out from its two contracts' (`model_wrappers.PairFromContracts`). The step makes the 17 columns of `config.MODEL_CONTRACT_RESHAPED_COLUMNS` from that contract's own columns alone. So a price move is empty when the contract's own change is. A missing bid counts as 1 cent in `own_price_odds`.

**Known limit: a single-contract model's category and tag scores may not suit pairs.** They are learned from single contracts and then used for both contracts of a pair. Where one category's contracts behave differently inside pairs, the scores carry that over. Nothing measures it.

### The monthly k

**The monthly k is the share of a month's training pairs that lost, divided by their average price gap, held from 0 to 1.** `model_lab.monthly_k` is its one definition. The forecast it gives is 1 − k × gap, and a k of 1 is Kalshi's own price. The models are compared with it, and `MODEL_PRICE_START` begins from it.

- **Each pair counts about once, by its planned hours, never by the hours it really lasted.** On made-up data with a true k of 0.80, real hours gave 0.63 and planned hours 0.80.
- **When no training pair lost, or the average gap is not above 0, k is 1** and the log says why. A k of 0 would call every pair a sure win.
- **It does not match the Backtest page's k̂,** which counts entries.
- **It is worked out afresh in every training** and never reads your saved settings.

### The single-contract models

Each of the four gives the chance that one contract settles YES. A pair loses only when contract B settles YES and contract A does not, so its chance of paying is 1 − (B's chance − A's chance), held from 0.1% to 99.9% (`model_wrappers.pair_chance`, the one definition). A saved file holds a `PairFromContracts`, which takes a pair's row like any other model, so these models are tested, replayed and traded on exactly the pair hours the pair models are.

- **One training row is one contract at one quoted hour** (the database's `contract_hours`), whether or not the contract was ever in a pair. Its outcome is whether the contract settled YES.
- **The rows go through the pair models' own training code** (`model_lab._fit_picked`), which is handed the family's name (`config.model_family`, such as "logit"). So they share that family's settings, its grid and its number in `config.MODEL_TRAINING_VERSIONS`. The kind's own name is used only for the key, the files, the tables and the log. Where the sections above count a model's training pairs, such as the 20% held back to pick its settings on, these models count their contracts, by each one's own stated deadline.
- **A contract teaches a month's model** when its own stated deadline plus 14 days, and its settlement, both fall before the month began. A month needs at least 300 contracts (`config.MODEL_MIN_TRAIN_CONTRACTS`) on at least 100 event groups. The hours, at most about 200,000, are picked by the draw stored beside each.
- **Their event groups are wider than the pairs'** (`model_lab._contract_groups`). Two events are one group when a stored pair joins them, impossible pairs included; when each holds a contract of one question with the same stated deadline; or when each holds a contract of one question and the two were planned to be open together for more than 24 hours (`config.MODEL_CONTRACT_GROUP_OVERLAP_HOURS`). Planned means from the opening, or the first quoted hour when there is none, to the end of the stated deadline, never the real close.
- **Never join events on the question's text alone.** "What will Trump say this week?" has the same text every week, so its whole history would be one group. The log gives each month's number of groups, and the biggest one's share of the votes held back to pick settings on. A high share can mean that weeks were joined: a market that closed as its stated day began has a planned end up to about 20 hours after its close, so it can overlap the next week's by more than 24.
- **Each contract has about one vote** wherever a pair has: on the last step, on the scores settings are picked by and on where the neural network stops. It is 1 ÷ the contract's planned hours, from its first quoted hour to the end of its own stated deadline, at least 24.
- **They have no k.** Each starts from its contract's own middle price (`OwnPriceStart`), so one that adds nothing gives a pair Kalshi's own chance.
- **A category or tag is read only when** the database has its column for both contracts under one name, and at least 5 of the contracts' event groups carry it. The model is asked about both contracts of a pair out of the pair's row, so the column must be there for each. An event type or a decider needs the 5 groups alone.
- **They are built for hour weights only.** With `MODEL_ROW_WEIGHTS` at another choice than `"hour"`, or `MODEL_SIZED_TO_EVENTS` on, each is listed as not trained and the reason says so.
- **A kind that cannot be trained for one tested month has no results in that run,** because every kind must cover the same hours. Its forecasts of the earlier months are removed from the forecasts file; their month files stay for the next run. The pair models never notice: their keys, files and forecasts are the same with and without these models.
- **A contract is tested** in each month it has quoted hours in, if its own deadline plus 14 days is on or before the last day of data. Without that wait, contracts that settled YES early would be scored before the ones that will settle NO.
- **The forecasts file holds four more tables for them:** both contracts' chances behind each pair forecast (`leg_forecasts`), the tested contracts with their results and groups (`tested_contracts`), the hours of single contracts they are scored on (`contract_test_rows`) and their forecasts of those (`contract_forecasts`). The hours are a fixed sample of each month, about 100,000 at most (`config.MODEL_TEST_SAMPLE_CONTRACT_ROWS`), and every Monday 9am Pacific hour besides.
- **"Learned from" is scored on pairs:** the month's training hours of the pairs whose two contracts the model learned from. The model's key does not cover those hours, so a model that is used again is scored on them again when they may have changed: when none of that month's four pair models is used again. A change to a setting of the pair models alone does that too, with the hours as they were.
- **A "Learned from" score that only rounding moved is not replaced** (`model_lab._store_month_check`). A random forest adds up its trees' answers in the order its threads finish, so the last digits of its scores can differ from one run to the next. `--new-models-only` allows no difference at all in a model that did not change: with other last digits it would refuse, and ask for a healthy pair database to be deleted.
- **The results say how often a pair's chance is the most it may be, 99.9%.** That happens when the model gives contract A a chance equal to contract B's or above it, or at most a tenth of a point below it. A above B cannot be right, since B settles YES whenever A does. `at_cap` is the share of the scored hours it happens at, `cap_size` the average share of the portfolio Kelly would stake at those hours before any size cap, and `cap_stake` how much of all such stakes is at those hours. A month or a band has no `cap_stake`: with few purchases it jumps between nothing and everything.
- **Pairs do reach the cap on real prices, and some of them lose.** Over the twelve tested months of 2026, 100 pairs reached it at an hour when they could be bought, and seven of them lost. A chance of 99.9% allows 1 in 1,000. Of the four single-contract models, the neural network did it most, at 925 of the 847,203 such hours and on 88 pairs. XGBoost did it at 355, the random forest at 73 and the logit at none. At more than nine in ten of these hours contract A's chance was at or above contract B's (crossed forecasts). Where Kelly would buy, it would stake 16.5% to 99.4% of the portfolio [before any size cap](#the-999-cap-and-a-trades-size). A single month can show nothing: November and December had no such hour. This was measured offline on the forecasts file's hours, each month by its own models, trained with about a quarter of the single contracts a full download stores.
- **An `at_cap` of 0 does not clear the file a live run trades.** It measures each month's own model, and only on pairs whose later deadline plus 14 days is on or before the last day of data. A live run uses the final model, on pairs that are still open. For December 2026 every single-contract model's `at_cap` was 0, yet the final single-contract neural network's forecasts were crossed at 24 of the 26,455 hours of that month at which a pair could be bought, on 3 pairs. Nor is 24 hours a rate to expect live, because the final models had learned from some of December's contracts.
- **At the twelve months' other 55,369 stored hours the pair could not be bought.** The forecasts were crossed at 20% to 28% of them, by model, and the pair chance was at the 99.9% cap at 25% to 30%. At nearly all of them a contract had no YES ask, or the stored asks cost $1 or more with the fee. (A contract nobody bids YES on has its NO ask stored as 99 cents.) These are daily 9am Pacific hours, which the backtest's model replays read for every pair, held or new, and the Models tab's tables do not count them. To use the chance, a trim needs a NO bid and a YES bid above 1 cent on both contracts, and a mid spread above 0. On the stored quotes 21,440 of the 55,369 have these, and the forecasts were crossed at 140 to 783 of those, by model. A live trim reads fresh order books, where a move of a cent or two can let in more.
- **Work out both sums of `cap_stake` over the same rows** (`backtester._cap_figures`). Sums of two lengths round differently, so the share could come out just above 1. The layout check allows no such figure, and every model's results would be dropped.
- **They are also scored on one contract at a time** (`backtester.ContractView`, a table for each view): the accuracy ratio, Brier score and log loss of the chance that it settles YES, beside Kalshi's own price for it, which is the middle of its prices. The ranges draw whole contract event groups again. "All hours" and "Mondays 9am" count the contract hours kept for this. "My rules" counts both contracts of each pair hour your saved rules allow, an hour of a contract in several pairs once.

Guard tests: `tests/test_contract_models.py`, `tests/test_backtester.py::TestSingleContractResults` and `tests/test_new_models.py::TestSingleContractKinds`.

### The forecasts file

`models/predictions.sqlite` holds each month model's forecasts for every hour its test pairs could be bought, and for every pair at each day's 9am Pacific hour. The 9am forecasts cover hours when a pair could not be bought too, because a held pair can be trimmed on such a day. For the single-contract models it holds [four more tables](#the-single-contract-models).

- **Read it only through `model_lab`'s functions.** No other code reads its tables.
- **A new table needs no new format name.** A training adds it. A reader that may be given an older file looks for the table first and, when it is missing, says to train again or does without. Changing a table's columns, or what a value means, needs a new `config.MODEL_PREDICTIONS_FORMAT`.
- **It also keeps a fingerprint of each hour's input values** and the three settings that [change the results of models that learned nothing new](#settings-that-need-a-full-backtest).
- **Its size:** about 3.2 GB with eight kinds over twelve tested months, and each further month adds about 0.25 GB. It grows after the first run by about the size of one of its tables, because later runs leave free space in it.

### The forecasts file's checksum

**A training starts from a copy of `predictions.sqlite` and keeps its forecasts only when the copy matches `predictions.sha256`,** which the last training wrote (`model_lab._start_predictions`). Without this, one number that went bad on the disk would be carried into every later run and give wrong trades. SQLite's own check misses such a number.

- **When they do not match,** one WARNING says so, and every forecast and every final model is made again from the month models it kept. Every model then counts as trained again.
- **The same happens** when there is no readable checksum (a folder from before this rule), when the old file cannot be copied, and when SQLite finds damage in it, since it may have been damaged before its checksum was taken.
- **Any other program's edit counts as damage,** even a harmless one. A test that edits the file and still wants training to carry on from it calls `keep_checksum` in `tests/model_lab_fixture.py`.
- **The checksum is written in place, right after the forecasts file is renamed.** A run stopped between the two leaves one that does not match, so the next run only does more work.
- **A training refuses while a `-journal` or `-wal` file that is not empty sits beside the forecasts,** before it starts and again right before the swap (`model_lab.unfinished_change`). SQLite would read that file into the new forecasts, and no checksum shows it. In a full backtest this is a failed training: the run goes on without model results and says why.
- **In a folder with no checksum yet, start with a full backtest or `--new-models-only`.** A training by hand replaces the forecasts and final models the saved backtest was made with, so `--new-models-only` can then only ask for a full backtest.
- **Do not delete the forecasts without need.** It never gives a wrong figure, but `--new-models-only` compares with them and would then need a full backtest.

**Known limit: the checksum covers the forecasts file alone.** A damaged month model that still loads gives wrong forecasts when they are made again, and nothing notices, because every model then counts as changed. Damage done after a training and before the same backtest reads the forecasts is not seen either.

Guard tests: `tests/test_model_lab.py::test_a_changed_forecasts_file_is_made_again` and `tests/test_new_models_update.py::test_a_bad_forecast_changes_no_trade`.

### What is trained again

**A model is kept and used again while its key is the same.** The key covers its kind and month, its settings, the seed, its columns, its training rows and outcomes, its calibration split, the row weighting, the switches that are on, the kind's number in `config.MODEL_TRAINING_VERSIONS` and the library versions. The neural network's key also always covers each hour's event group and vote, because they decide [where it stops](#the-models). For a kind with settings to pick, it also covers what decides the [pick](#how-a-models-settings-are-picked): `_TUNING_VERSION`, the values tried and their order, how many event groups are held back, in how many parts they are scored and by which rule, which rows are held back, and the k of the other pairs, but never the settings picked. The guide has [the table of what each change trains again](../../guide/backtest.md#what-counts-as-a-change).

- **The final models are trained again whenever the last day of data moves,** which most full backtests do. A final file is also made again when its kind's month-by-month scores change, when its bytes no longer match its SHA-256, or when it names another format of the pair database than today's (`config.PAIR_DATA_FORMAT`), because every live run would refuse it. The format is not in the key, so no month's model is trained again for it. Guard test: `tests/test_contract_models.py::test_a_final_model_from_a_database_of_another_format_is_made_again`.
- **A single-contract model's key also holds** its own name and version words, its columns and `config.MODEL_CONTRACT_GROUP_OVERLAP_HOURS`. Nothing about these models is in a pair model's key.
- **When the forecasts file does not match its checksum,** every forecast and every final model is made again, from [the month models it kept](#the-forecasts-files-checksum).
- **For a kept month model, only new or changed hours are forecast.**
- **The key does not cover the training code.** After changing that code, raise a version yourself, as below. If you do not, old models stay in use as if nothing had changed.

### After you change the training code

`tests/test_training_versions.py` fails and names what to raise. It compares the code with `tests/training_code.json`.

- **Code every model uses, or one kind's code:** raise the number in `config.MODEL_TRAINING_VERSIONS` of each kind the change alters. Every month and the final model of that kind and of its single-contract kind are trained again, and the average with them.
- **For code every model uses, `_ALL_EVENTS_VERSION` will do too** while that switch is on, because every model has it in its key. `_PRICE_START_VERSION` and `_RESHAPED_VERSION` are in the pair models' keys alone. `_OWN_PRICE_START_VERSION`, `_CONTRACT_RESHAPED_VERSION` and `_PAIR_FROM_CONTRACTS_VERSION` are in the single-contract models' alone. So raise one of each group together: with one word alone, the other four models stay in use, trained by the old code.
- **Code that runs only with a switch on:** change that switch's version word at the top of `model_lab.py` (`_PRICE_START_VERSION`, `_ALL_EVENTS_VERSION`, `_SIZED_VERSION`, `_RESHAPED_VERSION` or `_AVERAGE_VERSION`). When the single-contract models run the code too, change `_OWN_PRICE_START_VERSION` with `_PRICE_START_VERSION`, and `_CONTRACT_RESHAPED_VERSION` with `_RESHAPED_VERSION`.
- **Code that picks settings** (`_tune`, `_candidates`, `_with_settings` and `_held_back_losses`): change `_TUNING_VERSION` at the top of `model_lab.py`. Every model with settings to pick is trained again.
- **A class in `model_wrappers.py`:** raise its `VERSION` when a saved one would forecast differently, and the word of every switch that uses it. `EventStopNetwork` is the neural network whatever the switches say, so a change to it raises that kind's number in `config.MODEL_TRAINING_VERSIONS` as well as `_SIZED_VERSION`. A raised `VERSION` alone trains nothing, and live runs then refuse the old files (exit 2).
- **How the input columns' effects are measured:** raise `_INPUT_EFFECTS_VERSION` in `model_lab.py`. It measures them again and trains nothing ([what is measured](#what-each-input-column-does-to-a-forecast)).
- **The order or the names of `pair_features.KEPT_AS_STORED_COLUMNS`:** change `_RESHAPED_VERSION`. A reshaped model reads these columns by place, and its key does not see the change.
- **A part of a single-contract model:** change `_OWN_PRICE_START_VERSION` for `OwnPriceStart`, `_CONTRACT_RESHAPED_VERSION` for `ContractInputs` or for the order or the names of `pair_features.CONTRACT_KEPT_AS_STORED_COLUMNS`, and `_PAIR_FROM_CONTRACTS_VERSION` for `PairFromContracts`. `ContractInputs` is built on `ReshapedInputs`, so a change to that class asks for both of their words.
- **Then record the code again** with the command below. It refuses while a version still has to be raised or when one was lowered. Add `--same-models` only for a change that cannot alter any model, or once the word of the only models it alters is raised.

```bash
python3 -m tests.test_training_versions
```

Two rules for `config.py` keep the last saved backtest usable:

- **Spell out every kind in `MODEL_TRAINING_VERSIONS`; never build it with a loop.** The simulator's fingerprint counts a loop's variable as a setting it reads. A new top-level statement that loops with a name already counted, such as `kind` or `name`, makes `--dashboard-only` refuse every saved backtest.
- **Do not reuse the loop variables of `MODEL_RESHAPED_COLUMNS`** (`leg`, `suffix`, `words`, `absolute`, `what`, `ends`, `measure`) in a statement the simulator reads. Any edit to that list would then need a full backtest. Guard test: `tests/test_backtest_docs.py::test_a_training_setting_changed_in_config_leaves_the_simulators_check_alone`.

### Checking a model file

`config.check_model_pin` is the one check of a chosen model file. Live runs, `--show-pins` and the Trading and Scheduler tabs all use it. It gives the first thing that is wrong, in this order:

1. The choice is not a proper model pin (kind, file name and SHA-256).
2. The file is not in `models/`.
3. It is a link, or not an ordinary file.
4. It leads outside `models/`.
5. It cannot be read.
6. Its SHA-256 is not the pinned one.
7. The manifest has no entry with that kind, file and SHA-256.
8. Python, numpy, scipy, scikit-learn, joblib or XGBoost is not the version it was trained under. A model saved under other versions may not load, or may forecast differently.

**A file that passes can still be refused when a run starts.** The check works out the file's SHA-256 but never loads the model, so it cannot see that the model learned from a pair database of another format, as every model trained before a change of format did. `model_live.load_pinned_model` loads the file and refuses it, so every live run exits 2, a dry run included. The Trading and Scheduler tabs, the scheduler's check as it starts and `--show-pins` show nothing wrong.

`config.read_model_manifest` reads the list and never raises. A missing or damaged list names no model, and a damaged entry is skipped.

### How forecasts are scored

`model_lab.forecast_metrics` gives eight scores (`config.MODEL_METRICS`), each with a 90% range from drawing whole event groups again. `model_lab.compare_forecasts` compares several forecasts on the same hours. The page's own words explain each score.

- **"Would buy" means** the forecast is above what the pair costs with its fee (`model_lab.would_buy`).
- **Every hour counts the same,** so an event that ran for long weighs more.
- **A score that cannot be worked out is empty,** such as precision when nothing would be bought. With fewer than 2 event groups there is no range.
- **`model_live.forecast` is the one reader of a model's output,** for training and for live runs. A result that is not a finite number is "no forecast", never 0 or 1.

### What each input column does to a forecast

After each final model is trained, `model_lab._keep_effects` measures what each input column does to its forecast. The Models page is the only user; no trade depends on it. The sums are in `input_effects.py`. The average of the four pair models has no figures.

| Figure | What it is | Measured on |
|---|---|---|
| Average effect | How far the forecast moves when one column goes up by one standard deviation | `config.MODEL_EFFECT_ROWS` (20,000) training rows |
| Combined average effect | The same step, with every other column moved by its correlation with that column times its own standard deviation | The same rows |
| SHAP value (interventional) | How much each column pushed one hour's forecast up or down, each column changed on its own | `config.MODEL_SHAP_ROWS` (400) of those rows |
| Conditional SHAP value | The same push, with each column changed together with the columns that usually move with it. Columns not shown yet are filled from the `config.MODEL_CONDITIONAL_ALIKE` (10) most similar hours | The same 400 rows, compared with `config.MODEL_CONDITIONAL_HOURS` (5,000) of the average effects' rows |

- **They say how the model answers, not what the market would do.**
- **A column's weight is another figure: it covers only the model inside the last step** (`model_lab._shares`). A price that the forecast starts from is added there, so it is in the average effects and the SHAP values and not in a weight. The page says so beside the weights.
- **A yes-or-no column's average effect is always 0.0 in the random forest and XGBoost.** One standard deviation is at most 0.5, and both models read anything up to half-way as a no. Its SHAP values do show what it does.
- **The columns are the ones the model reads after reshaping.** The reshaping step is done once, before anything is moved. A model that starts from Kalshi's price reads that price from the moved `price_odds` column too. Guard test: `tests/test_input_effects.py::test_the_effects_ask_the_same_model_the_file_holds`.
- **One hour's SHAP values add up to its forecast less the average one,** over all the columns. For conditional values, that is the average over the hours of other events that were searched. The page keeps only the `config.MODEL_IMPORTANCE_TOP` columns with the largest average push, so the ones it shows need not add up.
- **Conditional values never use an hour of the same event.** Two hours of one event are so alike that they would nearly give the answer away. With fewer hours of other events than look-alikes, measuring fails for that kind. Guard test: `tests/test_input_effects.py::test_hours_of_the_same_event_are_never_used`.
- **A conditional value can credit a column the model ignores,** because it moves with one the model uses. It says what the column's value tells you, not what the model reads.
- **A single-contract model's figures explain the chance it gives one contract,** over its own training hours. They are worked out on the model inside `PairFromContracts`, and `own_price_odds` is the column its starting price is read from.
- **The look-alike hours are found once for the four pair models and once for the four single-contract models** (`model_lab._conditional_pushes`). The kinds of each four read the same rows, and the search is the slow part. Each group of `config.MODEL_CONDITIONAL_GROUP` (50) explained hours gets random orders of its own, or the luck of a few orders would move a column's whole row of dots. Each order also searches the hours in a new random order (`input_effects.look_alikes`): many hours can be equally alike, as when only a yes-or-no column is shown, and always taking the same few would shift that column's dots one way. Guard test: `tests/test_input_effects.py::test_hours_that_are_equally_alike_take_turns`.
- **They are measured again only when the model, `_INPUT_EFFECTS_VERSION` or a setting they use changes.** A model kept from an earlier run gets its figures from its file, without being trained again.
- **If measuring fails, the model is kept.** One WARNING says so and the page has no figures for that kind. An older model's figures can stay in the forecasts file; `run_from_file` leaves out any that are not the final model's.

### Training on its own, and in a backtest

```bash
python3 -m kalshi_betting.model_lab [--db PATH] [--out DIR]   # train from the database on disk
python3 -m kalshi_betting.model_lab --show-pins               # list the files a live run could use
```

- **Exit codes:** 0 when at least one kind has a final model, 1 when none has or the training failed, 2 for a wrong option. `--show-pins` trains nothing, exits 0 when some kind has a usable file and 1 when none has, and refuses `--db` and `--out`, because it checks the folder live runs read.
- **The argument `--show-pins` prints trades real money** in a production run without `--dry-run`. Its last line says so.
- **The log** is `kalshi_model_lab.log`: one line for each month and kind, then the final models, the time and the peak memory, or the failure. Each model trained has one more line, with the settings picked for it and their score, or why none was picked.
- **A full backtest trains after it rebuilds the pair database and before it simulates,** in a separate process, so the memory is given back. `--no-models` skips it, and the Models page then says there are no results. `--pair-data-only` and `--dashboard-only` never train.
- **It trains on whatever database is on disk.** The log says which: the one this run rebuilt, the one from before because the rebuild did not replace it, or the one `--no-pair-data` left alone.
- **A training that fails is one WARNING** (`Models not trained: …` or `Models not trained after N.N min: …`). The backtest goes on, its exit code does not change, and the Models page gives the reason. The same happens with no pair database, or while another training holds the folder.
- **Ctrl-C during the training stops the whole backtest.**

**Time and memory.** A first training of every tested month should take about an hour or two (an estimate; one in one go has not been timed). Measured offline in four steps, eleven of the twelve tested months of 2026 took 3.4 to 6.1 minutes each for their eight models, about 51 minutes together (April was split over two steps). Of a month's time the four pair models took 1.7 to 4.5 minutes and the four single-contract ones 1.5 to 2.6. The eight final models took about 4.5 minutes when their input-effect figures were kept and about 9 when those were worked out. Memory peaked at about 2 GiB. A run with December 2026 as its one tested month and all eight kinds took 13.5 minutes, against 9.3 minutes for a run of the four pair models alone. All of it was measured on databases with the same pair rows, built from saved prices, without one-minute prices. Only the one for all eight kinds held single contracts, about a quarter of those a full download stores. A run with nothing to train took under half a minute with one tested month, and about 4 minutes with all twelve (214 and 234 seconds, at a peak of about 1.6 GiB). The two test scripts train two months at once, and each month may need 2 GiB or more (estimated from the figures above, not measured), so do not run them beside a backtest.

**Tests never touch the real `models/` folder or its log.** `tests/conftest.py` points both at a temporary folder. Read `config.MODELS_DIR` and `config.MODEL_LAB_LOG_FILE` when a function runs, never at import, or that guard stops working. A backtest's training runs in a new process that is handed only the `MODEL_*` training settings, so a test that patches any other setting does not reach it.

## Model mode (DR-82)

**Model mode prices each time-series pair at a trained model's chance that it pays, in place of k. It trades real money.** Every kind of run takes it, scheduled runs included. The steps for a person are in [the guide](../../guide/live-trading.md#turn-on-model-trading).

The setting is `LiveSettings.model`: `None` (off, as shipped) or a `config.ModelPin` that names one trained file by its kind, file name and SHA-256.

### The rule

On every path that reads a pair's k, live and in the backtest:

1. **A pair's k comes only from `config.pair_interval_discount`,** given that pair's model chance p. It returns (1 − p) ÷ mid spread, with no upper limit. The sizer, an add-on and a trim therefore price the pair at exactly p.
2. **A pair with no usable chance is left alone.** It is not bought, added to or trimmed. Nothing falls back to the run's k, a per-category table, K by days or a number in `config.py`.
3. **A lone leg is never trimmed or added to.** This is the later market of a pair whose earlier market paid $0. The model needs both markets' quotes, so it cannot score one alone.
4. **A pair's legs are ordered by stated deadline.** Contract A is the one whose wording states the earlier deadline, never the one that closed first. The columns a model reads come only from `pair_features.py`.
5. **Every run loads and checks the pinned file before any request.** No run trades a file that has not passed.

Guard tests: `tests/test_strategy.py::TestModelModeSizing`, `tests/test_seller.py::TestTrimsInModelMode`, `tests/test_main.py::TestModelModeLoads` and `tests/test_backtester.py::TestModelReplayWalk`.

### From a chance to a k

- **p is held between 0.001 and 0.999** (`config.MODEL_PROBABILITY_BOUNDS`).
- **There is no k, and so no trade,** when the chance or the mid spread is not a finite number, or when the mid spread is not above `config.PRICE_EPSILON`.
- **A k of 1 or more is never bought,** because no size passes. A held pair is still trimmed at such a k.
- **Give `pair_interval_discount` the pair's days between deadlines too** (`gap_days`, no default). It raises `ValueError` when it is given a model chance while model mode is off.
- **One trade can reach the whole size cap.** A fixed k never lets Kelly stake more than 1 − k of the portfolio value. A model gives no such ceiling in advance, so the size cap is the only bound on how deep an order book is read. Kelly at the pair's own chance, the cash, the order books and the unwind limit (DR-80) still limit each trade.

### A single-contract model in model mode

- **How the chance is made:** the model is asked for each contract's own chance of settling YES. The pair's chance of paying is 1 less (contract B's chance less contract A's), held from 0.1% to 99.9% (`model_wrappers.pair_chance`). At 30% for A and 50% for B the pair pays with a chance of 80%.
- **The two forecasts can cross.** When A's chance is at or above B's, or less than a tenth of a point below it, the pair is priced at 99.9% and its k is 0.001 ÷ its mid spread. When either is not a number, the pair gets no score.
- **Nothing else in model mode differs.** The saved file holds a wrapper that takes the ordinary pair row, so loading, scoring, sizing, trims, the Trading tab and the replays treat it like any other model.
- **What a run reads for it:** one-minute prices and trades, because the file's columns hold both contracts' volatilities and net buying. They hold nothing of a later deadline, so the run does not keep every market for it.
- **Keep the wrapper's own check** (`PairFromContracts.problem_with`). `model_live` never looks at the model inside the wrapper, so this is the only thing that refuses a file whose inner model learned from other columns than the wrapper hands it.
- **Judge one on pairs, and not by the first table of the Models tab alone.** A model can beat the price on single contracts and still lose on pairs, because much of what it knows about an event is the same for both contracts and cancels. Of the first two tables only the first tests pairs. It counts every hour once, and how pairs are counted changes the picture. On the twelve tested months of 2026 (an offline test on a quarter of the single contracts; log loss, lower is better) these models scored 0.403 to 0.417 by hours, against the pair models' 0.439 to 0.444 and the price's 0.412; by each pair's planned hours 0.468 to 0.471, against 0.480 to 0.489 and 0.482, the one count in which their 90% ranges against the price did not hold zero; and with each pair counted once all eight models and the price lay between 0.395 and 0.403. Read it beside "Models against the Kalshi price", which compares every model with the price on pairs and whose first table counts one purchase for each event. There, on every tested hour, no model's log loss beat the price beyond chance, while three of the four single-contract models ranked the hours better (accuracy ratio 0.012 to 0.017 higher, ranges above zero). So those months do not settle whether these models know more about pairs than the price does.

Guard tests: `tests/test_model_live.py::TestSingleContractFiles` and `tests/test_main.py::TestModelModeRuns`.

### The 99.9% cap and a trade's size

**The 99.9% cap can put most of the account into one pair.** At a chance of 99.9%, Kelly's share of the portfolio is (chance less cost) ÷ (1 less cost), where cost is what one pair costs with its fee. On a made-up portfolio of $1,000 with no size cap:

| One pair costs | Kelly's share | Stake |
|---|---|---|
| 80c | 99.5% | $995 |
| 95c | 98% | $980 |
| 99c | 90% | $900 |

- **Only four things make it smaller:** the size cap, the cash, the order book and the unwind limit (DR-80). A size cap of 1.0 means none, and there is no Kelly-fraction setting. **Have a size cap saved before a single-contract model trades.**
- **The pair is bought at almost any price.** A margin of about a tenth of a cent after the fee is enough.
- **If the event then happens between the two deadlines, the whole stake is lost.** The 12-cent unwind limit covers a second leg that did not fill, not this.
- **Which pairs it takes cash from:** both Pair choices rank pairs by a score per 30 days. At "Highest expected return" a pair at 99.9% comes before other pairs of about the same cost and days. At "Widest gap" the score is the profit if the pair wins, at the average prices its own size pays. The model's chance counts there only through that size: a higher chance asks for more contracts, which reach dearer levels of the order book and lower the score.
- **A narrow gap ranks low at both, unless it closes much sooner than the other pairs.** It can earn only a few cents, so beside pairs that close as soon or sooner it takes whatever cash is left, up to the size cap. One that closes within days can rank first at both, and then takes its full stake before any other pair. On a made-up $1,000 with no size cap, a 6c gap that closed in 2 days took $937 and left $42 for a 30c gap that closed in 45 days. "My rules" with a number of days at "Skip if closing within" keeps such pairs out, and "All pairs" does not.
- **Narrow gaps are where this should happen most** (reasoning, not measured). A pair whose prices are 5c apart reaches the cap when the model's two forecasts sit 5 points closer together than the prices do. "My rules" with a smallest gap keeps such pairs out, and "All pairs" does not.
- **Read a single-contract model's three cap figures before it trades** ("At the 99.9% cap", "Stake on a capped pair" and "Share of buying at the cap"), in the first table of the Models tab.

### What model mode holds fixed

`config.model_fixed_toggles(model_rules)` is the one source of this list. `LiveSettings` refuses any other value and names each one.

| Setting | At "All pairs" | At "My rules" |
|---|---|---|
| Tier floors | off | off |
| Sell level | off | off |
| Min. days to maturity | off | off |
| Per-category k | off | off |
| K by days | off | off |
| Spread band | 0 to 1 | yours |
| Skip if closing within | off | yours |

The run keeps its own size cap, pair choice, four rebalance settings and both exclusion lists. `k` is kept but not used.

### Model rules: which pairs a model may buy

- **"All pairs" (`all_pairs`, as shipped):** every pair the model gives a chance.
- **"My rules" (`my_rules`):** only pairs inside your saved spread band that "Skip if closing within" allows. The model's chance still prices them.
- **"My rules" needs a model.** `LiveSettings` refuses it without one, and turning the model off sets it back to "All pairs".
- **With a band of 0 to 1 and the closing rule off, "My rules" leaves no pair out.** The Trading tab then says so in red, and the run logs it.

**Four routes set the fixed values, and none may turn "My rules" into all pairs:**

1. `main.py --model` keeps the saved band and closing rule while the choice is "My rules".
2. The Trading tab's script holds only the five settings that both choices share, and puts your two back when you pick "My rules".
3. The Trading tab tries each file it offers under the choice shown (`defaults_server._model_offer_refusal`).
4. The Backtest tab's link sends the Trading tab's own two values.

### Flags for one run

- **`--model '<the pin JSON>'`** sets the model and the fixed settings for its Model rules. Another flag that conflicts with them exits 2.
- **`--no-model`** turns the model off and Model rules back to "All pairs". The other held values stay as saved.
- **`--model-rules all_pairs`** over a model saved at "My rules" lifts both of your rules for that run.
- **`--model-rules my_rules`** over a model saved at "All pairs" keeps the band 0 to 1 and the closing rule off, with a warning. Give the run its own limits too: `--spread-min`, `--spread-max` and `--buy-min-days-to-close`.

### When the whole run refuses to start

Each of these exits 2 and says what is wrong, before the log, the live-run lock or any request. It is the same for a dev run, a dry run, a real-money run and a scheduled run.

- **The pin is badly formed,** on the command line or in `live_defaults.json`.
- **A setting model mode holds has another value.**
- **The file fails [the check of a model file](#checking-a-model-file).** It is missing, moved, changed, not on the list, or trained under other library versions.
- **What is inside the file does not fit** (`model_live.load_pinned_model`):
  - it cannot be unpickled, or is not what training writes;
  - it names another kind, file format, pair database format or set of library versions;
  - its column list is empty, has repeats or names a column the bot cannot work out;
  - the model gives no chances, or reads another number of columns, other columns or another order. Every part inside the model is checked, not only the outermost.

The file is read once, its SHA-256 is worked out again on those bytes, and those same bytes are loaded. A file swapped between the check and the load is therefore refused.

`main` also raises `ValueError` before any request when the model it loaded and the run's settings disagree (`main._check_run_model`).

### When a pair gets no score

**A live run keeps no prices or trades between hours.** Each hour it asks Kalshi for what the model needs, builds one row for each pair from the answers, and scores that row. `model_live.score_pairs` does it for each new pair and add-on, after its order books are read and before it is sized. `model_live.HeldScorer` does it for each held pair a trim asks about. A pair with no score is not bought, added to or trimmed that hour:

| Group | The pair gets no score when |
|---|---|
| Listing | The run has no list of Kalshi's series (this hour's request failed and no earlier saved copy can be read), so no pair is scored. Or the list lacks the series of one of the pair's contracts, so its category is unknown |
| Deadlines | A deadline cannot be worked out from the contract's wording, both fall on one day, or A is not the earlier |
| Order books (not for a trim) | The run has no top prices for the pair's two order books. Either a request for one failed, or the pair was set aside before or at the order-book step: its listed prices already ruled it out, no price on the books leaves a profit after the fee or the smallest gap "My rules" asks for, the book is too thin, one contract of each side costs more than the run may stake on a pair, or nobody offers YES on the later contract |
| Price history | The request for either contract's hourly prices failed. For a model that reads them, also when the request for either contract's one-minute prices or last week's trades failed, when the one-minute prices came back with gaps (an hour of the last 30 days that does not end on the hourly price), or when the request for the hourly prices of a contract at a later deadline failed |
| Quotes | Either contract's latest hourly price is more than 168 hours old, or shows no YES ask. Or, for a pair to buy or add to, one of its four asks or its mid spread is more than 2 cents (`config.MODEL_MAX_QUOTE_DRIFT`) from the ones in the row |
| Forecast | The model's answer is not a finite number, or scoring raised an error |
| Held pairs | Its partner has paid out (a lone leg), it is not held one YES and one NO, or a held market is not in the run's list |

A pair that is not a time-series pair gets no score either, a case a live run cannot meet today.

- **"Failed" means a request that got no usable answer this hour.** For prices and trades the log then has a WARNING that says "could not be read". Nothing is read later: the next hourly run asks again. The pair is never scored as if its price had stood still, or as if there were few trades or no later deadline.
- **It does not mean that Kalshi has none.** A contract with no trades reads fine, as none, and the pair is still scored. A contract with no prices at all reads fine too, and then fails the Quotes row.
- **The Order books row is mostly not a failure.** The books were read and held nothing the bot could buy at a profit, so the pair could not be bought that hour whatever its score.
- **The 2-cent test uses the best prices of the books,** never the average price the trade would pay. A trim makes the same test itself, on the books it reads after the score.
- **For a single-contract model the list is the same,** without the later deadline, which it does not read.

### Trimming held pairs

A trim follows all of [the ordinary trim rules](../key-patterns/selling-and-rebalancing.md) first. Once the pair's own wait has passed, `model_live.HeldScorer` scores it, and only then are its order books read. The pair is not trimmed when:

- the score fails for one of the reasons above, or the scorer itself fails (WARNING);
- it is not held as one YES on contract A and one NO on contract B;
- one of its markets is not in the run's market list;
- any of the five prices moved more than 2 cents between the model's quotes and the books just read;
- its chance gives no k.

If model mode is on and no scorer was handed in, one WARNING says so and nothing is trimmed. A scorer handed in with model mode off is a `ValueError`.

**Turning a model on or off, or changing it, can sell what you hold.** Every held pair gets a new Kelly size, so with Rebalance yes the next run can sell part or all of a pair once its wait has passed. The Trading tab warns of it in red, and a real-money run whose own flags change the model logs it.

### Which hour a score is for

- **The last hour that has fully closed** (`model_live.scoring_hour`). A run started at 03:36 UTC scores at 02:00, so a forecast is 1 to 2 hours old. All of a run's scores use the hour of its start.
- **The columns are the ones the pair database would store** for that hour, worked out by the same code. Guard tests: `tests/test_model_live.py::TestTheRowIsTheDatabaseRow` and `::TestLivePathsGiveTheDatabaseRow`.
- **Each market's candles are read once a run,** over 37 days and 1 hour. A failed read is remembered and not sent again.
- **Four markets are read at a time** (`config.MODEL_SCORE_READ_WORKERS`). In a production dry run on 18 December 2026 that read 126 markets in about 5 seconds, with no HTTP 429 (too many requests).
- **Some models need more reads.** One that reads net buying also reads each scored contract's trades of the last 7 days. One that reads a volatility also reads each scored contract's one-minute prices of the last 30 days, or since it was listed. One that reads the later deadlines' pace also reads those contracts' candles, and the run then keeps every market in its list (`Keeping every market this run: …`).
- **One-minute prices are the longest read:** up to 9 requests a contract, 7 on average for 30 contracts open on 29 December 2026 (under 3 MB each). At the 25 requests a second above, 120 contracts would add about 35 seconds to a run; that rate was not measured for so long a read. A trim reads its pair's two contracts one after the other, so a held pair can take a few seconds.

### What the log says

- **`Live settings:`** names the model and its file's fingerprint.
- **`Model scoring: not scoring A/B: <reason>`** is one line for each new pair or add-on left out. One whose scoring raised an error has a WARNING in its place: `Model scoring: scoring A/B raised …`, or `checking A/B raised …`.
- **When Kalshi's list of series could not be read at all,** no pair is scored: every pair's line says the list lacks its series, and in production an earlier WARNING starts `Series category listing unavailable`. One such line beside scored pairs means only that the list lacks that pair's series.
- **`Not trimming …: the model gave it no score: <reason>`** gives the reason for a held pair.
- **`Model scoring at … UTC: N pair(s) scored, M not scored (…)`** counts the reasons.
- **`Model score A/B: …`** gives each scored pair's chance, the mid spread and age of the quotes the model read, how far they moved since, and whether the pair was picked.
- **The sizer names the chance beside its k,** as in `model XGBoost 1a2b3c4d: p 0.970 (k 0.60 at mid spread 0.050)`, or `…: no score`.

### Before going back to older code

- **Set Model based trading to No and save.** Older code cannot use any model this version trained, because each file records the pair database's format and older code refuses a newer one. It does not know the four single-contract kinds either. Picking No also sets Model rules back to "All pairs", which is left out of the saved file, so older code can read it.
- **Set again what the model switched off before you save.** Turning a model off does not bring those settings back.
- **Set K by days to No as well if the older code is from before pairs could be 31 days apart.** It accepts only K by days values for 16 to 30 days, and every live run there would exit 2.
- **After going back, train again there, with one full backtest, before you choose a model** or use `--dashboard-only`. Older code refuses this version's pair database, models and saved backtest, and a full backtest makes all three again. `model_lab` alone stops with an error. Until then the older Trading tab still lists this version's files as the newest, and a live run there refuses them.

### Known limit

A market with no candle in the 37 days a run reads, but with an older one, has an empty quote age and empty volumes in a live run. The pair database has numbers there. It has no current quote in either, so such a pair is never scored.

## The model replays

A replay is a backtest that starts with nothing held and buys at a model's chance. Every full backtest replays each trained model and your saved settings from each tested month to the last day of data. `--no-models` leaves the replays out. The other results of the backtest do not depend on them.

### Two sets of replays

| | Models tab | Backtest tab's model menus |
|---|---|---|
| Starts | At each tested month | At the run's start; trades from the first tested month |
| Size cap and rebalancing | Your saved ones | Every size cap on the menu, each with 4 rebalancing choices |
| Pairs left out by the 14-day rule | Yes | No |
| Saved exclusions | Applied | Not applied; the page's own Exclude menus do it |
| Where | `ModelView.replays` | `ModelResults.cap_replays` |

- **Compare columns within one tab, never a model's figure on one tab with its figure on the other.** The table says why they differ.
- **Every column of the Models tab starts from the same balance** and trades only pairs whose later deadline plus 14 days is on or before the last day of data. The models are tested only on those. The page counts the pairs set aside.
- **The saved settings' column keeps all of its own rules.** Each model's column keeps your size cap, rebalancing and exclusions. Its money figures show what switching to that model would have done.
- **When your saved settings trade a model,** that model's column stands for them, and there is no other. If that kind was not trained in this backtest, no column stands for them, and the page says so with the reason.
- **With no usable saved settings,** there is no saved column. Every model runs at the backtest's own size cap, with no rebalancing and nothing excluded.
- **On the Backtest tab, the minimum price movement and the wait after a trade stay at the saved values.** With nothing saved they are none and 7 days.

### How a model replay trades

- **Each day uses the forecast of that month's model for that day's 9am Pacific hour.** That model never learned from the month.
- **It keeps the live rule.** A day with no forecast for a pair buys, adds to and trims nothing for it. A lone leg is left alone.
- **It runs under the fixed settings of model mode,** and the simulator refuses any other value, a sell level or a per-category table.
- **Held pairs are checked every day,** also when your saved settings do not rebalance.
- **Its log line** is `Model forecasts missing (…)`, one for each replay, even when none is missing. A default run with all eight kinds of model logs more than 700.

### The replays under your own rules

`ModelResults.rules_replays` holds one more replay for each kind and tested month. It buys only the pairs your saved spread band and "Skip if closing within" allow, with the tier floors off. This is what "My rules" would have done.

- **There are none, and one line says why,** when nothing is saved or your saved model buys from all pairs.
- **They exist only for the Models tab.** The Backtest tab's model figures always cover all pairs, and its bar says so.
- **With a model saved at "My rules",** the comparison of the two rankings and K by days use the same pairs, found with no tier floors. The rules a K by days table states are then the rules its pairs were found under.
- **The "My rules" choice under Rows** scores every column only on the hours those rules, and your exclusions, allow. If the forecasts file has no facts for a pair, the run keeps no model results, rather than score a pair no rule was asked about.

### How your saved settings are scored

- **At one k:** 1 − k × the hour's mid spread.
- **With per-category k:** each hour reads the table of its own month, built only from pairs settled before that month.
- **With K by days:** each hour reads the values of its own UTC day. A month before there were any values is marked "not measured".
- **Known limit: some early months see the future.** A month with fewer than 100 settled candidates before it (`CATEGORY_K_MIN_TABLE_CANDIDATES`) reads the per-category table of the whole history, which knows later outcomes. So does a month whose own table was too large to keep. One log line names those months.
- **A pair whose series has no category** reads its price-gap band's own k, and one log line counts those hours. A live run leaves such a pair alone.

### What a model replay cannot show

- **It buys only on Mondays at 9am Pacific.** A live run looks every hour. The Models page's "Hourly entry check" covers pairs that were open only between two Mondays.
- **The last days show no new trades,** whatever the model would have forecast. The database holds only settled pairs, so there are no forecasts for those days.
- **A month before the backtest's start date** holds no trade from before that date. One log line names such months.
- **It is not proof that a figure is right.** The layout check only sees the shape of the results.

### Against Kalshi's own price

**A model is worth trading only if it forecasts better than the price it trades at.** `backtester._model_yardstick` compares every model with Kalshi's price (1 − gap), the monthly k and your saved single k. The guide explains [the page's tables](../../guide/backtest.md#models-against-the-kalshi-price).

- **The log loss decides.** The other scores are shown beside it.
- **Every forecast is scored on the same hours.** An hour that lacks one of them is left out for all and counted.
- **`backtester.yardstick_purchases` is the one place the purchases are picked,** for the page and for the test script. They are the same for every forecast, so none can look better by choosing its own.
- **What it picks:** one purchase for each event group, at the first hour a scheduled run starts and your saved rules would buy.
- **The pick always uses your saved single k,** even with a model, K by days or per-category k saved. Those values may have been measured on these same months. With no usable saved settings no purchases are picked, and the page says why. The scores on every hour stay.
- **A comparison that cannot be made costs only itself:** one WARNING, and the replays stay.

### The checks for a model that memorized

`ModelResults.month_checks` scores each month's model on the hours it learned from, on the new month, and on the new month without any event it had seen. Kalshi's price is scored on the same hours. A model that beats the price only on the first has memorized its events. The neural network's first score also counts the events it keeps back to decide when to stop, though it does not learn from them.

The third score is there because one event can have an early pair in training and a later one in the month, which makes the second look too good.

### The two test scripts

The commands and what each option does are in [the guide](../../guide/backtest.md#two-tests-of-the-training-choices). Both train on past months, change no setting and save no model.

`scripts/model_accuracy_test.py` asks whether the changed random forest (starting from the price, calibrated on every event and sized to events) beats Kalshi's price. **It passes only when all of these hold:**

1. At least 100 purchases were scored.
2. Its log loss beats both Kalshi's price and the monthly k, each with the whole 98.33% range of the difference below 0.
3. The purchases it would have picked itself do not earn clearly less for each dollar than the shared ones.
4. No more than six tries have used the same months.

- **Why six tries and 98.33%:** each try is another chance to be lucky, so a 10% allowance for luck is shared by six. The weight test and K by days already used two. `tries.json` counts the rest.
- **The versions it trains:** today's (config.py as it is), a plain one with the price start and calibrating on every event turned off and no settings picked, and that plain one with each change and with all three.
- **What counts as another try:** other months, another last day of data, another way of training (the switches and the columns read are part of it) or other saved buying rules. Running the same try again does not count.
- **It does not compare reshaped inputs with stored ones.** Every version in one try reads its inputs the same way.
- **Expect a no.** On made-up data with about 150 purchases, a model with a modest real edge passed about 6 times in 100.
- **`--average`** tries the average of the four changed models, only after the main try passed on the same months, database, training and rules. It counts as a try. The average is used only if it also beats the random forest with its whole range below 0; otherwise the random forest stays.
- **`--new-since DAY`** is what a winner waits for: at least 75 purchases on events with no result known by the end of that day. It is safe so far when its log loss is no worse than either rival's and its average forecast is within two standard errors of the share that paid.
- **`--blend-only`** trains nothing and is not a try.
- **It stops when the forecasts were made from another pair database.** Train again first.
- **Keep `settings.json`, `tries.json`, `main_try.json`, `purchases.csv` and `purchases_average.csv` private.** They name your settings and purchases. The reports hold only scores.

### When a backtest keeps no model results

Each of these is one WARNING. `BacktestSweep.models` is then None, and every other result of the run stays:

- the forecasts file is missing, of another format or unreadable;
- per-category k or K by days is saved, and there is no table or values to replay it with. Results without it would wrongly say that nothing was saved;
- the kinds hold different hours of pairs, or the single-contract models different hours of contracts;
- a scored hour has no usable mid spread, which only a damaged file has;
- the results break their layout.

A training that failed, or that gave nothing to replay, is not in this list. The results then name your saved settings and give the reason for each kind.

**Cost.** On 18 December 2026 the Models tab's replays and scores took about 37 seconds, with no new peak in memory. The Backtest tab's 320 replays of the four pair models (20 size caps and 4 rebalancing choices each) took 200 seconds; the single-contract models add as many replays again. In model mode, size caps below 100% never share a replay, so each is simulated.

### The Backtest tab's model menus

The bar's "Model based trading" and "Model" menus show these replays. They change no live setting; a live run trades a model only once it is saved on the Trading tab.

- **"Yes" is offered only when the page can show every value the replays held** (`dashboard._model_why`). Otherwise a grey note gives the first reason: no model trained, no replays, a band, tier-floor, closing, rebalancing, price-movement or wait choice missing from the menus, or a size cap with no replay.
- **At "Yes" the bar sets and locks what the replays held:** Per-category k No, band 0 to 1, tier floors off, "Skip if closing within" off, no sell level, and the saved minimum price movement and wait. `k` is locked too. The size cap, Rebalance, Rebalance until, Model and Exclude menus stay open.
- **The k, k̂, per-category k and Scenario Explorer sections do not follow the model.** A note on each says so.
- **What it sends the Trading tab:** the Trading tab's own model file when it is of the kind shown, else this backtest's final file of that kind. It never sends the replays' locked minimum and wait as if you had chosen them.
- **While the Trading tab says "My rules",** the bar leaves your band and closing rule as they are there. A red note says that this page's figures cover all pairs.
- **A saved model whose kind this page did not replay** is named in a note, and the bar shows "No".

## Updating only the models

`python3 -m kalshi_betting.backtest --new-models-only` (`new_models.run`) keeps the last full backtest and replaces only the results of the models that changed. What it does for a person, when it needs a full backtest and what it asks to delete are in [the guide](../../guide/backtest.md#updating-only-the-models).

**When it is not sure, it refuses and says why.** That is the rule for every check below. A refusal exits 2.

- **It leaves the saved run and both pages as they were,** with two exceptions that the message names: the same start first finished an update that had been stopped, or it was itself stopped between two renames.
- **A refusal after the training leaves what was trained in `models/`,** the new forecasts file included.
- **It takes no other flag,** sends no request and never reads `live_defaults.json`. Every setting comes from the saved run.
- **It holds two locks throughout:** the one for backtest commands and the one for page builds.
- **It needs free disk space for a second copy of the forecasts file and 3 GB more** (`config.NEW_MODELS_SPARE_GB`), because the training writes the new file while the old one is still there. That is about 6 GB with eight kinds over twelve tested months.

### What it checks

Before it trains anything:

1. A swap that an earlier update was stopped in is finished, or forgotten.
2. The saved run can be read to its end, and today's simulator is the one that made it.
3. The forecasts file is the saved run's, is not damaged, and was made from the pair database on disk.
4. [The settings that change the results of models that learned nothing new](#settings-that-need-a-full-backtest) are the same.
5. The pair database is not damaged.
6. No page build is running or was left half done, and the page has the models' menus and all their files.
7. One saved model's results, worked out again with today's code, come out exactly the same.

After the training, and again right before the new pages go live:

- **Every model whose final file did not change must give exactly the saved results.** This catches a change in code that the simulator check does not cover. The input columns' effects are left out of the comparison, because training measures them again when only the way of measuring changed.
- **The hours both forecasts files hold, of pairs and of single contracts, must have the same input values.** See [what this catches and misses](#a-wrong-number-in-the-pair-database).
- **No other command may have trained the models meanwhile.**

**A model counts as changed when its final file is not the one the saved run names,** whatever this start trained. An earlier try may have trained it and stopped.

### Settings that need a full backtest

Some settings change the results of models that learned nothing new. The saved forecasts file remembers the first three, so a change is seen before anything is trained:

- `MODEL_WEIGHT_MIN_LIFE_HOURS` moves the monthly k shown beside every model. It also moves where the neural network stops, so that model is trained again whatever the switches say. As shipped every model is, because the switches that are on use it too.
- `MODEL_TEST_SAMPLE_ROWS` moves which hours are scored, once a month has more hours than the limit.
- `MODEL_TEST_SAMPLE_CONTRACT_ROWS` moves which hours of single contracts are scored. Any change to it counts, because the file holds only the hours the old limit let in.
- `MODEL_RANGE_LEVEL`, `MODEL_BOOTSTRAP_RESAMPLES` and `MODEL_METRIC_BINS` move the scores' ranges. They are caught when the saved results are worked out again.
- `MODEL_MIN_TRAIN_PAIRS` and `MODEL_MIN_TRAIN_EVENTS` are refused after the training, when they move the tested months.
- `MODEL_MIN_TRAIN_CONTRACTS` needs one only when it is raised above what some tested month has. The single-contract models then cannot be trained, so an update refuses. Lowered far enough, it lets an update add the ones the saved run had to leave out.

`MODEL_PERMUTATION_ROWS` and `MODEL_PERMUTATION_REPEATS` change nothing until a model is trained again.

**A new setting of the first kind must be added** to `model_lab._PREDICTIONS_META_SETTINGS` and `new_models._SHARED_SETTINGS`. Otherwise an update sees the difference only after it has trained.

**`MODEL_ROW_WEIGHTS` and `MODEL_SIZED_TO_EVENTS` need a full backtest when the saved run has results for a [single-contract model](#the-single-contract-models).** Those models train only with the first at `"hour"` and the second off, so an update could not give their results back. It refuses before it trains anything (`new_models.load_saved_run`).

**Known limit: it cannot see a change in how the pair database's numbers are worked out.** Those are `PAIR_NET_BUYING_MIN_TRADES`, `PAIR_VOLATILITY_MIN_SHARE`, `PAIR_PACE_MIN_DAYS`, `PAIR_FEATURE_MAX_CARRY_HOURS`, `PAIR_FEATURE_QUOTE_RANGE` and the code of `pair_features.py`, `event_types.py` and `pair_db.py`. An update never builds the database again. After such a change, raise `PAIR_DATA_FORMAT` or run a full backtest by hand.

### A wrong number in the pair database

The database can go bad without a rebuild, and SQLite's own check misses a changed byte inside a stored number. A model that learned from it would pass for a changed model. So every training is followed by a comparison of the input values both forecasts files hold (`new_models.check_same_numbers`). A difference asks for a full backtest, after deleting the database. A wrong number in the forecasts needs no deletion, because that backtest's training makes them again.

**Known limit: it does not see every wrong number.** It misses one in an hour no model forecasts (before the first tested month, or an hour of a single contract that is not scored), in how a pair ended, or one already there when someone last trained by hand. With one random byte changed in each of 40 copies of the tests' small database, 2 were published as a new model nobody had asked for.

### Files to delete before a full backtest

**An update that asks for a full backtest names the pair database for deletion when it cannot be trusted, and never the forecasts** (`new_models._with_advice`).

- **It names `pair_data.sqlite`** when one of its numbers may be wrong, because a full backtest that cannot rebuild the database goes on with the old one. It also names it when another program's file sits beside it, because a full backtest cannot replace it then.
- **The forecasts can stay whatever their state.** A full backtest's training keeps nothing from a file that does not match [its checksum](#the-forecasts-files-checksum).
- **It names every file beside them.** A killed program leaves a `-journal`, `-wal` or `-shm` file, and SQLite reads that into whatever new file takes the name. Wrong figures could then be published.
- **Nothing is trained or published while such a file sits beside the forecasts.** The message says to close the other program and run the update again, and, if the file is still there, to delete it and keep the forecasts. An empty log counts as nothing.
- **When the forecasts are damaged but `.new-models/` holds the saved run's copy,** the update goes on: its training makes every forecast and final model again. Without that copy a full backtest is needed, with nothing to delete.

Guard tests: `tests/test_new_models_refusals.py::test_no_full_backtest_asks_to_delete_the_forecasts` and `::test_a_pair_database_that_cannot_be_trusted_is_deleted_before_the_full_run`.

### Rules for changing the update

- **The simulator check forgives only added names.** A new kind of model adds one to `config.MODEL_NAMES` and to `MODEL_KINDS`, or to `MODEL_CONTRACT_KINDS` and `MODEL_CONTRACT_BASE` when it is a single-contract kind. A new training switch adds one to both `MODEL_CHANGES` and `MODEL_TRAINING_CHANGE_NAMES`. Nothing else may differ.
- **To add a kind of model,** add it to `config.MODEL_KINDS`, `MODEL_NAMES`, `MODEL_PARAMS`, `MODEL_SIZED_PARAMS`, `MODEL_TUNING_GRIDS` (`{}` picks nothing) and `MODEL_TRAINING_VERSIONS`, and add a branch in `model_lab._estimator` or `_own_kind`. Its colour goes in `model_page._KIND_COLORS`; without one it gets a shared colour.
- **To add a single-contract kind,** add it to `config.MODEL_CONTRACT_KINDS`, `MODEL_NAMES` and `MODEL_CONTRACT_BASE`, which names the pair kind whose settings, grid, version number and training code it uses. An update trains it alone and leaves every other kind as saved. A second one on the same pair kind also needs a line of its own in `model_page._column_style`. That function gives every single-contract kind its pair kind's colour, dotted, so the two would look the same on the Models page's charts. `tests/test_model_page.py::TestCharts::test_no_two_models_have_the_same_line` counts the lines and checks the dots, so change it with the style.
- **Either way,** add the kind's name to the two texts that type every kind's name by hand: the glossary's "Model" entry (`glossary.py`) and the note `live_dashboard` shows while there is no Models page (`_NO_MODELS_HTML`, which also says how many there are). `tests/test_glossary.py` and `tests/test_live_dashboard.py` check them. The Backtest tab's saved page digests then move, since its script lists every kind's name: amend them by hand ([golden digests](../ci-and-packaging.md#golden-digests-of-the-dashboard); GitHub cannot fail them).
- **Never change or delete a file the published page names.** Someone may have the page open. Write new files under numbers no file has and the page does not name, then a new page that names them.
- **The saved run, the page and the Models page change together.** All three are written whole in `.new-models/` first, with a record of what each was and becomes. A stop between two renames is finished by the next start. If any of the three has changed since, the update is forgotten, so a newer full backtest is never overwritten.
- **Never delete the new files once that record is written.** Some may already be in place.
- **The saved run's forecasts keep a second name in `.new-models/`** while an update is unfinished, because a training replaces the first. The next try reads the second name first.
- **Every refusal carries one of six remedies** (`new_models.FIX_FULL_RUN`, `FIX_REBUILD`, `FIX_WAIT`, `FIX_AGAIN`, `FIX_CAUSE`, `FIX_NOTHING`). Use `FIX_CAUSE` when a full backtest would stop at the same thing, such as a full disk, and `FIX_AGAIN` for what may not happen twice.
- **When the training finished before a refusal,** the message names the new model file that the Trading tab already lists, and says to wait before choosing it.
- **The saved run's first line records which models are newer** (`models_updated`). Both pages show it, and it keeps the full run's date.

Tests: `tests/test_new_models.py`, `tests/test_new_models_update.py` and `tests/test_new_models_refusals.py`.

## The Pairs page

`pair_page.build_pair_page` draws a report on the database and writes `pair_data_page.html` (`config.PAIR_DATA_PAGE_FILENAME`) in the repo root. Nothing that trades, sizes or simulates reads it. For what each section shows, read [the guide](../../guide/backtest.md#pairs-page).

### When it is built

- **Each full backtest and each `--dashboard-only`** builds it after the Data page and before the Models page. `--pair-data-only` builds it right after the rebuild. `--no-pair-page` skips it in all three.
- **Its forecast line uses the run's own k.** After `--pair-data-only` it uses the default k (`config.TIME_SERIES_INTERVAL_PROB_DISCOUNT`, 0.80), because that run has none.
- **Only `backtest.py` may import it.** It imports no other page builder, no backtester and no live module, so each page can change on its own (`tests/test_pair_page.py::TestIsolation`).

### How it counts

Each chart's note says which way it counts:

| Way | What counts once |
|---|---|
| Pair level | Each pair |
| First hour | Each pair, read at its first hourly row |
| Hourly rows | Each row, so a pair that lasts longer counts more |

- **Impossible pairs** are counted in the Overview and left out of every share and every split into paid and lost.
- **Four sections read a sample:** Movement, Volume and open interest, Correlations, and the median and percentiles in Columns. Each says how many rows it read.
- **The sample** holds about `config.PAIR_PAGE_SAMPLE_ROWS` rows (200,000), spread evenly over each pair's hours. The same database always gives the same sample.
- **Boxes** run from the 25th to the 75th percentile, with whiskers at the 5th and 95th.
- **Columns** works out the share filled and the mean over every row.
- **Volume and open interest** draws only values above 0, because its axis is logarithmic. A table and a note count the zeros.
- **Correlations** leaves a square blank when fewer than 30 rows have both values, or when a column never changes. Many columns come from the same prices, and the rows of one pair are not independent, so read the chart as "these move together", never as a cause.

### Rules for changing it

- **It never raises.** A section that fails is one amber line and one WARNING, and the others still draw. A database that cannot be read gives a page that says why. A page that cannot be written leaves the earlier one.
- **It never writes over the database.** An output path that is the pair database is refused.
- **Let SQL do the totals.** Never loop over the hourly rows in Python or load them all.
- **Read all the hourly rows only through `_HOURLY_WITH_PAIR`,** which makes SQLite go pair by pair. With a plain `JOIN`, SQLite went in time order and took 3.5 s, not 0.25 s, on 1.5 million made-up rows (`tests/test_pair_page.py::TestSample::test_every_pass_over_the_whole_hourly_table_reads_it_in_key_order`).
- **Give charts plain lists, never numpy arrays.** Plotly for Python writes an array in a form that the page's older Plotly script cannot read.
- **Do not call `config.time_series_profit_prob` for the forecast line.** That function may be called only on a spread worked out from quotes (DR-78). The page writes out `1 − k × mid spread` itself, and a test holds the two equal. A k that is not above 0 and at most 1 draws no line, and the note says so.
- **Escape every title, category and tag.** Text that Plotly draws goes through `_plot_text`, because Plotly reads some HTML tags in a label. The page has no script of its own beyond Plotly and its charts.
- **Its Terms come from `glossary.py`.** A term shown on several pages has the same words on each.

### The Pairs tab

The dashboard shows the page at `http://127.0.0.1:8767/pairs/`, inside its Pairs tab. `live_dashboard.py` only serves the file. It never builds it and never opens the database.

- **Only that one file is served there.** Any other address under `/pairs/` is 404.
- **With no file yet,** the tab says "There is no Pairs page yet" and names the commands that build it.
- **After building a page, reload the dashboard.** The tab loads its page on the first visit and keeps it until it has been hidden for 300 seconds (`config.LIVE_DASHBOARD_FRAME_UNLOAD_SECONDS`).
- **Never give its frame `allow-forms`, `allow-popups`, `allow-modals` or `allow-top-navigation`.** The dashboard lets any of its frames load the live-defaults server's pages, which can save settings and start real-money runs. The frame's permissions are `live_dashboard._PAIRS_FRAME_SANDBOX`.

## The Models page

`model_page.build_model_page` turns the models' results into one HTML file, `model_dashboard.html` (`config.MODEL_PAGE_FILENAME`), which the dashboard's Models tab shows. What each section shows is in [the guide](../../guide/backtest.md#models-page).

- **When it is built:** last, by every full backtest and every `--dashboard-only`. `--no-model-page` skips it. With `--no-models` it is still built and says there are no results, in place of any earlier page.
- **It never raises and never changes the results.** A section that fails is one warning line and the others still draw. A page that cannot be written leaves the earlier one, with one WARNING and no change to the exit code.
- **Results that fail the layout check** give a page that names the first problems.

### What the figures rest on

- **"All hours" and "Mondays 9am" show the same money.** They change only the forecast scores. "My rules" changes the money too.
- **The money figures come from `dashboard._point_kpis`,** the Backtest page's own function. Never work them out a second time.
- **In the By month table a column is one account that is never reset.** The months' returns multiply up to the whole replay's, and a trade counts in the month it was bought.
- **Work out the Treasury bill charge on the whole replay, then cut it to months.** A month cut first would treat money already in open trades as idle.
- **By month's returns always follow your saved rules.** With no saved settings there are none, and a line says so. With a model saved at "All pairs", each column's own replay is shown.
- **By mid spread cuts the first month's "All hours" view into ten bands** (`config.model_spread_band`), so its rows add up to that view. A column that view could not measure is "not measured" in every band. Its money comes from the same view's replays, where a model may buy any pair, so it differs from By month's.
- **Pairs left out of training are counted but not shown.** `ModelResults.settle_dropped` holds them, and `--new-models-only` compares it.
- **The final model files' scores are their kind's,** from the month-by-month tests. They are not a score of that one file.
- **"Training choices" compares six choices only:** what a forecast starts from, the calibration events, the models' settings (sized to events, picked each month or neither), the input columns, the row weights and the average. A change to `MODEL_PARAMS`, to a settings grid or the picking rule, or to the days and counts training uses, is not seen. The warning can appear only on a `--dashboard-only` rebuild after a change.
- **The SHAP panels and the table under them can list columns in a different order.** A panel goes by the largest average push, the table by weight.
- **"Accuracy tests" reads only the `.md` reports** in `model_accuracy_test/`. Never show that folder's other files, which hold your settings and purchases.
- **The single-contract table is its own count.** It scores one contract's chance of settling YES on hours of single contracts, in a pair or not ("My rules": both contracts of each counted pair hour, once), so its figures do not compare with the first table's.

### Rules for changing the page

- **Read every figure in its words from `config.py`,** such as the 14 days.
- **Keep "–" and "n/a" apart.** "–" is a figure that does not apply to its column (a cap figure of a pair model, the average, Kalshi's price or a saved k); "n/a" is one that applies and could not be worked out, with why on hover (`model_page._cap_cell`).
- **Never write a figure at the 99.9% cap that is above 0 as "0.0%"** (`model_page._cap_share` writes "under 0.1%"). Few hours reach the cap, and the stakes at them are large, so a reader must not take a small share for none.
- **Show what only the single-contract models bring only when the results hold one** (`model_page._holds_singles`): the cap rows, their own table, the two cap figures under "Checks" and the sentences about them. "Settings picked" is not one of these: By month offers it whenever some tested month's model picked settings, for the pair models too.
- **"Settings picked" reads "fixed" from the trainer's own words.** `model_page.PICK_NO_SETTINGS` must stay what `model_lab` records for a model with no settings to choose. A test reads `model_lab.py` for it.
- **Give no two models the same line.** Each pair model and the average has a colour of its own (`model_page._KIND_COLORS`). A single-contract model has its pair model's colour, dotted (`_column_style`). Guard test: `tests/test_model_page.py::TestCharts::test_no_two_models_have_the_same_line`.
- **Give Plotly plain lists, never numpy arrays.** The page's older Plotly script cannot read them.
- **Escape every text that comes from the results or a report.** The page's script never writes text: it shows and hides, sorts the pop-up with every input column, places a definition beside the pointer, and hands the chart library the already escaped row names of the SHAP chart.
- **A chart with an x-axis title keeps its legend above the plot** (`model_page._chart`; today only the Calibration chart). Below the plot a legend sits at a share of the plot's height, while an axis title takes a fixed strip of about 55 px, so the two collide once the legend has more than two rows, as it has with nine models. Known limit, on every chart of the page: when the page is widened in one step and a legend loses a row (a phone turned, a narrow window maximised), the chart library leaves the legend lying over the plot until the page is reloaded or its width changes again; a redraw after a resize would mend it and is not built.
- **Every model's SHAP dots are one chart, with a panel for each model.** A chart of dots takes two of the browser's graphics slots whatever it shows, and browsers commonly allow about 16 on a page, so a chart for each of eight models would use them all. Switch the dots inside this chart, as the SHAP type menu does, and never add a second chart of dots.
- **Change the rows of the SHAP chart in two places together:** the y range in `_swarm_chart`, and `showTip` in the script, which finds the panel from the pointer's place across (the first whose dots end at or right of it) and the row from its height. Every panel has a row for each column of the longest list on the chart, so both menu choices need one definition entry a row for every panel, empty where its list has ended.
- **Every panel is as wide as the longest name on the chart needs,** at least `_SWARM_CELL` pixels: the names are set in a fixed-width type (`_SWARM_NAME_PX` a character) in a strip left of the dots, with `_SWARM_DOTS` pixels for the dots and the axis title. A long column name widens every panel and never takes the dots' place. The script puts a definition box at the left of that strip, so it is told the strip's width (`names_px`).
- **Give a name in the input columns' tables its definition through `_TipBoxes.attribute`,** never a `title`: the panels of dots, the table and the pop-up share one box a name. The script moves a box into the pop-up when it is shown there, because an open pop-up covers everything outside it.
- **Change a column's definition in `input_definitions.py`.** A new wording there needs no new backtest.
- **Import no module that places orders, serves the dashboard or trains a model.** Guard test: `tests/test_model_page.py::TestIsolation`.

### The Models tab

The dashboard serves the file at `http://127.0.0.1:8767/models/`. `live_dashboard.py` never builds it.

- **Only that one file is served there.** Any other address under `/models/` is 404.
- **With no file yet,** the tab says "There is no Models page yet" and names the commands that build it. Then reload the dashboard.
- **Its frame has the same permissions as the Data tab's.** Never give it `allow-forms`, `allow-popups`, `allow-modals` or `allow-top-navigation`, for [the reason the Pairs tab gives](#the-pairs-tab).
- **It says when your saved settings have changed since the backtest read them,** each time the tab is chosen. Only a full backtest clears the note.
- **It lists only changes that move a figure.** It leaves out a newer file of the same kind of model, newer k values and the pair choice, because a backtest makes its own.
- **It never fails silently.** A page with no record of its settings, no saved settings now, a settings file that cannot be used and a check that cannot reach the server each have a sentence.
- **Changing how `config.live_setting_text` words a setting** makes that setting show as changed until the next backtest.
- **This check only reads the saved settings.** No trade depends on it. Guard test: `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_the_reports_never_write_the_saved_live_defaults`.

## Model mode on the Trading tab

The Trading tab can save a model, trade with it or try it in a dry run. **Confirm and trade sends real orders.** The steps are in [the guide](../../guide/live-trading.md#turn-on-model-trading).

### How a link names a model

- **The field `model` is `off` or the file's SHA-256** (64 hex digits). The saved model is looked for first, then the models folder's list.
- **Two list entries with one SHA-256 but another kind or file name** are refused.
- **A model that neither names** is reported in a banner, and the page shows the saved settings.
- **A link that leaves `model` out keeps the saved choice.** It is refused if it moves a setting model mode holds.
- **A link may name only one of** a model, a per-category k table and K by days values.
- **A link that leaves `model_rules` out** keeps the saved choice with a model, and means "All pairs" without one. If it names a model, one red line asks you to check Model rules, Spread band and Skip if closing within, because a choice you had not saved is lost.

### Before a save, a trade or a dry run

With a model on, the server refuses with a 409 page, saves nothing and starts nothing, when:

1. **The model is not exactly an entry of the list,** by kind, file and SHA-256.
2. **Its file fails [the check of a model file](#checking-a-model-file).** The page already shows this in red, with no working buttons.
3. **The SHA-256 now names another file than the page showed,** or the page did not send the file name it showed. The page signs that name, so a list rewritten in between cannot slip another file in.

- **A proposal with model mode off is never checked.** "No" can therefore always replace a saved model, even when its file is gone.
- **The run it starts checks the file again** before any request.
- **If the saved settings hold something a link cannot carry,** the page has no buttons and says that live runs still trade them as saved.

### The menus

- **The Model menu lists** the newest file of each kind, the saved one (marked "(saved)") and the one proposed. Another file is offered only if it passes the check and a save with it would be taken. A file left out has a grey note with the reason.
- **"Yes" is not offered when there is no usable file.** A grey note says how to train one when none is listed.
- **With K by days on, only "No" is offered.** Turn K by days off first. With per-category k on, "Yes" is offered and turns that off.
- **At "Yes"** the held settings show only their fixed values, and `k` only its own, unused. Size cap, Pair choice, the four rebalance settings and both exclusions stay free.
- **Picking "No"** opens every menu again and leaves the held values as they are until you change them.
- **Turning a model on starts at "All pairs",** which sets the band to 0 to 1 and the closing rule off. Moving to "My rules" puts back the saved band and the saved closing days.
- **The scores shown for a model are its kind's,** month by month. They are not a test of that one file, and the page says so.
- **For a single-contract kind** the page counts the contracts the file learned from, where it counts pairs for the others, and one more line says how a pair's chance is made. Both go by the model's own kind (`config.is_contract_kind`), so a file the list no longer names still gets that line. Add no key to a list entry for such a thing: the reader refuses an entry with a key it does not know, so an older checkout would no longer list the file.

### The red lines

- **What model mode switches off,** and that `k` is kept but unused. If you pick "My rules" over saved settings that use tier floors, a line also says that the model does not keep those floors.
- **One trade can reach the whole size cap,** and with Rebalance yes, add-ons can top a held pair up to it.
- **The model changes** from the saved one to another, or is turned on or off, so held pairs may be sold.
- **When a model is turned off,** each held setting that still has its fixed value is named, so you can set yours back. Per-category k, K by days and Min. days to maturity are never named. Nothing is named when the same change turns a per-category k table on, because the table holds those settings itself.
- **"My rules" leaves no pair out,** when the band is 0 to 1 and the closing rule is off.

### The Scheduler tab

When the saved model's file fails [the check of a model file](#checking-a-model-file), a red line says so, whether or not the scheduler runs. Every scheduled run would then exit 2 before any request, so nothing is traded or trimmed. Start scheduler is refused until you save another model or "No".

**A model that learned from a pair database of another format gets no red line,** because that check does not load the model. Every scheduled run exits 2 all the same.

Guard tests: `tests/test_defaults_server.py::TestModelSaveAndRun`, `::TestModelMenus`, `::TestModelConfirmation` and `::TestModelRules`.
