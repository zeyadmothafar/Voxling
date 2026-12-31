"""The screen worker, its computer-use clients and the live screen_job tool, with fakes only.

No real model, no real input: the executor posts into a recording input backend.
"""
from __future__ import annotations

import asyncio
import io

import pytest
from PIL import Image, ImageDraw

from voxling.brain.computer_use import (
    Action,
    GeminiComputerUse,
    OpenAIComputerUse,
    PlannerComputerUse,
    Picture,
    Turn,
    make_client,
)
from voxling.brain.executor import Executor
from voxling.brain.screen_worker import ScreenWorker, changed_box
from voxling.core.config import Settings
from voxling.core.safety import SafetyGate
from voxling.core.types import ActionResult, Display, Element, ElementTable, Frame, WindowInfo
from voxling.core.types import Usage

WIN = WindowInfo(hwnd=7, pid=1, app="app", title="Canvas", rect=(100, 50, 400, 300))


class Screen:
    """A 800x600 display; the window's picture changes when ``moved`` is set."""

    def __init__(self):
        self.moved = False
        self.seq = 0
        self.cursor = (0, 0)

    def displays(self):
        return [Display(id=1, x=0, y=0, width=800, height=600, primary=True)]

    def display_at(self, sx, sy):
        return self.displays()[0]

    def cursor_pos(self):
        return self.cursor

    def grab(self, display=None, *, max_edge=1280, quality=70):
        self.seq += 1
        img = Image.new("RGB", (800, 600), "white")
        d = ImageDraw.Draw(img)
        x = 400 if self.moved else 150
        d.rectangle((x, 100, x + 40, 140), fill="blue")
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=quality)
        return Frame(jpeg=buf.getvalue(), width=800, height=600, region=(0, 0, 800, 600), display_id=1, seq=self.seq)


class Shell:
    def foreground(self):
        return WIN

    def is_foreground(self, hwnd):
        return True

    def window_at(self, sx, sy):
        return WIN

    def activate(self, hwnd):
        return True


class Input:
    name = "fake"

    def __init__(self, screen=None):
        self.events = []
        self.released = 0
        self.screen = screen

    def post(self, events):
        for e in events:
            self.events.append(e)
            if self.screen is None:
                continue
            if e.x is not None and e.kind.startswith("mouse"):
                self.screen.cursor = (e.x, e.y)
            if e.kind == "mouse_down":
                self.drag = 0
            elif e.kind == "mouse_move" and getattr(self, "drag", None) is not None:
                self.drag += 1
            elif e.kind == "mouse_up":
                if (getattr(self, "drag", None) or 0) > 3:  # a drag moves the square; a click does not
                    self.screen.moved = True
                self.drag = None

    def release_all(self):
        self.released += 1


class Monitor:
    def healthy(self):
        return True

    def probe(self, timeout=0.25, *, keyboard=False):
        return True

    def held_modifiers(self):
        return frozenset()


class Events:
    def __init__(self, answer=True):
        self.answer = answer
        self.confirms = []

    async def confirm(self, request):
        self.confirms.append(request)
        return self.answer

    def __getattr__(self, name):
        return lambda *a, **k: None


class Elements:
    def __init__(self, els=()):
        self.els = list(els)
        self.acts = []

    def snapshot(self, frame, hwnd=None, *, limit=160):
        return ElementTable(elements=self.els, window=WIN, frame_seq=frame.seq)

    def act(self, element, action, text=""):
        self.acts.append((element.n, action, text))
        return ActionResult(True, via="uia-" + action)

    def is_current(self, element):
        return True


class Script:
    """A computer-use client that plays back turns; records what it was shown."""

    scale = 0  # actions arrive in picture pixels
    model = "script"

    def __init__(self, turns):
        self.turns = list(turns)
        self.seen = []

    async def next(self, text, pictures):
        self.seen.append((text, pictures))
        if not self.turns:
            return Turn(actions=[Action("finish", {"success": False, "summary": "out of script"})])
        return Turn(actions=self.turns.pop(0), usage=Usage(10, 2))


def make(turns, *, mode="drive", check=("yes", "looks right"), answer=True, els=(), policy="session"):
    s = Settings()
    s.mode = mode
    s.drive_allowed = True
    s.drive_fallback = policy
    screen = Screen()
    inp = Input(screen)
    events = Events(answer)
    elements = Elements(els)
    ex = Executor(settings=s, capture=screen, elements=elements, shell=Shell(), input_backend=inp, monitor=Monitor(),
                  gate=SafetyGate(confirmations=True), events=events)
    checks = []

    async def checker(job, before, now, state):
        checks.append((job, before, now, state))
        return check

    client = Script(turns)
    w = ScreenWorker(executor=ex, capture=screen, elements=elements, shell=Shell(), settings=s, events=events,
                     client=client, checker=checker, progress=lambda line: None)
    return w, inp, events, elements, client, checks


def run(coro):
    return asyncio.run(coro)


def test_a_drag_is_pressed_glided_in_small_steps_and_released_then_checked():
    w, inp, events, _, client, checks = make([
        [Action("drag_and_drop", {"start_x": 70, "start_y": 70, "end_x": 320, "end_y": 70})],
        [Action("finish", {"success": True, "summary": "Moved the square."})],
    ])
    out = run(w.run("drag the square right"))
    assert out.state == "done" and out.checked == "yes"
    kinds = [e.kind for e in inp.events if e.kind != "sleep"]
    assert kinds.count("mouse_down") == 1 and kinds.count("mouse_up") == 1
    down, up = kinds.index("mouse_down"), kinds.index("mouse_up")
    moves = [e for e in inp.events[down:up] if e.kind == "mouse_move"]
    assert len(moves) >= 12  # a hand, not a jump
    xs = [e.x for e in moves]
    assert xs == sorted(xs) and max(b - a for a, b in zip(xs, xs[1:])) <= 20
    # window picture px -> screen px: the window starts at (100, 50)
    assert inp.events[up].x == 420 and inp.events[up].y == 120
    assert len(checks) == 1
    # the model was told what changed after the drag
    assert "the window changed between" in client.seen[1][0]


def test_done_is_reported_only_when_the_check_agrees():
    w, _, _, _, client, checks = make([
        [Action("finish", {"success": True, "summary": "All done."})],
        [Action("finish", {"success": True, "summary": "All done."})],
        [Action("finish", {"success": True, "summary": "All done."})],
        [Action("finish", {"success": True, "summary": "All done."})],
    ], check=("no", "the square has not moved"))
    out = run(w.run("drag the square right"))
    assert out.state == "failed" and "could not confirm" in out.summary.lower()
    assert "does NOT show the job done" in client.seen[1][0]
    assert len(checks) == 3


def test_an_action_that_changes_nothing_is_reported_as_such():
    w, _, _, _, client, _ = make([
        [Action("click", {"x": 10, "y": 10})],
        [Action("finish", {"success": False, "summary": "It did not react."})],
    ])
    out = run(w.run("click it"))
    assert out.state == "failed" and out.summary == "It did not react."
    assert "nothing on the screen changed" in client.seen[1][0]


def test_in_the_background_the_mouse_is_asked_for_once_per_job():
    w, inp, events, _, _, _ = make([
        [Action("mouse_down", {"x": 70, "y": 70}), Action("move", {"x": 200, "y": 70}),
         Action("move", {"x": 320, "y": 70}), Action("mouse_up", {})],
        [Action("finish", {"success": True, "summary": "ok"})],
    ], mode="background", policy="ask")
    out = run(w.run("drag"))
    assert out.state == "done"
    assert [c["kind"] for c in events.confirms] == ["drive"]
    assert any(e.kind == "mouse_up" for e in inp.events)


def test_no_mouse_when_the_user_says_no_and_never_when_the_setting_says_never():
    w, inp, events, _, _, _ = make([[Action("click", {"x": 10, "y": 10})]], mode="background", answer=False)
    out = run(w.run("click"))
    assert out.state == "declined" and not inp.events
    w, inp, events, _, _, _ = make([[Action("click", {"x": 10, "y": 10})]], mode="background", policy="never")
    out = run(w.run("click"))
    assert out.state == "failed" and not inp.events and not events.confirms


def test_practice_and_show_me_how_refuse_screen_jobs():
    for mode in ("dry-run", "guide"):
        w, inp, _, _, client, _ = make([[Action("click", {"x": 1, "y": 1})]], mode=mode)
        out = run(w.run("click"))
        assert out.state == "refused" and not inp.events and not client.seen


def test_a_slider_is_set_exactly_through_its_accessible_control():
    slider = Element(n=4, role="slider", name="Volume", value="20", rect=(10, 10, 200, 20),
                     screen_rect=(110, 60, 200, 20), actions=frozenset({"set_value", "focus"}))
    w, inp, _, elements, client, _ = make([
        [Action("control", {"id": "c4", "action": "set_value", "value": "75"})],
        [Action("finish", {"success": True, "summary": "Volume is 75."})],
    ], els=[slider])
    out = run(w.run("set the volume to 75"))
    assert out.state == "done"
    assert elements.acts == [(4, "set_value", "75")]
    assert not [e for e in inp.events if e.kind.startswith("mouse")]
    assert 'c4 slider "Volume" value=\'20\'' in client.seen[0][0]


def test_moving_an_object_uses_its_transform_pattern_in_screen_pixels():
    chart = Element(n=9, role="image", name="Chart 1", rect=(20, 20, 100, 80), screen_rect=(120, 70, 100, 80),
                    actions=frozenset({"move_to", "resize"}))
    w, _, _, elements, _, _ = make([
        [Action("control", {"id": "c9", "action": "move_to", "value": "200 150"})],
        [Action("finish", {"success": True, "summary": "Moved."})],
    ], els=[chart])
    run(w.run("move the chart"))
    assert elements.acts == [(9, "move_to", "300 200")]


def test_a_safety_question_from_the_model_is_put_to_the_user_and_a_no_stops_the_job():
    a = Action("click", {"x": 10, "y": 10}, intent="Click Submit", confirm="Submitting is final.")
    w, inp, events, _, _, _ = make([[a]], answer=False)
    out = run(w.run("submit"))
    assert out.state == "declined" and not inp.events
    assert events.confirms[0]["detail"] == "Submitting is final."


def test_stopping_mid_drag_lets_go_of_the_button():
    w, inp, _, _, _, _ = make([[Action("mouse_down", {"x": 70, "y": 70}), Action("wait", {"seconds": 5})]])

    async def go():
        job = asyncio.ensure_future(w.run("drag"))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if any(e.kind == "mouse_down" for e in inp.events):
                break
        await asyncio.sleep(0.05)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job

    run(go())
    assert inp.released >= 1


def test_changed_box_finds_the_change_and_none_when_nothing_changed():
    a = Image.new("RGB", (400, 300), "white")
    b = a.copy()
    assert changed_box(a, b) is None
    ImageDraw.Draw(b).rectangle((100, 100, 140, 140), fill="black")
    x0, y0, x1, y1 = changed_box(a, b)
    assert x0 <= 100 <= 140 <= x1 and y0 <= 100 <= 140 <= y1


# --------------------------------------------------------------------------- the clients


def test_gemini_actions_are_scaled_from_0_999_to_picture_pixels_and_safety_is_kept():
    g = GeminiComputerUse("k", "gemini-4-hydrogen")
    data = {"usage": {"total_input_tokens": 1000, "total_output_tokens": 20},
            "steps": [{"type": "thought", "signature": "x"},
                      {"type": "function_call", "id": "c1", "name": "drag_and_drop",
                       "arguments": {"start_x": 500, "start_y": 250, "end_x": 1000, "end_y": 0, "intent": "Move it",
                                     "safety_decision": {"decision": "require_confirmation", "explanation": "Sure?"}}}]}
    turn = g.parse(data, Picture(b"", 800, 400))
    a = turn.actions[0]
    assert a.args == {"start_x": 400, "start_y": 100, "end_x": 800, "end_y": 0}
    assert a.intent == "Move it" and a.confirm == "Sure?"
    assert turn.usage.input_tokens == 1000


def test_gemini_request_declares_the_desktop_computer_use_tool_and_voxlings_functions():
    body = GeminiComputerUse("k").body("JOB", [Picture(b"png", 10, 10)])
    tools = body["tools"]
    assert tools[0]["type"] == "computer_use" and tools[0]["environment"] == "desktop"
    assert {t["name"] for t in tools[1:]} == {"finish", "control", "zoom"}
    assert body["input"][1]["type"] == "image"


def test_openai_actions_map_onto_the_same_names():
    data = {"output": [
        {"type": "computer_call", "call_id": "k", "pending_safety_checks": [{"id": "s", "message": "Careful"}],
         "actions": [{"type": "drag", "path": [{"x": 1, "y": 2}, [5, 6]]}, {"type": "keypress", "keys": ["CTRL", "S"]},
                     {"type": "click", "button": "right", "x": 3, "y": 4}]},
        {"type": "function_call", "name": "finish", "arguments": '{"success": true, "summary": "ok"}'}]}
    turn = OpenAIComputerUse("k").parse(data)
    names = [a.name for a in turn.actions]
    assert names == ["drag_path", "hotkey", "right_click", "finish"]
    assert turn.actions[0].args["path"] == [(1, 2), (5, 6)] and turn.actions[0].confirm == "Careful"


def test_the_planner_fallback_reads_one_json_object():
    p = PlannerComputerUse(lambda spec: None, "anthropic:claude-opus-5-5")
    turn = p.parse('Sure.\n{"actions": [{"name": "click", "x": 500, "y": 500}]}', Picture(b"", 200, 100))
    assert turn.actions[0].name == "click" and turn.actions[0].args == {"x": 100, "y": 50}


class Keys:
    def __init__(self, **keys):
        self.keys = keys

    def get(self, name):
        return self.keys.get(name)


def test_the_screen_model_follows_the_saved_key_and_never_sends_elsewhere():
    s = Settings()
    s.provider = "gemini:gemini-4-hydrogen"
    assert isinstance(make_client(s, Keys(gemini="g")), GeminiComputerUse)
    s.provider = "openai:gpt-6.1-terra"
    assert isinstance(make_client(s, Keys(openai="o")), OpenAIComputerUse)
    s.provider = "anthropic:claude-opus-5-5"
    c = make_client(s, Keys(anthropic="a", gemini="g"), lambda spec: None)
    assert isinstance(c, PlannerComputerUse) and c.spec == s.provider
    s.worker_model = "gemini:gemini-3.8-flash"
    s.provider = "gemini:gemini-4-hydrogen"
    assert make_client(s, Keys(gemini="g")).model == "gemini-3.8-flash"


def test_the_model_is_told_when_the_button_is_still_held():
    w, inp, _, _, client, _ = make([
        [Action("mouse_down", {"x": 70, "y": 70})],
        [Action("mouse_up", {"x": 300, "y": 70})],
        [Action("finish", {"success": True, "summary": "ok"})],
    ])
    run(w.run("drag"))
    assert "HELD DOWN" in client.seen[1][0] and "HELD DOWN" not in client.seen[2][0]


def test_steps_that_change_nothing_get_a_warning_and_then_end_the_job_honestly():
    turns = [[Action("click", {"x": 10 + 30 * i, "y": 10})] for i in range(8)]  # another dead place each time
    w, inp, _, _, client, _ = make(turns)
    out = run(w.run("click the dead button"))
    assert out.state == "failed" and "Nothing on the screen changed" in out.summary
    assert out.turns == 5
    assert "changed nothing on the screen" in client.seen[3][0]


def test_the_same_dead_click_is_not_made_a_third_time():
    turns = [[Action("click", {"x": 10, "y": 10})] for _ in range(8)]
    w, inp, _, _, client, _ = make(turns)
    out = run(w.run("click the dead button"))
    assert out.state == "failed" and out.ended == "gave_up" and "same steps" in out.summary
    assert out.turns == 4 and len([e for e in inp.events if e.kind == "mouse_down"]) == 2
    assert "not done a third time" in client.seen[3][0]


# --------------------------------------------------------------------------- the live screen_job tool


def _live(mode="drive"):
    from tests.test_live_session import make as make_live

    h = make_live(mode=mode)
    h.deps.capture = Screen()  # real pictures: the worker looks at them
    return h


def test_screen_job_runs_the_worker_and_reports_back_with_a_note():
    from tests.test_live_session import call_tool, until

    async def main():
        h = _live()
        await h.session.start()
        tools = h.session.tools
        gate = asyncio.Event()

        class Slow(Script):
            async def next(self, text, pictures):
                await gate.wait()
                return await super().next(text, pictures)

        client = Slow([[Action("finish", {"success": True, "summary": "The title is below the chart."})]])
        tools._screen_client = lambda: client

        async def yes(job, before, now, state):
            return "yes", "it is"

        import voxling.brain.screen_worker as sw
        orig = sw.model_checker
        sw.model_checker = lambda *a, **k: yes
        try:
            out = await call_tool(h, "screen_job", op="start", text="move the chart title down")
            assert out["started"] is True
            assert tools.screen_running
            busy = await call_tool(h, "act", call_id="t2", lines=['click @"OK"'])
            assert busy["status"] == "in_progress" and "screen worker is doing" in busy["note"] and "error" not in busy
            status = await call_tool(h, "screen_job", call_id="t3", op="status")
            assert status["running"] is True
            gate.set()
            await until(lambda: not tools.screen_running)
            await until(lambda: any("The screen job is done" in t for t in h.backend.texts))
            assert "The title is below the chart." in h.backend.texts[-1]
        finally:
            sw.model_checker = orig
        await h.session.stop()

    run(main())


def test_screen_job_is_refused_in_show_me_how_and_can_be_stopped():
    from tests.test_live_session import call_tool, until

    async def main():
        h = _live(mode="guide")
        await h.session.start()
        out = await call_tool(h, "screen_job", op="start", text="drag it")
        assert out["started"] is False and "Show me how" in out["error"]
        await h.session.stop()

        h = _live()
        await h.session.start()
        tools = h.session.tools
        never = asyncio.Event()

        class Stuck(Script):
            async def next(self, text, pictures):
                await never.wait()

        tools._screen_client = lambda: Stuck([])
        await call_tool(h, "screen_job", op="start", text="drag it")
        stopped = await call_tool(h, "screen_job", call_id="t2", op="stop")
        assert stopped == {"stopped": True}
        await until(lambda: not tools.screen_running)
        await h.session.stop()

    run(main())


def test_esc_twice_stops_a_screen_job():
    from tests.test_live_session import call_tool, until

    async def main():
        h = _live()
        await h.session.start()
        tools = h.session.tools
        never = asyncio.Event()

        class Stuck(Script):
            async def next(self, text, pictures):
                await never.wait()

        tools._screen_client = lambda: Stuck([])
        await call_tool(h, "screen_job", op="start", text="drag it")
        assert tools.screen_running
        tools.halt()
        await until(lambda: not tools.screen_running)
        await h.session.stop()

    run(main())


CHAT = WindowInfo(hwnd=7, pid=1, app="whatsapp.exe", title="WhatsApp", rect=(100, 50, 400, 300))


def _chat_job(monkeypatch, *, answer, value="On my way", fails=False, last=()):
    monkeypatch.setattr(Shell, "foreground", lambda self: CHAT)
    monkeypatch.setattr(Shell, "window_at", lambda self, x, y: CHAT)
    box = Element(n=4, role="edit", name="Type a message", value="", rect=(10, 10, 200, 20),
                  screen_rect=(110, 60, 200, 20), actions=frozenset({"set_value", "focus"}))
    w, inp, events, elements, client, _ = make([
        [Action("control", {"id": "c4", "action": "set_value", "value": value})],
        [Action("press_key", {"keys": ["enter"]})], *last,
        [Action("finish", {"success": True, "summary": "Sent."})],
    ], els=[box], answer=answer)
    if fails:
        act = elements.act
        elements.act = lambda *a: (act(*a), ActionResult(False, error="uia_failed"))[1]
    run(w.run("tell Sam I am on my way"))
    return [e for e in inp.events if e.kind == "key_down"], events.confirms


@pytest.mark.parametrize("fails", [False, True], ids=["filled", "reported a failure"])
def test_enter_in_a_chat_asks_after_the_box_was_filled_through_its_control(monkeypatch, fails):
    keys, asked = _chat_job(monkeypatch, answer=False, fails=fails)
    assert not keys and len(asked) == 1 and "sends the message" in asked[0]["detail"]
    assert asked[0]["title"] == 'Send the message in "WhatsApp"'  # what would happen and where, never "Press Enter"


def test_a_yes_sends_it_and_a_later_enter_does_not_ask_again(monkeypatch):
    keys, asked = _chat_job(monkeypatch, answer=True, last=([Action("press_key", {"keys": ["enter"]})],))
    assert len(keys) == 2 and len(asked) == 1


def test_an_emptied_chat_box_has_nothing_to_send(monkeypatch):
    keys, asked = _chat_job(monkeypatch, answer=False, value="")
    assert len(keys) == 1 and not asked
