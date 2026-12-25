"""Make, delete, move or rename an event in Google Calendar, on its page in Chrome, Edge or Brave.

The Google side of ``calendar_change`` (``office.calendar_event`` with action "delete" or "change"): the same rules, the
same one question, the same look afterwards; UI Automation only, never the pointer or a key.

What is known of the page, and from where (22 Dec 2026; the user's own calendar was never opened for this):

* its addresses: ``/calendar/u/0/r/week/2026/12/22`` (day, week, month, agenda; ``eventedit/<id>``: an event's page). The
  address of the page says which view and day it shows, in every language, and opens a day by itself;
* an event is a button whose name is the line Google writes for screen readers: "10pm to 10:30pm, dummy event, Sam Lee,
  No location, December 22, 2026" ("Van 22:00 tot 22:30, ...", "De 22:00 a 22:30, ..."). "Accepted" or "Needs RSVP" is in
  it only when other people are in the event;
* Google's help pages name "Delete event" (someone else's event: "Remove from this calendar", which tells the organiser),
  "This event", "This and following events", "All events", "Save", and say that a deleted event stays 30 days in the
  trash and leaves the other guests' calendars too.

The names of the other controls (the pencil, the form's fields, "Don't send") are what Google Calendar is known to show;
in some languages they are the likely translation. So nothing rests on one name: a control that is not found, a card
that does not name the event, a radio button that does not say it is chosen or a field that does not read as asked ends
the job with nothing changed, or with the form open and not saved, and the result says which.

A new event (``make``) opens by Google's template link (``events.google_link``) as a filled page of the same kind. It is
saved only when its title, day and start time were each read there and are right, once, and then looked for on the
calendar; until 23 Dec 2026 the user was told to save it themselves.

An email to other people is sent only when the user asked for it in their own words, or said yes to inviting them, and
the question said so.

The log gets structure only: never a title, a name or an address.
"""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable

from voxling.core.text import N_, marked

from . import browsers, event_form, events
from . import calendar_change as ch
from . import calendar_check as cc
from .base import SkillContext
from .spoken_address import same as same_address
from .when import long_day, normalize

log = logging.getLogger("voxling.skills.google_calendar")

HOST = "calendar.google.com"  # tests have a page of their own
HOME = events.GOOGLE_HOME
LABEL = events.LABELS["google"]

LOOK_S = 45.0  # finding the event before the question, a page that has to load included
ACT_S = 25.0  # opening the event, pressing Delete or filling its page, and Google's own questions, at most
LOAD_S = 15.0  # a page that was opened by its address
SETTLE_S = 1.2  # entries come a moment after the day
FRESH_S = 6.0  # ... and later when the page has just loaded
STILL_S = 1.2  # a page that has just loaded is read when it has not changed for so long
OPEN_S = 2.5  # an event's card
FORM_S = 8.0  # an event's page
FILL_S = 1.5
SAVED_S = 6.0  # the saved event showing on the calendar
TURN_S = 2.5
PICK_S = 0.6  # the list under the guests field, before Enter is used instead
SNAP_S = 1.5  # the controls as they were read are still the page for so long, when nothing was done to it since
GUEST_S = 2.5  # an address in the guests field becoming a guest
STEADY_S = 1.5  # a new event's page that reads the same for so long has finished loading
SAME_PAGE_S = 4.0  # a page that was open before under the same address is the new one only after so long
MAX_STEPS = 10  # presses of next / previous; a day further away is opened by its address

SIGNED_OUT = "Google Calendar did not open on that day; the user may have to sign in there first"

_w = ch._words
_DELETE = ch._DELETE | _w("delete event", "حذف حدث|حذف الحدث", "eliminar el evento", "afspraak verwijderen|de afspraak verwijderen")
# On someone else's event: it comes off the user's calendar only, and the organiser hears that they declined.
_REMOVE = _w("remove|remove event|remove from this calendar|remove from calendar",
             "إزالة|إزالة الحدث|إزالة من هذا التقويم|إزالة الحدث من هذا التقويم|إزالة حدث من هذا التقويم",
             "quitar|eliminar de este calendario|quitar de este calendario", "retirer|retirer de cet agenda",
             "uit deze agenda verwijderen")
_EDIT = ch._EDIT | _w("edit event", "تعديل الحدث|تعديل حدث", "editar el evento", "modifier l'événement",
                      "afspraak bewerken|de afspraak bewerken")
_MORE = ch._MORE | _w("options|more actions", "خيارات|المزيد من الإجراءات|مزيد من الإجراءات", "opciones|más acciones",
                      "options|autres actions", "opties|meer acties")
_THIS = ch._THIS | _w("this event", "هذا الحدث", "este evento", "cet événement", "deze afspraak|alleen deze afspraak")
_ALL = ch._ALL | _w("all events", "جميع الأحداث|كل الأحداث", "todos los eventos", "tous les événements", "alle afspraken")
_AFTER = _w("this and following events", "هذا الحدث والأحداث التالية|هذا الحدث وجميع الأحداث اللاحقة|هذا الحدث وما يليه من أحداث",
            "este evento y los siguientes|este y los siguientes eventos|este evento y los posteriores",
            "cet événement et tous les suivants|cet événement et les suivants", "deze en volgende afspraken")
_OK = _w("ok", "حسنا|موافق|تم", "aceptar|ok", "ok|valider", "ok|oké")
_BACK = ch._KEEP | _w("back to editing|go back|dismiss|cancel", "الرجوع إلى التعديل|العودة إلى التعديل|متابعة التعديل|رجوع|إلغاء",
                      "volver a editar|volver a la edición|seguir editando|cancelar",
                      "revenir à la modification|retour à la modification|reprendre la modification|annuler",
                      "terug naar bewerken|terug|annuleren")
_CLOSE = _w("close", "إغلاق|اغلاق", "cerrar", "fermer", "sluiten")
_CARD = _DELETE | _REMOVE | _EDIT  # one of these is on every card Voxling can use
_SEND = _w("send", "إرسال", "enviar", "envoyer", "verzenden|sturen|versturen")
_DONT_SEND = _w("don't send|do not send", "عدم الإرسال|لا ترسل|بدون إرسال", "no enviar", "ne pas envoyer",
                "niet verzenden|niet sturen|niet versturen")

# The fields of an event's page beside its name, day and times, by their whole names (English: as public code that runs
# on the page names them; the others: the words of Google's help pages, and likely translations beside them).
_GUEST_FIELD = _w("guests|add guests", "الضيوف|إضافة ضيوف|إضافة ضيف|المدعوون|إضافة مدعوين", "invitados|añadir invitados|agregar invitados",
                  "invités|ajouter des invités", "gasten|gasten toevoegen")
_PLACE_FIELD = _w("location|add location", "الموقع|الموقع الجغرافي|إضافة موقع|إضافة موقع جغرافي|المكان|إضافة مكان",
                  "ubicación|añadir ubicación|agregar ubicación", "lieu|ajouter un lieu", "locatie|locatie toevoegen")
_NOTES_FIELD = _w("description|add description", "الوصف|إضافة وصف", "descripción|añadir descripción|agregar descripción|"
                  "añadir una descripción", "description|ajouter une description", "beschrijving|beschrijving toevoegen")
_REMOVE_GUEST = _w("remove|remove guest", "إزالة|إزالة الضيف|حذف", "quitar|eliminar|quitar invitado",
                   "exclure|supprimer|retirer|supprimer l'invité", "verwijderen|gast verwijderen")
_FIELD_ROLES = ("field", "combobox", "document")
# Google Calendar's own ids of the controls of an event's page say what a control is in every language (the real page,
# 24 Dec 2026). The Close of an event's own page was not found by its name there. And a button that has such an id is one
# of the page's fixed controls, never a guest's own Remove: a guest's line brought no id with it, and the one id that came
# with the first guest (``xRemRtcBu``) is of the button that takes the video meeting off, whose name begins with a word
# for Remove as a guest's does.
_CLOSE_ID = "xCancelBu"
_OWN_ID = re.compile(r"x[A-Z][A-Za-z]{2,24}")

_GUESTS = re.compile(r"\b(?:guests?|invitees?|attendees?|invitados?|asistentes?|invites?|participants?|gasten|gast|genodigden?|"
                     r"deelnemers?)\b|المدعو|مدعو|ضيف|ضيوف|الحضور")
# How the user answered, in an event's own line: there only when other people are in it.
_ANSWERED = _w("accepted|declined|maybe|tentative|needs rsvp|awaiting|invited",
               "تم القبول|مقبول|تم الرفض|ربما|بانتظار الرد|يلزم الرد", "aceptado|rechazado|quizás|pendiente de respuesta",
               "accepté|refusé|peut-être|en attente de réponse", "geaccepteerd|afgewezen|misschien|rsvp nodig")
_REPEATS = re.compile(
    r"\b(?:(?:daily|weekly|monthly|annually|yearly|every (?:\d+ )?(?:other )?(?:days?|weeks?|weekdays?|months?|years?|mon|tue|wed|thu|"
    r"fri|sat|sun)\w*|todos los (?:dias|meses|anos|lunes|martes|miercoles|jueves|viernes|sabados|domingos)|todas las semanas|"
    r"cada (?:\d+ )?(?:dias?|semanas?|mes|meses|ano|anos)|semanalmente|diariamente|mensualmente|anualmente|"
    r"(?:tous|toutes) les (?:\d+ )?(?:jours|semaines|mois|ans|lundis|mardis|mercredis|jeudis|vendredis|samedis|dimanches)|"
    r"chaque (?:jour|semaine|mois|annee)|dagelijks|wekelijks|maandelijks|jaarlijks|"
    r"(?:elke|iedere|om de) (?:\d+ )?(?:dag|dagen|week|weken|werkdag|maand|maanden|jaar))\b)|"
    r"يوميا|اسبوعيا|شهريا|سنويا|كل (?:\d+ )?(?:يوم|ايام|اسبوع|اسابيع|شهر|اشهر|سنه)|يتكرر|متكرر")

# "... and tell them", "send the guests a cancellation": only then does an email go to them.
_TELL = re.compile(
    r"\b(?:tell|notify|inform|email|e-mail|message)\s+(?:them|everyone|everybody|all|the|my|our|guests?|people|others?|attendees|"
    r"invitees)\b|\blet\s+(?!me\b|us\b)(?:\w+\s+){1,3}know\b|"
    r"\bsend\s+(?:(?:them|everyone|the guests|out|the|a|an)\s+)*(?:cancell?ations?|updates?|emails?|e-mails?|notifications?|invites?|"
    r"notices?)\b|"
    r"\b(?:avis(?:a|ale|ales|ar|arles)|notifica(?:r|les|rles)?|informa(?:les|r|rles)?|envia(?:les)?\s+(?:un|una|el|la)|diles|"
    r"mandales)\b(?!\s+cuando)|"
    r"\b(?:previens|prevenir|prevenez|avertis|avertir|avertissez|informe[rz]?|envoie|dis-leur)\b(?!-moi)|"
    r"\b(?:laat\s+(?!me\b|mij\b|ons\b)(?:\w+\s+){1,3}weten|(?:informeer|verwittig|stuur|vertel)\s+(?:ze|hen|hun|iedereen|de|een))\b|"
    r"(?:خبر|بلغ|اخبر|ابلغ|اعلم|راسل)(?:و|ي)?(?:هم|هن|\s+(?:ال|كل)\w+)|(?:ارسل|ابعت|ابعث)\s*(?:لهم|لهن|للكل|للجميع|للمدعو\w*|اشعار\w*|رساله)")
_UNTOLD = re.compile(
    r"\b(?:don'?t|do not|dont|without|never|no need to|not|no|sin|sans|ne|n'|pas|niet|zonder|geen)\b(?:\s+\w+){0,3}\s*$|"
    r"(?<!\w)(?:لا|ما|بدون|من غير|من دون|بلا)(?:\s+\w+){0,2}\s*$")
_NOTHING = re.compile(r"\s*(?:(?:them|guests|gasten|invites|invitados)\s+)?(?:no|nothing|nada|ningun|rien|pas|aucun|geen|niets?)\b")


def wants_told(request: str) -> bool:
    """Did the user ask, in their own words, that the other people in the event are told?"""
    text = normalize(request)
    for m in _TELL.finditer(text):
        if not _UNTOLD.search(re.split(r"[,.;]| and | but | y | et | en | mais | maar ", text[:m.start()])[-1]) \
                and not _NOTHING.match(text, m.end()):
            return True
    return False


# --------------------------------------------------------------------------- the page's address


_ADDRESS = re.compile(r"^https?://([^/]+)/calendar/(?:[ub]/(\d+)/)?r(?:/([a-z]+))?(?:/(\d{4})/(\d{1,2})/(\d{1,2}))?(?=[/?#]|$)", re.I)
# "Google Calendar - Week of December 20, 2026", "Google Agenda - ...", "تقويم Google - ...": a tab's or a window's title.
_TITLE = re.compile(r"^(?:\(\d+\) ?)?(?:google (?:calendar|agenda)|تقويم google)(?!\w)")


def is_calendar_title(title: Any) -> bool:
    return bool(_TITLE.match(normalize(title)))


@dataclass(frozen=True)
class Place:
    """What the page's address says. ``kind``: day, week, month, agenda, ..., eventedit; "" = the calendar's own page."""

    kind: str
    day: date | None = None
    account: str = ""


def place_of(url: str) -> Place | None:
    """The view and the day an address stands for; None when it is not Google Calendar's."""
    m = _ADDRESS.match(str(url or ""))
    if not m or m[1].casefold() != HOST:
        return None
    day = None
    if m[4]:
        try:
            day = date(int(m[4]), int(m[5]), int(m[6]))
        except ValueError:
            pass
    return Place((m[3] or "").casefold(), day, m[2] or "")


def day_address(day: date, account: str = "") -> str:
    return f"{HOME}/{'u/' + account + '/' if account else ''}r/day/{day.year}/{day.month}/{day.day}"


# --------------------------------------------------------------------------- an event's line


@dataclass
class Entry:
    item: Any
    day: date | None  # the day it starts; None when its name gives none
    at: str = ""  # HH:MM; "" for an all-day event
    minutes: int = 0


_ENTRY_ROLES = ("button", "row", "link", "cell", "checkbox")


def read_entry(item: Any, title: str, near: date) -> Entry | None:
    """The event an entry stands for when its name holds ``title`` as a whole, else None. The times stand before the
    title, the date after it (both before it when it ends on another day); the title may come once more at the end."""
    if item.role not in _ENTRY_ROLES or cc.title_in(item.name, title) != "exact":
        return None
    text, want = normalize(item.name), re.escape(normalize(title))
    first = re.search(rf"(?:^|(?<=[,;:]))\s*{want}(?=\s*(?:$|[,;:]))", text) or re.search(want, text)
    head = text[:first.start()]
    tail = re.sub(rf"(?<!\w){want}(?!\w)", " ", text[first.end():])
    said = re.sub(r"[\W_]+", "", head)
    clocks = cc.clocks_of(head) if said else cc.clocks_of(tail)[:2]
    days = cc.dates_of(head, near)[0] or cc.dates_of(tail, near)[0]
    if not clocks and not days:
        return None  # the event's name by itself, not its entry
    several = len(days) > 1 and not cc.dates_of(head, near)[0]
    minutes = 0
    if len(clocks) > 1:
        a, b = (int(c[:2]) * 60 + int(c[3:]) for c in clocks[:2])
        minutes = (b - a) % 1440
        if len(days) > 1 and not several:
            minutes = (days[-1] - days[0]).days * 1440 + b - a
    return Entry(item, days[0] if days and not several else None, clocks[0] if clocks else "", minutes)


@dataclass
class Found:
    """What a look found. ``state``: found (``entries``: the ones that fit), other_time, absent, unknown (``why``)."""

    state: str
    entries: list[Entry]
    why: str = ""
    title: str = ""  # its name as the calendar spells it, when that is known

    def look(self) -> cc.Look:
        """The same as ``calendar_check`` tells it."""
        e = self.entries[0] if self.entries else None
        match = cc.Match(self.state, e.item, e.at, len(self.entries)) if e is not None else None
        return cc.Look(self.state, self.why, match)


_BETWEEN = re.compile(r"[\s<>(),;:\"«»“”\[\]{}|،؛]+")


def addresses_in(line: str) -> set[str]:
    """The email addresses a line of the page holds, each as a whole word: "joann@example.com" does not hold
    "ann@example.com"."""
    return {word.strip(".'’‘").casefold() for word in _BETWEEN.split(_bare(line)) if "@" in word}


_STATES = frozenset({"collapsed", "expanded", "checked", "unchecked", "mixed", "selected"})  # as ``win/uia.py`` writes them


def text_in(item: Any) -> str:
    """The text a box holds, without what the reader adds to it. A combo box that opens a list reads as its state when
    it is empty ("collapsed"), and as "its text, expanded" while that list is open (``win/uia.py``). The guests and place
    boxes of the real page are such boxes: in the check of 24 Dec 2026 they read, empty, as a text that was not their
    name, where the stand-in's plain boxes read as nothing. An address in the guests field with its list open was
    "sam@example.com, expanded" to the skill, which is not that address: the guest was never added."""
    value = " ".join(str(getattr(item, "value", "") or "").split())
    if value and all(part in _STATES for part in value.casefold().split(", ")):
        return ""
    return value[:-len(", expanded")] if value.casefold().endswith(", expanded") else value


def names_guest(line: str, address: str, also: str = "") -> bool:
    """Does a line of the page name that guest: by the whole address, or by the name of the entry that was picked for them
    (``also``)? A guest's row reads as the name, then how they answered ("Kim Park, Awaiting"). Until the review of
    24 Dec 2026 an address that was part of another one counted, and the other person's Remove was pressed."""
    flat, name = normalize(line), normalize(also)
    return address.strip().casefold() in addresses_in(line) or bool(name) and (flat == name or flat.startswith((name + ",", name + " (")))


def remove_kind(name: str, address: str, also: str = "") -> str:
    """How a button's name makes it a guest's Remove: "bare" = a word for Remove and nothing else; "named" = a name that
    begins or ends with a word for Remove and names this guest and nobody else ("Remove kim@example.com from this
    event"); "" = neither ("Remove notification", another guest's Remove, "Mark kim@example.com as optional"). The
    real page's is "named": five words with the whole address (the third real run, 24 Dec 2026)."""
    flat = ch._flat(name)
    if flat in _REMOVE_GUEST:
        return "bare"
    if not any(flat.startswith(word + " ") or flat.endswith(" " + word) for word in _REMOVE_GUEST):
        return ""
    spaced = f" {flat} "
    known = normalize(also)
    if addresses_in(name) == {address.strip().casefold()} or (known and not addresses_in(name) and f" {known} " in spaced):
        return "named"
    return ""


def removes_guest(name: str, address: str, also: str = "") -> bool:
    """Can a button of that name be this guest's own Remove (``remove_kind``)?"""
    return bool(remove_kind(name, address, also))


def _within(item: Any, rect: tuple) -> bool:
    """Is the middle of ``item`` inside ``rect`` (and is it not that very thing)?"""
    x, y, w, h = rect
    mx, my = item.screen_rect[0] + item.screen_rect[2] / 2, item.screen_rect[1] + item.screen_rect[3] / 2
    return tuple(item.screen_rect) != tuple(rect) and x <= mx <= x + w and y <= my <= y + h


class Hands(ch.Hands):
    """``calendar_change``'s hands, and the browser's tabs."""

    def tabs(self, hwnd: int) -> list[str]:
        try:
            return list(self.uia.browser_tabs(hwnd))
        except Exception:  # noqa: BLE001 - a window that does not answer
            return []

    def to_tab(self, hwnd: int, fits: Callable[[str], bool]) -> bool:
        tab = next((i for i in self.uia.page_items(hwnd).items if i.role == "tab" and fits(i.name)), None)
        got = self.uia.act(tab, "select") if tab is not None else None
        return got is not None and bool(got.ok or got.sent)  # which page is in front then is read afterwards

    def chosen(self, item: Any) -> bool | None:
        return self.uia.is_selected(item)

    def enter(self, hwnd: int) -> bool:
        """The Enter key, posted to the browser window: no real keyboard, and only that window gets it. It goes to the
        field that has the focus there, so the caller reads which one that is first."""
        from . import webmail

        vk = 0x0D
        return bool(webmail._post_keys_windows(hwnd, [(msg, vk, webmail._key_lparam(vk, msg == webmail.WM_KEYUP))
                                                      for msg in (webmail.WM_KEYDOWN, webmail.WM_KEYUP)], ()))

    def write(self, hwnd: int, text: str, over: bool = True, go_on: Callable[[], bool] | None = None) -> bool:
        """Type ``text`` in the box that has the focus, with keys posted to the browser window: no real keyboard, and only
        that window gets them. A box of rich text follows what is typed in it and never hears of what UI Automation puts
        there. ``over``: all it holds is selected first, so the text takes its place; never for an empty box, where the
        keys for "select all" take the whole page and what is typed then goes nowhere (seen in Chrome, 24 Dec 2026).
        The caller reads first that the focus is in that box.

        ``go_on``: asked before every further line, which begins with Enter: is the focus still in that box, and is
        there time left? The keys go to whatever has the focus in that window, and after a change of tab Enter would
        send a line in a chat. False ends the typing there, and the result is False.

        A key and the text after it are never left waiting together: with a key, Chromium takes every character that
        waits behind it as that key's own. Text posted before it had read "select all" was taken for keys pressed with
        Ctrl, and nothing was typed (seen in Chrome on a page that had just opened, 24 Dec 2026). So the browser is
        asked whether it is reading its messages before a key and again after it, and each line goes by itself."""
        from . import webmail

        def after_a_key() -> None:
            READING(hwnd)
            time.sleep(KEY_GAP_S)

        if over:
            READING(hwnd)
            if not webmail._post_ctrl_key_windows(hwnd, "a"):
                return False
            after_a_key()
        if not text:
            return bool(webmail._post_clear_windows(hwnd)) if over else True
        enter = [(msg, 0x0D, webmail._key_lparam(0x0D, msg == webmail.WM_KEYUP)) for msg in (webmail.WM_KEYDOWN, webmail.WM_KEYUP)]
        for n, line in enumerate(text.replace("\r\n", "\n").replace("\r", "\n").split("\n")):
            if n:
                if go_on is not None and not go_on():
                    return False
                READING(hwnd)
                if not webmail._post_keys_windows(hwnd, enter, ()):
                    return False
                after_a_key()
            data = line.encode("utf-16-le")  # a character outside the first plane goes as its two halves
            chars = [(WM_CHAR, int.from_bytes(data[i:i + 2], "little"), 1) for i in range(0, len(data), 2)]
            if chars and not webmail._post_keys_windows(hwnd, chars, ()):
                return False
        return True


def _reading(hwnd: int, ms: int = 1000) -> bool:
    """Does the browser's window answer a message within ``ms``? It does once it reads its messages again: what was
    posted to it before is read then, and what is posted next is not left waiting behind it."""
    import ctypes
    from ctypes import wintypes

    try:
        send = ctypes.WinDLL("user32", use_last_error=True).SendMessageTimeoutW
        send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT, wintypes.UINT,
                         ctypes.POINTER(ctypes.c_size_t)]
        send.restype = wintypes.LPARAM
        return bool(send(hwnd, 0, 0, 0, 0x0002, ms, ctypes.byref(ctypes.c_size_t(0))))  # WM_NULL, SMTO_ABORTIFHUNG
    except Exception:  # noqa: BLE001 - not known: the keys go all the same, and what the box holds is read afterwards
        return False


WM_CHAR = 0x0102
KEY_GAP_S = 0.12  # after a posted key, before the text that follows it
READING: Callable[[int], bool] = _reading
HANDS: Callable[[], Any] = Hands


class _Counted:
    """The hands, with what they do to the page counted and timed. A snapshot of the controls takes most of a second on
    the real page, so one that was read after the last press, fill or key is used again (``Page.own_fields``); and the
    log says where the time of a change went."""

    ACTS = ("fill", "leave", "press", "enter", "write", "to_tab")

    def __init__(self, hands: Any) -> None:
        self.hands, self.acts = hands, 0
        self.spent: dict[str, tuple[int, float]] = {}

    def __getattr__(self, name: str) -> Any:
        call = getattr(self.hands, name)
        if name not in self.ACTS and name not in ("fields", "page"):
            return call

        def timed(*args: Any, **kw: Any) -> Any:
            if name in self.ACTS:
                self.acts += 1
            t = time.monotonic()
            try:
                return call(*args, **kw)
            finally:
                n, s = self.spent.get(name, (0, 0.0))
                self.spent[name] = (n + 1, s + time.monotonic() - t)

        return timed

    def told(self) -> str:
        """Counts and seconds only, for the log."""
        return ", ".join(f"{name} {n} in {s:.1f} s" for name, (n, s) in sorted(self.spent.items())) or "nothing"


def _browser_windows() -> list[Any]:
    """The browser windows the user's settings let Voxling look at, front first."""
    return [w for w in browsers.WINDOWS() if str(getattr(w, "app", "")).lower() in browsers.WINDOW_APPS and cc._allowed(w)]


class Page(ch._Window):
    """One event on Google Calendar's page in one browser window."""

    window: Any = None
    names: tuple[str, ...] = ()  # ``same_names``, while the event is looked for
    opened: str = ""  # the browser Voxling opened a page in, for the result
    behind: bool = False  # its tab was behind another one, so the browser may be loading it again
    emailed: bool = False  # Google's question about an email was answered with Send
    shown: dict[str, str] = None  # type: ignore[assignment]  # address -> the name the page lists that guest by
    done: dict[str, list[str]] = None  # type: ignore[assignment]  # what ``rest`` did: added, there, removed, absent
    still: frozenset[str] = frozenset()  # what was on the page beside the event, before its card opened
    where: Place | None = None  # the page Delete was pressed on
    send: bool | None = None  # the answer to Google's question about an email, when it is not ``plan["tell"]``
    asked: bool = False  # Google asked about an email
    stands: str = ""  # where the page stands, for a job that goes on from here
    has_guests: bool = False  # its card said that other people are in it
    picked: str = ""  # the words beside the address in the entry that was picked for a guest, while that guest is looked for
    took_out: str = ""  # how the last guest was taken out: "at once", "with the focus on the line", "at the second press"
    final: bool = False  # the page may hold something nobody asked for, or can't be told: no job goes on from it

    @property
    def place(self) -> Place | None:
        return place_of(self.page.url) if self.page is not None else None

    # -- which window

    def attach(self) -> bool:
        """The window that shows Google Calendar: the page in front, else a tab that is open behind."""
        windows = _browser_windows()
        for behind in (False, True):
            for w in windows[:4]:
                if not behind and not is_calendar_title(w.title):
                    continue
                if behind:
                    if is_calendar_title(w.title) or not any(is_calendar_title(t) for t in self.hands.tabs(w.hwnd)):
                        continue
                self.hands.front(w.hwnd)
                if behind and not self.hands.to_tab(w.hwnd, is_calendar_title):
                    continue
                self.use(w)
                if self.until(lambda _items: self.place is not None, TURN_S):
                    self.behind = behind
                    return True
        return False

    def __post_init__(self) -> None:
        super().__post_init__()
        self.hands = _Counted(self.hands)
        self.raw: list[Any] = []  # the controls as the last snapshot gave them, the browser's own included
        self.filled = False  # a day or a time was put in its field
        self._snap: tuple[int, float, list[Any]] | None = None
        self.shown, self.done = {}, {"added": [], "there": [], "removed": [], "absent": []}
        self.removal: dict[str, Any] = {}  # the last try to take a guest out: ways, whether each was heard, seconds
        self.times: dict[str, float] = {}  # when a change's page was open, and when it was filled

    def use(self, window: Any) -> None:
        self.window, self.hwnd, self.page = window, window.hwnd, None

    # -- which events are there

    def entry(self) -> Any:
        fits = [e for e in self.entries(self.title, self.day) if e.at == self.at]
        return fits[0].item if fits else None

    def entries(self, title: str, day: date) -> list[Entry]:
        """The events with exactly that name that start on ``day``, by time, each once."""
        if self.page is None or self.place is None:
            return []
        shown = self.place.day if self.place.kind == "day" else None
        out: list[Entry] = []
        for item in self.page.items:
            e = read_entry(item, title, day)
            if e is None or (e.day or shown) != day:
                continue
            if not any(o.at == e.at and (o.item.screen_rect == item.screen_rect
                                         or cc._overlap(o.item.screen_rect, item.screen_rect)) for o in out):
                out.append(e)
        return sorted(out, key=lambda e: e.at)

    def judge(self, title: str, day: date, at: str) -> Found | None:
        """What the page as last read says, or None when it takes another look or another view."""
        if self.page is None or self.place is None:
            return None
        if not self.names:
            return self._judge(title, day, at)
        lines = [normalize(i.name) for i in self.page.items if i.role in _ENTRY_ROLES]
        best = None
        for name in dict.fromkeys(self.names):
            if any(name in line for line in lines):
                got = self._judge(name, day, at)
                if got is not None and got.entries:  # as it is spelled there: a change that is undone puts it back so
                    parts = re.split(r"[,،]", got.entries[0].item.name)
                    got.title = next((p.strip() for p in parts if normalize(p) == name), "" if name == normalize(title) else name)
                if got is not None and got.state == "found":
                    return got
                best = best or got
        return best

    def _judge(self, title: str, day: date, at: str) -> Found | None:
        named = self.entries(title, day)
        timed = [e for e in named if e.at]
        fits = [e for e in timed if e.at == at] if at else timed
        # A day and a week show every hour of a day; the other views can leave some of its events out.
        whole = self.unit() in ("day", "week")
        if fits and (at or whole):
            return Found("found", fits)
        if timed and whole:
            return Found("other_time", timed)
        if named and whole:
            return Found("unknown", [], "it is an all-day event there, which Voxling does not change this way")
        return None

    def fits(self, title: str, day: date, at: str) -> Found | None:
        """``judge``, when the event is there as asked; anything else may still be loading."""
        got = self.judge(title, day, at)
        return got if got is not None and got.state == "found" else None

    def unit(self) -> str:
        """day, week, month...: from the address, else from the names of next and previous."""
        if self.place is None:
            return ""
        if self.place.kind:
            return self.place.kind
        view = cc.view_of(self.page, events.NOW().date())
        return view.unit if view is not None else ""

    def find(self, title: str, day: date, at: str, *, fresh: bool = False, seconds: float = SETTLE_S) -> Found:
        """Look for the event: on the page as it is, then a few days or weeks on with the page's own buttons, then on
        the day's own page. "Not there" is only said of a day's page that has finished loading."""
        got = None
        if not fresh:
            got = self.until(lambda _items: self.fits(title, day, at) or self.elsewhere(day), seconds)
            got = (got if isinstance(got, Found) else None) or self.judge(title, day, at)
            if got is None and not self.on_day(day):
                fresh = self.turn(title, day, at)
        if got is None and not fresh and not self.on_day(day):
            if not self.open_day(day):
                return Found("unknown", [], SIGNED_OUT)
            fresh = True
        if got is None and fresh:
            got = self.settled(title, day, at)
        if got is not None:
            return got
        assert self.page is not None
        if not self.on_day(day) or self.page.cut or any(cc._MORE.match(normalize(i.name)) for i in self.page.items):
            return Found("unknown", [], "not all of that day's events could be read")
        return Found("absent", [])

    def elsewhere(self, day: date) -> bool:
        """Does the page's address say that it shows other days than ``day``? Then the event is not waited for on it
        (24 Dec 2026: six seconds went by on this week's page for an event that was saved for the week after)."""
        p = self.place
        if p is None or p.kind == "eventedit":
            return False
        shown, unit = p.day or events.NOW().date(), self.unit()
        return (unit == "day" and shown != day) or (unit == "week" and abs((day - shown).days) >= 7) or (
            unit == "month" and abs((day - shown).days) >= 45)

    def on_day(self, day: date) -> bool:
        p = self.place
        return p is not None and self.unit() == "day" and (p.day or events.NOW().date()) == day

    def settled(self, title: str, day: date, at: str) -> Found | None:
        """The same on a page that has just loaded: its events come after the page, so it is read until nothing more
        has come for a while. A day without any event looks like a slow one: that takes the whole time."""
        start = since = time.monotonic()
        count = -1
        while True:
            self.read()
            got = self.judge(title, day, at)
            now = time.monotonic()
            if got is not None and got.state == "found" and (at or now - since >= STILL_S):
                return got
            seen = len(self.page.items) if self.page is not None else 0
            if seen != count:
                count, since = seen, now
            quiet = now - since >= STILL_S and now - start >= 2 * STILL_S and self.any_event()
            if quiet or now - start >= FRESH_S or now >= self.end:
                return got
            time.sleep(ch.GAP_S)

    def any_event(self) -> bool:
        return self.page is not None and any(i.role in _ENTRY_ROLES and len(cc.clocks_of(normalize(i.name))) > 1
                                             for i in self.page.items)

    # -- to another day

    def turn(self, title: str, day: date, at: str) -> bool:
        """Next / previous, when the day or the week of it is a few presses away. True once the page may show it."""
        unit = self.unit()
        length = {"day": 1, "week": 7}.get(unit)
        if length is None or self.place is None:
            return False
        for _ in range(2):
            now = self.place.day or events.NOW().date()
            away = (day - now).days
            # In a week the address names any of its days: what is left may be in the week beside it.
            steps = int(away / length) or (1 if away > 0 else -1 if away < 0 else 0)
            if not steps or abs(steps) > MAX_STEPS:
                return False
            goal = now + timedelta(days=steps * length)
            for _i in range(abs(steps)):
                button = self.button(steps > 0, unit)
                if button is None or self.hands.press(button) is False:
                    return False
                time.sleep(0.05)
            if not self.until(lambda _items: self.place is not None and self.place.day == goal, TURN_S):
                return False
            if unit == "day" or self.until(lambda _items: self.judge(title, day, at), SETTLE_S):
                return True
        return False

    def button(self, forward: bool, unit: str) -> Any:
        """The page's own next or previous button for this view, by its whole name; the small month beside the
        calendar has such buttons too, lower on the page."""
        found = []
        for item in self.page.items:
            nav = cc._nav(item, self.day)
            if nav is not None and nav[0] == ("next" if forward else "prev") and nav[1] == unit:
                found.append(item)
        return min(found, key=lambda i: i.screen_rect[1]) if found else None

    def open_day(self, day: date) -> bool:
        """The day's own page, in a new tab of the same browser: what the user has open in the other one stays."""
        key = str(getattr(self.window, "app", "")).lower()
        browser = next((b for b in browsers.installed() if b.key == key), None)
        if browser is None:
            return False
        ok, _detail = browsers.launch(browser, day_address(day, self.place.account if self.place else ""))
        log.info("google calendar: the day's page was opened (%s)", "ok" if ok else "failed")
        self.opened = browser.label
        return ok and self.arrived(day)

    def arrived(self, day: date) -> bool:
        """Wait for a day's page that was opened by its address."""
        end = min(self.end, time.monotonic() + LOAD_S)
        while time.monotonic() < end:
            for w in _browser_windows()[:4]:
                if not is_calendar_title(w.title):
                    continue
                self.use(w)
                self.read()
                if self.place is not None and self.place.kind == "day" and self.place.day == day:
                    return True
            if self.stop is not None and self.stop.wait(0.25):
                raise ch.Stuck("it was stopped")
            if self.stop is None:
                time.sleep(0.25)
        return False

    # -- the event's card

    def open(self) -> list[Any]:
        """Press the event once and return its card, when it names this very event. Nothing is changed."""
        items = self.read()
        entry = self.entry()
        if entry is None:
            raise ch.Stuck("the event could not be read on the calendar any more")
        card = {tuple(c) for c in self.plan.get("card") or ()}
        found = [i for i in items if self._mark(i, entry) in card]
        self.still = frozenset(i.name for i in items if i not in found and not cc.title_in(i.name, self.title))
        if card and len(found) >= len(card):
            return found  # still open from the look before the question
        for _ in range(2):
            items = self.without_card(items)
            entry = self.entry()
            if entry is None:
                raise ch.Stuck("the event could not be read on the calendar any more")
            self.still = frozenset(i.name for i in items if not cc.title_in(i.name, self.title))
            showed = ch._pick(items, _CARD) is not None
            # The card of another event can give way to this one's in the same place, with the same buttons.
            before = self.keys([i for i in items if ch._pick([i], _CARD) is None])
            self.press(entry, "the event")

            def opened(now: list[Any], before: set[tuple] = before, name: str = entry.name, showed: bool = showed) -> list[Any]:
                fresh = [i for i in self.new(now, before) if i.name != name]
                named = not showed or any(cc.title_in(i.name, self.title) == "exact" for i in fresh)
                return fresh if named and ch._pick(fresh, _CARD) is not None else []

            fresh = self.until(lambda now, showed=showed: opened(now) or (showed and ch._pick(now, _CARD) is None), OPEN_S)
            if fresh is not True:  # True: its card was open, and this press closed it
                break
            items = self.read()
        if not fresh or fresh is True:
            raise ch.Stuck("pressing the event did not open it, or what opened shows nothing Voxling knows")
        time.sleep(ch.GAP_S)  # the rest of the card (its guests, how it repeats) comes with it or a moment later
        fresh = opened(self.read()) or fresh
        if not any(cc.title_in(i.name, self.title) == "exact" for i in fresh):
            raise ch.Stuck("what opened does not name the event")
        texts = [normalize(i.name).replace(normalize(self.title), " ") for i in fresh]
        clocks = {c for t in texts for c in cc.clocks_of(t)[:1]}
        days = {d for t in texts for d in cc.dates_of(t, self.day)[0]}
        if (clocks and self.at not in clocks) or (days and self.day not in days):
            raise ch.Stuck("what opened is an event at another time")
        if not clocks and not days:
            raise ch.Stuck("what opened does not say when the event is")
        self.plan["card"] = [list(self._mark(i, entry)) for i in fresh[:80]]
        return fresh

    def without_card(self, items: list[Any]) -> list[Any]:
        """The page without a card that is open already, this event's from an earlier question or another one's: what a
        press opens is told by what is new on the page."""
        known = ch._pick(items, _CARD)
        close = ch._named(items, _CLOSE) if known is not None else []
        if not close:
            return items
        x, y = known.screen_rect[:2]
        near = min(close, key=lambda i: abs(i.screen_rect[0] - x) + abs(i.screen_rect[1] - y))
        if self.hands.press(near) is not False:
            self.until(lambda now: ch._pick(now, _CARD) is None, OPEN_S / 2)
        return self.read()

    @staticmethod
    def _mark(item: Any, entry: Any) -> tuple:
        ex, ey = entry.screen_rect[:2]
        return item.role, item.name, (item.screen_rect[0] - ex) // 8, (item.screen_rect[1] - ey) // 8

    @staticmethod
    def texts(card: list[Any]) -> list[str]:
        """What an event's card says, line by line, without its buttons."""
        out = [" ".join(i.name.split()) for i in card if i.role not in ("button", "menuitem", "tab") and 0 < len(i.name.strip()) <= 300]
        return list(dict.fromkeys(out))[:40]

    def facts(self, card: list[Any]) -> ch.Facts:
        own = normalize(self.title)
        texts = [normalize(i.name).replace(own, " ") for i in card if len(i.name) <= 120]
        entry = self.entry()
        line = [p.strip() for p in normalize(entry.name).replace(own, " ").split(",")] if entry is not None else []
        invited = ch._pick(card, _DELETE) is None and ch._pick(card, _REMOVE) is not None
        guests = invited or any(p in _ANSWERED for p in line) or any(_GUESTS.search(t) for t in texts)
        return ch.Facts(guests=guests, invited=invited, series=any(_REPEATS.search(t) for t in texts))

    # -- Google's own questions

    def questions(self, before: set[tuple], done: Callable[[list[Any]], bool], *, deleting: bool) -> str:
        """After Delete or Save was pressed: Google's dialogs, answered as the user said, until ``done`` twice in a
        row with no dialog open. "" when it is through, "told" / "series" when one says something the user was not
        asked about (it is closed again, nothing is changed)."""
        ok_twice, last = 0, time.monotonic()
        answered = set(self.pressed)
        while time.monotonic() < min(self.end, last + ch.GONE_S):
            items = self.read()
            fresh = [i for i in self.new(items, before) if self._key(i) not in answered]
            back = ch._pick(fresh, _BACK)
            this, every, ok = ch._pick(fresh, _THIS), ch._pick(fresh, _ALL), ch._pick(fresh, _OK)
            if ok is not None and (this is not None or every is not None or ch._pick(fresh, _AFTER) is not None):
                which = self.plan.get("which")
                if not which:
                    self.leave_it(back)
                    return "series"
                time.sleep(ch.GAP_S)
                fresh = [i for i in self.new(self.read(), before) if self._key(i) not in answered]  # all of it is there now
                button, sure = self.choose(_ALL if which == "all" else _THIS, fresh, before)
            elif ch._pick(fresh, _SEND | _DONT_SEND) is not None and self.asks_to_send(fresh, back):
                if deleting and not self.plan.get("guests"):
                    self.leave_it(back)
                    return "told"
                tell = bool(self.plan.get("tell") if self.send is None else self.send)
                button = ch._pick(fresh, _SEND if tell else _DONT_SEND)
                self.asked = True
                if button is None:
                    self.leave_it(back)
                    raise ch.Stuck("Google Calendar asks about an email to the other people in it, in words Voxling does "
                                   "not know, so it was closed again")
                sure = self.commit(button, "the answer to Google's question about an email")
                self.emailed = self.emailed or tell
            elif deleting and back is not None and ch._pick(fresh, _DELETE) is not None:
                button = ch._pick(fresh, _DELETE)
                sure = self.commit(button, "Delete in Google's own question")
            else:
                ok_twice = ok_twice + 1 if done(items) else 0
                if ok_twice >= 2:
                    self.left = True
                    return ""
                time.sleep(ch.GAP_S)
                continue
            if self.taken(button, sure, before, once=ch._pick([button], _SEND) is not None):
                answered |= {self._key(i) for i in fresh}
            ok_twice, last = 0, time.monotonic()
            time.sleep(ch.GAP_S)
        return ""

    @staticmethod
    def _key(item: Any) -> tuple:
        return item.role, item.name

    @staticmethod
    def asks_to_send(fresh: list[Any], back: Any) -> bool:
        """The dialog about the guests, not a "Send" of something else: it can be left, or offers not to send."""
        return back is not None or ch._pick(fresh, _DONT_SEND) is not None

    def leave_it(self, back: Any) -> None:
        if back is None or self.hands.press(back) is False:
            raise ch.Stuck("a question of Google Calendar is open that Voxling could not close; nothing was answered")

    def choose(self, names: frozenset[str], fresh: list[Any], before: set[tuple]) -> tuple[Any, bool]:
        """This event or all of them: its radio button, and OK only once it says that it is the chosen one. (OK, whether it
        was surely pressed)."""
        choice, ok, back = ch._pick(fresh, names), ch._pick(fresh, _OK), ch._pick(fresh, _BACK)
        if choice is None or ok is None:
            self.leave_it(back)
            raise ch.Stuck("Google Calendar does not offer that choice for this event, so its question was closed again")

        def made(items: list[Any]) -> list[Any]:
            now = self.new(items, before)  # read again: a page may have drawn the question anew
            mine = ch._pick(now, names)
            return now if mine is not None and self.hands.chosen(mine) else []

        now = self.until(made, FILL_S) if self.hands.press(choice) is not False else []
        ok = ch._pick(now or [], _OK)
        if ok is None:
            self.leave_it(ch._pick(self.new(self.read(), before), _BACK) or back)
            raise ch.Stuck("the choice between this event and all of them could not be made for sure, so Google's "
                           "question was closed again")
        return ok, self.commit(ok, "OK in Google's question about the repeating event")

    # -- delete

    def delete(self) -> str:
        card = self.open()
        found = self.facts(card)
        if found.guests and not self.plan.get("guests"):
            return "told"
        if found.series and not self.plan.get("which"):
            return "series"
        button = ch._pick(card, _DELETE) or ch._pick(card, _REMOVE)
        self.where = self.place
        if button is None:
            button = self.page_delete(card)
        self.before = before = self.keys(self.read())
        self.pressed = {self._key(button)}  # a card that moves before it closes is no question of Google's
        self.commit(button, "Delete")
        return self.questions(before, lambda _items: self.gone(self.where), deleting=True)

    def answer_late(self) -> str | None:
        return None  # ``questions`` waits for them all

    def after(self) -> cc.Look:
        """What the calendar shows now that Delete was pressed."""
        if self.left:
            time.sleep(4 * ch.GAP_S)  # a deletion Google could not do puts the event back
            self.read()
            back = self.entry()
        else:
            back = self.until(lambda _items: self.entry(), SETTLE_S)
        if back is not None:
            return Found("found", [Entry(back, self.day, self.at)]).look()
        if not self.left:  # a question went away before it was answered: is it this page, whole, without the event?
            for _ in range(3):
                self.read()
                if not self.gone(self.where):
                    return cc.Look("unknown", "a question of Google Calendar may be open")
                time.sleep(ch.GAP_S)
            self.left = True
        return cc.Look("absent")

    def gone(self, where: Place | None) -> bool:
        """The same page without the event. What else was on it is there still: a page that is loading, or hidden
        behind a dialog Voxling does not know, shows no events either."""
        if self.place is None or self.place.kind == "eventedit" or (
                where is not None and where.kind and self.place.kind not in ("", where.kind)):
            return False
        names = {i.name for i in self.page.items}
        return self.entry() is None and len(self.still & names) >= 0.7 * len(self.still)

    def page_delete(self, card: list[Any]) -> Any:
        """Delete in the menu of the event's own page, for a card that has none."""
        self.to_form(card)
        before = self.keys(self.read())
        more = ch._pick(self.page.items, _MORE)
        if more is not None and self.hands.press(more) is not False:
            button = self.until(lambda now: ch._pick(self.new(now, before), _DELETE | _REMOVE), OPEN_S)
            if button is not None:
                return button
        raise ch.Stuck("the event shows no Delete that Voxling can press")

    # -- change

    def own_fields(self, known: bool = False) -> list[Any]:
        """The controls of the event's page. The browser's address bar is no title field, whatever it is called.
        ``known``: as they were read last will do, when nothing was done to the page since then (``SNAP_S``)."""
        acts = self.hands.acts
        if known and self._snap is not None and self._snap[0] == acts and time.monotonic() - self._snap[1] <= SNAP_S:
            return self._snap[2]
        titles = {normalize(self.title), normalize(self.plan.get("new_title") or self.title)}
        self.raw = self.hands.fields(self.hwnd)
        out = [e for e in self.raw if not cc._FORM_TITLE.search(str(e.name or "")) or normalize(e.value) in titles]
        self._snap = (acts, time.monotonic(), out)
        return out

    def form(self, known: bool = False) -> dict[str, Any]:
        """The fields of the event's page by what they hold."""
        return ch._form_fields(self.own_fields(known))

    def to_form(self, card: list[Any]) -> dict[str, Any]:
        """The event's own page, once it shows this event's name and start."""
        way = ch._pick(card, _EDIT)
        if way is None:
            raise ch.Stuck("the event shows no Edit that Voxling can press")
        self.press(way, "Edit")
        end = min(self.end, time.monotonic() + FORM_S)
        while time.monotonic() < end:
            self.read()
            form = self.form()
            if "title" in form and "start time" in form and cc.clocks_of(form["start time"].value or "") == [self.at] \
                    and self.dated(form.get("start date"), self.day):
                return form
            time.sleep(ch.GAP_S)
        raise ch.Stuck("the event's page did not open, or does not show its name, day and time in a way Voxling can read; "
                       "nothing was changed")

    @staticmethod
    def dated(item: Any, day: date) -> bool:
        return item is not None and cc.dates_of(str(item.value or ""), day)[0] == [day]

    def change(self, start: datetime, title: str) -> str:
        """The new name and start in the event's own page, and its place, description and guests when the plan has them:
        "saved" when Save was pressed and the page went back to the calendar; "open" when it is filled and waits for the
        user, who wants the others to be told; "same" when the page was like that already (it is closed again)."""
        card = self.open()
        found = self.facts(card)
        if found.series and not self.plan.get("which"):
            return "series"
        self.has_guests = found.guests
        self.stands = "its card is open on the calendar"
        form = self.to_form(card)
        self.stands = "its own page is open, with nothing changed on it"
        self.times["page"] = time.monotonic()
        if not self.plan.get("which") and any(
                _REPEATS.search(normalize(f"{e.name} {e.value or ''}")) and len(e.name) <= 80
                for e in self.raw if e.role in ("combobox", "button")  # the snapshot ``to_form`` just read
                and not cc.title_in(e.name, self.title)):
            return "series"
        old = datetime.combine(self.day, datetime.strptime(self.at, "%H:%M").time())
        length = timedelta(minutes=int(self.plan.get("new_minutes") or 0) or int(self.plan.get("minutes") or 0))
        if title != self.title:
            self.fill("title", [title], lambda v: " ".join(v.split()) == title)
        steps = [("start date", old, start), ("start time", old, start)]
        if length and ("end date" in form or "end time" in form):
            # Google moves the end with the start; what is right already is left alone.
            was = old + timedelta(minutes=int(self.plan.get("minutes") or 0))
            steps += [("end date", was, start + length), ("end time", was, start + length)]
        for key, was, now in steps:
            if key in form:
                self.fill(key, None, self._right(key, now), now=now)
            elif key.startswith("start"):
                raise ch.Stuck(f"its page shows no {key} that Voxling can fill in; it is open and NOT saved")
        other = self.rest()
        if title != self.title or start != old or int(self.plan.get("new_minutes") or 0) not in (0, int(self.plan.get("minutes") or 0)):
            other = True
            self.stands = "its own page is open and NOT saved"
        read = self.form(known=True)
        if normalize(str(read["title"].value or "") if "title" in read else "") != normalize(title) or not all(
                self._right(key, now)(str(read[key].value or "")) for key, _was, now in steps if key in read):
            raise ch.Stuck("its page is open and NOT saved: it does not read as asked")
        self.times["filled"] = time.monotonic()
        if not other:
            self.leave_page()
            return "same"
        if found.guests and self.plan.get("tell") and self.send is None:
            return "open"
        # The page can list a guest and drop it again while it looks the address up: only one that is still there is saved.
        # And a guest who was taken out was gone at one reading of the page: they are read to be off it still.
        added, removed = self.done["added"], self.done["removed"]
        if (added or removed) and not self.until(lambda now: all(self.listed(now, a) for a in added)
                                                 and not any(self.listed(now, a) for a in removed), GUEST_S):
            now = list(self.page.items)
            if any(self.listed(now, a) for a in removed):
                self.final = True
                self.done["removed"] = [a for a in removed if not self.listed(now, a)]
                self.stands = "its own page is open and NOT saved, and a guest who was taken out is listed on it again"
                raise ch.Stuck("its own page is open and NOT saved: a guest who was taken out is listed on it again")
            self.done["added"] = [a for a in added if self.listed(now, a)]
            self.stands = "its own page is open and NOT saved, and the new guest is not listed on it"
            raise ch.Stuck("its own page is open and NOT saved: the page listed the new guest and dropped it again")
        save = self.until(events.save_button, FILL_S)  # from the page alone: a browser can have a Save of its own
        if save is None:
            raise ch.Stuck("its page is open and NOT saved: it shows no Save that Voxling can press")
        before = self.keys(self.read())
        self.commit(save, "Save")
        try:
            out = self.questions(before, lambda _items: self.back_there(), deleting=False)
        except ch.Stuck as exc:
            raise ch.Stuck(f"its page is open and NOT saved: {exc}") from None
        if out == "" and not self.left:
            raise ch.Stuck("its page is still open after Save was pressed: Google Calendar may be asking something")
        return out or "saved"

    def back_there(self) -> bool:
        """Has the event's page gone back to the calendar? It does that only when it has saved. From the page as it was
        just read: its address is the calendar's again, and its Save is gone."""
        return self.place is not None and self.place.kind != "eventedit" and not any(
            i.role == "button" and " ".join(i.name.casefold().split()) in events.SAVE_NAMES for i in self.page.items)

    # -- the rest of the event's page: its place, its description, its guests

    def named(self, names: frozenset[str], known: bool = False) -> Any:
        """A field of the event's page by its whole name. ``known``: as ``own_fields`` has it; read again when it is
        not there."""
        for old in (True, False) if known else (False,):
            got = next((e for e in self.own_fields(old) if e.role in _FIELD_ROLES and not getattr(e, "secure", False)
                        and ch._flat(e.name) in names), None)
            if got is not None:
                return got
        return None

    def rest(self) -> bool:
        """The place, the description and the guests the plan asks for. True when the page was changed by it."""
        changed = False
        # The guests first: when one of them can't be told on the page, nothing else was put on it yet.
        self.done = {"added": [], "there": [], "removed": [], "absent": []}
        for address in self.plan.get("remove") or ():
            out = self.remove_guest(address)
            self.done["removed" if out else "absent"].append(address)
            if out:  # which way the page heard it (ways and seconds, never a name): a press, the second one, the key
                log.info("google calendar: a guest taken out %s; tries %s", self.took_out, self.removal.get("tries"))
            changed = changed or bool(self.done["removed"])
        for address in self.plan.get("add") or ():
            self.done["added" if self.add_guest(address) else "there"].append(address)
            changed = changed or bool(self.done["added"])
        for what, names, key in (("place", _PLACE_FIELD, "new_place"), ("description", _NOTES_FIELD, "new_details")):
            if self.plan.get(key) is not None:
                # The description is a box of rich text on the real page: it takes what is typed, key by key.
                changed = self.put(what, names, str(self.plan[key]), keys=what == "description") or changed
        return changed

    def focus_on(self, names: frozenset[str]) -> Any:
        """That field with the focus in it, as the page says: keys go to the box that has the focus, so they are sent only
        when this is read. None when it does not get the focus."""
        box = self.named(names, known=True)
        if box is not None and not box.focused:
            self.hands.leave(box)
            box = self.wait(lambda: next((b for b in [self.named(names)] if b is not None and b.focused), None), FILL_S)
        return box if box is not None and box.focused else None

    def put(self, what: str, names: frozenset[str], text: str, keys: bool = False) -> bool:
        """Put ``text`` in a field and read it back. False when it held that already. ``keys``: it is typed with keys
        posted to the window, with the focus read to be in that field (``Hands.write``)."""
        # Without its spaces and line breaks: a box of rich text reads back as its lines one after the other, with
        # nothing between them (two lines typed in Chrome read as "Two linesof text", 24 Dec 2026).
        want = "".join(text.split())

        def holds(item: Any) -> str | None:
            """What the box holds; None: nothing (an empty box reads as its own name in Chromium, and one that opens a
            list as its state)."""
            value = "".join(str(item.value or "").split())
            if value == want:
                return value
            if item.role == "combobox":  # only such a box reads with a state: a description of the one word "expanded" is a text
                value = "".join(text_in(item).split())
            return value if value and (value == want or value != "".join(str(item.name or "").split())) else None

        ended: list[str] = []

        def go_on() -> bool:
            """Before each further line: the focus is read again, and the time that is left."""
            if self.stop is not None and self.stop.is_set():
                ended.append("it was stopped")
            elif time.monotonic() >= self.end:
                ended.append("the time for it ran out")
            else:
                now = self.named(names)
                if now is None or not now.focused:
                    ended.append("the focus left its box")
            return not ended

        item = self.named(names, known=True)
        if item is None:
            raise ch.Stuck(f"{self.stands}: it shows no {what} field that Voxling knows")
        if item.role == "combobox" and want.casefold() in _STATES:
            # Such a box reads "collapsed" when it is empty: a text of that one word can't be told from nothing.
            raise ch.Stuck(f"{self.stands}: a {what} of the one word '{text.strip()[:20]}' can't be told from an empty box as "
                           "Voxling reads it, so it was not typed")
        if (holds(item) or "") == want:
            return False
        for _ in range(2):
            if keys:
                box = self.focus_on(names)
                if box is None:
                    raise ch.Stuck(f"{self.stands}: the {what} did not take the focus, so nothing was typed in it")
                if not self.hands.write(self.hwnd, text, holds(box) is not None, go_on):
                    self.stands = "its own page is open and NOT saved"
                    raise ch.Stuck(f"its own page is open and NOT saved: typing the {what} ended before its last line "
                                   f"({ended[0]}), so that no key goes anywhere else" if ended else
                                   f"its own page is open and NOT saved: the keys for the {what} did not reach the browser")
            else:
                self.hands.fill(item, text)
            self.stands = "its own page is open and NOT saved"
            end = time.monotonic() + FILL_S
            while True:
                item = self.named(names)
                if item is not None and (holds(item) or "") == want:
                    return True
                if item is None or time.monotonic() >= end:
                    break
                time.sleep(ch.GAP_S)
            if item is None:
                break
        raise ch.Stuck(f"its own page is open and NOT saved: the {what} could not be filled in")

    @staticmethod
    def lines(items: list[Any]) -> list[Any]:
        """The lines of the page that can be a guest's: its rows with a name, beside those inside one of its boxes. The
        description is a box whose text is on the page too, and a line of a list in it reads as a row, as any item of a
        list does."""
        boxes = [i for i in items if i.role in _FIELD_ROLES and i.screen_rect[2] > 0 and i.screen_rect[3] > 0]
        # ... a box that holds no other box: should the page itself ever read as one, it is not the description
        boxes = [b for b in boxes if not any(c is not b and _within(c, b.screen_rect) for c in boxes)]
        return [i for i in items if i.role == "row" and i.name.strip() and not any(_within(i, box.screen_rect) for box in boxes)]

    def listed(self, items: list[Any], address: str) -> list[Any]:
        """The lines of the page (``lines``) that name a guest with that address. Until the review of 24 Dec 2026 any text
        of the page that held the address counted: with the address in the event's description, a new guest "was a guest
        already" and was never added."""
        also = self.shown.get(address.casefold(), "")
        return [i for i in self.lines(items) if names_guest(i.name, address, also)]

    def naming(self, items: list[Any], address: str) -> list[Any]:
        """Everything of the page that names that guest, of any kind, beside its boxes: for counts, never to act on."""
        also = self.shown.get(address.casefold(), "")
        return [i for i in items if i.role not in _FIELD_ROLES and names_guest(i.name, address, also)]

    def add_guest(self, address: str) -> bool:
        """Put the address in the guests field and make a guest of it: a pick from the list under the field when that
        names the address, else Enter with the focus read to be in that field. True once the page lists the guest;
        False when it did already. Raises ``Stuck`` when the address stays text in the field: nothing is saved then."""
        box = self.named(_GUEST_FIELD, known=True)
        if box is None:
            raise ch.Stuck(f"{self.stands}: it shows no guests field that Voxling knows")
        items = self.read()
        if self.listed(items, address):
            return False
        before, self.picked = self.keys(items), ""
        self.hands.fill(box, address)
        self.stands = "its own page is open and NOT saved, with the address typed in the guests field and not added"

        def typed() -> Any:
            now = self.named(_GUEST_FIELD)
            return now if now is not None and same_address(text_in(now), address) else None

        box = self.wait(typed, FILL_S)
        if box is not None and self.becomes_guest(address, before, box, typed, ("pick", "enter")):
            return True
        # Once more with the address typed key by key: a page can show what was put in a field without having heard of it.
        if self.focus_on(_GUEST_FIELD) is not None and self.hands.write(self.hwnd, address, typed() is not None):
            box = self.wait(typed, FILL_S)
            if box is not None and self.becomes_guest(address, before, box, typed, ("pick", "enter", "pick")):
                return True
        if typed() is not None and self.others(before, address):
            raise ch.Stuck("its own page is open and NOT saved: the address is typed in the guests field, and the list under "
                           "it offers other entries than this address, so Enter was not pressed (it could take one of them)")
        raise ch.Stuck("its own page is open and NOT saved: the address is typed in the guests field, but it did not "
                       "become a guest there" if typed() is not None else
                       "its own page is open and NOT saved: the guests field did not take the address")

    def others(self, before: set[tuple], address: str) -> list[Any]:
        """What the list under the guests field offers beside this address, on the page as last read: Enter can take the
        one that is marked there, who is someone else."""
        return [i for i in self.new(list(self.page.items), before) if i.role in ("row", "menuitem") and i.enabled
                and address.casefold() not in addresses_in(i.name)]

    def becomes_guest(self, address: str, before: set[tuple], box: Any, typed: Callable[[], Any], ways: tuple[str, ...]) -> bool:
        """The address that is in the guests field becomes a guest: by a pick from the list under the field, else by
        Enter, and then (``ways``) the list once more."""
        for n, way in enumerate(ways):
            if n == 2 and typed() is None:
                pass  # the page took it meanwhile: nothing more is pressed, it is only looked at once more
            elif way == "pick":
                option = self.until(lambda now: self.offered(self.new(now, before), address), PICK_S)
                if option is None or self.hands.press(option) is False:
                    continue
                name = " ".join(w for w in re.split(r"[\s<>(),;]+", option.name) if w and not same_address(w, address))
                if name:
                    self.shown[address.casefold()] = name  # someone the account knows is listed by their name
                self.picked = normalize(name)
                box = None
            else:
                if self.others(before, address):
                    continue  # Enter would take what the list marks, and that is not this address
                # Read anew, always: Enter anywhere else can save the page, and where the focus was a second ago (before a
                # pick that did not come) is not where it is.
                box = typed()
                if box is not None and not box.focused:
                    self.hands.leave(box)  # the focus goes to it; Enter anywhere else can save the page
                    box = self.wait(lambda: next((b for b in [typed()] if b is not None and b.focused), None), FILL_S)
                if box is None or not box.focused or not self.hands.enter(self.hwnd):
                    box = None
                    continue
                box = None
            if self.until(lambda now: self.is_guest(now, before, address), GUEST_S):
                self.stands = "its own page is open and NOT saved, with the guest added"
                return True
            if self.strays(self.read(), before, address):
                # Something else got in: nothing more is typed or pressed, and no job goes on from this page.
                self.final = True
                self.stands = "its own page is open and NOT saved, and it lists something that was not asked for"
                raise ch.Stuck("its own page is open and NOT saved: after the address was entered the guests field is empty, "
                               "and what the page lists now is not this address (Google Calendar may have taken another "
                               "entry from its list)")
        return False

    def wait(self, ready: Callable[[], Any], seconds: float) -> Any:
        end = min(self.end, time.monotonic() + seconds)
        while True:
            got = ready()
            if got or time.monotonic() >= end:
                return got
            time.sleep(ch.GAP_S)

    @staticmethod
    def offered(fresh: list[Any], address: str) -> Any:
        """The entry for exactly this address in the list that opened under the guests field."""
        key = address.casefold()
        fits = [i for i in fresh if i.role in ("row", "menuitem") and i.enabled  # an option of a list reads as a row
                and key in addresses_in(i.name)]
        return fits[0] if len(fits) == 1 else None

    def is_guest(self, now: list[Any], before: set[tuple], address: str) -> bool:
        """The address is out of the field, and something new on the page holds exactly this address, or the name of the
        entry that was picked for it from the list under the field (``shown``). Nothing else is proof: until the review
        of 24 Dec 2026 any new line with an emptied field counted, so a note of the page, or another person whom Enter
        took from that list, was told as the guest, with their name kept for the look afterwards."""
        new = {id(i) for i in self.new(now, before)}
        fresh = [i for i in self.lines(now) if id(i) in new]
        box = self.named(_GUEST_FIELD)
        if box is None or same_address(text_in(box), address):
            return False
        if any(id(i) in new for i in self.listed(now, address)):
            return True
        for i in fresh:  # after a pick: the entry said more than the name ("Kim Park, press Tab"), the guest's line begins it
            head = re.split(r",| \(", " ".join(i.name.split()))[0].strip()
            if len(head) > 1 and self.picked and (self.picked + " ").startswith(normalize(head) + " "):
                self.shown[address.casefold()] = head
                return True
        return False

    def strays(self, now: list[Any], before: set[tuple], address: str) -> bool:
        """The guests field was emptied, and the page lists something new that is not this address."""
        box = self.named(_GUEST_FIELD)
        value = text_in(box) if box is not None else ""
        if box is None or (value and value != " ".join(str(box.name or "").split())):
            return False  # the address, or something else, is still text in the field
        new = {id(i) for i in self.new(now, before)}
        fresh = [i for i in self.lines(now) if id(i) in new and ch._flat(i.name) not in _REMOVE_GUEST]
        return bool(fresh) and not any(id(i) in new for i in self.listed(now, address))

    def remove_guest(self, address: str) -> bool:
        """Press the guest's own Remove on the page. False when the page lists no guest with that address."""
        items = self.read()
        rows = self.listed(items, address)
        if not rows:
            # "Not among its guests" is true only of a page that shows its guests by their addresses: one it lists by a
            # name can be this very address (told as "not among its guests", checked, until the review of 24 Dec 2026).
            lines = self.lines(items)
            by_name = [i for i in lines if not addresses_in(i.name)]
            if by_name or (self.has_guests and not lines):
                self.final = True
                raise ch.Stuck(f"{self.stands}: the page lists "
                               + (f"{len(by_name)} of the people in it by a name and not by an address" if by_name else
                                  "none of the people in it in a way Voxling can read")
                               + ", so it can't be told whether the guest to take out is one of them")
            return False
        if self.line_of(items, address) is None:
            raise ch.Stuck(f"{self.stands}: the guest is named there only in a line that names other people too, so their own "
                           "line can't be told")
        also = self.shown.get(address.casefold(), "")
        first = self.remove_of(items, address)
        # Where it shows only with the pointer or the focus on the guest, the focus is put on their line first.
        button = first if first is not None else self.remove_with_focus(address)
        if button is None:
            raise ch.Stuck(f"{self.stands}: the guest is listed there, with no Remove on their own line that Voxling knows")
        # A Remove that names this guest can't be anything else's. One that is only called Remove is theirs by its place.
        sure = remove_kind(button.name, address, also) == "named"
        self.removal = {"at_first_look": first is not None, "names_the_guest": sure, "tries": []}

        def gone(way: str, sent: Any) -> bool:
            """Did the guest's line go? Each try is kept for the log and the check: how, whether the line went, after how
            long, and whether the press or the key went out without an error from the app."""
            begun = time.monotonic()
            went = bool(self.until(lambda now: not self.listed(now, address), GUEST_S))
            self.removal["tries"].append([way, went, round(time.monotonic() - begun, 1), bool(sent)])
            return went

        sent = self.press(button, "the guest's Remove")
        self.stands = "its own page is open and NOT saved"
        if gone("press" if first is not None else "press, focus on the line", sent):
            self.took_out = "at once" if first is not None else "with the focus on the line"
            return True
        # A Remove was pressed and the guest stayed: no job goes on from this page, and nothing on it is saved, until one
        # of the further tries here takes the guest out (the review of 24 Dec 2026: such a page went to a screen job
        # with "click Save once").
        self.stands = "its own page is open and NOT saved, after a Remove that did not take the guest out"
        self.final = True
        if first is not None:
            # A press can go unheard while neither the pointer nor the focus is on the guest's line: once more, with the
            # focus there, and only on the very same button. When the line's Remove is another button now, the first
            # press went to something else: nothing more is pressed.
            again = self.remove_with_focus(address)
            same = again is not None and (self.same_button(again, first) or (sure and ch._flat(again.name) == ch._flat(first.name)))
            if again is not None and not same:
                self.final = True
                log.info("google calendar: a Remove was pressed and the guest stayed; their line's Remove is another button")
                raise ch.Stuck("its own page is open and NOT saved: a Remove was pressed and the guest stayed, and with the "
                               "focus on the guest's line their Remove is another button, so the first press may have taken "
                               "something else off the page")
            if again is not None:
                sent = self.press(again, "the guest's Remove")
                if gone("press, focus on the line", sent):
                    self.took_out = "at the second press, with the focus on the line"
                    self.final, self.stands = False, "its own page is open and NOT saved"
                    log.info("google calendar: a guest's Remove was heard at the second press, with the focus on the line")
                    return True
        # The key way, only for a Remove that names this guest: a web page hears Enter on the button that has the focus
        # where it does not hear a press that comes without the pointer.
        if sure and self.enter_on(address) and gone("enter, focus on the button", True):
            self.took_out = "by Enter, with the focus on their Remove"
            self.final, self.stands = False, "its own page is open and NOT saved"
            log.info("google calendar: a guest's Remove was heard by Enter, with the focus on it")
            return True
        if not self.listed(self.read(), address):  # the line went later than a try was given up
            self.took_out, self.removal["late"] = "late, after the last try was given up", True
            self.final, self.stands = False, "its own page is open and NOT saved"
            return True
        log.info("google calendar: a guest's Remove did not take the guest out: %s", self.removal)
        raise ch.Stuck("its own page is open and NOT saved: the guest is still listed after their own Remove was pressed")

    def enter_on(self, address: str) -> bool:
        """Enter on the guest's own Remove: the focus is put on that very button, and the key is posted only when the focus
        is read to be on a button that names this guest's Remove. Enter anywhere else can save the page."""
        also = self.shown.get(address.casefold(), "")
        button = self.remove_of(self.read(), address)
        if button is None or remove_kind(button.name, address, also) != "named":
            return False
        self.hands.leave(button)
        on = self.wait(lambda: any(e.focused and e.role == "button" and remove_kind(str(e.name or ""), address, also) == "named"
                                   for e in self.hands.fields(self.hwnd)), FILL_S)
        self.removal["focus_on_the_button"] = bool(on)
        return bool(on) and bool(self.hands.enter(self.hwnd))

    def line_of(self, items: list[Any], address: str) -> Any:
        """A guest's own line on the page: the row that names them and nobody else (the smallest, when rows lie in one
        another). The real page names a guest in three kinds of things (a button, a row and a text, 24 Dec 2026): the row
        is the line, and a page that names them in no row has no line of theirs that Voxling can tell."""
        key = address.strip().casefold()
        own = [i for i in self.listed(items, address) if not addresses_in(i.name) - {key}]
        return min(own, key=lambda i: i.screen_rect[2] * i.screen_rect[3], default=None)

    def remove_with_focus(self, address: str) -> Any:
        """The focus is put on the guest's line, and the Remove of that line is looked for again."""
        line = self.line_of(self.read(), address)
        if line is None:
            return None
        self.hands.leave(line)
        # The focus can come a moment after it was asked for (in Chrome on a hidden desktop it came after the press that
        # followed at once, and that press went unheard). The snapshot of the controls says where it is; when that never
        # says so, the page has had this moment at least.
        also = self.shown.get(address.casefold(), "")
        self.wait(lambda: any(e.focused and e.role not in _FIELD_ROLES and names_guest(str(e.name or ""), address, also)
                              for e in self.hands.fields(self.hwnd)), FILL_S)
        return self.until(lambda now: self.remove_of(now, address), 2 * PICK_S)

    def remove_of(self, items: list[Any], address: str) -> Any:
        """The Remove of a guest's own line (``line_of``), or None. It is a button with none of the page's fixed ids
        (``_OWN_ID``) that is
        - named for this guest and nobody else ("Remove kim@example.com from this event"), at the height of their row,
          wherever along it: on the real page it stands 40 px beyond the row's end (the third real run, 24 Dec 2026);
        - or called by a word for Remove alone, with its middle inside their row: never beside the row or beyond an end;
        and the only such button: with two of them, neither is taken. Never a Remove of something else ("Remove
        notification", another guest's, every "Eliminar ...", "Supprimer ...", "حذف ...").
        The second real run pressed a Remove at the guest's height and the guest stayed. The rule after it reached up to
        four line heights beyond a row's end and took any button whose name began with a word for Remove: a review
        pressed the notification's own Remove with it, and the page was saved. The rule after that took a Remove inside
        the row only, and found none on the real page."""
        line = self.line_of(items, address)
        if line is None:
            return None
        also = self.shown.get(address.casefold(), "")
        _x, y, _w, h = line.screen_rect
        fits = []
        for i in items:
            if i.role != "button" or not i.enabled or _OWN_ID.fullmatch(str(getattr(i, "automation_id", "") or "")):
                continue
            kind = remove_kind(i.name, address, also)
            middle = i.screen_rect[1] + i.screen_rect[3] / 2
            if (kind == "named" and y <= middle <= y + h) or (kind == "bare" and _within(i, line.screen_rect)):
                fits.append(i)
        return fits[0] if len(fits) == 1 else None

    @staticmethod
    def same_button(a: Any, b: Any) -> bool:
        """Two readings of one button: its name, its id, and its place to a few pixels."""
        return (ch._flat(a.name), str(getattr(a, "automation_id", "") or "")) == (ch._flat(b.name), str(getattr(b, "automation_id", "") or "")) \
            and all(abs(p - q) <= 8 for p, q in zip(a.screen_rect, b.screen_rect))

    def leave_page(self) -> None:
        """Close an event's page on which nothing was changed. One that asks whether to discard is left as it is."""
        items = self.read()
        close = next((i for i in items if i.role == "button" and i.enabled
                      and str(getattr(i, "automation_id", "") or "") == _CLOSE_ID), None) or ch._pick(items, _CLOSE)
        if close is not None and self.hands.press(close) is not False and self.until(lambda _items: self.back_there(), OPEN_S):
            self.left, self.stands = True, "the calendar is open, with nothing changed"

    @staticmethod
    def _right(key: str, now: datetime) -> Callable[[str], bool]:
        if key.endswith("date"):
            return lambda v: cc.dates_of(v, now.date())[0] == [now.date()]
        return lambda v: cc.clocks_of(v) == [f"{now:%H:%M}"]

    def fill(self, key: str, ways: list[str] | None, right: Callable[[str], bool], *, now: datetime | None = None) -> None:
        """Put the new value in a field and leave the field, which is when the page reads a day or a time, then read
        it back. ``ways``: the ways to write it, tried in turn; None: worked out from how the field shows it now."""
        # Read anew once a field was filled: the page works on a day or a time after the field is left, and what is put
        # in the next field too early is lost when it draws them again.
        item = self.form(known=not self.filled).get(key)
        value = str(item.value or "") if item is not None else ""
        if item is not None and right(value):
            return
        if ways is None and now is not None:
            ways = date_ways(value, now.date(), self.day) if key.endswith("date") else clock_ways(value, now)
        ways = (ways or [])[:4]
        for text in ways + ways[:1]:  # once more: a page that draws its fields again drops what was just put in one
            fields = self.form()
            if key not in fields:
                break
            self.filled = True
            self.hands.fill(fields[key], text)
            other = next((fields[k] for k in ("title", "start date", "start time") if k != key and k in fields), None)
            if other is not None:
                self.hands.leave(other)
            end = time.monotonic() + FILL_S
            while True:
                item = self.form().get(key)
                if item is not None and right(str(item.value or "")):
                    return
                if time.monotonic() >= end:
                    break
                time.sleep(ch.GAP_S)
        raise ch.Stuck(f"its page is open and NOT saved: the {key} could not be filled in")


    # -- a new event

    def new_form(self, start: datetime, was: frozenset[tuple[int, str]]) -> tuple[bool | None, str]:
        """Wait for the page of a new event that was just opened, and read it: (right, seen) as ``event_form`` says it.
        ``was``: the event pages that were in front before; one of them is not the new one."""
        begun = time.monotonic()
        steady, since = None, begun
        out: tuple[bool | None, str] = (None, "its page did not show in a browser window Voxling can read")
        while time.monotonic() < self.end:
            if self.stop is not None and self.stop.is_set():
                raise ch.Stuck("it was stopped")
            for i, w in enumerate(_browser_windows()[:4]):
                if i and not is_calendar_title(w.title):
                    continue
                self.use(w)
                self.read()
                now = time.monotonic()
                if self.place is None or self.place.kind != "eventedit" or (
                        (w.hwnd, self.page.url) in was and now - begun < SAME_PAGE_S):
                    continue
                form = event_form.read(self.own_fields(), start.date())
                if form is None:
                    continue
                out = form.judge(self.title, start)
                if (w.hwnd, form.mark) != steady:
                    steady, since = (w.hwnd, form.mark), now
                    log.info("google calendar: the form reads: %s", form.logged(self.title))
                if out[0] is True or (now - since >= STEADY_S and form.titles and (form.days or form.starts)):
                    return out
                break
            time.sleep(2 * ch.GAP_S)
        return out

    def save_new(self) -> str:
        """Press Save once and answer Google's question about the guests as the user did: "" when the page went back to
        the calendar, else why it is not saved."""
        save = self.until(events.save_button, FILL_S)
        if save is None:
            return "its page shows no Save that Voxling can press"
        before = self.keys(self.read())
        try:
            self.commit(save, "Save")
            asked = self.questions(before, lambda _items: self.back_there(), deleting=False)
        except ch.Stuck as exc:
            if self.sent:  # it went back all the same: the calendar says what is there, and no second one is made
                self.read()
                return "" if self.back_there() else str(exc)
            return str(exc)
        if asked:
            return "Google Calendar asked something about a repeating event, and it was closed again"
        if not self.left and (self.place is None or self.place.kind == "eventedit"):
            return "its page is still open after Save was pressed: Google Calendar may be asking something"
        return ""


# --------------------------------------------------------------------------- a day and a time as a field shows them


_LANGUAGES = ("en", "es", "fr", "nl", "ar")


def _month_words(word: str, was: int, now: int) -> list[str]:
    """``now``'s month written like ``word`` is for ``was``: "Dec" -> "Jan", "déc." -> "janv."."""
    from PySide6.QtCore import QLocale

    out: list[tuple[bool, str]] = []
    for lang in _LANGUAGES:
        locale = QLocale(lang)
        for form in (QLocale.FormatType.ShortFormat, QLocale.FormatType.LongFormat):
            for name in (locale.monthName, locale.standaloneMonthName):
                if normalize(name(was, form)).strip(".") == normalize(word).strip("."):
                    out.append((name(was, form) != word, name(now, form)))  # the very same spelling first
    return list(dict.fromkeys(text for _other, text in sorted(out, key=lambda x: x[0])))


def _bare(text: Any) -> str:
    """Without the direction marks a right-to-left page puts in, and with one kind of space."""
    return " ".join("".join(c for c in str(text or "") if unicodedata.category(c) != "Cf").split())


def date_ways(shown: str, now: date, near: date) -> list[str]:
    """The ways to write ``now`` in a field that shows ``shown`` ("Dec 22, 2026", "22 déc. 2026", "22/12/2026"). []
    when it is not read, or its day and month can't be told apart: never a guess."""
    text = _bare(shown)
    days = cc.dates_of(text, near)[0]
    if len(days) != 1:
        return []
    was = days[0]
    parts = re.findall(r"\d+|[^\W\d_]+\.?|[\W_]+", text)
    numbers = [i for i, p in enumerate(parts) if p.isdigit()]
    words = [i for i, p in enumerate(parts) if normalize(p).strip(".") in cc._MONTH_WORDS]
    years = [i for i in numbers if int(parts[i]) == was.year]
    rest = [i for i in numbers if i not in years]
    if len(years) > 1 or (not years and now.year != was.year):
        return []
    put: dict[int, list[str]] = {i: [str(now.year)] for i in years}
    if len(words) == 1 and len(rest) == 1:
        put[rest[0]] = [str(now.day)]
        put[words[0]] = [parts[words[0]]] if now.month == was.month else _month_words(parts[words[0]], was.month, now.month)
    elif not words and len(rest) == 2 and was.day != was.month:
        for i in rest:
            put[i] = [str(now.day if int(parts[i]) == was.day else now.month).zfill(len(parts[i]))]
    else:
        return []
    out = [""]
    for i, part in enumerate(parts):
        out = [o + p for o in out for p in put.get(i, [part])]
    arabic = re.search("[٠-٩]", text)
    return [o.translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")) for o in out] if arabic else out


_PARTS = (("am", "pm"), ("AM", "PM"), ("a.m.", "p.m."), ("a. m.", "p. m."), ("a.\u00a0m.", "p.\u00a0m."), ("ص", "م"),
          ("صباحا", "مساء"), ("صباحًا", "مساءً"))


def clock_ways(shown: str, now: datetime) -> list[str]:
    """The ways to write ``now``'s time in a field that shows ``shown`` ("10:00pm", "22:00", "10:00 م")."""
    text = "".join(c for c in str(shown or "") if unicodedata.category(c) != "Cf").strip()
    m = re.fullmatch(r"(\d{1,2})([:.])(\d{2})(\s*)(\D*)", text)
    if m is None or not cc.clocks_of(text):
        return []
    if not m[5]:
        out = [f"{now.hour:02}{m[2]}{now.minute:02}"]
    else:
        half = next((pair for pair in _PARTS if m[5] in pair), None)
        if half is None:
            return []
        out = [f"{(now.hour + 11) % 12 + 1}{m[2]}{now.minute:02}{m[4]}{half[now.hour >= 12]}"]
    return [o.translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")) for o in out] if re.search("[٠-٩]", text) else out


# --------------------------------------------------------------------------- a new event, for ``events``


@dataclass
class Made:
    """What came of a new event. ``state``: saved (seen on the calendar) | other_time (it shows it at another time) |
    unconfirmed (saved, not seen there) | unsaved (right, but Save did not work) | wrong (it reads differently) | unread
    | guests (its guest list is not the one the user approved: Save was not pressed)."""

    state: str
    seen: str = ""
    sent: bool = False  # the invitation went to the guests
    asked: bool = False  # Google asked about an email to the guests, and was answered as the user said


async def open_pages() -> frozenset[tuple[int, str]]:
    """The event pages that are in front in a browser window now: (window, address). None of them is the new event's."""
    windows = [w for w in await asyncio.to_thread(_browser_windows) if is_calendar_title(w.title)][:4]
    if not windows:
        return frozenset()

    def work(hands: Any, _stop: threading.Event) -> frozenset[tuple[int, str]]:
        urls = [(w.hwnd, hands.page(w.hwnd, True).url) for w in windows]
        return frozenset((hwnd, url) for hwnd, url in urls if (place_of(url) or Place("")).kind == "eventedit")

    try:
        return await _with_hands(work)
    except Exception as exc:  # noqa: BLE001 - a window that went away
        log.info("google calendar: the open pages could not be read (%s)", type(exc).__name__)
        return frozenset()


async def make(title: str, start: datetime, was: frozenset[tuple[int, str]] = frozenset(), invite: bool = False,
               approved: Any = (), shown_as: dict[str, str] | None = None) -> Made:
    """Read the page of the new event that was just opened, press its Save once, and look for the event on the calendar.
    ``invite``: it has guests, and the user said yes to the email they get; without it no email is ever sent.
    ``approved``: the addresses the user approved on the guest card. The form's guest list is read before Save, and Save
    is pressed only when it holds these and no other (``guests.form_guests``; state "guests" when it does not)."""

    def work(hands: Any, stop: threading.Event) -> Made:
        day, at = start.date(), f"{start:%H:%M}"
        page = Page(hands, 0, {"day": day.isoformat(), "title": title, "at": at, "guests": invite, "tell": invite,
                               "which": ""}, True, stop, seconds=LOAD_S)
        t0 = time.monotonic()
        right, seen = page.new_form(start, was)
        if right is not True:
            return Made("wrong" if right is False else "unread", seen)
        hands.front(page.hwnd)
        page.end = time.monotonic() + ACT_S
        t1 = time.monotonic()
        if approved:
            from . import guests

            strange = guests.form_guests(page, approved, shown_as)
            if strange:
                return Made("guests", strange)
        why = page.save_new()
        if why:
            return Made("unsaved", why, page.emailed, page.asked)
        page.end = time.monotonic() + LOOK_S
        t2 = time.monotonic()
        got = page.find(title, day, at, seconds=SAVED_S)
        first = got.entries[0] if got.entries else None
        log.info("google calendar: after Save: %s, asked %s %s%s", got.state, day, at,
                 f", shown {day} {first.at}" if first is not None else "")
        log.info("google calendar: new event: page read %.1f s, saved %.1f s, found %.1f s%s; %s", t1 - t0, t2 - t1,
                 time.monotonic() - t2, ", its day was opened" if page.opened else "", page.hands.told())
        if got.state == "found":
            twice = f", {len(got.entries)} times" if len(got.entries) > 1 else ""
            return Made("saved", f"{LABEL} shows {title[:60]!r} on {long_day(day)} at {at}{twice}", page.emailed, page.asked)
        if got.state == "other_time" and first is not None:
            return Made("other_time", f"{LABEL} shows it on {long_day(day)} at {first.at}, not {at}", page.emailed, page.asked)
        return Made("unconfirmed", got.why or f"all of {long_day(day)} was read and it is not there", page.emailed, page.asked)

    if not await asyncio.to_thread(_browser_windows) and any(
            str(getattr(w, "app", "")).lower() in browsers.WINDOW_APPS for w in browsers.WINDOWS()):
        return Made("unread", "the user's settings do not let Voxling look at the browser")
    try:
        return await _with_hands(work)
    except ch.Stuck as exc:
        return Made("unread", str(exc))


# --------------------------------------------------------------------------- for ``calendar_change``


async def _with_hands(work: Callable[[Any, threading.Event], Any]) -> Any:
    return await ch._in_window(work, HANDS)


def _may_open(key: str) -> bool:
    """Do the user's settings let Voxling open a page in that browser?"""
    from voxling.core import access

    a = access.current()
    return a is None or (a.shared is None and a.level(key) not in (access.BLOCK, access.HIDE))


async def plan(base: dict[str, Any], args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    """Find the event and open it once, for the question. Google Calendar is opened on that day when it is not open."""
    from . import web

    title, day, at = base["title"], date.fromisoformat(base["day"]), base["at"]
    base["tell"] = bool(base.get("tell")) or wants_told(re.sub(re.escape(title), " ", ctx.request, flags=re.I))

    def look(hands: Any, stop: threading.Event, browser: str = "") -> dict[str, Any] | None:
        page = Page(hands, 0, {**base, "at": at or "00:00"}, True, stop, seconds=LOOK_S)
        page.names = tuple(cc.same_names(title, ctx.request))
        if browser:
            page.opened = browser
            if not page.arrived(day):
                return ch._error(f"Nothing was changed: {SIGNED_OUT}. Tell the user it is open in {browser}.", cc.NOT_READ,
                                 app="google")
        elif not page.attach():
            return None
        return _planned(page, base, title, day, at, fresh=bool(browser))

    got = await _with_hands(look)
    if got is not None:
        return got
    if not _browser_windows() and any(str(getattr(w, "app", "")).lower() in browsers.WINDOW_APPS for w in browsers.WINDOWS()):
        return ch._error("Nothing was changed: the user's settings do not let Voxling look at the browser.", cc.NOT_ALLOWED,
                         app="google")
    address = day_address(day)
    try:
        choice = await asyncio.to_thread(web.pick_browser, args, ctx, address, ch.NAME)
        if choice.browser is not None and not _may_open(choice.browser.key):
            return ch._error("Nothing was changed: the user's settings do not let Voxling use that browser.", cc.NOT_ALLOWED,
                             app="google")
        await asyncio.to_thread(web._launch, address, marked(N_("the calendar")), choice)
    except web.AskBrowser as exc:
        return ch._error(exc.summary, exc.error, app="google", ask_browser=True, browsers=exc.options)
    except web.Refused as exc:
        return ch._error(f"{exc.message} Nothing was changed.", events.NOT_OPENED, app="google")
    label = choice.browser.label if choice.browser is not None else "the default browser"
    return await _with_hands(lambda hands, stop: look(hands, stop, label))


def _planned(page: Page, base: dict[str, Any], title: str, day: date, at: str, *, fresh: bool) -> dict[str, Any]:
    if page.behind:
        page.settled(title, day, at)
    got = page.find(title, day, at, fresh=fresh)
    log.info("google calendar: look: %s, %d fit (%s%s)", got.state, len(got.entries), page.unit() or "?",
             ", opened" if page.opened else "")
    seen = got.look()
    if got.title:
        title = base["title"] = page.title = got.title
    what = f'"{title}" on {long_day(day)}' + (f" at {at}" if at else "")
    first = f"Voxling opened {LABEL} in {page.opened} on that day. " if page.opened else ""
    if got.state == "absent":
        return ch._error(f"{first}Not there, so nothing was changed: {what} is not in {LABEL} (all of that day was read). "
                         "Tell the user.", ch.GONE, app="google", found=False)
    if got.state == "unknown":
        return ch._error(f"{first}Nothing was changed: {got.why}. {ch._by_screen(base, LABEL, asked=False)}", cc.NOT_READ,
                         app="google")
    starts = sorted({e.at for e in got.entries})
    if len(starts) > 1:
        return ch._choose(base, starts, day)
    if got.state == "other_time":
        return ch._other_time(base, starts[0], day)
    if len(got.entries) > 1:
        return ch._error(f"{first}Nothing was changed: {len(got.entries)} events called \"{title}\" start at {starts[0]} on "
                         f"{long_day(day)}, and Voxling can't tell them apart. Tell the user, and that they can delete or "
                         "change the one they mean themselves.", ch.NOT_CHANGED, app="google", found=True)
    entry = got.entries[0]
    out = {**base, "at": entry.at, "copies": 1, "hwnd": page.hwnd, "page_only": True, "title": title,
           "exe": str(getattr(page.window, "app", "") or ""), "minutes": entry.minutes, "opened": page.opened,
           "guests": False, "invited": False, "series": False}
    page.at, page.day, page.plan = entry.at, day, out
    try:
        facts = page.facts(page.open())
        out.update(guests=facts.guests, invited=facts.invited, series=facts.series)
    except ch.Stuck as exc:
        log.info("google calendar: the event did not open for a look")
        return ch._error(f"{first}Nothing was changed: {exc}. {ch._by_screen(out, LABEL, asked=False)}", cc.NOT_READ,
                         app="google")
    return out


def _page(hands: Any, plan_: dict[str, Any], stop: threading.Event) -> Page:
    page = Page(hands, plan_["hwnd"], plan_, True, stop, seconds=ACT_S)
    page.window = next((w for w in _browser_windows() if w.hwnd == plan_["hwnd"]), None)
    if page.window is None:
        raise ch.Stuck("the browser window is not open any more")
    hands.front(page.hwnd)
    return page


async def delete(plan_: dict[str, Any]) -> tuple[str, Any]:
    """(state, what the calendar shows afterwards) as ``calendar_change._delete`` reads it."""

    def work(hands: Any, stop: threading.Event) -> tuple[str, Any]:
        try:
            page = _page(hands, plan_, stop)
        except ch.Stuck as exc:
            return "stuck", str(exc)
        return ch._through(page, page.after)

    return await _with_hands(work)


async def look(plan_: dict[str, Any]) -> cc.Look:
    """Is the event of a plan there? The page as it is, then the day's own page. Nothing is changed."""

    def work(hands: Any, stop: threading.Event) -> cc.Look:
        try:
            page = _page(hands, plan_, stop)
            page.end = time.monotonic() + LOOK_S
            return page.find(page.title, page.day, page.at).look()
        except ch.Stuck as exc:
            return cc.Look("unknown", str(exc))

    return await _with_hands(work)


@dataclass
class Edited:
    """What came of a change on an event's own page. ``state``: saved | same (it was like that already) | open (filled, for
    the user to send) | series | stuck (``look``: why, and ``stands``: where the page was left)."""

    state: str
    look: Any = ""  # what the calendar shows afterwards (``cc.Look``); for "stuck": why
    done: dict[str, list[str]] = field(default_factory=dict)  # added, there (a guest already), removed, absent
    emailed: bool = False  # Google's question about an email was answered with Send
    asked: bool = False  # Google asked it
    stands: str = ""
    card: list[str] | None = None  # what the event's card says afterwards; None: it was not read
    own: str = ""  # the address of the account the page is signed in to, where the page names it (``guests.account_of``)
    shown: dict[str, str] = field(default_factory=dict)  # address -> the name of the entry that was picked for that guest
    final: bool = False  # stuck, and no job goes on from the page (``Page.final``)
    names: list[str] = field(default_factory=list)  # the card's buttons and links: a place can be one of them

    def on_card(self, address: str) -> bool | None:
        """Does the card name that guest, by the address or by the name the page listed them under? None: not read."""
        if self.card is None:
            return None
        return any(names_guest(line, address, self.shown.get(address.casefold(), "")) for line in self.card)

    def says(self, text: str) -> bool | None:
        """Does the card show that text (its place, the start of its description)? None: not read."""
        if self.card is None:
            return None
        first = next((line for line in text.splitlines() if line.strip()), "")  # a card shows each line by itself
        want = normalize(" ".join(first.split())[:80])
        return any(want in normalize(line) for line in [*self.card, *self.names]) if want else None


async def edit(plan_: dict[str, Any], start: datetime, title: str) -> Edited:
    """Change the event on its own page as the plan says (name, start, place, description, guests), then look at the
    calendar and at the event's card."""

    def work(hands: Any, stop: threading.Event) -> Edited:
        t0 = time.monotonic()
        try:
            page = _page(hands, plan_, stop)
        except ch.Stuck as exc:
            return Edited("stuck", str(exc), stands="the calendar was not touched")
        if plan_.get("add"):
            page.send = bool(plan_.get("email"))  # an invitation goes only after the user's yes, and never when they said no email
        why = ""
        try:
            try:
                state = page.change(start, title)
            except ch.Stuck as exc:
                if page.sent:
                    page.read()
                if not page.sent or not page.back_there():
                    raise
                state, why = "saved", str(exc)  # the page closed after Save: the calendar says what is so
            out = Edited(state, "", page.done, page.emailed, page.asked, page.stands, shown=dict(page.shown))
            t1 = time.monotonic()
            if state in ("saved", "same"):
                out.look = _after(page, start, title, why)
                if isinstance(out.look, str):
                    out.state = "stuck"
                elif out.look.state == "found" and _more(plan_):
                    card = _card_of(page, start, title)
                    if card is not None:
                        out.card = page.texts(card)
                        out.names = [" ".join(i.name.split()) for i in card if 0 < len(i.name.strip()) <= 300][:80]
                        from . import guests

                        out.own = guests.account_of(page.read())  # whose calendar this is: their address there is no guest
            log.info("google calendar: change: %s in %.1f s (page open %.1f, filled %.1f, saved %.1f, looked %.1f); guests +%d -%d, "
                     "email %s; %s", out.state, time.monotonic() - t0, page.times.get("page", t0) - t0,
                     page.times.get("filled", t1) - page.times.get("page", t0), t1 - page.times.get("filled", t1),
                     time.monotonic() - t1, len(page.done["added"]), len(page.done["removed"]),
                     "sent" if page.emailed else "not sent" if page.asked else "not asked", page.hands.told())
            return out
        except ch.Stuck as exc:
            from . import guests

            # What was typed in the guests field and never became a guest is taken out: no half-added guest stays.
            taken = guests.leave_nothing_typed(page)
            log.info("google calendar: change: stuck after %.1f s, the page %s; %s", time.monotonic() - t0,
                     "was left open" if "page is open" in page.stands else "was not changed", page.hands.told())
            return Edited("stuck", str(exc) + taken, page.done, page.emailed, page.asked, page.stands, final=page.final)

    return await _with_hands(work)


def _more(plan_: dict[str, Any]) -> bool:
    """Does the plan change more than the event's name and start?"""
    return bool(plan_.get("add") or plan_.get("remove") or plan_.get("new_place") is not None or plan_.get("new_details") is not None)


def _after(page: Page, start: datetime, title: str, why: str) -> Any:
    """What the calendar shows after Save (``cc.Look``), or why the change did not take."""
    page.end = time.monotonic() + LOOK_S
    got = page.find(title, start.date(), f"{start:%H:%M}", seconds=SAVED_S)
    old = [e for e in page.entries(page.title, page.day) if e.at == page.at]
    if got.state == "found" and old and (title, start.date(), f"{start:%H:%M}") != (page.title, page.day, page.at):
        old = page.until(lambda _items: not [e for e in page.entries(page.title, page.day) if e.at == page.at], SETTLE_S)
        if not old:
            return cc.Look("unknown", "the calendar shows it at the new time and at the old one too")
    if (why or page.doubt) and got.state in ("absent", "other_time"):
        page.end = time.monotonic() + LOOK_S
        if page.find(page.title, page.day, page.at).state == "found":
            return why or ch.AS_IT_WAS
    return got.look()


def _card_of(page: Page, start: datetime, title: str) -> list[Any] | None:
    """The saved event's card, opened once more to read what it says now."""
    page.title, page.day, page.at = title, start.date(), f"{start:%H:%M}"
    page.plan = {**page.plan, "title": title, "day": start.date().isoformat(), "at": page.at, "card": None}
    page.end = time.monotonic() + OPEN_S + SETTLE_S
    try:
        return page.open()
    except ch.Stuck:
        log.info("google calendar: the saved event's card did not open for the look")
        return None


async def change(plan_: dict[str, Any], start: datetime, title: str) -> tuple[str, Any]:
    """(state, what the calendar shows afterwards) as ``calendar_change._change`` reads it."""
    out = await edit(plan_, start, title)
    return out.state, out.look


async def show(plan_: dict[str, Any]) -> tuple[str, list[str]]:
    """Open the event's card on the calendar: ("shown", what it says) or ("stuck", [why]). Nothing is changed."""

    def work(hands: Any, stop: threading.Event) -> tuple[str, list[str]]:
        t0 = time.monotonic()
        try:
            page = _page(hands, plan_, stop)
            lines = page.texts(page.open())
        except ch.Stuck as exc:
            return "stuck", [str(exc)]
        log.info("google calendar: the event's card is open, %d lines, %.1f s", len(lines), time.monotonic() - t0)
        return "shown", lines

    return await _with_hands(work)
