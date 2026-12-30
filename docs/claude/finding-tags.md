# Finding tags with no page of their own

Code comments and tests cite recorded findings by a short tag, such as DR-74 or SW-13. Most tags are explained where their rule lives: `grep -rn "DR-74" docs/claude` finds the place. This page explains the ones no other page does. Each line says what the code does now.

## In this file

- [Orders and account reads](#orders-and-account-reads)
- [Order books and market reads](#order-books-and-market-reads)
- [Backtest data and caches](#backtest-data-and-caches)
- [Backtest rules](#backtest-rules)
- [Logs, workbooks and pages](#logs-workbooks-and-pages)
- [Command line and scheduler](#command-line-and-scheduler)

## Orders and account reads

- **BS-01:** an order whose reply is unclear is judged by how far the account's position moved across that order, never by what the account holds (`trader._unclear_leg_reading`).
- **BS-04:** the position read (`trader._position_count`) only reads, so it is retried. An order never is.
- **BS-10:** the balance is read from the raw reply (`auth.read_shard_balances`), not through the SDK's own model, which can crash on a live reply.
- **BS-19:** `dev_api_key` in `secrets.json` is optional. Without it the sandbox uses the production key's ID.
- **TS-23:** the log says "Pair order (NO leg first ...)", never "Batch order": the two legs are sent one after the other, because Kalshi has no batch endpoint.
- **TS-30:** the V2 probe's transfer step asks once, before the first transfer. It does not ask again before sending the cent back, because stopping there would leave it on the other shard.

## Order books and market reads

- **BS-12 and TS-28:** an order book whose prices came in whole cents could be read as an empty book, with nothing in the log. Any reply but the current one is now refused with a warning that names its keys (`scanner._fetch_orderbook`), so a change of form never looks like an empty book.
- **BS-13:** a long market read logs its progress every `config.SCANNER_PROGRESS_LOG_EVERY_PAGES` pages, so it cannot be mistaken for a hang.
- **BS-28:** a book whose side is present but null has no resting orders. It is not a reply with unknown keys.
- **TS-24:** `--max-horizon-days` logs how many markets it kept, so a change in the number of pairs can be traced to it.

## Backtest data and caches

- **BS-02:** the settled-market archive is ordered by creation time, so one page of old markets does not prove the rest are too old. The one-page-at-a-time walk stops only after `config.ARCHIVE_MAX_BARREN_PAGES` pages in a row with nothing useful.
- **BS-08:** a cache file is written under a temporary name and then renamed (`historical._save_json_cache`). One that cannot be read counts as missing.
- **BS-09:** the saved event titles build up across runs, and `--no-cache` adds to them. It never wipes them.
- **BS-15:** each day of settled markets is written to disk in chunks, so a worker never holds a whole day in memory.
- **BS-22:** both event listings ask for `config.MARKET_PAGE_SIZE` records a page.
- **BS-23:** a price candle that cannot be read is dropped with a warning that counts them.
- **BS-32:** saved days that the archive now serves are removed from `live_days/`. In dev mode `--dry-run` changes nothing, since dev never sends an order; the run says so.
- **TS-26:** the form a day file is saved in: one record per line. A file that is one whole document is not read, and its day is downloaded again.

## Backtest rules

- **BS-06:** the backtest sizes a trade exactly as the live sizer does, including fitting it to the budget.
- **BS-07:** a market with an unreadable close time gets no candles and a warning. It does not stop the run.
- **BS-24:** a ticker is blocked only while a trade on it is open, as in a live run.

## Logs, workbooks and pages

- **BS-18:** `trade_log.xlsx` is written under a file lock. If the lock stays busy, the rows go to a separate timestamped workbook, so none are lost.
- **BS-20:** text from Kalshi is escaped before it goes into a page.
- **BS-25:** the live, backtest and scheduler logs rotate: 5 MB, 20 MB and 5 MB a file, with three older files kept.
- **BS-26:** the function that writes a workbook or page logs that it did. Its caller does not log it again.
- **BS-27:** a fetch slower than 0.1 day files a minute shows a rate that is not rounded to 0.0.
- **BS-30:** the largest-drawdown figure copes with an empty equity curve.
- **TS-18:** a fallback or simulation workbook never overwrites another one, even when two runs finish in the same second.
- **TS-29:** with few trades, the dashboard's best and worst trade tables may show the same trade. The owner chose to keep it that way.

## Command line and scheduler

- **BS-14:** the exit code is how the scheduler learns what a run did (`config.EXIT_*`; the full list is in `key-patterns/code-rules.md`).
- **BS-16:** when a run times out, the scheduler logs what it printed on both output streams, as text.
- **BS-17:** when it starts, the scheduler runs a slot it missed, at once.
- **BS-31:** a run that cannot be started at all gets its own error line.
- **TS-19:** `--sandbox-balance` does nothing in production, and the run warns when it is given there.
