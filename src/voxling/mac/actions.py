"""The typed commands supported by the macOS preview."""

from __future__ import annotations

from enum import Enum
import re
import time

from ..core.text import N_, fmt, marked
from .productivity import ProductivityError, create_in_app


class MacAction(Enum):
    CALCULATOR = "Calculator"
    NOTES = "Notes"
    FINDER = "Finder"
    DOWNLOADS = "Downloads"
    DOCUMENTS = "Documents"
    SAFARI = "Safari"
    MAIL = "Mail"
    CALENDAR = "Calendar"
    REMINDERS = "Reminders"
    OUTLOOK = "Microsoft Outlook"
    PAGES = "Pages"
    NUMBERS = "Numbers"
    KEYNOTE = "Keynote"
    WORD = "Microsoft Word"
    EXCEL = "Microsoft Excel"
    POWERPOINT = "Microsoft PowerPoint"
    NEW_PAGES_DOCUMENT = N_("a Pages document")
    NEW_NUMBERS_SPREADSHEET = N_("a Numbers spreadsheet")
    NEW_KEYNOTE_PRESENTATION = N_("a Keynote presentation")
    NEW_WORD_DOCUMENT = N_("a Word document")
    NEW_EXCEL_WORKBOOK = N_("an Excel workbook")
    NEW_POWERPOINT_PRESENTATION = N_("a PowerPoint presentation")
    NEW_NOTE = N_("a local draft note in Notes")

    @property
    def title(self) -> str:
        if self.uses_automation:
            return fmt("Create {thing}", thing=marked(self.value))
        return fmt("Open {name}", name=self.value)

    @property
    def uses_automation(self) -> bool:
        return self in _CREATE_IN


class MacActionError(RuntimeError):
    """A native action failed with a message safe to display."""


class UserQuestion(MacActionError):
    """Only the user can settle it: the message is what to ask them."""


_TARGETS = {
    "notas": MacAction.NOTES, "notities": MacAction.NOTES,
    "téléchargements": MacAction.DOWNLOADS, "descargas": MacAction.DOWNLOADS,
    "calculadora": MacAction.CALCULATOR, "rekenmachine": MacAction.CALCULATOR,
    "calculette": MacAction.CALCULATOR, "calculatrice": MacAction.CALCULATOR,
    "documentos": MacAction.DOCUMENTS, "documenten": MacAction.DOCUMENTS,
    "calendrier": MacAction.CALENDAR, "calendario": MacAction.CALENDAR,
    "agenda": MacAction.CALENDAR, "correo": MacAction.MAIL,
    "rappels": MacAction.REMINDERS, "recordatorios": MacAction.REMINDERS,
    "herinneringen": MacAction.REMINDERS,
    "safari": MacAction.SAFARI,
    "سفاري": MacAction.SAFARI,
    "mail": MacAction.MAIL,
    "apple mail": MacAction.MAIL,
    "البريد": MacAction.MAIL,
    "calendar": MacAction.CALENDAR,
    "apple calendar": MacAction.CALENDAR,
    "التقويم": MacAction.CALENDAR,
    "reminders": MacAction.REMINDERS,
    "التذكيرات": MacAction.REMINDERS,
    "outlook": MacAction.OUTLOOK,
    "microsoft outlook": MacAction.OUTLOOK,
    "أوتلوك": MacAction.OUTLOOK,
    "اوتلوك": MacAction.OUTLOOK,
    "pages": MacAction.PAGES,
    "بيجز": MacAction.PAGES,
    "numbers": MacAction.NUMBERS,
    "نمبرز": MacAction.NUMBERS,
    "keynote": MacAction.KEYNOTE,
    "كينوت": MacAction.KEYNOTE,
    "كي نوت": MacAction.KEYNOTE,
    "word": MacAction.WORD,
    "microsoft word": MacAction.WORD,
    "وورد": MacAction.WORD,
    "مايكروسوفت وورد": MacAction.WORD,
    "excel": MacAction.EXCEL,
    "microsoft excel": MacAction.EXCEL,
    "إكسل": MacAction.EXCEL,
    "اكسل": MacAction.EXCEL,
    "powerpoint": MacAction.POWERPOINT,
    "microsoft powerpoint": MacAction.POWERPOINT,
    "باوربوينت": MacAction.POWERPOINT,
    "باور بوينت": MacAction.POWERPOINT,
    "calculator": MacAction.CALCULATOR,
    "الحاسبة": MacAction.CALCULATOR,
    "الآلة الحاسبة": MacAction.CALCULATOR,
    "notes": MacAction.NOTES,
    "الملاحظات": MacAction.NOTES,
    "تطبيق الملاحظات": MacAction.NOTES,
    "finder": MacAction.FINDER,
    "فايندر": MacAction.FINDER,
    "الفايندر": MacAction.FINDER,
    "downloads": MacAction.DOWNLOADS,
    "downloads folder": MacAction.DOWNLOADS,
    "التنزيلات": MacAction.DOWNLOADS,
    "التحميلات": MacAction.DOWNLOADS,
    "مجلد التنزيلات": MacAction.DOWNLOADS,
    "documents": MacAction.DOCUMENTS,
    "documents folder": MacAction.DOCUMENTS,
    "المستندات": MacAction.DOCUMENTS,
    "الوثائق": MacAction.DOCUMENTS,
    "مجلد المستندات": MacAction.DOCUMENTS,
}
_CREATE_TARGETS = {
    "pages document": MacAction.NEW_PAGES_DOCUMENT,
    "document in pages": MacAction.NEW_PAGES_DOCUMENT,
    "مستند بيجز": MacAction.NEW_PAGES_DOCUMENT,
    "numbers spreadsheet": MacAction.NEW_NUMBERS_SPREADSHEET,
    "spreadsheet in numbers": MacAction.NEW_NUMBERS_SPREADSHEET,
    "جدول نمبرز": MacAction.NEW_NUMBERS_SPREADSHEET,
    "keynote presentation": MacAction.NEW_KEYNOTE_PRESENTATION,
    "presentation in keynote": MacAction.NEW_KEYNOTE_PRESENTATION,
    "عرض كينوت": MacAction.NEW_KEYNOTE_PRESENTATION,
    "word document": MacAction.NEW_WORD_DOCUMENT,
    "microsoft word document": MacAction.NEW_WORD_DOCUMENT,
    "document in word": MacAction.NEW_WORD_DOCUMENT,
    "مستند وورد": MacAction.NEW_WORD_DOCUMENT,
    "excel workbook": MacAction.NEW_EXCEL_WORKBOOK,
    "microsoft excel workbook": MacAction.NEW_EXCEL_WORKBOOK,
    "workbook in excel": MacAction.NEW_EXCEL_WORKBOOK,
    "جدول إكسل": MacAction.NEW_EXCEL_WORKBOOK,
    "جدول اكسل": MacAction.NEW_EXCEL_WORKBOOK,
    "powerpoint presentation": MacAction.NEW_POWERPOINT_PRESENTATION,
    "microsoft powerpoint presentation": MacAction.NEW_POWERPOINT_PRESENTATION,
    "presentation in powerpoint": MacAction.NEW_POWERPOINT_PRESENTATION,
    "عرض باوربوينت": MacAction.NEW_POWERPOINT_PRESENTATION,
    "note": MacAction.NEW_NOTE,
    "local note": MacAction.NEW_NOTE,
    "draft note": MacAction.NEW_NOTE,
    "ملاحظة": MacAction.NEW_NOTE,
    "ملاحظة محلية": MacAction.NEW_NOTE,
}
_ARABIC_MARKS = dict.fromkeys([0x0640, *range(0x064B, 0x0653)])

_SYSTEM_APPS = {
    MacAction.CALCULATOR: ("com.apple.calculator", "/System/Applications/Calculator.app"),
    MacAction.NOTES: ("com.apple.Notes", "/System/Applications/Notes.app"),
    MacAction.FINDER: ("com.apple.finder", "/System/Library/CoreServices/Finder.app"),
    MacAction.MAIL: ("com.apple.mail", "/System/Applications/Mail.app"),
    MacAction.CALENDAR: ("com.apple.iCal", "/System/Applications/Calendar.app"),
    MacAction.REMINDERS: ("com.apple.reminders", "/System/Applications/Reminders.app"),
}

_REGISTERED_APPS = {
    MacAction.SAFARI: "com.apple.Safari",
    MacAction.OUTLOOK: "com.microsoft.Outlook",
    MacAction.PAGES: "com.apple.iWork.Pages",
    MacAction.NUMBERS: "com.apple.iWork.Numbers",
    MacAction.KEYNOTE: "com.apple.iWork.Keynote",
    MacAction.WORD: "com.microsoft.Word",
    MacAction.EXCEL: "com.microsoft.Excel",
    MacAction.POWERPOINT: "com.microsoft.Powerpoint",
}
_CREATE_IN = {
    MacAction.NEW_PAGES_DOCUMENT: MacAction.PAGES,
    MacAction.NEW_NUMBERS_SPREADSHEET: MacAction.NUMBERS,
    MacAction.NEW_KEYNOTE_PRESENTATION: MacAction.KEYNOTE,
    MacAction.NEW_WORD_DOCUMENT: MacAction.WORD,
    MacAction.NEW_EXCEL_WORKBOOK: MacAction.EXCEL,
    MacAction.NEW_POWERPOINT_PRESENTATION: MacAction.POWERPOINT,
    MacAction.NEW_NOTE: MacAction.NOTES,
}


_BREAKS = re.compile(r"\s*[\t\n\v\f\r\x85\u2028\u2029]\s*")
_MARKS = re.compile("[\u061c\u200b\u200e\u200f\u202a-\u202c\u2060\u2066-\u2069\ufeff]")


def one_line(text: str) -> str:
    """``text`` as the one-line field shows it. Text pasted from a document or a table keeps its line breaks, which the
    field draws as spaces, and the invisible marks around English words in an Arabic page."""
    return _BREAKS.sub(" ", _MARKS.sub("", text)).strip()


def match_action(text: str) -> MacAction | None:
    """Match one complete command without importing any native frameworks."""
    text = one_line(text)
    command = " ".join(text.casefold().translate(_ARABIC_MARKS).split())
    verb, _, target = command.rstrip(".!?؟").partition(" ")
    if verb in {"ouvre", "ouvrir", "abre", "abrir"}:
        return _TARGETS.get(target)
    if verb == "open":
        return _TARGETS.get(target.removeprefix("the "))
    if verb in {"افتح", "إفتح"}:
        return _TARGETS.get(target)
    if verb in {"nouveau", "nouvelle", "nuevo", "nueva", "nieuw", "nieuwe"}:
        return {
            "note": MacAction.NEW_NOTE, "nota": MacAction.NEW_NOTE, "notitie": MacAction.NEW_NOTE,
            "document word": MacAction.NEW_WORD_DOCUMENT, "documento de word": MacAction.NEW_WORD_DOCUMENT,
            "word-document": MacAction.NEW_WORD_DOCUMENT, "classeur excel": MacAction.NEW_EXCEL_WORKBOOK,
            "libro de excel": MacAction.NEW_EXCEL_WORKBOOK, "excel-werkmap": MacAction.NEW_EXCEL_WORKBOOK,
        }.get(target)
    if verb == "new":
        return _CREATE_TARGETS.get(target)
    if verb == "create":
        return _CREATE_TARGETS.get(target.removeprefix("a ").removeprefix("new "))
    if verb in {"أنشئ", "انشئ", "أنشأ", "انشاء", "إنشاء"}:
        return _CREATE_TARGETS.get(target.removesuffix(" جديد").removesuffix(" جديدة"))
    return None


def perform_action(action: MacAction) -> str:
    """Run an allowlisted action after the caller has collected approval."""
    if not isinstance(action, MacAction):
        raise MacActionError("That action is unavailable in the Mac preview.")

    failure = fmt("Could not open {name}.", name=action.value)
    try:
        if action.uses_automation:
            failure = fmt("Could not create {thing}.", thing=marked(action.value))
            return _create_native(action)
        if _open_native(action):
            return fmt("macOS accepted the request to open {name}.", name=action.value)
    except ImportError:
        raise MacActionError("Install PyObjC AppKit to use Mac actions.") from None
    except ProductivityError as exc:
        raise MacActionError(str(exc)) from None
    except MacActionError:
        raise
    except Exception:
        raise MacActionError(failure) from None

    raise MacActionError(failure)


def _bundle_id(action: MacAction) -> str | None:
    return _SYSTEM_APPS[action][0] if action in _SYSTEM_APPS else _REGISTERED_APPS.get(action)


def is_open(action, wait_s: float = 6.0) -> bool:
    """Whether the app is running now: macOS taking the request is no proof that it opened. A folder has no such
    check. ``action`` can also be an installed app (``apps.InstalledApp``). Runs on a worker."""
    bundle_id = getattr(action, "bundle_id", None) or _bundle_id(action)
    if bundle_id is None:
        return False
    try:
        from AppKit import NSRunningApplication

        deadline = time.monotonic() + wait_s
        while True:
            running = NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle_id)
            if any(app.isFinishedLaunching() and not app.isTerminated() for app in running):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)
    except Exception:
        return False


def _app_url(workspace, action: MacAction):
    if action in _SYSTEM_APPS:
        from Foundation import NSBundle

        bundle_id, path = _SYSTEM_APPS[action]
        # The fixed system path ensures a copy with the same bundle ID cannot replace it.
        bundle = NSBundle.bundleWithPath_(path)
        if bundle is not None and bundle.bundleIdentifier() == bundle_id:
            return bundle.bundleURL()
        return None

    return workspace.URLForApplicationWithBundleIdentifier_(_REGISTERED_APPS[action])


def _create_native(action: MacAction) -> str:
    from AppKit import NSWorkspace

    app = _CREATE_IN[action]
    workspace = NSWorkspace.sharedWorkspace()
    if _app_url(workspace, app) is None:
        raise MacActionError(fmt("{name} is unavailable on this Mac.", name=app.value))
    bundle_id = _SYSTEM_APPS[app][0] if app in _SYSTEM_APPS else _REGISTERED_APPS[app]
    create_in_app(bundle_id, app.value)
    return fmt("Created {thing}.", thing=marked(action.value))


def _open_native(action: MacAction) -> bool:
    from AppKit import NSWorkspace

    workspace = NSWorkspace.sharedWorkspace()
    if action in _SYSTEM_APPS or action in _REGISTERED_APPS:
        url = _app_url(workspace, action)
        if url is None:
            raise MacActionError(fmt("{name} is unavailable on this Mac.", name=action.value))
        return bool(url is not None and workspace.openURL_(url))

    from Foundation import (
        NSDocumentDirectory,
        NSDownloadsDirectory,
        NSFileManager,
        NSUserDomainMask,
    )

    directory = {
        MacAction.DOWNLOADS: NSDownloadsDirectory,
        MacAction.DOCUMENTS: NSDocumentDirectory,
    }[action]
    urls = NSFileManager.defaultManager().URLsForDirectory_inDomains_(directory, NSUserDomainMask)
    if not urls:
        return False

    # A nil file selection opens the folder itself in Finder.
    path = urls[0].path()
    return bool(path and workspace.selectFile_inFileViewerRootedAtPath_(None, path))
