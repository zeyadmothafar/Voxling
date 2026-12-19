"""files.find, fast: the Windows Search index first, then the known folders, then the walk.

No test here reaches the real Windows Search index (``files.SEARCH_INDEX`` is a fake), except
``test_real_index_answers_for_a_temp_folder``, which runs only with VOXLING_TEST_REAL_INDEX=1 and only
searches a temporary folder it makes itself.
"""
from __future__ import annotations

import asyncio
import ctypes
import os
import sys
import time
from pathlib import Path

import pytest

from voxling.skills import files
from voxling.skills.base import REGISTRY, SkillContext
from voxling.win import search_index


@pytest.fixture
def home(tmp_path: Path) -> Path:
    for name in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos"):
        (tmp_path / name).mkdir()
    return tmp_path


@pytest.fixture
def ctx(home: Path) -> SkillContext:
    return SkillContext(settings=None, home=home)


class FakeIndex:
    """Stands in for Windows Search: answers with the paths it was given (or None: the index is down)."""

    def __init__(self, paths: list[Path] | None):
        self.paths = paths
        self.calls: list[dict] = []

    def __call__(self, root: str, **kw):
        self.calls.append({"root": root, **kw})
        return None if self.paths is None else [str(p) for p in self.paths]


def use_index(monkeypatch, paths: list[Path] | None) -> FakeIndex:
    fake = FakeIndex(paths)
    monkeypatch.setattr(files, "SEARCH_INDEX", fake)
    return fake


def run(args: dict, ctx: SkillContext):
    return asyncio.run(REGISTRY["files.find"].run(args, ctx))


def names(result) -> list[str]:
    return [Path(m["path"]).name for m in result.data["matches"]]


def touch(path: Path, text: str = "x", age_s: float = 0.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if age_s:
        t = time.time() - age_s
        os.utime(path, (t, t))
    return path


def make_hidden(path: Path) -> None:
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x2)


# --------------------------------------------------------------------------- the index answers


def test_index_hit_is_returned_and_the_walk_is_skipped(monkeypatch, ctx, home):
    old = touch(home / "Projects" / "2025" / "report old.docx", age_s=3 * 86400)
    new = touch(home / "Projects" / "2026" / "report.docx", age_s=3600)
    touch(home / "Projects" / "deep" / "x" / "y" / "report unindexed.docx")  # only the walk would find it
    fake = use_index(monkeypatch, [old, new])
    result = run({"name": "report"}, ctx)
    assert result.ok and result.data["source"] == "index"
    assert names(result) == ["report.docx", "report old.docx"]  # newest first
    assert result.data["complete"] and result.data["stopped"] == ""
    assert set(result.data["matches"][0]) == {"path", "kind", "modified", "size"}
    call = fake.calls[0]
    assert Path(call["root"]) == home.resolve() and call["name"] == "report" and call["extensions"] == []


def test_index_gets_the_extensions_and_the_limit_holds(monkeypatch, ctx, home):
    hits = [touch(home / "Work" / f"deck{i}.pptx", age_s=i * 60) for i in range(8)]
    fake = use_index(monkeypatch, hits)
    result = run({"extensions": [".PPTX", "ppt"], "limit": 3}, ctx)
    assert names(result) == ["deck0.pptx", "deck1.pptx", "deck2.pptx"]
    assert result.data["stopped"] == "limit" and result.data["count"] == 3
    assert fake.calls[0]["extensions"] == ["ppt", "pptx"] and fake.calls[0]["top"] >= 3


def test_index_hits_the_walk_would_refuse_are_dropped(monkeypatch, ctx, home):
    good = touch(home / "Projects" / "budget.txt")
    voxling_home = home / "VoxlingHome"
    monkeypatch.setenv("VOXLING_HOME", str(voxling_home))
    hidden_file = touch(home / "Projects" / "budget hidden.txt")
    make_hidden(hidden_file)
    hidden_folder = home / "Secret stuff"
    touch(hidden_folder / "budget.txt")
    make_hidden(hidden_folder)
    deleted = touch(home / "Projects" / "budget deleted.txt")
    deleted.unlink()
    refused = [
        home / ".ssh" / "budget.txt",  # a folder that holds keys (and a dot folder)
        home / "AppData" / "Roaming" / "Mozilla" / "Firefox" / "budget.txt",  # browser profile
        home / "AppData" / "Local" / "Other" / "budget.txt",  # another app's data
        home / "Documents" / "node_modules" / "budget.txt",  # a folder the walk skips
        voxling_home / "data" / "budget.txt",  # Voxling's own data
        home / ".config" / "budget.txt",  # dot folder: hidden
    ]
    for p in refused:
        touch(p)
    outside = touch(home.parent / f"{home.name}-elsewhere" / "budget.txt")  # not under the searched folder
    not_matching = touch(home / "Projects" / "notes.txt")  # the index matched loosely
    use_index(monkeypatch, [good, hidden_file, hidden_folder / "budget.txt", deleted, *refused, outside,
                            not_matching])
    result = run({"name": "budget"}, ctx)
    assert [Path(m["path"]) for m in result.data["matches"]] == [good]
    assert result.data["source"] == "index"


@pytest.mark.skipif(sys.platform != "win32", reason="hidden attribute")
def test_index_hits_hidden_files_come_back_only_when_asked(monkeypatch, ctx, home):
    hidden_file = touch(home / "Projects" / "plan.txt")
    make_hidden(hidden_file)
    use_index(monkeypatch, [hidden_file])
    assert run({"name": "plan"}, ctx).data["count"] == 0
    assert names(run({"name": "plan", "include_hidden": True}, ctx)) == ["plan.txt"]


def test_index_hits_follow_kind_extension_and_age_like_the_walk(monkeypatch, ctx, home):
    folder = home / "Projects" / "slides"
    folder.mkdir(parents=True)
    deck = touch(home / "Projects" / "slides.pptx")
    lock = touch(home / "Projects" / "~$slides.pptx", age_s=10)
    old = touch(home / "Projects" / "slides old.pptx", age_s=40 * 86400)
    use_index(monkeypatch, [folder, deck, lock, old])
    assert names(run({"name": "slides", "kind": "folder"}, ctx)) == ["slides"]
    assert names(run({"name": "slides", "kind": "file", "modified_within_days": 7}, ctx)) == \
        ["slides.pptx", "~$slides.pptx"]
    assert names(run({"extensions": ["pptx"], "modified_within_days": 7}, ctx)) == ["slides.pptx"]


def test_index_is_asked_about_the_named_folder_only(monkeypatch, ctx, home):
    inside = touch(home / "Documents" / "work" / "plan.txt")
    elsewhere = touch(home / "Desktop" / "plan.txt")
    fake = use_index(monkeypatch, [inside, elsewhere])
    result = run({"folder": "Documents", "name": "plan"}, ctx)
    assert [Path(m["path"]) for m in result.data["matches"]] == [inside]
    assert Path(fake.calls[0]["root"]) == (home / "Documents").resolve()


# --------------------------------------------------------------------------- the known folders


def test_a_file_saved_seconds_ago_is_found_beside_the_index_hits(monkeypatch, ctx, home):
    indexed = touch(home / "Projects" / "summary.docx", age_s=86400)
    just_saved = touch(home / "Documents" / "Voxling" / "summary 2.docx")  # not in the index yet
    on_desktop = touch(home / "Desktop" / "summary draft.docx", age_s=60)
    use_index(monkeypatch, [indexed])
    result = run({"name": "summary"}, ctx)
    assert names(result) == ["summary 2.docx", "summary draft.docx", "summary.docx"]
    assert result.data["source"] == "index"
    assert len({m["path"] for m in result.data["matches"]}) == 3  # each once


def test_known_folders_answer_when_the_index_finds_nothing(monkeypatch, ctx, home):
    touch(home / "Downloads" / "invoice.pdf")
    touch(home / "Projects" / "deep" / "invoice deep.pdf")  # left to the walk, which does not run
    use_index(monkeypatch, [])
    result = run({"name": "invoice"}, ctx)
    assert names(result) == ["invoice.pdf"] and result.data["source"] == "folders"


def test_known_folders_include_onedrive_and_the_save_folder(monkeypatch, ctx, home):
    touch(home / "OneDrive" / "Notes" / "trip.txt")
    save_folder = home / "Saved here"
    touch(save_folder / "trip plan.txt")
    from types import SimpleNamespace
    ctx.settings = SimpleNamespace(save_folder=str(save_folder), save_ask=False)
    monkeypatch.setenv("OneDrive", str(home / "OneDrive"))
    use_index(monkeypatch, [])
    result = run({"name": "trip"}, ctx)
    assert sorted(names(result)) == ["trip plan.txt", "trip.txt"] and result.data["source"] == "folders"


def test_known_folder_scan_keeps_the_safety_rules(monkeypatch, ctx, home):
    touch(home / "Documents" / ".ssh" / "key notes.txt")
    touch(home / "Documents" / "node_modules" / "key notes.txt")
    hidden = touch(home / "Desktop" / "key notes.txt")
    make_hidden(hidden)
    use_index(monkeypatch, [])
    result = run({"name": "key notes"}, ctx)
    assert result.data["count"] == 0


# --------------------------------------------------------------------------- the walk


def test_index_down_means_known_folders_first_then_the_whole_walk(monkeypatch, ctx, home):
    touch(home / "Documents" / "plan new.txt")
    touch(home / "Projects" / "a" / "b" / "plan deep.txt", age_s=86400)
    fake = use_index(monkeypatch, None)
    result = run({"name": "plan"}, ctx)
    assert names(result) == ["plan new.txt", "plan deep.txt"]
    assert result.data["source"] == "walk" and result.data["complete"] and fake.calls


def test_walk_runs_when_index_and_known_folders_find_nothing(monkeypatch, ctx, home):
    touch(home / "Projects" / "a" / "b" / "c" / "zebra.txt")
    use_index(monkeypatch, [])
    result = run({"name": "zebra"}, ctx)
    assert names(result) == ["zebra.txt"] and result.data["source"] == "walk"


def test_walk_runs_when_every_index_hit_is_refused(monkeypatch, ctx, home):
    secret = touch(home / ".ssh" / "zebra.txt")
    touch(home / "Projects" / "zebra.txt")
    use_index(monkeypatch, [secret])
    result = run({"name": "zebra"}, ctx)
    assert [Path(m["path"]) for m in result.data["matches"]] == [home / "Projects" / "zebra.txt"]
    assert result.data["source"] == "walk"


def test_a_full_page_of_mostly_refused_hits_still_walks(monkeypatch, ctx, home):
    """The index's newest rows can be all clutter the rules refuse (.git, node_modules, dot folders): with
    a full page and too few kept, the index cannot say what lies beyond, so the walk runs as well."""
    monkeypatch.setattr(files, "INDEX_ROWS_MAX", 4)
    clutter = [touch(home / "Code" / "node_modules" / f"lib{i}" / "readme.md") for i in range(3)]
    good = touch(home / "Code" / "readme.md", age_s=60)
    deep = touch(home / "Projects" / "a" / "b" / "readme old.md", age_s=86400)
    fake = use_index(monkeypatch, [*clutter, good])
    result = run({"name": "readme", "limit": 10}, ctx)
    assert fake.calls[0]["top"] == 4
    assert [Path(m["path"]) for m in result.data["matches"]] == [good, deep]
    assert result.data["source"] == "walk"
    fake.paths = [*clutter[:2], good]  # fewer rows than asked for: that is all the index knows
    assert [Path(m["path"]) for m in run({"name": "readme", "limit": 10}, ctx).data["matches"]] == [good]


def test_text_search_and_current_folder_never_ask_the_index(monkeypatch, ctx, home):
    touch(home / "Documents" / "notes.txt", "the budget is here")

    def no_index(*a, **kw):
        pytest.fail("the index was asked")

    monkeypatch.setattr(files, "SEARCH_INDEX", no_index)
    assert names(run({"folder": "Documents", "text": "budget"}, ctx)) == ["notes.txt"]
    assert names(run({"name": "notes", "text": "budget"}, ctx)) == ["notes.txt"]
    monkeypatch.setattr(SkillContext, "current_folder", lambda self: home / "Documents")
    found = asyncio.run(REGISTRY["files.find"].run({"scope": "current_folder", "name": "notes"}, ctx))
    assert names(found) == ["notes.txt"] and found.data["source"] == "walk"


def test_search_logs_stage_names_and_counts_only(monkeypatch, ctx, home, caplog):
    hit = touch(home / "Projects" / "secretname.txt")
    use_index(monkeypatch, [hit])
    caplog.set_level("INFO", logger="voxling.skills.files")
    run({"name": "secretname"}, ctx)
    lines = [r.getMessage() for r in caplog.records if r.name == "voxling.skills.files"]
    assert any("index" in line for line in lines)
    assert not any("secretname" in line or str(home) in line for line in lines)


# --------------------------------------------------------------------------- the fast checks equal the old ones


def test_fast_area_and_secret_checks_match_the_originals(monkeypatch, ctx, home):
    monkeypatch.setenv("VOXLING_HOME", str(home / "VoxlingHome"))
    drive = os.environ.get("SystemDrive", "C:")
    samples = [home, home / "Documents", home / "AppData", home / "AppData" / "Local" / "Temp" / "x",
               home / "AppData" / "Roaming", home / ".ssh", home / "a" / ".ssh" / "b",
               home / "AppData" / "Local" / "Google" / "Chrome" / "User Data",
               home / "x" / "google" / "chrome", home / "x" / "google" / "chrome" / "user data",
               home / "VoxlingHome" / "data", home / "VoxlingHome" / "settings.json.tmp",
               Path(drive + "\\"), Path(drive + "\\Windows\\System32"), Path(drive + "\\Users"),
               Path(drive + "\\Users\\someone else"), Path(drive + "\\stuff"), Path(drive + "\\stuff\\more"),
               Path(os.environ.get("ProgramData", drive + "\\ProgramData")) / "x"]
    rules = files._Areas(ctx)
    for p in samples:
        assert rules.of(str(p)) == files.area(p, ctx), p
    guard = files._SecretGuard()
    for p in samples:
        parent = p.parent
        if p == parent or files.in_secret_folder(parent):
            continue
        parts = tuple(x.lower() for x in parent.parts)
        assert guard.child(parts, str(parent), p.name) == files.in_secret_folder(p), p


# --------------------------------------------------------------------------- the SQL sent to Windows Search


def test_sql_for_names_and_extensions():
    sql = search_index.build_sql("C:\\Users\\O'Neil", name="report", extensions=[], since=None, top=50)
    assert "SCOPE='file:C:\\Users\\O''Neil'" in sql and "System.FileName LIKE '%report%'" in sql
    assert sql.startswith("SELECT TOP 50 System.ItemPathDisplay FROM SYSTEMINDEX")
    assert sql.endswith("ORDER BY System.DateModified DESC")
    assert "ItemType" not in sql  # a type condition makes the index take many seconds
    sql = search_index.build_sql("C:\\x", name="*.xls?", extensions=["xlsx", "csv"], since=None, top=9)
    assert "System.FileName LIKE '%.xls_'" in sql
    assert "(System.FileExtension = '.csv' OR System.FileExtension = '.xlsx')" in sql
    sql = search_index.build_sql("C:\\x", name="50%_off's", extensions=[], since=None, top=9)
    assert "LIKE '%50[%][_]off''s%'" in sql
    assert search_index.build_sql("C:\\x", name="[ab]*", extensions=[], since=None, top=9) is None
    assert search_index.build_sql("C:\\x", name="", extensions=[], since=None, top=9) is None
    assert search_index.build_sql("C:\\x", name="a'", extensions=["x'y"], since=None, top=9) is not None
    sql = search_index.build_sql("C:\\x", name="a", extensions=[], since=86400.0 * 400, top=9)
    assert "System.DateModified >= '1971-02-04 00:00:00'" in sql  # a day early: the local check decides


def test_query_is_none_when_the_index_cannot_answer(monkeypatch):
    def broken(sql, timeout):
        raise OSError("WSearch is stopped")

    monkeypatch.setattr(search_index, "_run", broken)
    assert search_index.query("C:\\x", name="a", extensions=[], since=None, top=5, timeout=1) is None

    def slow(sql, timeout):
        time.sleep(1.5)
        return ["C:\\x\\a.txt"]

    monkeypatch.setattr(search_index, "_run", slow)
    t = time.perf_counter()
    assert search_index.query("C:\\x", name="a", extensions=[], since=None, top=5, timeout=0.2) is None
    assert time.perf_counter() - t < 1.0
    # an earlier query still running: the next one does not queue behind it
    assert search_index.query("C:\\x", name="a", extensions=[], since=None, top=5, timeout=0.2) is None
    time.sleep(1.5)
    monkeypatch.setattr(search_index, "_run", lambda sql, timeout: ["C:\\x\\a.txt"])
    assert search_index.query("C:\\x", name="a", extensions=[], since=None, top=5, timeout=1) == ["C:\\x\\a.txt"]
    assert search_index.query("C:\\x", name="[a]", extensions=[], since=None, top=5, timeout=1) is None


# --------------------------------------------------------------------------- timing


def _old_walk(root: Path, ctx: SkillContext, pattern: str) -> int:
    """The walk as it was before this change (files.find, December 2026), for the timing test."""
    matches_name = lambda name: pattern in name.lower()  # noqa: E731
    root_area = files.area(root, ctx)
    stack = [root]
    found = 0
    while stack:
        folder = stack.pop()
        try:
            it = os.scandir(folder)
        except OSError:
            continue
        with it:
            subfolders = []
            for entry in it:
                files._clock()
                try:
                    st = entry.stat(follow_symlinks=False)
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if files._hidden(entry, st):
                    continue
                path = Path(entry.path)
                if is_dir:
                    if entry.name.lower() in files._SKIP_DIRS or files.in_secret_folder(path):
                        continue
                    if not root_area and files.area(path, ctx):
                        continue
                    subfolders.append(path)
                if not matches_name(entry.name):
                    continue
                found += 1
            stack.extend(reversed(sorted(subfolders, key=lambda p: p.name.lower())))
    return found


def _synthetic_tree(root: Path, folders: int = 250, per_folder: int = 40) -> int:
    count = 0
    for i in range(folders):
        sub = root / f"proj{i % 20}" / f"part{i}"
        sub.mkdir(parents=True, exist_ok=True)
        count += 1
        for j in range(per_folder):
            (sub / f"file{j}.txt").touch()
            count += 1
    return count


def test_the_walk_is_faster_than_before(monkeypatch, tmp_path):
    root = tmp_path / "tree"
    _synthetic_tree(root)
    ctx = SkillContext(settings=None, home=root)
    use_index(monkeypatch, [])
    args = {"folder": str(root), "name": "nothing-matches-this", "time_limit_s": 30}
    run(args, ctx)  # warm the disk cache for both

    def best(fn) -> float:
        times = []
        for _ in range(3):
            t = time.perf_counter()
            fn()
            times.append(time.perf_counter() - t)
        return min(times)

    before = best(lambda: _old_walk(root, ctx, "nothing-matches-this"))
    after = best(lambda: run(args, ctx))
    result = run(args, ctx)
    assert result.data["count"] == 0 and result.data["source"] == "walk" and result.data["complete"]
    print(f"walk over {result.data['scanned']} items: before {before:.3f} s, after {after:.3f} s")
    assert after < before * 0.7, (before, after)


# --------------------------------------------------------------------------- the real index (opt-in)


@pytest.mark.skipif(not os.environ.get("VOXLING_TEST_REAL_INDEX"),
                    reason="set VOXLING_TEST_REAL_INDEX=1 to ask the real index")
@pytest.mark.skipif(sys.platform != "win32", reason="Windows Search")
def test_real_index_answers_for_a_temp_folder(tmp_path):
    touch(tmp_path / "voxling-index-probe.txt")
    t = time.perf_counter()
    rows = search_index.query(str(tmp_path), name="voxling-index-probe", extensions=[], since=None, top=10,
                              timeout=1.0)
    took = time.perf_counter() - t
    assert took < 2.0
    assert rows is None or all(Path(r).is_relative_to(tmp_path) for r in rows)
