"""Opening several pages or new tabs in one call, checked in the tab strip, and the cases of 20 Dec 23:17-23:19.

"Open 5 tabs" was stopped after 2 presses and "continue" sent 5 more (7 tabs); "open these 5 websites" called a tool
named "web" five times (no such tool), then typed an address after the one already in the address bar. All fakes:
no browser is started and no real window is read (``tests/test_browser_tabs_real.py`` does that, opt-in).
"""
from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from voxling.brain.live.fake import FakeLiveBackend
from voxling.core.types import ActionResult, Element, ElementTable, InputEvent, WindowInfo
from voxling.skills import browsers, web
from voxling.skills.base import REGISTRY, SkillContext
from voxling.win.input import is_address_bar, select_all_first
from tests.test_live_session import call_tool, make, run, until

CHROME = browsers.Browser("chrome", "Google Chrome", r"C:\Program Files\Google\Chrome\Application\chrome.exe")
SITES = ["https://example.com", "https://example.org/a", "example.net", "https://www.example.edu/x",
         "https://docs.example.io"]


class FakeStrip:
    """A browser's tab strip: launching adds a tab per address (or only the first ``land`` of them)."""

    def __init__(self, tabs: list[str] | None = None, land: int | None = None):
        self.tabs = list(tabs or [])
        self.land = land
        self.launches: list[list[str]] = []

    def launch(self, browser, links):
        self.launches.append(list(links))
        shown = links if self.land is None else links[:self.land]
        for link in shown:
            host = web._host(link) if link.startswith("http") else "New Tab"
            self.tabs.append(f"{host} - Page")
        return True, "Opened"

    def read(self, key):
        return list(self.tabs) if key == "chrome" else None


@pytest.fixture
def strip(monkeypatch) -> FakeStrip:
    s = FakeStrip(["Inbox - Mail", "News"])
    monkeypatch.setattr(browsers, "INSTALLED", lambda: [CHROME])
    monkeypatch.setattr(browsers, "DEFAULT", lambda: "chrome")
    monkeypatch.setattr(browsers, "LAUNCH", lambda b, url: s.launch(b, [url]))
    monkeypatch.setattr(web, "LAUNCH_TABS", s.launch)
    monkeypatch.setattr(web, "TABS", s.read)
    clock = [0.0]

    def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(web, "SLEEP", sleep)
    monkeypatch.setattr(web, "CLOCK", lambda: clock[0])
    return s


def ctx(memory: dict | None = None) -> SkillContext:
    return SkillContext(settings=SimpleNamespace(), opened_tabs={} if memory is None else memory)


def open_(args: dict, context: SkillContext):
    return asyncio.run(REGISTRY["web.open"].run(args, context))


# --------------------------------------------------------------------------- one call, one browser start


def test_five_pages_are_one_browser_command_and_are_checked_in_the_tab_strip(strip):
    result = open_({"urls": SITES}, ctx())
    assert result.ok and result.verified is True, result
    assert len(strip.launches) == 1 and len(strip.launches[0]) == 5  # one start, five tabs
    assert strip.launches[0][2] == "https://example.net"
    assert web.tab_arguments(CHROME, strip.launches[0]) == [CHROME.exe, *strip.launches[0]]
    assert result.data["new_tabs"] == 5 and result.data["tabs_now"] == 7
    assert "Checked" in result.summary and "Google Chrome" in result.summary
    assert result.for_model()["verified"] is True


def test_n_new_empty_tabs(strip):
    result = open_({"count": 3}, ctx())
    assert result.ok and result.verified is True
    assert strip.launches == [["chrome://newtab/"]] * 3  # one start each: Chrome opens a repeated one only once
    assert result.data["new_empty_tabs"] == 3 and "3 new empty tabs" in result.summary
    assert web.new_tab_page(browsers.Browser("msedge", "Microsoft Edge", "x")) == "edge://newtab/"
    assert web.new_tab_page(browsers.Browser("firefox", "Firefox", "x")) == "about:newtab"


def test_pages_and_a_larger_count_add_only_the_extra_empty_tabs(strip):
    result = open_({"urls": SITES[:2], "count": 4}, ctx())
    assert result.verified is True and strip.launches == [
        ["https://example.com", "https://example.org/a"], ["chrome://newtab/"], ["chrome://newtab/"]]


def test_too_few_tabs_showing_is_not_verified(strip):
    strip.land = 3
    result = open_({"urls": SITES}, ctx())
    assert result.verified is False and "only 3 of 5" in result.summary and "Do not say" in result.summary
    assert result.data["not_seen"] == ["https://www.example.edu/x", "https://docs.example.io"]


def test_memory_use_in_a_tab_name_is_not_part_of_it():
    assert web.tab_names(["Inbox - Memory usage - 78.1 MB", "News - High memory usage - 1.2 GB", "A - B"]) == [
        "Inbox", "News", "A - B"]


def test_an_unreadable_tab_strip_says_so_and_claims_nothing(strip, monkeypatch):
    monkeypatch.setattr(web, "TABS", lambda key: None)
    result = open_({"urls": SITES[:2]}, ctx())
    assert result.ok and result.verified is None and "could not read" in result.summary


def test_every_address_is_checked_before_anything_opens(strip):
    result = open_({"urls": ["https://example.com", "javascript:alert(1)"]}, ctx())
    assert not result.ok and not strip.launches
    assert REGISTRY["web.open"].risk({"urls": ["example.com", "http://192.168.1.1"]}, ctx()).level == "confirm"
    assert REGISTRY["web.open"].risk({"urls": ["example.com", "file:///c:/x"]}, ctx()).level == "deny"
    assert REGISTRY["web.open"].risk({"count": 30}, ctx()).level == "deny"
    assert not open_({}, ctx()).ok


def test_a_single_page_still_opens_as_before(strip):
    result = open_({"url": "example.com"}, ctx())
    assert result.ok and result.verified is True and strip.launches == [["https://example.com"]]
    assert result.summary.startswith("Opened example.com in Google Chrome") and result.data["url"] == "https://example.com"


# --------------------------------------------------------------------------- "continue"


def test_continue_opens_only_the_tabs_still_missing(strip):
    memory: dict = {}
    strip.land = 2  # the earlier run got only two of the five on screen
    first = open_({"urls": SITES}, ctx(memory))
    assert first.verified is False
    strip.land = None
    again = open_({"urls": SITES}, ctx(memory))  # the user: "continue"
    assert again.verified is True and "Continued: 2 of 5" in again.summary
    assert strip.launches[1] == ["https://example.net", "https://www.example.edu/x", "https://docs.example.io"]
    assert len(strip.tabs) == 2 + 5  # five new tabs in all, not seven


def test_continue_after_a_finished_run_opens_nothing_again(strip):
    memory: dict = {}
    assert open_({"count": 5}, ctx(memory)).verified is True
    again = open_({"count": 5}, ctx(memory))
    assert again.ok and again.data["already_opened"] and "Not opened again" in again.summary
    assert len(strip.launches) == 5 and len(strip.tabs) == 7
    third = open_({"count": 5, "again": True}, ctx(memory))  # the user asked for five more
    assert third.verified is True and len(strip.tabs) == 12


def test_continue_of_empty_tabs_opens_the_remainder(strip):
    memory: dict = {}
    strip.land = 0
    open_({"count": 5}, ctx(memory))
    strip.tabs += ["New Tab", "New Tab - Memory usage - 40.2 MB"]  # two of the five showed
    strip.land = None
    again = open_({"count": 5}, ctx(memory))
    assert strip.launches[5:] == [["chrome://newtab/"]] * 3 and again.verified is True


def test_the_runner_keeps_what_this_conversation_opened(strip):
    from voxling.skills.runner import SkillRunner

    runner = SkillRunner(SimpleNamespace(skills_enabled=True), registry={"web.open": REGISTRY["web.open"]})
    out = asyncio.run(runner.call("web.open", {"count": 2}, mode="background"))
    assert out["ok"] and out["verified"] is True and len(runner.opened_tabs) == 1
    out = asyncio.run(runner.call("web.open", {"count": 2}, mode="background"))
    assert out["data"]["already_opened"] and len(strip.launches) == 2


# --------------------------------------------------------------------------- the "web" tool


def _tools(names):
    from voxling.brain.live.tools import LiveTools

    t = LiveTools.__new__(LiveTools)
    t.skills = SimpleNamespace(names=lambda: list(names), registry={n: REGISTRY[n] for n in names})
    return t


def test_a_family_called_as_a_tool_runs_the_skill_it_means():
    t = _tools(["web.open", "web.search", "web.video_summary", "web.email", "files.open"])
    assert t._family_call("web", {"url": "example.com"}) == ("web.open", {"url": "example.com"}, "")
    assert t._family_call("default_api:web", {"urls": ["a.com", "b.com"]})[0] == "web.open"
    assert t._family_call("web", {"args": {"query": "cats"}}) == ("web.search", {"query": "cats"}, "")
    assert t._family_call("web", {"action": "open", "url": "x.com"}) == ("web.open", {"url": "x.com"}, "")
    skill, _args, error = t._family_call("web", {"foo": 1})
    assert skill == "" and "web.open" in error and "skill" in error
    assert t._family_call("weather", {"url": "x"}) is None
    assert t._family_call("web.open", {"url": "x"}) is None  # a whole skill name is the other path


def test_the_live_web_tool_runs_web_open(strip):
    async def main():
        h = make(skills={"web.open": REGISTRY["web.open"]})
        await h.session.start()
        out = await call_tool(h, "web", call_id="w1", url="example.com")
        assert out["ok"] is True and out.get("skill") == "web.open", out
        out = await call_tool(h, "web", call_id="w2", query="cats")
        assert "error" in out and "web.open" in out["error"]
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- a stopped act


def test_a_stopped_act_says_exactly_which_lines_ran():
    async def main():
        h = make(mode="drive")
        gate, posted = threading.Event(), []

        def post(events):
            if any(e.kind == "key_down" and e.key == "t" for e in events):
                posted.append(1)
                if len(posted) == 3:
                    gate.wait(3.0)  # the third press: the user stops it here
            h.inp.events.extend(events)

        h.inp.post = post
        await h.session.start()
        h.backend.push(FakeLiveBackend.tool_call("a", "act", lines=["press ctrl+t"] * 5))
        await until(lambda: len(posted) >= 3)
        h.session.stop_actions()
        await until(lambda: h.backend.result("a") is not None)
        gate.set()
        out = h.backend.result("a")
        assert out["ok"] is False and out["lines_ran"] == 2 and out["lines_total"] == 5, out
        assert "2 of 5 lines ran" in out["ran"] and "Lines 3-5 did not run" in out["ran"]
        assert "Line 3 was running" in out["ran"] and out["not_run"] == ["press ctrl+t"] * 3
        await h.session.stop()

    run(main())


def test_an_act_that_fails_part_way_reports_the_lines_that_ran():
    async def main():
        h = make()
        await h.session.start()
        out = await call_tool(h, "act", call_id="a", lines=['click @"Search"', 'click @"Nothing like it"',
                                                             'click @"Send"'])
        assert out["ok"] is False and out["lines_ran"] == 1 and out["not_run"][0] == 'click @"Nothing like it"'
        one = await call_tool(h, "act", call_id="b", lines=['click @"Nothing like it"'])
        assert "lines_ran" not in one  # one line: its own result says it all
        await h.session.stop()

    run(main())


def test_a_stopped_workflow_says_where_to_go_on():
    from voxling.brain import workflows as WF
    from voxling.brain.live import workflow_tool

    notes = []
    t = SimpleNamespace(h=SimpleNamespace(deps=SimpleNamespace(brain=None, events=None), halted=False,
                                          note=notes.append),
                        settings=None, skills=SimpleNamespace(drafts=None), job_last="", _ended=lambda s: None)
    wf = WF.Workflow("w1", "Morning", WF.steps_from_text(["open mail", "open news", "open calendar"]))

    class Run:
        def __init__(self, *a, **k):
            pass

        async def run(self):
            return WF.WorkflowOutcome(WF.END_INTERRUPTED, steps=[
                WF.StepReport("open mail", "ok"), WF.StepReport("open news", "running"),
                WF.StepReport("open calendar")])

    tool = workflow_tool.LiveWorkflows.__new__(workflow_tool.LiveWorkflows)
    tool.t = t
    orig = WF.WorkflowRun
    WF.WorkflowRun = Run
    try:
        asyncio.run(tool._job(wf, "background", {}, 1))
    finally:
        WF.WorkflowRun = orig
    assert "1 of 3 steps" in notes[-1] and "from_step 2" in notes[-1]


# --------------------------------------------------------------------------- typing into an address bar


ADDRESS = Element(n=1, role="field", name="Address and search bar", value="https://example.com/path",
                  focused=True, rect=(100, 10, 600, 30), screen_rect=(100, 10, 600, 30),
                  actions=frozenset({"set_value", "focus"}))


def test_address_bars_are_known_by_name_and_only_in_browsers():
    assert is_address_bar("field", "Address and search bar", "chrome")
    assert is_address_bar("combobox", "Search with Google or enter address", "firefox.exe")
    assert is_address_bar("field", "شريط العناوين والبحث", "msedge")
    assert not is_address_bar("field", "Address and search bar", "winword")
    assert not is_address_bar("field", "Subject", "chrome")
    events = [InputEvent("mouse_down", 1, 1), InputEvent("mouse_up", 1, 1), InputEvent("sleep", ms=60),
              InputEvent("text", text="example.org")]
    out = select_all_first(events)
    assert [e.kind for e in out] == ["mouse_down", "mouse_up", "sleep", "key_down", "key_down", "key_up", "key_up",
                                     "text"]
    assert [e.key for e in out[3:7]] == ["ctrl", "a", "a", "ctrl"]
    assert select_all_first([InputEvent("key_down", key="enter")]) == [InputEvent("key_down", key="enter")]


def _browser_window(h):
    h.shell.window = WindowInfo(hwnd=100, pid=1, app="chrome", title="Example - Google Chrome", rect=(0, 0, 800, 600))
    h.els.snapshot = lambda frame, hwnd=None, *, limit=160: ElementTable(elements=[ADDRESS], window=None,
                                                                          frame_seq=frame.seq)
    h.els.focused = ADDRESS


def test_typing_into_the_address_bar_replaces_the_address_in_the_background():
    async def main():
        h = make()
        _browser_window(h)
        await h.session.start()
        out = await call_tool(h, "act", call_id="a", lines=['type "https://example.org"'])
        assert out["ok"] is True, out
        assert h.els.acts == [(1, "set_value", "https://example.org")]  # never ".../pathhttps://example.org"
        await h.session.stop()

    run(main())


def test_typing_into_the_address_bar_with_the_keyboard_selects_all_first():
    async def main():
        h = make(mode="drive")
        _browser_window(h)
        await h.session.start()
        out = await call_tool(h, "act", call_id="a", lines=['type "https://example.org"'])
        assert out["ok"] is True, out
        kinds = [(e.kind, e.key) for e in h.inp.events if e.kind in ("key_down", "key_up", "text")]
        assert kinds[:5] == [("key_down", "ctrl"), ("key_down", "a"), ("key_up", "a"), ("key_up", "ctrl"),
                             ("text", "")], kinds
        await h.session.stop()

    run(main())


def test_typing_into_another_field_still_adds_to_it():
    async def main():
        h = make()
        field = Element(n=2, role="field", name="Name", value="Ada ", focused=True, rect=(50, 100, 140, 30),
                        screen_rect=(50, 100, 140, 30), actions=frozenset({"set_value", "focus"}))
        h.els.snapshot = lambda frame, hwnd=None, *, limit=160: ElementTable(elements=[field], window=None,
                                                                              frame_seq=frame.seq)
        h.els.focused = field
        await h.session.start()
        await call_tool(h, "act", call_id="a", lines=['type "Lovelace"'])
        assert h.els.acts == [(2, "set_value", "Ada Lovelace")]
        await h.session.stop()

    run(main())


def test_prompts_send_pages_and_tabs_to_web_open():
    from voxling.brain import prompt
    from voxling.brain.live import prompt as live_prompt

    # The live rule stays in the instruction itself (brain.live.topics.CORE).
    for text in (prompt.DOCUMENT_WORKFLOW, live_prompt.system_instruction("background", skills="x")):
        assert "web.open" in text and "urls" in text and "count" in text
        assert "never type" in text.lower() or "never by typing" in text.lower()


def test_web_open_shows_all_its_arguments_and_nothing_else_was_shortened():
    from voxling.skills.base import load_all
    from voxling.skills.runner import CATALOGUE_BUDGET, catalogue

    registry = load_all()
    text = catalogue(registry)
    assert len(text.encode()) <= CATALOGUE_BUDGET
    line, = [l for l in text.splitlines() if l.startswith("web.open(")]
    assert line.startswith("web.open(url?, urls?, count?, browser?, remember?, again?)")
    without = catalogue({k: v for k, v in registry.items() if k != "web.open"},
                        budget=CATALOGUE_BUDGET - len(line.encode()) - 1)
    assert [l for l in text.splitlines() if l != line] == without.splitlines()
