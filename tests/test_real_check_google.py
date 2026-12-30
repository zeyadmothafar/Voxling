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
    monkeypatch.setattr(mod, "STEADY_GAP_S", 0.01)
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


def test_without_its_flag_nothing_reaches_the_guests_field(check, monkeypatch):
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

        def page(self, hwnd, page_only=False):
            return PageItems(url=self.url)

        def fields(self, hwnd):
            return list(self.controls)  # the controls, with the one that has the focus

    book = check.Book(Path("unused.json"), TITLE, DAY, True)
    monkeypatch.setattr(book, "write", lambda: None)
    guests, place = Element(1, "combobox", "Add guests", ref="guests"), Element(2, "field", "Add location", ref="location")
    inner = Inner()
    inner.url = "https://calendar.google.com/calendar/u/0/r/eventedit/M2E1"  # an event's own page is in front
    inner.controls = [Element(1, "combobox", "Add guests", focused=True)]
    hands = check.Watch(inner, book, None, False)
    hands.page(7, True)
    hands.fill(guests, "x@example.com"), hands.leave(guests), hands.fill(place, "x@example.com")
    assert hands.enter(7) is False and hands.write(7, "x@example.com") is False
    for n, name in enumerate(("Remove guest", "Remove", "Remove x@example.com", "x@example.com verwijderen", "Eliminar")):
        assert hands.press(Element(3 + n, "button", name, ref="x")) is False
    hands.fill(place, "Room 4"), hands.leave(place)
    assert hands.write(7, "Made by Voxling's own check") is True and hands.press(Element(9, "button", "Save", ref="save")) is True
    assert done == [("fill", "Add location"), ("leave", "Add location"), ("write", "Made by Voxling's own check"), ("press", "Save")]
    assert book.data["guest_steps_refused"] == 10 and len(book.data["notes"]) == 10
    # The flag opens the guests field in the guests step, and in no other step.
    allowed = check.Watch(inner, book, None, True)
    allowed.page(7, True)
    book.begin("place")
    allowed.fill(guests, "x@example.com")
    assert allowed.enter(7) is False and allowed.press(Element(3, "button", "Remove", ref="x")) is False and len(done) == 4
    book.begin("guest field")
    allowed.fill(guests, "x@example.com")
    assert allowed.enter(7) is True and done[-2:] == [("fill", "Add guests"), ("enter", 7)]
    assert allowed.press(Element(3, "button", "Remove", ref="x")) is True
    # ... where nothing is ever saved, whatever asks for it.
    assert allowed.press(Element(9, "button", "Save", ref="save")) is False and book.step["save_tried"] is True
    assert done[-1] == ("press", "Remove")
    # Enter goes to whatever has the focus: on a guest's Remove it is let through, on Save it is not, and neither is it
    # when the focus can't be read.
    del book.step["save_tried"]
    inner.controls = [Element(5, "button", "Remove x@example.com from this event", focused=True), Element(9, "button", "Save")]
    assert allowed.enter(7) is True and done[-1] == ("enter", 7) and "save_tried" not in book.step
    inner.controls = [Element(5, "button", "Remove x@example.com from this event"), Element(9, "button", "Save", focused=True)]
    assert allowed.enter(7) is False and book.step.pop("save_tried") is True and done[-1] == ("enter", 7) and len(done) == 8
    del inner.controls
    assert allowed.enter(7) is False and book.step["save_tried"] is True and len(done) == 8


@pytest.mark.parametrize("lang", ["en", "es", "fr", "nl", "ar"])
def test_without_its_flag_its_own_event_is_still_deleted_in_every_language(check, monkeypatch, tmp_path, lang):
    """The card's Delete is called by a word that is also a guest's Remove in Spanish, French and Arabic. Refused as one,
    it left the check's own event on the calendar. A guest's Remove is a button of an event's own page."""
    page = calendar(lang=lang)
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    assert code == 0 and data["outcome"] == "ok" and states(data)["delete"] == "done" and states(data)["gone"] == "done", data
    assert data["left_behind"] == [] and "guest_steps_refused" not in data and own(page) == []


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
    assert step["facts"]["added"] and step["facts"]["removed"] and step["facts"]["page_closed"] and "save_tried" not in step["facts"]
    typed = [value for ref, value in filled if ref == "guests"]
    assert typed[0].endswith("@example.com") and typed[0] not in text  # a made-up address, never a real one
    assert sum("@" in t for t in typed) == 1  # and no other: what comes after it is a made-up name, and the field emptied
    assert saved and not any(saved)  # no page was ever saved with a guest on it
    assert page.emails == [] and page.invited == [] and page.events == before


def guest_step(check, monkeypatch, tmp_path, cls=GooglePage, **kw):
    saved = []

    class Watched(cls):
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
    """The page as the third real run read it (24 Dec 2026): the guest named by a row, two buttons and a text; a line
    440 x 40 px; the guest's own Remove at the line's height, 40 px beyond its end, named in five words with the guest;
    the organizer listed by a name, with a Remove of their own; the meeting's and the notification's own Remove; and a
    Close known only by Google's id. That run took nothing: the rule looked inside the line only."""
    page, code, data, step = guest_step(check, monkeypatch, tmp_path, guest_line=("row", "button", "remove", "text"),
                                        organizer="Dana Field", asks_discard=True)
    facts = step["facts"]
    assert code == 0 and step["state"] == "done" and facts["added"] and facts["removed"] and "save_tried" not in facts, data
    assert facts["before"] == {"rows_on_the_page": 0, "rows": [], "removes": 1, "meeting_button": False}  # the notification's
    line = facts["line"]
    # The rows of the page by sizes and counts: the organizer's (a name of two words, no address) and the guest's own.
    assert line["rows"] == [
        {"width": 440, "height": 40, "words": 2, "with_an_address": False, "can_be_a_guests": True, "google_id": "",
         "below_the_guests_line_px": -48},
        {"width": 440, "height": 40, "words": 1, "with_an_address": True, "can_be_a_guests": True, "google_id": "",
         "below_the_guests_line_px": 0}]
    assert line["named_by"] == ["row", "button", "button", "text"] and line["line"] == {"role": "row", "width": 440, "height": 40}
    assert line["named_inside_the_line"] == 1 and line["rows_on_the_page"] == 2 and line["rows_with_an_address"] == 1
    assert line["rows_that_can_be_a_guests"] == 2 and line["meeting_button"] is True
    assert line["removes"] == [
        {"where": "at its height, beyond an end", "px": 128, "whole_name": False, "words": 2, "names_the_guest": False,
         "counts_as_theirs": False, "kind": "", "google_id": "xRemRtcBu"},
        {"where": "at its height, beyond an end", "px": 80, "whole_name": False, "words": 2, "names_the_guest": False,
         "counts_as_theirs": False, "kind": "", "google_id": ""},
        {"where": "not at its height", "px": 28, "whole_name": False, "words": 7, "names_the_guest": False,
         "counts_as_theirs": False, "kind": "", "google_id": ""},  # the organizer's
        {"where": "at its height, beyond an end", "px": 40, "whole_name": False, "words": 5, "names_the_guest": True,
         "counts_as_theirs": True, "kind": "named", "google_id": ""}]
    # The skill takes the guest's own; so did its two first rules, by the place alone (as on the real page).
    assert line["takes"] == 3 and line["the_rule_before_took"] == 3 and line["the_second_rule_took"] == 3
    assert facts["took_out"] == "at once" and not {"unmeet", "unnotify", str(("organizer", "remove"))} & set(page.pressed)
    # Was the press heard? Each try, how, and after how long: one press here, and the line went.
    removal = facts["removal"]
    assert removal["at_first_look"] is True and removal["names_the_guest"] is True
    assert [t[:2] for t in removal["tries"]] == [["press", True]] and isinstance(removal["tries"][0][2], float)
    assert removal["tries"][0][3] is True  # the press went out without an error from the app
    assert facts["after"]["still_named_by"] == [] and facts["after"]["rows_on_the_page"] == 0 and facts["after"]["still_listed"] is False
    assert "line_after" not in facts
    # The meeting that came with the guest is still on the page, so it asks whether to discard: the check says Discard.
    assert facts["close_by_name"] is False and facts["close_by_id"] is True and facts["after"]["meeting_button"] is True
    # The question as the third real run read it: a window of its own, a text and two buttons.
    assert facts["asked_on_close"] == {"new_on_the_page": {"button": 2, "text": 1, "window": 1}, "discard_known": True,
                                       "answers": 2, "answers_by": "inside the new window"}
    assert facts["discarded"] is True and facts["page_closed"] is True and data["open_pages"] == []
    assert page.pressed.count("discard") == 1 and page.form is None
    seen = step["page"]
    assert seen["id_names"]["xCancelBu"] == ["", 0, 0] and seen["id_names"]["xRemRtcBu"][0] == ""
    assert seen["id_names"]["xSaveBu"] == ["save", 4, 1]
    assert seen["removes"] == {"named_so": 0, "begin_so": 4, "with_a_google_id": 1} and "eventedit" in seen["roles_of"]


OWN_REMOVE = {"where": "at its height, beyond an end", "px": 40, "whole_name": False, "words": 5, "names_the_guest": True,
              "counts_as_theirs": True, "kind": "named", "google_id": ""}


def tries(facts):
    return [t[:2] for t in facts["removal"]["tries"]]


def test_a_guest_that_stays_listed_is_told_by_counts_and_its_page_is_discarded(check, monkeypatch, tmp_path):
    """No press and no key takes the guest out: the result says which button was taken, that each of the three tries
    left the line there, and that the focus was read on the button before the key."""
    page, code, data, step = guest_step(check, monkeypatch, tmp_path, remove_needs="never", asks_discard=True)
    facts = step["facts"]
    assert code == 1 and step["state"] == "failed" and facts["added"] and not facts["removed"], data
    assert "still listed after their own Remove was pressed" in facts["why"] and facts["took_out"] == ""
    meeting, notification, own_one = facts["line"]["removes"]  # two in the other column, and the guest's own
    assert meeting["google_id"] == "xRemRtcBu" and meeting["px"] == 128 and notification["px"] == 80 and own_one == OWN_REMOVE
    assert facts["line"]["takes"] == 2 and facts["line"]["the_rule_before_took"] == 2 and facts["line"]["the_second_rule_took"] == 2
    assert tries(facts) == [["press", False], ["press, focus on the line", False], ["enter, focus on the button", False]]
    assert facts["removal"]["focus_on_the_button"] is True and "save_tried" not in facts
    assert facts["after"]["still_named_by"] == ["row", "button"] and facts["after"]["rows_on_the_page"] == 1 and facts["after"]["still_listed"]
    # The line as it reads after the tries, and whether the focus was read to be on it.
    assert facts["line_after"]["takes"] == 2 and facts["focus_on_the_line"] is True
    assert facts["discarded"] is True and facts["page_closed"] is True and data["open_pages"] == []
    assert states(data)["delete"] == "done" and data["left_behind"] == [] and not {"unmeet", "unnotify"} & set(page.pressed)


def test_the_guest_step_says_which_try_was_heard(check, monkeypatch, tmp_path):
    """What the second real run left open: its one press left the guest listed. Was a press heard at all, the second one
    with the focus asked onto the line, or only the Enter key on the button?"""
    _page, code, _data, step = guest_step(check, monkeypatch, tmp_path, remove_needs="focus", asks_discard=True)
    facts = step["facts"]
    assert code == 0 and facts["removed"] and facts["took_out"] == "at the second press, with the focus on the line", step
    assert tries(facts) == [["press", False], ["press, focus on the line", True]] and "focus_on_the_button" not in facts["removal"]
    page, code, data, step = guest_step(check, monkeypatch, tmp_path, remove_needs="keys", asks_discard=True)
    facts = step["facts"]
    assert code == 0 and facts["removed"] and facts["took_out"] == "by Enter, with the focus on their Remove", step
    assert tries(facts) == [["press", False], ["press, focus on the line", False], ["enter, focus on the button", True]]
    assert facts["removal"]["focus_on_the_button"] is True and "save_tried" not in facts
    assert facts["discarded"] is True and facts["page_closed"] is True and data["open_pages"] == [] and page.form is None


def test_a_remove_that_the_skill_does_not_take_is_told_by_where_it_is(check, monkeypatch, tmp_path):
    """A button that is only called Remove, beyond the end of the guest's row, is left alone, and the result says where it
    is and how it is named, in counts: enough to settle the rule after one run."""
    page, code, data, step = guest_step(check, monkeypatch, tmp_path, remove_at="beyond", remove_says="word", asks_discard=True)
    facts = step["facts"]
    assert code == 1 and not facts["removed"] and "no Remove on their own line" in facts["why"], data
    assert facts["line"]["takes"] is None and facts["removal"] == {}
    after = facts["line_after"]
    assert after["takes"] is None and facts["focus_on_the_line"] is True
    assert after["removes"][-1] == {"where": "at its height, beyond an end", "px": 40, "whole_name": True, "words": 1,
                                    "names_the_guest": False, "counts_as_theirs": True, "kind": "bare", "google_id": ""}
    assert not [p for p in page.pressed if "unguest" in p] and facts["page_closed"] is True and data["open_pages"] == []


def test_a_note_of_who_was_taken_out_is_told_by_its_kinds(check, monkeypatch, tmp_path):
    _page, code, _data, step = guest_step(check, monkeypatch, tmp_path, after_remove="note", remove_shows="always")
    facts = step["facts"]
    assert code == 0 and facts["removed"] and facts["took_out"] == "at once", step
    assert facts["after"]["still_named_by"] == ["text"] and facts["after"]["new_on_the_page"] == {"button": 1, "text": 1}
    assert facts["after"]["still_listed"] is False


def test_a_question_on_close_that_has_no_discard_is_left_as_it_is(check, monkeypatch, tmp_path):
    """Only a button whose whole name is a word for Discard is pressed, and only one of the question that came up."""
    page, code, data, step = guest_step(check, monkeypatch, tmp_path, asks_discard=True, names={"discard": "Leave"})
    facts = step["facts"]
    assert facts["removed"] and facts["asked_on_close"]["discard_known"] is False and "discarded" not in facts
    assert facts["page_closed"] is False and data["open_pages"] == ["guest field"] and "discard" not in page.pressed


def test_a_lone_new_button_called_like_discard_is_not_pressed(check, monkeypatch, tmp_path):
    """"Ignorer" and "Negeren" also mean Dismiss. A question has two answers: one new button of that name is a note's."""

    class Noted(GooglePage):
        def page(self, hwnd=7, page_only=True):
            out = super().page(hwnd, page_only)
            if self.asking == "discard":  # the question shows one button only
                out.items = [i for i in out.items if i.ref != "back"]
            return out

    page, code, data, step = guest_step(check, monkeypatch, tmp_path, cls=Noted, asks_discard=True, lang="fr")
    facts = step["facts"]
    assert facts["asked_on_close"] == {"new_on_the_page": {"button": 1, "text": 1, "window": 1}, "discard_known": False,
                                       "answers": 1, "answers_by": "inside the new window"}
    assert "discard" not in page.pressed and facts["page_closed"] is False and data["open_pages"] == ["guest field"]


def test_a_close_that_takes_its_time_is_not_a_page_left_open(check, monkeypatch, tmp_path):
    """A Close slower than a card takes to open (2.5 s on the real page) was told as a page left open."""
    import time

    class Slow(GooglePage):
        closes_at = 0.0

        def press(self, item):
            if item.ref == "leave" and self.form is not None and not self.new:
                self.pressed.append("leave")
                self.closes_at = time.monotonic() + 0.5  # the page goes a while after the press
                return True
            return super().press(item)

        def page(self, hwnd=7, page_only=True):
            if self.closes_at and time.monotonic() >= self.closes_at and self.form is not None:
                self.closes_at = 0.0
                self.form, self.editing, self.people, self.focus = None, None, [], ""
                self.meeting_on = False
            return super().page(hwnd, page_only)

    page, code, data, step = guest_step(check, monkeypatch, tmp_path, cls=Slow)
    facts = step["facts"]
    assert code == 0 and facts["closed_late"] is True and facts["page_closed"] is True and data["open_pages"] == [], data


# =========================================================================== a step that is cut off, or fails


def test_a_guest_step_that_runs_out_of_time_still_closes_its_page(check, monkeypatch, tmp_path):
    """With a slow Remove the step ended as "timeout": exit 1 and "nothing is left", while the page of the check's event
    was open with the made-up guest on it, unsaved, and named nowhere."""
    import time

    class Slow(GooglePage):
        def press(self, item):
            if isinstance(item.ref, tuple) and item.ref[0] == "unguest":
                time.sleep(5.6)  # longer than the step may take
                if self.form is None:
                    return True
            return super().press(item)

    monkeypatch.setattr(check, "STEP_S", 1.0)
    page, code, data, step = guest_step(check, monkeypatch, tmp_path, cls=Slow, remove_needs="never", asks_discard=True)
    facts = step["facts"]
    assert step["state"] == "timeout" and code == 1 and facts["added"] and not facts["removed"], data
    assert facts["page_closed"] is True and facts["discarded"] is True and data["open_pages"] == [] and page.form is None
    assert page.pressed.count("leave") == 1 and page.pressed.count("discard") == 1 and "save" not in page.pressed[-6:]
    assert states(data)["delete"] == "done" and states(data)["gone"] == "done" and data["left_behind"] == []


def test_a_guest_step_whose_page_can_not_be_closed_after_a_timeout_is_named(check, monkeypatch, tmp_path):
    import time

    class Slow(GooglePage):
        def press(self, item):
            if isinstance(item.ref, tuple) and item.ref[0] == "unguest":
                time.sleep(5.6)
                if self.form is None:
                    return True
            return super().press(item)

    monkeypatch.setattr(check, "STEP_S", 1.0)
    page, code, data, step = guest_step(check, monkeypatch, tmp_path, cls=Slow, remove_needs="never", asks_discard=True,
                                        names={"discard": "Leave"})
    assert step["state"] == "timeout" and step["facts"]["page_closed"] is False and data["open_pages"] == ["guest field"], data
    assert "discard" not in page.pressed and states(data)["delete"] == "done" and data["left_behind"] == []


@pytest.mark.parametrize("where", ["line_facts", "after_facts"])
def test_a_fact_that_can_not_be_worked_out_never_skips_close_or_the_deletion(check, monkeypatch, tmp_path, where):
    """Only ``Stuck`` was caught around the facts of the guests step: anything else skipped Close and the deletion, named
    nothing, and left the result file saying "running"."""
    def broken(*_a, **_kw):
        raise KeyError("a fact")

    monkeypatch.setattr(check, where, broken)
    page, code, data, step = guest_step(check, monkeypatch, tmp_path, asks_discard=True)
    facts = step["facts"]
    assert facts["line" if where == "line_facts" else "after"] == {"failed": "KeyError"}
    assert step["state"] == "done" and facts["added"] and facts["removed"] and facts["page_closed"] is True, data
    assert data["outcome"] == "ok" and code == 0 and states(data)["delete"] == "done" and data["left_behind"] == []


def test_a_guest_step_that_fails_in_any_other_way_still_closes_its_page(check, monkeypatch, tmp_path):
    def broken(self, address):
        self.hands.fill(self.named(gc._GUEST_FIELD), address)  # the made-up address is typed, and then it breaks
        raise RuntimeError("not a Stuck")

    monkeypatch.setattr(gc.Page, "add_guest", broken)
    page, code, data, step = guest_step(check, monkeypatch, tmp_path, asks_discard=True)
    assert step["state"] == "error" and step["why"] == "RuntimeError" and code == 1, data
    assert step["facts"]["page_closed"] is True and step["facts"]["page_was_open"] is True and page.form is None
    assert data["open_pages"] == [] and states(data)["delete"] == "done" and data["left_behind"] == []
    assert data["outcome"].startswith("not all steps came out")


def test_a_place_step_that_runs_out_of_time_names_its_open_page(check, monkeypatch, tmp_path):
    """The same gap for a step of the skill's own: its page stays open with what was typed, and the result says so."""
    import time

    class Slow(GooglePage):
        def fill(self, item, text):
            super().fill(item, text)
            if item.ref == "location":
                time.sleep(5.6)

    monkeypatch.setattr(check, "STEP_S", 1.0)
    page = calendar(cls=Slow)
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    got = states(data)
    assert got["place"] == "timeout" and "place" in data["open_pages"] and code == 1, data
    assert got["delete"] == "done" and got["gone"] == "done" and data["left_behind"] == [] and own(page) == []


def test_a_check_that_breaks_says_so_and_names_what_may_be_left(check, monkeypatch, tmp_path):
    """``_run`` caught only a timeout: any other error left the result file saying "running", with nothing named."""
    async def broken(self, guest_field, bin_):
        self.book.begin("make")
        raise ValueError("anything")

    monkeypatch.setattr(check.Check, "run", broken)
    page = calendar()
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    assert code == 2 and data["outcome"] == "the check failed (ValueError)" and states(data) == {"make": "error"}, data
    assert len(data["left_behind"]) == 1 and data["left_behind"][0].startswith(f'perhaps "{TITLE}"')


def test_a_step_that_raises_is_named_and_the_deletion_still_comes(check, monkeypatch, tmp_path):
    change = check.Check.change

    async def broken(self, step):
        if step == "move":
            self.book.begin(step)
            raise OSError("anything")
        await change(self, step)

    monkeypatch.setattr(check.Check, "change", broken)
    page = calendar()
    code, data, _text, _filled = run(check, page, monkeypatch, tmp_path)
    got = states(data)
    assert got["move"] == "error" and got["place"] == "done" and got["delete"] == "done" and got["gone"] == "done", data
    assert code == 1 and data["left_behind"] == [] and own(page) == []
    assert next(s for s in data["steps"] if s["step"] == "move")["why"] == "OSError"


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


# --------------------------------------------------------------------------- the fifth real run (24 Dec 2026, on 65e9205)
#
# The guest was taken out at the first press, and the check then left the event's page open: at the moment the question
# "discard?" came up, the page had drawn itself anew (the guest's line had gone), 19 buttons read as new by their places,
# and all of them counted as answers of the question. Discard is pressed only among 2 to 4 answers, so it was not.


class Redrawn(GooglePage):
    """The rest of the page is drawn anew at the moment its Close is pressed: after the reading that Close starts from,
    and before the question is read. (``redraw_s`` gives the page its toolbar; the time itself never comes.) As on the
    real page, what is behind a question is read with it (``hidden_behind``)."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **{"redraw_s": 999.0, "hidden_behind": False, **kw})

    def press(self, item):
        if item.ref == "leave" and self.form is not None and not self.asking:
            self.moved += 16
        return super().press(item)


def test_a_page_that_draws_itself_anew_after_the_guest_went_is_still_closed(check, monkeypatch, tmp_path):
    """As the fifth real run: more buttons are new by their places than a question has answers. The answers of the
    question are the buttons inside its own window, so Discard is known and pressed, and the page closes."""
    page, code, data, step = guest_step(check, monkeypatch, tmp_path, cls=Redrawn, asks_discard=True)
    facts = step["facts"]
    assert code == 0 and step["state"] == "done" and facts["added"] and facts["removed"], data
    asked = facts["asked_on_close"]
    # The meeting's and the notification's own Remove, the six buttons of the toolbar, and the question's two.
    assert asked["new_on_the_page"]["button"] == 10 and asked["new_on_the_page"]["window"] == 1, asked
    assert asked["answers"] == 2 and asked["discard_known"] is True and asked["answers_by"] == "inside the new window", asked
    assert facts["discarded"] is True and facts["page_closed"] is True and data["open_pages"] == [], facts
    assert page.pressed.count("discard") == 1 and page.form is None and "save_tried" not in facts


def test_close_starts_from_a_page_that_draws_itself_no_more(check, monkeypatch, tmp_path):
    """The stand-in draws the rest of its page anew 0.05 s after the guest's line went. Close reads the page until three
    readings in a row are the same, so what is new afterwards is the question alone."""
    monkeypatch.setattr(check, "STEADY_GAP_S", 0.06)
    page, code, data, step = guest_step(check, monkeypatch, tmp_path, redraw_s=0.05, hidden_behind=False, asks_discard=True)
    facts = step["facts"]
    assert code == 0 and facts["removed"] and page.moved == 16, data
    assert facts["steady_after_s"] is not None and 0.1 <= facts["steady_after_s"] <= 1.0, facts
    assert facts["asked_on_close"] == {"new_on_the_page": {"button": 2, "text": 1, "window": 1}, "discard_known": True,
                                       "answers": 2, "answers_by": "inside the new window"}
    assert facts["discarded"] is True and facts["page_closed"] is True and data["open_pages"] == []


def test_a_page_that_never_stops_drawing_itself_anew_does_not_hold_close_up(check, monkeypatch, tmp_path):
    """Bounded: a page that reads differently every time gets ``STEADY_S`` and no more, and the result says so."""
    import time

    monkeypatch.setattr(check, "STEADY_S", 0.2)

    class Restless(Redrawn):
        def page(self, hwnd=7, page_only=True):
            if self.form is not None and not self.asking and not any(p.endswith("@example.com") for p in self.people):
                self.moved += 16  # ... once the guest has gone
            return super().page(hwnd, page_only)

    begun = time.monotonic()
    page, code, data, step = guest_step(check, monkeypatch, tmp_path, cls=Restless, asks_discard=True)
    facts = step["facts"]
    assert facts["removed"] and facts["steady_after_s"] is None and time.monotonic() - begun < 20, facts
    assert facts["asked_on_close"]["answers"] == 2 and facts["page_closed"] is True and data["open_pages"] == []


def _thing(n, role, name, rect):
    return Element(n, role, name, rect=rect, screen_rect=rect, ref=name)


PAGE_BUTTONS = [("Bold", (100, 334, 28, 24)), ("Italic", (134, 334, 28, 24)), ("Remove notification", (608, 192, 24, 24)),
                ("Save", (900, 10, 80, 40)), ("Discard", (300, 600, 80, 30))]


def test_the_answers_of_a_question_are_the_buttons_inside_its_own_window(check):
    """What the page has drawn anew is new too. A button of the page that is called Discard is no answer either."""
    page = [_thing(n + 1, "button", name, rect) for n, (name, rect) in enumerate(PAGE_BUTTONS)]
    box = _thing(9, "window", "Discard unsaved changes?", (480, 280, 440, 220))
    inside = [_thing(10, "text", "Discard unsaved changes?", (500, 300, 300, 30)),
              _thing(11, "button", "Cancel", (640, 440, 80, 36)), _thing(12, "button", "Discard", (730, 440, 80, 36))]
    now = [*page, box, *inside]
    got, how = check.question_answers(now, now)  # all of it is new
    assert [i.n for i in got] == [11, 12] and how == "inside the new window"
    # A window without a size: what the page gives after it.
    flat = _thing(9, "window", "Discard unsaved changes?", (0, 0, 0, 0))
    now = [*page, flat, *inside]
    got, how = check.question_answers(now, now)
    assert [i.n for i in got] == [11, 12] and how == "after the new window"
    # No window at all (a page that shows its question in another way): every new button, as it was.
    now = [*page, *inside]
    got, how = check.question_answers(now, now)
    assert len(got) == 7 and how == "every new button"
    # Only what is new counts: a button of the page inside the window's place that was there before is no answer.
    got, how = check.question_answers([*page, box, *inside], [box, *inside])
    assert [i.n for i in got] == [11, 12] and how == "inside the new window"


def test_a_window_as_large_as_the_page_is_told_from_the_page_by_what_was_there_before(check):
    """Should the real question's window be the whole page and stand before the page's own controls, all of them are
    inside and after it. What the page has drawn anew it had before under the same name; the question's answers it had
    not."""
    box = _thing(1, "window", "Discard unsaved changes?", (0, 0, 1280, 860))
    page = [_thing(n + 2, "button", name, rect) for n, (name, rect) in enumerate(PAGE_BUTTONS[:4])]
    inside = [_thing(11, "button", "Cancel", (640, 440, 80, 36)), _thing(12, "button", "Discard", (730, 440, 80, 36))]
    now = [box, *page, *inside]
    known = frozenset((i.role, i.name) for i in page)
    got, how = check.question_answers(now, now)  # nothing known of the page before: all six, too many to press one of
    assert len(got) == 6 and how == "inside the new window"
    got, how = check.question_answers(now, now, known)
    assert [i.n for i in got] == [11, 12] and how == "inside the new window, new by its name"
    # A page that had a Discard of its own before: the question's is not told from it, so only Cancel is left, and one
    # answer is no question (nothing is pressed).
    own = _thing(7, "button", "Discard", (300, 600, 80, 30))
    got, how = check.question_answers([box, *page, own, *inside], [box, *page, own, *inside], known | {("button", "Discard")})
    assert [i.name for i in got] == ["Cancel"]
    # Four answers or fewer are never thinned out: a question may hold a button that the page has too.
    got, how = check.question_answers([box, page[0], *inside], [box, page[0], *inside], known)
    assert len(got) == 3 and how == "inside the new window"


def test_a_question_whose_window_is_the_whole_page_is_still_answered(check, monkeypatch, tmp_path):
    """The whole way: the window as large as the page and before everything else, on a page that drew itself anew."""

    class Wide(Redrawn):
        def page(self, hwnd=7, page_only=True):
            out = super().page(hwnd, page_only)
            box = next((i for i in out.items if i.ref == "dialog"), None)
            if box is not None:
                out.items.remove(box)
                out.items.insert(0, replace(box, rect=(0, 0, 1280, 860), screen_rect=(0, 0, 1280, 860)))
            return out

    page, code, data, step = guest_step(check, monkeypatch, tmp_path, cls=Wide, asks_discard=True)
    asked = step["facts"]["asked_on_close"]
    assert asked["new_on_the_page"]["button"] == 10 and asked["answers"] == 2 and asked["discard_known"] is True, asked
    assert asked["answers_by"] == "inside the new window, new by its name"
    assert step["facts"]["page_closed"] is True and data["open_pages"] == [] and page.pressed.count("discard") == 1


def test_of_two_new_windows_the_last_one_has_the_answers(check):
    first = _thing(1, "window", "Event details", (300, 200, 600, 400))
    box = _thing(3, "window", "Discard unsaved changes?", (480, 280, 440, 220))
    now = [first, _thing(2, "button", "Close", (860, 210, 30, 30)), box,
           _thing(4, "button", "Cancel", (640, 440, 80, 36)), _thing(5, "button", "Discard", (730, 440, 80, 36))]
    got, how = check.question_answers(now, now)
    assert [i.n for i in got] == [4, 5] and how == "inside the new window"


# =========================================================================== saved people, said in another writing (--people)


def test_the_people_step_finds_both_saved_people_and_saves_nothing(check, monkeypatch, tmp_path):
    from voxling.core import people as P

    mine = tmp_path / "profile" / "people.json"  # the people list of the profile: never read, never written
    monkeypatch.setattr(P, "store_path", lambda: mine)
    saved = []

    class Watched(GooglePage):
        def _do(self):
            if self.job == "save":
                saved.append(tuple(self.people))
            super()._do()

    page = calendar(cls=Watched)
    before = copy.deepcopy(page.events)
    code, data, text, filled = run(check, page, monkeypatch, tmp_path, people=True)
    step = next(s for s in data["steps"] if s["step"] == "people")
    assert code == 0 and data["outcome"] == "ok" and step["state"] == "done" and data["left_behind"] == [], data
    assert step["facts"] == {"saved_in_its_own_list": 2, "said": 2, "questions": 1, "answered_yes": 0, "guests_on_the_question": 2,
                             "with_an_address_from_the_list": 2, "each_is_the_saved_person": True, "events_of_this_run_after": 0}
    assert step["asked"][0]["answer"] == "no" and "why" not in step
    assert [s["step"] for s in data["steps"]].index("people") > [s["step"] for s in data["steps"]].index("gone")
    assert page.events == before and page.emails == [] and page.invited == []  # nothing was saved, nobody was invited
    assert not any(people for people in saved)  # no page was ever saved with a guest on it
    assert not [ref for ref, _text in filled if ref == "guests"] and "keys:guests" not in page.pressed  # none was typed
    assert not mine.exists() and P.store_path() == mine  # the profile's list was not touched, and is the list again
    assert "example.com" not in text  # counts only: not even the made-up addresses


def test_without_its_flag_there_is_no_people_step(check, monkeypatch, tmp_path):
    code, data, _text, _filled = run(check, calendar(), monkeypatch, tmp_path)
    assert code == 0 and "people" not in states(data)
    said = "\n".join(check.would_do(DAY, False, True))
    assert "people list" not in said and "people list" in "\n".join(check.would_do(DAY, False, True, False, True))


def test_a_saved_person_who_is_not_found_is_told_and_still_nothing_is_saved(check, monkeypatch, tmp_path):
    monkeypatch.setattr(check, "PEOPLE_SAID", ("سارة", "Zqxv"))  # the second is nobody in the list
    page = calendar()
    before = copy.deepcopy(page.events)
    code, data, _text, filled = run(check, page, monkeypatch, tmp_path, people=True)
    step = next(s for s in data["steps"] if s["step"] == "people")
    assert code == 1 and step["state"] == "not as expected" and data["left_behind"] == [], data
    assert step["facts"]["with_an_address_from_the_list"] == 1 and step["facts"]["each_is_the_saved_person"] is False
    assert step["facts"]["answered_yes"] == 0 and step["facts"]["events_of_this_run_after"] == 0
    assert page.events == before and page.invited == [] and not [ref for ref, _text in filled if ref == "guests"]


def test_the_people_step_is_left_out_when_its_own_event_is_still_there(check, monkeypatch, tmp_path):
    class Sticky(GooglePage):
        def _do(self):
            self.works = self.job != "delete"  # Delete is pressed, and the event stays
            super()._do()
            self.works = True

    code, data, _text, _filled = run(check, calendar(cls=Sticky), monkeypatch, tmp_path, people=True)
    assert states(data).get("people") == "skipped" and code == 2, data

