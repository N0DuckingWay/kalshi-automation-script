# Sizing: how many contracts a trade buys

How the bot decides the size of a time-series pair trade: YES on the earlier market (A) and NO on the later one (B), in equal counts. The code is `strategy.py`, with the book reading in `scanner.py` and the shared rules in `config.py`. The backtest sizes through the same code, so a change here changes both.

## In this file

- [What the sizer does, in order](#what-the-sizer-does-in-order)
- [Kelly's denominator includes the fee (DR-62)](#kellys-denominator-includes-the-fee-dr-62)
- [Two other share rules: equal risk and maximum Sharpe](#two-other-share-rules-equal-risk-and-maximum-sharpe)
- [Size on the portfolio value, spend only cash](#size-on-the-portfolio-value-spend-only-cash)
- [How deep enrichment reads a book](#how-deep-enrichment-reads-a-book)
- [Finding the size: a search over real fill prices](#finding-the-size-a-search-over-real-fill-prices)
- [Buy only what the order can reach (TS-08)](#buy-only-what-the-order-can-reach-ts-08)
- [Buy only what an unwind could buy back (DR-80)](#buy-only-what-an-unwind-could-buy-back-dr-80)
- [Fitting the fees into the budget](#fitting-the-fees-into-the-budget)
- [Choosing trades and spending the cash](#choosing-trades-and-spending-the-cash)
- [Showing the selected trades](#showing-the-selected-trades)
- [Where the backtest differs](#where-the-backtest-differs)
- [Accepted risks](#accepted-risks)

## What the sizer does, in order

1. **Enrichment** (`scanner.enrich_with_orderbook_prices`) reads each pair's two order books, keeps the price levels worth buying, and stops at the depth the largest possible trade could use.
2. **`strategy.compute_trade`** sizes one pair:
   1. It refuses a pair that is not a time-series pair, is not tradeable, or has no usable mid spread. The forecast is made from the mid spread (DR-78), so without one there is no chance of profit to size on.
   2. It reads the pair's k once (`strategy.pair_k`, through `config.pair_interval_discount`). A pair given no k is not sized, and nothing falls back to another k.
   3. It finds the largest count whose own fill price passes every check (`_solve_marginal_size`).
   4. It lowers the count until the cost with exact fees fits the budget.
   5. It refuses the trade if a win would not pay more than nothing after the exact fees.
3. **`strategy.select_portfolio`** ranks the sized trades and spends the cash on them in order, shrinking one that no longer fits.
4. **`scanner.validate_pair_price`** reads the books again just before sending, and drops a trade its fresh books no longer support.

The checks on each count, in `strategy._evaluate_size`, run in this order:

| Check | What it refuses |
|---|---|
| Fill price | A count the book does not hold, or a leg price outside 0 to 1 |
| Reach of the buy orders (TS-08) | A count its own limit prices could not fill |
| Reach of an unwind (DR-80) | A count an unwind could not buy back within 12¢ a contract |
| Edge after the fee | A pair whose two prices and fee leave no profit |
| Kelly fraction | A fraction of zero or less. A share rule, when the sizer was handed one, then takes the fraction's place ([below](#handing-the-sizer-a-share-rule)) |
| Size cap and held stake | It lowers the fraction to the cap (`config.pair_size_cap`) and, for an add-on, by what is already held (DR-77) |
| Budget | A count above what that fraction and the cash can buy |

## Kelly's denominator includes the fee (DR-62)

**`b = net spread ÷ (price A + price B + fee)`, where the fee is `config.fee_per_pair_approx`.** `b` is what a win earns for each dollar a loss costs. A losing pair loses its fee as well as its contracts, so the fee belongs in the denominator as well as in the net spread.

- **What goes wrong without it:** the expected value is overstated by the chance of losing times the fee, and trades that lose money on average pass.
- **Three places hold this arithmetic and must change together:** `kelly_b` in `strategy._evaluate_size`, `kelly_b_entry` in `backtester._simulate_at_discount`, and `b` in `dashboard._kelly_fraction`. If the backtest's copy differs, it replays a different rule from the live bot. The tests that compare code by structure do not check it; `tests/test_strategy.py::TestKellyRiskIncludesFees` pins it by value.
- **Never merge `b` with the reported `profit_ratio`.** `TradeSpec.profit_ratio` leaves the fee out of its denominator on purpose. It feeds `monthly_profit_ratio`, which ranks trades when Pair choice is "Widest gap", and the trade log's Profit Ratio column. Changing it would change which trades are bought.
- **The cap has one definition, `config.pair_size_cap`:** the run's cap for a time-series pair and 0 for any other type. The live sizer and the backtest both call it. `dashboard._kelly_fraction` plots the fraction before the cap, on purpose.

### Open residual: a small trade can be slightly negative at its exact fees

A Kelly fraction above 0 means a positive expected value at the smooth fee, not at the exact fees, each of which is rounded up to the cent. Never state the guarantee without that qualifier.

- **What still gets through:** near the break-even line, a trade of a few contracts. With YES at $0.30 on A and NO at $0.50 on B, one pair can win $0.16 or lose $0.84. At a chance of profit of 0.835 (k 0.75, mid spread $0.22) its expected value is −$0.005.
- **What is checked:** `compute_trade` checks only that a win pays more than nothing (above `PRICE_EPSILON`). `select_portfolio`'s shrink is stricter and does check the expected value at the exact fees.
- **A smaller count is not tried.** Because of the rounding, what a win pays does not rise steadily with the count: at $0.04 + $0.95, two and four pairs win nothing and three win a cent. A pair refused at four is not tried at three.

## Two other share rules: equal risk and maximum Sharpe

**`config.weighted_share(weighting, p, cost)` gives a pair's share of the portfolio value under a rule other than Kelly's.** `p` is the pair's chance of paying, and `cost` is what one contract pair costs with its fee. Only a backtest run given another weighting than Kelly hands the sizer such a rule ([how](../known-gotchas/backtest-sweeps.md#a-run-at-another-weighting)). Every other backtest run, and every live run, sizes by Kelly. Live runs must keep doing so.

| Weighting | Share before the size cap | In words |
|---|---|---|
| `equal-risk` | `EQUAL_RISK_PER_PAIR × cost ÷ √(p × (1 − p))` | The same expected swing in every pair: one standard deviation of its result is 8% of the portfolio value |
| `max-sharpe` | `cost × (p − cost) ÷ (p × (1 − p))` | The expected return divided by its variance |

- **A weighting never decides whether to buy.** A pair whose cost is not below `p` gets a share of 0. Without that test, equal risk's formula would stake money on losing pairs.
- **A certain win (`p` of 1) gets a share of 1,** since it has no risk to divide by. The size cap then decides. No share is above 1.
- **`EQUAL_RISK_PER_PAIR` is 0.08** to keep the stakes near Kelly's at the k values used most. It was not picked for its returns.
- **A share can grow as the pair gets dearer,** where Kelly's shrinks. Equal risk's grows for as long as the pair has an edge; maximum Sharpe's grows until the cost reaches half of `p`, then falls. So the share at the best price is not always the most a deeper, dearer trade can get. `config.largest_weighted_share` gives that most, at this cost or any higher one. Use it, never the share at the best price, to tell whether a size cap could bind.
- **`kelly` has no rule here:** asking for its share of a pair that has an edge and a `p` below 1 raises `ValueError`, because the sizer works out Kelly's share itself.

`tests/test_config.py::TestWeightedShares` pins the formulas and the bound.

### Handing the sizer a share rule

**`strategy.compute_trade(share_rule=...)` sizes a pair by another rule.** The rule is a function that takes the pair's chance of paying and the cost of one contract pair with its fee, and returns the share of the portfolio value. Left out, the pair is sized by Kelly.

- **Only `backtester.py` may pass it.** A live module that did would size real orders by a rule no live run is meant to use.
- **Kelly still decides whether to buy.** The rule is asked only after Kelly's fraction has come out above 0. So a rule that gives every pair a share still buys no pair that loses money on average at the approximate fee.
- **Every limit on size still applies:** the size cap, the cash, the book's depth, the reach checks and the fees. `TradeSpec.kelly_fraction` then holds the rule's share after the cap.
- **Each step of the sizer must hand it on,** from `compute_trade` through `_solve_marginal_size` and `_halving_search` to `_evaluate_size`, which asks it. A step that dropped it would size some counts by Kelly and raise no error. `_holds_kelly_share` does not take it, so an add-on's refusal line still reads the pair's Kelly share.
- **Hand enrichment its `bound` with it** (`scanner._enrich_pair`, for the backtest alone too): the largest share the rule could give the pair, after the size cap. Without it the book is read only as deep as the largest Kelly share could buy, and a bigger share would be cut to that depth with nothing said.

`tests/test_strategy.py::TestShareRule` pins this, and reads the code of every module to check that none but `backtester.py` passes either one.

## Size on the portfolio value, spend only cash

**The budget of a trade is the smaller of (portfolio value × its Kelly fraction) and the cash** (`config.kelly_budget`). The portfolio value is the cash on every shard plus Kalshi's value of the open positions. Sizing on cash alone would shrink every trade as money moves into positions; spending more than the cash is impossible.

- **An add-on (DR-77)** first has its fraction lowered by what the pair already holds, at its current worth plus the fees paid for it (`config.held_pair_fraction`). It can never take a pair past the size of a new one.
- **Hand enrichment and the sizer the same portfolio value, the same cash and the same `LiveSettings`.** Otherwise the depth enrichment read no longer covers the size chosen. `select_portfolio` gets the cash alone.
- **What stays on cash:** the trade log's balances, the run result's `balance_before` and `balance_after`, the funding of each shard, and the balance read after trading.
- A dev run holds nothing, so `--sandbox-balance` is both numbers.

`tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_the_live_run_sizes_on_portfolio_value_and_spends_cash` pins which number each step is given.

### The $50 minimum

`MIN_BALANCE_CENTS` is compared with the portfolio value. Below it the run stops with exit code 10 and logs `Portfolio value $X (cash $Y) is below minimum $50.00 — skipping run.`

Cash alone below $50 is only a WARNING, `Cash $Y is below the $50.00 minimum but the portfolio value is not`, and the run goes on. With almost no cash it then buys nothing, and that warning is the line that says why.

### When Kalshi's value of the positions is refused

Every prod run logs `Sizing on portfolio value $X = cash $Y + open positions $Z`. When the reply holds no readable value, `$Z` reads `not read (counted as $0.00)`, a WARNING says so, and the run sizes on the cash alone. That can only make trades smaller.

`main._checked_positions_value` then checks a readable value against the contracts held:

- **A value of 0 is always kept,** since it adds nothing.
- **A value above 0 is kept only when all of this holds:** the positions list was read to its end, every count in it could be read, and the value is at most $1 (`CONTRACT_PAYOUT_DOLLARS`) for each contract held. No contract can be worth more.
- **After a run's sales** the value is checked again, and is refused if it may still count what was sold.
- **A refused value** logs `Kalshi's value of the open positions ($V) is not used: <reason>`. The run sizes on the cash alone, applies the $50 minimum to that cash, and adds to no held pair.
- **A value above what the contracts can be worth, or a positions list cut short, also stops all buying that run** (exit 40, SW-08). The list may be missing a held market, and the run would not know its ladder.

Without this check, a value in the wrong unit would make the budget of nearly every trade the whole cash, and the size cap would stop limiting anything.

## How deep enrichment reads a book

**A pair is priced only as deep as one trade could buy.** `scanner._enrich_pair` averages the levels up to `config.max_affordable_pairs`: the count the largest possible Kelly fraction could buy at the best price. Averaging the whole book instead gives a price no trade would pay, and drops pairs whose first few levels have a real edge (finding #51).

- **The largest fraction is `config.max_kelly_fraction`:** the smaller of the size cap and 1 − k. Kelly's fraction is always below 1 − k on a pair enrichment keeps (at a k of 0 the cap alone limits it).
- **Which k it uses:** the run's own k. With per-category k or K by days on, the table's smallest k (`smallest_k`). In model mode 0, so the cap alone limits it, because the pairs have no score yet.
- **A `bound` handed in takes its place** ([only the backtest may](#handing-the-sizer-a-share-rule)).
- **The rounding in `round(1 − k, 12)` matters.** In floats 1 − 0.8 is 0.19999999999999996, which would lower the count by one on round numbers.
- **`portfolio_value_cents` has no default.** A default would bring back whole-book pricing without a word.

With a table of k values, one pair's book can be read deeper than its own k could use. None of the three effects sizes a pair past its own k: enrichment may skip a pair that a shallower read would keep; the sizer may refuse a pair enrichment passed, with a line starting `No size fits`; and the count may come out higher or lower than it would with one k. The user has accepted this. `tests/test_strategy.py::TestNoPairIsSizedPastItsOwnK` pins the limit.

### Levels with no edge are cut first

`scanner._levels_with_edge_after_fee` cuts the levels at the first one with no profit left after the fee, before the average is taken. With no price floor, such levels would drag the average down and drop a pair worth trading. Keep it in both places that use it: enrichment, and the last check before sending (`validate_pair_price`).

### What enrichment writes on the pair

- **`depth_levels`:** each level as (price of market A's leg, price of market B's leg, contracts), cheapest first. The order is by market, not by side.
- **`max_contracts`:** the count the written prices are good for, and the top of the sizer's search. 0 means only "not enriched". A pair whose book or budget cannot give one contract is dropped with its own line instead. Nothing may overwrite it with a count from the reach checks.
- **`unwind_levels`:** the YES asks on the later market, for the [DR-80 check](#buy-only-what-an-unwind-could-buy-back-dr-80).

A refused pair comes back with the first check that failed: one of the `ENRICH_*` codes in `scanner.py`, or a `SPREAD_*` code from `config.py`.

## Finding the size: a search over real fill prices

**Each count is judged at the price that count would really pay** (`scanner.prefix_fill_prices`), and a count is returned only after it has itself passed every check. The solved prices are written on a copy of the pair (`strategy._priced_pair`), so the order limits, the unwind's limit and the trade log all read them through `scanner.leg_prices`.

- **It searches; it does not step down from the top.** A pair can be a good trade at a real size and a bad one at the full depth of its book. Testing only the largest count would throw those pairs away.
- **The passing counts can have gaps.** With NO asks of $0.30 × 1,000 and $0.33 × 600, counts 1 to 1,000 and 1,501 to 1,600 pass and those between do not. The search halves its range, so it can settle below a gap. That makes a trade smaller, never wrongly priced.
- **Books are recognised by type, never by whether they look true** (`strategy._depth_levels`, `strategy._unwind_levels`). A test's stand-in object looks true and would be read as nonsense levels.
- **A pair with no book is sized once, on its written prices.** Keep that path unchanged: the backtest's Kelly check relies on it (`tests/test_backtester.py::TestKellyShrinkParity`).
- **The search stops after `SIZE_SOLVE_MAX_ITERATIONS` passes.** It needs about 20 even for a million contracts. If it ever stopped there, it would use the best count already checked and log a WARNING.

## Buy only what the order can reach (TS-08)

**A count must be depth the order's own limit price can buy.** Each leg is one fill-or-kill order with one limit, taken from the leg's average price. An average sits below the dearest level it covers, so the top of the depth being priced can lie above the limit.

- **What goes wrong without it:** Kalshi kills the order, which looks just like a price that moved. When the dear levels are on the YES leg it is worse: the NO leg fills first, then the YES leg is killed and the pair is unwound at a loss.
- **`strategy._reachable_contracts` is the one definition.** It takes each leg's limit from `scanner.v2_effective_cap`, the same arithmetic the order body uses, and counts the depth at or below both. Never work the limit out again anywhere else: two copies will disagree.

It is applied in three places, and all three are needed:

1. **In `_evaluate_size`,** for every count the search tries.
2. **In `compute_trade`, after fees have lowered the count.** A lower count can fall in a gap. This step has never been seen to act, because the search settles below gaps, but that is luck and not a promise. Do not delete it as unused.
3. **In `validate_pair_price`,** against the fresh books and the price about to be sent. Its WARNING says `reachable at the FoK limit`, so it is not mistaken for a thin book.

## Buy only what an unwind could buy back (DR-80)

**A count must be no more than an unwind of the NO leg could buy back at a loss of at most 12¢ a contract** (`ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT`). If the YES leg is killed after the NO leg fills, the bot closes the NO leg by buying YES on the later market. When too few sellers rest near the price, most of the NO leg stays open or costs far more to close. This happened live: a trade of 139 contracts had sellers for only 6 within the limit, and 133 were left open.

- **The count comes from `scanner.unwind_reach`:** the contracts offered on the later market at or below `scanner.unwind_loss_cap_price`. That price is 1 − (the NO price, rounded up to a whole cent, − 12¢), placed on the market's price grid.
- **The sellers are read from the later market's NO bids.** Never use its YES bids, or the earlier market's book.
- **Use the NO price the trade pays at that count,** never enrichment's average.
- **The 12¢ arithmetic lives only in `scanner.rollback_floor_cents`.** It rounds the NO price up, never to the nearest cent. Rounding a price of 56.5¢ down would count sellers who cost 12.5¢.
- **`unwind_levels=None` means no book was read,** and skips only this check in the sizer. **An empty `()` means there are no sellers,** so no count fits and there is no trade. Never treat the two alike.
- **A later market whose prices are more than 12¢ apart is not bought at all,** since no seller is in reach.
- **The unwind order itself is not capped at 12¢.** It bids at the top of the grid, so that it closes whatever it can. Only the size keeps a normal unwind within the limit. See [the order rules](../known-gotchas/orders-and-v2.md).

How the search uses it: the counts this check allows have no gaps, so the search first finds the largest (`_largest_unwind_closable`) and tests it. If that count fails another check, the larger result of two searches is used, one below that count and one over the whole range. Searching only the shorter range settled far too low on some books.

`validate_pair_price` checks again on the fresh book, at the price about to be sent. It logs `Unwind reach for …` for a trade that passes and a WARNING for one it drops. The backtest gets the rule through the same functions.

**Open residual:** the 12¢ is measured from the price the trade was sized at, not from the NO order's limit, which is one price step higher. If the NO book moves up in between, an unwind can lose about 1¢ more, 13¢ a contract on a whole-cent market.

`tests/test_strategy.py::TestUnwindReachSizing` and `tests/test_scanner.py::TestValidatePairPriceUnwindReach` pin the rule.

## Fitting the fees into the budget

**After the search, `compute_trade` lowers the count until contracts plus exact fees fit the budget.** Kelly's budget is divided by the contract prices alone, so without this step a trade that uses its whole budget would run over its cap.

When that changes the count and the pair has a book, the step repeats: price the new count, check its reach (TS-08), and fit the fees again, until the count stops moving. The repeat is needed because a smaller count buys at lower prices, and the exact fee of a leg above $0.50 can rise by a cent as its price falls. The count only ever falls, so it ends. DR-80 is not checked again, since a smaller count at a lower NO price always still passes.

## Choosing trades and spending the cash

`strategy.select_portfolio(specs, cash_cents, *, pair_choice, held_ladders)` takes the trades in rank order while the cash and the ladders last.

- **Rank:** Pair choice "Highest expected return" ranks by `expected_monthly_return`; "Widest gap" ranks by `monthly_profit_ratio`. The choice has no default. See [the pair choice page](../known-gotchas/pair-choice-and-k-by-days.md).
- **One market or ladder is used once per run** (DR-76). Always pass `held_ladders`: its default is empty, so leaving it out refuses nothing.
- **Cash is counted in whole cents.** Each trade sets aside `TradeSpec.cash_need_cents`, the most its two orders could take: for each leg, the count times the higher of its limit and its fill price, plus the largest fee between them, rounded up (`strategy._order_cash_cents`).
- **That reserve is never below what the shards are asked to hold** (`trader._required_cents_by_shard`), because both round with `config.leg_cash_cents`. So the cash always covers the shards' needs together.

### Shrinking a trade to the cash left

A trade that needs more than the cash left is shrunk to the largest smaller count that fits (`strategy._shrink_to_cash`), and is skipped only when not even one pair fits. Each candidate count is tested in full, because of the gaps described above.

`strategy._spec_at_count` checks what a smaller count can break: the book holds it, its orders can reach it, a win still pays, the expected value is still positive at the exact fees, and the cash covers it. It does not repeat the Kelly, spread, edge or unwind checks, because a smaller count only lowers both prices, and lower prices never undo those.

- **The expected value is checked here because cent rounding matters most at small counts.** A shrink can otherwise turn a good trade into a losing one.
- **A shrunk trade keeps its rank and its Kelly figures.** They describe the trade before the shrink.
- **A shrunk add-on is still an add-on** and still gets the check of the held counts before sending.
- **A time-series trade that carries no k is never shrunk,** since its expected value cannot be worked out.

Log lines: `Shrunk '<title>' from X to N contract pairs to fit the $C of cash left`, `Trades shrunk to fit the cash left: N`, and a closing `Portfolio:` line with the cost and the cash set aside.

### Open residual: the reserve is held on the total, not per shard

Each shard is funded to its legs' cost at the fill prices, not to the reserve above. A shard, including one that sent money to another, can therefore end up below its own reserve.

If Kalshi holds cash at an order's limit price rather than at its fill (not known), a YES leg on such a shard could be refused for lack of cash after its NO leg filled, and the NO leg would be unwound. Funding each shard to its reserve would fix this. It is not built, because it would also drop trades on shards that cannot receive transfers.

## Showing the selected trades

**Match a selected trade to its candidate by the pair's two tickers, never by `id()`** (`main._display_specs`). `compute_trade` returns a copy of the pair, and `select_portfolio` returns a new object for a trade it shrank. Matching by object finds nothing, and the pairs table shows `—` for a trade that is really being placed.

## Where the backtest differs

The backtest sizes through the same `scanner._enrich_pair` and `strategy.compute_trade` (`backtester._size_trade`), over modeled order books. These differences remain:

- **Portfolio value:** live reads Kalshi's own value of the positions. The backtest values each open leg at the latest ask for the side it holds, at its payout once it has paid, or at cost when it has no quotes (`backtester._open_value`). Either can be the higher.
- **When:** the backtest sizes at Monday 09:00 Pacific, after payouts, sales and trims up to then. A payout after 09:00 counts at the next checkpoint (SW-21).
- **Cash:** it spends a trade's cost with fees, with no reserve for limit prices.
- **Shrinking:** it sizes each candidate on the cash left, through `compute_trade` alone. It has no expected-value check at the exact fees, which live's shrink has.
- **Ranking:** it ranks at the best prices in the book, where live ranks at the prices the trade would pay.

Both paths count the fees already paid as part of a held pair's stake, but not as part of the portfolio value. That leans toward adding less.

## Accepted risks

- **There is no limit on the total at stake.** Each run sizes on the whole portfolio value however much is already committed, so only the cash stops it. These bets can lose together, and Kelly for one bet at a time then bets too much. The size cap limits each pair, not the sum.
- **A small shrunk trade blocks its ladder until it pays out** (DR-76). Skipping it would have let a later run buy the full size. There is no minimum size, by the user's choice.
- **Kalshi's value includes positions opened by hand,** and could count a payout twice for a moment if it falls behind the cash. That is why the sizing line logs all three numbers.
- **A value that is wrong but still below $1 a contract passes the check.** The cash limits the loss, and the sizing line shows the value as read.
