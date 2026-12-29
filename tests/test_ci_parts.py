"""
File: test_ci_parts.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests that splitting the suite for CI never loses a test: that every test
    lands in exactly one part, that the check run afterwards notices a missing
    part or test, and that the CI workflow starts as many parts as it checks.
    Also tests which pull requests the workflow tests at all, and that every
    test reading a Markdown file is in a file it runs when one is edited.

Dependencies:
    tests/ci_parts.py, and .github/workflows/ci.yml read as text. Runs pytest
    in a second process on a small suite written to tmp_path, and two of the
    workflow's scripts under bash with a stand-in for GitHub's gh command.
    Imports nothing from kalshi_betting.

Notes:
    The workflow is read as text because no YAML reader is installed. The
    tests that run its scripts skip where there is no bash.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tests import ci_parts

_ROOT = Path(__file__).resolve().parent.parent
_WORKFLOW = _ROOT / ".github" / "workflows" / "ci.yml"
# How a test file reads the project's Markdown files: through the helper that
# reads the notes, or by a path, which names the docs folder, a page from that
# folder down, or one of the root's own files. Any other name ending in .md is
# left alone, since tests also write reports of their own
_READS_DOCUMENTS = re.compile(
    r"\b(?:import|from)\b.*\bclaude_docs\b"
    r"|[\"'](?:(?:guide|claude)/[\w/.-]+|README|CLAUDE)\.md[\"']"
    r"|[\"']docs(?:/[\w/.-]*)?[\"']")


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

    def test_the_required_check_waits_for_every_test_job(self):
        text = _WORKFLOW.read_text(encoding="utf-8")
        job = text[text.index("\n  test:\n"):]
        assert "name: Test (pytest)\n" in job
        assert "needs: [gate, docs-test, test-part]\n" in job
        assert ("if: always() && (needs.gate.outputs.run_ci != 'false' || "
                "needs.gate.outputs.run_docs != 'false')\n") in job


def _script(after: str) -> str:
    """
    Take one step's shell script out of the CI workflow.

    Args:
        after (str): Text that comes before the script and after any other.

    Returns:
        str: The lines under the first "run: |" after that text, unindented.
    """
    text = _WORKFLOW.read_text(encoding="utf-8")
    lines = text[text.index(after):].split("run: |\n", 1)[1].splitlines()
    indent = len(lines[0]) - len(lines[0].lstrip())
    body = []
    for line in lines:
        if line.strip() and len(line) - len(line.lstrip()) < indent:
            break
        body.append(line)
    return textwrap.dedent("\n".join(body))


def _bash(script: str, **env: str) -> subprocess.CompletedProcess:
    """
    Run a script the way GitHub does, stopping at the first command that fails.

    Args:
        script (str): The script.
        **env (str): Environment variables it reads, added to this process's.

    Returns:
        subprocess.CompletedProcess: Its exit code and output.
    """
    return subprocess.run(["bash", "-e", "-c", script], capture_output=True, text=True,
                          env={**os.environ, **env})


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
class TestWhatAPullRequestRuns:
    """The size gate's own script, and the required check's, run under bash."""

    @staticmethod
    def _gate(tmp_path: Path, files: list[tuple[str, int, int]], *, event: str = "pull_request",
              title: str = "A change", parents: int = 1) -> dict[str, str]:
        """
        Run the size gate on a made-up pull request.

        Args:
            tmp_path (Path): Where the stand-in for gh and the answer go.
            files (list[tuple[str, int, int]]): Each changed file's name,
                lines added and lines deleted.
            event (str): What started the workflow.
            title (str): The newest commit's title.
            parents (int): How many parents that commit has.

        Returns:
            dict[str, str]: What the gate decided, by output name.
        """
        listing = tmp_path / "files.tsv"
        listing.write_text("".join(f"{n}\t{a}\t{d}\n" for n, a, d in files), encoding="utf-8")
        gh = tmp_path / "gh"
        gh.write_text('#!/bin/sh\ncase "$*" in\n'
                      f'*/files*) cat "{listing}" ;;\n'
                      f"*parents*) echo {parents} ;;\n"
                      f"*message*) echo \"{title}\" ;;\n"
                      "*) exit 1 ;;\nesac\n", encoding="utf-8")
        gh.chmod(0o755)
        out = tmp_path / "output"
        out.touch()
        done = _bash(_script("- id: decide\n"), PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
                     EVENT=event, GITHUB_OUTPUT=str(out), GH_REPO="o/r", PR_NUMBER="1",
                     HEAD_SHA="abc")
        assert done.returncode == 0, done.stdout + done.stderr
        return dict(line.split("=", 1) for line in out.read_text().splitlines())

    @pytest.mark.parametrize("files, run_ci, run_docs", [
        # Documents alone, however many and however long
        ([("README.md", 400, 9), ("docs/guide/setup.md", 90, 0)], "false", "true"),
        ([("docs/README", 1, 0)], "false", "true"),
        ([("CLAUDE.MD", 1, 0)], "false", "true"),
        # One small code file: documents beside it do not count as files or lines
        ([("a.py", 25, 25)], "false", "false"),
        ([("a.py", 25, 25), ("CLAUDE.md", 300, 0), ("README.md", 5, 5)], "false", "true"),
        # Too long, or more than one code file
        ([("a.py", 26, 25)], "true", "false"),
        ([("a.py", 26, 25), ("CLAUDE.md", 1, 0)], "true", "true"),
        ([("a.py", 1, 0), ("b.py", 1, 0)], "true", "false"),
        # Names that only look like documents
        ([("readme.py", 1, 0), ("notes_md", 1, 0)], "true", "false"),
        # The CI and review workflows are not tested by the suite
        ([(".github/workflows/ci.yml", 99, 0), ("README.md", 1, 0)], "false", "true"),
        ([(".github/workflows/ci.yml", 99, 0)], "false", "false"),
    ])
    def test_the_size_gate_counts_only_code(self, tmp_path, files, run_ci, run_docs):
        assert self._gate(tmp_path, files) == {"run_ci": run_ci, "run_docs": run_docs}

    def test_a_push_to_main_runs_the_whole_suite(self, tmp_path):
        assert self._gate(tmp_path, [], event="push") == {"run_ci": "true", "run_docs": "false"}

    def test_a_pull_of_main_still_tests_the_documents(self, tmp_path):
        files = [("a.py", 99, 0), ("README.md", 1, 0)]
        got = self._gate(tmp_path, files, title="Merge branch 'main' into x", parents=2)
        assert got == {"run_ci": "true", "run_docs": "true", "main_pull": "true"}

    @pytest.mark.parametrize("run_docs, docs, run_ci, parts, passes", [
        ("true", "success", "true", "success", True),
        ("true", "success", "false", "skipped", True),
        ("false", "skipped", "true", "success", True),
        ("true", "failure", "false", "skipped", False),
        ("true", "failure", "true", "success", False),
        ("true", "success", "true", "failure", False),
        # The gate broke: it gave no answers, and nothing ran
        ("", "skipped", "", "skipped", False),
        ("false", "skipped", "", "skipped", False),
    ])
    def test_the_required_check_passes_only_when_what_was_asked_for_did(
            self, run_docs, docs, run_ci, parts, passes):
        done = _bash(_script("- name: Every test job that was asked for passed\n"),
                     RUN_DOCS=run_docs, DOCS_RESULT=docs, RUN_CI=run_ci, PARTS_RESULT=parts)
        assert (done.returncode == 0) is passes, done.stdout + done.stderr


class TestDocumentTestsAreNamedForIt:
    """CI runs tests/test_*_docs.py on every pull request that edits a Markdown
    file, so a test that reads one must be in a file with such a name."""

    def test_the_workflow_runs_the_files_by_that_name(self):
        assert "run: python3 -m pytest tests/test_*_docs.py -v\n" in _WORKFLOW.read_text(
            encoding="utf-8")
        assert list((_ROOT / "tests").glob("test_*_docs.py"))

    @pytest.mark.parametrize("line, reads", [
        ("from . import claude_docs", True),
        ("from tests import ci_parts, claude_docs", True),
        ("from tests.claude_docs import notes_text", True),
        ('(_ROOT / "README.md").read_text()', True),
        ('cls._lines("docs/guide/live-trading.md")', True),
        ('"notes", ["guide/backtest.md", "claude/run-commands.md"]', True),
        ('(_HERE.parent / "docs" / "guide" / "backtest.md").read_text()', True),
        ('(_ROOT / "docs/guide" / "setup.md").read_text()', True),
        ('_DOCS = _ROOT / "docs"', True),
        # A report the test wrote itself, and a comment that names a document
        ('(folder / "report.md").read_text()', False),
        ("# docs/claude/known-gotchas/orders-and-v2.md explains it", False),
    ])
    def test_each_way_of_reading_a_document_is_seen(self, line, reads):
        assert bool(_READS_DOCUMENTS.search(line)) is reads

    def test_no_other_test_file_reads_the_documents(self):
        named = {p.name for p in (_ROOT / "tests").glob("test_*_docs.py")}
        others = [p for p in (_ROOT / "tests").glob("test_*.py")
                  if p.name not in named and p != Path(__file__).resolve()]
        wrong = [p.name for p in others if _READS_DOCUMENTS.search(p.read_text(encoding="utf-8"))]
        assert not wrong, f"move the tests that read Markdown to a tests/test_*_docs.py: {wrong}"
