"""Delete, move or rename an event that is on the calendar (``office.calendar_event`` with action "delete" or "change").

On 22 Dec 2026 "delete the dummy event today at 10 pm" went to the screen worker: it clicked the event in Teams a
second time, which renames it, right-clicked inside the text box that opened, asked several times, and did not finish.
Here the event is found first, the user is asked once, and the calendar is looked at again afterwards.

1. **Look** (``prepare``, before any question): the event is found by its name, day and time the way ``calendar_check``
   does, and opened once with UI Automation (its card), which tells whether other people are in it and whether it
   repeats. Several that fit, a repeating event, or one at another time: the user is asked which, and their answer to
   that question, heard by Voxling itself, is their yes (``_answer``). An event that is not there is never asked about.
2. **Ask**: one question that names what goes ('Delete "dummy event", today at 22:00'), and says when other people
   would be told.
3. **Do**: press the event's own Delete (from its card, its "More options" menu or its page), choose this one or the
   series when the app asks, press Delete in the app's own dialog. A control that would tell other people is only
   pressed when the question said so; else the dialog is left and the user is asked again.
4. **Look again** (``calendar_check.look``): deleted is said only when the event is gone from its day. What a press
   reported decides nothing: an app can raise an error for a press that worked (Teams, 23 Dec 2026: the event was gone,
   and the user heard that it could not be deleted). From the first press that can delete, only the calendar says what
   came of it (``_through``). Delete is pressed a second time only after the event was read there with no question open.

Google Calendar has the same rules and questions on a page of its own kind (``google_calendar``); an email to the other
people goes out only when the user asked for it.

Classic Outlook goes through its object model: a deleted event or series is in Deleted Items; one of a series is an
exception of it. A cancellation is sent only after the yes to the question that said so.

Moving and renaming use the event's own form: the fields are read back before Save is pressed, and the calendar is
looked at afterwards. With other people in the event the form stays open for the user to press Send.

Never the pointer, never a key. When a control is not there, nothing is guessed: the result hands the job to the
screen worker, with the yes the user already gave (``core.consent``), whether Delete had been pressed, and a look of
this module's own for a screen job that finds no such event.

The log gets structure only: never a title or a name from the calendar.
"""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable

from voxling.core import consent
from voxling.core.text import N_, fmt, join, marked

from . import calendar_check as cc
from . import events, spoken_address
from .base import SAFE, Risk, SkillContext, SkillResult
from .event_words import asks_new, is_answer, says_guests, says_no_email
from .when import MONTHS_EN, WEEKDAYS_EN, WhenError, long_day, normalize, parse_when, shown

log = logging.getLogger("voxling.skills.calendar_change")

NAME = events.NAME
PLAN = "_plan"  # in prepared arguments: what ``prepare`` found (plain values)
ASKED = (NAME, "asked")  # in SkillContext.opened_tabs: the question the user was asked, until they answer it
PRESSED = (NAME, "pressed")  # there too: the event Delete was pressed for without seeing it gone, for the next call
SERVED = (NAME, "served")  # and the user's newest line when a call last ran: what they said later is new
HELD = (NAME, "held")  # and the one for which a deletion was held up, since a new event was asked for before it
SPELLED = (NAME, "spelled")  # and the request in which the user was asked to spell an address, and when: asked once, not twice
SPELLED_S = 180.0  # ... for so long: an address that can't be read later on is asked for again
ACT_S = 12.0  # opening the event, pressing Delete and the app's own questions, at most
OPEN_S = 2.5  # the event's card or page opening
GONE_S = 5.0  # the event leaving the page, or the app's next question, after a press
GAP_S = 0.15  # between two reads while something opens
DOUBT_S = 1.5  # an answer whose press raised: its question gets this long to close before it counts as unanswered
CARD_S = 0.6  # an event's card that has just opened: read until two readings show the same, for so long at most
CARD_DRIFT = 12  # pixels a card's control may be from where it was read, against its event, and still be that control
FORM_S = 6.0
EDIT_S = 1.0  # an event's page that shows no field for its name after so long is one to read: its own Edit is pressed
WHEN_S, DAY_S = 3.0, 1.0  # a form whose name shows: so long for its start time to show too, and for its day after that
FILL_S = 1.5  # a field showing the text that was put in it

GONE = N_("Voxling did not find that event on the calendar.")
NO_NEW_TIME = N_("Voxling could not tell the new day and time from those words. Nothing was changed.")
NOT_DELETED = N_("Voxling could not delete that event.")
NOT_CHANGED = N_("Voxling could not change that event.")
NOT_SHOWN = N_("Voxling could not open that event.")
NOT_SEEN = N_("Voxling pressed Delete, but could not see whether that event is gone.")
OFF_CALENDAR = N_("It comes off your calendar.")  # tr: under the question "Delete "Lunch"?": what happens to an event
IN_DELETED_ITEMS = N_("Outlook keeps it in Deleted Items.")
ONLY_THIS = N_("Only this one goes; the others stay.")  # tr: about one event of a repeating series
WHOLE_SERIES = N_("It repeats: every one of them goes.")  # tr: about a repeating event that is deleted whole
GUESTS_TOLD = N_("Other people are in it: they are told that it is cancelled.")  # tr: about a meeting that is deleted
MAYBE_TOLD = N_("Someone else made this meeting: they may be told that you took it off your calendar.")
NO_EMAIL = N_("Other people are in it: it leaves their calendars too, and no email is sent.")  # tr: about a meeting that is deleted
STAYS_THEIRS = N_("Someone else made this meeting: it only comes off your calendar.")
NO_INVITE = N_("No invitation is emailed. The event may still show on their calendar.")  # tr: under the question "Add sam@example.com to "Lunch"?", when the user said that no email is to go
ALSO_TOLD = N_("The guests it already has may get an email about the change too.")  # tr: under the same question, about an event that has guests already

# --------------------------------------------------------------------------- the calendar's words


def _words(*texts: str) -> frozenset[str]:
    return frozenset(normalize(w) for t in texts for w in t.split("|"))


_DELETE = _words(
    "delete|delete event|delete meeting|delete appointment|remove|remove event|remove from calendar",
    "حذف|حذف الحدث|حذف الاجتماع|إزالة|إزالة من التقويم", "eliminar|eliminar evento|eliminar reunión|borrar|quitar del calendario",
    "supprimer|supprimer l'événement|supprimer la réunion|retirer du calendrier",
    "verwijderen|gebeurtenis verwijderen|vergadering verwijderen|uit agenda verwijderen")
# "Remove" alone can be the Remove of something on the event's page (an attachment): one that says Delete comes first.
_REMOVE = _words("remove", "إزالة", "quitar", "retirer")
# These tell the people in the event.
_CANCEL = _words(
    "cancel event|cancel meeting|cancel the meeting|cancel the event|send cancellation|cancel and send|delete and send",
    "إلغاء الحدث|إلغاء الاجتماع|إرسال الإلغاء", "cancelar evento|cancelar reunión|cancelar la reunión|enviar cancelación",
    "annuler l'événement|annuler la réunion|envoyer l'annulation",
    "gebeurtenis annuleren|vergadering annuleren|annulering verzenden")
# On an event's card this is the same; in a dialog it only closes the dialog.
_CANCEL_SHORT = _words("cancel|إلغاء|cancelar|annuler|annuleren")
_MORE = _words("more options|more actions|more|more event options|...|…", "خيارات أخرى|المزيد من الخيارات|مزيد من الخيارات|المزيد",
               "más opciones|más acciones|más", "plus d'options|autres options|plus d'actions|plus",
               "meer opties|meer acties|meer")
_EDIT = _words("edit|edit event|edit meeting", "تحرير|تعديل|تحرير الحدث", "editar|editar evento", "modifier|modifier l'événement",
               "bewerken|gebeurtenis bewerken")
_OPEN = _words("open|open event|view event|view details|expand|view meeting", "فتح|فتح الحدث|عرض الحدث|عرض التفاصيل",
               "abrir|abrir evento|ver evento|ver detalles", "ouvrir|ouvrir l'événement|afficher l'événement|voir les détails",
               "openen|gebeurtenis openen|gebeurtenis weergeven|details weergeven")
_THIS = _words("this event|only this event|this occurrence|just this one|this one|delete this event|delete occurrence|"
               "edit this event|the occurrence|one event|cancel occurrence|cancel this event",
               "هذا الحدث|هذا الحدث فقط|هذا التكرار|حدث واحد", "este evento|solo este evento|esta repetición|un evento",
               "cet événement|uniquement cet événement|cette occurrence|un événement",
               "deze gebeurtenis|alleen deze gebeurtenis|dit exemplaar|één gebeurtenis")
_ALL = _words("all events|all events in the series|the series|series|entire series|the entire series|the whole series|"
              "delete series|edit series|delete the series|cancel series|cancel the series|delete all|"
              "delete all events|delete all events in the series|all occurrences|delete all occurrences",
              "كل الأحداث|جميع الأحداث|السلسلة|كل السلسلة|السلسلة بأكملها|جميع الأحداث في السلسلة",
              "todos los eventos|todos los eventos de la serie|la serie|serie|toda la serie",
              "tous les événements|tous les événements de la série|la série|série|toute la série",
              "alle gebeurtenissen|alle gebeurtenissen in de reeks|de reeks|reeks|de hele reeks")
_AGREE = _words("yes|ok|delete|remove|confirm|continue", "نعم|موافق|حذف|إزالة|تأكيد|متابعة", "sí|aceptar|eliminar|borrar|confirmar|continuar",
                "oui|ok|supprimer|confirmer|continuer", "ja|ok|verwijderen|bevestigen|doorgaan") | _DELETE
_CARD_CONTROLS = _DELETE | _CANCEL | _CANCEL_SHORT | _MORE | _EDIT | _OPEN  # what Voxling may press on an event's card
_KEEP = _words("no|cancel|don't delete|do not delete|keep|keep event|keep meeting|don't cancel|go back|close|dismiss",
               "لا|إلغاء|عدم الحذف|إغلاق|الاحتفاظ بالاجتماع|رجوع", "no|cancelar|no eliminar|cerrar|conservar",
               "non|annuler|ne pas supprimer|fermer|conserver", "nee|annuleren|niet verwijderen|sluiten|behouden")

# What shuts an event's own page with nothing changed on it, the surest first.
_SHUT = (_words("close|back|go back", "إغلاق|رجوع", "cerrar|atrás|volver", "fermer|retour", "sluiten|terug"),
         _words("cancel|discard|discard changes", "إلغاء|تجاهل", "cancelar|descartar|descartar cambios", "annuler|ignorer",
                "annuleren|negeren|wijzigingen negeren"))
# A "no" that may be the app's "delete it and tell nobody": only the calendar says what came of it.
_NO = _words("no|don't send|do not send|don’t send", "لا|عدم الإرسال|لا ترسل", "no|no enviar", "non|ne pas envoyer",
             "nee|niet verzenden")
_DONT_SEND = _words("don't send|do not send|don’t send", "عدم الإرسال|لا ترسل", "no enviar", "ne pas envoyer", "niet verzenden")
_BARE = _words("yes|ok|confirm|continue", "نعم|موافق|تأكيد|متابعة", "sí|aceptar|confirmar|continuar", "oui|ok|confirmer|continuer",
               "ja|ok|bevestigen|doorgaan")  # an answer that says nothing of what it does


def _phrases(*texts: str) -> re.Pattern[str]:
    """Whole words and phrases, as ``normalize`` writes them; one that ends in "*" is the start of a word."""
    parts = []
    for word in sorted({normalize(w) for t in texts for w in t.split("|")}, key=len, reverse=True):
        stem = word.endswith("*")
        parts.append(re.escape(word.rstrip("*")) + (r"\w*" if stem else ""))
    return re.compile(r"(?<!\w)(?:" + "|".join(parts) + r")(?!\w)")


# A question that says other people hear of it: whoever answers yes tells them.
_TOLD = _phrases(
    "notif*|let people know|let them know|let everyone know|let attendees know|let the attendees know|cancellation*|people|"
    "everyone|everybody|the others|others|will be sent|be informed|inform*|email*|e-mail*|an update|invitation*|invite*",
    "notific*|avis*|cancelación|cancelaciones|personas|a todos|todo el mundo|los demás|se enviará|se enviarán|correo*|invitación|invitados",
    "averti*|préven*|informé*|annulation*|personnes|tout le monde|les autres|sera envoyé|sera envoyée|seront envoyés|"
    "e-mail*|courriel*|invitation*",
    "op de hoogte|bericht*|annulering*|personen|mensen|iedereen|de anderen|anderen|wordt verzonden|worden verzonden|"
    "uitnodiging*|e-mail*",
    "إعلام|إشعار|إخطار|إبلاغ|الإلغاء|الأشخاص|الجميع|الآخرين|سيتم إرسال|بريد|دعوة")
# ... that every event of a series goes.
_EVERY = _phrases(
    "all events|all the events|all occurrences|all * occurrences|every event|every occurrence|entire series|whole series|"
    "all of them|all meetings|delete series|delete the series|delete all",
    "todos los eventos|todas las repeticiones|toda la serie|la serie completa",
    "tous les événements|toutes les occurrences|toute la série|la série entière",
    "alle gebeurtenissen|alle exemplaren|de hele reeks|hele reeks",
    "كل الأحداث|جميع الأحداث|السلسلة بأكملها|كل السلسلة|جميع التكرارات")
_EVERY_N = re.compile(r"(?<!\w)all \d+ (?:occurrences|events|meetings)(?!\w)")
# ... that it is about deleting.
_DELETING = _phrases(
    "delet*|remov*|cancel*", "حذف*|إزالة*|إلغاء*|يحذف*|تحذف*", "elimin*|borr*|quitar*|cancel*", "supprim*|retir*|annul*",
    "verwijder*|annuler*")
_QUOTED = re.compile(r"[\"“”„«‘’']\s*([^\"“”„«»‘’']{2,80}?)\s*[\"“”»‘’']")
# What an event's own page shows of the other people in it. Its "Add required attendees" field is there for every
# event, with nobody in it.
_ANSWERS = _phrases("accepted|declined|tentative|no response|didn't respond|not responded|required attendee|optional attendee",
                    "aceptado|rechazado|provisional|sin respuesta", "accepté|refusé|provisoire|pas de réponse",
                    "geaccepteerd|geweigerd|voorlopig|geen reactie", "مقبول|مرفوض|لم يرد")
_HOW_MANY = re.compile(r"(?<!\w)\d+\s+(?:attendees?|participants?|guests?|people|invitees?|asistentes|invitados|personas|"
                       r"invites|personnes|deelnemers|genodigden|personen)(?!\w)")
_REMOVE_ONE = re.compile(r"^(?:remove|quitar|eliminar|supprimer|retirer|verwijderen|verwijder|ازاله|حذف)\s+\S")


def _tells_people(text: str) -> bool:
    """The text says that other people hear of it (or names them): a notification, a cancellation, an email."""
    text = normalize(text)
    return bool(_TOLD.search(text) or _GUESTS.search(text))


def _all_of_them(text: str) -> bool:
    """The text speaks of every event of a series, not of one."""
    text = normalize(text)
    return bool(_EVERY.search(text) or _EVERY_N.search(text))


def _speaks_of_deleting(text: str) -> bool:
    return bool(_DELETING.search(normalize(text)))


def _page_guests(new: list[Any], fields: list[Any], title: str) -> str:
    """What on an event's own page says that other people are in it: "" when nothing does, else which kind of sign (for
    the log): a field for attendees that holds something, a person who can be removed, a guest's answer, a count."""
    for field_ in fields:
        if field_.role in ("field", "combobox") and _GUESTS.search(normalize(field_.name)) and str(field_.value or "").strip():
            return "a filled field"
    own = normalize(title)
    for item in new:
        text = normalize(item.name).replace(own, " ")
        flat = _flat(item.name)
        if item.role in ("button", "link", "menuitem") and _REMOVE_ONE.match(flat) and flat not in _DELETE | _CANCEL:
            return "someone who can be removed"
        if item.role not in ("field", "combobox") and (_ANSWERS.search(text) or _HOW_MANY.search(text)):
            return "an answer or a count"
    return ""


_GUESTS = re.compile(
    r"\b(?:attendees?|participants?|invitees?|guests?|invited|accepted|declined|no response|didn'?t respond|"
    r"rsvp|asistentes?|invitados?|participantes?|invites?|deelnemers?|genodigden|uitgenodigd)\b|"
    r"الحضور|المدعو|المشارك|مدعو")
_INVITED = re.compile(
    r"^(?:accept|decline|rsvp|respond|propose new time|قبول|رفض|aceptar|rechazar|accepter|refuser|accepteren|weigeren)$")
_SERIES = re.compile(
    r"\b(?:recurring|recurrence|repeats?|repeating|occurs every|series|every (?:day|week|weekday|month|year)|"
    r"periodic[oa]?|se repite|repeticion|recurrente?s?|serie|terugkerende?|herhaalt|reeks)\b|"
    r"متكرر|يتكرر|سلسله")


def _flat(name: str) -> str:
    """A control's caption without its shortcut: "Delete (Del)", "Edit Ctrl+E"."""
    text = re.sub(r"\s*\((?:[^()]{1,16})\)$", "", normalize(name))
    return re.sub(r"\s+(?:ctrl|alt|shift)\+\S+$", "", text).strip(" .:") or text


def _named(items: list[Any], names: frozenset[str]) -> list[Any]:
    return [i for i in items if i.enabled and i.role in ("button", "menuitem", "link", "radio", "row", "tab", "text")
            and _flat(i.name) in names]


def _pick(items: list[Any], names: frozenset[str]) -> Any:
    """The control with one of these whole names; a real button before the text inside it."""
    found = sorted(_named(items, names), key=lambda i: (i.role == "text", i.role == "row", _flat(i.name) in _REMOVE))
    return found[0] if found else None


def _beside(keep: Any, item: Any) -> float | None:
    """How far ``item`` stands from a question's own "keep" button when it is beside it: in its row, or right above or
    below it where a narrow question stacks its buttons. None when it is somewhere else on the page (a toolbar's
    Delete behind the question)."""
    kx, ky, kw, kh = keep.screen_rect
    x, y, w, h = item.screen_rect
    if min(kw, kh, w, h) <= 0:
        return None
    if ky <= y + h / 2 <= ky + kh:  # one row
        gap = max(x - (kx + kw), kx - (x + w), 0)
        return float(gap) if gap <= 3 * (kw + w) else None
    if kx <= x + w / 2 <= kx + kw:  # one above the other
        gap = max(y - (ky + kh), ky - (y + h), 0)
        return float(gap) if gap <= 2 * kh else None
    return None


# --------------------------------------------------------------------------- acting on the window


class Hands(cc.WindowReader):
    """The window through UI Automation: read and press as ``calendar_check`` does, and fill a form's fields."""

    def fields(self, hwnd: int) -> list[Any]:
        return list(self.uia.snapshot(None, hwnd, limit=400).elements)

    def fill(self, item: Any, text: str) -> None:
        """Put ``text`` in a field and stay in it. Whether it took it is read afterwards: a web page shows the new text
        a moment later, and ``act`` then says that the field ignored it."""
        self.uia.act(item, "set_value", text)
        self.uia.act(item, "focus")

    def leave(self, item: Any) -> None:
        self.uia.act(item, "focus")


HANDS: Callable[[], Any] = Hands


class Stuck(Exception):
    """The event could not be opened, deleted or changed this way: why, for the model."""


@dataclass
class Facts:
    guests: bool = False
    invited: bool = False
    series: bool = False


@dataclass
class _Window:
    """One event in one window."""

    hands: Any
    hwnd: int
    plan: dict[str, Any]
    page_only: bool = False
    stop: threading.Event | None = None
    seconds: float = 0.0  # 0 = ACT_S
    page: Any = None
    end: float = field(init=False)
    before: set[tuple] = field(default_factory=set)  # what was on the page when Delete was pressed
    pressed: set[tuple] = field(default_factory=set)  # the app's own questions that were answered
    left: bool = False  # the page showed the event's day without it, twice in a row and with no question open
    sent: bool = False  # a press that can delete or save went to the app: from here on only the calendar says what is so
    doubt: bool = False  # one of those raised an error: it may have worked or not
    unsure: set[tuple] = field(default_factory=set)  # answers that raised, and were still asked for a moment later
    answer_at: float = 0.0  # when the app's own question was answered: no second one is, for one deletion
    page_before: set | None = None  # the window before the event's own page was opened; None when it was not
    form_before: set | None = None  # the window before the event's form was opened for a change; None when it was not
    edit_on_page: bool = False  # an event's page that opens without its form: its own Edit is pressed, once (``teams_guests``)
    behind: tuple[Any, Any] = (None, None)  # the form's title and its button for the times, as read before the box over them opened
    month_shut: str = ""  # what shut the small month over that box: "escape", "field" or "button"; "stays" when nothing did
    over_form: bool = False  # the button opened a box over the form, which has to be shut before the form can be judged
    times: list[Any] = field(default_factory=list)  # the entries of the list of times that was opened last
    chose: bool = False  # the app asked "this event or all of them", and that was answered as the user said
    page_guests: str = ""  # what on the event's own page says that other people are in it (a kind), "" when nothing
    answers: int = 0  # how many answers were pressed
    began: float = 0.0  # when ``delete`` began, and when Delete was pressed: for the log's timings
    deleted_at: float = 0.0
    was: cc.Spot | None = None  # the event at its place and the calendar around it, before Delete was pressed
    card_seen: tuple[int, int] = (0, 0)  # of the card as it was read before: how much of it the last reading had

    def __post_init__(self) -> None:
        self.end = time.monotonic() + (self.seconds or ACT_S)
        self.day = date.fromisoformat(self.plan["day"])
        self.title, self.at = self.plan["title"], self.plan["at"]

    # -- reading

    def read(self) -> list[Any]:
        if self.stop is not None and self.stop.is_set():
            raise Stuck("it was stopped")
        page = self.hands.page(self.hwnd, self.page_only)
        if not page.error and page.items:
            self.page = page
        return list(self.page.items) if self.page is not None else []

    def entry(self) -> Any:
        """The event's own entry on the page as last read, or None."""
        if self.page is None:
            return None
        view = cc.view_of(self.page, events.NOW().date())
        found = cc.find_entry(self.page, view, self.title, self.day, self.at) if view is not None else None
        return found.item if found is not None and found.kind == "found" else None

    def until(self, ready: Callable[[list[Any]], Any], seconds: float) -> Any:
        end = min(self.end, time.monotonic() + seconds)
        while True:
            got = ready(self.read())
            if got or time.monotonic() >= end:
                return got
            time.sleep(GAP_S)

    @staticmethod
    def keys(items: list[Any]) -> set[tuple]:
        return {(i.role, i.name, i.screen_rect[0] // 8, i.screen_rect[1] // 8) for i in items}

    def new(self, items: list[Any], before: set[tuple]) -> list[Any]:
        return [i for i in items if (i.role, i.name, i.screen_rect[0] // 8, i.screen_rect[1] // 8) not in before]

    def press(self, item: Any, what: str) -> bool:
        """True when it was pressed, False when the app raised an error for it: it may have worked, and what is on the page
        next tells. Raises ``Stuck`` when it was refused before anything happened."""
        got = self.hands.press(item)
        if got is False:
            raise Stuck(f"{what} could not be pressed")
        if got is None:
            log.info("%s: the app gave an error for the press on %s; looking whether it worked", NAME, what)
        return got is not None

    def open_up(self, item: Any, what: str) -> None:
        """``press`` for a control that opens or shuts something: by its own ExpandCollapse where it lists that and no
        Invoke. In a Chromium page the default action of such a button says "done", and the page hears nothing."""
        acts = set(self.hands.patterns(item)) if hasattr(self.hands, "patterns") else set()
        if "ExpandCollapse" not in acts or "Invoke" in acts:
            self.press(item, what)
        elif self.hands.expand(item) is False:
            raise Stuck(f"{what} could not be opened")

    def commit(self, item: Any, what: str) -> bool:
        """``press`` for what deletes or saves."""
        sure = self.press(item, what)
        self.sent, self.doubt = True, self.doubt or not sure
        return sure

    def taken(self, item: Any, sure: bool, before: set[tuple], *, once: bool = False) -> bool:
        """Was this answer to the app's own question taken? One that raised and is still there a moment later was not: it is
        given once more. Never one that tells other people (``once``)."""
        key = (item.role, item.name)
        if sure or once or key in self.unsure:
            return True
        self.unsure.add(key)
        return bool(self.until(lambda now: key not in {(i.role, i.name) for i in self.new(now, before)}, DOUBT_S))

    def away(self) -> bool:
        """The page as last read shows a calendar without the event."""
        return self.page is not None and cc.view_of(self.page, events.NOW().date()) is not None and self.entry() is None

    # -- the event's card

    def open(self) -> list[Any]:
        """Open the event once and return what its card shows (nothing is changed). A card that is open already is
        used as it is: pressing an event a second time opens its name for editing in Teams."""
        for last in (False, True):
            items = self.read()
            entry = self.entry()
            if entry is None:
                raise Stuck("the event could not be read on the calendar any more")
            still = self._still_open(items, entry)
            if still:
                return still
            if self.card_seen[1] and not last:  # counts only: how much of the card that was read is there now
                log.info("%s: the event's card is not open as it was read (%d of %d of it): the event is pressed for it",
                         NAME, *self.card_seen)
            before = self.keys(items)
            self.press(entry, "the event")
            fresh = self.until(lambda now, b=before, e=entry: self._opened(now, b, e), OPEN_S)
            if fresh and not self._renaming(fresh, entry):
                fresh = self._settled(fresh, before)
                if not any(cc.title_in(i.name, self.title) for i in fresh):
                    raise Stuck("what opened does not name the event")
                clocks = {c for i in fresh for c in cc.clocks_of(normalize(i.name).replace(normalize(self.title), " "))}
                if clocks and self.at not in clocks:
                    raise Stuck("what opened is an event at another time")
                # Against the event as it reads now, with its card open: one that is selected can sit a little
                # differently from the one that was pressed.
                ex, ey = (self.entry() or entry).screen_rect[:2]
                self.plan["card"] = [[i.role, i.name, i.screen_rect[0] - ex, i.screen_rect[1] - ey] for i in fresh[:80]]
                return fresh
            # It was selected already, so this press opened its name for editing (or nothing Voxling knows). The focus
            # goes elsewhere: nothing was typed, so the name stays as it is. Then once more, now that it is not selected.
            away = cc.calendar_button(self.page) or next((i for i in self.page.items if i.role == "button"), None)
            if away is not None:
                self.hands.leave(away)
            if last or not self.until(lambda now, e=entry: not self._renaming(now, e), OPEN_S / 2):
                raise Stuck("pressing the event did not open it; Voxling left it as it was" if not fresh else
                            "pressing the event opens its name for editing, so Voxling left it as it was")
        return []

    def _opened(self, now: list[Any], before: set[tuple], entry: Any) -> list[Any]:
        fresh = self.new(now, before)
        known = self._renaming(fresh, entry) or self._controls(fresh) or _pick(fresh, _MORE | _EDIT | _OPEN)
        return fresh if known else []

    @staticmethod
    def _renaming(items: list[Any], entry: Any) -> bool:
        return any(i.role in ("field", "combobox") and _within(i.screen_rect, entry.screen_rect) for i in items)

    def _settled(self, fresh: list[Any], before: set[tuple]) -> list[Any]:
        """What opened, once two readings in a row show the same (``CARD_S`` at most). A card is drawn in parts: on
        24 Dec 2026 the real Teams' card, read the moment it showed, was not found again a second later; the event was
        pressed a second time for it, which closed the card, and 2.5 s went by before the third press opened it."""
        end = min(self.end, time.monotonic() + CARD_S)
        seen = self.keys(fresh)
        while time.monotonic() < end:
            time.sleep(GAP_S)
            now = self.new(self.read(), before)
            if not now:
                break  # it went away again: what was read of it is judged as it is
            keys = self.keys(now)
            if keys == seen:
                return now
            fresh, seen = now, keys
        return fresh

    def _still_open(self, items: list[Any], entry: Any) -> list[Any]:
        """The event's card as this job saw it a moment ago, when it is still there: every control of it that Voxling
        may press (Delete, Edit, More, Open) and four in five of the rest, each the same kind of thing with the same
        name within ``CARD_DRIFT`` pixels of where it was, against the event. All of it at the very pixel was too much
        to ask: a page moves its things a pixel or two when an event is selected, and an open card was not known
        again."""
        card = [tuple(c) for c in self.plan.get("card") or ()]
        self.card_seen = (0, len(card))
        if not card:
            return []
        ex, ey = entry.screen_rect[:2]
        left, found = list(items), []
        for role, name, dx, dy in card:
            hit = next((i for i in left if i.role == role and i.name == name
                        and abs(i.screen_rect[0] - ex - dx) <= CARD_DRIFT and abs(i.screen_rect[1] - ey - dy) <= CARD_DRIFT), None)
            if hit is None:
                if role in ("button", "menuitem", "link") and _flat(name) in _CARD_CONTROLS:
                    return []
                continue
            left.remove(hit)
            found.append(hit)
        self.card_seen = (len(found), len(card))
        return found if len(found) * 5 >= len(card) * 4 else []

    def _controls(self, items: list[Any]) -> Any:
        """The control that takes the event off the calendar, among what opened with it."""
        found = _pick(items, _DELETE | _CANCEL)
        if found is None and _pick(items, _EDIT | _MORE | _OPEN) is not None and not _invitation(items):
            found = _pick(items, _CANCEL_SHORT)  # on the card of the user's own meeting "Cancel" cancels the meeting
        return found

    def facts(self, card: list[Any]) -> Facts:
        out = Facts()
        entry = self.entry()
        texts = [normalize(i.name).replace(normalize(self.title), " ") for i in card + ([entry] if entry is not None else [])]
        out.invited = _invitation(card)
        out.guests = out.invited or any(_GUESTS.search(t) for t in texts) or (
            _tells(self._controls(card)) and _pick(card, _DELETE) is None)
        out.series = any(_SERIES.search(t) for t in texts)
        return out

    # -- delete

    def delete(self) -> str:
        """"" once Delete was pressed and the event left the page, "told" / "series" when the app said something the
        user was not asked about (nothing is deleted then); raises ``Stuck``."""
        self.began = time.monotonic()
        self.was = self.spot()
        card = self.open()
        log.info("%s: delete: the event's card was read %.1f s after the start (%d thing(s))", NAME,
                 time.monotonic() - self.began, len(card))
        found = self.facts(card)
        if found.guests and not self.plan.get("guests"):
            return "told"
        if found.series and not self.plan.get("which"):
            return "series"
        button = self._controls(card) or self._from_menu(card) or self._from_page(card)
        if button is None:
            raise Stuck("the event shows no Delete that Voxling can press")
        if (_tells(button) or self.page_guests) and not self.plan.get("guests"):
            self._shut_page(button)  # nothing was pressed on it; left open, it would be in the way of the user's yes
            return "told"
        items = self.read()
        before = self.keys(items)
        self.commit(button, "Delete")
        self.deleted_at = time.monotonic()
        log.info("%s: delete: Delete (a %s) was pressed %.1f s after the start", NAME, button.role,
                 self.deleted_at - self.began)
        return self._answer(before)

    def spot(self) -> cc.Spot | None:
        """What ``cc.look`` compares the calendar with after Delete; its open card is none of the calendar's own."""
        items, entry = self.read(), self.entry()
        if entry is None:
            return None
        return cc.spot(self.hands, self.page, events.NOW().date(), self.title, self.day, entry, self._still_open(items, entry))

    def _from_menu(self, card: list[Any]) -> Any:
        more = _pick(card, _MORE)
        if more is None:
            return None
        before = self.keys(self.read())
        if self.hands.press(more) is False:
            return None
        began = time.monotonic()
        shown: list[Any] = [None, 0]  # the menu's items as the reading before had them, and how often in a row
        last: list[Any] = [[]]

        def ready(now: list[Any]) -> Any:
            fresh = last[0] = self.new(now, before)
            found = self._menu_delete(fresh)
            if found is not None:
                return found
            listed = [i for i in fresh if i.role == "menuitem"]
            # A menu whose items are no menu items (the real Teams' More, 25 Dec 2026: the wait went on to its end
            # though nothing of it said Delete) is judged by everything that is new, and has to be the same once more.
            items = self.keys(listed or fresh)
            shown[1] = shown[1] + 1 if items and items == shown[0] else 0
            shown[0] = items
            # It is open, the same twice (three times for what is not a menu item), and has no Delete: no more waiting.
            return len(items) if shown[1] >= (1 if listed else 2) else None

        found = self.until(ready, OPEN_S / 2)
        if found is None or isinstance(found, int):
            # On 24 Dec 2026 the real Teams' menu had none: the wait went on to its end (1.25 s) all the same.
            roles = Counter(str(i.role) for i in last[0])
            log.info("%s: the event's More menu has %d item(s) and no Delete", NAME, found or 0)
            log.info("%s: delete: after More, %d new thing(s) (%s), %s, %.1f s", NAME, len(last[0]),
                     ", ".join(f"{role} {n}" for role, n in roles.most_common(5)) or "nothing",
                     "the same in the readings" if found is not None else "still changing or nothing at the end of the wait",
                     time.monotonic() - began)
            return None
        return found

    @staticmethod
    def _menu_delete(fresh: list[Any]) -> Any:
        return _pick(fresh, _DELETE | _CANCEL) or (_pick(fresh, _CANCEL_SHORT) if len(fresh) > 2 else None)

    def _from_page(self, card: list[Any]) -> Any:
        """The Delete of the event's own page. Its name is in a field there: it is read before anything is pressed."""
        way = _pick(card, _EDIT) or _pick(card, _OPEN)
        log.info("%s: Delete is looked for on the event's own page, opened from %s", NAME,
                 "its card" if way is not None else "the window")
        way = way or _pick(self.read(), _EDIT | _OPEN)
        if way is None:
            return None
        before = self.keys(self.read())
        if self.hands.press(way) is False:
            return None
        self.page_before = before
        began = time.monotonic()
        found = self.until(lambda now: _pick(self.new(now, before), _DELETE | _CANCEL), OPEN_S)
        # How long the app took to show the event's own page with its Delete (the real Teams: about two seconds between
        # the press that opens it and the press on its Delete, 25 Dec 2026), and how long its fields took to read.
        shown = time.monotonic()
        if found is None:
            log.info("%s: delete: the event's own page showed no Delete in %.1f s", NAME, shown - began)
            return None
        fields = list(self.hands.fields(self.hwnd))
        values = [str(e.value or "") for e in fields if e.role in ("field", "combobox")]
        # The other people in the event may show here and nowhere else (its card named none, and the app's question
        # may say "Delete event?" and no more): read before its Delete is pressed.
        self.page_guests = _page_guests(self.new(self.page.items, before), fields, self.title)
        log.info("%s: delete: the event's own page showed its Delete (a %s) after %.1f s; its fields were read in %.1f s; "
                 "other people on it: %s", NAME, found.role, shown - began, time.monotonic() - shown,
                 self.page_guests or "none seen")
        named = any(normalize(v) == normalize(self.title) for v in values) or any(
            cc.title_in(i.name, self.title) for i in self.new(self.page.items, before))
        return found if named else None

    def _shut_page(self, delete: Any) -> bool:
        """The event's own page, which Voxling opened and changed nothing on, shut again with its own Close (or Back,
        or Cancel, or Discard): one press of a button, and no answer to anything it asks. True when its Delete is
        off the window afterwards."""
        if self.page_before is None:
            return False
        new = [i for i in self.new(self.read(), self.page_before) if i.role == "button" and i.enabled]
        shut = next((i for names in _SHUT for i in new if _flat(i.name) in names), None)
        if shut is None or self.hands.press(shut) is False:
            log.info("%s: delete: the event's own page was left open (no Close on it that could be pressed)", NAME)
            return False
        key = (delete.role, delete.name)
        gone = bool(self.until(lambda now: key not in {(i.role, i.name) for i in self.new(now, self.page_before)}, OPEN_S))
        log.info("%s: delete: the event's own page was %s", NAME, "shut again" if gone else "asked to shut, and is still open")
        self.page_before = None
        return gone

    def _answer(self, before: set[tuple]) -> str:
        """After Delete was pressed: the app's own questions (this one or the series, "Delete event?"), answered as
        the user said, until the event is off the page. One reading without the event proves nothing: while a dialog
        opens, a web page can show its day, no events, and no dialog yet (Edge did). ``left`` says which it was."""
        self.before = before
        off = 0
        last = time.monotonic()
        while time.monotonic() < min(self.end, last + GONE_S):
            items = self.read()
            fresh = [i for i in self.new(items, before) if (i.role, i.name) not in self.pressed]
            keep = self._keep(self.new(items, before), fresh)
            # What the question says, without its own answers and without the event's name.
            said = " ".join(normalize(i.name) for i in fresh if _flat(i.name) not in _KEEP | _AGREE | _DONT_SEND
                            ).replace(normalize(self.title), " ")
            quiet = keep if keep is not None else _pick(fresh, _DONT_SEND)
            if quiet is not None and not self.plan.get("guests") and (
                    _tells_people(said) or _pick(fresh, _CANCEL) is not None or _pick(fresh, _DONT_SEND) is not None):
                # Other people would hear of it, and the user's yes did not name them: the answer is the one that
                # tells nobody. A plain "No" or "Don't send" can be the app's "delete it and tell nobody": then the
                # event goes, and only the calendar can say so.
                quiet = _pick(fresh, _DONT_SEND) or quiet
                log.info("%s: delete: the app's question says that other people are told; its answer that tells nobody "
                         "was pressed (a %s of %d word(s))", NAME, quiet.role, len(quiet.name.split()))
                self.hands.press(quiet)
                if _flat(quiet.name) in _NO and self._went():
                    self.left = True
                    return "quiet"
                return "told"
            this, every = _pick(fresh, _THIS), _pick(fresh, _ALL)
            which = self.plan.get("which")
            if every is not None and this is None and which == "all" and keep is not None:
                this = every  # the one button that says "all": the choice is that button
            if this is not None and every is not None:
                if not which:
                    if keep is not None:
                        self.hands.press(keep)
                    return "series"
                choice = every if which == "all" else this
                taken = self.taken(choice, self.commit(choice, "the choice between this event and its series"), before)
                last, off = time.monotonic(), 0
                if taken:
                    self.answered(this, every)
                    if choice.role != "radio":
                        self.before = before = self.keys(items)
                if not taken or choice.role != "radio":
                    time.sleep(GAP_S)
                    continue
            if keep is not None and which != "all" and (_all_of_them(said) or (not which and _SERIES.search(said))):
                # The question speaks of the series, and the user's yes was for one event (or said nothing of a
                # series): it is kept. Asked "this one or all" where they have not said; stopped where they said
                # "this one" and the app would take them all.
                self.hands.press(keep)
                if not which:
                    return "series"
                raise Stuck("the app's question says that every event of the series would be deleted, and only this one "
                            "was asked for: Voxling pressed its Cancel")
            agree, near, could = self._the_answer(self.new(items, before), fresh, keep)
            # One question is answered for one deletion: what the app asks after it (about the meeting's chat, or
            # the same once more) is not Voxling's to answer. And a question that is not about deleting this event
            # is not answered at all.
            held = agree is not None and (self.answer_at > 0 or not self._ours(fresh, agree))
            if agree is not None and not held and (keep is not None or _tells(agree)):
                self.answers += 1
                log.info("%s: delete: answer %d to the app's own question, %.1f s after Delete: a %s of %d word(s), %s; "
                         "%d thing(s) there could be the answer, %d new on the page", NAME, self.answers,
                         time.monotonic() - self.deleted_at, agree.role, len(agree.name.split()),
                         "no keep button" if keep is None else "beside its keep button" if near else
                         "not beside its keep button", could, len(fresh))
                sure = self.commit(agree, "Delete in the app's own question")
                if self.taken(agree, sure, before, once=_tells(agree)) or self.away():
                    self.answered(agree)
                    self.answer_at = time.monotonic()
                last, off = time.monotonic(), 0
                time.sleep(GAP_S)
                continue
            off = off + 1 if self.away() else 0
            if off >= (2 if keep is None else 6):  # a Cancel or Close that is new: half a dialog, or only a notice
                self.left = True
                return ""
            time.sleep(GAP_S)
        return ""

    def _went(self) -> bool:
        """After a "No" that may have deleted the event: did it leave the page? Three readings in a row without it
        say yes; the event there for a second, reading after reading, says no."""
        off = on = 0
        began = time.monotonic()
        while time.monotonic() < min(self.end, began + GONE_S):
            self.read()
            if self.away():
                off, on = off + 1, 0
                if off >= 3:
                    return True
            else:
                off, on = 0, on + 1
                if on >= 6 and time.monotonic() - began >= min(1.0, GONE_S / 2):
                    return False
            time.sleep(GAP_S)
        return False

    def _ours(self, fresh: list[Any], agree: Any) -> bool:
        """Is the question that ``agree`` answers about deleting this event? Not when it names another one (a name in
        quotation marks that is not this event's); and a bare "Yes", "OK" or "Continue" answers it only when its
        words speak of deleting ("Discard changes?" and "Leave the meeting?" have a yes too)."""
        words = [i.name for i in fresh if i is not agree and _flat(i.name) not in _KEEP | _AGREE]
        for text in words:
            for name in _QUOTED.findall(text):
                if normalize(name) and not (cc.title_in(name, self.title) or normalize(name) == normalize(self.title)):
                    log.info("%s: delete: a question that names something else is open: not answered", NAME)
                    return False
        told = bool(self.plan.get("guests")) and any(_tells_people(text) for text in words)  # the user said yes to that
        if _flat(agree.name) in _BARE and not told and not any(_speaks_of_deleting(text) for text in words):
            log.info("%s: delete: a question with a bare yes that does not speak of deleting is open: not answered", NAME)
            return False
        return True

    def _keep(self, new: list[Any], fresh: list[Any]) -> Any:
        """The "keep" button of the app's own question, among everything new that is named like one. A page shows
        more of them than the question's: a notice with "OK" and "Close", a message's preview beside "Dismiss", the
        Close of the event's own page, which reads as new when the page moves under the question. Each is tried
        with what says yes beside it, and the question is the pair whose answer is a button and not a bare text (a
        preview that says "ok"), then the one whose answer says what it does ("Delete", not a bare "OK"), then the
        pair under words that speak of deleting, then the one listed last (a question is drawn over the page,
        after it). With no pair at all, the first one listed, as before."""
        best: tuple[tuple, Any] | None = None
        for n, keep in enumerate(_named(fresh, _KEEP)):
            answers = [i for i in _named([i for i in new if i is not keep], _AGREE | _CANCEL) if _beside(keep, i) is not None]
            if not answers:
                continue
            kx, ky, kw, kh = keep.screen_rect
            left = min([kx, *(i.screen_rect[0] for i in answers)])
            right = max([kx + kw, *(i.screen_rect[0] + i.screen_rect[2] for i in answers)])
            asks = any(i.role not in ("button", "link", "menuitem") and _speaks_of_deleting(i.name)
                       and 0 <= ky - i.screen_rect[1] <= 12 * max(kh, 1)
                       and i.screen_rect[0] < right and i.screen_rect[0] + i.screen_rect[2] > left
                       for i in fresh if i is not keep and not any(i is a for a in answers))
            rank = (any(i.role not in ("text", "row") for i in answers), any(_flat(i.name) not in _BARE for i in answers), asks, n)
            if best is None or rank > best[0]:
                best = (rank, keep)
        return best[1] if best else _pick(fresh, _KEEP)

    def _the_answer(self, new: list[Any], fresh: list[Any], keep: Any) -> tuple[Any, bool, int]:
        """(the control that answers the app's own question with yes, whether it stands beside the question's "keep"
        button, how many things could be it). Where the question has a keep button and something that says yes
        stands beside it, only that is its answer: once it was pressed, nothing else of that name on the page is (the
        Delete of the event's own page behind the question, which reads as new when the page moves under the
        question). On 25 Dec 2026 the real Teams was pressed three times for one deletion: the page's Delete, and two
        "answers" a quarter of a second apart, the last of which the app gave an error for. ``new``: everything new
        since Delete was pressed, the answers that were given among it; ``fresh``: without them."""
        could = _named([i for i in fresh if i is not keep], _AGREE | _CANCEL)
        if keep is not None:
            asked = sorted(((gap, n, i) for n, i in enumerate(_named([i for i in new if i is not keep], _AGREE | _CANCEL))
                            if (gap := _beside(keep, i)) is not None), key=lambda g: (g[2].role == "text", g[0], g[1]))
            if asked:  # the question's own answers, given or not
                open_ = [i for _gap, _n, i in asked if any(i is c for c in could)]
                return (open_[0] if open_ else None), True, len(could)
        return _pick(could, _AGREE | _CANCEL), False, len(could)

    def answered(self, *answers: Any) -> None:
        """These answers were given and are not given again: the controls themselves, and the bare text inside each,
        which a page lists as a thing of its own. On 24 Dec 2026 the real Teams' question was answered with its
        Delete button; while it was closing, the text "Delete" inside that button was taken for one more answer and
        pressed, the app gave an error for that press, and the deletion counted as one that may not have worked."""
        for item in answers:
            self.pressed |= {(item.role, item.name), ("text", item.name)}

    def answer_late(self) -> str | None:
        """A question of the app that came after ``delete`` was through, answered like the others (what ``delete``
        returns); None when none is open."""
        fresh = [i for i in self.new(self.read(), self.before) if (i.role, i.name) not in self.pressed]
        keep = _pick(fresh, _KEEP)
        if keep is None or _pick([i for i in fresh if i is not keep], _AGREE | _CANCEL) is None:
            return None
        self.left, self.end = False, time.monotonic() + GONE_S
        return self._answer(self.before)

    def again(self, shown_: Any) -> bool:
        """May Delete be pressed once more? Only after a press that raised, when the calendar was read since (``shown_``)
        and has the event as before, and nothing the app may be asking is open. Gets ready for it."""
        if not self.doubt or _gone(shown_, self.plan) is not False:
            return False
        known = {k[:2] for k in self.before}
        if any(i.role in ("button", "menuitem", "radio", "link") and (i.role, i.name) not in known and not cc.is_entry(i)
               for i in self.read()):
            return False
        log.info("%s: the press that raised did nothing, the event is still there; once more", NAME)
        self.end = time.monotonic() + (self.seconds or ACT_S)
        self.doubt = self.left = False
        self.pressed, self.unsure = set(), set()
        self.answer_at = 0.0
        return True

    # -- change

    def change(self, start: datetime, title: str) -> str:
        """Fill the event's form with the new name and start: "saved" when its Save was pressed and it closed, "open"
        when it is filled and waits for the user (other people are in it). Raises ``Stuck``."""
        try:
            found, read = self.filled(start, title)
        except Stuck as exc:
            raise Stuck(f"{exc}; its form is still open" if self.form_before is not None else str(exc)) from None
        if found is None:
            return "series"
        save = events.save_button(read)
        if found.guests or save is None:
            return "open"
        self.commit(save, "Save")
        gone = self.until(lambda _now: events.save_button(self.hands.fields(self.hwnd)) is None, FORM_S)
        if not gone:
            raise Stuck("its form is still open after Save was pressed")
        return "saved"

    def filled(self, start: datetime, title: str) -> tuple[Facts | None, list[Any]]:
        """The event's form opened from its card, with the new name and start in it and read back: (what the card said of
        the event, the form's controls as read last). (None, []): it repeats, and which of them was not said; nothing was
        opened then. Nothing is saved here. Raises ``Stuck``."""
        found = self.opened()
        if found is None:
            return None, []
        fields = _form_fields(self.hands.fields(self.hwnd))
        old, length, new_length = self.aim()
        if start != old or new_length != length:
            fields = _form_fields(self.unfold())
            if start.time() != old.time() and "start time" not in fields:
                raise Stuck("its form shows no start time that Voxling can fill in, so nothing was changed")
            if new_length != length and "end time" not in fields:
                raise Stuck("its form shows no end time that Voxling can fill in, so nothing was changed")
        self.put_in(fields, start, title)
        return found, self.hands.fields(self.hwnd)

    def opened(self) -> Facts | None:
        """The event's form opened from its card, and read to be the event's: what the card said of it. None: it repeats, and
        which of them was not said; nothing was opened then. Raises ``Stuck``."""
        from . import event_form

        card = self.open()
        found = self.facts(card)
        if found.series and not self.plan.get("which"):
            return None
        way = _pick(card, _EDIT) or _pick(card, _OPEN)
        if way is None:
            raise Stuck("the event shows no Edit that Voxling can press")
        before = self.form_before = self.keys(self.read())
        self.press(way, "Edit")
        asked = time.monotonic()
        end = min(self.end, time.monotonic() + FORM_S)
        fields: dict[str, Any] = {}
        named = timed = 0.0  # when its name, and then its start time, first showed
        while time.monotonic() < end:
            fresh = self.new(self.read(), before)
            choice = _pick(fresh, _ALL if self.plan.get("which") == "all" else _THIS)
            if choice is not None and _pick(fresh, _THIS) is not None and _pick(fresh, _ALL) is not None:
                self.press(choice, "the choice between this event and its series")
                self.chose = True
                before = self.keys(self.page.items)
            read = self.hands.fields(self.hwnd)
            fields, form, now_ = _form_fields(read), event_form.read(read, self.day), time.monotonic()
            if "title" in fields:
                # The form is drawn in parts. In the real Teams (25 Dec 2026) its name was there about a second after Open,
                # and nothing could be read of its day and its time yet, if they were to come at all.
                if not named:
                    named, end = now_, min(self.end, max(end, now_ + WHEN_S))
                if form is not None and form.starts:
                    timed = timed or now_
                    if form.days or now_ - timed >= DAY_S:
                        break
                elif now_ - named >= WHEN_S:
                    break
            if not timed and self.edit_on_page and now_ - asked >= EDIT_S:
                edit = _pick(self.new(self.page.items, before), _EDIT)
                if edit is not None:  # "Open" showed the event to be read: its own Edit opens the form, once
                    self.edit_on_page, named = False, 0.0
                    end = min(self.end, now_ + FORM_S)
                    self.press(edit, "the page's own Edit")
            time.sleep(GAP_S)
        log.info("%s: the event's form: its name after %s, its start time after %s", NAME,
                 *(f"{t - asked:.1f} s" if t else "no time at all" for t in (named, timed)))
        if "title" not in fields or normalize(str(fields["title"].value or "")) != normalize(self.title):
            raise Stuck("its form did not open, or does not show the event's name")
        shown_ = event_form.read(self.hands.fields(self.hwnd), self.day)
        if shown_ is not None and (shown_.start_right(self.at) is False or shown_.day_right(self.day) is False):
            raise Stuck("its form shows another day or time than the event that was opened, so nothing was changed")
        self._own_length()
        return found

    def put_in(self, fields: dict[str, Any], start: datetime, title: str) -> None:
        """What changes, put in the form's ``fields`` and read back: by their own value first, and by keys when the form
        did not take that; where a box stands over the form, in each way of ``WAYS``. Raises ``Stuck``."""
        want = self._wanted(fields, start, title)
        typing = hasattr(self.hands, "write_in")
        tries = [("+escape", "", keys) for keys in ((False, True) if typing else (False,))]
        if self.over_form:
            new_day = any(key.endswith("date") for key, _now, _text in want)
            days = DAY_WAYS if new_day else ("",)
            pairs = [(WAYS[min(i, len(WAYS) - 1)], days[min(i, len(days) - 1)]) for i in range(max(len(WAYS), len(days)))]
            # Typed first: that is what was seen to be kept. By their own value once, at the end.
            tries = [*((way, day, typing) for way, day in pairs), *([(*pairs[0], False)] if typing else [])]
        for n, (way, day, keys) in enumerate(tries):
            if n and any(key != "title" for key, _now, _text in want):
                self.unfold()  # the button was shut to be read, and its fields went with it
            why = self._put(want, start, keys, way, day)
            if not self.fold(way):  # no other way can be tried then
                raise Stuck(why or "the box with its day and times did not shut, so what it changed could not be read")
            right, seen = self.reads_right(start, title, FILL_S) if not why else (None, why)
            if right is True and (not want or self.heard()):
                return
            if n == len(tries) - 1:
                if why:
                    raise Stuck(why)
                raise Stuck(f"its form is NOT saved: it does not read as asked ({seen})" if right is not True else
                            "its form shows the change and offers no Save for it")
            log.info("%s: the form did not take what was put in it (way %d, %s); tried once more", NAME, n + 1,
                     "not shown" if why else "shown otherwise" if right is not True else "no Save came")
        raise Stuck("its form could not be filled in")  # (never reached)

    def aim(self) -> tuple[datetime, timedelta, timedelta]:
        """The event's start as it is, its length, and the length it is to have (0: not known)."""
        length = timedelta(minutes=int(self.plan.get("minutes") or 0))
        return (datetime.combine(self.day, datetime.strptime(self.at, "%H:%M").time()), length,
                timedelta(minutes=int(self.plan.get("new_minutes") or 0)) or length)

    def _own_length(self) -> None:
        """An event whose length the calendar did not tell: as its own form shows it, before anything is changed."""
        from . import event_form

        form = event_form.read(self.hands.fields(self.hwnd), self.day)
        if not self.plan.get("minutes") and form is not None and form.start == self.at and len(set(form.ends)) == 1:
            a, b = (int(c[:2]) * 60 + int(c[3:]) for c in (form.start, form.ends[0]))
            self.plan["minutes"] = (b - a) % 1440

    def unfold(self) -> list[Any]:
        """The form's controls with the fields for its day and its times among them. The real Teams (25 Dec 2026) shows
        both on one button, and the fields only once that is opened."""
        from . import event_form

        read = self.hands.fields(self.hwnd)
        button = event_form.when_button(read, self.day)
        if "start time" in _form_fields(read) or button is None:
            self._order(read)
            return read
        self.behind = (_form_fields(read).get("title"), button)
        self.open_up(button, "the button with its day and times")
        self.until(lambda _now: "start time" in _form_fields(self.hands.fields(self.hwnd)), OPEN_S)
        # The fields come first: in the third real run (26 Dec 2026) the form's title could still be read beside them for a moment.
        self.over_form = bool("start time" in _form_fields(self.hands.fields(self.hwnd)) and self.until(lambda _now: self.boxed(), OPEN_S))
        read = self.hands.fields(self.hwnd)
        if "start time" not in _form_fields(read):
            raise Stuck("its day and times stand on one button, and no field to change them in showed when that was opened; "
                        "nothing was changed")
        self._order(read)
        return read

    def shut_month(self) -> bool:
        """The small month over the box with the day and the times, shut: is there none now? In the real Teams (26 Dec 2026) Enter in
        the field for the day opened it, and it held the focus. Escape goes to one of its days, if that has the focus; else what opened
        it shuts it, by its own action."""
        if not self.boxed():
            return True
        for how in ("escape", "field", "button"):
            days = month_days(self.read(), self.day)
            if not days:
                return True
            if how == "escape":
                item = next((i for i in days if self.hands.focused(i) is True), None) if hasattr(self.hands, "escape_in") else None
                done = item is not None and self.hands.escape_in(item)
            else:
                role = "combobox" if how == "field" else "button"
                item = next((i for i in self.hands.fields(self.hwnd) if i.role == role and field_key(i) == "start date"), None)
                done = item is not None and self.hands.expand(item) is not False
            if done and self.until(lambda now: not month_days(now, self.day), OPEN_S / 2):
                self.month_shut = how
                return True
        self.month_shut = "stays" if month_days(self.read(), self.day) else self.month_shut
        return self.month_shut != "stays"

    def boxed(self) -> bool:
        """Do the fields for the day and the times stand in a box over the form? It hides the form's title, or the window says that a
        dialog is open."""
        fields = _form_fields(self.hands.fields(self.hwnd))
        if "start time" not in fields:
            return False
        tell = getattr(self.hands, "dialogs", None)
        return "title" not in fields or bool(callable(tell) and tell(self.hwnd, self.page_only))

    def fold(self, way: str = "+escape") -> bool:
        """The box with the day and the times shut, where it hides the rest of the form: can the form be read again? In the real
        Teams (25 Dec 2026) that box is a dialog. While it is open there is no title, no Save and no Close, and it has no button
        that shuts it, so it gets Escape, and only while one of its own fields is read to have the focus. One that stays all the
        same loses the focus, to the app's own Calendar button, which is not pressed. Escape also throws away what the box has not
        passed on (the second real run, 26 Dec 2026), so ``way`` can name another end, which is tried first."""
        keys = ("start date", "start time", "end date", "end time")

        def back(_now: Any = None) -> bool:
            return "title" in _form_fields(self.hands.fields(self.hwnd)) and not self.boxed()

        end, (title, button) = way.partition("+")[2], self.behind
        if end != "escape" and not back():
            if end == "title" and title is not None:
                self.hands.leave(title)
            elif end == "away" and (nav := cc.calendar_button(self.page) if self.page is not None else None) is not None:
                self.hands.leave(nav)
            elif end == "button" and button is not None:  # the button that opened it, behind it now
                self.hands.expand(button)
            if self.until(back, OPEN_S / 2):
                return True
        for _ in range(3):  # a list that a field has open takes the first one
            fields = _form_fields(self.hands.fields(self.hwnd))
            its = [fields[k] for k in keys if k in fields]
            if back():
                return True
            if not self.shut_month():  # it keeps the focus, so no field of the box could have it
                return False
            if its:
                if not hasattr(self.hands, "escape_in"):
                    return False
                item = next((i for i in its if self.hands.focused(i) is True), None)
                if item is None and not self._focus(item := its[0]) or not self.hands.escape_in(item):
                    return False
            if self.until(back, OPEN_S / 2):
                return True
        away = cc.calendar_button(self.page) if self.page is not None else None
        if away is not None:
            self.hands.leave(away)
        return bool(self.until(back, OPEN_S / 2))

    def _order(self, read: list[Any]) -> None:
        """Which number is the day in "8/1/2027": as the form itself writes the day that the event is known to be on, else (5/5)
        as Windows writes dates. Kept in the plan: the form is read once more, by another one of these, before it is saved."""
        item = _form_fields(read).get("start date")
        m = _NUMBERS.search(str(getattr(item, "value", "") or ""))
        if m is not None and self.plan.get("day_first") is None:
            pair, day = (int(m[1]), int(m[2])), self.day
            self.plan["day_first"] = DAY_FIRST() if day.day == day.month else True if pair == (day.day, day.month) else \
                False if pair == (day.month, day.day) else None

    def _told(self, read: list[Any], day: date) -> bool | None:
        """Does the form show ``day``, where all it says is "8/1/2027"? By the order it writes dates in; never a guess. None: it
        says more than that, a weekday, and that was read."""
        from . import event_form

        form = event_form.read(read, day)
        if form is None or not form.days or any(len(d) == 1 for d in form.days):
            return None
        item = _form_fields(read).get("start date")
        m = _NUMBERS.search(str(item.value or "") if item is not None else event_form._text(event_form.when_button(read, day)))
        first = self.plan.get("day_first")
        return m is not None and first is not None and (int(m[1]), int(m[2])) == ((day.day, day.month) if first else (day.month, day.day))

    def _wanted(self, fields: dict[str, Any], start: datetime, title: str) -> list[tuple[str, Any, str]]:
        """(field, the moment or the name it is to show, that written as the field writes it) for all that changes."""
        old, length, new_length = self.aim()
        want: list[tuple[str, Any, str]] = [("title", title, title)] if title != self.title else []
        if start == old and new_length == length:
            return want
        for key, was, now in (("start date", old, start), ("start time", old, start),
                              ("end date", old + length, start + new_length), ("end time", old + length, start + new_length)):
            if key.endswith("date") and now.date() == was.date():
                continue  # it stays: "1/8/2027" alone, as the real form writes it, can be read as two days
            if key in fields and (new_length or not key.startswith("end")) and not _shows(key, fields[key], now):
                want.append((key, now, _like(str(fields[key].value or ""), was, now, key.endswith("date"), self.plan.get("day_first"))))
            elif key == "start date" and key not in fields and now.date() != was.date():
                want.append((key, now, ""))  # its day is a button, not a field
        return want

    def _put(self, want: list[tuple[str, Any, str]], start: datetime, keys: bool, way: str = "+escape", day: str = "") -> str:
        """Put all of it in the form's fields. ``keys``: typed, each in its field with the focus read to be there. ``way``, ``day``:
        how the box takes each time (``WAYS``) and its day (``DAY_WAYS``). Why it did not work, or ""."""
        last = None
        for key, now, text in sorted(want, key=lambda w: w[0] == "title"):  # the name last: the box with the times can hide it
            how = "" if key == "title" else day if key.endswith("date") else way.partition("+")[0]
            item = _form_fields(self.hands.fields(self.hwnd)).get(key)  # filling one field can move the others
            if item is None and key == "title" and self.fold():
                item = _form_fields(self.hands.fields(self.hwnd)).get(key)
            if item is None and how and "start time" not in _form_fields(self.hands.fields(self.hwnd)):
                item = _form_fields(self.unfold()).get(key)  # the box shut itself over the field before
            if item is None and key != "start date":
                continue  # an end's day that only shows when it is another one
            right = item is not None and (_plain(item.value) == _plain(text) if text else _shows(key, item, now))
            if right and (not keys or how):
                continue  # it moved with the start
            if how == "list":
                why = self._choose(key, item, now, start)
                if why:
                    return why
                continue
            if key == "start date" and not keys and not how:
                if item is None or not text or not self._fill(item, text) or not self._reads_day(start.date()):
                    try:
                        self.set_day(start.date())  # the small month that its field or its button opens
                    except Stuck as exc:
                        return str(exc)
                last = item or last
                continue
            typed = keys and not (key == "title" and self.over_form)  # the form's own field, behind that box: by its value, as before
            if item is None or not text or not (self._type(item, text) if typed else self._fill(item, text)):
                return f"the {key} could not be filled in"
            # A page that hears the field before being left writes all of them anew, this one too: once more, now that the
            # focus is in it.
            if not self._holds(key, text) and (typed or not self._fill(item, text) or not self._holds(key, text)):
                return f"the {key} could not be filled in"
            if key != "title" and not self._pass_on(key, how, text):
                return f"the {key} did not take the key that ends it"
            if key.endswith("date") and how and not self.shut_month():
                return "the small month stayed open over the box with its day and times"
            last = item
        if last is not None:
            self._leave(self.hands.fields(self.hwnd), last)  # a page reads a time when its field is left
        return ""

    def _pass_on(self, key: str, how: str, text: str) -> bool:
        """The key that ends a field of the box, "enter" or "tab", to that field only while it is read to have the focus, and to
        hold ``text``: when the focus comes to it, the page can read the field before and write all of them anew."""
        if how not in ("enter", "tab"):
            return True
        item = _form_fields(self.hands.fields(self.hwnd)).get(key)
        if item is None or not self._focus(item):
            return False
        if not self._holds(key, text) and (not self._fill(item, text) or not self._holds(key, text)):
            return False
        return bool(getattr(self.hands, f"{how}_in")(item))

    def _choose(self, key: str, item: Any, now: datetime, start: datetime) -> str:
        """The time picked in its field's own list, or the day in the small month, by the entry's own action. Why not, or ""."""
        if key.endswith("date"):
            form_day = (self.aim()[0] if key == "start date" else self.aim()[0] + self.aim()[1]).date()
            opener = next((e for e in self.hands.fields(self.hwnd) if e.role == "button" and field_key(e) == key), None)
            for way in (opener, item):  # the button beside the field, else the field itself
                try:
                    if way is not None and self._in_its_month(way, form_day, now.date()):
                        return "" if (key != "start date" or self._reads_day(start.date())) and self.shut_month() else \
                            f"the {key} did not take the day picked in the small month"
                except Stuck:
                    continue
            return f"the {key} opened no small month with that day"
        before = self.keys(self.read())

        def offered(items: list[Any]) -> list[Any]:
            return [i for i in self.new(items, before) if i.enabled and time_entry(i)]

        opener = next((e for e in self.hands.fields(self.hwnd) if e.role == "button" and field_key(e) == key), None)
        self.times = []
        for way in (opener, item):  # the button of the same name beside it (what opened it in the real Teams), else its own ExpandCollapse
            if way is None or self.times:
                continue
            if way is item:
                self.hands.expand(way)
            else:
                self.open_up(way, f"the list of the {key}")
            self.until(offered, OPEN_S / 2)
            self.times = offered(self.read())
        if not self.times:
            return f"the {key} opened no list of times"
        fits = [i for i in self.times if time_entry(i) == f"{now:%H:%M}"]
        if len(fits) != 1:
            return f"the app's list for the {key} has no {now:%H:%M}"

        def took(_now: Any) -> bool:
            fields = _form_fields(self.hands.fields(self.hwnd))
            return "title" in fields or key in fields and _shows(key, fields[key], now)  # (or the box shut itself over it)

        for act in (self.hands.press, self.hands.select):
            if act(fits[0]) is not False and self.until(took, FILL_S):
                return ""
            if not any(time_entry(i) for i in self.new(self.read(), before)):
                break  # the list is gone: what it did is read
        return f"the {key} did not take its entry in the list"

    def _fill(self, item: Any, text: str) -> bool:
        self.hands.fill(item, text)
        return True

    def _type(self, item: Any, text: str) -> bool:
        """``text`` over what the field holds, by keys that go to that very field only (``teams_guests.Hands.write_in``)."""
        if getattr(item, "role", "") not in ("field", "combobox") or not str(item.value or ""):
            return False  # "select all" in an empty field takes the whole page
        return self._focus(item) and bool(self.hands.write_in(item, text, True))

    def _focus(self, item: Any) -> bool:
        """The focus put on a field, and read to be there."""
        self.hands.leave(item)  # puts the focus on it
        end = min(self.end, time.monotonic() + FILL_S)
        while self.hands.focused(item) is not True:
            if time.monotonic() >= end:
                return False
            time.sleep(GAP_S)
        return True

    def heard(self) -> bool:
        """Did the page hear of what its fields show? Not known here; a form that offers Save only then tells."""
        return True

    def reads_right(self, start: datetime, title: str, seconds: float = 0.0) -> tuple[bool | None, str]:
        """(does the form read as asked, what it reads), given ``seconds`` for it. The button with the day and the times,
        where one shows beside its fields, must say so too; one that still says the old ones is shut, once, to be read."""
        from . import event_form

        end, shut = min(self.end, time.monotonic() + seconds), False
        while True:
            read = self.hands.fields(self.hwnd)
            right, seen = self._judged(read, start, title)
            if right is True or time.monotonic() >= end and (shut or not seconds):
                return right, seen
            if time.monotonic() >= end:
                button = event_form.when_button(read, start.date())
                rest = [e for e in read if e is not button]
                if button is None or "start time" not in _form_fields(read) or self._judged(rest, start, title)[0] is not True:
                    return right, seen
                self.open_up(button, "the button with its day and times")
                end, shut = min(self.end, time.monotonic() + seconds), True
            time.sleep(GAP_S)

    def _judged(self, read: list[Any], start: datetime, title: str) -> tuple[bool | None, str]:
        from . import event_form

        form = event_form.read(read, start.date())
        if form is None:
            return None, "its form could not be read"
        (old, length, new_length), (right, seen) = self.aim(), form.judge(title, start)
        if right is None and start.date() == old.date() and form.title_right(title) and form.start_right(f"{start:%H:%M}"):
            right = True  # its day stays, and the event that was opened is on that day: its card said so
        told = self._told(read, start.date()) if right is not False and start.date() != old.date() else None
        if told is not None:  # the day the user asked for, as "9/1/2027" and no weekday
            right = told or None
            seen += "" if told else ", and which day it is on can't be told"
            if told and not (form.title_right(title) and form.start_right(f"{start:%H:%M}")):
                right = None
        if right is not True or not new_length or (start == old and new_length == length):
            return right, seen
        finish, day = start + new_length, _form_fields(read).get("end date")
        if form.ends:
            seen += f", its end time {' or '.join(sorted(set(form.ends)))}"
            right = set(form.ends) == {f"{finish:%H:%M}"}
        elif new_length != length:
            right, seen = None, f"{seen}, its end time could not be read"
        if right and day is not None and str(day.value or "") and not (
                event_form.days_meant(str(day.value), finish.date()) & {finish.date()}):
            right, seen = False, f"{seen}, its end on another day"
        return right, seen

    # -- the day and the start time of an open form

    def set_start(self, start: datetime) -> None:
        """Put the day and the start time in the form with its own controls, until it reads so. Raises ``Stuck``."""
        from . import event_form

        for _ in range(3):
            fields = self.hands.fields(self.hwnd)
            form = event_form.read(fields, start.date())
            if form is None:
                raise Stuck("the form can't be read any more")
            if form.day_right(start.date()) is not True:
                self.set_day(start.date())
                continue
            clock = _form_fields(fields).get("start time")
            if form.start_right(f"{start:%H:%M}") is True:
                return
            was = datetime.combine(start.date(), datetime.strptime(form.start, "%H:%M").time()) if form.start else None
            text = _like(str(clock.value or ""), was, start, False) if clock is not None and was is not None else ""
            if not text:
                raise Stuck("the start time could not be set in the form")
            self.hands.fill(clock, text)
            self._leave(fields, clock)
            if not self._holds("start time", text):
                raise Stuck("the form did not take the start time")
        raise Stuck("the form did not keep the day and the start time")

    def set_day(self, day: date) -> None:
        """Put the day in the form: typed into its date field, or chosen in the small month its date button opens. The
        quick form's one button for day and times opens the fields first. Raises ``Stuck`` when it can't be read back."""
        from . import event_form

        for _ in range(2):
            fields = self._only_fields(day)
            form = event_form.read(fields, day)
            if form is None or form.day_control is None or form.day is None:
                raise Stuck("the form shows no day that Voxling can set")
            control, was = form.day_control, form.day
            if was == day:
                return
            if form.kind == "field":
                text = _like(str(control.value or ""), datetime.combine(was, datetime.min.time()),
                             datetime.combine(day, datetime.min.time()), True)
                if text:
                    self.hands.fill(control, text)
                    self._leave(fields, control)
                    if self._reads_day(day):
                        return
            if self._in_its_month(control, was, day):
                if self._reads_day(day):
                    return
                raise Stuck("the form did not take the day")
            now = event_form.read(self.hands.fields(self.hwnd), day)
            if now is None or now.kind == form.kind:
                break  # no small month, and no fields that opened either
        raise Stuck("the day could not be set in the form")

    def _in_its_month(self, control: Any, was: date, day: date) -> bool:
        """``day`` pressed in the small month that ``control`` opens; False when it did not show there."""
        before = self.keys(self.read())
        self.open_up(control, "the day in the form")
        found = self.until(lambda now, b=before: _in_month(self.new(now, b), day), OPEN_S)
        months = (day.year - was.year) * 12 + day.month - was.month
        for _step in range(min(abs(months), 12)):
            turn = None if found else _month_turn(self.new(self.read(), before), months > 0)
            if turn is None:
                break
            self.press(turn, "the small month's next month")
            found = self.until(lambda now, b=before: _in_month(self.new(now, b), day), OPEN_S / 2)
        if found:
            self.press(found, "the day in the small month")
        return bool(found)

    def _only_fields(self, near: date) -> list[Any]:
        """The form's controls without the button that says the day and both times, where its fields show beside it: that
        button can go on saying the old ones until the fields are shut. ``reads_right`` asks it at the end."""
        from . import event_form

        read = self.hands.fields(self.hwnd)
        button = event_form.when_button(read, near) if "start time" in _form_fields(read) else None
        return [e for e in read if e is not button]

    def _leave(self, fields: list[Any], item: Any) -> None:
        """To another field of the form: a page reads a day or a time when its field is left."""
        known = {key: e for key, e in _form_fields(fields).items() if field_key(e) != field_key(item)}
        other = known.get("title") or next(iter(known.values()), None)  # the box with the times can hide the title
        if other is not None:
            self.hands.leave(other)

    def _reads_day(self, day: date) -> bool:
        from . import event_form

        end = time.monotonic() + FILL_S
        while True:
            form = event_form.read(self._only_fields(day), day)
            if form is not None and form.day_right(day) is True:
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(GAP_S)

    def _holds(self, key: str, text: str) -> bool:
        """Does the form's field read ``text``? A moment is given for it."""
        end = time.monotonic() + FILL_S
        while True:
            field_ = _form_fields(self.hands.fields(self.hwnd)).get(key)
            if field_ is not None and _plain(field_.value) == _plain(text):
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(GAP_S)


def _through(window: _Window, look: Callable[[], Any]) -> tuple[str, Any]:
    """Delete the event, then let the calendar say what came of it: (state, what it shows). "stuck" only when nothing was
    pressed that can delete. After that, a press that raised or a question that went away prove nothing."""
    for last in (False, True):
        state = ""
        try:
            state = window.delete()
            if not state:
                # A question of the app that is open now is answered before the calendar is looked at: the look
                # clicks nothing and changes no view while one is open, and a press it sent would go on behind it.
                state = window.answer_late() or ""
            got = look() if state in ("", "quiet") else ""
            if state == "quiet" and _gone(got, window.plan) is False:
                state = "told"  # its "No" closed the question and the event is there: nothing was changed
            if not state and got.state != "found":
                late = window.answer_late()
                if late is not None:
                    state, got = late, look() if not late else ""
        except Stuck as exc:
            if not window.sent:
                return "stuck", str(exc)
            log.info("%s: it did not go on after Delete was pressed; the calendar says what came of it", NAME)
            got = look()
            if got.state == "found":
                got.why = str(exc)
        if state:
            return state, got
        if last or not window.again(got):
            break
    return "pressed" if window.left else "unsure", got


def _gone(got: Any, plan: dict[str, Any]) -> bool | None:
    """Is the event off the calendar? True only when its day was read without it (or with one less of two that were the
    same), None when the calendar could not be read."""
    if got.state in ("absent", "other_time"):
        return True
    if got.state != "found" or got.match is None:
        return None
    if got.match.copies < int(plan.get("copies") or 1):
        return True
    # One that starts then and has another length is another event of that name, which must never be deleted for this one.
    was, now = int(plan.get("minutes") or 0), _minutes(str(getattr(got.match.item, "name", "") or ""), plan["title"])
    return plan["app"] != "google" and bool(was and now and was != now)


def _invitation(items: list[Any]) -> bool:
    """Someone else's meeting: its card asks for an answer."""
    return any(_INVITED.match(_flat(i.name)) for i in items if i.role in ("button", "menuitem"))


def _tells(item: Any) -> bool:
    """Pressing this tells the other people in the event."""
    return item is not None and _flat(item.name) in _CANCEL | _CANCEL_SHORT


def _within(inner: tuple, outer: tuple) -> bool:
    x, y = inner[0] + inner[2] / 2, inner[1] + inner[3] / 2
    return outer[0] - 4 <= x <= outer[0] + outer[2] + 4 and outer[1] - 4 <= y <= outer[1] + outer[3] + 4


_END = re.compile(r"\bend\b|\bends\b|\bfin\b|\beind(?:e|tijd|datum)?\b|\bhasta\b|\bfinalizacion\b|النهايه|الانتهاء")
_TIME = re.compile(r"time|heure|hora|tijd|وقت")
_DATE = re.compile(r"date|day|fecha|datum|تاريخ|jour|dia")


def field_key(item: Any) -> str:
    """What a control of an event's form is for, by its name: title, start date, start time, end date, end time or ""."""
    name = normalize(item.name)
    end, start = bool(_END.search(name)), bool(cc._FORM_START.search(str(item.name or "")))
    if (end or start) and (_TIME.search(name) or _DATE.search(name)):
        return ("end" if end else "start") + (" time" if _TIME.search(name) else " date")
    return "title" if cc._FORM_TITLE.search(str(item.name or "")) else ""


def _form_fields(elements: list[Any]) -> dict[str, Any]:
    """The event form's fields by what they hold (``field_key``)."""
    out: dict[str, Any] = {}
    for e in elements:
        if e.role in ("field", "combobox") and not getattr(e, "secure", False) and field_key(e):
            out.setdefault(field_key(e), e)
    return out


# A day of the small month a date button opens: "Friday, December 25, 2026", "25, December, 2026".
_DAY_ROLES = ("button", "cell", "row", "link", "radio", "checkbox", "menuitem")
_MONTH_DAYS = 20  # so many days that came at once are a small month, not the calendar behind the form drawn anew


def month_days(items: list[Any], near: date) -> list[Any]:
    """The days of the small month that is open among ``items``, or []."""
    shown_ = [(i, d) for i in items if i.role in _DAY_ROLES and i.enabled for d in [cc.only_dates(i, near)] if len(d) == 1]
    return [i for i, _d in shown_] if len({d[0] for _i, d in shown_}) >= _MONTH_DAYS else []


def _in_month(fresh: list[Any], day: date) -> Any:
    """``day`` in a small month that has just opened, or None."""
    shown_ = [(i, d) for i in fresh if i.role in _DAY_ROLES and i.enabled for d in [cc.only_dates(i, day)] if len(d) == 1]
    if len({d[0] for _i, d in shown_}) < _MONTH_DAYS:
        return None
    return next((i for role in _DAY_ROLES for i, d in shown_ if d == [day] and i.role == role), None)


def _month_turn(fresh: list[Any], forward: bool) -> Any:
    """The small month's own next / previous month button ("Go to next month January 2027")."""
    for i in fresh:
        if i.role != "button" or not i.enabled or len(i.name) > 80:
            continue
        rest = cc._cut(cc._M, re.sub(r"\d+", " ", cc.dates_of(i.name, date(2000, 1, 1))[1]))[0]
        rest, way = cc._cut(cc._NEXT if forward else cc._PREV, rest)
        rest, month = cc._cut(dict(cc._UNITS)["month"], rest)
        if way and month and not re.sub(r"[\W_]+", "", cc._cut(cc._FILL, rest)[0]):
            return i
    return None


def _shows(key: str, item: Any, moment: datetime) -> bool:
    """Does the form's field show ``moment``'s day or time already?"""
    from .event_form import days_meant

    value = str(item.value or "")
    return days_meant(value, moment.date()) == {moment.date()} if key.endswith("date") else cc.clocks_of(value) == [f"{moment:%H:%M}"]


_NUMBERS = re.compile(r"(?<!\d)(\d{1,2})[/.-](\d{1,2})[/.-]\d{4}(?!\d)")


def _windows_day_first() -> bool | None:
    """Does Windows write the day before the month in a short date, for this user? None when it does not say."""
    try:
        import ctypes

        value = ctypes.c_uint32(9)  # LOCALE_IDATE | LOCALE_RETURN_NUMBER: 0 month first, 1 day first, 2 year first
        if ctypes.WinDLL("kernel32").GetLocaleInfoEx(None, 0x21 | 0x20000000, ctypes.byref(value), 2):
            return {0: False, 1: True}.get(value.value)
    except Exception:  # noqa: BLE001 - not known
        pass
    return None


DAY_FIRST: Callable[[], bool | None] = _windows_day_first

# How the box with the day and the times, where it hides the form, is made to pass on what was put in it: what ends each field
# ("enter", "tab", "list": picked in the field's own list instead of written, "": nothing more), "+", and what shuts the box ("escape",
# "title": the focus to the form's title, "away": to the app's Calendar button, "button": the button that opened it). Each is judged
# by the form afterwards, and nothing is saved that does not read as asked. In the order they are tried; only ways that kept a
# time in the real Teams stand here (the fourth real run, 26 Dec 2026, of the real check's ``--move``). The three without a key did not.
WAYS: tuple[str, ...] = ("enter+escape", "tab+escape", "list+escape")
# What ends the field for the day in that box: "tab", "enter", or "list", the day picked in the small month. In the order they are
# tried. Each kept a day in the real Teams (the seventh real run, 26 Dec 2026). Enter also opens the small month over the box there
# (``shut_month``).
DAY_WAYS: tuple[str, ...] = ("tab", "list", "enter")

_LONG = re.compile(r"^(?:[ap]m|[صم]|h|hr|hrs|hours?|horas?|heures?|uur|uren|min|mins|minutes?|minutos?|minuten|minuut|ساعه|ساعات|دقيقه|دقائق)$")


def time_entry(item: Any) -> str:
    """The time ("20:00") that an entry of a list of times stands for: "8:00 PM", "8:30 PM (30 mins)". "" for anything else, a
    suggested time with its end and an event of the calendar among them."""
    if getattr(item, "role", "") not in ("row", "menuitem"):
        return ""
    name = normalize(str(getattr(item, "name", "") or ""))
    clocks = cc.clocks_of(name)
    return clocks[0] if len(clocks) == 1 and all(_LONG.match(w) for w in re.findall(r"[^\W\d_]+", name)) else ""


def _like(shown_text: str, was: datetime, now: datetime, is_date: bool, day_first: bool | None = None) -> str:
    """``now`` written the way the field shows ``was`` ("12/22/2026", "22-12-2026", "10:00 PM", "22:00"), or "" when
    that way is not known, or could be read as another day. ``day_first``: how the form writes "5/5/2027"."""
    ways: list[Callable[[datetime], str]]
    if is_date:
        ways = [lambda d, a=a, s=s, z=z: a.format(d=f"{d.day:0{z}}", m=f"{d.month:0{z}}", y=d.year).replace("/", s)
                for a in ("{m}/{d}/{y}", "{d}/{m}/{y}", "{y}/{m}/{d}")
                if day_first is None or not a.startswith("{m}/{d}" if day_first else "{d}/{m}") for s in "/-." for z in (1, 2)]
        ways += [lambda d, f=f: _long(d, f) for f in ("{wd}, {mon} {d}, {y}", "{mon} {d}, {y}", "{w}, {mo} {d}, {y}",
                                                      "{mo} {d}, {y}", "{w} {m}/{d}/{y}", "{w}, {m}/{d}/{y}")]
    else:
        ways = [lambda d, sep=sep, low=low, z=z: _twelve(d, sep, low, z) for sep in (" ", "\u202f", "") for low in (False, True)
                for z in (1, 2)]
        ways += [lambda d, z=z: f"{(d.hour + 11) % 12 + 1:0{z}}:{d.minute:02} {'ص' if d.hour < 12 else 'م'}" for z in (1, 2)]
        ways += [lambda d: f"{d:%H:%M}", lambda d: f"{d.hour}:{d.minute:02}"]
    text = shown_text.strip()
    fits = {way(now) for way in ways if way(was) == text}
    if not fits or len({_plain(f) for f in fits}) != 1:  # 01/02 and 1/2 are one day, 1/2 and 2/1 are not
        return ""
    short = not is_date and re.search(r"(?:[ap]m|[صم])$", text, re.I)  # "10:00 PM" goes with "9:00 AM", "22:00" with "09:00"
    return sorted(fits, key=len)[0 if short else -1]


def _plain(text: Any) -> str:
    """A field's text to compare: "09:00 AM" and "9:00 am" are the same."""
    return re.sub(r"\b0(\d)", r"\1", normalize(str(text or "")))


def _twelve(d: datetime, sep: str, low: bool, z: int) -> str:
    part = "AM" if d.hour < 12 else "PM"
    return f"{(d.hour + 11) % 12 + 1:0{z}}:{d.minute:02}{sep}{part.lower() if low else part}"


def _long(d: datetime, form: str) -> str:
    weekday, day, month, year = long_day(d.date()).split()
    return form.format(wd=weekday, w=weekday[:3], mon=month, mo=month[:3], d=day, m=d.month, y=year)


# --------------------------------------------------------------------------- which event


def _ask(question: str, why: str, data: dict[str, Any]) -> dict[str, Any]:
    return {"ask": question, "why": why, "data": data}


def _error(summary: str, error: str, **data: Any) -> dict[str, Any]:
    return {"error": error, "summary": summary, "data": data}


def _state(ctx: SkillContext) -> dict[str, Any]:
    got = ctx.opened_tabs.get(ASKED) if isinstance(ctx.opened_tabs, dict) else None
    return got if isinstance(got, dict) else {}


def _asked_about(ctx: SkillContext, title: str) -> dict[str, Any]:
    """The question asked last, when it was about an event of this name."""
    state = _state(ctx)
    return state if state and (cc.title_in(state["title"], title) or cc.title_in(title, state["title"])) else {}


def _remember_question(ctx: SkillContext, **state: Any) -> None:
    if isinstance(ctx.opened_tabs, dict):
        ctx.opened_tabs[ASKED] = {**state, "request": ctx.request, "at": time.monotonic()}


_ORDER = (_words("first|earlier|earliest", "الأول|الأولى", "primero|primera", "premier|première", "eerste"),
          _words("second", "الثاني|الثانية", "segundo|segunda", "deuxième|second|seconde", "tweede"),
          _words("third", "الثالث|الثالثة", "tercero|tercera", "troisième", "derde"))
_LAST = _words("last|later|latest", "الأخير|الأخيرة", "último|última", "dernier|dernière", "laatste")
_SAID_ALL = re.compile(r"\b(?:all|every|whole|entire|series|both|todos?|todas?|toda|serie|tous|toutes?|entiere?|alle(?:maal)?|"
                       r"hele|reeks)\b|كل|جميع|السلسله|كامل")
_SAID_THIS = re.compile(r"\b(?:this|that|only|just|one|single|today'?s?|tomorrow'?s?|solo|este|esta|ese|esa|hoy|ce|cet|cette|seulement|"
                        r"juste|deze|die|dit|dat|alleen|slechts)\b|هذا|هذه|هاد|هالحدث|هيدا|بس|فقط|الواحد|واحد")


def _answer(ctx: SkillContext, action: str, title: str, app: Any) -> dict[str, Any]:
    """The user's own answer to the question asked last ("the 10 pm one", "just this one", "yes"), read from the
    line Voxling heard, never from the model's arguments. {} when this call is not that answer, or is about another
    calendar than the question was; ``yes`` True only when the line names one choice and says no no."""
    state = _asked_about(ctx, title)
    if not state or state.get("action") != action or state["app"] != app:
        return {}
    heard, before = " ".join(ctx.request.split()), " ".join(str(state.get("request") or "").split())
    if heard == before:
        return {}  # the user has not answered yet
    if before and heard.startswith(before + " "):
        heard = heard[len(before):].strip()  # the live conversation puts the answer after the request it belongs to
    if isinstance(ctx.opened_tabs, dict):
        ctx.opened_tabs.pop(ASKED, None)
    from voxling.brain.live.answers import CHANGED, NO, YES, answer_kind

    said = normalize(heard)
    kind = answer_kind(heard, state.get("question", ""))
    out = {"options": state["options"], "chosen": None, "yes": False, "which": "", "guests": False}
    if kind == NO and not cc.clocks_of(said):
        return out
    if state["kind"] == "series":
        every, this = bool(_SAID_ALL.search(said)), bool(_SAID_THIS.search(said))
        if every != this:
            out.update(which="all" if every else "this", yes=True, chosen=state["options"][0],
                       guests=bool(state.get("guests")))
        return out
    if state["kind"] == "other_time":
        if kind == YES:
            out.update(yes=True, chosen=state["options"][0], guests=bool(state.get("guests")))
        return out
    options = state["options"]
    clocks = set(cc.clocks_of(said))
    if not clocks:
        try:
            when = parse_when(heard, events.NOW())
            clocks = {f"{when.start:%H:%M}", f"{when.start + timedelta(hours=12):%H:%M}"} if not when.sure else {
                f"{when.start:%H:%M}"}
        except (WhenError, ValueError):
            clocks = set()
    fits = [o for o in options if o["at"] in clocks]
    words = set(re.findall(r"[^\W\d_]+", said))
    if not fits:
        fits = [o for i, o in enumerate(options) if i < len(_ORDER) and words & _ORDER[i]]
        if not fits and words & _LAST:
            fits = [options[-1]]
    if len(fits) == 1 and kind not in (NO, CHANGED):
        out.update(yes=True, chosen=fits[0])
    elif len(fits) == 1:
        out.update(chosen=fits[0])
    return out


# What the user wants done with the event, in the words of the request (``normalize``d, without the event's name).
_SAY_DELETE = re.compile(
    r"\b(?:delet(?:e|ing)|remov(?:e|ing)|cancel(?:l?ing)?|eras(?:e|ing)|get rid of|take (?:it|that|this|the [\w ,]{1,40}?) off|"
    r"borr(?:a|ar|e|alo|ala)|elimin(?:a|ar|e|alo|ala)|cancel(?:a|ar|e|alo|ala)|quit(?:a|ar|e|alo|ala)|"
    r"supprim(?:e|er|ez)|efface(?:r|z)?|annul(?:e|er|ez)|enleve(?:r|z)?|retire(?:r|z)?|"
    r"verwijder(?:en)?|wis(?:sen)?|annule(?:er|ren)|schrap(?:pen)?)\b|"
    r"(?<!\w)(?:احذف|تحذف|امسح|تمسح|الغ|الغي|تلغي|شيل|تشيل|ازل|تزيل)(?:ه|ها|ي|لي)?(?!\w)")
_SAY_CHANGE = re.compile(
    r"\b(?:mov(?:e|ing)|reschedul(?:e|ing)|renam(?:e|ing)|postpon(?:e|ing)|chang(?:e|ing)|shift|push|bring forward|"
    r"muev(?:e|elo|ela)|mover(?:lo|la)?|cambi(?:a|ar|e|alo|ala)|renombr(?:a|ar|e|alo|ala)|aplaz(?:a|ar)|pospon(?:er)?|"
    r"deplace(?:r|z)?|renomme(?:r|z)?|reporte(?:r|z)?|decale(?:r|z)?|change(?:r|z)|modifie(?:r|z)?|"
    r"verplaats(?:en)?|verzet(?:ten)?|hernoem(?:en)?|wijzig(?:en)?|verander(?:en)?)\b|"
    r"(?<!\w)(?:انقل|تنقل|غير|تغير|اجل|تاجل|سمي|عدل|تعدل)(?:ه|ها|ي|لي)?(?!\w)")
_SAY_MAKE = re.compile(
    r"\b(?:make|making|create|creating|add|put|book|set|new|another|remind|invite|arrange|organi[sz]e|plan|block|"
    r"(?<!my )(?<!the )(?<!your )schedule|"
    r"crea(?:r|me|lo)?|anad(?:e|ir)|agreg(?:a|ar)|pon(?:er|me)?|nuev[oa]|program(?:a|ar)|"
    r"creer|creez|cree|ajoute(?:r|z)?|met(?:s|tre|tez)|nouve(?:au|l|lle)|planifie(?:r|z)?|"
    r"maak|maken|voeg|zet|nieuwe?|inplannen|boek)\b|"
    r"(?<!\w)(?:اعمل|سوي|انشئ|انشا|اضف|ضيف|حط|ضع|جديد|جديده|احجز|سجل)(?:ه|ها|ي|لي)?(?!\w)")
UNSAID = ("Nothing was done: the user's words are about deleting or changing an event, and this call does not say which. Call "
          f"{NAME} again with action=delete, action=change (with new_when or new_title), or action=make for a new event.")


@dataclass(frozen=True)
class _New:
    """The user's newest line that plainly asks for a new event, and what they said around it."""

    line: str = ""
    waits: bool = False  # something they said before it still waits for a deletion or a change
    answered: bool = False  # it is not the last thing they said: answers came after it ("the 25th", "yes")
    other: bool = False  # ... or lines that are no answers, and don't say what to do either
    done: bool = False  # ... and a call has run for it already


def _without(title: str, line: str) -> str:
    """The words of ``line`` without the event's own name: one called "Move house" says nothing about moving."""
    words, name = normalize(line), normalize(title)
    return re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", " , ", words) if name else words


def _says_change(line: str, title: str) -> bool:
    words = _without(title, line)
    return bool(_SAY_DELETE.search(words) or _SAY_CHANGE.search(words))


def _wants_new(args: dict[str, Any], opened: Any, lines: Any) -> _New:
    """The last line that says what to do, when that is a new event. "Friday the 25th" or "yes" answers a question about the
    line before it, so that one is looked at.

    "Delete the event in Teams", "and create it on Google" said in one go: both are to be done, so the deletion runs
    (``waits``). Once a call ran for the first, only the second is left."""
    lines = [" ".join(str(x).split()) for x in lines or ()]
    title = str(args.get("title") or "")
    other, at = False, len(lines) - 1
    while at >= 0 and not asks_new(lines[at], title):
        if _says_change(lines[at], title):
            return _New()
        other, at = other or not is_answer(lines[at], title), at - 1
    if at < 0:
        return _New()
    served = opened.get(SERVED) if isinstance(opened, dict) else None
    since = len(lines) - lines[::-1].index(served) if served in lines else 0
    answered = at < len(lines) - 1
    return _New(lines[at], any(_says_change(x, title) for x in lines[since:at]), answered, other, answered and at < since)


_SAME = re.compile(r"\b(?:same|mism[oa]s?|meme|(?:de|het)?zelfde)\b|(?<!\w)نفس")


def _elsewhere(args: dict[str, Any], opened: Any, lines: Any) -> bool:
    """Has a call run for the deletion or change they spoke of, and is what they said since about another calendar or "the
    same"? That may be the event to make there: the words before no longer say what a call without an action is to do."""
    lines = [" ".join(str(x).split()) for x in lines or ()]
    served, title = opened.get(SERVED) if isinstance(opened, dict) else None, str(args.get("title") or "")
    if served not in lines:
        return False
    later = [_without(title, x) for x in lines[len(lines) - lines[::-1].index(served):]]
    return any(_SAME.search(x) or events.named_in(x) for x in later) and not any(_says_change(x, "") for x in later)


def _asks_for_new(new: _New) -> str:
    """What a deletion or a change that the user's words speak against is told."""
    app, quoted = events.named_in(new.line), new.line[:300].replace('"', "'")
    where = f' and app="{app}"' if app else ""
    agreed = " If they agreed to a deletion or a change after that, make this same call once more." if new.answered else ""
    return (f'Nothing was deleted or changed, and the user was not asked: their newest words ask for a NEW event ("{quoted}"). '
            f'Call {NAME} again now with action="make", title and when from these words{where}. Tell them only what that call says.'
            f"{agreed}")


def serve(opened: Any, lines: Any) -> None:
    """A call runs for what the user said up to now: a deletion, a change or a new event. What they say from here on is new."""
    if lines and isinstance(opened, dict):
        opened[SERVED] = " ".join(str(lines[-1]).split())


def _made_for(args: dict[str, Any], request: str, opened: Any) -> bool:
    """Is this the event that was made for this very request? Voxling looked at it, and it is not quite what they asked for:
    it is put right, and no second one is made (review of 31 Dec 2026)."""
    made = opened.get(cc.MADE_KEY) if isinstance(opened, dict) else None
    title = str(args.get("title") or "")
    return (isinstance(made, dict) and bool(request) and made.get("request") == request and bool(title)
            and cc.title_in(str(made.get("title") or ""), title))


def settle_action(args: dict[str, Any], request: str, opened: Any = None, lines: Any = ()) -> tuple[dict[str, Any], str]:
    """What the call is to do, held against the user's own words: the call with its action, or what to tell the model
    instead of running it. ``lines``: what they said for this request, line by line, the newest last.

    A deletion or a change never runs when the last thing they asked for is plainly a new event (``_wants_new``): on 23 Dec "I
    want a dummy event on my Gmail calendar" came as a deletion. When only answers came after it, one of them may be a yes to
    a deletion, so it is held up once and then left to the user's approval. A call without an action: ``_which_action``."""
    new = _wants_new(args, opened, lines)
    clear = bool(new.line) and not (new.other or new.done)
    if clear and not (args.get("action") or args.get("new_when") or args.get("new_title")):
        return args, UNSAID if new.waits else ""  # never a deletion: it may be the event that was asked for just now
    if args.get("action") == "change" and _made_for(args, request, opened):
        return args, ""
    args, unsaid = _which_action(args, request, opened, sure=not (new.line or _elsewhere(args, opened, lines)))
    if args.get("action") in ("delete", "change"):
        newest = " ".join(str(lines[-1]).split()) if lines else ""
        if clear and not new.waits and (not new.answered or isinstance(opened, dict) and opened.get(HELD) != newest):
            if isinstance(opened, dict):
                opened[HELD] = newest
            log.info("%s: %s was called, and the user asked for a new event last: not done", NAME, args["action"])
            return args, _asks_for_new(new)
        serve(opened, lines)
    elif unsaid:
        log.info("%s: the call does not say whether to make, delete or change", NAME)
    return args, unsaid


def _which_action(args: dict[str, Any], request: str, opened: Any, *, sure: bool = True) -> tuple[dict[str, Any], str]:
    """A call without ``action`` means a new event only when the user's words don't say otherwise: "Delete the dummy
    event" came without it and would have made a second one (22 Dec). The call with its action, and what to tell the
    model when the words leave it open. A deletion still asks the user. ``sure`` False: they said more after the
    words about deleting, so those don't settle it."""
    if args.get("action"):
        return args, ""
    if args.get("new_when") or args.get("new_title") or args.get("remove_guests") or args.get("show"):
        return {**args, "action": "change"}, ""
    title = " ".join(str(args.get("title") or "").split())
    made = opened.get(cc.MADE_KEY) if isinstance(opened, dict) else None
    if args.get("attendees") and isinstance(made, dict) and cc.title_in(str(made.get("title") or ""), title) \
            and says_guests(_without(title, request)) and not asks_new(request, title):
        return {**args, "action": "change"}, ""  # a guest for the event that was made a moment ago, not a second event
    asked = opened.get(ASKED) if isinstance(opened, dict) else None
    if isinstance(asked, dict) and title and (cc.title_in(asked["title"], title) or cc.title_in(title, asked["title"])):
        return {**args, "action": asked["action"]}, ""  # the answer to its own question
    words = _without(title, request)
    delete, change = bool(_SAY_DELETE.search(words)), bool(_SAY_CHANGE.search(words))
    if not delete and not change:
        return args, ""
    if sure and delete and not change and not _SAY_MAKE.search(words):
        return {**args, "action": "delete"}, ""
    return args, UNSAID


def _new_time(args: dict[str, Any], old: datetime) -> tuple[datetime, int]:
    """The new start in the user's words (a day without a time keeps the time, a time without a day keeps the day),
    and the new length in minutes when they gave an end (0 = as it was)."""
    words = str(args.get("new_when") or "").strip()
    if not words:
        return old, 0
    now = events.NOW()
    try:
        when = parse_when(words, now)
    except (WhenError, ValueError):
        if _BY_SO_MUCH.search(normalize(words)):  # "30 minutes longer" is no length, and names no day
            raise
        length = _only_length(words, old, now)
        if length:
            return old, length
        day = cc._day_only(words, now)
        if day is None:
            raise
        return datetime.combine(day, old.time()), 0
    minutes = int((when.end - when.start).total_seconds() // 60) if when.said_length else 0
    return datetime.combine(old.date(), when.start.time()) if _only_clock(words) else when.start, minutes


_BY_SO_MUCH = re.compile(r"\b(?:longer|shorter|more|less|extra|later|earlier|mas|menos|plus|moins|langer|korter|meer|minder)\b|"
                         r"(?<!\w)(?:اطول|اقصر|اكثر|اقل|زياده|اضافيه)(?!\w)")


def _only_length(words: str, old: datetime, now: datetime) -> int:
    """The minutes in words that say how long and nothing else ("an hour long", "for 90 minutes"), else 0."""
    try:
        when = parse_when(f"{old:%Y-%m-%d %H:%M} {words}", now)
    except (WhenError, ValueError):
        return 0
    return int((when.end - when.start).total_seconds() // 60) if when.said_length and when.start == old else 0


def _only_clock(words: str) -> bool:
    """Do the words say a time and no day ("at 5 pm")? Read just after midnight and just before the next one: such
    words follow the day they are read on and keep their time ("tomorrow at 5" and "Friday" name a day, "in 2 hours"
    changes its time)."""
    try:
        a = parse_when(words, datetime(2027, 3, 3, 0, 1)).start
        b = parse_when(words, datetime(2027, 3, 3, 23, 58)).start
    except (WhenError, ValueError):
        return False
    return a.date() != b.date() and a.time() == b.time()


def _old_time(args: dict[str, Any], ctx: SkillContext, want: tuple[str, date, str], app: Any) -> tuple[str, list[date], str]:
    """(title, days to look on, "HH:MM" or "") of the event as it is now. "Move it to tomorrow at 9": the words the
    user said name the new time only, and the event's own time was filled in from them (``SkillRunner``); then the
    event made last in that calendar, today and the new day are looked at, at any time."""
    title, day, at = want
    words = str(args.get("new_when") or "").strip()
    try:
        new = parse_when(words, events.NOW()).start if words and at else None
    except (WhenError, ValueError):
        new = None
    clock = new is not None and _only_clock(words)
    if new is None or f"{new:%H:%M}" != at or not (clock or day == new.date()):
        return title, [day], at
    made = cc._made(ctx)
    if made and made["app"] == app and cc.title_in(made["title"], title):
        return made["title"], [made["start"].date()], f"{made['start']:%H:%M}"
    today = events.NOW().date()
    return title, list(dict.fromkeys([day, today] if clock else [today, day])), ""


async def prepare(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    """Before any question: find the event and what deleting or changing it means. ``args[PLAN]`` says what to do, what
    to ask, or why it can't be done. Nothing is changed here."""
    action = str(args.get("action") or "make")
    if action not in ("delete", "change") or ctx.mode not in ("background", "drive"):
        return args
    try:
        plan = await _plan(action, args, ctx)
    except (WhenError, ValueError) as exc:
        plan = _error(f"{exc} Nothing was changed. Give new_when with the user's own words for the new day and time.",
                      NO_NEW_TIME, reason="when")
    return {**args, PLAN: plan}


def tidy(args: dict[str, Any]) -> dict[str, Any]:
    """The skill's own ``normalize``: "open" is a change that changes nothing and shows the event."""
    if str(args.get("action") or "").strip().lower() in ("open", "show", "view"):
        args["action"], args["show"] = "change", True
    return args


def unclear_address(ctx: SkillContext, said: list[str], nothing: str = "Nothing was changed") -> dict[str, Any]:
    """An address that could not be read: the user is asked to spell or type it, once. The second time they are told."""
    heard = " ".join(str(getattr(ctx, "request", "") or "").split())
    was = ctx.opened_tabs.get(SPELLED) if isinstance(ctx.opened_tabs, dict) else None
    again = isinstance(was, tuple) and was[0] != heard and time.monotonic() - was[1] <= SPELLED_S
    if isinstance(ctx.opened_tabs, dict):
        ctx.opened_tabs[SPELLED] = (heard, time.monotonic())
        if again:
            del ctx.opened_tabs[SPELLED]  # told once: the next address that can't be read is asked for again
    shown_ = ", ".join(f'"{x[:80]}"' for x in said[:3])
    log.info("%s: %d address(es) could not be read: %s", NAME, len(said), "told" if again else "asking")
    if again:
        return _error(f"{nothing}: {shown_} is still not an email address that Voxling can read. Do not ask again: tell the user that "
                      "Voxling did not catch the address, and that they can type it in Voxling's window. Never guess one.",
                      spoken_address.NOT_CAUGHT, reason="address", unclear=len(said))
    question = spoken_address.ASK
    return _error(f"{nothing} yet: {shown_} is not an email address that Voxling can read. Ask the user exactly this, once: \"{question}\" "
                  f"Then call {NAME} again with the address as they spell or type it. Never guess an address.", question,
                  reason="address", unclear=len(said), ask_user=True, question=question)


def _more(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    """What a change is to do beside a new name and a new time: guests to add or remove, a place, a description, or only
    showing the event. An address that can't be read is an error plan (``unclear_address``)."""
    from . import guests

    # Who is added: each by one address, as it was said or from the user's own people list; a name nobody knows yet is
    # looked up in the calendar or asked for on the guest card (``guests``). Who is taken out: an address, or the one
    # person in the people list whom the name fits; anything else is asked for (``unclear_address``).
    people = guests.resolve(args.get("attendees"), lines=guests.said_lines(ctx))
    remove, worse = guests.to_remove(args.get("remove_guests"))
    if worse:
        return unclear_address(ctx, worse)
    add = [g.address for g in people if g.address]
    if (add or remove) and isinstance(ctx.opened_tabs, dict):
        ctx.opened_tabs.pop(SPELLED, None)  # every address was read: the next one that is not is asked for again
    out: dict[str, Any] = {}
    if people:
        # A new guest is someone else's calendar, and an address that was spoken can be off by a letter: every one is asked
        # about, with the address in the question (``risk``). "Without an email" only chooses Google's "Don't send".
        out.update(add=add, email=not says_no_email(ctx.request), **{guests.KEY: [g.to_dict() for g in people]})
    if remove:
        out["remove"] = [a for a in remove if not any(spoken_address.same(a, b) for b in add)]
    place, details = " ".join(str(args.get("location") or "").split())[:300], str(args.get("details") or "").strip()[:events.MAX_DETAILS]
    if place:
        out["new_place"] = place
    if details:
        out["new_details"] = details
    if args.get("show"):
        out["show"] = True
    return out


def _more_of(plan: dict[str, Any]) -> bool:
    return bool(plan.get("add") or plan.get("invitees") or plan.get("remove") or plan.get("new_place") is not None
                or plan.get("new_details") is not None)


async def _plan(action: str, args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    title = " ".join(str(args.get("title") or "").split())[:events.MAX_TITLE]
    want = cc.target(args, ctx)
    app = _calendar_of(args, ctx, want[0] if want is not None else title)
    told = _answer(ctx, action, title, app)
    more = _more(args, ctx) if action == "change" else {}
    if "error" in more:
        return more
    if want is None and not told:
        return _error("Which event? Give title and when (the user's own words for its day and time). Nothing was "
                      "changed.", cc.NO_EVENT, reason="event")
    if told and told["chosen"]:
        title, days, at = told["chosen"]["title"], [date.fromisoformat(told["chosen"]["day"])], told["chosen"]["at"]
    elif want is not None:
        title, days, at = _old_time(args, ctx, want, app) if action == "change" else (want[0], [want[1]], want[2])
    else:
        first = told["options"][0]
        title, days, at = first["title"], [date.fromisoformat(first["day"])], ""
    which = told.get("which") or {"this": "this", "all": "all"}.get(str(args.get("series") or ""), "")
    if action == "change" and which == "all" and not told.get("which") and not _SAID_ALL.search(normalize(ctx.request)):
        which = ""  # changing asks no other question, so all of a series is the user's word, not the model's
    base = {"action": action, "app": app, "title": title, "day": days[0].isoformat(), "at": at, "which": which,
            "yes": bool(told.get("yes")), "tell": bool((told.get("chosen") or {}).get("tell"))}
    if action == "change" and not (args.get("new_when") or args.get("new_title") or more):
        return _error("Say what changes: new_when (the new day and time in the user's own words), new_title, attendees (the "
                      "guests to add), remove_guests, location or details; or action open to show it. Nothing was changed.",
                      NOT_CHANGED, reason="nothing_to_change")
    if isinstance(app, tuple):
        question = fmt("Which calendar is \"{title}\" in: {calendars}?", title=title,
                       calendars=", ".join(events.LABELS[a] for a in app))
        return _ask(question, "more than one calendar is open; call again with app: " + " or ".join(app), {})
    tab: tuple[str, ...] = ()
    if app == "google" and more.get("invitees"):
        from . import guests

        # A name that is in nobody's list yet: Google Calendar's own suggestions, on a blank page of its own that is closed
        # again. Before the event is looked for, so that its calendar is in front again for the look.
        # In the browser the change itself will work in (``google_calendar.plan``): the one that has the calendar open,
        # else the one the request's choice of browser gives.
        people, looked = await guests.lookup(guests.of(more), args, ctx, browser=await guests.calendar_browser(args, ctx, NAME))
        more.update(add=[g.address for g in people if g.address], invitees=[g.to_dict() for g in people])
        tab = guests.tab_note(looked)  # its blank page could not be closed again: said on the card
    plan: dict[str, Any] = {}
    for day in days:
        base["day"] = day.isoformat()
        if app == "google":
            from . import google_calendar

            # ... with what is to change: when the event can't be read there, the job that goes on says it.
            wish = {**more, **{k: " ".join(str(args.get(k) or "").split())[:events.MAX_TITLE] for k in ("new_title", "new_when")
                              if str(args.get(k) or "").strip()}}
            plan = await google_calendar.plan({**base, **wish}, args, ctx)
        else:
            plan = await _by_name(_outlook_plan if app == "outlook" else _window_plan, base, ctx.request)
        if not ("error" in plan and plan["data"].get("found") is False):
            break
    if action == "delete" and plan.get("data", {}).get("found") is False:
        done = _pressed_before(ctx, title, days, at, app)
        if done:
            return {**done, "yes": True, "done": True}
    made = cc._made(ctx)
    if plan.get("data", {}).get("found") is False and made and made["app"] != app and cc.title_in(made["title"], title):
        plan["summary"] += (f" Voxling made an event of that name in {events.LABELS.get(made['app'], 'another calendar')}: ask "
                            f"the user whether they mean that one, and only after their yes call again with app=\"{made['app']}\".")
    if "ask" in plan or "error" in plan:
        return _keep(plan, base, ctx)
    if plan["series"] and not plan["which"]:
        question = fmt("\"{title}\" repeats. Only the one on {day}, or all of them?", title=plan["title"],
                       day=shown(_start(plan)))
        guests = plan["guests"] and action == "delete"
        if guests:
            question = join(_told(plan), question)
        return _keep({**_ask(question, "it is a repeating event", {}), "kind": "series", "options": [_option(plan)],
                      "guests": guests}, base, ctx)
    if told.get("guests"):
        plan["guests"] = True
    elif plan["guests"]:
        plan["yes"] = False  # the question they answered did not say that other people would be told
    if action == "change":
        start, minutes = _new_time(args, _start(plan))
        if start < events.NOW() and args.get("new_when") and start != _start(plan):
            return _error(f"{start:%Y-%m-%d %H:%M} has already passed. Nothing was changed: ask the user which day and "
                          "time they mean.", NO_NEW_TIME, reason="when")
        plan.update(new_start=start.isoformat(), new_minutes=minutes, new_title=" ".join(
            str(args.get("new_title") or "").split())[:events.MAX_TITLE] or plan["title"], **more)
        if plan.get("invitees") and plan["app"] == "google":
            from . import guests

            # The guest card that goes with the question (``risk``): who they are, and whether an invitation is emailed.
            google = plan["app"] == "google"
            notice = (guests.STAYS_OPEN,) if not google else (NO_INVITE,) if not plan.get("email") else \
                (events.INVITES, ALSO_TOLD) if plan.get("guests") else (events.INVITES,)
            guests.log_found(guests.of(plan), "a change")
            plan.update(guests.found(guests.of(plan), emails=bool(plan.get("email")) if google else None, notice=(*notice, *tab),
                                     scope=guests.scope(ctx, plan)))
        if plan.get("invitees") and plan["app"] in TEAMS:
            from . import teams_guests

            return teams_guests.planned(plan, ctx)
        if _more_of(plan) and plan["app"] != "google":
            # Teams (without a new guest) and Outlook: its name and time are changed all the same, as before guests, place and description
            # came to this skill (a move that also named a place was refused whole, 24 Dec 2026).
            label = events.LABELS.get(plan["app"], "the calendar")
            left = {k: plan.pop(k) for k in LEFT_KEYS if k in plan}
            if plan.get("invitees"):
                # A new guest for an event in Outlook: this skill can't add one there, and a screen job never
                # types a guest in (``core.guest_field``). So no card is shown for it: it is said as not done.
                left["invitees"] = plan.pop("invitees")
            if _unchanged(plan) and not plan.get("show"):
                if not plan.get("invitees"):
                    return _error(_only_left(plan, left, label), NOT_CHANGED, app=plan["app"], found=True, reason="not_built")
                plan["only_left"] = True  # its guests are asked about first, on the card; ``run`` says the rest
            plan["left"] = left
    return plan


def _only_left(plan: dict[str, Any], left: dict[str, Any], label: str) -> str:
    """Teams and Outlook, and nothing but guests, a place or a description to change: said, with how the job goes on."""
    return (f"Nothing was changed: {_what(plan)} is there in {label}, but Voxling's calendar skill changes {_only_google(plan)}. "
            f"{_by_screen({**plan, **left}, label)}")


LEFT_KEYS = ("add", "email", "remove", "new_place", "new_details")
TEAMS = ("teams", "teams_web")  # where a guest can be added to an event that is there (``teams_guests``)
ONLY_GOOGLE = "guests, the place and the description only in Google Calendar so far"
ONLY_GOOGLE_TEAMS = "the place and the description, and takes a guest out, only in Google Calendar so far"


def _only_google(plan: dict[str, Any]) -> str:
    return ONLY_GOOGLE_TEAMS if plan["app"] in TEAMS else ONLY_GOOGLE


def _unchanged(plan: dict[str, Any]) -> bool:
    """Does the plan leave the event's name, start and length as they are?"""
    longer = plan.get("new_minutes") and plan["new_minutes"] != plan["minutes"]
    return datetime.fromisoformat(plan["new_start"]) == _start(plan) and plan["new_title"] == plan["title"] and not longer


def _with_left(out: SkillResult, plan: dict[str, Any]) -> SkillResult:
    """Teams and Outlook: what the skill did not change there (``plan["left"]``) is said, with how the job goes on."""
    from dataclasses import replace

    if out.data.get("ask_user"):
        return out  # a question first: what is left is said with the answer to it
    left, label = plan["left"], events.LABELS.get(plan["app"], "the calendar")
    added = "add" in plan  # Teams: the new guests were this skill's own part, and the result says what came of them
    names = [name for name, keys in (("guests to take out" if added else "guests", ("add", "remove", "invitees")), ("place", ("new_place",)), ("description", ("new_details",)))
             if any(k in left for k in keys)]
    more = f" NOT done: its {' and '.join(names)}. Voxling's calendar skill changes {_only_google(plan)}: tell the user that this part is not done."
    now = None
    if out.ok and plan["app"] in TEAMS and "add" not in plan and out.data.get("sent") is not False and "sent" in out.data:
        more += " Do NOT go on with a screen job for it: other people are in the event, and Teams would tell them of that too."
    elif out.ok and out.data.get("saved"):  # it is under its new name and time now
        start = datetime.fromisoformat(plan["new_start"])
        now = {**plan, "title": plan["new_title"], "day": start.date().isoformat(), "at": f"{start:%H:%M}"}
    elif out.ok and out.data.get("shown"):
        now = plan
    if now is not None:
        now = {k: v for k, v in now.items() if k not in ("add", "invitees")}
        more += " " + _by_screen({**now, **left}, label)
    return replace(out, summary=out.summary + more, data={**out.data, "not_done": names})


async def _by_name(find: Callable[[dict[str, Any]], Any], base: dict[str, Any], request: str) -> dict[str, Any]:
    """The event under the names it can have (``cc.likely_names``): for "delete the dummy event", the call says "dummy"
    as often as "dummy event". What is told when none is there is about the name the call gave."""
    tried: list[tuple[str, dict[str, Any]]] = []
    for name in cc.likely_names(base["title"], request):
        plan = await find({**base, "title": name})
        if "error" not in plan or plan["data"].get("found") is True:
            return plan
        tried.append((name, plan))
    unread = [p for p in tried if p[1]["data"].get("found") is not False]  # "not there" is only true of every name
    return next((p for name, p in unread or tried if name == base["title"]), (unread or tried)[0][1])


def _remember_press(ctx: SkillContext, plan: dict[str, Any]) -> None:
    if isinstance(ctx.opened_tabs, dict):
        ctx.opened_tabs[PRESSED] = {"plan": plan, "at": time.monotonic()}


def _forget_press(ctx: SkillContext, plan: dict[str, Any]) -> None:
    """This event is known to be gone now; what was pressed for one in another calendar stays open."""
    was = _pressed(ctx)
    if was and was["app"] == plan["app"] and normalize(was["title"]) == normalize(plan["title"]):
        ctx.opened_tabs.pop(PRESSED, None)


def _pressed(ctx: SkillContext) -> dict[str, Any]:
    """The plan of a deletion a moment ago whose Delete was pressed, but not seen to work."""
    was = ctx.opened_tabs.get(PRESSED) if isinstance(ctx.opened_tabs, dict) else None
    return was["plan"] if isinstance(was, dict) and time.monotonic() - was["at"] <= consent.YES_S else {}


def _pressed_before(ctx: SkillContext, title: str, days: list[date], at: str, app: Any) -> dict[str, Any]:
    """``_pressed``, when it is this very event in this very calendar. It is not there now, so it was deleted: "there is no
    such event" would be a false failure. The same name, day and time in another calendar is another event (23 Dec 2026: one
    deleted in Teams made Voxling say so of Google Calendar, where it had never been). Teams and Teams in the browser, or
    Outlook and Outlook on the web, can be two accounts, so they count as two."""
    plan = _pressed(ctx)
    if not plan or plan["app"] != app:
        return {}
    same = cc.title_in(plan["title"], title) or cc.title_in(title, plan["title"])
    return plan if same and date.fromisoformat(plan["day"]) in days and at in ("", plan["at"]) else {}


def _calendar_of(args: dict[str, Any], ctx: SkillContext, title: str) -> str | tuple[str, ...]:
    """The calendar the user means: the one named (in their newest words that name one), the one Voxling's open question is
    about, else the one in front, else the one it pressed Delete in a moment ago or made the event in, else the one that is
    open. Several open and none of that: all of them, to ask."""
    asked = str(args.get("app") or "auto")
    if asked in events.APPS and asked != "auto":
        return asked
    named = events.named_last(getattr(ctx, "lines", ()), ctx.request, title)
    if named:
        return named
    open_question = _asked_about(ctx, title)
    if open_question and time.monotonic() - open_question["at"] <= consent.YES_S:
        return open_question["app"]
    try:
        front = events._front_calendar(events.FRONT())[0]
    except Exception:  # noqa: BLE001 - no window information
        front = ""
    if front:
        return front
    pressed = _pressed(ctx)
    if pressed and (cc.title_in(pressed["title"], title) or cc.title_in(title, pressed["title"])):
        return str(pressed["app"])
    made = cc._made(ctx)
    if made and cc.title_in(made["title"], title):
        return str(made["app"])
    from .google_calendar import is_calendar_title

    shown = dict.fromkeys(app for w in events.browsers.WINDOWS() for app in [events._front_calendar(w)[0]]
                          if app and (app != "google" or is_calendar_title(w.title)))  # an open Gmail is no calendar
    return tuple(shown) if len(shown) > 1 else next(iter(shown), "outlook" if events._outlook_desktop() else "")


def _option(plan: dict[str, Any], at: str = "") -> dict[str, Any]:
    out = {"title": plan["title"], "day": plan["day"], "at": at or plan["at"]}
    return {**out, "tell": True} if plan.get("tell") else out


def _keep(plan: dict[str, Any], base: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    if "ask" in plan and "kind" in plan:
        _remember_question(ctx, action=base["action"], app=base["app"], title=base["title"], kind=plan["kind"], options=plan["options"],
                           question=str(plan["ask"]), guests=bool(plan.get("guests")))
        plan["data"] = {"app": base["app"], "title": base["title"], **plan["data"]}
    return plan


def _start(plan: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(f"{plan['day']} {plan['at']}")


def _day(d: date) -> str:
    """"Tuesday 22 December 2026", in the interface's language where it is shown."""
    # tr: a full date, such as "Friday 1 January 2027"
    return fmt("{weekday} {day} {month} {year}", weekday=marked(WEEKDAYS_EN[d.weekday()]), day=d.day,
               month=marked(MONTHS_EN[d.month - 1]), year=d.year)


def _choose(base: dict[str, Any], starts: list[str], day: date) -> dict[str, Any]:
    """Several events fit: ask which."""
    question = fmt("There are {n} events called \"{title}\" on {day}, at {times}. Which one do you mean?",
                   n=len(starts), title=base["title"], day=_day(day), times=", ".join(starts))
    return {**_ask(question, f"{len(starts)} events fit", {"times": starts}), "kind": "which",
            "options": [_option(base, at) for at in starts]}


def _other_time(base: dict[str, Any], start: str, day: date) -> dict[str, Any]:
    question = fmt("\"{title}\" on {day} is at {time}, not {asked}. Is that the one?", title=base["title"],
                   day=_day(day), time=start, asked=base["at"])
    return {**_ask(question, "the event is at another time", {"other_start": start}), "kind": "other_time",
            "options": [_option(base, start)]}


# --------------------------------------------------------------------------- Teams and Outlook windows


def _page_only(app: str, window: Any) -> bool:
    return app in ("teams_web", "outlook_web") and \
        str(getattr(window, "app", "")).lower() in events.browsers.WINDOW_APPS


async def _in_window(work: Callable[[Any, threading.Event], Any], make: Callable[[], Any] | None = None) -> Any:
    """Run ``work`` with the window's hands on a thread; the user's stop ends it."""
    stop = threading.Event()

    def run() -> Any:
        hands = (make or HANDS)()
        try:
            return work(hands, stop)
        finally:
            try:
                hands.close()
            except Exception:  # noqa: BLE001
                pass

    try:
        return await asyncio.to_thread(run)
    except asyncio.CancelledError:
        stop.set()
        raise


async def _window_plan(base: dict[str, Any]) -> dict[str, Any]:
    app, title, day, at = base["app"], base["title"], date.fromisoformat(base["day"]), base["at"]
    label = events.LABELS.get(app, "the calendar")
    windows = await asyncio.to_thread(cc._windows, app) if app else []
    if not windows:
        which = f"{label} is not open" if app else "no calendar Voxling can read is open"
        return _error(f"Nothing was changed: {which}. Open it (apps.open), then call {NAME} again with the same "
                      "arguments.", cc.NOT_READ, app=app)
    window = next((w for w in windows if cc._allowed(w)), None)
    if window is None:
        return _error(f"Nothing was changed: the user's settings do not let Voxling look at {label}.", cc.NOT_ALLOWED,
                      app=app)
    page_only = _page_only(app, window)

    def work(hands: Any, stop: threading.Event) -> dict[str, Any]:
        hands.front(window.hwnd)
        got = cc.look(hands, window.hwnd, title, day, at, page_only=page_only, stop=stop)
        what = f'"{title}" on {long_day(day)}' + (f" at {at}" if at else "")
        if got.state == "absent":
            return _error(f"Not there, so nothing was changed: {what} is not on the calendar in {label} "
                          f"({cc.seen_text(got, title, day)}). Tell the user.", GONE, app=app, found=False)
        if got.state == "other_time" and got.match is not None:
            starts = _starts(hands, window.hwnd, page_only, title, day)
            return _choose(base, starts, day) if len(starts) > 1 else _other_time(base, got.match.time, day)
        if got.state != "found" or got.match is None:
            return _error(f"Nothing was changed: {got.why}. {_by_screen(base, label)}", cc.NOT_READ, app=app)
        start, name = got.match.time, got.match.item.name
        if not at:
            starts = _starts(hands, window.hwnd, page_only, title, day)
            if len(starts) > 1:
                return _choose(base, starts, day)
            start = starts[0] if starts else start
        spelled = re.search(re.escape(title), name, re.I)
        plan = {**base, "at": start, "copies": got.match.copies, "hwnd": window.hwnd, "page_only": page_only,
                "exe": str(getattr(window, "app", "") or ""),
                "minutes": _minutes(name, title), "title": spelled.group(0) if spelled else title,  # as it is there
                "guests": False, "invited": False, "series": False}
        try:
            event = _Window(hands, window.hwnd, plan, page_only, stop)
            event.read()
            name = getattr(event.entry(), "name", name)
            plan["minutes"] = _minutes(name, title)
            facts = event.facts(event.open())
            plan.update(guests=facts.guests, invited=facts.invited, series=facts.series)
        except Stuck as exc:
            log.info("%s: the event did not open for a look (%s)", NAME, type(exc).__name__)
            plan.update(series=bool(_SERIES.search(normalize(name).replace(normalize(title), " "))))
        return plan

    return await _in_window(work)


def _starts(hands: Any, hwnd: int, page_only: bool, title: str, day: date) -> list[str]:
    """The start times of every event with exactly that name on that day."""
    page = hands.page(hwnd, page_only)
    view = cc.view_of(page, events.NOW().date())
    if view is None:
        return []
    named = [i for i in page.items if cc.title_in(i.name, title) == "exact"]
    # The entries themselves, not a text that lists the day's events in one line.
    named = [i for i in named if i.role in ("button", "row", "link", "checkbox", "cell")] or named
    out = set()
    for item in named:
        for at in cc.clocks_of(normalize(item.name).replace(normalize(title), " ", 1))[:1]:
            found = cc.find_entry(_only(page, item), view, title, day, at)
            if found is not None and found.kind == "found":
                out.add(at)
    return sorted(out)


def _only(page: Any, item: Any) -> Any:
    """The page with ``item`` as its only entry (its date headings stay)."""
    from dataclasses import replace

    keep = [i for i in page.items if i is item or not cc.is_entry(i)]
    return replace(page, items=keep)


def _minutes(name: str, title: str) -> int:
    clocks = cc.clocks_of(normalize(name).replace(normalize(title), " ", 1))
    if len(clocks) < 2:
        return 0
    a, b = (int(c[:2]) * 60 + int(c[3:]) for c in clocks[:2])
    return (b - a) % 1440


def _steps(plan: dict[str, Any], done: dict[str, list[str]] | None = None) -> str:
    """What is still to do on the event's own page, step by step, for the screen worker. ``done``: what the skill did there
    before it got stuck (``google_calendar.Edited.done``)."""
    done = done or {}
    old = _start(plan) if plan.get("at") else None
    new = datetime.fromisoformat(plan["new_start"]) if plan.get("new_start") else None
    steps = []
    if plan.get("new_title", plan["title"]) != plan["title"]:
        steps.append(f"set its title to '{plan['new_title']}'")
    if new is not None and old is not None and new != old:
        steps.append(f"set its start to {shown(new)} (the day in its date field, the time in its start time field)")
    if plan.get("new_place") is not None:
        steps.append(f"set its location field to '{plan['new_place']}'")
    if plan.get("new_details") is not None:
        steps.append(f"set its description to '{plan['new_details'][:300]}'")
    google = plan.get("app", "google") == "google"
    for address in plan.get("remove") or ():
        if address not in [*(done.get("removed") or ()), *(done.get("absent") or ())]:
            steps.append(f"remove the guest {address} (point at their row under Guests and click its X, 'Remove')" if google else
                         f"take {address} out of its attendees (the X or Remove beside exactly that address)")
    # Adding a guest is never a step of a screen job: until the fifth review of 25 Dec 2026 it was ("click the guests
    # field, type the address ..."), also for a guest no card had been pressed for. Now the gate refuses that typing
    # (``core.guest_field``), and ``_by_screen`` says who was not added.
    return "; ".join(steps)


def _last_step(plan: dict[str, Any], asked: bool = True) -> str:
    """How a screen job ends a change of guests, place or description. It is never told to send anything: an email to
    other people goes by the skill itself after the user's yes to its own question, or by the user's own hand.
    ``asked``: False when the skill gave up before its own question about a new guest was put to the user: then the job
    saves nothing, since Google Calendar puts the event on that person's calendar with or without an email."""
    people = bool(plan.get("add") or plan.get("remove"))
    if plan.get("add") and not asked and plan.get("app", "google") == "google":
        return ("Do NOT press Save, and do not answer any question of the calendar: stop with the event's page open, and "
                "tell the user that the new guest is on it for them to check, and that they press Save themselves.")
    if plan.get("app", "google") != "google":
        if people:
            return ("Do NOT press Save, Send or Send update: stop with its form open, and tell the user to check the attendees "
                    "and to send it themselves.")
        return ("Then click Save once. When its button says Send or Send update instead (other people are in it), do NOT press "
                "it: stop, and tell the user that its form is open for them.")
    if (plan.get("add") and plan.get("email")) or plan.get("tell"):
        return ("Then click Save once. When the calendar asks about emailing the guests, do NOT answer it: stop there, and tell "
                "the user that Google Calendar's question about the email is open for them to answer.")
    return ("Then click Save once; if the calendar asks about emailing the guests, click Don't send. Stop when the calendar "
            "shows the event again.")


def _by_screen(plan: dict[str, Any], label: str, *, allowed: bool = False, stands: str = "",
               done: dict[str, list[str]] | None = None, asked: bool = True) -> str:
    """How the job goes on with the screen worker, for the model: the event, what is still to do, and where its page stands.
    ``asked``: see ``_last_step``. A job with nothing in it is never handed over: until the review of 24 Dec 2026 a new
    guest for an event whose card did not open went on as "Change the event ... in the calendar in Google Calendar: ."."""
    when = f"{long_day(date.fromisoformat(plan['day']))}" + (f" at {plan['at']}" if plan["at"] else "")
    # A guest is never handed to a screen job. The ones this skill put on the page itself, after the Yes button of their
    # card, stay in the plan (the job's last step depends on them); the others are said as not added.
    put = [a for a in plan.get("add") or () if a in [*((done or {}).get("added") or ()), *((done or {}).get("there") or ())]]
    missed = [a for a in plan.get("add") or () if a not in put]
    missed += [str(g.get("said") or "")[:60] for g in plan.get("invitees") or () if not g.get("address") and g.get("said")]
    if "add" in plan or "invitees" in plan:
        plan = {**plan, "add": put, "invitees": []}
    not_added = (f" NOT added: {', '.join(missed)}. A screen job never adds a guest (Voxling refuses to type one on a "
                 "calendar's page): tell the user that this guest is not on the event, and that they can add them on its "
                 "page themselves." if missed else "")
    nothing = "Do not go on with a screen job for this: tell the user what happened." + not_added
    if plan["action"] == "delete":
        job = f'Delete the event {plan["title"]} on {when} from the calendar in {label}.'
    elif _more_of(plan):
        steps = _steps(plan, done)
        if not steps and not put and not stands:
            return nothing  # nothing is left for a job; from a page the skill left open with work on it, a job saves
        where = f" Right now {stands}: go on from there, and do not open the event a second time." if stands else \
            " Open the event (click it, then Edit event) to get to its own page."
        there = f" There, {steps}." if steps else ""
        job = f"In {label}, the event {plan['title']} on {when}.{where}{there} {_last_step(plan, asked)}"
    else:
        # Before the event was found its new start is not worked out yet: the user's own words for it go on then.
        moved = (f"move it to {shown(datetime.fromisoformat(plan['new_start']))}" if plan.get("new_start") else
                 f"move it to {plan['new_when']} (the user's own words for its new day and time)" if plan.get("new_when") else "")
        if (missed or put) and plan.get("new_start") and plan.get("at") and datetime.fromisoformat(plan["new_start"]) == _start(plan):
            moved = ""  # only a guest was to change: its start stays, and "move it to" where it is is no job
        parts = [p for p in (f"call it {plan['new_title']}" if plan.get("new_title", plan["title"]) != plan["title"] else "", moved) if p]
        if parts:
            job = f'Change the event {plan["title"]} on {when} in the calendar in {label}: ' + " and ".join(parts) + "."
        elif plan.get("show"):
            job = f'Open the event {plan["title"]} on {when} in the calendar in {label}: click it once so that its details show, and change nothing.'
        else:
            return nothing
    if plan["action"] == "delete" and plan.get("which"):
        job += " Only this one, not the series." if plan["which"] == "this" else " The whole series."
    yes = (" The user has said yes already: do not ask them again, and Voxling will not either." if allowed else "")
    return f'Go on at once with screen_job, op start and this text: "{job}"{yes}{not_added}'


# --------------------------------------------------------------------------- classic Outlook


OUTLOOK_CALENDAR = 9  # olFolderCalendar
_ORGANIZER, _CANCELED = 1, 5  # olMeeting, olMeetingCanceled
_RECEIVED = (3, 7)  # olMeetingReceived, olMeetingReceivedAndCanceled
_MASTER, _OCCURRENCE, _EXCEPTION = 1, 2, 3  # OlRecurrenceState


def _outlook_dates(moment: datetime) -> list[str]:
    """A date and time as Outlook's filters read them: this PC's short date, then the US form."""
    out = []
    try:
        import ctypes
        from ctypes import wintypes

        class Time(ctypes.Structure):
            _fields_ = [(n, wintypes.WORD) for n in ("y", "m", "wd", "d", "h", "mi", "s", "ms")]

        t = Time(moment.year, moment.month, 0, moment.day, moment.hour, moment.minute, 0, 0)
        buf = ctypes.create_unicode_buffer(80)
        k = ctypes.WinDLL("kernel32")
        if k.GetDateFormatW(0x400, 1, ctypes.byref(t), None, buf, 80):  # LOCALE_USER_DEFAULT, DATE_SHORTDATE
            out.append(f"{buf.value} {_twelve(moment, ' ', False, 1)}")
    except Exception:  # noqa: BLE001 - not Windows, or no such call
        pass
    return [*out, f"{moment.month}/{moment.day}/{moment.year} {_twelve(moment, ' ', False, 1)}"]


def _outlook_events(app: Any, title: str, day: date) -> list[Any]:
    """The events of ``day`` in the user's own calendar with exactly that name, each occurrence by itself."""
    folder = app.GetNamespace("MAPI").GetDefaultFolder(OUTLOOK_CALENDAR)
    start = datetime.combine(day, datetime.min.time())
    first, last = _outlook_dates(start), _outlook_dates(start + timedelta(days=1))
    want = normalize(title)
    for a, b in zip(first, last):
        items = folder.Items
        items.Sort("[Start]")
        items.IncludeRecurrences = True  # needs the sort first; without it a series shows its first day only
        try:
            some = items.Restrict(f"[Start] >= '{a}' AND [Start] < '{b}'")
            out, item, n = [], some.GetFirst(), 0
            while item is not None and n < 500:
                if events._minute(item.Start).date() == day and normalize(str(item.Subject or "")) == want:
                    out.append(item)
                item, n = some.GetNext(), n + 1
        except Exception as exc:  # noqa: BLE001 - a date form this Outlook does not read: the next one
            log.info("%s: Outlook did not take the date filter (%s)", NAME, type(exc).__name__)
            continue
        if out or n:
            return out
    return []


async def _outlook_plan(base: dict[str, Any]) -> dict[str, Any]:
    from . import office

    title, day, at = base["title"], date.fromisoformat(base["day"]), base["at"]
    if not _outlook_allowed():
        return _error("Nothing was changed: the user's settings do not let Voxling look at Outlook.", cc.NOT_ALLOWED,
                      app="outlook")

    def work(com: Any) -> dict[str, Any]:
        app, _ = office._get_app(com, office.OUTLOOK, start=True)
        found = _outlook_events(app, title, day)
        starts = sorted({f"{events._minute(i.Start):%H:%M}" for i in found})
        what = f'"{title}" on {long_day(day)}' + (f" at {at}" if at else "")
        if not found:
            return _error(f"Not there, so nothing was changed: {what} is not on the calendar in Outlook on this PC (all "
                          "of that day was read). Tell the user.", GONE, app="outlook", found=False)
        if at and at not in starts:
            return _choose(base, starts, day) if len(starts) > 1 else _other_time(base, starts[0], day)
        if not at and len(starts) > 1:
            return _choose(base, starts, day)
        start = at or starts[0]
        same = [i for i in found if f"{events._minute(i.Start):%H:%M}" == start]
        item = same[0]
        status = int(getattr(item, "MeetingStatus", 0) or 0)
        return {**base, "at": start, "copies": len(same), "title": str(item.Subject), "id": str(item.EntryID),
                "exe": "outlook",
                "minutes": int((events._minute(item.End) - events._minute(item.Start)).total_seconds() // 60),
                "guests": status == _ORGANIZER, "invited": status in _RECEIVED,
                "series": bool(getattr(item, "IsRecurring", False))}

    try:
        return await office._job("Outlook", work)
    except office.OfficeError as exc:
        return _error(f"Nothing was changed: Outlook could not be read ({exc.message}).", cc.NOT_READ, app="outlook")


def _outlook_allowed() -> bool:
    from voxling.core import access

    a = access.current()
    if a is None:
        return True
    return a.level("outlook") not in (access.BLOCK, access.HIDE) and (a.shared is None or a.shared.app == "outlook")


def _outlook_item(app: Any, plan: dict[str, Any]) -> Any:
    """The planned event again (its occurrence, for one of a series), or None when it is not there any more."""
    found = [i for i in _outlook_events(app, plan["title"], date.fromisoformat(plan["day"]))
             if f"{events._minute(i.Start):%H:%M}" == plan["at"]]
    return next((i for i in found if str(i.EntryID) == plan["id"]), None)


NOT_THERE_NOW = "the event is not on the calendar any more"


def _outlook_delete(plan: dict[str, Any]) -> Callable[[Any], tuple[bool | None, str, str]]:
    """Deletes it; (gone, seen, why it was not done)."""
    from . import office

    def work(com: Any) -> tuple[bool | None, str, str]:
        app, _ = office._get_app(com, office.OUTLOOK, start=True)
        item = _outlook_item(app, plan)
        if item is None:
            return None, "", NOT_THERE_NOW
        target = item.Parent if plan["series"] and plan["which"] == "all" else item
        if int(getattr(target, "MeetingStatus", 0) or 0) == _ORGANIZER:
            if not plan["guests"]:
                return None, "", "other people are in the event now, and the user was not asked about that"
            target.MeetingStatus = _CANCELED  # the user said yes to telling them
            target.Save()
            target.Send()
        error = None
        try:
            target.Delete()
        except Exception as exc:  # noqa: BLE001 - it may have worked all the same: the calendar says
            error = exc
        left = [i for i in _outlook_events(app, plan["title"], date.fromisoformat(plan["day"]))
                if f"{events._minute(i.Start):%H:%M}" == plan["at"]]
        gone = len(left) < int(plan.get("copies") or 1)
        if error is not None and not gone:
            raise error
        return gone, (f"{long_day(date.fromisoformat(plan['day']))} was read again and it is "
                      + ("gone" if gone else "still there")), ""

    return work


def _outlook_change(plan: dict[str, Any]) -> Callable[[Any], tuple[bool | None, str, str]]:
    """Changes it; (right, seen, why it was not done). Right None with nothing seen: open for the user to send."""
    from . import office

    start, title = datetime.fromisoformat(plan["new_start"]), plan["new_title"]

    def work(com: Any) -> tuple[bool | None, str, str]:
        app, _ = office._get_app(com, office.OUTLOOK, start=True)
        item = _outlook_item(app, plan)
        if item is None:
            return None, "", NOT_THERE_NOW
        minutes = int(plan.get("new_minutes") or plan["minutes"])
        moved = start != _start(plan) or minutes != int(plan["minutes"])
        if plan["series"] and plan["which"] == "all":
            if moved:
                return None, "", "Voxling does not move a whole series in Outlook, only one of its events"
            item = item.Parent
        if title != plan["title"]:
            item.Subject = title
        if moved:
            item.Start = start
            item.End = start + timedelta(minutes=minutes)
        if plan["guests"]:
            item.Display(False)  # the user presses Send Update
            return None, "", ""
        try:
            item.Save()
        except Exception:  # noqa: BLE001 - Outlook's own word for whether it is stored
            if not bool(getattr(item, "Saved", False)):
                raise
        got, begins = str(item.Subject or ""), events._minute(item.Start)
        ok = got == title and (not moved or begins == start)
        return ok, f"Outlook's event reads {got[:60]!r}, {begins:%Y-%m-%d %H:%M}", ""

    return work


# --------------------------------------------------------------------------- the skill's parts


def _short(title: Any) -> str:
    text = " ".join(str(title or "").split())
    return text if len(text) <= 60 else text[:59] + "…"


def describe(args: dict[str, Any]) -> str:
    """The one question, or the step in words: what goes, and when it is."""
    plan = args.get(PLAN) or {}
    title = _short(plan.get("title") or args.get("title"))
    if args.get("action") == "change":
        when = shown(datetime.fromisoformat(plan["new_start"])) if plan.get("new_start") else ""
        if plan.get("invitees") and when:  # each with the whole address, and who has none yet (``guests``)
            from . import guests

            return fmt("Add {people} to \"{title}\", {when}", people=guests.people_text(plan), title=title, when=when)
        if plan.get("add") and when:
            return fmt("Add {people} to \"{title}\", {when}", people=_people(plan["add"]), title=title, when=when)
        if plan.get("remove") and when:
            return fmt("Remove {people} from \"{title}\", {when}", people=_people(plan["remove"]), title=title, when=when)
        if plan.get("show") and not _more_of(plan):
            return fmt("Open \"{title}\" on the calendar", title=title)
        if when:
            return fmt("Change \"{title}\" to \"{new}\", {when}", title=title, new=_short(plan["new_title"]), when=when)
        return fmt("Change \"{title}\" on the calendar", title=title)
    if not plan.get("at"):
        return fmt("Delete \"{title}\" from the calendar", title=title)
    if plan.get("which") == "all":
        return fmt("Delete all of \"{title}\"", title=title)  # tr: a question's title: a repeating event, every one of them
    start, today = _start(plan), events.NOW().date()
    if start.date() == today:
        return fmt("Delete \"{title}\", today at {time}", title=title, time=plan["at"])
    if start.date() == today + timedelta(days=1):
        return fmt("Delete \"{title}\", tomorrow at {time}", title=title, time=plan["at"])
    return fmt("Delete \"{title}\", {when}", title=title, when=shown(start))


def _people(addresses: list[str]) -> str:
    """Every address: the user says yes to each of them, so none is left out of the question."""
    return ", ".join(addresses)


def risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    """Deleting asks, once, and says who would be told. Changing an event that has only the user in it does not ask:
    it is what they asked for, and nothing is sent. Taking a guest out does not ask either and shows no card, under
    any setting: no invitation goes. The rule that goes with it (fifth review, 25 Dec 2026): the result says exactly
    who was taken out, by the whole address; Google Calendar's question about an email is answered with no; and where
    the guests would be emailed about it (the user wants them told; Teams and Outlook, whose Send does that), the page
    is filled and left unsaved for the user. A new guest is asked about once, with every address in the question,
    even when everything is allowed and when the user said that no email is to go: an address that was spoken can be off by
    a letter, and Google Calendar puts the event on that person's calendar with or without an email. The question says
    whether an invitation is emailed, and whether the guests the event has already may hear of the change."""
    plan = args.get(PLAN) or {}
    if args.get("action") != "delete":
        if (plan.get("add") or plan.get("invitees")) and "ask" not in plan and "error" not in plan:
            from voxling.core import allow_all

            told = NO_INVITE if not plan.get("email") else join(events.INVITES, ALSO_TOLD) if plan.get("guests") else events.INVITES
            if plan.get("invitees"):  # the guest card: also what the user still has to give, and Teams' and Outlook's own line
                from . import guests

                told = guests.reason(plan)
            return Risk("confirm", told, "" if allow_all.active(ctx.settings) else "send", permission="send")
        return SAFE
    if "ask" in plan or "error" in plan or plan.get("yes"):
        return SAFE  # nothing will be done; or the user's answer to the question before was their yes
    parts = []
    if plan.get("which") == "all":
        parts.append(WHOLE_SERIES)
    elif plan.get("series"):
        parts.append(ONLY_THIS)
    if plan.get("guests") or plan.get("invited"):
        parts.append(_told(plan))
    if not parts:
        parts.append(IN_DELETED_ITEMS if plan.get("app") == "outlook" else OFF_CALENDAR)
    return Risk("confirm", join(*parts), "delete")


async def run(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    plan = args.get(PLAN)
    if not plan:
        plan = (await prepare(args, ctx)).get(PLAN) or _error("Nothing was changed.", NOT_CHANGED)
    if "ask" in plan:
        question = plan["ask"]
        return SkillResult(
            False, f"Nothing was changed yet: {plan['why']}. Ask the user exactly this question, once: \"{question}\" "
            f"After their answer call {NAME} again with the same arguments (when: the one they chose; series: this or "
            "all for a repeating event). Their answer is their yes: Voxling heard it.",
            {**plan["data"], "ask_user": True, "question": question, "deleted": False}, error=question)
    if "error" in plan:
        return SkillResult(False, plan["summary"], plan["data"], error=plan["error"])
    if plan.get("done"):
        return _deleted(plan, ctx, _seen_gone(plan), " Voxling had pressed Delete for it a moment ago.")
    if plan["action"] == "delete":
        return await _delete(plan, ctx)
    if plan.get("invitees"):
        from . import guests

        # The guests as the card held them at the user's yes. One who still has no address: nothing is changed.
        try:
            people, missing = guests.settle(plan)
        except guests.NotPressed:  # the card's own Yes button was not pressed: no guest is added
            return guests.unpressed(NAME, "Nothing was changed")
        if missing:
            return guests.unsettled(missing, NAME, "Nothing was changed")
        add = [g.address for g in people]
        if "left" in plan and plan["app"] not in TEAMS:  # Outlook: they go on to the job that fills its form
            plan["left"]["add"] = add
            plan.pop("invitees")
        else:
            plan.update(add=add, invitees=[g.to_dict() for g in people])
            if plan.get("remove"):
                plan["remove"] = [a for a in plan["remove"] if not any(spoken_address.same(a, b) for b in add)]
    if plan.get("only_left"):
        label = events.LABELS.get(plan["app"], "the calendar")
        return SkillResult(False, _only_left(plan, plan["left"], label), {"app": plan["app"], "found": True, "reason": "not_built"},
                           error=NOT_CHANGED)
    out = await _change(plan, ctx)
    return _with_left(out, plan) if plan.get("left") else out


def _what(plan: dict[str, Any]) -> str:
    return f'"{plan["title"]}" on {long_day(date.fromisoformat(plan["day"]))} at {plan["at"]}'


def _seen_gone(plan: dict[str, Any]) -> str:
    return f"{long_day(date.fromisoformat(plan['day']))} was read again and it is gone"


def _delete_data(plan: dict[str, Any]) -> dict[str, Any]:
    return {"app": plan["app"], "title": plan["title"], "date": plan["day"], "start": plan["at"], "deleted": False,
            "sent": False}


def _deleted(plan: dict[str, Any], ctx: SkillContext, seen: str, more: str = "") -> SkillResult:
    """It is gone, and the calendar was read to see it."""
    label, series = events.LABELS.get(plan["app"], "the calendar"), plan["series"] and plan["which"] == "all"
    data = {**_delete_data(plan), "deleted": True, "sent": _sends(plan)}
    cc.forget(ctx, plan["title"], plan["app"])
    _forget_press(ctx, plan)
    return SkillResult(True, f"{_opened(plan)}Deleted {'the whole series ' if series else ''}{_what(plan)} from the calendar in "
                       f"{label}: Voxling looked again and it is gone.{more}{_told_them(plan, data['sent'])}", data, verified=True,
                       seen=seen)


def _told_them(plan: dict[str, Any], sent: bool) -> str:
    if plan.get("quiet"):
        return " The app asked whether to tell the other people in it; Voxling answered no, so nobody was told."
    return " The other people in it were told that it is cancelled." if sent else \
        " No email went to the other people in it." if plan["app"] == "google" and plan["guests"] and not plan["invited"] else ""


async def _look_again(plan: dict[str, Any], ctx: SkillContext) -> tuple[bool | None, str]:
    """For a screen job that went on with this deletion and found no such event: one look at the calendar, which presses
    nothing but its way to the day. (gone, what was seen); None when it could not be read."""
    day = date.fromisoformat(plan["day"])

    def work(hands: Any, stop: threading.Event) -> Any:
        hands.front(plan["hwnd"])
        return cc.look(hands, plan["hwnd"], plan["title"], day, plan["at"], page_only=plan["page_only"], stop=stop)

    if plan["app"] == "google":
        from . import google_calendar

        got = await google_calendar.look(plan)
    else:
        got = await _in_window(work)
    gone = _gone(got, plan)
    log.info("%s: looked again after the screen job: %s", NAME, got.state)
    if gone:
        cc.forget(ctx, plan["title"], plan["app"])
        _forget_press(ctx, plan)
    return gone, _seen_gone(plan) if gone else cc.seen_text(got, plan["title"], day)


def _hand_over(plan: dict[str, Any], ctx: SkillContext, label: str, *, pressed: bool) -> str:
    """The deletion goes on as a screen job, with the user's yes: what the model is told. ``pressed``: Delete went to the app
    for this event already, so a job that finds no such event has not failed."""
    consent.hand_over("delete", plan["title"], plan["at"], app=plan["app"], pressed=pressed, look=lambda: _look_again(plan, ctx),
                      skill=NAME, step=str(describe({"action": "delete", PLAN: plan})))
    if pressed:
        _remember_press(ctx, plan)
    return _by_screen(plan, label, allowed=True)


async def _delete(plan: dict[str, Any], ctx: SkillContext) -> SkillResult:
    label = events.LABELS.get(plan["app"], "the calendar")
    what, series = _what(plan), plan["series"] and plan["which"] == "all"
    data = _delete_data(plan)
    started = time.monotonic()
    if plan["app"] == "outlook":
        from . import office

        try:
            gone, seen, why = await office._job("Outlook", _outlook_delete(plan))
        except office.OfficeError as exc:
            return SkillResult(False, f"Not deleted: Outlook did not do it ({exc.message}). Tell the user.", data,
                               error=NOT_DELETED)
        if why:
            return SkillResult(False, f"Not deleted: {why}. Tell the user.", data, error=NOT_DELETED)
        kept = " Outlook keeps it in Deleted Items." if gone and (series or not plan["series"]) else ""
    else:
        def work(hands: Any, stop: threading.Event) -> tuple[str, Any]:
            hands.front(plan["hwnd"])
            window = _Window(hands, plan["hwnd"], plan, plan["page_only"], stop)

            def look() -> Any:
                return cc.look(hands, plan["hwnd"], plan["title"], window.day, plan["at"], page_only=plan["page_only"],
                               stop=stop, was=window.was)

            return _through(window, look)

        if plan["app"] == "google":
            from . import google_calendar

            state, got = await google_calendar.delete(plan)
        else:
            state, got = await _in_window(work)
        log.info("%s: delete: %s in %.1f s", NAME, state, time.monotonic() - started)
        if state == "stuck":
            return SkillResult(False, f"Not deleted yet: {got}. {_hand_over(plan, ctx, label, pressed=False)}", data,
                               error=NOT_DELETED)
        if state == "quiet":
            # The app asked whether the other people in it are to be told, Voxling answered with its "No", and the
            # event left the page: deleted, and nobody was told. What the calendar shows now decides what is said.
            plan = {**plan, "quiet": True}
        if state in ("told", "series"):  # the app said something the user was not asked about: ask, with that said
            question = _late_question(plan, state)
            _remember_question(ctx, action="delete", app=plan["app"], title=plan["title"],
                               kind="series" if state == "series" else "other_time", options=[_option(plan)],
                               question=question, guests=state == "told" or bool(plan["guests"]))
            return await run({PLAN: {**_ask(question, "other people are in it" if state == "told" else
                                            "it is a repeating event", dict(data))}}, ctx)
        kept = ""
        gone = _gone(got, plan)
        seen = _seen_gone(plan) if gone else cc.seen_text(got, plan["title"], date.fromisoformat(plan["day"]))
        why = f"{got.why}, and " if gone is False and got.why else ""
    if gone is False:
        more = "Tell the user."
        if plan["app"] != "outlook":
            more = _hand_over(plan, ctx, label, pressed=True)
        return SkillResult(False, f"Not deleted: Voxling pressed Delete, but {why}{seen}. {more}", data, verified=False,
                           seen=seen, error=NOT_DELETED)
    if gone is None and plan["app"] != "outlook" and state == "unsure":
        return SkillResult(False, f"Not confirmed: Voxling pressed Delete for {what} in {label}, but the calendar can't "
                           f"be read now ({seen}); a question of the app may still be open. Never say that it is deleted, or "
                           f"that it could not be deleted. {_hand_over(plan, ctx, label, pressed=True)}",
                           {**data, "deleted": None}, seen=seen, error=NOT_SEEN)
    if gone is None:
        data.update(deleted=None, sent=_sends(plan))
        cc.forget(ctx, plan["title"], plan["app"])
        if plan["app"] != "outlook":
            _remember_press(ctx, plan)
        return SkillResult(True, f"Pressed Delete for {what} in {label} and the event left the page, but the calendar "
                           f"could not be read again to be sure ({seen}).{_told_them(plan, data['sent'])} Tell the user it "
                           "should be gone and was not confirmed.", data, verified=None, seen=seen)
    return _deleted(plan, ctx, seen, kept)


def _opened(plan: dict[str, Any]) -> str:
    """Said when Voxling had to open the calendar first."""
    return f"Voxling opened {events.LABELS[plan['app']]} in {plan['opened']} on that day. " if plan.get("opened") else ""


def _sends(plan: dict[str, Any]) -> bool:
    """Does deleting it send the other people a message? Google Calendar sends one only when the user asked for it."""
    return bool(plan["guests"] and not plan["invited"] and (plan["app"] != "google" or plan.get("tell")))


def _told(plan: dict[str, Any]) -> str:
    """What the other people in the event would be told, for the question."""
    if plan.get("invited"):
        return STAYS_THEIRS if plan.get("app") == "outlook" else MAYBE_TOLD
    return GUESTS_TOLD if plan.get("app") != "google" or plan.get("tell") else NO_EMAIL


def _late_question(plan: dict[str, Any], state: str) -> str:
    if state == "series":
        return fmt("\"{title}\" repeats. Only the one on {day}, or all of them?", title=plan["title"], day=shown(_start(plan)))
    if plan.get("app") == "google" and not plan.get("tell"):
        return join(_told(plan), fmt("Delete \"{title}\"?", title=plan["title"]))
    return join(GUESTS_TOLD, fmt("Delete \"{title}\" and tell them?", title=plan["title"]))


async def move_new(app: str, title: str, day: date, at: str, start: datetime, minutes: int, ctx: SkillContext) -> SkillResult | None:
    """Move the event Voxling has just made from where it landed to where it was meant to be, the way an event is moved
    when the user asks for it, with the same look afterwards. None when it is not surely that one event: other people
    are in it, it repeats, there are two of them, or it did not open."""
    plan = await _window_plan({"action": "change", "app": app, "title": title, "day": day.isoformat(), "at": at,
                               "which": "", "yes": False, "tell": False})
    if "ask" in plan or "error" in plan or plan["guests"] or plan["series"] or int(plan.get("copies") or 1) != 1:
        log.info("%s: the new event is not moved: it can't be told for sure, or did not open", NAME)
        return None
    plan.update(new_start=start.isoformat(), new_minutes=minutes, new_title=plan["title"])
    return await _change(plan, ctx)


AS_IT_WAS = "the app gave an error when Save was pressed, and the calendar still shows the event as it was"


async def _change(plan: dict[str, Any], ctx: SkillContext) -> SkillResult:
    label = events.LABELS.get(plan["app"], "the calendar")
    start, title = datetime.fromisoformat(plan["new_start"]), plan["new_title"]
    new = f'"{title}" on {shown(start)}'
    data = {"app": plan["app"], "title": title, "date": f"{start:%Y-%m-%d}", "start": f"{start:%H:%M}", "saved": False,
            "sent": False}
    longer = plan.get("new_minutes") and plan["new_minutes"] != plan["minutes"]
    if _more_of(plan) and plan["app"] in TEAMS:
        from . import teams_guests

        return await teams_guests.add(plan, ctx, data)
    if _more_of(plan):
        return await _edit(plan, ctx, data)
    if start == _start(plan) and title == plan["title"] and not longer:
        if plan.get("show"):
            return await _show(plan, ctx, data)
        return SkillResult(True, f"Nothing to change: {_what(plan)} is like that already.", {**data, "saved": True},
                           verified=True, seen=f"the calendar shows {_what(plan)}")
    if plan["app"] in TEAMS:
        from . import teams_move

        return await teams_move.change(plan, ctx, data)
    if plan["app"] == "outlook":
        from . import office

        try:
            ok, seen, why = await office._job("Outlook", _outlook_change(plan))
        except office.OfficeError as exc:
            return SkillResult(False, f"Not changed: Outlook did not do it ({exc.message}). Tell the user.", data,
                               error=NOT_CHANGED)
        if why:
            return SkillResult(False, f"Not changed: {why}. Tell the user.", data, error=NOT_CHANGED)
        state = "saved" if seen else "open"
    else:
        def work(hands: Any, stop: threading.Event) -> tuple[str, Any]:
            hands.front(plan["hwnd"])
            window, why = _Window(hands, plan["hwnd"], plan, plan["page_only"], stop, seconds=ACT_S + FORM_S), ""
            try:
                state = window.change(start, title)
            except Stuck as exc:
                if not window.sent:
                    return "stuck", str(exc)
                state, why = "saved", str(exc)  # after Save only the calendar says what is so
            if state != "saved":
                return state, ""

            def look(name: str, day: date, at: str, fresh: bool = False) -> Any:
                return cc.look(hands, plan["hwnd"], name, day, at, page_only=plan["page_only"], fresh=fresh, stop=stop)

            got = look(title, start.date(), f"{start:%H:%M}", True)
            if why and got.state != "found":
                return "stuck", why
            if window.doubt and got.state in ("absent", "other_time") and look(plan["title"], window.day, plan["at"]).state == "found":
                return "stuck", AS_IT_WAS
            return state, got

        if plan["app"] == "google":
            from . import google_calendar

            state, got = await google_calendar.change(plan, start, title)
        else:
            state, got = await _in_window(work)
        log.info("%s: change: %s", NAME, state)
        if state == "stuck":
            return SkillResult(False, f"Not changed: {got}. {_by_screen(plan, label)}", data, error=NOT_CHANGED)
        if state == "series":
            question = _late_question(plan, state)
            _remember_question(ctx, action="change", app=plan["app"], title=plan["title"], kind="series", options=[_option(plan)],
                               question=question)
            return await run({PLAN: _ask(question, "it is a repeating event", dict(data))}, ctx)
        ok, seen = None, ""
        if state == "saved":
            ok = {"found": True, "absent": False, "other_time": False}.get(got.state)
            seen = cc.seen_text(got, title, start.date())
    if state == "open":
        return SkillResult(True, f"Filled in the change to {_what(plan)} in {label}: it reads {new}. Other people are in "
                           "it, so it is NOT saved and nothing was sent: the form is open, and the user presses Send. "
                           "Never press Send for them.", data, verified=None)
    data["saved"] = True
    if ok is False:
        return SkillResult(False, f"Saved the change to {_what(plan)} in {label}, but it does not show as asked: {seen}. "
                           "Tell the user what the calendar shows.", data, verified=False, seen=seen, error=NOT_CHANGED)
    cc.remember(ctx, plan["app"], title, start, minutes=int(plan.get("new_minutes") or plan["minutes"] or 0), saved=True)
    back = [{"skill": NAME, "args": {"action": "change", "app": plan["app"], "title": title, "when": f"{start:%Y-%m-%d %H:%M}",
                                     "new_title": plan["title"], "new_when": f"{_start(plan):%Y-%m-%d %H:%M}"}}]
    if ok is None:
        return SkillResult(True, f"Saved the change to {_what(plan)} in {label}: {new}, but the calendar could not be read "
                           f"again to be sure ({seen}). Tell the user it was not confirmed.", data, verified=None,
                           seen=seen)
    return SkillResult(True, f"{_opened(plan)}Changed {_what(plan)} in {label}: it is now {new}, and Voxling looked at the "
                       "calendar to check it. Nothing was sent.", data, verified=True, seen=seen, undo=back)


# --------------------------------------------------------------------------- showing an event; its guests, place and description


async def _show(plan: dict[str, Any], ctx: SkillContext, data: dict[str, Any]) -> SkillResult:
    """"Open the event": its card or its window, with nothing changed. ``prepare`` has found it and opened its card once."""
    label = events.LABELS.get(plan["app"], "the calendar")
    data = {k: v for k, v in data.items() if k not in ("saved", "sent")} | {"shown": False}
    started = time.monotonic()
    if plan["app"] == "outlook":
        from . import office

        def work(com: Any) -> tuple[str, list[str]]:
            app, _ = office._get_app(com, office.OUTLOOK, start=True)
            item = _outlook_item(app, plan)
            if item is None:
                return "stuck", [NOT_THERE_NOW]
            item.Display(False)
            return "shown", []

        try:
            state, lines = await office._job("Outlook", work)
        except office.OfficeError as exc:
            state, lines = "stuck", [f"Outlook did not show it ({exc.message})"]
    elif plan["app"] == "google":
        from . import google_calendar

        state, lines = await google_calendar.show(plan)
    else:
        def look(hands: Any, stop: threading.Event) -> tuple[str, list[str]]:
            hands.front(plan["hwnd"])
            try:
                card = _Window(hands, plan["hwnd"], plan, plan["page_only"], stop).open()
            except Stuck as exc:
                return "stuck", [str(exc)]
            return "shown", list(dict.fromkeys(" ".join(i.name.split()) for i in card if i.role == "text" and 0 < len(i.name) <= 300))[:40]

        state, lines = await _in_window(look)
    log.info("%s: show: %s in %.1f s", NAME, state, time.monotonic() - started)
    if state != "shown":
        return SkillResult(False, f"{_opened(plan)}{_what(plan)} is on the calendar in {label}, but its details did not open: "
                           f"{lines[0] if lines else 'no reason given'}. Tell the user that the calendar shows it and that Voxling "
                           "could not open it.", data, error=NOT_SHOWN)
    data.update(shown=True, details=lines)
    says = f" It says: {'; '.join(lines[:14])}." if lines else ""
    return SkillResult(True, f"{_opened(plan)}Opened {_what(plan)} in {label}: its details are open on the calendar, and nothing "
                       f"was changed.{says}", data, verified=True, seen=f"{label} shows the details of {_what(plan)}")


def _listed(addresses: list[str]) -> str:
    return ", ".join(addresses)


def _taken_out(removed: list[str], still: list[str]) -> str:
    """For the result of a saved change: who was taken out, for the voice to say, by the whole address. Taking a guest
    out asks nothing and shows no card (``risk``), so the result is where the user learns who went. One the event's
    card still lists afterwards (``still``) is not named: the result says of them that it did not work."""
    gone = [a for a in removed if a not in still]
    if not gone:
        return ""
    return (f" Tell the user exactly who was taken out, with {'each' if len(gone) > 1 else 'the'} address in full: "
            f"{_listed(gone)}.")


async def _edit(plan: dict[str, Any], ctx: SkillContext, data: dict[str, Any]) -> SkillResult:
    """Guests, the place and the description of an event in Google Calendar, with its name and time when they change too: on
    the event's own page, saved, and read back from its card."""
    from . import google_calendar

    label = events.LABELS["google"]
    start, title = datetime.fromisoformat(plan["new_start"]), plan["new_title"]
    started = time.monotonic()
    out = await google_calendar.edit(plan, start, title)
    done = out.done or {}
    added, there, removed, absent = (list(done.get(k) or ()) for k in ("added", "there", "removed", "absent"))
    data = {**data, "added": added, "removed": removed, "sent": bool(out.emailed)}
    log.info("%s: change (guests, place or description): %s in %.1f s", NAME, out.state, time.monotonic() - started)
    if out.state == "stuck":
        told = " Nothing was saved, and no email was sent." if not out.emailed else ""
        if out.final:  # the page may hold something nobody asked for: no job goes on from it
            return SkillResult(False, f"Not changed: {out.look}.{told} Do NOT go on with a screen job for this and do not try "
                               "again: tell the user what happened, and that the event's page is open for them to look at.",
                               data, error=NOT_CHANGED)
        # The user's yes was to this skill's own question: it does not go on with the job, which never answers Google's
        # question about an email (``_last_step``).
        go_on = _by_screen(plan, label, stands=out.stands, done=done)
        return SkillResult(False, f"Not changed: {out.look}.{told} {go_on}", data, error=NOT_CHANGED)
    if out.state == "series":
        question = _late_question(plan, "series")
        _remember_question(ctx, action="change", app=plan["app"], title=plan["title"], kind="series", options=[_option(plan)],
                           question=question)
        return await run({PLAN: _ask(question, "it is a repeating event", dict(data))}, ctx)
    if out.state == "open":
        # Who is off its guests on that page (and who is new on it): the user checks it and sends it, so they are told.
        on_page = "".join(f" On its page, {_listed(who)} {'are' if len(who) > 1 else 'is'} {how}: tell the user so, with "
                          f"{'each' if len(who) > 1 else 'the'} address in full."
                          for who, how in ((removed, "taken out of its guests"), (added, "new among its guests")) if who)
        return SkillResult(True, f"Filled in the change to {_what(plan)} in {label}. Other people are in it and the user wants "
                           "them told, so it is NOT saved and nothing was sent: its page is open, and the user presses Save and "
                           f"Send. Never press them for the user.{on_page}", data, verified=None)
    parts = []
    if added:
        parts.append(f"added the guest{'s' if len(added) > 1 else ''} {_listed(added)}")
    if removed:
        parts.append(f"removed the guest{'s' if len(removed) > 1 else ''} {_listed(removed)}")
    if plan.get("new_place") is not None:
        parts.append(f"its place is now '{plan['new_place']}'")
    if plan.get("new_details") is not None:
        parts.append("its description is the new one")
    if (title, start) != (plan["title"], _start(plan)):
        parts.append(f'it is now "{title}" on {shown(start)}')
    notes = []
    if there:
        notes.append(f"{_listed(there)} {'were guests' if len(there) > 1 else 'was a guest'} already")
    if absent:
        notes.append(f"{_listed(absent)} {'were' if len(absent) > 1 else 'was'} not among its guests")
    noted = f" ({'; '.join(notes)})" if notes else ""
    if out.state == "same":
        return SkillResult(True, f"Nothing to change in {_what(plan)} in {label}: it is like that already{noted}. Nothing was "
                           "saved, and no email was sent.", {**data, "saved": False}, verified=True,
                           seen=f"the event's own page shows it{noted}")
    data["saved"] = True
    got = out.look
    seen = cc.seen_text(got, title, start.date())
    if got.state in ("absent", "other_time"):
        return SkillResult(False, f"Saved the change to {_what(plan)} in {label}, but it does not show as asked: {seen}. Tell the "
                           "user what the calendar shows.", data, verified=False, seen=seen, error=NOT_CHANGED)
    cc.remember(ctx, plan["app"], title, start, minutes=int(plan.get("new_minutes") or plan["minutes"] or 0), saved=True)
    # What the event's card says now: each guest by the address, or by the name of the entry that was picked for them.
    checks = [out.on_card(a) for a in added] + [None if out.card is None else not out.on_card(a) for a in removed]
    not_shown = []  # what the card was read for and does not show: that is not "changed"
    if plan.get("new_place") is not None:
        checks.append(out.says(plan["new_place"]))
        if checks[-1] is False:
            not_shown.append(f"the place '{plan['new_place']}'")
    if plan.get("new_details") is not None:
        checks.append(out.says(plan["new_details"]))
        if checks[-1] is False:
            not_shown.append("the new description")
    still = [a for a in removed if out.on_card(a)]
    if still:
        not_shown.append(f"{_listed(still)} out of its guests ({'they are' if len(still) > 1 else 'it is'} still listed)")
    no_guests = out.card is not None and not any("@" in line or _GUESTS.search(normalize(line)) for line in out.card)
    missing = [a for a in added if out.on_card(a) is False and no_guests]
    mail = (" The invitation was emailed, as the user agreed." if out.emailed else
            " Google Calendar did not ask about an email, so it is not known whether the guests got one." if added and not out.asked
            else " No email was sent to anyone." if out.asked or added or removed else " Nothing was sent.")
    said = (f" Tell the user the address{'es' if len(added) > 1 else ''} exactly as written here, so that they can correct "
            f"{'them' if len(added) > 1 else 'it'}: {_listed(added)}.") if added else ""
    said += _taken_out(removed, still)
    what = "; ".join(parts) or "saved it"
    if out.card is not None and (added or there):
        from . import guests

        # An address on its card that nobody approved and that was not there before: the page wrote someone else in.
        compared = guests.compare([*added, *there], out.card, before=guests.card_addresses(plan), shown_as=out.shown,
                                  own=getattr(out, "own", ""),
                                  beside=(plan.get("title"), plan.get("new_title"), plan.get("new_details"), plan.get("new_place")))
        strangers = compared.strangers
        if strangers:
            return SkillResult(False, f"Saved {_what(plan)} in {label}, but its card now lists {_listed(strangers)}, which the user "
                               f"did not approve and which was not on it before.{mail} Tell the user exactly this, with each address "
                               "in full, and never say that the guests are done.", data, verified=False,
                               seen="the event's card lists a guest nobody approved", error=NOT_CHANGED)
        gone = [a for a in added if any(spoken_address.same(a, m) for m in compared.missing)]
        if compared.unsure and gone:
            # The guest that was added is not on the card by that address, and an address nobody approved is: the page may
            # have written another one in. Never "added the guest" then (review of 24 Dec 2026: the early return below came
            # before this was looked at, and the result named the approved address as added). Told as a new event's is.
            return SkillResult(True, f"Saved the change to {_what(plan)} in {label}. {guests.told(compared, [*added, *there])}{mail} "
                               f"Never say that {_listed(gone)} was added: its card does not list that address.", data,
                               verified=None, seen="the event's card does not list the added guest by the address")
        if compared.unsure:
            # One address nobody approved, on a card that listed none before, and nothing says whose calendar it is: it may
            # be the user's own as the organiser. Never called the same list, and never called a stranger.
            return SkillResult(True, f"{_opened(plan)}Changed {_what(plan)} in {label} and saved it: {what}{noted}. Its card also lists "
                               f"{_listed(compared.unsure)}, which nobody approved: it may be the user's own address as the "
                               f"organiser, and neither the card nor the page says so.{mail}{said} Tell the user that it was saved "
                               "and exactly this, with the address in full; never say that the guests are confirmed.", data,
                               verified=None, seen="the event's card lists one address that could not be told")
    if missing:
        return SkillResult(False, f"Saved {_what(plan)} in {label}, but its card shows no guests: {_listed(missing)} did not get "
                           f"in.{mail} Tell the user.", data, verified=False, seen="the event's card shows no guests", error=NOT_CHANGED)
    if got.state == "found" and not_shown:
        return SkillResult(False, f"Saved {_what(plan)} in {label}, but the event's card was read again and does not show "
                           f"{'; '.join(not_shown)}. It was on the event's own page before Save.{mail} Never say that this part is "
                           "done: tell the user that it does not show on the event, and that they can look at it.", data,
                           verified=False, seen=f"the event's card does not show {'; '.join(not_shown)}", error=NOT_CHANGED)
    if got.state != "found" or out.card is None or not all(c is True for c in checks):
        why = seen if got.state != "found" else "its card did not open again" if out.card is None else \
            "its card does not show all of it by these words"
        return SkillResult(True, f"{_opened(plan)}Changed {_what(plan)} in {label} and saved it: {what}{noted}. It was on the "
                           f"event's own page before Save, but Voxling could not read all of it back afterwards ({why}).{mail}{said} "
                           "Tell the user it was saved and not read back.", data, verified=None, seen=seen)
    return SkillResult(True, f"{_opened(plan)}Changed {_what(plan)} in {label} and saved it: {what}{noted}. Voxling looked at the "
                       f"calendar and read the event's card again: it shows it.{mail}{said}", data, verified=True,
                       seen=f"{seen}; its card shows {what}")
