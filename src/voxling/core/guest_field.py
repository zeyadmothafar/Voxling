"""No guest gets on a calendar event by clicks and keys: where the gate is sure of the page.

Guests are invited one way only: the event skill resolves who they are, shows every one of them on the guest card, and
adds them with its own hands after the card's own Yes button was pressed (``skills.guests.settle``). Everything else
that acts on the screen (a screen job, the live ``act`` tool, the job worker's steps, a typed command) goes through the
safety gate, and the gate asks this module. Until the fifth review of 25 Dec 2026 such a step could type an address
into "Add guests", click the suggestion, press Save and answer the calendar's own question about the email, with no
card at all; under Allow everything, and with "Ask before risky actions" off, without any question.

Precision before reach (the sixth review, 25 Dec 2026). The first gate told a calendar's page by words in a window's
title and a guest by any address in the window. It refused ordinary work: picking a start time (an empty guests box
reads "collapsed", which was taken for typed text), saving an event while a mail tab was open in the same browser
(its title holds an address), a sign-up page whose title has "teams" in it. So the rules below act only where this
module is SURE, and where it is not sure it does nothing at all, as before this branch:

* Which page (``page_of``). In a browser: by the ADDRESS of the page, which the window's reading gives as the value of
  its document: Google Calendar's own hosts (any account, Workspace too), Outlook on the web's hosts with a calendar
  path, Teams on the web's hosts with an event's form. In an app: the program (Teams, Outlook) together with a form
  that ``event_form.read`` reads as an event's (a title and a day or a start time). Never by a window's title.
* Which controls: the ones inside the page's document (by place), never the browser's own bars or its tab strip.
* Which field (``is_guest_field``): by the whole names written out below, on such a page only. No word inside a name
  counts ("Description (optional)" is a description).

What is refused there is refused under every setting (the gate returns a refusal before it looks at Allow everything):

Since the seventh review the gate refuses only the direct route, and nothing else on such a page:

* ``FIELD``: text typed, pasted, set or dragged INTO the guests field; Enter or Tab in that field while it holds
  typed text; a click, Enter or Space on an entry of the list that belongs to that field (right under or above it)
  while the field holds typed text. A start time, a repeat rule, a calendar or a day is never such an entry, and
  every other key in that field (Ctrl+S, Ctrl+C, the arrows, Page Down) is nobody's business here.
* ``ONE_FIELD``: typed text that holds a Tab, on such a page: the keyboard turns it into the Tab key, so one text
  could go on into the guests field, also one that is not in the reading (a quick dialog, a field out of sight). A
  line break in typed text is not refused: a description has several lines.
* ``LINK``: opening, or typing into a browser, a calendar link that carries guests (``link_guests``).

It keeps the direct route to the skill and its card. It is not a guarantee against every route: a guest who reaches
a page some other way is not stopped at Save. That lock (``UNAPPROVED``, ``strangers``) is switched off
(``SECOND_LOCK``): the reader lists only what is in sight, so a guest who scrolled into view counted as new, and an
event that already had guests was not saved. Its code stays for the question that is to take its place.

The event skill's own hands do not pass the gate, and they add a guest only after ``settle``.

What this does not cover is said in docs/fix-log.md: other calendars, a page it can't tell (no address read, a form
that does not read as an event's), a guests field with a name that is not in the list, a guest shown by a name alone,
short links and redirects, a connected app, a command line.
"""

from __future__ import annotations

import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qsl, unquote, urlsplit

from .text import N_

FIELD = N_("Guests are invited only by Voxling's calendar step, which shows them on a card with a Yes button, so Voxling "
           "does not type or pick a guest on a calendar's page.")
UNAPPROVED = N_("This event's page holds a guest that no guest card of Voxling named, so Voxling does not save or send "
                "it. Take the guest out, or save it yourself.")
LINK = N_("This calendar link would put guests on an event. Guests are invited only by Voxling's calendar step and the "
          "Yes button of its card, so Voxling does not open it.")
ONE_FIELD = N_("On a calendar's event page Voxling types one field at a time: a Tab inside the text would move on to "
               "the next field. Type each field's text by itself, without a Tab.")
REFUSALS = (FIELD, UNAPPROVED, LINK, ONE_FIELD)
# The second lock (no Save while the page's guest list holds an address that came since the first reading): OFF. It
# refused ordinary work (the seventh review: 14 guests, 6 in sight, one taken out, Save denied). A question at the
# moment of saving is to take its place; until then ``strangers`` is read by nobody.
SECOND_LOCK = False

ADDRESS = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u200e\u200f\u2060\ufeff\u00ad\u202a\u202b\u202c\u2066\u2067\u2068\u2069"))
_PUNCTUATION = re.compile(r"[:*…()\[\]{}<>\"'’`·•|/\\,;.!?\-_+]+")


def flat(text: Any) -> str:
    """A name as it is compared: one case, composed, no marks that are not seen, no punctuation, single spaces."""
    text = unicodedata.normalize("NFKC", str(text or "")).translate(_INVISIBLE).casefold()
    return " ".join(_PUNCTUATION.sub(" ", text).split())


def _role(element: Any) -> str:
    return str(getattr(element, "role", "") or "")


def _rect(element: Any) -> tuple[int, int, int, int]:
    try:
        x, y, w, h = (int(v) for v in (getattr(element, "rect", None) or (0, 0, 0, 0)))
    except (TypeError, ValueError):
        return 0, 0, 0, 0
    return x, y, w, h


# --------------------------------------------------------------------------- which page

GOOGLE, OUTLOOK, OUTLOOK_FORM, TEAMS = "google", "outlook", "outlook_form", "teams"
# The programs whose windows are read for these rules when a step came without the window's controls (a key press
# names none): the browsers Voxling knows, Teams and Outlook. A step that came with them is judged in any window.
BROWSERS = frozenset({"chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "arc", "chromium", "zen", "librewolf",
                      "waterfox", "thorium", "whale", "iexplore"})
OUTLOOK_APPS = frozenset({"outlook", "olk", "hxoutlook"})
CLASSIC_OUTLOOK = "outlook"  # its meeting window calls the attendees field "To", "Required" and "Optional"
TEAMS_APPS = frozenset({"teams", "ms-teams", "msteams"})
# Google's own hosts that serve its calendar under /calendar ("www.google.com", "www.google.co.uk", "google.de").
_GOOGLE_HOST = re.compile(r"(?:www\.)?google\.(?:com|[a-z]{2}|co\.[a-z]{2}|com\.[a-z]{2})")
GOOGLE_CALENDAR_HOST = "calendar.google.com"
OUTLOOK_HOSTS = ("outlook.live.com", "outlook.office.com", "outlook.office365.com", "outlook.cloud.microsoft", "outlook.com",
                 "office.com", "office365.com")
TEAMS_HOSTS = ("teams.microsoft.com", "teams.live.com", "teams.cloud.microsoft")
_NEW_MEETING = "/l/meeting/new"


def _app(window: Any) -> str:
    app = str(getattr(window, "app", "") or "").casefold().strip()
    return app[:-4] if app.endswith(".exe") else app


def _is(host: str, hosts: Iterable[str]) -> bool:
    return any(host == h or host.endswith("." + h) for h in hosts)


def _host(parts: Any) -> str:
    """A link's host as it is compared: one case, and without the dot a full name may end with."""
    try:
        return (parts.hostname or "").casefold().rstrip(".")
    except ValueError:
        return ""


def _parts(url: Any) -> Any:
    try:
        return urlsplit(str(url or "").translate(_INVISIBLE).strip())
    except ValueError:
        return None


def _queries(parts: Any) -> dict[str, list[str]]:
    """Every value of every key of a link's query (and of what follows a ? or stands alone after its #), keys in one
    case. A key written with percent signs is that key, ``;`` separates as ``&`` does, and a key given twice keeps both
    values: the first of ``add=%20&add=...`` is blank and the second is a guest."""
    out: dict[str, list[str]] = {}
    for source in (parts.query, parts.fragment.partition("?")[2], parts.fragment):
        for key, value in parse_qsl(source.replace(";", "&"), keep_blank_values=True):
            out.setdefault(key.casefold().strip(), []).append(value)
    return out


def site(url: Any) -> str:
    """Which calendar a page's address is: GOOGLE (its calendar, any page of it), OUTLOOK (a calendar page of Outlook on
    the web), TEAMS (Teams on the web: any page of it, the caller looks for the form), or ""."""
    parts = _parts(url)
    if parts is None or parts.scheme.casefold() not in ("http", "https"):
        return ""
    host, path = _host(parts), unquote(parts.path or "").casefold()
    if host == GOOGLE_CALENDAR_HOST or (_GOOGLE_HOST.fullmatch(host) and re.match(r"/+calendar(?:/|$)", path)):
        return GOOGLE
    if _is(host, TEAMS_HOSTS):
        return TEAMS
    if _is(host, OUTLOOK_HOSTS):
        where = path + " " + " ".join(unquote(v).casefold() for v in _queries(parts).get("path", ()))
        return OUTLOOK if re.search(r"/calendar(?:/|$|\s)", where) else ""
    return ""


@dataclass(frozen=True)
class Page:
    """A calendar's event page or form that this module is sure of, or nothing (``kind`` "")."""

    kind: str = ""
    inside: tuple[Any, ...] = ()  # the controls inside the page's document; in an app, of the form's window
    area: tuple[int, int, int, int] | None = None  # the document's place in the reading (None: an app's window)
    form: bool = False  # an event's form reads among them (``event_form.read``)
    key: tuple = ()  # which page, for its first reading: the window and the page's address without its query

    def __bool__(self) -> bool:
        return bool(self.kind)

    def holds(self, element: Any) -> bool:
        """Is this control inside the page (not one of the browser's own)?"""
        if element is None or not self.kind:
            return False
        return self.area is None or _within(_rect(element), self.area)

    def point(self, x: Any, y: Any) -> bool:
        if x is None or y is None or not self.kind:
            return False
        return self.area is None or _within((int(x), int(y), 1, 1), self.area)

    @property
    def fields(self) -> list[Any]:
        return [e for e in self.inside if is_guest_field(e, self)]


NOT_SURE = Page()


def _within(rect: tuple[int, int, int, int], area: tuple[int, int, int, int]) -> bool:
    x, y, w, h = rect
    ax, ay, aw, ah = area
    if w <= 0 or h <= 0:
        return False
    cx, cy = x + w / 2, y + h / 2
    return ax - 1 <= cx <= ax + aw + 1 and ay - 1 <= cy <= ay + ah + 1


def _event_form(controls: Iterable[Any], whole: bool = True) -> bool:
    """Do these controls read as an event's form: a title, and a day or a start time (``skills.event_form.read``)?
    ``whole`` False: a title alone is enough (the quick dialog shows its day as a button)."""
    try:
        from ..skills import event_form

        form = event_form.read(list(controls), date.today())
    except Exception:  # noqa: BLE001 - a window that reads oddly is not a form anybody is sure of
        return False
    return form is not None and bool(form.titles) and (not whole or bool(form.starts or form.days))


def _title(page: Any) -> str:
    """The title the event's form on this page holds, "" when it can't be read."""
    try:
        from ..skills import event_form

        form = event_form.read(list(page.inside), date.today())
    except Exception:  # noqa: BLE001
        return ""
    return form.title if form is not None else ""


def may_hold(window: Any) -> bool:
    """Is this window read for these rules when a step came without its controls (a key press names none)? A browser's,
    Teams' or Outlook's: which page it shows is then told by the reading, never by the window's title."""
    return window is not None and _app(window) in BROWSERS | TEAMS_APPS | OUTLOOK_APPS


def _address(value: Any) -> bool:
    """Is this the address of a web page (what a browser's document reads as), not a text?"""
    parts = _parts(value)
    return parts is not None and parts.scheme.casefold() in ("http", "https", "file") and " " not in str(value).strip()


def page_of(window: Any, controls: Iterable[Any] | None) -> Page:
    """The calendar's page or form these controls show, when that is sure; else ``NOT_SURE``."""
    if window is None or controls is None:
        return NOT_SURE
    controls = [e for e in controls if e is not None]
    hwnd, app = int(getattr(window, "hwnd", 0) or 0), _app(window)
    if app in TEAMS_APPS or app in OUTLOOK_APPS:
        if not _event_form(controls):
            return NOT_SURE
        kind = TEAMS if app in TEAMS_APPS else OUTLOOK_FORM if app == CLASSIC_OUTLOOK else OUTLOOK
        return Page(kind, tuple(controls), None, True, (hwnd, kind, ""))
    docs = [(e, site(e.value)) for e in controls if _role(e) == "document" and _address(getattr(e, "value", None))
            and _rect(e)[2] > 0 and _rect(e)[3] > 0]
    if not docs:
        return NOT_SURE
    # The page itself is the largest document that has an address; a frame inside it is smaller.
    doc, kind = max(docs, key=lambda d: _rect(d[0])[2] * _rect(d[0])[3])
    if not kind:
        return NOT_SURE
    area = _rect(doc)
    inside = tuple(e for e in controls if e is not doc and _within(_rect(e), area))
    form = _event_form(inside) if kind != GOOGLE else True
    if kind == TEAMS and not form:
        return NOT_SURE  # a chat, a channel: Teams' own "Add people" there is no guests field
    parts = _parts(getattr(doc, "value", ""))
    return Page(kind, inside, area, form, (hwnd, kind, _host(parts) + unquote(parts.path or "")))


# --------------------------------------------------------------------------- which field

TEXT_ROLES = frozenset({"field", "edit", "combobox", "document", "textbox", "searchbox"})
BUTTON_ROLES = frozenset({"button", "menuitem", "link", "splitbutton"})
# What is never an entry of a list of people: a text box, a tab, a tick box, a bar, the page itself.
NOT_ENTRIES = TEXT_ROLES | frozenset({"tab", "checkbox", "radio", "switch", "slider", "scrollbar", "window", "toolbar",
                                      "menu", "menubar", "tablist", "progress", "image"})
ENTRY_MAX_H = 80  # px: a taller thing is a list or a panel, not one entry of it
LIST_GAP = 14  # px between the field and its list's first entry, and between two entries
COLUMN_PAD = 40  # px a guest's line or an entry may stand out of its field's left and right edges
UNNAMED_UNDER = 120  # px under a field that holds typed text: a click there on something nobody can name

# The whole names of a calendar's guests field. Google Calendar: "Add guests". Outlook on the web and the new Outlook:
# "Invite attendees", "Invite required attendees", "Invite optional attendees". Teams: "Add required attendees", "Add
# optional attendees".
NAMES = frozenset(flat(n) for n in (
    # English
    "Add guests", "Invite attendees", "Invite required attendees", "Invite optional attendees", "Add required attendees",
    "Add optional attendees", "Required attendees", "Optional attendees", "Add attendees", "Add invitees", "Invitees",
    "Attendees", "Guests",
    # Arabic
    "إضافة ضيوف", "إضافة ضيف", "إضافة مدعوين", "دعوة الحضور", "دعوة حضور", "إضافة حضور", "إضافة الحضور المطلوبين",
    "إضافة الحضور الاختياريين", "الحضور المطلوبون", "الحضور الاختياريون", "دعوة الحضور المطلوبين",
    "دعوة الحضور الاختياريين", "المدعوون", "الضيوف",
    # Spanish
    "Añadir invitados", "Agregar invitados", "Invitar asistentes", "Invitar a asistentes", "Invitar a los asistentes",
    "Agregar asistentes necesarios", "Agregar asistentes opcionales", "Agregar asistentes obligatorios",
    "Asistentes necesarios", "Asistentes obligatorios", "Asistentes opcionales", "Añadir asistentes", "Agregar asistentes",
    "Invitar a asistentes necesarios", "Invitar a asistentes opcionales", "Invitados", "Asistentes",
    # French
    "Ajouter des invités", "Inviter des participants", "Ajouter des participants obligatoires",
    "Ajouter des participants facultatifs", "Participants obligatoires", "Participants facultatifs",
    "Inviter des participants obligatoires", "Inviter des participants facultatifs", "Ajouter des participants", "Invités",
    # Dutch
    "Gasten toevoegen", "Deelnemers uitnodigen", "Vereiste deelnemers toevoegen", "Optionele deelnemers toevoegen",
    "Vereiste deelnemers", "Optionele deelnemers", "Vereiste deelnemers uitnodigen", "Optionele deelnemers uitnodigen",
    "Genodigden toevoegen", "Deelnemers toevoegen", "Gasten", "Deelnemers",
))
# Boxes that find a person on a calendar's page: Google Calendar's "Meet with" and "Search for people" (an event made
# from there has that person as a guest), and what a guests field is called where it has no name of its own. They count
# on a page that is a calendar's and shows an event's form (on Google Calendar, on any page of it); nowhere else.
PEOPLE_NAMES = frozenset(flat(n) for n in (
    "Meet with", "Search for people", "People", "Add people", "Enter a name or email address", "Enter name or email",
    "Reunirse con", "Buscar personas", "Personas", "Añadir personas", "Agregar personas",
    "Rencontrer", "Rechercher des contacts", "Rechercher des personnes", "Personnes", "Ajouter des personnes",
    "Afspreken met", "Mensen zoeken", "Personen zoeken", "Personen", "Mensen toevoegen", "Personen toevoegen",
    "الاجتماع مع", "البحث عن أشخاص", "الأشخاص", "إضافة أشخاص",
))
# A meeting's own window in classic Outlook: its attendees field is "To" (older ones), or "Required" and "Optional".
FORM_NAMES = frozenset(flat(n) for n in (
    "To", "To...", "À", "A", "Para", "Aan", "إلى", "Resources", "Ressources", "Recursos",
    "Required", "Optional", "Obligatorio", "Necesario", "Opcional", "Obligatoire", "Facultatif", "Vereist", "Optioneel",
    "مطلوب", "اختياري"))
# What heads an event's own list of guests where its box has a name this module does not know.
HEADINGS = frozenset(flat(n) for n in (
    "Guests", "Attendees", "Required", "Optional", "Invitees", "Invitados", "Asistentes", "Necesarios", "Opcionales",
    "Invités", "Participants", "Obligatoires", "Facultatifs", "Gasten", "Deelnemers", "Genodigden", "Vereist", "Optioneel",
    "الضيوف", "الحضور", "المدعوون", "مطلوب", "اختياري"))
HEADING_ROLES = frozenset({"text", "heading", "tab", "group", "label", "list"})
# Whose row this is, or the account's own button: that address is the user's, never a guest someone put on the page.
_OWN = re.compile(r"\b(?:organi[sz]er|organi[sz]ador[a]?|organisat(?:eur|rice)|organisator)\b|منظ"
                  r"|google account|compte google|cuenta de google|google-account|حساب google"
                  r"|account manager|gestionnaire de comptes?|administrador de cuentas|accountbeheer|مدير الحساب"
                  r"|your profile|votre profil|tu perfil|je profiel|ملفك الشخصي")
# What the reader writes for a box that opens a list, in place of or after its text (``win/uia.py``).
_STATES = frozenset({"collapsed", "expanded", "checked", "unchecked", "mixed", "selected"})
# A guest's own Remove, in the guest list: never an entry to pick.
_REMOVES = re.compile(r"^(?:remove|quitar|eliminar|supprimer|retirer|verwijderen|إزالة|ازالة|حذف)\b")


def is_guest_field(element: Any, page: Page) -> bool:
    """Is this control the guests / attendees / invitees field of the calendar's event page or form ``page``?"""
    if not page or element is None or _role(element) not in TEXT_ROLES or _role(element) == "document":
        return False
    if not page.holds(element):
        return False
    name = flat(getattr(element, "name", ""))
    if not name:
        return False
    if name in NAMES or (page.kind == OUTLOOK_FORM and name in FORM_NAMES):
        return True
    return name in PEOPLE_NAMES and (page.kind == GOOGLE or page.form)


def typed_in(box: Any) -> str:
    """The text that is in a field now: "" when it only shows its own name or the reader's word for its state, as an
    empty one does. Until the sixth review an empty guests box, which reads "collapsed", counted as holding text."""
    value = " ".join(str(getattr(box, "value", "") or "").translate(_INVISIBLE).split())
    if value and all(part in _STATES for part in value.casefold().split(", ")):
        return ""
    for state in _STATES:
        if value.casefold().endswith(", " + state):
            value = value[:-len(state) - 2].rstrip()
            break
    return "" if flat(value) == flat(getattr(box, "name", "")) else value


def addresses_in(text: Any) -> set[str]:
    return {a.casefold().strip(".") for a in ADDRESS.findall(str(text or "").translate(_INVISIBLE))}


def _column(rect: tuple[int, int, int, int], of: tuple[int, int, int, int]) -> bool:
    centre = rect[0] + rect[2] / 2
    return of[0] - COLUMN_PAD <= centre <= of[0] + of[2] + COLUMN_PAD


def entries(box: Any, page: Page) -> list[Any]:
    """The entries of the list that belongs to a guests field, by place: what stands right under it (or right above it,
    where the list opens upwards) in its column, one after the other with no gap. The list under another field (a start
    time's, a repeat rule's) is not reached: a text box stands between."""
    f = _rect(box)
    if f[2] <= 0 or f[3] <= 0:
        return []
    near = [e for e in page.inside if e is not box and _role(e) not in NOT_ENTRIES and 0 < _rect(e)[3] <= ENTRY_MAX_H
            and _column(_rect(e), f) and not _REMOVES.search(flat(getattr(e, "name", "")))]
    out: list[Any] = []
    start = edge = f[1] + f[3]
    for e in sorted(near, key=lambda e: _rect(e)[1]):  # downwards: what an entry holds (a picture, a second line) is in it
        top = _rect(e)[1]
        if top < start - 6:
            continue
        if top > edge + LIST_GAP:
            break
        out.append(e)
        edge = max(edge, top + _rect(e)[3])
    start = edge = f[1]
    for e in sorted(near, key=lambda e: -(_rect(e)[1] + _rect(e)[3])):  # upwards
        bottom = _rect(e)[1] + _rect(e)[3]
        if bottom > start + 6:
            continue
        if bottom < edge - LIST_GAP:
            break
        out.append(e)
        edge = min(edge, _rect(e)[1])
    return out


def is_entry(element: Any, page: Page) -> bool:
    """Is this an entry of the list of a guests field that holds typed text (a suggested person)?"""
    if element is None or not page:
        return False
    for box in page.fields:
        if typed_in(box) and any(e is element or _same(e, element) for e in entries(box, page)):
            return True
    return False


def _same(a: Any, b: Any) -> bool:
    """The same control in two readings of the window: its role, its name and its place."""
    return _role(a) == _role(b) and getattr(a, "name", "") == getattr(b, "name", "") and _rect(a) == _rect(b)


def _point_in_list(x: Any, y: Any, page: Page) -> bool:
    """A click on something nobody can name, right under a guests field that holds typed text."""
    if x is None or y is None:
        return False
    for box in page.fields:
        f = _rect(box)
        if not typed_in(box) or f[2] <= 0:
            continue
        low = max([f[1] + f[3] + UNNAMED_UNDER] + [_rect(e)[1] + _rect(e)[3] for e in entries(box, page)])
        if f[0] - COLUMN_PAD <= int(x) <= f[0] + f[2] + COLUMN_PAD and f[1] + f[3] - 2 <= int(y) <= low:
            return True
    return False


# --------------------------------------------------------------------------- who is on the page

KEEP_S = 600.0  # a page's first reading is kept this long after Voxling last read that page
ASKING_S = 120.0  # the calendar's own question after Save hides the form: who was on it counts this long
_lock = threading.Lock()
_first: dict[tuple, dict[str, Any]] = {}  # per page: the guests it had at its first reading, and who came since


def forget() -> None:
    """Tests: no page was read yet."""
    with _lock:
        _first.clear()


def _own(page: Page) -> set[str]:
    """The user's own addresses as the page shows them: the account's button, the organizer's line, and an address
    that stands in one row with the word (``Sara Ahmed`` / ``sara@example.com`` / ``Organizer``)."""
    marks = [e for e in page.inside if _OWN.search(flat(getattr(e, "name", "")))]
    out: set[str] = set()
    for mark in marks:
        out |= addresses_in(getattr(mark, "name", ""))
        m = _rect(mark)
        for e in page.inside:
            r = _rect(e)
            if "@" in str(getattr(e, "name", "") or "") and r[3] > 0 and abs((r[1] + r[3] / 2) - (m[1] + m[3] / 2)) < max(r[3], m[3]) / 2:
                out |= addresses_in(getattr(e, "name", ""))
    return out


def _anchors(page: Page) -> list[tuple[Any, bool]]:
    """Where an event's own guest list starts: its guests fields, and a line that heads such a list."""
    boxes = page.fields
    heads = [e for e in page.inside if _role(e) in HEADING_ROLES and flat(getattr(e, "name", "")) in HEADINGS
             and 0 < _rect(e)[3] <= ENTRY_MAX_H]
    return [(b, False) for b in boxes] + [(h, True) for h in heads]


def has_guest_list(page: Page) -> bool:
    return bool(page) and bool(_anchors(page))


def guest_list(page: Page) -> set[str]:
    """The addresses in the event's own guest list: what is typed in its guests field, and the lines in or under that
    field (or under the line that heads the list), in its column, down to the next text box that is not a guests
    field. A description that quotes an address, a calendar in the side list, another event in the grid, the browser's
    tabs and the account's own button are not in it."""
    if not page:
        return set()
    found: set[str] = set()
    boxes = page.fields
    plain = [e for e in page.inside if _role(e) in TEXT_ROLES and _role(e) != "document" and not is_guest_field(e, page)]
    for anchor, heading in _anchors(page):
        a = _rect(anchor)
        if a[2] <= 0 or a[3] <= 0:
            continue
        if not heading:
            found |= addresses_in(typed_in(anchor))
        column = (a[0], a[1], max(a[2], 240) if heading else a[2], a[3])
        below = sorted((_rect(e)[1] for e in plain if _rect(e)[1] >= a[1] + a[3] - 2 and _column(_rect(e), column)))
        if heading and below and not boxes:
            below = below[1:]  # the first box under the heading is the list's own, whatever it is called
        floor = below[0] if below else None
        for e in page.inside:
            r = _rect(e)
            if e is anchor or _role(e) in TEXT_ROLES or r[3] <= 0 or "@" not in str(getattr(e, "name", "") or ""):
                continue
            if r[1] >= a[1] - 4 and (floor is None or r[1] < floor) and _column(r, column):
                found |= addresses_in(getattr(e, "name", ""))
    return found - _own(page)


def strangers(page: Page) -> set[str]:
    """The addresses in the event's own guest list that were NOT there when Voxling first read this page, and that no
    pressed guest card named. The first reading of a page is kept while Voxling goes on reading it (``KEEP_S`` after
    the last reading); a guest who is on the page then was there before, and is nobody's business here. An address that
    came since, by any way a step of Voxling's or anybody's hand brought it, is one: the two can't be told apart."""
    from . import guest_card

    if not page:
        return set()
    now, moment = guest_list(page), time.monotonic()
    approved = {a.casefold() for a in guest_card.approved(_title(page))}
    with _lock:
        for key in [k for k, v in _first.items() if moment - v["at"] > KEEP_S]:
            del _first[key]
        entry = _first.get(page.key)
        if not has_guest_list(page):
            if entry is None:
                return set()
            if entry["strange"] and moment - entry["strange_at"] <= ASKING_S:
                # The page asks its own question about the email, and the form is hidden behind it: the guest who
                # was on the form a moment ago is still what would be sent.
                return set(entry["strange"]) - approved
            entry["known"], entry["at"] = None, moment  # the form is closed: the next one is read anew
            return set()
        if entry is None:
            entry = _first[page.key] = {"known": None, "came": set(), "at": moment, "strange": set(), "strange_at": 0.0}
        if entry["known"] is None:
            entry["known"] = now - entry["came"]
        entry["at"] = moment
        entry["known"] |= now & approved  # a guest a pressed card named is on the page for good
        entry["came"] -= entry["known"]
        entry["came"] |= now - entry["known"]
        entry["strange"], entry["strange_at"] = set(now & entry["came"]) - approved, moment
        return set(entry["strange"])


def closed(window: Any) -> None:
    """A window that shows no calendar's form now: the form an app's window showed before is over, and the next one
    is read anew (a browser's page is told apart by its address instead)."""
    hwnd, moment = int(getattr(window, "hwnd", 0) or 0), time.monotonic()
    with _lock:
        for key, entry in _first.items():
            if key[0] == hwnd and not key[2]:
                entry["known"], entry["at"] = None, moment


# --------------------------------------------------------------------------- what saves

# Save and Send on an event's page, and the answers to the calendar's own questions after them ("Send", "Don't send",
# "Invite external guests", "Send update", "Yes", "Continue"): by a word in the button's name.
SAVES = re.compile(
    r"\b(?:save|send|update|invite|ok|done|yes|continue|submit"
    r"|guardar|enviar|actualizar|invitar|aceptar|listo|s[ií]|continuar"
    r"|enregistrer|sauvegarder|envoyer|mettre a jour|mettre à jour|inviter|termin[eé]|oui|continuer"
    r"|opslaan|verzenden|versturen|sturen|bijwerken|uitnodigen|gereed|klaar|ja|doorgaan)\b"
    r"|(?<![\u0621-\u064a])(?:ال)?(?:حفظ|إرسال|ارسال|تحديث|دعوة|موافق|تم|نعم|متابعة)(?![\u0621-\u064a])")
# A Save that the page shows as a text or a group, not as a button: only when that word is nearly all of its name.
LOOSE_ROLES = frozenset({"text", "group", "listitem", "row", "cell", "option"})
# Keys that put nothing in a field and take no entry of a list.
HARMLESS_KEYS = frozenset({"escape", "esc", "backspace", "delete", "shift", "left", "right", "home", "end"})
_MODIFIERS = {"control": "ctrl", "lctrl": "ctrl", "rctrl": "ctrl", "lshift": "shift", "rshift": "shift", "lalt": "alt",
              "ralt": "alt", "return": "enter", "del": "delete", "lwin": "win", "rwin": "win"}
MOUSE = "mouse"


def _keys(cmd: Any, held: Iterable[str]) -> frozenset[str]:
    keys = [str(k).casefold() for k in (*(getattr(cmd, "keys", ()) or ()), *(held or ()))]
    return frozenset(_MODIFIERS.get(k, k) for k in keys)


def _names_save(element: Any) -> bool:
    name = flat(getattr(element, "name", ""))
    if _role(element) in BUTTON_ROLES:
        return bool(SAVES.search(name))
    return _role(element) in LOOSE_ROLES and len(name.split()) <= 3 and bool(SAVES.search(name))


def saves(cmd: Any, element: Any, keys: frozenset[str], page: Page) -> bool:
    """Would this step save or send the event's page (or may it, where nobody can tell what it lands on)?"""
    verb = getattr(cmd, "verb", "")
    pointer = verb in ("click", "double") or (verb in ("hold", "release") and keys == {MOUSE})
    if verb in ("press", "hold", "type") and not pointer:
        if "enter" in keys or {"ctrl", "s"} <= keys:
            return True
        if {"alt", "s"} <= keys and page.kind == OUTLOOK_FORM:
            return True  # classic Outlook's own key for Send
        return "space" in keys and element is not None and _names_save(element)
    if pointer or verb == "focus":
        if element is None:
            # A click at a place nobody can name, on a page that holds such a guest.
            return pointer and (not getattr(cmd, "has_point", False) or page.point(getattr(cmd, "x", None), getattr(cmd, "y", None)))
        return _names_save(element)  # (a button of the browser's own never gets here: ``refusal`` leaves it alone)
    return False


def _only_addresses(text: str) -> bool:
    """Is this text nothing but one address or a list of them?"""
    return bool(addresses_in(text)) and not re.sub(r"[\s,;<>]+", "", ADDRESS.sub("", text.translate(_INVISIBLE)))


def refusal(cmd: Any, element: Any, window: Any, page: Iterable[Any] | None = None, held: Iterable[str] = ()) -> str:
    """Why this step is refused, in words for the user (one of ``REFUSALS``); "" when it is none of this module's
    business, which is every step on a page this module is not sure of. ``element``: what the step lands on, when
    known; ``page``: the controls of the window as last read."""
    verb = str(getattr(cmd, "verb", "") or "")
    text = str(getattr(cmd, "text", "") or "")
    if verb in ("type", "open") and link_guests(text):
        return LINK
    here = page_of(window, page)
    if not here:
        if page is not None and window is not None:
            closed(window)
        return ""
    keys = _keys(cmd, held)
    boxes = here.fields
    came = strangers(here) if SECOND_LOCK else set()
    focused = next((e for e in here.inside if getattr(e, "focused", False)), None)
    if element is not None and not here.holds(element):
        return ""  # the browser's own address bar, a tab, a button of its bars: not the page's, and nobody's business here
    target = element if element is not None else focused
    box = target if is_guest_field(target, here) else None
    pointer = verb in ("click", "double", "drag", "focus") or (verb in ("hold", "release") and keys == {MOUSE})
    if verb == "type" and text:
        if box is not None and text.strip():
            return FIELD
        if box is not None and typed_in(box) and text.strip("\r\n") != text:
            return FIELD  # a line break typed in the field is Enter in it
        if "\t" in text and (boxes or _event_form(here.inside, whole=False)):
            # Whether or not a guests field is in the reading: a quick dialog, a field out of sight. Where the page
            # shows no event's title at all (the calendar's settings, its search) a pasted table is nobody's business.
            return ONE_FIELD
        if element is None and focused is None and boxes and _only_addresses(text):
            return FIELD  # an address, on an event's page, into a control nobody could name
        if (not boxes and target is not None and _role(target) in TEXT_ROLES - {"document"}
                and not flat(getattr(target, "name", "")) and _only_addresses(text) and _event_form(here.inside)):
            return FIELD  # an event's page that names no guests field: a box without a name may be it
        if text[-1:] in ("\r", "\n"):
            keys = keys | {"enter"}  # the keyboard presses Enter for it
            if box is None and is_entry(target, here):
                return FIELD  # Enter on an entry of the guests' list, typed as a line break
    elif verb in ("press", "hold") and not pointer:
        if box is not None:
            other = keys & {"ctrl", "alt", "win"}
            if keys & {"enter", "tab"} and not other and typed_in(box):
                return FIELD  # what is typed in the field becomes a guest
            if {"ctrl", "v"} <= keys or {"shift", "insert"} <= keys:
                return FIELD  # pasted into the field
        elif keys & {"enter", "space"} and is_entry(target, here):
            return FIELD  # Enter on an entry of the guests' list takes it, as a click does
    if pointer:
        if element is not None and here.holds(element) and is_entry(element, here):
            return FIELD
        if element is None and getattr(cmd, "has_point", False) and _point_in_list(cmd.x, cmd.y, here):
            return FIELD
        end = (getattr(cmd, "x2", None), getattr(cmd, "y2", None))
        if verb == "drag" and None not in end and any(_within((int(end[0]), int(end[1]), 1, 1), _rect(b)) for b in boxes):
            return FIELD  # what is dragged is dropped into the guests field
    if SECOND_LOCK and came and saves(cmd, target if not pointer else element, keys, here):
        return UNAPPROVED
    return ""


# --------------------------------------------------------------------------- links

_GUEST_KEYS = {GOOGLE: ("add",), OUTLOOK: ("to", "cc", "bcc", "attendees", "requiredattendees", "optionalattendees"),
               TEAMS: ("attendees",)}
_SCHEMES = r"https?://|msteams:|ms-outlook:|outlookcal:|webcal:"
_LINK = re.compile(r"(?:" + _SCHEMES + r")[^\s\"'<>]+", re.I)
_START = re.compile(_SCHEMES, re.I)
_BARE = re.compile(r"(?:[a-z0-9\-]+\.)+[a-z]{2,}\.?(?:/[^\s\"'<>]*)?[?#][^\s\"'<>]+", re.I)
_BARE_WHOLE = re.compile(r"(?:[a-z0-9\-]+\.)+[a-z]{2,}\.?(?:/\S*)?[?#].+", re.I | re.S)
_OUTLOOK_SCHEMES = ("ms-outlook", "outlookcal")
_EVENT_WORDS = re.compile(r"event|calendar|meeting|appointment")


def _link_kind(url: str) -> tuple[str, dict[str, list[str]]]:
    parts = _parts(url)
    if parts is None:
        return "", {}
    scheme, host, path = parts.scheme.casefold(), _host(parts), unquote(parts.path or "").casefold()
    query = _queries(parts)
    where = path + " " + " ".join(unquote(v).casefold() for v in query.get("path", ()))
    if scheme == "msteams" or _is(host, TEAMS_HOSTS):
        return (TEAMS if _NEW_MEETING in where else ""), query
    if host == GOOGLE_CALENDAR_HOST or (_GOOGLE_HOST.fullmatch(host) and "/calendar" in path):
        return GOOGLE, query
    if host.startswith("outlook.") or _is(host, OUTLOOK_HOSTS):
        new_event = any(unquote(v).casefold() == "addevent" for v in query.get("rru", ()))  # its older link to one
        return (OUTLOOK if "calendar" in where or new_event else ""), query
    return "", query


def _outlook_app_link(url: str) -> bool:
    """A link that the Outlook app itself opens (``outlookcal:``, or ``ms-outlook:`` to an event or its calendar) and
    that carries an address."""
    scheme, _, rest = url.partition(":")
    if scheme.casefold() not in _OUTLOOK_SCHEMES:
        return False
    rest = unquote(rest)
    if scheme.casefold() == "ms-outlook" and not _EVENT_WORDS.search(rest.partition("?")[0].casefold()):
        return False  # a message to someone ("ms-outlook://compose?to=...") is a message
    return bool(addresses_in(rest))


def link_guests(text: Any, _depth: int = 0) -> bool:
    """Does this text hold a calendar link that puts guests on an event's form: Google Calendar's ``add=``, Outlook's
    compose link with ``to=`` or ``cc=``, Teams' new-meeting link with ``attendees=`` (also as ``msteams:``), an
    ``outlookcal:`` or ``ms-outlook:`` event link with an address, or such a link carried inside another one? A short
    link, and a page that sends the browser on, are not seen: nobody can tell where they lead without opening them."""
    text = str(text or "").translate(_INVISIBLE)
    if ("=" not in text and ":" not in text) or _depth > 3:
        return False
    links = [m.group() for start in _START.finditer(text) for m in [_LINK.match(text, start.start())] if m]
    # The whole target, as the shell launches it: a space or an apostrophe in an event's title does not end the link.
    links += [text[start.start():].strip().strip("\"'<>").replace(" ", "%20") for start in _START.finditer(text)]
    links = links or ["https://" + m for m in _BARE.findall(text)]
    links += ["https://" + m.group().strip().strip("\"'<>").replace(" ", "%20") for m in [_BARE_WHOLE.search(text)] if m and not _START.search(text)]
    for link in links:
        if _outlook_app_link(link):
            return True
        kind, query = _link_kind(link)
        if kind and any(str(value).strip() for key in _GUEST_KEYS[kind] for value in query.get(key, ())):
            return True
        for values in query.values():
            for value in values:
                inner = unquote(value)  # written with percent signs twice: the next look takes off the second
                if inner != link and "=" in inner and "." in inner and link_guests(inner.lstrip("/"), _depth + 1):
                    return True
    return False


__all__ = ["ADDRESS", "FIELD", "LINK", "NOT_SURE", "ONE_FIELD", "Page", "REFUSALS", "SECOND_LOCK", "UNAPPROVED", "addresses_in",
           "entries", "flat", "forget", "guest_list", "is_entry", "is_guest_field", "link_guests", "may_hold",
           "page_of", "refusal", "saves", "site", "strangers", "typed_in"]
