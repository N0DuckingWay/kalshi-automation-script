# Known gotchas: Kalshi's API, exchange shards, balances and transfers

What Kalshi's API really sends, where that differs from its SDK, and the rules for reading markets, cash and history across the exchange's shards. Read it before you change a Kalshi read, the balance, or the transfers that move cash between shards.

## In this file

- [Read Kalshi's raw replies, never the SDK's models](#read-kalshis-raw-replies-never-the-sdks-models)
- [Every listing walk is bounded](#every-listing-walk-is-bounded)
- [The combo listing](#the-combo-listing)
- [Order book keys](#order-book-keys)
- [Exchange shards](#exchange-shards)
- [Exchange status flags](#exchange-status-flags)
- [Shard coverage is checked, never assumed](#shard-coverage-is-checked-never-assumed)
- [Order routing is per leg](#order-routing-is-per-leg)
- [The balance read](#the-balance-read)
- [Collateral transfers](#collateral-transfers)
- [Markets left out at the fetch](#markets-left-out-at-the-fetch)
- [Kalshi's live history is shrinking to 35 days](#kalshis-live-history-is-shrinking-to-35-days)
- [Archived fills](#archived-fills)

## Read Kalshi's raw replies, never the SDK's models

The pinned SDK's reply models require fields that Kalshi no longer sends, so a modeled call crashes on a live reply.

- **Never use a modeled call,** such as `client.get_events(...)`, `client.get_positions(...)` or `client.get_balance()`. Use the SDK's `*_without_preload_content` variants and parse the JSON. This holds for every call, balances included (BS-10).
- **Every raw call goes through `_http.fetch_json_page`:** the raw variants do not raise on a 4xx or 5xx reply, and this function does. Wrap reads in `_http.api_call_with_retry`. Orders and transfers are never retried.
- **V2 orders have no SDK method:** `trader` builds the body, and `_http.signed_request_json` signs and sends it once.
- **An events page holds at most 200 events** (`config.MARKET_PAGE_SIZE`). Kalshi answers HTTP 400 for more.

What Kalshi sends that the models do not expect:

| Reply | Difference |
|---|---|
| Markets | Prices only in `*_dollars` strings; the integer price fields are gone |
| Positions | The count is in the `position_fp` string; the integer fields are gone |
| Orders | The integer price and count fields are gone |
| Events | `category` can be null (seen 2026-08) |
| One event (`get_event`) | Embeds the broken market model, so use a raw GET |

## Every listing walk is bounded

- **Two bounds on every cursor loop in `scanner.py` (TS-05):** it remembers every cursor it has requested, so a list that cycles (A, B, A, B) stops. It also stops at `config.SCANNER_MAX_PAGES` (20,000 pages). A cursor stop logs a WARNING containing `cursor did not advance`.
- **Why:** the positions list is read before anything else, so an endless walk there means the run never scans at all.
- **Do not remove or merge the combo listing's own stop:** that walk also ends after 25 pages in a row with no active market (`config.MVE_MAX_EMPTY_PAGES`). It must count active markets, not markets: Kalshi's sandbox serves thousands of pages of closed ones.
- **The backtest's title lookup** reads at most 500 combo pages (`config.MVE_TITLE_LOOKUP_MAX_PAGES`).

## The combo listing

Combo markets (Kalshi calls them MVE, multivariate events) have a listing of their own, which grows without end. The bot does not read it (`config.INCLUDE_MVE_MARKETS` is off).

- **Why it is off:** on 2026-11-10 it took 36 minutes of a 37-minute run (5,475 pages, 639,261 combos), and none formed a pair.
- **How long 20,000 pages take:** about 2 hours 10 minutes at 2.6 pages a second (2026-11-09), and about 2 hours 30 minutes at the slowest pace measured, 2.25 pages a second (2026-11-06).
- **The scheduler's limit must stay above that:** `config.SCHEDULER_JOB_TIMEOUT_SECONDS` (4 hours) kills a scheduled run whatever it is doing, sending orders included. A run started by hand or from the dashboard has no limit.

## Order book keys

`scanner._fetch_orderbook` accepts two reply shapes, listed in `scanner._ORDERBOOK_SIDE_KEYS`.

| Container | Side keys | Unit |
|---|---|---|
| `orderbook_fp` (what production sends) | `yes_dollars`, `no_dollars` | Dollar strings |
| `orderbook` (the SDK's shape) | `yes_dollars`, `no_dollars` | Dollar strings |
| `orderbook` (older arrays) | `true`, `false` | Whole cents |

- **Never mix the shapes:** the container is chosen by which key is present, not by whether it is empty, and only its own side keys are read, both or neither. Two separate `or` lookups could read cents as dollars.
- **Cents are checked and converted first:** a price must be a whole cent from 1 to 99, and is divided by 100 before the shared parser sees it. A bad level is dropped with a WARNING. Unconverted cents would turn a full book into an empty one with no word in the log (BS-12).
- **Null or `{}` is an empty book,** with no warning (BS-28). A null or empty side has no bids.
- **Anything else fails closed:** a non-empty container that matches none of its key sets gives None, with a `Potential orderbook key mismatch` WARNING. An unknown container also gives None with a WARNING.
- **The `orderbook` rows are a defence only (BS-03):** Kalshi removed its integer price fields on 2026-03-12, so production should never send the cents shape. A healthy production run logs no mismatch.

## Exchange shards

Kalshi splits its exchange into shards, numbered by `exchange_index`. Each has its own markets, order books and part of the account's cash.

- **Market data covers every shard:** each market comes tagged with its shard. The fetch keeps them all and stores the tag (`scanner._shard_index`). A missing or unreadable tag reads as shard 0 (`config.DEFAULT_EXCHANGE_INDEX`), so an old or sandbox reply never empties the list.
- **Only a shard Kalshi reports as not trading is dropped.** Never add another shard filter at the fetch: a bot that read only shard 0 would miss most of the exchange.
- **The finder's own fallback fetch passes the inactive shards too (TS-27).** Nothing reaches that fallback today.
- **What has moved:** combos to shard 1 on 2026-08-17; crypto to shard 2, and tennis and baseball to shard 3, on 2026-08-24.
- **Log lines:** `Ingested markets by shard: {...}` appears on every fetch and is the only sign of which shards a run saw. `Skipped N markets on trading-inactive exchange shards [...]` appears only when some were skipped.
- **The backtest stores the shard and never filters by it.** All its historical markets were on shard 0, so a filter would change results for no gain.

## Exchange status flags

`scanner.fetch_shard_statuses` reads each shard's flags from `GET /exchange/status`. If the reply or its shard list cannot be read, it returns None and the run goes on as if there were one shard.

- **`trading_active` has three values:** true, false and unknown (None). Only false drops a shard. A missing flag means unknown, never halted (TS-04); read as false, one renamed field would empty the whole market list.
- **Test it with `is False` or `is not False`,** never by truthiness. One leftover truthiness test brings the bug back.
- **A flag sent as text keeps its meaning (TS-04b):** in Python the text `"false"` counts as true, so `scanner._status_flag` reads the known spellings (`config.EXCHANGE_FLAG_TRUE_TOKENS`, `config.EXCHANGE_FLAG_FALSE_TOKENS`, `config.EXCHANGE_FLAG_NULL_TOKENS`). A halted shard must not read as open.
- **An unrecognised value:** one that is empty or zero reads as false; anything else reads as unknown. Do not simplify this to "anything that is not a boolean is unknown": that would bring back a halted shard.
- **The other two flags fail closed:** `exchange_active` and `intra_exchange_transfers_active` are true only when Kalshi clearly says so. A wrong true would send a transfer to a shard whose transfers are off.
- **Two WARNINGs, silent at zero:** one counts shards with no `trading_active` flag. The other names each flag that was not a boolean, with its value cut to 80 characters (`config.EXCHANGE_FLAG_DRIFT_REPR_MAX_CHARS`), so one odd value cannot flood the log (TS-02).

## Shard coverage is checked, never assumed

After the fetch, `scanner.check_shard_coverage` compares the shards Kalshi lists with the shards the run read, and `main._log_shard_coverage` logs the result.

| Finding | Level |
|---|---|
| A trading shard gave no markets, and holds cash | CRITICAL |
| A trading shard gave no markets, and holds no cash | WARNING |
| Markets came from a shard Kalshi does not list | CRITICAL |
| Cash is on a shard Kalshi does not list | WARNING |

- **It never stops a run.** Trading goes on with what was read.
- **A run that saw nothing exits 30** (`config.EXIT_NO_TRADEABLE_SHARDS`): every listed shard is halted, or no market was read. `main._blind_run_reason` decides it, so such a run never claims a clean scan (TS-01).
- **It counts markets read, before anything is left out.**
- **A halted shard is not flagged,** since the fetch already warned. A shard whose flag is unknown is still checked.
- **With no status to compare,** it logs that coverage is not assessable.
- **The combo shard is left out while combos are not read:** `scanner.unread_combo_shards` finds it by its description, `config.COMBO_SHARD_DESCRIPTION` ("Combos"), and one INFO line says `Shard N (Combos) not read`. A halt on that shard is still reported. Its cash still counts and can still be moved. If Kalshi renames it, the empty-shard finding comes back rather than hiding a gap.
- **The caller passes only shards with cash above zero.** The function cannot tell a zero balance from a funded shard.

## Order routing is per leg

- **Each order names its own market's shard** in `exchange_index`: the NO leg and its unwind use the NO leg's market, and the YES leg uses its own. A pair's legs can sit on different shards.
- **Never send `-1` (automatic routing):** with an explicit shard, Kalshi refuses the order loudly if the bot has the shard wrong. It also charges only that shard's rate limit, where automatic routing charges every shard's but shard 0.
- **The "Shards" column** of the pairs table (`a/b`) shows where each leg goes.

## The balance read

`auth.read_account_balance` is the one balance read. It returns each shard's cash in cents and Kalshi's value of the open positions. `auth.verify_auth` is the same read, returning only the cash.

- **There is no single-number version, on purpose.** One number would hide cash on other shards. Purchases spend the sum of all shards; the coverage check and the transfers need the split.
- **Same name, two units:** inside a `balance_breakdown` entry, `balance` is a dollar string (such as `"1.1407"`). At the top level, `balance` is whole cents (such as `114`). Never pass the top-level one through `auth._dollar_str_to_cents`.
- **What it reads, in order:** every readable breakdown entry; if there is none, the top-level `balance_dollars` (with a WARNING when a breakdown was sent but unreadable); then the top-level `balance`, which is the sandbox's shape. The last two are credited to shard 0.
- **Choose a field by whether it is present, never with `or` (TS-16):** a real 0 would be skipped for an older field, and an empty shard would read as funded.
- **Round down, with `Decimal`:** the bot must never think it holds part of a cent it cannot spend.
- **Two entries for one shard:** the last wins, with a WARNING. The earlier one counts as left out (below), so the run trims nothing.
- **If nothing can be read, it raises `ValueError`** and the run stops. Trading on an unknown balance is worse.
- **An entry that cannot be read is skipped and named** in `AccountBalance.cash_left_out`. Purchases only get smaller, but the run then trims nothing: a trim grows as the account's value shrinks, so missing cash would make it sell too much.

## Collateral transfers

An order is paid only from its own market's shard, while a run spends the cash of all shards together. So `trader.ensure_shard_collateral` moves cash to the shards the chosen trades need, after the final price check and before any order.

### Rules for a transfer

- **The amount is in centicents,** hundredths of a cent, and nothing else in the code uses that unit. Convert only with `trader._cents_to_centicents`. A missing factor moves 1% of the money; a doubled one moves 100 times too much.
- **Never send a transfer twice.** Kalshi does not recognise a repeat, so a second one moves the money again. A failed one is logged and dropped.
- **Accepted is not arrived:** a 2xx reply only means Kalshi took the request. `trader._await_transfer_settlement` reads the balances every 2 seconds for up to 30 seconds (`config.TRANSFER_POLL_INTERVAL_SECONDS`, `config.TRANSFER_SETTLE_TIMEOUT_SECONDS`). Its reads are single-shot (`auth.read_shard_balances`), since a retried read could outlast the wait. A failed read never counts as arrival.
- **It waits only for shards that an accepted transfer is headed to,** so a shard nothing could fund does not use up the wait.
- **Each leg's cost is rounded up to the cent** with `config.leg_cash_cents`, the same rounding the trade selection uses. A shard even part of a cent short gets the order refused.
- **A dry run logs the plan and sends nothing.** With no shard short, nothing is sent either. That test looks at the shortfalls, not at an empty plan, which could also mean that no cash can be moved.

### When a transfer goes wrong

It never stops the run. Trades with either leg on a shard still short are dropped, because a funded NO leg with an unpaid YES leg is an unhedged half pair. The rest go ahead.

- **Transfers are off on either shard, or Kalshi does not list one of them:** a WARNING asks you to move the cash by hand in the Kalshi UI. If the status could not be read at all, transfers are still tried.
- **The request failed:** an ERROR, and no second try.
- **A 2xx reply that cannot be read as JSON (TS-17), or is not a JSON object (DR-05):** the money has moved, so a CRITICAL says MONEY IS IN FLIGHT and the bot still waits for it. Reporting a failure would skip the wait and hide it.
- **Accepted, but the cash was not seen to arrive:** a CRITICAL names the transfer IDs. What decides is whether the shard's balance reached what the accepted transfers could deliver, never the fact that a transfer was accepted (DR-65).
- **The cash arrived and the shard is still short:** a WARNING names the shortfall and claims no cause, since the code knows none. Do not fold this into "short and not in flight": a transfer that was never sent would then be reported as settled.
- **A person must check (SW-19):** a transfer not seen to arrive, or accepted with no ID, is listed in one ERROR. The closing line adds `Collateral transfers that need a person to check: N`, and the run exits 20 unless a later error stops it first.

### Known limits of transfers

- **A request that timed out, or got a 502 or 504,** is logged as failed and not listed for a person, though it may have reached Kalshi.
- **If Kalshi renamed `transfer_id`,** every run that moves cash would exit 20.
- **The wait keeps only its last balance read,** so reads that keep failing name every awaited shard, one that was already seen to be paid included.
- **An unrelated credit** to the same shard during the wait can hide a stuck transfer.

### Which readers check for a reply that is not an object

- **Only two places treat such a 2xx reply as "it may have happened":** `trader._execute_transfer` (DR-05), and the probe's order readers (`v2_probe._non_object_body_fail`, DR-58). Do not add the check to other readers.
- **Read-only readers stay loud:** they have moved no money, so an error is right.
- **The live order reader stays loud too:** `trader._submit_order_v2` must raise, because the error leads to [the position check](orders-and-v2.md#unclear-orders-are-judged-by-the-position-change), which is stronger evidence. The probe has nothing above it to do that.
- **`scanner._fetch_held_market` checks its reply for another reason (DR-76):** a bad one is a failed read, and the run then buys no time-series pair.
- **`_http._check_and_parse` must keep raising on an empty 2xx reply.** An empty object would read as "the account holds nothing", or as the end of a list.

## Markets left out at the fetch

With `config.LEAVE_OUT_UNBUYABLE_MARKETS` on, a live run does not keep markets it could never buy, which saves memory. On 2026-12-01 a run read 154,940 markets and peaked at about 575 MiB; 23,980 had no usable YES ask and 43,699 closed within the saved 7 days.

- **What is left out** (`scanner.never_paired`): a market whose YES ask is not from 1 to 99 cents, or that closes too soon for "Skip if closing within". Also one whose series is in an excluded category or tag, or is missing from Kalshi's series list while anything is excluded.
- **A market with no close time, or one without a time zone,** is never left out for its price or close. Two later WARNINGs count such markets and must still see them. The category test applies whatever the close.
- **What is always kept** (`main._markets_always_kept`): every market the account holds, and, when a trim or add-on reads the account's fills, every market in those fills. A lone leg's wait after its last trade can depend on a market no longer held.
- **Everything is kept, with an INFO line,** when the positions list was cut short, when the fills could not be read, or when the run's model reads the prices of later deadlines (`main._needs_every_market`). Such a run uses the full memory.
- **It changes no pair:** the filters after the fetch would drop the same markets. Guards: `tests/test_scanner.py::TestLeavingOutUnpairableMarketsChangesNoPair` and `::TestLeavingOutMarketsClosingTooSoonChangesNoPair`.
- **The spread band is not used,** since any price from 1 to 99 cents can be one leg of a pair inside any band.
- **The coverage and blind-run checks use the counts of markets read** (`ingest_out`), never of markets kept. Otherwise a shard whose markets were all left out would look like a gap.
- **Log lines:** `Markets no pair could use: N of M read (left out)` and `Fetched M open markets, kept K`.
- **`depth_model` keeps every market:** leaving out is off unless the caller asks for it.

## Kalshi's live history is shrinking to 35 days

- **What Kalshi announced (2026-12-17):** the live window for settled markets, trades, fills and settled positions shortens step by step from 60 to 35 days. It measured 40 days on 2026-12-27.
- **Older records are only on the `/historical/` paths.** `GET /historical/cutoff` gives the split times: settled markets by when they settled, fills by when they filled. A live lookup of an older settled market answers HTTP 404.
- **What it affects:** the search for a lone leg's paid-out partner (`seller._find_partner`) looks up settled markets. One candidate it cannot read stops the whole search, and the leg is neither sold nor trimmed.
- **So the search looks back 33 days** (`config.SALE_PARTNER_MAX_AGE_DAYS`): a pair's deadlines are at most 31 whole days apart, so 33 covers every partner that ran to its deadline. Keep it below 35, and add no archive lookup to this search.
- **Known limit:** a market can trade on past its stated deadline. Its partner can then be too old in its last days, and the lone leg is neither sold nor trimmed (4 of 2,144 past pairs).
- **Not affected:** hourly candles of a market that is still open. On 2026-12-27 the live path served them at more than 60 days old, and the archive path answered 404 for one such market.

## Archived fills

The minimum price move is measured from a pair's last trade. When that fill has left the live list (`GET /portfolio/fills`), `scanner.add_archived_fills` reads Kalshi's archive (`GET /historical/fills`).

- **When:** only with a minimum price move set, a live list that was read and is not empty, and a held market missing from it.
- **The endpoint:** the same records as the live list, up to 1,000 a page, signed, at 10 rate-limit tokens a request. The order of its records is not documented, so do not rely on it.
- **Read the live list first, then the archive:** Kalshi copies a fill to the archive before it removes it from the live list, so nothing is missed. Each market keeps its newer time. The oldest time recorded stays the live list's.
- **Read the whole archive, not only the held markets:** a lone leg's last trade may be on a market no longer held, and an older fill would give a wrong starting price.
- **An archived fill counts only when every held market of the position has a fill in one of the lists** (`seller._last_fill`). A market with none could hold a later trade, so the position is left alone.
- **An archive that cannot be read whole is not used at all,** with a WARNING. A held pair with no live fill is then neither trimmed nor added to.
- **The price at that fill comes from hourly candles,** never from the fill, as in the backtest.
- **Known limit:** if the account has not traded for as long as the live list reaches, that list is empty, and nothing is trimmed or added to.
