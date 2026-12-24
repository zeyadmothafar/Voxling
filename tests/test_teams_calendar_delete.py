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
