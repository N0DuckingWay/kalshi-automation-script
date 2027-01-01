# Market data for the backtest: downloads, caches and the eligibility prefilter

How the backtest gets Kalshi's settled markets and hourly prices, what it keeps in `backtest_cache/`, and what a change here can break without any error. For how to run a backtest and which files it leaves, see [the guide](../../guide/backtest.md#market-data-and-caches).

## In this file

- [Words used here](#words-used-here)
- [How Kalshi's archive behaves](#how-kalshis-archive-behaves)
- [The sharded fetch: never make it sequential](#the-sharded-fetch-never-make-it-sequential)
- [The live range starts at the later of cutoff and start date](#the-live-range-starts-at-the-later-of-cutoff-and-start-date)
- [Day files: when one is reused](#day-files-when-one-is-reused)
- [Memory: never hold the markets in a list](#memory-never-hold-the-markets-in-a-list)
- [The assembled market list and its file name](#the-assembled-market-list-and-its-file-name)
- [Cache semantics: when a saved list is served, extended or rebuilt](#cache-semantics-when-a-saved-list-is-served-extended-or-rebuilt)
- [The eligibility prefilter gotcha: do not remove it](#the-eligibility-prefilter-gotcha-do-not-remove-it)
- [Only groupable markets are held (SS-1)](#only-groupable-markets-are-held-ss-1)
- [Today's settled markets: the open-day file](#todays-settled-markets-the-open-day-file)
- [The hourly data pull](#the-hourly-data-pull)
- [Two programs can save at once](#two-programs-can-save-at-once)
- [Price candles](#price-candles)
- [Event titles (DR-51)](#event-titles-dr-51)
- [The feasibility check uses UTC dates (TS-13)](#the-feasibility-check-uses-utc-dates-ts-13)
- [Log a failed request in one line (TS-02)](#log-a-failed-request-in-one-line-ts-02)

## Words used here

- **Archive:** Kalshi's `/historical/` paths, which hold older settled markets.
- **Live endpoint:** Kalshi's ordinary paths, such as `/markets`, which hold the newer ones.
- **Cutoff:** the settlement time that splits the two, from `GET /historical/cutoff`.
- **Day file (also "slice"):** one UTC day of settled markets on disk, in `archive_days/` or `live_days/`.
- **Frontier day:** today in UTC, the day that is not over.
- **Assembled list:** every settled market a run can use, in one file named `settled_markets_*.jsonl.gz`.
- **Combo markets:** markets on several events at once, which Kalshi calls MVE. They are not read: every market request asks for them to be left out (`mve_filter="exclude"`).

## How Kalshi's archive behaves

Kalshi documents little of this. It was read off live replies, mostly on 2026-07-13.

- **The pinned SDK has no historical API.** `historical.build_historical_client()` returns an ordinary production client. Signed GET requests go through `historical._signed_raw_get`, `_http.fetch_json_page` (status check) and `_http.api_call_with_retry`.
- **`/historical/markets` ignores every time filter.** `min_settled_ts` and `max_settled_ts` return the same page as no filter. It filters only by `tickers`, `event_ticker`, `series_ticker` and `mve_filter`.
- **It is ordered by creation time, newest first, then by ticker, newest first. It is not ordered by settlement.** A market created long before a date can settle long after it.
- **A page holds at most 1,000 records,** on the archive and on `/markets`. Asking for more gives HTTP 400.
- **The archive's page cursor can be built, not only received.** It is URL-safe base64 of a small protobuf: field 1 is the creation time, field 2 the ticker. `historical._encode_archive_cursor` rebuilds it byte for byte, which is what lets several workers start on different days.
- **The live `/markets` endpoint honors `min_settled_ts` and `max_settled_ts`** and sends the newest settlement first.
- **`/markets` never serves a market that settled before the cutoff.** When the cutoff moves, markets move to the archive and vanish from `/markets`.
- **The cutoff trails today by weeks, and the gap is shrinking.** It was about two months in September 2026 and 40 days on 2026-12-27. See [the shrinking live history](kalshi-api-and-shards.md#kalshis-live-history-is-shrinking-to-35-days).
- **The archive's oldest market was created on 2021-06-30.** `config.ARCHIVE_FIRST_CREATED_DATE` (2021-06-01) is a month before it.
- **`get_events` leaves out combo events,** so no amount of paging finds their titles there.

## The sharded fetch: never make it sequential

`historical.fetch_all_settled_markets()` splits the work into days ("shards") and downloads them with `config.SETTLED_FETCH_MAX_WORKERS` (8) threads. One page after another, the history is tens of millions of records: 95 minutes covered 8,300 pages without finishing.

### Which days are read

- **Archive: one file per UTC day of creation,** from `ARCHIVE_FIRST_CREATED_DATE`, or from the start date if that is earlier. Never start at the start date: a market created earlier can settle inside the window, and only its creation day finds it. For a start of 2025-10-01, stopping after a run of useless pages missed 60 markets created in 2023 and 2024.
- **Live: one file per UTC day of settlement,** from the cutoff or the start date, whichever is later.
- **Older markets than expected are reported.** `historical._check_archive_floor` asks once per run for a market created before the first day, and logs a WARNING if there is one. Then move `ARCHIVE_FIRST_CREATED_DATE` back.
- **The archive is skipped when the start date is at or after the cutoff,** since it can hold nothing for that window. An INFO line says `Historical archive phase skipped`. Such a run also does not test the cursor (TS-25), so its log says nothing about it.

### The checks and the fallback must both stay

- **The rebuilt cursor is tested on every run that reads the archive** (`_archive_cursor_synthesis_ok`): it must equal the one Kalshi sent. Any error in that test counts as a failure too.
- **A failed assumption falls back to the one-page-at-a-time walks** (`_fetch_archive_sequential`, `_fetch_live_sequential`), which rely only on documented behavior. Never delete those walks or the tests in front of them.
- **The archive walk stops after `config.ARCHIVE_MAX_BARREN_PAGES` (50) pages in a row with no settlement in the window (BS-02).** Never stop on the first record of a page: it is the newest created, and says nothing about when the others settled. That dropped exactly the long-lived markets.
- **Judge a page by any settlement in the window, never by records kept.** Otherwise a run of voided markets would end the walk early.
- **Open limit of the fallback:** it can still miss long-lived markets, and it holds its whole kept result in memory. It is there because a full walk would take hours, and it runs only when the sharded path fails.

### Errors and progress lines

- **A failed worker cancels the queue** (`pool.shutdown(wait=False, cancel_futures=True)`), here and in the candle fetch. Without it, hundreds of waiting days would download before the error shows.
- **Keep `frontier_future.result()` in `historical._fetch_live_phase`.** It is the only place a failure of today's download surfaces. Without it the list is silently short.
- **Keep the labels `[sharded]` and `[windowed]` against `[sequential]` on progress lines.** They are the only sign of which path a run took.
- **Keep the `N/M complete` lines with their rate and time left.** Nothing else shows how far a fetch of several hours has come.
- **`markets kept so far` counts before the prefilter.** It measures the download, not eligible markets.

## The live range starts at the later of cutoff and start date

This is the `min_settled_ts` gotcha. The live endpoint is asked for settlements from `max(cutoff_ts, start_ts)`.

- **Never go back to the cutoff alone.** For a 7-day window that read over 20,000 pages, about 5 hours, and threw nearly all of it away.
- **The first day's request can start up to one day earlier,** because it is rounded down to midnight UTC. That is harmless: assembly drops records settled before the start date.
- **The tests use a cutoff at midnight,** so they do not prove that a request never starts below that bound.

## Day files: when one is reused

| Folder | One file per | Reused |
|---|---|---|
| `archive_days/` | UTC day of creation | Only while the cutoff stamped in it is today's cutoff |
| `live_days/` | Finished UTC day of settlement | Always |
| `open_day/` | Today | See [the open-day file](#todays-settled-markets-the-open-day-file) |

- **Why archive files expire:** when the cutoff moves, markets join the archive under old creation days. A file from before would lack them, and the live endpoint no longer has them.
- **Live days before the cutoff are deleted** (`_prune_stale_live_days`), since the archive serves them now.
- **Today is never saved as a finished day.** It would be reused as if complete.
- **`--no-cache` reuses day files too.** That is on purpose, and makes rebuilding the market list cheap. The candles are all downloaded again. An interrupted fetch goes on from the days already saved.
- **To download the days again, delete `archive_days/` and `live_days/` by hand, then run with `--no-cache`.** This is the only repair for files with missing outcome labels. See [subtitle drift](time-series-pairing.md#subtitle-drift-outcome-labels-missing-from-old-caches).
- **The log warns when under half of the eligible markets have an outcome label** (`config.BACKTEST_OUTCOME_LABEL_WARN_FRACTION`). A list made before the August 2026 fix had labels on 1.86% of its markets. Two made after it had them on 100% (measured 2026-09-17).
- **Each file says it holds no combo markets** (`include_mve: false` in its first line, not in its path). Do not change or drop that mark: every day would be downloaded again.
- **A damaged day file found at the start is downloaded again.**
- **A day file holds one record per line (`jsonl-v1`), after a first line of facts about the file.** A day with no markets is that first line alone. `historical._DayStreamWriter` writes the files and `_day_store_iter` reads them.
- **A first line that also holds the markets is refused, and the day is downloaded again.** Read as an ordinary first line, it would pass for a day with no markets.

## Memory: never hold the markets in a list

Past runs ran out of memory again and again, each time in another step (TS-07, BS-15, SS-1). If a run stalls with no retry warnings, look at its memory before suspecting Kalshi: slow pages were caused by a full memory, not by throttling.

- **The scale:** when combo markets were still read, a 7-day window had 7.26 million eligible records of about 3,926 bytes each. That is about 28 GB on a computer with 16 GB.
- **Shorten each record as it arrives** (`historical._market_to_dict`). Never collect raw replies.
- **A worker writes its own day to disk every `config.SETTLED_FETCH_CHUNK_RECORDS` (50,000) records and returns only a count (BS-15).** One day can hold over 4 million markets. Never have workers return their records.
- **Today's markets are filtered as each page arrives and go into a temporary file** (`_FrontierSpool`). The file has no name, so a crash leaves nothing a later run could take for a full day. Never filter after the download, and never make it a list.
- **The filter handed to the fetch runs in a worker thread,** so it must be safe there. `_can_ever_enter` is, since it only computes.
- **The assembled list is read from disk one record at a time** (`historical.SettledCorpus`). Never write `list(...)`, an index or `a + [...]` around it, a stream of days or the assembly.
- **Assembly reads everything twice:** once to count and collect the events, once to write. The two reads must match, or `SettledCorpusError` stops the run and no file is published.
- **A file that goes bad while it is read stops the run** with `SettledCorpusError`. Run it again: the bad file is then downloaded anew. Never answer it with a fallback, a skipped record or a short list.
- **While a saved list is being extended, the same error does not stop the run.** It is a WARNING, no new file is published, and the old list is served as it was.
- **Known cost:** the tickers and event titles are still held in memory, and grow with the number of markets.

### The memory lines and the warning

- **The log gives the highest memory use so far** at `Peak RSS before grouping` and `Peak RSS after pair extraction`.
- **A WARNING comes above `config.BACKTEST_MARKETS_RAM_WARN` (500,000) groupable markets.** It only informs. Print only that run's own figures in it: nobody would update an old measurement in a log line. The measurements are in `config.py`'s comment beside the constant.
- **`config.BACKTEST_RECORD_BYTES_ESTIMATE` (2,700 bytes) is one record in memory.** It is not its size on disk, and it does not predict the peak.
- **Release the groupable list and the group map in the same statement.** Either one alone keeps every record alive. This lowers memory for the later steps, not the peak already reached.
- **Not done: cutting each record to the fields the backtester reads.** Do it only with a measurement: a peak of 3 GB or less, and the same `Potential pairs` count on the same list.

## The assembled market list and its file name

The name is `settled_markets_<start date>[_<prefilter tag>]_nomve.jsonl.gz`. Each part guards against serving the wrong list, and the first line of the file repeats them, so a renamed or copied file is refused.

- **Start date:** a list from a later start lacks earlier markets.
- **Prefilter tag:** a list already filtered one way must never serve another filter. The backtest's is `checkpoint-v3-mon0900-America-Los_Angeles`: `config.SETTLED_PREFILTER_CACHE_TAG`, then the entry schedule.
- **`_nomve` (DR-57):** combo markets were left out. A list without this mark was made while they were read and is almost all combos, so it is never read. Do not drop the mark: a run would be served such a list with nothing odd in its output.

**A filter and its tag are passed together.** `fetch_all_settled_markets` raises `ValueError` for one without the other.

**The pair database has its own list,** `settled_markets_2024-01-01_pair-data-v1_nomve.jsonl.gz` (`config.PAIR_DATA_PREFILTER_TAG`). It never replaces the backtest's. See [the pair database](pair-data-and-models.md#the-pair-database).

### When to change the prefilter tag

- **Give `SETTLED_PREFILTER_CACHE_TAG` a new value whenever the logic of `backtester._can_ever_enter` changes, or `CANDLESTICK_PERIOD_INTERVAL_MINUTES` does.** The filter rounds to the candle length, and the tag does not name that. Otherwise an old list is reused without a word. The next run of each start date then puts its list together again from the day files, and downloads any that are missing or expired.
- **A changed `SCHEDULED_RUN` needs no new value.** `backtester._prefilter_cache_tag()` builds the tag when it is used, from the same schedule the filter reads.
- **The check afterwards catches only one direction.** `Eligibility prefilter re-check` is a WARNING when the filter became stricter. A looser filter goes unnoticed, because the markets it would add are not in the file.

### Files nothing reads any more

These are never read and never deleted. Delete them by hand to free disk:

- `settled_markets_*.json`, the older single-document form;
- lists under the old tags `monday-eligibility-v1` and `monday-checkpoint-v2`, but only once no checkout or branch still uses that tag;
- lists without `_nomve` in their name, which hold combo markets, but only once no checkout or branch is on a version from before 2026-11-10;
- `event_titles.json` and the folder `candlesticks/`.

**Lists assembled before 2026-10-01 can lack long-lived markets.** No run reads one: every list a run reads has `_nomve` in its name, and all of those are newer.

## Cache semantics: when a saved list is served, extended or rebuilt

Every run ends at today. `historical._up_to_date_corpus` is the one place that decides what a saved list needs:

| The saved list | What happens |
|---|---|
| Assembled or extended today (UTC) | Served as it is, with no request to Kalshi |
| The same, with `--latest-data` | Extended up to the minute |
| From an earlier day | Extended: one cutoff read, then the live days from its frontier day |
| The cutoff has passed its frontier day, or moved back | Rebuilt in full |
| Dated after today, or with no assembly time, cutoff or frontier day | Rebuilt in full |
| Damaged, or its first line does not match its name | WARNING, then rebuilt in full |
| The cutoff read or the extension fails | WARNING, then served as it was |

- **Why a rebuild when the cutoff passes the frontier day:** markets the extension needs are then only in the archive, which only a full assembly reads.
- **If a full rebuild fails, the run stops.** The old list is not served in its place.
- **An extended list equals a fresh one** when the cutoff has not moved. When it moved, but not past the frontier day, the list holds the same markets, possibly in another order. It records no assembly counts, because the old partial day's part of them cannot be taken out.
- **The run always says which list it used (DR-13, DR-66).** The log's `Settled-market corpus:` line and the page's line under Period give its assembly time and cutoff. They say `served as an earlier version` when an update failed. Keep them on healthy runs too.
- **`--no-cache` still writes what it fetched,** so the next ordinary run uses it.
- **`--latest-data` cannot go with `--no-cache` (exit 2).** It brings the pair database's list up to the minute too. It replaces the file, so another backtest reading the old one in the same folder can stop with `SettledCorpusError`. Use it when no other backtest is running there.

## The eligibility prefilter gotcha: do not remove it

`backtester._can_ever_enter(m, start_date)` drops a market that no simulated trade could use. Without it, pairing is not feasible: one group of hourly crypto markets had 53,000 members, and comparing each with each ran for over an hour without ending. Past values of its tag are under [files nothing reads any more](#files-nothing-reads-any-more).

### What it keeps

- **A market stays when some entry checkpoint could reach it.** The checkpoint's date must run from the start date to the day before the market's recorded close. The candle hour that holds the checkpoint must start after the market opened (`_checkpoint_floor`). See [the entry checkpoint](backtest-entries.md#the-entry-checkpoint-gotcha-one-moment-a-week).
- **It compares moments, not dates (M8, P5).** A market opened later on the checkpoint's own Monday cannot be bought there. Comparing dates kept those, which were 30% of one saved list.
- **It must never drop what a pair needs.** It keeps exactly the markets the scan in `_find_entry` could reach. `tests/test_backtester.py::TestCanEverEnterMatchesTheScan` guards that. Run it after any change to either.
- **When in doubt, it keeps the market.** A missing or unreadable open or close time never drops one. Lists from before `open_time` was saved are therefore not cut down until rebuilt with `--no-cache`.
- **It never raises.** It runs in the fetch's workers, where an error would end the run.
- **It rests on how Kalshi behaves, not on a promise.** No candle ends at or before the start of the hour its market opened in: 0 of 952,519 candles in 3,542 markets. If one ever does, change this filter. It cannot be stricter either, since a market opened at 08:30 can have a candle at 09:00.
- **Keep the wording rule (DR-67) and `--max-horizon-days` out of it.** One saved list serves every horizon, and a wording rule here would leave markets out of the cache silently.

### Where it runs

- **During assembly,** so dropped markets are never held or saved. Day files stay complete, because every start date shares them.
- **Again in both reads of the finished list.** Keep that: it costs no extra read, and keeps the guarantee beside the pairing that needs it.

### What the log says it dropped (M9)

- `Historical endpoint: N eligible markets of M records …` and `Live endpoint: N eligible markets of M …` count each source.
- `Assembled N eligible markets of M …` gives the total.
- `Markets to analyze: …` says the filter ran during assembly and how many it rejected, or that the file recorded no count.
- `Eligibility prefilter re-check: 0 of N markets rejected` is the healthy line. Any other number is a WARNING: the filter changed without a new tag, or the file was altered.

**The rejected and settled counts are records, not markets.** A repeated market that is rejected counts each time. Telling repeats apart would mean holding every rejected ticker.

**Counting costs little.** It costs nothing measurable when about a third of the records pass the filter. When almost none pass, it adds at most about 10 seconds for 22 million records (measured September 2026).

## Only groupable markets are held (SS-1)

Most eligible markets share their question with no other market, so they can form no pair. The backtest reads the list twice and holds only the rest.

- **First read (`_index_eligible_keys`):** a hash of each market's group key. **Second read (`_materialize_groupable`):** the markets whose hash occurs at least twice.
- **Hashing is safe here.** Equal keys always have equal hashes. Two different keys with one hash can only keep an extra market, which the exact grouping then drops.
- **The two reads must see the same list,** since markets are chosen by position. A different count, order, ticker or grouping field raises `RuntimeError`.
- **`Groupable subset: materializing N of M eligible markets`** is the log line.
- **The pair database holds every eligible market instead.** It stores the contracts that share their question with no other too, so its second read hands each eligible market on (`on_eligible`), with its group key worked out again. They were 19,268 in December 2026, few enough to hold. The markets kept for pairing are the same either way.

## Today's settled markets: the open-day file

`backtest_cache/open_day/<UTC day>.json.gz` holds what has settled so far today. Only the hourly data pull writes it (`historical.save_open_day`). A backtest reads it, never writes it, and downloads only what settled since. `--no-cache` and the one-page-at-a-time fallback do not read it.

### How it is topped up

- **The download overlaps the file by one hour** (`config.DATA_PULL_OVERLAP_SECONDS`), because Kalshi can list a market some minutes after it settled. It asks from 5 minutes earlier still (`DATA_PULL_SEARCH_MARGIN_SECONDS`).
- **The download must agree with the file.** It must come newest settlement first, hold every market the file has from the overlap on, and hold none that the file has from before it. No market in the file may have lost its yes or no result since (Kalshi voided it).
- **A file that does not fit is not used:** also one that is damaged, out of order, for another day or saved with combo markets. One WARNING ends with `downloading the whole day`.
- **A clearly short reply never replaces a good file.** A pull whose whole-day download holds under 90% of the file's markets (`DATA_PULL_MIN_KEPT_SHARE`) fails with exit 1, and the old file stays. Only a pull checks this. A backtest uses what it downloaded.
- **Nothing settled yet, no file.** That is normal just after midnight UTC.
- **It does not matter who saved it or whether pulls are still on.** `historical.py` never reads `HOURLY_DATA_PULL_ENABLED`.

### Four known limits

With the file, a backtest's list is the same as without it, except in these cases. Each lasts until the finished day is read:

1. **A market listed over an hour after it settled** is missing from today's part.
2. **A result corrected, or a market voided, without a new settlement time** keeps its old result, if it settled before the overlap.
3. **A pull made while the computer's clock was over an hour fast** can leave a gap in today's part once that time has passed.
4. **A short reply from Kalshi** goes unnoticed when there is no earlier file to compare, or when under a tenth of the markets are missing.

## The hourly data pull

`python3 -m kalshi_betting.data_pull` saves settled markets between backtests, so the next one downloads less. It is off (`config.HOURLY_DATA_PULL_ENABLED`), and by hand it needs `--ignore-setting`. How it is kept away from live runs is in [the scheduler notes](scheduler-and-credentials.md#the-scheduler-can-start-a-data-pull). This section covers what it saves.

- **What it does, in order:** it saves each of the last 3 finished UTC days with no usable file, tops up today's file, then deletes the open-day files of finished days. It saves no prices.
- **It writes in its own checkout's `backtest_cache/`.** Only a backtest run from the same folder benefits.
- **A day is finished 6 hours after it ends** (`DATA_PULL_DAY_SETTLE_SECONDS`), because a saved day is never downloaded again.
- **What settles that late is lost:** a market listed after those 6 hours is missing from every later backtest. A later correction or void keeps the old result, unless it carries a new settlement time. Then the market is in two files, and the newer day's copy is used.
- **It never saves a finished day with no markets,** nor one with under 90% of what its own open-day file holds. It exits 1 and the next pull asks again.
- **A finished day that keeps failing also holds up today's file,** since finished days come first, until it is more than 3 days old.
- **A gap over 3 days is left to the next backtest.**
- **A backtest has no such guards.** It saves a finished day as Kalshi sent it, even one that ended a minute ago.
- **It has no fallback.** A reply that ignores the requested time window is an error.
- **Its log compares the newest settlement with the moment the download began,** which shows how far behind Kalshi's list runs.

## Two programs can save at once

A pull and a backtest share `backtest_cache/` with no lock between them. These rules keep them apart:

- **Temporary file names carry the process number** (`historical._temporary_path`), so neither writes into the other's copy.
- **The first usable file of a finished day stays** (`_DayStreamWriter.commit_unless_saved`). Replacing it under a backtest that is reading it could stop that backtest.
- **Every file appears whole or not at all.** It is written under a temporary name, then renamed.
- **Temporary files over a day old are deleted** by both programs, but only those with this module's names, and never one whose process still runs.

## Price candles

A candle is one hour of a market's prices. `historical.fetch_candlesticks` gets them, one file per market: `backtest_cache/candlesticks_v3/<ticker>.json.gz`.

### Always hourly

- **Never ask for daily candles.** Kalshi makes a daily candle only for a market that is open across a midnight UTC. Most markets are not, so they would have no prices at all, and the backtest no trades.
- **One request covers at most 5,000 candles,** about 208 days of hours or 3.5 days of minutes (`config.CANDLESTICK_MAX_CANDLES_PER_REQUEST`). A longer one gives HTTP 400, so long windows are split. If one part fails, the whole market has no candles and nothing is saved.
- **The dollar price is in `yes_ask.close`.** The reader prefers the older `close_dollars` when it is there.

### Two endpoints, so prices run through today

- **The archive answers 404 for a market that settled after the cutoff.** Those are at `/series/{series}/markets/{ticker}/candlesticks` on the live API.
- **The market's settlement time picks which is asked first.** A 404 asks the other for the whole window, so a moved cutoff costs a request, never a price.
- **The series must be the literal start of the event ticker** (`historical.series_ticker`), never `scanner.event_series`, which treats all combo series as one.
- **Any other failure, or 404 from both, gives no candles and saves nothing.** The market is asked again on every run. Saving the empty answer would hide the market for 24 hours at a time, even once its data arrives.
- **Not measured:** the live endpoint's limit per request (5,000 is assumed), and whether it serves a settled market's whole history.

### One-minute prices

Kalshi also serves one price a minute (`period_interval=1`), on both endpoints and back to the pair database's first contracts. Only [the volatilities](pair-data-and-models.md#volatility-from-one-minute-prices) are made from them: the pair database's step downloads them, and a live run whose model reads those columns asks for the last 30 days'.

- **A record exists only for a minute in which something changed,** about 9 for each hour that has an hourly record. Never read a missing minute as a missing price.
- **They have a folder of their own,** `backtest_cache/candlesticks_1m_v1/`, one file per market with six fields a record (`config.MINUTE_CANDLE_CACHE_FIELDS_VERSION`). No hourly file is read or changed.
- **The download follows the hourly one** (`backtester._fill_minute_candles`), for every market that got hourly prices and over its whole life. A market is saved whole or not at all, and each that failed gets one more try. A stopped run carries on where it left off.
- **It is a very large first download:** about 287,000 requests, since a market open for a year takes about 106. About 43,000 of them are for the contracts in pairs, which come first. At the 19 requests a second a run has logged, that is 4 to 5 hours; allow 4 to 8 (an estimate), and a few GB of disk. Later runs ask only for new markets.
- **Live selling and trimming never ask for them.** They read hourly prices only.

### When a saved candle file is reused

- **`--no-cache` reads no saved candle file.** It downloads again the candles of every market in a pair for the backtest, and of every contract, in a pair or not, for the pair database (its one-minute prices too), and saves them for the next run.
- **Its window must cover the request,** and its candle length and `config.CANDLESTICK_CACHE_FIELDS_VERSION` must match. Otherwise it is fetched again.
- **An unreadable file is fetched again.** An empty one is trusted for 24 hours.
- **A request starts at the market's own opening hour** when that is later than the start date (`backtester._candle_window_open`), so different start dates can share a file.
- **A wider file changes no result.** Every request keeps only the candles that end inside its own window, both ends included (`backtester._candles_in_window`). Without that, a backtest's result would depend on what an earlier run had saved.
- **Both of Kalshi's candle endpoints return both ends of a window.** Kalshi documents this for neither. It was measured on 17 December 2026: on the archive from four saved files, on the live endpoint by asking for four settled markets.
- **The depth model always downloads its candles,** and reads no saved file.

### Fetching in parallel

- **`backtester._fetch_candles_parallel` uses 8 threads** (`config.CANDLESTICK_FETCH_MAX_WORKERS`), each with a 0.15-second pause after a request.
- **Each market has its own file.** Never add a fetch whose file two workers share: they would write over each other's temporary copy.
- **Let a worker's error stop the run.** Network failures already come back as "no candles", so anything else is a fault in the code. Never turn it into "this market has no prices".
- **`Candlestick fetch: N of M tickers returned no candles`** is the one line that counts the failures.

## Event titles (DR-51)

`historical._load_or_build_event_titles` finds the event title of every market, which is part of [how markets are grouped](time-series-pairing.md#the-outcome-label-keeps-strikes-apart-dr-01). It asks the bulk listings first, then makes one request per event left over.

### The work is bounded and logged

- **At most 5,000 single lookups a run** (`config.EVENT_TITLE_FALLBACK_MAX_LOOKUPS`), in 8 threads with a 0.15-second pause. Without a limit this phase ran for hours with nothing in the log: a 21-day window left 289,235 events. Never remove the limit without another bound.
- **When there are more, only non-combo events are looked up,** those never answered first. A missing title can change which non-combo markets pair (TS-11). For combos no such effect was measured.
- **An event over the limit is not looked up and nothing is stored for it,** so a later run tries it again.
- **A put-off non-combo event is a WARNING.** Combos alone are INFO, so that the WARNING keeps its meaning.
- **A bulk listing stops after 50 pages in a row that resolve nothing** (`EVENT_TITLE_LISTING_MAX_BARREN_PAGES`).
- **Keep the phase's progress lines and its closing count** (DR-42). A silent phase looks like a hang.
- **The pause does not rule out HTTP 429** (too many requests). Those are retried.

### The saved titles

`backtest_cache/event_titles_v2.json` builds up across runs.

- **It holds only real answers:** a title, or an empty one for a failed lookup or an event Kalshi lists without a title.
- **An event stored with an empty title is not looked up again,** even if the lookup only failed once. A run with `--no-cache` asks again, within the limit above.
- **It is always merged, never replaced.** A new empty answer never overwrites a title, and `--no-cache` adds to the file.
- **A run gets the merged titles, not only its own (TS-11).** Otherwise a title on disk would be lost whenever the limit skipped its event, and unrelated markets would group by a bare title.
- **A file that cannot be read is left alone** and nothing is written that run, since the titles in it were not seen. A file with bad content is replaced, with a WARNING.

## The feasibility check uses UTC dates (TS-13)

Before downloading anything, `backtester._prepare_candidates` checks that an entry checkpoint exists between the start date and today. If there is none, it logs a WARNING and the result is empty.

- **Today is `datetime.now(UTC).date()`, never `date.today()`.** The local date lags in America, so a window whose only Monday is today in UTC would be called impossible.
- **The equity curve and the printed period use UTC too,** or they would name days the run did not simulate.
- **In a test, freeze `backtester.datetime.now`.**

## Log a failed request in one line (TS-02)

- **Never log a Kalshi SDK error whole where it can happen once per market or per order.** Its text is about 900 bytes on five lines, with every HTTP header. One backtest's candle failures filled the log and pushed out 419 MB of earlier history.
- **Use the one-line forms:** `historical._exception_summary` in the fetch, `_http.api_error_summary` in the trading code.
- **Exceptions:** an unexpected crash in `execute_trades` or `sell_positions` keeps its full trace.
