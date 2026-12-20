"""The task loop and executor, driven by fakes: no screen, no input, no model."""
from __future__ import annotations

import asyncio

import pytest

from voxling.brain.loop import Brain, BrainDeps
from voxling.core.config import Settings
from voxling.core.safety import SafetyGate
from voxling.core.types import ActionResult, Display, Element, ElementTable, Frame, InputEvent, Usage, WindowInfo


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
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))


def make(turns, *, mode_settings=None, approve=True, verify=None, on_turn=None, skills=None):
    s = Settings()
    s.history_enabled = False
    s.settle_timeout_ms = 300
    s.verify_done = True  # the completion contract: a change nobody confirmed is never a plain done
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
                            make_provider=make_provider, fast_spec=lambda spec: "fast",
                            skills=skills if skills is not None else {}))  # no real skill module is imported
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


POWERSHELL_WINDOW = WindowInfo(hwnd=100, pid=1, app="powershell", title="Windows PowerShell", rect=(0, 0, 800, 600))


def test_destructive_text_is_denied_without_asking():
    brain, cap, shell, els, inp, ev, planner, _ = make([['type "format c: /q"'], ['done "Refused"']])
    shell.window = POWERSHELL_WINDOW  # typed into a shell, where Enter would run it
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
    from voxling.brain.executor import Executor, TurnContext
    from voxling.core.commands import parse_line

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
    shell.window = POWERSHELL_WINDOW
    run(brain.run("wipe the disk", "drive"))
    assert inp.events == [] and ev.confirms == []
    assert ev.tasks[-1]["steps"][0]["state"] == "failed"
    # the same text pasted into Notepad is only text: it goes in, without a question (20 Dec 2026)
    brain, cap, shell, els, inp, ev, planner, _ = make([['paste "format c: /q"'], ['done "Pasted"']])
    shell.window = WindowInfo(hwnd=100, pid=1, app="notepad", title="Untitled - Notepad", rect=(0, 0, 800, 600))
    run(brain.run("paste it in notepad", "drive"))
    assert [e.text for e in inp.events if e.kind == "paste"] == ["format c: /q"] and ev.confirms == []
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

    caplog.set_level(logging.INFO, logger="voxling.brain")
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
    # two settles of two samples each (it used to take three), plus one look just before the click on
    # a button, which may open something the next line must wait for
    assert len(small) == 5


# --------------------------------------------------------------------------- the done check through a decision model


class FakeDecider:
    """A decision model that answers every yes/no with the next probability (or raises)."""

    name = "fake:decider"
    last_ms = 0.0

    def __init__(self, *yes):
        self.yes = list(yes)
        self.calls = []

    async def ask(self, jpeg, context, questions):
        from voxling.brain.decide import Answer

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
    from voxling.core.types import ProviderError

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


def test_two_disputed_dones_still_end_the_task_as_failed():
    brain, cap, shell, els, inp, ev, planner, checker = make(
        [["click #1", 'done "Finished"'], ["click #1", 'done "Really finished"']], verify="unused")
    brain.d.decider = lambda dec=FakeDecider(0.1): dec
    out = run(brain.run("search", "background"))
    assert out.state == "failed" and planner.calls == 2


# --------------------------------------------------------------------------- planner speed


class SpecProviders:
    """One scripted provider per model spec, so a test can see which model planned each turn."""

    def __init__(self, scripts, refuse=None):
        self.scripts = scripts  # spec -> list of turns
        self.made: list[str] = []
        self.by_spec: dict[str, ScriptProvider] = {}
        self.refuse = refuse or {}  # spec -> ProviderError to raise on every stream

    def __call__(self, spec):
        self.made.append(spec)
        if spec not in self.by_spec:
            prov = ScriptProvider(self.scripts.get(spec, [['done "unused"']]))
            err = self.refuse.get(spec)
            if err is not None:
                async def refusing(messages, *, max_tokens=1200, effort="low", _e=err, _p=prov):
                    _p.calls += 1
                    raise _e
                    yield ""  # pragma: no cover
                prov.stream = refusing
            self.by_spec[spec] = prov
        return self.by_spec[spec]


def make_speed(scripts, *, speed="balanced", refuse=None, effort="low"):
    brain, cap, shell, els, inp, ev, _planner, _checker = make([['done "unused"']])
    brain.d.settings.planner_speed = speed
    brain.d.settings.effort = effort
    brain.d.settings.verify_done = False  # these are about which model plans; the done check is tested apart
    provs = SpecProviders(scripts, refuse)
    brain.d.fast_spec = lambda spec: "gemini:quick"
    seen_efforts: list[tuple[str, str]] = []  # (spec, effort) of every planner call, in order

    def wrap(spec):
        prov = provs(spec)
        if not getattr(prov, "_wrapped", False):
            inner = prov.stream

            async def stream(messages, *, max_tokens=1200, effort="low", _inner=inner, _spec=spec):
                seen_efforts.append((_spec, effort))
                async for d in _inner(messages, max_tokens=max_tokens, effort=effort):
                    yield d
            prov.stream, prov._wrapped = stream, True
        return prov

    brain.d.make_provider = wrap
    return brain, cap, shell, els, inp, ev, provs, seen_efforts


MAIN = "gemini:gemini-4-hydrogen"


def test_planner_profile_maps_each_speed_to_a_model_and_effort():
    from voxling.brain.providers import planner_profile

    s = Settings()
    assert planner_profile(MAIN, s, "fast") == ("gemini:gemini-3.5-flash-lite", "low")
    assert planner_profile(MAIN, s, "balanced") == (MAIN, "low")
    assert planner_profile(MAIN, s, "careful") == (MAIN, "medium")
    assert planner_profile(MAIN, s, "nonsense") == (MAIN, "low")  # the setting, then balanced
    s.effort = "high"
    assert planner_profile(MAIN, s, "balanced") == (MAIN, "high")
    assert planner_profile(MAIN, s, "careful") == (MAIN, "high")
    s.planner_speed = "fast"
    assert planner_profile(MAIN, s)[0] == "gemini:gemini-3.5-flash-lite"
    # a quick-check model of another service is never used to plan: the screen stays with the chosen one,
    # whose own fast model plans instead (fast_spec_for ignores the other service's model)
    s.fast_provider = "openai:gpt-6-luna"
    assert planner_profile(MAIN, s, "fast") == ("gemini:gemini-3.5-flash-lite", "low")
    assert planner_profile("groq:qwen/qwen3.8-27b", Settings(), "fast") == ("groq:qwen/qwen3.8-27b", "low")
    assert planner_profile("demo:", Settings(), "fast") == ("demo:", "low")


def test_simple_requests_are_told_apart_from_long_jobs():
    from voxling.brain.loop import simple_request

    assert simple_request("Type Sam into the name field and press Search.")
    assert simple_request("open notepad")
    assert not simple_request("Open Contacts and add Dana, then open Notepad and write a note.")
    assert not simple_request("Fill in the form. Then save it.")
    assert not simple_request("x" * 200)
    assert not simple_request("")


def test_fast_speed_plans_on_the_fast_model_at_low_effort():
    brain, cap, shell, els, inp, ev, provs, efforts = make_speed(
        {"gemini:quick": [['type #2 "Jev"', "click #1", 'done "Searched"']]}, speed="fast")
    out = run(brain.run("Fill in the search form for the Jev account, then press Search and wait.", "background"))
    assert out.state == "done"
    assert efforts == [("gemini:quick", "low")]
    assert MAIN not in provs.made


def test_balanced_plans_a_long_job_on_the_main_model_and_a_simple_one_on_the_fast_model():
    long_job = "Open Contacts and add Dana Reyes, then open Notepad and write that she was added."
    brain, *_rest, provs, efforts = make_speed({MAIN: [['done "ok"']]})
    run(brain.run(long_job, "background"))
    assert efforts == [(MAIN, "low")]
    brain, *_rest, provs, efforts = make_speed({"gemini:quick": [['done "ok"']]})
    run(brain.run("press search", "background"))
    assert efforts == [("gemini:quick", "low")]
    brain, *_rest, provs, efforts = make_speed({MAIN: [['done "ok"']]}, speed="careful")
    run(brain.run("press search", "background"))
    assert efforts == [(MAIN, "medium")]


def test_the_main_model_takes_over_when_the_fast_model_gets_a_step_wrong():
    brain, cap, shell, els, inp, ev, provs, efforts = make_speed(
        {"gemini:quick": [["click #99"]], MAIN: [["click #1", 'done "Searched"']]}, speed="fast")
    out = run(brain.run("search", "background"))
    assert out.state == "done"
    assert [spec for spec, _ in efforts] == ["gemini:quick", MAIN]
    assert "no_element" in provs.by_spec[MAIN].messages[0][1].text  # the main model sees what went wrong


def test_a_rate_limited_main_model_hands_the_turn_to_the_fast_model():
    from voxling.core.types import ProviderError

    limited = ProviderError("Gemini is rate limiting requests.", status=429, retryable=True)
    brain, cap, shell, els, inp, ev, provs, efforts = make_speed(
        {"gemini:quick": [["click #1", 'done "Searched"']]}, refuse={MAIN: limited})
    out = run(brain.run("Find the Jev account, then press Search and wait for the results.", "background"))
    assert out.state == "done", out.summary
    assert els.acts == [(1, "invoke", "")]
    assert provs.by_spec[MAIN].calls == 1 and [s for s, _ in efforts] == [MAIN, "gemini:quick"]


def test_a_refusal_after_the_switch_still_fails_the_task_with_its_message():
    from voxling.core.types import ProviderError

    brain, cap, shell, els, inp, ev, provs, efforts = make_speed(
        {}, refuse={MAIN: ProviderError("Gemini is rate limiting requests.", status=429, retryable=True),
                    "gemini:quick": ProviderError("Gemini is having trouble right now (503).", status=503)})
    out = run(brain.run("Find the Jev account, then press Search and wait for the results.", "background"))
    assert out.state == "failed" and "503" in out.summary
    assert ev.notices


# --------------------------------------------------------------------------- fewer turns, less waiting


def test_done_right_after_the_steps_is_checked_without_another_planner_turn():
    brain, cap, shell, els, inp, ev, planner, checker = make([['type #2 "Jev"', "click #1", 'done "Searched"']],
                                                             verify="unused")
    dec = FakeDecider(0.95)
    brain.d.decider = lambda: dec
    out = run(brain.run("search for Jev", "background"))
    assert out.state == "done" and planner.calls == 1 and len(dec.calls) == 1 and checker.calls == 0


def test_a_done_with_no_steps_is_checked_without_waiting_for_the_screen_to_settle():
    brain, cap, shell, els, inp, ev, planner, checker = make([["click #1"], ['done "Searched"']], verify="unused")
    brain.d.decider = lambda dec=FakeDecider(0.95): dec
    small = []
    original = cap.grab

    def counting(display=None, *, max_edge=1280, quality=70):
        if max_edge == 320:
            small.append(1)
        return original(display, max_edge=max_edge, quality=quality)

    cap.grab = counting
    assert run(brain.run("search", "background")).state == "done"
    assert len(small) == 3  # the look before the click, one settle of two samples, nothing before the check


def test_a_line_after_a_key_that_opened_a_dialog_is_not_run_blind():
    brain, cap, shell, els, inp, ev, planner, _ = make([["press ctrl+s", 'type "report.txt"'], ['done "ok"']],
                                                     mode_settings={"drive_fallback": "always", "drive_allowed": True})
    original_post = inp.post

    def post_and_open(events):
        original_post(events)
        if any(e.kind == "key_down" and e.key == "s" for e in events):
            cap.level = 200  # the Save As dialog appeared

    inp.post = post_and_open
    out = run(brain.run("save it as report.txt", "drive"))
    assert out.state == "done"
    assert [s["state"] for s in ev.tasks[-1]["steps"]] == ["ok", "skipped"]
    assert not any(e.kind == "text" for e in inp.events)
    assert "not run" in planner.messages[1][1].text


def test_lines_after_an_opener_that_opened_nothing_still_run():
    brain, cap, shell, els, inp, ev, planner, _ = make([["press ctrl+s", 'type "x"'], ['done "ok"']],
                                                     mode_settings={"drive_fallback": "always", "drive_allowed": True})
    out = run(brain.run("save", "drive"))
    assert out.state == "done"
    assert [s["state"] for s in ev.tasks[-1]["steps"]] == ["ok", "ok"]


def test_after_open_the_settle_waits_for_the_new_window():
    import threading
    import time as _time

    brain, cap, shell, els, inp, ev, planner, _ = make([['open "notepad"'], ['done "Opened"']])
    notepad = WindowInfo(hwnd=200, pid=2, app="notepad", title="Untitled - Notepad", rect=(0, 0, 800, 600))
    real_open = shell.open

    def slow_open(target, *, activate=True):
        def appear():
            _time.sleep(0.6)  # the app takes a moment to start
            shell.window, shell.front = notepad, 200
            cap.level = 120
        threading.Thread(target=appear, daemon=True).start()
        return real_open(target, activate=activate)

    shell.open = slow_open
    out = run(brain.run("open notepad", "background"))
    assert out.state == "done" and planner.calls == 2
    assert "Notepad" in planner.messages[1][1].text  # the second turn saw the new window, not the old one


def test_the_next_observation_is_read_while_the_settle_finishes_and_an_unchanged_screen_is_not_read_again():
    brain, cap, shell, els, inp, ev, planner, _ = make([["press ctrl+t"], ["click #99"], ['done "ok"']],
                                                     mode_settings={"drive_fallback": "always", "drive_allowed": True})
    snaps = []
    original = els.snapshot

    def counting(frame, hwnd=None, *, limit=160):
        snaps.append(frame.seq)
        return original(frame, hwnd, limit=limit)

    els.snapshot = counting
    out = run(brain.run("new tab", "background"))
    assert out.state == "done" and planner.calls == 3
    # turn 1 reads the screen; turn 2's read happens during the settle after ctrl+t; turn 3 follows a
    # step that failed and changed nothing, so the same screen is used again
    assert len(snaps) == 2


def test_each_turn_logs_where_its_time_went(caplog):
    import logging

    caplog.set_level(logging.INFO, logger="voxling.brain")
    brain, cap, shell, els, inp, ev, planner, _ = make([['type #2 "Secret name"', "click #1"], ['done "ok"']])
    run(brain.run("search", "background"))
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("planner turn")]
    assert len(lines) == 2, lines  # one line per turn
    first = lines[0]
    for part in ("observe ", "first line ", "reply ", "steps ", "settle ", "gemini-4-hydrogen at low effort"):
        assert part in first, first
    assert all("Secret" not in m for m in lines)


# --------------------------------------------------------------------------- background skills (do lines)


def skilled(turns, **kw):
    from tests.test_skills_runner import Calls, make_registry

    calls = Calls()
    return calls, make(turns, skills=make_registry(calls), **kw)


def test_a_do_line_runs_a_skill_and_its_result_reaches_the_next_turn():
    calls, (brain, cap, shell, els, inp, ev, planner, checker) = skilled(
        [['do files.echo {"text": "hi", "n": 4}'], ['done "Echoed it."']], verify="no: nothing on screen")
    out = run(brain.run("echo hi", "background"))
    assert out.state == "done" and out.summary == "Echoed it."
    assert calls.ran == [{"text": "hi", "n": 4}] and els.acts == [] and inp.events == []
    assert checker.calls == 0, "a job done by skills alone is not checked against the screen"
    system, second = planner.messages[0][0].text, planner.messages[1][1].text
    assert "Background skills" in system and "files.echo(text, n?:int" in system
    assert "Never use the Run dialog, Command Prompt or PowerShell windows" in system
    assert 'do skill.name {"arg": "value"}' in system
    assert '1. do files.echo {"text":"hi","n":4} -> ok (skill)' in second
    assert 'result: {"ok":true,"summary":"Echoed 2 characters.","data":{"n":4}}' in second
    steps = ev.tasks[-1]["steps"]
    assert steps[0]["text"] == "Echo 'hi'" and steps[0]["state"] == "ok"


def test_a_do_line_whose_skill_wants_a_yes_asks_through_the_pill():
    calls, (brain, *_, ev, planner, _) = skilled([['do files.remove {"path": "a.txt"}'], ['done "Stopped."']],
                                                 approve=False)
    run(brain.run("delete a.txt", "background"))
    assert calls.ran == [] and len(ev.confirms) == 1
    req = ev.confirms[0]
    assert req["kind"] == "delete" and req["title"] == "Move a file to the Recycle Bin"
    assert req["detail"] == "This deletes a file."
    assert "FAILED [cancelled]: You did not allow this step." in planner.messages[1][1].text

    calls, (brain, *_, ev, planner, _) = skilled([['do files.remove {"path": "a.txt"}', 'done "Deleted."']])
    out = run(brain.run("delete a.txt", "background"))
    assert out.state == "done" and calls.ran == [{"path": "a.txt"}] and len(ev.confirms) == 1


def test_do_lines_follow_practice_and_show_me_how():
    calls, (brain, *_, ev, planner, _) = skilled([['do files.remove {"path": "a.txt"}', 'done "Practised."']])
    out = run(brain.run("delete a.txt", "dry-run"))
    assert out.state == "done" and calls.ran == [] and ev.confirms == []
    calls, (brain, *_, ev, planner, _) = skilled([['do files.echo {"text": "x"}'], ['done "Explained."']])
    run(brain.run("echo", "guide"))
    assert calls.ran == [] and "FAILED [refused]" in planner.messages[1][1].text
    assert "Show me how" in planner.messages[1][1].text


def test_a_bad_do_line_is_reported_back_and_hands_over_like_any_mistake():
    calls, (brain, *_, ev, planner, _) = skilled(
        [['do files.wipe {"path": "a"}'], ['do files.echo {"text": 5}'], ["do files.echo {text: 1}"], ['done "x"']])
    run(brain.run("wipe a", "background"))
    texts = [m[1].text for m in planner.messages]
    assert "FAILED [bad_command]" in texts[1] and 'There is no skill called \\"files.wipe\\"' in texts[1]
    assert "args.text must be text" in texts[2]
    assert "not valid JSON" in texts[3]
    assert calls.ran == []


def test_skills_turned_off_leave_the_prompt_without_them_and_refuse_do_lines():
    calls, (brain, *_, ev, planner, _) = skilled([['do files.echo {"text": "x"}'], ['done "x"']],
                                                 mode_settings={"skills_enabled": False})
    run(brain.run("echo", "background"))
    assert "Background skills" not in planner.messages[0][0].text and calls.ran == []
    assert "turned off in Settings > Safety" in planner.messages[1][1].text


def test_an_instant_do_line_runs_without_a_model():
    calls, (brain, *_, ev, planner, _) = skilled([["done"]])
    out = run(brain.run("echo", "background", lines=['do files.echo {"text": "now"}']))
    assert out.state == "done" and calls.ran == [{"text": "now"}] and planner.calls == 0


# --------------------------------------------------------------------------- second audit: the task loop


class CutProvider(ScriptProvider):
    """Plays its lines with no newline after the last one, then reports ``reason`` as the stop reason."""

    def __init__(self, turns, reason):
        super().__init__(turns)
        self.reason = reason
        self.last_stop_reason = ""

    async def stream(self, messages, *, max_tokens=1200, effort="low"):
        self.last_stop_reason = ""
        i = min(self.calls, len(self.turns) - 1)
        self.calls += 1
        self.messages.append(messages)
        yield "\n".join(self.turns[i])
        self.last_stop_reason = self.reason


@pytest.mark.parametrize("reason,runs", [("end", True), ("", False), ("filter", False), ("length", False),
                                         ("error", False)])
def test_the_last_unfinished_line_runs_only_when_the_reply_really_ended(reason, runs):
    brain, cap, shell, els, inp, ev, planner, _ = make([['done "x"']])
    cut = CutProvider([['type #2 "Jev"', "click #1"], ['done "ok"']], reason)
    brain.d.make_provider = lambda spec: cut
    run(brain.run("search for Jev", "background"))
    assert ((1, "invoke", "") in els.acts) is runs, els.acts
    assert els.acts[0] == (2, "set_value", "Jev")  # a finished line always runs


def test_a_switch_to_practice_mid_task_is_not_checked_against_the_screen():
    brain, cap, shell, els, inp, ev, planner, checker = make(
        [["click 100 100"], ["click 100 100", 'done "Planned"']], verify="no: nothing changed",
        mode_settings={"drive_allowed": True, "mode": "drive"})

    def switch(n):
        if n == 2:
            brain.d.settings.mode = "dry-run"  # the user picks Practice while the second reply arrives

    planner.on_turn = switch
    out = run(brain.run("click it", "drive"))
    assert out.state == "done" and out.summary == "Planned"
    assert checker.calls == 0, "a rehearsal was checked against the screen with the old mode"
    assert sum(1 for e in inp.events if e.kind == "mouse_down") == 1  # the second click was only rehearsed
    assert ev.tasks[-1]["mode"] == "dry-run"


def test_a_switch_from_the_mouse_to_the_background_applies_from_the_next_turn():
    brain, cap, shell, els, inp, ev, planner, _ = make(
        [["click 100 100"], ["press ctrl+t"], ['done "ok"']], approve=False,
        mode_settings={"drive_allowed": True, "mode": "drive"})

    def switch(n):
        if n == 1:
            brain.d.settings.mode = "background"

    planner.on_turn = switch
    run(brain.run("open a tab", "drive"))
    assert not any(e.kind == "key_down" for e in inp.events), "the key was pressed after the switch"
    assert [c["kind"] for c in ev.confirms] == ["drive"]  # it asked for the keyboard, as Background does
    assert "Mode: Background" in planner.messages[1][0].text


def test_a_switch_to_more_waits_for_the_next_task():
    brain, cap, shell, els, inp, ev, planner, _ = make(
        [['click #1', 'done "x"'], ['done "x"']], mode_settings={"drive_allowed": True, "mode": "dry-run"})
    planner.on_turn = lambda n: setattr(brain.d.settings, "mode", "drive")
    run(brain.run("search", "dry-run"))
    assert inp.events == [] and els.acts == []


class Endless(ScriptProvider):
    """A reply that never finishes: an empty piece now and then, until the task is stopped."""

    def __init__(self):
        super().__init__([[]])
        self.started = asyncio.Event()

    async def stream(self, messages, *, max_tokens=1200, effort="low"):
        self.calls += 1
        self.started.set()
        while True:
            await asyncio.sleep(0.01)
            yield ""


def test_stop_reaches_every_run_even_when_two_overlap():
    async def main():
        brain, *_rest = make([['done "x"']])
        a, b = Endless(), Endless()
        providers = iter([a, b])
        brain.d.make_provider = lambda spec: next(providers)
        first = asyncio.ensure_future(brain.run("first", "background"))
        await asyncio.wait_for(a.started.wait(), 2)
        second = asyncio.ensure_future(brain.run("second", "background"))  # e.g. a conversation's job
        await asyncio.wait_for(b.started.wait(), 2)
        brain.stop()  # Esc twice
        outs = await asyncio.wait_for(asyncio.gather(first, second), 2)
        assert [o.state for o in outs] == ["stopped", "stopped"]
        assert brain._runs == []

    run(main())


def test_practice_stops_on_a_key_or_click_but_not_on_a_pointer_move(monkeypatch):
    import voxling.brain.loop as loop_mod

    async def main():
        brain, *_rest = make([['done "x"']])
        endless = Endless()
        brain.d.make_provider = lambda spec: endless
        task = asyncio.ensure_future(brain.run("practice", "dry-run"))
        await asyncio.wait_for(endless.started.wait(), 2)
        assert brain.user_took_over("key") is False  # the key that sent the request may still arrive
        monkeypatch.setattr(loop_mod, "DRY_RUN_ARM_S", 0.0)
        assert brain.user_took_over("mouse_move") is False and brain.user_took_over("wheel") is False
        assert brain.user_took_over("") is False  # the conversation's call: only real input counts
        assert brain.user_took_over("key") is True
        out = await asyncio.wait_for(task, 2)
        assert out.state == "stopped"

    run(main())


class ClickThenEndless(Endless):
    """Clicks in its first reply; the second reply never finishes."""

    async def stream(self, messages, *, max_tokens=1200, effort="low"):
        if self.calls == 0:
            self.calls += 1
            yield "click 100 100\n"
            return
        async for piece in super().stream(messages, max_tokens=max_tokens, effort=effort):
            yield piece


def test_a_driving_task_stops_on_any_input_once_it_posted():
    async def main():
        brain, cap, shell, els, inp, ev, planner, _ = make([['done "x"']], mode_settings={"drive_allowed": True})
        provider = ClickThenEndless()
        brain.d.make_provider = lambda spec: provider
        task = asyncio.ensure_future(brain.run("click", "drive"))
        await asyncio.wait_for(provider.started.wait(), 3)
        assert inp.events  # the click was posted
        assert brain.user_took_over("mouse_move") is True
        out = await asyncio.wait_for(task, 2)
        assert out.state == "stopped"

    run(main())


def test_a_cancelled_settle_leaves_no_screen_read_running():
    import time

    async def main():
        brain, cap, *_rest = make([['done "x"']])
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def slow_observe():
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        def slow_sample(like):
            if started.is_set():
                time.sleep(0.3)  # the settle is still sampling the screen when it is cancelled
            return cap.grab(max_edge=320)

        brain._observe = slow_observe
        brain._grab_small = slow_sample
        brain.d.settings.settle_timeout_ms = 5000  # the settle is still sampling, not out of time
        frame = cap.grab()
        settle = asyncio.ensure_future(brain._settle(frame, prefetch=True))
        await asyncio.wait_for(started.wait(), 2)
        settle.cancel()  # Esc twice while the next screenshot is being read
        with pytest.raises(asyncio.CancelledError):
            await settle
        await asyncio.wait_for(cancelled.wait(), 1)

    run(main())


def _password_field():
    return Element(n=0, role="field", name="Password", secure=True, focused=True,
                   actions=frozenset({"set_value", "focus"}))


def test_a_password_in_the_request_is_scrubbed_from_the_run_file_once_it_is_typed():
    from voxling.brain.history import read_run
    from voxling.core.config import runs_dir
    from voxling.core.redact import forget_secrets

    try:
        brain, cap, shell, els, inp, ev, planner, _ = make(
            [['type "hunter2secret"'], ['done "Signed in"']],
            mode_settings={"history_enabled": True, "drive_allowed": True})
        els.focused = _password_field()
        out = run(brain.run("sign in with hunter2secret", "drive"))
        assert out.state == "done"
        files = list(runs_dir().glob("*.jsonl"))
        assert len(files) == 1
        rows = read_run(files[0])
        assert rows[0]["kind"] == "start" and "[redacted]" in rows[0]["title"]
        assert "hunter2secret" not in files[0].read_text(encoding="utf-8")
        assert rows[-1]["kind"] == "end"
    finally:
        forget_secrets()


def test_an_instant_line_typed_into_a_password_field_is_hidden_from_the_steps():
    brain, cap, shell, els, inp, ev, planner, _ = make([['done "unused"']], mode_settings={"drive_allowed": True})
    els.focused = _password_field()
    run(brain.run('type "abc12"', "drive", lines=['type "abc12"']))
    step = ev.tasks[-1]["steps"][0]
    assert step["text"] == "Type into the password field"
    assert "abc12" not in str(ev.tasks[-1]["steps"])


def test_a_paste_into_a_password_field_is_typed_and_never_goes_through_the_clipboard():
    from voxling.core.redact import forget_secrets

    try:
        # an instant line, into the focused password field
        brain, cap, shell, els, inp, ev, planner, _ = make([['done "unused"']], mode_settings={"drive_allowed": True})
        els.focused = _password_field()
        out = run(brain.run('paste "hunter2secret"', "drive", lines=['paste "hunter2secret"']))
        assert out.state == "done"
        assert not any(e.kind == "paste" for e in inp.events) and any(e.kind == "text" for e in inp.events)
        # a planned line, into a password field the element list shows as focused
        brain, cap, shell, els, inp, ev, planner, _ = make(
            [['paste "hunter2secret"'], ['done "Signed in"']], mode_settings={"drive_allowed": True})
        secure = _password_field()
        els.snapshot = lambda frame, hwnd=None, *, limit=160: ElementTable(
            elements=_elements() + [Element(n=5, role="field", name="Password", secure=True, focused=True,
                                            rect=(50, 150, 140, 30), screen_rect=(50, 150, 140, 30),
                                            actions=frozenset({"set_value", "focus"}))],
            window=None, frame_seq=frame.seq)
        els.focused = secure
        run(brain.run("sign in", "drive"))
        assert not any(e.kind == "paste" for e in inp.events) and any(e.kind == "text" for e in inp.events)
        # a paste anywhere else still goes through the clipboard
        brain, cap, shell, els, inp, ev, planner, _ = make([['done "unused"']], mode_settings={"drive_allowed": True})
        run(brain.run('paste "hello"', "drive", lines=['paste "hello"']))
        assert any(e.kind == "paste" for e in inp.events)
    finally:
        forget_secrets()
