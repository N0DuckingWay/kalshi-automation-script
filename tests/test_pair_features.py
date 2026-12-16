"""
File: test_pair_features.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Tests for pair_features.py, the names of the pair database's columns and
    their plain meanings: the hourly table's columns, written out here in
    full and in order; the list of columns a model may read, which never
    holds the pair's number or hour, a ticker, an outcome, a time or how long
    the pair lasted; the one-hot name check, which refuses any name that is
    not lower-case letters, digits and underscores starting with a letter,
    names another column, or repeats; and the meanings, one plain sentence or
    more for every column, built from config's values rather than typed.

Dependencies:
    Imports kalshi_betting.config and kalshi_betting.pair_features. The
    meanings' coverage of every real table and view is tested on the test
    database in tests/test_pair_db.py.

Notes:
    SNAPSHOT_COLUMNS is pinned literally below: a change to the hourly
    table's columns or their order fails here, and also needs a new
    config.PAIR_DATA_FORMAT.
"""
import ast
import inspect

import pytest

from kalshi_betting import config, pair_features

# The hourly table's columns after (pair_id, ts), in table order
_SNAPSHOT_COLUMNS = (
    "a_yes_ask", "a_yes_bid", "a_no_ask", "b_yes_ask", "b_yes_bid", "b_no_ask",
    "a_quote_age_h", "b_quote_age_h",
    "ask_spread", "bid_spread", "mid_spread", "gate_mid_spread",
    "cost", "fee", "break_even",
    "a_width", "b_width",
    "a_mid_chg_1h", "a_mid_chg_1d", "a_mid_chg_1w", "a_mid_chg_1m",
    "b_mid_chg_1h", "b_mid_chg_1d", "b_mid_chg_1w", "b_mid_chg_1m",
    "mid_spread_chg_1h", "mid_spread_chg_1d", "mid_spread_chg_1w", "mid_spread_chg_1m",
    "ask_spread_chg_1h", "ask_spread_chg_1d", "ask_spread_chg_1w", "ask_spread_chg_1m",
    "bid_spread_chg_1h", "bid_spread_chg_1d", "bid_spread_chg_1w", "bid_spread_chg_1m",
    "a_volume_1h", "a_volume_1d", "a_volume_1w", "a_volume_1m",
    "b_volume_1h", "b_volume_1d", "b_volume_1w", "b_volume_1m",
    "a_open_interest", "b_open_interest",
    "a_hours_to_deadline", "b_hours_to_deadline",
    "buyable",
)

# Columns a model must never read: the pair's number and hour, the tickers,
# the outcomes, the times and how long the pair lasted (any could give the
# outcome away), and the category and tag text the one-hot columns stand for
NEVER_MODEL_INPUTS = frozenset({
    "pair_id", "ts", "ticker", "ticker_a", "ticker_b", "event_ticker", "series",
    "result", "resolved_yes", "a_resolved_yes", "b_resolved_yes", "pair_paid", "impossible",
    "label_known_ts", "open_ts", "close_ts", "settlement_ts",
    "first_ts", "last_ts", "hours",
    "category", "tags", "a_category", "b_category", "a_tags", "b_tags",
    "title", "a_title", "b_title", "event_title", "subtitle", "group_key",
})

_ONEHOT = ("a_cat_crypto", "a_tag_btc", "b_cat_crypto", "b_tag_btc")


class TestSnapshotColumns:
    """The hourly table's columns, their order and where their names come from."""

    def test_the_columns_written_out(self):
        assert pair_features.SNAPSHOT_COLUMNS == _SNAPSHOT_COLUMNS
        assert len(set(_SNAPSHOT_COLUMNS)) == len(_SNAPSHOT_COLUMNS) == 50

    def test_the_window_names_follow_config_s_windows(self, monkeypatch):
        # The movement and volume names are built from config's window
        # suffixes, in that tuple's order: two windows give two of each
        monkeypatch.setattr(config, "PAIR_FEATURE_WINDOWS", (("2h", 7_200), ("3d", 259_200)))
        rebuilt = pair_features._snapshot_columns()
        assert [name for name in rebuilt if name.startswith("a_mid_chg_")] == [
            "a_mid_chg_2h", "a_mid_chg_3d"]
        assert [name for name in rebuilt if "_volume_" in name] == [
            "a_volume_2h", "a_volume_3d", "b_volume_2h", "b_volume_3d"]
        assert len(rebuilt) == 50 - 7 * 2

    def test_no_snapshot_column_is_a_never_input(self):
        assert not NEVER_MODEL_INPUTS & set(pair_features.SNAPSHOT_COLUMNS)


class TestModelInputColumns:
    """The columns a model may read: never an outcome, a ticker, a time or a lifetime."""

    def test_the_order(self):
        assert pair_features.model_input_columns(_ONEHOT) == (
            _SNAPSHOT_COLUMNS + ("ladder", "gap_days") + _ONEHOT)
        # The one-hot names keep the order given
        assert pair_features.model_input_columns(reversed(_ONEHOT))[-4:] == tuple(
            reversed(_ONEHOT))
        assert pair_features.model_input_columns(()) == _SNAPSHOT_COLUMNS + ("ladder", "gap_days")

    def test_it_never_holds_a_column_that_could_give_the_outcome_away(self):
        for onehot in ((), _ONEHOT):
            assert not NEVER_MODEL_INPUTS & set(pair_features.model_input_columns(onehot))

    def test_every_listed_column_has_a_meaning_or_is_one_hot(self):
        for name in pair_features.model_input_columns(_ONEHOT):
            assert name in pair_features.COLUMN_MEANINGS or name in _ONEHOT, name

    @pytest.mark.parametrize("bad", [
        "A_cat_crypto",           # upper case
        "a cat",                  # a space
        'a_cat_"x',               # a double quote
        "a_cat_x'",               # a single quote
        "a_cat_x;drop",           # a semicolon
        "a-cat",                  # a hyphen
        "",                       # empty
        "1_cat",                  # starts with a digit
        "_cat",                   # starts with an underscore
        "a_cat_é",                # a letter outside a to z
        "pair_id", "ts", "ladder", "gap_days", "a_yes_ask", "buyable",  # other columns
        "pair_paid", "ticker_a", "label", "key",                        # ... of any table
        "rowid", "oid",           # SQLite's own row number
        None, 1,                  # not a string
    ])
    def test_a_bad_one_hot_name_is_refused(self, bad):
        with pytest.raises(ValueError):
            pair_features.model_input_columns(("a_cat_crypto", bad))
        with pytest.raises(ValueError):
            pair_features.checked_onehot_names([bad])

    def test_a_repeated_one_hot_name_is_refused(self):
        with pytest.raises(ValueError, match="twice"):
            pair_features.model_input_columns(("a_cat_crypto", "a_tag_btc", "a_cat_crypto"))

    def test_a_bare_string_is_refused_not_read_letter_by_letter(self):
        with pytest.raises(ValueError, match="collection"):
            pair_features.checked_onehot_names("a_cat_crypto")

    def test_good_names_come_back_in_order(self):
        assert pair_features.checked_onehot_names(iter(_ONEHOT)) == _ONEHOT
        assert pair_features.checked_onehot_names(["a_tag_2024_election"]) == (
            "a_tag_2024_election",)


class TestColumnMeanings:
    """One plain meaning per column, built from config's values."""

    def test_every_snapshot_column_and_every_pair_input_has_one(self):
        for name in (*_SNAPSHOT_COLUMNS, *pair_features.PAIR_INPUT_COLUMNS):
            assert name in pair_features.COLUMN_MEANINGS, name

    def test_each_is_a_plain_sentence(self):
        for name, meaning in pair_features.COLUMN_MEANINGS.items():
            assert isinstance(meaning, str) and meaning.strip() == meaning, name
            assert meaning[0].isupper() or meaning[0].isdigit(), name
            assert meaning.endswith("."), name
            assert "  " not in meaning, name

    def test_the_figures_come_from_config(self):
        meanings = pair_features.COLUMN_MEANINGS
        # The quote age limit and the candles' highest NO ask, as config sets them
        assert f"{config.PAIR_FEATURE_MAX_CARRY_HOURS} hours (7 days)" in meanings[
            "a_quote_age_h"]
        assert f"${config.CANDLE_NO_ASK_CEILING:.2f} when nobody bids YES" in meanings[
            "b_no_ask"]
        assert f"${config.CANDLE_NO_ASK_CEILING:.2f}" in meanings["gate_mid_spread"]
        # Each window's length in words
        assert "over the last hour" in meanings["a_mid_chg_1h"]
        assert "over the last day" in meanings["mid_spread_chg_1d"]
        assert "over the last 7 days" in meanings["ask_spread_chg_1w"]
        assert "over the last 30 days" in meanings["b_volume_1m"]

    def test_the_outcome_meanings_name_the_three_cells_and_the_impossible_one(self):
        paid = pair_features.COLUMN_MEANINGS["pair_paid"]
        assert "1 when it paid $1" in paid and "0 when it paid $0" in paid
        assert "NULL" in paid and "A YES with B NO" in paid
        assert "never from the market's recorded close" in pair_features.COLUMN_MEANINGS[
            "a_hours_to_deadline"]

    @pytest.mark.parametrize(("seconds", "words"), [
        (3_600, "hour"), (7_200, "2 hours"), (86_400, "day"), (604_800, "7 days"),
        (2_592_000, "30 days"), (90, "90 seconds")])
    def test_window_words(self, seconds, words):
        assert pair_features._window_words(seconds) == words


class TestImports:
    """pair_features may sit on the live trading path: it imports config and the standard library only."""

    def test_it_imports_config_alone_from_the_package(self):
        tree = ast.parse(inspect.getsource(pair_features))
        package = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level:
                package |= {alias.name for alias in node.names}
                if node.module:
                    package.add(node.module)
            elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
                    "kalshi_betting"):
                package.add(node.module)
            elif isinstance(node, ast.Import):
                package |= {alias.name for alias in node.names
                            if alias.name.startswith("kalshi_betting")}
        assert package == {"config"}
