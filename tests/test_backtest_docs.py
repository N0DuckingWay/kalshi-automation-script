"""
File: test_backtest_docs.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Checks two things the documents say about the backtest command. The
    flags it refuses beside --dashboard-only must be listed whole, and every
    setting the guide says to change before running --new-models-only must be
    one the command accepts a change to.

Dependencies:
    kalshi_betting.backtest, for its list of flags and its check of the
    simulator's code, and tests/new_models_fixture.py, which works that check
    out for a text of config.py.

Notes:
    Its name ends in _docs.py because it reads Markdown files: CI
    (.github/workflows/ci.yml) runs every tests/test_*_docs.py file on each
    pull request that edits one.
"""
import ast
import re
from pathlib import Path

import pytest

from kalshi_betting import backtest
from tests import new_models_fixture as fixture

_DOCS = Path(__file__).resolve().parent.parent / "docs"


# ── The flags --dashboard-only refuses ────────────────────────────────────────

@pytest.mark.parametrize("notes", ["guide/backtest.md", "claude/run-commands.md",
                                   "claude/module-map/backtest-modules.md"])
def test_every_list_of_the_run_flags_is_whole(notes):
    """A flag that shapes a run is refused beside --dashboard-only, so each list must name it."""
    text = (_DOCS / notes).read_text(encoding="utf-8")
    listed = re.search(r"flags that shape a run \((.*?)\)\s+are\W+refused", text, re.S)[1]
    # The lists name these in words ("the ladder flags", say)
    in_words = {"same_event_ladders", "scheduled_close", "stale_quote_hours",
                "no_stale_quote_check", "max_volume_share", "no_volume_cap",
                "buy_min_days_to_close", "no_buy_min_days_to_close"}
    assert [flag for dest, flag in backtest._RUN_ONLY_FLAGS
            if dest not in in_words and flag not in listed] == []


# ── The settings to change before --new-models-only ───────────────────────────

def _training_settings() -> list[str]:
    """Every setting the guide says to change before an update, from its table."""
    guide = (_DOCS / "guide" / "backtest.md").read_text("utf-8")
    table = guide.split("| You changed | What is trained again |")[1].split("\n\n")[0]
    return sorted(set(re.findall(r"`(MODEL_[A-Z_]+)`", table)))


def _with_another_value(source: str, name: str) -> str:
    """config.py's text with one setting's value written another way."""
    found, = (statement for statement in ast.parse(source).body
              if isinstance(statement, (ast.Assign, ast.AnnAssign))
              and any(isinstance(target, ast.Name) and target.id == name for target in
                      getattr(statement, "targets", None) or [statement.target]))
    whole, value = (ast.get_source_segment(source, node) for node in (found, found.value))
    assert source.count(whole) == 1 and whole.endswith(value)
    return source.replace(whole, f"{whole.removesuffix(value)}({value}, None)[0]")


@pytest.mark.parametrize("name", _training_settings())
def test_a_training_setting_changed_in_config_leaves_the_simulators_check_alone(name):
    """
    Otherwise the command would refuse the very change it is for.

    The check follows every name a statement of config.py uses, the variable
    of a loop among them, so one new statement can pull a setting in.
    """
    before = fixture.config_source()
    after = _with_another_value(before, name)
    assert ast.dump(ast.parse(after)) != ast.dump(ast.parse(before))
    assert fixture.config_check(after) == fixture.config_check(before)
    # A setting the simulator does read would show
    seed = _with_another_value(before, "MODEL_SEED")
    assert fixture.config_check(seed) != fixture.config_check(before)
