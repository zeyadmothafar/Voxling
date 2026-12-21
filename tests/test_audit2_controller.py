"""The second outside audit's findings about the controller, reproduced with fakes: no window, no sound,
no microphone, no real input, no network. The controller runs on the test's own event loop."""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from types import SimpleNamespace

import pytest

from voxling.brain.loop import Brain, BrainDeps, Outcome
from voxling.core.config import Settings
from voxling.core.redact import forget_secrets
from voxling.core.safety import SafetyGate
from tests.test_brain_loop import FakeCapture, FakeElements, FakeInput, FakeMonitor, FakeShell, ScriptProvider


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    forget_secrets()
    yield
    forget_secrets()


def run(coro):
    return asyncio.run(coro)


class _Secrets(dict):
    def get(self, name):  # type: ignore[override]
        return dict.get(self, name)

    def set(self, name, value):
        self[name] = value

    def delete(self, name):
        self.pop(name, None)


class RecBrain:
    """Stands in for ``Brain``: each run waits until the test (or a stop) ends it."""

    def __init__(self, *, linger=0.0):
        self.runs: list[SimpleNamespace] = []
        self.d = SimpleNamespace(gate=SafetyGate())
        self.stops = 0
        self.linger = linger  # how long a cancelled run takes to wind down
        self.took_over = False

    async def run(self, request, mode, *, lines=None, earlier=None, provider_spec=None):
        me = SimpleNamespace(request=request, mode=mode, task=asyncio.current_task())
        self.runs.append(me)
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            await asyncio.shield(asyncio.sleep(self.linger))
            return Outcome("stopped", "Stopped.")
        return Outcome("done", "ok")

    def stop(self):
        self.stops += 1

    def user_took_over(self, kind=""):
        return self.took_over


def make_controller(**settings):
    from voxling.controller import Controller
    from voxling.ui.bridge import Bridge

    s = Settings()
    s.history_enabled = False
    s.disclosure_accepted = True
    s.provider = "gemini:gemini-4-hydrogen"
    s.tts_enabled = False
    for k, v in settings.items():
        setattr(s, k, v)
    bridge = Bridge()
    c = Controller(s, _Secrets(), bridge)
    c.loop.close()  # the controller's own thread is never started here
    c.loop = asyncio.get_running_loop()
    c._voice_lock = asyncio.Lock()
    c._live_lock = asyncio.Lock()
    c.capture, c.shell = FakeCapture(), FakeShell()
    c.brain = RecBrain()
    rec = SimpleNamespace(states=[], tasks=[], confirms=[])
    bridge.companionState.connect(lambda state, label: rec.states.append((state, label)))
    bridge.taskChanged.connect(lambda view: rec.tasks.append(view))
    bridge.confirmRequested.connect(lambda req: rec.confirms.append(req))
    return c, rec


# --------------------------------------------------------------------------- C6.1 answering a question never cancels the task


def _real_brain(c, turns):
    """A real task loop whose questions go through the controller's pill."""
    s = c.settings
    s.settle_timeout_ms = 300
    s.verify_done = False
    inp = FakeInput()
    planner = ScriptProvider(turns)
    brain = Brain(BrainDeps(settings=s, capture=FakeCapture(), elements=FakeElements(), shell=FakeShell(),
                            input_backend=inp, monitor=FakeMonitor(), gate=SafetyGate(confirmations=True),
                            events=c.events, make_provider=lambda spec: planner, fast_spec=lambda spec: spec,
                            skills={}))
    c.brain = brain
    return brain, inp


def test_answering_a_question_pill_after_real_input_never_counts_as_taking_over():
    async def main():
        c, rec = make_controller(drive_allowed=True, mode="drive")
        # Step 1 clicks for real (arming "your input wins"); step 2 presses Send, which asks first.
        brain, inp = _real_brain(c, [["click 100 100", "click #3"], ['done "Sent"']])

        def answer(req):
            c._user_input("mouse_move")  # the user moves to the pill...
            c._user_input("mouse_button")  # ...and clicks Allow
            c.on_confirm_answered(req["id"], True)
            # the release of that click, and moving away, arrive after the pill closed
            c.loop.call_soon(c._user_input, "mouse_button")
            c.loop.call_later(0.05, c._user_input, "mouse_move")

        c.bridge.confirmRequested.connect(answer)
        await c._start_task("send it", "drive", None)
        await asyncio.wait_for(c._task, 5)
        assert rec.confirms, "the risky step did not ask"
        assert ("paused", "You took over") not in rec.states
        assert rec.tasks[-1]["state"] == "done"
        # The approved click ran: "Send" can be pressed through UI Automation, so it no longer takes the pointer.
        assert sum(1 for e in inp.events if e.kind == "mouse_down") == 1
        assert brain.d.elements.acts == [(3, "invoke", "")]

    run(main())


def test_real_input_still_takes_over_once_the_question_is_long_closed():
    async def main():
        c, rec = make_controller()
        await c._start_task("work", "drive", None)
        await asyncio.sleep(0)
        c.brain.took_over = True
        c._confirms["c-9"] = c.loop.create_future()  # a question is open
        c._user_input("mouse_move")
        assert not c._task.done() and ("paused", "You took over") not in rec.states
        c._confirms.clear()
        c._pill_closed_t = time.monotonic()  # it was just answered
        c._user_input("mouse_move")
        assert ("paused", "You took over") not in rec.states
        c._pill_closed_t = time.monotonic() - 5  # long ago
        c._user_input("mouse_move")
        assert ("paused", "You took over") in rec.states
        await asyncio.wait_for(c._task, 2)

    run(main())


def test_input_reaches_the_brain_with_its_kind_for_practice_runs():
    async def main():
        c, rec = make_controller()
        kinds = []
        c.brain.user_took_over = lambda kind="": kinds.append(kind) or False
        await c._start_task("practice", "dry-run", None)
        await asyncio.sleep(0)
        c._user_input("key")
        assert kinds == ["key"]
        c._emergency_stop(False)

    run(main())


# --------------------------------------------------------------------------- C6.2 Esc twice cannot be outlived


def test_esc_twice_while_the_last_task_winds_down_starts_nothing_new():
    async def main():
        c, rec = make_controller()
        c.brain = RecBrain(linger=0.2)
        await c._start_task("first", "background", None)
        await asyncio.sleep(0)
        second = asyncio.ensure_future(c._start_task("second", "background", None))
        await asyncio.sleep(0.05)  # it is waiting for the first task to end
        c._emergency_stop(True)  # Esc twice
        await asyncio.wait_for(second, 2)
        await asyncio.sleep(0.02)
        assert [r.request for r in c.brain.runs] == ["first"], "a task started after Esc twice"
        assert not c.busy()

    run(main())


def test_esc_twice_while_a_typed_request_is_read_starts_nothing(monkeypatch):
    import voxling.brain.memory as memory

    def slow_local(text, settings):
        time.sleep(0.2)
        return None

    monkeypatch.setattr(memory, "local_command", slow_local)

    async def main():
        c, rec = make_controller()
        job = asyncio.ensure_future(c._handle_request("open notepad", c._stop_gen))
        await asyncio.sleep(0.05)
        c._emergency_stop(True)
        await asyncio.wait_for(job, 2)
        await asyncio.sleep(0.02)
        assert c.brain.runs == [] and c._task is None

    run(main())


def test_requests_close_together_never_leave_a_task_running_unseen():
    async def main():
        c, rec = make_controller()
        c.brain = RecBrain(linger=0.1)
        await c._start_task("first", "background", None)
        await asyncio.sleep(0)
        b = asyncio.ensure_future(c._start_task("second", "background", None))
        d = asyncio.ensure_future(c._start_task("third", "background", None))
        await asyncio.wait_for(asyncio.gather(b, d), 3)
        await asyncio.sleep(0.2)
        alive = [r.request for r in c.brain.runs if not r.task.done()]
        assert alive == ["third"], f"tasks still running besides the newest: {alive}"
        c._emergency_stop(False)  # Esc twice reaches the one that is left
        await asyncio.sleep(0.2)
        assert all(r.task.done() for r in c.brain.runs)

    run(main())


# --------------------------------------------------------------------------- the conversation toggle right after a pill


def test_a_click_right_after_a_pill_is_answered_does_not_toggle_the_conversation():
    async def main():
        c, rec = make_controller(interaction="live")
        toggles = []
        c._go = lambda coro: (toggles.append(coro.__name__), coro.close())
        c.on_confirm_answered("c-1", True)  # Allow, by click or keyboard
        c.on_live_toggle()  # the orb, clicked where the pill just was
        c.on_talk_pressed()  # the talk shortcut (and the tray action) go the same way
        assert toggles == []
        c._pill_closed_t -= 2.0  # a deliberate press a moment later
        c.on_live_toggle()
        assert toggles == ["_toggle_live"]

    run(main())


def test_a_pill_that_closes_by_itself_also_shields_the_orb_for_a_moment():
    async def main():
        c, rec = make_controller(confirm_timeout_s=5)
        toggles = []
        c._go = lambda coro: (toggles.append(coro.__name__), coro.close())
        ask = asyncio.ensure_future(c._confirm({"kind": "risk", "title": "Make a picture"}))
        await asyncio.sleep(0)
        c._emergency_stop(False)  # resolves the question as a no
        assert await asyncio.wait_for(ask, 1) is False
        c.on_live_toggle()
        assert toggles == []

    run(main())


# --------------------------------------------------------------------------- H10 modes and the mouse


def test_the_first_change_of_the_mouse_question_forgets_approvals(monkeypatch):
    import voxling.brain.executor as executor

    forgot = []
    monkeypatch.setattr(executor, "forget_session_approvals", lambda: forgot.append(1))

    async def main():
        c, rec = make_controller(drive_allowed=True, drive_fallback="session")
        c.settings.drive_fallback = "ask"  # the user changes it in Settings, the first save
        c.on_settings_saved()
        assert forgot, "approvals given under 'session' survived the change to 'ask'"

    run(main())


def test_a_task_never_uses_the_mouse_without_consent():
    async def main():
        c, rec = make_controller(drive_allowed=False)
        await c._start_task("click it", "drive", None)  # e.g. "--mode drive" on the command line
        await asyncio.sleep(0)
        assert c.brain.runs[-1].mode == "background"
        c._emergency_stop(False)

    run(main())


# --------------------------------------------------------------------------- H22 held keys


def test_esc_twice_lets_go_of_held_keys_even_when_the_brain_loop_is_stuck():
    from voxling.controller import Controller
    from voxling.ui.bridge import Bridge

    c = Controller(Settings(), _Secrets(), Bridge())  # its brain loop never runs: as good as stuck
    c.input = FakeInput()
    try:
        c._hook_escape()
        assert c.input.released == 1
    finally:
        c.loop.close()


def test_shutdown_lets_go_of_held_keys():
    from voxling.controller import Controller
    from voxling.ui.bridge import Bridge

    c = Controller(Settings(), _Secrets(), Bridge())
    c.input = FakeInput()
    c._thread.start()  # only the brain loop: no hooks, no windows
    c.shutdown()
    assert c.input.released >= 1


# --------------------------------------------------------------------------- H15 threads and lost errors


def test_a_failing_job_on_the_brain_loop_is_logged(caplog):
    from voxling.controller import Controller
    from voxling.ui.bridge import Bridge

    caplog.set_level(logging.ERROR, logger="voxling.controller")
    c = Controller(Settings(), _Secrets(), Bridge())
    c._thread.start()

    async def boom():
        raise ValueError("lost")

    try:
        c._go(boom())
        for _ in range(100):
            if any("brain loop failed" in r.getMessage() for r in caplog.records):
                break
            time.sleep(0.02)
        assert any("brain loop failed" in r.getMessage() for r in caplog.records)
    finally:
        c.loop.call_soon_threadsafe(c.loop.stop)
        c._thread.join(2)


def test_a_mode_change_from_the_conversation_is_saved_off_the_brain_loop(monkeypatch):
    import voxling.controller as controller_mod
    from voxling.controller import Controller
    from voxling.ui.bridge import Bridge

    saved = []
    monkeypatch.setattr(controller_mod, "save_settings", lambda s: saved.append(threading.current_thread().name))
    c = Controller(Settings(), _Secrets(), Bridge())
    c._thread.start()
    try:
        c.loop.call_soon_threadsafe(c.events.set_mode, "guide")  # the conversation asked for it
        for _ in range(100):
            if saved:
                break
            time.sleep(0.02)
        assert saved and saved[0] != "voxling-brain"
        assert c.settings.mode == "guide"
    finally:
        c.loop.call_soon_threadsafe(c.loop.stop)
        c._thread.join(2)


def test_a_mode_change_while_the_conversation_ends_does_not_crash():
    async def main():
        c, rec = make_controller()

        class Ending:
            @property
            def running(self):
                c.live = None  # the conversation ends on the brain loop at this moment
                return True

            def note(self, text):
                pass

        c.live = Ending()
        c.on_mode_selected("guide")  # used to read self.live again and fail on None
        assert c.settings.mode == "guide"

    run(main())


def test_new_voice_settings_are_applied_on_the_brain_loop():
    async def main():
        c, rec = make_controller()
        c._stt = object()
        c.on_settings_saved()
        await asyncio.sleep(0)
        assert c._stt is None

    run(main())


# --------------------------------------------------------------------------- H2 the memory of earlier typed requests


class MemoBrain(RecBrain):
    """Finishes each run at once and records what it was told about earlier requests."""

    async def run(self, request, mode, *, lines=None, earlier=None, provider_spec=None):
        self.runs.append(SimpleNamespace(request=request, mode=mode, earlier=list(earlier or []),
                                         task=asyncio.current_task()))
        return Outcome("done", f"did {request}")


async def _ask(c, text):
    await c._start_task(text, "background", None)
    await asyncio.wait_for(c._task, 2)
    return c.brain.runs[-1].earlier


@pytest.mark.parametrize("flag", ["memory_enabled", "history_enabled"])
def test_earlier_requests_are_not_kept_when_memory_or_history_is_off(flag):
    async def main():
        c, rec = make_controller(**{flag: False})
        c.brain = MemoBrain()
        await _ask(c, "first")
        assert await _ask(c, "second") == [] and c._memory == []

    run(main())


def test_earlier_requests_are_kept_with_both_on_and_dropped_when_either_goes_off():
    async def main():
        c, rec = make_controller(memory_enabled=True, history_enabled=True)
        c.brain = MemoBrain()
        await _ask(c, "first")
        assert await _ask(c, "second") == [("first", "did first")]
        c.settings.memory_enabled = False  # turned off in Settings > Privacy
        assert await _ask(c, "third") == [] and c._memory == []

    run(main())


def test_clear_history_also_clears_the_memory_of_earlier_requests():
    from voxling.brain import history

    async def main():
        c, rec = make_controller(memory_enabled=True, history_enabled=True)
        c.brain = MemoBrain()
        await _ask(c, "first")
        history.clear_runs()
        assert await _ask(c, "second") == [], "a cleared request was still sent to the model"
        assert await _ask(c, "third") == [("second", "did second")]

    run(main())
