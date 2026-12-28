# Ladders and held pairs: one open trade per ladder, and adding to what is held

The rules for how much of one question the account may hold: one open time-series trade per ladder (DR-76), and when a run may buy more of a pair it already holds (DR-77). Both decide where real money goes, and both are built so that a missing fact means buying nothing.

## In this file

- [Words used here](#words-used-here)
- [One open trade per ladder (DR-76)](#one-open-trade-per-ladder-dr-76)
- [How a held market's ladder is found](#how-a-held-markets-ladder-is-found)
- [When the ladder rule stops all buying (exit 40)](#when-the-ladder-rule-stops-all-buying-exit-40)
- [Where the finder and the selection refuse a ladder](#where-the-finder-and-the-selection-refuse-a-ladder)
- [Known limits of the ladder rule](#known-limits-of-the-ladder-rule)
- [The ladder rule in the backtest](#the-ladder-rule-in-the-backtest)
- [Adding to held pairs (DR-77)](#adding-to-held-pairs-dr-77)
- [What counts as a held pair or a lone leg](#what-counts-as-a-held-pair-or-a-lone-leg)
- [When a run adds to nothing](#when-a-run-adds-to-nothing)
- [Which held pairs may be added to](#which-held-pairs-may-be-added-to)
- [Sizing an add-on](#sizing-an-add-on)
- [The last check before an add-on is sent](#the-last-check-before-an-add-on-is-sent)
- [Unwinding when the account already held contracts](#unwinding-when-the-account-already-held-contracts)
- [Known limits of adding to held pairs](#known-limits-of-adding-to-held-pairs)
- [Add-ons in the backtest](#add-ons-in-the-backtest)
- [Check the first run that adds](#check-the-first-run-that-adds)

## Words used here

- **Ladder:** one question asked at several deadlines, such as "by March?", "by June?" and "by September?".
- **Ladder label:** what a market is matched on. A market has up to two labels, one for its event and one for its question with the dates removed. Two markets that share any label are on one ladder.
- **Exact pair:** two held markets on one ladder, on opposite sides, with exactly equal counts, and nothing else held there.
- **Lone leg:** one held market that is alone on its ladder. Usually its partner has paid out.
- **Add-on:** a purchase that buys more of an exact pair, or pairs a lone leg with a new market.
- **Stake:** what a held pair is worth at today's asks plus the fees paid for it.

## One open trade per ladder (DR-76)

**The account holds at most one open time-series trade per ladder.** While a trade is open, no other pair on either of its markets' ladders is bought, by a later run or by the same run. The one exception is an [add-on](#adding-to-held-pairs-dr-77) to that same trade.

**Why:** two trades on one ladder can lose together, because one event can decide both. Each trade is sized as if it stood alone, so stacking them multiplies what is at risk past the per-trade cap. In a week-by-week replay of the live rules without this one, 18 trades were opened while their question already had one open. Stacked trades on two ladders that lost together cost $3,990 of simulated money.

- **One definition of the labels:** `scanner.ladder_keys`, used live and in the backtest. `scanner.market_ladder_keys` and `scanner.pair_ladder_keys` read it for one market and for a pair. Do not write a second one.
- **The question label is compared loosely, but only for blocking.** It ignores letter case, "the", "a" and "an", quote marks and most punctuation. It keeps numbers, `$`, `%`, commas, hyphens and full stops, so two strikes ($80k and $90k) stay on two ladders. A loose match can only block more. It never lets two markets pair, since the finder groups on its own stricter key.
- **A blank label is ignored,** and an event label never matches a question label.
- **Two options of one multiple-choice event count as one ladder.** This is on purpose: they share the event.

## How a held market's ladder is found

`scanner.resolve_held_ladders` labels every market the account holds at the start of a run. `main._run_prod` calls it after the check for a run that scanned nothing.

- **Call it on the full market list, before held markets are dropped from it.** After that, the list no longer has them.
- **A held market missing from the list is looked up** on Kalshi by its ticker, then its event for the event title. Those reads are retried. The reply goes through the same parser as the market list, so its labels match its siblings'.
- **A label is never built without the event title.** Such a label would match no sibling, so the ladder would look free without a word. A failed title read is therefore a failed lookup.
- **One market that cannot be identified means "unknown" for all of them:** the function returns `None`. The causes are a failed read, a reply that is not an object or lacks the market or event, no event ticker, or a blank ticker.
- **It stops at the first failure,** because each further read could wait about 62 seconds for the same answer.
- **The check that a reply is an object is an ordinary failed read here.** It is not the guard used while money is moving (DR-05; see [which readers check for a reply that is not an object](kalshi-api-and-shards.md#which-readers-check-for-a-reply-that-is-not-an-object)). Do not spread that guard to other readers.

A production run that identifies every held market logs `Open ladder exposure: N held market(s) in E event(s), asking Q question(s) (…)`, even when N is zero. A run that could not identify one logs the ERROR of cause 1 below instead.

## When the ladder rule stops all buying (exit 40)

**If a run cannot tell which ladders the account holds, it buys no pair and adds to none.** `main._run_prod` sets `held_ladders` to `None`, never calls the finder, and ends with exit code 40 (`EXIT_TIME_SERIES_SKIPPED`). The code is 20 instead when a sale needs a person. There are four causes, each with its own ERROR line:

1. **A held market cannot be identified.** `Could not look up held market '…', so no time-series trade will be made this run (N held market(s) in all)`.
2. **The positions list was cut short,** at the start or when read back after sales (`held_listing["complete"]` is not `True`). A market the list leaves out would have a ladder nobody counted.
3. **Kalshi's value of the open positions is more than the listed contracts can be worth,** at $1 each (SW-08). The list must then be missing something. Failing this at the start or after the sales is enough, even if the other check passes.
4. **A market is held after the sales that was not held at the start.** `Held market '…' was not held when this run started, so its ladder is unknown and no time-series trade will be made this run`.

Causes 2 and 3 log `No time-series pair this run: <reason>, so the account may hold a market the list leaves out, and the run cannot tell which questions it already has a trade on`.

- **Set `held_ladders = None` for causes 2 and 3 after the sale block, never before it.** Reading the positions back after sales builds `held_ladders` again and would undo it.
- **After sales, a list cut short counts every market held before as still held.**
- **What the log ends with:** the closing line says `No qualifying pairs found (time-series: not searched this run, …)`. The finder's own count lines are missing from such a run.
- **The scheduler does not retry it.** The slot counts as done, and the next hourly run tries again. See [exit codes](../key-patterns/code-rules.md#exit-codes).
- **Causes 1 and 2, found at the start, also stop sales and trims:** `Not selling this run: …` and `Not trimming this run: …`.
- **A value refused at the start stops trims,** but sales at the saved sell level still go ahead. The $50 minimum is then applied to the cash alone, so such a run can end with exit 10 instead.

**A value refused for any other reason does not stop new pairs.** Examples are a count that cannot be read, or a sale not shown yet. The run sizes on the cash alone and adds to nothing. [The sizing page](../key-patterns/sizing.md#when-kalshis-value-of-the-positions-is-refused) lists the reasons.

**Open limit:** after sales, the value may lag, so the check allows for the contracts just sold. A market missing from the list whose value fits inside that allowance is not noticed, and its ladder counts as free.

## Where the finder and the selection refuse a ladder

**Hand `held_ladders` to both `scanner.find_time_series_pairs` and `strategy.select_portfolio`.** Both default to an empty set, so leaving the argument out refuses nothing and logs nothing. `tests/test_strategy.py::TestTimeSeriesKellyParity::test_ast_the_live_run_refuses_pairs_on_held_ladders` guards this. The rule has no setting: it is not part of `LiveSettings`.

### In the finder

- **It is the first check on each candidate,** before the wording, date, spread and cost checks and before the contest for the best pair of a question. Keep it first, so that a pair off every held ladder can still win the contest.
- **A held question blocks its whole group. A held event blocks only that event's markets.**
- **A refused candidate is counted on one line only:** `Time-series candidates refused because one of their markets is on a ladder we already hold (counted before every other check): N`. The other counts read lower as a result. The line is left out at zero.

### In the selection

- **Trades are taken best first, and each one claims the labels of both its markets,** a trade shrunk to the cash left included. A later trade on a claimed ladder is refused and keeps its cash. A trade too small for one contract pair claims nothing.
- **The ladder check comes after the ticker check and before any cash is spent.**
- **An add-on is let past only its own holding.** One on an exact pair is refused only by a ladder this run already picked. One on a lone leg is also refused by any held ladder other than the leg's own.
- **Any pair that is not a time-series pair is refused** with a WARNING and claims nothing.
- **The log line:** `Time-series trades skipped because the account already holds, or this run already picked, a trade on the same ladder: N`.

## Known limits of the ladder rule

- **Exposure ends when Kalshi stops listing the position,** which is assumed to happen when the market pays out. If a paid-out position stayed listed, its ladder would stay blocked. Once its market page returned "not found" too, every run would exit 40.
- **"Pair choice" at "Widest gap" picks one pair per question before Kelly is worked out.** If that pair fails Kelly or is refused in the selection, the question trades nothing, and no runner-up is tried: a missed trade, never a stacked one. At "Highest expected return" every tradeable pair of the question is kept. See [pair choice](pair-choice-and-k-by-days.md).
- **A trade dropped after the selection still used up its ladder for that run.** This covers a failed price check, a shard without funds, and an order that failed or was rolled back.
- **Two dry runs in a row do not see each other's trades,** because neither buys anything.
- **Holdings are read at the start of the run, and again only after sales.** A trade made by hand during a run is not seen, so the run can stack a second trade beside it.

Dev runs read no positions, so only the rule within one run applies there.

## The ladder rule in the backtest

The simulation (`backtester._simulate_at_discount`) applies the rule at every weekly checkpoint, with labels from the same function (`backtester._ladder_keys_dict` reads `scanner.ladder_keys`).

- **Each market holds its labels until it pays out:** the first checkpoint at or after that market's own settlement moment frees them (SW-21). A trade's two markets can free theirs on different days.
- **A pair refused on one Monday may trade on a later qualifying Monday.** A pair that has already traded is skipped before the ladder check, so its later Mondays are not counted as refusals.
- **The log line counts pair-Mondays, not pairs:** `Time-series pairs skipped on a Monday because we still held a trade on the same ladder (<run>): N`.
- **`SweepPoint.peak_kelly_fraction` must cover every Monday a pair may trade on,** before the outcome checks and without the size cap. `CapSweep` shares one simulation between all size caps at or above that peak (with a modeled order book, at or above the larger of that peak and `cap_free_from`). A peak read off fewer Mondays makes those shared results wrong with no error. `TestOpenLadderExposure::test_the_peak_covers_every_passing_monday_of_every_pair` in `tests/test_backtester.py` guards it.
- **A split-half check keeps a pair in one half only** (`backtester._split_halves`). A first-half pair loses its Mondays after the split, and is not listed again in the second half.

### Where the backtest differs from a live run

- **A missing event title merges ladders.** Many saved market records have none, so two identically worded markets of different events are one ladder in the backtest and two live.
- **A market with no event ticker, whose question is nothing but dates, has no label** and is never blocked.
- **Some pairs never hold a ladder in the backtest:** those with a void or missing result, with no settlement date, or whose results broke the rule that YES by the earlier deadline means YES by the later one. A live run would have bought them, so their ladder-mates trade more freely here.
- **The two can pick different deadlines on one ladder while live "Pair choice" is "Widest gap".** Live keeps one pair per question before Kelly. The backtest takes the best-ranked pair that passed Kelly and whose ladder is free. At "Highest expected return" both rank by `config.expected_monthly_return`, unless the backtest was run with `--rank-by win-profit`.
- **Ranking can look ahead on some records:** a market with no scheduled close is ranked on the close Kalshi recorded, which a live run could not have known (`backtester._maturity_close`).
- **A first-half pair that the full run could take only after the split trades in neither half,** which skews the split-half figures near the split date.

## Adding to held pairs (DR-77)

**With rebalancing on, a run may buy more of an exact pair it holds, or pair a lone leg with a new market.** Kelly sizes the whole holding, and the run buys only what is missing. Every other held market stays blocked, as under DR-76.

- **The setting is `LiveSettings.rebalance`,** which also turns on trimming ([selling and rebalancing](../key-patterns/selling-and-rebalancing.md)). `--rebalance` and `--no-rebalance` set it for one run. A saved file that leaves it out reads as off, because nobody confirmed a value for it.
- **With it off, a held market is never traded again,** and `scanner.held_pairs` is not called.
- **An add-on still needs every check a new pair needs:** wording, deadlines, spread, cost, price check, cash and what an unwind could buy back.
- **Dev runs add to nothing,** because they read no positions.

### The order of the steps in a run

`main._run_prod` works in this order, and each step can only take pairs away:

1. Check that the run [may add at all](#when-a-run-adds-to-nothing).
2. Find the holdings that qualify (`scanner.held_pairs`).
3. Drop those that close too soon, are at their cap, or are being sold or trimmed this run.
4. Drop those traded too recently or too close to maturity (`seller.plan_add_ons`).
5. Let the markets of what is left, and of nothing else, back into the list the finder reads.
6. Find, price, size and select them beside new pairs.

**Build `add_on_tickers` only from the final result of step 4.** Built any earlier, it would let the markets of a held-back pair back in. `test_ast_the_run_lets_back_in_only_the_pairs_it_hands_the_finder` in `tests/test_strategy.py` guards it. Markets sold this run stay out whatever else is true.

## What counts as a held pair or a lone leg

**A `HeldPair` is built only by `scanner.held_pairs`.** The finder and the selection let a held pair past the ladder rule only because this function has already proved that nothing else is held on its ladder.

- **An exact pair:** exactly two held markets on the ladder, on opposite sides, with exactly equal counts.
- **A lone leg:** exactly one held market on the ladder.
- **Both need readable numbers:** a count, a cost and fees for each market, with a cost of at least $0.0001 per contract.
- **Never added to:** three or more markets on one ladder, unequal counts, the same side twice, an unreadable number, or a market listed twice.
- **One held market with no known ladder means no add-on at all:** `Held pairs to add to: none (a held market's ladder is unknown)`.

**The stake (`HeldPair.stake_dollars`) is the contracts at today's ask of the side held, plus the fees already paid.** Where an ask is missing or not between $0 and $1, what the contracts cost stands in for it.

**Count the fees in the stake, always.** The portfolio value leaves them out. Without them, a pair already at its full share would be topped up by about one contract pair on every run, each paying a fee of its own. This is the owner's decision of 2026-09-30.

The log lists what qualified: `Held pair to add to: YES A / NO B, 30 contracts each, cost $18.90 (fees $0.90), worth $22.50 at today's prices`, or `Held market to add to (its partner has paid out): …`. A count follows: `Held pairs to add to: N (other held markets, never added to: M)`.

## When a run adds to nothing

Each of these logs `Not adding to held pairs this run: <reason>` as a WARNING:

| Reason | New pairs | Exit code by itself |
|---|---|---|
| The positions list was cut short | None | 40 |
| Kalshi's value is more than the listed contracts can be worth | None | 40 |
| A held market could not be looked up | None | 40 |
| Kalshi's value could not be read, or was refused for another reason | Still bought, on cash alone | 0 |

**Why the last one stops add-ons:** Kelly compares the stake with the portfolio value. With the positions missing from that value, the share would be wrong. It never applies to an account that holds nothing.

## Which held pairs may be added to

A held pair or lone leg that fails any of these is left as it is, and its markets stay blocked.

- **"Skip if closing within":** every held market must close far enough ahead (`config.closes_far_enough`). A close that cannot be read holds it back. A lone leg's new partner is tested later, as any new market is. The log says `Not adding to N held pair(s) and M lone leg(s) this run: …`.
- **Already at the size cap:** dropped before the finder (`Held pairs already at their size cap, not added to this run: N`). At "Widest gap" it would otherwise take its question's one place in the finder and then size to nothing.
- **Picked for a sale or a trim this run:** never added to in the same run (`Held pairs picked for sale this run, not added to: N`, and the same for a Kelly trim).
- **"Rebalance until":** the later market must close at least the set number of days from today (`config.days_left_reached`). It is tested before any fill or price is read, and by UTC date. A market missing from the list, or an unreadable close, holds the pair back.
- **The wait:** the set number of calendar days must have passed since the last fill (`config.rebalance_rested`), counted on the bot's Pacific clock. The setting is `rebalance_wait_days`. A fill made by hand on the website counts.
- **The minimum price move:** when one is set, the price must have moved that far, up or down, since the last fill (`config.price_move_reached`). A price then or now that cannot be read holds the pair back.
- **Model mode never adds to a lone leg,** because the model has no score for one.

### How the last fill is found

- **An unreadable fills list stops every add-on,** with one WARNING. With a wait set, so does an empty list, or one that does not reach back over the wait.
- **A held market with no fill listed** has rested only if the list's oldest fill is itself older than the wait. With a minimum price move set, it is held back instead, since there is no price to compare with. Kalshi's archive of older fills is read too when a price move needs it.
- **For a lone leg, a fill on any market of its ladder in the run's list counts.** Otherwise the bot could buy back a partner the user had just sold by hand.

The log shows each decision: `Add-on check: … -> may add` or `Not adding to …: <reason>`, then `Held pairs that may be added to this run: N of M`.

### What the finder matches

- **An exact pair is matched by both tickers. A lone leg is matched by its one ticker,** and only with a market the account does not hold.
- **Anything else that touches the markets let back in is refused,** and counted on the held-ladder line.
- **A lone leg's new market may be on no held ladder but the leg's own.** It may belong to another event, as long as nothing else is held there.
- **The sides are checked after the legs are put in order** (`HeldPair.matches`), because a ladder's stated deadlines can swap them. Buying the wrong side would close the holding instead of adding to it.
- **`scanner.pair_held` tests the type of `CandidatePair.held`,** never whether it is truthy.

The finder logs `Time-series pairs that add to a held pair: N`.

## Sizing an add-on

**The share left to buy is Kelly's share, up to the cap, less `stake ÷ portfolio value`** (`config.held_pair_fraction`). It is 0 for any figure that is not a finite number. The budget is that share of the portfolio value, and never more than the cash.

- **An add-on is never larger than a new pair would be.**
- **A pair that has gained value gets a smaller add-on, and one that has lost value a larger one,** because the stake is read at today's prices.
- **A pair that already holds its share is skipped:** `Not adding to held pair '…': it already holds its Kelly share (…)`. The same line gives other reasons: no size fits, no k, or no forecast.
- **Sized trades say so:** `Trade computed … | adds to N held`, and `(adds to N held)` in the pairs table.

## The last check before an add-on is sent

`trader._add_on_mismatch` runs after both starting positions are read and before the first order. **It refuses the pair unless the account still holds exactly what the add-on was planned on:**

- each held market is being bought on the side held;
- its position is exactly the held count (below zero for NO, above zero for YES);
- a lone leg's new market reads exactly 0.

A refused add-on logs `Not sending '…' …: it adds to a pair the account holds, but <reason>. Nothing was sent.` Its status is `failed` with the error `not sent: this does not match the held pair it adds to (…)`, and by itself it leaves the exit code at 0. It is never resized to fit. Any trade made outside the run since the positions were listed causes this, on purpose. A starting position that cannot be read stops the pair even earlier (SW-13, [a pair is never sent while a starting position is unknown](orders-and-v2.md#a-pair-is-never-sent-while-a-starting-position-is-unknown)).

## Unwinding when the account already held contracts

Kalshi keeps one net count per market, not separate purchases. Say the account holds 30 NO (a position of -30) and an add-on buys 10 more (-40). If the YES leg then fails, the unwind must buy back 10, to return to -30.

- **Size the unwind from this order's own count (`no_leg.count`), never from the position.** Sized from the position, it would close the older contracts too. The one follow-up unwind is for the rest that the first one's reply names, so the two together never close more than this order bought.
- **`reduce_only` is no safety net here.** On a market that was empty before, an unwind sent by mistake closes nothing. With older contracts there, it closes real ones. So the checks that this order's NO leg truly filled carry the whole weight, and none may be loosened. See [unwinding a half-filled pair](orders-and-v2.md#unwinding-a-half-filled-pair).
- **Alerts tell the user what to leave alone.** When a market held contracts before the pair, `trader._pre_pair_note` says how many, and `trader._restore_remedy` says to put the position back to that count and not to 0. The defaults server's warning banner says the same. Both apply to any such pair, not only add-ons. Keep them: closing the market to 0 would sell the older contracts. The CRITICAL for an add-on whose sending crashed names the held count too, and says to undo only what this pair added.

## Known limits of adding to held pairs

- **An unwind against a larger older position has not been seen live.** Watch the first add-on that rolls back.
- **A lone held market that was never part of a pair looks like a lone leg,** and can be added to. Examples are one bought by hand, or one left open by `rollback_failed`.
- **A lone leg can also be trimmed** when its partner paid out $0 and it has grown past its Kelly share, but never in model mode. See [selling and rebalancing](../key-patterns/selling-and-rebalancing.md).
- **A lone leg that has been added to is no longer lone.** The two counts differ, so it is not added to again until the new partner pays out.
- **A partner that has closed but not paid out is still listed as held.** The pair cannot trade, and its open market stays blocked until the payout.
- **A held same-title pair is not added to while its wording is identical,** since the finder never pairs identical wording. Two rare same-title holdings can still be added to:
  - an exact pair where Kalshi respelled one outcome label with a day that states no year, so the day cannot be read (a respelling that keeps the year is refused by SW-09);
  - a lone leg of a same-title pair whose question has dated siblings.
- **Trimming and adding use different tests.** `scanner.held_pair_kind` refuses to trim the first of those two when its markets close within one hour of each other, yet the finder may add to it. A held pair of two events that share a title (SW-03) can be trimmed and is never added to. See [held pairs that may be one question listed twice](time-series-pairing.md#held-pairs-that-may-be-one-question-listed-twice-dr-74-dr-79).
- **What Kalshi's cost field means is inferred, not documented:** `market_exposure_dollars` appears to leave out fees, to be positive for NO, and to fall when part of a position closes. A missing, negative or tiny value means no add-on.
- **The stake and the portfolio value use different prices:** today's asks for the pair, Kalshi's own valuation for the account. They need not agree.

## Add-ons in the backtest

`_simulate_at_discount(add_to_held=True)` does the same in a simulation, always together with trimming. The Rebalance family uses it. So do the per-category k runs, the model replays and the replay of the saved live settings, when they rebalance. Every other run has it off. See [the backtest's selling and rebalancing](backtest-selling-and-rebalancing.md).

- **It sizes through the live function,** `config.held_pair_fraction`, on the portfolio's value at that checkpoint, with the fees in the stake.
- **A Rebalance run walks every day.** Between Mondays it only adds and trims; new pairs are still bought on Mondays alone. A wait of 2 days or more therefore holds add-ons back. A wait of 1 day holds none back here, because the checks are a day apart. Live runs are hourly, so there it does.
- **It refuses the same cases as live:** another open trade on either market's ladder, an exact pair one of whose markets has paid out (the other is then a lone leg), "Rebalance until", the wait and the minimum price move. A model replay adds to no lone leg.
- **`CapSweep` with `add_to_held` must be built with no ready-made points** (`eager={}`), because no ordinary run adds to held pairs, and needs an end date for every cell. It raises `ValueError` otherwise.
- **The log counts each outcome:** `Trades that added to a held pair (…): N`, and lines starting `Adds skipped because …`.

## Check the first run that adds

Before saving rebalancing as on, do a dry run and read `kalshi_arb.log`. It is one step of the first-run order in [selling and rebalancing](../key-patterns/selling-and-rebalancing.md). With no saved live defaults, this command exits 2.

```bash
python3 -m kalshi_betting.main --mode prod --dry-run --rebalance
```

1. `Sizing on portfolio value $X = cash $Y + open positions $Z` shows a dollar figure for the open positions, and no WARNING says that Kalshi's value of them is not used.
2. Each held pair you expect has a `Held pair to add to` line. Its count, cost (the fees are included in it) and fees match the Kalshi website. Its worth is the count times today's ask of the side held, for both markets together.
3. Each of those pairs then has an `Add-on check: … -> may add` line, or a `Not adding to …: <reason>` line if it is held back. A pair at its cap, closing too soon, or picked for a sale or trim has neither: it is only counted, on a line of its own. `Held pairs that may be added to this run: N of M` follows.
4. If N is above zero, `Time-series pairs that add to a held pair` appears, and the pairs table marks each add-on that was sized `(adds to N held)`.

If a figure is wrong, or a pair is on none of these lines, leave rebalancing off.
