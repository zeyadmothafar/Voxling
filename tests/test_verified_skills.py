"""The completion contract in the skills that change something: each reads its change back and says so
(``SkillResult.verified`` and ``seen``), and the runner turns "worked, but not there" into a failure.

Every test works in ``tmp_path`` or against fakes: no real file outside ``tmp_path``, no real setting, media
key, window, clipboard, Paint or Recycle Bin is touched."""
from __future__ import annotations

import asyncio
import os
import shutil
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from voxling.core.types import WindowInfo
from voxling.skills import apps, clipboard, draw, files, images, media, system
from voxling.skills.base import REGISTRY, SkillContext, load_all
from voxling.skills.runner import SkillRunner
from voxling.win import paint as live_paint

load_all()


# --------------------------------------------------------------------------- set-up


@pytest.fixture(autouse=True)
def private(monkeypatch, tmp_path):
    """Voxling's data in tmp_path; no test may reach the real Recycle Bin, opener, Explorer or desktop."""
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "_voxling"))
    bin_dir = tmp_path / "_recycle_bin"

    def fake_recycle(paths):
        bin_dir.mkdir(exist_ok=True)
        for i, p in enumerate(paths):
            assert str(p).startswith(str(tmp_path)), "a test tried to recycle outside tmp_path"
            os.replace(p, bin_dir / f"{i}-{Path(p).name}")

    def forbidden(*_a, **_k):
        raise AssertionError("a test tried to reach the real desktop")

    monkeypatch.setattr(files, "RECYCLER", fake_recycle)
    monkeypatch.setattr(files, "OPENER", forbidden)
    monkeypatch.setattr(files, "REVEALER", forbidden)
    monkeypatch.setattr(files, "DESKTOP_SORTER", forbidden)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    for name in ("Desktop", "Documents", "Downloads", "Pictures"):
        (tmp_path / name).mkdir()
    return tmp_path


@pytest.fixture
def ctx(home: Path) -> SkillContext:
    return SkillContext(settings=None, home=home)


def run(name: str, args: dict, ctx: SkillContext | None = None):
    return asyncio.run(REGISTRY[name].run(args, ctx or SkillContext(settings=None)))


def through_runner(home: Path, name: str, args: dict) -> dict:
    async def approve(_request):
        return True

    runner = SkillRunner(SimpleNamespace(), home=home, registry=REGISTRY)
    return asyncio.run(runner.call(name, args, mode="background", confirm=approve))


# --------------------------------------------------------------------------- files


def test_move_reads_the_file_back_in_its_new_folder(home, ctx):
    src = home / "Documents" / "report.txt"
    src.write_text("x", encoding="utf-8")
    r = run("files.move", {"paths": [str(src)], "to_folder": str(home / "Archive")}, ctx)
    assert r.ok and r.verified is True
    assert r.seen == f'"report.txt" is now in "{home / "Archive"}", no longer in "{home / "Documents"}"'
    assert r.for_model()["verified"] is True and r.for_model()["seen"] == r.seen


def test_a_move_that_left_the_file_behind_is_not_done(home, monkeypatch):
    src = home / "Documents" / "report.txt"
    src.write_text("x", encoding="utf-8")
    monkeypatch.setattr(files.shutil, "move", lambda a, b: shutil.copy2(a, b))  # "moved", but still there
    out = through_runner(home, "files.move", {"paths": [str(src)], "to_folder": str(home / "Archive")})
    assert not out["ok"] and out["verified"] is False
    assert out["seen"] == f'"report.txt" is still in "{home / "Documents"}" (1 of 1 left)'
    assert out["summary"].startswith("Not done: Voxling read it back")
    assert out["error"] == "Voxling checked afterwards, and the change was not there."


def test_a_read_back_that_fails_leaves_the_result_unverified(home, ctx, monkeypatch):
    src = home / "Documents" / "report.txt"
    src.write_text("x", encoding="utf-8")

    def broken(*_a):
        raise PermissionError("cannot look")

    monkeypatch.setattr(files, "_placed_check", broken)
    r = run("files.move", {"paths": [str(src)], "to_folder": str(home / "Archive")}, ctx)
    assert r.ok and r.verified is None and r.seen == ""
    assert (home / "Archive" / "report.txt").exists()  # the move itself happened
    out = through_runner(home, "files.move", {"paths": [str(home / "Archive" / "report.txt")],
                                              "to_folder": str(home / "Documents")})
    assert out["ok"] and "verified" not in out and "unconfirmed" in out["data"]


def test_the_other_file_changes_read_themselves_back(home, ctx):
    docs = home / "Documents"
    w = run("files.write", {"path": str(docs / "a.txt"), "text": "héllo"}, ctx)
    assert w.ok and w.verified is True and w.seen.endswith("with 6 bytes")
    a = run("files.append", {"path": str(docs / "a.txt"), "text": "more"}, ctx)
    assert a.ok and a.verified is True
    c = run("files.copy", {"paths": [str(docs / "a.txt")], "to_folder": str(home / "Copies")}, ctx)
    assert c.ok and c.verified is True and c.seen == f'"a.txt" is now in "{home / "Copies"}"'
    n = run("files.rename", {"path": str(home / "Copies" / "a.txt"), "new_name": "b.txt"}, ctx)
    assert n.ok and n.verified is True and '"b.txt" is now in' in n.seen
    case = run("files.rename", {"path": str(home / "Copies" / "b.txt"), "new_name": "B.txt"}, ctx)
    assert case.ok and case.verified is True and "B.txt" in os.listdir(home / "Copies")
    f = run("files.create_folder", {"path": str(home / "New" / "Deep")}, ctx)
    assert f.ok and f.verified is True
    z = run("files.zip", {"paths": [str(docs)], "to": str(home / "docs.zip")}, ctx)
    assert z.ok and z.verified is True and z.seen.endswith("holds 1 files")
    u = run("files.unzip", {"path": str(home / "docs.zip"), "to_folder": str(home / "Out")}, ctx)
    assert u.ok and u.verified is True and u.seen == f'all 1 files are now in "{home / "Out"}"'
    d = run("files.delete", {"paths": [str(home / "Copies" / "B.txt")]}, ctx)
    assert d.ok and d.verified is True and d.seen == f'"B.txt" is no longer in "{home / "Copies"}"'


def test_a_zip_that_holds_fewer_files_than_written_is_caught(home):
    target = home / "a.zip"
    with zipfile.ZipFile(target, "w") as zf:
        zf.writestr("one.txt", "1")
    assert files._zip_check(target, 2) == (False, '"a.zip" holds 1 files, not 2')
    assert files._size_check(home / "missing.txt", 3)[0] is False


def _sorted(**kw):
    state = {"items": 12, "moved": 9, "arranged": True, "already_in_order": False, "compared": 11,
             "method": "sort", "auto_arrange": False, "align_to_grid": True}
    state.update(kw)
    return lambda by, descending: dict(state)


def test_sorting_the_desktop_is_verified_by_the_icons_places(ctx, monkeypatch):
    monkeypatch.setattr(files, "DESKTOP_SORTER", _sorted())
    r = run("files.sort_desktop", {"by": "name"}, ctx)
    assert r.ok and r.verified is True and r.seen == "the 12 desktop icons sit in order by name, A to Z (9 moved)"
    monkeypatch.setattr(files, "DESKTOP_SORTER", _sorted(arranged=False, moved=0))
    r = run("files.sort_desktop", {"by": "name"}, ctx)
    assert not r.ok and r.verified is None  # already a failure: no read-back verdict needed


# --------------------------------------------------------------------------- system


class FakeSystem:
    """Settings that change only when ``sticks`` is true: a getter that returns the old value otherwise."""

    def __init__(self, sticks: bool = True):
        self.sticks = sticks
        self.volume = (30, False)
        self.theme = {"apps_light": True, "system_light": True}
        self.read_error: Exception | None = None

    def volume_get(self):
        if self.read_error is not None and self.volume != (30, False):
            raise self.read_error  # the read before the change works; the read-back does not
        return self.volume

    def volume_set(self, level):
        if self.sticks:
            self.volume = (level, self.volume[1])

    def mute_set(self, muted):
        if self.sticks:
            self.volume = (self.volume[0], muted)

    def theme_get(self):
        return dict(self.theme)

    def theme_set(self, dark, scope):
        if self.sticks:
            self.theme = {"apps_light": not dark, "system_light": not dark}


@pytest.fixture
def fake_system(monkeypatch):
    def forbidden(*_a, **_k):
        raise AssertionError("a test tried to change a real Windows setting")

    for name in ("volume_set", "mute_set", "theme_set", "brightness_set", "power_plan_set", "keep_awake"):
        monkeypatch.setattr(system.SystemBackend, name, forbidden)
    fake = FakeSystem()
    old = system.set_backend(fake)
    yield fake
    system.set_backend(old)


def test_volume_and_dark_mode_are_read_back(fake_system):
    r = run("system.volume_set", {"level": 40})
    assert r.ok and r.verified is True and r.seen == "volume reads 40%"
    r = run("system.mute", {"muted": True})
    assert r.ok and r.verified is True and r.seen == "sound reads muted"
    r = run("system.dark_mode", {"on": True})
    assert r.ok and r.verified is True and r.seen == "the setting reads apps dark, Windows dark"


def test_a_setting_that_reads_back_unchanged_is_not_done(fake_system, home):
    fake_system.sticks = False
    r = run("system.volume_set", {"level": 40})
    assert r.ok and r.verified is False and r.seen == "volume reads 30%"
    out = through_runner(home, "system.volume_set", {"level": 40})
    assert not out["ok"] and out["verified"] is False and out["seen"] == "volume reads 30%"
    r = run("system.dark_mode", {"on": True})
    assert r.verified is False and r.seen == "the setting reads apps light, Windows light"


def test_a_setting_whose_read_back_fails_stays_unverified(fake_system):
    fake_system.read_error = OSError("the audio device went away")
    r = run("system.volume_set", {"level": 40})
    assert r.ok and r.verified is None and r.seen == ""


# --------------------------------------------------------------------------- media


class FakeMedia:
    def __init__(self, status: str = "playing", title: str = "Song", becomes: dict | None = None):
        self.info = {"app": "Spotify", "status": status, "title": title, "artist": "Band", "album": ""}
        self.becomes = becomes  # what the session reads after a key, if anything changes
        self.pressed: list[str] = []
        self.read_error: Exception | None = None

    def press(self, action):
        self.pressed.append(action)
        if self.becomes:
            self.info = {**self.info, **self.becomes}

    def now_playing(self):
        if self.read_error is not None and self.pressed:
            raise self.read_error
        return dict(self.info)


@pytest.fixture
def fake_media(monkeypatch):
    def forbidden(*_a, **_k):
        raise AssertionError("a test tried to press a real media key")

    monkeypatch.setattr(media.MediaBackend, "press", forbidden)
    monkeypatch.setattr(media, "READ_BACK_S", 0.2)
    monkeypatch.setattr(media, "READ_BACK_STEP_S", 0.02)
    holder = SimpleNamespace(old=media.set_backend(None))

    def use(fake: FakeMedia) -> FakeMedia:
        media.set_backend(fake)
        return fake

    yield use
    media.set_backend(holder.old)


def test_pause_that_does_not_pause_is_caught(fake_media, home):
    fake = fake_media(FakeMedia("playing"))  # the key changes nothing: still playing
    r = run("media.pause", {})
    assert r.ok and fake.pressed == ["play_pause"] and r.verified is False and r.seen == "playback reads playing"
    out = through_runner(home, "media.pause", {})
    assert not out["ok"] and out["verified"] is False


def test_pause_and_next_read_back_what_plays(fake_media):
    fake_media(FakeMedia("playing", becomes={"status": "paused"}))
    r = run("media.pause", {})
    assert r.verified is True and r.seen == "playback reads paused"
    fake_media(FakeMedia("playing", becomes={"title": "Next song"}))
    r = run("media.next", {})
    assert r.verified is True and r.seen == "playback reads playing, with another title"
    fake_media(FakeMedia("playing"))  # same title: "previous" may have restarted the track; cannot tell
    r = run("media.previous", {})
    assert r.ok and r.verified is None


def test_media_read_back_that_fails_stays_unverified(fake_media):
    fake = fake_media(FakeMedia("playing"))
    fake.read_error = OSError("Windows did not say")
    r = run("media.pause", {})
    assert r.ok and fake.pressed == ["play_pause"] and r.verified is None and r.seen == ""


def test_media_without_a_quick_read_does_not_poll(fake_media):
    fake = fake_media(FakeMedia("playing"))
    fake.quick_read = False  # through PowerShell each read takes seconds
    r = run("media.next", {})
    assert r.ok and fake.pressed == ["next"] and r.verified is None


# --------------------------------------------------------------------------- draw


@pytest.fixture
def no_paint(monkeypatch):
    """Paint is never started or driven: the live route reports what the test sets."""
    state = SimpleNamespace(report=live_paint.LiveReport(ok=False, reason="no classic Paint here"), opened=[])

    def launch(path):
        state.opened.append(Path(path))
        return True

    monkeypatch.setattr(draw, "_launch_paint", launch)
    monkeypatch.setattr(draw, "_live_route", lambda args, picture, stop: state.report)
    return state


_SHAPES = [{"type": "rect", "box": [100, 100, 300, 300], "fill": "red"},
           {"type": "line", "points": [[400, 400], [600, 400]], "width": 8}]


def test_a_picture_with_fewer_shapes_than_asked_is_not_done(home, no_paint):
    shapes = _SHAPES + [{"type": "hexagon", "box": [0, 0, 10, 10]}, {"type": "circle"},
                        {"type": "polygon", "points": [[1, 1], [2, 2]]}, {"type": "text", "center": [5, 5]}]
    out = through_runner(home, "draw.picture", {"shapes": shapes, "width": 400, "height": 300, "open_in": "none"})
    assert not out["ok"] and out["verified"] is False
    assert out["seen"].startswith("drew 2 of 6 shapes (4 skipped)")
    assert Path(out["data"]["path"]).is_file()  # what could be drawn is still saved


def test_a_whole_picture_drawn_live_is_verified(home, no_paint):
    no_paint.report = live_paint.LiveReport(ok=True, ops=40, done=40, canvas=(400, 300), area=(0, 0, 400, 300), as_planned=True)
    ctx = SkillContext(settings=None, home=home)
    r = run("draw.picture", {"shapes": _SHAPES, "width": 400, "height": 300}, ctx)
    assert r.ok and r.verified is True and "Paint finished all 40 drawing steps; Paint's canvas was looked at" in r.seen
    for as_planned in (None, False):  # every step was sent, and the canvas does not show it: that proves nothing
        no_paint.report = live_paint.LiveReport(ok=True, ops=40, done=40, canvas=(400, 300), area=(0, 0, 400, 300),
                                                as_planned=as_planned, wrong="there are marks where nothing should be")
        assert run("draw.picture", {"shapes": _SHAPES, "width": 400, "height": 300}, ctx).verified is None
    no_paint.report = live_paint.LiveReport(ok=True, ops=40, done=2, canvas=(400, 300), area=(0, 0, 400, 300))
    r = run("draw.picture", {"shapes": _SHAPES, "width": 400, "height": 300}, ctx)
    assert r.verified is False and r.seen == "Paint drew only 2 of 40 steps of the picture"


def test_a_picture_read_back_that_fails_stays_unverified(home, no_paint, monkeypatch):
    def broken(*_a):
        raise OSError("the disk went away")

    monkeypatch.setattr(draw, "_picture_check", broken)
    r = run("draw.picture", {"shapes": _SHAPES, "open_in": "none"}, SkillContext(settings=None, home=home))
    assert r.ok and r.verified is None and r.seen == ""


# --------------------------------------------------------------------------- apps


class FakeWindows:
    def __init__(self, sticks: bool = True):
        self.sticks = sticks
        self.wins = [WindowInfo(hwnd=11, pid=110, app="notepad", title="secret plans.txt - Notepad",
                                rect=(100, 100, 800, 600))]
        self.states: dict[int, str] = {}
        self.top: set[int] = set()

    def windows(self):
        return list(self.wins)

    def foreground(self):
        return self.wins[0]

    def window_info(self, hwnd):
        return next((w for w in self.wins if w.hwnd == hwnd), None)

    def placement(self, hwnd):
        return self.states.get(hwnd, "normal")

    def show(self, hwnd, state):
        if self.sticks:
            self.states[hwnd] = {"minimize": "minimized", "maximize": "maximized"}.get(state, "normal")
        return True  # says it worked either way

    def set_topmost(self, hwnd, on):
        if self.sticks:
            (self.top.add if on else self.top.discard)(hwnd)
        return True

    def is_topmost(self, hwnd):
        return hwnd in self.top


@pytest.fixture
def fake_windows(monkeypatch):
    monkeypatch.setattr(apps, "WindowsAppsBackend", lambda *a, **k: (_ for _ in ()).throw(AssertionError("real")))
    fake = FakeWindows()
    old = apps.set_backend(fake)
    yield fake
    apps.set_backend(old)


def test_window_changes_are_read_back_without_titles(fake_windows):
    r = run("apps.window_state", {"target": "notepad", "state": "maximize"})
    assert r.ok and r.verified is True and r.seen == "notepad reads maximized"
    r = run("apps.keep_on_top", {"target": "notepad", "on": True})
    assert r.ok and r.verified is True and r.seen == "notepad stays on top"
    assert "secret" not in r.seen
    fake_windows.sticks = False
    r = run("apps.window_state", {"target": "notepad", "state": "minimize"})
    assert r.verified is False and r.seen == "notepad reads maximized"


# --------------------------------------------------------------------------- clipboard and images


class FakeBoard:
    def __init__(self, keeps: bool = True):
        self.keeps = keeps
        self.text = ""

    def set_text(self, text):
        if self.keeps:
            self.text = text

    def get_text(self):
        return self.text


def test_clipboard_text_is_read_back(monkeypatch):
    board = FakeBoard()
    monkeypatch.setattr(clipboard, "CLIPBOARD", lambda: board)
    r = run("clipboard.set", {"text": "hello"})
    assert r.ok and r.verified is True and r.seen == "the clipboard holds those 5 characters"
    board.keeps = False
    r = run("clipboard.set", {"text": "another"})
    assert r.verified is False and "hello" not in r.seen and "another" not in r.seen


def test_generated_images_are_opened_again(tmp_path):
    path = tmp_path / "cat.png"
    Image.new("RGB", (8, 6), "white").save(path)
    assert images._saved_check([str(path)], [(8, 6)], 1)[0] is True
    assert images._saved_check([str(path)], [(8, 8)], 1)[0] is False
    assert images._saved_check([str(tmp_path / "gone.png")], [(8, 6)], 1)[0] is False
    assert images._saved_check([str(path)], [(8, 6)], 2)[0] is None  # the other one failed to generate
