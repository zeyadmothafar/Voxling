"""Image generation through fake HTTP and temporary user folders."""
from __future__ import annotations

import asyncio
import base64
import io
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from vayke.skills import images
from vayke.skills.base import REGISTRY
from vayke.skills.runner import DraftTracker, SkillRunner


PROMPT = "A watercolor fox under a street lamp"
OPENAI_KEY = "mock-openai-api-key"
GEMINI_KEY = "mock-gemini-api-key"


@pytest.fixture
def png():
    data = io.BytesIO()
    Image.new("RGB", (3, 2), "orange").save(data, "PNG")
    return data.getvalue()


@pytest.fixture
def http(monkeypatch):
    def install(handler):
        calls = []

        def handle(request):
            calls.append(request)
            return handler(request)

        monkeypatch.setattr(images, "new_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
        return calls

    return install


def runner(home, *, provider="gemini:chat", openai=OPENAI_KEY, gemini=GEMINI_KEY, confirmations=True):
    for name in ("Desktop", "Documents", "Pictures"):
        (home / name).mkdir(exist_ok=True)
    return SkillRunner(SimpleNamespace(provider=provider, confirmations=confirmations),
                       secrets={"openai": openai, "gemini": gemini}, home=home, registry=REGISTRY)


def encode(png):
    return base64.b64encode(png).decode("ascii")


def openai_response(png):
    return httpx.Response(200, json={"data": [{"b64_json": encode(png)}]})


async def approve(_request):
    return True


def generate(r, args, *, confirm=approve, mode="background"):
    return asyncio.run(r.call("images.generate", {"prompt": PROMPT, **args}, mode=mode, confirm=confirm))


def test_openai_confirms_then_saves_one_png_via_the_official_endpoint(tmp_path, http, png):
    calls = http(lambda _: openai_response(png))
    r = runner(tmp_path, provider="openai:chat", confirmations=False)
    path = tmp_path / "Desktop" / "fox.png"

    async def confirm(request):
        assert calls == [] and not path.exists()
        assert request["kind"] == "network" and "OpenAI" in request["detail"]
        assert "credit" in request["detail"] and str(path) in request["title"]
        return True

    result = generate(r, {"path": r"Desktop\fox.png", "aspect_ratio": "3:2"}, confirm=confirm)
    assert result["status"] == "done" and result["risk"] == "confirm"
    assert result["data"] == {"path": str(path), "provider": "openai", "model": "gpt-image-2.6-flare",
                              "width": 3, "height": 2}
    assert path.read_bytes() == png
    request, = calls
    assert str(request.url) == "https://api.openai.com/v1/images/generations"
    assert request.headers["Authorization"] == f"Bearer {OPENAI_KEY}"
    assert json.loads(request.content) == {"model": "gpt-image-2.6-flare", "prompt": PROMPT, "n": 1,
                                           "output_format": "png", "size": "1536x1024", "quality": "medium"}


def test_gemini_uses_final_image_and_disables_interaction_storage(tmp_path, http, png):
    fake = {"status": "completed", "steps": [
        {"type": "thought", "content": [{"type": "image", "mime_type": "image/png", "data": "unused"}]},
        {"type": "model_output", "content": [{"type": "text", "text": "here it is"},
                                              {"type": "image", "mime_type": "image/png", "data": encode(png)}]},
    ]}
    calls = http(lambda _: httpx.Response(200, json=fake))
    r = runner(tmp_path, provider="google:chat")

    first = generate(r, {})
    assert generate(r, {}) == first and len(calls) == 1  # a tool replay in the same request
    r.drafts = DraftTracker("Generate another one")
    second = generate(r, {})
    assert first["ok"] and second["ok"]
    saved = [Path(result["data"]["path"]) for result in (first, second)]
    assert saved[0] != saved[1] and all(path.parent == tmp_path / "Pictures" / "Vayke" for path in saved)
    assert all(path.read_bytes() == png for path in saved)
    assert len(calls) == 2
    request = calls[0]
    assert str(request.url) == "https://generativelanguage.googleapis.com/v1beta/interactions"
    assert request.headers["x-goog-api-key"] == GEMINI_KEY and request.headers["Api-Revision"] == "2026-05-20"
    assert json.loads(request.content) == {"model": "gemini-nano-banana-3", "input": PROMPT, "store": False,
                                           "response_format": {"type": "image", "mime_type": "image/png",
                                                               "aspect_ratio": "1:1", "image_size": "1K"}}


def test_uses_available_key_only_when_provider_was_omitted(tmp_path, http, png):
    calls = http(lambda _: openai_response(png))
    r = runner(tmp_path, gemini="")
    explicit = generate(r, {"provider": "gemini"})
    assert not explicit["ok"] and "Google Gemini API key" in explicit["summary"] and not calls
    available = generate(r, {})
    assert available["ok"] and available["data"]["provider"] == "openai" and len(calls) == 1


def test_declining_or_practicing_never_calls_the_image_api(tmp_path, http, png):
    calls = http(lambda _: openai_response(png))
    r = runner(tmp_path, provider="openai:chat")

    async def decline(_request):
        return False

    assert generate(r, {}, confirm=decline)["status"] == "declined"
    assert generate(r, {}, mode="dry-run")["status"] == "practice"
    assert not calls and not (tmp_path / "Pictures" / "Vayke").exists()


def test_rejects_existing_or_protected_destination_before_posting(tmp_path, http, png):
    calls = http(lambda _: openai_response(png))
    r = runner(tmp_path, provider="openai:chat")
    path = tmp_path / "Desktop" / "fox.png"
    path.write_bytes(b"existing image")
    existing = generate(r, {"path": str(path)})
    assert not existing["ok"] and "already exists" in existing["summary"]
    protected = tmp_path / ".ssh"
    protected.mkdir()
    assert not generate(r, {"path": str(protected / "fox.png")})["ok"]
    assert not calls and path.read_bytes() == b"existing image"


def test_preserves_a_file_created_while_the_api_is_running(tmp_path, http, png):
    r = runner(tmp_path, provider="openai:chat")
    destination = tmp_path / "Desktop" / "race.png"

    def collide(_request):
        destination.write_bytes(b"new file from another app")
        return openai_response(png)

    calls = http(collide)
    result = generate(r, {"path": str(destination)})
    assert not result["ok"] and "already exists" in result["summary"]
    assert len(calls) == 1 and destination.read_bytes() == b"new file from another app"
    assert list(destination.parent.iterdir()) == [destination]


def test_http_error_is_private_and_never_retried_or_rerouted(tmp_path, http):
    remote_message = f"Card error for {OPENAI_KEY}, request prompt: {PROMPT}"
    calls = http(lambda _: httpx.Response(429, json={"error": {"message": remote_message}}))
    result = generate(runner(tmp_path, provider="openai:chat"), {})
    assert not result["ok"] and "quota or credit" in result["summary"]
    assert OPENAI_KEY not in str(result) and PROMPT not in str(result)
    assert not (tmp_path / "Pictures" / "Vayke").exists() and len(calls) == 1


def test_rejects_invalid_image_and_prompt_containing_a_saved_key(tmp_path, http):
    calls = http(lambda _: openai_response(b"This is not a PNG"))
    r = runner(tmp_path, provider="openai:chat")
    assert not generate(r, {"prompt": f"An image of {OPENAI_KEY}"})["ok"] and not calls
    result = generate(r, {})
    assert not result["ok"] and "no usable PNG" in result["summary"]
    assert not (tmp_path / "Pictures" / "Vayke").exists() and len(calls) == 1
