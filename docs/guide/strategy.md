# How It Profits

The strategy in full: what the bot buys, when it pays, how much it stakes, and how it adds to, sells and trims what it holds. This page is part of the guide; the [README](../../README.md) is the overview. A tag such as DR-78 names a finding recorded in the project notes: `grep -rln "DR-78" docs/claude` finds its file.

## In this file

- [What a time-series pair is](#what-a-time-series-pair-is)
- [The three ways a pair settles](#the-three-ways-a-pair-settles)
- [Which pairs qualify](#which-pairs-qualify)
- [The price gap a pair needs](#the-price-gap-a-pair-needs)
- [The chance of profit: k](#the-chance-of-profit-k)
- [Fees](#fees)
- [How much one trade stakes](#how-much-one-trade-stakes)
- [One open trade per ladder](#one-open-trade-per-ladder)
- [Adding to a held pair](#adding-to-a-held-pair)
- [Selling a held position](#selling-a-held-position)
- [Trimming a held pair](#trimming-a-held-pair)
- [Reading the outputs](#reading-the-outputs)

**The flowchart is out of date:** `kalshi_bot_flowchart.pdf` in the repo root shows an older version of the strategy. Go by this page.

## What a time-series pair is

A Kalshi market is a yes-or-no question. A YES contract pays $1 if the answer is yes, and a NO contract pays $1 if it is no. The other side pays nothing.

A time-series pair is one question asked at two deadlines, for example "Will BTC exceed $80k by March?" and "Will BTC exceed $80k by June?". The later deadline gives the event more time, so its YES normally costs more. The gap between the two YES prices is roughly the market's chance that the event first happens between the two deadlines.

The bot bets that this in-between chance is priced too high. When the gap passes [its rule](#the-price-gap-a-pair-needs), the bot buys **YES on the earlier market and NO on the later one**.

## The three ways a pair settles

| What happens | Earlier market | Later market | Result |
|---|---|---|---|
| The event happens by the earlier deadline | YES | YES | Win: the YES pays $1 |
| It has not happened by the later deadline | NO | NO | Win: the NO pays $1 |
| It happens between the two deadlines | NO | YES | Loss: neither contract pays |

A made-up example, for 100 contract pairs: YES at $0.30 and NO at $0.40 cost $70.00, and the fees are $3.15. A win returns $100.00, a profit of $26.85. A loss costs the whole $73.15.

**This is a bet, not an arbitrage.** At market prices its expected value is zero less the trading costs. It makes money only if the market really does overstate the in-between chance.

The fourth combination, YES on the earlier market and NO on the later one, cannot happen when both questions say "by" a date: a yes by March is also a yes by June.

## Which pairs qualify

Live runs and the backtest apply the same rules. The notes page [time-series pairing](../claude/known-gotchas/time-series-pairing.md) has the detail behind each one.

### Both questions say "by" a date

- **The rule:** the wording of both markets must state a deadline such as "by June 30" or "before July 1", and the two deadlines must differ. The bot reads the outcome label first, then the market title, then the event title. It refuses wording it cannot read.
- **Why:** a question about one day or one month ("above $180 **on** September 14") does not contain another. A yes on September 14 says nothing about September 18, so the bet would not hold together.
- **Its limit:** this is a check of words, so it can be fooled. One known case is a weekly question that two different series both list: each week is its own window, yet the pair passes.

### The same question and the same outcome

The two titles must match once dates are removed, and so must the outcome label, the short text that tells apart the choices under one title (a price level, or a candidate's name). Without the label, "above $80k" could be paired with "above $90k", which are two different questions.

### The stated days must agree

For two markets on two different events, the bot also reads the two deadlines as calendar days. It refuses the pair in three cases:

- Both name the same day, for example "by Jan 31, 2027" and "by January 31, 2027". That is one question listed twice.
- The days are more than 30 days apart, however close together the markets close.
- The order is wrong: the market that closes first states the later day, or both close at the same moment.

If either day cannot be read (a date with no year, a date in numbers only, or two texts of one market that name different days), the pair goes by its close times alone, and the log counts it. One question listed twice can still get through this way.

### Two events of one series

A series is a family of repeated events, such as the games of one league. Two events of one series are never paired when their wording is identical, or when their event titles match once dates are removed. They are two instances of a repeated question, not one question at two deadlines: each week of "What will Trump say this week?" is its own window.

The rule also refuses some genuine pairs. That is a missed trade, never a wrong one. The same question listed by two different series can still pair.

### Deadline ladders inside one event

Kalshi often lists one question's deadlines as separate markets inside a single event: "Will SpaceX launch another Starship before Sep 23, 2026?" and "... by Oct 16, 2026?". Such a set is a **ladder**, and any two of its rungs can form a pair. The bot orders them by the deadlines they state, because the markets of one event can all close at the same moment.

Ladders are where most of the bot's pairs come from. The switch is `TIME_SERIES_SAME_EVENT_LADDERS` in `config.py`, and it is on. For one backtest, `--same-event-ladders` or `--no-same-event-ladders` overrides it; that never changes a live run. Read the switch's comment in `config.py` before you change it: it records the measurements and the risk.

### Same-title pairs are no longer traded

The bot once also bought one question listed twice by two series. It no longer looks for, buys, sizes or backtests those pairs. Any the account still holds settle on their own:

- Rebalancing never trims one, but a saved sell level can still sell one whole.
- In two rare cases a new time-series pair can add to one: when Kalshi has reworded one of its two listings, or when one of its markets has paid out and the other asks a dated question.

## The price gap a pair needs

The gap is the later market's YES price less the earlier one's, both at the asking price.

| Setting | Seed value | What it does |
|---|---|---|
| Spread band | 0 to 0.5 | The gap must be above zero, and within the band |
| Tier floors | Off | When on, the gap must be at least 15 cents for deadlines up to 15 days apart, and 30 cents for 16 to 30 days |
| Longest time between deadlines | 30 days (fixed) | Pairs further apart are never considered |

The seed is the set of values the Trading tab starts from. A live run reads the two settings from your saved live defaults; see [Live trading toggles](live-trading.md#live-trading-toggles).

- **Why the tiers exist:** more days between the deadlines leave more room for the event to really happen in between, so a wider gap is needed before the bet makes sense.
- **Checked three times:** on the scanned prices, on the order book, and again just before the order is sent.
- **Dropped at once:** a pair is not bought when nobody is selling YES on the later market, or when either order book is crossed (its YES asking price is below its own YES bid).

## The chance of profit: k

The bot forecasts the chance that a pair pays as `1 − k × mid spread` (DR-78).

- **Mid spread:** the later market's midpoint less the earlier one's. A midpoint is halfway between a market's YES asking price and its YES bid. The gap rule above uses asking prices, but the forecast uses midpoints, because the space between bid and ask is a cost of trading and not a view of the odds.
- **k:** the share of the market's in-between chance that you believe. The seed value is 0.80: the bot believes 80% of it. At a k of 1 the bot takes the market at its word and never trades.
- **An estimate, not a fact:** you set k by hand. A backtest [measures it](#the-measured-k) on settled markets, but nothing changes your saved k for you.

For example, with a k of 0.80 and a mid spread of $0.31, the chance of profit is 1 − 0.80 × 0.31, or 75.2%.

Three settings give each pair its own chance instead. All are off until you save them on, and they are described under [Live trading toggles](live-trading.md#live-trading-toggles):

- **Per-category k (DR-81):** a k for each Kalshi category and range of mid spread. A pair whose category is unknown is not bought, added to or trimmed.
- **K by days:** a k for each range of days between the two deadlines. A pair whose days cannot be read, or are more than 30, is not bought, added to or trimmed.
- **Model mode:** a trained model's chance replaces the formula. A pair the model did not score is not bought, added to or trimmed. See [Turn on model trading](live-trading.md#turn-on-model-trading).

## Fees

Kalshi charges a fee on each side of the pair, rounded up to the next cent:

```text
fee in dollars = 0.07 × contracts × price × (1 − price)
```

For 100 contracts at $0.30 that is $1.47. Kalshi publishes a lower fee multiplier for some series, but the bot counts the full fee everywhere until real fills confirm a lower one.

A trade must still make a profit after both fees if it wins, at the prices the order book really offers for that many contracts.

## How much one trade stakes

The bot uses the Kelly criterion, a formula that turns the chance of profit and the possible win and loss into a share of the portfolio. The loss it counts includes the fees.

- **What the share is of:** the portfolio value, which is the cash plus Kalshi's value of the open positions. A trade can spend only the cash.
- **The limits:** a pair stakes at most the per-trade cap (10% in the seed), and less than `1 − k` of the portfolio value (20% at a k of 0.80). A backtest's own run has no per-trade cap, and the page's Size cap menu shows it at others. In model mode, and for a per-category k of 0, only the per-trade cap applies.
- **Wide order books:** a large space between bid and ask lowers the Kelly share. At zero or below, the pair is skipped.
- **Real depth:** the price is averaged only over the contracts this trade could buy, and price levels with no profit left after fees are ignored. The bot then looks for the largest number of contracts whose own price still justifies it.
- **A way out:** no trade is larger than its first leg could be bought back at a loss of at most 12 cents a contract (before fees), in case the second leg does not fill (DR-80).
- **Which pair goes first:** at the Pair choice "Widest gap", a run looks at the pairs that would make a profit if they win, keeps the one with the widest gap for each question, then buys in order of profit if the pair wins, per 30 days. At "Highest expected return" it ranks all of those pairs by expected return per 30 days. A backtest ranks by expected return unless you give `--rank-by`, so at "Widest gap" the two can pick different rungs of one ladder.
- **Not enough cash:** a trade that no longer fits the cash left is shrunk to the largest size that does. It is dropped only when not even one contract pair fits.
- **A small limit:** while sizing, the bot uses a fee that is not rounded up. A pair right on the edge, at a few contracts, can therefore have an expected loss of a few tenths of a cent. The check that a win makes a profit after the real fee keeps this small.

## One open trade per ladder

The bot holds at most one open time-series trade per ladder (DR-76). Two markets are on one ladder when they share an event, or ask the same question once dates and small wording differences are removed. Without this rule, two trades on one ladder could lose together to a single outcome.

- **How it works:** each run finds the ladders its positions are on and refuses any new pair that touches one, unless it [adds to a held pair](#adding-to-a-held-pair). It also takes at most one new trade per ladder in the same run.
- **When a ladder is free again:** once the account holds nothing on it.
- **When the bot cannot tell:** if a held market cannot be identified, or the list of positions looks incomplete, the run buys no pair at all. The log has an ERROR, and the run exits with code `40`; see [Scheduler daemon](scheduler.md#scheduler-daemon).
- **Dev runs** hold nothing, so only the limit within one run applies.
- **In the backtest:** the same rule applies as it steps through the weeks. It checks for entries once a week, on Monday at 09:00 Pacific time, so a paid-out ladder is free from the next such check. Scheduled live runs come every hour from 01:00 to 23:00 Pacific.

## Adding to a held pair

With the live setting `rebalance` on, a production run may buy more of a pair the account already holds. The same setting turns on [trimming](#trimming-a-held-pair). `config.py` and the seed have it on, but a saved file without the setting reads it as off.

**What it may add to.** Anything else stays blocked, like any held market:

- **An exact held pair:** two held markets alone on their ladder, one YES and one NO, in equal numbers, with both costs known. The run buys the same two markets on the same sides.
- **A lone leg:** one held market whose partner has paid out. The run buys more of it on the side held, together with a new market that is on no other held ladder. The log names it: `Held market to add to (its partner has paid out): …`. Model mode never adds to a lone leg.

**How much it adds.** Kelly sizes the whole position. What is held now, at today's prices plus the fees paid for it, and the new contracts with their fees may together reach the share a new pair would get. A pair that has gained value gets a smaller addition, and one that has lost value a larger one. A pair already at its limit is left out.

**When it waits:**

- **Rebalance until** (`rebalance_min_days_to_maturity`, 1 or 7 days, no limit by default): no addition while the later market closes sooner than this. The log reads `Not adding to …: its later market closes in 5 day(s), and rebalancing stops 7 day(s) before maturity`.
- **Wait after a trade** (`rebalance_wait_days`: 1, 2, 3 or 7 days, 7 by default): counted from the last fill on the pair's markets, including one you made by hand. For a lone leg, a fill on any listed market of its ladder counts too, so a partner you sold by hand is not bought straight back.
- **Minimum price movement** (`min_price_move`, off by default): the pair's price must have moved this far, up or down, since that fill.
- **Skip if closing within** (7 days in the seed): blocks additions as well as new pairs, but never a sale or a trim.

**When the bot cannot tell, it adds nothing.** That covers a list of positions that is cut short, a held market it cannot identify, and Kalshi's value of the open positions unread or refused. With a wait or a minimum price movement set, it also covers a list of the account's past trades that cannot be read and, for the wait, one that is empty or does not go back far enough. A WARNING says which. With a minimum price movement set, a pair whose price now or at its last fill cannot be read is also left alone. Just before the order, the bot checks again that the account holds exactly that pair, and sends nothing if it does not. If the order has to be unwound, only the new contracts are sold back.

Every addition is marked `adds to N held` in the log. To turn this on, follow [Turn on live rebalancing](live-trading.md#turn-on-live-rebalancing).

## Selling a held position

With a sell level saved (`sell_at`, off by default), a production run first sells each position that has stayed at or above that share of its potential profit, and only then looks for pairs to buy.

- **What it sells:** a whole exact held pair, or one held market whose partner has paid out in the last 32 days.
- **Never sold:** three or more held markets on one ladder, a pair with unequal counts, a single market with no partner or more than one possible partner, and anything whose cost or price cannot be read. The log says why.
- **Nothing sold at all:** if any held market cannot be identified, or the list of positions is cut short, the run sells nothing.
- **The two profits it compares:** realized profit is what selling now would bring in after fees, plus any partner's payout, less the cost. Potential profit is what the position pays if it wins, less the cost.
- **Three daily checks:** the position must pass at each of three checks a day apart. The check now reads the real order book for the full count. The two earlier ones read an hourly price record.
- **Near the end:** with `sell_min_days` set, a position with fewer days left before its last market stops trading is not sold.
- **How it sells:** one order per market, which can only reduce what is held. For a pair, the market with fewer buyers goes first, and then exactly as many contracts of the other, so what is left is still an even pair.
- **Afterwards:** the cash funds the same run's purchases. A market sold is not bought back in that run, and a position picked for sale is not added to, sold or not.
- **In a dry run:** no order is sent. The run says what it would sell and sizes its purchases as if the money had come in.

**When a sale goes wrong:** the log has a CRITICAL line and the run exits with code `20` when a sale cannot be accounted for, leaves a pair uneven, or turns out larger than the bot recorded. One gap remains: if Kalshi's list of positions is still behind after the bot's last re-read (7 seconds of pauses in all), a count that is too low stands without a warning.

The rule is close to the backtest's, with [a few differences](../claude/key-patterns/selling-and-rebalancing.md); see also [Selling at a share of potential profit](backtest.md#selling-at-a-share-of-potential-profit).

**Before you turn it on,** run this check and see it PASS, then follow [Turn on live selling](live-trading.md#turn-on-live-selling). It uses about one cent of real money:

```bash
python3 -m kalshi_betting.v2_probe --ticker <TICKER> --step yes-close
```

## Trimming a held pair

With `rebalance` on, a production run also sells the part of a held pair that has grown past the share Kelly lets it keep. This happens in the same step as the sales above, before anything is bought.

- **What it trims:** an exact held time-series pair, or a lone leg: the later market of a pair whose earlier market paid out $0. It never trims a same-title pair, any other single market, or a position picked for sale in the same run. Model mode never trims a lone leg. The earlier market is looked for as for a sale: it must have paid out in the last 32 days and be the only match, or the leg is not trimmed.
- **How much:** Kelly's share is worked out as for a new pair, at the pair's own chance of profit, but at the price the pair would fetch now. Whatever is above that share is sold. The portfolio value here counts the larger of Kalshi's value of the open positions and what they would fetch now, so a doubt always means selling less. It sells only to buyers within 20 cents of the best bid, so it never sells into a gap in the order book.
- **When it waits:** the same "Rebalance until", wait and minimum price movement as for [adding](#adding-to-a-held-pair). The log reads `Not trimming …` with the reason.
- **Checked again before the order:** nothing is sent unless the account still holds exactly what the plan was made on.
- **Afterwards:** what is left stays held. The run does not buy or add to it, and its ladder stays blocked. The cash funds the same run's purchases.

**When the bot cannot tell, it trims nothing at all,** because a portfolio value that is too small would make it sell too much. A log line says which of these it was:

- A held market could not be identified, or the list of positions was cut short.
- The cash on one of the exchange's shards (the separate parts Kalshi splits its markets across) could not be read.
- Kalshi's value of the open positions was unread, refused (more than the contracts held could be worth, for example) or $0.
- The pairs would fetch more at their order books' best bids than even the larger of the two values above, so that value must be wrong. When only Kalshi's own value is too low, the run logs a WARNING and still trims, using the larger one.
- An order is resting on the account, such as one you placed by hand, or the resting orders could not be read. Kalshi leaves the cash held for such an order out of both the cash balance and the value of the open positions.
- The list of fills could not be read, or does not reach back as far as the wait.
- Per-category k is on and Kalshi's list of categories could not be read.

The rule is close to the backtest's, with [a few differences](../claude/key-patterns/selling-and-rebalancing.md); see also [Rebalancing held pairs](backtest.md#rebalancing-held-pairs).

**Before you turn it on,** see the same `yes-close` check above PASS, since a trim sends the same kinds of order. Then follow [Turn on live rebalancing](live-trading.md#turn-on-live-rebalancing).

## Reading the outputs

### Trade log

`trade_log.xlsx` has one row per trade, with 18 columns.

- **Total Cost incl. fees ($):** the cost with fees, in every workbook. A workbook made by an older version keeps its old column headings, but the values mean the same.
- **Profit if won ($):** what the pair earns if it wins. It is not a forecast.
- **Notes on a purchase:** the sides bought, the NO price paid, the fees, and any held pair it adds to, for example `[time_series: YES A / NO B nB=0.4000 fees=$3.15 adds to 30 held]`.
- **nA (NO ask):** the earlier market's NO asking price, for reference only. The bot does not buy that side. The NO price it paid is the `nB` in the Notes.
- **Notes on a sale:** for example `[sale: YES A / NO B, 84% of potential profit (level 80%), 9 days left, fees=$0.42]`. A trim says `Kelly trim: 13 of 30 contract pairs`, or `Kelly trim: 43 of 129 contracts` for a lone leg.
- **Old rows:** rows that name a same-title pair are still read.

The table of pairs in the run's log shows each outcome in its own column, "Outcome A" and "Outcome B", because long titles are cut at 40 characters. Its "Profit (win)" column is also the profit if the pair wins. The dashboard's [Portfolio tab](live-trading.md#portfolio-tab) shows the run's sales as sales, never as purchases.

### The backtest

A backtest trade loses only when the event happens between the two deadlines. A pair that settled in the impossible way (earlier YES, later NO) is left out, and one WARNING gives the count. Expect it at or near zero. If it is not, the likely causes are:

- Wording that reads as a "by" deadline but is not one. This is the most likely.
- Two events put in the wrong order because one market closed early.
- An old cache with no outcome labels.

The page also shows how many markets carry an outcome label. When too few do, a red banner says so, and every figure on the page then describes a different strategy. To fix it, delete `backtest_cache/archive_days/` and `backtest_cache/live_days/`, then run the backtest again with `--no-cache`. That flag alone does not refresh those two folders.

See [Backtest](backtest.md#backtest) for everything else on the page.

### The measured k

A backtest measures k on settled markets and shows it as "k̂" (say "k-hat"). It is how often the event really happened between the deadlines, divided by the average mid spread.

- **How to read it:** if k̂ is above the k you use, the bot staked too much. The page shows that difference in red.
- **How sure it is:** the small line under the card is a 95% confidence interval. It counts each event once, because the rungs of one ladder settle together. It reads "95% CI: —" when there is too little to go on.
- **What it changes:** nothing. No measured value is ever written to your saved live defaults or to `config.py`. To try another k, use `--interval-discount` for one backtest or one live run.
- **What not to compare:** a k̂ measured by an old version divided by the gap between asking prices, so it does not compare with today's.

A backtest also builds a table of k by category, unless you give `--no-category-k-sweep`. No live run reads that table until you save it or pass it with `--category-k`.
