# What this bot is

What the bot trades, which pairs qualify and what it leaves alone. **Before you change trading, fee, sizing or order-submission code, read [what-not-to-do.md](what-not-to-do.md) in full**, and the notes that the index in `CLAUDE.md` names for the code you are changing.

## In this file

- [What a run does](#what-a-run-does)
- [Time-series pairs](#time-series-pairs)
- [Which pairs qualify](#which-pairs-qualify)
- [Same-title pairs, which the bot no longer trades](#same-title-pairs-which-the-bot-no-longer-trades)
- [Combo (MVE) markets](#combo-mve-markets)

## What a run does

This is a production bot that trades real money on Kalshi through signed REST API requests. "Kalshi Arbitrage Bot" is only its product name: the time-series pairs it trades are a directional bet, not an arbitrage.

- **Buys:** it finds time-series pairs, sizes each with the Kelly criterion, and sends fill-or-kill orders one leg at a time, because Kalshi has no batch order endpoint. If the second leg does not fill, it unwinds the first.
- **Sells first:** with a sell level saved (`LiveSettings.sell_at`), a production run sells the held positions that have reached it before it buys anything. It uses the backtest's take-profit rule. See [selling-and-rebalancing.md](key-patterns/selling-and-rebalancing.md).
- **Rebalances:** with `LiveSettings.rebalance` on, the same step also sells the part of a held time-series pair that has outgrown its Kelly share. It does the same for a lone leg whose earlier market paid out $0. The run may then add to the pairs the account holds (DR-77). See [ladders-and-held-pairs.md](known-gotchas/ladders-and-held-pairs.md).
- **Backtest:** a separate pipeline replays the same strategy on the history of settled markets.

## Time-series pairs

A time-series pair is one question at two deadlines, such as "Will BTC exceed $80k by March?" and "... by June?".

- **Which market is which:** `market_a` is always the earlier contract and `market_b` the later. Two markets on two events are ordered by `close_time`. Two rungs of one event's deadline ladder are ordered by the deadlines their wording states, and carry that gap on `CandidatePair.stated_gap_days` (DR-73).
- **What it buys:** YES on the earlier contract at `pA`, and NO on the later one at `nB`, when the gap `pB − pA` between the two YES asks passes the run's rule (`config.time_series_spread_refusal`). The gap must be above zero, at or above the entry floor and at or below the ceiling. See [pair-finding.md](key-patterns/pair-finding.md).
- **What the gap means:** a later deadline can only add probability, so the gap is roughly the market's chance that the event first happens between the two deadlines. The bot bets that this chance is overstated.

The pair settles in exactly one of three ways:

| What happens | A | B | Result |
|---|---|---|---|
| The event happens by the earlier deadline | YES | YES | The YES on A pays $1 |
| It has not happened by the later deadline | NO | NO | The NO on B pays $1 |
| It happens between the two deadlines | NO | YES | Neither pays; the whole stake is lost |

- **The fourth case is impossible:** A=YES with B=NO cannot happen when both deadlines are cumulative. The backtest never pays such a pair. It leaves it out and counts it in a WARNING, which names three possible causes (DR-72): wording read as cumulative that is not, two events ordered on an early realized close, or a cache with no outcome labels.
- **It is a bet:** at market prices the expected value is zero less the trading costs. It profits only if the market systematically overstates the in-between chance.
- **The forecast:** the chance of profit is `1 − k × mid spread` (`config.time_series_profit_prob`, DR-78). The mid spread is the later market's midpoint less the earlier one's (`config.time_series_mid_spread`). The YES-ask gap also holds half the later book's width less half the earlier book's, which is a trading cost and not a view of the odds, so only the entry rule reads it.
- **What k is:** the share of the market's in-between chance that the bot believes. It is the operator's estimate, not a measured fact. `config.TIME_SERIES_INTERVAL_PROB_DISCOUNT` is 0.80, and a live run reads its own from the saved live defaults.
- **k also limits size:** Kelly's share of the portfolio value stays below `1 − k`, which is 20% at 0.80. The one exception is a table cell with a k of 0, where only the per-trade cap limits it. The seed's per-trade cap is 10%; `config.BUDGET_FRACTION`, the backtest's cap, is 1.0 (no cap).
- **Other sources of k:** per-category k (DR-81, [per-category-k.md](known-gotchas/per-category-k.md)), K by days ([pair-choice-and-k-by-days.md](known-gotchas/pair-choice-and-k-by-days.md)) and model mode (DR-82, [pair-data-and-models.md](known-gotchas/pair-data-and-models.md#model-mode-dr-82)). In model mode the model's chance replaces the forecast, and only the per-trade cap limits size.

## Which pairs qualify

The live finder (`scanner.find_time_series_pairs`) and the backtest (`backtester._extract_pairs`) share these rules. [time-series-pairing.md](known-gotchas/time-series-pairing.md) has each one in full, with its open limits.

- **Same question and same outcome (DR-01):** markets are grouped by `scanner.time_series_group_key`: event title and market title with dates removed, plus the outcome label. A daily price family lists dozens of strikes under one title, so without the label two different strikes would pair. The label is `subtitle`, read from the API's `yes_sub_title` when `subtitle` is missing.
- **Two cumulative deadlines (DR-67):** both markets' wording must state a "by \<date\>" deadline, and the two deadlines must differ (`scanner.deadline_profile`, `scanner.cumulative_deadline_pair`). Wording it cannot read is refused. The outcome label is read first, then the title, then the event title, and only the field that decides supplies the date (DR-69).
- **Not two events of one series:** two events of one series are refused when their wording is identical (DR-02, DR-54), because they are two instances of one recurring fixture and the deadline is not in the wording. They are also refused when their event titles match once dates are removed (SW-03): each week of "What will Trump say this week?" is its own window, not part of the next one.
- **What the series rule costs:** it refuses every cross-event pair inside one series, genuine ones included. That is a missed trade, never a wrong one. One question listed by two different series still pairs.
- **Rungs of one event (DR-73):** two markets of one event pair only as a deadline ladder: both cumulative, with two different stated dates. A set of options such as "Trump" and "Harris" never qualifies. `config.TIME_SERIES_SAME_EVENT_LADDERS` is `True`.
- **Stated days on two events (SW-09):** where both deadlines can be read as calendar days, the pair is refused if they are the same day, are more than 31 days apart, or run against the order of the closes. Where either cannot be read, the pair goes by its close times alone.
- **Prices and dates:** both YES asks must be from 1 to 99 cents, the two asks the bot pays must add up to less than $1, and the two deadlines must be at most 31 days apart (`config.MAX_DEADLINE_GAP_DAYS`).

The wording rule is a heuristic, so some gaps stay open:

- **Recurring windows on two series:** a weekly question that two different series list passes every rule above, though its windows do not nest.
- **Dates misread (DR-68):** some season ranges, numbers and names still read as dates. "by Decision", a way for a fight to end, no longer reads as "by Dec".

## Same-title pairs, which the bot no longer trades

A same-title pair is one question listed twice, by two different series. The bot does not look for, price, size, buy or backtest them, but the account may still hold some.

- **Every way in refuses them:** `scanner._enrich_pair`, `scanner.validate_pair_price`, `HeldPair.matches`, `strategy.compute_trade` and `strategy.select_portfolio` refuse any pair that is not time-series, with one log line and before any order. `scanner.leg_sides`, `scanner.leg_prices` and `trader._ordered_legs` raise `ValueError`. The backtest refuses such an entry too.
- **Held ones settle on their own:** rebalancing never trims one. `scanner.held_pair_kind` gives no kind to two identically worded markets. It also gives none to two held markets on two events that close within an hour of each other while a stated deadline cannot be read (DR-74), since those could be one same-title pair that Kalshi has reworded.
- **A sell level can still sell one:** `seller.plan_sales` never asks what kind a position is, so it can sell one whole.
- **Two rare add-ons:** the time-series finder can still add to a same-title holding in two cases, listed with the DR-77 limits in [ladders-and-held-pairs.md](known-gotchas/ladders-and-held-pairs.md).
- **The checks that went with them (DR-79):** the rule that both series share a category, tag and competition is gone. The one-series rule stays, because it protects time-series pairs.
- **Old records:** trade-log rows that name a same-title pair are still read. A saved `live_defaults.json` that holds the retired `same_title_size_cap` is refused, so every live run exits 2 until the file is fixed, or deleted and saved again. The retired `--same-title-size-cap` flag exits 2 as well.

## Combo (MVE) markets

- **Not read, live or in the backtest:** no code reads them. Reading them took 36 of a 37-minute live run, and none formed a pair, because their wording names no deadline.
- **What was measured (2026-11-10):** of about 7.1 million open combos, 6,457 had a YES ask from 1 to 99 cents. Every one of those was a parlay of sports games or races. The live finder returned the same 26 pairs with and without them.
- **Shard check:** the exchange shard labelled "Combos" (`config.COMBO_SHARD_DESCRIPTION`) yields no markets on purpose, so `scanner.unread_combo_shards` leaves it out of the coverage check, with one INFO line.
- **Backtest:** every market request leaves them out (`mve_filter="exclude"`), and the saved market list has `_nomve` in its name, so a list built with combos is not mistaken for it (DR-57).
- **If one were ever read:** two identically worded combos would never pair, because every `KXMVE*` series counts as one series (`config.MVE_SERIES_FAMILY_PREFIX`, DR-54/55). That rule stays, and so does the event title in the group key, so an option label such as "Trump" cannot pair across unrelated events.
- **To read them again:** the reader is in git history, at commit `8683fab`. [The combo listing](known-gotchas/kalshi-api-and-shards.md#the-combo-listing) says what it needs.
