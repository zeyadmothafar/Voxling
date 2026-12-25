"""A press that raised after the app had it: it may have worked, so Voxling looks before it says anything.

23 Dec 2026: Windows reported an error for a press while an event was being deleted in the new Teams. The event was gone,
and the user heard that it could not be deleted. The screen worker then found nothing to delete and called that a failure.

Stand-ins only (``EventWindow``, ``TeamsApp``, ``GooglePage``, made-up UI Automation patterns): nothing of the user's
calendar, browser, mouse or screen is touched. A press of a stand-in answers True (done), False (refused before anything
happened) or None (it raised after it was sent), as ``calendar_check.WindowReader.press`` does.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime
from types import SimpleNamespace

import pytest

from voxling.brain.computer_use import Action
from voxling.core import consent
from voxling.core.types import ActionResult, Element
from voxling.skills import calendar_change as ch
from voxling.skills import calendar_check as cc
from voxling.skills import event_form as ef
from voxling.skills import events, office
from voxling.skills import google_calendar as gc
from voxling.win import uia

from tests import google_page as gp
from tests import test_event_form as forms
from tests import test_google_calendar as google
from tests import test_google_new_event as google_new
from tests.teams_page import TeamsApp, TeamsWindow
from tests.test_calendar_change import DELETE, WORDS, Desk, EventWindow
from tests.test_calendar_check import LATE, MORNING, TITLE, TODAY, at, quick  # noqa: F401

DUPLICATE = (TITLE, TODAY, 22 * 60, 23 * 60)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    for module, values in ((ch, {"GAP_S": 0.001, "OPEN_S": 0.1, "FORM_S": 0.3, "FILL_S": 0.1, "ACT_S": 1.0, "GONE_S": 0.3,
                                 "DOUBT_S": 0.05}),
                           (gc, {"SETTLE_S": 0.05, "FRESH_S": 0.3, "STILL_S": 0.02, "OPEN_S": 0.1, "FORM_S": 0.2,
                                 "FILL_S": 0.05, "SAVED_S": 0.1, "TURN_S": 0.1, "LOAD_S": 0.4})):
        for name, value in values.items():
            monkeypatch.setattr(module, name, value, raising=False)
    monkeypatch.setattr(office, "OUTLOOK_DESKTOP", lambda: False)
    consent.drop()
    yield
    consent.drop()


def raising(hands, name, nth=(1,), *, works, answer=None):
    """The ``nth`` presses on a control of that name (its key on the Google page) raise after they were sent. ``works``:
    they did what they are for all the same. Returns how often it was pressed."""
    real, seen = hands.press, []

    def press(item):
        ref = item.ref[1] if isinstance(item.ref, tuple) else item.ref
        label = TITLE if TITLE in item.name and item.role != "text" else item.name
        if name not in (label, ref):
            return real(item)
        seen.append(label)
        if len(seen) not in nth:
            return real(item)
        if works:
            real(item)
        return answer

    hands.press = press
    return seen


EVERY = range(1, 50)


def delete(desk):
    return desk.say(DELETE, when="today at 10 pm", action="delete")


def deleted(out) -> bool:
    return bool(out["ok"]) and out["verified"] is True and out["data"]["deleted"] is True and "it is gone" in out["seen"]


# =========================================================================== deleting in Teams and Outlook


@pytest.mark.parametrize("dialog", [True, False])
@pytest.mark.parametrize("name,nth", [(TITLE, 1), (TITLE, 2), ("Delete", 1), ("Delete", 2)])
def test_a_press_that_raised_and_worked_is_a_deletion(monkeypatch, name, nth, dialog):
    """The event itself, its Delete, or Delete in the app's own question."""
    cal = EventWindow([MORNING, LATE], dialog=dialog)
    pressed = raising(cal, name, (nth,), works=True)
    desk = Desk(cal, monkeypatch)
    out = delete(desk)
    assert deleted(out), out
    assert cal.deleted == [LATE] and cal.entries == [MORNING] and len(desk.asked) == 1
    assert name == TITLE or len(pressed) == (2 if dialog else 1)
    assert consent.take(f"Delete the event {TITLE}") is None  # nothing is left for the screen worker


@pytest.mark.parametrize("where", ["menu", "page"])
@pytest.mark.parametrize("name", ["More options", "Edit", "Delete"])
def test_the_way_to_delete_may_raise_too(monkeypatch, where, name):
    cal = EventWindow([LATE], where=where)
    raising(cal, name, works=True)
    assert deleted(delete(Desk(cal, monkeypatch))) and cal.deleted == [LATE]


@pytest.mark.parametrize("dialog", [True, False])
@pytest.mark.parametrize("nth", [1, 2])
def test_a_press_that_raised_and_did_nothing_is_done_again_after_a_look(monkeypatch, nth, dialog):
    cal = EventWindow([LATE], dialog=dialog)
    pressed = raising(cal, "Delete", (nth,), works=False)
    looks = []
    look = cc.look
    monkeypatch.setattr(cc, "look", lambda *a, **kw: looks.append(len(pressed)) or look(*a, **kw))
    out = delete(Desk(cal, monkeypatch))
    assert deleted(out) and cal.deleted == [LATE], out
    if nth == 1:  # the event's own Delete is pressed again only after the calendar showed that it is still there
        assert 1 in looks


def test_delete_is_never_pressed_again_when_the_event_is_gone(monkeypatch):
    """A longer event of the same name that starts with it stays: one was asked for, and that one is gone."""
    cal = EventWindow([LATE, DUPLICATE], dialog=False)
    pressed = raising(cal, "Delete", works=True)
    out = delete(Desk(cal, monkeypatch))
    assert len(cal.deleted) == 1 and len(cal.entries) == 1 and len(pressed) == 1 and out["ok"], out


def test_a_press_that_always_raises_and_does_nothing_is_not_deleted(monkeypatch):
    cal = EventWindow([LATE])
    pressed = raising(cal, "Delete", EVERY, works=False)
    out = delete(Desk(cal, monkeypatch))
    assert not out["ok"] and out["verified"] is False and "Not deleted" in out["summary"] and cal.entries == [LATE]
    assert len(pressed) == 2 and "screen_job" in out["summary"]
    assert consent.take(f"Delete the event {TITLE}").pressed is True


def test_a_question_that_never_closes_is_handed_over_as_not_known(monkeypatch):
    """The calendar can't be read behind it: neither "deleted" nor "could not be deleted"."""
    cal = EventWindow([LATE])
    pressed = raising(cal, "Delete", range(2, 50), works=False)
    out = delete(Desk(cal, monkeypatch))
    assert not out["ok"] and out["data"]["deleted"] is None and "Not confirmed" in out["summary"], out
    assert out["error"] == ch.NOT_SEEN and len(pressed) == 3 and cal.entries == [LATE]
    assert consent.take(f"Delete the event {TITLE}").pressed is True


def test_a_press_that_was_refused_deleted_nothing(monkeypatch):
    cal = EventWindow([LATE])
    pressed = raising(cal, "Delete", EVERY, works=False, answer=False)
    out = delete(Desk(cal, monkeypatch))
    assert not out["ok"] and "Not deleted yet" in out["summary"] and len(pressed) == 1 and cal.entries == [LATE]
    assert consent.take(f"Delete the event {TITLE}").pressed is False


def test_a_question_that_closed_by_itself_after_delete_is_no_failure(monkeypatch):
    """Delete worked at once; what looked like the app's question was going away and could not be pressed any more."""
    cal = EventWindow([MORNING, LATE])
    raising(cal, "Delete", (2,), works=True, answer=False)
    out = delete(Desk(cal, monkeypatch))
    assert deleted(out) and cal.deleted == [LATE], out


@pytest.mark.parametrize("works", [True, False])
def test_deleted_is_never_said_of_a_calendar_that_can_not_be_read(monkeypatch, works):
    cal = EventWindow([LATE], dialog=False)
    raising(cal, "Delete", EVERY, works=works)
    monkeypatch.setattr(cc, "look", lambda *a, **kw: cc.Look("unknown", "the calendar could not be read"))
    real = ch._Window._answer
    monkeypatch.setattr(ch._Window, "_answer", lambda self, before: real(self, before) and "")
    desk = Desk(cal, monkeypatch)
    args = {"action": "delete", ch.PLAN: {
        "action": "delete", "app": "teams", "title": TITLE, "day": TODAY.isoformat(), "at": "22:00", "which": "", "hwnd": 5,
        "page_only": False, "guests": False, "invited": False, "series": False, "copies": 1, "minutes": 30}}
    out = asyncio.run(ch.run(args, SimpleNamespace(opened_tabs={}, request=DELETE, mode="background")))
    assert out.verified is not True and out.data["deleted"] is None and "looked again and it is gone" not in out.summary
    assert "ot confirmed" in out.summary and desk.asked == []


def test_a_cancellation_is_never_sent_twice(monkeypatch):
    """The dialog that tells other people stays open after its button raised: it is not pressed a second time."""
    cal = EventWindow([LATE], guests="mine")
    pressed = raising(cal, "Send cancellation", EVERY, works=False)
    out = delete(Desk(cal, monkeypatch))
    assert len(pressed) == 1 and not cal.told and not out["ok"] and out.get("verified") is not True and cal.entries == [LATE], out


def test_a_cancellation_that_raised_and_went_out_is_a_deletion(monkeypatch):
    cal = EventWindow([LATE], guests="mine")
    raising(cal, "Send cancellation", works=True)
    assert deleted(delete(Desk(cal, monkeypatch))) and cal.told == ["Sam"]


@pytest.mark.parametrize("answer,left", [("just this one", 1), ("all of them", 0)])
@pytest.mark.parametrize("works", [True, False])
def test_the_choice_of_a_series_may_raise(monkeypatch, answer, left, works):
    cal = EventWindow([LATE, at(TODAY.replace(day=23), "22:00", "22:30")], series=True)
    raising(cal, WORDS["en"][4 if not left else 3], works=works)
    desk = Desk(cal, monkeypatch)
    delete(desk)
    out = desk.say(answer, when="today at 10 pm", action="delete", series="this" if left else "all")
    assert deleted(out) and len(cal.entries) == left, out


def test_a_second_call_after_an_unconfirmed_press_knows_that_delete_was_pressed(monkeypatch):
    """The calendar could not be read after Delete; the model calls again, and the event is not there: it was deleted."""
    cal = EventWindow([MORNING, LATE], dialog=False)
    raising(cal, "Delete", works=True)
    desk = Desk(cal, monkeypatch)
    look = cc.look
    with monkeypatch.context() as m:
        m.setattr(cc, "look", lambda *a, **kw: look(*a, **kw) if LATE in cal.entries else cc.Look("unknown", "no answer"))
        out = delete(desk)
        assert out.get("verified") is not True
    checked = asyncio.run(desk.runner.call(cc.NAME, {"title": TITLE, "when": "today at 10 pm"}, mode="background"))
    assert checked["ok"] and checked["data"]["found"] is False and "It is deleted" in checked["summary"], checked
    out = delete(desk)
    assert deleted(out) and len(desk.asked) == 1, out
    out = delete(desk)  # and only once: after that it is an event that is not there
    assert not out["ok"] and "is not on the calendar" in out["summary"]


# =========================================================================== moving and renaming


@pytest.mark.parametrize("name", [TITLE, "Edit", "Save"])
def test_a_move_whose_press_raised_and_worked_is_a_move(monkeypatch, name):
    cal = EventWindow([LATE])
    pressed = raising(cal, name, works=True)
    out = Desk(cal, monkeypatch).say("Move it to 11 pm", when="today at 10 pm", action="change", new_when="11 pm")
    assert out["ok"] and out["verified"] is True and cal.entries == [at(TODAY, "23:00", "23:30")], out
    assert name == TITLE or len(pressed) == 1


@pytest.mark.parametrize("args", [{"new_when": "11 pm"}, {"new_title": "team lunch"}])
def test_a_save_that_raised_and_changed_nothing_is_not_called_saved(monkeypatch, args):
    """The form went away and the event is as it was: not changed, whatever the press reported."""
    cal = EventWindow([LATE])

    def lose():
        cal.editing = cal.selected = None

    real = cal.press
    cal.press = lambda item: lose() if item.name == "Save" else real(item)
    out = Desk(cal, monkeypatch).say("Change it", when="today at 10 pm", action="change", **args)
    assert not out["ok"] and "Not changed" in out["summary"] and "Saved the change" not in out["summary"], out
    assert cal.entries == [LATE] and "screen_job" in out["summary"]


def test_a_form_that_stays_open_after_a_save_that_raised_is_not_changed(monkeypatch):
    cal = EventWindow([LATE])
    pressed = raising(cal, "Save", EVERY, works=False)
    out = Desk(cal, monkeypatch).say("Move it to 11 pm", when="today at 10 pm", action="change", new_when="11 pm")
    assert not out["ok"] and "Not changed" in out["summary"] and cal.entries == [LATE] and len(pressed) == 1


# =========================================================================== a new event in Teams


@pytest.fixture
def new_forms(monkeypatch):
    for module, values in ((ef, {"GAP_S": 0.001, "STEADY_S": 0.02, "SET_S": 2.0, "STRAY_S": 1.0}),
                           (cc, {"SETTLE_S": 0.02, "FRESH_S": 0.05, "MOVE_S": 0.1, "OPEN_S": 0.1, "READ_GAP_S": 0.001}),
                           (events, {"TEAMS_FORM_WAIT_S": 0.2, "TEAMS_SAVE_WAIT_S": 0.1, "NOW": lambda: forms.NOW})):
        for name, value in values.items():
            monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(events, "ZONE", lambda: forms.zone("Asia/Riyadh"))


@pytest.mark.parametrize("kind", ["fields", "button", "quick"])
def test_a_save_that_raised_and_worked_makes_one_event(monkeypatch, new_forms, kind):
    window = TeamsWindow(kind=kind)
    app = TeamsApp(window)
    pressed = raising(app, "Save", works=True)
    desk = forms.Desk(app, monkeypatch)
    out = desk.say()
    assert out["ok"] and out["verified"] is True and out["data"]["saved"] is True and window.entries == [forms.MADE], out
    out = desk.say()  # the model asks for it again: nothing is made twice
    assert window.entries == [forms.MADE] and len(pressed) == 1 and "Nothing was made again" in out["summary"]


def test_a_save_that_raised_and_did_nothing_is_not_made(monkeypatch, new_forms):
    window = TeamsWindow()
    app = TeamsApp(window)
    pressed = raising(app, "Save", EVERY, works=False)
    out = forms.Desk(app, monkeypatch).say()
    assert out["data"]["saved"] is False and "NOT saved" in out["summary"] and not window.entries and len(pressed) == 1, out


# =========================================================================== Google Calendar


@pytest.mark.parametrize("name,nth", [(TITLE, 1), (TITLE, 2), ("delete", 1)])
def test_google_a_press_that_raised_and_worked_is_a_deletion(monkeypatch, name, nth):
    other = google.budget()
    page = gp.GooglePage([other, google.late()])
    raising(page, name, (nth,), works=True)
    desk = google.Desk(page, monkeypatch)
    out = desk.delete()
    assert deleted(out) and page.events == [other] and page.pressed.count("delete") == 1 and len(desk.asked) == 1, out


def test_google_a_press_that_raised_and_did_nothing_is_done_again_after_a_look(monkeypatch):
    page = gp.GooglePage([google.budget(), google.late()])
    pressed = raising(page, "delete", works=False)
    out = google.Desk(page, monkeypatch).delete()
    assert deleted(out) and len(page.events) == 1 and len(pressed) == 2, out
    page = gp.GooglePage([google.budget(), google.late()])
    pressed = raising(page, "delete", EVERY, works=False)
    out = google.Desk(page, monkeypatch).delete()
    assert not out["ok"] and out["verified"] is False and len(page.events) == 2 and len(pressed) == 2, out


@pytest.mark.parametrize("works", [True, False])
@pytest.mark.parametrize("name", ["all", "ok"])
def test_google_the_question_about_a_series_may_raise(monkeypatch, name, works):
    page = gp.GooglePage(google.series())
    raising(page, name, works=works)
    desk = google.Desk(page, monkeypatch)
    desk.delete()
    out = desk.delete("all of them", series="all")
    if name == "all" and not works:  # a choice that was not made for sure is no choice
        assert not out["ok"] and len(page.events) == 4
    else:
        assert deleted(out) and not page.events, out


def test_google_an_email_is_never_sent_twice(monkeypatch):
    page = gp.GooglePage([google.late(guests="mine")])
    pressed = raising(page, "send", EVERY, works=False)
    out = google.Desk(page, monkeypatch).delete(DELETE + " and tell the guests")
    assert len(pressed) == 1 and not page.emails and not out["ok"] and out.get("verified") is not True and page.events, out


@pytest.mark.parametrize("name", ["edit", "save"])
def test_google_a_change_whose_press_raised_and_worked_is_a_change(monkeypatch, name):
    page = gp.GooglePage([google.late()])
    pressed = raising(page, name, works=True)
    out = google.Desk(page, monkeypatch).change("Move the dummy event to 4 pm", new_when="4 pm")
    assert out["verified"] is True and [(e.title, e.a) for e in page.events] == [(TITLE, 960)] and len(pressed) == 1, out


@pytest.fixture
def new_google(monkeypatch):
    monkeypatch.setattr(events, "NOW", lambda: google_new.NOW)
    monkeypatch.setattr(events, "ZONE", lambda: forms.zone("Asia/Riyadh"))


@pytest.mark.parametrize("works", [True, False])
def test_google_a_save_that_raised_makes_one_event_or_none(monkeypatch, new_google, works):
    page = google_new.page_of()
    pressed = raising(page, "save", EVERY, works=works)
    _desk, out = google_new.make(page, monkeypatch)
    assert len(pressed) == 1 and google_new.spots(page) == (google_new.MADE if works else []), out
    assert out["data"]["saved"] is works and ("NOT saved" in out["summary"]) is not works


# =========================================================================== the screen worker finds nothing


def handed(gone, *, pressed=True):
    looks = []

    async def look():
        looks.append(1)
        return gone, "all of that day was read again and it is gone" if gone else "it is still there"

    consent.hand_over("delete", TITLE, "22:00", pressed=pressed, look=look, skill=events.NAME, step=f'Delete "{TITLE}"')
    return looks


NOTHING = [[Action("finish", {"success": False, "summary": "There is no such event."})]]
JOB = f"Delete the event {TITLE} on Tuesday 22 December 2026 at 22:00 from the calendar in Teams."


@pytest.mark.parametrize("pressed,gone,state", [
    (True, True, "done"),  # Voxling pressed Delete for it, and the calendar does not show it any more
    (True, False, "failed"), (True, None, "failed"),  # still there, or the calendar could not be read
    (False, True, "failed")])  # nothing was ever pressed: "there is no such event" is the honest answer
def test_a_handed_over_deletion_that_finds_nothing(pressed, gone, state):
    from tests.test_screen_worker import make, run

    looks = handed(gone, pressed=pressed)
    out = run(make(NOTHING)[0].run(JOB))
    assert out.state == state and bool(looks) is pressed
    assert ("Voxling had pressed Delete" in out.summary) is (state == "done")
    assert (out.checked == "yes") is (state == "done") and bool(out.settled) is (state == "done")


def test_a_screen_model_that_does_not_answer_hides_no_deletion():
    from voxling.brain.computer_use import ComputerUseError

    from tests.test_screen_worker import make, run

    async def broken(_text, _pictures):
        raise ComputerUseError("The screen model did not answer.")

    handed(True)
    w = make(NOTHING)[0]
    w.client.next = broken
    assert run(w.run(JOB)).state == "done"


def test_a_job_about_something_else_is_not_settled_by_it():
    from tests.test_screen_worker import make, run

    looks = handed(True)
    out = run(make(NOTHING)[0].run("Delete the budget review"))
    assert out.state == "failed" and not looks


def test_the_voice_and_the_receipt_say_deleted(monkeypatch):
    """As on 23 Dec 2026: the skill's step failed after its press, the screen job found no such event."""
    from tests.test_live_session import call_tool, until
    from tests.test_screen_worker import Script, _live

    async def main():
        h = _live()
        await h.session.start()
        tools = h.session.tools
        tools._screen_client = lambda: Script(list(NOTHING))
        ledger = h.session._ledger
        ledger.skill(events.NAME, f'Delete "{TITLE}"', {"status": "failed", "ok": False, "error": str(ch.NOT_DELETED)}, None)
        assert ledger.receipt()["not_done"]
        handed(True)
        out = await call_tool(h, "screen_job", op="start", text=JOB)
        assert out["started"] is True
        await until(lambda: not tools.screen_running)
        await until(lambda: any("The screen job" in t for t in h.backend.texts))
        said = h.backend.texts[-1]
        assert "The screen job is done" in said and "did not work" not in said and "it is gone" in said
        receipt = h.session._ledger.receipt()
        assert not receipt["not_done"] and receipt["changed"] == [{"text": f'Delete "{TITLE}"', "checked": True, "undo": False}]
        done = h.session.final.steps[-1]  # what the check at the end of the request goes by
        assert done.name == "screen_job" and done.out["settles"]["skill"] == events.NAME
        assert done.out["settles"]["title"] == consent.fold(TITLE)
        await h.session.stop()

    asyncio.run(main())


def test_the_skill_hands_over_a_look_of_its_own(monkeypatch):
    """What the skill gives the screen job: whether Delete was pressed, and the look that tells whether it is gone."""
    cal = EventWindow([MORNING, LATE])
    raising(cal, "Delete", EVERY, works=False)
    desk = Desk(cal, monkeypatch)
    delete(desk)
    yes = consent.take(f"Delete the event {TITLE}")
    assert yes.pressed and asyncio.run(yes.look())[0] is False
    cal.entries.remove(LATE)
    gone, seen = asyncio.run(yes.look())
    assert gone is True and "it is gone" in seen
    monkeypatch.setattr(cc, "look", lambda *a, **kw: cc.Look("unknown", "the calendar could not be read"))
    assert asyncio.run(yes.look())[0] is None


# =========================================================================== UI Automation, and who else presses


class Failed(Exception):
    def __init__(self, hresult):
        super().__init__(hresult)
        self.hresult = hresult


INVALID, GONE_NOW, DISABLED, DENIED = 0x80131509, 0x80040201, 0x80040200, 0x80070005


class Control:
    """Made-up control patterns: ``raises`` = {pattern: hresult}, raised by the call itself."""

    def __init__(self, *patterns, raises=None):
        self.patterns, self.raises, self.calls = patterns, dict(raises or {}), []

    def pattern(self, _el, name):
        if name not in self.patterns:
            return None

        def call(*_a):
            self.calls.append(name)
            if name in self.raises:
                raise Failed(self.raises[name])

        return SimpleNamespace(Invoke=call, DoDefaultAction=call, Toggle=call, Select=call, Expand=call, Collapse=call,
                               CurrentExpandCollapseState=0, CurrentToggleState=0)


def act(control, action="invoke", role="button", backend=None):
    backend = backend or uia.UIAElements()
    ref = uia._Ref(None, 5, (0, 0, 10, 10), 0, role, "Delete", False)
    return backend._dispatch(control, ref, action, "", '"Delete"', True)


on_windows = pytest.mark.skipif(sys.platform != "win32", reason="UI Automation is Windows only")


@pytest.fixture
def a_window(monkeypatch):
    monkeypatch.setattr(uia, "_w32", lambda: SimpleNamespace(is_enabled=lambda hwnd: True))
    monkeypatch.setattr(uia, "_init_com_thread", lambda: None)


@on_windows
@pytest.mark.parametrize("hresult", [INVALID, GONE_NOW])
def test_a_press_that_raised_is_not_done_a_second_way(a_window, hresult):
    """Invoke raised, and the legacy way pressed the same button once more."""
    control = Control("Invoke", "LegacyIAccessible", raises={"Invoke": hresult})
    got = act(control)
    assert not got.ok and got.sent and control.calls == ["Invoke"]
    assert "may have worked" in got.detail and "refused" not in got.detail


@on_windows
@pytest.mark.parametrize("hresult,error", [(DISABLED, "element_disabled"), (DENIED, "failed")])
def test_a_press_the_app_did_not_take_is_refused(a_window, hresult, error):
    got = act(Control("Invoke", raises={"Invoke": hresult}))
    assert not got.ok and not got.sent and got.error == error


@on_windows
def test_the_next_press_of_the_same_control_goes_the_other_way(a_window):
    """Who presses again has looked first: then the way that raised comes last."""
    control, backend = Control("Invoke", "LegacyIAccessible", raises={"Invoke": INVALID}), uia.UIAElements()
    assert act(control, backend=backend).sent
    assert act(control, backend=backend).ok and control.calls == ["Invoke", "LegacyIAccessible"]


@on_windows
@pytest.mark.parametrize("action,pattern", [("toggle", "Toggle"), ("expand", "ExpandCollapse"), ("select", "SelectionItem")])
def test_other_actions_that_raised_are_unknown_too(a_window, action, pattern):
    got = act(Control(pattern, raises={pattern: INVALID}), action)
    assert not got.ok and got.sent


@pytest.mark.parametrize("result,want", [
    (ActionResult(True), True), (ActionResult(False, error="stale_element"), False),
    (ActionResult(False, error="failed", sent=True), None)])
def test_the_calendars_hands_tell_the_three_apart(result, want):
    hands = object.__new__(cc.WindowReader)
    hands.uia = SimpleNamespace(act=lambda item, action: result)
    assert hands.press(None) is want


def test_the_calendar_look_goes_on_after_a_button_that_raised():
    from tests.test_calendar_check import Calendar

    cal = Calendar([LATE], showing=False)
    raising(cal, "Calendar", works=True)
    assert cc.look(cal, 5, TITLE, TODAY, "22:00", today=TODAY).state == "found"


@pytest.mark.parametrize("mode", ["drive", "background"])
def test_no_mode_clicks_again_after_a_press_that_raised(mode):
    from voxling.core.types import Command

    from tests.test_screen_worker import make, run

    button = Element(1, "button", "Next", rect=(20, 20, 60, 30), screen_rect=(120, 70, 60, 30), actions=frozenset({"invoke"}))
    w, inp, _events, elements, _client, _checks = make([], els=[button])
    acts = []
    elements.act = lambda e, action, text="": acts.append(action) or ActionResult(False, error="failed", detail="?", sent=True)

    async def main():
        ctx = w._ctx(await w.shoot())
        return await w.executor.run(Command("click", raw="click #1", n=1), ctx), ctx

    got, ctx = run(main())
    assert acts == ["invoke"] and got.sent and not got.ok and ctx.acted  # acted: the screen is read afresh
    assert not [e for e in inp.events if e.kind == "mouse_down"]


def test_the_screen_worker_looks_after_a_press_that_raised():
    from tests.test_screen_worker import make, run

    button = Element(1, "button", "Next", rect=(20, 20, 60, 30), screen_rect=(120, 70, 60, 30), actions=frozenset({"invoke"}))
    w, _inp, _events, elements, client, _checks = make([
        [Action("control", {"id": "c1", "action": "invoke"})],
        [Action("finish", {"success": True, "summary": "Pressed."})]], els=[button])
    elements.act = lambda e, action, text="": ActionResult(False, error="failed", detail="?", sent=True)
    out = run(w.run("press Next"))
    assert out.state == "done"
    told = client.seen[1][0]
    assert "did not work" not in told and "may have worked" in told and "nothing on the screen changed" in told


def test_attaching_waits_for_the_file_window_after_a_press_that_raised(monkeypatch):
    from voxling.skills import webmail

    waits = []
    monkeypatch.setattr(webmail, "_wait", lambda ready, seconds, *step: waits.append(seconds) or "dialog")
    ui = SimpleNamespace(act=lambda *a: ActionResult(False, error="failed", sent=True), top_windows=lambda: set())
    control = SimpleNamespace(screen_rect=(0, 0, 0, 0))
    assert webmail.press(ui, 5, control, lambda: None, "attach button") == "dialog"
    assert waits == [webmail.PRESS_WAITS["invoke"]]


# =========================================================================== classic Outlook


def test_outlook_that_raised_after_it_deleted_is_a_deletion(monkeypatch):
    from tests import test_calendar_change as real

    box = real.Item  # the made-up Outlook's own events
    assert box is not None
    now = datetime(2026, 12, 22, 22, 0)
    store = SimpleNamespace(items=[], deleted=[], sent=[])
    item = box(store, TITLE, now)
    store.items.append(item)
    gone = item.Delete

    def delete_and_raise():
        gone()
        raise Failed(0x80020009)

    item.Delete = delete_and_raise
    monkeypatch.setattr(ch, "_outlook_events", lambda app, title, day: list(store.items))
    monkeypatch.setattr(office, "_get_app", lambda com, which, start=False: (None, None))
    plan = {"title": TITLE, "day": TODAY.isoformat(), "at": "22:00", "id": item.EntryID, "series": False, "which": "",
            "guests": False, "copies": 1}
    assert ch._outlook_delete(plan)(None)[0] is True
    store.items.append(item)
    item.Delete = lambda: (_ for _ in ()).throw(Failed(0x80020009))
    with pytest.raises(Failed):  # still there: Outlook's own error is told, as before
        ch._outlook_delete(plan)(None)
