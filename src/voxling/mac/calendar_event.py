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

from voxling.core import names as N
from voxling.core.text import N_, fmt, marked
from voxling.skills.when import WHICH_TIME, WhenAsk, parse_when, question, shown

from .actions import MacActionError, UserQuestion, one_line
from .people import find_people, shown as shown_person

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
# "schedule an event", "schedule a Google Calendar event". What stands before it may only be a time or a calendar.
_REQUEST = re.compile(
    r"(?:^|(?<=[\s,:]))(?:(?:okay|ok|sure),?\s+)?(?:(?:please|can you|could you|i want you to)\s+)?"
    r"(?:create|schedule|add|make|prepare|set up|book|draft)\s+"
    rf"(?:(?:a|an|the|new)\s+)*(?:(?P<app>{'|'.join(pattern for _route, pattern in _APPS)})\s+)?"
    r"(?:calendar\s+)?(?:event|meeting|appointment)\b",
    re.I,
)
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
_DAYS = "monday tuesday wednesday thursday friday saturday sunday today tonight tomorrow"
_MONTHS = ("january february march april may june july august september october november december "
           "jan feb mar apr jun jul aug sep sept oct nov dec")
_DAY = re.compile(rf"\b(?:{'|'.join(_DAYS.split())})\b|\b(?:{'|'.join(_MONTHS.split())})\s+\d|\d(?:st|nd|rd|th)?\s+(?:of\s+)?"
                  rf"(?:{'|'.join(_MONTHS.split())})\b|\d[-/]\d|\bin\s+\w+\s+(?:days?|weeks?)\b", re.I)
# The only words that may stand in a time said after an unquoted title, and those it can begin with.
_TIME_WORDS = frozenset((_DAYS + " " + _MONTHS + " " + """
    a an the at on in from to till until for of and by am pm h hr hrs hour hours min mins minute minutes o clock oclock
    day days week weeks next this coming after half past quarter between noon midday midnight morning afternoon evening night
    one two three four five six seven eight nine ten eleven twelve fifteen twenty thirty forty fifty st nd rd th m p
""").split())
_TIME_START = re.compile(
    rf"(?:at|on|from|for(?=\s+(?:\d+\s*(?:min|h)|\d+(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{'|'.join(_MONTHS.split())})\b|the day|next|this|{'|'.join((_DAYS + ' ' + _MONTHS).split())}))|in|this|next|coming|between|half past|quarter|the day after|{'|'.join((_DAYS + ' ' + _MONTHS).split())}|"
    r"\d{1,2}(?::\d{2}|\s*[ap]\.?m|\s*h\b|\s*[-/]\s*\d|(?:st|nd|rd|th)?\s+(?:of\s+)?"
    rf"(?:{'|'.join(_MONTHS.split())}))|\d{{4}}-\d)(?!['’])", re.I)
_EVERY = re.compile(r"\b(?:every|each)\b(?:\W+\w+){0,2}\W*$|\b(?:daily|weekly|monthly|yearly|repeat(?:ing|s)?)\W*$", re.I)
_OTHER_CALENDAR = re.compile(r"\b(?:in|into|on|to|using)\s+(?:(?:[\w’'-]+\s+){1,3}calendar|icloud)$", re.I)  # at the end of a title
_TITLE_GUESTS = re.compile(r"[\s,]+with\s+(?P<names>(?:[^\s,]+@[^\s,]+)(?:(?:\s*,\s*|\s+)(?:and\s+)?[^\s,]+@[^\s,]+)*)$", re.I)
ONE_EVENT = N_("Give a single event in Mac local time. Add guests or other details in the calendar draft.")
ONE_PLACE = N_("Name all the guests in one place.")
NO_TITLE = N_('Give the event a title, for example “schedule an event tomorrow at 4pm called Review”.')
WHICH_CALENDAR = N_("Choose one calendar by name, such as Apple Calendar or Google Calendar.")
WHICH_HOUR = N_("What time does the event start? Add it to your request, for example “at 4pm”.")
_NEW_TEAMS = "com.microsoft.teams2"


class EventQuestion(UserQuestion):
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


def _only_time(words: str) -> bool:
    """Nothing but a day and a time stands in ``words``."""
    return (not re.search(r"[^\w\s,.:/–—-]|_", words)
            and all(word.isdigit() or word in _TIME_WORDS for word in _WORDS.findall(words.casefold())))


def _has_hour(words: str) -> bool:
    """The words say when it starts (or leave only a question about it, such as which Friday)."""
    try:
        parse_when(words, _now())
    except WhenAsk as exc:
        return exc.kind in ("two", "past", "check")
    except (ValueError, OverflowError):
        return False
    return True


def _end_of_title(body: str, lead: str) -> int:
    """Where an unquoted title ends: "Review | tomorrow at 4pm", "Review | in Google Calendar | on Friday at 10". What
    follows it may be a calendar, and the day or the hour that was not said before it. Anything else is the title's own,
    and so is a day or an hour that was said before already ("tomorrow at 4pm called Plan for Friday")."""
    given = _GUESTS.sub(" ", _DESTINATION.sub(" ", lead))
    hour, day = _has_hour(given) or bool(_CLOCK.search(given)), bool(_DAY.search(given))
    no_hour = len(body)
    for word in re.finditer(r"(?<=[\s,])[^\s,]", body):
        tail = body[word.start():]
        places = list(_DESTINATION.finditer(tail))
        said = _DESTINATION.sub(" ", tail).strip(" ,.")
        if (len(places) > 1 or not (_TIME_START.match(tail) or places and places[0].start() == 0) or not _only_time(said)):
            continue
        if not said:
            return word.start()
        tail_hour, tail_day = _has_hour(said), bool(_DAY.search(said))
        if (hour and tail_hour) or (day and tail_day) or not (tail_hour or tail_day):
            continue
        if not hour and not tail_hour:
            if tail_day:
                no_hour = min(no_hour, word.start())
        elif _has_hour(f"{given} {said}"):
            return word.start()
    return no_hour


def _extract(text: str, before: str = "") -> tuple[str, str, str, str]:
    """(title, the words about the time, where, the words about the guests). ``before``: what stood before the request."""
    names = ""
    marker = _NAME.search(text)
    body = text[marker.end():] if marker else text
    lead = f"{before} {text[:marker.start()]}" if marker else before

    body = body.strip()
    if body[:1] in _QUOTE_END:
        subject, close, rest = body[1:].partition(_QUOTE_END[body[0]])
        if not close:
            raise MacActionError(N_("Close the quotation marks around the event title."))
        timing = f"{lead} {rest}"
    elif marker:
        body = body.rstrip(".!? ")
        if invited := re.search(r"[\s,]+(?:and|then)\s+invite\s+(?P<names>\S.*)$", body, re.I):
            names = invited["names"]
            end = _end_of_title(names, f"{lead} {body[:invited.start()]}")
            body, names = f"{body[:invited.start()]} {names[end:]}".strip(), names[:end].strip(" ,")
        end = _end_of_title(body, lead)
        subject, after = body[:end].rstrip(" ,"), body[end:]
        timing = f"{lead} {after}"
        if _OTHER_CALENDAR.search(subject) and not _DESTINATION.search(timing):
            raise MacActionError(WHICH_CALENDAR)
        if _DESTINATION.sub(" ", after).strip(" ,."):  # a time came after the title: nothing said with it may be lost in the title
            if _EVERY.search(subject):
                raise MacActionError(ONE_EVENT)
            if re.search(r"\byesterday$", subject, re.I):
                raise EventQuestion(WHICH_TIME)
            if not subject or _TIME_START.match(subject) and _only_time(subject):
                raise MacActionError(NO_TITLE)
            if with_addresses := _TITLE_GUESTS.search(subject):
                if names:
                    raise MacActionError(ONE_PLACE)
                subject, names = subject[:with_addresses.start()], with_addresses["names"]
        elif (_CLOCK.search(subject) and _UNSUPPORTED.search(subject)
              and not _has_hour(_GUESTS.sub(" ", _DESTINATION.sub(" ", timing)))):
            raise MacActionError(ONE_EVENT)
        if re.search(r"\b(?:and|then)\s+(?:invite|send|add|set|open|repeat)\b", subject, re.I):
            raise MacActionError(N_("Use a quoted title and add guests or other details in the calendar draft."))
    else:
        raise MacActionError(NO_TITLE)

    subject = subject.strip()
    if not 1 <= len(subject) <= 255:
        raise MacActionError(N_("Give the event a title from 1 to 255 characters."))

    found = {match.lastgroup for match in _DESTINATION.finditer(timing.rstrip(".!? "))}
    timing = _DESTINATION.sub(" ", timing.rstrip(".!? "))
    said = list(_GUESTS.finditer(timing))
    if len(said) + bool(names) > 1:
        raise MacActionError(ONE_PLACE)
    if said:
        names, timing = said[0]["names"], f"{timing[:said[0].start()]} {timing[said[0].end():]}"
    if len(found) > 1 or _UNKNOWN_DESTINATION.search(timing):
        raise MacActionError(WHICH_CALENDAR)
    destination = next(iter(found), "apple")
    if destination == "outlook":
        raise MacActionError(N_("Name Outlook on the web for a work or school account, or Outlook.com for a personal account."))
    return subject, timing, destination, names.strip(" ,.!?")


def match_event(text: str, said: str = "") -> EventPlan | None:
    """Parse a calendar command without opening a calendar or writing a file. ``said``: the user's own words, when
    ``text`` was written by a planning model."""
    text = one_line(text)
    request = _REQUEST.search(text[:600])
    if request is None:
        return None
    before = text[:request.start()]
    if before.strip(" ,:") and not _only_time(_DESTINATION.sub(" ", before)):
        return None  # "how do I schedule an event" is a question
    if len(text) > 600:
        raise MacActionError(N_("Keep the calendar request under 600 characters."))
    if any(unicodedata.category(char) in {"Cc", "Cs"} or char in "\u202d\u202e" for char in text):
        raise MacActionError(N_("The request holds hidden characters. Type it again instead of pasting it."))

    if request["app"]:
        before = f"{before} in {request['app']}"
    subject, timing, destination, names = _extract(text[request.end():], before)
    if said:
        words = " ".join(said.casefold().split())
        spoken = set(_WORDS.findall(words))
        if " ".join(subject.casefold().split()) not in words:
            raise MacActionError("The title must be the user's own words.")
        if any(w not in spoken and w not in _SMALL_WORDS for w in _WORDS.findall(timing.casefold())):
            raise MacActionError("The day and the time must be the user's own words, copied.")
    return make_event(subject, timing, destination, names, said or text)


_AND = frozenset({"and", "et", "y", "e", "en", "و", "&"})


def _names_in(text: str) -> set[str]:
    return {word for each in re.split(r"[\s,;،؛]+", text.casefold()) if (word := each.strip(".!?؟:\"'“”«»()"))}


def make_event(subject: str, timing: str, destination: str, names: str, said: str) -> EventPlan:
    """The draft of one event. ``timing``: a day and a time in words or as 2026-12-30 16:00. Every guest in ``names`` must
    be named in ``said``, the user's own words."""
    clocks = list(_CLOCK.finditer(timing))
    if len(clocks) > 2 or (
        len(clocks) == 2 and not _RANGE_JOIN.fullmatch(timing[clocks[0].end():clocks[1].start()])
    ):
        raise MacActionError(N_("Give one start time or one time range."))
    if _UNSUPPORTED.search(timing) or re.search(r"\b(?:with|at)\s+[\w.+-]+@", timing, re.I):
        raise MacActionError(ONE_EVENT)
    if names and destination == "apple":  # shown for the user to add: only what they said, and all of it to be seen
        spoken = _names_in(said)
        spoken |= {word[1:] for word in spoken if len(word) > 2 and word[0] in "ولب"}  # and, to, with: written onto a name
        unsaid = {word for word in _names_in(names) - spoken - _AND
                  if "@" in word or not any(N.same(word, each) for each in spoken)}
        if any(unicodedata.category(c)[0] == "C" for c in names) or unsaid:
            raise MacActionError("guests must be names or addresses exactly as the user gave them. Ask who to invite.")
    guests = find_people(names, said) if names and destination != "apple" else ()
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
        day_only = _DAY.search(timing) and not re.search(r"\d|\bnoon\b|\bmidnight\b|\bmidday\b", timing)
        raise EventQuestion(WHICH_HOUR if day_only else WHICH_TIME) from None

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

