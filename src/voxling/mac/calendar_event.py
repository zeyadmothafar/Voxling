"""Prepare a reviewed calendar draft through a fixed, destination-specific route."""

from __future__ import annotations

import re
import tempfile
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from voxling.core.text import N_, fmt, marked
from voxling.skills.when import WHICH_TIME, WhenAsk, parse_when, question, shown

from .actions import MacActionError
from .people import find_people, shown as shown_person

_REQUEST = re.compile(
    r"^(?:(?:okay|ok|sure),?\s+)?(?:(?:please|can you|could you|i want you to)\s+)?"
    r"(?:create|schedule|add|make|prepare|set up|book|draft)\s+"
    r"(?:(?:a|an|the|new)\s+)*(?:calendar\s+)?(?:event|meeting|appointment)\b",
    re.I,
)
_NAME = re.compile(r"\b(?:called|named|titled|name it|title it)\b|\bwith (?:the )?title\b", re.I)
_APPS = (
    ("google", r"(?:google(?: calendar)?|gmail(?: calendar)?)(?: (?:on the web|in (?:the|my) browser))?"),
    ("outlook_personal", r"(?:personal (?:microsoft )?outlook|outlook[.]com|hotmail)(?: calendar)?"
                         r"(?: on the web)?"),
    ("outlook_web", r"(?:microsoft )?outlook(?: calendar)?(?: on the web| in (?:the|my) browser)"),
    ("outlook", r"(?:microsoft )?outlook(?: calendar)?"),
    ("teams_web", r"(?:microsoft )?teams(?: calendar)?(?: on the web| in (?:the|my) browser)"),
    ("teams", r"(?:microsoft )?teams(?: calendar)?|team(?:['’]s|s['’])? calendar"),
    ("apple", r"(?:apple|mac|macos) calendar|calendar app|calendar on (?:my|this) mac"),
)
_APP = "|".join(f"(?P<{route}>{pattern})" for route, pattern in _APPS)
_DESTINATION = re.compile(rf"\b(?:in|on|into|using|to)\s+(?:(?:my|the|our)\s+)?(?:{_APP})(?![\w.])", re.I)
_UNKNOWN_DESTINATION = re.compile(
    r"\b(?:in|on|into|using|to)\s+(?:[\w’'-]+\s+){0,4}(?:calendar|agenda)\b|"
    r"\b(?:google calendar|gmail|outlook|teams|icloud)\b",
    re.I,
)
_UNSUPPORTED = re.compile(
    r"\b(?:invite|attendees?|guests?|recurring|repeat(?:ing|s)?|every|weekly|daily|monthly|yearly|"
    r"all[- ]day|"
    r"time zone|utc|gmt|[ecmp][sd]t|bst|cest?|jst|ist|aest|est|pst|"
    r"(?:london|new york|pacific|eastern|central|mountain) time)\b|"
    r"[\w.+-]+@[\w.-]+\.\w+|\b(?:at|from|to|until)\s+[^,;]+?(?<!\d)\d{1,2}:\d{2}:\d{2}\b|"
    r"(?<=\d)(?:Z|[+-]\d{2}:?\d{2})\b|\b(?:and then|or)\b",
    re.I,
)
_CLOCK = re.compile(r"(?<![\d:])\d{1,2}(?:(?::\d{2}|\s*h(?:\s*\d{2})?)(?:\s*[ap]\.?m\.?)?|\s*[ap]\.?m\.?)(?!\w)", re.I)
_RANGE_JOIN = re.compile(r"\s*(?:to|till|until|[-–—]|and|a|al|hasta|y|jusqu['’]à|tot|إلى|حتى)\s*(?:at\s+)?", re.I)
_QUOTE_END = {'"': '"', "“": "”", "«": "»", "'": "'"}
_LABELS = {
    "apple": "Apple Calendar",
    "google": "Google Calendar",
    "outlook_personal": "Outlook.com Calendar",
    "outlook_web": N_("Outlook on the web (work or school)"),
    "teams": "Microsoft Teams",
    "teams_web": N_("Microsoft Teams via its web link"),
}
_LINK_TARGETS = {
    "google": ("https", "calendar.google.com", "/calendar/r/eventedit"),
    "outlook_personal": ("https", "outlook.live.com", "/calendar/0/deeplink/compose"),
    "outlook_web": ("https", "outlook.office.com", "/calendar/deeplink/compose"),
    "teams": ("msteams", "teams.microsoft.com", "/l/meeting/new"),
    "teams_web": ("https", "teams.microsoft.com", "/v2/"),  # the page itself comes after the #
}
_TEAMS_PAGE = "/l/meeting/new?"
# "with Sara and omar@example.com", up to the next word that is about the time. Never "with the title".
_GUESTS = re.compile(
    r"(?:^|[\s,]+)(?:(?:and|then)\s+)?(?:with|invite|inviting|add)\s+(?!(?:the\s+)?title\b)(?P<names>\S.*?)"
    r"(?=[\s,]+(?:(?:today|tonight|tomorrow|on|from|next|this|in|for|between|until|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b|at\s+(?:\d|(?:noon|midnight|half)\b))|\s+\d|[\s,]*$)", re.I)
_WORDS = re.compile(r"\d+|[^\W\d_]+")
_SMALL_WORDS = frozenset("a an the at on in from to until for of and by a.m p.m am pm".split())
_NEW_TEAMS = "com.microsoft.teams2"


class EventQuestion(MacActionError):
    """The words leave the day or the hour open: only the user can say which one is meant."""


@dataclass(frozen=True)
class EventPlan:
    """The reviewed destination and its exact draft payload."""

    subject: str
    destination: str
    schedule: tuple[str, ...]  # the exact day and times, then what to check about them
    times_utc: tuple[str, str]
    compose_url: str = ""
    guests: tuple[tuple[str, str], ...] = ()  # (name, address)

    @property
    def title(self) -> str:
        calendar = marked(_LABELS[self.destination])
        if self.destination == "apple":
            return fmt("Prepare a draft of “{title}” for {calendar}", title=self.subject, calendar=calendar)
        return fmt("Open a draft of “{title}” in {calendar}", title=self.subject, calendar=calendar)


def _now() -> datetime:
    return datetime.now().replace(second=0, microsecond=0)


def _zone():
    from PySide6.QtCore import QTimeZone

    return QTimeZone.systemTimeZone()


def _extract(text: str) -> tuple[str, str, str, str]:
    """(title, the words about the time, where, the words about the guests)."""
    names = ""
    marker = _NAME.search(text)
    body = text[marker.end():] if marker else text
    lead = text[:marker.start()] if marker else ""

    body = body.strip()
    if body[:1] in _QUOTE_END:
        subject, close, rest = body[1:].partition(_QUOTE_END[body[0]])
        if not close:
            raise MacActionError(N_("Close the quotation marks around the event title."))
        timing = f"{lead} {rest}"
    elif marker:
        # Unquoted names run to the end. A trailing, specifically named app can follow the name.
        apps = list(_DESTINATION.finditer(body.rstrip(".!? ")))
        if apps and not body[apps[-1].end():].strip(".!? "):
            last = apps[-1]
            subject, timing = body[:last.start()], f"{lead} {body[last.start():]}"
        else:
            subject, timing = body.rstrip(".!? "), lead
        invited = re.search(r"[\s,]+(?:and|then)\s+invite\s+(?P<names>\S.*)$", subject, re.I)
        if invited:
            subject, names = subject[:invited.start()], invited["names"]
        if re.search(r"\b(?:and|then)\s+(?:invite|send|add|set|open|repeat)\b", subject, re.I):
            raise MacActionError(N_("Use a quoted title and add guests or other details in the calendar draft."))
    else:
        raise MacActionError(N_('Give the event a title, for example “schedule an event tomorrow at 4pm called Review”.'))

    subject = subject.strip()
    if not 1 <= len(subject) <= 255:
        raise MacActionError(N_("Give the event a title from 1 to 255 characters."))

    found = {match.lastgroup for match in _DESTINATION.finditer(timing.rstrip(".!? "))}
    timing = _DESTINATION.sub(" ", timing.rstrip(".!? "))
    said = list(_GUESTS.finditer(timing))
    if len(said) + bool(names) > 1:
        raise MacActionError(N_("Name all the guests in one place."))
    if said:
        names, timing = said[0]["names"], f"{timing[:said[0].start()]} {timing[said[0].end():]}"
    if len(found) > 1 or _UNKNOWN_DESTINATION.search(timing):
        raise MacActionError(N_("Choose one calendar by name, such as Apple Calendar or Google Calendar."))
    destination = next(iter(found), "apple")
    if destination == "outlook":
        raise MacActionError(N_("Name Outlook on the web for a work or school account, or Outlook.com for a personal account."))
    return subject, timing, destination, names.strip(" ,.!?")


def match_event(text: str, said: str = "") -> EventPlan | None:
    """Parse a calendar command without opening a calendar or writing a file. ``said``: the user's own words, when
    ``text`` was written by a planning model."""
    request = _REQUEST.match(text.strip())
    if request is None:
        return None

    if len(text) > 600 or any(
        unicodedata.category(char) in {"Cc", "Cs", "Zl", "Zp"} or char in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
        for char in text
    ):
        raise MacActionError(N_("Enter one calendar request on a single line."))

    subject, timing, destination, names = _extract(text.strip()[request.end():])
    clocks = list(_CLOCK.finditer(timing))
    if len(clocks) > 2 or (
        len(clocks) == 2 and not _RANGE_JOIN.fullmatch(timing[clocks[0].end():clocks[1].start()])
    ):
        raise MacActionError(N_("Give one start time or one time range."))
    if _UNSUPPORTED.search(timing) or re.search(r"\b(?:with|at)\s+[\w.+-]+@", timing, re.I):
        raise MacActionError(N_("Give a single event in Mac local time. Add guests or other details in the calendar draft."))
    if said:
        words = " ".join(said.casefold().split())
        spoken = set(_WORDS.findall(words))
        if " ".join(subject.casefold().split()) not in words:
            raise MacActionError("The title must be the user's own words.")
        if any(w not in spoken and w not in _SMALL_WORDS for w in _WORDS.findall(timing.casefold())):
            raise MacActionError("The day and the time must be the user's own words, copied.")
    guests = find_people(names, said or text) if names and destination != "apple" else ()
    invited = [address for _name, address in guests] or None

    # Reuse the Windows skill's pure date/offset and link builders. Its launch, save and UI paths stay unused.
    from voxling.skills.events import _Zoned, google_link, outlook_web_link, teams_link

    try:
        when = parse_when(timing, _now())
        zone = _zone()
        if not zone.isValid():
            raise MacActionError(N_("Check the Mac's time zone in System Settings."))
        zoned = _Zoned(when, zone)
    except WhenAsk as exc:
        raise EventQuestion(question(exc)) from None
    except (ValueError, OverflowError):  # WhenError too: its words are for a model
        raise EventQuestion(WHICH_TIME) from None

    times_utc = zoned.utc(0), zoned.utc(1)
    if times_utc[0] >= times_utc[1]:
        raise MacActionError(N_("Choose a start and end time in order across the clock change."))
    end = f"{when.end:%H:%M}" if when.end.date() == when.start.date() else shown(when.end)
    schedule = [fmt("{start} to {end} ({zone})", start=shown(when.start), end=end, zone=zoned.zone_name)]
    if when.guessed:
        schedule.append(N_("You did not say morning or afternoon. Check the time."))
    if when.interpreted:
        schedule.append(N_("Voxling worked the day out from your words. Check it."))
    if names and destination == "apple":
        schedule.append(fmt("An Apple Calendar draft holds no guests. Add them in the event yourself: {people}.", people=names))
    if guests:
        schedule.append(fmt("Guests: {people}", people=", ".join(shown_person(*guest) for guest in guests)))
        schedule.append(N_("Voxling invites nobody. The draft opens with these guests, and they are invited when you save or "
                           "send it."))
    if destination == "google":
        link = google_link(subject, zoned, attendees=invited)
    elif destination in {"outlook_web", "outlook_personal"}:
        link = outlook_web_link(subject, zoned, attendees=invited, personal=destination == "outlook_personal")
    elif destination in {"teams", "teams_web"}:
        link = teams_link(subject, zoned, attendees=invited, app=destination == "teams")
        if destination == "teams":
            link = link.replace("msteams:/l/", "msteams://teams.microsoft.com/l/", 1)
    else:
        link = ""
    return EventPlan(subject, destination, tuple(schedule), times_utc, link, guests)


def _fold(line: str) -> bytes:
    """Fold one iCalendar line at 75 octets without splitting a UTF-8 character."""
    lines = []
    part = bytearray()
    for char in line:
        encoded = char.encode("utf-8")
        if len(part) + len(encoded) > 75:
            lines.append(bytes(part))
            part = bytearray(b" ")
        part.extend(encoded)
    return b"\r\n".join((*lines, bytes(part)))


def _calendar_file(plan: EventPlan) -> bytes:
    summary = (plan.subject.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
               .replace("\r\n", "\\n").replace("\r", "\\n").replace("\n", "\\n"))
    return b"\r\n".join(_fold(line) for line in (
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Voxling//Calendar Draft//EN",
        "BEGIN:VEVENT",
        f"UID:{uuid4()}@voxling",
        f"DTSTAMP:{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}",
        f"DTSTART:{plan.times_utc[0]}",
        f"DTEND:{plan.times_utc[1]}",
        f"SUMMARY:{summary}",
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ))


def _reveal(path: Path) -> None:
    from AppKit import NSWorkspace
    from Foundation import NSURL

    NSWorkspace.sharedWorkspace().activateFileViewerSelectingURLs_([NSURL.fileURLWithPath_(str(path))])


def _open_compose(plan: EventPlan) -> bool:
    from AppKit import NSWorkspace
    from Foundation import NSURL

    url = NSURL.URLWithString_(plan.compose_url)
    if url is None:
        return False
    workspace = NSWorkspace.sharedWorkspace()
    if plan.destination == "teams":
        installed = workspace.URLForApplicationWithBundleIdentifier_(_NEW_TEAMS)
        handler = workspace.URLForApplicationToOpenURL_(url)
        if installed is None or handler is None or not installed.isEqual_(handler):
            raise MacActionError(N_("The new Teams app is unavailable as the Teams link handler. "
                                 "To open a web link, request Microsoft Teams on the web."))
    return bool(workspace.openURL_(url))


def perform_event(plan: EventPlan) -> str:
    """Prepare one file or compose dialog once the caller has collected approval."""
    if not isinstance(plan, EventPlan) or plan.destination not in _LABELS:
        raise MacActionError(N_("Choose a calendar draft to review."))
    if plan.destination == "apple":
        try:
            with tempfile.NamedTemporaryFile(prefix="Voxling-Calendar-", suffix=".ics", delete=False) as draft:
                path = Path(draft.name)
                draft.write(_calendar_file(plan))
        except OSError:
            raise MacActionError(N_("Could not write the calendar draft.")) from None
        try:
            _reveal(path)
        except (ImportError, OSError):
            pass  # The draft can still be imported by its path.
        return fmt("Prepared a calendar draft: {path}. Nothing is in your calendar yet. In Calendar, choose File > Import and "
                   "pick a calendar.", path=path)

    link = urlsplit(plan.compose_url)
    web_teams = plan.destination == "teams_web"
    if ((link.scheme, link.netloc, link.path) != _LINK_TARGETS[plan.destination]
            or not (link.fragment.startswith(_TEAMS_PAGE) and not link.query if web_teams
                    else link.query and not link.fragment)):
        raise MacActionError(N_("The calendar link is invalid."))
    try:
        opened = _open_compose(plan)
    except MacActionError:
        raise
    except (ImportError, OSError):
        opened = False
    if not opened:
        raise MacActionError(fmt("Could not open the draft link for {calendar}.", calendar=marked(_LABELS[plan.destination])))
    return fmt("Opened the draft link for {calendar}. Nothing is saved yet. Check the title and time in the form, then save it "
               "yourself.", calendar=marked(_LABELS[plan.destination]))

