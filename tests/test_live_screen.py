"""The live conversation's screen summary, element-table reuse, side-by-side observe and signal-driven
settle. All fakes: nothing is posted, no window is opened, no real model is called."""
from __future__ import annotations

import asyncio
import time

from voxling.brain.live.fake import FakeLiveBackend
from voxling.brain.live.prompt import system_instruction
from voxling.brain.live.resolve import Observation
from voxling.brain.live.tools import (
    SUMMARY_LIMIT,
    control_keys,
    screen_summary,
    similar,
    summary_controls,
)
from voxling.core.types import Element, ElementTable, Frame, WindowInfo
from voxling.win.events import Changes
from tests.test_brain_loop import FakeElements, _elements
from tests.test_live_session import call_tool, make, run, until

FRAME = Frame(jpeg=b"j", width=1280, height=720, region=(0, 0, 1280, 720))
EXCEL = WindowInfo(hwnd=200, pid=2, app="excel", title="Book1 - Excel", rect=(0, 0, 1280, 720))


def el(n, role, name="", value=None, rect=(10, 10, 50, 20), **kw):
    return Element(n=n, role=role, name=name, value=value, rect=rect, screen_rect=rect, **kw)


class ContextBackend(FakeLiveBackend):
    """A fake backend that can take quiet context, like Gemini Live."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.contexts: list[str] = []

    async def send_context(self, text: str) -> None:
        self.contexts.append(text)


class CountingElements(FakeElements):
    def __init__(self, elements=None):
        super().__init__()
        self.elements = elements
        self.frames: list[Frame] = []

    def snapshot(self, frame, hwnd=None, *, limit=160):
        self.frames.append(frame)
        els = list(self.elements) if self.elements is not None else _elements()
        return ElementTable(elements=els, window=None, frame_seq=frame.seq)


def made(**kw):
    """The harness with a context-taking backend and a counting element table."""
    els = kw.pop("elements", None) or CountingElements()
    h = make(elements=els, **kw)
    backend = ContextBackend()
    h.deps.backend = h.session.d.backend = backend
    h.backend = backend
    h.session.tools.summaries = True
    return h


# --------------------------------------------------------------------------- the summary text


def test_summary_lists_focused_then_fields_buttons_tabs_and_never_a_password():
    table = ElementTable(elements=[
        el(1, "tab", "Home"),
        el(2, "button", "Bold"),
        el(3, "text", "Some label"),
        el(4, "field", "Formula Bar", value="=SUM(A1:A3)"),
        el(5, "field", "Password", value="hunter2", secure=True),
        el(6, "row", "A1", focused=True),
        el(7, "button", "", ),  # nothing to call it by
        el(8, "button", "Greyed", enabled=False),
        el(9, "button", "Gone", rect=(0, 0, 0, 0)),
        el(10, "link", "Help"),
    ])
    lines, more = summary_controls(table, FRAME)
    assert lines[0] == 'e6 row "A1" (focused)'
    assert lines[1:4] == ['e4 field "Formula Bar" = "=SUM(A1:A3)"', 'e5 field "Password" (password)', 'e2 button "Bold"']
    assert lines[4:] == ['e1 tab "Home"', 'e10 link "Help"'] and more == 0
    text = screen_summary(Observation(frame=FRAME, table=table, window=EXCEL))
    assert text.startswith('[Voxling] In front: excel, window "Book1 - Excel". Move, resize or recolor a chart here '
                           'with the skill office.excel_chart_update')
    assert 'never drag it. Controls: e6 row "A1" (focused); ' in text
    assert "hunter2" not in text and "Some label" not in text and "Greyed" not in text and "Gone" not in text
    assert "act" in text


def test_summary_is_capped_and_says_how_many_more():
    table = ElementTable(elements=[el(i, "button", f"B{i}") for i in range(1, 41)])
    lines, more = summary_controls(table, FRAME)
    assert len(lines) == SUMMARY_LIMIT and more == 40 - SUMMARY_LIMIT
    assert "15 more not listed" in screen_summary(Observation(frame=FRAME, table=table, window=EXCEL))


def test_summary_of_an_elevated_or_unreadable_window():
    admin = WindowInfo(hwnd=5, app="regedit", title="Registry Editor", elevated=True)
    assert "administrator" in screen_summary(Observation(frame=FRAME, table=None, window=admin))
    assert "none readable" in screen_summary(Observation(frame=FRAME, table=ElementTable(), window=EXCEL))


def test_control_sets_are_compared_for_a_new_screen():
    a = control_keys(ElementTable(elements=[el(i, "button", f"B{i}") for i in range(10)]))
    b = control_keys(ElementTable(elements=[el(i, "button", f"B{i}") for i in range(2, 12)]))
    c = control_keys(ElementTable(elements=[el(i, "link", f"L{i}") for i in range(10)]))
    assert similar(a, b) and not similar(a, c) and similar(frozenset(), frozenset())


def test_the_live_instruction_avoids_fragmented_narration_and_teaches_the_summary():
    text = system_instruction("background", talk="lot")  # "Talk while working: A lot"
    assert "acknowledge the user's goal aloud" in text and "Never restart the sentence" in text
    assert "Narrate each meaningful step aloud" in text and "Respect requests to work quietly" in text
    assert "[Voxling] In front:" in text and "without calling look first" in text
    text = system_instruction("background")  # the default, "A little" (tests/test_live_talk.py)
    assert "plan in one short sentence" in text and "Never restart a sentence" in text
    assert "Narrate each meaningful step aloud" not in text and "Respect requests to work quietly" in text


# --------------------------------------------------------------------------- the summary in a conversation


def test_start_sends_the_summary_as_quiet_context_and_its_refs_work_without_look():
    async def main():
        h = made()
        await h.session.start()
        assert len(h.backend.contexts) == 1 and h.backend.texts == []
        summary = h.backend.contexts[0]
        assert summary.startswith('[Voxling] In front: fixture, window "Fixture". Controls: e2 field "Name"')
        snaps = len(h.els.frames)
        out = await call_tool(h, "act", lines=['type @e2 "Sam"', "click @e1"])
        assert out["ok"] is True, out
        assert h.els.acts == [(2, "set_value", "Sam"), (1, "invoke", "")]
        assert len(h.els.frames) == snaps + 1  # the first line used the summary's table; the second read afresh
        assert "controls" not in out  # same window: nothing new to tell
        await h.session.stop()

    run(main())


def test_a_backend_without_context_gets_no_summary_and_no_extra_reads():
    async def main():
        els = CountingElements()
        h = make(elements=els, mode="drive")
        await h.session.start()
        assert els.frames == [] and h.backend.texts == []
        out = await call_tool(h, "act", lines=["press enter"])
        assert out["ok"] is True and "controls" not in out and els.frames == []
        await h.session.stop()

    run(main())


def test_act_lists_the_controls_of_a_window_that_came_to_the_front():
    async def main():
        h = made(mode="drive")
        await h.session.start()
        original = h.shell.open

        def opening(target, *, activate=True):
            h.shell.window = EXCEL  # the opened app is in front now
            h.shell.front = EXCEL.hwnd
            return original(target, activate=activate)

        h.shell.open = opening
        h.els.elements = [el(1, "combobox", "Name Box", value="A1"),
                          el(2, "tab", "Home", actions=frozenset({"select"}))]
        out = await call_tool(h, "act", lines=['open "excel"'])
        assert out["ok"] is True, out
        assert out["screen"] == 'In front: excel, window "Book1 - Excel".'
        assert out["controls"].startswith('Controls: e1 combobox "Name Box" = "A1"; e2 tab "Home".')
        h.els.acts.clear()
        h.session.tools.settings.mode = "background"
        out = await call_tool(h, "act", call_id="t2", lines=["click @e2"])  # a ref from the result
        assert out["ok"] is True and [n for n, _, _ in h.els.acts] == [2], (out, h.els.acts)
        await h.session.stop()

    run(main())


def test_a_new_window_is_summarised_when_the_model_is_quiet():
    async def main():
        h = made()
        await h.session.start()
        assert len(h.backend.contexts) == 1
        tools = h.session.tools
        h.shell.window = EXCEL
        h.els.elements = [el(1, "combobox", "Name Box"), el(2, "tab", "Home")]
        h.session._awaiting = True  # the user just finished a request: the model may be answering
        await tools.watch_screen(False)
        assert len(h.backend.contexts) == 1 and tools._queued is not None  # held back
        h.session._awaiting = False
        await tools.watch_screen(False)
        await until(lambda: len(h.backend.contexts) == 2)
        assert h.backend.contexts[1].startswith('[Voxling] In front: excel, window "Book1 - Excel". Move, resize or '
                                                'recolor a chart here with the skill office.excel_chart_update')
        assert 'never drag it. Controls: e1 combobox' in h.backend.contexts[1]
        await tools.watch_screen(False)
        assert len(h.backend.contexts) == 2  # nothing new
        await h.session.stop()

    run(main())


def test_screen_summary_binds_its_refs_after_the_context_reaches_the_writer():
    async def main():
        h = made()
        await h.session.start()
        try:
            tools = h.session.tools
            old_hwnd = tools._told_hwnd
            h.shell.window = EXCEL
            started, delivered = asyncio.Event(), asyncio.Event()

            async def write_context(text):
                started.set()
                await delivered.wait()
                return True

            h.backend.write_context = write_context
            watch = asyncio.create_task(tools.watch_screen(False))
            await asyncio.wait_for(started.wait(), 1.0)
            assert tools._told_hwnd == old_hwnd
            delivered.set()
            await watch
            assert tools._told_hwnd == EXCEL.hwnd
        finally:
            await h.session.stop()

    run(main())


def test_a_summary_is_not_sent_while_a_tool_runs():
    async def main():
        h = made()
        await h.session.start()
        tools = h.session.tools
        h.shell.window = EXCEL
        async with tools.lock:
            await tools.watch_screen(False)
        assert len(h.backend.contexts) == 1 and tools._queued is None
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- reusing the element table


def test_the_table_is_reused_while_the_screen_is_still_and_read_again_after_acting_or_a_change():
    async def main():
        els = CountingElements()
        h = make(elements=els)
        await h.session.start()
        await call_tool(h, "look", call_id="l")
        assert len(els.frames) == 1
        out = await call_tool(h, "act", call_id="a", lines=['click @"Search"'])
        assert out["ok"] is True and len(els.frames) == 1  # the look's table, unchanged screen
        out = await call_tool(h, "act", call_id="b", lines=['click @"Search"', 'click @"Search"'])
        assert out["ok"] is True and len(els.frames) == 3  # the last call acted, and so did the first line
        await call_tool(h, "look", call_id="l2")
        n = len(els.frames)
        h.cap.level = 99  # the screen changed
        await call_tool(h, "look", call_id="l3")
        assert len(els.frames) == n + 1
        h.shell.window = EXCEL  # another window, same picture
        await call_tool(h, "look", call_id="l4")
        assert len(els.frames) == n + 2
        await h.session.stop()

    run(main())


def test_a_dry_run_keeps_the_table():
    async def main():
        els = CountingElements()
        h = make(elements=els, mode="dry-run")
        await h.session.start()
        await call_tool(h, "look", call_id="l")
        out = await call_tool(h, "act", call_id="a", lines=['click @"Search"', 'click @"Send"'])
        assert out["ok"] is True and len(els.frames) == 1  # nothing really acted
        await h.session.stop()

    run(main())


def test_the_table_is_read_for_the_frame_being_taken():
    async def main():
        els = CountingElements()
        h = make(elements=els)
        await h.session.start()
        obs = await h.session.tools.observe()
        like = els.frames[0]
        assert (like.width, like.height, like.region) == (obs.frame.width, obs.frame.height, obs.frame.region)
        assert obs.table.frame_seq == obs.frame.seq
        h.session.tools.forget_table()
        original = h.cap.grab

        def other_size(display=None, *, max_edge=1280, quality=70):
            f = original(display, max_edge=max_edge, quality=quality)
            return Frame(jpeg=f.jpeg, width=640, height=360, region=f.region, display_id=f.display_id, seq=f.seq,
                         thumb=f.thumb)

        h.cap.grab = other_size
        obs = await h.session.tools.observe()
        assert els.frames[-1] is obs.frame  # the guess was wrong: read again for the real frame
        await h.session.stop()

    run(main())


def test_a_tool_waits_for_the_tickers_read_instead_of_reading_twice():
    async def main():
        els = CountingElements()
        h = made(elements=els)
        await h.session.start()
        tools = h.session.tools
        tools.forget_table()
        gate = asyncio.Event()
        original = els.snapshot
        loop = asyncio.get_running_loop()

        def slow(frame, hwnd=None, *, limit=160):
            fut = asyncio.run_coroutine_threadsafe(gate.wait(), loop)
            fut.result(2.0)
            return original(frame, hwnd, limit=limit)

        els.snapshot = slow
        n = len(els.frames)
        background = asyncio.ensure_future(tools._background_observe())
        await asyncio.sleep(0.02)
        tool = asyncio.ensure_future(tools.observe())
        await asyncio.sleep(0.02)
        gate.set()
        await background
        obs = await tool
        assert len(els.frames) == n + 1 and obs.table is not None
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- settling on Windows' signals


class FakeWatcher:
    """Stands in for ChangeWatcher: ``fire`` is an event from the watched app."""

    def __init__(self):
        self.count = 0
        self.last = 0.0
        self.pid = 0
        self.fires_on_act = 0

    def watch(self, pid):
        self.pid = pid

    @property
    def watching(self):
        return self.pid

    def mark(self):
        return (self.count, 0)

    def since(self, mark):
        return Changes(count=self.count - mark[0], last=self.last)

    def fire(self):
        self.count += 1
        self.last = time.monotonic()


def _signals_harness(**kw):
    els = kw.pop("elements", None) or FakeElements()
    h = make(elements=els, settle_timeout_ms=1500, **kw)
    h.session.sleep = asyncio.sleep  # real time: the quiet period is measured
    watcher = FakeWatcher()
    h.deps.changes = watcher
    original = els.act

    def act(element, action, text=""):
        watcher.fire()  # the app announces the change while it handles the action
        return original(element, action, text)

    els.act = act
    grabs = []
    real = h.cap.grab

    def counting(display=None, *, max_edge=1280, quality=70):
        if max_edge == 320:
            grabs.append(time.monotonic())
            h.cap.level = (h.cap.level + 50) % 250  # a screen that never holds still
        return real(display, max_edge=max_edge, quality=quality)

    h.cap.grab = counting
    return h, watcher, grabs


def test_settle_ends_soon_after_the_apps_change_signals_go_quiet():
    async def main():
        h, watcher, grabs = _signals_harness()
        await h.session.start()
        t0 = time.monotonic()
        out = await call_tool(h, "act", lines=['click @"Search"'])
        took = time.monotonic() - t0
        assert out["ok"] is True and watcher.pid == 1
        assert took < 0.8, took  # an animated screen alone would hold it to the 1.5 s timeout
        await h.session.stop()

    run(main())


def test_without_signals_the_frame_rule_decides():
    async def main():
        h, watcher, grabs = _signals_harness()
        h.els.act = FakeElements.act.__get__(h.els)  # this app announces nothing
        await h.session.start()
        t0 = time.monotonic()
        out = await call_tool(h, "act", lines=['click @"Search"'])
        assert out["ok"] is True and watcher.count == 0
        assert time.monotonic() - t0 >= 1.2  # the screen never held still: the timeout ended it
        await h.session.stop()

    run(main())


def test_signals_are_switched_off_with_false_and_not_started_for_fake_elements():
    h = make()
    assert h.session.tools.change_watcher() is None  # fakes never hook Windows
    h = make()
    h.deps.changes = False
    assert h.session.tools.change_watcher() is None


def test_a_table_read_while_something_acted_is_not_kept():
    async def main():
        els = CountingElements()
        h = made(elements=els)
        await h.session.start()
        tools = h.session.tools
        tools.forget_table()
        gate = asyncio.Event()
        reading = asyncio.Event()  # the table read has begun (no sleep: under load 20 ms may not be enough)
        original = els.snapshot
        loop = asyncio.get_running_loop()

        def slow(frame, hwnd=None, *, limit=160):
            loop.call_soon_threadsafe(reading.set)
            asyncio.run_coroutine_threadsafe(gate.wait(), loop).result(2.0)
            return original(frame, hwnd, limit=limit)

        els.snapshot = slow
        h.shell.window = EXCEL
        watch = asyncio.ensure_future(tools.watch_screen(False))
        await asyncio.wait_for(reading.wait(), 5.0)
        tools.forget_table()  # a line acted meanwhile
        gate.set()
        await watch
        assert tools._cache is None and tools._queued is None and len(h.backend.contexts) == 1
        await h.session.stop()

    run(main())
