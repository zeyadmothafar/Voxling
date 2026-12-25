"""No guest gets on a calendar event by clicks and keys.

Guests are invited one way only: the event skill resolves who they are, shows every one of them on the guest card, and
adds them with its own hands after the card's own Yes button was pressed (``skills.guests.settle``). Everything else
that acts on the screen (a screen job, the live ``act`` tool, the job worker's steps, a typed command) goes through the
safety gate, and the gate asks this module. Until the fifth review of 25 Dec 2026 such a step could type an address
into "Add guests", click the suggestion, press Save and answer the calendar's own question about the email, with no
card at all; under Allow everything, and with "Ask before risky actions" off, without any question.

What is refused here is refused under every setting (the gate returns a refusal before it looks at Allow everything):

* ``FIELD``: typing, pasting, or any key that puts text in or takes an entry, in the guests / attendees / invitees field of
  a calendar's event page or form; and picking an entry of the list under that field. The field is told by its own name
  and role and by the page it is on, from the lists written out below (Google Calendar, Outlook on the web and classic,
  Teams; English, Arabic, Spanish, French, Dutch).
* ``UNAPPROVED``: Save, Send, Enter and Ctrl+S on an event's page whose guests field or guest list holds an address that
  no pressed guest card named (``guest_card.approved``). A second lock, for a guest that got on the page some other way.
* ``LINK``: opening, or typing into a browser, a calendar link that carries guests (``link_guests``).

The event skill's own hands do not pass the gate, and they add a guest only after ``settle``.

What this can't see is said in docs/fix-log.md: a page whose controls have no names, a guest shown by name only (no
address to read), and a calendar this module has no list for.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable
from urllib.parse import parse_qsl, unquote, urlsplit

from .text import N_

FIELD = N_("Guests are invited only by Voxling's calendar step, which shows them on a card with a Yes button, so Voxling "
           "does not type or pick a guest on a calendar's page.")
UNAPPROVED = N_("This event's page holds a guest that no guest card of Voxling named, so Voxling does not save or send "
                "it. Take the guest out, or save it yourself.")
LINK = N_("This calendar link would put guests on an event. Guests are invited only by Voxling's calendar step and the "
          "Yes button of its card, so Voxling does not open it.")
REFUSALS = (FIELD, UNAPPROVED, LINK)

ADDRESS = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u200e\u200f\u2060\ufeff\u00ad\u202a\u202b\u202c\u2066\u2067\u2068\u2069"))
_PUNCTUATION = re.compile(r"[:*…()\[\]{}<>\"'’`·•|/\\,;.!?\-_+]+")


def flat(text: Any) -> str:
    """A name as it is compared: one case, composed, no marks that are not seen, no punctuation, single spaces."""
    text = unicodedata.normalize("NFKC", str(text or "")).translate(_INVISIBLE).casefold()
    return " ".join(_PUNCTUATION.sub(" ", text).split())


# --------------------------------------------------------------------------- which page

GOOGLE, OUTLOOK, OUTLOOK_FORM, TEAMS = "google", "outlook", "outlook_form", "teams"
# A window of an app that has a calendar, with a title that does not say calendar ("Chat | Sam Lee | Microsoft Teams",
# "Inbox - Mail"): there only a guests field's whole name counts (``NAMES``), never a word in a name. The whole suite
# found it (25 Dec 2026): every window of Teams was taken for its calendar, so "Add participants" in a chat, and
# "Required" in a mail window, were refused as a calendar's guests field.
OTHER_VIEW = "other view"
BROWSERS = frozenset({"chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "arc", "chromium", "iexplore"})
OUTLOOK_APPS = frozenset({"outlook", "olk", "hxoutlook"})
TEAMS_APPS = frozenset({"teams", "ms-teams", "msteams"})
# Google Calendar's own name in a tab's title: in the five languages, and in some others, since the account's language
# and Voxling's need not be the same.
_GOOGLE_TITLE = re.compile(r"google\s+(?:calendar|agenda|kalender|takvim|kalendarz|kalend[aá]r|calend[aá]rio|calendario|календарь|"
                           r"カレンダー|日历|日曆|캘린더|تقويم)|(?:calendario|calend[aá]rio)\s+de\s+google|تقويم\s+google")
# A meeting's or an appointment's own window in classic Outlook ("Budget review - Meeting"): there the attendees
# field is called To, as a message's is, so the window's kind has to say which of the two it is.
_OUTLOOK_FORM_TITLE = re.compile(
    r"^(?:meeting|appointment|event|reuni[oó]n|cita|evento|r[eé]union|rendez vous|[eé]v[eé]nement|vergadering|afspraak|"
    r"gebeurtenis|اجتماع|موعد|حدث)\b")


# The part of a title that names the view ("Calendar | Microsoft Teams", "Calendar - Sara - Outlook"): a calendar's.
# In Teams also a meeting's or an event's own ("New meeting | Microsoft Teams"). Not in Outlook, where the first part
# of a message's title is its subject ("Budget meeting - Message (HTML)"), and a meeting's own window is told by the
# last part.
_CALENDAR_VIEW = re.compile(r"\b(?:calendar|calendario|calendrier|agenda|kalender)\b|تقويم")
_MEETING_VIEW = re.compile(r"\b(?:meeting|event|appointment|reuni[oó]n|evento|cita|r[eé]union|[eé]v[eé]nement|rendez vous|"
                           r"vergadering|afspraak|gebeurtenis)\b|اجتماع|موعد|حدث")


def _calendar_view(raw: str, meetings: bool = False) -> bool:
    """Does the first part of the window's title, which names the view, name a calendar (or, in Teams, a meeting)?"""
    first = flat(re.split(r"\s[-–—|]\s", raw.strip())[0])
    return bool(_CALENDAR_VIEW.search(first) or (meetings and _MEETING_VIEW.search(first)))


def _app(window: Any) -> str:
    app = str(getattr(window, "app", "") or "").casefold().strip()
    return app[:-4] if app.endswith(".exe") else app


def calendar(window: Any) -> str:
    """Which calendar a window may be showing: GOOGLE, OUTLOOK (the web, or the app's main window), OUTLOOK_FORM (a
    meeting's own window in classic Outlook), TEAMS, OTHER_VIEW (Outlook or Teams in a view whose title does not say
    calendar: only a guests field's whole name counts there), or "" for a window that is none of them. A browser is
    told by its tab's title, an app by its name."""
    if window is None:
        return ""
    raw = str(getattr(window, "title", "") or "")
    app, title = _app(window), flat(raw)
    if app in OUTLOOK_APPS:
        # "Budget meeting - Message (HTML)" is a message; "Budget review - Meeting" is a meeting: the last part says it.
        if _OUTLOOK_FORM_TITLE.search(flat(re.split(r"\s[-–—]\s", raw)[-1])):
            return OUTLOOK_FORM
        return OUTLOOK if _calendar_view(raw) else OTHER_VIEW
    if app in TEAMS_APPS:
        return TEAMS if _calendar_view(raw, True) else OTHER_VIEW
    if _GOOGLE_TITLE.search(title):
        return GOOGLE
    if "outlook" in title:
        return OUTLOOK if _calendar_view(raw) else OTHER_VIEW
    if "microsoft teams" in title or re.search(r"\bteams\b", title):
        return TEAMS if _calendar_view(raw, True) else OTHER_VIEW
    return ""


# --------------------------------------------------------------------------- which field

TEXT_ROLES = frozenset({"field", "edit", "combobox", "document", "textbox", "searchbox"})
PICK_ROLES = frozenset({"row", "menuitem", "option", "listitem", "cell"})
BUTTON_ROLES = frozenset({"button", "menuitem", "link", "splitbutton"})

# The whole names of a calendar's guests field: on a calendar's page, and in a window that could not be told at all.
# Google Calendar: "Add guests". Outlook on the web and the new Outlook: "Invite attendees", "Invite
# required attendees", "Invite optional attendees". Teams: "Add required attendees", "Add optional attendees".
NAMES = frozenset(flat(n) for n in (
    # English
    "Add guests", "Invite attendees", "Invite required attendees", "Invite optional attendees", "Add required attendees",
    "Add optional attendees", "Required attendees", "Optional attendees", "Add attendees", "Add invitees", "Invitees",
    "Attendees",
    # Arabic
    "إضافة ضيوف", "إضافة ضيف", "إضافة مدعوين", "دعوة الحضور", "دعوة حضور", "إضافة حضور", "إضافة الحضور المطلوبين",
    "إضافة الحضور الاختياريين", "الحضور المطلوبون", "الحضور الاختياريون", "دعوة الحضور المطلوبين",
    "دعوة الحضور الاختياريين", "المدعوون",
    # Spanish
    "Añadir invitados", "Agregar invitados", "Invitar asistentes", "Invitar a asistentes", "Invitar a los asistentes",
    "Agregar asistentes necesarios", "Agregar asistentes opcionales", "Agregar asistentes obligatorios",
    "Asistentes necesarios", "Asistentes obligatorios", "Asistentes opcionales", "Añadir asistentes", "Agregar asistentes",
    "Invitar a asistentes necesarios", "Invitar a asistentes opcionales",
    # French
    "Ajouter des invités", "Inviter des participants", "Ajouter des participants obligatoires",
    "Ajouter des participants facultatifs", "Participants obligatoires", "Participants facultatifs",
    "Inviter des participants obligatoires", "Inviter des participants facultatifs",
    # Dutch
    "Gasten toevoegen", "Deelnemers uitnodigen", "Vereiste deelnemers toevoegen", "Optionele deelnemers toevoegen",
    "Vereiste deelnemers", "Optionele deelnemers", "Vereiste deelnemers uitnodigen", "Optionele deelnemers uitnodigen",
    "Genodigden toevoegen", "Deelnemers toevoegen",
))
# On a page that is a calendar's, a text box whose name has one of these words is its guests field ("Guests", "Required",
# "Invitados", "Participants obligatoires"). On any other page such a word means nothing (a hotel's "Guests").
WORDS = re.compile(
    r"\b(?:guests?|invitees?|attendees?|required|optional"
    r"|invitad[oa]s?|asistentes?|necesarios?|obligatorios?|opcional(?:es)?"
    r"|invit[eé]e?s?|participants?|obligatoires?|facultatifs?"
    r"|gasten|gast|genodigden?|deelnemers?|vereiste?|verplichte?|optionee?le?)\b"
    r"|(?<![\u0621-\u064a])(?:ال)?(?:ضيوف|ضيف|مدعو|حضور|مطلوب|اختياري)")
# A meeting's own window in classic Outlook: its attendees field is "To" (older ones), or "Required" and "Optional".
FORM_NAMES = frozenset(flat(n) for n in ("To", "To...", "À", "A", "Para", "Aan", "إلى", "Resources", "Ressources", "Recursos"))
# Whose row this is, or the account's own button: that address is the user's, never a guest someone put on the page.
_OWN = re.compile(r"\b(?:organi[sz]er|organi[sz]ador[a]?|organisat(?:eur|rice)|organisator)\b|منظ"
                  r"|google account|compte google|cuenta de google|google-account|google account|حساب google"
                  r"|account manager|gestionnaire de comptes?|administrador de cuentas|accountbeheer|مدير الحساب")


def is_guest_field(element: Any, window: Any) -> bool:
    """Is this control the guests / attendees / invitees field of a calendar's event page or form?"""
    if element is None or str(getattr(element, "role", "") or "") not in TEXT_ROLES:
        return False
    name = flat(getattr(element, "name", ""))
    if not name:
        return False
    if window is None:
        return name in NAMES  # a window nobody could tell: the field's whole name decides
    kind = calendar(window)
    if not kind:
        return False  # the name and the page: "Guests" on a hotel's page is a number of people
    if name in NAMES or (kind == OUTLOOK_FORM and name in FORM_NAMES):
        return True
    if kind == OTHER_VIEW:
        return False  # a chat, a mail: a word in a name means nothing there ("Add participants", "Required")
    return len(name) <= 60 and bool(WORDS.search(name))


def typed_in(box: Any) -> str:
    """The text that is in a field now ("" when it only shows its own name, as an empty one does)."""
    value = " ".join(str(getattr(box, "value", "") or "").translate(_INVISIBLE).split())
    return "" if flat(value) == flat(getattr(box, "name", "")) else value


def fields(page: Iterable[Any] | None, window: Any) -> list[Any]:
    """The guests fields among the controls of a window."""
    return [e for e in (page or ()) if is_guest_field(e, window)]


def addresses_in(text: Any) -> set[str]:
    return {a.casefold().strip(".") for a in ADDRESS.findall(str(text or "").translate(_INVISIBLE))}


def is_suggestion(element: Any, window: Any, page: Iterable[Any] | None) -> bool:
    """Is this an entry of the list under a guests field? One that names an address on a calendar's event page; or any
    entry of a list while the page's guests field holds typed text (Teams offers people by name, with no address)."""
    if element is None or str(getattr(element, "role", "") or "") not in PICK_ROLES:
        return False
    boxes = fields(page, window)
    if any(typed_in(b) for b in boxes):
        return True
    kind = calendar(window)
    return bool(kind) and bool(addresses_in(getattr(element, "name", ""))) and (bool(boxes) or (page is None and kind == GOOGLE))


def strangers(page: Iterable[Any] | None, window: Any) -> set[str]:
    """The addresses an event's page holds that no pressed guest card named: in its guests field, and in every line of
    the page beside its text boxes (a description may quote an address; a guest's line, an entry of a list and a guest's
    Remove button name one). The organizer's own line and the account's button are left out."""
    from . import guest_card

    page = list(page or ())
    boxes = fields(page, window)
    if not boxes or not calendar(window):
        return set()
    found: set[str] = set()
    for box in boxes:
        found |= addresses_in(typed_in(box))
    for e in page:
        if str(getattr(e, "role", "") or "") in TEXT_ROLES:
            continue
        name = str(getattr(e, "name", "") or "")
        if "@" in name and not _OWN.search(flat(name)):
            found |= addresses_in(name)
    return found - guest_card.approved()


# --------------------------------------------------------------------------- what saves

# Save and Send on an event's page, and the answers to the calendar's own questions after them ("Send", "Don't send",
# "Invite external guests", "Send update"): by a word in the button's name.
SAVES = re.compile(
    r"\b(?:save|send|update|invite|ok|done"
    r"|guardar|enviar|actualizar|invitar|aceptar|listo"
    r"|enregistrer|sauvegarder|envoyer|mettre a jour|mettre à jour|inviter|termin[eé]"
    r"|opslaan|verzenden|versturen|sturen|bijwerken|uitnodigen|gereed|klaar)\b"
    r"|(?<![\u0621-\u064a])(?:ال)?(?:حفظ|إرسال|ارسال|تحديث|دعوة|موافق|تم)(?![\u0621-\u064a])")
# Keys that put nothing in a field and take no entry of a list.
HARMLESS_KEYS = frozenset({"escape", "esc", "backspace", "delete", "shift", "left", "right", "home", "end"})
_MODIFIERS = {"control": "ctrl", "lctrl": "ctrl", "rctrl": "ctrl", "lshift": "shift", "rshift": "shift", "lalt": "alt",
              "ralt": "alt", "return": "enter", "del": "delete", "lwin": "win", "rwin": "win"}
MOUSE = "mouse"


def _keys(cmd: Any, held: Iterable[str]) -> frozenset[str]:
    keys = [str(k).casefold() for k in (*(getattr(cmd, "keys", ()) or ()), *(held or ()))]
    return frozenset(_MODIFIERS.get(k, k) for k in keys)


def saves(cmd: Any, element: Any, keys: frozenset[str]) -> bool:
    """Would this step save or send an event's page (or may it, where nobody can tell what it lands on)?"""
    verb = getattr(cmd, "verb", "")
    pointer = verb in ("click", "double") or (verb in ("hold", "release") and keys == {MOUSE})
    if verb in ("press", "hold") and not pointer:
        if "enter" in keys or {"ctrl", "s"} <= keys:
            return True
        if "space" in keys and element is not None and str(getattr(element, "role", "")) in BUTTON_ROLES:
            return bool(SAVES.search(flat(getattr(element, "name", ""))))
        return False
    if pointer or verb == "focus":
        if element is None:
            return pointer  # a click at a place nobody can name, on a page that holds such a guest
        if str(getattr(element, "role", "") or "") in BUTTON_ROLES:
            return bool(SAVES.search(flat(getattr(element, "name", ""))))
    return False


def refusal(cmd: Any, element: Any, window: Any, page: Iterable[Any] | None = None, held: Iterable[str] = ()) -> str:
    """Why this step is refused, in words for the user (one of ``REFUSALS``); "" when it is none of this module's
    business. ``element``: what the step lands on, when known; ``page``: the controls of the window as last read."""
    verb = str(getattr(cmd, "verb", "") or "")
    text = str(getattr(cmd, "text", "") or "")
    if verb in ("type", "open") and link_guests(text):
        return LINK
    page = list(page) if page is not None else None
    keys = _keys(cmd, held)
    boxes = fields(page, window)
    focused = next((b for b in boxes if getattr(b, "focused", False)), None)
    box = element if is_guest_field(element, window) else focused if element is None else None
    if verb == "type" and text.strip():
        if box is not None:
            return FIELD
        if element is None and boxes and addresses_in(text):
            return FIELD  # an address, on an event's page, into a control nobody could name
    pointer = verb in ("click", "double", "drag", "focus") or (verb in ("hold", "release") and keys == {MOUSE})
    if verb in ("press", "hold") and not pointer and box is not None:
        tab = "tab" in keys and not typed_in(box) and not keys & {"ctrl", "alt", "win"}
        if not (keys <= HARMLESS_KEYS or tab):
            return FIELD
    if pointer and is_suggestion(element, window, page):
        return FIELD
    if page and strangers(page, window) and saves(cmd, element, keys):
        return UNAPPROVED
    return ""


# --------------------------------------------------------------------------- links

_NEW_MEETING = "/l/meeting/new"
_GUEST_KEYS = {GOOGLE: ("add",), OUTLOOK: ("to", "cc", "bcc", "attendees", "requiredattendees", "optionalattendees"),
               TEAMS: ("attendees",)}
_LINK = re.compile(r"(?:https?://|msteams:|ms-outlook:|webcal:)[^\s\"'<>]+", re.I)
_BARE = re.compile(r"(?:[a-z0-9\-]+\.)+[a-z]{2,}(?:/[^\s\"'<>]*)?\?[^\s\"'<>]+", re.I)


def _link_kind(url: str) -> tuple[str, dict[str, str]]:
    try:
        parts = urlsplit(url)
    except ValueError:
        return "", {}
    host, path = (parts.hostname or "").casefold(), unquote(parts.path or "").casefold()
    query: dict[str, str] = {}
    for source in (parts.query, parts.fragment.partition("?")[2]):
        for key, value in parse_qsl(source, keep_blank_values=False):
            query.setdefault(key.casefold(), value)
    where = path + " " + unquote(query.get("path", "")).casefold()
    if parts.scheme.casefold() == "msteams" or host.endswith(("teams.microsoft.com", "teams.live.com", "teams.cloud.microsoft")):
        return (TEAMS if _NEW_MEETING in where else ""), query
    if host == "calendar.google.com" or (host.endswith("google.com") and "/calendar" in path):
        return GOOGLE, query
    if host.startswith("outlook.") or host.endswith(("outlook.com", "office.com", "office365.com", "outlook.cloud.microsoft")):
        return (OUTLOOK if "calendar" in where else ""), query
    return "", query


def link_guests(text: Any, _depth: int = 0) -> bool:
    """Does this text hold a calendar link that puts guests on an event's form: Google Calendar's ``add=``, Outlook's
    compose link with ``to=`` or ``cc=``, Teams' new-meeting link with ``attendees=`` (also as ``msteams:``), or such a
    link carried inside another one?"""
    text = str(text or "").translate(_INVISIBLE)
    if "=" not in text or _depth > 2:
        return False
    links = _LINK.findall(text) or ["https://" + m for m in _BARE.findall(text)]
    for link in links:
        kind, query = _link_kind(link)
        if kind and any(str(query.get(key, "")).strip() for key in _GUEST_KEYS[kind]):
            return True
        for value in query.values():
            inner = unquote(value)
            if inner != link and ("://" in inner or inner.casefold().startswith("msteams:")) and link_guests(inner, _depth + 1):
                return True
    return False


__all__ = ["ADDRESS", "FIELD", "LINK", "REFUSALS", "UNAPPROVED", "addresses_in", "calendar", "fields", "flat",
           "is_guest_field", "is_suggestion", "link_guests", "refusal", "saves", "strangers", "typed_in"]
