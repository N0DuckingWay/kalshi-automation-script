"""
File: test_parallel.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests of parallel.py, the worker processes the results page's menus are
    simulated in: that every task ends once, in the workers or in the main
    process, whatever happens to a worker (it crashes once or every time, is
    killed for want of memory, hangs, refuses changed code, cannot start or
    loses its main process), and how many workers a machine gets.

Dependencies:
    parallel.py and config.py. The task functions are at module level because
    a worker process imports this module to find them.

Notes:
    The workers here are real spawned processes, so each test that starts
    some takes a second or two. They use pipes only, so they also run where
    a sandbox forbids the semaphores a process pool needs.
"""
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from kalshi_betting import config, parallel
from kalshi_betting.parallel import CRASHED, DONE, RAISED, WorkerError, WorkerSlots


def _double(task):
    """A task that works: twice its number, and which process did it."""
    return task * 2, os.getpid()


def _warn(task):
    """A task that logs a WARNING of its own."""
    logging.warning("about %s", task)
    return task


def _raise(task):
    """A task whose simulation fails for the number 1."""
    if task == 1:
        raise ValueError("no such cell")
    return task


def _crash_once(task):
    """Ends its process the first time it meets the task that names a missing file."""
    if task is not None and not Path(task).exists():
        Path(task).touch()
        os._exit(3)
    return os.getpid()


def _crash(task):
    """Ends its process at the number 1, every time."""
    if task == 1:
        os._exit(3)
    return task


def _crash_odd(task):
    """Ends its process at every odd number."""
    if task % 2:
        os._exit(3)
    return task


def _killed_once(task):
    """Is killed as the system kills a process for want of memory, the first time."""
    if task is not None and not Path(task).exists():
        Path(task).touch()
        os.kill(os.getpid(), signal.SIGKILL)
    return os.getpid()


def _hang(task):
    """Never ends at the number 1."""
    if task == 1:
        time.sleep(600)
    return task


def _unsendable(_task):
    """A result that cannot be sent to another process."""
    return lambda: None


def _run(slots: WorkerSlots, run, tasks, **kw) -> dict:
    """Every outcome of one set of tasks."""
    return slots.finish(slots.start(run, tasks, label=lambda task: f"task {task}",
                                    name="Test", **kw))


@pytest.fixture(autouse=True)
def _quick(monkeypatch):
    """Look at the workers often, so no test waits on a full second."""
    monkeypatch.setattr(config, "WORKER_POLL_SECONDS", 0.05)


class TestTasks:
    """What finish() gives back, in worker processes and in the main one."""

    def test_one_worker_is_the_main_process(self):
        with WorkerSlots(1) as slots:
            outcomes = _run(slots, _double, [1, 2])
        assert [outcomes[i].result for i in (0, 1)] == [(2, os.getpid()), (4, os.getpid())]

    def test_every_task_runs_in_a_worker_and_keeps_its_place(self):
        ended = []
        with WorkerSlots(2) as slots:
            outcomes = _run(slots, _double, list(range(7)),
                            finished=lambda task, outcome: ended.append((task, outcome.status)))
            again = _run(slots, _double, [5])
        assert [outcomes[i].result[0] for i in range(7)] == [0, 2, 4, 6, 8, 10, 12]
        pids = {outcomes[i].result[1] for i in range(7)}
        assert os.getpid() not in pids and len(pids) <= 2
        assert sorted(ended) == [(i, DONE) for i in range(7)]
        # The next set of tasks finds the same workers waiting
        assert again[0].result[1] in pids
        assert all(outcomes[i].peak_mib > 0 for i in range(7))

    @pytest.mark.parametrize("count", [1, 2])
    def test_an_error_costs_its_own_task(self, count):
        with WorkerSlots(count) as slots:
            outcomes = _run(slots, _raise, [0, 1, 2])
        assert [outcomes[i].status for i in range(3)] == [DONE, RAISED, DONE]
        assert "no such cell" in str(outcomes[1].error)

    def test_a_worker_s_warning_reaches_the_log(self, caplog):
        with WorkerSlots(2) as slots:
            _run(slots, _warn, ["a cell"])
        assert "Test: task a cell: about a cell" in caplog.text

    @pytest.mark.parametrize("run, task", [(_unsendable, 1), (_double, lambda: None)])
    def test_what_cannot_be_sent_is_an_error_of_its_task(self, run, task):
        with WorkerSlots(2) as slots:
            assert _run(slots, run, [task])[0].status == RAISED


class TestFailures:
    """What happens to the tasks when a worker process is lost."""

    def test_a_worker_that_dies_once_costs_nothing(self, tmp_path, caplog):
        with WorkerSlots(2) as slots:
            outcomes = _run(slots, _crash_once, [None, str(tmp_path / "met"), None])
            assert slots.usable and slots.count == 2
        assert [outcomes[i].status for i in range(3)] == [DONE] * 3
        assert os.getpid() not in {o.result for o in outcomes.values()}
        assert "ended early (exit code 3); it runs again at the end" in caplog.text

    def test_a_task_that_always_kills_its_worker_is_lost_alone(self):
        with WorkerSlots(2) as slots:
            outcomes = _run(slots, _crash, [0, 1, 2, 3])
        assert [outcomes[i].status for i in range(4)] == [DONE, CRASHED, DONE, DONE]
        assert isinstance(outcomes[1].error, WorkerError)

    def test_a_worker_killed_for_memory_leaves_one_slot_fewer(self, tmp_path, caplog):
        with WorkerSlots(3) as slots:
            outcomes = _run(slots, _killed_once, [None, str(tmp_path / "met"), None])
            assert slots.count == 2
        assert {o.status for o in outcomes.values()} == {DONE}
        assert "short of memory" in caplog.text

    def test_a_task_that_hangs_is_stopped_and_lost_alone(self, monkeypatch, caplog):
        monkeypatch.setattr(config, "WORKER_HANG_MIN_SECONDS", 1.5)
        monkeypatch.setattr(config, "WORKER_HANG_FACTOR", 1)
        monkeypatch.setattr(config, "WORKER_STILL_RUNNING_SECONDS", 0.5)
        with caplog.at_level(logging.INFO), WorkerSlots(2) as slots:
            outcomes = _run(slots, _hang, [0, 1, 2])
            # Stopped by the main process, not by the system: no slot is lost
            assert slots.count == 2
        assert [outcomes[i].status for i in range(3)] == [DONE, CRASHED, DONE]
        assert "task 1 is still running" in caplog.text
        assert "counts as hung" in caplog.text

    def test_workers_that_cannot_start_leave_the_main_process_to_do_it(
            self, monkeypatch, caplog):
        monkeypatch.setattr(parallel, "_worker", _no_worker)
        with WorkerSlots(2) as slots:
            outcomes = _run(slots, _double, [1, 2])
            assert not slots.usable
        assert {o.result[1] for o in outcomes.values()} == {os.getpid()}
        assert caplog.text.count("worker processes cannot be used") == 1

    def test_the_main_process_never_takes_a_task_that_killed_a_worker(self, monkeypatch):
        monkeypatch.setattr(config, "WORKER_MAX_DEATHS_IN_A_ROW", 1)
        with WorkerSlots(2) as slots:
            outcomes = _run(slots, _crash, [1, 0, 2, 3])
        # Run here, the task would have ended this very process
        assert outcomes[0].status == CRASHED
        assert {outcomes[i].status for i in (1, 2, 3)} == {DONE}

    def test_the_main_process_leaves_out_tasks_like_one_that_killed_a_worker(
            self, monkeypatch):
        monkeypatch.setattr(config, "WORKER_MAX_DEATHS_IN_A_ROW", 1)
        seen = []

        def spare(task, died):
            """Leaves out the odd tasks once an odd one died, and doubles the rest."""
            seen.append(list(died))
            return None if task % 2 and any(d % 2 for d in died) else task * 2
        tasks = [1, 3, 5, 7, 0, 2, 4, 6]
        with WorkerSlots(2) as slots:
            outcomes = _run(slots, _crash_odd, tasks, spare=spare)
        # Run here, an odd task would have ended this very process
        assert [outcomes[i].status for i in range(4)] == [CRASHED] * 4
        # An even one ran in a worker as it is, or here doubled
        assert all(outcomes[i].status == DONE
                   and outcomes[i].result in (tasks[i], 2 * tasks[i]) for i in range(4, 8))
        assert seen and all(died and all(d % 2 for d in died) for died in seen)

    def test_a_worker_refuses_code_that_changed(self, monkeypatch, caplog):
        changed = {**parallel.code_hashes(), "config.py": "another"}
        monkeypatch.setattr(parallel, "code_hashes", lambda: changed)
        with WorkerSlots(2) as slots:
            outcomes = _run(slots, _double, [1, 2])
        assert {o.result[1] for o in outcomes.values()} == {os.getpid()}
        assert "the code changed on disk since this run started (config.py)" in caplog.text

    def test_a_set_given_up_leaves_no_process(self):
        with WorkerSlots(2) as slots:
            job = slots.start(_hang, [1, 1], label=str, name="Test")
            deadline = time.monotonic() + 20
            while not any(slot.task is not None for slot in slots._slots):
                assert time.monotonic() < deadline
                time.sleep(0.02)
            pids = [slot.process.pid for slot in slots._slots if slot.process is not None]
            slots.cancel(job)
            assert pids and not any(_alive(pid) for pid in pids)
            # The slots can still be used
            assert _run(slots, _double, [4])[0].result[0] == 8

    def test_workers_end_when_the_main_process_is_killed(self, tmp_path):
        script = tmp_path / "main_process.py"
        script.write_text(
            "import time\n"
            "from kalshi_betting import config\n"
            "from kalshi_betting.parallel import WorkerSlots\n"
            "from tests.test_parallel import _hang\n"
            "if __name__ == '__main__':\n"
            "    slots = WorkerSlots(2)\n"
            "    slots.start(_hang, [1, 1], label=str, name='Test')\n"
            "    while not all(s.task is not None for s in slots._slots):\n"
            "        time.sleep(0.05)\n"
            "    print(*[s.process.pid for s in slots._slots], flush=True)\n"
            "    time.sleep(600)\n", encoding="utf-8")
        root = Path(__file__).resolve().parent.parent
        main = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True,
                                env={**os.environ, "PYTHONPATH": str(root)})
        try:
            pids = [int(pid) for pid in main.stdout.readline().split()]
            assert len(pids) == 2 and all(_alive(pid) for pid in pids)
        finally:
            main.kill()
            main.wait()
            main.stdout.close()
        deadline = time.monotonic() + config.WORKER_PARENT_CHECK_SECONDS + 10
        while any(_alive(pid) for pid in pids):
            assert time.monotonic() < deadline, "a worker outlived its main process"
            time.sleep(0.1)


def _no_worker(*_args) -> None:
    """Stands in for a worker process that ends before it can say it is ready."""
    os._exit(1)


def _alive(pid: int) -> bool:
    """Whether a process is still there."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class TestWorkerCount:
    """The default number of workers, and what the log says limited it."""

    @pytest.mark.parametrize("cores, memory_gb, expected, reason", [
        (1, 16, 1, "1 cores"), (2, 16, 1, "2 cores"), (4, 16, 2, "4 cores"),
        (8, 16, 6, "8 cores"), (12, 16, 8, "the most"), (12, 11, 3, "11 GB of memory"),
        (12, 4, 1, "4 GB of memory"), (None, 16, 1, "1 cores"), (12, None, 8, "the most")])
    def test_the_smallest_limit_wins(self, monkeypatch, cores, memory_gb, expected, reason):
        def sysconf(name):
            if memory_gb is None:
                raise ValueError("unrecognized configuration name")
            return {"SC_PAGE_SIZE": 1000, "SC_PHYS_PAGES": memory_gb * 10**6}[name]
        monkeypatch.setattr(parallel.os, "cpu_count", lambda: cores)
        monkeypatch.setattr(parallel.os, "sysconf", sysconf)
        count, why = parallel.worker_count(None)
        assert count == expected and reason in why

    def test_a_number_given_is_used_as_it_is(self):
        assert parallel.worker_count(20) == (20, "set by --workers")
