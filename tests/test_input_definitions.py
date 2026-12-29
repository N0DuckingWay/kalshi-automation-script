"""
File: test_input_definitions.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Checks the short definitions the Models page shows for the models' input
    columns (kalshi_betting/input_definitions.py): every column a model can
    read has one and no other does, each is short, and each formula gives the
    number the models' own first step works out.

Dependencies:
    kalshi_betting's input_definitions, config, event_types and
    pair_features, and the made-up stored rows of tests/test_model_wrappers.py.

Notes:
    Offline. The formulas behind the columns handed on as stored (net buying,
    the neighbours' pace and the volatilities) are worked out by hand in
    tests/test_pair_features.py.
"""
import numpy as np
import pytest

from kalshi_betting import config, event_types, input_definitions, pair_features

from .test_model_wrappers import _made, _step, _stored

_DEFINITIONS = input_definitions.DEFINITIONS
_LEAST = config.MODEL_RESHAPE_LEAST_PRICE


def test_every_column_a_model_reads_is_defined_and_no_other_is():
    assert set(_DEFINITIONS) == {*config.MODEL_RESHAPED_COLUMNS,
                                 *pair_features.KEPT_AS_STORED_COLUMNS}


@pytest.mark.parametrize("name", _DEFINITIONS)
def test_a_definition_is_short_and_whole(name):
    what, formula = _DEFINITIONS[name]
    assert what[0].isupper() and what.endswith(".") and 5 <= len(what.split()) <= 50
    # Only a yes or a no and a count of days say all there is to say in words
    assert bool(formula) != (name in {"a_no_bid", "gap_days", *event_types.EVENT_TYPE_COLUMNS})
    # The formula follows "Formula:" on the page
    assert not formula.endswith(".")


# Two hours of a made-up pair with every number the first step reads: A asks 40c and
# bids 36c, B asks 60c and bids 58c, then a pair near its first deadline whose A has
# no bid. Each earlier price is known over 1 hour and 7 days in the first
_HOURS = dict(
    a_yes_ask=[0.40, 0.03], a_yes_bid=[0.36, np.nan], b_yes_ask=[0.60, 0.22],
    b_yes_bid=[0.58, 0.18], gate_mid_spread=[0.21, 0.18], a_hours_to_deadline=[240, 5],
    b_hours_to_deadline=[480, 197], gap_days=[10, 8], a_quote_age_h=[0, 7],
    b_quote_age_h=[3, 40], a_open_interest=[0, 12_000], b_open_interest=[99, 450],
    **{f"{leg}_volume_{end}": [size * step, 3 * size] for leg, step in (("a", 2), ("b", 5))
       for end, size in (("1h", 1), ("1d", 40), ("1w", 90), ("1m", 700))},
    **{f"{name}_{end}": [move, np.nan] for end in ("1h", "1w") for name, move in (
        ("a_mid_chg", 0.08), ("b_mid_chg", -0.01), ("ask_spread_chg", -0.10),
        ("bid_spread_chg", -0.08))})


def _ln_odds(price):
    """ln(p / (1 - p)), with p kept between the least price and 1 less it."""
    held = np.clip(price, _LEAST, 1 - _LEAST)
    return np.log(held / (1 - held))


def _by_formula() -> dict[str, np.ndarray]:
    """
    Work every column of _HOURS with a formula out again, as its definition words it.

    Returns:
        dict[str, np.ndarray]: Column -> its two values. The category and tag
            scores, which need results to learn from, are left out.
    """
    was = {name: np.array(values, dtype=float) for name, values in _HOURS.items()}
    bid = {leg: np.nan_to_num(was[f"{leg}_yes_bid"]) for leg in "ab"}
    price = {leg: (was[f"{leg}_yes_ask"] + bid[leg]) / 2 for leg in "ab"}
    # Where its definition says so, a missing bid counts as 1 cent
    cent = {leg: (was[f"{leg}_yes_ask"] + np.nan_to_num(was[f"{leg}_yes_bid"], nan=0.01)) / 2
            for leg in "ab"}
    first = np.maximum(was["a_hours_to_deadline"], config.MODEL_RESHAPE_LEAST_HOURS)
    between = was["b_hours_to_deadline"] - was["a_hours_to_deadline"]
    out = {
        "price_odds": _ln_odds(1 - (cent["b"] - cent["a"])),
        "a_price_odds": _ln_odds(price["a"]),
        "gap_over_pace": (cent["b"] - cent["a"]) - (
            1 - (1 - price["a"]) ** (1 + between / first) - price["a"]),
        "b_turnover": np.log(1 + was["b_volume_1w"]) - np.log(1 + was["b_open_interest"]),
        "b_pickup": np.log(1 + was["b_volume_1d"]) - np.log(1 + was["b_volume_1w"] / 7),
        # 7 days back in the first hour, nothing in the second
        "longest_hours_log": np.log(1 + np.array([168.0, 0.0]))}
    for leg in "ab":
        out[f"{leg}_width"] = was[f"{leg}_yes_ask"] - bid[leg]
        out[f"{leg}_hours_left_log"] = np.log(1 + was[f"{leg}_hours_to_deadline"])
        out[f"{leg}_quote_age_log"] = np.log(1 + was[f"{leg}_quote_age_h"])
        out[f"{leg}_open_interest_log"] = np.log(1 + was[f"{leg}_open_interest"])
        for end in ("1h", "1d", "1w", "1m"):
            out[f"{leg}_volume_{end}_log"] = np.log(1 + was[f"{leg}_volume_{end}"])
    # At the start of both periods A was at 30c and B at 60c, and B's width less A's
    # was 2c more than it is now
    then = {"a": price["a"] - 0.08, "b": price["b"] + 0.01}
    moves = {"a_price_move": _ln_odds(price["a"]) - _ln_odds(then["a"]),
             "price_move": (_ln_odds(1 - (price["b"] - price["a"]))
                            - _ln_odds(1 - (then["b"] - then["a"]))),
             "width_move": np.array([-0.02, np.nan])}
    for name, move in moves.items():
        for end in ("1h", "1w", "longest"):
            out[f"{name}_{end}"] = np.array([move[0], np.nan])
        out[f"{name}_1d"] = np.full(2, np.nan)
    return out


def test_each_formula_gives_the_number_the_model_reads():
    """A formula nobody checks can go wrong the day the step behind it changes."""
    made, told = _made(_stored(2, **_HOURS)), _by_formula()
    handed_on = {name for name in config.MODEL_RESHAPED_COLUMNS if "diff_pct" in name}
    # Every formula of a column the first step makes, but the two scores (the next test)
    assert set(told) == {name for name in config.MODEL_RESHAPED_COLUMNS if _DEFINITIONS[name][1]
                         } - handed_on - {"category_score", "tag_score"}
    for name, values in told.items():
        np.testing.assert_allclose(made[name], values, rtol=1e-4, atol=2e-5, err_msg=name)


def test_with_no_bid_now_a_price_move_compares_asking_prices_alone():
    # A day ago somebody offered 36c for contract A. Now nobody does, and its asking price is
    # the same 40c, so its price halfway between the two has fallen but the column says no move
    still = {f"{name}_{end}": 0.0 for name in ("b_mid_chg", "ask_spread_chg")
             for end in ("1h", "1d")}
    made = _made(_stored(a_yes_bid=np.nan, **still))
    for column in ("a_price_move", "price_move"):
        assert made[f"{column}_1d"] == made[f"{column}_longest"] == 0.0
        assert np.isnan(made[f"{column}_1h"])
        for end in ("1d", "1w", "longest"):
            assert "only its asking prices are compared" in _DEFINITIONS[f"{column}_{end}"][0]
        assert "Empty when nobody is offering to buy A now" in _DEFINITIONS[f"{column}_1h"][0]


def test_the_percent_differences_are_200_times_the_gap_over_the_sum():
    a, b = np.array([0.0, 30.0, 10.0]), np.array([5.0, 10.0, 0.0])
    np.testing.assert_allclose(pair_features._percent_difference(a, b), 200 * (b - a) / (b + a))


def test_a_category_score_is_the_formula_of_its_definition():
    pull = config.MODEL_RESHAPE_SCORE_PULL
    # Six events of one pair and one hour each: four in crypto, two in no category
    paid, crypto = np.array([1, 1, 1, 0, 0, 1]), np.array([1, 1, 1, 1, 0, 0])
    rows = _stored(6, gate_mid_spread=0.21, a_cat_crypto=crypto, b_cat_crypto=crypto)
    made = _step().fit(rows, paid, events=np.arange(6)).transform(rows)
    beat = paid - 0.79
    score = 4 / (4 + pull) * (beat[:4].mean() - beat.mean())
    place = list(config.MODEL_RESHAPED_COLUMNS).index("category_score")
    np.testing.assert_allclose(made[:, place], [score] * 4 + [0.0] * 2, atol=1e-6)
