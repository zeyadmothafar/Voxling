"""The window of an app Voxling starts: noticed when it appears, and maximised when it is one to work in.

Windows opens an app at the size and on the screen it was last closed at, which may be a small window on the other
screen. A person who opens an app for some work gives it the whole screen first, and so does Voxling, with the window
itself as the judge (``for_work``), never a list of app names:

* it can be maximised at all (a dialog or a tool with a fixed size cannot), and
* it opened with room for work. A tool such as Calculator opens as small as it needs to be, and stays that way.

What is never touched: a window that was there before, any window of an app the user already had open, a window the
user or Voxling has sized since, one that runs as administrator, folders and Windows' own pages (Settings). A window
that did not come to the front stays as it is until it does: maximising it would cover the one the user is typing in.

``launching`` is called by ``WindowsShell`` just before it starts something, and the window is waited for on a thread
of its own, so opening an app takes no longer. Excel, Word and PowerPoint started through automation are maximised
before they are shown (``skills.office``), with ``work_screen`` and ``fill`` from here.

The last window Voxling opened is remembered, so "the app you opened" means it (``skills.apps``). Nothing here logs a
title or an app's name.
"""
from __future__ import annotations

import ctypes
import logging
import os
import re
import sys
import threading
import time
from collections import deque
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Callable

from voxling.core.types import WindowInfo

log = logging.getLogger("voxling.skills.new_window")

ENABLED = True  # the tests turn it off: no test may wait for, or size, a window of the user's
WATCH_S = 25.0  # a big app takes a while to start
BEAT_S = 0.15
# A window that opens smaller than this (at 100% scale) is a tool, not a place to work. A guess with room on both
# sides, not a measurement: Calculator is about 320 wide unless the user has stretched it.
WORK_W, WORK_H = 600, 400
# Documents open on the screen the user is working on. Any other app keeps the screen it was last used on, where the
# user put it (Spotify or a chat on the second screen).
DOCUMENT_CLASSES = frozenset({"XLMAIN", "OpusApp", "PPTFrameClass"})


# --------------------------------------------------------------------------- the rule


@dataclass(frozen=True)
class Facts:
    """What Windows says about a window; its size at 100% scale."""

    width: float
    height: float
    can_fill: bool = True  # it has a maximise box and a border to size it by
    state: str = "normal"  # normal | minimized | maximized
    cls: str = ""


def for_work(f: Facts) -> bool:
    """Would a person give this window the whole screen?"""
    return f.can_fill and f.width >= WORK_W and f.height >= WORK_H


# --------------------------------------------------------------------------- what Voxling opened


@dataclass(frozen=True)
class Opened:
    hwnd: int
    app: str


_lock = threading.Lock()
_last: Opened | None = None
_sized: deque[int] = deque(maxlen=64)  # windows Voxling has sized, moved or minimised on request
_launches: list["Launch"] = []  # still waiting for their window


def note_opened(hwnd: int, app: str = "") -> None:
    """Voxling opened this window (or showed the user their work in it)."""
    global _last
    if hwnd:
        with _lock:
            _last = Opened(int(hwnd), app)


def last_opened() -> int:
    """The last window Voxling opened (0: none)."""
    with _lock:
        return _last.hwnd if _last is not None else 0


def hands_off(hwnd: int) -> None:
    """A window was given its place on request: what it does from now on is not decided here."""
    with _lock:
        _sized.append(int(hwnd))


def _left_alone(hwnd: int) -> bool:
    with _lock:
        return hwnd in _sized


def opening(names: set[str] | None = None) -> bool:
    """Is an app Voxling started still without its window? ``names``: only one of these programs."""
    with _lock:
        return any(x.waiting and (names is None or bool(names & x.programs)) for x in _launches)


def forget() -> None:
    """Start from nothing (tests)."""
    global _last
    with _lock:
        _last = None
        _sized.clear()
        _launches.clear()


# --------------------------------------------------------------------------- screens


def work_screen(b: Any) -> Any | None:
    """The screen the user is working on: the one with the window in front, else the one with the pointer."""
    from .apps import screen_of

    try:
        screens = b.screens()
        front = b.foreground()
        if front is not None and b.placement(front.hwnd) != "minimized":
            return screen_of(b.frame_rect(front.hwnd), screens)
        point = wintypes.POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(point)):
            return screen_of((point.x, point.y, 0, 0), screens)
    except Exception as exc:  # noqa: BLE001 - then it opens where the app itself wants to
        log.debug("the user's screen is not known: %s", type(exc).__name__)
    return None


def fill(b: Any, hwnd: int, screen: Any | None = None) -> bool:
    """Maximise a window, on ``screen`` when one is given. True when Windows says it is maximised, there."""
    from .apps import position_rect, screen_of

    def there() -> bool:
        if screen is None:
            return True
        now = screen_of(b.frame_rect(hwnd), b.screens())
        return now is not None and now.id == screen.id

    if not there():
        b.move(hwnd, position_rect(screen.work, "center"))
    ok = b.placement(hwnd) == "maximized" or b.show(hwnd, "maximize")
    return bool(ok) and there()


# --------------------------------------------------------------------------- Windows


class _K32:
    """The few process questions asked here, with their prototypes."""

    def __init__(self) -> None:
        H, D = wintypes.HANDLE, wintypes.DWORD
        k = self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.argtypes, k.OpenProcess.restype = [D, wintypes.BOOL, D], H
        k.CloseHandle.argtypes = [H]
        k.GetProcessTimes.argtypes = [H] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k.GetApplicationUserModelId.argtypes = [H, ctypes.POINTER(wintypes.UINT), wintypes.LPWSTR]
        k.GetApplicationUserModelId.restype = ctypes.c_long
        s = self.s = ctypes.WinDLL("shlwapi")
        s.AssocQueryStringW.argtypes = [D, D, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.POINTER(D)]
        s.AssocQueryStringW.restype = ctypes.c_long

    def ask(self, pid: int, question: Callable[[Any], Any]) -> Any:
        handle = self.k.OpenProcess(0x1000, False, pid) if pid else None  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            return question(handle)
        finally:
            self.k.CloseHandle(handle)


_k32: _K32 | None = None


def _kernel() -> _K32:
    global _k32
    if _k32 is None:
        _k32 = _K32()
    return _k32


class Pc:
    """What ``Launch`` asks of Windows (a stand-in answers in the tests)."""

    def __init__(self, shell: Any) -> None:
        from .apps import WindowsAppsBackend

        self.b = WindowsAppsBackend(shell)

    def windows(self) -> list[WindowInfo]:
        return self.b.windows()

    def facts(self, w: WindowInfo) -> Facts:
        from .apps import screen_of

        screen = screen_of(w.rect, self.b.screens())
        scale = (screen.scale if screen is not None else 1.0) or 1.0
        return Facts(w.rect[2] / scale, w.rect[3] / scale, self.b.can_fill(w.hwnd), self.b.placement(w.hwnd),
                     self.b.window_class(w.hwnd))

    def in_front(self, w: WindowInfo) -> bool:
        """The new window has the keyboard, or nobody else does (the desktop, or Voxling itself)."""
        front = self.b.foreground()  # Voxling's own windows are looked through
        return front is None or front.hwnd == w.hwnd or front.pid == w.pid

    def fill(self, w: WindowInfo, screen: Any | None) -> bool:
        return fill(self.b, w.hwnd, screen)

    def started(self, pid: int) -> float:
        """When a process began, as ``time.time()`` counts (0: unknown)."""
        def times(handle: Any) -> float:
            at, *rest = [wintypes.FILETIME() for _ in range(4)]
            if not _kernel().k.GetProcessTimes(handle, ctypes.byref(at), *map(ctypes.byref, rest)):
                return 0.0
            return ((at.dwHighDateTime << 32) + at.dwLowDateTime) / 1e7 - 11644473600.0

        return _kernel().ask(pid, times) or 0.0

    def store_id(self, pid: int) -> str:
        """The Store app a process belongs to, as Windows names it ("" for any other program)."""
        def name(handle: Any) -> str:
            size = wintypes.UINT(512)
            out = ctypes.create_unicode_buffer(size.value)
            return out.value if _kernel().k.GetApplicationUserModelId(handle, ctypes.byref(size), out) == 0 else ""

        return _kernel().ask(pid, name) or ""

    def parents(self, pid: int) -> list[tuple[int, str]]:
        """The processes that led to this one, nearest first: ``(id, program)``."""
        from .office import _ProcessEntry, _w32

        _u, k, W = _w32()
        snap = k.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == W.HANDLE(-1).value:
            return []
        every: dict[int, tuple[int, str]] = {}
        try:
            entry = _ProcessEntry()
            entry.dwSize = ctypes.sizeof(_ProcessEntry)
            ok = k.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                every[int(entry.th32ProcessID)] = (int(entry.th32ParentProcessID), _stem(entry.szExeFile))
                ok = k.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k.CloseHandle(snap)
        out: list[tuple[int, str]] = []
        at = every.get(pid, (0, ""))[0]
        while at in every and len(out) < 8 and at not in [p for p, _ in out]:
            out.append((at, every[at][1]))
            at = every[at][0]
        return out


def _stem(program: str) -> str:
    name = program.replace("/", "\\").rsplit("\\", 1)[-1].strip().lower()
    return name[:-4] if name.endswith(".exe") else name


def _program_for(what: str, *, protocol: bool = False) -> str:
    """The program Windows opens this kind of file or address with ("" when it has none of its own)."""
    size = wintypes.DWORD(1024)
    out = ctypes.create_unicode_buffer(size.value)
    flags = 0x1000 if protocol else 0  # ASSOCF_IS_PROTOCOL
    if _kernel().s.AssocQueryStringW(flags, 2, what, None, out, ctypes.byref(size)) != 0:  # ASSOCSTR_EXECUTABLE
        return ""
    return _stem(out.value)


def _programs(shell: Any, kind: str, value: str) -> frozenset[str]:
    """The program a launch starts, as window lists name it. Empty when it can't be told in advance."""
    found = ""
    if kind == "exe":
        found = _stem(value)
    elif kind == "url":
        found = _program_for("https", protocol=True)
    elif kind == "aumid":  # a desktop app can be listed by its path: "{6D80...}\\Tool\\tool.exe"
        found = _stem(value) if value.lower().endswith(".exe") else ""
    elif kind in ("shortcut", "path"):
        end = os.path.splitext(value)[1].lower()
        if end == ".lnk":
            found = _stem(str(shell.shortcut_target(value) or ""))
        else:
            found = _stem(value) if end == ".exe" else _program_for(end) if end else ""
    return frozenset({found} - {""})


# --------------------------------------------------------------------------- following one launch


class Launch:
    """One app being started: finds its window and gives it the screen."""

    def __init__(self, pc: Any, kind: str, programs: Callable[[], frozenset[str]], store_id: str = "") -> None:
        self.pc, self.kind, self.store = pc, kind, store_id
        self._programs = programs
        self.programs: frozenset[str] = frozenset()
        self.waiting = True  # its window has not been seen yet
        here = pc.windows()
        self.before = {w.hwnd for w in here}
        self.had = {w.app.lower() for w in here if w.app}
        self.screen = work_screen(pc.b) if hasattr(pc, "b") else getattr(pc, "screen", None)
        self.at = time.time()

    def start(self) -> None:
        with _lock:
            _launches.append(self)
        threading.Thread(target=self._run, name="voxling-new-window", daemon=True).start()

    def _run(self) -> None:
        t = time.monotonic()
        try:
            how = self.follow()
            log.info("new window: %s after %.1f s", how, time.monotonic() - t)
        except Exception as exc:  # noqa: BLE001 - the app is open either way
            log.info("new window: not followed (%s)", type(exc).__name__)
        finally:
            self.waiting = False
            with _lock:
                if self in _launches:
                    _launches.remove(self)

    def follow(self, wait_s: float = WATCH_S, *, clock: Callable[[], float] = time.monotonic,
               sleep: Callable[[float], None] = time.sleep) -> str:
        """Wait for the window. What was done: maximised | already | placed | refused | small | none | open."""
        self.programs = self._programs()
        if self.programs and self.programs <= self.had:
            self.waiting = False
            return "open"  # the user has it open: a new tab or window of it keeps the size they gave it
        seen: dict[int, tuple[int, int, int, int]] = {}
        small = False
        end = clock() + wait_s
        while clock() < end:
            for w in self.pc.windows():
                if w.hwnd in self.before or w.own or w.elevated or not self._mine(w):
                    continue
                if w.hwnd not in seen:
                    note_opened(w.hwnd, w.app)
                    self.waiting = False
                steady = seen.get(w.hwnd) == w.rect  # some apps take their size a moment after they appear
                seen[w.hwnd] = w.rect
                if _left_alone(w.hwnd):
                    return "placed"
                if not steady:
                    continue
                f = self.pc.facts(w)
                screen = self.screen if f.cls in DOCUMENT_CLASSES else None
                if f.state == "maximized" and screen is None:
                    return "already"
                if f.state == "minimized":
                    continue
                if f.state == "normal" and not for_work(f):
                    small = True  # a tool, or a start-up picture with the real window still to come
                    continue
                if self.pc.in_front(w):  # else the user went on in another window: not over that one
                    return "maximised" if self.pc.fill(w, screen) else "refused"
            sleep(BEAT_S)
        return "small" if small else "none"

    def _mine(self, w: WindowInfo) -> bool:
        """Is this new window the app that was started, and not one the user opened meanwhile?"""
        app = w.app.lower()
        if app in self.had:
            return False
        if app in self.programs:
            return True
        if self.store and self.pc.store_id(w.pid).lower() == self.store.lower():
            return True
        if self.pc.started(w.pid) < self.at - 0.5:
            return False
        parents = self.pc.parents(w.pid)
        if any(pid == os.getpid() for pid, _name in parents):
            return True
        # Started by something in between (a launcher, a Store app's own starter). What the user opens by hand comes
        # from Explorer: the taskbar, the Start menu, the desktop.
        by_hand = bool(parents) and parents[0][1] == "explorer" and self.kind != "aumid"
        return not by_hand and self.pc.in_front(w)


def launching(shell: Any, kind: str, value: str) -> Launch | None:
    """Call just before something is started, and ``start()`` the result once it was. None: nothing to follow (a
    folder, a page of Windows itself)."""
    if not ENABLED or sys.platform != "win32" or kind in ("folder", "uri"):
        return None
    if kind == "path" and (os.path.isdir(value) or not re.search(r"\.\w+$", value)):
        return None
    return Launch(Pc(shell), kind, lambda: _programs(shell, kind, value), value if kind == "aumid" else "")
