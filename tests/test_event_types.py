"""
File: test_event_types.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests for event_types.py, the fixed rules that say what kind of event a
    question is about and who decides it. They run on titles Kalshi has
    really listed: one or more for each event type, the titles that come
    close to a type without being one (a press release is not a departure,
    the Department of Labor is not a departure either), and questions no rule
    knows. They also check the shape of the answer: every column always
    there, each 0 or 1, at most one type and at most one "who decides".

Dependencies:
    Imports kalshi_betting.event_types and pair_features (whose column names
    the event types must not repeat). Offline; reads no file.
"""
import ast
from pathlib import Path

import pytest

from kalshi_betting import event_types, pair_features

ONE, GROUP, NO_ONE = event_types.ONE, event_types.GROUP, event_types.NO_ONE


def _marked(event_title, title=None):
    """The names of the columns the rules set to 1 for one question."""
    return {name for name, value in
            event_types.event_type_columns(event_title, title).items() if value}


# (event title, market title, the columns that must be 1)
_REAL_TITLES = [
    ("When will Anduril officially announce an IPO?", "When will Anduril IPO?",
     {"type_ipo", ONE}),
    ("Will the Clarity Act become law?",
     "Will a crypto market structure bill becomes law before Oct 1, 2026?",
     {"type_becomes_law", GROUP}),
    ("When will the Senate vote on the Clarity Act?", "Will the Senate vote on CLARITY Act?",
     {"type_vote", GROUP}),
    ("When will Chicago's City Council pass its 2027 budget?",
     "Will Chicago's City Council pass its 2027 budget before Dec 17, 2026?",
     {"type_vote", GROUP}),
    ("When will Todd Blanche be confirmed?",
     "Will Trump's first announced Attorney General pick be confirmed as Attorney General "
     "before Jul 1, 2026?", {"type_appointment", GROUP}),
    ("When will Trump's Attorney General pick be announced?", None, {"type_appointment", ONE}),
    # Starting in an office can follow a pick, a vote or an election
    ("When will Jay Clayton be sworn in?", None, {"type_appointment"}),
    ("Bryan Bedford out as FAA Administrator?",
     "Will Bryan Bedford be out as FAA Administrator before Dec 1, 2026?",
     {"type_departure", ONE}),
    ("When will Eric Adams drop out?",
     "Will Eric Adams drop out of the 2025 New York City mayoral election before Oct 1, 2025?",
     {"type_departure", ONE}),
    ("Will Keir Starmer resign?", "Will Keir Starmer resign before Dec 1, 2026?",
     {"type_departure", ONE}),
    ("Will Trump publicly criticize Kevin Warsh?", None, {"type_statement", ONE}),
    ("When will Trump visit China?", "Will Donald Trump visit China before Apr 17, 2026?",
     {"type_meeting", ONE}),
    ("When will Canada and the US finalize a trade deal?", None, {"type_deal", GROUP}),
    ("Will DoorDash acquire Instacart?", None, {"type_deal", GROUP}),
    ("When will Canada raise tariffs on the US?", None, {"type_order", ONE}),
    ("Grand Theft Auto VI: Release date", "WIll GTA6 be released by Aug 31, 2025?",
     {"type_release", ONE}),
    ("When will Alta open for the 26/27 winter season?", "Will Alta open before Dec 6, 2026?",
     {"type_opening", ONE}),
    ("SpaceX Starship 11th launch?", "Will SpaceX launch another Starship by Oct 15, 2025?",
     {"type_space_launch", ONE}),
    ("When will the next Category 5 hurricane form?", None, {"type_weather", NO_ONE}),
    ("When will Bitcoin hit $150k?", None, {"type_price_level", NO_ONE}),
    ("When will NJ Transit workers go on strike?", None, {"type_strike", GROUP}),
    ("Fernando Tatis Jr.: Next Home Run", None, {"type_sports", NO_ONE}),
    # Who decides is known, what kind of event it is is not
    ("Will Trump accept the Qatari jet?", None, {ONE}),
    ("When will the House leave for its pre-election recess?", None, {GROUP}),
]

# Titles whose words come close to a type they are not
_NEAR_MISSES = [
    # A vote on a bill is a vote, not the bill becoming law
    ("When will the PROMISE Act pass the Senate?",
     "Will legislation that raises benefits pass the Senate before Dec 1, 2026?",
     "type_becomes_law", {"type_vote", GROUP}),
    # Asking for someone's resignation is a statement
    ("Will the governor call for her resignation?", None, "type_departure",
     {"type_statement", ONE}),
    # "Department" holds "depart"
    ("Will the Department of Labor move its headquarters?", None, "type_departure", set()),
    # A case reopened is not a place opening
    ("Will the FBI reopen its investigation?", None, "type_opening", set()),
    # The words of a deal coming out are a release
    ("Will the text of the trade agreement be released?", None, "type_deal",
     {"type_release", ONE}),
    # A number with no dollar sign is not a market price
    ("Will the approval rating be above 60?", None, "type_price_level", set()),
    # Something named after a person is not that person deciding
    ("Will Trump's name be on the ballot?", None, ONE, set()),
]


class TestLabels:
    """What the rules say about real titles."""

    @pytest.mark.parametrize(("event_title", "title", "marked"), _REAL_TITLES)
    def test_a_real_title(self, event_title, title, marked):
        assert _marked(event_title, title) == marked

    @pytest.mark.parametrize(("event_title", "title", "not_this", "marked"), _NEAR_MISSES)
    def test_a_title_that_only_comes_close(self, event_title, title, not_this, marked):
        assert not_this not in _marked(event_title, title)
        assert _marked(event_title, title) == marked

    def test_every_type_and_every_decider_has_a_real_title_here(self):
        assert set().union(*(marked for _, _, marked in _REAL_TITLES)) == set(
            event_types.EVENT_TYPE_COLUMNS)

    def test_the_two_deadlines_of_a_question_get_one_label(self):
        # Only the date differs between a pair's two contracts
        for event_title, title, marked in _REAL_TITLES:
            if title and "before Dec 1, 2026" in title:
                later = title.replace("Dec 1, 2026", "Jan 15, 2027")
                assert _marked(event_title, later) == marked

    def test_a_question_no_rule_knows_gets_no_label(self):
        assert _marked("Will the U.S. confirm that aliens exist?") == set()
        assert _marked(None, None) == _marked("", "") == set()

    def test_capitals_do_not_matter(self):
        assert _marked("WHEN WILL ANDURIL IPO?") == _marked("when will anduril ipo?") == {
            "type_ipo", ONE}

    def test_a_title_missing_on_one_side_still_reads(self):
        assert _marked(None, "Will Anduril IPO before Dec 1, 2026?") == {"type_ipo", ONE}

    @pytest.mark.parametrize("bad", [5, ["IPO"], b"IPO"])
    def test_a_title_that_is_not_text_is_refused(self, bad):
        with pytest.raises(ValueError):
            event_types.event_type_columns(bad, "x")
        with pytest.raises(ValueError):
            event_types.event_type_columns("x", bad)


class TestColumns:
    """The shape of the answer."""

    def test_the_columns_written_out(self):
        assert event_types.EVENT_TYPE_COLUMNS == (
            "type_ipo", "type_becomes_law", "type_vote", "type_appointment", "type_departure",
            "type_statement", "type_meeting", "type_deal", "type_order", "type_release",
            "type_opening", "type_space_launch", "type_weather", "type_price_level",
            "type_strike", "type_sports",
            "decided_by_one", "decided_by_group", "decided_by_no_one")

    def test_every_answer_holds_every_column_as_0_or_1(self):
        for event_title, title, _ in _REAL_TITLES:
            columns = event_types.event_type_columns(event_title, title)
            assert tuple(columns) == event_types.EVENT_TYPE_COLUMNS
            assert all(type(value) is int and value in (0, 1) for value in columns.values())
            types = [name for name in columns if name.startswith("type_") and columns[name]]
            deciders = [name for name in (ONE, GROUP, NO_ONE) if columns[name]]
            assert len(types) <= 1 and len(deciders) <= 1

    def test_every_column_has_a_meaning(self):
        assert tuple(event_types.EVENT_TYPE_MEANINGS) == event_types.EVENT_TYPE_COLUMNS
        assert all(text.startswith("1 when ") for text in event_types.EVENT_TYPE_MEANINGS.values())

    def test_no_name_repeats_an_hourly_column(self):
        assert not set(event_types.EVENT_TYPE_COLUMNS) & set(pair_features.SNAPSHOT_COLUMNS)

    def test_it_imports_nothing_of_the_package(self):
        # The live path reads it, so it must stay free of the backtest and of Kalshi
        tree = ast.parse(Path(event_types.__file__).read_text(encoding="utf-8"))
        imported = {node.module if isinstance(node, ast.ImportFrom) else name.name
                    for node in ast.walk(tree) if isinstance(node, ast.Import | ast.ImportFrom)
                    for name in node.names}
        assert imported == {"re", "dataclasses"}
