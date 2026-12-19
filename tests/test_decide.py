"""The decision models: Google's Decisions API (against a fake server) and the generative fallback."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from voxling.brain.decide import Answer, GenerativeDecider, GoogleDecisions, Question, make_decider
from voxling.core.config import Settings
from voxling.core.types import ProviderError

KEY = "AIzaFAKE-decisions-key-DO-NOT-LEAK"
QS = [
    Question("step_done", "yes_no", "Is the file saved?"),
    Question("dialog", "choice", "Which dialog is open?", options={"none": "No dialog", "save_as": "Save As"}),
]


def run(coro):
    return asyncio.run(coro)


def fake_google(seen: dict, status: int = 200, answers: dict | None = None) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("x-goog-api-key")
        seen["body"] = json.loads(request.content)
        if status != 200:
            return httpx.Response(status, json={"error": {"code": "safety", "message": "no"}})
        return httpx.Response(200, json={"answers": answers or {
            "step_done": {"type": "noul", "noul": 0.91, "confidence": 0.91},
            "dialog": {"type": "choice", "choice": "none", "probabilities": {"none": 0.97, "save_as": 0.03},
                       "confidence": 0.97}}, "usage": {"total_input_tokens": 418, "total_output_tokens": 0}})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_google_sends_one_request_with_the_screenshot_and_every_question():
    seen: dict = {}

    async def main():
        d = GoogleDecisions(KEY, client=fake_google(seen))
        return await d.ask(b"\xff\xd8jpeg", "A screenshot.", QS)

    out = run(main())
    assert seen["url"].endswith("/v1beta/decisions") and seen["key"] == KEY
    body = seen["body"]
    assert body["model"] == "gemini-decision-2"
    assert body["input"][0] == {"type": "text", "text": "A screenshot.\n"}
    assert body["input"][1]["type"] == "image" and body["input"][1]["mime_type"] == "image/jpeg"
    assert body["questions"]["step_done"] == {"type": "noul", "instructions": "Is the file saved?"}
    assert body["questions"]["dialog"]["criteria"] == {"none": "No dialog", "save_as": "Save As"}
    assert out["step_done"].said_yes and out["step_done"].yes == pytest.approx(0.91)
    assert out["dialog"].choice == "none" and out["dialog"].confidence == pytest.approx(0.97)


def test_google_errors_are_plain_and_never_show_the_key():
    for status, words in ((403, "did not accept"), (429, "quota"), (500, "could not answer")):
        async def main(status=status):
            d = GoogleDecisions(KEY, client=fake_google({}, status=status))
            with pytest.raises(ProviderError) as err:
                await d.ask(None, "", QS[:1])
            return err.value

        err = run(main())
        assert words in str(err) and KEY not in str(err) and KEY not in repr(err)
    assert KEY not in repr(GoogleDecisions(KEY))


class FakeChat:
    model = "fast-model"

    def __init__(self, reply: str):
        self.reply = reply
        self.seen = None

    async def stream(self, messages, *, max_tokens=1200, effort="low"):
        self.seen = messages
        yield self.reply


def test_the_generative_fallback_reads_one_line_per_question():
    chat = FakeChat("step_done: no\ndialog: save_as")
    out = run(GenerativeDecider(chat).ask(b"jpeg", "", QS))
    assert out["step_done"].yes == 0.0 and not out["step_done"].said_yes
    assert out["dialog"].choice == "save_as"
    assert chat.seen[1].images == [b"jpeg"]
    unsure = run(GenerativeDecider(FakeChat("step_done: unsure")).ask(None, "", QS[:1]))
    assert unsure["step_done"].yes == 0.5


def test_make_decider_prefers_google_with_a_gemini_key_and_falls_back_without():
    class Secrets:
        def __init__(self, keys): self.keys = keys
        def get(self, name): return self.keys.get(name)

    s = Settings()
    made = []
    mk = lambda spec: made.append(spec) or FakeChat("")  # noqa: E731
    fast = lambda spec: "gemini:gemini-3.5-flash-lite"  # noqa: E731
    assert isinstance(make_decider(s, Secrets({"gemini": KEY}), mk, fast), GoogleDecisions)
    assert isinstance(make_decider(s, Secrets({}), mk, fast), GenerativeDecider)
    s.decider = "generative"
    assert isinstance(make_decider(s, Secrets({"gemini": KEY}), mk, fast), GenerativeDecider)
    s.decider = "google"
    with pytest.raises(ProviderError):
        make_decider(s, Secrets({}), mk, fast)


# --------------------------------------------------------------------------- every backend, against a fake server

import base64  # noqa: E402
import io  # noqa: E402
import logging  # noqa: E402

from voxling.brain.decide import (  # noqa: E402
    OpenAIDecisions, SystemOneDecisions, ask_or_none, cloudflare_decider, decision_backend, ollama_decider,
    openrouter_decider, run_test, sample_image, yes_no_verdict,
)

JPEG = b"\xff\xd8tiny-jpeg"
B64 = base64.b64encode(JPEG).decode()


def fake_server(seen: dict, reply=None, status: int = 200) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        if isinstance(reply, Exception):
            raise reply
        if status != 200:
            return httpx.Response(status, json={"error": {"message": "nope"}})
        return httpx.Response(200, json=reply)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_openai_request_body_and_answers_in_question_order():
    seen: dict = {}
    reply = {"answers": [
        {"type": "predicate", "name": "step_done", "probability": 0.83},
        {"type": "choice", "name": "dialog", "choice": "save_as",
         "probabilities": [{"value": "none", "probability": 0.1}, {"value": "save_as", "probability": 0.9}],
         "confidence": 0.9},
    ], "usage": {"input_tokens": 300}}

    async def main():
        d = OpenAIDecisions(KEY, client=fake_server(seen, reply))
        return await d.ask(JPEG, "A screenshot.", QS)

    out = run(main())
    assert seen["url"] == "https://api.openai.com/v1/decisions"
    assert seen["headers"]["authorization"] == f"Bearer {KEY}"
    assert seen["body"] == {
        "model": "gpt-6-luna",
        "input": [{"role": "user", "content": [
            {"type": "input_text", "text": "A screenshot."},
            {"type": "input_image", "image_url": f"data:image/jpeg;base64,{B64}", "detail": "low"}]}],
        "questions": [
            {"type": "predicate", "name": "step_done", "instructions": "Is the file saved?"},
            {"type": "choice", "name": "dialog", "instructions": "Which dialog is open?",
             "choices": [{"value": "none", "description": "No dialog"}, {"value": "save_as", "description": "Save As"}]},
        ],
    }
    assert out["step_done"].yes == pytest.approx(0.83) and out["step_done"].said_yes
    assert out["dialog"].choice == "save_as" and out["dialog"].probabilities == {"none": 0.1, "save_as": 0.9}


def test_openai_refusal_is_unsure_and_scores_send_levels():
    seen: dict = {}
    reply = {"answers": [{"type": "refusal", "name": "step_done"},
                         {"type": "score", "name": "busy", "score": 1.0, "confidence": 0.7,
                          "probabilities": [{"label": "calm", "probability": 0.3}, {"label": "busy", "probability": 0.7}]}]}
    qs = [QS[0], Question("busy", "score", "How busy is the screen?", levels=["calm", "busy"])]
    out = run(OpenAIDecisions(KEY, client=fake_server(seen, reply)).ask(None, "", qs))
    assert seen["body"]["questions"][1]["levels"] == [{"label": "calm"}, {"label": "busy"}]
    assert seen["body"]["input"][0]["content"] == [{"type": "input_text", "text": "(no screen)"}]
    assert out["step_done"].refused and out["step_done"].yes == 0.5 and yes_no_verdict(out["step_done"]) == "unsure"
    assert out["busy"].score == 1.0


SYSTEM_ONE_ANSWERS = {
    "step_done": {"type": "noul", "noul": 0.12},
    "dialog": {"type": "choice", "choice": "none", "probabilities": {"none": 0.95, "save_as": 0.05}, "confidence": 0.95},
}


def test_cloudflare_workers_ai_body_envelope_and_url():
    seen: dict = {}
    reply = {"result": {"answers": SYSTEM_ONE_ANSWERS, "usage": {}}, "success": True, "errors": [], "messages": []}
    qs = [Question("step_done", "yes_no", "Is the file saved?", yes_means="Title has no star"), QS[1]]

    async def main():
        d = cloudflare_decider("cf-TOKEN-secret", "0123abcd", client=fake_server(seen, reply))
        return await d.ask(JPEG, "A screenshot.", qs)

    out = run(main())
    assert seen["url"] == ("https://api.cloudflare.com/client/v4/accounts/0123abcd/ai/run/@cf/cloudflare/clef-flash")
    assert seen["headers"]["authorization"] == "Bearer cf-TOKEN-secret"
    assert seen["body"] == {
        "state": "A screenshot.",
        "images": [f"data:image/jpeg;base64,{B64}"],
        "questions": {
            "step_done": {"type": "noul", "instructions": "Is the file saved?",
                          "criteria": {"true": "Title has no star", "false": "No"}},
            "dialog": {"type": "choice", "instructions": "Which dialog is open?",
                       "criteria": {"none": "No dialog", "save_as": "Save As"}},
        },
    }
    assert out["step_done"].yes == pytest.approx(0.12) and yes_no_verdict(out["step_done"]) == "no"
    assert out["dialog"].choice == "none" and out["dialog"].confidence == pytest.approx(0.95)


def test_cloudflare_failure_envelope_needs_account_and_never_leaks_the_token():
    reply = {"result": None, "success": False, "errors": [{"code": 5006, "message": "bad input"}]}
    with pytest.raises(ProviderError) as err:
        run(cloudflare_decider("cf-TOKEN-secret", "acct", client=fake_server({}, reply)).ask(JPEG, "", QS[:1]))
    assert "Cloudflare" in str(err.value) and "cf-TOKEN-secret" not in str(err.value)
    for status in (401, 413, 429, 500):
        with pytest.raises(ProviderError) as err:
            run(cloudflare_decider("cf-TOKEN-secret", "acct", client=fake_server({}, status=status)).ask(JPEG, "", QS[:1]))
        assert "cf-TOKEN-secret" not in str(err.value) + repr(err.value) + str(getattr(err.value, "hint", ""))
    with pytest.raises(ProviderError) as err:
        cloudflare_decider("cf-TOKEN-secret", "")
    assert "account ID" in str(err.value)
    with pytest.raises(ProviderError):
        cloudflare_decider("cf-TOKEN-secret", "../../evil")
    assert "cf-TOKEN-secret" not in repr(cloudflare_decider("cf-TOKEN-secret", "acct"))


def big_jpeg() -> bytes:
    import random

    from PIL import Image

    rnd = random.Random(1)
    im = Image.frombytes("RGB", (1280, 720), bytes(rnd.getrandbits(8) for _ in range(1280 * 720 * 3)))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=95)
    return out.getvalue()


def test_clef_images_are_shrunk_under_the_workers_ai_limit_and_state_is_clipped():
    jpeg = big_jpeg()
    assert len(jpeg) > 300_000
    seen: dict = {}
    reply = {"result": {"answers": SYSTEM_ONE_ANSWERS}, "success": True}
    run(cloudflare_decider("t", "acct", client=fake_server(seen, reply)).ask(jpeg, "x" * 20000, QS))
    sent = seen["body"]["images"][0]
    assert sent.startswith("data:image/jpeg;base64,")
    assert len(base64.b64decode(sent.split(",", 1)[1])) <= 300_000
    assert len(seen["body"]["state"]) <= 6000


def test_openrouter_puts_the_image_in_a_state_array():
    seen: dict = {}

    async def main():
        d = openrouter_decider("sk-or-secret", client=fake_server(seen, {"answers": SYSTEM_ONE_ANSWERS}))
        return await d.ask(JPEG, "A screenshot.", QS)

    out = run(main())
    assert seen["url"] == "https://openrouter.ai/api/v1/decisions"
    assert seen["headers"]["authorization"] == "Bearer sk-or-secret"
    body = seen["body"]
    assert body["model"] == "google/gemini-decision-2"
    assert body["state"] == ["A screenshot.", {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{B64}"}}]
    assert "images" not in body and set(body["questions"]) == {"step_done", "dialog"}
    assert out["dialog"].choice == "none"


def test_ollama_sends_raw_base64_to_this_pc_and_refusals_are_unsure():
    seen: dict = {}
    reply = {"answers": {"step_done": {"type": "refusal"}, "dialog": {"type": "refusal"}}}
    d = ollama_decider(base_url="http://localhost:11434/v1", client=fake_server(seen, reply))
    out = run(d.ask(JPEG, "", QS))
    assert seen["url"] == "http://localhost:11434/v1/systemone"
    assert "authorization" not in seen["headers"]
    assert seen["body"]["model"] == "clef-flash" and seen["body"]["images"] == [B64]
    assert seen["body"]["state"] == "A screenshot of a Windows PC."
    assert out["step_done"].refused and yes_no_verdict(out["step_done"]) == "unsure"
    assert out["dialog"].choice is None and out["dialog"].confidence == 0.0


def test_ollama_errors_say_what_to_do():
    with pytest.raises(ProviderError) as err:
        run(ollama_decider(client=fake_server({}, status=404)).ask(JPEG, "", QS[:1]))
    assert "clef-flash" in str(err.value) and "ollama pull clef-flash" in err.value.hint
    with pytest.raises(ProviderError) as err:
        run(ollama_decider(client=fake_server({}, httpx.ConnectError("refused"))).ask(JPEG, "", QS[:1]))
    assert "Ollama" in str(err.value) and "Start Ollama" in err.value.hint
    with pytest.raises(ProviderError) as err:
        run(openrouter_decider("sk-or", client=fake_server({}, httpx.ReadTimeout("slow"))).ask(JPEG, "", QS[:1]))
    assert "in time" in str(err.value)


def test_unreadable_answers_are_a_plain_error():
    for d in (OpenAIDecisions(KEY, client=fake_server({}, {"nothing": 1})),
              openrouter_decider(KEY, client=fake_server({}, {"answers": []})),
              GoogleDecisions(KEY, client=fake_server({}, {"answers": None}))):
        with pytest.raises(ProviderError) as err:
            run(d.ask(JPEG, "", QS[:1]))
        assert "could not read" in str(err.value) and KEY not in str(err.value)


def test_every_backend_logs_one_line_with_the_count_and_time(caplog):
    caplog.set_level(logging.INFO, logger="voxling.decide")
    run(openrouter_decider(KEY, client=fake_server({}, {"answers": SYSTEM_ONE_ANSWERS})).ask(JPEG, "", QS))
    lines = [r.getMessage() for r in caplog.records if r.name == "voxling.decide"]
    assert any(line.startswith("decision: 2 question(s) in ") and " ms " in line for line in lines)
    assert all(KEY not in line for line in lines)


def test_ask_or_none_falls_back_with_a_warning(caplog):
    caplog.set_level(logging.WARNING, logger="voxling.decide")
    d = GoogleDecisions(KEY, client=fake_google({}, status=403))
    assert run(ask_or_none(d, JPEG, "", QS[:1])) is None
    assert any("using the chat model" in r.getMessage() for r in caplog.records)
    assert all(KEY not in r.getMessage() for r in caplog.records)
    ok = run(ask_or_none(GoogleDecisions(KEY, client=fake_google({})), JPEG, "", QS))
    assert ok["step_done"].said_yes


class Secrets:
    def __init__(self, keys): self.keys = keys
    def get(self, name): return self.keys.get(name)


def test_decision_backend_for_each_setting():
    s = Settings()
    keys = Secrets({"gemini": KEY, "openai": "sk-openai", "cloudflare": "cf-tok", "openrouter": "sk-or"})
    assert isinstance(decision_backend(s, keys), GoogleDecisions)
    assert decision_backend(s, Secrets({})) is None  # auto without a Gemini key: the chat model
    s.decider = "openai"
    assert isinstance(decision_backend(s, keys), OpenAIDecisions)
    with pytest.raises(ProviderError):
        decision_backend(s, Secrets({}))
    s.decider, s.cloudflare_account_id, s.decider_model = "cloudflare", "acct1", "clef"
    d = decision_backend(s, keys)
    assert isinstance(d, SystemOneDecisions) and d.url().endswith("/accounts/acct1/ai/run/@cf/cloudflare/clef")
    s.decider, s.decider_model = "openrouter", ""
    assert decision_backend(s, keys).model == "google/gemini-decision-2"
    s.decider = "ollama"
    assert decision_backend(s, Secrets({})).url() == "http://localhost:11434/v1/systemone"
    s.base_urls = {"ollama": "http://192.168.1.5:11434"}
    with pytest.raises(ProviderError):  # plain http to another machine is refused
        decision_backend(s, Secrets({}))
    s.decider = "generative"
    assert decision_backend(s, keys) is None


def test_the_settings_test_asks_one_question_about_a_drawn_picture(monkeypatch):
    from PIL import Image

    im = Image.open(io.BytesIO(sample_image()))
    assert im.size == (96, 96)
    seen: dict = {}

    class Fake(GoogleDecisions):
        async def ask(self, jpeg, context, questions):
            seen["q"] = [q.text for q in questions]
            seen["jpeg"] = jpeg[:2]
            return {"red": Answer("yes_no", yes=0.97, confidence=0.97)}

    import voxling.brain.decide as decide

    monkeypatch.setattr(decide, "GoogleDecisions", Fake)
    ok, ms, name = run(run_test(Settings(), Secrets({"gemini": KEY})))
    assert ok and ms >= 0 and name.startswith("google:")
    assert seen == {"q": ["Is the picture mostly red?"], "jpeg": b"\xff\xd8"}
    s = Settings()
    s.decider = "cloudflare"
    ok, ms, message = run(run_test(s, Secrets({})))
    assert not ok and "Cloudflare needs a key" in message
