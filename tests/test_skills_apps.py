"""Tests for the apps and windows skills (voxling.skills.apps).

The owner is at this PC, so no real window of theirs is ever moved, closed,
minimised, focused or listed into an action, and no app is opened: every skill
runs against a scripted ``FakeBackend``. The live checks of the Windows
backend use only Voxling's own test window (``tests/fixture_app.py --win32
--ghost``: almost transparent, off the taskbar, never activated), addressed by
its handle.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from voxling.core.types import ActionResult, WindowInfo
from voxling.skills import apps
from voxling.skills.apps import (
    POSITIONS,
    Screen,
    is_system_tool_name,
    map_rect,
    match_windows,
    outer_from_frame,
    pick_screen,
    position_rect,
    resolved_is_system_tool,
    screen_of,
    short_title,
)
from voxling.skills.base import REGISTRY, SkillContext

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
FIXTURE = Path(__file__).with_name("fixture_app.py")

ME = os.getpid()


def W(hwnd, app, title, *, pid=None, rect=(100, 100, 800, 600), own=False, elevated=False):
    return WindowInfo(hwnd=hwnd, pid=pid or hwnd * 10, app=app, title=title, rect=rect, own=own, elevated=elevated)


LEFT = Screen(id=2, rect=(-1920, 0, 1920, 1080), work=(-1920, 0, 1920, 1040), primary=False)
MAIN = Screen(id=1, rect=(0, 0, 2560, 1440), work=(0, 0, 2560, 1400), primary=True, scale=1.25)


class FakeBackend:
    """A scripted PC: windows front to back, displays, and a record of every call."""

    def __init__(self, windows=None, screens=None, apps_found=None, front=None):
        self.wins = list(windows or [])
        self.scr = list(screens or [MAIN, LEFT])
        self.found = dict(apps_found or {})
        self.front = front
        self.calls: list[tuple] = []
        self.states: dict[int, str] = {}
        self.frames: dict[int, tuple] = {}
        self.topmost: set[int] = set()
        self.refuse_close: set[int] = set()  # windows that stay open (unsaved work)

    # reading
    def windows(self):
        return [w for w in self.wins if not w.own]  # the real backend never lists Voxling's own

    def foreground(self):
        return self.front

    def window_info(self, hwnd):
        return next((w for w in self.wins if w.hwnd == hwnd), None)

    def is_window(self, hwnd):
        return any(w.hwnd == hwnd for w in self.wins)

    def placement(self, hwnd):
        return self.states.get(hwnd, "normal")

    def is_topmost(self, hwnd):
        return hwnd in self.topmost

    def screens(self):
        return list(self.scr)

    def frame_rect(self, hwnd):
        return self.frames.get(hwnd) or self.window_info(hwnd).rect

    def resolve(self, name):
        return self.found.get(name.lower())

    # acting
    def _check(self, hwnd):
        w = self.window_info(hwnd)
        assert w is not None and not w.own, "a skill tried to act on Voxling's own window"

    def open(self, name):
        self.calls.append(("open", name))
        return ActionResult(ok=True, via="shell", detail="Opened")

    def open_with(self, kind, value, file_path):
        self.calls.append(("open_with", kind, value, file_path))

    def close(self, hwnd):
        self._check(hwnd)
        self.calls.append(("close", hwnd))
        if hwnd not in self.refuse_close:
            self.wins = [w for w in self.wins if w.hwnd != hwnd]
        return True

    def terminate(self, pid):
        assert pid != ME
        self.calls.append(("terminate", pid))
        return True

    def activate(self, hwnd):
        self._check(hwnd)
        self.calls.append(("activate", hwnd))
        return True

    def show(self, hwnd, state):
        self._check(hwnd)
        self.calls.append(("show", hwnd, state))
        self.states[hwnd] = {"minimize": "minimized", "maximize": "maximized"}.get(state, "normal")
        return True

    def move(self, hwnd, rect, *, raise_window=False):
        self._check(hwnd)
        self.calls.append(("move", hwnd, tuple(rect), raise_window))
        self.frames[hwnd] = tuple(rect)
        self.states[hwnd] = "normal"
        return True

    def set_topmost(self, hwnd, on):
        self._check(hwnd)
        self.calls.append(("topmost", hwnd, on))
        (self.topmost.add if on else self.topmost.discard)(hwnd)
        return True

    def actions(self):
        return [c[0] for c in self.calls]


OWN = W(1, "python", "Voxling", pid=ME, own=True)
CHROME1 = W(11, "chrome", "Inbox - Mail - Google Chrome", rect=(10, 10, 1200, 900))
CHROME2 = W(12, "chrome", "Weather report - Google Chrome", rect=(-1800, 50, 1000, 700))
NOTEPAD = W(21, "notepad", "notes.txt - Notepad", rect=(300, 200, 700, 500))
WORD = W(31, "winword", "Report.docx - Word", rect=(0, 0, 2560, 1400))
ADMIN = W(41, "regedit", "Registry Editor", elevated=True)
CALC = W(51, "calculatorapp", "Calculator")


@pytest.fixture
def fake():
    b = FakeBackend(windows=[OWN, CHROME1, NOTEPAD, CHROME2, WORD, ADMIN, CALC], front=NOTEPAD,
                    apps_found={"notepad": ("exe", r"C:\Windows\System32\notepad.exe", "Notepad"),
                                "cmd": ("exe", r"C:\Windows\System32\cmd.exe", "Command Prompt"),
                                "my tool": ("exe", r"C:\Tools\powershell.exe", "My Tool"),
                                "spotify": ("aumid", "SpotifyAB.Spotify!Spotify", "Spotify"),
                                "notepad++": ("shortcut", r"C:\x\Notepad++.lnk", "Notepad++"),
                                "settings": ("uri", "ms-settings:", "Settings")})
    previous = apps.set_backend(b)
    with apps._minimised_lock:
        apps._minimised_by_us.clear()
    yield b
    apps.set_backend(previous)


@pytest.fixture(autouse=True)
def never_the_real_backend(monkeypatch):
    """Safety net: constructing the real Windows backend inside a skill fails the test."""
    def refuse(*_a, **_k):
        raise AssertionError("tests must not use the real Windows backend through the skills")

    monkeypatch.setattr(apps, "WindowsAppsBackend", refuse)


def ctx(tmp_path=None) -> SkillContext:
    return SkillContext(settings=SimpleNamespace(command_policy="ask"), home=tmp_path)


def call(name, args=None, tmp_path=None):
    return asyncio.run(REGISTRY[name].run(dict(args or {}), ctx(tmp_path)))


def risk(name, args):
    return REGISTRY[name].risk(dict(args), ctx())


# --------------------------------------------------------------------------- registration


def test_skills_are_registered_in_the_apps_group():
    names = {n for n in REGISTRY if n.startswith("apps.")}
    assert names == {"apps.open", "apps.open_file_with", "apps.close", "apps.force_quit", "apps.switch_to",
                     "apps.list", "apps.front", "apps.show_desktop", "apps.window_state", "apps.arrange",
                     "apps.snap_side_by_side", "apps.move_to_display", "apps.keep_on_top", "apps.install"}
    for n in names:
        s = REGISTRY[n]
        assert s.group == "apps" and s.summary and s.params["type"] == "object"
        assert isinstance(s.describe({"target": "chrome", "name": "x", "path": "a.txt", "app": "b", "left": "a",
                                      "right": "b", "position": "left", "state": "minimize"}), str)


# --------------------------------------------------------------------------- pure helpers


def test_match_windows_by_app_title_alias_and_id():
    wins = [OWN, CHROME1, NOTEPAD, CHROME2, WORD, CALC]
    assert match_windows("chrome", wins) == ([CHROME1, CHROME2], "app")
    assert match_windows("Google Chrome", wins)[0] == [CHROME1, CHROME2]  # by title words
    assert match_windows("word", wins) == ([WORD], "app")  # alias -> winword
    assert match_windows("calculator", wins) == ([CALC], "app")  # alias -> calculatorapp
    assert match_windows("weather report", wins) == ([CHROME2], "title")
    assert match_windows("#21", wins) == ([NOTEPAD], "title")
    assert match_windows("nothing like this", wins) == ([], "")


def test_match_windows_never_returns_voxlings_own():
    assert match_windows("python", [OWN]) == ([], "")
    assert match_windows("Voxling", [OWN, NOTEPAD]) == ([], "")
    assert match_windows("#1", [OWN]) == ([], "")


def test_system_tool_names():
    for name in ("cmd", "Command Prompt", "PowerShell", "windows powershell", "terminal", "Windows Terminal",
                 "regedit", "Registry Editor", "control panel", "services.msc", "Task Scheduler", "wsl",
                 "C:\\Windows\\System32\\cmd.exe", "Developer PowerShell for VS 2022", "mmc"):
        assert is_system_tool_name(name), name
    for name in ("notepad", "chrome", "Spotify", "Calculator", "excel", "task manager", ""):
        assert not is_system_tool_name(name), name
    assert resolved_is_system_tool("exe", r"C:\Tools\powershell.exe")
    assert resolved_is_system_tool("shortcut", r"C:\x\Command Prompt.lnk")
    assert resolved_is_system_tool("aumid", "Microsoft.WindowsTerminal_8wekyb3d8bbwe!App")
    assert not resolved_is_system_tool("exe", r"C:\Windows\System32\notepad.exe")


def test_versioned_interpreters_and_linux_store_apps_run_code():
    for value in (r"C:\Users\u\AppData\Local\Microsoft\WindowsApps\python3.12.exe", r"C:\Py\python3.exe",
                  r"C:\Py\pythonw3.11.exe", r"C:\Users\u\AppData\Local\Microsoft\WindowsApps\ubuntu2204.exe",
                  r"C:\Users\u\AppData\Local\Microsoft\WindowsApps\debian.exe", r"C:\Tools\node22.exe"):
        assert resolved_is_system_tool("exe", value), value
    for aumid in ("PythonSoftwareFoundation.Python.3.12_qbz5n2kfra8p0!Python",
                  "CanonicalGroupLimited.Ubuntu_79rhkp1fndgsc!ubuntu",
                  "CanonicalGroupLimited.Ubuntu22.04LTS_79rhkp1fndgsc!ubuntu2204",
                  "TheDebianProject.DebianGNULinux_76v4gfsz19hv4!debian",
                  "KaliLinux.54290C8133FEE_ey8k8hqnwqnmg!kali", "MicrosoftCorporationII.WindowsSubsystemForLinux_8wekyb3d8bbwe!wsl"):
        assert resolved_is_system_tool("aumid", aumid), aumid
    for name in ("python3.12", "python3", "ubuntu", "Ubuntu 22.04", "debian"):
        assert is_system_tool_name(name), name
    assert not resolved_is_system_tool("aumid", "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify")
    assert not resolved_is_system_tool("exe", r"C:\Program Files\App\app3.exe")
    assert not is_system_tool_name("spotify")


def test_position_rect_halves_quarters_thirds():
    work = (0, 0, 2560, 1400)
    assert position_rect(work, "left") == (0, 0, 1280, 1400)
    assert position_rect(work, "right") == (1280, 0, 1280, 1400)
    assert position_rect(work, "top_right") == (1280, 0, 1280, 700)
    assert position_rect(work, "bottom_left") == (0, 700, 1280, 700)
    assert position_rect((-1920, 0, 1920, 1040), "bottom_right") == (-960, 520, 960, 520)
    assert position_rect(work, "full") == work
    assert position_rect((0, 0, 1001, 999), "right")[2] + position_rect((0, 0, 1001, 999), "left")[2] == 1001
    for p in POSITIONS:  # every position stays inside the work area
        x, y, w, h = position_rect(work, p)
        assert 0 <= x and 0 <= y and x + w <= 2560 and y + h <= 1400 and w > 0 and h > 0
    with pytest.raises(ValueError):
        position_rect(work, "diagonal")


def test_pick_screen():
    screens = [MAIN, LEFT]
    assert pick_screen(screens, None, LEFT) is LEFT
    assert pick_screen(screens, "primary", LEFT) is MAIN
    assert pick_screen(screens, "the main monitor", LEFT) is MAIN
    assert pick_screen(screens, "next", LEFT) is MAIN
    assert pick_screen(screens, "next", MAIN) is LEFT  # wraps around, left to right
    assert pick_screen(screens, "left", MAIN) is LEFT and pick_screen(screens, "right", LEFT) is MAIN
    assert pick_screen(screens, "2", MAIN) is LEFT and pick_screen(screens, "display 1", LEFT) is MAIN
    assert pick_screen(screens, "second screen", MAIN) is LEFT
    assert pick_screen(screens, "7", MAIN) is None and pick_screen(screens, "kitchen", MAIN) is None
    assert pick_screen([], "1", None) is None


def test_screen_of_and_map_rect():
    assert screen_of(CHROME2.rect, [MAIN, LEFT]) is LEFT
    assert screen_of((5000, 5000, 10, 10), [MAIN, LEFT]) is MAIN  # in no display: the nearest
    moved = map_rect((-1920 + 480, 260, 960, 520), LEFT.work, MAIN.work)
    assert moved == (640, 350, 1280, 700)
    big = map_rect((0, 0, 5000, 5000), MAIN.work, LEFT.work)
    assert big == LEFT.work


def test_outer_from_frame_adds_invisible_borders():
    # Windows 10/11: GetWindowRect is 7 px wider on left/right/bottom than the visible frame
    outer, frame = (93, 100, 814, 607), (100, 100, 800, 600)
    assert outer_from_frame((0, 0, 1280, 1400), outer, frame) == (-7, 0, 1294, 1407)
    assert outer_from_frame((5, 5, 10, 10), (0, 0, 500, 500), (0, 0, 500, 500)) == (5, 5, 10, 10)
    assert outer_from_frame((5, 5, 10, 10), (0, 0, 900, 900), (100, 100, 10, 10)) == (5, 5, 10, 10)  # nonsense


def test_short_title():
    assert short_title("  a\n b  ") == "a b"
    long = short_title("x" * 200)
    assert len(long) == apps.TITLE_CHARS and long.endswith("\u2026")


# --------------------------------------------------------------------------- open


def test_open_risk():
    assert risk("apps.open", {"name": "notepad"}).level == "safe"
    assert risk("apps.open", {"name": "Spotify"}).level == "safe"
    for name in ("cmd", "Command Prompt", "powershell", "terminal", "Registry Editor", "regedit.exe",
                 "services.msc", "control panel"):
        r = risk("apps.open", {"name": name})
        assert r.level == "confirm" and r.kind == "command", name  # never skipped, like command.run
    assert risk("apps.open", {"name": "C:\\Users\\x\\Downloads\\setup.exe"}).level == "confirm"
    assert risk("apps.open", {"name": "format c:"}).level == "deny"


def test_open_uses_the_shell(fake):
    res = call("apps.open", {"name": "notepad"})
    assert res.ok and fake.calls == [("open", "notepad")] and res.data == {"app": "Notepad"}
    res = call("apps.open", {"name": "spotify"})
    assert res.ok and fake.calls[-1] == ("open", "spotify")


def test_open_refuses_urls_paths_and_unknown_apps(fake):
    for name in ("https://example.com", "C:\\Windows\\notepad.exe", "ms-settings:display", "example.com"):
        res = call("apps.open", {"name": name})
        assert not res.ok and res.error, name
    res = call("apps.open", {"name": "nonexistent thing"})
    assert not res.ok and "nonexistent thing" in res.error
    assert "open" not in fake.actions()


def test_open_never_starts_a_shell_that_was_not_asked_for_by_name(fake):
    res = call("apps.open", {"name": "my tool"})  # resolves to a powershell.exe
    assert not res.ok and "Ask for" in res.error and fake.calls == []
    res = call("apps.open", {"name": "cmd"})  # asked by name: the risk check asked the user first
    assert res.ok and fake.calls == [("open", "cmd")]


def test_open_file_with(fake, tmp_path):
    doc = tmp_path / "Documents" / "notes.txt"
    doc.parent.mkdir()
    doc.write_text("x", encoding="utf-8")
    assert risk("apps.open_file_with", {"path": "notes.txt", "app": "notepad"}).level == "safe"
    assert risk("apps.open_file_with", {"path": "run.ps1", "app": "notepad"}).level == "confirm"
    assert risk("apps.open_file_with", {"path": "notes.txt", "app": "powershell"}).level == "confirm"
    res = call("apps.open_file_with", {"path": "notes.txt", "app": "notepad"}, tmp_path)
    assert res.ok and fake.calls == [("open_with", "exe", r"C:\Windows\System32\notepad.exe", str(doc))]
    res = call("apps.open_file_with", {"path": "notes.txt", "app": "notepad++"}, tmp_path)
    assert res.ok and fake.calls[-1][1] == "shortcut"
    res = call("apps.open_file_with", {"path": "notes.txt", "app": "spotify"}, tmp_path)
    assert not res.ok  # a Store app cannot be started with a file this way
    res = call("apps.open_file_with", {"path": "missing.txt", "app": "notepad"}, tmp_path)
    assert not res.ok and "missing.txt" in res.error
    res = call("apps.open_file_with", {"path": "notes.txt", "app": "my tool"}, tmp_path)
    assert not res.ok and len(fake.calls) == 2


# --------------------------------------------------------------------------- close / force quit / switch


def test_close_is_polite_and_closes_every_window_of_the_app(fake):
    assert risk("apps.close", {"target": "chrome"}).level == "safe"
    res = call("apps.close", {"target": "chrome"})
    assert res.ok and res.data["closed"] == 2
    assert fake.calls == [("close", 11), ("close", 12)]
    assert "terminate" not in fake.actions()


def test_close_by_title_closes_one_window_and_front_by_default(fake):
    res = call("apps.close", {"target": "weather report"})
    assert res.ok and fake.calls == [("close", 12)]
    res = call("apps.close", {})
    assert res.ok and fake.calls[-1] == ("close", 21)  # the front window: Notepad


def test_close_reports_windows_that_ask_about_unsaved_work(fake, monkeypatch):
    monkeypatch.setattr(apps, "CLOSE_WAIT_S", 0.1)
    fake.refuse_close.add(31)
    res = call("apps.close", {"target": "word"})
    assert res.ok and res.data["still_open"] == 1 and "unsaved" in res.summary
    assert "terminate" not in fake.actions()


def test_close_never_touches_voxlings_own_or_admin_windows(fake):
    fake.front = OWN
    res = call("apps.close", {})
    assert not res.ok and fake.calls == []
    res = call("apps.close", {"target": "Voxling"})
    assert not res.ok and fake.calls == []
    res = call("apps.close", {"target": "registry editor"})
    assert not res.ok and "administrator" in res.error and fake.calls == []


def test_force_quit_asks_and_ends_the_processes(fake):
    r = risk("apps.force_quit", {"target": "chrome"})
    assert r.level == "confirm" and r.kind == "quit" and "chrome" in r.reason  # unsaved work: never skipped
    res = call("apps.force_quit", {"target": "chrome"})
    assert res.ok and sorted(c[1] for c in fake.calls if c[0] == "terminate") == [110, 120]


def test_force_quit_refuses_voxling_and_windows_itself(fake):
    fake.wins.append(W(61, "explorer", "Downloads"))
    res = call("apps.force_quit", {"target": "explorer"})
    assert not res.ok and "Windows" in res.error and fake.calls == []
    res = call("apps.force_quit", {"target": "python"})
    assert not res.ok and fake.calls == []


def test_switch_to_activates_the_front_most_match(fake):
    res = call("apps.switch_to", {"target": "chrome"})
    assert res.ok and fake.calls == [("activate", 11)]
    res = call("apps.switch_to", {"target": "nothing like this"})
    assert not res.ok and "nothing like this" in res.error
    res = call("apps.switch_to", {"target": "Voxling"})
    assert not res.ok and len(fake.calls) == 1


# --------------------------------------------------------------------------- list / front


def test_list_windows_and_running_apps(fake):
    fake.states[12] = "minimized"
    res = call("apps.list")
    assert res.ok
    ids = [w["id"] for w in res.data["windows"]]
    assert 1 not in ids and ids == [11, 21, 12, 31, 41, 51]
    chrome2 = next(w for w in res.data["windows"] if w["id"] == 12)
    assert chrome2["state"] == "minimized" and chrome2["display"] == 2
    assert next(w for w in res.data["windows"] if w["id"] == 41)["admin"] is True
    assert {"app": "chrome", "windows": 2} in res.data["apps"]
    assert "6 window(s)" in res.summary and fake.calls == []


def test_list_shortens_titles(fake):
    fake.wins = [W(70, "chrome", "A very long title " * 20)]
    res = call("apps.list")
    assert len(res.data["windows"][0]["title"]) == apps.TITLE_CHARS


def test_front(fake):
    res = call("apps.front")
    assert res.ok and res.data["app"] == "notepad" and res.data["id"] == 21
    fake.front = None
    assert call("apps.front").data == {}


# --------------------------------------------------------------------------- desktop and window state


def test_show_desktop_and_undo(fake):
    fake.states[31] = "minimized"
    res = call("apps.show_desktop")
    minimised = [c[1] for c in fake.calls if c[0] == "show" and c[2] == "minimize"]
    assert res.ok and minimised == [11, 21, 12, 51]  # not Voxling's, not the admin one, not already minimised
    res = call("apps.show_desktop", {"undo": True})
    shown = [c[1] for c in fake.calls if c[0] == "show" and c[2] == "show"]
    assert res.ok and shown == [51, 12, 21, 11] and res.data["restored"] == 4


@pytest.mark.parametrize("state, placement", [("minimize", "minimized"), ("maximize", "maximized"),
                                              ("restore", "normal")])
def test_window_state(fake, state, placement):
    res = call("apps.window_state", {"target": "notepad", "state": state})
    assert res.ok and fake.calls == [("show", 21, state)] and fake.placement(21) == placement


def test_window_state_defaults_to_the_front_window(fake):
    res = call("apps.window_state", {"state": "maximize"})
    assert res.ok and fake.calls == [("show", 21, "maximize")]


# --------------------------------------------------------------------------- arranging


def test_arrange_to_a_half_of_the_current_display(fake):
    res = call("apps.arrange", {"target": "notepad", "position": "left"})
    assert res.ok and fake.calls == [("move", 21, (0, 0, 1280, 1400), True)]
    res = call("apps.arrange", {"target": "weather report", "position": "top_right"})
    assert res.ok and fake.calls[-1] == ("move", 12, (-960, 0, 960, 520), True)  # its own display: the left one


def test_arrange_to_a_chosen_display(fake):
    res = call("apps.arrange", {"target": "notepad", "position": "bottom_right", "display": "2"})
    assert res.ok and fake.calls == [("move", 21, (-960, 520, 960, 520), True)] and res.data["display"] == 2
    res = call("apps.arrange", {"target": "notepad", "position": "left", "display": "kitchen"})
    assert not res.ok and len(fake.calls) == 1


def test_arrange_refuses_admin_and_own_windows(fake):
    res = call("apps.arrange", {"target": "registry editor", "position": "left"})
    assert not res.ok and fake.calls == []
    fake.front = OWN
    res = call("apps.arrange", {"position": "left"})
    assert not res.ok and fake.calls == []


def test_snap_side_by_side(fake):
    res = call("apps.snap_side_by_side", {"left": "notepad", "right": "word"})
    assert res.ok
    assert fake.calls == [("move", 21, (0, 0, 1280, 1400), True), ("move", 31, (1280, 0, 1280, 1400), True)]


def test_snap_two_windows_of_one_app(fake):
    res = call("apps.snap_side_by_side", {"left": "chrome", "right": "chrome", "display": "primary"})
    assert res.ok and [c[1] for c in fake.calls] == [11, 12]


def test_move_to_another_display_keeps_proportions(fake):
    fake.frames[12] = (-1920 + 480, 260, 960, 520)
    res = call("apps.move_to_display", {"target": "weather report"})  # "next" by default
    assert res.ok and fake.calls == [("move", 12, (640, 350, 1280, 700), True)] and res.data["display"] == 1


def test_move_a_maximised_window_keeps_it_maximised(fake):
    fake.states[31] = "maximized"
    res = call("apps.move_to_display", {"target": "word", "display": "left"})
    assert res.ok
    assert fake.calls[0][0] == "move" and screen_of(fake.calls[0][2], [MAIN, LEFT]) is LEFT
    assert fake.calls[1] == ("show", 31, "maximize")


def test_move_to_the_same_display_does_nothing(fake):
    res = call("apps.move_to_display", {"target": "notepad", "display": "primary"})
    assert res.ok and "already" in res.summary and fake.calls == []


def test_keep_on_top(fake):
    res = call("apps.keep_on_top", {"target": "calculator"})
    assert res.ok and fake.calls == [("topmost", 51, True)] and fake.is_topmost(51)
    res = call("apps.keep_on_top", {"target": "calculator", "on": False})
    assert res.ok and fake.calls[-1] == ("topmost", 51, False) and not fake.is_topmost(51)


def test_window_skills_are_safe_and_describe_themselves():
    for name in ("apps.switch_to", "apps.list", "apps.front", "apps.show_desktop", "apps.window_state",
                 "apps.arrange", "apps.snap_side_by_side", "apps.move_to_display", "apps.keep_on_top", "apps.close"):
        assert risk(name, {"target": "chrome"}).level == "safe", name
    d = REGISTRY["apps.arrange"].describe({"target": "chrome", "position": "top_left"})
    assert "chrome" in d and "top-left quarter" in d
    assert "the front window" in REGISTRY["apps.close"].describe({})


def test_errors_from_the_backend_become_plain_sentences(fake, caplog):
    def boom(*_a, **_k):
        raise RuntimeError("SECRET TITLE")

    fake.move = boom
    res = call("apps.arrange", {"target": "notepad", "position": "left"})
    assert not res.ok and res.error and "SECRET TITLE" not in caplog.text

    def mine(*_a, **_k):
        raise apps.OwnWindowError()

    fake.move = mine
    res = call("apps.arrange", {"target": "notepad", "position": "left"})
    assert not res.ok and "own windows" in res.error


# --------------------------------------------------------------------------- the Windows backend, live, on Voxling's own test window


class Win32Fixture:
    """tests/fixture_app.py --win32 --ghost: Voxling's own small window, near-transparent, never activated."""

    def __init__(self, folder: Path, lifetime: float = 40.0) -> None:
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        width, height = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        x, y = max(0, width - 420), max(0, height - 700)
        self.state_path = folder / f"apps-fixture-{os.getpid()}-{time.monotonic_ns()}.json"
        self.process = subprocess.Popen(
            [sys.executable, str(FIXTURE), "--state", str(self.state_path), "--x", str(x), "--y", str(y),
             "--lifetime", str(lifetime), "--win32", "--ghost"],
            stdin=subprocess.DEVNULL,
            env={k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"},
        )
        deadline = time.monotonic() + 20
        self.hwnd = 0
        while time.monotonic() < deadline:
            try:
                state = json.loads(self.state_path.read_text(encoding="utf-8"))
                if state.get("ready"):
                    self.hwnd, self.pid = int(state["hwnd"]), int(state["pid"])
                    break
            except (OSError, ValueError):
                pass
            if self.process.poll() is not None:
                break
            time.sleep(0.05)
        if not self.hwnd:
            self.close()
            raise AssertionError("the fixture window did not start")
        time.sleep(0.2)

    def close(self) -> None:
        try:
            Path(str(self.state_path) + ".quit").write_text("quit", encoding="utf-8")
            try:
                self.process.wait(6)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(5)
        finally:
            for suffix in ("", ".quit", ".tmp"):
                try:
                    os.remove(str(self.state_path) + suffix)
                except OSError:
                    pass


@pytest.fixture
def real_backend(monkeypatch):
    monkeypatch.undo()  # the real class is needed here; it is used directly, never through a skill
    from voxling.skills.apps import WindowsAppsBackend
    from voxling.win.shell import WindowsShell

    class NoActivateShell(WindowsShell):
        def activate(self, hwnd):
            raise AssertionError("live tests must not activate windows")

        def open(self, *a, **k):
            raise AssertionError("live tests must not open apps")

        def _launch(self, *a, **k):
            raise AssertionError("live tests must not open apps")

    return WindowsAppsBackend(NoActivateShell(warm_index=False))


@windows_only
@pytest.mark.desktop
def test_live_listing_reads_only_and_never_lists_voxling(real_backend):
    wins = real_backend.windows()
    assert all(not w.own and w.pid != ME for w in wins)
    front = real_backend.foreground()
    assert front is None or not front.own
    screens = real_backend.screens()
    assert screens and screens[0].primary and all(s.work[2] > 0 and s.work[3] > 0 for s in screens)


@windows_only
@pytest.mark.desktop
def test_live_fixture_window_move_topmost_minimise_close(real_backend, tmp_path):
    fx = Win32Fixture(tmp_path)
    b = real_backend
    try:
        info = b.window_info(fx.hwnd)
        assert info is not None and not info.own and info.pid == fx.pid
        assert fx.hwnd not in [w.hwnd for w in b.windows()]  # a tool window: not what Alt+Tab shows
        primary = next(s for s in b.screens() if s.primary)
        wx, wy, ww, wh = primary.work
        target = (wx + ww - 360, wy + wh - 320, 340, 300)  # the bottom-right corner, where it already is
        assert b.move(fx.hwnd, target)
        got = b.frame_rect(fx.hwnd)
        assert all(abs(a - t) <= 2 for a, t in zip(got, target)), (got, target)
        assert b.set_topmost(fx.hwnd, True) and b.is_topmost(fx.hwnd)
        assert b.set_topmost(fx.hwnd, False) and not b.is_topmost(fx.hwnd)
        assert b.show(fx.hwnd, "minimize") and b.placement(fx.hwnd) == "minimized"
        assert b.move(fx.hwnd, target) and b.placement(fx.hwnd) == "normal"  # restored without activation
        assert b.close(fx.hwnd)
        fx.process.wait(6)  # the polite close made the fixture exit by itself
        assert not b.is_window(fx.hwnd)
    finally:
        fx.close()


@windows_only
def test_live_backend_refuses_voxlings_own_windows(real_backend):
    import ctypes

    from voxling.skills.apps import OwnWindowError

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.CreateWindowExW.restype = ctypes.c_void_p
    user32.CreateWindowExW.argtypes = [ctypes.c_uint32, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                                       ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    user32.DestroyWindow.argtypes = [ctypes.c_void_p]
    hwnd = user32.CreateWindowExW(0, "STATIC", "voxling-own-probe", 0, 0, 0, 10, 10, None, None, None, None)
    assert hwnd  # a hidden window of this process: one of "Voxling's own"
    try:
        for act in (lambda: real_backend.close(hwnd), lambda: real_backend.move(hwnd, (0, 0, 50, 50)),
                    lambda: real_backend.set_topmost(hwnd, True), lambda: real_backend.show(hwnd, "minimize")):
            with pytest.raises(OwnWindowError):
                act()
        with pytest.raises(OwnWindowError):
            real_backend.terminate(ME)
    finally:
        user32.DestroyWindow(hwnd)
