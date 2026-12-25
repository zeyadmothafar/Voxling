"""OpenAI Realtime: one speech-to-speech WebSocket conversation, a drop-in for ``GeminiLiveBackend``.

A thin client over the ``websockets`` package: no SDK. Written from OpenAI's Realtime documentation
(December 2026): https://developers.openai.com/api/docs/guides/realtime,
https://developers.openai.com/api/docs/guides/realtime-conversations,
https://developers.openai.com/api/reference/resources/realtime/client-events and
https://developers.openai.com/api/reference/resources/realtime/server-events.

- Address: ``wss://api.openai.com/v1/realtime?model=<model>`` (the GA interface: no
  ``OpenAI-Beta`` header). The key travels only in the ``Authorization: Bearer`` handshake
  header, never in the address, a log line, an exception or ``repr``; the ``websockets``
  library's own debug log, which prints handshake headers, is switched off for these
  connections, and redirects are never followed.
- Setup: the service greets with ``session.created``; Voxling answers with one ``session.update``
  (instructions, tools, voice, 24 kHz PCM both ways, input transcription, voice activity
  detection that interrupts the answer) and waits for ``session.updated`` before ``ready``.
- Turns: voice activity detection runs on the service, but with ``create_response`` off: when the
  service commits the user's speech, Voxling adds the newest screen picture (if it changed) and
  then sends ``response.create`` itself, so the model answers with a current view of the screen.
  Typed text and tool results start a response the same way, never while one is running or
  while a tool call of the model is still unanswered.
- Audio: the microphone gives ``INPUT_RATE`` (16 kHz) PCM; the Realtime API takes 24 kHz PCM
  only, so it is resampled here (linear, stateful across chunks: no click at chunk edges).
  The answer arrives as 24 kHz PCM, which is ``OUTPUT_RATE``: it is played as it is.
- Interruptions: when the service hears the user start speaking while Voxling's answer is still
  playing, ``interrupted`` stops playback, and the answer is cut in the conversation at the point
  the user heard (``conversation.item.truncate``), so the model knows what was not said. The
  service cancels the running response itself (``interrupt_response``).
- A session lasts at most 60 minutes and cannot be resumed. When it is about to expire (and the
  conversation is between turns), on ``session_expired`` or on an unexpected drop, the backend
  opens a fresh session with the same instructions and tools, and adds a short note of what was
  said so far. Audio and pictures are dropped while it is away; typed text and tool results wait
  (a result for a call of the old session goes out as a note, since the new session has no such
  call).

Transcript lines follow ``gemini.py``: the user's line (``transcript_in``) ends when the model
starts answering or when its transcription completes; Voxling's line (``transcript_out``) ends at
the end of the response or at an interruption. The ending event carries ``final=True`` and empty
``text``. Transcription of the user's speech runs separately from the model and can lag behind
it, so the model's first output of a response is held back (at most ``TRANSCRIPT_WAIT_S`` after
the speech was committed) until the user's words are in: the session sees the request before the
answer, as it does with Gemini.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import collections
import itertools
import json
import logging
import math
import time
import uuid
from typing import Any, AsyncIterator, Awaitable, Callable, Mapping, Sequence
from urllib.parse import urlsplit, urlunsplit

import numpy as np

from ...core.redact import hide_voxling_keys
from ...core.text import N_, fmt
from ...core.types import ProviderError
from ..providers.base import (
    HINT_NETWORK,
    USER_AGENT,
    check_base_url,
    make_error,
    model_path,
    read_key,
    remember_secret,
    scrub,
)
from .base import INPUT_RATE, OUTPUT_RATE, LiveEvent, LivePrices, LiveUsage, ToolSpec

try:  # a missing package fails at connect(), not at import
    from websockets import exceptions as ws_exc
    from websockets.asyncio.client import connect as _ws_connect

    class ws_connect(_ws_connect):  # type: ignore[no-redef]  # noqa: N801
        """Never follow a redirect: the key travels in a header, which websockets would carry along."""

        def process_redirect(self, exc: Exception) -> Exception | str:
            return exc
except Exception:  # pragma: no cover - depends on the install
    ws_exc = None  # type: ignore[assignment]
    ws_connect = None  # type: ignore[assignment]

log = logging.getLogger("voxling.live.openai")

# The websockets library logs every handshake header at DEBUG, the key included.
_WIRE_LOG = logging.getLogger("voxling.live.openai.wire")
_WIRE_LOG.disabled = True

LABEL = "OpenAI"
DEFAULT_MODEL = "gpt-realtime-2.1"  # OpenAI's recommended realtime model (its model page, December 2026)
MINI_MODEL = "gpt-realtime-2.1-mini"  # the faster, cheaper one
MODELS: tuple[str, ...] = (DEFAULT_MODEL, MINI_MODEL)
DEFAULT_URL = "wss://api.openai.com/v1/realtime"
WIRE_RATE = 24_000  # the Realtime API's PCM rate, both ways ("audio/pcm" is 24 kHz only)
MAX_FPS = 1.0  # how often the session offers a frame; what goes out is decided below
DEFAULT_VOICE = "marin"  # OpenAI recommends marin or cedar for the best quality

# The voices of the Realtime API (session.update reference), each with a one-word character for
# the voice list. The characters reuse words of LIVE_VOICES in voxling.ui.settings, so they are
# translated already. A voice cannot change once the model has spoken in a session.
REALTIME_VOICES: tuple[tuple[str, str], ...] = (
    ("marin", N_("friendly")), ("cedar", N_("warm")), ("alloy", N_("even")),  # tr: how a voice sounds
    ("ash", N_("clear")), ("ballad", N_("gentle")), ("coral", N_("bright")),  # tr: how a voice sounds
    ("echo", N_("smooth")), ("sage", N_("soft")), ("shimmer", N_("breezy")),  # tr: how a voice sounds
    ("verse", N_("lively")),  # tr: how a voice sounds
)
VOICE_NAMES = frozenset(name for name, _ in REALTIME_VOICES)

# Speech recognition of the user's side (``audio.input.transcription``), tried in this order: a
# model the service refuses in a session gets the next one. gpt-realtime-whisper streams words
# while the user speaks; the others are older models OpenAI lists as deprecated.
TRANSCRIBE_MODELS: tuple[str, ...] = ("gpt-realtime-whisper", "gpt-4o-mini-transcribe", "whisper-1")
# What recognition costs (model pages, December 2026): per minute, or per million tokens.
TRANSCRIBE_USD_PER_MINUTE = {"gpt-realtime-whisper": 0.017, "whisper-1": 0.006}
TRANSCRIBE_USD_PER_MTOK = {"gpt-4o-mini-transcribe": {"audio": 3.00, "text": 1.25, "out": 5.00}}

# USD per million tokens (OpenAI's model pages, December 2026). Cached input is what the service
# serves from its prompt cache: most of a long conversation is re-read from it on every turn.
PRICES: dict[str, LivePrices] = {
    DEFAULT_MODEL: LivePrices(in_text=4.00, in_audio=32.00, in_image=5.00, out_text=24.00, out_audio=64.00,
                              cached_text=0.40, cached_audio=0.40, cached_image=0.50),
    MINI_MODEL: LivePrices(in_text=0.60, in_audio=10.00, in_image=0.80, out_text=2.40, out_audio=20.00,
                           cached_text=0.06, cached_audio=0.30, cached_image=0.08),
}

# Screen pictures. The Realtime API has no video stream: a picture is a conversation item
# (``input_image``), and every picture in the conversation is billed again, as input, at every
# response after it. So:
# - A picture goes out only when the screen changed (the session already sends only changed
#   frames; the newest one waits here) and at most once every FRAME_INTERVAL_S.
# - Right before a response Voxling starts (the user finished speaking, typed something, or a tool
#   result came back) the newest changed picture goes out at once if the last one is older than
#   FRAME_ASK_GAP_S, so the model answers with the screen as it is now.
# - Only the newest pictures stay in the conversation: when IMAGES_MAX are in it, the older ones
#   are deleted (``conversation.item.delete``) down to IMAGES_KEEP. Deleting in a batch rather
#   than one by one matters: every deletion changes the conversation's prefix, and what comes
#   after it can no longer be served from the cheaper prompt cache on the next turn.
FRAME_INTERVAL_S = 5.0
FRAME_ASK_GAP_S = 1.0
IMAGES_KEEP = 3
IMAGES_MAX = 6

# Keep the conversation's context bounded, as gemini.py does: past this many tokens after the
# instructions the service drops the oldest part (keeping RETENTION of it). Every turn re-reads
# the whole context, so a smaller one costs less each minute.
CONTEXT_LIMIT_TOKENS = 40_000
CONTEXT_RETENTION = 0.5

TRANSCRIPT_WAIT_S = 1.2  # the most an answer is held back (after the user's speech was committed) for their words
SESSION_MAX_S = 60 * 60  # a Realtime session lasts at most 60 minutes
ROLLOVER_S = 90.0  # renew the session this long before it expires, between turns
CONTEXT_STALE_S = 10.0  # the service silent this long during a 'turn': the turn is over
RESPONSE_STALE_S = 15.0  # a response.create with no response.created this long: ask again later
HISTORY_LINES = 12  # lines of the conversation remembered for the note after a renewal
HISTORY_CHARS = 1500

HINT_KEY = N_("Check the OpenAI key in Settings > Your key.")  # tr: hint under an error in a conversation
HINT_QUOTA = N_("Wait a while, or check your plan and billing on the OpenAI platform.")  # tr: hint under an error in a conversation
HINT_CREDIT = N_("Check your plan and billing on the OpenAI platform.")  # tr: hint under an error in a conversation
HINT_MODEL = N_("Pick another conversation model in Settings > Your key.")  # tr: hint under an error in a conversation
HINT_LATER = N_("Try again in a moment.")  # tr: hint under an error in a conversation
HINT_TIMEOUT = N_("Check your internet connection and try again.")  # tr: hint under an error in a conversation
HINT_RESTART = N_("Start the conversation again.")  # tr: hint under an error in a conversation

# Error kinds a reconnect can fix; anything else ends the conversation.
_RECONNECTABLE = frozenset({"network", "timeout", "server", "expired"})
_SCHEMA_DROP = {"$schema", "$id", "$comment"}

ConnectFn = Callable[..., Awaitable[Any]]


# --------------------------------------------------------------------------- helpers


def clean_model(model: str) -> str:
    model = (model or "").strip()
    return model[len("models/"):] if model.startswith("models/") else model


def prices_for(model: str) -> LivePrices:
    """The price list of a model; an unknown one is priced like its family (the dearer guess)."""
    model = clean_model(model)
    if model in PRICES:
        return PRICES[model]
    return PRICES[MINI_MODEL] if "mini" in model else PRICES[DEFAULT_MODEL]


def transcription_language(language: str) -> str:
    """``"en"`` / ``"en-US"`` -> ``"en"`` (ISO-639-1, what the service takes); empty or auto -> ``""``."""
    lang = (language or "").strip().replace("_", "-").split("-")[0].lower()
    if not lang or lang == "auto" or not lang.isalpha() or len(lang) not in (2, 3):
        return ""
    return lang


def live_url(base_url: str = "") -> str:
    """The Realtime WebSocket address (without the model) for a base URL override.

    Accepts the REST base the OpenAI provider uses (``https://host/v1``), a bare
    ``ws(s)://host``, or the full ``.../v1/realtime`` endpoint. The cleartext rule of the
    providers applies: ``ws://`` only to this computer.
    """
    base = (base_url or "").strip()
    if not base:
        return DEFAULT_URL
    try:
        parts = urlsplit(base)
    except ValueError:
        parts = None
    scheme = {"https": "wss", "wss": "wss", "http": "ws", "ws": "ws"}.get(parts.scheme if parts else "")
    if parts is None or not scheme or not parts.hostname:
        raise make_error(
            fmt("The address for {service} is not a web address.", service=LABEL),
            hint=N_("Set it in Settings > Your key, for example https://api.openai.com/v1."),
        )
    web = urlunsplit(("https" if scheme == "wss" else "http", parts.netloc, parts.path, "", ""))
    check_base_url(LABEL, web, explicit=True)  # raises for credentials or cleartext to another machine
    path = parts.path.rstrip("/")
    if not path:
        path = "/v1"
    if not path.endswith("/realtime"):
        path += "/realtime"
    return urlunsplit((scheme, parts.netloc, path, "", ""))


def tool_schema(schema: Any) -> dict[str, Any]:
    """A tool's JSON Schema as the Realtime API takes it (plain JSON Schema; a few keys dropped)."""
    def clean(node: Any) -> Any:
        if isinstance(node, list):
            return [clean(n) for n in node]
        if not isinstance(node, Mapping):
            return node
        return {k: clean(v) for k, v in node.items() if k not in _SCHEMA_DROP}

    out = clean(schema) if isinstance(schema, Mapping) else {}
    if not out:
        out = {"type": "object", "properties": {}}
    if out.get("type") == "object":
        out.setdefault("properties", {})
    return out


def _dumps(obj: Any) -> str:
    return hide_voxling_keys(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str))


def _clip(text: str, limit: int = 200) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _count(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def usage_from(usage: Any, prices: LivePrices | None = None) -> LiveUsage:
    """``response.done``'s ``response.usage`` -> ``LiveUsage``.

    Cached tokens are booked apart from the rest (``cached_*``), because they cost a tenth or
    less. Without per-modality details the totals are booked as audio, which is what a voice
    conversation mostly is and the dearer guess.
    """
    out = LiveUsage(prices=prices)
    if not isinstance(usage, Mapping):
        return out
    details = usage.get("input_token_details")
    if isinstance(details, Mapping) and any(k in details for k in ("text_tokens", "audio_tokens", "image_tokens")):
        cached = details.get("cached_tokens_details")
        cached = cached if isinstance(cached, Mapping) else {}
        c_text, c_audio, c_image = (_count(cached.get(k)) for k in ("text_tokens", "audio_tokens", "image_tokens"))
        if not cached and _count(details.get("cached_tokens")):
            c_text = _count(details.get("cached_tokens"))  # a total without a split: the cheapest guess is text
        text, audio, image = (_count(details.get(k)) for k in ("text_tokens", "audio_tokens", "image_tokens"))
        out.cached_text, out.cached_audio, out.cached_image = min(c_text, text), min(c_audio, audio), min(c_image, image)
        out.in_text = text - out.cached_text
        out.in_audio = audio - out.cached_audio
        out.in_image = image - out.cached_image
    else:
        out.in_audio = _count(usage.get("input_tokens"))
    produced = usage.get("output_token_details")
    if isinstance(produced, Mapping) and any(k in produced for k in ("text_tokens", "audio_tokens")):
        out.out_text = _count(produced.get("text_tokens"))
        out.out_audio = _count(produced.get("audio_tokens"))
    else:
        out.out_audio = _count(usage.get("output_tokens"))
    return out


def transcription_usage(usage: Any, model: str, prices: LivePrices | None = None) -> LiveUsage | None:
    """What recognising the user's speech cost (``...input_audio_transcription.completed``'s usage)."""
    if not isinstance(usage, Mapping):
        return None
    kind = str(usage.get("type") or "")
    extra = 0.0
    if kind == "duration":
        try:
            seconds = max(0.0, float(usage.get("seconds") or 0.0))
        except (TypeError, ValueError):
            seconds = 0.0
        extra = seconds / 60.0 * TRANSCRIBE_USD_PER_MINUTE.get(model, max(TRANSCRIBE_USD_PER_MINUTE.values()))
    elif kind == "tokens":
        rates = TRANSCRIBE_USD_PER_MTOK.get(model)
        if rates is None:
            return None
        details = usage.get("input_token_details")
        details = details if isinstance(details, Mapping) else {}
        audio = _count(details.get("audio_tokens")) if details else _count(usage.get("input_tokens"))
        text = _count(details.get("text_tokens"))
        extra = (audio * rates["audio"] + text * rates["text"] + _count(usage.get("output_tokens")) * rates["out"]) / 1e6
    if extra <= 0:
        return None
    return LiveUsage(extra_usd=extra, prices=prices)


class Resampler:
    """Streaming linear resampling of 16-bit mono PCM, exact over any chunking.

    The last sample of each chunk is carried into the next, and the position of the next output
    sample is kept as a whole number of ``1/up`` input steps, so chunk edges never click and the
    total length never drifts (16 kHz -> 24 kHz is three samples out for every two in).
    """

    def __init__(self, in_rate: int = INPUT_RATE, out_rate: int = WIRE_RATE) -> None:
        g = math.gcd(int(in_rate), int(out_rate))
        self.up = int(out_rate) // g
        self.down = int(in_rate) // g
        self.reset()

    def reset(self) -> None:
        self._prev: np.ndarray | None = None  # the last input sample of the previous chunk
        self._pos = 0  # next output position, in 1/up input steps from self._prev (or the chunk start)
        self._odd = b""  # half a sample left over from an odd-length chunk

    def process(self, pcm: bytes) -> bytes:
        data = self._odd + bytes(pcm)
        if len(data) % 2:
            data, self._odd = data[:-1], data[-1:]
        else:
            self._odd = b""
        if not data:
            return b""
        if self.up == self.down:
            return data
        x = np.frombuffer(data, dtype="<i2").astype(np.float32)
        if self._prev is not None:
            x = np.concatenate((self._prev, x))
        span = (len(x) - 1) * self.up  # the last position that has a right-hand neighbour
        if self._pos > span:
            self._prev = x[-1:]
            self._pos -= span
            return b""
        n = (span - self._pos) // self.down + 1
        pos = self._pos + self.down * np.arange(n, dtype=np.int64)
        idx = pos // self.up
        frac = (pos % self.up).astype(np.float32) / self.up
        nxt = np.minimum(idx + 1, len(x) - 1)
        y = x[idx] + (x[nxt] - x[idx]) * frac
        self._pos = int(pos[-1]) + self.down - span
        self._prev = x[-1:]
        return np.clip(np.rint(y), -32768, 32767).astype("<i2").tobytes()


def _err(message: str, hint: str, kind: str, *, retryable: bool = False, status: int | None = None,
         detail: str = "", code: str = "") -> ProviderError:
    return make_error(message, hint=hint, kind=kind, retryable=retryable, status=status, detail=detail, code=code)


def _auth_error(**kw: Any) -> ProviderError:
    return _err(N_("OpenAI did not accept the key."), HINT_KEY, "auth", **kw)


def _credit_error(**kw: Any) -> ProviderError:
    return _err(N_("Your OpenAI account is out of credit."), HINT_CREDIT, "quota", **kw)


def _rate_error(**kw: Any) -> ProviderError:
    return _err(N_("You have used up your OpenAI quota for now."), HINT_QUOTA, "quota", retryable=True, **kw)


def _model_error(**kw: Any) -> ProviderError:
    return _err(N_("Your OpenAI key cannot use this conversation model."), HINT_MODEL, "model", **kw)


def _server_error(**kw: Any) -> ProviderError:
    return _err(N_("OpenAI is having trouble right now."), HINT_LATER, "server", retryable=True, **kw)


def _body_code(body: Any) -> tuple[str, str]:
    """(code, message) from an OpenAI error body, whatever its shape."""
    text = body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body or "")
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return "", text
    err = data.get("error") if isinstance(data, Mapping) else None
    if isinstance(err, Mapping):
        return str(err.get("code") or err.get("type") or ""), str(err.get("message") or "")
    return "", text


def error_for_status(status: int, body: bytes | str = b"", model: str = "") -> ProviderError:
    """A refused WebSocket handshake (HTTP status) -> a plain ProviderError."""
    code, message = _body_code(body)
    detail = _clip(scrub(message))
    if status in (401, 403) or code == "invalid_api_key":
        return _auth_error(status=status, detail=detail, code=code)
    if code == "insufficient_quota" or status == 402:
        return _credit_error(status=status, detail=detail, code=code)
    if status == 429:
        return _rate_error(status=status, detail=detail, code=code)
    if status == 404 or code == "model_not_found":
        return _model_error(status=status, detail=detail, code=code)
    if status == 400:
        return _err(N_("OpenAI did not accept the conversation settings."), HINT_MODEL, "invalid", status=status,
                    detail=detail, code=code)
    if status >= 500:
        return _server_error(status=status, detail=detail, code=code)
    return _err(fmt("OpenAI refused the connection ({status}).", status=status), HINT_LATER, "server",  # tr: {status} is a number
                retryable=True, status=status, detail=detail, code=code)


def error_for_event(error: Any) -> ProviderError:
    """A server ``error`` event (or a failed response's ``status_details.error``) -> a ProviderError.

    ``kind`` says what to do: auth, quota and model end the conversation; expired renews the
    session; server is reported and the conversation goes on; invalid is a request Voxling got
    wrong, logged and otherwise ignored once the conversation runs.
    """
    error = error if isinstance(error, Mapping) else {}
    code = str(error.get("code") or "")
    etype = str(error.get("type") or "")
    message = str(error.get("message") or "")
    low = f"{code} {etype} {message}".lower()
    detail = _clip(scrub(message))
    if code == "invalid_api_key" or etype == "authentication_error" or "incorrect api key" in low:
        return _auth_error(detail=detail, code=code)
    if code == "insufficient_quota" or "insufficient_quota" in low:
        return _credit_error(detail=detail, code=code)
    if code == "rate_limit_exceeded" or etype == "rate_limit_error" or "rate limit" in low:
        return _rate_error(detail=detail, code=code)
    if code == "session_expired" or "maximum duration" in low or "session expired" in low:
        return _err(N_("OpenAI ended the conversation because it reached its time limit."), HINT_RESTART, "expired",
                    retryable=True, detail=detail, code=code)
    if code in ("model_not_found", "model_not_available") or "does not have access to model" in low:
        return _model_error(detail=detail, code=code)
    if etype == "server_error" or code == "server_error":
        return _server_error(detail=detail, code=code)
    return _err(N_("OpenAI did not accept the conversation settings."), HINT_MODEL, "invalid", detail=detail,
                code=code)


def error_for_close(code: int | None, reason: str = "") -> ProviderError | None:
    """What a close code means. ``None``: a normal end, nothing went wrong."""
    low = (reason or "").lower()
    detail = _clip(scrub(reason))
    if code == 1000 and not low:
        return None
    if any(w in low for w in ("api key", "api_key", "unauthorized", "authentication", "invalid_api_key")):
        return _auth_error(detail=detail)
    if "insufficient_quota" in low:
        return _credit_error(detail=detail)
    if any(w in low for w in ("quota", "rate limit", "rate_limit", "429")):
        return _rate_error(detail=detail)
    if any(w in low for w in ("expired", "maximum duration", "session_expired")):
        return _err(N_("OpenAI ended the conversation because it reached its time limit."), HINT_RESTART, "expired",
                    retryable=True, detail=detail)
    if code == 1000:
        return None
    if code == 1008:
        return _err(N_("OpenAI ended the conversation."), HINT_RESTART, "policy", detail=detail)
    if code in (1001, 1011, 1012, 1013, 1014):
        return _server_error(detail=detail)
    if code is None or code == 1006:
        return _err(N_("The connection to OpenAI dropped."), HINT_NETWORK, "network", retryable=True, detail=detail)
    return _err(N_("OpenAI closed the conversation unexpectedly."), HINT_RESTART, "policy", detail=detail)


def _lost() -> ProviderError:
    return _err(N_("The connection to OpenAI was lost."),
                N_("Check your internet connection, then start the conversation again."), "network", retryable=True)


def _close_info(exc: BaseException) -> tuple[int | None, str]:
    rcvd = getattr(exc, "rcvd", None)
    if rcvd is not None:
        return getattr(rcvd, "code", None), str(getattr(rcvd, "reason", "") or "")
    return 1006, ""


# --------------------------------------------------------------------------- the backend


class _Out:
    """One queued client message."""

    __slots__ = ("kind", "text", "size", "sent", "call_id", "name", "result")

    def __init__(self, kind: str, text: str, size: int = 0, *, sent: asyncio.Future[bool] | None = None,
                 call_id: str = "", name: str = "", result: str = "") -> None:
        self.kind = kind  # audio | frame | delete | truncate | text | note | context | tool | respond
        self.text = text
        self.size = size
        self.sent = sent
        self.call_id = call_id
        self.name = name
        self.result = result


class _Heard:
    """One committed stretch of the user's speech, waiting for its transcription."""

    __slots__ = ("at", "text", "done")

    def __init__(self, at: float) -> None:
        self.at = at
        self.text = ""
        self.done = False


_KEEP_ON_RECONNECT = ("text", "context", "tool")
_MODEL_OUTPUT = ("audio", "transcript_out", "tool_call", "turn_complete")


class OpenAIRealtimeBackend:
    """A ``LiveBackend`` over OpenAI's Realtime API. One conversation per instance."""

    max_fps = MAX_FPS
    CONNECT_TIMEOUT = 10.0  # seconds for the socket plus session.updated
    BACKOFF: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0)  # between reconnect attempts
    MAX_FAILURES = 5  # reconnect attempts in a row before giving up
    RECONNECT_BUDGET = 30.0  # seconds of trying before giving up
    # Microphone audio waiting for the socket, 2 s at most. It was 50 ms: whenever this program was held up for longer
    # (a busy PC), the words said meanwhile were dropped. 22 Dec 2026, held up 0.25 s now and then: a third of the
    # speech never went out, "Teams" was heard as "TeamViewer", and 4 of 7 requests came out right.
    AUDIO_BACKLOG_BYTES = WIRE_RATE * 2 * 2
    FRAME_INTERVAL_S = FRAME_INTERVAL_S
    FRAME_ASK_GAP_S = FRAME_ASK_GAP_S
    IMAGES_KEEP = IMAGES_KEEP
    IMAGES_MAX = IMAGES_MAX
    TRANSCRIPT_WAIT_S = TRANSCRIPT_WAIT_S

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        api_key: str,
        base_url: str = "",
        voice: str = "",
        language: str = "",
        turn_detection: str = "semantic_vad",
        eagerness: str = "auto",
        vad_threshold: float = 0.6,
        silence_ms: int = 650,
        noise_reduction: str = "far_field",
        reasoning_effort: str = "",
        transcribe_models: Sequence[str] = TRANSCRIBE_MODELS,
        connect: ConnectFn | None = None,
    ) -> None:
        self.model = clean_model(model) or DEFAULT_MODEL
        self.name = f"openai-realtime:{self.model}"
        self._key = (api_key or "").strip()
        remember_secret(self._key)
        self._url = live_url(base_url)
        self.voice = (voice or "").strip() if (voice or "").strip() in VOICE_NAMES else DEFAULT_VOICE
        self.language = transcription_language(language)
        self.turn_detection = turn_detection if turn_detection in ("server_vad", "semantic_vad") else "semantic_vad"
        self.eagerness = eagerness if eagerness in ("low", "medium", "high", "auto") else "auto"
        self.vad_threshold = min(1.0, max(0.0, float(vad_threshold)))
        self.silence_ms = max(0, int(silence_ms))
        self.noise_reduction = noise_reduction if noise_reduction in ("near_field", "far_field") else ""
        effort = (reasoning_effort or "").strip().lower()
        self.reasoning_effort = effort if effort in ("minimal", "low", "medium", "high", "xhigh") else ""
        self.prices = prices_for(self.model)
        self.usage = LiveUsage(prices=self.prices)  # everything billed in this conversation so far
        self.rate_limits: dict[str, dict[str, Any]] = {}
        self._transcribe = [m for m in transcribe_models if m] or list(TRANSCRIBE_MODELS)
        self._connect_fn: ConnectFn | None = connect
        self._clock: Callable[[], float] = time.monotonic
        self._seq = itertools.count(1)

        self._system = ""
        self._tools: list[ToolSpec] = []
        self._state = "new"  # new | connecting | open | reconnecting | closed
        self._ws: Any = None
        self._events: asyncio.Queue[LiveEvent] = asyncio.Queue()
        self._closed_emitted = False
        self._events_done = False
        self._closing = False
        self._supervisor: asyncio.Task[None] | None = None
        self._writer: asyncio.Task[None] | None = None
        self._out: collections.deque[_Out] = collections.deque()
        self._audio_pending = 0
        self._wake: asyncio.Event | None = None
        self._last_sent = self._clock()
        self._last_rx = 0.0
        self._resampler = Resampler(INPUT_RATE, WIRE_RATE)
        # The answer comes at WIRE_RATE, which is what the speaker plays today (OUTPUT_RATE).
        self._speaker_resampler = Resampler(WIRE_RATE, OUTPUT_RATE) if OUTPUT_RATE != WIRE_RATE else None

        # the session on the service
        self._expires_at: float | None = None  # on self._clock
        self._expired = False
        self._fatal: ProviderError | None = None
        self._calls_here: set[str] = set()  # call ids of this session (a result for another goes out as a note)

        # turns
        self._voice_active = False
        self._response_active = False
        self._response_id = ""
        self._response_calls = 0
        self._response_requested_at: float | None = None
        self._want_response = False
        self._open_calls: dict[str, str] = {}  # call id -> tool name, until its result is sent
        self._muted_response = ""  # a response the user talked over: its late pieces are dropped
        self._cut_next = False  # the answer that was asked for is not wanted any more (``cut_reply``)
        self._heard: dict[str, _Heard] = {}  # user speech items waiting for their words
        self._held: list[LiveEvent] | None = None
        self._hold_timer: asyncio.TimerHandle | None = None

        # playback, for cutting an interrupted answer where the user stopped hearing it
        self._play_item = ""
        self._play_started = 0.0
        self._play_ms = 0.0

        # screen pictures
        self._pending_frame: bytes | None = None
        self._last_image: float | None = None
        self._images: collections.deque[str] = collections.deque()

        # transcripts
        self._in_open = False
        self._out_open = False
        self._in_text = ""
        self._out_text = ""
        self._history: collections.deque[tuple[str, str]] = collections.deque(maxlen=HISTORY_LINES)
        # Set by the session: what else a new session must know (the open request, its steps, the language).
        self.restore_note: Callable[[], str] | None = None
        self.reconnects = 0  # connections restored in this conversation (each one a fresh session)

    def __repr__(self) -> str:
        return f"OpenAIRealtimeBackend(model={self.model!r}, state={self._state!r})"

    # -- public surface

    @property
    def idle_s(self) -> float:
        """Seconds since the last client message went out."""
        return max(0.0, self._clock() - self._last_sent)

    @property
    def state(self) -> str:
        return self._state

    @property
    def transcribe_model(self) -> str:
        return self._transcribe[0]

    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        """Open the conversation; ``ready`` is the first event. Raises ``ProviderError``."""
        if self._state != "new":
            raise make_error("This live conversation was already started.", hint=HINT_RESTART)
        self._system = system or ""
        self._tools = list(tools or ())
        self._wake = asyncio.Event()
        self._state = "connecting"
        try:
            ws = await self._open()
        except BaseException:
            self._state = "closed"
            raise
        if self._closing:  # close() was called while we were connecting
            await self._drop(ws)
            return
        self._ws = ws
        self._state = "open"
        self._emit(LiveEvent("ready"))
        self._writer = asyncio.create_task(self._write_loop(), name="openai-live-writer")
        self._supervisor = asyncio.create_task(self._run(), name="openai-live-reader")
        self._maybe_respond()  # text typed while connecting
        self._kick()

    async def send_audio(self, pcm: bytes) -> None:
        if not pcm or self._state != "open":
            return  # dropped while (re)connecting or after close
        wire = self._resampler.process(pcm)
        if not wire:
            return
        data = base64.b64encode(wire).decode("ascii")
        self._out.append(_Out("audio", _dumps({"type": "input_audio_buffer.append", "audio": data}), len(wire)))
        self._audio_pending += len(wire)
        while self._audio_pending > self.AUDIO_BACKLOG_BYTES:
            oldest = next((m for m in self._out if m.kind == "audio"), None)
            if oldest is None or oldest is self._out[-1]:
                break  # always keep the newest chunk
            self._out.remove(oldest)
            self._audio_pending -= oldest.size
        self._kick()

    @property
    def stalled(self) -> bool:
        """The connection is open and takes nothing: as much of the microphone waits as is ever kept (2 s)."""
        return self._state == "open" and self._audio_pending >= self.AUDIO_BACKLOG_BYTES * 0.9

    async def send_audio_end(self) -> None:
        """Nothing to send: the microphone goes on sending silence when muted or while the echo guard
        holds it, and the service's voice activity detection ends the turn on that silence. (An
        explicit ``input_audio_buffer.commit`` would cut a turn short and fails on an empty buffer.)"""
        return

    async def end_turn(self) -> None:
        """End the user's turn now: the session heard a whole request, but room noise keeps the service's
        voice activity detection hearing speech, so it never commits the input and no answer starts.
        Commit the input ourselves (the service then transcribes it, and Voxling asks for the response as for
        any committed speech). Only while the service still hears speech and no response runs or is asked
        for: once it has ended the turn itself there is nothing to commit."""
        if self._state != "open" or self._closing or not self._voice_active:
            return
        if self._response_active or self._response_requested_at is not None or self._open_calls:
            return
        self._voice_active = False
        self._out.append(_Out("commit", self._event("input_audio_buffer.commit")))
        self._emit(LiveEvent("activity", active=False))
        self._kick()

    async def send_frame(self, jpeg: bytes) -> None:
        """Offer a screen picture; it goes out by the policy at the top of this module."""
        if not jpeg or self._state != "open":
            return
        self._pending_frame = bytes(jpeg)  # the newest changed picture replaces one still waiting
        self._flush_frame(self.FRAME_INTERVAL_S)

    async def send_text(self, text: str) -> None:
        if not text or self._state == "closed" or self._closing:
            return
        self._out.append(_Out("text", self._message(text)))
        self._want_response = True
        self._maybe_respond()
        self._kick()

    async def send_context(self, text: str) -> None:
        """Add text to the conversation without starting a turn (a user message, no response.create).

        It waits while a response runs or a tool call is unanswered, so it never lands between a
        function call and its result. Only the newest waiting context goes out.
        """
        self._queue_context(text)

    async def write_context(self, text: str) -> bool:
        """Wait for a screen summary to be sent before the session binds its element refs."""
        sent = asyncio.get_running_loop().create_future()
        if not self._queue_context(text, sent):
            return False
        return await sent

    def _queue_context(self, text: str, sent: asyncio.Future[bool] | None = None) -> bool:
        if not text or self._state == "closed" or self._closing:
            return False
        self._discard_context()  # a newer summary replaces one still waiting
        self._out.append(_Out("context", self._message(text), sent=sent))
        self._kick()
        return True

    async def send_tool_result(self, call_id: str, name: str, result: dict[str, Any], *, quiet: bool = False) -> None:
        """Answer a tool call (``function_call_output``), then let the model go on (``response.create``)
        once every call of its response is answered. ``quiet``: add the result without a response."""
        if self._state == "closed" or self._closing:
            return
        output = _dumps(dict(result) if isinstance(result, Mapping) else {"result": result})
        self._open_calls.pop(call_id, None)
        if call_id and call_id in self._calls_here:
            item = {"type": "function_call_output", "call_id": call_id, "output": output}
            self._out.append(_Out("tool", self._event("conversation.item.create", item=item),
                                  call_id=call_id, name=name, result=output))
        else:
            self._out.append(_Out("text", self._message(self._old_result_note(name, output))))
        if not quiet:
            self._want_response = True
        self._maybe_respond()
        self._kick()

    def events(self) -> AsyncIterator[LiveEvent]:
        return self._iter_events()

    async def _iter_events(self) -> AsyncIterator[LiveEvent]:
        while not self._events_done:
            ev = await self._events.get()
            if ev.kind == "closed":
                self._events_done = True
            yield ev

    async def close(self) -> None:
        """End the conversation. Safe to call more than once; ``events()`` ends with ``closed``."""
        if self._closing:
            self._emit(LiveEvent("closed"))
            return
        self._closing = True
        self._state = "closed"
        self._cancel_hold()
        current = asyncio.current_task()
        for task in (self._supervisor, self._writer):
            if task is not None and task is not current and not task.done():
                task.cancel()
        for task in (self._supervisor, self._writer):
            if task is not None and task is not current:
                try:
                    await task
                except BaseException:
                    pass
        ws, self._ws = self._ws, None
        await self._drop(ws)
        self._discard_context()
        self._out.clear()
        self._audio_pending = 0
        self._emit(LiveEvent("closed"))

    # -- client messages

    def _event(self, kind: str, **fields: Any) -> str:
        tag = kind.split(".")[-1] if kind != "response.create" else "respond"
        return _dumps({"type": kind, "event_id": f"vk_{tag}_{next(self._seq)}", **fields})

    def _message(self, text: str) -> str:
        item = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}
        return self._event("conversation.item.create", item=item)

    @staticmethod
    def _old_result_note(name: str, output: str) -> str:
        return (f"[Voxling] The result of the {name} tool, which was called before the connection was renewed: "
                f"{output}")

    def session_config(self) -> dict[str, Any]:
        """The ``session`` object of ``session.update``."""
        detection: dict[str, Any]
        if self.turn_detection == "server_vad":
            detection = {"type": "server_vad", "threshold": self.vad_threshold, "prefix_padding_ms": 300,
                         "silence_duration_ms": self.silence_ms}
        else:
            detection = {"type": "semantic_vad", "eagerness": self.eagerness}
        # Voxling starts each response itself (after adding the newest screen picture); the service
        # still cuts the running answer short when the user starts talking.
        detection.update({"create_response": False, "interrupt_response": True})
        transcription: dict[str, Any] = {"model": self.transcribe_model}
        if self.language:
            transcription["language"] = self.language
        audio_in: dict[str, Any] = {
            "format": {"type": "audio/pcm", "rate": WIRE_RATE},
            "transcription": transcription,
            "turn_detection": detection,
        }
        if self.noise_reduction:
            audio_in["noise_reduction"] = {"type": self.noise_reduction}
        session: dict[str, Any] = {
            "type": "realtime",
            "instructions": self._system,
            "output_modalities": ["audio"],
            "audio": {
                "input": audio_in,
                "output": {"format": {"type": "audio/pcm", "rate": WIRE_RATE}, "voice": self.voice},
            },
            "tools": [
                {"type": "function", "name": t.name, "description": t.description,
                 "parameters": tool_schema(t.parameters)}
                for t in self._tools
            ],
            "tool_choice": "auto",
            "truncation": {"type": "retention_ratio", "retention_ratio": CONTEXT_RETENTION,
                           "token_limits": {"post_instructions": CONTEXT_LIMIT_TOKENS}},
        }
        if self.reasoning_effort:
            session["reasoning"] = {"effort": self.reasoning_effort}
        return session

    def _url_with_model(self) -> str:
        return f"{self._url}?model={model_path(LABEL, self.model)}"

    # -- connecting

    async def _open(self, *, timeout: float | None = None) -> Any:
        """Connect, send session.update and wait for session.updated. Raises ``ProviderError``."""
        if not self._key:
            raise make_error(N_("No OpenAI key is saved."), status=401,
                             hint=N_("Open Settings > Your key and paste your OpenAI key."), kind="auth")
        connect = self._connect_fn or ws_connect
        if connect is None:
            raise make_error(N_("A part Voxling needs for conversations is missing."),
                             hint=N_("Reinstall Voxling, then try again."), kind="missing")
        url = self._url_with_model()  # raises for a model id that is not safe in an address
        limit = self.CONNECT_TIMEOUT if timeout is None else max(0.1, min(timeout, self.CONNECT_TIMEOUT))
        deadline = self._clock() + limit
        ws = None
        try:
            ws = await asyncio.wait_for(connect(
                url,
                additional_headers={"Authorization": f"Bearer {self._key}"},
                user_agent_header=USER_AGENT,
                open_timeout=limit,
                max_size=16 * 1024 * 1024,
                logger=_WIRE_LOG,
            ), limit)
            created = False
            update_id = ""
            while True:
                left = deadline - self._clock()
                if left <= 0:
                    raise TimeoutError
                msg = self._parse(await asyncio.wait_for(ws.recv(), left))
                if msg is None:
                    continue
                kind = str(msg.get("type") or "")
                if kind == "session.created" and not created:
                    created = True
                    self._on_session(msg.get("session"))
                    update_id = f"vk_setup_{next(self._seq)}"
                    await asyncio.wait_for(ws.send(_dumps({"type": "session.update", "event_id": update_id,
                                                           "session": self.session_config()})),
                                           max(0.1, deadline - self._clock()))  # a stalled send times out too
                elif kind == "session.updated" and created:
                    self._last_sent = self._clock()
                    log.info("openai realtime connected (%s, voice %s)", self.model, self.voice)
                    return ws
                elif kind == "error":
                    error = msg.get("error") if isinstance(msg.get("error"), Mapping) else {}
                    param = str(error.get("param") or "")
                    if "transcription" in param and len(self._transcribe) > 1:
                        dropped = self._transcribe.pop(0)
                        log.info("openai realtime: transcription model %s refused; trying %s",
                                 dropped, self.transcribe_model)
                        update_id = f"vk_setup_{next(self._seq)}"
                        await asyncio.wait_for(ws.send(_dumps({"type": "session.update", "event_id": update_id,
                                                               "session": self.session_config()})),
                                               max(0.1, deadline - self._clock()))
                        continue
                    err = error_for_event(error)
                    log.warning("openai realtime setup refused (%s, %s)", getattr(err, "kind", ""),
                                _clip(scrub(error.get("code") or error.get("type") or ""), 60))
                    raise err
        except ProviderError:
            await self._drop(ws)
            raise
        except BaseException as exc:
            await self._drop(ws)
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise self._connect_error(exc) from None

    def _connect_error(self, exc: BaseException) -> ProviderError:
        status_exc = getattr(ws_exc, "InvalidStatus", None) if ws_exc else None
        closed_exc = getattr(ws_exc, "ConnectionClosed", None) if ws_exc else None
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        if (status_exc and isinstance(exc, status_exc)) or isinstance(status, int):
            log.warning("openai realtime handshake refused (HTTP %s)", status)
            return error_for_status(int(status or 0), getattr(response, "body", b"") or b"", self.model)
        if closed_exc and isinstance(exc, closed_exc):
            code, reason = _close_info(exc)
            log.warning("openai realtime closed during setup (code %s: %s)", code, _clip(scrub(reason)))
            return error_for_close(code, reason) or _err(
                N_("OpenAI closed the conversation before it started."), HINT_LATER, "server", retryable=True)
        if isinstance(exc, TimeoutError):
            log.warning("openai realtime setup timed out")
            return _err(N_("OpenAI did not answer in time."), HINT_TIMEOUT, "timeout", retryable=True)
        log.warning("openai realtime could not connect (%s)", type(exc).__name__)
        return _err(N_("Voxling could not reach OpenAI."), HINT_NETWORK, "network", retryable=True)

    def _on_session(self, session: Any) -> None:
        if not isinstance(session, Mapping):
            return
        # expires_at is wall-clock time on OpenAI's side; a PC whose clock is off would make it
        # look expired already, so only a plausible value (a few minutes to an hour away) is used.
        expires = session.get("expires_at")
        left = float(expires) - time.time() if isinstance(expires, (int, float)) and expires > 0 else -1.0
        self._expires_at = self._clock() + (left if 300.0 <= left <= SESSION_MAX_S else SESSION_MAX_S)

    # -- writing

    def _kick(self) -> None:
        if self._wake is not None:
            self._wake.set()

    def _discard_context(self) -> None:
        for item in [queued for queued in self._out if queued.kind == "context"]:
            self._out.remove(item)
            if item.sent is not None and not item.sent.done():
                item.sent.set_result(False)

    def _turn_running(self) -> bool:
        """A response runs, is asked for, or waits for a tool result: quiet context must wait."""
        if self._open_calls:
            return True
        busy = bool(self._response_active or self._response_requested_at is not None or self._voice_active)
        if busy and self._last_rx and self._clock() - self._last_rx > CONTEXT_STALE_S:
            return False  # a turn whose end never came must not hold notes back for ever
        return busy

    async def _write_loop(self) -> None:
        assert self._wake is not None
        while not self._closing:
            await self._wake.wait()
            self._wake.clear()
            while self._out and self._state == "open" and not self._closing:
                ws = self._ws
                if self._out[0].kind == "context" and self._turn_running():
                    item = next((queued for queued in self._out if queued.kind != "context"), None)
                    if item is None:
                        break  # resume at the end of the turn or when another message is queued
                    self._out.remove(item)
                else:
                    item = self._out.popleft()
                if item.sent is not None and item.sent.cancelled():
                    continue  # its screen watch timed out while the writer held it
                if item.kind == "audio":
                    self._audio_pending -= item.size
                try:
                    await ws.send(item.text)
                except asyncio.CancelledError:
                    if item.sent is not None and not item.sent.done():
                        item.sent.set_result(False)
                    raise
                except Exception as exc:
                    if item.kind in _KEEP_ON_RECONNECT or item.kind == "respond":
                        self._out.appendleft(item)  # goes out after the reconnect
                    log.info("openai realtime send failed (%s)", type(exc).__name__)
                    break  # the reader sees the close and reconnects
                self._last_sent = self._clock()
                if item.sent is not None and not item.sent.done():
                    item.sent.set_result(True)

    # -- turns, pictures and responses

    def _maybe_respond(self) -> None:
        """Start a response when one is wanted and nothing stands in its way."""
        if self._state != "open" or self._closing or not self._want_response:
            return
        if self._response_requested_at is not None:
            if self._clock() - self._response_requested_at < RESPONSE_STALE_S:
                return
            log.info("openai realtime: a response was asked for and never started; asking again")
            self._response_requested_at = None
        if self._response_active or self._open_calls:
            return
        self._want_response = False
        self._response_requested_at = self._clock()
        self._flush_frame(self.FRAME_ASK_GAP_S)  # the model answers with the screen as it is now
        self._out.append(_Out("respond", self._event("response.create")))
        self._kick()

    def _flush_frame(self, gap: float) -> None:
        """Send the waiting picture if the last one went out at least ``gap`` seconds ago."""
        jpeg = self._pending_frame
        if jpeg is None or self._state != "open":
            return
        now = self._clock()
        if self._last_image is not None and now - self._last_image < gap:
            return
        self._pending_frame = None
        self._last_image = now
        for old in [m for m in self._out if m.kind == "frame"]:
            self._out.remove(old)  # never two pictures waiting
            if old.call_id in self._images:
                self._images.remove(old.call_id)
        item_id = "vkimg_" + uuid.uuid4().hex[:24]
        url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
        item = {"id": item_id, "type": "message", "role": "user",
                "content": [{"type": "input_image", "image_url": url}]}
        self._out.append(_Out("frame", self._event("conversation.item.create", item=item), call_id=item_id))
        self._images.append(item_id)
        if len(self._images) >= self.IMAGES_MAX:
            while len(self._images) > self.IMAGES_KEEP:
                old_id = self._images.popleft()
                self._out.append(_Out("delete", self._event("conversation.item.delete", item_id=old_id)))
        self._kick()

    # -- reading

    async def _run(self) -> None:
        try:
            while not self._closing:
                why, code, reason = await self._pump(self._ws)
                if self._closing:
                    return
                if why == "fatal" and self._fatal is not None:
                    err, self._fatal = self._fatal, None
                    log.warning("openai realtime ended (%s)", getattr(err, "kind", ""))
                    await self._finish(err)
                    return
                if why == "renew" or self._expired:
                    log.info("openai realtime: renewing the session")
                    if not await self._reconnect():
                        return
                    continue
                err = error_for_close(code, reason)
                if err is None:  # a normal close from the service
                    log.info("openai realtime closed by the service")
                    await self._finish(None)
                    return
                if getattr(err, "kind", "") in _RECONNECTABLE:
                    log.warning("openai realtime dropped (code %s); reconnecting", code)
                    if not await self._reconnect():
                        return
                    continue
                log.warning("openai realtime closed (code %s, %s)", code, getattr(err, "kind", ""))
                await self._finish(err)
                return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # a bug must not leave events() hanging
            log.exception("openai realtime reader failed (%s)", type(exc).__name__)
            await self._finish(_err(N_("The live conversation stopped unexpectedly."), HINT_RESTART, "bug"))

    def _between_turns(self) -> bool:
        return not (self._voice_active or self._response_active or self._response_requested_at is not None
                    or self._open_calls or self._want_response or self._held is not None)

    async def _pump(self, ws: Any) -> tuple[str, int | None, str]:
        """Read until the socket closes, a fatal error arrives or the session is due for renewal."""
        closed_exc = getattr(ws_exc, "ConnectionClosed", ()) if ws_exc else ()
        while True:
            wait: float | None = None
            if self._expires_at is not None:
                wait = self._expires_at - ROLLOVER_S - self._clock()
                if wait <= 0:
                    if self._between_turns() or self._expires_at - self._clock() <= 5.0:
                        return "renew", None, ""
                    wait = 1.0  # mid-turn: look again in a moment
            try:
                raw = await (asyncio.wait_for(ws.recv(), wait) if wait is not None else ws.recv())
            except TimeoutError:
                continue
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if closed_exc and isinstance(exc, closed_exc):
                    code, reason = _close_info(exc)
                    return "closed", code, reason
                if isinstance(exc, (OSError, EOFError)):
                    return "closed", 1006, ""
                raise
            msg = self._parse(raw)
            if msg is None:
                continue
            verdict = self._handle_message(msg)
            if verdict:
                return verdict, None, ""

    @staticmethod
    def _parse(raw: Any) -> dict[str, Any] | None:
        if isinstance(raw, (bytes, bytearray, memoryview)):
            raw = bytes(raw).decode("utf-8", "replace")
        try:
            msg = json.loads(raw)
        except (TypeError, ValueError):
            log.debug("openai realtime: ignored a message that is not JSON")
            return None
        return msg if isinstance(msg, dict) else None

    def _handle_message(self, msg: Mapping[str, Any]) -> str:
        """Translate one server event. Returns "fatal" or "renew" to leave the pump, else ""."""
        self._last_rx = self._clock()
        kind = str(msg.get("type") or "")
        if kind == "session.created":
            self._on_session(msg.get("session"))
        elif kind == "input_audio_buffer.speech_started":
            self._voice_active = True
            self._barge_in()
            self._emit(LiveEvent("activity", active=True))
        elif kind == "input_audio_buffer.speech_stopped":
            self._voice_active = False
            self._emit(LiveEvent("activity", active=False))
            self._kick()  # a quiet screen note may go out now
        elif kind == "input_audio_buffer.committed":
            item_id = str(msg.get("item_id") or "")
            now = self._clock()
            for old in [k for k, h in self._heard.items() if now - h.at > 60.0]:
                del self._heard[old]  # its words never came
            if item_id:
                heard = self._heard.setdefault(item_id, _Heard(now))  # words may have streamed in already
                heard.at = now
            self._want_response = True
            self._maybe_respond()
        elif kind == "conversation.item.input_audio_transcription.delta":
            self._on_heard(str(msg.get("item_id") or ""), str(msg.get("delta") or ""), done=False)
        elif kind == "conversation.item.input_audio_transcription.completed":
            self._on_heard(str(msg.get("item_id") or ""), str(msg.get("transcript") or ""), done=True)
            cost = transcription_usage(msg.get("usage"), self.transcribe_model, self.prices)
            if cost is not None:
                self._report_usage(cost)
        elif kind == "conversation.item.input_audio_transcription.failed":
            log.info("openai realtime: the user's speech could not be transcribed")
            self._on_heard(str(msg.get("item_id") or ""), "", done=True)
        elif kind == "response.created":
            response = msg.get("response") if isinstance(msg.get("response"), Mapping) else {}
            self._response_requested_at = None
            self._response_active = True
            self._response_id = str(response.get("id") or "")
            self._response_calls = 0
            if self._cut_next and self._response_id:
                self._cancel_response()
                self._kick()
            self._cut_next = False
        elif kind == "response.output_audio.delta":
            if not self._is_muted(msg):
                try:
                    pcm = base64.b64decode(str(msg.get("delta") or ""))
                except (binascii.Error, ValueError):
                    log.debug("openai realtime: ignored undecodable audio")
                    pcm = b""
                if pcm and self._speaker_resampler is not None:
                    pcm = self._speaker_resampler.process(pcm)
                if pcm:
                    self._gate(LiveEvent("audio", audio=pcm, call_id=str(msg.get("item_id") or "")))
        elif kind in ("response.output_audio_transcript.delta", "response.output_text.delta"):
            delta = str(msg.get("delta") or "")
            if delta and not self._is_muted(msg):
                self._gate(LiveEvent("transcript_out", text=delta))
        elif kind == "response.function_call_arguments.done":
            self._on_call(str(msg.get("call_id") or ""), str(msg.get("name") or ""), msg.get("arguments"))
        elif kind == "response.output_item.done":
            item = msg.get("item") if isinstance(msg.get("item"), Mapping) else {}
            if item.get("type") == "function_call":
                self._on_call(str(item.get("call_id") or ""), str(item.get("name") or ""), item.get("arguments"),
                              cut=str(item.get("status") or "") == "incomplete")
        elif kind == "response.done":
            return self._on_response_done(msg.get("response"))
        elif kind == "rate_limits.updated":
            for row in msg.get("rate_limits") or []:
                if isinstance(row, Mapping) and row.get("name"):
                    self.rate_limits[str(row["name"])] = dict(row)
        elif kind == "error":
            return self._on_error(msg.get("error"))
        return ""

    # transcripts of the user's speech

    def _on_heard(self, item_id: str, text: str, *, done: bool) -> None:
        heard = self._heard.get(item_id)
        if heard is None:
            heard = self._heard[item_id] = _Heard(self._clock())
        if heard.done:
            return
        if done:
            heard.done = True
            already = heard.text
            if text and not already:
                piece = text
            elif text.startswith(already):
                piece = text[len(already):]
            else:
                piece = ""  # the streamed words already said it
        else:
            piece = text
        if piece:
            heard.text += piece
            self._in_open = True
            self._in_text += piece
            self._emit(LiveEvent("transcript_in", text=piece))
        if done:
            self._end_in()
            self._heard.pop(item_id, None)
            if self._held is not None and not self._waiting_for_words():
                self._release()

    def _waiting_for_words(self) -> bool:
        now = self._clock()
        return any(not h.done and now - h.at < self.TRANSCRIPT_WAIT_S for h in self._heard.values())

    # the model's output, held back while the user's words are on their way

    def _gate(self, ev: LiveEvent) -> None:
        if self._held is not None:
            self._held.append(ev)
            return
        if ev.kind in _MODEL_OUTPUT and self._waiting_for_words():
            self._held = [ev]
            now = self._clock()
            due = min(h.at for h in self._heard.values()
                      if not h.done and now - h.at < self.TRANSCRIPT_WAIT_S) + self.TRANSCRIPT_WAIT_S
            try:
                loop = asyncio.get_running_loop()
                self._hold_timer = loop.call_later(max(0.0, due - now), self._release)
            except RuntimeError:  # no loop (a unit test calling the handler directly)
                self._release()
            return
        self._emit_output(ev)

    def _release(self) -> None:
        self._cancel_hold()
        held, self._held = self._held, None
        for ev in held or ():
            self._emit_output(ev)

    def _cancel_hold(self) -> None:
        if self._hold_timer is not None:
            self._hold_timer.cancel()
            self._hold_timer = None

    def _emit_output(self, ev: LiveEvent) -> None:
        if ev.kind == "audio":
            self._end_in()
            item_id = ev.call_id
            ev.call_id = ""
            if item_id != self._play_item:  # a new answer starts playing now
                self._play_item, self._play_started, self._play_ms = item_id, self._clock(), 0.0
            self._play_ms += len(ev.audio) / 2 / OUTPUT_RATE * 1000.0
        elif ev.kind == "transcript_out":
            self._end_in()
            self._out_open = True
            self._out_text += ev.text
        elif ev.kind == "tool_call":
            self._end_in()
        elif ev.kind == "turn_complete":
            self._end_in()
            self._end_out()
        self._emit(ev)

    def _is_muted(self, msg: Mapping[str, Any]) -> bool:
        return bool(self._muted_response) and str(msg.get("response_id") or "") == self._muted_response

    def _barge_in(self) -> None:
        """The user started speaking: stop Voxling's voice if it is still playing."""
        now = self._clock()
        heard_ms = (now - self._play_started) * 1000.0
        playing = bool(self._play_item) and heard_ms < self._play_ms
        if self._held is not None:  # the answer the user is talking over never reaches the speaker
            held, self._held = self._held, None
            self._cancel_hold()
            unheard: list[str] = []
            for ev in held:
                if ev.kind == "tool_call":
                    self._emit_output(ev)
                elif ev.kind == "audio" and ev.call_id and ev.call_id not in unheard:
                    unheard.append(ev.call_id)
            for item_id in unheard:  # the model must not believe the user heard it
                self._out.append(_Out("truncate", self._event(
                    "conversation.item.truncate", item_id=item_id, content_index=0, audio_end_ms=0)))
            self._kick()
        if self._response_active:
            self._muted_response = self._response_id
        if playing:
            self._out.append(_Out("truncate", self._event(
                "conversation.item.truncate", item_id=self._play_item, content_index=0,
                audio_end_ms=max(0, int(min(heard_ms, self._play_ms))))))
            self._kick()
        if playing or (self._response_active and self._out_open):
            self._end_out()
            self._emit(LiveEvent("interrupted"))
        self._play_item, self._play_ms = "", 0.0

    def cut_reply(self) -> bool:
        """The session stopped this answer (it was in the wrong language, or a reply to a cough) and sends a note next:
        stop it being made, or the note waits for its end, and take its audio out of the conversation, since the user
        is to hear a new answer from the start. An answer that was asked for and has not begun is stopped when it does.
        True: one was stopped, and its end (``turn_complete``) is still to come."""
        cut = self._response_active and bool(self._response_id)
        if cut:
            self._cancel_response()
        elif self._response_requested_at is not None:
            cut = self._cut_next = True
        if self._play_item:
            self._out.append(_Out("truncate", self._event(
                "conversation.item.truncate", item_id=self._play_item, content_index=0, audio_end_ms=0)))
        self._play_item, self._play_ms = "", 0.0
        self._kick()
        return cut

    def _cancel_response(self) -> None:
        self._muted_response = self._response_id
        self._out.append(_Out("cancel", self._event("response.cancel", response_id=self._response_id)))

    # tool calls

    def _on_call(self, call_id: str, name: str, arguments: Any, *, cut: bool = False) -> None:
        """Run a whole call. A call the user cut off (``status: incomplete``) or whose arguments are not a
        JSON object never runs with made-up arguments: the model is told it was not run instead."""
        if not call_id or call_id in self._calls_here:
            return  # already reported (arguments.done and output_item.done both carry it)
        args: Any = None
        if isinstance(arguments, Mapping):
            args = dict(arguments)
        elif isinstance(arguments, str):
            try:
                args = json.loads(arguments) if arguments.strip() else {}
            except ValueError:
                args = None
        self._calls_here.add(call_id)
        if cut or not isinstance(args, dict):
            why = ("it was cut off before its arguments were complete" if cut
                   else "its arguments were not a complete JSON object")
            log.info("openai realtime: a %s call was not run (%s)", _clip(scrub(name), 40),
                     "cut off" if cut else "bad arguments")
            output = _dumps({"ok": False, "error": f"The {name} call was not run: {why}. Nothing was done. "
                                                   "Call it again with complete arguments if it is still wanted."})
            item = {"type": "function_call_output", "call_id": call_id, "output": output}
            self._out.append(_Out("tool", self._event("conversation.item.create", item=item),
                                  call_id=call_id, name=name, result=output))
            if not cut:
                self._want_response = True  # the model waits for a result: let it try again
            self._kick()
            return
        self._open_calls[call_id] = name
        self._response_calls += 1
        self._discard_context()  # a tool may report newer screen refs in its result
        self._gate(LiveEvent("tool_call", call_id=call_id, name=name, args=args))

    # the end of a response

    def _on_response_done(self, response: Any) -> str:
        response = response if isinstance(response, Mapping) else {}
        rid = str(response.get("id") or "")
        self._response_active = False
        self._response_requested_at = None
        usage = usage_from(response.get("usage"), self.prices)
        if usage.cost_usd() > 0 or any((usage.in_text, usage.in_audio, usage.out_text, usage.out_audio)):
            self._report_usage(usage)
        status = str(response.get("status") or "")
        verdict = ""
        if status == "failed":
            details = response.get("status_details") if isinstance(response.get("status_details"), Mapping) else {}
            err = error_for_event(details.get("error"))
            if getattr(err, "kind", "") == "invalid":  # one answer failed: say so, the conversation goes on
                log.info("openai realtime: a response failed (%s)", _clip(scrub(getattr(err, "code", "")), 60))
                err = _server_error(detail=getattr(err, "detail", ""))
            verdict = self._fail(err)
        if not self._response_calls or status in ("cancelled", "failed"):
            if self._held is not None and not self._waiting_for_words():
                self._release()
            self._gate(LiveEvent("turn_complete"))
        if rid and rid == self._muted_response:
            self._muted_response = ""
        self._response_calls = 0
        self._maybe_respond()
        self._kick()  # a quiet screen note can now be written
        return verdict

    def _report_usage(self, usage: LiveUsage) -> None:
        self.usage.add(usage)
        self._emit(LiveEvent("usage", usage=usage))

    # errors the service reports on an open connection

    def _on_error(self, error: Any) -> str:
        error = error if isinstance(error, Mapping) else {}
        event_id = str(error.get("event_id") or "")
        err = error_for_event(error)
        kind = getattr(err, "kind", "")
        if event_id.startswith("vk_respond_"):
            # Asked while one was still running: ask again when it ends.
            self._response_requested_at = None
            if kind == "invalid":
                self._want_response = True
        if kind == "invalid":
            log.info("openai realtime: a request was refused (%s, %s)", _clip(scrub(error.get("code") or ""), 60),
                     _clip(scrub(error.get("param") or ""), 60))
            return ""
        return self._fail(err)

    def _fail(self, err: ProviderError) -> str:
        kind = getattr(err, "kind", "")
        if kind == "expired":
            self._expired = True
            return "renew"
        if kind == "server":
            log.warning("openai realtime: the service reported a problem")
            self._emit(LiveEvent("error", text=str(err), hint=getattr(err, "hint", "") or "", retryable=True))
            return ""
        self._fatal = err
        return "fatal"

    # -- transcript lines

    def _end_in(self) -> None:
        if self._in_open:
            self._in_open = False
            line = " ".join(self._in_text.split())
            self._in_text = ""
            if line:
                self._history.append(("User", line))
            self._emit(LiveEvent("transcript_in", final=True))

    def _end_out(self) -> None:
        if self._out_open:
            self._out_open = False
            line = " ".join(self._out_text.split())
            self._out_text = ""
            if line:
                self._history.append(("Voxling", line))
            self._emit(LiveEvent("transcript_out", final=True))

    def summary_note(self) -> str:
        """What was said so far, for a renewed session ("" when nothing was)."""
        lines: list[str] = []
        size = 0
        for who, text in reversed(self._history):
            line = f"{who}: {_clip(text, 300)}"
            if size + len(line) > HISTORY_CHARS:
                break
            lines.append(line)
            size += len(line) + 1
        if not lines:
            return ""
        return ("[Voxling] The connection was renewed, so this is a new session with the same instructions. "
                "What was said before, most recent last:\n" + "\n".join(reversed(lines)) +
                "\nCarry on from here. Never repeat an action that was already done.")

    # -- reconnecting and ending

    def _reset_turns(self) -> None:
        """Forget the old session's turn state (a new session starts empty)."""
        self._cancel_hold()
        held, self._held = self._held, None
        for ev in held or ():
            if ev.kind == "tool_call":
                self._emit_output(ev)  # its result goes out as a note
        self._voice_active = False
        self._response_active = False
        self._response_requested_at = None
        self._response_calls = 0
        self._cut_next = False
        self._muted_response = ""
        self._heard.clear()
        self._calls_here.clear()
        self._expired = False
        self._expires_at = None
        self._play_item, self._play_ms = "", 0.0
        self._images.clear()
        self._last_image = None
        self._pending_frame = None
        self._resampler.reset()
        if self._speaker_resampler is not None:
            self._speaker_resampler.reset()
        if self._open_calls:
            self._want_response = True  # the results come later as notes; the model goes on after them

    def _restore_queue(self) -> None:
        """Audio, pictures and control messages die with the old session; text, notes and results wait.
        A result for a call of the old session becomes a note; a waiting response is asked for again."""
        keep: list[_Out] = []
        for item in self._out:
            if item.kind == "tool":
                keep.append(_Out("text", self._message(self._old_result_note(item.name, item.result))))
                self._want_response = True
            elif item.kind in ("text", "context"):
                keep.append(item)
                if item.kind == "text":
                    self._want_response = True
            elif item.kind == "respond":
                self._want_response = True
        self._out.clear()
        self._out.extend(keep)
        self._audio_pending = 0

    async def _reconnect(self) -> bool:
        """Open a fresh session in place of the old one. False: gave up (``error`` and ``closed`` sent)."""
        self._state = "reconnecting"
        self._end_in()
        self._end_out()
        self._emit(LiveEvent("reconnecting"))
        self._reset_turns()
        self._restore_queue()
        old, self._ws = self._ws, None
        await self._drop(old)
        started = self._clock()
        failures = 0
        while not self._closing:
            left = self.RECONNECT_BUDGET - (self._clock() - started)
            try:
                ws = await self._open(timeout=left)
            except ProviderError as err:
                if getattr(err, "kind", "") not in _RECONNECTABLE:
                    await self._finish(err)
                    return False
                failures += 1
                if failures >= self.MAX_FAILURES or self._clock() - started >= self.RECONNECT_BUDGET:
                    log.warning("openai realtime: gave up reconnecting after %d tries", failures)
                    await self._finish(_lost())
                    return False
                await asyncio.sleep(self.BACKOFF[min(failures - 1, len(self.BACKOFF) - 1)])
                continue
            if self._closing:
                await self._drop(ws)
                return False
            self._ws = ws
            note = self.summary_note()
            try:
                extra = (self.restore_note() if self.restore_note is not None else "") or ""
            except Exception:  # noqa: BLE001 - the note is a help, never a reason to fail the reconnect
                log.warning("openai realtime: the restore note failed", exc_info=True)
                extra = ""
            note = "\n".join(part for part in (note, extra) if part)
            self.reconnects += 1
            log.info("openai realtime: connection restored after %.1f s (fresh session; reconnect %d)",
                     self._clock() - started, self.reconnects)
            if note:
                # A "note": it asks for no answer, and a further reconnect drops it for a fresh one.
                self._out.appendleft(_Out("note", self._message(note)))
            self._state = "open"
            self._emit(LiveEvent("ready", fresh=True))
            self._maybe_respond()
            self._kick()  # flush typed text and tool results that waited
            return True
        return False

    async def _finish(self, err: ProviderError | None) -> None:
        """End for good from inside: ``error`` (if any), then ``closed``."""
        self._cancel_hold()
        if err is not None:
            self._emit(LiveEvent("error", text=str(err), hint=getattr(err, "hint", "") or "",
                                 retryable=bool(getattr(err, "retryable", False))))
        self._closing = True
        self._state = "closed"
        if self._writer is not None and not self._writer.done():
            self._writer.cancel()
        ws, self._ws = self._ws, None
        await self._drop(ws)
        self._discard_context()
        self._out.clear()
        self._emit(LiveEvent("closed"))

    @staticmethod
    async def _drop(ws: Any) -> None:
        if ws is None:
            return
        try:
            await asyncio.wait_for(ws.close(), 2.0)
        except BaseException:
            pass

    def _emit(self, ev: LiveEvent) -> None:
        if self._closed_emitted:
            return
        if ev.kind == "closed":
            self._closed_emitted = True
        self._events.put_nowait(ev)


# --------------------------------------------------------------------------- factory


def make_openai_live_backend(settings: Any, secrets: Any) -> OpenAIRealtimeBackend:
    """The OpenAI live backend for the user's settings. Raises ``ProviderError`` when no key is saved."""
    key = read_key(secrets, "openai")
    if not key:
        raise make_error(N_("No OpenAI key is saved."), status=401,
                         hint=N_("Open Settings > Your key and paste your OpenAI key."), kind="auth")
    overrides = getattr(settings, "base_urls", None) or {}
    models = getattr(settings, "live_models", None)
    model = (models.get("openai") or "") if isinstance(models, Mapping) else ""
    voices = getattr(settings, "live_voices", None)
    voice = (voices.get("openai") or "") if isinstance(voices, Mapping) else ""
    if voice not in VOICE_NAMES:
        voice = getattr(settings, "live_voice", "") or ""
    strong = getattr(settings, "live_noise_filter", "standard") == "strong"
    return OpenAIRealtimeBackend(
        (model or DEFAULT_MODEL).strip(),
        api_key=key,
        base_url=(overrides.get("openai") or "").strip(),
        voice=voice if voice in VOICE_NAMES else "",
        language=getattr(settings, "language", "") or "",
        # Standard: the service judges from the words when the user has finished. Strong: plain
        # voice activity detection that needs louder sound to count as speech, with a longer pause.
        turn_detection="server_vad" if strong else "semantic_vad",
        vad_threshold=0.75 if strong else 0.6,
        silence_ms=800 if strong else 650,
        noise_reduction="far_field",
    )
