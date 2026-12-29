"""A new event in Teams works the first time, in the Teams the user has in front, and says quickly how it ended.

24 Dec 2026, four things in one morning (from the app's log, which holds no titles):

1. "On my Teams calendar", said with the Teams calendar open in a browser tab, in front: the form opened in the Teams
   app, because a named calendar won over the window in front.
2. "No, on this calendar that's open in the browser": a NEW tab opened with Teams' "new meeting" link, which is Teams'
   launcher page in a browser, and the user was told to press Save.
3. With the Teams app in front, not on its Calendar view: the form was read right and saved, then five looks of eight
   seconds each pressed the Calendar button, waited, and said "its Calendar view could not be opened": 58.6 seconds.
4. Before that, one reading of the Teams window ran out of time with no control in it, which was "no Save button".

Stand-ins only (``teams_page.py`` and the ones below): nothing of the user's Teams, browser or calendar is touched. The
same against a real browser's accessibility tree: ``tests/test_teams_calendar_real.py``.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.google_page import day_text
from tests.teams_page import LABELS, TeamsApp, TeamsWindow
from tests.test_calendar_check import WORDS, at, clicks_on  # noqa: F401
from tests.test_calendar_events import zone
from voxling.core.config import Settings
from voxling.core.types import Element
from voxling.skills import browsers, events, office, teams_guests
from voxling.skills import calendar_change as ch
from voxling.skills import calendar_check as cc
from voxling.skills import event_form as ef
from voxling.skills.base import load_all
from voxling.skills.runner import DraftTracker, SkillRunner

NOW = datetime(2026, 12, 24, 8, 59)  # a Thursday
TODAY = NOW.date()
START = datetime(2027, 1, 1, 19, 0)  # the Friday of the week after
DAY = START.date()
TITLE = "dummy event"
MADE = at(DAY, "19:00", "20:00")
WHEN = "Friday 1 January at 7 pm"
SAID = "Create a new event for Friday the 1st of January at 7 pm on my Teams calendar and name it dummy event"
CHROME = browsers.Browser("chrome", "Google Chrome", r"C:\Browsers\chrome.exe")
LAUNCHER = "https://teams.microsoft.com/dl/launcher/launcher.html?url=%2F_%23%2Fl%2Fmeeting%2Fnew&type=meeting"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    for module, values in ((ef, {"GAP_S": 0.001, "STEADY_S": 0.02, "SET_S": 2.0, "STRAY_S": 1.0, "READ_S": 0.3, "LOOK_S": 2.0,
                                 "SPARE_S": 0.05, "NEW_FORM_S": 0.3, "LOAD_S": 0.5, "WEB_SAVE_S": 0.3, "BEFORE_S": 0.5,
                                 "AGAIN_S": 1.0}),
                           (ch, {"GAP_S": 0.001, "OPEN_S": 0.05, "FORM_S": 0.2, "FILL_S": 0.03, "ACT_S": 1.0, "GONE_S": 0.2}),
                           (cc, {"SETTLE_S": 0.02, "FRESH_S": 0.05, "MOVE_S": 0.1, "OPEN_S": 0.1, "READ_GAP_S": 0.001,
                                 "WAY_S": 0.1, "TIDY_S": 2.0, "_WORKED": {}, "_KEPT": {}, "APP_OF": lambda hwnd: "ms-teams.exe",
                                 "LINK_S": 0.05, "POINT_S": 0.0, "APP_WINDOWS": lambda hwnd: frozenset(),
                                 "LATE_S": 0.1, "OWN_WAY_S": 0.05, "GAP_KEY_S": 0.0}),
                           (events, {"TEAMS_FORM_WAIT_S": 0.2, "TEAMS_SAVE_WAIT_S": 0.2, "NOW": lambda: NOW,
                                     "TEAMS_APPS": lambda: events.TeamsApps()})):
        for name, value in values.items():
            monkeypatch.setattr(module, name, value, raising=False)
    monkeypatch.setattr(office, "OUTLOOK_DESKTOP", lambda: False)
    monkeypatch.setattr(events, "ZONE", lambda: zone("Asia/Riyadh"))


class Ticks:
    """A clock that moves only when the code waits or reads the window: how busy this PC is takes none of a look's
    time."""

    def __init__(self) -> None:
        # From this computer's own clock: a whole job's limit is set by it (``events``), and on one that has only just
        # started, as GitHub's Macs have, 1000 was after that limit before the job began.
        self.now = time.monotonic()

    def monotonic(self) -> float:
        return self.now

    def perf_counter(self) -> float:
        self.now += 0.0001  # ``cc._pause`` spins on this one
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def on_ticks(monkeypatch) -> Ticks:
    """The look, the form and this stand-in window all go by one ``Ticks``. A test module with waits of its own puts it
    in its ``time`` as well. For a look asked for directly: a whole job waits on threads, which this clock does not
    move."""
    ticks = Ticks()
    for module in (cc, ef):
        monkeypatch.setattr(module, "time", ticks)
    monkeypatch.setitem(globals(), "time", ticks)

    def wait(looker, seconds):
        if looker.stop is not None and looker.stop.is_set():
            raise cc._Stopped
        ticks.sleep(seconds)

    monkeypatch.setattr(cc._Looker, "wait", wait)
    return ticks


class Window(TeamsWindow):
    """Teams' window, or its page in a browser tab. ``dead_calendar``: the Calendar button takes the press and nothing
    happens; ``new_button``: the calendar's own button for a new event ("" = none); ``read_s``: how long one reading takes;
    ``launcher``: the tab shows Teams' launcher page first; ``sign_in``: or its sign-in page; ``closes_after``: the form
    closes so many seconds after Save was pressed (Teams saving slowly); ``fill_s``: how long filling in one field takes;
    ``save_keeps``: Save leaves a form open that reads differently (the event is not stored).

    As the real Teams was on 24 Dec 2026, in the first check against it: ``cut_form``: with the form open, the window's
    controls only come in part and without the form (nine readings out of nine in the Teams app); ``save_role``,
    ``save_name``: what the form's Save is (its fields read right in a browser, and no button called Save was there);
    ``unnamed_save``: its Save has no name of its own, so the page lists only the text inside it; ``save_after``: its
    Save shows so many seconds after its fields; ``two_saves``: a second Save in view; ``unnamed_title``: the page does
    not list the title field (the form shows in the window's controls only).

    As it was in the second check against it, the same day: ``dead_calendar`` with ``click_opens``: the Calendar button
    takes the press of UI Automation and nothing happens, and a click in the window opens the view; ``dead_moves``: the
    same of next and previous; ``settles``: so many readings after the form closed the window is still drawing, each
    one different from the last.

    As it was in the third check against it: ``shows_on_load``: a saved event shows on its week only when that week
    has been drawn so many times since Save (2: not when the calendar first goes there, and once it has been left and
    come back to); ``shows_after_today``: only once the calendar has shown today's week since Save (an event that takes
    its time). ``more_at``: where a "+1 more" is that hides no event of the day (the real Teams had such a name in
    every week): "above" the hours, at the "side" of them, in an "event"'s own box, under an "other day"'s heading; or
    on the "day" itself. ``heads``: the days have headings. ``folds``: in a week, of events of one day at one time only
    the first shows, with a "+1 more" beside it; the Day view shows them all. ``view_list``: the views are in a list
    that a button named for the view showing opens; ``dead_views``: which takes the press and opens nothing, as a
    button that opens a list does in a real browser, and opens for a click.

    As it was in the fourth check against it: ``shows_after_s``: a saved event shows so many seconds after Save,
    whatever is pressed meanwhile (it was not on its week for ten seconds)."""

    def __init__(self, entries=(), *, dead_calendar=False, new_button="New event", read_s=0.0, url="https://teams.microsoft.com/v2/",
                 closes_after=0.0, fill_s=0.0, save_keeps=False, cut_form=False, save_role="button", save_name="",
                 unnamed_save=False, save_after=0.0, two_saves=False, unnamed_title=False, click_opens=False,
                 dead_moves=False, settles=0, shows_on_load=0, shows_after_today=False, more_at="", heads=False,
                 folds=False, view_list=False, dead_views=False, shows_after_s=0.0, **kw):
        kw = {"at": TODAY, **kw}
        super().__init__(entries, **kw)
        self.shows_on_load, self.shows_after_today, self.more_at, self.heads = shows_on_load, shows_after_today, more_at, heads
        self.folds, self.view_list, self.list_open, self.dead_views = folds, view_list, False, dead_views
        self.held: tuple | None = None  # the saved event, while the calendar does not show it yet
        self.loads = 0  # how often its week was drawn since Save
        self.shows_after_s, self.stored_at = shows_after_s, 0.0
        self.dead_calendar, self.new_button, self.read_s, self.url = dead_calendar, new_button, read_s, url
        self.closes_after, self.fill_s, self.save_keeps = closes_after, fill_s, save_keeps
        self.cut_form, self.save_role, self.save_name, self.unnamed_save = cut_form, save_role, save_name, unnamed_save
        self.save_after, self.two_saves, self.unnamed_title = save_after, two_saves, unnamed_title
        self.cut_now, self.opened = False, 0.0
        self.click_opens, self.dead_moves, self.settles, self.drawing = click_opens, dead_moves, settles, 0
        self.clicked: list[str] = []
        self.closing: float | None = None
        self.launcher = self.sign_in = False
        self.waiting: str | None = None  # a link whose form shows once the launcher page is left

    def _tick(self):
        if self.closing is not None and time.monotonic() >= self.closing and self.new is not None:
            self.closing = None
            self._store()
        if self.held is not None and self.shows_after_s and time.monotonic() >= self.stored_at + self.shows_after_s:
            self.held = None

    def put(self, *a, **k):
        self.opened = time.monotonic()
        return super().put(*a, **k)

    def _store(self):
        super()._store()
        self.drawing = self.settles
        if self.shows_on_load or self.shows_after_today or self.shows_after_s:
            self.held, self.loads = self.entries[-1], int(self._week(self.at) == self._week(self.entries[-1][1]))
            self.stored_at = time.monotonic()

    @staticmethod
    def _week(day):
        return day - timedelta(days=day.weekday())

    def _turned(self) -> None:
        """The calendar shows other days now."""
        if self.held is None:
            return
        if self._week(self.at) == self._week(self.held[1]):
            self.loads += 1
        if (self.shows_on_load and self.loads >= self.shows_on_load) or (
                self.shows_after_today and self._week(self.at) == self._week(TODAY)):
            self.held = None

    def _folded(self) -> dict:
        """{the event that shows: the ones of its day behind it}, in a view of more days than one."""
        out: dict = {}
        if not self.folds or self.view == "day":
            return out
        for e in self.entries:
            front = next((k for k in out if k[1] == e[1] and k[2] < e[3] and e[2] < k[3]), None)
            out.setdefault(front if front is not None else e, [])
            if front is not None:
                out[front].append(e)
        return {k: v for k, v in out.items() if v}

    def _more(self, out) -> None:
        """What the calendar has besides its events: headings of its days, "+1 more", its list of views."""
        days = {"day": 1, "week": 7, "work week": 5, "month": 31}[self.view]
        first, width = self.first(), 1000 // min(days, 7)

        def add(role, name, rect, ref="", hours=False):
            e = Element(len(out.items) + 4000, role, name, rect=rect, screen_rect=rect, ref=(self, ref or name))
            out.items.append(e)
            if hours and not 100 <= rect[1] < 1000:  # among the hours, and scrolled out of view
                out.offscreen.add(e.n)

        def column(day) -> int:
            return 100 + (day - first).days * width

        if self.heads and self.view != "month":
            for i in range(days):
                add("text", day_text(first + timedelta(days=i), "dddd, MMMM d, yyyy", "en"), (100 + i * width, 62, width - 5, 16))
        for front, behind in self._folded().items():
            if 0 <= (front[1] - first).days < days:
                add("button", f"+{len(behind)} more", (column(front[1]) + 4, 100 + front[2] * 100 // 60 - self.top + 52, 60, 16),
                    hours=True)
        if self.more_at and 0 <= (DAY - first).days < days:
            boxes = [i.screen_rect for i in out.items if cc.is_entry(i)]
            other = column(DAY) + width if (DAY - first).days + 1 < days else column(DAY) - width
            box = boxes[0] if boxes else (0, 0, 0, 0)  # "event": in the first event's own box
            add("button", "+1 more", {"above": (column(DAY) + 4, 82, 60, 14), "side": (20, 300, 50, 16),
                                       "event": (box[0] + 4, box[1] + 4, 30, 12),
                                       "other day": (other + 4, 400, 60, 16), "day": (column(DAY) + 4, 400, 60, 16)}[self.more_at],
                hours=self.more_at == "event")
        if self.view_list:
            unit = WORDS[self.lang][4][self.view]
            add("button", unit.capitalize(), (700, 5, 60, 30), "views")
            if self.list_open:
                for i, name in enumerate(("Day", "Work week", "Week", "Month")):
                    add("menuitem", name, (700, 40 + i * 30, 100, 28), "view " + name)

    def _moves(self, item) -> bool:
        _cal, nxt, prv = WORDS[self.lang][:3]
        return item.name.startswith((nxt.split("{")[0], prv.split("{")[0]))

    def click(self, hwnd, item):
        """A click sent to the window at the control's place: what a click by hand does there."""
        assert self.new is None, "nothing is clicked while a form is open"
        ref = item.ref[1] if isinstance(item.ref, tuple) else ""
        views = ref == "views" or item.name in ("Day", "Work week", "Week", "Month")
        assert item.name == WORDS[self.lang][0] or self._moves(item) or views, \
            "only the Calendar button, next, previous and the calendar's views are clicked"
        self.clicked.append("views" if ref == "views" else item.name)
        if item.name == WORDS[self.lang][0]:
            self.showing = self.showing or self.click_opens
            return True
        was, self.dead_moves, views_were, self.dead_views = self.dead_moves, False, self.dead_views, False
        try:
            return bool(self.press(item))
        finally:
            self.dead_moves, self.dead_views = was, views_were
            self.pressed.pop()  # it was clicked, not pressed

    def _form(self):
        rows = super()._form()
        role, name, value, rect, ref = rows[-1]  # its Save, or its Send
        if self.guests_in:
            return rows
        if self.save_after and time.monotonic() < self.opened + self.save_after:
            return rows[:-1]
        rows[-1] = (self.save_role, self.save_name or name, value, rect, ref)
        if self.two_saves:
            rows.append((self.save_role, self.save_name or name, value, (700, 500, 80, 32), "another Save"))
        return rows

    def page(self, hwnd=0, page_only=False):
        self._tick()
        if self.read_s:
            time.sleep(self.read_s)
        if self.launcher or self.sign_in:
            from voxling.win.uia import PageItems

            out = PageItems()
            name = "Use the web app instead" if self.launcher else "Sign in"
            out.items = [Element(1, "text", "Join conversation" if self.launcher else "Pick an account", screen_rect=(100, 100, 300, 30)),
                         Element(2, "button", name, screen_rect=(100, 200, 200, 40), ref=(self, "web app"))]
            out.url = LAUNCHER if self.launcher else "https://login.microsoftonline.com/common/oauth2/authorize"
            return out
        every = self.entries
        hidden = [e for behind in self._folded().values() for e in behind] + ([self.held] if self.held is not None else [])
        self.entries = [e for e in every if not any(e is h for h in hidden)]
        try:
            out = super().page(hwnd, page_only)
        finally:
            self.entries = every
        if self.new is not None:
            title = LABELS[self.lang][0]
            if self.unnamed_title:
                out.items = [i for i in out.items if i.name != title]
            for i in out.items:
                if self.unnamed_save and i.ref[1] == "Save":
                    i.role = "text"  # the control has no name of its own: the page lists the text inside it
        if self.new is None and self.showing and self.new_button and not out.error:
            out.items.append(Element(len(out.items) + 2000, "button", self.new_button, rect=(260, 5, 120, 30),
                                     screen_rect=(260, 5, 120, 30), ref=(self, "new event")))
        if self.new is None and self.showing and not out.error and not self.form:
            self._more(out)
        if self.new is None and self.drawing > 0 and not out.error:  # still drawing: fewer of these with every reading
            out.items += [Element(3000 + i, "text", f"row {i}", screen_rect=(100, 300 + i, 200, 1), ref=(self, "row"))
                          for i in range(self.drawing * 40)]
            self.drawing -= 1
        out.url = self.url
        return out

    def fields(self, hwnd):
        self._tick()
        if self.read_s:
            time.sleep(self.read_s)
        self.cut_now = bool(self.cut_form and self.new is not None)
        if self.cut_now:  # the reading ran out of time before it came to the form
            return [Element(i, role, name, rect=r, screen_rect=r, ref=(self, ref))
                    for i, (role, name, _v, r, ref) in enumerate(self._behind(), 1)]
        return [] if self.launcher or self.sign_in else super().fields(hwnd)

    def press(self, item):
        _window, ref = item.ref
        if ref == "another Save":
            raise AssertionError("with two Save controls in view, neither may be pressed")
        if ref == "Save":
            assert item.role in ("button", "menuitem"), "a bare text can't be pressed"
        if self.new is not None and ref == "Save" and (self.closes_after or self.save_keeps):
            self.pressed.append("Save")
            if self.save_keeps:
                self.new["a"] += 5  # Teams changed what the form shows, and kept it open
            else:
                self.closing = time.monotonic() + self.closes_after
            return True
        if ref == "web app":
            self.pressed.append("web app")
            if self.launcher:
                self.launcher = False
                self.link(self.waiting)
            return True
        if self.new is None and ref == "new event":
            self.pressed.append("new event")
            self.put("", TODAY, 9 * 60 + 30, 10 * 60)  # as Teams opens it: no title, today, half an hour
            return True
        if self.new is None and self.dead_calendar and item.name == WORDS[self.lang][0]:
            self.pressed.append(item.name)
            return True
        if self.new is None and self.dead_moves and self._moves(item):
            self.pressed.append(item.name)
            return True
        if ref == "views":
            self.pressed.append("views")
            self.list_open = self.list_open != (not self.dead_views)  # one that is dead takes the press and stays shut
            return True
        if isinstance(ref, str) and ref.startswith("view "):
            self.list_open = False
        was = self.at, self.view
        try:
            return super().press(item)
        finally:
            if (self.at, self.view) != was:
                self._turned()

    def fill(self, item, text):
        if self.fill_s:
            time.sleep(self.fill_s)
        ref = item.ref[1] if isinstance(item.ref, tuple) else item.ref
        if self.new is not None and ref == "title":
            self.new["title"] = text
        elif self.new is not None and ref == "b":
            from tests.test_calendar_check import clock

            self.new["b"] = next(m for m in range(1440) if clock(m, self.lang).replace(" ", "") == text.replace(" ", ""))
        else:
            super().fill(item, text)


class App(TeamsApp):
    """Teams (the app or a browser with its page) and the hands. ``partial``: so many readings of a window's controls come
    back in part, with nothing in them, as UI Automation gives them when it runs out of time."""

    def __init__(self, *windows, browser="", **kw):
        super().__init__(*windows, **kw)
        self.browser, self.partial, self.partials = browser, 0, 0
        self.last_stats: dict = {}
        self.launched: list[str] = []
        self.opens_launcher = self.opens_sign_in = False
        self.fronted = 0
        self.read: list[int] = []  # the windows whose page was read, in order

    def page(self, hwnd=0, page_only=False):
        self.read.append(hwnd)
        return super().page(hwnd, page_only)

    def list(self):
        if self.browser:
            return [SimpleNamespace(hwnd=w.hwnd, app=self.browser, title="Calendar | Microsoft Teams - Google Chrome", own=False)
                    for w in self.windows]
        return super().list()

    def fields(self, hwnd):
        if self.partial:
            self.partial -= 1
            self.partials += 1
            self.last_stats = {"partial": "time", "truncated": True, "elements": 0}
            return []
        out = super().fields(hwnd)
        cut = getattr(self.of(hwnd), "cut_now", False)
        self.last_stats = {"partial": "time" if cut else "", "truncated": cut}
        self.partials += bool(cut)
        return out

    def front(self, hwnd):
        self.fronted += 1
        return True

    def click(self, hwnd, item):
        return item.ref[0].click(hwnd, item)

    def launch(self, _browser, url):
        """A link opened in the browser: a new tab, in front, which is all the window shows then."""
        self.launched.append(url)
        tab = Window(self.windows[0].entries if self.windows else (), hwnd=7, kind="fields")
        tab.entries = self.windows[0].entries if self.windows else tab.entries  # one calendar behind every tab
        if self.opens_sign_in:
            tab.sign_in = True
        elif self.opens_launcher or "/v2/#/l/meeting/new" not in url:
            tab.launcher, tab.waiting = True, url.replace("/v2/#/l/", "/l/")
        else:
            tab.link(url.replace("/v2/#/l/", "/l/"))
        self.windows.insert(0, tab)
        self.browser = self.browser or "chrome"
        return True, "Opened"


class Desk:
    """One conversation. ``front``: the window in front (the first of the app's own when left out)."""

    def __init__(self, app: App, monkeypatch, *, front=None, others=()) -> None:
        self.app, self.asked, self.opened_in_teams = app, [], []
        monkeypatch.setattr(ch, "HANDS", lambda: app)
        monkeypatch.setattr(teams_guests, "HANDS", lambda: app)
        monkeypatch.setattr(cc, "READER", lambda: app)
        monkeypatch.setattr(events.browsers, "WINDOWS", lambda: [*app.list(), *others])
        monkeypatch.setattr(events, "FRONT", lambda: front or app.list()[0])
        monkeypatch.setattr(events, "TEAMS_APPS", lambda: events.TeamsApps(new_progid="AppX" + "a" * 32))
        monkeypatch.setattr(events, "OPEN_IN_TEAMS", self._open)
        monkeypatch.setattr(events.browsers, "INSTALLED", lambda: [CHROME])
        monkeypatch.setattr(events.browsers, "DEFAULT", lambda: "chrome")
        monkeypatch.setattr(events.browsers, "LAUNCH", app.launch)
        load_all()
        self.runner = SkillRunner(Settings())

    def _open(self, uri, progid):
        if "/l/entity/" not in uri:  # the Calendar's own link is counted by the window it went to
            self.opened_in_teams.append(uri)
        return self.app.open_link(uri, progid)

    def call(self, name, words, **args):
        async def confirm(request):
            self.asked.append(request)
            # A question with a guest card: the user presses Yes on the card, the one thing that approves guests since
            # the guests-by-name work (``core.guest_card``); the answer alone invites nobody and opens no form.
            from voxling.core import guest_card

            card = guest_card.of(request)
            if card is not None:
                guest_card.press(str(card["token"]))
            return True

        self.runner.drafts = DraftTracker(words)
        return asyncio.run(self.runner.call(name, args, mode="background", confirm=confirm))

    def say(self, words=SAID, **args):
        return self.call(events.NAME, words, **{"title": TITLE, "when": WHEN, "action": "make", **args})

    def check(self, words="Go to the calendar and verify it", **args):
        return self.call(cc.NAME, words, **args)


def looks(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("calendar look:")]


def chrome(title="Calendar | Microsoft Teams - Google Chrome", hwnd=9):
    return SimpleNamespace(hwnd=hwnd, app="chrome", title=title, own=False)


TEAMS = SimpleNamespace(hwnd=5, app="ms-teams", title="Calendar | Microsoft Teams", own=False)


# =========================================================================== 1. which Teams


@pytest.mark.parametrize("asked,front,words,want", [
    ("teams", chrome(), SAID, "teams_web"),  # 24 Dec 2026
    ("teams", chrome(), "put it in the Teams app, not the browser one", "teams"),
    ("teams", chrome(), "create an event in my Teams desktop app", "teams"),
    ("teams", chrome(), "أنشئ حدثا في تطبيق تيمز", "teams"),
    ("teams", chrome("Inbox - Gmail - Google Chrome"), SAID, "teams"),  # another page in front: the app, as before
    ("teams", TEAMS, SAID, "teams"),
    ("teams_web", TEAMS, "on my Teams calendar on the web", "teams_web"),
    ("teams_web", TEAMS, "no, I want it on the calendar that's open in the browser", "teams_web"),
    ("teams_web", TEAMS, SAID, "teams"),  # the model wrote "on the web", the user did not, and the app is in front
    ("teams_web", chrome(), SAID, "teams_web"),
    # Outlook keeps what it had: classic Outlook saves the event and reads it back, its page in a browser can do neither.
    ("outlook", chrome("Calendar - Sam - Outlook - Google Chrome"), "add it to my Outlook calendar", "outlook"),
    ("outlook", chrome("Mail - Sam - Outlook - Google Chrome"), "put it in my Outlook calendar", "outlook"),
    ("outlook", SimpleNamespace(hwnd=6, app="olk", title="Calendar - Outlook", own=False), "in my Outlook calendar", "outlook"),
    ("outlook_web", chrome("Calendar - Sam - Outlook - Google Chrome"), "on my Outlook calendar on the web", "outlook_web"),
    # "Programa" is "schedule", "au bureau" is "at the office", "برنامج" is also "a schedule": none of them is "the app".
    ("teams", chrome(), "Programa una reunión en Teams para el viernes a las 7", "teams_web"),
    ("teams", chrome(), "Planifie une réunion au bureau dans Teams vendredi à 19 h", "teams_web"),
    ("teams", chrome(), "ضع برنامج اجتماع في تيمز يوم الجمعة", "teams_web"),
    ("teams", chrome(), "ponlo en la aplicación de Teams", "teams"),
    ("teams", chrome(), "mets-le dans l'application Teams", "teams"),
    ("teams", chrome(), "zet het in de Teams-app", "teams"),
    ("teams", chrome(), "في برنامج تيمز على سطح المكتب", "teams"),
    ("teams", chrome(), "on Teams, the desktop one", "teams"),
    ("teams", chrome(), "add it in the Teams calendar app", "teams"),
    # A page that only has Teams in its title (its help pages) is not Teams' own page: the app, as the user said.
    ("teams", chrome("Microsoft Teams help & learning - Google Chrome"), SAID, "teams"),
    ("teams", chrome("Join a Teams meeting - Microsoft Support - Google Chrome"), SAID, "teams"),
    ("teams", chrome("Chat | Contoso | Microsoft Teams - Google Chrome"), SAID, "teams_web"),
    ("teams", chrome("(2) Calendrier | Microsoft Teams - Personnel – Microsoft​ Edge"), SAID, "teams_web"),
    ("google", chrome(), "on my Gmail calendar", "google"),
    ("teams", chrome("Google Calendar - Week of December 20, 2026 - Google Chrome"), SAID, "teams"),
])
def test_teams_and_outlook_mean_the_one_in_front_unless_the_words_say_which(monkeypatch, asked, front, words, want):
    monkeypatch.setattr(events, "FRONT", lambda: front)
    monkeypatch.setattr(events, "TEAMS_APPS", lambda: events.TeamsApps(new_progid="AppX" + "a" * 32))
    monkeypatch.setattr(office, "OUTLOOK_DESKTOP", lambda: True)
    assert events.pick(asked, words)[0] == want


def test_a_yes_to_teams_on_the_web_is_teams_on_the_web_whatever_is_in_front(monkeypatch):
    """The app could not be used, Voxling offered the web, and the user said yes: that is not "the app is in front"."""
    monkeypatch.setattr(events, "FRONT", lambda: TEAMS)
    monkeypatch.setattr(events, "TEAMS_APPS", lambda: events.TeamsApps(new_progid="AppX" + "a" * 32))
    assert events.pick("teams_web", SAID, offered="teams_web")[0] == "teams_web"


def test_an_event_named_like_an_app_names_no_app(monkeypatch):
    monkeypatch.setattr(events, "FRONT", lambda: chrome())
    ctx = SimpleNamespace(lines=("create an event called app review on my teams calendar",), request="")
    assert events.pick("teams", events._said(ctx, "app review"))[0] == "teams_web"


def test_on_my_teams_calendar_with_teams_open_in_the_browser_is_made_there(monkeypatch):
    """24 Dec 2026, 08:56: the form opened in the Teams app, behind the browser the user was looking at."""
    page = Window(hwnd=9, kind="fields")
    desk = Desk(App(page, browser="chrome"), monkeypatch, others=[TEAMS])
    out = desk.say(app="teams")
    assert not desk.opened_in_teams, "the form must not open in the Teams app"
    assert out["data"]["app"] == "teams_web" and out["ok"] and out["verified"] is True, out
    assert MADE in page.entries and not desk.app.launched


# =========================================================================== 2. Teams in a browser


def test_teams_in_the_browser_is_made_in_the_tab_that_is_open_and_no_tab_is_opened(monkeypatch):
    """24 Dec 2026, 08:56:32: a new tab with Teams' link, and "the user presses Save". "Why you open the new tab? It's
    in front of you on this screen." """
    page = Window([at(TODAY, "09:00", "10:00", "Budget")], hwnd=9, kind="fields")
    desk = Desk(App(page, browser="chrome"), monkeypatch)
    out = desk.say("no, I want it on this calendar that's open in the browser", app="teams_web")
    assert not desk.app.launched, "no tab may be opened: the calendar is in front"
    assert out["ok"] and out["verified"] is True and out["data"]["saved"] is True, out
    assert page.entries.count(MADE) == 1 and page.new is None  # the right day, start and length, once
    assert "in the Teams tab that is open" in out["summary"] and "found the event there" in out["summary"]
    assert page.pressed[0] == "new event" and "Save" in page.pressed
    assert page.at == date(2026, 12, 31)  # the calendar went on one week, to the event's


@pytest.mark.parametrize("kind", ["fields", "button"])
@pytest.mark.parametrize("lang", ["en", "fr", "ar"])
def test_the_form_in_the_tab_is_filled_in_each_kind_and_language(monkeypatch, kind, lang):
    from tests.teams_page import LABELS

    names = {"en": "New event", "fr": "Nouvel événement", "ar": "حدث جديد"}
    page = Window(hwnd=9, kind=kind, lang=lang, new_button=names[lang])
    desk = Desk(App(page, browser="chrome"), monkeypatch)
    out = desk.say("put it on the Teams calendar in my browser", app="teams_web")
    assert out["ok"] and out["verified"] is True, out
    assert page.entries == [MADE] and LABELS[lang][0]


def test_from_teams_chat_in_the_tab_it_opens_the_calendar_first(monkeypatch):
    page = Window(hwnd=9, kind="fields", showing=False)
    desk = Desk(App(page, browser="chrome"), monkeypatch)
    out = desk.say("on my Teams calendar in the browser", app="teams_web")
    assert out["verified"] is True and page.pressed[:2] == ["Calendar", "new event"] and not desk.app.launched, out


def test_a_form_that_does_not_take_the_day_is_never_saved(monkeypatch):
    page = Window(hwnd=9, kind="fields", dead_fields=True)
    desk = Desk(App(page, browser="chrome"), monkeypatch)
    out = desk.say("on my Teams calendar in the browser", app="teams_web")
    assert "Save" not in page.pressed and not page.entries, out
    assert "verified" not in out or out["verified"] is not True
    assert "NOT saved" in out["summary"] and not desk.app.launched


def test_a_form_the_user_left_open_in_the_tab_is_left_alone(monkeypatch):
    page = Window(hwnd=9, kind="fields").put("Their own", TODAY, 600, 630)
    desk = Desk(App(page, browser="chrome"), monkeypatch)
    out = desk.say("on my Teams calendar in the browser", app="teams_web")
    assert page.new["title"] == "Their own" and not page.pressed and not desk.app.launched
    assert "NOT made" in out["summary"] and "left it as it is" in out["summary"]


def test_without_a_teams_tab_the_web_apps_own_address_is_opened_and_the_form_saved(monkeypatch):
    """Teams' "new meeting" link in a browser is its launcher page; the address that page's own button goes to is not."""
    app = App(browser="")
    app.windows = []
    desk = Desk(app, monkeypatch, front=chrome("Inbox - Gmail - Google Chrome"), others=[chrome("Inbox - Gmail - Google Chrome")])
    out = desk.say("put it on my Teams calendar on the web", app="teams_web")
    assert len(app.launched) == 1 and app.launched[0].startswith("https://teams.microsoft.com/v2/#/l/meeting/new?subject=dummy%20event")
    q = parse_qs(urlsplit(app.launched[0].replace("/v2/#/", "/")).query)
    assert q["startTime"] == ["2027-01-01T19:00:00+03:00"] and q["endTime"] == ["2027-01-01T20:00:00+03:00"]
    assert out["ok"] and out["verified"] is True and out["data"]["saved"] is True, out
    assert app.windows[0].entries == [MADE] and "in a new tab" in out["summary"]


def test_a_browser_window_that_stays_as_it_was_is_not_read_while_the_link_opens(monkeypatch):
    """In a real browser most of the wait went into reading, round after round, a window the link did not open in."""
    app = App(browser="")
    app.windows = []
    mail = chrome("Inbox - Gmail - Google Chrome")
    desk = Desk(app, monkeypatch, front=mail, others=[mail])
    out = desk.say("put it on my Teams calendar on the web", app="teams_web")
    assert out["verified"] is True, out
    assert mail.hwnd not in app.read and 7 in app.read


def test_a_tab_that_opens_under_the_title_that_was_there_is_still_found(monkeypatch):
    """No window is new and no title changed: after a moment every browser window is read."""
    app = App(browser="")
    app.windows = []
    same = SimpleNamespace(hwnd=7, app="chrome", title="New Tab - Google Chrome", own=False)
    desk = Desk(app, monkeypatch, front=same, others=[same])
    monkeypatch.setattr(ef, "_browsers", lambda: [same])
    monkeypatch.setattr(ef, "WIDE_S", 0.2)
    out = desk.say("put it on my Teams calendar on the web", app="teams_web")
    assert out["verified"] is True and app.windows[0].entries == [MADE], out


def test_the_launcher_page_is_left_through_its_own_button(monkeypatch):
    """24 Dec 2026: "The link landed on a Teams landing page, not the form." Should the address still end there."""
    app = App(browser="")
    app.windows, app.opens_launcher = [], True
    desk = Desk(app, monkeypatch, front=chrome("Inbox - Gmail - Google Chrome"), others=[chrome("Inbox - Gmail - Google Chrome")])
    out = desk.say("put it on my Teams calendar on the web", app="teams_web")
    tab = app.windows[0]
    assert tab.pressed[0] == "web app" and not tab.launcher
    assert out["verified"] is True and tab.entries == [MADE], out


def test_a_sign_in_page_is_said_and_nothing_is_pressed(monkeypatch):
    app = App(browser="")
    app.windows, app.opens_sign_in = [], True
    desk = Desk(app, monkeypatch, front=chrome("Inbox - Gmail - Google Chrome"), others=[chrome("Inbox - Gmail - Google Chrome")])
    out = desk.say("put it on my Teams calendar on the web", app="teams_web")
    assert not out["ok"] and "sign in" in out["summary"] and not app.windows[0].pressed, out


def test_with_attendees_the_form_opens_by_the_link_and_is_never_sent(monkeypatch):
    page = Window(hwnd=9, kind="fields")
    desk = Desk(App(page, browser="chrome"), monkeypatch)
    out = desk.say("on my Teams calendar in the browser, and invite sam@example.com", app="teams_web",
                   attendees=["sam@example.com"])
    tab = desk.app.windows[0]
    assert len(desk.app.launched) == 1 and "attendees=sam@example.com" in desk.app.launched[0]
    assert tab.new is not None and "Save" not in tab.pressed and not page.pressed  # open, for the user to send
    assert "NOT sent" in out["summary"] and out["data"]["sent"] is False and out["data"]["saved"] is False


def test_the_event_that_landed_on_another_day_in_the_browser_is_told(monkeypatch):
    page = Window(hwnd=9, kind="fields", lands=TODAY)
    desk = Desk(App(page, browser="chrome"), monkeypatch)
    out = desk.say("on my Teams calendar in the browser", app="teams_web")
    assert out["data"].get("saved") is True and (out.get("verified") is True) == (MADE in page.entries), out


# =========================================================================== 3. the calendar that did not open


def test_a_calendar_view_that_does_not_open_ends_the_look_once_and_says_why(monkeypatch, caplog):
    """24 Dec 2026, 08:59: the form closed, Teams showed another view, and its Calendar button did nothing. Five looks,
    41 seconds, then "saved, but I could not confirm" after 58.6 seconds."""
    window = Window(showing=False, dead_calendar=True, kind="fields")
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say()
    assert MADE in window.entries and window.pressed.count("Save") == 1  # it was saved, once
    assert len(looks(caplog)) == 1, looks(caplog)  # one look, not three
    assert window.pressed.count("Calendar") == 1  # and its button pressed once
    assert "verified" not in out and out["data"].get("unconfirmed"), out  # the runner tells the model it was not seen
    assert "the form closed" in out["summary"] and "the window stayed as it was" in out["summary"]
    assert "Do not call office.calendar_check" in out["summary"]
    assert "calendar_press ok" in looks(caplog)[0] and "changed_after_press False" in looks(caplog)[0]
    for private in ("dummy", TITLE):
        assert private not in "\n".join(looks(caplog))


def test_a_check_right_after_gives_that_answer_again_without_looking(monkeypatch, caplog):
    """24 Dec 2026, 08:59:47: office.calendar_check right after, two more looks, 16.7 seconds for the same answer."""
    window = Window(showing=False, dead_calendar=True, kind="fields")
    desk = Desk(App(window), monkeypatch)
    desk.say()
    reads, pressed = window.reads, list(window.pressed)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.check()
    assert not looks(caplog) and window.reads == reads and window.pressed == pressed, "nothing may be looked at again"
    assert out["ok"] and "Not known" in out["summary"] and "looked a moment ago" in out["summary"]
    assert "Never say it is not there" in out["summary"]
    # ... once: when the user asks again, the calendar is looked at
    window.dead_calendar = False
    again = desk.check("check again please")
    assert again["verified"] is True and "Yes, it is on the calendar" in again["summary"], again


def test_a_check_looks_once_when_the_calendar_does_not_open(monkeypatch, caplog):
    """The two looks of 24 Dec were one for "dummy event" and one for "dummy": another name changes nothing."""
    window = Window([MADE], showing=False, dead_calendar=True)
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.check("is the dummy event on my calendar on Friday the 1st at 7 pm", title="dummy", when=WHEN)
    assert len(looks(caplog)) == 1 and "Not known" in out["summary"], looks(caplog)


def test_from_another_view_the_calendar_opens_and_goes_to_the_week_after(monkeypatch, caplog):
    """The same morning with a Calendar button that works: the event is in the week after this one."""
    window = Window(showing=False, kind="fields")
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say()
    assert out["verified"] is True and out["data"]["saved"] is True, out
    # its day is looked at before the form (27 Dec 2026), which opens the calendar, and once after Save
    assert len(looks(caplog)) == 2 and "moves 1" in looks(caplog)[0] and "calendar_button True" in looks(caplog)[0]
    assert window.at == date(2026, 12, 31)  # one week on from the day it showed
    # ... and a check right after tells what was seen, without another look
    reads = window.reads
    again = desk.check()
    assert again["verified"] is True and window.reads == reads and "a moment ago" in again["summary"]


def test_a_next_button_that_was_drawn_anew_is_read_again_and_pressed(monkeypatch, caplog):
    """In a real browser right after Save: the calendar behind the form was drawn anew, the "next week" button read a
    moment before took no press, and the look ended "did not go to that day" with the calendar in plain view."""
    window = Window(kind="fields")
    app = App(window)
    desk = Desk(app, monkeypatch)
    real, refused = app.press, []

    def press(item):
        if "Save" in window.pressed and not refused:  # the first press after Save: the look's, on a button that is gone
            refused.append(1)
            return False
        return real(item)

    monkeypatch.setattr(app, "press", press)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say()
    assert refused and out["verified"] is True and out["data"]["saved"] is True, out
    assert len(looks(caplog)) == 1 and "moves_refused 1" in looks(caplog)[0]
    assert window.entries == [MADE] and window.at == date(2026, 12, 31)  # it went on one week, to the event's


def test_a_press_that_raised_and_moved_nothing_is_made_once_more(monkeypatch, caplog):
    """The same moment, the other way it went in a real browser: the press on the button that was gone raised an error
    (so it may have worked), the calendar stayed on its week, and the look waited and gave up."""
    window = Window(kind="fields")
    app = App(window)
    desk = Desk(app, monkeypatch)
    real, raised = app.press, []

    def press(item):
        if "Save" in window.pressed and not raised:
            raised.append(1)
            return None  # the app had it and raised; nothing happened
        return real(item)

    monkeypatch.setattr(app, "press", press)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say()
    assert raised and out["verified"] is True and out["data"]["saved"] is True, out
    assert len(looks(caplog)) == 1 and "moves_lost 1" in looks(caplog)[0]
    assert window.entries == [MADE] and window.at == date(2026, 12, 31)


def test_a_second_button_that_can_be_the_calendar_is_tried_when_the_first_does_nothing():
    """Two in the app's own bar that are known by their name alone (neither has Teams' id): one, then the other."""
    cal = Window([MADE], showing=False, dead_calendar=True)
    page = cal.page

    def two(*a, **k):
        out = page(*a, **k)
        if not cal.showing:
            first = next(i for i in out.items if i.name == "Calendar")
            x, y, w, h = first.screen_rect
            out.items.append(Element(900, "tab", "Calendar", screen_rect=(x, y + 4 * h, w, h), ref=(cal, "the other")))
        return out

    real = cal.press

    def press(item):
        if item.ref[1] == "the other":
            cal.pressed.append("the other")
            cal.showing = True
            return True
        return real(item)

    cal.page, cal.press = two, press
    got = cc.look(cal, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "found" and cal.pressed[:2] == ["Calendar", "the other"] and got.facts["calendar_tries"] == 2


def test_a_press_that_changes_the_window_is_believed_and_waited_for():
    """The Calendar view can take longer than one reading to show its days."""
    cal = Window([MADE], showing=False)
    page, late = cal.page, [3]

    def slow(*a, **k):
        out = page(*a, **k)
        if cal.showing and late[0]:
            late[0] -= 1
            out.items = [i for i in out.items if "Go to" not in i.name]  # the calendar is drawing: no days yet
        return out

    cal.page = slow
    got = cc.look(cal, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "found" and cal.pressed.count("Calendar") == 1


# =========================================================================== 4. a window that was read in part


def test_a_window_read_in_part_before_save_is_read_again(monkeypatch, caplog):
    """24 Dec 2026, 08:56:22: {'ms': 1545.9, 'elements': 0, 'truncated': True, 'partial': 'time'}, and with that "the
    Teams form shows no Save button": the form stayed open, not saved, after 13.4 seconds."""
    window = Window(kind="fields")
    app = App(window)
    desk = Desk(app, monkeypatch)
    real = app.open_link

    def open_then_slow(uri, progid):
        out = real(uri, progid)
        app.partial = 0
        return out

    desk.app.open_link = open_then_slow
    calls = {"n": 0}
    fields = app.fields

    def partial_at_save(hwnd):
        calls["n"] += 1
        if calls["n"] == 3:  # before the form, the form itself, then the reading before Save
            app.partial = 1
        return fields(hwnd)

    app.fields = partial_at_save
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say()
    assert app.partials == 1 and "read only in part" in caplog.text
    assert out["verified"] is True and MADE in window.entries, out


def test_a_window_read_in_part_after_save_does_not_count_as_a_form_that_closed(monkeypatch):
    """A reading with nothing in it is no "the form has closed": the form is still open, and that is what is said."""
    window = Window(kind="fields", saves=False)
    app = App(window)
    desk = Desk(app, monkeypatch)
    fields = app.fields

    def partial_after_save(hwnd):
        if "Save" in window.pressed:
            app.partial = 1
        return fields(hwnd)

    app.fields = partial_after_save
    out = desk.say()
    assert window.new is not None and not window.entries
    assert "NOT known whether it is saved" in out["summary"] and "still open" in out["summary"], out
    assert "pressed Save; the form closed" not in out["summary"] and out.get("verified") is not True


def test_a_window_that_only_reads_in_part_ends_as_not_saved_and_says_so(monkeypatch):
    window = Window(kind="fields")
    app = App(window)
    desk = Desk(app, monkeypatch)
    fields, calls = app.fields, {"n": 0}

    def never_whole(hwnd):
        calls["n"] += 1
        if calls["n"] >= 3:
            app.partial = 1
        return fields(hwnd)

    app.fields = never_whole
    app.value = lambda item: None  # and what its fields hold can't be asked of them either
    out = desk.say()
    assert "Save" not in window.pressed and "could not be read in time" in out["summary"], out


# =========================================================================== how long it may take


def test_a_slow_teams_still_answers_in_time(monkeypatch, caplog):
    """Readings of 2.5 s each, as on 24 Dec, scaled down by ten: the user hears how it ended inside the limit."""
    monkeypatch.setattr(events, "TOTAL_S", 2.5)
    for module, values in ((ef, {"LOOK_S": 0.9, "STRAY_S": 0.5, "SPARE_S": 0.3, "READ_S": 0.3, "BEFORE_S": 0.12}),
                           (cc, {"OPEN_S": 0.4}), (events, {"TEAMS_FORM_WAIT_S": 1.2, "TEAMS_SAVE_WAIT_S": 0.6})):
        for name, value in values.items():
            monkeypatch.setattr(module, name, value)
    window = Window(showing=False, dead_calendar=True, kind="fields", read_s=0.25)
    desk = Desk(App(window), monkeypatch)
    began = time.monotonic()
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say()
    took = time.monotonic() - began
    assert took < 2.5 + 0.6, took
    assert MADE in window.entries and "the form closed" in out["summary"] and len(looks(caplog)) == 1


def test_the_form_closing_is_what_is_waited_for_not_a_fixed_time(monkeypatch):
    window = Window(kind="fields")
    desk = Desk(App(window), monkeypatch)
    monkeypatch.setattr(events, "TEAMS_SAVE_WAIT_S", 5.0)
    began = time.monotonic()
    out = desk.say()
    assert out["verified"] is True and time.monotonic() - began < 2.0


# =========================================================================== "show me that day"


def test_show_me_that_day_brings_the_calendar_to_it(monkeypatch):
    """24 Dec 2026: "Can you open the calendar for that day? I want to see it." """
    window = Window([MADE], showing=False)
    desk = Desk(App(window), monkeypatch)
    out = desk.check("Can you open the calendar for Friday the 1st of January? I want to see it", when="Friday 1 January")
    assert out["ok"] and out["verified"] is True and out["data"]["shown"] is True, out
    assert window.showing and window.at == date(2026, 12, 31) and "shows Friday 1 January 2027 now" in out["summary"]
    assert not window.shown and "event" not in " ".join(window.pressed)  # nothing was opened or scrolled to


def test_that_day_after_an_event_was_made_shows_the_event(monkeypatch):
    window = Window(kind="fields")
    desk = Desk(App(window), monkeypatch)
    desk.say()
    time.sleep(0.01)
    monkeypatch.setattr(cc, "KEEP_S", 0.0)  # later, not right after
    out = desk.check("open the calendar for that day, I want to see it", when="Friday 1 January")
    assert out["verified"] is True and "Yes, it is on the calendar" in out["summary"], out


def test_a_day_that_can_not_be_shown_says_why(monkeypatch):
    window = Window(showing=False, dead_calendar=True)
    desk = Desk(App(window), monkeypatch)
    out = desk.check("show me next Friday on my calendar", when="Friday 1 January")
    assert not out["ok"] and "Not shown" in out["summary"] and "stayed as it was" in out["summary"], out


def test_show_a_day_in_teams_in_the_browser(monkeypatch):
    page = Window([MADE], hwnd=9)
    desk = Desk(App(page, browser="chrome"), monkeypatch)
    out = desk.check("show me Friday the 1st of January on the calendar", when="Friday 1 January")
    assert out["data"]["app"] == "teams_web" and out["data"]["shown"] is True and page.at == date(2026, 12, 31), out


# =========================================================================== what the review of the branch found


def test_the_form_is_given_its_time_to_close_when_the_clock_is_already_out(monkeypatch, caplog):
    """Teams started cold, the form came late, and the time was up when Save was pressed. The form then had 0.4 s to
    close, was "still open", and the user heard "NOT saved" of an event Teams saved a moment later; asked to try again,
    Voxling would have made a second one."""
    window = Window(kind="fields", closes_after=0.05)
    desk = Desk(App(window), monkeypatch)
    monkeypatch.setattr(events, "TOTAL_S", 0.0)  # the time is up before Save is pressed
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say()
    assert "NOT saved" not in out["summary"] and window.entries == [MADE], out
    assert "after Save: the form closed" in caplog.text
    again = desk.say()
    assert window.entries == [MADE] and window.pressed.count("Save") == 1 and "Nothing was made again" in again["summary"], again


def test_a_form_still_open_after_save_is_not_known_and_is_never_made_twice(monkeypatch):
    """Save was pressed and the form stayed: Teams is saving slowly, or shows an error on it. "NOT saved, press Save"
    was a guess; and it was remembered as not saved, so the same request could make the event a second time."""
    window = Window(kind="fields", closes_after=30.0)
    desk = Desk(App(window), monkeypatch)
    out = desk.say()
    assert out.get("verified") is not True and out["data"]["saved"] is False, out
    assert "pressed Save" in out["summary"] and "NOT known" in out["summary"] and "The form is open and NOT saved" not in out["summary"]
    window.closing = 0.0  # ... and Teams saves it after all
    again = desk.say()
    assert window.pressed.count("Save") == 1 and "Nothing was made again" in again["summary"], again
    assert desk.check()["data"]["found"] is True and window.entries == [MADE]  # the check looks, and it is there once


def test_in_the_tab_save_is_seen_through_when_filling_in_took_all_the_time(monkeypatch):
    page = Window(hwnd=9, kind="fields", closes_after=0.05, fill_s=0.1)
    desk = Desk(App(page, browser="chrome"), monkeypatch)
    monkeypatch.setattr(events, "TOTAL_S", 1.15)  # by then the user is to hear: over while the form is filled in
    monkeypatch.setattr(ef, "TAB_S", 0.0, raising=False)
    out = desk.say("on my Teams calendar in the browser", app="teams_web")
    assert "NOT saved" not in out["summary"] and page.entries == [MADE] and page.pressed.count("Save") == 1, out


def test_a_tab_with_too_little_time_left_for_the_form_is_told_and_nothing_is_pressed(monkeypatch):
    """Nothing that stays is pressed when the tab took so long to read that the form could not be filled in and saved
    in time: no form is opened, and no tab with Teams' link either (it would have no time to load)."""
    page = Window(hwnd=9, kind="fields")
    desk = Desk(App(page, browser="chrome"), monkeypatch)
    monkeypatch.setattr(events, "TOTAL_S", 1.0)
    out = desk.say("on my Teams calendar in the browser", app="teams_web")
    assert not page.pressed and not desk.app.launched and not page.entries and page.new is None, out
    assert out["ok"] is False and "too slowly" in out["summary"] and "Nothing was pressed" in out["summary"]


def test_teams_link_is_not_opened_with_no_time_left_for_its_page(monkeypatch):
    page = Window(hwnd=9, kind="fields", new_button="")  # no button Voxling knows: Teams' link is next
    desk = Desk(App(page, browser="chrome"), monkeypatch)
    monkeypatch.setattr(ef, "TAB_S", 0.0, raising=False)
    monkeypatch.setattr(events, "TOTAL_S", 1.0)
    out = desk.say("on my Teams calendar in the browser", app="teams_web")
    assert not desk.app.launched and out["ok"] is False and "too slowly" in out["summary"], out


def test_a_blank_form_left_in_the_tab_is_told_when_the_link_made_the_event(monkeypatch):
    page = Window(hwnd=9, kind="fields")
    app = App(page, browser="chrome")
    desk = Desk(app, monkeypatch)
    real = page.fields
    page.fields = lambda hwnd: [] if page.new is not None and page.new["title"] == "" else real(hwnd)  # a form nothing reads
    out = desk.say("on my Teams calendar in the browser", app="teams_web")
    assert len(app.launched) == 1 and "new event" in page.pressed, out
    assert "blank form may be open" in out["summary"], out["summary"]


def test_outlook_named_with_its_page_in_front_is_still_classic_outlook(monkeypatch):
    """Before this branch: saved through Outlook itself and read back. With the in-front rule it became a web form that
    nothing saves, maybe of another account."""
    monkeypatch.setattr(events, "FRONT", lambda: chrome("Mail - Sam - Outlook - Google Chrome"))
    monkeypatch.setattr(office, "OUTLOOK_DESKTOP", lambda: True)
    assert events.pick("outlook", "put it in my Outlook calendar")[0] == "outlook"
    ctx = SimpleNamespace(lines=("is it on my Outlook calendar?",), request="is it on my Outlook calendar?", opened_tabs={})
    assert cc._app({"app": "outlook"}, ctx, TITLE) == "outlook"


def test_a_time_of_day_without_a_title_is_the_event_made_last_and_not_a_day_to_show(monkeypatch):
    """22:05, after an event was made for 10 pm today: "is it there at 10 pm?" comes as when="at 10 pm" and no title.
    "At 10 pm" said after 10 pm reads as tomorrow: the calendar was only moved to tomorrow, and the answer was yes."""
    window = Window(kind="fields")
    desk = Desk(App(window), monkeypatch)
    monkeypatch.setattr(events, "NOW", lambda: datetime(2026, 12, 24, 21, 0))
    made = desk.say("create dummy event today at 10 pm on my Teams calendar", when="today at 10 pm")
    assert made["verified"] is True and made["data"]["date"] == "2026-12-24", made
    monkeypatch.setattr(events, "NOW", lambda: datetime(2026, 12, 24, 22, 5))
    out = desk.check("is it there at 10 pm?", when="at 10 pm")
    assert "shown" not in out["data"] and out["data"]["date"] == "2026-12-24" and out["data"]["found"] is True, out
    assert desk.check("show me tomorrow", when="tomorrow")["data"].get("shown") is True  # a day and no time: shown


@pytest.mark.parametrize("kind", ["fields", "button"])
def test_a_slow_window_is_still_read_before_so_an_event_that_lands_on_today_is_moved(monkeypatch, kind):
    """One reading of the real Teams took 2.5 s on 24 Dec 2026. A window that slow was not asked for its calendar
    before the form opened, and then nothing could tell the new event on today from an older one: the fix of 23 Dec
    (move it to its day) was lost for exactly the Teams it was made for."""
    other = at(TODAY, "20:30", "21:00", "Budget")
    window = Window([other], kind=kind, lands=TODAY)
    monkeypatch.setattr(ef, "BEFORE_S", -1.0, raising=False)  # every reading counts as a slow one
    out = Desk(App(window), monkeypatch).say()
    assert out["verified"] is True and window.entries == [other, MADE], out
    assert "moved it" in out["summary"] and out["data"]["moved_from"] == f"{TODAY} 19:00"


def test_an_older_event_of_the_same_name_and_time_does_not_prove_a_save_in_a_slow_window(monkeypatch):
    old = at(date(2026, 12, 25), "19:00", "20:00")  # the same name and time, this week
    window = Window([old], kind="fields")
    monkeypatch.setattr(ef, "BEFORE_S", -1.0, raising=False)
    monkeypatch.setattr(window, "_store", lambda: setattr(window, "new", None))  # the form closes, and nothing is stored
    out = Desk(App(window), monkeypatch).say("Create an event for Friday the 25th of December at 7 pm on my Teams calendar "
                                             "and name it dummy event", when="Friday 25 December at 7 pm")
    assert out["data"]["date"] == "2026-12-25" and window.pressed.count("Save") == 1, out
    assert out.get("verified") is not True and "found the event there" not in out["summary"], out


def test_a_sign_in_page_that_was_only_passed_through_is_not_asks_you_to_sign_in(monkeypatch):
    """Teams' link goes through Microsoft's sign-in address on its way, signed in or not. One reading of that page
    was remembered until the end, so a page that then loaded slowly ended as "asks you to sign in first"."""
    page = Window(hwnd=9, kind="fields", new_button="")
    app = App(page, browser="chrome")
    desk = Desk(app, monkeypatch)
    launch = app.launch

    def through_sign_in(browser, url):
        done = launch(browser, url)
        tab = app.windows[0]
        tab.sign_in, tab.new, reads = True, None, []  # ... and then Teams' calendar, whose form does not come in time
        real = tab.page

        def page_of(hwnd=0, page_only=False):
            reads.append(1)
            tab.sign_in = len(reads) < 3
            return real(hwnd, page_only)

        tab.page = page_of
        return done

    app.launch = through_sign_in
    monkeypatch.setattr(events.browsers, "LAUNCH", app.launch)
    out = desk.say("on my Teams calendar in the browser", app="teams_web")
    assert "sign in" not in out["summary"] and out.get("error") != events.SIGN_IN, out
    assert "could not read a new event's form" in out["summary"]


def test_is_it_gone_after_delete_was_pressed_never_answers_from_the_look_before(monkeypatch):
    """Saved and seen, then Delete pressed without seeing it go: within half a minute "is it gone?" was answered with
    the look from before the deletion, "Yes, it is on the calendar"."""
    window = Window(kind="fields")
    desk = Desk(App(window), monkeypatch)
    assert desk.say()["verified"] is True
    window.entries = []  # deleted in Teams; Voxling pressed Delete and could not see it go
    desk.runner.opened_tabs[ch.PRESSED] = {"plan": {"app": "teams", "title": TITLE, "day": DAY.isoformat(), "at": "19:00"},
                                           "at": time.monotonic()}
    out = desk.check("is it gone?")
    assert "Yes, it is on the calendar" not in out["summary"] and out["data"]["found"] is False, out
    assert "It is deleted" in out["summary"]


def test_a_job_stopped_while_the_form_is_filled_in_never_presses_save(monkeypatch):
    import threading

    page = Window(hwnd=9, kind="fields")
    app = App(page, browser="chrome")
    Desk(app, monkeypatch)
    stop, fill = threading.Event(), page.fill

    def stopped_here(item, text):
        stop.set()  # the user said stop
        return fill(item, text)

    page.fill = stopped_here
    out = ef._in_tab(app, stop, app.list()[0], TITLE, START, 60, time.monotonic() + 24.0)
    assert out is not None and out.state == "stopped" and "Save" not in page.pressed and not page.entries, out


def test_the_app_stopped_before_save_never_presses_it(monkeypatch):
    import threading

    window = Window(kind="fields").put(TITLE, DAY, 19 * 60, 20 * 60)
    app = App(window)
    Desk(app, monkeypatch)
    was = ef.Before(stop=threading.Event())
    was.stop.set()
    state, _why = ef.save(TITLE, START, 0.2, was)
    assert state == "stopped" and not window.pressed and window.new is not None


def test_a_form_that_is_open_after_save_is_never_told_as_closed(monkeypatch):
    """After Save the window still showed a form (another reading of it than before): "the form closed" was said, with
    "could not look at the calendar"."""
    window = Window(kind="fields", save_keeps=True)
    desk = Desk(App(window), monkeypatch)
    out = desk.say()
    assert "the form closed" not in out["summary"] and "form closed" not in out["summary"], out
    assert "NOT known" in out["summary"] and out.get("verified") is not True and not window.entries


def test_a_look_that_ran_out_of_time_is_not_one_that_would_end_the_same_way(monkeypatch):
    """With the time up, the look after Save has three seconds. When they were not enough, the user was told the
    calendar could not be opened, and a check right after was refused for half a minute."""
    window = Window(kind="fields", read_s=0.03)
    desk = Desk(App(window), monkeypatch)
    monkeypatch.setattr(events, "TOTAL_S", 0.0)
    out = desk.say()
    assert window.entries == [MADE] and out.get("verified") is not True, out
    assert "would end the same way" not in out["summary"]
    window.read_s = 0.0
    assert desk.check()["data"]["found"] is True  # it looks, with its own time


def test_an_address_that_can_not_be_read_needs_teams_own_title_before_anything_is_pressed(monkeypatch):
    page = Window(hwnd=9, kind="fields", showing=False, url="")
    app = App(page, browser="chrome")
    Desk(app, monkeypatch)
    import threading

    other = SimpleNamespace(hwnd=9, app="chrome", title="Teams tips - Some site - Google Chrome", own=False)
    assert ef._in_tab(app, threading.Event(), other, TITLE, START, 60, time.monotonic() + 24.0) is None and not page.pressed
    own = SimpleNamespace(hwnd=9, app="chrome", title="Chat | Microsoft Teams - Google Chrome", own=False)
    out = ef._in_tab(app, threading.Event(), own, TITLE, START, 60, time.monotonic() + 24.0)
    assert out is not None and out.state == "saved" and page.pressed[:2] == ["Calendar", "new event"]


class Mixed(App):
    """The Teams app (window 5) and a browser (every other window)."""

    def __init__(self, *windows, title="Calendar | Microsoft Teams - Google Chrome", **kw):
        super().__init__(*windows, **kw)
        self.title = title

    def list(self):
        return [SimpleNamespace(hwnd=w.hwnd, app="ms-teams" if w.hwnd == 5 else "chrome", own=False,
                                title="Calendar | Microsoft Teams" if w.hwnd == 5 else self.title) for w in self.windows]


def test_a_page_about_teams_in_front_is_not_teams_so_the_app_the_user_named_is_used(monkeypatch):
    """Microsoft's own pages about Teams are titled "... | Microsoft Teams" too. With one in front, "on my Teams
    calendar" opened Teams' link in a new tab, where before this branch the Teams app was used."""
    desktop = Window(hwnd=5, kind="fields")
    about = Window(hwnd=9, kind="fields", url="https://www.microsoft.com/en-us/microsoft-teams/group-chat-software")
    app = Mixed(desktop, about, title="Video calls, meetings and chat | Microsoft Teams - Google Chrome")
    desk = Desk(app, monkeypatch, front=app.list()[1])
    out = desk.say(app="teams")
    assert not app.launched and not about.pressed and desk.opened_in_teams, out
    assert out["data"]["app"] == "teams" and out["verified"] is True and desktop.entries == [MADE]
    assert "not Teams' own page" in out["summary"]


def test_teams_named_on_the_web_stays_on_the_web_whatever_the_tab_in_front_is(monkeypatch):
    desktop = Window(hwnd=5, kind="fields")
    about = Window(hwnd=9, kind="fields", url="https://www.microsoft.com/en-us/microsoft-teams/group-chat-software")
    app = Mixed(desktop, about, title="Video calls, meetings and chat | Microsoft Teams - Google Chrome")
    desk = Desk(app, monkeypatch, front=app.list()[1])
    out = desk.say("put it on my Teams calendar on the web", app="teams_web")
    assert len(app.launched) == 1 and not desk.opened_in_teams and out["data"]["app"] == "teams_web", out


def test_a_form_open_in_another_teams_window_is_known_before_teams_link_is_opened(monkeypatch):
    """Only the first Teams window was read before the link was opened. A form of the user's in a second one, read
    while the link's page was still loading, was taken for the new form: "it reads differently"."""
    from voxling.win.uia import PageItems

    first = Window(hwnd=9, kind="fields", new_button="")
    second = Window(hwnd=11, kind="fields").put("Their own", TODAY, 600, 630)
    app = App(first, second, browser="chrome")
    desk = Desk(app, monkeypatch)
    launch = app.launch

    def loading_first(browser, url):
        done = launch(browser, url)
        tab, reads = app.windows[0], []
        real = tab.page

        def page_of(hwnd=0, page_only=False):
            reads.append(1)
            return PageItems(error="The page is loading.") if len(reads) < 2 else real(hwnd, page_only)

        tab.page = page_of
        return done

    monkeypatch.setattr(events.browsers, "LAUNCH", loading_first)
    out = desk.say("on my Teams calendar in the browser", app="teams_web")
    assert second.new["title"] == "Their own" and not second.pressed and "Save" not in second.pressed, out
    assert out["verified"] is True and len(app.launched) == 1


# =========================================================================== what the real Teams showed (24 Dec 2026)
#
# The first check against the real Teams (scripts/real_checks/teams_calendar.py, run by the user's main session):
# * the Teams app: the form was opened, the window's controls were read nine times in 13.7 s and every reading came in
#   part, without the form: "could not read the form back", nothing pressed;
# * Teams in Chrome: the form that Teams' link opened read right ("title right, start 21:00, shown as field", its day
#   written in numbers alone), and the one reading made after it named no Save: "unsaved" 1.6 s later;
# * the look after it pressed the Calendar button with that form open, because the page did not name it as a form.
# The stand-ins had a form that always read whole, with a button called Save that was there with its fields.


def test_a_form_whose_controls_only_come_in_part_is_read_from_its_page_and_saved(monkeypatch, caplog):
    window = Window(kind="fields", cut_form=True)
    app = App(window)
    desk = Desk(app, monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say()
    assert out.get("verified") is True and MADE in window.entries, out
    assert window.pressed.count("Save") == 1 and "its page shows the form" in caplog.text
    assert app.partials == 1, app.partials  # the reading that only comes in part is made once, not before every step
    assert TITLE not in caplog.text


def test_such_a_form_whose_fields_can_not_be_asked_is_left_unsaved_and_said_so(monkeypatch):
    window = Window(kind="fields", cut_form=True)
    app = App(window)
    desk = Desk(app, monkeypatch)
    app.value = lambda item: None
    out = desk.say()
    assert "Save" not in window.pressed and window.new is not None and "could not read" in out["summary"], out


@pytest.mark.parametrize("how", [{"save_role": "menuitem"}, {"save_name": "Save (Ctrl+S)"}, {"unnamed_save": True},
                                 {"save_after": 0.15}, {"save_role": "menuitem", "save_after": 0.15}],
                         ids=["menu item", "shortcut", "named by its text", "a moment later", "both"])
@pytest.mark.parametrize("where", ["app", "link"])
def test_the_forms_save_is_found_whatever_kind_of_control_it_is(monkeypatch, how, where, caplog):
    """In a browser the real form's fields read right and no button called Save was found in the one reading made."""
    if where == "app":
        window = Window(kind="fields", **how)
        app = App(window)
        desk = Desk(app, monkeypatch)
        with caplog.at_level(logging.INFO, logger="voxling"):
            out = desk.say()
    else:
        app = App(browser="")
        app.windows = []
        launch = app.launch

        def launched(browser, url):
            got = launch(browser, url)
            for key, value in how.items():
                setattr(app.windows[0], key, value)
            app.windows[0].opened = time.monotonic()
            return got

        monkeypatch.setattr(app, "launch", launched)
        desk = Desk(app, monkeypatch, front=chrome("Inbox - Mail - Google Chrome"), others=[chrome("Inbox - Mail - Google Chrome")])
        with caplog.at_level(logging.INFO, logger="voxling"):
            out = desk.say("put it on my Teams calendar on the web", app="teams_web")
        window = app.windows[0]
    assert out.get("verified") is True and out["data"]["saved"] is True and MADE in window.entries, (out, caplog.text[-600:])
    assert window.pressed.count("Save") == 1


def test_with_two_save_controls_in_view_none_is_pressed(monkeypatch, caplog):
    window = Window(kind="fields", two_saves=True)
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say()
    assert "Save" not in window.pressed and window.new is not None and "no Save button" in out["summary"], out
    assert "named like Save on the page: 2 button" in caplog.text


def test_a_form_without_a_save_says_what_is_named_like_it_and_never_a_name(monkeypatch, caplog):
    window = Window(kind="fields", save_name="Save draft now")
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say()
    assert "Save" not in window.pressed and "no Save button" in out["summary"], out
    assert "before Save: no Save control, named like Save on the page: nothing" in caplog.text


def test_a_day_written_in_numbers_alone_is_right_and_the_log_says_both_readings(monkeypatch, caplog):
    """The real form: "title right, day two, start 21:00, shown as field". A day like 1/7/2027 is the 7th of January or
    the 1st of July; it is right when one of them is the day asked for and the other is not today."""
    window = Window(kind="fields")
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say("Create a new event for Thursday the 7th of January at 9 pm on my Teams calendar and name it dummy event",
                       when="Thursday 7 January at 9 pm")
    assert out.get("verified") is True and at(date(2027, 1, 7), "21:00", "22:00") in window.entries, out
    assert "day 2027-01-07 or 2027-07-01, start 21:00, shown as field" in caplog.text


@pytest.mark.parametrize("how", [{"unnamed_title": True}, {"unnamed_save": True}, {"save_role": "menuitem"}],
                         ids=["only the controls show it", "save named by its text", "save a menu item"])
def test_the_calendar_button_is_never_pressed_while_a_form_is_open(monkeypatch, caplog, how):
    """The look after the real web run pressed the Calendar button with the check's own form open in that tab."""
    window = Window(showing=False, kind="fields", **how)
    window.put(TITLE, DAY, 19 * 60, 20 * 60)
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.check(title=TITLE, when=WHEN)
    assert "Calendar" not in window.pressed and window.new is not None, window.pressed
    assert "step form" in looks(caplog)[0] and out.get("verified") is not True, (looks(caplog), out)


def test_a_calendar_that_did_not_open_says_what_the_page_has_instead(monkeypatch, caplog):
    window = Window(showing=False, dead_calendar=True, kind="fields")
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        desk.check(title=TITLE, when=WHEN)
    line = looks(caplog)[0]
    assert "nav_like 0" in line and "nav 0" in line and "date_names" in line and "press_via" in line, line


def test_form_open_knows_the_real_forms_kinds():
    from voxling.win.uia import PageItems

    def page(*rows):
        out = PageItems()
        out.items = [Element(n, role, name, screen_rect=(10, 10 * n, 80, 20)) for n, (role, name) in enumerate(rows, 1)]
        return out

    form = (("field", "Add title"), ("combobox", "Start date"), ("combobox", "Start time"))
    assert cc.form_open(page(*form))  # its title, its day and its time: a form, whatever its Save is
    assert cc.form_open(page(*form[:2], ("menuitem", "Save")))
    assert cc.form_open(page(*form[:2], ("text", "Save")))
    assert cc.form_open(page(*form[:2], ("button", "Save (Ctrl+S)")))
    assert not cc.form_open(page(("field", "Search by title"), ("button", "Save")))
    assert not cc.form_open(page(*form[1:], ("button", "Save")))
    assert events.save_button(page(("menuitem", "Save")).items) is not None
    assert events.save_button(page(("button", "Send")).items) is None
    assert events.save_button(page(("button", "Save as template")).items) is None


def test_in_the_tab_a_form_whose_controls_only_come_in_part_is_filled_in_and_saved(monkeypatch, caplog):
    """A real Chrome with every such reading cut short: the form was read from its page and then not filled in, because
    the steps that fill it asked for the controls the other way and got nothing."""
    page = Window(kind="fields", cut_form=True)
    desk = Desk(App(page, browser="chrome"), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say(app="teams_web")
    assert out.get("verified") is True and MADE in page.entries and not desk.app.launched, (out, caplog.text[-500:])
    assert "its page shows the form" in caplog.text and page.pressed.count("Save") == 1


# =========================================================================== 6. the second check against the real Teams
#
# 24 Dec 2026, 18:06 (the Teams app, started by the check, the PC unattended): the form opened, read right and was saved,
# and the form closed. Teams showed its chat again. Its Calendar button, known by its id, took the press of UI Automation
# ("press ok", by Invoke) and the window stayed as it was, in that look and in the three after it. The first look said
# "its Calendar view opened, but its day could not be told": the window had still been drawing when the button was
# pressed. So nothing could be confirmed or deleted, and the check's own event stayed on the calendar.


def test_a_calendar_button_that_takes_the_press_and_does_nothing_is_clicked_and_the_event_is_found(clicks_on, monkeypatch, caplog):
    window = Window(showing=False, dead_calendar=True, click_opens=True, kind="fields")
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say()
    assert out["verified"] is True and out["data"]["saved"] is True, out
    assert window.pressed.count("Calendar") == 1 and window.clicked == ["Calendar"], (window.pressed, window.clicked)
    assert MADE in window.entries and window.pressed.count("Save") == 1
    look = looks(caplog)[0]
    assert len(looks(caplog)) == 2 and "calendar_ways press:same+click:view" in look and "calendar_way click" in look, look


def test_the_way_that_opened_the_calendar_comes_first_the_next_time(clicks_on, monkeypatch, caplog):
    """The press that does nothing costs its wait each time: after a click opened the view, the next look clicks."""
    window = Window([MADE], showing=False, dead_calendar=True, click_opens=True)
    desk = Desk(App(window), monkeypatch)
    assert desk.check("is the dummy event on my calendar on Friday the 1st at 7 pm", title=TITLE, when=WHEN)["verified"] is True
    window.showing = False  # the user went back to the chat
    with caplog.at_level(logging.INFO, logger="voxling"):
        again = desk.check("and now?", title=TITLE, when=WHEN)
    assert again["verified"] is True, again
    assert window.pressed.count("Calendar") == 1 and window.clicked == ["Calendar", "Calendar"], (window.pressed, window.clicked)
    assert "calendar_ways click:view" in looks(caplog)[-1]
    # ... and a button whose own press works again is pressed, with nothing kept
    window.showing, window.dead_calendar = False, False
    monkeypatch.setattr(window, "click_opens", False)
    assert desk.check("once more", title=TITLE, when=WHEN)["verified"] is True
    assert "click" not in cc._WORKED.values(), cc._WORKED  # its press is what comes first again


def test_when_no_way_opens_the_calendar_it_is_said_once_and_never_as_opened(clicks_on, monkeypatch, caplog):
    """"the form closed after Save, but its Calendar view opened, but its day could not be told", next to three looks that
    said it did not open: the user would have heard both."""
    window = Window(showing=False, dead_calendar=True, kind="fields", settles=3)
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say()
    text = out["summary"]
    assert MADE in window.entries and out["data"].get("unconfirmed") and "verified" not in out, out
    assert window.pressed.count("Calendar") == 1 and window.clicked == ["Calendar"]  # each way once, and no more
    assert "its Calendar view did not open: its Calendar button was pressed and clicked, and the window stayed as it was" in text
    assert text.count("the form closed") == 1 and "view opened" not in text and "could not be told" not in text, text
    look = looks(caplog)[0]
    assert "calendar_ways press:same+click:same" in look and "changed_after_press False" in look, look
    # ... and the check right after says the same thing, once
    again = desk.check()
    assert "did not open" in again["summary"] and "view opened" not in again["summary"], again
    assert " but " not in again["data"]["why"] and again["summary"].count("did not open") == 1, again


def test_a_window_that_is_still_drawing_is_not_a_calendar_button_that_worked(clicks_on, monkeypatch, caplog):
    """The form was closing while the button was pressed: the window changed, and not for the button. It is waited for
    first, so the press is judged by what it changed, and the click still gets its turn."""
    window = Window(showing=False, dead_calendar=True, click_opens=True, kind="fields", settles=3)
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say()
    assert out["verified"] is True and window.clicked == ["Calendar"], (out, looks(caplog))
    assert "press:same+click:view" in looks(caplog)[0]


def test_a_window_that_changed_and_shows_no_calendar_is_never_told_as_opened():
    """The button opened something Voxling can't read as a calendar: said as that, and nothing more is pressed in it."""
    cal = Window([MADE], showing=False, dead_calendar=True)
    page, real = cal.page, cal.press

    def other(*a, **k):
        out = page(*a, **k)
        if "Calendar" in cal.pressed:  # something else shows now
            out.items += [Element(4000 + i, "text", f"panel {i}", screen_rect=(300, 300 + i, 200, 1), ref=(cal, "panel"))
                          for i in range(60)]
        return out

    cal.page, cal.press = other, real
    got = cc.look(cal, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "unknown" and "did not open" in got.why and "the window changed" in got.why, got.why
    assert "opened" not in got.why.replace("did not open", "") and cal.clicked == [] and cal.pressed.count("Calendar") == 1
    assert got.facts["calendar_ways"] == "press:changed" and got.facts["changed_after_press"] is True


def test_next_and_previous_that_take_the_press_and_do_nothing_are_clicked(clicks_on, monkeypatch, caplog):
    """What holds for the Calendar button can hold for the calendar's own buttons: the day is still got to."""
    window = Window([MADE], dead_moves=True)
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.check("is the dummy event on my calendar on Friday the 1st at 7 pm", title=TITLE, when=WHEN)
    assert out["verified"] is True and window.at == date(2026, 12, 31), (out, looks(caplog))
    assert len(window.clicked) == 1 and "moves_lost 1" in looks(caplog)[0] and "moves_way click" in looks(caplog)[0]
    window.at = TODAY
    assert desk.check("and again", title=TITLE, when=WHEN)["verified"] is True
    assert len(window.clicked) == 2 and len(window.pressed) == 1, "the way that moved it comes first the next time"


def test_show_me_that_day_opens_the_calendar_by_a_click_when_the_press_does_nothing(clicks_on, monkeypatch):
    window = Window(showing=False, dead_calendar=True, click_opens=True)
    out = Desk(App(window), monkeypatch).check("open my Teams calendar on Friday the 1st, I want to see it", when="Friday 1 January")
    assert out["ok"] and out["data"]["shown"] is True and window.clicked == ["Calendar"], out


def test_a_click_goes_to_the_window_alone_and_only_while_the_control_is_where_it_was(clicks_on, monkeypatch):
    """``WindowReader.click``: nothing is sent for a control that moved or is gone since it was read, or that has no
    place on the screen. (Its whole order: ``tests/test_teams_calendar_click.py``.)"""
    from tests.click_page import Page, reader_on

    page = Page()
    page.is_current = lambda item: item.n != 2
    reader = reader_on(monkeypatch, page)
    there = Element(1, "button", "Calendar", screen_rect=(10, 100, 80, 50))
    assert reader.click(5, there) is True and page.got() == ["move", "down", "up"] and reader.last_to == "inner"
    assert reader.click(5, Element(2, "button", "Calendar", screen_rect=(10, 100, 80, 50))) is False and reader.last_why == "moved"
    assert reader.click(5, Element(3, "button", "Calendar", screen_rect=(0, 0, 0, 0))) is False and len(page.got()) == 3


def test_in_the_tab_a_calendar_button_that_ignores_the_press_is_clicked_and_the_event_is_made_there(clicks_on, monkeypatch, caplog):
    """The first check against the real Teams, in Chrome: one press, "the Calendar view did not open in the tab", and the
    event went through Teams' link into one more tab."""
    page = Window(hwnd=9, kind="fields", showing=False, dead_calendar=True, click_opens=True)
    desk = Desk(App(page, browser="chrome"), monkeypatch, front=chrome())
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say(app="teams_web")
    assert out["verified"] is True and MADE in page.entries and not desk.app.launched, (out, desk.app.launched)
    assert page.clicked == ["Calendar"] and page.pressed[:2] == ["Calendar", "new event"], (page.clicked, page.pressed)
    seen = [r.getMessage() for r in caplog.records if r.getMessage().startswith("calendar view:")]
    assert len(seen) == 1 and "showing" in seen[0] and "calendar_ways press:same+click:view" in seen[0], seen
    assert TITLE not in seen[0]


# =========================================================================== 7. the third check against the real Teams
#
# 24 Dec 2026, 18:57: the Calendar view opened by the click, the event was made, found on its day and deleted. But the
# make ended "could not be confirmed" after 12.7 s, with the event on its day three seconds later: it was not there for
# the seven seconds of the look after Save, and it was there once the week had been left and come back to. And every
# look that found nothing said "the calendar hides some of that day's events": the real Teams has a "+N more" somewhere
# in every week it shows, whatever it belongs to.


def test_an_event_that_shows_once_its_week_is_drawn_again_is_confirmed_in_the_same_look(monkeypatch, caplog):
    window = Window(hwnd=5, kind="fields", shows_on_load=2)
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say(app="teams")
    assert out["verified"] is True and out["data"]["saved"] is True and MADE in window.entries, out
    seen = looks(caplog)
    assert len(seen) == 1 and "found" in seen[0] and "reloads 1" in seen[0], seen  # one look: a turn away, and back
    assert window.pressed.count("Save") == 1


def test_an_event_that_takes_its_time_is_found_on_one_more_look_at_its_day(monkeypatch, caplog):
    """Not there for the whole first look, turn or no turn; there by the time today was looked at for it."""
    window = Window(hwnd=5, kind="fields", shows_after_today=True)
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say(app="teams")
    assert out["verified"] is True and out["data"]["saved"] is True and not out["data"].get("unconfirmed"), out
    seen = looks(caplog)
    assert [line.split()[2] for line in seen] == ["absent", "absent", "found"], seen  # its day, today, its day once more
    assert window.pressed.count("Save") == 1 and window.entries.count(MADE) == 1  # looked for again, never made again


def test_an_event_that_never_shows_is_still_not_confirmed_and_is_not_made_again(monkeypatch, caplog):
    window = Window(hwnd=5, kind="fields", shows_on_load=99)
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say(app="teams")
    assert out.get("verified") is not True and out["data"].get("unconfirmed") and not out["data"].get("saved"), out
    assert len(looks(caplog)) == 3 and window.pressed.count("Save") == 1


OTHER = at(DAY, "19:00", "20:00", "Review")  # another event of that day, at that very time


@pytest.mark.parametrize("where", ["above", "other day"])
def test_a_more_that_can_not_hide_the_event_does_not_keep_the_look_from_saying_not_there(monkeypatch, caplog, where):
    """The real Teams, 23 and 24 Dec 2026: "+N more" somewhere in every week, and so never "not there". One that is
    proven to be elsewhere is set aside: above the hours that were read, or under another day's heading."""
    window = Window([OTHER], hwnd=5, kind="fields", more_at=where, heads=True)
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.check("is the dummy event on my Teams calendar?", title=TITLE, when=WHEN, app="teams")
    seen = looks(caplog)  # one look for each name it can have ("dummy event", "dummy")
    assert seen and all(line.split()[2] == "absent" and "collapsed" not in line for line in seen), seen
    assert "more all 1" in seen[0] and "on_day" not in seen[0], seen  # where it is, in counts
    assert out["data"].get("found") is False and "Day" not in window.pressed, out


@pytest.mark.parametrize("where,told", [("side", "beside 1"), ("event", "in_box 1")])
def test_a_more_that_is_only_placed_elsewhere_still_counts_for_the_day(monkeypatch, caplog, where, told):
    """Where it is drawn proves nothing: beside the hours, or in an event's own box (the box of the meeting that
    follows is where a fold under the event before it lies). The review of 2d63725."""
    window = Window([OTHER], hwnd=5, kind="fields", more_at=where, heads=True)
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.check("is the dummy event on my Teams calendar?", title=TITLE, when=WHEN, app="teams")
    seen = looks(caplog)
    assert seen[0].split()[2] == "unknown" and "collapsed True" in seen[0] and f"on_day 1 {told}" in seen[0], seen
    assert out["data"].get("found") is None and out["summary"].startswith("Not known"), out


def test_a_more_on_the_day_itself_still_keeps_it_from_saying_not_there(monkeypatch, caplog):
    window = Window([OTHER], hwnd=5, kind="fields", more_at="day", heads=True)
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.check("is the dummy event on my Teams calendar?", title=TITLE, when=WHEN, app="teams")
    seen = looks(caplog)
    assert seen[0].split()[2] == "unknown" and "collapsed True" in seen[0] and "on_day 1" in seen[0], seen
    assert "day_view none" in seen[0] and out["data"].get("found") is None and out["summary"].startswith("Not known"), out


def test_a_more_whose_place_the_page_does_not_tell_counts_for_the_day(monkeypatch):
    """No heading says which day a column is: then it may be the event's."""
    window = Window([OTHER], hwnd=5, kind="fields", more_at="other day")  # no headings
    got = cc.look(App(window), 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "unknown" and got.facts["collapsed"] is True and "on_day 1" in got.facts["more"], got


@pytest.mark.parametrize("how", ["button", "list", "list by a click"])
def test_events_at_one_time_that_the_week_folds_away_are_looked_for_in_the_day_view(clicks_on, monkeypatch, caplog, how):
    """An event of the same day at the same time was there before (what an earlier run had left): the week shows one
    of them and "+1 more". Found in the Day view, never "not there" from the week. In a real Chrome the button that
    opens the list of views took the press of UI Automation and opened nothing: it is clicked then."""
    window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, day_button=how == "button",
                    view_list=how != "button", dead_views=how == "list by a click")
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.check("is the dummy event on my Teams calendar?", title=TITLE, when=WHEN, app="teams")
    seen = looks(caplog)
    assert out["verified"] is True and out["data"]["found"] is True, (out, seen)
    assert len(seen) == 1 and "folded week" in seen[0] and f"day_view {how.split()[0]}" in seen[0] and "view day" in seen[0], seen
    assert window.view == "day" and window.list_open is False
    # the way that opened the list comes first for Day in it
    assert window.clicked == (["views", "Day"] if how == "list by a click" else []), window.clicked


def test_an_event_that_is_not_among_the_folded_ones_is_not_there_once_the_day_view_was_read(monkeypatch, caplog):
    third = at(DAY, "19:00", "20:00", "Standup")
    window = Window([OTHER, third], hwnd=5, kind="fields", folds=True, heads=True, day_button=True)
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.check("is the dummy event on my Teams calendar?", title=TITLE, when=WHEN, app="teams")
    seen = looks(caplog)
    assert seen[0].split()[2] == "absent" and "folded week" in seen[0] and "day_view button" in seen[0], seen
    assert all(line.split()[2] == "absent" for line in seen) and window.pressed.count("Day") == 1, seen
    assert out["data"].get("found") is False and window.view == "week", out  # and the week it had is back


def test_a_list_of_views_without_day_is_shut_again_and_nothing_is_said_of_the_day(monkeypatch):
    window = Window([OTHER, MADE], hwnd=5, kind="fields", folds=True, heads=True, view_list=True)
    app = App(window)
    real = window._more

    def no_day(out):  # the list as this Teams has it: no Day in it
        real(out)
        out.items = [i for i in out.items if i.name != "Day"]

    window._more = no_day
    got = cc.look(app, 5, TITLE, DAY, "19:00", today=TODAY)
    assert got.state == "unknown" and got.facts["day_view"] == "list without Day", got
    assert window.pressed.count("views") == 2 and window.clicked == []  # shut by the control and the way that opened it
    assert window.list_open is False and window.view == "week" and not got.aside


def test_a_new_event_behind_another_of_that_time_is_confirmed_in_the_day_view(monkeypatch, caplog):
    """The next real run, if what the second one left is still there: same day, same time."""
    window = Window([OTHER], at=DAY, hwnd=5, kind="fields", folds=True, heads=True, view_list=True)
    desk = Desk(App(window), monkeypatch)
    with caplog.at_level(logging.INFO, logger="voxling"):
        out = desk.say(app="teams")
    seen = looks(caplog)
    assert out["verified"] is True and out["data"]["saved"] is True, (out, seen)
    assert len(seen) == 1 and "folded week" in seen[0] and "reloads" not in seen[0], seen  # one look, and no turn for it
    assert window.entries == [OTHER, MADE] and window.pressed.count("Save") == 1
    # a look that only confirms the save leaves the calendar in the view it had, with its list of views shut
    assert window.view == "week" and window.list_open is False and "view_back list" in seen[0], seen
