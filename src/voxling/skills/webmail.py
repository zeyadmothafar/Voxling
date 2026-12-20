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
from collections import Counter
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

# The open email's own fields (casefolded, matched at the start of the accessible name).
BODY_NAMES = ("message body", "نص الرسالة", "متن الرسالة", "cuerpo del mensaje", "corps du message", "berichttekst",
              "nachrichtentext")
SUBJECT_NAMES = ("subject", "add a subject", "الموضوع", "موضوع", "asunto", "objet", "onderwerp", "betreff")
RECIPIENT_NAMES = {
    "to": ("to recipients", "to", "إلى", "المستلمون", "para", "à", "destinataires", "aan", "an"),
    "cc": ("cc recipients", "cc", "نسخة", "نسخة إلى"),
    "bcc": ("bcc recipients", "bcc", "نسخة مخفية", "cco", "cci"),
}
# Gmail shows these only with Settings > General > "Right-to-left editing support" on; Outlook on the web in its
# Format text tab.
RTL_NAMES = ("right-to-left", "right to left", "من اليمين إلى اليسار", "من اليمين لليسار", "من اليمين الى اليسار",
             "de derecha a izquierda", "de droite à gauche", "van rechts naar links", "rechts nach links")
FORMAT_NAMES = ("formatting options", "format text", "خيارات التنسيق", "تنسيق النص", "opciones de formato",
                "options de mise en forme", "opmaakopties", "formatierungsoptionen")
RTL_WAIT_S = 3.0  # the page laying the body out again after the right-to-left button
GMAIL_RTL_TIP = ("Gmail shows its right-to-left button only when Gmail's Settings > See all settings > General > "
                 "\"Right-to-left editing support\" is set to \"Right-to-left editing support ON\" (then Save "
                 "Changes at the bottom)")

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
NO_DRAFT_OPEN = N_("Voxling did not find the email it wrote open in a browser window, so it changed nothing and "
                   "opened no new email.")
EDIT_NOT_TAKEN = N_("The email did not take the change.")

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
        u.MapVirtualKeyW.argtypes = [W.UINT, W.UINT]
        u.MapVirtualKeyW.restype = W.UINT
        u.AttachThreadInput.argtypes = [W.DWORD, W.DWORD, W.BOOL]
        u.GetKeyboardState.argtypes = [ctypes.c_void_p]
        u.SetKeyboardState.argtypes = [ctypes.c_void_p]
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


VK_CONTROL, VK_LCONTROL = 0x11, 0xA2
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
_KEY_SETTLE_S = 0.35  # the browser reading the posted keys while Ctrl reads as held


def _key_lparam(vk: int, up: bool) -> int:
    scan = int(_user32().MapVirtualKeyW(vk, 0)) & 0xFF
    lp = 1 | (scan << 16)
    return lp | (1 << 30) | (1 << 31) if up else lp


def _post_ctrl_key_windows(hwnd: int, letter: str) -> bool:
    """Ctrl+``letter`` (v: paste, z: undo) posted to the browser window as key messages: no real keyboard, and
    only that window gets it. Chromium reads the Ctrl state of its own input thread, so for the moment the keys
    are read that state says Ctrl is down (its thread's input is joined to Voxling's, then let go)."""
    u = _user32()
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    vk = ord(letter.upper())
    tid = int(u.GetWindowThreadProcessId(hwnd, None) or 0)
    me = int(k.GetCurrentThreadId())
    if not tid:
        return False
    joined = bool(u.AttachThreadInput(me, tid, True))
    state = (ctypes.c_ubyte * 256)()
    saved = None
    try:
        if joined and u.GetKeyboardState(state):
            saved = bytes(state)
            state[VK_CONTROL] = state[VK_LCONTROL] = 0x80
            u.SetKeyboardState(state)
        sent = all(bool(u.PostMessageW(hwnd, msg, key, _key_lparam(key, msg == WM_KEYUP)))
                   for msg, key in ((WM_KEYDOWN, VK_CONTROL), (WM_KEYDOWN, vk), (WM_KEYUP, vk),
                                    (WM_KEYUP, VK_CONTROL)))
        time.sleep(_KEY_SETTLE_S)
        return sent
    finally:
        if saved is not None:
            u.SetKeyboardState((ctypes.c_ubyte * 256)(*saved))
        if joined:
            u.AttachThreadInput(me, tid, False)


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

    def text_direction(self, element: Any) -> str:
        return str(self._uia.text_direction(element) or "")

    def select_text(self, element: Any) -> bool:
        return bool(self._uia.select_text(element))

    def read_text(self, element: Any) -> str | None:
        return self._uia.full_text(element)

    def post_ctrl_key(self, hwnd: int, letter: str) -> bool:
        return _post_ctrl_key_windows(hwnd, letter)

    def clipboard_save(self) -> Any:
        from voxling.win.input import clipboard_save

        return clipboard_save()

    def clipboard_put(self, text: str, html: str | None, rtl: bool) -> int | None:
        from voxling.win.input import clipboard_put

        return clipboard_put(text, html, rtl)

    def clipboard_restore(self, saved: Any, seq: int | None) -> bool:
        from voxling.win.input import clipboard_restore

        return clipboard_restore(saved, seq)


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


# --------------------------------------------------------------------------- changing the open email


def _field(elements: Iterable[Any], names: Iterable[str], roles: tuple[str, ...] = ("field", "combobox", "document")
           ) -> list[Any]:
    names = tuple(names)
    return [e for e in elements if getattr(e, "role", "") in roles and getattr(e, "enabled", True)
            and _starts(_name(e), names)]


# Marks a page may put in text that a reader cannot see (zero width, direction marks, soft hyphens).
_INVISIBLE = re.compile("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
BODY_READ_MAX = 6000  # characters of the body the model gets back
PASTE_WAIT_S = 4.0  # the page taking the pasted body
UNDO_WAIT_S = 3.0


def _flat(text: Any) -> str:
    """Text to compare a field with: no white space (the browser joins paragraphs without new lines) and no
    invisible marks."""
    return "".join(_INVISIBLE.sub("", str(text or "")).split())


def _body(ui: Any, hwnd: int) -> Any | None:
    found = _field(ui.elements(hwnd), BODY_NAMES)
    return found[0] if len(found) == 1 else None


def body_text(ui: Any, element: Any) -> str:
    """All of the body's text (the controls table keeps only its start)."""
    read = getattr(ui, "read_text", None)
    text = read(element) if read is not None else None
    if text is None:
        text = getattr(element, "value", None)
    return str(text or "")


_WORD = re.compile(r"\d+|[^\W\d_]+")


def _words(text: Any) -> Counter:
    """The words and numbers of a text, counted. Chromium reads a right-to-left line that holds numbers back with
    its pieces in another order (20 Dec, "2,201,000" read before the Arabic words around it), so the body is
    compared by what it holds, and how often, not by where each piece sits."""
    return Counter(_WORD.findall(_INVISIBLE.sub("", str(text or "")).casefold()))


def body_check(now: str, new: str, before: str) -> str:
    """How the body reads after a change: "ok" (the new text, exactly once, nothing else), "unchanged", "duplicate"
    (the new text more than once), "leftover" (the new text and other text, such as the old body) or "other"."""
    if _flat(now) == _flat(new):
        return "ok"
    have, want = _words(now), _words(new)
    if have == want:
        return "ok"
    if _flat(now) == _flat(before) or (have and have == _words(before)):
        return "unchanged"
    if want and all(have[w] >= 2 * n for w, n in want.items()):
        return "duplicate"
    if want and all(have[w] >= n for w, n in want.items()):
        return "leftover"
    return "other"


_BODY_STATES = {
    "duplicate": "the new text came out twice",
    "leftover": "the new text came out with other text still in the body (such as the old text)",
    "other": "the body came out different from the new text",
    "unchanged": "the body did not take the new text",
    "not_found": "the email's body was not found",
    "several": "more than one email body is open in that window",
}


def _chips(elements: Iterable[Any]) -> list[str]:
    """File names the open email shows as attached (its chips), outside its text boxes."""
    out: list[str] = []
    for e in elements:
        if getattr(e, "role", "") in ("field", "document", "combobox", "edit"):
            continue
        for m in re.finditer(r"([^\\/:*?\"<>|\s][^\\/:*?\"<>|]{0,120}?\.[A-Za-z0-9]{2,5})(?=$|[\s.,;)])",
                             str(getattr(e, "name", "") or "")):
            name = re.sub(r"^(?:remove|delete|download|preview|view)?\s*(?:attachment|attached|المرفق|مرفق)\s*:?\s*",
                          "", m.group(1).strip(), flags=re.I)
            if name and name not in out and not name.casefold().startswith(("http", "www.")):
                out.append(name)
    # "Remove Report.pdf" beside "Report.pdf": the same file
    out = [n for n in out if not any(o != n and n.endswith(" " + o) for o in out)]
    return out[:MAX_FILES * 2]


_ADDRESS = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")


def read_compose(ui: Any, hwnd: int, kind: str) -> dict[str, Any]:
    """What the open email shows: recipients, subject, the whole body (cut at ``BODY_READ_MAX``), the files it
    shows as attached and the body's direction. Read through UI Automation; nothing is changed."""
    elements = ui.elements(hwnd)
    out: dict[str, Any] = {"service": SERVICES[kind][0]}
    for key in ("to", "cc", "bcc"):
        found = _field(elements, RECIPIENT_NAMES[key])
        value = str(getattr(found[0], "value", "") or "").strip() if len(found) == 1 else ""
        if value or key == "to":
            out[key] = value
    # Addresses Gmail and Outlook show as chips beside the To box (the box itself is then empty).
    chips = [a for e in elements if getattr(e, "role", "") in ("option", "listitem", "button")
             and not _name(e).startswith(("google account", "account manager", "from"))
             for a in _ADDRESS.findall(str(getattr(e, "name", "") or ""))]
    if chips:
        out["recipients_shown"] = list(dict.fromkeys(chips))[:20]
    subject = _field(elements, SUBJECT_NAMES)
    out["subject"] = str(getattr(subject[0], "value", "") or "") if len(subject) == 1 else ""
    bodies = _field(elements, BODY_NAMES)
    if len(bodies) == 1:
        text = body_text(ui, bodies[0]).strip("\n")
        out["body"] = text[:BODY_READ_MAX]
        if len(text) > BODY_READ_MAX:
            out["body_truncated"] = True
        direction = getattr(ui, "text_direction", None)
        if direction is not None and text.strip():
            out["direction"] = direction(bodies[0]) or "unknown"
    else:
        out["body"] = ""
        out["body_found"] = False if not bodies else "several"
    out["attachments"] = _chips(elements)
    return out


def _paste_body(ui: Any, hwnd: int, text: str, html: str, rtl: bool, before: str) -> tuple[str, str]:
    """Select only the body (UI Automation, inside the body) and paste ``text`` over it as HTML and plain text,
    with a Ctrl+V posted to the browser window. The user's clipboard is put back afterwards. Returns (state of
    ``body_check`` or "no_body", "not_selected", "no_clipboard", "no_keys"; what the body reads now)."""
    target = _body(ui, hwnd)
    if target is None:
        return "no_body", before
    try:
        ui.act(target, "focus")
    except Exception:  # noqa: BLE001 - selecting it focuses it too
        log.debug("could not focus the body first")
    select = getattr(ui, "select_text", None)
    if select is None or not select(target):
        return "not_selected", before
    saved = ui.clipboard_save()
    if saved is None:  # busy, or too big to put back: never lose the user's clipboard
        return "no_clipboard", before
    seq = ui.clipboard_put(text, html, rtl)
    if seq is None:
        return "no_clipboard", before
    try:
        if not ui.post_ctrl_key(hwnd, "v"):
            return "no_keys", before

        def taken() -> str:
            b = _body(ui, hwnd)
            now = body_text(ui, b) if b is not None else ""
            return now if body_check(now, text, before) != "unchanged" else ""

        now = _wait(taken, PASTE_WAIT_S)
        if not now:
            b = _body(ui, hwnd)
            now = body_text(ui, b) if b is not None else before
        return body_check(now, text, before), now
    finally:
        if not ui.clipboard_restore(saved, seq):
            log.info("edit: the clipboard was not put back (something else was copied meanwhile)")


def _undo_paste(ui: Any, hwnd: int, before: str) -> bool:
    """Undo a paste that came out wrong (Ctrl+Z posted to the window); True when the old body is back."""
    if not ui.post_ctrl_key(hwnd, "z"):
        return False

    def back() -> bool:
        b = _body(ui, hwnd)
        return b is not None and _flat(body_text(ui, b)) == _flat(before)

    return bool(_wait(back, UNDO_WAIT_S))


def replace_body(ui: Any, hwnd: int, text: str, rtl: bool, *, force: bool = False) -> dict[str, Any]:
    """Make the open email's body exactly ``text``, once: the whole body is selected and the new body pasted over
    it (as right-to-left HTML when ``rtl``), then read back. A paste that comes out wrong (twice, or with old text
    left) is undone and tried once more. When pasting cannot work, UI Automation sets the text instead (plain
    text). Returns {"state": "ok" or a key of ``_BODY_STATES``, "how": "paste" | "set_value" | "same", "body":
    what it reads now, "undone": bool}. ``force`` pastes even when the text is already there (to make it right to
    left)."""
    found = _field(ui.elements(hwnd), BODY_NAMES)
    if len(found) != 1:
        return {"state": "not_found" if not found else "several", "how": "", "body": ""}
    before = body_text(ui, found[0])
    if not force and _flat(before) == _flat(text):
        return {"state": "ok", "how": "same", "body": before}
    from voxling.win.input import body_html

    html = body_html(text, rtl)
    undone = False
    wrong = ""  # how a paste came out wrong, before it was undone
    state, now = "unchanged", before
    for attempt in range(2):
        state, now = _paste_body(ui, hwnd, text, html, rtl, before)
        log.info("edit: pasting the body (try %d): %s", attempt + 1, state)
        if state == "ok":
            return {"state": "ok", "how": "paste", "body": now}
        if state in ("duplicate", "leftover", "other"):
            wrong = state
            undone = _undo_paste(ui, hwnd, before)
            log.info("edit: the wrong paste was %s", "undone" if undone else "NOT undone")
            if not undone:
                return {"state": state, "how": "paste", "body": now, "undone": False}
            now = before
            continue
        if state != "unchanged":
            break  # no body, nothing selected, no clipboard, no keys: pasting cannot work here
    target = _body(ui, hwnd)
    if target is None:
        return {"state": "not_found", "how": "", "body": now}
    outcome = ui.act(target, "set_value", text)
    again = _body(ui, hwnd)
    now = body_text(ui, again) if again is not None else ""
    result = body_check(now, text, before)
    log.info("edit: setting the body through UI Automation: %s (%s)", result,
             "ok" if getattr(outcome, "ok", False) else "refused")
    out: dict[str, Any] = {"state": result, "how": "set_value", "body": now}
    if undone:
        out["undone"] = True
        if result == "unchanged" and wrong:
            out.update(state=wrong, how="paste")  # what went wrong is how the paste came out
    return out


def _rtl_wanted(args: dict[str, Any]) -> bool | None:
    """True: make the body right to left; False: leave it; None: nothing asked (an Arabic body is right to left
    by default, as Word paragraphs are)."""
    from voxling.win.input import rtl_text

    if isinstance(args.get("rtl"), bool):
        return args["rtl"]
    body = str(args.get("body") or "")
    return True if body and rtl_text(body) else None


_RTL_TIP_GIVEN = False  # the Gmail setting is explained once while Voxling runs


def forget_rtl_tip() -> None:
    """Tests: explain Gmail's right-to-left setting again."""
    global _RTL_TIP_GIVEN
    _RTL_TIP_GIVEN = False


def make_rtl(ui: Any, hwnd: int, service: str) -> tuple[str, str]:
    """Make the open email's body right to left with the service's own right-to-left button (the body selected
    first, through UI Automation), and read it back from where its lines sit. Returns (state, reason): state
    "rtl" (checked), "unchecked" (pressed, but the screen could not tell), "ltr" (not right to left); reason
    for "ltr": no_body, no_rtl_button or not_taken."""
    direction = getattr(ui, "text_direction", None)
    select = getattr(ui, "select_text", None)

    def body() -> Any | None:
        found = _field(ui.elements(hwnd), BODY_NAMES)
        return found[0] if len(found) == 1 else None

    target = body()
    if target is None:
        return "ltr", "no_body"
    if direction is not None and direction(target) == "rtl":
        return "rtl", ""
    elements = ui.elements(hwnd)
    button = next((e for e in elements if getattr(e, "role", "") in ("button", "menuitem")
                   and getattr(e, "enabled", True) and _starts(_name(e), RTL_NAMES)), None)
    if button is None:
        toggle = next((e for e in elements if getattr(e, "role", "") in ("button", "tab")
                       and _starts(_name(e), FORMAT_NAMES)), None)
        if toggle is not None:  # the formatting bar is hidden: show it, then look again
            ui.act(toggle, "invoke")
            SLEEP(STEP_S)
            button = next((e for e in ui.elements(hwnd) if getattr(e, "role", "") in ("button", "menuitem")
                           and getattr(e, "enabled", True) and _starts(_name(e), RTL_NAMES)), None)
    if button is None:
        log.info("rtl: %s shows no right-to-left button", service)
        return "ltr", "no_rtl_button"
    if select is not None:
        select(target)
    outcome = ui.act(button, "invoke")
    if not getattr(outcome, "ok", True):
        log.info("rtl: the right-to-left button did not respond")
        return "ltr", "not_taken"
    if direction is None:
        return "unchecked", ""
    seen = _wait(lambda: (lambda b: b is not None and direction(b) == "rtl")(body()), RTL_WAIT_S)
    if seen:
        return "rtl", ""
    now = body()
    state = direction(now) if now is not None else ""
    log.info("rtl: after the button the body reads %s", state or "unknown")
    return ("ltr", "not_taken") if state == "ltr" else ("unchecked", "")


def rtl_summary(state: str, reason: str, service: str) -> str:
    """What the model reads about the body's direction. Never "done" unless the screen showed it."""
    global _RTL_TIP_GIVEN
    if state == "rtl":
        return "The body is right to left: checked on the screen. "
    if state == "unchecked":
        return ("Voxling pressed the email's right-to-left button but could not check the result on the screen. "
                "Tell the user exactly that: you set it right to left but couldn't check it. Never say it is done. ")
    tip = ""
    if reason == "no_rtl_button" and service == GMAIL and not _RTL_TIP_GIVEN:
        _RTL_TIP_GIVEN = True
        tip = f"Tell the user once: {GMAIL_RTL_TIP}. "
    why = {"no_rtl_button": "pasting it again as right-to-left text did not change it, and the email shows no "
                            "right-to-left button", "no_body": "the email's body was not found",
           "not_taken": "pasting it as right-to-left text and the right-to-left button did not change it"
           }.get(reason, "it did not change")
    return (f"The body is NOT right to left yet ({why}). Do not say it is. {tip}Never try it with act: pasting or "
            "typing into the body adds a second copy of the text. Tell the user, or call web.mail_draft once more with "
            "edit true and rtl true (and the complete body) to try again. ")


def set_direction(ui: Any, hwnd: int, kind: str, *, pasted: bool) -> tuple[str, str]:
    """Make the open email's body right to left and read it back: (state, reason) as ``make_rtl``. Unless the body
    was just pasted as right-to-left text (``pasted``), it is pasted again as right-to-left HTML first (the most
    reliable way: it needs no setting in Gmail); then the service's own right-to-left button, if it shows one."""
    direction = getattr(ui, "text_direction", None)
    target = _body(ui, hwnd)
    if target is None:
        return "ltr", "no_body"
    if direction is not None and direction(target) == "rtl":
        return "rtl", ""
    if not pasted:
        text = body_text(ui, target)
        if text.strip():
            again = replace_body(ui, hwnd, text, True, force=True)
            if again["state"] == "ok":
                now = _body(ui, hwnd)
                if direction is not None and now is not None and \
                        _wait(lambda: direction(_body(ui, hwnd) or now) == "rtl", RTL_WAIT_S):
                    return "rtl", ""
    return make_rtl(ui, hwnd, kind)


def _body_said(outcome: dict[str, Any]) -> str:
    """What the model reads about a body change that did not come out right."""
    state = outcome.get("state", "")
    why = _BODY_STATES.get(state, "the body did not take the new text")
    said = f"The body was NOT changed as asked: {why}. "
    if outcome.get("undone"):
        said += "Voxling undid that, so the body holds what it held before. "
    elif state in ("duplicate", "leftover", "other"):
        now = str(outcome.get("body") or "")
        said += (f"It could NOT be undone: the body now reads: \"{now[:600]}\". Tell the user exactly that. "
                 if now else "It could NOT be undone. ")
    return said + ("Never paste or type into the body with act to fix it (that adds another copy). Tell the user, or "
                   "call web.mail_draft with edit true and the COMPLETE body once more. ")


def _set_field(ui: Any, hwnd: int, names: Iterable[str], text: str, what: str) -> str:
    """Put ``text`` in the open email's field; "ok" (read back), "unchecked", or why not."""
    found = _field(ui.elements(hwnd), names)
    if len(found) != 1:
        return "not_found" if not found else "several"
    before = getattr(found[0], "value", None)
    outcome = ui.act(found[0], "set_value", text)
    again = _field(ui.elements(hwnd), names)
    value = getattr(again[0], "value", None) if len(again) == 1 else None
    if value is not None and _flat(text)[:200] and _flat(text)[:200] in _flat(value):
        return "ok"  # the page shows it (Chromium joins a body's lines: compared without white space)
    if value is not None and (value == before or not getattr(outcome, "ok", False)):
        log.info("edit: the %s did not take the text", what)
        return "not_taken"
    return "unchecked"


def _mail_edit(args: dict[str, Any], ctx: SkillContext, mouse: Mouse | None = None) -> SkillResult:
    """Change the email Voxling already opened (Gmail or Outlook on the web, through UI Automation): its body,
    subject or recipients, its direction, more files. Never opens a new one; never sends."""
    from voxling.core import private

    service = str(args.get("service") or "")
    if service and service not in SERVICES:
        raise MailRefused("unknown_service", N_("Voxling writes web emails in Gmail or Outlook on the web."))
    for key in ("to", "cc", "bcc"):
        value = args.get(key)
        for item in value if isinstance(value, list) else [value]:
            _no_path(str(item or ""), key)
    subject = args.get("subject")
    if subject is not None:
        _no_path(str(subject), "subject")
    files = _files(args, ctx)
    if files and private.local_only():
        raise MailRefused("private_upload", PRIVATE_UPLOAD)
    app = ""
    if args.get("browser"):
        b = browsers.match(str(args["browser"]), browsers.installed())
        app = b.key if b else browsers.known_key(str(args["browser"]))
    with MAIL_UI() as ui:
        found = _compose_window(ui, service, app)
        if found is None:
            result = _fail(NO_DRAFT_OPEN)
            result.summary = ("Not changed: the email Voxling opened is not open in a browser window any more (or it "
                              "is still loading). No new email was opened. Ask the user whether it is still open, or "
                              "whether to open a new one.")
            result.data = {"reason": "no_compose", "edit": True}
            return result
        hwnd, kind = found
        name = SERVICES[kind][0]
        if len(_field(ui.elements(hwnd), BODY_NAMES)) > 1:
            raise MailRefused("several_compose", SEVERAL_COMPOSE)
        done: list[str] = []
        unchecked: list[str] = []
        failed: list[str] = []
        fields: list[tuple[str, Iterable[str], str]] = []
        if subject is not None:
            if any(c in str(subject) for c in "\r\n"):
                raise MailRefused("subject_lines", N_("The subject cannot have line breaks."))
            fields.append(("subject", SUBJECT_NAMES, str(subject)))
        for key in ("to", "cc", "bcc"):
            if args.get(key):
                fields.append((key, RECIPIENT_NAMES[key], ", ".join(_addresses(args.get(key), key))))
        for what, names, text in fields:
            state = _set_field(ui, hwnd, names, text, what)
            (done if state == "ok" else unchecked if state == "unchecked" else failed).append(what)
        want = _rtl_wanted(args)
        body_note = ""
        new_body = None if args.get("body") is None else str(args["body"]).replace("\r\n", "\n")
        outcome: dict[str, Any] = {}
        if new_body is not None:
            fields.append(("body", BODY_NAMES, new_body))
            outcome = replace_body(ui, hwnd, new_body, bool(want))
            if outcome["state"] == "ok":
                done.append("body")
                body_note = ("The body now holds exactly the new text, once, and nothing else (read back from the "
                             "page). " if outcome["how"] != "same" else "The body already held exactly that text. ")
            else:
                failed.append("body")
                body_note = _body_said(outcome)
        summary = f"Changed the email already open in {name}; no new email was opened. "
        if done:
            summary += f"Changed and checked: {', '.join(done)}. "
        if unchecked:
            summary += f"Changed, but the page could not be read back: {', '.join(unchecked)}. "
        if failed:
            summary += f"NOT changed: {', '.join(failed)}. "
        summary += body_note
        data: dict[str, Any] = {"service": name, "edit": True, "changed": done, "unchecked": unchecked,
                                "not_changed": failed}
        if outcome.get("how"):
            data["body_how"] = outcome["how"]
        verified: bool | None = bool(done) and not unchecked and not failed
        if want and "body" not in failed:
            pasted = outcome.get("state") == "ok" and outcome.get("how") == "paste"
            state, reason = set_direction(ui, hwnd, kind, pasted=pasted)
            data["direction"] = state if state != "ltr" else "ltr"
            if reason:
                data["direction_reason"] = reason
            summary += rtl_summary(state, reason, kind)
            if state != "rtl":
                verified = False if state == "ltr" else None
            elif not fields:
                verified = True
        attached_ok = True
        if files:
            attached = _attach_all(ui, hwnd, kind, files, mouse=mouse, app=app or _app_of(ui, hwnd))
            summary += attached.summary + " "
            data.update({k: v for k, v in attached.data.items() if k != "service"})
            attached_ok = attached.ok
            if not attached.ok:
                verified = False
            elif not fields and not want:
                verified = True
        data["email"] = read_compose(ui, hwnd, kind)
        summary += "Not sent: the draft stays for the user. data.email is what the email shows now."
    ok = not failed and attached_ok
    if not fields and not files and not want:
        ok, summary = False, "Nothing to change: give the new body, subject, recipients, files or rtl."
    result = SkillResult(ok, summary, data, None if ok else marked(EDIT_NOT_TAKEN), verified=verified,
                         seen="the open email shows the change" if verified else "")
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

    if args.pop("edit", False):
        args.pop("on_the_web", None)
        return _mail_edit(args, ctx, mouse)
    saved = _saved_first(args)
    args.pop("on_the_web", None)
    want_rtl = _rtl_wanted(args)
    args.pop("rtl", None)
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
    opened = saved + f"Opened a new {name} email{where} with the fields filled in. "
    app = choice.browser.key if choice.browser is not None else browsers.default_key()
    if not files and not want_rtl:
        # Read the new email back: a browser that took the address is not yet an email on the screen (20 Dec: the
        # call came back in 0.03 s, and nothing said what the email held).
        with MAIL_UI() as ui:
            found = _wait(lambda: _compose_window(ui, service, app), DRAFT_SEEN_S)
            shows = read_compose(ui, *found) if found else None
            if shows is not None and _draft_misses(args, shows):  # the page may still be filling it in
                shows = _wait(lambda: (lambda now: now if not _draft_misses(args, now) else None)(
                    read_compose(ui, *found)), SETTLE_S) or read_compose(ui, *found)
        return _draft_seen(opened, data, args, shows)
    with MAIL_UI() as ui:
        found = _wait(lambda: _compose_window(ui, service, app), COMPOSE_WAIT_S)
        if not found and not files:
            result = SkillResult(True, opened + "Not sent: the draft stays for the user. " + rtl_summary(
                "ltr", "no_body", service), {"direction": "ltr", "direction_reason": "compose_not_ready"})
        elif not found:
            exc = AttachFailed("compose_not_ready", COMPOSE_NOT_READY)
            result = _not_attached(name, files[0], exc, [], files[1:], opened)
            result.summary += (" Once the email shows in the browser (the user may need to sign in), call "
                               "web.mail_attach with the files, not web.mail_draft again.")
        else:
            hwnd, kind = found
            if files:
                result = _attach_all(ui, hwnd, kind, files, opened, mouse=mouse, app=app)
            else:
                result = SkillResult(True, opened + "Not sent: the draft stays for the user.", {})
            if want_rtl:
                settle(ui, hwnd)
                state, reason = set_direction(ui, hwnd, kind, pasted=False)
                result.data["direction"] = state
                if reason:
                    result.data["direction_reason"] = reason
                result.summary += " " + rtl_summary(state, reason, kind)
                if state != "rtl" and result.verified:
                    result.verified = None if state == "unchecked" else False
            result.data["email"] = read_compose(ui, hwnd, kind)
    result.data = {**data, **result.data}
    return result


DRAFT_SEEN_S = 15.0  # a new email showing in the browser, to read it back


def _draft_seen(opened: str, data: dict[str, Any], args: dict[str, Any], shows: dict[str, Any] | None) -> SkillResult:
    """The result for a new email without files: what the browser shows of it, read back."""
    if shows is None:
        return SkillResult(True, opened + "Voxling could not see the new email in the browser yet (it may still be "
                           "loading, or ask the user to sign in), so what it holds is not checked: do not say it is "
                           "ready; call web.mail_read to look again. Not sent: the draft stays for the user.",
                           {**data, "seen": False}, verified=None)
    misses = _draft_misses(args, shows)
    if misses:
        # Not "failed": the email is open, and a retry would open a second one. The model hears what is missing.
        return SkillResult(True, opened + f"But the email in the browser does not show the {' and '.join(misses)} "
                           "as asked (data.email is what it shows). Tell the user; to fix it call web.mail_draft with "
                           "edit true and the complete text, never a new email. Not sent: the draft stays for the "
                           "user.", {**data, "email": shows}, verified=None)
    empty = "" if args.get("body") else " Its body is empty."
    return SkillResult(True, opened + f"It shows in the browser as asked (read back).{empty} Not sent: the draft "
                       "stays for the user.", {**data, "email": shows}, verified=True,
                       seen="the new email shows in the browser with the fields filled in")


def _draft_misses(args: dict[str, Any], shows: dict[str, Any]) -> list[str]:
    """The fields a new email does not show as asked. Its body may hold more (Gmail adds the user's signature)."""
    body, subject = str(args.get("body") or ""), str(args.get("subject") or "")
    misses = []
    if body and body_check(shows.get("body", ""), body, "") not in ("ok", "leftover"):
        misses.append("body")
    if subject and _flat(shows.get("subject")) != _flat(subject):
        misses.append("subject")
    return misses


def _mail_read(args: dict[str, Any], ctx: SkillContext, mouse: Mouse | None = None) -> SkillResult:
    """What the new email open in the browser holds (web.mail_read): read only."""
    service = str(args.get("service") or "")
    if service and service not in SERVICES:
        raise MailRefused("unknown_service", N_("Voxling writes web emails in Gmail or Outlook on the web."))
    app = ""
    if args.get("browser"):
        b = browsers.match(str(args["browser"]), browsers.installed())
        app = b.key if b else browsers.known_key(str(args["browser"]))
    with MAIL_UI() as ui:
        found = _compose_window(ui, service, app)
        if found is None:
            result = _fail(NO_COMPOSE)
            result.summary = ("No new email is open in Gmail or Outlook on the web in a browser window, so there is "
                              "nothing to read.")
            result.data = {"reason": "no_compose"}
            return result
        shows = read_compose(ui, *found)
    n = len(shows.get("body") or "")
    files = shows.get("attachments") or []
    summary = (f"Read the email open in {shows['service']}: subject {shows.get('subject')!r}, a body of {n} "
               f"characters" + (f", {len(files)} file(s) shown as attached" if files else "") + ". data has its "
               "fields. To change the body call web.mail_draft with edit true and the COMPLETE new body: it replaces "
               "the body. Never paste or type into the body with act.")
    return SkillResult(True, summary, shows, verified=True, seen="the open email's fields, read from the page")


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
    for key in ("edit", "rtl"):
        if isinstance(args.get(key), bool):
            draft[key] = args[key]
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
    if a.get("edit"):
        return f"Change the {name} email Voxling opened (not sent)."
    return (f"Open a new {name} email" + (f" to {', '.join(a['to'])}" if a.get("to") else "")
            + (f" with {len(files)} attached file{'s' if len(files) != 1 else ''}" if files else "") + " (not sent).")


_DRAFT = FunctionSkill(
    "web.mail_draft",
    "Open a new Gmail or Outlook-on-the-web email in the user's browser with to, cc, bcc, subject and body filled "
    "in, and attach files (full paths) through the email's attach button. Never sends it. edit=true changes the email "
    "already open instead (never a second one).",
    {"type": "object", "properties": {
        "service": {"type": "string", "enum": [GMAIL, OUTLOOK], "default": GMAIL},
        "to": _ADDRESS_LIST, "cc": _ADDRESS_LIST, "bcc": _ADDRESS_LIST,
        "subject": {"type": "string", "maxLength": 300},
        "body": {"type": "string", "maxLength": 1500},
        "attachments": _FILES,
        "edit": {"type": "boolean", "x-unlisted": True,
                 "description": "true: change the email Voxling already opened (only the fields given: body, "
                                "subject, recipients, files, rtl) instead of opening a new one. Use it for every "
                                "change to a draft."},
        "rtl": {"type": "boolean", "x-unlisted": True,
                "description": "Make the body right to left and check it (an Arabic body is by default)."},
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

_READ = FunctionSkill(
    "web.mail_read",
    "Read an open web email. It gives the new email open in Gmail or Outlook on the web: to, subject, the "
    "whole body and the files shown as attached. Changes nothing.",
    {"type": "object", "properties": {
        "service": {"type": "string", "enum": [GMAIL, OUTLOOK],
                    "description": "Default: whichever the browser window shows."},
        "browser": BROWSER_PARAMS["browser"],
    }, "additionalProperties": False},
    _run("web.mail_read", _mail_read),
    describe_fn=lambda a: "Read the email open in the browser.",
    read_only=True,
)
_READ.normalize = _normalize  # type: ignore[attr-defined]
register(_READ)
