"""Generate one image with the selected service for an in-memory Mac preview."""
from __future__ import annotations

import asyncio
import base64
from io import BytesIO

from PIL import Image

from ..core.redact import remember_secret, scrub
from ..core.text import N_, fmt
from ..skills import images


MAX_PROMPT_LENGTH = 6000
IMAGE_PROVIDERS = {"gemini": "Gemini", "openai": "OpenAI"}
IMAGE_RATIOS = tuple(images._SIZES)


class ImageGenerationError(RuntimeError):
    """A user-facing error that excludes raw provider data."""


def generate_image(key: str, prompt: str, *, provider: str = "gemini", ratio: str = "1:1") -> bytes:
    """Run one approved request on a background thread."""
    service = IMAGE_PROVIDERS.get(provider)
    if service is None:
        raise ImageGenerationError(N_("Choose Gemini or OpenAI to generate an image."))
    if ratio not in IMAGE_RATIOS:
        raise ImageGenerationError(N_("Choose a supported image aspect ratio."))
    key = key.strip()
    prompt = prompt.strip()
    if not key:
        raise ImageGenerationError(fmt("Add a {service} API key to generate an image.", service=service))
    if not prompt:
        raise ImageGenerationError(N_("Describe the image you want to generate."))
    if len(prompt) > MAX_PROMPT_LENGTH:
        raise ImageGenerationError(fmt("Use up to {n} characters for the image prompt.", n=f"{MAX_PROMPT_LENGTH:,}"))
    remember_secret(key)
    if key in prompt or scrub(prompt) != prompt:
        raise ImageGenerationError(N_("Remove private keys or numbers from the image prompt before sending it."))

    try:
        encoded = asyncio.run(images._request(prompt, ratio, provider, key))
    except images.Refused as error:
        raise ImageGenerationError(scrub(error.message)) from None
    except Exception:
        raise ImageGenerationError(N_("Voxling could not finish the image request.")) from None

    try:
        png = base64.b64decode(encoded, validate=True)
        with Image.open(BytesIO(png), formats=("PNG",)) as image:
            if not 0 < image.width * image.height <= images._MAX_PIXELS or image.is_animated:
                raise ValueError("Expected one small still image.")
            with image.convert("RGBA") as clean, BytesIO() as buffer:
                clean.info.clear()
                clean.save(buffer, format="PNG")
                return buffer.getvalue()
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        raise ImageGenerationError(fmt("{service} returned no usable PNG.", service=service)) from None
