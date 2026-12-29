# Known gotchas: orders, unwinds and the V2 order path

How real orders, unwinds and sales behave on Kalshi, and the rules that keep a half-filled pair from being misread. Read it before you change `trader.py`, `v2_probe.py` or anything that builds, sends or judges an order.

## In this file

- [Words used here](#words-used-here)
- [Unclear orders are judged by the position change](#unclear-orders-are-judged-by-the-position-change)
- [Reading a lagging position again](#reading-a-lagging-position-again)
- [A pair is never sent while a starting position is unknown](#a-pair-is-never-sent-while-a-starting-position-is-unknown)
- [Connections, time limits and re-sends](#connections-time-limits-and-re-sends)
- [Trade statuses](#trade-statuses)
- [The price cap on buy orders](#the-price-cap-on-buy-orders)
- [Tick grids](#tick-grids)
- [Order-book levels and market eligibility use different price bounds](#order-book-levels-and-market-eligibility-use-different-price-bounds)
- [Unwinding a half-filled pair](#unwinding-a-half-filled-pair)
- [V2 order semantics](#v2-order-semantics)
- [The NO-leg mapping check](#the-no-leg-mapping-check)
- [Fill classification](#fill-classification)
- [The V2 probe](#the-v2-probe)
- [The retired order path](#the-retired-order-path)
- [Fees at small counts](#fees-at-small-counts)
- [`max_contracts = 0` means not enriched](#max_contracts--0-means-not-enriched)

## Words used here

- **V2:** Kalshi's current order system, `POST /trade-api/v2/portfolio/events/orders` (`config.V2_ORDER_PATH`). Every order is a limit order on a market's one YES book, sent as a `bid` (buy YES) or an `ask` (sell YES).
- **NO leg and YES leg:** the two orders of a pair, in the order `trader._ordered_legs` gives. The NO leg goes first, on `market_b`, the later contract. The YES leg follows, on `market_a`.
- **Fill-or-kill:** the order fills in full at once or not at all. **Immediate-or-cancel:** it fills what it can at once and the exchange cancels the rest.
- **Unwind (or rollback):** buying the NO leg back when the pair cannot be completed.
- **Unhedged:** the NO leg is filled and the YES leg is not, so the account holds half a pair.
- **Reduce-only:** the exchange lets the order close a position but never open or enlarge one.
- **Pacer place:** a turn on `trader._ORDER_WRITE_PACER`, which spaces out writes to Kalshi. Each order takes one; a position read takes none.

## Unclear orders are judged by the position change

An error from an order does not prove the order was refused: a timeout or a dropped connection can come after the fill. The account's position is then the only evidence.

- **Judge the change, never the holding:** `trader._execute_one` reads both markets' positions before it sends anything. After an unclear order it reads that market again and compares the change (`trader._fill_delta`) with what the order would do: minus the NO leg's count, or plus the YES leg's count.
- **Why not the holding:** the account may already hold contracts there from an earlier run or a trade by hand. A test on the holding marks an unfilled YES leg `executed` and leaves the NO leg unhedged, or makes an unfilled NO leg sell an unrelated position. Never bring back a bare `held == 0` or `if held:`.
- **Compare with a tolerance:** use `trader._DELTA_EPS` (0.000001 contracts). Fills are whole contracts, but the position count (`position_fp`) arrives as a string and is read as a float.
- **A change nobody can explain:** the pair ends `manual_review` and nothing more is sent.

## Reading a lagging position again

Kalshi's positions list can trail a fill (a lag of about 1 second was seen live on 2026-09-28), so an unchanged first reading does not prove that nothing filled.

- **What a too-early answer costs:** on the YES leg, the bot would sell the hedge of a YES leg that did fill, leave that leg naked and report `rolled_back` (DR-63). On the NO leg, it would report `failed` and exit 0 with a full-size unhedged NO position open (DR-64).
- **The schedule:** the reading is taken again after pauses of 1, 2 and 4 seconds (`config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS`), stopping at the first reading that moved or failed. One loop, `trader._reread_position`, with one stopping rule, `trader._position_unsettled`, serves both unclear legs and the NO-leg mapping check, and `v2_probe` uses the same loop (SW-12).
- **The last reading decides:** unchanged means unfilled (the NO path ends `failed`; the YES path unwinds the NO leg). Any move the order cannot explain is `manual_review`.
- **Moved by exactly the order's count means filled:** a YES leg found filled this way completes the pair (`executed`). A NO leg found filled this way is unwound at once, and its YES leg is never sent.
- **When the last re-read failed, or was not a finite number:** the latest re-read that was a finite number decides, only if it was unchanged and taken after a pause, never the first reading (`trader._unclear_leg_reading`). A WARNING says so, and the pair's error text adds, for example, `; judged on the re-read 3s after the first reading (the last re-read failed)`. With no such re-read the pair is `manual_review` and nothing is sent.
- **The mapping check differs:** `trader._confirm_v2_no_mapping` judges its last reading only. A failed or non-finite last re-read is its "unknown" outcome.
- **A failed read is never read again:** not after a first read that failed, and not after a re-read that failed.
- **Readings that are not numbers (SW-06):** the listing can send a count such as `"nan"` or an infinity. `trader._read_position` logs a WARNING, and the reading is treated like an unchanged one: read again, never taken as a rollback or a disproof. NaN makes every comparison false, so tested directly it would fall through to the unwind and sell a live hedge. If the last re-read is still not a number, the rule for a failed last re-read applies. The sale path (`trader._sell_leg`) counts such a reading as unknown at once.
- **The NO leg's re-reads are single-shot; the YES leg's are retried** (the first read after the error is retried on both): the NO leg uses `trader._position_count_once`, because it may be filled and unhedged and a retried read can wait about 62 seconds. The YES leg uses the retried `trader._position_count`, since a failed read there costs more than the wait (next point).
- **Why the YES leg's later re-reads stay retried too (decided 2026-12-28):** if the first re-read failed, the pair would be `manual_review`, with the NO leg open until a person acts. If a later one failed, an unchanged re-read taken as little as 1 second after the first reading would decide, and Kalshi's positions list has been seen about 1 second behind: the bot could sell the hedge of a YES leg that did fill and report `rolled_back`. Single-shot re-reads would cut the longest wait below from about 4 minutes to about 69 seconds, or from about 52 minutes to about 19 when replies stall, but not in one long outage: they start only once the first read, retried as well, has worked. The unwind is never sent again after an error, so one sent while Kalshi is failing would probably fail too. The live log from 2026-12-11 to 2026-12-28 has 37 completed pairs, no unclear leg and no failed position read.
- **Keep every such read outside the `except` block:** inside it, Python attaches the order's network error to any new error, and the retry would then mistake a fatal lookup error for a passing network fault and wait about 62 seconds.
- **What the wait costs on the NO path:** when reads fail at once, about 69 seconds at most: 62 for the first, retried read and 7 of pauses. When replies stall, about 19 minutes at most: about 13 for the first, retried read, 7 seconds of pauses, and about 2 for each of three single-shot reads. The NO leg may be unhedged all that time.
- **What the wait costs on the YES path:** each retried re-read can add about 62 seconds of pauses, so the unwind can start about 4 minutes after the YES leg's error. When replies stall, it is about 52 minutes at most: four retried reads of about 13 minutes each, and the pauses.
- **Where those figures come from:** a stalled read waits 60 seconds and is re-sent once (`config.KALSHI_REQUEST_TIMEOUT_SECONDS`, `config.KALSHI_GET_RESENDS`), so 2 minutes. A retried read makes 6 such tries (`_http._MAX_ATTEMPTS`) with 62 seconds of pauses, so 13 minutes. Time spent connecting comes on top.
- **Guards:** `tests/test_trader.py::TestUnclearLegsReReadOnTheLiveSchedule` and `::TestAReadingThatIsNotANumber`.

## A pair is never sent while a starting position is unknown

With no starting position, a NO leg whose reply is lost could never be judged (SW-13).

- **The rule:** if either starting position cannot be read after its retries, or does not read as a finite number (`trader._position_unread`), the pair ends `failed` with nothing sent and no pacer place taken. The NO leg's market is read first; if it is unread, the YES leg's market is not read at all.
- **Odd reply shapes count as unread:** a count sent as JSON true or false, or a ticker listed on more than one row.
- **It comes before the add-on check** (`trader._add_on_mismatch`), so an add-on with an unread position gets these words too.
- **The log line:** `Not sending '<title>' (A=<A> B=<B>): the position on <ticker> could not be read before the pair. Nothing was sent.` The error is `not sent: the position on <ticker> could not be read before the pair; nothing submitted`.
- **The exit code stays 0** when that is all that went wrong. The result records that nothing was sent, so the dashboard's attention warning is neither raised nor cleared by it. Only a later clean run (exit 0 or 40) with at least one pair or sale that sent an order clears that warning (`defaults_server._result_verdict`).
- **Known limit:** refused pairs use up the [one-at-a-time phase's](#pairs-run-one-at-a-time-until-the-mapping-is-settled) time, about 62 seconds each in a network outage. The remaining pairs can then start together with the NO-leg mapping unchecked, which does harm only if the mapping is wrong.

## Connections, time limits and re-sends

`auth.build_client` sets how the connection library under Kalshi's SDK (urllib3) reconnects, waits and re-sends. Its defaults are unsafe for orders.

### An order is never sent twice by the connection library (SW-01)

- **Reconnecting is safe:** the library tries a new connection up to 3 times (`config.KALSHI_CONNECT_RETRIES`) when it could not open one. That covers a refused connection, a failed name lookup (DNS), a connect timeout and a failed TLS handshake (the encryption setup). No byte of the request has gone out by then.
- **Only a GET is re-sent:** once, at once, after a dropped connection or a read timeout (`config.KALSHI_GET_RESENDS`). A POST (an order, sale, unwind or transfer) that raised went out at most once, and the position change judges that one order.
- **Why it matters:** whether Kalshi refuses a repeated `client_order_id` is not known, so a re-sent order could fill twice.
- **Keep `other=0`:** urllib3 retries its "other" errors without looking at the method, so any higher value would re-send orders too.
- **What this gives up:** a TLS error inside a reply is never re-sent, even for a GET. A single-shot NO-leg read that hits one is unknown, so the pair can end `manual_review` with the NO leg possibly unhedged. A transfer's settlement poll loses one poll interval.
- **Redirects and Retry-After:** a redirect reply (3xx) raises `ApiException` instead of being followed. The library does not wait out a 429's or 503's Retry-After header; `_http.api_call_with_retry` does its own waiting, and a single-shot read gets no retry of a 429 at all.
- **Guard:** `tests/test_auth.py::TestClientSendsEachRequestOnce`.

### Every request has a time limit (SW-02)

- **The limits:** `config.KALSHI_REQUEST_TIMEOUT_SECONDS` is 10 seconds to connect and 60 seconds for each wait for the reply. `auth._limit_request_time` applies it to every request whose caller set no limit of its own (the live dashboard sets one, `LIVE_KALSHI_TIMEOUT_SECONDS`).
- **Why:** the SDK's default waits forever. A connection that dies after the NO leg filled would hold that leg unhedged, and the live-run lock with it, for up to 4 awake hours in a scheduled run and with no end in one started by hand or from the Trading tab.
- **It is not a limit on the whole reply:** the 60 seconds is the longest wait between two pieces, so a reply that keeps arriving slowly has no overall limit. The name lookup has no limit either.
- **A stalled read:** one try gives up after about 1 to 2 minutes, and a read retried through six stalled tries takes about 13 minutes. A reply that stalls part way through its body raises after 60 seconds with no re-send.
- **A buy leg that times out** has an unknown outcome. The position change judges it, and it is never sent again.
- **An unwind that times out** has no reply, so no follow-up is sent and the pair ends `rollback_failed`.
- **Giving up resets the connection:** `auth.build_client` sets the socket option SO_LINGER to 0 seconds. Without it, the computer could still deliver the rest of an abandoned order after the bot had judged it. With it, the request is either already at Kalshi or never arrives.
- **Known limit, a late fill:** Kalshi could still fill a timed-out order after the last re-read. A NO leg would then end `failed` with a NO position open, or a YES leg `rolled_back` with a naked YES. That needs Kalshi to hold an order for over 60 seconds; the 290 live orders checked were all answered within 2 seconds. Six 504 replies to reads on 2026-10-04 suggest that Kalshi's gateway gives up in under 60 seconds, but do not prove it. Any 504 reply or dropped connection carries the same risk.
- **Known limit, long waits while unhedged:** reads in that window are bounded but can be long: about 2 minutes for a single-shot read and about 13 minutes or more for a retried one.

### Reads that are tried again (SW-14)

- **Failed connections:** `_http.api_call_with_retry` treats any connection that could not be opened, a failed DNS lookup included, as a passing failure. It makes up to 6 tries with 62 seconds of pauses in all, so it helps with an outage of under about a minute.
- **An expired signature:** Kalshi answers HTTP 401 with the code `header_timestamp_expired` when a request's signed time is too old, for example after the Mac slept in the middle of a read. The wrapper signs again and retries once per call (`config.KALSHI_EXPIRED_SIGNATURE_RETRIES`). A second expiry is raised and most often means a wrong clock. Any other 401 is never retried. How old a signed time Kalshi accepts is not recorded.
- **Not covered:** the single-shot reads (`trader._position_count_once`, `auth.read_shard_balances`), and the Treasury rate read's own DNS failure (`treasury._get_json`).
- **Reconnects reuse the first signature:** an order whose connections take long could be refused as expired. That is safe, since nothing fills and the position check follows.
- **During an outage:** retried reads hold back the pairs of the one-at-a-time phase for up to its budget. When the outage clears, the rest go out on prices checked before it. A read whose connections keep timing out takes at least about 5 minutes to fail. A pair whose starting positions could not be read is not sent.

### A sleeping Mac pauses a run

- **What sleep does:** the run stops for as long as the Mac sleeps. The scheduler's 4-hour limit (`config.SCHEDULER_JOB_TIMEOUT_SECONDS`) counts only awake time: a job on 2026-12-14 ran 4 hours 33 minutes by the clock and was not killed. The request time limits are assumed to stop during sleep too (not checked).
- **What a run does about it:** a real-money run starts `/usr/bin/caffeinate -i` for its own process (`main._keep_mac_awake`, `config.KEEP_AWAKE_COMMAND`) as soon as it holds the live-run lock, so the Mac does not idle to sleep between a pair's two orders. One WARNING says so if it cannot start or has already exited by the run's end. The run goes on either way.
- **What it cannot stop:** sleep from a closed lid, the Apple menu or a low battery, and anything during a dark wake (a brief wake macOS makes for background work with the screen off).
- **Side effect:** a run that hangs or is paused (Ctrl-Z) keeps the Mac awake, and keeps the live-run lock, until it ends.

## Trade statuses

`TradeResult.status` is one of six words. `trader._execute_one` sets it for a real order.

| Status | Meaning |
|---|---|
| `executed` | Both legs filled, or the YES leg errored and the position moved by exactly its count |
| `simulated` | A dry run; nothing was sent |
| `failed` | The NO leg is confirmed unfilled, or nothing was sent; nothing to unwind |
| `rolled_back` | The YES leg is confirmed unfilled, or was never sent because the NO order errored but had filled; this pair's NO contracts were all bought back |
| `rollback_failed` | The unwinds left some or all of this pair's NO contracts open |
| `manual_review` | The outcome could not be tied to this order; a person must check the account |

- **`failed` with nothing sent** has one of three error texts: `NO leg not sent: V2 NO-leg mapping disproven earlier in this run; nothing submitted`, the unread-position text [above](#a-pair-is-never-sent-while-a-starting-position-is-unknown), or, for an add-on, `not sent: this does not match the held pair it adds to (<reason>); nothing submitted`.
- **`rolled_back` leaves older contracts alone:** anything the account held on that market before the pair stays as it was.
- **`rollback_failed` says what is open:** `; two unwinds closed <closed> of <N> NO contracts; <open> of <N> NO contracts still open`; or `; up to <rest> of <N> NO contracts still open` when the follow-up's reply does not say; or `; <open> of <N> NO contracts still open` after a fractional first fill. When the first unwind's count is unknown, the CRITICAL says "up to N". Every such CRITICAL says to check the account.
- **What gives `manual_review`:** a leg errored and its position could not be read after it, or moved by an amount the order cannot explain; the NO-leg mapping was disproven; a NO leg filled after an earlier disproof; or the pair's worker crashed.
- **`manual_review` sends nothing. Never turn it into an automatic rollback.** On the YES leg an unwind could reverse a real fill. On the NO leg it could close a holding this order does not own. After a disproven mapping the unwind rests on the same wrong mapping.
- **Sales have their own words:** `reporter.SaleResult.status` is `sold`, `partly_sold`, `not_sold`, `unbalanced`, `manual_review` or `simulated`, and never goes on a `TradeResult`. The trade log shows them as `sold`, `partly sold`, `not sold`, `unbalanced`, `check` and `simulated`. See live selling in [the selling notes](../key-patterns/selling-and-rebalancing.md).
- **The trade log's Notes cell** starts with `[<pair_type>: <SIDE_A> A / <SIDE_B> B[ nB=…] fees=$x.xx[ adds to N held]] `, so a row reads on its own. The last part appears only on an add-on.

## The price cap on buy orders

V2 has no market order, so a buy leg is a fill-or-kill limit order and **its limit price is the price protection**. Every buy leg, and any new code that builds one, must carry this cap.

- **The formula** (`scanner.v2_limit_price`, which `trader` calls `_v2_limit_price`): the scanned price, rounded to 6 decimals, then up onto the market's tick grid, plus `config.BUY_SLIPPAGE_TICKS` (1) ticks. The NO leg sends 1 minus that cap as an ask.
- **Keep the 6-decimal rounding, which removes float noise from a scanned price (TS-03):** a scanned ask is 1 minus a bid, and 20 of the 99 whole-cent results land a hair above the exact cent (1.0 − 0.43 gives 0.5700000000000001). Without the rounding they would step up a whole extra tick and double the allowance.
- **The final price is rounded up again** onto the grid of the price band it lands in, because the extra tick, or the 1-minus step, can move it into a coarser band. It is then kept one tick inside 0 and 1 on the market's own grid.
- **Rounding is up, never down:** a cap below the scanned price could never fill.
- **Known limit:** when the final price lands in a coarser band, rounding up can loosen the cap by up to one of that band's ticks. On a `tapered_deci_cent` market a scanned 0.10 is sent as 0.11 where 0.101 was meant. For a NO leg the same rounding tightens the cap instead, since it raises the ask.

## Tick grids

Kalshi's markets do not share one price grid. Each market payload names its grid in `price_level_structure` and lists its bands in `price_ranges`, an array of `{"start", "end", "step"}` in dollar strings.

| `price_level_structure` | Tick size |
|---|---|
| `linear_cent` | $0.01 |
| `deci_cent` | $0.001 |
| `tapered_deci_cent` | Several bands, finer near 0 and 1 |
| `center_deci_edge_centi_cent` | $0.0001 below $0.01 and above $0.99, $0.001 between (all combo markets since 2026-08-17) |

- **On a band edge the finest tick wins (TS-10):** a price exactly on an edge belongs to two bands, and `scanner.tick_size_for_price` returns the finer tick. The coarser one can be 10 times larger, which would loosen a buy cap.
- **The fallback is $0.01** (`config.DEFAULT_TICK_SIZE_DOLLARS`): silently for `linear_cent` or missing bands, and with a WARNING when no usable band covers the price. It is safe because the grids nest: a whole-cent price is valid on every finer grid. The reverse is not true, which is why the buy cap is rounded a second time.
- **Bad band data fails soft:** `scanner._parse_price_ranges` skips a malformed band and gives None when none is readable.
- **The backtest cache** stores both fields as Kalshi sent them. Older records lack them, so read them with `.get()`.
- **Whole contracts only:** V2 accepts fractional counts, but the bot does not size in them.

## Order-book levels and market eligibility use different price bounds

- **Two price bounds that must stay apart (TS-14):** a book level is kept from $0.0001 to $0.9999 (`config.MIN_ACTIVE_PRICE_DOLLARS`, `config.MAX_ACTIVE_PRICE_DOLLARS`). A market is looked at only when its YES ask is from $0.01 to $0.99 (`scanner._MIN_ACTIVE_PRICE`, `scanner._MAX_ACTIVE_PRICE`).
- **Never make them one bound:** the narrow one on levels would throw away real depth on markets with ticks under a cent. The wide one on markets would admit near-settled markets and turn a $0.9999 quote into a $0.0001 hedge leg. The backtest's copies of the market bound stay in step with the live one.
- **Widening the market bound is the owner's decision,** and is on hold.
- **Dropped levels are counted:** one WARNING per book names the market and the count, and nothing is logged at zero. A silent drop would look like a thin book.
- **A level's quantity must be a positive finite number (SW-18):** two infinite levels, one on each leg, would make the pricing walk endless. An infinite NO bid on the later market would let the [unwind size check](#unwinding-a-half-filled-pair) pass any count.
- **Known limit:** a huge but finite size is taken as the book states it, since no upper bound is known.
- **Known limit:** dropping a bad level can lift a refusal, because the crossed-book check then reads the book without it.

## Unwinding a half-filled pair

`trader._rollback_no_leg` buys the NO leg back with a reduce-only YES bid in two cases: the YES leg is confirmed unfilled after the NO leg filled, or the NO order errored and the position shows that it filled.

- **It bids at the top of the market's own grid:** $0.99, $0.999 or $0.9999 (`trader._v2_top_of_grid_price`, from `config.V2_ROLLBACK_BID_PRICE_DOLLARS`). A flat $0.99 would miss sellers between $0.99 and $1 on the finer grids, and $1 is not a price that trades.
- **The bid is a ceiling, not the price paid:** Kalshi fills the cheapest asks first, each at its own price. On 2026-12-02 an unwind capped at $0.89 bought at $0.86.
- **The worst case per contract** is the NO price less one tick (1 cent on a whole-cent market), plus fees. That is about what the NO leg loses if held to a losing settlement, but the unwind makes the loss certain.
- **The 12-cent loss cap bounds the size, never the order (DR-80):** `scanner.unwind_reach` limits each trade to what an unwind could buy back within 12 cents a contract, so a book that holds still closes inside it. The arithmetic lives only in `scanner.rollback_floor_cents` and `scanner.unwind_loss_cap_price`. Do not put the cap back on the order: when the book moves, it only leaves contracts open. See [the sizing notes](../key-patterns/sizing.md).
- **It is immediate-or-cancel** because Kalshi rejects a reduce-only order with any other time in force. It can therefore close part of its count.
- **The first unwind's count** is exactly `no_leg.count`, never a position read, so it never touches contracts the account held before (an add-on's older contracts, DR-77).
- **One follow-up:** when the reply says that a whole number of contracts closed, zero included, and some are left, the bot waits 1 second (`config.UNWIND_REMAINDER_PAUSE_SECONDS`, for sellers to come back). It then sends one more unwind for exactly the rest, with its own `client_order_id` and pacer place.
- **Never a third order.**
- **No follow-up without a clear count:** after an error reply, a timeout, or a count that is missing, out of range or fractional, nothing more is sent. An order sized as if nothing had closed could close an add-on's older contracts.
- **What it does not cover:** a book that empties between the two legs and stays empty through the pause. The pair ends `rollback_failed`, with an ORPHANED POSITION CRITICAL naming the NO leg's market (`market_b`), the count, and any earlier holding that must stay open.
- **Guard:** `tests/test_trader.py::TestTheUnwindsOneFollowUp`.

## V2 order semantics

### Which side each order takes

`trader._V2_LEG_SIDE` is the one place that says which side of the YES book each order uses. If Kalshi reads a leg the other way round, change the value there; no builder changes.

| Order | Side | Price | Confirmed live |
|---|---|---|---|
| Buy YES | `bid` | The capped YES price | 2026-09-28 |
| Buy NO | `ask` | 1 minus the capped NO price | 2026-09-28 |
| Close a held NO (unwind or sale) | reduce-only `bid` | Unwind: top of the grid; sale: its own limit | 2026-09-28 |
| Sell a held YES (sale or trim) | reduce-only `ask` | The sale's own limit | No PASS recorded here; check with `v2_probe --step yes-close` |

- **Before live selling or rebalancing is turned on,** `v2_probe --step yes-close` must PASS. No other probe step sends a reduce-only ask that sells a held YES. You run it; it costs about 1 cent.

### What an order body must carry

- **Required fields:** `ticker`, `side`, `count`, `price`, `time_in_force` and `self_trade_prevention_type`. Kalshi answers HTTP 400 without them: the first live orders, on 2026-09-28, were refused for the missing `self_trade_prevention_type`, and nothing filled.
- **Self-trade prevention is `taker_at_cross`** (`config.V2_SELF_TRADE_PREVENTION_TYPE`): if the bot's order would trade against another order on this account, the bot's order is cancelled. The bot leaves no order resting, so the other order is one placed by hand or by another program, and this setting leaves it alone. How Kalshi reports such a cancel has not been seen; every shape falls into an existing path.
- **Time in force:** the buy legs are `fill_or_kill`; unwinds and sales are `immediate_or_cancel`.
- **Prices** are dollar strings with 4 decimals, which fits every grid. **Counts** are strings with 2 decimals, such as `"6.00"`.
- **The shard is explicit:** `exchange_index` is always the order's own market's, never `-1`. See [order routing](kalshi-api-and-shards.md#order-routing-is-per-leg).
- **`post_only` is always false. `reduce_only` is true only on an unwind or a sale.**
- **Not sent, so Kalshi's defaults apply:** the subaccount, cancel-on-pause, expiration time and order group fields.

## The NO-leg mapping check

A wrong side mapping would open the opposite position on every trade, and it cannot be tested offline. So `trader._confirm_v2_no_mapping` checks the first NO-leg fill of each process against the account's positions, before the YES leg is sent.

### What the check decides

- **It judges the change across the fill, never the sign of the holding:** an account that already holds YES can still read positive after a correct NO buy, and one already short can hide a wrong mapping.
- **Confirmed:** the position fell by exactly the NO count. That one confirmation covers every pair for the rest of the process, whatever market its NO leg is on. It is never saved, so each new process checks again.
- **Disproven:** any other known change. An unchanged reading is first [read again](#reading-a-lagging-position-again) after 1, 2 and 4 seconds, since the ledger lags; if it stays unchanged to the end, that is a disproof too. The price is that a filled NO leg can wait up to 7 seconds unhedged, usually only the process's first.
- **Unknown** (a position could not be read, or the last re-read is not a number): one WARNING, the YES leg goes out, and the next NO fill is checked instead. One failed read must not stop trading. The pair is remembered, and a later disproof names it as resting on the same mapping.
- **An unclear NO leg can disprove it too:** while the mapping is unconfirmed, a known move other than zero or minus the count counts as a disproof. The pair's error then ends `; V2 NO-leg mapping treated as disproven, rest of run stopped`. Without this, a mapping change that also changed the reply's shape would never be caught.

### What a disproof does

- **The pair ends `manual_review`:** the YES leg is not sent, and the NO leg is left in place with no unwind, because the unwind rests on the same mapping and could double the error.
- **The rest of the run stops:** every later pair ends `failed` before anything is read or sent. A pair whose NO leg filled after the disproof ends `manual_review` with no unwind. The run exits 20.
- **The CRITICAL's remedy:** [stop trading](#if-v2-misbehaves-stop-trading), then flatten the position by hand in the Kalshi UI. If the account held contracts on that market before the pair, put it back to that holding, not to zero (`trader._restore_remedy`).
- **Only a new process clears it:** after a real disproof, every scheduled run (hourly, 01:00 to 23:00 Pacific) and every press of Confirm and trade opens one more wrong-side position. That goes on until someone stops them or corrects `trader._V2_LEG_SIDE`.

### Pairs run one at a time until the mapping is settled

- **Why:** pairs normally run together, so all of them could send their NO legs before the first check finishes. `trader.execute_trades` therefore holds each pair back until the one before it settles the mapping or finishes.
- **The phase lasts at most 300 seconds** from the start of trading (`config.V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS`). Then one WARNING (`V2 NO-leg mapping still unverified after 300s of running pairs one at a time`) is logged and the rest start together, each still checking its own fill.
- **Why it has a limit:** when position reads keep failing or an order is stuck, no pair settles the mapping, and running all of them singly could outlast the scheduler's time limit.
- **Why the limit is time, not a number of pairs:** a killed NO leg settles nothing and takes one round trip, so a few kills would use up a count.
- **Why 300 seconds:** a first pair behind slow position reads takes about 105 seconds to a verdict, and 60 seconds ran out before the first check.
- **Known limit:** one pair can use up the budget. In a rate-limit storm, a first pair whose YES leg is unclear can take about 379 seconds (six retried reads and the pauses). The pairs after it then start together, unchecked, which does harm only if the mapping is wrong.
- **Known limit:** after the budget, a wrong mapping can open up to 8 wrong-side positions at once (`config.TRADER_MAX_WORKERS`).

### Do not change these parts of the check

- **Do not add a retry to its read:** the NO leg is filled and unhedged, and a retried read could hold it there for about 62 seconds on every trade in a rate-limit storm.
- **Do not run it on every trade:** the mapping belongs to the exchange, not to a trade.
- **Do not make a disproof unwind by itself.**
- **Do not drop the disproven latch, the one-at-a-time phase or its time budget,** and do not turn the budget into a count of pairs.

## Fill classification

How a reply to an order becomes a full fill, a kill or an unknown outcome. The readers are `trader._submit_order_v2` and `trader._v2_fill_status`.

### Reply shapes seen live

- **A NO buy that filled (2026-09-28):** a flat object with `fill_count` and `remaining_count` as strings, and no `status` or `fill_count_fp`.
- **An unwind that filled (2026-12-03):** a flat object with `average_fee_paid`, `average_fill_price`, `client_order_id`, `fill_count` (such as `"6.00"`), `order_id`, `remaining_count` and `ts_ms`, and no `status` or `fill_count_fp`.
- **A kill (2026-09-28):** HTTP 409 with `{"error": {"code": "fill_or_kill_insufficient_resting_volume", …}}`, and the position unchanged.
- **Also accepted:** the order wrapped under an `"order"` key, and the count in `fill_count_fp`.
- **Kalshi's order statuses** are `resting`, `canceled` and `executed`. "Cancelled" and "expired" are not among them.

### How a buy leg's reply is read

- **A full count is a fill.**
- **That exact 409 is a kill** (`trader._is_fok_kill`: the status and the code, on a fill-or-kill order). A killed NO leg ends `failed`. A killed YES leg is unwound at once, with no position read. A 2xx reply with a count of zero is read as a kill too.
- **Any other error, and a partial, missing or unreadable count, raises** (a bad count with a CRITICAL). The position change then decides. Never return a guessed or "partial" status: a partial NO leg would read as `failed`, and a partial YES leg would unwind the hedge of a real position.
- **A reply that contradicts itself (SW-07):** two readable count fields that disagree, or one that is not a finite number, always raise. A zero count raises on any doubt, such as a status other than `canceled`.
- **A full count with a doubt is trusted, with one WARNING** (`taken as a full fill on its readable fill count`). If it raised, a change in Kalshi's status wording would make the bot buy every NO leg and sell it straight back, at a loss, and still exit 0.

### How an unwind's reply is read

- **A partial fill is a normal outcome here,** logged as a WARNING.
- **The count must agree with everything else in the reply:** a `status`, a `client_order_id` and both count fields, where sent. Anything inexact is unknown, so no follow-up is sent.
- **`remaining_count` is only logged:** what it means after an immediate-or-cancel order is not verified.
- **An error reply** ends the pair `rollback_failed` with no follow-up.
- **A sale's reply** has its own reader, `trader._sale_fill_count`, which takes the first readable count field and prefers `fill_count_fp`.

### Known limits

- **"A 409 means nothing filled" rests on one observation,** an order with no matching depth at all. None has been seen for an order that could fill in part.
- **An unwind can go out before Kalshi's own positions list shows the NO fill.** Whether Kalshi then accepts a reduce-only order is not recorded here, and the probe does not settle it: its close waits until the position has moved. If the reply says that nothing closed, the follow-up gets a second chance; if it is an error, the pair ends `rollback_failed`.
- **If the two count fields ever disagreed on every fill,** every NO leg would be unwound and the run would still exit 0. Only its CRITICAL lines and rolled-back pairs would show it.
- **An honest zero with an unexpected status, followed by a failed position read,** ends `manual_review`; for a YES leg, the NO leg stays open until a person acts.
- **A change in status wording would log two WARNINGs a pair,** so about 25 pairs fill the 50 WARNING lines a run result keeps (`config.RUN_REPORT_MAX_WARNINGS`). ERROR and CRITICAL lines are always kept.

## The V2 probe

`python3 -m kalshi_betting.v2_probe` checks the order path with real orders of 0.01 contracts, about 1 cent each. A person runs it; nothing in the bot does. Whether Kalshi's sandbox supports V2 is unknown and dev mode never sends orders, so this is the only small check. The commands are in [the run commands](../run-commands.md).

| Step | What a PASS shows |
|---|---|
| `no-mapping` | An ask opens a NO position and a reduce-only bid closes it |
| `unfillable-ask` | A fill-or-kill order that cannot fill is killed and leaves nothing open |
| `yes-close` | A reduce-only ask sells a held YES, and the reply reports the count sold |
| `transfer` | A transfer's amount is in hundredths of a cent, and it arrives in time |

### Before you run it

- **Cancel your own resting orders on that market first.** The probe checks only that the position is flat.
- **A starting position that is not flat is a FAIL before anything is sent.** The position may be the bot's own, so never close it for the probe.
- **Read the closing line:** a FAIL says to stop trading and to act only on the position warnings above it. After a `transfer` FAIL, check each shard's balance in the Kalshi UI. A NEUTRAL is inconclusive and gives no reason to stop the bot or close a position.

### Rules for its code

- **It sets its own prices (DR-04):** the closing bid, the unfillable ask and the `yes-close` buy use the top of the market's grid, and the `yes-close` sale uses the bottom. The probe checks sides, not prices, so a builder's price must not be able to fail it. In the closing bid only the price and the count differ from what the live builder makes.
- **A filled order whose position has not moved is read again** after 1, 2 and 4 seconds, before the sign is judged (DR-21). A close or sale is read again the same way until the account is flat.
- **Its position reads are retried.** Never copy that into `trader._confirm_v2_no_mapping`.
- **A 2xx reply that is not a JSON object is a FAIL that still checks the account (DR-58):** `v2_probe._non_object_body_fail` guards the NO buy, the unfillable ask and the YES buy. Nothing above the probe would catch an error there, and a real position would be left open with no warning. It does not send the close, which rests on the mapping that reply did not prove. The NO close needs no guard, since its reply is only printed.
- **Unreadable fill counts in the NO buy or the YES buy get the same treatment (DR-60):** `v2_probe._recheck_and_report_position` reads the account again, then says whether the position could not be read, is open, or is flat.
- **DR-60's known limits, four branches that read the account once or not at all:** the unfillable ask's unreadable-counts branch (no position read) and its not-killed branch (one read, no word to flatten); and the handlers for an unexpected error after the NO buy (a failed read prints as None with no warning) and after the unfillable ask (one read, no warning).
- **A reply that is neither a full fill nor a true kill is a FAIL that names both counts (DR-20),** never a NEUTRAL.
- **The probe is stricter than the live reader on `remaining_count`,** which the live reader never uses. It is looser on `status` and on count fields that disagree, which it does not check.
- **After a kill, a first reading of exactly zero is judged at once.** An order that did fill behind a kill reply could still pass while the ledger lags.
- **A ledger that lags more than 7 seconds** can FAIL a close that worked.
- **`--dest-shard` may not be the source shard, 0 (DR-22):** `v2_probe._step_transfer` refuses it as NEUTRAL before any transfer is sent. A transfer from a shard to itself could never raise that shard's balance, so the step would report money in flight that never moved.
- **When the `transfer` step's move back raises, the cent may be on either shard:** the transfer may have landed before the error. `v2_probe._step_transfer` prints not to move anything yet, what both shards held before the step, and to move the cent back by hand only if the far shard still holds it. It never sends the move back twice. Guard: `tests/test_v2_probe.py::TestTransferStep::test_a_return_that_raises_says_to_check_before_moving_anything`.

## The retired order path

- **It is gone:** in June 2026 Kalshi retired the older endpoints that place, cancel, amend or decrease orders (POST and DELETE under `/portfolio/orders`). A call to one is refused with "Please switch to the V2 endpoints". The bot has no code for them, and nothing falls back to them.
- **Reading the list is still in use:** `scanner.get_resting_orders` counts resting orders with `GET /portfolio/orders`, and a run trims nothing while there are any. Do not remove it as old code.
- **Any other setting is refused at startup:** `main.py` and `v2_probe` exit 2, before any request, unless `config.ORDER_API_VERSION` is exactly `"v2"` (`config.order_api_version_error`).
- **Guard:** `tests/test_trader.py::TestV2IsTheOnlyOrderPath`.

### If V2 misbehaves, stop trading

1. Stop the scheduler daemon.
2. Do not run `main.py --mode prod`.
3. Stop the defaults server with Ctrl-C in its terminal (`./start_dashboard.sh` or `python3 -m kalshi_betting.defaults_server`), and do not press Confirm and trade.
4. In the Kalshi UI, close by hand what the CRITICAL names. On a market the account held before the pair, put it back to what it held, not to zero.

## Fees at small counts

- **Fees round up to the whole cent per order,** so they weigh most on small counts: `fee_leg_exact(1, 0.5)` is $0.02, from 1.75 cents.
- **`strategy.compute_trade` refusing such a trade is intended.** It returns None unless the profit in a winning outcome, after fees, is above `config.PRICE_EPSILON`. The test is not "above 0", because a profit of exactly zero can compute to about 0.00000000000000002 dollars.
- **Keep the rounding to 6 decimals before the round-up** in `fee_leg_exact`. Without it, float noise such as 175.00000000000003 adds a cent to an exact fee.

## `max_contracts = 0` means not enriched

- **What it means:** `CandidatePair.max_contracts` is 0 only until `scanner.enrich_with_orderbook_prices` has priced the pair from its order books. `strategy.compute_trade` reads 0 as "no depth limit".
- **Enrichment must never write 0:** a pair whose book holds under one contract, or whose budget cannot buy one, is marked `tradeable=False` with an INFO line. A 0 on a tradeable pair would be sized as if the book were endless.
- **Check `pair.tradeable` first:** a pair that was dropped early can still carry 0.
