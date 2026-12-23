# Kalshi Arbitrage Bot

An automated pair-trading bot for the [Kalshi](https://kalshi.com) prediction market platform. The bot finds pairs of related prediction market contracts where one is mispriced relative to the other, sizes positions using the Kelly criterion, and submits fill-or-kill orders leg-by-leg — with automatic rollback if the second leg doesn't fill. A separate backtesting pipeline replays the same strategy on the full history of settled Kalshi markets and generates an interactive HTML performance dashboard.

---

## How It Profits

Kalshi markets are binary contracts that pay $1 if a question resolves YES and $0 if it resolves NO. The bot exploits one specific pricing anomaly:

**Time-series pairs:** Two contracts asking the same question about the same outcome at two different **deadlines** (e.g. "Will BTC exceed $80k by March 2025?" and "Will BTC exceed $80k by June 2025?"). The "by" matters: the strategy only works between *cumulative-deadline* markets, where the earlier deadline's event is contained in the later one's, and the bot refuses a pair whose wording does not say so (see below). "The same question" means both the date-stripped title *and* the outcome label (the subtitle) match: a daily price family lists dozens of strikes under one shared title, and keying on the title alone paired the highest earlier strike against the lowest later one — two different questions traded as one. The outcome label is the field that tells apart markets sharing one question title (e.g. two candidate names under "Who will the next Pope be?"); the API stopped sending a `subtitle` field in 2026-08, so ingest now sources it from `yes_sub_title` — without that discriminator, two *different* outcomes would be paired as if they were the same contract. The later deadline gives more time for the event to occur, so the later contract's YES price normally sits above the earlier one's — and the gap between the two YES prices roughly measures the market's implied probability that the event first happens *between* the two deadlines (the bot's forecast reads that probability at the two markets' midpoints instead; see **Sizing** below). When the later contract is priced *higher* than the earlier one by at least a required margin, the bot disputes that in-between probability: it buys YES on the earlier contract and NO on the later one. There are exactly three ways such a pair can settle:

- The event happens by the earlier deadline (both resolve YES): the YES on the earlier contract pays out — **win**
- The event never happens by the later deadline (both resolve NO): the NO on the later contract pays out — **win**
- The event happens in between (earlier NO, later YES): both legs expire worthless — the full stake is lost — **loss**

The earlier contract resolving YES while the later resolves NO is impossible for a genuine cumulative-deadline pair ("by March" YES implies "by June" YES). Both legs must therefore be *cumulative-deadline* markets, and the bot now checks that rather than assuming it: a pair is only formed when both legs' wording states a "by \<date\>" deadline and the two deadlines differ — compared as normalized text, so one deadline spelled two ways reads as two there, and a truncated spelling can read two deadlines as one (mostly fixed; a few residuals remain, see `CLAUDE.md`). A pair on two different events is then checked against the deadlines its wording states, read as calendar days: where both can be read, one day spelled two ways ("by Jan 31, 2027" beside "by January 31, 2027", one question listed twice), stated days more than 30 days apart however near the markets close, and a market that closes first stating the later day (or two markets closing at one moment) are refused, live and in the backtest alike; where either leg has no single readable day (a date with no year or a numeric date, or two of a market's fields naming different days), the pair is ordered and gapped on its close times alone, and the run log counts it. Kalshi also lists **snapshot** markets — "what is X **on** \<date\>", "X **in** \<month\>" — whose probabilities do not nest (SOL ≥ $180 on Sep 14 does not imply SOL ≥ $180 on Sep 18), and stripping dates from titles collapsed such a family into a single time-series group, so it used to be eligible to trade. The backtester still treats a pair that settled earlier-YES/later-NO as a premise violation and excludes it with a counted warning rather than paying it — that counter is now a backstop behind the wording check, not the only thing watching. This trade is **not risk-free**: at market prices its expected value is zero minus fees, and it profits only if the market systematically overstates the in-between probability. The bot sizes it on the operator's estimate `k` of how much of the market-implied in-between probability is genuine, read from the saved live defaults (0.80, i.e. 80%, on the seed values; `TIME_SERIES_INTERVAL_PROB_DISCOUNT` in `config.py` is the backtest's `k`) — a hand-set estimate, not a measured quantity.

**Same-title pairs (no longer traded).** Until November 2026 the bot also bought pairs of contracts with the *identical* title and subtitle listed by two different series (one question listed twice): when their prices diverged by 5% or more, it bought NO on the expensive one and YES on the cheap one, priced on a 95% chance that both settle alike — high, but **not risk-free**: when the two settle differently, both legs can lose, and the whole stake with them. The bot no longer looks for, buys, sizes or backtests them, and every part of it that takes a pair refuses any kind but time-series. Any the account still holds settle on their own: rebalancing never trims one, though a saved sell level can still sell one whole, and in two rare cases a new time-series pair can add to one (when Kalshi has respelled one of its two listings, or when one of its markets has paid out and the other asks a dated question); old trade-log rows that name one are still read.

**Time-series pairs** must also sit on **different event tickers**, with one exception: a same-event cumulative deadline **ladder**, where Kalshi lists one question's several deadlines as separate markets inside a single event ("Will SpaceX launch another Starship before Sep 23, 2026?" and "… by Oct 16, 2026?" are both `KXSPACEXSTARSHIP-14`). Two such rungs are the time-series premise itself, and the time-series finder pairs them while `TIME_SERIES_SAME_EVENT_LADDERS` in `config.py` is on, as it is by operator decision of 2026-09-26 — ordering the legs and choosing the price tier by the two **stated** deadlines rather than by the exchange close times, which a settled event gives every rung alike. It shipped **off** and was turned **on** by operator decision on 2026-09-26: read the constant's comment, which records why ladders nest (the impossible earlier-YES/later-NO settlement never occurred in 1,821 archive ladder pairs, against 13% of cross-event ones), what it deployed on the 2026-09-22 snapshot at the live toggles then shipped (98% of a $10,000 balance into six trades, at a market-implied expected value of −31% — which is the later leg's own bid-ask spread plus taker fees, not the strategy's disbelief in the market), the decision rule it shipped behind and its unmet result (k̂ 0.87 in the widest-spread band, measured on the YES-ask gap before DR-78, where the rule asked for materially below 1; live sizing assumed k = 0.75 then, 0.80 since the operator decision of 2026-09-27), and the 365-day ladder backtest (+111.8% at k 0.75, resting on one trade: the run re-simulated without its event returns −92.8%). **Both paths implement ladders**: the backtester forms the same pairs from a per-event sub-pass and orders and gaps them on the same stated deadlines, so a ladder-enabled backtest measures the strategy a ladder-enabled live run would trade — with one standing caveat: both hold at most one open time-series pair per ladder but pick the rung differently while the live setting "Pair choice" is "Widest gap", as it is until changed (at "Highest expected return" both rank every tradeable pair by its expected return; otherwise each live run keeps one pair per group, ranked tradeable-first then by largest price gap before sizing; the backtest takes, Monday by Monday, the Kelly-passing pair with the highest expected return per 30 days whose ladder is free), so they can replay different rungs of the same ladder. The setting reaches the backtest log *and* the dashboard's own page header (`Primary spread band: … | same-event ladders: on / off / not recorded`, a recorded on/off followed by whether it matches `config.py`'s switch, printed above every section), so a ladder-enabled run's dashboard is no longer indistinguishable from a switch-off one. When a run's setting departs from `config.py`'s switch, the header and the log say the run does not replay the live rule. A second header line, `Live rule (saved live defaults): …`, names the LIVE time-series rule itself — the saved live defaults' tier floors and spread band, plus their category/tag filter when one is set, read once before the run's fetch (never `main.py`'s per-run overrides, which a backtest cannot see; with no usable live defaults saved it reads `Live rule: none recorded — …`) and whether the primary scenario already is it, the filter bar can show it (naming the bar's own Spread band and Tier floors options and, for a category/tag filter, what to tick in the two exclude menus — the categories the filter keeps nothing of (the ones it excludes among them), and the tags it leaves out of a category it keeps only in part — such as "then tick All categories in the Exclude categories menu, untick Sports there and tick Golf, Hockey in the Exclude tags menu" for a filter that keeps only Sports' Basketball, on a page whose categories are Economics, Health, Politics and Sports and whose Sports tags are Basketball, Golf and Hockey (the line says a menu's "All" box and then the boxes to untick only when that takes fewer clicks than ticking each box to leave out: so on a page with more Sports tags, say five, it says "tick All tags in the Exclude tags menu and untick Basketball there" instead, and on a page of three categories it names the two to tick; a category or tag that differs from another only in letter case is named once, since the page ticks the two together) — or saying that no scenario of this run filed a pair under the filter), or it sits off this run's own grid. When the saved defaults' `k` or per-trade cap differs from the one this backtest sized at (`config.py`'s), the line says so and, where the page shows the live rule, names the filter bar's `k` and Size cap options that show it at that sizing, or what the bar cannot show. The line next names the saved "Skip if closing within" choice (when the run recorded its own): the run's own choice, or another choice the bar's menu shows (with the rebalancing and selling it never shows at another choice left out), or why the page cannot show it. The backtest log states the same verdict on its `Live time-series rule (saved live defaults): …` line, which also says when the saved defaults rebalance held pairs (add to them and sell them down to their Kelly size), something this run's primary never does (the dashboard's Rebalance view comes from the separate Rebalance family below). `backtest.py --same-event-ladders` / `--no-same-event-ladders` overrides the switch for one backtest run — `--no-same-event-ladders` replays the rule as it stood before the switch was turned on — and the live finder binds the constant at import, so a backtest override can never reach it. The pairing rules below are unchanged by that switch; the backtest figures quoted with them were measured with it off.

Two markets on two events of one **event series** are never paired when they are worded identically (same title, outcome label and event title), or when their event titles match once dates and years are stripped: "What will Trump say this week?" is listed once a week, and two weeks' market titles differ only by "before \<date\>", yet each week is its own window, so the earlier market is not inside the later one. Markets are grouped on their event title, so this second test refuses every pair of two events of one series, genuine dated families included (a missed trade, never a wrong one); the same question listed by two different series still pairs. A same-event ladder's two rungs share one event, so the rule does not apply to them. A Kalshi event ticker is a series prefix followed by an instance stamp, so two events of one series are two instances of one recurring fixture — two ball games, two 15-minute price windows, two multi-leg combos of different games. Multi-leg combos are the one exception to "the prefix is the series": Kalshi lists them under several prefixes that all begin `KXMVE` (`KXMVECROSSCATEGORY`, `KXMVESPORTSMULTIGAMEEXTENDED`, `KXMVECROSSCATEGORY0`, `KXMVENBASINGLEGAME`), and the whole family is treated as **one** series, so two combos under two *different* `KXMVE*` prefixes are still refused — a combo ticket's wording names its legs but never its date, so identical wording across any two combo tickets is two different tickets. Reading the literal prefix missed exactly those cross-prefix pairs: in one day's settled history they co-resolved only 68% of the time (an unconditional rate over every record in each cross-prefix wording class, with no price or liquidity filter — the measured reason the family rule exists, not a co-resolution estimate for pairs that would actually be traded). Identical wording across two events of one series is the same wording asked about two *different* events, not one question at two deadlines: one such pair of consecutive baseball game days was quoted 0.97 and 0.01 at the same moment. The time-series finder and the backtester apply this rule (when the wording is identical across one series, the deadline is not in the wording and there is no cumulative-deadline pair either), so such a pair is never formed. A second, independent rule decides whether a time-series pair is a *deadline* pair at all: both legs' wording must state a cumulative "by \<date\>" deadline, and the two deadlines must differ. It reads the outcome label first, then the market title, then the event title, so a multi-choice market whose sub-contract is labelled "$80,000 by June 30" qualifies on that label alone — the rule turns on wording, never on a market's type. It is applied in the live scanner and the backtester through one shared helper for the same reason the series rule is: gating one path only would leave the other replaying the defect. Until the bot stopped trading same-title pairs, different series was a *necessary* condition for one, not a sufficient one: a pair also had to close within one hour of its partner (DR-74) and be about the same sport or subject in the same competition (DR-79), because the same wording turns up on a men's and a women's college basketball game between the same two schools, on two competitions' fixtures of one matchup, and (on 2026-10-16, when a live run bought it twice) on a college football game and a women's volleyball match. Both checks went with those pairs. What is left of them protects the pairs the account still holds: live trimming never trims a held same-title pair (the check that tells which kind of pair a held pair is reads two identically worded markets as no pair at all), and that check does not read two held markets on two events as a time-series pair when a stated deadline cannot be read and the two close within one hour of each other (`scanner.closes_apart`, its bound `HELD_PAIR_CLOSE_GAP_SECONDS` in `config.py`), because they could be one same-title pair whose wording Kalshi respelled on one market. The hour comes from the 365-day backtest (start 2025-09-24, with same-event ladders off — the switch's value until 2026-09-26), where every same-title candidate closed either at the identical instant (245 pairs, 99.2% settled the same way) or at least 1.17 hours apart (1,661 pairs, ~60.7%); the evidence is in the held-pair close bound paragraph of `docs/claude/known-gotchas/time-series-pairing.md`. The time-series finder has no such close-time check: identical wording can never form a time-series pair, and two listings whose stated days can both be read as one day are refused (see the deadline rule above), but two listings of one question can still form one when Kalshi spells one listing's date without its year, since the finder then goes by the close times alone, a case left as it is.

**At most one open time-series trade per ladder.** A *ladder* here is one question asked at several deadlines: two markets are on one ladder when they share an event ticker, or ask the same question once the dates are removed (the time-series grouping key — event title, market title and outcome label — at any deadline, across events, compared without letter case, articles, quote marks or stray punctuation, so one question listed twice with slightly different wording is still one ladder). A live run never trades a market it holds (bar adding to an exact held pair, below), but nothing stopped a later run opening a *different* pair on the *same* ladder while the first trade was still open, and a week-by-week replay of the live rules found exactly that: 18 trades entered while their group was still open, and $3,990 lost when stacked rungs of two ladders lost together — the second trade's in-between window sat inside the first's, so one outcome sank both. A production run now first finds the ladders its open positions are on — from the run's own market list, or by looking the market up when the list lacks it (one that has closed but not yet paid out, say) — and the time-series finder refuses any candidate with a market on one of them (except the exact held pair a run may add to, below), before it chooses each group's best pair (at "Highest expected return", before it hands on the group's tradeable pairs), so a runner-up off those ladders can still trade. The portfolio step then takes at most one time-series trade per ladder, counting the ladders of every trade picked earlier in the same run. A refused pair spends no cash, so a lower-ranked pair may then fit in its place. If a held market cannot be identified, or the list of the account's positions cannot be trusted (it was cut short, or it shows too few contracts to back Kalshi's value of the open positions), the run buys no pair at all (an ERROR says so, and so does the closing "no qualifying pairs" line), and the run exits with code `40` so the scheduler's own log says no pair was bought (see the exit codes under [Scheduler daemon](#scheduler-daemon)). A ladder is free again once the account no longer holds a position on it. Dev runs hold nothing, so only the within-run rule applies there. The backtester applies the same rule as it walks the simulated Mondays — its own runs never sell (only the dashboard's Sell, Rebalance and Per-category k selects' do), so on each Monday it enters a time-series pair only if no trade it still holds has a market on that pair's ladders, and a ladder frees up at the first Monday checkpoint at or after its market pays out (a market paying out later on a Monday than that Monday's 09:00 Los Angeles checkpoint frees it the next week). A time-series pair it skips on one Monday (its ladder busy, or too little cash left for even one contract pair — a trade the cash left can buy only in part is shrunk to it instead) is tried again on its next Monday that passes the Kelly gate, as a live run would try it again at its next run; the backtest checks once a week, while live runs come twice a day. Every backtest time-series figure recorded before this rule is therefore not comparable (DR-76 in `CLAUDE.md`).

**Adding to a pair the account already holds.** With the live toggle `rebalance` on (see [Live trading toggles](#live-trading-toggles); it turns this on together with trimming, below), a production run may buy more of a pair the account already holds: exactly the same two markets, the same side on each. It first reads every held position with its side and cost, and only when that listing was read to its end, every held market was identified and Kalshi's value of the open positions was read and kept by its check does it look for *exact* held pairs — two held markets alone on one ladder, one held YES and one held NO, of equal size, with both costs reported. When one market of a held pair has paid out and the other is still open, the open one is still a held market (it keeps blocking its ladder) and, with the setting on, a *lone leg* the run may add to: a new pair that buys that market on the side held there, beside a market the account does not hold that sits on no other held ladder, staked at that one market's worth today plus its own fees (the paid-out market's payout is already cash). The log names it as `Held market to add to (its partner has paid out): …`. Anything else (unequal counts after a partial unwind, a third held market on the ladder, a cost the listing does not report) is never added to and stays blocked as any held market is, and a listing cut short, a held market that cannot be identified, or, while anything is held, Kalshi's value of the open positions unread or refused (the portfolio value would then count only the cash) means no add-on that run, with a WARNING saying which. The time-series finder lets an exact held pair through, and only as that same pair buying the same sides; every other candidate touching one of its markets is refused. The add-on is judged by every rule any other trade is, and Kelly sizes the **whole position**: the held pair, valued at today's prices (each market's contracts at the ask of the side held there, or at what they cost when a market has no usable ask) plus the fees paid for it, and the new contracts with their fees together stake at most `min(f*, cap)` of the portfolio value, and like every trade the add-on spends at most the cash — so no add-on stakes more than a new pair would, and the whole position stays within that share of the portfolio value. The fees count because the portfolio value has already lost them: at the prices it was bought at, a pair bought at its full share adds nothing. A held pair that has gained value gets a smaller add-on, one that has lost value a larger one. A held pair with no room left even at the per-trade cap is left out, so its markets stay blocked. With per-category k on, `f*` reads the `k` the run's table gives the held pair's Kalshi category in the band of its mid spread, as for a new pair, and a held pair whose series Kalshi's category listing lacks is not added to (`Not adding to held pair '…': no k (…)`). Just before the order is sent the trader checks again that both markets still hold exactly that pair, and sends nothing if not; any rollback unwinds only the new contracts, and every alert about such a market names what it held before the pair. The log names each held pair it may add to, with its cost, the fees in that cost and its worth at today's prices, and marks every add-on "adds to N held". Like a trim (below), an add-on is held back first while the position's later market closes in fewer than `rebalance_min_days_to_maturity` days (1 or 7; no limit at the default, "maturity"; the log reads `Not adding to …: its later market closes in 5 day(s), and rebalancing stops 7 day(s) before maturity`), then waits until the saved wait after a trade (`rebalance_wait_days`, "Wait after a trade": 1, 2, 3 or 7 days; a saved file without it reads 7) has passed since the last fill on the pair's markets and, with a minimum price movement, until the pair's price has moved that far, up or down, since that fill; a pair held back stays blocked that run. For a lone leg the wait also counts a fill on any market of its ladder still listed: a partner sold by hand leaves the positions listing just as a paid-out one does, and this keeps the bot from buying it back within the wait. A saved file without the setting reads it as **off**, though `config.py` and the seed ship it on. To turn it on for every run, follow the order under [Turn on live rebalancing](#turn-on-live-rebalancing), which checks a dry run with `--rebalance` against the fills in the Kalshi UI first; the dashboard's Trading tab offers the choice, and the backtest page's filter bar passes it to the Trading tab only from a page that shows it.

**Selling a held position at a share of its potential profit.** With the live toggle `sell_at` set (off unless saved; see [Live trading toggles](#live-trading-toggles)), a production run first sells every held position that has stayed at or above that share of its potential profit at each of three daily checks, and only then looks for pairs to buy. It is the rule the backtest's Sell select simulates (see [Selling at a share of potential profit](#selling-at-a-share-of-potential-profit)), applied by `seller.py` to the real account. A position is an exact held pair, or one held market whose partner has already paid out (found among the account's settlements: a market the account no longer holds, held on the other side when it paid out (Kalshi lists a sale before the payout as a purchase of the other side, so what was held is the contracts listed on that side less those on the other, and a market listed with both sides counts only when its payout matches that) and asking the same question, that paid out within the last 60 days, in the same count or, failing that, at least as many, its cost and payout then counted for the contracts still held). Anything else (three or more markets on one ladder, unequal counts, a missing or ambiguous partner, a cost or ladder the bot cannot read) is never sold, and the log says why. Realized profit is what selling the held markets at the bids would return after the sale's fees (plus the partner's payout) less what the whole position cost; potential profit is what it pays if it wins less that cost. The check at the run's moment walks each market's real order book for its count; each of the two earlier days reads the market's last hourly candle bid in the 24 hours before that check, in any size. With `sell_min_days` set, a position with fewer days left before its last market stops trading is not sold. Each held market is sold by one reduce-only, immediate-or-cancel order for the contracts held there (a held YES by an ask, a held NO by a YES bid), priced no worse than the walk reached; a pair is two orders, the thinner book first and then exactly as many contracts of the other as the first sold (at most one tick below its walked price), so what is left is still an exact pair. When an order's reply does not say how many it sold, the account's position decides, read again after pauses of 1, 2 and 4 seconds while it shows less than the whole order, and the run then checks its positions listing, read again after the same pauses while such a count came up short: a listing that shows more sold than the run recorded is a CRITICAL. The listing reads the same ledger, so one that still trails after the last pause leaves the short count standing, unflagged (a recorded residual; see `CLAUDE.md`). A sale the bot cannot account for, that leaves a pair uneven, or that it recorded short, logs a CRITICAL and makes the run exit `20`. The sales go into `trade_log.xlsx` before anything is bought (a live run writes them once it has read its positions and cash back); the cash they free funds the same run's buys, the markets sold are not bought back in it, and no position picked for sale is added to in it, sold or not. The dashboard's Live trading tab reads those rows as the run's sales, never as purchases, and the sale orders as sales by hand (see [Live trading tab](#live-trading-tab)). A dry run sends no order: it adds each sale's estimated proceeds to the cash its buys are sized on (the portfolio value never below that cash) and says what it would have sold. The rule differs from the backtest's in a few recorded ways (the earlier days' checks read one candle bid in any size, the days rule reads each market's scheduled close, the fee is charged once per market, and a ladder with three or more held markets is never sold; see the live-selling paragraph in `CLAUDE.md`). **Before turning it on, run `python3 -m kalshi_betting.v2_probe --ticker <TICKER> --step yes-close` and see it PASS**, then follow the order under [Turn on live selling](#turn-on-live-selling).

**Trimming a held pair to its Kelly size.** With the same live toggle, `rebalance`, on (off unless saved; see [Live trading toggles](#live-trading-toggles)), a production run also sells part of each exact held time-series pair, and of each lone leg (the later market of a time-series pair, still held after the earlier market paid out $0), that has grown past the share of the portfolio value Kelly lets it keep, in the same step as the take-profit sales and before it buys. It is the rule the backtest's Rebalance select simulates, lone legs included (see [Rebalancing held pairs](#rebalancing-held-pairs)), applied by `seller.py` to the real account. Only an exact held time-series pair or such a lone leg is trimmed, never a held same-title pair, never any other lone market and never a position the take-profit rule picked this run. A lone leg's partner is looked for the way a take-profit sale looks for one, among the account's settlements, and the leg is trimmed only if that partner's side lost; the paid-out market is read as its settlement price, so the same arithmetic runs and the lone leg is worth the whole position. A pair's size is worked out as the backtest works it out: the chance it pays (`1 − k × the mid spread`, at the pair's own `k`: the run's, or with per-category k on, the one the run's table gives the Kalshi category of the pair's earlier market, a lone leg's paid-out partner, in the band of its mid spread; with per-category k on, a run that cannot read Kalshi's category listing trims nothing, with one WARNING, and a pair whose series the listing lacks is not trimmed), what one contract pair would fetch at the best bids after the fee, and Kelly's share for buying it at that value, held to the size cap, of the portfolio value; whatever is above that is sold, into the real order book's bids within 20c of each held side's best bid, so a gap in a book is never sold into. The portfolio value a trim is sized on is the cash plus the larger of Kalshi's value of the open positions and what the held markets would fetch at this run's bids. A trim grows as that value shrinks, so a run **trims nothing**, with one WARNING saying why, when a held market could not be identified, the positions listing was cut short, the cash on a shard could not be read, Kalshi's value of the open positions was not read, was refused or is $0, or an order rests on the account: Kalshi holds cash for a resting order (one placed by hand, say; the bot leaves none) outside both its balance and its value of the open positions, so the run reads the account's resting orders last, once every other check has passed, and trims nothing while one rests or when they cannot be read. A pair is first held back, before anything is read for it, when its later market closes in fewer than `rebalance_min_days_to_maturity` days from today's UTC date ("Rebalance until": 1 or 7, no limit at the default, "maturity"; the log reads `Not trimming …: its later market closes in 5 day(s), and rebalancing stops 7 day(s) before maturity`). It is also looked at only once the saved wait after a trade (`rebalance_wait_days`, "Wait after a trade": 1, 2, 3 or 7 calendar days, counted on the bot's own clock, Pacific time; a saved file without it reads 7) has passed since the last fill of any sort on either of its markets, a fill by hand included, read from Kalshi's list of the account's fills, which must reach back that far (else nothing is trimmed); and, with `min_price_move` set, only once its total price — the asking price of the side held on each market, added — has moved that much, up or down, since that fill (the price then read from each market's hourly candles, the price now from the order books just read; a price that cannot be read means no trim); a lone leg's wait and price move count from the last fill on its own market or any market of its ladder in the run's list, and its price is its own market's. Each trim is the sale orders live selling already sends (a pair's two: a reduce-only ask on the held YES, a reduce-only YES bid on the held NO; a lone leg's one, on its held market), sized to the part sold, and nothing is sent unless the account still holds exactly what the plan was made on. A pair or lone leg trimmed in part stays held, so it is neither bought nor added to in the same run and its ladder stays blocked; the cash the trims bring in funds the same run's buys; and the trims go into `trade_log.xlsx` as sale rows (Notes `[sale: YES A / NO B, Kelly trim: 13 of 30 contract pairs, …]`; a lone leg's read `Kelly trim: 43 of 129 contracts`). The rule differs from the backtest's in a few recorded ways (the value and the bids come from the account and its order books, the pair's kind is read from its wording, the wait counts fills by hand and whole calendar days; see the live Kelly trimming paragraphs in `CLAUDE.md`). **Before turning it on, run `python3 -m kalshi_betting.v2_probe --ticker <TICKER> --step yes-close` and see it PASS** (the prerequisite live selling has: a trim sends the same two order shapes), then follow the order under [Turn on live rebalancing](#turn-on-live-rebalancing).

The required price gap for time-series pairs is tiered by how far apart the two deadlines are: 15% for deadlines ≤ 15 days apart, 30% for 16–30 days — wider gaps leave more room for the event to genuinely land between the two deadlines, so more of the market-implied in-between probability is real rather than mispricing, and a bigger gap must be demanded before disputing it. Deadlines more than 30 days apart are never considered. See `min_price_diff_for_gap()` in `config.py` for the exact thresholds. Those tiers were the live default until the operator decision of 2026-09-27 and are not a fixed rule: the saved live defaults' `tier_floors` turns them off (the gap must then only be positive, and clear the spread band's floor), and their `spread_band` adds a band on the gap — a floor layered on the tier and a ceiling — which the scanner applies to the scanned prices, again to the fresh order book, and once more just before submission, through one definition (`config.time_series_spread_refusal`). The seed saves the tiers **off** and the band **0–0.5**, the values `config.py`'s `TIME_SERIES_TIER_FLOORS` / `TIME_SERIES_SPREAD_BAND` have held since that decision: any positive gap up to 0.5 qualifies, at any deadline gap up to 30 days (see [Live trading toggles](#live-trading-toggles), and the 2026-09-27 decision record in `CLAUDE.md`, before a live run). A time-series pair whose later market has no YES ask on its book right now, or either of whose books is crossed (its YES ask below its own YES bid), is dropped rather than sized.

Kalshi charges a taker fee per contract leg: `ceil(0.07 × multiplier × n × p × (1 − p) × 100) / 100`, where the multiplier is the one Kalshi's /series listing gives the leg's own series, counted only when `config.CONFIRMED_FEE_MULTIPLIERS` holds it (only 1.0, the full fee, today, so every fee is the full one until fills confirm a lower multiplier). The bot only executes trades where the profit margin exceeds all fees after applying order book depth to confirm the gap exists in real liquidity. Depth is priced at the **margin**: a single pair can never consume more than its per-trade cap of the portfolio value Kelly sizes on (the saved live defaults' per-trade cap; a pair that is not time-series has a cap of 0, so it is never bought), nor, for a time-series pair, more than `1 − k` of it at the pair's own `k` (a bound that holds because the scanner drops a pair either of whose books is crossed), nor ever more than the cash on hand (`config.kelly_budget`), so averaging a liquid market's entire book would price every trade against levels it could never reach. On the seed values the per-trade cap binds first, so one pair stakes at most 10% of the portfolio value (`1 − k` is 20% there); at `config.py`'s `k` and per-trade cap, which a backtest sizes at (no per-trade cap since 2026-09-27), the limit is `1 − k`, 20%. The scanner bounds its average at the most contracts one trade's budget could ever buy — the largest Kelly fraction the sizer can reach for that pair type under the run's settings (the same `k` and per-trade cap, portfolio value and cash the sizer is handed; with per-category k on, the smallest `k` the run's table gives, so the book is read at least as deep as any pair's own `k` can buy), over the cheapest level — and first cuts the book at the first level with no edge left after fees (the pre-execution check cuts the freshly fetched book the same way before counting reachable depth); the sizer then searches the book for the largest contract count whose own fill price still justifies it. The portfolio step then spends the cash itself, in whole cents, at what each trade's fill-or-kill orders can draw at their limit prices, and a trade that no longer fits the cash left is shrunk to the largest size that does rather than dropped (dropped only when not one contract pair fits).

### Strategy change (2026-09)

Until September 2026 the time-series strategy traded the opposite way round: it fired when the *earlier* contract was priced higher than the later one, bought NO on the earlier and YES on the later, and described the result as a risk-free position with three profitable outcomes. That direction has been inverted, and the time-series bet is now a **directional trade, not an arbitrage**: the bot buys YES on the earlier contract and NO on the later one when the later is priced at least the required margin above the earlier, wins if the event happens by the earlier deadline or never happens by the later one, and loses the whole stake if it happens in between (see the three outcomes above). Same-title pairs, which the bot then also traded, were unchanged by it.

What that means for anyone reading the outputs:

- **Sizing.** The Kelly sizer models the probability of profit as `1 − k × the mid spread`: the later market's midpoint minus the earlier one's, a midpoint being halfway between a market's YES ask and its YES bid (DR-78 in `CLAUDE.md`). The rules that pick which pairs qualify read the YES-price gap (later YES ask − earlier YES ask) instead, which is the mid spread plus half the later book's bid-ask width less half the earlier book's — a cost of trading rather than a view of the odds. The chance of profit is the same at every order size: the prices the orders pay set the cost, the fees and Kelly's payoff term, never the chance. `k` is read from the saved live defaults (the seed saves 0.80; `config.py`'s `TIME_SERIES_INTERVAL_PROB_DISCOUNT` holds 0.80 since the operator decision of 2026-09-27, 0.75 before it): the bot believes 80% of the market-implied in-between probability ("prices converge by 20%"; 75% and 25% at 0.75). At `k = 1` — taking the market at face value — or under an independence model, Kelly is zero or negative for every pair and the strategy never trades, so `k` is what makes it fire at all; it is a hand-set operator estimate. With `k = 0.75` — the value these figures were measured at, under the 20% `BUDGET_FRACTION` cap shipped until 2026-09-27 — the Kelly fraction sat well below that cap for typical gaps (reading off an earlier contract at 0.30 on a tight book: about 5% at the minimum short-tier gap, about 16% at a 0.30 gap — the figure is strongly dependent on that earlier price, running to about 14% at the same tier with the earlier contract at 0.10), so Kelly itself sized and differentiated pairs and the cap only bound for gaps of roughly 0.45 or more. Since that decision `config.py` ships no per-trade cap, and `1 − k` (0.20 at `k` 0.80) bounds every time-series trade instead (the seed adds a 10% per-trade cap); a wide order book drives Kelly negative and the pair is skipped. Kelly's payoff-per-dollar term divides by the cash actually at risk — both legs' cost **plus** the taker fees, since a losing pair forfeits the fees too — so a positive Kelly fraction means positive expected value under the continuous fee approximation the gate prices with. That approximation sits slightly below the ceiling-rounded fee the trade is actually charged, so a pair right on the boundary can still be a few tenths of a cent EV-negative at single-digit contract counts; the separate "profit if won must be positive" check bounds that residual. Because a pricier later contract is normal term structure, far more time-series candidates qualify than before. `k` is no longer only a hand-set guess — it is now *measurable* against settled history: see [Backtest](#backtest) for `--interval-discount` and the dashboard's empirical-`k` report. The live bot reads `k` from the saved live defaults (through the run's one `config.LiveSettings`, which hands the sizer and the scanner's depth bound the same `k`) unless `main.py`'s own `--interval-discount` overrides it for one run — see [Live trading toggles](#live-trading-toggles); nothing writes the measured value back on its own. With per-category k on (DR-81; see `docs/claude/known-gotchas/per-category-k.md`), each pair is sized, added to and trimmed instead at the `k` a table saved with the live defaults (or given with `--category-k` for one run) gives its Kalshi category in the band of its mid spread, the run's own `k` kept but unused; a pair whose series Kalshi's category listing lacks gets no `k` and is neither bought, added to nor trimmed, and the scanner's depth bound reads the smallest `k` in the table. A command-line backtest builds such a table from its own candidates by default (`--no-category-k-sweep` skips it; see [Backtest](#backtest)) and, when 100 of them have settled before its last Monday, runs the option four ways: from the first Monday by which 100 had settled, each Monday reads a table built only from the candidates settled before it, and the Mondays before that read the table built from every candidate. It keeps the table and those results in its saved run (`BacktestSweep.category_k`); the backtest page shows the table and its forecast scores in its Per-category k Table section, and when the four runs exist the build that writes the page also writes the table beside it as `k_table.json`, which no live run reads: a live run takes a table only from its saved defaults or `--category-k`.
- **Trade log.** `trade_log.xlsx` keeps its 18 columns, but new workbooks head the count columns "x — A leg" / "y — B leg", the cost column "Total Cost incl. fees ($)" (the value is fee-inclusive in every workbook — only the header is new, and every row's Notes carries `fees=$x.xx` so a row under an old header is still readable) and the profit column "Profit if won ($)" (an existing workbook keeps its old header row) and every row's Notes cell is prefixed `[<pair_type>: <SIDE_A> A / <SIDE_B> B[ nB=…] fees=$x.xx[ adds to N held]]` so the side traded on each market is explicit (the last part only on a trade that adds to a pair the account already holds, which the pairs table marks "(adds to N held)" too). For time-series rows the "nA (NO ask)" column is the earlier contract's best NO ask as the scan read it, for reference only — the traded NO price is the `nB` in the Notes prefix, and the column is not the book quote the forecast reads (only the "Trade computed" log line prints the mid spread). The dev-simulation candidates sheet gains an "nB (NO ask)" column, and the live pairs table logged by `main.py` gains an "nB (NO)" column and labels its profit column "Profit (win)". The Excel log's market cells now carry each leg's outcome label alongside the title, and the pairs table shows that label in its own "Outcome A"/"Outcome B" columns — its market cells are cut at 40 characters, so on any title that runs past that — which the daily families this exists for all do — the appended label is the first thing lost, and two strikes of one family share a title and would otherwise render identically.
- **Backtest.** Each `BacktestTrade` records `entry_nB`; a time-series trade's profit is negative only in the in-between outcome. Any candidate whose settlement violates the cumulative-deadline premise (earlier YES, later NO) is skipped rather than paid, and the run logs one warning with the count. Since the wording check landed, that counter is a backstop rather than the only signal — the backtester refuses a snapshot pair up front through the same helper the live scanner uses — so expect it at or near zero. DR-72 widened what a non-zero count is read as: most likely a wording false negative (a snapshot or "before \<date\>"-worded recurring window read as cumulative), but also possibly legs ordered on an early REALIZED close (cross-event pairs only — a same-event ladder is ordered on its stated deadlines), or strike-blind grouping on a cache without subtitles — the warning names all three rather than pointing at one. Each run also logs, and the dashboard renders, how its eligible markets are worded: how many are worded as a cumulative "by \<date\>" deadline, how many are snapshots, and how many carry no deadline wording the classifier recognises — reported as a verdict only when the three counts actually sum to the corpus, otherwise as raw counts with no claim attached. Existing backtest caches need no refresh.
- **Not updated.** `kalshi_bot_flowchart.pdf` predates this change (it shows the old `|pA − pB|` filter) and has not been regenerated (it also still draws the same-title pair search, the step that merged those pairs with the time-series ones, and the same-title pairs' fixed 95% chance in Kelly sizing, none of which the bot has now); `BUG_SWEEP_FINDINGS.md` is a dated record and is left as-is.
- **Calibrating `k` from settled history (shipped 2026-09).** `backtest.py --interval-discount K` overrides `k` for one backtest run (the live bot is untouched — it prices at its run's `config.LiveSettings`, built from the saved live defaults, or `main.py`'s own `--interval-discount` for one live run, neither of which a backtest can reach); the backtest also measures the *empirical* `k` — the realised in-between rate divided by the mean market-implied gap at the midpoints (the mid spread, the same quantity the forecast multiplies by `k`, so the two compare directly; a `k̂` recorded before DR-78 divided by the YES-ask gap `pB − pA` instead, and is not comparable), pooled and per deadline-gap bucket — logs it, and reports it in the dashboard's "Interval Discount (k) Calibration" section, whose equity curve and per-`k` table follow the page's filter bar: its `k` select switches them between every `k` in the swept grid (`--no-sweep` to skip the extra re-simulation passes), and its size cap between every per-trade cap, always at the primary spread band and with the tier floors on. The section after it breaks the same `k̂` down by Kalshi category, by tag or by spread band, following the page's filter bar, and two cards in the Portfolio Performance section show the `k̂` of the band and of the trades the category and tag ticks leave and `k̂ − k` against the `k` selected (red when the sizer sized too big). A small grey line under the `k̂` card gives its 95% confidence interval (`config.KHAT_CONFIDENCE_LEVEL`), counting each event once, since the rungs of one ladder settle together; it reads "95% CI: —" when there are fewer than two events, none settled in between, or no `k̂` to show. This is a recommendation only: nothing writes the measured value back to `config.py`. That same section now opens with the run's **outcome-label coverage** — how many of the run's eligible markets carried the `subtitle` the backtest's grouping key is built from. It is shown on every run, so a clean run is confirmable rather than merely unwarned; below `config.BACKTEST_OUTCOME_LABEL_WARN_FRACTION` it becomes a red banner beside the `k̂` card (and a one-line notice at the top of the page), because a cache written before the 2026-08-14 outcome-label ingest fix groups strike-blind and makes every figure on the page describe a different strategy from the shipped one. The remedy it names: delete `backtest_cache/archive_days/` and `backtest_cache/live_days/`, then re-run with `--no-cache` — `--no-cache` alone does not refresh the day slices. Fractional-contract sizing remains deferred. Note that since the cumulative-deadline wording rule shipped, the **cross-event** time-series leg has rarely formed a pair (same-event deadline ladders are the population that trades, on by the 2026-09-26 decision — see above). It was not dormant: on 2026-10-04 a live run bought one weekly "What will Trump say this week?" pair, two weeks of one series. Two events of one series sharing an event title are now refused (the one-series rule), so the cross-event leg pairs only markets of two different series, and a recurring window listed by two different series still passes. A backtest's cross-event candidates are now almost none (29 of 2,359 pairs on the settled cache), so a pooled `k̂` measured on a pre-rule cache should not be trusted (see the cumulative-deadline gotcha in `docs/claude/known-gotchas/time-series-pairing.md`).

---

## Architecture

### Module Dependency Graph

```
secrets.json + PEM key
        |
        ↓
config.py (constants), _http.py (retry + raw-response fetch + one-line error text)
  — config.py imports no other project module; _http.py imports config.py only —
        |
        ↓
    auth.py, scanner.py
        |
        ↓
    strategy.py
        |
        ↓
    reporter.py
        |
        ↓
    trader.py ──→ auth.py (also imports read_shard_balances directly)
        |
        ↓
    main.py  (orchestrates live trading pipeline)
    scheduler.py (hourly daemon, 01:00-23:00 Pacific → calls main.py as a subprocess,
                  then, when that setting is on, data_pull.py as another)

    run_lock.py — imports config.py only; main.py takes its machine-wide
    lock for a production run that sends orders, and v2_probe.py for each
    step, scheduler.py reads its
    record of the run holding it, defaults_server.py checks it before
    it offers a real-money run, and data_pull.py stops while it is held

    memory_use.py — imports the standard library only; main.py,
    backtester.py, pair_db.py and data_pull.py log their "Peak RSS" memory
    lines through it, and model_lab.py reads its peak memory there

    config.py, historical.py, run_lock.py, keep_awake.py, memory_use.py
                 ──→ data_pull.py   (the hourly data pull: saves settled
                               markets for the backtest; a program of its
                               own, imported by nothing, that loads no
                               trading module)
    config.py ──→ keep_awake.py ──→ backtest.py, data_pull.py   (keeps the Mac
                               awake while a backtest, a page rebuild or a
                               data pull runs)
    config.py, memory_use.py ──→ step_log.py ──→ backtest.py, dashboard.py
                               (each step's time, peak memory and free disk
                               space in the backtest's log)
    config.py, memory_use.py ──→ parallel.py ──→ dashboard.py, backtest.py
                               (the worker processes the dashboard's Rebalance,
                               "Skip if closing within" and Sell menus are
                               simulated in)
    config.py, parallel.py ──→ resume.py ──→ dashboard.py, backtest.py
                               (keeps each finished cell of those menus until
                               the page is written)


    historical.py ──→ backtester.py ──→ dashboard.py
                            |
                    backtest.py (CLI entry) ──→ auth.py (read_account_balance:
                                                 the starting balance when
                                                 --balance is not given)

    historical.py ──→ treasury.py  (downloads the 8-week Treasury bill's auction
                                     yields for the backtest dashboard's Sharpe/
                                     Sortino risk-free rate; reuses historical.py's
                                     CACHE_DIR/_load_json_cache/_save_json_cache/
                                     _exception_summary idioms. Reporting only —
                                     no order-path module imports it;
                                     live_portfolio.py and live_dashboard.py,
                                     which only read, do: the Live trading
                                     tab's Sharpe/Sortino subtract it too.
                                     treasury.py → dashboard.py: every
                                     Sharpe/Sortino subtracts its per-day
                                     yield — a strategy curve's on its capital
                                     in open trades only; treasury.py →
                                     backtest.py: load_risk_free_rates() hands
                                     the yields to generate_dashboard)

    historical.py ──→ depth_model.py  (the backtest's order-book depth model: it
    scanner.py ──→ depth_model.py      saves snapshots of live books, fits a table
                                       of how many contracts rest near the best
                                       bid and builds a synthetic book from it;
                                       it also imports config.py and _http.py,
                                       reads with GETs only and never places an
                                       order. Backtest only: no live module
                                       imports it; backtester.py and
                                       backtest.py do)

    historical.py ──→ market_details.py  (the backtest's side data: each market's
                                          extra fields, every trade of each pair
                                          market and the checks that the candles,
                                          trades and totals agree; it also
                                          imports config.py and _http.py, reads
                                          with GETs only and never places an
                                          order. Backtest only: no live module
                                          imports it; backtester.py does)

    historical.py ──→ eda.py  (counts what backtest_cache/ holds: each archive
    scanner.py ──→ eda.py      and live day slice is summarised once into a
    glossary.py ──→ eda.py     small file under backtest_cache/eda_days/ and
                               the summaries are merged; scanner.py's
                               event_series, deadline_profile and
                               stated_deadline sort combos and deadline
                               wording; eda.py then draws the Data page
                               (eda_dashboard.html) with plotly, imported
                               only when the page is built, and ends it with
                               the Data page's Terms. Reporting only: it
                               imports no order-path module, and only
                               backtest.py imports it, to rebuild the page
                               after each backtest)

    eda.py ──→ backtest.py  (build_eda_page, after the backtest page, on a
                               full run and on --dashboard-only, unless
                               --no-eda)

    glossary.py ──→ dashboard.py  (the dictionary of the dashboards' scores:
                               a Terms link under the page title and a Terms
                               section after the last section, listing the
                               terms tagged for the backtest page; eda.py
                               does the same for the Data page and
                               pair_page.py for the Pairs page and
                               model_page.py for the Models page. Standard
                               library only; reporting only)

    historical.py ──→ pair_features.py  (historical.py's rule for a usable
    scanner.py ──→ pair_features.py      candle YES ask, usable_candle_ask,
                                         and scanner.py's order of two stated
                                         deadlines, same_event_ladder, the
                                         order the live finder and the
                                         backtest share)

    config.py ──→ pair_features.py ──→ pair_db.py  (the pair database,
                               pair_data.sqlite: settled time-series pairs,
                               one row per pair per hour. pair_features.py
                               names the columns, says what each means and
                               works each one out from the contracts' hourly
                               candles; besides config.py it imports only
                               historical.py and scanner.py, never the
                               backtester, the depth model or a dashboard.
                               pair_db.py makes the tables and views, writes
                               a whole database from a list of potential
                               pairs (write_pair_data: into a temporary file
                               that replaces the old database only once it
                               is complete) and opens a database read-only;
                               from the package it imports config.py,
                               pair_features.py and memory_use.py (the
                               writer's peak memory) only, never the
                               backtester. Only pair_db.py, pair_page.py,
                               model_lab.py (both below) and the tests
                               import pair_features.py, and only
                               backtester.py, backtest.py (both below),
                               pair_page.py, model_lab.py and the tests
                               import pair_db.py)

    pair_db.py ──→ backtester.py  (PotentialLeg and PotentialPair:
                               backtester.potential_pairs makes the pair
                               database's list of potential pairs out of
                               them; pair_db.py never imports backtester.py)

    backtester.py, pair_db.py ──→ backtest.py  (every full backtest run
                               rebuilds pair_data.sqlite before it trains
                               the models and runs its sweep:
                               _refresh_pair_data hands potential_pairs'
                               list to pair_db.write_pair_data, the one
                               place the two meet; --no-pair-data skips
                               it and --pair-data-only does nothing else)

    pair_db.py, pair_features.py, glossary.py ──→ pair_page.py  (the Pairs
                               page: pair_page.py opens the pair database
                               read-only through pair_db.py, takes the hourly
                               columns' names from pair_features.py, draws
                               what the database holds with plotly, imported
                               only when the page is built, and ends the page
                               with the Pairs page's Terms from glossary.py.
                               Reporting only: it writes pair_data_page.html
                               and nothing else, imports no order-path module,
                               and only backtest.py imports it, to build the
                               page after each backtest. The live dashboard
                               serves that page as its Pairs tab, without
                               importing pair_page.py)

    pair_page.py ──→ backtest.py  (build_pair_page, after the backtest page
                               and the Data page on a full run and on
                               --dashboard-only, and right after the rebuild
                               of --pair-data-only, unless --no-pair-page; it
                               is drawn with the run's own k, or the
                               backtest's default k after --pair-data-only)

    model_page.py ──→ backtest.py  (build_model_page, last: after the backtest
                               page, the Data page and the Pairs page on a
                               full run and on --dashboard-only, unless
                               --no-model-page; it draws the model results
                               the run's sweep holds (the saved run's, after
                               --dashboard-only) with the run's Treasury bill
                               yields; --pair-data-only builds no Models page)

    backtester.py ──→ model_page.py  (the Models page builder: build_model_page
    dashboard.py ──→ model_page.py    turns backtester.ModelResults into one
    glossary.py ──→ model_page.py     self-contained HTML file. model_page.py
    treasury.py ──→ model_page.py     reads the results' classes and
                                      model_results_problems from backtester.py,
                                      the money figures (_point_kpis) from
                                      dashboard.py, the Terms link and section
                                      from glossary.py and the Treasury bill
                                      yields' class from treasury.py, and
                                      draws charts with plotly, imported
                                      inside one function, not at the top of
                                      the module (dashboard.py loads plotly
                                      anyway). Reporting only:
                                      it imports no module that places orders,
                                      serves a dashboard or trains a model.
                                      Only backtest.py imports it, to
                                      build the page after each backtest.
                                      The live dashboard serves the file it
                                      writes as its Models tab, without
                                      importing model_page.py)

    config.py, historical.py, pair_features.py, scanner.py ──→ model_live.py
                              (live model scoring: it loads the one pinned
                               model file, checked with config.check_model_pin
                               and its fingerprint (load_pinned_model),
                               rebuilds each live pair's row for the last
                               whole hour exactly as the pair database
                               stores one (build_row, through
                               pair_features.py, from each market's
                               historical.recent_candles), and gives a pair
                               the model's chance of paying (score_pairs for
                               pairs to buy or add to, HeldScorer for a held
                               pair's Kelly trim). It imports joblib, and
                               through it the model libraries, only inside
                               load_pinned_model. main.py imports it and
                               loads and scores only in a dev run or a
                               production dry run in model mode; model_lab.py
                               imports it for forecast, the one rule that
                               reads a model's forecast)

    config.py, model_live.py, pair_db.py, pair_features.py, memory_use.py ──→ model_lab.py
                              (model training, run by every full backtest
                               run and as python3 -m
                               kalshi_betting.model_lab: it opens the pair
                               database read-only through pair_db.py, checks
                               its input columns against pair_features.py,
                               trains four kinds of model and tests them
                               month by month, and writes the model files,
                               their manifest and the kept forecasts into
                               models/. It imports scikit-learn, XGBoost
                               and joblib only inside the functions that
                               use them. No live module imports it.
                               config.py's read_model_manifest and
                               check_model_pin read what it writes with the
                               standard library only; its --show-pins
                               and defaults_server.py call them)

    model_lab.py ──→ backtester.py  (the Models page's results: a backtest
                               handed a training run reads its kept
                               forecasts (daily_forecasts, scored_rows),
                               the one would-buy rule (would_buy) and the
                               forecast scores (forecast_metrics), importing
                               model_lab.py only inside the functions that
                               read it; model_lab.py never imports
                               backtester.py)

    model_lab.py ──→ backtest.py  (every full backtest run trains the four
                               models with train_in_process, in a separate
                               process, after the pair database's step and
                               before its sweep, and hands the sweep the
                               training run, or why there is none, for the
                               Models page's results; --no-models skips it,
                               and a failed training is one WARNING. Only
                               backtest.py and model_lab.py's own command
                               line start a training)

    (historical.py also imports auth.py's build_client for its own client
     builders, _http.py directly for its raw signed GETs, and scanner.py's
     event_series so the event-title lookup budget's combo test agrees with
     the one-series rule, and its event_fee_override so the backtest reads an
     event's fee multiplier override as live ingest does; main.py ──→ historical.py for load_series_categories,
     series_labels and infer_category, and dashboard.py ──→ historical.py for
     series_labels — the one rule that files a pair under a Kalshi category
     and tag, so the live category/tag filter, and the run result's category
     and tag, file a pair where the dashboard's Exclude categories and Exclude tags
     menus file a trade of the same event, and main.py also reads historical.py's
     load_series_fee_multipliers and series_ticker, for each market's listed fee
     multiplier, and listed_category, which files each pair under its Kalshi
     category for per-category k; backtester.py ──→ historical.py for
     load_event_fee_overrides and load_event_facts (each pair market's event
     fee override and report-only settlement facts, read and cached), and
     for listed_category, the one rule per-category k files each k-hat
     observation and each candidate by (the rule a live run files a pair by);
     backtester.py
     also imports scanner.py's time_series_group_key — the one definition of
     the time-series grouping key, title plus outcome label, shared with the
     live scanner — event_series, the one definition of an event's series
     identity so the one-series rule can never disagree, and
     same_event_title, the one definition of that rule's event-title test, plus
     deadline_profile/cumulative_deadline_pair, the one
     definition of what makes a pair a cumulative-deadline pair,
     deadline_pair_refusal and its REFUSED_SNAPSHOT/REFUSED_NO_STATED_DEADLINE/
     REFUSED_SAME_DEADLINE constants (the one definition of WHY a candidate is
     refused, DR-72), cross_event_deadline_check (the one check of a pair on
     two events against the deadlines its wording states, SW-09), and
     leg_sides so
     settlement pays by the side each leg bought; and, to size each trade, scanner.py's _enrich_pair and
     strategy.py's compute_trade — the live sizing code — over a synthetic
     book that depth_model.py's book builds, and a sale walks the bid
     ladder its bid_ladder builds; backtest.py ──→ depth_model.py
     for load_depth_model)

    seller.py — imports config.py, scanner.py and historical.py only (never
    backtester.py, depth_model.py, trader.py, strategy.py, reporter.py or
    main.py); main.py alone imports it (plan_sales: which held positions the
    take-profit rule sells, before any purchase; and, with rebalancing on,
    plan_trims right after it: which held pairs, and lone legs, to sell part of; and
    plan_add_ons once the held pairs are found: which of them may be added
    to), and
    trader.py and reporter.py read its plans by their fields without
    importing it

    v2_probe.py — standalone, human-run verification CLI; imports
    auth.py/config.py/_http.py/run_lock.py/scanner.py/trader.py, imported by NOTHING
    in the pipeline

    defaults_server.py — standalone, human-run (started by
    start_dashboard.sh at the repo root, beside live_dashboard.py); imports
    config.py and run_lock.py only, imported by NOTHING (the local pages that
    save live_defaults.json and start live trading runs — main.py, each as
    its own process; the live dashboard's Trading, Scheduler and Run tabs show
    its trading page, scheduler page and run pages in frames)

    live_portfolio.py — reporting only, for the Live trading tab: reads the
    account with read-only GETs (through historical.py's _historical_get) and
    the bot's trade log (reporter.py's PROD_LOG_PATH), and works out values
    and statistics (dashboard.py's _sharpe/_sortino, treasury.py's yields);
    also imports config.py, auth.py and _http.py; never the order path
    (trader, main, scheduler, run_lock, defaults_server, v2_probe)

    live_dashboard.py — standalone, human-run, read-only (started by
    start_dashboard.sh): serves the dashboard's tab page and its Live trading
    tab on 127.0.0.1:8766 and the backtest page, the Data page
    (eda_dashboard.html, at /eda/), the Pairs page (pair_data_page.html,
    at /pairs/) and the Models page (model_dashboard.html, at /models/) on
    127.0.0.1:8767, and shows
    defaults_server.py's pages (127.0.0.1:8765) in frames as its Trading,
    Scheduler and Run tabs; imports config.py, live_portfolio.py,
    historical.py, treasury.py and _http.py (never eda.py, pair_page.py or
    model_page.py: it only serves the files they write; never
    defaults_server.py: it only points three frames at its addresses),
    imported by NOTHING
```

### Live Trading Data Flow

Step order below is `_run_prod`'s; `_run_dev` skips `get_held_positions`,
`resolve_held_ladders`, `plan_sales`, `get_resting_orders`, `plan_trims`, `sell_positions` (and the sale log and read-back),
`held_pairs` and `plan_add_ons` entirely (no sandbox positions to sell, trim or add to) and so calls `fetch_shard_statuses`
first instead.

```
main.py
  ├─ config.order_api_version_error() — refuse any ORDER_API_VERSION but "v2" (exit 2, right after parsing its arguments)
  ├─ main._resolve_live_settings() — the run's one config.LiveSettings: live_defaults() reads
  │                                   live_defaults.json (the saved live defaults, the run's one read,
  │                                   no config.py fallback), each toggle overridden by its flag when
  │                                   given; the saved defaults are the reference. No file, a refused
  │                                   file or a bad flag exits 2 before logging, the client or any request
  ├─ model_live.load_pinned_model() — model mode only (a pinned model file prices each pair in place of k): every
  │                                   run mode, real money included, loads the pinned file, exit 2 naming the problem
  │                                   when it is missing, changed or refused; before logging, the client or any request
  ├─ run_lock.acquire()            — production without --dry-run only: take the machine-wide live-run lock
  │                                   (~/.kalshi_betting/live_run.lock), held until main() ends; still held by
  │                                   another run after 2 s -> exit 50, before the client or any request
  ├─ main._keep_mac_awake()        — once it holds that lock: start /usr/bin/caffeinate -i -w <its process
  │                                   id>, so the Mac does not idle to sleep until the run ends (when it
  │                                   cannot start: one WARNING, and the run goes on; one ended early: one
  │                                   WARNING as the run ends)
  ├─ auth.build_client()           — authenticate with Kalshi API
  ├─ main._log_live_settings()     — log "Live defaults: <origin>" (the saved file, when and from what),
  │                                   the run's toggles with each departure marked "(default: X)" (a
  │                                   WARNING when a production run submits orders under one), and every
  │                                   live_rule_warnings sentence
  ├─ auth.read_account_balance()   — read each shard's cash and Kalshi's value of the open positions (prod only);
  │                                   size on the portfolio value (cash + positions; cash alone, with a WARNING,
  │                                   when that value cannot be read), spend only the cash, and stop below $50
  │                                   of portfolio value (exit 10); logs "Sizing on portfolio value $X = cash $Y
  │                                   + open positions $Z"
  ├─ scanner.get_held_positions()  — fetch currently-held positions with their sides and costs (prod only);
  │                                   held markets are skipped, bar an exact held pair the run adds to
  ├─ main._checked_positions_value() — keep Kalshi's value of the open positions only if the contracts held
  │                                   can back it (prod only; $1 a contract, over a positions listing read to
  │                                   its end with every count readable; a value of 0 is always kept); else
  │                                   one WARNING: size on the cash alone, and stop if that is below $50
  │                                   (exit 10). A value more than the listed contracts can be worth, or a
  │                                   listing cut short, also means no pair is bought this run (exit 40)
  ├─ scanner.fetch_shard_statuses() — read GET /exchange/status per-shard trading/transfer flags (fail-soft)
  ├─ scanner.inactive_shard_indexes() — derive the trading-inactive shard set from the statuses above
  ├─ historical.load_series_categories() — read Kalshi's /series listing once per run, before the market fetch
  │                                   (prod: fetched again every run, the cached copy only if that fails; dev: the cached
  │                                   copy only); a run stopped below $50 reads none. main._market_exclusion builds from it
  │                                   the test of a market in an excluded category or tag (by its own series)
  ├─ main._markets_always_kept()   — the markets the fetch keeps whatever their price, close or category: every held
  │                                   market and, when a trim or add-on waits on fills, every market the account has
  │                                   traded (the fills are read here, once, for both planners); keeps everything when
  │                                   the positions list was cut short or the fills cannot be read
  ├─ scanner.fetch_open_events_with_markets() — fetch open events + their markets from EVERY exchange shard, tagged; combo (MVE) markets are not read (config.INCLUDE_MVE_MARKETS off) (attaches event titles for grouping; drops markets on trading-inactive shards and, with config.LEAVE_OUT_UNBUYABLE_MARKETS on, the markets the run could never buy: no usable YES ask, closing within "Skip if closing within", or in an excluded category or tag, keeping every market held or traded); the run's one
  │                                   moment for "Skip if closing within" is taken as the fetch returns
  ├─ main._log_shard_coverage()    — audit advertised shards vs ingested markets/funds (reports, never aborts;
  │                                   the empty "Combos" shard is named as not read, not as a gap)
  ├─ historical.load_series_fee_multipliers() — each series' fee multiplier, from the same listing and cache file
  │                                   (read from the file the listing's refresh writes; no request of its own); carried, not yet used for a fee
  ├─ main._attach_fee_multipliers() — set every market's listed fee multiplier (its event's override, else
  │                                   its series'; 1.0, the full fee, when unknown), before the sale block and
  │                                   the finder: every leg's fee and every sale's fee reads it
  ├─ scanner.resolve_held_ladders() — the ladders (events, and questions at any deadline) the held positions
  │                                   are on (prod only): read from the full market list before held markets
  │                                   are dropped, a held market missing from it looked up; one that cannot
  │                                   be identified means no pair is bought this run, and the run exits 40
  ├─ seller.plan_sales()           — with sell_at set (and every held market identified and the positions listing
  │                                   complete; else one WARNING and no sale): judge each exact held pair, and each lone held market whose
  │                                   partner has paid out, by the take-profit rule. The share of potential profit selling it would realize
  │                                   must reach the level at each of three daily checks 24 hours apart: now on the real order book walked
  │                                   for its count, and on each earlier day on the market's last hourly candle bid (any size); with
  │                                   sell_min_days, enough days must also be left before its last market stops trading. One log line per
  │                                   position, and a summary
  ├─ scanner.get_resting_orders()  — with rebalance on and anything held, once every gate below but this one holds: count the
  │                                   orders resting on the account (Kalshi holds their cash outside both its balance and its value
  │                                   of the open positions); one resting, or a list that cannot be read, means one WARNING and no trim
  ├─ seller.plan_trims()           — with rebalance on and anything held (and every held market identified, the positions
  │                                   listing complete, the cash on every shard counted, Kalshi's value of the open positions
  │                                   read, kept and above $0, and no order resting; else one WARNING and no trim): for each exact held time-series pair, and each
  │                                   lone leg whose partner paid out $0, that the take-profit
  │                                   rule did not pick, plan the sale of the part that has outgrown its Kelly share of the portfolio
  │                                   value (the cash plus the larger of Kalshi's value and the held markets' worth at this run's bids),
  │                                   by the backtest's rule (config.kelly_trim_count), on the real order book's bids within 20c of each
  │                                   held side's best bid (a lone leg's partner is read as its settlement price). A pair whose later market closes in
  │                                   fewer than rebalance_min_days_to_maturity days is held back first, before any read. A pair is looked at only
  │                                   once rebalance_wait_days calendar days (1, 2, 3 or 7) have passed since the last fill on either of its markets (a lone leg's: on its
  │                                   own market or a ladder-mate in the run's list; Kalshi's list of the account's fills must reach back that far) and, with
  │                                   min_price_move set, once its price has moved that far, up or down, since that fill. A pair's chance of
  │                                   paying is read at its own k: the run's, or with per-category k on, the k the run's table gives the
  │                                   Kalshi category of market A (a lone leg's partner; historical.listed_category, on the listing read
  │                                   above) in the band of its mid spread; with per-category k on, no listing means one WARNING and no
  │                                   trim, and a pair whose series the listing lacks is not trimmed. In model mode (a production run, real
  │                                   money or dry run) a pair past its wait is priced instead at the model's chance for it
  │                                   (model_live.HeldScorer: its row for the last whole hour before the run started, from the run's one
  │                                   set of candle reads), only while its four asks are within 2c of those the model scored it at; a
  │                                   pair the model cannot score, and every lone leg, is not trimmed. One log line per pair, and a summary
  ├─ trader.sell_positions()       — sell what was planned (the take-profit sales, then the trims) before anything is bought, one
  │                                   position at a time: one reduce-only, immediate-or-cancel order per held market (a pair's second order
  │                                   sized to what the first sold; a trim sells only part of what a market holds, and nothing is sent
  │                                   unless the account still holds what the plan was made on), each sent once and never retried; a dry run
  │                                   sends nothing
  ├─ main._positions_after_sales() / auth.read_account_balance() / main._value_after_sales() — a live run that
  │                                   sold or trimmed reads its positions, its cash and Kalshi's value of what is left again, so its buys are sized on
  │                                   what the sales left (a dry run adds each sale's estimated proceeds to the cash instead). The markets
  │                                   sold stay out of every purchase, a position sold whole frees its ladders again, and a pair trimmed in
  │                                   part stays held, so it is neither bought nor added to. A listing read back cut short, or a
  │                                   value more than the contracts left and those just sold can be worth, means no pair is bought
  │                                   this run (exit 40). Kalshi's value counts only once it has fallen below the
  │                                   value kept at the start; with none kept, the buys are sized on the cash alone
  ├─ reporter.append_to_prod_log() — write the sales to trade_log.xlsx behind a banner of their own, before anything
  │                                   is bought (a dry run: right after the sales; a live run: once the read-back above
  │                                   is done, or at once if it raises)
  ├─ scanner.held_pairs()          — with rebalance on, a complete positions listing, every held
  │                                   market identified and Kalshi's value of the open positions kept (else
  │                                   one WARNING, no add-on): the exact held pairs this run may add to (two
  │                                   held markets alone on one ladder, one YES and one NO of equal size, costs
  │                                   reported) and lone legs (one held market alone on its ladder, its
  │                                   partner paid out), each valued at today's prices and staked at that worth plus
  │                                   the fees paid for it, less any with no room left even at the per-trade
  │                                   cap; their markets stay in, every other held one is dropped.
  │                                   With "Skip if closing within" set (buy_min_days_to_close), a pair or
  │                                   lone leg with a held market closing sooner than that many days (24-hour
  │                                   spans) after the run's moment, or one whose close cannot be read, is
  │                                   taken out first (config.closes_far_enough), before anything is read
  │                                   for it, so its markets stay blocked
  ├─ seller.plan_add_ons()         — with rebalance on and anything to add to: keep only the held pairs (and lone legs)
  │                                   whose later market closes in at least rebalance_min_days_to_maturity days (checked first, before any
  │                                   read), that have waited rebalance_wait_days calendar days (1, 2, 3 or 7) since the last fill on their markets and, with
  │                                   min_price_move set, whose price has moved that far, up or down, since that fill
  │                                   (Kalshi's list of the account's fills and hourly candles, read-only); one log line
  │                                   per pair, and a summary. A pair held back stays blocked like any other held market
  ├─ main._filter_markets_by_category() — take any market in an excluded category or tag (held or traded ones the
  │                                   fetch kept) out of the finder's list, so neither leg of a pair bought is excluded
  ├─ scanner.filter_markets_within_horizon() — optional --max-horizon-days cap (no-op if unset)
  ├─ scanner.filter_markets_closing_far_enough() — "Skip if closing within" (no-op when off): drop every
  │                                   market that closes sooner than that many days after the run's moment, or
  │                                   whose close cannot be read (config.closes_far_enough), so a new pair, and
  │                                   a lone leg's new partner, is bought only when both its markets pass; logs
  │                                   "Skip if closing within N days: kept X of Y markets ...", and one
  │                                   WARNING counting the markets whose close cannot be read. Every sale,
  │                                   trim and add-on step above read the full list, so it holds back
  │                                   purchases only (dev runs apply it too)
  ├─ scanner.find_time_series_pairs()   — time-series pair detection (first refusing any
  │                                        candidate with a market on a held ladder, but
  │                                        the exact held pair it adds to, before
  │                                        the one-best-pair-per-group choice), under the run's
  │                                        config.LiveSettings (the spread rule:
  │                                         pB − pA positive, at least the entry floor,
  │                                         within the band's ceiling; the rule is logged)
  │                                        (both legs must be cumulative "by <date>"
  │                                         deadlines at two different dates, compared
  │                                         as normalized strings — see the note above;
  │                                         a pair on two events must also state two
  │                                         calendar days, where both read, within 30
  │                                         days and in its close order;
  │                                         with TIME_SERIES_SAME_EVENT_LADDERS on, the
  │                                         default by the 2026-09-26 decision, also
  │                                         two dated rungs of ONE event, ordered and
  │                                         gapped on their stated calendar deadlines)
  ├─ main._filter_by_category()     — drop the pairs filed under a Kalshi category the run excludes,
  │                                   or outside its tags (the dashboard's rule: market A's literal
  │                                    series, its category and first tag, via historical.series_labels),
  │                                    on the listing read above (which also files each trade in the run
  │                                    result); a no-op when neither is set; no listing -> no pair, and
  │                                    with any category excluded a pair whose series the listing lacks
  │                                    is not traded either (fail closed)
  ├─ main._with_categories()        — with per-category k on: file each pair kept under the Kalshi category its earlier
  │                                   market's series is listed under (historical.listed_category, on the listing read above;
  │                                   never a guess from the ticker), the row of the run's k table its k is read from; no
  │                                   listing -> no pair, and a pair whose series the listing lacks gets no k and is not
  │                                   bought or added to (one WARNING counts such pairs); with it off, the pairs pass as they came
  ├─ scanner.enrich_with_orderbook_prices() — validate depth; price each pair over the depth one trade's budget (its Kelly share of the portfolio value at the run's k, or with per-category k on at the table's smallest k, never more than the cash) could actually buy; drop a time-series pair with no later YES ask, a crossed book on either market, or a fresh spread the run's rule refuses; record a time-series pair's mid spread from the tops of both books, and the later market's YES asks (read off its NO bids): the sellers an unwind of the NO leg would buy from
  ├─ model_live.score_pairs()      — model mode only: each priced pair's chance of paying from the pinned model, on the pair's row
  │                                   for the last whole hour before the run started, rebuilt from each market's recent hourly candles
  │                                   (historical.recent_candles, each market read at most once, the trims' reads shared) exactly as
  │                                   the pair database stores one; a pair is scored only when both contracts have a quote at most 168
  │                                   hours old and its four asks and their mid spread are within 2c of the books just read, and a pair
  │                                   not scored is not bought or added to (one log line each, with its reason)
  ├─ strategy.compute_trade()      — Kelly sizing per pair, under the run's config.LiveSettings (the per-trade cap, and each pair's own k (strategy.pair_k): the run's k, or with per-category k on, the one the run's table gives the pair's category in the band of its mid spread, or in model mode the one that prices the pair at the model's chance (config.model_interval_discount), a pair given none not sized; the same object enrichment's depth bound read), a time-series pair's chance of profit read from its mid spread (the same at every size; no mid spread, no trade), a fraction of the portfolio value and never more than the cash, at the marginal fill price of the size it settles on, and only over depth the fill-or-kill limit can actually reach, and never more contract pairs than the later market's sellers could buy back within the unwind's 12-cent loss cap at the NO price that size pays (scanner.unwind_reach, DR-80); an add-on to a held pair on its whole position (config.held_pair_fraction, the held pair at its worth today plus the fees paid for it)
  ├─ strategy.select_portfolio()   — greedy portfolio selection spending the cash in whole cents at what each trade's
  │                                   orders can draw at their limit prices; a trade that no longer fits the cash left
  │                                   is shrunk to the largest size that does (skipped only when not one contract pair
  │                                   fits); at most one time-series trade per ladder (none on
  │                                   a held ladder, and none on the ladder of a trade picked earlier in the run;
  │                                   an add-on to a held pair is blocked only by the run's earlier picks)
  ├─ main._log_model_scores()      — model mode only: one line per pair scored (the model's chance and the k that gives it, its
  │                                   row's mid spread, its quotes' ages and how far they moved, whether it was picked) and a summary
  ├─ trader.pre_execution_check()  — re-fetch order books, drop pairs whose prices moved or whose depth is no longer reachable at the limit about to be submitted, counting only the fresh levels that still keep an edge after the fee (a time-series pair also when its later book has no YES ask now, its fresh spread exceeds the band's ceiling, or its later market's sellers could no longer buy the NO leg back within the 12-cent loss cap, which it checks against the NO leg's count and, for a pair that passes, logs); first logs each pair's scanned and fresh leg prices, so a price that moved without dropping the pair still shows in the run log
  ├─ trader.ensure_shard_collateral() — move funds onto the shards the selected legs settle against (prod; dry-run only plans); a transfer accepted with no ID, or not seen to arrive, makes the run exit 20
  ├─ trader.execute_trades()       — submit fill-or-kill orders leg-by-leg to the V2 order endpoint, each leg routed to its own market's shard (parallel across pairs once the first NO fill confirms the V2 order mapping, one at a time before that; if the YES leg does not fill, the NO leg is unwound at any price by a top-of-grid bid, with one follow-up order for whatever its reply says is left; a disproven mapping stops the rest of the run)
  ├─ auth.read_account_balance()   — re-read the post-trade cash for the Excel log (falls back to the pre-trade cash if this read fails)
  ├─ reporter.append_to_prod_log() — write results to trade_log.xlsx, the run's live toggles on its separator row
  └─ reporter.write_run_report()   — with --result-file (production only): write what the run did as JSON, in
                                      main()'s finally, however the run ended once logging was set up (exit code,
                                      the line it stopped or finished on, its cash before and after and the
                                      portfolio value it sized on, whether it began sending orders,
                                      each sale's outcome, each pair's outcome and Kalshi category and
                                      tag, warnings, any error), before the live-run lock is released
```

### Backtest Data Flow

```
backtest.py (CLI)
  ├─ historical.build_historical_client()    — prod API client for archives
  ├─ historical.build_prod_live_client()     — prod API client for recent data
  ├─ auth.read_account_balance()             — without --balance: the starting balance is the
  │                                             account's value now (cash on every shard + Kalshi's
  │                                             value of the open positions; the cash alone, with a
  │                                             WARNING, when that value is unreadable). One
  │                                             read-only GET; a read that fails or comes to
  │                                             nothing stops the run (exit 1) before the fetch
  ├─ depth_model.load_depth_model()          — fits the depth table from every saved order-book snapshot
  │                                             (python3 -m kalshi_betting.depth_model snapshot saves
  │                                             one: read-only GETs); never raises; with none usable it
  │                                             returns None and every trade fills at the top of the
  │                                             book. Handed to run_backtest_sweep(depth_model=)
  ├─ historical.load_series_categories()    — Kalshi's /series listing, fetched once (never
  │                                             raises): handed to run_backtest_sweep(series_categories=),
  │                                             which files each candidate of per-category k's tables
  │                                             by it (read only with per-category k on), and to
  │                                             generate_dashboard, which files each trade by it
  ├─ historical.load_series_fee_multipliers() — each series' fee multiplier from the same listing:
  │                                             handed to run_backtest_sweep(fee_multipliers=), which carries
  │                                             it (no backtest fee reads it yet)
  ├─ backtest._refresh_pair_data()           — rebuilds the pair database, pair_data.sqlite (every potential
  │    │                                        time-series pair settled since 2024-01-01, hour by hour),
  │    │                                        unless --no-pair-data; --pair-data-only runs the two clients,
  │    │                                        the two series reads above and this, then stops (exit 0 when
  │    │                                        it was written, 1 when not). A failure is one WARNING: the old file
  │    │                                        stays, and the run goes on with its exit code unchanged. So does a
  │    │                                        refused build: a list with no pair, a candle fill that missed more
  │    │                                        than 5% of its markets, or a build that would keep fewer than 90%
  │    │                                        of the old file's pairs (pair_db.stored_pair_count counts them)
  │    ├─ backtester.potential_pairs()       — the database's list: the shared pair search
  │    │                                        (_search_settled_pairs) over the database's own corpus
  │    │                                        (its own cache file, tagged pair-data-v1), then its markets'
  │    │                                        candles fetched into the candle cache, both with the run's
  │    │                                        own use_cache (so --no-cache puts the list together again
  │    │                                        and fetches its candles again too)
  │    └─ pair_db.write_pair_data()          — the whole database, written into .pair_data.sqlite.<pid>.tmp
  │                                             beside it and swapped in only once complete (and only when
  │                                             it keeps at least min_pairs pairs)
  ├─ backtest._train_models()                — trains the four models on the pair database on disk, unless
  │    │                                        --no-models: model_lab.train_in_process() runs the training
  │    │                                        in a separate process (its memory freed before the sweep),
  │    │                                        writing models/ and kalshi_model_lab.log; one INFO line
  │    │                                        before (which database) and one after (minutes, months
  │    │                                        trained and reused, peak memory). Returns the training run,
  │    │                                        or one line saying why there is none (no database file, a
  │    │                                        failed training, another training run writing models/): one
  │    │                                        WARNING, and the run goes on with its exit code unchanged
  │    └─ handed to run_backtest_sweep(model_run=) below (None with --no-models)
  ├─ backtester.run_backtest_sweep()         — run_backtest() is the plain two-tuple wrapper other callers use
  │    ├─ _prepare_candidates()                   — band- AND k-independent; runs once no matter how many
  │    │    │                                        bands or k's are simulated; its steps from the fetch
  │    │    │                                        through the fee overrides are _search_settled_pairs(),
  │    │    │                                        which the pair database's list (potential_pairs) shares
  │    │    ├─ historical.fetch_all_settled_markets() — market metadata, returned as a SettledCorpus
  │    │    │     │                                    (streams settled_markets_*.jsonl.gz on every walk;
  │    │    │     │                                    a cache from an earlier UTC day is extended
  │    │    │     │                                    through today, and with --latest-data one from
  │    │    │     │                                    earlier today; a legacy .json is re-assembled)
  │    │    │     ├─ prefilter=_can_ever_enter        — drop never-tradeable markets during assembly;
  │    │    │     │                                    the log reports the window's settled records
  │    │    │     │                                    beside the eligible ones it kept
  │    │    │     ├─ open_day/<day>.json.gz          — today's markets so far, when the hourly data
  │    │    │     │                                    pull saved them: only what settled since is
  │    │    │     │                                    downloaded (never read with --no-cache)
  │    │    │     └─ assembly walk A / walk B         — both stream the day slices (unfiltered) and
  │    │    │                                          the current day (spooled to an anonymous temp
  │    │    │                                          file, prefiltered as it arrived) lazily
  │    │    │                                          through one merge generator: A counts — the
  │    │    │                                          kept markets, and the settled records the
  │    │    │                                          prefilter or the dedup removed — and
  │    │    │                                          collects event tickers for title resolution,
  │    │    │                                          B patches titles and writes the cache, the
  │    │    │                                          counts in its meta — the corpus is never held
  │    │    ├─ _index_eligible_keys()                 — walk 1: count, re-check the prefilter (a no-op on a
  │    │    │                                           fetched corpus, which says so), census, hash each
  │    │    │                                           market's time-series grouping key
  │    │    ├─ _materialize_groupable()               — walk 2: keep only eligible markets sharing a key with
  │    │    │                                           another (the rest form single-member groups, which the
  │    │    │                                           grouping drops) — then group those on the time-series
  │    │    │                                           key and extract the time-series pairs (the backtest
  │    │    │                                           looks for no other kind)
  │    │    ├─ historical.load_event_fee_overrides()  — each pair market's event's fee multiplier override,
  │    │    │                                           which takes the place of its series' multiplier (cached,
  │    │    │                                           backtest_cache/event_fee_overrides.json; one read-only
  │    │    │                                           GET of /events/{ticker} for each new event, at most
  │    │    │                                           EVENT_COMPETITION_MAX_LOOKUPS a run); an event not read
  │    │    │                                           is charged the full fee
  │    │    ├─ historical.fetch_candlesticks()        — hourly price series per ticker (parallel across tickers;
  │    │    │                                           each from the later of --start-date and the market's own
  │    │    │                                           open; a window over the 5,000-candle cap is paged; a
  │    │    │                                           market settled after the archive cutoff from Kalshi's
  │    │    │                                           live endpoint, any 404 retried on the other endpoint);
  │    │    │                                           each worker keeps only the candles inside its request's
  │    │    │                                           window (_candles_in_window, so a wider cached file gives
  │    │    │                                           only the request's hours), then checks their full
  │    │    │                                           records' candle order
  │    │    ├─ market_details (pair markets)           — their full records (backtest_cache/market_details.jsonl.gz,
  │    │    │                                            100 tickers a request; settled records appended),
  │    │    │                                            then each market's trades (cached when read to the
  │    │    │                                            end and adding up to the market's volume), checked
  │    │    │                                            against its details and candles and reduced to a
  │    │    │                                            small summary; logged as coverage lines, one
  │    │    │                                            WARNING if some trades could not be read, and one
  │    │    │                                            `Integrity check` line per check, plus one line
  │    │    │                                            for Kalshi's own crossed candles (a data anomaly,
  │    │    │                                            not a failure). Carried, never read to decide a trade
  │    │    └─ load_event_facts (pair markets' events) — report only: each event's settlement
  │    │                                                 sources and mutually_exclusive flag (cached,
  │    │                                                 backtest_cache/event_facts.json); two always-logged
  │    │                                                 `Report only — ...` lines count the time-series
  │    │                                                 pairs whose rules texts differ beyond their dates and
  │    │                                                 the same-event ladders that are option sets; carried
  │    │                                                 as BacktestSweep.extra_data_report for the page's
  │    │                                                 `Extra data:` header line
  │    └─ _sweep_from_candidates()
  │         ├─ _entries_for_band()            — k-independent; records every qualifying Monday of each
  │         │                                    pair; one time-series _find_entry() pass per band:
  │         │                                    every band of SPREAD_BAND_SWEEP_FLOORS x CEILINGS (plus the
  │         │                                    primary if it is off-grid) by default — only the no-band pass
  │         │                                    scans every pair, the rest rescan the pairs that entered
  │         │                                    there — or the primary band alone with --no-band-sweep;
  │         │                                    with the band sweep, again with the tier floors off
  │         │                                    (tier_floors=False) for every band a deadline-gap tier
  │         │                                    binds at (floors 0 / 0.20 / 0.25), from its own no-band
  │         │                                    pre-pass; a pair that is not time-series is refused,
  │         │                                    with one WARNING. "Skip if closing within" (7 days
  │         │                                    by default; --buy-min-days-to-close N or
  │         │                                    --no-buy-min-days-to-close for one run) is each
  │         │                                    Monday's last test: a checkpoint less than that many
  │         │                                    days before either market's close (its scheduled
  │         │                                    close, else 00:00 UTC of its wording's last day,
  │         │                                    never the recorded close) is skipped, through
  │         │                                    config.closes_far_enough; one line counts what it
  │         │                                    removed in the run's own pass. With the close
  │         │                                    family (default, not with --no-close-sweep), then
  │         │                                    once more per other "Skip if closing within"
  │         │                                    choice (off, 3, 7 or 14 days but the run's own):
  │         │                                    on a band sweep at every band, and at the binding
  │         │                                    bands with the tier floors off (tier-off family),
  │         │                                    rescanning only the pairs that entered at the
  │         │                                    no-band band with no minimum; on a single-band
  │         │                                    run, one full scan of its band per choice. With
  │         │                                    per-category k (default, not with
  │         │                                    --no-category-k-sweep), its own entries (tier floors
  │         │                                    off, band 0-1, "Skip if closing within" off): the
  │         │                                    close family's tier-off no-band entries at "off",
  │         │                                    else the tier-off family's no-band entries when the
  │         │                                    run's own choice is off, else one more full scan
  │         │                                    (one INFO line says so)
  │         ├─ _interval_calibration()        — empirical k_hat per band, from that band's k-independent entries
  │         │                                    (in-between rate / mean mid spread at each pair's first
  │         │                                    qualifying Monday; and per binding band with the tier
  │         │                                    floors off)
  │         ├─ _simulate_at_discount()  — once per (band, k[, population]): Kelly gate (a time-
  │         │                              series Monday forecast at its mid spread, and skipped
  │         │                              when either market's quote is crossed; a pair keeps
  │         │                              every Monday it passes on; a record of any type but
  │         │                              time-series is refused before it is scored, with one
  │         │                              WARNING), a Monday-by-Monday cash walk that sizes
  │         │                              each Monday on its portfolio value (cash + open trades
  │         │                              at market) and the cash left, through _size_trade: the
  │         │                              live scanner._enrich_pair and strategy.compute_trade
  │         │                              over a modeled order book (a market with no volume data
  │         │                              that Monday, or no depth model, fills at the top of the
  │         │                              book), so a trade pays the average price over the levels
  │         │                              it walks and is shrunk to the cash left, trades each
  │         │                              pair at most once
  │         │                              (only the Rebalance family below adds to a pair it still
  │         │                              holds) and holds at most one open time-series trade per
  │         │                              ladder (a ladder frees up once its market has paid out; a
  │         │                              time-series pair skipped one Monday is tried again on
  │         │                              its next passing one), P&L from outcomes,
  │         │                              _build_equity_curve() — the scenario explorer's
  │         │                              band x k x {all, time_series, ladder, cross} grid and
  │         │                              its tier-floors-off twin at the binding bands come from
  │         │                              repeating this call, never from slicing a joint run;
  │         │                              every one of them at the run's own per-trade size cap
  │         │                              (config.BUDGET_FRACTION, through config.pair_size_cap,
  │         │                              as live sizing caps it)
  │         ├─ CapSweep (default; not with --no-cap-sweep) — every other per-trade size cap of
  │         │                              SIZE_CAP_SWEEP over the tier-on grid, and a second
  │         │                              one (tier_floors=False) over the tier-floors-off
  │         │                              twin, each seeded from its own grid's points,
  │         │                              none of them simulated here: each (band, k) cell
  │         │                              is simulated through
  │         │                              _simulate_at_discount(size_cap=) only when a report
  │         │                              reads it, and caps at or above a point's peak Kelly
  │         │                              fraction (over a walked book, and at or above its
  │         │                              cap_free_from too) share one simulation
  │         ├─ RebalanceSweep (Rebalance family; default, not with --no-rebalance-sweep) — the
  │         │                              same grid again, with every simulation both adding to
  │         │                              held pairs and selling them down to their Kelly size
  │         │                              (_simulate_at_discount(add_to_held=True,
  │         │                              trim_to_kelly=True), never one without the other),
  │         │                              tier floors on and off, the "all" population only, every
  │         │                              day (the run's quotes then hold a checkpoint each day:
  │         │                              held pairs checked for a trim daily, a day between two
  │         │                              Mondays adding only to a pair already held; new pairs and
  │         │                              take-profit sales on Mondays alone); no
  │         │                              eager point exists, so each cell is simulated only when
  │         │                              a report reads it, ending its curves on the day its
  │         │                              eager twin's ended; unless --no-move-sweep, also at
  │         │                              every minimum price movement of config.MIN_PRICE_MOVES
  │         │                              (5c to 95c: add to or trim a pair only once its total
  │         │                              price has moved that far, up or down, since the last
  │         │                              trade on it), a minimum that changes nothing reusing
  │         │                              the run it repeats (RebalanceSweep.move_grid, SameMove);
  │         │                              unless --no-maturity-sweep, also at each "Rebalance
  │         │                              until" choice (1 and 7 days before maturity) and every
  │         │                              minimum, a choice that changes nothing reusing the run
  │         │                              it repeats (RebalanceSweep.maturity_grid,
  │         │                              SameMaturity), which the page's "Rebalance
  │         │                              until" select shows; unless --no-wait-sweep, also at
  │         │                              each other wait after a trade (1, 2 and 3 days beside
  │         │                              the run's own 7), every choice and every minimum, a
  │         │                              wait that changes nothing reusing the run it repeats
  │         │                              (RebalanceSweep.wait_grid, SameWait), which the page's
  │         │                              "Wait after a trade" select shows
  │         ├─ CloseSweep (the other "Skip if closing within" choices; default, not with
  │         │                              --no-close-sweep) — each choice but the run's own,
  │         │                              over its own entries, the same grid, tier floors on
  │         │                              and off, the "all" population only, never adding,
  │         │                              trimming or selling; each cell simulated only when a
  │         │                              report reads it, ending its curves on the day its
  │         │                              eager twin's ended (the dashboard build packs each
  │         │                              choice's chunks; the bar's "Skip if closing
  │         │                              within" menu shows them)
  │         ├─ SellSweep (sell family; default, not with --no-sell-sweep) — every level of
  │         │                              config.TAKE_PROFIT_LEVELS (80% to 100% in 1% steps),
  │         │                              each with every minimum of TAKE_PROFIT_MIN_DAYS
  │         │                              (1-7, 14 and 21 days), over the same grid, tier
  │         │                              floors on and off, with no adding to held pairs
  │         │                              and no trimming (the dashboard shuts Sell while
  │         │                              Rebalance is yes)
  │         │                              (_simulate_at_discount(sell_at=, sell_min_days=)):
  │         │                              a position is sold whole at the first weekly
  │         │                              checkpoint where its realized profit has stayed at
  │         │                              or above that share of its potential profit for
  │         │                              TAKE_PROFIT_HOLD_DAYS (3) days in a row, and only
  │         │                              while at least that minimum of days remains before
  │         │                              its last market stops trading; nothing simulated here
  │         │                              (sold_grid later simulates only the settings
  │         │                              that differ)
  │         ├─ _category_k_results() (per-category k, DR-81; default, not with
  │         │                              --no-category-k-sweep) — after the primary point:
  │         │                              files each k-hat observation of the option's
  │         │                              entries above (_interval_calibration) under its
  │         │                              Kalshi category (_observation_category, through
  │         │                              historical.listed_category, the rule a live run
  │         │                              files a pair by; with no /series listing, one
  │         │                              WARNING and no table) and builds the all-time table
  │         │                              from every one with a mid-spread band and a
  │         │                              settlement day (_DayTables; each table by
  │         │                              _category_k_table: each k-hat held to 0-1, a cell
  │         │                              with fewer candidates than the 30th percentile of
  │         │                              the non-empty cells' counts at its band's k). When
  │         │                              CATEGORY_K_MIN_TABLE_CANDIDATES (100) settled before
  │         │                              the run's last Monday, it makes four direct
  │         │                              _simulate_at_discount(day_tables=) runs (Rebalance
  │         │                              no, and Rebalance yes until maturity, 1 and 7 days
  │         │                              before it) at the saved live defaults' size cap
  │         │                              (the run's own without them), whose Kelly gate,
  │         │                              sizing and Kelly trims read each pair's k
  │         │                              (config.pair_interval_discount) from that day's
  │         │                              table: the all-time table until 100 had settled,
  │         │                              then one built only from the candidates settled
  │         │                              before that day (a day with no table buys, adds and
  │         │                              trims nothing); then it scores the table's forecast
  │         │                              against the run's single k (Brier score and log
  │         │                              loss) over the candidates a walk-forward table
  │         │                              priced. With fewer than 100, nothing is run or
  │         │                              scored and the all-time table is kept. One INFO
  │         │                              line; returned as BacktestSweep.category_k
  │         │                              (CategoryKResults), whose table the page's
  │         │                              Per-category k Table section shows
  │         └─ _model_results() (the Models page; only when run_backtest_sweep is handed
  │                                        a training run or why there is none, model_run=,
  │                                        which every full run is, unless --no-models)
  │                                        — last: replays each trained model (model mode's
  │                                        fixed rules, _simulate_at_discount(model=), each
  │                                        pair priced at that day's forecast from the run's
  │                                        forecasts file) and the saved live defaults, month
  │                                        by month from each "From" month on, over the pairs
  │                                        whose later stated deadline is at least 14 days
  │                                        before the last day of data, each column from the
  │                                        same starting balance;
  │                                        replays each trained model again at every size
  │                                        cap and four rebalancing choices over the run's
  │                                        own dates, from the first tested month, with no
  │                                        14-day rule and no exclusions
  │                                        (_model_cap_replays: ModelResults.cap_replays,
  │                                        shown by the Backtest tab's Model menus);
  │                                        scores every column's forecasts (model_lab's
  │                                        forecast_metrics) and lays it all out as
  │                                        BacktestSweep.models (ModelResults), kept only when
  │                                        model_results_problems finds nothing (else one
  │                                        WARNING and None)
  ├─ backtest._save_dashboard_inputs()       — save what the dashboard is handed (the sweep
  │                                             with every lazy family, the start date, the
  │                                             starting balance, the /series listing, the
  │                                             primary k, the window's last day) to
  │                                             backtest_sweep.pkl.gz, stamped with the
  │                                             simulator's fingerprint, so
  │                                             `--dashboard-only` can rebuild the page from it
  ├─ treasury.load_risk_free_rates()         — 8-week T-bill auction yields from Treasury Fiscal
  │                                             Data (one open, no-key GET that never raises —
  │                                             falls back to the last saved download, then to
  │                                             "unavailable"; a host that swallows packets
  │                                             costs each of 6 attempts at least the 30 s
  │                                             timeout — per resolved address, since it bounds
  │                                             each socket operation, not the request — plus
  │                                             62 s of backoff: ~4 min for a single-address
  │                                             host); passed to generate_dashboard(risk_free=)
  ├─ dashboard.generate_dashboard()          — write HTML report: a header line saying how many
                                                trades walked a modeled order book, an Extra data line
                                                (scheduled close, stale quotes, volume cap, fees by
                                                series, integrity checks), a k section, two k̂ cards
                                                and two forecast-score cards (Brier score and
                                                log loss of k × mid spread) that follow the
                                                filter bar, a k̂ breakdown by
                                                category / tag / band (regrouped from each band's
                                                calibration observations), the Per-category k Table
                                                section (when the run built a per-category k table:
                                                the table, its counts and forecast scores), the
                                                scenario-explorer section
                                                (band x k heatmap per size cap, eleven metrics,
                                                per-population KPIs, and a Tier floors select over its
                                                tier-floors-off grid at every cap), and a sticky
                                                filter bar whose every band x tier floors x k x size cap
                                                x rebalance x Kalshi category x tag view is
                                                computed here: one walk
                                                over the scenario grid reads each CapSweep cell
                                                (simulating it) and then each binding band's
                                                tier-floors-off CapSweep cell, then the Rebalance
                                                family's cells, each of their minimum price
                                                movements and "Rebalance until" choices (the bar's
                                                Rebalance, Min. price movement and Rebalance until
                                                selects), then, last, every cell of each other
                                                "Skip if closing within" choice (CloseSweep, one
                                                choice at a time, each choice's chunks written too;
                                                the bar's "Skip if closing within" menu shows them,
                                                and a choice that fails costs that choice alone),
                                                packs one chunk per distinct
                                                trade list, keeps the k section's rows and curves at
                                                every k and cap and the explorer's figures for every
                                                band x k x cap (a block per cap, and a tier-off block
                                                per cap), written into the page as blocks that small
                                                scripts unpack only when chosen, except every
                                                chunk but the run's own, which is a file in
                                                backtest_dashboard_files/<build>/ beside the
                                                page, loaded when its scenario is chosen (parked
                                                on disk the moment it is packed, so the walk
                                                never holds it in memory);
                                                then per-category k's four runs, when the run
                                                made them, each a chunk file of its own priced at
                                                each trade's own k and named in the base block
                                                (grid_catk, catk_cap, catk_digest), which no
                                                select reads yet;
                                                then the Sell and Min. days to
                                                maturity selects: every level and
                                                minimum of days of every scenario the
                                                bar shows with Rebalance no (Sell is
                                                shut while Rebalance is yes), read
                                                through sold_grid in
                                                --workers worker processes (a
                                                setting no position of a scenario
                                                reaches is that scenario's own run;
                                                one that makes an earlier run's sales
                                                is that run), each new trade list
                                                written as a file in
                                                backtest_dashboard_files/<build>/
                                                beside the page, and each band's chunk
                                                ids under each Tier floors setting as
                                                one block in the page, loaded by the
                                                page's script when chosen; in the live
                                                dashboard the bar and its Trading tab
                                                follow each other (the page itself
                                                writes nothing; the build writes
                                                backtest_filter_names.json beside it,
                                                the names the bar's menus list, and,
                                                with per-category k's four runs,
                                                k_table.json, the table the Per-category
                                                k Table section shows, which no live run
                                                reads; a full run without them removes an
                                                earlier k_table.json, --dashboard-only
                                                never does)
  └─ eda.build_eda_page()                    — unless --no-eda: rebuild the Data page
                                                (eda_dashboard.html, the live dashboard's Data
                                                tab) from backtest_cache/ and the run's sweep
                                                (its k view) and /series listing, reading only
                                                the day files not summarised before; never
                                                raises, and a failure is one WARNING that changes
                                                neither the exit code nor the page above
                                                (--dashboard-only ends the same way)
  └─ pair_page.build_pair_page()             — unless --no-pair-page: write the Pairs page
                                                (pair_data_page.html, the live dashboard's Pairs
                                                tab) from the pair database, read-only, drawing
                                                the run's k; never raises, and a failure is one
                                                WARNING that changes neither the exit code nor
                                                the pages above (--dashboard-only ends the same
                                                way, from the database as it is; --pair-data-only
                                                builds it right after the rebuild and nothing else)
  └─ model_page.build_model_page()           — unless --no-model-page: write the Models page
                                                (model_dashboard.html, the live dashboard's Models
                                                tab) from the sweep's model results (BacktestSweep.models)
                                                and the run's Treasury bill yields; last of the four
                                                pages; never raises, and a failure is one WARNING
                                                that changes neither the exit code nor the pages
                                                above (--dashboard-only ends the same way, from the
                                                saved run's results; --pair-data-only builds none)
```

`run_backtest()` composes `_prepare_candidates()` with a single `_entries_for_band()` pass at the default (no-op) band (the two together are `_prepare_entries()`) and one `_simulate_at_discount()` call, so every pre-existing caller of the plain two-tuple entry point is unaffected by the band sweep above.

---

## Module Descriptions

| Module | Description |
|--------|-------------|
| `__init__.py` | Package initializer. No exports; marks the directory as the `kalshi_betting` package. |
| `config.py` | All tunable constants (price thresholds, Kelly cap, fee rates, API URLs, file paths — bar one backtest-only exception, the size-cap grid `backtester.SIZE_CAP_SWEEP`, kept in `backtester.py` by the operator's instruction for that change), the two fee helper functions, `max_affordable_pairs()` — the single budget-to-contracts definition shared by the scanner's depth bound and the sizer — with `kelly_budget()`, the one rule for what a trade may spend (its Kelly fraction of the portfolio value, never more than the cash on hand), and `leg_cash_cents()`, the one rounding of an order leg's cost up to the whole cent, shared by the portfolio step and the shard funder — and the time-series spread-band helpers `time_series_spread_band()` / `time_series_spread_too_wide()` plus the `SPREAD_BAND_SWEEP_FLOORS` / `SPREAD_BAND_SWEEP_CEILINGS` grid the scenario explorer sweeps, and the live trading toggles' constants — `TIME_SERIES_TIER_FLOORS`, `TIME_SERIES_SPREAD_BAND`, `TRADE_EXCLUDE_CATEGORIES` / `TRADE_EXCLUDE_TAGS` (the category/tag filter: the categories not to trade and the tags not to trade; `None` and `None`, nothing excluded, today; `CATEGORY_FILTER_MAX_NAMED_SERIES`, 5, is how many series the filter's WARNING names when it leaves out pairs whose series Kalshi's listing lacks), `REBALANCE` / `MIN_PRICE_MOVE` (whether a production run rebalances the pairs the account holds — sells part of each exact held time-series pair, or lone leg whose partner paid out $0, grown past its Kelly size, and may add to a held pair — and the least price move, up or down, a trim or an add-on needs, in dollars on the 5c grid; `True` and `None`; a live run reads the saved live defaults' `LiveSettings.rebalance` / `.min_price_move` instead, which `main._run_prod` reads for its add-ons and hands `seller.plan_trims` and `seller.plan_add_ons` before it buys), `REBALANCE_MIN_DAYS_TO_MATURITY` (how close to its later market's close date a held position may still be rebalanced, "Rebalance until": `None` for always, or 1 or 7 days; a live run reads `LiveSettings.rebalance_min_days_to_maturity` instead), `SELL_AT` / `SELL_MIN_DAYS` (the share of potential profit a held position is sold at, and the fewest days before its last market stops trading it may be sold at; both `None`, which never sells) and `BUY_MIN_DAYS_TO_CLOSE` ("Skip if closing within": `None`, off; a live run reads `LiveSettings.buy_min_days_to_close` instead), which with `k` and the per-trade cap are the backtest's values and, through `live_settings()`, the fallback for a caller that hands no settings — never a live run's defaults. `CATEGORY_K` (per-category k: `None`, off) is that fallback only, read by `live_settings()` alone; a live run reads `LiveSettings.category_k` instead. A live run starts only from the saved live defaults, `live_defaults.json` (`LIVE_DEFAULTS_FILE`), read into one frozen `LiveSettings` per run by `live_defaults()` (over which `main.py`'s toggle flags may lay a value for one run; a file an older version saved, holding `add_to_held_pairs`, `trim_to_kelly` or `trim_min_rise`, which `rebalance` and `min_price_move` replaced, `categories` (a list of categories to trade), which `exclude_categories` (a list of categories not to trade) replaced, `tags` (a list of tags to trade), which `exclude_tags` (a list of tags not to trade) replaced, or `same_title_size_cap` (an extra per-trade cap on same-title pairs), which nothing replaced, since the bot trades time-series pairs only, is refused as `LiveDefaultsOutdated`, which carries what it reads as now for the defaults server to offer, with no category or tag excluded and no same-title cap, and, when the old `categories` or `tags` listed names, those names, since its values then trade every category, or every tag), written only by `save_live_defaults()` (on `defaults_server.py`'s Confirm and save, or its Confirm and trade, which saves before it runs; the server's address and limits are the `DEFAULTS_SERVER_*` constants), with `LIVE_DEFAULTS_SEED` the starting values `defaults_server --seed` offers for a first save; the helpers that name them (`describe_live_settings()`, the run's `Live settings:` line, `describe_trade_filter()`, the category/tag filter in that line's words, `trade_filter()` and its two-field twin `trade_filter_for()`, that filter's one rule (see [Live trading toggles](#live-trading-toggles); the dashboard asks the twin to word what to exclude and tick in its menus), and `live_rule_warnings()`, every setting that empties part of the strategy or lets one pair stake more than `LIVE_EXPOSURE_WARN_FRACTION`, and `rebalance_change_warnings()`, which says when, with Rebalance yes, new settings sell more of the held pairs: a lower size cap, a higher `k` (with per-category k on either side, a higher `k` in any cell of a category and band, compared cell by cell), or turning per-category k off, which can trim the pairs whose series Kalshi's category listing lacks), and the helpers that apply them (`live_time_series_floor()`, `time_series_spread_refusal()`, the one definition of the live time-series spread rule, `pair_size_cap()`, the one definition of a pair's per-trade cap (the per-trade cap it is handed, for a time-series pair, and 0 for any other type, which sizes nothing and sells nothing), shared by the live sizer, the live Kelly trim and the backtester, `held_pair_fraction()`, the one definition of an add-on's size — what a held pair, at its current worth plus the fees paid for it, is missing of its Kelly share of the portfolio value, never more than a new pair would get — and `max_kelly_fraction()`, the scanner's affordability bound, which with per-category k on reads the smallest `k` the run's table gives), and `order_api_version_error()`, the startup check `main.py` and `v2_probe.py` run to refuse any order path but `"v2"`. The sell rule's tests live here too, where live code may import them: `take_profit_reached()`, `reached_every_check()` and `days_to_maturity()` (the backtest and `seller.py` decide with them), beside the live sale's own settings (`SELL_AT_STEP`, `SALE_PARTNER_MAX_LOOKUPS`, `SALE_PARTNER_MAX_WIDER_LOOKUPS`, `SALE_PARTNER_MAX_AGE_DAYS`, `SALE_HEDGE_SLIPPAGE_TICKS`, `SALE_READ_BACK_RECHECK_SECONDS`) and `TAKE_PROFIT_HOLD_DAYS`, the days in a row a position must hold its level, which the backtest and live selling share. The wait a Kelly trim or an add-on observes after a trade is defined here as well (the backtest applies it, and so do `seller.plan_trims` and `seller.plan_add_ons`): `REBALANCE_WAIT_DAYS_CHOICES` (1, 2, 3 and 7 calendar days since the last trade of any sort on the pair: the choices of `LiveSettings.rebalance_wait_days`, "Wait after a trade", which a saved file that leaves it out reads as `REBALANCE_WAIT_DAYS_DEFAULT`, 7), `REBALANCE_MIN_DAYS_SINCE_TRADE` (7: the wait `live_settings()` returns and the one a backtest uses when none is asked for), which `rebalance_min_days()` checks, `trade_day()` (the calendar day a moment falls on, on the bot's own clock, Pacific time) and `rebalance_rested()` (whether enough days have passed; it reads two dates and no schedule, and decides through `rested_days_reached()`, which the backtest's wait grid calls too). Three constants for readers that `seller.plan_trims` and `seller.plan_add_ons` call sit here too: `FILLS_PAGE_SIZE` (200, the page size `scanner.get_fill_times` asks the fills list for), `FILLS_EARLIEST_YEAR` (2021: a fill dated in an earlier year is one that reader cannot read) and `PRICE_THEN_MAX_AGE_DAYS` (7, how many days old the quote `historical.ask_before` reads a past price from may be); and `ORDERS_PAGE_SIZE` (200, the page size `scanner.get_resting_orders` asks for the orders resting on the account). `KELLY_TRIM_MAX_BID_DROP` (0.20) is how far below a held side's best bid a live Kelly trim may sell, and `kelly_trim_bids()` leaves out the bids below that, so a trim never sells into a gap in an order book (20c is as far down as the backtest's modeled bid ladder reaches). `SALE_KIND_TAKE_PROFIT` and `SALE_KIND_KELLY_TRIM` name the two kinds of sale plan (a whole position at its sell level, or part of a held pair that has outgrown its Kelly size). Per-category k (DR-81; see `docs/claude/known-gotchas/per-category-k.md`) has its helpers here too: `KTable` and `KCell` (a table: the `k` for each Kalshi category in each of five bands of mid spread, `CATEGORY_K_BAND_WIDTH` (0.20) wide, with each band's own `k` for a category the table has no row for or whose cell holds too few candidates; `category_k_band()` names a mid spread's band), `k_table_to_json()`, `k_table_text()`, `k_table_from_json()` and `load_k_table_json()` (a table as JSON tagged `K_TABLE_FORMAT`, at most `K_TABLE_MAX_BYTES`, 32,768 bytes, read strictly; `KTable` refuses a larger one with `KTableTooLarge`, a `ValueError` of its own, on which the backtest's table builder builds no table), `K_TABLE_FILENAME` (`k_table.json`: the table the backtest page shows, which the page writes beside itself as `k_table_text` when the run made per-category k's four runs; the Trading tab offers it through `read_k_table_file`, which reads `K_TABLE_FILE` as strictly as the saved live defaults, and no live run reads it), `K_TABLE_DIGEST_HEX_DIGITS` (16: the hex digits of the digest that names a table in the trading page's `category_k` field), `k_band_label()` (the one place a band's edges are written, `0.2-0.4`), `CATEGORY_K_MIN_TABLE_CANDIDATES` (100: how many candidates must have settled before a day for the backtest to price that day at a table built only from them, rather than at the table built from every candidate), `CATEGORY_K_FIXED_TOGGLES` (the nine toggles a table holds fixed), `pair_interval_discount()` (the one rule for the `k` a pair is sized, added to and trimmed at: the run's `k`, or with a table, its cell's; none for a pair with no category or no usable mid spread while a table is on; the backtest's simulation reads it too, at its Kelly gate, in its sizing and in its Kelly trims, each time with that day's settings, and so do per-category k's forecast scores), `held_pair_kelly_prob()` (a held pair's chance of paying at that `k`, for both Kelly trims, a live run's and the backtest's) and `pair_k_text()` (that `k` and where it came from, in the log's words). No live module reads a toggle constant or a backtest band helper directly: the finder, the category/tag filter (`main._filter_by_category`), per-category k's filing step (`main._with_categories`), the scanner's enrichment and pre-execution check, and live sizing (`strategy.compute_trade`) all read the run's one `LiveSettings`. Also `CONTRACT_PAYOUT_DOLLARS`, what one contract pays if it wins ($1): `main.py` refuses Kalshi's value of the open positions when it is above that times the contracts held. Also the backtest's weekly entry checkpoint, `SCHEDULED_RUN` — a frozen `ScheduledRun` holding its weekday, time and IANA zone (Monday 09:00 America/Los_Angeles), the one moment each week at which the backtest enters trades; its zone is also the bot's own clock. Also the live run times, `SCHEDULER_RUN_TIMES` — a frozen `DailyRuns` holding the times of day and the zone (07:00 and 21:00 America/Los_Angeles, every day), which the scheduler reads. Also model training's settings (the "Model training" block, `MODEL_PARAMS` and the gates among them) and the standard-library pieces that read what it writes: `MODELS_DIR` (`models/`), `ModelEntry` (one final model file's manifest entry), `read_model_manifest()` (the manifest's entries, newest first, never raising) and `check_model_pin()` (whether a pinned model file is still the bytes the manifest lists, trained under the library versions installed now; one plain sentence when not). |
| `auth.py` | Reads RSA credentials from `secrets.json` and the PEM key file, constructs an authenticated `KalshiClient` whose connection library (urllib3) reconnects up to 3 times when it could not open the connection (the network connection, or its TLS handshake), before any byte of a request is sent, sends a GET once more at once after a dropped connection or a read timeout before the reply's headers arrive, and never sends an order, sale or transfer (a POST) again, so each reaches Kalshi at most once (any further retry of a read is `_http.api_call_with_retry()`'s), gives every request that client sends a time limit (`config.KALSHI_REQUEST_TIMEOUT_SECONDS`: 10 seconds to connect, 60 for each wait for the reply) unless its caller sets its own, resets a connection it closes (the `SO_LINGER` socket option, on with 0 seconds, so nothing of a request the bot gave up on is still sent afterwards), and reads the live account balance: `read_account_balance()` returns each exchange shard's cash (`{exchange_index: cents}`) and Kalshi's value of the open positions (the reply's `portfolio_value`, integer cents, which does not include cash; `None` when unreadable) as an `AccountBalance`, which also names each shard entry of the reply that cash leaves out (`cash_left_out`, so `cash_complete` is False: a production run then trims nothing, and its WARNING names the first entry), and `verify_auth()` makes the same read and returns only the cash per shard (the `v2_probe` verification tool uses it). `main.py` reads `read_account_balance()`: it spends the cash summed over the shards and sizes on that sum plus the positions' value. |
| `_http.py` | Shared HTTP helpers used across the package (auth, scanner, historical, trader, and v2_probe): `api_call_with_retry()` (exponential backoff for market-data calls on 429/5xx, a dropped or timed-out connection, a connection that could not be opened, and, once per call (one page of a paginated read), a 401 that names an expired signature) and `fetch_json_page()` (parses the SDK's raw `*_without_preload_content` responses, re-raising non-2xx as `ApiException`), and `signed_request_json()` (signed GET/POST against an arbitrary API path for routes the pinned SDK has no method for — retry-free, since order submission and the collateral transfer call it directly); plus `api_error_payload()` (reads the exchange's JSON error object — `code`, `message`, `details` — out of a failed request) and `api_error_summary()` (one line per failed request: `HTTP 400 Bad Request — missing_parameters: missing parameters (…)`, or the body itself on one line when it is not that object, never the SDK's multi-line exception text with every response header; `trader.py` logs and records every failed order, unwind, position read and transfer this way — `TradeResult.error`, and so the trade log's Notes cell, carries the same line — and `scanner.py` logs a failed order-book read this way; `backtest.py` stops with this line when the account balance it starts from cannot be read). |
| `scanner.py` | Fetches all open Kalshi markets, strips date tokens from titles and appends each market's outcome label (subtitle) to group time-series pairs, refuses a time-series pair of two events of one series whose wording is identical or whose event titles match once dates are stripped (`same_event_title()`; two instances of one recurring fixture, each with its own window — which refuses a genuine two-deadline family of one series too, since its events share an event title; `event_series()` reads the prefix before the first hyphen, except that every `KXMVE*` combo prefix collapses onto one family so two combos listed under two different combo series are still refused), a time-series pair between two markets of ONE event unless `TIME_SERIES_SAME_EVENT_LADDERS` is on and they are two dated rungs of that event's deadline ladder (`stated_deadline()` / `same_event_ladder()`, which order the legs and measure the gap on the STATED deadlines; `pair_gap_days()` is the one place anything downstream reads that gap), and a time-series pair whose legs are not both worded as cumulative "by \<date\>" deadlines at two different dates (compared as normalized text, not parsed calendar dates — see the note above; a pair on two events is then checked against the deadlines its wording states, read as calendar days, by `cross_event_deadline_check()`, which refuses one day spelled two ways, stated days more than 30 days apart, and stated days that run against the close order, and lets a pair whose stated day cannot be read go on under its close times, each counted on its own line; `deadline_phrasing()` — a snapshot family such as "Solana price on Sep 14/18, 2026?" still groups but no longer pairs; `deadline_pair_refusal()` names WHY a refused pair was refused — snapshot wording, no stated deadline, or the same deadline stated twice — feeding three separate, honestly-labelled skip counts instead of one folded one, DR-72; every one-series refusal is counted on its own silent-at-zero line too, M10), refuses — first, before every other check — a time-series candidate with a market on a ladder the account holds (`ladder_keys()` / `market_ladder_keys()` / `pair_ladder_keys()` name the ladders a market is on — its event, and its question with the dates removed — and `resolve_held_ladders()` finds the held positions' ladders, looking up a held market the run's list lacks, and failing closed when one cannot be identified) — except, on a run that adds to held pairs, the exact held pair itself, which pairs only with its own partner and only buying the sides already held (`get_held_positions()` reads each held position's side and cost, `get_held_tickers()` is its tickers, `listed_ask()` reads one side's ask from this run's market list (a number strictly between 0 and 1, else nothing), which values a held market and gives `seller.plan_add_ons` a held pair's price now, and `held_pairs()` finds what a run may add to: exact held pairs — two held markets alone on one ladder, one YES and one NO of equal size, both costs reported — and lone legs, one held market alone on its ladder whose partner has paid out, each valued at today's prices from the run's market list (its stake, which sizing reads, adds the fees paid for it), and none when any held market's ladder is unknown), and enriches tradeable pairs with live order book depth to compute real fill prices (a pair that is not time-series is refused with a WARNING there, at the last price check before an order, and when an add-on's sides are checked) — averaged over the contracts one trade's budget (its Kelly share of the portfolio value, never more than the cash) could actually buy, not the whole book, with the qualifying levels kept on the pair (`depth_levels`) for the sizer to re-price against via `prefix_fill_prices()`. Also home to `leg_sides()` / `leg_prices()`, the single source of the side and price each leg actually trades (YES on the earlier market, `market_a`, and NO on the later, `market_b`; they accept only a time-series pair and raise `ValueError` for any other type), and to the V2 order-price grid arithmetic (`tick_size_for_price()`, `ceil_to_tick()`, `v2_limit_price()`, `v2_effective_cap()`) — it lives here, not in `trader.py`, so the sizer can test a candidate size against the very limit the trader will submit without importing it. It also holds what live selling reads: `walk_bids()` (sell n contracts down a bid ladder: their average price and the lowest price reached) and `bid_ladder()` (one side's usable resting bids of an order book, best first), `floor_to_tick()` and `v2_bottom_of_grid_price()` (the price math a sale order needs: a price rounded down onto a grid, and a grid's lowest level), `get_settlements()` (the markets the account held when they paid out, with their counts, cost, fees and revenue), `market_for_labels()` (a market's ladder labels, looked up as `resolve_held_ladders()` looks one up) and `held_pairs(..., log=False)`, which finds the positions it may sell without logging what a run may add to. Three more read-only helpers about what the account holds are defined here, for `seller.plan_trims` (`seller.plan_add_ons` reads the first too): `get_fill_times()` (when the account last traded each market, from Kalshi's list of its fills, as a `FillTimes`; `None` unless the whole list and every fill in it could be read), `held_positions_bid_value()` (what the held markets would fetch at this run's bids, counting anything it cannot read as $0) and `held_pair_kind()` (whether two held markets are a time-series pair, and which is market A, read by the time-series finder's own tests; `None` when that cannot be shown, and always for two identically worded markets, so a held same-title pair is never trimmed, and for two held markets on two events that close within an hour of each other (`closes_apart()`) while either one's stated deadline cannot be read); and one for `main._run_prod`'s last trim gate, `get_resting_orders()` (how many orders rest on the account, read from its orders list with the status "resting"; `None` unless the whole list and every order's status could be read). |
| `strategy.py` | Solves size and price together — binary-searching the book for the largest contract count whose own marginal fill price still justifies it AND that the resulting fill-or-kill limit can actually buy — then applies the Kelly criterion to size each trade — a time-series pair's chance of profit read from the mid spread enrichment wrote on it (`config.time_series_profit_prob`, the same at every size; a time-series pair with none is not traded), a fraction of the portfolio value, never more than the cash (`config.kelly_budget`), at the pair's own `k` (`pair_k()`: the run's `k`, or with per-category k on, the one the run's table gives the pair's Kalshi category in the band of its mid spread; a pair given none, one with no category among them, is not sized, with one line saying why) and under its per-pair cap (`config.pair_size_cap`: the per-trade cap for a time-series pair, and 0, which sizes nothing, for any other type), both read from the run's one `config.LiveSettings` — computes the win-scenario profit and the monthly-normalized return, and greedily selects a portfolio the cash buys — spending it in whole cents at what each trade's fill-or-kill orders can draw at their limit prices (`TradeSpec.cash_need_cents`), never less than each exchange shard is later funded with, and shrinking a trade that no longer fits the cash left to the largest size whose own fill, reachability, win payoff and expected value after the exact fees check out, rather than dropping it — with at most one time-series trade per ladder (none on a ladder the account holds, and none on the ladder of a trade picked earlier in the run). An add-on to a held pair is sized on its whole position (`config.held_pair_fraction`, the held pair at its worth today plus the fees paid for it) and blocked only by the run's earlier picks; one shrunk to the cash left is still an add-on. A pair that is not time-series is refused, with a WARNING, before it is sized or picked. |
| `trader.py` | Converts `TradeSpec` objects into orders and submits each pair's two legs sequentially (fill-or-kill, NO leg then YES leg — the NO leg is `market_b`, the later contract) via the Kalshi API, with automatic rollback of the filled NO leg if the YES leg doesn't fill (the rollback sells back only this pair's NO contracts, so a position the account already held on that market is left as it was; a pair that adds to a held pair is sent only while both markets still hold exactly that pair; and no pair is sent unless both markets' positions were read just before it). Multiple pairs execute concurrently — except until the process's first NO-leg fill has confirmed or disproven the order-side mapping, when they run one at a time (for at most `config.V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS`, 300 s); a disproof stops every pair that starts after it before anything is sent (`failed`) — and every order and collateral-transfer POST from every pair takes a place on one shared pacer (`config.ORDER_WRITES_PER_SECOND`, in bursts of at most `config.ORDER_WRITE_BURST`) so they stay under the account's write limit; a pair's NO leg holds a place for its YES leg, and unwinds go ahead of waiting NO legs — see "Order API version" below. Submission goes to the V2 order endpoint, the only order path the bot has — see "Order API version" below. `sell_positions()` also sells the held positions `seller.py` picked, before anything is bought: one reduce-only, immediate-or-cancel order per held market for the contracts held there (a held YES by an ask, a held NO by a YES bid), priced from the lowest bid the plan's walk reached and rounded toward the safe side, a pair's second order sized to what the first sold; each order is sent once, after one place on the same write pacer, and never retried, and an unclear reply is settled by how the account's position moved. A plan may sell only part of what a market holds (a Kelly trim): its legs then name the contracts held apart from the contracts to sell, the orders are sized on the contracts to sell, and nothing is sent unless the account still holds exactly what the plan was made on. |
| `reporter.py` | Writes trade results to Excel. In production, appends to a persistent `trade_log.xlsx`, each run's separator row naming the live toggles the run traded under. In dev mode, writes a fresh timestamped simulation file with two sheets (trades + all candidates). Market cells are rendered by `scanner.display_title`, so they carry the event title and the outcome label alongside the market title. For a production run started with `--result-file`, it also holds the run result (`RunReport`: the cash before and after trading, the portfolio value the run sized on, one `TradeRecord` per pair with the Kalshi category and tag it is filed under, the run's warnings) and writes it as JSON when the run ends (`write_run_report`, which never raises). A production run's sales are written to the same log, behind a banner of their own and before any trade (`append_to_prod_log(..., sales=)`, one row per sale), and the run result gains one `SaleRecord` per position and `cash_after_sales`. A Kelly trim (a sale of part of a held pair, or of a lone leg) is a sale row too, its Notes reading `[sale: YES A / NO B, Kelly trim: 13 of 30 contract pairs, …]` (a lone leg's, `Kelly trim: 43 of 129 contracts`), and its `SaleRecord` carries `kind` `"kelly_trim"`, no level and each market's contracts held beside what sold. |
| `seller.py` | Decides which held positions the take-profit rule sells this run, and plans each sale; it sends no order. `plan_sales()` judges every held position (an exact held pair, or a lone held market with its one paid-out partner among the account's settlements) by the share of its potential profit that selling it would realize, at each of `config.TAKE_PROFIT_HOLD_DAYS` (3) checks 24 hours apart: now on the held markets' real order books (walked for the position's count, fees included), and on each earlier day on their last hourly candle bids (in any size), with `sell_min_days` as a days-to-maturity rule checked first. The tests are `config.take_profit_reached()` and `config.reached_every_check()`, the ones the backtest decides with. It logs a `Take-profit check` line per position and a summary, a `Not selling` line with the reason for each held market or position it will not sell, and returns the plans (`SalePlan`: the legs, count, cost, the bid ladders and walks the orders are priced from, the profit at each check) that `trader.sell_positions()` sends. It also holds `plan_trims()`, which a production run with rebalancing on calls right after `plan_sales()`: for each exact held time-series pair, and each lone leg whose partner paid out $0, it plans the sale of the part that has outgrown its Kelly share of the portfolio value, by the rule the backtest trims with (`config.kelly_trim_count`; the paid-out partner is found among the settlements, as a take-profit sale finds it, and read as its settlement price, `config.settled_bids`), only once the run's wait after a trade (`LiveSettings.rebalance_wait_days`: 1, 2, 3 or 7 calendar days) has passed since the last fill on either market (a lone leg's: on its own market or any market of its ladder in the run's list) (`config.rebalance_rested`, on the bot's own clock) and, with a minimum price movement set, once the pair's price has moved that far, up or down, since that fill. It reads a position's chance of paying at the pair's own `k` (`config.held_pair_kelly_prob`): the run's `k`, or with per-category k on, the one the run's table gives the Kalshi category of market A (a lone leg's paid-out partner; `historical.listed_category()`, on the run's /series listing) in the band of its mid spread; with per-category k on, a run that cannot read that listing trims nothing (one WARNING) and a position whose series the listing lacks is not trimmed, and each `Kelly trim check` line names the `k` and where it came from (`config.pair_k_text()`). It sizes and prices a trim only on the bids within `config.KELLY_TRIM_MAX_BID_DROP` (20c) of each held side's best bid (`config.kelly_trim_bids`), so it sells what those bids hold and never sells into a gap in a book. A pair whose order books were read and that alone would fetch more than all open positions are valued at stops every trim of the run, since that value cannot be right, and so do the pairs whose books were read when together they would (a held same-title pair, never trimmed, has no books read, so it never counts here); the WARNING says that a `-> sell` verdict logged above it no longer stands. Its plan is a `SalePlan` of kind `config.SALE_KIND_KELLY_TRIM`, whose legs name the contracts to sell and, apart, the contracts held (`SaleLeg.held`). Anything it cannot read means no trim, with a log line. `plan_add_ons()` decides which held pairs (and lone legs) a run with rebalancing on may add to: only those that have waited the same wait after a trade since the last fill on their markets (for a lone leg, also on any market of its ladder in the run's list, so a partner sold by hand is not bought back the next day) and, with a minimum price movement set, whose price has moved that far, up or down, since that fill; it sends and sizes nothing, and anything it cannot read means no add-on for that pair. It imports `config.py`, `scanner.py` and `historical.py` only and is imported by `main.py` alone; a test builds one position as a backtest trade and as live positions and compares the two at every check, and another holds `plan_trims` to the backtest's trim count the same way, for an exact pair and for a lone leg. |
| `main.py` | Top-level CLI orchestrator for the live trading pipeline. Refuses to start (exit 2) on any `config.ORDER_API_VERSION` but `"v2"` (see [Order API version](#order-api-version)), then resolves the run's one `config.LiveSettings` — the saved live defaults (`live_defaults.json`; with none saved, a refused file, or one an older version saved — see [Save the live defaults](#save-the-live-defaults-do-this-first-after-upgrading) — the run exits 2), each overridden for this run only by its flag when given (see [Live trading toggles](#live-trading-toggles)) — before logging is configured, then dispatches to `_run_dev()` (sandbox simulation) or `_run_prod()` (real-money trading) based on `--mode`, handing it that object and the saved defaults it was built from; the run logs where the defaults came from and its settings (marking every departure from the saved defaults `(default: X)`, and warning when a production run submits orders under one) and every live site reads that one object. Both run modes take their pairs from one finder, `scanner.find_time_series_pairs()`, and beyond orchestration main.py holds one pair-list filter, `_filter_by_category()` (drop the pairs filed under a Kalshi category the run excludes, or outside its tags — filed by the backtest dashboard's own rule, kept by `config.trade_filter` — a no-op when neither is set; with any category or tag excluded, no market whose own series is excluded, or not in Kalshi's /series listing, is bought as either leg of a pair (`_market_exclusion()`, which the market fetch and `_filter_markets_by_category()` both ask before any pair is looked for), and one WARNING names the series the listing lacks, since their category is not known and may be excluded). Every run reads Kalshi's /series listing once, just before the market fetch, and after the fetch sets every market's listed fee multiplier, read from the same cache file (`_attach_fee_multipliers()`), before any sale is planned or any pair is looked for, since every sale's fee and every leg's fee read it (counted only when `config.CONFIRMED_FEE_MULTIPLIERS` holds it); the filter, per-category k and the run result use the listing itself. With per-category k on, `_with_categories()` files each pair the filter kept under the Kalshi category its earlier market's series is listed under (`historical.listed_category()`, never a guess from the ticker), the row of the run's k table its `k` is read from: with no listing it keeps no pair, with one WARNING, and the run's `No qualifying pairs found` line names the missing listing; a pair whose series the listing lacks keeps no category and is not bought or added to (one WARNING counts such pairs, by series); with it off, the pairs pass as they came. The flags `--category-k JSON` / `--no-category-k` (mutually exclusive) set a table, or turn per-category k off, for one run; a table the strict reader refuses, or one beside a held toggle at another value, saved or given, exits 2 before any market data is read. The flags `--model JSON` / `--no-model` (mutually exclusive) set a model pin, or turn model mode off, for one run; a real-money run whose settings hold a model, from the saved defaults or `--model`, exits 2 right after its settings are resolved, before logging or any request, naming the model and the way out; a dev run or a production dry run in model mode loads the pinned model file there (`model_live.load_pinned_model`, exit 2 naming the problem when it refuses the file) and scores each priced pair with it (`model_live.score_pairs`), and a production dry run's Kelly trims score each held pair with it (`model_live.HeldScorer`). A production run also reads its open positions with their sides and costs (`scanner.get_held_positions()`), finds the ladders they are on (`scanner.resolve_held_ladders()`) and hands them to the time-series finder and the portfolio step; a held market it cannot identify means no pair is bought that run (exit `40`). With the run's `rebalance` on, a complete positions listing, every held market identified and, while anything is held, Kalshi's value of the open positions read and kept, it also finds the exact held pairs it may add to (`scanner.held_pairs()`, each valued at today's prices), takes out first, with "Skip if closing within" set, any with a held market closing sooner than that many days after the run reads the markets, or whose close cannot be read (`config.closes_far_enough`), before anything is read for it, leaves out any whose worth plus the fees paid for it already fill its per-trade cap of the portfolio value, keeps only those `seller.plan_add_ons` lets through (the same wait and minimum price movement a trim has), and hands the rest to the time-series finder; otherwise it logs one WARNING saying why and adds to nothing. A production run sizes every Kelly fraction on the account's portfolio value — the cash on every shard plus Kalshi's value of the open positions (the cash alone, with a WARNING, when that value cannot be read) — and spends only the cash; Kalshi's value of the open positions counts only when the contracts held can back it (at most $1 a contract, `config.CONTRACT_PAYOUT_DOLLARS`, over a positions listing read to its end whose every count can be read; a value of 0 is always kept, since it adds nothing), and a larger value, or one above 0 it cannot check, is refused with a WARNING, the run then sizing on the cash alone; a value larger than the listed contracts can be worth, or a positions listing cut short, also means **no time-series pair is bought** that run (exit `40`), since the listing may leave out a market the account holds; it stops below $50 of portfolio value (exit `10`), checked again on the cash after a refusal, and cash alone below $50 only draws a WARNING. Its pairs table shows each selected trade at the size that trades, one shrunk to fit the cash included. A dev run spends its virtual `--sandbox-balance` as both. With the run's `sell_at` set, and every held market identified and the positions listing complete, a production run sells before it buys: `seller.plan_sales` picks the held positions that have reached that share of their potential profit, `trader.sell_positions` sells them (a dry run sends nothing) and the sales go into the trade log before anything is bought; a live run reads its positions, its cash and Kalshi's value of what is left again first, so its buys are sized on what the sales left (that value counts only once it has fallen below the one kept at the start; with none kept, the buys are sized on the cash alone), while a dry run adds each sale's estimated proceeds to the cash its buys are sized on. The markets sold are not bought or added to in the same run, and a sale left uneven, or whose outcome is unknown, makes the run exit `20`, as does a transfer of cash between exchange shards that Kalshi accepted with no transfer ID or that was not seen to arrive. The flags `--sell-at PCT` / `--no-sell` and `--sell-min-days N` / `--no-sell-min-days` override the saved sell level and minimum of days for one run. With the run's `rebalance` on and anything held, the same step also trims: after `plan_sales` it asks `seller.plan_trims` for the part sales of the exact held time-series pairs (never a held same-title pair) and lone legs that have outgrown their Kelly share (sized on the cash and on Kalshi's value of the open positions as kept at the start of the run, and never for a pair the take-profit rule picked), and `trader.sell_positions` sends them after the take-profit sales; with a held market unidentified, the positions listing cut short, the cash on a shard not read, or Kalshi's value of the open positions not read, refused or $0, it logs one `Not trimming this run` WARNING and trims nothing. A pair trimmed in part stays held (a dry run takes out of its held set only what its sales would empty), so it is neither bought nor added to that run. The flags `--rebalance` / `--no-rebalance` and `--min-price-move CENTS` / `--no-min-price-move` override the saved rebalance setting and its minimum price movement for one run (`--no-rebalance` clears the minimum too). `--rebalance-min-days-to-maturity N` / `--no-rebalance-min-days-to-maturity` (N is 0, 1 or 7) set how close to maturity a held position may still be rebalanced for one run (`--no-rebalance` clears it too). `--rebalance-wait-days N` (N is 1, 2, 3 or 7) sets the wait after a trade for one run (`--no-rebalance` keeps it). `--buy-min-days-to-close N` / `--no-buy-min-days-to-close` (N is 0 for off, 3, 7 or 14) set "Skip if closing within" for one run: in either run mode no pair is bought, and no held pair or lone leg added to, with a market closing sooner than that many days after the run reads the markets (`scanner.filter_markets_closing_far_enough()` on the list the time-series finder reads, and the add-on step above); sales and trims are never held back. A production run that sends orders (not `--dry-run`) first takes the machine-wide live-run lock (`run_lock.py`) and holds it until the run ends; when another run holds it, this one exits `50` before building a client. Once it holds the lock, it starts macOS's `caffeinate -i` (`config.KEEP_AWAKE_COMMAND`, with `-w` and the run's process id) so the Mac does not idle to sleep until the run ends (`_keep_mac_awake()`; one WARNING and the run goes on when it cannot start, and one WARNING as the run ends when caffeinate ended first). With `--result-file PATH` (production only) it writes what the run did to `PATH` as JSON when the run ends, however it ends once logging is set up, each trade filed under its Kalshi category and tag (`_pair_labels()`, the filter's own rule, over the one copy of Kalshi's /series listing the run read just before the market fetch); a usage error that exits 2 before that, or a kill signal, leaves no file (see [Run result file](#run-result-file)). Every run logs its peak memory (`memory_use.log_peak_rss`) after the market fetch, beside the numbers of markets read and kept, after pair finding, and once at the end however it ends, the last line a WARNING at or above `config.LIVE_PEAK_RSS_WARN_MIB`; none of these lines can change the exit code. |
| `scheduler.py` | Long-running daemon that fires the production bot every day at `config.SCHEDULER_RUN_TIMES`' times (every hour from 01:00 to 23:00 Pacific) on the host's clock, using the `schedule` library, with no live toggle flag, so a scheduled run trades exactly the saved live defaults (with none saved, or a refused file, every run exits 2, and the daemon logs an ERROR saying so when it starts; for a file an older version saved, the ERROR says to save it again through the defaults server, not to delete it), and checks at startup, on every poll between runs (about once a minute) and as each run comes due that the host's clock keeps the schedule's zone (America/Los_Angeles), logging CRITICAL and skipping every run while it does not. A run stopped because another live trading run, or the V2 probe, held the run lock (exit 50) counts as that slot done and is not retried; the daemon logs a WARNING naming that run, or an ERROR when that run has held the lock for over four hours or its start is not recorded. Also logs crontab lines that start the same production run from cron, without the daemon's checks (no host-clock check, no slot record, no catch-up run); for a project or Python path holding a line break or a backslash, which a crontab line cannot carry safely, it logs a WARNING instead. Records each run for the dashboard's Scheduler tab and holds a machine-wide lock so only one scheduler runs. With `config.HOURLY_DATA_PULL_ENABLED` on (it is off), it starts one [hourly data pull](#hourly-data-pull) after each run that ended with exit code 0, and does not wait for it. |
| `data_pull.py` | The hourly data pull: a small program that saves the markets settled since it last ran, so a later backtest has less to download (see [Hourly data pull](#hourly-data-pull)). It only reads from Kalshi, loads no trading code, and stops when a live run starts |
| `run_lock.py` | The machine-wide lock that lets one live trading run place orders at a time: an flock on `~/.kalshi_betting/live_run.lock` (`config.LIVE_RUN_LOCK_FILE`), shared by every checkout and worktree, since they all trade one account. `main.py` takes it (`acquire()`) for a production run that sends orders, before it builds a client, and releases it when the run ends; a second such run retries for `config.LIVE_RUN_LOCK_WAIT_SECONDS` (2 s) and then exits `50` without contacting Kalshi. The operating system drops the lock however the holder ends, so a crash cannot leave it stuck. The file also records the holder's process id, checkout and start time (`holder()`), and for the V2 probe its name and step, which the refusal and the scheduler's message print; `held()` checks the lock without keeping it. The V2 probe (`v2_probe.py`) takes the same lock for each step. The module also holds two other locks of the same kind: the scheduler's (one scheduler per machine) and the hourly data pull's (one pull at a time in each checkout). |
| `memory_use.py` | The one definition of the "Peak RSS" lines live runs, the backtest, the pair database's list of potential pairs and the pair database's writer log: this process's peak memory in RAM so far, read with `resource.getrusage` and converted to MiB (macOS reports bytes, Linux kilobytes). Logs a WARNING instead of INFO when given a warning level that is reached. On a system with no such reading (Windows), or when the read fails, it logs one line saying memory is not logged and never raises. Imports the standard library only; imported by `main.py`, `backtester.py`, `pair_db.py`, `model_lab.py` and `data_pull.py`. |
| `keep_awake.py` | Keeps the Mac awake while a backtest, a `--dashboard-only` rebuild or an hourly data pull runs: starts macOS's `caffeinate -ims` (`config.BACKTEST_KEEP_AWAKE_COMMAND`) for this process before anything is fetched, and it ends with the run. A closed lid still puts the Mac to sleep, so keep it open and plugged in. If the command cannot start, one WARNING says so and the run goes on |
| `step_log.py` | Logs what each step of a backtest cost: a "Step:" line with its time, the main process's peak memory so far and the free disk space; and, as a run starts, a WARNING when less than `config.BACKTEST_MIN_FREE_DISK_GB` (50 GB) is free |
| `parallel.py` | Runs the dashboard's Rebalance, "Skip if closing within" and Sell simulations in several worker processes at once, and deals with one that crashes, hangs, runs out of memory or cannot start |
| `resume.py` | Keeps what those worker processes have finished until the page is written, so a build that stops can be taken up again |
| `historical.py` | Fetches and disk-caches historical settled market metadata (from two API endpoints, sharded into parallel per-day slices that are cached individually so interrupted or repeated fetches resume instead of re-walking months of history) and hourly candlestick price series needed by the backtester (candlesticks are fetched in parallel across tickers and cached per ticker, so workers never share a cache file and a repeat run re-reads them from disk; each candle keeps the hour's whole record — closes, the contracts traded, each side's open/high/low, the traded-price block and the open interest — in a gzipped file under `backtest_cache/candlesticks_v3/`, which is reused only under the current candle-fields version; the older `candlesticks/` folder is never touched). Also caches Kalshi's /series listing (`load_series_categories()`, each series' category and tags, fetched again on every call with a client; `load_series_fee_multipliers()` reads each series' fee multiplier from the same cache file, which `load_series_categories()`'s one fetch refreshes for both (the backtest alone may add the fees to an older file with one fetch, `upgrade=True`), and nothing prices a fee on it yet) and owns the one rule that files an event under a category and FIRST tag (`series_ticker()` / `series_labels()`), which the backtest dashboard, the live category/tag filter (`main._filter_by_category`), a production run's result and the Live trading tab use, and the one rule that files a pair by category for per-category k (`listed_category()`: the category Kalshi's /series listing gives an event's series, "Uncategorised" for a blank one, and none for a series the listing lacks, never a guess from the ticker), which `main._with_categories` and `seller.plan_trims` use, and in the backtest `backtester._observation_category` (each `k̂` observation per-category k's tables count) and `backtester._record_category` (each candidate its simulation prices), on the same event ticker, and reads, for the backtest, each pair market's event fee override and its event's report-only facts, its settlement sources and its mutually_exclusive flag (`load_event_fee_overrides()` and `load_event_facts()`: cached in `backtest_cache/event_fee_overrides.json` and `event_facts.json`, one paced read-only GET per new event, at most `config.EVENT_COMPETITION_MAX_LOOKUPS` a run; an event it cannot read is left out and asked again next run). It also holds the candle bid rule a sale reads (`usable_candle_ask()` and `candle_sale_bids()`, which the backtest and live selling both use, and `bid_before()`, which only live selling uses, to read a recent candle's bid; plus two readers `seller.plan_trims` calls (`seller.plan_add_ons` reads the first too, through `_Reads.ask_then`), `ask_before()`, one side's latest usable asking price at a past moment, and `candle_reads_bid()`, whether a candle could show a given best bid) and `recent_candles()`, which fetches a market's hourly candles over a window for a live run (the days before a sale's checks, or the 7 days before a held pair's last fill for a trim's price then and an add-on's) without reading or writing the candle cache, keeping each candle's end time, YES and NO asks, contracts traded, YES bid and open interest (the fields the pair database reads; the seller reads the end time and the two asks, and live model scoring, `model_live.py`, reads all six through `pair_features.leg_history`). |
| `treasury.py` | Downloads the 8-week U.S. Treasury bill's auction yields from the Treasury's Fiscal Data API (one open, no-key, read-only GET, retried like every other market-data read) for the backtest dashboard's Sharpe and Sortino ratios to subtract — on each day of a curve, the yield of the most recent auction on or before that day, not one fixed hurdle. Every successful download is saved under `backtest_cache/treasury_bill_rates.json`; the loader never raises — on any failure it falls back to the last saved copy, and with none to "unavailable" (every ratio then subtracts 0%, and the dashboard's header says so). Reporting only: nothing sizes, prices or settles on it, and no order-path module may import it (`live_portfolio.py` does, for the Live trading tab's ratios, and `live_dashboard.py` downloads the yields; both only read). Every Sharpe and Sortino on the dashboard subtracts it — the performance cards, both benchmark rows, the per-`k` table, the scenario explorer and every filter-bar view — through `dashboard.generate_dashboard(risk_free=...)`, whose header line names the rate (or says none was supplied). A strategy curve is charged the yield only on its capital in open trades (each day, the previous close's share of the portfolio held in open trades, valued as the curve values them — at market, or at cost without fees for a trade with no quotes — so a trade is charged for the days it is held); idle cash is taken to earn the same yield, since the backtester books it at 0%. The S&P 500 row is fully invested and is charged the whole yield. `backtest.py` calls `load_risk_free_rates()` after the sweep, just before the dashboard, and hands the result in. |
| `glossary.py` | The short dictionary of the scores the dashboards show (what each means and why it is useful), as `TERMS` (each term tagged with the pages that show it) plus `terms_link_html(page)` and `terms_section_html(page)`. The backtest dashboard links to it from under its title and shows it as its last section; the Data page, the Pairs page and the Models page render their own share of the same text. Reporting only; imports the standard library alone. |
| `depth_model.py` | The backtest's model of order-book depth. Backtest only: no live module imports it; `backtester.py` and `backtest.py` do. Kalshi keeps no historical order books, so this saves snapshots of live books, fits a table of how many contracts typically rest near the best bid (the median over every saved ladder, by 24-hour volume and best-bid price; a cell with too few ladders reads its volume row, then the whole table), and builds a synthetic book from it for any market and moment (`book()`), whose top levels reproduce the quoted prices and which the backtest sizes each trade over; a backtest sale walks one side of it (`bid_ladder()`, for a bid from 1c to 99c). `volume_24h()` is the one definition of a market's trailing volume, read from the candles at every checkpoint and at each daily check before a sale. `python3 -m kalshi_betting.depth_model snapshot [--markets N]` saves a snapshot (read-only requests, no orders; about 2,000 open non-combo markets, under `backtest_cache/depth_snapshots/`); `load_depth_model()` fits every saved snapshot and returns `None`, with a WARNING, when none is usable; `backtest.py` calls it before the fetch. |
| `market_details.py` | The backtest's side data about markets, and the checks that it agrees with itself. Backtest only: no live module imports it; `backtester.py` does. It reads each pair market's full record (timing fields, numbers, strikes and rules text) from `/markets` and `/historical/markets`, 100 tickers a request, and every trade of each pair market from `/historical/trades` or `/markets/trades`, and caches them under `backtest_cache/` (details one record per line in `market_details.jsonl.gz`, settled and finalized markets only, appended to and never rewritten; a market's trades only when the walk reached its end and the trades add up to the market's own volume). The groupable markets that form no pair are not loaded: there are a million of them on a 365-day window. It checks that a market's candle volumes, its trades and its own `volume_fp` agree, that each hourly candle's open, high, low and close are in order, that trade prices and ids are sound, and that its settlement value and timing fields agree with its result and each other. `capture_scheduled_closes()` saves every open market's live close time, and `learn_close_rules()` learns from those captures, per series, which timing field (with a fixed offset) gives the close a live run saw; with `config.BACKTEST_SCHEDULED_CLOSE` on (the default) the backtest reads that scheduled close for days to maturity, the ranking and a cross-event pair's order, gap and horizon, and a series with no proven rule keeps the realized close. Nothing else in this data decides a trade. Two read-only commands: `python3 -m kalshi_betting.market_details capture-closes` and `check`. |
| `backtester.py` | Replays the strategy on settled markets: groups them into candidate pairs (including, behind `TIME_SERIES_SAME_EVENT_LADDERS`, two dated rungs of one event's deadline ladder — formed by a separate, deliberately unwindowed per-event sub-pass and ordered and gapped on their stated deadlines through the same `scanner.stated_deadline()` / `same_event_ladder()` the live finder uses), scans weekly snapshots at its own entry checkpoint — `config.SCHEDULED_RUN`, Monday 09:00 America/Los_Angeles (16:00 UTC under daylight time, 17:00 UTC under standard time), while live runs come twice a day — for every Monday each pair was tradeable, refusing before any fetch a schedule whose run time falls on another date in UTC or on a clock change — at a BACKTEST time-series spread band (`_entries_for_band()`, `_find_entry()`) that never reaches live trading, which reads its own band, the saved live defaults' (or `main.py`'s own `--spread-min` / `--spread-max` for one run) — the two apply the same spread tests, pinned to one verdict by `tests/test_backtester.py::TestLiveBacktestSpreadParity` — enters each time-series pair on the earliest of those Mondays whose Kelly fraction is positive at the pair's `k` (the simulated `k`, or in per-category k's runs the one that Monday's table gives it, both read through `config.pair_interval_discount`) and on which it can be taken (it simulates time-series pairs only, and refuses any other entry with one WARNING before scoring it), holding at most one open time-series pair per ladder — a pair skipped one Monday for a busy ladder or for cash that cannot buy one contract pair is tried again on its next such Monday (as a live run would try it again at its next run; the backtest checks once a week, live runs twice a day) — applies Kelly sizing on each Monday's portfolio value (the cash plus every open trade at market: each leg at the latest usable ask of the side it holds at the checkpoint, at its payout once its market has paid out, and the whole trade at cost when it has no quotes) and on the cash left, through the live sizing code (`scanner._enrich_pair` walks a modeled order book built from the depth model and each market's 24-hour volume, then `strategy.compute_trade` picks the count; with no depth model, or no volume data for a market that Monday, the trade is sized at the candle prices, the top of the book, and counted), never spending more than the cash left, so a trade the cash left cannot buy in full is shrunk to what it can buy (as a live run sizes on its cash plus Kalshi's value of its positions; the two valuations of open positions can differ either way), records the average price each trade paid on each leg (`BacktestTrade.fill_price_a`/`_b`) and its actual P&L from settlement outcomes, and builds a daily equity curve that opens one day before the start date at the untouched initial balance, so a trade entering on the first day of the window shows its day-0 charges as a real daily return and a real drawdown. The curve is a portfolio value, not a cash balance: an open position is valued at market at the end of each day it is held (each leg at the latest usable ask of the side it holds, from the backtest's own hourly candles — an empty book, an unreadable candle or a NO ask at the fetch's 0.99 clamp keeps the last usable one — the price it paid before its side has had a usable ask, its payout once its market has paid out; the whole trade at cost when it has no quotes), so committing capital does not move the curve, a swing while a trade is open does, and every curve still ends at the starting balance plus every trade's profit. The quotes are sampled once per market from the candles already fetched (`_attach_leg_quotes`) and carried on each trade as `BacktestTrade.marks`; open trades were valued at cost until 2026-09-30, so results recorded before then are not comparable. The work is split at the band and the interval discount `k`: `_prepare_candidates()` (fetch through candlesticks) depends on neither, `_entries_for_band()` depends only on the band, and `_simulate_at_discount()` — the Kelly gate, P&L, equity curve — depends on `k`; `_sweep_from_candidates()` composes all three into the band x `k` x population scenario grid (`SweepPoint`, `HalfSplit`, `BacktestSweep`) the dashboard's scenario explorer renders — and, with `tier_off_sweep` (which the CLI turns on with the band sweep), re-runs every band a deadline-gap tier floor binds at with the tier floors off, so that band's floor alone gates the spread (`BacktestSweep.tier_off_scenarios`, backtest only; every tier-on figure unchanged). Pair extraction looks for time-series pairs only and accounts for every pair of every group's members, each on its own silent-at-zero line — the three wording reasons, the one-series rule's two tests (identical wording, and a shared event title, each on a line of its own), the stated-deadline check of a pair on two events (one day spelled two ways, and stated days more than 30 days apart, each on a line of its own, with the pairs whose stated day could not be read counted on a third; `_find_entry()` also refuses, uncounted, a pair whose closes run against its stated days or tie, through the same `scanner.cross_event_deadline_check()` the live finder calls), the same-event skip, each ladder reason, the pairs its close-date window never visits and the members with no readable close time — and the size of the grouping is logged on every run, zero included, so a run that forms no pairs still logs why (M10). The per-trade Kelly size cap is a simulation parameter too (`_simulate_at_discount(size_cap=)`, default `config.BUDGET_FRACTION`, applied through `config.pair_size_cap`, as live sizing caps it), and `run_backtest_sweep(cap_sweep=True)` — on by default in the CLI — adds a lazy `CapSweep` over every other cap of `SIZE_CAP_SWEEP` (5% to 95%, and 1.0, shown as off) for the tier-on grid, and a second one over the tier-floors-off runs (`BacktestSweep.tier_off_cap_sweep`, seeded from their own points) when those ran too, each simulated one (band, `k`) cell at a time when a report reads it. `run_backtest_sweep(rebalance_sweep=True)` — on by default in the CLI too — adds the dashboard's "Rebalance" family, `BacktestSweep.rebalance_sweep` (a `RebalanceSweep`), whose every simulation both adds to a pair it still holds (`_simulate_at_discount(add_to_held=True)`, an add-on sized on the same portfolio value, the pair's stake its open trades at market plus the fees paid for them) and sells a held pair down to its Kelly size (`trim_to_kelly=True`; a lone leg too, the later market of a time-series pair once the earlier one paid out $0; `_kelly_trim` is handed that checkpoint's `LiveSettings`, never a bare `k`, and reads the pair's chance of paying through `config.held_pair_kelly_prob`, as a live trim does) at each day's check (a rebalancing run's quotes hold a checkpoint every day; new pairs are still bought, and take-profit sales made, on Mondays alone, and a day between two Mondays may only add to or trim a held pair), once at least `REBALANCE_MIN_DAYS_SINCE_TRADE` (7) calendar days, or the wait the run asked for (`rebalance_wait_days`), have passed since the last trade on that pair (`_last_trade_day` gives that day and `config.rebalance_rested` the test; see [Rebalancing held pairs](#rebalancing-held-pairs)), never one without the other, over the tier-on grid and the tier-floors-off runs, for the "all" population only, nothing of it simulated during the run; without it a pair trades at most once. With `move_sweep=True` as well (also the CLI's default) that family carries every minimum price movement of `config.MIN_PRICE_MOVES` (`RebalanceSweep.min_moves`), and `RebalanceSweep.move_grid` reads a scenario at every minimum while simulating only the ones that change it (a minimum that changes nothing is a `SameMove`, naming the run it repeats). With `maturity_sweep=True` too (also the CLI's default) it carries the "Rebalance until" choices besides "maturity" (`RebalanceSweep.maturity_days`, 1 and 7 days), and `RebalanceSweep.maturity_grid` reads a scenario at every choice and minimum from the runs at "maturity" a report already read, simulating only the ones that change it (a cell that changes nothing is a `SameMaturity`, naming the run it repeats); the dashboard reads them as it is built, and its "Rebalance until" select shows them while Rebalance is yes. With `wait_sweep=True` too (also the CLI's default) it carries the other waits after a trade of `config.REBALANCE_WAIT_DAYS_CHOICES` (`RebalanceSweep.wait_days`, 1, 2 and 3 days beside the run's own 7), and `RebalanceSweep.wait_grid` reads a scenario at every wait, choice and minimum, simulating only the ones that change it (a cell that changes nothing is a `SameWait`, naming the run it repeats); the dashboard reads them as it is built, for its "Wait after a trade" select. `run_backtest_sweep(category_k_sweep=True, series_categories=...)` — on by default in the CLI, which hands it Kalshi's /series listing; `--no-category-k-sweep` turns it off — runs per-category k (DR-81; `docs/claude/known-gotchas/per-category-k.md`): `_sweep_from_candidates()` takes the option's entries (tier floors off, spread band 0–1, "Skip if closing within" off) from the close family, the tier-off family or one more scan of its own, and after the primary point `_category_k_results()` files each of their `k̂` observations under its Kalshi category (`_observation_category`, which is `historical.listed_category` of its event ticker; no table at all, with one WARNING, when the listing could not be read), builds the all-time table from every one with a mid-spread band and a settlement day and, for each day from the one by which `config.CATEGORY_K_MIN_TABLE_CANDIDATES` (100) had settled, a walk-forward table built only from the candidates settled before it (`_DayTables`, each table by `_category_k_table`, its cells' `k̂` from `_calibration_bucket` held to 0–1). When 100 had settled before the run's last Monday it makes four direct `_simulate_at_discount()` runs handed those tables and the listing (Rebalance no, and Rebalance yes until maturity, 1 and 7 days before it), at the saved live defaults' per-trade cap and, for the three that rebalance, their wait after a trade when the run read them, else the run's own: each candidate is filed by `_record_category` (the same function on the same ticker), each day's Kelly gate, sizing (`_size_trade`) and Kelly trims (Mondays, and for the three runs that rebalance the days between them, for add-ons and trims alone) read the pair's `k` from that day's table (the all-time table on the days before the walk-forward tables start), a day with no table buys, adds and trims nothing, each trade records its Kalshi category and `k` (`BacktestTrade.kalshi_category`, `interval_discount`) and each run's point names its tables by the all-time table's digest (`SweepPoint.category_k_digest`). It then scores the table's forecast against the run's single `k` (Brier score and log loss) over the candidates a walk-forward table priced, counting the rest by why they were left out, and returns a `CategoryKResults` (`BacktestSweep.category_k`, logged as one INFO line; the backtest page's Per-category k Table section shows its table, counts and forecast scores, and with the four runs the build that writes the page also writes the table beside it as `k_table.json`, which no live run reads). With fewer than 100 settled before the last Monday, nothing is run or scored and only the all-time table and its counts are kept. It also builds the pair database's list of potential pairs (`potential_pairs()`: every potential time-series pair settled since 2024-01-01, found by the same pair search with a wider filter of its own, with its markets' candles fetched into the candle cache), which `backtest.py` hands to `pair_db.write_pair_data()` on every full run. Handed a model training run (`run_backtest_sweep(..., model_run=…)`, which `backtest.py` hands it on every full run unless `--no-models`), it also replays each trained model and the saved live settings from the first day of each tested month to the last day of data, on the pairs whose outcome was known by then (their later deadline 14 days past), and scores each column's forecasts on the training's test hours with 90% ranges, and replays each trained model again at every size cap the Backtest tab offers and four rebalancing choices over the run's own dates from the first tested month, with no 14-day rule and no exclusions (`_model_cap_replays()`, `ModelResults.cap_replays`, which the Backtest tab's Model based trading and Model menus show), keeping the lot as a `ModelResults` (`BacktestSweep.models`, for the Models page) only when it passes `model_results_problems()`; handed training's failure reason, it keeps the saved settings and that reason alone. See `docs/claude/known-gotchas/pair-data-and-models.md` ("The model replays"). |
| `dashboard.py` | Generates an HTML performance report from backtest results, self-contained but for its chunk files (`backtest_dashboard_files/` beside it: every scenario but the run's own, and the Sell select's) — nine sections (ten when the run built a per-category k table): cumulative return lines (total plus one each for ladder and cross-event pairs) / Sharpe/Sortino/drawdown KPIs plus mean and median return per trade and the median monthly return, returns decomposition (P&L by Kalshi's official category and by category · tag, with a per-group table), time-series spread calibration (each traded pair's entry mid spread — the later market's midpoint minus the earlier one's, a midpoint being halfway between a market's YES ask and its YES bid: the market-implied probability that the event lands between the two deadlines, and the input the forecast reads — against the rate the pairs settled A = NO, B = YES, with Brier score and log loss), an interval-discount (`k`) calibration section (the pooled empirical `k̂`, one equity curve and a per-`k` table at the primary spread band with the tier floors on, which the filter bar's `k` and size cap move), two Portfolio Performance cards with the selection's empirical `k̂` and `k̂ − k` (the `k̂ − k` red when positive, i.e. the sizer sized too big; under the `k̂` its 95% confidence interval, counting each event once), an empirical `k̂` breakdown (a bar chart and table of `k̂` by Kalshi category, by tag or by spread band, each bar naming its entries and distinct events, with a Group-by `<select>` of its own and a dashed line at the page's `k` — the run's own as rendered, the filter bar's once one is chosen), a Per-category k Table section when the run built a per-category k table (DR-81, see `docs/claude/known-gotchas/per-category-k.md`; read from `BacktestSweep.category_k` and never moved by the filter bar: the `k` of each Kalshi category in each band of mid spread with its candidate count, marked where a cell borrows its band's or the overall `k` or sits at `k` 0 or 1, the band row, and, when the option ran, from which day its walk-forward tables started, the table's forecast scored against the run's single `k` (Brier score and log loss) and the four runs' size cap and wait after a trade, or, when it did not run, why; with saved live defaults that hold such a table, the header's live-rule line names that table and never a `k` or size cap of the bar, and points at this section, and the page's three "live sizing reads" captions name that table, never the saved `k`), a scenario-explorer section over every spread band x `k` x per-trade size cap of the band sweep (a fragility banner for the cap shown, a spread-band x `k` heatmap whose metric menu offers mean, median and total return, Sharpe ratio (blank on a cell with no trade), H1/H2 returns, trade count, each band's empirical `k̂` and `k̂ − k` — both red where `k̂` exceeds `k`, as on the cards — a one-row-per-band `k̂` table, and a per-population KPI table, with band, `k` and size-cap `<select>`s of its own — and a Tier floors `<select>` when the run carries the band sweep's tier-floors-off runs — that the filter bar also moves; its data comes from the same one walk as the bar's and ships as one gzip-packed block per size cap, plus a tier-floors-off block per size cap, each unpacked only when chosen), trade diagnostics (best and worst five trades with each leg's side, price, close date and settlement), risk metrics, and an S&P 500 benchmark comparison whose download window opens on the same date as the equity curve's leading initial-balance row. The page header names the run's primary spread band, same-event-ladder setting and per-trade size cap (and whether the size-cap sweep ran), and, on the lines under them, the entry checkpoint every trade was entered at — the backtest's weekly entry time, `config.SCHEDULED_RUN` (the live runs are at other times), and, when the run applied "Skip if closing within", that it bought only contracts closing at least that many days after it — and how the primary scenario's trades filled: how many walked a modeled order book (and from which depth snapshots) and how many filled at the top of the book, or, in red, that no depth snapshot was usable so every trade did. An Extra data line under it names the scheduled close (and how many pair markets used one), the stale-quote check's hours, the volume cap and the fee multipliers charged as listed, each `off` when the run turned it off, then whether every integrity check over the pair markets passed (in red, naming each failing check, when one did not) and Kalshi's crossed candles, which are its own data and never a failure. The trade rows show the average price each leg paid and, when known, a leg's scheduled close where it differs from the realized one, its quote's age at entry and the share of the next day's volume the trade took, and the Kelly scatter prices the legs at it, with a time-series trade's chance of profit read from the mid spread of its entry quotes, as the live sizer reads it. A sticky filter bar at the top — Per-category k, Spread band, Tier floors, k, Size cap, Skip if closing within, Rebalance, Min. price movement, Rebalance until, Wait after a trade, Sell, Min. days to maturity, Exclude categories, Exclude tags — re-scopes every trade-derived section (performance, decomposition, calibration, diagnostics, risk, the benchmark's strategy row) to another scenario's own run — a spread band at a `k` and a per-trade size cap (5% to 95%, or off, when the size-cap sweep ran; the run's own cap otherwise), each a standalone simulation, the caps other than the run's own simulated as the page is built — and/or to the trades left after leaving out some of its Kalshi categories and some category · tags of others (the series' first tag, so breakdowns partition; Exclude categories and Exclude tags are check-box menus: ticking a category removes its trades, ticking a tag removes that tag's trades in its category, every other tag counting in full, and nothing ticked in either shows the whole run — what the live filter's rule keeps when it excludes the categories and tags ticked, which is what the bar passes the dashboard's Trading tab; ticking every tag of a category leaves nothing of it; two tags of one category that differ only in letter case, which Kalshi lists a few of and the live filter reads as one tag, are ticked and unticked together, and categories that differ only in case are excluded together) of that run, whose return, drawdown, Sharpe, Sortino, median monthly return and benchmark row are then its contribution — the starting balance plus its trades' P&L as the run booked them — not a standalone simulation. A selection that leaves everything, one category or one tag (every other tag of its category ticked and every other category excluded) shows figures computed when the page was built; any other (excluding one category of three or more that hold trades, say) is combined by the page itself from each tag's own figures, and the summary line says so (Python adds each group's P&L and mean return with its own compensated sum, which the page's script repeats, since pandas 3.1 adds a sorted group with numpy's `reduceat` and could differ in the last bit). Its Tier floors choice switches every band between the run as simulated, with the 0.15/0.30 deadline-gap tier floors applied, and the band's run with them off — its own floor alone, from the tier-floors-off runs the CLI's band sweep also simulates (backtest only, at every size cap: the run's own cap from those runs themselves, every other from the lazy tier-floors-off size-cap sweep, simulated as the page is built — a run or a page without that sweep has a band the tiers bind at with the tier floors off at the run's own cap only, and the bar says so at any other); a band whose floor sits at or above both tiers was never simulated again, because the tiers never bind there, so its off view is its tier-on run, at every size cap, and says so, and a run without those runs (`--no-band-sweep`) keeps the select disabled with a "(not simulated for this run)" note. The header's trade count follows the selection too, the `k̂` breakdown and the two `k̂` cards move to the same band, tier setting and selection (the breakdown's dashed reference line, and the `k̂ − k` card, to the chosen `k`), and the Interval Discount (k) section to the chosen `k` and size cap (still at the primary spread band, with the tier floors on — it never follows the Tier floors choice) — that chart regroups the band's own `k̂` population (every time-series candidate entry, measured before the Kelly gate), not the run's trades. Every view is computed in Python by the helpers the sections render with and shipped gzip-packed — one small base block, and one chunk per distinct scenario trade list (scenarios that traded equal lists at one `k` share it), which the page unpacks only when that scenario is chosen, so a large grid does not slow the page's load; the page is streamed to disk piece by piece, never joined into one string (only the run's own packed chunk is held until it is written: every other is parked on disk the moment the walk packs it, in a private folder inside `backtest_dashboard_files/`, and renamed into the build's folder as the page is written). When the run made per-category k's four runs (Rebalance no, and Rebalance yes until maturity, 1 and 7 days before it), each run's trade list is a chunk file of its own too, priced at each trade's own `k` (its best and worst rows name it), which the bar's Per-category k menu shows at Yes; the Exclude menus list a category or tag only those runs traded, at 0 trades. The menu offers Yes only on a page that can show every value those runs held (otherwise a grey note names what the page lacks, `dashboard._catk_why`); at Yes Rebalance and Rebalance until pick among the four runs, every other select and both Exclude menus are held at the runs' values, the single k's figures under the same rules sit beside the performance cards, and each section that cannot follow the choice says what it shows; in the live dashboard Yes proposes the runs' table to the Trading tab, and a proposal naming this page's table opens the bar at Yes, its red note naming a Trading-tab size cap other than the runs', and, with Rebalance yes, another wait after a trade (live runs at Yes still cap each trade, and wait, as the Trading tab says). The bar's band, Tier floors choice, `k` and size cap also move the Scenario Explorer's own selects to the same scenario — each only when the bar's choice on it changes, so a choice made in the explorer survives a category or tag change (they stay usable on their own), and a move the explorer has to refuse (a size cap it holds no tier-floors-off data for — none when the tier-floors-off size-cap sweep could be read; otherwise every cap but the run's own, whatever the band, unlike the bar — or a block it cannot unpack) is named on its status line and applied again on the bar's next change; category and tag reach neither it nor the Interval Discount (k) section. Set to off, the explorer's banner, heatmap and `k̂`-by-band table switch to the tier-floors-off grid and its KPI table, calibration table and equity curve read the tier-off cells — a band the tiers never bind at shows its one run — and its equity curve re-autoranges on every redraw, so a zoom never carries into another band, `k`, cap or setting; the bar's summary line says what it reaches on that page. Its Rebalance choice — no, the run as simulated, or yes — shows the same scenario re-simulated so that, at each day's check, a held pair with room below its Kelly size is topped up and one that has grown past it, or past the size cap, is sold down to it (so a pair the run still holds can be bought again on a later day, sized so old and new together, with the fees paid, stay within the size cap's share of the portfolio value), its hover text naming how many days a pair must go without a trade first (7; held pairs are checked every day, so the wait decides on which day a pair may next be rebalanced). Like the size cap it re-scopes the trade sections, the header's trade count and a category or tag slice, and the dashboard's Trading tab follows the choice (as the live defaults' `rebalance`; when the saved live defaults rebalance, a grey note after the Exclude menus says that Rebalance no proposes turning that off); the `k̂` figures do not depend on it, and the Scenario Explorer and the Interval Discount (k) section never follow it and always show no rebalancing, which the summary line says. While Rebalance is yes the summary line also says that each purchase that adds to a held pair, and each part a trim sells, counts as a trade of its own and, in the Risk section's Kelly chart, shows only what it added; Sell is also set to "no selling" and shut. Its Min. price movement choice, right after it — any, or 5c to 95c in 5c steps — makes an add-on or a trim wait until the pair's total price (the price of the sides held, added) has moved at least that far, up or down, since the last trade on the pair (for a held market whose partner has paid out, its own price); it is open only while Rebalance is yes, a minimum that changes nothing shows the Rebalance result itself, and the Trading tab follows the minimum shown (`off` for "any"). Its Wait after a trade choice, after Rebalance until — 1, 2, 3 or 7 days, the run's own 7 selected — makes an add-on or a trim wait that many calendar days after the last trade on the pair; it is open only while Rebalance is yes on a page that shows the minimums and the "Rebalance until" choices, a wait that changes nothing shows the run's own wait's result, and the Trading tab follows the wait shown (`rebalance_wait_days`; none with Rebalance no). The selects stay disabled with a short note where the page cannot show them: "(not simulated in this backtest)" for a run without the family (`--no-rebalance-sweep`) or without the minimums (`--no-move-sweep`), "(only the run's own wait was simulated in this backtest)" beside Wait after a trade for a run without the other waits (`--no-wait-sweep`), "(not available on this page; see the log)" for one the page could not use. With the tier floors off, Rebalance is shown at a band the tiers never bind at (off and on are one run there) and at each band the run's tier-floors-off Rebalance runs cover; at any other band it reads as not simulated. Its Sell choice — no selling, or sell at 80% to 100% of potential profit — shows the same scenario with each position sold whole once it has held that share of its potential profit for 3 days in a row, and its Min. days to maturity choice (1 to 7, 14 or 21 days; shut under no selling) holds a sale back unless at least that many days remain before the position's last market stops trading (see [Selling at a share of potential profit](#selling-at-a-share-of-potential-profit)); every level and minimum of every scenario with Rebalance no is read after the walk, in worker processes, simulating only the settings that differ, each new trade list is a file in `backtest_dashboard_files/<build>/` beside the page, and each band's chunk ids under each Tier floors setting are one block in the page (a band the tier floors never bind at uses its tier-on block for both), unpacked the first time a level is chosen there — both loaded only when chosen. Like Rebalance, Sell re-scopes the trade sections only, and the Trading tab follows the level and minimum shown as the live sell level and minimum of days (or `off` for both under no selling), so a live run sells at them once they are saved there. Its "Skip if closing within" choice, right after Size cap (off, 3, 7 or 14 days: the bot skips a pair, or an add-on to one, when either contract stops trading within that many days of the moment it looks), shows the scenario with that rule applied to the run's buying: the run's own choice is the primary, and each other choice the run worked out has results of its own, with no rebalancing and no selling, so there the Rebalance, Min. price movement, Rebalance until, Wait after a trade, Sell and Min. days to maturity selects are shut and keep their values (a grey note says so), and the Scenario Explorer, the `k̂` section and the Interval Discount section keep showing the run's own choice; a choice the page has no results for is shut and says "(no results)", and a page without the choices shows the run's own value alone, shut, with a note. The Trading tab follows a choice picked there (`off` or its days); until one is picked it keeps its own. The `k̂` cards are computed from the primary calibration itself, so they render even when the bar cannot be built. The bar's selects start disabled and are enabled once the page has unpacked its base block and the run's own scenario (the Tier floors select only when the run carries its tier-floors-off runs, the Rebalance select only when it carries the Rebalance family, the Min. price movement select only while Rebalance is yes and the run carries the minimum price movements, the Sell select only when it carries the sell family, the Skip if closing within select only when the page carries the other choices, and the Min. days to maturity select only while Sell names a level), and each chart is redrawn from its layout as first drawn, so a zoom never carries into another selection; a later choice supersedes one still loading, and a scenario the run never simulated says so. If the filter's data cannot be built, the page is still written, without the bar and with a notice in its place; if the size-cap sweep cannot be simulated, the bar offers the run's own cap only and the header says the sweep could not be used; if only its tier-floors-off half cannot be, the bar keeps every cap with the tier floors on, offers the run's own cap with them off, and the header says so. The bar has no button: shown in the dashboard's Backtest tab, it and the dashboard's Trading tab (the defaults server's trading page) show the same settings, each following the other through the dashboard's tab page (see [The Trading tab](#the-trading-tab)). Both open on the Trading tab's first proposal (the live defaults in force, or, with none in force, what the Trading tab proposes instead); a choice on the bar (never one in the Scenario Explorer's own selects), simulated or not, moves the Trading tab, changing there only the settings chosen (a value off the page's menus, a setting of a view the page lacks, a category or tag it does not list and a sell level beside rebalancing stay as the Trading tab has them), and a change on the Trading tab redraws the bar for that scenario, which moves the explorer's selects as any bar change does. A red note on the bar names each setting of the Trading tab's proposal the bar cannot show, and says why a choice is not passed on: a scenario whose band, `k` or size cap the run did not record, ticks that keep no trade of the scenario shown, a name the defaults server refuses, or more than one proposal carries (more than 400 categories or 400 tags, a query over 65,512 bytes after `/confirm?`, or over 65,187 bytes as the trading page posts it back). Once a box is ticked or unticked, the ticks go as excluded categories (each category ticked in the Exclude categories menu, and each with every tag ticked in the Exclude tags menu) and excluded tags (the other tags ticked), which replace the Trading tab's but for names the page does not list; grey notes after the Exclude tags menu say what the Trading tab will propose in place of the saved defaults. Nothing on the page saves or trades: only the Trading tab's own Confirm and save (or Confirm and trade, which saves first when anything changes) does. Opened on its own, outside the dashboard, the page talks to nothing. Every run overwrites the one `backtest_dashboard.html` in the repo root, replaces its `backtest_dashboard_files/` folder, and writes `backtest_filter_names.json` beside it, the categories and tags the bar's menus list, which the Trading tab's own Exclude menus list (a page whose bar could not be built writes none, and removes an older one), and, when the run made per-category k's four runs, `k_table.json`, the table its Per-category k Table section shows (`config.K_TABLE_FILENAME`, as `config.k_table_text` writes it), which no live run reads: a full run without the four runs removes an earlier one, and a `--dashboard-only` rebuild never does. |
| `backtest.py` | CLI entry point for the backtest pipeline. Parses arguments (including `--latest-data`, `--interval-discount`, `--no-sweep`, `--same-event-ladders` / `--no-same-event-ladders`, the backtest-only `--spread-min` / `--spread-max` / `--no-band-sweep`, `--no-cap-sweep`, `--no-rebalance-sweep`, `--no-move-sweep`, `--no-maturity-sweep`, `--no-wait-sweep`, `--no-close-sweep`, `--no-category-k-sweep`, `--no-sell-sweep`, `--workers` (once named `--sell-workers`), `--no-resume`, `--no-eda`, `--no-pair-page`, `--no-model-page`, `--no-pair-data`, `--pair-data-only`, `--no-models`, `--dashboard-only` and `--accept-changed-simulator`), builds the historical API clients, takes the starting balance from `--balance` or else reads what the Kalshi account is worth now (`auth.read_account_balance`: its cash plus Kalshi's value of its open positions), fits the depth model from the saved order-book snapshots before the fetch (`depth_model.load_depth_model()`; its config echo ends with `fills=walked book (...)` or `fills=top of book (no usable depth snapshot)`), reads Kalshi's /series listing once (`historical.load_series_categories()`), rebuilds the pair database, `pair_data.sqlite` (`_refresh_pair_data`: `backtester.potential_pairs()`, then `pair_db.write_pair_data()`, after the listing and the fee multipliers are read and before the sweep; a failed rebuild is one WARNING that changes neither the rest of the run nor its exit code; `--no-pair-data` skips it, and `--pair-data-only` rebuilds it, builds the Pairs page from it and stops, exiting 0 when the database was written and 1 when not; a rebuild that would keep fewer than 90% of the old file's pairs, or whose candle fill missed more than 5% of its markets, is refused and keeps the old file), trains the four models on that database in a separate process (`_train_models`, which calls `model_lab.train_in_process()` into `models/`, unless `--no-models`; a failed training is one WARNING that changes neither the rest of the run nor its exit code, and `--pair-data-only` and `--dashboard-only` never train), calls `backtester.run_backtest_sweep()` (handed the training run, or why there is none, for the Models page's results, and that listing, by which per-category k's tables file each candidate, with per-category k on unless `--no-category-k-sweep`: `category_k_sweep`, DR-81) then `dashboard.generate_dashboard()` (handed that listing too, by which it files each trade; its header says where the starting balance came from; a full run lets it remove an earlier run's `k_table.json` when this run made no per-category k runs, and a `--dashboard-only` rebuild never does), and logs a summary of the primary result. Between the two it saves what the dashboard is handed to `backtest_sweep.pkl.gz`, stamped with a fingerprint of the simulator's code; `--dashboard-only` rebuilds the page from that file without running the backtest (no fetch, no Kalshi request), refusing a file whose fingerprint differs from the code's unless `--accept-changed-simulator` is given, and a file saved in an earlier format (before the one Rebalance family, before the live category filter became a list of categories to exclude, before per-category k's results were saved, or before each trade recorded the moment it paid out) always. Both paths end by rebuilding the Data page (`eda.build_eda_page`, the live dashboard's Data tab) with the run's sweep and listing, unless `--no-eda`, then the Pairs page (`pair_page.build_pair_page`, the live dashboard's Pairs tab, drawn with the run's k), unless `--no-pair-page`, and last the Models page (`model_page.build_model_page`, the live dashboard's Models tab, drawn from the sweep's model results with the run's Treasury bill yields), unless `--no-model-page`; a failure in any of the three is one WARNING and changes neither the exit code nor the pages built before it. |
| `pair_features.py` | The names of the pair database's columns and what each one means in plain words. The pair database is one SQLite file (`pair_data.sqlite`, gitignored) of settled time-series pairs, YES on contract A (the one whose wording states the earlier deadline) and NO on contract B, with one row for each pair for each whole UTC hour both contracts were open. `SNAPSHOT_COLUMNS` lists the 50 hourly columns (each contract's prices, the spreads, cost, fee and break-even, price movements and volumes over the last hour, day, 7 days and 30 days, open interest, hours to each stated deadline, and whether the pair could be bought); `COLUMN_MEANINGS` gives every column of every table and view its plain meaning, with units (the category and tag columns aside: the database's own `onehot_columns` table says what each stands for); `model_input_columns()` lists the columns a model may read, which never include an outcome, a ticker, a time or how long a pair lasted; and `checked_onehot_names()` checks the names of those 0-or-1 columns, one for each Kalshi category and tag a pair's contract carries. It also works out every column, as the one definition of each: `leg_history()` reads a contract's hourly candles into arrays, `pair_hours()` lists the hours a pair has rows for (every whole UTC hour from the first by which both contracts have a candle, stopping before the first of the two markets' closes and settlements), `snapshot_columns()` works out all 50 hourly columns for all of a pair's hours at once, each contract's prices at an hour read from its latest candle at or before it and no more than 7 days old, `deadline_end_ts()` gives the moment a stated deadline ends (00:00 UTC on the day after it), `stated_order()` and `pair_columns()` order a pair by the bot's own rule for two stated deadlines and give its two pair facts, `onehot_row()` gives its 0-or-1 values, `contract_labels()` files a contract under its series' category and tags, and `pair_paid()` gives what it paid. `pair_db.write_pair_data()` builds the pair database with them, `model_live.build_row()` builds a live pair's model row with them, and the tests call them too. Imports `config.py`, `historical.py` (its rule for a usable YES ask) and `scanner.py` (the order of two stated deadlines the live finder and the backtest share), never the backtester, the depth model or a dashboard; `pair_db.py`, `pair_page.py`, `model_lab.py`, `model_live.py` and the tests import it. |
| `pair_db.py` | The pair database's tables, its writer and its read-only reader. `create_layout()` makes the tables (`meta`, `contracts`, `pairs`, `snapshots`, `onehot_columns`, `pair_onehot`) and two views: `pair_hours`, every hourly row with both contracts' words and outcomes, and `modelling`, the rows a model may learn from, with the impossible pairs (A settled YES and B NO, which nested deadlines rule out) left out. It does so in two steps that can also run apart, `create_tables()` (the tables whose columns are fixed) and `finish_layout()` (the table of category and tag columns, the time index and the two views), and refuses more category and tag columns than SQLite allows in one table or view. `write_pair_data()` writes a whole database from a list of potential pairs (`PotentialPair`, two settled contracts as `PotentialLeg` records, everything about them already read) and a way to read each contract's saved hourly candles: it makes contract A the one whose wording states the earlier deadline, leaves out and counts each pair that cannot be used (a deadline it cannot read, both deadlines on one day, a repeat, a missing close or settlement time, a result other than yes or no, no candles, never open in the same hour), works out every column with `pair_features.py`, ending each pair's rows before the first of its two contracts' closes and settlements, and holds only a few contracts' candles (`config.PAIR_DATA_LEG_CACHE_SIZE`, 64) and a few thousand hourly rows (`config.PAIR_DATA_INSERT_BATCH_ROWS`, 5,000) at a time. It writes into a temporary file beside the database and swaps it in only once it is complete, refusing to swap while a file SQLite left sits beside the database, or when the build keeps fewer pairs than its caller's floor (`min_pairs`: a backtest run hands it 90% of the old file's pairs, counted by `stored_pair_count()`); a failure leaves the old database as it was. Before it starts, it removes the temporary files that builds killed outright left behind, once their process has ended, and never one whose process still runs. It returns a `PairDataSummary` and logs what it wrote, how long it took and its peak memory. `open_read_only()` opens `pair_data.sqlite`, or a file it is given, read-only (the connection it returns cannot change the file or open a second database), and refuses (`PairDataError`, naming the file) a missing file or a folder, one with a journal or write-ahead log left beside it or in write-ahead-log mode (SQLite may treat a file left beside it as part of the database, and opening a file in write-ahead-log mode creates files beside it), one that is not a SQLite database or cannot be read, one with no format or a format other than `config.PAIR_DATA_FORMAT`, one with a pair that has no row of category and tag columns, and one with a pair that disagrees with its two contracts' rows. From the package it imports `config.py`, `pair_features.py` and `memory_use.py` only (besides numpy and the standard library), never the backtester. The backtester imports its two records, `PotentialLeg` and `PotentialPair`, to build the list of potential pairs the writer takes (`backtester.potential_pairs()`), `backtest.py` hands that list to the writer on every full backtest run (`_refresh_pair_data`), `pair_page.py` and `model_lab.py` (which both open it read-only) and the tests use it too. See `docs/claude/known-gotchas/pair-data-and-models.md`. |
| `pair_page.py` | The Pairs page: a look at what the pair database holds, as one HTML page (`pair_data_page.html`, gitignored). `build_pair_page()` opens the database read-only and draws, with plotly, the database's size and span and the pairs left out (Overview), who pays by category, days between the deadlines, mid spread and hours to the deadline (Who pays), the spreads and bid-ask widths at each pair's first hour (Spreads), how each contract's mid price and each spread moved over 1 hour, 1 day, 7 days and 30 days, paid against lost (Movement), volume and open interest on a log axis (Volume and open interest), the pairs per category and tag (Categories and tags), the new pairs, the hourly rows and the share paid for each month (Over time), what every column means, how full it is and its typical values (Columns) and which columns move together (Correlations), then the Pairs page's Terms. The sections about movement, volume, the columns' typical values and the correlations read a sample of the hourly rows (at most about `PAIR_PAGE_SAMPLE_ROWS`, one hour in every K of each pair), and each says how many rows it read. It never raises: a database it cannot read gives a page that says why, a section that fails gives one line while the rest draw, and a page that cannot be written leaves an earlier one as it was. Reporting only: it writes nothing but its page, the totals are worked out in SQL, every name on it is escaped, and the page has no script of its own. Imports `config.py`, `glossary.py`, `pair_db.py`, `pair_features.py`, numpy and (for the correlations) pandas, never the backtester or the dashboards. Only `backtest.py` calls it, after the Data page on a full run and on `--dashboard-only` and right after `--pair-data-only`'s rebuild (`--no-pair-page` skips it); the live dashboard serves the page it writes as its Pairs tab (at `/pairs/`, with a short note in its place while the file does not exist), without importing it. See `docs/claude/known-gotchas/pair-data-and-models.md`. |
| `model_page.py` | The Models page builder (reporting only). `build_model_page(results, *, risk_free_rates, out_path)` turns the backtest's `backtester.ModelResults` (four models' and your saved settings' results, month by month) into one self-contained HTML file at the path it is given (`backtest.py`, the one module that imports it, names it `config.MODEL_PAGE_FILENAME`). Its first section, "Models and your saved settings", has a From menu and a Rows menu, a table with a column for each model and for your saved settings (as they were on the day they were read; the forecast scores, then the money a replay of each column made, worked out by the backtest page's own function), notes under the table and two charts side by side (account value and profit). Five more sections follow: the hourly entry check (would each model have bought a pair at some hour, and did those pairs pay), calibration (each model's forecast against how often its pairs paid), the top 20 input columns each model leaned on, by month (how each month's model did, what it trained on and the pairs left out of training) and plain notes on how to read the page, with the final model files and the kinds of model that have no results. It never raises and never changes the results it is given; a page it cannot write gives `None` and one warning. Every full backtest and every `--dashboard-only` rebuild builds it, last, unless `--no-model-page`; the dashboard's Models tab shows the file once it is in the project folder. |
| `model_live.py` | Live model scoring, the live side of model mode (a pinned, trained model's chance that a pair pays in place of `k`). `load_pinned_model()` loads the one model file a run's settings pin (`config.ModelPin`): it checks the file with `config.check_model_pin()` (in the models folder, not a link, its SHA-256 the pin's, listed in the manifest, trained under the library versions installed now), reads its bytes once, checks their fingerprint again and unpickles those same bytes, and refuses (`ModelLoadError`, one plain sentence) contents that do not fit: another format, kind, pair database format or set of library versions, no forecast method, or input columns the pair database's column rules cannot produce. `forecast()` is the one rule that reads a fitted model's output as each row's chance of paying (NaN, never 0 or 1, when it is not a finite number), which model training calls too. `scoring_hour()` gives the one hour a run scores at, the last whole UTC hour before the run started; `CandleReads` reads each market's recent hourly candles once a run (`historical.recent_candles`, the 37 days and 1 hour a row can read, `config.MODEL_SCORE_READ_WORKERS` at a time) and keeps those that ended by that hour; `build_row()` builds a pair's whole row exactly as the pair database's writer would (`pair_features.py`'s functions), A being the earlier stated deadline, then lays out the columns the model reads in its order. `score_pairs()` gives each priced pair a run may buy or add to the model's chance (`CandidatePair.model_p`) only when both contracts have a quote at most 168 hours old and its four asks and their mid spread are within 2 cents of the books just read (`config.quotes_held`), and says why it scored each other pair not (`ScoreReport`); `HeldScorer` scores one held pair for a live Kelly trim from the same reads. From the package it imports `config.py`, `historical.py`, `pair_features.py` and `scanner.py` only, and joblib only inside `load_pinned_model()`; `main.py` imports it and loads and scores in every run in model mode, real-money runs included, and `model_lab.py` imports it for `forecast()`. See `docs/claude/known-gotchas/pair-data-and-models.md` ("Model mode (DR-82)"). |
| `model_lab.py` | Model training (`python3 -m kalshi_betting.model_lab [--db PATH] [--out DIR]`, or `--show-pins`). `train()` reads the pair database read-only and trains four kinds of model, each forecasting from one hourly row's columns the chance that a pair pays: a logistic regression, a random forest, XGBoost and a small neural network (`config.MODEL_KINDS`, with their settings in `config.MODEL_PARAMS`). It tests them walk-forward: each tested month has its own model of each kind, which learned only from pairs whose outcome was known (their later deadline 14 days past, and both contracts settled) before the month began, calibrated on its newest event groups (an event group is the pairs that share an event on either contract, which resolve together), and forecasts that month's hours. It then builds a final model of each kind from every pair known by the last day of data, names its file by when it was trained and its SHA-256, and lists it in `models/manifest.json`; the forecasts are kept in `models/predictions.sqlite`, with two readers (`daily_forecasts()` for the backtest's model replays, `scored_rows()` for their scores). A later run trains again only the months whose data or settings changed. `forecast_metrics()` scores a set of forecasts (accuracy ratio, precision, recall, Brier score, log loss, share paid), each with its 90% range from resampling whole event groups, for the backtest's views of the results (`backtester._model_results`, which a backtest runs when it is handed a training run). `train_in_process()` runs `train()` in a fresh process: every full backtest run calls it (`backtest._train_models`, unless `--no-models`) and hands the training run to the sweep. From the package it imports `config.py`, `model_live.py` (for `forecast`, the one rule for reading a model's forecast, shared with live model scoring), `pair_db.py`, `pair_features.py` and `memory_use.py` only, and scikit-learn, XGBoost and joblib only inside the functions that use them; no live module imports it, `backtest.py` imports it to train the models on every full run, and `backtester.py` imports it only inside the functions that build the Models page's results. `--show-pins` checks each kind's newest final model files with `config.check_model_pin()` and prints a ready `--model` argument for `main.py`, which trades real money in a production run without `--dry-run`. See `docs/claude/known-gotchas/pair-data-and-models.md` ("The models"). |
| `defaults_server.py` | Human-run local web server (`./start_dashboard.sh [--seed]`, which runs `python3 -m kalshi_betting.defaults_server [--seed] [--no-browser]` from its own checkout, in the background beside the live dashboard, on `127.0.0.1:8765`) whose pages save the live defaults, `live_defaults.json`, and start live trading runs with them (see [The Trading tab](#the-trading-tab) and [Trade from the browser](#trade-from-the-browser)). Its trading page (`/confirm`), which the dashboard shows as its Trading tab, opens on the live defaults in force exactly as saved (for a file an older version saved, its values in their new form; with none saved, the seed values), or on the settings its address names (`--seed` proposes the seed values); a dropdown bar at its top, the backtest page's sixteen filter-bar settings in their order and words (model mode's two dropdowns, Model based trading and Model, first) with two of its own, Pair choice and K by days, proposes other values, each choice loading the page again, and under it the page shows the defaults in force beside the proposed ones with every change highlighted and, in red, every warning a live run would log about the proposed settings. Its Per-category k menu (`_category_k_menu`) offers No, Yes (the saved table, or with none saved the backtest's latest, `k_table.json`, read through `config.read_k_table_file`) and Yes (new table) (the backtest's latest where it differs), each table only when a save of it would be taken (`_yes_refusal`, through `config.stage_live_defaults`); at Yes the bar offers each toggle the table holds fixed at its fixed value alone, and the confirmation page shows the table whole (`_k_table_html`) with `_category_k_warnings`' red lines. A link's `category_k` is `off` or a table's 16-hex-digit digest (`config.K_TABLE_DIGEST_HEX_DIGITS`), turned back into the saved table or the backtest's latest; a digest neither holds is reported only once every other rule passes, a GET or a stale POST then showing the saved values' page at 409 with a banner naming it (`_home_page`, `_TABLE_GONE_BANNER`); a link that leaves the field out keeps the saved table, or the seed's per-category k off when none is saved or the link carries the seed's note, and while a table is kept that way a link that moves one of the nine toggles it holds fixed is refused (400) with a message of its own. A link's `model` (model mode, which prices each pair at a trained model's forecast in place of `k`) is `off` or the model file's 64-hex-digit fingerprint, turned back into the saved pin or the models folder's list entry with it (`config.read_model_manifest`, which the server reads afresh for each request), with the same rules as `category_k` (a fingerprint neither holds shows the saved values' page with a banner, `_MODEL_GONE_BANNER`; left out, the saved choice is kept, and a link may not then move a toggle model mode holds fixed); no save, trade or dry run with a model goes ahead unless its file is exactly a list entry and passes `config.check_model_pin`, while turning model mode off is never checked. Dry run and Confirm and trade in model mode size every pair at the model's chance; Confirm and trade sends real orders. Its buttons, always in one order — Dry run, Confirm and save, then, set apart below a red line, Confirm and trade — save the file (through `config.save_live_defaults`; with nothing changed, Confirm and save writes nothing and says so) or start `python -m kalshi_betting.main --mode prod` with every toggle as a flag, in its own session, its folder under `live_runs/` (Confirm and trade saves first when anything changes, and with nothing changed runs the saved defaults), and send the browser to the run's page (`/runs/<id>`, which the dashboard shows as its Run tab), which follows the run and then sums up its outcome from the result file the run writes (with a Sales table when the run sold or trimmed). `/trade`, the address of the separate trade page the trading page replaced, sends the browser to `/confirm`. Closing a tab cancels; a button that does not apply is shown disabled with its reason. A saved file an older version wrote (holding `add_to_held_pairs`, `trim_to_kelly` or `trim_min_rise`, which `rebalance` and `min_price_move` replaced, `categories`, the old list of categories to trade, which `exclude_categories` replaced, `tags`, the old list of tags to trade, which `exclude_tags` replaced, or `same_title_size_cap`, an extra per-trade cap on same-title pairs, which nothing replaced, since the bot trades time-series pairs only) is never traded: the trading page counts nothing as in force and offers the file's values in their new form (no category or tag excluded, no same-title cap), which one Confirm and save writes over it; when the old `categories` or `tags` listed names, every page that offers those values says in red that they trade every category, or every tag, and how to keep the old filter (an `exclude_category` or `exclude_tag` field for each one to leave out); the index and the saved page link to that page, and a link that still names one of the older settings (`category`, `tag` and `same_title_size_cap` among them) is refused, saying to open the trading page again from the dashboard's Trading tab or from the server's home page. A confirmation link names the categories to exclude as `exclude_category` and the tags to exclude as `exclude_tag`, each repeatable, at most 400 of each. It never serves the dashboard, listens on loopback only, answers one request at a time, and refuses a save or a run unless the request names this server (Host), comes from its own page (Origin), carries the token and the one-time nonce that page was built with, and finds the same defaults still in force (a page gone stale is shown again against the defaults now in force); a page posted twice does its work once. Its pages may be shown in a frame only by the dashboard's tab page (`127.0.0.1:8766` or `localhost:8766`), never by the backtest page; they only tell that page what they show (the trading page its proposal, a run page its run's id) and take no message from any page. A run is refused while one it started is still going, a real-money run while another live trading run, or the V2 probe, holds the machine's lock, and a real-money run after one that needed attention until a box is ticked. Its buttons are enabled only after the page has been visible for a second and the mouse moves or a key is pressed, and disabled once one is clicked; a choice in the dropdown bar leaves nothing on the page clickable until the page for it arrives. It never places an order itself and never stops a run. On start it opens the page asked for (the launcher passes it `--no-browser` unless `--seed`, since the live dashboard opens the page): with `--seed` the trading page proposing the seed values; otherwise its trading page, on the live defaults in force. When its port is already taken, it binds nothing and starts nothing: if the listener's `/checkout` names this checkout and the code this checkout has now, it opens that page from the running server and exits 0; if it names another checkout, or this one with code from before a change (a pull or an edit since that server started — stop it and start it again), or the listener is not a defaults server, it exits 2. Logs to `kalshi_defaults_server.log` (a start that finds its own server running logs to the terminal only). Imports `config.py` and `run_lock.py` only; nothing imports it. Its `/scheduler` page (the dashboard's Scheduler tab) starts the scheduler and lists each scheduled run's date, time and trades. |
| `live_portfolio.py` | Works out how the live account is doing, for the Live trading tab (reporting only: nothing trades, sizes or saves on it). Reads the account from Kalshi with read-only GETs — every fill, settlement, deposit, withdrawal and credit (the interest and rewards Kalshi pays in), then the balance and the positions — and the bot's trade log; matches each of the bot's purchases to the Kalshi order that made it (every other fill is "Other bets", the bot's sale orders included, which are read as sales by hand; a sale row in the log, a Kelly trim's included, is never a purchase); replays every fill and payout, oldest first, into a ledger of each owner's contracts and cash (a fill's direction from its `book_side` alone); values the account over time (each holding at its midpoint) just before the bot's first trade, at each of Kalshi's daily closes, at each deposit or withdrawal and now, by category; and works out each period's statistics (total return, profit, Sharpe and Sortino, mean and median trade, each category's return), the holdings now and whether the cash each run logged (above its sales, when it sold, and above its purchases) matches Kalshi's records. Each read adds one JSON line to `live_portfolio_log.jsonl`. See [Live trading tab](#live-trading-tab). |
| `live_dashboard.py` | Human-run, read-only local web server for the dashboard's tab page (`python3 -m kalshi_betting.live_dashboard [--no-browser]`, or started by `./start_dashboard.sh`): the tab page (the Live trading, Backtest, Trading, Scheduler, Data, Pairs and Models tabs, and a Run tab once a run starts) and the Live trading tab's data on `127.0.0.1:8766` (the account read from Kalshi through `live_portfolio.py` on every page load), and the backtest page with its chunk files, the Data page (`eda_dashboard.html`, at `/eda/`), the Pairs page (`pair_data_page.html`, at `/pairs/`) and the Models page (`model_dashboard.html`, at `/models/`) on `127.0.0.1:8767`, which the Backtest, Data, Pairs and Models tabs each show in a sandboxed frame, loaded the first time the tab is chosen and emptied again if the tab stays hidden for `LIVE_DASHBOARD_FRAME_UNLOAD_SECONDS` (5 minutes), so the browser frees the page. The Trading, Scheduler and Run tabs show the defaults server's trading page, its scheduler page and the latest run's page (`127.0.0.1:8765`) in frames of their own: the tab page only points those frames at addresses, passes the Trading tab's proposal to the backtest page and a choice on the backtest page's bar (while the Backtest tab is shown) to the Trading tab, and loads the trading page again each time its tab is chosen from another, so its buttons arm in sight. Two ports are two web origins, so nothing on the backtest, Data, Pairs or Models page can read the account. It formats every number and sentence the page shows, reads one account at a time, sends Kalshi GET requests only, never loads the order path, and refuses requests from other web sites. A second start reuses this checkout's running dashboard (it opens the page and exits); a port held by anything else is refused (exit 2). Logs to `kalshi_live_dashboard.log`. Imports `config.py`, `live_portfolio.py`, `historical.py`, `treasury.py` and `_http.py` (never `eda.py`, `pair_page.py` or `model_page.py`: it only serves the pages they write, and never opens the pair database); nothing imports it. |
| `v2_probe.py` | Human-run CLI that verifies the V2 order path's NO-leg mapping, fill-or-kill kill semantics, and the inter-shard transfer's centicent unit against the production account for roughly one cent of exposure. Its `--step yes-close` also verifies the one order shape live selling and live trimming send that no other step does, a reduce-only ask that sells a held YES: it buys 0.01 YES, sells it back, and PASSes only when the account reads flat and the sale's reply reports the 0.01 sold. Its closing reduce-only bid is priced at the top of the market's own grid (0.99 / 0.999 / 0.9999 by tick regime), the same level the rollback builder bids, so no loss floor can cause a FAIL unrelated to the mapping (a book with no reachable resting YES ask still can); `reduce_only` is what bounds that bid. A 2xx order body that is not a JSON object, in either step that reads one (DR-58), and — in the NO-buy step only — an object whose fill counts are unreadable (DR-60), are a clean FAIL that still reads the position, re-reads it after 1, 2 and 4 s while it reads `None` or `0`, and reports lookup-failed, position-open and genuinely-flat as three distinct outcomes, never a traceback out of the fill readers. Two of the unfillable-ask step's branches are recorded residuals — its unreadable-fill-counts branch and its `not killed` branch both FAIL without re-reading the account. The NO-buy step classifies readable fill counts into three outcomes, not two — a complete fill, a true kill, and a fill-or-kill invariant violation — so a partial fill FAILs naming the counts and re-reading the account rather than being reported as a clean kill with the account "still flat" (DR-20); the unfillable-ask step always read a partial that way. Both steps judge a 2xx on `fill_count` AND `remaining_count`, which is stricter on `remaining_count` than the live `trader._v2_fill_status`, which never reads it. The exchange's HTTP 409 kill response to a fill-or-kill (`trader._is_fok_kill`) is read as a kill — PASS on the unfillable ask, NEUTRAL on the NO buy, when the account reads flat — and the close's verdict is judged after re-reads 1, 2 and 4 s apart, stopping once the account reads flat, when the read after it is not exactly 0. Every re-read in the probe waits on the live bot's own pauses (`config.V2_MAPPING_ZERO_RECHECK_DELAYS_SECONDS`), through the live bot's one re-read loop (`trader._reread_position`). `--dest-shard` equal to the source shard is refused with a NEUTRAL at the top of the transfer step, before any transfer I/O, so it can no longer POST a net-zero self-transfer and then report a false in-flight FAIL (DR-22). It refuses to start (exit 2) on any `config.ORDER_API_VERSION` but `"v2"`. The FAIL lines that doubt the V2 path after a submission on an account the probe checked was flat tell the operator to stop trading and flatten any position on the probed ticker by hand in the Kalshi UI. The closing line depends on the result: after a FAIL it says to stop trading — and, for an order step, to act only on the position warnings printed above, never by itself to flatten, since a FAIL before anything was submitted opened nothing and the ticker may carry the bot's own position; for the transfer step, to check each shard's balance — and after a NEUTRAL it says nothing needs doing. Its informational fee check compares the exchange's `average_fee_paid` — per contract, by Kalshi's API reference, and including Kalshi's rounding of the order's total fee up to the account's balance precision — with the fee model per contract at the fill price: before rounding, as `config.fee_leg_exact(1, p)` for one whole contract, and rounded as Kalshi rounds the probe's order, which is the figure a 0.01-contract charge should match. It takes the machine-wide live-run lock (`run_lock.py`) for each step, its prompts included: with a live run trading it stops before contacting Kalshi (exit 2), and while it holds the lock a production run that starts, a scheduled one included, exits `50`. Never imported by the pipeline. |

### Order API version

`config.ORDER_API_VERSION` names the bot's order path, and `"v2"` is the only value it accepts: `main.py` and `v2_probe.py` call `config.order_api_version_error()` right after parsing their arguments and exit 2, with the reason on stderr, before logging is configured or any request is made, on anything else (another spelling such as `"V2"`, an empty value, `"legacy"`, …). The V2 path posts to `/portfolio/events/orders`: a fill-or-kill **limit** order with a dollar-string price, a fixed-point contract count, a `bid`/`ask` side on the market's single YES book, and an explicit `exchange_index`. V2 has no "market" order type, so the limit price is itself the price protection — the scanned price rounded up onto the market's own tick grid plus `BUY_SLIPPAGE_TICKS` ticks, which is a cap the older integer-cent `buy_max_cost` field could not express once MVE/combo markets moved to sub-cent ticks. A price sitting exactly on the boundary between two tick bands belongs to both, and the **finest** of them wins: taking the first match instead made the allowance ten times coarser at a band's upper edge, loosening a cap that is a bid. Because that limit applies per contract while the scanned price is an average over several book levels, `strategy.py` checks a candidate size against it before committing — otherwise the order asks for depth priced above its own limit and the whole fill-or-kill is killed.

Every V2 body also carries `self_trade_prevention_type`, a field the endpoint requires (it rejects a body without it with HTTP 400). The bot sends `config.V2_SELF_TRADE_PREVENTION_TYPE`, `"taker_at_cross"`: an order that would trade against another order on the same account is cancelled at that point. The two buy legs are fill-or-kill. The exchange kills one that cannot fill in full with an HTTP 409 error, code `fill_or_kill_insufficient_resting_volume` (`config.V2_FOK_KILL_HTTP_STATUS` / `V2_FOK_KILL_ERROR_CODE`), and the trader reads exactly that response as a clean non-fill — the pair fails, or rolls back, at once; any other error still goes to the position check. The rollback that unwinds a filled NO leg is not fill-or-kill. It is `reduce_only`, which the endpoint accepts only with `immediate_or_cancel`, so it buys back what is for sale and cancels the rest. It bids at the top of the market's grid (0.99 on a whole-cent market), so it buys from every seller whatever the price; the exchange fills it against the cheapest asks first, each at its own price. Every trade is sized so that, on a book that holds still, that comes to at most 12 cents of loss a contract (`config.ROLLBACK_MAX_LOSS_CENTS_PER_CONTRACT`); on a book that moved, the worst case is the NO price less one tick of the market's grid (1 cent on a whole-cent market) a contract, plus fees. Its count is always this pair's NO count, and it is sent only once this pair's NO order is known to have filled, so on a market the account already held it closes only this pair's contracts. When its reply says it closed only part of them, or none, as a whole number of contracts, the bot waits `config.UNWIND_REMAINDER_PAUSE_SECONDS` (1 second) and sends exactly one more unwind for exactly the rest; never a third, and never one after a reply that does not say what it closed. Anything still open is reported as `rollback_failed` for manual review, never as closed; its alert names how many NO contracts the unwinds closed and how many are still open, or says "up to" that many when there is no usable count (an error response, a transport error, or a body with no readable count).

The V2 side mapping — an `ask` on the YES book opens a NO position — comes from Kalshi's docs, so the first NO leg that fills in each process is checked against the account's positions (`trader._confirm_v2_no_mapping`): the position must move by exactly minus the contracts bought. Until that check gives a verdict, the run's pairs execute one at a time, for at most `config.V2_MAPPING_CHECK_SERIAL_BUDGET_SECONDS` (300 s; a killed NO leg or an unreadable account gives no verdict, and the next pair runs alone in turn). If the position moved any other way — an unchanged position, or one that does not read as a finite number, is re-read after 1, 2 and 4 s first, since the ledger lags a fill by about a second — the mapping is disproven: that pair stops with its YES leg unsent and its NO leg left for a human (`manual_review`), a CRITICAL says so and names any earlier pair that went ahead unchecked, and every pair that starts after it is stopped before anything is sent (`failed`) — within the 300 s that is every later pair; after it, pairs already running still send their NO legs. The run exits 20. The stop lasts only for the process, so each scheduled run checks again: after a disproof, stop the scheduler and undo by hand in the Kalshi UI what the CRITICAL names — flatten a market the account did not hold before the pair, and put one it did hold (a pair it added to, or an earlier trade) back to what it held, which the CRITICAL states in plain words (for example "30 NO contracts (-30)"), since closing it out would close those older contracts too. Each run the defaults server's Confirm and trade starts is a new process too, so stop that server as well if it is running (Ctrl-C in the terminal running `./start_dashboard.sh` or `python3 -m kalshi_betting.defaults_server`), and do not press Confirm and trade.

The arithmetic itself lives in `scanner.py` (`v2_limit_price()` builds the wire price, `v2_effective_cap()` states it in the leg's own side terms) and `trader.py` re-exports it. That is deliberate: `trader.py` imports both `scanner.py` and `strategy.py`, so neither can import it back, and a second copy of the formula is exactly how the size and the limit drift apart again.

There is no other order path to switch to. Kalshi deprecated its legacy `/portfolio/orders` order endpoints in June 2026 (its changelog entry of June 18, 2026: once deprecated, a call returns `Please switch to the V2 endpoints`), and the V2 side mapping was confirmed live on 2026-09-28 (a `v2_probe` PASS and the first live trades). If the V2 path ever misbehaves — `trader.py`'s NO-leg mapping check logs a CRITICAL, or a `v2_probe` step FAILs — stop trading (stop the scheduler daemon if it is running, and do not run `main.py --mode prod`; if the defaults server is running, stop it with Ctrl-C in the terminal running `./start_dashboard.sh` or `python3 -m kalshi_betting.defaults_server`, and do not press Confirm and trade) and flatten any open position by hand in the Kalshi UI — except on a market the account held before the pair, which goes back to what it held. The CRITICAL says exactly that, naming that holding when there is one; the probe's FAIL lines that follow a submission on an account it had checked was flat say to flatten, since a position on the probed ticker can only be the probe's own. After any other probe FAIL, act only on the position warnings it printed, since a position on the ticker may be the bot's own. Every pair's legs are submitted in one order (the NO leg first — it is the leg that gets unwound, on `market_b`, the later contract, and `trader._ordered_legs` is the one place that decides it), and no submission is ever retried.

Kalshi limits how fast an account may write: a token bucket per account, which on the Basic tier refills 100 tokens a second into a 100-token bucket, with an order POST costing 10 tokens — so 10 orders a second, and 10 back to back. A request over the limit is answered HTTP 429 and not processed. The pairs of one run execute concurrently (once the order-mapping check below has given a verdict), so `trader.py` sends every order and collateral-transfer POST through one shared pacer set to `config.ORDER_WRITES_PER_SECOND` (8) in bursts of at most `config.ORDER_WRITE_BURST` (8), leaving 20% of the Basic budget for writes the bot does not see. A higher usage tier allows more (`GET /account/limits` names the account's); the two constants can be raised only up to that tier's write budget divided by the order's token cost (10). Pacing only delays a request: each is still sent exactly once, and a 429 that comes back anyway is handled like any other error response. The first live run (2026-09-28) sent 14 orders inside one second without it, and two YES legs were rejected with 429 and rolled back.

Pacing must not stretch the moment a pair is exposed — its NO leg filled, its YES leg not yet sent — so a pair's hedge writes go ahead of other pairs' opening NO legs. A pair's NO leg waits until two tokens are free together, sends one and holds the other, and its YES leg is sent on the held place with no wait. An unwind takes a place in the pacer's hedge lane, served before every waiting NO leg, so it waits only for the refill of one token (1/8 s) for itself and one more per unwind already ahead of it. A held place counts against the bucket until it is sent or given back, which keeps a YES leg sent late inside the limit; it is given back at once if the NO leg's POST raises, since working out whether that leg filled can take a minute of retried reads.

---

## Setup

### Dependencies

Requires Python >= 3.11.

```bash
pip install -e ".[dev]"
```

If you plan to run backtests, install the optional `perf` extra as well:

```bash
pip install -e ".[dev,perf]"
```

Dependencies are declared in `pyproject.toml`: `kalshi-python-sync` (pinned to `3.2.0` — do not bump, see `CLAUDE.md`), `urllib3` (the connection library under the SDK, which `auth.py` configures directly; the same `>=2.1.0,<3` range the SDK requires), `schedule`, `tabulate`, `cryptography`, `python-dateutil`, `openpyxl`, `plotly`, `pandas`, `numpy`, `scipy`, `yfinance`, `tzdata` (the IANA time-zone database the stdlib `zoneinfo` falls back to on a host without one of its own; it resolves `config.SCHEDULED_RUN`'s zone), and for model training (`model_lab.py`, which every full backtest run starts unless `--no-models`, so a backtest needs them too) `scikit-learn` (with `joblib`, which writes the model files) and XGBoost: `xgboost` everywhere but Linux, and on Linux, where CI runs, the CPU-only `xgboost-cpu`, which installs the same `xgboost` module without the GPU libraries. The `[dev]` extra adds `pytest` and `ruff`. The `[perf]` extra adds `orjson`, which speeds up the backtest's settled-market fetch — that fetch parses tens of millions of JSON records and is CPU-bound on JSON decoding. It is entirely optional: without it the code falls back to the stdlib `json` module, and because `orjson` emits plain JSON the on-disk cache format is identical either way, so installing or removing it never invalidates a cache.

The package to install is named explicitly (`[tool.setuptools.packages.find]` includes only `kalshi_betting*`). Otherwise the `backtest_cache/` directory a backtest leaves at the repo root is auto-discovered as a second package, and `pip install -e` refuses to build.

### Credentials

Create `secrets.json` in the project root with the following structure:

```json
{
  "Kalshi-api-key": "your-production-api-key-id",
  "dev_api_key": "your-sandbox-api-key-id"
}
```

- `Kalshi-api-key` is used for all production API calls.
- `dev_api_key` is optional. If omitted, the sandbox falls back to `Kalshi-api-key` (which will return 401 — see sandbox note below).

Place your RSA private key at:

```
kalshi_private_key.pem
```

(Same directory as `secrets.json`, i.e. the project root defined by `PROJECT_ROOT` in `config.py`.)

Optionally, place a separate sandbox private key at `kalshi_demo_private_key.pem`
in the same directory. `auth.py` uses it for dev-mode signing when present and
falls back to `kalshi_private_key.pem` when it's absent.

### Key files at a glance

```
<project root>/
  secrets.json                    ← API key IDs
  kalshi_private_key.pem          ← RSA private key for request signing
  kalshi_demo_private_key.pem     ← Optional sandbox RSA private key
  trade_log.xlsx                  ← Persistent production trade log (auto-created)
  kalshi_arb.log                  ← Live bot log file (auto-created)
  kalshi_scheduler.log            ← Scheduler daemon's own log (auto-created; rotates 5 MB x 3)
  kalshi_backtest.log             ← Backtest log file (auto-created)
  kalshi_data_pull.log            ← The hourly data pull's log (auto-created; rotates 5 MB x 1)
  kalshi_data_pull_errors.log     ← What the last data pull the scheduler started printed as it
                                    crashed; empty after a normal one
  scheduler_state.json            ← Scheduler's claimed-slot record (auto-created)
  start_dashboard.sh              ← Starts the live dashboard and the defaults server and opens the
                                    page on its Live trading tab; its Trading tab saves the live
                                    defaults and starts live runs (./start_dashboard.sh [--seed]
                                    [--no-browser]; KALSHI_PYTHON picks the Python)
  kalshi_live_dashboard.log       ← The live dashboard's log (auto-created; rotates 5 MB x 3)
  live_portfolio_log.jsonl        ← One line per load of the Live trading tab: the cash and every
                                    holding with its value (gitignored)
  live_defaults.json              ← The saved live defaults every live run starts from (gitignored;
                                    written only by Confirm and save or Confirm and trade on the
                                    defaults server's trading page, the dashboard's Trading tab;
                                    no file, no live run — see Live trading toggles)
  kalshi_defaults_server.log      ← The defaults server's log (auto-created; rotates 5 MB x 3)
  live_runs/                      ← One folder per run the defaults server starts (gitignored):
                                    run.json (what the run is), output.log (everything it
                                    printed) and result.json (what it did)
  backtest_dashboard.html         ← Backtest HTML dashboard (rewritten by every run)
  backtest_dashboard_files/       ← The chunks the dashboard loads when a scenario or a Sell level
                                    is chosen, one folder per build (keep it beside the page; each
                                    build deletes the last's)
  backtest_filter_names.json      ← The categories and tags the backtest page's filter bar lists,
                                    which the Trading tab's Exclude menus list too (gitignored;
                                    rewritten by every build of the page)
  k_table.json                    ← The per-category k table, written beside the page when the run
                                    made that option's four runs: the one the backtest page's
                                    Per-category k Table section then shows (gitignored; a full
                                    run without them removes it, a `--dashboard-only` rebuild never
                                    does, so it can leave an earlier run's file beside a page that
                                    shows another table or none; no live run reads it)
  k_by_days.json                  ← K by days' measured values, written beside the page (gitignored;
                                    a full run that measures none removes it; the Trading tab offers
                                    them, and no live run reads it)
  backtest_sweep.pkl.gz           ← What the last full backtest run handed the dashboard
                                    (gitignored; replaced by every run): `--dashboard-only`
                                    rebuilds the page from it
  pair_data.sqlite                ← The pair database: every potential time-series pair settled
                                    since 2024-01-01 (config.PAIR_DATA_START_DATE), YES on the
                                    earlier deadline and NO on the later, one row per pair per
                                    hour with each contract's prices, the spreads, movements,
                                    volumes and what the pair paid (gitignored; rebuilt by every
                                    full backtest run before its sweep, or alone by
                                    `--pair-data-only`; `--no-pair-data` skips it). Each build is
                                    written into .pair_data.sqlite.<process id>.tmp beside it
                                    and swapped in only once complete; a failed or refused
                                    build (one keeping fewer than 90% of the old file's pairs,
                                    say) leaves the old file. Query it read-only, for example:
                                    sqlite3 -readonly pair_data.sqlite "SELECT count(*) FROM modelling"
  eda_dashboard.html              ← The Data page, what backtest_cache/ holds (gitignored; rebuilt
                                    at the end of each backtest, or by `python3 -m kalshi_betting.eda`)
  pair_data_page.html             ← The Pairs page, a report on pair_data.sqlite (gitignored; rebuilt
                                    at the end of each backtest, and by `--pair-data-only`)
  model_dashboard.html            ← The Models page, the four models and your saved settings tested
                                    month by month (gitignored; rebuilt at the end of each backtest
                                    and each `--dashboard-only`, unless `--no-model-page`)
  models/                         ← What model training writes (gitignored; written by every
                                    full backtest run unless `--no-models`, and by
                                    `python3 -m kalshi_betting.model_lab`): each kind's final
                                    model files, manifest.json listing them, predictions.sqlite
                                    (the forecasts kept for testing) and walk_forward/ (each
                                    tested month's models). Model files are pickles: loading
                                    one runs code, so never load one from anywhere else
  kalshi_model_lab.log            ← Model training's log, from a backtest run's training and
                                    from the command line alike (auto-created, gitignored)
  backtest_cache/                ← Disk cache for historical data
    series_categories.json        ← Kalshi's category + tags per series (dashboard breakdowns, the
                                    live category/tag filter and per-category k's filing, live and
                                    in the backtest), plus each series' fee type and fee
                                    multiplier (not yet used); fetched again by every production
                                    run, backtest and Live trading tab load
    event_competitions.json       ← Each event's competition label, left by an earlier backtest:
                                    nothing reads or writes it, and it may be deleted
    treasury_bill_rates.json      ← The 8-week T-bill's auction yields (Treasury Fiscal Data), the
                                    dashboard's Sharpe/Sortino risk-free rate; rewritten by every
                                    successful download and read only when the next one fails
    settled_markets_*.jsonl.gz    ← Assembled market corpus (gzipped JSON lines, streamed —
                                    never loaded whole), keyed by start date (and by
                                    eligibility-filter tag when the backtester filters
                                    during assembly, so subsets never mix with full lists:
                                    the pair database's own corpus is the one tagged
                                    pair-data-v1,
                                    and by a trailing `_nomve` when INCLUDE_MVE_MARKETS is
                                    False, the default, since that flag changes which
                                    markets are fetched at all — caches built with combo
                                    markets keep the unmarked name). Legacy `settled_markets_*.json` files of the
                                    same name stem are still read (whole) when no
                                    .jsonl.gz exists at all, are never written any more,
                                    and are deleted once a rebuild of the same name stem
                                    has written its .jsonl.gz
    event_titles_v2.json          ← Cross-run event-title accumulator (merged, not overwritten).
                                    Stores genuine answers only — a title, or "" for a
                                    lookup that failed — never a ticker the lookup cap
                                    deferred. A legacy event_titles.json (which also
                                    stored "" for every deferred ticker, millions per
                                    bulk window) is migrated into it once, keeping only
                                    its titled entries, and then deleted; one found
                                    beside it later is never read, and is named in a
                                    WARNING on every run until it is removed
    archive_days/                 ← Per-created-day archive slices (incremental/resumable)
    live_days/                    ← Per-settled-day recent-market slices (incremental/resumable)
    open_day/                     ← Today's settled markets so far, kept by the hourly data pull
                                    (one file a day, deleted six hours after the day ended)
    .data_pull.lock               ← Locked by an hourly data pull while it runs
    candlesticks_v3/              ← Per-ticker hourly candles, gzipped (the hour's whole record: volume, ranges, price, open interest)
    depth_snapshots/              ← Saved live order books for the depth model, one file per
                                    `depth_model snapshot` run
    market_details.jsonl.gz       ← Each settled pair market's extra fields (timing, numbers, strikes,
                                    rules text), one record per line, appended to by each run
    trades/                       ← Every trade of each pair market, one gzipped file per ticker
    scheduled_closes/             ← Captures of live markets' close times
                                    (`market_details capture-closes`), one file per run
    live_marks/                   ← The Live trading tab's daily prices of finalized markets read
                                    from Kalshi's archive (they never change), one file per market
  kalshi_betting/                 ← Python package

~/.kalshi_betting/                ← In your home folder, shared by every checkout and worktree
  live_run.lock                   ← Locked by a production run that sends orders while it runs,
                                    and records who holds it; one real-money run at a time on
                                    this machine (auto-created)
```

---

## Run Commands

`main.py` and `scheduler.py` echo log output to the terminal as well as their log
file. Every live run logs its peak memory, in MiB, three times: after the market
fetch (beside the numbers of markets read and kept), after pair finding, and at the end of
the run with its exit code. The last line is a WARNING at or above
`config.LIVE_PEAK_RSS_WARN_MIB` (1024 MiB), so on a small machine growth in
Kalshi's market count shows up in `kalshi_arb.log` long before a run runs out of
memory; the lines never change what a run trades or its exit code.
`backtest.py` does not echo to the terminal: it installs only a `RotatingFileHandler` on
`kalshi_backtest.log`, so a backtest run's progress is visible only by tailing
that file, not in the terminal that launched it.

### Save the live defaults (do this first after upgrading)

```bash
./start_dashboard.sh     # step 1, then open the dashboard's Trading tab (or, with no file yet, step 1 of "Turn on live rebalancing")
```

Every live run starts from the saved live defaults, `live_defaults.json`, and
refuses to start (exit `2`) while none are saved, or while the saved file
cannot be used — the scheduled runs included, and hand runs (dry runs,
and runs with toggle flags) too. Every file saved before the same-title cap
was removed holds the old `same_title_size_cap` key, which every older
version required, and is refused, so after pulling this change every live
run exits `2` until the defaults are saved again in the dashboard's Trading
tab, which opens on the old file's values with no same-title cap (see the
fourth bullet of step 1). A file older still also holds the old `tags` key
(saved before the tag filter became a list of tags to exclude) or the old
`categories` key (saved before the category filter became a list of
categories to exclude), and is offered with no category or tag excluded: if
it listed categories or tags to trade, add the ones to exclude before saving
(see the second and third bullets of step 1). After pulling this change
into the checkout the scheduler runs from, in that checkout:

1. **Save the live defaults again, or for the first time.** Stop and start
   `./start_dashboard.sh` (a server still running older code is refused).
   - **A file saved before Rebalance** — one holding `add_to_held_pairs`,
     `trim_to_kelly` or `trim_min_rise`, the three settings `rebalance` and
     `min_price_move` replaced — is refused by every live run until it is
     saved again: nothing trades from it. Open the dashboard's Trading tab:
     under a red notice it shows the file's values in their new form
     (`http://127.0.0.1:8765/` links to the same page): Rebalance yes when
     both old switches were on,
     with the old minimum price rise as its Min. price movement; otherwise
     Rebalance no, with no minimum; every other setting as saved. Check the
     table and click Confirm and save, which replaces the file. The new file
     carries no source note, so its origin names only when it was saved. Do not
     delete the file: the server offers its values only while it is there.
     While it is there, a confirmation link that names only some fields (a
     link made by hand, say) keeps the rest as the file had them. A file
     that both added to held pairs and trimmed reads as Rebalance yes, so its
     runs go on doing both. A file that did only one of the two reads as
     Rebalance no, so its runs stop doing either. Save it that way: Rebalance
     yes would start the half the account never did, Kelly trims (real sale
     orders) for a file that only added and add-ons for one that only trimmed.
     To turn it on, follow [Turn on live
     rebalancing](#turn-on-live-rebalancing) from its step 2: the probe's
     `yes-close` step must PASS and a `--dry-run --rebalance` run must check
     out before step 4 saves Rebalance yes.
   - **A file saved before the category filter became a list of categories
     to exclude** — one holding `categories` (the old list of categories to
     trade, `null` for any),
     which `exclude_categories` (a list of categories not to trade)
     replaced — is refused by every live run until it is saved again, the
     same way. Open the dashboard's Trading tab (or `http://127.0.0.1:8765/`
     and its red notice): it offers the file's values with no category
     excluded and every other setting as saved (a file saved before Rebalance as well gets
     both changes at once, as above). A file whose `categories` was `null`
     traded every category and still does. A file that listed categories to
     trade has no exact reading as a list to exclude, so its values as offered
     trade **every** category: a second red paragraph names the categories
     the old file traded and says how to keep that filter — add
     `&exclude_category=<name>` to the page's address for each category to
     leave out (or do step 2 first, then tick those categories in the
     Trading tab's Exclude categories menu, which lists every category only
     once this version has rebuilt the backtest dashboard). Then click
     Confirm and save,
     which replaces the file; do not delete it. A file whose old
     `categories` the older version would itself have refused (not `null` or
     a list of names, or with a tag tied to a category it did not list) gets
     no offer: the Trading tab opens on the seed values instead, and one
     Confirm and save there replaces the file with them.
   - **A file saved before the tag filter became a list of tags to
     exclude** — every file saved before that change, since each holds
     `tags` (the old list of tags to trade, `null` for any), which
     `exclude_tags` (a list of tags not to trade) replaced — is refused the
     same way. The Trading tab offers its values with no tag excluded
     and every other setting as saved (a file older still gets every change
     at once). A file whose `tags` was `null` traded every tag and still
     does. A file that listed tags to trade (a plain tag limited every
     category to it, a "Category · Tag" that category alone) is offered as
     trading **every** tag: a red paragraph names the tags it limited trading
     to and says how to keep that filter — add `&exclude_tag=<name>` to the
     page's address for each tag to leave out, "Category · Tag" for a tag of
     one category (or do step 2 first, then tick those tags in the Trading
     tab's Exclude tags menu, which lists every tag only once this version
     has rebuilt the backtest dashboard). Then click Confirm and save, which
     replaces the
     file; do not delete it. A file whose old `tags` the older version would
     itself have refused gets no offer.
   - **A file saved before the same-title cap was removed** — every file
     saved before this change, since each holds `same_title_size_cap` (an
     extra per-trade cap on same-title pairs, which every older version
     required), which nothing replaced, since the bot now trades time-series
     pairs only — is refused the same way. Open the dashboard's Trading tab:
     it opens on the file's values with no same-title cap and every other
     setting as saved (a file older still gets every change at once), under a
     red notice saying the saved live defaults were saved before the
     same-title cap was removed (`http://127.0.0.1:8765/` says the same and
     links there). Check
     the table and click Confirm and save, which replaces the file; do not
     delete it. A file whose old cap the older version would itself have
     refused (not a multiple of 5% from 5% to 100%) gets no offer: the
     Trading tab opens on the seed values instead. Code from before this
     change refuses a file this change saves (it requires
     `same_title_size_cap`), so pull in every checkout that trades and
     restart its servers and scheduler daemon together: a defaults server
     still running older code adds a same-title cap flag to every run it
     starts, and `main.py` now refuses that flag (exit `2`).
   - **No file yet.** Follow [Turn on live rebalancing](#turn-on-live-rebalancing)
     from its step 1, which saves the seed values with rebalancing off: the
     seed values that `./start_dashboard.sh --seed` proposes turn Rebalance
     yes, so do not start with them.

   Then check that the page Confirm and save lands on (`/saved`) names that
   checkout's `live_defaults.json`. From then on every live run, the scheduled
   ones included, trades the saved values; a `main.py` flag still overrides
   any toggle for one run.
2. Rebuild the dashboard with the `--start-date` it was built from — for the
   365-day window, `python3 -m kalshi_betting.backtest --start-date 2025-09-24`
   (about 23 minutes and 2.1 GB of memory when that window's corpus is already
   cached; run nothing else heavy beside it). Without `--start-date` the
   backtest runs from 2024-01-01, a far longer fetch. It is a full run:
   `--dashboard-only` refuses a saved sweep from before this change
   (`backtest-sweep-v6` or earlier).
   Until the dashboard is rebuilt, the Backtest tab shows the old page, which
   neither follows the Trading tab nor writes `backtest_filter_names.json`, so
   the Trading tab's Exclude menus list only the names it excludes. The old
   page's "Save as live defaults…" button and "Trade using defaults…" link
   open nothing inside the dashboard, whose Backtest tab may not open a
   window, and opened on its own the old page cannot save: it sends its
   backtest's same-title cap (`same_title_size_cap`), which the defaults
   server refuses ("this link names same_title_size_cap, which is no longer
   used …"), and, on a page that shows adding to held pairs, trimming or
   Rebalance, the settings Rebalance replaced ("this link was built before
   Rebalance …"). The Trading tab works fully without it: its dropdowns offer
   config's choices, and it saves and trades as [The Trading
   tab](#the-trading-tab) describes.
3. If the scheduler daemon is running, restart it after the pull, so it runs
   the new code and names a run stopped by the live-run lock (exit `50`).
   Do step 1 before you start it: on start it can run a missed slot at
   once (and it logs an ERROR at start while the file is missing, refused or
   saved by an older version).

Live selling stays off through all of this unless the saved file sells (the seed saves no sell level), and rebalancing is on only as the saved file says (a first save, in step 1 of [Turn on live rebalancing](#turn-on-live-rebalancing), saves it off). Each is turned on in a later step, after the probe's `yes-close` step passes: see [Turn on live selling](#turn-on-live-selling) and [Turn on live rebalancing](#turn-on-live-rebalancing).

`./start_dashboard.sh` (at the repo root; it runs from its own folder, so it
can be started from anywhere) checks that its Python — `python3`, or the one
`KALSHI_PYTHON` names — can import the live bot and the live dashboard from this checkout (run it by
its own path, not through a link, and without `PYTHONSAFEPATH` set; it
refuses otherwise, since the server would run another checkout's code), then
starts the live dashboard (the page with the Live trading, Backtest, Trading,
Scheduler, Data, Pairs and Models tabs, and a Run tab once a run starts, on `127.0.0.1:8766`; see [Live
trading tab](#live-trading-tab)) and the defaults server, which listens on
`127.0.0.1:8765` and serves the pages the Trading, Scheduler and Run tabs show. With
`--seed` it opens the defaults server's trading page proposing the seed values
(tier floors off, spread band 0–0.5, `k` 0.80, a 10% per-trade cap,
no category or tag excluded, Rebalance yes with no minimum price movement, selling off,
"Skip if closing within" 7 days, per-category k off and model mode off)
instead of the Live trading tab. Click Confirm and save to save them; closing the tab saves nothing. On a first save, follow the order above.
Ctrl-C stops both servers (so does a SIGTERM or SIGHUP sent to the script);
stop them when you are done. Running the script
again while this checkout's servers run starts nothing: it opens the page
again and exits. If the checkout's code has changed since that server started (a pull,
say), it is refused instead (exit `2` for the defaults server; for the live
dashboard, a warning that it did not start): stop the servers and start them
again, so the pages run the new code. A server of another checkout on a port
is refused too — stop it first. The script takes only `--seed`,
`--no-browser` and `--help`, spelled in full, and refuses anything else before
it starts anything; it passes the two flags to
`python3 -m kalshi_betting.defaults_server`, which can also be run directly
(it then opens its own trading page, `http://127.0.0.1:8765/confirm`, on the
live defaults in force). The script lets the defaults server do that too when
the live dashboard stops with an error within 2 s of starting, and says so; if
the live dashboard stops later, the script says so and the defaults server
keeps running without opening anything. `--no-browser` only logs the
addresses to open. Without `--seed` the page opens on its Live trading tab;
its Trading tab opens on the live defaults in force, and is where they are
saved and live runs are started (see [The Trading tab](#the-trading-tab)); its
Backtest tab shows the backtest dashboard, whose filter bar and the Trading
tab follow each other. The trading page shows the defaults in force beside
the proposed ones with every change highlighted, and shows in red each warning
a live run would log about the proposed settings (for example, a deadline-gap
range in which no pair can trade, or one pair staking more than 20% of the
portfolio value). See [Live trading toggles](#live-trading-toggles).

### Live trading tab

```bash
./start_dashboard.sh                                      # opens http://127.0.0.1:8766/ on the Live trading tab
python3 -m kalshi_betting.live_dashboard [--no-browser]   # the live dashboard alone (read-only; the Trading, Scheduler and Run tabs need the defaults server)
```

The page has eight tabs. **Backtest** is `backtest_dashboard.html` as it is
(loaded the first time the tab is clicked). **Trading** is the defaults
server's trading page, where the live defaults are saved and live runs are
started (see [The Trading tab](#the-trading-tab)). **Scheduler** is the
defaults server's scheduler page, which starts the scheduler and lists its
runs, loaded again each time the tab is chosen from another. **Data** is
`eda_dashboard.html`, what `backtest_cache/` holds (see [Data page](#data-page)),
loaded the same way as Backtest; each backtest rebuilds it, and until one has, the
tab says how to build it. **Pairs** is `pair_data_page.html`, a report on the pair
database that `pair_page.build_pair_page()` writes (see [Pairs page](#pairs-page)),
loaded the same way as Data; each backtest rebuilds it, and so does
`python3 -m kalshi_betting.backtest --pair-data-only`, and until one has, the tab
says how to build it. **Models** is `model_dashboard.html`, the comparison of four
kinds of model with your saved live settings that `model_page.build_model_page()`
writes (see [Models page](#models-page)), loaded the same way as Data; each backtest
(and each `--dashboard-only` rebuild) rebuilds it, and until one has, the tab names
the command that builds it. **Run**, shown once a
run starts from the Trading tab, is that run's page.
A Backtest, Data, Pairs or Models tab left hidden for 5 minutes
(`LIVE_DASHBOARD_FRAME_UNLOAD_SECONDS`) is emptied so the browser frees its
page; clicking it again loads the page again, at the backtest's own scenario
(going back sooner finds the page as you left it). **Live trading** reads the account
from Kalshi each time the page loads or Refresh is clicked, and shows, from
the bot's first live trade (Sep 28, 2026):

- The portfolio value now (cash plus holdings, in US dollars), then Total
  return, Profit, Sharpe, Sortino, Mean trade and Median trade, for All, 1Y,
  6M, 3M, 1M, 1W (the last week) and 1D (the day so far, since midnight New
  York time).
- The account's value over time, stacked by category: Cash, up to six
  categories in colors of their own, "More categories" for the rest (a lone
  seventh keeps its own name, in gray), and "Other bets" (anything the bot did
  not buy — your own trades).
- The return of each category over the period.
- The holdings now, with Cash and the totals, and each holding's dollar and
  percent return over the period chosen. The period buttons appear again just
  above this table, and the two rows always show the same choice.
- Notes and warnings.

How the figures are worked out:

- **The bot's purchases** come from the trade log; each is matched to the one
  Kalshi order that made it, inside the run's own time window (the previous
  run's log time, or 6 hours before its own if that is later, to its own),
  then up to two minutes past it. The log's times are Pacific time, the
  bot's own clock, both when the bot writes them and when the tab reads
  them, whatever time zone this computer is set to (each run's banner
  names the zone, PST or PDT), so moving the computer to another zone
  moves no purchase out of its window.
- **The bot's sales** (a run with a sell level saved, or with `rebalance`
  on, sells before it buys; a Kelly trim's rows are sale rows too)
  are rows of their own in the trade log, under a banner of their own; they
  are never counted as purchases or warned about. The sale orders are read
  as sales by hand: a pair's two sale orders close that pair's purchase
  first, so what they bring in goes to it, and a lone held market's sale
  closes your own contracts in that market first, then the bot's. The cash
  logged above the sales is checked against the cash rebuilt just before
  the run's first fill on the markets its sale orders may have filled on
  (never a paid-out partner, a market where nothing sold, or a fill one of
  the bot's purchases made).
- **Holdings** are valued at the midpoint of the best bid and ask (an empty
  side counts at 0 or 1; with both sides empty, the last trade); a decided
  market at its payout.
- **Total return** is time-weighted: a deposit or withdrawal is taken out at
  the moment it lands. **Interest and rewards** Kalshi pays into the account
  (its credit history) count as profit, never taken out; the notes say how
  much they came to since the bot's first trade. **Sharpe and Sortino** use
  whole days only (one daily close, midnight New York, to the next), less the
  8-week T-bill yield on the money held in positions; with fewer than two
  whole days they show "—".
- **Mean and median trade** count each contract pair once (open pairs at
  today's value). A category's return is its profit over what it put in (its
  value at the start plus the most cash it had out since), so a sale counts as
  cash back, never as a loss.
- **A holding's return** over a period splits its contracts into groups: those
  already held when the period starts (at that day's price) and each purchase
  inside it (at what it cost, fees included). A sale takes the oldest contracts
  first; what is left ends at today's price. Return $ adds up each group's
  gain. Return % weights each group by its dollars and by the days it was held
  in the period: the sum of days × contracts × gain per contract over the sum
  of days × contracts × start price. The Holdings total row pools every
  holding's sums the same way.
- **Colors** stay the same from one load to the next: each category keeps the
  color it got when the bot first bought in it, as long as the bot's purchases
  and their categories stay the same (Kalshi filing a series under another
  category, or an older trade log turning up, can move them).

It is read-only: it sends Kalshi GET requests only and never loads the order
path. The tab page and its data are on `127.0.0.1:8766` and the backtest page,
the Data page, the Pairs page and the Models page on `127.0.0.1:8767`, two
separate web origins, so nothing on those pages can read the account. The Trading, Scheduler and Run tabs show the defaults server's own
pages (`127.0.0.1:8765`), which the tab page can neither read nor press: every
save and every run goes through that server's buttons and checks. Each load
adds one line to `live_portfolio_log.jsonl`.
Known limits: how deposit and withdrawal fees are charged is assumed, not checked;
a run whose trade-log write failed counts as Other bets; a run logged while
this computer could not load the Pacific time zone is written in the
computer's own zone (its banner names it) and read as Pacific;
a sale of a bot pair, your own or the bot's, is recognised only when both
markets are sold within 10 minutes; a read has no overall time limit; and with a short history
Sharpe and Sortino are noisy.

### The Trading tab

```bash
./start_dashboard.sh           # starts both servers; the Trading tab shows http://127.0.0.1:8765/confirm
```

The dashboard's **Trading** tab is where the live defaults are saved and live
runs are started. It shows the defaults server's trading page
(`http://127.0.0.1:8765/confirm`) in a frame, under a one-line note naming
that server and a Reload button, so the server must be running
(`./start_dashboard.sh` starts it). The dashboard only points the frame at
the page's address: every save and every run still goes through that page's
own buttons and every check its server makes.

The page opens on the live defaults in force, exactly as saved, so it reads
"0 of 17 settings change" and its three buttons act on the saved defaults.
With none in force it proposes something else: for a file an older version
saved, that file's values in their new form; with none saved, the seed
values. Then every one of the 15 settings reads as a change, Dry run waits
for a save, and Confirm and save writes the file. Saved values the page
cannot carry as they are (a name with two spaces in a row, the same name
twice or in two letter cases, more than 400 names: only a hand-edited file
holds one) get a page with no buttons that says why and links to the seed
values.

- **The dropdown bar** at its top carries two settings of its own, Pair
  choice and K by days (both off until saved on; see
  `docs/claude/known-gotchas/pair-choice-and-k-by-days.md`), and the backtest bar's sixteen
  settings, in its order and words: Model based trading, Model,
  Per-category k, Spread band, Tier floors,
  k, Size cap, Skip if closing within, Rebalance, Min. price movement,
  Rebalance until, Wait after a trade, Sell, Min. days to maturity, Exclude
  categories and Exclude tags. Each dropdown offers the backtest's grid for
  that setting, plus the value shown; a choice that cannot apply is left out
  (with Rebalance no, Min. price movement offers only "any" and Rebalance
  until only "maturity"; with no sell level, Min. days to maturity only
  "any"; Skip if closing within offers off, 3, 7 and 14 days whatever the
  other dropdowns, but off alone while per-category k or Model based trading
  holds it, and Wait after a trade 1, 2, 3 and 7 days, its own value alone
  while per-category k is on: it has no off, and Rebalance no keeps it as it
  is). Choosing a value loads the page again, proposing it, and saves
  nothing; until the new page arrives, nothing on the old one can be clicked.
  The two Exclude menus send their ticks with their Apply button; a tick
  turns the three buttons below off until Apply has loaded the page again,
  since the table and the buttons show the ticks only then. They list
  every name the proposal excludes, then the categories and tags in
  `backtest_filter_names.json`, which each backtest build writes beside its
  page; without that file they list only the excluded names, and a grey note
  says why.
- **Model based trading** (No or Yes) and **Model**, first in the bar, turn
  model mode on and pick the trained model file it trades with: each pair is
  then sized, added to and trimmed at that model's forecast of the chance
  the pair pays, in place of k. The Model menu lists each kind's newest file
  in the models folder (logit, random forest, XGBoost, neural network), the
  saved one marked "(saved)", for example "XGBoost · trained Dec 18", and
  offers a file only when it passes the model file checks; a grey note says
  why one is left out. At Yes, Per-category k, Spread band, Tier floors, Skip
  if closing within, Sell and Min. days to maturity show the values model
  mode holds them at, and k is kept but unused; Size cap, the four rebalance
  settings and both Exclude menus stay yours. The page below shows the model
  and how its kind scored when tested month by month, and in red what model mode
  switches off, that one trade can reach your whole size cap, a change of
  model, and, when you turn model mode off, the values it held that stay
  until you change them. When the model file cannot be used, the page says
  why in red and its three buttons are off, and the Scheduler tab says so in
  red too, and will not start a scheduler. Dry run in model mode searches
  and sizes with the model's forecasts and sends no orders; Confirm and
  trade trades real money with them. Once model mode is saved, every
  real-money run trades with that model file, the scheduled ones included,
  until you pick No under Model based trading and save again. See
  [Turn on model trading](#turn-on-model-trading) for the order to do it in.
- **Per-category k**, next in the bar, offers No; Yes, the per-category k
  table saved with the live defaults (with none saved, the one the latest
  backtest wrote beside its page, `k_table.json`); and Yes (new table), the
  latest backtest's table where it differs from the saved one, so a new
  backtest never changes live trading until you pick its table and save. A
  table is offered only when saving it would be accepted, and a grey note
  says why one is missing. At Yes each pair is sized, added to and trimmed
  at the k of its own Kalshi category and mid-spread band, and the bar
  shows the nine settings the table holds fixed at their fixed values
  alone (K by days off, Spread band 0-1, Tier floors off, Skip if closing
  within off, Min. price movement any, Sell off, Min. days to maturity any,
  nothing excluded), and k, Size cap and Wait after a trade at their own values (k is
  unused; the size cap still caps each trade, and the wait still holds back
  each rebalance); Rebalance and Rebalance until stay free. Picking
  No offers every choice again, the held settings keeping their fixed
  values until you change them. The page below shows the whole table when a
  proposal turns it on or changes it, and in red what turning it off keeps
  and what turning it on with Rebalance yes lifts (a minimum price
  movement). A link that leaves the setting out keeps the saved choice; with
  a table saved, one that moves a held setting is refused, asking you to
  pick No first. A link naming a table that is no longer saved or the
  backtest's latest shows the saved defaults, with a note naming it.
- **Under the bar**, the defaults in force beside the proposed ones with every
  change highlighted, each warning a live run would log about the proposed
  settings in red, and three buttons:
  - **Dry run** runs the live bot with the proposed settings on the
    production account but sends no orders and saves nothing — a preview of
    what they would trade. It needs some defaults saved first.
  - **Confirm and save** saves the proposal as the live defaults. With
    nothing changed it writes nothing and shows the saved defaults, saying
    nothing changed.
  - **Confirm and trade**, last and set apart below a red line, saves the
    proposal when it changes anything, then runs the live bot with it,
    placing real orders; with nothing changed it runs the saved defaults.
- **The Run tab** appears once Dry run or Confirm and trade starts a run, and
  shows that run's page (see [Trade from the browser](#trade-from-the-browser)).
  It is chosen when the run starts, and the Trading tab goes back to the same
  proposal, with fresh buttons.

Coming to the Trading tab from another tab loads its page again, so its
buttons start disabled and become clickable only once you have seen the page
for a second and moved the mouse (a browser counts a page in a hidden tab of
the dashboard as shown). Clicking the tab while it is shown loads nothing, and
nor does coming back to it, or a choice on the Backtest tab's bar (the bar
goes back to the pressed proposal), while a press of one of its buttons is on
its way to the server (the pressed page can no longer be clicked), so the
press is never cut off; Reload loads the page again.

**The Backtest tab and the Trading tab follow each other.** The backtest
dashboard's filter bar has no Save or Trade button. Shown in the Backtest tab,
it and the Trading tab show the same settings wherever the backtest page can
show them, each moving the other through the dashboard (opened on its own,
outside the dashboard, the backtest page moves nothing):

- **Both open on the Trading tab's first proposal**: the live defaults in
  force, or, with none in force, what the Trading tab proposes instead.
- **A choice on the Backtest tab's bar** moves the Trading tab to the bar's
  scenario (spread band, tier floors, `k`, size cap, Skip if closing within,
  rebalance, Min. price movement and Wait after a trade, Sell level and minimum days, and the categories ticked in the
  Exclude categories menu and the tags ticked in the Exclude tags menu as the
  ones to exclude), whether or not the backtest simulated that exact
  scenario, but only while the Backtest tab is shown, and never from the
  Scenario Explorer's own selects. It sends the Sell level and Min. days to
  maturity shown (or `off` for both), and the Rebalance choice with the Min.
  price movement shown (sent as `rebalance` and `min_price_move`: `off` for
  "any", and for the minimum with Rebalance no) and, beside them, the
  "Rebalance until" choice shown (sent as `rebalance_min_days_to_maturity`:
  its days, or `0`, no days limit, for "maturity" and with Rebalance no) and
  the "Wait after a trade" choice shown (sent as `rebalance_wait_days`: its
  days; with Rebalance no it is not sent, and the Trading tab keeps its own,
  since a wait has no off), each only from a page that shows it. It also sends the "Skip if closing within"
  choice (`buy_min_days_to_close`: `off` or its days), only from a page
  that shows the other choices and only once you pick it there; at a choice
  other than the run's own, where the Rebalance and Sell selects are shut, it
  sends none of their settings from the bar, only the Trading tab's own (and,
  before the page has heard the Trading tab's proposal, none of them, so the
  saved ones stay). A choice changes on the Trading tab only
  the settings you chose (choosing Rebalance yes also sends no selling, since
  it shuts Sell; Rebalance no opens Sell again on the Trading tab's sell
  level and minimum of days, which stay as they are), and the
  settings the bar cannot show stay as the Trading tab has them: a value off
  the page's menus, a setting of a view the page lacks (rebalancing on a page
  built without it, say), a category or tag the page does not list, and a
  sell level next to rebalancing. Ticking or unticking a box sends each
  category ticked in the Exclude categories menu, and each category every one
  of whose tags is ticked in the Exclude tags menu, as a category for live
  runs to exclude (`exclude_category`), and each other "Category · Tag" ticked
  as a tag to exclude in that category (`exclude_tag`); they replace the
  Trading tab's exclusions, except names the page does not list, which stay
  excluded. Grey notes beside the menus say what the Trading tab will propose
  in place of the saved defaults (turning saved rebalancing, its days limit or
  selling off, replacing the saved wait after a trade, or replacing the saved
  exclusions they name).
- **Model based trading** follows too. At Yes the bar proposes model mode
  with a file of the kind its Model menu shows: the Trading tab's own file
  when it is of that kind, else the one this backtest's replays come from.
  It also proposes the values model mode holds, your size cap, Rebalance,
  Rebalance until and exclusions, and leaves `k`, Min. price movement and
  Wait after a trade as the Trading tab has them. At No, or at Per-category
  k Yes, it proposes model mode off. A Trading-tab proposal in model mode
  sets the bar to Yes on that file's kind, when the page has replays of it;
  any other file is named in red and the bar shows No.
- **A change on the Trading tab** moves the Backtest tab's bar and redraws
  that scenario. A red note on the bar names each setting it cannot show:
  among them a "Skip if closing within" choice the page has no results for,
  and, at a choice other than the run's own, the Trading tab's rebalancing and
  sell level, which the bar shows only at the run's own choice.
- **A choice the Trading tab cannot take is not sent**, and the red note says
  why: a scenario whose band, `k` or size cap the run did not record, ticks
  that keep no trade of the scenario shown (every category excluded, say),
  every tag of a category ticked while a category whose name differs from it
  only in letter case still keeps a tag (a live filter reads the two as one
  category, so it could not leave out the first whole), a name the server
  refuses (a name reading any or none, or a tag of a category whose name holds
  " · "), or more than one proposal carries (more than 400 categories or 400
  tags, a query over 65,512 bytes after `/confirm?`, each apostrophe counted
  as three bytes, or over 65,187 bytes as the trading page posts it back).

A backtest page built before the Trading tab keeps its old "Save as live
defaults…" button and "Trade using defaults…" link, but inside the dashboard
they open nothing, since the Backtest tab's frame may not open a window. Such a
page neither follows the Trading tab nor writes `backtest_filter_names.json`
until it is rebuilt: `python3 -m kalshi_betting.backtest --dashboard-only` from
a sweep saved in this version's format, or a full backtest with the
`--start-date` it was built from (`--dashboard-only` refuses an older saved
sweep). The Trading tab works fully without it, with config's choices in its
dropdowns and only the excluded names in its Exclude menus. Opened on its own,
a page built before Rebalance replaced the live settings for adding to held
pairs and trimming sends those older settings from its Save button, and the
server refuses such a link ("this link was built before Rebalance …"); one
built before the same-title cap was removed sends that cap
(`same_title_size_cap`), refused too ("this link names same_title_size_cap,
which is no longer used …"). Each refusal says to open the trading page again
from the dashboard's Trading tab.

### Trade from the browser

```bash
./start_dashboard.sh           # then use the dashboard's Trading tab (on its own: http://127.0.0.1:8765/confirm)
```

The defaults server also runs the live bot. Its trading page (the dashboard's
Trading tab; `http://127.0.0.1:8765/confirm` on its own; the seed values with
`--seed`) ends with three buttons, in one fixed order:

- **Dry run** runs the same search and sizing on the proposed settings but
  sends no orders and saves nothing. It adds "simulated" rows to
  `trade_log.xlsx`, and needs saved defaults to exist.
- **Confirm and save** saves the proposed settings; with nothing changed it
  writes nothing and says so.
- **Confirm and trade**, last and set apart below a red line, places real
  orders: when the proposed settings change anything it first saves them, and
  starts the run only once the file has been written and read back; with
  nothing changed it runs the saved defaults as they are, and the run's page
  names the saved file it traded.

`http://127.0.0.1:8765/trade`, the address of the separate trade page the
trading page replaced, now sends the browser to the trading page, which opens
on the saved defaults.

Nothing runs from a saved file an older version wrote (see [Save the live
defaults](#save-the-live-defaults-do-this-first-after-upgrading)): the trading
page counts nothing as in force and offers the file's values in their new
form, and there Dry run waits for that save while Confirm and trade saves
first.

```
./start_dashboard.sh ─► the live dashboard on 127.0.0.1:8766 (Live trading, Backtest, Trading, Scheduler, Data,
                         Pairs and Models tabs, and Run once a run starts; it opens the page) and the defaults server
                         on 127.0.0.1:8765, whose trading page and run pages those tabs show

Backtest tab's filter bar ◄── the same settings, both ways ──► Trading tab = /confirm
                                                                (opens on the saved defaults)
Trading tab:
  [dropdown bar] ─► /confirm?<proposal> (the page again; nothing saved)
  [Dry run] ─────────────────────────────────────────────┐
  [Confirm and save] ─► save if changed ─► /saved        │
  [Confirm and trade] ─► save if changed, read back ─────┴─► start the run ─► Run tab = /runs/<id>

start the run = python -m kalshi_betting.main --mode prod <all seventeen toggles as flags>
                --result-file live_runs/<id>/result.json [--dry-run]
                (its own session, from this checkout; everything it prints → live_runs/<id>/output.log)
/runs/<id>    = reloads every 2 s while it runs, then the outcome: trades completed, a dry
                run's would-be trades, no trades to complete, not traded (and why), or an
                error — with every sale, every pair and its Kalshi category, the warnings, the
                balances, the portfolio value Kelly sizes on and the end of the log
```

A button that does not apply is shown disabled, in its place, with the reason
beside it: no saved defaults for a dry run, a run started from
this server still going (one started before a restart of the server included),
or — for Confirm and trade only — another live trading run, or the V2 probe,
in progress on this machine (the lock described under [Production (real
money)](#production-real-money)). When the last finished real-money run (one
started here, or the scheduler's) ended needing attention (exit `20`), or ended
without a clean result (it wrote no result, was stopped by a signal or at the
scheduler's time limit, hit an error after it began sending orders, or, for a
scheduled run, ended without the scheduler recording its end), the
trading page shows a red warning and Confirm and trade needs a box ticked first; read
that run's result (a scheduled run has no run page: the warning names it by its
start time, as its row on the Scheduler tab does, its result file in
`scheduled_runs/` and `kalshi_arb.log`, where its result is logged), check your
positions in the Kalshi UI,
and if it reports a V2 order-mapping disproof, stop trading (stop the
scheduler daemon if it is running, do not run `main.py --mode prod`, and do
not press Confirm and trade), then undo by hand there what its CRITICAL names:
close out a market the account did not hold before the run, and put one it did
hold back to what it held. A run that
stopped before it could send an order (exit `2`, `10`, `30` or `50`), a run
that ended cleanly without sending any order or sale (most hourly runs find no
pair; a run whose position reads fail just before each pair stops every pair
before its first order, so it sends none either), a run still going and a dry
run are passed over, so they neither raise the warning nor clear it; only a newer run that
sent an order or a sale and ended cleanly (exit `0` or `40`) clears it, so
after a run that needed
attention the box must be ticked for every Confirm and trade (and Start
scheduler) until such a run, which can take days. A line under the warning
says so. Every page's buttons
are enabled a moment after it is shown, once the mouse moves or a key is
pressed, and a second click (or a resubmitted page) does nothing twice: it
lands on the page the first one produced.

Each run is its own `main.py` process in a new session, so Ctrl-C on the
server, or closing its terminal, never stops it; the run's page keeps working
after a restart of the server (the index, `http://127.0.0.1:8765/`, lists the
newest runs). The server never stops a run: keep the Mac awake until it
finishes, and check Kalshi before stopping one by hand that the page calls
possibly hung (over four hours). A run stopped by a kill signal writes no result;
its page says so and, for real money, says to check your positions. The pages
check that a request comes from their own page; they cannot tell one local
program from another, so anything on this machine that can reach
`127.0.0.1:8765` could start a run while the server runs — stop it when you are
done. A link can also open the trading page with settings someone else
chose (valid ones, each change highlighted), and one press of Confirm and trade
would save and trade them, so read the highlighted changes before you press it.
Only the dashboard's tab page (`127.0.0.1:8766` or `localhost:8766`) may show
these pages in a frame; they tell it what they show and take no message from it
or from any other page.

### Live V2 order-mapping probe (~1 cent of real money)

```bash
python3 -m kalshi_betting.v2_probe --ticker <TICKER> [--step no-mapping|unfillable-ask|yes-close|transfer] [--dest-shard N] [--yes]
```

Human-run verification of the V2 order path's NO-leg mapping (an `ask` must open a NO
position and a reduce-only `bid` must close it), fill-or-kill kill semantics, and the
inter-shard transfer's centicent unit — against the production account, for roughly one
cent of worst-case exposure. `--dest-shard N` picks the transfer step's destination and
must not name the source shard (0) — a self-transfer is refused with a NEUTRAL before any
POST. Never wired into the pipeline; run it before trusting the V2 path unsupervised.
It takes the machine-wide live-run lock (see [One real-money run at a time](#scheduler-daemon)) and holds it until its step ends: when a live run is trading it stops with exit 2 before contacting Kalshi, and a scheduled run that starts while it runs stops with exit `50` and skips that hour. `--step yes-close` buys 0.01 YES and sells it back with the reduce-only ask live selling and live trimming send (an immediate-or-cancel ask at the lowest level of the market's grid), and PASSes only when the account then reads exactly flat and the sale's reply reports the 0.01 sold with nothing remaining; run it, and see it PASS, before saving a sell level or turning rebalancing on. The probe's closing line after a PASS, a NEUTRAL or an order step's FAIL now says so.

What is being verified is a *side* mapping, not a price, so the probe prices the closing
bid itself, at the top of the market's own grid (the level the rollback builder bids too).
A bid at a loss floor below the probe's placeholder entry would come out at $0.62 on every
market — a bid structurally killed on any market whose YES ask is above 62c, i.e. a FAIL
unrelated to the mapping with a real position left open. `reduce_only` bounds the
top-of-grid bid to the 0.01 contracts just opened. For the same reason, a position that
reads exactly 0 (or not as a finite number) straight after a reported full fill is read
again after 1, 2 and 4 s, stopping at the first reading that moved, before the probe
judges the sign: an unmoved ledger is usually read-after-write lag, not disproof. These
are the pauses the live bot waits on when an order's reply leaves its outcome unclear, so
the probe judges the readings the live bot would. A position that is not exactly 0
straight after the close is read again on the same pauses until it reads flat before the
close is judged, and so is one after the exchange's HTTP 409 kill response
(`fill_or_kill_insufficient_resting_volume`), which both order steps read as a kill: the
unfillable-ask step passes on it, and the NO buy is neutral, when the account is flat.

A 2xx response body that is not a JSON object at all (`"accepted"`, `[]`, `123`, `true`,
`null`) is a FAIL, not a crash. Both fill readers call `.get()` on the body, so such a
response used to raise an uncaught `AttributeError` immediately after a real order had
been submitted — no position read, no warning, and a real position left open with nothing
to tell the operator it existed. Both submission steps now print a FAIL naming the body
type, read the position (re-reading it after 1, 2 and 4 s while it reads flat *or*
unreadable, so "flat", "open" and "could not read" stay distinguishable), and say exactly
what to flatten in the Kalshi UI. The reduce-only close is deliberately *not* submitted: it rests on the
mapping the unreadable body proves nothing about, so the position is left for a human,
exactly as a disproven mapping leaves it.

After the NO buy the probe also prints an informational fee check, with no verdict:
the exchange's `average_fee_paid`, which Kalshi's API reference defines as the average
fee paid **per contract** for the order's fills, next to the bot's fee model per
contract at the order's average fill price (the limit price when the response carries
none). The model is shown three ways: before rounding (`TAKER_FEE_RATE × p × (1 − p)`);
as `config.fee_leg_exact(1, p)`, one whole contract rounded up to the cent as trade
sizing charges it (at the full fee: the probe reads no series listing, and its line says so); and rounded the way Kalshi rounds an order — its total fee up to
the account's balance precision, $0.0001 (or $0.01 on some accounts), with the excess
rebated later. The exchange's figure includes that rounding, which on the probe's
0.01-contract order is a large share of it: a 0.58 fill was charged $0.0200 per
contract, against $0.0171 before rounding and exactly the $0.0200 the rounded model
gives. Nothing on the line is to be scaled by the contract count. It is there to catch
an order-of-magnitude surprise in the V2 fee, not to pass or fail the run.

### Dev dry-run (sandbox simulation, no real orders)

```bash
python3 -m kalshi_betting.main --mode dev --dry-run
```

Scans the Kalshi sandbox markets with a virtual $1,000 balance and writes a simulation Excel file.
Dev mode never submits real orders regardless of `--dry-run` — the flag is a no-op
here (`main.py` logs `"--dry-run is inert in dev mode"` if you pass it) and is
only meaningful in `--mode prod`; the heading above names the plain `--mode dev`
behavior, not something `--dry-run` changes.

Specify a different virtual balance:

```bash
python3 -m kalshi_betting.main --mode dev --sandbox-balance 5000
```

`--sandbox-balance` is the mirror image of `--dry-run`: meaningful only in dev
(where the virtual balance is both the portfolio value Kelly sizes on and the
cash the portfolio spends), and inert in prod, where sizing always uses the
real account: its portfolio value (the cash on every shard plus Kalshi's value
of the open positions), spending only its cash.
Passing it to `--mode prod` logs `"--sandbox-balance is inert in prod mode"`
rather than silently ignoring it — it is not a way to cap your exposure on a
live run, and someone using it as one would get full-size real orders. Use
`--dry-run` to avoid submitting.

### Production (real money)

```bash
python3 -m kalshi_betting.main --mode prod
```

Fetches the live account balance, scans real markets, submits fill-or-kill orders leg-by-leg, and appends results to `trade_log.xlsx`, all at the saved live defaults (`live_defaults.json`) unless a flag overrides one for this run (see [Live trading toggles](#live-trading-toggles)). **With no live defaults saved, or a saved file that cannot be used, every live run — this one, dev, and the scheduled runs — exits `2` before it logs, connects or requests anything**; it never falls back to `config.py`. Only one production run that sends orders (`--mode prod` without `--dry-run`) trades at a time on this machine: while another holds the live-run lock (a scheduled run, say), this one stops with exit `50` before contacting Kalshi (see [One real-money run at a time](#scheduler-daemon)). While it runs, it keeps the Mac from idling to sleep (macOS's `caffeinate -i`); a lid close, the Apple menu, low battery, any other reason macOS sleeps, or a dark wake (a wake macOS makes while asleep, screen off, for background work) going back to sleep can still pause it until the next wake. Read the 2026-09-27 decision record in `CLAUDE.md`, with its addendum, first (V0's live-contest replay of the rule `config.py` ships said STOP on drawdown, and the backtest evidence for it is anchor-fragile; the operator shipped it anyway). By the 2026-09-26 decision this also pairs and sizes same-event deadline ladders (`config.TIME_SERIES_SAME_EVENT_LADDERS`); read that constant's comment and run the dry run below first.

### Production dry-run (discover trades but don't submit)

```bash
python3 -m kalshi_betting.main --mode prod --dry-run
```

Uses the real account balance and real markets (read-only API calls only — no
orders are submitted), but still writes a simulated row per discovered trade
to `trade_log.xlsx` (status `"simulated"`), same as prod's real-order rows
just without a live fill. Confirmed live behavior — don't assume `--dry-run`
leaves `trade_log.xlsx` untouched.

### Turn on live selling

```bash
python3 -m kalshi_betting.v2_probe --ticker <TICKER> --step yes-close                 # step 1 (about 1 cent of real money; you run it)
python3 -m kalshi_betting.main --mode prod --dry-run --sell-at 80 --sell-min-days 7   # step 2 (no orders)
```

A live run sells at a take-profit level only when a sell level is saved (or `--sell-at PCT` is given for one run); the seed saves none. (With `rebalance` on, a run also sells part of a held pair that has outgrown its Kelly size, in the same step; see [Turn on live rebalancing](#turn-on-live-rebalancing).) Once a level is saved, every run sells before it buys, the scheduled runs included. How a sale is judged and sent is described under [Selling a held position at a share of its potential profit](#how-it-profits). Turn it on in this order:

1. **Verify the sale order.** Run the probe's `yes-close` step on a liquid, cheap market the account holds nothing on. It buys 0.01 YES, sells it with the reduce-only ask live selling sends, and PASSes only when the account reads flat and the sale's reply reports the 0.01 sold. A held NO is sold by the same closing bid the `no-mapping` step already verified; no other step has sent the ask that sells a held YES.
2. **Dry-run the rule.** `python3 -m kalshi_betting.main --mode prod --dry-run --sell-at 80` sends no orders and saves nothing (add `--sell-min-days 7` to leave out positions near maturity). In `kalshi_arb.log` it logs one `Take-profit check (sell at 80%): …` line per held position (`-> sell`, or `-> keep` with the share of potential profit it reached at each check read, which stops at the first one below the level), a `Not selling …` line for each position it cannot judge, with the reason, `Positions to sell this run: N of M` and, for each sale, `[DRY RUN] Would sell …` with the orders. When something would sell, the estimated proceeds go onto the cash the buys are sized on (`Dry run: sizing as if the sales filled — cash $X (+$Y)`). Check a sale against the Kalshi UI: the walked prices against the book, the cash against the position's cost. A low level such as `--sell-at 5` is likelier to show a sale. `--no-sell` sells nothing this run, whatever is saved.
3. **Save the level.** In the dashboard's Trading tab choose a Sell level (and a Min. days to maturity) in its dropdown bar; the page shows the change, and Confirm and save saves it. That bar sends every setting as it shows it, so the rest, rebalancing included, stay as they are. Or choose the level on the Backtest tab's filter bar, which the Trading tab follows: from a page with the Rebalance view, Sell names a level only while Rebalance is no, so with rebalancing on the bar shows Rebalance yes and Sell shut, and choosing Rebalance no first also sends rebalancing off, which turns saved rebalancing off; to keep it, choose on the Trading tab or use the link instead. The Trading tab keeps its excluded categories and tags unless a box of the bar's Exclude menus is ticked or unticked. Or open `/confirm?tier_floors=…&spread_min=…&spread_max=…&k=…&size_cap=…&sell_at=0.85` (add `&sell_min_days=7`), keeping the five required fields at the values you want (and `exclude_category` and `exclude_tag` when a filter is saved: a link without them proposes nothing excluded; each may be given more than once, one name per field and at most 400 of each, and a tag may be written `Category · Tag` to exclude it in that one category); it names no rebalance setting, so the saved ones are kept. Check that the next run's `Live settings:` line reads `sell at 85% of potential profit`.

The dry runs made on the live account before selling was turned on are recorded in `CLAUDE.md` (the live-selling paragraph under Key Patterns).

### Turn on live rebalancing

```bash
./start_dashboard.sh                                                                  # step 1, then open its link below
python3 -m kalshi_betting.v2_probe --ticker <TICKER> --step yes-close                 # step 2 (about 1 cent of real money; you run it)
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance --min-price-move 10  # step 3 (no orders)
./start_dashboard.sh --seed                                                           # step 4, once step 3 checks out
```

A live run rebalances the pairs the account holds only when `rebalance` is saved on (or `--rebalance` is given for one run): before it buys, it sells part of each exact held time-series pair, and of each lone leg whose partner paid out $0, that has outgrown its Kelly size (a Kelly trim), and it may add to a pair it holds. `config.py` and the seed ship it on, but a saved file that leaves the key out reads it as off. Once it is saved on, every run rebalances, the scheduled runs included (a dev run holds nothing and does neither). How an add-on and a trim are judged and sent is described under [Adding to a pair the account already holds](#how-it-profits) and [Trimming a held pair to its Kelly size](#how-it-profits). "Rebalance until" (`rebalance_min_days_to_maturity`, off at the default, "maturity"), the 7-day wait and the minimum price movement (`min_price_move`) hold back add-ons and trims alike. While rebalancing is on, a lower per-trade cap or a higher `k` also sells (with per-category k on before or after the change, a higher `k` in any cell of the table; turning per-category k off can also trim the pairs whose series Kalshi's category listing lacks, never trimmed while it is on): each exact held time-series pair, and each such lone leg, now worth more than its new Kelly size is trimmed at the next run (once its wait has passed), before anything is bought, whether the change comes from a flag for one run, a saved setting or Confirm and trade. A real-money run logs it as a `Live settings: with Rebalance yes, these settings can sell more of the held pairs: …` WARNING, and the trading page shows the same line in red; dry-run new settings with `--dry-run` first. Turn it on in this order:

1. **Save the live defaults with rebalancing off.** The seed values turn Rebalance yes, so do not start with `./start_dashboard.sh --seed`. Start the defaults server (`./start_dashboard.sh`) and open `http://127.0.0.1:8765/confirm?tier_floors=off&spread_min=0.0&spread_max=0.5&k=0.8&size_cap=0.1&rebalance=off` (with no file saved, the dashboard's Trading tab opens on the seed values, and choosing Rebalance no in its dropdown bar proposes the same). Review the table, click Confirm and save, and check that the page it lands on (`/saved`) names that checkout's `live_defaults.json`. The link carries no `source` note on purpose: the seed's note may label only the seed values themselves, and the server refuses it on any others. From then on every live run, the scheduled ones included, trades these values and neither adds to nor trims a held pair. The seed caps each trade at 10% of the portfolio value; a `main.py` flag still overrides any toggle for one run. A checkout whose saved defaults already read rebalancing as off (a file that leaves the key out) starts at step 2; one whose file an older version saved (every file saved before the same-title cap was removed) saves it again first (see [Save the live defaults](#save-the-live-defaults-do-this-first-after-upgrading)).
2. **Verify the sale orders.** Run the probe's `yes-close` step on a liquid, cheap market the account holds nothing on, exactly as for [live selling](#turn-on-live-selling): a trim sends the same two order shapes (the reduce-only ask that sells a held YES and the reduce-only YES bid that sells a held NO), and `yes-close` is the step that sends the first of them.
3. **Dry-run the rule.** `python3 -m kalshi_betting.main --mode prod --dry-run --rebalance` sends no orders and saves nothing (add `--min-price-move 10` to also ask for a 10c price move, up or down, since the pair last traded, before an add-on or a trim). This is the first time a trading run reads Kalshi's lists of the account's fills and of the orders resting on it. In `kalshi_arb.log` check: the `Sizing on portfolio value $X = cash $Y + open positions $Z` line, which must show the open positions as a dollar figure (not `not read`), with no `Kalshi's value of the open positions (…) is not used` WARNING after it (either means the run adds to no held pair and trims nothing, and says so: `Not adding to held pairs this run: …`, `Not trimming this run: …`); each `Held pair to add to: …` line (and each `Held market to add to (its partner has paid out): …` line, the same way, for its one market): its `cost $C (fees $F)` against that pair's fills in the Kalshi UI (count × price plus fees for the cost, the fees alone for `$F`, both legs together), and its `worth $W at today's prices` against the asks the Kalshi UI shows (count × the ask of the side held, both legs together); each `Add-on check: … -> may add` line (the day the pair last traded and, with a minimum, its price then and now, against the Kalshi UI) and each `Not adding to …: <reason>` line, which holds that pair back this run, then `Held pairs that may be added to this run: N of M`; the `Resting orders on the account: N` line (a run trims nothing while N is above 0, since Kalshi holds the cash of a resting order outside both its balance and its value of the open positions, so cancel a resting order of your own before a run that should trim; a `Not trimming this run: the account's resting orders could not be read, …` WARNING on every run means `GET /portfolio/orders` no longer answers, and trimming stays off); the `Fills read: N on M market(s), <oldest day> to <newest day> (UTC)` line (it can appear twice, read once for the trims and once for the add-ons; does the list reach back as far as the account's history? it must reach back the 7 days of the wait, or nothing is trimmed or added to; and with a minimum set, a pair whose last fill is older than the list's first day is neither trimmed nor added to until it trades again, since its price then cannot be read: if the list starts after many of your purchases, a minimum leaves those pairs as they are); the `Kelly trim sizes on …` line (how far apart are Kalshi's value of the open positions and what the held markets fetch at this run's bids?); and each `Kelly trim check: …` line against the Kalshi UI (the pair's kind; the day it last traded; `$V a pair at the best bids`, what one contract pair fetches after the fee, which is the two held sides' best bids added, less the fee, so it is below the bids the Kalshi UI shows; and, with a minimum, its price then and now; a pair with no fill listed says so instead; a lone leg's line names its paid-out partner, `(alone: YES <ticker> paid out $0)`, priced `a contract` (its one bid less the fee), so check that market's settlement, side and count in the Kalshi UI), then `Pairs to trim this run: N of M` (and `Lone legs to trim this run (partner paid out): N of M` when a lone leg was looked at) and a `[DRY RUN] Would sell …` line per trim. A `-> sell` verdict stands only when `Pairs to trim this run` counts it: a `Not trimming any held pair this run, including any marked '-> sell' above: …` WARNING cancels every trim of the run. If the value is missing or refused, a cost or its fees are wrong, a pair's kind, last-trade day or prices are wrong, or the trims would sell more at once than you want (the `+$Y` on the `Dry run: sizing as if the sales filled — cash $X (+$Y)` line), stop here and leave rebalancing off.
4. **Save the setting.** Run `./start_dashboard.sh --seed` and click Confirm and save (after step 1 the page shows 1 of 17 settings change; it also sets every other toggle to the seed's), or open the step 1 link with `rebalance=on` in place of `rebalance=off` (add `&min_price_move=0.1` for a 10c minimum). Or, in the dashboard's Trading tab, choose Rebalance yes and then the Min. price movement you want (and the "Rebalance until" choice) in its dropdown bar; the page shows the change, and Confirm and save saves it. That bar sends every setting as it shows it, so a saved sell level and the rest stay as they are. Or choose them on the Backtest tab's filter bar of a page built with the Rebalance view (a page built before the Trading tab does not follow it: rebuild it with `python3 -m kalshi_betting.backtest --start-date <its start>`), which the Trading tab follows: the bar sends `rebalance` and `min_price_move` together (from a page with the "Rebalance until" choices, with `rebalance_min_days_to_maturity` beside them: `0`, no days limit, at "maturity"), and from a page with the Sell view it also sends no selling (Rebalance yes shuts Sell), which turns a saved sell level off; to keep one, choose on the Trading tab or use the link instead. The Trading tab keeps its excluded categories and tags unless a box of the bar's Exclude menus is ticked or unticked. Or open `/confirm?tier_floors=…&spread_min=…&spread_max=…&k=…&size_cap=…&rebalance=on` (and `&min_price_move=0.1`) with the five required fields set to the values you want kept (and `exclude_category` and `exclude_tag` when a filter is saved: a link without them proposes nothing excluded); it names no sell level, so the saved one is kept. Check that the next run's `Live settings:` line reads `rebalance yes | min price movement any` (or the minimum chosen, `min price movement 10c`).
5. **Watch the first live trim.** Read its orders' lines in `kalshi_arb.log` (a pair's two; a lone leg's one). For a pair, a refused NO close shows as `Sale order on <ticker> raised…` on the NO market, then either `Not sold '…': … nothing sent on …` (the NO went first, and nothing was sold) or a `SALE LEFT A PAIR UNBALANCED` CRITICAL (the NO went second; the trade log and the run page call it `unbalanced`). A lone leg's refused order logs `Not sold '…': …` alone (it has one order, so it can never end `unbalanced`). Either way, save rebalancing off until it is understood. A `Kalshi's value of the open positions (…) is not used: this run's sales sold, or may have sold, contracts, yet it is not below …` WARNING after a small trim is expected: that run sizes its buys on the cash alone and adds to nothing. Then run a dry run with `--rebalance` and compare the trimmed pair's `Held pair to add to: … cost $C (fees $F)` line with the Kalshi UI, to learn how Kalshi restates a pair's cost and fees after a part sale.

**To turn it off**, choose Rebalance no in the dashboard's Trading tab (or on the Backtest tab's filter bar of a page that shows it) and click Confirm and save, or open `/confirm?tier_floors=…&spread_min=…&spread_max=…&k=…&size_cap=…&rebalance=off&min_price_move=off` with the five required fields set to the values you want kept (and `exclude_category` and `exclude_tag` when a filter is saved): both fields, since a saved minimum kept with rebalancing off is refused (`--no-rebalance` turns rebalancing off for one run and clears the minimum too). Do this before going back to code from before Rebalance: that code refuses a saved file holding `rebalance` (one saved with Rebalance yes), so every live run, the scheduled ones included, would exit 2 until the defaults were saved again there.

### Turn on model trading

```bash
python3 -m kalshi_betting.model_lab --show-pins                                       # step 1 (no orders)
python3 -m kalshi_betting.main --mode prod --dry-run --model '<the pin JSON>'         # step 3 (no orders)
```

A live run sizes, adds to and trims each pair at a trained model's chance of paying, in place of `k`, only when a model is saved under Model based trading (or `--model` is given for one run). The seed saves none. Once a model is saved, every real-money run trades with that one file, the scheduled runs included, until model mode is saved off. Model mode also holds seven settings at fixed values (tier floors off, spread band 0–1, no sell level or minimum of days, "Skip if closing within" off, per-category k off, K by days off), and one trade can reach your whole size cap, since a model's chance has no ceiling the way a fixed `k` has. Turn it on in this order:

1. **Check the model files.** `python3 -m kalshi_betting.model_lab --show-pins` prints, for each kind of model (logit, random forest, XGBoost, neural network), the newest file that passes the model file checks, as a ready `--model='…'` argument. A full backtest trains the models (or `python3 -m kalshi_betting.model_lab`). Training adds new files and never removes old ones, so a saved model stays usable after the next backtest.
2. **Compare it with the saved settings.** On the dashboard's Models tab, read how each kind scored when tested month by month. On the Backtest tab's filter bar, choose Model based trading Yes and the kind, at the size cap and rebalancing you mean to trade, and compare the replay with the saved live settings.
3. **Dry-run the model.** Run `main.py` with `--dry-run` and the argument from step 1. It sends no orders and saves nothing. In `kalshi_arb.log` check: the `Live settings:` line names the model (`model XGBoost (file …, fingerprint …)`); each `Model score …` line gives the model's chance for a pair, the mid spread its row read, how old the quotes were and how far they moved, and whether the pair was picked; and the `Model scoring summary:` line counts the pairs scored and why the rest were not. Then check each `[DRY RUN] Pair order …` line (what it would buy) and each `[DRY RUN] Would sell …` line (what it would trim) against the Kalshi UI, as for any dry run. The Trading tab's Dry run button does the same from the page.
4. **Save the model.** In the dashboard's Trading tab choose Model based trading Yes and the Model in its dropdown bar. Read the red lines (what model mode switches off, and that one trade can reach your whole size cap), then click Confirm and save. Check that the next run's `Live settings:` line names the model. If the scheduler runs, its next run trades with it; the scheduler daemon names the model when it starts.
5. **Watch the first real run.** Read its `Model score …` lines and its orders in `kalshi_arb.log`, and the run on the Live trading tab. A run whose model file cannot be used (deleted, changed, or trained under library versions other than those installed now, for example after upgrading scikit-learn or XGBoost) stops with exit code 2 before any request, and the Scheduler tab says so in red: train the models again and save the new file, or turn model mode off.

**To turn it off**, choose Model based trading No in the dashboard's Trading tab and click Confirm and save (`--no-model` turns it off for one run). The seven settings model mode held fixed keep those values until you change them; the page names in red all but the three that are simply off (Per-category k, K by days and Min. days to maturity), so set them back on the same bar before saving if you want your earlier values.

**Before going back to code from before model trading** (for example after reverting this change), turn model mode off and save first, as above. Older code refuses every real-money run while model mode is saved, the scheduled ones included (each exits with code 2), and code from before model mode refuses the saved file outright.

### Run result file

```bash
python3 -m kalshi_betting.main --mode prod --dry-run --result-file /tmp/run_result.json
```

A production run, with or without `--dry-run`, given `--result-file PATH`
writes what it did to `PATH` as one JSON object when it ends (`--mode dev`
refuses the flag and exits `2`, right after the order-path check). Any file
already at `PATH` is removed first, and the result is written however the run
ends once logging is set up. Two endings leave no file: a usage error that exits
`2` before logging (a bad flag, no, refused or outdated saved live defaults, a non-`v2`
order path), whose reason is on stderr, and a kill signal — so read the exit
code first. The file holds balances and trades, so the example writes it outside
the checkout; `run_result.json` and its staging file are gitignored as well.
It holds the `format` (`live-run-result-v1`), `mode`, `dry_run`, `started_at`
and `finished_at` (UTC), the `exit_code` (`null` when an exception stopped the
run, with the exception on one line in `error`), the run's `settings` in its
"Live settings:" line's words, where its `defaults` came from, the `message`
(the line the run logged when it stopped without trading, or its closing
"Submitted …" / "[DRY RUN] …" line), `balance_before` and `balance_after` in
dollars — the cash on every shard before and after trading (`null` when not
read) — `portfolio_value_before`, the portfolio value read before trading,
which Kelly sizes on and the $50 minimum reads (that cash plus Kalshi's value
of the open positions, or the cash alone when that value could not be read or
was refused; `null` when the balance was not read), `submission_started`
(`true` once a run that is not a dry run began sending orders — with no
`trades` listed, the run stopped while sending and orders may have been
placed), one entry per pair in `trades`
(its status and error, its title, and for market A and B the ticker, market,
side it buys, and the count and price it was sized at — what filled depends on
the status — then its cost with fees, profit if it wins, and `adds_to_held`:
for a trade that adds to a pair the account already holds, the contracts held
on each market, else `null`, `category` and `tag`: the Kalshi category and
first tag market A's series is filed under, the backtest dashboard's rule, or
`null` when the run had no copy of Kalshi's /series listing, and `sent`:
`true` when an order of the pair went to Kalshi, or may have, and `false` when
it sent none (it was stopped before its first order, or the run was a dry
run)), one entry per held position it sold, trimmed or tried to sell in `sales` (its title, status, `kind` — `take_profit` or `kelly_trim` —, level, days left, cost, proceeds, the profit when all of it sold, the share of potential profit it had reached and, for each held market, its side, the contracts held, the contracts sold and the price; a Kelly trim has no level and no share, and its money figures are those of the part it set out to sell; `sent` as for a pair) with `cash_after_sales` (the cash after the sales: read back from Kalshi in a live run that sold, an estimate in a dry run, `null` when no sale was tried), and every
WARNING-or-worse line it logged in `warnings`: every ERROR and CRITICAL line
whole, and the first 50 WARNING lines, each cut at 500 characters (ending in
"…"), with `warnings_dropped` counting the WARNING lines left out. The file is
replaced whole and written before the live-run lock is released. Writing it can
never stop a run or change its exit code: a failure is logged as an error
instead. The defaults server passes `--result-file` for every run it starts
(see [Trade from the browser](#trade-from-the-browser)), and its run page reads
the file. The scheduler passes it for every run it starts too, as
`scheduled_runs/<run>.result.json`, which the Scheduler tab and the trading
page's attention warning read.

### Live trading toggles

```bash
# Production dry run replaying the live rule as it stood before the 2026-09-27
# decision, for this run only (for time-series pairs, the only kind the bot
# trades). It gives all seventeen toggles, because a toggle no flag gives keeps its
# saved value (--no-rebalance, --rebalance-wait-days 7, --no-sell,
# --no-buy-min-days-to-close, --pair-choice widest, --no-k-by-days, --no-category-k and
# --no-model too, so a saved "yes", a
# saved sell level, a saved "Skip if closing within", a saved per-category k table or a
# saved model does not leak into a replay of a rule that never rebalanced, sold, skipped
# a market for closing soon or sized at more than one k (a saved model would price every
# pair at the model's forecast instead); a saved table would also refuse --tier-floors,
# and the run would exit 2); each flag that departs from the saved live defaults is marked
# "(default: X)"
python3 -m kalshi_betting.main --mode prod --dry-run --tier-floors --spread-min 0 --spread-max 1 --interval-discount 0.75 --size-cap 20 --no-rebalance --rebalance-wait-days 7 --no-sell --no-buy-min-days-to-close --no-exclude-category --no-exclude-tag --pair-choice widest --no-k-by-days --no-category-k --no-model

# Let this run rebalance the pairs the account holds; no orders are sent. It sells part of
# each exact held time-series pair, and each lone leg whose partner paid out $0, that has
# outgrown its Kelly size and adds to a held pair (exactly the
# same two markets, the same side on each) that has room below its Kelly size, each only once
# the saved wait after a trade (1, 2, 3 or 7 calendar days) has passed since the last fill on
# its markets. The log reads the
# portfolio value it sizes on, names each held pair it may add to, with its cost, the fees in
# that cost and its worth at today's prices, and has one Add-on check line and one Kelly trim
# check line per pair. This is step 3 of "Turn on live rebalancing" above
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance

# ... and trim or add to a pair only once its total price has moved at least 10c, up or down, since its last fill
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance --min-price-move 10

# ... and "Rebalance until": a held pair (or lone leg) whose later market closes in fewer than 7 days
# from today (whole UTC dates) is neither trimmed nor added to, and the log says so for each position
# before any book or fill is read for it (`Not trimming YES A / NO B: its later market closes in 5
# day(s), and rebalancing stops 7 day(s) before maturity`, or `Not adding to ...`). 1 is the other
# choice; 0 or --no-rebalance-min-days-to-maturity rebalances however near maturity (the default
# unless saved otherwise). The "Live settings:" line reads `rebalance until 7 days before maturity`.
# The backtest's walk applies the same rule (_simulate_at_discount's rebalance_min_days_to_maturity),
# and its Rebalance family carries the runs, which the backtest page's "Rebalance until" menu
# shows; the dashboard's Trading tab offers the choice too (a link naming rebalance=off clears it)
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance --rebalance-min-days-to-maturity 7

# ... and "Wait after a trade" for this run only: rebalance a held pair (or lone leg) once 2
# calendar days, on the bot's own clock, have passed since the last fill on its markets (a fill
# by hand included) instead of the saved wait. The choices are 1, 2, 3 and 7 days; it has no off,
# and a saved file that leaves it out reads 7 days, the wait every live run used before it could
# be chosen. The "Live settings:" line reads `wait after a trade 2 days`, marked "(default: X)"
# when the saved value differs. With rebalancing off it changes nothing (a run with --no-rebalance
# keeps the saved wait). The backtest page's "Wait after a trade" menu simulates every choice, and
# the dashboard's Trading tab offers it
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance --rebalance-wait-days 2

# Neither add to nor trim a held pair this run, whatever the saved defaults say (also clears the
# saved minimum price movement and "rebalance until" setting; the saved wait after a trade stays)
python3 -m kalshi_betting.main --mode prod --dry-run --no-rebalance

# Let this run sell the held positions that have reached 80% of their potential profit
# (here only while 7 or more days remain before their last market stops trading); no
# orders are sent. This is step 2 of "Turn on live selling" above
python3 -m kalshi_betting.main --mode prod --dry-run --sell-at 80 --sell-min-days 7

# Sell nothing this run, whatever the saved defaults say (also clears the saved minimum of days)
python3 -m kalshi_betting.main --mode prod --dry-run --no-sell

# "Skip if closing within" for this run only: 3, 7 or 14 days (0 is off). The "Live
# settings:" line reads `skip if closing within 14 days`, marked "(default: X)" when the
# saved value differs; a saved file that leaves the setting out reads 7 days
python3 -m kalshi_betting.main --mode prod --dry-run --buy-min-days-to-close 14

# ... or off for this run, whatever the saved defaults say
python3 -m kalshi_betting.main --mode prod --dry-run --no-buy-min-days-to-close

# Exclude one Kalshi category this run: every other category trades
python3 -m kalshi_betting.main --mode prod --dry-run --exclude-category Politics

# Every category but Politics, and of Sports every tag but Hockey (a tag written
# "Category · Tag" is excluded in that one category alone; a plain --exclude-tag Hockey
# would exclude it under every category)
python3 -m kalshi_betting.main --mode prod --dry-run --exclude-category Politics --exclude-tag "Sports · Hockey"

# Exclude no category and no tag this run, whatever the saved defaults exclude
python3 -m kalshi_betting.main --mode prod --dry-run --no-exclude-category --no-exclude-tag

# Per-category k for this run only (DR-81): each time-series pair is sized, added to and
# trimmed at the k a table gives its Kalshi category in the band of its mid spread, and
# the run's k (--interval-discount) is kept but unused. Give the table's JSON text in one
# argument, as config.k_table_text writes it (at most 32,768 bytes, quoted for the
# shell); a command-line backtest builds a table from its own candidates by default
# (--no-category-k-sweep skips it), shows it on the backtest page and, when it ran the
# option's four runs, writes it beside the page as k_table.json in this same compact text,
# but no command reads that file. It needs nine toggles at fixed
# values, saved or given (tier floors off, spread band 0-1, no category or tag
# excluded, no minimum price movement, no sell level or minimum of days, "Skip if
# closing within" off), or the run exits 2 naming each one that differs; so does a
# table the strict reader refuses. With no category listing the run buys, adds to and
# trims nothing. The "Live settings:" line names the table, `per-category k on (table
# <digest>, N categories, k <lowest>-<highest>)`, then `(default: off)` while the saved
# defaults hold no table, and reads `k 0.8 (unused: per-category k on)`
python3 -m kalshi_betting.main --mode prod --dry-run --category-k '<the table JSON>'

# ... or off for this run, whatever the saved defaults say
python3 -m kalshi_betting.main --mode prod --dry-run --no-category-k

# Model mode for this run only: each time-series pair would be sized, added to and
# trimmed at a trained model's chance of paying, in place of k. Give the model pin's
# JSON text in one argument, {"kind": ..., "file": ..., "digest": ...}. It sets tier
# floors off, spread band 0-1, no sell level or minimum of days, "Skip if closing
# within" off and per-category k off before the other flags, and a flag that gives
# one of those another value exits 2. Every run loads the model file (exit 2 before
# logging or any request if it is missing or refused) and scores each pair with it;
# without --dry-run, a production run trades real money at the model's chances
python3 -m kalshi_betting.main --mode prod --dry-run --model '<the pin JSON>'

# ... or off for this run, whatever the saved defaults say
python3 -m kalshi_betting.main --mode prod --dry-run --no-model
```

The live strategy has seventeen toggles: whether the time-series deadline-gap tier
floors apply, the time-series spread band on `pB − pA`, the interval discount
`k`, the per-trade Kelly cap, the Kalshi categories a pair may not trade in (`exclude_categories`, `null` for
none) and the tags it may not trade in (`exclude_tags`, `null` for none), whether a
production run rebalances the pairs the account holds (`rebalance`, off unless
saved on: before it buys, it sells part of each exact held time-series pair, or
lone leg whose partner paid out $0, that has outgrown its Kelly size, and it may add to
a held pair; see [Adding to a pair
the account already holds](#how-it-profits) and [Trimming a held pair to its
Kelly size](#how-it-profits) above), the least move, up or down, in a held
pair's price a trim or an add-on needs (`min_price_move`, in dollars in 5c
steps from 5c to $1, `null` for none; only with rebalancing on), how close to
maturity a held position may still be rebalanced (`rebalance_min_days_to_maturity`,
"Rebalance until": `null` for always, 1 or 7 days; only with rebalancing on; a trim
or an add-on is held back, first, for a position whose later market closes in fewer
than that many days; the backtest's walk applies the same rule, the backtest page's
filter bar shows it, and the dashboard's Trading tab offers it; Rebalance no
clears it), how long a held position must go without a trade before it may be
rebalanced (`rebalance_wait_days`, "Wait after a trade": 1, 2, 3 or 7 calendar
days, counted on the bot's own clock from the last fill of any sort on its
markets, a fill by hand included; it has no off and is kept with rebalancing off,
when it changes nothing; the backtest page's filter bar simulates every choice,
and the dashboard's Trading tab offers it), the share of
potential profit at which it sells a held position (`sell_at`, `null` for
never; see [Selling a held position](#how-it-profits) above), the fewest
days before maturity it may sell at (`sell_min_days`, `null` for no minimum),
"Skip if closing within" (`buy_min_days_to_close`: the fewest days, 3, 7 or 14,
from the moment a run looks to the close of every market a purchase would buy,
a new pair or an add-on; `null` for off; it never holds back a sale or a trim:
each live run, prod and dev, applies it at the moment it reads the markets, to the
held pairs it may add to and to the markets the pair finder reads, as the Live
Trading Data Flow above shows) and per-category k (`category_k`, DR-81: left out
for off, or a table giving the `k` each pair is sized, added to and trimmed at by
its Kalshi category and band of mid spread, which holds nine other toggles fixed;
see `docs/claude/known-gotchas/per-category-k.md`) and model mode (`model`: left out
for off, or a pin naming one trained model file whose chance of paying would replace
`k`, which holds seven other toggles fixed; every run mode takes it, real-money runs
included;
see `docs/claude/known-gotchas/pair-data-and-models.md`), which of a question's
pairs it may buy and in what order (`pair_choice`, "Pair choice": left out for
`widest`, only the question's widest pair, bought in order of what a win earns; or
`expected`, every tradeable pair, bought in order of expected return on the money at
risk per 30 days, as the backtest ranks) and K by days (`k_by_days`: left out for off,
or a `k` for each group of days between a pair's two deadlines, which a full backtest
measures and which needs `expected`; for both see
`docs/claude/known-gotchas/pair-choice-and-k-by-days.md`). **A
live run reads them only from the saved live defaults, `live_defaults.json` in
the repo root** (gitignored operator state, like `scheduler_state.json`, in the
checkout the scheduler runs from). With no file saved, every live run, prod and
dev, scheduled or by hand, exits `2` before it logs, connects or requests
anything, and says how to save one: in the dashboard's Trading tab
(`./start_dashboard.sh`), or from the seed values with
`./start_dashboard.sh --seed` (tier floors off, spread band
0–0.5, `k` 0.80, a 10% per-trade cap, no category
or tag excluded, Rebalance yes with no minimum price movement and a 7-day wait
after a trade, selling off, "Skip if closing within" 7 days, per-category k
off, model mode off, Pair choice "Widest gap" and K by days off). A saved file
that leaves `rebalance` out reads it as **off**: a file saved before the
setting existed (nobody confirmed a value for it), or one saved with it off,
which the writer leaves out. To turn it on for every run, follow the order under
[Turn on live rebalancing](#turn-on-live-rebalancing), which checks a dry run
first; the dashboard's Trading tab offers the choice, and the backtest page's
filter bar passes it to the Trading tab only from a page that shows it.
`min_price_move`, `rebalance_min_days_to_maturity`, `sell_at`,
`sell_min_days`, `category_k`, `model`, `pair_choice` and `k_by_days` are left out
the same way while they are off (no minimum, always, never selling, no minimum of
days, per-category k off, model mode off, Pair choice "Widest gap", K by days off).
**"Skip if closing within" and "Wait after a trade" are the two exceptions:** a
saved file that leaves `buy_min_days_to_close` out (every file saved before the
setting existed) reads it as **7 days**, the one-week default, not as off, so
such a file needs nothing saved again to take it. The writer therefore always
writes that key, as `null` for off, so a file saved with it off reads back off
(the save checks its own text first, and refuses one that would read back
otherwise). Likewise a saved file that leaves `rebalance_wait_days` out (every
file saved before the setting existed) reads it as **7 days**, the wait every
live run used before it could be chosen, and the writer always writes it. So a
file with the other nine off holds the six required toggles,
`rebalance_wait_days` and `buy_min_days_to_close` (code from before
the same-title cap was removed cannot read it, since it requires
`same_title_size_cap`, and code from before "Skip if closing within" refuses
the key); a file that rebalances, sells or holds a k table or a model pin carries
those keys too
(`rebalance` and `min_price_move` right after `exclude_tags`,
`buy_min_days_to_close` last but for a table, `category_k`, and a model pin,
`model`, which follow it in that order),
and code from before them refuses it (code from before "Wait after a trade"
refuses every file this version saves, since each holds
`rebalance_wait_days`). A confirmation link that leaves
`buy_min_days_to_close` out keeps the saved value (the seed's 7 days with none
saved): the Trading tab's dropdown bar has a "Skip if closing within" dropdown
for it. **A file saved before Rebalance** — one holding `add_to_held_pairs`,
`trim_to_kelly` or `trim_min_rise`, the three settings `rebalance` and
`min_price_move` replaced — is refused by every live run (exit `2`, nothing
traded) until it is saved again; the message ends `do not delete the file: a
Confirm and save on those pages replaces it`, the defaults server's pages offer
its values in their new form (see [Save the live
defaults](#save-the-live-defaults-do-this-first-after-upgrading)), and the
scheduler logs an ERROR saying so when it starts. So is **a file saved before
the category filter became a list of categories to exclude** — one holding
`categories` (the old list of categories to trade), which `exclude_categories`
replaced — and **a file saved before the tag filter became a list of tags to
exclude**, which is every file saved before that change, since each holds
`tags` (the old list of tags to trade), which `exclude_tags` replaced: the
defaults server's pages offer its values with no category or tag excluded,
and, when its `categories` or `tags` listed names, say in red that those
values trade every category, or every tag, and how to keep the old filter. So
is **a file saved before the same-title cap was removed**, which is every file
saved before that change, since each holds `same_title_size_cap` (an extra
per-trade cap on same-title pairs), which nothing replaced, since the bot
trades time-series pairs only: the defaults server's pages offer its values
with no same-title cap. A
saved file that cannot be
used for any other reason — unreadable, malformed, or holding a
value the bot refuses — stops every live run the same way, naming the file and
the reason. Fix it, or delete it and then save new defaults: the defaults
server will not save over a file it refuses (its page answers 409 until the
file is fixed or gone). **After this change is deployed, save them in the scheduler's checkout
before the next scheduled run**, in the order under
[Save the live defaults](#save-the-live-defaults-do-this-first-after-upgrading), or it exits `2` and its slot is spent (the
scheduler logs an ERROR when it starts while none usable are saved). A live run never
falls back to `config.py`'s toggle constants (`TIME_SERIES_TIER_FLOORS`,
`TIME_SERIES_SPREAD_BAND`, `TIME_SERIES_INTERVAL_PROB_DISCOUNT`,
`BUDGET_FRACTION`, `TRADE_EXCLUDE_CATEGORIES`, `TRADE_EXCLUDE_TAGS`,
`REBALANCE`, `MIN_PRICE_MOVE`, `REBALANCE_MIN_DAYS_TO_MATURITY`, `REBALANCE_MIN_DAYS_SINCE_TRADE`, `SELL_AT`, `SELL_MIN_DAYS`, `BUY_MIN_DAYS_TO_CLOSE`, `CATEGORY_K`): those are the backtest's `k`, per-trade cap and wait after a trade, and the fallback for library callers
that hand no settings.

**Since the operator decision of 2026-09-27 `config.py` ships tier floors off,
spread band 0–0.5, `k` 0.80 and no per-trade cap (`BUDGET_FRACTION` 1.0),
with no category or tag excluded** (and rebalancing on,
a later toggle; the seed differs in two fields: a 10% per-trade cap and
"Skip if closing within" at 7 days, off in config.py) — before
it, tier floors on,
no band, `k` 0.75, a 20% cap for every pair and no extra same-title cap. (The
decision also capped same-title pairs at 20%; that cap went when the bot
stopped trading them.) One pair still stakes at most 20% of the portfolio
value: a time-series trade sizes under `1 − k` = 0.20 (on books neither of
which is crossed, which the scanner requires). Read the decision
record in `CLAUDE.md` ("The live defaults of 2026-09-27 — decision record")
before a live run. It records the evidence the operator shipped these values
against, verbatim: the 365-day backtest dashboard's cell for this rule (33
trades, +78.4%, max drawdown −9.3%); V0, a weekly live-contest replay of the
rule (77 trades, +50.8%, max drawdown −28.4% against a −20% stop limit —
verdict STOP on drawdown); and the finding that the dashboard's evidence for
this rule is anchor-fragile (the backtest then entered at Monday 09:00 UTC while
the scheduler ran at Monday 09:00 host-local; anchored at 09:00 PT the cell
returns +26.3% with a −24.2% max drawdown, and across 13 anchors the live
replay spans −56% to +51%). The operator shipped them despite V0's STOP and the
anchor finding.
The backtest now enters at what was then the scheduler's own instant, Monday
09:00 Los Angeles (see the v3 prefilter note below); measured exactly over one corpus assembled for it, this rule's
cell returns +1.9% with a −26.4% max drawdown at 09:00 Los Angeles, against
+58.9% / −13.2% at 09:00 UTC on the same corpus.

Each toggle has a flag that
overrides it for **this run only**, in either mode: `--tier-floors` /
`--no-tier-floors`, `--spread-min X` / `--spread-max Y` (either alone keeps
the saved other bound), `--interval-discount K` (in `(0, 1]`),
`--size-cap PCT` (whole percent, in 5% steps; 100 = no cap; with Rebalance
yes, a lower cap or a higher `k` also sells, before anything is bought, part
of each exact held time-series pair, and of each lone leg whose partner paid
out $0, now worth more than its Kelly size, once its wait has passed), `--rebalance` /
`--no-rebalance` (production runs only: a dev run holds nothing;
`--no-rebalance` also clears the minimum price movement and the "rebalance until"
setting), `--min-price-move CENTS` / `--no-min-price-move` (whole cents, a
multiple of 5 from 5 to 100; needs rebalancing on, saved or given),
`--rebalance-min-days-to-maturity N` / `--no-rebalance-min-days-to-maturity`
(rebalance a held position only while its later market closes at least N days
from today, in UTC dates; N is 0 for always, 1 or 7; needs rebalancing on,
saved or given), `--rebalance-wait-days N` ("Wait after a trade": rebalance a
held position only once N calendar days, on the bot's own clock, have passed
since the last fill on its markets; N is 1, 2, 3 or 7; it has no off, and with
rebalancing off it changes nothing), `--sell-at PCT` /
`--no-sell` (a whole percent from 1 to 100; production runs only; `--no-sell`
also clears the minimum of days), `--sell-min-days N` / `--no-sell-min-days`
(needs a sell level, saved or given), `--buy-min-days-to-close N` /
`--no-buy-min-days-to-close` ("Skip if closing within": N is 0 for off, 3, 7 or
14; it needs no other setting), `--category-k JSON` / `--no-category-k`
(per-category k: the table's JSON text in one argument, which the run sizes,
adds to and trims each pair by, keeping `--interval-discount`'s `k` but using it
nowhere; it needs the nine toggles a table holds fixed, saved or given — tier
floors off, spread band 0–1, no category or tag excluded, no minimum price
movement, no sell level or minimum of days, "Skip if closing within" off; with
Rebalance yes, a higher `k` for a held pair's category and band also sells),
`--model JSON` / `--no-model` (model mode: the model pin's JSON text in one
argument, `{"kind": ..., "file": ..., "digest": ...}`, naming one trained model
file whose chance of paying would size, add to and trim each pair in place of
`k`; it sets the seven toggles model mode holds fixed — tier floors off, spread
band 0–1, no sell level or minimum of days, "Skip if closing within" off,
per-category k off — before the other flags, and a flag that gives one of them
another value is refused; every run, real-money runs included, loads the model
file (exit `2` when it is missing, changed or refused) and scores each pair with it,
and `--no-model` turns a saved model off for the run, keeping the saved values
model mode holds fixed) and
`--exclude-category NAME` / `--exclude-tag NAME` (repeatable; a tag may be
written `"Category · Tag"` to exclude it in one category only;
`--no-exclude-category` / `--no-exclude-tag` clear an exclusion the saved
defaults set). A flag not given keeps the saved value. `--exclude-category`
replaces every saved excluded category for the run, so a category the saved
defaults exclude trades this run unless it is listed again, and
`--exclude-tag` replaces every saved excluded tag the same way; there is no
extra warning, but the `Live settings:` line marks the field `(default: …)`.
`--category`, `--any-category`, `--tag` and `--any-tag`, the flags of the old
lists of categories and tags to trade, are refused (exit `2`) with the
replacement named. `--no-category`, which is no flag but a near miss of two, is
refused (exit `2`) naming `--no-exclude-category` and `--no-category-k`, so it
is never read as the second; a shorter start (`--no-c` to `--no-categor`, or
`--c` to `--categor`, which also start the retired `--category`) matches two
flags and is refused as ambiguous (exit `2`), and so does a shorter start the
model flags share with another flag (`--mo` or `--mod`, which also start `--mode`,
or `--no-m`, which also starts `--no-min-price-move`). The old same-title cap flag is refused too (exit `2`),
whatever value it is given: there is no same-title cap any more, and the
message says to restart a defaults server still running older code, which
adds that flag to every run it starts. The values are
validated exactly as the saved ones are, before anything is logged or
requested — a cap off the 5% grid, `k` outside `(0, 1]`, a band floor at or
above its ceiling, an empty category or tag name, the name `any` or `none`
(which would read like `null` on the `Live settings:` line, `exclude categories
none` / `exclude tags none` — use `--no-exclude-category` / `--no-exclude-tag`,
or `null` in `live_defaults.json`), a tied tag whose tag half is `any` or whose
category or tag half is blank, or an excluded category written as a tied tag
(`--exclude-category "Sports · Basketball"`: only a whole category can be
excluded) exits `2` with the reason. A tied tag whose category is excluded too
is allowed: it excludes nothing more. A dot
with no space beside it ("·Basketball", "Sports·") is an ordinary character of
a plain tag, not a tie.

A pair is filed under a category and tag exactly as the backtest dashboard's
Exclude categories and Exclude tags menus file a trade: by market A's own series, looked up in
Kalshi's /series listing (its category, and the series' FIRST tag), or, for a
series the listing lacks, the ticker-prefix label and `General`.

The rule: a pair trades unless its category is excluded or its first tag is
excluded. Every category and tag not excluded trades, one the backtest never
saw included. A plain tag (`--exclude-tag Basketball`) is excluded under every
category; a tag tied to a category (`--exclude-tag "Sports · Hockey"`: a space,
a middle dot, a space) is excluded in that category alone:

```bash
# Every category but Politics, and of Sports every tag but Hockey
python3 -m kalshi_betting.main --mode prod --dry-run --exclude-category Politics --exclude-tag "Sports · Hockey"
```

While any category or tag is excluded, a pair whose series Kalshi's /series
listing does not hold (a series newer than the cached listing, say), or whose
event ticker is blank, is not traded: its category and tag would be a guess
from its ticker prefix, so it could trade through the exclusion of its real
category or tag. One WARNING counts such pairs and names up to five of their
series (`CATEGORY_FILTER_MAX_NAMED_SERIES`); with nothing excluded the filter
does nothing. Names match case-insensitively, a tied tag's two halves
included. A plain tag differs from the dashboard's Exclude tags menu in one
way: it is excluded under **every** category, where the menu's tags are
scoped to one (`--exclude-tag Soccer` alone also excludes the Economics and
Entertainment series whose first tag is Soccer — 62 of the 210 first tags on
Kalshi's 2026-09-25 listing sit under more than one category). And a first tag Kalshi spells in two casings under one category
("Anime Awards" / "Anime awards") is one tag here but two boxes in the menu.

The dashboard's Exclude categories and Exclude tags menus can show exactly this filter
(nothing ticked shows the whole run). The Exclude categories menu leaves out the
categories ticked, as `--exclude-category` does, and the Exclude tags menu the
"Category · Tag" boxes ticked, as a tied `--exclude-tag` does. Suppose the
Exclude categories menu lists Economics, Politics and Sports: tick **Politics**,
then, in the Exclude tags menu, tick **Sports · Hockey** (ticking a tag leaves
out that tag's trades in its own category and does not tick the category; every
other tag counts in full). The page's Live rule line names these boxes for a
saved filter. The page now shows every category but Politics and every Sports
tag but Hockey — what the flags `--exclude-category Politics --exclude-tag
"Sports · Hockey"` above trade — and the dashboard's Trading tab follows
exactly those ticks as the live exclusions (`exclude_category=Politics&exclude_tag=Sports
· Hockey`). The bar passes the Trading tab nothing, and says why in red, while
the ticks keep no trade of the scenario
shown, would tick every tag of a category while a category whose name
differs from it only in letter case still keeps a tag (a live filter reads the
two as one category, so it could not leave out the first whole), would send a
name the server refuses (a name reading any or none, or a
tag of a category whose name holds " · ", which a live filter would read as
another category and tag), or would make a proposal the server does not take
(more than 400 excluded categories or 400 excluded tags, letter-case twins
counted, a query over 65,512 bytes after `/confirm?`, each ' taking three
bytes, or over 65,187 bytes as the trading page posts it back with its own
fields, where each ! ' ( ) ~ takes three bytes). The menus offer only the tags this backtest saw, so a
category with every tag ticked is sent as the category itself (a tag of it the
backtest never saw does not trade either), while one with only some ticked is
sent as those tags, and a tag of it the backtest never saw trades live. A confirmation link may name up to
400 excluded categories and 400 excluded tags; it refuses the very same name
twice, a name with two spaces in a row, and the old `category` and `tag`
fields ("this link names category, which exclude_category replaced …"), and it
leaves out a second spelling of a name in another letter case. Names are
checked for form only, so a hand-made link can name a look-alike of a real
category (say with a Cyrillic letter) in place of the real one, which then is
not excluded: read the page's table before you confirm. The page's own "Live
rule" line says what to tick in each menu to see the filter your saved defaults
hold. The dashboard's Trading tab has the same two menus, listing every name
it excludes and then every name the backtest page's menus list
(`backtest_filter_names.json`, which each backtest build writes beside the
page), and `backtest.py` has no category flag (it simulates everything once and the page
shows the share the menus leave).

Code from before the same-title cap was removed refuses a saved file this
version writes (the file has no `same_title_size_cap`, which that code
requires; code from before the tag filter became a list to exclude requires
`tags` too, and code older still `categories`), and this version refuses one
that code wrote: pull in every checkout that trades, and restart the
scheduler daemon and `./start_dashboard.sh`, together.

A live run never buys a market in an excluded category or tag, as either leg
of a pair, judging each market by its own series. The market fetch leaves such
markets out as it reads them, and a second check takes out the ones it must
keep because the account holds or has traded them, before the time-series
finder looks for pairs. Sales and trims are not affected. With neither set the
filter does nothing. It reads no listing of
its own: every run reads the listing once, just before the market fetch, and
the filter (and, on a run started with `--result-file`, each trade's category
and tag in its result) uses that copy. A production run fetches the listing
again every run (about a second),
so a series Kalshi added since the last run is filed by its real category and
tag. Only when that fetch fails does it use the cached copy
(`backtest_cache/series_categories.json`). It leaves out any market whose
series the listing lacks, since that market's category and tag are not known,
and one WARNING says how many and names their series.
A dev run reads the cached copy only. With no listing at all it keeps no pair (it never
guesses a category) — the run then finds no pair and exits `0`, like any run
that finds none, so the filter's WARNING is the line that says why — and a
name no series carries (for a tied tag, a category and tag no series carries
together) is logged as a likely typo: an excluded category of that kind
excludes nothing.

Every run logs a `Live defaults:` line naming the saved file, when and from
what it was saved, then one `Live settings:` line naming all seventeen, each one a
flag moved away from the saved defaults marked `(default: X)`. A production run
that will submit orders under any such departure also logs a WARNING saying its
trades follow the flags, not the saved defaults (a dry run and a dev run do
not).
A WARNING also names any setting that empties part of the strategy — a band
ceiling below, or within float noise of, the time-series entry floor (with the
tier floors on, the larger of a deadline-gap tier and the band's floor; with
them off, the band's floor alone) — or
lets one pair stake more than 20% of the portfolio value
(`LIVE_EXPOSURE_WARN_FRACTION`), and `k = 1` (with per-category k on, a table
whose every `k` is 1), at which no time-series trade can size. The scheduler passes none of these flags, so a scheduled run trades
exactly the saved live defaults and its line carries no mark. A production run's
separator row in `trade_log.xlsx` carries the same line (`settings: …`), with
the same `(default: X)` marks, ending `| defaults: <the saved file, when and
from what>`, so rows traded under a flag, and rows traded under one set of
saved defaults or the next, can be told apart in the workbook itself.

These flags never reach a backtest, and `backtest.py`'s own `--interval-discount`
/ `--spread-min` / `--spread-max` never reach live trading.

### Limit how far out a contract's deadline can be

```bash
python3 -m kalshi_betting.main --mode dev --max-horizon-days 14
```

Optional in both dev and prod. Only markets closing within the given number of
days from the moment the bot runs are handed to the pair finder. Omit the flag
(the default) to consider all otherwise-eligible markets regardless of deadline.

When the flag is set, the run logs one `Horizon filter: kept N of M markets
closing on or before <cutoff>` line at INFO, so a run whose pair counts differ
from the previous one can be attributed to the horizon rather than to the
market. The cutoff is *now + N days* — a time of day, not a midnight boundary —
and is printed to the second. Nothing is logged when the flag is absent.

"Skip if closing within" works the other way: it keeps only markets closing *at
least* its days after the run looks. A horizon below that many days leaves nothing
both could keep, and one of exactly that many leaves only a market closing in the
short time between the run reading the markets and applying the horizon (which
reads its own clock). Either way the run logs one WARNING (`--max-horizon-days 5 is
below this run's "Skip if closing within" of 7 days: …`, or `--max-horizon-days 7
equals …`) and goes on: it buys nothing, or next to nothing. A production run's
warning ends by saying its sales and trims are not held back; a dev run makes none.

### Backtest

```bash
python3 -m kalshi_betting.backtest
```

Runs from 2024-01-01, starting from what your Kalshi account is worth now, pairing same-event ladders at the configured switch (on by the 2026-09-26 decision). The starting balance is the account's portfolio value — its cash on every shard plus what Kalshi says its open positions are worth, the figure live runs size their trades on — read once from the production account before anything is fetched; the simulation holds it all as cash. When Kalshi's reply has no readable positions value the cash alone is used, with a WARNING. If the balance cannot be read (no network, bad credentials), or what it reads comes to nothing (an account worth $0, or no cash beside a positions value that could not be read), the run stops before the fetch with the reason on the terminal (exit 1); `--balance DOLLARS` starts from an amount of your choosing and makes no balance read. A starting balance below the $50 a live run needs before it trades (`config.MIN_BALANCE_CENTS`) draws a WARNING, since the backtest trades from it anyway. The log's `Starting balance` line and the dashboard's header say where the amount came from, e.g. `Starting balance: $211.42 (the account's value at 2026-10-02 21:30 UTC: cash $116.15 + open positions $95.27)`. Unlike a live run, the backtest does not check the positions value against the contracts held: it risks no money, and both parts are shown. Results are cached in `backtest_cache/`. The run ends by pointing at `backtest_dashboard.html` and at how a scenario on it becomes the live defaults, or is traded: run `./start_dashboard.sh` (it starts the live dashboard, whose Backtest tab is the page, and the defaults server), then choose the scenario on the Backtest tab's filter bar, which the Trading tab follows, and use the Trading tab's Confirm and save or Confirm and trade button (see [The Trading tab](#the-trading-tab)).

Options:

```bash
python3 -m kalshi_betting.backtest --start-date 2023-01-01 --balance 50000   # start from $50,000 instead of the account's value (no balance read)
python3 -m kalshi_betting.backtest --no-cache   # instead of reading the disk cache, put the assembled market list together again and fetch every candle again, and the same for the pair database's rebuild (its own market list and candles, so the candles of markets both use are fetched twice)
python3 -m kalshi_betting.backtest --latest-data   # bring a market list put together earlier today up to the minute first (a second backtest on one UTC day otherwise reuses the first one's list); it replaces the saved list, which can stop another backtest still reading it; not with --no-cache
python3 -m kalshi_betting.backtest --max-horizon-days 14
python3 -m kalshi_betting.backtest --interval-discount 0.60   # override k for this run only
python3 -m kalshi_betting.backtest --rank-by win-profit      # buy each Monday's pairs in order of what a win earns, as backtests did before 2026-12-23 (default: expected, the expected return on the money at risk; docs/claude/known-gotchas/pair-choice-and-k-by-days.md)
python3 -m kalshi_betting.backtest --no-sweep   # skip the k-grid re-simulation (the dashboard filter bar's k select offers one point; one k column in the scenario explorer)
python3 -m kalshi_betting.backtest --same-event-ladders     # force same-event deadline ladders ON for this run (the configured default)
python3 -m kalshi_betting.backtest --no-same-event-ladders  # force them OFF for this run (the rule before the 2026-09-26 decision)
python3 -m kalshi_betting.backtest --no-scheduled-close     # read every settled market's realized close for this run (default on: the scheduled close a live run saw, from a rule learned per series from backtest_cache/scheduled_closes/)
python3 -m kalshi_betting.backtest --stale-quote-hours 48   # an entry, a sale or a Kelly trim needs each market to have traded or moved its quote within 48 hours of the checkpoint, for this run (default 24: config.BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS)
python3 -m kalshi_betting.backtest --no-stale-quote-check   # trade on a quote however long it has been unchanged, for this run
python3 -m kalshi_betting.backtest --max-volume-share 5      # a buy or a sale takes at most 5% of the contracts each of its markets traded in the next day, for this run (default 10%: config.BACKTEST_MAX_VOLUME_SHARE; it reads hours a live run cannot see and only makes trades smaller)
python3 -m kalshi_betting.backtest --no-volume-cap           # hold trades only to the modeled book, for this run
python3 -m kalshi_betting.backtest --buy-min-days-to-close 3  # "Skip if closing within" 3 days for this run: buy or add to a pair only at a Monday checkpoint at least 3 days before both its markets close (each market's scheduled close where known, else 00:00 UTC of the last day its wording names, never the close Kalshi recorded; N is 0 for off, 3, 7 or 14; default 7: config.BUY_MIN_DAYS_TO_CLOSE_DEFAULT)
python3 -m kalshi_betting.backtest --no-buy-min-days-to-close  # buy however soon a market closes, for this run
python3 -m kalshi_betting.backtest --spread-min 0.30 --spread-max 0.60   # primary scenario's time-series spread band (backtest only)
python3 -m kalshi_betting.backtest --no-band-sweep           # skip the spread-band grid (and its tier-floors-off runs); the dashboard's scenario explorer has nothing to show, and its filter bar offers the primary band only, with the Tier floors select disabled
python3 -m kalshi_betting.backtest --no-cap-sweep            # skip the per-trade size-cap sweep: the dashboard offers config.BUDGET_FRACTION only (smaller, faster page)
python3 -m kalshi_betting.backtest --no-rebalance-sweep      # skip the dashboard's "Rebalance" and Min. price movement selects (their simulations run only while the dashboard is built, so this makes that step faster and leaves both selects disabled)
python3 -m kalshi_betting.backtest --no-move-sweep           # keep "Rebalance" but skip the dashboard's Min. price movement select (add to or trim a held pair only once its total price has moved a chosen number of cents, up or down, since the last trade on it; simulated only while the dashboard is built)
python3 -m kalshi_betting.backtest --no-maturity-sweep       # keep "Rebalance" but leave out its "Rebalance until" choices (rebalance only while the later market closes at least 1 or 7 days away; simulated only while the dashboard is built; skipping them leaves the dashboard's "Rebalance until" select shut)
python3 -m kalshi_betting.backtest --no-wait-sweep           # keep "Rebalance" but leave out its other waits after a trade (1, 2 and 3 days beside the run's own 7; simulated only while the dashboard is built; skipping them leaves the dashboard's "Wait after a trade" select shut at 7 days; a live run waits by its own saved rebalance_wait_days)
python3 -m kalshi_betting.backtest --no-close-sweep          # skip the other "Skip if closing within" choices (every one of config.BUY_MIN_DAYS_TO_CLOSE_CHOICES but the run's own: the pairs each would buy, found during the run, and each scenario at it, simulated only when a report reads it; the backtest page's "Skip if closing within" menu shows them)
python3 -m kalshi_betting.backtest --no-category-k-sweep     # skip the per-category k option (DR-81; docs/claude/known-gotchas/per-category-k.md). By default the run builds a table of k for each Kalshi category in each band of mid spread from its own candidates (found with the tier floors off, spread band 0-1 and "Skip if closing within" off, each filed under its category by the /series listing; with no listing, one WARNING and no table) and, when config.CATEGORY_K_MIN_TABLE_CANDIDATES (100) of them have settled before its last Monday, simulates four runs during the run (Rebalance no, and Rebalance yes until maturity, 1 day and 7 days before it) at the saved live defaults' size cap and, for the three that rebalance, their wait after a trade (the run's own without them), each Monday at a table built only from the candidates settled before it (the table of every candidate until 100 have), and scores the table's forecast against the run's single k (Brier score and log loss). One INFO line gives the results, kept in the saved run as BacktestSweep.category_k; the backtest page's Per-category k Table section shows the table, its counts and its forecast scores, its filter bar's Per-category k menu shows the four runs' results at Yes (on a page that can show every value they held), and when the four runs exist the build that writes the page also writes the table beside it as k_table.json, which the Trading tab offers and no live run reads. Skipping it saves those four simulations and, when no other family found the entries under those rules, one more entry pass; the page then has no such section, and the run removes an earlier run's k_table.json
python3 -m kalshi_betting.backtest --no-sell-sweep           # skip the dashboard's Sell and Min. days to maturity selects (their simulations run only while the dashboard is built, so this makes that step much faster and leaves both selects disabled)
python3 -m kalshi_betting.backtest --workers 4               # simulate the dashboard's Rebalance, "Skip if closing within" and Sell menus in 4 worker processes (default: what this machine's cores and memory allow, at most 8, and the log says what limited it; 1 runs them in the main process; the page is the same at any count; --sell-workers is its old name)
python3 -m kalshi_betting.backtest --dashboard-only --no-resume  # rebuild the page from the last run, simulating every menu again even if an earlier build of it stopped partway (without --no-resume, --dashboard-only goes on from where that build stopped)
python3 -m kalshi_betting.backtest --no-pair-data            # skip rebuilding the pair database (pair_data.sqlite), which every full run otherwise does before its sweep
python3 -m kalshi_betting.backtest --no-models               # skip training the four models (and the replays of them that the Models page draws), which every full run otherwise does after the pair database's step and before its sweep
python3 -m kalshi_betting.backtest --pair-data-only          # rebuild the pair database, then the Pairs page, and stop: no account read, no backtest, no backtest page, no Data page, no Models page (exit 0 when written, 1 when not; --no-cache, --latest-data and --no-pair-page are the only other flags it uses, and the others are still checked for a valid value, then ignored)
python3 -m kalshi_betting.backtest --dashboard-only           # rebuild backtest_dashboard.html from the last full run, without running the backtest again
python3 -m kalshi_betting.backtest --dashboard-only --no-sell-sweep --no-rebalance-sweep   # the same, quickly: each --no-*-sweep flag drops that family from the saved run
python3 -m kalshi_betting.backtest --dashboard-only --accept-changed-simulator        # rebuild even though the simulator's code changed since the run (see below)
python3 -m kalshi_betting.backtest --no-pair-page            # skip the Pairs page (pair_data_page.html) a run builds after the Data page (also with --dashboard-only and --pair-data-only): a few seconds to a minute, by how many hourly rows the pair database holds
python3 -m kalshi_betting.backtest --no-model-page           # skip the Models page (model_dashboard.html, the live dashboard's Models tab) a run builds last, after the Pairs page, from the run's model results (also with --dashboard-only, from the saved run's results; --pair-data-only builds none): a few seconds to a minute
python3 -m kalshi_betting.backtest --no-eda                  # skip the Data page (eda_dashboard.html) a run rebuilds after its own page (also with --dashboard-only): its first build, or one after many new day files, reads each cached day file once and can take several minutes (about 10 on a full cache); later builds take seconds
```

**Rebuilding the dashboard without the backtest.** Right after the sweep, before the page is
built, every full run saves what it hands the dashboard to `backtest_sweep.pkl.gz` in the repo
root (gitignored; each run replaces it): the whole sweep with its lazy families, the start date,
the starting balance and where it came from, Kalshi's /series listing, the primary `k` and the
window's last day. `--dashboard-only` loads that file, reads the T-bill yields again and builds
the page with the same arguments, so a dashboard change can be checked, or a page build that
stopped part way finished, without fetching anything or asking Kalshi for anything. The page's
lazy cells (the size caps, Sell and Rebalance) are still simulated while it is built, so a full
rebuild takes as long as the run's own dashboard step; `--no-sell-sweep`, `--no-rebalance-sweep`,
`--no-move-sweep`, `--no-maturity-sweep`, `--no-wait-sweep`, `--no-close-sweep` and `--no-cap-sweep` drop that family (or that part of it) from the saved run first, giving the page a run with that flag would have built;
`--no-category-k-sweep` drops per-category k's results the same way (`BacktestSweep.category_k`,
whose table the page's Per-category k Table section shows; the run simulated their four runs
already, so no size-cap flag narrows them, and since a rebuild never removes `k_table.json`, an
earlier one is left beside the page, while a rebuild whose saved run holds the four runs writes
it again); and `--workers` applies. The flags that shape a run (`--start-date`, `--balance`, `--no-cache`, `--latest-data`,
`--max-horizon-days`, `--interval-discount`, `--no-sweep`, `--rank-by`, the ladder flags, `--spread-min`,
`--spread-max`, `--no-band-sweep`, the scheduled-close, stale-quote, volume-cap and "Skip if closing
within" flags, `--no-pair-data`, `--pair-data-only` and `--no-models`) are refused with it; it never trains the models,
and the page keeps the saved run's model results. Because those lazy cells are simulated with
the code as it is at the rebuild, the file is stamped with a fingerprint of the simulator's code
(`backtester`, `strategy`, `scanner`, `depth_model`, `historical`, and the parts of `config.py` they
read; comments, docstrings and `dashboard.py` never count), and a rebuild after that code changed
is refused (exit 2): the run's own figures and those cells would come from two different versions
of the code. Run the backtest again, or pass `--accept-changed-simulator` to build the page anyway
(a WARNING names the files that changed). A missing file exits 2; one that cannot be read or loaded
exits 1, and so does one saved in an earlier format (before the one Rebalance family, before
the live category filter became a list of categories to exclude, before per-category k's results
were saved, or before each trade recorded the moment it paid out: run the backtest again). A failed save never stops a run: it logs a WARNING and deletes any earlier run's file,
which would no longer match the page. The file is a Python pickle, and loading one runs code, so
only rebuild from a file this program wrote.

**The pair database.** Every full run also rebuilds `pair_data.sqlite` in the repo root, after it
reads Kalshi's series listing and before its sweep: every potential time-series pair settled since
2024-01-01, one row per pair per hour (see `docs/claude/known-gotchas/pair-data-and-models.md`).
The rebuild reads the database's own list of settled markets (a cache file of its own, put
together from the cached day files the first time and brought up to date on each later day),
fills the candle cache for its markets, and writes the new file beside the old one, swapping it in
only once it is complete. A failed rebuild is one WARNING: the old file stays, and the backtest
goes on with its exit code unchanged. So is a refused one: a candle fill that got no candles for
more than 5% of its markets (`config.PAIR_DATA_MAX_FAILED_SHARE`; most likely Kalshi failing or
limiting the requests), or a build that would keep fewer than 90% of the old file's pairs
(`config.PAIR_DATA_MIN_KEPT_SHARE`). `--no-pair-data` skips the rebuild. `--pair-data-only`
builds the two clients, reads the series listing, rebuilds the database and stops, exiting 0 when
it was written and 1 when not; it uses no other flag but `--no-cache` and `--latest-data` (the others are still
checked for a valid value, then ignored). `--no-cache` reaches the rebuild too: its market list is
put together again in full and its candles fetched again, so the candles of markets both the
rebuild and the backtest use are downloaded twice. No live run reads the database, and the
backtest's own simulations never do: model training reads it read-only (every full run trains
the models right after the rebuild, below, and `python3 -m kalshi_betting.model_lab` can train
them alone). The rebuild shares the backtest's caches. Its candle files
start at the later of 2024-01-01 and each market's open, so they can be wider than a backtest from
a later start date asks for; the backtest keeps only the candles inside its own window
(`backtester._candles_in_window`), so how wide those files are never changes its results. The
sweep's "Peak RSS" lines include the rebuild's peak memory (`--no-pair-data` measures the sweep
alone).

**The models.** Every full run then trains the four models (logistic regression, random forest,
XGBoost and a small neural network) on the pair database on disk, in a separate process whose memory
is given back before the sweep, into `models/` in the repo root, with progress in
`kalshi_model_lab.log` (see [Models](#models)). It trains on the database this run rebuilt, or the
old one when the rebuild was refused or failed, or the one `--no-pair-data` left, and its log line
says which. The first training on an empty `models/` folder took 503 seconds (about 8 minutes, at
most 1,270 MiB of memory) on the 3,209 pairs of 17 December 2026, and a training with nothing new
65 seconds, since a later run trains again only the month models whose data or settings changed,
and the four final models whenever the database's last day of data moved. The backtest then
replays each trained model, and the saved live settings, from each tested month, for the Models
page's results (`BacktestSweep.models`). No database file, a training that fails, or one refused
because another training run is writing `models/` is one WARNING: the backtest goes on with its
exit code unchanged, and the Models page lists the reason (those results keep it).
`--no-models` skips the training and the replays; `--pair-data-only` and `--dashboard-only` never
train. A full run ends by building the Models page from those results (see [Models page](#models-page);
`--no-model-page` skips it).

**How trades fill.** Kalshi keeps no historical order books, so the backtest builds
one. It fits a table of how many contracts typically rest near the best bid from the
snapshots that `python3 -m kalshi_betting.depth_model snapshot` saves (see
[Depth snapshot](#depth-snapshot-for-the-backtest)), then, for each trade, builds a book
for each market from that table, the market's 24-hour volume and the candle's own prices,
so the top of the book is the quoted price. The live sizing code (`scanner._enrich_pair`,
then `strategy.compute_trade`) walks it: a bigger trade pays a worse average price, and
the live caps, edge cut and fill-or-kill reach all apply. A sale walks the modeled bid
ladder the same way, at the checkpoint and at each daily check before it (each built from
that check's own 24-hour volume), and a position whose ladder at any of them holds fewer
contracts than it does is not sold that Monday. With no usable snapshot, or no volume data
for a market at that moment, a trade fills at the candle's top-of-book price, in any size,
and a sale at the bid, in any size (so does a sale at a bid below 1c or above 99c, which the table has no ladders
for); the log counts the trades bought that way, and the dashboard's header line says how many of the primary scenario's trades
walked a book (in red when no snapshot was usable at all). Results recorded before this
change filled every trade at one candle price, so none is comparable. As the live sizer
requires, `--interval-discount` must be above 0 and each size cap on the 5% grid.

**Every window runs through today.** A market that settled after Kalshi's
archive cutoff (which trailed today by about two months when this was written)
has no history on the archive's candlestick endpoint, so the backtest asks
Kalshi's live endpoint (`/series/{series}/markets/{ticker}/candlesticks`) for it:
first for a market that settled after the cutoff, and as the fallback after a 404
for any other. A window may therefore start at any date, before or after the
cutoff. The live endpoint's per-request limit is assumed to be the same
5,000 candles as the archive's (not verified), and the archive cutoff is still
reported, as information, in the log and under the dashboard's "Period:" line.

**Cached runs are brought up to date.** The assembled market list
(`backtest_cache/settled_markets_*.jsonl.gz`) holds no market that settled after
it was assembled, while the report's period always runs to today. A run on the
UTC day the cache was assembled (or last extended) reuses it with no network
call, unless it is given `--latest-data`, which brings it up to the minute. A run
on a later day always extends it: one read of the archive cutoff,
then the live endpoint's settled days from the cache's last, partial day through
today are fetched — reusing every day slice already on disk, and today's
markets so far when an [hourly data pull](#hourly-data-pull) saved them — and spliced in, in
the order a fresh assembly gives, and only the new markets' event titles are
resolved. A cache whose archive cutoff has since moved past its last day, one
that records no cutoff (assembled before that was recorded) and a legacy
`settled_markets_*.json` are re-assembled in full; a failed cutoff read or a
failed extension is a WARNING, and the cache is then served as it was. The log's
closing lines and the dashboard's header say whether the corpus was assembled,
extended, reused from earlier the same day, or served as an earlier version
that could not be brought up to date. `--no-cache` still forces a full
re-assembly. An extension costs every newly completed settled day once (an
estimate, measured while combo markets were still read: an hour or two of
paging per full day of combo-heavy listings, with days fetched in parallel —
the 7-day window's seven days took 1 h 47 min), plus today's partial day; each completed day is then stored and shared by every
window.

`--interval-discount K` (`0 < K <= 1`) overrides the time-series interval
discount `k` for this backtest run only — it never reaches live trading, which
reads the saved live defaults' `k` unless `main.py`'s own `--interval-discount`
(a separate flag of a separate command) overrides it for one live run. Omit it
(the default) to run at the configured value,
`config.TIME_SERIES_INTERVAL_PROB_DISCOUNT`. `--no-sweep` skips the extra
re-simulation across `config.INTERVAL_DISCOUNT_SWEEP`; with the band sweep on
(the default), each band is simulated at the primary `k` only, so the scenario
explorer's heatmap has a single `k` column. The empirical-`k`
calibration measurement and its log/dashboard report are unaffected by either
flag — see the sizing bullet under [Strategy change (2026-09)](#strategy-change-2026-09)
and CLAUDE.md for the full mechanism.

`--same-event-ladders` / `--no-same-event-ladders` overrides
`config.TIME_SERIES_SAME_EVENT_LADDERS` for this backtest run only. Omit both
(the default) to run at the configured value — on by the 2026-09-26 decision. Unlike
`--interval-discount`, it changes *which pairs exist* rather than how they are
priced, so it applies identically to every swept `k` and a run with it on is
**not comparable** to a baseline taken without it. It never reaches the live
finder, which binds that constant at import.

**`--spread-min` / `--spread-max` / `--no-band-sweep` — the scenario explorer
(backtest only; these flags never reach live trading, whose own band is the
saved live defaults', or `main.py`'s own `--spread-min` / `--spread-max` for
one live run).** By default — and on the live path until
the 2026-09-27 decision turned the tier floors off and set a 0–0.5 band — the
time-series finder's own directional price filter is the only gate on a
pair's YES-price gap (`pB − pA`): a floor tiered on the deadline gap, and no
ceiling. `--spread-min X` / `--spread-max Y` (each in `[0, 1]`) layer a
BACKTEST-only spread *band* on top of that for the **primary** scenario —
the floor is `max(deadline-gap tier, X)` and the ceiling is `Y`. The raised
floor also tightens the leg-price-sum ceiling to `1 − max(tier, X)`, exactly
as the live rule's entry floor sets `1 − floor` (`1 − tier` with the tier
floors on; `1.0` at the shipped floor of 0 with them off), so a band is
stricter than a YES-gap floor alone. Either flag may be given alone, and omitting both runs the configured
default band (`config.BACKTEST_DEFAULT_SPREAD_BAND`, `(0.0, 1.0)` — no band,
with the tier floors on: exactly the live rule until the 2026-09-27 decision,
and no longer the live rule since — the run's `Live time-series rule (saved
live defaults)` log line and the dashboard's `Live rule (saved live defaults)`
header line name the cell of the band sweep's grid that holds the saved rule:
on the seed values, band 0–0.5 with the tier floors off. Both lines also say
when the saved `k` or per-trade cap differs from the one this backtest sized
at, which is `config.py`'s, and with no usable live defaults saved they say none are
recorded). The resolved floor must be strictly below the
ceiling (a violation is rejected before anything is logged), and a ceiling at
or below a deadline-gap tier logs a WARNING that it empties that tier. The
band sweep is **on by default**, so a default run also re-simulates every
band of `config.SPREAD_BAND_SWEEP_FLOORS` x `SPREAD_BAND_SWEEP_CEILINGS` (36
bands) crossed with every swept `k` (13 values) — 468 scenarios, plus a
standalone time-series (ladders and cross-event together), same-event-ladder
and cross-event simulation per non-empty cell, a split-half out-of-sample
check, and, for every cell that traded at least one event, a re-simulation
excluding the single most concentrated event — computed over the *same*
fetch, pair extraction and candlestick set as the primary scenario (only the
entry-detection pass and the simulation are repeated per band, and only the
no-band band's entry pass scans every pair — once per tier setting, since
the tier-floors-off runs below have a no-band pass of their own: every other
band rescans just the pairs that entered there at its own tier setting,
which cannot change its entries because a band only ever tightens the entry
tests). An "All trades" cell is every entry at its
band (it is the run's actual result); a "Time-series" cell is every
time-series entry, ladders and cross-event together — and it is the one the
explorer's heatmap, banner and equity curve show, because the band and `k`
act on time-series pairs. The backtest simulates time-series pairs only, so
the two hold the same entries. "Ladders" and "Cross-event" split the
time-series entries further; every population is labelled on the page.
`--no-band-sweep` skips that grid, and the tier-floors-off runs below with
it: the primary scenario still runs, but the dashboard's "Scenario
Explorer" section has no scenarios to show, and its filter bar offers the
primary band only, with the Tier floors select disabled. The heatmap's
metric menu always offers eleven metrics, among them the Sharpe ratio,
`k̂ − k` (each band's pooled empirical `k̂` minus the column's `k`; it and
the `k̂` view are both red where `k̂` exceeds `k`, as on the cards), and the
Brier score and log loss of the forecast `k` × mid spread over the band's
qualifying pairs at the column's `k` (lower is better; `k̂ − k` checks only
that the forecast is right on average, these score it pair by pair). With
the size-cap sweep on (the default, `--no-cap-sweep` the opt-out) the
explorer also offers every per-trade size cap, each cap's figures simulated
as the dashboard is built and shipped in a block of its own. The explorer's
fragility banner — one per size cap — reports how many band x `k` cells were computed, what share of the
time-series cells had a positive return, and the split-half rank correlation
of their returns — the point being that the best of many correlated cells
overstates what you should expect, so read any cell with that banner on
screen rather than from one flattering cell (the banner's "best of N"
counts the cells that have a time-series entry, not the whole grid). A
split-half half with no entries reads "—" rather than a 0% return and is
left out of that correlation. One split date serves every cell — the median
entry date of the primary band's time-series entries (each pair's first
qualifying Monday, which no `k` moves; the lower of the two middle dates on
an even count) — so a half is empty
either when at least half of those entries share the first entry date (the
backtest log warns when that happens) or, at any other band or on the "All"
population, when all of that cell's own entries fall on one side of it. A
pair stays in the half its first qualifying Monday falls in, and a
first-half pair is simulated on its Mondays before the split only, so no
first-half trade is dated in the second period; a first-half pair whose
only Kelly-passing Mondays fall on or after the split trades in neither half.

**Tier floors off (backtest only).** With the band sweep on, every band
where a deadline-gap tier floor binds — a floor below a tier, which on the
shipped grid is floors 0, 0.20 and 0.25, 18 of the 36 bands — is entered and
simulated a second time with the two tier floors (0.15 for deadlines up to
15 days apart, 0.30 for 16–30) not applied. "Off" means the band's own floor
is the only floor: `pB − pA ≥ floor` and `pA + nB ≤ 1 − floor`, the
leg-price-sum ceiling staying tied to the floor exactly as it is for a band.
Nothing else moves: the 30-day deadline-gap cap, the band ceiling, the
live-quote and fee checks, the Kelly gate, same-event ladders and the
primary scenario are the same, and so is every tier-on figure
the run reports. At a floor of 0 both tiers go, leaving `pB > pA` (a Monday
whose spread is not strictly positive has no in-between mass to dispute and
is refused, a check that never bites with the tiers on) and the fee check;
at 0.20 and 0.25 only 16–30-day pairs can change; a band whose floor
is 0.30 or more enters the same pairs either way, so it is not run twice. The
tier-off cells come back beside the tier-on grid, same shape and same split
date, with their own `k̂` per band, at the run's own per-trade size cap —
and, with the size-cap sweep below, at every other cap too (a second, lazy
size-cap sweep over them, seeded from their own results). The dashboard's
filter bar shows them through its Tier floors select: set to off, each band
a tier binds at shows its tier-off "all" run at the `k` chosen — the trade
sections, the header's trade count, the `k̂` chart and the `k̂` cards all
switch to it, at every size cap (without the size-cap sweep, or if its
tier-floors-off half cannot be simulated, at the run's own cap only, and the
bar says any other was never simulated) — and the scenario explorer's own
Tier floors select follows it, switching to the tier-off cells at every `k`
and cap (with the tier floors off it refuses only a cap it holds no
tier-off data for, on its status line) —
while in the bar a band whose floor is
0.30 or more shows its one run under both settings, at every size cap. They have no flag of their own:
`--no-band-sweep` skips them with the grid. A tier-off result is the model's
own extrapolation below the tier thresholds — nothing about it reaches the
live bot, whose own tier floors are the saved live defaults' (off in the seed,
so on the seed values its band 0–0.5 cell here IS the live rule's entry rule;
`main.py --tier-floors` restores them for one live run).

Kalshi serves at most 5,000 hourly candles (~208 days) per candlestick
request and rejects a longer one with HTTP 400, so a ticker's price series —
requested from the later of `--start-date` and the market's own open — is
fetched in as many requests as its window needs and merged; a long window no
longer loses the markets that close late in it. (Until 2026-09-23 it did:
each window was one request opened at `--start-date`, so on the default
`--start-date 2024-01-01` every ticker closing more than ~207 days after the
start got no candles and could never enter.) One caveat: **Picking a
scenario changes nothing the live bot does by itself:** live trading reads its
own toggles — the tier floors and the spread band, `k` and the per-trade
cap, the category/tag filter, rebalancing, selling, "Skip if closing within"
and per-category k — from the saved live defaults
(`live_defaults.json`), and the ladder switch from `config.py`, never from a
backtest run, so applying a chosen scenario live is saving it as the live
defaults (with `./start_dashboard.sh` running, choose it on the Backtest
tab's filter bar, which the dashboard's Trading tab follows, then click
the Trading tab's Confirm and save), or, for one run, `main.py`'s matching flags (see
[Live trading toggles](#live-trading-toggles); leaving out Politics and Sports'
Hockey is `--exclude-category Politics --exclude-tag "Sports · Hockey"`,
which the filter bar's menus show as Politics ticked in the Exclude categories menu
and Sports · Hockey ticked in the Exclude tags menu). The scenario explorer itself is a backtest reporting feature:
`min_price_diff_for_gap()` layers the band's floor through its `spread_min`
keyword and drops the tiers only on an explicit `tier_floors=False`, and no
live module (`scanner.py`, `strategy.py`, `trader.py`, `main.py`) calls it,
a band helper or a toggle constant directly — the live spread rule reads
those toggles through one `config.LiveSettings` per run (see `CLAUDE.md`'s
`test_ast_live_path_reads_toggles_only_through_live_settings`; live sizing
and enrichment's affordability bound read `k` and the per-trade cap from
that same object, and with per-category k on, sizing reads each pair's `k`
from the table it holds and the bound the table's smallest `k`), and its
spread tests agree with the backtest's `_find_entry` on every spread
(`TestLiveBacktestSpreadParity`).

**`--no-cap-sweep` — the per-trade size-cap sweep (backtest only; live
sizing reads the saved live defaults' cap, through its run's `LiveSettings`,
unless `main.py --size-cap` overrides it for one run).** Every simulation above sizes a trade at most at the run's
own per-trade Kelly cap, `config.BUDGET_FRACTION` (a share of the checkpoint's
portfolio value, its cash plus every open trade at cost, and never more than
the cash left: 1.0, no cap, since the 2026-09-27 decision, 20% before it)
— the same per-pair cap live sizing applies, through the one
`config.pair_size_cap`. Each cap below is the cap for every pair the backtest
simulates (time-series pairs only), and "no cap" is no cap at all. The cap sweep is **on by default** and offers every other cap of
`backtester.SIZE_CAP_SWEEP` — 5% to 95% in 5% steps, plus "no cap" (full
Kelly; 100% is the same run, since Kelly's fraction never exceeds 1) — but it
simulates **nothing** during the run: the result carries a lazy
`backtester.CapSweep`, and each (band, `k`) cell is simulated at every cap
only when a report reads it, because keeping every band x `k` x cap x
population result would take gigabytes. Every cap at or above a result's
largest uncapped Kelly fraction (taken over every Monday a pair may be traded
on, not only the one it trades on) sizes its trades identically (each trade at
its Kelly fraction, whatever the cap), so those caps
share one simulation — the run's own result itself when its own cap is at or
above that fraction (always, at the shipped no-cap `BUDGET_FRACTION`), or else
the first larger cap's fresh simulation (a
result sized under a cap BELOW its own peak does not size as the larger caps
do). Over a walked book (see [Backtest](#backtest)) the cap also bounds how deep
the live code averages the book (so a higher cap can even give a smaller trade), so
each point also records `cap_free_from`, and only caps at or above the larger of that
and the peak share a simulation. The
dashboard is that report: its filter bar's Size cap select offers
every cap, so building the page reads — and simulates — every cell, which
adds to the dashboard phase's time and page size. The tier-floors-off runs
above get a size-cap sweep of their own, seeded from their own results and
read the same way (one never seeds the other's cells), so every tier x band x
`k` x cap scenario the page offers is a real simulation; reading every
tier-off cell of the test suite's golden fixture at every cap took about
15 s (7,134 cap results simulated, 10,650 shared; measured 2026-09-27,
under the one-open-trade-per-ladder rule). `--no-cap-sweep` returns no
cap sweep at all, and the dashboard then offers the run's own cap only (the
header says which). The grid lives in `backtester.py` rather than `config.py`
by the operator's instruction for this change.

#### Selling at a share of potential profit

**`--no-sell-sweep` — the dashboard's Sell and Min. days to maturity selects
(the simulation is backtest only; a live run sells at its own saved level by the same rule, see [Turn on live selling](#turn-on-live-selling)).** The filter bar's Sell
select offers "no selling" —
every position held until its markets pay out, as the run simulates it — and a
level from 80% to 100% in steps of 1% (`config.TAKE_PROFIT_LEVELS`; with the
Sell select on, a backtest refuses, before it fetches any market data, levels
that are not distinct shares above 0 and at most 1). At a level,
a position (a pair; in the simulator, with every trade that added to it, though
the dashboard's Sell runs never add) is sold whole at the
first weekly checkpoint (Monday 09:00 Pacific; the backtest sells only at its weekly checkpoints,
while live runs come every hour) where its **realized profit**
has stayed at or above that share of its **potential profit** for 3 days in a
row (`config.TAKE_PROFIT_HOLD_DAYS`):

- realized profit = what selling it then would return − what it cost: each
  market's contracts sold down a modeled bid ladder that starts at the bid of the
  side held (one minus the other side's ask, on an hourly candle that ended within
  the hour before the checkpoint), at the average price reached, less Kalshi's
  taker fee on that sale (with no depth snapshot, no volume data for the market
  at that check, or a bid below 1c or above 99c, the sale is that one bid, in
  any size) — a leg whose market has already paid out counts at its payout, with no
  fee — less the contracts' cost and the entry fees;
- potential profit = what it pays in a win (its contract pairs at $1 each) −
  what it cost.

**Days in a row.** The position is checked once a day, 24 hours apart, the
last check at the checkpoint where it is sold. That check reads the bids there,
as above; each earlier check reads the last quote of the 24 hours before it,
and walks a ladder built from the trading volume of those 24 hours (a leg whose
market has paid out by then counts at its payout). A level reached at the
checkpoint alone, a day below it, or a day with no quote holds the sale back to
a later checkpoint, so a price that jumps for a moment does not trigger a sale.
`TAKE_PROFIT_HOLD_DAYS` is a whole number from 1 (the checkpoint alone) to 7 (live selling reads the same setting, counting the days back from the run's own moment, and refuses any other value too);
with the Sell select on, a backtest refuses any other value before it fetches
any market data.

**A minimum of days before maturity.** The backtester can also hold back a
sale that comes too close to the end: `_simulate_at_discount(sell_at=…,
sell_min_days=N)` sells a position that has reached its level only while at
least N days remain before it **matures** — the day its last market stops
trading, i.e. the latest close date among its markets, counted in calendar
days from the checkpoint's date (the close dates are UTC on every Kalshi
timestamp, and the checkpoint's date is its UTC date). Nearer than that, the
position is not sold; since its days left only shrink, it is then held until
it pays out (unless, with `add_to_held` on in the simulator, an add-on brings in a
market that closes later). N is a whole number of at least 1 and needs a sell level;
without it (the default) there is no minimum. A minimum of 1 day is almost
the same as none: the two differ only when the position's last market closes
on the checkpoint's own UTC date or earlier. Every selling run records, for
each position it sells, the days it had left and its profit at each check
(`SweepPoint.sales`). The sell family carries every option of
`config.TAKE_PROFIT_MIN_DAYS` (1 to 7, 14 and 21 days), which a backtest
checks before it fetches any market data, and the dashboard offers them as
its **Min. days to maturity** select, right after Sell: "1 day" by default,
and shut while Sell says "no selling", since there is then no sale to hold
back. Its hover text gives the rule in full, and the summary line names the
minimum after the level ("… at 85% of its potential profit and at least 3
days before its last market closes").
One look-ahead to know about: the backtest's close date is the date a
settled market actually closed, so for an event decided early the backtest
sees maturity coming sooner than a live trader, reading the scheduled close,
would have.

**Sales come before purchases.** At each checkpoint the backtest first pays
out what settled, then makes its sales, then values the portfolio, and only
then buys — new pairs and add-ons to held pairs alike. So a sale's money is
there for that checkpoint's purchases, and every purchase there is sized on
the portfolio value after the sales.

A leg with no fresh bid at a checkpoint, or whose ladder at any of the checks
holds fewer contracts than the position, cannot be sold there, so its position
is held until the next one. A sold trade ends on the sale day at the sale's
value, and its cash is available from then. A position sold at a checkpoint is
not bought again or added to there; a time-series pair can be bought again on a
later Monday it qualifies on. The checkpoint's check and the sale use the same
value; the equity curve still values an open position at the ask, as before.
The simulator lets selling and adding to held pairs combine: with both on, a
position is sold whole, its add-ons included, and a position not sold may still
be added to. The dashboard's sell family never turns adding or trimming on,
though: its Sell select is set to "no selling" and shut while Rebalance is yes.

Like the size-cap sweep and the Rebalance family, the sell family simulates
nothing during the run.
`BacktestSweep.sell_sweep` (a `backtester.SellSweep`) holds the same entries,
and the dashboard reads every level and minimum of days of every scenario the
bar shows with Rebalance no (band, Tier floors
choice, `k` and size cap) after its walk, in worker processes (`--workers N`,
under "Worker processes" below). It simulates only the settings that differ
(`SellSweep.sold_grid`): a setting at which no position of a scenario's run
would have sold — its level never reached, or reached only nearer to maturity
than the minimum — is that run itself and shows the run's own data, and a
setting at least as strict as one already simulated, when every sale of that
run also meets it, is that run. Each new trade list is written as a file in
`backtest_dashboard_files/<build>/` beside the page, which the page loads when
that setting is chosen, so **keep the folder beside `backtest_dashboard.html`**:
copy or move the two together. Which file each setting shows is kept in the
page, one block per band and Tier floors setting (a band the tier floors never
bind at uses its tier-on block for both), which the page unpacks the first time
a level is chosen there. Each build deletes the folders of earlier builds once it
has replaced the page (never one another backtest is still writing). The
Scenario Explorer and the Interval Discount (k) section never follow either
select, the `k̂` figures do not depend on them, and the dashboard's Trading tab
follows the level and minimum shown as the live sell level and minimum of days
(or `off` for both under no selling). `--no-sell-sweep` skips the family and leaves
both selects disabled.

**Cost of the selects.** With 21 levels and 9 minimums the selects cover 189
settings per scenario, so the Sell part of a dashboard build — its time and
its folder of files — grows with the levels and minimums offered. Three
savings keep it below 189 simulations per scenario: settings no
position reaches, settings that repeat a run already simulated, and size caps
at or above a cell's sharing floor (its peak Kelly fraction, or over a walked
book its `cap_free_from` if larger) sharing one simulation. The build's closing
log line gives its real time, the simulations it ran, the ones it shared across
caps, the settings that repeated an earlier run, those that sold nothing, and
the files' total size. `--no-sell-sweep` skips all of it.

#### Worker processes

Most of a dashboard build is spent simulating three groups of menus: Rebalance
(with Min. price movement, "Rebalance until" and Wait after a trade), the other
"Skip if closing within" choices, and Sell. They are simulated in several
worker processes at once, one cell (a Tier floors setting, a spread band and a
`k`) at a time each, while the main process simulates the size caps. The page
and its files come out the same, byte for byte, whatever the number of workers.

`--workers N` sets the number, also with `--dashboard-only`. By default it is
the smallest of the CPU count less 2, 8, and how many 1 GB workers fit in the
memory left after 4 GB for the system and 3.5 GB for the backtest itself (8 on
a 12-core Mac with 16 GB); the log says which of them limited it. `--workers 1`
runs everything in the main process. The log names each finished cell, the time
so far and an estimate of what is left.

A worker that crashes costs nothing the first time: its cell runs again, alone,
at the end. A second crash costs only the menu it was working on and those
built from it, as a simulation that fails does. When no worker can be used, or
the code on disk changed since the run started, the main process does the rest,
but for any step that already ended a worker: that step would most likely end
the whole build, so the page goes without it, as it would for that one cell.

**Taking up a build that stopped.** Each finished cell is kept in
`backtest_dashboard_files/.kept-<run>-<code>/` until the page is written. If the
build stops (a crash, Ctrl-C, a restart of the Mac), run
`python3 -m kalshi_betting.backtest --dashboard-only`: it simulates only the
cells that were not finished, with the same T-bill rates, and ends in the same
page. The size caps, which the main process simulates, are done again. A folder
belongs to one saved run and one version of the code, so after a new full run,
or a change to any module, a build starts again. `--no-resume` starts again on
purpose, and `--workers 1` keeps nothing. The folder can hold many gigabytes; it
is deleted once the page is in place.

#### Rebalancing held pairs

**`--no-rebalance-sweep` — the dashboard's Rebalance and Min. price movement selects (backtest only; a live run adds to and trims held pairs by its own saved settings).** To rebalance a held pair is to bring it back to its Kelly size, the share of the portfolio value the Kelly rule gives it: at each day's check a pair with room below that size is topped up, and a pair that has grown past that size, or past the size cap, is sold down to it. The filter bar's Rebalance select offers "no" — a pair is bought once and held as it is, as the run simulates it — and "yes": the same scenario re-simulated with both steps on. Every simulation the family runs does both together. The simulator keeps adding (`add_to_held`) and trimming (`trim_to_kelly`) as two internal switches, so the tests of each step alone keep their figures, but no scenario turns one on without the other.

Like the cap sweep, the Rebalance family is **on by default** and simulates **nothing** during the run. The result carries one lazy `backtester.RebalanceSweep` (`BacktestSweep.rebalance_sweep`) over the run's band x `k` x size-cap grid (the run's own cap alone when the cap sweep is off), with the tier floors on and, over the bands a deadline-gap tier binds at, off. No eager run of the backtest rebalances, so each cell is simulated when the dashboard is built — the "all" population only, with no split-half or top-event checks — and ends its curves on the day the run's own curve for that cell ended. The run's figures, simulations and log lines are the same with the flag on or off, apart from the setting lines (`Rebalancing (backtest): …`) and one summary line. Reading every cell adds to the dashboard phase's time and page size; **a real 365-day page has not been measured with the family.**

A pair is topped up the way live sizing sizes an add-on: a pair with an open trade may trade again on a later day that passes every entry test (a later Monday, or a day between two Mondays: see below), with Kelly applied to the whole position, as a share of the portfolio value, the pair's open trades counted at market plus the fees paid for them.

**A rebalancing run checks held pairs every day.** A live run looks at the pairs the account holds at every scheduled run, so a run with the Rebalance family, or with per-category k's runs, gives every quote a checkpoint each day, at the entry checkpoint's time of day (09:00 Los Angeles), and its rebalancing simulations walk every day from the first candidate's to the last payout: each day, after that day's payouts, held pairs are checked for a trim and the portfolio is valued. New pairs are still bought on Mondays alone, and take-profit sales are still made on Mondays alone; a day between two Mondays on which a pair passes every entry test (the Kelly check at that day's quotes, and "Skip if closing within" on that day) may only add to that pair, or to a lone leg, already held, with every check an add-on has on a Monday, and a pair that passes on no Monday is never added to. The log's counts of stale and crossed quotes still count Mondays alone. A simulation that does not rebalance reads the same quotes on Mondays alone, where they hold what weekly quotes hold, so the run's own figures are those of a run without the family; `--no-rebalance-sweep` with `--no-category-k-sweep` keeps the weekly quotes. A daily walk visits seven times as many checkpoints as a weekly one, so the dashboard phase takes longer (not measured; an estimate made before the change put a real 365-day page at several times its weekly build time).

The size a pair may keep when it is sold down is worked out from that day's sale prices. The chance
the pair pays is the one a new trade of it would be sized with (for a
time-series pair, the only kind the backtest simulates, 1 − k × the mid spread
at that day's quotes). One contract pair's sale value is the best bid of each side held,
less the fee. Keeping a pair that could be sold for that value is the same bet
as buying it at that price, so Kelly's share for it is (chance − value) ÷
(1 − value), and the pair may keep the smaller of that share and the size cap,
as a share of the portfolio value. Anything above that is sold, the latest
purchase first, at the prices a modeled order book gives for that many
contracts; a thin book sells fewer. Because buying is sized on the asks and
selling on the bids, a pair between the two sizes is left alone.

A pair is trimmed only when the backtest holds exactly that pair (the same two
markets bought the same way round) and has a fresh bid on both sides of each
market still open. Once the earlier market of a time-series pair has paid out
$0, the later market still held (a lone leg) is trimmed the same way: the
paid-out market counts as its settlement price, so it adds nothing to a sale,
and only the open market's contracts are sold. Any other position with a
paid-out market (a time-series pair whose later market paid out first, or
one whose earlier side won) is left alone. Each added purchase
and each part sold is a trade of its own in the trade counts and tables. While
Rebalance is yes, the Sell select is set to "no selling" and shut (the two are
not simulated together). The dashboard's Trading tab follows the Rebalance
choice, with the Min. price movement shown beside it, as the live defaults'
`rebalance` and `min_price_move` (from a page without the Rebalance view the
bar passes neither, and the Trading tab's stay). The Scenario Explorer, the Interval
Discount (k) section and the k̂ figures do not follow the choice. A live run
trims by the same rule, lone legs included, when its saved `rebalance` is on,
but never a same-title pair (two identically worded markets are no pair
`scanner.held_pair_kind()` reads): see [Trimming a held pair to its Kelly
size](#how-it-profits) under How It Profits, and [Turn on live
rebalancing](#turn-on-live-rebalancing).

A pair is also added to or trimmed only when at least 7 calendar days have
passed since the last trade on it: its purchase, an add-on, or an earlier trim
(`REBALANCE_MIN_DAYS_SINCE_TRADE` in `config.py`, the run's own wait; the test
is `config.rebalance_rested`, which reads the two dates and no schedule). Since
a rebalancing run checks every day, the wait decides on which day after a trade
a pair may next be rebalanced. The select's hover text names the number. Buying
a new pair never waits. A live run's add-ons and trims wait its saved
`rebalance_wait_days` ("Wait after a trade": 1, 2, 3 or 7 days), counted from
the last fill on any of the pair's markets in Kalshi's list of the account's
fills (a fill by hand counts), and need that list to reach back that far.

The simulator can also make an add-on or a trim wait for a price move
(`min_move` in `backtester._simulate_at_discount`, used together with adding to
or trimming held pairs). With a minimum set, a held pair is looked at for
trimming, and added to, only once its total price — the price of the side held
on each of its two markets, added — is at least that many dollars above or
below where it stood at the last trade on that pair: its purchase, an add-on,
or an earlier trim. A rise and a fall count alike. For a held market whose
partner has paid out (a lone leg), the price is that one market's. A trade
held back changes nothing at that run, but what a run goes on to buy can
differ, because the cash and the holding are not what they would have been.
Both prices are the asks the backtest already values an open pair at, read the
same way at both moments, so the gap between a market's bid and ask is never
taken for a move.

A backtest can also give a result for each minimum from 5c to 95c, in 5c steps
(`config.MIN_PRICE_MOVES`), for every scenario. Like the family itself,
nothing of it is simulated during the run: each is worked out only when a
report reads it. A minimum that would change nothing is not run again: if every
add-on and every trim a run made came after a move of at least that many
cents, up or down, the run with that minimum makes exactly the same trades, so
the earlier result is used under both names (`RebalanceSweep.move_grid`, whose
repeats are `SameMove`s). A scenario that neither adds nor trims is therefore
run once for all of them.

The filter bar's **Min. price movement** menu, right after Rebalance, picks the
minimum. Its options are "any" (no minimum: Rebalance as described above) and
every 5c step from "5c" to "95c" (10c is 10% of a $1 payout). The menu is open
only while Rebalance is yes; with it no the menu is shut and the page shows the
run without rebalancing. A minimum that changes nothing for a scenario shows the
same result as "any", or as the lower minimum it repeats. While Rebalance is
yes, at any minimum, Sell stays shut at "no selling", and the dashboard's
Trading tab follows the minimum shown ("any", or Rebalance no, proposes none). The
Scenario Explorer, the Interval Discount (k) section and the k̂ figures do not
follow the menu. `--no-move-sweep` skips these simulations and leaves the menu
shut, with a note saying so; Rebalance itself is still built.

The simulations run only while the dashboard is built, one per scenario and
size cap, sharing one simulation across the size caps that cannot change it.
A scenario in which nothing was added or trimmed shows the run without
rebalancing. `--no-rebalance-sweep` skips the family, and with it the minimums,
and leaves both selects disabled.

The family also carries each "Rebalance until" choice, 1 and 7 days before
maturity (`config.REBALANCE_MATURITY_DAYS`), at every minimum: a run that adds
to or trims a held position only while its later market closes at least that
many days away. A choice that would change nothing is not run again: if every
add-on and every trim a run made had at least that many days left (and passed
the minimum), the same result is used under both names
(`RebalanceSweep.maturity_grid`, whose repeats are `SameMaturity`s). The page
reads every one of them as it is built, which costs more wherever a position
rebalances in its last week. The filter bar's **Rebalance until** menu, right
after Min. price movement, picks one: "maturity" (no days limit: the run the
minimum shows), "1 day before" or "7 days before". Like Min. price movement it
is open only while Rebalance is yes, and a choice that changes nothing for a
scenario shows the same result as "maturity". The dashboard's Trading tab
follows the choice shown as `rebalance_min_days_to_maturity` ("maturity", or
Rebalance no, proposes no days limit), and when the saved live defaults have a
limit, a grey note after the Exclude menus says that "maturity" proposes
turning it off. The Scenario
Explorer, the Interval Discount (k) section and the k̂ figures do not follow
the menu. `--no-maturity-sweep` leaves the choices out and the menu shut;
`--no-rebalance-sweep` does too.

The family also carries every other wait after a trade a live run can be set
to (`config.REBALANCE_WAIT_DAYS_CHOICES`: 1, 2 and 3 days beside the run's own
7), at every "Rebalance until" choice and minimum. A wait that would change
nothing is not run again: if every add-on and every trim a run with a shorter
wait made came at least this many days after the last trade on its pair (and
passed the minimum and the days limit), the same result is used under both
names (`RebalanceSweep.wait_grid`, whose repeats are `SameWait`s). The filter
bar's **Wait after a trade** menu, right after Rebalance until, picks one, from
"1 day" to "7 days" (the run's own, selected when the page opens). Like the
two menus before it, it is open only while Rebalance is yes, and only on a page
that shows those two menus' choices; a wait that changes nothing for a
scenario shows the same result as the run's own. The dashboard's Trading tab
follows the wait shown as `rebalance_wait_days` (with Rebalance no it sends
none, and the Trading tab keeps its own, since a wait has no off), and when the
saved live defaults wait another number of days, a grey note says which wait
the Trading tab will propose. The Scenario Explorer, the Interval Discount (k)
section and the k̂ figures do not follow the menu. `--no-wait-sweep` leaves
the other waits out and the menu shut, with a note saying only the run's own
wait was simulated; `--no-rebalance-sweep` does too. A simulation of another
wait that fails is logged as a WARNING, and the menu then offers the run's own
wait alone.

**Feasibility pre-check (BS-11).** Before any network call, `_prepare_candidates()`
— the band- and `k`-independent preparation step `run_backtest()` and
`run_backtest_sweep()` both build on — first refuses, with an error, a
`config.SCHEDULED_RUN` that cannot serve as the entry checkpoint (its run time
falls on another date in UTC, or a clock change skips or repeats it, anywhere
from `--start-date` to ten years past today), then
checks whether the `[--start-date, today]` window contains at least one
entry checkpoint — a Monday, the run's weekday (the only day the replay ever
enters a trade). If not, it logs a warning and the run returns the same empty result the
zero-trade path already produces — instead of spending minutes fetching
millions of settled-market records into a cache that was always going to
produce zero trades.

`--max-horizon-days` only enters trades where the later-closing leg is within the
given number of days of the *simulated* entry checkpoint (each Monday evaluated
during the replay), not today's real date. Optional; omit for no limit.

The settled-market fetch is sharded into one slice per UTC day and fetched with
`SETTLED_FETCH_MAX_WORKERS` (default 8) parallel workers; each worker writes its
own completed slice to `backtest_cache/archive_days/` / `backtest_cache/live_days/`
and then releases it, so the day slices cost no memory however many days the
run spans. The current (partial) UTC day, which is never saved as a slice, is
filtered as it arrives and written to a private temporary file that disappears
with the run; when an [hourly data pull](#hourly-data-pull) saved the day so far, only what settled
since is downloaded, and the list is the same as without that file. The market records are never assembled in memory either: once
every slice is present, the slices are streamed off disk twice (once to count
the markets and collect the event tickers whose titles are resolved, once to
write every market into the assembled `settled_markets_*.jsonl.gz` cache), and
the backtester then streams that file on each of its own walks. The first walk
also counts every record that settled in the window and how many of them the
backtester's eligibility prefilter rejected, so the log reads "N eligible
markets of M records settled ..." instead of calling the survivors settled
markets; those counts are stored in the assembled cache, repeated when a later
run is served from it, and quoted on the backtester's own "Markets to analyze"
line, whose prefilter re-check then reports the zero it finds as expected
rather than as "skipping 0". What still
grows with the run is much smaller, because it holds strings rather than whole
records: the set of market tickers each of those two walks keeps to drop
duplicates, and the event tickers and titles being resolved. Two record lists
also remain: a sequential fallback's whole result if the sharded fetch ever
falls back to one, and a legacy `settled_markets_*.json` cache, which is read
whole when it is served. An interrupted fetch resumes at day granularity, and `--no-cache`
reuses the day slices (they cannot go stale — see CLAUDE.md), so a refresh only
fetches the current day plus any days not yet on disk. If a day slice disappears or is damaged while it is being streamed, the
run stops with an error naming the day rather than continuing with a short
corpus; re-running refetches that day.

**Long-lived markets: every created-day is read.** Some markets are created
long before `--start-date` and settle inside the window ("Will GTA 6 be released
by Dec 31, 2025?", created 2023-11). The archive is ordered by creation time and
cannot be filtered by time, so the fetch reads one archive day slice per
created-day from `ARCHIVE_FIRST_CREATED_DATE` (2021-06-01, a month before the
archive's first market) up to the cutoff, and keeps the markets that settled in
the window. The days before a 2025-10-01 start are small — about 3,000 pages,
58 MB of slices, fetched in under 3 minutes on 2026-10-01 — and are reused
from disk like every archive slice until the cutoff moves. Each run also asks the archive once
whether it holds a market created before that first day, and logs a WARNING if
it does. A one-page-at-a-time walk below `--start-date` did this before
2026-10-01; it stopped after 50 pages in a row with nothing in the window and
missed long-dated markets, so assembled `settled_markets_*` caches built before
then can lack them: run the backtest once with `--no-cache` to rebuild them (the
rebuild is written in the streamed `.jsonl.gz` format and, once it is written,
deletes the old `.json` of the same name). The sequential fallback, used only
when cursor synthesis fails, still stops after `ARCHIVE_MAX_BARREN_PAGES` (50)
empty pages.

**Prefilter tag bump (P5): delete the old assembled caches by hand.** P5's
eligibility prefilter dropped a market that opened at or after
every Monday-09:00-UTC checkpoint it could be entered at (the checkpoint
before the v3 change below) — those dated from
`--start-date` to the day before its close. It used to compare the opening
DATE, so it kept markets opened later on a checkpoint Monday, which that
Monday's checkpoint can never enter: 30% of the 2026-09-17 window's cache, 59%
of the 2026-07-13 one. For the same settled records, trades and returns are
unchanged and only the eligible-market counts shrink; a re-assembled corpus can
still differ from an old one, as any two assemblies made at different times do
(see the prefilter gotcha in `CLAUDE.md`). Because the predicate names the
assembled cache, its tag moved from `monday-eligibility-v1` to
`monday-checkpoint-v2`, so every
`backtest_cache/settled_markets_*_monday-eligibility-v1.*` file is never read
again and is not deleted by any rebuild (a rebuild only replaces a legacy file
of its own name). None of them held a usable result: the three that start
before the archive cutoff (2026-05-01, 05-28, 07-13) were assembled on
2026-08-03, before the subtitle fix, so they group strike-blind; the one for
2026-08-29 is empty and more than a day old, which the cache lookup of that
day treated as a miss; and the other four start after the cutoff, so they were
0-trade by construction (until 2026-10-02 the backtest had no candles for a
market settled after the cutoff). Take any before/after baseline you want from them with
a checkout from before this change, then delete them. The next run of each
start date re-assembles its corpus from the day slices, which are unaffected.
For a window that starts after the cutoff that is one extra assembly, plus any
live day not on disk (the 7-day 2026-09-17 window: 2,382 s fresh against
1,040 s from its cache). For one that starts before it, it is close to a full fetch: on
2026-09-24 none of the archive day slices such a window needs was valid under
the current cutoff, and 35 of its 61 past live days were not on disk. That is
the rebuild the strike-blind caches needed anyway. It is not a complete fix
for them, though: the live slices for 2026-07-25..08-02, 08-29 and 08-30 were
also written before the subtitle fix and are reused unless you delete them
(see the subtitle-drift gotcha in `CLAUDE.md`).

**Prefilter tag bump (v3): the backtest enters at Monday 09:00 Los Angeles time.** The
backtest used to enter every trade at Monday 09:00 UTC; it now enters at
`config.SCHEDULED_RUN`'s instant — Monday 09:00 America/Los_Angeles, 16:00 UTC
under daylight time and 17:00 UTC under standard time — which was the weekly
scheduler's run time until 2026-11-10. The scheduler runs every hour
from 01:00 to 23:00 Pacific (`config.SCHEDULER_RUN_TIMES`), and the backtest still enters
once a week, at `config.SCHEDULED_RUN`. Two replays of the 365-day window on 2026-09-27 (band
0–0.5, tier floors off, k 0.80, cap 0.20) put the difference at roughly +78.4%
at 09:00 UTC against +26.3% at 09:00 Los Angeles. Measured exactly the same day
over one corpus assembled under the new prefilter, that cell went from +58.9%
(09:00 UTC) to +1.9% (09:00 Los Angeles), the primary cell from +116.4% to
+136.3%, and the pooled empirical k̂ (then measured on the YES-ask gap) from
0.891 to 0.958 (see the entry-checkpoint gotcha in `CLAUDE.md`). No backtest
result or dashboard from before this change is
comparable with one after it. The
eligibility prefilter now keeps a market only if it opened before the start of
some reachable checkpoint's candle hour, and the assembled cache is keyed by
the prefilter's version and the schedule together
(`checkpoint-v3-mon0900-America-Los_Angeles`), so editing `config.SCHEDULED_RUN`
re-keys it by itself. The backtest log names the checkpoint and the UTC times
it fell at over the window (`Entry checkpoint (backtest): Monday 09:00
America/Los_Angeles ...: 16:00/17:00 UTC in this window`), and the dashboard
header names it too. Two v2 caches are orphaned:
`backtest_cache/settled_markets_2025-09-24_monday-checkpoint-v2.jsonl.gz`
(841,311,284 bytes) and `settled_markets_2026-09-17_monday-checkpoint-v2.jsonl.gz`
(511,174,809 bytes). Other checkouts still on the v2 tag read them, so delete
them by hand only once none does. The new prefilter keeps everything v2 kept
and more (markets opened on a Monday between 09:00 UTC and the run), so the
next run of each start date re-assembles its corpus from the day slices, which
are unaffected, and fetches candles for the newly eligible markets.

Candlesticks are then fetched with `CANDLESTICK_FETCH_MAX_WORKERS` (default 8)
parallel workers, one independent request per ticker. Cache files are keyed per
ticker, so workers never contend for a path and any ticker already on disk is
skipped. Fetched sequentially this step ran at roughly 4.3 tickers/sec, which made
it the single largest cost of a backtest.

A ticker that settled after the archive cutoff is asked of Kalshi's live
candlestick endpoint first (see "Every window runs through today" above); the
log's `N of M tickers returned no candles` line counts the tickers neither
endpoint had candles for.

### Depth snapshot (for the backtest)

```bash
python3 -m kalshi_betting.depth_model snapshot [--markets N]
```

Saves live order books for the backtest's depth model, a table of how many contracts typically rest near the best bid. It sends read-only requests and places no orders. It samples about 2,000 open markets (`--markets N` for another number) and saves them under `backtest_cache/depth_snapshots/`, then logs how many ladders each cell of the table holds. The model is fitted to every saved snapshot, so more snapshots, especially ones taken near Monday 09:00 PT, make the table better. It reads with your production credentials. A backtest fits every saved snapshot before its fetch; with none usable it fills every trade at the top of the book (see [Backtest](#backtest)).

### Market details: capture closes and check the side data

```bash
python3 -m kalshi_betting.market_details capture-closes
python3 -m kalshi_betting.market_details check
```

Both are read-only and place no orders. `capture-closes` saves every open market's ticker, series and live close time under `backtest_cache/scheduled_closes/` (a few MB), so a later backtest can learn which field gives the close a live run sees (a series' rule is kept only when it reproduces every one of at least 20 distinct markets captured, from at least 2 events, and is applied only to a market whose latest-minus-expected expiration gap is one the rule saw); run it weekly. `check` audits the backtest's side caches (each market's details and trades) and the full hourly candle cache: a market's candle volumes, its trades and its own total volume should agree, each candle's open, high, low and close should be in order, and trade prices, settlement values and timing fields should be sound. It prints the counts and a few examples of each failing check, and exits 1 on any failure. A backtest fetches and checks the side data for its pair markets itself and logs one `Integrity check ... failing` line per check (see [Backtest](#backtest)).

### Data page

```bash
python3 -m kalshi_betting.eda [--workers N]
```

Rebuilds `eda_dashboard.html` (in the repo root, gitignored; the live dashboard's Data tab) from `backtest_cache/` without a backtest, and prints its path. Every backtest, and every `--dashboard-only` rebuild, also rebuilds it at its end, after the backtest page, with that run's k figures (`--no-eda` skips that; a failure there is one WARNING and changes neither the run's exit code nor the backtest page). The first build, or one after many new day files, reads each cached day file once and can take several minutes (about 10 on a full cache); later builds take seconds, and the log says how many files it is reading and how far it has got. If the worker processes have not finished after `config.EDA_BUILD_DEADLINE_SECONDS` (an hour) they are stopped and the files left are read by the next build. A worker spawned from a backtest also imports the backtest's own modules (pandas, plotly and the rest), about 145 MiB each, and a backtest starts at most 4 of them (`config.EDA_MAX_WORKERS`, and never more than its `--workers` count). The page describes everything the cache holds: an inventory of the cache folder; the market universe (markets settled per week by Kalshi category, share settled Yes, lifetimes, settlement lag, tick regimes and shards, with a Non-combo / Combo / All switch, Non-combo by default); price calibration (how a market's price 1 h, 24 h and 7 d before close compares with how it settled, by Yes ask or midpoint, with a Brier score by category; a price counts only where the Yes ask and Yes bid were at most 10c apart, a missing bid counting as 0, so one-sided quotes are left out); the deadline wording census, ladders per month and the k view (mid spread against how often the event fell in between, and k̂ with its 95% interval by gap band and category); data quality (how many records lack a subtitle, an event title or an open time); and a Terms dictionary. The first build reads every day file in the cache, once, and saves a small summary of each under `backtest_cache/eda_days/`; later builds read only the day files that are new or changed. It makes no request to Kalshi, and shows the k figures the last backtest saved (or says none has). `--workers` (default: one less than this machine's CPU count, at most `config.EDA_MAX_WORKERS`) sets how many processes count day files. A step that fails is logged to `kalshi_eda.log` and named at the top of the page, which is still written. The page loads Plotly from the same pinned copy as the dashboard. Reporting only: nothing in trading, sizing or the backtest reads it.

### Pairs page

```bash
python3 -m kalshi_betting.backtest --pair-data-only
```

The Pairs page is `pair_data_page.html` (in the repo root, gitignored; the live dashboard's Pairs tab), a report on the pair database (`pair_data.sqlite`): who pays, the spreads, how prices moved, volume, categories and tags, over time, every column, and how the columns relate. It is built by `pair_page.build_pair_page()`, which opens the database read-only, works every total out in SQL, draws the charts with Plotly (from the same pinned copy as the dashboard) and writes the page. Every full backtest builds it after the backtest page and the Data page (and before the Models page), and so does every `--dashboard-only` rebuild (from the database as it is then); `--pair-data-only` builds it right after rebuilding the database and nothing else. A full run and a rebuild draw the forecast line on its "who pays by mid spread" chart (the bot's `1 − k × mid spread`) at the run's own k, and `--pair-data-only` at the backtest's default k. `--no-pair-page` skips it on every path; a page that cannot be built is one WARNING and changes neither the run's exit code nor the pages built before it. A first build on the real database takes seconds, not minutes: the page reads every total in SQL and one sample of about `config.PAIR_PAGE_SAMPLE_ROWS` (200,000) hourly rows for its distributions, boxes, columns table and correlations, and each section says how many rows it read. It has nine sections (Overview, Who pays, Spreads, Movement, Volume and open interest, Categories and tags, Over time, Columns and Correlations) and ends with the Terms dictionary, and its Overview lists how the database was built: the pairs left out and why, and how the pairs were found (the file of settled contracts they were looked for in, when it was put together, and how many contracts, groups and potential pairs there were). With no database the page says so, and a database that cannot be read gets one line saying why. Reporting only: nothing in trading, sizing or the backtest reads it, and the dashboard only serves the file. `docs/claude/known-gotchas/pair-data-and-models.md` has the detail.

### Models page

```bash
python3 -m kalshi_betting.backtest --dashboard-only
```

The Models page is `model_dashboard.html` (in the repo root, gitignored; the live dashboard's Models tab): the four trained models (logistic regression, random forest, XGBoost and a small neural network) and your saved live settings, tested month by month, side by side. It is built by `model_page.build_model_page()` from the model results the backtest keeps (`BacktestSweep.models`, see [Models](#models)) and the run's Treasury bill yields, and drawn with Plotly (from the same pinned copy as the dashboard). Every full backtest builds it last, after the backtest page, the Data page and the Pairs page, and so does every `--dashboard-only` rebuild (from the saved run's results, so a rebuild shows a page without training anything); `--pair-data-only` runs no backtest and builds none. `--no-model-page` skips it on every path; a page that cannot be built is one WARNING and changes neither the run's exit code nor the pages built before it. A run given `--no-models` has no results, and the page says so; a kind of model that was not trained is listed with its reason. The page has a From menu (the month a replay starts) and a Rows menu (every hour, or Monday checkpoints only), a table with a column for each model and for your saved settings (the forecast scores, then the money a replay of each made, every column from the same starting value), and five more sections: the hourly entry check, calibration, the input columns each model leaned on, by month, and plain notes on how to read the page. It ends with the Terms dictionary. Reporting only: nothing in trading, sizing or the backtest reads it, and the dashboard only serves the file. `docs/claude/known-gotchas/pair-data-and-models.md` has the detail.

### Models

```bash
python3 -m kalshi_betting.model_lab [--db PATH] [--out DIR]
python3 -m kalshi_betting.model_lab --show-pins
```

The first command trains four kinds of model (logistic regression, random forest, XGBoost and a small neural network) on the pair database already on disk (`pair_data.sqlite`, or `--db`), each forecasting from one hour's prices, volumes and other columns of the pair database the chance that a pair pays, and tests them month by month: each tested month's model learns only from pairs whose outcome was known before that month began, and is scored on that month's hours. It then builds a final model of each kind from every pair known by the last day of data. It makes no request to Kalshi and runs no backtest. It writes into `models/` in the repo root (or `--out`): each kind's final model file, `manifest.json` listing them, the kept forecasts (`predictions.sqlite`) and each tested month's models; a later run trains again only the months whose data or settings changed. Its lines go to the terminal and to `kalshi_model_lab.log`, and it ends by printing each kind's final model file, or why that kind has none, the files' paths, its time and its peak memory. It exits 0 when at least one kind has a final model and 1 when none has or the training failed. Every full backtest run trains the models the same way before its sweep (see [Backtest](#backtest)), so this command is for training them without a backtest. On the real pair database of 17 December 2026 (3,209 pairs) the first run took 503 seconds with at most 1,270 MiB of memory, and a second run with nothing new 65 seconds.

`--show-pins` trains nothing: for each kind it prints the newest final model file in `models/` that passes the model check (still the bytes the manifest lists, trained under the library versions installed now) as a ready `--model='…'` argument for `main.py`, or says why that kind has none. That argument trades real money in a production run without `--dry-run`. Only a live run in model mode reads a model file; the backtest reads their kept forecasts when it is handed a training run, which every full backtest run is, unless `--no-models`. `docs/claude/known-gotchas/pair-data-and-models.md` ("The models") has the detail.

### Scheduler daemon

```bash
python3 -m kalshi_betting.scheduler
```

The dashboard's **Scheduler** tab does the same from a button (Start scheduler, which places real orders), and lists each scheduled run with its date, time and trades. Only one scheduler runs on a machine at a time. It keeps running when the dashboard stops; the tab shows the `kill` command that stops it. Runs made by an older version have no row. The command takes no flag but `--log-file-only` (log to `kalshi_scheduler.log` only, with nothing on the console, which is how the Scheduler tab starts it): any other argument (a flag, or a stray word such as `dev`) prints the usage and stops with exit `2`, and `--help` prints the help and stops with exit `0`, both before it takes the scheduler lock or runs anything, so a mistyped `--dry-run` or `--mode dev`, which the daemon does not have, never starts a run.

Runs the production bot every day in a blocking loop, at `config.SCHEDULER_RUN_TIMES`' times — every hour on the hour from 01:00 to 23:00 Pacific — on the **host's clock**, each run spawned as a `python3 -m kalshi_betting.main --mode prod` subprocess and killed once it has run for `SCHEDULER_JOB_TIMEOUT_SECONDS` (14400 s, four hours of the computer's awake time: the count stops while the Mac sleeps, so on the wall clock a run can last longer; with combo markets read (`config.INCLUDE_MVE_MARKETS` on; it is off by default, and then a run reads its markets in about a minute), reading up to `SCANNER_MAX_PAGES` (20,000) pages of combo markets takes about 2 hours 30 minutes at the slowest pace measured, and the kill stops a run wherever it is, even mid-order). While the daemon waits for a run, it starts no other run, so a hung run holds up every run that comes due meanwhile until it ends or is killed; the hourly runs that came due then fire back to back at the next poll (about a minute later), the first starts a run for the latest run time and the rest start nothing. Several exit-`50` runs in a row mean the run holding the live-run lock was started by something else (the dashboard's Run tab, or by hand), not by the scheduler. Each run starts in its own session, so a Ctrl-C in the daemon's terminal, or closing that terminal, never reaches it. **Stopping the daemon** (Ctrl-C, `kill <pid>`, or closing its terminal) between runs stops it at once, with exit `0`. While a run is in progress the stop is held, never acted on mid-run: the daemon logs a WARNING naming the run's process id (do not stop that process by hand: it may be placing orders, and a run stopped between its two legs can leave one leg unhedged), lets the run finish, records it as usual, and then stops, with exit `0` (the time limit, four hours of the computer's awake time, still applies); a stop that comes while the scheduler is still checking whether a run is due stops the daemon before that run starts. A daemon started with `nohup` keeps running when its terminal closes. `kill -9` and `Ctrl-\` are not caught: they end the daemon at once, and a run in progress then carries on to its end unwatched, its record left with no finish time. The log also gives `crontab` lines if you prefer cron (cron fires on the host's clock too): they start the same production run at the same times, but without the daemon's checks (no host-clock check, no slot record, no catch-up run). A project or Python path holding a line break or a backslash gets no `crontab` lines, only a WARNING saying why: a line break would split the entry, and a backslash would undo the escape cron needs for a `%`.

**Run times and zone.** `config.SCHEDULER_RUN_TIMES` names the run times and their zone, America/Los_Angeles (the zone of `config.SCHEDULED_RUN`, the bot's own clock), where 07:00 is 14:00 UTC under daylight time and 15:00 UTC under standard time, and 21:00 is 04:00 or 05:00 UTC the next day. The shipped schedule is every hour on the hour from 01:00 to 23:00: the 00:00 hour is left out because Kalshi's nightly maintenance window is around 00:30 Pacific. A run that scans nothing is not retried (`SCHEDULER_BLIND_MAX_RETRIES` is 0): the next hourly run is the retry. The daemon still fires on the host's clock rather than converting: the `schedule` library's own zone support goes through `pytz`, whose America/Los_Angeles table has no daylight time after 2037, so from 2038 it would fire an hour late all summer. Instead, at startup the daemon checks that the host's clock places every run of the next 730 days at the schedule's own UTC instants. **Keep the host's time zone set to America/Los_Angeles.** On a host whose clock keeps different UTC offsets over those two years (a UTC host, or a zone without the same daylight-saving rules), the daemon logs CRITICAL, naming the first mismatched date and run (and, whatever the host, it logs one for the 02:00 run on the spring clock-change day, which the Pacific clock skips: that line is expected at every start); a zone with the same rules under another name (`US/Pacific`, `PST8PDT`) passes. The daemon also checks the runs of the day and the next day on every poll between runs (about once a minute), and again as each run comes due: while the host's clock places one of them at another moment than the schedule names (the host's time zone was changed while the daemon runs, say), every run is skipped, each with a CRITICAL line, and nothing is started or recorded; once the time zone is set back, runs go ahead from the next run time the host's clock did not pass while it was off (a run time it passed was skipped and comes due again the next day). The check compares the operating system's time-zone rules with the ones Python reads (in a conda environment, that environment's own `tzdata`); if they ever differ on a host already set to Pacific time, every run is skipped too, and the CRITICAL line names both so you can update the older one. To move the runs, edit `config.SCHEDULER_RUN_TIMES` (its times and zone form one value). The backtest does not follow these times: it enters trades once a week, at `config.SCHEDULED_RUN` (Monday 09:00 Los Angeles), so it does not replay the daemon's runs one for one. A time the zone skips at a clock change (02:00 on the spring-forward Sunday, which the shipped schedule includes) cannot fire at one UTC instant on any host, and the startup check logs that CRITICAL against the schedule, not the host.

Every scheduled run trades exactly the saved live defaults (`live_defaults.json` in the checkout the daemon runs from; see [Live trading toggles](#live-trading-toggles)). With none saved, or a saved file that cannot be used, each run exits `2` (`Job failed (exit 2)`) and its slot is spent, so the daemon logs an ERROR as soon as it starts while that is so, naming the fix: with none saved, the checkout they must be saved in and how to save them (run the save from that directory: `python3 -m` saves into the checkout whose root it is run from, and from any other directory into the checkout pip installed, so a save from another checkout, a worktree say, does not count; the defaults server's first log line names the file it saves to); with an unusable file, that it must be fixed, or deleted before new defaults are saved. Saved defaults in model mode are traded too: every scheduled run trades real money at the saved model's chances, and the daemon names the model on an INFO line at start; when the pinned model file cannot be used (`config.check_model_pin`), every run exits `2` before any request, so the daemon logs an ERROR at start naming the problem and its fix (train the models again, then save the defaults again with the new file, or turn model mode off), and the Scheduler tab offers no Start scheduler button over such defaults, and says why.

The daemon logs to its own `kalshi_scheduler.log` (and the console), deliberately separate from `kalshi_arb.log`, which the spawned run writes and rotates — a second process holding an open handle on a rotated file would keep writing into the renamed backup.

**Slot record and startup catch-up.** Each run claims its slot (the latest run time at or before its start) in `scheduler_state.json` (repo root) *before* spawning the subprocess and finalizes the record — `finished_at`, `exit_code` — on every exit path, including timeout and spawn failure. On startup, the daemon compares the most recent slot against that record: if the slot has **no** recorded attempt (daemon not running when it came around — never started, crashed, host rebooted, mid-deploy), it runs a catch-up job immediately rather than waiting for the next run time. If the Mac sleeps through a run time, `schedule` fires that job on waking; if it sleeps through several, their jobs all fire on waking but only the first trades, since an ordinary fire whose slot is already recorded spawns nothing. A restart a few minutes before a run time runs the catch-up for the previous slot and then, at the run time, the new slot's run; if the catch-up is still running at the run time, that run starts as soon as the catch-up ends, for the new slot (the jobs are registered before the catch-up). A slot whose recorded attempt merely *failed* is not retried; only a slot with no attempt at all triggers catch-up. A hand-edited or partially-written state file with a non-integer `retries` or `exit_code` degrades to an unknown, typed reading (`0` / `None`) with a WARNING. For `retries` that is a real crash fix: a string or `null` there used to raise `TypeError` out of the daemon at startup, before the run jobs were ever registered, silently stopping the bot from trading at all. For `exit_code` it is typing hygiene only — a non-integer value already compared unequal to `30` and so already left the slot unretried; it is now named in a WARNING instead of failing silently.

**Blind-run retry.** There is one exception to "a failed attempt satisfies the slot": a run that exits `30` (`EXIT_NO_TRADEABLE_SHARDS`) scanned **nothing at all** — every advertised exchange shard trading-inactive (a Kalshi maintenance window overlapping a run), or an ingest that came back empty for a cause `/exchange/status` could not name. The scheduler sees only the exit code, so its own WARNING/ERROR name both possibilities; the run's own `kalshi_arb.log` carries the line saying which one fired. Since the bot trades only at its scheduled runs, such a slot would otherwise cost that run while both logs reported success. With the shipped hourly schedule `SCHEDULER_BLIND_MAX_RETRIES` is 0, so `run_job` registers no retry and the next hourly run is the retry. With a cap above 0, `run_job` registers a one-shot retry `SCHEDULER_BLIND_RETRY_SECONDS` (3600s) later, at most `SCHEDULER_BLIND_MAX_RETRIES` times per slot, and the startup catch-up check re-runs a slot whose recorded attempt exited `30` while that cap is not used up. The attempt count is persisted as an optional `retries` key in `scheduler_state.json`; a state file written before this feature has no such key and counts as 0. Once the cap is reached the daemon logs an ERROR and gives up on that slot rather than retrying through a multi-day outage.

**One real-money run at a time.** A production run that sends orders — a scheduled run, one started by hand, or one started from the defaults server's pages, from any checkout or worktree — takes a machine-wide lock, `~/.kalshi_betting/live_run.lock` in your home folder, before it contacts Kalshi, and keeps it until it ends; every checkout and worktree shares it, since they all trade the same account. Two such runs at once would each size on the whole balance, could pick the same pair, and would confuse each other's reading of whether a leg filled. So a run that finds the lock taken waits up to 2 s and then stops without contacting Kalshi, with exit `50`. The operating system drops the lock however its holder ends (it finishes, crashes, is killed or the Mac restarts), so only a run that is still alive but hung, or a V2 probe waiting at one of its prompts, can hold it for long. When a scheduled run stops this way, the scheduler logs `Job did not trade (exit 50): another live trading run on this machine was in progress (process …, since …)` and counts that slot as done, with no retry an hour later, so that hour's sales and buys are left to the next scheduled run. When the holder is the V2 probe, the message names it (`the V2 probe --step …`) and says to finish it in its terminal, answering yes at its close or sale prompt, since stopping it there leaves 0.01 contracts open; the Trading page says the same. If that run started over four hours ago (`SCHEDULER_JOB_TIMEOUT_SECONDS`), or its start time is not recorded, the scheduler logs an ERROR instead: the run may be hung or stopped, no trade was made for that slot, and every scheduled run will stop the same way until it ends. A dry run (`--dry-run`, or `--mode dev`) sends no orders, so it neither takes the lock nor stops for it and never blocks a scheduled run. While another run holds the lock, the defaults server shows its Confirm and trade button disabled, naming that run (see [Trade from the browser](#trade-from-the-browser)). The V2 probe (`v2_probe`) takes the same lock for each step: it stops with exit 2 when a live run holds it, and while the probe holds it a scheduled run stops with exit `50` and skips that hour. Runs on another computer are not covered.

**Registration guard.** The `schedule` library reschedules a job only *after* its function **returns**, so an exception escaping a job leaves its next fire time in the past. The daemon's poll loop catches the exception and survives, but the job is still overdue — so it is re-entered on the very next 60-second poll tick, which would turn a scheduled production run into a once-a-minute one for as long as the fault lasts. Every job is therefore registered through `scheduler._guarded_job`, which catches at that boundary, logs the traceback once, and lets the library reschedule normally. On a healthy host nothing changes; on a fault the daemon abandons that slot and waits for the next scheduled fire. The blind retry additionally passes `on_error=schedule.CancelJob`, so a retry that *raises* still deregisters itself instead of becoming a recurring job that never advances the retry cap — which also means a raising retry **ends the retry chain for that slot**: the slot is then recoverable only by the startup catch-up check on a daemon restart, never while the daemon keeps polling. That is the deliberate trade: the alternative is a real production trading run every 60 seconds for as long as the fault lasts.

> ⚠️ **The first daemon start after this upgrade immediately runs a live production trade.** `scheduler_state.json` does not exist yet, so the startup check sees no record for the most recent slot and fires a real `--mode prod` run right away — not at the next run time. The same applies to **any** restart after a run time passed while the daemon was down, and to the first restart after the move from the old weekly Monday 09:00 run to runs every day: the state file then records an old Monday slot, so the latest run time's slot has no record. Save the live defaults first, in this checkout (see [Save the live defaults](#save-the-live-defaults-do-this-first-after-upgrading)): without them the catch-up run exits `2` and spends that slot, and so does every scheduled run after it. Start the daemon only when you are prepared for it to trade immediately; if you are not, run `python3 -m kalshi_betting.main --mode prod --dry-run` first to confirm what it would do. That pre-flight exits `0` on a normal exchange, `30` if it could not scan anything (halt, or an empty ingest) — a `30` from the pre-flight means the check itself saw nothing, not that the bot found no edge — and `2`, before scanning anything, while no usable live defaults are saved. The table below lists every exit code.

<a id="hourly-data-pull"></a>
**Hourly data pull (off).** After a live run that ends with exit code `0`, the scheduler can start a small separate program that saves the markets settled since it last ran, so a later backtest has less to download. It places no trades and sends Kalshi nothing but reads. Each pull saves the last three finished days that are not on disk yet, once they ended six hours ago, and brings the file of today's markets up to date; a backtest run from the same folder as the scheduler uses both without being told to (each checkout has its own `backtest_cache/`). It saves no price history.

It is off: `HOURLY_DATA_PULL_ENABLED` in `config.py`. To turn it on, set it to `True` in the checkout the scheduler runs from and restart the scheduler, which reads the setting when it starts. Restart it soon after a live run has finished: a scheduler that starts and finds no record of a run for the latest run time starts one at once, with real money (see "Slot record and startup catch-up" above). Change the setting, on or off, only when no backtest is running or waiting to be continued, because building a results page checks whether `config.py` changed: a running one may then have to finish without its worker processes, which is slower, and one that stopped partway starts over. The dashboard's servers need a restart too, since `./start_dashboard.sh` does not reopen a defaults server that was started before the package was edited. Each pull also reads the setting itself, so once it is off the next pull does nothing.

A pull cannot hold up trading. It starts after the live run is recorded, runs at a low priority, stops before its next request to Kalshi when another live run starts (a request already waiting for a reply can take about 20 seconds more), and stops itself after 10 minutes. When Kalshi's list for a day holds clearly fewer markets than were saved before, or a finished day comes back empty, the pull fails and what was saved stays. One that cannot start, fails or gets stuck is a WARNING in `kalshi_scheduler.log`, and changes nothing about the live run or the next one. Its own log is `kalshi_data_pull.log`. To run one by hand, whatever the setting says:

```bash
python3 -m kalshi_betting.data_pull --ignore-setting
```

**Process exit codes.** `main.py`'s exit code is the only signal the scheduler has for what happened inside a run:

| Code | Meaning |
|------|---------|
| `0`  | `EXIT_OK` — run completed (including a clean run that found no qualifying pairs) |
| `10` | `EXIT_SKIPPED_LOW_BALANCE` — run skipped because the portfolio value (cash on every shard plus Kalshi's value of the open positions, or the cash alone when that value is unread or refused) was below the $50 minimum; cash alone below it only logs a WARNING, and the run goes on |
| `20` | `EXIT_TRADES_NEED_ATTENTION` — at least one trade came back `rollback_failed` or `manual_review`, a sale was left unbalanced or of unknown outcome (`unbalanced`, `manual_review`), or a collateral transfer between exchange shards was accepted with no transfer ID or not seen to arrive in time (money may be on its way between shards); **a human must check the account and trade log** |
| `30` | `EXIT_NO_TRADEABLE_SHARDS` — **nothing was scanned**: either every advertised exchange shard reported `trading_active=false` (an exchange-wide halt or maintenance window), so ingest dropped every market, or ingest produced **zero markets** for a reason `/exchange/status` could not name (`fetch_shard_statuses` is fail-soft and returns `None` on any internal failure, so the all-halted test is unevaluable exactly when something went wrong). Deliberately distinct from `0`'s "scanned everything, found no edge" |
| `40` | `EXIT_TIME_SERIES_SKIPPED` — production only: the run could not tell which ladders the account already holds — a held market could not be identified, or the list of the account's positions was cut short or showed fewer contracts than Kalshi's value of the open positions needs — and **bought no pair**. `20` wins over it when a sale also needs a human. The scheduler logs it as an ERROR (pointing at the ERROR in `kalshi_arb.log` that says which) and counts the slot as done — a retry an hour later would most likely meet the same problem |
| `50` | `EXIT_RUN_IN_PROGRESS` — production without `--dry-run` only: another live trading run on this machine, or the V2 probe, held the live-run lock (`~/.kalshi_betting/live_run.lock`), so this run stopped after a 2 s wait, before building a client or contacting Kalshi, and sent nothing. Its WARNING names the run in the way (process, checkout and start time, and for the V2 probe its name and step). The scheduler counts the slot as done and does not retry it, leaving that hour's sales and buys to the next scheduled run: a WARNING naming that run, or an ERROR when it has held the lock for over `SCHEDULER_JOB_TIMEOUT_SECONDS` (four hours) or its start is not recorded — it may be hung, and every scheduled run stops the same way until it ends |
| `2`  | Usage error — argparse's code for an invalid flag, a `config.ORDER_API_VERSION` other than `"v2"`, or no live defaults saved, or a saved `live_defaults.json` that cannot be used, refused before logging is configured or any request is made. A scheduled run passes no toggle flag, so a `2` there means `config.ORDER_API_VERSION` is not `"v2"`, or no live defaults are saved or the saved file is refused: `kalshi_arb.log` records nothing, and the reason is on stderr, which the scheduler logs under `Job failed (exit 2)` (the scheduler also logs an ERROR at start while none are usable). Like `1`, it satisfies the slot |
| `1`  | Unhandled exception — the interpreter's default for a crash; not part of the contract above |

The constants live in `config.py` (`EXIT_OK` / `EXIT_SKIPPED_LOW_BALANCE` / `EXIT_TRADES_NEED_ATTENTION` / `EXIT_NO_TRADEABLE_SHARDS` / `EXIT_TIME_SERIES_SKIPPED` / `EXIT_RUN_IN_PROGRESS`) and the scheduler maps each to a distinct log level and message, so a low-balance skip or a manual-review run is never logged as "completed successfully". Exit `30` additionally means the slot was **not** satisfied: nothing was scanned, so the run must never count as that slot's scan — see the blind-run retry above.

---

## Testing

```bash
python3 -m pytest tests/ -v      # run the test suite
python3 -m ruff check kalshi_betting/   # lint check
```

Tests run fully offline against `unittest.mock.MagicMock` clients — no real Kalshi API calls. The defaults server's socket tests (`tests/test_defaults_server.py::TestOverASocket` and `::TestBusyPortOverASocket`, which points the server's port at a listener of its own and never asks the real port anything) bind a loopback port and skip where a sandbox refuses that; CI binds. One of them starts a tiny Python child through the real `subprocess.Popen` in place of `main.py` (a dry run's round trip); every other test that starts a run hands the server a stand-in that starts nothing, and no test starts `main.py`. Its page-script tests (`::TestConfirmScript`, `::TestBarScript` and `::TestNotifyScript`) run the trading page's scripts under node or macOS's `jsc`, and skip when neither is present. `tests/test_launcher.py` runs `start_dashboard.sh` with a stand-in for Python that records each call and starts neither server (each server it plays either exits, or keeps running and, like the real ones, stops cleanly on Ctrl-C), checking the flags it refuses before starting anything, which arguments each server gets, the warnings when the live dashboard stops early or late, the exit code, that Ctrl-C, SIGTERM or SIGHUP to the script or its process group, or a failing defaults server, stops both servers, and that a server that has already ended is never signalled (and runs the script's own import check once under the real Python, which imports the live bot and the live dashboard and starts nothing); it skips where there is no bash. The Live trading tab's tests (`tests/test_live_portfolio.py`, `tests/test_live_dashboard.py`) read stand-ins for Kalshi's replies, never the network; the live dashboard's socket tests skip where a sandbox refuses binding a port, and its page-script tests run under node or `jsc` and skip when neither is present. `.github/workflows/ci.yml` runs both commands on every push to `main` and on EVERY pull request, whatever its base branch — the `pull_request:` trigger carries no branch filter. Both must pass before merging.

---

## Sandbox Note

The Kalshi sandbox endpoint (`https://demo-api.kalshi.co`) requires a **completely separate account** registered at [demo.kalshi.co](https://demo.kalshi.co). Your production API key will return `401 Unauthorized` on the sandbox endpoint — this is intentional by Kalshi.

To use dev mode with real sandbox authentication, register a sandbox account, generate its API key, and add it as `"dev_api_key"` in `secrets.json`. Without a sandbox key, dev mode still fetches real sandbox market data (for scanning) but skips the held-positions and balance checks that require authentication.
