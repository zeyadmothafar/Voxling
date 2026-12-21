"""The files skills. Every test works inside ``tmp_path`` (standing in for the user's
profile); the Recycle Bin, the opener and Explorer are fakes, except one test that
recycles a file it created inside ``tmp_path`` through the real SHFileOperationW."""
from __future__ import annotations

import asyncio
import os
import sys
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from voxling.skills import files
from voxling.skills.base import REGISTRY, SkillContext


# --------------------------------------------------------------------------- set-up


@pytest.fixture
def home(tmp_path: Path) -> Path:
    for name in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos"):
        (tmp_path / name).mkdir()
    return tmp_path


@pytest.fixture
def ctx(home: Path) -> SkillContext:
    return SkillContext(settings=None, home=home)


@pytest.fixture(autouse=True)
def fakes(monkeypatch, tmp_path):
    """No test may reach the real Recycle Bin, apps or Explorer by accident."""
    bin_dir = tmp_path / "_recycle_bin"
    calls: dict[str, list] = {"recycled": [], "opened": [], "revealed": [], "desktop_sorts": []}

    def fake_recycle(paths):
        bin_dir.mkdir(exist_ok=True)
        for p in paths:
            assert str(p).startswith(str(tmp_path)), "a test tried to recycle outside tmp_path"
            calls["recycled"].append(Path(p))
            dest = bin_dir / f"{len(calls['recycled'])}-{Path(p).name}"
            os.replace(p, dest)

    def fake_open(path):
        calls["opened"].append(Path(path))
        return True, "Opened"

    def fake_reveal(path):
        calls["revealed"].append(Path(path))

    monkeypatch.setattr(files, "RECYCLER", fake_recycle)
    monkeypatch.setattr(files, "OPENER", fake_open)
    def fake_sort_desktop(by, descending):
        calls["desktop_sorts"].append((by, descending))
        return {"items": 12, "sort": [{"by": by, "descending": descending}], "auto_arrange": False,
                "align_to_grid": True, "icons_shown": True, "by": by, "descending": descending,
                "arranged": True, "already_in_order": False, "moved": 9, "compared": 11, "method": "sort"}

    monkeypatch.setattr(files, "REVEALER", fake_reveal)
    monkeypatch.setattr(files, "DESKTOP_SORTER", fake_sort_desktop)
    return calls


def run(name: str, args: dict, ctx: SkillContext):
    return asyncio.run(REGISTRY[name].run(args, ctx))


def risk(name: str, args: dict, ctx: SkillContext):
    return REGISTRY[name].risk(args, ctx)


SYSTEM_DRIVE = os.environ.get("SystemDrive", "C:")
WINDOWS = os.environ.get("SystemRoot", SYSTEM_DRIVE + "\\Windows")
PROGRAM_FILES = os.environ.get("ProgramFiles", SYSTEM_DRIVE + "\\Program Files")
PROGRAM_DATA = os.environ.get("ProgramData", SYSTEM_DRIVE + "\\ProgramData")
OTHER_USER = str(files._users_root() / "SomeoneElse" / "Documents")


# --------------------------------------------------------------------------- registry and schemas


NAMES = {"files.list", "files.find", "files.read", "files.write", "files.append", "files.create_folder", "files.copy",
         "files.move", "files.rename", "files.delete", "files.zip", "files.unzip", "files.open", "files.reveal",
         "files.properties", "files.sort_desktop"}


def test_every_files_skill_is_registered_with_a_clear_contract():
    assert NAMES <= set(REGISTRY)
    for name in NAMES:
        skill = REGISTRY[name]
        assert skill.group == "files"
        assert 20 <= len(skill.summary) <= 200 and "\n" not in skill.summary
        schema = skill.params
        assert schema["type"] == "object" and schema["additionalProperties"] is False
        assert set(schema["required"]) <= set(schema["properties"])
        assert skill.describe({"path": "x", "paths": ["a"], "to_folder": "b", "new_name": "c", "text": "t",
                               "name": "n"}).endswith(".")


# --------------------------------------------------------------------------- areas


def test_areas(ctx, home):
    area = lambda p: files.area(Path(p), ctx)  # noqa: E731
    assert area(home / "Documents" / "a.txt") == ""
    assert area(home) == ""
    assert area(home / "AppData" / "Roaming" / "Spotify" / "prefs") == "appdata"
    assert area(home / "AppData" / "Local" / "Google" / "Chrome") == "appdata"
    # Voxling's own folders are other apps' data too (and resolve_path refuses the real ones outright)
    assert area(home / "AppData" / "Roaming" / "Voxling" / "settings.json") == "appdata"
    assert area(home / "AppData" / "Local" / "Temp" / "x.txt") == ""
    assert area(WINDOWS + "\\System32\\drivers") == "system"
    assert area(PROGRAM_FILES + "\\App\\app.exe") == "system"
    assert area(PROGRAM_DATA + "\\Thing") == "system"
    assert area(SYSTEM_DRIVE + "\\") == "root"
    assert area("D:\\") == "root"
    assert area(OTHER_USER) == "user"
    assert area(str(files._users_root())) == "user"
    assert area("D:\\Projects\\notes.txt") == ""
    assert area("D:\\notes.txt") == "root"  # straight into the top of a drive
    # With a stand-in home, the owner's real profile counts as someone else's.
    real = os.environ.get("USERPROFILE")
    if real:
        assert area(Path(real) / "Documents") == "user"


def test_secret_files_are_recognised():
    for name in ("vault.kdbx", "server.pem", "id_rsa", "id_ed25519", ".env", ".env.local", "prod.env", "cert.pfx",
                 "Login Data", "logins.json", "wallet.dat", ".git-credentials"):
        assert files.is_secret_file(Path("C:/x") / name), name
    assert files.is_secret_file(Path("C:/u/.ssh/config"))
    assert files.is_secret_file(Path("C:/u/AppData/Local/Google/Chrome/User Data/Default/History"))
    assert files.is_secret_file(Path("C:/u/AppData/Roaming/Microsoft/Credentials/ABC"))
    assert files.is_secret_file(Path("C:/u/AppData/Roaming/Mozilla/Firefox/Profiles/x/places.sqlite"))
    for name in ("id_rsa.pub", "notes.txt", "environment.md", "keys.txt", "report.docx"):
        assert not files.is_secret_file(Path("C:/x") / name), name


# --------------------------------------------------------------------------- risk levels


@pytest.mark.parametrize("target", [WINDOWS + "\\x.txt", PROGRAM_FILES + "\\App\\x.txt", PROGRAM_DATA + "\\x.txt",
                                    SYSTEM_DRIVE + "\\x.txt", OTHER_USER + "\\x.txt", "~/AppData/Roaming/App/x.txt"])
def test_writes_into_protected_areas_are_denied(ctx, target):
    for name, args in (
        ("files.write", {"path": target, "text": "x"}),
        ("files.append", {"path": target, "text": "x"}),
        ("files.create_folder", {"path": target}),
        ("files.delete", {"paths": [target]}),
        ("files.rename", {"path": target, "new_name": "y.txt"}),
        ("files.move", {"paths": [target], "to_folder": "Documents"}),
        ("files.move", {"paths": ["Documents\\a.txt"], "to_folder": str(Path(target).parent)}),
        ("files.copy", {"paths": ["Documents\\a.txt"], "to_folder": str(Path(target).parent)}),
        ("files.zip", {"paths": ["Documents\\a.txt"], "to": target + ".zip"}),
        ("files.unzip", {"path": "Documents\\a.zip", "to_folder": str(Path(target).parent)}),
    ):
        verdict = risk(name, args, ctx)
        assert verdict.level == "deny", (name, args, verdict)
        assert verdict.kind == "system" and verdict.reason


@pytest.mark.parametrize("target", [WINDOWS, PROGRAM_FILES, PROGRAM_DATA, SYSTEM_DRIVE + "\\", OTHER_USER,
                                    "~/AppData/Roaming"])
def test_listing_protected_areas_asks_first(ctx, target):
    for name, args in (("files.list", {"path": target}), ("files.find", {"folder": target, "name": "*.txt"})):
        verdict = risk(name, args, ctx)
        # "privacy": turning off "Ask before risky actions" never skips looking through protected areas
        assert (verdict.level, verdict.kind) == ("confirm", "privacy"), (name, target)
    assert risk("files.read", {"path": target + "\\a.txt"}, ctx).level == "confirm"
    assert risk("files.copy", {"paths": [target + "\\a.txt"], "to_folder": "Documents"}, ctx).level == "confirm"


def test_ordinary_reads_are_safe(ctx):
    assert risk("files.list", {"path": "Documents"}, ctx).level == "safe"
    assert risk("files.find", {"name": "*.txt"}, ctx).level == "safe"
    assert risk("files.read", {"path": "Documents\\notes.txt"}, ctx).level == "safe"
    assert risk("files.properties", {"path": "Documents"}, ctx).level == "safe"
    assert risk("files.reveal", {"path": "Documents\\a.txt"}, ctx).level == "safe"


def test_reading_key_and_password_stores_is_denied(ctx):
    for path in ("Documents\\vault.kdbx", "~/.ssh/id_rsa", "Documents\\project\\.env", "Documents\\key.pem",
                 "~/AppData/Local/Google/Chrome/User Data/Default/Login Data"):
        verdict = risk("files.read", {"path": path}, ctx)
        assert (verdict.level, verdict.kind) == ("deny", "privacy"), path
    assert risk("files.write", {"path": "~/.ssh/authorized_keys", "text": "x"}, ctx).level == "deny"
    assert risk("files.rename", {"path": "Documents\\a.txt", "new_name": ".env"}, ctx).level == "deny"
    verdict = risk("files.copy", {"paths": ["Documents\\vault.kdbx"], "to_folder": "Desktop"}, ctx)
    assert (verdict.level, verdict.kind) == ("confirm", "privacy")
    verdict = risk("files.zip", {"paths": ["~/.ssh"]}, ctx)
    assert (verdict.level, verdict.kind) == ("confirm", "privacy")


def test_secret_file_is_refused_even_when_run_directly(ctx, home):
    (home / "Documents" / ".env").write_text("API_KEY=hunter2")
    result = run("files.read", {"path": "Documents\\.env"}, ctx)
    assert not result.ok and "password" in result.error and "hunter2" not in result.summary
    assert "text" not in result.data


def test_overwriting_and_runnable_types_ask_first(ctx, home):
    (home / "Documents" / "a.txt").write_text("old")
    assert risk("files.write", {"path": "Documents\\a.txt", "text": "x"}, ctx).level == "safe"  # run refuses
    verdict = risk("files.write", {"path": "Documents\\a.txt", "text": "x", "overwrite": True}, ctx)
    assert (verdict.level, verdict.kind) == ("confirm", "files")
    # "command": creating a script is like running a command, so it always asks
    verdict = risk("files.write", {"path": "Desktop\\run.bat", "text": "echo"}, ctx)
    assert (verdict.level, verdict.kind) == ("confirm", "command")
    verdict = risk("files.rename", {"path": "Documents\\a.txt", "new_name": "a.ps1"}, ctx)
    assert (verdict.level, verdict.kind) == ("confirm", "command")
    (home / "Desktop" / "a.txt").write_text("other")
    verdict = risk("files.copy", {"paths": ["Documents\\a.txt"], "to_folder": "Desktop", "overwrite": True}, ctx)
    assert (verdict.level, verdict.kind) == ("confirm", "files")
    assert risk("files.copy", {"paths": ["Documents\\a.txt"], "to_folder": "Downloads", "overwrite": True},
                ctx).level == "safe"


def test_opening_program_files_asks_first(ctx, home):
    for name in ("setup.exe", "script.ps1", "install.msi", "macro.vbs", "x.lnk", "a.reg", "b.hta", "c.cmd"):
        verdict = risk("files.open", {"path": f"Downloads\\{name}"}, ctx)
        assert (verdict.level, verdict.kind) == ("confirm", "command"), name
    assert risk("files.open", {"path": "Documents\\report.pdf"}, ctx).level == "safe"
    assert risk("files.open", {"path": "Documents"}, ctx).level == "safe"


def test_delete_always_asks_with_the_count(ctx, home):
    (home / "Documents" / "a.txt").write_text("a")
    verdict = risk("files.delete", {"paths": ["Documents\\a.txt"]}, ctx)
    assert (verdict.level, verdict.kind) == ("confirm", "delete")
    assert '"a.txt"' in verdict.reason and "Recycle Bin" in verdict.reason
    folder = home / "Documents" / "many"
    folder.mkdir()
    for i in range(60):
        (folder / f"{i}.txt").write_text("x")
    verdict = risk("files.delete", {"paths": ["Documents\\many", "Documents\\a.txt"]}, ctx)
    assert verdict.level == "confirm" and "62" in verdict.reason and "2 items" in verdict.reason


def test_moving_many_items_asks_with_the_count(ctx, home):
    folder = home / "Documents" / "many"
    folder.mkdir()
    for i in range(10):
        (folder / f"{i}.txt").write_text("x")
    assert risk("files.move", {"paths": ["Documents\\many"], "to_folder": "Desktop"}, ctx).level == "safe"
    for i in range(10, 60):
        (folder / f"{i}.txt").write_text("x")
    verdict = risk("files.move", {"paths": ["Documents\\many"], "to_folder": "Desktop"}, ctx)
    assert (verdict.level, verdict.kind) == ("confirm", "files") and "61" in verdict.reason


def test_count_items_stops_at_its_cap(tmp_path):
    for i in range(30):
        (tmp_path / f"{i}.txt").write_text("x")
    n, capped = files.count_items([tmp_path], cap=10)
    assert capped and n >= 10
    assert files.count_items([tmp_path]) == (31, False)


def test_profile_and_known_folders_themselves_cannot_be_removed(ctx):
    for target in ("~", "Documents", "Desktop", "Downloads"):
        assert risk("files.delete", {"paths": [target]}, ctx).level == "deny", target
        assert risk("files.move", {"paths": [target], "to_folder": "Videos"}, ctx).level == "deny", target
        assert risk("files.rename", {"path": target, "new_name": "x"}, ctx).level == "deny", target


def test_a_bad_path_is_a_refusal_not_a_crash(ctx):
    verdict = risk("files.delete", {"paths": []}, ctx)
    assert verdict.level == "deny" and verdict.reason


# --------------------------------------------------------------------------- list, find, read, properties


def test_list_sorts_limits_and_hides(ctx, home):
    docs = home / "Documents"
    (docs / "b.txt").write_text("12345")
    (docs / "a.txt").write_text("1")
    (docs / "sub").mkdir()
    (docs / ".hidden").write_text("x")
    old = time.time() - 3600
    os.utime(docs / "a.txt", (old, old))
    result = run("files.list", {"path": "Documents"}, ctx)
    assert result.ok and result.data["total"] == 3 and result.data["hidden"] == 1
    assert [i["name"] for i in result.data["items"]] == ["sub", "a.txt", "b.txt"]
    assert result.data["items"][2]["size"] == 5 and result.data["items"][0]["kind"] == "folder"
    by_size = run("files.list", {"path": "Documents", "sort": "size"}, ctx)
    assert [i["name"] for i in by_size.data["items"]][:2] == ["b.txt", "a.txt"]
    newest = run("files.list", {"path": "Documents", "sort": "modified", "limit": 1}, ctx)
    assert newest.data["shown"] == 1 and newest.data["items"][0]["name"] != "a.txt"
    assert "showing 1" in newest.summary
    with_hidden = run("files.list", {"path": "Documents", "include_hidden": True}, ctx)
    assert with_hidden.data["total"] == 4


def test_list_errors_are_plain(ctx, home):
    (home / "Documents" / "a.txt").write_text("1")
    missing = run("files.list", {"path": "Documents\\nope"}, ctx)
    assert not missing.ok and missing.error.startswith("Could not find the folder")
    a_file = run("files.list", {"path": "Documents\\a.txt"}, ctx)
    assert not a_file.ok and "is a file" in a_file.error


def _tree(home: Path) -> None:
    docs = home / "Documents"
    (docs / "work").mkdir()
    (docs / "work" / "Invoice-2026.pdf").write_bytes(b"%PDF-1.7 binary")
    (docs / "work" / "notes.txt").write_text("Meeting about the BUDGET tomorrow")
    (docs / "work" / "todo.md").write_text("buy milk")
    (docs / "invoice old.txt").write_text("nothing")
    (docs / "node_modules").mkdir()
    (docs / "node_modules" / "invoice.js").write_text("budget")
    appdata = home / "AppData" / "Roaming" / "App"
    appdata.mkdir(parents=True)
    (appdata / "invoice.txt").write_text("budget")
    (home / ".ssh").mkdir()
    (home / ".ssh" / "invoice").write_text("budget")


def test_find_by_name_and_text(ctx, home):
    _tree(home)
    by_name = run("files.find", {"folder": "~", "name": "invoice"}, ctx)
    found = sorted(Path(m["path"]).name for m in by_name.data["matches"])
    assert found == ["Invoice-2026.pdf", "invoice old.txt"]  # AppData, .ssh and node_modules are skipped
    pattern = run("files.find", {"folder": "Documents", "name": "*.md"}, ctx)
    assert [Path(m["path"]).name for m in pattern.data["matches"]] == ["todo.md"]
    by_text = run("files.find", {"folder": "Documents", "text": "budget"}, ctx)
    assert [Path(m["path"]).name for m in by_text.data["matches"]] == ["notes.txt"]
    both = run("files.find", {"folder": "Documents", "name": "*.txt", "text": "milk"}, ctx)
    assert both.data["count"] == 0 and both.ok
    folders = run("files.find", {"folder": "Documents", "name": "work", "kind": "folder"}, ctx)
    assert [m["kind"] for m in folders.data["matches"]] == ["folder"]


def test_find_limits(ctx, home, monkeypatch):
    for i in range(30):
        (home / "Documents" / f"f{i}.txt").write_text("x")
    limited = run("files.find", {"folder": "Documents", "name": "*.txt", "limit": 5}, ctx)
    assert limited.data["count"] == 5 and limited.data["stopped"] == "limit" and "limit of 5" in limited.summary
    monkeypatch.setattr(files, "FIND_SCAN_MAX", 10)
    capped = run("files.find", {"folder": "Documents", "name": "*.txt"}, ctx)
    assert capped.data["stopped"] == "scan" and not capped.data["complete"]
    clock = iter([0.0] + [1000.0] * 1000)
    monkeypatch.setattr(files, "FIND_SCAN_MAX", 200_000)
    monkeypatch.setattr(files, "_clock", lambda: next(clock))
    timed = run("files.find", {"folder": "Documents", "name": "*.txt", "time_limit_s": 1}, ctx)
    assert timed.data["stopped"] == "time" and "there may be more" in timed.summary


def test_find_needs_something_to_look_for(ctx):
    result = run("files.find", {"folder": "Documents"}, ctx)
    assert not result.ok and result.error == "Give a name pattern, file extensions or text to look for."


def test_deck_foreground_selects_matching_window_only(monkeypatch):
    from voxling.core.types import WindowInfo
    from voxling.skills import apps

    other = WindowInfo(1, app="POWERPNT", title="Review extras.pptx - PowerPoint")
    wrong_app = WindowInfo(2, app="notepad", title="Review.pptx - Notepad")
    deck = WindowInfo(3, app="POWERPNT", title="Review.pptx - PowerPoint")
    windows = [other, wrong_app]
    front = [other]

    def activate(hwnd):
        assert hwnd == deck.hwnd
        front.append(deck)
        return True

    monkeypatch.setattr(apps, "backend", lambda: SimpleNamespace(
        foreground=lambda: front[-1], windows=lambda: windows, activate=activate))
    assert not files._deck_in_front(Path("Review.pptx"), timeout=0)
    windows.append(deck)
    assert files._deck_in_front(Path("Review.pptx"), timeout=0)
    assert files._deck_in_front(Path("Review.pptx"), timeout=0)
    assert front == [other, deck]


def test_current_folder_find_returns_the_only_deck_without_searching_other_locations(home, monkeypatch, fakes):
    from voxling.skills.runner import SkillRunner

    work = home / "Projects" / "Q3"
    (work / "Archive").mkdir(parents=True)
    deck = work / "Q3 review.PPTX"
    for file in (deck, work / "notes.txt", work / "~$Q3 review.PPTX", work / "Archive" / "Old.pptx",
                 home / "Downloads" / "Other.pptx"):
        file.touch()
    locations = iter([work])  # exactly one lookup before the risk check and execution
    monkeypatch.setattr(files, "_deck_in_front", lambda path: True)
    monkeypatch.setattr(SkillContext, "current_folder", lambda self: next(locations))
    runner = SkillRunner(SimpleNamespace(), home=home, registry=REGISTRY)
    args = {"scope": "current_folder", "extensions": [".PPTX", "ppt", "odp"]}
    found = asyncio.run(runner.call("files.find", args, mode="background"))
    assert found["ok"] and found["data"]["complete"] and found["data"]["count"] == 1
    path = found["data"]["matches"][0]["path"]
    assert Path(path) == deck
    opened = asyncio.run(runner.call("files.open", {"path": path}, mode="background"))
    assert opened["ok"] and fakes["opened"] == [deck]


def test_current_folder_find_leaves_ambiguous_and_capped_matches_to_the_caller(home, monkeypatch, fakes):
    from voxling.skills.runner import SkillRunner

    work = home / "Documents"
    for name in ("Review.pptx", "Planning.ppt"):
        (work / name).touch()
    monkeypatch.setattr(SkillContext, "current_folder", lambda self: work)
    runner = SkillRunner(SimpleNamespace(), home=home, registry=REGISTRY)
    args = {"scope": "current_folder", "extensions": ["pptx", "ppt"]}
    found = asyncio.run(runner.call("files.find", args, mode="background"))["data"]
    assert found["complete"] and found["count"] == 2
    limited = asyncio.run(runner.call("files.find", {**args, "limit": 1}, mode="background"))["data"]
    assert not limited["complete"] and limited["count"] == 1 and limited["stopped"] == "limit"
    assert fakes["opened"] == []


def test_current_folder_find_requires_a_foreground_folder_and_rejects_conflicting_path(home):
    from voxling.skills.runner import SkillRunner

    (home / "Documents" / "other.pptx").touch()
    runner = SkillRunner(SimpleNamespace(), home=home, registry=REGISTRY)
    args = {"scope": "current_folder", "extensions": ["pptx"]}
    missing = asyncio.run(runner.call("files.find", args, mode="background"))
    assert not missing["ok"] and "bring it to the front" in missing["summary"]
    conflict = asyncio.run(runner.call("files.find", {**args, "folder": "Documents"}, mode="background"))
    assert not conflict["ok"] and "or give a folder path" in conflict["summary"]


def test_read_text_and_limits(ctx, home):
    docs = home / "Documents"
    (docs / "notes.txt").write_text("hello\nworld\n", encoding="utf-8")
    result = run("files.read", {"path": "Documents\\notes.txt"}, ctx)
    assert result.ok and result.data["text"] == "hello\nworld\n" and not result.data["truncated"]
    assert "hello" not in result.summary  # contents go to data only
    (docs / "big.log").write_text("x" * 50_000)
    big = run("files.read", {"path": "Documents\\big.log"}, ctx)
    assert big.ok and big.data["truncated"] and len(big.data["text"]) == files.READ_MAX_BYTES
    small = run("files.read", {"path": "Documents\\big.log", "max_chars": 100}, ctx)
    assert len(small.data["text"]) == 100
    (docs / "u16.txt").write_bytes("\ufeffسلام".encode("utf-16-le"))
    assert run("files.read", {"path": "Documents\\u16.txt"}, ctx).data["text"] == "سلام"


def test_read_refuses_binary_and_documents(ctx, home):
    docs = home / "Documents"
    (docs / "blob.txt").write_bytes(b"\x00\x01\x02binary" * 10)
    (docs / "report.docx").write_bytes(b"PK\x03\x04")
    (docs / "old.doc").write_bytes(b"\xd0\xcf\x11\xe0")
    (docs / "folder").mkdir()
    blob = run("files.read", {"path": "Documents\\blob.txt"}, ctx)
    assert not blob.ok and "not a text file" in blob.error
    # a .docx goes to the Word reader (tests/test_word_rewrite.py); a damaged one says so
    docx = run("files.read", {"path": "Documents\\report.docx"}, ctx)
    assert not docx.ok and "could not be read" in docx.error
    doc = run("files.read", {"path": "Documents\\old.doc"}, ctx)
    assert not doc.ok and "DOC" in doc.error
    assert "is a folder" in run("files.read", {"path": "Documents\\folder"}, ctx).error
    assert run("files.read", {"path": "Documents\\missing.txt"}, ctx).error.startswith("Could not find")


def test_properties(ctx, home):
    docs = home / "Documents"
    (docs / "a.txt").write_text("12345")
    (docs / "sub").mkdir()
    (docs / "sub" / "b.bin").write_bytes(b"x" * 100)
    file_props = run("files.properties", {"path": "Documents\\a.txt"}, ctx)
    assert file_props.ok and file_props.data["size"] == 5 and file_props.data["type"] == "txt"
    assert file_props.data["kind"] == "file" and "created" in file_props.data and not file_props.data["runnable"]
    folder = run("files.properties", {"path": "Documents"}, ctx)
    assert folder.data["kind"] == "folder" and folder.data["size"] == 105
    assert folder.data["files"] == 2 and folder.data["folders"] == 1 and folder.data["complete"]
    assert not run("files.properties", {"path": "Documents\\nope"}, ctx).ok


# --------------------------------------------------------------------------- write, append, folders


def test_write_creates_and_protects_existing_files(ctx, home, fakes):
    result = run("files.write", {"path": "Documents\\new\\note.txt", "text": "line 1\nline 2"}, ctx)
    path = home / "Documents" / "new" / "note.txt"
    assert result.ok and path.read_text(encoding="utf-8") == "line 1\nline 2" and result.data["chars"] == 13
    again = run("files.write", {"path": "Documents\\new\\note.txt", "text": "other"}, ctx)
    assert not again.ok and "already exists" in again.error and path.read_text() == "line 1\nline 2"
    over = run("files.write", {"path": "Documents\\new\\note.txt", "text": "other", "overwrite": True}, ctx)
    assert over.ok and over.data["replaced"] and path.read_text() == "other"
    assert fakes["recycled"] == [path]  # the old version went to the Recycle Bin, not away for good


def test_write_refuses_protected_places_even_when_run_directly(ctx, home):
    result = run("files.write", {"path": "~/AppData/Roaming/App/x.txt", "text": "x"}, ctx)
    assert not result.ok and "AppData" in result.error
    assert not (home / "AppData").exists()


def test_append(ctx, home):
    path = home / "Documents" / "log.txt"
    first = run("files.append", {"path": "Documents\\log.txt", "text": "one"}, ctx)
    assert first.ok and first.data["created"] and path.read_text() == "one"
    run("files.append", {"path": "Documents\\log.txt", "text": "two"}, ctx)
    run("files.append", {"path": "Documents\\log.txt", "text": "-three", "new_line": False}, ctx)
    assert path.read_bytes() == b"one\r\ntwo-three"
    u16 = home / "Documents" / "u16.txt"
    u16.write_bytes("\ufeffabc\n".encode("utf-16-le"))
    run("files.append", {"path": "Documents\\u16.txt", "text": "déf"}, ctx)
    assert u16.read_bytes().decode("utf-16") == "abc\ndéf"
    (home / "Documents" / "blob.dat").write_bytes(b"\x00" * 10)
    assert not run("files.append", {"path": "Documents\\blob.dat", "text": "x"}, ctx).ok


def test_create_folder(ctx, home):
    result = run("files.create_folder", {"path": "Documents\\a\\b"}, ctx)
    assert result.ok and result.data["created"] and (home / "Documents" / "a" / "b").is_dir()
    again = run("files.create_folder", {"path": "Documents\\a\\b"}, ctx)
    assert again.ok and not again.data["created"]
    (home / "Documents" / "f.txt").write_text("x")
    assert "already a file" in run("files.create_folder", {"path": "Documents\\f.txt"}, ctx).error


# --------------------------------------------------------------------------- copy, move, rename, delete


def test_copy_files_and_folders(ctx, home, fakes):
    docs = home / "Documents"
    (docs / "a.txt").write_text("a")
    (docs / "proj").mkdir()
    (docs / "proj" / "x.txt").write_text("x")
    (docs / "proj" / "sub").mkdir()
    (docs / "proj" / "sub" / "y.txt").write_text("y")
    result = run("files.copy", {"paths": ["Documents\\a.txt", "Documents\\proj"], "to_folder": "Desktop\\backup"}, ctx)
    backup = home / "Desktop" / "backup"
    assert result.ok and result.data["items"] == 2 and result.data["files"] == 3
    assert (backup / "a.txt").read_text() == "a" and (backup / "proj" / "sub" / "y.txt").read_text() == "y"
    assert (docs / "a.txt").exists()
    clash = run("files.copy", {"paths": ["Documents\\a.txt"], "to_folder": "Desktop\\backup"}, ctx)
    assert not clash.ok and "already in" in clash.error
    (docs / "a.txt").write_text("new")
    over = run("files.copy", {"paths": ["Documents\\a.txt"], "to_folder": "Desktop\\backup", "overwrite": True}, ctx)
    assert over.ok and (backup / "a.txt").read_text() == "new" and fakes["recycled"] == [backup / "a.txt"]
    inside = run("files.copy", {"paths": ["Documents\\proj"], "to_folder": "Documents\\proj\\sub"}, ctx)
    assert not inside.ok and "inside itself" in inside.error
    missing = run("files.copy", {"paths": ["Documents\\nope.txt"], "to_folder": "Desktop"}, ctx)
    assert not missing.ok and missing.error.startswith("Could not find")


def test_move(ctx, home):
    docs = home / "Documents"
    (docs / "a.txt").write_text("a")
    (docs / "dir").mkdir()
    (docs / "dir" / "b.txt").write_text("b")
    result = run("files.move", {"paths": ["Documents\\a.txt", "Documents\\dir"], "to_folder": "Desktop"}, ctx)
    assert result.ok and result.data["items"] == 2
    assert (home / "Desktop" / "a.txt").exists() and (home / "Desktop" / "dir" / "b.txt").exists()
    assert not (docs / "a.txt").exists() and not (docs / "dir").exists()
    same = run("files.move", {"paths": ["Desktop\\a.txt"], "to_folder": "Desktop"}, ctx)
    assert not same.ok and "already in that folder" in same.error


def test_rename(ctx, home):
    docs = home / "Documents"
    (docs / "a.txt").write_text("a")
    (docs / "taken.txt").write_text("t")
    result = run("files.rename", {"path": "Documents\\a.txt", "new_name": "Budget 2026.txt"}, ctx)
    assert result.ok and (docs / "Budget 2026.txt").exists() and not (docs / "a.txt").exists()
    taken = run("files.rename", {"path": "Documents\\Budget 2026.txt", "new_name": "taken.txt"}, ctx)
    assert not taken.ok and "already exists" in taken.error and (docs / "taken.txt").read_text() == "t"
    for bad in ("a/b.txt", "x:y", "what?.txt", "CON", "trailing.", ".."):
        out = run("files.rename", {"path": "Documents\\taken.txt", "new_name": bad}, ctx)
        assert not out.ok and out.error, bad
    case = run("files.rename", {"path": "Documents\\taken.txt", "new_name": "Taken.txt"}, ctx)
    assert case.ok and "Taken.txt" in os.listdir(docs)


def test_delete_goes_to_the_recycle_bin(ctx, home, fakes):
    docs = home / "Documents"
    (docs / "a.txt").write_text("a")
    (docs / "dir").mkdir()
    (docs / "dir" / "b.txt").write_text("b")
    result = run("files.delete", {"paths": ["Documents\\a.txt", "Documents\\dir"]}, ctx)
    assert result.ok and result.data["items"] == 2 and result.data["total"] == 3
    assert fakes["recycled"] == [docs / "a.txt", docs / "dir"]
    assert not (docs / "a.txt").exists() and "Recycle Bin" in result.summary
    missing = run("files.delete", {"paths": ["Documents\\a.txt"]}, ctx)
    assert not missing.ok and missing.error.startswith("Could not find")


def test_delete_reports_items_the_recycle_bin_left(ctx, home, monkeypatch):
    (home / "Documents" / "a.txt").write_text("a")
    monkeypatch.setattr(files, "RECYCLER", lambda paths: None)  # Windows "succeeded" but nothing moved
    result = run("files.delete", {"paths": ["Documents\\a.txt"]}, ctx)
    assert not result.ok and "could not be moved" in result.error


def test_delete_refuses_protected_places_even_when_run_directly(ctx, fakes):
    result = run("files.delete", {"paths": [WINDOWS + "\\notepad.exe"]}, ctx)
    assert not result.ok and "Windows or program folder" in result.error and fakes["recycled"] == []
    result = run("files.delete", {"paths": ["Documents"]}, ctx)
    assert not result.ok and fakes["recycled"] == []


def test_recycler_errors_are_plain(ctx, home, monkeypatch):
    (home / "Documents" / "a.txt").write_text("a")

    def broken(paths):
        raise files.Refused("Windows could not move the items to the Recycle Bin (error 0x78).")

    monkeypatch.setattr(files, "RECYCLER", broken)
    result = run("files.delete", {"paths": ["Documents\\a.txt"]}, ctx)
    assert not result.ok and result.error.startswith("Windows could not move")


@pytest.mark.skipif(sys.platform != "win32", reason="the Recycle Bin is Windows only")
@pytest.mark.skipif(not os.environ.get("VOXLING_REAL_RECYCLE"),
                    reason="puts a test file in the real Recycle Bin; set VOXLING_REAL_RECYCLE=1 to run it")
def test_real_recycle_bin_on_a_file_inside_tmp_path(tmp_path):
    target = tmp_path / "voxling-test-recycle-me.txt"
    target.write_text("a test file Voxling's tests put in the Recycle Bin")
    files.recycle_windows([target.resolve()])
    assert not target.exists()


def test_real_recycler_refuses_network_paths():
    if sys.platform != "win32":
        pytest.skip("Windows only")
    with pytest.raises(files.Refused):
        files.recycle_windows([Path(r"\\server\share\file.txt")])


# --------------------------------------------------------------------------- zip and unzip


def test_zip_and_unzip_round_trip(ctx, home):
    docs = home / "Documents"
    (docs / "proj").mkdir()
    (docs / "proj" / "a.txt").write_text("a")
    (docs / "proj" / "sub").mkdir()
    (docs / "proj" / "sub" / "b.txt").write_text("b")
    (docs / "c.txt").write_text("c")
    zipped = run("files.zip", {"paths": ["Documents\\proj", "Documents\\c.txt"], "to": "Desktop\\out"}, ctx)
    archive = home / "Desktop" / "out.zip"
    assert zipped.ok and zipped.data["files"] == 3 and archive.exists()
    with zipfile.ZipFile(archive) as zf:
        assert {"proj/a.txt", "proj/sub/b.txt", "c.txt"} <= set(zf.namelist())
    again = run("files.zip", {"paths": ["Documents\\c.txt"], "to": "Desktop\\out.zip"}, ctx)
    assert not again.ok and "already exists" in again.error
    default = run("files.zip", {"paths": ["Documents\\proj"]}, ctx)
    assert default.ok and Path(default.data["path"]) == docs / "proj.zip"
    unzipped = run("files.unzip", {"path": "Desktop\\out.zip"}, ctx)
    out = home / "Desktop" / "out"
    assert unzipped.ok and unzipped.data["files"] == 3 and (out / "proj" / "sub" / "b.txt").read_text() == "b"
    clash = run("files.unzip", {"path": "Desktop\\out.zip"}, ctx)
    assert not clash.ok and "already in" in clash.error


def test_unzip_overwrite_recycles_old_files(ctx, home, fakes):
    archive = home / "Downloads" / "pack.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("a.txt", "new")
    target = home / "Downloads" / "pack"
    target.mkdir()
    (target / "a.txt").write_text("old")
    verdict = risk("files.unzip", {"path": "Downloads\\pack.zip", "overwrite": True}, ctx)
    assert (verdict.level, verdict.kind) == ("confirm", "files")
    result = run("files.unzip", {"path": "Downloads\\pack.zip", "overwrite": True}, ctx)
    assert result.ok and (target / "a.txt").read_text() == "new" and fakes["recycled"] == [target / "a.txt"]


@pytest.mark.parametrize("evil", ["../escape.txt", "..\\escape.txt", "sub/../../escape.txt", "/abs.txt",
                                  "C:/Windows/evil.txt", "C:evil.txt", "a.txt:stream", "\\\\server\\share\\x.txt"])
def test_zip_slip_is_refused_and_nothing_is_extracted(ctx, home, evil):
    archive = home / "Downloads" / "evil.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("good.txt", "fine")
        info = zipfile.ZipInfo("placeholder")
        info.filename = evil  # bypass zipfile's own clean-up of the name
        zf.writestr(info, "bad")
    result = run("files.unzip", {"path": "Downloads\\evil.zip"}, ctx)
    assert not result.ok and "unsafe path" in result.error
    assert not (home / "Downloads" / "evil").exists()
    assert not (home / "Downloads" / "escape.txt").exists() and not (home / "escape.txt").exists()


def test_safe_member_target(tmp_path):
    assert files.safe_member_target(tmp_path, "a/b.txt") == (tmp_path / "a" / "b.txt").resolve()
    assert files.safe_member_target(tmp_path, "./a.txt") == (tmp_path / "a.txt").resolve()
    for evil in ("../x", "a/../../x", "/x", "C:\\x", "x:y", "", ".", "a/..", "con\x01"):
        assert files.safe_member_target(tmp_path, evil) is None, evil


def test_unzip_plain_errors(ctx, home):
    (home / "Downloads" / "fake.zip").write_text("not a zip")
    assert "not a zip file" in run("files.unzip", {"path": "Downloads\\fake.zip"}, ctx).error
    assert run("files.unzip", {"path": "Downloads\\none.zip"}, ctx).error.startswith("Could not find")


def test_zip_limits(ctx, home, monkeypatch):
    folder = home / "Documents" / "many"
    folder.mkdir()
    for i in range(12):
        (folder / f"{i}.txt").write_text("x")
    monkeypatch.setattr(files, "ZIP_MAX_FILES", 5)
    result = run("files.zip", {"paths": ["Documents\\many"]}, ctx)
    assert not result.ok and "more than 5 files" in result.error
    assert not (home / "Documents" / "many.zip").exists()
    archive = home / "Downloads" / "big.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for i in range(8):
            zf.writestr(f"{i}.txt", "x")
    result = run("files.unzip", {"path": "Downloads\\big.zip"}, ctx)
    assert not result.ok and "more than 5 items" in result.error


# --------------------------------------------------------------------------- open and reveal


def test_open_and_reveal_use_the_injected_shell(ctx, home, fakes):
    (home / "Documents" / "a.txt").write_text("a")
    opened = run("files.open", {"path": "Documents\\a.txt"}, ctx)
    assert opened.ok and fakes["opened"] == [home / "Documents" / "a.txt"]
    folder = run("files.open", {"path": "Documents"}, ctx)
    assert folder.ok and folder.data["kind"] == "folder"
    shown = run("files.reveal", {"path": "Documents\\a.txt"}, ctx)
    assert shown.ok and fakes["revealed"] == [home / "Documents" / "a.txt"]
    assert run("files.open", {"path": "Documents\\nope.txt"}, ctx).error.startswith("Could not find")
    assert run("files.reveal", {"path": "Documents\\nope.txt"}, ctx).error.startswith("Could not find")


def test_open_failure_is_plain(ctx, home, monkeypatch):
    (home / "Documents" / "a.xyz").write_text("a")
    monkeypatch.setattr(files, "OPENER", lambda p: (False, "Windows has no app set up to open a.xyz"))
    result = run("files.open", {"path": "Documents\\a.xyz"}, ctx)
    assert not result.ok and result.error == 'Could not open "a.xyz": Windows has no app set up to open a.xyz'


def test_unexpected_errors_do_not_escape(ctx, home, monkeypatch):
    (home / "Documents" / "a.txt").write_text("a")

    def boom(path):
        raise RuntimeError("bug")

    monkeypatch.setattr(files, "REVEALER", boom)
    result = run("files.reveal", {"path": "Documents\\a.txt"}, ctx)
    assert not result.ok and result.error == "Something went wrong while working with the files."


# --------------------------------------------------------------------------- sort the desktop icons


def _sorted_state(**changes):
    state = {"items": 12, "sort": [], "auto_arrange": False, "align_to_grid": True, "icons_shown": True,
             "arranged": True, "already_in_order": False, "moved": 9, "compared": 11, "method": "sort"}
    state.update(changes)
    return state


def test_sort_desktop_defaults_to_name_a_to_z(ctx, fakes):
    result = run("files.sort_desktop", {}, ctx)
    assert result.ok and fakes["desktop_sorts"] == [("name", False)]
    assert result.summary == "Sorted the 12 desktop icons by name, A to Z; 9 moved."
    assert result.data == {"by": "name", "descending": False, "items": 12, "moved": 9, "arranged": True,
                           "already_in_order": False, "compared": 11, "method": "sort", "auto_arrange": False,
                           "align_to_grid": True}


def test_sort_desktop_passes_the_choice_and_states_the_facts(ctx, fakes):
    result = run("files.sort_desktop", {"by": "date_modified", "descending": True}, ctx)
    assert result.ok and fakes["desktop_sorts"] == [("date_modified", True)]
    assert result.summary == "Sorted the 12 desktop icons by date modified, newest first; 9 moved."
    assert run("files.sort_desktop", {"by": "size"}, ctx).summary.startswith(
        "Sorted the 12 desktop icons by size, smallest first;")
    assert "by type, Z to A;" in run("files.sort_desktop", {"by": "type", "descending": True}, ctx).summary


def test_sort_desktop_says_how_the_icons_got_into_order(ctx, monkeypatch):
    monkeypatch.setattr(files, "DESKTOP_SORTER", lambda by, d: _sorted_state(method="auto_arrange", moved=12))
    result = run("files.sort_desktop", {"by": "name"}, ctx)
    assert result.ok and result.summary == ("Sorted the 12 desktop icons by name, A to Z; 12 moved. Auto arrange was "
                                            "turned on for a moment to lay them out, then set back to off.")
    monkeypatch.setattr(files, "DESKTOP_SORTER",
                        lambda by, d: _sorted_state(moved=0, already_in_order=True, items=1))
    result = run("files.sort_desktop", {"by": "name"}, ctx)
    assert result.ok and result.summary == ("Sorted the 1 desktop icon by name, A to Z; they were already in that "
                                            "order, so none moved.")
    monkeypatch.setattr(files, "DESKTOP_SORTER", lambda by, d: _sorted_state(items=0, moved=0))
    assert run("files.sort_desktop", {}, ctx).summary == "There are no icons on the desktop to sort."


def test_sort_desktop_never_claims_success_when_the_icons_did_not_move(ctx, monkeypatch):
    from voxling.win import desktop_view

    monkeypatch.setattr(files, "DESKTOP_SORTER", lambda by, d: _sorted_state(arranged=False, moved=0, method=None))
    result = run("files.sort_desktop", {"by": "name"}, ctx)
    assert not result.ok and result.error == desktop_view.NOT_MOVED
    assert result.summary == ("Windows recorded the sort by name, A to Z, but none of the 12 desktop icons moved, "
                              "so they are not sorted.")
    assert result.data["arranged"] is False and result.data["moved"] == 0

    monkeypatch.setattr(files, "DESKTOP_SORTER", lambda by, d: _sorted_state(arranged=False, moved=5, method=None))
    result = run("files.sort_desktop", {"by": "size", "descending": True}, ctx)
    assert not result.ok and result.error == desktop_view.NOT_IN_ORDER
    assert result.summary == ("5 of the 12 desktop icons moved, but their places do not show the order by size, "
                              "largest first, so they may not be sorted.")


def test_sort_desktop_failure_is_plain(ctx, monkeypatch):
    from voxling.win import desktop_view

    def hidden(by, descending):
        raise files.Refused(desktop_view.ICONS_HIDDEN)

    monkeypatch.setattr(files, "DESKTOP_SORTER", hidden)
    result = run("files.sort_desktop", {"by": "name"}, ctx)
    assert not result.ok and result.error == desktop_view.ICONS_HIDDEN

    def broken(by, descending):
        raise RuntimeError("bug")

    monkeypatch.setattr(files, "DESKTOP_SORTER", broken)
    assert run("files.sort_desktop", {}, ctx).error == "Something went wrong while working with the files."


def test_the_windows_sorter_turns_desktop_errors_into_plain_refusals(monkeypatch):
    from voxling.win import desktop_view

    def unreachable(by, descending, timeout_s=10.0):
        raise desktop_view.DesktopViewError(desktop_view.UNREACHABLE)

    monkeypatch.setattr(desktop_view, "sort_desktop", unreachable)
    with pytest.raises(files.Refused) as caught:
        files._sort_desktop_windows("name", False)
    assert caught.value.message == desktop_view.UNREACHABLE


def test_sort_desktop_is_safe_and_describes_each_choice_whole(ctx):
    skill = REGISTRY["files.sort_desktop"]
    assert skill.risk({"by": "name"}, ctx).level == "safe"
    assert skill.describe({}) == "Sort the desktop icons by name."
    assert skill.describe({"by": "name", "descending": True}) == "Sort the desktop icons by name, from Z to A."
    assert skill.describe({"by": "date_modified", "descending": True}) == \
        "Sort the desktop icons by date modified, newest first."
    assert skill.describe({"by": "size"}) == "Sort the desktop icons by size, smallest first."
    sentences = {skill.describe({"by": by, "descending": d}) for by in ("name", "date_modified", "size", "type")
                 for d in (False, True)}
    assert len(sentences) == 8 and all(s.startswith("Sort the desktop icons by ") and s.endswith(".")
                                       for s in sentences)


def test_sort_desktop_arguments_are_checked_by_the_runner(ctx, fakes):
    from voxling.skills.runner import SkillRunner, check_args

    params = REGISTRY["files.sort_desktop"].params
    assert params["properties"]["by"]["enum"] == ["name", "date_modified", "size", "type"]
    assert params["properties"]["by"]["default"] == "name" and params["properties"]["descending"]["default"] is False
    assert check_args(params, {})[1] == ""
    assert check_args(params, {"by": "date_modified", "descending": True})[1] == ""
    assert "must be one of" in check_args(params, {"by": "alphabetical"})[1]
    assert check_args(params, {"descending": "yes"})[1] == "args.descending must be true or false."
    assert 'has no "path"' in check_args(params, {"path": "Desktop"})[1]

    runner = SkillRunner(SimpleNamespace(skills_enabled=True, confirmations=True),
                         registry={"files.sort_desktop": REGISTRY["files.sort_desktop"]})
    bad = asyncio.run(runner.call("files.sort_desktop", {"by": "alphabetical"}, mode="background"))
    assert bad["status"] == "invalid" and fakes["desktop_sorts"] == []
    practice = asyncio.run(runner.call("files.sort_desktop", {"by": "size", "descending": True}, mode="dry-run"))
    assert practice["status"] == "practice" and fakes["desktop_sorts"] == []
    done = asyncio.run(runner.call("files.sort_desktop", {"by": "name"}, mode="background"))
    assert done["status"] == "done" and done["risk"] == "safe" and fakes["desktop_sorts"] == [("name", False)]
    assert done["summary"] == "Sorted the 12 desktop icons by name, A to Z; 9 moved."


def test_a_bare_file_name_is_found_on_the_desktop_or_in_downloads(tmp_path):
    from voxling.skills.base import SkillContext

    for folder in ("Desktop", "Documents", "Downloads"):
        (tmp_path / folder).mkdir(exist_ok=True)
    (tmp_path / "Desktop" / "Deck.pptx").write_bytes(b"x")
    ctx = SkillContext(settings=None, home=tmp_path)
    assert ctx.find_existing("deck.pptx") == (tmp_path / "Desktop" / "Deck.pptx").resolve()
    # a name in two places stays ambiguous: the usual Documents path, which does not exist
    (tmp_path / "Downloads" / "deck.pptx").write_bytes(b"y")
    assert ctx.find_existing("deck.pptx") == (tmp_path / "Documents" / "deck.pptx").resolve()
    # a path with folders is never searched for elsewhere
    assert ctx.find_existing("Work\\deck.pptx") == (tmp_path / "Documents" / "Work" / "deck.pptx").resolve()
    # an existing Documents file wins
    (tmp_path / "Documents" / "deck.pptx").write_bytes(b"z")
    assert ctx.find_existing("deck.pptx") == (tmp_path / "Documents" / "deck.pptx").resolve()


def test_a_file_in_a_folder_open_in_file_explorer_is_found_and_the_extension_may_be_left_out(tmp_path):
    from voxling.skills.base import SkillContext

    for folder in ("Desktop", "Documents", "Downloads"):
        (tmp_path / folder).mkdir(exist_ok=True)
    work = tmp_path / "Projects" / "Q3"
    work.mkdir(parents=True)
    (work / "Q3 Review.pptx").write_bytes(b"x")
    ctx = SkillContext(settings=None, home=tmp_path, extra_folders=[work])
    assert ctx.find_existing("q3 review.pptx") == (work / "Q3 Review.pptx").resolve()
    assert ctx.find_existing("Q3 Review") == (work / "Q3 Review.pptx").resolve()  # no extension
    # two files with that name and different extensions: ambiguous, so not guessed
    (work / "Q3 Review.docx").write_bytes(b"y")
    assert ctx.find_existing("Q3 Review") == (tmp_path / "Documents" / "Q3 Review").resolve()
    assert SkillContext(settings=None, home=tmp_path).open_folders() == []


def test_an_open_name_prefers_the_active_folder_and_checks_the_resolved_file_before_opening(home, monkeypatch, fakes):
    from voxling.skills.runner import SkillRunner

    work = home / "Downloads"
    lookup = work / "Demo.exe"
    lookup.touch()
    (home / "Documents" / "Demo").touch()
    locations = iter([work])  # resolving again would switch or lose the folder
    monkeypatch.setattr(SkillContext, "current_folder", lambda self: next(locations))
    runner = SkillRunner(SimpleNamespace(confirmations=True), home=home, registry=REGISTRY)
    confirmations = []

    async def confirm(request):
        confirmations.append(request)
        return True

    opened = asyncio.run(runner.call("files.open", {"path": "Demo"}, mode="background", confirm=confirm))
    assert opened["ok"] and fakes["opened"] == [lookup]
    assert len(confirmations) == 1 and "Demo.exe" in confirmations[0]["detail"]
    assert str(lookup) in confirmations[0]["title"]


def test_an_ambiguous_open_name_in_explorer_does_not_fall_back_to_documents(home, monkeypatch, fakes):
    from voxling.skills.runner import SkillRunner

    work = home / "Downloads"
    (work / "Review.pptx").touch()
    (work / "Review.docx").touch()
    (home / "Documents" / "Review").touch()
    monkeypatch.setattr(SkillContext, "current_folder", lambda self: work)
    runner = SkillRunner(SimpleNamespace(), home=home, registry=REGISTRY)
    result = asyncio.run(runner.call("files.open", {"path": "Review"}, mode="background"))
    assert not result["ok"] and "More than one file" in result["summary"]
    assert fakes["opened"] == []


def test_known_folders_come_from_windows_when_there_is_no_test_home():
    from voxling.skills.base import SkillContext

    desktop = SkillContext(settings=None).known_folder("Desktop")
    assert desktop.is_absolute() and desktop.name  # Windows' real Desktop (OneDrive may move it)
