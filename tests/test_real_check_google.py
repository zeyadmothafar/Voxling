"""The check of the calendar skill for the user's real Google Calendar (``scripts/real_checks/google_calendar.py``), run here
on the stand-in page.

The check itself is run by hand, with ``--real``, and only with the user's go-ahead. Their limits are what these tests pin:
nothing is sent, and no event that was there before is opened, changed, moved or deleted. Stand-ins only
(``google_page.py``): no browser, no account and nothing of the user's is touched.
"""
from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import re
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from tests.google_page import GooglePage, event, install
from voxling.core import consent
from voxling.core.config import Settings
from voxling.core.types import Element
from voxling.skills import calendar_change as ch
from voxling.skills import events
from voxling.skills import google_calendar as gc
from voxling.win.uia import PageItems

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "real_checks" / "google_calendar.py"
NOW = datetime(2026, 12, 24, 9, 1)
TODAY = NOW.date()
DAY = TODAY + timedelta(days=14)
TITLE = "Voxling test QA7XK2"
THEIRS = ("Budget", "Lunch", "Dentist", "Room 1", "Bring the numbers", "kim@example.com")  # what is the user's, here


@pytest.fixture
def check(monkeypatch):
    spec = importlib.util.spec_from_file_location("real_check_google_calendar", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "new_title", lambda: TITLE)
    monkeypatch.setattr(mod, "BIN_GAP_S", 0.01)
    monkeypatch.setattr(mod, "WINDOW_S", 1.0)
    return mod


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    for module, values in ((ch, {"GAP_S": 0.001, "GONE_S": 0.3}),
                           (gc, {"SETTLE_S": 0.05, "FRESH_S": 0.3, "STILL_S": 0.02, "OPEN_S": 0.1, "FORM_S": 0.2, "FILL_S": 0.05,
                                 "SAVED_S": 0.1, "TURN_S": 0.1, "LOAD_S": 0.4, "STEADY_S": 0.03, "SAME_PAGE_S": 0.1, "PICK_S": 0.02,
                                 "GUEST_S": 0.1})):
        for name, value in values.items():
            monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(events, "NOW", lambda: NOW)
    consent.drop()
    yield
    consent.drop()


def calendar(*more, cls=GooglePage, **kw):
    """The user's calendar: two events of theirs, one of them on the check's own day, with a guest."""
    return cls([event("Budget", DAY, "09:00", "10:00", place="Room 1", notes="Bring the numbers", people=("kim@example.com",)),
                event("Lunch", TODAY, "12:00", "13:00"), *more], at=TODAY, today=TODAY, **kw)


def run(mod, page, monkeypatch, tmp_path, **kw):
    """The check on ``page``: (exit code, its result, the result as text, the fields it filled)."""
    install(monkeypatch, page)
    filled, fill = [], page.fill
    monkeypatch.setattr(page, "fill", lambda item, text: (filled.append((item.ref, text)), fill(item, text))[1])
    out = tmp_path / "result.json"
    code = asyncio.run(mod.run(real=True, out=out, settings=Settings(), **{"browser": "Chrome", **kw}))
    text = out.read_text(encoding="utf-8")
    return code, json.loads(text), text, filled


def states(data):
    return {s["step"]: s["state"] for s in data["steps"]}


def own(page):
    return [e for e in page.events if e.title.startswith(TITLE)]


# =========================================================================== nothing without --real


def test_without_real_it_says_what_it_would_do_and_touches_nothing(check, monkeypatch, tmp_path, capsys):
    page = calendar()
    install(monkeypatch, page)
    before = copy.deepcopy(page.events)
    assert check.main(["--out", str(tmp_path / "r.json"), "--guest-field"]) == 0
    said = capsys.readouterr().out
    assert "NOT run: add --real" in said and "make one event" in said and "WITHOUT saving" in said
    assert page.events == before and page.reads == 0 and page.opened == [] and page.pressed == []
    assert not (tmp_path / "r.json").exists()


def test_it_never_runs_on_the_real_page_under_pytest(check, monkeypatch, tmp_path):
    monkeypatch.setattr(gc, "HANDS", gc.Hands)  # no stand-in is installed: this would be the user's own browser
    with pytest.raises(RuntimeError, match="never runs under pytest"):
        asyncio.run(check.run(real=True, out=tmp_path / "r.json", settings=Settings(), browser="Chrome"))
    assert not (tmp_path / "r.json").exists()


def test_pytest_does_not_collect_the_check(check):
    assert not SCRIPT.name.startswith("test_") and not SCRIPT.name.endswith("_test.py")
    assert not [name for name in vars(check) if name.lower().startswith("test")]
    assert check.LIMIT_S < check.HARD_S < 180  # it stops within three minutes, whatever it is doing


# =========================================================================== the whole run


def test_it_makes_one_event_changes_only_that_one_and_takes_it_away(check, monkeypatch, tmp_path):
    page = calendar()
    before = copy.deepcopy(page.events)
    code, data, text, filled = run(check, page, monkeypatch, tmp_path)
    assert code == 0 and data["outcome"] == "ok" and data["left_behind"] == [], data
    assert states(data) == {"make": "done", "look": "done", "open": "done", "rename": "done", "move": "done", "place": "done",
                            "description": "done", "delete": "done", "gone": "done", "bin": "not read"}
    assert "guest_steps_refused" not in data and "refused_windows" not in data  # nothing of the kind was even tried
    assert page.events == before  # the user's own events are as they were, and the check's own one is gone
    assert page.emails == [] and page.invited == []  # nothing was sent to anyone
    assert not [ref for ref, _text in filled if ref == "guests"] and "keys:guests" not in page.pressed
    asked = [a for s in data["steps"] for a in s.get("asked", [])]
    assert asked == [{"kind": "delete", "answer": "yes"}]  # the one yes: to deleting the event of this run


def test_each_change_was_made_on_the_event_of_this_run(check, monkeypatch, tmp_path):
    """Just before it is deleted, the check's event carries every change: the changes went to it and to nothing else."""
    seen = []

    class Watched(GooglePage):
        def _do(self):
            if self.job == "delete":
                seen.append(copy.deepcopy(self.card or self.editing))
            super()._do()

    code, data, _text, _filled = run(check, calendar(cls=Watched), monkeypatch, tmp_path)
    assert code == 0 and len(seen) == 1, data
    last = seen[0]
    assert (last.title, last.day, last.a, last.place) == (TITLE + " B", DAY, 15 * 60 + 30, check.PLACE)
    assert last.notes.startswith("Made by Voxling's own check") and last.people == ()


def test_the_result_holds_nothing_of_the_users_calendar(check, monkeypatch, tmp_path):
    code, data, text, _filled = run(check, calendar(), monkeypatch, tmp_path)
    assert code == 0
    assert not [word for word in THEIRS if word.casefold() in text.casefold()]
    assert "calendar.google.com" not in text and "http" not in text
    lines = "\n".join(data["log"] + [s.get("why", "") for s in data["steps"]])
    quoted = set(re.findall(r'"([^"]*)"', lines)) | set(re.findall(r"(?<!\w)'([^']*)'(?!\w)", lines))
    assert quoted <= {"<title>"}, quoted  # nothing a line quotes is kept, but this run's own title
    assert data["title"] == TITLE and data["day"] == DAY.isoformat() and data["browser"] == "chrome" and data["tabs_opened"] >= 1
    page_facts = next(s["page"] for s in data["steps"] if s["step"] == "rename")
    assert page_facts["known"].get("save") and page_facts["fields"]["title"]["role"] == "field"
    assert all(isinstance(role, str) and isinstance(n, int) for role, n in page_facts["roles"].items())
    assert any("change: saved" in line for line in data["log"])  # the skill's own timings are in it


# =========================================================================== when it must stop


@pytest.mark.parametrize("name", [TITLE, TITLE + " B"])
def test_it_stops_when_another_event_carries_its_title(check, monkeypatch, tmp_path, name):
    page = calendar(event(name, DAY, "16:00", "17:00", place="Room 1"))
    theirs = copy.deepcopy(page.events)
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    assert code == 2 and data["outcome"] == "stopped" and data["stopped"]["why"] == "2 events carry a title of this run", data
    assert page.events[:len(theirs)] == theirs and len(own(page)) == 2  # nothing was changed or deleted after it was made
    assert [s["step"] for s in data["steps"]] == ["make"]
    assert len(data["left_behind"]) == 1 and TITLE in data["left_behind"][0]
    assert page.card is None and page.form is None  # and nothing was opened


def test_it_stops_when_a_second_one_turns_up_later(check, monkeypatch, tmp_path):
    class Twin(GooglePage):
        def _do(self):
            job = self.job
            super()._do()
            mine = [e for e in self.events if e.title.startswith(TITLE)]
            if job == "save" and len(mine) == 1 and mine[0].title.endswith(" B"):
                self.events.append(replace(mine[0], a=mine[0].a + 120, b=mine[0].b + 120))  # after the rename

    page = calendar(cls=Twin)
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    got = states(data)
    assert code == 2 and data["outcome"] == "stopped", data
    assert got["rename"] == "done" and got["move"] == "skipped" and got["delete"] == "skipped", got
    assert "place" not in got and "description" not in got and "gone" not in got
    assert [(e.title, e.a) for e in own(page)] == [(TITLE + " B", 14 * 60), (TITLE + " B", 16 * 60)]  # both as they were
    assert len(data["left_behind"]) == 1 and "2 events carry a title of this run" in data["left_behind"][0]


def test_an_event_that_stays_after_delete_is_named(check, monkeypatch, tmp_path):
    class Sticky(GooglePage):
        def _do(self):
            self.works = self.job != "delete"  # Delete is pressed, and the event stays
            super()._do()
            self.works = True

    page = calendar(cls=Sticky)
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    got = states(data)
    assert code == 2 and data["outcome"] == "something is left behind", data
    assert got["delete"] != "done" and got["gone"] == "still there"
    assert data["left_behind"] == [f'"{TITLE} B" on {DAY.isoformat()} at 15:30'] and len(own(page)) == 1


@pytest.mark.parametrize("how, code, outcome, left", [
    ({"works": False}, 2, "the event is not on its day", "on another day than"),  # Save is pressed, and nothing comes of it
    ({"new_shown": False}, 1, "the event was not made", ""),  # its page can't be read: it is left open, not saved
    ({"signed_in": False}, 2, "the calendar could not be read", "the calendar could not be read"),
])
def test_an_event_that_was_not_made_leaves_nothing_to_delete(check, monkeypatch, tmp_path, how, code, outcome, left):
    page = calendar(**how)
    before = copy.deepcopy(page.events)
    got, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    assert got == code and data["outcome"] == outcome and [s["step"] for s in data["steps"]] == ["make"], data
    assert states(data)["make"] != "done"
    assert [left in line for line in data["left_behind"]] == ([True] if left else []) and (left or data["open_pages"] == ["make"])
    assert page.events == before and not [p for p in page.pressed if "delete" in p.lower()]


@pytest.mark.parametrize("browser", ["", "   ", "Netscape"])
def test_without_its_browser_named_nothing_is_touched(check, monkeypatch, tmp_path, capsys, browser):
    """``--browser`` is required with ``--real``: the check reads only that browser's windows, so it never picks one."""
    page = calendar()
    before = copy.deepcopy(page.events)
    install(monkeypatch, page)
    out = tmp_path / "result.json"
    assert asyncio.run(check.run(real=True, out=out, settings=Settings(), browser=browser)) == 1
    assert check.main(["--real", "--out", str(out), *(["--browser", browser] if browser.strip() else [])]) == 1
    assert "Nothing was touched" in capsys.readouterr().out and not out.exists()
    assert page.events == before and page.reads == 0 and page.opened == [] and page.pressed == []


def test_only_the_named_browsers_calendar_windows_are_read_and_no_tab_titles(check, monkeypatch, tmp_path):
    """The app's rules for which windows may be looked at do not apply outside the app, so the check has its own: the
    named browser's windows whose title says Google Calendar. Until the review of 24 Dec 2026 it could read the page in
    front of up to four browser windows, and the titles of their tabs."""
    from types import SimpleNamespace

    from voxling.skills import browsers

    page = calendar()
    install(monkeypatch, page)
    others = [SimpleNamespace(hwnd=9, app="chrome", title="Inbox (3) - Dana Smith - Google Chrome", own=False),
              SimpleNamespace(hwnd=11, app="msedge", title="Google Calendar - Week of December 20, 2026 - Microsoft Edge", own=False),
              SimpleNamespace(hwnd=13, app="brave", title="Bank - Brave", own=False)]
    monkeypatch.setattr(browsers, "WINDOWS", lambda: [others[0], *page.windows(), *others[1:]])  # another one is in front
    touched, tabs = set(), []
    for name in ("page", "fields", "front", "enter", "write"):
        monkeypatch.setattr(page, name, lambda hwnd, *a, _call=getattr(page, name), **kw: (touched.add(hwnd), _call(hwnd, *a, **kw))[1])
    monkeypatch.setattr(page, "tabs", lambda hwnd: tabs.append(hwnd) or ["Inbox (3) - Dana Smith", "Google Calendar"])
    monkeypatch.setattr(page, "to_tab", lambda hwnd, fits: tabs.append(hwnd) or True)
    out, front = tmp_path / "result.json", events.FRONT
    code = asyncio.run(check.run(real=True, out=out, settings=Settings(), browser="Chrome"))
    text = out.read_text(encoding="utf-8")
    data = json.loads(text)
    assert code == 0 and data["outcome"] == "ok", data
    assert events.FRONT is front  # "the window in front" was one of its own during the run, and is put back
    assert touched == {7} and tabs == []  # its own window only, and never a tab's title
    assert data["windows"] == {"of_this_browser": 2, "with_a_calendar_title": 1, "named_elsewhere_in_the_title": 0,
                               "title_scripts": ["latin"]}
    assert "a_title_names_it_elsewhere" not in data
    assert "refused_windows" not in data and "Dana" not in text and "Inbox" not in text and "Bank" not in text
    assert browsers.WINDOWS()[0] is others[0]  # the skill's own view of the windows is put back afterwards


def test_a_calendar_behind_another_tab_is_not_looked_for_among_the_tabs(check, monkeypatch, tmp_path):
    page = calendar(showing="behind")
    tabs = []
    monkeypatch.setattr(page, "tabs", lambda hwnd: tabs.append(hwnd) or [])
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    assert tabs == [] and data["windows"]["with_a_calendar_title"] == 0, data
    assert code == 0 and data["tabs_opened"] >= 1  # the skill opened the day's page in that browser itself


def test_with_no_calendar_tab_in_front_it_opens_its_own_and_reads_nothing_before(check, monkeypatch, tmp_path):
    """The PC as it was for the first real run (24 Dec 2026): the browser has one window, and its tab in front is not
    Google Calendar. The check opens its own tabs by their addresses, and reads the window only once it shows the calendar:
    the page that was in front is never read, and no tab that was open is looked for, switched to, or closed."""
    page = calendar(showing="closed")
    before = copy.deepcopy(page.events)
    read_while, tabs = [], []
    for name in ("page", "fields"):
        monkeypatch.setattr(page, name, lambda hwnd, *a, _call=getattr(page, name), **kw: (
            read_while.append((page.showing, len(page.opened))), _call(hwnd, *a, **kw))[1])
    monkeypatch.setattr(page, "tabs", lambda hwnd: tabs.append(hwnd) or ["New Tab"])
    monkeypatch.setattr(page, "to_tab", lambda hwnd, fits: tabs.append(hwnd) or False)
    code, data, text, _filled = run(check, page, monkeypatch, tmp_path)
    assert code == 0 and data["outcome"] == "ok" and data["left_behind"] == [], data
    assert data["windows"] == {"of_this_browser": 1, "with_a_calendar_title": 0, "named_elsewhere_in_the_title": 0,
                               "title_scripts": []}  # as the PC was
    assert data["windows_at_the_end"]["with_a_calendar_title"] == 1 and "refused_windows" not in data
    assert read_while and all(showing == "front" and opened for showing, opened in read_while)  # only its own tab, once open
    assert tabs == [] and "New Tab" not in text
    assert page.opened and all(url.startswith(gc.HOME) for url in page.opened) and data["tabs_opened"] == len(page.opened)
    assert page.events == before and page.emails == []


def test_a_title_that_comes_a_moment_after_its_page_is_waited_for(check, monkeypatch, tmp_path):
    """Seen on the stand-in in Chrome, 24 Dec 2026: right after its event was made, the window's title was not yet the
    calendar's. The check looked once, said "the calendar could not be read", and stopped with its event left behind."""
    import time

    page = calendar()
    late = [0.0]
    title, begin = page.title, check.Book.begin
    monkeypatch.setattr(page, "title", lambda: "127.0.0.1/calendar - Google Chrome" if time.monotonic() < late[0] else title())

    def begins(book, name):
        if name == "look":
            late[0] = time.monotonic() + 0.4  # the title lags for a moment, as its step begins
        return begin(book, name)

    monkeypatch.setattr(check.Book, "begin", begins)
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    assert code == 0 and data["outcome"] == "ok" and data["left_behind"] == [], data
    assert 0.3 <= data["waited_for_its_window"] <= 1.0


def test_an_events_page_that_is_titled_another_way_is_still_the_calendars(check, monkeypatch, tmp_path):
    """How the real page of one event is titled is not known. With the calendar's name elsewhere than at the start
    ("Event details - Google Calendar") the check still knows its own window, and says that the app's rule would not."""
    page = calendar()
    title = page.title
    monkeypatch.setattr(page, "title", lambda: "Event details - Google Calendar - Google Chrome" if page.new else title())
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    assert code == 0 and data["outcome"] == "ok" and data["a_title_names_it_elsewhere"] is True, data
    assert check.names_calendar("تفاصيل الحدث - تقويم Google - Google Chrome") and check.names_calendar("(2) Google Agenda - Semaine")
    assert not check.names_calendar("Inbox (3) - Google Chrome") and not check.names_calendar("Google Calendars - Wikipedia")
    assert not check.names_calendar("New Tab - Google Chrome") and not check.names_calendar("")


def test_a_window_that_never_shows_the_calendar_is_not_waited_for_for_ever(check, monkeypatch, tmp_path):
    import time

    page = calendar()
    gone = [False]
    title, begin = page.title, check.Book.begin
    monkeypatch.setattr(page, "title", lambda: "Inbox - Google Chrome" if gone[0] else title())

    def begins(book, name):
        gone[0] = gone[0] or name == "look"  # from then on another tab is in front, for good
        return begin(book, name)

    monkeypatch.setattr(check.Book, "begin", begins)
    t = time.monotonic()
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    assert code == 2 and data["outcome"] == "stopped" and data["stopped"]["why"] == "the calendar could not be read", data
    assert time.monotonic() - t < 12 and len(own(page)) == 1  # it stopped after its bounded wait, and changed nothing more
    assert len(data["left_behind"]) == 1 and TITLE in data["left_behind"][0]


def test_a_line_for_the_result_keeps_nothing_of_an_event_that_was_there_before(check):
    """With another event's page in front while the new one is made, the skill's own line says "the form's title reads
    '...'": single quotes, which were not cut. Nothing a line quotes is kept, nor a day, a time or a word that is not the
    skills' own."""
    book = check.Book(Path("unused.json"), TITLE, DAY, True)
    long_day = "Thursday 7 January 2027"
    for line, kept, gone in [
        ("the form's title reads 'Quarterly review with Dana', its day Monday 4 January 2027, its start time 09:15",
         ["the form's title reads", "its day <another day>", "its start time <another time>"], ["Quarterly", "Dana", "Monday", "09:15"]),
        ('the form\'s title reads "Dana\'s leaving do", its day could not be read', ["its day could not be read"], ["Dana", "leaving"]),
        ("the form's title reads “Zahnarzt Müller”, «Réunion budget», `Standup`", ["the form's title reads"],
         ["Zahnarzt", "Müller", "Réunion", "budget", "Standup"]),
        (f'Changed "{TITLE}" on {long_day} at 14:00: it is now "{TITLE} B" on {long_day}, 15:30',
         ['Changed "<title>" on', 'it is now "<title>" on', long_day, "14:00", "15:30"], [TITLE]),
        (f"the form's title reads '{TITLE}', its day {long_day}", ["'<title>'", long_day], [TITLE]),
        ("Saved Zahnarzt Kieferorthopaede for Dana at kim@example.com, see https://calendar.google.com/calendar/u/0/r/eventedit/abc",
         ["Saved", "<address>", "<link>"], ["Zahnarzt", "Kieferorthopaede", "Dana", "kim@", "calendar.google", "abc"]),
        ("Opened it. It says: Dentist; Room 1; kim@example.com", ["Opened it."], ["Dentist", "Room", "kim"]),
    ]:
        got = book.clean(line)
        assert all(part in got for part in kept) and not [part for part in gone if part in got], (line, got)
    assert check.shape("https://calendar.google.com/calendar/u/0/r/week/2027/1/7") == "calendar/u/N/r/week/N/N/N"
    assert check.shape("https://calendar.google.com/calendar/u/1/r/eventedit/NjFxYWJj?pli=1") == "calendar/u/N/r/eventedit/ID?…"
    assert check.shape("https://calendar.google.com/calendar/r/trash") == "calendar/r/trash"
    assert check.shape("https://mail.example.com/inbox/secret") == "another site" and check.shape("") == "none"


def test_without_its_flag_nothing_reaches_the_guests_field(check):
    """Whatever a step asks of the hands: no text in the guests field, no focus on it, no Enter, no address typed."""
    done = []

    class Inner:
        def fill(self, item, text):
            done.append(("fill", item.name))

        def leave(self, item):
            done.append(("leave", item.name))

        def enter(self, hwnd):
            done.append(("enter", hwnd))
            return True

        def press(self, item):
            done.append(("press", item.name))
            return True

        def write(self, hwnd, text, *a, **kw):
            done.append(("write", text))
            return True

    book = check.Book(Path("unused.json"), TITLE, DAY, True)
    guests, place = Element(1, "combobox", "Add guests", ref="guests"), Element(2, "field", "Add location", ref="location")
    hands = check.Watch(Inner(), book, None, False)
    hands.fill(guests, "x@example.com"), hands.leave(guests), hands.fill(place, "x@example.com")
    assert hands.enter(7) is False and hands.write(7, "x@example.com") is False
    assert hands.press(Element(3, "button", "Remove guest", ref="x")) is False
    hands.fill(place, "Room 4"), hands.leave(place)
    assert hands.write(7, "Made by Voxling's own check") is True and hands.press(Element(4, "button", "Save", ref="save")) is True
    assert done == [("fill", "Add location"), ("leave", "Add location"), ("write", "Made by Voxling's own check"), ("press", "Save")]
    assert book.data["guest_steps_refused"] == 6
    allowed = check.Watch(Inner(), book, None, True)
    allowed.fill(guests, "x@example.com")
    assert allowed.enter(7) is True and done[-2:] == [("fill", "Add guests"), ("enter", 7)]


def test_a_field_it_does_not_know_is_told_by_kind_never_by_name(check, monkeypatch, tmp_path):
    """Google may call the place "Add location or a video call": the result says that the name holds Voxling's word for a
    place, and how long it is. The name itself is the page's text and stays out."""
    page = calendar(names={"place_field": "Add location or a video call"})
    code, data, text, _filled = run(check, page, monkeypatch, tmp_path)
    step = next(s for s in data["steps"] if s["step"] == "place")
    assert code == 1 and step["state"] != "done" and "no place field that Voxling knows" in step["why"], data
    assert ["combobox", len("Add location or a video call"), "latin", ["place"]] in step["page"]["other_fields"]
    assert "video call" not in text and states(data)["delete"] == "done" and data["left_behind"] == []
    assert data["open_pages"] == ["place"]  # the page it could not fill is still open, not saved: the result says so


def test_with_little_time_left_the_deletion_comes_first(check, monkeypatch, tmp_path):
    monkeypatch.setattr(check, "LIMIT_S", check.RESERVE_S + 6.0)  # under ten seconds for everything between
    page = calendar()
    before = copy.deepcopy(page.events)
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    got = states(data)
    assert code == 1 and data["outcome"].startswith("not all steps came out"), data
    assert got["make"] == "done" and got["rename"] == "skipped" and got["delete"] == "done" and got["gone"] == "done"
    assert page.events == before and data["left_behind"] == []


# =========================================================================== the guests field, only with its flag


def test_the_guests_field_is_tried_only_with_its_flag_and_nothing_is_saved(check, monkeypatch, tmp_path):
    saved = []

    class Watched(GooglePage):
        def _do(self):
            if self.job == "save":
                saved.append(tuple(self.people))
            super()._do()

    page = calendar(cls=Watched)
    before = copy.deepcopy(page.events)
    code, data, text, filled = run(check, page, monkeypatch, tmp_path, guest_field=True)
    step = next(s for s in data["steps"] if s["step"] == "guest field")
    assert code == 0 and step["state"] == "done", data
    assert step["facts"]["added"] and step["facts"]["removed"] and step["facts"]["page_closed"] and not step["facts"]["saved"]
    typed = [value for ref, value in filled if ref == "guests"]
    assert typed[0].endswith("@example.com") and typed[0] not in text  # a made-up address, never a real one
    assert sum("@" in t for t in typed) == 1  # and no other: what comes after it is a made-up name, and the field emptied
    assert saved and not any(saved)  # no page was ever saved with a guest on it
    assert page.emails == [] and page.invited == [] and page.events == before


def guest_step(check, monkeypatch, tmp_path, **kw):
    saved = []

    class Watched(GooglePage):
        def _do(self):
            if self.job == "save":
                saved.append(tuple(self.people))
            super()._do()

    page = calendar(cls=Watched, **kw)
    before = copy.deepcopy(page.events)
    code, data, text, filled = run(check, page, monkeypatch, tmp_path, guest_field=True)
    step = next(s for s in data["steps"] if s["step"] == "guest field")
    typed = [value for ref, value in filled if ref == "guests"]
    assert typed[0].endswith("@example.com") and typed[0] not in text and "example.com" not in text
    assert sum("@" in t for t in typed) == 1  # no other address: after it come a made-up name, and the field emptied
    assert saved and not any(saved) and page.emails == [] and page.invited == [] and page.events == before
    assert not [p for p in page.pressed if "kim@example.com" in p]  # nothing of the user's own event's guest
    return page, code, data, step


def test_the_guest_step_tells_where_each_remove_is_and_which_one_it_took(check, monkeypatch, tmp_path):
    """What the second real run could not tell (24 Dec 2026): which button named Remove got the press. The page here is
    as that run showed it: a guest named by a button, a row and a text, a Remove that is on the line only with the focus
    there, the meeting's own Remove at that height in the other column, and a Close known only by Google's id."""
    page, code, data, step = guest_step(check, monkeypatch, tmp_path, guest_line=("button", "row", "text"),
                                        remove_shows="focus", asks_discard=True)
    facts = step["facts"]
    assert code == 0 and step["state"] == "done" and facts["added"] and facts["removed"] and not facts["saved"], data
    assert facts["before"] == {"rows_on_the_page": 0, "removes": 0, "meeting_button": False}
    line = facts["line"]
    assert line["named_by"] == ["button", "row", "text"] and line["line"] == {"role": "row", "width": 240, "height": 24}
    assert line["named_inside_the_line"] == 2 and line["rows_on_the_page"] == 1 and line["rows_with_an_address"] == 1
    assert line["meeting_button"] is True and line["takes"] is None  # no Remove on the line before the focus is there
    assert line["removes"] == [{"where": "at its height, beyond an end", "px": 128, "whole_name": False, "words": 2,
                                "names_the_guest": False, "google_id": "xRemRtcBu"}]
    assert line["the_rule_before_took"] == 0  # the meeting's: what the skill pressed until then
    assert facts["took_out"] == "with the focus on the line" and "unmeet" not in page.pressed
    assert facts["after"]["still_named_by"] == [] and facts["after"]["rows_on_the_page"] == 0
    # The meeting that came with the guest is still on the page, so it asks whether to discard: the check says Discard.
    assert facts["close_by_name"] is False and facts["close_by_id"] is True and facts["after"]["meeting_button"] is True
    assert facts["asked_on_close"] == {"new_on_the_page": {"button": 2, "text": 1}, "discard_known": True}
    assert facts["discarded"] is True and facts["page_closed"] is True and data["open_pages"] == []
    assert page.pressed.count("discard") == 1 and page.form is None
    seen = step["page"]
    assert seen["id_names"]["xCancelBu"] == ["", 0, 0] and seen["id_names"]["xRemRtcBu"][0] == ""
    assert seen["id_names"]["xSaveBu"] == ["save", 4, 1]
    assert seen["removes"] == {"named_so": 1, "begin_so": 1, "with_a_google_id": 1} and "eventedit" in seen["roles_of"]


def test_a_guest_that_stays_listed_is_told_by_counts_and_its_page_is_discarded(check, monkeypatch, tmp_path):
    page, code, data, step = guest_step(check, monkeypatch, tmp_path, remove_needs="never", asks_discard=True)
    facts = step["facts"]
    assert code == 1 and step["state"] == "failed" and facts["added"] and not facts["removed"], data
    assert "still listed after their own Remove was pressed" in facts["why"] and facts["took_out"] == ""
    theirs, own_one = facts["line"]["removes"]  # the meeting's, in the other column, and the guest's own
    assert theirs["google_id"] == "xRemRtcBu" and theirs["px"] == 128 and facts["line"]["takes"] == 1
    assert own_one == {"where": "at its height, beyond an end", "px": 22, "whole_name": True, "words": 1,
                       "names_the_guest": False, "google_id": ""}
    assert facts["line"]["the_rule_before_took"] == 1  # with the Remove on the line from the start, the old rule took it too
    assert facts["after"]["still_named_by"] == ["row"] and facts["after"]["rows_on_the_page"] == 1
    assert facts["discarded"] is True and facts["page_closed"] is True and data["open_pages"] == []
    assert states(data)["delete"] == "done" and data["left_behind"] == [] and "unmeet" not in page.pressed


def test_a_note_of_who_was_taken_out_is_told_by_its_kinds(check, monkeypatch, tmp_path):
    _page, code, _data, step = guest_step(check, monkeypatch, tmp_path, after_remove="note")
    facts = step["facts"]
    assert code == 0 and facts["removed"] and facts["took_out"] == "at once", step
    assert facts["after"]["still_named_by"] == ["text"] and facts["after"]["new_on_the_page"] == {"button": 1, "text": 1}


def test_a_question_on_close_that_has_no_discard_is_left_as_it_is(check, monkeypatch, tmp_path):
    """Only a button whose whole name is a word for Discard is pressed, and only one of the question that came up."""
    page, code, data, step = guest_step(check, monkeypatch, tmp_path, asks_discard=True, names={"discard": "Leave"})
    facts = step["facts"]
    assert facts["removed"] and facts["asked_on_close"]["discard_known"] is False and "discarded" not in facts
    assert facts["page_closed"] is False and data["open_pages"] == ["guest field"] and "discard" not in page.pressed


# =========================================================================== Google's bin, read and never changed


def test_the_bin_is_read_for_its_own_title_and_nothing_else(check, monkeypatch, tmp_path):
    class WithBin(GooglePage):
        binned = False

        def launch(self, browser, url):
            self.binned = url.endswith("/r/trash")
            if not self.binned:
                return super().launch(browser, url)
            self.opened.append(url)
            return True, "Opened"

        def page(self, hwnd=7, page_only=True):
            if not self.binned:
                return super().page(hwnd, page_only)
            out = PageItems(url=f"{gc.HOME}/u/0/r/trash")
            out.items = [Element(n + 1, "row", name, rect=(10, 10 + 30 * n, 400, 24), screen_rect=(10, 10 + 30 * n, 400, 24), ref="x")
                         for n, name in enumerate((f"{TITLE} B, 7 January 2027", "Dentist, 3 December 2026"))]
            return out

    page = calendar(cls=WithBin)
    code, data, text, _filled = run(check, page, monkeypatch, tmp_path)
    step = next(s for s in data["steps"] if s["step"] == "bin")
    assert step["state"] == "done" and step["facts"] == {"read": True, "items": 2, "with_this_code": 1}, step
    assert code == 0 and data["outcome"] == "ok"  # in the bin is where Google keeps a deleted event: not a failure
    assert data["left_behind"] == [f'"{TITLE} B" {check.IN_BIN}'] and "Dentist" not in text
    assert page.pressed.count("keys:description") == 1 and not [p for p in page.pressed if "trash" in p.lower()]
