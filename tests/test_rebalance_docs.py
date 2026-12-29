"""
File: test_rebalance_docs.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Checks that the written steps for turning on live rebalancing say what
    the bot really prints. The steps are in the project's notes (CLAUDE.md
    and docs/claude/) and in the guide (docs/guide/live-trading.md), and a
    person follows them before letting the bot sell with real money.

Dependencies:
    tests/claude_docs.py, which reads the notes as one text, and
    kalshi_betting's config and seller, whose messages the steps quote.

Notes:
    Its name ends in _docs.py because it reads Markdown files: CI
    (.github/workflows/ci.yml) runs every tests/test_*_docs.py file on each
    pull request that edits one.
"""
import dataclasses
import inspect
import pathlib
import re

from kalshi_betting import config
from kalshi_betting import seller as seller_mod

from . import claude_docs


class TestLiveRebalanceTextsSayWhatARunDoes:
    """The written first-run steps for rebalancing must quote what a run and
    the seed page say: the "Live settings:" words, the number of settings the
    page shows changing, and the add-on lines seller logs. The texts quoted
    from the code are checked against the code itself. The source's
    whitespace is collapsed first, so wrapped sentences match."""

    @staticmethod
    def _raw(doc: str) -> str:
        """A document of the repo; "CLAUDE.md" is the notes as a whole, the
        root file and every file under docs/claude/."""
        if doc == "CLAUDE.md":
            return claude_docs.notes_text()
        return (pathlib.Path(__file__).resolve().parent.parent / doc).read_text(
            encoding="utf-8")

    @classmethod
    def _lines(cls, doc: str) -> list[str]:
        """A document of the repo root, as its lines."""
        return cls._raw(doc).splitlines()

    @classmethod
    def _guide_section(cls, heading: str) -> str:
        """One section of the guide's live-trading page (docs/guide/live-trading.md,
        which holds the live steps the short README.md leaves out), from its
        heading to the next heading of its level."""
        return ("\n".join(cls._lines("docs/guide/live-trading.md"))
                .split(heading, 1)[1].split("\n### ", 1)[0])

    @staticmethod
    def _source_text(obj) -> str:
        """An object's source as running text: string literals continued on the
        next line are joined, and runs of whitespace become single spaces, so a
        message split over lines reads as one sentence."""
        source = re.sub(r'(?<!\\)"\s*\n\s*(?:f|r|rf|fr)?"', "", inspect.getsource(obj))
        return " ".join(source.split())

    @classmethod
    def _rebalance_steps(cls) -> str:
        """The notes' first-run order for rebalancing: the one section with that
        heading, up to the next heading of its level or above."""
        [_, steps] = cls._raw("CLAUDE.md").split("\n## First-run order for rebalancing\n")
        return re.split(r"\n##? ", steps, maxsplit=1)[0]

    def test_the_step_texts_are_what_the_code_says(self):
        # The "Live settings:" words the steps tell a reader to look for, and the
        # number of settings the seed page shows changing after step (1)
        steps = self._rebalance_steps()
        line = config.describe_live_settings(config.LIVE_DEFAULTS_SEED)
        assert "| rebalance yes | min price movement any |" in line
        assert "| rebalance yes | min price movement 10c |" in config.describe_live_settings(
            dataclasses.replace(config.LIVE_DEFAULTS_SEED, min_price_move=0.1))
        assert "or the minimum chosen, `min price movement 10c`" in steps
        step_one = dataclasses.replace(config.LIVE_DEFAULTS_SEED, rebalance=False)
        rows = config.live_settings_changes(step_one, config.LIVE_DEFAULTS_SEED)
        changed = sum(1 for *_, change in rows if change)
        assert f"the page shows {changed} of {len(rows)} settings change" in steps
        section = self._guide_section("### Turn on live rebalancing")
        assert f"the page shows {changed} of {len(rows)} settings change" in section
        # The add-on lines step (3) names, as seller logs them
        assert '"Add-on check: %s' in self._source_text(seller_mod._add_on_one)
        assert '"Not adding to %s: %s"' in self._source_text(seller_mod._add_on_one)
        assert ('"Held pairs that may be added to this run: %d of %d"'
                in self._source_text(seller_mod._log_add_on_summary))
