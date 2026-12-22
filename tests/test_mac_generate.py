"""Exercise Mac image generation with a fake HTTP transport and in-memory PNGs."""
from __future__ import annotations

import base64
from io import BytesIO
import json
import traceback

import httpx
import pytest
from PIL import Image, PngImagePlugin

from voxling.mac.generate import MAX_PROMPT_LENGTH, ImageGenerationError, generate_image
from voxling.skills import images


KEY = "mock-gemini-mac-api-key"
PROMPT = "A watercolor fox under a street lamp"


@pytest.fixture
def http(monkeypatch):
    def install(handler):
        calls = []

        def dispatch(request):
            calls.append(request)
            return handler(request)

        monkeypatch.setattr(
            images, "new_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(dispatch))
        )
        return calls

    return install


def result(data: bytes) -> httpx.Response:
    encoded = base64.b64encode(data).decode("ascii")
    content = {"type": "image", "mime_type": "image/png", "data": encoded}
    return httpx.Response(200, json={"status": "completed", "steps": [
        {"type": "model_output", "content": [content]}
    ]})


def test_generates_one_png_without_metadata_or_automatic_save(http):
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Comment", "Provider metadata")
    png = BytesIO()
    Image.new("RGBA", (3, 2), (255, 120, 0, 150)).save(png, "PNG", pnginfo=metadata)
    calls = http(lambda _: result(png.getvalue()))

    output = generate_image(f" {KEY} ", f" {PROMPT} ")

    with Image.open(BytesIO(output), formats=("PNG",)) as image:
        assert image.size == (3, 2)
        assert image.getpixel((0, 0)) == (255, 120, 0, 150)
        assert image.info == {}
    request, = calls
    assert request.method == "POST"
    assert str(request.url) == "https://generativelanguage.googleapis.com/v1beta/interactions"
    assert request.headers["x-goog-api-key"] == KEY
    body = json.loads(request.content)
    assert body["input"] == PROMPT and body["store"] is False
    assert body["response_format"] == {
        "type": "image", "mime_type": "image/png", "aspect_ratio": "1:1", "image_size": "1K",
    }


@pytest.mark.parametrize(
    ("key", "prompt", "error"),
    [
        (" ", PROMPT, "Add a Gemini API key"),
        (KEY, " ", "Describe the image"),
        (KEY, "x" * (MAX_PROMPT_LENGTH + 1), "Use up to"),
        (KEY, f"Illustrate {KEY}", "Remove private keys"),
    ],
)
def test_invalid_input_sends_nothing(http, key, prompt, error):
    calls = http(lambda _: pytest.fail("Invalid input sent to Gemini"))
    with pytest.raises(ImageGenerationError, match=error):
        generate_image(key, prompt)
    assert not calls


def test_provider_error_has_no_raw_details_and_never_retries(http):
    calls = http(lambda _: httpx.Response(429, json={"error": {"message": f"{KEY} failed for {PROMPT}"}}))
    with pytest.raises(ImageGenerationError, match="quota or credit") as caught:
        generate_image(KEY, PROMPT)
    report = "".join(traceback.format_exception(caught.value))
    assert KEY not in report and PROMPT not in report
    assert len(calls) == 1


def test_unusable_image_never_retries(http):
    calls = http(lambda _: result(b"not an image"))
    with pytest.raises(ImageGenerationError, match="no usable PNG"):
        generate_image(KEY, PROMPT)
    assert len(calls) == 1


def test_animated_image_is_rejected(http):
    png = BytesIO()
    first = Image.new("RGB", (4, 4), "red")
    second = Image.new("RGB", (4, 4), "blue")
    first.save(png, "PNG", save_all=True, append_images=[second])
    http(lambda _: result(png.getvalue()))
    with pytest.raises(ImageGenerationError, match="no usable PNG"):
        generate_image(KEY, PROMPT)


def test_openai_uses_approved_aspect_ratio_and_one_request(http):
    png = BytesIO()
    Image.new("RGB", (6, 4), "red").save(png, "PNG")
    encoded = base64.b64encode(png.getvalue()).decode("ascii")
    calls = http(lambda _: httpx.Response(200, json={"data": [{"b64_json": encoded}]}))

    output = generate_image(KEY, PROMPT, provider="openai", ratio="3:2")

    with Image.open(BytesIO(output)) as image:
        assert image.size == (6, 4)
    request, = calls
    assert str(request.url) == "https://api.openai.com/v1/images/generations"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(request.content)
    assert body["prompt"] == PROMPT
    assert body["n"] == 1
    assert body["size"] == "1536x1024"
