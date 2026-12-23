"""
File: test_glossary.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Tests for glossary.py, the dictionary of the dashboards' scores: every
    term is complete, listed once and tagged with a known page, a page lists
    only its own terms, every cell is escaped, the Terms link points at the
    section's id, the heading clears the sticky filter bar, the tier-floor
    figures and the Rebalance wait match config's, the Rebalance, Min. price
    movement and "Rebalance until" entries sit after Size cap, the Rebalance entry
    on the backtest and Models pages and the other two on the backtest page
    alone, the Per-category k entry sits just before Spread band on the
    backtest page alone and names what it holds, the Pairs page lists the five
    terms it shares with the others and the terms of its own, its Quote age
    entry names config's limit, the Models page lists the entries it shows (the
    backtest figures its money rows use, tagged for both pages, and its own
    forecast terms) and no other page's list changes, and the module imports
    only the standard library.
"""

import ast
import re
import sys
from pathlib import Path

import pytest

from kalshi_betting import config, glossary


class TestTerms:
    def test_every_term_has_a_meaning_a_reason_and_known_pages(self):
        assert glossary.TERMS
        for term, meaning, reason, pages in glossary.TERMS:
            assert all(isinstance(cell, str) and cell.strip()
                       for cell in (term, meaning, reason)), term
            assert pages and set(pages) <= set(glossary.PAGES), term

    def test_terms_are_unique(self):
        names = [entry[0] for entry in glossary.TERMS]
        assert len(names) == len(set(names))

    def test_the_dictionary_stays_brief(self):
        # Room for the pages' terms together: the backtest page's (its bar's
        # two model menus included), the Data page's, the Pairs page's and
        # the Models page's
        assert 15 <= len(glossary.TERMS) <= 62

    def test_the_renamed_terms_are_named_as_asked(self):
        names = {entry[0] for entry in glossary.TERMS}
        for name in ("95% CI (under k̂)", "Calibration curve (reliability chart)",
                     "Split-half check (H1 / H2)", "Top event (return without it)",
                     "Ladder / cross-event pair", "Spread band", "Tier floors", "Fills",
                     "Portfolio value"):
            assert name in names, name
        for old in ("95% interval", "Reliability chart", "Split-half check",
                    "Without top event"):
            assert old not in names, old

    def test_the_tier_floor_text_matches_config(self):
        text = {t: m for t, m, _, _ in glossary.TERMS}["Tier floors"]
        short = f"{config.MIN_PRICE_DIFF_SHORT_GAP * 100:.0f} cents"
        long_ = f"{config.MIN_PRICE_DIFF_LONG_GAP * 100:.0f} cents"
        assert f"{config.SHORT_DEADLINE_GAP_DAYS} days apart or fewer" in text
        assert f"at least {short}" in text
        assert f"{config.SHORT_DEADLINE_GAP_DAYS + 1} to {config.MAX_DEADLINE_GAP_DAYS} " \
               "days apart" in text
        assert f"at least {long_}" in text

    def test_the_rebalance_terms_follow_size_cap_on_the_backtest_page(self):
        # They name three choices of the backtest page's filter bar, which sit
        # right after Size cap there, in the bar's order, so the Data page
        # does not list them. The Models page shows the Rebalance entry alone,
        # in its note on what every column ran with; the other two name menus
        # of the backtest page's bar
        names = [entry[0] for entry in glossary.TERMS]
        at = names.index("Size cap")
        rebalancing = ["Rebalance", "Min. price movement", "Rebalance until"]
        assert names[at + 1:at + 4] == rebalancing
        pages = {entry[0]: entry[3] for entry in glossary.TERMS}
        assert pages["Rebalance"] == (glossary.PAGE_BACKTEST, glossary.PAGE_MODELS)
        for name in rebalancing[1:]:
            assert pages[name] == (glossary.PAGE_BACKTEST,), name
        data = {t for t, _, _ in glossary.terms_for(glossary.PAGE_DATA)}
        assert not data & set(rebalancing)
        models = {t for t, _, _ in glossary.terms_for(glossary.PAGE_MODELS)}
        assert models & set(rebalancing) == {"Rebalance"}

    def test_the_model_menus_come_first_of_the_bar_s_terms_on_the_backtest_page(self):
        # The bar puts Model based trading and Model first, before
        # Per-category k; only the backtest page has the bar
        names = [entry[0] for entry in glossary.TERMS]
        at = names.index("Per-category k")
        assert names[at - 2:at] == ["Model based trading", "Model"]
        pages = {entry[0]: entry[3] for entry in glossary.TERMS}
        assert pages["Model based trading"] == pages["Model"] == (glossary.PAGE_BACKTEST,)
        text = {t: m for t, m, _, _ in glossary.TERMS}
        # Its words name every value "Yes" holds as model mode holds them,
        # and the settings left free
        for words in ("spread band 0-1", "tier floors off", "Skip if closing within off",
                      "no selling", "size cap", "Rebalance until", "exclusions"):
            assert words in text["Model based trading"]
        assert config.MODEL_FIXED_TOGGLES["spread_band"] == (0.0, 1.0)
        assert config.MODEL_FIXED_TOGGLES["tier_floors"] is False
        assert config.MODEL_FIXED_TOGGLES["sell_at"] is None
        assert config.MODEL_FIXED_TOGGLES["buy_min_days_to_close"] is None
        for kind in config.MODEL_KINDS:
            assert config.MODEL_NAMES[kind] in text["Model"]

    def test_per_category_k_comes_first_of_the_bar_s_terms_on_the_backtest_page(self):
        # The bar puts its Per-category k menu first, before Spread band; the
        # Data page has no bar, so it does not list the term
        names = [entry[0] for entry in glossary.TERMS]
        assert names[names.index("Spread band") - 1] == "Per-category k"
        pages = {entry[0]: entry[3] for entry in glossary.TERMS}
        assert pages["Per-category k"] == (glossary.PAGE_BACKTEST,)
        data = {t for t, _, _ in glossary.terms_for(glossary.PAGE_DATA)}
        assert "Per-category k" not in data
        # Its words name every value "Yes" holds, as config holds them, and
        # the two settings left free, then the two live runs still read
        text = {t: m for t, m, _, _ in glossary.TERMS}["Per-category k"]
        assert config.CATEGORY_K_FIXED_TOGGLES == {
            "tier_floors": False, "spread_band": (0.0, 1.0), "exclude_categories": None,
            "exclude_tags": None, "min_price_move": None, "sell_at": None,
            "sell_min_days": None, "buy_min_days_to_close": None, "k_by_days": None}
        for words in ("spread band 0-1", "tier floors off", "nothing excluded", "no selling",
                      "any price movement", "Skip if closing within off",
                      "but Rebalance and Rebalance until",
                      "the size cap and the wait after a trade still apply"):
            assert words in text, words
        bands = [config.k_band_label(b) for b in range(config.CATEGORY_K_BAND_COUNT)]
        assert f"({bands[0]}, {bands[1]}, up to {bands[-1]})" in text

    def test_rebalance_until_says_what_it_holds_back_and_names_no_day_count(self):
        # Its words are the select's own rule: it holds back trims and add-ons
        # near maturity, counts whole UTC days and names "maturity" as no
        # limit; it types out no choice's days, so config can change them
        text = {t: m for t, m, _, _ in glossary.TERMS}["Rebalance until"]
        assert text.startswith("Used only with Rebalance yes. Holds back trims and add-ons")
        assert "counted in whole days on Kalshi's UTC dates" in text
        assert text.endswith("maturity: no days limit.")
        assert not re.search(r"\d", text)

    def test_the_rebalance_entry_names_the_wait_s_menu_and_no_number_of_days(self):
        # The wait is a choice of the Wait after a trade menu, and held pairs
        # are checked every day, so the entry types out no wait and no weekly run
        text = {t: m for t, m, _, _ in glossary.TERMS}["Rebalance"]
        assert text.startswith("Yes: every day a held pair is topped up")
        assert "once the days picked in Wait after a trade have passed" in text
        assert not re.search(r"\d days", text) and "weekly" not in text

    def test_the_movement_example_is_a_choice_the_menu_offers(self):
        # "10c is 10% of a $1 payout": a contract pays $1, and 10c is one of the
        # minimums the Min. price movement menu offers
        text = {t: m for t, m, _, _ in glossary.TERMS}["Min. price movement"]
        assert "10c is 10% of a $1 payout" in text
        assert config.CONTRACT_PAYOUT_DOLLARS == 1.0
        assert any(abs(move - 0.10) < config.PRICE_EPSILON
                   for move in config.MIN_PRICE_MOVES)

    def test_the_quote_age_entry_names_the_limit_config_holds(self):
        # The entry types out the 168 hours (this module imports only the
        # standard library), so config's limit and the entry move together
        text = {t: m for t, m, _, _ in glossary.TERMS}["Quote age"]
        assert f"more than {config.PAIR_FEATURE_MAX_CARRY_HOURS} hours old" in text

    def test_the_settlement_entries_name_the_days_config_holds(self):
        # The two entries type out the days (this module imports only the standard
        # library), so config's rule and the entries move together
        texts = {t: m for t, m, _, _ in glossary.TERMS}
        days = config.MODEL_LABEL_SETTLE_DAYS
        assert f"{days}-day settlement rule" in texts
        assert f"later deadline plus {days} days falls on or before the last day of data" in (
            texts[f"{days}-day settlement rule"])
        assert f"passed at least {days} days before that month began" in (
            texts["Walk-forward testing"])

    def test_the_event_entry_says_events_are_groups_pairs_join_together(self):
        text = {t: m for t, m, _, _ in glossary.TERMS}["Event"]
        assert "group of Kalshi events that pairs join together" in text
        assert "share an event on either contract" in text


class TestPages:
    def test_a_page_lists_only_its_own_terms(self):
        backtest = {t for t, _, _ in glossary.terms_for(glossary.PAGE_BACKTEST)}
        data = {t for t, _, _ in glossary.terms_for(glossary.PAGE_DATA)}
        for term, _, _, pages in glossary.TERMS:
            assert (term in backtest) == (glossary.PAGE_BACKTEST in pages)
            assert (term in data) == (glossary.PAGE_DATA in pages)
        assert "Share settled Yes" in data and "Share settled Yes" not in backtest
        assert "Sharpe ratio" in backtest and "Sharpe ratio" not in data
        assert backtest & data  # shared terms exist

    def test_the_models_page_lists_its_own_terms_and_the_backtest_figures_it_shows(self):
        models = [t for t, _, _ in glossary.terms_for(glossary.PAGE_MODELS)]
        backtest = {t for t, _, _ in glossary.terms_for(glossary.PAGE_BACKTEST)}
        data = {t for t, _, _ in glossary.terms_for(glossary.PAGE_DATA)}
        own = [name for name, _, _, pages in glossary.TERMS
               if pages == (glossary.PAGE_MODELS,)]
        # The Models page's own terms are on no other page, and come last
        pairs = {t for t, _, _ in glossary.terms_for(glossary.PAGE_PAIRS)}
        assert own and not set(own) & (backtest | data | pairs)
        assert models[-len(own):] == own
        # The money rows read as the backtest page defines them
        for name in ("Total return", "Win rate", "Max drawdown", "Portfolio value",
                     "Sharpe ratio", "Sortino ratio", "Size cap", "Rebalance"):
            assert name in models and name in backtest, name
        # Its forecast terms carry their own names, so the entries the backtest
        # and Data pages show for the Brier score and the log loss stay as they were
        for name in ("Brier score (models)", "Log loss (models)", "Share paid (models)"):
            assert name in own, name
        assert "Brier score" in data and "Brier score" in backtest
        assert "Brier score" not in models and "Log loss" not in models

    def test_the_models_page_lists_the_calibration_curve_and_the_hourly_entry_check(self):
        # The calibration curve's entry is the one the backtest and Data pages show,
        # tagged for the Models page too and worded as before; the hourly entry check
        # is the Models page's own and sits last
        pages = {t: p for t, _, _, p in glossary.TERMS}
        assert pages["Calibration curve (reliability chart)"] == (
            glossary.PAGE_BACKTEST, glossary.PAGE_DATA, glossary.PAGE_MODELS)
        assert pages["Hourly entry check"] == (glossary.PAGE_MODELS,)
        models = [t for t, _, _ in glossary.terms_for(glossary.PAGE_MODELS)]
        assert "Calibration curve (reliability chart)" in models
        assert models[-1] == "Hourly entry check"
        text = {t: m for t, m, _, _ in glossary.TERMS}["Hourly entry check"]
        assert "break-even" in text and "Monday 9am" in text

    def test_the_backtest_and_data_pages_list_the_terms_they_listed_before_the_models_page(self):
        # The Models page tags some entries for itself; neither older page gained
        # or lost a term, or changed its order, because of it (the backtest
        # page gained its bar's two model menus, Model based trading and
        # Model, before Per-category k)
        assert [t for t, _, _ in glossary.terms_for(glossary.PAGE_BACKTEST)] == [
            "Total return", "Win rate", "Mean / median return per trade",
            "Median monthly return", "Max drawdown", "Portfolio value", "Sharpe ratio",
            "Sortino ratio", "Time-series pair", "Ladder / cross-event pair",
            "In-between outcome", "Mid spread", "Model based trading", "Model",
            "Per-category k", "Spread band", "Tier floors",
            "Kelly fraction", "Size cap", "Rebalance", "Min. price movement",
            "Rebalance until", "Skip if closing within", "Fills", "k", "k̂ (empirical k)",
            "k̂ − k", "95% CI (under k̂)", "Brier score", "Log loss",
            "Calibration curve (reliability chart)", "Slippage", "Split-half check (H1 / H2)",
            "Top event (return without it)"]
        assert [t for t, _, _ in glossary.terms_for(glossary.PAGE_DATA)] == [
            "Time-series pair", "Ladder / cross-event pair", "In-between outcome", "Mid spread",
            "k", "k̂ (empirical k)", "k̂ − k", "95% CI (under k̂)", "Brier score",
            "Calibration curve (reliability chart)", "Share settled Yes",
            "Favourite–longshot gap", "Combo market"]

    def test_the_models_page_shows_its_terms_by_their_plain_names(self):
        # An entry keyed "Brier score (models)" reads "Brier score" in the Terms table,
        # as the page's rows do, and no name shows twice
        assert glossary.term_label("Brier score (models)") == "Brier score"
        assert glossary.term_label("Brier score") == "Brier score"
        out = glossary.terms_section_html(glossary.PAGE_MODELS)
        assert "(models)" not in out
        for name in ("Brier score", "Log loss", "Share paid"):
            assert f"font-weight:bold; white-space:nowrap;'>{name}</td>" in out, name
        for page in glossary.PAGES:
            labels = [glossary.term_label(t) for t, _, _ in glossary.terms_for(page)]
            assert len(labels) == len(set(labels)), page

    def test_the_rendered_section_lists_only_its_pages_terms(self):
        backtest = glossary.terms_section_html(glossary.PAGE_BACKTEST)
        data = glossary.terms_section_html(glossary.PAGE_DATA)
        assert "Sharpe ratio" in backtest and "Sharpe ratio" not in data
        assert "Favourite–longshot gap" in data
        assert "Favourite–longshot gap" not in backtest
        assert "Brier score" in backtest and "Brier score" in data

    def test_the_pairs_page_lists_its_five_shared_terms_and_its_own(self):
        pairs = [t for t, _, _ in glossary.terms_for(glossary.PAGE_PAIRS)]
        # The five terms it shares with the other pages, in the order the
        # dictionary lists them
        shared = ["Time-series pair", "Ladder / cross-event pair", "In-between outcome",
                  "Mid spread", "k"]
        assert [t for t in pairs if t in shared] == shared
        # The terms tagged for it alone, in display order
        own = ["Contract A and contract B", "Pair paid", "Share paid", "Impossible pair",
               "Hourly row", "Ask spread and bid spread", "Bid-ask width", "Quote age",
               "Open interest", "Hours to deadline", "Buyable", "Correlation"]
        assert [t for t in pairs if t not in shared] == own
        pages = {entry[0]: entry[3] for entry in glossary.TERMS}
        for name in own:
            assert pages[name] == (glossary.PAGE_PAIRS,), name
        # The shared five are shown on the backtest, Data and Pairs pages, and
        # not on the Models page
        for name in shared:
            assert set(pages[name]) == {glossary.PAGE_BACKTEST, glossary.PAGE_DATA,
                                        glossary.PAGE_PAIRS}, name

    def test_the_pairs_page_shows_none_of_the_other_pages_own_terms(self):
        pairs = {t for t, _, _ in glossary.terms_for(glossary.PAGE_PAIRS)}
        others = ({t for t, _, _ in glossary.terms_for(glossary.PAGE_BACKTEST)}
                  | {t for t, _, _ in glossary.terms_for(glossary.PAGE_DATA)})
        # Only the five shared terms appear on the Pairs page and another page
        assert pairs & others == {"Time-series pair", "Ladder / cross-event pair",
                                  "In-between outcome", "Mid spread", "k"}
        assert "Sharpe ratio" not in pairs and "Share settled Yes" not in pairs
        assert "Share paid" not in others and "Correlation" not in others

    def test_the_other_pages_gain_none_of_the_pairs_pages_own_terms(self):
        own = {entry[0] for entry in glossary.TERMS if entry[3] == (glossary.PAGE_PAIRS,)}
        assert len(own) == 12
        for page in (glossary.PAGE_BACKTEST, glossary.PAGE_DATA, glossary.PAGE_MODELS):
            assert not own & {t for t, _, _ in glossary.terms_for(page)}, page

    def test_the_backtest_and_data_pages_keep_the_terms_they_had(self):
        # Adding the Pairs page changed neither page's list: 32 terms on the
        # backtest page (34 since its bar's two model menus) and 13 on the
        # Data page, as before
        assert len(glossary.terms_for(glossary.PAGE_BACKTEST)) == 34
        assert len(glossary.terms_for(glossary.PAGE_DATA)) == 13

    def test_the_pairs_page_section_lists_its_terms(self):
        section = glossary.terms_section_html(glossary.PAGE_PAIRS)
        assert section.count(f'id="{glossary.TERMS_ANCHOR}"') == 1
        assert section.count("<tr><td") == len(glossary.terms_for(glossary.PAGE_PAIRS))
        assert "Share paid" in section and "Hourly row" in section
        assert "Sharpe ratio" not in section and "Share settled Yes" not in section
        link = glossary.terms_link_html(glossary.PAGE_PAIRS)
        assert f'href="#{glossary.TERMS_ANCHOR}"' in link and ">Terms</a>" in link

    def test_display_order_follows_the_tuple(self):
        names = [t for t, _, _ in glossary.terms_for(glossary.PAGE_BACKTEST)]
        order = [entry[0] for entry in glossary.TERMS if entry[0] in names]
        assert names == order

    @pytest.mark.parametrize("call", [glossary.terms_for, glossary.terms_link_html,
                                      glossary.terms_section_html])
    def test_an_unknown_page_is_refused(self, call):
        with pytest.raises(ValueError):
            call("elsewhere")

    @pytest.mark.parametrize("call", [glossary.terms_for, glossary.terms_link_html,
                                      glossary.terms_section_html])
    def test_the_four_pages_are_accepted(self, call):
        assert glossary.PAGES == ("backtest", "data", "pairs", "models")
        for page in glossary.PAGES:
            assert call(page)


class TestRendering:
    def test_every_cell_is_escaped(self, monkeypatch):
        monkeypatch.setattr(glossary, "TERMS",
                            (("a<b>&", "x<script>&y", "<i>z</i>", glossary._BOTH),))
        out = glossary.terms_section_html(glossary.PAGE_DATA)
        assert "a&lt;b&gt;&amp;" in out
        assert "x&lt;script&gt;&amp;y" in out
        assert "&lt;i&gt;z&lt;/i&gt;" in out
        assert "<script>" not in out
        assert "<i>" not in out

    def test_the_section_id_is_the_anchor_and_the_link_points_at_it(self):
        out = glossary.terms_section_html(glossary.PAGE_BACKTEST)
        assert out.count(f'id="{glossary.TERMS_ANCHOR}"') == 1
        link = glossary.terms_link_html(glossary.PAGE_BACKTEST)
        assert f'href="#{glossary.TERMS_ANCHOR}"' in link
        assert ">Terms</a>" in link

    def test_the_heading_clears_the_sticky_filter_bar(self):
        out = glossary.terms_section_html(glossary.PAGE_BACKTEST)
        head = out[:out.index("</div>")]
        assert "scroll-margin-top:220px" in head

    def test_the_section_has_three_short_columns_and_a_row_per_term(self):
        out = glossary.terms_section_html(glossary.PAGE_DATA)
        for head in ("Term", "What it means", "Why it helps"):
            assert f">{head}</th>" in out
        assert out.count("<tr><td") == len(glossary.terms_for(glossary.PAGE_DATA))

    def test_the_terms_are_read_when_rendered(self, monkeypatch):
        monkeypatch.setattr(glossary, "TERMS", (("one", "two", "three", glossary._DATA),))
        assert glossary.terms_section_html(glossary.PAGE_DATA).count("<tr><td") == 1
        assert glossary.terms_section_html(glossary.PAGE_BACKTEST).count("<tr><td") == 0


class TestIsolation:
    def test_it_imports_only_the_standard_library(self):
        tree = ast.parse(Path(glossary.__file__).read_text(encoding="utf-8"))
        stdlib = set(sys.stdlib_module_names)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0, "relative import"
                names = [(node.module or "").split(".")[0]]
            else:
                continue
            assert all(name in stdlib for name in names), names
