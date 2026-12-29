# Pairing two markets as one question at two deadlines

Which two markets may form a time-series pair, why each rule exists, and which mistakes the rules still let through. **A pair that breaks one of these rules can lose the whole stake in a way the forecast does not price**, so read the section for the rule before you change it.

A time-series pair buys YES on the earlier contract (`market_a`) and NO on the later one (`market_b`). [overview.md](../overview.md) says what the bet is, and [forecast.md](forecast.md) how its chance of profit is worked out.

## In this file

- [The impossible settlement and its warning](#the-impossible-settlement-and-its-warning)
- [Where the rules live and the order they run in](#where-the-rules-live-and-the-order-they-run-in)
- [The cumulative-deadline rule (DR-67)](#the-cumulative-deadline-rule-dr-67)
- [Known residuals of the cumulative-deadline rule](#known-residuals-of-the-cumulative-deadline-rule)
- [Deadline ladders inside one event (DR-73)](#deadline-ladders-inside-one-event-dr-73)
- [Stated days on two different events (SW-09)](#stated-days-on-two-different-events-sw-09)
- [The outcome label keeps strikes apart (DR-01)](#the-outcome-label-keeps-strikes-apart-dr-01)
- [The one-series rule (DR-02, DR-54, DR-55, SW-03)](#the-one-series-rule-dr-02-dr-54-dr-55-sw-03)
- [Held pairs that may be one question listed twice (DR-74, DR-79)](#held-pairs-that-may-be-one-question-listed-twice-dr-74-dr-79)
- [Subtitle drift: outcome labels missing from old caches](#subtitle-drift-outcome-labels-missing-from-old-caches)
- [Event titles on combo markets (TS-11)](#event-titles-on-combo-markets-ts-11)
- [Pattern order in normalize_title](#pattern-order-in-normalize_title)
- [Log lines that explain a missing pair](#log-lines-that-explain-a-missing-pair)

## The impossible settlement and its warning

This is the strategy-change gotcha that code comments name. The bet rests on one premise: both markets are cumulative, so an event that happens by the earlier deadline has also happened by the later one.

- **The impossible case:** A=YES with B=NO cannot happen while the premise holds. Never describe it, price it or pay it. If it happens, the pair was never a real time-series pair.
- **The formula never to use:** `1 − pA × (1 − pB)` treats the two markets as independent, so it gives the impossible case a chance of its own. Use `config.time_series_profit_prob` only.
- **k = 1 trades nothing:** taken at the market's own odds, the bet is worth zero less its costs, so Kelly is never above zero. The bot trades only because it believes less than the whole in-between chance.

The backtest leaves a pair that settled A=YES with B=NO out of its trades and out of the measured `k̂`, and logs the premise violation: `Excluded N time-series candidate(s) whose settlement violated the cumulative-deadline premise (earlier YES, later NO)`. The line is silent at zero. **Expect a count at or near zero, and look into any other.** It has three possible causes (DR-72):

1. **Wording read wrongly (most likely):** a snapshot market, or a recurring window worded "before \<date\>", was read as cumulative. See the [known residuals](#known-residuals-of-the-cumulative-deadline-rule).
2. **Two events in the wrong order:** the backtest ordered the legs on an early recorded close. A later-deadline market that pays out early can close before the earlier one. A same-event ladder cannot do this, because its order comes from the stated deadlines.
3. **No outcome labels in the cache:** two different strikes were grouped as one question. See [subtitle drift](#subtitle-drift-outcome-labels-missing-from-old-caches).

- **Two counts, two populations:** the warning counts pairs that passed the Kelly test. `IntervalCalibration`'s own count is taken before it, so it is usually larger. Neither is wrong.
- **Legs are ordered on the time of day too (TS-06):** two markets that close on one day are ordered by their closing times. Comparing dates alone would tie them, and a tie can turn the legs around and raise a false premise violation.
- **The backtest prefers the scheduled close:** `backtester._maturity_close` uses the close the market was scheduled for where it can work it out, and the recorded close otherwise (`config.BACKTEST_SCHEDULED_CLOSE`; `backtest.py --scheduled-close` or `--no-scheduled-close` for one run).

## Where the rules live and the order they run in

The live finder is `scanner.find_time_series_pairs`. The backtest applies the same rules in `backtester._extract_pairs`, then checks prices in `_find_entry`. **Change a rule on both paths or not at all.** Tests in `tests/test_strategy.py::TestTimeSeriesKellyParity` read the source and fail when one path drops a shared rule.

The live finder checks each candidate in this order. The first check that fails is the one the log counts.

1. **Same group:** both markets have a YES ask from 1 to 99 cents and share a group key.
2. **Held ladders:** neither market is on a ladder the account already holds a trade on, unless the pair may add to that trade (DR-76, DR-77; see [ladders-and-held-pairs.md](ladders-and-held-pairs.md)).
3. **One event:** two markets of one event go to the [ladder rule](#deadline-ladders-inside-one-event-dr-73) and skip steps 4 to 7.
4. **Same wording, one series:** refused (DR-02, DR-54).
5. **Cumulative wording:** both markets state cumulative deadlines, and the two differ (DR-67).
6. **Same event title, one series:** refused (SW-03).
7. **Stated days:** they agree with the closes and are at most 31 days apart (SW-09). Then the closes too must be at most 31 days apart (`config.MAX_DEADLINE_GAP_DAYS`).
8. **Prices:** the gap `pB − pA` is above zero and at or above the entry floor, `pA + nB` is under $1, and the gap is at or below the band's ceiling. The floor and ceiling are in [pair-finding.md](../key-patterns/pair-finding.md).
9. **Add-ons:** a pair that adds to a held one buys the side already held on each market. This runs last, because a ladder's legs may have been swapped.

- **The $1 test:** a pair that costs $1 or more loses however it settles, because it never pays more than $1. Wide books quote this even on genuine pairs. The test subtracts `PRICE_EPSILON` where the other price tests add it, because it refuses rather than keeps: a sum that is really $1 must not slip under by rounding. The backtest makes the same check (`_find_entry`).
- **One pair per group:** with "Pair choice" at "Widest gap", only the best pair of each group goes on: a tradeable one first, then the widest gap. With "Highest expected return", every tradeable pair goes on, and `select_portfolio` picks.
- **Refusing one pair can bring up another:** when a rule refuses a group's widest pair, the next one takes its place. So two runs compared before and after a stricter rule can differ by added pairs as well as removed ones.

## The cumulative-deadline rule (DR-67)

Code comments call this the cumulative-deadline gotcha. A pair forms only when both markets' wording states a cumulative deadline ("by \<date\>") and the two deadlines differ.

- **Why:** Kalshi also lists snapshot markets, such as "Bitcoin price on Sep 15, 2026?". Their windows do not nest: a price above $80,000 on September 14 says nothing sure about September 18. The bet has no premise there, and the impossible settlement becomes possible.
- **Why grouping alone cannot catch it:** the group key removes dates, so it groups dated snapshots as readily as dated deadlines.
- **It fails closed:** wording the rule cannot read is `unknown`, and the pair is refused. That can miss a trade, and never makes a wrong one.
- **The two tests:** `scanner.deadline_phrasing` gives each market a verdict (`cumulative`, `snapshot` or `unknown`), and `scanner.cumulative_deadline_pair` compares the two markets' deadlines. When a pair is refused, `deadline_pair_refusal` gives one reason: snapshot wording first, then no stated deadline, then the same deadline.
- **It reads wording, not market type:** a combo market labelled "by \<date\>" is judged like any other.

### How one market's wording is read (DR-68, DR-69)

- **Most specific field first:** the outcome label decides if it says anything, then the title, then the event title. The fields are never joined, so words from two fields cannot make a phrase neither states.
- **Snapshot wins inside a field:** if one field reads both ways, the market is a snapshot.
- **The deciding field supplies the date (DR-69):** a date in a less specific field is not used. If the deciding field names no date that can be compared, the pair is refused.
- **What counts as a deadline:** "by", "before", "prior to", "no later than", "on or before", "up to", "through" or "until", followed by a date. Quarters, "end of year", "year-end" and "EOY" count as dates.
- **What does not:** "by 50 bps" and "by 2/3 vote" are amounts. A clock time is not a date, so "by 5pm" is not a deadline.
- **What reads as a snapshot:** "on \<date\>", "in \<month\>", "for \<year\>", "as of", "at the close" and "after \<date\>". A later "after" date is less likely, not more, so it turns the bet around.
- **Dates are compared as text:** one day spelled two ways reads as two deadlines here. The [stated-day check](#stated-days-on-two-different-events-sw-09) catches that wherever both days can be read.

**Keep the snapshot patterns wide (DR-68).** Narrowing one so that it misses a real date turns a snapshot into a cumulative market, which is the unsafe direction. Narrowing a cumulative pattern only misses trades. The comments beside both tables in `scanner.py` give the reason for each entry.

### Each market is read once, never once per pair (DR-70)

The classifier is computed once per market, before the pair loop, in both finders.

- **Why:** a group of N markets makes about N² pairs, and running the patterns for each pair took about 30 times as long on a 50,000-market group. `tests/test_backtester.py::TestExtractPairsPerformanceSmoke` fails if it comes back.
- **The backtest keeps the readings for one group at a time (TS-07):** holding them for the whole archive would fill memory.
- **The pattern tables have a shape rule:** no entry may hold a capturing group or an inline flag, because the entries are joined into one pattern. `tests/test_scanner.py::TestPhrasingTableInvariants` checks it.

### Where the wording rule must not go

- **Never into the prefilter:** `backtester._can_ever_enter` decides which markets the saved market lists keep, so a wording rule there would silently leave markets out of the cache. Any change to it needs a new `config.SETTLED_PREFILTER_CACHE_TAG`; changing the wording rule where it is now needs none. This is part of the prefilter gotcha that code comments name; [backtest-data.md](backtest-data.md) describes the prefilter.
- **Never merged with `_DATE_PATTERNS`:** that list removes dates so that two deadlines group together. The wording tables read the word before the date. Each has its own order to keep.

## Known residuals of the cumulative-deadline rule

The rule reads wording, so some gaps stay open. Each was accepted for the reason given.

These can let a wrong pair through:

- **A recurring window listed by two different series:** a weekly question under two series tickers passes every rule, though its windows do not nest. Kalshi does this, for example with `KXTRUMPMENTION` and `KXTRUMPMENTIONB`. On 2026-12-14 the settled-market cache held 29 pairs of two different series. Most were such windows, and none was ever open at the same time as its partner. Recurring windows of any series, measured before one-series pairs were refused, overlapped only in the earlier market's last 2 to 10 hours, when they overlapped at all. The scheduler runs every hour, so it can buy a pair in those hours unless "Skip if closing within" is on.
- **A level at one instant:** "SOFR above X by end of \<period\>" is a value seen at one moment, but it reads as cumulative. The one family seen (`KXCREDITC`) is quarterly, so the 31-day limit refuses it. A monthly family would pass. This was checked only for pairs on two events.
- **Conditions that can stop being true:** "exactly N" and "remain until \<date\>" read as cumulative, though more time can make them less likely. Nothing checks for this. Inside one event only the readable dates, the 31-day limit and the price stand in the way, and how often it happens there is not measured.
- **Words and numbers that look like dates (DR-68):** season ranges ("2018-19 through 2025-26"), amounts from 2020 to 2099, "by 1/2 point", names such as "by April Ryan", and "by the end of the weekend". None had a partner on another event when last checked, on 2026-09-22. Ladders inside one event were off then and were not checked.
- **Edition words are ignored (SW-10):** the group key removes years and quarters, so "the 2026 budget before Jan 1, 2027" and "the 2027 budget before Jan 15, 2027" share a key though they are two questions. None was found in 670 live pairs or 2,338 backtest pairs. There is no rule on purpose: it would have to keep "by Dec 31, 2026" beside "by Jan 31, 2027", and there is no real case to test it on. Add one when a case turns up.
- **Old caches with no outcome labels:** the backtest can group two strikes as one question. See [subtitle drift](#subtitle-drift-outcome-labels-missing-from-old-caches).

These only miss trades:

- **A weekday before a numeric date (DR-68):** "by Friday, 9/19/2026" is cut to "by Friday", so two such markets read as one deadline and are refused. No market is known to be worded this way.
- **Deadlines the tables do not read:** "before Week 4 of the season", "by Friday at 5 p.m. ET" and "by Sep30" are refused. So is a date followed by a clock time, which reads as a snapshot.
- **"After \<date\> and before \<date\>":** refused as a snapshot, though two windows with one start do nest.
- **Two events the backtest never compares:** its search reads recorded closes, so a pair whose recorded closes are more than 32 days apart is never tried, even if the scheduled ones are within 31. See [backtest-entries.md](backtest-entries.md).
- **Two events with no scheduled close:** the backtest orders them on the recorded close. If that disagrees with the stated days, it does not enter the pair.

**Allowed on purpose:** Kalshi's wording "after issuance and before \<date\>" reads as cumulative. Two windows that both start at issuance do nest.

**Where the pairs come from now:** almost all are ladders inside one event. Two events can pair only when they belong to two different series, and those were at most 29 of about 2,340 pairs in the settled-market cache in December 2026.

## Deadline ladders inside one event (DR-73)

Kalshi often lists one question's deadlines as separate markets of one event, such as "Will SpaceX launch another Starship before Sep 23, 2026?" and "... by Oct 16, 2026?". Each market is a rung of a ladder. Two rungs pair while `config.TIME_SERIES_SAME_EVENT_LADDERS` is `True`, which it is.

- **Why ladders are allowed:** they nest well. In settled history 0 of 1,821 same-event pairs settled in the impossible way, against 13% of the cross-event pairs in the same history. That was before the one-series rule refused most cross-event pairs.
- **The risk the owner accepted:** the switch was meant to stay off unless the measured `k̂` was well below 1 where the price gap `pB − pA` is above $0.60. It measured 0.87 there, on 71 pairs from a cache without outcome labels, and the owner turned the switch on anyway. The default ceiling of $0.50 (`config.TIME_SERIES_SPREAD_BAND`) now refuses gaps that wide; a run with a higher ceiling takes the risk again. Read the constant's comment in `config.py` before you turn it off or rely on it; it has the measurements.
- **A stale quote is more likely to be picked:** the widest gap wins a group, and a wrong quote makes a gap wide. Nothing checks the rungs in between for one.

### How the two rungs are ordered (DR-73a)

- **By the deadlines they state, never by `close_time`:** a settled event closes every rung at once. In the archive, 681 of 1,821 pairs had a close gap of zero days and 13 were in the wrong order.
- **`scanner.stated_deadline` reads the day:** it returns the last day the deadline includes. "By D" includes D, and "before D" ends the day before.
- **`scanner.same_event_ladder` compares two days:** it returns whether to swap the legs and the gap in days, or `SAME_DAY`, or `None`. **Test the result with `is None` and `is SAME_DAY`, never as true or false**, because `SAME_DAY` counts as true.
- **The stated gap stays with the pair:** it is saved on `CandidatePair.stated_gap_days`. Read a pair's gap only through `scanner.pair_gap_days`. A place that reads the closes instead would treat a long ladder as a short one and, with the entry floors on, allow a price sum of $0.85 instead of $0.70.
- **Outputs show the close:** the "A Close" and "B Close" columns hold each market's `close_time`, not the stated deadline. They only report. In the trade log, "Total Cost incl. fees ($)" includes the fees (TS-12). A workbook made before a column was renamed keeps its old heading.

### When a ladder is refused

Every doubt refuses the pair. Each reason has its own log line, starting `Same-event ladder candidates`.

- The shared event ticker is empty.
- The two wordings are identical.
- A rung is a snapshot, or states no deadline.
- The two deadlines read as the same text, or name the same day.
- A deadline names no day that can be placed. This covers a date with no year ("before Nov 4"), a season ("before the 2027-28 season"), a quarter ("by end of Q4 2026"), "before the end of 2027", "until" and "up to", a bare year after "through", an ISO date after "before", and a numeric date ("by 12/31/2026").
- The rung's own fields name days that cannot agree. A less specific field can only refuse a rung here, never supply its day.
- The stated days are more than 31 days apart.

A set of options such as "Trump" and "Harris" is refused too, because the options state no deadline.

### Ladders in the backtest (DR-73c)

- **Same rule, separate search:** `backtester._extract_pairs` looks for ladders event by event, with no limit on how far apart the closes are, because the closes say nothing about a ladder's gap. `_find_entry` then orders the legs by their stated days.
- **Both steps must use one setting:** if the search allowed ladders and `_find_entry` did not, it would order them by their closes, and the legs could be the wrong way round. The run therefore carries one value to both.
- **Which rung trades can differ from live:** with "Pair choice" at "Widest gap", a live run keeps the widest pair of a group, before Kelly. The backtest takes the best-ranked pair that passes Kelly, Monday by Monday. At "Highest expected return" both use one score. See [pair-choice-and-k-by-days.md](pair-choice-and-k-by-days.md).
- **One run can override the switch:** `backtest.py --same-event-ladders` or `--no-same-event-ladders`. It never reaches a live run. The dashboard's header line shows the run's setting. Do not compare a backtest with ladders to one without: they trade different pairs.
- **In a test, patch the module that reads the switch:** `scanner`, `backtester` and `backtest` each copy the constant when they load, so patching `config` changes nothing.

Only one trade may be open on a ladder at a time (DR-76). That rule is in [ladders-and-held-pairs.md](ladders-and-held-pairs.md).

## Stated days on two different events (SW-09)

Two markets on two events are ordered and measured by their closes. `scanner.cross_event_deadline_check` then compares that with the days their wording states, where both can be read.

| What the wording states | What happens |
|---|---|
| The same day, spelled two ways | Refused: it is one question listed twice |
| Days more than 31 days apart | Refused, however near the closes are |
| Days that run against the closes, or closes that tie | Refused: the legs would be, or could be, the wrong way round |
| No single day can be read on one market or both, or a market's own fields name different days | Not refused: the closes decide alone |

- **Why the order matters:** with the legs turned round, the bot would buy NO on the earlier deadline and YES on the later one, which is the opposite bet.
- **Compare the result with the named constants** (`REFUSED_STATED_ORDER` and the others), never as true or false. `STATED_DEADLINE_UNREAD` is not a refusal.
- **Where the backtest checks the order:** in `_find_entry`, on `_maturity_close`. `_extract_pairs` skips the order test, because recorded closes can be in the wrong order for a genuine pair.

Open limits:

- **An unread day leaves the pair on its closes alone:** it could be one question listed twice, have its legs the wrong way round, or state days more than 31 days apart. The run logs how many pairs went this way.
- **The backtest can miss a genuine pair:** if the closes it reads tie or disagree with the stated days, it does not enter. That can make the measured `k̂` too high, which makes live bets smaller, so it errs on the safe side.
- **The gap in days still comes from the closes:** with the entry floors on, a pair whose stated days are 16 to 31 days apart but whose closes are at most 15 days apart gets the lower floor. A pair whose closes are more than 31 days apart is refused even if its stated days are nearer.

## The outcome label keeps strikes apart (DR-01)

This is the cross-strike gotcha. `scanner.time_series_group_key` groups markets by event title and market title with dates removed, **plus the outcome label**. Both finders use it, and `test_ast_both_finders_group_through_the_shared_key_helper` checks that.

- **Why the label is needed:** a daily price family lists dozens of strikes under one title, and only the label tells them apart ("$80,000 or above"). Without it, over 99% of the pairs that passed the price test in one Bitcoin group joined two different strikes. That is not one question at two deadlines.
- **The label keeps its numbers:** `scanner._normalize_subtitle` removes only dates written out in full. Never use `normalize_title` on a label: it would erase the strike in "2050 or above" as if it were a year.
- **Labels missing on both markets:** the key quietly loses its strike, and nothing warns a live run. Its groups merge, so the `Distinct normalized title+outcome keys` count in the log falls.
- **A label missing on one market only:** the two keys differ, so the pair is missed. That count then rises towards the number of markets, or the number of pairs drops to zero.
- **The backtest does warn (DR-66b):** it logs `Outcome-label coverage over N eligible markets` on every run, as a WARNING when under half carry a label, and the dashboard shows the same notice. The count covers all eligible markets, not just the pairs behind `k̂`. A new count on `OutcomeLabelCoverage` must have no default (DR-71): one that was forgotten would read as zero, which looks like a real result.
- **Many strikes can still trade at once:** each strike is its own group. One open trade per ladder (DR-76) limits strikes that share events. Strikes on different events can each trade, though they rise and fall together.
- **The label is shown beside each title (DR-17):** `scanner.display_title` adds it, the printed pairs table has "Outcome A" and "Outcome B" columns, and the printed portfolio names both tickers. Without it, two strikes of one question look like the same trade.
- **Open limit (DR-26):** a four-digit strike in the title itself, such as "above 2050", is removed as a year. Nothing guards against it.

## The one-series rule (DR-02, DR-54, DR-55, SW-03)

Code comments also call this the one-series gotcha. Two events of one series are refused when either test matches:

- **Identical wording (DR-02, DR-54):** the event title, title and label are all the same. They are two instances of one recurring fixture, such as two ball games, and the deadline is not in the wording.
- **The same event title once dates are removed (SW-03):** each week of "What will Trump say this week?" is its own window, not part of the next. A live run bought such a pair before this test existed.

How it works:

- **What a series is:** `scanner.event_series` takes the ticker up to its first hyphen. Every combo series (`KXMVE*`) counts as one series (DR-55), because Kalshi lists the same combo under several of them.
- **An unreadable ticker counts as the same series,** so the pair is refused.
- **A close-time test cannot replace it:** two fixtures can close hours or days apart, just as two deadlines can.
- **Both paths apply it:** `test_ast_both_finders_apply_the_one_series_rule` and `test_ast_the_series_prefix_has_one_definition` check that.
- **Do not widen the combo family:** a shorter prefix, or "contains MVE", would catch series that are not combos. To tell combos apart, read their `mve_selected_legs` field, which the bot does not load today.

What it costs and what it misses:

- **Genuine pairs inside one series are refused too:** the group key holds the event title, so nearly every cross-event pair in one series matches the second test. That is a missed trade, never a wrong one. Ladders inside one event are not affected.
- **Do not reuse a `k̂` or a per-category k table measured before 2026-12-16:** the event-title test then removed about two thirds of the backtest's pairs, so those figures partly describe pairs the bot no longer buys.
- **One question listed by two different series still pairs.** See the [known residuals](#known-residuals-of-the-cumulative-deadline-rule).
- **A ticker with no hyphen looks like its own series:** `KXTRUMPSAY26DEC28` does not read as `KXTRUMPSAY`, so the rule cannot see the match. The settled cache holds 554 such records.

## Held pairs that may be one question listed twice (DR-74, DR-79)

`scanner.held_pair_kind` decides whether two markets the account holds are a time-series pair, which live trimming and add-ons rely on. It must never call a held same-title pair a time-series pair: trimming one would sell on a forecast that does not apply.

It gives no kind to:

- **Two identically worded markets.**
- **Two markets on two events when a stated deadline cannot be read and they close within one hour of each other** (`config.HELD_PAIR_CLOSE_GAP_SECONDS`, tested by `scanner.closes_apart`). Exactly one hour counts as within. They could be one question that Kalshi reworded on one side.

What to know about it:

- **Why one hour:** of the same-title candidate pairs in a 365-day backtest (measured while the bot still looked for them), 245 closed at the same instant, and 99.2% of those settled alike, so they were one question. All the others closed at least 1.17 hours apart.
- **It errs towards not trimming.** A saved sell level can still sell such a pair whole.
- **What it leaves out on purpose:** it does not test prices, the 31-day limit, the ladder switch or the SW-03 event titles. So a held pair that today's finder would refuse can still be trimmed. It is never added to, because add-ons go through the finder.
- **Open limit:** the finder has no such one-hour test. If one listing states no year, its day cannot be read, so the finder can pair two listings of one question.

`tests/test_scanner.py::TestHeldPairKind` and `TestClosesApart` guard this. Trimming is in [selling-and-rebalancing.md](../key-patterns/selling-and-rebalancing.md).

## Subtitle drift: outcome labels missing from old caches

This is the subtitle-drift gotcha. Kalshi's `subtitle` field comes and goes, so both readers fall back to `yes_sub_title` (`scanner._market_from_dict` and `historical._market_to_dict`).

- **Never read `no_sub_title`:** it holds the negated wording, so the two markets' keys would not match.
- **Old day files have no label:** those written before 2026-08-14 hold `subtitle: null`, and a backtest on them can pair two different strikes.
- **It also changes which ladders form, both ways:** with labels blanked, one snapshot formed 246 ladders instead of 378. It missed 136 and let in 4 that a live run refuses. So a `k̂` measured on such a cache does not describe live trading.

**To refresh the cache,** delete `backtest_cache/archive_days/` and `backtest_cache/live_days/`, then run the backtest with `--no-cache`. `--no-cache` alone does not do it, because it still reuses the saved day files. Deleting the folders alone does not do it either, because a default run loads the assembled `settled_markets_*.jsonl.gz` file first.

## Event titles on combo markets (TS-11)

A combo market's title is often only an option name, so the event title must be part of the group key. Without it, "Trump" in two unrelated events would group together.

- **Live:** `scanner.fetch_open_events_with_markets` attaches it as `_event_title`. Saved records in the backtest use the key `event_title`.
- **If you add a new way to load markets,** attach the event title before grouping.
- **A blank event title in the cache changes the key,** and can make the backtest read `unknown` where a live run reads a deadline.

Combo markets are not read today. See [overview.md](../overview.md#combo-mve-markets).

## Pattern order in normalize_title

This is the `normalize_title` pattern-order gotcha. `scanner._DATE_PATTERNS` removes dates from titles, one pattern after another, so the order matters.

- **Put longer, more specific patterns first.** A short one that runs first leaves part of a date behind, and two deadlines then stop grouping together.
- **Run `python3 -m pytest tests/test_scanner.py::TestNormalizeTitle` after any change.**
- **Adding a pattern shifts the others:** `_EXPLICIT_DATE_PATTERNS`, which cleans outcome labels, picks its entries from this list by position. Check it whenever you insert or move one.
- **Keep the "by June 30" pattern tied to its preposition:** a bare "\<month\> \<day\>" pattern would also group snapshot titles.
- **Open limit:** the short form "by Oct 1" leaves its day behind, so those markets do not group. That only misses trades.

## Log lines that explain a missing pair

An empty result must say why (DR-66). Some lines are logged on every run, zero included. The rest appear only when their count is above zero.

A live run always logs:

- `Time-series entry rule: ...`: the floor and ceiling in force.
- `Distinct normalized title+outcome keys with >= 1 market: N`: the number of group keys.
- `Deadline phrasing of actively priced markets: N cumulative, N snapshot, N unknown`: **0 cumulative means no pair was possible**, because Kalshi lists none or the wording tables are broken.
- `Same-event ladder pairs among the time-series pairs: N`, while the ladder switch is on.
- `Time-series pairs: N total, N tradeable`.

A backtest always logs:

- `Deadline phrasing over N eligible markets: ...`
- `Outcome-label coverage over N eligible markets: ...`
- `Groups of two or more markets: ...` and `Potential pairs: N time-series`.
- `Same-event ladder candidates among the time-series candidates: N`, while the ladder switch is on and there is a group to search.

Reading the refusal lines:

- **Each refused pair is counted once, by the first rule that refused it.** Cross-event lines start `Time-series candidates`, and ladder lines `Same-event ladder candidates`.
- **The wording rule has three lines (DR-72):** snapshot wording, no deadline or no date to compare, and the same deadline twice.
- **One line is not a refusal:** `Time-series candidates with no single readable calendar day ...` counts pairs kept on their closes alone.
- **Pairs the backtest never looks at:** `Time-series candidate pairs the sweep never visits because their close dates are more than 32 days apart` counts pairs that no rule was tried on, so it can be far larger than the other counts. With ladders on, the ladder lines count some of the same pairs, so do not add them up.
- **With the ladder switch off,** a live run logs `Same-event candidates skipped because same-event deadline ladders are disabled`. It counts every pair the switch held back, not every pair that would have traded.
- **Two live refusals have no line:** a price that cannot be read, and a gap `pB − pA` that is not above zero.
- **The backtest accounts for every candidate (M10):** each pair in a group is returned or counted exactly once, which `test_every_candidate_is_returned_or_counted_exactly_once` checks.
- **A backtest's counts are not a live run's:** the backtest counts before any price test, over settled markets.
