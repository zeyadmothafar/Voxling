"""What the fourth check against the real Teams showed about a deletion (24 Dec 2026). Stand-ins only.

It took 10.8 s, and its trail says where they went: the event was pressed three times for its card (the card, read
the moment it showed, was not known again a second later; the second press closed it, 2.5 s went by, and the third
opened it again); the card's More menu had no Delete, and was waited for to its end all the same (1.25 s); and when
Teams' own question had been answered, the text inside its Delete button was pressed as one more answer, for which the
app gave an error, so the deletion counted as one that may not have worked.
"""
from __future__ import annotations

import logging
import re
import time
from types import SimpleNamespace

import pytest

from voxling.core.types import Element
from voxling.skills import calendar_change as ch

from tests.test_calendar_change import DELETE, Desk, EventWindow, fast  # noqa: F401  (fast: the waits)
from tests.test_calendar_check import LATE, TITLE, TODAY, quick  # noqa: F401  (quick: the look's waits, and the clock)


class Question(EventWindow):
    """Teams' own question as a page lists it: the text inside its Delete button is a thing of its own, and the
    question is still drawn for two readings after it was answered."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.closing = 0

    def page(self, hwnd=0, page_only=False):
        was = self.asking
        if not was and self.closing:
            self.closing -= 1
            self.asking = True
        try:
            out = super().page(hwnd, page_only)
            if self.asking:
                button = next(i for i in out.items if i.role == "button" and i.name == self.w(0) and i.screen_rect[1] == 480)
                out.items.append(Element(1900, "text", button.name, rect=button.screen_rect, screen_rect=button.screen_rect,
                                         ref="the text in the button"))
        finally:
            self.asking = was
        return out

    def press(self, item):
        if item.ref == "the text in the button":
            self.pressed.append("the text in the button")
            return None  # the app gives an error for it: the question is closing
        if not self.asking and self.closing:
            return None
        was = self.asking
        got = super().press(item)
        if was and not self.asking:
            self.closing = 2
        return got


def test_the_text_inside_the_answer_that_was_pressed_is_not_pressed_as_one_more_answer(monkeypatch, caplog):
    cal = Question([LATE])
    cal.lose_focus = lambda: None
    desk = Desk(cal, monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert out["verified"] is True and cal.deleted == [LATE], out
    assert cal.pressed == ["event dummy event", "Delete", "Delete"], cal.pressed
    assert not any("gave an error" in r.getMessage() for r in caplog.records)


class Loading(EventWindow):
    """A card that is drawn in parts: at the first reading after the press it has its name, its time and Edit; from
    the next one on also Delete and More, with its buttons further down. ``drift``: from the third reading on all of
    it sits so many pixels to the right (a page that moves its things a little when an event is selected)."""

    def __init__(self, *a, drift=0, **k):
        super().__init__(*a, **k)
        self.drift, self.card_reads = drift, 0

    def page(self, hwnd=0, page_only=False):
        out = super().page(hwnd, page_only)
        if self.card is None or self.asking or self.editing is not None:
            return out
        self.card_reads += 1
        card = [i for i in out.items if i.n >= 1000]
        if self.card_reads == 1:
            out.items = [i for i in out.items if i not in card or i.name not in (self.w(0), self.w(1))]
            return out
        for i in card:
            x, y, w, h = i.screen_rect
            i.screen_rect = i.rect = (x + (self.drift if self.card_reads > 2 else 0), y + (20 if i.role == "button" else 0), w, h)
        return out

    def press(self, item):
        was = self.card
        got = super().press(item)
        if self.card is not was:
            self.card_reads = 0
        return got


@pytest.mark.parametrize("drift", [0, 5])
def test_a_card_that_went_on_loading_or_sits_a_little_off_is_known_again(monkeypatch, drift, caplog):
    cal = Loading([LATE], drift=drift)
    cal.lose_focus = lambda: None  # the card stays open while the user is asked, as it did in the check
    desk = Desk(cal, monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert out["verified"] is True and cal.deleted == [LATE], out
    assert cal.pressed == ["event dummy event", "Delete", "Delete"], cal.pressed  # once, and the card's own Delete
    assert not any("is not open as it was read" in r.getMessage() for r in caplog.records)


def test_a_card_that_closed_is_opened_again_and_the_log_says_how_much_of_it_was_there(monkeypatch, caplog):
    cal = EventWindow([LATE])
    desk = Desk(cal, monkeypatch)  # the user's yes closes the card, as a question of Voxling's can
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert out["verified"] is True and cal.pressed.count("event dummy event") >= 2
    said = [r.getMessage() for r in caplog.records if "is not open as it was read" in r.getMessage()]
    assert len(said) == 1 and re.search(r"\(0 of \d+ of it\)", said[0]) and TITLE not in said[0], said


def test_the_card_is_the_one_that_was_read_only_with_its_controls_and_most_of_the_rest():
    window = ch._Window(SimpleNamespace(), 5, {"title": TITLE, "day": TODAY.isoformat(), "at": "22:00"})
    entry = Element(1, "button", f"{TITLE}, 10:00 PM to 10:30 PM", screen_rect=(100, 500, 300, 50))
    card = [Element(10 + n, role, name, screen_rect=(300 + 90 * n, 420, 80, 30))
            for n, (role, name) in enumerate([("text", TITLE), ("text", "a"), ("text", "b"), ("text", "c"), ("text", "d"),
                                              ("button", "Edit"), ("button", "Delete")])]
    window.plan["card"] = [[i.role, i.name, i.screen_rect[0] - 100, i.screen_rect[1] - 500] for i in card]
    assert window._still_open([entry, *card], entry) == card and window.card_seen == (7, 7)
    nudged = [Element(i.n, i.role, i.name, screen_rect=(i.screen_rect[0] + 9, i.screen_rect[1] - 7, 80, 30)) for i in card]
    assert len(window._still_open([entry, *nudged], entry)) == 7  # a few pixels off is the same card
    far = [Element(i.n, i.role, i.name, screen_rect=(i.screen_rect[0] + 40, i.screen_rect[1], 80, 30)) for i in card]
    assert window._still_open([entry, *far], entry) == []
    assert window._still_open([entry, *card[:-1]], entry) == []  # its Delete is gone: not the card Voxling read
    assert len(window._still_open([entry, card[0], *card[2:]], entry)) == 6  # one text of seven is not there: still it
    assert window._still_open([entry, card[0], *card[3:]], entry) == [] and window.card_seen == (5, 7)  # two are not
    window.plan["card"] = None
    assert window._still_open([entry, *card], entry) == [] and window.card_seen == (0, 0)


class Timed(EventWindow):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.times: dict[str, float] = {}

    def press(self, item):
        self.times.setdefault(item.name, time.monotonic())
        return super().press(item)


def test_a_more_menu_without_delete_is_not_waited_for_to_its_end(monkeypatch, caplog):
    monkeypatch.setattr(ch, "OPEN_S", 1.6)
    monkeypatch.setattr(ch, "ACT_S", 6.0)
    cal = Timed([LATE], where="page")
    cal.lose_focus = lambda: None
    desk = Desk(cal, monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say(DELETE, when="today at 10 pm", action="delete")
    assert out["verified"] is True and cal.deleted == [LATE], out
    assert cal.times["Edit"] - cal.times["More options"] < 0.4, cal.times  # it was 0.8 s: half of OPEN_S
    said = [r.getMessage() for r in caplog.records]
    assert any(m.endswith("the event's More menu has 2 item(s) and no Delete") for m in said), said
    assert any(m.endswith("Delete is looked for on the event's own page, opened from its card") for m in said)


def test_a_menu_that_gets_its_delete_a_moment_later_is_still_waited_for(monkeypatch):
    class Late(EventWindow):
        menu_reads = 0

        def page(self, hwnd=0, page_only=False):
            out = super().page(hwnd, page_only)
            if self.menu and not self.asking:
                self.menu_reads += 1
                if self.menu_reads == 1:  # its first item, and nothing else yet
                    out.items = [i for i in out.items if not (i.role == "menuitem" and i.name in (self.w(0), "Print"))]
                elif self.menu_reads == 2:  # one more: it is still being drawn
                    out.items = [i for i in out.items if not (i.role == "menuitem" and i.name == self.w(0))]
            return out

    cal = Late([LATE], where="menu")
    cal.lose_focus = lambda: None
    out = Desk(cal, monkeypatch).say(DELETE, when="today at 10 pm", action="delete")
    assert out["verified"] is True and cal.pressed == ["event dummy event", "More options", "Delete", "Delete"], cal.pressed


# =========================================================================== three presses on Delete (25 Dec 2026)
#
# Every real run of 24 and 25 Dec: "delete ok, delete ok, delete raised". The first is the Delete of the event's own
# page. The second and the third were both made as answers to Teams' own question, a quarter of a second apart, on two
# controls that differ in kind or in name. Which was which the result can not say (kinds only), so both readings are
# stood in for here: the page's own Delete is a menu item of its toolbar, the question's a button.


class Toolbar(EventWindow):
    """The event's own page has its Delete in a toolbar, as a menu item, and the page moves a little under the
    question. ``moves``: "open" - the toolbar sits 16 px lower while the question is open, so its Delete is listed
    before the question's own and reads as new; "close" - it does so while the question closes (two readings in
    which the question is still drawn)."""

    def __init__(self, *a, moves="open", deaf=False, apart=False, **k):
        super().__init__(*a, where="page", **k)
        self.moves, self.closing, self.gone_late = moves, 0, None
        self.deaf = deaf  # the question's Delete takes the press and nothing comes of it
        self.apart = apart  # the question's Cancel is not beside its Delete: at the question's top corner

    def page(self, hwnd=0, page_only=False):
        asked = self.asking
        closing = not asked and self.closing > 0
        if closing:
            self.closing -= 1
            self.asking, self.editing = True, self.gone_late  # still drawn, with the event's page behind it
        try:
            out = super().page(hwnd, page_only)
        finally:
            if closing:
                self.asking, self.editing = False, None
        for i in out.items:
            if i.role == "button" and i.name == self.w(0) and i.screen_rect[1] == 60:  # the page's own Delete
                i.role, i.ref = "menuitem", "the page's Delete"
                if (self.moves == "open" and asked) or (self.moves == "close" and closing):
                    i.rect = i.screen_rect = (700, 76, 60, 30)
            elif self.apart and i.role == "button" and i.name == self.w(6) and i.screen_rect[1] == 480:
                i.rect = i.screen_rect = (900, 300, 80, 30)
        return out

    def press(self, item):
        if item.ref == "the page's Delete" and (self.asking or self.closing):
            self.pressed.append("the page's Delete, behind the question")
            return None if self.closing else True  # nothing comes of it; while the page closes the app gives an error
        if self.closing:
            self.pressed.append(f"{item.name}, while the question closes")
            return None
        if self.deaf and self.asking and item.name == self.w(0):
            self.pressed.append(item.name)
            return True
        was, page = self.asking, self.editing
        got = super().press(item)
        if was and not self.asking:
            self.closing, self.gone_late = 2, page
        return got


@pytest.mark.parametrize("moves", ["open", "close"])
def test_the_apps_question_gets_one_answer_the_one_beside_its_cancel(monkeypatch, caplog, moves):
    cal = Toolbar([LATE], moves=moves)
    cal.lose_focus = lambda: None
    desk = Desk(cal, monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say(DELETE, when="today at 10 pm", action="delete")
    said = [r.getMessage() for r in caplog.records]
    assert out["verified"] is True and cal.deleted == [LATE], (out, cal.pressed)
    # the event, its card's More and Edit, the page's Delete, and the question's Delete: nothing after it
    assert cal.pressed[-2:] == ["Delete", "Delete"] and len([p for p in cal.pressed if "Delete" in p]) == 2, cal.pressed
    assert not any("gave an error" in m for m in said), said


def test_once_the_questions_own_answer_was_given_nothing_else_of_that_name_is_pressed(monkeypatch, caplog):
    """The question's Delete takes the press and the question stays. The Delete of the event's own page, behind it and
    new on the page, is not its answer: the calendar says that the event is still there."""
    monkeypatch.setattr(ch, "DOUBT_S", 0.02)
    cal = Toolbar([LATE], moves="open", deaf=True)
    cal.lose_focus = lambda: None
    out = Desk(cal, monkeypatch).say(DELETE, when="today at 10 pm", action="delete")
    assert cal.deleted == [] and out.get("verified") is not True, out
    assert [p for p in cal.pressed if "Delete" in p] == ["Delete", "Delete"], cal.pressed


def test_after_an_answer_a_second_thing_of_that_kind_is_not_pressed_while_the_question_may_be_closing(monkeypatch, caplog):
    """A question whose Cancel is not beside its Delete (the place rule can not tell its answer): what is new on the
    page while it closes is still not pressed as one more answer."""
    cal = Toolbar([LATE], moves="close", apart=True)
    cal.lose_focus = lambda: None
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = Desk(cal, monkeypatch).say(DELETE, when="today at 10 pm", action="delete")
    said = [r.getMessage() for r in caplog.records]
    assert out["verified"] is True and cal.deleted == [LATE], (out, cal.pressed)
    assert [p for p in cal.pressed if "Delete" in p] == ["Delete", "Delete"], cal.pressed
    assert any("not beside its keep button" in m for m in said) and not any("gave an error" in m for m in said), said


def test_what_stands_beside_a_questions_keep_button():
    def at(*rect, role="button"):
        return Element(1, role, "Delete", rect=rect, screen_rect=rect)

    keep = at(560, 480, 80, 30)
    assert ch._beside(keep, at(400, 480, 80, 30)) == 80 and ch._beside(keep, at(660, 478, 120, 34)) == 20  # its row
    assert ch._beside(keep, at(560, 520, 80, 30)) == 10 and ch._beside(keep, at(540, 430, 120, 40)) == 10  # stacked
    assert ch._beside(keep, at(700, 60, 60, 30)) is None  # a toolbar's, at the top of the page
    assert ch._beside(keep, at(1300, 480, 80, 30)) is None  # in its row, and far away
    assert ch._beside(keep, at(560, 640, 80, 30)) is None and ch._beside(keep, at(400, 480, 0, 0)) is None


def test_the_log_says_where_a_deletions_time_went_in_counts_and_seconds(monkeypatch, caplog):
    cal = Toolbar([LATE], moves="open")
    cal.lose_focus = lambda: None
    with caplog.at_level(logging.INFO, logger="voxling"):
        Desk(cal, monkeypatch).say(DELETE, when="today at 10 pm", action="delete")
    said = " | ".join(r.getMessage() for r in caplog.records if "delete:" in r.getMessage())
    for part in ("the event's card was read", "after More, 2 new thing(s) (menuitem 2), the same in the readings",
                 "the event's own page showed its Delete (a menuitem) after", "its fields were read in",
                 "Delete (a menuitem) was pressed", "answer 1 to the app's own question",
                 "a button of 1 word(s), beside its keep button; 2 thing(s) there could be the answer"):
        assert part in said, (part, said)
    assert "answer 2" not in said and TITLE not in said


def test_a_more_menu_whose_items_are_no_menu_items_is_not_waited_for_to_its_end_either(monkeypatch, caplog):
    """The real Teams' More, 25 Dec 2026: nothing of it said Delete, and the wait still went on to its end (1.25 s)."""
    class Buttons(Timed):
        def page(self, hwnd=0, page_only=False):
            out = super().page(hwnd, page_only)
            for i in out.items:
                if i.role == "menuitem":
                    i.role = "button"
            return out

    monkeypatch.setattr(ch, "OPEN_S", 1.6)
    monkeypatch.setattr(ch, "ACT_S", 6.0)
    cal = Buttons([LATE], where="page")
    cal.lose_focus = lambda: None
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = Desk(cal, monkeypatch).say(DELETE, when="today at 10 pm", action="delete")
    assert out["verified"] is True and cal.deleted == [LATE], out
    assert cal.times["Edit"] - cal.times["More options"] < 0.4, cal.times  # half of OPEN_S would be 0.8 s
    assert any("after More, 2 new thing(s) (button 2), the same in the readings" in r.getMessage() for r in caplog.records)


def test_a_menu_of_other_things_has_to_read_the_same_once_more_before_it_is_given_up(monkeypatch):
    """What is new after More and is no menu item may be the card that goes on drawing: two readings alike are not
    yet a menu without Delete. Here its Delete comes with the third."""
    class Slow(EventWindow):
        menu_reads = 0

        def page(self, hwnd=0, page_only=False):
            out = super().page(hwnd, page_only)
            if self.menu and not self.asking:
                self.menu_reads += 1
                if self.menu_reads <= 2:
                    out.items = [i for i in out.items if not (i.role == "menuitem" and i.name == self.w(0))]
            for i in out.items:
                if i.role == "menuitem":
                    i.role = "button"
            return out

    cal = Slow([LATE], where="menu")
    cal.lose_focus = lambda: None
    out = Desk(cal, monkeypatch).say(DELETE, when="today at 10 pm", action="delete")
    assert out["verified"] is True and cal.deleted == [LATE], (out, cal.pressed)
    assert "Edit" not in cal.pressed and cal.pressed.count("Delete") >= 1, cal.pressed
