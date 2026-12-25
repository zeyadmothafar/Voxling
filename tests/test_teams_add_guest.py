"""A guest for an event that is in Teams already (``skills.teams_guests``). 25 Dec 2026: "add someone to the event in my Teams
calendar" was answered with "not built", while a new event could have guests from the start.

Stand-ins only (``teams_guest_page``): no Teams, no calendar, no mouse, no microphone, no screen. The people list is in a
temporary folder. Every name and address is made up, at example.com.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.teams_guest_page import GuestWindow
from tests.test_calendar_change import LATE, MORNING, TITLE, TODAY, Desk, at, fast, quick  # noqa: F401 - short waits
from voxling.core import allow_all, guest_card, guest_field
from voxling.core import people as P
from voxling.skills import calendar_change as ch
from voxling.skills import calendar_check as cc
from voxling.skills import events
from voxling.skills import teams_guests as tg
from voxling.skills.runner import ASK, DraftTracker

SAM, SARA, OLD = "sam@example.com", "sara@example.com", "old@example.com"
SAY = "Add sam@example.com to the dummy event"
WHEN = dict(when="today at 10 pm", action="change")


@pytest.fixture(autouse=True, params=["as the real page", "with fields"])
def shape(request, monkeypatch):
    """Every test on both: the event's page as the real Teams showed it on 25 Dec 2026, and a form with a field for each thing."""
    monkeypatch.setattr(GuestWindow, "MADE", request.param == "as the real page")
    return request.param


@pytest.fixture(autouse=True)
def alone(monkeypatch, tmp_path):
    monkeypatch.setattr(P, "store_path", lambda: tmp_path / "people.json")
    P.PeopleStore().add(P.Person("Sara Ahmed", SARA))
    for name, value in (("PICK_S", 0.05), ("GUEST_S", 0.4), ("FILL_S", 3.0), ("SEND_S", 2.0), ("BACK_S", 2.0), ("SHUT_S", 1.0)):
        monkeypatch.setattr(tg, name, value)
    monkeypatch.setattr(ch, "EDIT_S", 0.01)
    guest_field.forget()
    guest_card.forget()
    yield
    guest_field.forget()
    guest_card.forget()


class Teams(Desk):
    """``Desk``, with an answer of its own for the card and for the question after it."""

    def __init__(self, cal, monkeypatch, **kw):
        super().__init__(cal, monkeypatch, **kw)
        self.cards, self.typed = [], {}

    def say(self, words, card=True, send=True, press=True, **args):
        async def confirm(request):
            self.asked.append((str(request["title"]), str(request["detail"]), request["kind"]))
            shown = guest_card.of(request)
            self.cal.lose_focus()
            if shown is None:
                return send
            self.cards.append(shown)
            if self.typed:
                guest_card.put(shown["token"], self.typed)
            if card and press:
                guest_card.press(shown["token"])
            return card

        self.runner.drafts = DraftTracker(words)
        return asyncio.run(self.runner.call(events.NAME, {"title": TITLE, **args}, mode="background", confirm=confirm))


def untouched(cal, *entries):
    """Nothing was sent, the event is as it was, and its form is shut."""
    assert not cal.sent and cal.new is None and cal.entries == list(entries or [LATE]), (cal.sent, cal.new, cal.entries)
    return True


# =========================================================================== it is done, and seen


@pytest.mark.parametrize("lang", ["en", "es", "fr", "nl", "ar"])
def test_one_guest_by_address_is_added_sent_and_seen(monkeypatch, lang, shape):
    cal = GuestWindow([MORNING, LATE], lang=lang)
    desk = Teams(cal, monkeypatch)
    out = desk.say(SAY, attendees=[SAM], **WHEN)
    assert out["ok"] and out["verified"] is True and cal.sent == [(TITLE, (SAM,))], out
    assert cal.entries == [MORNING, LATE] and cal.new is None and out["data"]["added"] == [SAM]
    card, question = desk.asked
    assert [g["address"] for g in desk.cards[0]["guests"]] == [SAM] and SAM in card[0]
    assert question[0] == guest_field.ASK_SEND and SAM in question[1] and "dummy event" in question[1]
    assert question[1].endswith(tg.IF_OTHERS)  # nobody was seen in it
    assert cal.keys == (["text"] if shape == "as the real page" else [])  # and no Enter: the list's own entry was enough
    assert SAM in out["summary"] and "Added" in out["summary"]


def test_a_name_takes_its_address_from_the_people_list(monkeypatch):
    cal = GuestWindow([LATE], known={SARA: "Sara Ahmed"}, card="name")
    out = (desk := Teams(cal, monkeypatch)).say("Add Sara to the dummy event", attendees=["Sara"], **WHEN)
    assert out["ok"] and out["verified"] is True and cal.sent == [(TITLE, (SARA,))], out
    assert desk.cards[0]["guests"][0]["address"] == SARA and desk.cards[0]["app"] == "teams"
    assert SARA in desk.asked[1][1]  # the question names the address, not only the name


def test_a_name_nobody_knows_is_asked_for_on_the_card(monkeypatch):
    cal = GuestWindow([LATE])
    desk = Teams(cal, monkeypatch)
    desk.typed = {0: "zed@example.com"}
    out = desk.say("Add Zed to the dummy event", attendees=["Zed"], **WHEN)
    assert out["verified"] is True and cal.sent == [(TITLE, ("zed@example.com",))], out
    cal = GuestWindow([LATE])  # a yes with no address on the card adds nobody
    out = Teams(cal, monkeypatch).say("Add Zed to the dummy event", attendees=["Zed"], **WHEN)
    assert not out["ok"] and untouched(cal) and not cal.done


def test_two_guests_are_both_added_with_one_question(monkeypatch):
    cal = GuestWindow([LATE])
    desk = Teams(cal, monkeypatch)
    out = desk.say("Add Sara and sam@example.com to the dummy event", attendees=["Sara", SAM], **WHEN)
    assert out["verified"] is True and cal.sent == [(TITLE, (SARA, SAM))] and len(desk.asked) == 2, out
    assert SARA in desk.asked[1][1] and SAM in desk.asked[1][1] and out["data"]["added"] == [SARA, SAM]


@pytest.mark.parametrize("card", ["address", "count", "nothing"])
def test_the_people_already_in_it_are_kept_and_the_question_says_they_may_be_told(monkeypatch, card):
    """Also where only the event's own form shows them, and its card does not."""
    cal = GuestWindow([LATE], guests_of={TITLE: [OLD]}, card=card)
    desk = Teams(cal, monkeypatch)
    out = desk.say(SAY, attendees=[SAM], **WHEN)
    assert out["verified"] is True and cal.sent == [(TITLE, (OLD, SAM))], out
    assert desk.asked[1][1].endswith(ch.ALSO_TOLD) and out["data"]["added"] == [SAM]


def test_it_can_move_the_event_with_the_same_question(monkeypatch, shape):
    cal = GuestWindow([LATE])
    desk = Teams(cal, monkeypatch)
    out = desk.say("Move the dummy event to 11 pm and add sam@example.com", attendees=[SAM], new_when="11 pm", **WHEN)
    if shape == "as the real page":  # its times are on one button, which nothing opens yet: all or nothing, and said
        assert not out["ok"] and "no start time" in out["summary"] and untouched(cal) and not cal.keys, out
        return
    assert out["verified"] is True and cal.entries == [at(TODAY, "23:00", "23:30")] and cal.sent == [(TITLE, (SAM,))], out
    assert "23:00" in desk.asked[1][1] and "23:00" in out["summary"]


def test_a_guest_who_is_in_it_already_changes_and_sends_nothing(monkeypatch):
    cal = GuestWindow([LATE], guests_of={TITLE: [SAM]})
    desk = Teams(cal, monkeypatch)
    out = desk.say(SAY, attendees=[SAM], **WHEN)
    assert out["ok"] and untouched(cal) and len(desk.asked) == 1 and "already in it" in out["summary"], out


def test_an_address_in_the_description_is_no_guest(monkeypatch):
    """The form's description holds old@example.com: that is not "a guest already", and not "other people are in it"."""
    cal = GuestWindow([LATE])
    desk = Teams(cal, monkeypatch)
    out = desk.say("Add old@example.com to the dummy event", attendees=[OLD], **WHEN)
    assert out["verified"] is True and cal.sent == [(TITLE, (OLD,))] and desk.asked[1][1].endswith(tg.IF_OTHERS), out


def test_teams_showing_a_chat_opens_its_calendar_first(monkeypatch):
    cal = GuestWindow([LATE], showing=False)
    out = Teams(cal, monkeypatch).say(SAY, app="teams", attendees=[SAM], **WHEN)
    assert out["verified"] is True and cal.sent == [(TITLE, (SAM,))] and cal.pressed[0] == "Calendar", out


def test_a_page_that_opens_to_be_read_is_opened_for_editing_once(monkeypatch):
    cal = GuestWindow([LATE], to_read=True)
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert out["verified"] is True and cal.sent == [(TITLE, (SAM,))] and cal.done.count("edit") == 1, out


def test_a_page_to_be_read_that_has_its_title_in_a_field_is_opened_for_editing(monkeypatch):
    """25 Dec 2026, the real Teams: what opened showed the event's name in a field, and no time that could be read."""
    cal = GuestWindow([LATE], to_read="field")
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert out["verified"] is True and cal.sent == [(TITLE, (SAM,))] and cal.done.count("edit") == 1, out


def test_a_form_whose_day_and_time_come_after_its_name_is_waited_for(monkeypatch):
    monkeypatch.setattr(ch, "WHEN_S", 2.0)
    cal = GuestWindow([LATE], when_after=0.4)
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert out["verified"] is True and cal.sent == [(TITLE, (SAM,))], out


def test_a_form_that_never_shows_its_time_gets_no_guest(monkeypatch):
    """The user's own event has nothing else that proves it is the one: nothing is typed, and it is shut."""
    cal = GuestWindow([LATE], when_after=1e9)
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert not out["ok"] and "start time could not be read" in out["summary"] and untouched(cal) and not cal.keys, out
    assert not any(str(d).startswith("option") for d in cal.done)


# =========================================================================== how an address becomes a guest


def test_enter_takes_an_address_that_no_list_offers(monkeypatch):
    cal = GuestWindow([LATE], lists=False)
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert out["verified"] is True and cal.keys[-1:] == ["enter"] and cal.keys.count("enter") == 1, out


def test_keys_are_typed_where_the_field_does_not_hear_what_is_put_in_it(monkeypatch):
    cal = GuestWindow([LATE], deaf=True)
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert out["verified"] is True and "text" in cal.keys and cal.sent == [(TITLE, (SAM,))], out


def test_enter_is_never_pressed_over_a_list_that_offers_someone_else(monkeypatch):
    cal = GuestWindow([LATE], lists=False, offers=("Sam Other, sam.other@example.com",))
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert not out["ok"] and "enter" not in cal.keys and untouched(cal) and "screen job" in out["summary"], out


@pytest.mark.parametrize("lists", [False, True])
def test_plain_text_with_the_address_is_no_entry_of_the_list(monkeypatch, lists):
    """What was typed stands under the field as text too: it is never pressed, and never taken for the guest."""
    cal = GuestWindow([LATE], lists=lists, echo=True)
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert out["verified"] is True and cal.sent == [(TITLE, (SAM,))] and "echo" not in cal.done, out
    assert ("enter" in cal.keys) is not lists  # with no entry to pick, Enter in the field


def test_plain_text_with_the_address_does_not_make_a_guest(monkeypatch):
    cal = GuestWindow([LATE], lists=False, enters=False, echo=True)
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert not out["ok"] and "did not become a guest" in out["summary"] and untouched(cal), out


def test_the_exact_address_is_picked_among_people_who_are_alike(monkeypatch):
    cal = GuestWindow([LATE], offers=("Sam Other, sam.other@example.com", "xsam@example.com"))
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert out["verified"] is True and cal.sent == [(TITLE, (SAM,))], out


def test_someone_who_slips_in_with_the_guest_stops_it(monkeypatch):
    cal = GuestWindow([LATE], slips="other@example.com")
    desk = Teams(cal, monkeypatch)
    out = desk.say(SAY, attendees=[SAM], **WHEN)
    assert not out["ok"] and untouched(cal) and len(desk.asked) == 1 and "nobody asked for" in out["summary"], out


# =========================================================================== it stops, and nothing is sent


@pytest.mark.parametrize("everything", [False, True])
def test_a_no_on_the_card_touches_nothing(monkeypatch, everything):
    monkeypatch.setattr(allow_all, "active", lambda _settings: everything)
    cal = GuestWindow([LATE])
    out = (desk := Teams(cal, monkeypatch)).say(SAY, card=False, attendees=[SAM], **WHEN)
    assert out["status"] == "declined" and untouched(cal) and not cal.done and len(desk.asked) == 1, out


def test_a_yes_that_is_not_the_cards_button_adds_nobody(monkeypatch):
    cal = GuestWindow([LATE])
    out = Teams(cal, monkeypatch).say(SAY, press=False, attendees=[SAM], **WHEN)
    assert not out["ok"] and untouched(cal) and not cal.done and out["data"]["reason"] == "card", out


@pytest.mark.parametrize("asks", [True, False])
@pytest.mark.parametrize("everything", [False, True])
def test_a_no_before_sending_takes_everything_back_also_under_allow_everything(monkeypatch, everything, asks):
    monkeypatch.setattr(allow_all, "active", lambda _settings: everything)
    cal = GuestWindow([LATE], guests_of={TITLE: [OLD]}, asks=asks)
    desk = Teams(cal, monkeypatch)
    out = desk.say(SAY, send=False, attendees=[SAM], **WHEN)
    assert len(desk.asked) == 2 and not out["ok"] and untouched(cal) and cal.people[TITLE] == [OLD], out
    assert "Nothing was saved, and nobody was told" in out["summary"] and "screen_job" not in out["summary"]


def test_a_save_button_is_asked_about_like_a_send(monkeypatch):
    monkeypatch.setattr(allow_all, "active", lambda _settings: True)
    cal = GuestWindow([LATE], button="Save")
    desk = Teams(cal, monkeypatch)
    assert not desk.say(SAY, send=False, attendees=[SAM], **WHEN)["ok"] and untouched(cal) and len(desk.asked) == 2
    assert desk.say(SAY, attendees=[SAM], **WHEN)["verified"] is True and len(desk.asked) == 4


@pytest.mark.parametrize("others", [[], [OLD]])
def test_a_form_that_can_not_be_shut_has_the_guest_taken_out_and_is_told(monkeypatch, shape, others):
    cal = GuestWindow([LATE], guests_of={TITLE: others}, shuts=False)
    out = Teams(cal, monkeypatch).say(SAY, send=False, attendees=[SAM], **WHEN)
    assert not out["ok"] and not cal.sent and "still open and NOT saved" in out["summary"], out
    if shape == "as the real page" and others:  # its guests have no Remove, and the box is never emptied of somebody else
        assert cal.chips == [OLD, SAM] and "the new guest may still be in it" in out["summary"], out
    else:
        assert cal.chips == others and "may still be in it" not in out["summary"], out


@pytest.mark.parametrize("text, reads", [
    ("Fri 1/8/2027 7:00 PM - 7:30 PM", True), ("Fri 08/01/2027 19:00 - 19:30", True), ("vie 8/1/2027 19:00 - 19:30", True),
    ("ven. 08/01/2027 19 h 00 - 19 h 30", True), ("vr 8-1-2027 van 19:00 tot 19:30", True), ("الجمعة 8/1/2027 7:00 م - 7:30 م", True),
    ("Friday, January 8, 2027 from 7:00 PM to 7:30 PM", True), ("Fri 1/8/2027 6:00 PM - 6:30 PM", False),
    ("Fri 1/15/2027 7:00 PM - 7:30 PM", False), ("Budget Fri 1/8/2027 7:00 PM - 7:30 PM", None), ("1/8/2027", None)])
def test_one_button_with_the_day_and_the_times_proves_the_event(text, reads):
    """The real page's button reads "collapsed" beside its name. Only a name that says when and nothing else counts."""
    from datetime import datetime

    from voxling.core.types import Element
    from voxling.skills import event_form

    form = event_form.read([Element(1, "field", "Add title", value="dummy event", rect=(300, 200, 500, 40), screen_rect=(300, 200, 500, 40)),
                            Element(2, "button", text, value="collapsed", rect=(300, 260, 400, 32), screen_rect=(300, 260, 400, 32))],
                           datetime(2027, 1, 8).date())
    assert form.judge("dummy event", datetime(2027, 1, 8, 19, 0))[0] is reads


def test_a_tuesday_in_spanish_or_french_is_no_day_in_march():
    from datetime import date

    from voxling.skills import event_form

    for text in ("mar 22/12/2026 22:00 - 22:30", "mar. 22/12/2026 22:00 - 22:30"):
        assert event_form._only_when(text, date(2026, 12, 22)) == (frozenset({date(2026, 12, 22)}), ["22:00", "22:30"])
    assert event_form.days_meant("mar 5/1/2027", date(2026, 12, 22)) == {date(2027, 1, 5)}  # 5 Jan is the Tuesday, 1 May is not
    assert event_form.days_meant("22 mar 2027", date(2027, 1, 1)) == {date(2027, 3, 22)}


def test_a_group_that_takes_no_text_or_two_of_them_is_no_attendees_field(monkeypatch):
    for change in (lambda rows: [{**r, "takes": False} for r in rows], lambda rows: [{**rows[0], "takes": False}, *(
            {**rows[0], "up": 0} for _ in range(2))]):
        cal = GuestWindow([LATE], made=True)
        real = cal.inside
        cal.inside = lambda item, real=real, change=change: change(real(item)) if real(item) else []
        out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
        assert not out["ok"] and "no attendees field" in out["summary"] and untouched(cal) and not cal.keys, out


def test_a_box_that_shows_its_field_only_with_the_focus_is_given_it(monkeypatch):
    cal = GuestWindow([LATE], made=True)
    real = cal.inside
    cal.inside = lambda item: [r if cal.focus else {**r, "takes": False} for r in real(item)]
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert out["verified"] is True and cal.sent == [(TITLE, (SAM,))], out


def test_no_way_to_ask_is_a_no(monkeypatch):
    cal = GuestWindow([LATE])
    desk = Teams(cal, monkeypatch)
    real = ASK.set
    monkeypatch.setattr("voxling.skills.runner.ASK", type("NoWay", (), {"set": staticmethod(lambda _v: real(None)), "reset": ASK.reset,
                                                                        "get": staticmethod(lambda: None)}))
    out = desk.say(SAY, attendees=[SAM], **WHEN)
    assert not out["ok"] and untouched(cal), out


def test_one_yes_covers_this_event_and_these_guests_for_ten_minutes(monkeypatch):
    cal = GuestWindow([LATE], loses=(SAM,))
    desk = Teams(cal, monkeypatch)
    desk.say(SAY, attendees=[SAM], **WHEN)
    assert len(desk.asked) == 2
    desk.say(SAY, attendees=[SAM], **WHEN)
    assert len(desk.asked) == 3 and len(cal.sent) == 2  # the card again, and no second question
    desk.say("Add Sara to it", attendees=["Sara"], **WHEN)
    assert len(desk.asked) == 5  # another guest: asked
    now = guest_field.time.monotonic()
    monkeypatch.setattr(guest_field.time, "monotonic", lambda: now + guest_field.COVER_S + 5)
    assert not guest_field.covered(("teams event", 5), [SAM])


@pytest.mark.parametrize("what", ["guest", "a guest without a Remove", "a guest by name", "title", "question"])
def test_a_form_that_changed_while_the_question_was_open_is_not_sent(monkeypatch, what):
    cal = GuestWindow([LATE])

    def meddle(window):
        if what == "guest":
            window.chips.append("other@example.com")
        elif what == "a guest without a Remove":
            window.bare.add("other@example.com")
            window.chips.append("other@example.com")
        elif what == "a guest by name":
            window.known["other@example.com"] = "Olga Other"
            window.chips.append("other@example.com")
        elif what == "title":
            window.new["title"] = "something else"
        else:
            window.throwing = True

    cal.meddle = meddle
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert not out["ok"] and not cal.sent and "Nothing was saved" in out["summary"], out


def test_a_repeating_event_stops_and_asks(monkeypatch):
    cal = GuestWindow([LATE], series=True)
    desk = Teams(cal, monkeypatch)
    out = desk.say(SAY, attendees=[SAM], **WHEN)
    assert out["status"] == "asking" and "repeats" in out["data"]["question"] and not desk.asked and untouched(cal), out


def test_a_series_that_only_its_form_tells_stops_and_asks(monkeypatch):
    cal = GuestWindow([LATE], repeats="Occurs every Tuesday")
    desk = Teams(cal, monkeypatch)
    out = desk.say(SAY, attendees=[SAM], **WHEN)
    assert out["status"] == "asking" and "repeats" in out["data"]["question"] and len(desk.asked) == 1 and untouched(cal), out
    cal = GuestWindow([LATE], repeats="Does not repeat")  # every form says that
    assert Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)["verified"] is True


def test_all_of_a_series_is_not_done_when_teams_offers_only_this_one(monkeypatch):
    cal = GuestWindow([LATE], series=True)
    out = Teams(cal, monkeypatch).say("Add sam@example.com to all events of the dummy event series", attendees=[SAM], series="all", **WHEN)
    assert not out["ok"] and untouched(cal), out


def test_an_event_that_is_not_there(monkeypatch):
    cal = GuestWindow([MORNING])
    desk = Teams(cal, monkeypatch)
    out = desk.say(SAY, attendees=[SAM], **WHEN)
    assert not out["ok"] and not desk.asked and untouched(cal, MORNING) and "is not on the calendar" in out["summary"]


def test_two_events_of_that_name(monkeypatch):
    two = [LATE, at(TODAY, "20:00", "20:30")]
    cal = GuestWindow(two)
    desk = Teams(cal, monkeypatch)
    out = desk.say(SAY, attendees=[SAM], when="today", action="change")
    assert out["status"] == "asking" and "20:00, 22:00" in out["data"]["question"] and not desk.asked and untouched(cal, *two), out


def test_two_events_of_that_name_at_the_same_time(monkeypatch):
    real = cc.look

    def twice(*a, **kw):
        got = real(*a, **kw)
        got.match.copies = 2
        return got

    monkeypatch.setattr(cc, "look", twice)
    cal = GuestWindow([LATE])
    desk = Teams(cal, monkeypatch)
    out = desk.say(SAY, attendees=[SAM], **WHEN)
    assert not out["ok"] and not desk.asked and out["data"]["reason"] == "copies" and untouched(cal), out


def test_a_meeting_of_someone_else_gets_no_guests(monkeypatch):
    cal = GuestWindow([LATE], guests="theirs")
    desk = Teams(cal, monkeypatch)
    out = desk.say(SAY, attendees=[SAM], **WHEN)
    assert not out["ok"] and not desk.asked and out["data"]["reason"] == "theirs" and untouched(cal), out


def test_a_question_box_that_is_open_in_teams(monkeypatch):
    """Nothing is pressed behind it."""
    cal = GuestWindow([LATE], showing=False)
    cal.dialogs = lambda hwnd, page_only=False: [(300, 300, 500, 300)]
    desk = Teams(cal, monkeypatch)
    out = desk.say(SAY, app="teams", attendees=[SAM], **WHEN)
    assert not out["ok"] and not desk.asked and not cal.pressed and untouched(cal), out


def test_a_form_that_is_open_already_is_left_alone(monkeypatch):
    cal = GuestWindow([LATE])
    cal.put("draft of the user", TODAY, 600, 630, "fields")
    desk = Teams(cal, monkeypatch)
    out = desk.say(SAY, app="teams", attendees=[SAM], **WHEN)
    assert not out["ok"] and cal.new["title"] == "draft of the user" and not cal.done and not desk.asked and not cal.sent, out


def test_a_form_without_the_field_is_shut_again(monkeypatch):
    cal = GuestWindow([LATE], field=False)
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert not out["ok"] and untouched(cal) and "no attendees field" in out["summary"], out


# =========================================================================== never "done" unless it is seen


@pytest.mark.parametrize("card", ["address", "count", "nothing"])
def test_a_guest_who_is_not_on_the_event_afterwards_is_not_said_to_be(monkeypatch, card):
    cal = GuestWindow([LATE], loses=(SAM,), card=card)
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert cal.sent and out.get("verified") is not True and not out["data"]["added"], out
    assert "could not be confirmed" in out["summary"] and "Added" not in out["summary"]


def test_a_card_that_only_counts_is_followed_by_the_events_page(monkeypatch):
    cal = GuestWindow([LATE], card="count")
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert out["verified"] is True and cal.new is None and len(cal.sent) == 1, out


def test_send_is_the_button_and_never_the_one_that_opens_its_options(monkeypatch):
    """25 Dec 2026, the third real check: the guest was in, and two buttons called "Send" were there, so none was found."""
    cal = GuestWindow([LATE], made=True)
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert out["verified"] is True and cal.sent == [(TITLE, (SAM,))] and cal.done.count("Save") == 1, out


def test_two_plain_sends_stop_it(monkeypatch):
    cal = GuestWindow([LATE], made=True, sends=2)
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert not out["ok"] and "no one Send or Save" in out["summary"] and untouched(cal), out


def test_a_send_that_only_opens_its_options_is_none(monkeypatch):
    cal = GuestWindow([LATE], made=True, sends=0)
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert not out["ok"] and "no one Send or Save" in out["summary"] and untouched(cal), out


@pytest.mark.parametrize("veils", [False, True])
def test_what_teams_asks_after_send_is_told_and_never_answered(monkeypatch, veils):
    """Who gets the update is the user's to say. The stand-in fails the test when anything in the question is pressed."""
    asks = ("Who should get the update?", "Everyone", "Only the ones who were added")
    cal = GuestWindow([LATE], question=asks, veils=veils)
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert out.get("verified") is not True and out["data"]["added"] == [] and not cal.sent and cal.new is not None, out
    assert all(a in out["summary"] for a in asks) and "Voxling pressed nothing in it" in out["summary"] and "Never say it is done" in out["summary"]
    assert "Added" not in out["summary"] and cal.done[-1] == "Save"  # nothing after Send: the form is not shut either


def test_a_form_that_stays_open_after_send_is_not_confirmed(monkeypatch):
    cal = GuestWindow([LATE], stays=True)
    out = Teams(cal, monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    assert out.get("verified") is not True and "still open" in out["summary"] and "Never say it is done" in out["summary"], out
    assert cal.done.count("Save") == 1


def test_a_place_that_was_asked_for_too_is_said_as_not_done(monkeypatch):
    cal = GuestWindow([LATE])
    out = Teams(cal, monkeypatch).say("Add sam@example.com to the dummy event and put it in Room 4", attendees=[SAM], location="Room 4", **WHEN)
    assert out["verified"] is True and "NOT done: its place" in out["summary"] and "NOT added" not in out["summary"], out


def test_the_log_names_nobody(monkeypatch, caplog):
    with caplog.at_level("INFO"):
        Teams(GuestWindow([LATE]), monkeypatch).say(SAY, attendees=[SAM], **WHEN)
    said = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("voxling"))
    assert "teams guests" in said and SAM not in said and TITLE not in said


# =========================================================================== the hands, and the voice


def test_keys_go_only_to_the_control_that_has_the_focus(monkeypatch):
    """The real hands with a stand-in for UI Automation: nothing is posted unless the focus was read twice to be there."""
    from types import SimpleNamespace

    from voxling.skills import webmail

    sent, focus = [], []
    monkeypatch.setattr(webmail, "_post_keys_windows", lambda hwnd, messages, held: sent.append(hwnd) or True)
    monkeypatch.setattr(tg.gc, "READING", lambda hwnd: True)
    hands = tg.Hands.__new__(tg.Hands)
    hands.uia = SimpleNamespace(has_focus=lambda _item: focus.pop(0), key_window=lambda _item: 77)
    for reads in ([False], [None], [True, False]):
        focus[:] = reads
        assert hands.enter_in("the field") is False and not sent
        focus[:] = reads
        assert hands.write_in("the field", SAM, False) is False and not sent
    focus[:] = [True, True]
    assert hands.enter_in("the field") is True and set(sent) == {77}
    hands.uia.key_window = lambda _item: 0
    focus[:] = [True, True]
    assert hands.enter_in("the field") is False


def talk(monkeypatch, tmp_path, after):
    """The request in a conversation, the card's own Yes pressed, and the question that comes next: ``after(h, live)`` goes on
    from there, with the voice still speaking (``h.quiet``)."""
    import json

    from tests import test_live_session as live
    from tests.test_live_tools import call_skill

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    cal = GuestWindow([LATE])
    Desk(cal, monkeypatch)

    async def main():
        h = live.make(skills={events.NAME: events._SKILL})
        h.cal, h.quiet, h.tools = cal, False, h.session.tools
        h.session.quiet_now = lambda: h.quiet
        await h.session.start()
        await live.say_line(h, SAY)
        h.card = await call_skill(h, name=events.NAME, args=json.dumps({"title": TITLE, "app": "teams", "attendees": [SAM], **WHEN}))
        await live.until(lambda: h.ev.pill is not None and not h.ev.pill.done(), 8.0)
        assert not aloud(h)  # the card's question goes with the call's own result, as for every card
        h.ev.click(True)  # the card's own Yes
        await live.until(lambda: len(h.ev.confirms) == 2 and not h.ev.pill.done(), 8.0)
        await after(h, live)
        await h.session.stop()
        return h

    return live.run(main())


def aloud(h) -> list[str]:
    return [t for t in h.backend.texts if "Ask them now, aloud" in t]


def ended(h) -> bool:
    return any("Added" in t or "Not changed" in t or "Not done" in t for t in h.backend.texts)


@pytest.mark.parametrize("answer", ["yes", "no"])
def test_in_a_conversation_the_card_takes_a_press_and_the_question_after_it_an_answer(monkeypatch, tmp_path, answer):
    """Through the voice's own tools: the second question comes up in the middle of the step, the voice reads it out, and
    it takes a spoken yes."""
    async def after(h, live):
        h.quiet = True
        await live.until(lambda: aloud(h), 8.0)
        assert not h.cal.sent
        h.clock.advance(4.0)
        await live.say_line(h, answer)
        await live.until(lambda: ended(h), 8.0)

    h = talk(monkeypatch, tmp_path, after)
    first, second = h.ev.confirms
    assert guest_card.of(first) is not None and guest_card.of(second) is None and SAM in h.card["needs_confirmation"]["what"]
    assert SAM in str(second["detail"]) and str(second["title"]) == guest_field.ASK_SEND
    assert len(aloud(h)) == 1 and all(w in aloud(h)[0] for w in (TITLE, SAM, str(tg.IF_OTHERS), "Never ask it again")), aloud(h)
    assert (h.cal.sent == [(TITLE, (SAM,))]) if answer == "yes" else untouched(h.cal), h.backend.texts


def test_a_yes_said_before_the_question_was_read_out_sends_nothing(monkeypatch, tmp_path):
    """The user does not look at the screen: their yes, while the voice still speaks, is about something else."""
    async def after(h, live):
        await live.say_line(h, "yes")
        await asyncio.sleep(0.1)
        assert not h.tools.pending.decision.done() and not h.cal.sent and not aloud(h)
        h.quiet = True
        await live.until(lambda: aloud(h), 8.0)
        await asyncio.sleep(0.1)
        assert not h.tools.pending.decision.done() and not h.cal.sent
        h.clock.advance(4.0)
        await live.say_line(h, "no")
        await live.until(lambda: ended(h), 8.0)

    assert untouched(talk(monkeypatch, tmp_path, after).cal)


def test_the_question_can_be_pressed_before_it_is_read_out_and_is_then_not_read(monkeypatch, tmp_path):
    async def after(h, live):
        h.ev.click(True)
        await live.until(lambda: ended(h), 8.0)

    h = talk(monkeypatch, tmp_path, after)
    assert h.cal.sent == [(TITLE, (SAM,))] and not aloud(h)


def test_a_voice_that_never_falls_quiet_does_not_keep_the_question_from_being_read(monkeypatch, tmp_path):
    async def after(h, live):
        await asyncio.sleep(0.1)
        assert not aloud(h)
        h.clock.advance(5.5)
        await live.until(lambda: aloud(h), 8.0)
        h.ev.click(False)
        await live.until(lambda: ended(h), 8.0)

    assert untouched(talk(monkeypatch, tmp_path, after).cal)
