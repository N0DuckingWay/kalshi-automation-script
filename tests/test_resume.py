"""
File: test_resume.py
Author: Zachary Hoffman
Last edited by: Claude

Purpose:
    Tests of resume.py, the folder that keeps a results page's finished cells
    until the page is written: which run and code it belongs to, the T-bill
    rates it holds, two builds at once, and when it is deleted.

Dependencies:
    resume.py alone. That a page taken up again is the same page is tested in
    tests/test_view_workers.py.
"""
import logging
from pathlib import Path

import pytest

from kalshi_betting import config, resume


@pytest.fixture
def saved(tmp_path) -> Path:
    """A run's saved file."""
    path = tmp_path / "saved"
    path.write_text("one run", encoding="utf-8")
    return path


def _kept_names(folder: Path) -> list[str]:
    """The folders of kept work beside a page."""
    return sorted(path.name for path in (folder / config.DASHBOARD_FILES_DIRNAME).iterdir()
                  if path.name.startswith(resume.KEPT_PREFIX))


class TestFolder:
    """Which folder a build uses, and which ones are deleted."""

    def test_one_run_and_code_have_one_folder(self, tmp_path, saved):
        first = resume.open_kept(tmp_path, saved)
        first.close()
        again = resume.open_kept(tmp_path, saved)
        assert again.folder == first.folder

    def test_another_run_deletes_the_last_one_s(self, tmp_path, saved):
        first = resume.open_kept(tmp_path, saved)
        (first.job("sell", [1]) / "a.js").write_text("x", encoding="utf-8")
        first.close()
        saved.write_text("another run", encoding="utf-8")
        second = resume.open_kept(tmp_path, saved)
        assert _kept_names(tmp_path) == [second.folder.name] != [first.folder.name]

    def test_other_code_has_its_own_and_leaves_the_first(self, tmp_path, saved, monkeypatch):
        first = resume.open_kept(tmp_path, saved)
        first.close()
        monkeypatch.setattr(resume, "code_hashes", lambda: {"backtester.py": "another"})
        second = resume.open_kept(tmp_path, saved)
        assert _kept_names(tmp_path) == sorted({first.folder.name, second.folder.name})
        # Both belong to a page that is now in place
        second.published()
        assert _kept_names(tmp_path) == []

    def test_a_folder_in_use_is_neither_shared_nor_deleted(self, tmp_path, saved, caplog):
        first = resume.open_kept(tmp_path, saved)
        assert resume.open_kept(tmp_path, saved) is None
        assert "Another build is using the finished work of this run" in caplog.text
        saved.write_text("another run", encoding="utf-8")
        resume.open_kept(tmp_path, saved).published()
        assert _kept_names(tmp_path) == [first.folder.name]

    def test_a_run_that_was_not_saved_keeps_nothing(self, tmp_path, caplog):
        assert resume.open_kept(tmp_path, tmp_path / "gone") is None
        assert [r.levelno for r in caplog.records] == [logging.WARNING]

    def test_a_job_s_folder_follows_its_inputs(self, tmp_path, saved):
        kept = resume.open_kept(tmp_path, saved)
        folder = kept.job("sell", [1, "a"])
        (folder / ".a.js.77.tmp").write_text("half", encoding="utf-8")
        (folder / "b.js").write_text("whole", encoding="utf-8")
        assert kept.job("sell", [1, "a"]) == folder
        assert [path.name for path in folder.iterdir()] == ["b.js"]
        assert len({folder, kept.job("sell", [2, "a"]), kept.job("close", [1, "a"])}) == 3


class TestRates:
    """The T-bill rates every kept result was worked out with."""

    def test_the_first_read_is_used_again(self, tmp_path, saved):
        kept = resume.open_kept(tmp_path, saved)
        assert kept.rates(lambda: "first") == "first"
        job = kept.job("sell", [1])
        kept.close()
        assert resume.open_kept(tmp_path, saved).rates(lambda: "second") == "first"
        assert job.exists()

    @pytest.mark.parametrize("damage", [lambda path: path.unlink(),
                                        lambda path: path.write_bytes(b"")])
    def test_work_whose_rates_are_lost_is_not_used(self, tmp_path, saved, damage):
        kept = resume.open_kept(tmp_path, saved)
        kept.rates(lambda: "first")
        job = kept.job("sell", [1])
        damage(kept.folder / "rates.pkl")
        assert kept.rates(lambda: "second") == "second"
        assert not job.exists()
