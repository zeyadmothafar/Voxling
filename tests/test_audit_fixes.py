"""Reproductions of the outside safety audit's findings, one or more per claim. All fakes:
no window, no sound, no microphone, no real input, no network."""
from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace

import pytest

from voxling.brain.live.fake import FakeLiveBackend, FakeMic, FakeSpeaker
from voxling.brain.loop import Outcome
from voxling.core.config import Settings, runs_dir
from voxling.core.redact import forget_secrets
from voxling.core.safety import SafetyGate
from voxling.core.types import Element, Frame
from tests.test_brain_loop import FakeCapture, FakeShell, make, run
from tests.test_live_session import call_tool, say_line, until
from tests.test_live_tools import raise_send, started


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    forget_secrets()
    yield
    forget_secrets()


# --------------------------------------------------------------------------- a controller on the test's own loop


class _Secrets(dict):
    def get(self, name):  # type: ignore[override]
        return dict.get(self, name)

    def set(self, name, value):
        self[name] = value

    def delete(self, name):
        self.pop(name, None)


class TaskBrain:
    """Stands in for ``Brain`` under the controller: records each run."""

    def __init__(self):
        self.runs: list[SimpleNamespace] = []
        self.d = SimpleNamespace(gate=SafetyGate())
        self.stops = 0

    async def run(self, request, mode, *, lines=None, earlier=None, provider_spec=None):
        self.runs.append(SimpleNamespace(request=request, mode=mode, earlier=list(earlier or []), spec=provider_spec))
        return Outcome("done", f"did {request[:20]}")

    def stop(self):
        self.stops += 1

    def user_took_over(self):
        return False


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
    c.brain = TaskBrain()
    rec = SimpleNamespace(notices=[], live=[])
    bridge.notice.connect(lambda level, message, hint: rec.notices.append((level, message, hint)))
    bridge.liveState.connect(lambda state, label: rec.live.append(state))
    return c, rec


class SlowConnect(FakeLiveBackend):
    """A live backend whose connect waits until the test lets it finish."""

    def __init__(self):
        super().__init__()
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def connect(self, system, tools):
        self.entered.set()
        await self.release.wait()
        await super().connect(system, tools)


# --------------------------------------------------------------------------- 1. emergency stop


def test_1_esc_twice_while_a_conversation_connects_cancels_it():
    async def main():
        c, rec = make_controller()
        backend, mic = SlowConnect(), FakeMic()
        c._live_parts = lambda: (backend, mic, FakeSpeaker(), None, None)
        t = asyncio.ensure_future(c._toggle_live())
        await asyncio.wait_for(backend.entered.wait(), 2)
        c._emergency_stop(True)
        backend.release.set()
        await asyncio.wait_for(t, 2)
        await asyncio.sleep(0.02)
        try:
            assert mic.starts == 0, "the microphone started after Esc twice"
            assert not c.live_running() and c.live is None
            assert rec.live[-1] == "off"
        finally:
            await c._stop_live()

    run(main())


def test_1_ending_a_conversation_while_it_connects_cancels_it():
    async def main():
        c, rec = make_controller()
        backend, mic = SlowConnect(), FakeMic()
        c._live_parts = lambda: (backend, mic, FakeSpeaker(), None, None)
        t = asyncio.ensure_future(c._toggle_live())
        await asyncio.wait_for(backend.entered.wait(), 2)
        t2 = asyncio.ensure_future(c._toggle_live())  # the user presses again: end it
        await asyncio.sleep(0.02)
        backend.release.set()
        await asyncio.wait_for(asyncio.gather(t, t2), 2)
        await asyncio.sleep(0.02)
        try:
            assert mic.starts == 0, "the conversation started listening after the user ended it"
            assert not c.live_running() and c.live is None
        finally:
            await c._stop_live()

    run(main())


class SlowSTT:
    def __init__(self):
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def transcribe(self, pcm, rate, language=None):
        self.entered.set()
        await self.release.wait()
        return "open notepad"


class FakeRecorder:
    def stop(self):
        return b"\x10\x00" * 16000, 16000

    def cancel(self):
        pass


def test_1_esc_twice_during_a_transcription_starts_nothing(monkeypatch):
    import voxling.voice.mic as mic_mod

    monkeypatch.setattr(mic_mod, "has_speech", lambda pcm, rate=16000: True)
    monkeypatch.setattr(mic_mod, "trim_silence", lambda pcm, rate=16000, **kw: pcm)

    async def main():
        c, rec = make_controller(interaction="push")
        stt = SlowSTT()
        c.recorder = FakeRecorder()
        c._get_stt = lambda: stt
        c._listening = True
        t = asyncio.ensure_future(c._end_listen())
        await asyncio.wait_for(stt.entered.wait(), 2)
        c._emergency_stop(True)
        stt.release.set()
        await asyncio.wait_for(t, 2)
        await asyncio.sleep(0.02)
        assert c._task is None and c.brain.runs == [], "a task started from speech heard before Esc twice"

    run(main())


# --------------------------------------------------------------------------- 2. one approval covers one step


def test_2_approving_the_keyboard_once_does_not_cover_later_steps_typed_path():
    # "Ask every time": a yes covers one step.
    brain, cap, shell, els, inp, ev, planner, _ = make([["press ctrl+t"], ["press ctrl+w"], ['done "ok"']],
                                                       mode_settings={"drive_fallback": "ask"})
    run(brain.run("two keys", "background"))
    asks = [c for c in ev.confirms if c["kind"] == "drive"]
    assert len(asks) == 2, "the second keyboard step ran on the first step's approval"


def test_2_ask_once_each_session_asks_once_until_esc_twice():
    # The default: one yes covers the session, across tasks, until Esc twice or Voxling closes.
    from voxling.brain.executor import SESSION, forget_session_approvals

    brain, cap, shell, els, inp, ev, planner, _ = make(
        [["press ctrl+t"], ["press ctrl+w"], ['done "ok"'], ["press ctrl+t"], ['done "ok"'],
         ["press ctrl+t"], ['done "ok"']])
    assert brain.d.settings.drive_fallback == "session"
    run(brain.run("two keys", "background"))
    assert len([c for c in ev.confirms if c["kind"] == "drive"]) == 1 and SESSION.mouse_ok
    run(brain.run("one more", "background"))
    assert len([c for c in ev.confirms if c["kind"] == "drive"]) == 1, "a later task did not ask again"
    forget_session_approvals()  # what Esc twice does
    run(brain.run("after esc", "background"))
    assert len([c for c in ev.confirms if c["kind"] == "drive"]) == 2, "after Esc twice it asks again"


def test_2_a_no_is_not_remembered_for_the_session():
    from voxling.brain.executor import SESSION

    brain, cap, shell, els, inp, ev, planner, _ = make([["press ctrl+t"], ['done "ok"']], approve=False)
    run(brain.run("one key", "background"))
    assert not SESSION.mouse_ok


def test_2_a_standing_always_allowance_still_needs_no_question():
    brain, cap, shell, els, inp, ev, planner, _ = make(
        [["press ctrl+t"], ["press ctrl+w"], ['done "ok"']],
        mode_settings={"drive_fallback": "always", "drive_allowed": True})
    run(brain.run("two keys", "background"))
    assert ev.confirms == []
    assert [e.kind for e in inp.events].count("key_down") == 4


def test_2_live_keyboard_approval_covers_one_step_only():
    async def main():
        h = await started()
        out = await call_tool(h, "act", call_id="a1", lines=["press ctrl+t"])
        assert "needs_confirmation" in out
        await say_line(h, "sure")
        await until(lambda: any(e.kind == "key_down" for e in h.inp.events))
        await until(lambda: h.session.tools.pending is None)
        n = len(h.inp.events)
        out = await call_tool(h, "act", call_id="a2", lines=["press ctrl+w"])
        try:
            assert "needs_confirmation" in out, "a later key press ran on an earlier approval"
            assert len(h.inp.events) == n
        finally:
            await h.session.stop()

    run(main())


def test_2_live_risk_approval_does_not_become_a_keyboard_allowance():
    async def main():
        h = await started()
        await raise_send(h)
        h.ev.click(True)
        await until(lambda: h.els.acts == [(3, "invoke", "")])
        await until(lambda: h.session.tools.pending is None)
        out = await call_tool(h, "act", call_id="a2", lines=["press ctrl+w"])
        try:
            assert "needs_confirmation" in out, "approving Send let a later key press run unasked"
            assert not any(e.kind == "key_down" for e in h.inp.events)
        finally:
            await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- 3. the target must be in front


def test_3_no_input_when_the_window_cannot_be_brought_forward():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click 100 100"], ['done "x"']])
    shell.front, shell.activate_ok = 555, False
    run(brain.run("click", "drive"))
    assert inp.events == [], "input was posted into whatever window was in front"
    step = ev.tasks[-1]["steps"][0]
    assert step["state"] == "failed" and "front" in step["detail"]


def test_3_no_input_when_activation_claims_success_but_another_window_is_in_front():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click 100 100"], ['done "x"']])
    shell.front = 555
    shell.activate = lambda hwnd: True  # says yes, changes nothing
    run(brain.run("click", "drive"))
    assert inp.events == []


def test_3_no_input_when_another_window_took_the_front_during_the_turn():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click 100 100", 'type "hi"'], ['done "x"']])
    original = inp.post

    def post_then_popup(events):
        original(events)
        shell.front = 777  # something else came to the front

    inp.post = post_then_popup
    run(brain.run("click and type", "drive"))
    assert not any(e.kind == "text" for e in inp.events), "text was typed into a window Voxling did not mean"


# --------------------------------------------------------------------------- 4. no real input without the kill switch


def test_4_no_real_input_without_the_input_monitor():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click 100 100"], ['done "x"']])
    brain.d.monitor = None
    run(brain.run("click", "drive"))
    assert inp.events == [], "real input was posted with no Esc-twice kill switch"
    assert "Esc twice" in ev.tasks[-1]["steps"][0]["detail"]


def test_4_dead_monitor_blocks_real_input_but_background_still_works():
    class Dead:
        def healthy(self):
            return False

        def held_modifiers(self):
            return frozenset()

    brain, cap, shell, els, inp, ev, planner, _ = make([['type #2 "Jev"', "press enter"], ['done "x"']])
    brain.d.monitor = Dead()
    run(brain.run("search", "background"))
    assert els.acts == [(2, "set_value", "Jev")]
    assert inp.events == []


def test_4_live_no_real_input_without_the_input_monitor():
    async def main():
        h = await started(mode="drive")
        h.session.tools.executor.monitor = None
        out = await call_tool(h, "act", lines=["press ctrl+t"])
        try:
            assert out["ok"] is False and h.inp.events == []
        finally:
            await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- 5. history holds no secrets


def _history_text() -> str:
    return "".join(p.read_text(encoding="utf-8") for p in runs_dir().glob("*.jsonl"))


def test_5_history_never_stores_secrets():
    password = "Hunter2-Secret!"
    brain, cap, shell, els, inp, ev, planner, _ = make(
        [[f'type "{password}"', 'type #2 "4111 1111 1111 1111"', 'say "your key is sk-abcdefghijklmnop1234"',
          f'done "Signed in with {password}"']],
        mode_settings={"history_enabled": True})
    els.focused = Element(n=9, role="field", name="Password", rect=(50, 150, 140, 30), screen_rect=(50, 150, 140, 30),
                          actions=frozenset({"set_value", "focus"}), secure=True, focused=True)
    run(brain.run("sign in, my api key is sk-live-0123456789abcdef", "drive"))
    text = _history_text()
    assert text, "no history was written"
    for secret in (password, "4111 1111 1111 1111", "sk-abcdefghijklmnop1234", "sk-live-0123456789abcdef"):
        assert secret not in text, f"history holds a secret ({len(secret)} characters)"


# --------------------------------------------------------------------------- 6. memory stays with its provider


def test_6_earlier_requests_are_not_sent_to_a_different_provider():
    async def main():
        c, rec = make_controller(provider="ollama:qwen3-vl:8b", history_enabled=True)  # the memory needs history on
        await c._run_task("open my private diary", "background", None, None)
        assert c.brain.runs[-1].earlier == []
        await c._run_task("and the next page", "background", None, None)
        assert c.brain.runs[-1].earlier, "memory should still work with the same provider"
        c.settings.provider = "anthropic:claude-opus-5-5"
        await c._run_task("what time is it", "background", None, None)
        assert c.brain.runs[-1].earlier == [], "a local model's memory went to a cloud provider"

    run(main())


def test_6_changing_a_compatible_servers_address_also_clears_memory():
    async def main():
        c, rec = make_controller(provider="openai-compatible:m", base_urls={"openai-compatible": "http://127.0.0.1:8080/v1"})
        await c._run_task("first", "background", None, None)
        c.settings.base_urls = {"openai-compatible": "https://cloud.example.com/v1"}
        await c._run_task("second", "background", None, None)
        assert c.brain.runs[-1].earlier == []

    run(main())


# --------------------------------------------------------------------------- 7. a local model never opens a Google conversation


@pytest.mark.parametrize("provider,urls", [
    ("ollama:qwen3-vl:8b", {}),
    ("lmstudio:some-model", {}),
    ("openai-compatible:m", {"openai-compatible": "http://127.0.0.1:8080/v1"}),
    ("openai-compatible:m", {"openai-compatible": "http://localhost:8080/v1"}),
])
def test_7_a_local_model_talks_through_itself_never_through_google(provider, urls):
    from voxling.brain.live.engines import conversation_engine

    async def main():
        c, rec = make_controller(provider=provider, base_urls=urls)
        c.secrets.set("gemini", "AIzaSavedGeminiKey0123456789")
        c.settings.live_engine = "gemini"  # even when Gemini Live is chosen
        assert conversation_engine(c.settings, c.secrets) == "own", "audio and the screen would have gone to Google"
        built = []
        c._live_parts = lambda: built.append(1) or (FakeLiveBackend(), FakeMic(), FakeSpeaker(), None, None)
        await c._start_live()
        try:
            assert built == [1] and c.live_running(), "a conversation through the model on this PC starts"
        finally:
            await c._stop_live()

    run(main())


def test_7_a_remote_compatible_server_may_still_start_a_conversation():
    async def main():
        c, rec = make_controller(provider="openai-compatible:m",
                                 base_urls={"openai-compatible": "https://cloud.example.com/v1"})
        mic = FakeMic()
        c._live_parts = lambda: (FakeLiveBackend(), mic, FakeSpeaker(), None, None)
        await c._start_live()
        try:
            assert c.live_running() and mic.starts == 1
        finally:
            await c._stop_live()

    run(main())


def test_7_picking_a_local_model_ends_a_running_conversation():
    async def main():
        c, rec = make_controller()
        mic = FakeMic()
        c._live_parts = lambda: (FakeLiveBackend(), mic, FakeSpeaker(), None, None)
        c._make_tts = lambda: None
        await c._start_live()
        assert c.live_running()
        c.settings.provider = "ollama:qwen3-vl:8b"
        c.on_settings_saved()
        await until(lambda: not mic.running and c.live is None)
        assert rec.notices and "an AI on this PC" in rec.notices[-1][1]

    run(main())


# --------------------------------------------------------------------------- 8. no success after a failed check


def test_8_done_after_a_failed_check_is_not_reported_as_success():
    brain, cap, shell, els, inp, ev, planner, checker = make(
        [["click #1", 'done "Finished"'], ['done "Finished"']], verify="no: the results are not shown")
    out = run(brain.run("search", "background"))
    assert out.state != "done", "success was announced after the check said it was not done"
    assert "not shown" in out.summary
    assert "Finished" not in ev.said


def test_8_done_is_believed_once_a_later_check_agrees():
    brain, cap, shell, els, inp, ev, planner, checker = make(
        [["click #1", 'done "Finished"'], ["click #1", 'done "Really finished"']],
        verify=["no: the results are not shown", "yes: the results are shown"])
    out = run(brain.run("search", "background"))
    assert out.state == "done" and out.summary == "Really finished"
    assert checker.calls == 2


# --------------------------------------------------------------------------- 9. switching to Practice mid-task


def test_9_switching_to_practice_while_a_step_waits_for_approval_posts_nothing():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click #3"], ['done "Sent"']])

    async def confirm(request):
        ev.confirms.append(request)
        brain.d.settings.mode = "dry-run"  # the user picks Practice, then approves
        return True

    ev.confirm = confirm
    run(brain.run("send it", "background"))
    assert els.acts == [] and inp.events == [], "the step ran for real after the switch to Practice"


def test_9_switching_to_practice_between_turns_posts_nothing_more():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click 100 100"], ["click 200 200"], ['done "x"']])

    def on_turn(n):
        if n == 2:
            brain.d.settings.mode = "dry-run"

    planner.on_turn = on_turn
    run(brain.run("click twice", "drive"))
    assert sum(1 for e in inp.events if e.kind == "mouse_down") == 1


def test_9_live_pending_step_after_the_switch_to_practice_posts_nothing():
    async def main():
        h = await started()
        await raise_send(h)
        h.s.mode = "dry-run"
        h.ev.click(True)
        await until(lambda: h.session.tools.pending is None)
        await asyncio.sleep(0.05)
        try:
            assert h.els.acts == [] and h.inp.events == []
        finally:
            await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- 10. screenshots in history


def _real_jpeg(level: int) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (1280, 720), (level, level, level)).save(buf, "JPEG", quality=70)
    return buf.getvalue()


class JpegCapture(FakeCapture):
    def grab(self, display=None, *, max_edge=1280, quality=70):
        f = super().grab(display, max_edge=max_edge, quality=quality)
        return Frame(jpeg=_real_jpeg(self.level), width=f.width, height=f.height, region=f.region,
                     display_id=f.display_id, seq=f.seq, thumb=f.thumb)


def _shots():
    return sorted(runs_dir().rglob("*.jpg"))


def _make_shots(keep: bool, secure_focus: bool = False):
    brain, cap, shell, els, inp, ev, planner, _ = make(
        [["click #1"], ['done "x"']], mode_settings={"history_enabled": True, "keep_screenshots": keep})
    brain.d.capture = JpegCapture()
    if secure_focus:
        base = els.snapshot

        def snapshot(frame, hwnd=None, *, limit=160):
            t = base(frame, hwnd, limit=limit)
            t.elements.append(Element(n=9, role="field", name="Password", rect=(50, 150, 140, 30),
                                      screen_rect=(50, 150, 140, 30), secure=True, focused=True))
            return t

        els.snapshot = snapshot
    run(brain.run("search", "background"))


def test_10_screenshots_are_kept_only_when_the_setting_is_on():
    _make_shots(keep=False)
    assert _shots() == []
    _make_shots(keep=True)
    shots = _shots()
    assert shots, "keep_screenshots is on but no screenshot was saved"
    from PIL import Image

    with Image.open(shots[0]) as im:
        assert max(im.size) <= 640  # small


def test_10_no_screenshot_while_a_password_field_has_focus():
    _make_shots(keep=True, secure_focus=True)
    assert _shots() == []


def test_10_deleting_history_deletes_its_screenshots():
    from voxling.brain.history import clear_runs, delete_run, list_runs

    _make_shots(keep=True)
    runs = list_runs()
    assert runs and _shots()
    delete_run(runs[0].path)
    assert _shots() == []
    _make_shots(keep=True)
    clear_runs()
    assert _shots() == [] and not list(runs_dir().iterdir())


# --------------------------------------------------------------------------- follow-up A: switching to "Show me how" mid-task


def test_A_switching_to_guide_while_a_step_waits_for_approval_acts_nothing():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click #3"], ['done "Sent"']])

    async def confirm(request):
        ev.confirms.append(request)
        brain.d.settings.mode = "guide"  # the user picks "Show me how", then approves
        return True

    ev.confirm = confirm
    run(brain.run("send it", "background"))
    assert els.acts == [] and inp.events == [], "the step ran for real after the switch to Show me how"


def test_A_switching_to_guide_between_turns_acts_nothing_more():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click 100 100"], ["click 200 200"], ['done "x"']])

    def on_turn(n):
        if n == 2:
            brain.d.settings.mode = "guide"

    planner.on_turn = on_turn
    run(brain.run("click twice", "drive"))
    assert sum(1 for e in inp.events if e.kind == "mouse_down") == 1


def test_A_switching_to_guide_after_a_keyboard_approval_was_asked_acts_nothing():
    brain, cap, shell, els, inp, ev, planner, _ = make([["press ctrl+t"], ['done "x"']])

    async def confirm(request):
        ev.confirms.append(request)
        brain.d.settings.mode = "guide"
        return True

    ev.confirm = confirm
    run(brain.run("new tab", "background"))
    assert ev.confirms and ev.confirms[0]["kind"] == "drive"
    assert inp.events == []


def test_A_live_pending_step_after_the_switch_to_guide_acts_nothing():
    async def main():
        h = await started()
        await raise_send(h)
        h.s.mode = "guide"
        h.ev.click(True)
        await until(lambda: h.session.tools.pending is None)
        await asyncio.sleep(0.05)
        try:
            assert h.els.acts == [] and h.inp.events == []
        finally:
            await h.session.stop()

    run(main())


def test_A_live_delegated_job_stops_acting_after_the_switch_to_guide():
    async def main():
        h = await started(mode="drive")
        brain, cap, shell, els, inp, ev, planner, _ = make([["click 100 100"], ["click 200 200"], ['done "x"']])
        brain.d.settings = h.s  # the job shares the conversation's live settings, as in the app
        h.session.deps.brain = brain

        def on_turn(n):
            if n == 2:
                h.s.mode = "guide"

        planner.on_turn = on_turn
        await call_tool(h, "task", call_id="d", op="delegate", text="click twice")
        await until(lambda: any(t.startswith("[Voxling] The job") for t in h.backend.texts), timeout=10)
        try:
            assert sum(1 for e in inp.events if e.kind == "mouse_down") == 1
        finally:
            await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- follow-up B: saved settings reach running work


def _with_real_parts(c):
    from tests.test_brain_loop import FakeElements, FakeInput, FakeMonitor

    c.elements, c.input, c.monitor = FakeElements(), FakeInput(), FakeMonitor()
    c._make_tts = lambda: None
    backend, mic = FakeLiveBackend(), FakeMic()
    c._live_parts = lambda: (backend, mic, FakeSpeaker(), None, None)
    return backend


async def _live_call(backend, call_id, name, **args):
    backend.push(FakeLiveBackend.tool_call(call_id, name, **args))
    await until(lambda: backend.result(call_id) is not None)
    return backend.result(call_id)


def test_B_turning_confirmations_on_during_a_conversation_applies_to_the_next_step():
    async def main():
        c, rec = make_controller(confirmations=False)
        c.brain.d.gate = SafetyGate(confirmations=False)
        backend = _with_real_parts(c)
        c.bridge.confirmRequested.connect(lambda req: None)
        await c._start_live()
        try:
            c.settings.confirmations = True
            c.on_settings_saved()
            out = await _live_call(backend, "a", "act", lines=['click @"Send button"'])
            assert "needs_confirmation" in out, "the conversation kept the safety gate it started with"
            assert c.elements.acts == []
        finally:
            await c._stop_live()

    run(main())


def test_B_turning_confirmations_on_during_a_typed_task_applies_to_the_next_step():
    async def main():
        c, rec = make_controller()
        brain, cap, shell, els, inp, ev, planner, _ = make(
            [["click #1"], ["click #3"], ['done "x"']], mode_settings={"confirmations": False})
        c.brain, c.settings = brain, brain.d.settings
        c._make_tts = lambda: None

        def on_turn(n):
            if n == 2:
                c.settings.confirmations = True
                c.on_settings_saved()

        planner.on_turn = on_turn
        await brain.run("search then send", "background")
        assert [r["kind"] for r in ev.confirms] == ["risk"], "a running task kept the safety gate it started with"

    run(main())


def test_B_a_changed_mouse_fallback_applies_to_the_next_live_step():
    async def main():
        c, rec = make_controller(drive_fallback="always", drive_allowed=True)
        backend = _with_real_parts(c)
        c.bridge.confirmRequested.connect(lambda req: None)
        await c._start_live()
        try:
            out = await _live_call(backend, "a", "act", lines=["press ctrl+t"])
            assert out["ok"] is True and c.input.events
            c.settings.drive_fallback = "ask"
            c.on_settings_saved()
            n = len(c.input.events)
            out = await _live_call(backend, "b", "act", lines=["press ctrl+w"])
            assert "needs_confirmation" in out and len(c.input.events) == n
        finally:
            await c._stop_live()

    run(main())


def test_2_live_ask_once_each_session_covers_later_steps():
    async def main():
        h = await started(drive_fallback="session")
        try:
            out = await call_tool(h, "act", call_id="a1", lines=["press ctrl+t"])
            assert "needs_confirmation" in out
            await say_line(h, "sure")
            await until(lambda: any(e.kind == "key_down" for e in h.inp.events))
            await until(lambda: h.session.tools.pending is None)
            out = await call_tool(h, "act", call_id="a2", lines=["press ctrl+w"])
            assert "needs_confirmation" not in out and out["ok"], "the session's yes covers the next step"
        finally:
            await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- the orb does not stay orange


def test_the_orb_returns_to_rest_after_a_job_stops_and_after_a_question_is_answered():
    async def main():
        c, rec = make_controller()
        states: list[tuple[str, str]] = []
        c.bridge.companionState.connect(lambda st, label: states.append((st, label)))
        c._idle_later_delay = None
        # a job that ended as stopped: shown, then back to rest
        c.events.state("paused", "Stopped")
        assert states[-1] == ("paused", "Stopped")
        await asyncio.sleep(3.3)
        assert states[-1] == ("idle", ""), "the orange pause cleared itself"
        # a question: waiting while it is open, back to rest once answered
        t = asyncio.ensure_future(c._confirm({"kind": "drive", "title": "Click"}))
        await asyncio.sleep(0.05)
        assert states[-1] == ("paused", "Waiting for you")
        for fut in list(c._confirms.values()):
            fut.set_result(True)
        assert await t is True
        assert states[-1] == ("idle", ""), "answered: no longer waiting"

    run(main())


def test_the_mute_button_mutes_the_conversation_and_ending_it_unmutes():
    async def main():
        c, rec = make_controller()
        muted: list[bool] = []
        c.bridge.liveMuted.connect(muted.append)
        mic = FakeMic()
        c._live_parts = lambda: (FakeLiveBackend(), mic, FakeSpeaker(), None, None)
        await c._start_live()
        c.on_mute_toggle()
        await asyncio.sleep(0.02)
        assert c.live.muted and muted[-1] is True
        c.on_mute_toggle()
        await asyncio.sleep(0.02)
        assert not c.live.muted and muted[-1] is False
        c.on_mute_toggle()
        await asyncio.sleep(0.02)
        await c._stop_live()
        assert muted[-1] is False, "a new conversation starts listening"

    run(main())
