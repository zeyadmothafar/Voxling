"""Voxling sends no mouse click into Teams or a browser for a look at the calendar (the third review, 25 Dec 2026).

Three independent reviews of the click that was sent to a control whose own action does nothing each found a way for
it to land on something else. The third found one that the proof could not close: a layer that is hidden from the
accessibility tree, whose nearest listed parent does not hold the point, got the whole click, 58 times of 58 in real
browsers. So the decision: no click, anywhere (``calendar_check.SENT_CLICKS``). These tests pin that, through whole
looks and makes on the stand-ins, with every mouse message counted at the one function that can post one. And what
the same review found besides it: a press that went past the gate, boxes that held no look, a Calendar control that
was not the app's own, and Teams' own link handed where it should not be.

Real browsers out of sight: ``tests/test_teams_calendar_real.py`` (no message posted in any of its cases) and
``tests/test_teams_calendar_modal_real.py`` (the boxes). The tests of the click's own code run it as if it were let on
again (``clicks_on``): ``tests/test_teams_calendar_click.py``.
"""
from __future__ import annotations

import inspect
import re
from datetime import timedelta
from types import SimpleNamespace

import pytest

from tests.test_calendar_check import at
from tests.test_teams_calendar import DAY, MADE, NOW, OTHER, TITLE, TODAY, WHEN, App, Desk, Window, fast, looks  # noqa: F401
from tests.test_teams_calendar_click import question, teams_app
from voxling.core.types import Element
from voxling.skills import calendar_check as cc
from voxling.skills import events


@pytest.fixture(autouse=True)
def posted(monkeypatch):
    """Every mouse message, at the one function that can post one. None in any test of this file."""
    made: list[str] = []
    monkeypatch.setattr(cc, "_post_message", lambda target, what, where: made.append(what) or True)
    monkeypatch.setattr(cc, "_REQUEST", {"key": None, "sent": 0, "at": 0.0, "open": 0, "asked": False, "link": False})
    yield made
    assert made == [], made


def strict(app):
    """The stand-in's hands, with a click that fails the test when anything asks for one."""
    def click(hwnd, item):
        raise AssertionError(f"a click was asked for: {item.role} {item.name[:20]!r}")

    app.click = click
    return app


# =========================================================================== the switch


def test_no_click_is_sent_and_the_switch_says_so_once():
    assert cc.SENT_CLICKS is False
    source = inspect.getsource(cc)
    assert re.findall(r"^SENT_CLICKS\s*=.*$", source, re.M) == ["SENT_CLICKS = False"]  # set in one place, to this
    assert not re.search(r"\bSENT_CLICKS\s*=\s*True", source)
    poster = re.search(r"^def _post_message\(.*?(?=^def |^class )", source, re.M | re.S).group(0)
    keys = re.search(r"^def _post_key\(.*?(?=^def |^class )", source, re.M | re.S).group(0)
    # a message is posted to another program's window in two functions only: one for the mouse, one for a key
    assert source.count("PostMessageW") == poster.count("PostMessageW") + keys.count("PostMessageW")
    assert poster.count("PostMessageW") > 0 and "POSTED[what] += 1" in poster
    only = source[source.index("def _post("):source.index("def _post_message(")]
    assert "if not SENT_CLICKS:\n        return False" in only and source.count("_post_message(") == 2  # ... called by one


@pytest.mark.parametrize("what", ["move", "down", "up", "cancel"])
def test_the_poster_posts_nothing(what, posted):
    assert cc._post(5, what, 0) is False and posted == [] and not cc.POSTED


def test_the_readers_click_answers_no_at_once_and_asks_the_app_nothing():
    class Untouched:
        def __getattr__(self, name):
            raise AssertionError(f"the app was asked for {name}")

    reader = cc.WindowReader.__new__(cc.WindowReader)
    reader.uia, reader.last_via, reader.last_to, reader.last_why = Untouched(), "", "", ""
    button = Element(1, "button", "Calendar", screen_rect=(0, 120, 60, 50))
    assert reader.click(5, button) is False and reader.last_why == "off"


def test_no_key_is_sent_either_and_its_switch_says_so_once():
    """A key posted to a window is not a click, and it is off as well: only the real-app check's probe turns it on,
    for its own trial. No modifier can be posted, so no shortcut is; and never Enter, which sends what is written
    in a chat's box."""
    assert cc.SENT_KEYS is False
    posted = dict(cc.KEYS_POSTED)
    source = inspect.getsource(cc)
    assert re.findall(r"^SENT_KEYS\s*=.*$", source, re.M) == ["SENT_KEYS = False"]
    assert not re.search(r"\bSENT_KEYS\s*=\s*True", source)
    keys = re.search(r"^def _post_key\(.*?(?=^def |^class )", source, re.M | re.S).group(0)
    assert keys.index("if not SENT_KEYS") < keys.index("KEYS_POSTED[key] += 1") < keys.index("PostMessageW(target")
    assert cc._KEYS == {"space": 0x20} and source.count("_post_key(") == 2  # defined, and called by the reader's ``key``
    assert cc._post_key(1234, "space") is False and cc._post_key(1234, "enter") is False and dict(cc.KEYS_POSTED) == posted
    reader = cc.WindowReader.__new__(cc.WindowReader)
    assert reader.key(Element(1, "button", "Calendar"), "space") is False and reader.last_why == "off"


def test_a_look_has_one_way_to_press_a_control_its_own_action():
    looker = cc._Looker(App(Window([MADE], hwnd=5, kind="fields")), 5, TITLE, DAY, "19:00", page_only=False, seconds=5.0,
                        fresh=False, today=TODAY, stop=None)
    assert looker.read()
    assert [looker.ways(what) for what in ("calendar", "move", "view")] == [["press"]] * 3
    looker.r.expand = lambda item: False  # hands that know a control's own "open": for a control of the views alone
    # ... and the Calendar button's other own actions too, each where the hands know it
    assert [looker.ways(what) for what in ("calendar", "move", "view")] == [["press", "open"], ["press"], ["press", "open"]]
    looker.r.toggle = looker.r.select = lambda item: False
    assert looker.ways("calendar") == ["press", "toggle", "select", "open"] and looker.ways("move") == ["press"]
    cc._WORKED[(looker.app or "", "move")] = "click"  # what an older run remembered counts for nothing
    try:
        assert looker.ways("move") == ["press"]
        assert looker.hit(looker.view.next, "click") is False and looker.facts["click_held"] == "off"
    finally:
        cc._WORKED.pop((looker.app or "", "move"), None)


# =========================================================================== whole looks, where only a click would do


def needs(kind: str) -> Window:
    """A Teams whose controls take their own action and do nothing, and would take a click."""
    third = at(DAY, "19:00", "20:00", "Standup")
    return {
        "calendar": lambda: Window([MADE], hwnd=5, kind="fields", showing=False, dead_calendar=True, click_opens=True),
        "next": lambda: Window([MADE], hwnd=5, kind="fields", dead_moves=True),
        "the list of views": lambda: Window([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, view_list=True,
                                            dead_views=True),
        "everything": lambda: Window([MADE], hwnd=5, kind="fields", showing=False, dead_calendar=True, click_opens=True,
                                     dead_moves=True, dead_views=True),
    }[kind]()


@pytest.mark.parametrize("kind", ["calendar", "next", "the list of views", "everything"])
@pytest.mark.parametrize("page_only", [False, True], ids=["app", "browser"])
def test_where_only_a_click_would_do_it_nothing_is_clicked_and_the_answer_is_not_known(kind, page_only):
    window = needs(kind)
    got = cc.look(strict(App(window)), 5, TITLE, DAY, "19:00", today=TODAY, page_only=page_only)
    assert got.state == "unknown" and window.clicked == [], (got, window.clicked)
    assert "click_to" not in got.facts and "clicks" not in got.facts, got.facts
    if kind in ("calendar", "everything"):
        assert got.facts["calendar_ways"] == "press:same" and window.pressed == ["Calendar"], (got.facts, window.pressed)
        assert "could not be opened without clicking" in got.why and "does not click in another app's window" in got.why, got.why
        assert not cc.reached(got)


def test_a_look_that_needs_no_click_is_as_it_was():
    window = Window([MADE], hwnd=5, kind="fields", showing=False)  # the button's own action opens the calendar
    got = cc.look(strict(App(window)), 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "found" and got.facts["calendar_way"] == "press" and window.clicked == []


def test_a_button_that_opens_the_list_of_views_is_opened_by_its_own_open_where_its_press_does_nothing(monkeypatch, caplog):
    """A real Chrome, 25 Dec 2026: a button that opens a menu has no Invoke; its default action answers "done" and the
    page gets nothing; its own ExpandCollapse is what the page takes. Until the third review the click did it."""
    window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, view_list=True, dead_views=True)
    app = strict(App(window))
    opened = []

    def expand(item):
        if not (isinstance(item.ref, tuple) and item.ref[1] == "views"):
            return False  # a control that has no such action
        opened.append("views")
        window.list_open = not window.list_open
        return True

    app.expand = expand
    out = Desk(app, monkeypatch).check("is the dummy event on my Teams calendar?", title=TITLE, when=WHEN, app="teams")
    assert out["verified"] is True and out["data"]["found"] is True, out
    assert opened == ["views"] and window.clicked == [] and window.view == "day" and window.list_open is False


class Leaves(Window):
    """Teams that goes back to its chat when the form closes, with a Calendar button that only a click would open."""

    def _store(self):
        super()._store()
        self.showing, self.dead_calendar, self.click_opens = False, True, True


def test_a_make_whose_calendar_only_a_click_would_open_is_saved_and_not_seen_and_says_so(monkeypatch):
    """Not a failure of the save: Save was pressed and the form closed. The calendar was not seen, and why."""
    window = Leaves([OTHER], kind="fields")
    out = Desk(strict(App(window)), monkeypatch).say()
    assert window.pressed.count("Save") == 1 and len(window.entries) == 2 and window.clicked == [], (window.pressed, out)
    assert out["ok"] is True and out.get("verified") is not True and out["data"].get("saved") is not True, out
    assert out["data"]["unconfirmed"] and out["data"]["sent"] is False
    assert "pressed Save, and the form closed" in out["summary"] and "it should be saved" in out["summary"], out["summary"]
    assert "could not be opened without clicking" in out["summary"], out["summary"]
    assert "never call this again for it" in out["summary"]  # a second one would be made


def test_show_me_that_day_says_that_it_could_not_without_clicking(monkeypatch):
    window = needs("calendar")
    out = Desk(strict(App(window)), monkeypatch).check("open the calendar for that day, I want to see it", when=WHEN)
    assert out["data"].get("shown") is not True and window.clicked == [], out
    assert "without clicking" in out["summary"], out["summary"]


# =========================================================================== every press goes through the one gate


@pytest.mark.parametrize("what", ["dialog", "question", "window", "box"])
def test_the_way_out_of_a_month_is_not_pressed_behind_something_that_is_open(monkeypatch, what):
    """``day_view``: in a month with no Day control the Calendar button is pressed, to get the app's own view. That one
    press went straight to the app (the third review: behind a dialog, a question and another window of the app, six
    times of six, and the look answered "found")."""
    extra = question("Cancel", "Delete event") if what == "question" else []
    window = Window([MADE], hwnd=5, kind="fields", view="month", at=DAY, extra=extra)
    app = strict(App(window))
    if what == "dialog":
        app.dialogs = lambda hwnd, page_only=False: [(300, 200, 500, 300)]
    if what == "window":
        monkeypatch.setattr(cc, "APP_WINDOWS", lambda hwnd: frozenset({(77, True)}))
    if what == "box":
        boxed(window, over_the_toolbar("OK"))
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert window.pressed == [] and got.state == "unknown" and got.facts.get("held"), (window.pressed, got)
    assert "presses nothing behind it" in got.why, got.why


def test_no_press_of_a_look_goes_past_the_gate():
    """Every press in the looker's own code is ``hit``'s: the reader's ``press`` is called in that one place."""
    source = inspect.getsource(cc._Looker)
    # a control's own actions (press, open, toggle, select) are called in one place, by their name, in ``hit``
    for name in ("press", "expand", "toggle", "select"):
        assert f"self.r.{name}(" not in source, name
    assert source.count("getattr(self.r, act)(") == 1 and "getattr(self.r, act)(" in inspect.getsource(cc._Looker.hit)
    assert source.count("self.r.click(") == 1 and "self.r.click(self.hwnd, item)" in inspect.getsource(cc._Looker.hit)
    # the keyboard's steps only in ``_by_key``, which ``hit`` alone calls
    for name in ("focus", "key"):
        assert source.count(f"self.r.{name}(") == 1 and f"self.r.{name}(" in inspect.getsource(cc._Looker._by_key), name
    assert source.count("self._by_key(") == 1 and "self._by_key(item)" in inspect.getsource(cc._Looker.hit)


# =========================================================================== boxes that say nothing of what they are


def boxed(window, rows, where="end"):
    """What a page draws over itself, listed last (as a page lists it), with the calendar below it."""
    page = window.page

    def with_box(hwnd=0, page_only=False):
        out = page(hwnd, page_only)
        made = [Element(8000 + n, role, name, rect=rect, screen_rect=rect, ref=(window, f"box {n}"))
                for n, (role, name, rect) in enumerate(rows)]
        out.items = out.items + made if where == "end" else made + out.items
        return out

    window.page = with_box


def over_the_toolbar(*names):
    """A message and its buttons drawn across the calendar's next and previous (the stand-in has them at 170 and 210)."""
    return [("text", "Your changes will be lost.", (150, 6, 300, 12)),
            *[("button", name, (150 + 130 * n, 20, 120, 30)) for n, name in enumerate(names)]]


def page_with(*rows, under=True):
    """A page that is no calendar, with ``rows`` listed last; ``under``: a line of the page lies where they are drawn."""
    items = [Element(1, "button", "Chat", screen_rect=(0, 60, 60, 50)), Element(2, "button", "Calendar", screen_rect=(0, 120, 60, 50)),
             Element(3, "text", "a page", screen_rect=(300, 20, 200, 30)), Element(4, "text", "its last line", screen_rect=(300, 700, 200, 20))]
    if under:
        items.append(Element(5, "text", "a line of the page that the box lies over", screen_rect=(320, 240, 380, 20)))
    items += [Element(10 + n, role, name, screen_rect=rect) for n, (role, name, rect) in enumerate(rows)]
    return SimpleNamespace(items=items, offscreen=set())


SAID = ("text", "Your changes will be lost.", (310, 210, 300, 20))
BOXES = [("OK",), ("Got it",), ("Try again",), ("Undo",), ("Back", "Next"), ("Skip", "Try it"), ("Maybe later", "Turn on"),
         ("Nevermind", "Reschedule"), ("Cancel", "Apply"), ("Cancel", "Submit"), ("Cancel", "Schedule"), ("Cancel", "Move"),
         ("Cancel", "This event only"), ("Deny", "Allow"), ("Decline", "Accept"), ("Dismiss", "Retry"),
         ("Annuler", "Annuler la reunion"), ("Niet verwijderen", "Afspraak verwijderen"), ("Seguir editando", "Descartar cambios"),
         ("Rester", "Quitter"), ("Blijven", "Verlaten"), ("إلغاء", "حذف الحدث"), ("متابعة التحرير", "تجاهل التغييرات"),
         ("Yes", "No", "Cancel")]


@pytest.mark.parametrize("names", BOXES, ids=[" / ".join(n) for n in BOXES])
def test_a_message_with_its_buttons_over_the_page_is_a_box_whatever_they_are_called(names):
    """The third review: thirty pairs and single buttons that the names did not know, most of them not in English."""
    buttons = [("button", name, (310 + 130 * n, 250, 120, 30)) for n, name in enumerate(names)]
    assert cc.box_open(page_with(SAID, *buttons), TODAY) is True, names
    assert cc.box_open(page_with(("group", "Leave?", (300, 200, 420, 180)), SAID, *buttons), TODAY) is True  # in a group that has a name


def test_an_open_list_over_the_page_is_a_box():
    rows = [("list", "", (300, 200, 420, 180)), ("listitem", "Delete", (300, 200, 420, 30)), ("listitem", "Rename", (300, 230, 420, 30))]
    assert cc.box_open(page_with(*rows), TODAY) is True
    assert cc.box_open(page_with(*rows, under=False), TODAY) is False  # beside the page's own things, over none of them
    one = cc.box_found(page_with(*rows[:2]), TODAY)
    assert one["held"] is False and one["why_not"] == "one item", one  # a menu bar, a menu button: part of the page
    as_read = [("list", "Actions", (300, 200, 420, 180)), ("row", "Delete", (300, 200, 420, 30)), ("row", "Rename", (300, 230, 420, 30))]
    assert cc.box_open(page_with(*as_read), TODAY) is True  # a list box in a real browser: its options read as rows
    menu = [("menu", "", (300, 200, 200, 120)), ("menuitem", "Delete", (300, 200, 200, 30)), ("menuitem", "Rename", (300, 230, 200, 30))]
    assert cc.box_open(page_with(*menu), TODAY) is True
    assert cc.box_open(page_with(("list", "", (300, 100, 900, 800)), ("listitem", "a chat", (300, 100, 900, 60))), TODAY) is False  # the page's own
    views = [("menu", "", (300, 200, 160, 130)), *[("menuitem", name, (300, 200 + 30 * n, 160, 30)) for n, name in enumerate(("Day", "Work week", "Week", "Month"))]]
    found = cc.box_found(page_with(*views), TODAY)  # the calendar's own list of its views: a look opens it and picks from it
    assert found["held"] is False and found["why_not"] == "the calendar's own list of views" and found["covers"]["other"] == 1, found


def test_what_a_page_simply_ends_with_is_no_box():
    ok = ("button", "OK", (310, 250, 60, 30))
    assert cc.box_open(page_with(SAID, ok, under=False), TODAY) is False  # it lies over nothing: the page's own last lines
    found = cc.box_found(page_with(SAID, ok, under=False), TODAY)
    assert found["shape"] == "answers" and found["why_not"] == "covers nothing" and found["rule_of_25_dec"] is True, found
    touched = page_with(SAID, ok, under=False)  # a line of the page that the box only touches (3 px) is not under it
    touched.items.insert(4, Element(6, "link", "a line of the page", screen_rect=(310, 277, 200, 20)))
    assert cc.box_found(touched, TODAY)["covers"]["other"] == 0 and cc.box_open(touched, TODAY) is False
    held = cc.box_found(page_with(SAID, ok), TODAY)
    assert held["held"] is True and held["covers"] == {"events": 0, "calendar_controls": 0, "other": 1} and held["children"] == {"button": 1, "text": 1}
    assert cc.box_open(page_with(ok), TODAY) is False  # a button, and no text above it
    far = ("text", "a heading", (310, 20, 300, 20))
    assert cc.box_open(page_with(far, ("button", "OK", (310, 600, 60, 30))), TODAY) is False  # its text is far above
    entry = ("button", "dummy event, 7:00 PM to 8:00 PM", (310, 250, 200, 30))
    assert cc.box_open(page_with(SAID, entry), TODAY) is False  # an event of the calendar
    nav = ("button", "Go to next week January 4, 2027", (310, 250, 30, 30))
    assert cc.box_open(page_with(SAID, nav), TODAY) is False and cc.box_open(page_with(SAID, ("button", "Week", (310, 250, 60, 30))), TODAY) is False
    more = ("button", "+2 more events", (310, 250, 80, 24))
    assert cc.box_open(page_with(SAID, more), TODAY) is False
    many = [("button", f"Option {n}", (310 + 70 * n, 250, 60, 30)) for n in range(5)]
    assert cc.box_open(page_with(SAID, *many), TODAY) is False  # a bar of buttons, not a question
    long_one = ("button", "Send the invitation to everyone in this channel now", (310, 250, 300, 30))
    assert cc.box_open(page_with(SAID, long_one), TODAY) is False


def test_the_calendars_own_pages_hold_no_look():
    for window in (Window([MADE], hwnd=5, kind="fields"), Window([MADE], hwnd=5, kind="fields", showing=False),
                   Window([OTHER, MADE], hwnd=5, kind="button", folds=True, heads=True, view_list=True),
                   Window([MADE], hwnd=5, kind="fields", view="month", at=DAY)):
        page = App(window).page(5)
        assert cc.box_open(page, TODAY) is False and not cc.question_open(page)


@pytest.mark.parametrize("names", [("OK",), ("Rester", "Quitter"), ("Cancel", "Reschedule")], ids=str)
@pytest.mark.parametrize("showing", [True, False], ids=["on the calendar", "on the chat"])
def test_a_look_presses_nothing_behind_a_box(names, showing):
    # on the chat: over a link of the page; on the calendar: over its next and previous
    window = Window([MADE], hwnd=5, kind="fields", showing=showing, extra=[("link", "a link of the page", (330, 240, 200, 24))])
    boxed(window, over_the_toolbar(*names) if showing else
          [SAID, *[("button", name, (310 + 130 * n, 250, 120, 30)) for n, name in enumerate(names)]])
    got = cc.look(strict(App(window)), 5, TITLE, DAY, "19:00", today=TODAY)
    assert window.pressed == [] and got.state == "unknown" and got.facts["held"] == "box", (window.pressed, got)
    assert got.facts["box"].startswith("answers ") and ("controls 0" not in got.facts["box"] if showing else "other 1" in got.facts["box"]), got.facts["box"]
    assert "a message or a list is open over the page there" in got.why and "presses nothing behind it" in got.why


# =========================================================================== the Calendar control, and next and previous


def test_a_tab_of_a_channel_called_calendar_is_not_pressed():
    """The bar's own button is not listed (it is in the bar's overflow), and a channel has a tab of that name."""
    window = Window([MADE], hwnd=5, kind="fields", showing=False)
    page = window.page

    def channel(hwnd=0, page_only=False):
        out = page(hwnd, page_only)
        out.items = [i for i in out.items if i.name != "Calendar"]
        out.items += [Element(7001, "tab", "Posts", screen_rect=(420, 60, 70, 32), ref=(window, "posts")),
                      Element(7002, "tab", "Calendar", screen_rect=(500, 60, 90, 32), ref=(window, "channel tab"))]
        return out

    window.page = channel
    got = cc.look(strict(App(window)), 5, TITLE, DAY, "19:00", today=TODAY)
    assert window.pressed == [] and got.state == "unknown" and got.facts["press_held"] == "place", (window.pressed, got)
    assert "not where the app's own Calendar button is" in got.why, got.why


def test_a_control_whose_id_only_has_teams_calendar_id_in_it_is_not_the_calendar_button():
    window = Window([MADE], hwnd=5, kind="fields", showing=False)
    page = window.page

    def menu(hwnd=0, page_only=False):
        out = page(hwnd, page_only)
        out.items = [i for i in out.items if i.name != "Calendar"]
        out.items.append(Element(7003, "menuitem", "Uninstall", screen_rect=(700, 400, 120, 30),
                                 automation_id=f"menu-{cc._CALENDAR_ID}-uninstall", ref=(window, "uninstall")))
        return out

    window.page = menu
    got = cc.look(strict(App(window)), 5, TITLE, DAY, "19:00", today=TODAY)
    assert window.pressed == [] and got.state == "unknown" and got.facts["calendar_button"] is False, (window.pressed, got)


def test_a_next_week_of_a_card_above_the_days_is_not_pressed():
    """The calendar's own next and previous are a pair. One that stands alone above the days is a card's."""
    window = Window([MADE], hwnd=5, kind="fields")
    page = window.page

    def card(hwnd=0, page_only=False):
        out = page(hwnd, page_only)
        out.items = [i for i in out.items if cc._nav(i, TODAY) is None]  # the toolbar's own pair is not listed
        out.items.append(Element(7004, "button", "Next week", screen_rect=(600, 40, 80, 30), ref=(window, "card next")))
        return out

    window.page = card
    got = cc.look(strict(App(window)), 5, TITLE, DAY, "19:00", today=TODAY)
    assert window.pressed == [] and got.state == "unknown", (window.pressed, got)


# =========================================================================== Teams' own link


def test_the_link_is_handed_once_in_a_request(monkeypatch):
    """A Teams that shows no calendar for it is not handed it again by the next look of the same request."""
    window = Window([MADE], hwnd=5, kind="fields", showing=False, dead_calendar=True)
    sent = []
    app = strict(teams_app(monkeypatch, window, sent))
    monkeypatch.setattr(cc, "_WORKED", {})
    with cc.request("make it"):
        first = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
        cc._WORKED.clear()  # even where nothing was remembered of it
        second = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert len(sent) == 1 and first.facts["calendar_link"] == "same" and second.facts["calendar_link"] == "handed before"
    cc._WORKED.clear()
    with cc.request("another one"):
        cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert len(sent) == 2


def test_the_link_is_not_handed_while_teams_has_another_window_open(monkeypatch):
    """A meeting or a call: what Teams does with a link then is not known, and a call is not to be disturbed."""
    window = Window([MADE], hwnd=5, kind="fields", showing=False, takes_calendar_link=True)
    sent = []
    app = strict(teams_app(monkeypatch, window, sent))
    monkeypatch.setattr(cc, "_WORKED", {})
    looker = cc._Looker(app, 5, TITLE, DAY, "19:00", page_only=False, seconds=6.0, fresh=False, today=TODAY, stop=None)
    assert looker.read()
    monkeypatch.setattr(cc, "APP_WINDOWS", lambda hwnd: frozenset({(77, False)}))  # there when the look began: it holds nothing
    looker.windows_were = frozenset({77})
    assert looker.modal() == "" and looker.by_link() is False and sent == [] and looker.facts["calendar_link"] == "another window"


def test_a_message_that_teams_shows_for_the_link_ends_the_look_and_is_told_as_voxlings_doing(monkeypatch):
    """The third review: Teams answered the link with an error dialog, and the look said "a dialog is open in that
    window" as if it had been there before."""
    window = Window([MADE], hwnd=5, kind="fields", showing=False)
    sent = []
    app = strict(teams_app(monkeypatch, window, sent))
    monkeypatch.setattr(cc, "_WORKED", {})
    app.dialogs = lambda hwnd, page_only=False: [(300, 200, 500, 300)] if sent else []
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert len(sent) == 1 and window.pressed == [] and got.state == "unknown", (sent, window.pressed, got)
    assert got.facts["calendar_link"] == "a message" and got.facts["held"] == "after the link, dialog", got.facts
    assert "Teams showed a message when Voxling asked for its calendar with Teams' own link" in got.why, got.why
    assert "a dialog is open in that window" not in got.why


# =========================================================================== the real Teams calendar, with nothing open
#
# 25 Dec 2026, 04:03, the real Teams app on 5533ea3: the Calendar view showed, with no form, no dialog and no menu open,
# and the look was held ("a message or a list is open over the page there"): nothing was made. The page has, besides
# its buttons and groups, one menu with one menu item, one combo box, one link and three documents, as in every run
# before. Which of them the rule took for an open box is not known (the probe says it from now on); the rule had held
# for whatever the page ends with whenever something listed before it is drawn below it.


def real_like(window, tail, where="end"):
    """The stand-in's calendar with what the real page has and nothing open: three documents, a combo box and a link
    of the toolbar, and ``tail`` at the page's end (what the real page ends with is not known: each guess is a test)."""
    page = window.page

    def with_it(hwnd=0, page_only=False):
        out = page(hwnd, page_only)
        own = [("document", "", (0, 0, 1200, 1000)), ("document", "", (60, 0, 1140, 1000)), ("document", "", (100, 100, 1000, 900)),
               ("combobox", "Search", (400, 0, 300, 28)), ("link", "Skip to main content", (0, 0, 120, 20))]
        made = [Element(9000 + n, role, name, rect=rect, screen_rect=rect, ref=(window, f"own {n}"))
                for n, (role, name, rect) in enumerate(own + list(tail))]
        out.items = out.items + made if where == "end" else made + out.items
        return out

    window.page = with_it


REAL_TAILS = {
    # a menu bar of one item in the title bar (top right): the likeliest
    "a menu of one item in the title bar": [("menu", "", (1040, 0, 60, 32)), ("menuitem", "Settings and more", (1040, 0, 60, 32))],
    # ... in the calendar's own toolbar, beside its buttons
    "a menu of one item in the toolbar": [("menu", "", (840, 5, 40, 30)), ("menuitem", "More options", (840, 5, 40, 30))],
    # ... whose own box is large and lies across the days (a container that is as large as what it belongs to)
    "a menu of one item as large as the days": [("menu", "", (100, 100, 600, 500)), ("menuitem", "More options", (640, 104, 40, 30))],
    # a line of text and a button under it, in the page's own flow (a notice at the top of the page)
    "a notice with one button above the days": [("text", "You are viewing your work week.", (700, 40, 300, 18)), ("button", "Got it", (700, 62, 80, 30))],
    # the title bar's own buttons
    "the title bar's buttons": [("text", "Calendar", (500, 0, 80, 20)), ("button", "Minimize", (1050, 0, 40, 30)), ("button", "Maximize", (1090, 0, 40, 30)),
                                ("button", "Close", (1130, 0, 40, 30))],
    # an event that is a group with a line and a button of its own inside it (the real page has one event that is a group)
    "an event's own line and button": [("group", "Standup, 7:00 PM to 8:00 PM, Friday, January 1, 2027", (300, 300, 140, 100)),
                                       ("text", "Starts in 5 minutes", (310, 310, 120, 16)), ("button", "Join", (310, 332, 60, 24))],
    # a line and a button under it that lie over nothing of the calendar's own but over a picture and a plain line
    "a notice over a picture": [("image", "", (640, 30, 200, 40)), ("link", "Help", (0, 30, 40, 16)),
                                ("text", "You are viewing your work week.", (700, 40, 300, 18)),
                                ("button", "Got it", (700, 62, 80, 30))],
    # the toolbar's combo box with its list of one, as the page has them when nothing is open
    "a list of one row beside the calendar": [("list", "", (0, 400, 60, 50)), ("row", "Apps", (0, 400, 60, 50))],
}


def test_a_box_over_another_control_of_the_toolbar_holds_the_look():
    """Not next or previous, but in their row: the calendar's "Today"."""
    window = Window([MADE], hwnd=5, kind="fields", showing=False)
    cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY)  # the calendar shows now, a week from the day
    window.at, window.pressed[:] = TODAY, []
    boxed(window, [("text", "Your changes will be lost.", (40, 6, 110, 12)), ("button", "OK", (40, 20, 110, 30))])
    app = strict(App(window))
    found = cc.box_found(app.page(5), TODAY)
    assert found["held"] is True and found["covers"] == {"events": 0, "calendar_controls": 1, "other": 0}, found
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert window.pressed == [] and got.facts["held"] == "box", (window.pressed, got)


def test_on_a_calendar_only_its_own_things_count_as_covered():
    """A notice of the page with a link of its own that it overlaps, in a free corner: on a calendar that holds nothing
    (the days and the toolbar are what a box must lie over there); on another view any line of the page counts."""
    notice = [("link", "Learn more", (760, 66, 120, 20)), ("text", "You are viewing your work week.", (700, 40, 300, 18)),
              ("button", "Got it", (700, 62, 80, 30))]
    on_calendar, elsewhere = Window([MADE], hwnd=5, kind="fields"), Window([MADE], hwnd=5, kind="fields", showing=False)
    for window in (on_calendar, elsewhere):
        boxed(window, notice)
    found = cc.box_found(App(on_calendar).page(5), TODAY)
    assert found["held"] is False and found["covers"] == {"events": 0, "calendar_controls": 0, "other": 1}, found
    assert cc.box_found(App(elsewhere).page(5), TODAY)["held"] is True


def test_a_box_beside_the_calendars_own_things_holds_no_look():
    """The shape alone is not enough: the same message in a free corner of the page lies over nothing."""
    window = Window([MADE], hwnd=5, kind="fields")
    boxed(window, [("text", "Your changes will be lost.", (800, 40, 300, 18)), ("button", "OK", (800, 62, 80, 30))])
    app = strict(App(window))
    found = cc.box_found(app.page(5), TODAY)
    assert found["held"] is False and found["why_not"] == "covers nothing of the calendar" and found["rule_of_25_dec"] is True, found
    assert found["against_the_days"] == "above" and found["against_the_toolbar"] == "below", found
    assert cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY).state == "found"


@pytest.mark.parametrize("what", list(REAL_TAILS))
@pytest.mark.parametrize("showing", [True, False], ids=["on the calendar", "on another view"])
def test_what_the_real_teams_page_has_with_nothing_open_holds_no_look(what, showing):
    window = Window([MADE], hwnd=5, kind="fields", showing=showing)
    real_like(window, REAL_TAILS[what])
    app = strict(App(window))
    assert cc.box_open(app.page(5), TODAY) is False, what
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "found" and "held" not in got.facts, (what, got)
