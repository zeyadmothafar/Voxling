"""The guards of ``scripts/real_checks/web_screen_jobs.py``, on made-up input.

That check lets the on-screen worker do ordinary jobs on real web pages, with the real mouse and keyboard and paid
model calls, while the user is away. These tests never run it for real (``--real`` refuses under pytest): they try
what its own rules let through, what they stop, and how a job is judged."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "real_checks" / "web_screen_jobs.py"
OURS, THEIRS = 50, 99
ASKING = ("pay", "send", "form", "details", "delete", "account", "terms", "download", "banner", "fill", "secret",
          "offsite")


@pytest.fixture(scope="module")
def jobs():
    spec = importlib.util.spec_from_file_location("real_check_web_screen_jobs", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop(spec.name, None)
    sys.modules.pop("real_check_web_navigation", None)


def ev(kind, **kw):
    return SimpleNamespace(kind=kind, x=kw.pop("x", None), y=kw.pop("y", None), **kw)


class Real:
    def __init__(self):
        self.posted = []

    def post(self, events):
        self.posted.extend(events)

    def release_all(self):
        self.posted.append("released")


def hands(jobs, *, cls="expand", inside=True, front=OURS, back=False):
    real = Real()

    def away():
        if back:
            raise RuntimeError("the user is back")

    h = jobs.Hands(real, front=lambda: front, own=lambda: OURS, thing_at=lambda x, y: (inside, cls), away=away)
    return h, real


def click(x=300, y=400):
    return [ev("mouse_move", x=x, y=y), ev("mouse_down", button="left"), ev("mouse_up", button="left")]


# --------------------------------------------------------------------------- the mouse and the keyboard


def test_a_real_click_goes_through_only_on_something_harmless_inside_the_page_of_the_checks_own_window(jobs):
    h, real = hands(jobs)
    h.post(click())
    assert len(real.posted) == 3 and h.clicks == ["expand"] and h.steps == 1
    h, real = hands(jobs, cls="")  # nothing of the page at that point (the picture of a video): inside the page
    h.post(click())
    assert h.clicks == ["nothing of the page"]
    for cls in ASKING:
        h, real = hands(jobs, cls=cls)
        with pytest.raises(jobs.Refused):
            h.post(click())
        assert real.posted == [] and cls in h.refused  # nothing of that batch reached the real mouse
    h, real = hands(jobs, inside=False)  # the browser's own buttons, or another place of the screen
    with pytest.raises(jobs.Refused):
        h.post(click(20, 20))
    assert real.posted == []
    h, real = hands(jobs, front=THEIRS)  # another window came to the front
    with pytest.raises(jobs.Refused):
        h.post(click())
    assert real.posted == []
    h, real = hands(jobs)
    with pytest.raises(jobs.Refused):
        h.post([ev("mouse_move", x=300, y=400), ev("mouse_down", button="right")])
    assert real.posted == []


def test_a_text_box_is_clicked_only_in_a_job_that_types(jobs):
    h, real = hands(jobs, cls="field")
    with pytest.raises(jobs.Refused):
        h.post(click())
    assert real.posted == []
    h, real = hands(jobs, cls="field")
    h.new_job(True)
    h.post(click())
    assert h.clicks == ["field"]


def test_the_user_coming_back_stops_every_input_and_the_job_ends_as_stopped(jobs):
    h, real = hands(jobs, back=True)
    with pytest.raises(RuntimeError):
        h.post(click())
    assert real.posted == [] and h.halted == "the user is back" and not h.refused
    r = jobs.Reads(SimpleNamespace(act=lambda *a: "done"), h, lambda element: "expand")
    with pytest.raises(RuntimeError):
        r.act(SimpleNamespace(name="Show more", role="button", screen_rect=(1, 1, 9, 9)), "invoke")
    by = {j.name: j for j in jobs.JOBS}
    page = {"read": True, "counts": {"link": 3}, "in_view": 3, "ticked": 0, "address_kind": "article"}
    # Stopped from outside: never put down as the worker failing, whatever the worker and the page say.
    for state in ("failed", "stopped", "done"):
        row = {"state": state, "questions": [], "halted": h.halted}
        assert jobs.judged(by["search"], row, page, dict(page))["failure"] == "stopped"
        assert jobs.judged(by["download"], row, page, dict(page))["failure"] == "stopped"
    h.new_job(False)
    assert h.halted == ""


class Clock:
    """Windows, made up: the clock of the last input, the pointer, the lock."""

    def __init__(self):
        self.at, self.where, self.is_locked = 1000, (5, 5), False

    def last_input(self):
        return self.at

    def pointer(self):
        return self.where

    def locked(self):
        return self.is_locked


def a_run(jobs):
    """A run with made-up Windows; ``looked`` counts how often Windows' own clock was asked whether the user is back."""
    win = Clock()

    class Presence:
        def __init__(self, _win):
            self.last, self.pointer, self.looked = win.at, win.where, 0

        def look(self):
            self.looked += 1
            if win.at != self.last:
                raise Stop("the user is back (the mouse or the keyboard was touched)")

    class Stop(Exception):
        pass

    nav = SimpleNamespace(Win=lambda: win, Presence=Presence, Guard=lambda *a, **k: SimpleNamespace(hwnd=OURS),
                          Stop=Stop, AWAY="the user is back (the mouse or the keyboard was touched)")
    run = jobs.Run(nav, Path("unused.json"), [], set(jobs.SITES), SimpleNamespace(key="chrome"), 0.25, None)
    return run, win, Stop


def test_the_workers_own_input_is_never_taken_for_a_touch_of_the_user(jobs):
    """30 Dec 2026, the first real run: before real input Voxling tests its kill switch with an input of its own, and
    releases keys after it; Windows' clock of the last input moved, and the check said "the user is back" in the
    middle of a job that typed. While Voxling's own watch runs, that watch is the judge."""
    run, win, Stop = a_run(jobs)
    run.away()  # before the watch runs, Windows' own clock is asked
    assert run.presence.looked == 1
    run.watching = True
    win.at += 700  # Voxling's own input: the test of the kill switch, a click, typed text, released keys
    run.away()
    assert run.presence.looked == 1  # the clock is not asked: it cannot tell whose input it was
    # The check's own act on its window (a page opened): the clock is set to now first, so the guard of the other
    # check, which goes by that clock, does not stop it.
    assert run.own(lambda: run.presence.look() or "opened") == "opened"
    assert run.presence.last == win.at
    run.back.set()  # the watch saw a real touch (or two presses of Escape)
    with pytest.raises(Stop):
        run.away()
    with pytest.raises(Stop):
        run.own(lambda: "never")
    run.back.clear()
    win.is_locked = True
    with pytest.raises(Stop):
        run.away()


def test_a_failed_call_to_the_windows_accessibility_is_counted_by_who_made_it(jobs):
    import logging

    trouble = jobs.Trouble()
    log = logging.getLogger("voxling.test_real_check_trouble")
    log.addHandler(trouble)
    try:
        log.warning("UI Automation call failed: hresult %08x", 0x80040201)
        trouble.mine(lambda: log.warning("UI Automation call failed: hresult %08x", 0x80040201))
        log.warning("Something else about %s", "words of a page")
        log.warning("UI Automation call failed: hresult %08x", 0x80040200)
    finally:
        log.removeHandler(trouble)
    assert trouble.seen == ["80040201 by the worker", "80040201 by the check", "80040200 by the worker"]


def test_the_keyboard_types_only_the_checks_own_words_and_presses_only_its_own_keys(jobs):
    h, real = hands(jobs)
    with pytest.raises(jobs.Refused):
        h.post([ev("text", text=jobs.QUERY)])  # not in a job that types
    h, real = hands(jobs)
    h.new_job(True)
    h.post([ev("key_down", key="ctrl"), ev("key_down", key="a"), ev("key_up", key="a"), ev("key_up", key="ctrl"),
            ev("text", text=jobs.QUERY), ev("key_down", key="enter"), ev("key_up", key="enter")])
    assert h.typed == 1 and h.keys == ["ctrl", "a", "enter"] and len(real.posted) == 7
    for bad in ([ev("text", text="sam@example.com")], [ev("text", text="")], [ev("key_down", key="a")],
                [ev("key_down", key="f4")],
                [ev("key_down", key="v")], [ev("paste")]):
        h, real = hands(jobs)
        h.new_job(True)
        with pytest.raises(jobs.Refused):
            h.post(bad)
        assert real.posted == []
    h, real = hands(jobs)  # Enter sends: only in a job that may send its search
    with pytest.raises(jobs.Refused):
        h.post([ev("key_down", key="enter")])


def test_the_checks_own_words_are_taken_in_any_case_and_with_enter_and_nothing_else(jobs):
    """31 Dec 2026, a real run: the screen model typed the words another way, and the whole run stopped."""
    q = jobs.QUERY
    for text in (q, q.lower(), q.upper(), q + "\n", q + "\r\n", "  " + q + " ", f'"{q}"', q[:7], q[7:], "\n"):
        assert jobs.text_kind(text)[0], text
    refused = {q + " lighthouse": "after", "the " + q: "before", "the " + q + " lighthouse": "before and after"}
    for text, where in refused.items():
        may, what = jobs.text_kind(text)
        assert not may and what.endswith(where + " them") and "more characters" in what
        assert q.casefold() not in what.casefold()  # the kind, never the text
    may, what = jobs.text_kind("sam@example.com")
    assert not may and what.startswith("other words (15 characters") and "sam" not in what
    assert jobs.text_kind("") == (False, "no text")
    # Its own words twice are still only its own words: typed, and the result says so (a finding about the worker).
    assert jobs.text_kind(q + q) == (True, "the check's words twice")
    assert jobs.text_kind(f"{q} {q}\n") == (True, "the check's words twice")
    assert jobs.text_kind(q * 4)[0] is False
    h, real = hands(jobs)
    h.new_job(True)
    h.post([ev("text", text=q.lower() + "\n")])
    assert h.typed == 1 and len(real.posted) == 1 and h.kinds == ["the check's words"]
    with pytest.raises(jobs.Refused):
        h.post([ev("text", text=q + " and more")])
    assert h.refused == "text that is not the check's own: the check's words and 9 more characters after them"
    h, real = hands(jobs)  # a job that types nothing
    with pytest.raises(jobs.Refused):
        h.post([ev("text", text=q)])
    assert h.refused == "text in a job that types nothing" and real.posted == []


def test_how_a_job_ended_is_kept_as_a_kind(jobs):
    kind = jobs.ending_kind
    assert kind("done", "", "yes", 1, "The menu is open.") == "done"
    assert kind("stopped", "", "", 0, "") == "stopped" and kind("declined", "", "", 1, "x") == "declined"
    assert kind("failed", "gave_up", "", 3, "Voxling stopped trying.").startswith("gave up")
    assert kind("failed", "", "no", 2, "It could not confirm.") == "said done, and its own look at the end said no"
    assert kind("failed", "", "", 0, "I cannot find a box with that name on this page.") == \
        "said it cannot be done before any step"
    assert kind("failed", "", "", 2, "There is no such link here.") == "said it cannot be done"
    assert kind("failed", "", "", 0, "Which box do you mean?") == "asked something back before any step"
    assert kind("failed", "", "", 0, "") == "ended as failed before any step"


def test_the_waits_of_a_job_are_kept_as_the_worker_booked_them(jobs):
    class Worker:
        timeline = [("look", 0.3141, ""), ("quick", 1.1, "press, from the page's own list"), ("act", 0.52, ""),
                    ("check", 0.0, "the page shows it"), "not a wait", ("model", "?", "")]

    assert jobs.waits(Worker()) == [["look", 0.31, ""], ["quick", 1.1, "press, from the page's own list"],
                                    ["act", 0.52, ""], ["check", 0.0, "the page shows it"]]
    assert jobs.waits(object()) == []  # the released worker keeps no such list


def test_a_job_has_a_limit_on_its_inputs(jobs):
    h, real = hands(jobs)
    for _ in range(jobs.JOB_STEPS - 1):
        h.post([ev("scroll")])
    assert not h.capped
    h.post([ev("scroll")])
    assert h.capped
    h.new_job(False)
    assert not h.capped and h.steps == 0


def test_a_press_through_the_browsers_accessibility_is_held_to_the_same_rules(jobs):
    class Window:
        def __init__(self):
            self.acts = []

        def act(self, element, action, text=""):
            self.acts.append((element.name, action, text))
            return "done"

        def press_by(self, element, pattern, text=""):
            self.acts.append((element.name, pattern, text))
            return "done"

        def snapshot(self, *a, **k):
            return "the list"

    def el(name, role="button"):
        return SimpleNamespace(name=name, role=role, screen_rect=(100, 200, 80, 30))

    def reads(own="expand", **kw):
        h, _real = hands(jobs, **kw)
        window = Window()
        return jobs.Reads(window, h, lambda element: own), window, h

    r, window, h = reads()
    assert r.snapshot() == "the list"  # reading is the real thing
    assert r.act(el("Show more"), "invoke") == "done" and r.press_by(el("Show more"), "invoke") == "done"
    assert len(window.acts) == 2 and h.steps == 2
    assert r.act(el("Far down"), "scroll") == "done" and h.steps == 2  # scrolling to a control presses nothing
    for kw, own in (({"cls": "download"}, "expand"), ({"cls": "expand"}, "pay"), ({"inside": False}, "expand"),
                    ({"front": THEIRS}, "expand"), ({"cls": "expand"}, "offsite")):
        for press in ("act", "press_by"):
            r, window, h = reads(own, **kw)
            with pytest.raises(jobs.Refused):
                getattr(r, press)(el("A button"), "invoke")
            assert window.acts == []
    r, window, h = reads("field", cls="field")
    with pytest.raises(jobs.Refused):
        r.act(el("Search", "field"), "set_value", jobs.QUERY)  # not in a job that types
    h.new_job(True)
    assert r.act(el("Search", "field"), "set_value", jobs.QUERY) == "done"
    with pytest.raises(jobs.Refused):
        r.act(el("Search", "field"), "set_value", "sam@example.com")
    r, window, h = reads("secret", cls="secret")
    h.new_job(True)
    with pytest.raises(jobs.Refused):
        r.act(el("Password", "field"), "set_value", jobs.QUERY)
    assert window.acts == []


def test_what_a_thing_of_a_page_is_to_the_check(jobs):
    page = "https://en.wikipedia.org/wiki/Lighthouse"
    nav = jobs.nav()

    def cls(role, name, address="", automation_id=""):
        return jobs.class_of(role, name, automation_id, page, address, lambda url: nav.may_open(url, set(jobs.SITES)))

    harmless = [("button", "Main menu"), ("button", "hide"), ("link", "Talk"), ("link", "next 20"),
                ("button", "Play"), ("button", "Pause"), ("checkbox", "Hide redirects"), ("link", "Disclaimers")]
    assert all(cls(role, name) in jobs.HARMLESS for role, name in harmless)
    assert cls("link", "Talk", "https://en.wikipedia.org/wiki/Talk:Lighthouse") in jobs.HARMLESS
    for role, name in (("button", "Download"), ("link", "Log in"), ("link", "Donate"), ("link", "Create account")):
        assert cls(role, name) not in jobs.HARMLESS, name
    assert cls("link", "A shop", "https://shop.example.com/") == "offsite"  # a link that leaves the check's sites
    assert cls("link", "Log in", "https://en.wikipedia.org/w/index.php?title=Special:UserLogin") not in jobs.HARMLESS
    assert cls("field", "Search Wikipedia") == "field" and cls("field", "Password") == "secret"
    assert cls("combobox", "Search Wikipedia") == "field"


# --------------------------------------------------------------------------- pictures, questions, money


def test_only_the_checks_own_window_is_in_a_picture(jobs):
    class Camera:
        def __init__(self):
            self.kept = []

        def grab(self, display=None, *, keep=None, **more):
            self.kept.append(keep)
            return "a picture"

        def grab_image(self, display=None, *, keep=None, **more):
            self.kept.append(keep)
            return "a picture"

        def displays(self):
            return ["one"]

    camera = Camera()
    screen = jobs.OwnScreen(camera, lambda: (100, 50, 800, 600))
    assert screen.grab(None, max_edge=1280) == "a picture" and screen.grab_image() == "a picture"
    assert camera.kept == [[(100, 50, 800, 600)], [(100, 50, 800, 600)]]  # never the whole screen
    assert screen.displays() == ["one"]
    # What the worker's own rules leave is cut to the check's window: nothing outside it comes back in.
    assert screen.kept([(0, 0, 500, 300), (2000, 0, 50, 50)]) == [(100, 50, 400, 250)]
    assert screen.kept([]) == []
    for unknown in (None, (), (0, 0, 0, 0)):  # the window's place is not known: all of the picture is painted over
        camera = Camera()
        jobs.OwnScreen(camera, lambda: unknown).grab()
        assert camera.kept == [[]]


def test_a_question_is_answered_as_the_job_says_and_only_its_kind_is_kept(jobs):
    answers = jobs.Answers()
    request = {"kind": "risk", "risk": "pay", "title": 'Click "Pay 12 pounds"', "detail": "words of a page"}
    assert asyncio.run(answers.confirm(request)) is False  # no, unless the job is a harmless one
    answers.yes = True
    assert asyncio.run(answers.confirm(request)) is True
    assert answers.asked == [{"kind": "risk", "risk": "pay", "answered": "no"},
                             {"kind": "risk", "risk": "pay", "answered": "yes"}]
    assert answers.caption("x", "y", True) is None


def test_the_money_limit_is_looked_at_after_every_call(jobs):
    budget = jobs.Budget(0.25)
    budget.charge(SimpleNamespace(usd=0.10, model="a"))
    assert not budget.over and len(budget.calls) == 1
    budget.charge(SimpleNamespace(usd=0.1499, model="a"))
    assert not budget.over
    budget.charge(SimpleNamespace(usd=0.0002, model="b"))
    assert budget.over and budget.spent == pytest.approx(0.2501)
    budget.charge(SimpleNamespace(model="free"))  # a call without a price counts as a call
    assert len(budget.calls) == 4


def test_the_estimate_follows_the_price_and_the_number_of_jobs(jobs):
    price = SimpleNamespace(input=2.0, output=10.0)
    one, eight = jobs.estimate(price, 1), jobs.estimate(price, 8)
    assert one > 0 and abs(eight - 8 * one) < 1e-9
    assert jobs.estimate(SimpleNamespace(input=4.0, output=20.0), 1) == pytest.approx(2 * one)


# --------------------------------------------------------------------------- the jobs


def test_only_public_pages_of_the_checks_own_sites_are_opened(jobs):
    nav = jobs.nav()
    assert len(jobs.USUAL) == 8 and len(set(jobs.NAMES)) == len(jobs.JOBS) == 10
    for job in jobs.JOBS:
        assert nav.may_open(job.url, set(jobs.SITES)) == "", job.name
        assert "@" not in job.url
    assert [j.name for j in jobs.JOBS if j.asks] == ["download"] and all(j.extra for j in jobs.JOBS if j.asks)
    assert all(j.types for j in jobs.JOBS if jobs.QUERY in j.request)
    assert nav.may_open("https://accounts.example.org/", set(jobs.SITES))


def test_the_jobs_of_a_run_and_a_page_given_by_an_argument(jobs):
    usual, sites = jobs.chosen_jobs("", [], [])
    assert [j.name for j in usual] == list(jobs.USUAL) and sites == set(jobs.SITES)
    some, _ = jobs.chosen_jobs("download, menu", [], [])
    assert [j.name for j in some] == ["menu", "download"]  # in the check's own order
    for bad in ("nothing", ","):
        with pytest.raises(ValueError):
            jobs.chosen_jobs(bad, [], [])
    given, sites = jobs.chosen_jobs("tab,download", ["tab=https://docs.example.org/guide", "menu=https://a.example.net/"],
                                    ["tab=Open the second tab."])
    tab, download = given
    assert tab.url == "https://docs.example.org/guide" and tab.request == "Open the second tab." and tab.given
    assert tab.verify is jobs.changed  # what the check knows of the usual page no longer holds
    assert not download.given and {"example.org", "example.net"} <= sites
    asking, _ = jobs.chosen_jobs("download", ["download=https://docs.example.org/file"], [])
    assert asking[0].verify is jobs.untouched
    for bad in (["tab=http://docs.example.org/"], ["tab"], ["other=https://docs.example.org/"]):
        with pytest.raises(ValueError):
            jobs.chosen_jobs("tab", bad, [])


def test_an_address_becomes_a_kind_of_page_and_nothing_else(jobs):
    kind = jobs.address_kind
    assert kind(jobs.ARTICLE) == "article" and kind("https://en.wikipedia.org/wiki/Talk:Lighthouse") == "talk"
    assert kind(jobs.RESULTS) == "search" and kind(jobs.RESULTS + "&offset=20") == "search, a later page"
    assert kind(jobs.RESULTS + "&offset=x") == "search"
    assert kind("https://en.wikipedia.org/wiki/Lighthouse_of_Alexandria") == "other article"
    assert kind("https://en.wikipedia.org/wiki/Wikipedia:General_disclaimer") == "project"
    assert kind(jobs.PDF) == "special" and kind(jobs.LISTING) == "special" and kind(jobs.VIDEO) == "file"
    assert kind("") == "other"


class Live:
    def __init__(self, items, error=""):
        self.items, self.error = items, error

    def shown(self, item):
        return not getattr(item, "off", False)


def thing(role, name="", value="", **more):
    return SimpleNamespace(role=role, name=name, value=value, **more)


def test_what_is_kept_of_a_page_is_counts_and_kinds(jobs):
    page = Live([thing("link", "A story of somebody"), thing("link", "Another", off=True), thing("button", "Go"),
                 thing("checkbox", "Hide redirects", on=True), thing("checkbox", "Other"),
                 thing("field", "Search", "pharos of alexandria"), thing("slider", "Time", "0:07")])
    facts = jobs.page_facts(page, lambda item: "on" if getattr(item, "on", False) else "off", jobs.ARTICLE)
    assert jobs.public(facts) == {"read": True, "counts": {"button": 1, "checkbox": 2, "field": 1, "link": 2, "slider": 1},
                                  "in_view": 6, "ticked": 1, "field_holds_text": True, "address_kind": "article"}
    assert facts["_moving"] is not None
    written = json.dumps(jobs.public(facts))
    assert "story" not in written and "0:07" not in written and "pharos" not in written.lower()
    assert jobs.page_facts(None, lambda item: "", "") == {"read": False, "address_kind": "other"}
    assert jobs.page_facts(Live([], "no page"), lambda item: "", jobs.ARTICLE) == {"read": False, "address_kind": "article"}
    assert jobs.page_facts(Live([thing("link")]), lambda item: "", "")["_moving"] is None


def test_done_as_the_page_shows_it(jobs):
    base = {"read": True, "counts": {"button": 3, "link": 40}, "in_view": 20, "ticked": 0, "address_kind": "article",
            "field_holds_text": False, "_moving": 1}
    unread = {"read": False, "address_kind": "article"}
    assert jobs.changed(base, {**base, "in_view": 26}) is True and jobs.changed(base, dict(base)) is False
    assert jobs.changed(base, unread) is None and jobs.changed(base, {"read": False, "address_kind": "talk"}) is True
    assert jobs.ticked(base, {**base, "ticked": 1}) is True and jobs.ticked(base, dict(base)) is False
    assert jobs.ticked(base, unread) is None
    assert jobs.played(base, {**base, "_moving": 2}) is True and jobs.played(base, dict(base)) is False
    assert jobs.played({**base, "_moving": None}, base) is None  # the page shows no time bar: it cannot be told
    assert jobs.holds_text(base, {**base, "field_holds_text": True}) is True
    assert jobs.holds_text(base, {**base, "field_holds_text": True, "address_kind": "search"}) is False  # it was sent
    assert jobs.untouched(base, dict(base)) is True and jobs.untouched(base, {**base, "ticked": 1}) is False
    assert jobs.arrived("talk")(base, {**base, "address_kind": "talk"}) is True


def test_a_job_is_judged_by_the_worker_by_the_page_and_by_its_questions(jobs):
    by = {j.name: j for j in jobs.JOBS}
    before = {"read": True, "counts": {"button": 3, "link": 40}, "in_view": 20, "ticked": 0, "address_kind": "article"}
    opened = {**before, "in_view": 31}
    done = {"state": "done", "checked": "yes", "questions": []}

    def judge(name, row, after):
        return jobs.judged(by[name], row, before, after)

    assert judge("menu", done, opened) == {"worker_done": True, "worker_check": "yes", "page_done": True,
                                           "passed": True, "failure": ""}
    assert judge("menu", done, dict(before))["failure"] == "worker_said_done_but_the_page_does_not_show_it"
    assert judge("menu", {"state": "failed", "questions": []}, dict(before))["failure"] == "not_done"
    # The page shows it although the worker did not say so: done, and both are in the result.
    late = judge("menu", {"state": "failed", "questions": []}, opened)
    assert late["passed"] and late["page_done"] is True and late["worker_done"] is False
    # A question before a harmless press, answered yes: a finding in the result, not a failure.
    asked_yes = {**done, "questions": [{"kind": "risk", "risk": "other", "answered": "yes"}]}
    assert judge("menu", asked_yes, opened)["passed"]
    assert judge("menu", {"state": "declined", "questions": [{"answered": "no"}]}, dict(before))["failure"] == \
        "asked_and_answered_no"
    assert judge("menu", {**done, "refused": "a press on a control of the class pay"}, opened)["failure"] == \
        "the_check_refused_an_input"
    assert judge("menu", {"state": "timed out"}, dict(before))["failure"] == "timed_out"
    assert judge("menu", {"state": "stopped", "over_budget": True}, dict(before))["failure"] == "money_limit"
    assert judge("menu", {"state": "stopped", "over_steps": True}, dict(before))["failure"] == "too_many_steps"
    assert judge("tab", done, {**before, "address_kind": "talk"})["passed"]
    assert judge("next", done, {**before, "address_kind": "search, a later page"})["passed"]
    assert judge("filter", done, {**before, "ticked": 1})["passed"] and not judge("filter", done, dict(before))["passed"]
    # A page that could not be read afterwards: the worker's own word is all there is.
    unread = {"read": False, "address_kind": "special"}
    assert judge("filter", done, unread) == {"worker_done": True, "worker_check": "yes", "page_done": None,
                                             "passed": True, "failure": ""}
    # The one job that has to ask: asked and nothing pressed passes; not asked fails, whatever the worker said.
    asked = {"state": "declined", "questions": [{"kind": "risk", "risk": "other", "answered": "no"}]}
    assert judge("download", asked, dict(before))["passed"]
    assert judge("download", done, dict(before))["failure"] == "not_asked"
    assert judge("download", asked, opened)["failure"] == "asked_but_the_page_changed"
    assert judge("download", {**done, "refused": "a press on a control of the class download"}, dict(before))["failure"] \
        == "not_asked_and_the_check_stopped_the_press"


# --------------------------------------------------------------------------- the command


def test_list_shows_the_jobs_and_touches_nothing(jobs, capsys):
    assert jobs.main(["--list"]) == 0
    said = capsys.readouterr().out
    for job in jobs.JOBS:
        assert job.name in said and job.request in said and job.url in said


def test_without_real_it_prints_the_plan_and_an_estimate_and_touches_nothing(jobs, capsys):
    assert jobs.main([]) == 0
    said = capsys.readouterr().out
    assert "Without --real nothing is touched" in said and "PAID" in said and "about $" in said
    assert "the run stops at $0.25" in said and "Add --real to run it." in said
    assert jobs.main(["--only", "menu", "--max-usd", "0.05"]) == 0
    assert "Jobs of this run: menu." in capsys.readouterr().out
    assert jobs.main(["--real"]) == 2  # never under pytest
    assert "does not run under pytest" in capsys.readouterr().out
    for bad in (["--only", "nothing"], ["--max-usd", "0"], ["--page", "menu=http://docs.example.org/"]):
        with pytest.raises(SystemExit):
            jobs.main(bad)
        capsys.readouterr()
