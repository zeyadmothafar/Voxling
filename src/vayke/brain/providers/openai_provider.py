"""OpenAI, over the Responses API (``POST /v1/responses``, server-sent events).

A thin ``httpx`` client: no SDK. The request is the shape OpenAI's current
documentation uses for vision plus streamed text:

- ``instructions`` carries the system prompt; ``input`` is the conversation,
  with each screenshot as an ``input_image`` part (a base64 data URL) placed
  before the ``input_text`` part.
- ``max_output_tokens`` is the output limit. Reasoning tokens count against it,
  so the adapter adds headroom on top of the caller's number.
- ``reasoning: {"effort": ...}`` is sent only to reasoning models, with the
  level clamped to what that model family accepts.
- ``temperature`` / ``top_p`` are never sent: reasoning models reject them.
- ``store: false``: screenshots are not kept as stored responses.

If a model rejects one of the optional fields with a 400, that field is
dropped (and remembered for the model) and the request is sent again.
"""
from __future__ import annotations

from typing import Any, AsyncIterator

import httpx

from ...core.text import fmt
from ...core.types import ProviderError, Usage
from .base import (
    HINT_BLOCKED,
    HINT_ROOM,
    HINT_SERVER,
    HttpProvider,
    Prepared,
    data_url,
    error_from_status,
    iter_sse,
    loads,
    make_error,
    mentions,
    model_path,
    nearest_effort,
    norm_stop,
    parse_model_list,
    quirks,
    thinking_headroom,
)

DEFAULT_BASE_URL = "https://api.openai.com/v1"
LABEL = "OpenAI"

_NO_REASONING = ("gpt-4", "gpt-3.5", "chatgpt-4o")
_FIVE = ("low", "medium", "high", "xhigh", "max")
_WITH_NONE = ("none",) + _FIVE
_CLASSIC = ("low", "medium", "high")

_CODE_STATUS = {
    "rate_limit_exceeded": 429,
    "insufficient_quota": 402,
    "invalid_api_key": 401,
    "model_not_found": 404,
    "server_error": 500,
    "server_overloaded": 503,
    "invalid_prompt": 400,
    "invalid_request_error": 400,
    "context_length_exceeded": 413,
}


def reasoning_levels(model: str) -> tuple[str, ...] | None:
    """Reasoning-effort values a model accepts; ``None`` for non-reasoning models."""
    m = model.lower()
    if m.startswith(_NO_REASONING):
        return None
    if m.startswith(("gpt-6.1-terra", "gpt-6-luna")):
        return _WITH_NONE
    if m.startswith("gpt-6"):
        return _FIVE
    return _CLASSIC  # gpt-5 family, o-series and names we do not know


def image_detail(model: str) -> str:
    """``original`` keeps the frame's own pixels (best for click points) where the model has it."""
    return "original" if model.lower().startswith("gpt-6") else "high"


class OpenAIProvider(HttpProvider):
    coordinate_space = "pixels"

    def __init__(
        self,
        model: str,
        *,
        key: str = "",
        base_url: str = DEFAULT_BASE_URL,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__("openai", model, base_url=base_url, key=key, label=LABEL, transport=transport)
        self._quirks = quirks(self.base_url, model)

    # -- request

    def _body(self, prepared: Prepared, max_tokens: int, effort: str) -> dict[str, Any]:
        detail = "high" if "no_original" in self._quirks else image_detail(self.model)
        items: list[dict[str, Any]] = []
        for turn in prepared.turns:
            if turn.role == "assistant":
                items.append({"role": "assistant", "content": turn.text})
                continue
            parts: list[dict[str, Any]] = [
                {"type": "input_image", "image_url": data_url(img), "detail": detail} for img in turn.images
            ]
            if turn.text:
                parts.append({"type": "input_text", "text": turn.text})
            items.append({"role": "user", "content": parts})
        body: dict[str, Any] = {"model": self.model, "input": items, "stream": True, "store": False}
        if prepared.system:
            body["instructions"] = prepared.system
        budget = max(16, int(max_tokens))
        level = None if "no_reasoning" in self._quirks else nearest_effort(effort, reasoning_levels(self.model))
        if level:
            body["reasoning"] = {"effort": level}
            budget += thinking_headroom(level)
        body["max_output_tokens"] = budget
        return body

    def _adapt(self, err: ProviderError) -> bool:
        if "no_reasoning" not in self._quirks and mentions(err, "reasoning"):
            self._quirks.add("no_reasoning")
            return True
        if "no_original" not in self._quirks and mentions(err, "detail", "original"):
            self._quirks.add("no_original")
            return True
        return False

    # -- streaming

    async def _stream_once(self, prepared: Prepared, max_tokens: int, effort: str) -> AsyncIterator[str]:
        body = self._body(prepared, max_tokens, effort)
        wrote = False
        finished = False
        refusal: list[str] = []
        async with self._open(f"{self.base_url}/responses", body) as resp:
            async for ev in iter_sse(resp.aiter_bytes()):
                obj = loads(ev.data)
                if not isinstance(obj, dict):
                    continue
                kind = obj.get("type") or ev.event
                if kind == "response.output_text.delta":
                    delta = obj.get("delta")
                    if isinstance(delta, str) and delta:
                        wrote = True
                        yield delta
                elif kind == "response.refusal.delta":
                    if isinstance(obj.get("delta"), str):
                        refusal.append(obj["delta"])
                elif kind == "response.completed":
                    self._usage(obj.get("response"))
                    self.last_stop_reason = "end"
                    finished = True
                elif kind == "response.incomplete":
                    response = obj.get("response") or {}
                    self._usage(response)
                    reason = str((response.get("incomplete_details") or {}).get("reason") or "")
                    self.last_stop_reason = norm_stop(reason) or "length"
                    finished = True
                    if not wrote:
                        if self.last_stop_reason == "filter":
                            raise make_error(fmt("{service} blocked the reply.", service=LABEL), hint=HINT_BLOCKED,
                                             code="content_filter")
                        raise make_error(
                            fmt("{service} ran out of room before writing anything.", service=LABEL), hint=HINT_ROOM,
                            code="max_output_tokens"
                        )
                elif kind == "response.failed":
                    response = obj.get("response") or {}
                    self._usage(response)
                    raise self._event_error(response.get("error") or {})
                elif kind == "error":
                    raise self._event_error(obj.get("error") if isinstance(obj.get("error"), dict) else obj)
        if refusal and not wrote:
            self.last_stop_reason = "refusal"
            raise make_error(fmt("{service} declined this request.", service=LABEL), hint=HINT_BLOCKED, code="refusal")
        if not finished:
            # Streamed text is provisional until the completed event arrives.
            raise make_error(
                fmt("The connection to {service} closed before the reply was finished.", service=LABEL),
                retryable=True, hint=HINT_SERVER, kind="stream",
            )

    def _usage(self, response: Any) -> None:
        usage = (response or {}).get("usage") if isinstance(response, dict) else None
        if not isinstance(usage, dict):
            return
        details = usage.get("input_tokens_details") or {}
        self.last_usage = Usage(
            input_tokens=int(usage.get("input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
            cached_tokens=int(details.get("cached_tokens") or 0) if isinstance(details, dict) else 0,
        )

    def _event_error(self, error: dict[str, Any]) -> ProviderError:
        code = str(error.get("code") or "")
        kind = str(error.get("type") or "")
        if not code and kind not in ("", "error"):
            code = kind
        status = _CODE_STATUS.get(code, 400 if "invalid" in code else 500)
        err = error_from_status(self.label, status, {"error": error}, model=self.model)
        err.kind = "stream"  # type: ignore[attr-defined]
        return err

    # -- probes

    async def _probe(self) -> None:
        await self._get_json(f"{self.base_url}/models/{model_path(LABEL, self.model)}")

    async def list_models(self) -> list[str]:
        rows = parse_model_list(await self._get_json(self._models_url()))
        return sort_openai_models(rows)


_SKIP = (
    "image", "audio", "realtime", "transcribe", "tts", "embedding", "whisper", "moderation",
    "live", "instruct", "search", "dall-e", "sora", "codex", "cyber", "babbage", "davinci",
)
_KEEP_PREFIX = ("gpt-", "o1", "o3", "o4", "chatgpt-")


def sort_openai_models(rows: list[dict[str, Any]]) -> list[str]:
    """Chat models that take images, newest first."""
    keep: list[tuple[int, str]] = []
    for row in rows:
        model_id = str(row.get("id") or "")
        low = model_id.lower()
        if not low.startswith(_KEEP_PREFIX) or any(s in low for s in _SKIP):
            continue
        keep.append((int(row.get("created") or 0), model_id))
    keep.sort(key=lambda r: (-r[0], r[1]))
    return [model_id for _, model_id in keep]
