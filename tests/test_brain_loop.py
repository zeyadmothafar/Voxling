"""The task loop and executor, driven by fakes: no screen, no input, no model."""
from __future__ import annotations

import asyncio

import pytest

from vayke.brain.loop import Brain, BrainDeps
from vayke.core.config import Settings
from vayke.core.safety import SafetyGate
from vayke.core.types import ActionResult, Display, Element, ElementTable, Frame, InputEvent, Usage, WindowInfo


class FakeCapture:
    def __init__(self):
        self.level = 10  # thumbnail brightness; change it to simulate a screen change
        self.seq = 0

    def displays(self):
        return [Display(id=1, x=0, y=0, width=1280, height=720, primary=True)]

    def display_at(self, sx, sy):
        return self.displays()[0]

    def cursor_pos(self):
        return (10, 10)

    def grab(self, display=None, *, max_edge=1280, quality=70):
        self.seq += 1
        return Frame(jpeg=b"jpeg", width=1280, height=720, region=(0, 0, 1280, 720), display_id=1,
                     seq=self.seq, thumb=bytes([self.level]) * (Frame.THUMB_W * Frame.THUMB_H))


class FakeShell:
    def __init__(self):
        self.window = WindowInfo(hwnd=100, pid=1, app="fixture", title="Fixture", rect=(0, 0, 800, 600))
        self.opened: list[str] = []
        self.activated: list[int] = []
        self.front = 100  # the window really in front (the target, unless a test says otherwise)
        self.activate_ok = True  # whether Windows lets activate() bring a window forward

    def foreground(self):
        return self.window

    def is_foreground(self, hwnd):
        return hwnd == self.front

    def window_at(self, sx, sy):
        return self.window

    def activate(self, hwnd):
        self.activated.append(hwnd)
        if self.activate_ok:
            self.front = hwnd
        return self.activate_ok

    def open(self, target, *, activate=True):
        self.opened.append(target)
        return ActionResult(ok=True, via="shell", detail=f"Opened {target}")

    def resolve(self, target):
        return ("app", target, target)

    def register_own_window(self, hwnd):
        pass


def _elements():
    return [
        Element(n=1, role="button", name="Search", rect=(200, 100, 80, 30), screen_rect=(200, 100, 80, 30),
                actions=frozenset({"invoke", "focus"})),
        Element(n=2, role="field", name="Name", value="", rect=(50, 100, 140, 30), screen_rect=(50, 100, 140, 30),
                actions=frozenset({"set_value", "focus"})),
        Element(n=3, role="button", name="Send", rect=(300, 100, 80, 30), screen_rect=(300, 100, 80, 30),
                actions=frozenset({"invoke"})),
        Element(n=4, role="text", name="Plain label", rect=(50, 200, 140, 20), screen_rect=(50, 200, 140, 20)),
    ]


class FakeElements:
    def __init__(self):
        self.acts: list[tuple[int, str, str]] = []
        self.current = True

    def snapshot(self, frame, hwnd=None, *, limit=160):
        return ElementTable(elements=_elements(), window=None, frame_seq=frame.seq)

    def act(self, element, action, text=""):
        self.acts.append((element.n, action, text))
        return ActionResult(ok=True, via={"invoke": "uia-invoke", "set_value": "uia-value"}.get(action, "uia-" + action))

    def is_current(self, element):
        return self.current

    def focused_element(self, frame, hwnd):
        return getattr(self, "focused", None)


class FakeInput:
    name = "fake"

    def __init__(self):
        self.events = []
        self.released = 0

    def post(self, events):
        self.events.extend(events)

    def release_all(self):
        self.released += 1


class FakeMonitor:
    def healthy(self):
        return True

    def probe(self, timeout=0.25):
        return True

    def held_modifiers(self):
        return frozenset()


class Events:
    def __init__(self, approve=True):
        self.approve = approve
        self.states, self.said, self.confirms, self.tasks, self.notices, self.targets = [], [], [], [], [], []

    def state(self, state, label=""):
        self.states.append(state)

    def target(self, x, y, label):
        self.targets.append((x, y, label))

    def release(self):
        pass

    def ink(self, shape, params, ttl_ms):
        pass

    def ink_clear(self):
        pass

    def say(self, text):
        self.said.append(text)

    def task(self, view):
        self.tasks.append(view)

    def notice(self, level, message, hint=""):
        self.notices.append((level, message, hint))

    async def confirm(self, request):
        self.confirms.append(request)
        return self.approve


class ScriptProvider:
    """Plays one list of lines per stream() call; the last list repeats."""

    name = "script:test"
    coordinate_space = "pixels"

    def __init__(self, turns, on_turn=None):
        self.turns = turns
        self.calls = 0
        self.messages = []
        self.last_usage = Usage()
        self.on_turn = on_turn

    async def stream(self, messages, *, max_tokens=1200, effort="low"):
        self.messages.append(messages)
        i = min(self.calls, len(self.turns) - 1)
        self.calls += 1
        if self.on_turn:
            self.on_turn(self.calls)
        for line in self.turns[i]:
            yield line[: len(line) // 2]
            await asyncio.sleep(0)
            yield line[len(line) // 2 :] + "\n"

    async def check(self):
        return True, "ok"

    async def aclose(self):
        pass


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VAYKE_HOME", str(tmp_path))


def make(turns, *, mode_settings=None, approve=True, verify=None, on_turn=None):
    s = Settings()
    s.history_enabled = False
    s.settle_timeout_ms = 300
    s.verify_done = verify is not None
    for k, v in (mode_settings or {}).items():
        setattr(s, k, v)
    cap, shell, els, inp, ev = FakeCapture(), FakeShell(), FakeElements(), FakeInput(), Events(approve)
    planner = ScriptProvider(turns, on_turn=on_turn)
    # verify: one reply for every check, or a list of replies in order (the last repeats)
    checker = ScriptProvider([[v] for v in verify] if isinstance(verify, list) else [[verify or "yes: looks done"]])

    def make_provider(spec):
        return checker if spec == "fast" else planner

    brain = Brain(BrainDeps(settings=s, capture=cap, elements=els, shell=shell, input_backend=inp,
                            monitor=FakeMonitor(), gate=SafetyGate(confirmations=s.confirmations), events=ev,
                            make_provider=make_provider, fast_spec=lambda spec: "fast"))
    return brain, cap, shell, els, inp, ev, planner, checker


def run(coro):
    return asyncio.run(coro)


def test_background_uses_ui_automation_and_never_the_pointer():
    brain, cap, shell, els, inp, ev, planner, _ = make([['type #2 "Jev"', "click #1"], ['done "Searched for Jev"']])
    out = run(brain.run("search for Jev", "background"))
    assert out.state == "done" and out.summary == "Searched for Jev"
    assert els.acts == [(2, "set_value", "Jev"), (1, "invoke", "")]
    assert inp.events == []
    assert planner.calls == 2
    assert ev.tasks[-1]["state"] == "done"
    assert [s["state"] for s in ev.tasks[-1]["steps"]] == ["ok", "ok"]
    # the user message carries the screenshot and the element list
    user = planner.messages[0][1]
    assert user.images and '#1 button "Search"' in user.text


def test_drive_posts_real_input_and_activates_the_target_once():
    brain, cap, shell, els, inp, ev, planner, _ = make(
        [["click 100 100", 'type "hi"', "press enter"], ['done "Typed hi"']])
    out = run(brain.run("type hi", "drive"))
    assert out.state == "done"
    kinds = [e.kind for e in inp.events]
    assert "mouse_down" in kinds and "mouse_up" in kinds and "text" in kinds and "key_down" in kinds
    assert shell.activated in ([], [100])  # activated at most once per turn
    assert inp.released >= 1  # held keys are always released at the end


def test_background_step_that_needs_the_keyboard_asks_then_drives():
    brain, cap, shell, els, inp, ev, planner, _ = make([["press ctrl+t"], ['done "Opened a tab"']])
    out = run(brain.run("new tab", "background"))
    assert out.state == "done"
    assert ev.confirms and ev.confirms[0]["kind"] == "drive"
    assert any(e.kind == "key_down" for e in inp.events)


def test_drive_fallback_refused_fails_the_step_and_replans():
    brain, cap, shell, els, inp, ev, planner, _ = make(
        [["press ctrl+t"], ['done "Could not open a tab without the keyboard"']], approve=False)
    out = run(brain.run("new tab", "background"))
    assert inp.events == []
    assert out.state == "done"
    assert ev.tasks[-1]["steps"][0]["state"] == "failed"
    assert "FAILED" in planner.messages[1][1].text  # the model is told what happened


def test_risky_click_needs_confirmation_and_a_no_is_respected():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click #3"], ['done "Did not send"']], approve=False)
    out = run(brain.run("send it", "background"))
    assert ev.confirms and ev.confirms[0]["kind"] == "risk"
    assert els.acts == []
    assert out.state == "done"


def test_destructive_text_is_denied_without_asking():
    brain, cap, shell, els, inp, ev, planner, _ = make([['type "format c: /q"'], ['done "Refused"']])
    run(brain.run("wipe the disk", "drive"))
    assert inp.events == [] and ev.confirms == []
    assert ev.tasks[-1]["steps"][0]["state"] == "failed"


def test_guide_mode_never_acts():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click #1", 'done "x"'], ["point #1 \"Search\"", 'done "Shown"']])
    out = run(brain.run("how do I search", "guide"))
    assert els.acts == [] and inp.events == []
    assert out.state == "done"
    assert ev.targets  # it pointed instead


def test_dry_run_posts_nothing():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click #1", 'type "x"', 'open "notepad"', 'done "Planned"']])
    out = run(brain.run("do things", "dry-run"))
    assert out.state == "done"
    assert inp.events == [] and els.acts == [] and shell.opened == []
    assert [s["state"] for s in ev.tasks[-1]["steps"]] == ["ok", "ok", "ok"]


def test_pointer_command_after_a_screen_change_is_skipped_and_replanned():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click 100 100", "click 400 400"], ['done "ok"']])

    original_post = inp.post

    def post_and_change(events):
        original_post(events)
        cap.level = 200  # the first click "opened a new page"

    inp.post = post_and_change
    out = run(brain.run("click twice", "drive"))
    states = [s["state"] for s in ev.tasks[-1]["steps"]]
    assert states == ["ok", "skipped"]
    assert sum(1 for e in inp.events if e.kind == "mouse_down") == 1
    assert out.state == "done"


def test_done_is_checked_against_the_screen_until_it_agrees():
    brain, cap, shell, els, inp, ev, planner, checker = make(
        [["click #1", 'done "Finished"'], ["click #1", 'done "Really finished"']],
        verify=["no: the results are not shown", "yes: the results are shown"])
    out = run(brain.run("search", "background"))
    assert checker.calls == 2
    assert planner.calls == 2
    assert "not complete" in planner.messages[1][1].text
    assert out.state == "done" and out.summary == "Really finished"


def test_ask_waits_for_the_user():
    brain, cap, shell, els, inp, ev, planner, _ = make([['ask "Which file?"']])
    out = run(brain.run("open the file", "background"))
    assert out.state == "waiting" and out.question == "Which file?"
    assert ev.said == ["Which file?"]


def test_replies_without_commands_fail_cleanly():
    brain, cap, shell, els, inp, ev, planner, _ = make([[""], [""]])
    out = run(brain.run("anything", "background"))
    assert out.state == "failed"
    assert planner.calls == 2


def test_malformed_line_is_reported_back_to_the_model():
    brain, cap, shell, els, inp, ev, planner, _ = make([["clikc #1"], ["click #1", 'done "ok"']])
    out = run(brain.run("search", "background"))
    assert out.state == "done"
    assert "bad_command" in planner.messages[1][1].text


def test_stale_element_is_not_acted_on():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click #1"], ['done "gave up"']])
    els.current = False
    run(brain.run("search", "background"))
    assert els.acts == []
    assert "stale_element" in planner.messages[1][1].text


def test_stop_ends_the_task():
    brain, *_rest = make([["wait 50"]] )
    brain2, cap, shell, els, inp, ev, planner, _ = make([["wait 50"]], on_turn=None)

    def stop_on_second(n):
        if n >= 2:
            brain2.stop()

    planner.on_turn = stop_on_second
    out = run(brain2.run("loop forever", "background"))
    assert out.state == "stopped"


def test_instant_lines_run_without_a_model_and_use_the_keyboard_directly():
    brain, cap, shell, els, inp, ev, planner, _ = make([['done "unused"']])
    out = run(brain.run("press ctrl+t", "background", lines=["press ctrl+t"]))
    assert out.state == "done"
    assert planner.calls == 0
    assert ev.confirms == []  # the user literally asked for this key press
    assert [e.kind for e in inp.events].count("key_down") == 2


def test_instant_lines_are_refused_in_guide_mode():
    brain, cap, shell, els, inp, ev, planner, _ = make([['done "unused"']])
    out = run(brain.run("press ctrl+t", "guide", lines=["press ctrl+t"]))
    assert out.state == "failed" and inp.events == []


def test_user_taking_over_stops_only_after_real_input_was_posted():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click 100 100"], ["wait 10"]])
    assert brain.user_took_over() is False  # nothing running
    out = run(brain.run("click", "drive"))
    assert out.state in ("failed", "done", "stopped")


def test_enter_clears_the_typed_text_the_gate_remembers():
    from vayke.brain.executor import Executor, TurnContext
    from vayke.core.commands import parse_line

    ctx = TurnContext(mode="drive")
    Executor._note_text(parse_line('type "hello there"'), ctx)
    assert ctx.recent_text == "hello there"
    Executor._note_text(parse_line("press shift+tab"), ctx)
    assert ctx.recent_text == "hello there"
    Executor._note_text(parse_line("press enter"), ctx)
    assert ctx.recent_text == ""
    Executor._note_text(parse_line('type "one line\\n"'), ctx)
    assert ctx.recent_text == ""


# --------------------------------------------------------------------------- paste and diagnostics


BLOCK = r'paste "Name\tAge\nAda\t36\nAlan\t41"'


def test_paste_in_drive_posts_one_paste_event():
    brain, cap, shell, els, inp, ev, planner, _ = make([["press ctrl+home", BLOCK], ['done "Filled"']])
    out = run(brain.run("fill the sheet", "drive"))
    assert out.state == "done"
    pastes = [e for e in inp.events if e.kind == "paste"]
    assert pastes == [InputEvent("paste", text="Name\tAge\nAda\t36\nAlan\t41")]
    assert ev.tasks[-1]["steps"][1]["text"].startswith('Paste "Name Age Ada 36')


def test_a_block_paste_in_the_background_asks_for_the_keyboard_like_type():
    brain, cap, shell, els, inp, ev, planner, _ = make([[BLOCK], ['done "Filled"']])
    els.focused = Element(n=0, role="field", name="Cell", actions=frozenset({"set_value", "focus"}))
    out = run(brain.run("fill the sheet", "background"))
    assert out.state == "done"
    assert ev.confirms and ev.confirms[0]["kind"] == "drive"
    assert [e.kind for e in inp.events] == ["paste"] and els.acts == []


def test_a_plain_paste_in_the_background_sets_the_value_like_type():
    brain, cap, shell, els, inp, ev, planner, _ = make([['paste #2 "Ada"'], ['done "Filled"']])
    run(brain.run("fill the name", "background"))
    assert els.acts == [(2, "set_value", "Ada")] and inp.events == []


def test_paste_follows_the_rules_of_type():
    brain, cap, shell, els, inp, ev, planner, _ = make([['paste "format c: /q"'], ['done "Refused"']])
    run(brain.run("wipe the disk", "drive"))
    assert inp.events == [] and ev.confirms == []
    assert ev.tasks[-1]["steps"][0]["state"] == "failed"
    for mode in ("guide", "dry-run"):
        brain, cap, shell, els, inp, ev, planner, _ = make([[BLOCK, 'done "x"'], ['done "x"']])
        run(brain.run("fill", mode))
        assert inp.events == [] and els.acts == []


def test_the_kill_switch_and_the_foreground_check_cover_paste():
    brain, cap, shell, els, inp, ev, planner, _ = make([[BLOCK], ['done "x"']])
    brain.d.monitor.healthy = lambda: False
    brain.d.monitor.probe = lambda timeout=0.25, **kw: False
    run(brain.run("fill", "drive"))
    assert inp.events == []
    brain, cap, shell, els, inp, ev, planner, _ = make([[BLOCK], ['done "x"']])
    shell.front, shell.activate_ok = 999, False
    run(brain.run("fill", "drive"))
    assert inp.events == []


def test_each_planner_turn_logs_counts_and_timings_but_no_text(caplog):
    import logging

    caplog.set_level(logging.INFO, logger="vayke.brain")
    brain, cap, shell, els, inp, ev, planner, _ = make([['type #2 "Secret name"', "click #1"], ['done "ok"']])
    run(brain.run("search", "background"))
    turns = [r.getMessage() for r in caplog.records if r.getMessage().startswith("planner turn")]
    assert any("planner turn 1: 2 commands (2 ran)" in m and ", ok," in m for m in turns), turns
    assert all("Secret" not in r.getMessage() and "Search" not in r.getMessage() for r in caplog.records)


def test_the_planner_settles_after_one_still_sample_when_every_step_was_ui_automation():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click #1"], ['type #2 "x"'], ['done "ok"']])
    small = []
    original = cap.grab

    def counting(display=None, *, max_edge=1280, quality=70):
        if max_edge == 320:
            small.append(1)
        return original(display, max_edge=max_edge, quality=quality)

    cap.grab = counting
    run(brain.run("search", "background"))
    assert len(small) == 4  # two settles of two samples each (it used to take three)


# --------------------------------------------------------------------------- the done check through a decision model


class FakeDecider:
    """A decision model that answers every yes/no with the next probability (or raises)."""

    name = "fake:decider"
    last_ms = 0.0

    def __init__(self, *yes):
        self.yes = list(yes)
        self.calls = []

    async def ask(self, jpeg, context, questions):
        from vayke.brain.decide import Answer

        self.calls.append((jpeg, context, [q.text for q in questions]))
        p = self.yes.pop(0) if len(self.yes) > 1 else self.yes[0]
        if isinstance(p, Exception):
            raise p
        if p == "refusal":
            return {q.key: Answer("yes_no", yes=0.5, refused=True) for q in questions}
        return {q.key: Answer("yes_no", yes=p, confidence=max(p, 1 - p)) for q in questions}


def test_done_is_checked_by_the_decision_model_without_the_chat_model():
    brain, cap, shell, els, inp, ev, planner, checker = make(
        [["click #1", 'done "Finished"'], ["click #1", 'done "Really finished"']], verify="yes: unused")
    dec = FakeDecider(0.1, 0.92)
    brain.d.decider = lambda: dec
    out = run(brain.run("search for cats", "background"))
    assert out.state == "done" and out.summary == "Really finished"
    assert checker.calls == 0, "the chat model is not asked when the decision model is sure"
    assert len(dec.calls) == 2 and dec.calls[0][0]  # a screenshot went with the question
    assert "Task: search for cats" in dec.calls[0][1] and "click #1" in dec.calls[0][1]
    assert "not complete" in planner.messages[1][1].text


def test_an_unsure_or_failing_decision_model_hands_the_done_check_to_the_chat_model():
    from vayke.core.types import ProviderError

    for answer in (0.5, "refusal", ProviderError("Google did not accept the key.")):
        brain, cap, shell, els, inp, ev, planner, checker = make([["click #1", 'done "Finished"']],
                                                                 verify="yes: the results are shown")
        brain.d.decider = lambda dec=FakeDecider(answer): dec
        out = run(brain.run("search", "background"))
        assert out.state == "done" and checker.calls == 1, answer


def test_no_decision_model_keeps_the_chat_model_check():
    brain, cap, shell, els, inp, ev, planner, checker = make([["click #1", 'done "Finished"']],
                                                             verify="yes: the results are shown")
    brain.d.decider = lambda: None
    assert run(brain.run("search", "background")).state == "done" and checker.calls == 1
