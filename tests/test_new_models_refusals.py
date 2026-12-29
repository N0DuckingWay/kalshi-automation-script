"""
File: test_new_models_refusals.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests for what kalshi_betting/new_models.py says when the whole command
    (new_models.run) refuses: that the saved run and its pages stay as they
    were, that the reason is right, and that doing what the message says is
    enough. They cover files that are missing, damaged, wrong or in use, and
    the settings that change more of the results than the models.
    tests/test_new_models_update.py covers the updates that go through.

Dependencies:
    Imports kalshi_betting.new_models and the modules it uses, and
    tests/new_models_fixture.py (one small full backtest, with all its files).

Notes:
    The small full backtest is run once for the module; each test works on a
    copy of its folder. No test makes a request.
"""
import gzip
import json
import os
import re
import shutil
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from kalshi_betting import backtest, config, dashboard, model_lab, model_page, pair_db, resume
from kalshi_betting import new_models as nm
from tests import new_models_fixture as fixture
from tests.conftest import apply_pre_toggle_defaults
from tests.model_lab_fixture import keep_checksum

_same, _saved, _results = fixture.same, fixture.saved_run, fixture.results_shown
_refused, _Stopped, _stop = fixture.refused, fixture.Stopped, fixture.stop
DAY, SAVED, PAGE = fixture.DAY, fixture.SAVED, fixture.PAGE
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


# ── Refusals of the whole command ─────────────────────────────────────────────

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
                             f"a full backtest is needed: {COMMAND}")


FORECASTS = f"{config.MODELS_DIRNAME}/{config.MODEL_PREDICTIONS_FILENAME}"
COMMAND = "python3 -m kalshi_betting.backtest --start-date 2026-03-01"
FULL_RUN = f"A full backtest is needed: {COMMAND}"


def _deletion(*names: str) -> str:
    """What the command says has to be deleted before a full backtest, and why."""
    why = ("a full backtest cannot replace the pair database while another file is beside it"
           if len(names) > 1 else
           "a full backtest that cannot build the pair database again would use it as it is")
    return f"delete {backtest.join_names(list(names))}, since {why}."


def _full_after(*names: str) -> str:
    """The same with the full backtest, when that is only one of two things to do."""
    return f"first {_deletion(*names)} Then run a full backtest: {COMMAND}"


def _beside(name: str, beside: list[str], then: str) -> str:
    """What the command says to do about files left beside the pair database."""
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
def test_no_full_backtest_asks_to_delete_the_forecasts(folder, no_training, kept, says):
    """
    Its own training finds a damaged file and makes the forecasts again.

    No other check reads the page in the middle.
    """
    path = folder / FORECASTS
    _damage(path, kept=kept)
    said = _refused(folder)
    assert says in said and "Run this again" not in said
    assert said.endswith(f"\n{FULL_RUN}") and "elete" not in said
    # Nor does having deleted it change what is needed
    path.unlink()
    said = _refused(folder)
    assert said.endswith(f"\n{FULL_RUN}") and "elete" not in said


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


@pytest.mark.parametrize("beside, says", [
    ((), f"Run this again. If it stops the same way, a full backtest is needed: {COMMAND}"),
    (("-journal",), _beside(
        config.PAIR_DATA_FILENAME, ["pair_data.sqlite-journal"], _full_after(
            config.PAIR_DATA_FILENAME, "pair_data.sqlite-journal")))],
    ids=["nothing", "the pair database"])
def test_what_has_to_go_is_only_deleted_for_the_full_run(folder, monkeypatch, beside, says):
    """An error none of the checks looks for says to try again first, which needs no file gone."""
    monkeypatch.setattr(nm, "load_saved_run", lambda *_: (_ for _ in ()).throw(
        RuntimeError("something odd")))
    for suffix in beside:
        (folder / f"{config.PAIR_DATA_FILENAME}{suffix}").write_bytes(bytes(512))
    said = _refused(folder)
    assert "something odd" in said and said.endswith(f"\n{says}")


def test_a_mistyped_setting_is_named_before_damaged_forecasts(folder, monkeypatch):
    """Once it is corrected the next start says what the damage means."""
    _damage(folder / FORECASTS)
    monkeypatch.setattr(config, "MODEL_CALIBRATION_FOLDS", "3")
    said = _refused(folder)
    assert "Correct it, then run this again." in said and "elete" not in said


def test_a_damaged_new_forecasts_file_is_made_again(folder, monkeypatch):
    """
    The saved run's forecasts are safe under a second name, so nothing has to be deleted.

    A try that stopped after its training left them there. This one's training
    finds the damage, and makes every forecast and final model again.
    """
    right = _forecasts(folder / FORECASTS)
    fixture.give(monkeypatch, "neural_network")
    with monkeypatch.context() as patcher:
        patcher.setattr(nm, "bring_up_to_date", _stop)
        with pytest.raises(_Stopped):
            nm.run(DAY)
    _damage(folder / FORECASTS)
    assert model_lab.damaged(folder / FORECASTS)
    assert "Logit, Random forest, XGBoost and Neural network retrained" in nm.run(DAY)
    assert not model_lab.damaged(folder / FORECASTS)
    pairs = [(old, new) for old, new in zip(right, _forecasts(folder / FORECASTS), strict=True)
             if old[0] != "neural_network"]
    assert pairs and all(old[:4] == new[:4] for old, new in pairs)
    # The random forest's threads can leave a last digit apart
    assert [new[4] for _, new in pairs] == pytest.approx([old[4] for old, _ in pairs], abs=1e-9)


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
        assert said.endswith(f"\n{FULL_RUN}") and "elete" not in said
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
    assert "data_through" in said
    assert said.endswith(f"If it stops the same way, a full backtest is needed: {COMMAND}")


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
    if target.parent == config.MODELS_DIR:
        keep_checksum(target.parent)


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
    name, left = str(path.relative_to(folder)), backtest.join_names(beside)
    return (f"If another program has {name} open, close it, then run this again. If you still "
            f"find {left} beside it, delete {left} but keep {name}, then run this again.")


HALF = "UPDATE forecasts SET p = p / 2 WHERE kind = 'xgboost'"


@pytest.mark.parametrize("log", [False, True], ids=["journal", "log"])
def test_nothing_is_done_while_a_change_to_the_forecasts_is_unfinished(folder, monkeypatch, log):
    """SQLite would read what is beside the file into the new one a training puts there."""
    live = folder / FORECASTS
    beside = _killed_while_changing(live, HALF, log=log)
    with monkeypatch.context() as patcher:
        patcher.setattr(nm, "train_again", lambda *_: pytest.fail("the models were trained"))
        said = _refused(folder)
    assert said.startswith(f"Another program is changing {FORECASTS}, or was stopped")
    assert said.endswith(_advice(live, beside, folder)) and "full backtest" not in said
    # Doing it leads on. The file may hold half of the change, so its forecasts are made again
    for name in beside:
        live.with_name(name).unlink()
    assert "Logit, Random forest, XGBoost and Neural network retrained" in nm.run(DAY)


@pytest.mark.parametrize("log", [False, True], ids=["journal", "log"])
def test_what_is_left_beside_the_forecasts_goes_first_whatever_else_is_wrong(folder, log):
    """A full backtest's training would refuse too, and leave no model's results."""
    beside = _killed_while_changing(folder / FORECASTS, HALF, log=log)
    (folder / SAVED).unlink()
    said = _refused(folder)
    assert "There is no saved backtest" in said and "A full backtest is needed" not in said
    assert _advice(folder / FORECASTS, beside, folder) in said


def test_a_program_that_is_done_with_the_forecasts_stops_nothing(folder, monkeypatch):
    """
    One that put the file in SQLite's write-ahead form leaves it so, and reading it leaves files.

    Training cannot tell what the program did to the file, so it makes every
    forecast again, once.
    """
    other = sqlite3.connect(folder / FORECASTS, isolation_level=None)
    other.execute("PRAGMA journal_mode = WAL")
    other.execute("CREATE TABLE another_program_s (a)")
    said = _refused(folder)
    assert "If another program has models/predictions.sqlite open, close it" in said
    other.close()
    said = nm.run(DAY)
    assert all(config.MODEL_NAMES[kind] in said for kind in config.MODEL_KINDS), said
    assert nm.run(DAY).startswith("No model changed")
    # None of them is left where the next update puts the second name
    assert list((folder / config.NEW_MODELS_DIRNAME).iterdir()) == []
    fixture.give(monkeypatch, "neural_network")
    assert "Neural network retrained" in nm.run(DAY)


def _forecasts(path: Path) -> list[tuple]:
    """Every forecast in a file: its model, pair, hour and number."""
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return conn.execute("SELECT kind, ticker_a, ticker_b, ts, p FROM forecasts "
                            "ORDER BY 1, 2, 3, 4").fetchall()
    finally:
        conn.close()


@pytest.mark.parametrize("log", [False, True], ids=["journal", "log"])
def test_no_training_puts_new_forecasts_beside_someone_else_s_change(folder, monkeypatch, log):
    """
    A full backtest's training refuses too: the change is outside the file, so no checksum shows it.

    SQLite would read it into the new forecasts, which are laid out as the old
    ones were, so the wrong numbers would fit.
    """
    path = folder / FORECASTS
    right = _forecasts(path)
    beside = _killed_while_changing(path, HALF, log=log)

    def train():
        """The training a full backtest makes."""
        return model_lab.train(config.PAIR_DATA_FILE, config.MODELS_DIR,
                               log_file=config.MODEL_LAB_LOG_FILE)

    with monkeypatch.context() as patcher:
        patcher.setattr(model_lab, "_walk_forward", lambda *a, **k: pytest.fail("it trained"))
        with pytest.raises(model_lab.ModelLabError, match="find predictions.sqlite-"):
            train()
    # What the message says to do is enough: the file itself is checked as always
    for name in beside:
        path.with_name(name).unlink()
    train()
    found = _forecasts(path)
    assert [row[:4] for row in found] == [row[:4] for row in right]
    # The random forest's threads can leave a last digit apart
    assert [row[4] for row in found] == pytest.approx([row[4] for row in right], abs=1e-9)


def test_a_change_begun_during_a_training_stops_it(folder, monkeypatch):
    """Looked for once more right before the new forecasts take the old ones' place."""
    path, real = folder / FORECASTS, model_lab._finish_predictions
    before = path.read_bytes()

    def finish(*given):
        """Finish the forecasts, and leave another program's journal beside the old ones."""
        real(*given)
        path.with_name(f"{path.name}-journal").write_bytes(b"unfinished")

    monkeypatch.setattr(model_lab, "_finish_predictions", finish)
    with pytest.raises(model_lab.ModelLabError, match="Another program is changing"):
        model_lab.train(config.PAIR_DATA_FILE, config.MODELS_DIR, log_file=config.MODEL_LAB_LOG_FILE)
    assert _same(path.read_bytes(), before)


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
    for name in beside:
        changed.with_name(name).unlink()
    assert "Neural network retrained" in nm.run(DAY)
    after = _results(folder)
    # Made again when the live file changed: the random forest's threads can leave a last digit apart
    apart = {"neural_network"} | ({"random_forest"} if which == "live" else set())
    same = [key for key in before if key[0] not in apart]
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
    elif step == "train_again":
        # The training itself refuses then, and hands that back as text
        monkeypatch.setattr(model_lab, "train_in_process", _IN_A_PROCESS)
    said = _refused(folder)
    assert said.startswith(f"Another program is changing {FORECASTS}, or was stopped")
    assert _advice(folder / FORECASTS, beside, folder) in said


def test_forecasts_damaged_while_this_ran_are_left_to_the_full_run(folder, monkeypatch):
    """The full backtest asked for makes them again itself."""
    def stop(*_given):
        """Damage the file the training left, then refuse."""
        _damage(folder / FORECASTS)
        raise nm.Refused("Something differs.")

    monkeypatch.setattr(nm, "bring_up_to_date", stop)
    said = _refused(folder)
    assert said.endswith(f"\n{FULL_RUN}") and "elete" not in said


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
    says = "\n" + _beside(path.name, names, _full_after(path.name, *names))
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
            config.PAIR_DATA_FILENAME, "pair_data.sqlite-journal"))),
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
    assert f"\nFirst {_deletion(config.PAIR_DATA_FILENAME)}\n{FULL_RUN}" in said


@pytest.mark.parametrize("kind, wrong, scored", [
    # A model whose scores changed too would count as trained again
    ("logit", 0.25, 0), ("random_forest", 0.25, 0), ("logit", 2.0, 1)],
    ids=["the model checked first", "another", "no share at all"])
def test_a_wrong_number_in_the_forecasts_does_not_outlive_the_next_training(
        folder, monkeypatch, kind, wrong, scored):
    """
    SQLite sees nothing wrong with it, but the training that comes next makes it right.

    That is this update's own training, unless the wrong number belongs to the
    model whose saved results are worked out again before anything is trained.
    Then it is the training of the full backtest the message asks for.
    """
    path = folder / FORECASTS

    def forecasts():
        """Every forecast in the file but those of the model that changes."""
        return [row for row in _forecasts(path) if row[0] != "neural_network"]

    right = forecasts()
    conn = sqlite3.connect(path)
    with conn:
        # In the weekly hours the replays buy in
        conn.execute("UPDATE forecasts SET p = ? WHERE kind = ? AND (ticker_a, ticker_b, ts) IN "
                     "(SELECT ticker_a, ticker_b, ts FROM test_rows WHERE monday = 1 AND test = ?)",
                     (wrong, kind, scored))
    conn.close()
    assert not model_lab.damaged(path)
    fixture.give(monkeypatch, "neural_network")
    if kind == "logit":
        said = _refused(folder)
        assert COMMAND in said and FORECASTS not in said
        # The training a full backtest makes, with nothing deleted first
        model_lab.train(config.PAIR_DATA_FILE, config.MODELS_DIR, log_file=config.MODEL_LAB_LOG_FILE)
    else:
        assert "retrained" in nm.run(DAY)
    found = forecasts()
    assert [row[:4] for row in found] == [row[:4] for row in right]
    # The random forest's threads can leave a last digit apart
    assert [row[4] for row in found] == pytest.approx([row[4] for row in right], abs=1e-9)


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
    assert model_lab.damaged(path)
    if name == FORECASTS:
        said = _refused(folder)
        assert said.startswith("The models' forecasts cannot be read: ")
        assert said.endswith(f"\n{FULL_RUN}") and "elete" not in said
    else:
        # The saved run's own are in the other file, which is whole
        assert nm.run(DAY).startswith("No model changed")


@pytest.mark.parametrize("name, look", [(config.PAIR_DATA_FILENAME, (pair_db, "files_beside")),
                                        (FORECASTS, (model_lab, "unfinished_change"))],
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
        assert said.endswith(f"\n{FULL_RUN}") and "elete" not in said


def test_a_models_folder_that_cannot_be_opened_does_not_stop_the_message(folder):
    """The message looks in there for what another program left beside the forecasts file."""
    models = folder / FORECASTS.split("/")[0]
    models.chmod(0)
    try:
        said = str(nm._with_advice(nm.Refused("Something is wrong.", nm.FIX_CAUSE), None, False,
                                   []))
    finally:
        models.chmod(0o755)
    assert said.endswith("\nOnce that is put right, run this again.")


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
    # The saved run's own forecasts are still there, so putting the number back is enough. No
    # checksum matches a file from older code, so the training made every final model again
    assert nm.run(DAY).startswith(
        "Logit, Random forest, XGBoost and Neural network retrained December 26.")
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
