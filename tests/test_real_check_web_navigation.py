"""The guards of ``scripts/real_checks/web_navigation.py``, on made-up windows.

That check opens real web pages in a browser window of its own while the user is away. These tests never run it for
real (``--real`` refuses under pytest): they try what its guards let through and what they stop."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "real_checks" / "web_navigation.py"

# The parts "press" and "type" are checked with pressing and typing switched on; the last tests here are about a
# release that has them switched off.
pytestmark = pytest.mark.usefixtures("press_and_type_on")
THEIRS, OURS = 99, 50
ALLOWED = {"youtube.com", "google.com", "example.com"}


@pytest.fixture(scope="module")
def nav():
    spec = importlib.util.spec_from_file_location("real_check_web_navigation", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop(spec.name, None)


class FakeWin:
    """Windows, made up: the user's own browser window is open, and nobody has touched the PC for ten minutes."""

    def __init__(self) -> None:
        self.idle, self.touch, self.lock, self.full = 600.0, 1000, False, False
        self.infront, self.wins = THEIRS, {THEIRS: "The user's own page"}
        self.started: list[list[str]] = []
        self.closed: list[int] = []
        self.clock, self.at = 700_000, (400, 300)
        self.gives_front, self.opens_window, self.closes = True, True, True
        self.screen, self.placed = (0, 0, 1920, 1040), []

    def last_input(self): return self.touch
    def now(self): return self.clock
    def pointer(self): return self.at
    def idle_s(self): return self.idle
    def locked(self): return self.lock
    def busy_screen(self): return self.full
    def front(self): return self.infront
    def there(self, hwnd): return hwnd in self.wins

    def browser_windows(self, key):
        order = sorted(self.wins, key=lambda h: h != self.infront)
        return [SimpleNamespace(hwnd=h, app=key, title=self.wins[h]) for h in order]

    def start(self, command):
        self.started.append(list(command))
        if "--new-window" in command and self.opens_window:
            self.wins[OURS] = "A page"
            self.infront = OURS

    def work_area(self): return self.screen

    def place(self, hwnd, left, top, width, height):
        self.placed.append((hwnd, left, top, width, height))
        return True

    def to_front(self, hwnd):
        if self.gives_front:
            self.infront = hwnd
        return self.infront == hwnd

    def close(self, hwnd):
        self.closed.append(hwnd)
        if self.closes:
            self.wins.pop(hwnd, None)


def guard_of(nav, win, key="chrome", private=True):
    browser = SimpleNamespace(key=key, label="A browser", exe=key + ".exe")
    presence = nav.Presence(win)
    assert presence.why_not() == ""
    return nav.Guard(win, presence, browser, ALLOWED, private)


def test_without_real_it_only_says_what_it_would_do(nav, capsys):
    assert nav.main([]) == 0
    said = capsys.readouterr().out
    assert "Without --real nothing is touched" in said and "signs in nowhere" in said and "opens no advert" in said
    assert "PRIVATE browser window" in said and "nothing stays in the browser's history" in said


def test_real_refuses_under_pytest(nav, capsys):
    assert nav.main(["--real"]) == 2
    assert "does not run under pytest" in capsys.readouterr().out


@pytest.mark.parametrize("url, why", [
    ("https://www.youtube.com/results?search_query=lighthouse", ""),
    ("https://www.youtube.com/watch?v=abcdefghijk", ""),
    ("https://news.example.com/world/a-story-about-the-port-20261230", ""),
    ("https://www.google.com/search?q=lighthouse&start=10", ""),
    ("https://www.youtube.com/@somebody", "a YouTube page that is neither its results nor a video"),
    ("https://www.googleadservices.com/pagead/aclk?adurl=https://example.com/", "an advert's address"),
    ("https://www.google.com/aclk?sa=l&adurl=https://example.com/", "an advert's address"),
    ("https://accounts.google.com/ServiceLogin", "a sign-in page"),
    ("https://news.example.com/account/login", "a sign-in page"),
    ("https://other.example.net/", "a site the check does not open"),
    ("http://news.example.com/a-story", "not a secure web address"),
    ("file:///C:/notes.txt", "not a secure web address"),
])
def test_only_the_pages_the_check_is_about_are_opened(nav, url, why):
    assert nav.may_open(url, ALLOWED) == why


def test_the_first_page_opens_a_window_of_its_own_and_only_that_one_is_read_or_closed(nav):
    win = FakeWin()
    guard = guard_of(nav, win)
    assert guard.windows() == []  # before it has a window, the skills are shown none: not the user's
    assert guard.launch(None, "https://www.youtube.com/watch?v=abcdefghijk") == (True, "Opened")
    assert win.started == [["chrome.exe", "--incognito", "--new-window", "https://www.youtube.com/watch?v=abcdefghijk"]]
    assert guard.hwnd == OURS and [w.hwnd for w in guard.windows()] == [OURS]
    guard.launch(None, "https://www.youtube.com/results?search_query=lighthouse")
    assert win.started[-1] == ["chrome.exe", "--incognito", "https://www.youtube.com/results?search_query=lighthouse"]
    assert guard.opened == ["youtube video", "youtube results"]
    assert guard.close() == "" and win.closed == [OURS] and THEIRS in win.wins


def test_the_window_is_a_private_one_unless_the_users_profile_is_asked_for(nav):
    edge = guard_of(nav, FakeWin(), key="msedge")
    edge.launch(None, "https://www.youtube.com/watch?v=abcdefghijk")
    assert edge.win.started == [["msedge.exe", "--inprivate", "--new-window", "https://www.youtube.com/watch?v=abcdefghijk"]]
    own = guard_of(nav, FakeWin(), private=False)
    own.launch(None, "https://www.youtube.com/watch?v=abcdefghijk")
    assert own.win.started == [["chrome.exe", "--new-window", "https://www.youtube.com/watch?v=abcdefghijk"]]


def test_no_tab_is_opened_while_another_window_is_in_front(nav):
    win = FakeWin()
    guard = guard_of(nav, win)
    guard.launch(None, "https://www.youtube.com/watch?v=abcdefghijk")
    win.infront, win.gives_front = THEIRS, False  # the user's window came up and Windows keeps it there
    with pytest.raises(nav.Stop, match="another window came to the front"):
        guard.launch(None, "https://www.youtube.com/results?search_query=lighthouse")
    assert len(win.started) == 1  # nothing landed in the user's window
    win.gives_front = True  # when its own window can be brought to the front, the tab goes there
    guard.launch(None, "https://www.youtube.com/results?search_query=lighthouse")
    assert win.infront == OURS and len(win.started) == 2


def test_an_advert_or_a_sign_in_page_stops_the_run_before_anything_opens(nav):
    win = FakeWin()
    guard = guard_of(nav, win)
    for url in ("https://www.google.com/aclk?sa=l&adurl=https://example.com/", "https://accounts.google.com/ServiceLogin"):
        with pytest.raises(nav.Stop, match="was not opened"):
            guard.launch(None, url)
    assert win.started == [] and guard.hwnd == 0 and guard.close() == ""


def test_a_browser_that_shows_no_new_window_stops_the_run(nav, monkeypatch):
    win = FakeWin()
    win.opens_window = False
    monkeypatch.setattr(nav, "OPEN_S", 0.3)
    guard = guard_of(nav, win)
    with pytest.raises(nav.Stop, match="no new window"):
        guard.launch(None, "https://www.youtube.com/watch?v=abcdefghijk")
    assert guard.windows() == [] and win.closed == []  # the user's window is never taken for its own


def test_nothing_on_a_page_is_ever_pressed(nav):
    guard = guard_of(nav, FakeWin())
    reads = nav.NoPress(SimpleNamespace(document_links=lambda hwnd, limit: {"url": "x"}, act=lambda *a: pytest.fail("pressed")), guard)
    assert reads.document_links(1, 1) == {"url": "x"}  # reading goes through
    for action in ("invoke", "toggle", "select", "expand", "set_value", "focus", "scroll"):
        with pytest.raises(nav.Stop, match="a part that presses nothing"):  # the four older parts: not even a harmless one
            reads.act(SimpleNamespace(role="button", name="Show more"), action)
    assert guard.refused == 7 and guard.pressed == [] and guard.typed == 0 and guard.posted == []


class Page:
    """What the check's window shows, made up: every act that reaches the real browser is written down."""

    def __init__(self, parents=()):
        self.done: list[tuple] = []
        self._parents = None if parents is None else list(parents)

    def act(self, element, action, text=""):
        self.done.append((element.name, action, text))
        return SimpleNamespace(ok=True)

    def parents(self, element, limit=6, page=False):
        assert page  # asked for what it sits in below the page itself: the page's own title is no part of it
        return None if self._parents is None else list(self._parents)


def thing(role, name, automation_id=""):
    return SimpleNamespace(role=role, name=name, automation_id=automation_id)


WIKI = "https://en.example.org/wiki/Lighthouse"
PLAIN = {"fields": [("Search the encyclopedia", "searchInput")], "form": 0, "state": "", "secure": 0,
         "search": True}  # a reading page on which nothing is typed, ticked or chosen


def acting(nav, typing="", around=PLAIN):
    guard = guard_of(nav, FakeWin())
    guard.hwnd, guard.acting, guard.typing = OURS, True, typing
    guard.address = lambda: WIKI
    guard.around = None if around is None else dict(around)  # what the check read of the page before the part
    return guard


@pytest.mark.parametrize("role, name, cls", [
    ("button", "Main menu", "menu"), ("button", "Show more", "expand"), ("tab", "Reviews", "tab"),
    ("button", "Toggle the table of contents", "expand"), ("button", "القائمة", "menu"),
    ("button", "Afficher plus", "expand")])
def test_a_press_goes_through_only_when_the_checks_own_classification_calls_it_harmless(nav, role, name, cls):
    guard, page = acting(nav), Page(parents=[("group", "Site"), ("group", "")])
    assert nav.NoPress(page, guard).act(thing(role, name), "invoke").ok
    assert page.done == [(name, "invoke", "")] and guard.pressed == [cls] and guard.refused == 0
    assert nav.may_press(role, name, (), WIKI, PLAIN) == ("", cls)
    # ... and only when everything agrees: with the page's address, what the control sits in, or what the page holds
    # not known, with anything typed, ticked or chosen on the page, with a password box on it, or on a page that
    # is about money
    for parents, address, around in ((None, WIKI, PLAIN), ((), WIKI, None), ((), "", PLAIN),
                                     ((), WIKI, {**PLAIN, "form": 2, "state": "a field holds text"}),
                                     ((), WIKI, {**PLAIN, "form": 3, "state": "an option is chosen"}),
                                     ((), WIKI, {**PLAIN, "secure": 1}),
                                     ((), "https://pay.example.com/checkout", PLAIN)):
        assert nav.may_press(role, name, parents, address, around)[0] != "", (parents, address, around)


@pytest.mark.parametrize("what", ["what it sits in", "what the page holds"])
def test_a_control_whose_surroundings_the_check_could_not_read_is_not_pressed(nav, what):
    guard = acting(nav, around=PLAIN if what == "what it sits in" else None)
    page = Page(parents=None if what == "what it sits in" else [])
    with pytest.raises(nav.Stop, match="could not be read"):
        nav.NoPress(page, guard).act(thing("button", "Show more"), "invoke")
    assert page.done == [] and guard.pressed == [] and guard.refused == 1


@pytest.mark.parametrize("role, name", [
    ("button", "Buy now"), ("button", "Add to cart"), ("button", "Sign in"), ("button", "Log out"), ("button", "Send"),
    ("button", "Delete"), ("button", "Save"), ("button", "Accept all"), ("button", "I agree"), ("button", "Download"),
    ("button", "Subscribe"), ("button", "Frobnicate"), ("button", ""), ("checkbox", "Remember me"),
    ("button", "Next"), ("button", "Search"), ("button", "Sort by"), ("button", "Play"), ("checkbox", "Organic"),
    ("button", "Hide"), ("button", "Close"), ("button", "Cancel"), ("button", "Skip"), ("button", "Later"),
    ("tab", "Approve"), ("button", "Add more"), ("button", "Show more and subscribe"), ("radio", "Show more"),
    ("link", "Show more"), ("link", "A made-up story"), ("button", "إرسال"), ("button", "Acheter"), ("button", "Opslaan")])
def test_every_other_press_is_refused_and_ends_the_run(nav, role, name):
    guard, page = acting(nav), Page()
    for action in ("invoke", "toggle", "select", "expand"):
        with pytest.raises(nav.Stop, match="only what its own classification calls harmless"):
            nav.NoPress(page, guard).act(thing(role, name), action)
    assert page.done == [] and guard.refused == 4 and guard.pressed == []
    assert nav.may_press(role, name, (), WIKI, PLAIN)[0] != ""


def test_a_harmless_looking_control_on_a_checkout_page_is_refused(nav):
    guard, page = acting(nav), Page()
    guard.address = lambda: "https://pay.example.com/checkout"
    with pytest.raises(nav.Stop):
        nav.NoPress(page, guard).act(thing("button", "Next"), "invoke")
    assert nav.may_press("button", "Show more payment options", (), WIKI, PLAIN)[0]
    assert nav.may_press("button", "Close account", (), WIKI, PLAIN)[0]
    assert nav.may_press("button", "Show more", (), "https://pay.example.com/checkout", PLAIN)[0]
    assert nav.may_press("button", "Show more", (), WIKI, {**PLAIN, "fields": [("Card number", "")]})[0]  # by its fields
    assert page.done == []


def test_a_control_that_cannot_be_classified_is_not_pressed(nav, monkeypatch):
    from voxling.skills import web_safe

    monkeypatch.setattr(web_safe, "classify_press", lambda *a, **k: 1 / 0)
    assert nav.may_press("button", "Show more", (), WIKI, PLAIN) == ("it could not be classified", "unknown")
    assert nav.may_press("button", "Show more") == (
        "what it sits in, or what the page holds, could not be read", "unknown")  # nothing was read: nothing is known
    guard = acting(nav)

    class Broken(Page):
        def parents(self, element, limit=6, page=False):
            raise OSError("the browser did not answer")
    monkeypatch.undo()
    page = Broken()
    for name in ("Show more", "Tools"):  # its own words are not enough: what it sits in has to be read as well
        with pytest.raises(nav.Stop):
            nav.NoPress(page, guard).act(thing("button", name), "invoke")
    assert page.done == [] and guard.pressed == []


def test_bringing_a_thing_into_view_presses_nothing_and_goes_through(nav):
    guard, page = acting(nav), Page()
    assert nav.NoPress(page, guard).act(thing("text", "History"), "scroll").ok
    assert page.done == [("History", "scroll", "")] and guard.pressed == [] and guard.refused == 0
    with pytest.raises(nav.Stop):  # "scroll down" on an element is an act the check does not ask for
        nav.NoPress(page, guard).act(thing("text", "History"), "scroll", "down")


def test_the_pages_own_scrolling_moves_only_the_checks_window_and_only_in_a_part_about_it(nav):
    moved: list[tuple] = []
    real = SimpleNamespace(page_scroll=lambda hwnd, percent=None, pages=0.0: moved.append(("page", hwnd, percent, pages)) or {"at": 1.0},
                           scroll_percent=lambda el, percent: moved.append(("panel", percent)) or True,
                           scroll_to_heading=lambda hwnd, text: moved.append(("heading", hwnd, text)) or True)
    guard = acting(nav)
    reads = nav.NoPress(real, guard)
    assert reads.page_scroll(OURS, 100.0) == {"at": 1.0} and reads.page_scroll(OURS, None, 0.9)
    assert reads.scroll_to_heading(OURS, "History") and reads.scroll_percent(object(), 50.0)
    assert reads.page_scroll(THEIRS) == {"at": 1.0}  # asking where a page is moves nothing
    assert len(moved) == 5 and guard.refused == 0
    for act in (lambda: reads.page_scroll(THEIRS, 100.0), lambda: reads.scroll_to_heading(THEIRS, "History")):
        with pytest.raises(nav.Stop, match="a window that is not the check's"):
            act()
    quiet = guard_of(nav, FakeWin())  # one of the four older parts
    quiet.hwnd = OURS
    reads = nav.NoPress(real, quiet)
    for act in (lambda: reads.page_scroll(OURS, 0.0), lambda: reads.scroll_percent(object(), 0.0),
                lambda: reads.scroll_to_heading(OURS, "History")):
        with pytest.raises(nav.Stop, match="a part that only reads"):
            act()
    assert len(moved) == 5 and guard.refused == 2 and quiet.refused == 3


def test_text_goes_only_into_the_sites_search_box_and_only_the_checks_own_words(nav):
    guard, page = acting(nav, typing=nav.SITE_QUERY), Page()
    box = thing("field", "Search the encyclopedia")
    assert nav.NoPress(page, guard).act(box, "set_value", nav.SITE_QUERY).ok
    assert nav.NoPress(page, guard).act(box, "focus").ok
    assert page.done == [("Search the encyclopedia", "set_value", nav.SITE_QUERY), ("Search the encyclopedia", "focus", "")]
    assert guard.typed == 1 and guard.refused == 0
    assert nav.NoPress(page, guard).act(thing("button", "Search"), "invoke").ok  # the search box's own button, now
    for field, text in ((box, "other words"), (thing("field", "Email"), nav.SITE_QUERY),
                        (thing("field", "Password"), nav.SITE_QUERY), (thing("field", "Search", "password"), nav.SITE_QUERY),
                        (thing("field", "Comment"), nav.SITE_QUERY), (thing("button", "Search"), nav.SITE_QUERY)):
        with pytest.raises(nav.Stop):
            nav.NoPress(page, guard).act(field, "set_value", text)
    assert len(page.done) == 3 and guard.refused == 6
    quiet = acting(nav)  # a part that does not type: nothing is typed anywhere
    with pytest.raises(nav.Stop, match="not the site's search box"):
        nav.NoPress(page, quiet).act(box, "set_value", nav.SITE_QUERY)
    with pytest.raises(nav.Stop):
        nav.NoPress(page, quiet).act(thing("button", "Search"), "invoke")
    assert nav.may_type("Search the encyclopedia") and nav.may_type("ابحث") and not nav.may_type("Email")
    # the site's own name in the label is a search word on that site, and on no other
    assert nav.may_type("Search Wikipedia", "", nav.LONG) and not nav.may_type("Search Wikipedia", "", WIKI)
    assert not nav.may_type("", "searchInput")  # an id never makes a field the search box: only its own label does
    assert not nav.may_type("Search password") and not nav.may_type("Search", "otp-code")
    assert not nav.may_type("Find a colleague to message") and not nav.may_type("Search by email")
    assert not nav.may_type("Search people to invite") and not nav.may_type("Search contacts")


class Base:
    """``web_act.Hands``, made up: what would be posted to a window is written down."""

    sent: list[tuple] = []

    def keys(self, hwnd, key, times=1):
        Base.sent.append(("keys", hwnd, key, times))
        return True

    def wheel(self, hwnd, x, y, notches):
        Base.sent.append(("wheel", hwnd, notches))
        return True

    def click(self, hwnd, x, y):
        Base.sent.append(("click", hwnd, x, y))
        return True

    def write(self, hwnd, text, over):
        Base.sent.append(("write", hwnd, text))
        return True


def test_what_is_posted_goes_to_the_checks_own_window_and_to_no_other(nav):
    Base.sent = []
    guard = acting(nav)
    hands = nav.own_hands(guard, Base)()
    assert hands.keys(OURS, "end") and hands.keys(OURS, "pagedown", 2) and hands.wheel(OURS, 5, 5, -3)
    assert Base.sent == [("keys", OURS, "end", 1), ("keys", OURS, "pagedown", 2), ("wheel", OURS, -3)]
    assert guard.posted == ["end", "pagedown", "wheel"]
    for act in (lambda: hands.keys(THEIRS, "end"), lambda: hands.wheel(THEIRS, 5, 5, -3),
                lambda: hands.write(THEIRS, nav.SITE_QUERY, True), lambda: hands.keys(0, "home")):
        with pytest.raises(nav.Stop, match="a window that is not the check's"):
            act()
    assert len(Base.sent) == 3 and guard.refused == 4  # nothing reached the user's window


def test_a_click_is_never_posted_and_enter_and_typing_only_in_the_checks_own_search(nav):
    Base.sent = []
    guard = acting(nav)
    hands = nav.own_hands(guard, Base)()
    with pytest.raises(nav.Stop, match="clicks nothing"):
        hands.click(OURS, 10, 10)
    with pytest.raises(nav.Stop, match="Enter outside"):
        hands.keys(OURS, "enter")
    with pytest.raises(nav.Stop):
        hands.write(OURS, nav.SITE_QUERY, True)
    with pytest.raises(nav.Stop):
        hands.keys(OURS, "f5")
    assert Base.sent == [] and guard.refused == 4
    typing = acting(nav, typing=nav.SITE_QUERY)
    hands = nav.own_hands(typing, Base)()
    assert hands.write(OURS, nav.SITE_QUERY, True) and hands.keys(OURS, "enter")
    with pytest.raises(nav.Stop, match="not the check's own search words"):
        hands.write(OURS, "something else", True)
    with pytest.raises(nav.Stop, match="clicks nothing"):
        hands.click(OURS, 10, 10)
    assert Base.sent == [("write", OURS, nav.SITE_QUERY), ("keys", OURS, "enter", 1)]
    assert typing.posted == ["characters", "enter"]
    reading = guard_of(nav, FakeWin())  # a part that only reads posts nothing at all
    reading.hwnd = OURS
    hands = nav.own_hands(reading, Base)()
    for act in (lambda: hands.keys(OURS, "end"), lambda: hands.wheel(OURS, 1, 1, -1)):
        with pytest.raises(nav.Stop):
            act()
    assert len(Base.sent) == 2


def test_an_input_made_by_a_posted_key_is_counted_as_the_checks_own(nav):
    Base.sent = []
    win = FakeWin()
    guard = guard_of(nav, win)
    guard.hwnd, guard.acting = OURS, True

    class Touches(Base):
        def keys(self, hwnd, key, times=1):
            win.touch = win.clock  # Windows dates an input inside the check's own act
            return True
    hands = nav.own_hands(guard, Touches)()
    assert hands.keys(OURS, "end")
    guard.presence.look()
    assert guard.presence.own_inputs == 1  # the check's, not the user's
    win.clock += 5000
    win.touch = win.clock  # ... and one that comes later, by itself, is the user
    with pytest.raises(nav.Stop, match="the user is back"):
        hands.keys(OURS, "end")


def test_the_plan_names_the_four_newer_parts_and_what_they_may_do(nav, capsys):
    assert nav.NAMES[-5:] == ("scroll", "section", "probe", "press", "type")
    assert nav.main(["--only", "scroll,section,press,type"]) == 0
    said = capsys.readouterr().out
    assert "Parts of this run: scroll, section, press, type." in said
    assert "probe    reads, and presses and types NOTHING" in said and "--with-press-and-type switches them" in said
    for words in ("to the\n           bottom and back to the top", "refuses every press its own classification does not call harmless",
                  "messages posted to\n           its own window only", "no real mouse, no real keyboard"):
        assert words.replace("\n           ", " ") in " ".join(said.split()) or words in said, words
    assert "makes its own window narrower" in " ".join(said.split())
    assert nav.PRESSABLE == {"expand", "tab", "menu"} and nav.NARROW == (1000, 800, 640)
    assert nav.PRESS == ("Main menu", "Toggle the table of contents", "Show more")  # ("Hide" is no longer harmless)
    # what it means to press, it may press, on a reading page whose form holds nothing
    assert all(nav.may_press("button", name, (), WIKI, PLAIN)[0] == "" for name in nav.PRESS)
    # the search box's own button: only while the check runs its own search, and never on a page about money
    assert nav.may_press("button", "Search", (), WIKI, PLAIN, searching=True) == ("", "search")
    assert nav.may_press("button", "Search", (), WIKI, PLAIN)[0] != ""
    assert nav.may_press("button", "Search", (), "https://pay.example.com/checkout", PLAIN, searching=True)[0] != ""
    assert nav.may_press("button", "Search and add members", (), WIKI, PLAIN, searching=True)[0] != ""


def test_a_refusal_inside_a_skill_ends_the_run_even_when_the_skill_swallows_it(nav):
    import asyncio

    check = nav.Check(FakeWin(), Path("unused.json"), ("press",), SimpleNamespace(key="chrome", label="A browser", exe="x"),
                      nav.NEWS)
    check.guard = guard = acting(nav)
    check.presence = guard.presence
    check.registry = {"web.press": SimpleNamespace(params={"properties": {"text": {}}})}

    class Runner:
        async def call(self, name, args, mode, confirm):
            assert "browser" not in args  # only a skill that takes it is given the browser
            try:
                guard.refuse("to press a control (its class is pay, which the check does not press)")
            except nav.Stop:
                pass  # as a skill does that turns every error into "something went wrong"
            return {"ok": False}
    check.runner = Runner()
    with pytest.raises(nav.Stop, match="its class is pay"):
        asyncio.run(check.call("web.press", {"text": "Buy now"}))
    assert guard.refused == 1


def a_check(nav, guard):
    check = nav.Check(FakeWin(), Path("unused.json"), ("press",), SimpleNamespace(key="chrome", label="A browser", exe="x"),
                      nav.NEWS)
    check.guard, check.presence = guard, guard.presence
    check.registry = {name: SimpleNamespace(params={"properties": {"text": {}}}) for name in ("web.press", "web.type")}
    check.shown = lambda: WIKI
    check.on_the_long_page = lambda: None
    check.wait_for = lambda fits: WIKI
    return check


def test_the_check_reads_what_the_page_holds_itself_and_presses_nothing_when_it_cannot(nav, monkeypatch):
    from voxling.skills import web_act

    def item(role, name, ident=""):
        return SimpleNamespace(role=role, name=name, automation_id=ident)
    things = [item("field", "Search the encyclopedia", "searchInput"), item("field", "Your comment"),
              item("radio", "Small"), item("button", "Show more")]
    held = {"Your comment": "made-up words"}

    class Hands:
        def window(self):
            return (OURS, "chrome", "A made-up page")

        def read(self, hwnd):
            return SimpleNamespace(url=WIKI, items=list(things), offscreen=set(), scrollers=[], view=(0, 0, 800, 600),
                                   error="")

        def value(self, element):
            return held.get(element.name, "")

        def state(self, element):
            return chosen.get(element.name, "off")
    chosen: dict[str, str] = {}
    monkeypatch.setattr(web_act, "HANDS", Hands)
    guard = acting(nav, around=None)
    check = a_check(nav, guard)
    seen = check.look_around()
    assert seen == {"read": True, "take_an_answer": 2, "hold_text": 1, "holds_an_answer": "a field holds text",
                    "password_boxes": 0, "search_box": True, "things_by_kind": {"field": 2, "radio": 1, "button": 1},
                    "the_checks_controls": {"Main menu": [], "Toggle the table of contents": [], "Show more": ["button"]}}
    assert guard.around == {"fields": [("Search the encyclopedia", "searchInput"), ("Your comment", "")], "form": 2,
                            "state": "a field holds text", "secure": 0, "search": True}
    assert "made-up words" not in repr(guard.around) + repr(seen)  # what a field holds is counted, never kept
    assert "Your comment" not in repr(seen) and "Small" not in repr(seen)  # no word of the page is in the result
    with pytest.raises(nav.Stop):  # text in the page's form: even "Show more" is not pressed by the check
        nav.NoPress(Page(), guard).act(thing("button", "Show more"), "invoke")
    held.clear()
    chosen["Small"] = "on"  # an option that is chosen: the same
    assert check.look_around()["holds_an_answer"] == "an option is chosen"
    with pytest.raises(nav.Stop):
        nav.NoPress(Page(), guard).act(thing("button", "Show more"), "invoke")
    chosen.clear()
    assert check.look_around()["holds_an_answer"] == ""
    assert nav.NoPress(Page(), guard).act(thing("button", "Show more"), "invoke").ok
    for broken in ({"window": lambda self: (THEIRS, "chrome", "x")}, {"read": lambda self, hwnd: 1 / 0},
                   {"read": lambda self, hwnd: SimpleNamespace(error="no page")}):
        monkeypatch.setattr(web_act, "HANDS", type("Broken", (Hands,), broken))
        assert check.look_around() == {"read": False} and guard.around is None  # another window, or not readable
        with pytest.raises(nav.Stop, match="could not be read"):
            nav.NoPress(Page(), guard).act(thing("button", "Show more"), "invoke")


def test_a_press_or_a_search_the_skill_asks_about_first_is_said_so_in_the_result(nav):
    import asyncio

    guard = acting(nav)
    check = a_check(nav, guard)
    check.look_around = lambda: {"read": True, "take_an_answer": 0, "hold_text": 0, "holds_an_answer": "",
                                 "search_box": True}
    calls: list[tuple] = []

    class Runner:
        async def call(self, name, args, mode, confirm):
            calls.append((name, args.get("text")))
            assert await confirm({"kind": "privacy"}) is False  # the check never says yes
            return {"ok": False, "status": "declined", "data": {}}
    check.runner = Runner()
    part = asyncio.run(check.press())
    assert part["state"] == "nothing to pick" and part["asked_first"] == len(nav.PRESS) == part["tried"]
    assert part["why"] == "the skill asks first for every control the check may press on this page"
    assert [c[1] for c in calls] == list(nav.PRESS) and guard.pressed == [] and guard.refused == 0
    typed = asyncio.run(check.type_and_search())
    assert typed["state"] == "failed" and typed["asked_first"] is True and guard.typed == 0 and guard.posted == []
    assert typed["why"] == "the skill asked before running the site's own search"


@pytest.mark.parametrize("data, state", [
    ({"found": True, "moved": True, "via": "its heading", "heading": True, "from": 0, "to": 12}, "passed"),
    ({"found": True, "moved": False, "heading": True, "from": 12}, "passed"),  # the heading itself is in view
    ({"found": True, "moved": False}, "failed"),  # "in view" by a line of the contents list: the first real run
    ({"found": True, "moved": True, "via": "the item itself"}, "passed"),
    ({"found": False}, "nothing to pick")])
def test_a_part_called_in_view_counts_only_by_where_its_heading_stands(nav, data, state):
    import asyncio

    check = a_check(nav, acting(nav))
    check.registry = {"web.scroll": SimpleNamespace(params={"properties": {}})}

    class Runner:
        async def call(self, name, args, mode, confirm):
            assert (name, args) == ("web.scroll", {"to": check.section})
            return {"ok": data.get("found", False), "verified": True if data.get("found") else None, "data": data}
    check.runner = Runner()
    part = asyncio.run(check.to_section())
    assert part["state"] == state and part["by_its_heading"] == bool(data.get("heading"))
    assert ("why" in part) == (state != "passed") and part["from"] == data.get("from")


@pytest.mark.usefixtures("press_and_type_off")
def test_with_pressing_and_typing_switched_off_those_parts_are_left_out_not_failed(nav):
    for name in ("press", "type"):
        part = nav.left_out(name, False)
        assert part["state"] == nav.NOT_ON == "not switched on" and nav.went_well(part) and "features.py" in part["why"]
        assert nav.left_out(name, True) is None
    assert all(nav.left_out(name, False) is None for name in nav.NAMES if name not in ("press", "type"))
    assert not nav.went_well({"state": "failed"}) and not nav.went_well({"state": "nothing to pick"})


def test_the_check_sizes_only_its_own_window_narrower_to_press_and_wide_to_search(nav):
    """The page it presses on shows a few chosen display options in a wide window (so every button there asks, by
    the rule) and no search box in a narrow one: the check makes its own window fit the part."""
    import asyncio

    guard = acting(nav)
    check = a_check(nav, guard)
    win = check.win
    widths: list[int] = []

    def look():  # what the page holds depends on how wide the check's window is
        width = win.placed[-1][3]
        widths.append(width)
        return {"read": True, "holds_an_answer": "an option is chosen" if width > 900 else "", "search_box": width > 900}
    check.look_around = look

    class Runner:
        async def call(self, name, args, mode, confirm):
            if name == "web.press":
                return {"ok": True, "verified": True, "status": "done",
                        "data": {"pressed": True, "class": "menu", "role": "button", "via": "invoke", "changed": ["x"]}}
            return {"ok": True, "status": "done", "data": {"class": "search", "sent": "enter"}}
    check.runner = Runner()
    part = asyncio.run(check.press())
    assert part["state"] == "passed" and part["cls"] == "menu" and widths == [1000, 800]
    assert part["window"] == {"sized": True, "width": 800, "screen": 1920}
    check.page = WIKI
    check.wait_for = lambda fits: "https://en.example.org/wiki/Pharos"
    typed = asyncio.run(check.type_and_search())
    assert typed["state"] == "passed" and typed["window"]["width"] == 1920
    assert [p[0] for p in win.placed] == [OURS] * 3 and [p[3] for p in win.placed] == [1000, 800, 1920]
    # a page that holds an answer at every width: nothing is pressed, and the result says why in Voxling's own words
    check.look_around = lambda: {"read": True, "holds_an_answer": "an option is chosen", "search_box": False}
    calls: list[str] = []

    class Never:
        async def call(self, name, args, mode, confirm):
            calls.append(name)
            return {}
    check.runner = Never()
    part = asyncio.run(check.press())
    assert part["state"] == "nothing to pick" and "an option is chosen" in part["why"] and "every button asks first" in part["why"]
    typed = asyncio.run(check.type_and_search())
    assert typed["state"] == "nothing to pick" and "no search box" in typed["why"] and calls == []
    # a screen whose size Windows does not give, or no window of its own: nothing is sized
    win.screen = (0, 0, 0, 0)
    assert check.fit(1000) == {"sized": False}
    win.screen, guard.hwnd = (0, 0, 800, 600), 0
    assert check.fit() == {"sized": False}
    guard.hwnd = OURS
    assert check.fit(1000) == {"sized": True, "width": 800, "screen": 800}  # never wider than the screen


def test_it_does_not_start_while_the_pc_is_in_use_and_stops_at_the_first_touch(nav):
    win = FakeWin()
    win.idle = 5.0
    assert "was used 5 s ago" in nav.Presence(win).why_not()
    win.idle, win.lock = 600.0, True
    assert nav.Presence(win).why_not() == "the PC is locked"
    win.lock, win.full = False, True
    assert "full-screen" in nav.Presence(win).why_not()
    win.full = False
    presence = nav.Presence(win)
    assert presence.why_not() == ""
    presence.look()
    win.touch += 500  # a key or the mouse, outside any act of the check
    with pytest.raises(nav.Stop, match="the user is back"):
        presence.look()


def test_an_input_windows_makes_for_the_checks_own_act_is_not_the_user(nav):
    win = FakeWin()
    presence = nav.Presence(win)
    assert presence.why_not() == ""

    def act():
        win.clock += 40
        win.touch = win.clock  # Windows counts bringing a window to the front as an input
        win.clock += 10

    presence.own(act)
    presence.look()
    assert presence.own_inputs == 1
    win.touch, win.at = win.clock + 5, (10, 10)  # the pointer moved with it: that is a person
    with pytest.raises(nav.Stop, match="pointer moved"):
        presence.look()


def test_a_window_that_does_not_close_is_named(nav, monkeypatch):
    win = FakeWin()
    win.closes = False
    monkeypatch.setattr(nav, "CLOSE_S", 0.3)
    guard = guard_of(nav, win)
    guard.launch(None, "https://www.youtube.com/watch?v=abcdefghijk")
    assert "did not close" in guard.close() and win.closed == [OURS]


# ---- since the second real run: a result that explains itself, a part that only reads, and the check's own switch


def test_what_a_skill_measured_goes_into_the_result_only_as_numbers_kinds_and_short_plain_words(nav):
    trace = {"offered": ["ExpandCollapse", "LegacyIAccessible"], "chosen": "ExpandCollapse", "ok": False, "ended": "80004005",
             "before": {"things": 2394, "by_kind": {"link": 560, "button": 8}, "control_says": {"expanded": "closed"}},
             "error_at": "web_act._find_field:1723", "took": 0.42, "nothing": None,
             # what must never be there, were a skill ever to put it there:
             "a title": "Lighthouse \u2013 An Encyclopedia", "a line": "The first lighthouse was built at a made-up place; it is very old.",
             "an address": "https://en.example.org/wiki/Lighthouse?x=1", "a person": "reader@example.com",
             "Pharos (ancient)": 1, "deep": [[[[[["too deep"]]]]]]}
    out = nav.plain(trace)
    kept = {k: out[k] for k in ("offered", "chosen", "ok", "ended", "before", "error_at", "took", "nothing")}
    assert kept == {k: trace[k] for k in kept}
    for key in ("a title", "a line", "an address", "a person"):
        assert out[key] == "(left out)"
    assert "Pharos (ancient)" not in out and "too deep" not in repr(out)
    got = {"status": "failed", "questions": 2, "data": {"stopped": "press_not_taken", "trace": trace, "control": "Main menu",
                                                         "error_type": "KeyError", "error_at": "web_act._press:1830"}}
    why = nav.explained(got)
    assert why["status"] == "failed" and why["stopped"] == "press_not_taken" and why["questions"] == 2
    assert why["error_type"] == "KeyError" and why["error_at"] == "web_act._press:1830" and "Main menu" not in repr(why)
    assert nav.explained({}) == {"status": "", "stopped": "", "questions": 0}


def test_a_press_by_one_named_pattern_is_judged_exactly_as_any_press(nav):
    class Real(Page):
        def press_by(self, element, pattern, text=""):
            self.done.append((element.name, pattern, text))
            return SimpleNamespace(ok=True)
    # a part that presses nothing: not even a harmless one, by any pattern
    guard = guard_of(nav, FakeWin())
    with pytest.raises(nav.Stop, match="a part that presses nothing"):
        nav.NoPress(Real(), guard).press_by(thing("button", "Show more"), "Invoke")
    guard = acting(nav)
    page = Real()
    reads = nav.NoPress(page, guard)
    assert reads.press_by(thing("button", "Main menu"), "ExpandCollapse").ok
    assert page.done == [("Main menu", "ExpandCollapse", "")] and guard.pressed == ["menu"]  # by that pattern, once
    for role, name in (("button", "Buy now"), ("button", "Accept all"), ("link", "Show more"), ("checkbox", "Remember me")):
        guard = acting(nav)
        page = Real()
        with pytest.raises(nav.Stop):
            nav.NoPress(page, guard).press_by(thing(role, name), "Invoke")
        assert page.done == [] and guard.refused == 1 and guard.pressed == []
    guard = acting(nav, around=None)  # what the page holds was not read: nothing is pressed
    with pytest.raises(nav.Stop, match="could not be read"):
        nav.NoPress(Real(), guard).press_by(thing("button", "Main menu"), "ExpandCollapse")


@pytest.mark.usefixtures("press_and_type_off")
def test_the_check_switches_pressing_and_typing_on_for_its_own_run_only_and_puts_it_back(nav):
    from voxling.core import features
    from voxling.skills import web_act
    from voxling.skills.base import REGISTRY

    web_act.switch(False)
    assert not web_act.switched_on() and "web.press" not in REGISTRY and web_act.TRACE is False
    was = nav.for_this_run(False)  # without the flag: it only asks for what was measured
    assert was == (False, False) and not web_act.switched_on() and web_act.TRACE is True and "web.press" not in REGISTRY
    nav.as_it_was(was)
    assert web_act.TRACE is False
    was = nav.for_this_run(True)
    assert web_act.switched_on() and {"web.press", "web.type"} <= set(REGISTRY) and web_act.TRACE is True
    nav.as_it_was(was)
    assert not web_act.switched_on() and not features.WEB_PRESS_AND_TYPE and web_act.TRACE is False
    assert "web.press" not in REGISTRY and "web.type" not in REGISTRY
    source = SCRIPT.read_text(encoding="utf-8")
    assert "open(" not in source.split("def for_this_run")[1].split("def left_out")[0]  # nothing is written anywhere
    assert nav.main(["--only", "press", "--with-press-and-type"]) == 0  # without --real: it only says what it would do
    assert not web_act.switched_on()


def test_the_probe_reads_what_the_controls_are_and_presses_and_types_nothing(nav, monkeypatch):
    import asyncio

    from tests.test_web_act import Fake, reading_page
    from voxling.skills import web_act

    page = reading_page()
    page.hwnd = OURS
    fake = Fake(page)
    monkeypatch.setattr(web_act, "HANDS", lambda: fake)
    guard = acting(nav, around=None)
    check = a_check(nav, guard)
    part = asyncio.run(check.probe())
    assert part["state"] == "passed" and [w["window"]["width"] for w in part["widths"]] == [1920, 1000]
    assert fake.acts == [] and fake.presses == [] and fake.sent == [] and page.pressed == []  # it read; it did nothing
    assert guard.pressed == [] and guard.typed == 0 and guard.posted == [] and guard.refused == 0 and not guard.acting
    wide = part["widths"][0]
    menu, toc, more = wide["controls"]
    assert menu == {"control": 1, "on_the_page": True, "kind": "button", "how_many_fit": 1, "in_view": True, "enabled": True,
                    "class": "menu", "runs_without_a_question": True, "form_state_counts": False,
                    "form_state_elsewhere": 2, "take_an_answer": 0, "offers": ["ExpandCollapse", "LegacyIAccessible"],
                    "says": {"expanded": "closed"}, "would_be_pressed_by": "ExpandCollapse",
                    "inside": ["navigation", "banner"], "is": menu["is"]}
    assert toc == {"control": 2, "on_the_page": False} and more["class"] == "expand" and more["inside"] == ["main"]
    box = wide["search_box"]
    assert box["judged_a_search_box"] is True and box["class"] == "search" and box["runs_without_a_question"] is True
    assert box["inside"] == ["form", "search", "banner"] and box["never_typed_into"] is False and box["has_the_keys_now"] is False
    assert wide["page_holds"]["holds_an_answer"] == "an option is chosen"  # the page as a whole: the check's own, stricter rule
    for thing_ in page.things:  # kinds, counts and Voxling's own words: not one name of the page
        assert thing_.name not in repr(part) or thing_.name in nav.PRESS, thing_.name
    # a window that is not the check's, or a page that cannot be read: said, and still nothing is touched
    page.hwnd = THEIRS
    part = asyncio.run(check.probe())
    assert part["state"] == "failed" and all(not w["read"] for w in part["widths"]) and fake.acts == []


def test_a_failed_press_and_a_failed_search_say_where_they_stopped_and_what_was_measured(nav):
    import asyncio

    guard = acting(nav)
    check = a_check(nav, guard)
    check.look_around = lambda: {"read": True, "take_an_answer": 0, "hold_text": 0, "holds_an_answer": "", "search_box": True}
    waited: list[int] = []
    check.page = WIKI
    check.wait_for = lambda fits: waited.append(1) or WIKI
    trace = {"offered": ["ExpandCollapse"], "chosen": "ExpandCollapse", "used": "ExpandCollapse", "looks": 5,
             "a line of the page": "Whatever a page says, it is not short and plain; this is not kept."}

    class Runner:
        async def call(self, name, args, mode, confirm):
            if name == "web.press" and args["text"] == nav.PRESS[0]:
                return {"ok": False, "status": "failed", "data": {"stopped": "control_not_found"}}
            if name == "web.press":
                return {"ok": False, "status": "failed", "verified": False,
                        "data": {"pressed": True, "class": "menu", "role": "button", "via": "its own expand action",
                                 "changed": [], "stopped": "nothing_changed", "trace": trace, "control": "A name of the page"}}
            return {"ok": False, "status": "failed", "data": {"class": "search", "stopped": "focus_did_not_reach_the_field",
                                                              "field": "A name of the page", "trace": trace}}
    check.runner = Runner()
    part = asyncio.run(check.press())
    assert part["state"] == "failed" and part["stopped"] == "nothing_changed" and part["questions"] == 0
    assert part["calls"] == [{"control": 1, "status": "failed", "stopped": "control_not_found", "questions": 0},
                             {"control": 2, "status": "failed", "stopped": "nothing_changed", "questions": 0}]
    assert part["trace"]["chosen"] == "ExpandCollapse" and part["trace"]["a line of the page"] == "(left out)"
    assert "A name of the page" not in repr(part)
    typed = asyncio.run(check.type_and_search())
    assert typed["state"] == "failed" and typed["stopped"] == "focus_did_not_reach_the_field" and typed["asked_first"] is False
    assert typed["why"] == "the skill stopped at: focus_did_not_reach_the_field" and waited == []  # nothing was sent: no wait
    assert "A name of the page" not in repr(typed) and typed["trace"]["looks"] == 5

    class Broken:  # a control that was found and whose own action did not go through: the part fails, with the reason
        async def call(self, name, args, mode, confirm):
            return {"ok": False, "status": "failed", "data": {"stopped": "press_not_taken", "class": "menu", "trace": trace}}
    check.runner = Broken()
    part = asyncio.run(check.press())
    assert part["state"] == "failed" and part["stopped"] == "press_not_taken" and part["tried"] == 1
    assert part["why"] == "the control did not take a press by its own action"

    class Asks:  # a question that the runner raised, however the call then ended
        async def call(self, name, args, mode, confirm):
            assert await confirm({"kind": "privacy"}) is False
            return {"ok": False, "status": "failed", "data": {}}
    check.runner = Asks()
    typed = asyncio.run(check.type_and_search())
    assert typed["asked_first"] is True and typed["questions"] == 1 and typed["state"] == "failed"
