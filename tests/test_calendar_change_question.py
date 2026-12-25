"""A deletion reads the app's question before it answers it (the review of 2b792bb..50246c1, 25 Dec 2026).

What the review's probes showed, on stand-ins: after the user said yes to "It comes off your calendar", Voxling pressed
yes for "A cancellation will be sent to 3 people", "Everyone will be notified of this" (in five languages) and "Let
people know that it was cancelled?", and for a plain "Delete event?" on an event whose guests show only on its own
page; it deleted a whole series for "This will delete all events in the series"; and it answered yes to whatever new
question had a yes and a no ("Discard changes?", "Leave the meeting?"), to a second question a moment later, and to
one that named another event.

Here: nothing that tells other people is pressed on a yes that did not name them; a question that speaks of the whole
series is not answered on a yes for one event; a bare yes, OK or Continue is given only to a question that speaks of
deleting; no question that names another event is answered; and one question is answered for one deletion.

None of this can be tried on the real Teams by the real-app check: it may not make an event with guests.
"""
from __future__ import annotations

import pytest

from tests.test_calendar_change import DELETE, WORDS, Desk, EventWindow, fast  # noqa: F401
from tests.test_calendar_check import LATE, quick  # noqa: F401
from voxling.core.types import Element
from voxling.skills import calendar_change as ch
from voxling.skills import calendar_check as cc


class Ask(EventWindow):
    """A calendar whose question after Delete is made of the test's own things.

    ``dlg``: (role, name, rect, effect) of what the question shows. Effects: "gone" (this event is deleted, nobody is
    told), "all" (the whole series), "mail" (deleted, and the people in it are told), "close" (the question closes
    and nothing is deleted), None (nothing). ``header``: what the event's own page shows (its Delete has the effect
    "ask", its Close "shut"). ``later``: what shows once something of the question was pressed (a second question)."""

    def __init__(self, *a, dlg=(), header=(), later=(), shift=0, **k):
        k.setdefault("modal", False)
        super().__init__(*a, **k)
        self.shift = shift  # the event's own page moves down so far while the question is open: it reads as new
        self.dlg, self.header, self.later = list(dlg), list(header), list(later)
        self.log: list[str] = []  # what was pressed of the question, with its effect
        self.hidden, self.stash = 0, None  # "hide": the question closes and the page shows no events for some readings

    def lose_focus(self):
        pass

    def page(self, hwnd=0, page_only=False):
        if self.hidden:
            self.hidden -= 1
            if not self.hidden:
                self.entries, self.stash = self.stash, None
        out = super().page(hwnd, page_only)
        if out.error or not self.showing or self.form:
            return out

        def add(role, name, rect, ref):
            out.items.append(Element(3000 + len(out.items), role, name, rect=rect, screen_rect=rect, ref=ref))

        if self.editing is not None:
            for role, name, (x, y, w, h), effect in self.header:
                add(role, name, (x, y + (self.shift if self.asking else 0), w, h), ("hdr", name, effect))
        if self.asking:
            own = (self.w(5), self.w(0), self.w(6), self.w(10), f"{self.w(7)}: 3")  # the stand-in's own question
            out.items = [i for i in out.items if not (1000 <= i.n < 3000 and i.name in own and i.screen_rect[1] in (400, 430, 480))]
            for role, name, rect, effect in self.dlg:
                add(role, name, rect, ("dlg", name, effect))
        if self.log:
            for role, name, rect, effect in self.later:
                add(role, name, rect, ("later", name, effect))
        return out

    def fields(self, hwnd=0):
        out = list(super().fields(hwnd))
        if self.editing is not None:
            out += [Element(4000 + n, role, name, value=effect if role == "field" else None, rect=rect, screen_rect=rect)
                    for n, (role, name, rect, effect) in enumerate(self.header) if role == "field"]
        return out

    def press(self, item):
        if isinstance(item.ref, tuple) and item.ref[0] in ("dlg", "later", "hdr"):
            where, name, effect = item.ref
            self.pressed.append(f"{where}:{name}")
            if where != "hdr":
                self.log.append(f"{name}->{effect}")
            if effect == "gone":
                self.every = False
                self._gone()
            elif effect == "all":
                self.every = True
                self._gone()
            elif effect == "mail":
                self.told.append(name)
                self._gone()
            elif effect == "close":
                self.asking = False
            elif effect == "ask" and not self.asking:
                self.every = False
                self._ask()
            elif effect == "vanish":
                self.later = []
            elif effect == "hide":
                self.asking, self.card, self.selected = False, None, None
                self.stash, self.entries, self.hidden = self.entries, [], 5
            elif effect == "shut":
                self.editing = self.card = self.selected = None
            return True
        return super().press(item)


def row(text, *buttons, y=480):
    out = [("text", t, (300, 380 + 24 * n, 400, 22), None) for n, t in enumerate([text] if isinstance(text, str) else text)]
    return out + [("button", name, (300 + 170 * n, y, 160, 30), effect) for n, (name, effect) in enumerate(buttons)]


PLAIN = row("Delete event?", ("Delete", "gone"), ("Cancel", "close"))


@pytest.fixture(autouse=True)
def waits(monkeypatch):
    for name, value in {"ACT_S": 4.0, "GONE_S": 1.0, "DOUBT_S": 0.15}.items():
        monkeypatch.setattr(ch, name, value)
    for name, value in {"SETTLE_S": 0.02, "FRESH_S": 0.05, "MOVE_S": 0.1, "OPEN_S": 0.1, "READ_GAP_S": 0.001, "WAY_S": 0.1,
                        "TIDY_S": 1.0, "_WORKED": {}, "APP_OF": lambda hwnd: ""}.items():
        monkeypatch.setattr(cc, name, value)


def delete(monkeypatch, words=DELETE, *, args=None, **k):
    cal = Ask([LATE], **k)
    desk = Desk(cal, monkeypatch)
    out = desk.say(words, when="today at 10 pm", action="delete", **(args or {}))
    return cal, desk, out


# =========================================================================== A. nobody is told on a yes that did not name them


TELLS = {
    "en a cancellation will be sent": ("en", "A cancellation will be sent to 3 people.", "Delete", "Cancel"),
    "en everyone will be notified": ("en", "Everyone will be notified of this.", "OK", "Cancel"),
    "es": ("es", "Se notificará a los demás.", "Aceptar", "Cancelar"),
    "fr": ("fr", "Les autres personnes seront averties.", "OK", "Annuler"),
    "nl": ("nl", "De anderen krijgen bericht. Iedereen wordt op de hoogte gesteld.", "OK", "Annuleren"),
    "ar": ("ar", "سيتم إعلام الآخرين.", "موافق", "إلغاء"),
    "en an email goes out": ("en", "An email goes to the others in this meeting.", "Continue", "Cancel"),
}


@pytest.mark.parametrize("case", TELLS, ids=list(TELLS))
def test_a_question_that_says_people_are_told_is_not_answered_on_a_yes_for_a_plain_deletion(monkeypatch, case):
    lang, text, yes, no = TELLS[case]
    cal, desk, out = delete(monkeypatch, lang=lang, dlg=row(text, (yes, "mail"), (no, "close")))
    assert cal.told == [] and not cal.deleted and cal.log == [f"{no}->close"], (cal.log, out["summary"])
    assert out["status"] == "asking" and "Other people are in it" in out["data"]["question"], out
    assert len(desk.asked) == 1 and "comes off your calendar" in desk.asked[0][1]  # the yes that did not name them
    # ... and on the user's yes to Voxling's own question, which says that people are told, it is deleted
    cal.selected = None
    out = desk.say("yes", when="today at 10 pm", action="delete")
    assert out["verified"] is True and cal.told == [yes] and out["data"]["sent"] is True, out
    assert "were told that it is cancelled" in out["summary"] and len(desk.asked) == 1


SENDS = {
    "en yes/no": ("en", "Send cancellation to attendees?", "Yes", "No"),
    "en let people know": ("en", "Let people know that it was cancelled?", "Yes", "No"),
    "en send / don't send": ("en", "Send cancellation to attendees?", "Send", "Don't send"),
    "es": ("es", "¿Enviar cancelación a los asistentes?", "Sí", "No"),
    "fr": ("fr", "Envoyer une annulation aux participants ?", "Oui", "Non"),
    "nl": ("nl", "Annulering verzenden naar deelnemers?", "Ja", "Nee"),
    "ar": ("ar", "إرسال الإلغاء إلى الحضور؟", "نعم", "لا"),
}


@pytest.mark.parametrize("case", SENDS, ids=list(SENDS))
def test_asked_whether_to_tell_people_the_answer_is_no_and_the_calendar_says_what_came_of_it(monkeypatch, case):
    """The "no" of such a question deletes the event and tells nobody: what the user said yes to. Voxling said
    "Nothing was changed yet" for it, with the event gone."""
    lang, text, yes, no = SENDS[case]
    cal, desk, out = delete(monkeypatch, lang=lang, dlg=row(text, (yes, "mail"), (no, "gone")))
    assert cal.told == [] and len(cal.deleted) == 1 and cal.log == [f"{no}->gone"], (cal.log, out["summary"])
    assert out["verified"] is True and out["data"]["deleted"] is True and out["data"]["sent"] is False, out
    assert "it is gone" in out["summary"] and "nobody was told" in out["summary"] and "Nothing was changed" not in out["summary"]


def test_a_no_that_only_closes_the_question_leaves_the_event_and_the_user_is_asked(monkeypatch):
    cal, desk, out = delete(monkeypatch, dlg=row("Let people know that it was cancelled?", ("Yes", "mail"), ("No", "close")))
    assert cal.told == [] and not cal.deleted and cal.log == ["No->close"]
    assert out["status"] == "asking" and "Other people are in it" in out["data"]["question"], out


OWN = [("button", "Delete", (700, 60, 60, 30), "ask"), ("button", "Close", (900, 60, 60, 30), "shut")]  # the page's own
def test_a_no_after_which_the_page_is_empty_for_a_moment_is_not_a_deletion(monkeypatch):
    """A page that is drawn anew shows no events for a few readings. The calendar is looked at before anything is said."""
    cal, desk, out = delete(monkeypatch, dlg=row("Let people know that it was cancelled?", ("Yes", "mail"), ("No", "hide")))
    assert cal.told == [] and not cal.deleted and cal.log == ["No->hide"] and len(cal.entries) == 1, out["summary"]
    assert out["status"] == "asking" and "Other people are in it" in out["data"]["question"], out


GUEST_PAGE = [("text", "Sam Example", (100, 200, 200, 22), None), ("field", "Add required attendees", (100, 180, 300, 22), ""),
              ("button", "Remove Sam Example", (300, 200, 20, 20), None), *OWN]
PAGES = {
    "a person who can be removed": GUEST_PAGE,
    "a filled attendees field": [("field", "Required attendees", (100, 180, 300, 22), "sam@example.com"), *OWN],
    "an answer of a guest": [("text", "Sam Example, Accepted", (100, 200, 200, 22), None), *OWN],
    "a count of people": [("text", "3 attendees", (100, 200, 200, 22), None), *OWN],
}


@pytest.mark.parametrize("case", PAGES, ids=list(PAGES))
def test_guests_that_only_the_events_own_page_shows_are_read_before_its_delete_is_pressed(monkeypatch, case):
    """The event's own page is the way the real Teams' deletion went. Its question said "Delete event?" and no more."""
    cal, desk, out = delete(monkeypatch, where="page of its own", header=PAGES[case],
                            dlg=row("Delete event?", ("Delete", "mail"), ("Cancel", "close")))
    assert cal.told == [] and not cal.deleted and "hdr:Delete" not in cal.pressed and cal.log == [], (cal.pressed, out["summary"])
    assert out["status"] == "asking" and "Other people are in it" in out["data"]["question"], out
    assert cal.pressed[-1] == "hdr:Close" and cal.editing is None  # its page is shut again: nothing was changed on it
    out = desk.say("yes", when="today at 10 pm", action="delete")
    assert out["verified"] is True and cal.told == ["Delete"] and out["data"]["sent"] is True, out
    assert cal.pressed.count("hdr:Delete") == 1


def test_an_events_own_page_with_nobody_on_it_is_deleted_as_before(monkeypatch):
    """Its empty "Add required attendees" field, and a Remove of something else, are no guests."""
    page = [("field", "Add required attendees", (100, 180, 300, 22), ""), ("field", "Add optional attendees", (100, 210, 300, 22), ""),
            ("button", "Remove", (300, 240, 60, 20), None), ("text", "Organizer", (100, 150, 100, 20), None), *OWN]
    cal, desk, out = delete(monkeypatch, where="page of its own", header=page, dlg=PLAIN)
    assert out["verified"] is True and len(cal.deleted) == 1 and cal.told == [] and cal.log == ["Delete->gone"], out
    assert "nobody was told" not in out["summary"] and "hdr:Close" not in cal.pressed and "hdr:Remove" not in cal.pressed


def test_with_the_users_yes_for_telling_people_the_question_is_answered(monkeypatch):
    cal = Ask([LATE], guests="mine", dlg=row("A cancellation will be sent to 3 people.", ("Delete", "mail"), ("Cancel", "close")))
    desk = Desk(cal, monkeypatch)
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert "they are told that it is cancelled" in desk.asked[0][1] and out["verified"] is True and cal.told == ["Delete"], out


# =========================================================================== B. a whole series on a yes for one event


SERIES = {
    "the question says all events in the series": row("This will delete all events in the series.", ("Delete", "all"), ("Cancel", "close")),
    "all occurrences": row("All 12 occurrences will be removed.", ("Delete", "all"), ("Cancel", "close")),
    "this / all in the series / Cancel": row("Delete event?", ("Delete this event", "gone"), ("Delete all events in the series", "all"),
                                             ("Cancel", "close")),
    "Delete / Delete series / Cancel": row("Delete event?", ("Delete", "gone"), ("Delete series", "all"), ("Cancel", "close")),
    "es": row("Se eliminarán todos los eventos de la serie.", ("Delete", "all"), ("Cancel", "close")),
    "fr": row("Tous les événements de la série seront supprimés.", ("Delete", "all"), ("Cancel", "close")),
    "nl": row("Alle gebeurtenissen in de reeks worden verwijderd.", ("Delete", "all"), ("Cancel", "close")),
    "ar": row("سيتم حذف جميع الأحداث في السلسلة.", ("Delete", "all"), ("Cancel", "close")),
}


@pytest.mark.parametrize("case", SERIES, ids=list(SERIES))
def test_a_question_that_speaks_of_the_whole_series_is_kept_and_the_user_is_asked_this_one_or_all(monkeypatch, case):
    cal, desk, out = delete(monkeypatch, dlg=SERIES[case])
    assert not cal.deleted and cal.log == ["Cancel->close"], (cal.log, out["summary"])
    assert out["status"] == "asking" and "repeats" in out["data"]["question"], out


def test_only_this_one_was_asked_for_and_the_question_would_delete_them_all(monkeypatch):
    cal, desk, out = delete(monkeypatch, "Delete only this one of the dummy event today at 10 pm", args={"series": "this"},
                            series=True, dlg=SERIES["the question says all events in the series"])
    assert not cal.deleted and "Delete->all" not in cal.log and out["ok"] is False and out.get("verified") is not True, out


def test_the_whole_series_was_asked_for_and_the_button_that_says_all_is_pressed(monkeypatch):
    cal, desk, out = delete(monkeypatch, "Delete the whole series dummy event", args={"series": "all"}, series=True,
                            dlg=row("This repeats", ("Delete event", "gone"), ("Delete all", "all"), ("Cancel", "close")))
    assert cal.log == ["Delete all->all"] and cal.every is True and out["verified"] is True, (cal.log, out)


@pytest.mark.parametrize("text", ["Delete event?", ["Delete event?", "It is one of a recurring series."]], ids=["plain", "says series"])
def test_one_of_a_series_is_deleted_by_a_question_that_does_not_speak_of_them_all(monkeypatch, text):
    cal, desk, out = delete(monkeypatch, "Delete only this one of the dummy event today at 10 pm", args={"series": "this"},
                            series=True, dlg=row(text, ("Delete", "gone"), ("Cancel", "close")))
    assert cal.log == ["Delete->gone"] and out["verified"] is True, (cal.log, out)


# =========================================================================== C. the question is read


OTHER = {
    "Discard changes? Yes/No": row("Discard changes? Your changes will be lost.", ("Yes", "close"), ("No", "close")),
    "unsaved changes: Continue/Cancel": row("You have unsaved changes.", ("Continue", "close"), ("Cancel", "close")),
    "Leave the meeting? OK/Cancel": row("Leave the meeting?", ("OK", "close"), ("Cancel", "close")),
    "it names another event": row("Delete 'Team lunch'?", ("Delete", "close"), ("Cancel", "close")),
    "it names another event, bare yes": row("Delete “Team lunch”?", ("Yes", "close"), ("No", "close")),
}


@pytest.mark.parametrize("case", OTHER, ids=list(OTHER))
def test_a_question_that_is_not_about_deleting_this_event_is_not_answered(monkeypatch, case):
    cal, desk, out = delete(monkeypatch, dlg=OTHER[case])
    assert cal.log == [] and not cal.deleted and out["ok"] is False and out.get("verified") is not True, (cal.log, out)


BARE = {
    "en": ("en", "Delete event?", "Yes", "No"), "en ok": ("en", "Do you want to remove this meeting?", "OK", "Cancel"),
    "en its name": ("en", "Delete \"dummy event\"?", "Yes", "No"),
    "es": ("es", "¿Eliminar el evento?", "Sí", "No"), "fr": ("fr", "Supprimer l'événement ?", "Oui", "Non"),
    "nl": ("nl", "Gebeurtenis verwijderen?", "Ja", "Nee"), "ar": ("ar", "حذف الحدث؟", "نعم", "لا"),
}


@pytest.mark.parametrize("case", BARE, ids=list(BARE))
def test_a_bare_yes_is_given_to_a_question_that_speaks_of_deleting(monkeypatch, case):
    lang, text, yes, no = BARE[case]
    cal, desk, out = delete(monkeypatch, lang=lang, dlg=row(text, (yes, "gone"), (no, "close")))
    assert cal.log == [f"{yes}->gone"] and out["verified"] is True and len(cal.deleted) == 1, (cal.log, out)


def test_one_question_is_answered_for_one_deletion(monkeypatch):
    """"Also delete the chat of this meeting? Yes/No", a moment after the answer: not Voxling's to answer."""
    second = [("text", "Also delete the chat of this meeting?", (300, 580, 400, 22), None),
              ("button", "Yes", (300, 680, 160, 30), "vanish"), ("button", "No", (470, 680, 160, 30), "vanish")]
    cal, desk, out = delete(monkeypatch, dlg=row("Delete event?", ("Delete", "gone"), ("Cancel", "close")), later=second)
    assert cal.log == ["Delete->gone"] and "later:Yes" not in cal.pressed and "later:No" not in cal.pressed, cal.pressed
    again = [("text", "Delete event?", (300, 580, 400, 22), None), ("button", "Delete", (300, 680, 160, 30), "vanish"),
             ("button", "Cancel", (470, 680, 160, 30), "vanish")]
    cal, desk, out = delete(monkeypatch, dlg=row("Delete event?", ("Delete", "close"), ("Cancel", "close")), later=again)
    assert cal.log == ["Delete->close"] and "later:Delete" not in cal.pressed, cal.pressed


def test_the_words_a_question_is_read_by():
    told, series, deleting = ch._tells_people, ch._all_of_them, ch._speaks_of_deleting
    for text in ("A cancellation will be sent", "Everyone will be notified", "Let people know", "We'll email the others",
                 "Se notificará a los demás", "Les autres personnes seront averties", "Iedereen wordt op de hoogte gesteld",
                 "سيتم إعلام الآخرين", "Notify attendees", "An update will be sent"):
        assert told(text), text
    for text in ("Delete event?", "Are you sure?", "This can't be undone.", "Delete this event", "Cancel", "Peoples' Park"):
        assert not told(text) or text == "Peoples' Park", text
    for text in ("This will delete all events in the series.", "All 12 occurrences will be removed.", "the entire series",
                 "todos los eventos de la serie", "tous les événements de la série", "alle gebeurtenissen in de reeks",
                 "جميع الأحداث في السلسلة"):
        assert series(text), text
    for text in ("Delete event?", "This event is part of a series.", "Delete this event"):
        assert not series(text), text
    for text in ("Delete event?", "Remove this meeting?", "¿Eliminar el evento?", "Supprimer l'événement ?",
                 "Gebeurtenis verwijderen?", "حذف الحدث؟", "Cancel this meeting?"):
        assert deleting(text), text
    for text in ("Discard changes?", "Leave the meeting?", "You have unsaved changes.", "Are you sure?"):
        assert not deleting(text), text


# =========================================================================== D. which pair of buttons is the question


NOTICE = [("text", "A new version of Teams is ready", (900, 100, 300, 22), None), ("button", "OK", (900, 130, 80, 30), "notice"),
          ("button", "Close", (1000, 130, 80, 30), "notice")]
PREVIEW = [("text", "Sam Example", (900, 100, 90, 22), None), ("text", "ok", (900, 130, 60, 22), "chat"),
           ("button", "Dismiss", (1000, 130, 80, 30), "notice")]
YES_NO = row("Delete event?", ("Yes", "gone"), ("No", "close"))
PAIRS = {
    "a notice with OK and Close, listed first": (NOTICE + PLAIN, "Delete->gone"),
    "a notice with OK and Close, listed last": (PLAIN + NOTICE, "Delete->gone"),
    "a notice listed first, a question with Yes and No": (NOTICE + YES_NO, "Yes->gone"),
    "a notice listed last, a question with Yes and No": (YES_NO + NOTICE, "Yes->gone"),
    "two questions' worth of Delete and Close: the one listed last": (
        [("button", "Delete", (900, 130, 80, 30), "notice"), ("button", "Close", (1000, 130, 80, 30), "notice")] + PLAIN, "Delete->gone"),
    "words that do not speak of deleting, and a notice listed last": (
        row("Are you sure?", ("Delete", "gone"), ("Cancel", "close")) + NOTICE, "Delete->gone"),
    "a Delete and a Close listed first, and words that do not speak of deleting": (
        [("button", "Delete", (900, 130, 80, 30), "notice"), ("button", "Close", (1000, 130, 80, 30), "notice")]
        + row("Are you sure?", ("Delete", "gone"), ("Cancel", "close")), "Delete->gone"),
    "a text that says Delete beside Dismiss, listed last": (
        row("Are you sure?", ("Delete", "gone"), ("Cancel", "close"))
        + [("text", "Delete", (900, 130, 60, 22), "chat"), ("button", "Dismiss", (1000, 130, 80, 30), "notice")], "Delete->gone"),
    "a notice with Dismiss alone, listed first": (NOTICE[:1] + PREVIEW[2:] + PLAIN, "Delete->gone"),
    "a message's preview that says ok, beside Dismiss": (PREVIEW + PLAIN, "Delete->gone"),
    "a text that says Delete nearer to Cancel than the button": (
        [("text", "Delete event?", (300, 380, 400, 22), None), ("text", "Delete", (300, 480, 160, 30), "chat"),
         ("button", "Cancel", (470, 480, 160, 30), "close"), ("button", "Delete", (640, 480, 160, 30), "gone")], "Delete->gone"),
}


@pytest.mark.parametrize("case", PAIRS, ids=list(PAIRS))
def test_the_question_is_the_pair_that_says_what_it_does_and_its_answer_is_a_button(monkeypatch, case):
    """The keep button was the first one listed, and only what stood beside it counted: a notice's OK was pressed and
    the question never answered; a message's preview got its text pressed (the review's probes)."""
    dlg, want = PAIRS[case]
    cal, desk, out = delete(monkeypatch, dlg=dlg)
    assert cal.log == [want] and out["verified"] is True and len(cal.deleted) == 1, (cal.log, out["summary"])


def test_the_pages_own_delete_that_moved_under_the_question_is_not_pressed_again(monkeypatch):
    page = [("button", "Delete", (700, 60, 60, 30), "ask"), ("button", "Close", (770, 60, 60, 30), "shut")]
    cal, desk, out = delete(monkeypatch, where="page of its own", header=page, shift=16, dlg=PLAIN)
    assert cal.pressed.count("hdr:Delete") == 1 and "hdr:Close" not in cal.pressed and cal.log == ["Delete->gone"], cal.pressed
    assert out["verified"] is True


def test_a_preview_or_a_notice_alone_is_no_question(monkeypatch):
    for dlg in (PREVIEW, NOTICE):
        cal, desk, out = delete(monkeypatch, dlg=dlg)
        assert cal.log == [] and not cal.deleted and out.get("verified") is not True, (cal.log, out["summary"])


def test_a_question_that_tells_people_is_kept_with_its_own_button_not_a_notices(monkeypatch):
    dlg = NOTICE + row("A cancellation will be sent to 3 people.", ("Delete", "mail"), ("Cancel", "close"))
    cal, desk, out = delete(monkeypatch, dlg=dlg)
    assert cal.log == ["Cancel->close"] and cal.told == [] and out["status"] == "asking", (cal.log, out["summary"])
