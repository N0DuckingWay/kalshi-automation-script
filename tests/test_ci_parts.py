"""
File: test_ci_parts.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests that splitting the suite for CI never loses a test: that every test
    lands in exactly one part, that the check run afterwards notices a missing
    part or test, and that the CI workflow starts as many parts as it checks.

Dependencies:
    tests/ci_parts.py, and .github/workflows/ci.yml read as text. Runs pytest
    in a second process on a small suite written to tmp_path. Imports nothing
    from kalshi_betting.

Notes:
    The workflow is read as text because no YAML reader is installed.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests import ci_parts

_ROOT = Path(__file__).resolve().parent.parent
_WORKFLOW = _ROOT / ".github" / "workflows" / "ci.yml"


def _report(part: int, finished: list[str], collected=("a", "b"), parts: int = 2) -> dict:
    """
    Build the record one part would write.

    Args:
        part (int): The part's number.
        finished (list[str]): Tests it ran.
        collected (Iterable[str]): Tests it saw.
        parts (int): How many parts it was told there are.

    Returns:
        dict: The record.
    """
    return {"part": part, "parts": parts, "collected": list(collected), "finished": finished}


class TestAssign:
    """Which part runs which tests."""

    def test_a_class_stays_together_and_parameters_do_not_confuse_it(self):
        assert ci_parts.group_of("tests/t.py::TestA::test_b[x::y::z]") == "tests/t.py::TestA"
        assert ci_parts.group_of("tests/t.py::test_b[x::y]") == "tests/t.py"

    def test_the_split_does_not_depend_on_the_order_of_the_tests(self):
        ids = [f"tests/t.py::Test{c}::test_{n}" for c in "ABCDEFG" for n in range(3)]
        assert ci_parts.assign(ids, 4, {}) == ci_parts.assign(ids[::-1], 4, {})

    def test_slow_classes_are_spread_out(self):
        ids = [f"tests/t.py::Test{c}::test_x" for c in "ABCD"]
        seconds = {f"tests/t.py::Test{c}": 100.0 for c in "AB"}
        chosen = ci_parts.assign(ids, 2, seconds)
        assert chosen["tests/t.py::TestA"] != chosen["tests/t.py::TestB"]

    @pytest.mark.parametrize("text", ["0/4", "5/4", "1", "a/b", "1/0", ""])
    def test_a_part_that_makes_no_sense_is_refused(self, text):
        with pytest.raises(ValueError):
            ci_parts.parse_part(text)


class TestProblems:
    """The check that the parts together ran everything."""

    def test_a_complete_set_has_none(self):
        assert ci_parts.problems([_report(1, ["a"]), _report(2, ["b"])], 2) == []

    @pytest.mark.parametrize("reports, words", [
        ([], "expected one record"),
        ([_report(1, ["a", "b"])], "expected one record"),
        ([_report(1, ["a"]), _report(1, ["b"])], "expected one record"),
        ([_report(1, ["a"], parts=3), _report(2, ["b"], parts=3)], "expected one record"),
        ([_report(1, [], ()), _report(2, [], ())], "no tests"),
        ([_report(1, ["a"]), _report(2, [])], "ran in no part"),
        ([_report(1, ["a", "b"]), _report(2, ["b"])], "more than once"),
        ([_report(1, ["a"]), _report(2, ["b"], ("a", "b", "c"))], "collected different"),
    ])
    def test_each_gap_is_reported(self, reports, words):
        assert words in " ".join(ci_parts.problems(reports, 2))

    def test_the_command_fails_on_an_empty_folder(self, tmp_path):
        assert ci_parts.main(["check", str(tmp_path), "--parts", "2"]) == 1


class TestARealRun:
    """The plugin loaded into pytest itself, on a small suite."""

    @staticmethod
    def _run(folder: Path, *options: str) -> subprocess.CompletedProcess:
        """
        Run pytest on a folder with the plugin loaded.

        Args:
            folder (Path): Where the small suite is.
            *options (str): Further pytest options.

        Returns:
            subprocess.CompletedProcess: Its exit code and output.
        """
        return subprocess.run(
            [sys.executable, "-m", "pytest", str(folder), "-q", "-p", "tests.ci_parts",
             "-p", "no:cacheprovider", "--rootdir", str(folder), *options],
            capture_output=True, text=True, cwd=folder,
            env={**os.environ, "PYTHONPATH": str(_ROOT)})

    @pytest.fixture
    def suite(self, tmp_path) -> Path:
        """A folder with six tests in three groups, one of them skipped."""
        folder = tmp_path / "suite"
        folder.mkdir()
        (folder / "test_small.py").write_text(
            "import pytest\n"
            "class TestA:\n"
            "    def test_1(self): pass\n"
            "    def test_2(self): pass\n"
            "class TestB:\n"
            "    @pytest.mark.parametrize('x', ['p::q', 'r'])\n"
            "    def test_3(self, x): pass\n"
            "@pytest.mark.skip\n"
            "def test_4(): pass\n"
            "def test_5(): pass\n", encoding="utf-8")
        return folder

    def test_two_parts_run_every_test_once(self, suite, tmp_path):
        reports = tmp_path / "reports"
        reports.mkdir()
        for part in (1, 2):
            done = self._run(suite, "--part", f"{part}/2",
                             "--part-report", str(reports / f"{part}.json"))
            assert done.returncode == 0, done.stdout + done.stderr
        assert ci_parts.main(["check", str(reports), "--parts", "2"]) == 0
        ran = [json.loads(p.read_text())["finished"] for p in reports.iterdir()]
        assert all(ran) and sum(map(len, ran)) == 6
        # Losing one part's record must fail the check
        (reports / "2.json").unlink()
        assert ci_parts.main(["check", str(reports), "--parts", "2"]) == 1

    def test_without_part_everything_runs(self, suite):
        done = self._run(suite)
        assert "5 passed, 1 skipped" in done.stdout, done.stdout + done.stderr

    def test_a_bad_part_stops_the_run(self, suite):
        assert self._run(suite, "--part", "3/2").returncode == pytest.ExitCode.USAGE_ERROR


class TestTimings:
    """Reading how long classes took from a saved CI log."""

    def test_each_job_is_timed_on_its_own(self):
        def line(job, second, text):
            return f"{job}\tRun pytest\t2026-12-23T04:00:{second:02d}.0000000Z {text}"
        lines = [
            line("Part 1", 0, "collected 2 items"),
            line("Part 2", 1, "collected 1 item"),
            line("Part 1", 10, "tests/t.py::TestA::test_1 PASSED [ 50%]"),
            line("Part 2", 6, "tests/t.py::TestB::test_1[a b] PASSED [100%]"),
            line("Part 1", 11, "tests/t.py::TestC::test_quick PASSED [100%]"),
            "not a log line",
        ]
        assert ci_parts.seconds_from_log(lines) == {
            "tests/t.py::TestA": 10.0, "tests/t.py::TestB": 5.0}


class TestWorkflow:
    """The CI workflow starts, checks and requires the same parts."""

    def test_every_part_is_started_and_checked(self):
        text = _WORKFLOW.read_text(encoding="utf-8")
        parts = [int(n) for n in re.search(r"^ +part: \[(.*)\]$", text, re.M)[1].split(",")]
        assert parts == list(range(1, len(parts) + 1))
        assert re.findall(r"--part \$\{\{ matrix\.part \}\}/(\d+)", text) == [str(len(parts))]
        assert re.findall(r"ci_parts check \S+ --parts (\d+)", text) == [str(len(parts))]

    def test_the_required_check_cannot_be_skipped_by_a_failed_part(self):
        text = _WORKFLOW.read_text(encoding="utf-8")
        job = text[text.index("\n  test:\n"):]
        assert "name: Test (pytest)\n" in job
        assert "needs: [gate, test-part]\n" in job
        assert "if: always() && needs.gate.outputs.run_ci != 'false'\n" in job
        assert '[ "$RESULT" = "success" ]' in job
