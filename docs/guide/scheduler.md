# Scheduler daemon

The scheduler is a program that keeps running and starts a real-money run of the bot every hour. This page says when it trades, how to stop it, what it does after a missed or failed run, and what each exit code means. [README.md](../../README.md) is the overview of the whole guide.

## In this file

- [Start it](#start-it)
- [Stop it](#stop-it)
- [What each run trades](#what-each-run-trades)
- [Run times and the computer's clock](#run-times-and-the-computers-clock)
- [Missed runs and catch-up](#missed-runs-and-catch-up)
- [Runs that scan nothing](#runs-that-scan-nothing)
- [Long and hung runs](#long-and-hung-runs)
- [One real-money run at a time](#one-real-money-run-at-a-time)
- [Exit codes](#exit-codes)
- [Logs and records](#logs-and-records)
- [Run from cron instead](#run-from-cron-instead)
- [Hourly data pull](#hourly-data-pull)

## Start it

> **Starting the scheduler can trade real money at once.** When it starts, it looks for a record of a run at the latest run time. If there is none, it starts a real-money run immediately instead of waiting for the next hour. That is the case on a first start, when `scheduler_state.json` does not exist yet, and on any restart after a run time passed while the scheduler was down.

1. [Save the live defaults](live-trading.md#save-the-live-defaults-do-this-first-after-upgrading) in the checkout (the copy of the repository) the scheduler will run from. Without them, every run stops with exit code `2` before trading.
2. See what a run would do now, without sending orders:

   ```bash
   python3 -m kalshi_betting.main --mode prod --dry-run
   ```

   Exit code `0` is normal. `30` means the check itself scanned nothing, not that there was nothing to buy. `2` means the live defaults, or the model file they name, cannot be used.
3. Start the scheduler from the repository root:

   ```bash
   python3 -m kalshi_betting.scheduler
   ```

The dashboard's **Scheduler** tab does the same with its **Start scheduler** button, which places real orders. The button is not offered while a scheduler is running, while no live defaults are saved or the saved file is refused, or while the saved model file fails its checks; the tab says which. If the tab warns that an earlier run needs a person to check it, read that run's result, then tick the box before you press the button. The tab also lists the latest 168 scheduled runs, about a week, with each one's date, time and trades.

- **One per machine:** a second scheduler stops with exit code `1` and names the one already running.
- **No dry-run or dev mode:** every run it starts trades real money.
- **Flags:** the command takes only `--log-file-only`, which logs to `kalshi_scheduler.log` and nothing to the screen (the Scheduler tab starts it this way), and `--help`. Anything else, such as a mistyped `--dry-run`, stops it with exit code `2` before anything runs.

## Stop it

Press Ctrl-C in its terminal, close that terminal, or run `kill <process id>`. The Scheduler tab shows the `kill` command. Closing the dashboard does not stop the scheduler, and neither does closing the terminal of one started with `nohup`.

- **Between runs**, it stops at once, with exit code `0`.
- **During a run**, it waits for that run to finish, records it, and then stops with exit code `0`. It logs a WARNING with the run's process id. Do not stop that process by hand: a run stopped between a pair's two orders can leave the account holding only one of them.
- **`kill -9` and `Ctrl-\`** end the scheduler at once. A run in progress then carries on unwatched, and its record keeps no finish time. A restarted scheduler counts that run as done.

## What each run trades

Every scheduled run trades exactly the saved live defaults, in the `live_defaults.json` of the checkout the scheduler runs from (see [Live trading toggles](live-trading.md#live-trading-toggles)). Defaults saved in another checkout or worktree do not count. Save them with a dashboard started from the same folder.

- **No usable defaults:** when none are saved, or the file is refused, every run stops with exit code `2`. The scheduler logs an ERROR as soon as it starts, naming the fix. A refused file must be fixed, or deleted before new defaults can be saved.
- **Model based trading:** when the saved defaults use a trained model, every scheduled run trades real money at that model's forecasts, and the scheduler names the model in its log as it starts. If the model file cannot be used, every run stops with exit code `2` before contacting Kalshi. Train the models again and save the defaults with the new file, or turn Model based trading off. The scheduler logs an ERROR as it starts, except for a model trained before an update of the bot that changed the pair database's format. Then only the runs say so, under `Job failed (exit 2)` in `kalshi_scheduler.log`. See [Turn on model trading](live-trading.md#turn-on-model-trading).

## Run times and the computer's clock

Runs start every hour on the hour from 01:00 to 23:00 Pacific time. Midnight is left out because Kalshi's nightly maintenance is around 00:30 Pacific. To change the times, edit `SCHEDULER_RUN_TIMES` in `config.py`. The backtest does not follow them: it enters trades once a week, on Monday at 09:00 Pacific, so it does not replay the scheduler's runs one for one.

**Keep the computer's time zone set to America/Los_Angeles.** The scheduler fires on the computer's own clock, so on another zone the bot would trade at hours nobody set. It checks for this and skips runs rather than trade at the wrong time:

- **At start**, it checks the next two years of runs and logs a CRITICAL line for the first one that the clock would start at the wrong moment. A zone with the same rules under another name, such as `US/Pacific`, passes.
- **About once a minute between runs, and before each run**, it checks the runs of that day and the next. While one of them is off, or the clock cannot be checked, every run is skipped with a CRITICAL line, and nothing is started or recorded.
- **Once the zone is set back**, runs go ahead from the next run time. A run time that passed while the zone was wrong comes due again the next day.
- **If the computer is already on Pacific time and runs are still skipped**, the operating system and Python hold different versions of the time-zone rules. The CRITICAL line names both; update the older one.

**One CRITICAL line is expected at every start.** On the spring clock-change day the clock jumps from 02:00 to 03:00, so the 02:00 run cannot happen that day, and the two-year check always finds it. On that day the 02:00 and 03:00 runs come due together, and the bot runs once, at 03:00. The day's other runs are as usual. On the autumn day, when 01:00 comes twice, the bot runs once at that hour.

## Missed runs and catch-up

The scheduler records each run in `scheduler_state.json` before it starts it, and adds how it ended afterwards. It starts at most one run for each run time.

- **The scheduler was down at the latest run time:** it starts a catch-up run as soon as it is started again. Only the latest run time is caught up, never earlier ones.
- **A run time comes while the catch-up run is still going:** that run starts as soon as the catch-up ends.
- **The Mac slept through run times:** one run starts when it wakes, however many it slept through.
- **A run failed:** it counts as done and is not repeated. The next hourly run is the next try. This includes a run that could not be started and one stopped at the time limit.
- **`scheduler_state.json` is damaged:** a file that cannot be read counts as no record, so a start runs the bot at once. A bad retry count or exit code in it is ignored with a WARNING. A run time edited by hand to carry a time zone counts as recorded, with an ERROR, so it starts no catch-up run. A recorded run time that is later than now stops every ordinary run until then.

If the scheduler itself fails while handling a run, for example because it cannot write that record, it logs the error, gives up on that run time and waits for the next one. A run whose record cannot be written first is never started.

## Runs that scan nothing

Exit code `30` means a run scanned nothing: every section of the exchange was closed for trading, as during maintenance, or Kalshi returned no markets. The scheduler logs an ERROR, and `kalshi_arb.log` says which it was. The next hourly run is the retry.

If you space the runs further apart, set `SCHEDULER_BLIND_MAX_RETRIES` in `config.py` above its default of 0. The scheduler then repeats such a run after an hour (`SCHEDULER_BLIND_RETRY_SECONDS`), at most that many times, and also repeats it when it is restarted. Choose a number whose retries end before the next run time.

## Long and hung runs

The scheduler stops a run once it has run for four hours (`SCHEDULER_JOB_TIMEOUT_SECONDS`). Only the time the computer is awake counts, so on the wall clock a run can last longer.

**The stop comes wherever the run is, even between a pair's two orders**, so check the account after a `Job killed after …` ERROR.

While one run is going, the scheduler starts no other. If run times pass meanwhile, one run starts once it ends, for the latest of them, and the others are dropped.

## One real-money run at a time

Two real-money runs at once would each size on the whole balance, could buy the same pair, and would confuse each other's reading of whether an order filled. So a production run that sends orders first takes a lock, `~/.kalshi_betting/live_run.lock` in your home folder, and keeps it until it ends. Every checkout and worktree on the machine shares it. Runs on another computer are not covered.

- **The lock is taken:** the new run waits up to 2 seconds, then stops with exit code `50` without contacting Kalshi. The scheduler does not retry it, so that hour's sales and purchases are left to the next run.
- **The lock file cannot be made or opened:** the run crashes with exit code `1`, and nothing is sent.
- **Dry runs and dev runs** send no orders, so they neither take the lock nor wait for it.
- **The V2 probe** takes the same lock for each step. It stops with exit code `2` while a live run is going, and a scheduled run that starts during a probe stops with `50`.
- **The dashboard** disables Confirm and trade while another run holds the lock, and names that run (see [Trade from the browser](live-trading.md#trade-from-the-browser)).

The lock is freed however its holder ends, a crash included. Only a run that is still alive but hung, or a probe waiting for an answer, can hold it for long:

- **A probe is waiting:** finish it in its terminal, and answer yes at its close or sale prompt. Stopping it there leaves 0.01 contracts open.
- **A run has held the lock for over four hours, or its start is not recorded:** the scheduler logs an ERROR instead of a WARNING. The run may be hung, and every scheduled run will stop the same way until it ends. Check the account on the Kalshi website before you stop it.
- **Several runs in a row exit `50`:** what is in the way was not started by this scheduler. It is a run started by hand or from the dashboard, a V2 probe, or a run left going by a scheduler that was ended with `kill -9`. The log line names its process.

## Exit codes

A run's exit code is the only thing the scheduler knows about what happened in it.

| Code | Meaning | In the scheduler's log |
|---|---|---|
| `0` | Finished, whether or not it found a pair to buy | INFO |
| `10` | Skipped: the portfolio value was below $50 | WARNING |
| `20` | **A person must check the account and `trade_log.xlsx`** | ERROR |
| `30` | Nothing was scanned | ERROR |
| `40` | No pair was bought: the run could not tell what the account already holds | ERROR |
| `50` | Another real-money run, or the V2 probe, was going | WARNING, or ERROR if it may be hung |
| `2` | The run refused to start: a setting or a file cannot be used | ERROR, with the reason |
| `1` | The run crashed | ERROR, with the crash message |

- **`1`:** the crash can come after orders were sent, so check the account and `kalshi_arb.log`.
- **`10`:** the portfolio value is the cash plus Kalshi's value of the open positions, or the cash alone when that value cannot be read or trusted. Cash alone below $50 only logs a WARNING, and the run goes on.
- **`20`:** one of these happened. The scheduler only logs an ERROR and trades again at its next run time, so [stop it](#stop-it) until you have checked the account.
  - The first half of a pair could not be closed after the second half did not fill (`rollback_failed`).
  - The outcome of a trade or a sale is not known (`manual_review`).
  - A sale left a pair uneven (`unbalanced`).
  - A move of cash between two sections (shards) of the exchange was not confirmed: Kalshi accepted it without a transfer ID, or it was not seen to arrive in time. The money may still be on its way, so check each shard's cash on the Kalshi website.
- **`30`:** see [Runs that scan nothing](#runs-that-scan-nothing).
- **`40`:** a held market could not be identified, or Kalshi's list of positions was cut short or showed fewer contracts than its value of the positions needs, or, after the run's sales, the account held a market it did not hold at the start. An ERROR in `kalshi_arb.log` says which. A run that also needs a person to check something exits `20` instead.
- **`50`:** see [One real-money run at a time](#one-real-money-run-at-a-time).
- **`2`:** a scheduled run gives this code when no live defaults are saved, the saved file is refused, the saved model file cannot be used, or `ORDER_API_VERSION` in `config.py` is not `"v2"`. A run started by hand also gives it for a bad flag. `kalshi_arb.log` records nothing; the reason is in `kalshi_scheduler.log` under `Job failed (exit 2)`.

## Logs and records

- **`kalshi_scheduler.log`:** the scheduler's own log, also shown on the screen.
- **`kalshi_arb.log`:** what each run did.
- **`scheduler_state.json`:** the latest run time the scheduler has started a run for, and how that run ended.
- **`scheduled_runs/`:** one small record and one result file for each run, which the Scheduler tab lists. They hold balances and trades, so do not share them.

## Run from cron instead

When it starts, the scheduler logs lines you can paste into `crontab -e` to run the bot at the same times without it. Cron makes none of the scheduler's checks: no clock check, no record of each run, and no catch-up run. Cron also goes by the computer's own clock, so on another time zone it trades at the wrong hours and nothing warns you. Each run's output goes to `kalshi_cron.log`, which nothing trims.

If the path of the project or of Python holds a line break or a backslash, a crontab line cannot be written for it. The scheduler then logs a WARNING instead.

## Hourly data pull

After a live run that ends with exit code `0`, the scheduler can start a small separate program that saves the markets settled since it last ran, so a later backtest has less to download. It places no trades and only reads from Kalshi. **It is off by default.**

Each pull saves any of the last three finished days not on disk yet, once a day has been over for six hours, and brings the file of today's markets up to date. A backtest run from the same checkout uses both without being told to. A pull saves no price history.

### Turn it on or off

1. Make sure no backtest is running or waiting to be continued. Building a results page checks whether `config.py` changed: a running backtest may then finish more slowly, without its worker processes, and one that stopped partway starts over.
2. Set `HOURLY_DATA_PULL_ENABLED` in `config.py` to `True` (on) or `False` (off), in the checkout the scheduler runs from.
3. Restart the scheduler soon after a live run has finished. Restarted later, it can [start a real-money run at once](#start-it).
4. Restart the dashboard's servers too: `./start_dashboard.sh` does not reopen a defaults server that was started before the code changed.

Each pull also reads the setting itself, so once it is off the next pull does nothing.

### It cannot hold up trading

- **Order:** it starts only after the live run is recorded, and runs at a low priority.
- **When a live run starts:** it stops before its next request to Kalshi. A request already waiting for a reply can take about 20 seconds more.
- **Time limit:** it stops itself after 10 minutes. The files it finished stay, and the next pull carries on from them.
- **A bad reply from Kalshi:** when a day's list holds clearly fewer markets than were saved before, or a finished day comes back empty, the pull fails and what was saved stays.
- **Failure:** a pull that cannot start, fails or gets stuck is a WARNING in `kalshi_scheduler.log` and changes nothing about the live runs.

Its own log is `kalshi_data_pull.log`. To run one pull by hand, whatever the setting says:

```bash
python3 -m kalshi_betting.data_pull --ignore-setting
```
