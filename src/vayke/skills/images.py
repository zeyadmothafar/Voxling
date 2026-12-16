"""Generate one PNG from a text prompt, using a saved cloud API key."""
from __future__ import annotations

import asyncio
import base64
import binascii
import io
import json
import ntpath
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PureWindowsPath
from typing import Any, Iterable
from uuid import uuid4

import httpx
from PIL import Image

from vayke.brain.providers.base import error_detail, new_client, read_key
from vayke.brain.providers.catalog import split_spec
from vayke.brain.providers.gemini_provider import DEFAULT_BASE_URL as GEMINI_URL
from vayke.brain.providers.openai_provider import DEFAULT_BASE_URL as OPENAI_URL
from vayke.core.redact import scrub
from vayke.core.text import N_, fmt

from .base import FunctionSkill, Risk, SkillContext, SkillResult, register
from .files import Refused, _check_name, _deny_write, _fail, _resolve


_MODELS = {"gemini": "gemini-nano-banana-3", "openai": "gpt-image-2.6-flare"}
_LABELS = {"gemini": "Google Gemini", "openai": "OpenAI"}
_SIZES = {"1:1": "1024x1024", "3:2": "1536x1024", "2:3": "1024x1536",
          "16:9": "1536x864", "9:16": "864x1536"}
_HTTP_TIMEOUT = httpx.Timeout(connect=10, read=145, write=15, pool=10)
_MAX_RESPONSE_BYTES = 32 * 1024 * 1024
_MAX_PIXELS = 8_294_400

_BAD_PATH = N_("Choose an existing folder or a new .png file for the image.")
_EXISTS = N_("An item already exists at the image path. Choose a different filename.")
_SAVE_ERROR = N_("Vayke could not save the image there. Check the folder and its permissions.")
_NO_IMAGE = N_("The image service returned no usable PNG.")
_PRIVATE_PROMPT = N_("Remove private keys or numbers from the image prompt before sending it.")


@dataclass(frozen=True)
class _Generation:
    provider: str
    destination: Path
    create_folder: bool


def _no_key(provider: str) -> str:
    if provider:
        return fmt("Save a {provider} API key in Settings > Your key to generate images.", provider=_LABELS[provider])
    return N_("Save a Gemini or OpenAI API key in Settings > Your key to generate images.")


def _provider(args: dict[str, Any], ctx: SkillContext) -> str:
    requested = args.get("provider") or ""
    if requested:
        if requested not in _MODELS:
            raise Refused(N_("Choose Gemini or OpenAI for image generation."))
        if read_key(ctx.secrets, requested):
            return requested
    else:
        preferred, _ = split_spec(getattr(ctx.settings, "provider", ""))
        candidates = dict.fromkeys((preferred, *_MODELS))
        for provider in candidates:
            if provider in _MODELS and read_key(ctx.secrets, provider):
                return provider
    raise Refused(_no_key(requested))


def _image_name() -> str:
    stamp = datetime.now().strftime("%Y-%m-%d %H%M%S")
    return f"Image {stamp}-{uuid4().hex[:12]}.png"


def _check_destination(path: Path, ctx: SkillContext) -> None:
    if path.exists() or path.is_symlink():
        raise Refused(_EXISTS)
    resolved = path.resolve()
    denied = _deny_write(resolved, ctx)
    if denied:
        raise Refused(denied.reason)
    if resolved != path or (path.parent.exists() and not path.parent.is_dir()):
        raise Refused(_SAVE_ERROR)


def _destination(raw: str, ctx: SkillContext) -> tuple[Path, bool]:
    if not raw:
        folder = (ctx.known_folder("Pictures") / "Vayke").resolve()
        return folder / _image_name(), True
    raw = raw.strip().strip("\"'")
    if not raw or PureWindowsPath(raw).drive.startswith(("\\\\.\\", "\\\\?\\")):
        raise Refused(_BAD_PATH)
    path = _resolve(ctx, raw)
    if path.is_dir():
        return path / _image_name(), False
    raw_parent, name = ntpath.split(raw)
    folder = _resolve(ctx, raw_parent) if raw_parent else ctx.known_folder("Documents").resolve()
    if Path(name).suffix.lower() != ".png" or not folder.is_dir():
        raise Refused(_BAD_PATH)
    _check_name(name)
    return folder / name, False


def _plan(args: dict[str, Any], ctx: SkillContext) -> _Generation:
    if not args["prompt"].strip():
        raise Refused(N_("Describe the image you want to generate."))
    destination, create_folder = _destination(args.get("path", ""), ctx)
    _check_destination(destination, ctx)
    provider = _provider(args, ctx)
    if scrub(args["prompt"]) != args["prompt"]:
        raise Refused(_PRIVATE_PROMPT)
    return _Generation(provider, destination, create_folder)


async def _prepare(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any] | SkillResult:
    try:
        plan = await asyncio.to_thread(_plan, args, ctx)
    except Refused as exc:
        return _fail(exc.message)
    except OSError:
        return _fail(_SAVE_ERROR)
    return {**args, "_generation": plan}


def _risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    try:
        plan = args.get("_generation") or _plan(args, ctx)
    except Refused as exc:
        return Risk("deny", exc.message, "network")
    return Risk("confirm", fmt("Send this image prompt to {provider}? Image generation may use paid API credit.",
                               provider=_LABELS[plan.provider]), "network")


def _describe(args: dict[str, Any]) -> str:
    plan = args.get("_generation")
    if plan:
        return f"Generate one image with {_LABELS[plan.provider]} and save it as {plan.destination}."
    return "Generate one image and save it as a PNG."


def _error(status: int, content: bytes, provider: str) -> Refused:
    detail, code = error_detail(content)
    reason = f"{code} {detail}".casefold()
    label = _LABELS[provider]
    if status in (401, 403) or "api_key_invalid" in reason or "api key not valid" in reason:
        return Refused(fmt("{provider} denied image access. Check your API key and project permissions.", provider=label))
    if status in (402, 429) or code == "insufficient_quota":
        return Refused(fmt("{provider} is out of quota or credit. Check your API plan and billing.", provider=label))
    if status == 404 or code == "model_not_found":
        return Refused(fmt("The {provider} image model is unavailable to this API key.", provider=label))
    if "safety" in reason or "content_policy" in reason:
        return Refused(fmt("{provider} declined the image request. Try revising the prompt.", provider=label))
    return Refused(fmt("{provider} could not complete image generation (HTTP {status}).", provider=label, status=status))


def _objects(value: Any) -> Iterable[dict[str, Any]]:
    if isinstance(value, list):
        yield from (item for item in value if isinstance(item, dict))


def _output(payload: dict[str, Any], provider: str) -> str:
    if provider == "openai":
        for item in _objects(payload.get("data")):
            encoded = item.get("b64_json")
            if isinstance(encoded, str) and encoded:
                return encoded
    elif payload.get("status") == "completed":
        for step in _objects(payload.get("steps")):
            if step.get("type") != "model_output":
                continue
            for item in _objects(step.get("content")):
                encoded = item.get("data")
                if item.get("type") == "image" and item.get("mime_type") == "image/png" and isinstance(encoded, str) and encoded:
                    return encoded
    raise Refused(_NO_IMAGE)


async def _request(prompt: str, ratio: str, provider: str, key: str) -> str:
    model = _MODELS[provider]
    if provider == "openai":
        url = f"{OPENAI_URL}/images/generations"
        headers = {"Authorization": f"Bearer {key}"}
        body = {"model": model, "prompt": prompt, "n": 1, "output_format": "png", "size": _SIZES[ratio],
                "quality": "medium"}
    else:
        url = f"{GEMINI_URL}/interactions"
        headers = {"x-goog-api-key": key, "Api-Revision": "2026-05-20"}
        body = {"model": model, "input": prompt, "store": False,
                "response_format": {"type": "image", "mime_type": "image/png", "aspect_ratio": ratio,
                                    "image_size": "1K"}}
    # One POST per approved call. A failed response can still correspond to a billable generation.
    content = bytearray()
    try:
        async with new_client() as client:
            async with client.stream("POST", url, headers=headers, json=body, timeout=_HTTP_TIMEOUT) as response:
                status = response.status_code
                async for chunk in response.aiter_bytes():
                    if len(content) + len(chunk) > _MAX_RESPONSE_BYTES:
                        raise Refused(_NO_IMAGE)
                    content.extend(chunk)
    except httpx.TimeoutException:
        raise Refused(N_("The image service took too long to respond. Check before requesting another image.")) from None
    except httpx.HTTPError:
        raise Refused(N_("Vayke lost its connection to the image service. Check before requesting another image.")) from None
    if not 200 <= status < 300:
        raise _error(status, bytes(content), provider)
    try:
        payload = json.loads(content)
    except ValueError:
        raise Refused(_NO_IMAGE) from None
    if not isinstance(payload, dict):
        raise Refused(_NO_IMAGE)
    return _output(payload, provider)


def _save(encoded: str, plan: _Generation, ctx: SkillContext) -> tuple[int, int]:
    try:
        png = base64.b64decode(encoded, validate=True)
        with Image.open(io.BytesIO(png), formats=("PNG",)) as image:
            width, height = image.size
            if not 0 < width * height <= _MAX_PIXELS:
                raise Refused(_NO_IMAGE)
            image.verify()
    except (binascii.Error, ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        raise Refused(_NO_IMAGE) from None

    path = plan.destination
    _check_destination(path, ctx)
    if plan.create_folder:
        path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".vayke-image-", suffix=".tmp", delete=False) as out:
            temp = Path(out.name)
            out.write(png)
        # Windows rename and POSIX hard-link both publish a finished file without replacing a race winner.
        if os.name == "nt":
            temp.rename(path)
        else:
            os.link(temp, path)
    except FileExistsError:
        raise Refused(_EXISTS) from None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return width, height


async def generate(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    try:
        plan = args.get("_generation") or await asyncio.to_thread(_plan, args, ctx)
        await asyncio.to_thread(_check_destination, plan.destination, ctx)
        key = await asyncio.to_thread(read_key, ctx.secrets, plan.provider)
        if not key:
            raise Refused(_no_key(plan.provider))
        prompt = args["prompt"].strip()
        if scrub(prompt) != prompt:
            raise Refused(_PRIVATE_PROMPT)
        encoded = await _request(prompt, args.get("aspect_ratio") or "1:1", plan.provider, key)
        width, height = await asyncio.to_thread(_save, encoded, plan, ctx)
    except Refused as exc:
        return _fail(exc.message)
    except OSError:
        return _fail(_SAVE_ERROR)
    return SkillResult(True, f'Generated one image with {_LABELS[plan.provider]} and saved it as "{plan.destination}".',
                       {"path": str(plan.destination), "provider": plan.provider, "model": _MODELS[plan.provider],
                        "width": width, "height": height})


register(FunctionSkill(
    "images.generate",
    "Generate one image from a text description with a saved Gemini or OpenAI API key and save it as a PNG.",
    {"type": "object", "properties": {
        "prompt": {"type": "string", "minLength": 1, "maxLength": 6000,
                   "description": "Describe the image to generate."},
        "provider": {"type": "string", "enum": list(_MODELS),
                     "description": "Use only when the user asks for a provider. Otherwise use an available saved key."},
        "path": {"type": "string", "minLength": 1, "maxLength": 1024,
                 "description": "Existing folder or new .png path. Default is a unique PNG in Pictures\\Vayke."},
        "aspect_ratio": {"type": "string", "enum": list(_SIZES), "description": "Default: 1:1 (square)."},
    }, "required": ["prompt"], "additionalProperties": False},
    generate, describe_fn=_describe, risk_fn=_risk, prepare_fn=_prepare,
))
