"""The job worker (brain/live/job_worker.py) and lean conversations; act listing what is on screen after a scroll.

All fakes: no model, no Google, no window. The worker's model is a stand-in that replays scripted replies.
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from voxling.brain.live import job_worker, tools as live_tools
from voxling.brain.live.base import ToolSpec
from voxling.brain.live.gemini import LEAN_CONTEXT_TOKENS, GeminiLiveBackend
from voxling.brain.live.prompt import LEAN_WORK, system_instruction
from voxling.brain.live.tools import LEAN_LEFT_OUT, TOOL_SPECS, on_screen_text, tool_specs
from voxling.core.types import Element, ElementTable, Usage, WindowInfo
from voxling.skills.base import FunctionSkill, SkillResult
from tests import test_live_session as live


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))


def call(name: str, **args) -> dict:
    return {"functionCall": {"name": name, "args": args, "id": f"id-{name}"}}


class ScriptModel:
    """Replays model replies: each item is a list of parts."""

    model = "gemini-3.5-flash-lite"
    key = "k"

    def __init__(self, replies: list[list[dict]]) -> None:
        self.replies = list(replies)
        self.seen: list[list[dict]] = []
        self.closed = False

    async def next(self, system, tools, contents):
        self.seen.append(json.loads(json.dumps(contents)))
        parts = self.replies.pop(0) if self.replies else []
        return {"role": "model", "parts": parts}, Usage(input_tokens=1000, output_tokens=50, cached_tokens=800)

    def take_extra(self) -> float:
        return 0.0

    async def aclose(self) -> None:
        self.closed = True


def _skill(name: str, result: SkillResult, calls: list | None = None) -> FunctionSkill:
    async def do(args, ctx):
        if calls is not None:
            calls.append((name, dict(args)))
        return result

    return FunctionSkill(name, f"Stand-in for {name}.",
                         {"type": "object", "properties": {"path": {"type": "string", "minLength": 1,
                                                                    "description": "x" * 300}}}, do,
                         describe_fn=lambda a: f"Use {name}")


# --------------------------------------------------------------------------- the worker alone


def test_the_worker_runs_each_step_through_step_and_ends_on_finish():
    steps: list[tuple[str, dict]] = []

    async def step(name, args):
        steps.append((name, args))
        return {"ok": True, "skill": args.get("name"), "summary": "found 3"}

    model = ScriptModel([[call("files.find", path="Downloads")],
                         [call(job_worker.FINISH, ok=True, summary="There are 3 PDFs.")]])
    booked: list[float] = []
    worker = job_worker.JobWorker(model, system="RULES", tools=TOOL_SPECS, step=step,
                                  book=lambda m, u, usd: booked.append(usd),
                                  skills={"files.find": _skill("files.find", SkillResult(True, "x"))})
    out = asyncio.run(worker.run("How many PDFs in Downloads?", "[Voxling] In front: explorer."))
    assert out.state == "done" and out.summary == "There are 3 PDFs."
    # a skill named as its own function runs through the skill tool, as the live model's call would
    assert steps == [("skill", {"name": "files.find", "args": {"path": "Downloads"}})]
    assert out.calls == 2 and out.steps == 1 and len(booked) == 2 and out.usd > 0
    first = model.seen[0][0]["parts"][0]["text"]
    assert first.startswith("[Voxling] In front: explorer.") and first.endswith("How many PDFs in Downloads?")
    assert model.seen[1][-1]["parts"][0]["functionResponse"]["name"] == "files.find"
    assert job_worker.job_note(out).startswith("[Voxling] Outcome verified. The job finished and Voxling checked it: "
                                               "There are 3 PDFs. Tell the user")


def test_a_step_that_needs_the_users_yes_ends_the_job_waiting():
    async def step(name, args):
        return {"needs_confirmation": {"id": "c1", "what": "Send the email", "why": "it sends"}}

    model = ScriptModel([[call("act", lines=["click @e4"])]])
    out = asyncio.run(job_worker.JobWorker(model, system="", tools=TOOL_SPECS, step=step).run("send it"))
    assert out.state == "waiting" and out.asking["needs_confirmation"]["id"] == "c1"
    note = job_worker.job_note(out)
    assert "Send the email" in note and "confirm" in note and "c1" in note


def test_the_same_step_is_refused_after_it_ran_twice():
    ran: list[str] = []

    async def step(name, args):
        ran.append(name)
        return {"ok": True}

    model = ScriptModel([[call("act", lines=["click @e1"])]] * 4 + [[call(job_worker.FINISH, ok=False, summary="no")]])
    out = asyncio.run(job_worker.JobWorker(model, system="", tools=TOOL_SPECS, step=step).run("x"))
    assert ran == ["act", "act"]  # the third and fourth were answered without running
    refused = model.seen[3][-1]["parts"][0]["functionResponse"]["response"]
    assert "already ran" in refused["error"]
    assert out.state == "failed" and "never say it is done" in job_worker.job_note(out)


def test_words_without_a_call_are_nudged_once_then_unconfirmed():
    async def step(name, args):
        return {"ok": True}

    model = ScriptModel([[{"text": "I will do it."}], [{"text": "Done, I think."}]])
    out = asyncio.run(job_worker.JobWorker(model, system="", tools=TOOL_SPECS, step=step).run("x"))
    assert out.state == "unconfirmed" and "Done" in out.summary
    assert model.seen[1][-1]["parts"][0]["text"] == "Call the next tool, or finish."
    assert "never say it is done" in job_worker.job_note(out)


def test_a_job_with_too_many_steps_stops():
    async def step(name, args):
        return {"ok": True}

    model = ScriptModel([[call("look", n=i)] for i in range(10)])
    out = asyncio.run(job_worker.JobWorker(model, system="", tools=TOOL_SPECS, step=step, max_steps=3).run("x"))
    assert out.state == "failed" and out.calls == 3


def test_a_long_result_is_cut_for_the_worker():
    async def step(name, args):
        return {"ok": True, "text": "y" * 50_000}

    model = ScriptModel([[call("look")], [call(job_worker.FINISH, ok=True, summary="read")]])
    asyncio.run(job_worker.JobWorker(model, system="", tools=TOOL_SPECS, step=step).run("x"))
    response = model.seen[1][-1]["parts"][0]["functionResponse"]["response"]
    assert len(json.dumps(response)) < job_worker.MAX_RESULT_CHARS + 500 and "cut" in response["note"]


def test_the_worker_gets_live_tools_that_act_and_every_skill_with_its_own_schema():
    skill = _skill("files.find", SkillResult(True, "x"))
    specs = job_worker.worker_specs(tool_specs(["files.find"]), {"files.find": skill})
    names = [t.name for t in specs]
    assert {"act", "look", "find", "check", "rules", "files.find", job_worker.FINISH} <= set(names)
    assert not {"skill", "confirm", "mode", "private", "task", "screen_job", "say"} & set(names)
    path = next(t for t in specs if t.name == "files.find").parameters["properties"]["path"]
    assert "minLength" not in path and len(path["description"]) <= 160  # slimmed: fewer tokens


# --------------------------------------------------------------------------- the model's cache


def _model_with(handler) -> job_worker.GeminiWorkerModel:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return job_worker.GeminiWorkerModel("key", "gemini-3.5-flash-lite", client=client, clock=lambda: 100.0)


def test_the_instruction_and_tools_are_cached_once_per_conversation():
    seen: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        seen.append((request.url.path, body))
        if request.url.path.endswith("cachedContents"):
            return httpx.Response(200, json={"name": "cachedContents/abc", "usageMetadata": {"totalTokenCount": 20000}})
        return httpx.Response(200, json={
            "candidates": [{"content": {"role": "model", "parts": [call(job_worker.FINISH, ok=True, summary="ok")]}}],
            "usageMetadata": {"promptTokenCount": 20100, "cachedContentTokenCount": 20000, "candidatesTokenCount": 9}})

    async def main():
        model = _model_with(handler)
        for _ in range(2):
            _, usage = await model.next("SYSTEM", TOOL_SPECS, [{"role": "user", "parts": [{"text": "x"}]}])
        extra = model.take_extra()
        await model.aclose()
        return usage, extra

    usage, extra = asyncio.run(main())
    made = [p for p, _ in seen if p.endswith("cachedContents")]
    assert len(made) == 1  # one cache for both calls
    generate = [b for p, b in seen if p.endswith(":generateContent")]
    assert all(b.get("cachedContent") == "cachedContents/abc" and "tools" not in b and "systemInstruction" not in b
               for b in generate)
    assert usage.cached_tokens == 20000 and extra == pytest.approx(20000 * 1.0 * job_worker.CACHE_TTL_S / 3600 / 1e6)
    assert seen[-1][0].endswith("cachedContents/abc")  # closing deletes the cache: no storage is paid after


def test_without_a_cache_the_request_carries_the_instruction_and_tools():
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("cachedContents"):
            return httpx.Response(400, json={"error": {"message": "too small"}})
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"candidates": [{"content": {"parts": []}}], "usageMetadata": {}})

    async def main():
        model = _model_with(handler)
        await model.next("SYSTEM", TOOL_SPECS, [])
        await model.next("SYSTEM", TOOL_SPECS, [])
        await model.aclose()

    asyncio.run(main())
    assert len(bodies) == 2 and all(b["systemInstruction"]["parts"][0]["text"] == "SYSTEM" and b["tools"] for b in bodies)
    assert bodies[0]["toolConfig"]["functionCallingConfig"]["mode"] == "AUTO"


def test_a_refused_request_is_a_worker_error_without_the_key():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": {"message": "boom"}})

    async def main():
        model = job_worker.GeminiWorkerModel("secret-key", "gemini-4-hydrogen",
                                             client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        try:
            await model.next("S", TOOL_SPECS, [])
        finally:
            await model.aclose()

    with pytest.raises(job_worker.WorkerError) as err:
        asyncio.run(main())
    assert "secret-key" not in str(err.value)


# --------------------------------------------------------------------------- lean conversations


def test_the_lean_instruction_leaves_out_acting_and_the_catalogue():
    full = system_instruction("background", "en", "files.find(path): find files")
    lean = system_instruction("background", "en", "files.find(path): find files", lean=True)
    assert "files.find(path)" in full and "files.find(path)" not in lean
    assert "Lines for act" in full and "Lines for act" not in lean and LEAN_WORK.splitlines()[0] in lean
    assert len(lean.encode("utf-8")) < 7_000 < len(full.encode("utf-8"))
    names = {t.name for t in tool_specs(["files.find"], lean=True)}
    assert not names & LEAN_LEFT_OUT and {"task", "confirm", "look", "screen_job", "undo"} <= names
    task = next(t for t in tool_specs(["files.find"], lean=True) if t.name == "task")
    assert "anything on the PC" in task.description and task.blocking is False


def test_the_lean_trim_goes_into_the_setup():
    b = GeminiLiveBackend(api_key="k")
    b.context_tokens = LEAN_CONTEXT_TOKENS
    setup = b.setup_message()["setup"]["contextWindowCompression"]
    assert setup == {"triggerTokens": str(LEAN_CONTEXT_TOKENS[0]),
                     "slidingWindow": {"targetTokens": str(LEAN_CONTEXT_TOKENS[1])}}


def _lean(monkeypatch, model: ScriptModel, registry: dict):
    h = live.make(skills=registry, live_job_worker=True)
    h.deps.secrets = {"gemini": "key"}  # a dict has .get, as the secret store does
    monkeypatch.setattr(job_worker, "GeminiWorkerModel", lambda key, name: model)
    return h


def test_a_lean_conversation_hands_the_job_to_the_worker_with_receipt_and_steps(monkeypatch):
    calls: list = []
    registry = {"files.find": _skill("files.find", SkillResult(True, "Found 3 PDFs.", data={"total": 3}), calls)}
    model = ScriptModel([[call("files.find", path="Downloads")],
                         [call(job_worker.FINISH, ok=True, summary="There are 3 PDFs in Downloads.")]])

    async def main():
        h = _lean(monkeypatch, model, registry)
        await h.session.start()
        assert h.session.tools.lean is True
        assert "Lines for act" not in h.backend.system and "Lines for act" in h.session.instruction
        assert "act" not in {t.name for t in h.backend.tools} and "act" in {t.name for t in h.session.tool_list}
        out = await live.call_tool(h, "task", call_id="d1", op="delegate", text="How many PDFs in Downloads?")
        assert out["started"] is True
        await live.until(lambda: any("There are 3 PDFs in Downloads." in t for t in h.backend.texts))
        assert calls == [("files.find", {"path": "Downloads"})]
        assert any(s.startswith("skill files.find: ok") for s in h.session._job_steps)  # the request check sees it
        status = await live.call_tool(h, "task", call_id="s1", op="status")
        assert status["running"] is False and "3 PDFs" in status["last"]
        assert h.session.tools.job_log[-1][1].startswith("done: There are 3 PDFs")
        await h.session.stop()
        assert model.closed

    live.run(main())


def test_a_lean_job_stops_on_task_stop(monkeypatch):
    gate = asyncio.Event()

    class Slow(ScriptModel):
        async def next(self, system, tools, contents):
            await gate.wait()
            return await super().next(system, tools, contents)

    model = Slow([[call(job_worker.FINISH, ok=True, summary="x")]])

    async def main():
        h = _lean(monkeypatch, model, {"files.find": _skill("files.find", SkillResult(True, "x"))})
        await h.session.start()
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="long job")
        await live.until(lambda: h.session.tools.job_running)
        assert (await live.call_tool(h, "task", call_id="x", op="stop")) == {"stopped": True}
        await live.until(lambda: not h.session.tools.job_running)
        assert h.brain.runs == []  # the planner never ran
        await h.session.stop()

    live.run(main())


def test_without_a_job_model_the_conversation_is_not_lean():
    async def main():
        h = live.make(skills={"files.find": _skill("files.find", SkillResult(True, "x"))}, live_job_brain=False)
        h.deps.secrets = {"gemini": "key"}
        await h.session.start()
        assert h.session.tools.lean is False and "Lines for act" in h.backend.system
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="email the report")
        await live.until(lambda: h.brain.runs == [("email the report", "background")])  # the planner, as before
        h.brain.finish()
        await h.session.stop()

    live.run(main())


def test_talk_a_lot_keeps_every_step_on_the_live_model():
    async def main():
        h = live.make(skills={"files.find": _skill("files.find", SkillResult(True, "x"))},
                      live_job_worker=True, live_talk="lot")
        h.deps.secrets = {"gemini": "key"}
        await h.session.start()
        assert h.session.tools.lean is False
        await h.session.stop()

    live.run(main())


def test_the_workers_own_steps_pass_the_job_guard():
    async def main():
        h = live.make()
        await h.session.start()
        t = h.session.tools
        t.job = asyncio.ensure_future(asyncio.sleep(5))
        assert t._other_job() is True
        token = job_worker.IN_WORKER.set(True)
        try:
            assert t._other_job() is False
        finally:
            job_worker.IN_WORKER.reset(token)
        t.job.cancel()
        await h.session.stop()

    live.run(main())


# --------------------------------------------------------------------------- act after a scroll


def _el(n, role, name, y):
    return Element(n=n, role=role, name=name, rect=(10, y, 100, 20), screen_rect=(10, y, 100, 20))


def test_after_a_scroll_act_lists_what_is_on_screen():
    assert live_tools._SCROLLS.match('scroll @"results" 0 5') and live_tools._SCROLLS.match("press pagedown")
    assert not live_tools._SCROLLS.match('click @"Scroll bar"') and not live_tools._SCROLLS.match("press ctrl+home")
    frame = None  # no picture: every listed control counts as on screen
    table = ElementTable(elements=[_el(1, "link", "Lenovo IdeaPad 1", 10), _el(2, "text", "$279", 40)], frame_seq=1)
    obs = live_tools.Observation(frame=frame, window=WindowInfo(hwnd=5, title="Laptops", app="stockview"), table=table)
    text = on_screen_text(obs)
    assert "Lenovo IdeaPad 1" in text and "$279" in text
    many = ElementTable(elements=[_el(i, "text", f"row {i}", 5) for i in range(1, 60)], frame_seq=1)
    long = on_screen_text(live_tools.Observation(frame=frame, window=obs.window, table=many))
    assert len(long.splitlines()) == live_tools.SCROLL_LIST + 1 and "call look" in long


def test_spec_names_unchanged_for_full_conversations():
    names = [t.name for t in tool_specs(["files.find"])]
    assert "act" in names and "skill" in names
    assert isinstance(TOOL_SPECS[0], ToolSpec)


@pytest.mark.parametrize("on", [True, False])
def test_the_scroll_list_has_its_own_switch(on):
    async def main():
        h = live.make(mode="drive", live_scroll_list=on)
        await h.session.start()
        out = await live.call_tool(h, "act", call_id="a1", lines=["scroll 0 5"])
        assert out["ok"] is True, out
        assert ("on_screen" in out) is on
        await h.session.stop()

    live.run(main())
