# When the backtest buys, and when a trade pays out

The rules for which pairs the backtest looks at, on which Monday it buys one, and when the money comes back. The market data behind it is in [backtest-data.md](backtest-data.md). [The guide](../../guide/backtest.md#how-the-backtest-trades) describes the same trading for a reader of the pages.

## In this file

- [The entry checkpoint gotcha: one moment a week](#the-entry-checkpoint-gotcha-one-moment-a-week)
- [Which pairs are looked at](#which-pairs-are-looked-at)
- [Which Monday a pair is bought on (DR-75)](#which-monday-a-pair-is-bought-on-dr-75)
- [What stays on the first qualifying Monday](#what-stays-on-the-first-qualifying-monday)
- [The split-half check](#the-split-half-check)
- [A replay that starts part-way](#a-replay-that-starts-part-way)
- [Skip if closing within, in the backtest](#skip-if-closing-within-in-the-backtest)
- [A payout counts from its exact moment (SW-21)](#a-payout-counts-from-its-exact-moment-sw-21)

## The entry checkpoint gotcha: one moment a week

The backtest buys at one moment a week, the entry checkpoint: `config.SCHEDULED_RUN`, Monday 09:00 in Los Angeles. That is 16:00 UTC in summer and 17:00 UTC in winter. Live runs come every hour from 01:00 to 23:00 Pacific (`config.SCHEDULER_RUN_TIMES`), so the backtest does not replay them one for one.

- **Do not trust a setting that looks best at one checkpoint only.** Two otherwise equal backtests of 365 days, one buying at 09:00 UTC and one at 09:00 Los Angeles, ranked the settings quite differently (rank correlation 0.58 to 0.68, measured 2026-09-27).
- **Results from before the checkpoint was Monday 09:00 Los Angeles cannot be compared** with today's.
- **On a run that rebalances every day,** the days between Mondays have a checkpoint at the same time of day. Those days can only add to a pair already held. A new pair is bought on a Monday alone.

### Rules for the schedule

- **All the backtest's dates are UTC dates.** That holds only if every checkpoint falls on its own date in UTC and its local time occurs exactly once. Los Angeles 20:00, or Sunday 02:30 (skipped when the clocks change), would break it.
- **A bad schedule stops the run before any download.** `backtester._prepare_candidates` checks every checkpoint from the start date to ten years ahead and raises `ValueError` with the first problem dates. It does the same when the time zone cannot be found.
- **The checkpoint has one definition, `ScheduledRun.instant`.** The scan, [the prefilter](backtest-data.md#the-eligibility-prefilter-gotcha-do-not-remove-it) and the cache name all read it through `backtester.SCHEDULED_RUN`, so they move together.
- **In a test, patch `backtester.SCHEDULED_RUN`, never `config`'s.** For a candle "at the checkpoint", build the time with `backtester._checkpoint_datetime`. The fixtures' 09:00 UTC stamps are candle times, not checkpoints.
- **Do not move the scheduler to `.at(time, zone)` to make the two match.** See [run times and the computer's clock](scheduler-and-credentials.md#run-times-and-the-computers-clock).

### Where a run names it

- **The log:** `Entry checkpoint (backtest): Monday 09:00 America/Los_Angeles (…): 16:00/17:00 UTC in this window`.
- **The page's header:** `Entry checkpoint: <time>, once a week (live runs are at other times)`, or `not recorded`.

## Which pairs are looked at

`backtester._extract_pairs` compares the markets of one group. A group is the markets with [the same question and outcome label](time-series-pairing.md#the-outcome-label-keeps-strikes-apart-dr-01).

- **It sorts a group by recorded close and compares only markets closing within 32 days of each other** (`MAX_DEADLINE_GAP_DAYS + 1`). Comparing each with each would take far too long. `_find_entry` refuses more than 31 days anyway, so the extra day only adds pairs that are refused later.
- **Known limit:** two markets with scheduled closes within 31 days, but recorded closes more than 32 days apart, are never tried. That is a missed trade, never a wrong one.
- **Rungs of one event are compared without that window,** because a settled event closes them all at once or in the wrong order. See [ladders in the backtest](time-series-pairing.md#ladders-in-the-backtest-dr-73c).
- **The pairing rules shared with live runs are applied here:** the [one-series rule](time-series-pairing.md#the-one-series-rule-dr-02-dr-54-dr-55-sw-03) and the [deadline wording rule](time-series-pairing.md#the-cumulative-deadline-rule-dr-67). Grouping itself drops nothing for them.
- **Every reason for dropping a pair is counted in the log (M10),** including markets with no readable close and pairs outside the window. A line is silent at zero.
- **A group over 1,000 markets logs a WARNING** (`config.LARGE_GROUP_WARN_THRESHOLD`). It is no limit. It hints that the prefilter or the window has stopped working.

## Which Monday a pair is bought on (DR-75)

A live run looks at every pair again each time, so the backtest does too. A pair refused on one Monday can be bought on a later one.

1. **`_find_entry` lists every qualifying Monday.** A Monday qualifies when it passes the price, deadline, spread-band, fee and "Skip if closing within" tests. These use neither k nor the size cap, so one pass serves all of them.
2. **The Kelly check in `_simulate_at_discount` then tests each of those Mondays** at the pair's k on that day: the run's k, that day's k table, or the model's forecast in a model replay. Every Monday with a positive Kelly share is a candidate.
3. **The pair is bought on the first candidate Monday it can be.** Cash, a market already in an open trade, or [an open trade on the same ladder](ladders-and-held-pairs.md#the-ladder-rule-in-the-backtest) can put it off to a later one.

### Mondays that do not pass

- **A stale quote:** one of the two markets has not traded, and its quote has not moved, for over 24 hours (`config.BACKTEST_STALE_QUOTE_MAX_AGE_SECONDS`). A live run always reads a fresh book.
- **A crossed quote:** the YES ask is below the YES bid. A live run drops such a book too.
- **No k for that day,** or in a model replay no forecast.

The run counts stale and crossed Mondays in its log. They never count toward the peak Kelly share.

### What depends on what

- **Which Mondays pass, and the peak Kelly share, do not depend on the size cap.** The size-cap sweep reuses runs because of that. `SweepPoint.peak_kelly_fraction` must therefore cover every passing Monday, not only the one traded.
- **The Monday a pair is bought on does depend on k, the cap, the cash and the open ladders.** So do its entry prices in the reports.

### Rules for the code

- **Read the Mondays only through `backtester._entry_mondays`.** An entry record is its first Monday, and the others are under `"later"`. A test allows that key only in `_find_entry`, `_entry_mondays`, `_split_halves` and `_entries_from`. Keep its default for a record without the key: it means one Monday.
- **Never change an entry record in place.** Every band, population and size cap shares it. Build a new one.
- **Each market's candles are read once, going forward** (`_candles_at_or_before`). A broken candle anywhere in the scanned stretch raises an error.
- **The run without its best event drops every pair with that event on any of its Mondays** (`_ex_top_event`, `CapSweep.entry_events`), traded or not. It can therefore list events that no trade has.

### What to expect from it

- **It makes the backtest closer to live runs. It does not make it more profitable.** Some settings did better and some worse.
- **It can still look ahead.** A day's candidates are ranked by return per month up to the later close. A market with no scheduled close is ranked on the close Kalshi recorded, which a live run could not have known.
- **The log line** is `Qualifying Mondays at band <band>: N over M entries (P qualify on more than one)`, shown at zero too.

## What stays on the first qualifying Monday

These never use the Monday a pair was bought on, because that depends on k:

- **The measured k (`k̂`, `_interval_calibration`).** Otherwise each k would be measured on the pairs and prices it chose itself, and a wrong k would confirm itself.
- **The split date (`_split_date`).** Every band and k must be split at one date, or their halves cannot be compared.
- **Which pairs belong to a band or population.**

## The split-half check

The check simulates the first and second half of the window apart (`backtester._split_halves`).

- **A pair belongs to the half of its first qualifying Monday.**
- **A first-half pair loses its Mondays from the split date on.** Otherwise the first half could buy in the second period.
- **It is not listed again in the second half.** Each half's candidates must stay part of the full run's, and no pair may count twice. The size-cap sweep relies on that.
- **Known limit:** a first-half pair that the full run can buy only after the split trades in neither half.

## A replay that starts part-way

The Models tab replays each column from the first day of each tested month, with nothing held. `backtester._entries_from(entries, start, through=…)` is the one way to start a replay late.

- **Each pair keeps its qualifying days from the start on,** and its first Monday among them becomes the entry.
- **A pair with no Monday left is dropped,** even if days between Mondays remain, since those can only add to a held pair.
- **Nothing is bought or added to after `through`,** the last day of data.

See [the model replays](pair-data-and-models.md#the-model-replays).

## Skip if closing within, in the backtest

The backtest applies [the live rule](../key-patterns/pair-finding.md#skip-if-closing-within) too: a pair is bought, or added to, only when both its markets close at least N days after the checkpoint. The flags are `--buy-min-days-to-close N` (0, 3, 7 or 14) and `--no-buy-min-days-to-close`. The default is 7 (`config.BUY_MIN_DAYS_TO_CLOSE_DEFAULT`), whatever the live settings say.

### How it is applied

- **One test, shared with live runs:** `config.closes_far_enough`, in days of 24 hours. Exactly N days passes. Both markets must pass, so the earlier close decides.
- **It is the last test of each checkpoint in `_find_entry`,** so it removes only Mondays that passed all others. It must `continue`, never return: an earlier Monday already found still counts.
- **It covers every purchase:** new pairs, add-ons and buying again after a sale. It never holds back a sale or a trim.
- **The prefilter, the scan's end and the 32-day window keep the recorded close.** The rule only removes Mondays, so no cache name changes with it.
- **A value outside the choices is a `ValueError` before any download.** The test suite turns the rule off (`tests/conftest.py`), so a test of it must set a value.

### The close it reads

`backtester._buy_rule_close` takes the first of these that is known:

1. the market's scheduled close, where one is carried;
2. the start (00:00 UTC) of the last day its wording names, so "by Nov 22" gives Nov 22, 00:00 UTC;
3. nothing. The pair is then never bought.

**Never read the close Kalshi recorded.** A market whose event happened early closed early, so that close gives away the outcome. The backtest would skip purchases that a live run made.

### Where it differs from a live run

- **It is usually stricter, by about 29 hours.** Few markets carry a scheduled close (96 of 11,748 in one full run), and most close late on the day they name. The gap from the wording's midnight to the real close was 29 hours at the median (23 at the 10th percentile, 39 at the 90th) for 4,765 open markets in September 2026. So 7 days here act like about 8.2 days.
- **It can be looser when Kalshi lists a close before the day the wording names.** That was so for 120 of those 4,765 markets, mostly one event (KX1SONG), and for none of 774 markets in the scheduled-close captures. "By 2030" is another case: it is read as Dec 31, 2030, but listed to close Jan 1, 2030.
- **It can be looser when Kalshi moved a close later** after that Monday, since the scheduled close is learned from settled markets. This has not been measured.

### Its log lines

- **Before the download:** `Skip if closing within (backtest): 7 days — …`, or `off — …`.
- **After the entry pass, once per run:** how many Mondays the rule removed, how many of them on a close read from the wording, how many pairs lost every Monday, and how many of those had no readable close.
- **A WARNING when `--max-horizon-days` is at or below N.** The run goes on, but buys next to nothing.
- **The page's `Entry checkpoint` line** adds `buys only contracts closing at least N days after it`.

## A payout counts from its exact moment (SW-21)

A trade that is not sold early gives back its money and frees its two markets at the first checkpoint at or after the later of its two markets settled. Each market's ladders are free at the first checkpoint at or after that market settled. The settlement date is not enough: about 38% of markets pay out after 09:00 Los Angeles on their own UTC day (884,189 settled markets since 2024, without combos). Going by the date, their cash would come back up to a week early.

- **One reader, `backtester._settlement_moment`,** serves both the walk that moves the cash and the quotes that value open trades, so they cannot disagree. A time with no zone is read as UTC. A pair with an unreadable time is skipped.
- **Reports and the daily equity curve still use the date.** That is right for a figure taken at the end of the day.
- **`_sale_reach` refuses a trade with no settlement moment** (`BacktestTrade.settled_ts`), and one that was already sold.
- **Known gap:** `_sale_reach` stops at the last settlement date as Kalshi wrote it, in that text's own time zone. It could differ from the walk only for a time written more than about 16 hours behind UTC. Kalshi writes all times in UTC.
