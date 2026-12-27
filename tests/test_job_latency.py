"""The fixed waiting around a job (24 Dec 2026): before its first step, after its last, and at start-up.

What the log of that day showed: every job handed to the worker waited 2.3 to 3.8 s for the worker's model to name a
first step the request had already named, and 2.0 to 2.5 s after its last step for the model to say "finish"; the
window in front was read for up to 2 s before the model was even asked; two slow answers ended text recognition for
the whole run of Voxling; UI Automation failed to start once.

All fakes: no model, no Google, no window, no microphone. The worker's model replays scripted replies.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import threading
import time
from pathlib import Path

import httpx
import pytest

from voxling.brain.live import job_worker, tools as live_tools
from voxling.brain.live.base import LiveEvent
from voxling.brain.live.timing import JOB_PREFIX, RequestTiming, parse, parse_job
from voxling.brain.live.tools import BRAIN_TASK, TOOL_SPECS
from voxling.core.types import Usage
from voxling.skills.base import SkillResult
from tests import test_live_session as live
from tests.test_live_job_worker import ScriptModel, _skill, call

ROOT = Path(__file__).resolve().parents[1]
MADE = "Created the event Standup on Friday at 10:00."


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))


def made(summary: str = MADE, **more) -> dict:
    """A skill's result as the worker gets it: it changed something and read it back."""
    return {"ok": True, "status": "done", "skill": "cal.make", "summary": summary, "verified": True, **more}


async def covered(begun, job, end) -> bool:
    """The decision model, asked whether what was read back at the end is all the request asks for: yes."""
    return True


def worker_with(model, step, *, whole=None, covers=covered,
                names=("cal.make", "mail.draft", "files.find")) -> job_worker.JobWorker:
    skills = {n: _skill(n, SkillResult(True, "x")) for n in names}
    w = job_worker.JobWorker(model, system="S", tools=TOOL_SPECS, step=step, skills=skills,
                             describe=lambda n, a: f"Use {n}")
    w.whole, w.covers = whole, covers
    return w


def yes_it_is(asked: list | None = None, answer: bool = True, took: float = 0.0):
    async def whole(words, job, step):
        if asked is not None:
            asked.append((words, job, step))
        await asyncio.sleep(took)
        return answer

    return whole


# --------------------------------------------------------------------------- the step the voice named


def test_the_step_the_voice_named_runs_before_any_reply_and_ends_the_job_it_covers():
    steps: list[tuple[str, dict]] = []
    asked: list = []

    async def step(name, args):
        steps.append((name, args))
        return made()

    model = ScriptModel([])  # no reply is asked for
    worker = worker_with(model, step, whole=yes_it_is(asked))
    out = asyncio.run(worker.run("make an event called Standup on Friday at 10", "[Voxling] In front: a browser.",
                                 first=("cal.make", {"title": "Standup"})))
    assert steps == [("skill", {"name": "cal.make", "args": {"title": "Standup"}})]
    assert out.state == "done" and out.outcome == "verified"
    assert out.calls == 0 and out.steps == 1 and model.seen == [] and out.usd == 0
    assert out.quick == "named" and out.first_s is not None and out.first_s < 0.5 and out.model_s == 0
    assert out.summary == MADE
    note = job_worker.job_note(out)
    assert note.startswith("[Voxling] Outcome verified.") and "Standup" in note
    # the question is about the step in words, with its arguments, and it never holds the result
    assert asked == [("", "make an event called Standup on Friday at 10",
                      'Use cal.make (cal.make with {"title": "Standup"})')]


def test_a_named_step_that_is_not_the_whole_request_goes_on_with_the_model_and_is_never_run_again():
    ran: list[str] = []

    async def step(name, args):
        ran.append(args["name"])
        return made() if args["name"] == "cal.make" else made("Drafted the email.", skill="mail.draft")

    model = ScriptModel([[call("cal.make", title="Standup"), call("mail.draft", to="sam")],
                         [call(job_worker.FINISH, ok=True, summary="Made the event and drafted the email.")]])
    worker = worker_with(model, step, whole=yes_it_is(answer=False))
    out = asyncio.run(worker.run("make the event and email Sam about it", "[Voxling] In front: a browser.",
                                 first=("cal.make", {"title": "Standup"})))
    assert ran == ["cal.make", "mail.draft"], "the named step once, though the model called it again"
    assert out.state == "done" and out.calls == 2 and out.quick == "named"
    first = model.seen[0][0]["parts"]
    assert first[0]["text"].startswith("[Voxling] In front: a browser.") and "The request: make the event" in first[0]["text"]
    assert "already run one step" in first[-1]["text"] and "cal.make" in first[-1]["text"] and MADE in first[-1]["text"]
    again = model.seen[1][-1]["parts"][0]["functionResponse"]["response"]
    assert again.get("already_there") is True, "its second call is answered as done, not run"


@pytest.mark.parametrize("result, why", [
    ({"ok": False, "skill": "cal.make", "error": "The calendar did not open."}, "it failed"),
    ({"ok": True, "status": "done", "skill": "cal.make", "summary": "Typed the event.", "data": {"unconfirmed": "x"}},
     "nothing read it back"),
    ({"ok": True, "status": "done", "skill": "cal.make", "summary": "Read 3 events."}, "it only read"),
])
def test_a_named_step_that_did_not_prove_itself_leaves_the_job_to_the_model(result, why):
    async def step(name, args):
        return dict(result)

    model = ScriptModel([[call(job_worker.FINISH, ok=False, summary="It did not work.")]])
    asked: list = []
    worker = worker_with(model, step, whole=yes_it_is(asked))
    out = asyncio.run(worker.run("make an event", first=("cal.make", {"title": "Standup"})))
    assert out.calls == 1, why
    assert "Its result:" in model.seen[0][0]["parts"][-1]["text"]


def test_a_named_step_that_asks_the_user_stops_the_job_there_and_goes_on_with_the_answer():
    results = [{"ok": False, "status": "asking", "skill": "cal.make", "data": {"question": "Which calendar?"}}, made()]
    background: list[str] = []

    async def step(name, args):
        return results.pop(0)

    async def front():
        background.append("read")
        return "[Voxling] In front: a browser."

    model = ScriptModel([[call("cal.make", title="Standup", calendar="work")],
                         [call(job_worker.FINISH, ok=True, summary="Made it.")]])
    worker = worker_with(model, step, whole=yes_it_is())

    async def main():
        first = await worker.run("make an event", front, first=("cal.make", {"title": "Standup"}))
        assert first.state == "asking" and first.summary == "Which calendar?" and first.calls == 0
        assert worker.paused is not None and background == []
        return await worker.resume("The work one.")

    out = asyncio.run(main())
    assert out.state == "done" and out.calls == 2
    assert background == ["read"], "the window in front is read when the model is about to be asked"
    assert "The user answered: The work one." in model.seen[0][0]["parts"][-1]["text"]


def test_a_named_step_that_needs_the_users_yes_ends_the_job_waiting():
    async def step(name, args):
        return {"needs_confirmation": {"id": "c1", "what": "Create the event", "why": "it invites people"}}

    out = asyncio.run(worker_with(ScriptModel([]), step, whole=yes_it_is()).run(
        "make an event", first=("cal.make", {"title": "Standup"})))
    assert out.state == "waiting" and out.asking["needs_confirmation"]["id"] == "c1" and out.calls == 0


def test_a_slow_or_missing_answer_about_the_whole_request_leaves_the_job_to_the_model(monkeypatch):
    monkeypatch.setattr(job_worker, "COVER_S", 0.05)

    async def step(name, args):
        return made()

    for whole in (yes_it_is(took=5.0), None):
        model = ScriptModel([[call(job_worker.FINISH, ok=True, summary="Made it.")]])
        began = time.monotonic()
        out = asyncio.run(worker_with(model, step, whole=whole).run("make an event",
                                                                   first=("cal.make", {"title": "Standup"})))
        assert out.calls == 1 and out.state == "done" and time.monotonic() - began < 2.0


def test_the_question_about_the_whole_request_runs_beside_the_step_and_adds_no_wait():
    order: list[str] = []
    answered = asyncio.Event()

    async def step(name, args):
        order.append("step starts")
        await asyncio.wait_for(answered.wait(), 10)  # it ends once the answer is in: one after the other never ends
        order.append("step ends")
        return made()

    async def whole(words, job, text):
        order.append("asked")
        await asyncio.sleep(0.1)
        order.append("answered")
        answered.set()
        return True

    began = time.monotonic()
    out = asyncio.run(worker_with(ScriptModel([]), step, whole=whole).run("make an event",
                                                                         first=("cal.make", {"title": "Standup"})))
    assert out.state == "done" and out.calls == 0
    assert order == ["step starts", "asked", "answered", "step ends"]
    # A few ms of work: side by side is proved by the step ending at all. The limits only end a gross slowdown.
    assert time.monotonic() - began < 2.0, "the question's 0.1 s, and no wait after the step"
    assert out.tail_s is not None and out.tail_s < 0.5


def test_a_step_that_is_no_skill_of_this_conversation_is_not_run_by_name():
    ran: list = []

    async def step(name, args):
        ran.append(name)
        return made()

    model = ScriptModel([[call(job_worker.FINISH, ok=False, summary="No such thing.")]])
    out = asyncio.run(worker_with(model, step, whole=yes_it_is()).run("x", first=("act", {"lines": ["press enter"]})))
    assert ran == [] and out.calls == 1 and out.quick == ""


# --------------------------------------------------------------------------- the last steps, declared


def test_finish_if_ok_ends_the_job_with_no_reply_after_its_last_step():
    async def step(name, args):
        return made()

    model = ScriptModel([[call("cal.make", title="Standup"), call(job_worker.FINISH_IF_OK)]])
    out = asyncio.run(worker_with(model, step).run("make an event called Standup"))
    assert out.state == "done" and out.outcome == "verified"
    assert out.calls == 1 and out.steps == 1 and out.quick == "declared", "one reply: no closing one"
    assert out.summary == MADE and out.tail_s is not None and out.tail_s < 0.2
    assert job_worker.FINISH_IF_OK in {t.name for t in worker_with(model, step).tools}
    assert [t.name for t in worker_with(model, step).tools][-1] == job_worker.FINISH


@pytest.mark.parametrize("result, said", [
    ({"ok": False, "skill": "cal.make", "error": "The calendar did not open."}, "did not work"),
    ({"ok": True, "status": "done", "skill": "cal.make", "summary": "Typed it.", "data": {"unconfirmed": "x"}},
     "nothing confirmed"),
    ({"ok": True, "status": "done", "skill": "cal.make", "summary": "There are 3 events on Friday."}, "only read"),
])
def test_finish_if_ok_ends_nothing_when_a_step_failed_left_a_doubt_or_only_read(result, said):
    async def step(name, args):
        return dict(result)

    model = ScriptModel([[call("cal.make", title="Standup"), call(job_worker.FINISH_IF_OK)],
                         [call(job_worker.FINISH, ok=False, summary="In my own words.")]])
    out = asyncio.run(worker_with(model, step).run("make an event called Standup"))
    assert out.calls == 2 and out.quick == "" and out.summary == "In my own words."
    back = model.seen[1][-1]["parts"]
    assert [p["functionResponse"]["name"] for p in back] == ["cal.make", job_worker.FINISH_IF_OK]
    assert said in back[1]["functionResponse"]["response"]["error"]


def test_finish_if_ok_alone_or_before_a_doubt_from_earlier_is_sent_back():
    results = [{"ok": True}, made()]

    async def step(name, args):
        return results.pop(0) if name != "skill" or results else made()

    # act leaves a change nothing confirmed; the skill of the next reply proves only itself
    model = ScriptModel([[call(job_worker.FINISH_IF_OK)],
                         [call("act", lines=["press ctrl+s"])],
                         [call("cal.make", title="Standup"), call(job_worker.FINISH_IF_OK)],
                         [call(job_worker.FINISH, ok=True, summary="Saved it and made the event.")]])
    out = asyncio.run(worker_with(model, step).run("save it and make an event"))
    assert out.calls == 4 and out.quick == ""
    alone = model.seen[1][-1]["parts"][0]["functionResponse"]["response"]["error"]
    assert "without a step" in alone
    held = model.seen[3][-1]["parts"][-1]["functionResponse"]
    assert held["name"] == job_worker.FINISH_IF_OK and "could not confirm" in held["response"]["error"]
    assert out.outcome == "not_verified", "the model's finish stands as before: the doubt is told"


# --------------------------------------------------------------------------- the worker's requests to Google


def _sse(*chunks: dict) -> httpx.Response:
    body = "".join(f"data: {json.dumps(c)}\r\n\r\n" for c in chunks)
    return httpx.Response(200, content=body.encode("utf-8"), headers={"content-type": "text/event-stream"})


def _model(handler, **kw) -> job_worker.GeminiWorkerModel:
    return job_worker.GeminiWorkerModel("key", "gemini-4-hydrogen",
                                        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), **kw)


def test_a_reply_that_comes_as_a_stream_is_put_together_in_order_with_its_last_usage():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _sse(
            {"candidates": [{"content": {"role": "model", "parts": [{"text": "plan", "thought": True}]}}]},
            {"candidates": [{"content": {"parts": [{"functionCall": {"name": "cal.make", "args": {"title": "x"}},
                                                    "thoughtSignature": "sig-1"}]}}],
             "usageMetadata": {"promptTokenCount": 10}},
            {"candidates": [{"content": {"parts": [call(job_worker.FINISH_IF_OK)]}, "finishReason": "STOP"}],
             "usageMetadata": {"promptTokenCount": 30000, "cachedContentTokenCount": 29000, "candidatesTokenCount": 40}})

    async def main():
        model = _model(handler)
        try:
            return await model.next("S", TOOL_SPECS, [{"role": "user", "parts": [{"text": "x"}]}]), model
        finally:
            await model.aclose()

    (content, usage), model = asyncio.run(main())
    assert seen[0].url.path.endswith(":streamGenerateContent") and seen[0].url.params["alt"] == "sse"
    assert seen[0].headers["x-goog-api-key"] == "key" and "key" not in str(seen[0].url)
    parts = content["parts"]
    assert [next(iter(p)) for p in parts] == ["text", "functionCall", "functionCall"]
    assert parts[1]["thoughtSignature"] == "sig-1", "signatures go back as they came"
    assert usage.input_tokens + usage.cached_tokens >= 30000 - 29000 and usage.cached_tokens == 29000
    assert usage.output_tokens == 40 and model.hedges == 0 and model.first_byte_s is not None


def test_a_request_google_does_not_start_to_answer_goes_out_a_second_time():
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            await asyncio.sleep(30)  # as on 24 Dec 2026: 2 of 16 replies took 5 and 13 s to start
        return _sse({"candidates": [{"content": {"parts": [call(job_worker.FINISH, ok=True, summary="ok")]}}],
                     "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 5}})

    async def main():
        model = _model(handler)
        model.hedge_s = 0.05
        began = time.monotonic()
        try:
            content, _usage = await model.next("S", TOOL_SPECS, [])
            return content, model.hedges, time.monotonic() - began
        finally:
            await model.aclose()

    content, hedges, took = asyncio.run(main())
    assert calls == 2 and hedges == 1 and took < 2.0
    assert content["parts"][0]["functionCall"]["name"] == job_worker.FINISH


def test_a_refusal_does_not_win_over_the_twin_that_may_still_answer():
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            await asyncio.sleep(0.15)
            return httpx.Response(503, json={"error": {"message": "overloaded"}})
        await asyncio.sleep(0.2)
        return _sse({"candidates": [{"content": {"parts": [call(job_worker.FINISH, ok=True, summary="ok")]}}]})

    async def main():
        model = _model(handler)
        model.hedge_s = 0.05
        try:
            return (await model.next("S", TOOL_SPECS, []))[0]
        finally:
            await model.aclose()

    assert asyncio.run(main())["parts"][0]["functionCall"]["name"] == job_worker.FINISH


def test_a_request_sent_twice_is_booked_twice():
    class Twice(ScriptModel):
        hedges = 0

        async def next(self, system, tools, contents):
            self.hedges += 1 if not self.seen else 0
            return await super().next(system, tools, contents)

    async def step(name, args):
        return made()

    booked: list[float] = []
    model = Twice([[call("cal.make", title="x")], [call(job_worker.FINISH, ok=True, summary="ok")]])
    worker = worker_with(model, step)
    worker.book = lambda m, u, usd: booked.append(usd)
    out = asyncio.run(worker.run("make an event"))
    one = worker._cost(Usage(input_tokens=1000, output_tokens=50, cached_tokens=800))
    # The request that was let go is booked like the one that answered: its input and its output, tokens and all.
    assert out.hedges == 1 and booked == [pytest.approx(one)] * 3, "the first reply twice, the second once"
    assert out.usd == pytest.approx(3 * one) and out.usage.input_tokens == 3000 and out.usage.output_tokens == 150


def test_the_connection_is_opened_ahead_once_with_a_free_read_and_never_stops_anything():
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        return httpx.Response(200, json={"name": "models/gemini-4-hydrogen"})

    async def main():
        model = _model(handler)
        try:
            return await model.warm(), await model.warm()
        finally:
            await model.aclose()

    first, second = asyncio.run(main())
    assert first is not None and second is None, "open already: nothing is sent"
    assert seen == [("GET", "/v1beta/models/gemini-4-hydrogen")], "a read of the model's entry: no tokens"

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no network")

    async def offline():
        model = _model(broken)
        try:
            return await model.warm()
        finally:
            await model.aclose()

    assert asyncio.run(offline()) is None


def test_the_worker_keeps_its_connection_open_between_the_steps_of_a_job():
    model = job_worker.GeminiWorkerModel("key", "gemini-4-hydrogen")
    try:
        pool = model._http()._transport._pool
        assert pool._keepalive_expiry == job_worker.KEEPALIVE_S >= 60, "httpx lets go of an idle one after 5 s"
    finally:
        asyncio.run(model.aclose())


# --------------------------------------------------------------------------- the hand-over (the voice's side)


def _brain(monkeypatch, model, registry, *, whole: float | None = 0.95, **settings):
    h = live.make(skills=registry, live_job_brain=True, **settings)
    h.deps.secrets = {"gemini": "key"}
    monkeypatch.setattr(job_worker, "GeminiWorkerModel", lambda key, name, **kw: model)
    monkeypatch.setattr(live_tools, "NAMED_SKILLS", live_tools.NAMED_SKILLS | {"cal.make"})  # this test's event skill
    judge = live._AnnouncedDecider(whole) if whole is not None else None
    if judge is not None:
        h.deps.decider = lambda: judge
    return h, judge


def _event_skill(calls: list, *, verified: bool | None = True, took: float = 0.0):
    from voxling.skills.base import FunctionSkill

    async def do(args, ctx):
        calls.append(dict(args))
        await asyncio.sleep(took)
        return SkillResult(True, MADE, data={"title": args.get("title")}, verified=verified, seen="it is on Friday")

    return FunctionSkill("cal.make", "Make a calendar event in one call.",
                         {"type": "object", "properties": {"title": {"type": "string"}}}, do,
                         describe_fn=lambda a: f"Create the event {a.get('title')}")


def test_the_task_tool_takes_the_one_skill_and_its_arguments():
    props = BRAIN_TASK.parameters["properties"]
    assert props["skill"] == {"type": "string"} and props["args"] == {"type": "string"}
    assert "skill" not in BRAIN_TASK.parameters.get("required", [])
    assert "starts at once" in BRAIN_TASK.description and BRAIN_TASK.blocking is False


def test_a_hand_over_that_names_its_one_skill_starts_it_at_once_and_tells_the_end_with_no_reply(monkeypatch, caplog):
    calls: list = []
    model = ScriptModel([])  # the worker's model is never asked

    async def main():
        h, judge = _brain(monkeypatch, model, {"cal.make": _event_skill(calls)})
        await h.session.start()
        await live.say_line(h, "Make an event called Standup on Friday at 10")
        out = await live.call_tool(h, "task", call_id="d1", op="delegate",
                                   text="Make an event called Standup on Friday at 10",
                                   skill="cal.make", args='{"title": "Standup"}')
        assert out["started"] is True
        await live.until(lambda: any("Outcome verified" in t for t in h.backend.texts))
        await h.session.stop()
        return h, judge

    with caplog.at_level("INFO"):
        h, judge = live.run(main())
    assert calls == [{"title": "Standup"}] and model.seen == []
    # Two questions to the decision model: is the one step the whole request (beside the step), and is everything the
    # request asks for among what was read back (after it).
    assert len(judge.asked) == 2 and "The one step: Create the event Standup" in judge.asked[0]
    assert "Make an event called Standup on Friday at 10" in judge.asked[0]
    assert "What is there now, read back by Voxling" in judge.asked[1]
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith(JOB_PREFIX))
    f = parse_job(line)
    assert f["calls"] == "0" and f["steps"] == "1" and f["quick"] == "named" and f["end"] == "verified"
    assert float(f["first_step_s"]) < 0.5 and float(f["model_s"]) == 0 and float(f["tail_s"]) < 0.5
    assert "Standup" not in line and "Friday" not in line, "times, counts and fixed words only"


def test_a_hand_over_whose_named_step_is_not_all_of_it_is_planned_by_the_worker_as_before(monkeypatch):
    calls: list = []
    model = ScriptModel([[call(job_worker.FINISH, ok=True, summary="Made the event; the email is drafted.")]])

    async def main():
        h, judge = _brain(monkeypatch, model, {"cal.make": _event_skill(calls)}, whole=0.2)
        await h.session.start()
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="Make the event and email Sam about it",
                             skill="cal.make", args='{"title": "Standup"}')
        await live.until(lambda: any("Outcome" in t for t in h.backend.texts))
        await h.session.stop()

    live.run(main())
    assert calls == [{"title": "Standup"}] and len(model.seen) == 1
    assert "already run one step" in model.seen[0][0]["parts"][-1]["text"]


@pytest.mark.parametrize("named", [
    {"skill": "cal.nothing", "args": "{}"},  # no such skill
    {"skill": "cal.make", "args": '{"title": '},  # arguments that cannot be read
    {"skill": "cal.make", "args": '["Standup"]'},  # not an object
])
def test_a_named_step_that_cannot_be_read_is_left_to_the_worker(monkeypatch, named):
    calls: list = []
    model = ScriptModel([[call("cal.make", title="Standup")], [call(job_worker.FINISH, ok=True, summary="Made it.")]])

    async def main():
        h, _judge = _brain(monkeypatch, model, {"cal.make": _event_skill(calls)})
        await h.session.start()
        out = await live.call_tool(h, "task", call_id="d1", op="delegate", text="Make an event called Standup", **named)
        assert out["started"] is True
        await live.until(lambda: any("Outcome" in t for t in h.backend.texts))
        await h.session.stop()

    live.run(main())
    assert calls == [{"title": "Standup"}] and len(model.seen) == 2, "planned by the model, run once"


def test_the_window_in_front_is_named_without_its_controls_when_they_take_too_long(monkeypatch, caplog):
    monkeypatch.setattr(live_tools, "BACKGROUND_S", 0.05)
    model = ScriptModel([[call(job_worker.FINISH, ok=True, summary="ok")]])

    async def main():
        h, _judge = _brain(monkeypatch, model, {"files.find": _skill("files.find", SkillResult(True, "x"))})
        await h.session.start()
        real = h.session.tools.observe

        async def slow(*a, **kw):
            await asyncio.sleep(10)  # 24 Dec 2026: up to 2 s before the worker's model was even asked
            return await real(*a, **kw)

        h.session.tools.observe = slow
        began = time.monotonic()
        text = await h.session.tools._job_background()
        took = time.monotonic() - began
        await h.session.stop()
        return text, took

    with caplog.at_level("INFO"):
        text, took = live.run(main())
    assert took < 3.0, "given up on after BACKGROUND_S, not waited for"
    assert text == "" or (text.startswith("[Voxling] ") and "@e" not in text), "the window by name, no controls"
    assert any("controls were not read" in r.getMessage() for r in caplog.records)


# --------------------------------------------------------------------------- a drop while a job runs or ends


class _Keyed:
    """The decision model, answering each question by its key."""

    def __init__(self, default: float, **by_key: float) -> None:
        self.default, self.by_key, self.asked = default, by_key, []

    async def ask(self, jpeg, context, questions):
        from voxling.brain.decide import Answer

        self.asked += [q.key for q in questions]
        said = {q.key: self.by_key.get(q.key, self.default) for q in questions}
        return {k: Answer("yes_no", yes=y, confidence=max(y, 1 - y)) for k, y in said.items()}


def test_a_fresh_session_is_told_that_the_worker_is_doing_the_request(monkeypatch):
    gate = asyncio.Event()

    class Slow(ScriptModel):
        async def next(self, system, tools, contents):
            await gate.wait()
            return await super().next(system, tools, contents)

    model = Slow([[call(job_worker.FINISH, ok=True, summary="x")]])

    async def main():
        h, _judge = _brain(monkeypatch, model, {"files.find": _skill("files.find", SkillResult(True, "x"))})
        await h.session.start()
        await live.say_line(h, "Make the deck and mail it")
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="make the deck and mail it")
        await live.until(lambda: h.session.tools.job_running)
        running = h.session._restore_note()
        gate.set()
        await live.until(lambda: not h.session.tools.job_running)
        after = h.session._restore_note()
        await h.session.stop()
        return running, after

    running, after = live.run(main())
    assert "worker is doing this request right now" in running and "do not hand it over again" in running
    assert "worker is doing this request right now" not in after


def test_a_job_that_ended_while_the_connection_was_away_is_not_also_called_unfinished(monkeypatch, caplog):
    """24 Dec 2026: the job ended during the drop. Back in a fresh session the model got the job's end and, beside it,
    a reminder that the request was not finished; the user's next words then ran the job's last step a second time."""
    calls: list = []
    model = ScriptModel([[call("cal.make", title="Standup")],
                         [call(job_worker.FINISH, ok=True, summary="Made the event Standup.")]])

    async def main():
        h, _judge = _brain(monkeypatch, model, {"cal.make": _event_skill(calls, took=0.15)})
        # As that day: asked whether something is left, it says yes; asked whether what is there covers the request,
        # it is not clear (0.15 then). So a reminder went out.
        judge = _Keyed(0.95, covers=0.3)
        h.deps.decider = lambda: judge
        await h.session.start()
        await live.say_line(h, "Make an event called Standup on Friday at 10")
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="Make an event called Standup on Friday at 10")
        h.backend.push(LiveEvent("reconnecting"))  # the line drops while the job runs
        await live.until(lambda: not h.session.tools.job_running)
        assert h.session._owed_report is not None, "its end waits for the connection"
        h.backend.push(LiveEvent("ready", fresh=True))
        await asyncio.sleep(0.15)
        h.clock.advance(1.0)
        await h.session.tick()
        await asyncio.sleep(0.05)
        texts = list(h.backend.texts)
        await h.session.stop()
        return texts

    with caplog.at_level("INFO"):
        texts = live.run(main())
    assert calls == [{"title": "Standup"}], "run once"
    assert not [t for t in texts if "not finished yet" in t]
    assert any("back with a job's end still to tell" in r.getMessage() for r in caplog.records)


# --------------------------------------------------------------------------- the timing lines


def test_the_request_line_says_when_the_first_step_started_and_when_its_end_was_told():
    t = RequestTiming(1, "voice", 100.0, 100.0, state="thinking")
    t.output(101.0, "audio")  # "On it."
    t.step_started(101.6)
    t.step_started(105.0)  # only the first counts
    t.step_ended(104.0)
    t.step_ended(109.0)
    t.job(2.25)
    t.output(109.8, "audio")
    t.output(111.0, "audio")
    f = parse(t.finish(112.0, "done"))
    assert f["first_step_s"] == "1.60" and f["told_s"] == "0.80" and f["job_model_s"] == "2.25"
    none = parse(RequestTiming(2, "voice", 100.0, 100.0, state="thinking").finish(101.0, "done"))
    assert none["first_step_s"] == "-" and none["told_s"] == "-" and none["job_model_s"] == "0.00"


def test_handing_a_job_over_is_not_its_first_step(monkeypatch, caplog):
    calls: list = []

    async def main():
        h, _judge = _brain(monkeypatch, ScriptModel([]), {"cal.make": _event_skill(calls)})
        await h.session.start()
        await live.say_line(h, "Make an event called Standup")
        h.clock.advance(1.5)
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="Make an event called Standup",
                             skill="cal.make", args='{"title": "Standup"}')
        await live.until(lambda: any("Outcome verified" in t for t in h.backend.texts))
        timing = h.session._timing
        first = None if timing is None or timing.first_step is None else timing.first_step - timing.start
        await h.session.stop()
        return first

    assert live.run(main()) == pytest.approx(1.5), "the skill's start, 1.5 s after their words; not the task call"


def _script():
    spec = importlib.util.spec_from_file_location("request_times", ROOT / "scripts" / "request_times.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_the_script_says_where_each_jobs_seconds_went(tmp_path, capsys):
    log = tmp_path / "voxling.log"
    day = "2026-12-24"
    log.write_text("\n".join([
        f"{day} 09:00:00,000 INFO voxling.live.tools: live tool task: op delegate, 0.00 s, ok",
        f"{day} 09:00:09,500 INFO voxling.live.tools: live tool skill: web.calendar_create, 6.00 s, ok",
        f"{day} 09:00:12,000 INFO voxling.live.tools: job worker: done (verified), 1 steps, 2 calls, 11.40 s, "
        "~$0.0300 (20000 of 60000 input tokens cached)",
        f"{day} 09:00:12,001 INFO voxling.live.tools: job timing: first_step_s=2.90 model_s=5.30 tail_s=2.50 "
        "look_s=0.10 calls=2 steps=1 hedges=0 quick=- end=verified",
        f"{day} 09:01:00,000 INFO voxling.live.tools: live tool task: op delegate, 0.00 s, ok",
        f"{day} 09:01:06,300 INFO voxling.live.tools: live tool skill: web.calendar_create, 6.00 s, ok",
        f"{day} 09:01:06,500 INFO voxling.live.tools: job worker: done (verified), 1 steps, 0 calls, 6.40 s, "
        "~$0.0000 (0 of 0 input tokens cached)",
        f"{day} 09:01:06,501 INFO voxling.live.tools: job timing: first_step_s=0.05 model_s=0.00 tail_s=0.20 "
        "look_s=0.10 calls=0 steps=1 hedges=0 quick=named end=verified",
        f"{day} 09:02:00,000 INFO voxling.live: the user said something private",
    ]) + "\n", encoding="utf-8")
    mod = _script()
    rows = mod.jobs([log], day)
    assert [r["calls"] for r in rows] == [2, 0] and [r["quick"] for r in rows] == ["-", "named"]
    assert rows[0]["before_s"] == pytest.approx(0.6) and rows[0]["first_reply_s"] == pytest.approx(2.9)
    assert rows[0]["first_step_s"] == pytest.approx(3.5) and rows[0]["tail_s"] == pytest.approx(2.5)
    assert rows[1]["first_step_s"] == pytest.approx(0.3) and rows[1]["tail_s"] == pytest.approx(0.2)
    assert mod.main([str(log), "--jobs", day]) == 0
    out = capsys.readouterr().out
    assert "web.calendar_create" in out and "named" in out and "private" not in out
    assert mod.jobs([log], "2026-12-25") == []


# --------------------------------------------------------------------------- start-up


def test_text_recognition_comes_back_when_its_stuck_workers_do(monkeypatch):
    """24 Dec 2026: two slow answers, the first while the engine was still starting, and nothing was read for the rest
    of the run ("left behind" was a count that never went down)."""
    from voxling.win import ocr

    monkeypatch.setattr(ocr, "_current", None)
    monkeypatch.setattr(ocr, "_stuck", 0)
    monkeypatch.setattr(ocr, "_left", [])
    monkeypatch.setattr(ocr, "_engines", {})
    gates = [threading.Event(), threading.Event()]
    try:
        for gate in gates:
            with pytest.raises(TimeoutError):
                ocr._run(gate.wait, 5.0, timeout=0.05)
        assert len(ocr._left) == 2 and ocr._stuck == 2
        with pytest.raises(RuntimeError, match="not answering"):
            ocr._run(lambda: "read")  # two are out: no third thread is given to Windows
        gates[0].set()  # Windows answers one of them: its thread ends
        deadline = time.monotonic() + 3.0
        while ocr._left[0].thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ocr._run(lambda: "read") == "read", "text recognition works again, in the same run"
        assert len(ocr._left) == 1 and ocr._stuck == 2
    finally:
        for gate in gates:
            gate.set()
        if ocr._current is not None:
            ocr._current.stop()


def test_ui_automation_is_started_again_when_windows_refuses_it_once(monkeypatch, caplog):
    from voxling.win import uia

    monkeypatch.setattr(uia, "START_PAUSES_S", (0.0, 0.0))
    monkeypatch.setattr(uia, "_start_failed_at", 0.0)
    tries: list[int] = []

    class Ctx:
        def __init__(self):
            tries.append(1)
            if len(tries) < 3:
                raise OSError("COMError")

    monkeypatch.setattr(uia, "_Ctx", Ctx)
    with caplog.at_level("INFO"):
        assert isinstance(uia._start_ctx(), Ctx) and len(tries) == 3
    assert sum("trying again" in r.getMessage() for r in caplog.records) == 2

    class Never:
        def __init__(self):
            tries.append(1)
            raise OSError("COMError")

    tries.clear()
    monkeypatch.setattr(uia, "_Ctx", Never)
    with pytest.raises(OSError):
        uia._start_ctx()
    assert len(tries) == uia.START_TRIES, "bounded: three tries, then the caller hears of it as before"
    # A PC where it fails every time: the next calls get one try each, not three (review, 24 Dec 2026).
    tries.clear()
    for _ in range(4):
        with pytest.raises(OSError):
            uia._start_ctx()
    assert len(tries) == 4
    monkeypatch.setattr(uia, "_start_failed_at", time.monotonic() - uia.START_QUIET_S - 1)  # ... for a while
    tries.clear()
    with pytest.raises(OSError):
        uia._start_ctx()
    assert len(tries) == uia.START_TRIES

    class NotHere:
        def __init__(self):
            tries.append(1)
            raise uia.UIAError("UI Automation is not available on this PC.")

    tries.clear()
    monkeypatch.setattr(uia, "_Ctx", NotHere)
    with pytest.raises(uia.UIAError):
        uia._start_ctx()
    assert len(tries) == 1, "not on this PC: trying again changes nothing"
