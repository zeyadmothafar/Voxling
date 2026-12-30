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
    with pytest.raises(nav.Stop, match="presses nothing"):
        reads.act(object(), "invoke")
    assert guard.refused == 1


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
