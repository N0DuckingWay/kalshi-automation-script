# The scheduler, the hourly data pull and the API keys

What someone changing `scheduler.py`, `data_pull.py` or `auth.py` must not break. The scheduler starts runs that trade real money, so a mistake here can trade twice, or stop trading without a word. To run, stop or set up the scheduler, read [the scheduler guide](../../guide/scheduler.md).

## In this file

- [Every job goes through the job guard (DR-59)](#every-job-goes-through-the-job-guard-dr-59)
- [Run times and the computer's clock](#run-times-and-the-computers-clock)
- [One run per time slot (BS-17)](#one-run-per-time-slot-bs-17)
- [What the scheduler does with a run's exit code](#what-the-scheduler-does-with-a-runs-exit-code)
- [The time limit on a run](#the-time-limit-on-a-run)
- [Stopping the scheduler](#stopping-the-scheduler)
- [Locks](#locks)
- [Log files](#log-files)
- [The scheduler can start a data pull](#the-scheduler-can-start-a-data-pull)
- [KalshiClient monkey-patch pattern](#kalshiclient-monkey-patch-pattern)
- [How the API keys are found](#how-the-api-keys-are-found)
- [What dev mode leaves out](#what-dev-mode-leaves-out)

## Every job goes through the job guard (DR-59)

**Register every scheduled job through `scheduler._guarded_job`.** The `schedule` library works out a job's next time only after the job returns. A job that raises an error therefore stays overdue and runs again at the next check, 60 seconds later. For a real-money run, that means one run a minute until the fault clears.

- **The run jobs** are registered in `main()` as `job.do(_guarded_job, run_job)`. Never give them `on_error=schedule.CancelJob`: one error would end all later runs at that hour.
- **The retry of a run that scanned nothing** is registered with `on_error=schedule.CancelJob`. It is meant to run once, and without this a retry that raises would never be removed.
- **Keep the guard at the registration, not inside a helper.** There it covers every way out of a job, including errors nobody thought of.
- **`_save_state()` must keep raising when it cannot write.** The slot is recorded before the run is started, so a failed write stops a run that would have no record.
- **A stop request is not caught** (`KeyboardInterrupt`, `SystemExit`), so the daemon can still be stopped.
- **A job function cannot have its own `on_error` argument:** the guard would take it.

**The cost:** an error gives up that slot, and the next run is at the next run time. A restart runs the slot again only if it was never recorded. A retry that raises ends the retries for that slot. The log says `Scheduled job … raised — this attempt is abandoned; the daemon keeps polling.`

`tests/test_scheduler.py::TestStartupOrder::test_the_run_jobs_are_registered_when_the_catch_up_runs` reads the real `main()`, so keep it. A test that calls `scheduler.main()` must replace what starts a run, because the real one can start a real-money run.

## Run times and the computer's clock

The run times are `config.SCHEDULER_RUN_TIMES`: every hour from 01:00 to 23:00, Pacific time. Midnight is left out because Kalshi's nightly maintenance falls at about 00:30. `config.SCHEDULED_RUN` (Monday 09:00) is something else: the backtest's weekly entry time and the zone of the bot's own clock.

- **Jobs fire on the computer's own clock. Never pass a time zone to `.at()`.** The library reads zones through `pytz`, whose table for Los Angeles has no summer time after 2037.
- **So the computer must be set to Pacific time, and two checks test it:**
  - `_host_clock_realises_run` looks two years ahead when the scheduler starts, and only logs.
  - `_host_clock_keeps_runs` looks at today and tomorrow, at every check and before every run. If the clock is wrong, or cannot be checked, it logs a CRITICAL, starts nothing and records nothing.
- **A CRITICAL about 02:00 at every start is expected.** The clock skips that hour on one spring day, and the two-year check always finds it. On that day one run covers 02:00 and 03:00. On the autumn day, the repeated 01:00 runs once.
- **The two sides of the check are updated separately.** One is the operating system's zone rules, the other the zone files Python reads. If only one has a new rule, a correctly set computer fails the check and skips every run. The log line says where each comes from (`_zone_sources`). Update the older one, with a system update or `conda update tzdata`. If the line says the computer is on another zone, set its zone instead. **Never turn the check off.**

In tests, the `_host_clock_gate` fixture skips the check. Use `real_host_clock_gate` to test it, and `shipped_schedule` to test the real run times.

## One run per time slot (BS-17)

`scheduler_state.json` holds one record: the latest slot, when its run started and ended, its exit code and its retries.

- **The slot is claimed before the run starts, and completed when the run ends, is killed at the time limit or cannot be started.** So a slot that started a run always has a record, even after a crash.
- **A slot already on record is not run again** (`_slot_already_run`). When the computer sleeps through several run times, the overdue jobs lead to one run.
- **The scheduler catches up only when it starts** (`_maybe_catch_up`). It runs the latest slot if that has no record. A slot whose run failed counts as done.
- **Register the jobs before the catch-up run.** A run time that passes during the catch-up then still fires after it.
- **A state file that cannot be read counts as no record,** so the catch-up starts a run. A bad retry count reads as 0, and a bad exit code as unknown (DR-24).
- **A recorded slot with a time zone (a hand edit) counts as a recorded run,** with an ERROR, so no catch-up run starts from it.
- **A recorded slot later than now stops ordinary runs until that time,** for example after the clock was set back.

**A run that scanned nothing (exit 30) has a retry, switched off.** `SCHEDULER_BLIND_MAX_RETRIES` is 0, because the next hourly run is the retry. A retry chain would put a second run in the same hour. If you space the runs out and turn it on, the whole chain must end before the next run time. A chain begun by a catch-up can still cross one, because it starts at no fixed hour. `TestOneRunSchedule::test_the_blind_retries_end_before_the_next_run` checks this.

## What the scheduler does with a run's exit code

`run_job` turns the exit code into a log line. [The exit codes page](../key-patterns/code-rules.md#exit-codes) has the full table.

- **Exit 20 does not stop the scheduler.** A person must check a trade, a sale or a transfer, but the scheduler only logs an ERROR and **trades again at the next run time**. To hold trading while you look, [stop the scheduler](../../guide/scheduler.md#stop-it).
- **No exit code stops it, and every one uses up the slot,** errors (1) and refusals (2) included. Only exit 30 can run again for the same slot, and only with retries turned on (they are off).
- **Exit 40** (the run could not tell what it holds) is an ERROR, since the same fault can stop all buying run after run.
- **Only exit 0 can start a [data pull](#the-scheduler-can-start-a-data-pull).**
- **Exit 50** (another real-money run or the V2 probe holds the lock) is a WARNING naming the holder. It is an ERROR when the holder has run for over 4 hours or its start is unknown. Several in a row mean a run this scheduler did not start may be stuck.
- **At the start, `_check_live_defaults` logs an ERROR** when the saved live settings are missing or refused, or the model file they name fails its check (`config.check_model_pin`), because every run would then exit 2. It says nothing about a model trained on a pair database of another format. That passes the check, and [only the runs refuse it](pair-data-and-models.md#checking-a-model-file).

## The time limit on a run

**A run is killed after 4 hours of the computer's awake time** (`SCHEDULER_JOB_TIMEOUT_SECONDS`, counted with `time.monotonic`). A hung run would otherwise block the scheduler for good. The log says `Job killed after …`.

- **The kill can land between a pair's two orders** and leave one leg unhedged. Keep the limit well above the slowest healthy run.
- **No other run starts while one is going.** Run times that pass meanwhile lead to one run afterwards.

## Stopping the scheduler

**A stop request during a run waits for the run to end.** Ctrl-C, SIGTERM and SIGHUP are held by `_HeldStops` while `run_job` works. The run finishes and is recorded, and then the scheduler exits 0.

- **Why:** a stop passed on at once could kill a run between a pair's two orders. For the same reason each run is started in its own session, so a Ctrl-C in the terminal does not reach it.
- **Within a second, a WARNING names the process being waited for.** A stop that arrives before the slot is claimed starts nothing.
- **An error while a stop is held is logged,** and the stop still goes through.
- **SIGHUP is left alone when it was already ignored,** which is what `nohup` does.
- **SIGKILL and SIGQUIT are not held.** The run carries on with nobody watching it, and its slot stays claimed with no exit code.
- **`_HeldStops` works only in the main thread,** as Python's signal handling requires.

## Locks

| Lock | Held by | If it is taken |
|---|---|---|
| `~/.kalshi_betting/live_run.lock` | A real-money run, or the V2 probe | A run waits 2 seconds, then exits 50. The probe exits 2 |
| `~/.kalshi_betting/scheduler.lock` | The scheduler, for as long as it lives | A second scheduler exits 1 |
| `backtest_cache/.data_pull.lock` | A data pull | A second pull in this checkout does nothing and exits 0 |

- **The first two must never move under the project folder.** Every checkout trades the same account, so all must share them. Otherwise two real-money runs, or two schedulers, could trade at once.
- **A lock file that cannot be made or opened is exit 1, never 50.** 50 would wrongly say that another run is trading.
- **The operating system frees a lock when its process ends,** crashes included (`run_lock.py`). Only a process still alive can hold one for long. What the file says about the holder is for messages only.

## Log files

- **The scheduler writes to `kalshi_scheduler.log`, never to `kalshi_arb.log`.** Each run it starts rotates `kalshi_arb.log`, and two processes rotating one file lose lines.
- **A run started by cron needs a file of its own as well,** such as `kalshi_cron.log`.

## The scheduler can start a data pull

After a successful run, the scheduler can start `data_pull.py`, which saves newly settled markets so that a later backtest downloads less. It places no trades. It is off (`config.HOURLY_DATA_PULL_ENABLED = False`). [The guide](../../guide/scheduler.md#hourly-data-pull) says how to turn it on.

### In the scheduler

**A pull must never delay or stop a run.**

- **`_start_data_pull` is the last step of `run_job`,** after the run is recorded, only after exit 0, and only when no stop is waiting.
- **The scheduler never waits for the pull.** It looks at the last one only when it starts the next: a failure is a WARNING, and one still going is killed, with a wait of at most 5 seconds.
- **What the pull prints as an error goes to a file, `kalshi_data_pull_errors.log`, never to a pipe.** A full pipe that nobody reads would hang the pull.
- **Every error in starting it is caught** and logged as one WARNING.
- **The scheduler imports neither `data_pull` nor `historical`.**

### In the pull

- **Every request goes through `data_pull._gate`.** It allows only GET, leaves at least 0.2 seconds between requests, and stops the pull when a live run holds the lock or the 10 minutes are up (`DATA_PULL_TIME_LIMIT_SECONDS`).
- **The gate acts only between requests.** One request already sent can go on for its own time limit (5 seconds to connect, 10 for each wait), and the connection library may send it once more. So a pull can overlap the start of a live run for a short while.
- **`_StopPull` is a `BaseException` on purpose,** so that no `except Exception` on the way can swallow it.
- **Keep every request in the main thread, with no thread pool.** The time limit is an alarm signal, which reaches only that thread. If the alarm fails too, `faulthandler` ends the process 30 seconds later.
- **Never let it load a module that trades, sizes, backtests or runs a server,** directly or through another import: `trader`, `seller`, `strategy`, `main`, `backtester`, `backtest`, `scheduler`, `defaults_server`, `live_dashboard` or `v2_probe`. `tests/test_data_pull.py::TestItCannotTradeOrGetInTheWay` checks this list.
- **`historical.py` brings in `scanner.py`,** for its fee and series helpers, and `auth.py`, for the client. Both are allowed, since neither sends an order.
- **It lowers its own priority** (`DATA_PULL_NICENESS`), so a live run goes first.
- **A finished day is saved for good only 6 hours after it ends** (`DATA_PULL_DAY_SETTLE_SECONDS`), because it is never downloaded again. A market listed later than that is missing from every backtest.
- **A download holding under 90% of an earlier copy's markets is refused** (`DATA_PULL_MIN_KEPT_SHARE`). It is a bad reply, not news.
- **It looks back at most 3 finished days.** A longer gap is left to the next backtest.

Exit 0 covers a finished pull and every planned stop: turned off, another pull going, a live run going, or out of time. `kalshi_data_pull.log` says which. Exit 1 is an error. `python3 -m kalshi_betting.data_pull --ignore-setting` runs one pull by hand.

### Changing the setting

- **The scheduler reads `config.py` only when it starts,** so restart it. Do that soon after a run, since a slot missed meanwhile is caught up at once. Restart the dashboard's servers too.
- **Do not edit `config.py` while a backtest is running or waiting to be continued.** Building the results page checks that no package file changed. After a change it goes on more slowly (`parallel._changed_files`) or starts over (`resume.open_kept`).

## KalshiClient monkey-patch pattern

**Set the key on the `Configuration` object, never through a constructor argument.** The pinned SDK (`kalshi-python-sync` 3.2.0) looks for these two attributes and builds its request signer from them. Passed to a constructor, they raise a `TypeError`. Left off, or put in the SDK's own setting for API keys, they give a client that signs nothing, and nothing says so until Kalshi refuses a request.

```python
cfg = Configuration(host=url)
cfg.api_key_id = key_id
cfg.private_key_pem = pem_text
client = KalshiClient(configuration=cfg)
```

**Always get a client from `auth.build_client(mode)`.** It also sets the rules that keep an order from being sent twice and give every request a time limit. A client built anywhere else has neither. See [connections, time limits and re-sends](orders-and-v2.md#connections-time-limits-and-re-sends).

## How the API keys are found

`auth.build_client` reads the key ID from `secrets.json` and the private key from a `.pem` file, both in the project's root folder. [The setup guide](../../guide/setup.md#credentials) says how to create them.

| Mode | Key ID in `secrets.json` | Private key file |
|---|---|---|
| `prod` | `Kalshi-api-key` | `kalshi_private_key.pem` |
| `dev` | `dev_api_key`, or `Kalshi-api-key` if there is none | `kalshi_demo_private_key.pem`, or `kalshi_private_key.pem` if there is none |

- **Never read `secrets.json` yourself.** The file may lack its outer braces, and `build_client` adds them before it parses. A plain `json.load` would fail on it.
- **Keep the dev fallback an `if`, not `secrets.get("dev_api_key", secrets["Kalshi-api-key"])`.** Python works out that default every time, so it raises `KeyError` for someone who has only a dev key.
- **A missing file, a missing key or bad JSON raises an error.** Nothing falls back to another mode.
- **The sandbox is a separate Kalshi account.** It refuses a production key, so the dev fallback only avoids a `KeyError`; the requests themselves then fail.
- **The backtest and the data pull use the production key,** through `historical.build_prod_live_client`, because the sandbox has no market history. They only read.

## What dev mode leaves out

**A dev run reads no positions,** because the sandbox account holds none of the production account's. So a clean dev run says nothing about these parts:

- held markets are not left out, and held ladders are not looked up;
- Kalshi's value of the open positions is not checked;
- nothing is sold, trimmed or added to, whatever the settings say.

`--sandbox-balance` stands for both the portfolio value and the cash. One trade per ladder within the same run still applies. Use `--mode prod --dry-run` to see the rest.

**Do not add held-market filtering, a ladder lookup or a positions check to `main._run_dev`.** The sandbox account holds none of the real positions, so there is nothing for them to read.
