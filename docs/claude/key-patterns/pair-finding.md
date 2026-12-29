# Finding pairs: the category filter, the live spread rule and the legs

Which pairs a live run may buy, and which side of each market it buys. For whoever changes the time-series finder, the category filter, enrichment (pricing a pair from its order books) or the check just before an order.

In every pair, `market_a` (A) is the earlier contract and `market_b` (B) the later one. `pA` and `pB` are their YES asks, and `nB` is B's NO ask. The spread is `pB − pA`.

## In this file

- [One finder, no dedup step](#one-finder-no-dedup-step)
- [The live category and tag filter](#the-live-category-and-tag-filter)
- [Kalshi's series listing](#kalshis-series-listing)
- [The live spread rule](#the-live-spread-rule)
- [Checks on the fresh order books](#checks-on-the-fresh-order-books)
- [Known residual of the live spread rule](#known-residual-of-the-live-spread-rule)
- [Time-series legs and submission order](#time-series-legs-and-submission-order)
- [Skip if closing within](#skip-if-closing-within)
- [Markets a live run could never buy](#markets-a-live-run-could-never-buy)

## One finder, no dedup step

- **Pairs come from one place:** `scanner.find_time_series_pairs` live, `backtester._extract_pairs` in the backtest. No list of pairs is ever merged with another, so none needs a dedup step.
- **Never rely on a dedup as a safety net (DR-02).** Two games of one series with the same wording must be refused inside both finders, by [the one-series rule](../known-gotchas/time-series-pairing.md#the-one-series-rule-dr-02-dr-54-dr-55-sw-03).
- **How many pairs a question gives:** at Pair choice "Widest gap" the finder keeps the one best pair of each question (a tradeable one first, then the widest spread). At "Highest expected return" it keeps every tradeable pair, and `strategy.select_portfolio` buys at most one.
- **`select_portfolio` refuses any type but time-series,** with one WARNING each. Nothing forms another type, so one reaching it is a bug. It then ranks and buys as [choosing trades](sizing.md#choosing-trades-and-spending-the-cash) says. Trades with equal returns keep the order they came in.
- **The finder has no close-time test for identical wording, and must not get one.** Two identically worded markets state the same deadline, so [the deadline rule](../known-gotchas/time-series-pairing.md#the-cumulative-deadline-rule-dr-67) already refuses them. A close-time test would refuse genuine pairs, whose closes differ by design.
- **`scanner.held_pair_kind` is the one reader of `scanner.closes_apart`.** It judges held markets, not new pairs ([held pairs that may be one question listed twice](../known-gotchas/time-series-pairing.md#held-pairs-that-may-be-one-question-listed-twice-dr-74-dr-79)).

## The live category and tag filter

The saved settings list categories and tags **not** to trade (`LiveSettings.exclude_categories`, `exclude_tags`; `None` excludes none). Everything else trades, including a category no backtest saw. `config.trade_filter` is the one definition. [The guide](../../guide/live-trading.md#excluded-categories-and-tags) explains it to a user, and [what-not-to-do.md](../what-not-to-do.md#decide-the-category-and-tag-filter-only-in-configtrade_filter_for) has the rules for changing it.

### How a pair or market is filed

- **By its literal series** (`historical.series_ticker`), looked up in Kalshi's series listing. Never by `scanner.event_series`, which treats every combo series as one.
- **`historical.series_labels` gives the category and the first tag:** "Uncategorised" when Kalshi gives no category, "General" when there is no tag. The backtest page files its trades by the same function.
- **A pair is filed by market A,** a market by its own series.

### How a run reads a tag tied to a category

- **A plain tag** ("Basketball") is excluded under every category. On 2026-09-25, 62 of Kalshi's 210 first tags sat under more than one.
- **A tied tag** ("Sports · Basketball", joined by `config.TAG_SCOPE_SEPARATOR`) is excluded in that category alone. It may name a category that is excluded too.
- **A dot with no space beside it** ("A·B") is an ordinary character of a plain tag.
- **Letter case never matters.** The backtest page lists two spellings of a tag as two boxes, but ticks and unticks them together.

### Names that are refused

`LiveSettings` refuses these, so a flag exits 2 and a saved file is refused:

- a category written as a tied tag (`--exclude-category "Sports · Basketball"`);
- a tied tag with a blank half, or with "any" as its tag;
- a name reading "any" or "none", which would look like "nothing excluded" in the log.

A name that is only misspelled is accepted. When no listed series and no pair of the run carries it, the run logs a WARNING that it excludes nothing. A tied tag gets the same WARNING when no one series has that category and that tag together. With no listing at all the check is not made.

### Flags for one run

- **`--exclude-category NAME` and `--exclude-tag NAME`** (repeatable) each replace the whole saved list. A saved exclusion not named again trades in that run. `--no-exclude-category` and `--no-exclude-tag` clear the list.
- **Retired flags exit 2 and name the replacement,** never read the old way: `--category`, `--any-category`, `--tag`, `--any-tag`. `--no-category` exits 2 and names both flags it could mean, `--no-exclude-category` and `--no-category-k`.

### Where the filter runs

1. **At the market fetch,** which leaves out a market that `main._market_exclusion` excludes, unless the run holds or has traded it.
2. **On the finder's list** (`main._filter_markets_by_category`), which takes out the ones the fetch kept. Neither leg of a pair can then be in an excluded category or tag.
3. **On the pairs found** (`main._filter_by_category`), before enrichment, so a dropped pair costs no order-book request.

It holds back add-ons like any other purchase, and never touches sales or trims.

- **Log lines:** the `Live settings:` line and the trade log's note name the filter (`exclude categories … | exclude tags …`). Each run with a filter logs `Category/tag filter (…): kept K of N candidate pairs`, with what was dropped by category and tag. A run that finds no pair names the filter in that line too, since the filter alone can empty the list.
- **`backtest.py` has no such flag.** It simulates everything once, and the page's Exclude menus show the part a filter would leave.

### When it fails closed

- **A series missing from the listing is left out while anything is excluded.** Its category would be a guess from its ticker, and it could trade through the exclusion of its real one. One WARNING counts such markets and names up to `config.CATEGORY_FILTER_MAX_NAMED_SERIES` (5) series.
- **With no listing at all and something excluded, the run buys nothing** and exits 0. The filter's WARNING is the only line that says why.
- **With nothing excluded** the filter changes nothing and logs nothing.

### Known limits of the filter

- The backtest page files a trade by market A alone. A trade whose later market is excluded counts there and does not trade live.
- The page offers only the tags its backtest saw. Excluding some of a category's tags leaves its unseen tags trading. Ticking every tag offered excludes the whole category.
- For a mix of several categories and tags, the page's own script works out the figures, not Python. `tests/test_dashboard.py::TestMixedSelection` holds the two equal, apart from a tie at a rounding edge. Where a scenario's per-tag figures cannot be relied on, the page refuses the mix with "Not available", and the build logs a WARNING that counts such scenarios.
- The defaults server checks a name's form only. A look-alike of a real category (a Cyrillic "о", say) excludes nothing and leaves the real one trading. The run's spelling WARNING is the only sign.
- A link to the Trading tab carries at most 400 names of each kind (`config.DEFAULTS_SERVER_MAX_FILTER_NAMES`) and 64 KiB in all.

## Kalshi's series listing

`historical.load_series_categories` reads the category and tags of every series. The same reply holds each series' [fee multiplier](code-rules.md#fee-multipliers).

- **With a client it fetches the listing every time,** with no age limit: every production run (dry runs too), backtest and Portfolio tab load. A saved copy would lack new series, and the filter would leave their pairs out. The cost is one read-only GET of about 21 MB, 0.2 to 0.8 seconds.
- **With `None` it reads the saved copy only,** however old (`backtest_cache/series_categories.json`): dev runs and the Data page. The sandbox key must never sign a request to the production host.
- **A fetch that fails after its retries** falls back to the saved copy, with a WARNING. A copy that cannot be read counts as none.
- **A copy that cannot be written** is a WARNING, and the run still uses the listing it fetched.
- **One read per run, before the market fetch (DR-79).** The filter, per-category k and the run's result file use that copy. The fee multipliers are read from the file the fetch has just saved. If that write failed they come from the older file, or read as the full fee when there is none. A run stopped at the $50 minimum reads no listing.
- **Known limit:** two processes saving the copy at the same moment can leave an unreadable file. A production run fetches again. A dev run with something excluded then buys nothing until one does.

## The live spread rule

`config.time_series_spread_refusal` is the one live definition, used by the finder, enrichment and the check before an order. It refuses a spread that fails any of these, in this order:

1. **Above zero.** B's YES must cost more than A's. Never use `abs(pB − pA)`: a dearer earlier contract leaves no gap between the deadlines to bet against, and admitting such a pair would be wrong.
2. **At or above the floor** (`config.live_time_series_floor`): the band's floor, or with tier floors on the larger of the band's floor and the tier's.
3. **At or below the band's ceiling.**

- **The values in force** come from the saved `spread_band` and `tier_floors`. The seed has a band of 0 to 0.5 with tier floors off, so any spread above zero and up to 50 cents passes.
- **`LiveSettings` refuses a band of `None`,** which the band helper would read as the backtest's default band.
- **The tiers:** at least 15 cents when the deadlines are up to 15 days apart, 30 cents for 16 to 31 days.
- **Over 31 days apart is never a pair,** tiers on or off (`config.MAX_DEADLINE_GAP_DAYS`). A longer gap leaves more room for the event to really happen in between, so more of the spread is fair price. The limit is 31 and not 30 because a month can have 31 days: with a deadline at the end of each month, 30 refused every pair of neighbours whose later month is that long.
- **Never bypass `config.min_price_diff_for_gap` with a flat threshold of your own.** The tiers-off rule is flat by design and still goes through it.
- **The days come only from `scanner.pair_gap_days`,** after a pair is formed. It returns the stated gap for two deadlines of one event (DR-73) and the gap between closes otherwise. Reading `scanner.deadline_gap_days` instead would give a same-event ladder the wrong tier.
- **The floor also sets the most the two legs may cost:** `pA + nB` at most `1 − floor` (`scanner._pair_max_sum`).
- **The ceiling is tested in the finder before the best pair of a question is chosen,** so a narrower pair can stand in for one that is too wide.
- **The finder's log:** `Time-series entry rule: …` on every run, and counts of the pairs refused at the floor and the ceiling when there are any.
- **No live module reads a toggle constant** ([the rule](../what-not-to-do.md#read-a-live-toggle-only-through-configlivesettings)).
- **The backtest's `_find_entry` has its own copy of the tests,** held to this rule by value in `tests/test_backtester.py::TestLiveBacktestSpreadParity`.

## Checks on the fresh order books

### In enrichment

`scanner._enrich_pair` prices each pair from its two books. It refuses any type but time-series first. The checks below keep Kelly's share under `1 − k` ([why](../known-gotchas/forecast.md#crossed-books-and-the-limit-on-kellys-share)), but not at a k of 0 or in model mode, where only the size cap limits it. They matter most with no size cap, when nothing else bounds the stake (TS-34).

- **No level is under the price-sum limit, none keeps an edge after the fee, or the budget or the book cannot give one contract:** the pair is dropped, with an INFO line ([how levels are cut](sizing.md#levels-with-no-edge-are-cut-first)).
- **The later book has no YES ask:** dropped. Never use the scan's older price in its place. With no ask there is no midpoint to forecast from. A stale price can make the spread look too small, and Kelly then stakes more than `1 − k`, up to the size cap.
- **Either book is crossed** (its YES ask below its own YES bid): dropped, B's book tested first.
- **The spread rule on fresh prices:** zero and the floor against the average price the YES leg pays, the ceiling against the best price.

The last three are each one WARNING with the reason. Many crossed-book WARNINGs on a healthy exchange mean stop and report, never loosen the check. Reading the later book's YES ask costs no extra request.

### Just before an order

`scanner.validate_pair_price` fetches both books again. It drops the trade, with one WARNING, when:

- the pair is not time-series, or a book cannot be read;
- no level is left under the price-sum limit, or none keeps an edge after the fee;
- the later book has no YES ask now, or the spread is above the ceiling;
- too few contracts can be reached at the order's limits ([TS-08](sizing.md#buy-only-what-the-order-can-reach-ts-08));
- an unwind could not buy the NO leg back within the loss cap ([DR-80](sizing.md#buy-only-what-an-unwind-could-buy-back-dr-80)).

It has no crossed-book check and no floor test beyond the price-sum limit. At a floor of 0 that limit is $1 and tests no edge, so the after-fee cut is the only edge check left. Do not remove it: a book one tick worse on a thin pair would otherwise fill at a loss in every outcome.

**Known limit:** a book that moves after this check can still fill within the one tick of slippage each leg allows. A pair whose edge is thinner than that then loses even when it "wins". With the tiers on, an edge of at least 15 cents absorbed it.

## Known residual of the live spread rule

The backtest can enter on a quote up to a day old where a live run would refuse.

- Live drops a pair whose later book has no YES ask at that moment. The backtest prices a Monday from each market's latest hourly candle at or before it, so it can buy on a quote that is no longer on the book.
- **What limits this:** the backtest's Kelly step skips a Monday when either market has neither traded nor moved its quote for over 24 hours (`config.BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS`). With `--no-stale-quote-check` nothing limits it.
- **`backtester._find_entry` itself checks neither a quote's age nor a crossed book.** The Kelly step checks both, and counts each on a line of its own (crossed books: DR-78). Such a Monday still counts as an entry in the k measurement.
- **Known and not fixed:** a quote less than 24 hours old that a live run would no longer find.

## Time-series legs and submission order

- **Which side each leg buys comes only from `scanner.leg_sides`** (`config.TIME_SERIES_LEG_SIDES`): YES on A, NO on B. `scanner.leg_prices` gives their prices, `(pA, nB)`, and `trader._ordered_legs` the two orders.
- **All three raise `ValueError` for any type but `"time_series"`,** a missing type included. A pair of an unknown type can then never be traded.
- **The NO leg is sent first and is the leg unwound.** It is B, the later contract. Rollback, the signs of position changes and the NO-leg mapping check all work on "the NO leg".
- **Never hardcode `market_a` as the NO leg.** Every order builder (`_build_no_order_v2`, `_build_yes_order_v2`, `_build_rollback_order_v2`) takes a `trader._Leg`, never a trade.
- **Names in logs and rows:** "A" and "B" always mean the markets, "NO leg" and "YES leg" the orders. The trader's log and dry-run lines list the NO leg first. The pairs table, the portfolio and the trade log list A then B, with the side beside each count.
- **Costs follow the market, not the side:** `TradeSpec.x` and `cost_with_fees_a` are A's, `y` and `cost_with_fees_b` are B's. `trader._required_cents_by_shard` pairs each with its market's shard, so swapping them would move collateral to the wrong shard.
- **`nA` (A's NO ask) is not a leg.** Pricing reads A's midpoint from the book. The trade log's "nA" column is for reporting.
- **The backtest pays each leg by the same sides** (`backtester._settlement_receipt`, `_leg_prices_for`). There are three outcomes. A=YES with B=NO is impossible and raises `ValueError` ([why](../known-gotchas/time-series-pairing.md#the-impossible-settlement-and-its-warning)).

## Skip if closing within

`LiveSettings.buy_min_days_to_close` (3, 7 or 14 days, or off) holds back a purchase when any market it would buy closes sooner than that. It never holds back a sale or a trim. The rules for changing it are in [what-not-to-do.md](../what-not-to-do.md#apply-skip-if-closing-within-only-to-purchases).

- **One test, `config.closes_far_enough`:** every close must be at least that many 24-hour days after the run's one moment (`looked_at`, taken as the market fetch returns). Exactly the minimum passes. A missing close, or one with no time zone, fails.
- **For new pairs,** `scanner.filter_markets_closing_far_enough` takes markets out of the finder's list. It logs `Skip if closing within D days: kept X of Y markets closing on or after <time> (Z with no readable close)`.
- **For add-ons,** `main._run_prod` takes out a held pair or lone leg with a held market that closes too soon, or that is missing from the run's list. It logs `Not adding to N held pair(s) and M lone leg(s) this run: …`. Nothing is read for them, and their markets stay blocked. A lone leg's new partner is judged by the first step.
- **Unreadable closes get a WARNING of their own** (`Left out N market(s) because their close time could not be read …`), so a Kalshi reply that stops sending close times shows in the run's result.
- **When it leaves nothing to buy,** the run ends as any run that finds no pair, and its `No qualifying pairs found` line names the rule.
- **`--max-horizon-days` at or below the setting** leaves nothing, or almost nothing, to buy. The run logs a WARNING and goes on, since stopping would also stop its sales and trims.
- **The backtest** applies the same test at each Monday, never to the recorded close ([backtest-entries.md](../known-gotchas/backtest-entries.md)).

## Markets a live run could never buy

With `config.LEAVE_OUT_UNBUYABLE_MARKETS` on, the market fetch leaves out what the finder would refuse anyway: a market with no usable YES ask, one closing too soon, or one in an excluded category or tag. No pair, price, size or order changes. The markets the run holds are always kept, and those it has traded when a trim or add-on reads the fills. The full account is in [kalshi-api-and-shards.md](../known-gotchas/kalshi-api-and-shards.md#markets-left-out-at-the-fetch), and the rule in [what-not-to-do.md](../what-not-to-do.md#leave-a-market-out-of-the-runs-list-only-through-scannernever_paired).
