"""Round 2 audit, live conversation layer: each test reproduces one finding (H5, H6, H10, section 4).

Stand-ins only: a scripted fake Realtime service, fake executors and deciders. Nothing here opens a
window, moves the mouse, plays audio or reaches the network.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

pytest.importorskip("websockets")

from tests.test_live_openai import (  # noqa: E402
    TOOLS,
    FakeService,
    FakeSocket,
    Recorder,
    _fast,  # noqa: F401  (autouse fixture: quick backoff, a private VOXLING_HOME)
    backend,
    call,
    response,
    run,
    said,
    until,
)


# --------------------------------------------------------------------------- H5: OpenAI Realtime tool calls


def _outputs(ws: FakeSocket) -> list[dict[str, Any]]:
    return [i for i in ws.items() if i["type"] == "function_call_output"]


def test_h5_a_call_cut_off_by_barge_in_never_runs_and_the_model_is_told():
    """``{"on": tr`` cut off by the user talking must not become ``camera({})`` (camera off)."""
    async def main() -> tuple[FakeService, Recorder]:
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", TOOLS)
        await be.send_text("turn the camera on")
        await until(lambda: "response.create" in svc.ws.types())
        svc.ws.push({"type": "response.created", "response": {"id": "r1", "status": "in_progress"}},
                    {"type": "input_audio_buffer.speech_started", "item_id": "u2"},
                    {"type": "response.output_item.done", "response_id": "r1",
                     "item": {"type": "function_call", "call_id": "c1", "name": "camera", "status": "incomplete",
                              "arguments": '{"on": tr'}},
                    {"type": "response.done", "response": {"id": "r1", "status": "cancelled"}})
        await rec.wait(lambda r: "turn_complete" in r.kinds())
        await until(lambda: _outputs(svc.ws))
        await asyncio.sleep(0.03)
        await be.close()
        return svc, rec

    svc, rec = run(main())
    assert not rec.of("tool_call")
    out = _outputs(svc.ws)
    assert [o["call_id"] for o in out] == ["c1"]
    assert "not run" in json.loads(out[0]["output"])["error"]
    assert svc.ws.types().count("response.create") == 1  # the user is talking: no answer of its own


def test_h5_an_incomplete_call_with_whole_arguments_still_never_runs():
    async def main() -> Recorder:
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", TOOLS)
        svc.ws.push({"type": "response.created", "response": {"id": "r1", "status": "in_progress"}},
                    {"type": "response.output_item.done", "response_id": "r1",
                     "item": {"type": "function_call", "call_id": "c1", "name": "act", "status": "incomplete",
                              "arguments": '{"command": "delete"}'}},
                    {"type": "response.done", "response": {"id": "r1", "status": "cancelled"}})
        await rec.wait(lambda r: "turn_complete" in r.kinds())
        await be.close()
        return rec

    assert not run(main()).of("tool_call")


@pytest.mark.parametrize("arguments", ['{"on": tr', "[1, 2]", '"on"', "null"])
def test_h5_unparsable_arguments_never_run_and_the_model_may_try_again(arguments):
    async def main() -> tuple[FakeService, Recorder]:
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", TOOLS)
        bad = {"type": "response.function_call_arguments.done", "call_id": "c1", "name": "camera",
               "item_id": "fc_c1", "arguments": arguments}
        svc.ws.push(*response("r1", bad))
        await until(lambda: _outputs(svc.ws) and "response.create" in svc.ws.types())
        await be.close()
        return svc, rec

    svc, rec = run(main())
    assert not rec.of("tool_call")
    out = _outputs(svc.ws)
    assert [o["call_id"] for o in out] == ["c1"]
    assert "not run" in json.loads(out[0]["output"])["error"]
    assert svc.ws.types().index("conversation.item.create") < svc.ws.types().index("response.create")


def test_h5_a_whole_call_still_runs_once():
    async def main() -> Recorder:
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", TOOLS)
        svc.ws.push(*response("r1", call("c1", "act", {"command": "a"}),
                              {"type": "response.output_item.done",
                               "item": {"type": "function_call", "call_id": "c1", "name": "act",
                                        "status": "completed", "arguments": '{"command": "a"}'}}))
        await rec.wait(lambda r: r.of("tool_call"))
        await asyncio.sleep(0.03)
        await be.close()
        return rec

    calls = run(main()).of("tool_call")
    assert [(c.call_id, c.args) for c in calls] == [("c1", {"command": "a"})]


# --------------------------------------------------------------------------- f8e8d15: renewal note, failed responses


class _NoteFails(FakeSocket):
    """Drops the connection when the renewal note is sent: a second reconnect in a row."""

    async def send(self, text: str) -> None:
        if "connection was renewed" in text:
            self.drop(1011, "gone")
            raise ConnectionError("gone")
        await super().send(text)


class _TwoDrops(FakeService):
    async def connect(self, url: str, **kw: Any) -> FakeSocket:
        ws = await super().connect(url, **kw)
        if self.attempts == 2:
            bad = _NoteFails(self)
            bad.inbox = ws.inbox
            self.sockets[-1] = bad
            return bad
        return ws


def test_the_renewal_note_never_makes_the_model_speak_after_two_reconnects():
    async def main() -> _TwoDrops:
        svc = _TwoDrops()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", TOOLS)
        svc.ws.push(*response("r1", said("Hello there.")))
        await rec.wait(lambda r: "turn_complete" in r.kinds())
        svc.ws.drop(1011, "gone")
        await rec.wait(lambda r: r.kinds().count("ready") == 3)
        await until(lambda: svc.attempts == 3 and svc.ws.items())
        await asyncio.sleep(0.05)
        await be.close()
        return svc

    svc = run(main())
    third = svc.sockets[-1]
    texts = [i["content"][0]["text"] for i in third.items()]
    assert len(texts) == 1 and texts[0].startswith("[Voxling] The connection was renewed")
    assert "response.create" not in third.types()


def test_a_response_that_failed_for_renewal_asks_for_no_new_response():
    async def main() -> FakeService:
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", TOOLS)
        first = svc.ws
        created, done = response("r1", status="failed",
                                 error={"type": "invalid_request_error", "code": "session_expired",
                                        "message": "Your session hit the maximum duration of 60 minutes."})
        # the user speaks while r1 runs, so a response is wanted when r1 ends
        first.push(created, {"type": "input_audio_buffer.committed", "item_id": "u1"},
                   {"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1",
                    "transcript": "and then?"})
        await until(lambda: be._want_response and be._response_active)
        first.push(done)
        await rec.wait(lambda r: r.kinds().count("ready") == 2)
        await until(lambda: "response.create" in svc.ws.types())
        await be.close()
        return svc

    svc = run(main())
    assert svc.attempts == 2
    assert "response.create" not in svc.sockets[0].types()  # not into the session that is ending
    assert svc.sockets[-1].types().count("response.create") == 1  # the user's turn is answered once, after


def test_a_fatal_failed_response_asks_for_no_new_response():
    async def main() -> FakeService:
        svc = FakeService()
        be = backend(svc)
        rec = Recorder(be)
        await be.connect("", TOOLS)
        created, done = response("r1", status="failed",
                                 error={"type": "invalid_request_error", "code": "insufficient_quota",
                                        "message": "You exceeded your current quota."})
        svc.ws.push(created, {"type": "input_audio_buffer.committed", "item_id": "u1"})
        await until(lambda: be._want_response and be._response_active)
        svc.ws.push(done)
        await rec.wait(lambda r: "closed" in r.kinds())
        return svc

    svc = run(main())
    assert "response.create" not in svc.ws.types()


# --------------------------------------------------------------------------- H6: LiveTools confirmations and lock

from tests.test_live_session import call_tool as _call_tool  # noqa: E402
from tests.test_live_session import make as _make  # noqa: E402
from tests.test_live_session import until as _until  # noqa: E402
from tests.test_live_tools import TableElements, el  # noqa: E402


class _FrontOnly(TableElements):
    """The focused control can be read only once its window is in front (as with UI Automation)."""

    shell: Any = None

    def focused_element(self, frame, hwnd):
        return self.focused if self.shell is not None and self.shell.front == hwnd else None


async def _started(elements, mode="background", **kw):
    h = _make(elements=elements, mode=mode, **kw)
    await h.session.start()
    if isinstance(elements, _FrontOnly):
        elements.shell = h.shell
    return h


def test_h6_a_password_typed_into_the_focused_field_never_titles_the_question():
    async def main():
        from voxling.core.redact import forget_secrets

        forget_secrets()
        els = TableElements([el(1, "field", "User"), el(2, "field", "Password", secure=True)])
        els.focused = el(2, "field", "Password", secure=True)
        h = await _started(els, mode="drive")
        h.shell.front = 5  # another window in front: the focus is read only after Voxling brings the target up
        out = await _call_tool(h, "act", call_id="a", lines=['type "hunter2-secret"'])
        await h.session.stop()
        return h, out

    h, out = run(main())
    assert h.ev.confirms and h.ev.confirms[-1]["title"] == "Type into the password field"
    assert "hunter2" not in json.dumps(out)
    assert "hunter2" not in json.dumps(h.ev.confirms)


def test_h6_a_second_question_while_a_step_resumes_is_answered_and_the_step_runs():
    async def main():
        els = _FrontOnly([el(1, "field", "User"), el(3, "button", "Send")])
        els.focused = el(3, "button", "Send")
        h = await _started(els)
        h.shell.front = 5
        out = await _call_tool(h, "act", call_id="a", lines=["press enter"])
        assert out["needs_confirmation"] and h.ev.confirms[-1]["kind"] == "drive"
        h.ev.click(True)  # yes to the mouse and keyboard
        await _until(lambda: len(h.ev.confirms) == 2 and h.ev.pill is not None and not h.ev.pill.done())
        assert h.ev.confirms[-1]["kind"] == "risk"  # Enter would press "Send": asked again
        h.ev.click(True)
        await _until(lambda: any(e.kind == "key_down" for e in h.inp.events))
        await _until(lambda: h.session.tools.pending is None)
        await h.session.stop()

    run(main())


def test_h6_a_no_to_the_second_question_stops_the_step():
    async def main():
        els = _FrontOnly([el(1, "field", "User"), el(3, "button", "Send")])
        els.focused = el(3, "button", "Send")
        h = await _started(els)
        h.shell.front = 5
        await _call_tool(h, "act", call_id="a", lines=["press enter"])
        h.ev.click(True)
        await _until(lambda: len(h.ev.confirms) == 2 and h.ev.pill is not None and not h.ev.pill.done())
        h.ev.click(False)
        await _until(lambda: h.session.tools.pending is None)
        await _until(lambda: any("did not allow" in t or "not done" in t.lower() or "It did not work" in t
                                 for t in h.backend.texts))
        assert not any(e.kind == "key_down" for e in h.inp.events)
        await h.session.stop()

    run(main())


def test_h6_a_step_stopped_while_its_question_is_raised_leaves_no_pill_or_waiting_step():
    async def main():
        h = _make()
        await h.session.start()
        real = h.ev.confirm

        async def confirm(request):
            h.session._stop_actions_now()  # Esc twice just as the question goes up
            return await real(request)

        h.ev.confirm = confirm
        h.backend.push(__import__("voxling.brain.live.fake", fromlist=["FakeLiveBackend"]).FakeLiveBackend.tool_call(
            "a", "act", lines=['click @"Send button"']))
        await _until(lambda: h.ev.confirms)
        await _until(lambda: h.session.tools.pending is None, timeout=2.0)
        await _until(lambda: h.ev.pill is None or h.ev.pill.done() or h.ev.pill_cancelled == 1, timeout=2.0)
        await h.session.stop()

    run(main())


def test_h6_a_stuck_call_hands_the_lock_on_in_order_and_never_lets_two_calls_run_at_once():
    async def main():
        h = _make()
        await h.session.start()
        tools = h.session.tools
        running: list[str] = []
        peak = [0]
        let_a_go = asyncio.Event()

        async def stuck():
            running.append("a")
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                await let_a_go.wait()  # it does not unwind (a hung Windows call)
                running.remove("a")
                raise

        def body(name: str, gate: asyncio.Event):
            async def go():
                running.append(name)
                peak[0] = max(peak[0], len([r for r in running if r != "a"]))
                await gate.wait()
                running.remove(name)
                return {"ok": True}
            return go

        a = asyncio.ensure_future(tools._locked(stuck, fresh=False))
        await _until(lambda: tools._holder is a)
        b_gate, c_gate = asyncio.Event(), asyncio.Event()
        b = asyncio.ensure_future(tools._locked(body("b", b_gate), fresh=False))  # waits for a
        await asyncio.sleep(0.01)
        a.cancel()
        await asyncio.sleep(0.01)
        tools._abandon(a)  # a is left behind
        c = asyncio.ensure_future(tools._locked(body("c", c_gate), fresh=False))
        await _until(lambda: "b" in running)  # b, which waited first, goes first
        assert "c" not in running
        let_a_go.set()  # the stuck call finally returns: it must not let anyone else in
        await asyncio.sleep(0.02)
        assert "c" not in running
        b_gate.set()
        await _until(lambda: "c" in running)
        c_gate.set()
        await asyncio.wait_for(asyncio.gather(b, c), 2)
        await asyncio.gather(a, return_exceptions=True)
        assert peak[0] == 1
        assert not tools.lock.locked()
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- H6.5: the generative decider


class _Chat:
    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.model = "fake"

    async def stream(self, messages, **kw):
        yield self.reply


def _ask(reply: str, questions):
    from voxling.brain.decide import GenerativeDecider

    return asyncio.run(GenerativeDecider(_Chat(reply)).ask(None, "", questions))


@pytest.mark.parametrize("said, yes", [("not sure", 0.5), ("nope", 0.5), ("no", 0.0), ("No.", 0.0),
                                       ("yes", 1.0), ("Yes, it is open", 1.0), ("unsure", 0.5),
                                       ("none of them", 0.5), ("yesterday", 0.5)])
def test_h6_a_yes_or_no_answer_is_read_by_its_first_word(said, yes):
    from voxling.brain.decide import Question

    out = _ask(f"done: {said}", [Question("done", "yes_no", "Is it done?")])
    assert out["done"].yes == yes


def test_h6_a_choice_answer_matches_the_whole_key():
    from voxling.brain.decide import Question

    q = Question("pick", "choice", "Which one?", options={f"e{i}": "" for i in range(1, 13)})
    assert _ask("pick: e10", [q])["pick"].choice == "e10"
    assert _ask("pick: e1", [q])["pick"].choice == "e1"
    assert _ask("pick: e1 (the Save button)", [q])["pick"].choice == "e1"
    assert _ask("pick: e13", [q])["pick"].choice is None
    assert _ask("pick: e", [q])["pick"].choice is None


# --------------------------------------------------------------------------- H10: Esc twice, then a new conversation


class _SlowClose(__import__("voxling.brain.live.fake", fromlist=["FakeLiveBackend"]).FakeLiveBackend):
    """A conversation whose ending takes a while (the service is slow to close)."""

    def __init__(self) -> None:
        super().__init__()
        self.closing = asyncio.Event()
        self.let_close = asyncio.Event()

    async def close(self) -> None:
        self.closing.set()
        await self.let_close.wait()
        await super().close()


def test_h10_an_old_conversation_ending_late_never_turns_off_a_new_one():
    from voxling.brain.live.fake import FakeLiveBackend, FakeMic, FakeSpeaker
    from tests.test_audit_fixes import make_controller

    async def main():
        c, rec = make_controller()
        old = _SlowClose()
        c._live_parts = lambda: (old, FakeMic(), FakeSpeaker(), None, None)
        await c._toggle_live()
        assert c.live_running()
        c._emergency_stop(True)  # Esc twice: "stop everything" ends the conversation too
        await asyncio.wait_for(old.closing.wait(), 2)
        new = FakeLiveBackend()
        c._live_parts = lambda: (new, FakeMic(), FakeSpeaker(), None, None)
        await c._toggle_live()  # the user starts a new conversation while the old one is still ending
        assert c.live_running() and new.connected
        mark = len(rec.live)
        old.let_close.set()
        await asyncio.sleep(0.1)
        try:
            assert c.live_running()
            assert "off" not in rec.live[mark:], rec.live[mark:]
        finally:
            await c._stop_live()
        assert rec.live[-1] == "off"

    run(main())


# --------------------------------------------------------------------------- section 4: 9ad09f3 regressions in session.py


def test_s4_only_a_check_that_saw_it_done_verifies_a_change():
    from voxling.brain.live.session import unverified_change

    assert not unverified_change(["look: ok.", "draw: ok. drawn"])  # the overlay changes nothing
    assert not unverified_change(["draw: ok. drawn"])
    assert unverified_change(["act: ok. done", "draw: ok. pointed"])
    assert unverified_change(["act: ok. done", "check: failed. The check model did not answer."])
    assert unverified_change(["act: ok. done", "check: ok. answered no: still blue"])
    assert unverified_change(["act: ok. done", "check: ok. answered unsure: blurry"])
    assert not unverified_change(["act: ok. done", "check: ok. answered yes: orange"])


def test_s4_the_screen_check_after_a_done_claim_holds_the_tools_lock_and_stops_on_esc_twice():
    from tests.test_live_session import LiveEvent, _DoneClaimDecider, say_line

    async def main():
        h = _make()
        judge = _DoneClaimDecider()
        h.deps.decider = lambda: judge
        entered, cancelled = asyncio.Event(), []
        lock_held = []

        async def call(name, args):
            return {"ok": True, "status": "done"}

        async def check(args):
            lock_held.append(h.session.tools.lock.locked())
            entered.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.append(True)
                raise
            return {"answer": "no", "why": ""}

        h.session.tools.call = call
        h.session.tools.check = check
        await h.session.start()
        await say_line(h, "Make the chart orange")
        await _call_tool(h, "act", call_id="a1")
        h.backend.push(LiveEvent("transcript_out", text="Done, it is orange.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await asyncio.wait_for(entered.wait(), 3)
        assert lock_held == [True]  # an act the model starts now waits for the look to finish
        h.session.stop_actions()  # Esc twice
        await _until(lambda: cancelled, timeout=2.0)
        await _until(lambda: not h.session._busy, timeout=2.0)
        assert not h.session.tools.lock.locked()
        await h.session.stop()

    run(main())


def test_s4_without_a_decision_model_the_chat_model_judges_a_done_claim():
    """decider "auto" with an OpenAI conversation has no decision model: the request check and the
    look at the screen after a "done" must still happen, with the chat model's own fast model."""
    from tests.test_live_session import LiveEvent, say_line

    async def main():
        h = _make()
        h.deps.decider = lambda: None  # what decision_backend gives for "auto" and a non-Gemini chat model
        asked = []

        class Chat:
            model = "fast"

            async def stream(self, messages, **kw):
                text = messages[-1].text
                asked.append(text)
                yield "unfinished: no\nclaims_done: yes"

            async def aclose(self):
                pass

        h.deps.make_provider = lambda spec: Chat()
        checks = []

        async def call(name, args):
            return {"ok": True, "status": "done"}

        async def check(args):
            checks.append(args)
            return {"answer": "no", "why": "The chart is still blue."}

        h.session.tools.call = call
        h.session.tools.check = check
        await h.session.start()
        await say_line(h, "Make the chart orange")
        await _call_tool(h, "act", call_id="a1")
        h.backend.push(LiveEvent("transcript_out", text="Done, it is orange.", final=True))
        h.backend.push(LiveEvent("turn_complete"))
        await _until(lambda: checks, timeout=3.0)
        assert asked and "Make the chart orange" in asked[0]
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- section 4: f8e8d15 regressions


def test_s4_the_users_input_wins_between_the_lines_of_one_act():
    async def main():
        h = _make(mode="drive")
        await h.session.start()
        tools = h.session.tools
        seen = []

        task = asyncio.ensure_future(_call_tool(h, "act", call_id="a", lines=["press a", "wait 400", "press b"]))
        await _until(lambda: any(e.kind == "key_down" for e in h.inp.events), timeout=3.0)
        await asyncio.sleep(0.05)  # now between the lines: the first key is in, the wait runs
        seen.append(tools.posted_input())
        took = h.session.user_took_over()  # the user grabs the mouse
        out = await asyncio.wait_for(task, 3)
        keys = [e.key for e in h.inp.events if e.kind == "key_down"]
        await h.session.stop()
        return seen, took, out, keys

    seen, took, out, keys = run(main())
    assert seen == [True] and took
    assert "b" not in keys, keys
    assert out["ok"] is False


# --------------------------------------------------------------------------- section 4: spoken answers and mode words


@pytest.mark.parametrize("line", ["Are you sure", "are you sure about that", "Is it okay", "do you confirm",
                                  "what do you mean ok", "why sure", "can you go ahead",
                                  "هل انت متاكد", "est-ce que c'est ok"])
def test_s4_a_question_without_a_question_mark_is_not_an_answer(line):
    from voxling.brain.live.tools import spoken_answer

    assert spoken_answer(line) is None


@pytest.mark.parametrize("line, want", [("yes", "yes"), ("Sure, go ahead", "yes"), ("ok do it", "yes"),
                                        ("no", "no"), ("yes, no wait", "no"), ("نعم", "yes")])
def test_s4_plain_answers_still_count(line, want):
    from voxling.brain.live.tools import spoken_answer

    assert spoken_answer(line) == want


@pytest.mark.parametrize("line", ["don't use my mouse", "do not use my mouse", "never use the mouse",
                                  "please don't use my mouse for this", "no practice", "لا تستخدم الماوس",
                                  "n'utilise pas ma souris", "no usa mi ratón", "gebruik mijn muis niet"])
def test_s4_a_mode_the_user_says_not_to_use_is_not_asked_for(line):
    from voxling.brain.live.tools import asks_for_mode

    assert not asks_for_mode(line, "drive")
    assert not asks_for_mode(line)


@pytest.mark.parametrize("line, target", [("use my mouse", "drive"), ("ok use my mouse now", "drive"),
                                          ("switch to practice", "dry-run"), ("do it in the background", "background"),
                                          ("استخدم الماوس", "drive")])
def test_s4_a_mode_the_user_asks_for_still_counts(line, target):
    from voxling.brain.live.tools import asks_for_mode

    assert asks_for_mode(line, target)


def test_s4_a_saved_conversation_names_the_engine_that_held_it(monkeypatch, tmp_path):
    from voxling.brain.live.openai_realtime import OpenAIRealtimeBackend
    from voxling.brain.memory import LiveHistory
    from voxling.core.config import Settings, runs_dir

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    s = Settings()
    s.memory_enabled = s.history_enabled = True
    hist = LiveHistory(s, engine="openai-realtime:gpt-realtime-2.1")
    hist.record("heard", "open the budget")
    hist.record("say", "It is open.")
    hist.save()
    rows = [json.loads(line) for f in runs_dir().glob("*.jsonl") for line in f.read_text("utf-8").splitlines()]
    assert rows[0]["kind"] == "start" and rows[0]["provider"] == "openai-realtime:gpt-realtime-2.1"

    h = _make()
    h.deps.backend.name = OpenAIRealtimeBackend(api_key="sk-test").name
    from voxling.brain.live.session import LiveSession

    assert LiveSession(h.deps)._history.engine == "openai-realtime:gpt-realtime-2.1"
