"""Claude, through the official ``anthropic`` SDK (async client, streaming).

What this adapter relies on, all taken from the SDK's documentation:

- ``AsyncAnthropic`` and ``client.messages.stream(...)`` / ``.text_stream`` /
  ``.get_final_message()``. Claude is never called over raw HTTP here.
- Reasoning depth is set only with ``output_config={"effort": ...}``. No
  ``thinking`` block, no ``budget_tokens``, no ``temperature`` / ``top_p`` /
  ``top_k`` and no assistant prefill: current models reject them.
- The system prompt is one text block with ``cache_control`` (one-hour
  lifetime), so the stable prefix is cached and repeated turns are cheaper and
  start sooner. The per-turn user message is deliberately not cached: it is
  new every time, so caching it would only add a write charge.
- Screenshots are base64 JPEG image blocks placed before the text.
- ``stop_reason`` is always checked. ``"refusal"`` raises a ProviderError.
- Server-side refusal fallback is on by default for the models that have it
  (``betas=["server-side-fallback-2026-07-01"]``, ``fallbacks="default"``): if
  a safety classifier declines a harmless request, the API re-runs it on the
  model Anthropic recommends, inside the same call.

Credentials: the key saved under ``anthropic`` when there is one, otherwise the
SDK's own resolution (``ANTHROPIC_API_KEY``, ``ANTHROPIC_AUTH_TOKEN`` or an
``ant auth login`` profile).
"""
from __future__ import annotations

import asyncio
import hashlib
import math
import re
import weakref
from typing import Any, AsyncIterator, Sequence

import anthropic
from anthropic import AsyncAnthropic

from ...core import private
from ...core.text import N_, fmt, join
from ...core.types import ChatMessage, ProviderError, Usage
from .base import (
    HINT_BLOCKED,
    HINT_NETWORK,
    HINT_ROOM,
    HINT_TIMEOUT,
    Prepared,
    b64,
    describe,
    error_from_status,
    is_transient,
    log,
    make_error,
    nearest_effort,
    norm_stop,
    prepare,
    remember_secret,
    retry_delay,
    scrub,
    thinking_headroom,
)

LABEL = "Anthropic"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
CACHE_CONTROL = {"type": "ephemeral", "ttl": "1h"}

# Models with a server-side refusal fallback. Claude Haiku 5.5 has none (a
# fallback list is a 400 there), and older models have no classifier to fall
# back from, so the parameter is sent only to these.
FALLBACK_MODELS = frozenset(
    {
        "claude-opus-5-5",
        "claude-opus-5",
        "claude-sonnet-5-5",
        "claude-fable-5-2",
        "claude-fable-5-1",
        "claude-mythos-5-2",
        "claude-mythos-5-1",
    }
)

_ALL_EFFORTS = ("low", "medium", "high", "xhigh", "max")
_MODEL_RE = re.compile(r"^claude-(opus|sonnet|haiku|fable|mythos)-(\d+)(?:-(\d+))?")

_ERROR_TYPE_STATUS = {
    "authentication_error": 401,
    "billing_error": 402,
    "permission_error": 403,
    "not_found_error": 404,
    "request_too_large": 413,
    "rate_limit_error": 429,
    "api_error": 500,
    "timeout_error": 504,
    "overloaded_error": 529,
    "invalid_request_error": 400,
}


def effort_levels(model: str) -> tuple[str, ...] | None:
    """Effort levels a Claude model accepts. ``None``: do not send ``effort``."""
    m = _MODEL_RE.match(model)
    if not m:
        return _ALL_EFFORTS  # an unknown (newer or gateway) name: assume a current model
    family, major, minor = m.group(1), int(m.group(2)), int(m.group(3) or 0)
    if minor > 99:  # a date suffix such as claude-sonnet-4-20250514, not a minor version
        minor = 0
    version = (major, minor)
    if family in ("fable", "mythos"):
        return _ALL_EFFORTS
    if family == "opus":
        if version >= (4, 7):
            return _ALL_EFFORTS
        if version == (4, 6):
            return ("low", "medium", "high", "max")
        if version == (4, 5):
            return ("low", "medium", "high")
        return None
    if family == "sonnet":
        if version >= (5, 0):
            return _ALL_EFFORTS
        if version == (4, 6):
            return ("low", "medium", "high", "max")
        return None
    if family == "haiku":
        return _ALL_EFFORTS if version >= (5, 0) else None
    return _ALL_EFFORTS


def image_limits(model: str) -> tuple[int, int]:
    """(longest edge in px, visual tokens) above which Claude resizes an image.

    Claude 4.7 and later read up to 2576 px / 4784 tokens; earlier models
    1568 px / 1568 tokens. A frame within these is not resized, so the pixel
    coordinates Claude writes are frame pixels.
    """
    m = _MODEL_RE.match(model)
    if not m:
        return (2576, 4784)
    family, major, minor = m.group(1), int(m.group(2)), int(m.group(3) or 0)
    if minor > 99:
        minor = 0
    if family in ("fable", "mythos") or (major, minor) >= (4, 7):
        return (2576, 4784)
    return (1568, 1568)


def fit_image_size(width: int, height: int, max_edge: int, max_tokens: int) -> tuple[int, int]:
    """The size Claude would resize an image to (unchanged when it already fits).

    Capture frames at or below this size and Claude's pixel coordinates need
    no conversion. Uses Python's ``round`` (halves to even), as the API does.
    """

    def fits(w: int, h: int) -> bool:
        return (
            math.ceil(w / 28) * 28 <= max_edge
            and math.ceil(h / 28) * 28 <= max_edge
            and math.ceil(w / 28) * math.ceil(h / 28) <= max_tokens
        )

    if fits(width, height):
        return width, height
    if height > width:
        h, w = fit_image_size(height, width, max_edge, max_tokens)
        return w, h
    aspect = width / height
    lo, hi = 1, width  # lo always fits; hi never fits
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if fits(mid, max(round(mid / aspect), 1)):
            lo = mid
        else:
            hi = mid
    return lo, max(round(lo / aspect), 1)


# --------------------------------------------------------------------------- clients

# One SDK client per (event loop, base URL, key fingerprint) so tasks share warm
# connections. The slot holds a hash, not the key, and a new key for the same
# address replaces the old client, so a changed or removed key is not kept warm.
_CLIENTS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[str, str], AsyncAnthropic]]" = (
    weakref.WeakKeyDictionary()
)


def _fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16] if key else ""


class _NoRedirects(anthropic.DefaultAsyncHttpxClient):  # type: ignore[misc,valid-type]
    """The SDK's own HTTP client, minus redirects. A 307/308 to another host resends the
    whole request, screenshots included, and httpx only drops ``Authorization`` on the way
    (an ``x-api-key`` header would go along). The API never redirects; one is an error.
    In "On this PC only" nothing leaves through it, as with every other provider's client."""

    def __init__(self, **kwargs: Any) -> None:
        kwargs["follow_redirects"] = False
        kwargs.setdefault("event_hooks", {"request": [private.httpx_guard]})
        super().__init__(**kwargs)

    def __del__(self) -> None:  # as the SDK's default client: close when dropped
        if self.is_closed:
            return
        try:
            asyncio.get_running_loop().create_task(self.aclose())
        except Exception:
            pass


def build_client(key: str = "", base_url: str = "", http_client: Any = None) -> AsyncAnthropic:
    """An async client. With no key, the SDK resolves credentials itself."""
    timeout = anthropic.Timeout(120.0, connect=10.0)
    kwargs: dict[str, Any] = {
        "max_retries": 1,  # connection errors, 429 and 5xx, before the stream opens
        "timeout": timeout,
        "http_client": http_client if http_client is not None else _NoRedirects(timeout=timeout),
    }
    if key:
        kwargs["api_key"] = key
    if base_url:
        kwargs["base_url"] = base_url
    return AsyncAnthropic(**kwargs)


def has_credentials(client: Any) -> bool:
    """False only when we can tell that the SDK found no credential at all."""
    try:
        fields = (client.api_key, client.auth_token, client.credentials)
    except AttributeError:
        return True  # a different client shape: let the request decide
    return any(fields)


async def close_shared_clients() -> None:
    loop = asyncio.get_running_loop()
    for client in _CLIENTS.pop(loop, {}).values():
        try:
            await client.close()
        except Exception:
            pass


def _unreachable(exc: Any) -> ProviderError:
    if isinstance(exc.__cause__, private.CloudBlocked):  # the guard of "On this PC only", as the SDK wraps it
        return private.CloudBlocked()
    return make_error(fmt("Could not reach {service}.", service=LABEL), retryable=True, hint=HINT_NETWORK,
                      kind="connect")


def _no_credentials() -> ProviderError:
    return make_error(
        N_("No Anthropic key is saved and no sign-in was found."),
        status=401,
        hint=N_("Add your key in Settings > Your key, or run `ant auth login` to sign in with your Claude Console "
                "account."),  # tr: keep `ant auth login` as it is: it is a command
    )


# --------------------------------------------------------------------------- the adapter


class AnthropicProvider:
    """A Claude model as a streaming line-command planner."""

    coordinate_space = "pixels"  # Claude localises in pixels of the image it is shown

    def __init__(
        self,
        model: str,
        *,
        key: str = "",
        base_url: str = "",
        client: Any = None,
        http_client: Any = None,
        fallback: bool = True,
    ) -> None:
        self.vendor = "anthropic"
        self.model = model
        self.name = f"anthropic:{model}"
        self.label = LABEL
        self.last_usage = Usage()
        self.last_stop_reason = ""
        self.last_model = ""  # the model that actually answered (differs after a refusal fallback)
        self._key = key
        remember_secret(key)
        self._base_url = base_url
        self._http_client = http_client
        self._client: Any = client
        self._owns_client = client is not None or http_client is not None
        self._levels = effort_levels(model)
        self._known = bool(_MODEL_RE.match(model))
        # Server-side refusal fallback: on by default where the model has one.
        self.fallback = bool(fallback) and model in FALLBACK_MODELS

    # -- client

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if self._owns_client:
            self._client = build_client(self._key, self._base_url, self._http_client)
            return self._client
        loop = asyncio.get_running_loop()
        clients = _CLIENTS.setdefault(loop, {})
        slot = (self._base_url, _fingerprint(self._key))
        client = clients.get(slot)
        if client is None or client.is_closed():
            # Drop clients of an older key for this address. Not closed here: a task may still
            # be streaming on one; the client closes itself once nothing holds it.
            for old in [s for s in clients if s[0] == self._base_url and s != slot]:
                clients.pop(old, None)
            client = clients[slot] = build_client(self._key, self._base_url)
        self._client = client
        return client

    def _one_off_client(self) -> tuple[Any, bool]:
        """The client for a key check or a model list, and whether to close it after.

        The warm pooled client when a task already uses this key; otherwise a temporary
        one, so testing a typed key in Settings leaves no client (and no key) behind."""
        if self._client is not None or self._owns_client:
            return self._get_client(), False
        loop = asyncio.get_running_loop()
        client = _CLIENTS.get(loop, {}).get((self._base_url, _fingerprint(self._key)))
        if client is not None and not client.is_closed():
            return client, False
        return build_client(self._key, self._base_url), True

    # -- request

    def _messages(self, prepared: Prepared) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for turn in prepared.turns:
            if turn.role == "assistant":
                out.append({"role": "assistant", "content": turn.text})
                continue
            content: list[dict[str, Any]] = [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64(img)}}
                for img in turn.images
            ]
            if turn.text:
                content.append({"type": "text", "text": turn.text})
            out.append({"role": "user", "content": content})
        return out

    def _params(self, prepared: Prepared, max_tokens: int, effort: str, *, send_effort: bool) -> dict[str, Any]:
        params: dict[str, Any] = {"model": self.model, "messages": self._messages(prepared)}
        budget = max(1, int(max_tokens))
        level = nearest_effort(effort, self._levels) if send_effort else None
        if level:
            params["output_config"] = {"effort": level}
            # Thinking counts against max_tokens; keep the caller's number for the visible reply.
            budget += thinking_headroom(level)
        params["max_tokens"] = budget
        if prepared.system:
            # The stable prefix. Everything that changes per turn lives in the messages, after
            # this breakpoint. One-hour lifetime: turns within a task refresh it for free, and
            # the next task a few minutes later still starts from a warm cache.
            params["system"] = [{"type": "text", "text": prepared.system, "cache_control": dict(CACHE_CONTROL)}]
        return params

    # -- streaming

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 1200,
        effort: str = "low",
    ) -> AsyncIterator[str]:
        self.last_usage = Usage()
        self.last_stop_reason = ""
        self.last_model = ""
        prepared = prepare(messages)
        use_fallback = self.fallback
        send_effort = True
        transient_left, adapt_left = 1, 2
        try:
            while True:
                yielded = False
                inner = self._stream_once(self._params(prepared, max_tokens, effort, send_effort=send_effort), use_fallback)
                try:
                    async for delta in inner:
                        if delta:
                            yielded = True
                            yield delta
                    return
                except ProviderError as err:
                    if yielded:
                        raise
                    if err.status == 400 and adapt_left > 0:
                        # A gateway, platform or organisation without the fallback beta rejects
                        # the field: drop it and carry on. Then, for a model name we do not
                        # recognise, try once more without the effort setting.
                        if use_fallback:
                            adapt_left -= 1
                            use_fallback = False
                            log.info("anthropic: retrying %s without server-side fallback", self.model)
                            continue
                        if send_effort and not self._known:
                            adapt_left -= 1
                            send_effort = False
                            continue
                    if transient_left > 0 and getattr(err, "kind", "") == "stream" and is_transient(err):
                        # An error event before any text. The SDK does not retry inside a stream.
                        transient_left -= 1
                        await asyncio.sleep(retry_delay(err))
                        continue
                    raise
                finally:
                    await inner.aclose()
        finally:
            from ..prices import book_call

            book_call(self)  # what the call cost goes into the spending ledger, once per request

    async def _stream_once(self, params: dict[str, Any], use_fallback: bool) -> AsyncIterator[str]:
        client = self._get_client()
        if not self._key and not has_credentials(client):
            raise _no_credentials()
        final: Any = None
        wrote = False
        try:
            if use_fallback:
                opener = client.beta.messages.stream(**params, betas=[FALLBACK_BETA], fallbacks="default")
            else:
                opener = client.messages.stream(**params)
            async with opener as stream:
                try:
                    async for text in stream.text_stream:
                        if text:
                            wrote = True
                            yield text
                    final = await stream.get_final_message()
                finally:
                    if final is None:  # stopped early: keep whatever usage arrived
                        self._record(_snapshot(stream))
        except ProviderError:
            raise
        except anthropic.APITimeoutError:
            raise make_error(fmt("{service} took too long to answer.", service=LABEL), retryable=True, hint=HINT_TIMEOUT,
                             kind="timeout") from None
        except anthropic.APIConnectionError as exc:
            raise _unreachable(exc) from None
        except anthropic.APIStatusError as exc:
            raise self._status_error(exc) from None
        except anthropic.AnthropicError as exc:  # credential resolution and other client-side failures
            if not has_credentials(client):
                raise _no_credentials() from None
            raise make_error(fmt("{service} request failed ({error}).", service=LABEL, error=type(exc).__name__),
                             hint=N_("Try again.")) from None
        except TypeError:
            # The SDK raises TypeError when it has no way to authenticate.
            if not has_credentials(client):
                raise _no_credentials() from None
            log.error("anthropic: the request could not be built (TypeError)")
            raise make_error(fmt("{service} request could not be built.", service=LABEL),
                             hint=N_("Try another model in Settings > Your key.")) from None

        self._record(final)
        reason = getattr(final, "stop_reason", None)
        self.last_stop_reason = norm_stop(reason)
        if reason == "refusal":
            details = getattr(final, "stop_details", None)
            category = getattr(details, "category", None)
            raise make_error(
                fmt("Claude declined this request (safety category: {category}). Nothing more was done.",  # tr: {category} is Anthropic's own name for it, in English
                    category=category) if category else N_("Claude declined this request. Nothing more was done."),
                hint=HINT_BLOCKED,
                code="refusal",
            )
        if reason == "max_tokens" and not wrote:
            raise make_error(
                N_("Claude ran out of room before writing anything."), hint=HINT_ROOM, code="max_tokens"
            )

    def _record(self, message: Any) -> None:
        usage = getattr(message, "usage", None)
        if usage is None:
            return
        read = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
        written = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
        fresh = int(getattr(usage, "input_tokens", 0) or 0)
        self.last_usage = Usage(
            input_tokens=fresh + read + written,  # the whole prompt; ``input_tokens`` alone is the uncached part
            output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
            cached_tokens=read,
        )
        self.last_model = str(getattr(message, "model", "") or "")

    def _status_error(self, exc: Any) -> ProviderError:
        status = getattr(exc, "status_code", None)
        kind = ""
        if not isinstance(status, int) or status < 400:
            # An error event inside an open stream: HTTP 200, so go by its type.
            status = _ERROR_TYPE_STATUS.get(str(getattr(exc, "type", "") or ""), 500)
            kind = "stream"
        message = getattr(exc, "message", "") or ""
        headers = getattr(getattr(exc, "response", None), "headers", None)
        err = error_from_status(LABEL, status, {"error": {"message": message, "type": getattr(exc, "type", "")}},
                                model=self.model, headers=headers)
        err.kind = kind or getattr(err, "kind", "")  # type: ignore[attr-defined]
        return err

    # -- probes

    async def check(self) -> tuple[bool, str]:
        """Ask the Models API for this model: proves the credential and the model id, costs nothing."""
        client, temporary = None, False
        try:
            client, temporary = self._one_off_client()
            if not self._key and not has_credentials(client):
                raise _no_credentials()
            await client.models.retrieve(self.model)
        except ProviderError as err:
            return False, describe(err)
        except anthropic.APITimeoutError:
            return False, join(fmt("{service} took too long to answer.", service=LABEL), HINT_TIMEOUT)
        except anthropic.APIConnectionError as exc:
            return False, describe(_unreachable(exc))
        except anthropic.APIStatusError as exc:
            return False, describe(self._status_error(exc))
        except Exception as exc:
            return False, scrub(fmt("{service} could not be checked ({error}).", service=LABEL, error=type(exc).__name__))
        finally:
            if temporary:
                await _close_quietly(client)
        return True, fmt("{service} is ready with {model}.", service=LABEL, model=self.model)

    async def list_models(self) -> list[str]:
        client, temporary = self._one_off_client()
        try:
            return await self._list_models(client)
        finally:
            if temporary:
                await _close_quietly(client)

    async def _list_models(self, client: Any) -> list[str]:
        if not self._key and not has_credentials(client):
            raise _no_credentials()
        rows: list[tuple[str, str]] = []
        try:
            async for m in client.models.list(limit=100):
                model_id = str(getattr(m, "id", "") or "")
                if model_id.startswith("claude"):
                    rows.append((str(getattr(m, "created_at", "") or ""), model_id))
        except anthropic.APIStatusError as exc:
            raise self._status_error(exc) from None
        except anthropic.APIConnectionError as exc:
            raise _unreachable(exc) from None
        rows.sort(reverse=True)  # newest first
        return [model_id for _, model_id in rows]

    async def aclose(self) -> None:
        client, self._client = self._client, None
        if client is not None and self._owns_client:
            try:
                await client.close()
            except Exception:
                pass
        # Shared clients stay warm for the next task; close_shared_clients() ends them.


async def _close_quietly(client: Any) -> None:
    try:
        await client.close()
    except Exception:
        pass


def _snapshot(stream: Any) -> Any:
    try:
        return stream.current_message_snapshot
    except Exception:
        return None
