"""Voxling never stays stuck: every start and end of a conversation is time-limited, a pause by the user's touch
never outlives its conversation, one start runs at a time, and an unexpected error ends the conversation cleanly.

The 21 Dec 2026 hang: the user's mouse paused Voxling during a burst in Teams, the conversation ended, and the
next two starts logged "live instruction" and then nothing for five minutes while the orb kept showing "Paused".
The brain loop was answering (its watchdog stayed quiet), so a start was waiting on something with no time limit:
the Gemini setup message (~40 KB, over the socket's 32 KiB write limit) was sent with ``await ws.send(...)``
outside the connect deadline, and a send the network does not take waits in websockets' ``drain()`` forever.
"Paused" stayed on the orb because nothing cleared it when the conversation ended, and a task's "paused" wins
over every conversation state on the orb, so "Connecting" and any error were hidden behind it.

All fakes: no window, no sound, no microphone, no real input, no network.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import threading
import time

import pytest

from voxling import controller as controller_mod
from voxling.brain import stall
from voxling.brain.live import session as session_mod
from voxling.brain.live.fake import FakeLiveBackend, FakeMic, FakeSpeaker
from voxling.brain.live.gemini import GeminiLiveBackend
from voxling.brain.live.openai_realtime import OpenAIRealtimeBackend
from voxling.core.types import ProviderError
from voxling.ui.overlay_model import resolve_state
from voxling.win import handback
from tests.test_live_session import make, run, until
from tests.test_live_stall import _quick_parts, stubborn
from tests.test_mouse_handback import click, keeper

GEMINI_KEY = "AIzaFAKE-never-stuck-key-DO-NOT-LEAK"
OPENAI_KEY = "sk-proj-FAKE-never-stuck-key-DO-NOT-LEAK"


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    monkeypatch.setattr(controller_mod, "LIVE_ERROR_SHOWN_S", 0.1)


# --------------------------------------------------------------------------- fakes


class StalledSocket:
    """A WebSocket that opened, but whose sends never go out: the network takes no more (21 Dec). ``first`` is
    what the service says first (OpenAI greets with ``session.created``; Gemini says nothing until the setup)."""

    def __init__(self, first: dict | None = None) -> None:
        self.first = first
        self.sends = 0
        self.closed = False

    async def send(self, text: str) -> None:
        self.sends += 1
        await asyncio.Event().wait()  # like websockets' drain() while the transport is paused

    async def recv(self) -> str:
        if self.first is not None:
            first, self.first = self.first, None
            return json.dumps(first)
        await asyncio.Event().wait()
        return ""

    async def close(self) -> None:
        self.closed = True


class HangingConnect(FakeLiveBackend):
    """A backend whose connect never returns (it can be cancelled), like a connect with a wait nobody bounded."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = asyncio.Event()

    async def connect(self, system, tools):
        self.entered.set()
        await asyncio.Event().wait()


class StubbornConnect(FakeLiveBackend):
    """Connecting never returns and shrugs off cancellation, until ``free`` is set."""

    def __init__(self, free: asyncio.Event) -> None:
        super().__init__()
        self.free = free
        self.entered = asyncio.Event()

    async def connect(self, system, tools):
        self.entered.set()
        await stubborn(self.free)
        await super().connect(system, tools)


class SlowConnect(FakeLiveBackend):
    def __init__(self) -> None:
        super().__init__()
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def connect(self, system, tools):
        self.entered.set()
        await self.release.wait()
        await super().connect(system, tools)


def make_ctl():
    """A controller on the test's loop that records the orb: conversation states with labels, task states, notices."""
    from tests.test_audit_fixes import make_controller

    c, rec = make_controller()
    rec.live_labels = []
    rec.companion = []
    c.bridge.liveState.connect(lambda state, label: rec.live_labels.append((state, label)))
    c.bridge.companionState.connect(lambda state, label: rec.companion.append((state, label)))
    return c, rec


def orb(rec) -> str:
    """What the orb shows now, folded the way the overlay folds it (``overlay_model.resolve_state``)."""
    live = rec.live[-1] if rec.live else "off"
    task = rec.companion[-1][0] if rec.companion else "idle"
    return resolve_state(live, task)


def pause_by_touch(c, env) -> None:
    """Voxling holds the mouse in a burst and the user moves it: the keeper pauses and the orb says "Paused"."""
    c.events.say = lambda text: None  # type: ignore[method-assign]
    env.k.begin_step()
    env.k.post(click(1, 1))
    c._user_input("mouse_move")
    assert env.k.paused


# --------------------------------------------------------------------------- 1. the connect itself is bounded


def test_a_gemini_setup_send_that_never_finishes_fails_the_connect_in_time(monkeypatch, caplog):
    """The 21 Dec hang, at its source: before the fix this connect waited forever."""
    monkeypatch.setattr(GeminiLiveBackend, "CONNECT_TIMEOUT", 0.3)
    sock = StalledSocket()

    async def connect(url, **kw):
        return sock

    async def main():
        be = GeminiLiveBackend(api_key=GEMINI_KEY, connect=connect)
        t0 = time.monotonic()
        with pytest.raises(ProviderError) as err:
            await asyncio.wait_for(be.connect("instruction", []), 5)
        assert time.monotonic() - t0 < 2.0
        assert err.value.retryable and sock.sends == 1 and sock.closed

    with caplog.at_level(logging.INFO, logger="voxling"):
        run(main())
    assert "gemini live setup timed out" in caplog.text
    assert GEMINI_KEY not in caplog.text


def test_an_openai_session_update_that_never_goes_out_fails_the_connect_in_time(monkeypatch, caplog):
    monkeypatch.setattr(OpenAIRealtimeBackend, "CONNECT_TIMEOUT", 0.3)
    sock = StalledSocket(first={"type": "session.created", "session": {}})

    async def connect(url, **kw):
        return sock

    async def main():
        be = OpenAIRealtimeBackend(api_key=OPENAI_KEY, connect=connect)
        t0 = time.monotonic()
        with pytest.raises(ProviderError):
            await asyncio.wait_for(be.connect("instruction", []), 5)
        assert time.monotonic() - t0 < 2.0
        assert sock.sends == 1 and sock.closed

    with caplog.at_level(logging.INFO, logger="voxling"):
        run(main())
    assert OPENAI_KEY not in caplog.text


def test_a_backend_connect_that_never_returns_fails_the_start_and_logs_where_it_waited(monkeypatch, caplog):
    monkeypatch.setattr(session_mod, "CONNECT_LIMIT_S", 0.3)

    async def main():
        h = make()
        h.deps.backend = h.backend = HangingConnect()
        t0 = time.monotonic()
        with pytest.raises(ProviderError) as err:
            await asyncio.wait_for(h.session.start(), 5)
        assert time.monotonic() - t0 < 2.0
        assert err.value.retryable and getattr(err.value, "kind", "") == "timeout"
        assert not h.session.running and h.ev.state_names[-1] == "off"
        assert h.backend.closed  # a connection left half-open is let go
        assert not h.mic.running

    with caplog.at_level(logging.INFO, logger="voxling"):
        run(main())
    assert "live connect did not finish within 0.3 s; it was waiting at:" in caplog.text
    assert "test_never_stuck.py" in caplog.text and "in connect" in caplog.text  # where it was stuck


def test_within_logs_where_a_step_waited_without_user_content(caplog):
    async def stuck_step():
        await asyncio.Event().wait()

    async def main():
        with pytest.raises(TimeoutError):
            await stall.within(stuck_step(), 0.2, what="the test step", logger=logging.getLogger("voxling.test"))

    with caplog.at_level(logging.WARNING, logger="voxling"):
        run(main())
    assert "the test step did not finish within 0.2 s; it was waiting at:" in caplog.text
    assert "in stuck_step" in caplog.text


# --------------------------------------------------------------------------- 2. the whole story of 21 Dec, end to end


def test_the_21_december_hang_the_orb_says_couldnt_connect_and_the_next_press_starts(monkeypatch, caplog):
    """A pause by the user's mouse, the conversation ends, the next start's setup never goes out: the orb shows
    "Couldn't connect" (not "Paused"), comes back to rest, and the next press starts a conversation at once."""
    monkeypatch.setattr(GeminiLiveBackend, "CONNECT_TIMEOUT", 0.4)

    async def main():
        c, rec = make_ctl()
        env = keeper()
        c.input = env.k
        made = _quick_parts(c)
        await c._toggle_live()  # the conversation in Teams
        assert c.live_running()
        pause_by_touch(c, env)
        assert orb(rec) == "paused"
        await c._toggle_live()  # it ends (18:44:20)
        assert not c.live_running()
        assert not env.k.paused and orb(rec) == "idle"  # "Paused" ended with it

        sock = StalledSocket()

        async def connect(url, **kw):
            return sock

        gemini = GeminiLiveBackend(api_key=GEMINI_KEY, connect=connect)
        c._live_parts = lambda: (gemini, FakeMic(), FakeSpeaker(), None, None)
        t0 = time.monotonic()
        await asyncio.wait_for(c._toggle_live(), 5)  # 18:44:42: the setup never goes out
        assert time.monotonic() - t0 < 3.0
        assert ("connecting", "") in rec.live_labels
        assert rec.live_labels[-1] == ("error", controller_mod.CONNECT_LABEL)
        assert orb(rec) == "error"  # what went wrong shows: nothing hides it
        assert any(level == "error" for level, _, _ in rec.notices)
        assert c.live is None and sock.closed
        await until(lambda: rec.live[-1] == "off", 2.0)  # and the orb comes back to rest
        assert orb(rec) == "idle"

        _quick_parts(c)
        t0 = time.monotonic()
        await asyncio.wait_for(c._toggle_live(), 3)  # the next press starts a conversation at once
        assert c.live_running() and time.monotonic() - t0 < 2.0
        assert orb(rec) == "listening"
        await c._stop_live()
        assert len(made) == 1

    with caplog.at_level(logging.INFO, logger="voxling"):
        run(main())
    assert "gemini live setup timed out" in caplog.text
    assert "the conversation could not start: timeout (retryable)" in caplog.text


# --------------------------------------------------------------------------- 3. watchdogs on every start


def test_a_start_stuck_past_every_inner_limit_is_dropped_and_the_next_press_starts(monkeypatch, caplog):
    monkeypatch.setattr(controller_mod, "LIVE_START_S", 0.4)
    monkeypatch.setattr(session_mod, "CONNECT_LIMIT_S", 30.0)  # the inner limit would not catch it in time

    async def main():
        c, rec = make_ctl()
        free = asyncio.Event()
        stuck = StubbornConnect(free)
        c._live_parts = lambda: (stuck, FakeMic(), FakeSpeaker(), None, None)
        try:
            t0 = time.monotonic()
            await asyncio.wait_for(c._toggle_live(), 3)
            assert time.monotonic() - t0 < 2.5
            assert rec.live_labels[-1] == ("error", controller_mod.CONNECT_LABEL)
            assert any("could not connect in time" in m for _, m, _ in rec.notices)
            assert c.live is None
            await until(lambda: rec.live[-1] == "off", 2.0)
            made = _quick_parts(c)
            await asyncio.wait_for(c._toggle_live(), 3)
            assert c.live_running() and len(made) == 1
            fresh = c.live
        finally:
            free.set()
        # The dropped start finished late: it is ended at once and never takes the orb from the new one.
        await until(lambda: stuck.closed, 3.0)
        assert c.live is fresh and c.live_running() and rec.live[-1] != "off"
        await c._stop_live()

    with caplog.at_level(logging.INFO, logger="voxling"):
        run(main())
    assert "the conversation did not finish starting within 0 s" in caplog.text
    assert "the stuck task waits at:" in caplog.text


def test_a_start_that_hangs_inside_the_session_is_bounded_too(monkeypatch):
    """A connect that never returns (and can be cancelled), with the session's own limit: the orb says so."""
    monkeypatch.setattr(session_mod, "CONNECT_LIMIT_S", 0.3)

    async def main():
        c, rec = make_ctl()
        hanging = HangingConnect()
        c._live_parts = lambda: (hanging, FakeMic(), FakeSpeaker(), None, None)
        await asyncio.wait_for(c._toggle_live(), 3)
        assert rec.live_labels[-1] == ("error", controller_mod.CONNECT_LABEL) and c.live is None
        assert hanging.closed
        await until(lambda: rec.live[-1] == "off", 2.0)
        _quick_parts(c)
        await asyncio.wait_for(c._toggle_live(), 3)
        assert c.live_running()
        await c._stop_live()

    run(main())


# --------------------------------------------------------------------------- 4. "Paused" always matches the real pause


def test_paused_ends_with_the_conversation_that_was_paused():
    async def main():
        c, rec = make_ctl()
        env = keeper()
        c.input = env.k
        _quick_parts(c)
        await c._toggle_live()
        pause_by_touch(c, env)
        assert orb(rec) == "paused"
        await c._toggle_live()  # the user ends it
        assert not env.k.paused and orb(rec) == "idle"

    run(main())


def test_paused_ends_when_the_conversation_ends_by_itself():
    async def main():
        c, rec = make_ctl()
        env = keeper()
        c.input = env.k
        _quick_parts(c)
        await c._toggle_live()
        pause_by_touch(c, env)
        await c.live.stop("silence")  # the conversation ends on its own (silence, the time limit, the service)
        await until(lambda: c.live is None, 2.0)
        assert not env.k.paused and orb(rec) != "paused"

    run(main())


def test_a_new_conversation_never_starts_under_an_old_pause():
    async def main():
        c, rec = make_ctl()
        env = keeper()
        c.input = env.k
        pause_by_touch(c, env)  # paused, with no conversation on (a pause left from before)
        assert orb(rec) == "paused"
        _quick_parts(c)
        await c._toggle_live()
        assert c.live_running() and not env.k.paused
        assert orb(rec) == "listening"
        await c._stop_live()

    run(main())


def test_continue_said_in_the_conversation_clears_paused_on_the_orb():
    async def main():
        c, rec = make_ctl()
        env = keeper()
        c.input = env.k
        _quick_parts(c)
        await c._toggle_live()
        pause_by_touch(c, env)
        c.events.live_state("listening")  # still paused: the orb keeps saying so
        await asyncio.sleep(0.01)
        assert orb(rec) == "paused"
        env.k.resume()  # the session heard "continue" (LiveSession._answer_pause)
        c.events.live_state("acting")
        await asyncio.sleep(0.01)
        assert orb(rec) == "acting"
        await c._stop_live()

    run(main())


def test_a_step_waiting_for_continue_ends_when_its_conversation_ends():
    async def main():
        c, rec = make_ctl()
        env = keeper()
        c.input = env.k
        _quick_parts(c)
        await c._toggle_live()
        pause_by_touch(c, env)
        waiting = asyncio.ensure_future(env.k.wait_ready())
        await asyncio.sleep(0.05)
        assert not waiting.done()
        await c._toggle_live()
        assert await asyncio.wait_for(waiting, 1) == "abandoned"

    run(main())


# --------------------------------------------------------------------------- 5. one start at a time


def test_presses_while_starting_never_leave_two_half_started_conversations():
    async def main():
        c, rec = make_ctl()
        backends: list[SlowConnect] = []

        def parts():
            b = SlowConnect()
            backends.append(b)
            return b, FakeMic(), FakeSpeaker(), None, None

        c._live_parts = parts
        first = asyncio.ensure_future(c._toggle_live())
        await asyncio.wait_for(until(lambda: backends and backends[0].entered.is_set()), 2)
        # Four more presses, all while the first is still connecting, without waiting between them.
        presses = [asyncio.ensure_future(c._toggle_live()) for _ in range(4)]
        await asyncio.wait_for(asyncio.gather(first, *presses), 5)
        for b in backends:
            b.release.set()
        await asyncio.sleep(0.05)
        running = [b for b in backends if not b.closed and b.connected]
        assert len(running) <= 1  # never two conversations at once
        assert c.live is None or c.live_running()
        assert c._live_start is None and not c._live_lock.locked()  # nothing is left half-started
        # Whatever the presses left, the next press gives a working conversation (or ends the one that is on).
        made = _quick_parts(c)
        if not c.live_running():
            await asyncio.wait_for(c._toggle_live(), 3)
        assert c.live_running()
        assert sum(1 for b in backends if b.connected and not b.closed) + len(made) == 1
        await c._stop_live()
        assert all(b.closed or not b.connected for b in backends) and rec.live[-1] == "off"

    run(main())


def test_a_second_press_while_connecting_cancels_cleanly_and_the_third_starts():
    async def main():
        c, rec = make_ctl()
        slow = SlowConnect()
        c._live_parts = lambda: (slow, FakeMic(), FakeSpeaker(), None, None)
        first = asyncio.ensure_future(c._toggle_live())
        await asyncio.wait_for(slow.entered.wait(), 2)
        await asyncio.wait_for(c._toggle_live(), 2)  # cancels the start
        await asyncio.wait_for(first, 2)
        assert c.live is None and rec.live[-1] == "off" and slow.closed
        made = _quick_parts(c)
        await asyncio.wait_for(c._toggle_live(), 2)
        assert c.live_running() and len(made) == 1
        await c._stop_live()

    run(main())


# --------------------------------------------------------------------------- 6. unexpected errors


def test_an_error_inside_a_tool_is_answered_and_the_conversation_goes_on(caplog):
    async def main():
        h = make()
        await h.session.start()

        async def broken_look(args):
            raise RuntimeError("a bug")

        h.session.tools.look = broken_look
        h.backend.push(FakeLiveBackend.tool_call("t1", "look"))
        await until(lambda: h.backend.result("t1") is not None)
        assert h.backend.result("t1")["ok"] is False
        assert h.session.running
        await h.session.stop("user")
        assert h.ev.state_names[-1] == "off"
        h2 = make()  # and a new conversation starts
        await h2.session.start()
        assert h2.session.running
        await h2.session.stop("user")

    with caplog.at_level(logging.INFO, logger="voxling"):
        run(main())
    assert any(r.exc_info and "live tool failed" in r.getMessage() for r in caplog.records)


def test_a_conversation_task_that_fails_ends_the_conversation_and_says_so(caplog):
    async def main():
        h = make()

        async def broken_pump():
            await asyncio.sleep(0.01)
            raise RuntimeError("a bug in the audio pump")

        h.session._audio_pump = broken_pump  # type: ignore[method-assign]
        await h.session.start()
        await until(lambda: not h.session.running and h.ev.state_names[-1] == "off", 2.0)
        assert any("Something went wrong inside Voxling" in n[1] for n in h.ev.notices)
        h2 = make()
        await h2.session.start()
        assert h2.session.running
        await h2.session.stop("user")

    with caplog.at_level(logging.INFO, logger="voxling"):
        run(main())
    failed = [r for r in caplog.records if "a live conversation task failed" in r.getMessage()]
    assert failed and failed[0].exc_info is not None  # with its traceback
    assert "live stopped: reason=failed" in caplog.text


def test_an_error_while_starting_resets_the_orb_and_the_next_press_works(caplog):
    async def main():
        c, rec = make_ctl()
        real_start = c._start_live

        async def broken_start():
            c.bridge.liveState.emit("connecting", "")
            raise RuntimeError("a bug while starting")

        c._start_live = broken_start  # type: ignore[method-assign]
        await asyncio.wait_for(c._toggle_live(), 2)
        assert rec.live[-1] == "error" and c.live is None
        assert any("Something went wrong inside Voxling" in m for _, m, _ in rec.notices)
        await until(lambda: rec.live[-1] == "off", 2.0)
        assert not c._live_lock.locked()
        c._start_live = real_start  # type: ignore[method-assign]
        _quick_parts(c)
        await asyncio.wait_for(c._toggle_live(), 2)
        assert c.live_running()
        await c._stop_live()

    with caplog.at_level(logging.INFO, logger="voxling"):
        run(main())
    assert any(r.exc_info and "starting or ending the conversation failed" in r.getMessage() for r in caplog.records)


def test_errors_nobody_caught_on_the_brain_loop_are_logged_with_their_traceback(caplog):
    async def main():
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(controller_mod._loop_exception)

        async def orphan():
            raise RuntimeError("nobody awaited this")

        loop.call_soon(lambda: 1 / 0)  # a callback that fails
        task = loop.create_task(orphan())
        await asyncio.sleep(0.02)
        del task
        import gc

        gc.collect()
        await asyncio.sleep(0.02)

    with caplog.at_level(logging.INFO, logger="voxling"):
        run(main())
    logged = [r for r in caplog.records if "unhandled on the brain loop" in r.getMessage()]
    assert logged and all(r.exc_info is not None for r in logged)


def test_errors_in_qt_slots_and_threads_are_logged_and_the_app_goes_on(monkeypatch, caplog):
    from voxling import app

    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    app._install_excepthooks()
    with caplog.at_level(logging.INFO, logger="voxling"):
        try:
            raise ValueError("a bug in a slot")
        except ValueError:
            sys.excepthook(*sys.exc_info())  # what PySide does with an error in a slot

        def broken():
            raise RuntimeError("a bug on a thread")

        t = threading.Thread(target=broken, name="voxling-test-thread")
        t.start()
        t.join(2)
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("unhandled error (the app goes on)" in r.getMessage() and r.exc_info for r in errors)
    assert any("voxling-test-thread" in r.getMessage() and r.exc_info for r in errors)


def test_the_connect_label_is_marked_for_translation():
    from voxling.core.text import N_

    assert controller_mod.CONNECT_LABEL == N_("Couldn't connect — tap to try again")
    assert handback.PAUSED_MOUSE  # the pause line the orb pairs with "Paused" still exists
