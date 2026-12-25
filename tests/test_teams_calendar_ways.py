"""The Calendar view of Teams from another view, with no click: every way there is, and each believed only by a calendar.

25 Dec 2026, the real Teams app on its Calls view (``real-teams-13-away.json``): handed its Calendar's own link the
window changed and showed no calendar within the look's 2.5 s; its Calendar button took the press of UI Automation
("ok") and the window stayed as it was. The look ended after 4.7 s with "could not be opened without clicking".

What could be wrong, each with a stand-in here that fails that same way on the code of that day:

* the calendar comes later than the look waited (its first drawing took about ten seconds on 24 Dec);
* the button answers "done" to a press and takes another of its own actions (Toggle, Select, Expand), which the
  hands never tried after that "done";
* the thing that takes the action is what wraps the button at its own place, or what it wraps there;
* the button takes the keyboard only (the focus by UI Automation, then Space): built, and not sent while
  ``SENT_KEYS`` is False, which it is.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from tests.test_teams_calendar import DAY, MADE, TITLE, TODAY, WORDS, App, Window, fast  # noqa: F401
from tests.test_teams_calendar_click import question
from voxling.core.types import Element
from voxling.skills import calendar_check as cc
from voxling.skills import events

ACTS = ("press", "toggle", "select", "open")
PATTERNS = {"press": "Invoke", "toggle": "Toggle", "select": "SelectionItem", "open": "ExpandCollapse"}


class Bar(Window):
    """Teams on another view, with a Calendar button that answers "done" to a press and does nothing.

    ``takes``: the one way that opens the Calendar view: "toggle", "select", "open" (of the button itself),
    "kin0 press" ... "kin1 open" (of what wraps it, or of what it wraps), "key" (Space, with the focus on it); "" for
    none. ``lists``: the own actions every one of them lists (one it does not list is refused, as by UI Automation).
    ``link_after_s``: the Calendar's own link shows the calendar so long after it was handed. ``opens``: a way that
    opens a question over the page instead. ``focus_goes``: where the focus lands when it is put on the button.
    ``forms``: the forms of the Calendar's link it shows its calendar for ("entity" is the one the look hands; "entity,
    no last part", "host", "host, no last part"): "entity" where it takes the link at all, unless told.
    ``asks_after_s``: so long after the Calendar's link was handed, a question opens over the page. ``blinks``: for
    the link a calendar shows in one reading and is gone in the next."""

    def __init__(self, entries=(), *, takes="", wrappers=2, lists=ACTS, link_after_s=0.0, opens="", focus_goes="calendar",
                 forms=None, asks_after_s=0.0, blinks=False, changes="", kin_named=(), slow_s=0.0, states=False, on=False,
                 **kw):
        kw = {"hwnd": 5, "kind": "fields", "showing": False, "dead_calendar": True, **kw}
        super().__init__(entries, **kw)
        self.takes, self.wrappers, self.lists, self.link_after_s = takes, wrappers, tuple(lists), link_after_s
        self.opens, self.focus_goes, self.changes = opens, focus_goes, changes  # ``changes``: a way that draws another page
        # ``kin_named``: (role, name) of what wraps the button, in place of nameless groups. ``slow_s``: the way that
        # opens the Calendar shows it so long after it was taken. ``states``: the button says whether it is on.
        self.kin_named, self.slow_s, self.states, self.on, self.show_at = tuple(kin_named), slow_s, states, on, None
        self.did: list[str] = []  # every own action that reached it, but the button's own press (``pressed``)
        self.keys: list[str] = []
        self.focus, self.focused_n, self.link_at = "", 0, None
        self.asks_after_s, self.asks_at, self.blinks, self.blink = asks_after_s, None, blinks, 0
        self.forms = tuple(forms) if forms is not None else (("entity",) if link_after_s or self.takes_calendar_link else ())

    def link(self, uri):
        if "/l/entity/" in uri and cc._CALENDAR_ID in uri:
            self.calendar_links.append(uri)
            if self.asks_after_s and self.asks_at is None:
                self.asks_at = time.monotonic() + self.asks_after_s
            if self.blinks and len(self.calendar_links) == 1:
                self.blink = 1
            form = ("host" if uri.startswith("msteams://") else "entity") + ("" if uri.endswith("/calendar") else ", no last part")
            if form in self.forms and self.link_after_s:
                self.link_at = time.monotonic() + self.link_after_s
            elif form in self.forms:
                self.showing = True
            return
        super().link(uri)

    def _tick(self):
        super()._tick()
        if self.link_at is not None and time.monotonic() >= self.link_at:
            self.link_at, self.showing = None, True
        if self.show_at is not None and time.monotonic() >= self.show_at:
            self.show_at, self.showing = None, True
        if self.asks_at is not None and time.monotonic() >= self.asks_at:
            self.asks_at, self.extra = None, tuple(question("Stay", "Leave"))
        if self.blink:  # a calendar for one reading, and none in the next
            self.showing, self.blink = self.blink == 1, (2 if self.blink == 1 else 0)

    def kin(self, item):
        if item.name != WORDS[self.lang][0]:
            return []
        named = self.kin_named or (("group", ""),) * self.wrappers
        return [Element(n + 1, role, name, rect=item.screen_rect, screen_rect=item.screen_rect, ref=(self, ("kin", n)))
                for n, (role, name) in enumerate(named)]

    def own(self, way, item):
        ref = item.ref[1]
        kin = ref[1] if isinstance(ref, tuple) and ref[:1] == ("kin",) else None
        if kin is None and item.name != WORDS[self.lang][0]:
            return False
        if way not in self.lists:
            return False
        name = way if kin is None else f"kin{kin} {way}"
        self.did.append(name)
        if name == self.changes:
            self.extra = tuple(("text", f"Line {n} of another page", (300, 200 + 30 * n, 400, 24)) for n in range(12))
        elif name == self.opens:
            self.extra = tuple(question("Stay", "Leave"))
        elif name == self.takes:
            self.on = True
            if self.slow_s:
                self.show_at = time.monotonic() + self.slow_s
            else:
                self.showing = True
        elif name == "toggle" and self.on and self.states:
            self.on, self.show_at = False, None  # a second Toggle switches it off again
        return True

    def key(self, key):
        self.keys.append(key)
        if self.takes == "key" and self.focus == "calendar":
            self.showing = True
        return True


class Able(App):
    """The hands, with a control's other own actions, what wraps it, and the keyboard."""

    @staticmethod
    def _kin(item):
        return isinstance(item.ref[1], tuple) and item.ref[1][:1] == ("kin",)

    def press(self, item):
        return item.ref[0].own("press", item) if self._kin(item) else super().press(item)

    def toggle(self, item):
        return item.ref[0].own("toggle", item)

    def select(self, item):
        return item.ref[0].own("select", item)

    def expand(self, item):
        return item.ref[0].own("open", item)

    def kin(self, item):
        return item.ref[0].kin(item)

    def patterns(self, item):
        window = item.ref[0]
        own = [PATTERNS[way] for way in window.lists]
        return own if self._kin(item) or "Invoke" in own else ["LegacyIAccessible", *own]  # the button answers a press

    def key_names(self, item):
        return {}

    def state(self, item):
        window = item.ref[0]
        return ("on" if window.on else "off") if window.states else ""

    def focus(self, item):
        window = item.ref[0]
        window.focus, window.focused_n = window.focus_goes, window.focused_n + 1
        if window.focus_goes == "question":
            window.extra = tuple(question("Stay", "Leave"))
        return True

    def focused(self, item):
        return item.ref[0].focus == "calendar"

    def key(self, item, key="space"):
        return item.ref[0].key(key)


def able(monkeypatch, window, sent=None):
    monkeypatch.setattr(cc, "APP_OF", lambda hwnd: "ms-teams.exe")
    monkeypatch.setattr(events, "TEAMS_APPS", lambda: events.TeamsApps(new_progid="AppX" + "a" * 32))
    app = Able(window)

    def hand(uri, progid):
        if sent is not None:
            sent.append(uri)
        return app.open_link(uri, progid)

    monkeypatch.setattr(events, "OPEN_IN_TEAMS", hand)
    return app


def look(app, **kw):
    return cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY, **kw)


# =========================================================================== the calendar that comes late


def test_a_calendar_that_comes_late_after_its_link_is_waited_for_and_nothing_more_is_pressed(monkeypatch):
    """The real run: "calendar_link changed", the button pressed, "the window stayed as it was", the end after 4.7 s.
    Teams' calendar took about ten seconds to draw on 24 Dec: a Teams that was handed its link is given more time."""
    monkeypatch.setattr(cc, "LATE_S", 1.5)
    window = Bar([MADE], link_after_s=0.5, lists=())
    sent: list[str] = []
    app = able(monkeypatch, window, sent)
    got = look(app)
    assert got.state == "found" and got.facts["calendar_way"] == "late", got
    assert got.facts["calendar_ways"].endswith("late:view") and 0.0 < got.facts["calendar_late_s"] <= 3.0
    assert sent == [cc.CALENDAR_LINK] and window.pressed.count("Calendar") == 1 and window.did == [] and window.keys == []
    # ... and the next look gives the link that time at once: nothing is pressed while Teams draws
    window.showing = False
    del window.pressed[:]
    again = look(app)
    assert again.state == "found" and again.facts["calendar_way"] == "link" and again.facts["calendar_link"] == "view", again
    assert len(sent) == 2 and "Calendar" not in window.pressed and window.did == []


def test_the_wait_for_a_late_calendar_is_bounded_and_says_so(monkeypatch):
    monkeypatch.setattr(cc, "LATE_S", 0.3)
    window = Bar([MADE], link_after_s=30.0, lists=())
    began = time.monotonic()
    got = look(able(monkeypatch, window))
    assert got.state == "unknown" and time.monotonic() - began < 3.0, got
    assert 0.2 <= got.facts["calendar_late_wait"] <= 1.0 and "calendar_way" not in got.facts
    assert "the window stayed as it was" in got.why and "without clicking" in got.why


def test_no_late_wait_where_no_link_was_handed(monkeypatch):
    """A browser tab is never handed the link: there is nothing to wait for."""
    monkeypatch.setattr(cc, "LATE_S", 5.0)
    window = Bar([MADE], lists=())
    began = time.monotonic()
    got = cc.look(able(monkeypatch, window), 5, TITLE, DAY, "19:00", today=TODAY, page_only=True)
    assert got.state == "unknown" and "calendar_late_wait" not in got.facts and time.monotonic() - began < 2.0, got


def test_a_message_that_teams_shows_while_its_calendar_is_waited_for_ends_the_look(monkeypatch):
    monkeypatch.setattr(cc, "LATE_S", 1.5)
    window = Bar([MADE], link_after_s=30.0, lists=(), asks_after_s=1.0)  # after the pressing, while it waits
    began = time.monotonic()
    got = look(able(monkeypatch, window))
    assert got.state == "unknown" and got.facts.get("held") == "question", got.facts
    assert 0.3 <= got.facts["calendar_late_wait"] < 2.5 and time.monotonic() - began < 2.8  # the wait ended there
    assert window.pressed.count("Calendar") == 1 and window.did == []
    assert "question" in got.why or "open" in got.why, got.why


# =========================================================================== the button's other own actions


@pytest.mark.parametrize("takes", ["toggle", "select", "open", "kin0 press", "kin0 toggle", "kin1 select", "kin1 open"])
def test_the_calendar_button_is_asked_for_each_of_its_own_actions_and_so_is_what_wraps_it(monkeypatch, takes):
    """A press that the control answers "done" for is not tried further by the hands (``_act_invoke``): a button
    that stays pressed lists Toggle and no Invoke in a Chromium page, and its default action does nothing."""
    window = Bar([MADE], takes=takes)
    app = able(monkeypatch, window)
    got = look(app)
    assert got.state == "found" and got.facts["calendar_way"] == takes, got
    assert got.facts["calendar_ways"].startswith("press:same") and got.facts["calendar_ways"].endswith(takes + ":view")
    assert window.did[-1] == takes and window.keys == [] and window.clicked == []
    # the way that opened it comes first the next time, in this app
    window.showing = False
    del window.did[:], window.pressed[:]
    again = look(app)
    assert again.state == "found" and again.facts["calendar_way"] == takes and window.did == [takes], (again, window.did)
    assert "Calendar" not in window.pressed


@pytest.mark.parametrize("takes", ["toggle", "select", "open"])
def test_a_button_that_lists_no_invoke_is_asked_for_what_it_lists_before_it_is_pressed(monkeypatch, takes):
    """In Chrome, Edge and Brave a button that stays pressed (aria-pressed) lists Toggle and no Invoke; the press
    answers "ok" for it and the page gets nothing (``tests/test_teams_calendar_ways_real.py``). What the real Teams'
    Calendar button did. So the action it lists is asked for first, and the wait for a press that does nothing is
    not paid."""
    monkeypatch.setattr(cc, "WAY_S", 5.0)
    window = Bar([MADE], takes=takes, lists=(takes,))
    began = time.monotonic()
    got = look(able(monkeypatch, window), page_only=True)
    assert got.state == "found" and got.facts["calendar_ways"] == takes + ":view" and time.monotonic() - began < 3.0, got
    assert window.did == [takes] and "Calendar" not in window.pressed
    assert got.facts["calendar_lists"] == "+".join(sorted(["LegacyIAccessible", PATTERNS[takes]]))


@pytest.mark.parametrize("takes", ["toggle", "select", "open"])
def test_in_the_teams_app_what_the_button_lists_is_asked_for_before_the_link_is_handed(monkeypatch, takes):
    """The real Teams app, 25 Dec 2026 (``real-teams-14-ways.json``): its Calendar button lists Toggle and no Invoke,
    and Toggle showed the calendar after about a second; the Calendar's own link showed none in 12 s, in any of its
    forms. The look from the Calls view took 3.5 s, 2.5 of them waiting for the link. So where the button lists no
    Invoke, what it does list comes before the link, and the link is not handed at all when that opens the view."""
    monkeypatch.setattr(cc, "LINK_S", 5.0)
    monkeypatch.setattr(cc, "LATE_S", 5.0)
    window = Bar([MADE], takes=takes, lists=(takes,))
    sent: list[str] = []
    began = time.monotonic()
    got = look(able(monkeypatch, window, sent))
    assert got.state == "found" and got.facts["calendar_ways"] == takes + ":view" and time.monotonic() - began < 3.0, got
    assert sent == [] and window.did == [takes] and "Calendar" not in window.pressed and "calendar_link" not in got.facts


def test_where_what_the_button_lists_does_nothing_the_link_is_handed_next_and_then_the_rest(monkeypatch):
    window = Bar([MADE], lists=("toggle",), takes_calendar_link=True)  # Toggle is listed and dead; the link works
    sent: list[str] = []
    got = look(able(monkeypatch, window, sent))
    assert got.state == "found" and got.facts["calendar_way"] == "link" and sent == [cc.CALENDAR_LINK], got
    assert window.did == ["toggle"] and "Calendar" not in window.pressed  # asked once, before the link; no press at all
    other = Bar([MADE], lists=("toggle",), takes="kin0 toggle")  # neither: then the press, and what wraps the button
    sent = []
    got = look(able(monkeypatch, other, sent))
    assert got.state == "found" and got.facts["calendar_way"] == "kin0 toggle" and sent == [cc.CALENDAR_LINK], got
    assert other.did == ["toggle", "kin0 toggle"] and other.pressed.count("Calendar") == 1
    # each asked once, none twice (what is not listed is refused at once)
    assert got.facts["calendar_ways"] == "toggle:same+press:same+select:refused+open:refused+kin0 press:refused+kin0 toggle:view"


def test_after_a_way_changed_the_window_nothing_more_is_asked_and_no_link_is_handed(monkeypatch):
    """A window that changed is given its time to show its days; what it shows then is not pressed in, and Teams
    is not handed a link on top of it."""
    window = Bar([MADE], lists=("toggle", "select"), changes="toggle", takes="select", takes_calendar_link=True)
    sent: list[str] = []
    got = look(able(monkeypatch, window, sent))
    assert got.state == "unknown" and "the window changed" in got.why, got
    assert window.did == ["toggle"] and sent == [] and "Calendar" not in window.pressed


def test_a_button_that_lists_invoke_is_pressed_before_the_link_and_one_whose_actions_are_not_known_after_it(monkeypatch):
    window = Bar([MADE], dead_calendar=False, takes_calendar_link=True)  # lists Invoke, and takes the press
    sent: list[str] = []
    got = look(able(monkeypatch, window, sent))
    assert got.state == "found" and got.facts["calendar_ways"] == "press:view" and sent == [] and window.did == [], got
    plain = Bar([MADE], dead_calendar=False, takes_calendar_link=True)
    app = able(monkeypatch, plain, sent)
    app.patterns = lambda item: []  # hands that can not tell what it lists: the link first, as before
    got = look(app)
    assert got.state == "found" and got.facts["calendar_way"] == "link" and plain.did == [], got
    assert "Calendar" not in plain.pressed and sent == [cc.CALENDAR_LINK] and "calendar_lists" not in got.facts


def test_a_button_that_takes_nothing_is_asked_a_bounded_number_of_times_and_the_answer_says_so(monkeypatch):
    window = Bar([MADE], wrappers=3)
    began = time.monotonic()
    got = look(able(monkeypatch, window))
    assert got.state == "unknown" and "the window stayed as it was" in got.why and "without clicking" in got.why, got
    assert "clicked" not in got.why.split("without clicking")[0]  # it was pressed, never clicked
    assert window.pressed.count("Calendar") == 1 and len(window.did) == cc.OWN_TRIES and len(set(window.did)) == cc.OWN_TRIES
    assert window.did[:3] == ["toggle", "select", "open"] and window.did[3] == "kin0 press"
    assert got.facts["calendar_kin"] == 3 and window.keys == [] and window.focused_n == 0
    assert time.monotonic() - began < 4.0


def test_an_action_the_control_does_not_list_costs_no_wait(monkeypatch):
    monkeypatch.setattr(cc, "OWN_WAY_S", 5.0)
    window = Bar([MADE], lists=())
    began = time.monotonic()
    got = look(able(monkeypatch, window), page_only=True)
    assert got.state == "unknown" and window.did == [] and time.monotonic() - began < 2.0
    assert got.facts["calendar_ways"].count("refused") >= 3


def test_what_an_own_action_opens_ends_the_pressing(monkeypatch):
    """Toggle that opens a question: nothing more is pressed behind it, and the look says what is open."""
    window = Bar([MADE], opens="toggle", takes="select")
    got = look(able(monkeypatch, window), page_only=True)
    assert got.state == "unknown" and got.facts.get("held") == "question" and window.did == ["toggle"], (got.facts, window.did)


def test_a_wrapper_is_pressed_only_for_a_button_that_is_the_calendars_own(monkeypatch):
    """What wraps a control is judged as that control: by its name and its place."""
    window = Bar([MADE], takes="kin0 press")
    app = able(monkeypatch, window)
    looker = cc._Looker(app, 5, TITLE, DAY, "19:00", page_only=True, seconds=5.0, fresh=False, today=TODAY, stop=None)
    assert looker.read()
    other = Element(99, "button", "Chat", rect=(10, 300, 60, 40), screen_rect=(10, 300, 60, 40), ref=(window, "chat"))
    target = Element(1, "group", "", rect=(10, 300, 60, 40), screen_rect=(10, 300, 60, 40), ref=(window, ("kin", 0)))
    assert looker.hit(other, "kin0 press", target) is False and window.did == [] and looker.facts["press_held"] == "other"
    assert looker.hit(other, "no such way") is False and window.did == []


# =========================================================================== the keyboard


def test_no_key_is_sent_for_a_button_that_takes_the_keyboard_alone(monkeypatch):
    window = Bar([MADE], takes="key")
    got = look(able(monkeypatch, window), page_only=True)
    assert got.state == "unknown" and window.keys == [] and window.focused_n == 0, got
    assert "keys" not in got.facts and "key:" not in got.facts["calendar_ways"]


def test_with_keys_on_space_goes_to_the_button_that_has_the_focus_and_only_then(monkeypatch):
    monkeypatch.setattr(cc, "SENT_KEYS", True)
    window = Bar([MADE], takes="key")
    got = look(able(monkeypatch, window), page_only=True)
    assert got.state == "found" and got.facts["calendar_way"] == "key" and got.facts["keys"] == 1, got
    assert window.keys == ["space"] and window.focused_n == 1
    for goes, held in (("box", "focus elsewhere"), ("", "focus elsewhere")):
        other = Bar([MADE], takes="key", focus_goes=goes)
        got = look(able(monkeypatch, other), page_only=True)
        assert got.state == "unknown" and other.keys == [] and got.facts["key_held"] == held, (goes, got.facts)
    asked = Bar([MADE], takes="key", focus_goes="question")  # something opened with the focus: no key behind it
    got = look(able(monkeypatch, asked), page_only=True)
    assert got.state == "unknown" and asked.keys == [] and got.facts.get("held") == "question", got.facts


class Uia:
    """UI Automation for ``WindowReader.key``: who has the focus, reading after reading, and the window keys go to."""

    def __init__(self, focus=(True, True), window=77):
        self.focus, self.window, self.asked = list(focus), window, 0

    def has_focus(self, item):
        self.asked += 1
        return self.focus.pop(0) if self.focus else None

    def key_window(self, item):
        return self.window


@pytest.mark.parametrize("focus,window,why", [((True, True), 77, ""), ((False,), 77, "focus"), ((None,), 77, "focus"),
                                               ((True, False), 77, "focus"), ((True, None), 77, "focus"),
                                               ((True, True), 0, "window")])
def test_the_reader_posts_a_key_only_with_the_focus_read_on_that_very_button_twice(monkeypatch, focus, window, why):
    posted = []
    monkeypatch.setattr(cc, "_post_key", lambda target, key: posted.append((target, key)) or True)
    reader = cc.WindowReader.__new__(cc.WindowReader)
    reader.uia = Uia(focus, window)
    button = Element(1, "button", "Calendar")
    assert reader.key(button) is False and reader.last_why == "off" and posted == [] and reader.uia.asked == 0  # off
    monkeypatch.setattr(cc, "SENT_KEYS", True)
    assert reader.key(button) is (not why) and reader.last_why == why
    assert posted == ([] if why else [(77, "space")])


def test_no_key_but_space_can_be_posted_and_none_while_the_switch_is_off(monkeypatch):
    """Never Enter: in a chat's box it sends what is written there. No Ctrl or Alt can be posted with a key, so no
    shortcut is."""
    posted = dict(cc.KEYS_POSTED)
    assert cc._post_key(77, "space") is False and dict(cc.KEYS_POSTED) == posted
    monkeypatch.setattr(cc, "SENT_KEYS", True)
    for key in ("enter", "return", "tab", "ctrl+4", "4", ""):
        assert cc._post_key(77, key) is False, key
    assert cc._post_key(0, "space") is False and dict(cc.KEYS_POSTED) == posted
    assert SimpleNamespace(**cc._KEYS).space == 0x20 and len(cc._KEYS) == 1


# =========================================================================== the review of 50246c1, finding E


@pytest.mark.parametrize("named, asked", [
    ((("button", "Unpin"), ("group", "")), ["kin1 press"]),            # another button at the button's place: not pressed
    ((("link", "Open in new window"), ("group", "Calendar")), ["kin1 press"]),
    ((("button", "Calendar"), ("group", "")), ["kin0 press"]),         # the button's own name: it is the button
    ((("button", ""), ("group", "Something else")), ["kin0 press"]),   # no name, or a box: judged by its place
])
def test_a_button_or_link_at_the_buttons_place_with_another_name_is_not_pressed(monkeypatch, named, asked):
    """"Unpin" sat on the Calendar button and got a press (the review's probe)."""
    window = Bar([MADE], lists=("press",), kin_named=named, takes=asked[0])
    got = look(able(monkeypatch, window), page_only=True)
    assert [d for d in window.did if d.startswith("kin")] == asked and got.state == "found", (window.did, got.facts)


def test_a_toggle_that_was_taken_and_shows_its_calendar_late_is_not_followed_by_another_press(monkeypatch):
    """The real Teams showed its calendar 1.2 s after Toggle. A button that says it is on now has taken it: it is
    given its time, and nothing more is asked of it (a second Toggle would switch it off again)."""
    window = Bar([MADE], lists=("toggle",), takes="toggle", slow_s=0.15, states=True, takes_calendar_link=True)
    sent: list[str] = []
    got = look(able(monkeypatch, window, sent))
    assert got.state == "found" and window.did == ["toggle"] and sent == [] and "Calendar" not in window.pressed, (window.did, got)
    assert got.facts["calendar_way"] == "toggle" and "toggle:on" in got.facts["calendar_ways"]
    assert [way for (app, what), way in cc._WORKED.items() if what == "calendar"] == ["toggle"]


def test_a_button_that_is_on_already_is_not_toggled_off(monkeypatch):
    window = Bar([MADE], lists=("toggle",), takes="", states=True, on=True, wrappers=0)
    got = look(able(monkeypatch, window), page_only=True)
    assert "toggle" not in window.did and window.on is True and got.state == "unknown", (window.did, got.facts)
    assert "toggle:is on" in got.facts["calendar_ways"]


def test_a_late_calendar_is_credited_to_the_link_only_where_nothing_else_was_taken(monkeypatch):
    window = Bar([MADE], lists=("toggle",), link_after_s=0.5, wrappers=0)
    monkeypatch.setattr(cc, "LATE_S", 1.5)
    got = look(able(monkeypatch, window))
    assert got.state == "found" and got.facts["calendar_way"] == "late" and "toggle" in window.did, got.facts
    assert [way for (app, what), way in cc._WORKED.items() if what == "link"] == []  # neither "late" nor "no"
    cc._WORKED.clear()
    plain = Bar([MADE], lists=(), link_after_s=0.5, wrappers=0)
    got = look(able(monkeypatch, plain))
    assert got.state == "found" and got.facts["calendar_way"] == "late", got.facts
    assert [way for (app, what), way in cc._WORKED.items() if what == "link"] == ["late"]


@pytest.mark.parametrize("changes, lists", [("toggle", ("toggle", "select")), ("select", ("toggle", "select")),
                                            ("kin0 press", ("press",)), ("kin0 toggle", ("press", "toggle"))])
def test_the_pressing_ends_with_the_way_that_changed_the_window(monkeypatch, changes, lists):
    window = Bar([MADE], lists=lists, changes=changes, takes="kin1 press")
    got = look(able(monkeypatch, window), page_only=True)
    assert got.state == "unknown" and window.did[-1] == changes and "the window changed" in got.why, (window.did, got.why)


def test_a_menu_of_a_dozen_items_on_a_large_page_is_a_change():
    from collections import Counter
    page = Counter({("text", f"line {n}"): 1 for n in range(300)})
    menu = page + Counter({("menuitem", f"item {n}"): 1 for n in range(12)})
    assert cc._changed(page, menu) and cc._changed(menu, page)
    assert not cc._changed(page, page + Counter({("text", "a clock"): 1, ("text", "a badge"): 1}))
    small = Counter({("button", f"b{n}"): 1 for n in range(20)})
    assert cc._changed(small, small + Counter({("menuitem", f"m{n}"): 1 for n in range(4)}))
    assert not cc._changed(small, small + Counter({("text", "x"): 3}))


def test_a_button_that_says_it_is_on_and_shows_no_calendar_is_asked_nothing_more(monkeypatch):
    window = Bar([MADE], lists=("toggle", "select"), takes="toggle", slow_s=99.0, states=True, wrappers=1, takes_calendar_link=True)
    sent: list[str] = []
    got = look(able(monkeypatch, window, sent))
    assert got.state == "unknown" and "says that it is on" in got.why, got
    assert window.did == ["toggle"] and sent == [] and "Calendar" not in window.pressed and window.on is True


# =========================================================================== what wraps a control (win/uia.py), on a made-up tree


class _Node:
    def __init__(self, box, kind=None, name="", children=(), password=False):
        from voxling.win import uia
        self.CurrentBoundingRectangle = SimpleNamespace(left=box[0], top=box[1], right=box[2], bottom=box[3])
        self.CurrentControlType = uia.CT_BUTTON if kind is None else kind
        self.CurrentName, self.CurrentIsPassword, self.CurrentIsEnabled = name, password, True
        self.parent, self.children = None, list(children)
        for child in self.children:
            child.parent = self

    def FindAll(self, scope, condition):  # noqa: N802 - UI Automation's name
        return SimpleNamespace(Length=len(self.children), GetElement=lambda i: self.children[i])


def _kin_of(button):
    from voxling.win import uia
    ctx = SimpleNamespace(auto=SimpleNamespace(RawViewWalker=SimpleNamespace(GetParentElement=lambda el: el.parent),
                                               RawViewCondition=None), U=SimpleNamespace(TreeScope_Children=2), COMError=OSError)
    box = button.CurrentBoundingRectangle
    rect = (box.left, box.top, box.right - box.left, box.bottom - box.top)
    return uia.UIAElements._kin(ctx, uia._Ref(button, 5, rect, 0, "button", "Calendar", False), 3)


def test_what_wraps_a_control_is_only_what_lies_at_its_own_place():
    from voxling.win import uia
    inner = _Node((12, 302, 93, 353), uia.CT_GROUP)                    # what it wraps, a few pixels in
    button = _Node((10, 300, 95, 355), name="Calendar", children=[_Node((0, 0, 5, 5)), inner])
    wrap = _Node((8, 298, 97, 357), uia.CT_GROUP, children=[button])   # what wraps it, a few pixels out
    _Node((0, 0, 100, 800), uia.CT_GROUP, children=[wrap])             # the whole bar: not the button
    got = _kin_of(button)
    assert [(k.role, k.screen_rect) for k in got] == [("group", (8, 298, 89, 59)), ("group", (12, 302, 81, 51))], got
    # the bar is 12 px taller than a small button allows (a fifth of its smaller side, at least 6 px)
    small = _Node((10, 300, 40, 330), name="Calendar")
    _Node((10, 300, 40, 342), uia.CT_GROUP, children=[small])
    assert _kin_of(small) == []
    near = _Node((10, 300, 40, 330), name="Calendar")
    _Node((10, 300, 40, 336), uia.CT_GROUP, children=[near])
    assert len(_kin_of(near)) == 1


def test_a_field_or_a_password_at_a_controls_place_is_never_what_wraps_it():
    from voxling.win import uia
    for kind, password in ((uia.CT_EDIT, False), (uia.CT_DOCUMENT, False), (uia.CT_GROUP, True)):
        button = _Node((10, 300, 95, 355), name="Calendar")
        _Node((10, 300, 95, 355), kind, children=[button], password=password)
        assert _kin_of(button) == [], kind


def test_a_large_control_allows_its_wrapper_more_room():
    from voxling.win import uia
    large = _Node((100, 100, 200, 200), name="Calendar")
    _Node((85, 85, 215, 215), uia.CT_GROUP, children=[large])  # 15 px out, of the 20 px a 100 px button allows
    assert len(_kin_of(large)) == 1
