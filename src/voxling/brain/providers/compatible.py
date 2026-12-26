"""One OpenAI-compatible chat-completions streaming client.

Serves OpenRouter, Groq, Ollama, LM Studio and the generic
``openai-compatible`` entry (any server that speaks ``/chat/completions``,
which is also how a hosted Voxling gateway would plug in).

Servers differ in small ways, so each vendor has a short profile (which
token-limit field to send, whether to send a temperature or a reasoning
setting, how many images a request may carry). When a server still rejects an
optional field with a 400, the field is swapped or dropped, remembered for
that model, and the request is sent again.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, AsyncIterator
from urllib.parse import urlsplit

import httpx

from ...core.text import N_, fmt, marked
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
    nearest_effort,
    norm_stop,
    parse_model_list,
    quirks,
    thinking_headroom,
)


@dataclass(frozen=True)
class Profile:
    label: str
    base_url: str = ""
    local: bool = False
    needs_key: bool = False
    token_field: str = "max_tokens"  # or "max_completion_tokens"
    temperature: float | None = None  # None: do not send one
    reasoning: str = ""  # "" | "object" (reasoning: {effort}) | "flat" (reasoning_effort)
    reasoning_levels: tuple[str, ...] = ("low", "medium", "high")
    usage_option: bool = True  # send stream_options.include_usage
    max_images: int | None = None
    may_think: bool = False  # any model may run here, also one that thinks first and has no setting for it


PROFILES: dict[str, Profile] = {
    "openrouter": Profile(
        label="OpenRouter",
        base_url="https://openrouter.ai/api/v1",
        needs_key=True,
        token_field="max_completion_tokens",
        reasoning="object",
        usage_option=False,  # OpenRouter always includes usage in the last chunk
    ),
    "groq": Profile(
        label="Groq",
        base_url="https://api.groq.com/openai/v1",
        needs_key=True,
        token_field="max_completion_tokens",
        temperature=0.2,
        reasoning="flat",
        max_images=3,  # Groq's documented per-request image limit for its vision model
    ),
    "ollama": Profile(
        label="Ollama",
        base_url="http://localhost:11434/v1",
        local=True,
        temperature=0.2,
        reasoning="flat",
        may_think=True,
    ),
    "lmstudio": Profile(
        label="LM Studio",
        base_url="http://localhost:1234/v1",
        local=True,
        temperature=0.2,
        may_think=True,
    ),
    "openai-compatible": Profile(label=N_("OpenAI-compatible server"), may_think=True),  # tr: a service: any server that works like OpenAI's
}

# Groq documents reasoning_effort for these families only (with different values each).
_GROQ_REASONING = {
    "qwen/": ("none", "low", "medium", "high"),
    "openai/gpt-oss": ("low", "medium", "high"),
    "meta-models/muse": ("low", "medium", "high", "xhigh"),
}


def coordinate_space_for(vendor: str, model: str) -> str:
    """Which coordinates a model localises best in.

    Qwen3-VL is trained on 0..1000 coordinates, wherever it runs. OpenRouter: Gemini
    models (``google/...``) work in 0..1000, everything else in pixels. For the other
    servers the same holds for Gemini served through a gateway.
    """
    m = model.lower()
    if "qwen3-vl" in m:
        return "norm1000"
    if vendor == "openrouter":
        return "norm1000" if m.startswith("google/") else "pixels"
    if m.startswith("google/") or "gemini" in m:
        return "norm1000"
    return "pixels"


class ThinkStripper:
    """Drops a leading ``<think>…</think>`` block from streamed text.

    Local reasoning models write their thoughts inline before the answer. Only
    a block at the very start is removed, so a command that happens to contain
    the tag later is left alone.

    Some servers put the opening tag into the prompt, so the reply starts inside the
    thoughts and only ``</think>`` is written. ``lone`` is how many characters are held
    back at the start to see whether that tag comes; ``always`` holds everything until
    it does (a model already seen to do this). ``found_lone`` says it happened.
    """

    OPEN, CLOSE = "<think>", "</think>"
    LONE = 64

    def __init__(self, lone: int = 0, always: bool = False) -> None:
        self._state = "start"  # start | inside | after | pass
        self._buf = ""
        self._lone, self._always = lone, always
        self._seen = ""  # the end of what was passed on, to notice a tag that came too late to be held
        self.found_lone = False

    def feed(self, text: str) -> str:
        if self._state == "pass":
            if self._lone and not self.found_lone:
                self._seen = (self._seen + text)[-(len(text) + len(self.CLOSE)) :]
                self.found_lone = "\n" + self.CLOSE in self._seen
            return text
        self._buf += text
        if self._state == "start":
            lead = self._buf.lstrip()
            if lead.startswith(self.OPEN):
                self._state, self._buf = "inside", lead[len(self.OPEN) :]
            elif self.OPEN.startswith(lead):
                return ""  # could still become the tag: wait for more
            elif self._lone and (end := self._buf.find(self.CLOSE)) >= 0 and self._buf[:end][-1:] not in ('"', "'", "`"):
                self.found_lone = True
                self._state, self._buf = "after", self._buf[end + len(self.CLOSE) :]
            elif self._always or len(self._buf) < self._lone:
                return ""  # the thoughts may have begun before the reply did
            else:
                self._state, out, self._buf = "pass", self._buf, ""
                self._seen = out[-len(self.CLOSE) :]
                self.found_lone = bool(self._lone) and "\n" + self.CLOSE in out
                return out
        if self._state == "inside":
            end = self._buf.find(self.CLOSE)
            if end < 0:
                self._buf = self._buf[-(len(self.CLOSE) - 1) :]  # keep a possible partial close tag
                return ""
            self._state, self._buf = "after", self._buf[end + len(self.CLOSE) :]
        if self._state == "after":
            rest = self._buf.lstrip("\r\n ")
            if not rest:
                self._buf = ""
                return ""
            self._state, self._buf = "pass", ""
            return rest
        return ""

    def flush(self) -> str:
        out = self._buf if self._state == "start" else ""
        self._buf = ""
        return out


class CompatibleProvider(HttpProvider):
    """Chat completions with images, streamed."""

    def __init__(
        self,
        vendor: str,
        model: str,
        *,
        base_url: str = "",
        key: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        profile = PROFILES.get(vendor, PROFILES["openai-compatible"])
        base_url = base_url or profile.base_url
        if profile.local and not urlsplit(base_url).path.strip("/"):
            # "http://localhost:11434", as Ollama itself and the Settings hint write it: its
            # OpenAI-compatible API is under /v1, and the bare address answers 404.
            base_url = base_url.rstrip("/") + "/v1"
        super().__init__(
            vendor, model, base_url=base_url, key=key, label=marked(profile.label),
            local=profile.local, transport=transport,
        )
        self.profile = profile
        self.max_images = profile.max_images
        self.coordinate_space = coordinate_space_for(vendor, model)
        self._quirks = quirks(self.base_url, model)

    # -- request

    def _reasoning_levels(self) -> tuple[str, ...] | None:
        if not self.profile.reasoning or "no_reasoning" in self._quirks:
            return None
        if self.vendor == "groq":
            m = self.model.lower()
            return next((levels for prefix, levels in _GROQ_REASONING.items() if m.startswith(prefix)), None)
        return self.profile.reasoning_levels

    def _body(self, prepared: Prepared, max_tokens: int, effort: str) -> dict[str, Any]:
        messages: list[dict[str, Any]] = []
        if prepared.system:
            messages.append({"role": "system", "content": prepared.system})
        for turn in prepared.turns:
            if turn.role == "assistant" or not turn.images:
                messages.append({"role": turn.role, "content": turn.text})
                continue
            parts: list[dict[str, Any]] = [
                {"type": "image_url", "image_url": {"url": data_url(img)}} for img in turn.images
            ]
            if turn.text:
                parts.append({"type": "text", "text": turn.text})
            messages.append({"role": "user", "content": parts})
        body: dict[str, Any] = {"model": self.model, "messages": messages, "stream": True}
        if self.profile.usage_option and "no_stream_options" not in self._quirks:
            body["stream_options"] = {"include_usage": True}

        budget = max(16, int(max_tokens))
        level = nearest_effort(effort, self._reasoning_levels())
        if level:
            if self.profile.reasoning == "object":
                body["reasoning"] = {"effort": level, "exclude": True}  # do not stream the reasoning text back
            else:
                body["reasoning_effort"] = level
            budget += thinking_headroom(level)
        elif self.profile.may_think and not self.profile.reasoning:
            budget += thinking_headroom(None)  # nothing says whether this model thinks first: leave it room

        field = self.profile.token_field
        if "swap_token_field" in self._quirks:
            field = "max_tokens" if field == "max_completion_tokens" else "max_completion_tokens"
        body[field] = budget

        if self.profile.temperature is not None and "no_temperature" not in self._quirks:
            body["temperature"] = self.profile.temperature
        return body

    def _adapt(self, err: ProviderError) -> bool:
        q = self._quirks
        if "swap_token_field" not in q and mentions(err, "max_tokens", "max_completion_tokens"):
            q.add("swap_token_field")
            return True
        if "no_temperature" not in q and self.profile.temperature is not None and mentions(err, "temperature"):
            q.add("no_temperature")
            return True
        if "no_reasoning" not in q and self.profile.reasoning and mentions(err, "reasoning", "think"):
            q.add("no_reasoning")
            return True
        if "no_stream_options" not in q and self.profile.usage_option and mentions(err, "stream_options", "include_usage"):
            q.add("no_stream_options")
            return True
        return False

    # -- streaming

    async def _resolve_model(self) -> None:
        """Local servers: with no model named, use the one that is loaded."""
        if self.model:
            return
        rows = parse_model_list(await self._get_json(self._models_url()))
        ids = sort_models(self.vendor, rows)
        if not ids:
            raise make_error(
                fmt("{service} has no model loaded.", service=self.label),
                hint=fmt("Load a vision model in {service}, or name one in Settings > Your key.", service=self.label),
            )
        self.model = ids[0]
        self.name = f"{self.vendor}:{self.model}"
        self.coordinate_space = coordinate_space_for(self.vendor, self.model)
        self._quirks = quirks(self.base_url, self.model)

    async def _stream_once(self, prepared: Prepared, max_tokens: int, effort: str) -> AsyncIterator[str]:
        await self._resolve_model()
        body = self._body(prepared, max_tokens, effort)
        strip = ThinkStripper(ThinkStripper.LONE if self.profile.may_think else 0, "lone_think" in self._quirks)
        wrote = False
        finish = ""
        done: list[bool] = []
        async with self._open(f"{self.base_url}/chat/completions", body) as resp:
            async for ev in iter_sse(resp.aiter_bytes(), on_done=lambda: done.append(True)):
                obj = loads(ev.data)
                if not isinstance(obj, dict):
                    continue
                if obj.get("error"):
                    raise self._chunk_error(obj["error"])
                self._usage(obj.get("usage") or (obj.get("x_groq") or {}).get("usage"))
                choices = obj.get("choices") or []
                choice = choices[0] if choices and isinstance(choices[0], dict) else {}
                delta = choice.get("delta") or {}
                text = _content_text(delta.get("content")) if isinstance(delta, dict) else ""
                if text:
                    text = strip.feed(text)
                    if text:
                        wrote = True
                        yield text
                if choice.get("finish_reason"):
                    finish = str(choice["finish_reason"])
        tail = strip.flush()
        if strip.found_lone:
            self._quirks.add("lone_think")  # from its next reply on, its thoughts are held back whole
        elif "lone_think" in self._quirks and tail:
            if norm_stop(finish) == "length":
                tail = ""  # still in its thoughts when the room ran out: they are not the answer
            else:
                self._quirks.discard("lone_think")
        if tail:
            wrote = True
            yield tail
        # "end" only when the server said the reply is complete: a finish reason, or at
        # least [DONE] from a server that sends none. A connection that drops mid-reply
        # stays "" and raises below, so a half-written last command is never run.
        self.last_stop_reason = norm_stop(finish) or ("end" if wrote and done else "")
        if wrote and (finish or done):
            return
        if wrote:
            raise make_error(
                fmt("The connection to {service} closed before the reply was finished.", service=self.label),
                retryable=True, hint=HINT_SERVER, kind="stream",
            )
        if self.last_stop_reason == "length":
            raise make_error(fmt("{service} ran out of room before writing anything.", service=self.label), hint=HINT_ROOM,
                             code="length")
        if self.last_stop_reason == "filter":
            raise make_error(fmt("{service} blocked the reply.", service=self.label), hint=HINT_BLOCKED, code="content_filter")
        if not finish:
            raise make_error(
                fmt("The connection to {service} closed before the reply started.", service=self.label),
                retryable=True, hint=HINT_SERVER, kind="stream",
            )

    def _usage(self, usage: Any) -> None:
        if not isinstance(usage, dict):
            return
        details = usage.get("prompt_tokens_details") or {}
        self.last_usage = Usage(
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            cached_tokens=int(details.get("cached_tokens") or 0) if isinstance(details, dict) else 0,
        )

    def _chunk_error(self, error: Any) -> ProviderError:
        """An error delivered inside an HTTP 200 stream."""
        code = error.get("code") if isinstance(error, dict) else None
        status = code if isinstance(code, int) and 400 <= code < 600 else 500
        if isinstance(code, str) and "rate" in code:
            status = 429
        err = error_from_status(self.label, status, {"error": error}, model=self.model)
        err.kind = "stream"  # type: ignore[attr-defined]
        return err

    def _status_error(self, status: int, body: bytes, headers: Any) -> ProviderError:
        err = super()._status_error(status, body, headers)
        if status == 404 and self.local and self.model:
            if self.vendor == "ollama":
                err.hint = fmt('{service} does not have "{model}" yet. Download or load it there first '
                               "(ollama pull {model}).", service=self.label, model=self.model)  # tr: hint under an error; keep "ollama pull" as it is: it is a command
            else:
                err.hint = fmt('{service} does not have "{model}" yet. Download or load it there first.',
                               service=self.label, model=self.model)  # tr: hint under an error
        return err

    # -- probes

    async def _probe(self) -> None:
        if self.vendor == "openrouter":
            # The model list is public there; this endpoint is the one that checks the key.
            try:
                await self._get_json(f"{self.base_url}/key")
            except ProviderError as err:
                if err.status in (401, 403):
                    raise
        rows = parse_model_list(await self._get_json(self._models_url()))
        ids = {str(r.get("id")) for r in rows if r.get("id")}
        if self.model and ids and self.model not in ids and f"{self.model}:latest" not in ids:
            raise self._status_error(404, b"", {})

    async def list_models(self) -> list[str]:
        rows = parse_model_list(await self._get_json(self._models_url()))
        return sort_models(self.vendor, rows)


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # some servers stream content parts
        return "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    return ""


_NOT_CHAT = ("whisper", "tts", "embed", "guard", "moderation", "rerank", "orpheus", "transcribe", "speech")


def sort_models(vendor: str, rows: list[dict[str, Any]]) -> list[str]:
    """Usable chat models, vision-capable ones first where the server says, newest first."""
    ranked: list[tuple[int, int, str]] = []
    for row in rows:
        model_id = str(row.get("id") or "")
        if not model_id or any(s in model_id.lower() for s in _NOT_CHAT):
            continue
        arch = row.get("architecture") if isinstance(row.get("architecture"), dict) else {}
        inputs = arch.get("input_modalities") or row.get("input_modalities")
        if isinstance(inputs, list):
            if vendor == "openrouter" and "image" not in inputs:
                continue  # OpenRouter says which models can see; keep only those
            sees = 0 if "image" in inputs else 1
        else:
            sees = 0
        created = row.get("created")
        ranked.append((sees, -int(created) if isinstance(created, (int, float)) else 0, model_id))
    ranked.sort()
    return [model_id for _, _, model_id in ranked]
