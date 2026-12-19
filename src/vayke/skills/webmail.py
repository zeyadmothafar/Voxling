"""New emails in Gmail or Outlook on the web, with files attached, in the user's browser. Never sent.

* ``web.mail_draft`` opens the service's own compose page (``mail.google.com/mail/?view=cm`` or Outlook's
  ``deeplink/compose``) with to, cc, bcc, subject and body filled in, in the browser ``vayke.skills.browsers``
  picks (named, else the user's browser for web tasks, else the default; asked when it is not clear which
  one is signed in). With ``attachments`` it then attaches them the way ``web.mail_attach`` does.
* ``web.mail_attach`` attaches files to the new email already open in a browser window.

Attaching never uses the real mouse or keyboard. Through UI Automation the compose window's attach
button is invoked (Outlook: then its "Browse this computer" item). The Windows file dialog that opens is
found by its window class (``#32770``, owned by that browser window, or of the same process) and by its own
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

from vayke.core.safety import PATH_IN_MAIL_FIELD, looks_like_path
from vayke.core.text import N_, fmt, join, marked

from . import browsers
from .base import FunctionSkill, SkillContext, SkillResult, register
from .web import (BROWSER_PARAMS, URL_MAX, AskBrowser, Refused, _addresses, _fail, opened_in, pick_browser)

log = logging.getLogger("vayke.skills.webmail")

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
DIALOG_WAIT_S = 12.0  # the file dialog appearing after the attach button (Chrome starts a helper process for it)
DIALOG_CLOSE_S = 8.0  # the file dialog closing after Open
CHIP_WAIT_S = 30.0  # the attachment chip appearing (the upload starts)
STEP_S = 0.4
SKILL_TIMEOUT_S = 150.0

NO_COMPOSE = N_("Vayke did not find a new email open in Gmail or Outlook on the web. Open a new email first, "
                "or ask Vayke to write one.")
NO_ATTACH_BUTTON = N_("Vayke could not find the attach button in the new email.")
ATTACH_BUTTON_FAILED = N_("The attach button in the new email did not respond.")
SEVERAL_COMPOSE = N_("More than one email is being written in that window. Close the others, or attach the file "
                     "yourself.")
NO_DIALOG = N_("The window for choosing a file did not open.")
NO_FILE_BOX = N_("Vayke could not fill in the window for choosing a file, so it closed it.")
FILE_NOT_TAKEN = N_("The window for choosing a file did not take the file, so Vayke closed it.")
NOT_SEEN = N_("The new email does not show the file as attached.")
COMPOSE_NOT_READY = N_("The new email opened, but Vayke did not find it ready in the browser. If it asks you to "
                       "sign in, sign in first.")
NOT_ATTACHED = N_('"{name}" is not attached. The email is open and not sent: drag the file into it, or ask Vayke '
                  "to show the file in its folder.")
NOT_A_FILE = N_('"{name}" is not a file Vayke can find. Give its full path.')
TOO_BIG = N_('"{name}" is larger than 25 MB, too big to attach to an email. Share it from OneDrive or Google '
             "Drive instead.")
TOO_MANY = N_("Vayke attaches at most 10 files to one email.")
PRIVATE_UPLOAD = N_("This conversation stays on this PC, so Vayke does not upload files to a web mail service.")

# What the model reads for each reason attaching failed (English; the user sees the translated message).
_REASONS: dict[str, str] = {
    "no_compose": "no new Gmail or Outlook-on-the-web email with an attach button was found in a browser window",
    "no_attach_button": "the attach button was not found in the new email",
    "attach_button_failed": "the attach button did not respond",
    "several_compose": "more than one email is being written in that window",
    "no_dialog": "the Windows window for choosing a file did not open",
    "no_file_box": "the file name could not be filled in the Windows window for choosing a file (it was closed)",
    "file_not_taken": "the Windows window for choosing a file did not take the file (it was closed)",
    "not_seen": "the file window took the file, but the email does not show it as attached",
    "compose_not_ready": "the new email did not show up ready in the browser (still loading, or a sign-in page)",
}


class AttachFailed(Refused):
    """Attaching failed; ``code`` says why (a key of ``_REASONS``)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------- the Windows file dialog (Win32)

WM_SETTEXT, WM_GETTEXT, WM_GETTEXTLENGTH, WM_CLOSE, WM_COMMAND = 0x000C, 0x000D, 0x000E, 0x0010, 0x0111
SMTO_ABORTIFHUNG = 0x0002
GW_OWNER, GA_ROOTOWNER = 4, 3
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


def _cancel_dialog_windows(dialog: int) -> None:
    """Close what the dialog shows on top (a "file not found" message) and cancel it."""
    if sys.platform != "win32":
        return
    u = _user32()
    popups: list[int] = []

    def visit(h: int, _lparam: int) -> bool:
        owner = u.GetWindow(h, GW_OWNER)
        if owner and int(owner) == int(dialog) and u.IsWindowVisible(h):
            popups.append(int(h))
        return True

    u.EnumWindows(u.EnumWindowsProc(visit), 0)
    for h in popups:
        u.PostMessageW(h, WM_CLOSE, 0, 0)
    if popups:
        time.sleep(0.3)
    parts = _dialog_parts_windows(dialog)
    u.PostMessageW(dialog, WM_COMMAND, CANCEL_ID, parts[2] if parts else 0)


class MailUI:
    """Every screen call the web mail skills make: UI Automation for the browser (an element's ref only works
    in the session that found it), window messages for the Windows file dialog. Tests replace ``MAIL_UI``
    with a stand-in."""

    def __enter__(self) -> "MailUI":
        from vayke.win.uia import UIAElements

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


def attach_one(ui: Any, hwnd: int, service: str, path: Path) -> None:
    """Attach ``path`` to the new email in window ``hwnd``. Returns once the email shows the attachment chip;
    raises ``AttachFailed`` saying why otherwise (a file dialog it opened is then cancelled)."""
    for stale in ui.file_dialogs(hwnd):
        # A file dialog already open in this browser (an earlier try, a click): nobody filled it in, it
        # blocks the window, and which page opened it is unknown, so the path never goes into it.
        log.info("cancelling a file dialog that was already open")
        _cancel(ui, stale)
    if ui.file_dialogs(hwnd):
        _wait(lambda: not ui.file_dialogs(hwnd), DIALOG_CLOSE_S)
    elements = ui.elements(hwnd)
    controls = attach_controls(elements, service)
    if not controls:
        raise AttachFailed("no_attach_button", NO_ATTACH_BUTTON)
    if len(controls) > 1:
        raise AttachFailed("several_compose", SEVERAL_COMPOSE)
    before = chip_count(elements, path.name)
    result = ui.act(controls[0], "invoke")
    if not getattr(result, "ok", False):
        raise AttachFailed("attach_button_failed", ATTACH_BUTTON_FAILED)

    def dialog_or_menu() -> Any:
        dialogs = ui.file_dialogs(hwnd)
        if dialogs:
            return ("dialog", dialogs[0])
        if service != GMAIL:  # Outlook: the button opens a menu first
            item = _browse_item(ui.elements(hwnd))
            if item is not None:
                return ("menu", item)
        return None

    found = _wait(dialog_or_menu, DIALOG_WAIT_S)
    if found and found[0] == "menu":
        if not getattr(ui.act(found[1], "invoke"), "ok", False):
            raise AttachFailed("no_dialog", NO_DIALOG)
        dialogs = _wait(lambda: ui.file_dialogs(hwnd), DIALOG_WAIT_S)
        found = ("dialog", dialogs[0]) if dialogs else None
    if not found:
        raise AttachFailed("no_dialog", NO_DIALOG)
    dialog = found[1]
    if not ui.fill_file_name(dialog, str(path)):
        _cancel(ui, dialog)
        raise AttachFailed("no_file_box", NO_FILE_BOX)
    if not ui.press_open(dialog):
        _cancel(ui, dialog)
        raise AttachFailed("file_not_taken", FILE_NOT_TAKEN)
    if not _wait(lambda: dialog not in ui.file_dialogs(hwnd), DIALOG_CLOSE_S):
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
        raise Refused(TOO_MANY)
    out: list[Path] = []
    for raw in raws:
        text = str(raw or "").strip()
        if not text:
            continue
        try:
            p = ctx.find_existing(text)
        except (ValueError, OSError):
            raise Refused(fmt(NOT_A_FILE, name=Path(text).name[:80])) from None
        if not p.is_file():
            raise Refused(fmt(NOT_A_FILE, name=Path(text).name[:80]))
        if p.stat().st_size > MAX_BYTES:
            raise Refused(fmt(TOO_BIG, name=p.name[:80]))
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


def _attach_all(ui: Any, hwnd: int, service: str, files: list[Path], opened: str = "",
                where: str = "") -> SkillResult:
    seen: list[str] = []
    name = SERVICES[service][0]
    for i, path in enumerate(files):
        try:
            attach_one(ui, hwnd, service, path)
        except AttachFailed as exc:
            return _not_attached(name, path, exc, seen, files[i + 1:], opened)
        seen.append(path.name)
    result = _attached(name, seen, where)
    if opened:
        result.summary = opened + result.summary
    return result


# --------------------------------------------------------------------------- web.mail_attach


def _mail_attach(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from vayke.core import private

    if private.local_only():
        raise Refused(PRIVATE_UPLOAD)
    files = _files(args, ctx)
    if not files:
        raise Refused(N_("Say which file to attach."))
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
        return _attach_all(ui, hwnd, kind, files)


# --------------------------------------------------------------------------- web.mail_draft


def _no_path(value: str, field: str) -> None:
    if looks_like_path(value):
        log.info("refused a file path in the %s of a web email", field)
        raise Refused(PATH_IN_MAIL_FIELD)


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
        raise Refused(N_("The subject cannot have line breaks."))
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
        raise Refused(N_("The email is too long to open this way; shorten the text, or ask for an Outlook draft "
                         "on this PC."))
    return url


def _mail_draft(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from vayke.core import private

    service = str(args.get("service") or GMAIL)
    if service not in SERVICES:
        raise Refused(N_("Vayke writes web emails in Gmail or Outlook on the web."))
    url = compose_url(service, args)
    files = _files(args, ctx)
    if files and private.local_only():
        raise Refused(PRIVATE_UPLOAD)
    choice = pick_browser(args, ctx, url, "web.mail_draft")
    ok, detail = browsers.launch(choice.browser, url)
    if not ok:
        raise Refused(fmt("Could not open {what}: {detail}", what=marked(N_("a new email")),
                          detail=detail or "unknown error"))
    name = SERVICES[service][0]
    where = opened_in(choice)
    data: dict[str, Any] = {"service": name}
    if choice.browser is not None:
        data["browser"] = choice.browser.label
    if not files:
        return SkillResult(True, f"Opened a new {name} email{where} with the fields filled in. Not sent: the draft "
                           "stays for the user.", data)
    opened = f"Opened a new {name} email{where} with the fields filled in. "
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
            result = _attach_all(ui, hwnd, kind, files, opened)
    result.data = {**data, **result.data}
    return result


# --------------------------------------------------------------------------- registration


def _run(name: str, fn: Callable[[dict[str, Any], SkillContext], SkillResult]):
    async def do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
        try:
            result = await asyncio.to_thread(fn, args, ctx)
        except AskBrowser as exc:
            result = exc.result()
        except AttachFailed as exc:
            result = _fail(exc.message)
            result.summary = f"Could not attach: {_REASONS.get(exc.code, exc.code)}."
            result.data = {"reason": exc.code}
        except Refused as exc:
            result = _fail(exc.message)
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


async def _prepare(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    from .office import _prepare_sources

    return await _prepare_sources(args, ctx)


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
          "description": "Full paths of the files to attach."}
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
