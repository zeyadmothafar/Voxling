"""office.calendar_event: a calendar event or meeting from the user's own words, through the calendar's own route.

On 21 Dec the user had the Teams calendar in front and asked for "a new event for tomorrow Tuesday at 4 pm called
dummy event". The model clicked and typed through Teams' screen: the name went in twice, the event landed on
Monday, the time was never set. Now one call makes it, and never through the calendar's screen:

* the day and time come from the user's words, parsed in code on this PC's clock (``skills.when``), with the zone's
  UTC offset; the exact day and times go back in the result for the model to repeat;
* Teams: its documented deep link to a filled "new meeting" form (``https://teams.microsoft.com/l/meeting/new``,
  ISO 8601 times with the offset, spaces as %20), opened in the Teams app through its ``msteams:`` link when the
  app is installed; then the form's title and start time are read back with UI Automation when Teams shows them;
* classic Outlook: an appointment through COM, saved in the calendar when it has no attendees, else shown as an
  unsent meeting for the user to send; Subject, Start and End are read back;
* Outlook on the web and Google Calendar: their compose links, in the browser (not read back: the result says so).

Which calendar: the one the user named (``app``), else the one in front (Teams, Outlook, a calendar page in a
browser), else classic Outlook when it is set up, else Teams when it is installed, else Google Calendar.

Nothing is ever sent: invitations go only when the user presses Send. Tests replace the seams below (the window in
front, the clock, the zone, the Teams form reader, the URL opener) and the Office COM layer.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime
from typing import Any, Callable
from urllib.parse import quote

from voxling.core.text import N_, fmt

from . import browsers
from .base import SAFE, FunctionSkill, SkillContext, SkillResult, register
from .when import When, WhenError, long_day, parse_when, spoken

log = logging.getLogger("voxling.skills.events")

NAME = "office.calendar_event"
APPS = ("auto", "teams", "outlook", "outlook_web", "google")
LABELS = {"teams": "Microsoft Teams", "outlook": "Outlook on this PC", "outlook_web": "Outlook on the web",
          "google": "Google Calendar"}
MAX_TITLE = 255
MAX_DETAILS = 4000
TEAMS_FORM_WAIT_S = 12.0

NO_WHEN = N_("Voxling could not tell the day and time of the event from those words. Nothing was opened.")
NOT_OPENED = N_("The calendar's new event form could not be opened.")


# --------------------------------------------------------------------------- seams (tests replace these)


def _front_windows() -> Any:
    from voxling.win.shell import WindowsShell

    return WindowsShell(warm_index=False).foreground()


def _now() -> datetime:
    return datetime.now().replace(second=0, microsecond=0)


def _system_zone() -> Any:
    from PySide6.QtCore import QTimeZone

    return QTimeZone.systemTimeZone()


def _teams_installed_windows() -> bool:
    """The new Teams (or the classic one) answers msteams: links on this PC."""
    import winreg

    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_CLASSES_ROOT):
        try:
            with winreg.OpenKey(root, r"Software\Classes\msteams" if root == winreg.HKEY_CURRENT_USER else "msteams"):
                return True
        except OSError:
            continue
    return False


def _teams_form_windows(subject: str, start: datetime, seconds: float) -> tuple[bool | None, str]:
    """Read the filled form back from the Teams window: (verified, seen). None: no form Voxling could read."""
    from voxling.win.uia import UIAElements

    deadline = time.monotonic() + seconds
    uia = UIAElements()
    try:
        last: tuple[bool | None, str] = (None, "")
        while time.monotonic() < deadline:
            for w in browsers.WINDOWS():
                if str(getattr(w, "app", "")).lower() not in ("ms-teams", "teams", "msteams"):
                    continue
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


FRONT: Callable[[], Any] = _front_windows
NOW: Callable[[], datetime] = _now
ZONE: Callable[[], Any] = _system_zone
TEAMS_INSTALLED: Callable[[], bool] = _teams_installed_windows
TEAMS_FORM: Callable[[str, datetime, float], tuple[bool | None, str]] = _teams_form_windows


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
    if app in ("ms-teams", "teams", "msteams"):
        return "teams", "(free)" in title or "personal" in title
    if app == "outlook":
        return "outlook", False
    if app == "olk":  # the new Outlook has no automation: its web calendar is the same calendar
        return "outlook_web", "outlook.com" in title or "hotmail" in title or "live.com" in title
    if app in browsers.WINDOW_APPS:
        if "google calendar" in title or "gmail" in title or "تقويم google" in title:
            return "google", False  # Gmail in front: the user's Google account, whose calendar is Google Calendar
        if "outlook" in title:
            return "outlook_web", "outlook.com" in title or "hotmail" in title
        if "teams" in title:
            return "teams", "(free)" in title
    return "", False


def named_in(words: str) -> str:
    """The calendar the user's words name ("in Teams", "my Gmail calendar"), or ""."""
    t = " ".join(str(words or "").casefold().split())
    found = [app for app, pattern in (
        ("google", r"\bgoogle\b|\bgmail\b|جوجل|غوغل|جيميل"),
        ("teams", r"\bteams\b|تيمز"),
        ("outlook", r"\boutlook\b|اوتلوك|أوتلوك|آوتلوك")) if re.search(pattern, t)]
    if len(found) != 1:
        return ""
    if found[0] == "outlook" and re.search(r"outlook\.com|on the web|web|hotmail|الويب|المتصفح", t):
        return "outlook_web"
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
    if TEAMS_INSTALLED():
        return "teams", False, "Teams is installed on this PC"
    return "google", False, "no other calendar app is set up on this PC"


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


async def _event(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from . import web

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
    app, personal, why = pick(str(args.get("app") or "auto"))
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
    log.info("%s: %s (%s), %d min, %d attendee(s)", NAME, app, why, int((when.end - when.start).total_seconds() // 60),
             len(attendees))

    if app == "outlook":
        from . import office

        try:
            out = await office._job("Outlook", _outlook(title, when, details, location, attendees))
        except office.OfficeError as exc:
            if args.get("app") in (None, "", "auto") and TEAMS_INSTALLED():
                log.info("%s: classic Outlook failed (%s); Teams instead", NAME, "OfficeError")
                return await _event({**args, "app": "teams"}, ctx)
            return SkillResult(False, f"{exc.message} Nothing was made in Outlook.", {**data, "saved": False},
                               error=exc.message)
        data["saved"] = out.data.get("saved", False)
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
            if TEAMS_INSTALLED():
                await asyncio.to_thread(_open_uri, teams_link(title, zoned, details, attendees, app=True))
                where = " in the Teams app"
            else:
                where, extra = await asyncio.to_thread(_browser, teams_link(title, zoned, details, attendees,
                                                                            app=False), args, ctx)
                data.update(extra)
            verified, seen = await asyncio.to_thread(TEAMS_FORM, title, when.start, TEAMS_FORM_WAIT_S)
            lost = " Teams has no place field in this form, so the location was left out." if location else ""
            if verified is False:
                summary = (f"Opened a new Teams meeting form{where} for {echo}, but it reads differently: {seen}. "
                           "Tell the user it is not right yet; never type into its fields.")
            else:
                checked = ("Voxling read the form back: title and start time are right." if verified else
                           "Voxling could not read the form back, so ask the user to check the title, day and time.")
                summary = (f"Opened a new Teams meeting form{where} ({why}) for {echo}. {checked} It is NOT saved: "
                           "the user presses Save (Send when it has attendees). Never type into its fields or "
                           f"click through the calendar.{lost}")
            return SkillResult(True, summary + say, data, verified=verified, seen=seen)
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


def read_form(elements: list[Any], subject: str, start: datetime) -> tuple[bool | None, str]:
    """(verified, seen) from a Teams form's controls: its title field and its start time field, by their values."""
    from .calendar_event import clock_time

    title_values = [str(e.value or "") for e in elements
                    if getattr(e, "role", "") in ("field", "combobox") and not getattr(e, "secure", False)
                    and re.search(r"title|subject|عنوان|titre|t[ií]tulo|titel", str(e.name or ""), re.I)]
    times = []
    for e in elements:
        name = str(getattr(e, "name", "") or "").casefold()
        if getattr(e, "role", "") in ("field", "combobox") and e.value and re.search(
                r"start|begin|البدء|البداية|début|debut|inicio", name) and re.search(r"time|heure|hora|tijd|وقت", name):
            try:
                times.append(clock_time(str(e.value)))
            except ValueError:
                continue
    if not title_values and not times:
        return None, ""
    want = start.strftime("%H:%M")
    title_ok = any(" ".join(v.split()) == " ".join(subject.split()) for v in title_values)
    time_ok = want in times
    seen = (f"the form's title reads {(title_values[0] if title_values else '(none)')[:60]!r}, its start time "
            f"{times[0] if times else '(not found)'}")
    if title_values and times:
        return title_ok and time_ok, seen
    return (False, seen) if (title_values and not title_ok) or (times and not time_ok) else (None, seen)


def _describe(args: dict[str, Any]) -> str:
    where = LABELS.get(str(args.get("app") or ""), "the calendar in front")
    return f"Make the calendar event \"{args.get('title') or ''}\" for {args.get('when') or '?'} in {where}, " \
           "without sending anything."


register(FunctionSkill(
    NAME,
    "Make a calendar event or meeting (\"create an event tomorrow at 4pm called X\") in Teams, Outlook or Google "
    "Calendar: the one in front or named. Never click through a calendar for this.",
    {"type": "object", "properties": {
        "title": {"type": "string", "maxLength": MAX_TITLE},
        "when": {"type": "string", "maxLength": 200,
                 "description": "The user's own words for the day and time, untranslated (\"tomorrow at 4pm\", "
                                "\"next Monday 10 to 11\", \"غدا الساعة 4\"): Voxling works out the date."},
        "duration": {"type": "integer", "minimum": 1, "maximum": 1440, "description": "Minutes; default 60."},
        "app": {"type": "string", "enum": list(APPS), "description": "Only a calendar the user named."},
        "attendees": {"type": "array", "items": {"type": "string"}, "maxItems": 50,
                      "description": "Email addresses; they are invited only when the user presses Send."},
        "location": {"type": "string", "maxLength": 300},
        "details": {"type": "string", "maxLength": MAX_DETAILS}},
     "required": ["title", "when"], "additionalProperties": False},
    _event, _describe, lambda args, ctx: SAFE,
))
