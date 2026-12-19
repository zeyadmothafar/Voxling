"""The clipboard skills, with a fake clipboard and a fake screen: the real clipboard is
never read or changed, and no real screenshot is taken."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from PIL import Image

from voxling.core.types import Display
from voxling.skills import clipboard
from voxling.skills.base import REGISTRY, SkillContext


class FakeClipboard:
    def __init__(self, text: str = ""):
        self.text = text
        self.images: list[Image.Image] = []

    def get_text(self) -> str:
        return self.text

    def set_text(self, text: str) -> None:
        self.text = text

    def set_image(self, image) -> None:
        self.images.append(image)


class FakeGrabber:
    """Two displays side by side: 200x100 at (0, 0) and 100x80 at (200, 0)."""

    def __init__(self, front=(20, 10, 50, 40)):
        self.front = front
        self.grabbed: list[tuple[int, int, int, int]] = []

    def displays(self):
        return [Display(id=1, x=0, y=0, width=200, height=100, primary=True),
                Display(id=2, x=200, y=0, width=100, height=80)]

    def foreground_rect(self):
        return self.front

    def grab(self, rect):
        self.grabbed.append(rect)
        return Image.new("RGB", (rect[2], rect[3]), (255, 0, 255))


@pytest.fixture
def ctx(tmp_path: Path) -> SkillContext:
    (tmp_path / "Pictures").mkdir()
    return SkillContext(settings=None, home=tmp_path)


@pytest.fixture
def board(monkeypatch) -> FakeClipboard:
    fake = FakeClipboard()
    monkeypatch.setattr(clipboard, "CLIPBOARD", lambda: fake)
    return fake


@pytest.fixture
def screen(monkeypatch) -> FakeGrabber:
    fake = FakeGrabber()
    monkeypatch.setattr(clipboard, "GRABBER", lambda: fake)
    return fake


def run(name: str, args: dict, ctx: SkillContext):
    return asyncio.run(REGISTRY[name].run(args, ctx))


def test_skills_are_registered():
    for name in ("clipboard.read", "clipboard.set", "clipboard.screenshot"):
        skill = REGISTRY[name]
        assert skill.group == "clipboard" and skill.summary and skill.describe({}).endswith(".")
        assert skill.params["type"] == "object" and skill.params["additionalProperties"] is False


# --------------------------------------------------------------------------- text


def test_reading_the_clipboard_asks_first(ctx):
    verdict = REGISTRY["clipboard.read"].risk({}, ctx)
    assert (verdict.level, verdict.kind) == ("confirm", "privacy") and "password" in verdict.reason


def test_read_and_set(ctx, board):
    empty = run("clipboard.read", {}, ctx)
    assert empty.ok and empty.data["chars"] == 0 and "no text" in empty.summary
    assert REGISTRY["clipboard.set"].risk({"text": "x"}, ctx).level == "safe"
    put = run("clipboard.set", {"text": "hello there"}, ctx)
    assert put.ok and board.text == "hello there" and put.data == {"chars": 11}
    got = run("clipboard.read", {}, ctx)
    assert got.ok and got.data["text"] == "hello there" and "hello" not in got.summary


def test_read_is_capped(ctx, board):
    board.text = "y" * (clipboard.READ_MAX_CHARS + 10)
    got = run("clipboard.read", {}, ctx)
    assert got.data["truncated"] and len(got.data["text"]) == clipboard.READ_MAX_CHARS
    assert got.data["chars"] == clipboard.READ_MAX_CHARS + 10


def test_set_errors_are_plain(ctx, board, monkeypatch):
    assert run("clipboard.set", {"text": ""}, ctx).error == "There is no text to put on the clipboard."

    class Busy(FakeClipboard):
        def set_text(self, text):
            raise clipboard.Refused("Another app is using the clipboard; try again in a moment.")

    monkeypatch.setattr(clipboard, "CLIPBOARD", lambda: Busy())
    result = run("clipboard.set", {"text": "x"}, ctx)
    assert not result.ok and result.error.startswith("Another app is using the clipboard")


# --------------------------------------------------------------------------- screenshots


def test_screenshot_of_everything_is_saved_in_pictures(ctx, tmp_path, screen, board):
    result = run("clipboard.screenshot", {}, ctx)
    assert result.ok and screen.grabbed == [(0, 0, 300, 100)]
    path = Path(result.data["path"])
    assert path.parent == tmp_path / "Pictures" / "Screenshots" and path.suffix == ".png"
    with Image.open(path) as img:
        assert img.format == "PNG" and img.size == (300, 100)
    assert not result.data["copied"] and board.images == []
    second = run("clipboard.screenshot", {}, ctx)
    assert second.ok and second.data["path"] != result.data["path"] and path.exists()


def test_screenshot_of_one_display_and_the_window_in_front(ctx, screen, board):
    two = run("clipboard.screenshot", {"target": "display", "display": 2, "save": False, "copy": True}, ctx)
    assert two.ok and screen.grabbed[-1] == (200, 0, 100, 80) and "path" not in two.data
    assert two.data["copied"] and board.images[-1].size == (100, 80)
    window = run("clipboard.screenshot", {"target": "window", "copy": True}, ctx)
    assert window.ok and screen.grabbed[-1] == (20, 10, 50, 40) and Path(window.data["path"]).exists()
    missing = run("clipboard.screenshot", {"target": "display", "display": 3}, ctx)
    assert not missing.ok and missing.error == "There is no display 3; this PC has 2."


def test_window_partly_off_screen_is_clipped(ctx, screen):
    screen.front = (-8, -8, 316, 120)  # a maximised window's borders stick out
    result = run("clipboard.screenshot", {"target": "window"}, ctx)
    assert result.ok and screen.grabbed[-1] == (0, 0, 300, 100)
    screen.front = None
    none = run("clipboard.screenshot", {"target": "window"}, ctx)
    assert not none.ok and none.error == "There is no window in front to capture."
    screen.front = (5000, 5000, 100, 100)
    assert not run("clipboard.screenshot", {"target": "window"}, ctx).ok


def test_screenshot_to_a_given_path(ctx, tmp_path, screen):
    to_file = run("clipboard.screenshot", {"path": "Desktop\\shot.jpg"}, ctx)
    assert to_file.ok and Path(to_file.data["path"]) == tmp_path / "Desktop" / "shot.png"
    again = run("clipboard.screenshot", {"path": "Desktop\\shot.png"}, ctx)
    assert Path(again.data["path"]) == tmp_path / "Desktop" / "shot (2).png"  # never overwrites
    (tmp_path / "Documents").mkdir()
    to_folder = run("clipboard.screenshot", {"path": "Documents"}, ctx)
    assert Path(to_folder.data["path"]).parent == tmp_path / "Documents"


def test_screenshot_needs_somewhere_to_go(ctx, screen):
    result = run("clipboard.screenshot", {"save": False}, ctx)
    assert not result.ok and "save the screenshot" in result.error and screen.grabbed == []


def test_screenshot_risk(ctx):
    risk = REGISTRY["clipboard.screenshot"].risk
    assert risk({}, ctx).level == "safe"
    assert risk({"copy": True, "save": False}, ctx).level == "safe"
    windows = os.environ.get("SystemRoot", "C:\\Windows")
    for path in (windows + "\\shot.png", "~/AppData/Roaming/App/shot.png", "~/.ssh/shot.png"):
        assert risk({"path": path}, ctx).level == "deny", path
    assert risk({"path": windows + "\\shot.png", "save": False, "copy": True}, ctx).level == "safe"


def test_screenshot_refuses_protected_paths_when_run(ctx, screen):
    result = run("clipboard.screenshot", {"path": "~/AppData/Roaming/App"}, ctx)
    assert not result.ok and "AppData" in result.error and screen.grabbed == []


def test_capture_errors_are_plain(ctx, monkeypatch):
    class Broken(FakeGrabber):
        def grab(self, rect):
            raise RuntimeError("no screen")

    monkeypatch.setattr(clipboard, "GRABBER", lambda: Broken())
    result = run("clipboard.screenshot", {}, ctx)
    assert not result.ok and result.error == "Something went wrong with the clipboard or the screenshot."
