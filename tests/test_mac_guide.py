"""Test typed Mac guidance with an in-memory Responses API endpoint."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from voxling.brain.providers import info
from voxling.brain.providers.openai_provider import OpenAIProvider
from voxling.core.types import Frame, ProviderError
from voxling.mac import guide


KEY = "openai-preview-test-key"
IMAGE = Frame(b"synthetic-jpeg", 100, 100, (0, 0, 100, 100))


@pytest.fixture
def sent(monkeypatch):
    requests = []

    def respond(request):
        assert request.url == "https://api.openai.com/v1/responses"
        assert request.headers["authorization"] == f"Bearer {KEY}"
        requests.append(json.loads(request.content))
        events = [
            {"type": "response.output_text.delta", "delta": "Use the menu.\nPOINT 250 500"},
            {"type": "response.completed"},
        ]
        sse = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
        return httpx.Response(200, text=sse, headers={"Content-Type": "text/event-stream"})

    def make_provider(model, *, key):
        return OpenAIProvider(model, key=key, transport=httpx.MockTransport(respond))

    monkeypatch.setattr(guide, "OpenAIProvider", make_provider)
    monkeypatch.setattr(guide, "GeminiProvider", lambda *args, **kwargs: pytest.fail("Unexpected Gemini request"))
    return requests


def test_openai_screen_guidance_with_language_and_one_request_context(sent):
    async def main():
        answer = await guide.ask(
            KEY, "Where?", IMAGE, provider="openai", language="fr-FR", context="I use the keyboard."
        )
        assert answer == guide.Answer("Use the menu.", (25, 50))
        await guide.ask(KEY, "What next?", provider="openai")

    asyncio.run(main())
    first, second = sent
    assert first["model"] == info("openai").default_model
    assert first["store"] is False
    assert "Answer in French." in first["instructions"]
    assert [turn["role"] for turn in first["input"]] == ["user"]
    screenshot, question = first["input"][0]["content"]
    assert screenshot["type"] == "input_image"
    assert screenshot["image_url"].startswith("data:image/jpeg;base64,")
    assert "I use the keyboard." in question["text"]
    assert question["text"].endswith("Where?")
    assert second["input"] == [{"role": "user", "content": [{"type": "input_text", "text": "What next?"}]}]


def test_attachment_only_informs_answer_and_context_is_bounded(sent):
    context = "A" * guide.MAX_CONTEXT_LENGTH + "extra text to omit"
    answer = asyncio.run(guide.ask(KEY, "What is this?", provider="openai", attachment=IMAGE, context=context))
    assert answer == guide.Answer("Use the menu.")
    request, = sent
    assert "user-provided image is attached" in request["instructions"]
    assert "Do not output a POINT line." in request["instructions"]
    image, question = request["input"][0]["content"]
    assert image["type"] == "input_image"
    assert context[:guide.MAX_CONTEXT_LENGTH] in question["text"]
    assert "extra text to omit" not in question["text"]


def test_guidance_requires_explicit_credentials_and_at_most_one_image(sent):
    with pytest.raises(ProviderError, match="API key for OpenAI"):
        asyncio.run(guide.ask(" ", "Where?", provider="openai"))
    with pytest.raises(ProviderError, match="screen sharing or an attached image"):
        asyncio.run(guide.ask(KEY, "Where?", IMAGE, provider="openai", attachment=IMAGE))
    assert not sent
