"""
File: test_new_models_update.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests for the second half of kalshi_betting/new_models.py: adding the
    changed models' results to the published page, drawing the Models page
    again, swapping the three new files in, and the whole command
    (new_models.run). tests/test_new_models.py covers the checks before it
    and the new results themselves.

Dependencies:
    Imports kalshi_betting.new_models and the modules it uses, and
    tests/new_models_fixture.py (one small full backtest, with all its files).

Notes:
    The small full backtest is run once for the module; each test works on a
    copy of its folder. No test makes a request, and one checks that the
    command makes none either.
"""
import fcntl
import gzip
import json
import os
import platform
import re
import shutil
import socket
import sqlite3
import sys
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from kalshi_betting import backtest, config, dashboard, model_lab, model_page, pair_db, resume
from kalshi_betting import new_models as nm
from tests import new_models_fixture as fixture
from tests.conftest import apply_pre_toggle_defaults

_same = fixture.same
DAY = date(2026, 12, 26)
SAVED, PAGE, MODELS_PAGE = nm._SWAPPED
_IN_A_PROCESS = model_lab.train_in_process


@pytest.fixture(scope="module", autouse=True)
def _small():
    """Small models, short menus and the settings the made-up run was made with, for every test."""
    with pytest.MonkeyPatch.context() as patcher:
        apply_pre_toggle_defaults(patcher)
        fixture.small_constants(patcher)
        yield


@pytest.fixture(scope="module")
def full_run(tmp_path_factory, _small):
    """One small full backtest, with one k saved as the live settings, and all its files."""
    return fixture.full_run(tmp_path_factory.mktemp("full_run"))


@pytest.fixture
def folder(full_run, tmp_path, monkeypatch) -> Path:
    """A copy of the full backtest's folder, with every path pointed at it."""
    target = tmp_path / "run"
    shutil.copytree(full_run.folder, target)
    fixture.point_at(monkeypatch, target)
    return target


@pytest.fixture(autouse=True)
def _train_here(monkeypatch):
    """Train in this process, which is quicker."""
    monkeypatch.setattr(model_lab, "train_in_process", model_lab.train)


@pytest.fixture
def real_training(monkeypatch):
    """Train in a process of its own, as the command does, which hands back a failure as text."""
    monkeypatch.setattr(model_lab, "train_in_process", _IN_A_PROCESS)


# ── Reading a page back ───────────────────────────────────────────────────────

def _block(folder: Path) -> dict:
    """The page's data block."""
    return nm.open_page(folder / PAGE).block


def _results(folder: Path) -> dict:
    """Every model menu choice of the page, with the whole content of the file it shows."""
    page = nm.open_page(folder / PAGE)
    caps = [cap["value"] for cap in page.block["caps"]]
    return {(kind, cap, choice): nm._page_chunk(page, number)
            for kind, rows in page.block["grid_model"].items()
            for cap, cell in zip(caps, rows, strict=True) for choice, number in cell.items()}


def _outside_the_models(folder: Path) -> tuple[dict, str]:
    """The page's data block and text without what an update may change."""
    page = nm.open_page(folder / PAGE)
    block = {key: value for key, value in page.block.items()
             if key not in ("grid_model", "model_digest", "model_known", "sidecar_dir")}
    packed = nm.packed_in(page.text, nm._BLOCK_ID)
    text = nm._NOTE_LINE.sub("", page.text.replace(packed, ""))
    return block, text


def _saved(folder: Path) -> nm.SavedRun:
    """The folder's saved run."""
    return nm.load_saved_run(folder / SAVED)


def _changed_files(before: dict, after: dict) -> set[str]:
    """The files that are new, gone or different, without the models folder and the log."""
    return {name for name in before.keys() | after.keys()
            if before.get(name) != after.get(name)
            and not name.startswith(f"{config.MODELS_DIRNAME}/")
            and name != config.MODEL_LAB_LOG_FILENAME}


def _full_run_page(tmp_path: Path, full_run, monkeypatch, name: str = "whole") -> Path:
    """The page a full run from the start would build with the settings in force."""
    whole = tmp_path / name
    inputs = fixture.whole_run(whole, full_run.live, monkeypatch)
    with monkeypatch.context() as patcher:
        fixture.point_at(patcher, whole)
        fixture.publish(whole, inputs)
    return whole


# ── The page after an update ──────────────────────────────────────────────────

def test_an_updated_page_shows_what_a_full_run_shows(full_run, folder, tmp_path, monkeypatch):
    page = nm.open_page(folder / PAGE)
    # The Sell menu's files are numbered above every one the page names itself
    sell = nm._highest_number(page) + 1
    dashboard._write_chunk_file(page.folder, sell, dashboard._packed_element(
        f"dash-chunk-{sell}", dashboard._pack_text("{}")))
    before, block = fixture.files_of(folder), page.block
    fixture.give(monkeypatch, "neural_network")
    said = nm.run(DAY)
    whole = _full_run_page(tmp_path, full_run, monkeypatch)
    # Every choice of the model menus shows the full run's figures, and the
    # retrained model's are not the old ones
    results = _results(folder)
    assert _same(results, _results(whole))
    old = _results(full_run.folder)
    changed = {key[0] for key in results if results[key] != old[key]}
    assert changed == {"neural_network"}
    # The rest of the page is as it was, field by field
    assert _same(_outside_the_models(folder), _outside_the_models(full_run.folder))
    # Only the three files and the new ones beside the page changed
    after = fixture.files_of(folder)
    beside = f"{config.DASHBOARD_FILES_DIRNAME}/{block['sidecar_dir'].split('/')[-1]}/chunk-"
    changed = _changed_files(before, after)
    assert {SAVED, PAGE, MODELS_PAGE} <= changed
    new = changed - {SAVED, PAGE, MODELS_PAGE}
    assert new and all(name.startswith(beside) and name not in before for name in new)
    highest = max(int(re.search(r"chunk-(\d+)", name)[1]) for name in before if beside in name)
    assert all(int(re.search(r"chunk-(\d+)", name)[1]) > highest for name in new)
    # Which files of the models the bar knows: the old one stays on the list
    digest = {kind: mark for kind, _, mark, *_ in _saved(folder).models.final_models}
    assert _block(folder)["model_digest"] == digest
    assert _block(folder)["model_known"] == {
        **block["model_known"], digest["neural_network"]: "neural_network"}
    assert "Neural network retrained December 26." in said


@pytest.mark.parametrize("menu", ["dash-sell-0", "grid_catk", "grid_wait_off"])
def test_a_new_file_never_takes_the_number_of_one_the_page_has_lost(folder, menu):
    """The page says a lost file is missing. It would show another choice's figures as that one's."""
    page = nm.open_page(folder / PAGE)
    # One choice of the menu had the last file of all, which is gone
    lost = max(int(re.search(r"chunk-(\d+)", path.name)[1]) for path in page.folder.iterdir()) + 1
    name, held = ((nm._BLOCK_ID, {**page.block, menu: [[[None, [[lost]]]]]}) if menu in page.block
                  else (menu, [[[-1, lost]]]))
    old, new = (dashboard._packed_element(name, nm.packed_in(page.text, name)),
                dashboard._packed_json_script(name, held))
    assert page.text.count(old) == 1
    (folder / PAGE).write_text(page.text.replace(old, new), "utf-8")
    _rows, files = nm.add_model_files(_saved(folder), nm.open_page(folder / PAGE), ["logit"])
    assert files and files[0] == dashboard._chunk_file(page.folder, lost + 1)


def test_the_saved_run_keeps_its_date_and_names_the_newer_model(full_run, folder, monkeypatch):
    before = _saved(folder)
    fixture.give(monkeypatch, "logit")
    nm.run(DAY)
    after = _saved(folder)
    assert after.header == {**before.header, "models_updated": {
        "logit": ["2026-12-26", "retrained"]}}
    # Everything but the models' results is the full run's own
    assert nm.first_difference(replace(before.sweep, models=None),
                               replace(after.sweep, models=None)) is None
    for name in set(before.inputs) - {"sweep"}:
        assert nm.first_difference(before.inputs[name], after.inputs[name]) is None, name
    # And today's code, with today's models, passes every check on it again
    assert nm.run(DAY).startswith("No model changed")


def test_both_pages_say_which_models_are_newer(folder, monkeypatch):
    fixture.give(monkeypatch, "logit", "neural_network")
    nm.run(DAY)
    ran = backtest._day_words(backtest.datetime.fromisoformat(
        _saved(folder).header["saved_at"]).astimezone().date())
    line = (f"Logit and Neural network retrained December 26. Everything else is from the full "
            f"run of {ran}.")
    page = (folder / PAGE).read_text("utf-8")
    assert page.count(line) == 1
    # Right above the filter bar, which stays in view
    saved, opened = _saved(folder), nm.open_page(folder / PAGE)
    assert dashboard.models_note_html(line) + nm.filter_bar(saved, opened, opened.block) in page
    assert (folder / MODELS_PAGE).read_text("utf-8").count(line) == 1
    assert model_page.what_failed((folder / MODELS_PAGE).read_text("utf-8")) is None


def test_two_updates_in_a_row_and_a_rebuild_keep_both(full_run, folder, tmp_path, monkeypatch):
    fixture.give(monkeypatch, "neural_network")
    nm.run(DAY)
    fixture.give(monkeypatch, "neural_network", "logit")
    nm.run(date(2026, 12, 28))
    page = (folder / PAGE).read_text("utf-8")
    assert page.count('<p id="models-note"') == 1
    assert "Neural network retrained December 26. Logit retrained December 28. Everything" in page
    whole = _full_run_page(tmp_path, full_run, monkeypatch)
    results = _results(folder)
    assert _same(results, _results(whole))
    header = backtest._read_saved_header(folder / SAVED)
    models_page = (folder / MODELS_PAGE).read_text("utf-8")
    _dashboard_only(monkeypatch)
    assert _same(_results(folder), results)
    rebuilt = (folder / PAGE).read_text("utf-8")
    assert dashboard.models_note_html(backtest._models_note(header)) in rebuilt
    # The page's rates are read back from the page, so the Models page is the same too
    assert _same((folder / MODELS_PAGE).read_text("utf-8"), models_page)


def test_an_average_switched_on_is_added_to_the_menus(full_run, folder, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MODEL_EQUAL_AVERAGE", True)
    said = nm.run(DAY)
    whole = _full_run_page(tmp_path, full_run, monkeypatch)
    assert _same(_results(folder), _results(whole))
    mine, theirs = _block(folder), _block(whole)
    assert mine["model_kinds"] == theirs["model_kinds"] == list(config.MODEL_FILE_KINDS)
    # Its choice is in the bar the page shows, as a full run draws it
    average = config.MODEL_NAMES[config.MODEL_AVERAGE_KIND]
    assert f"{average} added December 26." in said
    for name in (folder, whole):
        bar = (name / PAGE).read_text("utf-8")
        assert f">{average}</option>" in bar
    # It is in the saved run too, so the next update finds nothing left to add, and a rebuild keeps it
    assert nm.run(DAY).startswith("No model changed")
    _dashboard_only(monkeypatch)
    assert _same(_results(folder), _results(whole))
    assert f">{average}</option>" in (folder / PAGE).read_text("utf-8")


def test_a_change_to_every_model_on_top_of_reshaped_columns_gives_a_full_run(tmp_path,
                                                                             monkeypatch):
    """
    The settings as config.py has them, and the next change to them.

    The saved run's models read the reshaped columns. Then they start from
    Kalshi's price as well.
    """
    monkeypatch.setattr(config, "MODEL_RESHAPED_INPUTS", True)
    (tmp_path / "run").mkdir()
    run = fixture.full_run(tmp_path / "run")
    fixture.point_at(monkeypatch, run.folder)
    old = _results(run.folder)
    monkeypatch.setattr(config, "MODEL_PRICE_START", True)
    said = nm.run(DAY)
    assert "Logit, Random forest, XGBoost and Neural network retrained December 26." in said
    whole = _full_run_page(tmp_path, run, monkeypatch)
    results = _results(run.folder)
    assert _same(results, _results(whole))
    assert {key[0] for key in results if results[key] != old[key]} == set(config.MODEL_KINDS)
    mine, theirs = _saved(run.folder).models, _saved(whole).models
    assert mine.changes == theirs.changes == ("price_start", "reshaped_inputs")
    # Everything the Models page shows too, but for the files' names, which hold their own time
    assert nm.results_difference(replace(theirs, final_models=mine.final_models), mine,
                                 config.MODEL_KINDS) is None


def test_a_kind_added_since_is_added_to_the_menus(full_run, tmp_path, monkeypatch):
    """The saved run was made before the last kind existed; the update adds it.

    The saved run then carries today's check of the code: with the old one,
    neither the next update nor a rebuild of its pages would take it."""
    added = config.MODEL_KINDS[-1]
    before = tmp_path / "before"
    before.mkdir()
    with monkeypatch.context() as patcher:
        fixture.without_kind(patcher, added)
        # The names that code's pages carry
        names = {kind: name for kind, name in config.MODEL_NAMES.items() if kind != added}
        patcher.setitem(dashboard._SYNC_APPLY_TEXT, "sync_model_names", names)
        fixture.point_at(patcher, before)
        inputs, _ = fixture.simulate(full_run.live, fixture.train(before), patcher)
        fixture.publish(before, inputs)
    then = fixture.check_before(kinds=(added,))
    header = {**backtest._read_saved_header(before / SAVED), "python": "3.10.1",
              "fingerprint": backtest._fingerprint_of(then), "fingerprint_parts": then}
    backtest._write_saved_run(before / SAVED, header, inputs)
    fixture.point_at(monkeypatch, before)
    assert added not in _block(before)["text"]["sync_model_names"]
    said = nm.run(DAY)
    assert f"{config.MODEL_NAMES[added]} added December 26." in said
    # The full run of this module has every kind
    assert _same(_results(before), _results(full_run.folder))
    block = _block(before)
    assert block["text"]["sync_model_names"] == dict(config.MODEL_NAMES)
    assert block["model_kinds"] == list(config.MODEL_KINDS)
    now = dict(backtest._loaded_simulator_fingerprint())
    assert now != then
    assert backtest._read_saved_header(before / SAVED) == {
        **header, "python": platform.python_version(), "models_updated": {
            added: ["2026-12-26", "added"]},
        "fingerprint": backtest._fingerprint_of(now), "fingerprint_parts": now}
    assert nm.run(DAY).startswith("No model changed")
    _dashboard_only(monkeypatch)
    assert _same(_results(before), _results(full_run.folder))


def _dashboard_only(monkeypatch) -> None:
    """Rebuild both pages with --dashboard-only itself, on the made-up T-bill rates."""
    with monkeypatch.context() as patcher:
        patcher.setattr(sys, "argv", ["backtest", "--dashboard-only", "--no-eda",
                                      "--no-pair-page", "--workers", "1"])
        patcher.setattr(backtest, "load_risk_free_rates", lambda: fixture.RATES)
        patcher.setattr(backtest, "_configure_logging", lambda: None)
        backtest.main()


def _rebuilt(folder: Path, inputs: dict, header: dict) -> None:
    """Build both pages again from a saved run, as --dashboard-only does."""
    backtest._build_dashboard(inputs, risk_free=fixture.RATES, workers=1, header=header)
    backtest._build_models_page(inputs, risk_free=fixture.RATES, header=header)


@pytest.mark.parametrize("name", ["none saved", "per-category k", "K by days",
                                  "a model, my rules", "the average"])
def test_an_updated_page_is_the_page_a_rebuild_gives(full_run, tmp_path, monkeypatch, name):
    """Whatever the live settings the run read were, for every part of both pages."""
    folder = tmp_path / "run"
    folder.mkdir()
    fixture.point_at(monkeypatch, folder)
    if name == "the average":
        monkeypatch.setattr(config, "MODEL_EQUAL_AVERAGE", True)
    trained = fixture.train(folder)
    inputs, _ = fixture.simulate(fixture.saved_settings()[name], trained, monkeypatch)
    fixture.publish(folder, inputs)
    fixture.give(monkeypatch, "logit")
    nm.run(DAY)
    results, outside = _results(folder), _outside_the_models(folder)
    models_page = (folder / MODELS_PAGE).read_text("utf-8")
    saved = _saved(folder)
    _rebuilt(folder, saved.inputs, saved.header)
    assert _same(_results(folder), results)
    assert _same(_outside_the_models(folder), outside)
    assert _same((folder / MODELS_PAGE).read_text("utf-8"), models_page)


def test_a_page_with_fewer_menus_gets_only_the_results_it_can_show(folder, monkeypatch):
    """A page rebuilt with --no-cap-sweep offers one size cap, and stays so."""
    def fewer(saved: nm.SavedRun) -> dict:
        kept = dict.fromkeys(("sell_sweep", "rebalance_sweep", "move_sweep", "maturity_sweep",
                              "close_sweep", "category_k_sweep"), True)
        return {**saved.inputs, "sweep": backtest._without_families(
            saved.sweep, cap_sweep=False, **kept)[0]}
    saved = _saved(folder)
    _rebuilt(folder, fewer(saved), saved.header)
    before = _results(folder)
    assert {cap for _, cap, _ in before} == {0.2}
    fixture.give(monkeypatch, "logit")
    nm.run(DAY)
    updated = _results(folder)
    assert updated.keys() == before.keys() and updated != before
    # The saved run keeps every size cap, for a later rebuild
    saved = _saved(folder)
    assert {cap for _, cap, _ in saved.models.cap_replays} > {0.2}
    _rebuilt(folder, fewer(saved), saved.header)
    assert _same(_results(folder), updated)


def test_models_with_the_same_trades_or_with_none_both_show(folder):
    """Two models that bought the same share a file, and one that bought nothing has one too."""
    before = _saved(folder)
    replays = dict(before.models.cap_replays)
    for (kind, cap, choice), point in list(replays.items()):
        if kind == "neural_network":
            replays[kind, cap, choice] = replays["logit", cap, choice]
        elif kind == "xgboost":
            replays[kind, cap, choice] = replace(point, trades=[])
    models = replace(before.models, cap_replays=replays)
    after = nm.SavedRun(header=before.header, since=nm.CodeSince(), inputs={
        **before.inputs, "sweep": replace(before.sweep, models=models)})
    page = nm.open_page(folder / PAGE)
    rows, files = nm.add_model_files(after, page, ("xgboost", "neural_network"))
    (folder / PAGE).write_text(nm.new_page(before, after, page, rows), "utf-8")
    shown = _results(folder)
    for (kind, cap, choice), chunk in shown.items():
        if kind == "neural_network":
            assert chunk["list"] == shown["logit", cap, choice]["list"]
    # The same trades are written once
    assert len(files) == len({number for one in rows.values() for cell in one
                              for number in cell.values()})
    # As a full page build shows them
    _rebuilt(folder, after.inputs, before.header)
    assert _same(_results(folder), shown)


def test_results_the_page_s_menus_cannot_show_are_refused(folder):
    """As when a retrained model buys in a category the page does not list."""
    page = nm.open_page(folder / PAGE)
    categories = page.block["categories"][:-1]
    fewer = {**page.block, "categories": categories, "subcats": [
        one for one in page.block["subcats"] if one[0] < len(categories)]}
    with pytest.raises(nm.Refused, match="do not fit the page's menus"):
        nm.add_model_files(_saved(folder), replace(page, block=fewer), ("logit",))


def test_no_new_file_is_left_beside_the_page_when_one_cannot_be_written(folder, monkeypatch):
    page, real, written = nm.open_page(folder / PAGE), dashboard._write_chunk_file, []

    def failing(where, number, chunk):
        """The real write, until the disk is full in the second file."""
        real(where, number, chunk)
        written.append(number)
        if len(written) == 2:
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(dashboard, "_write_chunk_file", failing)
    before = sorted(path.name for path in page.folder.iterdir())
    with pytest.raises(OSError, match="No space"):
        nm.add_model_files(_saved(folder), page, ("logit",))
    assert len(written) == 2 and sorted(path.name for path in page.folder.iterdir()) == before


def test_the_page_still_knows_an_older_model_file_that_the_models_list_lost(folder):
    """A list that cannot be read is put aside by the next training, which starts a new one."""
    page, older = nm.open_page(folder / PAGE), {"ab" * 32: "logit"}
    known = {**page.block["model_known"], **older}
    (config.MODELS_DIR / config.MODEL_MANIFEST_FILENAME).unlink()
    block = nm.new_block(replace(page, block={**page.block, "model_known": known}),
                         _saved(folder).models, {})
    assert block["model_known"] == known


# ── Nothing it should not touch ───────────────────────────────────────────────

def test_with_nothing_changed_no_file_changes(folder):
    before = fixture.files_of(folder)
    said = nm.run(DAY)
    assert said.startswith("No model changed since the saved backtest")
    assert _changed_files(before, fixture.files_of(folder)) == set()


def test_no_request_is_made_and_the_live_settings_are_never_read(folder, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("the update must stay on this computer")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    for name in ("live_defaults", "read_saved_live_defaults"):
        monkeypatch.setattr(config, name, refuse)
    for name in ("build_historical_client", "build_prod_live_client", "read_account_balance",
                 "load_risk_free_rates", "load_series_categories"):
        monkeypatch.setattr(backtest, name, refuse)
    fixture.give(monkeypatch, "logit")
    assert "Logit retrained" in nm.run(DAY)


def test_a_number_that_changed_in_the_pair_database_stops_the_whole_command(folder, monkeypatch):
    """The saved run's forecasts, which show it, are by then under their second name alone."""
    conn = sqlite3.connect(folder / config.PAIR_DATA_FILENAME)
    with conn:
        # A number no check before the training reads, and no fault SQLite could see
        conn.execute("UPDATE snapshots SET a_volume_1w = 9e9 WHERE (pair_id, ts) = "
                     "(SELECT pair_id, ts FROM snapshots WHERE buyable = 1 LIMIT 1 OFFSET "
                     "(SELECT count(*) / 2 FROM snapshots WHERE buyable = 1))")
    conn.close()
    # With every model changed, no unchanged one is left to come out differently
    fixture.give(monkeypatch, *config.MODEL_KINDS)
    said = _refused(folder)
    assert "other numbers" in said and "A full backtest is needed: " in said


@pytest.mark.parametrize("next_change", ["neural_network", "xgboost"])
def test_a_number_that_changed_is_seen_when_no_model_changed_either(folder, monkeypatch,
                                                                    next_change):
    """
    Else the forecasts that hold the wrong number would be what the next update compares with.

    Every model learned from the same hours as before, so none is new. The
    next update would then add a wrong figure, or refuse for an untrue reason.
    """
    hours = sqlite3.connect(config.MODELS_DIR / config.MODEL_PREDICTIONS_FILENAME)
    # Hours the models forecast, of pairs whose outcome came too late for any to learn from
    late = hours.execute("SELECT ticker_a, ticker_b, ts FROM test_rows WHERE test = 0 "
                         "AND buyable = 1").fetchall()
    hours.close()
    conn = sqlite3.connect(folder / config.PAIR_DATA_FILENAME)
    with conn:
        assert late and conn.executemany(
            "UPDATE snapshots SET a_volume_1w = 9e9 WHERE ts = ?3 AND pair_id = (SELECT pair_id "
            "FROM pairs WHERE ticker_a = ?1 AND ticker_b = ?2)", late).rowcount == len(late)
    conn.close()
    assert "other numbers" in _refused(folder)
    fixture.give(monkeypatch, next_change)
    said = _refused(folder)
    assert "other numbers" in said and "A full backtest is needed: " in said


@pytest.mark.parametrize("name", nm._SWAPPED)
def test_a_file_replaced_during_the_checks_stops_the_update(folder, monkeypatch, name):
    """The update was made from the one the checks read, so it must never replace a newer one."""
    fixture.give(monkeypatch, "logit")
    real, newer = nm.starting_checks, b"a newer run's"

    def checks(*given):
        """The real checks, and another command that replaces a file right after them."""
        checked = real(*given)
        (folder / name).write_bytes(newer)
        return checked

    monkeypatch.setattr(nm, "starting_checks", checks)
    with pytest.raises(nm.Refused, match=f"{name} changed while this ran") as refused:
        nm.run(DAY)
    assert "then run this again" in str(refused.value)
    assert (folder / name).read_bytes() == newer


def test_a_page_replaced_while_the_models_train_is_never_written_over(folder, monkeypatch):
    """A page build waits for the update to end. Whatever replaced the page did not wait."""
    real, lock = nm.train_again, folder / config.DASHBOARD_FILES_DIRNAME / dashboard._BUILD_LOCK
    held = []

    def train(checked):
        """Try to start a page build, replace the page, and train."""
        with lock.open("a") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                held.append(True)
        (folder / PAGE).write_text("another page", "utf-8")
        return real(checked)

    fixture.give(monkeypatch, "neural_network")
    monkeypatch.setattr(nm, "train_again", train)
    with pytest.raises(nm.Refused, match="changed while this ran"):
        nm.run(DAY)
    assert held == [True]
    assert (folder / PAGE).read_text("utf-8") == "another page"


def test_the_k_by_days_file_and_the_filter_names_are_left_alone(folder, monkeypatch):
    kept = {name: (folder / name).read_bytes() for name in (
        config.K_BY_DAYS_FILENAME, config.BACKTEST_FILTER_NAMES_FILENAME)}
    fixture.give(monkeypatch, "logit")
    nm.run(DAY)
    assert {name: (folder / name).read_bytes() for name in kept} == kept


# ── Stopped part way ──────────────────────────────────────────────────────────

class _Stopped(BaseException):
    """The computer stopping, which no handler in the code may take for an ordinary error."""


def _stop(*_args, **_kwargs):
    raise _Stopped


@pytest.fixture(scope="module")
def uninterrupted(full_run, tmp_path_factory) -> dict:
    """What an update that was never stopped leaves, from the same saved run."""
    target = tmp_path_factory.mktemp("uninterrupted") / "run"
    shutil.copytree(full_run.folder, target)
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(model_lab, "train_in_process", model_lab.train)
        fixture.point_at(patcher, target)
        fixture.give(patcher, "neural_network")
        nm.run(DAY)
        return {"results": _results(target), "header": _saved(target).header}


@pytest.mark.parametrize("where", ["bring_up_to_date", "publish", "new_page", "record_swap"])
def test_an_update_stopped_before_its_swap_changes_nothing_and_the_next_one_finishes(
        folder, monkeypatch, uninterrupted, where):
    before = fixture.files_of(folder)
    fixture.give(monkeypatch, "neural_network")
    with monkeypatch.context() as patcher:
        patcher.setattr(nm, where, _stop)
        with pytest.raises(_Stopped):
            nm.run(DAY)
    for name in nm._SWAPPED:
        assert _same((folder / name).read_bytes(), before[name])
    nm.run(DAY)
    assert _same(_results(folder), uninterrupted["results"])
    assert list((folder / config.NEW_MODELS_DIRNAME).iterdir()) == []


@pytest.mark.parametrize("renames", [0, 1, 2])
def test_an_update_stopped_between_its_renames_is_finished_by_the_next_start(
        folder, monkeypatch, uninterrupted, renames):
    fixture.give(monkeypatch, "neural_network")
    real, done = os.replace, []

    def stopping(source, target):
        """The real rename, until the computer stops."""
        if Path(target).parent == folder:
            if len(done) == renames:
                raise _Stopped
            done.append(target)
        real(source, target)
        # At 0 it stops as soon as the record is there, before any of the three
        if not renames and Path(target).name == nm._RECORD_NAME:
            raise _Stopped

    with monkeypatch.context() as patcher:
        patcher.setattr(nm.os, "replace", stopping)
        with pytest.raises(_Stopped):
            nm.run(DAY)
    assert len(done) == renames
    # The next start finishes the swap, then finds nothing left to do
    said = nm.run(DAY)
    assert "stopped before is now finished" in said and "No model changed" in said
    assert _same(_results(folder), uninterrupted["results"])
    header = _saved(folder).header
    assert header["models_updated"] == uninterrupted["header"]["models_updated"]
    assert list((folder / config.NEW_MODELS_DIRNAME).iterdir()) == []


@pytest.mark.parametrize("error", [_Stopped, OSError], ids=["stopped", "a disk error"])
def test_an_update_whose_clean_up_does_not_finish_is_still_done(
        folder, monkeypatch, uninterrupted, error):
    """The three files are in place by then, so the new ones beside the page have to stay."""
    fixture.give(monkeypatch, "neural_network")
    work, real, gone = folder / config.NEW_MODELS_DIRNAME, Path.unlink, []

    def failing(path, *args, **kwargs):
        """The real deletion, until the swap's record is deleted."""
        if gone and path.parent == work:
            raise error
        real(path, *args, **kwargs)
        if path == work / nm._RECORD_NAME:
            gone.append(path)

    with monkeypatch.context() as patcher:
        patcher.setattr(Path, "unlink", failing)
        if error is _Stopped:
            with pytest.raises(_Stopped):
                nm.run(DAY)
        else:
            assert "Neural network retrained" in nm.run(DAY)
    assert gone
    assert _same(_results(folder), uninterrupted["results"])
    assert nm.run(DAY).startswith("No model changed")
    assert list(work.iterdir()) == []


def test_a_newer_run_published_after_a_stop_stays_as_it_is(full_run, folder, monkeypatch):
    fixture.give(monkeypatch, "neural_network")
    with monkeypatch.context() as patcher:
        patcher.setattr(nm, "_finish", _stop)
        with pytest.raises(_Stopped):
            nm.run(DAY)
    fixture.publish(folder, full_run.inputs)
    newer = {name: (folder / name).read_bytes() for name in nm._SWAPPED}
    monkeypatch.setattr(nm, "train_again", lambda _checked: (_ for _ in ()).throw(
        nm.Refused("Stopped here.")))
    with pytest.raises(nm.Refused, match="Stopped here"):
        nm.run(DAY)
    assert _same({name: (folder / name).read_bytes() for name in nm._SWAPPED}, newer)


def test_a_rename_that_fails_says_to_run_it_again(folder, monkeypatch, uninterrupted):
    """The page may be the new one by then, so it must not say that nothing changed."""
    fixture.give(monkeypatch, "neural_network")
    real = os.replace

    def failing(source, target):
        """The real rename, but for the Models page's."""
        if Path(target) == folder / MODELS_PAGE:
            raise PermissionError(13, "Permission denied")
        return real(source, target)

    with monkeypatch.context() as patcher:
        patcher.setattr(nm.os, "replace", failing)
        with pytest.raises(nm.Refused) as refused:
            nm.run(DAY)
    # The same thing would stop the next start too
    assert "Permission denied" in str(refused.value)
    assert "Once that is put right, run this again to finish." in str(refused.value)
    assert "not changed" not in str(refused.value)
    assert "now finished" in nm.run(DAY)
    assert _same(_results(folder), uninterrupted["results"])


# ── The swap itself ───────────────────────────────────────────────────────────

@pytest.fixture
def swap(tmp_path) -> dict:
    """Three small files, their new ones waiting, and a record of a swap that was stopped."""
    root, builds = tmp_path / "root", tmp_path / "root" / "builds"
    work = root / "work"
    (builds / "page").mkdir(parents=True)
    work.mkdir()
    for name in nm._SWAPPED:
        (root / name).write_text(f"old {name}")
        (work / name).write_text(f"new {name}")
    (work / nm._FORECASTS_NAME).write_text("kept")
    # As a stop while the Models page is written leaves it
    (work / f".{MODELS_PAGE}.123.tmp").write_text("half")
    before = {name: nm._hash_of(root / name) for name in nm._SWAPPED}
    record = {"folder": "page", "files": {
        name: [before[name], nm._hash_of(work / name)] for name in nm._SWAPPED}}
    (work / nm._RECORD_NAME).write_text(json.dumps(record))
    return {"root": root, "work": work, "builds": builds, "before": before}


def _contents(root: Path) -> list[str]:
    """What the three files say, in order."""
    return [(root / name).read_text() if (root / name).exists() else None
            for name in nm._SWAPPED]


OLD, NEW = [f"old {name}" for name in nm._SWAPPED], [f"new {name}" for name in nm._SWAPPED]


@pytest.mark.parametrize("already", [0, 1, 2, 3])
def test_a_stopped_swap_is_finished_wherever_it_stopped(swap, already):
    for name in nm._SWAPPED[:already]:
        os.replace(swap["work"] / name, swap["root"] / name)
    assert nm.finish_swap(swap["root"], swap["work"], swap["builds"]) is True
    assert _contents(swap["root"]) == NEW
    assert list(swap["work"].iterdir()) == []


def test_a_models_page_that_was_never_there_is_written(swap):
    name = nm._SWAPPED[2]
    (swap["root"] / name).unlink()
    record = json.loads((swap["work"] / nm._RECORD_NAME).read_text())
    record["files"][name][0] = None
    (swap["work"] / nm._RECORD_NAME).write_text(json.dumps(record))
    assert nm.finish_swap(swap["root"], swap["work"], swap["builds"]) is True
    assert _contents(swap["root"]) == NEW


@pytest.mark.parametrize("change", ["newer run", "newer page", "damaged", "gone", "no folder",
                                    "bad record", "half a record"])
def test_a_stopped_swap_that_no_longer_fits_is_forgotten(swap, change):
    """Above all, a full run that ended since is never replaced."""
    root, work = swap["root"], swap["work"]
    os.replace(work / SAVED, root / SAVED)
    if change == "newer run":
        (root / SAVED).write_text("a newer full run")
    elif change == "newer page":
        (root / PAGE).write_text("a newer page")
    elif change == "damaged":
        (work / PAGE).write_text("half")
    elif change == "gone":
        (work / MODELS_PAGE).unlink()
    elif change == "no folder":
        (swap["builds"] / "page").rmdir()
    else:
        (work / nm._RECORD_NAME).write_text("{" if change == "bad record" else "{}")
    there = _contents(root)
    assert nm.finish_swap(root, work, swap["builds"]) is False
    assert _contents(root) == there
    # What the stopped update left is gone, but the forecasts it kept
    assert [path.name for path in work.iterdir()] == [nm._FORECASTS_NAME]


def test_without_a_record_only_the_drafts_are_cleared(swap):
    (swap["work"] / nm._RECORD_NAME).unlink()
    assert nm.finish_swap(swap["root"], swap["work"], swap["builds"]) is False
    assert _contents(swap["root"]) == OLD
    assert [path.name for path in swap["work"].iterdir()] == [nm._FORECASTS_NAME]


def test_a_file_that_changed_during_the_update_stops_the_swap(swap):
    (swap["work"] / nm._RECORD_NAME).unlink()
    (swap["root"] / PAGE).write_text("built by something else")
    there = _contents(swap["root"])
    with pytest.raises(nm.Refused) as refused:
        nm.record_swap(swap["root"], swap["work"], swap["builds"] / "page", [], swap["before"])
    assert PAGE in str(refused.value) and refused.value.fix == nm.FIX_WAIT
    assert _contents(swap["root"]) == there
    assert not (swap["work"] / nm._RECORD_NAME).exists()


def test_everything_new_is_on_the_disk_before_the_swap_is_recorded(swap, monkeypatch):
    """Else a power cut could leave a record of files whose content was never written."""
    work, record = swap["work"], swap["work"] / nm._RECORD_NAME
    record.unlink()
    beside = swap["builds"] / "page" / "chunk-9.js"
    beside.write_text("new")
    flushed = {}
    monkeypatch.setattr(model_lab, "_fsync", lambda path: flushed.update({path: record.exists()}))
    nm.record_swap(swap["root"], work, swap["builds"] / "page", [beside], swap["before"])
    assert record.exists()
    assert flushed == dict.fromkeys(
        [beside, *(work / name for name in nm._SWAPPED), work / f"{record.name}.tmp"], False)


# ── Refusals of the whole command ─────────────────────────────────────────────

def _refused(folder: Path) -> str:
    """Run the command, which must refuse and leave the run and its pages as they were."""
    before = fixture.files_of(folder)
    with pytest.raises(nm.Refused) as refused:
        nm.run(DAY)
    after = fixture.files_of(folder)
    work = f"{config.NEW_MODELS_DIRNAME}/"
    assert {name for name in _changed_files(before, after) if not name.startswith(work)} == set()
    assert "No saved results or pages were changed." in str(refused.value)
    return str(refused.value)


def test_a_missing_saved_run_asks_for_a_full_one(folder):
    (folder / SAVED).unlink()
    said = _refused(folder)
    assert "There is no saved backtest" in said and "our saved backtest" not in said
    assert said.endswith("A full backtest is needed: python3 -m kalshi_betting.backtest")


@pytest.mark.parametrize("check", ["check_same_results", "code_added_since"],
                         ids=["the saved run was read", "it cannot be used"])
def test_a_full_run_is_asked_for_from_the_same_first_day(folder, monkeypatch, check):
    monkeypatch.setattr(nm, check, lambda *_: (_ for _ in ()).throw(nm.Refused("They differ.")))
    assert _refused(folder).endswith(
        "A full backtest is needed: python3 -m kalshi_betting.backtest --start-date 2026-03-01")


@pytest.mark.parametrize("change, end", [
    ({"format": "backtest-sweep-v1", "fingerprint_parts": None}, " --start-date 2026-03-01"),
    ({"start_date": "2026-03"}, ""), ({"start_date": None}, "")],
    ids=["an older format", "no whole day", "no day"])
def test_the_first_day_is_read_from_a_saved_run_that_cannot_be_used(folder, change, end):
    path = folder / SAVED
    with gzip.open(path, "rb") as handle:
        header, rest = json.loads(handle.readline()), handle.read()
    header = {"fingerprint": "", **header, **change, "format": "backtest-sweep-v1"}
    with gzip.open(path, "wb") as handle:
        handle.write(json.dumps(header).encode() + b"\n" + rest)
    said = _refused(folder)
    assert "backtest-sweep-v1" in said
    assert said.endswith(f"A full backtest is needed: python3 -m kalshi_betting.backtest{end}")


@pytest.mark.parametrize("since, flag", [
    (nm.CodeSince(), ""), (nm.CodeSince(changes=("made_up",)), " --accept-changed-simulator"),
    (nm.CodeSince(kinds=("made_up",)), " --accept-changed-simulator")])
def test_a_rebuild_is_asked_for_with_the_flag_an_added_name_needs(folder, monkeypatch, since,
                                                                  flag):
    monkeypatch.setattr(nm, "code_added_since", lambda *_: since)
    (folder / PAGE).unlink()
    assert _refused(folder).endswith("Rebuild the page first, then run this again: python3 -m "
                                     f"kalshi_betting.backtest --dashboard-only{flag}")


def test_no_rebuild_is_asked_for_when_only_a_full_run_would_help(folder):
    """A rebuild takes hours, and without the run's forecasts it would be for nothing."""
    (folder / PAGE).unlink()
    _build_folder(folder, f"{resume.kept_prefix(folder / SAVED)}0123456789abcdef", marked=False)
    (config.MODELS_DIR / config.MODEL_PREDICTIONS_FILENAME).unlink()
    said = _refused(folder)
    assert "no file of the models' forecasts" in said and "A full backtest is needed: " in said


def _build_folder(folder: Path, name: str, *, marked: bool = True) -> Path:
    """A folder of a page build beside the page's own."""
    made = folder / config.DASHBOARD_FILES_DIRNAME / name
    made.mkdir()
    if marked:
        (made / dashboard._BUILD_WRITING).write_text("")
    return made


# A process id no running process has
_GONE = 2 ** 22 + 7


@pytest.mark.parametrize("prefix", [".parking-", "", None], ids=["parking", "writing", "the page's"])
def test_a_page_build_that_may_be_running_is_waited_for(folder, prefix):
    """
    Its process number may be another program's by now, which nothing here can tell.

    So the message says what to do in both cases, and doing it is enough. A build killed
    right after it published the page leaves its mark in the folder the page reads.
    """
    if prefix is None:
        made = nm.open_page(folder / PAGE).folder
        assert f"-{os.getpid()}-" in made.name
        (made / dashboard._BUILD_WRITING).write_text("")
    else:
        made = _build_folder(folder, f"{prefix}20261226T120000Z-{os.getpid()}-0a1b2c3d")
    said = _refused(folder)
    assert f"may still be writing in {made.relative_to(folder)}." in said
    left = re.search("If a backtest command is running, wait for it to finish; if none is, "
                     r"delete (\S+)\. Then run this again\.", said)
    left = folder / left[1]
    assert left == (made if prefix else made / dashboard._BUILD_WRITING)
    shutil.rmtree(left) if left.is_dir() else left.unlink()
    assert nm.run(DAY).startswith("No model changed")


@pytest.mark.parametrize("name, marked", [
    (f".parking-20261226T120000Z-{_GONE}-0a1b2c3d", True),
    (f"20261226T120000Z-{_GONE}-0a1b2c3d", True),
    (f"20261226T120000Z-{os.getpid()}-0a1b2c3d", False),
    (".kept-0123456789abcdef-0123456789abcdef", False)],
    ids=["parking left behind", "folder left behind", "finished folder", "another run's work"])
def test_what_a_build_that_is_over_left_does_not_stop_it(folder, name, marked):
    _build_folder(folder, name, marked=marked)
    assert nm.run(DAY).startswith("No model changed")


@pytest.mark.parametrize("older", [False, True], ids=["stopped since the page", "before it"])
def test_a_stopped_build_of_this_run_has_to_be_finished_first(folder, older):
    """A page built since then, with --no-resume say, leaves the stopped build's folder there."""
    kept = _build_folder(folder, f"{resume.kept_prefix(folder / SAVED)}0123456789abcdef",
                         marked=False)
    if older:
        before = (folder / PAGE).stat().st_mtime - 60
        os.utime(kept, (before, before))
        assert nm.run(DAY).startswith("No model changed")
    else:
        said = _refused(folder)
        assert "was stopped before it finished" in said and "--dashboard-only" in said


def test_too_little_disk_space_says_how_much_is_needed(folder, monkeypatch):
    monkeypatch.setattr(nm.shutil, "disk_usage", lambda _path: shutil._ntuple_diskusage(
        10 ** 12, 10 ** 12, 2_900_000_000))
    said = _refused(folder)
    assert "needs 3 GB of free disk space, and 2.9 GB is free" in said


def test_a_refusal_after_training_warns_about_the_file_no_page_shows(folder, monkeypatch):
    fixture.give(monkeypatch, "neural_network")
    monkeypatch.setattr(nm, "bring_up_to_date", lambda *_: (_ for _ in ()).throw(
        nm.Refused("Something differs.")))
    said = _refused(folder)
    assert "The Trading tab now lists a new model file (Neural network)" in said
    # Running it again would only refuse again
    assert "wait for that full backtest before you choose it" in said
    # But not when running it again is all it takes
    said = str(nm._with_advice(nm.Refused("Locked.", nm.FIX_WAIT), _saved(folder), True, []))
    assert "run this again before you choose it" in said
    # Nor when what is beside the forecasts has to go first, since no full backtest is named then
    (folder / f"{FORECASTS}-journal").write_bytes(bytes(512))
    said = str(nm._with_advice(nm.Refused("Something differs."), _saved(folder), True, []))
    assert "full backtest" not in said and "run this again before you choose it" in said


def test_a_refusal_after_a_stopped_update_was_finished_says_so(folder, monkeypatch):
    """This start replaced both pages, so it must not say that they were not changed."""
    monkeypatch.setattr(nm, "finish_swap", lambda *_: True)
    (folder / config.PAIR_DATA_FILENAME).unlink()
    with pytest.raises(nm.Refused) as refused:
        nm.run(DAY)
    said = str(refused.value)
    assert "stopped before is now finished" in said and "Nothing else was changed." in said
    assert "were not changed" not in said and "A full backtest is needed" in said


def test_only_a_model_trained_since_the_saved_run_is_called_new(folder, monkeypatch):
    """
    The models' list keeps every file ever trained, the newest first.

    Files from before the run were never new here, and one a later update
    replaced is no news either: the newest of its kind is the one shown.
    """
    saved = _saved(folder)
    ran = datetime.fromisoformat(saved.header["saved_at"])
    shown = {kind: digest for kind, _, digest, *_ in saved.models.final_models}
    entries = [SimpleNamespace(kind=kind, digest=digest, trained_at=ran + timedelta(days=days))
               for kind, digest, days in (
                   ("neural_network", shown["neural_network"], 3), ("neural_network", "cd" * 32, 2),
                   ("xgboost", "ab" * 32, 1), ("logit", "ab" * 32, -1))]
    monkeypatch.setattr(config, "read_model_manifest", lambda: entries)
    assert nm._unlisted_models(saved) == ["XGBoost"]


def test_a_refusal_after_training_that_made_no_new_file_does_not(folder, monkeypatch):
    monkeypatch.setattr(nm, "bring_up_to_date", lambda *_: (_ for _ in ()).throw(
        nm.Refused("Something differs.")))
    assert "Trading tab" not in _refused(folder)


@pytest.mark.parametrize("error", [RuntimeError("can't start new thread"), OSError(28, "No space")],
                         ids=["unexpected", "full disk"])
def test_a_training_that_cannot_even_start_is_refused(folder, monkeypatch, error):
    monkeypatch.setattr(model_lab, "train_in_process", lambda *a, **k: (_ for _ in ()).throw(error))
    said = _refused(folder)
    assert str(error) in said
    if isinstance(error, OSError):
        assert said.endswith("Once that is put right, run this again.") and "elete" not in said
    else:
        assert said.endswith("Run this again. If it stops the same way, "
                             f"{_full_after(FORECASTS)}")


FORECASTS = f"{config.MODELS_DIRNAME}/{config.MODEL_PREDICTIONS_FILENAME}"
COMMAND = "python3 -m kalshi_betting.backtest --start-date 2026-03-01"
FULL_RUN = f"A full backtest is needed: {COMMAND}"


def _deletion(*names: str) -> str:
    """What the command says has to be deleted before a full backtest, and why."""
    return (f"delete {backtest.join_names(list(names))}, since a full backtest could take a wrong "
            "number from there. The trained model of each month is kept, so this adds only "
            "minutes.")


def _full_after(*names: str) -> str:
    """The same with the full backtest, when that is only one of two things to do."""
    return f"first {_deletion(*names)} Then run a full backtest: {COMMAND}"


def _beside(name: str, beside: list[str], then: str) -> str:
    """What the command says to do about files left beside a SQLite file."""
    return (f"If another program has {name} open, close it, then run this again. If you still "
            f"find {backtest.join_names(beside)} beside it, the file may be half changed: {then}")


def _damage(path: Path, part: float = 1 / 3, kept: float = 1.0) -> None:
    """Empty one page of a SQLite file, by where it is in the file, and cut the file short."""
    whole = bytearray(path.read_bytes())
    page = int(len(whole) // 4096 * part) * 4096
    whole[page:page + 4096] = bytes(4096)
    # A new file, never written through to a second name of the old one
    path.unlink()
    path.write_bytes(bytes(whole[:int(len(whole) * kept)]))


@pytest.fixture
def no_training(monkeypatch):
    """Fail if anything is trained."""
    monkeypatch.setattr(nm, "train_again", lambda *_: pytest.fail("the models were trained"))


@pytest.mark.parametrize("kept, says", [(0.5, "malformed"), (1.0, "their file is damaged")],
                         ids=["cut short", "one bad page"])
def test_a_damaged_forecasts_file_has_to_be_deleted_first(folder, no_training, kept, says):
    """
    A full backtest's training starts from a copy of it, and would stop where this one did.

    No other check reads the page in the middle.
    """
    path = folder / FORECASTS
    _damage(path, kept=kept)
    said = _refused(folder)
    assert says in said and "Run this again" not in said
    assert said.endswith(f"\nFirst {_deletion(FORECASTS)}\n{FULL_RUN}")
    # Doing the first half alone changes nothing about the second
    path.unlink()
    said = _refused(folder)
    assert "A full backtest is needed: " in said and "First delete" not in said


@pytest.mark.parametrize("name", [FORECASTS, config.PAIR_DATA_FILENAME],
                         ids=["forecasts", "pair database"])
@pytest.mark.parametrize("also", ["page", "disk"], ids=["the page is missing", "the disk is full"])
def test_a_damaged_file_is_found_before_anything_else_is_asked_for(folder, monkeypatch,
                                                                   no_training, name, also):
    """A rebuild of the page takes hours, and neither it nor a freed disk would help."""
    _damage(folder / name, 0.9)
    if also == "page":
        (folder / PAGE).unlink()
    else:
        monkeypatch.setattr(nm.shutil, "disk_usage", lambda _path: shutil._ntuple_diskusage(
            10 ** 12, 10 ** 12, 2_000_000_000))
    said = _refused(folder)
    assert "is damaged" in said and "A full backtest is needed: " in said
    assert "Rebuild" not in said and "disk space" not in said and "un this again" not in said


@pytest.mark.parametrize("beside, there, says", [
    ((), True, f"Run this again. If it stops the same way, {_full_after(FORECASTS)}"),
    ((), False, f"Run this again. If it stops the same way, a full backtest is needed: {COMMAND}"),
    (("-journal",), True, _beside(
        config.PAIR_DATA_FILENAME, ["pair_data.sqlite-journal"], _full_after(
            config.PAIR_DATA_FILENAME, "pair_data.sqlite-journal", FORECASTS))),
    (("-journal",), False, _beside(
        config.PAIR_DATA_FILENAME, ["pair_data.sqlite-journal"], _full_after(
            config.PAIR_DATA_FILENAME, "pair_data.sqlite-journal")))],
    ids=["the forecasts", "nothing", "all of it", "the pair database"])
def test_what_has_to_go_is_only_deleted_for_the_full_run(folder, monkeypatch, beside, there, says):
    """An error none of the checks looks for says to try again first, which needs no file gone."""
    monkeypatch.setattr(nm, "load_saved_run", lambda *_: (_ for _ in ()).throw(
        RuntimeError("something odd")))
    for suffix in beside:
        (folder / f"{config.PAIR_DATA_FILENAME}{suffix}").write_bytes(bytes(512))
    if not there:
        (folder / FORECASTS).unlink()
    said = _refused(folder)
    assert "something odd" in said and said.endswith(f"\n{says}")


def test_a_mistyped_setting_never_asks_to_delete_the_forecasts(folder, monkeypatch):
    """Once it is corrected the next start says what the damage means."""
    _damage(folder / FORECASTS)
    monkeypatch.setattr(config, "MODEL_CALIBRATION_FOLDS", "3")
    said = _refused(folder)
    assert "Correct it, then run this again." in said and "elete" not in said


def test_a_damaged_new_forecasts_file_is_deleted_without_losing_the_saved_one(folder, monkeypatch):
    """A try that stopped after its training left the saved run's forecasts under a second name."""
    fixture.give(monkeypatch, "neural_network")
    with monkeypatch.context() as patcher:
        patcher.setattr(nm, "bring_up_to_date", _stop)
        with pytest.raises(_Stopped):
            nm.run(DAY)
    _damage(folder / FORECASTS)
    with monkeypatch.context() as patcher:
        patcher.setattr(nm, "train_again", lambda *_: pytest.fail("the models were trained"))
        said = _refused(folder)
    assert f"Delete {FORECASTS}, then run this again: it is damaged" in said
    assert "full backtest" not in said
    (folder / FORECASTS).unlink()
    assert "Neural network retrained" in nm.run(DAY)


@pytest.mark.parametrize("live", ["saved", "newer"], ids=["the live file is", "nowhere else"])
def test_a_damaged_second_name_is_never_used(folder, monkeypatch, live):
    kept = folder / config.NEW_MODELS_DIRNAME / nm._FORECASTS_NAME
    kept.parent.mkdir(exist_ok=True)
    shutil.copyfile(folder / FORECASTS, kept)
    # In the middle of the forecasts themselves, which every check reads
    _damage(kept, 0.5)
    if live == "newer":
        _another_training(folder, folder / FORECASTS)
        said = _refused(folder)
        assert "forecasts are gone" in said
        assert said.endswith(f"\nFirst {_deletion(FORECASTS)}\n{FULL_RUN}")
    else:
        fixture.give(monkeypatch, "neural_network")
        assert "Neural network retrained" in nm.run(DAY)


def test_forecasts_that_vanish_after_the_training_are_refused(folder, monkeypatch, caplog):
    """An error none of the checks looks for still gives a plain message, with the rest in the log."""
    def train(*args, **kwargs):
        """Train, and lose the forecasts file."""
        run = model_lab.train(*args, **kwargs)
        run.predictions_file.unlink()
        return run

    fixture.give(monkeypatch, "neural_network")
    monkeypatch.setattr(model_lab, "train_in_process", train)
    said = _refused(folder)
    assert "no forecasts file" in said and "The Trading tab now lists a new model file" in said
    assert "Traceback" in caplog.text
    # The saved run's own forecasts are still there under their second name
    monkeypatch.setattr(model_lab, "train_in_process", model_lab.train)
    assert "Neural network retrained" in nm.run(DAY)


def test_a_forecasts_file_without_its_last_day_is_refused(folder):
    """Where it is missing, not what it means, is all this can say: a full backtest settles it."""
    path = config.MODELS_DIR / config.MODEL_PREDICTIONS_FILENAME
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("DELETE FROM meta WHERE key = 'data_through'")
    conn.close()
    said = _refused(folder)
    assert "data_through" in said and "If it stops the same way, first delete " in said


def test_a_second_name_that_holds_another_run_s_forecasts_is_replaced(folder, monkeypatch):
    """Left by an update that was stopped before the last full backtest."""
    kept = folder / config.NEW_MODELS_DIRNAME / nm._FORECASTS_NAME
    kept.parent.mkdir(exist_ok=True)
    kept.write_text("another run's")
    live = config.MODELS_DIR / config.MODEL_PREDICTIONS_FILENAME
    ours = live.read_bytes()
    with monkeypatch.context() as patcher:
        patcher.setattr(nm, "train_again", _stop)
        with pytest.raises(_Stopped):
            nm.run(DAY)
    assert _same(kept.read_bytes(), ours)


def _another_training(folder: Path, target: Path) -> None:
    """Put the forecasts of another training in a file's place, as every training does."""
    other = folder / "other.sqlite"
    shutil.copyfile(config.MODELS_DIR / config.MODEL_PREDICTIONS_FILENAME, other)
    conn = sqlite3.connect(other)
    with conn:
        conn.execute("UPDATE finals SET digest = substr(digest, 1, 8) || hex(zeroblob(28)) "
                     "WHERE kind = 'logit'")
        conn.execute("UPDATE forecasts SET p = p / 2")
    conn.close()
    target.parent.mkdir(exist_ok=True)
    os.replace(other, target)


def test_a_second_name_that_holds_the_saved_run_s_forecasts_is_kept_and_used(folder, monkeypatch):
    """Left by an earlier try. Another training that ends during the checks then changes nothing."""
    live = config.MODELS_DIR / config.MODEL_PREDICTIONS_FILENAME
    kept = folder / config.NEW_MODELS_DIRNAME / nm._FORECASTS_NAME
    kept.parent.mkdir(exist_ok=True)
    os.link(live, kept)
    ours, real = kept.read_bytes(), model_lab.run_from_file

    def read(*args, **kwargs):
        """Read the forecasts right after another training ended."""
        _another_training(folder, live)
        return real(*args, **kwargs)

    monkeypatch.setattr(model_lab, "run_from_file", read)
    monkeypatch.setattr(nm, "train_again", _stop)
    with pytest.raises(_Stopped):
        nm.run(DAY)
    assert _same(kept.read_bytes(), ours)


def test_forecasts_replaced_right_after_the_checks_are_never_kept_as_the_saved_run_s(
        folder, monkeypatch):
    """The second name is looked at again once it is made, before anything is trained."""
    real = nm.starting_checks

    def checks(*given):
        """The real checks, and another training that ends right after them."""
        checked = real(*given)
        _another_training(folder, config.MODELS_DIR / config.MODEL_PREDICTIONS_FILENAME)
        return checked

    monkeypatch.setattr(nm, "starting_checks", checks)
    monkeypatch.setattr(nm, "train_again", _stop)
    said = _refused(folder)
    assert "forecasts are gone" in said and "trained again" in said


@pytest.mark.parametrize("damage, says", [
    (lambda path: path.unlink(), "no file of the models' forecasts"),
    (lambda path: path.write_bytes(b"not a database"), "not a database")],
    ids=["missing", "damaged"])
def test_an_older_second_name_never_hides_what_is_wrong_with_the_forecasts(folder, damage, says):
    """Nothing is known then about another training, so none is blamed."""
    _another_training(folder, folder / config.NEW_MODELS_DIRNAME / nm._FORECASTS_NAME)
    damage(config.MODELS_DIR / config.MODEL_PREDICTIONS_FILENAME)
    said = _refused(folder)
    assert says in said and "trained again" not in said


def test_a_second_name_that_is_locked_is_never_deleted(folder, monkeypatch):
    """After a try that stopped, the saved run's forecasts are nowhere else."""
    fixture.give(monkeypatch, "neural_network")
    with monkeypatch.context() as patcher:
        patcher.setattr(nm, "bring_up_to_date", _stop)
        with pytest.raises(_Stopped):
            nm.run(DAY)
    kept = folder / config.NEW_MODELS_DIRNAME / nm._FORECASTS_NAME
    ours, real = kept.read_bytes(), sqlite3.connect
    other = real(kept)
    other.execute("BEGIN EXCLUSIVE")
    with monkeypatch.context() as patcher:
        patcher.setattr(sqlite3, "connect", lambda *a, **k: real(*a, **{**k, "timeout": 0}))
        said = _refused(folder)
    other.close()
    assert "locked" in said and said.endswith("Wait for it to finish, then run this again.")
    assert _same(kept.read_bytes(), ours)
    assert "Neural network retrained" in nm.run(DAY)


def _killed_while_changing(path: Path, sql: str, *, log: bool) -> list[str]:
    """
    Leave a SQLite file as a program that was killed while it changed it leaves it.

    With a log the change is only in the file beside it, else half of it is in
    the file itself. Gives the names of the files beside it.
    """
    there = path.parent / "elsewhere"
    there.mkdir()
    other = sqlite3.connect(shutil.copyfile(path, there / path.name), isolation_level=None)
    if log:
        other.execute("PRAGMA journal_mode = WAL")
    # So little memory that the change is written out before it is finished
    other.execute("PRAGMA cache_size = 5")
    other.execute("BEGIN IMMEDIATE")
    other.execute(sql)
    if log:
        other.execute("COMMIT")
    # A new file, never written through to a second name of the old one
    path.unlink()
    beside = [f"{path.name}{suffix}" for suffix in (["-wal", "-shm"] if log else ["-journal"])]
    assert {side.name for side in there.iterdir()} == {path.name, *beside}
    for name in (path.name, *beside):
        shutil.copyfile(there / name, path.with_name(name))
    if not log:
        other.execute("ROLLBACK")
    other.close()
    shutil.rmtree(there)
    return beside


def _advice(path: Path, beside: list[str], folder: Path) -> str:
    """What the command says to do about files left beside one that holds forecasts."""
    name = str(path.relative_to(folder))
    return _beside(name, beside, f"delete {backtest.join_names([name, *beside])}, then run this "
                                 "again.")


HALF = "UPDATE forecasts SET p = p / 2 WHERE kind = 'xgboost'"


@pytest.mark.parametrize("log", [False, True], ids=["journal", "log"])
def test_nothing_is_done_while_a_change_to_the_forecasts_is_unfinished(folder, no_training, log):
    """SQLite would read what is beside the file into the new one a training puts there."""
    live = folder / FORECASTS
    beside = _killed_while_changing(live, HALF, log=log)
    said = _refused(folder)
    assert said.startswith(f"Another program is changing {FORECASTS}, or was stopped")
    assert said.endswith(_advice(live, beside, folder)) and "full backtest" not in said
    # Doing it leads on, to a full backtest here: these were the saved run's only forecasts
    for name in (live.name, *beside):
        live.with_name(name).unlink()
    said = _refused(folder)
    assert "no file of the models' forecasts" in said and "A full backtest is needed: " in said


@pytest.mark.parametrize("log", [False, True], ids=["journal", "log"])
def test_what_is_left_beside_the_forecasts_goes_first_whatever_else_is_wrong(folder, log):
    """A full backtest would train beside it too, and end with no model's results."""
    beside = _killed_while_changing(folder / FORECASTS, HALF, log=log)
    (folder / SAVED).unlink()
    said = _refused(folder)
    assert "There is no saved backtest" in said and "A full backtest is needed" not in said
    assert _advice(folder / FORECASTS, beside, folder) in said


def test_a_program_that_is_done_with_the_forecasts_stops_nothing(folder, monkeypatch):
    """One that put the file in SQLite's write-ahead form leaves it so, and reading it leaves files."""
    other = sqlite3.connect(folder / FORECASTS, isolation_level=None)
    other.execute("PRAGMA journal_mode = WAL")
    other.execute("CREATE TABLE another_program_s (a)")
    said = _refused(folder)
    assert "If another program has models/predictions.sqlite open, close it" in said
    other.close()
    assert nm.run(DAY).startswith("No model changed")
    # None of them is left where the next update puts the second name
    assert list((folder / config.NEW_MODELS_DIRNAME).iterdir()) == []
    fixture.give(monkeypatch, "neural_network")
    assert "Neural network retrained" in nm.run(DAY)


@pytest.mark.parametrize("log", [False, True], ids=["journal", "log"])
@pytest.mark.parametrize("which", ["live", "kept"], ids=["the new forecasts", "the saved run's"])
def test_forecasts_someone_else_changed_are_never_read_into_new_ones(folder, monkeypatch, log,
                                                                     which):
    """After a try that stopped, following the message gives what an update without it gives."""
    fixture.give(monkeypatch, "neural_network")
    before = _results(folder)
    with monkeypatch.context() as patcher:
        patcher.setattr(nm, "bring_up_to_date", _stop)
        with pytest.raises(_Stopped):
            nm.run(DAY)
    live, kept = folder / FORECASTS, folder / config.NEW_MODELS_DIRNAME / nm._FORECASTS_NAME
    changed = live if which == "live" else kept
    beside = _killed_while_changing(changed, HALF, log=log)
    with monkeypatch.context() as patcher:
        patcher.setattr(nm, "train_again", lambda *_: pytest.fail("the models were trained"))
        said = _refused(folder)
    assert said.endswith(_advice(changed, beside, folder))
    for name in (changed.name, *beside):
        changed.with_name(name).unlink()
    if which == "kept":
        # The training that stopped replaced the only other copy
        said = _refused(folder)
        assert "forecasts are gone" in said and "A full backtest is needed: " in said
        return
    assert "Neural network retrained" in nm.run(DAY)
    after = _results(folder)
    same = [key for key in before if key[0] != "neural_network"]
    assert same and {key: after[key] for key in same} == {key: before[key] for key in same}


@pytest.mark.parametrize("where, step, time", [
    (nm, "results_for", 1), (nm, "starting_checks", 1), (nm, "train_again", 0),
    (model_lab, "train_in_process", 1), (nm, "results_for", 2), (backtest, "_write_saved_run", 1)],
    ids=["in the checks", "after them", "before the training", "after it", "in the replays",
         "after the pages"])
@pytest.mark.parametrize("log", [False, True], ids=["journal", "log"])
def test_a_change_to_the_forecasts_that_starts_later_is_seen_before_anything_is_published(
        folder, monkeypatch, where, step, time, log):
    fixture.give(monkeypatch, "neural_network")
    real, calls, beside = getattr(where, step), [], []

    def and_a_change(*args, **kwargs):
        """The real step, and another program that is killed while it changes them, after it or before."""
        def change(when):
            if when == time and not beside:
                beside.extend(_killed_while_changing(folder / FORECASTS, HALF, log=log))

        change(len(calls))
        done = real(*args, **kwargs)
        calls.append(step)
        change(len(calls))
        return done

    monkeypatch.setattr(where, step, and_a_change)
    if (step, time) in (("results_for", 1), ("starting_checks", 1)):
        monkeypatch.setattr(nm, "train_again", lambda *_: pytest.fail("the models were trained"))
    said = _refused(folder)
    assert said.startswith(f"Another program is changing {FORECASTS}, or was stopped")
    assert _advice(folder / FORECASTS, beside, folder) in said


def test_forecasts_damaged_while_this_ran_have_to_be_deleted_first_too(folder, monkeypatch):
    """The full backtest asked for would otherwise stop at the damage and keep no model's results."""
    def stop(*_given):
        """Damage the file the training left, then refuse."""
        _damage(folder / FORECASTS)
        raise nm.Refused("Something differs.")

    monkeypatch.setattr(nm, "bring_up_to_date", stop)
    said = _refused(folder)
    assert said.endswith(f"\nFirst {_deletion(FORECASTS)}\n{FULL_RUN}")


def test_a_change_to_the_pair_database_that_is_not_finished_is_waited_out(folder):
    """The file SQLite keeps beside it goes when the other program is done, and nothing is wrong then."""
    path = folder / config.PAIR_DATA_FILENAME
    other = sqlite3.connect(path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    other.execute("CREATE TABLE another_program_s (a)")
    said = _refused(folder)
    assert f"{path.name}-journal beside it" in said
    assert f"If another program has {path.name} open, close it, then run this again." in said
    other.execute("ROLLBACK")
    other.close()
    assert nm.run(DAY).startswith("No model changed")


@pytest.mark.parametrize("left", [["-journal"], ["-wal", "-shm"]], ids=["journal", "log"])
@pytest.mark.parametrize("why", ["the file itself", "no saved run", "an odd error"])
def test_a_full_run_is_only_asked_for_once_nothing_is_beside_the_pair_database(
        folder, monkeypatch, left, why):
    """One can neither put a new database in place nor train while such a file is there."""
    path = folder / config.PAIR_DATA_FILENAME
    for suffix in left:
        path.with_name(path.name + suffix).write_bytes(bytes(512))
    if why == "no saved run":
        (folder / SAVED).unlink()
    elif why == "an odd error":
        monkeypatch.setattr(nm, "load_saved_run", lambda *_: 1 / 0)
    names = [path.name + suffix for suffix in left]
    said = _refused(folder)
    says = "\n" + _beside(path.name, names, _full_after(path.name, *names, FORECASTS))
    # Without a saved run nothing says which day to start from
    assert said.endswith(says.removesuffix(" --start-date 2026-03-01")
                         if why == "no saved run" else says)
    # It is never said without the files that have to go first
    assert "full backtest is needed" not in said
    with pytest.raises(pair_db.PairDataError, match="is not replaced"):
        pair_db._refuse_side_files(path)
    for name in (path.name, *names):
        path.with_name(name).unlink()
    pair_db._refuse_side_files(path)
    # A full backtest that then cannot build the database trains nothing, where it would else
    # train on one that is half changed
    assert config.PAIR_DATA_FILE == path
    assert backtest._train_models(
        database=backtest._DATABASE_KEPT) == backtest._NO_PAIR_DATABASE_WRITTEN


@pytest.mark.parametrize("change, then", [
    ("BEGIN IMMEDIATE", _beside(
        config.PAIR_DATA_FILENAME, ["pair_data.sqlite-journal"], _full_after(
            config.PAIR_DATA_FILENAME, "pair_data.sqlite-journal", FORECASTS))),
    ("BEGIN EXCLUSIVE", "Wait for it to finish, then run this again.")],
    ids=["being changed", "locked"])
def test_a_pair_database_in_use_when_the_training_starts_is_waited_for(
        folder, monkeypatch, real_training, change, then):
    """The training says so in its own words, which hold no next step."""
    fixture.give(monkeypatch, "neural_network")
    real, others = nm.train_again, []

    def train(checked):
        """The real training, right after another program began to change the pair database."""
        others.append(sqlite3.connect(folder / config.PAIR_DATA_FILENAME, isolation_level=None))
        others[0].execute(change)
        if change == "BEGIN IMMEDIATE":
            others[0].execute("CREATE TABLE another_program_s (a)")
        return real(checked)

    with monkeypatch.context() as patcher:
        patcher.setattr(nm, "train_again", train)
        with pytest.raises(nm.Refused) as refused:
            nm.run(DAY)
    said = str(refused.value)
    assert said.startswith("The models could not be trained: the training failed: PairDataError: ")
    assert said.endswith(then) and "put right" not in said
    # When that program is done, running it again is all it takes
    others[0].execute("ROLLBACK")
    others[0].close()
    assert "Neural network retrained" in nm.run(DAY)


def test_a_pair_database_without_a_column_of_today_s_code_needs_a_full_run(folder, monkeypatch,
                                                                           real_training):
    """It stores the names of its columns, so only the training finds that one was added since."""
    conn = sqlite3.connect(folder / config.PAIR_DATA_FILENAME)
    with conn:
        names = json.loads(conn.execute("SELECT value FROM meta WHERE key = ?",
                                        (pair_db.MODEL_INPUT_COLUMNS_KEY,)).fetchone()[0])
        conn.execute("UPDATE meta SET value = ? WHERE key = ?",
                     (json.dumps(names[1:]), pair_db.MODEL_INPUT_COLUMNS_KEY))
    conn.close()
    said = _refused(folder)
    assert "The pair database does not hold what today's code trains on." in said
    assert said.endswith("A full backtest is needed: python3 -m kalshi_betting.backtest "
                         "--start-date 2026-03-01")


def test_a_training_that_fails_for_another_reason_says_what_to_do(folder, monkeypatch):
    """No full backtest puts it right, so none is asked for."""
    monkeypatch.setattr(model_lab, "train_in_process", lambda *a, **k: "the training failed: disk")
    assert _refused(folder).endswith("Once that is put right, run this again.")


@pytest.mark.parametrize("wrong, says", [
    ("damaged", "The pair database is damaged."), ("an hour", "though it was not built again"),
    ("an early hour", "or in the pair database is wrong"), ("the months", "on other months now")])
def test_a_pair_database_that_cannot_be_trusted_is_deleted_before_the_full_run(
        folder, monkeypatch, wrong, says):
    """A full backtest that cannot build it again goes on with the old one, and trains on it."""
    if wrong == "damaged":
        _damage(folder / config.PAIR_DATA_FILENAME, 0.9)
    elif wrong == "an hour":
        monkeypatch.setattr(model_lab, "same_hours_differ", lambda *_: True)
    elif wrong == "the months":
        monkeypatch.setattr(config, "MODEL_MIN_TRAIN_PAIRS", 60)
    else:
        # Before the first month with forecasts, so no forecasts file says what it was
        conn = sqlite3.connect(folder / config.PAIR_DATA_FILENAME)
        with conn:
            assert conn.execute(
                f"UPDATE snapshots SET {model_lab._GAP_COLUMN} = 40 * {model_lab._GAP_COLUMN} "
                "WHERE (pair_id, ts) = (SELECT s.pair_id, s.ts FROM snapshots s JOIN pairs p USING "
                f"(pair_id) WHERE p.impossible = 0 AND s.{model_lab._BUYABLE_COLUMN} = 1 AND "
                f"s.{model_lab._GAP_COLUMN} > 0 ORDER BY s.ts LIMIT 1)").rowcount == 1
        conn.close()
    said = _refused(folder)
    assert says in said
    assert f"\nFirst {_deletion(config.PAIR_DATA_FILENAME, FORECASTS)}\n{FULL_RUN}" in said


@pytest.mark.parametrize("kind, wrong, scored", [
    # A model whose scores changed too would count as trained again
    ("logit", 0.25, 0), ("random_forest", 0.25, 0), ("logit", 2.0, 1)],
    ids=["the model checked first", "another", "no share at all"])
def test_a_wrong_number_in_the_forecasts_does_not_outlive_the_advice(folder, monkeypatch, kind,
                                                                     wrong, scored):
    """SQLite sees nothing wrong with it, and every training copies what it need not work out."""
    path = folder / FORECASTS

    def forecasts():
        """Every forecast in the file."""
        conn = sqlite3.connect(path)
        try:
            return conn.execute("SELECT kind, ticker_a, ticker_b, ts, p FROM forecasts "
                                "WHERE kind != 'neural_network' ORDER BY 1, 2, 3, 4").fetchall()
        finally:
            conn.close()

    right = forecasts()
    conn = sqlite3.connect(path)
    with conn:
        # In the weekly hours the replays buy in
        conn.execute("UPDATE forecasts SET p = ? WHERE kind = ? AND (ticker_a, ticker_b, ts) IN "
                     "(SELECT ticker_a, ticker_b, ts FROM test_rows WHERE monday = 1 AND test = ?)",
                     (wrong, kind, scored))
    conn.close()
    assert not nm._damaged(path)
    fixture.give(monkeypatch, "neural_network")
    said = _refused(folder)
    assert f"{FORECASTS}, since a full backtest could take a wrong number" in said
    # The training a full backtest makes: without the deletion first, then after it
    for gone in (False, True):
        if gone:
            path.unlink()
        model_lab.train(config.PAIR_DATA_FILE, config.MODELS_DIR, log_file=config.MODEL_LAB_LOG_FILE)
        assert (forecasts() == right) == gone


@pytest.mark.parametrize("name", [FORECASTS, f"{config.NEW_MODELS_DIRNAME}/{nm._FORECASTS_NAME}"],
                         ids=["the file", "its second name"])
def test_a_name_in_a_forecasts_file_that_is_no_text_counts_as_damage(folder, name):
    """Python stops at it with an error of its own, before SQLite can say anything."""
    whole, path = (folder / FORECASTS).read_bytes(), folder / name
    at = whole.index(b"PRIMARY KEY (kind, month)") + len(b"PRIMARY KEY (kind, ")
    path.parent.mkdir(exist_ok=True)
    path.unlink(missing_ok=True)
    path.write_bytes(whole[:at] + b"\xe5" + whole[at + 1:])
    with pytest.raises(UnicodeDecodeError):
        model_lab.forecasts_belong_to(path)
    assert nm._damaged(path)
    if name == FORECASTS:
        said = _refused(folder)
        assert said.startswith("The models' forecasts cannot be read: ")
        assert said.endswith(f"\nFirst {_deletion(FORECASTS)}\n{FULL_RUN}")
    else:
        # The saved run's own are in the other file, which is whole
        assert nm.run(DAY).startswith("No model changed")


@pytest.mark.parametrize("name, look", [(config.PAIR_DATA_FILENAME, (pair_db, "files_beside")),
                                        (FORECASTS, (nm, "_unfinished"))],
                         ids=["pair database", "forecasts"])
def test_a_journal_that_goes_while_the_message_is_written_does_not_stop_it(folder, monkeypatch,
                                                                           name, look):
    """Another program makes and deletes one many times a second while it writes."""
    path = folder / name
    journal, real = path.with_name(f"{path.name}-journal"), getattr(*look)
    journal.write_bytes(bytes(512))

    def once(target):
        """What the real look finds, with the journal gone right after it."""
        found = real(target)
        if target == path:
            journal.unlink(missing_ok=True)
        return found

    monkeypatch.setattr(*look, once)
    said = str(nm._with_advice(nm.Refused("Something is wrong."), None, False, []))
    if path.name == config.PAIR_DATA_FILENAME:
        assert "If you still find pair_data.sqlite-journal beside it" in said
    else:
        assert said.endswith(f"\nFirst {_deletion(FORECASTS)}\n{FULL_RUN}")


@pytest.mark.parametrize("beside", [False, True], ids=["nothing beside it", "a journal beside it"])
def test_a_message_that_says_itself_what_to_delete_is_not_told_twice(folder, beside):
    path = folder / FORECASTS
    if beside:
        path.with_name(f"{path.name}-journal").write_bytes(bytes(512))
    said = str(nm._with_advice(nm.Refused(
        f"Delete {backtest.join_names(nm._with_files_beside(path))}, then run this again.",
        nm.FIX_NOTHING), None, False, []))
    assert said.count("elete") == 1 and said.count("run this again") == 1


# ── Settings that change more of the results than the models ──────────────────

@pytest.fixture(params=[True, False], ids=["the models use it", "no model uses it"])
def least_life(request, tmp_path, monkeypatch) -> Path:
    """
    A full backtest's folder, with or without a switch on that uses the least planned hours.

    The shipped settings have one on. The monthly k uses them whatever the switches say.
    """
    if not request.param:
        return request.getfixturevalue("folder")
    monkeypatch.setattr(config, "MODEL_RESHAPED_INPUTS", True)
    (tmp_path / "reshaped").mkdir()
    run = fixture.full_run(tmp_path / "reshaped")
    fixture.point_at(monkeypatch, run.folder)
    return run.folder


def _without_its_settings(folder: Path) -> None:
    """Take out of the forecasts file the settings it says it was written with, as older code left it."""
    conn = sqlite3.connect(folder / FORECASTS)
    with conn:
        assert conn.execute("DELETE FROM meta WHERE key LIKE 'MODEL_%'").rowcount == 2
    conn.close()


def test_another_least_life_is_refused_before_anything_is_trained(least_life, monkeypatch):
    before = fixture.files_of(least_life)
    with monkeypatch.context() as patcher:
        patcher.setattr(config, "MODEL_WEIGHT_MIN_LIFE_HOURS", 100)
        patcher.setattr(nm, "train_again", lambda *_: pytest.fail("the models were trained"))
        said = _refused(least_life)
    assert said.startswith("MODEL_WEIGHT_MIN_LIFE_HOURS was 24 when the saved models' forecasts "
                           "were written, and is 100 now. The monthly k that every model is "
                           "compared with depends on it")
    assert said.endswith(FULL_RUN)
    # Not even the models folder changed, so with the number put back there is nothing to do
    assert _same(fixture.files_of(least_life), before)
    assert nm.run(DAY).startswith("No model changed")


def test_another_least_life_is_named_when_the_forecasts_do_not_say_theirs(least_life, monkeypatch):
    """Older code wrote the file without it, so only the results can tell, after the training."""
    _without_its_settings(least_life)
    with monkeypatch.context() as patcher:
        patcher.setattr(config, "MODEL_WEIGHT_MIN_LIFE_HOURS", 100)
        for _try in range(2):
            said = _refused(least_life)
            assert said.startswith("The monthly k that every model is compared with came out "
                                   "differently than in the saved backtest. That happens when "
                                   "MODEL_WEIGHT_MIN_LIFE_HOURS was changed")
            assert FULL_RUN in said and "today's code" not in said
    # The saved run's own forecasts are still there, so putting the number back is enough
    assert nm.run(DAY).startswith(
        "Logit, Random forest, XGBoost and Neural network retrained December 26."
        if config.MODEL_RESHAPED_INPUTS else "No model changed")
    fixture.give(monkeypatch, "logit")
    assert "Logit retrained December 28." in nm.run(date(2026, 12, 28))


@pytest.mark.parametrize("now, says", [
    (100, "The monthly k that every model is compared with came out differently"),
    (24, "MODEL_WEIGHT_MIN_LIFE_HOURS was 100 when the saved models' forecasts were written, "
         "and is 24 now")], ids=["still changed", "put back"])
def test_a_training_by_hand_with_another_least_life_is_named(folder, monkeypatch, now, says):
    """No model learned anything else, so the forecasts file still names the saved run's models."""
    with monkeypatch.context() as patcher:
        patcher.setattr(config, "MODEL_WEIGHT_MIN_LIFE_HOURS", 100)
        model_lab.train(config.PAIR_DATA_FILE, config.MODELS_DIR, log_file=config.MODEL_LAB_LOG_FILE)
    monkeypatch.setattr(config, "MODEL_WEIGHT_MIN_LIFE_HOURS", now)
    monkeypatch.setattr(nm, "train_again", lambda *_: pytest.fail("the models were trained"))
    said = _refused(folder)
    assert said.startswith(says) and said.endswith(FULL_RUN)


def test_another_number_of_scored_hours_is_refused_before_anything_is_trained(folder, monkeypatch):
    with monkeypatch.context() as patcher:
        patcher.setattr(config, "MODEL_TEST_SAMPLE_ROWS", 60)
        patcher.setattr(nm, "train_again", lambda *_: pytest.fail("the models were trained"))
        said = _refused(folder)
    assert said.startswith("MODEL_TEST_SAMPLE_ROWS was 1000000 when the saved models' forecasts "
                           "were written, and is 60 now. How many test hours the scores count "
                           "depends on it")
    assert said.endswith(FULL_RUN)
    # More hours than any month has are all of them, as before
    monkeypatch.setattr(config, "MODEL_TEST_SAMPLE_ROWS", 2_000_000)
    assert nm.run(DAY).startswith("No model changed")


def test_another_number_of_scored_hours_is_named_when_the_forecasts_do_not_say_theirs(
        folder, monkeypatch):
    _without_its_settings(folder)
    monkeypatch.setattr(config, "MODEL_TEST_SAMPLE_ROWS", 60)
    said = _refused(folder)
    assert said.startswith("How many test hours the scores count came out differently than in the "
                           "saved backtest. That happens when MODEL_TEST_SAMPLE_ROWS was changed")
    assert FULL_RUN in said and "today's code" not in said


@pytest.mark.parametrize("step, time", [("train_again", 1), ("check_same_results", 2)],
                         ids=["before the last check", "after it"])
def test_another_training_is_seen_when_no_model_changed_here(folder, monkeypatch, step, time):
    """Its forecasts are not the saved run's, so the second name must stay for the next try."""
    real, calls = getattr(nm, step), []

    def and_another(*given):
        """The real step, and another training right after it. The results are also checked first."""
        done = real(*given)
        calls.append(step)
        if len(calls) == time:
            _another_training(folder, config.MODELS_DIR / config.MODEL_PREDICTIONS_FILENAME)
        return done

    with monkeypatch.context() as patcher:
        patcher.setattr(nm, step, and_another)
        said = _refused(folder)
    assert said.startswith("The models were trained again by another command while this ran")
    assert said.endswith("Wait for it to finish, then run this again.")
    assert (folder / config.NEW_MODELS_DIRNAME / nm._FORECASTS_NAME).exists()
    assert "Logit" in nm.run(DAY)


def test_forecasts_locked_when_no_model_changed_are_waited_for(folder, monkeypatch):
    """Whether another training replaced them cannot be read then either, which is no other reason."""
    real, connect, others = nm.train_again, sqlite3.connect, []

    def train(checked):
        """The real training, and another program that has its forecasts open right after it."""
        run = real(checked)
        others.append(connect(config.MODELS_DIR / config.MODEL_PREDICTIONS_FILENAME))
        others[0].execute("BEGIN EXCLUSIVE")
        return run

    with monkeypatch.context() as patcher:
        patcher.setattr(nm, "train_again", train)
        patcher.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0}))
        said = _refused(folder)
    others[0].close()
    assert "locked" in said and said.endswith("Wait for it to finish, then run this again.")
    assert "nothing to update" in nm.run(DAY)


def test_another_training_while_the_pages_are_written_stops_it(folder, monkeypatch):
    """The update would name models whose forecasts are gone, so nothing could be added to it again."""
    fixture.give(monkeypatch, "neural_network")
    real = backtest._build_models_page

    def build(*args, **kwargs):
        """The real Models page, written just after another training ended."""
        _another_training(folder, config.MODELS_DIR / config.MODEL_PREDICTIONS_FILENAME)
        return real(*args, **kwargs)

    monkeypatch.setattr(backtest, "_build_models_page", build)
    said = _refused(folder)
    assert "trained again by another command" in said and "then run this again" in said


def test_a_full_disk_leaves_everything_as_it_was(folder, monkeypatch):
    fixture.give(monkeypatch, "neural_network")

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(backtest, "_write_saved_run", full)
    # The new files beside the page are deleted too (_refused compares every file)
    assert "No space left on device" in _refused(folder)
    # And what was already written of the three, which would take up a full disk
    assert [path.name for path in (folder / config.NEW_MODELS_DIRNAME).iterdir()] == [
        nm._FORECASTS_NAME]


@pytest.mark.parametrize("said", [
    "The Calibration section could not be built (KeyError: 1).",
    "The charts from Sep 2026 could not be drawn (no library).",
    "The page could not be put together (KeyError: 1).",
    "The Accuracy section could not be built (TypeError: '<' not supported).",
    model_page.BAD_SHAPE.format(total=2)])
def test_a_models_page_with_a_part_missing_is_never_published(folder, monkeypatch, said):
    fixture.give(monkeypatch, "neural_network")
    real = model_page._render
    monkeypatch.setattr(model_page, "_render", lambda *given: real(*given).replace(
        "</main>", f"{model_page._note(said, 'warn')}</main>"))
    refused = _refused(folder)
    # A full backtest would draw it with the same code
    assert f"could not be drawn again: {said}" in refused and "full backtest" not in refused
    assert "Once that is put right, run this again." in refused


def test_a_models_page_that_cannot_be_written_stops_the_update(folder, monkeypatch):
    fixture.give(monkeypatch, "neural_network")
    monkeypatch.setattr(backtest, "_build_models_page", lambda *_, **__: None)
    assert "could not be drawn again: it could not be written" in _refused(folder)


def test_a_models_page_without_results_counts_as_one_with_a_part_missing():
    assert model_page.what_failed(model_page._render(None, None, None)) == model_page.NO_RESULTS


# ── The live model ────────────────────────────────────────────────────────────

def test_a_live_model_that_was_retrained_is_called_an_older_version(tmp_path, monkeypatch):
    """The saved live settings trade the file the full run shows; the update trains a newer one."""
    folder = tmp_path / "live"
    folder.mkdir()
    fixture.point_at(monkeypatch, folder)
    trained = fixture.train(folder)
    kind, file, digest, *_ = trained.final_models[2]
    live = replace(config.live_settings(), tier_floors=False, origin="saved for the test",
                   model=config.ModelPin(kind=kind, file=file, digest=digest))
    inputs, _ = fixture.simulate(live, trained, monkeypatch)
    fixture.publish(folder, inputs)
    name = config.MODEL_NAMES[kind]
    page = (folder / MODELS_PAGE).read_text("utf-8")
    marks = page.count(f"{name} (saved)")
    assert marks and "older version" not in page
    # Its comparison of the two rankings may be drawn again, so it has to be there as today's
    # code draws it, and that is known before anything is trained
    with monkeypatch.context() as patcher:
        patcher.setattr(dashboard, "_section_ranking_replays", lambda *_, **__: "<p>other</p>")
        patcher.setattr(nm, "train_again", _stop)
        assert "comparison of the two rankings is drawn differently now" in _refused(folder)
    # Another kind retrained: the live model is still the file shown
    fixture.give(monkeypatch, "logit")
    assert "trade an older" not in nm.run(DAY)
    assert (folder / MODELS_PAGE).read_text("utf-8").count(f"{name} (saved)") == marks
    # The live model's own kind retrained
    fixture.give(monkeypatch, "logit", kind)
    said = nm.run(DAY)
    assert f"trade an older {name} file" in said and "changed no live setting" in said
    page = (folder / MODELS_PAGE).read_text("utf-8")
    assert f"{name} (saved)" not in page
    assert page.count(f"{name} (older version saved)") == marks
    # The comparison of the two rankings was made with the live model, so it was made again
    ranking = dashboard._section_ranking_replays(_saved(folder).sweep, risk_free=nm.open_page(
        folder / PAGE).risk_free)
    assert ranking and ranking in (folder / PAGE).read_text("utf-8")
    # A rebuild says so too
    _dashboard_only(monkeypatch)
    assert (folder / MODELS_PAGE).read_text("utf-8").count(f"{name} (older version saved)") == marks
