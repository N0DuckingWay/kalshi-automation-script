"""
File: test_glossary.py
Author: Zachary Hoffman
Last edited by: Zachary Hoffman

Purpose:
    Tests for glossary.py, the dictionary of the dashboards' scores: every
    term is complete, listed once and tagged with a known page, a page lists
    only its own terms, every cell is escaped, the Terms link points at the
    section's id, the tier-floor figures and those of the single-contract
    models' three entries match config's, the Rebalance, Min.
    price movement and "Rebalance until" entries sit after Size cap on the
    backtest page, the Rebalance entry is on the Models page too, the
    Per-category k entry sits just before Spread band on the backtest page
    alone and names what it holds, the Pairs page lists the five
    terms it shares with the others and the terms of its own, its Quote age
    entry names config's limit, the Models page lists the entries it shows (the
    backtest figures its money rows use, tagged for both pages, and its own
    forecast terms) and no other page's list changes, and the module imports
    only the standard library.
"""

import ast
import sys
from pathlib import Path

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

    def test_the_tier_floor_text_matches_config(self):
        text = {t: m for t, m, _, _ in glossary.TERMS}["Tier floors"]
        short = f"{config.MIN_PRICE_DIFF_SHORT_GAP * 100:.0f} cents"
        long_ = f"{config.MIN_PRICE_DIFF_LONG_GAP * 100:.0f} cents"
        assert f"{config.SHORT_DEADLINE_GAP_DAYS} days apart or fewer" in text
        assert f"at least {short}" in text
        assert f"{config.SHORT_DEADLINE_GAP_DAYS + 1} to {config.MAX_DEADLINE_GAP_DAYS} " \
               "days apart" in text
        assert f"at least {long_}" in text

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
        for kind in config.MODEL_FILE_KINDS:
            # "Logit" is also the start of "Logit (single)", which names another model
            name = config.MODEL_NAMES[kind]
            assert text["Model"].count(name) > text["Model"].count(f"{name} (single)"), name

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


    def test_the_single_contract_entries_type_the_figures_config_holds(self):
        # The three entries type their figures (this module imports only the standard
        # library), so config's values and the entries move together
        texts = {t: m for t, m, _, _ in glossary.TERMS}
        low, high = config.MODEL_PROBABILITY_BOUNDS
        cap = f"{high * 100:g}%"
        # The entry's own name types the cap too
        for words in (f"the forecast is {cap}", f"{(1 - high) * 100:g} points below",
                      f"then {cap} or more"):
            assert words in texts[f"At the {cap} cap"], words
        assert f"held between {low * 100:g}% and {cap}" in texts["Single-contract model"]
        held = texts["Held-back events"]
        assert config.MODEL_VALIDATION_SHARE == 0.2 and "the newest fifth" in held
        assert f"at least {config.MODEL_MIN_VALIDATION_EVENTS} event groups" in held


class TestPages:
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
        assert models[-1] == "SHAP value (push)"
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
            "Kelly fraction", "Contract weighting", "Size cap", "Rebalance", "Min. price movement",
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
            # The Models page's combined effects are worked out from correlations too
            shown = (glossary.PAGE_PAIRS, *([glossary.PAGE_MODELS] if name == "Correlation" else []))
            assert pages[name] == shown, name
        # The shared five are shown on the backtest, Data and Pairs pages, and
        # not on the Models page
        for name in shared:
            assert set(pages[name]) == {glossary.PAGE_BACKTEST, glossary.PAGE_DATA,
                                        glossary.PAGE_PAIRS}, name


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

    def test_the_section_has_three_short_columns_and_a_row_per_term(self):
        out = glossary.terms_section_html(glossary.PAGE_DATA)
        for head in ("Term", "What it means", "Why it helps"):
            assert f">{head}</th>" in out
        assert out.count("<tr><td") == len(glossary.terms_for(glossary.PAGE_DATA))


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
