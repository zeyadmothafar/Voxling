"""New emails in Gmail or Outlook on the web, with files attached, in the user's browser. Never sent.

* ``web.mail_draft`` opens the service's own compose page (``mail.google.com/mail/?view=cm`` or Outlook's
  ``deeplink/compose``) with to, cc, bcc, subject and body filled in, in the browser ``vayke.skills.browsers``
  picks (named, else the user's browser for web tasks, else the default; asked when it is not clear which
  one is signed in). With ``attachments`` it then attaches them the way ``web.mail_attach`` does.
* ``web.mail_attach`` attaches files to the new email already open in a browser window.

Attaching never uses the real mouse or keyboard. Through UI Automation: the compose window's attach
button is invoked (Outlook: then its "Browse this computer" item), the Windows file dialog that opens is
found (a ``#32770`` window of the browser), its file-name box (``1148``) gets the file's full path, and
its Open button (``1``) is invoked. Then the read-back: the compose window must show one more control
named after the file (the attachment chip) than before; only then is the attachment ``verified``. A
dialog that does not take the file is cancelled, never left open.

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

from vayke.core.text import N_, fmt, marked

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
_FILE_NAME_LABEL = re.compile(r"file ?name|nom du fichier|nombre(?: de archivo)?|bestandsnaam|dateiname|اسم الملف",
                              re.I)
_OPEN_LABELS = ("open", "ouvrir", "abrir", "openen", "öffnen", "فتح")
_CANCEL_LABELS = ("cancel", "annuler", "cancelar", "annuleren", "abbrechen", "إلغاء", "إلغاء الأمر")

MAX_FILES = 10
MAX_BYTES = 25 * 1024 * 1024  # Gmail's and Outlook's limit for a file attached to one email
ELEMENT_LIMIT = 500  # a mail page has many controls; the attach button and chips must be in the table
COMPOSE_WAIT_S = 30.0  # the compose page loading after the browser opens it
DIALOG_WAIT_S = 8.0  # the file dialog appearing after the attach button
DIALOG_CLOSE_S = 6.0  # the file dialog closing after Open
CHIP_WAIT_S = 30.0  # the attachment chip appearing (the upload starts)
STEP_S = 0.4
SKILL_TIMEOUT_S = 150.0

NO_COMPOSE = N_("Vayke did not find a new email open in Gmail or Outlook on the web. Open a new email first, "
                "or ask Vayke to write one.")
NO_ATTACH_BUTTON = N_("Vayke could not find the attach button in the new email.")
SEVERAL_COMPOSE = N_("More than one email is being written in that window. Close the others, or attach the file "
                     "yourself.")
NO_DIALOG = N_("The window for choosing a file did not open.")
NO_FILE_BOX = N_("Vayke could not fill in the window for choosing a file, so it closed it.")
FILE_NOT_TAKEN = N_("The window for choosing a file did not take the file, so Vayke closed it.")
NOT_A_FILE = N_('"{name}" is not a file Vayke can find. Give its full path.')
TOO_BIG = N_('"{name}" is larger than 25 MB, too big to attach to an email. Share it from OneDrive or Google '
             "Drive instead.")
TOO_MANY = N_("Vayke attaches at most 10 files to one email.")
PRIVATE_UPLOAD = N_("This conversation stays on this PC, so Vayke does not upload files to a web mail service.")


# --------------------------------------------------------------------------- the screen (UI Automation)


def _file_dialogs_windows(hwnd: int) -> list[int]:
    """Visible file dialogs (``#32770``) that belong to the browser window ``hwnd``: owned by it, or
    by the same process."""
    if sys.platform != "win32":
        return []
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [proc, wintypes.LPARAM]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    target = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(target))
    found: list[int] = []
    buf = ctypes.create_unicode_buffer(64)

    def visit(h: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(h):
            return True
        user32.GetClassNameW(h, buf, 64)
        if buf.value != "#32770":
            return True
        owner = user32.GetAncestor(h, 3)  # GA_ROOTOWNER
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if (owner and int(owner) == int(hwnd)) or (target.value and pid.value == target.value):
            found.append(int(h))
        return True

    user32.EnumWindows(proc(visit), 0)
    return found


class MailUI:
    """Every screen call the web mail skills make, through one UI Automation session (an element's ref
    only works in the session that found it). Tests replace ``MAIL_UI`` with a stand-in."""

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


def _by_id(elements: Iterable[Any], automation_id: str, roles: tuple[str, ...]) -> list[Any]:
    return [e for e in elements if str(getattr(e, "automation_id", "") or "") == automation_id
            and getattr(e, "role", "") in roles]


def file_name_box(elements: list[Any]) -> Any | None:
    """The file dialog's "File name" box: the edit inside combo box 1148, else a field labelled so."""
    for roles in (("field",), ("combobox",)):
        hits = _by_id(elements, "1148", roles)
        if hits:
            return hits[0]
    for e in elements:
        if getattr(e, "role", "") in ("field", "combobox") and _FILE_NAME_LABEL.search(_name(e)):
            return e
    return None


def _dialog_button(elements: list[Any], automation_id: str, labels: tuple[str, ...]) -> Any | None:
    hits = _by_id(elements, automation_id, ("button",))
    if hits:
        return hits[0]
    for e in elements:
        if getattr(e, "role", "") == "button" and _name(e).replace("&", "") in labels:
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
        els = ui.elements(dialog)
        button = _dialog_button(els, "2", _CANCEL_LABELS)
        if button is not None:
            ui.act(button, "invoke")
    except Exception:  # noqa: BLE001 - best effort; the user can close it
        log.debug("could not cancel the file dialog", exc_info=True)


def attach_one(ui: Any, hwnd: int, service: str, path: Path) -> bool:
    """Attach ``path`` to the new email in window ``hwnd``. True when the chip shows, False when it has not
    shown yet. Raises ``Refused`` when the attaching itself failed (the dialog is then cancelled)."""
    elements = ui.elements(hwnd)
    controls = attach_controls(elements, service)
    if not controls:
        raise Refused(NO_ATTACH_BUTTON)
    if len(controls) > 1:
        raise Refused(SEVERAL_COMPOSE)
    before = chip_count(elements, path.name)
    result = ui.act(controls[0], "invoke")
    if not getattr(result, "ok", False):
        raise Refused(NO_ATTACH_BUTTON)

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
            raise Refused(NO_DIALOG)
        dialogs = _wait(lambda: ui.file_dialogs(hwnd), DIALOG_WAIT_S)
        found = ("dialog", dialogs[0]) if dialogs else None
    if not found:
        raise Refused(NO_DIALOG)
    dialog = found[1]
    els = ui.elements(dialog)
    box = file_name_box(els)
    open_button = _dialog_button(els, "1", _OPEN_LABELS)
    if box is None or open_button is None:
        _cancel(ui, dialog)
        raise Refused(NO_FILE_BOX)
    if not getattr(ui.act(box, "set_value", str(path)), "ok", False):
        _cancel(ui, dialog)
        raise Refused(NO_FILE_BOX)
    if not getattr(ui.act(open_button, "invoke"), "ok", False):
        _cancel(ui, dialog)
        raise Refused(FILE_NOT_TAKEN)
    if not _wait(lambda: dialog not in ui.file_dialogs(hwnd), DIALOG_CLOSE_S):
        _cancel(ui, dialog)
        raise Refused(FILE_NOT_TAKEN)
    return bool(_wait(lambda: chip_count(ui.elements(hwnd), path.name) > before, CHIP_WAIT_S))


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


def _attach_all(ui: Any, hwnd: int, service: str, files: list[Path]) -> SkillResult:
    seen: list[str] = []
    missing: list[str] = []
    for path in files:
        if attach_one(ui, hwnd, service, path):
            seen.append(path.name)
        else:
            missing.append(path.name)
    name = SERVICES[service][0]
    data: dict[str, Any] = {"attached": [p.name for p in files], "service": name}
    if not missing:
        return SkillResult(True, f"Attached {', '.join(seen)} to the new email in {name}; the attachment shows in "
                           "it. Not sent: the draft stays for the user. A large file may still be uploading.",
                           data, verified=True, seen=f"the new email shows {', '.join(seen)} as attached")
    return SkillResult(True, f"The file window took {', '.join(missing)}, but the new email in {name} does not "
                       "show it as attached yet. Check the email with check before saying it is attached. "
                       "Not sent.", {**data, "not_seen": missing}, verified=None)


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
            raise Refused(NO_COMPOSE)
        hwnd, kind = found
        return _attach_all(ui, hwnd, kind, files)


# --------------------------------------------------------------------------- web.mail_draft


def compose_url(service: str, args: dict[str, Any]) -> str:
    to = _addresses(args.get("to"), "to")
    cc = _addresses(args.get("cc"), "cc")
    bcc = _addresses(args.get("bcc"), "bcc")
    subject = str(args.get("subject") or "")
    body = str(args.get("body") or "").replace("\r\n", "\n")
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
    app = choice.browser.key if choice.browser is not None else browsers.default_key()
    with MAIL_UI() as ui:
        found = _wait(lambda: _compose_window(ui, service, app), COMPOSE_WAIT_S)
        if not found:
            return SkillResult(True, f"Opened a new {name} email{where}, but it did not finish loading, so nothing "
                               "is attached yet. If the user is signed in, call web.mail_attach with the files. "
                               "Not sent.", {**data, "attached": []}, verified=None)
        hwnd, kind = found
        result = _attach_all(ui, hwnd, kind, files)
    result.summary = f"Opened a new {name} email{where}. " + result.summary
    result.data = {**data, **result.data}
    return result


# --------------------------------------------------------------------------- registration


def _run(name: str, fn: Callable[[dict[str, Any], SkillContext], SkillResult]):
    async def do(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
        try:
            result = await asyncio.to_thread(fn, args, ctx)
        except AskBrowser as exc:
            result = exc.result()
        except Refused as exc:
            result = _fail(exc.message)
        except Exception:
            log.exception("skill %s failed", name)
            result = _fail(N_("Something went wrong while writing the email."))
        log.info("%s: ok=%s verified=%s", name, result.ok, result.verified)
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
