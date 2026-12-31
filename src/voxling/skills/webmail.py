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
import hashlib
import logging
import re
import sys
import time
from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator
from urllib.parse import quote, urlencode

from voxling.core import access, mail_html, mail_markup as markup
from voxling.core.mail_markup import Block
from voxling.core.safety import PATH_IN_MAIL_FIELD, looks_like_path
from voxling.core.text import N_, fmt, join, marked

from . import app_rules, browsers, mail_subject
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
PREVIOUS = "previous"  # translate_to: the text the draft held before the last change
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
# Gmail's attach button. Its own action (Invoke) opened nothing in any run on the real Gmail (19, 24 and 25 Dec 2026),
# and a press that works opens the file window in about half a second. So the click sent to the window comes first
# (no real input; it goes to the control as read a moment ago). On a page that may still be loading, the presses before
# the mouse stay 12 s apart in all, with the sent click once more after 9 s (scripts that come late).
GMAIL_PRESSES = (("post_click", 2.0), ("invoke", 4.0), ("invoke_again", 3.0), ("post_click_again", 3.0),
                 ("mouse_click", 6.0))
# The email's body was written and read back in this call, so its scripts run: a press that opens nothing now is not one
# that came too early. 25 Dec 2026: 12 s went by like that before the mouse opened the file window in 0.5 s.
GMAIL_PRESSES_READY = (("post_click", 2.0), ("invoke", 1.5), ("mouse_click", 6.0), ("post_click_again", 3.0))
CUT_OFF_PX = 12  # a button that shows less than this is cut off by the page's edge (25 Dec: 25x7 of 25x26)
SCROLL_WAIT_S = 0.3  # the page moving a control into view
BODY_WAIT_S = 10.0  # the new email's body showing (Gmail's attach button shows before it)
DIALOG_CLOSE_S = 8.0  # the file dialog closing after Open
DIALOG_STEP_S = 0.15  # between looks for the file dialog (a look at the windows, not at the page)
GONE_WAIT_S = 3.0  # the file window showing when the page has stopped showing its attach button
CHIP_WAIT_S = 30.0  # the attachment chip appearing (the upload starts)
CHIPS_FIRST_S = 10.0  # the first chip of several files given together (each is tried by itself after that)
CHIPS_STILL_S = 3.0  # no further chip for this long: the page took no more of the names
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


def _post_ctrl_insert_windows(hwnd: int) -> bool:
    """Ctrl+Insert posted to the browser window: the other key for "copy" (a page may take Ctrl+C for itself)."""
    vk = 0x2D  # VK_INSERT
    return _post_keys_windows(hwnd, [
        (WM_KEYDOWN, VK_CONTROL, _key_lparam(VK_CONTROL, False)), (WM_KEYDOWN, vk, _key_lparam(vk, False, extended=True)),
        (WM_KEYUP, vk, _key_lparam(vk, True, extended=True)), (WM_KEYUP, VK_CONTROL, _key_lparam(VK_CONTROL, True))],
        (VK_CONTROL, VK_LCONTROL))


def _front_kind_windows() -> str:
    """``class/program`` of the window in front, for a log line: no title."""
    if sys.platform != "win32":
        return ""
    u = _user32()
    u.GetForegroundWindow.restype = ctypes.c_void_p
    hwnd = u.GetForegroundWindow()
    return (_window_kinds_windows([int(hwnd)]) or ["?"])[0] if hwnd else "none"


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
        return [w for w in access.usable(browsers.WINDOWS()) if str(getattr(w, "app", "")).lower() in browsers.WINDOW_APPS]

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

    def clipboard_seq(self) -> int:
        from voxling.win.input import _clipboard_seq

        return _clipboard_seq()

    def clipboard_free(self) -> bool:
        from voxling.win.input import clipboard_free

        return clipboard_free()

    def clipboard_facts(self) -> dict:
        from voxling.win.input import clipboard_facts

        return clipboard_facts()

    def post_ctrl_insert(self, hwnd: int) -> bool:
        return _post_ctrl_insert_windows(hwnd)

    def front_kind(self) -> str:
        return _front_kind_windows()

    def body_read(self, element: Any, rich: bool = False) -> Any | None:
        from voxling.win import uia_text

        return uia_text.read(self._uia, element, rich)


# Tests replace these; they are looked up at call time.
MAIL_UI: Callable[[], Any] = MailUI
SLEEP: Callable[[float], None] = time.sleep
CLOCK: Callable[[], float] = time.monotonic
PAGE_KEPT_S = 0.2  # a read of every control of the page counts this long, while nothing was done to the page
# The screen calls that change the page, or may: what was read of it before them no longer counts.
_PAGE_CHANGERS = frozenset({"act", "post_click", "mouse_click", "post_ctrl_key", "post_ctrl_insert", "post_clear",
                            "post_direction", "select_text", "caret_start", "fill_file_name", "press_open",
                            "cancel_dialog"})


class _Page:
    """The screen calls of one skill call, with the last read of the whole page kept for a moment.

    Reading every control of a mail page took 0.6 to 0.75 s in the real Gmail (24 Dec 2026), and one change of an
    open email asked for it nine to thirteen times, mostly several times in a row with nothing done in between (find
    the email, count its bodies, find the body, find it again to paste into). A read is used again while it is
    younger than ``PAGE_KEPT_S`` and nothing was done to the page since: no key, press, selection or file window.
    A wait for the page to change by itself still reads it anew each time: every such wait sleeps longer than that
    between two looks."""

    def __init__(self, ui: Any) -> None:
        self._ui = ui
        self._kept: tuple[int, float, list[Any]] | None = None

    def elements(self, hwnd: int) -> list[Any]:
        kept = self._kept
        if kept is not None and kept[0] == int(hwnd) and 0 <= CLOCK() - kept[1] < PAGE_KEPT_S:
            return list(kept[2])
        got = list(self._ui.elements(hwnd))
        self._kept = (int(hwnd), CLOCK(), got)  # from when the read was done: the next one may come right after
        return list(got)

    def __getattr__(self, name: str) -> Any:
        got = getattr(self._ui, name)
        if name not in _PAGE_CHANGERS:
            return got

        def changing(*args: Any, **kwargs: Any) -> Any:
            self._kept = None
            try:
                return got(*args, **kwargs)
            finally:
                self._kept = None

        return changing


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


def _chip_key(filename: str) -> str:
    """What a control must hold to count as naming the file, beside its whole name: the first 24 characters of its
    name without the ending (a page may shorten a long name), or the whole name when that is very short."""
    stem = Path(filename).stem.casefold()
    return stem[:24] if len(stem) >= 4 else filename.casefold()


def told_apart(files: list[Path]) -> tuple[list[Path], list[Path]]:
    """``(together, alone)``: the files whose chips can be told from one another's, and the rest. A file whose
    ``_chip_key`` is also in another file's name (two names alike in their first 24 characters, the same name from
    two folders, "plan.pdf" beside "trip plan.pdf") would count as shown when only the other one arrived. Such a
    file is attached by itself, where a rise of its own count shows it (24 Dec 2026: with one file window for all,
    one chip counted for both, and both were called attached)."""
    names = [p.name.casefold() for p in files]
    alone = {i for i, p in enumerate(files) if any(i != j and _chip_key(p.name) in other for j, other in enumerate(names))}
    return [p for i, p in enumerate(files) if i not in alone], [p for i, p in enumerate(files) if i in alone]


def chip_count(elements: Iterable[Any], filename: str, whole_name: bool = False) -> int:
    """Controls that name the file (the attachment chip, its link, its remove button), outside text boxes:
    the body may mention the file by name, so only a rise in this count shows an attachment. ``whole_name``: only
    those that hold the whole name, ending included (for files whose names are alike at their start)."""
    whole = filename.casefold()
    stem = _chip_key(filename)
    count = 0
    for e in elements:
        if getattr(e, "role", "") in ("field", "document", "combobox"):
            continue
        text = _name(e)
        if text and (whole in text or (stem in text and not whole_name)):
            count += 1
    return count


def by_whole_name(elements: Iterable[Any], shown: Path, rest: list[Path]) -> list[Path]:
    """Those of ``rest`` (files with names alike at their start) that may go in through one file window after all,
    each proven by a chip that holds its whole name. Only when the page was seen to do that: ``shown`` was attached
    by itself a moment ago and a control now holds its whole name. A name longer than that one may be cut (by the page,
    or by the reader, which keeps 80 characters of a control's name), and a name that is inside another of these
    names cannot be told from it: those stay out, and go in one at a time."""
    if chip_count(elements, shown.name, True) < 1:
        return []
    names = [p.name.casefold() for p in rest]
    return [p for i, p in enumerate(rest) if len(p.name) <= len(shown.name)
            and not any(i != j and names[i] in other for j, other in enumerate(names))]


class GivenUp(Exception):
    """The job this call was part of is over (its time was up, or it was cancelled) while the call's own thread was
    still at work. The thread ends before its next change of the page: nothing is typed, pasted or attached in the
    user's browser after the job was called over."""


# Set by ``_run`` when the call is given up; the skill's thread looks at it where a change of the page would start.
_GIVEN_UP: ContextVar[Any] = ContextVar("voxling_webmail_given_up", default=None)


def _over() -> bool:
    flag = _GIVEN_UP.get()
    return bool(flag is not None and flag.is_set())


def _go_on(before: str) -> None:
    """Raise ``GivenUp`` when the call was given up. Called only where the page is whole: before a paste, a press or
    a key that starts a change, never between the steps of one (a body that was cleared still gets its text)."""
    if _over():
        log.info("the call was given up: its thread stops before %s", before)
        raise GivenUp(before)


def _wait(test: Callable[[], Any], seconds: float, step: float = 0.0, *, leave: str = "") -> Any:
    """``leave``: this wait may be left when the call is given up (it says what it waits for); a wait in the middle of
    a change (for a cleared body, for a paste to show) is not."""
    end = CLOCK() + seconds
    while True:
        got = test()
        if got:
            return got
        if CLOCK() >= end:
            return got
        if leave:
            _go_on(leave)
        SLEEP(step or STEP_S)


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


def settle(ui: Any, hwnd: int, seconds: float = SETTLE_S, step: float = SETTLE_STEP_S) -> list[Any]:
    """Wait (at most ``seconds``) until the compose page stops changing: two reads in a row with the same
    controls. Gmail shows its toolbar before its scripts are ready, and a press before then opens nothing.
    Returns the controls as read last (a read of the real Gmail took 0.6 to 0.75 s on 24 Dec 2026: the caller need
    not read them again)."""
    def shape(elements: list[Any]) -> tuple:
        return tuple((getattr(e, "role", ""), _name(e)) for e in elements)

    elements = list(ui.elements(hwnd))
    last = shape(elements)
    end = CLOCK() + seconds
    while CLOCK() < end:
        _go_on("the page stood still")
        SLEEP(step)
        elements = list(ui.elements(hwnd))
        now = shape(elements)
        if now == last:
            return elements
        last = now
    log.info("the compose page was still changing after %.0f s", seconds)
    return elements


Mouse = Callable[[], str]  # asks for the user's mouse approval when needed: "" = yes, else a reason code

# (browser, service, what was pressed) -> the press that opened the file window there after Invoke did not, in this
# run of Voxling. The next time, that press comes first: on the 19 Dec PC, Invoke and the posted click opened nothing
# on Gmail in Brave and only the real click did, about 16 s of waiting each time.
_PRESS_WORKED: dict[tuple[str, str, str], str] = {}
# A posted click that opened it is remembered between runs too (24 Dec 2026: Invoke twice, 10 s, before the posted click
# opened it, again in every new run). It uses no real input, so trying it first is safe; the real mouse is remembered
# only until Voxling closes, and still asks first.
_PRESSES_FILE = "mail_presses.json"
_presses_loaded = False


def _presses_path() -> Path:
    from voxling.core.config import data_dir

    return data_dir() / _PRESSES_FILE


def _load_presses() -> None:
    global _presses_loaded
    if _presses_loaded:
        return
    _presses_loaded = True
    try:
        import json

        for name, how in json.loads(_presses_path().read_text(encoding="utf-8")).items():
            parts = tuple(str(name).split("|"))
            if len(parts) == 3 and how == "post_click" and all(_safe_word(x, 40) == x for x in parts[:2]):
                _PRESS_WORKED.setdefault(parts, how)  # type: ignore[arg-type]
    except (OSError, ValueError, AttributeError):
        pass  # none kept yet, or not readable: Invoke first, as in a first run


def _save_presses() -> None:
    try:
        import json

        kept = {"|".join(key): how for key, how in _PRESS_WORKED.items() if how == "post_click"}
        _presses_path().write_text(json.dumps(kept, indent=1), encoding="utf-8")
    except OSError:
        log.debug("could not keep which press opened the file window", exc_info=True)


def forget_presses() -> None:
    """Forget which presses worked, also the ones kept between runs (tests)."""
    global _presses_loaded
    _PRESS_WORKED.clear()
    _presses_loaded = True
    try:
        _presses_path().unlink(missing_ok=True)
    except OSError:
        pass


def _presses(service: str, control: Any, ready: bool) -> list[tuple[str, float]]:
    """The presses to try, each with how long the file window is waited for after it."""
    if service == GMAIL and _clickable(control):
        return list(GMAIL_PRESSES_READY if ready else GMAIL_PRESSES)
    return [(how, PRESS_WAITS[how]) for how in PRESSES]


def _in_place(ui: Any, control: Any, refind: Callable[[], Any] | None) -> Any | None:
    """The control where it is right now, for a click sent to its place: read again, brought into view when most of it
    is cut off, and still where it was read. None: it is not sure where it is, and nothing is clicked (the button
    beside it may be Send)."""
    if refind is not None:
        control = refind()
        if control is not None and _clickable(control) and min(control.screen_rect[2:4]) < CUT_OFF_PX:
            size = tuple(int(x) for x in control.screen_rect[2:4])
            ui.act(control, "scroll")
            SLEEP(SCROLL_WAIT_S)
            control = refind()
            now = tuple(int(x) for x in control.screen_rect[2:4]) if control is not None else ()
            log.info("attach: only %dx%d of the button showed; after bringing it into view: %s", *size,
                     "%dx%d" % now if now else "gone")
    if control is None or not _clickable(control) or not ui.is_current(control):
        return None
    return control


def press(ui: Any, hwnd: int, control: Any, opened: Callable[[], Any], what: str,
          refind: Callable[[], Any] | None = None, mouse: Mouse | None = None,
          where: tuple[str, str] | None = None, ready: bool = False) -> Any:
    """Press ``control`` (the attach button, or Outlook's "Browse this computer") until ``opened()`` returns
    something, in the order of ``_presses``: its own action (Invoke), a click sent to the window, one real click
    (``mouse`` asks first). The press that opened it before in this browser and service (``where``) comes first.
    ``ready``: the page's scripts are known to run, so a press that opens nothing is not waited for as long. Returns
    what ``opened`` returned; raises ``AttachFailed`` (no_dialog, mouse_off, mouse_declined, mouse_unsafe)."""
    before = ui.top_windows()
    tried: list[str] = []
    key = (where[0], where[1], what) if where else None
    _load_presses()
    order = _presses(where[1] if where else "", control, ready)
    first = _PRESS_WORKED.get(key) if key else None
    if first and order[0][0] != first and any(how == first for how, _s in order):
        order.sort(key=lambda step: step[0] != first)  # stable: the others keep their order
        log.info("attach: %s first on the %s (it opened it here before)", first, what)
    refused: AttachFailed | None = None  # why the real click was not made: said when nothing else opened it either
    for i, (how, wait) in enumerate(order):
        kind = how.removesuffix("_again")
        if i:
            found = opened()  # a late answer to the last press
            if found:
                return found
            fresh = refind() if refind is not None else control
            if fresh is None:
                # The page shows no such control for a moment while a file window opens over it: the last press was
                # answered late (a page that keeps a press until its scripts are ready). Wait for it; never give up
                # on a window that is just coming.
                found = _wait(opened, GONE_WAIT_S, DIALOG_STEP_S)
                if found:
                    log.info("attach: the %s was not there before %s: what an earlier press opened came late", what, how)
                    return found
                fresh = refind() if refind is not None else None
                if fresh is None:
                    log.info("attach: the %s is gone before %s", what, how)
                    break
            control = fresh
        _go_on(f"pressing the {what}")
        if kind == "invoke":
            got = ui.act(control, "invoke")
            done = bool(getattr(got, "ok", False) or getattr(got, "sent", False))  # raised, but it may still open
            if not done and not tried and not _clickable(control):
                raise AttachFailed("attach_button_failed", ATTACH_BUTTON_FAILED)
        elif not _clickable(control):
            log.info("attach: the %s has no place on the screen to click", what)
            continue
        elif kind == "post_click":
            there = _in_place(ui, control, refind)
            if there is None:
                log.info("attach: %s not done: the %s is not where it was read", how, what)
                continue
            control = there
            done = bool(ui.post_click(hwnd, control))
        else:
            if mouse is None:
                continue
            refusal = mouse()
            if refusal:
                log.info("attach: %s: %s", how, refusal)
                refused = AttachFailed(refusal, {"mouse_off": MOUSE_OFF, "mouse_declined": MOUSE_DECLINED}.get(
                    refusal, MOUSE_DECLINED))
                continue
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
                refused = AttachFailed("mouse_unsafe", MOUSE_UNSAFE)
                continue
            done = True
        tried.append(how)
        at = CLOCK()
        found = _wait(opened, wait, DIALOG_STEP_S) if done else opened()
        log.info("attach: %s on the %s %s (%.1f s)%s", how, what,
                 "opened it" if found else ("was done, nothing opened" if done else "was not taken"), CLOCK() - at,
                 "" if found or kind != "post_click" else f"; in front {_front(ui)}")
        if found:
            if key is not None:
                was = _PRESS_WORKED.get(key)
                if kind != "invoke" or _presses(where[1], control, ready)[0][0] != "invoke":
                    _PRESS_WORKED[key] = kind
                else:
                    _PRESS_WORKED.pop(key, None)
                if "post_click" in (was, _PRESS_WORKED.get(key)) and was != _PRESS_WORKED.get(key):
                    _save_presses()
            return found
    found = opened()  # the last press, answered late
    if found:
        return found
    log.info("attach: nothing opened after %s", ", ".join(tried) or "no press")
    _log_windows(ui, before)
    raise refused or AttachFailed("no_dialog", NO_DIALOG)


def _front(ui: Any) -> str:
    """The window in front, for the log: its class and program, never its title."""
    try:
        return str(ui.front_kind()) or "?"
    except Exception:  # noqa: BLE001 - only for the log
        return "?"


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


def dialog_text(paths: list[Path]) -> str:
    """What goes in the file window's File name box: one path as it is; several, each in quotes (the Windows file
    window then takes them all at once, also from different folders)."""
    return str(paths[0]) if len(paths) == 1 else " ".join(f'"{p}"' for p in paths)


def attach_files(ui: Any, hwnd: int, service: str, paths: list[Path], mouse: Mouse | None = None, app: str = "",
                 elements: list[Any] | None = None, whole_names: bool = False, ready: bool = False) -> list[Path]:
    """Attach ``paths`` to the new email in window ``hwnd`` (a window of the browser ``app``) through one file window:
    the attach button is pressed once and every name goes into the File name box together. Returns the files the
    email then shows as attached (its chips), in order; raises ``AttachFailed`` saying why when the file window did
    not open or did not take the names (it is then cancelled; ``file_in_use`` when it said a file is in use instead
    of taking it), or when the email shows none of them. ``elements``: the page's controls as read a moment ago.
    ``whole_names``: a file counts as shown only by a chip that holds its whole name (``by_whole_name``).
    ``ready``: the page's scripts are known to run (``press``)."""
    for stale in ui.file_dialogs(hwnd):
        # A file dialog already open in this browser (an earlier try, a click): nobody filled it in, it
        # blocks the window, and which page opened it is unknown, so the path never goes into it.
        log.info("cancelling a file dialog that was already open")
        _cancel(ui, stale)
    if ui.file_dialogs(hwnd):
        _wait(lambda: not ui.file_dialogs(hwnd), DIALOG_CLOSE_S, DIALOG_STEP_S)
        elements = None
    if elements is None:
        elements = ui.elements(hwnd)
    controls = attach_controls(elements, service)
    log.info("attach: %d attach control(s)%s", len(controls),
             f"; chosen {describe_control(controls[0])}" if len(controls) == 1 else "")
    if not controls:
        raise AttachFailed("no_attach_button", NO_ATTACH_BUTTON)
    if len(controls) > 1:
        raise AttachFailed("several_compose", SEVERAL_COMPOSE)
    before = {p: chip_count(elements, p.name, whole_names) for p in paths}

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
                  lambda: one(attach_controls(ui.elements(hwnd), service)), mouse, where, ready)
    if found[0] == "menu":
        dialogs = press(ui, hwnd, found[1], lambda: ui.file_dialogs(hwnd), "browse item",
                        lambda: _browse_item(ui.elements(hwnd)), mouse, where)
        found = ("dialog", dialogs[0])
    dialog = found[1]
    at = CLOCK()
    if _over():  # never a file window left open in the user's browser
        _cancel(ui, dialog)
        _go_on("the file window was filled in")
    if not ui.fill_file_name(dialog, dialog_text(paths)):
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

    taken = _wait(closed_or_refused, DIALOG_CLOSE_S, DIALOG_STEP_S)
    if taken == "refused":
        log.info("attach: the file window showed a message instead of taking the file; closing both")
        _cancel(ui, dialog)
        _wait(lambda: dialog not in ui.file_dialogs(hwnd), DIALOG_CLOSE_S, DIALOG_STEP_S)
        raise AttachFailed("file_in_use", FILE_IN_USE)
    if not taken:
        _cancel(ui, dialog)
        raise AttachFailed("file_not_taken", FILE_NOT_TAKEN)
    seen: list[Path] = []
    closed = last = CLOCK()
    # One file: as long as an upload may take to start. Several: the first chip comes soon or not at all (each file
    # is then tried by itself), and once no further chip comes the page has taken no more of the names: waiting the
    # whole time for them made a page that takes one name slower than giving it the files one by one.
    first = CHIP_WAIT_S if len(paths) == 1 else CHIPS_FIRST_S
    while True:
        now = ui.elements(hwnd)
        found = [p for p in paths if chip_count(now, p.name, whole_names) > before[p]]
        if len(found) > len(seen):
            last = CLOCK()
        seen[:] = found
        waited = CLOCK() - closed
        if len(seen) == len(paths) or waited >= CHIP_WAIT_S or (not seen and waited >= first) or (
                seen and CLOCK() - last >= CHIPS_STILL_S):
            break
        _go_on("the email showed the files")
        SLEEP(STEP_S)
    log.info("attach: the file window took %d name(s) and closed in %.1f s; the email showed %d of them after %.1f s more",
             len(paths), closed - at, len(seen), CLOCK() - closed)
    if not seen:
        raise AttachFailed("not_seen", NOT_SEEN)
    return list(seen)


def attach_one(ui: Any, hwnd: int, service: str, path: Path, mouse: Mouse | None = None, app: str = "",
               ready: bool = False) -> None:
    """Attach ``path`` (``attach_files`` with one file). Returns once the email shows the attachment chip; raises
    ``AttachFailed`` saying why otherwise."""
    attach_files(ui, hwnd, service, [path], mouse, app, ready=ready)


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


def _composes(ui: Any, service: str, app: str = "") -> Iterator[tuple[int, str, str]]:
    """``(hwnd, service, title)`` of each browser window that has an email open with an attach button, the front
    one first."""
    for w in ui.windows():
        if app and str(getattr(w, "app", "")).lower() != app:
            continue
        title = str(getattr(w, "title", "") or "")
        kind = service_of(title)
        if not kind or (service and kind != service):
            continue
        if attach_controls(ui.elements(int(w.hwnd)), kind):
            yield int(w.hwnd), kind, title


# The emails that were open in browser windows before Voxling last opened a new one, by service: (when, what each
# showed by window, whether the new one has been seen since). Such an email is the user's own (a draft popped out
# into a window, an email being written in a second window): it is never taken for the new one, and no change meant
# for the new one is made in it (24 Dec 2026: the first window with an attach button was "the new email").
# Kept in this process only, and as a digest: no word of the user's email is held for it.
_OPEN_BEFORE: dict[str, tuple[float, dict[int, str], bool]] = {}
OPEN_BEFORE_S = 600.0  # as long as a job that opened a new email may still come back to it
_left_alone = [False]  # the last look passed over an email that was open before
# A list the call's thread adds to when a change went into Voxling's email while another one, open from before, stood
# in front of it (``_run`` tells the model, which can ask the user which one was meant).
_PASSED: ContextVar[Any] = ContextVar("voxling_webmail_passed_over", default=None)
PASSED_OVER = (" This was done in the email Voxling opened. Another email, open in the browser from before, stands in "
               "front of it and was left as it is: if the user may have meant that one, say which email was changed.")


def forget_open_before() -> None:
    """Tests; a new conversation."""
    _OPEN_BEFORE.clear()
    _left_alone[0] = False


def _looks(ui: Any, hwnd: int, kind: str) -> str:
    """What tells an email that stays as it was from a new one in the same window, as a digest: the recipients, the
    subject and the text. Not the window's title: with an email being answered in Gmail's own tab, the title counts
    the unread mail, and one that arrives must not make the user's own email look like a new one. Not its files: an
    upload that ends changes nothing about whose it is."""
    import hashlib

    shows = read_compose(ui, hwnd, kind, direction=False)
    parts = (shows.get("to", ""), shows.get("cc", ""), shows.get("bcc", ""),
             tuple(shows.get("recipients_shown") or ()), shows.get("subject", ""), _flat(shows.get("body", "")))
    return hashlib.sha256(repr(parts).encode("utf-8", "replace")).hexdigest()


def open_before(ui: Any, service: str, app: str = "") -> dict[int, str]:
    """Note the emails that are open now, right before a new one is opened; returns what each shows, by window."""
    try:
        found = {hwnd: _looks(ui, hwnd, kind) for hwnd, kind, _title in _composes(ui, service, app)}
    except Exception:  # noqa: BLE001 - then nothing is known to be the user's own, as before
        log.info("the emails open before the new one could not be read", exc_info=True)
        found = {}
    if found:
        _OPEN_BEFORE[service] = (CLOCK(), found, False)
        log.info("web.mail_draft: %d email(s) were open before the new one: they are left alone", len(found))
    else:
        _OPEN_BEFORE.pop(service, None)
    return found


def _as_before(ui: Any, hwnd: int, kind: str, before: dict[int, str]) -> bool:
    """The window showed an email before Voxling opened its own, and shows the same one now. One that cannot be read
    now counts as the same: it is left alone."""
    if hwnd not in before:
        return False
    try:
        return _looks(ui, hwnd, kind) == before[hwnd]
    except Exception:  # noqa: BLE001
        log.info("an email that was open before could not be read again: it is left alone", exc_info=True)
        return True


def _new_compose(ui: Any, service: str, app: str, before: dict[int, str]) -> tuple[int, str] | None:
    """(hwnd, service) of the browser window that shows the email just opened: never one that was open before the
    launch and shows what it showed then."""
    _left_alone[0] = False
    for hwnd, kind, _title in _composes(ui, service, app):
        if before and _as_before(ui, hwnd, kind, before):
            _left_alone[0] = True
            continue
        if service in _OPEN_BEFORE:
            at, was, _seen = _OPEN_BEFORE[service]
            _OPEN_BEFORE[service] = (at, was, True)
        return hwnd, kind
    return None


def _compose_window(ui: Any, service: str, app: str = "", change: bool = False) -> tuple[int, str] | None:
    """(hwnd, service) of the front browser window that has an email open with an attach button. ``change``: it is
    wanted to change it or to attach to it. An email that was open before Voxling's last new one, and shows what it
    showed then, is then passed over for another one; and while that new email has not been seen at all (it may still
    be loading), such an email is not taken: the change is meant for the new one."""
    _left_alone[0] = False
    noted = [(kind, note) for kind, note in _OPEN_BEFORE.items() if (not service or kind == service)
             and CLOCK() - note[0] < OPEN_BEFORE_S] if change else []
    if not noted:
        return next(((hwnd, kind) for hwnd, kind, _title in _composes(ui, service, app)), None)
    first = None
    for hwnd, kind, _title in _composes(ui, service, app):
        at, was, seen = next((note for k, note in noted if k == kind), (0.0, {}, True))
        if was and _as_before(ui, hwnd, kind, was):
            _left_alone[0] = True
            if seen and first is None:
                first = (hwnd, kind)  # the new one was seen, and is gone: then the user means this one
            continue
        if kind in _OPEN_BEFORE:
            _OPEN_BEFORE[kind] = (at, was, True)
        if _left_alone[0] and _PASSED.get() is not None:
            _PASSED.get().append(kind)
        _left_alone[0] = False
        return hwnd, kind
    if first is not None:
        _left_alone[0] = False
    return first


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


def _attach_with_copy(ui: Any, hwnd: int, service: str, path: Path, mouse: Mouse | None, app: str,
                      elements: list[Any] | None = None, ready: bool = False) -> Path:
    """Attach ``path``; when the file window says it is in use, attach a copy of it instead (once). Returns the
    file that was attached."""
    try:
        attach_files(ui, hwnd, service, [path], mouse, app, elements, ready=ready)
        return path
    except AttachFailed as exc:
        if exc.code != "file_in_use":
            raise
    from . import office

    copy = office.plain_copy_for_attach(path)
    if copy is None:
        raise AttachFailed("file_in_use", FILE_IN_USE)
    log.info("attach: trying again with a copy of the file in use")
    attach_one(ui, hwnd, service, copy, mouse, app, ready)
    return copy


# With these the file window would not open for one file either: no use trying the files one at a time.
_NO_WINDOW = frozenset({"no_attach_button", "several_compose", "attach_button_failed", "no_dialog", "mouse_off",
                        "mouse_declined", "mouse_unsafe"})


def _attach_all(ui: Any, hwnd: int, service: str, files: list[Path], opened: str = "",
                where: str = "", mouse: Mouse | None = None, app: str = "", settled: bool = False,
                loaded: bool = False) -> SkillResult:
    """Attach ``files``: all of them through one file window, then any the email does not show one at a time.
    ``settled``: the page was seen to have stopped loading a moment ago (its body was written and read back).
    ``loaded``: the email was open before this call, so two looks half a second apart tell that it stands still."""
    seen: list[str] = []
    name = SERVICES[service][0]
    app = app or _app_of(ui, hwnd)
    began = CLOCK()
    files, copied, stuck, stuck_path, originals = _ready(files)
    if stuck is not None:
        return _not_attached(name, stuck_path or files[0], stuck, [], [p for p in files if p != stuck_path],
                             opened)
    elements = None if settled else settle(ui, hwnd, step=SETTLE_STEP_S / 2 if loaded else SETTLE_STEP_S)
    in_use_copies: list[str] = []
    left = list(files)
    together, alike = told_apart(files)
    if alike:
        log.info("attach: %d of %d files have names too alike at their start to tell their chips apart by it",
                 len(alike), len(files))
    if len(together) > 1:
        try:
            got = attach_files(ui, hwnd, service, together, mouse, app, elements, ready=settled)
            elements = None
        except AttachFailed as exc:
            log.info("attach: the %d files did not go in through one file window: %s", len(together), exc.code)
            if exc.code in _NO_WINDOW:
                result = _not_attached(name, originals.get(files[0], files[0]), exc, seen,
                                       [originals.get(p, p) for p in files[1:]], opened)
                result.summary = copied + result.summary
                return result
            got = []
        log.info("attach: %d of %d files in through one file window, %.1f s", len(got), len(together), CLOCK() - began)
        left = [p for p in files if p not in got]
    whole_tried = False
    while left:
        path = left.pop(0)
        try:
            attached = _attach_with_copy(ui, hwnd, service, path, mouse, app, elements if len(files) == 1 else None,
                                         settled)
        except AttachFailed as exc:
            # The user's own file is the one to show in its folder, not Voxling's copy of it.
            done = [p.name for p in files if p != path and p not in left]
            result = _not_attached(name, originals.get(path, path), exc, done, [originals.get(p, p) for p in left],
                                   opened)
            result.summary = copied + result.summary
            return result
        if attached != path:
            in_use_copies.append(path.name)
        if path in alike and not whole_tried:
            # The first of the files with names alike went in by itself, where the rise of its own count shows it.
            # When its chip holds its whole name, the others like it can be told apart by theirs: one file window.
            whole_tried = True
            rest = by_whole_name(ui.elements(hwnd), path, [p for p in left if p in alike]) if attached == path else []
            if len(rest) > 1:
                try:
                    got = attach_files(ui, hwnd, service, rest, mouse, app, whole_names=True, ready=settled)
                except AttachFailed as exc:
                    log.info("attach: the %d files with names alike did not go in through one file window: %s",
                             len(rest), exc.code)
                    got = []
                log.info("attach: %d of %d files with names alike in through one file window, told apart by their "
                         "whole names", len(got), len(rest))
                left = [p for p in left if p not in got]
    seen = [p.name for p in files]
    log.info("attach: %d file(s) attached and shown in %.1f s", len(files), CLOCK() - began)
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
        ui = _Page(ui)
        found = _compose_window(ui, service, app, change=True)
        if found is None:
            raise AttachFailed("no_compose", NO_COMPOSE)
        hwnd, kind = found
        result = _attach_all(ui, hwnd, kind, files, mouse=mouse, app=app, loaded=True)
    result.summary = saved + result.summary
    return result


# --------------------------------------------------------------------------- changing the open email


def _field(elements: Iterable[Any], names: Iterable[str], roles: tuple[str, ...] = ("field", "combobox", "document")
           ) -> list[Any]:
    names = tuple(names)
    return [e for e in elements if getattr(e, "role", "") in roles and getattr(e, "enabled", True)
            and _starts(_name(e), names)]


# What the app's reader (``win/uia.py``) gives as the value of a control that has no text: its state.
_READER_STATES = ("collapsed", "expanded", "checked", "unchecked", "mixed", "selected")
# How the pages name the signed-in account's own button and the sender's line: they hold the user's own address,
# which is no recipient.
ACCOUNT_NAMES = ("google account", "account manager", "from", "حساب google", "cuenta de google", "compte google",
                 "google-account", "google-konto")


def text_in(element: Any) -> str:
    """The text a box holds, without what the reader adds to it. A box that opens a list reads as its state when it is
    empty ("collapsed") and as "its text, expanded" while that list is open. Gmail's To box is such a box: in the real
    Gmail (24 Dec 2026) an email with no recipient read as one to "collapsed". The stand-ins had plain boxes."""
    value = " ".join(str(getattr(element, "value", "") or "").split())
    if value and all(part in _READER_STATES for part in value.casefold().split(", ")):
        return ""
    return value[:-len(", expanded")] if value.casefold().endswith(", expanded") else value


def own_addresses(elements: Iterable[Any], title: str = "") -> set[str]:
    """The signed-in account's address, as the page's title names it ("Inbox - sam@example.com - Gmail"): the last
    address in the title of the page, and of the window when the caller knows it."""
    out = set()
    for text in [title, *(str(getattr(e, "name", "") or "") for e in elements if getattr(e, "role", "") == "document")]:
        found = _ADDRESS.findall(text)
        if found:
            out.add(found[-1].casefold())
    return out


def to_line(elements: Iterable[Any]) -> float | None:
    """Where the To line starts on the screen, from its box (None: not known). Recipients stand in that line or under
    it; the sender's line and the account's button stand above it."""
    boxes = [e for e in _field(elements, RECIPIENT_NAMES["to"]) if _on_screen(e)]
    return float(boxes[0].screen_rect[1]) if len(boxes) == 1 else None


def _on_screen(element: Any) -> bool:
    rect = tuple(getattr(element, "screen_rect", ()) or ())
    return len(rect) == 4 and rect[2] > 0 and rect[3] > 0


def sender_own(element: Any, own: set[str], line: float | None, seen: Iterable[str] = ()) -> str:
    """Is this control the account's own, not a recipient? "name": the page names it as the account's button or the
    sender's line. "title": every address it holds is the signed-in account's (``own_addresses``) and it stands above
    the To line. "seen": its place is not known now (the page was scrolled, so it or the To box is out of sight), and
    the caller saw this very control above the To line before (``seen``: the ``own_mark`` of each). "": none of these,
    so it counts as a recipient; so does the user's own address in the To line (an email to oneself), and any address
    where the place or the account is not known."""
    if _name(element).startswith(ACCOUNT_NAMES):
        return "name"
    found = {a.casefold() for a in _ADDRESS.findall(str(getattr(element, "name", "") or ""))}
    if not found or not found <= own:
        return ""
    if line is not None and _on_screen(element):
        _x, y, _w, h = element.screen_rect
        return "title" if y + h / 2 < line else ""
    return "seen" if own_mark(element) in seen else ""


def own_mark(element: Any) -> str:
    """A mark to know a control by again: its kind and name as a digest, so no word of it is kept."""
    said = f"{getattr(element, 'role', '')}\n{getattr(element, 'name', '')}"
    return hashlib.sha256(said.encode("utf-8", "replace")).hexdigest()[:20]


# Marks a page may put in text that a reader cannot see (zero width, direction marks, soft hyphens).
_INVISIBLE = markup.INVISIBLE
BODY_MAX = 60_000  # characters of a body Voxling writes; a longer text belongs in a document
BODY_READ_MAX = 12_000  # characters of the body the model gets back
PASTE_WAIT_S = 6.0  # the page taking the pasted body
SAME_STEP_S = 0.25  # two reads this far apart that say the same: the page has stopped changing
CLEAR_WAIT_S = 1.5
COPY_WAIT_S = 1.0  # the browser's copy showing on the clipboard (a copy that works is there within 0.1 s)
# The tries to copy the open body: Ctrl+C, once more when another program was at the clipboard, then Ctrl+Insert.
COPY_WAYS = ("c", "c", "insert")
# After the clipboard changes, the programs that look at every change (its history, a remote-desktop client, Office)
# open it for a moment. A browser that cannot open it within some 25 ms gives up its copy or paste without a word, so
# a key that uses the clipboard is posted only once nobody has had it open for this long.
CLIP_QUIET_S = 0.12
CLIP_QUIET_AGAIN_S = 0.5  # before a second try
CLIP_FREE_WAIT_S = 1.5  # at most this long for them to let go
CLIP_POLL_S = 0.02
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


def _body_there(ui: Any, hwnd: int) -> bool:
    """Wait (at most ``BODY_WAIT_S``) for the email's body to show. Gmail shows its attach button first (24 Dec 2026),
    and on 25 Dec a draft stayed without its text because the body was looked for once, too early."""
    return bool(_wait(lambda: _field(ui.elements(hwnd), BODY_NAMES), BODY_WAIT_S, leave="the email showed its body"))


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


def _still_there(ui: Any, element: Any) -> bool:
    check = getattr(ui, "is_current", None)
    try:
        return bool(element is not None and check is not None and check(element))
    except Exception:  # noqa: BLE001 - the page changed: look for it again
        return False


def shown(ui: Any, hwnd: int, target: Any = None) -> Shown:
    """What the body shows now. ``target``: the body as it was found a moment ago; while it is still on the page it is
    read as it is (finding it again reads every control of the mail page: 0.7 s in the real Gmail, 24 Dec 2026)."""
    read = getattr(ui, "body_lines", None)
    if read is not None and _still_there(ui, target):
        lines = read(target)
        if lines is not None:
            return Shown(list(lines), True)
    target = _body(ui, hwnd)  # found again: what a kept control says of its text is as old as the control
    if target is None:
        return Shown([], False)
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
    "not_copied": "the open email could not be read at all (neither copied nor read line by line from the page)",
    "nothing_kept": "Voxling holds no earlier text of this email: it has not changed it in this conversation (to "
                    "translate it, give a language in translate_to)",
    "empty": "the body has no text to translate",
    "no_model": "Voxling has no text model it may use for the translation now (read the body with web.mail_read, "
                "translate it, and give it back whole in body)",
    "not_translated": "the text model did not give a translation",
    "moved": "the email changed while Voxling was working on it, so Voxling left it alone",
}


class _Clip:
    """The user's clipboard: kept before Voxling or the browser puts anything on it, and put back at the end (unless
    something else was copied meanwhile: that stays)."""

    def __init__(self, ui: Any) -> None:
        self.ui, self.saved, self.seq = ui, None, None
        self.crowded = False  # another program had the clipboard open during the last copy

    def __enter__(self) -> "_Clip":
        return self

    def __exit__(self, *_exc: Any) -> None:
        if self.saved is not None and self.seq is not None and not self.ui.clipboard_restore(self.saved, self.seq):
            log.info("edit: the clipboard was not put back (something else was copied meanwhile)")
        self.saved = self.seq = None

    def keep(self) -> bool:
        """Keep what the user has on the clipboard, once. False: it is busy, or too big to put back: never lose it."""
        if self.saved is None:
            self.saved = self.ui.clipboard_save()
        return self.saved is not None

    def put(self, text: str, html: str | None, rtl: bool) -> bool:
        for i in range(CLIPBOARD_TRIES):
            if i:
                SLEEP(STEP_S)
            seq = self.ui.clipboard_put(text, html, rtl) if self.keep() else None
            if seq is not None:
                self.seq = seq
                return True
        return False

    def quiet(self, least: float = CLIP_QUIET_S) -> float:
        """Wait until nobody has had the clipboard open for ``least`` seconds (at most ``CLIP_FREE_WAIT_S``): only
        then does a browser get it for its own copy or paste. Returns how long that took."""
        free = getattr(self.ui, "clipboard_free", None)
        if free is None:
            return 0.0
        start = busy = CLOCK()
        was_busy = False
        while CLOCK() - start < CLIP_FREE_WAIT_S:
            if not free():
                busy, was_busy = CLOCK(), True
            elif CLOCK() - busy >= least:
                break
            SLEEP(CLIP_POLL_S)
        waited = CLOCK() - start
        if was_busy:
            log.info("edit: another program had the clipboard open; waited %.2f s for it", waited)
        return waited

    def copied(self, hwnd: int, way: str = "c") -> tuple[str | None, str]:
        """``(the HTML of what is selected in the browser window, "")`` after a posted Ctrl+C (``way`` "insert":
        Ctrl+Insert). Nothing is put on the clipboard first: that would wake the programs that look at every change,
        right when the browser needs the clipboard (24 Dec 2026: the copy came to nothing twice). ``(None, why)`` when
        it did not work: no_clipboard, no_keys, unchanged (the browser put nothing on the clipboard) or no_html."""
        read = getattr(self.ui, "clipboard_html", None)
        if read is None or not self.keep():
            return None, "no_clipboard"
        count = getattr(self.ui, "clipboard_seq", None)
        self.quiet()
        before = count() if count is not None else None
        post = getattr(self.ui, "post_ctrl_insert", None) if way == "insert" else None
        if not (post(hwnd) if post is not None else self.ui.post_ctrl_key(hwnd, "c")):
            return None, "no_keys"
        end = CLOCK() + COPY_WAIT_S
        changed = False
        free = getattr(self.ui, "clipboard_free", None)
        self.crowded = False
        while True:
            changed = count is None or count() != before
            if not changed and free is not None and not free():
                self.crowded = True
            got = read() if changed else None
            if got and got[0]:
                self.quiet()  # the browser may still be writing: the counter must be the last one
                again = read()
                self.seq = (again or got)[1]
                return str((again or got)[0]), ""
            if CLOCK() >= end:
                if changed and count is not None:
                    # The browser's copy is on the clipboard, without HTML. That counts as Voxling's change of it:
                    # without the counter the user's own would not be put back at the end, and the next step would
                    # keep the browser's copy as theirs (24 Dec 2026).
                    self.quiet()
                    self.seq = count()
                    return None, "no_html"
                return None, "unchanged"
            SLEEP(CLIP_POLL_S * 2)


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
    if outcome.get("state") != "layout" or now is None or not now.exact:
        return False
    if _parts_kept(now.lines, [*want, *(outcome.get("kept") or [])]):
        return True
    # A list point with a line break in it is read as two lines of that list: still every point, in its own list.
    return markup.in_parts(now.lines, want, outcome.get("kept") or (), written=bool(outcome.get("written", True))) is not None


def _counts(lines: Iterable[Block]) -> str:
    """``h6 p12 li9 blank5``: a body's layout for the log, without a word of it."""
    kinds = ["blank" if b.kind == markup.BLANK else "li" if b.kind in markup.LISTS else b.kind for b in lines]
    return " ".join(f"{k}{kinds.count(k)}" for k in ("h", "p", "li", "blank"))


def _settled(ui: Any, hwnd: int, before: Shown, target: Any = None) -> Shown:
    """The body once the page has stopped changing it: two reads in a row that say the same and are not ``before``."""
    end = CLOCK() + PASTE_WAIT_S
    last: Shown | None = None
    while True:
        now = shown(ui, hwnd, target)
        if (now == last and now != before) or CLOCK() >= end:
            return now
        last = now
        SLEEP(SAME_STEP_S)


def _as_plain(now: Shown, body: Body) -> bool:
    """The page took the plain text and not the layout: every line of the text form is there as a paragraph. That is
    what a browser does when it could not read the clipboard's HTML (another program had the clipboard open)."""
    if not now.exact or not markup.structured(body.lines) or any(b.kind != markup.PARA for b in now.lines if _flat(b.text)):
        return False
    plain = [Block(markup.PARA, line) for line in body.text.split("\n") if line.strip()]
    return markup.compare(now.lines, plain, written=False) in ("ok", "layout")


def _paste(ui: Any, hwnd: int, clip: _Clip, body: Body, before: Shown, start: bool,
           quiet: float = CLIP_QUIET_S) -> tuple[str, Shown]:
    """Paste ``body`` over the whole body (cleared first), or at its ``start``, as HTML and plain text, with a Ctrl+V
    posted to the browser window once nobody else has the clipboard open (``quiet``). Returns (a state of
    ``mail_markup.compare`` or a reason of ``_BODY_STATES``; what the body shows now)."""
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
        _wait(lambda: shown(ui, hwnd, target).empty, CLEAR_WAIT_S, SAME_STEP_S)
        from_ = shown(ui, hwnd, target)
        if not from_.empty and from_ != before:
            return "other", from_
    clip.quiet(quiet)
    if not ui.post_ctrl_key(hwnd, "v"):
        return "no_keys", from_
    now = _settled(ui, hwnd, from_, target)
    return body.judge(now, before), now


def _undo_paste(ui: Any, hwnd: int, before: Shown) -> bool:
    """Undo a paste that came out wrong (Ctrl+Z posted to the window, step by step); True when the old body is back."""
    target = _body(ui, hwnd)

    def back() -> bool:
        now = shown(ui, hwnd, target)
        return now == before if now.exact else _flat(now.text) == _flat(before.text)

    for _ in range(UNDOS):
        if back():
            return True
        if not ui.post_ctrl_key(hwnd, "z"):
            return False
        if _wait(back, UNDO_WAIT_S, SAME_STEP_S):
            return True
    return back()


def _breaks(ui: Any, hwnd: int) -> str:
    """Why the page's lines are more than the blocks written, for the log: ``br=6`` (line breaks inside list points),
    ``block=1`` (a block inside one); "" when the page does not tell."""
    read = getattr(ui, "body_read", None)
    target = _body(ui, hwnd) if read is not None else None
    try:
        got = read(target) if target is not None else None
    except Exception:  # noqa: BLE001 - only for the log
        got = None
    return " ".join(f"{k}={n}" for k, n in sorted((getattr(got, "breaks", None) or {}).items()))


def put_body(ui: Any, hwnd: int, clip: _Clip, body: Body, before: Shown, *, start: bool = False,
             old_html: str = "") -> dict[str, Any]:
    """Write ``body`` into the open email and read it back, once: over the whole body, or at its ``start`` (a new
    email, whose signature stays under it). A paste that came out wrong is undone, and tried once more only when the
    old body is seen to be back: a paste that may still be there is never repeated. When the undo fails, the old body
    (``old_html``) is pasted back. Returns {"state": "ok", "layout" (every word is there, once, in another layout) or
    a key of ``_BODY_STATES``, "how": "paste" | "set_value", "body": what it reads now, "undone": bool}."""
    state, now, undone = "unchanged", before, False
    began = CLOCK()
    for attempt in range(2):
        _go_on("pasting the body")  # the page is whole here: nothing pasted yet, or a wrong paste undone
        state, now = _paste(ui, hwnd, clip, body, before, start, CLIP_QUIET_AGAIN_S if attempt else CLIP_QUIET_S)
        log.info("edit: pasting the body (try %d): %s", attempt + 1, state)
        if state == "layout":
            parts = markup.in_parts(now.lines, body.lines, body.keep, written=body.written) if now.exact else None
            log.info("edit: the layout: written %s; shown %s; shown before %s; %s", _counts([*body.lines, *body.keep]),
                     _counts(now.lines), _counts(before.lines),
                     ("in more than one line: headings %d, list points %d, paragraphs %d (%s)" % (
                         parts["h"], parts["li"], parts["p"], _breaks(ui, hwnd) or "the page does not say why")
                      if parts is not None else "not line for line"))
        if state in ("ok", "layout"):
            log.info("edit: the body was in after %.1f s", CLOCK() - began)
            return {"state": state, "how": "paste", "body": now.body(), "shown": now, "written": body.written}
        if state in ("no_body", "not_selected", "no_clipboard"):
            break
        log.info("edit: the wrong paste shows %s; written %s; %s; %s", _counts(now.lines), _counts([*body.lines, *body.keep]),
                 "the page took the plain text, not the layout" if _as_plain(now, body) else "not the plain text either",
                 _clip_said(ui))
        undone = _undo_paste(ui, hwnd, before)
        log.info("edit: the wrong paste was %s", "undone" if undone else "NOT undone")
        if not undone:
            if old_html and not start:
                # With its words as plain text too: a browser that cannot read the clipboard's HTML takes that, and
                # an empty string there would empty the email (a body read line by line has no ``text``).
                old = Body(old_html, before.text or _as_text(before.lines), before.lines, body.rtl, written=False)
                again, now = _paste(ui, hwnd, clip, old, shown(ui, hwnd), False, CLIP_QUIET_AGAIN_S)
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


def _as_text(lines: Iterable[Block]) -> str:
    """Lines read from a page as plain text, each on its own line, list points with their marks."""
    out = []
    for b in lines:
        lead = "  " * b.level + ("- " if b.kind == markup.BULLET else f"{b.number}. ") if b.kind in markup.LISTS else ""
        out.append(lead + b.text)
    return "\n".join(out)


def _clip_said(ui: Any) -> str:
    """The clipboard and the window in front, for a log line: kinds, counts and window classes, never a word."""
    facts = getattr(ui, "clipboard_facts", None)
    front = getattr(ui, "front_kind", None)
    try:
        got = facts() if facts is not None else {}
        return (f"clipboard holds {','.join(got.get('kinds') or []) or 'nothing'}, open by "
                f"{got.get('held') or 'nobody'}; in front {front() if front is not None else '?'}")
    except Exception:  # noqa: BLE001 - only for the log
        return "clipboard not read"


def _copied(ui: Any, hwnd: int, clip: _Clip, before: Shown) -> Any | None:
    """The open body as HTML (``mail_html.Node``), copied from the page; None when it could not be had, or is not
    what the page shows. Tried up to three times (``COPY_WAYS``), each time with the focus in the body, the whole
    body seen selected and nobody else at the clipboard; why a try failed is logged in facts, without a word of it."""
    target = _body(ui, hwnd)
    if target is None or before.empty or getattr(ui, "clipboard_html", None) is None:
        return None
    started = CLOCK()
    why = ""
    for attempt, way in enumerate(COPY_WAYS, 1):
        if attempt == 2 and why == "unchanged" and not clip.crowded:
            continue  # nobody was in the way: the same key again would give the same; the other key is next
        _go_on("copying the body")
        at = CLOCK()
        if not _still_there(ui, target):
            target = _body(ui, hwnd)
        if target is None:
            why = "no_body"
            break
        try:
            ui.act(target, "focus")
        except Exception:  # noqa: BLE001 - selecting it focuses it too
            log.debug("could not focus the body first")
        html, why = clip.copied(hwnd, way) if _select_all(ui, hwnd, target) else (None, "not_selected")
        _caret(ui, target)  # never leave the whole email selected: the next key would replace it
        if html:
            root = mail_html.read(mail_html.fragment(html))
            if not before.exact or markup.compare(before.lines, mail_html.blocks(root), written=False) in ("ok", "layout"):
                if attempt > 1:
                    log.info("edit: the open body was copied on try %d", attempt)
                return root
            why = "not_the_body"
        log.info("edit: copying the open body (try %d, %s): %s after %.1f s; %s", attempt,
                 "Ctrl+Insert" if way == "insert" else "Ctrl+C", why, CLOCK() - at, _clip_said(ui))
        if why == "no_clipboard":
            break
    log.info("edit: the open body could not be copied (%s, %.1f s)", why or "?", CLOCK() - started)
    return None


def _piece_html(words: str, href: str, bold: bool) -> str:
    from html import escape

    out = escape(words, quote=False)
    if bold and words.strip():
        out = f"<b>{out}</b>"
    if href and mail_html._SAFE_LINK.match(href.strip()) and words.strip():
        out = f'<a href="{escape(href.strip())}">{out}</a>'
    return out


def _from_page(ui: Any, hwnd: int, before: Shown, rtl: bool | None = None) -> Any | None:
    """The open body made again from what the page shows, for when it cannot be copied: its headings, paragraphs and
    list points in their places, with their links and bold words (``uia_text.read`` with ``rich``). The signature
    (from where the page marks it, else from a line that is only "--") stays where it is.

    Only a body that is nothing but that is made again. One with a picture, a table, a line across or a quoted
    message would come back without them, so it is left alone (None, as when the lines cannot be read either): the
    user never loses part of a draft this way. Colours and text sizes are not seen and not kept, which the user is
    told. A list point the page shows in two lines stays one point, with its line break."""
    from voxling.win.input import rtl_text

    target = _body(ui, hwnd)
    read = getattr(ui, "body_read", None)
    got = None
    if read is not None and target is not None:
        try:
            got = read(target, True)
        except Exception:  # noqa: BLE001 - then it is not made again
            got = None
    if got is None:
        log.info("edit: the body is not made again from the page: its parts could not be read")
        return None
    lines = list(got.lines)
    runs = list(got.runs) if len(got.runs) == len(lines) else [[] for _ in lines]
    if not any(_flat(b.text) for b in lines):
        return None
    if before.exact and markup.compare(lines, before.lines, written=False) != "ok":
        log.info("edit: the page changed while its lines were read again")
        return None
    other = {k: int(n) for k, n in (getattr(got, "other", None) or {}).items() if n}
    if other:
        log.info("edit: the body is not made again from the page: it holds %s",
                 ", ".join(f"{k} {n}" for k, n in sorted(other.items())))
        return None
    said = [_flat(b.text) for b in lines]
    marked = getattr(got, "tail", None)
    if marked is not None and 0 < marked <= len(lines):
        cut = marked
    else:
        cut = len(said) - 1 - said[::-1].index("--") if "--" in said[1:] else len(lines)
    dashed = cut < len(lines) and said[cut] == "--"

    def drawn(part: list[tuple[Block, list[tuple[str, str, bool]]]]) -> list[markup.Drawn] | None:
        out: list[markup.Drawn] = []
        done: set[int] = set()
        for b, pieces in part:
            html = "".join(_piece_html(*piece) for piece in pieces) if pieces else _piece_html(b.text, "", False)
            last = out[-1] if out else None
            if b.item and last is not None and last.item == b.item and b.kind in markup.LISTS:
                # The same point of the page, on its next line: one point, with the line break it has.
                out[-1] = markup.Drawn(last.kind, f"{last.text} {b.text}", last.level, last.number, last.item,
                                       html=f"{last.html}<br>{html}")
                continue
            if b.item and b.item in done:
                return None  # more of a point after a list inside it: not something these lines can say
            done.add(b.item)
            out.append(markup.Drawn(b.kind, b.text, b.level, b.number, b.item, html=html))
        return out

    both = list(zip(lines, runs))
    head = drawn(both[:cut])
    tail = drawn([(b, p) for b, p in both[cut + (1 if dashed else 0):] if b.kind != markup.BLANK])
    if head is None or tail is None:
        log.info("edit: the body is not made again from the page: a list point goes on after a list inside it")
        return None
    while head and (head[-1].kind == markup.BLANK or _flat(head[-1].text) == "--"):
        head.pop()
    words = " ".join(b.text for b in head)
    way = rtl_text(words) if rtl is None else rtl
    html = markup.to_html(head, way)
    if cut < len(lines):
        tail_way = "rtl" if rtl_text(" ".join(b.text for b in tail)) else "ltr"
        html += ('<div><br></div>' + ('<div class="gmail_signature_prefix">-- </div>' if dashed else "")
                 + f'<div dir="{tail_way}" class="gmail_signature">{markup.to_html(tail, tail_way == "rtl")}</div>')
    log.info("edit: the body was made again from the page: %s; signature lines %d (%s); links %d; bold %d; "
             "list points in more than one line %d", _counts(lines), len(tail),
             "marked by the page" if marked is not None else "after a -- line" if dashed else "none",
             sum(1 for pieces in runs for _w, href, _b in pieces if href),
             sum(1 for pieces in runs for _w, _h, bold in pieces if bold),
             sum(1 for b in lines if b.kind in markup.LISTS) - sum(1 for b in [*head, *tail] if b.kind in markup.LISTS))
    return mail_html.read(html)


def _open_body(ui: Any, hwnd: int, clip: _Clip, before: Shown) -> tuple[Any | None, bool]:
    """``(the open body as HTML, made again)``: copied from the page with all it holds, else made again from the lines
    the page shows (``_from_page``). (None, False) only when the body cannot be read at all."""
    root = _copied(ui, hwnd, clip, before)
    if root is not None:
        return root, False
    root = _from_page(ui, hwnd, before)
    return root, root is not None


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


# --------------------------------------------------------------------------- the bodies the open draft held

KEPT_BODIES = 8  # of one draft
KEPT_S = 4 * 3600.0  # as long as a conversation may last
ALIKE = 0.6  # this share of a kept body's lines still in the email: it is that draft, changed a little by the user
# What translate_to may say instead of a language: the text the draft held before Voxling's last change.
RESTORE_WORDS = frozenset({PREVIOUS, "original", "before", "earlier", "back", "undo", "last", "the previous one",
                           "the original", "السابق", "الأصلي", "anterior", "original", "précédent", "precedent",
                           "vorige", "origineel"})


@dataclass
class Kept:
    """One body the open draft held: what Voxling read before it changed it, or what it wrote. Kept in this process
    only, for the conversation; never written to a file or a log."""
    html: str  # the text as it is pasted
    tail_html: str | None  # what stood under it (the signature); None: not known
    lines: list[Block]  # the text's lines, as a page shows them
    rtl: bool
    language: str  # "en", "ar" ...; "" when its words do not tell
    subject: str | None
    at: float
    exact: bool = True  # copied from the page; False: made again from the lines it showed
    family: int = 0  # the same text in its languages: a translation is of its source's family
    draft: int = 0  # the email it is a text of: a text is only ever put back into its own email


# By browser window, oldest first. One window shows one email after another, so each text says which email it is of
# (``Kept.draft``): 24 Dec 2026, "the previous one" could paste the text of an earlier email into this one.
_KEPT: dict[tuple[int, str], list[Kept]] = {}
_families = [0]
_drafts = [0]
_BROKEN: dict[tuple[int, str], Kept] = {}  # the text an email held before a change that went wrong and stayed
KEPT_IN_ALL = 24  # texts of all the emails one window showed


def forget_drafts() -> None:
    """Forget every kept body (tests; a new conversation)."""
    _KEPT.clear()
    _BROKEN.clear()


def _new_draft() -> int:
    _drafts[0] += 1
    return _drafts[0]


def _all(lines: Iterable[Block]) -> str:
    return "".join(_flat(b.text) for b in lines if b.kind != markup.BLANK)


def _language_of(lines: Iterable[Block]) -> str:
    try:
        from voxling.brain.live.prompt import spoken_language

        return spoken_language(" ".join(b.text for b in lines if b.kind != markup.BLANK)[:4000])
    except Exception:  # noqa: BLE001 - the words do not tell
        return ""


def _language_code(name: str) -> str:
    """"en" for "English", "ar" for "Arabic" or "العربية"; "" for a name Voxling does not know."""
    try:
        from voxling.brain.live.prompt import LANGUAGE_NAMES, languages_in

        low = " ".join(str(name or "").casefold().split())
        if low in LANGUAGE_NAMES:
            return low
        return next(iter(languages_in(low)), "")
    except Exception:  # noqa: BLE001
        return ""


def _kept(hwnd: int, kind: str) -> list[Kept]:
    key = (int(hwnd), kind)
    alive = [k for k in _KEPT.get(key, []) if CLOCK() - k.at < KEPT_S]
    if alive:
        _KEPT[key] = alive
    else:
        _KEPT.pop(key, None)
    return alive


def remember(hwnd: int, kind: str, html: str, tail_html: str | None, rtl: bool, *, draft: int,
             subject: str | None = None, language: str = "", exact: bool = True, translated: bool = False,
             family: int = 0) -> None:
    """Keep a body of the email ``draft`` (``draft_of``) open in window ``hwnd``: the one it held before a change, or
    the one just written. ``translated``: it is the body kept before it in another language (the same ``family``)."""
    lines = mail_html.blocks(mail_html.read(html))
    if not _all(lines):
        return
    kept = _kept(hwnd, kind)
    new = Kept(html, tail_html, lines, rtl, language or _language_of(lines), subject, CLOCK(), exact, draft=draft)
    last = kept[-1] if kept and kept[-1].draft == draft else None  # of this email: another one's text is no kin
    if family:
        new.family = family
    elif translated and last is not None:
        new.family = last.family
    else:
        _families[0] += 1
        new.family = _families[0]
    if last is not None and _all(last.lines) == _all(lines):  # the same text again: one entry, the better copy of it
        old = last
        new.family = family or old.family
        if old.exact and not new.exact:
            new.html, new.lines, new.exact = old.html, old.lines, True
        if new.tail_html is None or (old.exact and old.tail_html is not None and not exact):
            new.tail_html = old.tail_html
        new.subject = old.subject if new.subject is None else new.subject
        new.language = new.language or old.language
        kept[-1] = new
    else:
        kept.append(new)
    mine = [k for k in kept if k.draft == draft][-KEPT_BODIES:]
    _KEPT[(int(hwnd), kind)] = [k for k in kept if k.draft != draft or any(k is m for m in mine)][-KEPT_IN_ALL:]


def draft_of(hwnd: int, kind: str, now: "Shown") -> int:
    """Which email the window shows, for the texts kept of it: the one whose kept text it shows (as it was left, or
    changed a little by the user), else an email Voxling holds no text of yet, which gets a number of its own."""
    kept = _kept(hwnd, kind)
    at = _current(kept, now) if kept and not now.empty else None
    return kept[at].draft if at is not None else _new_draft()


def _kept_before(hwnd: int, kind: str) -> bool:
    """Voxling holds an earlier text of the email it changed last (so "undo that" has something to put back)."""
    kept = _kept(hwnd, kind)
    return bool(kept) and sum(1 for k in kept if k.draft == kept[-1].draft) > 1


def _current(kept: list[Kept], now: Shown) -> int | None:
    """Which kept body the email shows now: the latest one its text starts with (the signature comes after it); else
    the latest one most of whose lines are still there (the user changed a little). None: another email."""
    text = _all(now.lines)
    for i in range(len(kept) - 1, -1, -1):
        if text.startswith(_all(kept[i].lines)):
            return i
    have = {_flat(b.text) for b in now.lines if _flat(b.text)}
    for i in range(len(kept) - 1, -1, -1):
        lines = [_flat(b.text) for b in kept[i].lines if _flat(b.text)]
        if lines and sum(1 for line in lines if line in have) / len(lines) >= ALIKE:
            return i
    return None


CHANGED_SINCE = ("The user had changed the email since Voxling's last change. Voxling kept that text too before it put "
                 "the earlier one back: translate_to \"previous\" brings it back. Tell the user that in one sentence. ")
STILL_HELD = ("Voxling still holds the text the email held before this change: web.mail_draft with edit true and "
              "translate_to \"previous\" puts it back. ")
# After these the page holds something else than before, unless the change was undone.
_PASTED_WRONG = frozenset({"duplicate", "leftover", "other", "no_keys"})


def _left_wrong(hwnd: int, kind: str, out: dict[str, Any], held: Kept | None) -> None:
    """Note whether a change left the email wrong (a paste that came out wrong and could not be undone): the text it
    held before is then the one "the previous one" puts back, though the email shows neither text now."""
    key = (int(hwnd), kind)
    if out.get("state") in ("ok", "layout"):
        _BROKEN.pop(key, None)
    elif out.get("state") in _PASTED_WRONG and not out.get("undone") and held is not None:
        _BROKEN[key] = held
        out["held"] = True
        log.info("edit: the change stayed wrong on the page; the text from before is kept (%d kept)", len(_kept(hwnd, kind)))


def restore_body(ui: Any, hwnd: int, kind: str, asked: str, translating: bool = True) -> dict[str, Any] | None:
    """Put back a body this email held earlier in the conversation, straight from what Voxling kept: no file is read
    and no model is asked. ``asked``: one of ``RESTORE_WORDS`` (the text before the last change) or a language (the
    latest kept text in it: "bring back the English one"). ``translating``: the user's words ask for a translation,
    or are not known; False ("bring back the English one"): the text this one took the place of counts too when it is
    in that language, also when Voxling did not translate it itself. Returns ``put_body``'s result with "restored":
    True and the fields ``translate_body`` gives; None when nothing kept fits (a language is then translated to as
    usual).

    The user never loses a text this way. Only a text of this same email is put back (``Kept.draft``). An email that
    is not exactly as Voxling left it (the user wrote in it since) is not translated from what was kept: it is
    translated as it is now. And before an earlier text is put back over it, it is read and kept as it is now, so
    that "the previous one" brings the user's own changes back; when it cannot be read, nothing is changed."""
    back = " ".join(asked.casefold().split()) in RESTORE_WORDS
    kept = _kept(hwnd, kind)
    before = shown(ui, hwnd)
    nothing = {"state": "nothing_kept", "how": "", "body": before.body(), "undone": True}
    at = _current(kept, before) if kept and not before.empty else None
    now = kept[at] if at is not None else None
    whole = _all(before.lines)
    as_left = bool(now is not None and now.tail_html is not None and whole == _all(now.lines) + _all(
        mail_html.blocks(mail_html.read(now.tail_html))))
    # An email whose last change went wrong and could not be undone may show neither text, or the old words without
    # what stood under them: "the previous one" is then the text kept of it before that change, whatever it shows.
    broken = _BROKEN.get((int(hwnd), kind)) if back else None
    target = None
    if broken is not None:
        target = next((k for k in kept if k is broken), None) or next(
            (k for k in reversed(kept) if k.draft == broken.draft), None)
    if target is not None:
        now, as_left = None, False
    elif now is None:
        return nothing if back else None
    elif back:
        target = next((k for k in reversed(kept[:at]) if k.draft == now.draft), None)
        if target is None:
            return nothing
    else:
        code = _language_code(asked)
        if not code:
            return None
        if translating and not as_left:
            return None  # the user wrote in it since: it is translated as it is now, never from an older text
        if now.language == code:
            return {"state": "ok", "how": "same", "body": before.body(), "shown": before, "rtl": now.rtl, "subject": "",
                    "left": 0, "kept": [], "lines": now.lines, "restored": True}
        # Only the same text in that language: another text the email once held in it is no translation of this one.
        target = next((k for k in reversed(kept[:at] + kept[at + 1:])
                       if k.draft == now.draft and k.language == code and k.family == now.family), None)
        if target is None and not translating:
            before_it = next((k for k in reversed(kept[:at]) if k.draft == now.draft), None)
            if before_it is not None and before_it.language == code:
                target = before_it  # the text the job worker wrote this one over, in the language asked back
        if target is None:
            return None
    began = CLOCK()
    held, changed = now, False
    with _Clip(ui) as clip:
        if as_left:
            tail_html, old_html = str(now.tail_html), now.html + str(now.tail_html)
        elif before.empty:  # nothing to keep, and nothing left under it: with what stood under the text then
            tail_html, old_html = target.tail_html or "", ""
        else:
            # Not the text Voxling left, or what stands under it is not known: the email is read as it is now.
            root, made = _open_body(ui, hwnd, clip, before)
            if root is None:
                return {"state": "not_copied", "how": "", "body": before.body(), "undone": True}
            old_html = mail_html.write(root)
            head, tail = mail_html.split_tail(root)
            tail_html = mail_html.write(tail)
            lines = mail_html.blocks(head)
            if now is None or _all(lines) != _all(now.lines):
                # Kept before it is written over: the user's own words, or what a change that went wrong left.
                language = _language_of(lines)
                remember(hwnd, kind, mail_html.write(head), tail_html, _rtl_of(head), draft=target.draft,
                         subject=_subject_now(ui.elements(hwnd)), language=language, exact=not made,
                         family=now.family if now is not None and language == now.language else 0)
                last = _kept(hwnd, kind)[-1:]
                held, changed = (last[0] if last and last[0].draft == target.draft else held), now is not None
                if now is None and not _all(mail_html.blocks(tail)) and target.tail_html:
                    tail_html = target.tail_html  # the signature went with the wrong paste: it comes back too
        keep = [b for b in mail_html.blocks(mail_html.read(tail_html)) if _flat(b.text)]
        body = Body(target.html + tail_html, "\n".join(b.text for b in [*target.lines, *keep]), list(target.lines),
                    target.rtl, keep, written=False)
        out = put_body(ui, hwnd, clip, body, before, old_html=old_html)
    after = out.get("shown")
    if out["state"] == "layout" and after is not None and after.exact and _kinds(after.lines) == _kinds([*target.lines, *keep]):
        out["state"] = "ok"  # only the empty lines read differently from the HTML that was kept
    _left_wrong(hwnd, kind, out, held if held is not None else target)
    if out["state"] in ("ok", "layout"):
        remember(hwnd, kind, target.html, tail_html, target.rtl, draft=target.draft, subject=target.subject,
                 language=target.language, exact=target.exact, family=target.family)
        log.info("edit: an earlier body of the draft was put back in %.1f s (%s, %d kept%s)", CLOCK() - began,
                 "the one before" if back else "by its language", len(kept),
                 "; the email had been changed since, and that text was kept first" if changed else "")
    subject = target.subject if target.subject is not None and (now is None or target.subject != now.subject) else ""
    return {**out, "rtl": target.rtl, "subject": subject or "", "left": 0, "kept": keep, "lines": list(target.lines),
            "restored": True, "language": target.language, "changed_since": changed}


def _subject_now(elements: Iterable[Any]) -> str | None:
    found = _field(elements, SUBJECT_NAMES)
    return str(getattr(found[0], "value", "") or "").strip() if len(found) == 1 else None


def _subject_there(ui: Any, hwnd: int) -> str | None:
    """The subject of the open email, "" when its field is seen to be empty; None when it shows no such field (an
    answer in its thread) or one that cannot be read."""
    found = _field(ui.elements(hwnd), SUBJECT_NAMES)
    if len(found) != 1:
        return None
    value = getattr(found[0], "value", None)
    if value is None:
        try:
            value = ui.read_text(found[0])
        except Exception:  # noqa: BLE001 - not known: left as it is
            return None
    return " ".join(value.split()) if isinstance(value, str) else None


# window -> the subject Voxling took from a text and wrote into the empty field: undoing that change takes it out again.
_ADDED_SUBJECT: dict[int, str] = {}


def replace_body(ui: Any, hwnd: int, text: str, rtl: bool, kind: str = "") -> dict[str, Any]:
    """Make the open email's body exactly ``text`` (light Markdown), once, with the signature and any quoted message
    that were under it left as they were. Returns ``put_body``'s result, with "how": "same" when nothing had to
    change and "kept": the lines that stayed under the new text. ``kind`` (the mail service): the body it held and the
    new one are kept for the conversation (``remember``)."""
    elements = ui.elements(hwnd)
    found = _field(elements, BODY_NAMES)
    if len(found) != 1:
        return {"state": "not_found" if not found else "several", "how": "", "body": ""}
    before = shown(ui, hwnd, found[0])
    body = written_body(text, rtl)
    if body.judge(before, Shown([], before.exact)) == "ok":
        return {"state": "ok", "how": "same", "body": before.body(), "shown": before}
    tail_html: str | None = None
    made = False
    number = draft_of(hwnd, kind, before) if kind else 0
    held: Kept | None = None
    with _Clip(ui) as clip:
        root, made = _open_body(ui, hwnd, clip, before) if getattr(ui, "clipboard_html", None) is not None else (None, False)
        old_html = ""
        if root is not None:
            old_html = mail_html.write(root)
            head, tail = mail_html.split_tail(root)
            tail_html = mail_html.write(tail)
            keep = [b for b in mail_html.blocks(tail) if _flat(b.text)]
            if kind:
                remember(hwnd, kind, mail_html.write(head), tail_html, _rtl_of(head), draft=number,
                         subject=_subject_now(elements), exact=not made)
                held = next((k for k in reversed(_kept(hwnd, kind)) if k.draft == number), None)
            if keep:
                body.lines, body.keep = _without(body.lines, keep), keep
                if body.judge(before, Shown([], before.exact)) == "ok":
                    return {"state": "ok", "how": "same", "body": before.body(), "shown": before, "kept": keep}
                body.html = markup.to_html(body.lines, rtl) + tail_html
                body.text = markup.to_text(body.lines + [Block(markup.BLANK), *keep])
        out = put_body(ui, hwnd, clip, body, before, old_html=old_html)
    out["kept"] = body.keep
    if made:
        out["made_again"] = True
    if kind:
        _left_wrong(hwnd, kind, out, held)
    if kind and out["state"] in ("ok", "layout"):
        remember(hwnd, kind, markup.to_html(body.lines, rtl), tail_html, rtl, draft=number,
                 subject=_subject_now(elements))
    return out


def _rtl_of(node: Any) -> bool:
    from voxling.win.input import rtl_text

    return rtl_text(node.text())


def write_new_body(ui: Any, hwnd: int, text: str, rtl: bool, kind: str = "") -> dict[str, Any]:
    """Put ``text`` into a new email, above the signature the page put there. The page may take its body away for a
    moment while it loads: nothing was pasted then, so the body is waited for and written once more."""
    for again in (False, True):
        before = shown(ui, hwnd)
        body = written_body(text, rtl)
        body.keep = [b for b in before.lines if _flat(b.text)]
        with _Clip(ui) as clip:
            out = put_body(ui, hwnd, clip, body, before, start=True)
        if again or out["state"] != "no_body" or not _body_there(ui, hwnd):
            break
        log.info("edit: the body shows now; writing it")
    out["kept"] = body.keep
    if kind:
        _BROKEN.pop((int(hwnd), kind), None)
    if kind and out["state"] in ("ok", "layout"):
        # A new email: its texts are its own, whatever the window showed before (also the same words once more).
        remember(hwnd, kind, body.html, None if body.keep else "", rtl, draft=_new_draft())
    return out


# The running event loop, for the text model a skill asks while it works in its own thread.
_LOOP: ContextVar[Any] = ContextVar("voxling_webmail_loop", default=None)
# For the text model, in all: the first call and the one for the lines that came back wrong share it. With the reads
# and pastes around it (up to about 100 s when every one of them takes its whole time) a translation ends before the
# skill's own limit (``SKILL_TIMEOUT_S``), with a reason, and is not cut off by it.
TRANSLATE_WAIT_S = 120.0
MODEL_POLL_S = 0.25
_MODEL_UNTIL: ContextVar[float | None] = ContextVar("voxling_webmail_model_until", default=None)


def _translated(sources: list[str], ctx: SkillContext, language: str) -> list[str | None]:
    """``mail_translate.translate`` from the skill's thread. Its answer is waited for until ``_MODEL_UNTIL`` (on
    ``CLOCK``; ``TRANSLATE_WAIT_S`` from now when that is not set); then ``summarize.Unavailable`` is raised. The
    model's work is cancelled then, and also when the call is given up meanwhile (``GivenUp``)."""
    from concurrent.futures import TimeoutError as NotYet

    from . import mail_translate
    from .summarize import Unavailable

    loop = _LOOP.get()
    job = mail_translate.translate(sources, ctx, language)
    if loop is None:
        return asyncio.run(job)
    asked = asyncio.run_coroutine_threadsafe(job, loop)
    until = _MODEL_UNTIL.get()
    end = CLOCK() + TRANSLATE_WAIT_S if until is None else until
    while True:
        try:
            return asked.result(MODEL_POLL_S)
        except NotYet:
            pass
        if _over() or CLOCK() >= end:
            asked.cancel()
            _go_on("the text model answered")
            log.info("translate: the text model did not answer in time (%d lines)", len(sources))
            raise Unavailable("the text model did not answer in time")


def translate_body(ui: Any, hwnd: int, ctx: SkillContext, language: str, kind: str = "") -> dict[str, Any]:
    """The open email's subject and body in ``language``, whoever wrote it: each heading, paragraph and list point is
    translated in its place, so the layout, links and pictures stay, and so do the signature and a quoted message.
    The body then runs the way the language does. Returns ``put_body``'s result with "rtl", "subject" (the
    translated subject, or "") and "left" (lines that could not be translated and stayed as they were)."""
    from voxling.win.input import rtl_text

    from .summarize import Unavailable

    before = shown(ui, hwnd)
    if before.empty:
        return {"state": "empty", "how": "", "body": ""}
    began = CLOCK()
    # The subject is read with the body, before the copy: after it the whole page would be read once more for this.
    field_ = _field(ui.elements(hwnd), SUBJECT_NAMES)
    subject = str(getattr(field_[0], "value", "") or "").strip() if len(field_) == 1 else ""
    with _Clip(ui) as clip:  # the user has their clipboard back while the model works
        root, rebuilt = _open_body(ui, hwnd, clip, before)
    if root is None:
        return {"state": "not_copied", "how": "", "body": before.body(), "undone": True}
    read_s = CLOCK() - began
    old_html = mail_html.write(root)
    head, tail = mail_html.split_tail(root)
    old_head, old_tail, old_rtl = mail_html.write(head), mail_html.write(tail), _rtl_of(head)
    found = mail_html.pieces(head)
    asked = CLOCK()
    budget = _MODEL_UNTIL.set(asked + TRANSLATE_WAIT_S)  # for both calls together
    try:
        got = _translated([p.source for p in found] + ([subject] if subject else []), ctx, language)
        done = [p.made(t) if t else None for p, t in zip(found, got)]
        # A line whose marks came back wrong: its strings one by one, which cannot lose a link.
        retry = [t for p, made, text in zip(found, done, got) if made is None and text for t in p.texts()]
        single = _translated([t.source for t in retry], ctx, language) if retry else []
    except Unavailable as exc:
        return {"state": "no_model", "how": "", "why": str(exc), "body": before.body()}
    finally:
        _MODEL_UNTIL.reset(budget)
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
    model_s = CLOCK() - asked
    if shown(ui, hwnd) != before:
        return {"state": "moved", "how": "", "body": shown(ui, hwnd).body()}
    wrote = CLOCK()
    number, held = 0, None
    if kind:
        # Kept before the new text is written over it: a paste that comes out wrong and cannot be undone must not
        # cost the user the text (24 Dec 2026: it was kept only after a paste that worked).
        number = draft_of(hwnd, kind, before)
        remember(hwnd, kind, old_head, old_tail, old_rtl, draft=number, subject=subject or None, exact=not rebuilt)
        held = next((k for k in reversed(_kept(hwnd, kind)) if k.draft == number), None)
    with _Clip(ui) as clip:
        out = put_body(ui, hwnd, clip, body, before, old_html=old_html)
    if kind:
        _left_wrong(hwnd, kind, out, held)
    log.info("translate: %d lines; reading the email %.1f s, the model %.1f s, writing it back %.1f s%s", len(found),
             read_s, model_s, CLOCK() - wrote, "; made again from the page (not copied)" if rebuilt else "")
    after = out.get("shown")
    if out["state"] == "layout" and before.exact and after.exact and _kinds(after.lines) == _kinds(before.lines) and (
            any(b.kind == markup.BLANK for b in after.lines) or not any(b.kind == markup.BLANK for b in before.lines)):
        # Every word is there, once and in order, and the page shows it line for line as it showed the text before: only the
        # copied HTML tells its empty lines in another way than the page does (23 Dec 2026: a translation called not confirmed).
        out["state"] = "ok"
    new_subject = (got[len(found)] or "") if subject and len(got) > len(found) else ""
    if kind and out["state"] in ("ok", "layout"):
        remember(hwnd, kind, mail_html.write(head), mail_html.write(tail), rtl, draft=number,
                 subject=new_subject.strip() or subject or None, language=_language_code(language), exact=not rebuilt,
                 translated=True)
    return {**out, "rtl": rtl, "subject": new_subject.strip(), "left": left, "kept": keep, "lines": lines,
            "made_again": rebuilt, "model_s": round(model_s, 1)}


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
        _go_on("turning the body")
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


def _kept_rtl(hwnd: int, kind: str, default: bool) -> bool:
    kept = _kept(hwnd, kind)
    return kept[-1].rtl if kept else default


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
    if outcome.get("held"):
        said += STILL_HELD
    return said + ("Never paste or type into the body with act to fix it (that adds another copy). Tell the user, or "
                   "call web.mail_draft with edit true and the COMPLETE body once more. ")


MADE_AGAIN = ("The email could not be copied with its formatting, so Voxling wrote it again from the text the page "
              "shows: headings, lists, links and bold words are kept; pictures, tables, colours and text sizes in the "
              "text are not. Tell the user that in one sentence. ")
LEFT_ALONE = (" An email that was already open in the browser before Voxling opened its own is still open: Voxling "
              "left that one as it is.")
KEPT_NOTE = ("Voxling keeps the text this draft held before: to bring it back, call web.mail_draft with edit true and "
             "translate_to \"previous\" (or the language it was in). That pastes it back at once: do not read a file "
             "or write the text again for it. ")


def _restored_said(outcome: dict[str, Any], asked: str) -> str:
    if outcome.get("how") == "same":
        return f"The body is already in {asked}: Voxling changed nothing. "
    return ("Voxling put back the text this draft held earlier, from what it kept of the draft (no translation, no "
            "file): its headings, lists, links and the signature are as they were. ")


def _translated_said(outcome: dict[str, Any], language: str) -> str:
    left = int(outcome.get("left") or 0)
    said = (f"Voxling translated the body to {language} itself, line by line: headings, lists, links and the signature "
            "stay as they were. ") + (MADE_AGAIN if outcome.get("made_again") else "")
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


def read_compose(ui: Any, hwnd: int, kind: str, direction: bool = True, seen: list[Any] | None = None) -> dict[str, Any]:
    """What the open email shows: recipients, subject, the whole body with its headings and lists as light Markdown
    (cut at ``BODY_READ_MAX``), the files it shows as attached and the body's direction. Read through UI Automation;
    nothing is changed. ``seen``: the body as it was read (a ``Shown``) is added to it, for a caller that needs it too."""
    elements = ui.elements(hwnd)
    out: dict[str, Any] = {"service": SERVICES[kind][0]}
    for key in ("to", "cc", "bcc"):
        found = _field(elements, RECIPIENT_NAMES[key])
        value = text_in(found[0]) if len(found) == 1 else ""
        if value or key == "to":
            out[key] = value
    # Addresses Gmail and Outlook show as chips beside the To box (the box itself is then empty). Not the account's
    # own button or the sender's line above it.
    own, line = own_addresses(elements), to_line(elements)
    chips = [a for e in elements if getattr(e, "role", "") in ("option", "listitem", "button")
             and not sender_own(e, own, line)
             for a in _ADDRESS.findall(str(getattr(e, "name", "") or ""))]
    if chips:
        out["recipients_shown"] = list(dict.fromkeys(chips))[:20]
    subject = _field(elements, SUBJECT_NAMES)
    out["subject"] = str(getattr(subject[0], "value", "") or "") if len(subject) == 1 else ""
    bodies = _field(elements, BODY_NAMES)
    if len(bodies) == 1:
        body = shown(ui, hwnd, bodies[0])  # found a moment ago: its lines are read where it stands
        if seen is not None:
            seen.append(body)
        text = body.body().strip("\n")
        out["body"] = text[:BODY_READ_MAX]
        if len(text) > BODY_READ_MAX:
            out["body_truncated"] = True
        if text.strip() and direction:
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
    _go_on(f"setting the {what}")
    outcome = ui.act(found[0], "set_value", text)
    again = _field(ui.elements(hwnd), names)
    value = getattr(again[0], "value", None) if len(again) == 1 else None
    if not text and value is not None and not value.strip():
        return "ok"  # emptied, as asked
    if value is not None and _flat(text)[:200] and _flat(text)[:200] in _flat(value):
        return "ok"  # the page shows it (Chromium joins a body's lines: compared without white space)
    if value is not None and (value == before or not getattr(outcome, "ok", False)):
        log.info("edit: the %s did not take the text", what)
        return "not_taken"
    return "unchecked"


# "Translate" in the languages Voxling speaks (after ``_plain_words``).
_TRANSLATE_ASKED = re.compile(r"\btranslat|\btraduc|\btraduz|\btradui|\bvertaal|\bvertal|ترجم")
_RTL_LANGUAGES = frozenset({"ar", "fa", "ur", "he"})


def _says_translate(request: str) -> str:
    """The request without vowel marks when it asks for a translation, else ""."""
    text = "".join(c for c in str(request or "").casefold() if not "\u064b" <= c <= "\u0652")
    return text if _TRANSLATE_ASKED.search(text) else ""


def _translation_asked(request: str) -> str:
    """The right-to-left language the user asked for a translation into, by name ("" for none): "translate this
    email to Arabic and make it right to left"."""
    from voxling.brain.live.prompt import LANGUAGE_NAMES, languages_in

    text = _says_translate(request)
    if not text:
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
        ui = _Page(ui)
        found = _compose_window(ui, service, app, change=True)
        if found is None:
            result = _fail(NO_DRAFT_OPEN)
            result.summary = ("Not changed: the email Voxling opened is not open in a browser window any more (or it "
                              "is still loading). No new email was opened. Ask the user whether it is still open, or "
                              "whether to open a new one.") + (LEFT_ALONE if _left_alone[0] else "")
            result.data = {"reason": "no_compose", "edit": True}
            if _left_alone[0]:
                result.data["other_email_left_alone"] = True
            return result
        hwnd, kind = found
        name = SERVICES[kind][0]
        if len(_field(ui.elements(hwnd), BODY_NAMES)) > 1:
            raise MailRefused("several_compose", SEVERAL_COMPOSE)
        given = kept_subject = ""
        if subject is not None or args.get("body") is not None:
            # An email that has a subject ("Re: ..." too), or that shows no subject field (a reply in its thread),
            # keeps it unless the user asked for another; one without a subject gets one with its text.
            there = _subject_there(ui, hwnd)
            sent = subject
            if sent == "" and args.get("translate_to") == PREVIOUS:  # the undo of a change that added a subject
                subject = "" if there and there == _ADDED_SUBJECT.get(hwnd) else None
            else:
                subject, given = mail_subject.for_edit(args, ctx, there)
                if sent is not None and subject is None and not args.get("translate_to") and _flat(sent) != _flat(there or ""):
                    kept_subject = mail_subject.kept_note(there)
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
            outcome = replace_body(ui, hwnd, new_body, bool(want), kind)
            lines = markup.parse(new_body)
        elif language:
            fields.append(("body", BODY_NAMES, language))
            # A text this draft held before (the one before the last change, or the one in that language) is put
            # back as it was kept: one paste, no model. Anything else is translated.
            said = str((list(getattr(ctx, "lines", ()) or ()) or [getattr(ctx, "request", "")])[-1] or "")
            outcome = (restore_body(ui, hwnd, kind, language, translating=not said.strip() or bool(_says_translate(said)))
                       or translate_body(ui, hwnd, ctx, language, kind))
            lines = outcome.get("lines") or []
            want = bool(outcome.get("rtl")) if outcome.get("rtl") is not None else want
        layout = outcome.get("state") == "layout"
        if outcome.get("state") in ("ok", "layout"):
            done.append("body")
            body_note = _layout_said(outcome, lines) if layout else _body_put_said(outcome)
            if new_body is not None and outcome.get("made_again"):
                body_note += MADE_AGAIN.replace("wrote it again", "wrote what stood under the new text again")
            if outcome.get("restored"):
                body_note = _restored_said(outcome, language) + ("" if outcome.get("how") == "same" else body_note)
                body_note += CHANGED_SINCE if outcome.get("changed_since") else ""
            elif new_body is None:
                body_note = _translated_said(outcome, language) + body_note
            if outcome.get("how") != "same" and _kept_before(hwnd, kind):
                body_note += KEPT_NOTE
            if new_body is None:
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
        if given and "subject" in done + unchecked:
            summary += mail_subject.note(given)
            _ADDED_SUBJECT[hwnd] = given
        summary += kept_subject
        data: dict[str, Any] = {"service": name, "edit": True, "changed": done, "unchecked": unchecked,
                                "not_changed": failed}
        if outcome.get("how"):
            data["body_how"] = "restored" if outcome.get("restored") and outcome["how"] == "paste" else outcome["how"]
        verified: bool | None = bool(done) and not unchecked and not failed
        if layout and not _proven(outcome, lines) or outcome.get("left"):  # the direction is read by itself, below
            verified = None if verified else verified
        # Left to right only when that is what was asked, or what the language of a translation runs.
        turn = "body" not in failed and bool(want or (want is False and (outcome.get("rtl") is False
                                                                        or not (fields or files))))
        if turn:
            pasted = outcome.get("state") in ("ok", "layout") and outcome.get("how") == "paste"
            state, reason = set_direction(ui, hwnd, kind, rtl=bool(want), pasted=pasted, keep=outcome.get("kept") or ())
            if pasted and state in ("rtl", "ltr") and (state == "rtl") != _kept_rtl(hwnd, kind, state == "rtl"):
                _kept(hwnd, kind)[-1].rtl = state == "rtl"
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
            attached = _attach_all(ui, hwnd, kind, files, mouse=mouse, app=app or _app_of(ui, hwnd),
                                   settled=outcome.get("state") in ("ok", "layout"), loaded=True)
            summary += attached.summary + " "
            data.update({k: v for k, v in attached.data.items() if k != "service"})
            attached_ok = attached.ok
            if not attached.ok:
                verified = False
            elif not fields and not turn:
                verified = True
        data["email"] = read_compose(ui, hwnd, kind, direction=False)
        if "direction" in data:
            data["email"]["direction"] = data["direction"]
        summary += "Not sent: the draft stays for the user. data.email is what the email shows now."
        # "Undo that" puts back the text the draft held before, from what was kept of it (one paste, no model): when
        # this call changed the body and nothing that would not come back with it.
        back = None
        if (outcome.get("state") in ("ok", "layout") and outcome.get("how") == "paste" and _kept_before(hwnd, kind)
                and all(what == "body" or given and what == "subject" for what, _names, _text in fields) and not files):
            back = [{"skill": "web.mail_draft", "args": {"edit": True, "service": kind, "translate_to": PREVIOUS,
                                                         **({"subject": ""} if given else {})}}]
    ok = not failed and attached_ok
    if not fields and not files and not turn:
        ok, summary = False, "Nothing to change: give the new body, translate_to, subject, recipients, files or rtl."
    result = SkillResult(ok, summary, data, None if ok else marked(EDIT_NOT_TAKEN), verified=verified,
                         seen="the open email shows the change" if verified else "", undo=back if ok else None)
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


def service_of_window(ui: Any, hwnd: int) -> str:
    """gmail | outlook | "" for the browser window ``hwnd``."""
    try:
        return next((service_of(str(getattr(w, "title", "") or "")) for w in ui.windows() if int(w.hwnd) == int(hwnd)), "")
    except Exception:  # noqa: BLE001 - only for keeping the body
        return ""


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
        outcome = write_new_body(ui, hwnd, text, bool(_rtl_wanted(args)), service_of_window(ui, hwnd))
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
    given = mail_subject.missing(args, ctx)
    if given:
        args = {**args, "subject": given}
        saved += mail_subject.note(given)
    want_rtl = _rtl_wanted(args)
    service = str(args.get("service") or GMAIL)
    if service not in SERVICES:
        raise MailRefused("unknown_service", N_("Voxling writes web emails in Gmail or Outlook on the web."))
    url, later = compose_plan(service, args)
    files = _files(args, ctx)
    if files and private.local_only():
        raise MailRefused("private_upload", PRIVATE_UPLOAD)
    choice = pick_browser(args, ctx, url, "web.mail_draft")
    name = SERVICES[service][0]
    app = choice.browser.key if choice.browser is not None else browsers.default_key()
    waits = bool(files or later or want_rtl)  # there is more to do on the page than to read it
    with MAIL_UI() as ui:
        ui = _Page(ui)
        # The emails that are open already are looked at before the browser gets the address: none of them is the
        # new one, whichever window comes first afterwards.
        before = open_before(ui, service, app)
        ok, detail = browsers.launch(choice.browser, url)
        if not ok:
            raise MailRefused("launch_failed", fmt("Could not open {what}: {detail}", what=marked(N_("a new email")),
                                                   detail=detail or "unknown error"))
        where = opened_in(choice)
        data: dict[str, Any] = {"service": name}
        if choice.browser is not None:
            data["browser"] = choice.browser.label
        opened = saved + f"Opened a new {name} email{where}. "
        # The new email is read back at the end: a browser that took the address is not yet an email on the screen
        # (20 Dec: the call came back in 0.03 s, and nothing said what the email held).
        found = _wait(lambda: _new_compose(ui, service, app, before), COMPOSE_WAIT_S if waits else DRAFT_SEEN_S,
                      leave="the new email showed")
        if not found:
            if _left_alone[0]:
                opened += LEFT_ALONE.strip() + " "
                data["other_email_left_alone"] = True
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
        if "body" in later:
            _body_there(ui, hwnd)
        if later or want_rtl:
            # A body is read back after it is written, and written again when the page was not ready: shorter looks.
            settle(ui, hwnd, step=SETTLE_STEP_S / 2 if "body" in later else SETTLE_STEP_S)
        if later:
            said, outcome, missing = _fill_later(ui, hwnd, args, later)
        if want_rtl and "body" not in missing:
            pasted = outcome.get("how") == "paste"
            state, reason = set_direction(ui, hwnd, kind, pasted=pasted, keep=outcome.get("kept") or ())
            data["direction"] = state
            if reason:
                data["direction_reason"] = reason
            said += rtl_summary(state, reason, kind)
        result = _attach_all(ui, hwnd, kind, files, "", mouse=mouse, app=app,
                             settled=outcome.get("state") in ("ok", "layout")) if files else SkillResult(True, "", {})
        # The body's direction is read where it was asked for (above): reading it scrolls a long email through.
        def read() -> tuple[dict[str, Any], Shown]:
            seen: list[Shown] = []
            shows = read_compose(ui, hwnd, kind, direction=False, seen=seen)
            return shows, seen[0] if seen else shown(ui, hwnd)  # the body is read once (5.7 s for this on 24 Dec)

        shows, body = read()
        if _draft_misses(args, shows, body):  # the page may still be filling it in
            _wait(lambda: not _draft_misses(args, *read()), SETTLE_S, leave="the email showed its fields")
            shows, body = read()
        if "direction" in data:
            shows["direction"] = data["direction"]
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
        ui = _Page(ui)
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
        import threading

        mouse = _mouse_asker(ctx, asyncio.get_running_loop())
        _LOOP.set(asyncio.get_running_loop())
        given_up = threading.Event()
        _GIVEN_UP.set(given_up)  # the skill's thread gets a copy of this context
        passed: list[str] = []
        _PASSED.set(passed)
        try:
            result = None
            if name == "web.mail_draft":
                result = await _outlook_on_this_pc(args, ctx)
            if result is None:
                result = await asyncio.to_thread(fn, args, ctx, mouse)
        except asyncio.CancelledError:
            # The runner's time limit, or the user's "stop": the thread cannot be ended from here, so it is told, and
            # ends before its next change of the page (24 Dec 2026: it went on and pasted after the job was over).
            given_up.set()
            log.info("%s: given up while its thread was at work; the thread ends before its next change", name)
            raise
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
        if passed and name != "web.mail_read":
            result.summary = (result.summary or "") + PASSED_OVER
            result.data = {**(result.data or {}), "other_email_left_alone": True}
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
    a = access.current()
    if not ready or (a is not None and a.refusal("outlook")):  # not in a blocked Outlook: on the web, as asked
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
_ADDRESS_LIST = {"type": "array", "items": {"type": "string", "minLength": 2, "maxLength": 254}, "maxItems": 20}
# Who it is for: an address, or a name as it was said, which ``recipients`` looks up in the user's people list.
_TO_LIST = {**_ADDRESS_LIST, "description": "Addresses, or names as the user said them (\"Sara\"): Voxling takes a name's address from the user's people list. Never an address you made up."}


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
        "to": _TO_LIST, "cc": _ADDRESS_LIST, "bcc": _ADDRESS_LIST,
        "subject": {"type": "string", "maxLength": 300, "description": mail_subject.FIELD_EDIT},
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
                         "description": "With edit, no body: the open email in this language; layout, links and "
                                        "signature stay. \"previous\": the text it held before, back at once."},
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


def _mail_programs(args: dict[str, Any], ctx: SkillContext) -> list[str]:
    """Where a web email is written or read, for the user's rules (Settings > Apps)."""
    service = str(args.get("service") or GMAIL)
    a = access.current()
    if service == OUTLOOK and not args.get("on_the_web") and OUTLOOK_DESKTOP() and (
            a is None or a.level("outlook") not in (access.BLOCK, access.HIDE)):
        return ["outlook"]  # the draft goes to Outlook on this PC (``_outlook_on_this_pc``)
    if args.get("edit"):
        return app_rules.reads_in()
    return app_rules.opens_in(args, ctx, "outlook.office.com" if service == OUTLOOK else "mail.google.com")


app_rules.judge_by("web.mail_draft", _mail_programs)

from . import recipients  # noqa: E402 - after the skill it serves is registered

recipients.serve("web.mail_draft")  # "email Sara": her address from the user's people list
app_rules.judge_by("web.mail_attach", lambda args, ctx: app_rules.reads_in())
app_rules.judge_by("web.mail_read", lambda args, ctx: app_rules.reads_in())
