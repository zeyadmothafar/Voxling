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
  path or with an event's form at any path, Teams on the web's hosts with an event's form. The page of a step is the
  innermost such document that holds the control it lands on (Google Calendar in Gmail's side panel, a split view);
  for a step that names no control, the one that holds the focus, else the largest. In an app: the program (Teams, Outlook) together with a form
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

It keeps the direct route to the skill and its card. For every other route there is no refusal but a QUESTION
(``question``), at the moment that counts: a step that saves or sends the event of such a page is asked about, under
every setting and under Allow everything too, when the reading shows a guest that no pressed guest card for this
event covers, or when the step presses a Send. The question names the guests it sees; one yes (``yes``) covers that
page and those guests. An event that already had guests is therefore saved after one question, never refused. (The
lock that refused here, by who was on the page at its first reading, is gone: the reader lists only what is in sight,
so a guest who scrolled into view counted as new.)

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
LINK = N_("This calendar link would put guests on an event. Guests are invited only by Voxling's calendar step and the "
          "Yes button of its card, so Voxling does not open it.")
ONE_FIELD = N_("On a calendar's event page Voxling types one field at a time: a Tab inside the text would move on to "
               "the next field. Type each field's text by itself, without a Tab.")
REFUSALS = (FIELD, LINK, ONE_FIELD)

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


def _scrolled_form(controls: list[Any]) -> bool:
    """An event's form of the Teams or Outlook app whose title is out of sight: a field with a guests field's own
    name (``NAMES``) together with a day or a time of the event. A chat's "Add people" is none."""
    if not any(_role(e) in TEXT_ROLES and flat(getattr(e, "name", "")) in NAMES for e in controls):
        return False
    try:
        from ..skills import calendar_change

        keys = {calendar_change.field_key(e) for e in controls if _role(e) in ("field", "combobox")}
    except Exception:  # noqa: BLE001
        return False
    return bool(keys & {"start time", "end time", "start date", "end date"})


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


def _calendars(doc: Any, controls: list[Any]) -> tuple[str, tuple[Any, ...]]:
    """(which calendar this document is, "" for none; the controls inside it)."""
    area = _rect(doc)
    inside = tuple(e for e in controls if e is not doc and _within(_rect(e), area))
    kind = site(getattr(doc, "value", ""))
    if not kind:
        parts = _parts(getattr(doc, "value", ""))
        if parts is not None and parts.scheme.casefold() in ("http", "https") and _is(_host(parts), OUTLOOK_HOSTS) \
                and _event_form(inside):
            kind = OUTLOOK  # an event's form under a mail address: "reply with a meeting"
    return kind, inside


def page_of(window: Any, controls: Iterable[Any] | None, element: Any = None) -> Page:
    """The calendar's page or form these controls show, when that is sure; else ``NOT_SURE``. ``element``: the control
    a step lands on; its page is the innermost calendar's document that holds it."""
    if window is None or controls is None:
        return NOT_SURE
    controls = [e for e in controls if e is not None]
    hwnd, app = int(getattr(window, "hwnd", 0) or 0), _app(window)
    if app in TEAMS_APPS or app in OUTLOOK_APPS:
        if not _event_form(controls) and not _scrolled_form(controls):
            return NOT_SURE
        kind = TEAMS if app in TEAMS_APPS else OUTLOOK_FORM if app == CLASSIC_OUTLOOK else OUTLOOK
        return Page(kind, tuple(controls), None, True, (hwnd, kind, ""))
    docs = [(e, site(e.value)) for e in controls if _role(e) == "document" and _address(getattr(e, "value", None))
            and _rect(e)[2] > 0 and _rect(e)[3] > 0]
    if not docs:
        return NOT_SURE
    size = lambda d: _rect(d)[2] * _rect(d)[3]  # noqa: E731
    on = element if element is not None else next((e for e in controls if getattr(e, "focused", False)), None)
    holding = [d for d, _k in docs if on is not None and on is not d and _rect(on)[2] > 0 and _within(_rect(on), _rect(d))]
    doc, kind, inside = None, "", ()
    for d in sorted(holding, key=size):  # the innermost calendar's document that holds the control
        kind, inside = _calendars(d, controls)
        if kind:
            doc = d
            break
    if doc is None:
        # The page itself is the largest document that has an address; a frame inside it is smaller.
        doc = max((d for d, _k in docs), key=size)
        kind, inside = _calendars(doc, controls)
    if not kind:
        return NOT_SURE
    area = _rect(doc)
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

ASKING_S = 120.0  # the calendar's own question after Save hides the form: who was on it counts this long
COVER_S = 600.0  # a yes to the question about a page's guests covers that page and those guests this long
_lock = threading.Lock()
_seen: dict[tuple, tuple[frozenset[str], frozenset[str], float]] = {}  # per page: (the guests read, the ones no card covers, when)
_asked: dict[str, tuple[tuple, frozenset[str], float]] = {}  # the question's words -> (the page, the guests it named, when)
_yes: dict[tuple, tuple[frozenset[str], float]] = {}  # per page: the guests a yes covered, and when


def forget() -> None:
    """Tests: no page was read and nothing was asked yet."""
    with _lock:
        _seen.clear()
        _asked.clear()
        _yes.clear()


def _own(page: Page) -> set[str]:
    """The user's own addresses as the page shows them: the account's button, the organizer's line, and an address
    that stands in one row with the word (``Sara Ahmed`` / ``sara@example.com`` / ``Organizer``)."""
    # (The word is looked for beside the addresses, not inside one: "organizer@..." is somebody's address.)
    marks = [e for e in page.inside if _OWN.search(flat(ADDRESS.sub(" ", str(getattr(e, "name", "") or ""))))]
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


SENDS = re.compile(r"\b(?:send|invite|enviar|invitar|envoyer|inviter|verzenden|versturen|sturen|uitnodigen)\b"
                   r"|(?<![\u0621-\u064a])(?:ال)?(?:إرسال|ارسال|دعوة)(?![\u0621-\u064a])")
_NOT = re.compile(r"\b(?:don t|dont|do not|not|no|without|sin|sans|ne pas|pas|niet|zonder|geen)\b|(?<![\u0621-\u064a])(?:لا|عدم|بدون)(?![\u0621-\u064a])")


def _title_field(element: Any) -> bool:
    """Is this the text box of an event's title? Enter there saves the event; in a description it is a new line."""
    return element is not None and _role(element) in TEXT_ROLES - {"document"} and _event_form([element], whole=False)


def saves(cmd: Any, element: Any, keys: frozenset[str], page: Page) -> str:
    """Does this step save or send the event of this page: "send" (it presses a Send, or the app's own key for it),
    "save" (a Save, an answer to the calendar's own question, Ctrl+S, Enter in the title or where nobody can tell
    what has the focus), or "" (anything else: a click on what nobody can name, Enter in a description)."""
    verb = getattr(cmd, "verb", "")
    pointer = verb in ("click", "double") or (verb in ("hold", "release") and keys == {MOUSE})
    name = flat(getattr(element, "name", "")) if element is not None else ""
    named = element is not None and _names_save(element)
    how = ("send" if SENDS.search(name) and not _NOT.search(name) else "save") if named else ""
    if pointer:
        return how
    if verb in ("press", "hold", "type"):
        if {"alt", "s"} <= keys and page.kind == OUTLOOK_FORM:
            return "send"  # classic Outlook's own key for Send
        if {"ctrl", "enter"} <= keys and page.kind in (OUTLOOK, OUTLOOK_FORM, TEAMS):
            return "send"  # theirs for sending what is open
        if {"ctrl", "s"} <= keys:
            return "save"
        if keys & {"enter", "space"} and not keys & {"ctrl", "alt", "win"}:
            if named:
                return how
            if "enter" in keys and (element is None or _title_field(element)):
                return "save"
    return ""


ASK_SAVE = N_("Save an event that has guests")  # tr: the title of a question; a calendar event
ASK_SEND = N_("Send an event to its guests")  # tr: the title of a question; a calendar event
SAVE_GUESTS = N_("This event has guests: {guests}. Saving it can send them an email, and no guest card of Voxling "
                 "covered them.")
SEND_GUESTS = N_("This sends the event to its guests: {guests}.")
SEND_UNSEEN = N_("This sends the event to its guests. Voxling cannot read here who they are.")
NAMED_MAX = 6  # guests a question names; a longer list ends with how many more there are
AND_MORE = N_("{guests} and {n} more")  # tr: the end of a list of email addresses


def _guests_now(page: Page) -> tuple[frozenset[str], frozenset[str]]:
    """(the guests this reading of the page shows, the ones among them that no pressed card for this event covers).
    While the calendar's own question hides the form, the guests of a moment ago count (``ASKING_S``)."""
    from . import guest_card

    moment = time.monotonic()
    with _lock:
        for key in [k for k, v in _seen.items() if moment - v[2] > COVER_S]:
            del _seen[key]
        if not has_guest_list(page):
            before = _seen.get(page.key)
            return (before[0], before[1]) if before is not None and moment - before[2] <= ASKING_S else (frozenset(), frozenset())
    seen = frozenset(guest_list(page))
    open_ = seen - {a.casefold() for a in guest_card.approved(_title(page))}
    with _lock:
        _seen[page.key] = (seen, frozenset(open_), moment)
    return seen, frozenset(open_)


def question(cmd: Any, element: Any, window: Any, page: Iterable[Any] | None = None,
             held: Iterable[str] = ()) -> tuple[str, Any] | None:
    """The question Voxling asks before a step that saves or sends an event to guests, as (its title, its words); None
    when there is nothing to ask. Asked under every setting, Allow everything too: sending to people is asked even
    then. Never a refusal. On a page this module is sure of, when the reading shows a guest that no pressed guest card
    for this event covers, or the step presses a Send. One yes (``yes``) covers that page and those guests."""
    from . import guest_card
    from .text import fmt

    here = page_of(window, page, element)
    if not here or (element is not None and not here.holds(element)):
        return None
    keys = _keys(cmd, held)
    if getattr(cmd, "verb", "") == "type" and str(getattr(cmd, "text", "") or "")[-1:] in ("\r", "\n"):
        keys = keys | {"enter"}  # the keyboard presses Enter for it
    pointer = getattr(cmd, "verb", "") in ("click", "double") or keys == {MOUSE}
    focused = next((e for e in here.inside if getattr(e, "focused", False)), None)
    seen, open_ = _guests_now(here)  # read at every step on the page: the calendar's own question hides the form
    how = saves(cmd, element if pointer or element is not None else focused, keys, here)
    if not how:
        return None
    if how == "save" and not open_:
        return None
    if how == "send" and not seen and not _event_form(here.inside, whole=False):
        return None  # a Send on a page that shows no event (the calendar's "Send feedback")
    moment = time.monotonic()
    with _lock:
        covered = _yes.get(here.key)
        if covered is not None and moment - covered[1] <= COVER_S and (seen if how == "send" else open_) <= covered[0]:
            return None
    named = sorted(seen if how == "send" else open_)
    listed = ", ".join(named[:NAMED_MAX])
    if len(named) > NAMED_MAX:
        listed = fmt(AND_MORE, guests=listed, n=len(named) - NAMED_MAX)
    words = fmt(SAVE_GUESTS, guests=listed) if how == "save" else fmt(SEND_GUESTS, guests=listed) if named else SEND_UNSEEN
    guest_card.remember(named)  # shown in a question: kept out of the history of jobs, as a card's guests are
    with _lock:
        for key in [k for k, v in _asked.items() if moment - v[2] > COVER_S]:
            del _asked[key]
        _asked[str(words)] = (here.key, frozenset(seen | open_), moment)
    return (ASK_SEND if how == "send" else ASK_SAVE), words


def yes(words: Any) -> bool:
    """The user said yes to this question (the executor, with the verdict's own words): that page and the guests it
    named are covered for ``COVER_S``. A guest who comes after it is asked about anew."""
    moment, said = time.monotonic(), str(words or "")
    with _lock:
        key = next((k for k in _asked if k and k in said), None)  # (the gate may have put another reason beside it)
        asked = _asked.pop(key, None) if key is not None else None
        if asked is None or moment - asked[2] > COVER_S:
            return False
        before = _yes.get(asked[0])
        _yes[asked[0]] = ((before[0] if before is not None and moment - before[1] <= COVER_S else frozenset()) | asked[1], moment)
        return True


def covered(key: tuple, guests: Iterable[str]) -> bool:
    """For the calendar skill's own Send (``skills.teams_guests``), which does not pass the gate: did a yes to the
    question that named these guests, for this event (``key``), come within ``COVER_S``?"""
    moment = time.monotonic()
    with _lock:
        got = _yes.get(key)
        return got is not None and moment - got[1] <= COVER_S and frozenset(guests) <= got[0]


def cover(key: tuple, guests: Iterable[str]) -> None:
    """The user said yes to that question: this event and these guests are covered for ``COVER_S``."""
    with _lock:
        _yes[key] = (frozenset(guests), time.monotonic())


def named(guests: Iterable[str]) -> Any:
    """Guests as a question names them: up to ``NAMED_MAX``, then how many more there are."""
    from .text import fmt

    guests = list(guests)
    listed = ", ".join(guests[:NAMED_MAX])
    return fmt(AND_MORE, guests=listed, n=len(guests) - NAMED_MAX) if len(guests) > NAMED_MAX else listed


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
    here = page_of(window, page, element)
    if not here:
        return ""
    keys = _keys(cmd, held)
    boxes = here.fields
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


__all__ = ["ADDRESS", "ASK_SAVE", "ASK_SEND", "FIELD", "LINK", "NOT_SURE", "ONE_FIELD", "Page", "REFUSALS", "addresses_in",
           "entries", "flat", "forget", "guest_list", "is_entry", "is_guest_field", "link_guests", "may_hold",
           "page_of", "question", "refusal", "saves", "site", "typed_in", "yes"]
