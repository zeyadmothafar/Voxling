"""Real mouse and keyboard input through ``SendInput``.

Every injected event carries ``OUR_TAG`` in ``dwExtraInfo`` so the low-level
hooks (``voxling.win.hooks``) can tell Voxling's input from the user's.

A ``paste`` event puts its text on the clipboard (kept out of the clipboard
history), presses Ctrl+V, and a little later puts the previous clipboard text
back, unless something else was copied meanwhile. When the clipboard cannot be
opened, the text is typed instead.

Manual smoke test (moves the pointer and taps Shift; never run by pytest):
``python -m voxling.win.input --selftest``
"""
from __future__ import annotations

import ctypes
import os
import logging
import re
import secrets
import sys
import threading
import time
from ctypes import wintypes
from typing import Callable, Sequence

from voxling.core.types import CommandError, InputBlocked, InputEvent
from voxling.win.dpi import ensure_dpi_aware

log = logging.getLogger("voxling.input")

# Marks events Voxling injected; the hooks ignore events that carry it. Drawn fresh for each run so
# another program cannot pass its own input off as Voxling's by copying a well-known number.
OUR_TAG: int = secrets.randbits(32) | 1

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_XDOWN = 0x0080
MOUSEEVENTF_XUP = 0x0100
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

WHEEL_DELTA = 120
MAX_NOTCHES = 100  # per scroll event; more than this is a mistake, not a scroll

VK_RETURN = 0x0D
VK_TAB = 0x09

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
HWND_MESSAGE = -3
PASTE_RESTORE_S = 2.5  # the app has this long to read the pasted text before the old text comes back
CLIPBOARD_TRIES = 25  # another app may hold the clipboard for a moment: try this many times, 10 ms apart
RELEASE_WAIT_S = 0.25  # release_all() waits at most this long for a post() stuck in SendInput
# Registered formats that keep pasted text out of Win+V history and the cloud clipboard.
_PRIVATE_FORMATS = ("ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory",
                    "CanUploadToCloudClipboard")

_SM_XVIRTUALSCREEN, _SM_YVIRTUALSCREEN, _SM_CXVIRTUALSCREEN, _SM_CYVIRTUALSCREEN = 76, 77, 78, 79

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


# button -> (down flag, up flag, mouseData)
_BUTTONS: dict[str, tuple[int, int, int]] = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 0),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 0),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 0),
    "x1": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, 1),
    "x2": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, 2),
}

# Virtual keys whose scan code has the E0 prefix. Without the flag Windows
# treats arrows, Home/End and friends as their numeric-keypad twins.
EXTENDED_VKS: frozenset[int] = frozenset(
    {
        0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,  # pageup pagedown end home left up right down
        0x2C, 0x2D, 0x2E,  # printscreen insert delete
        0x5B, 0x5C, 0x5D,  # left win, right win, menu
        0x6F, 0x90,  # numpad divide, numlock
        0xA3, 0xA5,  # right ctrl, right alt
        *range(0xA6, 0xB8),  # browser, volume, media and launch keys
    }
)

# Used only when voxling.core.keys cannot be imported (it is the source of truth).
_FALLBACK_VK: dict[str, int] = {
    **{chr(c): c - 32 for c in range(ord("a"), ord("z") + 1)},
    **{str(d): 0x30 + d for d in range(10)},
    **{f"f{n}": 0x6F + n for n in range(1, 25)},
    "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B,
    "enter": 0x0D, "tab": 0x09, "escape": 0x1B, "space": 0x20, "backspace": 0x08,
    "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "capslock": 0x14, "printscreen": 0x2C, "menu": 0x5D,
    "volumeup": 0xAF, "volumedown": 0xAE, "volumemute": 0xAD,
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}
_FALLBACK_ALIASES = {
    "control": "ctrl", "cmd": "win", "super": "win", "meta": "win", "windows": "win", "option": "alt",
    "return": "enter", "esc": "escape", "del": "delete", "pgup": "pageup", "pgdn": "pagedown",
}
_MODIFIER_NAMES = ("ctrl", "shift", "alt", "win")


# --------------------------------------------------------------------------- Win32 access (patched in tests)

_user32 = None


def _api():
    """user32 with prototypes set. Windows only."""
    global _user32
    if sys.platform != "win32":
        raise InputBlocked("Sending input needs Windows.")
    if _user32 is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        u.SendInput.restype = wintypes.UINT
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        u.GetSystemMetrics.restype = ctypes.c_int
        u.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
        u.MapVirtualKeyW.restype = wintypes.UINT
        u.VkKeyScanW.argtypes = [wintypes.WCHAR]
        u.VkKeyScanW.restype = ctypes.c_short
        u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u.GetCursorPos.restype = wintypes.BOOL
        _user32 = u
    return _user32


_clip_api = None


def _clip():
    """(user32, kernel32) with the clipboard prototypes set. Windows only."""
    global _clip_api
    if sys.platform != "win32":
        raise InputBlocked("The clipboard needs Windows.")
    if _clip_api is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        for name, res, args in (
            ("OpenClipboard", wintypes.BOOL, [wintypes.HWND]),
            ("CloseClipboard", wintypes.BOOL, []),
            ("EmptyClipboard", wintypes.BOOL, []),
            ("GetClipboardData", ctypes.c_void_p, [wintypes.UINT]),
            ("SetClipboardData", ctypes.c_void_p, [wintypes.UINT, ctypes.c_void_p]),
            ("IsClipboardFormatAvailable", wintypes.BOOL, [wintypes.UINT]),
            ("CountClipboardFormats", ctypes.c_int, []),
            ("EnumClipboardFormats", wintypes.UINT, [wintypes.UINT]),
            ("GetClipboardSequenceNumber", wintypes.DWORD, []),
            ("RegisterClipboardFormatW", wintypes.UINT, [wintypes.LPCWSTR]),
            ("CreateWindowExW", wintypes.HWND, [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                                 ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                                 wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]),
            ("DestroyWindow", wintypes.BOOL, [wintypes.HWND]),
        ):
            f = getattr(u, name)
            f.restype, f.argtypes = res, args
        for name, res, args in (
            ("GlobalAlloc", ctypes.c_void_p, [wintypes.UINT, ctypes.c_size_t]),
            ("GlobalLock", ctypes.c_void_p, [ctypes.c_void_p]),
            ("GlobalUnlock", wintypes.BOOL, [ctypes.c_void_p]),
            ("GlobalFree", ctypes.c_void_p, [ctypes.c_void_p]),
            ("GlobalSize", ctypes.c_size_t, [ctypes.c_void_p]),
        ):
            f = getattr(k, name)
            f.restype, f.argtypes = res, args
        _clip_api = (u, k)
    return _clip_api


def _open_clipboard(hwnd: int | None) -> bool:
    u, _k = _clip()
    for i in range(CLIPBOARD_TRIES):
        if u.OpenClipboard(hwnd):
            return True
        time.sleep(0.01)
    return False


def _clipboard_seq() -> int:
    """Windows bumps this number whenever the clipboard changes."""
    return int(_clip()[0].GetClipboardSequenceNumber())


def _clipboard_get_text() -> tuple[str, str] | None:
    """What is on the clipboard: ("text", text), ("empty", "") or ("other", ""). None when it is busy."""
    u, k = _clip()
    if not _open_clipboard(None):
        return None
    try:
        if not u.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return ("empty", "") if u.CountClipboardFormats() == 0 else ("other", "")
        handle = u.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ("other", "")
        ptr = k.GlobalLock(handle)
        if not ptr:
            return ("other", "")
        try:
            size = int(k.GlobalSize(handle)) // 2
            return ("text", ctypes.wstring_at(ptr, size).split("\0", 1)[0])
        finally:
            k.GlobalUnlock(handle)
    finally:
        u.CloseClipboard()


def _global_bytes(data: bytes) -> int | None:
    _u, k = _clip()
    handle = k.GlobalAlloc(GMEM_MOVEABLE, max(1, len(data)))
    if not handle:
        return None
    ptr = k.GlobalLock(handle)
    if not ptr:
        k.GlobalFree(handle)
        return None
    ctypes.memmove(ptr, data, len(data))
    k.GlobalUnlock(handle)
    return handle


# --------------------------------------------------------------------------- right-to-left paste

# Pasting Arabic into a web email's body left it running left to right (20 Dec, Gmail). In a browser (and in
# Outlook), text that is mostly right-to-left script goes on the clipboard as HTML too, each line a
# right-to-left paragraph; plain fields still take the plain text.
RTL_PASTE_APPS = frozenset({"chrome", "msedge", "brave", "firefox", "opera", "vivaldi", "arc", "chromium",
                            "outlook", "olk"})


def rtl_text(text: str) -> bool:
    """Most of the letters are in a right-to-left script (Arabic, Persian, Urdu, Hebrew)."""
    letters = [ch for ch in str(text or "") if ch.isalpha()]
    if len(letters) < 2:
        return False
    rtl = sum(1 for ch in letters if 0x0590 <= ord(ch) <= 0x08FF or 0xFB1D <= ord(ch) <= 0xFDFF
              or 0xFE70 <= ord(ch) <= 0xFEFF)
    return rtl / len(letters) >= 0.5


def rtl_html(text: str) -> str:
    """The HTML for right-to-left text: one ``<div dir="rtl">`` paragraph a line, aligned right."""
    from html import escape

    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "".join(f'<div dir="rtl" style="text-align:right">{escape(line) if line else "<br>"}</div>'
                   for line in lines)


def body_html(text: str, rtl: bool) -> str:
    """The HTML for a whole email body written in light Markdown (``core.mail_markup``): headings, lists, bold and
    links, one ``<div>`` paragraph for every other line (empty lines kept); each block right to left and aligned
    right when ``rtl``."""
    from voxling.core.mail_markup import parse, to_html

    return to_html(parse(text), rtl)


def cf_html(fragment: str, rtl: bool = True) -> bytes:
    """The Windows "HTML Format" clipboard data for an HTML fragment (UTF-8, with its byte offsets)."""
    head = ("Version:0.9\r\nStartHTML:{0:010d}\r\nEndHTML:{1:010d}\r\nStartFragment:{2:010d}\r\n"
            "EndFragment:{3:010d}\r\n")
    pre = f'<html><body dir="{"rtl" if rtl else "ltr"}"><!--StartFragment-->'
    post = "<!--EndFragment--></body></html>"
    size = len(head.format(0, 0, 0, 0).encode("ascii"))
    start_html = size
    start_frag = start_html + len(pre.encode("utf-8"))
    end_frag = start_frag + len(fragment.encode("utf-8"))
    end_html = end_frag + len(post.encode("utf-8"))
    return (head.format(start_html, end_html, start_frag, end_frag) + pre + fragment + post).encode("utf-8")


def _foreground_app() -> str:
    """The program of the window in front ("chrome"), "" when it can't be told."""
    if sys.platform != "win32":
        return ""
    try:
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        u.GetForegroundWindow.restype = wintypes.HWND
        hwnd = u.GetForegroundWindow()
        if not hwnd:
            return ""
        pid = wintypes.DWORD(0)
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        k.OpenProcess.restype = wintypes.HANDLE
        handle = k.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if not k.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return ""
            name = os.path.basename(buf.value).lower()
            return name[:-4] if name.endswith(".exe") else name
        finally:
            k.CloseHandle(handle)
    except Exception:  # noqa: BLE001 - "cannot tell" pastes plain text, as before
        return ""


# Tests replace this.
FOREGROUND_APP: Callable[[], str] = _foreground_app


def _clipboard_set_text(text: str | None, html: str | None = None, rtl: bool = True) -> int | None:
    """Put ``text`` on the clipboard (None: leave it empty), out of the clipboard history; with ``html``
    (a fragment), the same text as "HTML Format" too, for editors that take rich text.

    Returns the new sequence number, or None when the clipboard could not be had.
    """
    u, k = _clip()
    # A clipboard opened without a window loses its owner on EmptyClipboard, and SetClipboardData
    # then fails: own it with a message-only window that is never shown, destroyed right after.
    owner = u.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, HWND_MESSAGE, None, None, None)
    if not owner:
        return None  # without an owner EmptyClipboard would wipe the user's clipboard and the set would fail
    try:
        if not _open_clipboard(owner):
            return None
        try:
            if not u.EmptyClipboard():
                return None
            if text is not None:
                handle = _global_bytes(text.encode("utf-16-le") + b"\0\0")
                if handle is None:
                    return None
                if not u.SetClipboardData(CF_UNICODETEXT, handle):
                    k.GlobalFree(handle)
                    return None
                html_id = u.RegisterClipboardFormatW("HTML Format") if html else 0
                rich = _global_bytes(cf_html(html, rtl) + b"\0") if html_id else None
                if rich is not None and not u.SetClipboardData(html_id, rich):
                    k.GlobalFree(rich)
                for name in _PRIVATE_FORMATS:
                    fmt_id = u.RegisterClipboardFormatW(name)
                    flag = _global_bytes(b"\0\0\0\0")
                    if fmt_id and flag is not None and not u.SetClipboardData(fmt_id, flag):
                        k.GlobalFree(flag)
        finally:
            u.CloseClipboard()
        return _clipboard_seq()
    finally:
        if owner:
            u.DestroyWindow(owner)


# Clipboard formats whose data is not memory Voxling can copy (pictures as GDI handles, owner-drawn data), and the
# ones Windows makes by itself from another (plain text from Unicode text, a bitmap from a DIB).
_HANDLE_FORMATS = frozenset({2, 3, 9, 14, 0x80, 0x82, 0x83, 0x8E})
_SYNTHESIZED = {1: 13, 7: 13, 2: 8, 17: 8}  # CF_TEXT, CF_OEMTEXT <- CF_UNICODETEXT; CF_BITMAP, CF_DIBV5 <- CF_DIB
CLIPBOARD_KEEP_MAX = 64 * 1024 * 1024  # a bigger clipboard is not copied (it is not put back either)


def clipboard_save() -> list[tuple[int, bytes]] | None:
    """Everything on the clipboard that can be put back (text, HTML, pictures as DIB, files, app formats), as
    (format, bytes). [] for an empty clipboard; None when it is busy or too big to keep."""
    u, k = _clip()
    if not _open_clipboard(None):
        return None
    try:
        present: list[int] = []
        fmt_id = 0
        while True:
            fmt_id = int(u.EnumClipboardFormats(fmt_id) or 0)
            if not fmt_id:
                break
            present.append(fmt_id)
        out: list[tuple[int, bytes]] = []
        total = 0
        for fmt_id in present:
            if fmt_id in _HANDLE_FORMATS or _SYNTHESIZED.get(fmt_id) in present:
                continue
            handle = u.GetClipboardData(fmt_id)
            if not handle:
                continue
            size = int(k.GlobalSize(handle) or 0)
            ptr = k.GlobalLock(handle) if size else None
            if not ptr:
                continue
            try:
                total += size
                if total > CLIPBOARD_KEEP_MAX:
                    return None
                out.append((fmt_id, ctypes.string_at(ptr, size)))
            finally:
                k.GlobalUnlock(handle)
        return out
    finally:
        u.CloseClipboard()


def clipboard_put(text: str, html: str | None = None, rtl: bool = True) -> int | None:
    """Put ``text`` (and ``html``, a fragment, as "HTML Format") on the clipboard, out of its history. Returns the
    clipboard's new sequence number, or None when it could not be had."""
    body = str(text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    return _clipboard_set_text(body, html, rtl)


def clipboard_html() -> tuple[str, int] | None:
    """The "HTML Format" text on the clipboard with the clipboard's sequence number; None when it holds none."""
    u, k = _clip()
    html_id = u.RegisterClipboardFormatW("HTML Format")
    if not html_id or not _open_clipboard(None):
        return None
    try:
        handle = u.GetClipboardData(html_id) if u.IsClipboardFormatAvailable(html_id) else None
        size = int(k.GlobalSize(handle) or 0) if handle else 0
        ptr = k.GlobalLock(handle) if size else None
        if not ptr:
            return None
        try:
            data = ctypes.string_at(ptr, size)
        finally:
            k.GlobalUnlock(handle)
    finally:
        u.CloseClipboard()
    return data.split(b"\0", 1)[0].decode("utf-8", "replace"), _clipboard_seq()


def clipboard_free() -> bool:
    """Nobody has the clipboard open at this moment. A program that looks at every change of the clipboard (its
    history, a remote-desktop client, an Office program) keeps it open for a moment right after one, and a browser
    that cannot open it within some 25 ms gives its copy or paste up without a word (24 Dec 2026)."""
    u, _k = _clip()
    u.GetOpenClipboardWindow.restype = wintypes.HWND
    if u.GetOpenClipboardWindow():
        return False
    if not u.OpenClipboard(None):
        return False
    u.CloseClipboard()
    return True


_FORMAT_NAMES = {1: "text", 13: "text", 7: "text", 16: "locale", 2: "picture", 8: "picture", 17: "picture", 15: "files"}
_KNOWN_FORMATS = {"HTML Format": "html", "Rich Text Format": "rtf"}


def clipboard_facts() -> dict:
    """What the clipboard holds now, for a log line, without a word of it: its change counter, the kinds of data on
    it ("text", "html", "picture", "files", "rtf", "other") and the window class of the program that has it open
    ("" for none). Never the data, a title or a path."""
    u, _k = _clip()
    u.GetOpenClipboardWindow.restype = wintypes.HWND
    u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetClipboardFormatNameW.argtypes = [wintypes.UINT, wintypes.LPWSTR, ctypes.c_int]
    holder = u.GetOpenClipboardWindow()
    held = ""
    if holder:
        buf = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(holder, buf, 64)
        held = re.sub(r"[^A-Za-z0-9_.:#-]", "", buf.value)[:32] or "?"
    kinds: list[str] = []
    if _open_clipboard(None):
        try:
            fmt_id = 0
            while True:
                fmt_id = int(u.EnumClipboardFormats(fmt_id) or 0)
                if not fmt_id:
                    break
                kind = _FORMAT_NAMES.get(fmt_id)
                if kind is None:
                    name = ctypes.create_unicode_buffer(80)
                    u.GetClipboardFormatNameW(fmt_id, name, 80)
                    kind = _KNOWN_FORMATS.get(name.value, "other")
                if kind not in kinds:
                    kinds.append(kind)
        finally:
            u.CloseClipboard()
    else:
        kinds = ["busy"]
    return {"seq": _clipboard_seq(), "kinds": kinds, "held": held}


def clipboard_restore(saved: list[tuple[int, bytes]] | None, seq: int | None) -> bool:
    """Put back what ``clipboard_save`` kept, unless something else was copied since Voxling's own text went on
    (``seq``). True when it was put back."""
    if saved is None:
        return False
    u, k = _clip()
    if seq is not None and _clipboard_seq() != seq:
        return False  # the user (or an app) copied something since: that stays
    owner = u.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, HWND_MESSAGE, None, None, None)
    if not owner:
        return False
    try:
        if not _open_clipboard(owner):
            return False
        try:
            if not u.EmptyClipboard():
                return False
            for fmt_id, data in saved:
                handle = _global_bytes(data)
                if handle is not None and not u.SetClipboardData(fmt_id, handle):
                    k.GlobalFree(handle)
            return True
        finally:
            u.CloseClipboard()
    finally:
        u.DestroyWindow(owner)


def _send_input(inputs: Sequence[INPUT]) -> int:
    """Call SendInput; returns how many events Windows accepted."""
    if not inputs:
        return 0
    user32 = _api()
    array = (INPUT * len(inputs))(*inputs)
    return int(user32.SendInput(len(inputs), array, ctypes.sizeof(INPUT)))


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD), ("hwndActive", wintypes.HWND),
        ("hwndFocus", wintypes.HWND), ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND), ("rcCaret", wintypes.RECT),
    ]


_ES_PASSWORD = 0x0020
_GWL_STYLE = -16
_focus_api = None


def _focused_password_box() -> bool:
    """True when the keyboard focus is in a classic Windows edit box that hides what is typed.

    Catches the password boxes of ordinary Windows dialogs (and WinForms) without UI Automation.
    Browser and modern-app password fields are not seen here; the caller knows about those.
    """
    global _focus_api
    if sys.platform != "win32":
        return False
    try:
        if _focus_api is None:
            u = ctypes.WinDLL("user32", use_last_error=True)
            u.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(_GUITHREADINFO)]
            u.GetGUIThreadInfo.restype = wintypes.BOOL
            u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            u.GetClassNameW.restype = ctypes.c_int
            # 32-bit Python's user32 has no GetWindowLongPtrW (it is a macro there): GetWindowLongW.
            get_long = getattr(u, "GetWindowLongPtrW", None) or u.GetWindowLongW
            get_long.argtypes = [wintypes.HWND, ctypes.c_int]
            get_long.restype = ctypes.c_ssize_t
            _focus_api = (u, get_long)
        u, get_long = _focus_api
        info = _GUITHREADINFO()
        info.cbSize = ctypes.sizeof(_GUITHREADINFO)
        if not u.GetGUIThreadInfo(0, ctypes.byref(info)) or not info.hwndFocus:
            return False
        name = ctypes.create_unicode_buffer(128)
        u.GetClassNameW(info.hwndFocus, name, 128)
        if "edit" not in name.value.lower():  # the bit means something else for other classes
            return False
        return bool(get_long(info.hwndFocus, _GWL_STYLE) & _ES_PASSWORD)
    except Exception:  # noqa: BLE001 - cannot tell: the caller's own checks still apply
        return False


def _virtual_screen() -> tuple[int, int, int, int]:
    """(left, top, width, height) of the virtual screen in screen px."""
    user32 = _api()
    ensure_dpi_aware()
    m = user32.GetSystemMetrics
    return (m(_SM_XVIRTUALSCREEN), m(_SM_YVIRTUALSCREEN), m(_SM_CXVIRTUALSCREEN), m(_SM_CYVIRTUALSCREEN))


def _scan_code(vk: int) -> int:
    """The hardware scan code for a virtual key (0 when the layout has none)."""
    return int(_api().MapVirtualKeyW(vk, 0)) & 0xFF  # MAPVK_VK_TO_VSC


def _vk_for_char(ch: str) -> int | None:
    """The virtual key that types a character on the current layout."""
    res = int(_api().VkKeyScanW(ch))
    return None if res == -1 else res & 0xFF


# --------------------------------------------------------------------------- keys


def split_combo(text: str) -> tuple[str, ...]:
    """'Ctrl+Shift+T' -> ('ctrl', 'shift', 't'), through voxling.core.keys when it is there."""
    try:
        from voxling.core.keys import parse_combo
    except Exception:
        parse_combo = None
    if parse_combo is not None:
        return tuple(parse_combo(text))
    raw = text.strip().lower()
    if raw.endswith("++"):  # "ctrl++" means ctrl and the plus key
        parts = [p for p in raw[:-2].split("+") if p.strip()] + ["="]
    else:
        parts = [p for p in raw.split("+") if p.strip()]
    return tuple(_FALLBACK_ALIASES.get(p.strip(), p.strip()) for p in parts)


def key_to_vk(key: str) -> tuple[int, bool]:
    """Canonical key name -> (virtual-key code, needs KEYEVENTF_EXTENDEDKEY)."""
    name = key if len(key) == 1 else key.strip().lower()
    table: dict[str, int] = _FALLBACK_VK
    extended_names: frozenset[str] = frozenset()
    canonical = None
    try:
        from voxling.core import keys as _keys

        table, extended_names, canonical = _keys.VK, _keys.EXTENDED_KEYS, _keys.canonical
    except Exception:
        pass
    vk = table.get(name)
    if vk is None:
        vk = table.get(name.lower())
    if vk is None and canonical is not None:
        try:
            name = canonical(key)
            vk = table.get(name)
        except Exception:
            vk = None
    if vk is None:
        alias = _FALLBACK_ALIASES.get(name.lower())
        vk = table.get(alias) if alias else None
        if vk is None:
            vk = _FALLBACK_VK.get(alias or name.lower())
    if vk is None and len(name) == 1 and sys.platform == "win32":
        vk = _vk_for_char(name)
    if vk is None:
        raise CommandError(f'Unknown key "{key}".')
    return int(vk), (name in extended_names or int(vk) in EXTENDED_VKS)


# --------------------------------------------------------------------------- translation (pure)


def normalize_absolute(x: int, y: int, left: int, top: int, width: int, height: int) -> tuple[int, int]:
    """Screen px -> SendInput absolute coordinates (0..65535 over the virtual screen).

    Windows maps a normalised value back with ``value * span / 65536`` rounded
    down, so the plain ratio can land one pixel short. One extra unit keeps
    the result on the requested pixel for every span below 65536.
    """

    def axis(value: int, origin: int, span: int) -> int:
        if span <= 0:
            return 0
        offset = max(0, min(span - 1, int(value) - origin))
        return max(0, min(65535, (offset * 65536) // span + 1))

    return axis(x, left, width), axis(y, top, height)


def mouse_input(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, OUR_TAG)
    return inp


def key_input(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki = KEYBDINPUT(vk, scan, flags, 0, OUR_TAG)
    return inp


def still_move_input() -> INPUT | None:
    """A tagged absolute move to where the pointer already is, or None if Windows will not say where that is.

    The pointer does not move, but the event still travels through the
    low-level mouse hook (a relative move of 0,0 does not: Windows drops it).
    The hooks use this to prove they are alive.
    """
    user32 = _api()
    ensure_dpi_aware()
    pt = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(pt)):
        return None
    nx, ny = normalize_absolute(pt.x, pt.y, *_virtual_screen())
    return mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)


def unicode_inputs(text: str) -> list[INPUT]:
    """Down and up events for every UTF-16 code unit (surrogate pairs become two units)."""
    data = text.encode("utf-16-le", "surrogatepass")
    out: list[INPUT] = []
    for i in range(0, len(data), 2):
        unit = data[i] | (data[i + 1] << 8)
        out.append(key_input(scan=unit, flags=KEYEVENTF_UNICODE))
        out.append(key_input(scan=unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
    return out


def _blocked_message(sent: int, wanted: int) -> str:
    return (
        f"Windows blocked the input ({sent} of {wanted} events went through). "
        "The window may be running as administrator: Voxling cannot control it unless Voxling is started as "
        "administrator too."
    )


# --------------------------------------------------------------------------- a browser's address bar (pure)

# Programs whose windows are web browsers (as ``voxling.skills.browsers.WINDOW_APPS``).
BROWSER_APPS = frozenset({"chrome", "msedge", "brave", "firefox", "opera", "vivaldi", "chromium", "arc"})
# What browsers name their address bar in UI Automation: "Address and search bar" (Chrome, Edge, Brave),
# "Search with Google or enter address" (Firefox), and the same in the languages Voxling speaks.
ADDRESS_BAR_NAME = re.compile(
    r"address and search bar|address bar|\benter address\b|search or (?:type|enter) (?:a )?(?:web )?(?:url|address)|"
    r"\burl\b|omnibox|location bar|شريط العناوين|العنوان والبحث|barra de direcciones|"
    r"barre d.adresse|adres- en zoekbalk|adresbalk", re.I)


def is_address_bar(role: str, name: str, app: str = "") -> bool:
    """Is this control a browser's address bar? Typing there must replace what it holds: typed after the address
    already in it, the two run together ("https://example.com/pathhttps://example.org", 20 Dec)."""
    if app and app.strip().lower().removesuffix(".exe") not in BROWSER_APPS:
        return False
    return role in ("field", "combobox") and bool(ADDRESS_BAR_NAME.search(name or ""))


def select_all_first(events: Sequence[InputEvent]) -> list[InputEvent]:
    """``events`` with Ctrl+A just before the first text or paste, so the text replaces what the field holds."""
    out = list(events)
    at = next((i for i, ev in enumerate(out) if ev.kind in ("text", "paste")), None)
    if at is None:
        return out
    select = [InputEvent("key_down", key="ctrl"), InputEvent("key_down", key="a"),
              InputEvent("key_up", key="a"), InputEvent("key_up", key="ctrl")]
    return out[:at] + select + out[at:]


# --------------------------------------------------------------------------- backend


class SendInputBackend:
    """``InputBackend`` that drives the real mouse and keyboard.

    ``post`` may be called from any thread. ``release_all`` may be called from
    another thread while a ``post`` is in flight: it releases whatever is held
    and makes that ``post`` stop before its next event.
    """

    name = "sendinput"

    def __init__(self, *, text_chunk: int = 32, text_pause_s: float = 0.006,
                 paste_restore_s: float = PASTE_RESTORE_S) -> None:
        # Keys per SendInput call (a character, a Tab or an Enter each count once). A pause after each
        # call lets the app drain its queue: a window's message queue holds at most 10000 messages.
        self.text_chunk = max(1, int(text_chunk))
        self.text_pause_s = max(0.0, float(text_pause_s))  # pause after each chunk
        self.paste_restore_s = max(0.0, float(paste_restore_s))
        self._clip_lock = threading.Lock()
        self._clip_timer: threading.Timer | None = None  # puts the user's clipboard back
        self._clip_saved: tuple[str, str] | None = None  # what was on the clipboard before Voxling pasted
        self._clip_seq = 0  # the clipboard's sequence number right after Voxling set it
        self._clip_inflight = 0  # pastes between setting the clipboard and their Ctrl+V going in
        #: Screen px of the last pointer position Voxling set, or None.
        self.last_injected_pos: tuple[int, int] | None = None
        self._lock = threading.RLock()
        self._generation = 0  # bumped by release_all() to interrupt a running post()
        self._keys_down: dict[str, tuple[int, int, bool]] = {}  # name -> (vk, scan, extended)
        self._buttons_down: dict[str, None] = {}  # ordered set

    # ---- InputBackend

    def post(self, events: Sequence[InputEvent]) -> None:
        """Inject events in order. Blocks for ``sleep`` events. Raises InputBlocked."""
        gen = self._generation
        for ev in events:
            if self._generation != gen:
                return  # release_all() was called: stop quietly
            if ev.kind == "sleep":
                self._sleep(ev.ms / 1000.0, gen)
            elif ev.kind == "text":
                self._type_text(ev.text, gen)
            elif ev.kind == "paste":
                self._paste(ev.text, gen)
            else:
                self._send_one(ev, gen)

    def release_all(self) -> None:
        """Release every key and mouse button this backend is holding. Never raises.

        Safe on the Esc-twice thread: it never waits more than ``RELEASE_WAIT_S`` for a ``post`` that
        is stuck inside SendInput. Whatever could not be released stays listed, so the next call
        tries again.
        """
        # First, without the lock: a running post() stops before its next event.
        self._generation += 1
        got = self._lock.acquire(timeout=RELEASE_WAIT_S)
        try:
            if not got:
                log.warning("input is busy; releasing held keys and buttons without waiting for it")
            try:
                buttons = list(self._buttons_down)
                keys = list(self._keys_down.items())
            except RuntimeError:  # changed under us (no lock): a moment later it is settled
                buttons, keys = list(self._buttons_down), list(self._keys_down.items())
            inputs: list[INPUT] = []
            for button in reversed(buttons):
                _down, up, data = _BUTTONS[button]
                inputs.append(mouse_input(up, data=data))
            for _name, (vk, scan, extended) in reversed(keys):
                flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if extended else 0)
                inputs.append(key_input(vk=vk, scan=scan, flags=flags))
            if not inputs:
                return
            try:
                self._dispatch(inputs)
            except Exception as exc:
                log.warning("could not release held keys or buttons: %s", exc)
                return  # still listed: they may still be down
            for button in buttons:
                self._buttons_down.pop(button, None)
            for name, _ in keys:
                self._keys_down.pop(name, None)
        except Exception:  # noqa: BLE001 - the kill switch calls this: it must never raise
            log.warning("releasing held keys failed", exc_info=True)
        finally:
            if got:
                self._lock.release()

    # ---- additions

    def held(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """(keys, mouse buttons) this backend is currently holding down."""
        with self._lock:
            return tuple(self._keys_down), tuple(self._buttons_down)

    def translate(self, ev: InputEvent) -> list[INPUT]:
        """One mouse or key ``InputEvent`` -> the ``INPUT`` structs for it."""
        kind = ev.kind
        if kind in ("mouse_move", "mouse_down", "mouse_up", "scroll"):
            inputs: list[INPUT] = []
            if ev.x is not None and ev.y is not None:
                nx, ny = normalize_absolute(int(ev.x), int(ev.y), *_virtual_screen())
                inputs.append(mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny))
            elif kind == "mouse_move":
                raise CommandError("A pointer move needs a position.")
            if kind in ("mouse_down", "mouse_up"):
                if ev.button not in _BUTTONS:
                    raise CommandError(f'Unknown mouse button "{ev.button}".')
                down, up, data = _BUTTONS[ev.button]
                inputs.append(mouse_input(down if kind == "mouse_down" else up, data=data))
            elif kind == "scroll":
                # types.py: dy > 0 scrolls down (Windows: negative wheel data),
                # dx > 0 scrolls right (Windows: positive horizontal wheel data).
                # One event per notch: some apps treat a big delta as a single step.
                dy = max(-MAX_NOTCHES, min(MAX_NOTCHES, int(ev.dy)))
                dx = max(-MAX_NOTCHES, min(MAX_NOTCHES, int(ev.dx)))
                step = -WHEEL_DELTA if dy > 0 else WHEEL_DELTA
                inputs.extend(mouse_input(MOUSEEVENTF_WHEEL, data=step) for _ in range(abs(dy)))
                step = WHEEL_DELTA if dx > 0 else -WHEEL_DELTA
                inputs.extend(mouse_input(MOUSEEVENTF_HWHEEL, data=step) for _ in range(abs(dx)))
            return inputs
        if kind in ("key_down", "key_up"):
            vk, extended = key_to_vk(ev.key)
            flags = (KEYEVENTF_KEYUP if kind == "key_up" else 0) | (KEYEVENTF_EXTENDEDKEY if extended else 0)
            return [key_input(vk=vk, scan=_scan_code(vk), flags=flags)]
        raise CommandError(f'Unknown input event "{kind}".')

    # ---- internals

    def _send_one(self, ev: InputEvent, gen: int) -> bool:
        """Send one mouse or key event unless release_all() came first. False when it did."""
        inputs = self.translate(ev)
        with self._lock:
            if self._generation != gen:
                return False
            self._remember(ev)
            self._dispatch(inputs)
            self._forget(ev)
            if self._generation != gen and ev.kind in ("key_down", "mouse_down"):
                # release_all() ran while this press was stuck in SendInput and could not wait for it:
                # its release may have gone in first, so let go of this one again.
                self._let_go(ev)
        return True

    def _let_go(self, ev: InputEvent) -> None:
        """Release one press at once (lock held). Never raises."""
        try:
            up = InputEvent("key_up" if ev.kind == "key_down" else "mouse_up", key=ev.key, button=ev.button)
            self._dispatch(self.translate(up))
            self._forget(up)
        except Exception as exc:  # noqa: BLE001 - still listed: the next release_all() tries again
            log.warning("could not release a key or button: %s", exc)

    def _remember(self, ev: InputEvent) -> None:
        """Before sending (lock held): note what goes down and where the pointer goes.

        A press is listed before SendInput is called: if it fails half-way, releasing a key that never
        went down is harmless, while forgetting one that did would leave it stuck.
        """
        if ev.x is not None and ev.y is not None and ev.kind in ("mouse_move", "mouse_down", "mouse_up", "scroll"):
            self.last_injected_pos = (int(ev.x), int(ev.y))
        if ev.kind == "mouse_down":
            self._buttons_down[ev.button] = None
        elif ev.kind == "key_down":
            vk, extended = key_to_vk(ev.key)
            self._keys_down[ev.key] = (vk, _scan_code(vk), extended)

    def _forget(self, ev: InputEvent) -> None:
        """After SendInput took a release (lock held): it is no longer held. A refused one stays listed."""
        if ev.kind == "mouse_up":
            self._buttons_down.pop(ev.button, None)
        elif ev.kind == "key_up":
            self._keys_down.pop(ev.key, None)

    def _dispatch(self, inputs: Sequence[INPUT]) -> None:
        if not inputs:
            return
        sent = _send_input(inputs)
        if sent != len(inputs):
            raise InputBlocked(_blocked_message(sent, len(inputs)))

    def _sleep(self, seconds: float, gen: int) -> None:
        """Sleep in short slices so release_all() can cut it short."""
        end = time.monotonic() + max(0.0, seconds)
        while self._generation == gen:
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(left, 0.02))

    def _type_text(self, text: str, gen: int) -> None:
        """Type text as Unicode packets; newlines become Enter and tabs become Tab.

        Enter and Tab travel in the same SendInput call as the characters around them (order is kept
        within one call), so a tab-separated block goes in a few calls instead of two per cell.
        """
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        inputs: list[INPUT] = []
        keys = 0
        real: dict[str, int] = {}

        def flush() -> bool:
            nonlocal keys
            if inputs:
                batch = list(inputs)
                inputs.clear()
                keys = 0
                with self._lock:
                    if self._generation != gen:
                        return False
                    self._dispatch(batch)
                if self.text_pause_s:
                    time.sleep(self.text_pause_s)
            return self._generation == gen

        for ch in text:
            if ch in "\n\t":
                vk = VK_RETURN if ch == "\n" else VK_TAB
                if ch not in real:
                    real[ch] = _scan_code(vk)
                scan = real[ch]
                inputs += [key_input(vk=vk, scan=scan), key_input(vk=vk, scan=scan, flags=KEYEVENTF_KEYUP)]
            else:
                inputs += unicode_inputs(ch)
            keys += 1
            if keys >= self.text_chunk and not flush():
                return
        flush()

    def _paste(self, text: str, gen: int) -> None:
        """Clipboard + Ctrl+V; the previous clipboard text comes back after ``paste_restore_s``."""
        if not text or self._generation != gen:
            return
        if _focused_password_box():
            # Anything on the clipboard can be read by every program: a password is typed instead.
            self._type_text(text, gen)
            return
        body = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")  # what Windows text uses
        try:
            with self._clip_lock:
                pending, self._clip_timer = self._clip_timer, None
                if pending is not None or self._clip_inflight:
                    if pending is not None:
                        pending.cancel()
                    # An earlier paste's restore has not run, or another thread's paste is under way:
                    # the clipboard holds Voxling's text, and what was saved before it is the user's.
                    saved = self._clip_saved
                else:
                    saved = _clipboard_get_text()
                html = rtl_html(text) if rtl_text(text) and FOREGROUND_APP() in RTL_PASTE_APPS else None
                seq = (None if saved is None else _clipboard_set_text(body, html) if html else _clipboard_set_text(body))
                if seq is None:
                    if pending is not None:
                        self._arm_restore(saved, self._clip_seq)
                    raise OSError("clipboard busy")
                self._clip_saved, self._clip_seq = saved, seq
                self._clip_inflight += 1  # no restore until this Ctrl+V is in
        except (OSError, InputBlocked, AttributeError, ValueError):
            log.info("the clipboard could not be used; typing the text instead")
            self._type_text(text, gen)
            return
        try:
            for kind, key in (("key_down", "ctrl"), ("key_down", "v"), ("key_up", "v"), ("key_up", "ctrl")):
                if not self._send_one(InputEvent(kind, key=key), gen):
                    return
        finally:
            with self._clip_lock:
                self._clip_inflight -= 1
                self._arm_restore(self._clip_saved, self._clip_seq)

    def _arm_restore(self, saved: tuple[str, str] | None, seq: int) -> None:
        """Call with ``_clip_lock`` held."""
        timer = threading.Timer(self.paste_restore_s, lambda: self._restore_clipboard(timer))
        timer.daemon = True
        self._clip_timer, self._clip_saved, self._clip_seq = timer, saved, seq
        timer.start()

    def _restore_clipboard(self, timer: threading.Timer | None = None, *, now: bool = False) -> None:
        """Put back what was on the clipboard before Voxling pasted, unless something was copied since."""
        with self._clip_lock:
            if timer is not None and self._clip_timer is not timer:
                return  # a newer paste took over
            if self._clip_inflight and not now:
                return  # another paste's Ctrl+V is still on its way; it arms the restore when it is in
            self._clip_timer = None
            saved, self._clip_saved = self._clip_saved, None
            try:
                if saved is None or _clipboard_seq() != self._clip_seq:
                    return
                # Text comes back as it was. Anything else (a picture, files) cannot be rebuilt here, and
                # the pasted text is not left behind for whoever pastes next.
                _clipboard_set_text(saved[1] if saved[0] == "text" else None)
            except Exception as exc:  # noqa: BLE001 - a timer thread must not raise
                log.warning("could not put the clipboard back: %s", type(exc).__name__)

    def flush_clipboard(self) -> None:
        """Put the user's clipboard back now instead of waiting (Voxling is closing)."""
        with self._clip_lock:
            timer = self._clip_timer
            if timer is None:
                return
            timer.cancel()
        self._restore_clipboard(timer, now=True)


# --------------------------------------------------------------------------- manual smoke test


def _selftest() -> int:
    """Moves the real pointer and taps Shift. Run by hand only."""
    from voxling.win.capture import ScreenCapture

    cap = ScreenCapture()
    backend = SendInputBackend()
    print("Voxling input self-test. This MOVES THE REAL POINTER for about two seconds and taps Shift once.")
    print("It does not click or type. Press Ctrl+C now to cancel.")
    for n in (3, 2, 1):
        print(f"  starting in {n}...", flush=True)
        time.sleep(1.0)
    start = cap.cursor_pos()
    worst = 0
    try:
        for d in cap.displays():
            inset = 40
            points = [
                (d.x + d.width // 2, d.y + d.height // 2),
                (d.x + inset, d.y + inset),
                (d.x + d.width - 1 - inset, d.y + inset),
                (d.x + inset, d.y + d.height - 1 - inset),
                (d.x + d.width - 1 - inset, d.y + d.height - 1 - inset),
            ]
            for x, y in points:
                backend.post([InputEvent("mouse_move", x=x, y=y), InputEvent("sleep", ms=60)])
                gx, gy = cap.cursor_pos()
                err = max(abs(gx - x), abs(gy - y))
                worst = max(worst, err)
                flag = "ok" if err <= 1 else "OFF"
                print(f"  display {d.id} ({d.scale:.2f}x): asked ({x},{y}) got ({gx},{gy})  {flag}")
        backend.post([InputEvent("key_down", key="shift"), InputEvent("sleep", ms=30), InputEvent("key_up", key="shift")])
        print("  tapped Shift")
    except InputBlocked as exc:
        print(f"  BLOCKED: {exc}")
        return 2
    finally:
        backend.release_all()
        backend.post([InputEvent("mouse_move", x=start[0], y=start[1])])
    print(f"Largest pointer error: {worst} px. " + ("PASS" if worst <= 1 else "FAIL"))
    return 0 if worst <= 1 else 1


def _main(argv: Sequence[str]) -> int:
    if list(argv) != ["--selftest"]:
        print("usage: python -m voxling.win.input --selftest")
        print("Moves the real pointer across every display and taps Shift, to check SendInput by hand.")
        return 64
    return _selftest()


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
