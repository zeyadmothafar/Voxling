"""The calendar the user means, and what they asked for last: nothing remembered from one calendar speaks for another.

23 Dec 2026: an event was made in Teams and deleted there; Teams raised an error for the press, and a "+1 more" in the week
kept the look afterwards from saying that it was gone. Then: "I want you to do the same thing on my Gmail calendar. I want a
dummy event on next Friday at 7:00 p.m." The model asked to DELETE it in Google Calendar, where it had never been, and was
told that it was deleted: the deletion in Teams was taken for the answer. The user heard that the event had been made.

Stand-ins only (``TeamsApp``, ``GooglePage``): nothing of the user's calendar, browser, mouse or screen is touched.
"""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime
from types import SimpleNamespace

import pytest

from voxling.core import consent
from voxling.core.config import Settings
from voxling.skills import calendar_change as ch
from voxling.skills import calendar_check as cc
from voxling.skills import event_form as ef
from voxling.skills import events, office
from voxling.skills import google_calendar as gc
from voxling.skills.base import REGISTRY, load_all
from voxling.skills.event_words import asks_new
from voxling.skills.runner import DraftTracker, SkillRunner, settle_args

from tests import google_page as gp
from tests.teams_page import TeamsApp, TeamsWindow
from tests.test_calendar_check import at
from tests.test_calendar_events import zone
from tests.test_live_session import call_tool, make, say_line
from tests.test_live_tools import call_skill
from tests.test_unknown_press import raising

NOW = datetime(2026, 12, 23, 22, 5)  # a Wednesday
TODAY, FRIDAY = NOW.date(), date(2026, 12, 25)
TITLE = "dummy event"
MADE = at(FRIDAY, "19:00", "20:00")
LUNCH = at(FRIDAY, "13:00", "14:00", "Lunch with Sam")
WHEN = "Friday 25 December at 7 pm"

IN_TEAMS = "Create a new event in Teams for next Friday at 7:00 p.m. and name it dummy event"
DELETE = "Delete the event"
ON_GMAIL = ("Okay. Okay, now I want you to do the same thing on my Gmail calendar. "
            "I want a dummy event on next Friday at 7:00 p.m.")


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    for module, values in ((ef, {"GAP_S": 0.001, "STEADY_S": 0.02, "SET_S": 2.0, "STRAY_S": 1.0}),
                           (ch, {"GAP_S": 0.001, "OPEN_S": 0.05, "FORM_S": 0.2, "FILL_S": 0.03, "ACT_S": 1.0, "GONE_S": 0.2,
                                 "DOUBT_S": 0.05}),
                           (cc, {"SETTLE_S": 0.02, "FRESH_S": 0.05, "MOVE_S": 0.1, "OPEN_S": 0.1, "READ_GAP_S": 0.001}),
                           (gc, {"SETTLE_S": 0.05, "FRESH_S": 0.3, "STILL_S": 0.02, "OPEN_S": 0.1, "FORM_S": 0.2, "FILL_S": 0.05,
                                 "SAVED_S": 0.1, "TURN_S": 0.1, "LOAD_S": 0.4, "STEADY_S": 0.03, "SAME_PAGE_S": 0.1}),
                           (events, {"TEAMS_FORM_WAIT_S": 0.2, "TEAMS_SAVE_WAIT_S": 0.1, "NOW": lambda: NOW})):
        for name, value in values.items():
            monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(events, "ZONE", lambda: zone("Asia/Riyadh"))
    consent.drop()
    yield
    consent.drop()


class Both:
    """The user's PC: Teams with its calendar, and a browser with Google Calendar. ``front``: which one is in front."""

    def __init__(self, monkeypatch, teams=(), google=(), *, front="teams", **kw):
        self.window = TeamsWindow([LUNCH, *teams], **{"extra": [("button", "+1 more")], **kw})
        self.teams = TeamsApp(self.window)
        self.google = gp.GooglePage([gp.event("Budget", TODAY, "09:00", "10:00"), *google], at=TODAY, today=TODAY)
        gp.install(monkeypatch, self.google)
        self.front = front
        monkeypatch.setattr(ch, "HANDS", lambda: self.teams)
        monkeypatch.setattr(cc, "READER", lambda: self.teams)
        monkeypatch.setattr(events.browsers, "WINDOWS", lambda: [*self.teams.list(), *self.google.windows()])
        monkeypatch.setattr(events, "FRONT", lambda: {
            "teams": self.teams.list()[0], "google": self.google.windows()[0]}.get(self.front) or SimpleNamespace(
                hwnd=1, app="winword", title="Plan - Word", own=False))
        monkeypatch.setattr(events, "TEAMS_APPS", lambda: events.TeamsApps(new_progid="AppX" + "a" * 32))
        monkeypatch.setattr(events, "OPEN_IN_TEAMS", self.teams.open_link)
        monkeypatch.setattr(office, "OUTLOOK_DESKTOP", lambda: False)
        load_all()
        self.asked: list[str] = []
        self.runner = SkillRunner(Settings())

    # the events of that name in each calendar
    def in_teams(self):
        return [e for e in self.window.entries if e[0] == TITLE]

    def in_google(self):
        return [(e.title, e.day, e.a, e.b) for e in self.google.events if e.title == TITLE]

    def hear(self, *lines):
        """The user's lines of one piece of work, one after the other, as ``Asked.line_for`` joins them."""
        drafts = DraftTracker(lines[0])
        for line in lines[1:]:
            drafts = drafts.goes_on(line)
        self.runner.drafts = drafts

    def more(self, line):
        self.runner.drafts = self.runner.drafts.goes_on(line)

    def call(self, name=events.NAME, answer=True, **args):
        async def confirm(request):
            self.asked.append(str(request["title"]))
            self.window.lose_focus()
            self.google.lose_focus()
            return answer

        return asyncio.run(self.runner.call(name, args, mode="background", confirm=confirm))

    def delete(self, **args):
        return self.call(**{"action": "delete", "title": TITLE, "when": WHEN, **args})

    def unsure_deletion(self):
        """Deleted in Teams, by a press that raised, and not seen gone."""
        look = cc.look
        cc.look = lambda *a, **kw: look(*a, **kw) if self.in_teams() else cc.Look("unknown", "no answer")
        try:
            raising(self.teams, "Delete", (2,), works=True)
            out = self.delete(app="teams")
        finally:
            cc.look = look
        assert not self.in_teams() and out.get("verified") is not True and (ch.PRESSED in self.runner.opened_tabs), out
        return out


def told_deleted(out) -> bool:
    data = out.get("data") or {}
    return bool(out["ok"]) or out.get("verified") is True or data.get("deleted") is True or "Deleted" in out["summary"]


def refused(out) -> bool:
    """Nothing was looked for, pressed or asked: the model is told that a new event was asked for."""
    return not told_deleted(out) and out["status"] == "invalid" and 'action="make"' in out["summary"]


# =========================================================================== the three requests of 23 December


def test_make_in_teams_delete_it_then_the_same_on_gmail(monkeypatch):
    """The whole conversation, with the model's own slip in it: it asks to delete where it should make."""
    pc = Both(monkeypatch)
    raising(pc.teams, "Delete", (2,), works=True)  # the app's own question: its Delete raised after it was sent

    async def main():
        h = make(skills=REGISTRY)
        await h.session.start()
        try:
            await say_line(h, IN_TEAMS)
            out = await call_skill(h, "ask", name=events.NAME, args=json.dumps(
                {"action": "make", "title": TITLE, "when": "next Friday at 7:00 p.m.", "app": "teams"}))
            assert "Friday 25 December 2026, 19:00 or Friday 1 January 2027, 19:00?" in out["data"]["question"], out
            await say_line(h, "Friday the 25th")
            out = await call_skill(h, "make", name=events.NAME, args=json.dumps(
                {"action": "make", "title": TITLE, "when": "2026-12-25 19:00", "app": "teams"}))
            assert out["ok"] and pc.in_teams() == [MADE], out
            await say_line(h, DELETE)
            out = await call_skill(h, "delete", name=events.NAME, args=json.dumps(
                {"action": "delete", "title": TITLE, "when": WHEN, "app": "teams"}))
            await say_line(h, "Yes")
            out = await call_tool(h, "confirm", call_id="yes", id=out["needs_confirmation"]["id"], approved=True)
            assert out["ok"] and out.get("verified") is True and out["data"]["deleted"] is True and not pc.in_teams(), out
            await say_line(h, ON_GMAIL)
            wrong = await call_skill(h, "wrong", name=events.NAME, args=json.dumps(
                {"action": "delete", "title": TITLE, "when": "next Friday at 7:00 p.m.", "app": "google"}))
            assert not told_deleted(wrong) and "needs_confirmation" not in wrong and not pc.google.pressed, wrong
            assert 'action="make"' in wrong["summary"] and "new event" in wrong["summary"].lower(), wrong
            out = await call_skill(h, "right", name=events.NAME, args=json.dumps(
                {"action": "make", "title": TITLE, "when": "next Friday at 7:00 p.m.", "app": "Gmail"}))
            assert out["ok"] and out.get("verified") is True and "Google Calendar" in out["summary"], out
        finally:
            await h.session.stop()

    asyncio.run(main())
    assert pc.in_google() == [MADE] and not pc.in_teams()


@pytest.mark.parametrize("app", ["Gmail", "google", None])
def test_a_call_that_makes_it_needs_one_try(monkeypatch, app):
    """The model calls what was asked, with Teams still in front: the newest line names the calendar, also when the request
    before it names Teams."""
    pc = Both(monkeypatch, [MADE])
    pc.hear("Delete the dummy event in Teams on Friday 25 December at 7 pm")
    assert pc.delete()["verified"] is True and pc.asked.pop()
    pc.more(ON_GMAIL.replace("next Friday", "Friday 25 December"))
    args = {"title": TITLE, "when": WHEN, **({"app": app} if app else {})}
    for action in ({"action": "make"}, {}):
        out = pc.call(**args, **action)
        assert out["ok"] and out["verified"] is True and out["data"]["app"] == "google" and not pc.asked, out
    assert pc.in_google() == [MADE] and not pc.window.links


def test_an_answered_day_holds_for_the_same_words(monkeypatch):
    """Which Friday was asked once; other words, or another time, are asked about as before."""
    pc = Both(monkeypatch)

    def make(when, line=""):
        if line:
            pc.hear(line)
        return pc.call(title=TITLE, action="make", app="google", when=when)

    assert make("next Friday at 7 pm", "Create a dummy event on Google next Friday at 7 pm")["status"] == "asking"
    assert make("next Friday at 7 pm")["status"] == "asking"  # not answered yet
    assert make("2027-01-01 19:00", "The first of January")["ok"]
    out = make("next Friday at 7 pm", "Create another dummy event on Google next Friday at 7 pm")
    assert out["ok"] and out["data"]["date"] == "2027-01-01", out
    assert make("next Friday at 9 pm", "Create a dummy event on Google next Friday at 9 pm")["status"] == "asking"


# =========================================================================== A: one calendar never speaks for another


def test_a_deletion_in_teams_is_no_answer_for_google(monkeypatch):
    pc = Both(monkeypatch, [MADE], extra=())
    pc.hear("Delete the dummy event in Teams")
    pc.unsure_deletion()
    pc.hear("Delete the dummy event on my Google calendar")
    out = pc.delete(app="google")
    assert not told_deleted(out) and "Not there, so nothing was changed" in out["summary"] and "Teams" not in out["summary"], out
    pc.hear("Delete the dummy event in Teams")  # and what was pressed in Teams is still known
    out = pc.delete(app="teams")
    assert out["ok"] and out["verified"] is True and out["data"]["deleted"] is True and "Microsoft Teams" in out["summary"], out


@pytest.mark.parametrize("front", ["teams", "word"])
def test_the_second_call_without_a_calendar_is_about_the_first_ones(monkeypatch, front):
    """No calendar is named in the call or in the words, and two are open: the one Delete was pressed in a moment ago."""
    pc = Both(monkeypatch, [MADE], front=front, extra=())
    pc.hear("Delete the dummy event on Friday 25 December at 7 pm")
    pc.unsure_deletion()
    out = pc.delete()
    assert out["ok"] and out["verified"] is True and "Microsoft Teams" in out["summary"] and len(pc.asked) == 1, out


@pytest.mark.parametrize("pressed,asked,same", [
    ("teams", "teams", True), ("teams_web", "teams_web", True), ("outlook_web", "outlook_web", True), ("google", "google", True),
    ("teams", "google", False), ("google", "teams", False), ("teams", "teams_web", False), ("teams_web", "teams", False),
    ("outlook_web", "outlook", False), ("teams", "outlook_web", False), ("teams", ("teams", "google"), False), ("teams", "", False)])
def test_what_was_pressed_counts_for_its_own_calendar(pressed, asked, same):
    ctx = SimpleNamespace(opened_tabs={}, request="", lines=())
    plan = {"app": pressed, "title": TITLE, "day": FRIDAY.isoformat(), "at": "19:00"}
    ch._remember_press(ctx, plan)
    assert ch._pressed_before(ctx, "dummy", [FRIDAY], "19:00", asked) == (plan if same else {})
    assert ch._pressed_before(ctx, "dummy", [TODAY], "19:00", pressed) == {}


def test_a_look_in_another_calendar_does_not_say_deleted(monkeypatch):
    pc = Both(monkeypatch, [MADE])
    pc.hear("Delete the dummy event in Teams")
    pc.unsure_deletion()
    web = SimpleNamespace(hwnd=5, app="msedge", title="Calendar - Outlook - Microsoft Edge", own=False)
    monkeypatch.setattr(events.browsers, "WINDOWS", lambda: [*pc.teams.list(), web])
    pc.window.extra = ()
    pc.hear("Is it gone from my Outlook calendar on the web?")
    out = pc.call(cc.NAME, title=TITLE, when=WHEN, app="outlook_web")
    assert out["data"]["found"] is False and "deleted" not in out["summary"].lower(), out
    pc.hear("And in Teams?")
    out = pc.call(cc.NAME, title=TITLE, when=WHEN, app="teams")
    assert "It is deleted" in out["summary"], out


def test_the_event_made_last_stays_when_one_of_that_name_goes_elsewhere():
    ctx = SimpleNamespace(opened_tabs={}, request="")
    cc.remember(ctx, "google", TITLE, datetime(2026, 12, 25, 19), saved=True)
    cc.forget(ctx, TITLE, "teams")
    assert cc._made(ctx)["app"] == "google"
    cc.forget(ctx, TITLE, "google")
    assert not cc._made(ctx)


def test_a_yes_for_one_calendar_deletes_nothing_in_another(monkeypatch):
    """Voxling asked about the one in Teams at another time; the call after the yes is about Google Calendar."""
    late = at(FRIDAY, "20:00", "21:00")
    pc = Both(monkeypatch, [late], [gp.event(TITLE, FRIDAY, "20:00", "21:00")])
    pc.hear("Delete the dummy event in Teams on Friday 25 December at 7 pm")
    out = pc.delete(app="teams")
    assert "at 20:00, not 19:00" in out["data"]["question"]
    pc.more("Yes")
    out = pc.delete(answer=False, app="google", when="Friday 25 December at 8 pm")
    assert out["status"] == "declined" and len(pc.asked) == 1 and pc.in_google(), out  # it asks of its own
    out = pc.delete()  # no calendar named: the one the question was about
    assert out["ok"] and out["verified"] is True and not pc.in_teams() and pc.in_google() and len(pc.asked) == 1, out


@pytest.mark.parametrize("job,taken", [
    ("Delete the event dummy event on Friday 25 December 2026 at 19:00 from the calendar in Microsoft Teams.", True),
    ("Delete the dummy event on Friday at 19:00", True),
    ("Delete the event dummy event on Friday at 19:00 in Google Calendar.", False),
    ("Delete the dummy event in Outlook", False)])
def test_a_yes_goes_on_to_a_screen_job_in_the_same_calendar_only(job, taken):
    for app in ("teams", "teams_web"):
        consent.hand_over("delete", TITLE, "19:00", app=app)
        assert (consent.take(job) is not None) is taken
    consent.hand_over("delete", "Google interview", "15:00", app="teams")
    assert consent.take("Delete the event Google interview on Friday at 15:00") is not None  # its name is no calendar


def test_a_time_is_not_taken_from_the_event_of_another_calendar():
    """"Move it to 9 pm" with the new time as the event's own: the event made in Teams says nothing about Google's."""
    ctx = SimpleNamespace(opened_tabs={}, request="", lines=())
    cc.remember(ctx, "teams", TITLE, datetime(2026, 12, 25, 19), saved=True)
    args = {"new_when": "tomorrow at 9 pm"}
    want = (TITLE, date(2026, 12, 24), "21:00")
    assert ch._old_time(args, ctx, want, "teams") == (TITLE, [FRIDAY], "19:00")
    assert ch._old_time(args, ctx, want, "google") == (TITLE, [TODAY, date(2026, 12, 24)], "")


def test_a_check_goes_to_the_calendar_named_last():
    def app(lines, made="teams"):
        ctx = SimpleNamespace(opened_tabs={}, request=" ".join(lines), lines=tuple(lines))
        cc.remember(ctx, made, TITLE, datetime(2026, 12, 25, 19), saved=True)
        return cc._app({}, ctx, TITLE)

    assert app(["make a dummy event in teams", "is it there?"]) == "teams"
    assert app(["make a dummy event in teams", "is it on my outlook calendar on the web too?"]) == "outlook_web"
    assert app(["is it there?"], "google") == "google"


# =========================================================================== B: the newest words decide

NEW = [
    ("en", ON_GMAIL), ("en", "I want a dummy event on next Friday at 7"),
    ("en", "Do the same on my Gmail calendar, create a dummy event on Friday at 7"), ("en", "Create it on my Gmail calendar"),
    ("en", "No, don't delete it. Create a new event called dummy event on Google"), ("en", "Now create the same event on Google"),
    ("en", "New event on Friday at 7 called dummy event"), ("en", "Schedule dummy event for Friday at 7"),
    ("en", "Can you please make another short team meeting on Friday?"), ("en", "I'd like an appointment on Monday at 9"),
    ("es", "Haz lo mismo en mi calendario de Gmail. Quiero un evento de prueba el próximo viernes a las 7"),
    ("es", "Crea un evento nuevo el viernes a las 19:00"), ("es", "Quiero que crees una reunión con Sam mañana"),
    ("fr", "Fais la même chose sur mon agenda Gmail. Je veux un événement vendredi prochain à 19 heures"),
    ("fr", "Crée un nouveau rendez-vous demain à 10 h"), ("fr", "J'ai besoin d'une réunion lundi"),
    ("nl", "Doe hetzelfde in mijn Gmail-agenda. Ik wil een dummy event op vrijdag om 7 uur"),
    ("nl", "Maak een nieuwe afspraak voor vrijdag"), ("nl", "Voeg een testafspraak toe op vrijdag"),
    ("ar", "اعمل نفس الشي على تقويم جيميل. بدي ايفنت يوم الجمعة الساعة 7"),
    ("ar", "أريد حدثًا يوم الجمعة القادم الساعة السابعة مساءً"), ("ar", "أنشئ اجتماعًا جديدًا يوم الجمعة"),
]
NOT_NEW = [
    "Delete it", "Yes", "Yes please", "The 7 pm one", "Do the same on Google", "Now do the same thing on my Gmail calendar",
    "Move it to Google", "Move it to Friday at 7", "I want it gone", "I want a dummy event deleted", "On my Gmail calendar",
    "I want the dummy event on Friday at 7", "I said I want a dummy event on Friday", "On Friday at 7", "Put it on Friday",
    "I want a dummy event on Friday, not on Thursday", "Remove that and create a new event at 8", "Create an event at 8 instead",
    "Make it 8 pm", "Make it a two hour meeting", "Add a guest to the event", "Add a note for my meeting", "Rename it to team lunch",
    "Did you make a dummy event on Friday?", "Why did you create an event?", "Don't create an event", "Is there a dummy event?",
    "Bórralo", "Quiero borrar un evento", "Haz lo mismo en Google", "No quiero un evento el viernes", "Sí", "La de las 7",
    "Supprime-le", "Tu as créé un événement vendredi", "Fais la même chose sur Google", "Oui", "Je veux supprimer un événement",
    "Verwijder het", "Ik wil een afspraak verwijderen", "Doe hetzelfde in Google", "Heb je een afspraak gemaakt?", "Ja",
    "احذفه", "بدي احذف حدث", "أريد حذف حدث الجمعة", "اعمل نفس الشي على جوجل", "نعم", "ما بدي حدث يوم الجمعة",
    "بدي الحدث يوم الجمعة الساعة 7",
]


@pytest.mark.parametrize("lang,said", NEW)
def test_words_that_ask_for_a_new_event(lang, said):
    assert asks_new(said, TITLE), (lang, said)


@pytest.mark.parametrize("said", NOT_NEW)
def test_words_that_leave_it_open(said):
    assert not asks_new(said, TITLE) and not asks_new(said)


def test_the_name_of_the_event_says_nothing_about_what_to_do():
    assert asks_new("Create an event called Move house on Friday", "Move house")
    assert asks_new("Schedule lunch with Sam on Friday at 1", "Lunch with Sam")
    assert not asks_new("Move the Move house event to Friday", "Move house")


@pytest.mark.parametrize("args", [{"action": "delete"}, {"action": "change", "new_when": "next Friday at 7 pm"},
                                  {"new_when": "next Friday at 7 pm"}, {"new_title": "dummy"}])
def test_a_deletion_or_a_change_the_newest_words_speak_against_is_not_done(monkeypatch, args):
    """The event is there in both calendars: nothing of it is touched, and the user is not asked."""
    there = gp.event(TITLE, FRIDAY, "19:00", "20:00")
    for lines in ([ON_GMAIL], ["Is Teams open?", ON_GMAIL]):
        pc = Both(monkeypatch, [MADE], [there])
        pc.hear(*lines)
        for app in ("google", "teams"):
            out = pc.call(title=TITLE, when=WHEN, app=app, **args)
            assert refused(out) and 'app="google"' in out["summary"], out
        assert not pc.asked and not pc.window.pressed and not pc.google.pressed and pc.in_teams() and pc.in_google()


@pytest.mark.parametrize("said", ["Delete it", "Do the same on Google", "The 7 pm one", "Yes", "Now do the same on my Gmail calendar"])
def test_words_that_do_not_ask_for_a_new_one_delete_as_before(monkeypatch, said):
    pc = Both(monkeypatch, [MADE], [gp.event(TITLE, FRIDAY, "19:00", "20:00")])
    pc.hear("Delete the dummy event in Teams on Friday 25 December at 7 pm")
    assert pc.delete(app="teams")["verified"] is True
    pc.more(said)
    out = pc.delete(app="google")
    assert out["ok"] and out["verified"] is True and not pc.in_google() and len(pc.asked) == 2, out


def test_two_wishes_in_one_go_are_both_done(monkeypatch):
    """"Delete it in Teams" and "create one on Google" before anything was done: the first still waits, so it runs. Once it
    did, only the second is left."""
    pc = Both(monkeypatch, [MADE], [gp.event(TITLE, FRIDAY, "09:00", "10:00")])
    pc.hear("Delete the dummy event in Teams on Friday 25 December at 7 pm", "and create a dummy event on my Google calendar then")
    out = pc.delete(app="teams")
    assert out["ok"] and out["verified"] is True and not pc.in_teams(), out
    pc.more("Yes")
    pc.more("I want a dummy event on my Google calendar on Friday at 7 pm")
    assert refused(pc.delete(app="google", when="Friday 25 December at 9 am")) and len(pc.asked) == 1


def test_a_call_that_does_not_say_what_to_do_never_deletes_what_was_just_asked_for(monkeypatch):
    pc = Both(monkeypatch, [MADE], [gp.event(TITLE, FRIDAY, "19:00", "20:00")])
    pc.hear("Delete the dummy event in Teams on Friday 25 December at 7 pm", ON_GMAIL)
    out = pc.call(title=TITLE, when=WHEN)
    assert out["status"] == "invalid" and "does not say which" in out["summary"] and not pc.asked and pc.in_google() and pc.in_teams()


ANSWERS = ["Yes. Go ahead.", "Friday the 25th", "The first one", "7 pm", "نعم", "Sí, el viernes", "Oui, vendredi", "Ja, vrijdag"]


@pytest.mark.parametrize("said", ANSWERS)
@pytest.mark.parametrize("args", [{}, {"action": "delete"}, {"action": "change", "new_when": "Friday at 8 pm"}])
def test_an_answer_goes_with_the_request_it_belongs_to(monkeypatch, said, args):
    """In a trial with the real model: "the same on my Gmail calendar, I want a dummy event", a question about the day, "Yes. Go
    ahead." Its call came without an action, and Voxling read a deletion into it: "delete the event" was said before."""
    pc = Both(monkeypatch, [MADE])
    pc.hear("Delete the event", "Yes")
    assert pc.delete(app="teams")["verified"] is True and len(pc.asked) == 1
    pc.more(ON_GMAIL.replace("next Friday", "Friday 25 December"))
    pc.more(said)
    out = pc.call(**{"title": TITLE, "when": WHEN, "app": "google", **args})
    if args:
        assert refused(out) and len(pc.asked) == 1, out
        out = pc.call(action="make", title=TITLE, when=WHEN, app="google")
    assert out["ok"] and out["verified"] is True and pc.in_google() == [MADE] and len(pc.asked) == 1, out


@pytest.mark.parametrize("said", ["Okay, now I want you to do the same thing on my Gmail calendar.", "And on Google", "Ahora lo mismo",
                                  "La même chose sur Google", "Hetzelfde op Google", "نفس الشيء على جوجل"])
def test_the_same_elsewhere_is_no_deletion_by_itself(monkeypatch, said):
    """The user paused after "the same thing on my Gmail calendar" (a trial with the real model): the call had no action, and
    the deletion before it was done already. The model is to say which it means; a deletion it does name asks the user."""
    pc = Both(monkeypatch, [MADE], [gp.event(TITLE, FRIDAY, "19:00", "20:00")])
    pc.hear("Delete the event")
    assert pc.delete(app="teams")["verified"] is True and len(pc.asked) == 1
    pc.more(said)
    out = pc.call(title=TITLE, when=WHEN, app="google")
    assert out["status"] == "invalid" and "does not say which" in out["summary"] and pc.in_google() and len(pc.asked) == 1, out
    out = pc.delete(app="google")
    assert out["ok"] and out["verified"] is True and not pc.in_google() and len(pc.asked) == 2, out


@pytest.mark.parametrize("said", ["Yes", "Yes, delete it on Google", "The 7 pm one"])
def test_a_deletion_that_is_still_wanted_needs_no_action(monkeypatch, said):
    pc = Both(monkeypatch, [MADE])
    pc.hear("Delete the event")
    assert pc.call(title=TITLE, when=WHEN, app="teams", answer=False)["ok"] is False and len(pc.asked) == 1 and pc.in_teams()
    pc.more(said)
    out = pc.call(title=TITLE, when=WHEN, app="teams")
    assert out["ok"] and out["verified"] is True and len(pc.asked) == 2 and not pc.in_teams(), out


def test_a_yes_to_a_deletion_after_the_event_was_made_counts(monkeypatch):
    """The request for a new one is done, so "yes" is about what came after it. A call that does not say what to do is asked."""
    pc = Both(monkeypatch, [MADE])
    pc.hear("Delete the event", ON_GMAIL.replace("next Friday", "Friday 25 December"))
    pc.runner.opened_tabs[ch.SERVED] = pc.runner.drafts.lines[0]
    assert pc.call(action="make", title=TITLE, when=WHEN, app="google")["ok"] and pc.in_google() == [MADE]
    pc.more("Yes, that one too")  # "Shall I delete the one in Teams?"
    out = pc.call(title=TITLE, when=WHEN, app="teams")
    assert out["status"] == "invalid" and "does not say which" in out["summary"] and pc.in_teams() and not pc.asked, out
    out = pc.delete(app="teams")
    assert out["ok"] and out["verified"] is True and not pc.in_teams() and len(pc.asked) == 1 and pc.in_google(), out


def test_a_deletion_the_user_agreed_to_is_held_up_once_at_most(monkeypatch):
    """The event was made another way (a screen job), which this skill does not know: the second call asks the user."""
    pc = Both(monkeypatch, [MADE])
    pc.hear(ON_GMAIL, "Yes")
    out = pc.delete(app="teams")
    assert refused(out) and "agreed" in out["summary"] and not pc.asked, out
    out = pc.delete(app="teams")
    assert out["ok"] and out["verified"] is True and len(pc.asked) == 1, out


@pytest.mark.parametrize("said", ["Now get rid of the one in Teams", "Why is it still in Teams?", "احذفه من تيمز",
                                  "I think that the one that is in my Teams calendar has to go now"])
def test_a_line_that_is_no_answer_is_read_for_itself(monkeypatch, said):
    pc = Both(monkeypatch, [MADE])
    pc.hear(ON_GMAIL, said)
    out = pc.delete(app="teams")
    assert out["ok"] and out["verified"] is True and len(pc.asked) == 1, out


def test_the_newest_line_counts_while_a_job_works_for_an_older_one(monkeypatch):
    """What is said meanwhile is not part of the job's request, so the job goes on; the live model's own call follows it."""
    pc = Both(monkeypatch, [MADE], [gp.event(TITLE, FRIDAY, "19:00", "20:00")])
    pc.hear("Delete the dummy event in Teams on Friday 25 December at 7 pm")
    job = pc.runner.drafts
    ch.settle_action({"action": "delete", "title": TITLE}, job.request, pc.runner.opened_tabs, job.lines)
    pc.runner.heard = ON_GMAIL
    assert refused(pc.delete(app="google"))

    async def confirm(_request):
        return True

    async def work():
        pc.runner.working_for(job)
        return await pc.runner.call(events.NAME, {"action": "delete", "title": TITLE, "when": WHEN, "app": "teams"},
                                    mode="background", confirm=confirm)

    out = asyncio.run(work())
    assert out["ok"] and out["verified"] is True and not pc.in_teams() and pc.in_google(), out


def test_nothing_the_user_said_is_logged(monkeypatch, caplog):
    pc = Both(monkeypatch, [MADE])
    pc.hear("I want a secret surprise event on Friday at 7")
    with caplog.at_level("INFO"):
        assert refused(pc.delete())
    assert "asked for a new event" in caplog.text and "surprise" not in caplog.text and TITLE not in caplog.text


# =========================================================================== C: other names for a calendar


@pytest.mark.parametrize("given,app", [
    ("gmail", "google"), ("Gmail", "google"), ("google_calendar", "google"), ("Google Calendar", "google"), ("gcal", "google"),
    ("googleCalendar", "google"), ("my Gmail calendar", "google"), ("GOOGLE", "google"), ("Microsoft Teams", "teams"), ("ms-teams", "teams"),
    ("msteams", "teams"), ("teams calendar", "teams"), ("Teams on the web", "teams_web"), ("teams-web", "teams_web"),
    ("Outlook", "outlook"), ("outlook calendar", "outlook"), ("outlook.com", "outlook_web"), ("Outlook on the web", "outlook_web"),
    ("auto", "auto"), ("google", "google"), ("teams_web", "teams_web"),
    ("calendar", None), ("apple calendar", None), ("google meet", None), ("teams and google", None), ("", None), ("zoom", None)])
def test_an_other_name_for_a_calendar_is_read(given, app):
    load_all()
    for name in (events.NAME, cc.NAME):
        settled = settle_args(REGISTRY[name], {"title": TITLE, "when": WHEN, "app": given})
        if app is None:
            assert "app must be one of" in settled.error and settled.problems == [("app", "not one of the options")]
        else:
            assert not settled.error and settled.args["app"] == app


def test_arguments_that_are_no_json_say_so_in_the_log(monkeypatch, caplog):
    pc = Both(monkeypatch)
    with caplog.at_level("INFO"):
        out = asyncio.run(pc.runner.call(events.NAME, '{"action": "make", "title": "secret"', mode="background"))
    assert out["status"] == "invalid" and "failed (invalid: args not valid JSON)" in caplog.text and "secret" not in caplog.text


# =========================================================================== D: gone from its place


def test_an_event_that_left_its_place_is_gone_although_the_week_hides_others(monkeypatch):
    pc = Both(monkeypatch, [MADE])
    pc.hear("Delete the dummy event in Teams on Friday 25 December at 7 pm")
    raising(pc.teams, "Delete", (2,), works=True)
    scrolled = []
    scroll = pc.window.scroll
    pc.window.scroll = lambda area, percent=None: scrolled.append(percent) or scroll(area, percent)
    out = pc.delete()
    assert out["ok"] and out["verified"] is True and out["data"]["deleted"] is True, out
    assert "it is gone" in out["seen"] and set(scrolled) == {None}  # nothing was scrolled for it
    assert ch.PRESSED not in pc.runner.opened_tabs and consent.take(f"Delete the event {TITLE}") is None


def after(pc, change):
    """``change`` happens to the calendar when the event goes."""
    gone = pc.window._gone
    pc.window._gone = lambda: (gone(), change())


@pytest.mark.parametrize("how", ["another week", "scrolled", "an event is missing", "all are missing", "more are hidden", "no answer",
                                 "a form"])
def test_a_calendar_that_changed_proves_nothing(monkeypatch, how):
    pc = Both(monkeypatch, [MADE])
    window = pc.window
    pc.hear("Delete the dummy event in Teams on Friday 25 December at 7 pm")
    after(pc, {
        "another week": lambda: setattr(window, "at", date(2027, 1, 1)),
        "scrolled": lambda: setattr(window, "top", 100),
        "an event is missing": lambda: setattr(window, "entries", [at(TODAY, "10:00", "11:00", "Standup")]),
        "all are missing": lambda: setattr(window, "late", 10_000),
        "more are hidden": lambda: setattr(window, "extra", (("button", "+2 more"),)),
        "no answer": lambda: setattr(window, "answers", False),
        "a form": lambda: setattr(window, "form", True)}[how])
    out = pc.delete()
    assert out.get("verified") is not True and "looked again and it is gone" not in out["summary"], out
    assert (out.get("data") or {}).get("deleted") is not True


def test_an_event_that_may_be_one_of_the_hidden_ones_now_is_not_gone(monkeypatch):
    """One that was hidden shows, and as many are hidden as before: the one that was to be deleted may have taken its place.
    With one fewer hidden, there is none too many."""
    standup = at(TODAY, "10:00", "11:00", "Standup")
    for left, sure in (("+2 more", False), ("+1 more", True)):
        pc = Both(monkeypatch, [MADE], extra=[("button", "+2 more")])
        pc.hear("Delete the dummy event in Teams on Friday 25 December at 7 pm")
        after(pc, lambda: (pc.window.entries.append(standup), setattr(pc.window, "extra", (("button", left),))))
        out = pc.delete()
        assert (out.get("verified") is True) == sure == ((out.get("data") or {}).get("deleted") is True), (left, out)


@pytest.mark.parametrize("how", ["out of view", "alone", "no way to scroll"])
def test_a_place_that_was_not_seen_well_before_proves_nothing(monkeypatch, how):
    pc = Both(monkeypatch, [MADE])
    window = pc.window
    if how == "out of view":
        window.top = 0
        window.show = lambda item: False
    elif how == "alone":
        window.entries = [MADE]
    else:
        window.scroll = lambda area, percent=None: None
    pc.hear("Delete the dummy event in Teams on Friday 25 December at 7 pm")
    out = pc.delete()
    assert not pc.in_teams() and out.get("verified") is not True, out


def test_an_event_that_is_still_at_its_place_is_never_called_gone(monkeypatch):
    pc = Both(monkeypatch, [MADE], works=False)
    pc.hear("Delete the dummy event in Teams on Friday 25 December at 7 pm")
    out = pc.delete()
    assert not told_deleted(out) and out["verified"] is False and pc.in_teams() == [MADE], out


def test_an_event_that_comes_back_a_moment_later_is_not_gone(monkeypatch):
    """The app takes it off the page at once and puts it back when the server says no."""
    pc = Both(monkeypatch, [MADE])
    pc.hear("Delete the dummy event in Teams on Friday 25 December at 7 pm")
    page, reads = pc.window.page, []

    def late(hwnd=0, page_only=False):
        if not pc.in_teams() and pc.window.deleted:
            reads.append(1)
            if len(reads) == 5:
                pc.window.entries.append(MADE)
        return page(hwnd, page_only)

    pc.window.page = late
    out = pc.delete()
    assert not told_deleted(out) and pc.in_teams() == [MADE], out
