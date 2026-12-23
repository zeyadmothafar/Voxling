"""New emails in Gmail or Outlook on the web, with files attached, in the user's browser. Never sent.

* ``web.mail_draft`` opens the service's own compose page (``mail.google.com/mail/?view=cm`` or Outlook's
  ``deeplink/compose``) with to, cc, bcc, subject and body filled in, in the browser ``voxling.skills.browsers``
  picks (named, else the user's browser for web tasks, else the default; asked when it is not clear which
  one is signed in). With ``attachments`` it then attaches them the way ``web.mail_attach`` does.
  The address holds what fits in it: the people, the subject and a short plain text. Any other body is pasted into
  the open email with its layout: light Markdown (``core.mail_markup``) becomes headings, lists, bold and links, each
  block with its own direction. ``edit`` changes the email that is open, whoever wrote it: a new body in place of the
  old one, ``translate_to`` (each line in its place, ``core.mail_html``), ``rtl``. The signature stays. Every change is
  read back line by line (``win.uia_text``), with its headings and lists, and its direction from where the lines sit.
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
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import quote, urlencode

from voxling.core import mail_html, mail_markup as markup
from voxling.core.mail_markup import Block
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
TOO_LONG = N_("This text is too long for an email. Put it in a document and attach that instead.")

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


VK_BACK, VK_SHIFT, VK_CONTROL, VK_DELETE = 0x08, 0x10, 0x11, 0x2E
VK_LSHIFT, VK_RSHIFT, VK_LCONTROL = 0xA0, 0xA1, 0xA2
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
_KEY_SETTLE_S = 0.35  # the browser reading the posted keys while Ctrl reads as held


def _key_lparam(vk: int, up: bool, scan: int = 0, extended: bool = False) -> int:
    scan = scan or int(_user32().MapVirtualKeyW(vk, 0)) & 0xFF
    lp = 1 | (scan << 16) | (int(extended) << 24)
    return lp | (1 << 30) | (1 << 31) if up else lp


def _post_keys_windows(hwnd: int, messages: list[tuple[int, int, int]], held: tuple[int, ...]) -> bool:
    """Key messages ``(message, key, lparam)`` posted to the browser window: no real keyboard, and only that window
    gets them. Chromium reads which keys are held from its own input thread, so for the moment the messages are read
    that state says exactly ``held`` are down (its thread's input is joined to Voxling's, then let go)."""
    u = _user32()
    k = ctypes.WinDLL("kernel32", use_last_error=True)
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
            for i in range(256):
                state[i] = 0x80 if i in held else state[i] & 0x01  # nothing else down; Caps Lock and so on stay
            u.SetKeyboardState(state)
        elif held:
            return False  # without the held keys a paste would type a letter
        sent = all(bool(u.PostMessageW(hwnd, msg, key, lparam)) for msg, key, lparam in messages)
        time.sleep(_KEY_SETTLE_S)
        return sent
    finally:
        if saved is not None:
            u.SetKeyboardState((ctypes.c_ubyte * 256)(*saved))
        if joined:
            u.AttachThreadInput(me, tid, False)


def _post_ctrl_key_windows(hwnd: int, letter: str) -> bool:
    """Ctrl+``letter`` (a: select all, c: copy, v: paste, z: undo) posted to the browser window."""
    vk = ord(letter.upper())
    return _post_keys_windows(hwnd, [(msg, key, _key_lparam(key, msg == WM_KEYUP)) for msg, key in (
        (WM_KEYDOWN, VK_CONTROL), (WM_KEYDOWN, vk), (WM_KEYUP, vk), (WM_KEYUP, VK_CONTROL))], (VK_CONTROL, VK_LCONTROL))


def _post_clear_windows(hwnd: int) -> bool:
    """Delete, then Backspace, posted to the browser window: the selected text goes, and then the heading or list
    point it started in, which would otherwise swallow the text pasted next."""
    return _post_keys_windows(hwnd, [(msg, key, _key_lparam(key, msg == WM_KEYUP, extended=key == VK_DELETE))
                                     for key in (VK_DELETE, VK_BACK) for msg in (WM_KEYDOWN, WM_KEYUP)], ())


def _post_direction_windows(hwnd: int, rtl: bool) -> bool:
    """Ctrl with the right Shift key (right to left) or the left one (left to right), posted to the browser window:
    Chromium's own command for the writing direction of the selected paragraphs. It works in any text box, a rich
    editor too, and keeps everything in it; it needs a right-to-left keyboard language in Windows."""
    shift, scan = (VK_RSHIFT, 0x36) if rtl else (VK_LSHIFT, 0x2A)
    return _post_keys_windows(hwnd, [
        (WM_KEYDOWN, VK_CONTROL, _key_lparam(VK_CONTROL, False)), (WM_KEYDOWN, VK_SHIFT, _key_lparam(VK_SHIFT, False, scan)),
        (WM_KEYUP, VK_SHIFT, _key_lparam(VK_SHIFT, True, scan)), (WM_KEYUP, VK_CONTROL, _key_lparam(VK_CONTROL, True))],
        (VK_CONTROL, VK_LCONTROL, VK_SHIFT, shift))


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

    def post_clear(self, hwnd: int) -> bool:
        return _post_clear_windows(hwnd)

    def post_direction(self, hwnd: int, rtl: bool) -> bool:
        return _post_direction_windows(hwnd, rtl)

    def body_lines(self, element: Any) -> list[Any] | None:
        from voxling.win import uia_text

        return uia_text.lines(self._uia, element)

    def caret_start(self, element: Any) -> bool:
        from voxling.win import uia_text

        return uia_text.select(self._uia, element, "start")

    def all_selected(self, element: Any) -> bool:
        from voxling.win import uia_text

        return uia_text.all_selected(self._uia, element)

    def sides(self, element: Any) -> list[tuple[str, str]] | None:
        from voxling.win import uia_text

        return uia_text.sides(self._uia, element)

    def clipboard_html(self) -> tuple[str, int] | None:
        from voxling.win.input import clipboard_html

        return clipboard_html()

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
    # "Message body, press Alt+F10 to exit" is what Outlook on the web calls its body.
    return any(name == o or name.startswith((o + " ", o + "…", o + ",")) for o in options)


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
            got = ui.act(control, "invoke")
            done = bool(getattr(got, "ok", False) or getattr(got, "sent", False))  # raised, but it may still open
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
_INVISIBLE = markup.INVISIBLE
BODY_MAX = 60_000  # characters of a body Voxling writes; a longer text belongs in a document
BODY_READ_MAX = 12_000  # characters of the body the model gets back
PASTE_WAIT_S = 6.0  # the page taking the pasted body
SAME_STEP_S = 0.25  # two reads this far apart that say the same: the page has stopped changing
CLEAR_WAIT_S = 1.5
COPY_WAIT_S = 2.0
SELECT_WAIT_S = 1.0
UNDO_WAIT_S = 1.0  # after each Ctrl+Z
UNDOS = 5  # a replaced body is up to three steps back (paste, Backspace, Delete)
CLIPBOARD_TRIES = 6


def _flat(text: Any) -> str:
    """Text to compare a field with: no white space (the browser joins paragraphs without new lines) and no
    invisible marks."""
    return markup.flat(text)


def _body(ui: Any, hwnd: int) -> Any | None:
    found = _field(ui.elements(hwnd), BODY_NAMES)
    return found[0] if len(found) == 1 else None


def body_text(ui: Any, element: Any) -> str:
    """All of the body's text as one string (the controls table keeps only its start). Only to compare with, and
    only where ``Shown`` has no lines: it joins the paragraphs, and moves numbers in right-to-left lines. It is
    never put back into an email."""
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
    """How the body reads after a change, from its text alone: "ok" (the new text, exactly once, nothing else),
    "unchanged", "duplicate" (the new text more than once), "leftover" (the new text and other text, such as the old
    body) or "other". ``mail_markup.compare`` is used instead wherever the page gives the body line by line."""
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


@dataclass
class Shown:
    """What the open email's body shows: its lines (headings, paragraphs, list points), or only its text."""
    lines: list[Block]
    exact: bool  # read line by line; False: from one string, without its structure
    text: str = ""

    @property
    def empty(self) -> bool:
        return not any(_flat(b.text) for b in self.lines)

    @property
    def lists(self) -> bool:
        return any(b.kind in markup.LISTS for b in self.lines)

    def body(self) -> str:
        """As a body the model can read and give back."""
        return markup.to_markdown(self.lines) if self.exact else self.text


def shown(ui: Any, hwnd: int) -> Shown:
    target = _body(ui, hwnd)
    if target is None:
        return Shown([], False)
    read = getattr(ui, "body_lines", None)
    lines = read(target) if read is not None else None
    if lines is not None:
        return Shown(list(lines), True)
    text = body_text(ui, target)
    return Shown([Block(markup.PARA, line) if line.strip() else Block(markup.BLANK) for line in text.split("\n")],
                 False, text)


@dataclass
class Body:
    """A body to write: its HTML and plain text, the lines it must show afterwards, and ``keep``: the lines that stay
    after it (a signature, a quoted message), already part of ``html`` when they are pasted with it."""
    html: str
    text: str
    lines: list[Block]
    rtl: bool
    keep: list[Block] = field(default_factory=list)
    written: bool = True  # ``lines`` came from a written body (with ** and links), not from a page

    def judge(self, now: Shown, before: Shown) -> str:
        if now.exact:
            return markup.compare(now.lines, self.lines, before.lines, self.keep, written=self.written)
        want = markup.to_text(self.lines) if self.written else "\n".join(b.text for b in self.lines)
        return body_check(now.text, "\n".join([want, *(b.text for b in self.keep)]) if self.keep else want,
                          before.text)


def written_body(text: str, rtl: bool) -> Body:
    from voxling.win.input import body_html

    lines = markup.parse(text)
    return Body(body_html(text, rtl), markup.to_text(lines), lines, rtl)


_BODY_STATES = {
    "duplicate": "the new text came out twice",
    "leftover": "the new text came out with other text still in the body (such as the old text)",
    "other": "the body came out different from the new text",
    "unchanged": "the body did not take the new text",
    "not_found": "the email's body was not found",
    "several": "more than one email body is open in that window",
    "no_body": "the email's body was not found",
    "not_selected": "the text in the body could not be selected",
    "no_clipboard": "the clipboard was busy, or holds something too large for Voxling to put back afterwards",
    "no_keys": "the browser window did not take the paste",
    "not_copied": "the open email could not be read with its layout",
    "empty": "the body has no text to translate",
    "no_model": "Voxling has no text model it may use for the translation now (read the body with web.mail_read, "
                "translate it, and give it back whole in body)",
    "not_translated": "the text model did not give a translation",
    "moved": "the email changed while Voxling was working on it, so Voxling left it alone",
}


class _Clip:
    """The user's clipboard: kept before Voxling puts anything on it, and put back at the end (unless something else
    was copied meanwhile: that stays)."""

    def __init__(self, ui: Any) -> None:
        self.ui, self.saved, self.seq = ui, None, None

    def __enter__(self) -> "_Clip":
        return self

    def __exit__(self, *_exc: Any) -> None:
        if self.saved is not None and self.seq is not None and not self.ui.clipboard_restore(self.saved, self.seq):
            log.info("edit: the clipboard was not put back (something else was copied meanwhile)")
        self.saved = self.seq = None

    def put(self, text: str, html: str | None, rtl: bool) -> bool:
        for i in range(CLIPBOARD_TRIES):
            if i:
                SLEEP(STEP_S)
            if self.saved is None:
                self.saved = self.ui.clipboard_save()  # None: busy, or too big to put back: never lose it
            seq = None if self.saved is None else self.ui.clipboard_put(text, html, rtl)
            if seq is not None:
                self.seq = seq
                return True
        return False

    def copied(self, hwnd: int) -> str | None:
        """The HTML of what is selected in the browser window (a posted Ctrl+C)."""
        read = getattr(self.ui, "clipboard_html", None)
        if read is None or not self.put("", None, False):
            return None
        if not self.ui.post_ctrl_key(hwnd, "c"):
            return None
        got = _wait(read, COPY_WAIT_S)
        if not got:
            return None
        self.seq = got[1]
        return str(got[0])


def _select_all(ui: Any, hwnd: int, target: Any) -> bool:
    """Select the whole body and nothing else: through UI Automation, and where that falls short (a body that starts
    with a list: its first point cannot be selected that way) with Ctrl+A posted to the focused body."""
    select = getattr(ui, "select_text", None)
    if select is None or not select(target):
        return False
    whole = getattr(ui, "all_selected", None)
    if whole is None:
        return True
    if _wait(lambda: whole(target), SELECT_WAIT_S):
        return True
    log.info("edit: the body was not all selected; selecting it with Ctrl+A")
    return bool(ui.post_ctrl_key(hwnd, "a") and _wait(lambda: whole(target), SELECT_WAIT_S))


def _caret(ui: Any, target: Any) -> bool:
    """The caret at the start of the body, with nothing selected."""
    caret = getattr(ui, "caret_start", None)
    return bool(caret is not None and target is not None and caret(target))


def _kinds(lines: Iterable[Block], *kinds: str) -> list[str]:
    """What the lines are, in order, without the empty ones; only ``kinds`` when given."""
    return [b.kind for b in lines if _flat(b.text) and (not kinds or b.kind in kinds)]


def _parts_kept(now: Iterable[Block], want: Iterable[Block]) -> bool:
    """Every heading and every list point is there, in order. (Empty lines and line breaks are not looked at.)"""
    parts = (markup.HEADING, *markup.LISTS)
    return _kinds(now, *parts) == _kinds(want, *parts)


def _proven(outcome: dict[str, Any], want: Iterable[Block]) -> bool:
    """A body with state "layout" that is there as asked all the same: every word was read back, once and in order, and so was
    every heading and list point. Only its empty lines or line breaks look different, which is told and is no doubt."""
    now = outcome.get("shown")
    return outcome.get("state") == "layout" and now is not None and now.exact and _parts_kept(
        now.lines, [*want, *(outcome.get("kept") or [])])


def _counts(lines: Iterable[Block]) -> str:
    """``h6 p12 li9 blank5``: a body's layout for the log, without a word of it."""
    kinds = ["blank" if b.kind == markup.BLANK else "li" if b.kind in markup.LISTS else b.kind for b in lines]
    return " ".join(f"{k}{kinds.count(k)}" for k in ("h", "p", "li", "blank"))


def _settled(ui: Any, hwnd: int, before: Shown) -> Shown:
    """The body once the page has stopped changing it: two reads in a row that say the same and are not ``before``."""
    end = CLOCK() + PASTE_WAIT_S
    last: Shown | None = None
    while True:
        now = shown(ui, hwnd)
        if (now == last and now != before) or CLOCK() >= end:
            return now
        last = now
        SLEEP(SAME_STEP_S)


def _paste(ui: Any, hwnd: int, clip: _Clip, body: Body, before: Shown, start: bool) -> tuple[str, Shown]:
    """Paste ``body`` over the whole body (cleared first), or at its ``start``, as HTML and plain text, with a Ctrl+V
    posted to the browser window. Returns (a state of ``mail_markup.compare`` or a reason of ``_BODY_STATES``; what
    the body shows now)."""
    target = _body(ui, hwnd)
    if target is None:
        return "no_body", before
    try:
        ui.act(target, "focus")
    except Exception:  # noqa: BLE001 - selecting it focuses it too
        log.debug("could not focus the body first")
    ready = (start or before.empty) and _caret(ui, target)
    if not ready and (start or not _select_all(ui, hwnd, target)):
        return "not_selected", before
    if not clip.put(body.text, body.html, body.rtl):
        return "no_clipboard", before
    clear = getattr(ui, "post_clear", None)
    from_ = before
    if not start and not before.empty and clear is not None and clear(hwnd):
        # A heading or a list the old text starts with would swallow the new text (it came out inside the heading).
        _wait(lambda: shown(ui, hwnd).empty, CLEAR_WAIT_S)
        from_ = shown(ui, hwnd)
        if not from_.empty and from_ != before:
            return "other", from_
    if not ui.post_ctrl_key(hwnd, "v"):
        return "no_keys", from_
    now = _settled(ui, hwnd, from_)
    return body.judge(now, before), now


def _undo_paste(ui: Any, hwnd: int, before: Shown) -> bool:
    """Undo a paste that came out wrong (Ctrl+Z posted to the window, step by step); True when the old body is back."""
    def back() -> bool:
        now = shown(ui, hwnd)
        return now == before if now.exact else _flat(now.text) == _flat(before.text)

    for _ in range(UNDOS):
        if back():
            return True
        if not ui.post_ctrl_key(hwnd, "z"):
            return False
        if _wait(back, UNDO_WAIT_S):
            return True
    return back()


def put_body(ui: Any, hwnd: int, clip: _Clip, body: Body, before: Shown, *, start: bool = False,
             old_html: str = "") -> dict[str, Any]:
    """Write ``body`` into the open email and read it back, once: over the whole body, or at its ``start`` (a new
    email, whose signature stays under it). A paste that came out wrong is undone, and tried once more only when the
    old body is seen to be back: a paste that may still be there is never repeated. When the undo fails, the old body
    (``old_html``) is pasted back. Returns {"state": "ok", "layout" (every word is there, once, in another layout) or
    a key of ``_BODY_STATES``, "how": "paste" | "set_value", "body": what it reads now, "undone": bool}."""
    state, now, undone = "unchanged", before, False
    for attempt in range(2):
        state, now = _paste(ui, hwnd, clip, body, before, start)
        log.info("edit: pasting the body (try %d): %s", attempt + 1, state)
        if state == "layout":
            log.info("edit: the layout: written %s; shown %s; shown before %s", _counts([*body.lines, *body.keep]), _counts(now.lines),
                     _counts(before.lines))
        if state in ("ok", "layout"):
            return {"state": state, "how": "paste", "body": now.body(), "shown": now}
        if state in ("no_body", "not_selected", "no_clipboard"):
            break
        undone = _undo_paste(ui, hwnd, before)
        log.info("edit: the wrong paste was %s", "undone" if undone else "NOT undone")
        if not undone:
            if old_html and not start:
                old = Body(old_html, before.text, before.lines, body.rtl, written=False)
                again, now = _paste(ui, hwnd, clip, old, shown(ui, hwnd), False)
                undone = again == "ok"
                log.info("edit: pasting the old body back: %s", again)
            return {"state": state, "how": "paste", "body": now.body(), "undone": undone, "shown": now}
        now = before
        if state == "no_keys":
            break
    out: dict[str, Any] = {"state": state, "how": "paste", "body": now.body(), "undone": undone, "shown": now}
    if len(body.lines) == 1 and not body.keep and body.written and not markup.structured(body.lines) and before.empty:
        # One plain line has no layout to lose: UI Automation can set it. Longer text never goes in this way: it
        # would come out as one run of words.
        target = _body(ui, hwnd)
        if target is not None:
            outcome = ui.act(target, "set_value", body.text)
            now = _settled(ui, hwnd, before)
            result = body.judge(now, before)
            log.info("edit: setting the body through UI Automation: %s (%s)", result,
                     "ok" if getattr(outcome, "ok", False) else "refused")
            if result == "ok":
                return {"state": "ok", "how": "set_value", "body": now.body(), "shown": now}
    return out


def _copied(ui: Any, hwnd: int, clip: _Clip, before: Shown) -> Any | None:
    """The open body as HTML (``mail_html.Node``), copied from the page; None when it could not be had, or is not
    what the page shows."""
    target = _body(ui, hwnd)
    if target is None or before.empty or not _select_all(ui, hwnd, target):
        return None
    html = clip.copied(hwnd)
    _caret(ui, target)  # never leave the whole email selected: the next key would replace it
    if not html:
        log.info("edit: the open body could not be copied")
        return None
    root = mail_html.read(mail_html.fragment(html))
    if before.exact and markup.compare(before.lines, mail_html.blocks(root), written=False) not in ("ok", "layout"):
        log.info("edit: what was copied is not the open body")
        return None
    return root


def _without(lines: list[Block], tail: list[Block]) -> list[Block]:
    """A new body without the signature the model repeated under it: the email keeps its own."""
    end = [_flat(b.text) for b in tail if _flat(b.text)]
    have = [i for i, b in enumerate(lines) if b.kind != markup.BLANK]
    said = [_flat(markup.plain(lines[i].text)) for i in have]
    cut = None
    for skip in (0, 1):  # with and without the "-- " line
        want = end[skip:]
        if cut is None and want and len(have) > len(want) and said[-len(want):] == want:
            cut = have[-len(want)]
    if cut is None and end[:1] == ["--"] and "--" in said[1:]:
        # The same signature in other words: a translated body came with the name in it translated too (22 Dec 2026).
        at = len(said) - 1 - said[::-1].index("--")
        if at and 0 < len(said) - 1 - at <= len(end) - 1:
            cut = have[at]
    if cut is None:
        return lines
    out = lines[:cut]
    while out and (out[-1].kind == markup.BLANK or _flat(out[-1].text) == "--"):
        out.pop()
    return out


def replace_body(ui: Any, hwnd: int, text: str, rtl: bool) -> dict[str, Any]:
    """Make the open email's body exactly ``text`` (light Markdown), once, with the signature and any quoted message
    that were under it left as they were. Returns ``put_body``'s result, with "how": "same" when nothing had to
    change and "kept": the lines that stayed under the new text."""
    found = _field(ui.elements(hwnd), BODY_NAMES)
    if len(found) != 1:
        return {"state": "not_found" if not found else "several", "how": "", "body": ""}
    before = shown(ui, hwnd)
    body = written_body(text, rtl)
    if body.judge(before, Shown([], before.exact)) == "ok":
        return {"state": "ok", "how": "same", "body": before.body(), "shown": before}
    with _Clip(ui) as clip:
        root = _copied(ui, hwnd, clip, before) if getattr(ui, "clipboard_html", None) is not None else None
        old_html = ""
        if root is not None:
            old_html = mail_html.write(root)
            _head, tail = mail_html.split_tail(root)
            keep = [b for b in mail_html.blocks(tail) if _flat(b.text)]
            if keep:
                body.lines, body.keep = _without(body.lines, keep), keep
                if body.judge(before, Shown([], before.exact)) == "ok":
                    return {"state": "ok", "how": "same", "body": before.body(), "shown": before, "kept": keep}
                body.html = markup.to_html(body.lines, rtl) + mail_html.write(tail)
                body.text = markup.to_text(body.lines + [Block(markup.BLANK), *keep])
        out = put_body(ui, hwnd, clip, body, before, old_html=old_html)
    out["kept"] = body.keep
    return out


def write_new_body(ui: Any, hwnd: int, text: str, rtl: bool) -> dict[str, Any]:
    """Put ``text`` into a new email, above the signature the page put there."""
    before = shown(ui, hwnd)
    body = written_body(text, rtl)
    body.keep = [b for b in before.lines if _flat(b.text)]
    with _Clip(ui) as clip:
        out = put_body(ui, hwnd, clip, body, before, start=True)
    out["kept"] = body.keep
    return out


# The running event loop, for the text model a skill asks while it works in its own thread.
_LOOP: ContextVar[Any] = ContextVar("voxling_webmail_loop", default=None)
TRANSLATE_WAIT_S = 150.0


def _translated(sources: list[str], ctx: SkillContext, language: str) -> list[str | None]:
    """``mail_translate.translate`` from the skill's thread."""
    from . import mail_translate

    loop = _LOOP.get()
    job = mail_translate.translate(sources, ctx, language)
    if loop is None:
        return asyncio.run(job)
    return asyncio.run_coroutine_threadsafe(job, loop).result(TRANSLATE_WAIT_S)


def translate_body(ui: Any, hwnd: int, ctx: SkillContext, language: str) -> dict[str, Any]:
    """The open email's subject and body in ``language``, whoever wrote it: each heading, paragraph and list point is
    translated in its place, so the layout, links and pictures stay, and so do the signature and a quoted message.
    The body then runs the way the language does. Returns ``put_body``'s result with "rtl", "subject" (the
    translated subject, or "") and "left" (lines that could not be translated and stayed as they were)."""
    from voxling.win.input import rtl_text

    from .summarize import Unavailable

    before = shown(ui, hwnd)
    if before.empty:
        return {"state": "empty", "how": "", "body": ""}
    with _Clip(ui) as clip:  # the user has their clipboard back while the model works
        root = _copied(ui, hwnd, clip, before)
    if root is None:
        return {"state": "not_copied", "how": "", "body": before.body(), "undone": True}
    old_html = mail_html.write(root)
    head, tail = mail_html.split_tail(root)
    found = mail_html.pieces(head)
    field_ = _field(ui.elements(hwnd), SUBJECT_NAMES)
    subject = str(getattr(field_[0], "value", "") or "").strip() if len(field_) == 1 else ""
    try:
        got = _translated([p.source for p in found] + ([subject] if subject else []), ctx, language)
        done = [p.made(t) if t else None for p, t in zip(found, got)]
        # A line whose marks came back wrong: its strings one by one, which cannot lose a link.
        retry = [t for p, made, text in zip(found, done, got) if made is None and text for t in p.texts()]
        single = _translated([t.source for t in retry], ctx, language) if retry else []
    except Unavailable as exc:
        return {"state": "no_model", "how": "", "why": str(exc), "body": before.body()}
    left = 0
    for text, new in zip(retry, single):
        if new:
            text.put(new)
        else:
            left += 1
    for piece, made, text in reversed(list(zip(found, done, got))):  # the last first: a line may change its length
        if made is not None:
            piece.put(made)
        elif not text:
            left += 1
    if found and left >= len(found):
        return {"state": "not_translated", "how": "", "body": before.body()}
    rtl = rtl_text(head.text())
    mail_html.turn(head, rtl)
    keep = [b for b in mail_html.blocks(tail) if _flat(b.text)]
    lines = mail_html.blocks(head)
    body = Body(mail_html.write(head) + mail_html.write(tail), "\n".join(b.text for b in [*lines, *keep]), lines, rtl,
                keep, written=False)
    if shown(ui, hwnd) != before:
        return {"state": "moved", "how": "", "body": shown(ui, hwnd).body()}
    with _Clip(ui) as clip:
        out = put_body(ui, hwnd, clip, body, before, old_html=old_html)
    after = out.get("shown")
    if out["state"] == "layout" and before.exact and after.exact and _kinds(after.lines) == _kinds(before.lines) and (
            any(b.kind == markup.BLANK for b in after.lines) or not any(b.kind == markup.BLANK for b in before.lines)):
        # Every word is there, once and in order, and the page shows it line for line as it showed the text before: only the
        # copied HTML tells its empty lines in another way than the page does (23 Dec 2026: a translation called not confirmed).
        out["state"] = "ok"
    new_subject = (got[len(found)] or "") if subject and len(got) > len(found) else ""
    return {**out, "rtl": rtl, "subject": new_subject.strip(), "left": left, "kept": keep, "lines": lines}


def _rtl_wanted(args: dict[str, Any]) -> bool | None:
    """True: make the body right to left; False: left to right; None: nothing asked (an Arabic body is right to left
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


def _letters(text: str) -> str:
    return "".join(sorted(ch for ch in _flat(text) if ch.isalpha()))


def body_side(ui: Any, hwnd: int, keep: Iterable[Block] = ()) -> str:
    """Which way the body runs, from where its lines sit on the screen: "rtl", "ltr", "mixed", or "" when no line
    tells. ``keep``: lines that do not count (a signature stays as it is)."""
    target = _body(ui, hwnd)
    if target is None:
        return ""
    read = getattr(ui, "sides", None)
    found = read(target) if read is not None else None
    if found is None:
        direction = getattr(ui, "text_direction", None)
        return str(direction(target) or "") if direction is not None else ""
    skip = {_letters(b.text) for b in keep}
    seen = {side for words, side in found if side and _letters(words) and _letters(words) not in skip}
    return seen.pop() if len(seen) == 1 else "mixed" if seen else ""


def _turn_with_keys(ui: Any, hwnd: int, rtl: bool, before: Shown) -> bool:
    """The browser's own writing-direction keys on the whole body. Nothing is pasted: everything in it stays."""
    post = getattr(ui, "post_direction", None)
    target = _body(ui, hwnd)
    if post is None or target is None or not _select_all(ui, hwnd, target):
        return False
    done = bool(post(hwnd, rtl))
    _caret(ui, target)
    now = shown(ui, hwnd)
    if before.exact and markup.compare(now.lines, before.lines, written=False) not in ("ok", "layout"):
        log.info("direction: the text changed with the direction keys; undoing it")
        _undo_paste(ui, hwnd, before)
        return False
    return done


def _turn_with_html(ui: Any, hwnd: int, rtl: bool, before: Shown) -> tuple[bool, list[Block]]:
    """The body copied with its layout, every block of it turned, and pasted back over itself. Returns (pasted and
    read back, the lines of the signature, which keep their own direction)."""
    from voxling.win.input import rtl_text

    if getattr(ui, "clipboard_html", None) is None:
        return False, []
    with _Clip(ui) as clip:
        root = _copied(ui, hwnd, clip, before)
        if root is None:
            return False, []
        old_html = mail_html.write(root)
        head, tail = mail_html.split_tail(root)
        mail_html.turn(head, rtl)
        if rtl and rtl_text(tail.text()):
            mail_html.turn(tail, True)
        keep = [b for b in mail_html.blocks(tail) if _flat(b.text)]
        lines = mail_html.blocks(head)
        body = Body(mail_html.write(head) + mail_html.write(tail), "\n".join(b.text for b in before.lines), lines, rtl,
                    keep, written=False)
        out = put_body(ui, hwnd, clip, body, before, old_html=old_html)
    return out["state"] in ("ok", "layout"), keep


def press_rtl_button(ui: Any, hwnd: int, service: str) -> tuple[str, str]:
    """The service's own right-to-left button (Gmail shows it only with a setting of its own on), with the body
    selected. Returns (state, reason) like ``set_direction``."""
    target = _body(ui, hwnd)
    if target is None:
        return "ltr", "no_body"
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
    _select_all(ui, hwnd, target)
    outcome = ui.act(button, "invoke")
    _caret(ui, target)
    if not getattr(outcome, "ok", True) and not getattr(outcome, "sent", False):
        log.info("rtl: the right-to-left button did not respond")
        return "ltr", "not_taken"
    return "unchecked", ""


def set_direction(ui: Any, hwnd: int, kind: str, *, rtl: bool = True, pasted: bool = False,
                  keep: Iterable[Block] = ()) -> tuple[str, str]:
    """Make the open email's body run right to left (or left to right) and read it back from where its lines sit.
    Returns (state, reason): "rtl" or "ltr" as read on the screen, "unchecked" (set, but the screen could not tell);
    reason when it is not as asked: no_body, empty, no_rtl_button or not_taken.

    Three ways, none of which touches the user's keyboard, until one is seen to have worked:

    1. the browser's own writing-direction keys (``post_direction``): nothing is pasted, so nothing can be lost. They
       leave a list's points on their old margin, so a body with a list takes the second way first;
    2. the body copied as HTML, each block given its direction, and pasted back (not when Voxling ``pasted`` it with
       its direction a moment ago);
    3. the mail service's own button."""
    want, other = ("rtl", "ltr") if rtl else ("ltr", "rtl")
    keep = list(keep)
    if _body(ui, hwnd) is None:
        return other, "no_body"
    if body_side(ui, hwnd, keep) == want:
        return want, ""
    before = shown(ui, hwnd)
    if before.empty:
        return other, "empty"
    ways = ["keys"] if pasted else ["html", "keys"] if before.lists else ["keys", "html"]
    for way in [*ways, *(["button"] if rtl else [])]:
        reason = ""
        if way == "keys":
            done = _turn_with_keys(ui, hwnd, rtl, before)
        elif way == "html":
            done, keep_now = _turn_with_html(ui, hwnd, rtl, before)
            keep = keep_now or keep
        else:
            state, reason = press_rtl_button(ui, hwnd, kind)
            done = state == "unchecked"
        if not done:
            if way == "button":
                return other, reason or "not_taken"
            log.info("direction: %s did not work", way)
            continue
        if _wait(lambda: body_side(ui, hwnd, keep) == want, RTL_WAIT_S):
            log.info("direction: %s made it %s", way, want)
            return want, ""
        side = body_side(ui, hwnd, keep)
        log.info("direction: after %s the body reads %s", way, side or "unknown")
        if not side:
            return "unchecked", ""  # set, and no line tells: another way would change nothing that can be seen
    return other, "not_taken"


def rtl_summary(state: str, reason: str, service: str, rtl: bool = True) -> str:
    """What the model reads about the body's direction. Never "done" unless the screen showed it."""
    global _RTL_TIP_GIVEN
    way = "right to left" if rtl else "left to right"
    if state == ("rtl" if rtl else "ltr"):
        return f"The body is {way}: checked on the screen. "
    if state == "unchecked":
        return (f"Voxling set the body {way} but could not check the result on the screen. "
                f"Tell the user exactly that: you set it {way} but couldn't check it. Never say it is done. ")
    tip = ""
    if reason == "no_rtl_button" and service == GMAIL and not _RTL_TIP_GIVEN:
        _RTL_TIP_GIVEN = True
        tip = f"Tell the user once: {GMAIL_RTL_TIP}. "
    why = {"no_rtl_button": f"neither {way} text nor the browser's own direction keys changed it, and the email shows "
                            f"no {way} button", "no_body": "the email's body was not found",
           "empty": "the body has no text yet",
           "not_taken": f"neither {way} text, nor the browser's own direction keys, nor the email's own button changed "
                        "it"}.get(reason, "it did not change")
    return (f"The body is NOT {way} yet ({why}). Do not say it is. {tip}Never try it with act: pasting or "
            "typing into the body adds a second copy of the text. Tell the user. ")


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


def _translated_said(outcome: dict[str, Any], language: str) -> str:
    left = int(outcome.get("left") or 0)
    said = (f"Voxling translated the body to {language} itself, line by line: headings, lists, links and the signature "
            "stay as they were. ")
    return said + (f"{left} line{'s' if left != 1 else ''} could not be translated and stayed as before: tell the "
                   "user. " if left else "")


def _layout_said(outcome: dict[str, Any], want: list[Block]) -> str:
    """The text is there, once, but the page shows another layout than the one written."""
    now = outcome.get("shown")
    if _proven(outcome, want):
        return ("Every word of the new text is in the body, once and in order, and so is every heading and list point (read back "
                "from the page). Only the empty lines or line breaks may look different: do not write the body again. ")
    return (f"Every word of the new text is in the body, once, but its layout came out differently: Voxling wrote "
            f"{markup.said(want)}, and the email shows {markup.said(now.lines if now else [])}. Tell the user exactly "
            "that in one sentence; do not write the body again. ")


def _body_put_said(outcome: dict[str, Any]) -> str:
    now = outcome.get("shown")
    kept = "; what stood under it (the signature) is as it was" if outcome.get("kept") else ""
    if outcome.get("how") == "same":
        return "The body already held exactly that text. "
    seen = f": {markup.said(now.lines)}" if now is not None and now.exact else ""
    return (f"The body now holds exactly the new text, once, and nothing else{kept} (read back from the page{seen}). ")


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
    """What the open email shows: recipients, subject, the whole body with its headings and lists as light Markdown
    (cut at ``BODY_READ_MAX``), the files it shows as attached and the body's direction. Read through UI Automation;
    nothing is changed."""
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
        text = shown(ui, hwnd).body().strip("\n")
        out["body"] = text[:BODY_READ_MAX]
        if len(text) > BODY_READ_MAX:
            out["body_truncated"] = True
        if text.strip():
            out["direction"] = body_side(ui, hwnd) or "unknown"
    else:
        out["body"] = ""
        out["body_found"] = False if not bodies else "several"
    out["attachments"] = _chips(elements)
    return out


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


# "Translate" in the languages Voxling speaks (after ``_plain_words``).
_TRANSLATE_ASKED = re.compile(r"\btranslat|\btraduc|\btraduz|\btradui|\bvertaal|\bvertal|ترجم")
_RTL_LANGUAGES = frozenset({"ar", "fa", "ur", "he"})


def _translation_asked(request: str) -> str:
    """The right-to-left language the user asked for a translation into, by name ("" for none): "translate this
    email to Arabic and make it right to left"."""
    from voxling.brain.live.prompt import LANGUAGE_NAMES, languages_in

    text = "".join(c for c in str(request or "").casefold() if not "\u064b" <= c <= "\u0652")  # without vowel marks
    if not _TRANSLATE_ASKED.search(text):
        return ""
    return next((LANGUAGE_NAMES[c] for c in languages_in(text) if c in _RTL_LANGUAGES and c in LANGUAGE_NAMES), "")


# Said when only the direction changed on a body with no right-to-left text in it.
NOT_RTL_TEXT = ("Only the direction changed: the words are the same as before, and they are not in Arabic or another "
                "right-to-left language. If the user asked for a translation too, it is NOT done: call web.mail_draft "
                "again with edit true and translate_to. ")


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
    _fits(args)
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
        language = " ".join(str(args.get("translate_to") or "").split())
        new_body = None if args.get("body") is None else str(args["body"])
        only_turned = False
        if want and new_body is None and not language:
            from voxling.win.input import rtl_text

            words = " ".join(line.text for line in shown(ui, hwnd).lines)
            if words.strip() and not rtl_text(words):
                # "Translate this email to Arabic and make it right to left", passed on without the translation
                # (22 Dec 2026, in a replay: an English body was turned, and called done).
                language = _translation_asked(getattr(ctx, "request", ""))
                only_turned = not language
                if language:
                    log.info("web.mail_draft: the translation missing from the call came from the user's words")
        outcome: dict[str, Any] = {}
        if new_body is not None:
            fields.append(("body", BODY_NAMES, new_body))
            outcome = replace_body(ui, hwnd, new_body, bool(want))
            lines = markup.parse(new_body)
        elif language:
            fields.append(("body", BODY_NAMES, language))
            outcome = translate_body(ui, hwnd, ctx, language)
            lines = outcome.get("lines") or []
            want = bool(outcome.get("rtl")) if outcome.get("rtl") is not None else want
        layout = outcome.get("state") == "layout"
        if outcome.get("state") in ("ok", "layout"):
            done.append("body")
            body_note = _layout_said(outcome, lines) if layout else _body_put_said(outcome)
            if new_body is None:
                body_note = _translated_said(outcome, language) + body_note
                if outcome["subject"] and subject is None:
                    state = _set_field(ui, hwnd, SUBJECT_NAMES, outcome["subject"], "subject")
                    (done if state == "ok" else unchecked if state == "unchecked" else failed).append("subject")
        elif outcome:
            failed.append("body")
            body_note = _body_said(outcome)
        summary = f"Changed the email already open in {name}; no new email was opened. "
        if done:
            summary += f"Changed and checked: {', '.join(done)}. "
        if unchecked:
            summary += f"Changed, but the page could not be read back: {', '.join(unchecked)}. "
        if failed:
            summary += f"NOT changed: {', '.join(failed)}. "
        summary += body_note + (NOT_RTL_TEXT if only_turned else "")
        data: dict[str, Any] = {"service": name, "edit": True, "changed": done, "unchecked": unchecked,
                                "not_changed": failed}
        if outcome.get("how"):
            data["body_how"] = outcome["how"]
        verified: bool | None = bool(done) and not unchecked and not failed
        if layout and not _proven(outcome, lines) or outcome.get("left"):  # the direction is read by itself, below
            verified = None if verified else verified
        # Left to right only when that is what was asked, or what the language of a translation runs.
        turn = "body" not in failed and bool(want or (want is False and (outcome.get("rtl") is False
                                                                        or not (fields or files))))
        if turn:
            pasted = outcome.get("state") in ("ok", "layout") and outcome.get("how") == "paste"
            state, reason = set_direction(ui, hwnd, kind, rtl=bool(want), pasted=pasted, keep=outcome.get("kept") or ())
            asked = "rtl" if want else "ltr"
            data["direction"] = state
            if reason:
                data["direction_reason"] = reason
            summary += rtl_summary(state, reason, kind, bool(want))
            if state != asked:
                verified = None if state == "unchecked" else False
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
            elif not fields and not turn:
                verified = True
        data["email"] = read_compose(ui, hwnd, kind)
        summary += "Not sent: the draft stays for the user. data.email is what the email shows now."
    ok = not failed and attached_ok
    if not fields and not files and not turn:
        ok, summary = False, "Nothing to change: give the new body, translate_to, subject, recipients, files or rtl."
    result = SkillResult(ok, summary, data, None if ok else marked(EDIT_NOT_TAKEN), verified=verified,
                         seen="the open email shows the change" if verified else "")
    return result


# --------------------------------------------------------------------------- web.mail_draft


def _no_path(value: str, field: str) -> None:
    if looks_like_path(value):
        log.info("refused a file path in the %s of a web email", field)
        raise MailRefused("path_in_field", PATH_IN_MAIL_FIELD)


def _plain_body(args: dict[str, Any]) -> str:
    """The body when it may go into the email's address: lines of plain text that run left to right. "" for one with
    headings, lists, bold or links, or an Arabic one: those are pasted, with their layout."""
    body = str(args.get("body") or "").replace("\r\n", "\n")
    return "" if _rtl_wanted(args) or markup.structured(markup.parse(body)) else body


def compose_plan(service: str, args: dict[str, Any]) -> tuple[str, list[str]]:
    """``(address, later)``: the address that opens the new email with what fits in it, and the fields to fill in on
    the page after that. An address holds ``URL_MAX`` characters, and an Arabic letter takes six of them, so a body
    goes in only when it is short and plain."""
    for key in ("to", "cc", "bcc"):
        value = args.get(key)
        for item in value if isinstance(value, list) else [value]:
            _no_path(str(item or ""), key)
    subject = str(args.get("subject") or "")
    _no_path(subject, "subject")
    if any(c in subject for c in "\r\n"):
        raise MailRefused("subject_lines", N_("The subject cannot have line breaks."))
    _fits(args)
    values = {"to": ",".join(_addresses(args.get("to"), "to")), "cc": ",".join(_addresses(args.get("cc"), "cc")),
              "bcc": ",".join(_addresses(args.get("bcc"), "bcc")), "subject": subject, "body": _plain_body(args)}
    later = ["body"] if str(args.get("body") or "").strip() and not values["body"].strip() else []
    names = {"subject": "su"} if service == GMAIL else {}
    fixed = [("view", "cm"), ("fs", "1")] if service == GMAIL else []
    for drop in ("", "body", "subject", "bcc", "cc", "to"):
        if drop and values[drop]:
            values[drop] = ""
            later.append(drop)
        query = urlencode(fixed + [(names.get(k, k), v) for k, v in values.items() if v], quote_via=quote, safe="@,")
        url = SERVICES[service][1] + ("?" + query if query or service != GMAIL else "")
        if len(url) <= URL_MAX:
            break
    return url, later


def compose_url(service: str, args: dict[str, Any]) -> str:
    return compose_plan(service, args)[0]


def _fits(args: dict[str, Any]) -> None:
    if len(str(args.get("body") or "")) > BODY_MAX:
        raise MailRefused("too_long", TOO_LONG)


def _fill_later(ui: Any, hwnd: int, args: dict[str, Any], later: list[str]) -> tuple[str, dict[str, Any], list[str]]:
    """Fill in what did not fit in the address. Returns (what the model reads, the body's outcome, the fields that
    did not take their text)."""
    note, outcome, missing = "", {}, []
    for key, names in (("to", RECIPIENT_NAMES["to"]), ("cc", RECIPIENT_NAMES["cc"]), ("bcc", RECIPIENT_NAMES["bcc"]),
                       ("subject", SUBJECT_NAMES)):
        if key in later:
            text = str(args["subject"]) if key == "subject" else ", ".join(_addresses(args.get(key), key))
            if _set_field(ui, hwnd, names, text, key) != "ok":
                missing.append(key)
    if "body" in later:
        text = str(args["body"])
        outcome = write_new_body(ui, hwnd, text, bool(_rtl_wanted(args)))
        if outcome["state"] == "layout":
            note = _layout_said(outcome, markup.parse(text))
        elif outcome["state"] != "ok":
            missing.append("body")
            note = _body_said(outcome)
    return note, outcome, missing


def _mail_draft(args: dict[str, Any], ctx: SkillContext, mouse: Mouse | None = None) -> SkillResult:
    from voxling.core import private

    if args.pop("edit", False) or args.get("translate_to"):  # only an email that is open can be translated
        args.pop("on_the_web", None)
        return _mail_edit(args, ctx, mouse)
    saved = _saved_first(args)
    args.pop("on_the_web", None)
    want_rtl = _rtl_wanted(args)
    service = str(args.get("service") or GMAIL)
    if service not in SERVICES:
        raise MailRefused("unknown_service", N_("Voxling writes web emails in Gmail or Outlook on the web."))
    url, later = compose_plan(service, args)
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
    opened = saved + f"Opened a new {name} email{where}. "
    app = choice.browser.key if choice.browser is not None else browsers.default_key()
    waits = bool(files or later or want_rtl)  # there is more to do on the page than to read it
    with MAIL_UI() as ui:
        # The new email is read back at the end: a browser that took the address is not yet an email on the screen
        # (20 Dec: the call came back in 0.03 s, and nothing said what the email held).
        found = _wait(lambda: _compose_window(ui, service, app), COMPOSE_WAIT_S if waits else DRAFT_SEEN_S)
        if not found:
            if not files:
                return _not_seen(opened, data, later, want_rtl)
            exc = AttachFailed("compose_not_ready", COMPOSE_NOT_READY)
            result = _not_attached(name, files[0], exc, [], files[1:], opened)
            result.summary += (" Once the email shows in the browser (the user may need to sign in), call "
                               + ("web.mail_draft with edit true, the complete body and the files"
                                  if "body" in later else "web.mail_attach with the files")
                               + ", never a new web.mail_draft.")
            result.data = {**data, **result.data}
            return result
        hwnd, kind = found
        said, outcome, missing = "", {}, []
        if later or want_rtl:
            settle(ui, hwnd)
        if later:
            said, outcome, missing = _fill_later(ui, hwnd, args, later)
        if want_rtl and "body" not in missing:
            pasted = outcome.get("how") == "paste"
            state, reason = set_direction(ui, hwnd, kind, pasted=pasted, keep=outcome.get("kept") or ())
            data["direction"] = state
            if reason:
                data["direction_reason"] = reason
            said += rtl_summary(state, reason, kind)
        result = _attach_all(ui, hwnd, kind, files, "", mouse=mouse, app=app) if files else SkillResult(True, "", {})
        shows, body = read_compose(ui, hwnd, kind), shown(ui, hwnd)
        if _draft_misses(args, shows, body):  # the page may still be filling it in
            _wait(lambda: not _draft_misses(args, read_compose(ui, hwnd, kind), shown(ui, hwnd)), SETTLE_S)
            shows, body = read_compose(ui, hwnd, kind), shown(ui, hwnd)
    missing = list(dict.fromkeys([*_draft_misses(args, shows, body), *missing]))
    result.data = {**data, **result.data, "email": shows}
    if not result.ok:
        result.data["draft_open"] = True
    if outcome.get("how"):
        result.data["body_how"] = outcome["how"]
    result.summary = opened + (result.summary + " " if result.summary else "") + _draft_said(args, body, missing) + said
    if "not sent" not in result.summary.casefold():
        result.summary += "Not sent: the draft stays for the user."
    result.summary = result.summary.strip()
    if result.ok:
        # Never "failed": the email is open, and a retry would open a second one. The model hears what is missing.
        whole = not missing and data.get("direction", "rtl") == "rtl" and (
            outcome.get("state") != "layout" or _proven(outcome, markup.parse(str(args.get("body") or ""))))
        result.verified = result.verified is not False if whole else None
        if whole:
            result.seen = "; ".join(x for x in (result.seen, "the new email shows in the browser with its fields "
                                                             "filled in, read back") if x)
        else:
            result.seen = ""
    return result


DRAFT_SEEN_S = 15.0  # a new email showing in the browser, to read it back


def _not_seen(opened: str, data: dict[str, Any], later: list[str], want_rtl: bool | None) -> SkillResult:
    """The browser took the address, but no new email showed in it."""
    missing = [k for k in ("to", "cc", "bcc", "subject", "body") if k in later]
    then = (f"The {' and '.join(missing)} {'is' if len(missing) == 1 else 'are'} not in it yet: once the user sees the "
            "email, call web.mail_draft with edit true and the complete text of each, never a new email. " if missing
            else "Call web.mail_read to look again. ")
    if want_rtl and not missing:
        then += "It is not right to left yet either: call web.mail_draft with edit true and rtl true then. "
    return SkillResult(True, opened + "Voxling could not see the new email in the browser yet (it may still be loading, "
                       "or ask the user to sign in), so what it holds is not checked: do not say it is ready. " + then
                       + "Not sent: the draft stays for the user.",
                       {**data, "seen": False, **({"direction": "ltr", "direction_reason": "compose_not_ready"}
                                                  if want_rtl else {})}, verified=None)


def _draft_said(args: dict[str, Any], body: Shown, missing: list[str]) -> str:
    if missing:
        return (f"The email in the browser does not show the {' and '.join(missing)} as asked (data.email is what it "
                "shows). Tell the user; to fix it call web.mail_draft with edit true and the complete text, never a new "
                "email. ")
    if not str(args.get("body") or "").strip():
        return "Its fields show as asked (read back). Its body is empty. "
    seen = f": the body has {markup.said(body.lines)}" if body.exact else ""
    return f"It shows in the browser as asked (read back{seen}). "


def _draft_misses(args: dict[str, Any], shows: dict[str, Any], body: Shown) -> list[str]:
    """The fields a new email does not show as asked. Its body may hold more (Gmail adds the user's signature)."""
    text, subject = str(args.get("body") or ""), str(args.get("subject") or "")
    misses = []
    if text.strip() and written_body(text, False).judge(body, Shown([], body.exact)) not in ("ok", "leftover", "layout"):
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
               "fields; in the body # marks a heading and - or 1. a list point. To change the body call web.mail_draft "
               "with edit true and the COMPLETE new body, in the same form: it replaces the body. To translate it: "
               "translate_to instead of body. Never paste or type into the body with act.")
    return SkillResult(True, summary, shows, verified=True, seen="the open email's fields, read from the page")


# --------------------------------------------------------------------------- registration


def _run(name: str, fn: Callable[..., SkillResult]):
    async def do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
        mouse = _mouse_asker(ctx, asyncio.get_running_loop())
        _LOOP.set(asyncio.get_running_loop())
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
    if args.get("translate_to") or "rtl" in args and not any(args.get(k) for k in (
            "to", "cc", "bcc", "subject", "body", "attachments")):
        args["edit"] = True  # it is the email that is open: a new one would be empty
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


# Of an email that is open: Voxling finds its window by itself, so this needs no room in the catalogue.
_OPEN_IN = {**BROWSER_PARAMS["browser"], "x-unlisted": True}

_DRAFT = FunctionSkill(
    "web.mail_draft",
    # The job worker (``job_worker.worker_specs``) can only give the fields it is shown, so what changes an open email
    # is listed; short first sentences pay for it (``CATALOGUE_BUDGET``).
    "Write or edit a web email. Opens a new Gmail or Outlook-on-the-web email in the user's browser with to, cc, bcc, "
    "subject and body filled in and files attached (full paths). edit=true changes the email that is open instead (never "
    "a second one): its text, files, language (translate_to) or direction (rtl). Never sends it.",
    {"type": "object", "properties": {
        "service": {"type": "string", "enum": [GMAIL, OUTLOOK], "default": GMAIL},
        "to": _ADDRESS_LIST, "cc": _ADDRESS_LIST, "bcc": _ADDRESS_LIST,
        "subject": {"type": "string", "maxLength": 300},
        "body": {"type": "string",
                 "description": "The whole text, as long as it needs to be. Light Markdown makes the layout: ## for a "
                                "heading, - or 1. for list points, **bold**, [words](https://...) for a link, an empty "
                                "line between paragraphs."},
        "attachments": _FILES,
        "edit": {"type": "boolean",
                 "description": "true: change the email that is open (only the fields given), never a new one. Use it "
                                "for every change to a draft."},
        "rtl": {"type": "boolean",
                "description": "With edit, and no body: true makes the body right to left and checks it (an Arabic body "
                               "is by default); false: left to right."},
        "translate_to": {"type": "string", "maxLength": 40,
                         "description": "With edit, and no body: translate the open email, whoever wrote it, into this "
                                        "language; its layout, links and signature stay."},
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
    "Attach files. They go (full paths) to the new email open in Gmail or Outlook on the web, through its attach "
    "button and the Windows file window, and confirm the attachment shows. Never sends it.",
    {"type": "object", "properties": {
        "attachments": {**_FILES, "minItems": 1},
        "service": {"type": "string", "enum": [GMAIL, OUTLOOK],
                    "description": "Default: whichever the browser window shows."},
        "browser": _OPEN_IN,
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
    "Read the open web email. It gives the new email open in Gmail or Outlook on the web: to, subject, the "
    "whole body and the files shown as attached. Changes nothing.",
    {"type": "object", "properties": {
        "service": {"type": "string", "enum": [GMAIL, OUTLOOK],
                    "description": "Default: whichever the browser window shows."},
        "browser": _OPEN_IN,
    }, "additionalProperties": False},
    _run("web.mail_read", _mail_read),
    describe_fn=lambda a: "Read the email open in the browser.",
    read_only=True,
)
_READ.normalize = _normalize  # type: ignore[attr-defined]
register(_READ)
