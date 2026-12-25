"""An event that is in Teams already, moved or made longer (``skills.teams_move``), on stand-ins only.

``GuestWindow(made=True)`` is the event's page as the real Teams showed it on 25 Dec 2026: the day and both times on one
button, which hears only its own ExpandCollapse, and no Save before a change. What opening it shows is a guess taken from the
new event's form, so each way it could be is a switch. Nothing of the user's Teams is touched.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from tests.teams_guest_page import GuestWindow
from tests.test_calendar_change import TOMORROW, Desk, fast  # noqa: F401
from tests.test_calendar_check import LATE, MORNING, TITLE, TODAY, at, quick  # noqa: F401
from voxling.core import guest_card, guest_field
from voxling.skills import calendar_change as ch
from voxling.skills import calendar_check as cc
from voxling.skills import event_form as ef
from voxling.skills import teams_guests as tg
from voxling.skills import teams_move as tm

OLD = "old@example.com"
WHEN = {"when": "today at 10 pm", "action": "change"}
MOVED = at(TODAY, "23:00", "23:30")


@pytest.fixture(autouse=True, params=["as the real page", "with fields"])
def shape(request, monkeypatch):
    monkeypatch.setattr(GuestWindow, "MADE", request.param == "as the real page")
    return request.param


@pytest.fixture(autouse=True)
def alone(monkeypatch):
    for name, value in (("GUEST_S", 0.3), ("SEND_S", 2.0), ("SHUT_S", 1.0)):
        monkeypatch.setattr(tg, name, value)
    monkeypatch.setattr(tm, "FILL_S", 4.0)
    monkeypatch.setattr(ch, "EDIT_S", 0.01)
    monkeypatch.setattr(ch, "OPEN_S", 0.2)
    guest_field.forget()
    guest_card.forget()


def move(cal, monkeypatch, answer=True, words="Move the dummy event to 11 pm", **args):
    desk = Desk(cal, monkeypatch)
    out = desk.say(words, answer=answer, **{**WHEN, **(args or {"new_when": "11 pm"})})
    return desk, out


def untouched(cal, out, *entries):
    """Not done, not said to be done, nothing saved, and the form shut."""
    assert not out["ok"] and out.get("verified") is not True and "Not changed" in out["summary"] or "Nothing was changed" in out["summary"], out
    assert not cal.sent and "Save" not in cal.done and cal.new is None and cal.entries == list(entries or [LATE]), (cal.done, cal.entries)
    assert "screen_job" not in out["summary"]
    return True


# =========================================================================== it is done, and seen


@pytest.mark.parametrize("lang", ["en", "es", "fr", "nl", "ar"])
def test_a_move_in_every_language(monkeypatch, lang):
    cal = GuestWindow([MORNING, LATE], lang=lang)
    desk, out = move(cal, monkeypatch, new_when="tomorrow at 9 am")
    assert out["ok"] and out["verified"] is True and cal.entries == [MORNING, at(TOMORROW, "09:00", "09:30")], out
    assert not desk.asked and cal.sent == [(TITLE, ())] and "09:00" in out["seen"] and "Nothing was sent" in out["summary"]


@pytest.mark.parametrize("new_when, want", [
    ("11 pm", MOVED), ("tomorrow", at(TOMORROW, "22:00", "22:30")), ("Monday at 3 pm", at(TODAY + timedelta(days=6), "15:00", "15:30")),
    ("an hour long", at(TODAY, "22:00", "23:00")), ("for 90 minutes", at(TODAY, "22:00", "23:30")),
    ("8 pm to 9 pm", at(TODAY, "20:00", "21:00")), ("11:45 pm", at(TODAY, "23:45", "00:15"))])
def test_the_new_time_or_length_in_the_users_words(monkeypatch, shape, new_when, want):
    if shape == "with fields" and ("long" in new_when or "for" in new_when or " to " in new_when or "45" in new_when):
        pytest.skip("that stand-in has no fields for the end")
    cal = GuestWindow([LATE])
    _desk, out = move(cal, monkeypatch, words=f"Make it {new_when}", new_when=new_when)
    assert out["verified"] is True and cal.entries == [want] and cal.sent == [(TITLE, ())], out


@pytest.mark.parametrize("new_when, want", [("8 pm", ("2027-01-08", 1200, 1260)), ("January 11 at 3 pm", ("2027-01-11", 900, 960)),
                                            ("11:30 pm", ("2027-01-08", 1410, 30)), ("February 3 at 7 pm", ("2027-02-03", 1140, 1200))])
def test_a_day_that_its_field_writes_in_a_doubtful_way(monkeypatch, new_when, want):
    """"1/8/2027" and nothing more, as the real form's field has it: the 8th of January or the 1st of August."""
    cal = GuestWindow([(TITLE, date(2027, 1, 8), 1140, 1200)], made=True, unfolds="instead", at=date(2027, 1, 8))
    desk = Desk(cal, monkeypatch)
    out = desk.say(f"Move the dummy event to {new_when}", when="January 8 at 7 pm", action="change", new_when=new_when)
    assert out.get("verified") is True and cal.entries == [(TITLE, date.fromisoformat(want[0]), *want[1:])] and not cal.keys, out


def test_so_much_longer_is_not_taken_for_a_length(monkeypatch):
    cal = GuestWindow([LATE])
    _desk, out = move(cal, monkeypatch, words="Make it 30 minutes longer", new_when="30 minutes longer")
    assert not out["ok"] and cal.entries == [LATE] and not cal.done


def test_a_rename_opens_no_times(monkeypatch):
    cal = GuestWindow([LATE], made=True)
    _desk, out = move(cal, monkeypatch, words="Rename it to team lunch", new_title="team lunch")
    assert out.get("verified") is True and cal.entries == [("team lunch", *LATE[1:])] and "open when" not in cal.done, out


# =========================================================================== what the opened button may be like


@pytest.mark.parametrize("how", [{"unfolds": "beside"}, {"unfolds": "instead"}, {"lags": True}])
def test_each_way_the_fields_can_show(monkeypatch, how):
    cal = GuestWindow([LATE], made=True, **how)
    _desk, out = move(cal, monkeypatch, new_when="tomorrow at 9 am")
    assert out["verified"] is True and cal.entries == [at(TOMORROW, "09:00", "09:30")] and not cal.keys, out


def test_a_button_that_opens_nothing_changes_nothing(monkeypatch):
    cal = GuestWindow([LATE], made=True, unfolds="nothing")
    _desk, out = move(cal, monkeypatch)
    assert untouched(cal, out) and "one button" in out["summary"]


def test_text_that_is_shown_and_not_heard_is_typed_with_keys(monkeypatch):
    """The form offers no Save then: it has not heard of a change, whatever its fields show."""
    cal = GuestWindow([LATE], made=True, unfolds="instead", shown_only="keys help")
    _desk, out = move(cal, monkeypatch)
    assert out["verified"] is True and cal.entries == [MOVED] and "a" in cal.keys, out


def test_the_keys_find_their_fields_again_when_the_button_was_shut_to_be_read(monkeypatch):
    cal = GuestWindow([LATE], made=True, unfolds="beside", lags=True, shown_only="keys help")
    _desk, out = move(cal, monkeypatch)
    assert out["verified"] is True and cal.entries == [MOVED] and "a" in cal.keys, out


def test_a_day_that_stays_is_not_typed(monkeypatch):
    cal = GuestWindow([(TITLE, date(2027, 1, 8), 1140, 1200)], made=True, unfolds="instead", at=date(2027, 1, 8), shown_only="keys help")
    desk = Desk(cal, monkeypatch)
    out = desk.say("Move the dummy event to 8 pm", when="January 8 at 7 pm", action="change", new_when="8 pm")
    assert out["verified"] is True and set(cal.keys) == {"a", "b"}, (cal.keys, out)


def test_text_that_the_page_wrote_over_is_put_in_once_more(monkeypatch):
    """Leaving one field writes all of them anew (a real Chrome, on the practice page): keys are not needed for that."""
    cal = GuestWindow([LATE], made=True, unfolds="instead")
    cal.redraws = True
    _desk, out = move(cal, monkeypatch, new_when="tomorrow at 9 am for an hour")
    assert out["verified"] is True and cal.entries == [at(TOMORROW, "09:00", "10:00")] and not cal.keys, (cal.keys, out)


def test_nothing_is_typed_in_an_empty_field():
    """"Select all" in an empty field takes the whole page."""
    wrote = []
    hands = SimpleNamespace(write_in=lambda *a: wrote.append(a) or True, focused=lambda _i: True, leave=lambda _i: None)
    window = tm.Move(hands, 1, {"title": TITLE, "day": f"{TODAY}", "at": "22:00"}, False, None, seconds=1.0)
    assert window._type(SimpleNamespace(role="combobox", value="10:00 PM"), "11:00 PM") is True and len(wrote) == 1
    assert window._type(SimpleNamespace(role="combobox", value=""), "11:00 PM") is False and len(wrote) == 1


def test_an_event_whose_length_the_calendar_does_not_tell_keeps_it(monkeypatch):
    """The form says how long it is; here its end does not move with its start."""
    cal = GuestWindow([LATE], made=True)
    plan, hears = ch._window_plan, cal._hears

    async def untold(base):
        return {**await plan(base), "minutes": 0}

    def stays(ref, text):
        end = cal.new["b"]
        hears(ref, text)
        if ref == "a":
            cal.new["b"] = end

    monkeypatch.setattr(ch, "_window_plan", untold)
    cal._hears = stays
    _desk, out = move(cal, monkeypatch, new_when="9 pm")
    assert cal.entries == [at(TODAY, "21:00", "21:30")], out


@pytest.mark.parametrize("unfolds", ["beside", "instead"])
def test_a_page_that_never_hears_it_saves_nothing(monkeypatch, unfolds):
    cal = GuestWindow([LATE], made=True, unfolds=unfolds, shown_only="always")
    _desk, out = move(cal, monkeypatch)
    assert untouched(cal, out)


def test_keys_go_only_to_the_field_that_has_the_focus(monkeypatch):
    cal = GuestWindow([LATE], made=True, unfolds="instead", shown_only="keys help")
    cal.focused = lambda item: False
    _desk, out = move(cal, monkeypatch)
    assert untouched(cal, out) and not cal.keys


# =========================================================================== nothing is saved that does not read as asked


def test_a_start_that_does_not_read_as_asked_is_not_saved(monkeypatch):
    cal = GuestWindow([LATE], made=True, strays=600)
    _desk, out = move(cal, monkeypatch)
    assert untouched(cal, out)


def test_an_end_that_does_not_read_as_asked_is_not_saved(monkeypatch, shape):
    if shape == "with fields":
        pytest.skip("the same page twice")
    cal = GuestWindow([LATE], made=True)
    real = cal._hears

    def hears(ref, text):
        real(ref, text)
        cal.new["b"] = cal.new["a"] + 45

    cal._hears = hears
    _desk, out = move(cal, monkeypatch, words="Make it an hour long", new_when="an hour long")
    assert untouched(cal, out)


def test_an_end_on_another_day_is_not_saved(monkeypatch):
    cal = GuestWindow([LATE], made=True)
    real = cal._hears

    def hears(ref, text):
        real(ref, text)
        if ref == "a":
            cal.new["b"] += 1440

    cal._hears = hears
    real_row = cal._when_rows  # ... and the button says only the times, so that the field for the end's day is what tells
    cal._when_rows = lambda: [r for r in real_row() if r[4] != "when" or not cal.unfolded]
    monkeypatch.setattr(ch._Window, "_wanted", lambda self, fields, start, title, was=ch._Window._wanted: [
        w for w in was(self, fields, start, title) if w[0] == "start time"])
    _desk, out = move(cal, monkeypatch)
    assert untouched(cal, out)


@pytest.mark.parametrize("unreadable", [None, 600])
def test_an_event_whose_form_does_not_read_as_it_is_left_alone(monkeypatch, unreadable):
    """Its start can't be read in the form, or is not the event's."""
    cal = GuestWindow([LATE], made=True)
    put = cal.put

    def other(*a, **kw):
        put(*a, **kw)
        if unreadable is None:
            cal._when_rows = lambda: []
        else:
            cal.new["a"], cal.new["b"] = unreadable, unreadable + 30
            cal.was = (list(cal.chips), dict(cal.new))

    cal.put = other
    _desk, out = move(cal, monkeypatch, new_when="tomorrow")
    assert untouched(cal, out) and "open when" not in cal.done


def test_the_form_is_read_again_before_save(monkeypatch):
    """The user, or Teams, changes the time while Voxling's question is up."""
    cal = GuestWindow([LATE], guests_of={TITLE: [OLD]})

    def meddle(window):
        window.new["a"], window.new["b"] = 600, 630

    cal.meddle = meddle
    _desk, out = move(cal, monkeypatch)
    assert untouched(cal, out)


@pytest.mark.parametrize("what", ["another end", "no end", "a name being typed"])
def test_the_whole_form_is_read_again_before_save(monkeypatch, what):
    """While the question is up the end changes, or can't be read any more, or somebody types in the attendees field."""
    cal = GuestWindow([LATE], made=True, guests_of={TITLE: [OLD]}, unfolds="instead")
    rows = cal._when_rows

    def meddle(window):
        if what == "another end":
            window.new["b"] += 30
        elif what == "no end":
            window._when_rows = lambda: [r for r in rows() if r[4] not in ("b", "when")]
        else:
            window.text = "sam"

    cal.meddle = meddle
    desk, out = move(cal, monkeypatch, words="Make it an hour long", new_when="an hour long")
    assert desk.asked and untouched(cal, out)


# =========================================================================== other people are told only after a yes


def test_other_people_in_it_are_asked_about_and_told_after_a_yes(monkeypatch):
    cal = GuestWindow([LATE], guests_of={TITLE: [OLD]})
    desk, out = move(cal, monkeypatch)
    (title, words, kind), = desk.asked
    assert title == guest_field.ASK_SEND and OLD in words and "23:00" in words and "dummy event" in words and kind == "send"
    assert out["verified"] is True and cal.sent == [(TITLE, (OLD,))] and cal.entries == [MOVED], out
    assert "sent the change to the other people" in out["summary"] and out["data"]["sent"] is True


def test_a_no_shuts_the_form_and_tells_nobody(monkeypatch):
    cal = GuestWindow([LATE], guests_of={TITLE: [OLD]})
    desk, out = move(cal, monkeypatch, answer=False)
    assert untouched(cal, out) and len(desk.asked) == 1 and "did not get a yes" in out["summary"]


def test_one_yes_covers_one_change(monkeypatch):
    cal = GuestWindow([LATE], guests_of={TITLE: [OLD]})
    desk, out = move(cal, monkeypatch)
    assert out["verified"] is True
    again = desk.say("Move it to 9 pm", when="today at 11 pm", action="change", new_when="9 pm")
    assert again["verified"] is True and len(desk.asked) == 2


def test_allow_everything_asks_all_the_same(monkeypatch):
    from voxling.core import allow_all

    monkeypatch.setattr(allow_all, "active", lambda _settings: True)
    cal = GuestWindow([LATE], guests_of={TITLE: [OLD]})
    desk, _out = move(cal, monkeypatch, answer=False)
    assert len(desk.asked) == 1 and not cal.sent


def test_a_button_called_send_asks_even_when_nobody_is_seen(monkeypatch):
    cal = GuestWindow([LATE], button="Send", card="nothing")
    desk, _out = move(cal, monkeypatch, answer=False)
    assert len(desk.asked) == 1 and "the other people in it" in desk.asked[0][1] and not cal.sent


@pytest.mark.parametrize("known", [{}, {OLD: "Olive Old"}])
def test_somebody_on_the_form_is_asked_about_whatever_the_button_says(monkeypatch, known):
    """A plain Save, and a card that names nobody: who stands in the form decides."""
    cal = GuestWindow([LATE], button="Save", card="nothing", guests_of={TITLE: [OLD]}, known=known)
    desk, out = move(cal, monkeypatch, answer=False)
    assert len(desk.asked) == 1 and untouched(cal, out)


def test_an_attendees_box_that_can_not_be_read_asks(monkeypatch):
    cal = GuestWindow([LATE], made=True)
    real = cal.inside
    cal.inside = lambda item: [{**r, "takes": False} for r in real(item)]
    desk, _out = move(cal, monkeypatch, answer=False)
    assert len(desk.asked) == 1 and not cal.sent


def test_no_way_to_ask_is_a_no(monkeypatch):
    from voxling.skills.runner import ASK

    cal = GuestWindow([LATE], guests_of={TITLE: [OLD]})
    monkeypatch.setattr("voxling.skills.runner.ASK", type("NoWay", (), {
        "set": staticmethod(lambda _v: ASK.set(None)), "reset": ASK.reset, "get": staticmethod(lambda: None)}))
    _desk, out = move(cal, monkeypatch)
    assert untouched(cal, out)


# =========================================================================== which event


def test_a_repeating_event_is_asked_about_before_anything(monkeypatch):
    cal = GuestWindow([LATE], series=True)
    _desk, out = move(cal, monkeypatch)
    assert out["status"] == "asking" and "repeats" in out["data"]["question"] and cal.entries == [LATE] and not cal.done


def test_a_form_that_says_it_repeats_is_shut_and_asked_about(monkeypatch):
    cal = GuestWindow([LATE], repeats="Occurs every Tuesday")
    _desk, out = move(cal, monkeypatch)
    assert out["status"] == "asking" and "repeats" in out["data"]["question"] and cal.entries == [LATE] and cal.new is None
    assert "Save" not in cal.done


def test_all_of_a_series_only_when_teams_offers_that(monkeypatch):
    cal = GuestWindow([LATE], repeats="Occurs every Tuesday")
    _desk, out = move(cal, monkeypatch, words="Move all of the dummy events to 11 pm", new_when="11 pm", series="all")
    assert untouched(cal, out) and "every event of the series" in out["summary"]


def test_two_of_one_name_are_asked_about(monkeypatch):
    other = at(TODAY, "15:00", "15:30")
    cal = GuestWindow([other, LATE])
    desk = Desk(cal, monkeypatch)
    out = desk.say("Move the dummy event to 11 pm", when="today", action="change", new_when="11 pm")
    assert out["status"] == "asking" and "15:00" in out["data"]["question"] and cal.entries == [other, LATE] and not cal.done


def test_two_at_one_time_can_not_be_told(monkeypatch):
    cal = GuestWindow([LATE])
    real = ch._window_plan

    async def twice(base):
        return {**await real(base), "copies": 2}

    monkeypatch.setattr(ch, "_window_plan", twice)
    _desk, out = move(cal, monkeypatch)
    assert untouched(cal, out) and "2 times" in out["summary"] and not cal.done


def test_someone_elses_meeting_is_not_moved(monkeypatch):
    cal = GuestWindow([LATE], guests="theirs")
    _desk, out = move(cal, monkeypatch)
    assert untouched(cal, out) and "someone else made" in out["summary"] and out["error"] == tm.THEIRS


# =========================================================================== afterwards


def test_moved_is_said_only_when_the_calendar_shows_it(monkeypatch):
    cal = GuestWindow([LATE])

    def store():
        cal.new = cal.selected = None  # the form closes, and the event is as it was

    cal._store = store
    _desk, out = move(cal, monkeypatch)
    assert not out["ok"] and out["verified"] is False and "does not show as asked" in out["summary"], out


@pytest.mark.parametrize("people", [[], [OLD]])
@pytest.mark.parametrize("closes", [True, False])
def test_a_save_that_raised_and_changed_nothing_is_no_change(monkeypatch, closes, people):
    """The press ended in an error, so it may have worked or not: the calendar shows the event where it was."""
    cal = GuestWindow([LATE], guests_of={TITLE: people})
    real = cal.press

    def press(item):
        if item.ref[1] != "Save" or cal.new is None:
            return real(item)
        cal.done.append("Save")
        if closes:
            cal.new = cal.selected = None
        return None

    cal.press = press
    _desk, out = move(cal, monkeypatch)
    assert not out["ok"] and out["summary"].startswith("Not changed") and cal.entries == [LATE], out
    assert not people or "Do NOT go on with a screen job" in out["summary"]


def test_a_length_the_calendar_does_not_show_is_not_said_to_be_done(monkeypatch):
    cal = GuestWindow([LATE], made=True)
    real = cal._store

    def store():
        real()
        cal.entries = [LATE]

    cal._store = store
    _desk, out = move(cal, monkeypatch, words="Make it an hour long", new_when="an hour long")
    assert out["verified"] is False and "30 minutes long" in out["seen"], out


@pytest.mark.parametrize("name, minutes, verified", [
    ("dummy event, 10:00 PM to 11:00 PM", 60, True), ("dummy event, 10:00 PM", 60, None),
    ("dummy event, 10:00 PM Monday, December 21, 2026 to 12:30 AM Tuesday, December 22, 2026", 0, False)])
def test_what_the_entry_says_decides(name, minutes, verified):
    from types import SimpleNamespace

    got = cc.Look("found", match=cc.Match("found", SimpleNamespace(name=name), "22:00"))
    plan = {"app": "teams", "title": TITLE, "day": "2026-12-22", "at": "22:00", "minutes": 30, "new_minutes": minutes}
    out = tm._after(plan, SimpleNamespace(opened_tabs={}), {}, tg.Came("saved", look=got), datetime(2026, 12, 22, 22), TITLE, "Teams")
    assert out.verified is verified, out


@pytest.mark.parametrize("veils", [False, True])
def test_what_teams_asks_after_save_is_told_and_never_answered(monkeypatch, veils):
    asks = ("Who should get the update?", "Everyone", "Nobody")
    cal = GuestWindow([LATE], question=asks, veils=veils)
    _desk, out = move(cal, monkeypatch)
    assert out.get("verified") is not True and all(a in out["summary"] for a in asks) and cal.done[-1] == "Save"
    assert "Never say it is done" in out["summary"] and cal.entries == [LATE]


# =========================================================================== an event that ends after midnight


@pytest.mark.parametrize("text", [
    "Fri 1/8/2027 11:30 PM - Sat 1/9/2027 12:30 AM", "Fri 1/8/2027 11:30 PM – Sat 1/9/2027 12:30 AM",
    "Fri 1/8/2027 11:30 PM to Sat 1/9/2027 12:30 AM", "vie 8/1/2027 23:30 - sáb 9/1/2027 0:30",
    "ven. 08/01/2027 23:30 - sam. 09/01/2027 00:30", "vr 8-1-2027 23:30 - za 9-1-2027 00:30",
    "الجمعة 8/1/2027 11:30 م - السبت 9/1/2027 12:30 ص", "Fri 1/8/2027 11:30 PM - 12:30 AM"])
def test_a_button_that_names_the_day_it_ends_on_too(text):
    assert ef._only_when(text, date(2027, 1, 8)) == (frozenset({date(2027, 1, 8)}), ["23:30", "00:30"])


@pytest.mark.parametrize("text", [
    "Fri 1/8/2027 11:30 PM - Sun 1/10/2027 12:30 AM",  # two days on
    "Sat 1/9/2027 11:30 PM - Fri 1/8/2027 12:30 AM", "Fri 1/8/2027 - Sat 1/9/2027 11:30 PM 12:30 AM"])
def test_two_days_that_are_no_night_are_not_read(text):
    assert ef._only_when(text, date(2027, 1, 8))[0] == frozenset()


def test_an_event_that_ends_after_midnight_is_moved(monkeypatch):
    late = at(TODAY, "23:30", "00:30")
    cal = GuestWindow([late], made=True)
    desk = Desk(cal, monkeypatch)
    out = desk.say("Move the dummy event to 8 pm", when="today at 11:30 pm", action="change", new_when="8 pm")
    assert out["verified"] is True and cal.entries == [at(TODAY, "20:00", "21:00")], out


def test_nothing_of_the_event_reaches_the_log(monkeypatch, caplog):
    import logging

    with caplog.at_level(logging.INFO, logger="voxling"):
        move(GuestWindow([LATE], guests_of={TITLE: [OLD]}), monkeypatch)
    assert "teams move:" in caplog.text and TITLE not in caplog.text and OLD not in caplog.text
