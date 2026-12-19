"""New emails in Gmail or Outlook on the web, with files attached, in the user's browser. Never sent.

* ``web.mail_draft`` opens the service's own compose page (``mail.google.com/mail/?view=cm`` or Outlook's
  ``deeplink/compose``) with to, cc, bcc, subject and body filled in, in the browser ``voxling.skills.browsers``
  picks (named, else the user's browser for web tasks, else the default; asked when it is not clear which
  one is signed in). With ``attachments`` it then attaches them the way ``web.mail_attach`` does.
* ``web.mail_attach`` attaches files to the new email already open in a browser window.
* "Outlook" means Outlook on this PC when classic Outlook is set up with an account and the user did not say
  "on the web" (``on_the_web``): the draft then goes through ``office.outlook_draft``, whose attachments go in
  through Outlook itself and are counted back.
* An attachment named after an open Office document that was never saved ("Document2", what
  ``office.word_new`` reports without a path) is saved first, where Voxling saves new files, and that file is
  attached (``office.save_unsaved_attachments``, in ``prepare``).

How the attach button is pressed, until the Windows file dialog opens (``press``):

1. once the compose page has stopped changing (Gmail keeps loading its scripts after the button shows, and a
   press before then opens nothing), UI Automation's Invoke (in Chromium this is a real, trusted click on the
   button's centre: mouse down, mouse up, click, with user activation);
2. Invoke again, a few seconds later (the page may still have been loading);
3. a click posted to the browser window as window messages at the button's centre (no real input: the
   user's mouse does not move, and only that window gets it);
4. the real mouse, once: only with the user's mouse approval (``drive_fallback``, asked the usual way when it
   is needed), the browser window in front and nothing covering the button; one press and release at the
   button's centre, then the pointer goes back where it was. Nothing else is ever clicked.

The steps and what each one opened are logged without names or titles: the chosen control's role,
automation id, actions and size, how many candidates there were, and the windows that appeared (window
class and program only).

Pasting the file (a CF_HDROP clipboard paste into the body) is not done: it needs the real keyboard in the
browser, and no test could show a page attaching a pasted file.

The Windows file dialog that opens is found by its window class (``#32770``, owned by that browser window, or of the same process) and by its own
"File name" box (the ``Edit`` under control ``1148``); a dialog without one is not a file dialog. The full
path goes into that box only, through a window message (UI Automation cannot write it: the combo box's Value
pattern ignores text), and is read back before its Open button (``1``) is pressed, also by a message. Then
the read-back: the compose window must show one more control named after the file (the attachment chip)
than before; only then is the attachment ``verified``. A dialog that does not take the file is cancelled,
never left open.

When attaching fails the result says why (a short ``reason`` code too, also in the log), says that the email
is still open and not sent, and tells the model not to type the path into the email but to offer to show
the file in its folder, so the user can drag it in. It never reports the draft as complete.

Nothing here touches Send. The draft stays for the user; sending still asks. Window titles, file names
and email fields are never logged.
"""
from __future__ import annotations

import asyncio
import ctypes
import logging
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import quote, urlencode

from voxling.core.safety import PATH_IN_MAIL_FIELD, looks_like_path
from voxling.core.text import N_, fmt, join, marked

from . import browsers
from .base import FunctionSkill, SkillContext, SkillResult, register
from .web import (BROWSER_PARAMS, URL_MAX, AskBrowser, Refused, _addresses, _fail, opened_in, pick_browser)

log = logging.getLogger("voxling.skills.webmail")

GMAIL, OUTLOOK = "gmail", "outlook"
# service -> (name, compose address, window-title pattern)
SERVICES: dict[str, tuple[str, str, str]] = {
    GMAIL: ("Gmail", "https://mail.google.com/mail/", r"\bgmail\b"),
    OUTLOOK: ("Outlook on the web", "https://outlook.office.com/mail/deeplink/compose", r"\boutlook\b"),
}
# The attach control's accessible name, in the languages the service shows (casefolded, matched at the start).
ATTACH_NAMES: dict[str, tuple[str, ...]] = {
    GMAIL: ("attach files", "إرفاق ملفات", "ارفاق ملفات", "adjuntar archivos", "joindre des fichiers",
            "bestanden bijvoegen", "dateien anhängen", "anexar arquivos", "allega file"),
    OUTLOOK: ("attach file", "إرفاق ملف", "adjuntar archivo", "joindre un fichier", "joindre le fichier",
              "bestand bijvoegen", "datei anfügen"),
}
# Outlook's attach button opens a menu first; this item opens the file dialog.
BROWSE_NAMES = ("browse this computer", "upload from this device", "this device", "browse this pc",
                "استعراض هذا الكمبيوتر", "تحميل من هذا الجهاز", "examinar este equipo", "este dispositivo",
                "parcourir cet ordinateur", "cet appareil", "door deze computer bladeren", "dit apparaat")

MAX_FILES = 10
MAX_BYTES = 25 * 1024 * 1024  # Gmail's and Outlook's limit for a file attached to one email
ELEMENT_LIMIT = 500  # a mail page has many controls; the attach button and chips must be in the table
COMPOSE_WAIT_S = 30.0  # the compose page loading after the browser opens it
SETTLE_S = 8.0  # the compose page still changing (Gmail loads its scripts after the toolbar shows)
SETTLE_STEP_S = 1.0
DIALOG_WAIT_S = 12.0  # the file dialog appearing after the menu item (Chrome starts a helper process for it)
# How long each way of pressing the attach button waits for the file dialog (or Outlook's menu).
# The dialog shows within about a second when a press works (Chrome, Edge and Brave on a hidden desktop), and a
# late one is still taken: before each next press, and after the mouse question, Voxling looks for it again. The
# presses before the mouse stay about 9 s apart in all (was 11 s): a page whose scripts come late (Gmail's, 9 s
# in the mock of test_webmail_real_dialog) must be ready by the posted click. Later attaches skip straight to the
# press that worked (``_PRESS_WORKED``), which is where most of the time is saved.
PRESS_WAITS: dict[str, float] = {"invoke": 5.0, "invoke_again": 4.0, "post_click": 3.0, "mouse_click": 6.0}
PRESSES = ("invoke", "invoke_again", "post_click", "mouse_click")
DIALOG_CLOSE_S = 8.0  # the file dialog closing after Open
CHIP_WAIT_S = 30.0  # the attachment chip appearing (the upload starts)
STEP_S = 0.4
ASK_MOUSE_S = 120.0  # the user answering "may Voxling use the mouse?"
SKILL_TIMEOUT_S = 240.0

NO_COMPOSE = N_("Voxling did not find a new email open in Gmail or Outlook on the web. Open a new email first, "
                "or ask Voxling to write one.")
NO_ATTACH_BUTTON = N_("Voxling could not find the attach button in the new email.")
ATTACH_BUTTON_FAILED = N_("The attach button in the new email did not respond.")
SEVERAL_COMPOSE = N_("More than one email is being written in that window. Close the others, or attach the file "
                     "yourself.")
NO_DIALOG = N_("The window for choosing a file did not open.")
MOUSE_OFF = N_("The window for choosing a file did not open, and the last way to open it is a click with your "
               "mouse, which Voxling is set never to use. You can change this in Settings > Safety.")
MOUSE_DECLINED = N_("The window for choosing a file did not open, and you did not allow Voxling to click the attach "
                    "button with the mouse.")
MOUSE_UNSAFE = N_("The window for choosing a file did not open, and Voxling could not click the attach button safely "
                  "with the mouse (the browser was not in front, or something covered the button).")
ASK_MOUSE = N_("Click the attach button in the new email")  # tr: a question's title: may Voxling click the email's attach button with the real mouse
ASK_MOUSE_DETAIL = N_("The browser did not open the window for choosing a file. Voxling can click the attach button "
                      "once with your mouse and then put the pointer back. If you allow it, Voxling will not ask "
                      "again until you close it.")
ASK_MOUSE_ONCE = N_("The browser did not open the window for choosing a file. Voxling can click the attach button "
                    "once with your mouse and then put the pointer back.")
NO_FILE_BOX = N_("Voxling could not fill in the window for choosing a file, so it closed it.")
FILE_NOT_TAKEN = N_("The window for choosing a file did not take the file, so Voxling closed it.")
NOT_SEEN = N_("The new email does not show the file as attached.")
FILE_IN_USE = N_("The window for choosing a file said the file is in use by another program, and Voxling could not "
                 "make a copy of it to attach instead. Close it in that program, then ask Voxling to attach it again.")
COMPOSE_NOT_READY = N_("The new email opened, but Voxling did not find it ready in the browser. If it asks you to "
                       "sign in, sign in first.")
NOT_ATTACHED = N_('"{name}" is not attached. The email is open and not sent: drag the file into it, or ask Voxling '
                  "to show the file in its folder.")
NOT_A_FILE = N_('"{name}" is not a file Voxling can find. Give its full path.')
TOO_BIG = N_('"{name}" is larger than 25 MB, too big to attach to an email. Share it from OneDrive or Google '
             "Drive instead.")
TOO_MANY = N_("Voxling attaches at most 10 files to one email.")
PRIVATE_UPLOAD = N_("This conversation stays on this PC, so Voxling does not upload files to a web mail service.")

# What the model reads for each reason attaching failed (English; the user sees the translated message).
_REASONS: dict[str, str] = {
    "no_compose": "no new Gmail or Outlook-on-the-web email with an attach button was found in a browser window",
    "no_attach_button": "the attach button was not found in the new email",
    "attach_button_failed": "the attach button did not respond",
    "several_compose": "more than one email is being written in that window",
    "no_dialog": "the Windows window for choosing a file did not open (the attach button was pressed through "
                 "accessibility, again, by a posted click and with the mouse)",
    "mouse_off": "the Windows window for choosing a file did not open, and the last way, one click with the real "
                 "mouse, is turned off in Settings > Safety",
    "mouse_declined": "the Windows window for choosing a file did not open, and the user did not allow one click "
                      "with the real mouse",
    "mouse_unsafe": "the Windows window for choosing a file did not open, and the real mouse could not click the "
                    "attach button safely (the browser was not in front, or something covered the button)",
    "no_file_box": "the file name could not be filled in the Windows window for choosing a file (it was closed)",
    "file_not_taken": "the Windows window for choosing a file did not take the file (it was closed)",
    "file_in_use": "Windows said the file is in use by another program (it is open there and locked), and no copy "
                   "of it could be made to attach instead. Tell the user to close it in that program (save it "
                   "first), then ask again",
    "not_seen": "the file window took the file, but the email does not show it as attached",
    "compose_not_ready": "the new email did not show up ready in the browser (still loading, or a sign-in page)",
}


class AttachFailed(Refused):
    """Attaching failed; ``code`` says why (a key of ``_REASONS``)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class MailRefused(Refused):
    """Nothing was opened or attached; ``code`` is a short reason for the log (never a path or a field)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------- the Windows file dialog (Win32)

WM_SETTEXT, WM_GETTEXT, WM_GETTEXTLENGTH, WM_CLOSE, WM_COMMAND = 0x000C, 0x000D, 0x000E, 0x0010, 0x0111
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON = 0x0200, 0x0201, 0x0202, 0x0001
SMTO_ABORTIFHUNG = 0x0002
GW_OWNER, GA_ROOT, GA_ROOTOWNER = 4, 2, 3
FILE_NAME_ID, OPEN_ID, CANCEL_ID = 1148, 1, 2  # the common dialog's "File name" combo box, Open and Cancel
_MESSAGE_WAIT_MS = 3000
_u32: Any = None


def _user32() -> Any:
    global _u32
    if _u32 is None:
        from ctypes import wintypes as W

        u = ctypes.WinDLL("user32", use_last_error=True)
        u.EnumWindowsProc = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
        u.EnumWindows.argtypes = [u.EnumWindowsProc, W.LPARAM]
        u.EnumChildWindows.argtypes = [W.HWND, u.EnumWindowsProc, W.LPARAM]
        u.GetClassNameW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
        u.GetAncestor.argtypes = [W.HWND, W.UINT]
        u.GetAncestor.restype = W.HWND
        u.GetWindow.argtypes = [W.HWND, W.UINT]
        u.GetWindow.restype = W.HWND
        u.GetParent.argtypes = [W.HWND]
        u.GetParent.restype = W.HWND
        u.GetDlgCtrlID.argtypes = [W.HWND]
        u.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
        u.IsWindowVisible.argtypes = [W.HWND]
        u.IsWindow.argtypes = [W.HWND]
        u.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
        u.ScreenToClient.argtypes = [W.HWND, ctypes.POINTER(W.POINT)]
        u.GetClientRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT)]
        u.WindowFromPoint.argtypes = [W.POINT]
        u.WindowFromPoint.restype = W.HWND
        u.GetCursorPos.argtypes = [ctypes.POINTER(W.POINT)]
        u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        u.SendMessageTimeoutW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM, W.UINT, W.UINT,
                                          ctypes.POINTER(ctypes.c_size_t)]
        u.SendMessageTimeoutW.restype = ctypes.c_ssize_t
        _u32 = u
    return _u32


def _class(h: int) -> str:
    buf = ctypes.create_unicode_buffer(64)
    _user32().GetClassNameW(h, buf, 64)
    return buf.value


def _dialog_parts_windows(dialog: int) -> tuple[int, int, int] | None:
    """(File name edit, Open button, Cancel button or 0) of the Windows file dialog ``dialog``; None when it
    is not one (another ``#32770``, such as a message box, has no edit under control 1148)."""
    if sys.platform != "win32":
        return None
    u = _user32()
    if not u.IsWindow(dialog) or _class(dialog) != "#32770":
        return None
    edits: list[int] = []
    opens: list[int] = []
    cancels: list[int] = []

    def under_file_name(h: int) -> bool:
        cur = h
        for _ in range(4):
            if not cur or int(cur) == int(dialog):
                return False
            if u.GetDlgCtrlID(cur) == FILE_NAME_ID:
                return True
            cur = u.GetParent(cur)
        return False

    def visit(h: int, _lparam: int) -> bool:
        cls = _class(h)
        if cls == "Edit" and u.IsWindowVisible(h) and under_file_name(h):
            edits.append(int(h))
        elif cls == "Button" and u.GetDlgCtrlID(h) == OPEN_ID:
            opens.append(int(h))
        elif cls == "Button" and u.GetDlgCtrlID(h) == CANCEL_ID:
            cancels.append(int(h))
        return True

    u.EnumChildWindows(dialog, u.EnumWindowsProc(visit), 0)
    if len(edits) != 1 or not opens:
        return None
    return edits[0], opens[0], cancels[0] if cancels else 0


def _file_dialogs_windows(hwnd: int) -> list[int]:
    """Visible Windows file dialogs that belong to the browser window ``hwnd``: owned by it (Chrome, Edge and
    Brave show the dialog from a helper process), or of the same process; each with its own File name box."""
    if sys.platform != "win32":
        return []
    from ctypes import wintypes as W

    u = _user32()
    target = W.DWORD(0)
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(target))
    found: list[int] = []

    def visit(h: int, _lparam: int) -> bool:
        if not u.IsWindowVisible(h) or _class(h) != "#32770":
            return True
        owner = u.GetAncestor(h, GA_ROOTOWNER)
        pid = W.DWORD(0)
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if (owner and int(owner) == int(hwnd)) or (target.value and pid.value == target.value):
            found.append(int(h))
        return True

    u.EnumWindows(u.EnumWindowsProc(visit), 0)
    return [h for h in found if _dialog_parts_windows(h) is not None]


def _send(h: int, msg: int, wparam: int, lparam: int) -> tuple[bool, int]:
    out = ctypes.c_size_t(0)
    ok = _user32().SendMessageTimeoutW(h, msg, wparam, lparam, SMTO_ABORTIFHUNG, _MESSAGE_WAIT_MS,
                                       ctypes.byref(out))
    return bool(ok), int(out.value)


def _text_of(h: int) -> str | None:
    ok, n = _send(h, WM_GETTEXTLENGTH, 0, 0)
    if not ok:
        return None
    buf = ctypes.create_unicode_buffer(n + 2)
    ok, _ = _send(h, WM_GETTEXT, n + 2, ctypes.addressof(buf))
    return buf.value if ok else None


def _fill_file_name_windows(dialog: int, text: str) -> bool:
    """Put ``text`` in the dialog's own File name box and read it back. Nothing else is written."""
    parts = _dialog_parts_windows(dialog)
    if parts is None:
        return False
    edit = parts[0]
    buf = ctypes.create_unicode_buffer(text)
    ok, _ = _send(edit, WM_SETTEXT, 0, ctypes.addressof(buf))
    return ok and _text_of(edit) == text


def _press_open_windows(dialog: int) -> bool:
    parts = _dialog_parts_windows(dialog)
    if parts is None:
        return False
    return bool(_user32().PostMessageW(dialog, WM_COMMAND, OPEN_ID, parts[1]))


def _popups_windows(dialog: int) -> list[int]:
    """Visible windows the file dialog shows on top of itself: a message such as "the file is in use by another
    program" or "file not found", shown instead of taking the file."""
    if sys.platform != "win32":
        return []
    u = _user32()
    popups: list[int] = []

    def visit(h: int, _lparam: int) -> bool:
        owner = u.GetWindow(h, GW_OWNER)
        if owner and int(owner) == int(dialog) and u.IsWindowVisible(h):
            popups.append(int(h))
        return True

    u.EnumWindows(u.EnumWindowsProc(visit), 0)
    return popups


def _cancel_dialog_windows(dialog: int) -> None:
    """Close what the dialog shows on top (a "file not found" message) and cancel it."""
    if sys.platform != "win32":
        return
    u = _user32()
    popups = _popups_windows(dialog)
    for h in popups:
        u.PostMessageW(h, WM_CLOSE, 0, 0)
    if popups:
        time.sleep(0.3)
    parts = _dialog_parts_windows(dialog)
    u.PostMessageW(dialog, WM_COMMAND, CANCEL_ID, parts[2] if parts else 0)


def _top_windows_windows() -> set[int]:
    """Every visible top-level window now (for the log: which windows a press made appear)."""
    if sys.platform != "win32":
        return set()
    u = _user32()
    found: set[int] = set()

    def visit(h: int, _lparam: int) -> bool:
        if u.IsWindowVisible(h):
            found.add(int(h))
        return True

    u.EnumWindows(u.EnumWindowsProc(visit), 0)
    return found


def _program_of(hwnd: int) -> str:
    """The program file name (chrome.exe) of a window's process; never its path or title."""
    from ctypes import wintypes as W

    pid = W.DWORD(0)
    _user32().GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = W.HANDLE
    k.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    k.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR, ctypes.POINTER(W.DWORD)]
    k.CloseHandle.argtypes = [W.HANDLE]
    handle = k.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return "?"
    try:
        buf = ctypes.create_unicode_buffer(520)
        size = W.DWORD(520)
        if not k.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return "?"
        return re.split(r"[\\/]", buf.value)[-1].lower()[:40]
    finally:
        k.CloseHandle(handle)


def _window_kinds_windows(hwnds: Iterable[int]) -> list[str]:
    """``class/program`` of each window, e.g. ``#32770/chrome.exe``: no title, no path."""
    if sys.platform != "win32":
        return []
    out = []
    for h in sorted(hwnds)[:8]:
        try:
            out.append(f"{_safe_word(_class(h))}/{_safe_word(_program_of(h))}")
        except Exception:  # noqa: BLE001 - the window closed meanwhile
            out.append("?")
    return out


def _client_point(hwnd: int, x: int, y: int) -> tuple[int, int] | None:
    """Screen ``(x, y)`` in ``hwnd``'s client coordinates; None when it is outside the client area."""
    from ctypes import wintypes as W

    u = _user32()
    pt = W.POINT(int(x), int(y))
    if not u.ScreenToClient(hwnd, ctypes.byref(pt)):
        return None
    rect = W.RECT()
    if not u.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    if not (0 <= pt.x < rect.right and 0 <= pt.y < rect.bottom):
        return None
    return pt.x, pt.y


def _post_click_windows(hwnd: int, x: int, y: int) -> bool:
    """A left click at screen ``(x, y)`` posted to ``hwnd`` only, as window messages: the real pointer does
    not move and no other window gets it. Chromium makes trusted mouse events of these, as of a real click."""
    if sys.platform != "win32":
        return False
    u = _user32()
    point = _client_point(hwnd, x, y)
    if point is None:
        return False
    lparam = (point[1] & 0xFFFF) << 16 | (point[0] & 0xFFFF)
    sent = [u.PostMessageW(hwnd, WM_MOUSEMOVE, 0, lparam)]
    time.sleep(0.03)
    sent.append(u.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lparam))
    time.sleep(0.06)
    sent.append(u.PostMessageW(hwnd, WM_LBUTTONUP, 0, lparam))
    return all(sent)


def _real_click_windows(hwnd: int, x: int, y: int) -> str:
    """One real left click at screen ``(x, y)`` on ``hwnd``'s attach button, then the pointer goes back.
    "" when it was clicked; else why not: ``not_front`` (the window would not come to the front) or
    ``covered`` (another window is at that point, so the click would land there)."""
    if sys.platform != "win32":
        return "not_front"
    from ctypes import wintypes as W

    from voxling.core.types import InputEvent
    from voxling.win.input import SendInputBackend
    from voxling.win.shell import WindowsShell

    u = _user32()
    if _client_point(hwnd, x, y) is None:
        return "covered"
    if not WindowsShell(warm_index=False).activate(hwnd):
        return "not_front"
    time.sleep(0.15)
    at = u.WindowFromPoint(W.POINT(int(x), int(y)))
    if not at or int(u.GetAncestor(at, GA_ROOT) or 0) != int(hwnd):
        return "covered"
    saved = W.POINT()
    had = bool(u.GetCursorPos(ctypes.byref(saved)))
    backend = SendInputBackend()
    try:
        backend.post([InputEvent("mouse_move", x=int(x), y=int(y)), InputEvent("sleep", ms=40),
                      InputEvent("mouse_down", x=int(x), y=int(y)), InputEvent("sleep", ms=60),
                      InputEvent("mouse_up", x=int(x), y=int(y))])
    finally:
        backend.release_all()
        if had:
            u.SetCursorPos(saved.x, saved.y)
    return ""


def _safe_word(text: Any, limit: int = 32) -> str:
    """A class name, program or automation id for the log: letters, digits and ``_-.:#`` only."""
    return re.sub(r"[^A-Za-z0-9_.:#-]", "", str(text or ""))[:limit] or "-"


class MailUI:
    """Every screen call the web mail skills make: UI Automation for the browser (an element's ref only works
    in the session that found it), window messages for the Windows file dialog. Tests replace ``MAIL_UI``
    with a stand-in."""

    def __enter__(self) -> "MailUI":
        from voxling.win.uia import UIAElements

        self._uia = UIAElements()
        return self

    def __exit__(self, *_exc: Any) -> None:
        try:
            self._uia.close()
        except Exception:  # noqa: BLE001
            pass

    def windows(self) -> list[Any]:
        return [w for w in browsers.WINDOWS() if str(getattr(w, "app", "")).lower() in browsers.WINDOW_APPS]

    def elements(self, hwnd: int) -> list[Any]:
        return list(self._uia.snapshot(None, hwnd, limit=ELEMENT_LIMIT).elements)

    def act(self, element: Any, action: str, text: str = "") -> Any:
        return self._uia.act(element, action, text)

    def file_dialogs(self, hwnd: int) -> list[int]:
        return _file_dialogs_windows(hwnd)

    def fill_file_name(self, dialog: int, text: str) -> bool:
        return _fill_file_name_windows(dialog, text)

    def press_open(self, dialog: int) -> bool:
        return _press_open_windows(dialog)

    def cancel_dialog(self, dialog: int) -> None:
        _cancel_dialog_windows(dialog)

    def popups(self, dialog: int) -> list[int]:
        return _popups_windows(dialog)

    def is_current(self, element: Any) -> bool:
        return bool(self._uia.is_current(element))

    def top_windows(self) -> set[int]:
        return _top_windows_windows()

    def window_kinds(self, hwnds: Iterable[int]) -> list[str]:
        return _window_kinds_windows(hwnds)

    def post_click(self, hwnd: int, element: Any) -> bool:
        x, y = element.screen_center
        return _post_click_windows(hwnd, x, y)

    def mouse_click(self, hwnd: int, element: Any) -> str:
        x, y = element.screen_center
        return _real_click_windows(hwnd, x, y)


# Tests replace these; they are looked up at call time.
MAIL_UI: Callable[[], Any] = MailUI
SLEEP: Callable[[float], None] = time.sleep
CLOCK: Callable[[], float] = time.monotonic


# --------------------------------------------------------------------------- finding things


def _name(e: Any) -> str:
    return " ".join(str(getattr(e, "name", "") or "").casefold().split())


def _starts(name: str, options: Iterable[str]) -> bool:
    return any(name == o or name.startswith(o + " ") or name.startswith(o + " (") or name.startswith(o + "…")
               for o in options)


def service_of(title: str) -> str:
    """gmail | outlook | "" for a window title."""
    for key, (_name_, _url, pattern) in SERVICES.items():
        if re.search(pattern, title or "", re.I):
            return key
    return ""


def attach_controls(elements: Iterable[Any], service: str = "") -> list[Any]:
    names = ATTACH_NAMES.get(service) or tuple(n for v in ATTACH_NAMES.values() for n in v)
    return [e for e in elements if getattr(e, "role", "") in ("button", "menuitem")
            and getattr(e, "enabled", True) and _starts(_name(e), names)]


def _browse_item(elements: Iterable[Any]) -> Any | None:
    for e in elements:
        if getattr(e, "role", "") in ("menuitem", "button", "row") and _starts(_name(e), BROWSE_NAMES):
            return e
    return None


def chip_count(elements: Iterable[Any], filename: str) -> int:
    """Controls that name the file (the attachment chip, its link, its remove button), outside text boxes:
    the body may mention the file by name, so only a rise in this count shows an attachment."""
    whole = filename.casefold()
    stem = Path(filename).stem.casefold()
    stem = stem[:24] if len(stem) >= 4 else whole
    count = 0
    for e in elements:
        if getattr(e, "role", "") in ("field", "document", "combobox"):
            continue
        text = _name(e)
        if text and (whole in text or stem in text):
            count += 1
    return count


def _wait(test: Callable[[], Any], seconds: float) -> Any:
    end = CLOCK() + seconds
    while True:
        got = test()
        if got:
            return got
        if CLOCK() >= end:
            return got
        SLEEP(STEP_S)


# --------------------------------------------------------------------------- attaching one file


def _cancel(ui: Any, dialog: int) -> None:
    try:
        ui.cancel_dialog(dialog)
    except Exception:  # noqa: BLE001 - best effort; the user can close it
        log.debug("could not cancel the file dialog", exc_info=True)


def describe_control(e: Any) -> str:
    """The chosen control for the log: role, automation id, actions and size; never its name."""
    w, h = (tuple(getattr(e, "screen_rect", (0, 0, 0, 0)))[2:4] or (0, 0))
    actions = ",".join(sorted(str(a) for a in (getattr(e, "actions", None) or ())))[:60] or "-"
    return (f"role={_safe_word(getattr(e, 'role', ''))} id={_safe_word(getattr(e, 'automation_id', ''))} "
            f"actions={actions} size={int(w)}x{int(h)}")


def settle(ui: Any, hwnd: int, seconds: float = SETTLE_S) -> None:
    """Wait (at most ``seconds``) until the compose page stops changing: two reads in a row with the same
    controls. Gmail shows its toolbar before its scripts are ready, and a press before then opens nothing."""
    def shape() -> tuple:
        return tuple((getattr(e, "role", ""), _name(e)) for e in ui.elements(hwnd))

    last = shape()
    end = CLOCK() + seconds
    while CLOCK() < end:
        SLEEP(SETTLE_STEP_S)
        now = shape()
        if now == last:
            return
        last = now
    log.info("the compose page was still changing after %.0f s", seconds)


Mouse = Callable[[], str]  # asks for the user's mouse approval when needed: "" = yes, else a reason code

# (browser, service, what was pressed) -> the press that opened the file window there after Invoke did not, in this
# run of Voxling. The next time, that press comes first: on the 19 Dec PC, Invoke and the posted click opened nothing
# on Gmail in Brave and only the real click did, about 16 s of waiting each time.
_PRESS_WORKED: dict[tuple[str, str, str], str] = {}


def forget_presses() -> None:
    """Forget which presses worked (tests; Voxling itself keeps them until it closes)."""
    _PRESS_WORKED.clear()


def press(ui: Any, hwnd: int, control: Any, opened: Callable[[], Any], what: str,
          refind: Callable[[], Any] | None = None, mouse: Mouse | None = None,
          where: tuple[str, str] | None = None) -> Any:
    """Press ``control`` (the attach button, or Outlook's "Browse this computer") until ``opened()`` returns
    something: Invoke, Invoke again, a posted click, then one real click (``mouse`` asks first). When another
    press than Invoke opened it before in this browser and service (``where``), that one comes first. Returns what
    ``opened`` returned; raises ``AttachFailed`` (no_dialog, mouse_off, mouse_declined, mouse_unsafe)."""
    before = ui.top_windows()
    tried: list[str] = []
    key = (where[0], where[1], what) if where else None
    order = list(PRESSES)
    first = _PRESS_WORKED.get(key) if key else None
    if first in order:
        order.remove(first)
        order.insert(0, first)
        log.info("attach: %s first on the %s (Invoke did not open it here before)", first, what)
    for i, how in enumerate(order):
        if i:
            found = opened()  # a late answer to the last press
            if found:
                return found
            fresh = refind() if refind is not None else control
            if fresh is None:
                log.info("attach: the %s is gone before %s", what, how)
                break
            control = fresh
        if how in ("invoke", "invoke_again"):
            done = bool(getattr(ui.act(control, "invoke"), "ok", False))
            if not done and not tried and not _clickable(control):
                raise AttachFailed("attach_button_failed", ATTACH_BUTTON_FAILED)
        elif not _clickable(control):
            log.info("attach: the %s has no place on the screen to click", what)
            continue
        elif how == "post_click":
            done = bool(ui.post_click(hwnd, control))
        else:
            if mouse is None:
                continue
            refusal = mouse()
            if refusal:
                log.info("attach: %s: %s", how, refusal)
                _log_windows(ui, before)
                raise AttachFailed(refusal, {"mouse_off": MOUSE_OFF, "mouse_declined": MOUSE_DECLINED}.get(
                    refusal, MOUSE_DECLINED))
            found = opened()  # it may have opened while the user was answering: then no click at all
            if found:
                return found
            if not ui.is_current(control):
                fresh = refind() if refind is not None else None
                if fresh is None:
                    break
                control = fresh
            why = ui.mouse_click(hwnd, control)
            if why:
                log.info("attach: %s not done: %s", how, _safe_word(why))
                _log_windows(ui, before)
                raise AttachFailed("mouse_unsafe", MOUSE_UNSAFE)
            done = True
        tried.append(how)
        found = _wait(opened, PRESS_WAITS[how]) if done else opened()
        log.info("attach: %s on the %s %s", how, what,
                 "opened it" if found else ("was done, nothing opened" if done else "was not taken"))
        if found:
            if key is not None:
                if how in ("post_click", "mouse_click"):
                    _PRESS_WORKED[key] = how
                else:
                    _PRESS_WORKED.pop(key, None)
            return found
    log.info("attach: nothing opened after %s", ", ".join(tried) or "no press")
    _log_windows(ui, before)
    raise AttachFailed("no_dialog", NO_DIALOG)


def _clickable(e: Any) -> bool:
    r = tuple(getattr(e, "screen_rect", (0, 0, 0, 0)) or (0, 0, 0, 0))
    return len(r) == 4 and r[2] > 1 and r[3] > 1


def _log_windows(ui: Any, before: set[int]) -> None:
    try:
        new = ui.window_kinds(ui.top_windows() - set(before))
    except Exception:  # noqa: BLE001 - only for the log
        new = ["?"]
    log.info("attach: windows that appeared: %s", ", ".join(new) or "none")


def _popups(ui: Any, dialog: int) -> list[int]:
    try:
        return list(ui.popups(dialog)) if hasattr(ui, "popups") else []
    except Exception:  # noqa: BLE001 - the dialog closed meanwhile
        return []


def attach_one(ui: Any, hwnd: int, service: str, path: Path, mouse: Mouse | None = None, app: str = "") -> None:
    """Attach ``path`` to the new email in window ``hwnd`` (a window of the browser ``app``). Returns once the
    email shows the attachment chip; raises ``AttachFailed`` saying why otherwise (a file dialog it opened is then
    cancelled; ``file_in_use`` when the dialog said the file is in use instead of taking it)."""
    for stale in ui.file_dialogs(hwnd):
        # A file dialog already open in this browser (an earlier try, a click): nobody filled it in, it
        # blocks the window, and which page opened it is unknown, so the path never goes into it.
        log.info("cancelling a file dialog that was already open")
        _cancel(ui, stale)
    if ui.file_dialogs(hwnd):
        _wait(lambda: not ui.file_dialogs(hwnd), DIALOG_CLOSE_S)
    elements = ui.elements(hwnd)
    controls = attach_controls(elements, service)
    log.info("attach: %d attach control(s)%s", len(controls),
             f"; chosen {describe_control(controls[0])}" if len(controls) == 1 else "")
    if not controls:
        raise AttachFailed("no_attach_button", NO_ATTACH_BUTTON)
    if len(controls) > 1:
        raise AttachFailed("several_compose", SEVERAL_COMPOSE)
    before = chip_count(elements, path.name)

    def one(found: list[Any]) -> Any:
        return found[0] if len(found) == 1 else None

    def dialog_or_menu() -> Any:
        dialogs = ui.file_dialogs(hwnd)
        if dialogs:
            return ("dialog", dialogs[0])
        if service != GMAIL:  # Outlook: the button opens a menu first
            item = _browse_item(ui.elements(hwnd))
            if item is not None:
                return ("menu", item)
        return None

    where = (app or "?", service)
    found = press(ui, hwnd, controls[0], dialog_or_menu, "attach button",
                  lambda: one(attach_controls(ui.elements(hwnd), service)), mouse, where)
    if found[0] == "menu":
        dialogs = press(ui, hwnd, found[1], lambda: ui.file_dialogs(hwnd), "browse item",
                        lambda: _browse_item(ui.elements(hwnd)), mouse, where)
        found = ("dialog", dialogs[0])
    dialog = found[1]
    if not ui.fill_file_name(dialog, str(path)):
        _cancel(ui, dialog)
        raise AttachFailed("no_file_box", NO_FILE_BOX)
    if not ui.press_open(dialog):
        _cancel(ui, dialog)
        raise AttachFailed("file_not_taken", FILE_NOT_TAKEN)
    def closed_or_refused() -> str:
        if dialog not in ui.file_dialogs(hwnd):
            return "closed"
        # The dialog shows a message on top instead of closing: Windows says the file is in use by another
        # program (or cannot be read). It is closed, then the dialog, and the caller tries a copy of the file.
        return "refused" if _popups(ui, dialog) else ""

    taken = _wait(closed_or_refused, DIALOG_CLOSE_S)
    if taken == "refused":
        log.info("attach: the file window showed a message instead of taking the file; closing both")
        _cancel(ui, dialog)
        _wait(lambda: dialog not in ui.file_dialogs(hwnd), DIALOG_CLOSE_S)
        raise AttachFailed("file_in_use", FILE_IN_USE)
    if not taken:
        _cancel(ui, dialog)
        raise AttachFailed("file_not_taken", FILE_NOT_TAKEN)
    if not _wait(lambda: chip_count(ui.elements(hwnd), path.name) > before, CHIP_WAIT_S):
        raise AttachFailed("not_seen", NOT_SEEN)


# --------------------------------------------------------------------------- files and windows


def _files(args: dict[str, Any], ctx: SkillContext) -> list[Path]:
    raws = args.get("attachments") or []
    if isinstance(raws, str):
        raws = [raws]
    if len(raws) > MAX_FILES:
        raise MailRefused("too_many", TOO_MANY)
    out: list[Path] = []
    for raw in raws:
        text = str(raw or "").strip()
        if not text:
            continue
        try:
            p = ctx.find_existing(text)
        except (ValueError, OSError):
            raise MailRefused("not_a_file", fmt(NOT_A_FILE, name=Path(text).name[:80])) from None
        if not p.is_file():
            raise MailRefused("not_a_file", fmt(NOT_A_FILE, name=Path(text).name[:80]))
        if p.stat().st_size > MAX_BYTES:
            raise MailRefused("too_big", fmt(TOO_BIG, name=p.name[:80]))
        out.append(p.resolve())
    return out


def _compose_window(ui: Any, service: str, app: str = "") -> tuple[int, str] | None:
    """(hwnd, service) of the front browser window that has a new email open with an attach button."""
    for w in ui.windows():
        if app and str(getattr(w, "app", "")).lower() != app:
            continue
        title = str(getattr(w, "title", "") or "")
        kind = service_of(title)
        if not kind or (service and kind != service):
            continue
        if attach_controls(ui.elements(int(w.hwnd)), kind):
            return int(w.hwnd), kind
    return None


def _attached(name: str, seen: list[str], where: str = "") -> SkillResult:
    data: dict[str, Any] = {"attached": seen, "service": name}
    return SkillResult(True, f"Attached {', '.join(seen)} to the new email in {name}{where}; the attachment shows "
                       "in it. Not sent: the draft stays for the user. A large file may still be uploading.",
                       data, verified=True, seen=f"the new email shows {', '.join(seen)} as attached")


def _not_attached(name: str, failed: Path, exc: AttachFailed, seen: list[str], rest: list[Path],
                  opened: str = "") -> SkillResult:
    """Attaching ``failed`` did not work: say why, that the email is open and not sent, and what to do next.
    Never a success: the draft the user asked for is not complete."""
    missing = [failed.name] + [p.name for p in rest]
    summary = (opened + f"Could not attach {failed.name}: {_REASONS.get(exc.code, exc.code)}. "
               + (f"Attached and shown in the email: {', '.join(seen)}. " if seen else "")
               + (f"Not tried after that: {', '.join(p.name for p in rest)}. " if rest else "")
               + "The email is open in the browser and not sent. Tell the user the file is NOT attached. Do not "
               "type or paste the file's path into the email (never into To, Cc, Bcc or Subject) and do not open "
               "another email. Offer to show the file in its folder (files.reveal with its path) so the user can "
               "drag it into the email.")
    data: dict[str, Any] = {"service": name, "attached": seen, "not_attached": missing, "reason": exc.code,
                            "reveal": str(failed)}
    if opened:
        data["draft_open"] = True
    error = join(marked(exc.message), fmt(NOT_ATTACHED, name=failed.name[:80]))
    return SkillResult(False, summary, data, error, verified=False if exc.code == "not_seen" else None)


def _app_of(ui: Any, hwnd: int) -> str:
    """The browser (chrome, edge, brave...) of window ``hwnd``."""
    try:
        return next((str(getattr(w, "app", "") or "").lower() for w in ui.windows() if int(w.hwnd) == int(hwnd)), "")
    except Exception:  # noqa: BLE001 - only for remembering which press worked
        return ""


def _ready(files: list[Path]) -> tuple[list[Path], str, AttachFailed | None, Path | None, dict[Path, Path]]:
    """The files to attach: a file open in Word, Excel or PowerPoint becomes a copy of it (``office.ready_to_attach``).
    Returns the files, what the result says about the copies, the failure for a file that is open and could be
    neither copied nor saved and closed (with that file), and each copy's original."""
    from . import office

    ready, notes = office.ready_to_attach(files)
    originals = {Path(n["path"]): Path(n["original"]) for n in notes if n.get("path") != n.get("original")}
    stuck = office.in_use_by_office(notes)
    if stuck is not None:
        message = fmt(office.FILE_IN_USE, name=stuck["name"], app=stuck["app"])
        return ready, "", AttachFailed("file_in_use", message), Path(stuck["original"]), originals
    return ready, office.open_copies_note(notes), None, None, originals


def _attach_with_copy(ui: Any, hwnd: int, service: str, path: Path, mouse: Mouse | None, app: str) -> Path:
    """Attach ``path``; when the file window says it is in use, attach a copy of it instead (once). Returns the
    file that was attached."""
    try:
        attach_one(ui, hwnd, service, path, mouse, app)
        return path
    except AttachFailed as exc:
        if exc.code != "file_in_use":
            raise
    from . import office

    copy = office.plain_copy_for_attach(path)
    if copy is None:
        raise AttachFailed("file_in_use", FILE_IN_USE)
    log.info("attach: trying again with a copy of the file in use")
    attach_one(ui, hwnd, service, copy, mouse, app)
    return copy


def _attach_all(ui: Any, hwnd: int, service: str, files: list[Path], opened: str = "",
                where: str = "", mouse: Mouse | None = None, app: str = "") -> SkillResult:
    seen: list[str] = []
    name = SERVICES[service][0]
    app = app or _app_of(ui, hwnd)
    files, copied, stuck, stuck_path, originals = _ready(files)
    if stuck is not None:
        return _not_attached(name, stuck_path or files[0], stuck, [], [p for p in files if p != stuck_path],
                             opened)
    settle(ui, hwnd)
    in_use_copies: list[str] = []
    for i, path in enumerate(files):
        try:
            attached = _attach_with_copy(ui, hwnd, service, path, mouse, app)
        except AttachFailed as exc:
            # The user's own file is the one to show in its folder, not Voxling's copy of it.
            result = _not_attached(name, originals.get(path, path), exc, seen,
                                   [originals.get(p, p) for p in files[i + 1:]], opened)
            result.summary = copied + result.summary
            return result
        if attached != path:
            in_use_copies.append(path.name)
        seen.append(path.name)
    result = _attached(name, seen, where)
    if in_use_copies:
        copied += (f"Windows said {', '.join(in_use_copies)} {'is' if len(in_use_copies) == 1 else 'are'} in use by "
                   "another program, so Voxling attached a copy saved just now, with the same name. ")
    result.summary = opened + copied + result.summary
    return result


# --------------------------------------------------------------------------- web.mail_attach


def _mail_attach(args: dict[str, Any], ctx: SkillContext, mouse: Mouse | None = None) -> SkillResult:
    from voxling.core import private

    saved = _saved_first(args)
    if private.local_only():
        raise MailRefused("private_upload", PRIVATE_UPLOAD)
    files = _files(args, ctx)
    if not files:
        raise MailRefused("no_files", N_("Say which file to attach."))
    service = str(args.get("service") or "")
    app = ""
    if args.get("browser"):
        b = browsers.match(str(args["browser"]), browsers.installed())
        app = b.key if b else browsers.known_key(str(args["browser"]))
    with MAIL_UI() as ui:
        found = _compose_window(ui, service, app)
        if found is None:
            raise AttachFailed("no_compose", NO_COMPOSE)
        hwnd, kind = found
        result = _attach_all(ui, hwnd, kind, files, mouse=mouse, app=app)
    result.summary = saved + result.summary
    return result


# --------------------------------------------------------------------------- web.mail_draft


def _no_path(value: str, field: str) -> None:
    if looks_like_path(value):
        log.info("refused a file path in the %s of a web email", field)
        raise MailRefused("path_in_field", PATH_IN_MAIL_FIELD)


def compose_url(service: str, args: dict[str, Any]) -> str:
    for key in ("to", "cc", "bcc"):
        value = args.get(key)
        for item in value if isinstance(value, list) else [value]:
            _no_path(str(item or ""), key)
    to = _addresses(args.get("to"), "to")
    cc = _addresses(args.get("cc"), "cc")
    bcc = _addresses(args.get("bcc"), "bcc")
    subject = str(args.get("subject") or "")
    body = str(args.get("body") or "").replace("\r\n", "\n")
    _no_path(subject, "subject")
    if any(c in subject for c in "\r\n"):
        raise MailRefused("subject_lines", N_("The subject cannot have line breaks."))
    base = SERVICES[service][1]
    if service == GMAIL:
        fields = [("view", "cm"), ("fs", "1"), ("to", ",".join(to)), ("cc", ",".join(cc)), ("bcc", ",".join(bcc)),
                  ("su", subject), ("body", body)]
    else:
        fields = [("to", ",".join(to)), ("cc", ",".join(cc)), ("bcc", ",".join(bcc)), ("subject", subject),
                  ("body", body)]
    query = urlencode([(k, v) for k, v in fields if v or k in ("view", "fs")], quote_via=quote, safe="@,")
    url = base + "?" + query
    if len(url) > URL_MAX:
        raise MailRefused("too_long", N_("The email is too long to open this way; shorten the text, or ask for an "
                                         "Outlook draft on this PC."))
    return url


def _mail_draft(args: dict[str, Any], ctx: SkillContext, mouse: Mouse | None = None) -> SkillResult:
    from voxling.core import private

    saved = _saved_first(args)
    args.pop("on_the_web", None)
    service = str(args.get("service") or GMAIL)
    if service not in SERVICES:
        raise MailRefused("unknown_service", N_("Voxling writes web emails in Gmail or Outlook on the web."))
    url = compose_url(service, args)
    files = _files(args, ctx)
    if files and private.local_only():
        raise MailRefused("private_upload", PRIVATE_UPLOAD)
    choice = pick_browser(args, ctx, url, "web.mail_draft")
    ok, detail = browsers.launch(choice.browser, url)
    if not ok:
        raise MailRefused("launch_failed", fmt("Could not open {what}: {detail}", what=marked(N_("a new email")),
                                               detail=detail or "unknown error"))
    name = SERVICES[service][0]
    where = opened_in(choice)
    data: dict[str, Any] = {"service": name}
    if choice.browser is not None:
        data["browser"] = choice.browser.label
    if not files:
        return SkillResult(True, saved + f"Opened a new {name} email{where} with the fields filled in. Not sent: "
                           "the draft stays for the user.", data)
    opened = saved + f"Opened a new {name} email{where} with the fields filled in. "
    app = choice.browser.key if choice.browser is not None else browsers.default_key()
    with MAIL_UI() as ui:
        found = _wait(lambda: _compose_window(ui, service, app), COMPOSE_WAIT_S)
        if not found:
            exc = AttachFailed("compose_not_ready", COMPOSE_NOT_READY)
            result = _not_attached(name, files[0], exc, [], files[1:], opened)
            result.summary += (" Once the email shows in the browser (the user may need to sign in), call "
                               "web.mail_attach with the files, not web.mail_draft again.")
        else:
            hwnd, kind = found
            result = _attach_all(ui, hwnd, kind, files, opened, mouse=mouse, app=app)
    result.data = {**data, **result.data}
    return result


# --------------------------------------------------------------------------- registration


def _run(name: str, fn: Callable[..., SkillResult]):
    async def do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
        mouse = _mouse_asker(ctx, asyncio.get_running_loop())
        try:
            result = None
            if name == "web.mail_draft":
                result = await _outlook_on_this_pc(args, ctx)
            if result is None:
                result = await asyncio.to_thread(fn, args, ctx, mouse)
        except AskBrowser as exc:
            result = exc.result()
        except AttachFailed as exc:
            result = _fail(exc.message)
            result.summary = f"Could not attach: {_REASONS.get(exc.code, exc.code)}."
            result.data = {"reason": exc.code}
        except Refused as exc:
            result = _fail(exc.message)
            result.data = {"reason": getattr(exc, "code", "") or "refused"}
        except Exception:
            log.exception("skill %s failed", name)
            result = _fail(N_("Something went wrong while writing the email."))
            result.data = {"reason": "error"}
        reason = result.data.get("reason") or ("ask_browser" if result.data.get("ask_browser") else
                                               "refused" if not result.ok else "")
        log.info("%s: ok=%s verified=%s reason=%s", name, result.ok, result.verified, reason or "-")
        return result

    return do


def _sources_risk(args: dict[str, Any], ctx: SkillContext):
    from .office import _sources_risk as risk

    return risk(args, ctx)


async def _prepare(args: dict[str, Any], ctx: SkillContext) -> Any:
    """The files once, off the event loop; an open document that was never saved ("Document2", which
    office.word_new reports without a path) is saved first and its file attached."""
    from .office import _prepare_attachments

    return await _prepare_attachments(args, ctx)


def _saved_first(args: dict[str, Any]) -> str:
    from .office import saved_first_note

    return saved_first_note(args)


def _outlook_desktop() -> bool:
    from . import office

    return bool(office.OUTLOOK_DESKTOP())


# Tests replace this: is classic Outlook set up on this PC (then "Outlook" means Outlook on this PC)?
OUTLOOK_DESKTOP: Callable[[], bool] = _outlook_desktop


async def _outlook_on_this_pc(args: dict[str, Any], ctx: SkillContext) -> SkillResult | None:
    """An Outlook email, when the user did not say "on the web" and classic Outlook on this PC is set up with an
    account: the draft goes there (office.outlook_draft: its attachments go in through Outlook itself, which is
    reliable, and are counted back). None: use Outlook on the web."""
    if str(args.get("service") or GMAIL) != OUTLOOK or args.get("on_the_web"):
        return None
    try:
        ready = await asyncio.to_thread(OUTLOOK_DESKTOP)
    except Exception:  # noqa: BLE001 - cannot tell: the web, as asked
        ready = False
    if not ready:
        return None
    from .base import REGISTRY

    draft = {k: args[k] for k in ("to", "cc", "bcc", "subject", "body", "attachments") if args.get(k)}
    from .office import SAVED_FIRST_KEY

    if args.get(SAVED_FIRST_KEY):
        draft[SAVED_FIRST_KEY] = args[SAVED_FIRST_KEY]
    result = await REGISTRY["office.outlook_draft"].run(draft, ctx)
    if (result.data or {}).get("draft_state") == "unavailable":
        log.info("web.mail_draft: classic Outlook did not start; using Outlook on the web")
        args.pop(SAVED_FIRST_KEY, None)
        return None
    log.info("web.mail_draft: classic Outlook on this PC is set up; the draft went there")
    result.summary = ("Outlook on this PC is set up, so the draft is in Outlook on this PC, not Outlook on the web. "
                      + result.summary)
    result.data = {**(result.data or {}), "service": "Outlook on this PC"}
    return result


def _mouse_answer(ctx: SkillContext, loop: Any) -> str:
    """May Voxling click once with the real mouse? "" = yes; else mouse_off or mouse_declined. The same rules as
    any step that needs the mouse (Settings > Safety, ``drive_fallback``): never, asked once for the session
    (the default), asked each time, or always; Allow everything and "Use my mouse" need no question."""
    settings = ctx.settings
    policy = str(getattr(settings, "drive_fallback", "session") or "session")
    if policy == "never":
        return "mouse_off"
    if ctx.mode == "drive" or (policy == "always" and getattr(settings, "drive_allowed", False)):
        return ""
    try:
        from voxling.brain.executor import SESSION
    except Exception:  # noqa: BLE001 - no conversation: ask
        SESSION = None  # noqa: N806
    if policy == "session" and SESSION is not None and SESSION.mouse_ok:
        return ""
    from voxling.core.allow_all import active

    if active(settings):
        return ""
    confirm = getattr(getattr(ctx, "events", None), "confirm", None)
    if confirm is None or loop is None:
        return "mouse_declined"
    request = {"kind": "drive", "title": ASK_MOUSE, "detail": ASK_MOUSE_DETAIL if policy == "session" else
               ASK_MOUSE_ONCE, "x": None, "y": None}
    try:
        yes = bool(asyncio.run_coroutine_threadsafe(confirm(request), loop).result(ASK_MOUSE_S))
    except Exception:  # noqa: BLE001 - no answer is a no
        yes = False
    if not yes:
        return "mouse_declined"
    if policy == "session" and SESSION is not None:
        SESSION.mouse_ok = True
    return ""


def _mouse_asker(ctx: SkillContext, loop: Any) -> Mouse:
    """Asks at most once per call, and only when the real mouse is the last way left."""
    answer: list[str] = []

    def ask() -> str:
        if not answer:
            answer.append(_mouse_answer(ctx, loop))
        return answer[0]

    return ask


def _normalize(args: dict[str, Any]) -> dict[str, Any]:
    for alias in ("attachment", "files", "file", "paths", "path"):
        if alias in args and "attachments" not in args:
            value = args.pop(alias)
            args["attachments"] = value if isinstance(value, list) else [value]
    service = args.get("service")
    if isinstance(service, str):
        low = service.strip().lower()
        args["service"] = (GMAIL if "gmail" in low or "google" in low else
                           OUTLOOK if "outlook" in low or "hotmail" in low or "office" in low else low)
    return args


_FILES = {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 1024}, "maxItems": MAX_FILES,
          "description": "Full paths of the files to attach (a file Voxling just made: data.path of its result)."}
_ADDRESS_LIST = {"type": "array", "items": {"type": "string", "minLength": 3, "maxLength": 254}, "maxItems": 20}


def _describe_draft(a: dict[str, Any]) -> str:
    name = SERVICES.get(str(a.get("service") or GMAIL), SERVICES[GMAIL])[0]
    files = a.get("attachments") or []
    return (f"Open a new {name} email" + (f" to {', '.join(a['to'])}" if a.get("to") else "")
            + (f" with {len(files)} attached file{'s' if len(files) != 1 else ''}" if files else "") + " (not sent).")


_DRAFT = FunctionSkill(
    "web.mail_draft",
    "Open a new Gmail or Outlook-on-the-web email in the user's browser with to, cc, bcc, subject and body filled "
    "in, and attach files (full paths) through the email's attach button. Never sends it.",
    {"type": "object", "properties": {
        "service": {"type": "string", "enum": [GMAIL, OUTLOOK], "default": GMAIL},
        "to": _ADDRESS_LIST, "cc": _ADDRESS_LIST, "bcc": _ADDRESS_LIST,
        "subject": {"type": "string", "maxLength": 300},
        "body": {"type": "string", "maxLength": 1500},
        "attachments": _FILES,
        "on_the_web": {"type": "boolean",
                       "description": "Outlook only: true when the user said Outlook on the web (outlook.com, "
                                      "Hotmail). Otherwise an Outlook email goes to Outlook on this PC when it is "
                                      "set up."},
        **BROWSER_PARAMS,
    }, "additionalProperties": False},
    _run("web.mail_draft", _mail_draft),
    describe_fn=_describe_draft,
    risk_fn=_sources_risk,
    prepare_fn=_prepare,
)
_DRAFT.timeout_s = SKILL_TIMEOUT_S  # type: ignore[attr-defined]
_DRAFT.normalize = _normalize  # type: ignore[attr-defined]
register(_DRAFT)

_ATTACH = FunctionSkill(
    "web.mail_attach",
    "Attach files (full paths) to the new email already open in Gmail or Outlook on the web, through its attach "
    "button and the Windows file window, and confirm the attachment shows. Never sends it.",
    {"type": "object", "properties": {
        "attachments": {**_FILES, "minItems": 1},
        "service": {"type": "string", "enum": [GMAIL, OUTLOOK],
                    "description": "Default: whichever the browser window shows."},
        "browser": BROWSER_PARAMS["browser"],
    }, "required": ["attachments"], "additionalProperties": False},
    _run("web.mail_attach", _mail_attach),
    describe_fn=lambda a: f"Attach {len(a.get('attachments') or [])} file(s) to the new web email (not sent).",
    risk_fn=_sources_risk,
    prepare_fn=_prepare,
)
_ATTACH.timeout_s = SKILL_TIMEOUT_S  # type: ignore[attr-defined]
_ATTACH.normalize = _normalize  # type: ignore[attr-defined]
register(_ATTACH)
