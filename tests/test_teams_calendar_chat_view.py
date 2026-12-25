"""A chat or a channel is no question (the real Teams app, 25 Dec 2026, result version 15).

Teams was on the view the user had left it on: 382 things, 81 buttons, 76 rows, a slider, a compose field. Every look
was held as "question" within 0.3 s and nothing was tried, so the Calendar view was never opened and no event could
be made. A question was told by the names of two buttons near each other, wherever they were: a poll's "Yes" and
"No", a meeting's "Join" beside "Close", "Send" beside "Discard" are that.

Now a question holds a look only when it lies OVER the page: it covers something the page listed before it, and it
is not inside a row, a list or a tree of the page (asked of the app where it tells). What a dialog says it is is
asked first, as before. Which of the page's things held the real look is not known: the check's probe says it from
now on (``app_holds``), in kinds and counts.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.test_teams_calendar import DAY, MADE, TITLE, TODAY, fast  # noqa: F401
from tests.test_teams_calendar_ways import Bar, able, look
from voxling.core.types import Element
from voxling.skills import calendar_check as cc

ROW = (("group", ""), ("row", ""), ("list", ""), ("group", ""), ("document", ""))  # the parents of what is in a message
PAGE = (("group", ""), ("group", ""), ("document", ""))


def chat(*over, off=()):
    """A chat view, in the order a page lists it: the app's bar, the list of chats (a tree), the messages (rows) with a
    poll, a card of an invitation and a call, the meeting's bar, the compose box with its buttons; then ``over``."""
    items = [("button", "Chat", (0, 60, 60, 50)), ("button", "Calendar", (0, 120, 60, 50)), ("tree", "", (70, 60, 250, 700))]
    items += [("row", f"Chat {n}", (70, 60 + 50 * n, 250, 48)) for n in range(8)]
    items += [("text", "Meeting started", (340, 62, 300, 20)), ("button", "Join", (900, 60, 80, 30)), ("button", "Close", (990, 60, 30, 30))]
    for n in range(6):
        items += [("row", "", (330, 110 + 80 * n, 760, 76)), ("text", f"A message {n}", (340, 114 + 80 * n, 500, 20))]
    items += [("text", "Lunch on Friday?", (340, 138, 300, 20)), ("button", "Yes", (340, 160, 60, 24)), ("button", "No", (410, 160, 60, 24)),
              ("text", "Team sync, tomorrow 10:00", (340, 218, 300, 20)), ("button", "Accept", (340, 240, 80, 24)),
              ("button", "Decline", (430, 240, 80, 24)), ("button", "Delete", (1040, 300, 40, 24)), ("button", "Keep", (990, 300, 40, 24)),
              ("text", "Missed call", (340, 378, 300, 20)), ("button", "Call back", (340, 400, 90, 24)), ("button", "Dismiss", (440, 400, 80, 24)),
              ("slider", "Volume", (340, 460, 200, 20)),
              ("field", "Type a message", (330, 640, 760, 80)), ("toolbar", "", (330, 722, 760, 36)),
              ("button", "Send", (1040, 726, 40, 28)), ("button", "Cancel", (990, 726, 44, 28)), ("combobox", "Search", (400, 5, 400, 30))]
    items += list(over)
    made = [Element(n, role, name, rect=rect, screen_rect=rect, ref=("chat", n)) for n, (role, name, rect) in enumerate(items, 1)]
    return SimpleNamespace(items=made, offscreen={i.n for i in made if i.name in off}, error="", scrollers=[])


def inside(rows=True):
    """What the app says a control is inside of: a message's things in a row of a list, the rest in the page."""
    def tell(item, limit=12):
        x, y, _w, _h = item.screen_rect
        in_message = 330 <= x < 1090 and 110 <= y < 590 and item.ref[1] <= BASE  # not what lies over the page
        return list(ROW if rows and in_message else PAGE)
    return tell


BASE = len(chat().items)
QUESTION = (("text", "Leave this meeting?", (500, 300, 300, 24)), ("button", "Stay", (500, 340, 120, 32)), ("button", "Leave", (630, 340, 120, 32)))


def test_the_names_alone_take_a_chat_for_a_question():
    """What held the real look: by the names of two buttons near each other, a chat is full of questions."""
    assert cc.question_open(chat()) is True


@pytest.mark.parametrize("tell", [inside(), inside(rows=False), None], ids=["rows told", "all in the page", "nothing told"])
def test_a_chat_view_is_no_question_no_form_and_no_box(tell):
    page = chat()
    found = cc.question_found(page, tell)
    assert found["pairs"] >= 4 and not found["held"], found
    assert cc.form_open(page) is False and not cc.box_found(page, TODAY).get("held"), cc.box_found(page, TODAY)


@pytest.mark.parametrize("tell", [inside(), None], ids=["told", "nothing told"])
def test_a_question_over_the_chat_holds(tell):
    found = cc.question_found(chat(*QUESTION), tell)
    assert found["held"] and found["covers"] >= 1 and found["texts"] == 1 and (found["w"], found["h"]) == (300, 72), found
    again = cc.question_found(chat(*reversed(QUESTION[1:])), tell)  # its buttons the other way round, and no text
    assert again["held"], again


def test_two_buttons_the_app_says_are_in_a_row_of_the_page_hold_nothing_even_where_they_lie_over_something():
    """A card that a message draws over its own text is the page's own."""
    card = (("button", "Join", (400, 190, 80, 30)), ("button", "Dismiss", (490, 190, 80, 30)))
    page = chat(*card)

    def tell(item, limit=12):
        return list(ROW if item.name in ("Join", "Dismiss") and item.screen_rect[1] == 190 else PAGE)

    found = cc.question_found(page, tell)
    assert not found["held"] and found["in_rows"] >= 1 and found["in_rows"] == found["over"], found
    assert cc.question_found(page, None)["held"]  # with nothing told of where it is, what lies over the page holds


def test_a_question_that_covers_nothing_of_the_page_holds_nothing():
    aside = (("text", "Leave this meeting?", (1200, 300, 300, 24)), ("button", "Stay", (1200, 340, 120, 32)),
             ("button", "Leave", (1330, 340, 120, 32)))
    assert not cc.question_found(chat(*aside), None)["held"]


def test_what_is_out_of_view_is_no_part_of_a_question():
    assert not cc.question_found(chat(*QUESTION, off=("Stay",)), None)["held"]


def test_a_compose_field_with_send_is_no_event_form_and_a_title_field_with_its_start_is():
    page = chat()
    assert cc.form_open(page) is False
    form = chat(("field", "Add title", (400, 200, 400, 30)), ("combobox", "Start time", (400, 240, 100, 30)),
                ("button", "Save", (900, 200, 60, 30)))
    assert cc.form_open(form) is True


def test_from_a_chat_view_the_calendar_is_opened_and_the_event_found(monkeypatch):
    """The look, on Teams left on a chat: it was held as "question" before anything was tried."""
    window = Bar([MADE], lists=("toggle",), takes="toggle")
    window.extra = tuple((i.role, i.name, i.screen_rect) for i in chat().items[2:])
    app = able(monkeypatch, window)
    app.parents = lambda item, limit=12: list(PAGE)
    got = look(app)
    assert got.state == "found" and got.facts["calendar_way"] == "toggle" and "held" not in got.facts, (got.why, got.facts)
    assert got.facts["question"].startswith("pairs ") and window.did == ["toggle"]


def test_what_the_page_draws_over_a_pair_later_does_not_make_the_pair_a_question():
    """The meeting's bar has "Join" beside "Close"; a badge listed after it lies on it. The pair covers nothing that
    was listed BEFORE it."""
    badge = (("text", "2 new", (890, 58, 120, 34)),)
    assert not cc.question_found(chat(*badge), None)["held"]


def test_the_app_is_asked_about_a_few_pairs_only_and_a_page_full_of_them_is_no_question():
    cards = tuple(item for n in range(5) for item in (
        ("button", "Join", (400, 150 + 80 * n, 80, 30)), ("button", "Dismiss", (490, 150 + 80 * n, 80, 30))))
    asked = []

    def tell(item, limit=12):
        asked.append(item.screen_rect[1])
        return list(PAGE if item.screen_rect[1] == 150 else ROW)  # the one listed first is not in a row

    found = cc.question_found(chat(*cards), tell)
    assert not found["held"] and found["asked"] == cc.QUESTION_ASKED and found["in_rows"] == cc.QUESTION_ASKED, found
    assert len(asked) == 2 * cc.QUESTION_ASKED and 150 not in asked
