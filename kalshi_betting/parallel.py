"""
File: parallel.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Runs the results page's simulations in several worker processes at once.
    It keeps a fixed number of slots, each holding one worker process, and
    hands each worker one task at a time. It also deals with what can go
    wrong over a run of many hours: a worker that crashes, hangs or cannot
    start, code that changed on disk, a Ctrl-C and a main process that is
    killed.

Dependencies:
    Imports config.py (the limits) and memory_use.py (a worker's peak
    memory). Imported by dashboard.py (the Rebalance, "Skip if closing
    within" and Sell simulations and those of the other weightings) and
    backtest.py (how many workers to use, and the record of the code a run
    started with). It knows nothing about what a task does.

Notes:
    A worker is a spawned process, which imports the program afresh, so the
    program's main() must run only under an `if __name__ == "__main__"`
    guard, or every worker would start a backtest of its own.
    One process per slot, not one shared pool: when a process of a shared
    pool dies the whole pool is lost, and nothing says which task it was on.
"""
import contextlib
import functools
import hashlib
import logging
import multiprocessing
import os
import pickle
import signal
import sys
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from multiprocessing.connection import Connection, wait
from pathlib import Path
from typing import Any

from . import config
from .memory_use import peak_rss_mib

# How a task ended (Outcome.status)
DONE = "done"          # it returned a result
RAISED = "raised"      # it raised an error, which the outcome carries
CRASHED = "crashed"    # its worker died, or was stopped as hung, both times it ran


class WorkerError(Exception):
    """An error a task raised in a worker process; its text is that error's traceback."""


@dataclass
class Outcome:
    """
    How one task ended.

    Attributes:
        status (str): DONE, RAISED or CRASHED.
        result (Any): What the task returned (DONE), else None.
        error (Exception | None): What it raised (RAISED), or how its worker
            ended (CRASHED), else None.
        seconds (float): How long its last run took.
        peak_mib (float | None): The most memory its worker had held by then,
            in MiB; None when unknown or when it ran in the main process.
    """
    status: str
    result: Any = None
    error: Exception | None = None
    seconds: float = 0.0
    peak_mib: float | None = None


@dataclass
class _Slot:
    """
    One place for one worker process.

    Attributes:
        process: The worker process, or None before the first task and after a stop.
        conn (Connection | None): The main process's end of the pipe to it.
        ready (bool): Whether it has said it can take a task.
        task (int | None): The index of the task it is on, or None.
        started (float): When it was handed that task (time.monotonic).
        logged (float): When the log last named it as still running.
        hung (bool): Whether the main process stopped it as hung.
    """
    process: Any = None
    conn: Connection | None = None
    ready: bool = False
    task: int | None = None
    started: float = 0.0
    logged: float = 0.0
    hung: bool = False


@functools.cache
def code_hashes() -> dict[str, str]:
    """
    Hash every module of this package as it is on disk, once per process.

    A run asks for it as it starts, so it describes the code the run itself
    imported; each worker compares the modules it imported with it.

    Returns:
        dict[str, str]: File name -> the SHA-256 of its bytes. A file that
            cannot be read is left out, so a worker that loads it refuses.
    """
    found = {}
    for path in sorted(Path(__file__).parent.glob("*.py")):
        with contextlib.suppress(OSError):
            found[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def _changed_files(expected: dict[str, str]) -> list[str]:
    """
    Name the package's modules loaded in this process whose files differ from the run's.

    Args:
        expected (dict[str, str]): code_hashes() of the main process.

    Returns:
        list[str]: File names, in order; empty when this process runs the same code.
    """
    package = Path(__file__).parent
    changed = set()
    for module in list(sys.modules.values()):
        file = getattr(module, "__file__", None)
        if not file or Path(file).parent != package:
            continue
        name = Path(file).name
        try:
            now = hashlib.sha256(Path(file).read_bytes()).hexdigest()
        except OSError:
            now = None
        if now is None or expected.get(name) != now:
            changed.add(name)
    return sorted(changed)


def save_whole(path: Path, value: object) -> None:
    """
    Save a value to a file that is never seen half-written.

    Args:
        path (Path): The file; its folder exists.
        value: Anything picklable.

    Raises:
        OSError: If it cannot be written (a full disk).
        Exception: If the value cannot be pickled.
    """
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with tmp.open("wb") as handle:
        pickle.dump(value, handle, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(tmp, path)


def worker_count(requested: int | None) -> tuple[int, str]:
    """
    Decide how many worker processes to use.

    Args:
        requested (int | None): --workers, used as given; None works it out:
            the smallest of the cores less config.WORKER_SPARE_CORES,
            config.WORKER_MAX, and how many fit in the memory left once the
            system, the user's apps and the main process have theirs.

    Returns:
        tuple[int, str]: The count, at least 1, and what limited it, for the log.
    """
    if requested is not None:
        return requested, "set by --workers"
    cores = os.cpu_count() or 1
    limits = [(cores - config.WORKER_SPARE_CORES,
               f"{cores} cores, {config.WORKER_SPARE_CORES} of them left free"),
              (config.WORKER_MAX, "the most this program uses by default")]
    try:
        memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 1e9
    except (AttributeError, OSError, ValueError):
        # A system that does not say how much memory it has sets no memory limit
        memory = None
    if memory is not None and memory > 0:
        room = memory - config.WORKER_SYSTEM_MEMORY_GB - config.WORKER_MAIN_MEMORY_GB
        limits.append((int(room / config.WORKER_MEMORY_GB), f"{memory:.0f} GB of memory"))
    # The first of equal limits is the one named
    count, reason = min(limits, key=lambda limit: limit[0])
    return max(1, count), reason


class _Kept(logging.Handler):
    """Keep a worker's warnings, to send back with its task's result."""

    def __init__(self) -> None:
        """Start with none kept; anything below a WARNING is not."""
        super().__init__(logging.WARNING)
        self.lines: list[tuple[int, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        """
        Keep one line, with its traceback when it has one.

        Args:
            record (logging.LogRecord): What was logged.
        """
        self.lines.append((record.levelno, self.format(record)))


def _exit_with_parent(parent: int) -> None:
    """
    End this worker once the main process is gone (runs in a thread of its own).

    Without it a worker whose main process was killed would go on simulating
    in the background for hours.

    Args:
        parent (int): The main process's id.
    """
    while os.getppid() == parent:
        time.sleep(config.WORKER_PARENT_CHECK_SECONDS)
    os._exit(1)


def _worker(conn: Connection, parent: int, expected: dict[str, str]) -> None:
    """
    A worker process: say it is ready, then run each task it is handed until told to stop.

    Args:
        conn (Connection): Its end of the pipe. It sends ("ready", None) or
            ("refused", the files that changed), then per task (DONE or
            RAISED, result or traceback, warnings, peak memory in MiB).
        parent (int): The main process's id.
        expected (dict[str, str]): code_hashes() of the main process.
    """
    # A Ctrl-C reaches every process of the terminal: the main process alone
    # answers it, and stops the workers itself
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    threading.Thread(target=_exit_with_parent, args=(parent,), daemon=True).start()
    with contextlib.suppress(OSError):
        # Lower priority, so an hourly live run goes first
        os.nice(config.WORKER_NICE)
    kept = _Kept()
    logging.getLogger().addHandler(kept)
    checked = False
    conn.send(("ready", None))
    while True:
        try:
            # Reading it imports the module the task's function is in
            message = conn.recv()
        except EOFError:
            return
        if message is None:
            return
        if not checked:
            # Once everything a task needs is imported, and before it runs
            changed = _changed_files(expected)
            if changed:
                conn.send(("refused", changed))
                return
            checked = True
        run, task = message
        kept.lines = []
        try:
            status, value = DONE, run(task)
        except Exception:
            status, value = RAISED, traceback.format_exc()
        try:
            conn.send((status, value, kept.lines, peak_rss_mib()))
        except (pickle.PicklingError, TypeError, AttributeError, ValueError):
            conn.send((RAISED, traceback.format_exc(), kept.lines, peak_rss_mib()))


@dataclass
class Job:
    """
    One set of tasks handed to the slots (WorkerSlots.start).

    Attributes:
        run (Callable): Called with one task, in a worker; importable by name.
        tasks (Sequence): The tasks, each picklable.
        label (Callable): Called with a task; how the log names it.
        name (str): What the log calls the set.
        finished (Callable | None): Called in the main process with (task,
            outcome) as each task ends, maybe from another thread.
        here (Callable): Runs one task in the main process, when no worker can.
        spare (Callable | None): Called in the main process with (task,
            tasks whose worker died) before the main process takes a task no
            worker could: returns the task to run, perhaps cut short, or None
            to leave it out, when it would most likely end the main process
            as it ended those workers. None runs every such task as it is.
        outcomes (dict): Task index -> Outcome, filled as tasks end.
        crashed (list): Indexes whose worker died once, to run alone at the end.
        left (list): Indexes no worker ran, to run in the main process.
        thread (threading.Thread | None): The thread handing out the tasks.
        error (BaseException | None): What stopped that thread, never expected.
        started (float): When the job started (time.monotonic).
    """
    run: Callable
    tasks: Sequence
    label: Callable[[Any], str]
    name: str
    finished: Callable | None
    here: Callable
    spare: Callable | None = None
    outcomes: dict = field(default_factory=dict)
    crashed: list = field(default_factory=list)
    left: list = field(default_factory=list)
    thread: threading.Thread | None = None
    error: BaseException | None = None
    started: float = field(default_factory=time.monotonic)

    def end(self, index: int, outcome: Outcome) -> None:
        """
        Record how a task ended.

        Args:
            index (int): The task's place in tasks.
            outcome (Outcome): How it ended.
        """
        self.outcomes[index] = outcome
        if self.finished is not None:
            self.finished(self.tasks[index], outcome)


class WorkerSlots:
    """
    A fixed number of worker processes that the page's menus use one after another.

    With a count of 1 there is no worker process: every task runs in the
    main process, in order. Use it as a context manager, or call close():
    either stops every worker and waits until it is gone.

    Attributes:
        count (int): The slots there are; one fewer after the system stopped
            a worker for want of memory.
        usable (bool): Whether workers can be used at all; False once three
            died in a row, or the code on disk changed.
    """

    def __init__(self, count: int) -> None:
        """
        Prepare the slots; no process starts before the first task.

        Args:
            count (int): How many worker processes to use at most.
        """
        self.count = max(1, count)
        self.usable = self.count > 1
        self._slots: list[_Slot] = []
        self._stop = threading.Event()
        self._job: Job | None = None
        self._context = multiprocessing.get_context("spawn")

    def __enter__(self) -> "WorkerSlots":
        """Return the slots themselves."""
        return self

    def __exit__(self, *_exc: object) -> None:
        """Stop every worker."""
        self.close()

    def start(self, run: Callable, tasks: Sequence, *, label: Callable[[Any], str], name: str,
              here: Callable | None = None, finished: Callable | None = None,
              spare: Callable | None = None) -> Job:
        """
        Begin a set of tasks and return at once, so the main process can work beside them.

        Args:
            run (Callable): A module-level function of one task.
            tasks (Sequence): The tasks, handed out in this order.
            label (Callable): Keyword-only. Names a task in the log.
            name (str): Keyword-only. Names the set in the log.
            here (Callable | None): Keyword-only. Runs a task in the main
                process when no worker can. None (default) uses run.
            finished (Callable | None): Keyword-only. Told of each task's
                end, maybe from another thread.
            spare (Callable | None): Keyword-only. As Job.spare. None
                (default) runs every task the workers left as it is.

        Returns:
            Job: The set, for finish(). With no usable worker nothing runs
                before finish().
        """
        job = Job(run=run, tasks=tasks, label=label, name=name, finished=finished,
                  here=here or run, spare=spare)
        self._job = job
        if not self.usable or not tasks:
            job.left = list(range(len(tasks)))
            return job
        self._slots = self._slots or [_Slot() for _ in range(self.count)]
        job.thread = threading.Thread(target=self._hand_out_quietly, args=(job,),
                                      name=f"workers: {name}", daemon=True)
        job.thread.start()
        return job

    def finish(self, job: Job) -> dict[int, Outcome]:
        """
        Wait until every task of a set has ended.

        A task whose worker died is run once more, alone in a fresh worker
        with every other one stopped, since too little memory is a likely
        cause; it never runs in the main process, where a crash would end
        the whole backtest. Tasks no worker could take run here, but for
        those the job's spare leaves out or cuts short because tasks like
        them ended their workers.

        Args:
            job (Job): What start() returned.

        Returns:
            dict[int, Outcome]: Every task's index -> how it ended.
        """
        while job.thread is not None and job.thread.is_alive():
            # In short waits, so a Ctrl-C is answered at once
            job.thread.join(0.2)
        if job.error is not None:
            raise job.error
        for index in job.crashed:
            if index in job.outcomes:
                continue
            if not self.usable:
                job.end(index, Outcome(CRASHED, error=WorkerError(
                    "its worker process died, and no other could be started")))
                continue
            self._stop_workers()
            logging.info("%s: running %s again, alone", job.name, job.label(job.tasks[index]))
            self._hand_out(job, deque([index]), self._slots[:1], alone=True)
        if job.crashed:
            self._stop_workers()
        died = [job.tasks[index] for index in job.crashed]
        for index in job.left:
            task = job.tasks[index] if job.spare is None else job.spare(job.tasks[index], died)
            if task is None:
                job.end(index, Outcome(CRASHED, error=WorkerError(
                    "not run in the main process: a task like it ended its worker process")))
                continue
            started = time.monotonic()
            try:
                outcome = Outcome(DONE, result=job.here(task))
            except Exception as exc:
                outcome = Outcome(RAISED, error=exc)
            outcome.seconds = time.monotonic() - started
            job.end(index, outcome)
        return job.outcomes

    def cancel(self, job: Job) -> None:
        """
        Give up a set whose results are no longer wanted, stopping its workers.

        Args:
            job (Job): What start() returned.
        """
        self._halt(job)
        self._stop.clear()

    def close(self) -> None:
        """Stop every worker and wait until each is gone; harmless when called again."""
        self._halt(self._job)
        self.usable = False

    def _halt(self, job: Job | None) -> None:
        """
        End the thread handing out a set's tasks, then every worker.

        Args:
            job (Job | None): The set, or None when none was started.
        """
        self._stop.set()
        if job is not None and job.thread is not None:
            job.thread.join()
        self._stop_workers()

    def _hand_out_quietly(self, job: Job) -> None:
        """
        Hand out a set's tasks in a thread, keeping an unexpected error for finish().

        Args:
            job (Job): The set.
        """
        try:
            self._hand_out(job, deque(range(len(job.tasks))), self._slots)
        except BaseException as exc:
            job.error = exc

    def _hand_out(self, job: Job, queue: deque, slots: list[_Slot], *,
                  alone: bool = False) -> None:
        """
        Give each free worker the next task until every one has ended, or none can.

        Args:
            job (Job): The set.
            queue (deque): The indexes still to run; emptied.
            slots (list[_Slot]): The slots to use; one is removed when the
                system stops its worker for want of memory.
            alone (bool): Keyword-only. Whether this is a crashed task's
                second run, whose crash is final. False (default).
        """
        deaths = 0
        slowest = 0.0
        while queue or any(slot.task is not None for slot in slots):
            if self._stop.is_set():
                return
            for slot in slots:
                if slot.task is None and queue:
                    self._give(job, slot, queue)
            busy = {slot.conn: slot for slot in slots if slot.process is not None}
            sentinels = {slot.process.sentinel: slot for slot in slots
                         if slot.process is not None}
            woken = wait([*busy, *sentinels], timeout=config.WORKER_POLL_SECONDS)
            # A worker that sent its result and then ended wakes both: once each
            for slot in {id(s): s for s in (busy.get(w) or sentinels.get(w)
                                            for w in woken)}.values():
                message = self._read(slot)
                if message is None and slot.process.is_alive():
                    continue
                if message is None:
                    deaths += 1
                    self._died(job, slot, slots, alone=alone)
                elif message[0] == "ready":
                    slot.ready = True
                elif message[0] == "refused":
                    # The task never ran, so another way may still run it
                    logging.warning("%s: the code changed on disk since this run started (%s), "
                                    "so no new worker can be used", job.name,
                                    ", ".join(message[1]))
                    queue.appendleft(slot.task)
                    slot.task = None
                    self._end_process(slot)
                    self.usable = False
                else:
                    deaths = 0
                    seconds = time.monotonic() - slot.started
                    slowest = max(slowest, seconds)
                    self._ended(job, slot, message, seconds)
            if deaths >= config.WORKER_MAX_DEATHS_IN_A_ROW:
                logging.warning("%s: %d worker processes in a row died with no task finished",
                                job.name, deaths)
                self.usable = False
            if not self.usable:
                self._give_up(job, queue, slots, alone=alone)
                return
            self._watch(job, slots, slowest)

    def _give(self, job: Job, slot: _Slot, queue: deque) -> None:
        """
        Hand a slot's worker the next task, starting the worker first when there is none.

        Args:
            job (Job): The set.
            slot (_Slot): A slot with no task.
            queue (deque): The indexes still to run.
        """
        if slot.process is None:
            ours, theirs = self._context.Pipe()
            slot.process = self._context.Process(
                target=_worker, args=(theirs, os.getpid(), code_hashes()), daemon=True)
            slot.conn, slot.ready, slot.hung = ours, False, False
            slot.process.start()
            # The worker holds its own end: with ours closed, its death is seen
            theirs.close()
        if not slot.ready:
            return
        index = queue.popleft()
        try:
            slot.conn.send((job.run, job.tasks[index]))
        except (BrokenPipeError, ConnectionResetError):
            # It died while idle: not this task's doing
            queue.appendleft(index)
            return
        except Exception as exc:
            # The task cannot be sent to another process at all
            job.end(index, Outcome(RAISED, error=exc))
            return
        slot.task = index
        slot.started = slot.logged = time.monotonic()

    @staticmethod
    def _read(slot: _Slot) -> tuple | None:
        """
        Read a worker's next message.

        Args:
            slot (_Slot): The slot.

        Returns:
            tuple | None: The message. Returns None when there is none (the
                worker is dead or has not spoken).
        """
        try:
            return slot.conn.recv() if slot.conn.poll() else None
        except (EOFError, OSError):
            return None

    @staticmethod
    def _ended(job: Job, slot: _Slot, message: tuple, seconds: float) -> None:
        """
        Record a task that a worker finished, logging the warnings it sent back.

        Args:
            job (Job): The set.
            slot (_Slot): The worker's slot, freed here.
            message (tuple): (DONE or RAISED, result or traceback, warnings, peak MiB).
            seconds (float): How long the task took.
        """
        status, value, lines, peak = message
        index, slot.task = slot.task, None
        for level, text in lines:
            logging.log(level, "%s: %s: %s", job.name, job.label(job.tasks[index]), text)
        job.end(index, Outcome(
            status, result=value if status == DONE else None,
            error=None if status == DONE else WorkerError(value),
            seconds=seconds, peak_mib=peak))

    def _died(self, job: Job, slot: _Slot, slots: list[_Slot], *, alone: bool) -> None:
        """
        Deal with a worker that ended without being asked to.

        Args:
            job (Job): The set.
            slot (_Slot): Its slot, which gets a new worker with its next task.
            slots (list[_Slot]): The slots in use; loses this one when the
                system killed the worker, most likely for want of memory.
            alone (bool): Whether the task was on its second run.
        """
        index, code, hung = slot.task, slot.process.exitcode, slot.hung
        seconds = time.monotonic() - slot.started
        self._end_process(slot)
        how = "was stopped as hung" if hung else f"ended early (exit code {code})"
        if index is None:
            logging.warning("%s: a worker process %s before it took a task", job.name, how)
        else:
            slot.task = None
            where = job.label(job.tasks[index])
            if alone:
                job.end(index, Outcome(CRASHED, seconds=seconds, error=WorkerError(
                    f"its worker process {how}, on both tries")))
            else:
                logging.warning("%s: the worker process on %s %s; it runs again at the end",
                                job.name, where, how)
                job.crashed.append(index)
        if code == -signal.SIGKILL and not hung and not alone and len(slots) > 1:
            slots.remove(slot)
            self.count = len(slots)
            logging.warning("%s: the system may be short of memory, so the rest of this run "
                            "uses %d worker process(es)", job.name, self.count)

    def _give_up(self, job: Job, queue: deque, slots: list[_Slot], *, alone: bool) -> None:
        """
        Stop every worker and leave what they had not finished to the main process.

        Args:
            job (Job): The set.
            queue (deque): The indexes still to run; emptied.
            slots (list[_Slot]): The slots in use.
            alone (bool): Whether this was a crashed task's second run, which
                the main process must never take.
        """
        unfinished = sorted([*queue, *(s.task for s in slots if s.task is not None)])
        queue.clear()
        self._stop_workers()
        if alone:
            for index in unfinished:
                job.end(index, Outcome(CRASHED, error=WorkerError(
                    "its worker process died, and no other could be started")))
            return
        job.left = unfinished
        logging.warning("%s: worker processes cannot be used; the main process does the %d "
                        "task(s) left by itself, which is slower", job.name, len(unfinished))

    @staticmethod
    def _watch(job: Job, slots: list[_Slot], slowest: float) -> None:
        """
        Log tasks that have run for long, and stop one that has run far too long.

        Args:
            job (Job): The set.
            slots (list[_Slot]): The slots in use.
            slowest (float): The longest any finished task took, in seconds.
        """
        limit = max(config.WORKER_HANG_MIN_SECONDS, config.WORKER_HANG_FACTOR * slowest)
        now = time.monotonic()
        for slot in slots:
            if slot.task is None or slot.hung:
                continue
            where = job.label(job.tasks[slot.task])
            if now - slot.started > limit:
                logging.warning("%s: %s has run for %.0f min, so it counts as hung and is "
                                "stopped", job.name, where, (now - slot.started) / 60)
                slot.hung = True
                slot.process.kill()
            elif now - slot.logged > config.WORKER_STILL_RUNNING_SECONDS:
                slot.logged = now
                logging.info("%s: %s is still running after %.0f min", job.name, where,
                             (now - slot.started) / 60)

    @staticmethod
    def _end_process(slot: _Slot) -> None:
        """
        Stop a slot's process if it still runs, wait for it, and empty the slot.

        Args:
            slot (_Slot): The slot; its task is left for the caller to deal with.
        """
        if slot.process is not None and slot.process.pid is not None:
            # Killed outright: a worker writes every file under a temporary
            # name first, so nothing half-written can be taken for a result
            slot.process.kill()
            slot.process.join()
            slot.process.close()
        if slot.conn is not None:
            slot.conn.close()
        slot.process, slot.conn, slot.ready = None, None, False

    def _stop_workers(self) -> None:
        """Stop every slot's worker and wait until each is gone."""
        for slot in self._slots:
            self._end_process(slot)
            slot.task = None
