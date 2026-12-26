"""Apps and windows: open, close, switch, list, arrange.

Every window call goes through an ``AppsBackend`` (``set_backend`` swaps it,
so tests use a fake and the controller can share its ``WindowsShell``). The
Windows backend never lists, matches or touches Voxling's own windows, and the
skills filter them out again.

* Opening goes through the shell's app index (``WindowsShell.resolve`` /
  ``open``). Command shells and system tools (``SHELLS_AND_SYSTEM_TOOLS``) ask
  first.
* Closing is polite: ``WM_CLOSE`` to the app's top windows, so an app with
  unsaved work asks the user itself. Nothing is killed unless the user asks
  for "force quit", which asks first.
* Arranging uses ``SetWindowPos`` in physical pixels (per-monitor DPI aware),
  on the visible frame (the invisible resize borders of Windows 10 and 11 are
  added back), and never activates a window it moves.

Results carry window titles to the model; nothing here logs a title.
"""
from __future__ import annotations

import asyncio
import ctypes
import logging
import os
import re
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from voxling.core import access
from voxling.core.safety import (
    RUNNABLE_EXTENSIONS,
    SHELLS_AND_SYSTEM_TOOLS,
    _opens_program_file,
    _starts_shell_or_tool,
    _text_verdict,
)
from voxling.core.text import N_, fmt, marked
from voxling.core.types import ActionResult, Rect, WindowInfo
from voxling.win.shell import _WELL_KNOWN, _key, app_query, classify_target, clean_target, looks_like_path

from . import app_rules, new_window
from .base import SAFE, FunctionSkill, Risk, SkillContext, SkillResult, UnsafePath, register

log = logging.getLogger("voxling.skills.apps")

TITLE_CHARS = 60
MAX_LISTED = 40
CLOSE_WAIT_S = 2.0
OPENING_WAIT_S = 8.0  # how long "maximise it" waits for the window of an app that is only just starting

# --------------------------------------------------------------------------- the backend


class OwnWindowError(PermissionError):
    """The window is one of Voxling's own (never a target)."""


class WindowGoneError(Exception):
    """The window closed before Voxling could act on it."""


class NotRespondingError(Exception):
    """The window's app is not responding."""


@dataclass(frozen=True)
class Screen:
    """One display: its id (as Windows numbers it, e.g. DISPLAY2 -> 2), whole area and work area, in screen px."""

    id: int
    rect: Rect
    work: Rect
    primary: bool = False
    scale: float = 1.0


class AppsBackend(Protocol):
    def windows(self) -> list[WindowInfo]:
        """App windows (what Alt+Tab shows), front to back, minimised ones included; never Voxling's own."""

    def foreground(self) -> WindowInfo | None: ...

    def window_info(self, hwnd: int) -> WindowInfo | None: ...

    def resolve(self, name: str) -> tuple[str, str, str] | None: ...

    def open(self, name: str) -> ActionResult: ...

    def open_with(self, kind: str, value: str, file_path: str) -> None:
        """Start the resolved app with a file. Raises OSError (or ValueError for a kind it cannot do)."""

    def close(self, hwnd: int) -> bool:
        """Ask a window to close (WM_CLOSE)."""

    def is_window(self, hwnd: int) -> bool: ...

    def terminate(self, pid: int) -> bool: ...

    def activate(self, hwnd: int) -> bool: ...

    def show(self, hwnd: int, state: str) -> bool:
        """state: minimize | maximize | restore | show (restore without activating)."""

    def placement(self, hwnd: int) -> str:
        """normal | minimized | maximized."""

    def screens(self) -> list[Screen]: ...

    def frame_rect(self, hwnd: int) -> Rect: ...

    def move(self, hwnd: int, rect: Rect, *, raise_window: bool = False) -> bool:
        """Put the window's visible frame at ``rect`` (restoring it first if needed); never activates."""

    def set_topmost(self, hwnd: int, on: bool) -> bool: ...

    def is_topmost(self, hwnd: int) -> bool: ...


_backend: AppsBackend | None = None
_backend_lock = threading.Lock()


def set_backend(backend: AppsBackend | None) -> AppsBackend | None:
    """Use ``backend`` for every apps skill (None: the default Windows backend). Returns the previous one."""
    global _backend
    with _backend_lock:
        previous, _backend = _backend, backend
    return previous


def use_shell(shell: Any) -> None:
    """Share the app's ``WindowsShell`` (its app index and its list of Voxling's own windows)."""
    set_backend(WindowsAppsBackend(shell))


def backend() -> AppsBackend:
    global _backend
    with _backend_lock:
        if _backend is None:
            _backend = WindowsAppsBackend()
        return _backend


# --------------------------------------------------------------------------- pure helpers

_FRONT_WORDS = frozenset({"", "this", "this window", "this app", "current", "current window", "the window",
                          "front", "front window", "active", "active window", "it", "foreground", "that",
                          "that window", "that app", "this one", "that one", "the current window", "window",
                          "the front window", "the active window", "the window in front", "the app in front",
                          # what a model passes on in the user's own language
                          "هذا", "هذه", "ده", "دي", "النافذة", "الشباك", "هذه النافذة", "هذا الشباك", "النافذة دي",
                          "الشباك ده", "النافذة الحالية", "البرنامج ده", "هذا البرنامج",
                          "esta ventana", "la ventana", "esto", "cette fenêtre", "la fenêtre", "ça",
                          "dit venster", "het venster", "dit"})
# "the app you opened", "the Excel you just opened", "the one Voxling started"; "الاكسل اللي فتحته"
_OPENED = re.compile(r"(?P<what>.*?)\s*\b(?:that |which )?(?:you|voxling)(?:'ve| have)?(?: just)? "
                     r"(?:opened|started|launched|made|created)(?: (?:just now|earlier|before|for me))?|"
                     r"(?P<what_ar>.*?)\s*(?:اللي|الذي|التي)\s+(?:انت\s+)?فتحت(?:ه|ها|يه|يها)?(?:\s+\S+)?", re.I)
# Words for what an app shows, to its programs: "the spreadsheet", "the Book1 workbook".
_KIND_WORDS: dict[str, tuple[str, ...]] = {
    "spreadsheet": ("excel",), "workbook": ("excel",), "sheet": ("excel",),
    "document": ("winword",), "doc": ("winword",),
    "presentation": ("powerpnt",), "deck": ("powerpnt",), "slides": ("powerpnt",),
    "browser": ("chrome", "msedge", "brave", "firefox", "opera", "vivaldi", "chromium", "arc"),
}
_NOISE_WORDS = frozenset({"the", "my", "a", "an", "window", "app", "application", "program", "file", "one", "what", "new", "last"})

# Names people say -> process names of the windows they mean.
_EXTRA_ALIASES: dict[str, tuple[str, ...]] = {
    "calculator": ("calculatorapp", "calculator", "calc"),
    "calc": ("calculatorapp", "calculator", "calc"),
    "settings": ("systemsettings",),
    "windows settings": ("systemsettings",),
    "terminal": ("windowsterminal", "wt", "openconsole"),
    "windows terminal": ("windowsterminal", "wt", "openconsole"),
    "file explorer": ("explorer",), "explorer": ("explorer",), "files": ("explorer",),
    "teams": ("ms-teams", "teams", "msteams"), "microsoft teams": ("ms-teams", "teams", "msteams"),
    "outlook": ("outlook", "olk"), "new outlook": ("olk",),
    "photos": ("photos", "microsoft.photos"),
    "store": ("winstore.app",), "microsoft store": ("winstore.app",),
    "snipping tool": ("snippingtool", "screenclippinghost"),
    "paint": ("mspaint",),
    "task manager": ("taskmgr",),
    "visual studio": ("devenv",),
    "acrobat": ("acrobat", "acrord32"), "adobe reader": ("acrord32", "acrobat"),
}


def _aliases() -> dict[str, tuple[str, ...]]:
    out: dict[str, list[str]] = {}
    for names, _display, candidates in _WELL_KNOWN:
        stems = [os.path.splitext(value)[0].lower() for kind, value in candidates if kind == "exe"]
        for name in names:
            out.setdefault(name, []).extend(stems)
    for name, stems in _EXTRA_ALIASES.items():
        out.setdefault(name, []).extend(stems)
    return {name: tuple(dict.fromkeys(stems)) for name, stems in out.items()}


APP_ALIASES = _aliases()

# Friendly names of command shells and system tools (beyond their program names).
_SYSTEM_TOOL_PHRASES = (
    "command prompt", "terminal", "registry", "group policy", "local security policy", "task scheduler",
    "computer management", "disk management", "device manager", "event viewer", "local users and groups",
    "system configuration", "services", "windows subsystem for linux", "git bash", "developer powershell",
    "control panel",
)


# Programs that run whatever file or text they are given: interpreters and Windows' own
# script and installer hosts. Opening a file "with" one of them runs it, so they ask like shells.
CODE_RUNNERS = frozenset({
    "python", "pythonw", "py", "pyw", "node", "deno", "bun", "java", "javaw", "dotnet", "ruby", "perl", "php",
    "lua", "msiexec", "regsvr32", "regsvcs", "regasm", "installutil", "msbuild", "cmstp", "msdt", "hh", "pcalua",
    "forfiles", "odbcconf", "wmic", "certutil", "bitsadmin", "schtasks", "at", "sc", "reg", "presentationhost",
    "dfsvc", "ieexec", "msxsl", "infdefaultinstall", "syncappvpublishingserver",
})
# The Linux shells WSL installs from the Store ("ubuntu2204.exe", "CanonicalGroupLimited.Ubuntu...!ubuntu").
LINUX_SHELLS = frozenset({
    "ubuntu", "debian", "kali", "kalilinux", "opensuse", "sles", "suse", "fedoraremix", "archlinux", "oraclelinux",
    "almalinux", "pengwin", "wsl", "bash",
})
_RUNS_CODE = SHELLS_AND_SYSTEM_TOOLS | CODE_RUNNERS | LINUX_SHELLS
# As a word in an app name, short program names are often plain words ("at", "sc"): only their
# file names ("at.exe") count.
_RUNS_CODE_WORDS = _RUNS_CODE - {"at", "sc", "reg", "hh", "bun", "lua"}


def is_system_tool_name(name: str) -> bool:
    """Does this app name mean a command shell, a system tool or a program that runs code? Pure and fast."""
    text = clean_target(name)
    if not text:
        return False
    if _starts_shell_or_tool(text):
        return True
    key = app_query(text)
    tokens = key.split()
    if key.replace(" ", "") in _RUNS_CODE_WORDS or any(t in _RUNS_CODE_WORDS for t in tokens):
        return True
    for t in text.lower().split():
        stem = _program_stem(t)
        if stem in (_RUNS_CODE_WORDS if stem == t else _RUNS_CODE):
            return True
    for names, _display, candidates in _WELL_KNOWN:
        if key in names:
            if any(os.path.splitext(v)[0].lower() in _RUNS_CODE for k, v in candidates if k == "exe"):
                return True
    padded = f" {key} "
    return any(f" {phrase} " in padded for phrase in _SYSTEM_TOOL_PHRASES)


def _program_stem(text: str) -> str:
    """"C:\\Python311\\python.exe" -> "python"; a versioned one ("python3.12.exe", "ubuntu2204.exe",
    the Store's aliases) -> its unversioned name when that runs code."""
    name = text.strip().strip("\"'").replace("/", "\\").rsplit("\\", 1)[-1].lower().rstrip(". ")
    for ext in (".exe", ".msc", ".cpl", ".com", ".lnk", ".bat", ".cmd"):
        name = name.removesuffix(ext)
    bare = re.sub(r"(?<=[a-z])[\d][\d._\-]*$", "", name)
    return bare if bare != name and bare in _RUNS_CODE else name


# Store app ids (AUMIDs) of shells and interpreters: "Microsoft.WindowsTerminal_8wekyb3d8bbwe!App",
# "PythonSoftwareFoundation.Python.3.12_qbz5n2kfra8p0!Python", "CanonicalGroupLimited.Ubuntu_...!ubuntu".
_AUMID_WORDS = ("windowsterminal", "powershell", "python", "subsystemforlinux", "canonicalgrouplimited",
                "debian", "kalilinux", "opensuse", "suse", "fedoraremix", "archlinux", "oraclelinux", "almalinux",
                "pengwin", "nodejs")


def _aumid_runs_code(value: str) -> bool:
    low = value.lower()
    if any(word in low for word in _AUMID_WORDS):
        return True
    app = low.rsplit("!", 1)[-1]  # the app inside the package: "!ubuntu2204", "!Python"
    return bool(app) and _program_stem(app) in _RUNS_CODE


def resolved_is_system_tool(kind: str, value: str) -> bool:
    """Is what the app index found a command shell, a system tool or a program that runs code?"""
    if kind in ("exe", "shortcut", "path"):
        stem = _program_stem(os.path.basename(value))
        return stem in _RUNS_CODE or is_system_tool_name(stem)
    if kind == "aumid":  # Store apps: Windows Terminal, PowerShell 7, Python, WSL and its Linux shells
        return _aumid_runs_code(value)
    return False


def short_title(title: str, limit: int = TITLE_CHARS) -> str:
    flat = " ".join((title or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def match_windows(query: str, windows: list[WindowInfo]) -> tuple[list[WindowInfo], str]:
    """The windows a name means: by app (all its windows), else by title. ``(windows, "app" | "title" | "")``.
    ``#<id>`` picks one window by the id the window list gave. Voxling's own windows never match."""
    pool = [w for w in windows if not w.own]
    text = clean_target(query)
    m = re.fullmatch(r"#\s*(\d+)", text)
    if m:
        hit = [w for w in pool if w.hwnd == int(m.group(1))]
        return hit, "title" if hit else ""
    key = app_query(text)
    if not key:
        return [], ""
    compact = key.replace(" ", "")
    stems = set(APP_ALIASES.get(key, ())) | {compact, key}
    by_app = [w for w in pool if w.app.lower() in stems]
    if by_app:
        return by_app, "app"
    folded = text.casefold()
    by_title = [w for w in pool if folded in (w.title or "").casefold()]
    if by_title:
        return by_title, "title"
    if len(compact) >= 4:
        by_prefix = [w for w in pool if w.app.lower().startswith(compact)]
        if by_prefix:
            return by_prefix, "app"
    words = key.split()
    by_words = [w for w in pool if words and all(word in _key(w.title or "").split() for word in words)]
    if by_words:
        return by_words, "title"
    return [], ""


def _local_name(text: str) -> str:
    """The name Windows knows for an app named in the user's language ("الإكسل" -> "excel"), else ""."""
    from voxling.core.instant import normalise
    from voxling.core.instant_phrases import LANGUAGES

    want = normalise(text)
    forms = {want, want.removeprefix("ال")}
    for lang in LANGUAGES.values():
        for name, known in lang.app_names.items():
            if normalise(name) in forms:
                return known
    return ""


def find_windows(name: str, windows: list[WindowInfo]) -> tuple[list[WindowInfo], str]:
    """``match_windows``, and when that finds nothing, the other ways people name a window: an app's name in their
    language, a document by its file name although Windows hides the extension ("Sales.xlsx" is "Sales - Excel"), what
    it shows ("the browser", "the Book1 spreadsheet"). For actions that lose nothing; closing goes by the first."""
    found, how = match_windows(name, windows)
    if found:
        return found, how
    text = clean_target(name)
    if known := _local_name(text):
        found, how = match_windows(known, windows)
        if found:
            return found, how
    base = os.path.basename(text.replace("\\", "/"))
    if (stem := re.sub(r"\.[a-z]{2,5}$", "", base, flags=re.I)) and stem != text:
        found, how = match_windows(stem, windows)
        if found:
            return found, how
    words = _key(text).split()
    kinds = {p for w in words for p in _KIND_WORDS.get(w, ())}
    rest = [w for w in words if w not in _NOISE_WORDS and w not in _KIND_WORDS]
    pool = [w for w in windows if not w.own and (not kinds or w.app.lower() in kinds)]
    if rest and len(rest) < len(words):
        return match_windows(" ".join(rest), pool)
    return (pool, "app") if kinds and not rest and pool else ([], "")


# Whole sentences per state, so every language can order the words its own way.
_STATE_SENTENCES = {
    "minimize": N_("Minimise {target}."),
    "maximize": N_("Maximise {target}."),
    "restore": N_("Restore {target}."),
}
# Names of the screen areas for "Put {target} on the {position} of the screen."
_POSITION_NAMES = {
    "left": N_("left half"), "right": N_("right half"), "top": N_("top half"), "bottom": N_("bottom half"),
    "top_left": N_("top-left quarter"), "top_right": N_("top-right quarter"),
    "bottom_left": N_("bottom-left quarter"), "bottom_right": N_("bottom-right quarter"),
    "left_third": N_("left third"), "middle_third": N_("middle third"), "right_third": N_("right third"),
    "center": N_("centre"), "full": N_("whole"),
}
POSITIONS = ("left", "right", "top", "bottom", "top_left", "top_right", "bottom_left", "bottom_right",
             "left_third", "middle_third", "right_third", "center", "full")


def position_rect(work: Rect, position: str) -> Rect:
    """Where a window goes inside a display's work area."""
    x, y, w, h = work
    hw, hh, tw = w // 2, h // 2, w // 3
    table: dict[str, Rect] = {
        "left": (x, y, hw, h),
        "right": (x + hw, y, w - hw, h),
        "top": (x, y, w, hh),
        "bottom": (x, y + hh, w, h - hh),
        "top_left": (x, y, hw, hh),
        "top_right": (x + hw, y, w - hw, hh),
        "bottom_left": (x, y + hh, hw, h - hh),
        "bottom_right": (x + hw, y + hh, w - hw, h - hh),
        "left_third": (x, y, tw, h),
        "middle_third": (x + tw, y, w - 2 * tw, h),
        "right_third": (x + w - tw, y, tw, h),
        "center": (x + w // 6, y + h // 8, w - 2 * (w // 6), h - 2 * (h // 8)),
        "full": (x, y, w, h),
    }
    if position not in table:
        raise ValueError(f"unknown position {position!r}")
    return table[position]


def screen_of(rect: Rect, screens: list[Screen]) -> Screen | None:
    """The display holding a rectangle's centre (the nearest one when it is in a gap)."""
    if not screens:
        return None
    cx, cy = rect[0] + rect[2] // 2, rect[1] + rect[3] // 2
    best, best_d = screens[0], None
    for s in screens:
        sx, sy, sw, sh = s.rect
        if sx <= cx < sx + sw and sy <= cy < sy + sh:
            return s
        dx = max(sx - cx, 0, cx - (sx + sw - 1))
        dy = max(sy - cy, 0, cy - (sy + sh - 1))
        if best_d is None or dx * dx + dy * dy < best_d:
            best, best_d = s, dx * dx + dy * dy
    return best


_ORDINALS = {"first": "1", "one": "1", "second": "2", "two": "2", "third": "3", "three": "3", "fourth": "4",
             "four": "4", "main": "primary"}


def pick_screen(screens: list[Screen], spec: str | None, current: Screen | None) -> Screen | None:
    """A display from what the user said: current, primary, next, previous, left, right or a number."""
    if not screens:
        return None
    words = [w for w in re.split(r"[\s_\-]+", (spec or "").strip().lower())
             if w and w not in ("display", "screen", "monitor", "the", "my", "on", "to", "number", "no", "#")]
    s = " ".join(_ORDINALS.get(w, w) for w in words)
    primary = next((x for x in screens if x.primary), screens[0])
    ordered = sorted(screens, key=lambda x: (x.rect[0], x.rect[1]))
    here = current or primary
    if s in ("", "current", "this", "same"):
        return here
    if s == "primary":
        return primary
    if s in ("next", "other", "another"):
        i = ordered.index(here) if here in ordered else 0
        return ordered[(i + 1) % len(ordered)]
    if s in ("previous", "prev", "last"):
        i = ordered.index(here) if here in ordered else 0
        return ordered[(i - 1) % len(ordered)]
    if s in ("left", "leftmost"):
        return ordered[0]
    if s in ("right", "rightmost"):
        return ordered[-1]
    if s.isdigit():
        n = int(s)
        hit = next((x for x in screens if x.id == n), None)
        if hit is not None:
            return hit
        return ordered[n - 1] if 1 <= n <= len(ordered) else None
    return None


def map_rect(rect: Rect, src: Rect, dst: Rect) -> Rect:
    """The same place and proportions on another work area (never larger than it)."""
    x, y, w, h = rect
    sx, sy, sw, sh = src
    dx, dy, dw, dh = dst
    fx = dw / max(1, sw)
    fy = dh / max(1, sh)
    nw = max(200, min(dw, round(w * fx)))
    nh = max(150, min(dh, round(h * fy)))
    nx = dx + round((x - sx) * fx)
    ny = dy + round((y - sy) * fy)
    nx = max(dx, min(nx, dx + dw - nw))
    ny = max(dy, min(ny, dy + dh - nh))
    return (nx, ny, min(nw, dw), min(nh, dh))


def outer_from_frame(target: Rect, outer: Rect, frame: Rect) -> Rect:
    """The window rectangle that puts its visible frame at ``target`` (adds the invisible borders back)."""
    left = frame[0] - outer[0]
    top = frame[1] - outer[1]
    right = (outer[0] + outer[2]) - (frame[0] + frame[2])
    bottom = (outer[1] + outer[3]) - (frame[1] + frame[3])
    if not (0 <= left <= 32 and 0 <= top <= 32 and 0 <= right <= 32 and 0 <= bottom <= 32):
        left = top = right = bottom = 0  # nonsense from an odd window: use the frame as it is
    x, y, w, h = target
    return (x - left, y - top, w + left + right, h + top + bottom)


# --------------------------------------------------------------------------- Windows backend

_GWL_STYLE, _GWL_EXSTYLE = -16, -20
_WS_THICKFRAME, _WS_MAXIMIZEBOX = 0x00040000, 0x00010000
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_APPWINDOW = 0x00040000
_WS_EX_NOACTIVATE = 0x08000000
_GW_OWNER = 4
_WM_CLOSE = 0x0010
_SW_MAXIMIZE, _SW_SHOWMINNOACTIVE, _SW_SHOWNOACTIVATE, _SW_RESTORE = 3, 7, 4, 9
_SWP_NOSIZE, _SWP_NOMOVE, _SWP_NOZORDER, _SWP_NOACTIVATE, _SWP_NOOWNERZORDER = 0x1, 0x2, 0x4, 0x10, 0x200
_HWND_TOP, _HWND_TOPMOST, _HWND_NOTOPMOST = 0, -1, -2
_DWMWA_EXTENDED_FRAME_BOUNDS, _DWMWA_CLOAKED = 9, 14
_MONITORINFOF_PRIMARY = 1
_PROCESS_TERMINATE = 0x0001
_SKIP_CLASSES = frozenset({"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
                           "Windows.UI.Core.CoreWindow", "NotifyIconOverflowWindow"})


_WPF_RESTORETOMAXIMIZED = 0x2


class _WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT), ("showCmd", wintypes.UINT),
                ("ptMinPosition", wintypes.POINT), ("ptMaxPosition", wintypes.POINT),
                ("rcNormalPosition", wintypes.RECT)]


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]


class _W32:
    """Our own user32/kernel32/dwmapi handles with prototypes (independent of other modules')."""

    def __init__(self) -> None:
        H, B, D, I = wintypes.HWND, wintypes.BOOL, wintypes.DWORD, ctypes.c_int
        u = self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        k = self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.WNDENUMPROC = ctypes.WINFUNCTYPE(B, H, wintypes.LPARAM)
        self.MONITORENUMPROC = ctypes.WINFUNCTYPE(B, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                                  wintypes.LPARAM)

        def proto(dll, name, argtypes, restype):
            fn = getattr(dll, name)
            fn.argtypes, fn.restype = argtypes, restype

        proto(u, "EnumWindows", [self.WNDENUMPROC, wintypes.LPARAM], B)
        proto(u, "IsWindow", [H], B)
        proto(u, "IsWindowVisible", [H], B)
        proto(u, "IsIconic", [H], B)
        proto(u, "IsZoomed", [H], B)
        proto(u, "IsHungAppWindow", [H], B)
        proto(u, "GetWindow", [H, wintypes.UINT], H)
        proto(u, "GetClassNameW", [H, wintypes.LPWSTR, I], I)
        proto(u, "GetWindowTextLengthW", [H], I)
        proto(u, "GetWindowRect", [H, ctypes.POINTER(wintypes.RECT)], B)
        proto(u, "PostMessageW", [H, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], B)
        proto(u, "ShowWindowAsync", [H, I], B)
        proto(u, "GetWindowPlacement", [H, ctypes.POINTER(_WINDOWPLACEMENT)], B)
        proto(u, "SetWindowPos", [H, H, I, I, I, I, wintypes.UINT], B)
        proto(u, "EnumDisplayMonitors", [wintypes.HDC, ctypes.POINTER(wintypes.RECT), self.MONITORENUMPROC,
                                         wintypes.LPARAM], B)
        proto(u, "GetMonitorInfoW", [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFOEXW)], B)
        self.GetWindowLongPtr = getattr(u, "GetWindowLongPtrW", None) or u.GetWindowLongW
        self.GetWindowLongPtr.argtypes, self.GetWindowLongPtr.restype = [H, I], ctypes.c_ssize_t
        proto(k, "OpenProcess", [D, B, D], wintypes.HANDLE)
        proto(k, "TerminateProcess", [wintypes.HANDLE, wintypes.UINT], B)
        proto(k, "CloseHandle", [wintypes.HANDLE], B)
        try:
            d = self.dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
            proto(d, "DwmGetWindowAttribute", [H, D, ctypes.c_void_p, D], ctypes.c_long)
        except OSError:
            self.dwmapi = None


_w32: _W32 | None = None


def _api() -> _W32:
    global _w32
    if sys.platform != "win32":
        raise OSError("Windows only")
    if _w32 is None:
        _w32 = _W32()
    return _w32


class WindowsAppsBackend:
    """``AppsBackend`` for Windows, on top of ``WindowsShell``. Every method is blocking."""

    def __init__(self, shell: Any = None) -> None:
        self._shell = shell
        self._lock = threading.Lock()

    @property
    def shell(self) -> Any:
        with self._lock:
            if self._shell is None:
                from voxling.win.shell import WindowsShell

                self._shell = WindowsShell()
            return self._shell

    # ---- reading

    def _class(self, hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(256)
        _api().user32.GetClassNameW(hwnd, buf, 256)
        return buf.value

    def _cloaked(self, hwnd: int) -> bool:
        L = _api()
        if L.dwmapi is None:
            return False
        value = wintypes.DWORD(0)
        hr = L.dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value))
        return hr == 0 and value.value != 0

    def _is_app_window(self, hwnd: int) -> bool:
        """A window Alt+Tab would show (minimised ones included)."""
        L = _api()
        u = L.user32
        if not u.IsWindowVisible(hwnd):
            return False
        ex = L.GetWindowLongPtr(hwnd, _GWL_EXSTYLE)
        app_window = bool(ex & _WS_EX_APPWINDOW)
        if not app_window and (ex & (_WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE) or u.GetWindow(hwnd, _GW_OWNER)):
            return False
        if u.GetWindowTextLengthW(hwnd) <= 0 or self._cloaked(hwnd):
            return False
        return self._class(hwnd) not in _SKIP_CLASSES

    def windows(self) -> list[WindowInfo]:
        from voxling.win.dpi import ensure_dpi_aware

        L = _api()
        ensure_dpi_aware()
        found: list[int] = []

        def collect(hwnd, _lparam):
            if hwnd:
                found.append(int(hwnd))
            return True

        L.user32.EnumWindows(L.WNDENUMPROC(collect), 0)
        out: list[WindowInfo] = []
        for hwnd in found:
            try:
                if not self._is_app_window(hwnd):
                    continue
                info = self.shell.window_info(hwnd)
            except Exception:
                continue
            if info is not None and not info.own:
                out.append(info)
        return out

    def foreground(self) -> WindowInfo | None:
        info = self.shell.foreground()
        return None if info is None or info.own else info

    def window_info(self, hwnd: int) -> WindowInfo | None:
        return self.shell.window_info(hwnd)

    def is_window(self, hwnd: int) -> bool:
        return bool(hwnd) and bool(_api().user32.IsWindow(hwnd))

    def placement(self, hwnd: int) -> str:
        u = _api().user32
        if u.IsIconic(hwnd):
            return "minimized"
        if u.IsZoomed(hwnd):
            return "maximized"
        return "normal"

    def is_topmost(self, hwnd: int) -> bool:
        return bool(_api().GetWindowLongPtr(hwnd, _GWL_EXSTYLE) & _WS_EX_TOPMOST)

    def comes_back_as(self, hwnd: int) -> str:
        """normal | maximized: what the window is, or, minimised, what it is when it comes back."""
        p = _WINDOWPLACEMENT()
        p.length = ctypes.sizeof(p)
        if self.placement(hwnd) == "minimized" and _api().user32.GetWindowPlacement(hwnd, ctypes.byref(p)):
            return "maximized" if p.flags & _WPF_RESTORETOMAXIMIZED else "normal"
        return "maximized" if self.placement(hwnd) == "maximized" else "normal"

    def window_class(self, hwnd: int) -> str:
        return self._class(hwnd)

    def can_fill(self, hwnd: int) -> bool:
        """Can this window be maximised? Its own style says so: a dialog or a tool of a fixed size has no maximise
        box (and maximising it by force would only stretch its frame)."""
        want = _WS_THICKFRAME | _WS_MAXIMIZEBOX
        return _api().GetWindowLongPtr(hwnd, _GWL_STYLE) & want == want

    def owner(self, hwnd: int) -> int:
        """The window a dialog belongs to (0: none)."""
        return int(_api().user32.GetWindow(hwnd, _GW_OWNER) or 0)

    def screens(self) -> list[Screen]:
        from voxling.win.dpi import ensure_dpi_aware, monitor_scale

        L = _api()
        ensure_dpi_aware()
        found: list[Screen] = []

        def collect(hmonitor, _hdc, _rect, _lparam):
            try:
                info = _MONITORINFOEXW()
                info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
                if L.user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
                    m, w = info.rcMonitor, info.rcWork
                    digits = re.search(r"(\d+)$", info.szDevice or "")
                    found.append(Screen(
                        id=int(digits.group(1)) if digits else len(found) + 1,
                        rect=(m.left, m.top, m.right - m.left, m.bottom - m.top),
                        work=(w.left, w.top, w.right - w.left, w.bottom - w.top),
                        primary=bool(info.dwFlags & _MONITORINFOF_PRIMARY),
                        scale=monitor_scale(int(hmonitor or 0)),
                    ))
            except Exception:  # never let an exception cross the C callback
                pass
            return True

        L.user32.EnumDisplayMonitors(None, None, L.MONITORENUMPROC(collect), 0)
        found.sort(key=lambda s: (not s.primary, s.rect[0], s.rect[1]))
        return found

    def _outer_rect(self, hwnd: int) -> Rect:
        rc = wintypes.RECT()
        if not _api().user32.GetWindowRect(hwnd, ctypes.byref(rc)):
            return (0, 0, 0, 0)
        return (rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top)

    def frame_rect(self, hwnd: int) -> Rect:
        from voxling.win.dpi import ensure_dpi_aware

        L = _api()
        ensure_dpi_aware()
        if L.dwmapi is not None:
            rc = wintypes.RECT()
            if L.dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rc),
                                              ctypes.sizeof(rc)) == 0:
                return (rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top)
        return self._outer_rect(hwnd)

    # ---- acting (each re-checks that the window is not Voxling's)

    def _guard(self, hwnd: int) -> WindowInfo:
        info = self.shell.window_info(hwnd) if hwnd else None
        if info is None:
            raise WindowGoneError()
        if info.own:
            raise OwnWindowError()
        return info

    def _settle(self, check: Callable[[], bool], timeout: float = 0.6) -> bool:
        end = time.monotonic() + timeout
        while True:
            if check():
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(0.02)

    def close(self, hwnd: int) -> bool:
        self._guard(hwnd)
        return bool(_api().user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0))

    def terminate(self, pid: int) -> bool:
        if not pid or pid == os.getpid():
            raise OwnWindowError()
        L = _api()
        handle = L.kernel32.OpenProcess(_PROCESS_TERMINATE, False, pid)
        if not handle:
            return False
        try:
            return bool(L.kernel32.TerminateProcess(handle, 1))
        finally:
            L.kernel32.CloseHandle(handle)

    def activate(self, hwnd: int) -> bool:
        self._guard(hwnd)
        return bool(self.shell.activate(hwnd))

    def show(self, hwnd: int, state: str) -> bool:
        self._guard(hwnd)
        new_window.hands_off(hwnd)
        u = _api().user32
        command = {"minimize": _SW_SHOWMINNOACTIVE, "maximize": _SW_MAXIMIZE, "restore": _SW_RESTORE,
                   "show": _SW_SHOWNOACTIVATE}[state]
        before = self.placement(hwnd)
        # ShowWindowAsync returns the previous visibility, not success (and never waits on a hung
        # app): check the placement afterwards instead.
        u.ShowWindowAsync(hwnd, command)
        if state == "minimize":
            return self._settle(lambda: self.placement(hwnd) == "minimized")
        if state == "maximize":
            return self._settle(lambda: self.placement(hwnd) == "maximized")
        if before == "minimized":  # back to how it was before (which may be maximised)
            return self._settle(lambda: self.placement(hwnd) != "minimized")
        return self._settle(lambda: self.placement(hwnd) == "normal")

    def move(self, hwnd: int, rect: Rect, *, raise_window: bool = False) -> bool:
        from voxling.win.dpi import ensure_dpi_aware

        self._guard(hwnd)
        new_window.hands_off(hwnd)
        L = _api()
        u = L.user32
        ensure_dpi_aware()
        if u.IsHungAppWindow(hwnd):
            raise NotRespondingError()
        if self.placement(hwnd) != "normal":
            u.ShowWindowAsync(hwnd, _SW_SHOWNOACTIVATE)
            self._settle(lambda: self.placement(hwnd) == "normal")
        flags = _SWP_NOACTIVATE | _SWP_NOOWNERZORDER | (0 if raise_window else _SWP_NOZORDER)
        ok = False
        for _attempt in range(2):
            # Moving to a display with another scale makes the app resize itself (WM_DPICHANGED),
            # and its invisible borders change with it: measure again and place it a second time.
            x, y, w, h = outer_from_frame(rect, self._outer_rect(hwnd), self.frame_rect(hwnd))
            ok = bool(u.SetWindowPos(hwnd, _HWND_TOP, x, y, w, h, flags))
            got = self.frame_rect(hwnd)
            if all(abs(a - b) <= 2 for a, b in zip(got, rect)):
                return True
        return ok

    def set_topmost(self, hwnd: int, on: bool) -> bool:
        self._guard(hwnd)
        u = _api().user32
        after = _HWND_TOPMOST if on else _HWND_NOTOPMOST
        u.SetWindowPos(hwnd, after, 0, 0, 0, 0, _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE | _SWP_NOOWNERZORDER)
        return self.is_topmost(hwnd) == on

    # ---- opening

    def resolve(self, name: str) -> tuple[str, str, str] | None:
        return self.shell.resolve(name)

    def open(self, name: str) -> ActionResult:
        return self.shell.open(name, activate=True)

    def open_resolved(self, name: str, hit: tuple[str, str, str] | None) -> ActionResult:
        return self.shell.open_resolved(name, hit, activate=True)

    def program_of(self, kind: str, value: str) -> str:
        """The program behind a shortcut (its target), "" for anything else."""
        if kind != "shortcut":
            return ""
        reader = getattr(self.shell, "shortcut_target", None)
        return reader(value) if callable(reader) else _shortcut_target(value)[0]

    def open_with(self, kind: str, value: str, file_path: str) -> None:
        from voxling.win import shell as sh

        target, extra = value, ""
        if kind == "shortcut":
            target, extra = _shortcut_target(value)
        elif kind != "exe":
            raise ValueError(kind)
        if not target or not os.path.isfile(target):
            raise ValueError("no program behind this shortcut")
        L = sh._api()
        try:
            self.shell._claim_last_input()  # let the app come to the front
        except Exception:
            pass
        L.user32.AllowSetForegroundWindow(0xFFFFFFFF)  # ASFW_ANY
        info = sh._SHELLEXECUTEINFOW()
        info.cbSize = ctypes.sizeof(info)
        info.fMask = 0x00000100 | 0x00000400  # SEE_MASK_NOASYNC | SEE_MASK_FLAG_NO_UI
        info.lpFile = target
        info.lpParameters = (extra + " " if extra else "") + subprocess.list2cmdline([file_path])
        # The program's own folder, never the file's: a DLL planted beside a downloaded file would
        # otherwise be loaded by the app that opens it.
        info.lpDirectory = os.path.dirname(os.path.abspath(target)) or None
        info.nShow = 1  # SW_SHOWNORMAL
        follow = getattr(self.shell, "_follow", None)
        follow = follow("exe", target) if callable(follow) else None
        with sh._Com():
            ok = L.shell32.ShellExecuteExW(ctypes.byref(info))
            err = ctypes.get_last_error()
        if not ok:
            raise ctypes.WinError(err or 1)
        if follow is not None:
            follow.start()


def _shortcut_target(lnk: str) -> tuple[str, str]:
    """(program, its arguments) behind a .lnk shortcut; ("", "") when there is none (Store apps)."""
    if not lnk.lower().endswith(".lnk"):
        return "", ""
    import comtypes.client
    from voxling.win import shell as sh

    with sh._Com():
        link = comtypes.client.CreateObject("WScript.Shell", dynamic=True).CreateShortcut(lnk)
        return str(link.TargetPath or ""), str(link.Arguments or "")


# --------------------------------------------------------------------------- skills: shared parts


def _fail(summary: str, error: str, **data: Any) -> SkillResult:
    return SkillResult(False, summary, dict(data), error=error)


# --------------------------------------------------------------------------- read-backs (the completion contract)
# After acting on a window, read its state back through the backend (``SkillResult.verified`` and ``seen``).
# ``seen`` names the app, never a window title. A read-back that cannot run leaves the result unverified;
# it never fails the skill.

READ_BACK_S = 0.6  # how long a read-back waits for a window to go away
_FRAME_SLACK = 8  # pixels a frame may differ from where it was put (borders, rounding)


def _app(w: WindowInfo) -> str:
    return w.app or "the window"


def _read_back(result: SkillResult, check: Callable[..., tuple[bool | None, str]], *args: Any) -> SkillResult:
    try:
        result.verified, result.seen = check(*args)
    except Exception as exc:
        log.info("window read-back failed (%s)", type(exc).__name__)
        result.verified, result.seen = None, ""
    return result


def _front_check(b: AppsBackend, w: WindowInfo) -> tuple[bool | None, str]:
    front = b.foreground()
    if front is not None and front.hwnd == w.hwnd:
        return True, f"{_app(w)} is the window in front"
    if front is None:
        return False, "no app window is in front"
    return False, f"{front.app or 'another window'} is in front, not {_app(w)}"


def _placement_check(b: AppsBackend, w: WindowInfo, state: str, before: str = "") -> tuple[bool | None, str]:
    """``before``: how it was. A minimised window goes back to what it was before that, a maximised one to normal."""
    now = b.placement(w.hwnd)
    want = {"minimize": "minimized", "maximize": "maximized"}.get(state)
    ok = now == want if want else now != "minimized" and not (before == now == "maximized")
    return ok, f"{_app(w)} reads {now}"


def _filled_check(b: AppsBackend, w: WindowInfo, screen: Screen) -> tuple[bool | None, str]:
    ok, seen = _placement_check(b, w, "maximize")
    there, where = _display_check(b, w, screen)
    return bool(ok and there), f"{seen}; {where}"


def _frame_check(b: AppsBackend, w: WindowInfo, rect: Rect) -> tuple[bool | None, str]:
    got = b.frame_rect(w.hwnd)
    if all(abs(a - c) <= _FRAME_SLACK for a, c in zip(got, rect)):
        return True, f"{_app(w)} sits at {got[0]},{got[1]} ({got[2]}x{got[3]})"
    return None, ""  # an app may keep a minimum size: not where asked to the pixel, but not plainly unmoved


def _frames_check(b: AppsBackend, pairs: list[tuple[WindowInfo, Rect]]) -> tuple[bool | None, str]:
    seen = []
    for w, rect in pairs:
        ok, what = _frame_check(b, w, rect)
        if not ok:
            return None, ""
        seen.append(what)
    return True, "; ".join(seen)


def _display_check(b: AppsBackend, w: WindowInfo, screen: Screen) -> tuple[bool | None, str]:
    now = screen_of(b.frame_rect(w.hwnd), b.screens())
    if now is not None and now.id == screen.id:
        return True, f"{_app(w)} is on display {screen.id}"
    return False, f"{_app(w)} is on display {now.id if now else '?'}, not {screen.id}"


def _topmost_check(b: AppsBackend, w: WindowInfo, on: bool) -> tuple[bool | None, str]:
    now = b.is_topmost(w.hwnd)
    return now == on, f"{_app(w)} {'stays' if now else 'does not stay'} on top"


def _gone_check(b: AppsBackend, windows: list[WindowInfo]) -> tuple[bool | None, str]:
    end = time.monotonic() + READ_BACK_S
    left = list(windows)
    while True:
        left = [w for w in left if b.is_window(w.hwnd)]
        if not left:
            return True, f"no {_app(windows[0])} window from before is still open"
        if time.monotonic() >= end:
            return None, ""  # the process ended; its windows may take a moment longer
        time.sleep(0.05)


def _window_facts(w: WindowInfo, b: AppsBackend | None = None, screens: list[Screen] | None = None) -> dict[str, Any]:
    facts: dict[str, Any] = {"id": w.hwnd, "app": w.app, "title": short_title(w.title)}
    if b is not None:
        try:
            state = b.placement(w.hwnd)
            if state != "normal":
                facts["state"] = state
        except Exception:
            pass
    if screens and len(screens) > 1:
        s = screen_of(w.rect, screens)
        if s is not None:
            facts["display"] = s.id
    if w.elevated:
        facts["admin"] = True
    return facts


def _label(w: WindowInfo) -> str:
    """How a window is named in a summary for the model."""
    title = short_title(w.title, 40)
    return f"{w.app} ({title})" if title and w.app else (w.app or title or "the window")


def _targets(b: AppsBackend, target: str | None) -> tuple[list[WindowInfo], str]:
    """The windows ``target`` names; the front window when it names none."""
    text = clean_target(str(target or ""))
    if text.lower() in _FRONT_WORDS:
        front = b.foreground()
        return ([front], "front") if front is not None and not front.own else ([], "")
    return match_windows(text, b.windows())


def _wait_opening(names: set[str] | None) -> None:
    """An app Voxling started a moment ago has no window yet: "open Excel and maximise it"."""
    end = time.monotonic() + OPENING_WAIT_S
    while new_window.opening(names) and time.monotonic() < end:
        time.sleep(0.05)


def _opened_window(b: AppsBackend) -> WindowInfo | None:
    hwnd = new_window.last_opened()
    w = b.window_info(hwnd) if hwnd and b.is_window(hwnd) else None
    return w if w is not None and not w.own else None


def _named(b: AppsBackend, target: str | None) -> tuple[list[WindowInfo], str]:
    """The windows meant, front first, for actions that lose nothing: also "the app you opened", a document's name, a
    name in the user's language; and the window of an app that is only just starting."""
    text = clean_target(str(target or ""))
    if text.lower() in _FRONT_WORDS:
        if new_window.opening():  # "open Excel, then maximise it": it is the one on its way, not the one in front
            _wait_opening(None)
            opened = _opened_window(b)
            if opened is not None:
                return [opened], "front"
        return _targets(b, target)
    m = _OPENED.fullmatch(text)
    if m:
        what = clean_target(m.group("what") or m.group("what_ar") or "")
        _wait_opening(None)
        opened = _opened_window(b)
        plain = not what or not [x for x in _key(what).split() if x not in _NOISE_WORDS] or what in (
            "البرنامج", "النافذة", "الشباك", "التطبيق")
        found, how = ([], "") if plain else find_windows(what, b.windows())
        if opened is not None and (plain or any(w.hwnd == opened.hwnd for w in found)):
            return [opened], "title"
        return found, how
    found, how = find_windows(text, b.windows())
    if not found:
        name = _local_name(text) or app_query(text)
        names = set(APP_ALIASES.get(name, ())) | {name.replace(" ", "")}
        if new_window.opening(names):
            _wait_opening(names)
            found, how = find_windows(text, b.windows())
    return found, how


def _no_match(target: str | None) -> SkillResult:
    text = clean_target(str(target or ""))
    if not text or text.lower() in _FRONT_WORDS:
        return _fail("There is no window in front to act on.", N_("There is no window in front to act on."))
    return _fail(f'No open window matches "{text}".', fmt('No open window matches "{name}".', name=text))


def _elevated(w: WindowInfo) -> SkillResult:
    return _fail(f"{w.app or 'That window'} runs as administrator, so it cannot be controlled.",
                 fmt("{app} runs as administrator, so Voxling cannot control it.", app=w.app or "This window"))


def _ruled(app: str, title: str = "") -> SkillResult | None:
    """The refusal when Settings > Apps keeps Voxling out of the app this turned out to be."""
    a = access.current()
    why = a.refusal(app, title) if a is not None else ""
    if not why:
        return None
    ask = a is not None and a.level(app) == access.ASK
    return _fail(f"Not done: this is {app} now, and the user's own setting in Settings > Apps "
                 + ("asks them first. Call the skill again with its name, so that they are asked." if ask else
                    "keeps Voxling out of it."), why)


def _kept_out(w: WindowInfo) -> str:
    """How much of a window a list may tell: "" all of it, "name" only its app (blocked), "all" nothing (hidden)."""
    a = access.current()
    level = a.level(w.app) if a is not None else access.ALLOW
    return "all" if level == access.HIDE else "name" if level == access.BLOCK else ""


def _one(b: AppsBackend, target: str | None) -> tuple[WindowInfo | None, SkillResult | None]:
    """The single window to act on (the front-most match)."""
    found, _how = _named(b, target)
    if not found:
        return None, _no_match(target)
    w = found[0]
    if w.own:
        return None, _no_match(target)
    if (kept := _ruled(w.app, w.title)) is not None:
        return None, kept
    if w.elevated:
        return None, _elevated(w)
    return w, None


def _skill(name: str, summary: str, params: dict[str, Any], fn: Callable[[dict[str, Any], SkillContext], SkillResult],
           *, describe: Callable[[dict[str, Any]], str], risk: Callable[[dict[str, Any], SkillContext], Risk] | None = None
           ) -> None:
    async def do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
        try:
            return await asyncio.to_thread(fn, dict(args or {}), ctx)
        except OwnWindowError:
            return _fail("Voxling does not act on its own windows.", N_("Voxling does not act on its own windows."))
        except WindowGoneError:
            return _fail("The window closed before Voxling could act on it.",
                         N_("The window closed before Voxling could act on it."))
        except NotRespondingError:
            return _fail("The app is not responding.", N_("The app is not responding, so Voxling left it alone."))
        except Exception as exc:
            log.warning("%s failed: %s", name, type(exc).__name__)  # never the message: it may hold a title
            return _fail(f"{name} failed.", N_("Something went wrong while arranging the windows."))

    register(FunctionSkill(name=name, summary=summary, params=params, do=do, describe_fn=describe, risk_fn=risk))


def _obj(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        schema["required"] = required
    return schema


_TARGET = {"type": "string", "description": "App name (e.g. 'chrome'), a document's name, words from a window title, "
                                            "or '#<id>' from apps.list. Empty: the window in front."}
_DISPLAY = {"type": "string", "description": "current (default), primary, next, previous, left, right, or a "
                                             "display number."}


def _target_text(args: dict[str, Any], key: str = "target") -> str:
    text = clean_target(str(args.get(key) or ""))
    return text if text.lower() not in _FRONT_WORDS else marked(N_("the front window"))


# --------------------------------------------------------------------------- apps.open


def _open_risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    name = clean_target(str(args.get("name") or ""))
    verdict = _text_verdict(name, "open")
    if verdict is not None and verdict.decision == "deny":
        return Risk("deny", verdict.reason, "system")
    # Kind "command": a shell runs whatever it is given, so even with "Ask before risky actions"
    # turned off this always asks.
    if is_system_tool_name(name):
        return Risk("confirm", fmt('"{name}" opens a command shell or a system tool, so Voxling asks first.',
                                   name=short_title(name, 40)), "command")
    if _opens_program_file(name):
        return Risk("confirm", fmt('"{name}" is a program or script file, and opening it runs it.',
                                   name=short_title(name, 40)), "command")
    return SAFE


def _program_behind(b: AppsBackend, kind: str, value: str) -> str:
    """The program a shortcut starts ("" when unknown or not a shortcut); backends may not say."""
    program_of = getattr(b, "program_of", None)
    if kind != "shortcut" or not callable(program_of):
        return ""
    try:
        return str(program_of(kind, value) or "")
    except Exception:
        log.debug("reading a shortcut's program failed")
        return ""


def _open(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    name = clean_target(str(args.get("name") or ""))
    if not name:
        return _fail("No app name was given.", N_("Which app should Voxling open?"))
    if classify_target(name) is not None or looks_like_path(name):
        return _fail("That is a web address or a path, not an app name; use the web or files skills.",
                     fmt('"{name}" is not an app name.', name=short_title(name, 40)))
    b = backend()
    hit = b.resolve(name)
    if hit is None:
        return _fail(f'No app called "{name}" was found on this PC.',
                     fmt('Could not find an app called "{name}".', name=name))
    kind, value, display = hit
    if kind in ("url", "path"):
        return _fail("That is not an app.", fmt('"{name}" is not an app name.', name=short_title(name, 40)))
    if resolved_is_system_tool(kind, value) and not is_system_tool_name(name):
        # The user asked for something that turned out to be a shell: ask by its real name, so they are asked.
        return _fail(f'"{name}" turned out to be {display}, a command shell or system tool; ask for it by that name.',
                     fmt('"{name}" opens {app}, a command shell or system tool. Ask for {app} by name.',
                         name=short_title(name, 40), app=display))
    program = _program_behind(b, kind, value) if not is_system_tool_name(name) else ""
    if program and resolved_is_system_tool("exe", program):
        # A shortcut called "Notes" may start powershell.exe: its name was checked, not what it runs.
        return _fail(f'"{name}" turned out to start {os.path.basename(program)}; ask for it by that name.',
                     fmt('"{name}" opens {app}, a command shell or system tool. Ask for {app} by name.',
                         name=short_title(name, 40), app=os.path.basename(program)))
    for app in app_rules.programs_of(b, hit) if access.current() is not None else ():
        if (kept := _ruled(app)) is not None:
            return kept
    # Launch the very hit checked above: resolving the name again could find something else.
    opener = getattr(b, "open_resolved", None)
    result = opener(name, hit) if callable(opener) else b.open(name)
    if result.ok:
        return SkillResult(True, f"Opened {display}.", {"app": display})
    if result.error == "no_target":
        return _fail(f'No app called "{name}" was found.', fmt('Could not find an app called "{name}".', name=name))
    if result.error == "cancelled":
        return _fail(f"Opening {display} was cancelled.", fmt("Opening {app} was cancelled.", app=display))
    return _fail(f"Windows could not open {display}.", fmt("Windows could not open {app}.", app=display))


# --------------------------------------------------------------------------- apps.open_file_with

_RUNNABLE_SUFFIXES = tuple("." + ext for ext in RUNNABLE_EXTENSIONS)


def _open_with_risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    from .files import is_runnable, is_secret_file

    app = clean_target(str(args.get("app") or ""))
    raw = clean_target(str(args.get("path") or ""))
    if is_system_tool_name(app):
        return Risk("confirm", fmt('Opening a file with "{name}" may run it as a command, so Voxling asks first.',
                                   name=short_title(app, 40)), "command")
    try:
        path = ctx.resolve_path(str(args.get("path") or ""))  # the file _open_with will really open
    except UnsafePath as exc:
        return Risk("deny", exc.message, "files")
    except (ValueError, OSError):
        path = None
    if (path is not None and is_runnable(path)) or raw.lower().rstrip(". ").endswith(_RUNNABLE_SUFFIXES):
        name = path.name if path is not None else os.path.basename(raw) or raw
        return Risk("confirm", fmt('"{name}" is a program or script file, and opening it runs it.',
                                   name=short_title(name, 40)), "command")
    if path is not None and is_secret_file(path):
        return Risk("confirm", fmt('"{name}" looks like a key or password store.', name=path.name), "privacy")
    return SAFE


def _open_with(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    app = clean_target(str(args.get("app") or ""))
    raw = str(args.get("path") or "")
    try:
        path = ctx.resolve_path(raw)
    except UnsafePath as exc:
        return _fail("Voxling does not open that path.", exc.message)
    except ValueError:
        return _fail("No file was given.", N_("Which file should Voxling open?"))
    if not path.exists():
        return _fail("The file does not exist.", fmt('Could not find the file "{name}".', name=path.name or str(path)))
    b = backend()
    hit = b.resolve(app) if app and classify_target(app) is None and not looks_like_path(app) else None
    if hit is None:
        return _fail(f'No app called "{app}" was found.', fmt('Could not find an app called "{name}".', name=app))
    kind, value, display = hit
    if resolved_is_system_tool(kind, value) and not is_system_tool_name(app):
        return _fail(f'"{app}" turned out to be {display}; ask for it by that name.',
                     fmt('"{name}" opens {app}, a command shell or system tool. Ask for {app} by name.',
                         name=short_title(app, 40), app=display))
    if kind not in ("exe", "shortcut"):
        return _fail(f"{display} cannot be started with a file by Voxling (it is a Store app or a page).",
                     fmt("Voxling cannot open a file with {app}. Open the file from the app instead.", app=display))
    program = _program_behind(b, kind, value) if not is_system_tool_name(app) else ""
    if program and resolved_is_system_tool("exe", program):
        return _fail(f'"{app}" turned out to start {os.path.basename(program)}; ask for it by that name.',
                     fmt('"{name}" opens {app}, a command shell or system tool. Ask for {app} by name.',
                         name=short_title(app, 40), app=os.path.basename(program)))
    for used in app_rules.programs_of(b, hit) if access.current() is not None else ():
        if (kept := _ruled(used)) is not None:
            return kept
    try:
        b.open_with(kind, value, str(path))
    except ValueError:
        return _fail(f"{display} cannot be started with a file by Voxling.",
                     fmt("Voxling cannot open a file with {app}. Open the file from the app instead.", app=display))
    except OSError as exc:
        code = getattr(exc, "winerror", None) or 0
        if code == 1223:
            return _fail(f"Opening the file with {display} was cancelled.", fmt("Opening {app} was cancelled.", app=display))
        return _fail(f"Windows could not open the file with {display}.", fmt("Windows could not open {app}.", app=display))
    return SkillResult(True, f"Opened {path.name} with {display}.", {"app": display, "path": str(path)})


# --------------------------------------------------------------------------- apps.close / force_quit / switch_to

# Processes that keep Windows itself running: never force-quit.
_PROTECTED_PROCESSES = frozenset({"explorer", "dwm", "csrss", "winlogon", "wininit", "lsass", "services", "smss",
                                  "svchost", "system", "sihost", "fontdrvhost", "ctfmon", "logonui", "taskhostw",
                                  "startmenuexperiencehost", "shellexperiencehost", "searchhost", "textinputhost"})


def _close(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    b = backend()
    found, how = _targets(b, args.get("target"))
    found = [w for w in found if not w.own]
    if not found:
        return _no_match(args.get("target"))
    if how == "title" and len({w.app for w in found}) > 1:
        names = sorted({w.app for w in found if _kept_out(w) != "all"})
        return _fail(f"Several apps have a window like that: {', '.join(names)}. Say which one.",
                     N_("Several windows match. Say which app to close."),
                     matches=[_window_facts(w) for w in found[:10] if not _kept_out(w)])
    if how in ("title", "front"):
        found = found[:1]  # one window by its title; every window when the app is named
    if (kept := next(filter(None, (_ruled(w.app, w.title) for w in found)), None)) is not None:
        return kept
    if any(w.elevated for w in found):
        return _elevated(next(w for w in found if w.elevated))
    asked = [w for w in found if b.close(w.hwnd)]
    end = time.monotonic() + CLOSE_WAIT_S
    still = list(asked)
    while still and time.monotonic() < end:
        time.sleep(0.05)
        still = [w for w in still if b.is_window(w.hwnd)]
    closed = len(asked) - len(still)
    app = found[0].app or "the app"
    data = {"app": app, "asked": len(asked), "closed": closed, "still_open": len(still)}
    if not asked:
        return _fail(f"{app} did not accept the request to close.", fmt("{app} did not close.", app=app), **data)
    if still:  # not "verified False": the app is asking the user about unsaved work, and the user decides
        return SkillResult(True, f"Asked {len(asked)} {app} window(s) to close; {len(still)} still open, probably "
                                 f"asking about unsaved work. The user decides there.", data)
    # The windows were looked up again until they were gone: that is the read-back.
    return SkillResult(True, f"Closed {closed} {app} window(s).", data, verified=True,
                       seen=f"none of the {closed} {app} window(s) is open any more")


def _force_quit_risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    # Kind "quit", not "system": unsaved work is lost, so turning off "Ask before risky actions" never skips it.
    return Risk("confirm", fmt('Force quitting "{name}" ends it at once; anything not saved is lost.',
                               name=short_title(_target_text(args), 40)), "quit")


def _force_quit(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    b = backend()
    found, how = _targets(b, args.get("target"))
    found = [w for w in found if not w.own]
    if not found:
        return _no_match(args.get("target"))
    if how in ("title", "front"):
        found = found[:1]
    if (kept := next(filter(None, (_ruled(w.app, w.title) for w in found)), None)) is not None:
        return kept
    pids = sorted({w.pid for w in found if w.pid and w.pid != os.getpid()})
    app = found[0].app or "the app"
    # Every matched window: a title match can mix an app's window with Explorer's.
    kept = next((w for w in found if (w.app or "").lower().removesuffix(".exe") in _PROTECTED_PROCESSES), None)
    if kept is not None:
        return _fail(f"{kept.app} keeps Windows running; Voxling will not force it to quit.",
                     fmt("{app} keeps Windows itself running, so Voxling will not force it to quit.", app=kept.app))
    if any(w.elevated for w in found):
        return _elevated(next(w for w in found if w.elevated))
    if not pids:
        return _no_match(args.get("target"))
    ended = sum(1 for pid in pids if b.terminate(pid))
    data = {"app": app, "processes": len(pids), "ended": ended}
    if not ended:
        return _fail(f"Windows would not end {app}.", fmt("Windows would not end {app}.", app=app), **data)
    return _read_back(SkillResult(True, f"Force quit {app} ({ended} process(es)).", data), _gone_check, b, found)


def _switch_to(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    b = backend()
    target = clean_target(str(args.get("target") or ""))
    if not target:
        return _fail("No app or window was named.", N_("Which app or window should Voxling switch to?"))
    w, problem = _one(b, target)
    if problem:
        return problem
    assert w is not None
    if b.activate(w.hwnd):
        return _read_back(SkillResult(True, f"Switched to {_label(w)}.", _window_facts(w)), _front_check, b, w)
    return _fail(f"Windows did not bring {w.app} to the front.",
                 fmt("Windows did not let Voxling bring {app} to the front.", app=w.app or "the window"))


# --------------------------------------------------------------------------- apps.list / front


def _list(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    b = backend()
    wins = [w for w in b.windows() if not w.own and _kept_out(w) != "all"]  # a hidden app is not mentioned
    screens = b.screens() if len(wins) else []
    apps: dict[str, int] = {}
    for w in wins:
        apps[w.app or "?"] = apps.get(w.app or "?", 0) + 1
    listed = [{"app": w.app, "blocked": True} if _kept_out(w) else _window_facts(w, b, screens)
              for w in wins[:MAX_LISTED]]
    running = [{"app": a, "windows": n} for a, n in apps.items()]
    summary = (f"{len(wins)} window(s) open in {len(apps)} app(s): "
               + ", ".join(f"{a} ({n})" for a, n in apps.items()) + "." if wins else "No app windows are open.")
    data: dict[str, Any] = {"windows": listed, "apps": running}
    if len(wins) > MAX_LISTED:
        data["more"] = len(wins) - MAX_LISTED
    return SkillResult(True, summary, data)


def _front(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    b = backend()
    w = b.foreground()
    if w is None or w.own:
        return SkillResult(True, "No app window is in front (the desktop, or only Voxling).", {})
    if (kept := _kept_out(w)):
        return SkillResult(True, "The window in front is one the user keeps Voxling out of (Settings > Apps)"
                           + (f": {w.app}." if kept == "name" else "."), {"blocked": True})
    return SkillResult(True, f"In front: {_label(w)}.", _window_facts(w, b, b.screens()))


# --------------------------------------------------------------------------- apps.show_desktop / window_state

_minimised_by_us: list[int] = []
_minimised_lock = threading.Lock()


def _show_desktop(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    b = backend()
    if args.get("undo"):
        with _minimised_lock:
            hwnds = list(_minimised_by_us)
            _minimised_by_us.clear()
        restored = 0
        for hwnd in reversed(hwnds):  # back to front, so the one that was in front ends in front
            try:
                if b.is_window(hwnd) and b.placement(hwnd) == "minimized" and b.show(hwnd, "show"):
                    restored += 1
            except (OwnWindowError, WindowGoneError, NotRespondingError):
                continue
        back = [h for h in hwnds if b.is_window(h)]
        return _read_back(SkillResult(True, f"Brought back {restored} window(s).", {"restored": restored}),
                          _restored_check, b, back)
    done: list[int] = []
    for w in b.windows():
        if w.own or w.elevated or b.placement(w.hwnd) == "minimized":
            continue
        try:
            if b.show(w.hwnd, "minimize"):
                done.append(w.hwnd)
        except (OwnWindowError, WindowGoneError, NotRespondingError):
            continue
    with _minimised_lock:
        _minimised_by_us[:] = done
    return _read_back(SkillResult(True, f"Minimised {len(done)} window(s); the desktop is showing.",
                                  {"minimized": len(done)}), _desktop_check, b)


def _desktop_check(b: AppsBackend) -> tuple[bool | None, str]:
    """Every app window Voxling may act on is minimised now."""
    up = [w for w in b.windows() if not w.own and not w.elevated and b.placement(w.hwnd) != "minimized"]
    if up:
        return False, f"{len(up)} window(s) are still showing ({_app(up[0])} among them)"
    return True, "every app window reads minimized"


def _restored_check(b: AppsBackend, hwnds: list[int]) -> tuple[bool | None, str]:
    down = [h for h in hwnds if b.placement(h) == "minimized"]
    if down:
        return False, f"{len(down)} of {len(hwnds)} window(s) still read minimized"
    return True, f"{len(hwnds)} window(s) read not minimized"


_STATES = ("minimize", "maximize", "restore")
# The other words models use for them ("state": "maximized" was refused, and cost the user a second try).
_STATE_WORDS = {
    "minimize": "minimize minimise minimized minimised min hide hidden iconify",
    "maximize": "maximize maximise maximized maximised max full full_screen fullscreen fill whole bigger",
    "restore": "restore restored normal unmaximize unmaximise unminimize unminimise back put_back previous original "
               "windowed show",
}
_STATE_OF = {word: state for state, words in _STATE_WORDS.items() for word in words.split()}


def _state_of(raw: Any) -> str:
    word = re.sub(r"[\s\-]+", "_", str(raw or "").strip().lower())
    return _STATE_OF.get(word) or _STATE_OF.get(word.replace("_window", "").replace("_screen", ""), "")


# Where a window was before Voxling moved it, so that "put it back" also undoes a half or another screen.
_was: dict[int, dict[str, Any]] = {}


def _remember(b: AppsBackend, place: dict[str, Any] | None) -> None:
    if place is None:
        return
    try:
        args = dict(place["args"], put=b.frame_rect(int(place["args"]["hwnd"])))
    except Exception:  # noqa: BLE001 - "put it back" then does what Windows' own Restore does
        return
    with _minimised_lock:
        if len(_was) > 64:
            _was.clear()
        _was[int(args["hwnd"])] = args


def _place_before(b: AppsBackend, hwnd: int) -> dict[str, Any] | None:
    """Where it was before Voxling moved it, while it still is where Voxling put it."""
    with _minimised_lock:
        was = _was.pop(hwnd, None)
    if was is None or was.get("placement") not in ("normal", "maximized"):
        return None
    return was if all(abs(x - y) <= _FRAME_SLACK for x, y in zip(b.frame_rect(hwnd), was["put"])) else None


def _can_fill(b: AppsBackend, hwnd: int) -> bool:
    ask = getattr(b, "can_fill", None)
    return bool(ask(hwnd)) if callable(ask) else True


def _owner_of(b: AppsBackend, w: WindowInfo) -> WindowInfo | None:
    """The app's window behind a dialog of a fixed size: "maximise it" with a message box open means the app."""
    ask = getattr(b, "owner", None)
    hwnd = int(ask(w.hwnd) or 0) if callable(ask) else 0
    owner = b.window_info(hwnd) if hwnd else None
    return owner if owner is not None and not owner.own and not owner.elevated and _can_fill(b, hwnd) else None


def _place(b: AppsBackend, w: WindowInfo) -> dict[str, Any] | None:
    """How a window sits now (place, size, state, on top), to put it back with ``undo.window``."""
    from .undo import step

    try:
        return step("undo.window", hwnd=int(w.hwnd), pid=int(w.pid or 0), app=w.app or "",
                    rect=[int(v) for v in b.frame_rect(w.hwnd)], placement=b.placement(w.hwnd),
                    topmost=bool(b.is_topmost(w.hwnd)))
    except Exception:  # noqa: BLE001 - without it the change simply cannot be undone
        return None


def _back(result: SkillResult, *places: dict[str, Any] | None) -> SkillResult:
    if result.ok and result.verified is not False and places and all(p is not None for p in places):
        result.undo = [p for p in places if p is not None]
    return result


def _window_state(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    state = _state_of(args.get("state"))
    if state not in _STATES:
        return _fail("Unknown window state: use maximize, minimize or restore.",
                     N_("Voxling can minimise, maximise or restore a window."))
    b = backend()
    w, problem = _one(b, args.get("target"))
    if problem:
        return problem
    assert w is not None
    if state == "maximize" and not _can_fill(b, w.hwnd):
        owner = _owner_of(b, w)
        if owner is None:
            return _fail(f"{_app(w)} has a window of a fixed size: it cannot fill the screen.",
                         fmt("{app} has a fixed size, so it cannot fill the screen.", app=w.app or "The window"))
        w = owner
    now, before = b.placement(w.hwnd), _place(b, w)
    if state == "maximize" and now == "maximized":
        return SkillResult(True, f"{_label(w)} already fills the screen.", _window_facts(w), verified=True,
                           seen=f"{_app(w)} reads maximized")
    was = _place_before(b, w.hwnd) if state == "restore" and now == "normal" else None
    if was is not None:  # Voxling put it on a half or another screen
        ok = b.move(w.hwnd, tuple(was["rect"]), raise_window=True)  # type: ignore[arg-type]
        ok = b.show(w.hwnd, "maximize") if ok and was["placement"] == "maximized" else ok
        if ok:
            check = ((_placement_check, b, w, "maximize") if was["placement"] == "maximized"
                     else (_frame_check, b, w, tuple(was["rect"])))
            return _back(_read_back(SkillResult(True, f"Put {_label(w)} back where it was.", _window_facts(w)), *check),
                         before)
    elif b.show(w.hwnd, state):
        done = {"minimize": "Minimised", "maximize": "Maximised", "restore": "Restored"}[state]
        return _back(_read_back(SkillResult(True, f"{done} {_label(w)}.", _window_facts(w)), _placement_check, b, w,
                                state, now), before)
    return _fail(f"{w.app} did not change.", fmt("{app} did not change.", app=w.app or "The window"))


# --------------------------------------------------------------------------- arranging


def _bad_display(spec: Any) -> SkillResult:
    return _fail(f'There is no display "{spec}".', fmt('There is no display called "{name}".', name=str(spec)))


def _arrange(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    position = str(args.get("position") or "")
    if position not in POSITIONS:
        return _fail("Unknown position.", N_("Voxling does not know that position."))
    b = backend()
    w, problem = _one(b, args.get("target"))
    if problem:
        return problem
    assert w is not None
    screens = b.screens()
    here = screen_of(b.frame_rect(w.hwnd), screens)
    screen = pick_screen(screens, args.get("display"), here)
    if screen is None:
        return _bad_display(args.get("display"))
    rect = position_rect(screen.work, position)
    before = _place(b, w)
    if position == "full" and _can_fill(b, w.hwnd):  # the whole screen is a maximised window, as a person makes it
        data = {**_window_facts(w), "position": position, "display": screen.id}
        if not new_window.fill(b, w.hwnd, screen):
            return _fail(f"{w.app} did not change.", fmt("{app} did not change.", app=w.app or "The window"), **data)
        _remember(b, before)
        return _back(_read_back(SkillResult(True, f"Maximised {_label(w)} on display {screen.id}.", data),
                                _filled_check, b, w, screen), before)
    ok = b.move(w.hwnd, rect, raise_window=True)
    data = {**_window_facts(w), "position": position, "display": screen.id, "rect": list(rect)}
    if not ok:
        return _fail(f"{w.app} did not move.", fmt("{app} would not move.", app=w.app or "The window"), **data)
    _remember(b, before)
    return _back(_read_back(SkillResult(True, f"Put {_label(w)} on the {position.replace('_', ' ')} of display "
                                        f"{screen.id}.", data), _frame_check, b, w, rect), before)


def _snap_pair(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    b = backend()
    left, problem = _one(b, args.get("left"))
    if problem:
        return problem
    right, problem = _one(b, args.get("right"))
    if problem:
        return problem
    assert left is not None and right is not None
    if left.hwnd == right.hwnd:
        found, _how = _named(b, args.get("right"))
        others = [w for w in found if w.hwnd != left.hwnd and not w.own and not w.elevated and not _ruled(w.app)]
        if not others:
            return _fail("Both names mean the same window.", N_("Both names mean the same window. Name two windows."))
        right = others[0]
    screens = b.screens()
    here = screen_of(b.frame_rect(left.hwnd), screens)
    screen = pick_screen(screens, args.get("display"), here)
    if screen is None:
        return _bad_display(args.get("display"))
    left_rect, right_rect = position_rect(screen.work, "left"), position_rect(screen.work, "right")
    before = (_place(b, left), _place(b, right))
    ok_left = b.move(left.hwnd, left_rect, raise_window=True)
    ok_right = b.move(right.hwnd, right_rect, raise_window=True)
    data = {"left": _window_facts(left), "right": _window_facts(right), "display": screen.id}
    if not (ok_left and ok_right):
        stuck = left if not ok_left else right
        return _fail(f"{stuck.app} would not move.", fmt("{app} would not move.", app=stuck.app or "A window"), **data)
    for place in before:
        _remember(b, place)
    return _back(_read_back(SkillResult(True, f"{_label(left)} is on the left and {_label(right)} on the right of "
                                        f"display {screen.id}.", data), _frames_check, b,
                            [(left, left_rect), (right, right_rect)]), *before)


def _move_to_display(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    b = backend()
    w, problem = _one(b, args.get("target"))
    if problem:
        return problem
    assert w is not None
    screens = b.screens()
    frame = b.frame_rect(w.hwnd)
    here = screen_of(frame, screens)
    screen = pick_screen(screens, args.get("display") or "next", here)
    if screen is None:
        return _bad_display(args.get("display"))
    if here is not None and screen.id == here.id:
        return SkillResult(True, f"{_label(w)} is already on display {screen.id}.", {**_window_facts(w),
                                                                                     "display": screen.id},
                           verified=True, seen=f"{_app(w)} is on display {screen.id}")
    state = b.placement(w.hwnd)
    before = _place(b, w)
    if state == "maximized":
        rect = position_rect(screen.work, "center")
    else:
        rect = map_rect(frame, here.work if here else screen.work, screen.work)
    ok = b.move(w.hwnd, rect, raise_window=True)
    if ok and state == "maximized":
        ok = b.show(w.hwnd, "maximize")
    data = {**_window_facts(w), "display": screen.id}
    if not ok:
        return _fail(f"{w.app} did not move.", fmt("{app} would not move.", app=w.app or "The window"), **data)
    _remember(b, before)
    return _back(_read_back(SkillResult(True, f"Moved {_label(w)} to display {screen.id}.", data), _display_check, b,
                            w, screen), before)


def _keep_on_top(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    on = args.get("on", True) is not False
    b = backend()
    w, problem = _one(b, args.get("target"))
    if problem:
        return problem
    assert w is not None
    was = None
    try:
        was = bool(b.is_topmost(w.hwnd))
    except Exception:  # noqa: BLE001
        pass
    if b.set_topmost(w.hwnd, on):
        what = "now stays on top of other windows" if on else "no longer stays on top"
        res = _read_back(SkillResult(True, f"{_label(w)} {what}.", {**_window_facts(w), "on_top": on}),
                         _topmost_check, b, w, on)
        if was is not None and was != on and res.verified is not False:
            from .undo import step

            res.undo = [step("undo.window", hwnd=int(w.hwnd), pid=int(w.pid or 0), app=w.app or "", topmost=was,
                             placement=b.placement(w.hwnd))]
        return res
    return _fail(f"{w.app} did not change.", fmt("{app} did not change.", app=w.app or "The window"))


# --------------------------------------------------------------------------- registration

_skill(
    "apps.open", "Open an installed app by name (e.g. 'notepad', 'excel', 'spotify'). Not for web pages or files.",
    _obj({"name": {"type": "string", "description": "The app's name."}}, ["name"]),
    _open, risk=_open_risk,
    describe=lambda a: fmt("Open {app}.", app=clean_target(str(a.get("name") or ""))),
)
_skill(
    "apps.open_file_with", "Open a file with a specific app (e.g. a .txt with Notepad++).",
    _obj({"path": {"type": "string", "description": "The file."},
          "app": {"type": "string", "description": "The app to open it with."}}, ["path", "app"]),
    _open_with, risk=_open_with_risk,
    describe=lambda a: fmt("Open {file} with {app}.", file=str(a.get("path") or ""),
                           app=clean_target(str(a.get("app") or ""))),
)
_skill(
    "apps.close", "Close an app (all its windows) or one window politely; an app with unsaved work asks the user.",
    _obj({"target": _TARGET}),
    _close,
    describe=lambda a: fmt("Close {target}.", target=_target_text(a)),
)
_skill(
    "apps.force_quit", "End an app at once without saving (only when it is stuck or the user says force quit).",
    _obj({"target": _TARGET}, ["target"]),
    _force_quit, risk=_force_quit_risk,
    describe=lambda a: fmt("Force quit {target}.", target=_target_text(a)),
)
_skill(
    "apps.switch_to", "Bring an open app or window to the front.",
    _obj({"target": _TARGET}, ["target"]),
    _switch_to,
    describe=lambda a: fmt("Switch to {target}.", target=_target_text(a)),
)
_skill(
    "apps.list", "List open windows (app, short title, id, state) and the apps running them.",
    _obj({}),
    _list,
    describe=lambda a: N_("List the open windows and apps."),
)
_skill(
    "apps.front", "Name the window in front. Its app, title and state.",
    _obj({}),
    _front,
    describe=lambda a: N_("Say which window is in front."),
)
_skill(
    "apps.show_desktop", "Minimise every window to show the desktop; undo=true brings them back.",
    _obj({"undo": {"type": "boolean", "description": "Bring back the windows minimised last time."}}),
    _show_desktop,
    describe=lambda a: N_("Bring the minimised windows back.") if a.get("undo") else N_("Minimise all windows."),
)
_skill(
    # No enum for the state: a model that wrote "maximized" was refused, and had to call again (``_state_of``).
    "apps.window_state", "Maximize, minimize, restore. A window by its app's name, its document's name, 'the app you "
                         "opened', or the one in front ('it'). Full screen is maximize; 'put it back' is restore.",
    _obj({"target": _TARGET, "state": {"type": "string", "description": "maximize, minimize, or restore (back to the "
                                                                        "size and place it had)."}}, ["state"]),
    _window_state,
    describe=lambda a: fmt(_STATE_SENTENCES.get(str(a.get("state") or ""), N_("Change how {target} is shown.")),
                           target=_target_text(a)),
)
_skill(
    "apps.arrange", "Put a window on a half, quarter, third, the centre or the whole of a display.",
    _obj({"target": _TARGET, "position": {"type": "string", "enum": list(POSITIONS)}, "display": _DISPLAY},
         ["position"]),
    _arrange,
    describe=lambda a: fmt("Put {target} on the {position} of the screen.", target=_target_text(a),
                           position=marked(_POSITION_NAMES.get(str(a.get("position") or ""), N_("chosen part")))),
)
_skill(
    "apps.snap_side_by_side", "Put two windows side by side (left and right halves of one display).",
    _obj({"left": _TARGET, "right": _TARGET, "display": _DISPLAY}, ["left", "right"]),
    _snap_pair,
    describe=lambda a: fmt("Put {left} and {right} side by side.", left=_target_text(a, "left"),
                           right=_target_text(a, "right")),
)
_skill(
    "apps.move_to_display", "Move a window to another display (next by default), keeping its place and size.",
    _obj({"target": _TARGET, "display": _DISPLAY}),
    _move_to_display,
    describe=lambda a: fmt("Move {target} to display {display}.", target=_target_text(a),
                           display=str(a.get("display") or "next")),
)
_skill(
    "apps.keep_on_top", "Keep a window above all others (on=false stops it).",
    _obj({"target": _TARGET, "on": {"type": "boolean"}}),
    _keep_on_top,
    describe=lambda a: (fmt("Keep {target} on top.", target=_target_text(a)) if a.get("on", True) is not False
                        else fmt("Stop keeping {target} on top.", target=_target_text(a))),
)


# --------------------------------------------------------------------------- the user's rules (Settings > Apps)


def _programs_named(args: dict[str, Any], ctx: SkillContext) -> list[str]:
    """The apps whose windows the call will act on (``_one``: the front-most match of each name)."""
    b = backend()
    found = [_named(b, args.get(key))[0][:1] for key in (("left", "right") if "left" in args else ("target",))]
    return [w.app for some in found for w in some if not w.own]


def _programs_closing(args: dict[str, Any], ctx: SkillContext) -> list[str]:
    found, how = _targets(backend(), args.get("target"))
    return [w.app for w in (found if how == "app" else found[:1]) if not w.own]


def _programs_opening(args: dict[str, Any], ctx: SkillContext) -> list[str]:
    name = clean_target(str(args.get("name") or args.get("app") or ""))
    if not name or classify_target(name) is not None or looks_like_path(name):
        return []
    b = backend()
    return app_rules.programs_of(b, b.resolve(name))


for _name in ("switch_to", "window_state", "arrange", "snap_side_by_side", "move_to_display", "keep_on_top"):
    app_rules.judge_by(f"apps.{_name}", _programs_named)
for _name in ("close", "force_quit"):
    app_rules.judge_by(f"apps.{_name}", _programs_closing)
for _name in ("open", "open_file_with"):
    app_rules.judge_by(f"apps.{_name}", _programs_opening)
