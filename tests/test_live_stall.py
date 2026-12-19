"""Nothing stuck inside Windows may hang a conversation: tool time limits, a bounded end, the
conversation shortcut while an old conversation is stuck, and the brain loop watchdog.

All fakes: no window, no sound, no microphone, no real input, no network. A "stuck" call waits on
an event the test sets at the end, so no thread outlives the test."""
from __future__ import annotations

import asyncio
import logging
import threading
import time

import pytest

from voxling.brain import stall
from voxling.brain.live import session as session_mod
from voxling.brain.live import tools as tools_mod
from voxling.brain.live.base import LiveEvent
from voxling.brain.live.fake import FakeLiveBackend, FakeMic, FakeSpeaker
from voxling.brain.live.tools import STUCK, _ing
from voxling.core.types import ProviderError
from voxling.skills.base import FunctionSkill, SkillResult
from tests.test_brain_loop import FakeShell
from tests.test_live_session import call_tool, make, run, until


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))


async def stubborn(free: asyncio.Event, out=None):
    """Waits until ``free`` is set and shrugs off every cancellation meanwhile, like a call that
    is stuck somewhere cancelling cannot reach."""
    while not free.is_set():
        try:
            await free.wait()
        except asyncio.CancelledError:
            pass
    return out


class StuckShell(FakeShell):
    """``foreground`` never comes back while ``stuck`` is set (until the test opens ``gate``)."""

    def __init__(self):
        super().__init__()
        self.stuck = False
        self.gate = threading.Event()

    def foreground(self):
        if self.stuck:
            self.gate.wait(30)
        return self.window


# --------------------------------------------------------------------------- the "doing" caption


def test_the_caption_reads_right_click_with_a_space_like_the_hyphenated_form():
    assert _ing('Right click "Desktop"') == 'Right-clicking "Desktop"'
    assert _ing('Right-click "Desktop"') == 'Right-clicking "Desktop"'
    assert _ing('double click "Report.docx"') == 'Double-clicking "Report.docx"'
    assert _ing('MIDDLE CLICK "Tab"') == 'Middle-clicking "Tab"'
    assert _ing("Triple click") == "Triple-clicking"
    assert _ing('click "Send"') == 'Clicking "Send"'
    assert _ing("Right") == "Right"  # not a click: shown as it is
    assert _ing('Right side "x"') == 'Right side "x"'


# --------------------------------------------------------------------------- the helpers


def test_within_gives_up_on_an_awaitable_that_ignores_cancellation():
    async def main():
        assert await stall.within(asyncio.sleep(0, result=7), 1.0) == 7
        free = asyncio.Event()
        task = asyncio.ensure_future(stubborn(free))
        t0 = time.monotonic()
        with pytest.raises(TimeoutError):
            await stall.within(task, 0.1, grace_s=0.1)
        assert time.monotonic() - t0 < 1.0 and not task.done()
        free.set()
        await asyncio.wait_for(task, 1)

    run(main())


def test_run_blocking_leaves_a_call_that_never_returns_behind():
    async def main():
        gate = threading.Event()
        assert await stall.run_blocking(lambda: 5, limit_s=1.0) == 5
        t0 = time.monotonic()
        try:
            with pytest.raises(TimeoutError):
                await stall.run_blocking(gate.wait, 30, limit_s=0.1, name="test-stuck")
            assert time.monotonic() - t0 < 1.0
            with pytest.raises(ValueError):
                await stall.run_blocking(int, "x", limit_s=1.0)
        finally:
            gate.set()

    run(main())


# --------------------------------------------------------------------------- tool time limits


def test_a_tool_whose_windows_call_never_returns_fails_within_its_limit_and_the_next_call_works():
    async def main():
        h = make()
        shell = StuckShell()
        h.deps.shell = shell
        await h.session.start()
        tools = h.session.tools
        tools.limits["act"] = 0.3
        try:
            shell.stuck = True
            t0 = time.monotonic()
            out = await call_tool(h, "act", call_id="a1", lines=["wait 10"])
            took = time.monotonic() - t0
            assert out == {"ok": False, "error": STUCK}
            assert took < 2.0, took
            assert not tools.lock.locked()
            assert h.ev.states[-1][0] != "acting"  # the "doing" caption is gone
            shell.stuck = False
            out = await call_tool(h, "act", call_id="a2", lines=["wait 10"])
            assert out["ok"] is True
        finally:
            shell.gate.set()
            await h.session.stop()

    run(main())


def test_a_tool_stuck_where_cancelling_cannot_reach_gives_its_lock_back_and_logs_stacks_once(caplog):
    async def main():
        caplog.set_level(logging.INFO)
        h = make()
        await h.session.start()
        tools = h.session.tools
        tools.limits["look"] = 0.2
        free = asyncio.Event()
        stuck_jobs = []

        async def stuck_look(args):
            stuck_jobs.append(asyncio.current_task())
            return await stubborn(free, {"late": True})

        tools.look = stuck_look
        try:
            t0 = time.monotonic()
            assert await call_tool(h, "look", call_id="l1") == {"ok": False, "error": STUCK}
            assert await call_tool(h, "look", call_id="l2") == {"ok": False, "error": STUCK}
            assert time.monotonic() - t0 < 3.0
            assert stuck_jobs and not stuck_jobs[0].done()  # still stuck, but holding nothing
            del tools.look
            out = await call_tool(h, "look", call_id="l3")
            assert "screen" in out and "elements" in out
        finally:
            free.set()
            await h.session.stop()
        text = caplog.text
        assert text.count("live tool look is stuck") == 1  # the stacks: once per conversation
        assert "threads, stacks follow" in text and "in stubborn" in text
        assert "ran past its time limit" in text

    run(main())


def _hang_skill(free: asyncio.Event) -> FunctionSkill:
    async def hang(args, ctx):
        return await stubborn(free, SkillResult(True, "late"))

    skill = FunctionSkill("files.hang", "Never finishes. Used by tests only.", {"type": "object"}, hang)
    skill.timeout_s = 0.05  # the runner's own limit: its wait_for then waits for a cancellation that never ends
    return skill


def test_a_skill_that_never_finishes_fails_within_its_limit(monkeypatch):
    async def main():
        monkeypatch.setattr(tools_mod, "SKILL_MARGIN_S", 0.05)
        free = asyncio.Event()
        h = make(skills={"files.hang": _hang_skill(free)})
        await h.session.start()
        h.session.tools.limits["skill"] = 0.3
        try:
            t0 = time.monotonic()
            h.backend.push(LiveEvent("tool_call", call_id="s1", name="skill", args={"name": "files.hang", "args": "{}"}))
            await until(lambda: h.backend.result("s1") is not None)
            assert h.backend.result("s1") == {"ok": False, "error": STUCK}
            assert time.monotonic() - t0 < 2.0
            assert not h.session.tools.lock.locked()
        finally:
            free.set()
            await h.session.stop()

    run(main())


def test_an_act_call_gets_the_time_of_its_waits_and_of_the_skills_it_runs():
    h = make()
    tools = h.session.tools
    tools.limits["act"] = 25.0
    assert tools._limit("act", {"lines": ['click @"Send"']}) == 25.0
    assert tools._limit("act", {"lines": ["wait 2000", "wait 99999"]}) == 25.0 + 2 + 10
    assert tools._limit("look", {}) == tools_mod.TIME_LIMITS["look"]
    assert tools._limit("say", {"text": "x"}) is None


def test_an_act_that_ends_releases_the_orb_from_its_target():
    async def main():
        h = make()
        released = []
        h.ev.release = lambda: released.append(1)
        await h.session.start()
        out = await call_tool(h, "act", call_id="a1", lines=['click @"Search"'])
        assert out["ok"] is True and h.ev.targets  # it flew to the button
        assert released, "the orb stayed pinned to the button after the act"
        n = len(released)
        await h.session.stop()
        assert len(released) > n  # and once more when the conversation ends

    run(main())


# --------------------------------------------------------------------------- ending and starting never hang


class StuckBackend(FakeLiveBackend):
    def __init__(self, free: asyncio.Event):
        super().__init__()
        self.free = free

    async def close(self):
        await stubborn(self.free)
        await super().close()


class StuckMic(FakeMic):
    def __init__(self):
        super().__init__()
        self.gate = threading.Event()

    def stop(self):
        self.gate.wait(30)  # the device does not let go
        super().stop()


def test_stop_finishes_within_its_limits_with_a_stuck_tool_device_and_connection(monkeypatch):
    async def main():
        monkeypatch.setattr(session_mod, "STOP_STEP_S", 0.3)
        monkeypatch.setattr(session_mod, "AUDIO_CLOSE_S", 0.3)
        free = asyncio.Event()
        h = make()
        h.deps.backend = h.backend = StuckBackend(free)
        mic = StuckMic()
        h.deps.mic = h.mic = mic
        await h.session.start()
        tools = h.session.tools
        tools.limits["look"] = 60.0  # the tool itself would wait a minute

        async def stuck_look(args):
            return await stubborn(free, {})

        tools.look = stuck_look
        h.backend.push(FakeLiveBackend.tool_call("l1", "look"))
        await until(lambda: tools.lock.locked())
        try:
            t0 = time.monotonic()
            await h.session.stop("user")
            took = time.monotonic() - t0
            assert took < 3.0, took
            assert not h.session.running and h.ev.state_names[-1] == "off"
        finally:
            mic.gate.set()
            free.set()
            await asyncio.sleep(0.05)

    run(main())


class StuckSpeaker(FakeSpeaker):
    def __init__(self):
        super().__init__()
        self.gate = threading.Event()

    def start(self):
        self.gate.wait(30)  # the output device does not open
        super().start()


def test_a_device_that_does_not_open_fails_the_start_and_is_closed_when_it_opens_late(monkeypatch):
    async def main():
        monkeypatch.setattr(session_mod, "AUDIO_OPEN_S", 0.2)
        h = make()
        speaker = StuckSpeaker()
        h.deps.speaker = h.speaker = speaker
        t0 = time.monotonic()
        try:
            with pytest.raises(ProviderError):
                await h.session.start()
            assert time.monotonic() - t0 < 2.0
            assert h.backend.closed and not h.session.running and h.ev.state_names[-1] == "off"
        finally:
            speaker.gate.set()
        # It opened after all: nothing may stay open behind a conversation that never began.
        await until(lambda: speaker.stopped and h.mic.stops >= 1, 2.0)
        assert not h.mic.running

    run(main())


# --------------------------------------------------------------------------- the conversation shortcut


class StuckLive:
    """A conversation whose end never finishes (until ``free`` is set)."""

    def __init__(self, free: asyncio.Event):
        self.free = free
        self.running = True
        self.stops = 0

    async def stop(self, reason=""):
        self.stops += 1
        await stubborn(self.free)
        self.running = False

    def stop_actions(self):
        pass


def _quick_parts(c):
    """New conversations get a plain fake backend, microphone and speaker; ``made`` lists them."""
    made = []

    def parts():
        backend, mic = FakeLiveBackend(), FakeMic()
        made.append((backend, mic))
        return backend, mic, FakeSpeaker(), None, None

    c._live_parts = parts
    return made


def test_the_shortcut_works_while_the_last_conversation_is_stuck_ending(monkeypatch):
    from voxling import controller as controller_mod
    from tests.test_audit_fixes import make_controller

    async def main():
        monkeypatch.setattr(controller_mod, "LIVE_LOCK_WAIT_S", 0.3)
        monkeypatch.setattr(controller_mod, "LIVE_STOP_S", 30.0)
        c, rec = make_controller()
        made = _quick_parts(c)
        free = asyncio.Event()
        old = StuckLive(free)
        c.live = old
        ending = asyncio.ensure_future(c._toggle_live())  # the press that ends it: stuck
        await until(lambda: old.stops == 1)
        try:
            t0 = time.monotonic()
            await asyncio.wait_for(c._toggle_live(), 2)  # the next press: leaves it behind
            assert time.monotonic() - t0 < 2.0
            assert c.live is None and rec.live[-1] == "off"
            assert any("stopped responding" in m for _, m, _ in rec.notices)
            await asyncio.wait_for(c._toggle_live(), 2)  # and the one after starts a new one
            assert c.live_running() and len(made) == 1
        finally:
            free.set()
            await asyncio.wait_for(ending, 2)
        # The stuck end finished late: it must not turn the new conversation's orb off.
        assert c.live_running() and rec.live[-1] != "off"
        await c._stop_live()
        assert rec.live[-1] == "off"

    run(main())


class StuckConnect(FakeLiveBackend):
    """Connecting never finishes and shrugs off cancellation, until ``free`` is set."""

    def __init__(self, free: asyncio.Event):
        super().__init__()
        self.free = free
        self.entered = asyncio.Event()

    async def connect(self, system, tools):
        self.entered.set()
        await stubborn(self.free)
        await super().connect(system, tools)


def test_the_shortcut_works_while_the_last_conversation_is_stuck_starting(monkeypatch):
    from voxling import controller as controller_mod
    from tests.test_audit_fixes import make_controller

    async def main():
        monkeypatch.setattr(controller_mod, "LIVE_LOCK_WAIT_S", 0.3)
        c, rec = make_controller()
        free = asyncio.Event()
        stuck_backend, stuck_mic = StuckConnect(free), FakeMic()
        c._live_parts = lambda: (stuck_backend, stuck_mic, FakeSpeaker(), None, None)
        starting = asyncio.ensure_future(c._toggle_live())
        await asyncio.wait_for(stuck_backend.entered.wait(), 2)
        old = c.live
        try:
            await asyncio.wait_for(c._toggle_live(), 2)  # end it: the start does not unwind, so it is left behind
            assert c.live is None and rec.live[-1] == "off"
            made = _quick_parts(c)
            await asyncio.wait_for(c._toggle_live(), 2)  # a new one starts at once
            assert c.live_running() and c.live is not old and len(made) == 1
        finally:
            free.set()
            await asyncio.wait_for(starting, 3)
        # The old start finished late: it is ended at once, silently, and the new one stays on.
        await until(lambda: not old.running)
        assert stuck_backend.closed and c.live_running() and rec.live[-1] != "off"
        await c._stop_live()

    run(main())


# --------------------------------------------------------------------------- the watchdog


def test_the_watchdog_logs_where_a_blocked_loop_is_stuck_and_when_it_answers_again(caplog):
    caplog.set_level(logging.INFO)
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, name="test-loop", daemon=True)
    thread.start()
    dog = stall.LoopWatchdog(loop, every_s=0.05, stall_s=0.3, name="test")
    gate = threading.Event()

    def block_the_loop():
        gate.wait(10)  # a synchronous call on the loop that does not come back

    def wait_for(cond, timeout=5.0):
        deadline = time.monotonic() + timeout
        while not cond():
            assert time.monotonic() < deadline, "timed out waiting"
            time.sleep(0.02)

    dog.start()
    try:
        time.sleep(0.2)  # a few answered pings: no stall
        assert dog.stalls == 0
        loop.call_soon_threadsafe(block_the_loop)
        wait_for(lambda: dog.stalls == 1)
        time.sleep(0.4)
        assert dog.stalls == 1  # one report per stall
        gate.set()
        wait_for(lambda: "answers again" in caplog.text)
    finally:
        gate.set()
        dog.stop()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2)
        loop.close()
    text = caplog.text
    assert "the test loop has not answered for" in text
    assert "thread test-loop" in text and "in block_the_loop" in text and "test_live_stall.py" in text
    assert "the test loop answers again after" in text
