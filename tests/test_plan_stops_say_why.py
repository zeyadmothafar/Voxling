"""When the user's plan refuses a request in the middle of some work, that is the reason they are told: not that a file could
not be saved, not that a check gave no answer, which are only what came of it (27 Dec 2026). No network, no real key."""
from __future__ import annotations

import asyncio
import json
import logging
import time

import httpx
import pytest

from voxling.brain.live import job_worker, judge
from voxling.brain.providers.base import error_kind, make_error
from voxling.core import service
from voxling.core.types import ProviderError
from voxling.skills.base import FunctionSkill, SkillResult
from tests import test_live_session as live
from tests.voxling_service_fake import KEY, STATUS

PLAN = ["voxling_allowance_used", "voxling_key_inactive", "voxling_key_unknown", "voxling_first_days"]


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    monkeypatch.setattr(service, "_stop", None)


def refusal(code: str) -> dict:
    return {"error": {"code": code, "status": code.upper(), "message": "The service's own words."}}


def said(code: str) -> str:
    return service.sentence(service.error(code))


def reply(name: str, **args) -> dict:
    return {"candidates": [{"content": {"role": "model", "parts": [{"functionCall": {"name": name, "args": args, "id": "1"}}]}}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5}}


def worker_model(*answers) -> job_worker.GeminiWorkerModel:
    """The real one, with a Voxling key: each answer is a reply, or the service's code for a refusal."""
    left = list(answers)

    def handler(_request: httpx.Request) -> httpx.Response:
        a = left.pop(0) if len(left) > 1 else left[0]
        return httpx.Response(STATUS[a], json=refusal(a)) if isinstance(a, str) else httpx.Response(200, json=a)

    return job_worker.GeminiWorkerModel(KEY, "gemini-4-hydrogen", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def skill(name: str, do) -> FunctionSkill:
    async def run(args, ctx):
        return do()

    return FunctionSkill(name, f"Stand-in for {name}.", {"type": "object", "properties": {"path": {"type": "string"}}}, run,
                         describe_fn=lambda a: f"Use {name}")


def job(monkeypatch, model, registry: dict, *, record=None) -> tuple[str, list, list]:
    """A job of a voice conversation, to its end: (what the voice is told, the notices on the panel, the job log)."""
    async def main():
        h = live.make(skills=registry, live_job_worker=True)
        h.deps.secrets = {"gemini": KEY}
        monkeypatch.setattr(job_worker, "GeminiWorkerModel", lambda key, name: model)
        if record is not None:
            async def look(self, out):
                out.record = out.record or self.record
                out.record.there, out.record.missing = record
            monkeypatch.setattr(job_worker.JobWorker, "_look_at_end", look)
        await h.session.start()
        before = len(h.backend.texts)
        await live.call_tool(h, "task", call_id="d1", op="delegate", text="Save six summaries in six documents")
        await live.until(lambda: h.session.tools.job_log and any("Outcome" in t for t in h.backend.texts[before:]))
        told = next(t for t in h.backend.texts[before:] if "Outcome" in t)
        result = told, list(h.ev.notices), list(h.session.tools.job_log)
        await h.session.stop()
        return result

    return live.run(main())


FOUND = {"files.find": skill("files.find", lambda: SkillResult(True, "Found 3.", {"total": 3}))}


@pytest.mark.parametrize("code", PLAN)
def test_a_job_whose_first_request_is_refused_ends_with_the_plans_words(monkeypatch, code):
    told, notices, log = job(monkeypatch, worker_model(code), FOUND)
    assert said(code) in told and "Outcome failed" in told and "could not reach its model" not in told
    message, hint = service.PROBLEMS[code][:2]
    assert [n for n in notices if n[1] == message] == [("error", message, hint)], "on the panel too, once"
    assert said(code) in log[-1][1]


def test_what_is_missing_is_not_given_as_the_reason(monkeypatch):
    """As it happened: the documents that were never made were told as documents that could not be saved."""
    model = worker_model(reply("files.find", path="x"), "voxling_allowance_used")
    told, _notices, _log = job(monkeypatch, model, FOUND, record=(["one document"], ["documents 5 of 6"]))
    assert "Outcome incomplete" in told and "documents 5 of 6" in told and "one document" in told
    assert told.index(said("voxling_allowance_used")) < told.index("documents 5 of 6")
    assert "Give no other reason" in told and "The worker says" not in told


@pytest.mark.parametrize("code", ["voxling_busy", "voxling_not_offered"])
def test_a_refusal_that_is_not_the_plans_is_not_called_one(monkeypatch, code):
    told, _notices, _log = job(monkeypatch, worker_model(code), FOUND)
    assert "plan" not in told.split("Tell the user")[0]


def test_a_refusal_from_before_the_job_is_not_its_reason(monkeypatch):
    service.problem(refusal("voxling_allowance_used"), 402)
    service._stop = (time.perf_counter() - 60, *service._stop[1:])
    told, notices, _log = job(monkeypatch, worker_model("voxling_busy"), FOUND)
    assert "allowance" not in told and not any("allowance" in n[1] for n in notices)


def test_a_job_that_worked_after_all_says_nothing_of_the_plan(monkeypatch):
    def do():
        service.problem(refusal("voxling_allowance_used"), 402)  # one question of it, which another answer made up for
        return SkillResult(True, "Found 3.", {"total": 3}, verified=True)

    model = worker_model(reply("files.find", path="x"), reply(job_worker.FINISH, ok=True, summary="There are 3."))
    told, _notices, _log = job(monkeypatch, model, {"files.find": skill("files.find", do)}, record=(["3 files"], []))
    assert "Outcome verified" in told and "allowance" not in told


@pytest.mark.parametrize("ok", [True, False])
def test_a_step_whose_own_model_was_refused_says_why(ok):
    """A skill only sees that no summary came. It is told with the plan's words, whatever it says itself."""
    def do():
        service.problem(refusal("voxling_allowance_used"), 402)
        return SkillResult(ok, "The text model wrote no summary (it did not answer in time).")

    async def main():
        h = live.make(skills={"files.find": skill("files.find", do), "files.list": skill("files.list", lambda: SkillResult(True, "2 files."))},
                      live_job_brain=False)
        await h.session.start()
        out = await h.session.tools.call("skill", {"name": "files.find", "args": {"path": "x"}})
        assert out["plan_stopped"].startswith(said("voxling_allowance_used"))
        assert ("error", *service.PROBLEMS["voxling_allowance_used"][:2]) in h.ev.notices
        after = await h.session.tools.call("skill", {"name": "files.list", "args": {"path": "x"}})
        assert "plan_stopped" not in after
        await h.session.stop()

    live.run(main())


def test_a_screen_job_that_the_plan_stops_says_so():
    from voxling.brain.computer_use import ComputerUseError
    from tests.test_screen_worker import Script, _live

    class Refused(Script):
        async def next(self, text, pictures):
            raise ComputerUseError(str(service.problem(refusal("voxling_key_inactive"), 403)))

    async def main():
        h = _live()
        await h.session.start()
        h.session.tools._screen_client = lambda: Refused([])
        await live.call_tool(h, "screen_job", op="start", text="move the chart title down")
        await live.until(lambda: any("screen job did not work" in t for t in h.backend.texts))
        told = next(t for t in h.backend.texts if "screen job did not work" in t)
        assert f"The user's Voxling plan stopped it: {said('voxling_key_inactive')}" in told
        assert told.count(service.PROBLEMS["voxling_key_inactive"][0]) == 1
        assert ("error", *service.PROBLEMS["voxling_key_inactive"][:2]) in h.ev.notices
        await h.session.stop()

    live.run(main())


def test_a_picture_that_has_no_room_keeps_its_own_words():
    from voxling.skills import images

    began = time.perf_counter()
    images._error(402, json.dumps(refusal("voxling_allowance_used")).encode(), "Voxling")
    message, _hint = service.plan_stop(began)
    assert message == "There isn't enough of this month's Voxling allowance left to make a picture."


# --------------------------------------------------------------------------- what the log says


def test_the_log_names_the_kind_of_error_and_never_its_text(caplog):
    refused = service.problem(refusal("voxling_not_offered"), 400)
    assert error_kind(refused) == "ProviderError, HTTP 400, invalid, voxling_not_offered"
    assert error_kind(make_error("Dear diary", status=500, code="two words, from a page")) == "ProviderError, HTTP 500"
    assert error_kind(TimeoutError("Dear diary")) == "TimeoutError"

    async def ask(_messages):
        raise ProviderError("Dear diary", status=503)

    with caplog.at_level(logging.INFO, "voxling.live"):
        verdict = asyncio.run(judge.judge(judge.Evidence("Is it done?", b"\xff\xd8\xff"), decider=None, ask_vision=ask, strict=True))
    assert verdict.answer == "unsure"
    assert "the vision model failed (ProviderError, HTTP 503)" in caplog.text and "diary" not in caplog.text


def test_the_second_look_of_a_screen_job_says_what_went_wrong(caplog, monkeypatch):
    from voxling.brain import screen_worker

    async def quick(*_a):
        return 0.95  # sure enough to stand, not to need no second look

    monkeypatch.setattr(screen_worker, "decided_done", quick)

    def make_provider(_spec):
        raise service.problem(refusal("voxling_not_offered"), 400)

    check = screen_worker.model_checker(make_provider, "gemini:x", decider=lambda: None)
    with caplog.at_level(logging.INFO):
        assert asyncio.run(check("the job", None, None, "")) == ("yes", "")
    assert "did not answer (ProviderError, HTTP 400, invalid, voxling_not_offered)" in caplog.text


def test_no_check_asks_for_a_model_that_is_retired():
    from voxling.brain.live.resolve import STRONGER_VISION
    from voxling.brain.live.tools import CHECK_MODEL_GEMINI

    assert "gemini:gemini-3.5-flash" not in {CHECK_MODEL_GEMINI, *STRONGER_VISION.values()}
