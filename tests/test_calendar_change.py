"""Delete, move or rename an event (office.calendar_event with an action). 22 Dec 2026: "delete the dummy event today
at 10 pm" clicked and typed through Teams for minutes, renamed instead of deleting, and asked four times.

Stand-ins only: the calendar window of ``test_calendar_check`` with what Teams and Outlook put around an event (its
card, "More options", its page, the "Delete event?" dialog, a name that opens for editing on a second click, repeating
events, meetings with guests), and a made-up classic Outlook. Nothing of the user's Teams, Outlook or mouse is touched.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from voxling.core import access, allow_all, consent
from voxling.core.config import Settings
from voxling.core.safety import SafetyGate
from voxling.core.types import Element
from voxling.skills import calendar_change as ch
from voxling.skills import calendar_check as cc
from voxling.skills import events, office, teams_guests
from voxling.skills.base import SkillContext, load_all
from voxling.skills.runner import DraftTracker, SkillRunner

from tests.test_calendar_check import LATE, MORNING, NOW, TITLE, TODAY, Calendar, at, clock, quick  # noqa: F401

TOMORROW = TODAY + timedelta(days=1)
WORDS = {  # Delete, More options, Edit, this event, all events, the dialog's question, keep it, attendees, repeats
    "en": ("Delete", "More options", "Edit", "This event", "All events in the series", "Delete event?", "Cancel",
           "Attendees", "Occurs every Tuesday", "Cancel meeting", "Send cancellation"),
    "nl": ("Verwijderen", "Meer opties", "Bewerken", "Deze gebeurtenis", "Alle gebeurtenissen in de reeks",
           "Gebeurtenis verwijderen?", "Annuleren", "Deelnemers", "Terugkerend", "Vergadering annuleren",
           "Annulering verzenden"),
    "fr": ("Supprimer", "Plus d'options", "Modifier", "Cet événement", "Tous les événements de la série",
           "Supprimer l’événement ?", "Annuler", "Participants", "Récurrent", "Annuler la réunion",
           "Envoyer l’annulation"),
    "es": ("Eliminar", "Más opciones", "Editar", "Este evento", "Todos los eventos de la serie",
           "¿Eliminar evento?", "Cancelar", "Asistentes", "Se repite", "Cancelar reunión", "Enviar cancelación"),
    "ar": ("حذف", "المزيد من الخيارات", "تحرير", "هذا الحدث", "جميع الأحداث في السلسلة", "هل تريد حذف الحدث؟",
           "إلغاء", "الحضور", "متكرر", "إلغاء الاجتماع", "إرسال الإلغاء"),
}


class EventWindow(Calendar):
    """The calendar with its events' cards, menus, pages and dialogs. ``where``: what holds Delete ("card", "menu" or
    "page"); ``guests``: "" | "mine" | "theirs" | "late" (only the dialog says so); ``series``: the title repeats;
    ``modal``: the dialog hides the page behind it."""

    def __init__(self, entries=(), *, where="card", guests="", series=False, series_late=False, dialog=True, modal=True,
                 works=True, form_ok=True, **kw):
        super().__init__(entries, **kw)
        self.where, self.guests, self.series, self.series_late = where, guests, series, series_late
        self.dialog_on, self.modal, self.works, self.form_ok = dialog, modal, works, form_ok
        self.selected = self.card = self.editing = None  # events (their tuples)
        self.menu = self.asking = self.choosing = self.renaming = False
        self.deleted: list[tuple] = []
        self.told: list[str] = []
        self.renames = 0
        self.values: dict[str, str] = {}
        self.hidden = 0  # how often the card was closed by something else
        self.glimpses = 0  # readings after Delete that show the day, no events, and no dialog yet
        self.strange = False  # the dialog's buttons say something Voxling does not know

    def lose_focus(self):
        """Voxling's question came in front: the card closes, the event stays selected."""
        self.card, self.menu = None, False
        self.hidden += 1

    def w(self, i):
        return WORDS[self.lang][i]

    def page(self, hwnd=0, page_only=False):
        out = super().page(hwnd, page_only)
        if out.error or not self.showing or self.form:
            return out
        if self.asking and self.glimpses:
            self.glimpses -= 1
            out.items = [i for i in out.items if not any(e[0] in i.name for e in self.entries)]
            return out
        if self.editing is not None or ((self.asking or self.choosing) and self.modal):
            out.items, out.scrollers = [], []
            out.offscreen = set()

        def add(role, name, rect):
            out.items.append(Element(1000 + len(out.items), role, name, rect=rect, screen_rect=rect, ref=name))

        if self.renaming:
            x, y, w, h = next(i.screen_rect for i in out.items if TITLE in i.name)
            add("field", "", (x + 10, y + 5, w - 20, h - 10))
        if self.card is not None:
            title, d, a, b = self.card
            add("text", title, (300, 300, 200, 30))
            add("text", f"{clock(a, self.lang)} - {clock(b, self.lang)}", (300, 330, 200, 20))
            if self.series and not self.series_late:
                add("text", self.w(8), (300, 350, 200, 20))
            if self.guests in ("mine", "theirs"):
                add("text", self.w(7), (300, 370, 200, 20))
                add("text", "Sam", (300, 390, 200, 20))
            if self.guests == "theirs":
                add("button", {"en": "Accept"}.get(self.lang, "Accept"), (300, 420, 80, 30))
            else:
                add("button", self.w(2), (300, 420, 80, 30))
            if self.where == "card":
                add("button", self.w(9) if self.guests == "mine" else self.w(0), (400, 420, 80, 30))
            add("button", self.w(1), (500, 420, 40, 30))
        if self.menu:
            add("menuitem", {"en": "Duplicate"}.get(self.lang, "X"), (500, 460, 120, 30))
            if self.where == "menu":
                add("menuitem", self.w(9) if self.guests == "mine" else self.w(0), (500, 490, 120, 30))
            add("menuitem", "Print", (500, 520, 120, 30))
        if self.editing is not None:
            add("button", "Save", (600, 60, 60, 30))
            if self.where == "page":
                add("button", self.w(0), (700, 60, 60, 30))
            add("button", "Discard changes", (800, 60, 60, 30))
            add("text", self.values["title"], (100, 20, 200, 20))
        if self.choosing:
            add("menuitem", self.w(3), (400, 470, 200, 30))
            add("menuitem", self.w(4), (400, 500, 200, 30))
        if self.asking and self.strange:
            add("text", "Hmm?", (400, 400, 300, 30))
            add("button", "Do it", (400, 480, 80, 30))
        elif self.asking:
            add("text", self.w(5), (400, 400, 300, 30))
            if self.guests in ("mine", "late"):
                add("text", f"{self.w(7)}: 3", (400, 430, 300, 30))
                add("button", self.w(10), (400, 480, 120, 30))
            else:
                add("button", self.w(0), (400, 480, 80, 30))
            add("button", self.w(6), (560, 480, 80, 30))
        return out

    def press(self, item):
        name = item.name
        if self.asking:
            self.pressed.append(name)
            if name == self.w(6):
                self.asking = False
            elif name in (self.w(0), self.w(10)):
                if name == self.w(10):
                    self.told.append("Sam")
                self._gone()
            return True
        if self.choosing:
            self.pressed.append(name)
            self.every = name == self.w(4)
            self.choosing = False
            self._ask()
            return True
        hit = next((e for e in self.entries if item.role == "button" and e[0] in name
                    and clock(e[2], self.lang) in name and item.screen_rect[2] > 200), None)
        if hit is not None:
            self.pressed.append(f"event {hit[0]}")
            if self.selected == hit:
                self.renaming, self.card = True, None
            else:
                self.selected = self.card = hit
            return True
        if self.card is not None or self.editing is not None:
            if name in (self.w(0), self.w(9)):
                self.pressed.append(name)
                self.every = False
                if self.series:
                    self.choosing = True
                else:
                    self._ask()
                return True
            if name == self.w(1):
                self.pressed.append(name)
                self.menu = True
                return True
            if name == self.w(2):
                self.pressed.append(name)
                self.editing, self.card = self.card, None
                title, d, a, b = self.editing
                self.values = {"title": title, "start date": f"{d.month}/{d.day}/{d.year}", "start time": clock(a),
                               "end date": f"{d.month}/{d.day}/{d.year}", "end time": clock(b)}
                return True
            if name == "Save":
                self.pressed.append(name)
                if self.form_ok:
                    self._save()
                return True
        return super().press(item)

    def _ask(self):
        if self.dialog_on:
            self.asking = True
        else:
            self._gone()

    def _gone(self):
        self.asking = self.menu = False
        hit = self.card or self.editing
        self.card = self.editing = self.selected = None
        if self.works:
            gone = [e for e in self.entries if e == hit or (self.every and e[0] == hit[0])]
            self.deleted += gone
            self.entries = [e for e in self.entries if e not in gone]

    def _save(self):
        v = self.values
        start = datetime.strptime(f"{v['start date']} {v['start time']}", "%m/%d/%Y %I:%M %p")
        end = datetime.strptime(f"{v['end date']} {v['end time']}", "%m/%d/%Y %I:%M %p")
        self.entries = [e for e in self.entries if e != self.editing] + [
            (v["title"], start.date(), start.hour * 60 + start.minute, end.hour * 60 + end.minute)]
        self.editing = self.selected = None

    # the hands' own

    def fields(self, hwnd):
        if self.editing is None:
            return []
        out = [Element(i, "field" if key == "title" else "combobox", name, value=self.values[key], ref=key)
               for i, (key, name) in enumerate((("title", "Add title"), ("start date", "Start date"),
                                                ("start time", "Start time"), ("end date", "End date"),
                                                ("end time", "End time")), 1)]
        return out + [Element(9, "button", "Save", screen_rect=(600, 60, 60, 30), ref="Save")]

    def fill(self, item, text):
        old = dict(self.values)
        self.values[item.ref] = text
        if item.ref == "start time":  # Teams moves the end with the start
            at_, was, end = (datetime.strptime(x, "%I:%M %p") for x in (text, old["start time"], old["end time"]))
            self.values["end time"] = f"{at_ + (end - was):%I:%M %p}".lstrip("0")
        if item.ref == "start date":
            self.values["end date"] = text

    def leave(self, item):
        if self.renaming:
            self.renaming, self.selected = False, None


class Desk:
    """One conversation with the made-up window: what was asked, and what came of a call."""

    def __init__(self, cal, monkeypatch, *, app="ms-teams", title="Calendar | Microsoft Teams", settings=None, gate=None):
        window = SimpleNamespace(hwnd=5, app=app, title=title, own=False)
        monkeypatch.setattr(cc, "READER", lambda: cal)
        monkeypatch.setattr(ch, "HANDS", lambda: cal)
        monkeypatch.setattr(teams_guests, "HANDS", lambda: cal)
        monkeypatch.setattr(events.browsers, "WINDOWS", lambda: [window])
        monkeypatch.setattr(events, "FRONT", lambda: window)
        monkeypatch.setattr(events, "TEAMS_APPS", lambda: events.TeamsApps(new_progid="AppX" + "a" * 32))
        load_all()
        self.cal, self.asked = cal, []
        self.runner = SkillRunner(settings or Settings(), gate=gate) if gate else SkillRunner(settings or Settings())
        self.answer = True

    def say(self, words, answer=True, **args):
        async def confirm(request):
            from voxling.core import guest_card

            self.asked.append((str(request["title"]), str(request["detail"]), request["kind"]))
            card = guest_card.of(request)
            if card is not None and answer is True:
                guest_card.press(card["token"])  # a yes to a guest card is the press of its own Yes button
            if self.cal is not None:
                self.cal.lose_focus()
            return answer

        self.runner.drafts = DraftTracker(words)
        return asyncio.run(self.runner.call(events.NAME, {"title": TITLE, **args}, mode="background", confirm=confirm))


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(ch, "GAP_S", 0.001)
    monkeypatch.setattr(ch, "OPEN_S", 0.1)
    monkeypatch.setattr(ch, "FORM_S", 0.3)
    monkeypatch.setattr(ch, "FILL_S", 0.1)
    monkeypatch.setattr(ch, "ACT_S", 1.0)
    monkeypatch.setattr(ch, "GONE_S", 0.3)
    monkeypatch.setattr(office, "OUTLOOK_DESKTOP", lambda: False)
    consent.drop()
    yield
    consent.drop()


DELETE = "Delete the dummy event today at 10 pm"


# =========================================================================== delete


@pytest.mark.parametrize("where", ["card", "menu", "page"])
@pytest.mark.parametrize("dialog", [True, False])
def test_delete_asks_once_and_looks_again(monkeypatch, where, dialog):
    cal = EventWindow([MORNING, LATE], where=where, dialog=dialog)
    desk = Desk(cal, monkeypatch)
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert out["ok"] and out["verified"] is True, out
    assert desk.asked == [('Delete "dummy event", today at 22:00', "It comes off your calendar.", "delete")]
    assert cal.deleted == [LATE] and cal.entries == [MORNING] and not cal.renames and not cal.told
    assert out["data"]["deleted"] is True and "it is gone" in out["seen"] and "Sam" not in str(out)


@pytest.mark.parametrize("lang", list(WORDS))
def test_delete_in_every_language(monkeypatch, lang):
    cal = EventWindow([LATE], where="menu", lang=lang)
    desk = Desk(cal, monkeypatch)
    assert desk.say(DELETE, when="today at 10 pm", action="delete")["verified"] is True
    assert cal.deleted == [LATE] and len(desk.asked) == 1


def test_a_no_deletes_nothing(monkeypatch):
    cal = EventWindow([LATE])
    desk = Desk(cal, monkeypatch)
    out = desk.say(DELETE, answer=False, when="today at 10 pm", action="delete")
    assert not out["ok"] and out["status"] == "declined" and not cal.deleted and WORDS["en"][0] not in cal.pressed


def test_an_event_that_is_not_there_is_never_asked_about(monkeypatch):
    desk = Desk(EventWindow([MORNING]), monkeypatch)
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert not out["ok"] and not desk.asked and "is not on the calendar" in out["summary"]


def test_a_selected_event_opens_its_name_for_editing_and_is_left_alone(monkeypatch):
    cal = EventWindow([LATE])
    cal.selected = LATE  # the user clicked it before
    desk = Desk(cal, monkeypatch)
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert out["verified"] is True and cal.deleted == [LATE] and not cal.renaming and not cal.renames
    assert cal.pressed.count("event dummy event") >= 2


def test_a_card_that_is_still_open_is_used_as_it_is(monkeypatch):
    cal = EventWindow([LATE])
    cal.lose_focus = lambda: None
    desk = Desk(cal, monkeypatch)
    assert desk.say(DELETE, when="today at 10 pm", action="delete")["verified"] is True
    assert cal.pressed == ["event dummy event", "Delete", "Delete"]


def test_several_that_fit_are_asked_about_once_and_the_answer_is_the_yes(monkeypatch):
    early = at(TODAY, "18:00", "18:30")
    cal = EventWindow([early, LATE])
    desk = Desk(cal, monkeypatch)
    out = desk.say("Delete the dummy event today", when="today", action="delete")
    assert out["status"] == "asking" and "at 18:00, 22:00. Which one" in out["data"]["question"] and not desk.asked
    out = desk.say("The 10 pm one", when="today at 10 pm", action="delete")
    assert out["verified"] is True and cal.deleted == [LATE] and not desk.asked


def test_a_card_of_another_time_is_never_deleted(monkeypatch):
    """The app opened the 18:00 event of that name, not the 22:00 one the user said yes to."""
    early = at(TODAY, "18:00", "18:30")
    cal = EventWindow([early, LATE])
    press = cal.press
    cal.press = lambda item: press(next((i for i in cal.page().items if f"{TITLE}, 6:00 PM" in i.name), item)
                                   if TITLE in item.name else item)
    desk = Desk(cal, monkeypatch)
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert not out["ok"] and "another time" in out["summary"] and not cal.deleted
    with pytest.raises(ch.Stuck, match="another time"):
        cal.lose_focus()
        cal.selected = None
        ch._Window(cal, 5, {"day": TODAY.isoformat(), "title": TITLE, "at": "22:00"}).open()


@pytest.mark.parametrize("said,gone", [("the first one", 0), ("the second one", 1), ("the last one", 1)])
def test_which_one_can_be_said_by_its_place(monkeypatch, said, gone):
    both = [at(TODAY, "18:00", "18:30"), LATE]
    cal = EventWindow(both)
    desk = Desk(cal, monkeypatch)
    desk.say("Delete the dummy event today", when="today", action="delete")
    desk.say(said, when="today", action="delete")
    assert cal.deleted == [both[gone]] and not desk.asked


@pytest.mark.parametrize("glimpses", [1, 2, 3])
def test_a_page_read_while_the_dialog_opens_does_not_count_as_gone(monkeypatch, glimpses):
    """Edge, once in a few runs: the day was there, its events were not, and the dialog was not there yet."""
    cal = EventWindow([MORNING, LATE])
    cal.glimpses = glimpses
    desk = Desk(cal, monkeypatch)
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert out["verified"] is True and cal.deleted == [LATE] and not cal.asking and len(desk.asked) == 1


def test_a_dialog_nobody_can_read_is_told_as_not_confirmed(monkeypatch):
    cal = EventWindow([LATE])
    cal.strange = True
    desk = Desk(cal, monkeypatch)
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert out["status"] == "failed" and not cal.deleted and "Not confirmed" in out["summary"]
    assert "left the page" not in out["summary"] and "should be gone" not in out["summary"]
    assert "screen_job" in out["summary"] and consent.take(f"Delete the event {TITLE}") is not None


def test_a_line_that_lists_the_whole_day_is_no_second_event(monkeypatch):
    cal = EventWindow([MORNING, LATE], extra=[("text", "Today: Budget 9:00 AM; dummy event 10:00 PM")])
    desk = Desk(cal, monkeypatch)
    assert desk.say("Delete the dummy event today", when="today", action="delete")["verified"] is True
    assert cal.deleted == [LATE] and len(desk.asked) == 1


def test_the_models_own_choice_is_no_answer(monkeypatch):
    """The model calls again by itself with a time, and the user has said nothing: the question comes."""
    cal = EventWindow([at(TODAY, "18:00", "18:30"), LATE])
    desk = Desk(cal, monkeypatch)
    desk.say("Delete the dummy event today", when="today", action="delete")
    desk.say("Delete the dummy event today", answer=False, when="today at 6 pm", action="delete")
    assert len(desk.asked) == 1 and not cal.deleted
    desk = Desk(cal, monkeypatch)
    desk.say("Delete the dummy event today", when="today", action="delete")
    desk.say("no, leave them", answer=False, when="today at 6 pm", action="delete")  # a no is no yes
    assert len(desk.asked) == 1 and not cal.deleted


def test_another_time_is_said_before_anything_is_deleted(monkeypatch):
    cal = EventWindow([at(TODAY, "21:00", "21:30")])
    desk = Desk(cal, monkeypatch)
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert out["status"] == "asking" and "is at 21:00, not 22:00" in out["data"]["question"] and not cal.deleted
    assert desk.say("yes", when="today at 9 pm", action="delete")["verified"] is True and not desk.asked


@pytest.mark.parametrize("answer,left", [("just this one", 1), ("all of them", 0)])
def test_a_repeating_event_asks_this_one_or_all(monkeypatch, answer, left):
    cal = EventWindow([LATE, at(TOMORROW, "22:00", "22:30")], series=True)
    desk = Desk(cal, monkeypatch)
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert out["status"] == "asking" and "repeats. Only the one on" in out["data"]["question"] and not cal.deleted
    out = desk.say(answer, when="today at 10 pm", action="delete", series="all" if not left else "this")
    assert out["verified"] is True and len(cal.entries) == left and not desk.asked
    assert ("whole series" in out["summary"]) is (not left)


def test_an_answer_that_comes_after_the_request_it_belongs_to_is_read_on_its_own(monkeypatch):
    """The live conversation goes on with "<the request> <the answer>" as the user's words."""
    cal = EventWindow([LATE, at(TOMORROW, "22:00", "22:30")], series=True)
    desk = Desk(cal, monkeypatch)
    desk.say(DELETE, when="today at 10 pm", action="delete")
    out = desk.say(f"{DELETE} all of them", when="today at 10 pm", action="delete")
    assert out["verified"] is True and not cal.entries and not desk.asked


def test_a_series_only_the_app_knows_about_is_asked_then(monkeypatch):
    cal = EventWindow([LATE, at(TOMORROW, "22:00", "22:30")], series=True, series_late=True)
    desk = Desk(cal, monkeypatch)
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert out["status"] == "asking" and "repeats" in out["data"]["question"] and not cal.deleted
    assert len(desk.asked) == 1  # the normal question; nobody knew that it repeats


def test_guests_are_told_only_after_a_question_that_says_so(monkeypatch):
    cal = EventWindow([LATE], guests="mine")
    desk = Desk(cal, monkeypatch)
    out = desk.say(DELETE, answer=False, when="today at 10 pm", action="delete")
    assert "they are told that it is cancelled" in desk.asked[0][1] and not cal.told and not cal.deleted
    cal.selected = None
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert out["verified"] is True and cal.told == ["Sam"] and out["data"]["sent"] is True
    assert "were told that it is cancelled" in out["summary"]


def test_guests_only_the_dialog_names_stop_the_deletion_and_ask_again(monkeypatch):
    cal = EventWindow([LATE], guests="late")
    desk = Desk(cal, monkeypatch)
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert out["status"] == "asking" and "Other people are in it" in out["data"]["question"]
    assert not cal.told and not cal.deleted and cal.pressed[-1] == "Cancel"
    out = desk.say("yes", when="today at 10 pm", action="delete")
    assert out["verified"] is True and cal.told == ["Sam"] and len(desk.asked) == 1


def test_someone_elses_meeting_says_that_they_may_be_told(monkeypatch):
    cal = EventWindow([LATE], guests="theirs")
    desk = Desk(cal, monkeypatch)
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert "Someone else made this meeting" in desk.asked[0][1] and out["verified"] is True and out["data"]["sent"] is False


def test_deleted_is_never_said_while_it_is_still_there(monkeypatch):
    cal = EventWindow([LATE], works=False)
    desk = Desk(cal, monkeypatch)
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert not out["ok"] and out["verified"] is False and "Not deleted" in out["summary"]


def test_without_a_delete_button_the_screen_worker_goes_on_with_the_same_yes(monkeypatch):
    cal = EventWindow([LATE], where="nowhere")
    desk = Desk(cal, monkeypatch)
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert not out["ok"] and "screen_job" in out["summary"] and "do not ask them again" in out["summary"]
    job = out["summary"].split('"')[1]
    assert "Delete the event dummy event on Tuesday 22 December 2026 at 22:00" in job
    yes = consent.take(job)
    assert yes is not None and yes.kind == "delete" and yes.clock == "22:00" and consent.take(job) is None


def test_allow_everything_still_asks(monkeypatch):
    for settings in (Settings(allow_all="always"), Settings(confirmations=False)):
        cal = EventWindow([LATE])
        desk = Desk(cal, monkeypatch, settings=settings)
        desk.say(DELETE, answer=False, when="today at 10 pm", action="delete")
        assert len(desk.asked) == 1 and not cal.deleted
        assert (str(allow_all.NOTES[allow_all.EVENTS]) in desk.asked[0][1]) is settings.confirmations


def test_a_blocked_teams_is_never_opened_and_ask_first_asks_for_a_change(monkeypatch):
    for level, fine in ((access.BLOCK, False), (access.ASK, True)):
        settings = Settings(app_permissions={"ms-teams": level})
        a = access.Access(settings, layers=lambda: [])
        monkeypatch.setattr(access, "current", lambda a=a: a)
        cal = EventWindow([LATE])
        desk = Desk(cal, monkeypatch, settings=settings, gate=SafetyGate(confirmations=True, access=a))
        out = desk.say("Rename it to lunch", when="today at 10 pm", action="change", new_title="lunch")
        assert out["ok"] is fine and bool(desk.asked) is fine and bool(cal.pressed) is fine


# =========================================================================== change


def test_moving_an_event_fills_its_form_and_checks_the_calendar(monkeypatch):
    cal = EventWindow([LATE])
    desk = Desk(cal, monkeypatch)
    out = desk.say("Move the dummy event from today at 10 pm to tomorrow at 9 am", when="today at 10 pm",
                   action="change", new_when="tomorrow at 9 am")
    assert out["ok"] and out["verified"] is True and not desk.asked, out
    assert cal.entries == [at(TOMORROW, "09:00", "09:30")] and cal.pressed.count("Save") == 1
    assert "2026" in out["summary"] and "09:00" in out["seen"]


@pytest.mark.parametrize("said,when,new_when,want", [
    ("Move the dummy event to 11 pm", "today at 10 pm", "11 pm", at(TODAY, "23:00", "23:30")),
    ("Move the dummy event to tomorrow at 9 am", "today at 10 pm", "tomorrow at 9 am", at(TOMORROW, "09:00", "09:30")),
    ("Move the dummy event to tomorrow", "today at 10 pm", "tomorrow", at(TOMORROW, "22:00", "22:30")),
    ("Make the dummy event 9 to 11 pm", "today at 10 pm", "9 pm to 11 pm", at(TODAY, "21:00", "23:00")),
])
def test_the_new_time_in_the_users_words(monkeypatch, said, when, new_when, want):
    """The runner reads "to 11 pm" as the event's own time: the event is found all the same."""
    cal = EventWindow([LATE])
    desk = Desk(cal, monkeypatch)
    out = desk.say(said, when=when, action="change", new_when=new_when)
    assert out["verified"] is True and cal.entries == [want] and not desk.asked, out


def test_renaming(monkeypatch):
    cal = EventWindow([LATE])
    desk, undo = Desk(cal, monkeypatch), []
    monkeypatch.setattr(desk.runner, "_note", lambda name, args, out, steps, **kw: undo.extend(steps or ()))
    out = desk.say("Rename the dummy event today at 10 pm to team lunch", when="today at 10 pm", action="change",
                   new_title="team lunch")
    assert out["verified"] is True and cal.entries == [("team lunch", *LATE[1:])]
    back, = undo
    assert back["args"]["new_title"] == TITLE and back["args"]["title"] == "team lunch"


def test_a_form_that_does_not_take_the_time_is_not_saved(monkeypatch):
    cal = EventWindow([LATE])
    cal.fill = lambda item, text: None  # changes nothing
    desk = Desk(cal, monkeypatch)
    out = desk.say("Move it to 11 pm", when="today at 10 pm", action="change", new_when="11 pm")
    assert not out["ok"] and "NOT saved" in out["summary"] and "Save" not in cal.pressed and cal.entries == [LATE]


def test_a_meeting_with_guests_stays_open_for_the_user_to_send(monkeypatch):
    """In Outlook on the web. In Teams Voxling asks, and sends it after a yes (``test_teams_move``)."""
    cal = EventWindow([LATE], guests="mine")
    desk = Desk(cal, monkeypatch, app="chrome", title="Calendar - Outlook - Google Chrome")
    out = desk.say("Move it to 11 pm", when="today at 10 pm", action="change", new_when="11 pm")
    assert out["ok"] and "NOT saved" in out["summary"] and "Save" not in cal.pressed and not cal.told


def test_changing_a_series_asks_which(monkeypatch):
    cal = EventWindow([LATE], series=True)
    desk = Desk(cal, monkeypatch)
    out = desk.say("Rename it to lunch", when="today at 10 pm", action="change", new_title="lunch", series="all")
    assert out["status"] == "asking" and "repeats" in out["data"]["question"] and cal.entries == [LATE]


@pytest.mark.parametrize("shown,was,now,is_date,want", [
    ("12/22/2026", datetime(2026, 12, 22), datetime(2027, 1, 5), True, "1/5/2027"),
    ("22/12/2026", datetime(2026, 12, 22), datetime(2027, 1, 5), True, "05/01/2027"),
    ("22-12-2026", datetime(2026, 12, 22), datetime(2027, 1, 5), True, "05-01-2027"),
    ("2026-12-22", datetime(2026, 12, 22), datetime(2027, 1, 5), True, "2027-01-05"),
    ("Tue, Dec 22, 2026", datetime(2026, 12, 22), datetime(2027, 1, 5), True, "Tue, Jan 5, 2027"),
    ("3/3/2027", datetime(2027, 3, 3), datetime(2027, 3, 5), True, ""),  # day or month first? never a guess
    ("10:00 PM", datetime(2026, 12, 22, 22), datetime(2026, 12, 22, 9), False, "9:00 AM"),
    ("22:00", datetime(2026, 12, 22, 22), datetime(2026, 12, 22, 9), False, "09:00"),
    ("tomorrow", datetime(2026, 12, 22), datetime(2026, 12, 23), True, ""),
])
def test_a_field_gets_the_new_time_in_its_own_form(shown, was, now, is_date, want):
    got = ch._like(shown, was, now, is_date)
    assert ch._plain(got) == ch._plain(want) and (is_date or got == want)


def test_making_an_event_needs_no_look(monkeypatch):
    args = {"title": TITLE, "when": "today at 10 pm"}
    ctx = SkillContext(settings=Settings(), opened_tabs={})
    assert asyncio.run(ch.prepare(args, ctx)) == args
    practice = SkillContext(settings=Settings(), opened_tabs={}, mode="dry-run")
    assert asyncio.run(ch.prepare({**args, "action": "delete"}, practice)) == {**args, "action": "delete"}


# =========================================================================== classic Outlook (a made-up one)


class Item:
    def __init__(self, box, title, start, minutes=30, *, status=0, series=None):
        self.box, self.Subject, self.Start, self.series = box, title, start, series
        self.End = start + timedelta(minutes=minutes)
        self.MeetingStatus, self.EntryID = status, f"id-{title}" if series else f"id-{title}-{start}"
        self.IsRecurring = series is not None
        self.saved = self.sent = self.shown = False

    @property
    def Parent(self):
        return self.series

    def Delete(self):
        self.box.items.remove(self)
        self.box.deleted.append(self)

    def Save(self):
        self.saved = True

    def Send(self):
        assert self.MeetingStatus == 5 and self.saved
        self.sent = True
        self.box.sent.append(self)

    def Display(self, modal):
        self.shown = True


class Series:
    MeetingStatus = 0

    def __init__(self, box, title):
        self.box, self.Subject = box, title

    def Delete(self):
        gone = [i for i in self.box.items if i.series is self]
        self.box.deleted.append(self)
        self.box.items[:] = [i for i in self.box.items if i not in gone]

    def Save(self):
        for i in self.box.items:
            if i.series is self:
                i.Subject = self.Subject


class Box:
    """The calendar folder: its items by day, as Outlook gives them with recurrences included."""

    Name = "Outlook"

    def __init__(self):
        self.items, self.deleted, self.sent = [], [], []
        self.reads_dates = 0  # how many date forms this Outlook refuses first

    def GetNamespace(self, _name):
        return self

    def GetDefaultFolder(self, kind):
        assert kind == 9
        return SimpleNamespace(Items=self._items())

    def _items(self):
        box = self

        class Items:
            IncludeRecurrences = False

            def Sort(self, by):
                assert by == "[Start]"

            def Restrict(self, text):
                if box.reads_dates:
                    box.reads_dates -= 1
                    raise ValueError("Cannot parse condition")
                assert self.IncludeRecurrences and text.startswith("[Start] >= '")
                found = iter(sorted(box.items, key=lambda i: i.Start))
                return SimpleNamespace(GetFirst=lambda: next(found, None), GetNext=lambda: next(found, None))

        return Items()


@pytest.fixture
def outlook(monkeypatch):
    class Com(office.ComLayer):
        def __init__(self):
            self.app = Box()

        def call(self, fn, timeout):
            return fn()

        def active(self, progid):
            return self.app if progid == office.OUTLOOK else None

        def create(self, progid):
            return self.app

    layer = Com()
    previous = office.use_com_layer(layer)
    desk = Desk(None, monkeypatch, app="outlook", title="Calendar - Outlook")
    monkeypatch.setattr(office, "OUTLOOK_DESKTOP", lambda: True)
    yield layer.app, desk
    office.use_com_layer(previous)


TEN = datetime(2026, 12, 22, 22, 0)


def test_outlook_deletes_through_its_object_model_after_one_question(outlook):
    box, desk = outlook
    keep, gone = Item(box, "Budget", TEN), Item(box, TITLE, TEN)
    box.items += [keep, gone]
    box.reads_dates = 1
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert out["verified"] is True and box.deleted == [gone] and box.items == [keep] and not box.sent
    assert desk.asked == [('Delete "dummy event", today at 22:00', "Outlook keeps it in Deleted Items.", "delete")]


@pytest.mark.parametrize("answer,left", [("only this one", 1), ("the whole series", 0)])
def test_outlook_asks_about_a_series(outlook, answer, left):
    box, desk = outlook
    series = Series(box, TITLE)
    box.items += [Item(box, TITLE, TEN, series=series), Item(box, TITLE, TEN + timedelta(days=7), series=series)]
    assert desk.say(DELETE, when="today at 10 pm", action="delete")["status"] == "asking"
    out = desk.say(answer, when="today at 10 pm", action="delete")
    assert out["verified"] is True and len(box.items) == left and not desk.asked


def test_outlook_sends_a_cancellation_only_after_the_yes_that_said_so(outlook):
    box, desk = outlook
    mine = Item(box, TITLE, TEN, status=1)
    box.items.append(mine)
    desk.say(DELETE, answer=False, when="today at 10 pm", action="delete")
    assert not box.sent and not box.deleted and "they are told that it is cancelled" in desk.asked[0][1]
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert box.sent == [mine] and box.deleted == [mine] and out["data"]["sent"] is True


def test_outlook_takes_someone_elses_meeting_off_the_calendar_and_sends_nothing(outlook):
    box, desk = outlook
    box.items.append(Item(box, TITLE, TEN, status=3))
    out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert out["verified"] is True and not box.sent and "only comes off your calendar" in desk.asked[0][1]


def test_outlook_moves_and_renames_and_leaves_a_meeting_open(outlook):
    box, desk = outlook
    item = Item(box, TITLE, TEN)
    box.items.append(item)
    out = desk.say("Move it to 11 pm", when="today at 10 pm", action="change", new_when="11 pm", new_title="lunch")
    assert out["verified"] is True and item.saved and (item.Subject, item.Start, item.End) == (
        "lunch", TEN + timedelta(hours=1), TEN + timedelta(minutes=90))
    meeting = Item(box, TITLE, TEN, status=1)
    box.items.append(meeting)
    out = desk.say("Move it to 11 pm", when="today at 10 pm", action="change", new_when="11 pm")
    assert meeting.shown and not meeting.saved and not meeting.sent and "NOT saved" in out["summary"]


def test_nothing_from_the_calendar_reaches_the_log(monkeypatch, caplog):
    import logging

    with caplog.at_level(logging.INFO, logger="voxling"):
        desk = Desk(EventWindow([MORNING, LATE], where="menu"), monkeypatch)
        desk.say(DELETE, when="today at 10 pm", action="delete")
    assert "dummy" not in caplog.text and "Sam" not in caplog.text and "Budget" not in caplog.text


# =========================================================================== "the dummy event", called "dummy"


@pytest.mark.parametrize("said, title, want", [
    (DELETE, "dummy", ["dummy event", "dummy"]), (DELETE, "dummy event", ["dummy event", "dummy"]),
    (DELETE, "Dummy", ["Dummy event", "Dummy"]), ("Delete the budget meeting", "Budget", ["Budget meeting", "Budget"]),
    ("Delete the standup today", "standup", ["standup"]), ("احذف اجتماع الميزانية اليوم", "الميزانية", ["اجتماع الميزانية", "الميزانية"]),
    ("Delete the event", "event", ["event"]), ("", "dummy", ["dummy"])])
def test_the_names_an_event_can_have(said, title, want):
    assert cc.likely_names(title, said) == want


@pytest.mark.parametrize("title", ["dummy", "Dummy", "dummy event", "Dummy Event"])
def test_the_dummy_event_is_found_by_either_name(monkeypatch, title):
    cal = EventWindow([MORNING, LATE])
    desk = Desk(cal, monkeypatch)
    out = desk.say(DELETE, title=title, when="today at 10 pm", action="delete")
    assert out["ok"] and out["verified"] is True and cal.deleted == [LATE] and cal.entries == [MORNING], out
    assert desk.asked == [('Delete "dummy event", today at 22:00', "It comes off your calendar.", "delete")]


def test_a_name_that_is_nowhere_is_told_as_it_was_given(monkeypatch):
    desk = Desk(EventWindow([MORNING]), monkeypatch)
    out = desk.say(DELETE, title="dummy", when="today at 10 pm", action="delete")
    assert not out["ok"] and not desk.asked and out["data"]["found"] is False and '"dummy" on' in out["summary"]


def test_outlook_finds_the_dummy_event_by_either_name(outlook):
    box, desk = outlook
    keep, gone = Item(box, "Budget", TEN), Item(box, "Dummy event", TEN)
    box.items += [keep, gone]
    out = desk.say(DELETE, title="dummy", when="today at 10 pm", action="delete")
    assert out["verified"] is True and box.deleted == [gone] and box.items == [keep] and len(desk.asked) == 1


def test_a_look_finds_the_dummy_event_by_either_name(monkeypatch):
    desk = Desk(EventWindow([MORNING, LATE]), monkeypatch)
    desk.runner.drafts = DraftTracker("Is the dummy event on my calendar today at 10 pm?")
    out = asyncio.run(desk.runner.call(cc.NAME, {"title": "dummy", "when": "today at 10 pm"}, mode="background"))
    assert out["ok"] and out["data"]["found"] is True and out["data"]["title"] == "dummy event", out
    out = asyncio.run(desk.runner.call(cc.NAME, {"title": "lunch", "when": "today at 10 pm"}, mode="background"))
    assert out["data"]["found"] is False and out["data"]["title"] == "lunch"


# =========================================================================== a call that does not say what to do


@pytest.mark.parametrize("said, args, want", [
    (DELETE, {}, "delete"), ("Cancel my dummy event tonight", {}, "delete"), ("Take the dummy event off my calendar", {}, "delete"),
    ("Remove the dummy event from my schedule", {}, "delete"), ("Borra el evento dummy event de hoy", {}, "delete"),
    ("Supprime l'événement dummy event", {}, "delete"), ("Verwijder dummy event van vanavond", {}, "delete"),
    ("احذف dummy event اليوم", {}, "delete"), ("Delete the dummy event you made", {}, "delete"),
    ("Move the dummy event to 4 pm", {"new_when": "4 pm"}, "change"), ("Call it Lunch", {"new_title": "Lunch"}, "change"),
    ("Move the dummy event to 4 pm", {}, "?"), ("انقل dummy event للساعة 4", {}, "?"),
    ("Delete the budget meeting and make a dummy event at 4 pm", {}, "?"),
    ("Create an event called dummy event today at 10 pm", {}, ""), ("dummy event tonight at 10", {}, ""), ("", {}, ""),
    ("Schedule dummy event for tomorrow", {}, ""), ("Pon dummy event mañana a las 4", {}, ""),
    (DELETE, {"action": "make"}, "make"), ("Make a dummy event", {"action": "delete"}, "delete")])
def test_what_a_call_without_an_action_means(said, args, want):
    got, unsaid = ch.settle_action({"title": TITLE, "when": "today at 10 pm", **args}, said, {})
    assert (got.get("action", ""), unsaid) == (("", ch.UNSAID) if want == "?" else (want, ""))


@pytest.mark.parametrize("name", ["Cancel subscription", "Move house", "Delete old files"])
def test_the_events_own_name_says_nothing_about_what_to_do(name):
    got, unsaid = ch.settle_action({"title": name, "when": "tomorrow"}, f"I have {name} tomorrow at 5", {})
    assert "action" not in got and not unsaid


def test_a_deletion_without_its_action_never_makes_an_event(monkeypatch):
    cal = EventWindow([MORNING, LATE])
    desk = Desk(cal, monkeypatch)
    launched = []
    monkeypatch.setattr(events.browsers, "LAUNCH", lambda *a: launched.append(a) or (True, "Opened"))
    out = desk.say(DELETE, when="today at 10 pm")
    assert out["ok"] and out["verified"] is True and cal.deleted == [LATE] and len(desk.asked) == 1 and not launched
    out = desk.say("Move the dummy event to 4 pm", when="today at 10 pm")
    assert not out["ok"] and "action=change" in out["summary"] and not launched


def test_the_answer_to_its_question_needs_no_action():
    state = {ch.ASKED: {"title": TITLE, "action": "delete"}}
    assert ch.settle_action({"title": "dummy", "when": "today"}, "the 10 pm one", state)[0]["action"] == "delete"
    assert "action" not in ch.settle_action({"title": "Lunch", "when": "today"}, "the 10 pm one", state)[0]
