"""Making, deleting, moving and renaming an event of the stand-in Google Calendar in a real Chrome, Edge and Brave, unseen.

Opt-in like ``test_calendar_change_real.py`` (``VOXLING_REAL_BROWSER_TESTS=1``): a throwaway profile on a hidden desktop,
and a page served from 127.0.0.1 with the addresses, names, roles and questions of Google Calendar (``google_page.py``,
``fixtures/google_calendar.html``). The whole skill runs as in the app: UI Automation, tabs, addresses, question and
check. The real Google Calendar and the user's browser are not touched. The inner run is this file run as a script.
"""
from __future__ import annotations

import asyncio
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.google_page import WORDS, Event, GooglePage, event
from tests.test_browser_tabs_real import ENABLED, HIDDEN_DESKTOP_FLAGS, _browsers

HTML = Path(__file__).parent / "fixtures" / "google_calendar.html"
TODAY, TOMORROW, NEXT = date(2026, 12, 22), date(2026, 12, 23), date(2026, 12, 29)
TITLE = "dummy event"
DELETE = ("Delete the dummy event today at 10 pm", {"action": "delete", "when": "today at 10 pm"})
MOVE = ("Move the dummy event to tomorrow at 9 am", {"action": "change", "when": "today at 10 pm", "new_when": "tomorrow at 9 am"})
RENAME = ("Rename it to Lunch with Sam", {"action": "change", "when": "today at 10 pm", "new_title": "Lunch with Sam"})
MAKE = ("Create an event called Lunch in my Google calendar on Friday 25 December at 7 pm",
        {"action": "make", "title": "Lunch", "when": "Friday 25 December at 7 pm"})
INVITE = (MAKE[0], {**MAKE[1], "attendees": ["sam@example.com"]})
# 24 Dec 2026: the event is in the week after this one, and after Save the calendar shows this week again.
GUEST = ("Add sam at example dot com to the dummy event", {"action": "change", "when": "today at 10 pm",
                                                            "attendees": ["sam at example dot com"]})
KNOWN = ("Add kim@example.com to the dummy event", {"action": "change", "when": "today at 10 pm", "attendees": ["kim@example.com"]})
UNGUEST = ("Remove kim@example.com from the dummy event", {"action": "change", "when": "today at 10 pm",
                                                           "remove_guests": ["kim@example.com"]})
PLACE = ("Put the dummy event in Room 4 and write in it: bring the slides",
         {"action": "change", "when": "today at 10 pm", "location": "Room 4", "details": "Bring the slides"})
DESCRIBE = ("Write in the dummy event: bring the slides", {"action": "change", "when": "today at 10 pm", "details": "Bring the slides"})
LINES = ("Write two lines in the dummy event", {"action": "change", "when": "today at 10 pm", "details": "Two lines\nof text"})
OPEN = ("Open the dummy event", {"action": "open", "when": "today at 10 pm"})
LATER = ("Create an event called Lunch in my Google calendar on Friday 1 January at 7 pm",
         {"action": "make", "title": "Lunch", "when": "Friday 1 January 2027 at 7 pm"})
BUDGET, DUMMY, LUNCH = "Budget 12-22 540", "dummy event 12-22 1320", "Lunch 12-25 1140"
CHECK = "--the-check"
CHECK_CLOSED = "--the-check-closed"  # ... with another page in front of the browser's one window, and no calendar open
# ... with its guests-field step, on a page as the third real run read it (24 Dec 2026): a guest named by a row, two
# buttons and a text on a line 440 x 40 px, their Remove at the line's height 40 px beyond its end and named with the
# guest, the organizer above them by a name with a Remove of their own, the meeting's and the notification's own
# Remove, and a question whether to discard when the page is closed.
CHECK_GUEST = "--the-check-guest"
AS_REAL = {"guest_line": ("row", "button", "remove", "text"), "organizer": "Dana Field", "asks_discard": True}
# ... and as the run before it was taken to be: the Remove inside the line, and on the page only with the focus there.
WITH_FOCUS = {"guest_line": ("button", "row", "text"), "remove_shows": "focus", "remove_at": "inside", "remove_says": "word",
              "asks_discard": True}
CASES = {  # how the page is, [(what the user says, the call)], questions asked, what is left
    "delete": ({}, [DELETE], 1, [BUDGET]),
    "delete, month": ({"view": "month"}, [DELETE], 1, [BUDGET]),
    "delete, schedule": ({"view": "agenda"}, [DELETE], 1, [BUDGET]),
    "delete, Arabic": ({"lang": "ar"}, [DELETE], 1, [BUDGET]),
    "delete, guests": ({"guests": "mine", "lang": "fr"}, [DELETE], 1, [BUDGET]),
    "delete, this one": ({"series": "s"}, [DELETE, ("just this one", DELETE[1])], 0, [BUDGET, "dummy event 12-29 1320"]),
    "delete, all, Arabic": ({"series": "s", "lang": "ar"}, [DELETE, ("all of them", DELETE[1])], 0, [BUDGET]),
    "delete, closed": ({"showing": "closed", "slow": 3}, [(DELETE[0] + " in my Google calendar", DELETE[1])], 1, [BUDGET]),
    "delete, tab behind": ({"showing": "behind"}, [(DELETE[0] + " in my Google calendar", DELETE[1])], 1, [BUDGET]),
    "delete, other name": ({"names": {"delete": "Bin it", "menu_delete": "Bin it"}}, [DELETE], 1, [BUDGET, "dummy event 12-22 1320"]),
    "move": ({}, [MOVE], 0, [BUDGET, "dummy event 12-23 540"]),
    "move, Arabic": ({"lang": "ar"}, [MOVE], 0, [BUDGET, "dummy event 12-23 540"]),
    "move, Dutch, all": ({"lang": "nl", "series": "s"}, [MOVE, ("all of them", MOVE[1])], 0,
                         [BUDGET, "dummy event 12-23 540", "dummy event 12-30 540"]),
    "rename, Spanish": ({"lang": "es"}, [RENAME], 0, [BUDGET, "Lunch with Sam 12-22 1320"]),
    "make": ({}, [MAKE], 0, [BUDGET, DUMMY, LUNCH]),
    "make, Arabic, closed": ({"lang": "ar", "showing": "closed", "slow": 3}, [MAKE], 0, [BUDGET, DUMMY, LUNCH]),
    "make, French, guests": ({"lang": "fr"}, [INVITE], 1, [BUDGET, DUMMY, LUNCH]),
    "make, wrong day": ({"new_day": TODAY}, [MAKE], 0, [BUDGET, DUMMY]),
    "make, next week": ({"after_save": "today"}, [LATER], 0, [BUDGET, DUMMY, "Lunch 01-01 1140"]),
    "guest": ({}, [GUEST], 1, [BUDGET, DUMMY]),
    "guest, Arabic": ({"lang": "ar"}, [GUEST], 1, [BUDGET, DUMMY]),
    "guest, from the list": ({"contacts": {"kim@example.com": "Kim Park"}}, [KNOWN], 1, [BUDGET, DUMMY]),
    "guest, only from the list": ({"guest_way": "pick"}, [GUEST], 1, [BUDGET, DUMMY]),
    "guest, taken out": ({"people": ("kim@example.com", "sam@example.com")}, [UNGUEST], 0, [BUDGET, DUMMY]),
    "guest, taken out, as the real page": ({"people": ("kim@example.com", "sam@example.com"), **AS_REAL}, [UNGUEST], 0,
                                           [BUDGET, DUMMY]),
    "guest, taken out, shown with the focus": ({"people": ("kim@example.com", "sam@example.com"), **WITH_FOCUS}, [UNGUEST], 0,
                                               [BUDGET, DUMMY]),
    "guest, taken out, heard with the focus": ({"people": ("kim@example.com", "sam@example.com"), "remove_shows": "always",
                                                "remove_needs": "focus"}, [UNGUEST], 0, [BUDGET, DUMMY]),
    "guest, taken out, named with the guest": ({"people": ("kim@example.com", "sam@example.com"), "remove_says": "who"},
                                               [UNGUEST], 0, [BUDGET, DUMMY]),
    # A Remove that hears no press: Enter, with the focus read on that very button (the third real run's line).
    "guest, taken out, by the key": ({"people": ("kim@example.com", "sam@example.com"), "remove_needs": "keys", **AS_REAL},
                                     [UNGUEST], 0, [BUDGET, DUMMY]),
    "place and description": ({}, [PLACE], 0, [BUDGET, DUMMY]),
    # 24 Dec 2026: with nothing else to fill, the empty box is the first thing on the page that gets the focus.
    "description, alone": ({}, [DESCRIBE], 0, [BUDGET, DUMMY]),
    "description, two lines, typed over": ({"notes": "Old words"}, [LINES], 0, [BUDGET, DUMMY]),
    "open": ({"people": ("sam@example.com",)}, [OPEN], 0, [BUDGET, DUMMY]),
    "open, closed": ({"showing": "closed", "slow": 3}, [(OPEN[0] + " in my Google calendar", OPEN[1])], 0, [BUDGET, DUMMY]),
}
PEOPLE = {"guest": ["sam@example.com"], "guest, Arabic": ["sam@example.com"], "guest, from the list": ["kim@example.com"],
          "guest, only from the list": ["sam@example.com"], "guest, taken out": ["sam@example.com"], "open": ["sam@example.com"],
          "guest, taken out, as the real page": ["sam@example.com"], "guest, taken out, heard with the focus": ["sam@example.com"],
          "guest, taken out, named with the guest": ["sam@example.com"],
          "guest, taken out, shown with the focus": ["sam@example.com"], "guest, taken out, by the key": ["sam@example.com"]}
FAILS = {"delete, other name", "make, wrong day"}
EMAILS = {"make, French, guests": ["save"], "guest": ["save"], "guest, Arabic": ["save"], "guest, from the list": ["save"],
          "guest, only from the list": ["save"]}


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_an_event_of_google_calendar_is_deleted_moved_and_renamed_in_a_real_page(tmp_path, key, exe):
    from voxling.bench.desktop import HiddenDesktop

    out = tmp_path / "result.json"
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root), str(root / "src")]),
           "VOXLING_HOME": str(tmp_path / "home")}
    with HiddenDesktop(f"VoxlingGoogle{os.getpid()}") as desk:
        code = desk.run([sys.executable, __file__, str(out), key, exe], env=env, timeout_s=590)  # 29 cases, about 15 s each
    result = json.loads(out.read_text(encoding="utf-8"))
    print(f"\n[{key}] " + json.dumps(result, indent=1, ensure_ascii=False))
    assert code == 0, result
    for name, case in CASES.items():
        got = result[name]
        assert got["left"] == case[3] and got["asked"] == case[2] and got["emails"] == EMAILS.get(name, []), (name, got)
        assert (got["verified"] is not True) if name in FAILS else (got["verified"] is True), (name, got)
        assert got["people"] == PEOPLE.get(name, []) and got["lost"] == [], (name, got)
    assert result["place and description"]["place"] == ["Room 4", "Bring the slides"]
    assert result["description, alone"]["place"] == ["", "Bring the slides"]
    assert result["description, two lines, typed over"]["place"] == ["", "Two lines\nof text"]


@pytest.mark.skipif(not ENABLED, reason="starts real browsers: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("mode", [CHECK, CHECK_CLOSED, CHECK_GUEST])
@pytest.mark.parametrize("key, exe", _browsers() or [pytest.param("", "", marks=pytest.mark.skip("no browser"))])
def test_the_check_for_the_real_calendar_runs_through_on_the_stand_in_page(tmp_path, key, exe, mode):
    """``scripts/real_checks/google_calendar.py`` as it is run on the user's own calendar, here on the stand-in page: its
    own event is made, opened, changed and taken away, and the two events that were there are as they were. With
    ``CHECK_CLOSED`` the browser's window shows another page and no calendar: the check opens its own tabs, and the tab
    that was there is neither loaded again nor closed."""
    from voxling.bench.desktop import HiddenDesktop

    out = tmp_path / "result.json"
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root), str(root / "src")]), "VOXLING_HOME": str(tmp_path / "home")}
    env.pop("PYTEST_CURRENT_TEST", None)  # the check refuses to run on real hands under pytest; these are a stand-in's
    with HiddenDesktop(f"VoxlingCheck{os.getpid()}") as desk:
        code = desk.run([sys.executable, __file__, str(out), key, exe, mode], env=env, timeout_s=280)
    got = json.loads(out.read_text(encoding="utf-8"))
    print(f"\n[{key}] " + json.dumps({k: v for k, v in got.items() if k != "result"}, ensure_ascii=False))
    assert code == 0 and "error" not in got, got
    result = got["result"]
    steps = {s["step"]: s["state"] for s in result["steps"]}
    assert got["code"] == 0 and result["outcome"] == "ok" and result["left_behind"] == [], result
    guest = next((s["facts"] for s in result["steps"] if s["step"] == "guest field"), None)
    assert (steps.pop("guest field", None), guest is not None) == (("done", True) if mode == CHECK_GUEST else (None, False))
    assert steps == {"make": "done", "look": "done", "open": "done", "rename": "done", "move": "done", "place": "done",
                     "description": "done", "delete": "done", "gone": "done", "bin": "skipped"}, steps
    if guest is not None:  # the made-up guest was on the page and off it again, and the page was closed without saving
        assert guest["added"] and guest["removed"] and guest["page_closed"] and guest["discarded"], guest
        line = guest["line"]
        # The real page's line, 440 x 40 px as the third real run read it. The browser draws the page at the display's
        # own scale (125% on the PC of that run), so sizes are told by their proportions here.
        high = line["line"]["height"]
        assert "save_tried" not in guest and line["line"]["role"] == "row" and high >= 40 and line["line"]["width"] == 11 * high
        assert line["named_by"] == ["row", "button", "button", "text"] and guest["took_out"] == "at once"
        # The meeting's, the notification's and the organizer's own Remove, and the guest's: at the line's height, one
        # line's height beyond its end, named with the guest. Nothing that could be a Remove is inside the line.
        assert sorted(r["google_id"] for r in line["removes"]) == ["", "", "", "xRemRtcBu"] and result["open_pages"] == []
        own = [r for r in line["removes"] if r["kind"]]
        assert own == [{"where": "at its height, beyond an end", "px": high, "whole_name": False, "words": 5, "names_the_guest": True,
                        "counts_as_theirs": True, "kind": "named", "google_id": ""}], guest
        assert line["takes"] == line["removes"].index(own[0]) and all(r["where"] != "inside the line" for r in line["removes"])
        assert [(t[0], t[1], t[3]) for t in guest["removal"]["tries"]] == [("press", True, True)], guest
        # The question on Close: a window of its own, read by a real browser's reader with a place that holds its two
        # buttons. Whatever else the page had drawn anew by then, its answers are those two.
        asked = guest["asked_on_close"]
        assert asked["new_on_the_page"]["window"] == 1 and asked["answers"] == 2 and asked["discard_known"], asked
        assert asked["answers_by"] == "inside the new window", asked
    assert got["theirs"] and got["emails"] == [] and got["left"] == [BUDGET, "Dentist 01-05 540"]
    assert got["s"] < 170  # the check gives itself three minutes on the real calendar
    if mode == CHECK_CLOSED:
        assert result["windows"]["with_a_calendar_title"] == 0 and result["tabs_opened"] >= 2, result
        # The tab that was open: loaded once, still there, and the only tabs beside it are the ones the check opened.
        assert got["blank_loads"] == 1 and got["blank_tabs"] == 1 and got["tabs"] == 1 + result["tabs_opened"], got


# --------------------------------------------------------------------------- the inner run (hidden desktop)


class Tab(GooglePage):
    """One tab of the browser; the events are the same in all of them."""

    shop: "Shop"
    events = property(lambda self: self.shop.events, lambda self, value: setattr(self.shop, "events", value))


class Shop:
    """The events, the emails and the tabs of one case, behind the page's own addresses."""

    def __init__(self) -> None:
        self.events: list[Event] = []
        self.emails: list[str] = []
        self.kw: dict = {}
        self.open: list[Tab] = []
        self.blank = 0  # how often the page that is not the calendar was asked for: once, when its tab was opened
        self.lock = threading.Lock()

    def new_tab(self, address: str) -> int:
        parts = urlsplit(address).path.split("/r/")[-1].split("/")
        at = date(*map(int, parts[1:4])) if len(parts) > 3 else TODAY
        Tab.shop = self
        new = parts == ["eventedit"]  # the page of a new event, filled from its address
        tab = Tab(self.events, view="week" if new else parts[0], at=at, **{"hears": "all", **self.kw})  # the page itself says what it hears
        if new:
            tab.launch(None, address)
        tab.emails, tab.loading = self.emails, tab.slow
        self.open.append(tab)
        return len(self.open) - 1

    def state(self, tab: Tab) -> dict:
        loading = tab.loading > 0
        items = tab.page().items
        tab.last = {i.n: i for i in items}
        out = []
        for i in items:
            if isinstance(i.ref, tuple) and i.ref[0] in ("box", "says"):
                continue  # the page's own boxes are drawn from ``fields`` below, and a box shows its own text
            if i.ref == "dialog":  # the question is a dialog of its own, with a place: what follows is inside it
                out.append({"dialog": True, "name": i.name, "role": "group", "rect": list(i.screen_rect)})
                continue
            out.append({"n": i.n, "role": i.role, "name": i.name, "rect": list(i.screen_rect), "on": tab.radio == i.ref,
                        "dialog": i.role == "group", "event": isinstance(i.ref, Event), "icon": i.role == "button" and (
                            isinstance(i.ref, tuple) or i.ref in ("next", "prev", "mini", "edit", "delete", "options", "close", "more",
                                                                  "leave", "mail", "unmeet", "unnotify")),
                        "id": i.automation_id, "own": isinstance(i.ref, tuple) and i.ref[0] == "unguest"})
            if isinstance(i.ref, Event):
                out[-1]["box"] = i.ref.title
            elif isinstance(i.ref, tuple) and i.role == "row":  # a guest in the list of guests, or an option under the field
                out[-1]["within"] = "listbox" if i.ref[0] == "pick" else "tree"  # as public code that runs on the page has them
        # What a box holds, not how a reader gives it: an empty one is empty on the page (``fields`` gives its name then,
        # as UI Automation does, and that name must not become text in the box).
        # A box that opens a list (the guests, the place) says on the page whether the list is open; the reader makes
        # "collapsed" or "..., expanded" of that by itself, so the page gets the text alone.
        holds = {key: tab.unheard.get(key, tab.form[key]) for key in ("location", "description", "guests")} if tab.form is not None else {}
        for k, f in enumerate([f for f in tab.fields(0) if f.role in ("field", "combobox") and f.ref != "bar"]):
            out.append({"n": 0, "role": f.role, "name": f.name, "rect": [100, 80 + 50 * k, 300, 30], "key": f.ref,
                        "input": f.ref != "repeat", "value": holds.get(f.ref, f.value), "expanded": tab.expanded(f.ref),
                        "typed": f.ref in ("title", "location", "description", "guests"), "rich": f.ref == "description"})
        words = WORDS[tab.lang]
        return {"items": out, "title": tab.title().rsplit(" - ", 1)[0], "lang": tab.lang, "dir": words["dir"],
                "path": tab.address().split("calendar.google.com", 1)[1], "loading": loading,
                "waits": tab.redraw_at is not None or bool(tab.going)}  # something on it changes by itself in a while

    def do(self, tab: Tab, what: str, body: dict) -> dict:
        if what == "focus" and body["n"] in tab.last:
            tab.focus = tab.last[body["n"]].ref  # the focus is on a guest's line
        elif what == "press" and body["n"] in tab.last:
            tab.press(tab.last[body["n"]])
        elif what == "fill" and tab.form is not None:
            tab.fill(next(f for f in tab.fields(0) if f.ref == body["key"]), body["value"])
            tab._read_typed()
        elif what == "enter" and "n" in body:  # the key came to a guest's Remove, which had the focus
            if tab.form is not None and body["n"] in tab.last:
                tab.focus = tab.last[body["n"]].ref
                tab.enter(0)
        elif what == "enter" and tab.form is not None:  # the key came to this field, with what is in it
            tab.focus = body["key"]
            if body["key"] in ("title", "location", "description", "guests"):
                tab.form[body["key"]] = body["value"]
            tab.enter(0)
        return self.state(tab)


def _serve(shop: Shop) -> tuple[int, http.server.ThreadingHTTPServer]:
    html = HTML.read_text(encoding="utf-8")

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a) -> None:
            pass

        def send(self, kind: str, text: str) -> None:
            data = text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            if "/r/" not in self.path:
                shop.blank += self.path == "/nothing"
                return self.send("text/html", "<title>Nothing here</title>")
            with shop.lock:
                n = shop.new_tab(self.path)
            self.send("text/html", html.replace("TAB", str(n)))

        def do_POST(self) -> None:  # noqa: N802
            url = urlsplit(self.path)
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
            with shop.lock:
                got = shop.do(shop.open[int(parse_qs(url.query)["tab"][0])], url.path.rsplit("/", 1)[1], body)
            self.send("application/json", json.dumps(got))

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1], server


def _inner(out: Path, key: str, exe: str, only: list[str]) -> int:
    from voxling.bench.desktop import on_hidden_desktop
    from voxling.core.config import Settings
    from voxling.skills import browsers, events, office, web
    from voxling.skills import google_calendar as gc
    from voxling.skills.base import load_all
    from voxling.skills.runner import DraftTracker, SkillRunner

    report: dict = {}
    code = 2
    tmp = Path(tempfile.mkdtemp(prefix="voxling-googletest-"))
    base = [exe, f"--user-data-dir={tmp / 'profile'}", "--no-first-run", "--no-default-browser-check", "--disable-sync",
            "--window-size=1280,860", "--window-position=0,0", *HIDDEN_DESKTOP_FLAGS] + (["--inprivate"] if key == "msedge" else [])
    started: list[subprocess.Popen] = []
    shop = Shop()
    port, server = _serve(shop)
    try:
        if not on_hidden_desktop():
            report["error"] = "not on the hidden desktop"
            return code
        load_all()

        def launch(_browser: object, url: str) -> tuple[bool, str]:
            if not url.startswith(gc.HOME):
                raise AssertionError("another address than the stand-in page")
            started.append(subprocess.Popen([*base, url]))
            return True, "Opened"

        gc.HOST, gc.HOME = f"127.0.0.1:{port}", f"http://127.0.0.1:{port}/calendar"
        events.GOOGLE_HOME = gc.HOME
        events.NOW = lambda: datetime(2026, 12, 22, 8, 27)
        office.OUTLOOK_DESKTOP = lambda: False
        browsers.INSTALLED = lambda: [browsers.Browser(key, browsers.label_of(key), exe)]
        browsers.DEFAULT, browsers.LAUNCH, browsers.SAVE = (lambda: key), launch, (lambda s: None)
        web.OPENER = lambda url: launch(None, url)
        listed = browsers.WINDOWS
        if only in ([CHECK], [CHECK_CLOSED], [CHECK_GUEST]):
            report.update(_the_check(out, key, shop, listed, lambda pages: started.append(subprocess.Popen([*base, *pages])),
                                     closed=only == [CHECK_CLOSED], guest=only == [CHECK_GUEST]))
            code = 0
            return code
        for name, (page, says, _asked, _left) in CASES.items():
            if only and name not in only:
                continue
            page = dict(page)
            series, guests, showing = page.pop("series", ""), page.pop("guests", ""), page.pop("showing", "front")
            people, notes = page.pop("people", ()), page.pop("notes", "")
            view = page.pop("view", "week")
            days = [TODAY, NEXT] if series else [TODAY]
            shop.events = [event("Budget", TODAY, "09:00", "10:00"),
                           *(event(TITLE, d, "22:00", "22:30", series=series, guests=guests, people=people, notes=notes)
                             for d in days)]
            shop.emails, shop.open, shop.kw = [], [], page
            known = {w.hwnd for w in listed()}
            home, blank = f"{gc.HOME}/u/0/r/{view}/2026/12/22", f"http://127.0.0.1:{port}/nothing"
            pages = {"front": [home], "behind": [home], "closed": [blank]}[showing]
            started.append(subprocess.Popen([*base, "--new-window", *pages]))
            mine: list = []
            end = time.monotonic() + 25
            while time.monotonic() < end and not (mine and (showing == "closed" or any(
                    t.last and any(isinstance(i.ref, Event) for i in t.last.values()) for t in shop.open if hasattr(t, "last")))):
                time.sleep(0.2)
                mine = [w for w in listed() if w.hwnd not in known and w.app == key]
            if showing == "behind":
                started.append(subprocess.Popen([*base, blank]))
                time.sleep(2.0)
            while showing == "front" and time.monotonic() < end and not any(gc.is_calendar_title(w.title) for w in mine):
                time.sleep(0.2)
                mine = [w for w in listed() if w.hwnd not in known and w.app == key]
            time.sleep(0.6)
            browsers.WINDOWS = lambda known=known: [w for w in listed() if w.hwnd not in known and w.app == key]
            events.FRONT = lambda: (browsers.WINDOWS() or [None])[0]
            asked: list[str] = []

            async def confirm(request, asked=asked):
                asked.append(str(request["title"]))
                return True

            runner = SkillRunner(Settings())
            times, got = [], {}
            for words, call in says:
                t = time.perf_counter()
                runner.drafts = DraftTracker(words)
                got = asyncio.run(runner.call(events.NAME, {"title": TITLE, **call}, mode="background", confirm=confirm))
                times.append(round(time.perf_counter() - t, 1))
            mine_ = next((e for e in shop.events if e.title == TITLE), None)
            report[name] = {"status": got["status"], "verified": got.get("verified"), "s": times, "asked": len(asked),
                            "left": [f"{e.title} {e.day:%m-%d} {e.a}" for e in shop.events], "emails": shop.emails,
                            "people": list(mine_.people) if mine_ else [], "place": [mine_.place, mine_.notes] if mine_ else [],
                            "summary": got["summary"][:400],
                            # what a Save took off the event that nobody asked for (its notification, its meeting)
                            "lost": [x for tab in shop.open for x in tab.lost]}
            out.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        code = 0
    except Exception as exc:  # noqa: BLE001 - told to the outer test
        import traceback

        report["error"] = traceback.format_exc()[-1500:] or repr(exc)
    finally:
        out.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        server.shutdown()
        for p in started:
            p.kill()
        # the browser's own processes, known by this test's throwaway profile
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -like '*"
                        + tmp.name + "*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
                        "-ErrorAction SilentlyContinue }"], capture_output=True, timeout=30)
    return code


def _the_check(out: Path, key: str, shop: Shop, listed, start, closed: bool = False, guest: bool = False) -> dict:
    """The check for the real calendar, on the stand-in page: what came of it, and whether the other events are as they were.
    ``closed``: the browser's one window shows another page, and no calendar is open (the PC of the first real run).
    ``guest``: with its guests-field step, on a page as the second real run showed it (``AS_REAL``)."""
    import importlib.util
    from datetime import timedelta

    from voxling.core.config import Settings
    from voxling.skills import browsers, events
    from voxling.skills import google_calendar as gc

    def facts() -> list[tuple]:
        return [(e.title, e.day, e.a, e.b, e.place, e.notes, e.people) for e in shop.events]

    day = events.NOW().date() + timedelta(days=14)
    shop.events = [event("Budget", TODAY, "09:00", "10:00"), event("Dentist", day, "09:00", "10:00", place="Clinic", people=("kim@example.com",))]
    before = facts()
    # As the fifth real run: what is behind a question is read with it, and the page draws itself anew a while after the
    # guest's line went (after the reading that Close starts from, when the PC is not slower than usual).
    shop.emails, shop.open, shop.kw = [], [], {**AS_REAL, "hidden_behind": False, "redraw_s": 1.6} if guest else {}
    known = {w.hwnd for w in listed()}
    blank = gc.HOME.rsplit("/calendar", 1)[0] + "/nothing"
    start(["--new-window", blank if closed else f"{gc.HOME}/u/0/r/week/2026/12/22"])
    mine: list = []
    end = time.monotonic() + 25
    while time.monotonic() < end and not (shop.blank and mine if closed else any(gc.is_calendar_title(w.title) for w in mine)):
        time.sleep(0.2)
        mine = [w for w in listed() if w.hwnd not in known and w.app == key]
    time.sleep(1.5 if closed else 0.6)
    browsers.WINDOWS = lambda: [w for w in listed() if w.hwnd not in known and w.app == key]
    events.FRONT = lambda: (browsers.WINDOWS() or [None])[0]
    script = Path(__file__).resolve().parents[1] / "scripts" / "real_checks" / "google_calendar.py"
    spec = importlib.util.spec_from_file_location("real_check_google_calendar", script)
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    result = out.with_name("check.json")
    t = time.monotonic()
    code = asyncio.run(check.run(real=True, out=result, settings=Settings(), browser=key, guest_field=guest))
    # This test's own look at its own browser, after the check: the tab that was open is still one of the window's tabs.
    tabs = [t for w in listed() if w.hwnd not in known and w.app == key for t in gc.Hands().tabs(w.hwnd)]
    return {"code": code, "s": round(time.monotonic() - t, 1), "result": json.loads(result.read_text(encoding="utf-8")),
            "theirs": facts() == before, "left": [f"{e.title} {e.day:%m-%d} {e.a}" for e in shop.events], "emails": shop.emails,
            "blank_loads": shop.blank, "blank_tabs": sum("nothing here" in t.casefold() for t in tabs), "tabs": len(tabs),
            "windows": len([w for w in listed() if w.hwnd not in known and w.app == key])}


if __name__ == "__main__":
    sys.exit(_inner(Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4:]))
