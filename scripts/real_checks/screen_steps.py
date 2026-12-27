"""Real-app check: how Voxling's on-screen worker finds and presses things in everyday Windows apps, on the user's own PC.

    python scripts/real_checks/screen_steps.py                       # prints what it would do; touches nothing
    python scripts/real_checks/screen_steps.py --real                # runs it: only while the user is away
    python scripts/real_checks/screen_steps.py --real --only notepad,paint --out result.json

It runs the real screen worker (its look, its list of controls, its safety gate, its wait for the window) in six apps, one
after the other (Calculator and Settings twice). The screen model is not asked: fixed rules say which control comes next (``Walk``), so a run makes **no
paid call** and sends nothing anywhere. What it tells is where the local time of a step goes in real apps, how a control was
found (in the list, out of view, or after scrolling), and which steps failed. It does not tell how well the model chooses.

What it does in each app (``APPS``) is in ``PLAN``, which it prints without ``--real``.

The user's limits, and how they are kept:

* **Only while the user is away** (``Presence``): it does not start when the PC is locked, when a full-screen app or a
  presentation is on, or when the mouse or the keyboard was touched in the last two minutes. It looks again before every
  look and every press; at the first touch it stops, and only closes what it opened. An input that Windows itself makes for
  one of the check's presses is not taken for a touch (``Presence`` says how it is told; ``own_inputs`` counts them).
* **No mouse and no keyboard.** The worker runs in the Background mode, which may never ask for them, and its input is
  ``NoHands``, which refuses. A press goes through the app's accessibility, to one control. (For an old menu Windows may
  turn that press into a click of its own, and put the pointer back.)
* **Only its own windows** (``Hands``): Notepad, Calculator, Paint, File Explorer and Settings are used in a window that was
  not there before. A Settings window that is open already is the user's: that part is not run. Teams is the one app used as
  it is found, and it is never started or closed.
* **Only the controls a step names.** Every other press is refused here, whatever the worker wanted (``refused`` counts
  them). Nothing called Send, Save, Delete, Rename or Reset is in a list, so none can be pressed.
* **Only made-up things.** In Notepad one line of its own, taken out again before the window is closed: nothing is saved. In
  Documents one folder "Voxling test <code>" with empty folders in it, removed one by one at the end; a folder that is not
  empty is never removed, and nothing in it is looked for but by the names made here.
* **Every picture and name stays in memory.** The result has the check's own words, counts, kinds and seconds: no window
  title, no name of a control or a file of the user's, no text of a window. Before each picture the window in front is
  looked at: is it another one, no picture is made and the run ends.
* It ends within three minutes, whatever a step is doing. pytest never collects it, and it refuses to run under pytest.

Voxling's own data is not used: ``VOXLING_HOME`` is a temporary folder for the run.
``tests/test_real_check_screen_steps.py`` tries the guards on made-up windows."""
from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]

IDLE_S = 120.0  # nobody touched the PC for so long: the user is away
BUDGET_S = 140.0  # no app starts after this
HARD_S = 175.0  # the process ends here, whatever it is doing
APP_S = 40.0  # the most one app may take
OPEN_S = 12.0  # so long a window may take to show
CLOSE_S = 5.0
REPLIES = 10  # the most turns of one app
THINK_S = 1.0  # before the played model says "finished": the real one needs 3 to 6 s, in which a slow app gets done
SCROLLS = 5  # looking for a control that is not listed
ROWS = 60  # made-up folders
LINE = "Voxling test line. It is not saved."
OWN_MS = 300  # an input that Windows makes for a press can come so long after the press has returned
TICK_MS = 32  # Windows' ms count goes in steps of up to 16
AWAY = "the user is back (the mouse or the keyboard was touched)"
MOVED = "the mouse pointer moved while the check pressed something: the user may be back"
OTHER = "another window came to the front"
NAMES = ("notepad", "calculator", "paint", "settings", "explorer", "sum", "display", "teams")

PLAN = f"""Without --real nothing is touched. With --real, only while nobody uses the PC (no touch for {IDLE_S:.0f} s, not
locked, nothing full screen), within three minutes, with no mouse, no keyboard and no paid call:

  notepad     opens a new Notepad; puts one line in it; presses Help, About Notepad and that box's OK; takes the line
              out again and closes the window. Nothing is saved.
  calculator  opens a new Calculator; presses 5, +, 7 and =; reads whether it shows 12; closes it.
  paint       opens a new Paint with its empty picture; presses its View tab, then Zoom in; closes it. Nothing is drawn
              or saved.
  explorer    makes a folder "Voxling test <code>" in Documents with {ROWS} empty folders in it; opens it in a new File
              Explorer window; finds and opens one of them that is far down; closes the window; removes the empty folders
              one by one. (Windows may go on naming the folder in Explorer's list of recent folders.)
  settings    opens Windows Settings; presses System, then About; reads that the page shows; closes it. No setting is
              changed. When Settings is open already, this part is not run.
  sum         a new Calculator once more, with a job Voxling works out on the keys without a model ("5 plus 7"); closes it.
  display     opens Windows Settings at its Display page, which is long; finds "Advanced display settings" further down,
              presses it and reads that its page shows; closes it. No setting is changed. Not run when Settings is open.
  teams       only when Teams is running, with one window that is not minimised: presses its Calendar button and reads
              whether a calendar shows. No event, chat or mail is opened. Teams is left on its calendar, not on the view
              it had. When a form of an event is open in it, this part is not run.

It stops at the first touch of the mouse or the keyboard. The window that was in front is brought to the front again at the
end. The result is a JSON file (--out): seconds, counts and kinds, with no text from the screen. What could not be closed
or removed is named in "left_open".
"""


class Stop(Exception):
    """The run has to end now: the user is back, or another window came up."""


@dataclass
class Press:
    """One step: a control by its names or its own id, and what is done with it."""

    names: tuple[str, ...]
    ids: tuple[str, ...] = ()
    action: str = "invoke"  # "press": whichever of invoke, select, expand it has
    text: str = ""
    label: str = ""  # what the result calls it
    roles: tuple[str, ...] = ()  # only a control of these kinds

    def fits(self, e: Any) -> bool:
        name = plain(e.name)
        if self.roles and e.role not in self.roles:
            return False
        return bool(name) and name in {plain(n) for n in self.names} or bool(e.automation_id) and e.automation_id in self.ids


@dataclass
class App:
    say: str  # the job, as a user says it
    steps: tuple[Press, ...]
    open: tuple[str, ...]  # the program and what it is given; () = never started
    windows: tuple[str, ...]  # classes its window can have
    titles: tuple[str, ...] = ()  # for a class that many apps share
    alone: bool = False  # one window for the whole PC: when it is open already it is the user's
    shows: Callable[[Any], dict[str, bool]] = field(default=dict)  # the signs that it worked: one is enough


def plain(name: Any) -> str:
    """A control's name without its shortcut and its marks, to compare."""
    text = re.sub(r"\s*\((?:ctrl|alt|shift)[^)]*\)|\t.*$", "", " ".join(str(name or "").split()), flags=re.I)
    return text.replace("&", "").rstrip(".\u2026 ").casefold()


def _names(table: Any) -> list[str]:
    return [plain(e.name) for e in (table.elements if table is not None else ())]


def _calculated(table: Any) -> dict[str, bool]:
    """The display is a text, and of a text a look keeps no id (the third real run looked for one, 27 Dec 2026)."""
    texts = [plain(e.name) for e in (table.elements if table is not None else ()) if e.role == "text"]
    return {"display": "display is 12" in texts, "a text with 12": any(re.search(r"(?<![\d.,])12(?![\d.,])", t) for t in texts)}


def _written(table: Any) -> dict[str, bool]:
    return {"the line": any(e.role in ("field", "document") and LINE in str(e.value or "")
                            for e in (table.elements if table is not None else ()))}


def _opened(table: Any, row: str) -> dict[str, bool]:
    """In the window's title, or in what names its place (the address bar), which holds the folder only once it is open."""
    title = plain(table.window.title) if table is not None and table.window is not None else ""
    place = [n for n in ([plain(e.name) for e in table.elements if e.role not in ("row", "listitem", "cell", "text", "field")]
                         if table is not None else [])]
    return {"title": plain(row) in title, "place": any(n == plain(row) or n.endswith("\\" + plain(row)) for n in place)}


def _some(table: Any, *names: str) -> dict[str, bool]:
    return {"a control of it": any(n in names for n in _names(table))}


def apps(folder: Path | None, row: str) -> dict[str, App]:
    P = Press
    return {
        "notepad": App("Write a test line and open About Notepad.", (
            P(("Text Editor", "Text editor"), ("15",), "set_value", LINE, "the text"), P(("Help",), (), "press", "", "Help"),
            P(("About Notepad",), (), "press", "", "About Notepad"), P(("OK",), (), "press", "", "OK")),
            ("notepad.exe",), ("Notepad",), shows=_written),
        "calculator": App("Work out five plus seven in the calculator.", (
            P(("Five",), ("num5Button",), label="5"), P(("Plus",), ("plusButton",), label="+"),
            P(("Seven",), ("num7Button",), label="7"), P(("Equals",), ("equalButton",), label="=")),
            ("calc.exe",), ("ApplicationFrameWindow",), ("Calculator",), shows=_calculated),
        "paint": App("Show the View tab and zoom in.", (
            P(("View",), (), "press", "", "View"), P(("Zoom in",), (), "press", "", "Zoom in")),
            ("mspaint.exe",), ("MSPaintApp",), shows=lambda t: {"200%": any("200%" in n for n in _names(t))}),
        "explorer": App(f"Open the folder {row}.", (P((row,), (), "open", "", "a folder far down"),),
                        ("explorer.exe", str(folder or "")), ("CabinetWClass",), (folder.name,) if folder else (),
                        shows=lambda t: _opened(t, row)),
        "settings": App("Open System and then About.", (
            P(("System", "System - Display, sound, notifications, power"), (), "press", "", "System"),
            P(("About",), (), "press", "", "About")),
            ("explorer.exe", "ms-settings:"), ("ApplicationFrameWindow",), ("Settings",), alone=True,
            shows=lambda t: _some(t, "device specifications", "windows specifications", "device name")),
        "sum": App("Work out 5 plus 7 in the calculator.", (
            P(("Five",), ("num5Button",), label="5"), P(("Plus",), ("plusButton",), label="+"),
            P(("Seven",), ("num7Button",), label="7"), P(("Equals",), ("equalButton",), label="=")),
            ("calc.exe",), ("ApplicationFrameWindow",), ("Calculator",), shows=_calculated),
        "display": App("Open Advanced display settings.", (
            P(("Advanced display settings", "Advanced display"), (), "press", "", "Advanced display settings"),),
            ("explorer.exe", "ms-settings:display"), ("ApplicationFrameWindow",), ("Settings",), alone=True,
            shows=lambda t: _some(t, "display information", "choose display", "refresh rate")),
        "teams": App("Open the calendar.", (
            P(("Calendar",), (), "press", "", "Calendar", ("button", "tab")),), (), ("TeamsWebView",),
                     shows=lambda t: _some(t, "new event", "new meeting", "work week", "today", "meet now")),
    }


# --------------------------------------------------------------------------- Windows, in one place (tests put their own here)


class Win:
    """The few calls to Windows the check makes itself."""

    def __init__(self) -> None:
        from ctypes import wintypes

        from voxling.win.dpi import ensure_dpi_aware

        ensure_dpi_aware()  # before the pointer's place is noted: its numbers change with it
        self.u, self.k = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32")
        self.s, self.w = ctypes.WinDLL("shell32"), ctypes.WinDLL("wtsapi32")
        self.t = wintypes
        for name in ("GetAncestor", "GetForegroundWindow"):
            getattr(self.u, name).restype = wintypes.HWND
        self.u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        self.u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        for name in ("IsWindow", "IsWindowVisible", "IsIconic"):
            getattr(self.u, name).argtypes = [wintypes.HWND]
        self.k.GetTickCount.restype = wintypes.DWORD

    def last_input(self) -> int:
        """The moment (Windows' own ms count) of the last touch of the mouse or the keyboard."""
        class Info(ctypes.Structure):
            _fields_ = [("size", ctypes.c_uint), ("time", ctypes.c_uint)]

        info = Info(ctypes.sizeof(Info), 0)
        if not self.u.GetLastInputInfo(ctypes.byref(info)):
            raise Stop("Windows does not say when the PC was last used")
        return int(info.time)

    def now(self) -> int:
        """Windows' own ms count, the one ``last_input`` is given in."""
        return int(self.k.GetTickCount())

    def pointer(self) -> tuple[int, int]:
        at = self.t.POINT()
        if not self.u.GetPhysicalCursorPos(ctypes.byref(at)):  # the same numbers whatever the display scaling
            raise Stop("Windows does not say where the mouse pointer is")
        return at.x, at.y

    def idle_s(self) -> float:
        return ((self.now() - self.last_input()) & 0xFFFFFFFF) / 1000.0

    def locked(self) -> bool:
        """The input goes to another desktop than this one (the lock screen, a question of Windows as administrator)."""
        self.u.OpenInputDesktop.restype = self.t.HANDLE
        self.u.OpenInputDesktop.argtypes = [self.t.DWORD, self.t.BOOL, self.t.DWORD]
        self.u.CloseDesktop.argtypes = [self.t.HANDLE]
        self.u.GetUserObjectInformationW.argtypes = [self.t.HANDLE, ctypes.c_int, ctypes.c_void_p, self.t.DWORD,
                                                     ctypes.POINTER(self.t.DWORD)]
        desk = self.u.OpenInputDesktop(0, False, 1)
        if not desk:
            return True
        try:
            name, need = ctypes.create_unicode_buffer(64), self.t.DWORD()
            ok = self.u.GetUserObjectInformationW(desk, 2, name, ctypes.sizeof(name), ctypes.byref(need))
            return not ok or name.value.lower() != "default"
        finally:
            self.u.CloseDesktop(desk)

    def busy_screen(self) -> bool:
        """A full-screen app, a game or a presentation (a film is watched without a touch)."""
        state = ctypes.c_int(0)
        return self.s.SHQueryUserNotificationState(ctypes.byref(state)) != 0 or state.value in (2, 3, 4)

    def front(self) -> int:
        return int(self.u.GetForegroundWindow() or 0)

    def main_of(self, hwnd: int) -> int:
        """The window that ``hwnd`` belongs to in the end: a dialog's or a menu's is the app's own."""
        return int(self.u.GetAncestor(int(hwnd or 0), 3) or 0)  # GA_ROOTOWNER

    def owned(self, main: int) -> list[int]:
        from voxling.win.uia import _w32

        return [int(h) for h in _w32().owned_popups(main)]

    def windows(self) -> dict[int, tuple[str, str]]:
        """Every window a person can see now: its class and its title."""
        from voxling.win.uia import _w32

        w32, found = _w32(), {}
        proto = ctypes.WINFUNCTYPE(ctypes.c_bool, self.t.HWND, self.t.LPARAM)

        def add(hwnd: int, _more: int) -> bool:
            if hwnd and self.u.IsWindowVisible(hwnd) and not w32.is_cloaked(hwnd):
                found[int(hwnd)] = (w32.class_name(hwnd), w32.title(hwnd))
            return True

        self.u.EnumWindows(proto(add), 0)
        return found

    def there(self, hwnd: int) -> bool:
        return bool(self.u.IsWindow(hwnd)) and bool(self.u.IsWindowVisible(hwnd))

    def minimised(self, hwnd: int) -> bool:
        return bool(self.u.IsIconic(hwnd))

    def close(self, hwnd: int) -> None:
        self.u.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE: as its own X; the app may still ask

    def start(self, command: tuple[str, ...]) -> None:
        subprocess.Popen(list(command), close_fds=True)

    def documents(self) -> Path:
        from voxling.skills.base import _windows_known_folder

        found = _windows_known_folder("documents") or _windows_known_folder("Documents")
        if found is None or not found.is_dir():
            raise RuntimeError("the Documents folder was not found")
        return found


class Presence:
    """Is the user away, still?

    Some presses of the check's own count as a touch for Windows: it sends a click itself when an old menu is pressed
    through accessibility, and bringing a window to the front sends an empty event (first real run, 27 Dec 2026: the Help menu
    of Notepad ended it). So an input is taken for the check's own when Windows dates it within one of the check's acts, or
    ``OWN_MS`` after it, and the pointer is where it was: such a click is put back. Every other input is the user's. What
    can't be told: a key pressed in that very moment, and never again; the next key or any move of the mouse ends the run."""

    def __init__(self, win: Any, idle_s: float = IDLE_S) -> None:
        self.win, self.idle_s = win, idle_s
        self.last = 0
        self.pointer: Any = None  # where it was when the run began
        self.began: int | None = None  # the check's last act, in Windows' ms: its start...
        self.ended: int | None = None  # ...and its end (None = still under way)
        self.own_inputs = 0  # how often Windows counted one of the check's acts as a touch

    def why_not(self) -> str:
        """Why the check may not start; "" = nobody is there."""
        if self.win.locked():
            return "the PC is locked"
        if self.win.busy_screen():
            return "a full-screen app or a presentation is on"
        idle = self.win.idle_s()
        if idle < self.idle_s:
            return f"the PC was used {idle:.0f} s ago ({self.idle_s:.0f} s without a touch are needed)"
        self.last, self.pointer = self.win.last_input(), self.win.pointer()
        return ""

    def _by_the_check(self, at: int) -> bool:
        """Does Windows date this input within the check's last act?"""
        if self.began is None:
            return False
        end = self.win.now() if self.ended is None else (self.ended + OWN_MS) & 0xFFFFFFFF
        start = (self.began - TICK_MS) & 0xFFFFFFFF
        return (at - start) & 0xFFFFFFFF <= (end - start) & 0xFFFFFFFF  # the count starts again at 0 after 49 days

    def _pointer_moved(self) -> bool:
        for _ in range(6):  # Windows puts it back a moment after such a click
            if self.win.pointer() == self.pointer:
                return False
            time.sleep(0.05)
        return True

    def look(self) -> None:
        at = self.win.last_input()
        if at != self.last:
            if not self._by_the_check(at):
                raise Stop(AWAY)
            if self._pointer_moved():
                raise Stop(MOVED)
            self.last = at
            self.own_inputs += 1
        if self.win.locked():
            raise Stop("the PC was locked")

    def own(self, act: Callable[[], Any]) -> Any:
        """One act of the check: what Windows counts as a touch while it lasts, or right after it, is not the user's."""
        self.look()
        self.began, self.ended = self.win.now(), None
        try:
            return act()
        finally:
            self.ended = self.win.now()


# --------------------------------------------------------------------------- what stands between the worker and the PC


class NoHands:
    """The mouse and the keyboard, for a run that has neither."""

    def __init__(self) -> None:
        self.refused = 0

    def post(self, events: Any) -> None:
        self.refused += 1
        raise Stop("the worker wanted the mouse or the keyboard")

    def release_all(self) -> None:
        pass

    def held(self) -> tuple:
        return ()


class NoMonitor:
    paused = False

    def healthy(self) -> bool:
        return False  # without it no step may take the mouse

    def probe(self) -> bool:
        return False

    def held_modifiers(self) -> frozenset:
        return frozenset()

    def __getattr__(self, _name: str) -> Any:
        return lambda *a, **k: None


class Guard:
    """What is let through now: one window of the check, and the presses of one app."""

    def __init__(self, win: Any, presence: Presence) -> None:
        self.win, self.presence = win, presence
        self.main = 0
        self.steps: tuple[Press, ...] = ()
        self.refused: Counter = Counter()
        self.stopped = ""
        self.over = False  # the app's time is up: nothing that comes late goes through

    def ours(self, hwnd: int) -> bool:
        return bool(self.main and hwnd) and (hwnd == self.main or self.win.main_of(hwnd) == self.main
                                             or hwnd in self.win.owned(self.main))

    def look(self) -> None:
        """Before every picture and every reading. A ``Stop`` stays: whatever swallows it, the next one ends it too."""
        if self.stopped:
            raise Stop(self.stopped)
        try:
            if self.over:
                raise Stop("its time was up")
            self.presence.look()
            if not self.ours(self.win.front()):
                raise Stop(OTHER)
        except Stop as exc:
            self.stopped = str(exc)
            raise

    def lets(self, element: Any, action: str, text: str) -> str:
        """Why a press is refused; "" = it is one of the app's own steps."""
        ref = getattr(element, "ref", None)
        if not self.ours(int(getattr(ref, "hwnd", 0) or 0)):
            return "a control of another window"
        if element.secure:
            return "a password field"
        if action == "scroll":
            return ""
        for step in self.steps:
            if step.fits(element):
                if action == "set_value":
                    return "" if step.action == "set_value" and text in (step.text, "") else "a text that is not the check's own"
                if step.action != "set_value" and action in ("invoke", "select", "expand"):
                    return ""
        return "a control that is in no step"


class Hands:
    """The controls, for reading; and for the presses the guard lets through. Whatever is not named here is not there."""

    def __init__(self, real: Any, guard: Guard) -> None:
        self.real, self.guard = real, guard
        self.reads: list[float] = []
        self.sizes: list[int] = []
        self.last: Any = None

    def snapshot(self, frame: Any, hwnd: int | None = None, *, limit: int = 160) -> Any:
        self.guard.look()
        if not self.guard.ours(int(hwnd or 0)):
            raise Stop(OTHER)
        began = time.perf_counter()
        self.last = self.real.snapshot(frame, hwnd, limit=limit)
        self.reads.append(time.perf_counter() - began)
        self.sizes.append(len(self.last.elements) if self.last is not None else 0)
        return self.last

    def named(self, frame: Any, hwnd: int, words: Any, limit: int = 8) -> Any:
        self.guard.look()
        return self.real.named(frame, hwnd, words, limit) if self.guard.ours(int(hwnd or 0)) else []

    def focused_element(self, *a: Any, **k: Any) -> Any:
        self.guard.look()
        return self.real.focused_element(*a, **k)

    def is_current(self, element: Any) -> bool:
        self.guard.look()
        return self.real.is_current(element)

    def act(self, element: Any, action: str, text: str = "") -> Any:
        from voxling.core.types import ActionResult

        self.guard.look()
        why = self.guard.lets(element, action, text)
        if why:
            self.guard.refused[why] += 1
            return ActionResult(False, error="refused", detail=why)
        return self.guard.presence.own(lambda: self.real.act(element, action, text))


class Eyes:
    """The capture: a picture only of the check's own window."""

    def __init__(self, real: Any, guard: Guard) -> None:
        self.real, self.guard = real, guard
        self.changes: Counter = Counter()  # what the waits for the window heard: "yes", "no", or "cannot tell"

    def wait_change(self, *a: Any, **k: Any) -> Any:
        got = self.real.wait_change(*a, **k)
        self.changes["cannot tell" if got is None else "yes" if got else "no"] += 1
        return got

    def grab(self, *a: Any, **k: Any) -> Any:
        self.guard.look()
        return self.real.grab(*a, **k)

    def grab_image(self, *a: Any, **k: Any) -> Any:
        self.guard.look()
        return self.real.grab_image(*a, **k)

    def __getattr__(self, name: str) -> Any:
        if name not in ("displays", "display_at", "cursor_pos"):
            raise AttributeError(name)
        return getattr(self.real, name)


class Front:
    """The shell: which window is in front. It starts nothing."""

    def __init__(self, real: Any, guard: Guard) -> None:
        self.real, self.guard = real, guard

    def foreground(self) -> Any:
        self.guard.look()
        return self.real.foreground()

    def is_foreground(self, hwnd: int) -> bool:
        return self.guard.win.front() == hwnd

    def window_info(self, hwnd: int) -> Any:
        return self.real.window_info(hwnd) if self.guard.ours(hwnd) else None

    def window_at(self, x: int, y: int) -> Any:
        return self.real.window_at(x, y)

    def what_opens(self, window: Any, how: str, texts: tuple[str, ...]) -> Any:
        """Is the row that a step opens a folder, a document or a program? Without this the gate can't tell and asks, which it
        does not do for a user's folder (second real run, 27 Dec 2026). It only reads, and only the check's own window."""
        return self.real.what_opens(window, how, texts) if self.guard.ours(int(getattr(window, "hwnd", 0) or 0)) else None

    def activate(self, hwnd: int) -> bool:
        return self.guard.win.front() == hwnd


class Quiet:
    """The app's own events: a question is counted and answered with no; nothing is shown."""

    def __init__(self) -> None:
        self.questions = 0
        self.about: list[str] = []  # what kind of question: never its words

    async def confirm(self, request: dict) -> bool:
        self.questions += 1
        self.about.append(f"{request.get('kind') or '?'}: {request.get('risk') or '?'}")
        return False

    def __getattr__(self, _name: str) -> Any:
        return lambda *a, **k: None


_LINE = re.compile(r'^(c\d+) (\w+) "([^"]*)"(.*)$', re.M)


class Walk:
    """The screen model, played by rules: the app's next steps that the list has, all in one reply; when the next one is not
    listed, a scroll. It reads the same list the model gets."""

    model, key, scale = "played", "", 0

    def __init__(self, app: App, hands: Hands) -> None:
        self.app, self.hands = app, hands
        self.at = 0  # the next of the app's steps (``did`` moves it on)
        self.replies, self.scrolls, self.tries = 0, 0, 0
        self.found: dict[int, str] = {}  # step -> how its control was found the last time

    def did(self, action: Any, ok: bool) -> None:
        if action.name == "control" and ok:
            self.at += 1

    async def next(self, text: str, pictures: list[Any]) -> Any:
        from voxling.brain.computer_use import Action, Turn

        def finish(success: bool, why: str) -> Any:
            return Turn(actions=[Action("finish", {"success": success, "summary": why})])

        self.replies += 1
        steps = self.app.steps
        if self.at >= len(steps):
            await asyncio.sleep(THINK_S)
            return finish(True, "Done.")
        table = self.hands.last
        known = {f"c{e.n}": e for e in (table.elements if table is not None else ())}
        actions = []
        for number in range(self.at, len(steps)):
            step = steps[number]
            wanted = {plain(n) for n in step.names}
            hit = next((m for m in _LINE.finditer(text) if (plain(m[3]) in wanted
                        and (not step.roles or m[2] in step.roles)) or (m[1] in known and known[m[1]].automation_id in step.ids)), None)
            if hit is None:
                break
            self.found[number] = "out of view" if " out of view" in hit[4] else "after scrolling" if self.scrolls else "listed"
            can = hit[4].rpartition("[")[2]
            act = step.action if step.action not in ("press", "open") else \
                next((a for a in ("invoke", "select", "expand") if a in can), "invoke")
            args = {"id": hit[1], "action": act}
            if step.text or step.action == "open":
                args["value"] = step.text or "open"
            actions.append(Action("control", args))
        if actions:
            self.tries += 1
            return Turn(actions=actions) if self.tries <= len(steps) + 2 else finish(False, "A press did not work.")
        self.scrolls += 1
        if self.scrolls > SCROLLS:
            return finish(False, "A control was not found.")
        p = pictures[0]
        return Turn(actions=[Action("scroll", {"x": p.width // 2, "y": p.height * 6 // 10, "direction": "down",
                                               "magnitude_in_pixels": p.height // 2})])


# --------------------------------------------------------------------------- the run


class Check:
    def __init__(self, win: Any, out: Path, only: tuple[str, ...], *, idle_s: float = IDLE_S) -> None:
        self.win, self.out, self.only = win, out, only
        self.presence = Presence(win, idle_s)
        self.code = secrets.token_hex(3).upper()
        self.folder: Path | None = None
        self.row = f"Voxling row {ROWS * 3 // 4}"
        self.began = time.monotonic()
        self.result: dict[str, Any] = {"check": "screen_steps", "paid_calls": 0, "apps": {}, "left_open": [], "stopped": ""}
        self.lock = threading.Lock()

    def write(self) -> None:
        with self.lock:
            self.out.parent.mkdir(parents=True, exist_ok=True)
            self.out.write_text(json.dumps(self.result, indent=1), encoding="utf-8")

    # -- made-up folders

    def make_folder(self) -> Path:
        folder = self.win.documents() / f"Voxling test {self.code}"
        folder.mkdir()  # one of that name that is there already is an error: it is not the check's
        self.folder = folder
        for i in range(1, ROWS + 1):
            (folder / f"Voxling row {i:02d}").mkdir()
        return folder

    def remove_folder(self) -> None:
        """Only what was made here, by name, and only what is empty: ``rmdir`` removes nothing else."""
        folder = self.folder
        if folder is None:
            return
        for path in [*(folder / f"Voxling row {i:02d}" for i in range(1, ROWS + 1)), folder]:
            for wait in (0.0, 0.3, 1.0):  # Explorer lets go of a folder a moment after its window is gone
                time.sleep(wait)
                try:
                    path.rmdir()
                    break
                except FileNotFoundError:
                    break
                except OSError:
                    continue
        if folder.exists():
            self.result["left_open"].append(f'the folder "{folder.name}" in Documents')
        self.folder = None

    # -- one app

    def _mine(self, app: App, windows: dict[int, tuple[str, str]]) -> list[int]:
        return [h for h, (kind, title) in windows.items()
                if kind in app.windows and (not app.titles or title in app.titles)]

    async def find(self, name: str, app: App) -> tuple[int, str]:
        """(the app's window, why there is none)."""
        there = self._mine(app, self.win.windows())
        if not app.open:
            if len(there) != 1:
                return 0, "not open" if not there else "more than one window"
            return (0, "minimised") if self.win.minimised(there[0]) else (there[0], "")
        if app.alone and there:
            return 0, "open already: it is the user's"
        self.presence.look()
        self.win.start(app.open)
        end = time.monotonic() + OPEN_S
        while time.monotonic() < end:
            await asyncio.sleep(0.25)
            self.presence.look()
            new = [h for h in self._mine(app, self.win.windows()) if h not in there]
            if len(new) > 1:
                self.result["left_open"].append(f"{name}: more than one new window, none was touched")
                return 0, "more than one new window"
            if new:
                await asyncio.sleep(1.0)  # its controls are still being made
                return new[0], ""
        self.result["left_open"].append(f"{name}: no window of it was known within {OPEN_S:.0f} s; it may have opened late")
        return 0, "no window showed"

    async def one(self, name: str, real: Any) -> dict[str, Any]:
        app = apps(self.make_folder() if name == "explorer" else None, self.row)[name]
        began = time.monotonic()
        hwnd, why = await self.find(name, app)
        if not hwnd:
            return {"state": "not run", "why": why}
        guard, before = Guard(self.win, self.presence), self.presence.own_inputs
        guard.main, guard.steps = hwnd, app.steps
        opened_s = round(time.monotonic() - began, 2)
        try:
            if not self.presence.own(lambda: real.shell.activate(hwnd)):
                return {"state": "not run", "why": "its window did not come to the front"}
            if name == "teams" and (why := _teams_busy(real.elements.snapshot(None, hwnd))):
                return {"state": "not run", "why": why}
            got = await self.work(name, app, guard, real)
            return {"opened_s": opened_s, "own_inputs": self.presence.own_inputs - before, **got}
        finally:
            guard.over = True
            if app.open:
                await asyncio.to_thread(self.shut, name, hwnd, real)

    async def work(self, name: str, app: App, guard: Guard, real: Any) -> dict[str, Any]:
        from voxling.brain.executor import Executor
        from voxling.brain.screen_worker import ScreenWorker
        from voxling.core.config import Settings
        from voxling.core.safety import SafetyGate

        settings = Settings()
        settings.mode, settings.drive_allowed, settings.drive_fallback = "background", False, "never"
        settings.history_enabled = settings.memory_enabled = settings.skills_enabled = False
        hands, eyes, shell, quiet = Hands(real.elements, guard), Eyes(real.capture, guard), Front(real.shell, guard), Quiet()
        nohands = NoHands()
        executor = Executor(settings=settings, capture=eyes, elements=hands, shell=shell, input_backend=nohands,
                            monitor=NoMonitor(), gate=SafetyGate(confirmations=True), events=quiet)
        walk = Walk(app, hands)

        ends: list[dict[str, Any]] = []
        last = [time.monotonic()]  # when the last step was done

        async def seen(_job: str, _before: Any, now: Any, _state: str) -> tuple[str, str]:
            signs = app.shows(now.table)
            ends.append({"said": "yes" if any(signs.values()) else "no", "after_s": round(time.monotonic() - last[0], 2),
                         "signs": signs})
            return ("yes", "") if any(signs.values()) else ("no", "it does not show")

        worker = ScreenWorker(executor=executor, capture=eyes, elements=hands, shell=shell, settings=settings, events=quiet,
                              client=walk, checker=seen, max_turns=REPLIES)
        steps: list[dict[str, Any]] = []
        do = worker.do

        async def spied(action: Any, shot: Any, ids: dict) -> Any:
            at, began = walk.at, time.perf_counter()
            got = await do(action, shot, ids)
            walk.did(action, bool(got[0].ok))
            last[0] = time.monotonic()
            steps.append({"step": app.steps[at].label if action.name == "control" and at < len(app.steps) else action.name,
                          "found": walk.found.get(at, "") if action.name == "control" else "",
                          "ok": bool(got[0].ok), "error": got[0].error or "", "act_s": round(time.perf_counter() - began, 3)})
            return got

        worker.do = spied  # type: ignore[method-assign]
        state, out = "raised", None
        try:
            out = await asyncio.wait_for(worker.run(app.say), APP_S)
            state = out.state
        except asyncio.TimeoutError:
            state = "too long"
        except Exception as exc:  # noqa: BLE001 - the kind of it only: its words may hold a name from the screen
            state = f"raised {type(exc).__name__}"
        if guard.stopped:
            state = "stopped"
        backend = getattr(real.capture, "backend", None)
        return {"state": state, "why": guard.stopped, "as_asked": state == "done", "steps": steps, "replies": walk.replies,
                "ended": out.ended if out is not None else "", "checked": out.checked if out is not None else "",
                "end_checks": ends, "changes": dict(eyes.changes), "capture": backend() if callable(backend) else "",
                "scrolls": walk.scrolls, "seconds": {k: round(v, 2) for k, v in worker.spent.items()},
                "read_s": [round(r, 3) for r in hands.reads], "controls": hands.sizes, "questions": quiet.questions, "asked_about": quiet.about,
                "refused": dict(guard.refused), "wanted_the_mouse": nohands.refused}

    def shut(self, name: str, hwnd: int, real: Any) -> None:
        """Close the window this run opened, also when the user is back. Notepad's own line is taken out first, so that it
        has nothing to ask about."""
        if name == "notepad":
            try:
                table = real.elements.snapshot(None, hwnd)
                box = next((e for e in table.elements if e.role in ("field", "document") and str(e.value or "") == LINE), None)
                if box is not None:
                    real.elements.act(box, "set_value", "")
            except Exception:  # noqa: BLE001 - then it asks, and is left open
                pass
        self.win.close(hwnd)
        end = time.monotonic() + CLOSE_S
        while self.win.there(hwnd) and time.monotonic() < end:
            time.sleep(0.1)
        if self.win.there(hwnd):
            self.result["left_open"].append(f"{name}: its window (nothing in it is the user's; close it without saving)")

    # -- all of them

    async def run(self, make: Callable[[], Any]) -> int:
        why = self.presence.why_not()
        if why:
            self.result["stopped"] = f"not started: {why}"
            self.write()
            return 3
        was = self.win.front()
        real = make()
        try:
            for name in self.only:
                if time.monotonic() - self.began > BUDGET_S:
                    self.result["apps"][name] = {"state": "not run", "why": "the time was up"}
                    continue
                try:
                    self.presence.look()
                    got = await self.one(name, real)
                except Stop as exc:
                    got = {"state": "stopped", "why": str(exc)}
                except Exception as exc:  # noqa: BLE001
                    got = {"state": f"raised {type(exc).__name__}"}
                finally:
                    if name == "explorer":
                        await asyncio.to_thread(self.remove_folder)
                self.result["apps"][name] = got
                self.write()
                if got.get("state") == "stopped":
                    self.result["stopped"] = got["why"]
                    break
        finally:
            if was and self.win.there(was) and not self.result["stopped"]:
                try:
                    self.presence.own(lambda: real.shell.activate(was))
                except Stop:
                    pass
            self.write()
        ran = [a for a in self.result["apps"].values() if a.get("state") != "not run"]
        return 2 if self.result["left_open"] else 0 if ran and all(a.get("as_asked") for a in ran) else 1


def _teams_busy(table: Any) -> str:
    """Why Teams is left alone: the form of an event is open in it."""
    from voxling.skills import calendar_check as cc

    if table is None or not table.elements:
        return "its window could not be read"
    return "a form of an event is open in it" if cc.form_open(SimpleNamespace(items=table.elements, offscreen=set())) else ""


def _real() -> Any:
    from voxling.win.capture import ScreenCapture
    from voxling.win.dpi import ensure_dpi_aware
    from voxling.win.shell import WindowsShell
    from voxling.win.uia import UIAElements

    ensure_dpi_aware()
    return SimpleNamespace(capture=ScreenCapture(), shell=WindowsShell(warm_index=False), elements=UIAElements())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Real-app check of the on-screen worker. Touches nothing without --real.")
    parser.add_argument("--real", action="store_true", help="run it in the apps of this PC (only while the user is away)")
    parser.add_argument("--only", default=",".join(NAMES), help="comma-separated: " + ", ".join(NAMES))
    parser.add_argument("--out", default="", help="where the JSON result goes")
    opts = parser.parse_args(argv)
    only = tuple(n for n in NAMES if n in {x.strip() for x in opts.only.split(",")})
    if not only:
        parser.error("--only takes " + ", ".join(NAMES))
    if not opts.real:
        print(PLAN)
        print("Parts of this run: " + ", ".join(only) + ". Add --real to run it.")
        return 0
    if "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules:
        print("This check does not run under pytest.")
        return 2
    home = Path(tempfile.mkdtemp(prefix="voxling-realcheck-"))
    os.environ["VOXLING_HOME"] = str(home)  # none of Voxling's own data is read or written
    sys.path.insert(0, str(ROOT / "src"))
    out = Path(opts.out) if opts.out else Path(tempfile.gettempdir()) / "voxling-real-checks" / "screen_steps.json"
    check = Check(Win(), out.resolve(), only)

    def clock() -> None:  # the last word, whatever a step is doing
        time.sleep(HARD_S)
        check.result["stopped"] = "the clock: the process was ended"
        check.result["left_open"].append("whatever the last app shows: it was not closed")
        check.remove_folder()
        check.write()
        os._exit(4)

    threading.Thread(target=clock, daemon=True).start()
    code = 1
    try:
        code = asyncio.run(check.run(_real))
    finally:
        shutil.rmtree(home, ignore_errors=True)
    print(f"result: {check.out}")
    if check.result["stopped"]:
        print(f"  STOPPED: {check.result['stopped']}")
    for name, got in check.result["apps"].items():
        print(f"  {name:<11} {got.get('state', ''):<12} {got.get('why', '')}")
    for what in check.result["left_open"]:
        print(f"  LEFT OPEN: {what}")
    sys.stdout.flush()
    os._exit(code)  # a reading that hangs does not keep the process alive


if __name__ == "__main__":
    sys.exit(main())
