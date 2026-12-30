"""Generate one PNG from a text prompt, using a saved cloud API key."""
from __future__ import annotations

import asyncio
import base64
import binascii
import io
import json
import logging
import ntpath
import os
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path, PureWindowsPath
from typing import Any, Awaitable, Callable, Iterable, Sequence
from uuid import uuid4

import httpx
from PIL import Image

from voxling.brain.providers.base import _retry_after, error_detail, new_client, read_key
from voxling.brain.providers.catalog import split_spec
from voxling.brain.providers.gemini_provider import DEFAULT_BASE_URL as GEMINI_URL
from voxling.brain.providers.openai_provider import DEFAULT_BASE_URL as OPENAI_URL
from voxling.core import branding, private, service, standing
from voxling.core.redact import scrub
from voxling.core.text import N_, fmt, join

from .base import FunctionSkill, Risk, SkillContext, SkillResult, register
from .files import Refused, _check_name, _deny_write, _fail, _resolve


log = logging.getLogger("voxling.skills.images")

_MODELS = {"gemini": "gemini-nano-banana-3", "openai": "gpt-image-2.6-flare"}
_LABELS = {"gemini": "Google Gemini", "openai": "OpenAI"}
_SIZES = {"1:1": "1024x1024", "3:2": "1536x1024", "2:3": "1024x1536",
          "16:9": "1536x864", "9:16": "864x1536"}
_HTTP_TIMEOUT = httpx.Timeout(connect=10, read=145, write=15, pool=10)
_MAX_RESPONSE_BYTES = 32 * 1024 * 1024
_MAX_PIXELS = 8_294_400

_BAD_PATH = N_("Choose an existing folder or a new .png file for the image.")
_EXISTS = N_("An item already exists at the image path. Choose a different filename.")
_SAVE_ERROR = N_("Voxling could not save the image there. Check the folder and its permissions.")
_TOO_LONG = N_("The pictures took too long, so Voxling did not start the rest.")  # tr: one of several pictures that were asked for together
_NO_IMAGE = N_("The image service returned no usable PNG.")
_PRIVATE_PROMPT = N_("Remove private keys or numbers from the image prompt before sending it.")
_PRIVATE_SAVE = N_("This conversation is private, so Voxling saves a picture only where you ask. "
                   "Say where to save it, for example in your Pictures folder.")


_FOLDER_LOCK = threading.Lock()
MAX_IMAGES = 5  # one approval covers up to this many images
# All the images of one approval are asked for at the same moment, so five take about as long as one. With a Voxling
# key they start together too (30 Dec 2026: two at a time took 42 s for five), and take turns only when the service
# says it has no room for more just now (``_in_turn``): a refusal of that kind counts nothing, and the picture is
# made by one of those still at work.
AT_ONCE = MAX_IMAGES
# What the image service is told about pictures made for slides, after the description (never shown as the user's
# words). A model's own letters are often wrong, Arabic most of all, so no picture carries any: on a poster slide
# Voxling draws the slide's words into the picture itself (``skills.poster``), where the picture is calm.
_FOR_DECK = {
    "poster": (" Compose it as a full-frame poster background with no text at all: no letters, words, numbers, "
               "captions, signs, logos or watermarks anywhere. Keep one side of the frame and the bottom calm and "
               "uncluttered (plain, soft, low detail), with the main subject off to the other side."),
    "full": (" Compose it as a full-frame slide background with no text at all: no letters, words, numbers, "
             "captions, logos or watermarks anywhere, and no busy detail across the whole frame."),
    "beside": "",
}
WAITS_S = (2.0, 4.0, 8.0, 15.0)  # before the same image is asked for again, when Voxling's service was busy with other work
START_WITHIN_S = 240.0  # no image is begun later than this: those that are saved have to be reported in time


@dataclass(frozen=True)
class _Generation:
    provider: str
    destinations: tuple[Path, ...]
    create_folder: bool
    prompts: tuple[str, ...]
    label: str = ""  # who makes them, as the user reads it

    @property
    def destination(self) -> Path:
        return self.destinations[0]


class _ServiceRefused(Refused):
    """Voxling's service made no picture. ``wait``: it surely counted nothing, may make it in a moment, and asks for this
    many seconds before the next try. ``for_all``: any other picture would be refused too."""

    def __init__(self, message: str, *, wait: float | None = None, for_all: bool = False) -> None:
        super().__init__(message)
        self.wait, self.for_all = wait, for_all


def _no_key(provider: str) -> str:
    if provider:
        return fmt("Save a {provider} API key in Settings > Your key to generate images.", provider=_LABELS[provider])
    return N_("Save a Gemini or OpenAI API key in Settings > Your key to generate images.")


def _provider(args: dict[str, Any], ctx: SkillContext) -> str:
    if service.is_voxling_key(read_key(ctx.secrets, "gemini")):
        return "gemini"  # a subscription has one image service, whatever was asked for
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


def _label(provider: str, key: str | None) -> str:
    """The service's name; for a Voxling subscriber simply "Voxling" (core.branding)."""
    return branding.PUBLIC_NAME if service.is_voxling_key(key) else _LABELS[provider]


def _image_name(number: int = 0) -> str:
    stamp = datetime.now().strftime("%Y-%m-%d %H%M%S")
    return f"Image {stamp}{f' {number}' if number else ''}-{uuid4().hex[:12]}.png"


def _prompts(args: dict[str, Any]) -> list[str]:
    """Every image asked for: ``prompts`` (one per image), or ``prompt`` made ``count`` times."""
    many = args.get("prompts")
    if isinstance(many, list) and many:
        prompts = [str(p).strip() for p in many]
    else:
        prompts = [str(args.get("prompt") or "").strip()] * max(1, int(args.get("count") or 1))
    if not prompts or any(not p for p in prompts):
        raise Refused(N_("Describe the image you want to generate."))
    if len(prompts) > MAX_IMAGES:
        raise Refused(fmt("At most {n} images can be made at once.", n=MAX_IMAGES))
    return prompts


def _check_destination(path: Path, ctx: SkillContext) -> None:
    if path.exists() or path.is_symlink():
        raise Refused(_EXISTS)
    resolved = path.resolve()
    denied = _deny_write(resolved, ctx)
    if denied:
        raise Refused(denied.reason)
    if resolved != path or (path.parent.exists() and not path.parent.is_dir()):
        raise Refused(_SAVE_ERROR)


def _destinations(raw: str, count: int, ctx: SkillContext) -> tuple[tuple[Path, ...], bool]:
    """Where each image goes: a folder (default Pictures\\Voxling), or a .png name, numbered for several."""
    def numbered(folder: Path) -> tuple[Path, ...]:
        return tuple(folder / _image_name(i + 1 if count > 1 else 0) for i in range(count))

    if not raw:
        if private.active():  # no picture left behind in Pictures\Voxling that the user did not ask for
            raise Refused(_PRIVATE_SAVE)
        return numbered((ctx.known_folder("Pictures") / "Voxling").resolve()), True
    raw = raw.strip().strip("\"'")
    if not raw or PureWindowsPath(raw).drive.startswith(("\\\\.\\", "\\\\?\\")):
        raise Refused(_BAD_PATH)
    path = _resolve(ctx, raw)
    if path.is_dir():
        return numbered(path), False
    raw_parent, name = ntpath.split(raw)
    folder = _resolve(ctx, raw_parent) if raw_parent else ctx.known_folder("Documents").resolve()
    if Path(name).suffix.lower() != ".png" or not folder.is_dir():
        raise Refused(_BAD_PATH)
    _check_name(name)
    if count == 1:
        return (folder / name,), False
    stem = Path(name).stem
    return tuple(folder / f"{stem} {i + 1}.png" for i in range(count)), False


def _plan(args: dict[str, Any], ctx: SkillContext) -> _Generation:
    if private.local_only():  # image generation is always an online service
        raise Refused(private.BLOCKED)
    prompts = _prompts(args)
    destinations, create_folder = _destinations(args.get("path", ""), len(prompts), ctx)
    for destination in destinations:
        _check_destination(destination, ctx)
    provider = _provider(args, ctx)
    if any(scrub(p) != p for p in prompts):
        raise Refused(_PRIVATE_PROMPT)
    return _Generation(provider, destinations, create_folder, tuple(prompts),
                       _label(provider, read_key(ctx.secrets, provider)))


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
    voxling = plan.label == branding.PUBLIC_NAME
    first = " ".join(plan.prompts[0].split())
    shown = first if len(first) <= 160 else first[:157] + "..."
    # The one reason to ask is the cost, and that the prompt goes to the image service: a kind the user may allow for
    # good (``core.standing.IMAGES``), for this service only, and never for more images at once than its bound.
    allow = {"permission": standing.IMAGES.id, "scope": standing.VOXLING if voxling else f"{standing.OWN_KEY}:{plan.provider}",
             "size": len(plan.prompts)}
    if voxling and len(plan.prompts) > 1:
        return Risk("confirm", fmt("Make {n} images with Voxling? They use some of this month's allowance. "
                                   "The first: \"{prompt}\"", n=len(plan.prompts), prompt=shown), "network", **allow)
    if voxling:
        return Risk("confirm", fmt("Make this image with Voxling? It uses some of this month's allowance. "
                                   "\"{prompt}\"", prompt=shown), "network", **allow)
    if len(plan.prompts) > 1:
        return Risk("confirm", fmt("Make {n} images with {provider}? Image generation may use paid API credit. "
                                   "The first: \"{prompt}\"", n=len(plan.prompts), provider=plan.label,
                                   prompt=shown), "network", **allow)
    return Risk("confirm", fmt("Send this image prompt to {provider}? Image generation may use paid API credit. "
                               "\"{prompt}\"", provider=plan.label, prompt=shown), "network", **allow)


def _describe(args: dict[str, Any]) -> str:
    plan = args.get("_generation")
    if plan and len(plan.prompts) > 1:
        return f"Generate {len(plan.prompts)} images with {plan.label} and save them in {plan.destination.parent}."
    if plan:
        return f"Generate one image with {plan.label} and save it as {plan.destination}."
    return "Generate images and save them as PNG files."


def _no_more(message: str, hint: str) -> _ServiceRefused:
    service.note_stop(message, hint)  # the words for whoever tells how the job ended: other work may still go on
    return _ServiceRefused(join(message, hint), for_all=True)


def _error(status: int, content: bytes, label: str, retry_after: float | None = None) -> Refused:
    ours = service.problem(content, status)
    if ours is not None:
        code, for_all = getattr(ours, "code", ""), getattr(ours, "kind", "") in ("auth", "quota")
        if code == "voxling_first_days":  # pictures stop before the rest does: that is not "all used"
            return _no_more(N_("Voxling can't make more pictures in the first days of your plan."), ours.hint)  # tr: a new subscription, whose first days allow only a part of the month
        if code == "voxling_allowance_used":  # the same at the end of a month
            return _no_more(N_("There isn't enough of this month's Voxling allowance left to make a picture."), ours.hint)  # tr: an error for a subscriber
        wait = (retry_after or 0.0) if code == "voxling_too_fast" else None
        return _ServiceRefused(service.sentence(ours), wait=wait, for_all=for_all)
    detail, code = error_detail(content)
    reason = f"{code} {detail}".casefold()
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
        url = f"{service.base(key, GEMINI_URL)}/interactions"  # a Voxling key: Voxling's service
        headers = {"x-goog-api-key": key, "Api-Revision": "2026-05-20"}
        body = {"model": model, "input": prompt, "store": False,
                "response_format": {"type": "image", "mime_type": "image/png", "aspect_ratio": ratio,
                                    "image_size": "1K"}}
    # One POST per approved image. A failed response can still correspond to a billable generation, so only ``_in_turn``
    # asks again, and only after a refusal that surely counted nothing.
    content = bytearray()
    try:
        async with new_client() as client:
            async with client.stream("POST", url, headers=headers, json=body, timeout=_HTTP_TIMEOUT) as response:
                status, retry_after = response.status_code, _retry_after(response.headers)
                async for chunk in response.aiter_bytes():
                    if len(content) + len(chunk) > _MAX_RESPONSE_BYTES:
                        raise Refused(_NO_IMAGE)
                    content.extend(chunk)
    except httpx.TimeoutException:
        raise Refused(N_("The image service took too long to respond. Check before requesting another image.")) from None
    except httpx.HTTPError:
        raise Refused(N_("Voxling lost its connection to the image service. Check before requesting another image.")) from None
    if not 200 <= status < 300:
        raise _error(status, bytes(content), _label(provider, key), retry_after)
    _book(provider, model)
    try:
        payload = json.loads(content)
    except ValueError:
        raise Refused(_NO_IMAGE) from None
    if not isinstance(payload, dict):
        raise Refused(_NO_IMAGE)
    return _output(payload, provider)


def _book(provider: str, model: str) -> None:
    """One generated picture goes into the spending ledger (an estimate per image)."""
    from ..brain.prices import image_cost
    from ..core import spending

    spending.record("image", f"{provider}:{model}", image_cost(model))


def _save(encoded: str, plan: _Generation, ctx: SkillContext, path: Path | None = None) -> tuple[int, int]:
    try:
        png = base64.b64decode(encoded, validate=True)
        with Image.open(io.BytesIO(png), formats=("PNG",)) as image:
            width, height = image.size
            if not 0 < width * height <= _MAX_PIXELS:
                raise Refused(_NO_IMAGE)
            image.verify()
    except (binascii.Error, ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        raise Refused(_NO_IMAGE) from None

    path = path or plan.destination
    if plan.create_folder:
        # Before the check: Windows reports a path differently once its folder exists, so a check made
        # while another image is creating Pictures\Voxling could fail. Created only once an image arrived.
        with _FOLDER_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
    _check_destination(path, ctx)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".voxling-image-", suffix=".tmp", delete=False) as out:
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


def _saved_check(paths: list[str], sizes: list[tuple[int, int]], asked: int) -> tuple[bool | None, str]:
    """The completion contract: every saved file is there and opens as a picture of the size received."""
    for raw, size in zip(paths, sizes):
        path = Path(raw)
        if not path.is_file():
            return False, f'there is no file "{path}"'
        with Image.open(path) as saved:
            if saved.size != tuple(size):
                return False, f'"{path.name}" does not open as the {size[0]}x{size[1]} picture that was saved'
    where = f'"{Path(paths[0]).name}" in "{Path(paths[0]).parent}"' if len(paths) == 1 else f"all {len(paths)} files"
    if len(paths) < asked:  # the others failed to generate (said in the summary): what is saved is there
        return None, f"{len(paths)} of the {asked} images asked for are saved and open as pictures"
    return True, f"{where} open{'s' if len(paths) == 1 else ''} as {'a picture' if len(paths) == 1 else 'pictures'}"


def _verified(result: SkillResult, paths: list[str], sizes: list[tuple[int, int]], asked: int) -> SkillResult:
    try:
        result.verified, result.seen = _saved_check(paths, sizes, asked)
    except Exception:  # noqa: BLE001 - a read-back never fails the skill
        result.verified, result.seen = None, ""
    return result


async def _in_turn(makes: Sequence[Callable[[], Awaitable[Any]]]) -> list[Any]:
    """Make them a few at a time (AT_ONCE), and return each one's result or what went wrong, in order.

    Voxling's service can refuse a picture only because others are still being made. Then one fewer is made at a time.
    When none of ours is being made, something else keeps the key busy: that is waited for (WAITS_S)."""
    results: list[Any] = [None] * len(makes)
    left = deque(range(len(makes)))
    began, workers = time.monotonic(), 0

    def give_up(exc: Refused) -> None:
        while left:
            results[left.popleft()] = exc

    async def worker() -> None:
        nonlocal workers
        workers += 1
        waits = iter(WAITS_S)
        try:
            while left:
                if time.monotonic() - began > START_WITHIN_S:
                    return give_up(Refused(_TOO_LONG))
                i = left.popleft()
                try:
                    results[i] = await makes[i]()
                    waits = iter(WAITS_S)
                except _ServiceRefused as exc:
                    results[i] = exc
                    if exc.wait is not None:
                        left.appendleft(i)
                        if workers > 1:
                            return  # the other one goes on, and makes this picture too
                        pause = next(waits, None)
                        if pause is None:
                            return give_up(exc)
                        await asyncio.sleep(max(pause, min(exc.wait, WAITS_S[-1])))
                    elif exc.for_all:
                        give_up(exc)
                except Exception as exc:  # noqa: BLE001 - told with the result; the others are still made
                    results[i] = exc
        finally:
            workers -= 1

    await asyncio.gather(*(worker() for _ in range(min(AT_ONCE, len(makes)))))
    return results


async def generate(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    try:
        plan = args.get("_generation") or await asyncio.to_thread(_plan, args, ctx)
        for destination in plan.destinations:
            await asyncio.to_thread(_check_destination, destination, ctx)
        key = await asyncio.to_thread(read_key, ctx.secrets, plan.provider)
        if not key:
            raise Refused(_no_key(plan.provider))
        if any(scrub(p) != p for p in plan.prompts):
            raise Refused(_PRIVATE_PROMPT)
    except Refused as exc:
        return _fail(exc.message)
    except OSError:
        return _fail(_SAVE_ERROR)
    deck = str(args.get("for_deck") or "")
    ratio = args.get("aspect_ratio") or ("16:9" if deck else "1:1")  # a slide's shape, for pictures made for slides
    took: list[float] = []

    async def one(prompt: str, path: Path) -> tuple[int, int]:
        began = time.perf_counter()
        encoded = await _request(prompt + _FOR_DECK.get(deck, ""), ratio, plan.provider, key)
        size = await asyncio.to_thread(_save, encoded, plan, ctx, path)
        took.append(time.perf_counter() - began)
        return size

    started = time.perf_counter()
    if service.is_voxling_key(key):
        results = await _in_turn([partial(one, p, d) for p, d in zip(plan.prompts, plan.destinations)])
    else:  # all at once: five images take about as long as one
        results = await asyncio.gather(*(one(p, d) for p, d in zip(plan.prompts, plan.destinations)),
                                       return_exceptions=True)
    elapsed = time.perf_counter() - started
    log.info("images.generate: %d of %d picture(s) in %.1f s, all asked for at once (the slowest one took %.1f s, "
             "one after another they would have taken %.1f s)", len(took), len(plan.prompts), elapsed,
             max(took, default=0.0), sum(took))
    saved: list[str] = []
    sizes: list[tuple[int, int]] = []
    problems: list[str] = []
    for destination, result in zip(plan.destinations, results):
        if isinstance(result, Refused):
            problems.append(result.message)
        elif isinstance(result, OSError):
            problems.append(_SAVE_ERROR)
        elif isinstance(result, BaseException):
            if isinstance(result, asyncio.CancelledError):
                raise result
            problems.append(_NO_IMAGE)
        else:
            saved.append(str(destination))
            sizes.append(result)
    if not saved:
        return _fail(problems[0] if problems else _NO_IMAGE)
    label = plan.label
    data = {"path": saved[0], "paths": saved, "provider": plan.provider, "model": _MODELS[plan.provider],
            "width": sizes[0][0], "height": sizes[0][1], "seconds": round(elapsed, 1)}
    if deck:
        data["for_deck"] = deck
    if label == branding.PUBLIC_NAME:
        del data["provider"], data["model"]
    if args.get("open_in") == "paint":
        from .draw import _launch_paint

        try:
            data["opened"] = bool(await asyncio.to_thread(_launch_paint, Path(saved[0])))
        except Exception:  # noqa: BLE001 - the picture is saved either way
            data["opened"] = False
    if len(plan.prompts) == 1:
        return await asyncio.to_thread(
            _verified, SkillResult(True, f'Generated one image with {label} and saved it as "{saved[0]}".'
                                   + _next_for_deck(deck), data), saved, sizes, 1)
    summary = f"Generated {len(saved)} of {len(plan.prompts)} images with {label}. Their paths are in data.paths, in order."
    if problems:
        data["failed"] = len(problems)
        summary += f" {len(problems)} failed: {problems[0]}"
    summary += _next_for_deck(deck)
    return await asyncio.to_thread(_verified, SkillResult(True, summary, data), saved, sizes, len(plan.prompts))


def _next_for_deck(deck: str) -> str:
    """What to do with pictures made for slides: said with the result, so the deck is made the way it was asked."""
    if deck == "poster":
        return (' They carry no words. Now make the deck in ONE office.ppt_new call with "image_layout":"poster" '
                "and each slide's title and bullets: Voxling draws those words into the pictures. They are saved "
                "in Voxling's folder; do not ask where.")
    if deck == "full":
        return (' Now make the deck in ONE office.ppt_new call with "image_layout":"full". They are saved in '
                "Voxling's folder; do not ask where.")
    if deck:
        return " Now make the deck in ONE office.ppt_new call. They are saved in Voxling's folder; do not ask where."
    return ""


_RATIOS = {"1:1": 1.0, "3:2": 1.5, "2:3": 2 / 3, "16:9": 16 / 9, "9:16": 9 / 16}


def _normalize(args: dict[str, Any]) -> dict[str, Any]:
    """Near-misses the live model makes: a lone prompt list, n/number for count, other ratio names."""
    for alias in ("n", "number", "num_images", "number_of_images", "images"):
        if alias in args and "count" not in args and isinstance(args[alias], (int, float, str)):
            try:
                args["count"] = int(args.pop(alias))
            except ValueError:
                args.pop(alias)
    if isinstance(args.get("prompt"), list):
        args["prompts"] = args.pop("prompt")
    if isinstance(args.get("prompts"), str):
        args["prompt"] = args.pop("prompts")
    for alias in ("ratio", "size", "aspect"):
        if alias in args and "aspect_ratio" not in args:
            args["aspect_ratio"] = args.pop(alias)
    for alias in ("deck", "for_slides", "slides", "deck_layout", "image_layout", "for_presentation"):
        if alias in args and "for_deck" not in args:
            args["for_deck"] = args.pop(alias)
    if "for_deck" in args:
        said = args["for_deck"]
        words = " ".join("".join(c if c.isalpha() else " " for c in str(said).lower()).split())
        layout = {"poster": "poster", "text in picture": "poster", "text in image": "poster", "full": "full",
                  "fullscreen": "full", "full screen": "full", "background": "full", "cover": "full",
                  "beside": "beside", "auto": "beside", "true": "beside", "yes": "beside", "side": "beside"}.get(words)
        if said is False or said in ("", None) or words in ("false", "no", "none"):
            args.pop("for_deck")
        else:
            args["for_deck"] = layout or "beside"
    ratio = str(args.get("aspect_ratio") or "")
    if ratio and ratio not in _RATIOS:
        try:
            w, h = (float(x) for x in ratio.replace("x", ":").split(":"))
            args["aspect_ratio"] = min(_RATIOS, key=lambda r: abs(_RATIOS[r] - w / h))
        except (ValueError, ZeroDivisionError):
            args.pop("aspect_ratio")
    if isinstance(args.get("prompts"), list) and "prompt" in args and not args["prompt"]:
        args.pop("prompt")
    return args


_SKILL = FunctionSkill(
    "images.generate",
    "Generate images from text descriptions with a saved Gemini or OpenAI API key and save them as PNG files. "
    "For several images (a deck with a picture per slide) pass prompts, one description each, in ONE call: "
    "they are made at the same time with one approval. data.paths lists the saved files in order. Pictures for "
    "the slides of a presentation: also pass for_deck.",
    {"type": "object", "properties": {
        "prompt": {"type": "string", "minLength": 1, "maxLength": 6000,
                   "description": "Describe one image. Use prompts for several different images."},
        "prompts": {"type": "array", "minItems": 1, "maxItems": MAX_IMAGES,
                    "items": {"type": "string", "minLength": 1, "maxLength": 6000},
                    "description": f"One description per image, up to {MAX_IMAGES}."},
        "count": {"type": "integer", "minimum": 1, "maximum": MAX_IMAGES,
                  "description": "Variations of prompt to make. Default 1."},
        "provider": {"type": "string", "enum": list(_MODELS),
                     "description": "Use only when the user asks for a provider. Otherwise use an available saved key."},
        "path": {"type": "string", "minLength": 1, "maxLength": 1024,
                 "description": "Existing folder or new .png path, only where the user said. Default: the user's save folder."},
        "aspect_ratio": {"type": "string", "enum": list(_SIZES), "description": "Default: 1:1 (square). 16:9 suits slides."},
        "for_deck": {"type": "string", "enum": list(_FOR_DECK),
                     "description": "Set it when the pictures are made only to go onto the slides of a presentation: "
                                    "the image_layout the deck will have. poster: the slide's words will be drawn "
                                    "into the picture by office.ppt_new (\"text inside the picture\"), so describe "
                                    "the scene only, never words to write. full: the picture fills the slide behind "
                                    "the text. beside: next to the text. The pictures are then slide-shaped and "
                                    "saved in Voxling's folder without asking where; leave path out."},
        "open_in": {"type": "string", "enum": ["none", "paint"],
                    "description": "paint: open the (first) picture in Paint, for 'draw it in Paint' requests."},
    }, "additionalProperties": False},
    generate, describe_fn=_describe, risk_fn=_risk, prepare_fn=_prepare,
)
_SKILL.normalize = _normalize  # type: ignore[attr-defined]
_SKILL.timeout_s = START_WITHIN_S + 200.0  # type: ignore[attr-defined] - pictures that take turns; the last one's own time (_HTTP_TIMEOUT)
register(_SKILL)
