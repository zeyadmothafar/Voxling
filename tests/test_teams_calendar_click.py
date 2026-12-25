"""The click that is NOT sent any more, as it was after the second independent review (of a2f92d6).

Since the third review (25 Dec 2026) Voxling sends no click into a window at all (``calendar_check.SENT_CLICKS`` is
False; ``tests/test_teams_calendar_no_click.py`` pins that). The code of the click is kept, unreached, and every test
here runs it as if it were let on again (the ``clicks_on`` fixture), so that what it would do stays known. The parts of
this file that are about more than the click (what holds a look, the Calendar's own link, the place of a control) hold
for presses too.

It found the click of a2f92d6 landing on what lay over the control, in a real Chrome on a hidden desktop: a cover
outside the accessibility tree on a busy page got it 3 times of 3 (the browser answers "what is at this point?" from
its tree first, and with the page's own answer only later); a dialog that came up 20 to 60 ms before the click got one
on its Delete button. The look also pressed its buttons behind an open question whenever the question's two buttons
were not named Cancel and Delete, sent 6 clicks in one look, and clicked Teams' Calendar button before anything else.

What is here: (a) the Teams app's Calendar is opened by its own link first; (b) the click's own order (the pointer,
a wait, the page the same twice and as before, the page's own proof, button down, the proof again, button up);
(c) nothing is pressed or clicked while something modal is open, told by what it is; (d) at most four clicks in one
request; (e) a click only where the calendar's own control is.

Stand-ins only (``tests/click_page.py``, the Teams stand-in). The same order against a real browser:
``tests/test_teams_calendar_click_real.py``.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from voxling.core.types import Element
from voxling.skills import calendar_check as cc
from voxling.skills import events
from voxling.skills.base import SkillContext

from tests.click_page import CONTROL, COVER, Page, button, reader_on
from tests.test_teams_calendar import DAY, MADE, NOW, OTHER, TITLE, TODAY, WHEN, App, Desk, Window, fast, looks  # noqa: F401


@pytest.fixture(autouse=True)
def clicks_on(monkeypatch):
    """Every test of this file is about the click Voxling does NOT send (``calendar_check.SENT_CLICKS`` is False, by
    decision, since the third review). They run the code of the click as if it were let on again, so that what it
    would do stays known. That nothing is sent as things are is pinned in ``tests/test_teams_calendar_no_click.py``."""
    monkeypatch.setattr(cc, "SENT_CLICKS", True)


TEAMS_ID = "app-bar-ef56c0de-36fc-4ef8-b417-3d82ba9d073c"


@pytest.fixture(autouse=True)
def no_request(monkeypatch):
    monkeypatch.setattr(cc, "_REQUEST", {"key": None, "sent": 0, "at": 0.0, "open": 0, "asked": False})


# =========================================================================== (b) the order of a click


def test_a_click_is_the_pointer_first_then_a_wait_then_the_button_down_and_up(monkeypatch):
    page = Page()
    reader = reader_on(monkeypatch, page, POINT_S=0.06)
    assert reader.click(5, button()) is True and reader.last_why == "" and reader.last_to == "inner"
    assert page.got() == ["move", "down", "up"] and page.got("control") == ["move", "down", "up"]
    move, down, up = (t for _what, t, _top in page.sent)
    assert down - move >= 0.06  # the page had the pointer for that long before anything was believed of it
    assert page.faces == 3  # read before the pointer moved, and twice after


def test_the_button_goes_down_and_comes_up_with_the_pages_own_yes_and_not_after_it(monkeypatch):
    """Whatever passes between the page's last "yes" and the message is time in which something can come over the
    control: each of the two is posted by the very question that got the "yes"."""
    page = Page()
    order = []
    on_top, post = page.on_top, page.post

    def asked(item, x, y, then=None):
        got = on_top(item, x, y, then)
        order.append(("yes" if got else "no", bool(then)))
        return got

    def posted(target, what, at):
        order.append((what, None))
        return post(target, what, at)

    page.on_top = asked
    reader = reader_on(monkeypatch, page)
    monkeypatch.setattr(cc, "_post", posted)
    assert reader.click(5, button()) is True
    for what in ("down", "up"):
        at = order.index((what, None))
        assert order[at + 1] == ("yes", True), order[at - 2:at + 2]  # posted inside the question that was answered "yes"


def test_a_cover_the_tree_knows_nothing_of_gets_no_click_although_the_first_answer_is_the_button(monkeypatch):
    """The review's first case: a plain layer or a backdrop over the button. Asked what is at the point, the browser
    says "the button" at first (three times of three on a busy page)."""
    page = Page(cover=True)
    assert page.on_top(button(), 50, 125) is True  # what a2f92d6 believed
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is False and reader.last_why == "covered"
    assert page.got() == []  # not even the pointer: the page said so before anything was sent
    assert len({point for point in page.asked if 10 <= point[0] < 90 and 100 <= point[1] < 150}) == 5  # asked all over it


def test_a_button_that_opens_a_menu_is_clicked_beside_its_text_where_the_page_says_it_is_the_button(monkeypatch):
    """25 Dec 2026, a real Chrome: asked what is under the text of a button that opens a menu, the page answers with
    what the button is in. The proof at the middle never came, and the look could not get to the Day view."""
    page = Page(opens_menu=True)
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is True and page.got("control") == ["move", "down", "up"]
    assert len(set(page.points)) == 1 and not Page.on_text(*page.points[0])  # all three at one place, beside the text
    x, y = page.points[0]
    assert CONTROL[0] < x < CONTROL[0] + CONTROL[2] and CONTROL[1] < y < CONTROL[1] + CONTROL[3]  # inside the control


def test_a_cover_over_the_middle_alone_leaves_the_edge_that_is_free(monkeypatch):
    """A proof for a point is a proof for that point: the click goes where the control itself is on top."""
    page = Page(cover=True, cover_rect=(30, 90, 200, 80))  # over all but the control's left edge
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is True and page.got("control") == ["move", "down", "up"] and not page.got("cover")
    assert page.points[0][0] < 30


def test_a_layer_that_comes_with_the_pointer_and_that_the_tree_knows_nothing_of_gets_no_click(monkeypatch):
    """Nothing that can be read changes (no control, no dialog): only the page's own answer tells, after the wait."""
    page = Page()
    page.cover = lambda p: bool(p.sent)
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is False and reader.last_why == "covered" and page.got() == ["move"]


def test_a_busy_page_that_does_not_answer_in_time_gets_no_click(monkeypatch):
    page = Page(cover=True, busy=lambda t: True)
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is False and reader.last_why == "unproven" and page.got() == ["move"]
    page = Page(busy=lambda t: True)  # nothing over the button either: without the page's own word nothing is sent
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is False and reader.last_why == "unproven" and page.got() == ["move"]


def test_a_page_that_is_busy_for_a_while_is_waited_for_and_then_clicked(monkeypatch):
    page = Page(busy=lambda t: 0.02 < t < 0.12)
    reader = reader_on(monkeypatch, page, PROVE_S=0.6)
    assert reader.click(5, button()) is True and page.got("control") == ["move", "down", "up"]


def test_a_yes_that_is_not_the_pages_own_answer_is_never_enough(monkeypatch):
    """A reader that says "it is on top" every time, with no page behind it that answers later: nothing shows that the
    answer is more than a guess, so nothing is sent (the three asks of a2f92d6 were all believed)."""
    page = Page(guesses=False)
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is False and reader.last_why == "unproven" and page.got() == ["move"]


def test_a_dialog_that_the_tree_has_gets_no_click(monkeypatch):
    page = Page(cover=True, in_tree=True)
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is False and reader.last_why == "covered" and page.got() == []


def test_what_appears_after_the_pointer_moved_holds_the_click(monkeypatch):
    """A card or a menu that the pointer itself brings up, or a dialog that happens to come: a control that was not
    there before the pointer moved."""
    page = Page(in_tree=True)
    page.cover = lambda p: bool(p.sent)  # it comes with the pointer
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is False and reader.last_why == "changing" and page.got() == ["move"]
    asked = len(page.asked)
    assert reader.click(5, button()) is False and reader.last_why == "covered"  # and with it there: not even the pointer
    assert page.got() == ["move"] and len(page.asked) > asked


@pytest.mark.parametrize("what", ["a control", "a dialog around the control"])
def test_each_kind_of_thing_that_appears_holds_the_click_by_itself(monkeypatch, what):
    page = Page()
    face = page.face

    def later(hwnd, *, page_only=False):
        if page.sent and what == "a control":
            page.extra = [("menuitem", "Delete chat")]
        if page.sent and what != "a control":
            page.dialogs = [(0, 0, 300, 400)]  # the control is inside it: only its coming tells
        return face(hwnd, page_only=page_only)

    page.face = later
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is False and reader.last_why == "changing" and page.got() == ["move"]


def test_a_control_that_goes_away_does_not_hold_the_click(monkeypatch):
    """Only what comes can get a click that was not meant for it: a tooltip's button that leaves is nothing."""
    page = Page()
    page.extra = [("button", "Undo")]
    face = page.face

    def later(hwnd, *, page_only=False):
        if page.sent:
            page.extra = []
        return face(hwnd, page_only=page_only)

    page.face = later
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is True


def test_a_window_that_is_still_drawing_holds_the_click(monkeypatch):
    page = Page()
    face, n = page.face, []

    def drawing(hwnd, *, page_only=False):
        n.append(1)
        page.extra = [("button", f"row {len(n)}")] if len(n) == 3 else []  # the third reading has something the second had not
        return face(hwnd, page_only=page_only)

    page.face = drawing
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is False and reader.last_why == "changing" and page.got() == ["move"]


def test_a_window_that_can_not_be_read_holds_the_click(monkeypatch):
    page = Page(answers=False)
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is False and reader.last_why == "unread" and page.got() == []


def test_a_dialog_that_is_open_elsewhere_in_the_window_holds_the_click(monkeypatch):
    """The control is not in the dialog: whatever the page says about that point, a dialog is waiting for an answer."""
    page = Page()
    page.dialogs = [(400, 300, 300, 200)]
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is False and reader.last_why == "dialog" and page.got() == ["move"]
    page = Page()
    page.dialogs = [(0, 0, 300, 400)]  # the control is in it (the calendar's own list of views in a popup that says "dialog")
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is True


def test_what_comes_while_the_button_goes_down_gets_no_click(monkeypatch):
    """The review's second case: a dialog 20 to 60 ms before the click, its Delete button under the pointer. The
    button that went down is not let go there."""
    page = Page(in_tree=True)
    page.cover = lambda p: "down" in [what for what, _t, _top in p.sent] or p.posting == "down"
    page.posting = ""
    post = page.post

    def posting(target, what, at):
        page.posting = what
        try:
            return post(target, what, at)
        finally:
            page.posting = ""

    monkeypatch.setattr(page, "post", posting)
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is False and reader.last_why == "let go"
    assert page.got() == ["move", "down", "cancel"] and "up" not in page.got()
    assert page.got("cover") == ["down", "cancel"]  # a button that went down on it, and never came up there


def test_what_comes_in_the_last_instant_never_gets_both_the_down_and_the_up(monkeypatch):
    """Between the second proof and the button coming up there are a few milliseconds that nothing can close. What
    comes then gets the up alone: no control of it is clicked (the page sees a click on what both are in)."""
    page = Page(in_tree=True)
    page.posting = ""
    page.cover = lambda p: p.posting == "up" or "up" in [what for what, _t, _top in p.sent]
    post = page.post

    def posting(target, what, at):
        page.posting = what
        try:
            return post(target, what, at)
        finally:
            page.posting = ""

    monkeypatch.setattr(page, "post", posting)
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is True
    assert page.got("control") == ["move", "down"] and page.got("cover") == ["up"]


@pytest.mark.parametrize("role,name,aid,may", [
    ("button", "Calendar", "", True), ("button", "x", TEAMS_ID, True), ("button", "Go to next week January 4, 2027", "", True),
    ("button", "Go to previous week", "", True), ("button", "Day", "", True), ("menuitem", "Week", "", True),
    ("button", "Work week", "", True), ("combobox", "Month", "", True),
    ("button", "Delete", "", False), ("button", "Save", "", False), ("button", "Send", "", False),
    ("button", "Yes", "", False), ("button", "Join", "", False), ("link", "Calendar", "", False),
    ("button", "dummy event, 7:00 PM to 8:00 PM", "", False), ("button", "Next week planning", "", False),
    ("button", "Today", "", False), ("button", "اليوم", "", False), ("button", "Week 1 review", "", False)])
def test_the_click_itself_refuses_every_control_but_the_calendars_own(monkeypatch, role, name, aid, may):
    """The rule is in the click, not only in the look: ``calendar_change.Hands`` inherits ``click``."""
    page = Page()
    reader = reader_on(monkeypatch, page)
    monkeypatch.setattr(cc.events, "NOW", lambda: NOW)
    assert reader.click(5, button(1, role, name, aid=aid)) is may and bool(page.got()) is may
    assert reader.last_why == ("" if may else "other") and (may or not page.asked)  # nothing is even asked for another


def test_a_click_is_not_sent_for_a_control_that_moved_or_has_no_place(monkeypatch):
    page = Page(current=False)
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is False and reader.last_why == "moved" and not page.got()
    page = Page()
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button(rect=(0, 0, 0, 0))) is False and reader.last_why == "moved" and not page.got()
    monkeypatch.setattr(cc, "_click_target", lambda hwnd, x, y: None)  # no place of that window
    assert reader.click(5, button()) is False and reader.last_why == "not sent" and not page.got()


def test_a_control_that_moved_while_the_pointer_was_on_its_way_is_not_clicked(monkeypatch):
    page = Page()
    seen = []
    page.is_current = lambda item: not seen.append(1) and len(seen) < 2  # where it was at first, and not any more
    reader = reader_on(monkeypatch, page)
    assert reader.click(5, button()) is False and reader.last_why == "moved" and page.got() == ["move"]


# =========================================================================== (c) nothing behind what is open

TWO = [("Cancel", "Delete"), ("Cancel", "Delete event"), ("Don't cancel", "Cancel meeting"), ("Don't cancel", "Send cancellation"),
       ("Discard", "Continue editing"), ("Keep editing", "Discard changes"), ("Don't send", "Send"), ("Don't save", "Save"),
       ("Stay", "Leave"), ("Cancel", "Delete series"), ("Close", "Join now"), ("Discard", "Save"), ("No", "Yes"),
       ("Cancel", "OK"), ("Cancel", "Remove"), ("Go back", "Discard changes"), ("Not now", "Update"), ("Cancel", "Sign out")]


def question(*names):
    # over the app's own bar, which every page of the stand-in lists first: a question lies over the page
    return [("button", name, (10 + 130 * n, 125, 120, 30)) for n, name in enumerate(names)]


@pytest.mark.parametrize("names", TWO, ids=[" / ".join(n) for n in TWO])
def test_a_question_is_known_by_its_two_answers_whatever_they_are_called(names):
    """The ten shapes the review found unknown ("Cancel / Delete event", "Stay / Leave", ...), and the old ones."""
    def page(*items):
        return SimpleNamespace(items=[Element(n, r, name, rect=rect, screen_rect=rect) for n, (r, name, rect) in
                                      enumerate(items, 1)], offscreen=set())

    assert cc.question_open(page(*question(*names))) is True, names
    assert cc.question_open(page(*question(*reversed(names)))) is True, names


def test_one_button_a_card_or_two_events_are_no_question():
    def page(*items):
        return SimpleNamespace(items=[Element(n, r, name, rect=rect, screen_rect=rect) for n, (r, name, rect) in
                                      enumerate(items, 1)], offscreen=set())

    assert cc.question_open(page(*question("Close"))) is False
    assert cc.question_open(page(*question("Got it"))) is False
    assert cc.question_open(page(*question("Delete"))) is False  # an event's card: no question yet
    assert cc.question_open(page(*question("Join", "Edit"))) is False  # an event's card
    assert cc.question_open(page(*question("Today", "Week"))) is False  # the calendar's own bar
    assert cc.question_open(page(("button", "Cancel", (10, 10, 80, 30)), ("button", "Delete", (900, 800, 80, 30)))) is False
    assert cc.question_open(page(("text", "Stay", (400, 300, 80, 30)), ("text", "Leave", (500, 300, 80, 30)))) is False
    # two events of the calendar are never the two answers, whatever they are called
    assert cc.question_open(page(("button", "Stay, 7:00 PM to 8:00 PM", (400, 300, 120, 30)),
                                 ("button", "Leave, 7:00 PM to 8:00 PM", (530, 300, 120, 30)))) is False
    assert cc.question_open(page(("button", "Stay 7 PM", (400, 300, 120, 30)), ("button", "Leave 8 PM", (530, 300, 120, 30)))) is False
    assert cc.question_open(page(("button", "Stay", (400, 300, 120, 30)), ("button", "Leave now", (530, 300, 120, 30)))) is True


@pytest.mark.parametrize("names", TWO[:11], ids=[" / ".join(n) for n in TWO[:11]])
@pytest.mark.parametrize("where", ["another week", "the chat"])
def test_with_a_question_open_the_look_presses_and_clicks_nothing(names, where):
    """The review: with Delete / Cancel open the look pressed Calendar and "next week" by UI Automation, which goes to
    a control behind a question as if nothing were over it, and answered "found"."""
    window = Window([MADE], hwnd=5, kind="fields", showing=where != "the chat", extra=question(*names))
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "unknown" and "a question is open there" in got.why and "presses nothing behind it" in got.why, got
    assert window.pressed == [] and window.clicked == [] and got.facts["held"] == "question"


def test_a_look_that_needs_no_press_still_reads_with_a_question_open():
    window = Window([MADE], hwnd=5, kind="fields", at=DAY, extra=question("Stay", "Leave"))  # its week shows already
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "found" and window.pressed == [] and window.clicked == []


@pytest.mark.parametrize("what", ["a dialog the page names", "a dialog the app tells of", "a window the app owns",
                                  "a window of the app that came over it"])
def test_what_is_open_is_told_by_what_it_is_and_not_by_its_buttons(monkeypatch, what):
    """A dialog whose buttons say nothing ("Got it", a picture, a single Close): its kind holds the look."""
    extra = [("window", "Meeting options", (300, 200, 500, 300))] if what == "a dialog the page names" else []
    window = Window([MADE], hwnd=5, kind="fields", extra=extra)
    app = App(window)
    if what == "a dialog the app tells of":
        app.dialogs = lambda hwnd, page_only=False: [(300, 200, 500, 300)]
    if what == "a window the app owns":
        monkeypatch.setattr(cc, "APP_WINDOWS", lambda hwnd: frozenset({(77, True)}))
    seen = []
    if what == "a window of the app that came over it":  # not there when the look began
        monkeypatch.setattr(cc, "APP_WINDOWS", lambda hwnd: frozenset({(77, False)} if seen.append(1) or len(seen) > 1 else ()))
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    kind = "window" if "window" in what else "dialog"
    assert got.state == "unknown" and got.facts["held"] == kind and window.pressed == [] and window.clicked == [], got
    assert ("another window of the app is open over it" if kind == "window" else "a dialog is open in that window") in got.why


def test_a_bar_of_the_browsers_own_that_the_page_names_a_window_is_no_dialog_when_the_app_says_none_is_open():
    """25 Dec 2026, a real Brave: an info bar under its address bar is a "window" by its kind, and every click and
    press was held for it. Asked, the app tells a dialog of the page from a bar of the browser's own frame."""
    window = Window([MADE], hwnd=5, kind="fields", extra=[("window", "Infobar", (0, 0, 900, 70))])
    app = App(window)
    app.dialogs = lambda hwnd, page_only=False: []  # the app was asked: no dialog is open in the page
    assert cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY).state == "found"
    assert window.pressed  # the look went to the event's week
    window = Window([MADE], hwnd=6, kind="fields", extra=[("window", "Infobar", (0, 0, 900, 70))])
    app = App(window)
    app.dialogs = lambda hwnd, page_only=False: None  # it could not tell: the name counts
    assert cc.look(app, 6, TITLE, DAY, "19:00", today=TODAY).facts["held"] == "dialog" and window.pressed == []


def test_a_window_of_the_app_that_was_there_before_the_look_does_not_hold_it(monkeypatch):
    """A chat the user keeps in a window of its own, over a corner of Teams: it was there, and it is not a question."""
    monkeypatch.setattr(cc, "APP_WINDOWS", lambda hwnd: frozenset({(77, False)}))
    window = Window([MADE], hwnd=5, kind="fields")
    assert cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY).state == "found"


def test_a_dialog_that_is_just_closing_is_given_a_moment(monkeypatch):
    """The look after Delete starts while the app's own question goes away."""
    window = Window([MADE], hwnd=5, kind="fields")
    app = App(window)
    asked = []
    app.dialogs = lambda hwnd, page_only=False: [(300, 200, 500, 300)] if asked.append(1) or len(asked) < 3 else []
    assert cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY).state == "found" and len(asked) >= 3


def test_what_opens_after_a_click_ends_the_look_and_nothing_more_is_pressed():
    """After the button came up the page is read before anything else: a dialog that the click brought up (or that
    got it) is not pressed behind."""
    window = Window([MADE], hwnd=5, kind="fields", showing=False, dead_calendar=True, click_opens=True)
    app = App(window)
    click = app.click

    def opens(hwnd, item):
        window.extra = (("window", "Something else", (300, 200, 500, 300)),)
        return click(hwnd, item)

    app.click = opens
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "unknown" and "since Voxling clicked a button of the calendar" in got.why, got
    assert got.facts["held"] == "after a click, dialog" and window.clicked == ["Calendar"]
    assert window.pressed == ["Calendar"]  # its own action first, which did nothing; nothing after the click


def test_a_click_after_which_the_calendar_is_gone_ends_the_look():
    """The click went somewhere else than was meant, or the app did something else with it: another view than asked."""
    window = Window([MADE], hwnd=5, kind="fields", dead_moves=True)
    app = App(window)

    def elsewhere(hwnd, item):
        window.clicked.append(item.name)
        window.showing = False  # the chat, say
        return True

    app.click = elsewhere
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "unknown" and got.facts["held"] == "after a click, gone" and len(window.clicked) == 1, got
    assert "the calendar does not show any more since Voxling clicked a button of the calendar" in got.why
    assert window.pressed.count("Calendar") == 0  # nothing more: not even its way back


def test_a_view_the_look_changed_is_not_put_back_behind_a_question_and_the_answer_says_so():
    """The review's probe H: the look is in the Day view when a question of the app opens (the user's own Delete)."""
    third = (TITLE.replace("dummy", "other"), DAY, 19 * 60, 20 * 60)
    window = Window([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    app = App(window)
    scroll = app.scroll

    def asks(area, percent=None):
        if percent is not None and window.view == "day":
            window.extra = tuple(question("Cancel", "Delete event"))
        return scroll(area, percent)

    app.scroll = asks
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    pressed = list(window.pressed)
    assert window.view == "day" and "the calendar was left in its day view" in (got.aside + got.why), got
    assert pressed.count("Day") == 1 and "Week" not in pressed and window.clicked == []


# =========================================================================== (e) only where the calendar's own control is


def page_of(*items, scroll=(100, 100, 1000, 900)):
    made = [Element(n, r, name, rect=rect, screen_rect=rect, automation_id=aid) for n, (r, name, rect, aid) in enumerate(items, 1)]
    return SimpleNamespace(items=made, offscreen=set(), scrollers=[Element(900, "group", "", screen_rect=scroll)] if scroll else [])


def test_a_click_is_only_sent_where_the_calendars_own_control_is():
    chat = ("button", "Chat", (0, 60, 60, 50), "")  # the app's own bar: a column of such buttons at the edge
    rail = ("button", "Calendar", (0, 120, 60, 50), "")
    card = ("button", "Calendar", (500, 400, 120, 30), "")  # a second button of that name, in a card or a message
    nxt = ("button", "Go to next week January 4, 2027", (210, 5, 30, 30), "")
    week = ("button", "Week", (700, 5, 60, 30), "")
    low = ("button", "Go to next week January 4, 2027", (600, 500, 30, 30), "")  # in a small month, a card or a picker
    low_view = ("button", "Day", (600, 540, 60, 30), "")
    prv = ("button", "Go to previous week December 21, 2026", (170, 5, 30, 30), "")
    page = page_of(chat, rail, card, nxt, prv, week, low, low_view)
    _chat, rail_, card_, nxt_, _prv, week_, low_, low_view_ = page.items
    assert cc.click_place(page, rail_, TODAY) is True and cc.click_place(page, card_, TODAY) is False
    assert cc.click_place(page, nxt_, TODAY) is True and cc.click_place(page, week_, TODAY) is True
    assert cc.click_place(page, low_, TODAY) is False and cc.click_place(page, low_view_, TODAY) is False
    twice = page_of(rail, ("button", "Calendar", (0, 400, 60, 50), ""))
    assert cc.click_place(twice, twice.items[0], TODAY) is True
    assert cc.click_place(twice, twice.items[1], TODAY) is False  # a second one of that name, in the bar too: not that one
    assert cc.click_place(twice, twice.items[1], TODAY, first_only=False) is True  # ... for a click; its own action may be asked
    only_card = page_of(chat, card)
    assert cc.click_place(only_card, only_card.items[1], TODAY) is False  # the first of its name, and not in the app's bar
    stacked = page_of(chat, ("button", "Files", (500, 360, 120, 30), ""), card, ("text", "a line of the page", (900, 300, 180, 20), ""))
    assert cc.click_place(stacked, stacked.items[2], TODAY) is False  # one of a column of buttons, in the middle of the page
    alone = page_of(rail, ("text", "x", (300, 0, 10, 10), ""))
    assert cc.click_place(alone, alone.items[0], TODAY) is False  # at the edge, and no bar: a row of a list of chats
    top = page_of(("tab", "Posts", (420, 60, 70, 32), ""), ("tab", "Calendar", (500, 60, 90, 32), ""), chat)
    assert cc.click_place(top, top.items[1], TODAY) is False  # a tab of a channel, in a row near the top
    by_id = page_of(chat, rail, ("button", "x", (500, 400, 120, 30), TEAMS_ID))
    assert cc.click_place(by_id, by_id.items[2], TODAY) is False  # Teams' own id, and not in the app's bar: not pressed
    assert cc.click_place(by_id, by_id.items[1], TODAY) is False  # and no other where there is one with the id
    in_bar = page_of(chat, ("button", "x", (0, 120, 60, 50), TEAMS_ID))
    assert cc.click_place(in_bar, in_bar.items[1], TODAY) is True
    # next and previous: the one pair above the days. One without its other half, or two pairs: none of them.
    lone = page_of(chat, rail, nxt, week)
    assert cc.click_place(lone, lone.items[2], TODAY) is False
    card_pair = page_of(nxt, prv, ("button", "Next day", (600, 5, 80, 30), ""), ("button", "Previous day", (510, 5, 80, 30), ""), week)
    assert not any(cc.click_place(card_pair, i, TODAY) for i in card_pair.items[:4])
    month = page_of(nxt, prv, ("button", "Go to next month January 1, 2027", (240, 5, 30, 30), ""), week)
    assert cc.click_place(month, month.items[0], TODAY) is True and cc.click_place(month, month.items[2], TODAY) is False
    listed = page_of(week, ("menuitem", "Day", (700, 300, 120, 30), ""))
    assert cc.click_place(listed, listed.items[1], TODAY) is False
    assert cc.click_place(listed, listed.items[1], TODAY, listed=True) is True  # in the list the look itself opened
    nothing = page_of(nxt, prv, scroll=None)
    assert cc.click_place(nothing, nothing.items[0], TODAY) is False  # no calendar it could stand above


def test_a_second_button_named_calendar_is_pressed_its_own_way_and_never_clicked():
    """Where no id tells which button is the app's own, a second one of that name gets no click."""
    window = Window([MADE], hwnd=5, kind="fields", showing=False, dead_calendar=True,
                    extra=[("button", "Calendar", (500, 400, 120, 30))])
    app = App(window)
    places = []
    click = app.click
    app.click = lambda hwnd, item: places.append(tuple(item.screen_rect)) or click(hwnd, item)
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "unknown" and places == [(0, 120, 60, 50)], (got, places)  # the one in the app's bar, once
    assert got.facts["click_held"] == "place"


# =========================================================================== (d) four clicks in one request


def dead_window():
    """A calendar whose every button takes its own action and does nothing: each needs the click."""
    return Window([MADE], hwnd=5, kind="fields", showing=False, dead_calendar=True, click_opens=True, dead_moves=True)


def test_one_look_sends_four_clicks_at_most(monkeypatch):
    window = dead_window()
    monkeypatch.setattr(cc, "CLICKS_REQUEST", 2)
    got = cc.look(App(window), 5, TITLE, DAY + (DAY - TODAY) * 3, "19:00", today=TODAY)  # many weeks away
    assert len(window.clicked) == 2 and got.facts["click_held"] == "many" and got.state == "unknown", (got, window.clicked)
    assert "no more clicks were sent in this request" in got.why


def test_the_clicks_of_all_the_looks_of_one_request_count_together(monkeypatch):
    window = dead_window()
    app = App(window)
    with cc.request("make the dummy event"):
        assert cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY).state == "found"
        first = len(window.clicked)
        assert 2 <= first <= cc.CLICKS_REQUEST  # the Calendar button and next
        held = None
        for _ in range(3):  # more looks of the same request: what they send counts on
            window.showing, window.at = False, TODAY
            held = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
            if held.state != "found":
                break
        assert len(window.clicked) == cc.CLICKS_REQUEST and held.facts["click_held"] == "many", (held, window.clicked)
    window.showing, window.at = False, TODAY
    with cc.request("is the dummy event on my calendar?"):  # another request: its own four
        assert cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY).state == "found"
    assert len(window.clicked) == cc.CLICKS_REQUEST + first


def test_the_doing_of_what_was_found_and_asked_about_counts_on_and_the_same_words_again_do_not():
    words = "delete the dummy event"
    with cc.request(words):  # the event is found, and the user is asked
        cc._REQUEST["sent"] += 3
    with cc.request(words, goes_on=True):  # the user said yes: the same request
        assert cc._REQUEST["sent"] == 3
        cc._REQUEST["sent"] += 1
    with cc.request(words, goes_on=True):  # the same words once more, with no finding before it: a new request
        assert cc._REQUEST["sent"] == 0
    with cc.request(words):
        cc._REQUEST["sent"] += 2
    with cc.request("something else", goes_on=True):
        assert cc._REQUEST["sent"] == 0
    with cc.request(words):
        cc._REQUEST["sent"] += 2
        with cc.request("is it there?"):  # a check that the doing itself makes: still that request
            assert cc._REQUEST["sent"] == 2 and cc._REQUEST["open"] == 2
        assert cc._REQUEST["open"] == 1
    with cc.request(""):  # words that are not known: a request of its own each time
        cc._REQUEST["sent"] += 4
    with cc.request("", goes_on=True):
        assert cc._REQUEST["sent"] == 0
    assert cc._REQUEST["open"] == 0 and isinstance(cc._REQUEST["key"], (int, type(None)))  # a hash, never the words


def test_the_skills_are_one_request_each(monkeypatch):
    """office.calendar_event (its finding and its doing) and office.calendar_check start a request."""
    seen = []

    async def event(args, ctx):
        seen.append(("event", cc._REQUEST["open"], cc._REQUEST["asked"]))
        return "made"

    async def prepare(args, ctx):
        seen.append(("prepare", cc._REQUEST["open"], cc._REQUEST["asked"]))
        return args

    async def check(args, ctx):
        seen.append(("check", cc._REQUEST["open"], cc._REQUEST["asked"]))
        return "checked"

    monkeypatch.setattr(events, "_event", event)
    monkeypatch.setattr(events, "_prepare", prepare)
    monkeypatch.setattr(cc, "_check", check)
    ctx = SkillContext(settings=None, request="put a dummy event in my teams calendar")
    assert asyncio.run(events._one_prepare({}, ctx)) == {} and asyncio.run(events._one_event({}, ctx)) == "made"
    assert asyncio.run(cc._one_check({}, ctx)) == "checked"
    assert seen == [("prepare", 1, True), ("event", 1, False), ("check", 1, True)] and cc._REQUEST["open"] == 0
    from voxling.skills.base import REGISTRY, load_all

    load_all()
    assert REGISTRY[events.NAME].do is events._one_event and REGISTRY[events.NAME].prepare_fn is events._one_prepare
    assert REGISTRY[cc.NAME].do is cc._one_check


# =========================================================================== (a) the Calendar without a press or a click


def teams_app(monkeypatch, window, sent=None):
    monkeypatch.setattr(cc, "APP_OF", lambda hwnd: "ms-teams.exe")
    monkeypatch.setattr(events, "TEAMS_APPS", lambda: events.TeamsApps(new_progid="AppX" + "a" * 32))
    app = App(window)

    def hand(uri, progid):
        if sent is not None:
            sent.append((uri, progid))
        return app.open_link(uri, progid)

    monkeypatch.setattr(events, "OPEN_IN_TEAMS", hand)
    return app


def test_the_teams_app_opens_its_calendar_by_its_own_link_with_nothing_pressed_or_clicked(monkeypatch):
    """Every look that started outside the calendar began with a click sent to the window. The new Teams is handed
    the Calendar's own link instead, as it is handed the link of a new event's form."""
    window = Window([MADE], hwnd=5, kind="fields", showing=False, dead_calendar=True, takes_calendar_link=True)
    sent = []
    got = cc.look(teams_app(monkeypatch, window, sent), 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "found" and got.facts["calendar_way"] == "link" and got.facts["calendar_link"] == "view", got
    assert sent == [(cc.CALENDAR_LINK, "AppX" + "a" * 32)] and "Calendar" not in window.pressed and window.clicked == []
    assert cc.CALENDAR_LINK.startswith("msteams:/l/entity/") and cc._CALENDAR_ID in cc.CALENDAR_LINK


def test_a_teams_that_does_nothing_for_the_link_is_handed_it_once_and_then_pressed_and_clicked(monkeypatch):
    """Whether the real Teams takes the link is only known from a reading that shows a calendar."""
    window = Window([MADE], hwnd=5, kind="fields", showing=False, dead_calendar=True, click_opens=True)
    sent = []
    app = teams_app(monkeypatch, window, sent)
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "found" and got.facts["calendar_link"] == "same" and got.facts["calendar_way"] == "click", got
    assert got.facts["calendar_ways"] == "press:same+click:view"  # its own action before the click
    assert len(sent) == 1 and window.pressed.count("Calendar") == 1 and window.clicked == ["Calendar"]
    window.showing = False
    assert cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY).state == "found" and len(sent) == 1  # not handed it again


def test_the_link_is_for_the_teams_app_alone_and_never_while_something_is_open(monkeypatch):
    """In a browser it would load Teams anew in the user's tab: a meeting in it ends, a form in it is lost."""
    def window():
        return Window([MADE], hwnd=5, kind="fields", showing=False, takes_calendar_link=True)

    sent = []
    one = window()
    assert cc.look(teams_app(monkeypatch, one, sent), 5, TITLE, DAY, "19:00", today=TODAY, page_only=True).state == "found"
    assert sent == [] and one.pressed.count("Calendar") == 1  # a browser tab
    two = window()
    app = teams_app(monkeypatch, two, sent)
    monkeypatch.setattr(cc, "APP_OF", lambda hwnd: "olk.exe")
    assert cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY).state == "found" and sent == []  # the new Outlook
    three = Window([MADE], hwnd=5, kind="fields", showing=False, takes_calendar_link=True, extra=question("Stay", "Leave"))
    app = teams_app(monkeypatch, three, sent)
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "unknown" and sent == [] and three.pressed == []  # a question is open
    four = window()
    app = teams_app(monkeypatch, four, sent)
    monkeypatch.setattr(events, "TEAMS_APPS", lambda: events.TeamsApps())  # no new Teams that takes links here
    assert cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY).state == "found" and sent == []
    five = window()
    app = teams_app(monkeypatch, five, sent)
    monkeypatch.setattr(cc, "CALENDAR_LINK", "")  # turned off
    assert cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY).state == "found" and sent == []


def test_the_click_is_the_last_way_and_comes_first_only_once_it_was_seen_to_work(monkeypatch):
    """Teams' own button, known by its id, was clicked before anything else."""
    window = Window([MADE], hwnd=5, kind="fields", showing=False, dead_calendar=True, click_opens=True)
    for item_id in (TEAMS_ID,):
        page = window.page

        def with_id(hwnd=0, page_only=False, page=page):
            out = page(hwnd, page_only)
            for i in out.items:
                if i.name == "Calendar":
                    i.automation_id = item_id
            return out

        window.page = with_id
    app = App(window)
    order = []
    press, click = app.press, app.click
    app.press = lambda item: order.append("press") or press(item)
    app.click = lambda hwnd, item: order.append("click") or click(hwnd, item)
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "found" and got.facts["calendar_by"] == "id" and order[:2] == ["press", "click"], (got, order)
    window.showing = False
    del order[:]
    assert cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY).state == "found" and order[0] == "click"
