"""The Voxling started from the code says so: the installed one can have the same version number (23 Dec 2026)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from voxling.core import frozen

COMMIT = "fce93770123456789abcdef0123456789abcdef0"


def _git(tmp_path, head: str):
    git = tmp_path / ".git"
    git.mkdir()
    (git / "HEAD").write_text(head + "\n", encoding="utf-8")
    return git


def test_the_commit_is_read_from_the_checkout(tmp_path):
    git = _git(tmp_path, "ref: refs/heads/main")
    assert frozen._revision(git) == ""  # no such branch yet
    (git / "packed-refs").write_text(f"# pack-refs with: peeled\n{COMMIT} refs/heads/main\n", encoding="utf-8")
    assert frozen._revision(git) == "fce9377"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "refs" / "heads" / "main").write_text("a" * 40 + "\n", encoding="utf-8")  # newer than the packed one
    assert frozen._revision(git) == "aaaaaaa"
    (git / "HEAD").write_text(COMMIT, encoding="utf-8")  # no branch: a commit checked out by itself
    assert frozen._revision(git) == "fce9377"
    (git / "HEAD").write_text("<html>not a commit</html>", encoding="utf-8")
    assert frozen._revision(git) == "" and frozen._revision(tmp_path / "nothing") == ""


def test_the_commit_is_read_from_a_worktree(tmp_path):
    git = _git(tmp_path, "ref: refs/heads/main")
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "refs" / "heads" / "fix").write_text(COMMIT, encoding="utf-8")
    own = git / "worktrees" / "fix"
    own.mkdir(parents=True)
    (own / "HEAD").write_text("ref: refs/heads/fix\n", encoding="utf-8")
    (own / "commondir").write_text("../..\n", encoding="utf-8")
    (tmp_path / "copy").mkdir()
    (tmp_path / "copy" / ".git").write_text(f"gitdir: {own}\n", encoding="utf-8")
    assert frozen._revision(tmp_path / "copy" / ".git") == "fce9377"


@pytest.mark.parametrize("installed, commit, shown", [
    (True, "", "Version 0.6.11"),
    (False, "fce9377", "Version 0.6.11 · Test version (fce9377)"),
    (False, "", "Version 0.6.11 · Test version"),  # the code without git, such as a download of the repository
])
def test_settings_and_the_tray_say_which_voxling_runs(monkeypatch, installed, commit, shown):
    from voxling.ui import tray
    from voxling.ui import widgets as W

    monkeypatch.setattr(frozen, "is_frozen", lambda: installed)
    monkeypatch.setattr(frozen, "source_revision", lambda: commit)
    assert W.version_text("0.6.11") == shown
    icon = SimpleNamespace(_state_text=lambda: "Voxling: done.")
    tip = tray.Tray.tooltip(icon)
    assert tip == "Voxling: done." if installed else tip.endswith("\n" + W.test_version_text())
    icon._state_text = lambda: "x" * 120  # Windows cuts a longer tooltip: the state goes first
    assert tray.Tray.tooltip(icon) == "x" * 120
