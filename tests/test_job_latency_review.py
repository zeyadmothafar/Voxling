"""What a review of the job-latency work found (24 Dec 2026), one section per finding.

The first is about consent: microphone audio kept during a drop goes out when the connection is back, and a "yes" in it
must never allow a step whose question the user had not heard.

All fakes: no model, no Google, no window, no microphone.
"""
from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from voxling.brain.live import job_worker, tools as live_tools
from voxling.brain.live.base import LiveEvent
from voxling.brain.live.tools import BRAIN_TASK, TOOL_SPECS
from voxling.skills.base import FunctionSkill, Risk, SkillResult
from tests import test_live_session as live
from tests.test_job_latency import _Keyed, _brain, _event_skill, _model, _sse, made, worker_with, yes_it_is
from tests.test_live_job_worker import ScriptModel, call
from tests.test_live_voice_behaviour import _usage, book  # noqa: F401 - the spending ledger of a test


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))


# --------------------------------------------------------------------------- 1: words kept from a drop and a question


def _risky(ran: list) -> dict:
    async def send(args, ctx):
        ran.append(dict(args))
        return SkillResult(True, "Sent it.")

    skill = FunctionSkill("mail.send", "Send the open email.", {"type": "object", "properties": {}}, send,
                          describe_fn=lambda a: "Send the email",
                          risk_fn=lambda a, ctx: Risk("confirm", "It sends an email.", "send"))
    return {skill.name: skill}


async def _asks_while_away(h, *, before_drop: bool = False):
    """The voice connection drops while a job runs here; one of its steps needs the user's yes. ``before_drop``: the
    question went up while the connection was still there (the user heard it), and the drop came after."""
    t = h.session.tools
    await live.say_line(h, "Draft the email to the team and send it")
    h.clock.advance(2.0)
    if before_drop:
        out = await h.session.run_step("skill", {"name": "mail.send", "args": "{}"})
        h.clock.advance(2.0)
        h.backend.push(LiveEvent("reconnecting"))
        await live.until(lambda: h.session._reconnecting)
    else:
        h.backend.push(LiveEvent("reconnecting"))
        await live.until(lambda: h.session._reconnecting)
        h.clock.advance(3.0)
        out = await h.session.run_step("skill", {"name": "mail.send", "args": "{}"})
    assert "needs_confirmation" in out and t.pending is not None
    return t


async def _back_with_kept_audio(h, seconds: float) -> None:
    h.backend.kept_s = seconds
    h.backend.push(LiveEvent("ready", fresh=True))
    await live.until(lambda: not h.session._reconnecting)


@pytest.mark.parametrize("activity", [False, True], ids=["only the words", "the service also reports speech"])
def test_a_yes_kept_from_a_drop_never_allows_a_step_asked_about_while_the_voice_was_away(activity):
    """The user said "okay" to the room while the connection was away. A job still running here asked "Send the email?"
    meanwhile. The kept audio goes out when the connection is back, is written out after the question went up, and the
    service may report speech for it then. It is no answer: they had not heard the question."""
    ran: list = []

    async def main():
        h = live.make(skills=_risky(ran))
        await h.session.start()
        t = await _asks_while_away(h)
        h.clock.advance(5.0)
        await _back_with_kept_audio(h, 8.0)
        h.clock.advance(0.5)
        if activity:
            h.backend.push(LiveEvent("activity", active=True))
            h.backend.push(LiveEvent("activity", active=False))
        await live.say_line(h, "yes")
        await asyncio.sleep(0.05)
        waiting = t.pending is not None and not t.pending.decision.done()
        still = t._still_waiting()
        # Their own yes, said once the question could be heard, is the answer.
        h.clock.advance(20.0)
        await live.say_line(h, "yes, send it")
        await live.until(lambda: bool(ran))
        await h.session.stop()
        return waiting, still

    waiting, still = live.run(main())
    assert waiting, "the kept yes must not answer the question"
    assert still is not None and still.get("waiting"), "and the question stays open for their answer"
    assert ran == [{}]


def test_several_lines_can_come_out_of_one_burst_of_kept_audio_and_none_of_them_answers():
    ran: list = []

    async def main():
        h = live.make(skills=_risky(ran))
        await h.session.start()
        t = await _asks_while_away(h)
        h.clock.advance(4.0)
        await _back_with_kept_audio(h, 6.0)
        for words in ("okay", "yes", "go ahead"):
            h.clock.advance(1.5)  # 4.5 s after the burst: still inside the time its lines can take (6 s + 3 s)
            await live.say_line(h, words)
            await asyncio.sleep(0.02)
        waiting = t.pending is not None and not t.pending.decision.done()
        await h.session.stop()
        return waiting

    assert live.run(main()) and not ran


def test_a_question_asked_before_the_drop_is_answered_by_a_yes_said_during_it():
    """They heard that question: the connection was there when it went up. Their yes, said while it was away and sent
    on afterwards, is their own answer to it."""
    ran: list = []

    async def main():
        h = live.make(skills=_risky(ran))
        await h.session.start()
        await _asks_while_away(h, before_drop=True)
        h.clock.advance(4.0)
        await _back_with_kept_audio(h, 4.0)
        h.clock.advance(0.5)
        await live.say_line(h, "yes")
        await live.until(lambda: bool(ran))
        await h.session.stop()

    live.run(main())
    assert ran == [{}]


def test_a_typed_yes_and_a_click_still_answer_while_kept_lines_may_come():
    ran: list = []

    async def main():
        h = live.make(skills=_risky(ran))
        await h.session.start()
        t = await _asks_while_away(h)
        h.clock.advance(4.0)
        await _back_with_kept_audio(h, 6.0)
        h.clock.advance(0.5)
        t.on_user_line("yes")  # typed: no microphone audio is behind it
        await live.until(lambda: bool(ran))
        await h.session.stop()

    live.run(main())
    assert ran == [{}]


def test_no_kept_audio_means_no_line_is_held_back():
    """A drop during which the microphone heard nothing that was kept (or a backend that keeps none) changes nothing."""
    ran: list = []

    async def main():
        h = live.make(skills=_risky(ran))
        await h.session.start()
        await _asks_while_away(h)
        h.clock.advance(4.0)
        await _back_with_kept_audio(h, 0.0)
        h.clock.advance(4.0)
        await live.say_line(h, "yes")
        await live.until(lambda: bool(ran))
        await h.session.stop()

    live.run(main())
    assert ran == [{}]


def test_the_backend_says_how_much_kept_audio_went_out_and_forgets_it_on_the_next_restore():
    from voxling.brain.live import gemini

    b = gemini.GeminiLiveBackend.__new__(gemini.GeminiLiveBackend)
    import collections

    b._away, b._away_bytes, b._out, b.kept_s = collections.deque(), 0, collections.deque(), 0.0
    b._keep_away(gemini._Out("kept_audio", "{}", gemini.INPUT_RATE * 2 * 3))
    b._send_away()
    assert b.kept_s == pytest.approx(3.0) and len(b._out) == 1
    b._send_away()  # the next time it comes back, nothing was kept
    assert b.kept_s == 0.0


def test_a_kept_yes_does_not_raise_the_spending_limit_asked_about_while_the_voice_was_away(book):
    """The same rule for the other question a spoken yes can answer: whether to raise this conversation's limit."""
    async def main():
        h = live.make(spend_limit_conversation=0.10)
        await h.session.start()
        s = h.session
        h.backend.push(LiveEvent("reconnecting"))
        await live.until(lambda: s._reconnecting)
        h.clock.advance(2.0)
        h.backend.push(_usage(0.12))  # what the turn before the drop cost: the limit is reached while it is away
        await live.until(lambda: s.usage.in_audio > 0)
        await s.tick()
        await live.until(lambda: s._limit_ask is not None)
        h.clock.advance(3.0)
        await _back_with_kept_audio(h, 5.0)
        h.clock.advance(0.5)
        await live.say_line(h, "yes")
        await asyncio.sleep(0.05)
        open_after_kept, raised_by_kept = s._limit_ask is not None, s._spend.raised
        h.clock.advance(15.0)
        await live.say_line(h, "yes")  # said once the question could be heard
        await live.until(lambda: s._limit_ask is None)
        raised = s._spend.raised
        await s.stop()
        return open_after_kept, raised_by_kept, raised

    open_after_kept, raised_by_kept, raised = live.run(main())
    assert open_after_kept and not raised_by_kept
    assert raised == pytest.approx(0.20)


# --------------------------------------------------------------------------- 2: words added while the quick end is checked


def _steps_into(ran: list, took: float = 0.02):
    async def step(name, args):
        ran.append(args.get("name") if name == "skill" else name)
        await asyncio.sleep(took)
        return made()

    return step


def test_words_that_join_the_job_while_the_named_steps_end_is_checked_are_done_not_dropped():
    """The event is made and read back; while Voxling asks whether that is the whole request, "and email it to Sam"
    joins the job (the voice is told that one answer covers both). The job must not end "done" on the event alone."""
    ran: list = []
    model = ScriptModel([[call("mail.draft", to="Sam")],
                         [call(job_worker.FINISH, ok=True, summary="Made the event and drafted the email.")]])

    async def main():
        worker = worker_with(model, _steps_into(ran), whole=yes_it_is(took=0.25))
        job = asyncio.ensure_future(worker.run("make an event called Standup", first=("cal.make", {"title": "Standup"})))
        await asyncio.sleep(0.12)  # the step is over, its end is being checked
        assert worker.add("and email it to Sam")
        return await job

    out = asyncio.run(main())
    assert ran == ["cal.make", "mail.draft"], "the added words are done"
    assert out.calls == 2 and out.state == "done"
    assert "email it to Sam" in json.dumps(model.seen[0]), "the worker's model is told what was added"
    assert "already run one step" in json.dumps(model.seen[0]), "and that the event is made"


def test_a_job_stopped_while_the_named_steps_end_is_checked_ends_stopped():
    ran: list = []
    stop = {"now": False}

    async def main():
        worker = worker_with(ScriptModel([]), _steps_into(ran), whole=yes_it_is(took=0.25))
        worker.should_stop = lambda: stop["now"]
        job = asyncio.ensure_future(worker.run("make an event called Standup", first=("cal.make", {"title": "Standup"})))
        await asyncio.sleep(0.12)
        stop["now"] = True
        return await job

    out = asyncio.run(main())
    assert out.state == "stopped" and out.calls == 0


def test_words_that_join_while_a_declared_end_is_asked_about_are_done_too():
    ran: list = []
    model = ScriptModel([[call("cal.make", title="Standup"), call(job_worker.FINISH_IF_OK)],
                         [call("mail.draft", to="Sam")],
                         [call(job_worker.FINISH, ok=True, summary="Both.")]])

    async def main():
        worker = None

        async def covers(begun, job, end):
            # It joins while the decision model is asked. (With words added, the job's end is compared once more.)
            assert "mail.draft" in ran or worker.add("and email it to Sam")
            return True

        worker = worker_with(model, _steps_into(ran), covers=covers)
        return await worker.run("make an event called Standup")

    out = asyncio.run(main())
    assert ran == ["cal.make", "mail.draft"] and out.calls == 3 and out.quick == ""
    back = model.seen[1][-1]["parts"]
    assert any("asked for more" in json.dumps(p) for p in back)


# --------------------------------------------------------------------------- 3: the model fails after a step


def test_a_job_whose_model_cannot_be_reached_after_a_step_still_tells_what_the_step_made():
    """The step the voice named runs before any reply of the worker's model. When that model then cannot be reached, the
    outcome keeps Voxling's record of the step: the note names what was made, and a follow-up knows it."""
    ran: list = []

    class Down(ScriptModel):
        async def next(self, system, tools, contents):
            raise job_worker.WorkerError("Google did not answer (ConnectError).")

    async def main():
        worker = worker_with(Down([]), _steps_into(ran), whole=yes_it_is(answer=False))
        return worker, await worker.run("make an event called Standup and email Sam",
                                        first=("cal.make", {"title": "Standup"}))

    worker, out = asyncio.run(main())
    assert ran == ["cal.make"] and out.steps == 1 and out.calls == 0
    assert out.record is worker.record and out.record.there, "read back at the end, as in any job"
    note = job_worker.job_note(out)
    assert "Standup" in note, "what was made is told"
    assert out.state in ("failed", "done") and "Outcome" in note


def test_a_worker_that_breaks_for_another_reason_keeps_its_record_in_the_note(monkeypatch):
    calls: list = []

    class Broken(ScriptModel):
        async def next(self, system, tools, contents):
            raise RuntimeError("anything else")

    async def main():
        h, _judge = _brain(monkeypatch, Broken([]), {"cal.make": _event_skill(calls)}, whole=0.2)
        await h.session.start()
        await live.say_line(h, "Make an event called Standup and email Sam about it")
        await live.call_tool(h, "task", call_id="d1", op="delegate",
                             text="Make an event called Standup and email Sam about it",
                             skill="cal.make", args='{"title": "Standup"}')
        await live.until(lambda: any("Outcome" in t for t in h.backend.texts))
        note = next(t for t in h.backend.texts if "Outcome" in t)
        await h.session.stop()
        return note

    note = live.run(main())
    assert calls == [{"title": "Standup"}]
    assert "Standup" in note, "the step that ran is in the note: " + note[:200]


# --------------------------------------------------------------------------- 4: a request that fails before any answer


DONE = {"candidates": [{"content": {"parts": [call(job_worker.FINISH, ok=True, summary="ok")]}}],
        "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 5}}


def _ask(handler, **attrs):
    async def main():
        model = _model(handler)
        for k, v in attrs.items():
            setattr(model, k, v)
        try:
            content, usage = await model.next("S", TOOL_SPECS, [])
            return model, content, usage
        finally:
            await model.aclose()

    return asyncio.run(main())


@pytest.mark.parametrize("error", [httpx.ReadError, httpx.ConnectError, httpx.RemoteProtocolError, httpx.ConnectTimeout])
def test_a_kept_connection_that_was_cut_is_asked_once_more(error):
    """A connection kept open for the next job, cut by a change of network: the request fails within milliseconds,
    long before the second send for a slow answer, and the job failed with it."""
    sent = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal sent
        sent += 1
        if sent == 1:
            raise error("the connection was reset", request=request)
        return _sse(DONE)

    model, content, _usage = _ask(handler)
    assert sent == 2 and model.resends == 1 and model.hedges == 0
    assert content["parts"][0]["functionCall"]["name"] == job_worker.FINISH


def test_a_request_that_fails_twice_before_any_answer_fails_the_reply():
    sent = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal sent
        sent += 1
        raise httpx.ConnectError("no network", request=request)

    with pytest.raises(job_worker.WorkerError):
        _ask(handler)
    assert sent == 2, "once more, and no more than that"


@pytest.mark.parametrize("status", [429, 500, 503])
def test_a_busy_answer_is_asked_once_more_and_a_refusal_is_not(monkeypatch, status):
    monkeypatch.setattr(job_worker, "RETRY_PAUSE_S", 0.0)
    sent = 0

    async def busy_once(request: httpx.Request) -> httpx.Response:
        nonlocal sent
        sent += 1
        return httpx.Response(status, json={"error": {"message": "busy"}}) if sent == 1 else _sse(DONE)

    model, content, _usage = _ask(busy_once)
    assert sent == 2 and model.resends == 1 and content["parts"][0]["functionCall"]["name"] == job_worker.FINISH

    sent = 0

    async def always(request: httpx.Request) -> httpx.Response:
        nonlocal sent
        sent += 1
        return httpx.Response(status, json={"error": {"message": "busy"}})

    with pytest.raises(job_worker.WorkerError, match=str(status)):
        _ask(always)
    assert sent == 2

    sent = 0

    async def refused(request: httpx.Request) -> httpx.Response:
        nonlocal sent
        sent += 1
        return httpx.Response(400, json={"error": {"message": "bad request"}})

    with pytest.raises(job_worker.WorkerError, match="400"):
        _ask(refused)
    assert sent == 1, "a request Google refuses as wrong is not sent again"


def test_an_error_inside_a_stream_is_an_error_not_an_empty_reply(monkeypatch):
    """It used to pass for a reply with nothing in it, and the worker was told to "call the next tool"."""
    monkeypatch.setattr(job_worker, "RETRY_PAUSE_S", 0.0)
    sent = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal sent
        sent += 1
        return _sse({"error": {"code": 503, "message": "The model is overloaded.", "status": "UNAVAILABLE"}})

    with pytest.raises(job_worker.WorkerError, match="503"):
        _ask(handler)
    assert sent == 2, "busy: asked once more, then the job hears of it"


# --------------------------------------------------------------------------- 5: which step may start by name


def _mail_skill(calls: list):
    async def do(args, ctx):
        calls.append(("mail", dict(args)))
        return SkillResult(True, "Drafted the email to Sam.", verified=True, seen="the draft is open")

    return FunctionSkill("mail.draft", "Draft an email.", {"type": "object", "properties": {"to": {"type": "string"}}},
                         do, describe_fn=lambda a: f"Draft an email to {a.get('to')} about the invoice")


def _find_skill(calls: list):
    async def do(args, ctx):
        calls.append(("find", dict(args)))
        return SkillResult(True, "Found 3 files.")

    return FunctionSkill("files.find", "Find files.", {"type": "object", "properties": {"name": {"type": "string"}}},
                         do, describe_fn=lambda a: "Look for the report in the user's folders", read_only=True)


def _hand_over(monkeypatch, registry, said: str, text: str, named: dict, *, allow=()):
    """One hand-over that names a skill; what ran before the worker's model was asked, and how often it was asked."""
    order: list = []

    class Asked(ScriptModel):
        async def next(self, system, tools, contents):
            order.append("model")
            return await super().next(system, tools, contents)

    model = Asked([[call(job_worker.FINISH, ok=False, summary="Nothing was done here.")]])

    async def main():
        h, _judge = _brain(monkeypatch, model, registry)
        if allow:
            monkeypatch.setattr(live_tools, "NAMED_SKILLS", live_tools.NAMED_SKILLS | set(allow))
        await h.session.start()
        await live.say_line(h, said)
        out = await live.call_tool(h, "task", call_id="d1", op="delegate", text=text, **named)
        assert out["started"] is True
        await live.until(lambda: any("Outcome" in t for t in h.backend.texts))
        await h.session.stop()

    live.run(main())
    return order, model


def test_only_a_skill_that_makes_one_whole_thing_starts_by_name(monkeypatch):
    """Any registered skill could be named. A search of the user's folders is none to start by the voice's word: the
    worker's model plans it, where a follow-up's first search is held (``JobWorker._held_search``)."""
    calls: list = []
    order, model = _hand_over(monkeypatch, {"files.find": _find_skill(calls)}, "Find the report in my documents",
                              "Find the report in my documents", {"skill": "files.find", "args": '{"name": "report"}'})
    assert calls == [] and order == ["model"], "nothing ran by name"
    assert "already run one step" not in json.dumps(model.seen[0])
    assert "files.find" not in live_tools.NAMED_SKILLS and "office.calendar_event" in live_tools.NAMED_SKILLS


@pytest.mark.parametrize("action", ["delete", "change"])
def test_a_named_call_that_deletes_or_changes_something_is_planned_not_started(monkeypatch, action):
    calls: list = []
    order, _model = _hand_over(monkeypatch, {"cal.make": _event_skill(calls)}, "Delete the event called Standup",
                               "Delete the event called Standup",
                               {"skill": "cal.make", "args": json.dumps({"title": "Standup", "action": action})})
    assert calls == [] and order == ["model"]


def test_a_named_step_that_is_not_what_the_user_asked_for_does_not_start(monkeypatch, caplog):
    """The hand-over's words were judged against the user's, but the skill and its arguments are what runs: an email
    named for a request to make an event is not started by name."""
    calls: list = []
    registry = {"cal.make": _event_skill(calls), "mail.draft": _mail_skill(calls)}
    with caplog.at_level("INFO"):
        order, _model = _hand_over(monkeypatch, registry, "Make an event called Standup on Friday at 10",
                                   "Make an event called Standup on Friday at 10",
                                   {"skill": "mail.draft", "args": '{"to": "Sam"}'}, allow=("mail.draft",))
    assert calls == [] and order == ["model"]
    assert any("not clearly what the user asked for" in r.getMessage() for r in caplog.records)


def test_a_named_step_that_is_what_the_user_asked_for_still_starts_at_once(monkeypatch):
    calls: list = []
    registry = {"cal.make": _event_skill(calls), "mail.draft": _mail_skill(calls)}
    order, _model = _hand_over(monkeypatch, registry, "Draft an email to Sam about the invoice",
                               "Draft an email to Sam about the invoice",
                               {"skill": "mail.draft", "args": '{"to": "Sam"}'}, allow=("mail.draft",))
    assert calls == [("mail", {"to": "Sam"})] and order == [], "run by name, and the worker's model was never asked"


# --------------------------------------------------------------------------- 6: what an end without the planner rests on


async def _not_covered(begun, job, end) -> bool:
    return False


def test_a_named_step_ends_the_job_only_when_what_was_read_back_is_all_the_request_asks_for():
    """Asked after the step's result is in, of what Voxling read back: the planner would have read that result in the
    reply that is saved. Without a clear yes the planner reads it."""
    ran: list = []
    model = ScriptModel([[call(job_worker.FINISH, ok=True, summary="Made the event.")]])
    worker = worker_with(model, _steps_into(ran), whole=yes_it_is(), covers=_not_covered)
    out = asyncio.run(worker.run("make an event called Standup", first=("cal.make", {"title": "Standup"})))
    assert ran == ["cal.make"] and out.calls == 1, "the worker's model reads the result and decides"
    assert "already run one step" in json.dumps(model.seen[0])

    nobody = worker_with(ScriptModel([[call(job_worker.FINISH, ok=True, summary="Made the event.")]]),
                         _steps_into([]), whole=yes_it_is(), covers=None)
    assert asyncio.run(nobody.run("make an event", first=("cal.make", {"title": "x"}))).calls == 1, "nobody to ask: no"


def test_a_declared_end_is_asked_about_too_and_without_a_yes_the_planner_reads_the_results():
    ran: list = []
    model = ScriptModel([[call("cal.make", title="Standup"), call(job_worker.FINISH_IF_OK)],
                         [call(job_worker.FINISH, ok=True, summary="In the planner's words.")]])
    out = asyncio.run(worker_with(model, _steps_into(ran), covers=_not_covered).run("make an event called Standup"))
    assert out.calls == 2 and out.quick == "" and out.summary == "In the planner's words."
    held = model.seen[1][-1]["parts"][-1]["functionResponse"]
    assert held["name"] == job_worker.FINISH_IF_OK and held["response"]["ok"] is False


def test_a_step_that_follows_finish_if_ok_in_the_reply_is_run_not_dropped():
    """finish_if_ok speaks for its whole reply. The job used to end at it, and the email after it was never drafted."""
    ran: list = []
    model = ScriptModel([[call("cal.make", title="Standup"), call(job_worker.FINISH_IF_OK), call("mail.draft", to="Sam")]])
    out = asyncio.run(worker_with(model, _steps_into(ran)).run("make an event and draft an email to Sam"))
    assert ran == ["cal.make", "mail.draft"] and out.steps == 2
    assert out.state == "done" and out.calls == 1 and out.quick == "declared"


def test_the_answers_to_a_reply_go_back_in_the_order_of_its_calls():
    ran: list = []
    model = ScriptModel([[call("cal.make", title="Standup"), call(job_worker.FINISH_IF_OK), call("mail.draft", to="Sam")],
                         [call(job_worker.FINISH, ok=True, summary="Both.")]])
    out = asyncio.run(worker_with(model, _steps_into(ran), covers=_not_covered).run("make an event and an email"))
    assert out.calls == 2 and ran == ["cal.make", "mail.draft"]
    back = model.seen[1][-1]["parts"]
    assert [p["functionResponse"]["name"] for p in back] == ["cal.make", job_worker.FINISH_IF_OK, "mail.draft"]


def test_the_session_asks_the_decision_model_about_what_was_read_back(monkeypatch):
    """With the real session behind the worker: the step is the whole request (0.95), but what was read back is not
    clearly all of it (0.3). The job does not end on the named step."""
    calls: list = []
    model = ScriptModel([[call(job_worker.FINISH, ok=True, summary="Made the event Standup.")]])

    async def main():
        h, _judge = _brain(monkeypatch, model, {"cal.make": _event_skill(calls)})
        judge = _Keyed(0.95, covers=0.3)
        h.deps.decider = lambda: judge
        await h.session.start()
        await live.say_line(h, "Make an event called Standup on Friday at 10")
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="Make an event called Standup on Friday at 10",
                             skill="cal.make", args='{"title": "Standup"}')
        await live.until(lambda: any("Outcome" in t for t in h.backend.texts))
        await h.session.stop()
        return judge

    judge = live.run(main())
    assert calls == [{"title": "Standup"}] and len(model.seen) == 1, "the planner was asked after all"
    assert "whole" in judge.asked and "covers" in judge.asked


# --------------------------------------------------------------------------- 8: the window is read before the hand-over


def _slow_controls(h, seconds: float) -> list:
    """Reading the window's controls takes this long (it is done on a thread, as with the real UI Automation)."""
    reads: list = []
    real = h.els.snapshot

    def slow(*a, **kw):
        reads.append(time.monotonic())
        time.sleep(seconds)
        return real(*a, **kw)

    h.els.snapshot = slow
    return reads


def test_the_window_is_read_when_the_user_starts_to_speak_so_the_job_finds_its_controls(monkeypatch):
    """Half a second was less than reading a window took in the middle (0.6 s), so over half the jobs would have started
    without the controls. The read now starts with their speech: by the hand-over it is done."""
    monkeypatch.setattr(live_tools, "BACKGROUND_S", 0.05)

    async def main():
        h, _judge = _brain(monkeypatch, ScriptModel([]), {"cal.make": _event_skill([])})
        await h.session.start()
        t = h.session.tools
        reads = _slow_controls(h, 0.25)
        h.session._timing_speech(True, h.clock())  # they start to speak
        await live.until(lambda: t._cache is not None, timeout=3.0)  # ... and speak for longer than the read takes
        h.session._timing_speech(False, h.clock())
        began = time.monotonic()
        text = await t._job_background()
        took = time.monotonic() - began
        await h.session.stop()
        return text, took, len(reads)

    text, took, reads = live.run(main())
    assert "Controls:" in text and "ago" not in text, text[:160]
    assert took < 1.0 and reads == 1, "from the read that was made ahead: nothing is read twice"


def test_a_read_still_under_way_at_the_hand_over_gets_only_what_is_left_of_the_wait(monkeypatch):
    monkeypatch.setattr(live_tools, "BACKGROUND_S", 1.0)

    async def main():
        h, _judge = _brain(monkeypatch, ScriptModel([]), {"cal.make": _event_skill([])})
        await h.session.start()
        t = h.session.tools
        reads = _slow_controls(h, 1.5)
        h.session._timing_speech(True, h.clock())
        await asyncio.sleep(0.8)  # the hand-over comes while the read is under way: 0.7 s of it are left
        began = time.monotonic()
        text = await t._job_background()
        took = time.monotonic() - began
        await h.session.stop()
        return text, took, len(reads)

    text, took, reads = live.run(main())
    # A new read would take 1.5 s, longer than the whole wait: its controls would not be there.
    assert "Controls:" in text and took < 1.2 and reads == 1, "the wait was for the rest of that read, not for a new one"


def test_controls_read_a_moment_ago_are_given_as_that_old_when_the_new_read_is_slow(monkeypatch, caplog):
    monkeypatch.setattr(live_tools, "BACKGROUND_S", 0.05)

    async def main():
        h, _judge = _brain(monkeypatch, ScriptModel([]), {"cal.make": _event_skill([])})
        await h.session.start()
        t = h.session.tools
        h.session._timing_speech(True, h.clock())
        await live.until(lambda: t._cache is not None, timeout=3.0)
        h.clock.advance(4.0)
        h.cap.level = 200  # the screen changed while they spoke (a caption, a cursor): the read is made again
        _slow_controls(h, 0.5)
        text = await t._job_background()
        h.clock.advance(20.0)  # ... but not with controls that are older than a few seconds
        later = await t._job_background()
        await h.session.stop()
        return text, later

    with caplog.at_level("INFO"):
        text, later = live.run(main())
    assert "Controls:" in text and "as they were 4 s ago" in text and "call look" in text
    assert "Controls:" not in later
    assert any("those read" in r.getMessage() for r in caplog.records)


def test_nothing_is_read_ahead_while_a_job_runs_or_without_a_worker(monkeypatch):
    async def main():
        h = live.make()  # no worker in this conversation
        await h.session.start()
        reads = _slow_controls(h, 0.0)
        h.session._timing_speech(True, h.clock())
        await asyncio.sleep(0.05)
        plain = len(reads)
        await h.session.stop()
        h, _judge = _brain(monkeypatch, ScriptModel([]), {"cal.make": _event_skill([])})
        await h.session.start()
        reads = _slow_controls(h, 0.0)
        h.session._timing_speech(True, h.clock())
        await live.until(lambda: h.session.tools._cache is not None)
        h.session._timing_speech(False, h.clock())  # a moment later: the read is new enough
        await asyncio.sleep(0.05)
        twice = len(reads)
        await h.session.stop()
        return plain, twice

    assert live.run(main()) == (0, 1)


# --------------------------------------------------------------------------- 9: what a second send may cost


def test_only_a_model_whose_start_times_were_measured_is_ever_sent_twice():
    assert job_worker.HEDGE_AFTER_S == {"gemini-4-hydrogen": 4.0}
    assert job_worker.GeminiWorkerModel("k", "gemini-4-hydrogen").hedge_after() == 4.0
    for other in ("gemini-4-neon", "gemini-3.5-flash-lite", "gemini-3.8-flash"):
        assert job_worker.GeminiWorkerModel("k", other).hedge_after() is None, other
    sent = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal sent
        sent += 1
        await asyncio.sleep(0.2)
        return _sse(DONE)

    model, _content, _usage = _ask(handler)  # the lean worker's model: slow to start, and asked once
    assert sent == 1 and model.hedges == 0


def test_on_a_slow_day_the_second_send_waits_longer():
    model = job_worker.GeminiWorkerModel("k", "gemini-4-hydrogen")
    for start in (2.0, 2.2, 2.4):
        model._starts.append(start)
    assert model.hedge_after() == pytest.approx(4.4), "twice what replies took to start lately, never under 4 s"
    for start in (5.0, 6.0, 5.5, 5.2, 5.8):
        model._starts.append(start)
    assert model.hedge_after() == pytest.approx(11.0), "replies start after 5.5 s today: no second send at 4 s"
    model.may_hedge = False
    assert model.hedge_after() is None


def test_a_conversation_sends_about_one_request_in_ten_a_second_time_at_the_most():
    """Whatever the service does: one second send, and one more for every ten requests the conversation has made."""
    sent = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal sent
        sent += 1
        await asyncio.sleep(0.06)  # every reply is slow to start
        return _sse(DONE)

    async def main():
        model = _model(handler)
        model.hedge_s = 0.02
        try:
            for _ in range(12):
                model._starts.clear()  # as if no reply had been slow before: only the count holds it back
                await model.next("S", TOOL_SPECS, [])
            return model
        finally:
            await model.aclose()

    model = asyncio.run(main())
    assert model.requests == 12 and model.hedges == 2, "the first, and one more once ten requests were made"
    assert sent == 14


def test_a_job_sends_at_most_one_request_a_second_time():
    allowed: list = []

    class Slow(ScriptModel):
        hedges = 0
        may_hedge = True

        async def next(self, system, tools, contents):
            allowed.append(self.may_hedge)
            self.hedges += 1 if self.may_hedge else 0  # every reply is slow to start today
            return await super().next(system, tools, contents)

    model = Slow([[call("cal.make", title="a")], [call("mail.draft", to="b")],
                  [call(job_worker.FINISH, ok=True, summary="ok")]])
    booked: list = []
    worker = worker_with(model, _steps_into([]))
    worker.book = lambda m, u, usd: booked.append(usd)
    out = asyncio.run(worker.run("make an event and an email"))
    assert allowed == [True, False, False] and out.hedges == job_worker.HEDGES_PER_JOB == 1
    assert len(booked) == 4, "three replies and the one second send, each booked in full"


# --------------------------------------------------------------------------- 10: text recognition asked too early


def test_text_recognition_that_did_not_answer_at_start_up_is_asked_again(monkeypatch):
    """Its first call of a conversation comes while Windows may still be starting the recognizer. A time-out there was
    kept as "not there" for the whole run."""
    import sys
    import types

    from voxling.win import ocr

    for name in ("winrt", "winrt.windows", "winrt.windows.media", "winrt.windows.media.ocr",
                 "winrt.windows.graphics", "winrt.windows.graphics.imaging"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setattr(ocr.sys, "platform", "win32")
    monkeypatch.setattr(ocr, "_available", None)
    monkeypatch.setattr(ocr, "_ask_again_at", 0.0)
    answers: list = [TimeoutError(), ocr.NotAnswering("Windows text recognition is not answering."), True]
    asked: list = []

    def run(fn, *a, **kw):
        asked.append(fn)
        answer = answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(ocr, "_run", run)
    assert ocr.available() is False and ocr._available is None, "no answer is not a no"
    assert ocr.available() is False and len(asked) == 1, "not asked again at once"
    monkeypatch.setattr(ocr, "_ask_again_at", 0.0)  # 20 s later
    assert ocr.available() is False and ocr._available is None and len(asked) == 2, "its workers are stuck: not known"
    monkeypatch.setattr(ocr, "_ask_again_at", 0.0)
    assert ocr.available() is True and ocr._available is True
    assert ocr.available() is True and len(asked) == 3, "an answer is kept for the run"


def test_text_recognition_that_answers_no_is_not_asked_again(monkeypatch):
    import sys
    import types

    from voxling.win import ocr

    for name in ("winrt", "winrt.windows", "winrt.windows.media", "winrt.windows.media.ocr",
                 "winrt.windows.graphics", "winrt.windows.graphics.imaging"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setattr(ocr.sys, "platform", "win32")
    monkeypatch.setattr(ocr, "_available", None)
    monkeypatch.setattr(ocr, "_ask_again_at", 0.0)
    asked: list = []
    monkeypatch.setattr(ocr, "_run", lambda fn, *a, **kw: asked.append(fn) or False)
    assert ocr.available() is False and ocr.available() is False and len(asked) == 1


# --------------------------------------------------------------------------- the size of what the voice is told


# Measured 24 Dec 2026: the instruction is 25,143 bytes without the worker setting and 25,453 with it (+310); the task
# tool of that setting, its description and parameters as JSON, is 1,422 bytes.
BRAIN_INSTRUCTION_EXTRA = 320
BRAIN_TASK_BYTES = 1_430


def test_the_worker_setting_adds_a_pinned_number_of_bytes_to_what_the_voice_is_told():
    """The 25,200 budget (test_live_topics.py) measures the instruction without the worker setting. What that setting
    adds, and the task tool the voice gets with it, are pinned here: 598 bytes came with naming a skill in a hand-over."""
    from voxling.brain.live.prompt import system_instruction
    from voxling.skills.base import load_all
    from voxling.skills.runner import catalogue

    skills = catalogue(load_all())
    plain = len(system_instruction("background", "en", skills).encode("utf-8"))
    brain = len(system_instruction("background", "en", skills, job_brain=True).encode("utf-8"))
    assert brain - plain <= BRAIN_INSTRUCTION_EXTRA, f"the worker setting adds {brain - plain} bytes"
    tool = len(json.dumps({"d": BRAIN_TASK.description, "p": BRAIN_TASK.parameters}).encode("utf-8"))
    assert tool <= BRAIN_TASK_BYTES, f"the task tool is {tool} bytes"
