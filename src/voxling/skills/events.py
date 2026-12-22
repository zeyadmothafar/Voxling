"""office.calendar_event: a calendar event or meeting from the user's own words, through the calendar's own route.

On 21 Dec the user had the Teams calendar in front and asked for "a new event for tomorrow Tuesday at 4 pm called
dummy event". The model clicked and typed through Teams' screen: the name went in twice, the event landed on
Monday, the time was never set. Now one call makes it, and never through the calendar's screen:

* the day and time come from the user's words, parsed in code on this PC's clock (``skills.when``), with the zone's
  UTC offset; the exact day and times go back in the result for the model to repeat;
* Teams: its documented deep link to a filled "new meeting" form (``https://teams.microsoft.com/l/meeting/new``,
  ISO 8601 times with the offset, spaces as %20), opened in the Teams app through its ``msteams:`` form. The form's
  title, day and start time are read back with UI Automation; an event without attendees is then saved by pressing
  the form's own Save button, and only an event found on the calendar afterwards (``calendar_check``: the Calendar
  view, the event's day, all of its hours) is reported saved;
* classic Outlook: an appointment through COM, saved in the calendar when it has no attendees, else shown as an
  unsent meeting for the user to send; Subject, Start and End are read back;
* Outlook on the web and Google Calendar: their compose links, in the browser (not read back: the result says so).

Which Teams (21 Dec): this PC runs the new Teams (the MSIX package ``MSTeams``, ``ms-teams.exe``), but the user's
choice for ``msteams:`` links still named the classic Teams (ProgId ``TeamsURL``, ``...\\Teams\\current\\Teams.exe``),
so the link started the old app, the form never showed and the result still said "the form is open". The new Teams
registers ``msteams`` under its own AppX ProgId (``Capabilities\\URLAssociations`` of its package); the link is now
opened with that ProgId (``ShellExecuteEx`` with ``lpClass``), never through a handler that is not the new Teams
when the new Teams is installed. A handler whose program is missing, or is not the Teams that is running, is stale.

Which calendar: the one the user named (``app``), else the one in front (Teams, Outlook, a calendar page in a
browser), else classic Outlook when it is set up, else Teams when it is installed. When that calendar cannot be
used, the result is a question for the user ("Open your Teams calendar on the web instead?"), never another
calendar opened without asking; Google Calendar only when the user named Google or Gmail, or has it in front.

Nothing is ever sent: invitations go only when the user presses Send. Tests replace the seams below (the window in
front, the clock, the zone, the Teams apps, the Teams opener, form reader and Save) and the Office COM layer.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from voxling.core.text import N_, fmt

from . import browsers
from .base import FunctionSkill, Risk, SkillContext, SkillResult, register
from .web import BROWSER_PARAMS
from .when import When, WhenError, long_day, parse_when, spoken

log = logging.getLogger("voxling.skills.events")

NAME = "office.calendar_event"
APPS = ("auto", "teams", "teams_web", "outlook", "outlook_web", "google")
LABELS = {"teams": "Microsoft Teams", "teams_web": "Microsoft Teams on the web", "outlook": "Outlook on this PC",
          "outlook_web": "Outlook on the web", "google": "Google Calendar"}
MAX_TITLE = 255
MAX_DETAILS = 4000
TEAMS_FORM_WAIT_S = 12.0
TEAMS_SAVE_WAIT_S = 10.0

NO_WHEN = N_("Voxling could not tell the day and time of the event from those words. Nothing was opened.")
NOT_OPENED = N_("The calendar's new event form could not be opened.")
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


def _teams_form_windows(subject: str, start: datetime, seconds: float) -> tuple[bool | None, str]:
    """Read the filled form back from the Teams window: (verified, seen). None: no form Voxling could read."""
    from voxling.win.uia import UIAElements

    deadline = time.monotonic() + seconds
    uia = UIAElements()
    try:
        last: tuple[bool | None, str] = (None, "")
        while time.monotonic() < deadline:
            for w in _teams_windows():
                try:
                    elements = list(uia.snapshot(None, w.hwnd, limit=400).elements)
                except Exception:  # noqa: BLE001 - a window that went away
                    continue
                last = read_form(elements, subject, start)
                if last[0] is not None:
                    return last
            time.sleep(0.6)
        return last
    finally:
        try:
            uia.close()
        except Exception:  # noqa: BLE001
            pass


def _teams_save_windows(subject: str, start: datetime, seconds: float) -> tuple[str, str]:
    """Press the Save button of the Teams form that shows ``subject``, then look for the event the way a person would
    (``calendar_check.look``: the Calendar view, the event's day, all of its hours, brought into view):
    ("saved", seen) only when the calendar shows it; ("unsaved", why) when the form could not be saved (it is still
    open); ("unconfirmed", seen) when the form closed but the event was not found, with what was looked at."""
    from . import calendar_check

    reader = calendar_check.READER()
    uia = reader.uia
    try:
        button = window = None
        for w in _teams_windows():
            try:
                elements = list(uia.snapshot(None, w.hwnd, limit=400).elements)
            except Exception:  # noqa: BLE001
                continue
            if read_form(elements, subject, start)[0] is not True:
                continue
            button = save_button(elements)
            if button is not None:
                window = w
                break
        if button is None:
            return "unsaved", "the Teams form shows no Save button Voxling can press"
        done = uia.act(button, "invoke")
        if not done.ok:
            return "unsaved", f"pressing Save did not work ({done.detail or done.error})"
        deadline = time.monotonic() + seconds
        open_still = True
        while open_still and time.monotonic() < deadline:
            time.sleep(0.5)
            open_still = False
            for w in _teams_windows():
                try:
                    elements = list(uia.snapshot(None, w.hwnd, limit=600).elements)
                except Exception:  # noqa: BLE001
                    continue
                if read_form(elements, subject, start)[0] is not None and save_button(elements) is not None:
                    open_still = True
        if open_still:
            return "unsaved", "the form is still open after pressing Save"
        windows = new_teams_windows()
        if not windows:
            return "unconfirmed", "the form closed after Save, but no Teams window is left to look at the calendar in"
        # The window the form was in, unless it was a window of its own that is gone now.
        hwnd = window.hwnd if any(w.hwnd == window.hwnd for w in windows) else windows[0].hwnd
        found = calendar_check.look(reader, hwnd, subject, start.date(), start.strftime("%H:%M"), fresh=True)
        seen = calendar_check.seen_text(found, subject, start.date())
        return ("saved", seen) if found.state == "found" else ("unconfirmed", f"the form closed after Save, but {seen}")
    finally:
        try:
            reader.close()
        except Exception:  # noqa: BLE001
            pass


FRONT: Callable[[], Any] = _front_windows
NOW: Callable[[], datetime] = _now
ZONE: Callable[[], Any] = _system_zone
TEAMS_APPS: Callable[[], TeamsApps] = _teams_apps_windows
OPEN_IN_TEAMS: Callable[[str, str], tuple[bool, str]] = _open_in_teams_windows
TEAMS_FORM: Callable[[str, datetime, float], tuple[bool | None, str]] = _teams_form_windows
TEAMS_SAVE: Callable[[str, datetime, float], tuple[str, str]] = _teams_save_windows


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


def teams_link(title: str, zoned: _Zoned, details: str = "", attendees: list[str] | None = None,
               app: bool = True) -> str:
    """Teams' documented "new meeting" deep link; ``app``: its msteams: form, which opens the Teams app itself."""
    query = _query([("subject", title), ("startTime", zoned.iso(0)), ("endTime", zoned.iso(1)),
                    ("content", details)])
    if attendees:
        query += "&attendees=" + ",".join(quote(a, safe="@") for a in attendees)
    return ("msteams:/l/meeting/new?" if app else "https://teams.microsoft.com/l/meeting/new?") + query


def outlook_web_link(title: str, zoned: _Zoned, details: str = "", location: str = "",
                     attendees: list[str] | None = None, personal: bool = False) -> str:
    base = ("https://outlook.live.com/calendar/0/deeplink/compose?" if personal
            else "https://outlook.office.com/calendar/deeplink/compose?")
    return base + _query([("path", "/calendar/action/compose"), ("rru", "addevent"), ("subject", title),
                          ("startdt", zoned.iso(0)), ("enddt", zoned.iso(1)), ("body", details),
                          ("location", location), ("to", ",".join(attendees or []))], keep="/@,")


def google_link(title: str, zoned: _Zoned, details: str = "", location: str = "",
                attendees: list[str] | None = None) -> str:
    return "https://calendar.google.com/calendar/r/eventedit?" + _query(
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


def named_in(words: str) -> str:
    """The calendar the user's words name ("in Teams", "my Gmail calendar"), or ""."""
    t = " ".join(str(words or "").casefold().replace("’", "'").split())
    found = [app for app, pattern in (
        ("google", _GOOGLE_WORDS),
        ("teams", _TEAMS_WORDS),
        ("outlook", r"\boutlook\b|اوتلوك|أوتلوك|آوتلوك")) if re.search(pattern, t)]
    if len(found) != 1:
        return ""
    web = re.search(r"on the web|\bweb\b|browser|navigateur|navegador|الويب|المتصفح", t)
    if found[0] == "outlook" and (web or re.search(r"outlook\.com|hotmail", t)):
        return "outlook_web"
    if found[0] == "teams" and web:
        return "teams_web"
    return found[0]


def pick(asked: str) -> tuple[str, bool, str]:
    """(app, personal account, why) for this call."""
    try:
        front, personal = _front_calendar(FRONT())
    except Exception:  # noqa: BLE001 - no window information: decide without it
        front, personal = "", False
    asked = asked if asked in APPS else "auto"
    if asked != "auto":
        if asked == "outlook" and not _outlook_desktop():
            return ("outlook_web", personal and front == "outlook_web",
                    "Outlook on this PC is the new Outlook or not set up, which Voxling cannot fill, so its calendar "
                    "opened on the web")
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
            item.Save()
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


def _attendees(value: Any) -> list[str]:
    out = []
    for raw in value if isinstance(value, list) else []:
        text = " ".join(str(raw).split())
        if not re.fullmatch(r"[^@\s<>,;:\"()\[\]\\]+@[^@\s<>,;:\"()\[\]\\]+\.[^@\s<>,;:\"()\[\]\\]+", text):
            raise ValueError(f"{text!r} is not an email address: attendees are email addresses only.")
        out.append(text)
    return out


def _echo(title: str, when: When, zoned: _Zoned) -> str:
    return f'"{title}" on {spoken(when)} ({zoned.zone_name}, UTC{zoned.offset})'


def _ask(data: dict[str, Any], why: str, question: str, instead: str) -> SkillResult:
    """Nothing opened: a question for the user before any other calendar is used."""
    out = {**data, "opened": False, "saved": False, "ask_user": True, "question": question}
    if instead:
        out["instead"] = instead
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


async def _event(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from . import calendar_check, web

    if args.get("action") in ("delete", "change"):  # an event that is there already
        from . import calendar_change

        return await calendar_change.run(args, ctx)
    title = " ".join(str(args.get("title") or "").split())[:MAX_TITLE]
    details = str(args.get("details") or "")[:MAX_DETAILS]
    location = " ".join(str(args.get("location") or "").split())[:300]
    try:
        attendees = _attendees(args.get("attendees"))
        when = parse_when(str(args.get("when") or ""), NOW(), args.get("duration"))
        zoned = _Zoned(when, ZONE())
    except ValueError as exc:  # WhenError is one
        return SkillResult(False, f"{exc} Nothing was opened. Pass when with the user's own words for the day and "
                           "time.", {"reason": "when"}, error=NO_WHEN)
    asked = str(args.get("app") or "auto")
    app, personal, why = pick(asked)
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
    log.info("%s: %s (%s), %d min, %d attendee(s)", NAME, app or "none", why,
             int((when.end - when.start).total_seconds() // 60), len(attendees))
    if not app:  # nothing named, nothing in front, no calendar app: never Google Calendar without asking
        instead, question = _alternative("")
        return _ask(data, why, question, instead)

    if app == "outlook":
        from . import office

        try:
            out = await office._job("Outlook", _outlook(title, when, details, location, attendees))
        except office.OfficeError as exc:
            log.info("%s: classic Outlook failed (%s)", NAME, "OfficeError")
            if why == "classic Outlook is set up on this PC" and _teams_app()[0]:
                # Nothing named and nothing in front: Outlook was only Voxling's first guess, so Teams is no switch.
                return await _event({**args, "app": "teams"}, ctx)
            instead, question = _alternative("outlook")
            return _ask({**data, "saved": False}, f"Outlook could not make it ({exc.message})", question, instead)
        data["saved"] = out.data.get("saved", False)
        calendar_check.remember(ctx, "outlook", title, when.start)
        if out.verified is False:
            summary = (f"Opened the event {echo} in Outlook on this PC ({why}), but reading it back shows something "
                       f"else: {out.seen}. Tell the user it is not right yet.")
        elif data["saved"]:
            summary = (f"Made the event {echo} in Outlook on this PC ({why}) and saved it in the calendar; it is "
                       "open for the user to see. It has no attendees, so nothing was sent.")
        else:
            summary = (f"Opened the meeting {echo} in Outlook on this PC ({why}) with {len(attendees)} attendee(s). "
                       "It is NOT sent: the user checks it and presses Send.")
        return SkillResult(True, summary + say, data, verified=out.verified, seen=out.seen)

    data["saved"] = False
    try:
        if app == "teams" and not personal:
            return await _teams(title, when, zoned, details, location, attendees, why, data, say, ctx)
        if app == "teams_web":
            where, extra = await asyncio.to_thread(_browser, teams_link(title, zoned, details, attendees, app=False),
                                                   args, ctx)
            data.update(extra)
            calendar_check.remember(ctx, "teams_web", title, when.start)
            return SkillResult(True, f"Opened Teams' filled new meeting form on the web{where} ({why}) for {echo}. "
                               "Voxling cannot read web forms back, so it is unchecked and NOT saved: the user checks "
                               "its title, day and start time and presses Save (Send when it has attendees). Never "
                               "type into its fields or open it again." + say, data, verified=None)
        if app in ("outlook_web", "teams"):
            if app == "teams":  # Teams (free) keeps its calendar in Outlook.com, which has a compose link
                why = "Teams (free) keeps its calendar in Outlook.com"
                data["app"] = "outlook_web"
                personal = True
            url = outlook_web_link(title, zoned, details, location, attendees, personal)
            label = LABELS["outlook_web"]
        else:
            url = google_link(title, zoned, details, location, attendees)
            label = LABELS["google"]
        where, extra = await asyncio.to_thread(_browser, url, args, ctx)
        data.update(extra)
        calendar_check.remember(ctx, data["app"], title, when.start)
        if app == "google" and isinstance(ctx.opened_tabs, dict):
            ctx.opened_tabs[web.GOOGLE_KEY] = True  # a correction may open this event in Google Calendar
    except web.AskBrowser as exc:
        return exc.result()
    except web.Refused as exc:
        return SkillResult(False, f"{exc.message} Nothing was made.", {**data, "opened": False}, error=NOT_OPENED)
    summary = (f"Opened a filled new event form of {label}{where} ({why}) for {echo}. Voxling cannot read web forms "
               "back, so it is unchecked and NOT saved: the user checks its title, day and start time and saves it. "
               "Only if the user asked you to save it: look at the form and click its Save button once when it shows "
               "the same title, day and time. Never type into its time fields, and never open the calendar or the "
               "form again (it is open).")
    return SkillResult(True, summary + say, data, verified=None)


async def _teams(title: str, when: When, zoned: _Zoned, details: str, location: str, attendees: list[str], why: str,
                 data: dict[str, Any], say: str, ctx: SkillContext) -> SkillResult:
    """The Teams app: the filled form in the right Teams, read back; saved and looked up on the
    calendar when it has no attendees (nothing is sent to anyone); with attendees left open for the user to send."""
    from . import calendar_check

    route, which, apps = await asyncio.to_thread(_teams_app)
    echo = _echo(title, when, zoned)
    if not route:
        instead, question = _alternative("teams")
        return _ask(data, f"Voxling cannot open the Teams app ({which})", question, instead)
    link = teams_link(title, zoned, details, attendees, app=True)
    if route == "new":
        ok, detail = await asyncio.to_thread(OPEN_IN_TEAMS, link, apps.new_progid)
    else:
        try:
            await asyncio.to_thread(_open_uri, link)
            ok, detail = True, ""
        except Exception as exc:  # noqa: BLE001 - web.Refused: Windows did not open it
            ok, detail = False, str(getattr(exc, "message", "") or type(exc).__name__)
    data["teams"] = route
    if ok:
        calendar_check.remember(ctx, "teams", title, when.start)
    if not ok:
        log.info("%s: Teams did not open the link (%s)", NAME, detail[:80])
        instead, question = _alternative("teams")
        return _ask(data, f"Windows did not open the Teams form ({detail or 'no reason given'})", question, instead)
    log.info("%s: the form was opened in %s", NAME, which)
    verified, seen = await asyncio.to_thread(TEAMS_FORM, title, when.start, TEAMS_FORM_WAIT_S)
    lost = " Teams has no place field in this form, so the location was left out." if location else ""
    where = f" in {which} ({why})"
    if verified is False:
        return SkillResult(True, f"Opened a new Teams meeting form{where} for {echo}, but it reads differently: "
                           f"{seen}. It is NOT saved. Tell the user it is not right yet; never type into its fields "
                           "and never call this again (the form is open)." + say, data, verified=False, seen=seen)
    if verified is None:
        return SkillResult(True, f"Opened a new Teams meeting form{where} for {echo}, but Voxling could not read the "
                           "form back, so it did not save it: the form is open and NOT saved. Ask the user to check "
                           "the title, day and time and press Save (Send when it has attendees). Never type into its "
                           f"fields, click through the calendar, or call this again.{lost}" + say, data,
                           verified=None, seen=seen)
    if attendees:
        return SkillResult(True, f"Opened a new Teams meeting form{where} for {echo} with {len(attendees)} "
                           "attendee(s). Voxling read it back: title, day and start time are right. It is NOT sent: "
                           f"the user checks it and presses Send. Never press Send for them.{lost}" + say, data,
                           verified=True, seen=seen)
    state, saw = await asyncio.to_thread(TEAMS_SAVE, title, when.start, TEAMS_SAVE_WAIT_S)
    log.info("%s: Teams save: %s", NAME, state)
    if state == "saved":
        data["saved"] = True
        return SkillResult(True, f"Made the event {echo} in Teams{where}: Voxling read the form back, pressed its "
                           f"Save button, went to the calendar and found the event there ({saw}). It has no attendees, "
                           f"so nothing was sent.{lost}" + say, data, verified=True, seen=saw)
    if state == "unconfirmed":
        return SkillResult(True, f"Opened the form for {echo} in Teams{where}, checked it and pressed Save; the form "
                           f"closed, but Voxling could not find the event in the calendar to confirm it ({saw}). Tell "
                           "the user it should be saved but was not confirmed, and what was looked at. To look again: "
                           f"{calendar_check.NAME} (it only reads). Never call this again for it (it would make a "
                           f"second event).{lost}" + say, data,
                           verified=None, seen=saw)
    return SkillResult(True, f"Opened the form for {echo} in Teams{where} and checked it (title, day and start time "
                       f"are right), but could not save it: {saw}. The form is open and NOT saved: ask the user to "
                       f"press Save. Never call this again (the form is open).{lost}" + say, data, verified=None,
                       seen=f"{seen}; {saw}")


# A day in a form or a calendar entry: 12/22/2026 or 22/12/2026 (which is meant is not told: both are taken),
# 2026-12-22, "Dec 22, 2026", "December 22", "22 December 2026".
_MONTHS = {m: i for i, names in enumerate((
    ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"),
    ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
    ("dec", "december")), 1) for m in names}
_MONTH = "|".join(sorted(_MONTHS, key=len, reverse=True))
_CLOCK = r"(?<![\d:])\d{1,2}(?::\d{2})(?:\s*[ap]\.?m\.?)?(?![\d])|(?<![\d:])\d{1,2}\s*[ap]\.?m\.?"


def dates_in(text: str, year: int) -> set[date]:
    """Every day the text may mean."""
    t = " ".join(str(text or "").casefold().split())
    out: set[date] = set()

    def add(y: int, m: int, d: int) -> None:
        try:
            out.add(date(y, m, d))
        except ValueError:
            pass

    for a, b, y in re.findall(r"(?<!\d)(\d{1,2})[/.](\d{1,2})[/.](\d{4})(?!\d)", t):
        add(int(y), int(a), int(b))
        add(int(y), int(b), int(a))
    for y, m, d in re.findall(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)", t):
        add(int(y), int(m), int(d))
    for m, d, y in re.findall(rf"\b({_MONTH})\.? (\d{{1,2}})(?:st|nd|rd|th)?(?:,? (\d{{4}}))?", t):
        add(int(y or year), _MONTHS[m], int(d))
    for d, m, y in re.findall(rf"(?<!\d)(\d{{1,2}}) ({_MONTH})\.?(?:,? (\d{{4}}))?", t):
        add(int(y or year), _MONTHS[m], int(d))
    return out


def clocks_in(text: str) -> list[str]:
    """Every clock time in the text, as HH:MM."""
    from .calendar_event import clock_time

    out = []
    for raw in re.findall(_CLOCK, str(text or ""), re.I):
        try:
            out.append(clock_time(raw))
        except ValueError:
            continue
    return out


def read_form(elements: list[Any], subject: str, start: datetime) -> tuple[bool | None, str]:
    """(verified, seen) from a Teams form's controls: its title field, its start time (a "Start time" field, or one
    control that shows the day and the times, as Teams' quick form does: "Mon 12/21/2026 10:00 PM - 10:30 PM") and
    its start day when the form shows it."""
    title_values = [str(e.value or "") for e in elements
                    if getattr(e, "role", "") in ("field", "combobox") and not getattr(e, "secure", False)
                    and re.search(r"title|subject|عنوان|titre|t[ií]tulo|titel", str(e.name or ""), re.I)]
    times: list[str] = []
    days: list[set[date]] = []
    for e in elements:
        role = getattr(e, "role", "")
        name = str(getattr(e, "name", "") or "").casefold()
        value = str(getattr(e, "value", "") or "")
        if role in ("field", "combobox") and value and re.search(
                r"start|begin|البدء|البداية|début|debut|inicio", name):
            if re.search(r"time|heure|hora|tijd|وقت", name):
                times.extend(clocks_in(value)[:1] or ([value] if re.fullmatch(r"\d{1,2}:\d{2}", value) else []))
            elif re.search(r"date|day|fecha|datum|تاريخ|jour", name):
                found = dates_in(value, start.year)
                if found:
                    days.append(found)
        elif role in ("button", "combobox", "field") and not getattr(e, "secure", False):
            both = f"{getattr(e, 'name', '') or ''} {value}"
            # one control with a day and a time range: the quick form's "Mon 12/21/2026 10:00 PM - 10:30 PM"
            ranged = re.search(r"(?:\d|[ap]\.?m\.?)\s*[-–]\s*\d", both, re.I)
            if re.search(r"\d{1,2}/\d{1,2}/\d{4}", both) and ranged and clocks_in(both):
                times.append(clocks_in(both)[0])
                found = dates_in(both, start.year)
                if found:
                    days.append(found)
    if not title_values and not times:
        return None, ""
    want = start.strftime("%H:%M")
    title_ok = any(" ".join(v.split()) == " ".join(subject.split()) for v in title_values)
    time_ok = want in times
    day_ok = all(start.date() in d for d in days)
    seen = (f"the form's title reads {(title_values[0] if title_values else '(none)')[:60]!r}, its start time "
            f"{times[0] if times else '(not found)'}")
    if days:
        seen += f", its day {'matches' if day_ok else 'is another day'}"
    if title_values and times:
        return title_ok and time_ok and day_ok, seen
    wrong = (title_values and not title_ok) or (times and not time_ok) or not day_ok
    return (False, seen) if wrong else (None, seen)


def save_button(elements: list[Any]) -> Any:
    """The form's Save button (enabled, named exactly Save in a language Voxling speaks), or None. Never Send."""
    found = [e for e in elements if getattr(e, "role", "") == "button" and getattr(e, "enabled", True)
             and " ".join(str(getattr(e, "name", "") or "").casefold().split()) in SAVE_NAMES]
    return found[0] if len(found) == 1 else None


def saved_event(elements: list[Any], subject: str, start: datetime) -> str:
    """What the calendar shows for the saved event ("Event icon, dummy event, 4:00 PM to 5:00 PM, ..."): an entry
    naming the title and the start time (and, when it names a day, the right day), else ""."""
    want, name_of = start.strftime("%H:%M"), " ".join(subject.casefold().split())
    for e in elements:
        if getattr(e, "role", "") in ("field", "combobox"):
            continue  # a form field holding the title is not the calendar's entry
        text = " ".join(str(getattr(e, "name", "") or "").split())
        if name_of not in text.casefold() or want not in clocks_in(text)[:2]:
            continue
        days = dates_in(text, start.year)
        if days and start.date() not in days:
            continue
        return f"the calendar shows {text[:90]!r}"
    return ""


async def _prepare(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    """Deleting or changing an event: it is found before the user is asked anything (``calendar_change``)."""
    from . import calendar_change

    return await calendar_change.prepare(args, ctx)


def _risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    from . import calendar_change

    return calendar_change.risk(args, ctx)


def _describe(args: dict[str, Any]) -> str:
    if args.get("action") in ("delete", "change"):
        from . import calendar_change

        return calendar_change.describe(args)
    where = LABELS.get(str(args.get("app") or ""), "the calendar in front")
    return f"Make the calendar event \"{args.get('title') or ''}\" for {args.get('when') or '?'} in {where}, " \
           "without sending anything."


register(FunctionSkill(
    NAME,
    "Make, change or delete a calendar event or meeting in Teams, Outlook or Google Calendar, the one in front or "
    "named. A new event without attendees is saved and read back; with attendees the user sends it. "
    "Deleting asks the user itself. When it asks a question, ask the user. Never click through a calendar for this.",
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
                      "description": "Email addresses; they are invited only when the user presses Send."},
        "location": {"type": "string", "maxLength": 300},
        "details": {"type": "string", "maxLength": MAX_DETAILS},
        "action": {"type": "string", "enum": ["make", "delete", "change"],
                   "description": "Always say which. delete or change: an event that is there; title and when are its "
                                  "name, day and time as they are now."},
        "new_when": {"type": "string", "maxLength": 200,
                     "description": "change: the user's own words for the new day and time."},
        "new_title": {"type": "string", "maxLength": MAX_TITLE, "description": "change: the new name."},
        "series": {"type": "string", "enum": ["this", "all"],
                   "description": "A repeating event: this one or all, only as the user said."},
        **BROWSER_PARAMS},
     "required": ["title", "when"], "additionalProperties": False},
    _event, _describe, _risk, prepare_fn=_prepare,
))
