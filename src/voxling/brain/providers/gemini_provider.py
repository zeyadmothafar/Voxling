"""Google Gemini, over ``models/{model}:streamGenerateContent?alt=sse``.

A thin ``httpx`` client: no SDK.

- The key goes in the ``x-goog-api-key`` header, never in the URL.
- The system prompt is ``systemInstruction``; each screenshot is an
  ``inlineData`` JPEG part placed before the text part.
- ``generateContent`` is stateless: nothing is stored server-side. (Google's
  newer Interactions API keeps each exchange by default, which is not what a
  screen agent wants, so it is deliberately not used.)
- No ``temperature`` / ``topP`` / ``topK``: current Gemini models ignore them
  and Google has said later ones will reject them.
- Reasoning depth is ``thinkingConfig.thinkingLevel``, clamped to the levels
  each model family documents. Thinking tokens count against
  ``maxOutputTokens``, so headroom is added on top of the caller's number.
- Gemini models point most accurately in 0..1000 coordinates, so
  ``coordinate_space`` is ``"norm1000"``. Gemini's own habit is to write Y
  before X: the planner prompt must say "X then Y" explicitly.
"""
from __future__ import annotations

import re
from typing import Any, AsyncIterator, Mapping

import httpx

from ...core import service
from ...core.text import N_, fmt
from ...core.types import ProviderError, Usage
from .base import (
    HINT_BLOCKED,
    HINT_KEY,
    HINT_ROOM,
    HINT_SERVER,
    HttpProvider,
    Prepared,
    b64,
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

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
LABEL = "Gemini"

_STATUS_HTTP = {
    "UNAUTHENTICATED": 401,
    "PERMISSION_DENIED": 403,
    "NOT_FOUND": 404,
    "RESOURCE_EXHAUSTED": 429,
    "INVALID_ARGUMENT": 400,
    "FAILED_PRECONDITION": 400,
    "UNAVAILABLE": 503,
    "INTERNAL": 500,
    "DEADLINE_EXCEEDED": 504,
}

_BLOCKING = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "RECITATION", "SPII", "IMAGE_SAFETY", "LANGUAGE", "OTHER"}


def thinking_levels(model: str) -> tuple[str, ...] | None:
    """``thinkingLevel`` values a model accepts; ``None``: send no thinking setting."""
    m = model.lower()
    if m.startswith(("gemini-4-neon", "gemini-4-hydrogen")):
        return ("low", "medium", "high", "xhigh")
    if m.startswith("gemini-4"):
        return ("low", "medium", "high")  # Carbon, Argon and names we do not know yet
    if m.startswith(("gemini-3.6-flash", "gemini-3.5-flash", "gemini-3.1-flash-lite")):  # 3.5-flash takes minimal too
        return ("minimal", "low", "medium", "high")
    if m.startswith("gemini-3"):
        return ("low", "medium", "high")
    return None  # 2.5 and earlier use a token budget instead; leave their default alone


def clean_model(model: str) -> str:
    model = model.strip()
    return model[len("models/") :] if model.startswith("models/") else model


class GeminiProvider(HttpProvider):
    coordinate_space = "norm1000"
    key_header = "x-goog-api-key"

    def __init__(
        self,
        model: str,
        *,
        key: str = "",
        base_url: str = DEFAULT_BASE_URL,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        base_url = service.base(key, base_url)  # a Voxling key goes to Voxling's service, and nowhere else
        super().__init__("gemini", clean_model(model), base_url=base_url, key=key, label=LABEL, transport=transport)
        self._quirks = quirks(self.base_url, self.model)

    # -- request

    def _body(self, prepared: Prepared, max_tokens: int, effort: str) -> dict[str, Any]:
        contents: list[dict[str, Any]] = []
        for turn in prepared.turns:
            parts: list[dict[str, Any]] = []
            if turn.role != "assistant":
                parts.extend({"inlineData": {"mimeType": "image/jpeg", "data": b64(img)}} for img in turn.images)
            if turn.text:
                parts.append({"text": turn.text})
            contents.append({"role": "model" if turn.role == "assistant" else "user", "parts": parts})
        config: dict[str, Any] = {}
        budget = max(1, int(max_tokens))
        level = None if "no_thinking" in self._quirks else nearest_effort(effort, thinking_levels(self.model))
        if level:
            config["thinkingConfig"] = {"thinkingLevel": level}
            budget += thinking_headroom(level)
        elif not self.model.lower().startswith(("gemini-1", "gemini-2.0")):
            budget += thinking_headroom("low")  # a thinking model left on its default
        config["maxOutputTokens"] = budget
        body: dict[str, Any] = {"contents": contents, "generationConfig": config}
        if prepared.system:
            body["systemInstruction"] = {"parts": [{"text": prepared.system}]}
        return body

    def _adapt(self, err: ProviderError) -> bool:
        if "no_thinking" not in self._quirks and mentions(err, "thinking", "thinkinglevel", "thinking_level"):
            self._quirks.add("no_thinking")
            return True
        return False

    def _status_error(self, status: int, body: bytes, headers: Mapping[str, str]) -> ProviderError:
        text = bytes(body or b"").decode("utf-8", "replace")
        if status == 400 and ("API_KEY_INVALID" in text or "API key not valid" in text):
            # Gemini answers a bad key with 400, not 401.
            return make_error(fmt("{service} rejected the key.", service=LABEL), status=401, hint=HINT_KEY, code="API_KEY_INVALID")
        lowered = text.lower()
        if status == 400 and ("enable billing" in lowered or "free tier is not available" in lowered):
            # The free tier is not offered in this country: the key works once billing is on.
            return make_error(fmt("{service} needs billing turned on for this key here.", service=LABEL), status=402,
                              hint=N_("Turn on billing for the key in Google AI Studio, or pick another service in "
                                      "Settings > Your key."), code="billing_required")
        if status == 400 and "location is not supported" in lowered:
            return make_error(fmt("{service} does not offer this in your country yet.", service=LABEL), status=400,
                              hint=N_("Pick another service in Settings > Your key."), code="unsupported_location")
        return error_from_status(self.label, status, body, model=self.model, headers=headers)

    # -- streaming

    async def _stream_once(self, prepared: Prepared, max_tokens: int, effort: str) -> AsyncIterator[str]:
        body = self._body(prepared, max_tokens, effort)
        url = f"{self.base_url}/models/{model_path(LABEL, self.model)}:streamGenerateContent?alt=sse"
        wrote = False
        finish = ""
        async with self._open(url, body) as resp:
            async for ev in iter_sse(resp.aiter_bytes()):
                obj = loads(ev.data)
                if isinstance(obj, list):
                    obj = obj[0] if obj else None
                if not isinstance(obj, dict):
                    continue
                if obj.get("error"):
                    raise self._chunk_error(obj["error"])
                self._usage(obj.get("usageMetadata"))
                feedback = obj.get("promptFeedback") or {}
                if isinstance(feedback, dict) and feedback.get("blockReason"):
                    self.last_stop_reason = "filter"
                    raise make_error(
                        fmt("{service} blocked the request ({reason}).", service=LABEL,  # tr: {reason} is Google's own word for it, in English
                            reason=_plain(feedback['blockReason'])),
                        hint=HINT_BLOCKED, code="blocked",
                    )
                candidates = obj.get("candidates") or []
                cand = candidates[0] if candidates and isinstance(candidates[0], dict) else {}
                for part in (cand.get("content") or {}).get("parts") or []:
                    if not isinstance(part, dict) or part.get("thought"):
                        continue  # thought summaries are not commands
                    text = part.get("text")
                    if isinstance(text, str) and text:
                        wrote = True
                        yield text
                if cand.get("finishReason"):
                    finish = str(cand["finishReason"])
        self.last_stop_reason = norm_stop(finish) or (finish.lower() if finish else "")
        if wrote and finish:
            return
        if finish == "MAX_TOKENS":
            raise make_error(fmt("{service} ran out of room before writing anything.", service=LABEL), hint=HINT_ROOM,
                             code="max_tokens")
        if finish in _BLOCKING:
            raise make_error(fmt("{service} blocked the reply ({reason}).", service=LABEL, reason=_plain(finish)),  # tr: {reason} is Google's own word for it, in English
                             hint=HINT_BLOCKED, code="blocked")
        if not finish:
            raise make_error(
                fmt("The connection to {service} closed before the reply was finished.", service=LABEL),
                retryable=True, hint=HINT_SERVER, kind="stream",
            )

    def _usage(self, meta: Any) -> None:
        if not isinstance(meta, dict):
            return
        self.last_usage = Usage(
            input_tokens=int(meta.get("promptTokenCount") or 0),
            output_tokens=int(meta.get("candidatesTokenCount") or 0) + int(meta.get("thoughtsTokenCount") or 0),
            cached_tokens=int(meta.get("cachedContentTokenCount") or 0),
        )

    def _chunk_error(self, error: Any) -> ProviderError:
        code = error.get("code") if isinstance(error, dict) else None
        status = code if isinstance(code, int) and 400 <= code < 600 else None
        if status is None and isinstance(error, dict):
            status = _STATUS_HTTP.get(str(error.get("status") or ""), 500)
        err = error_from_status(self.label, status or 500, {"error": error}, model=self.model)
        err.kind = "stream"  # type: ignore[attr-defined]
        return err

    # -- probes

    async def _probe(self) -> None:
        await self._get_json(f"{self.base_url}/models/{model_path(LABEL, self.model)}")

    async def list_models(self) -> list[str]:
        payload = await self._get_json(f"{self.base_url}/models?pageSize=1000")
        return sort_gemini_models(parse_model_list(payload, key="models"))


def _plain(reason: Any) -> str:
    return str(reason).replace("_", " ").lower()


_SKIP = (
    "tts", "image", "embedding", "embed", "live", "transcribe", "banana", "audio", "aqa",
    "robotics", "computer-use", "omni", "veo", "imagen", "lyria", "genie", "gemma", "learnlm",
)


def _version_key(model_id: str) -> tuple[float, int]:
    m = re.match(r"gemini-(\d+(?:\.\d+)?)", model_id)
    version = float(m.group(1)) if m else 0.0
    return (-version, 1 if ("preview" in model_id or "exp" in model_id) else 0)


def sort_gemini_models(rows: list[dict[str, Any]]) -> list[str]:
    """Text-and-image chat models, newest generation first, stable before preview."""
    out: list[str] = []
    for row in rows:
        model_id = clean_model(str(row.get("name") or row.get("baseModelId") or ""))
        methods = row.get("supportedGenerationMethods")
        if isinstance(methods, list) and "generateContent" not in methods:
            continue
        if not model_id.startswith("gemini") or any(s in model_id for s in _SKIP):
            continue
        if model_id not in out:
            out.append(model_id)
    out.sort(key=lambda mid: (_version_key(mid), mid))
    return out
