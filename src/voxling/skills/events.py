"""office.calendar_event: a calendar event or meeting from the user's own words, through the calendar's own route.

On 21 Dec the user had the Teams calendar in front and asked for "a new event for tomorrow Tuesday at 4 pm called
dummy event". The model clicked and typed through Teams' screen: the name went in twice, the event landed on
Monday, the time was never set. Now one call makes it, and never through the calendar's screen:

* the day and time come from the user's words, parsed in code on this PC's clock (``skills.when``), with the zone's
  UTC offset; the exact day and times go back in the result for the model to repeat;
* Teams: its documented deep link to a filled "new meeting" form (``https://teams.microsoft.com/l/meeting/new``,
  ISO 8601 times with the offset, spaces as %20), opened in the Teams app through its ``msteams:`` form. The form's
  title, day and start time are read back with UI Automation (``event_form``), and a wrong day is put right in it; an
  event without attendees is then saved by pressing the form's own Save button, and only an event found on the calendar
  afterwards (``calendar_check``: the Calendar view, the event's day, all of its hours) is reported saved. When the
  calendar shows the new event on another day, it is moved (``calendar_change.move_new``);
* classic Outlook: an appointment through COM, saved in the calendar when it has no attendees, else shown as an
  unsent meeting for the user to send; Subject, Start and End are read back;
* Google Calendar: its template link in the browser, read back, saved and looked up on the calendar in the same way
  (``google_calendar.make``). Saving one with guests can email them: the user is asked once, before it is opened;
* Teams in a browser: the same page as the app's, so the same way (``event_form.web_make``): in the Teams tab the user
  has open, with the calendar's own New event button and the form's own fields, read back, saved and looked up; no tab
  is opened for it. Without such a tab, Teams' "new meeting" link in the web app's own address;
* Outlook on the web: its compose link, in the browser (not read back: the result says so).

Which Teams (21 Dec): this PC runs the new Teams (the MSIX package ``MSTeams``, ``ms-teams.exe``), but the user's
choice for ``msteams:`` links still named the classic Teams (ProgId ``TeamsURL``, ``...\\Teams\\current\\Teams.exe``),
so the link started the old app, the form never showed and the result still said "the form is open". The new Teams
registers ``msteams`` under its own AppX ProgId (``Capabilities\\URLAssociations`` of its package); the link is now
opened with that ProgId (``ShellExecuteEx`` with ``lpClass``), never through a handler that is not the new Teams
when the new Teams is installed. A handler whose program is missing, or is not the Teams that is running, is stale.

Which calendar: the one the user named (``app``), else the one in front (Teams, Outlook, a calendar page in a
browser), else classic Outlook when it is set up, else Teams when it is installed. "Teams" and "Outlook" name a calendar
that is in two places, the app and a browser: the one in front is used (``in_front``), unless the user's words say which
(24 Dec 2026: "on my Teams calendar", said with Teams open in the browser, opened the form in the app). When that calendar cannot be
used, the result is a question for the user ("Open your Teams calendar on the web instead?"), never another
calendar opened without asking; Google Calendar only when the user named Google or Gmail, or has it in front.

Nothing is sent without the user: invitations go when they press Send, or say yes to Voxling's question (Google).

"The same event" ("create the same event on my Gmail calendar") takes title, day, time and length from the event made
last (``same_event``, ``calendar_check.remember``). Tests replace the seams below (the window in front, the clock, the
zone, the Teams apps, the Teams opener, what was open before, form reader and Save) and the Office COM layer.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from voxling.core.text import N_, fmt

from . import browsers, guests
from .base import FunctionSkill, Risk, SkillContext, SkillResult, register
from .web import BROWSER_PARAMS
from .when import When, WhenError, long_day, parse_when, shown, spoken

log = logging.getLogger("voxling.skills.events")

NAME = "office.calendar_event"
APPS = ("auto", "teams", "teams_web", "outlook", "outlook_web", "google")
LABELS = {"teams": "Microsoft Teams", "teams_web": "Microsoft Teams on the web", "outlook": "Outlook on this PC",
          "outlook_web": "Outlook on the web", "google": "Google Calendar"}
MAX_TITLE = 255
MAX_DETAILS = 4000
TEAMS_FORM_WAIT_S = 12.0
TEAMS_SAVE_WAIT_S = 6.0  # the form closing after Save
# A new Teams event: by then the user is to hear how it ended (24 Dec 2026: 58.6 s). What is left of it goes to the
# look at the calendar. Three things are never cut to fit it: the form's time to close after Save (``TEAMS_SAVE_WAIT_S``),
# a form in a browser tab once its New event button was pressed, and moving an event that Teams put on another day.
TOTAL_S = 25.0
PLAN = "_plan"  # in prepared arguments: a new event whose guests the user was asked about

NO_WHEN = N_("Voxling could not tell the day and time of the event from those words. Nothing was opened.")
NOT_OPENED = N_("The calendar's new event form could not be opened.")
OUTLOOK_FAILED = "Outlook on this PC could not make it, so Teams is used"  # why, in a result (the model's English)
SIGN_IN = N_("Teams in the browser asks you to sign in first.")
OTHER_DAY = N_("The calendar shows that event on another day or time than you asked for.")
INVITES = N_("Google Calendar emails them the invitation when it is saved.")  # tr: under the question "Save "Lunch", ..., and invite sam@example.com?"
# Questions before any other calendar is used (21 Dec: Google Calendar opened while Teams was in front).
ASK_TEAMS_WEB = N_("Voxling can't open the Teams app on this PC. Open your Teams calendar on the web instead?")
ASK_TEAMS_OUTLOOK = N_("Voxling can't reach your Teams calendar. Put the event in Outlook instead?")
ASK_OUTLOOK_TEAMS = N_("Voxling can't reach your Outlook calendar. Put the event in your Teams calendar instead?")
ASK_OUTLOOK_WEB = N_("Voxling can't reach Outlook on this PC. Open your Outlook calendar on the web instead?")
ASK_GOOGLE = N_("Voxling found no calendar app on this PC. Put the event in Google Calendar instead?")
NO_CALENDAR = N_("Voxling can't reach a calendar on this PC. Which calendar should the event go in?")


# --------------------------------------------------------------------------- seams (tests replace these)


def _front_windows() -> Any:
    from voxling.win.shell import WindowsShell

    return WindowsShell(warm_index=False).foreground()


def _now() -> datetime:
    return datetime.now().replace(second=0, microsecond=0)


def _system_zone() -> Any:
    from PySide6.QtCore import QTimeZone

    return QTimeZone.systemTimeZone()


_APPX_PROGID = re.compile(r"AppX[0-9a-z]{32}", re.I)
_TEAMS_APPS = ("ms-teams", "teams", "msteams")  # window app names: the new Teams, the classic one


@dataclass(frozen=True)
class TeamsApps:
    """What answers ``msteams:`` links here (read from the registry, never changed)."""

    new_progid: str = ""  # the AppX ProgId the new Teams (package MSTeams) registered for msteams:; "" = not installed
    handler_progid: str = ""  # the user's choice for msteams: links (UserChoice), "" = none
    handler_exe: str = ""  # the program that choice (or HKCR\msteams) starts, "" = an AppX handler or none
    handler_exists: bool = False  # that program is on disk
    running: tuple[str, ...] = ()  # full paths of the Teams programs running now (ms-teams.exe, Teams.exe)

    @property
    def handler_is_new(self) -> bool:
        return bool(self.new_progid) and self.handler_progid.casefold() == self.new_progid.casefold()

    @property
    def stale(self) -> bool:
        """The msteams: handler is not the Teams to use: a program that is missing, any other program when the new
        Teams is installed, or one that is not the Teams running now."""
        if self.handler_is_new or not self.handler_exe:
            return False
        if not self.handler_exists or self.new_progid:
            return True
        norm = os.path.normcase
        return bool(self.running) and all(norm(r) != norm(self.handler_exe) for r in self.running)


def teams_route(apps: TeamsApps) -> tuple[str, str]:
    """(route, why): "new" (the new Teams, through its own ProgId), "classic" (the only Teams here, through its
    handler) or "" (no Teams app that can be used)."""
    if apps.new_progid:
        if apps.stale:
            return "new", ("the new Teams (the msteams: handler on this PC is an old classic Teams, so it was not "
                           "used)")
        return "new", "the new Teams"
    if apps.handler_exe and not apps.stale:
        return "classic", "the classic Teams app"
    return "", ("the msteams: handler on this PC points to a Teams that is missing or not the one running"
                if apps.handler_exe else "no Teams app is installed on this PC")


def _registry(root: Any, path: str, name: str = "") -> str:
    import winreg

    try:
        with winreg.OpenKey(root, path) as key:
            value, _kind = winreg.QueryValueEx(key, name)
            return str(value or "")
    except OSError:
        return ""


def _command_exe(command: str) -> str:
    """The program of a ``shell\\open\\command`` line ("C:\\...\\Teams.exe" "%1")."""
    text = (command or "").strip()
    if text.startswith('"'):
        return text[1:].split('"', 1)[0]
    return text.split(" ", 1)[0]


def _process_path(pid: int) -> str:
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                             ctypes.POINTER(wintypes.DWORD)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        return buf.value if k.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)) else ""
    finally:
        k.CloseHandle(handle)


def _teams_apps_windows() -> TeamsApps:
    import winreg

    from .office import process_ids

    hkcu, hkcr = winreg.HKEY_CURRENT_USER, winreg.HKEY_CLASSES_ROOT
    repo = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages"
    packages: list[str] = []
    try:
        with winreg.OpenKey(hkcu, repo) as key:
            i = 0
            while True:
                try:
                    name = winreg.EnumKey(key, i)
                except OSError:
                    break
                i += 1
                if name.casefold().startswith("msteams_"):
                    packages.append(name)
    except OSError:
        pass
    new = ""
    for name in sorted(packages, key=lambda n: [int(x) if x.isdigit() else 0 for x in
                                                 (n.split("_") + ["", ""])[1].split(".")], reverse=True):
        progid = _registry(hkcu, rf"{repo}\{name}\MSTeams\Capabilities\URLAssociations", "msteams")
        if not _APPX_PROGID.fullmatch(progid):
            continue
        try:
            winreg.OpenKey(hkcr, progid).Close()  # the ProgId is registered: Windows can open links with it
        except OSError:
            continue
        new = progid
        break
    choice = _registry(hkcu, r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\msteams\UserChoice",
                       "ProgId")
    if choice and _APPX_PROGID.fullmatch(choice):
        exe = ""
    elif choice:
        exe = _command_exe(_registry(hkcr, rf"{choice}\shell\open\command"))
    else:
        exe = _command_exe(_registry(hkcr, r"msteams\shell\open\command"))
    running = []
    for image in ("ms-teams.exe", "Teams.exe"):
        for pid in process_ids(image):
            path = _process_path(pid)
            if path and path not in running:
                running.append(path)
    return TeamsApps(new, choice, exe, bool(exe) and Path(exe).is_file(), tuple(running))


def _open_in_teams_windows(uri: str, progid: str) -> tuple[bool, str]:
    """Open an msteams: link with the new Teams' own ProgId (``SEE_MASK_CLASSNAME``), whatever the user's choice for
    msteams: links says. Runs on a worker thread: COM is joined (an AppX handler is a DelegateExecute verb) and left."""
    import ctypes
    from ctypes import wintypes

    if not uri.startswith("msteams:") or not _APPX_PROGID.fullmatch(progid):
        return False, "not a Teams link"

    class Info(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                    ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                    ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE),
                    ("hProcess", wintypes.HANDLE)]

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    ole32 = ctypes.WinDLL("ole32")
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(Info)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    joined = ole32.CoInitializeEx(None, 0x2 | 0x4) in (0, 1)  # apartment threaded, no OLE1 DDE; S_OK or S_FALSE
    try:
        info = Info()
        info.cbSize = ctypes.sizeof(Info)
        info.fMask = 0x1 | 0x100 | 0x400  # SEE_MASK_CLASSNAME | SEE_MASK_NOASYNC | SEE_MASK_FLAG_NO_UI
        info.lpVerb, info.lpFile, info.lpClass, info.nShow = "open", uri, progid, 1  # SW_SHOWNORMAL
        if shell32.ShellExecuteExW(ctypes.byref(info)):
            return True, ""
        return False, f"Windows error {ctypes.get_last_error()}"
    finally:
        if joined:
            ole32.CoUninitialize()


# --------------------------------------------------------------------------- the Teams window (UI Automation)

# The Save button of Teams' form, in the languages Voxling speaks. Never "Send": with attendees the user sends.
SAVE_NAMES = ("save", "حفظ", "guardar", "enregistrer", "opslaan")


def _teams_windows() -> list[Any]:
    return [w for w in browsers.WINDOWS() if str(getattr(w, "app", "")).lower() in _TEAMS_APPS]


def new_teams_windows() -> list[Any]:
    """Teams' windows, without the old classic Teams' when the new Teams is on this PC."""
    windows = _teams_windows()
    if any(str(w.app).lower() != "teams" for w in windows) or _teams_app()[0] == "new":
        windows = [w for w in windows if str(w.app).lower() != "teams"]
    return windows


def _teams_before_windows(subject: str, start: datetime) -> Any:
    """The event forms open in Teams now, and the events of that name its calendar shows (``event_form.Before``)."""
    from . import event_form

    return event_form.before(subject, start)


def _teams_form_windows(subject: str, start: datetime, seconds: float, was: Any = None) -> tuple:
    """Read the new form back from the Teams window, and put its day right: (verified, seen), ``event_form.check``.
    None: no form Voxling could read, or not all of it."""
    from . import event_form

    return event_form.check(subject, start, seconds, was)


def _teams_save_windows(subject: str, start: datetime, seconds: float, was: Any = None) -> tuple:
    """Press the Save of the form that reads right and look for the event: "saved", "unsaved", "unconfirmed" or
    "elsewhere", with what was seen (``event_form.save``)."""
    from . import event_form

    return event_form.save(subject, start, seconds, was)


FRONT: Callable[[], Any] = _front_windows
NOW: Callable[[], datetime] = _now
ZONE: Callable[[], Any] = _system_zone
TEAMS_APPS: Callable[[], TeamsApps] = _teams_apps_windows
OPEN_IN_TEAMS: Callable[[str, str], tuple[bool, str]] = _open_in_teams_windows
TEAMS_BEFORE: Callable[[str, datetime], Any] = _teams_before_windows
TEAMS_FORM: Callable[..., tuple] = _teams_form_windows
TEAMS_SAVE: Callable[..., tuple] = _teams_save_windows


def _teams_app() -> tuple[str, str, TeamsApps]:
    """(route, why, apps) for this call; no Teams information reads as no Teams."""
    try:
        apps = TEAMS_APPS()
    except Exception as exc:  # noqa: BLE001 - the registry could not be read
        log.info("%s: the Teams apps could not be read (%s)", NAME, type(exc).__name__)
        apps = TeamsApps()
    route, why = teams_route(apps)
    return route, why, apps


def _outlook_desktop() -> bool:
    from . import office

    return bool(office.OUTLOOK_DESKTOP())


# --------------------------------------------------------------------------- times with the zone


class _Zoned:
    """The event's start and end on this PC's clock with their UTC offsets (a clock change between them is fine)."""

    def __init__(self, when: When, zone: Any) -> None:
        from PySide6.QtCore import QDate, QDateTime, QTime

        self.zone_name = bytes(zone.id()).decode() if zone.isValid() else "local time"
        self.items = []
        for moment in (when.start, when.end):
            q = QDateTime(QDate(moment.year, moment.month, moment.day), QTime(moment.hour, moment.minute),
                          zone, QDateTime.TransitionResolution.Reject)
            if not q.isValid():
                raise WhenError(f"{moment:%H:%M} on {long_day(moment.date())} is skipped or repeated by a clock "
                                "change: ask the user for another time.")
            self.items.append(q)
        self.offset = _offset(self.items[0].offsetFromUtc())

    def iso(self, i: int) -> str:
        """2026-12-22T16:00:00+03:00 (Teams, Outlook on the web)."""
        q = self.items[i]
        return q.toString("yyyy-MM-ddTHH:mm:ss") + _offset(q.offsetFromUtc())

    def utc(self, i: int) -> str:
        """20261222T130000Z (Google Calendar)."""
        return self.items[i].toUTC().toString("yyyyMMddTHHmmssZ")


def _offset(seconds: int) -> str:
    sign = "+" if seconds >= 0 else "-"
    seconds = abs(seconds)
    return f"{sign}{seconds // 3600:02}:{seconds % 3600 // 60:02}"


# --------------------------------------------------------------------------- links


def _query(params: list[tuple[str, str]], keep: str = "") -> str:
    """Every value percent-encoded, a space as %20 (Teams reads "+" as a plus sign), "+" of an offset as %2B."""
    return "&".join(f"{k}={quote(v, safe=keep)}" for k, v in params if v)


TEAMS_WEB = "https://teams.microsoft.com/v2/#/l/meeting/new?"  # tests have a page of their own


def teams_link(title: str, zoned: _Zoned, details: str = "", attendees: list[str] | None = None,
               app: bool = True) -> str:
    """Teams' documented "new meeting" deep link; ``app``: its msteams: form, which opens the Teams app itself. Else the
    address the web app itself takes it at. ``https://teams.microsoft.com/l/meeting/new`` is not that: in a browser it
    is Teams' launcher page, which tries to start the app and offers "Use the web app instead" (24 Dec 2026: the user was
    left on it). That button goes to ``/v2/#/l/meeting/new`` with the same query (the launcher's own script, read on
    24 Dec 2026), so that is what is opened."""
    query = _query([("subject", title), ("startTime", zoned.iso(0)), ("endTime", zoned.iso(1)),
                    ("content", details)])
    if attendees:
        query += "&attendees=" + ",".join(quote(a, safe="@") for a in attendees)
    return ("msteams:/l/meeting/new?" if app else TEAMS_WEB) + query


def outlook_web_link(title: str, zoned: _Zoned, details: str = "", location: str = "",
                     attendees: list[str] | None = None, personal: bool = False) -> str:
    base = ("https://outlook.live.com/calendar/0/deeplink/compose?" if personal
            else "https://outlook.office.com/calendar/deeplink/compose?")
    return base + _query([("path", "/calendar/action/compose"), ("rru", "addevent"), ("subject", title),
                          ("startdt", zoned.iso(0)), ("enddt", zoned.iso(1)), ("body", details),
                          ("location", location), ("to", ",".join(attendees or []))], keep="/@,")


GOOGLE_HOME = "https://calendar.google.com/calendar"  # tests have a page of their own


def google_link(title: str, zoned: _Zoned, details: str = "", location: str = "",
                attendees: list[str] | None = None) -> str:
    return f"{GOOGLE_HOME}/r/eventedit?" + _query(
        [("action", "TEMPLATE"), ("text", title), ("dates", f"{zoned.utc(0)}/{zoned.utc(1)}"),
         ("ctz", zoned.zone_name if "/" in zoned.zone_name else ""), ("details", details), ("location", location),
         ("add", ",".join(attendees or []))], keep="/@,")


# --------------------------------------------------------------------------- which calendar


def _front_calendar(window: Any) -> tuple[str, bool]:
    """(app, personal) for the calendar the window in front shows, or ("", False)."""
    if window is None:
        return "", False
    app = str(getattr(window, "app", "") or "").lower()
    title = " ".join(str(getattr(window, "title", "") or "").casefold().split())
    if app in _TEAMS_APPS:
        return "teams", "(free)" in title or "personal" in title
    if app == "outlook":
        return "outlook", False
    if app == "olk":  # the new Outlook has no automation: its web calendar is the same calendar
        return "outlook_web", "outlook.com" in title or "hotmail" in title or "live.com" in title
    if app in browsers.WINDOW_APPS:
        if "google calendar" in title or "google agenda" in title or "gmail" in title or "تقويم google" in title:
            return "google", False  # Gmail in front: the user's Google account, whose calendar is Google Calendar
        if "outlook" in title:
            return "outlook_web", "outlook.com" in title or "hotmail" in title
        if "teams" in title:
            return ("teams", True) if "(free)" in title else ("teams_web", False)  # Teams in the browser: its page
    return "", False


# Teams in the user's words. Speech-to-text writes "team's" or "teams'" for Teams ("on my team's calendar" went to
# classic Outlook on 21 Dec); "my team calendar" and the Arabic spellings are Teams too. A team of people
# ("a team meeting") is not.
_TEAMS_WORDS = (r"\bms[- ]?teams\b|\bteams\b|\bteam['’`]s\b|\bteam(?:['’`]s)? calendar\b|"
                r"تيمز|تيمس|التيمز|التيمس|تيم ز")
_GOOGLE_WORDS = r"\bgoogle\b|\bgmail\b|جوجل|غوغل|قوقل|جيميل"


def names_google(words: str) -> bool:
    """The words name Google Calendar or Gmail."""
    return bool(re.search(_GOOGLE_WORDS, " ".join(str(words or "").casefold().split())))


# Which Teams in the user's words: "on the web", "in the browser"; "in the Teams app", "the desktop one".
_WEB_WORDS = r"on the web|\bweb\b|browser|navigateur|navegador|الويب|المتصفح"
# A word for a program counts only beside the calendar's name ("the Teams app", "la aplicación de Teams", "تطبيق تيمز"):
# alone it is also a verb or a place ("Programa una reunión", "au bureau", "برنامج اجتماع"). A word for the desktop
# is never one of those.
_DESKTOP_WORDS = r"\bdesktop\b|\bescritorio\b|\bbureaublad\b|سطح المكتب"
_PROGRAM = r"(?:app|apps|application|program|aplicaci[oó]n|programa|appli|logiciel|bureau|programma|التطبيق|تطبيق|البرنامج|برنامج)"
_OF = r"(?:de|del|de la|d|of|for|van|voor|para|pour|the|la|el|l|le)"
_FAMILY = {"teams": "teams", "teams_web": "teams"}
OFFERED = (NAME, "offered")  # in SkillContext.opened_tabs: the calendar Voxling offered instead, until it is used
IN_FRONT = "the user named it, and it is open in front"  # ``pick``'s reason for the other place of the calendar that was named


def named_in(words: str) -> str:
    """The calendar the user's words name ("in Teams", "my Gmail calendar"), or ""."""
    t = " ".join(str(words or "").casefold().replace("’", "'").split())
    found = [app for app, pattern in (
        ("google", _GOOGLE_WORDS),
        ("teams", _TEAMS_WORDS),
        ("outlook", r"\boutlook\b|اوتلوك|أوتلوك|آوتلوك")) if re.search(pattern, t)]
    if len(found) != 1:
        return ""
    web = re.search(_WEB_WORDS, t)
    if found[0] == "outlook" and (web or re.search(r"outlook\.com|hotmail", t)):
        return "outlook_web"
    if found[0] == "teams" and web:
        return "teams_web"
    return found[0]


def says_program(words: str) -> bool:
    """The words say the desktop program: "the Teams app", "in the app of Teams", "the desktop one"."""
    t = " ".join(str(words or "").casefold().replace("’", "'").split())
    if re.search(_DESKTOP_WORDS, t):
        return True
    name = rf"(?:{_TEAMS_WORDS})"
    return bool(re.search(rf"{name}[\s\-]+(?:(?:{_OF}|calendar|calendario|calendrier|agenda)\s+)?{_PROGRAM}(?!\w)", t)
                or re.search(rf"(?<!\w){_PROGRAM}(?:[\s'\-]+(?:{_OF}|{_PROGRAM}))*[\s'\-]+{name}", t))


def teams_page(window: Any) -> bool:
    """The browser tab in front carries Teams' own title ("Calendar | Microsoft Teams"), as its web app names every one
    of its views. A page that only has Teams in its title (a help page, a search) is not Teams' calendar."""
    title = " ".join(str(getattr(window, "title", "") or "").casefold().split())
    return bool(re.search(r"\|\s*microsoft teams\b", title))


def shown_in_front() -> str:
    """The calendar in front, for ``in_front``: Teams in a browser only when the tab is Teams' own page."""
    try:
        window = FRONT()
        front = _front_calendar(window)[0]
    except Exception:  # noqa: BLE001 - no window information
        return ""
    return "" if front == "teams_web" and not teams_page(window) else front


def in_front(asked: str, front: str, words: str = "") -> str:
    """The calendar to use when the user named ``asked`` and ``front`` is the one showing. Teams is one calendar in
    two places, its app and its page in a browser: the one in front is the one meant (24 Dec 2026: "on my Teams
    calendar" with the Teams calendar open in the browser went to the Teams app). Their own words still win: "in the
    Teams app" is the app, "on the web" the browser. Teams only: Outlook named is classic Outlook when it is set up,
    which saves the event and reads it back, and its page in a browser can do neither."""
    if not front or front == asked or _FAMILY.get(front) is None or _FAMILY.get(front) != _FAMILY.get(asked):
        return asked
    t = " ".join(str(words or "").casefold().split())
    if asked.endswith("_web"):
        # The model wrote "on the web": kept unless the user's own words name that calendar and no browser.
        said = named_in(t)
        return front if said and said == front else asked
    return asked if says_program(t) else front


def named_last(lines: Any, request: str, title: str = "") -> str:
    """``named_in`` for a request of several lines: the newest one that names a calendar counts. "Make it in Teams", then
    "the same on my Gmail calendar", name two together, and the second is meant. The event's own name is left out: "the
    Google interview" names no calendar."""
    from .when import normalize

    name = normalize(title)
    for line in (*reversed(list(lines or ())), request):
        words = normalize(line)
        found = named_in(re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", " , ", words) if name else words)
        if found:
            return found
    return ""


# Other names models write for ``app`` (23 Dec 2026: a call for "my Gmail calendar" was refused, "app not one of the options").
_APP_NAMES = {"gcal": "google", "googlecalendar": "google", "gmailcalendar": "google", "msteams": "teams", "teamsweb": "teams_web",
              "outlookweb": "outlook_web", "outlookcalendar": "outlook", "teamscalendar": "teams", "owa": "outlook_web"}
_APP_WORDS = frozenset("google gmail teams outlook ms microsoft calendar calendars calendario calendrier agenda app my the on in web online "
                       "browser desktop com live office 365 classic".split())


def app_named(value: Any) -> str:
    """The calendar another name for ``app`` means ("gmail", "Google Calendar", "google_calendar", "Microsoft Teams"), or ""
    when it is not certain: only words for a calendar and its app."""
    words = re.findall(r"[^\W_]+", str(value or "").casefold())
    if "".join(words) in APPS:  # "Google", "teams-web" is below
        return "".join(words)
    if "".join(words) in _APP_NAMES:
        return _APP_NAMES["".join(words)]
    if not words or not set(words) <= _APP_WORDS:
        return ""
    text = " ".join(words).replace("outlook com", "outlook.com").replace("online", "web")
    return named_in(text)


def tidy_app(args: dict[str, Any]) -> dict[str, Any]:
    """The skill's own ``normalize``: ``app`` as one of ``APPS`` when it is another name for one."""
    from .calendar_change import tidy

    value = args.get("app")
    if isinstance(value, str) and value not in APPS and app_named(value):
        args["app"] = app_named(value)
    return tidy(args)  # action "open": show an event that is there


def _said(ctx: SkillContext, title: str = "") -> str:
    """The user's newest words that name a calendar, without the event's own name (an event called "app review" names
    no app): which Teams or Outlook they mean is said there."""
    lines = [str(line) for line in (getattr(ctx, "lines", ()) or ())]
    words = next((line for line in reversed(lines) if named_in(line)), str(getattr(ctx, "request", "") or ""))
    return re.sub(re.escape(title), " ", words, flags=re.I) if title.strip() else words


def pick(asked: str, words: str = "", offered: str = "") -> tuple[str, bool, str]:
    """(app, personal account, why) for this call. ``words``: what the user said, for which Teams or Outlook is meant
    (``in_front``); ``offered``: the calendar Voxling offered instead and the user said yes to."""
    try:
        window = FRONT()
        front, personal = _front_calendar(window)
    except Exception:  # noqa: BLE001 - no window information: decide without it
        window, front, personal = None, "", False
    asked = asked if asked in APPS else "auto"
    if asked != "auto":
        if asked == "outlook" and not _outlook_desktop():
            return ("outlook_web", personal and front == "outlook_web",
                    "Outlook on this PC is the new Outlook or not set up, which Voxling cannot fill, so its calendar "
                    "opened on the web")
        # A tab that only has Teams in its title (a help page) is no reason to leave the Teams the user named.
        shown = "" if front == "teams_web" and not teams_page(window) else front
        meant = asked if asked == offered else in_front(asked, shown, words)
        if meant != asked and not (meant == "teams" and not _teams_app()[0]):
            where = "in a browser" if meant.endswith("_web") else "in its app"
            return meant, personal, f"{IN_FRONT} {where}"
        return asked, personal and front == asked, "the calendar the user named"
    if front == "outlook" and not _outlook_desktop():
        front = "outlook_web"
    if front:
        return front, personal, "the calendar in front"
    if _outlook_desktop():
        return "outlook", False, "classic Outlook is set up on this PC"
    if _teams_app()[0]:
        return "teams", False, "Teams is installed on this PC"
    return "", False, "no calendar app is set up on this PC"


# --------------------------------------------------------------------------- the routes


def _outlook(title: str, when: When, details: str, location: str, attendees: list[str]) -> SkillResult:
    """An appointment in classic Outlook through COM (runs on Office's COM thread)."""
    from . import office

    def work(com: Any) -> SkillResult:
        app, _ = office._get_app(com, office.OUTLOOK, start=True)
        item = app.CreateItem(1)  # olAppointmentItem
        item.Subject = title
        item.Start = when.start
        item.End = when.end
        if location:
            item.Location = location
        if details:
            item.Body = details.replace("\r\n", "\n").replace("\n", "\r\n")
        saved = not attendees
        if attendees:
            item.MeetingStatus = 1  # olMeeting: an invitation the user sends, never Voxling
            item.RequiredAttendees = "; ".join(attendees)
        else:
            try:
                item.Save()
            except Exception:  # noqa: BLE001 - stored all the same? Then no other calendar gets a second one
                if not bool(getattr(item, "Saved", False)):
                    raise
        try:
            item.Display(False)
        except Exception as exc:  # noqa: BLE001 - it is made (and saved when it had no attendees)
            log.info("%s: Outlook did not show the event (%s)", NAME, type(exc).__name__)

        def read() -> tuple[bool | None, str]:
            subject = str(item.Subject or "")
            start, end = _minute(item.Start), _minute(item.End)
            seen = (f"Outlook's event reads {office._excerpt(subject)!r}, {start:%Y-%m-%d %H:%M} to {end:%H:%M}"
                    + ("" if not saved else ", saved in the calendar"))
            ok = subject.strip() == title.strip() and start == when.start and end == when.end
            return ok, seen

        verified, seen = office._look(NAME, read)
        return SkillResult(True, "", {"saved": saved}, verified=verified, seen=seen)

    return work


def _minute(value: Any) -> datetime:
    """A COM date (a datetime, maybe with a zone) to the minute, on the wall clock."""
    if not isinstance(value, datetime):
        raise TypeError("not a date")
    return value.replace(tzinfo=None, second=0, microsecond=0)


def _browser(url: str, args: dict[str, Any], ctx: SkillContext) -> tuple[str, dict[str, Any]]:
    """Open a link in the browser: (" in Chrome", data) or raise web.Refused / web.AskBrowser."""
    from . import web

    if len(url) > web.URL_MAX:
        raise web.Refused(N_("That web address is too long."))
    choice = web.pick_browser(args, ctx, url, NAME)
    web._launch(url, N_("the calendar"), choice)
    data = {"browser": choice.browser.label} if choice.browser is not None else {}
    return web.opened_in(choice), data


def _open_uri(uri: str) -> None:
    from . import web

    ok, detail = web.OPENER(uri)
    if not ok:
        raise web.Refused(fmt("Could not open {what}: {detail}", what="Teams", detail=detail or "unknown error"))


# --------------------------------------------------------------------------- the skill


class AddressUnclear(ValueError):
    """An attendee that does not read as an email address, written or spoken (``spoken_address``)."""

    def __init__(self, said: list[str]) -> None:
        super().__init__(f"{said[0]!r} is not an email address: attendees are email addresses only.")
        self.said = said


def _attendees(value: Any) -> list[str]:
    """The guests' addresses; one that was spoken ("sam at example dot com") is written."""
    from .spoken_address import read_all

    out, unclear = read_all(value if isinstance(value, list) else [])
    if unclear:
        raise AddressUnclear(unclear)
    return out


def _echo(title: str, when: When, zoned: _Zoned) -> str:
    return f'"{title}" on {spoken(when)} ({zoned.zone_name}, UTC{zoned.offset})'


def _ask(data: dict[str, Any], why: str, question: str, instead: str, ctx: SkillContext | None = None) -> SkillResult:
    """Nothing opened: a question for the user before any other calendar is used."""
    out = {**data, "opened": False, "saved": False, "ask_user": True, "question": question}
    if instead:
        out["instead"] = instead
        if ctx is not None and isinstance(ctx.opened_tabs, dict):
            ctx.opened_tabs[OFFERED] = instead  # their yes means this one, whatever is in front then
    again = (f' Only after their yes, call {NAME} again with app="{instead}".' if instead else "")
    return SkillResult(False, f"Not done and nothing was opened: {why}. Ask the user exactly this question: "
                       f"\"{question}\"{again} Never put the event in another calendar without their yes.", out,
                       error=question)


def _alternative(failed: str) -> tuple[str, str]:
    """(app, question) to offer when ``failed`` cannot be used, or ("", question)."""
    from . import browsers as b

    try:
        has_browser = bool(b.INSTALLED())
    except Exception:  # noqa: BLE001
        has_browser = False
    if failed == "teams" and has_browser:
        return "teams_web", ASK_TEAMS_WEB
    if failed in ("teams", "teams_web") and _outlook_desktop():
        return "outlook", ASK_TEAMS_OUTLOOK
    if failed == "outlook" and _teams_app()[0]:
        return "teams", ASK_OUTLOOK_TEAMS
    if failed == "outlook" and has_browser:
        return "outlook_web", ASK_OUTLOOK_WEB
    if not failed and has_browser:
        return "google", ASK_GOOGLE
    return "", NO_CALENDAR


async def _event(args: dict[str, Any], ctx: SkillContext, _settled: list | None = None) -> SkillResult:
    from . import calendar_check, web

    if args.get("action") not in (None, "", "make", "delete", "change"):
        # "open" is a change that only shows the event. The runner's ``normalize`` makes it one; a call that came without
        # it made a second event of that name. Anything else is no action of this skill, and makes nothing.
        from .calendar_change import NOT_CHANGED, tidy

        args = tidy(dict(args))
        if args.get("action") not in ("delete", "change"):
            return SkillResult(False, f"Nothing was done: {NAME} has no action {str(args.get('action'))[:40]!r}. Its actions "
                               "are make, change, open and delete.", {"reason": "action"}, error=NOT_CHANGED)
    if args.get("action") in ("delete", "change"):  # an event that is there already
        from . import calendar_change

        return await calendar_change.run(args, ctx)
    from .calendar_change import serve

    serve(ctx.opened_tabs, ctx.lines)
    plan = args.get(PLAN) or {}  # an event with guests: who they are, and the user's yes to the card that listed them
    # What the question showed is what is made: the title and the calendar of the plan, where it has them.
    title = str(plan.get("title") or "") or " ".join(str(args.get("title") or "").split())[:MAX_TITLE]
    details = str(args.get("details") or "")[:MAX_DETAILS]
    location = " ".join(str(args.get("location") or "").split())[:300]
    try:
        # Each guest by one address: as the card held them at the user's yes, else as said or from the people list.
        if _settled is not None:  # on its way from Outlook to Teams: the card was settled, once, before the first try
            people, without = _settled, []
        else:
            people, without = guests.settle(plan) if plan.get(guests.KEY) else (
                guests.resolve(args.get("attendees"), lines=guests.said_lines(ctx)), None)
        approved = without is not None
        missing = [g for g in people if not g.address]
        if missing:
            return guests.unsettled(missing, NAME, "Nothing was opened")
        attendees = [g.address for g in people]
        if attendees and not approved:
            # No guest card was pressed for them (a call that came with no plan): no form is opened with a guest in it.
            return guests.unpressed(NAME, "Nothing was opened")
        # The start and the end as they were worked out before the question (``_prepare``), which is what the card and
        # the question showed. Until the fifth review of 25 Dec 2026 the user's words were read a second time here,
        # against the clock of that later moment: "in 30 minutes" with the card up for a minute was saved a minute later
        # than the card said, and "tomorrow at 4" pressed after midnight a day later, with the invitation emailed.
        when = _planned_when(plan) or parse_when(str(args.get("when") or ""), NOW(), args.get("duration"))
        zoned = _Zoned(when, ZONE())
    except guests.NotPressed:  # the card's own Yes button was not pressed: nothing with a guest is made
        return guests.unpressed(NAME, "Nothing was opened")
    except AddressUnclear as exc:  # before ValueError, which it is one of: an address is never told as a wrong time
        from .calendar_change import unclear_address

        ask = unclear_address(ctx, exc.said, "Nothing was opened")
        return SkillResult(False, ask["summary"], ask["data"], error=ask["error"])
    except ValueError as exc:  # WhenError is one
        return SkillResult(False, f"{exc} Nothing was opened. Pass when with the user's own words for the day and "
                           "time.", {"reason": "when"}, error=NO_WHEN)
    asked = str(args.get("app") or "auto")  # with guests: the calendar the question named (``_prepare`` put it here)
    opened = ctx.opened_tabs if isinstance(ctx.opened_tabs, dict) else {}
    app, personal, why = pick(asked, _said(ctx, title), str(opened.get(OFFERED) or ""))
    opened.pop(OFFERED, None)
    data: dict[str, Any] = {
        "app": app, "title": title, "date": when.start.strftime("%Y-%m-%d"),
        "weekday": long_day(when.start.date()).split()[0], "start": when.start.strftime("%H:%M"),
        "end": when.end.strftime("%H:%M"), "timezone": zoned.zone_name, "utc_offset": zoned.offset, "sent": False}
    if when.end.date() != when.start.date():
        data["end_date"] = when.end.strftime("%Y-%m-%d")
    if attendees:
        data["attendees"] = len(attendees)
    echo = _echo(title, when, zoned)
    guess = f" {when.guessed}" if when.guessed else ""
    say = f" Tell the user the exact day and times: {spoken(when)}.{guess}"
    minutes = int((when.end - when.start).total_seconds() // 60)
    why = str(plan.get("why") or why)
    again = _made_already(ctx, app, title, when, echo, data)
    if again is not None:
        return again
    log.info("%s: %s (%s), %d min, %d attendee(s)", NAME, app or "none", why,
             minutes, len(attendees))
    kept = {"minutes": minutes, "location": location, "details": details}  # for "the same event"
    # The guests by the whole address, for a result: what the card held at the yes, which may not be what the question named.
    who = guests.named(attendees, approved)
    if not app:  # nothing named, nothing in front, no calendar app: never Google Calendar without asking
        instead, question = _alternative("")
        return _ask(data, why, question, instead, ctx)

    if app == "outlook":
        from . import office

        try:
            out = await office._job("Outlook", _outlook(title, when, details, location, attendees))
        except office.OfficeError as exc:
            log.info("%s: classic Outlook failed (%s)", NAME, "OfficeError")
            if why == "classic Outlook is set up on this PC" and _teams_app()[0]:
                # Nothing named and nothing in front: Outlook was only Voxling's first guess, so Teams is no switch. Why
                # it is Teams is said as it is: the result used to go on saying "(classic Outlook is set up on this PC)".
                again = {**args, "app": "teams", PLAN: {**plan, "why": OUTLOOK_FAILED}}
                if approved:
                    # The card's answers are taken once (``guests.settle``): the guests go on as they were settled, or an
                    # address typed on the card would be lost on the way to Teams (as ``calendar_change.run`` keeps them).
                    again[PLAN][guests.KEY] = [g.to_dict() for g in people]
                return await _event(again, ctx, people if approved else None)
            instead, question = _alternative("outlook")
            return _ask({**data, "saved": False}, f"Outlook could not make it ({exc.message})", question, instead, ctx)
        data["saved"] = out.data.get("saved", False)
        calendar_check.remember(ctx, "outlook", title, when.start, saved=bool(data["saved"]),
                                seen=out.seen if out.verified else "", **kept)
        if out.verified is False:
            summary = (f"Opened the event {echo} in Outlook on this PC ({why}), but reading it back shows something "
                       f"else: {out.seen}. Tell the user it is not right yet.")
        elif data["saved"]:
            summary = (f"Made the event {echo} in Outlook on this PC ({why}) and saved it in the calendar; it is "
                       "open for the user to see. It has no attendees, so nothing was sent.")
        else:
            summary = (f"Opened the meeting {echo} in Outlook on this PC ({why}) with {len(attendees)} attendee(s). "
                       f"It is NOT sent: the user checks it and presses Send. {who}").rstrip()
        return SkillResult(True, summary + say, data, verified=out.verified, seen=out.seen)

    data["saved"] = False
    try:
        if app == "teams" and not personal:
            out = await _teams(title, when, zoned, details, location, attendees, why, data, guess, ctx)
            # A meeting with guests is told with their addresses, as the card held them at the yes: "with 1 attendee(s)"
            # named nobody, and an address typed on the card is not the one the question had.
            return replace(out, summary=f"{out.summary} {who}") if who and out.ok else out
        if app == "teams_web":
            # Teams was named and a tab called Teams was in front: taken for Teams' page by its title alone.
            unsure = asked == "teams" and why.startswith(IN_FRONT)
            out = await _teams_web(title, when, zoned, details, location, attendees, why, data, guess, args, ctx, unsure)
            if out is not None:
                return replace(out, summary=f"{out.summary} {who}") if who and out.ok else out
            # Its address says it is another site (a page about Teams): the Teams the user named, as without that tab.
            log.info("%s: the tab in front is not Teams' own page: the Teams app instead", NAME)
            data["app"] = "teams"
            out = await _teams(title, when, zoned, details, location, attendees,
                               "the calendar the user named; the tab in front is not Teams' own page", data, guess, ctx)
            return replace(out, summary=f"{out.summary} {who}") if who and out.ok else out
        if app in ("outlook_web", "teams"):
            if app == "teams":  # Teams (free) keeps its calendar in Outlook.com, which has a compose link
                why = "Teams (free) keeps its calendar in Outlook.com"
                data["app"] = "outlook_web"
                personal = True
            url = outlook_web_link(title, zoned, details, location, attendees, personal)
        else:
            from . import google_calendar

            was = await google_calendar.open_pages()
            url = google_link(title, zoned, details, location, attendees)
        where, extra = await asyncio.to_thread(_browser, url, args, ctx)
        data.update(extra)
        calendar_check.remember(ctx, data["app"], title, when.start, **kept)
        if app == "google":
            if isinstance(ctx.opened_tabs, dict):
                ctx.opened_tabs[web.GOOGLE_KEY] = True  # a correction may open this event in Google Calendar
            # Guests are saved only as the user approved them on the card; an email goes only when the card said so.
            invite = _may_invite(attendees, approved)
            # With guests, the form's own guest list is read before Save and held against what was approved.
            check = {"approved": tuple(attendees), "shown_as": guests.shown_names(people)} if invite else {}
            got = None if attendees and not invite else await google_calendar.make(
                title, when.start, was, invite and plan.get("email") is not False, **check)
            out = _google(got, title, when, echo, f"{where} ({why})", attendees, data, guess, ctx, kept)
            if invite and got is not None and got.state == "saved":
                # The event is opened again, and its guest list is held against what was approved, by whole address.
                lines = await guests.saved_card(title, when.start)
                out = guests.after_new(out, guests.compare(attendees, lines, shown_as=guests.shown_names(people),
                                                           beside=(title, details, location)), attendees)
            return out
    except web.AskBrowser as exc:
        return exc.result()
    except web.Refused as exc:
        return SkillResult(False, f"{exc.message} Nothing was made.", {**data, "opened": False}, error=NOT_OPENED)
    summary = (f"Opened a filled new event form of {LABELS['outlook_web']}{where} ({why}) for {echo}. Voxling cannot read web forms "
               "back, so it is unchecked and NOT saved: ")
    if attendees:
        # With guests the form's button sends invitations: that press is the user's own (``guests.USER_SENDS``), also
        # when they asked for the event to be saved.
        summary += (f"it has {len(attendees)} guest(s) in it, so saving it emails them. The user checks its title, day, start "
                    "time and guests and presses Send themselves: never press Send or Save on it, never type into its "
                    f"fields, and never open the calendar or the form again (it is open). {who}")
    else:
        summary += ("the user checks its title, day and start time and saves it. "
                    "Only if the user asked you to save it: look at the form and click its Save button once when it shows "
                    "the same title, day and time. Never type into its time fields, and never open the calendar or the "
                    "form again (it is open).")
    return SkillResult(True, summary + say, data, verified=None)


def _asked_for(when: When, guess: str) -> str:
    """For a result that did not see the event on the calendar: the day is what was asked for, no more."""
    return (f" It was asked for {spoken(when)}.{guess} Never tell the user that it is on that day or that it is done: the "
            "calendar was not seen showing it.")


def _made_already(ctx: SkillContext, app: str, title: str, when: When, echo: str, data: dict[str, Any]) -> SkillResult | None:
    """The very event this request has made already: a second call never makes a second one."""
    from . import calendar_check

    made = calendar_check._made(ctx)
    if not (made.get("saved") and made.get("app") == app and made["title"] == title and made["start"] == when.start
            and made.get("request") and made["request"] == getattr(ctx, "request", "")):
        return None
    log.info("%s: this request made that event already: nothing is made again", NAME)
    if made.get("seen"):
        return SkillResult(True, f"Already made for this request: {echo} in {LABELS[app]}. Nothing was made again.",
                           {**data, "saved": True}, verified=True, seen=str(made["seen"]))
    return SkillResult(True, f"Its Save was pressed already for this request: {echo} in {LABELS[app]}, but the calendar was "
                       f"not seen showing it. Nothing was made again (it could be there twice). To look: {calendar_check.NAME}.",
                       {**data, "saved": False}, verified=None)


async def _teams(title: str, when: When, zoned: _Zoned, details: str, location: str, attendees: list[str], why: str,
                 data: dict[str, Any], guess: str, ctx: SkillContext) -> SkillResult:
    """The Teams app: the filled form in the right Teams, read back, its day put right when it is another one; saved and
    looked up on the calendar when it has no attendees (nothing is sent to anyone), and moved when it landed on another
    day; with attendees left open for the user to send."""
    from . import calendar_check, event_form

    started = time.monotonic()
    route, which, apps = await asyncio.to_thread(_teams_app)
    echo = _echo(title, when, zoned)
    if not route:
        instead, question = _alternative("teams")
        return _ask(data, f"Voxling cannot open the Teams app ({which})", question, instead, ctx)
    link = teams_link(title, zoned, details, attendees, app=True)
    stop = threading.Event()  # the user's stop: nothing more is pressed or filled in

    async def off_thread(work: Callable[..., Any], *given: Any) -> Any:
        try:
            return await asyncio.to_thread(work, *given)
        except asyncio.CancelledError:
            stop.set()
            raise

    was = await asyncio.to_thread(TEAMS_BEFORE, title, when.start)
    if isinstance(was, event_form.Before):
        was.stop = stop
    if route == "new":
        ok, detail = await asyncio.to_thread(OPEN_IN_TEAMS, link, apps.new_progid)
    else:
        try:
            await asyncio.to_thread(_open_uri, link)
            ok, detail = True, ""
        except Exception as exc:  # noqa: BLE001 - web.Refused: Windows did not open it
            ok, detail = False, str(getattr(exc, "message", "") or type(exc).__name__)
    data["teams"] = route
    if not ok:
        log.info("%s: Teams did not open the link (%s)", NAME, detail[:80])
        instead, question = _alternative("teams")
        return _ask(data, f"Windows did not open the Teams form ({detail or 'no reason given'})", question, instead, ctx)
    minutes = int((when.end - when.start).total_seconds() // 60)

    def remember(saved: bool, seen: str = "", **more: Any) -> None:
        calendar_check.remember(ctx, "teams", title, when.start, minutes=minutes, saved=saved, seen=seen,
                                location=location, details=details, **more)

    remember(False)
    log.info("%s: the form was opened in %s", NAME, which)
    verified, seen, *left = await off_thread(TEAMS_FORM, title, when.start, TEAMS_FORM_WAIT_S, was)
    say = f" Tell the user the exact day and times: {spoken(when)}.{guess}"
    asked = _asked_for(when, guess)
    lost = " Teams has no place field in this form, so the location was left out." if location else ""
    where = f" in {which} ({why})"
    if left:
        return SkillResult(True, f"NOT made: Teams opened no new form for {echo}{where}. A form that was open before, not "
                           f"saved, is still there: {seen}. Voxling left it as it is. Tell the user, and ask them to save or "
                           "close that form; then call this again." + asked, data, verified=False, seen=seen)
    if verified is False:
        return SkillResult(True, f"Opened a new Teams meeting form{where} for {echo}, but it reads differently: "
                           f"{seen}. It is NOT saved. Tell the user plainly what it reads and that it is not right yet; "
                           "never type into its fields and never call this again (the form is open)." + asked, data,
                           verified=False, seen=seen)
    if verified is None:
        read = f" ({seen})" if seen else ""
        return SkillResult(True, f"Opened a new Teams meeting form{where} for {echo}, but Voxling could not read the "
                           f"form back{read}, so it did not save it: the form is open and NOT saved. Ask the user to check "
                           "the title, day and time and press Save (Send when it has attendees). Never type into its "
                           f"fields, click through the calendar, or call this again.{lost}" + asked, data,
                           verified=None, seen=seen)
    if attendees:
        return SkillResult(True, f"Opened a new Teams meeting form{where} for {echo} with {len(attendees)} "
                           "attendee(s). Voxling read it back: title, day and start time are right. It is NOT sent: "
                           f"the user checks it and presses Send. Never press Send for them.{lost}" + say, data,
                           verified=True, seen=seen)
    if isinstance(was, event_form.Before):
        was.until = started + was.started_s + TOTAL_S - 1.0  # what is left of the time goes to seeing the form close and the calendar
    state, saw, *spot = await off_thread(TEAMS_SAVE, title, when.start, TEAMS_SAVE_WAIT_S, was)
    log.info("%s: Teams save: %s, %.1f s in all", NAME, state, time.monotonic() - started)
    return await _after_save("teams", state, saw, spot, title, when, minutes, echo, where, lost, guess, data, ctx, remember,
                             seen)


async def _after_save(app: str, state: str, saw: str, spot: list, title: str, when: When, minutes: int, echo: str, where: str,
                      lost: str, guess: str, data: dict[str, Any], ctx: SkillContext, remember: Callable[..., None],
                      seen: str) -> SkillResult:
    """What to tell of a Teams form whose Save was pressed (``event_form.save``), in the app or in a browser."""
    from . import calendar_change, calendar_check

    say = f" Tell the user the exact day and times: {spoken(when)}.{guess}"
    asked = _asked_for(when, guess)
    if state == "saved":
        data["saved"] = True
        remember(True, saw, looked={"when": time.monotonic(), "state": "saved", "seen": saw})
        return SkillResult(True, f"Made the event {echo} in Teams{where}: Voxling read the form back, pressed its "
                           f"Save button, went to the calendar and found the event there ({saw}). It has no attendees, "
                           f"so nothing was sent.{lost}" + say, data, verified=True, seen=saw)
    if state == "elsewhere":
        remember(True)
        (day, at), = spot
        landed = f"{long_day(day)} at {at}"
        try:
            moved = await calendar_change.move_new(app, title, day, at, when.start, minutes, ctx)
        except Exception as exc:  # noqa: BLE001 - the event is saved: the user hears where, whatever went wrong here
            log.warning("%s: moving the new event failed (%s)", NAME, type(exc).__name__)
            moved = None
        log.info("%s: the new event was on %s %s; moved: %s", NAME, day, at, moved is not None and moved.verified)
        if moved is not None and moved.ok and moved.verified is True:
            data.update(saved=True, moved_from=f"{day} {at}")
            remember(True, moved.seen)
            return SkillResult(True, f"Made the event {echo} in Teams{where}. Teams had put it on {landed}, so Voxling moved "
                               f"it and looked again: {moved.seen}. It has no attendees, so nothing was sent.{lost} Tell the "
                               f"user in one short sentence that it landed {'at another time' if day == when.start.date() else 'on the other day'} "
                               "first and was moved." + say, data,
                               verified=True, seen=moved.seen)
        if moved is not None and moved.data.get("saved"):  # moved and saved, and then not seen where it should be
            for key in ("date", "weekday", "start", "end"):
                data.pop(key, None)
            data.update(saved=True, moved_from=f"{day} {at}")
            wrong = moved.verified is False
            return SkillResult(not wrong, f"Teams had put the new event on {landed} instead of {spoken(when)}, so Voxling moved it "
                               f"and saved it, but the calendar was not seen showing it there: {moved.seen}. Tell the user "
                               f"exactly this, and never that it is on the right day. To look again: {calendar_check.NAME}. Never "
                               "make it again.", data, verified=moved.verified, seen=moved.seen, error=OTHER_DAY if wrong else "")
        # What the calendar shows is what is remembered: "it" is the event as it is now.
        calendar_check.remember(ctx, app, title, datetime.combine(day, datetime.strptime(at, "%H:%M").time()),
                                minutes=minutes, saved=True)
        data.update(saved=True, date=day.isoformat(), weekday=long_day(day).split()[0], start=at)
        data.pop("end", None)
        tried = f" Moving it did not work: {moved.summary}" if moved is not None else ""
        return SkillResult(False, f"NOT as asked: the event was asked for {spoken(when)}, but Teams has it on {landed} ({saw}), "
                           f"and Voxling could not move it.{tried} Tell the user plainly that the event is on {landed}, not at the "
                           "time they asked for, and offer to move it. Only when they say yes: "
                           f'{NAME} with action="change", when="{day} {at}" and new_when="{when.start:%Y-%m-%d %H:%M}". Never '
                           "make it again.", data, verified=False, seen=saw, error=OTHER_DAY)
    if state == "other_time":
        # The only one of that name that day is at another time: the new one, or one that was there before. Never moved
        # without a word, and never told as only "not confirmed" (27 Dec 2026: 17:00 was asked for, and it stood at 20:00).
        remember(True)
        (day, at), = spot
        return SkillResult(False, f"NOT seen at the time asked: Save was pressed for {echo} in Teams{where} and the form closed, but "
                           f"{saw}. It is either the new event, which Teams put at another time, or one that was there before. "
                           f"Tell the user both times plainly: they asked for {when.start:%H:%M}, and the calendar shows {at}. "
                           f'Offer to move it; only when they say yes: {NAME} with action="change", when="{day} {at}" and '
                           f'new_when="{when.start:%Y-%m-%d %H:%M}". Never make it again.{lost}', {**data, "shown": f"{day} {at}"},
                           verified=False, seen=saw, error=OTHER_DAY)
    if state == "unseen":
        # The form closed, and there was no calendar to look in: one answer, and no second look for it.
        remember(True, looked={"when": time.monotonic(), "state": "unseen", "why": saw})
        return SkillResult(True, f"Opened the form for {echo} in Teams{where}, checked it and pressed Save, and the form "
                           f"closed, as it does when Teams has saved. Voxling could not look at the calendar to see the event "
                           f"there: {saw}. Tell the user in one or two short sentences that it should be saved, and why the "
                           f"calendar could not be looked at. Do not call {calendar_check.NAME} for it now (it would end the "
                           f"same way), and never call this again for it (it would make a second event).{lost}" + asked,
                           data, verified=None, seen=saw)
    if state == "pressed":
        # Save was pressed, and a form is still open: saved late, or not at all. Remembered as pressed, so that nothing
        # makes it a second time; told as not known, never as "not saved" (it may be) and never as saved.
        remember(True)
        return SkillResult(True, f"Opened the form for {echo} in Teams{where}, checked it (title, day and start time are "
                           f"right) and pressed Save, but {saw}. It is NOT known whether it is saved. Tell the user "
                           "exactly that, and to look at the form: when it is still open it is not saved, and they press "
                           f"Save there; when it has closed it is saved. To look at the calendar: {calendar_check.NAME} (it "
                           f"only reads). Never call this again for it (it could make a second event).{lost}" + asked,
                           data, verified=None, seen=f"{seen}; {saw}")
    if state == "stopped":
        return SkillResult(False, f"Stopped before the event {echo} was saved in Teams{where}: its form is open and NOT "
                           "saved. Tell the user so.", data, verified=False, error=NOT_OPENED)
    if state == "unconfirmed":
        remember(True)
        return SkillResult(True, f"Opened the form for {echo} in Teams{where}, checked it and pressed Save; the form "
                           f"closed, but Voxling could not find the event in the calendar to confirm it ({saw}). Tell "
                           "the user it should be saved but was not confirmed, and what was looked at. To look again: "
                           f"{calendar_check.NAME} (it only reads). Never call this again for it (it would make a "
                           f"second event).{lost}" + asked, data,
                           verified=None, seen=saw)
    return SkillResult(True, f"Opened the form for {echo} in Teams{where} and checked it (title, day and start time "
                       f"are right), but could not save it: {saw}. The form is open and NOT saved: ask the user to "
                       f"press Save. Never call this again (the form is open).{lost}" + asked, data, verified=None,
                       seen=f"{seen}; {saw}")


async def _teams_web(title: str, when: When, zoned: _Zoned, details: str, location: str, attendees: list[str], why: str,
                     data: dict[str, Any], guess: str, args: dict[str, Any], ctx: SkillContext,
                     unsure: bool = False) -> SkillResult | None:
    """Teams in a browser: in the Teams tab the user has open, else through Teams' own link; read back, saved and looked
    up like the app's (``event_form.web_make``). With attendees it is left open for the user to send. ``unsure``: the
    browser was only taken because a tab called Teams is in front; None when that tab's address is another site (nothing
    was opened or pressed)."""
    from . import calendar_check, event_form

    started = time.monotonic()
    echo = _echo(title, when, zoned)
    minutes = int((when.end - when.start).total_seconds() // 60)
    link = teams_link(title, zoned, details, attendees, app=False)
    opened: dict[str, Any] = {}

    def open_link() -> None:
        where, extra = _browser(link, args, ctx)
        opened.update(extra, where=where)

    def remember(saved: bool, seen: str = "", **more: Any) -> None:
        calendar_check.remember(ctx, "teams_web", title, when.start, minutes=minutes, saved=saved, seen=seen,
                                location=location, details=details, **more)

    remember(False)
    got = await event_form.web_make(title, when.start, minutes, plain=not (attendees or details), sends=bool(attendees),
                                    open_link=open_link, until=started + TOTAL_S - 1.0, unsure=unsure)
    if got.state == "not_teams":
        return None
    data.update({k: v for k, v in opened.items() if k != "where"})
    data["teams"] = "web"
    log.info("%s: Teams in a browser (%s): %s, %.1f s in all", NAME, got.how or "nothing opened", got.state,
             time.monotonic() - started)
    how = "in the Teams tab that is open" if got.how == "tab" else f"in a new tab{opened.get('where', '')}"
    where = f" on the web, {how} ({why})"
    asked = _asked_for(when, guess)
    lost = got.lost + (" Teams has no place field in this form, so the location was left out." if location else "")
    if got.state == "sign_in":
        return SkillResult(False, f"NOT made: Teams on the web opened{opened.get('where', '')} and asks the user to sign in "
                           "first, so there is no form yet. Tell the user to sign in to Teams in that tab; then call this "
                           "again.", {**data, "opened": True}, verified=False, error=SIGN_IN)
    if got.state == "stopped":
        return SkillResult(False, f"Stopped before the event {echo} was saved in Teams{where}. Tell the user it is not "
                           "saved.", data, verified=False, error=NOT_OPENED)
    if got.state == "slow":
        # In the tab nothing was pressed yet; by the link a New event press in the tab may have come before (``lost``).
        done = "Nothing was pressed and no form was opened." if got.how == "tab" else "Teams' link was not opened."
        return SkillResult(False, f"NOT made: Teams on the web answered too slowly ({got.seen}), so there was not enough "
                           f"time left to make {echo} there and see it saved. {done}{lost} Tell the user so in one short "
                           "sentence; they can ask again, or ask for it in the Teams app.", {**data, "opened": False},
                           verified=False, error=NOT_OPENED)
    if got.state == "left":
        return SkillResult(True, f"NOT made: a new event's form that was open before, not saved, is still there in Teams on "
                           f"the web: {got.seen}. Voxling left it as it is. Tell the user, and ask them to save or close "
                           "that form; then call this again." + asked, data, verified=False, seen=got.seen)
    if got.state == "wrong":
        return SkillResult(True, f"Opened a new Teams meeting form{where} for {echo}, but it reads differently: "
                           f"{got.seen}. It is NOT saved. Tell the user plainly what it reads and that it is not right yet; "
                           "never type into its fields and never call this again (the form is open)." + asked, data,
                           verified=False, seen=got.seen)
    if got.state == "unread":
        read = f" ({got.seen})" if got.seen else ""
        return SkillResult(True, f"Opened Teams{where} for {echo}, but Voxling could not read a new event's form "
                           f"there{read}: it is NOT saved. Tell the user so, and ask them to check that tab. Never "
                           f"click through the calendar, and never call this again.{lost}" + asked, data, verified=None,
                           seen=got.seen)
    if got.state == "open":
        say = f" Tell the user the exact day and times: {spoken(when)}.{guess}"
        return SkillResult(True, f"Opened a new Teams meeting form{where} for {echo} with {len(attendees)} "
                           "attendee(s). Voxling read it back: title, day and start time are right. It is NOT sent: "
                           f"the user checks it and presses Send. Never press Send for them.{lost}" + say, data,
                           verified=True, seen=got.seen)
    return await _after_save("teams_web", got.state, got.seen, [got.spot] if got.spot else [], title, when, minutes, echo,
                             where, lost, guess, data, ctx, remember, got.seen)


def _google(got: Any, title: str, when: When, echo: str, where: str, attendees: list[str], data: dict[str, Any],
            guess: str, ctx: SkillContext, kept: dict[str, Any]) -> SkillResult:
    """What came of a new event in Google Calendar (``google_calendar.Made``; None: it was not touched, because it has
    guests and the user was not asked about inviting them)."""
    from . import calendar_check

    label, asked = LABELS["google"], _asked_for(when, guess)
    say = f" Tell the user the exact day and times: {spoken(when)}.{guess}"
    never = " Never type into its fields, and never call this again (the form is open)."
    if got is None:
        return SkillResult(True, f"Opened a filled new event form of {label}{where} for {echo} with {len(attendees)} guest(s). "
                           "It is NOT saved and nothing was sent: saving it can email the guests, so the user checks it and "
                           "saves it." + never + asked, data, verified=None)
    log.info("%s: Google Calendar: %s", NAME, got.state)
    data["sent"] = got.sent
    mail = (f" The invitation went to its {len(attendees)} guest(s), as the user agreed." if got.sent else
            f" Google Calendar asked about an email to its {len(attendees)} guest(s), and none was sent, as the user said; "
            "the event may still show on their calendars." if attendees and getattr(got, "asked", False) else
            f" Google Calendar did not ask about inviting its {len(attendees)} guest(s), so it is not known whether they "
            "got an email." if attendees else " It has no guests, so nothing was sent.")
    if got.state in ("saved", "other_time", "unconfirmed"):
        calendar_check.remember(ctx, "google", title, when.start, saved=True, seen=got.seen if got.state == "saved" else "", **kept)
    if got.state == "saved":
        data["saved"] = True
        return SkillResult(True, f"Made the event {echo} in {label}{where}: Voxling read the form back, saved it and found it on "
                           f"the calendar ({got.seen}).{mail}" + say, data, verified=True, seen=got.seen)
    if got.state == "other_time":
        data["saved"] = True
        return SkillResult(False, f"Saved {echo} in {label}{where}, but {got.seen}. The account may be set to another time zone. "
                           f"Tell the user the day and time the calendar shows; do not change it unless they ask.{mail}",
                           data, verified=False, seen=got.seen, error=OTHER_DAY)
    if got.state == "unconfirmed":
        return SkillResult(True, f"Read the form for {echo} in {label}{where}, and pressed Save; the form closed, but the event "
                           f"was not seen on the calendar ({got.seen}). Tell the user it should be saved but was not confirmed. "
                           f"Never call this again for it (it would make a second event).{mail}" + asked, data,
                           verified=None, seen=got.seen)
    if got.state == "wrong":
        return SkillResult(True, f"Opened a new event form of {label}{where} for {echo}, but it reads differently: {got.seen}. It "
                           "is NOT saved. Tell the user plainly what it reads and that it is not right yet." + never + asked,
                           data, verified=False, seen=got.seen)
    if got.state == "guests":
        # Its guests are read before Save (``guests.form_guests``): it is not saved with a guest the user did not approve.
        return SkillResult(False, f"Opened a new event form of {label}{where} for {echo}, but its guests are NOT the ones the "
                           f"user approved: {got.seen}. Save was NOT pressed: the event is not saved and nobody was invited. "
                           "Tell the user exactly this, with each address in full. The form is open: they can put its guests "
                           "right and press Save themselves. Never press Save or Send on it yourself, and never start a "
                           "screen job for it." + never + asked, data, verified=False, seen=got.seen, error="guests")
    if got.state == "unsaved":
        return SkillResult(True, f"Opened a new event form of {label}{where} for {echo} and read it (title, day and start time are "
                           f"right), but could not save it: {got.seen}. It is open and NOT saved: ask the user to press Save."
                           + never + asked, data, verified=None, seen=got.seen)
    return SkillResult(True, f"Opened a filled new event form of {label}{where} for {echo}, but Voxling could not read it "
                       f"({got.seen}), so it did not save it: it is open and NOT saved. Tell the user so. If they ask you to "
                       "save it: look at the form and click its Save button once, only when it shows the same title, day and "
                       "time." + never + asked, data, verified=None, seen=got.seen)


def read_form(elements: list[Any], subject: str, start: datetime) -> tuple[bool | None, str]:
    """(verified, seen) of an event form's controls (``event_form.Form.judge``): True only when its title, its day and
    its start time were all read and are the ones asked for."""
    from . import event_form

    form = event_form.read(elements, start.date())
    return form.judge(subject, start) if form is not None else (None, "")


_SHORTCUT = re.compile(r"\s*[(\[,]?\s*(?:ctrl|strg|alt|cmd)\s*\+\s*[^)\]]{1,12}[)\]]?\s*$", re.I)


def plain_name(name: Any) -> str:
    """A control's name in lower case, without the keyboard shortcut some pages write after it ("Save (Ctrl+S)")."""
    return " ".join(_SHORTCUT.sub("", str(name or "")).casefold().split())


def save_like(name: Any) -> bool:
    return plain_name(name) in SAVE_NAMES


def save_button(elements: list[Any], offscreen: Any = ()) -> Any:
    """The form's Save control, or None: enabled, named exactly Save in a language Voxling speaks (a keyboard shortcut
    after it or not), a button, or a menu item as a command bar has them. Never Send. ``offscreen``: the ``n`` of the
    ones out of view (a page lists those too); one in view is taken before them. Two that can be it: none, so that
    another form's Save is never pressed."""
    found = [e for e in elements if getattr(e, "role", "") in ("button", "menuitem") and getattr(e, "enabled", True)
             and save_like(getattr(e, "name", ""))]
    seen = [e for e in found if getattr(e, "n", None) not in offscreen] or found
    return seen[0] if len(seen) == 1 else None


async def _one_event(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    """One request of the user's, for what ``calendar_check`` sends in one at most (``CLICKS_REQUEST``): it goes on
    from the finding of the event (``_one_prepare``) where there was one."""
    from . import calendar_check

    with calendar_check.request(str(getattr(ctx, "request", "") or ""), goes_on=True):
        return await _event(args, ctx)


async def _one_prepare(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    from . import calendar_check

    with calendar_check.request(str(getattr(ctx, "request", "") or "")):
        return await _prepare(args, ctx)


async def _prepare(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    """Deleting or changing an event: it is found before the user is asked anything (``calendar_change``). A new one
    with guests in Google Calendar: who would be invited, for the one question (``_risk``)."""
    from . import calendar_change, web

    if args.get("action") in ("delete", "change"):
        return await calendar_change.prepare(args, ctx)
    args = {k: v for k, v in args.items() if k != PLAN}
    if ctx.mode not in ("background", "drive"):
        return args
    if not args.get("attendees"):
        # Without guests there is no question, but the words for the time are still read once, here: the step that
        # makes the event takes the start from the plan and never asks the clock again.
        try:
            return {**args, PLAN: {"when": _when_plan(parse_when(str(args.get("when") or ""), NOW(), args.get("duration")))}}
        except ValueError:
            return args  # said when it runs, and nothing is made then
    try:
        when = parse_when(str(args.get("when") or ""), NOW(), args.get("duration"))
        title = " ".join(str(args.get("title") or "").split())[:MAX_TITLE]
        opened = ctx.opened_tabs if isinstance(ctx.opened_tabs, dict) else {}
        app, _personal, why = pick(str(args.get("app") or "auto"), _said(ctx, title), str(opened.get(OFFERED) or ""))
        # Who they are: an address as it was said, else the user's own people list (``guests``). Nothing is guessed.
        people = guests.resolve(args["attendees"], lines=guests.said_lines(ctx))
        if not app or not people:
            return args
        tab: tuple[str, ...] = ()
        if app == "google":
            choice = await asyncio.to_thread(web.pick_browser, args, ctx, google_link(title, _Zoned(when, ZONE())), NAME)
            # A name nobody knows yet: Google Calendar's own suggestions, in the browser the event itself is made in.
            people, looked = await guests.lookup(people, args, ctx, browser=choice.browser)
            tab = guests.tab_note(looked)  # its blank page could not be closed again: said on the card
    except (ValueError, web.AskBrowser, web.Refused):
        return args  # said when it runs, and nothing is saved then
    guests.log_found(people, "a new event")
    plan = {"title": title, "start": when.start.isoformat(), "why": why, "app": app, "when": _when_plan(when)}
    if app == "google":
        from .calendar_change import NO_INVITE
        from .event_words import says_no_email

        plan["email"] = not says_no_email(ctx.request)
        plan.update(guests.found(people, emails=plan["email"], notice=(INVITES if plan["email"] else NO_INVITE, *tab),
                                 scope=guests.scope(ctx, plan)))
    else:
        plan.update(guests.found(people, emails=None, notice=(guests.USER_SENDS,), scope=guests.scope(ctx, plan)))
    return {**args, "app": app, PLAN: {**plan, "invite": guests.addresses(plan)}}


def _when_plan(when: When) -> dict[str, Any]:
    """A start and an end as the plan keeps them, from the one reading of the user's words (``_prepare``)."""
    return {"start": when.start.isoformat(), "end": when.end.isoformat(), "guessed": when.guessed, "sure": when.sure,
            "said_length": when.said_length, "interpreted": when.interpreted}


def _may_invite(attendees: Any, approved: bool) -> bool:
    """A new event's form with guests is saved only when the guest card's own Yes button approved them. Without it the
    form is left open and unsaved. (The step returns before any form opens when guests came with no pressed card; this
    is the second lock, at the one place that presses Save. A function of its own so that a test holds it: the fifth
    review took ``and approved`` out, and no test noticed.)"""
    return bool(attendees) and approved is True


def _planned_when(plan: dict[str, Any]) -> When | None:
    """The start and the end the plan holds, or None for a call that came without one."""
    kept = plan.get("when")
    try:
        if not isinstance(kept, dict):
            return None
        return When(datetime.fromisoformat(str(kept["start"])), datetime.fromisoformat(str(kept["end"])),
                    str(kept.get("guessed") or ""), bool(kept.get("sure", True)), bool(kept.get("said_length")),
                    str(kept.get("interpreted") or ""))
    except (KeyError, TypeError, ValueError):
        return None


def _risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    from voxling.core import allow_all

    from . import calendar_change

    plan = args.get(PLAN) or {}
    if plan.get(guests.KEY) and args.get("action") not in ("delete", "change"):
        # The guest card: every guest with the whole address, and whether an invitation is emailed. Invitations never go
        # without a yes: with Allow everything on, a "send" would not be asked about.
        return Risk("confirm", guests.reason(plan), "" if allow_all.active(ctx.settings) else "send", permission="send")
    return calendar_change.risk(args, ctx)


def _describe(args: dict[str, Any]) -> str:
    if args.get("action") in ("delete", "change"):
        from . import calendar_change

        return calendar_change.describe(args)
    plan = args.get(PLAN) or {}
    if plan.get(guests.KEY):
        people = guests.people_text(plan)  # every address: the user says yes to each of them
        when = shown(datetime.fromisoformat(plan["start"]))
        if plan.get("app") != "google":
            return fmt("Open the meeting \"{title}\", {when}, with {people}", title=plan["title"], when=when, people=people)
        return fmt("Save \"{title}\", {when}, and invite {people}", title=plan["title"], when=when, people=people)
    where = LABELS.get(str(args.get("app") or ""), "the calendar in front")
    return f"Make the calendar event \"{args.get('title') or ''}\" for {args.get('when') or '?'} in {where}, " \
           "without sending anything."


_SKILL = register(FunctionSkill(
    NAME,
    "Make, change or delete a calendar event or meeting in Teams, Outlook or Google Calendar, the one in front or named, "
    "or open one. A new event is saved and looked up; with attendees Voxling asks the user or leaves Send to them. change: "
    "also guests, place, description. Deleting asks the user itself. When it asks a question, ask the user. Never click "
    "through a calendar for this.",
    {"type": "object", "properties": {
        "title": {"type": "string", "maxLength": MAX_TITLE},
        "when": {"type": "string", "maxLength": 200,
                 "description": "The user's own words for the day and time, untranslated (\"tomorrow at 4pm\", "
                                "\"next Monday 10 to 11\", \"غدا الساعة 4\"): Voxling works out the date."},
        "duration": {"type": "integer", "minimum": 1, "maximum": 1440, "description": "Minutes; default 60."},
        "app": {"type": "string", "enum": list(APPS),
                "description": "Only a calendar the user named, or the one the user said yes to after this skill "
                               "asked (\"teams_web\": Teams in the browser)."},
        "attendees": {"type": "array", "items": {"type": "string"}, "maxItems": 50,
                      "description": "Guests as the user said them: a name (\"Sara\") or an email address (\"sam at example dot "
                                     "com\"). Never an address you made up: Voxling finds it and asks the user. Invited only "
                                     "after their yes or their Send. change: guests to add."},
        "remove_guests": {"type": "array", "items": {"type": "string"}, "maxItems": 50,
                          "description": "change: guests to take out."},
        "location": {"type": "string", "maxLength": 300, "description": "The place (change: the new one)."},
        "details": {"type": "string", "maxLength": MAX_DETAILS, "description": "The description (change: the new one)."},
        "action": {"type": "string", "enum": ["make", "delete", "change", "open"],
                   "description": "Always say which. delete, change or open (show it): an event that is there; title and "
                                  "when are its name, day and time as they are now."},
        "show": {"type": "boolean", "x-unlisted": True, "description": "Voxling's own: action open."},
        "new_when": {"type": "string", "maxLength": 200,
                     "description": "change: the user's own words for the new day and time."},
        "new_title": {"type": "string", "maxLength": MAX_TITLE, "description": "change: the new name."},
        "series": {"type": "string", "enum": ["this", "all"],
                   "description": "A repeating event: this one or all, only as the user said."},
        **BROWSER_PARAMS},
     "required": ["title", "when"], "additionalProperties": False},
    _one_event, _describe, _risk, prepare_fn=_one_prepare,
))
_SKILL.normalize = tidy_app  # type: ignore[attr-defined]
_SKILL.card = guests.card  # type: ignore[attr-defined]  # the guest card that goes with its question (``runner._ask``)
