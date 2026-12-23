"""
File: ci_parts.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Splits the test suite into parts that CI (GitHub's automatic checks, set
    up in .github/workflows/ci.yml) runs at the same time on separate
    machines, and proves afterwards that the parts together ran every test.
    Every part collects the whole suite, works out the same split and runs
    only its own share. A test run without --part is not touched, so running
    the suite on your own machine works as it always has.

Dependencies:
    Reads tests/ci_test_seconds.json, how long the slow test classes take.
    Imports nothing from kalshi_betting, and pytest only inside the hook that
    needs it, so the check can run on a machine where nothing is installed.
    Loaded by ci.yml with pytest's -p option, and run by it as a script;
    tests/test_ci_parts.py tests it.

Notes:
    The commands, all from the repo root:

        python3 -m pytest tests/ -p tests.ci_parts --part 1/4 --part-report part-1.json
        python3 -m tests.ci_parts check <folder of reports> --parts 4
        python3 -m tests.ci_parts timings <log saved with `gh run view <id> --log`>

    A test class is never divided between parts, because its tests can share
    one slow setup. The times only even the parts out: a missing or old time
    makes one part slower than the others, and never loses a test. Rewrite
    them with the timings command when the parts drift far apart.
"""
import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

_SECONDS_FILE = Path(__file__).with_name("ci_test_seconds.json")
# The time assumed for each test of a class with no time of its own on file,
# in seconds: about what the suite's quick tests average.
_DEFAULT_TEST_SECONDS = 0.03
# Only classes that take at least this many seconds get a time on file.
_SLOW_CLASS_SECONDS = 2.0
# One line of a saved CI log: job name, step name, time, then what was printed.
_LOG_LINE = re.compile(r"^([^\t]*)\t[^\t]*\t\ufeff?(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6})\d*Z (.*)$")
_TEST_LINE = re.compile(r"^(tests/\S+?\.py::\S+)")


def group_of(nodeid: str) -> str:
    """
    Name the group of tests that must stay together in one part.

    Args:
        nodeid (str): pytest's full name for a test, e.g.
            "tests/test_a.py::TestB::test_c[x]".

    Returns:
        str: The file and class ("tests/test_a.py::TestB"), or the file alone
            for a test outside any class.
    """
    # A test's parameters, in square brackets, may hold "::" themselves
    pieces = nodeid.split("[", 1)[0].split("::")
    return "::".join(pieces[:2]) if len(pieces) > 2 else pieces[0]


def assign(nodeids: list[str], parts: int, seconds: dict[str, float]) -> dict[str, int]:
    """
    Decide which part runs each group of tests.

    The slowest group is placed first, each one into the part with the least
    work so far. The answer depends only on which tests there are, not on
    their order, so every machine reaches the same split.

    Args:
        nodeids (list[str]): Every test in the suite.
        parts (int): How many parts to split into, 1 or more.
        seconds (dict[str, float]): Known time of each slow group.

    Returns:
        dict[str, int]: Each group's part, numbered from 1.
    """
    counts = Counter(group_of(n) for n in nodeids)
    cost = {g: seconds.get(g, n * _DEFAULT_TEST_SECONDS) for g, n in counts.items()}
    load = [0.0] * parts
    chosen = {}
    for group in sorted(cost, key=lambda g: (-cost[g], g)):
        part = load.index(min(load))
        load[part] += cost[group]
        chosen[group] = part + 1
    return chosen


def parse_part(text: str) -> tuple[int, int]:
    """
    Read a --part value such as "2/4".

    Args:
        text (str): The part's number, a slash, and how many parts there are.

    Returns:
        tuple[int, int]: The part's number and the number of parts.

    Raises:
        ValueError: When the text is not of that form, or the number is not
            between 1 and the number of parts.
    """
    match = re.fullmatch(r"(\d+)/(\d+)", text)
    if not match or not 1 <= int(match[1]) <= int(match[2]):
        raise ValueError(f"--part must look like 2/4, with the first number from 1 up to "
                         f"the second, not {text!r}")
    return int(match[1]), int(match[2])


class _Part:
    """The pytest hooks that run one part and record what it ran."""

    def __init__(self, part: int, parts: int, report: str | None) -> None:
        """
        Remember which part this is.

        Args:
            part (int): This part's number, from 1.
            parts (int): How many parts there are.
            report (str | None): File to write the record to, or None for none.
        """
        self.part, self.parts, self.report = part, parts, report
        self.collected: list[str] = []
        self.finished: list[str] = []

    def pytest_collection_modifyitems(self, config, items) -> None:
        """
        Keep only this part's tests, in their usual order.

        Args:
            config (pytest.Config): Told which tests were left out, so the
                summary line counts them as deselected.
            items (list[pytest.Item]): Every collected test; changed in place.
        """
        self.collected = [item.nodeid for item in items]
        seconds = json.loads(_SECONDS_FILE.read_text(encoding="utf-8"))
        chosen = assign(self.collected, self.parts, seconds)
        mine = [i for i in items if chosen[group_of(i.nodeid)] == self.part]
        others = [i for i in items if chosen[group_of(i.nodeid)] != self.part]
        config.hook.pytest_deselected(items=others)
        items[:] = mine

    def pytest_runtest_logfinish(self, nodeid) -> None:
        """
        Record that a test finished, whether it passed, failed or was skipped.

        Args:
            nodeid (str): The test's full name.
        """
        self.finished.append(nodeid)

    def pytest_sessionfinish(self) -> None:
        """Write the record the check reads: every test, and those run here."""
        if self.report:
            Path(self.report).write_text(json.dumps({
                "part": self.part, "parts": self.parts,
                "collected": sorted(self.collected), "finished": sorted(self.finished),
            }), encoding="utf-8")


def pytest_addoption(parser) -> None:
    """
    Add the --part and --part-report options to pytest.

    Args:
        parser (pytest.Parser): pytest's own option parser.
    """
    parser.addoption("--part", help="run one part of the suite, e.g. 1/4")
    parser.addoption("--part-report", help="write which tests this part ran to this file")


def pytest_configure(config) -> None:
    """
    Turn the split on when --part was given.

    Args:
        config (pytest.Config): The run's options.

    Raises:
        pytest.UsageError: When --part is not of the form 2/4.
    """
    import pytest

    text = config.getoption("--part")
    if text is None:
        return
    try:
        part, parts = parse_part(text)
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from None
    config.pluginmanager.register(_Part(part, parts, config.getoption("--part-report")))


def problems(reports: list[dict], parts: int) -> list[str]:
    """
    Say what is wrong with a set of part records, if anything.

    Args:
        reports (list[dict]): The records the parts wrote.
        parts (int): How many parts there should be.

    Returns:
        list[str]: One line for each problem; empty when every part is here,
            all of them collected the same tests, and each test ran in
            exactly one part.
    """
    found = sorted((r["part"], r["parts"]) for r in reports)
    if found != [(n, parts) for n in range(1, parts + 1)]:
        return [f"expected one record from each of {parts} parts, found {found}"]
    collected = Counter(reports[0]["collected"])
    if not collected:
        return ["no tests were collected"]
    out = []
    for r in reports[1:]:
        other = Counter(r["collected"])
        if other != collected:
            differ = sorted((other - collected) + (collected - other))
            out.append(f"part {r['part']} collected different tests from part "
                       f"{reports[0]['part']}: {differ[:5]}")
    ran = Counter(n for r in reports for n in r["finished"])
    if missing := sorted((collected - ran).elements()):
        out.append(f"{len(missing)} test(s) ran in no part: {missing[:5]}")
    if extra := sorted((ran - collected).elements()):
        out.append(f"{len(extra)} test(s) ran more than once: {extra[:5]}")
    return out


def seconds_from_log(lines: list[str]) -> dict[str, float]:
    """
    Work out how long each slow group took from a saved CI log.

    pytest's -v output prints a line as each test ends, so a test's time is
    the gap since the line before it in the same job.

    Args:
        lines (list[str]): The log, as `gh run view <id> --log` prints it.

    Returns:
        dict[str, float]: Seconds for each group that took at least
            _SLOW_CLASS_SECONDS, by name.
    """
    before: dict[str, datetime] = {}
    total: Counter = Counter()
    for line in lines:
        match = _LOG_LINE.match(line.rstrip("\n"))
        if not match:
            continue
        job, now = match[1], datetime.fromisoformat(match[2])
        test = _TEST_LINE.match(match[3])
        if test and job in before:
            total[group_of(test[1])] += (now - before[job]).total_seconds()
        before[job] = now
    return {g: round(s, 1) for g, s in sorted(total.items()) if s >= _SLOW_CLASS_SECONDS}


def main(argv: list[str] | None = None) -> int:
    """
    Run the check or timings command.

    Args:
        argv (list[str] | None): Arguments; None reads the command line.

    Returns:
        int: 0 when all is well, 1 when the check finds a problem or the log
            holds no test times.
    """
    parser = argparse.ArgumentParser(prog="python3 -m tests.ci_parts")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="prove the parts ran every test once")
    check.add_argument("folder", type=Path)
    check.add_argument("--parts", type=int, required=True)
    timings = commands.add_parser("timings", help="rewrite ci_test_seconds.json from a CI log")
    timings.add_argument("log", type=Path)
    args = parser.parse_args(argv)

    if args.command == "check":
        reports = [json.loads(p.read_text(encoding="utf-8"))
                   for p in sorted(args.folder.rglob("*.json"))]
        wrong = problems(reports, args.parts)
        for line in wrong:
            print(f"ERROR: {line}")
        if not wrong:
            counts = " + ".join(str(len(r["finished"])) for r in reports)
            print(f"All {len(reports[0]['collected'])} tests ran, each in one part ({counts}).")
        return 1 if wrong else 0

    seconds = seconds_from_log(args.log.read_text(encoding="utf-8", errors="replace").splitlines())
    if not seconds:
        print("ERROR: no test times in that log; the file on disk is unchanged")
        return 1
    _SECONDS_FILE.write_text(json.dumps(seconds, indent=1) + "\n", encoding="utf-8")
    print(f"Wrote the times of {len(seconds)} slow test classes to {_SECONDS_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
