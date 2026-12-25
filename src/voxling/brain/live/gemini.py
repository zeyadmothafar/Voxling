"""Gemini Live: one realtime WebSocket conversation (``BidiGenerateContent``).

A thin client over the ``websockets`` package: no SDK.

- The key travels in the ``x-goog-api-key`` handshake header, never in the
  URL, a log line, an exception or ``repr``. (Google's examples put it in a
  ``?key=`` query; the header is what Google's own SDK sends and it keeps the
  house rule of ``voxling.brain.providers.base``.) The ``websockets`` library's
  own debug log, which prints handshake headers, is switched off for these
  connections.
- The first message is ``setup``; nothing else is sent before the server's
  ``setupComplete``.
- One writer task sends everything, so the ``send_*`` methods never wait on
  the socket. Microphone audio keeps at most 2 s of backlog: when the socket
  is slower than that the oldest audio is dropped, never queued without bound.
- A connection lasts about ten minutes. On ``goAway`` (or an unexpected close)
  the backend reconnects with the newest resumable session handle and the
  conversation carries on. While it is away, frames are dropped; typed text,
  tool results and the newest 10 s of microphone audio wait, then go out
  after ``ready`` (the notes first).
- After an abrupt drop (1006) Google may still hold the old connection on the
  session: the resume is refused with 1008 "already connected to an existing
  client" (409 ALREADY_EXISTS), about 2.5 s after it was asked. A refused
  resume goes to a fresh session at once, and a resume that has not answered
  after ``RESUME_HEDGE_S`` gets a fresh session started beside it. The resumed
  session is used when it comes within ``RESUME_GRACE_S`` of the fresh one
  being ready, else the fresh one (``_resume_or_fresh``). With a Voxling key
  never two at once: the resume is let go first. A fresh session starts with a
  note of what was said (``summary_note``) and ``ready`` carries ``fresh=True``
  so the session can restore the request and its steps. Results of tool calls
  made in the old session go out as notes, since the new session has no such call.

Transcript lines: the user's line (``transcript_in``) ends when the model
starts answering (audio, text, its own transcript or a tool call) or at the
end of the turn. ``voiceActivity`` end is *not* used, because the service can
send the last transcription pieces after it. Voxling's line (``transcript_out``)
ends at ``turnComplete`` or ``interrupted``. The ending event carries
``final=True`` and empty ``text``.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import collections
import json
import logging
import re
import time
from typing import Any, AsyncIterator, Awaitable, Callable, Mapping, Sequence
from urllib.parse import quote, urlsplit, urlunsplit

from ...core.redact import hide_voxling_keys
from ...core import service
from ...core.text import N_, fmt
from ...core.types import ProviderError
from ..providers.base import (
    HINT_NETWORK,
    USER_AGENT,
    check_base_url,
    make_error,
    read_key,
    remember_secret,
    scrub,
)
from .base import INPUT_RATE, LiveEvent, LiveUsage, ToolSpec

try:  # imported lazily in spirit: a missing package fails at connect(), not at import
    import websockets
    from websockets import exceptions as ws_exc
    from websockets.asyncio.client import connect as _ws_connect

    class ws_connect(_ws_connect):  # type: ignore[no-redef]  # noqa: N801
        """Never follow a redirect: the key travels in a header, which websockets would carry along."""

        def process_redirect(self, exc: Exception) -> Exception | str:
            return exc
except Exception:  # pragma: no cover - depends on the install
    websockets = None  # type: ignore[assignment]
    ws_exc = None  # type: ignore[assignment]
    ws_connect = None  # type: ignore[assignment]

log = logging.getLogger("voxling.live.gemini")

# The websockets library logs every handshake header at DEBUG, the key included.
_WIRE_LOG = logging.getLogger("voxling.live.gemini.wire")
_WIRE_LOG.disabled = True
_WIRE_LOG.setLevel(logging.CRITICAL + 1)  # a library that sets up logging (uvicorn) turns every logger on again

LABEL = "Gemini"
DEFAULT_MODEL = "gemini-4-live"
DEFAULT_URL = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)
AUDIO_MIME = f"audio/pcm;rate={INPUT_RATE}"
MAX_FPS = 1.0

HINT_KEY = N_("Check the Gemini key in Settings > Your key.")  # tr: hint under an error in a conversation
HINT_QUOTA = N_("Wait a while, or check your plan and billing in Google AI Studio.")  # tr: hint under an error in a conversation
HINT_MODEL = N_("Pick another live model in Settings > Your key.")  # tr: hint under an error in a conversation
HINT_VOICE = N_("Pick another voice or language for live conversations in Settings.")  # tr: hint under an error in a conversation
HINT_LATER = N_("Try again in a moment.")  # tr: hint under an error in a conversation
HINT_TIMEOUT = N_("Check your internet connection and try again.")  # tr: hint under an error in a conversation
HINT_RESTART = N_("Start the conversation again.")  # tr: hint under an error in a conversation

# Error kinds a reconnect can fix; anything else ends the conversation. "busy": Google still holds the
# last connection on the session (1008 "already connected to an existing client").
_RECONNECTABLE = frozenset({"network", "timeout", "server", "busy"})
SCHEDULING = ("SILENT", "WHEN_IDLE", "INTERRUPT")
HISTORY_LINES = 12  # lines of the conversation remembered for the note after a fresh session
HISTORY_CHARS = 1500

# Settings store a short language code; the Live API wants a BCP-47 tag from its list.
_LANGUAGES = {
    "en": "en-US", "ar": "ar-XA", "zh": "cmn-CN", "nl": "nl-NL", "fr": "fr-FR", "de": "de-DE",
    "hi": "hi-IN", "id": "id-ID", "it": "it-IT", "ja": "ja-JP", "ko": "ko-KR", "pl": "pl-PL",
    "pt": "pt-BR", "ru": "ru-RU", "es": "es-US", "tr": "tr-TR", "th": "th-TH", "vi": "vi-VN",
    "bn": "bn-IN", "ta": "ta-IN", "te": "te-IN", "mr": "mr-IN", "gu": "gu-IN", "kn": "kn-IN",
    "ml": "ml-IN",
}

# Trim the conversation's context here, down to the target (the instruction and tools always stay). Every
# reply reads (and bills) the whole context. Measured on 21 Dec 2026: the service counts the context itself (not
# the larger promptTokenCount) and trims on the next reply once it is over the trigger. The
# instruction and tools are about 8,000 tokens, so the target keeps the current request and its latest steps;
# the session's reminders repeat the request, and the language rule is in the instruction.
CONTEXT_TRIGGER_TOKENS = 24_000
CONTEXT_TARGET_TOKENS = 14_000
# A lean conversation (the live model only talks; jobs run on the job worker) needs no tool history: its own past
# speech is most of what it re-reads, as audio at four times the text price (measured 21 Dec 2026).
LEAN_CONTEXT_TOKENS = (12_000, 7_000)
CONTEXT_STALE_S = 10.0  # the service silent this long during a 'turn': the turn is over
_THINKING_LEVELS = ("MINIMAL", "LOW", "MEDIUM", "HIGH")
_SCHEMA_TYPES = {"object", "string", "array", "boolean", "integer", "number", "null"}
# JSON Schema words the API's Schema object does not have: sending them gets the socket closed.
_SCHEMA_DROP = {"$schema", "$id", "$ref", "$defs", "definitions", "additionalProperties", "examples", "$comment"}

ConnectFn = Callable[..., Awaitable[Any]]


# --------------------------------------------------------------------------- helpers


def clean_model(model: str) -> str:
    model = (model or "").strip()
    return model[len("models/"):] if model.startswith("models/") else model


def language_code(language: str) -> str:
    """``"en"`` -> ``"en-US"``; a full tag passes through; unknown or empty -> ``""`` (detect)."""
    lang = (language or "").strip().replace("_", "-")
    if not lang or lang.lower() == "auto":
        return ""
    if "-" in lang:
        return lang
    return _LANGUAGES.get(lang.lower(), "")


def live_url(base_url: str = "") -> str:
    """The ``BidiGenerateContent`` WebSocket address for a base URL override.

    Accepts the REST base the Gemini provider uses
    (``https://host/v1beta``), a bare ``ws(s)://host``, or the full endpoint.
    The cleartext rule of the providers applies: ``ws://`` only to this computer.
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
            hint=N_("Set it in Settings > Your key, for example https://generativelanguage.googleapis.com/v1beta."),
        )
    web = urlunsplit(("https" if scheme == "wss" else "http", parts.netloc, parts.path, "", ""))
    check_base_url(LABEL, web, explicit=True)  # raises for credentials or cleartext to another machine
    path = parts.path.rstrip("/")
    if path.endswith("BidiGenerateContent"):
        return urlunsplit((scheme, parts.netloc, path, "", ""))
    version = "v1beta"
    m = re.search(r"/(v1(?:alpha|beta)?\d*)$", path)
    if m:
        version, path = m.group(1), path[: m.start()]
    return (
        f"{scheme}://{parts.netloc}{path}/ws/"
        f"google.ai.generativelanguage.{version}.GenerativeService.BidiGenerateContent"
    )


def convert_schema(schema: Any) -> Any:
    """Our lower-case JSON Schema -> the API's Schema form ("OBJECT", "STRING", ...), recursively."""
    if isinstance(schema, list):
        return [convert_schema(s) for s in schema]
    if not isinstance(schema, Mapping):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key in _SCHEMA_DROP:
            continue
        if key == "type":
            if isinstance(value, list):  # ["string", "null"] -> STRING, nullable
                kinds = [str(v).lower() for v in value]
                if "null" in kinds:
                    out["nullable"] = True
                kinds = [k for k in kinds if k != "null"] or ["string"]
                value = kinds[0]
            text = str(value).lower()
            out["type"] = text.upper() if text in _SCHEMA_TYPES else str(value).upper()
        elif key == "const":
            out["enum"] = [value]
        elif key == "properties" and isinstance(value, Mapping):
            out["properties"] = {name: convert_schema(sub) for name, sub in value.items()}
        elif key in ("items", "anyOf", "oneOf", "allOf"):
            out["anyOf" if key == "oneOf" else key] = convert_schema(value)
        else:
            out[key] = value
    return out


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _get(obj: Any, key: str, default: Any = None) -> Any:
    """``obj[key]`` under its camelCase or snake_case spelling."""
    if not isinstance(obj, Mapping):
        return default
    if key in obj:
        return obj[key]
    return obj.get(_snake(key), default)


def _duration(value: Any) -> float | None:
    """A protobuf Duration ("12s", "1.5s", {"seconds": 12}) in seconds."""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip().rstrip("s"))
        except ValueError:
            return None
    if isinstance(value, Mapping):
        try:
            return float(value.get("seconds") or 0) + float(value.get("nanos") or 0) / 1e9
        except (TypeError, ValueError):
            return None
    return None


def _dumps(obj: Any) -> str:
    return hide_voxling_keys(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str))


def _clip(text: str, limit: int = 200) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def usage_from(meta: Any) -> LiveUsage:
    """``usageMetadata`` -> ``LiveUsage``.

    Per-modality details are used when present (AUDIO -> audio, IMAGE and
    VIDEO -> image, the rest -> text); thinking tokens count as output text.
    Without details the totals are booked as audio, which is what a voice
    conversation mostly is and the dearer guess.

    Google bills the details, not the totals. On gemini-4-live ``promptTokenCount`` is about twice the
    listed prompt plus ~2,000 tokens of the service's own, and ``responseTokenCount`` holds more than the
    listed audio; ``cachedContentTokenCount`` is reported too. Checked against AI Studio's bill for 18-20 Dec
    2026: the details (with no cache discount) came within 8% of it every day, the totals at about twice it.
    """
    usage = LiveUsage()
    if not isinstance(meta, Mapping):
        return usage

    def count(value: Any) -> int:
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    prompt = _get(meta, "promptTokensDetails")
    if isinstance(prompt, list) and prompt:
        for row in prompt:
            modality = str(_get(row, "modality", "")).upper()
            n = count(_get(row, "tokenCount"))
            if modality == "AUDIO":
                usage.in_audio += n
            elif modality in ("IMAGE", "VIDEO"):
                usage.in_image += n
            else:
                usage.in_text += n
    else:
        usage.in_audio += count(_get(meta, "promptTokenCount"))
    response = _get(meta, "responseTokensDetails")
    if isinstance(response, list) and response:
        for row in response:
            n = count(_get(row, "tokenCount"))
            if str(_get(row, "modality", "")).upper() == "AUDIO":
                usage.out_audio += n
            else:
                usage.out_text += n
    else:
        usage.out_audio += count(_get(meta, "responseTokenCount"))
    usage.out_text += count(_get(meta, "thoughtsTokenCount"))
    return usage


def _err(message: str, hint: str, kind: str, *, retryable: bool = False, status: int | None = None,
         detail: str = "") -> ProviderError:
    return make_error(message, hint=hint, kind=kind, retryable=retryable, status=status, detail=detail)


def error_for_status(status: int, body: bytes | str = b"", model: str = "") -> ProviderError:
    """A refused WebSocket handshake (HTTP status) -> a plain ProviderError."""
    ours = service.problem(body, status)
    if ours is not None:
        return ours
    text = body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body or "")
    if status in (401, 403) or (status == 400 and ("API_KEY" in text or "API key" in text)):
        return _err(N_("Google did not accept the Gemini key."), HINT_KEY, "auth", status=status)
    if status == 404:
        return _err(N_('Your Google key cannot be used for live conversations.'), HINT_MODEL, "model", status=status)
    if status == 429:
        return _err(N_("You have used up your Google quota for now."), HINT_QUOTA, "quota", retryable=True, status=status)
    if status == 400:
        return _err(N_("Google did not accept the conversation settings."), HINT_MODEL, "invalid", status=status)
    if status >= 500:
        return _err(N_("Google is having trouble right now."), HINT_LATER, "server", retryable=True, status=status)
    return _err(fmt("Google refused the connection ({status}).", status=status), HINT_LATER, "server",
                retryable=True, status=status)


def error_for_close(code: int | None, reason: str = "", model: str = "") -> ProviderError | None:
    """What a close code means. ``None``: a normal end, nothing went wrong."""
    low = (reason or "").lower()
    detail = _clip(scrub(reason))
    if code == 1000:
        return None
    ours = service.closed(code, reason)
    if ours is not None:
        return ours
    if any(w in low for w in ("api key", "api_key", "unauthenticated", "permission denied", "permission_denied")):
        return _err(N_("Google did not accept the Gemini key."), HINT_KEY, "auth", detail=detail)
    if any(w in low for w in ("quota", "resource_exhausted", "resource exhausted", "429", "rate limit")):
        return _err(N_("You have used up your Google quota for now."), HINT_QUOTA, "quota", retryable=True, detail=detail)
    if "session" in low and ("not found" in low or "expired" in low):
        # The saved resumption handle is no longer valid; a fresh session will do.
        return _err(N_("Google could not continue the conversation."), HINT_RESTART, "expired", detail=detail)
    if "not found" in low or "not supported" in low or "unsupported model" in low:
        return _err(N_('Your Google key cannot be used for live conversations.'), HINT_MODEL, "model", detail=detail)
    if code == 1007:
        return _err(N_("Google did not accept the voice or language setting."), HINT_VOICE, "invalid", detail=detail)
    if code == 1008:
        if any(w in low for w in ("already connected", "existing client", "already_exists", "already exists")):
            # A reconnect after an abrupt drop: Google has not yet noticed the old connection went away.
            return _err(N_("Google still holds the last connection."), HINT_LATER, "busy", retryable=True,
                        detail=detail)
        if "handle" in low or "resum" in low:
            return _err(N_("Google could not continue the conversation because it is already open elsewhere."),
                        HINT_RESTART, "handle", detail=detail)
        if any(w in low for w in ("inactiv", "idle", "timeout", "timed out")):
            return _err(N_("Google closed the conversation because nothing was sent for two minutes."),
                        HINT_RESTART, "idle", retryable=True, detail=detail)
        if any(w in low for w in ("key", "auth", "permission", "credential")):
            return _err(N_("Google did not accept the Gemini key."), HINT_KEY, "auth", detail=detail)
        return _err(N_("Google ended the conversation."), HINT_RESTART, "policy", detail=detail)
    if code in (1001, 1011, 1012, 1013, 1014):
        return _err(N_("Google is having trouble right now."), HINT_LATER, "server", retryable=True, detail=detail)
    if code is None or code == 1006:
        return _err(N_("The connection to Google dropped."), HINT_NETWORK, "network", retryable=True, detail=detail)
    return _err(N_("Google closed the conversation unexpectedly."), HINT_RESTART, "policy", detail=detail)


def _lost() -> ProviderError:
    return _err(N_("The connection to Google was lost."), N_("Check your internet connection, then start the conversation again."),
                "network", retryable=True)


# --------------------------------------------------------------------------- the backend


class _Out:
    """One queued client message."""

    __slots__ = ("kind", "text", "size", "sent")

    def __init__(self, kind: str, text: str, size: int = 0, *, sent: asyncio.Future[bool] | None = None) -> None:
        self.kind = kind  # audio | audio_end | frame | text | context | tool
        self.text = text
        self.size = size
        self.sent = sent


class GeminiLiveBackend:
    """A ``LiveBackend`` over Gemini Live. One conversation per instance."""

    max_fps = MAX_FPS
    quick_replies = True  # 240 requests of the user's log: 95 in 100 answered within 1.4 s, 99 within 2.2
    CONNECT_TIMEOUT = 10.0  # seconds for the socket plus setupComplete
    BACKOFF: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0)  # between reconnect attempts
    # A resume is set up in 0.7-0.8 s. One that has not come back by now gets a fresh session started beside it.
    # 24 Dec 2026: after a drop Google never saw, each resume was refused after 2.5 s ("already connected to an existing
    # client"); four of them with waits of 1, 2 and 4 s between made the drop last 17.9 s before the fresh session
    # (0.75 s) that ended it.
    RESUME_HEDGE_S = 1.2
    # A fresh session that is set up while the resume has neither answered nor been refused waits this long for it: a
    # resume that takes 2 s is still the whole conversation, a fresh session a summary of it. Measured on the real
    # service the same day with the first connection still open (scripts/reconnect_probe.py, three runs): the resume
    # was refused after 2.2-2.3 s, a fresh session was set up in 0.6 s, and this code was back, with the fresh
    # session, 2.2-2.4 s after the drop; with a resume that stayed silent, after 2.8 s.
    RESUME_GRACE_S = 1.0
    RESUME_ALONE_S = 4.0  # with a Voxling key: how long a resume may take before it is let go for a fresh session
    MAX_FAILURES = 5  # reconnect attempts in a row before giving up
    RECONNECT_BUDGET = 30.0  # seconds of trying before giving up
    # Microphone audio waiting for the socket, 2 s at most. It was 50 ms: whenever this program was held up for longer
    # (a busy PC), the words said meanwhile were dropped. 22 Dec 2026, held up 0.25 s now and then: a third of the
    # speech never went out, "Teams" was heard as "TeamViewer", and 4 of 7 requests came out right.
    AUDIO_BACKLOG_BYTES = INPUT_RATE * 2 * 2
    # What the microphone hears while the connection is away is kept (the newest 10 s) and goes out when it is back:
    # on 24 Dec 2026 the user spoke during a drop, none of it arrived, and they had to say it again.
    AWAY_AUDIO_BYTES = INPUT_RATE * 2 * 10

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        api_key: str,
        base_url: str = "",
        voice: str = "",
        language: str = "",
        silence_ms: int = 650,
        thinking_level: str = "",
        start_sensitivity: str = "LOW",
        media_resolution: str = "MEDIA_RESOLUTION_LOW",
        connect: ConnectFn | None = None,
        web_search: bool = False,
    ) -> None:
        self.model = clean_model(model) or DEFAULT_MODEL
        self.name = f"gemini-live:{self.model}"
        self._key = (api_key or "").strip()
        remember_secret(self._key)
        self._url = live_url(service.base(self._key, base_url))  # a Voxling key goes to Voxling's service only
        self.voice = (voice or "").strip()
        self.language = language_code(language)
        subscriber = service.is_voxling_key(self._key)
        self.web_search = bool(web_search) and not subscriber  # Voxling's service has none inside a conversation
        self.silence_ms = max(0, int(silence_ms))
        # How readily the service decides the user started speaking. HIGH treats background
        # sound (a fan, a TV, typing) as speech and lets it interrupt Voxling; LOW needs real speech.
        sens = (start_sensitivity or "").strip().upper()
        self.start_sensitivity = sens if sens in ("LOW", "HIGH") else "LOW"
        level = (thinking_level or "").strip().upper()
        self.thinking_level = level if level in _THINKING_LEVELS and not subscriber else ""  # ... nor longer thinking
        self.media_resolution = media_resolution or ""
        self._connect_fn: ConnectFn | None = connect
        self._clock: Callable[[], float] = time.monotonic
        self._sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep  # between reconnect attempts (tests replace it)

        self._system = ""
        self._tools: list[ToolSpec] = []
        self._behaviour: dict[str, str] = {}
        self._handle = ""  # newest resumable session handle
        self._auth_style = ""  # "header" or "query" once one has worked
        self._spoken_text = False  # the service transcribes Voxling's speech: ignore plain text parts
        self._resumable = False  # the last handle update said "resumable now"
        self._go_away_at: float | None = None
        self._calls_here: set[str] = set()  # tool calls of this session
        self._answered_here: set[str] = set()  # ... whose result went out
        self._old_calls: set[str] = set()  # tool calls of a session before a fresh one: results go out as notes
        self._history: collections.deque[tuple[str, str]] = collections.deque(maxlen=HISTORY_LINES)
        self._in_text = ""
        self._out_text = ""
        self.reconnects = 0  # connections restored in this conversation
        self.fresh_sessions = 0  # ... of them, fresh sessions that had to start over
        # Set by the session: what else a fresh session must know (the open request, its steps, the language).
        self.restore_note: Callable[[], str] | None = None
        # Set by the session before connecting: (trigger, target) of the context trim; None: the module's own.
        self.context_tokens: tuple[int, int] | None = None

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
        self._away: collections.deque[_Out] = collections.deque()  # microphone audio of a drop (``AWAY_AUDIO_BYTES``)
        self._away_bytes = 0
        # Seconds of the microphone, kept while the connection was away, that went out when it last came back (0.0:
        # none). The session reads it with ``ready``: a line written out of that audio was said before the user could
        # hear anything Voxling asked meanwhile, so it never answers such a question (``LiveSession._kept_from``).
        self.kept_s = 0.0
        self._context_blocked = False  # a user or model turn is in progress
        self._last_rx = 0.0  # when the service last sent anything
        self._voice_active = False
        self._wake: asyncio.Event | None = None
        self._last_sent = self._clock()
        self._last_frame: float | None = None
        self._in_open = False  # a user transcript line is open
        self._out_open = False  # an Voxling transcript line is open
        self._out_unheard = False  # ... that the session cut off: not kept as something Voxling said
        self._closer: asyncio.Task[None] | None = None  # closes the old connection of ``renew``
        self._start_fresh = False  # ... whose session must not be resumed, whatever handle still comes in

    def __repr__(self) -> str:
        return f"GeminiLiveBackend(model={self.model!r}, state={self._state!r})"

    # -- public surface

    @property
    def idle_s(self) -> float:
        """Seconds since the last client message went out (the service closes at 120)."""
        return max(0.0, self._clock() - self._last_sent)

    @property
    def state(self) -> str:
        return self._state

    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        """Open the conversation; ``ready`` is the first event. Raises ``ProviderError``."""
        if self._state != "new":
            raise make_error("This live conversation was already started.", hint=HINT_RESTART)
        self._system = system or ""
        self._tools = list(tools or ())
        self._behaviour = {t.name: self._tool_behaviour(t) for t in self._tools}
        self._wake = asyncio.Event()
        self._state = "connecting"
        try:
            with service.own_words(self._key):
                ws = await self._open(resume=False)
        except BaseException:
            self._state = "closed"
            raise
        if self._closing:  # close() was called while we were connecting
            await self._drop(ws)
            return
        self._ws = ws
        self._state = "open"
        self._emit(LiveEvent("ready"))
        self._writer = asyncio.create_task(self._write_loop(), name="gemini-live-writer")
        self._supervisor = asyncio.create_task(self._run(), name="gemini-live-reader")
        self._wake.set()  # anything typed while connecting

    async def send_audio(self, pcm: bytes) -> None:
        if pcm and self._state == "reconnecting" and not self._closing:
            data = base64.b64encode(pcm).decode("ascii")
            self._keep_away(_Out("kept_audio", _dumps({"realtimeInput": {"audio": {"data": data, "mimeType": AUDIO_MIME}}}),
                                 len(pcm)))
            return
        if not pcm or self._state != "open":
            return  # dropped while connecting or after close
        data = base64.b64encode(pcm).decode("ascii")
        self._out.append(_Out("audio", _dumps({"realtimeInput": {"audio": {"data": data, "mimeType": AUDIO_MIME}}}),
                              len(pcm)))
        self._audio_pending += len(pcm)
        while self._audio_pending > self.AUDIO_BACKLOG_BYTES:
            oldest = next((m for m in self._out if m.kind == "audio"), None)
            if oldest is None or oldest is self._out[-1]:
                break  # always keep the newest chunk
            self._out.remove(oldest)
            self._audio_pending -= oldest.size
        self._kick()

    @property
    def stalled(self) -> bool:
        """The connection is open and takes nothing: as much of the microphone waits as is ever kept (2 s). 25 Dec 2026:
        the PC was without internet for 20 s before the socket gave up, and nothing on the screen said so."""
        return self._state == "open" and self._audio_pending >= self.AUDIO_BACKLOG_BYTES * 0.9

    async def send_audio_end(self) -> None:
        if self._state != "open":
            return
        self._out.append(_Out("audio_end", _dumps({"realtimeInput": {"audioStreamEnd": True}})))
        self._kick()

    async def send_frame(self, jpeg: bytes) -> None:
        if not jpeg or self._state != "open":
            return
        now = self._clock()
        if self._last_frame is not None and now - self._last_frame < 1.0 / self.max_fps:
            return  # over the service's frame rate: drop quietly
        self._last_frame = now
        for old in [m for m in self._out if m.kind == "frame"]:
            self._out.remove(old)  # a newer frame replaces one still waiting
        data = base64.b64encode(jpeg).decode("ascii")
        self._out.append(_Out("frame", _dumps({"realtimeInput": {"video": {"data": data, "mimeType": "image/jpeg"}}})))
        self._kick()

    async def send_still(self, jpeg: bytes) -> None:
        """One picture that goes out now, past the frame rate: the window in front, sharp, for a tool call that
        reads the screen (look, check). Through the same video input as the frames: measured on 20 Dec 2026, a
        picture sent as a ``clientContent`` part cost 60 tokens and misread small text, and neither a per-part
        nor a session ``mediaResolution`` changed the ~265 tokens a video frame costs on gemini-4-live."""
        if not jpeg or self._state != "open":
            return
        self._last_frame = self._clock()
        for old in [m for m in self._out if m.kind == "frame"]:
            self._out.remove(old)
        data = base64.b64encode(jpeg).decode("ascii")
        self._out.append(_Out("frame", _dumps({"realtimeInput": {"video": {"data": data, "mimeType": "image/jpeg"}}})))
        self._kick()

    async def send_text(self, text: str) -> None:
        if not text or self._state == "closed" or self._closing:
            return
        self._out.append(_Out("text", _dumps({"realtimeInput": {"text": text}})))
        self._kick()

    def diagnostics(self) -> str:
        """For the log when the model answers nothing to a note: what this end still holds."""
        waiting = sum(1 for m in self._out if m.kind in ("text", "tool", "context"))
        return (f"unanswered_calls={len(self._calls_here - self._answered_here)} queued={waiting} "
                f"service_voice={self._voice_active} turn_in_progress={self._context_blocked}")

    async def send_turn(self, text: str) -> None:
        """A note as a whole user turn of its own (``clientContent`` with ``turnComplete``), which asks for an
        answer at once, rather than typed input in the live stream (``send_text``). Voxling's stronger nudge after
        a reminder that got no answer at all (``LiveSession._strong_nudge``). It goes out in order with the rest,
        as typed text does (never held back like a screen note)."""
        if not text or self._state == "closed" or self._closing:
            return
        message = {"clientContent": {"turns": [{"role": "user", "parts": [{"text": text}]}], "turnComplete": True}}
        self._out.append(_Out("text", _dumps(message)))
        self._kick()

    def drop_reply(self) -> None:
        """The session cut this answer off and the user did not hear it: a fresh session is not told it."""
        if self._out_open:
            self._out_unheard = True
        elif self._history and self._history[-1][0] == "Voxling":
            self._history.pop()

    def renew(self, system: str, language: str = "") -> bool:
        """Start a fresh session now with this instruction and speech language ("" keeps the one it has): the model
        keeps answering in the wrong language, and setup, which holds both, is only read when a connection opens.
        ``reconnecting`` and then ``ready`` (fresh) come, as after any reconnect. False: not connected now."""
        ws = self._ws
        if self._state != "open" or self._closing or ws is None:
            return False
        self._system = system or self._system
        self.language = language_code(language) or self.language
        self._start_fresh = True
        self._state = "reconnecting"  # nothing more goes out on the old connection
        self._go_away_at = self._clock()  # its close is ours, and planned (``_pump``)
        self._closer = asyncio.create_task(self._drop(ws), name="gemini-live-renew")
        return True

    async def send_context(self, text: str) -> None:
        """Add text to the conversation without starting a turn.

        Google's session guide: "To append background context without modifying the preamble or
        triggering a turn, call send_client_content with turn_complete=False". A ``clientContent``
        message interrupts a generation in progress, so callers send it only while the model is
        not answering. Only the newest waiting context goes out. The writer also holds it if
        a turn starts while it is queued.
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
        message = {"clientContent": {"turns": [{"role": "user", "parts": [{"text": text}]}], "turnComplete": False}}
        self._out.append(_Out("context", _dumps(message), sent=sent))
        self._kick()
        return True

    async def send_tool_result(self, call_id: str, name: str, result: dict[str, Any], *, quiet: bool = False,
                               will_continue: bool | None = None, scheduling: str = "") -> None:
        """Answer a tool call. For a NON_BLOCKING tool (default or minimal thinking) ``scheduling`` goes on the
        FunctionResponse itself, as Google's reference has it (it used to go inside ``response``, where the service
        reads it as data and schedules WHEN_IDLE). ``will_continue`` True: more responses for this call follow
        (interim results, ``send_tool_update``); checked live on gemini-4-live 21 Dec 2026: each interim answer
        with WHEN_IDLE is spoken in turn, SILENT ones only join the context."""
        if self._state == "closed" or self._closing:
            return
        response = dict(result) if isinstance(result, Mapping) else {"result": result}
        # A tool may say when its answer is spoken. Any other "scheduling" is a part of what it found.
        asked = response.pop("scheduling") if response.get("scheduling") in SCHEDULING else ""
        sched = ""
        if self.interim_results(name):
            # Background results should not cut off a sentence in progress.
            sched = scheduling or asked or ("SILENT" if quiet else "WHEN_IDLE")
        else:
            will_continue = None  # unsupported with blocking tools or extended thinking
        if call_id and call_id in self._old_calls:
            # Called before the connection had to start a fresh session: the new one has no such call.
            if will_continue:
                return  # an interim step of a call the new session does not know: nothing to say yet
            self._old_calls.discard(call_id)
            self._out.append(_Out("text", _dumps({"realtimeInput": {"text": self._old_result_note(name, response)}})))
            self._kick()
            return
        reply: dict[str, Any] = {"id": call_id, "name": name, "response": response}
        if sched:
            reply["scheduling"] = sched
        if will_continue is not None:
            reply["willContinue"] = bool(will_continue)
        message = {"toolResponse": {"functionResponses": [reply]}}
        if not will_continue:
            self._answered_here.add(str(call_id))
        self._out.append(_Out("tool", _dumps(message)))
        self._kick()

    def interim_results(self, name: str) -> bool:
        """This tool's calls may be answered in parts (``will_continue``) and scheduled: NON_BLOCKING, and the
        default or minimal thinking (Google: no scheduling with LOW/MEDIUM/HIGH)."""
        return self._behaviour.get(name) == "NON_BLOCKING" and self.thinking_level in ("", "MINIMAL")

    @staticmethod
    def _old_result_note(name: str, response: Any) -> str:
        response = dict(response) if isinstance(response, Mapping) else {"result": response}
        response.pop("scheduling", None)
        return (f"[Voxling] The result of the {name} tool, which was called before the connection was renewed: "
                f"{_clip(_dumps(response), 4000)}")

    def summary_note(self) -> str:
        """What was said so far, for a fresh session ("" when nothing was)."""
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
        self._away.clear()
        self._audio_pending = self._away_bytes = 0
        self._emit(LiveEvent("closed"))

    # -- setup

    def _tool_behaviour(self, tool: ToolSpec) -> str:
        if self.thinking_level in ("LOW", "MEDIUM", "HIGH"):
            return "NON_BLOCKING"  # BLOCKING is only allowed with default or minimal thinking
        return "BLOCKING" if tool.blocking else "NON_BLOCKING"

    def setup_message(self, *, resume: bool = False) -> dict[str, Any]:
        """The first client message of a connection."""
        speech: dict[str, Any] = {}
        if self.voice:
            speech["voiceConfig"] = {"prebuiltVoiceConfig": {"voiceName": self.voice}}
        if self.language:
            speech["languageCode"] = self.language
        generation: dict[str, Any] = {"responseModalities": ["AUDIO"]}
        if speech:
            generation["speechConfig"] = speech
        if self.media_resolution:
            generation["mediaResolution"] = self.media_resolution
        if self.thinking_level:
            generation["thinkingConfig"] = {"thinkingLevel": self.thinking_level}
        setup: dict[str, Any] = {"model": f"models/{self.model}", "generationConfig": generation}
        if self._system:
            setup["systemInstruction"] = {"parts": [{"text": self._system}]}
        if self._tools:
            setup["tools"] = [{"functionDeclarations": [
                {
                    "name": t.name,
                    "description": t.description,
                    "behavior": self._behaviour.get(t.name) or self._tool_behaviour(t),
                    "parameters": convert_schema(t.parameters or {"type": "object", "properties": {}}),
                }
                for t in self._tools
            ]}]
        if self.web_search:
            # Google Search for current facts (news, prices, opening hours); answered by Google itself.
            setup.setdefault("tools", []).append({"googleSearch": {}})
        setup["realtimeInputConfig"] = {
            "automaticActivityDetection": {
                "disabled": False,
                "startOfSpeechSensitivity": f"START_SENSITIVITY_{self.start_sensitivity}",
                "endOfSpeechSensitivity": "END_SENSITIVITY_HIGH",
                "prefixPaddingMs": 300 if self.start_sensitivity == "LOW" else 200,
                "silenceDurationMs": self.silence_ms,
            },
            "activityHandling": "START_OF_ACTIVITY_INTERRUPTS",
            "turnCoverage": "TURN_INCLUDES_AUDIO_ACTIVITY_AND_ALL_VIDEO",
        }
        setup["inputAudioTranscription"] = {}
        setup["outputAudioTranscription"] = {}
        # Every turn re-reads (and bills) the whole context, so trim it early: the default trims only
        # at 80% of a very large window, which makes long conversations cost more each minute.
        trigger, target = self.context_tokens or (CONTEXT_TRIGGER_TOKENS, CONTEXT_TARGET_TOKENS)
        setup["contextWindowCompression"] = {"triggerTokens": str(trigger),
                                             "slidingWindow": {"targetTokens": str(target)}}
        setup["sessionResumption"] = {"handle": self._handle} if resume and self._handle else {}
        return {"setup": setup}

    async def _open(self, *, resume: bool, timeout: float | None = None) -> Any:
        """Connect, send setup and wait for ``setupComplete``. Raises ``ProviderError``."""
        if not self._key:
            raise make_error(N_("No Google (Gemini) key is saved."), status=401,
                             hint=N_("Open Settings > Your key and paste your Gemini key."), kind="auth")
        connect = self._connect_fn or ws_connect
        if connect is None:
            raise make_error(N_("A part Voxling needs for conversations is missing."),
                             hint=N_("Reinstall Voxling, then try again."), kind="missing")
        limit = self.CONNECT_TIMEOUT if timeout is None else max(0.1, min(timeout, self.CONNECT_TIMEOUT))
        deadline = self._clock() + limit
        ws = None
        try:
            ws = await self._dial(connect, limit)
            # The setup (instruction and tools, ~40 KB) is over the socket's write limit, so the send waits for
            # the network to take it; a send that stalls must time out like the rest of the opening (21 Dec).
            await asyncio.wait_for(ws.send(_dumps(self.setup_message(resume=resume))),
                                   max(0.1, deadline - self._clock()))
            while True:
                left = deadline - self._clock()
                if left <= 0:
                    raise TimeoutError
                msg = self._parse(await asyncio.wait_for(ws.recv(), left))
                if msg is None:
                    continue
                if _get(msg, "setupComplete") is not None:
                    self._last_sent = self._clock()
                    log.info("gemini live %s (%s)", "resumed" if resume and self._handle else "connected", self.model)
                    return ws
                update = _get(msg, "sessionResumptionUpdate")
                if update is not None:
                    self._on_handle(update)
        except ProviderError:
            await self._drop(ws)
            raise
        except BaseException as exc:
            await self._drop(ws)
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise self._connect_error(exc) from None

    async def _dial(self, connect: Any, limit: float) -> Any:
        """Open the socket, presenting the key the way the service accepts.

        The key goes in the ``x-goog-api-key`` header, which keeps it out of
        the address. Google's documentation only shows the key as a ``?key=``
        query parameter, so if the header is refused as "not signed in" the
        address form is tried once, and whichever worked is remembered for
        reconnects. The address never reaches a log or an error message.
        """
        # The address form only to Google's own host over TLS: a custom base URL never gets the key in its address.
        official = urlsplit(self._url).scheme == "wss" and urlsplit(self._url).hostname == "generativelanguage.googleapis.com"
        styles = [self._auth_style] if self._auth_style else (["header", "query"] if official else ["header"])
        for i, style in enumerate(styles):
            if style == "query":
                url = self._url + ("&" if "?" in self._url else "?") + "key=" + quote(self._key, safe="")
                headers: dict[str, str] = {}
            else:
                url, headers = self._url, {"x-goog-api-key": self._key}
            try:
                ws = await asyncio.wait_for(connect(
                    url,
                    additional_headers=headers,
                    user_agent_header=USER_AGENT,
                    open_timeout=limit,
                    max_size=16 * 1024 * 1024,
                    logger=_WIRE_LOG,
                ), limit)
            except Exception as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status in (401, 403) and i + 1 < len(styles):
                    log.info("gemini live: key header not accepted (HTTP %s); trying the address form", status)
                    continue
                raise
            self._auth_style = style
            return ws
        raise RuntimeError("unreachable")

    def _connect_error(self, exc: BaseException) -> ProviderError:
        status_exc = getattr(ws_exc, "InvalidStatus", None) if ws_exc else None
        closed_exc = getattr(ws_exc, "ConnectionClosed", None) if ws_exc else None
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        if (status_exc and isinstance(exc, status_exc)) or isinstance(status, int):
            log.warning("gemini live handshake refused (HTTP %s)", status)
            return error_for_status(int(status or 0), getattr(response, "body", b"") or b"", self.model)
        if closed_exc and isinstance(exc, closed_exc):
            code, reason = _close_info(exc)
            log.warning("gemini live closed during setup (code %s: %s)", code, _clip(scrub(reason)))
            return error_for_close(code, reason, self.model) or _err(
                N_("Google closed the conversation before it started."), HINT_LATER, "server", retryable=True)
        if isinstance(exc, TimeoutError):
            log.warning("gemini live setup timed out")
            return _err(N_("Google did not answer in time."), HINT_TIMEOUT, "timeout", retryable=True)
        log.warning("gemini live could not connect (%s)", type(exc).__name__)
        return _err(N_("Voxling could not reach Google."), HINT_NETWORK, "network", retryable=True)

    # -- writing

    def _kick(self) -> None:
        if self._wake is not None:
            self._wake.set()

    def _discard_context(self) -> None:
        for item in [queued for queued in self._out if queued.kind == "context"]:
            self._out.remove(item)
            if item.sent is not None and not item.sent.done():
                item.sent.set_result(False)

    async def _write_loop(self) -> None:
        assert self._wake is not None
        while not self._closing:
            await self._wake.wait()
            self._wake.clear()
            while self._out and self._state == "open" and not self._closing:
                ws = self._ws
                if (self._context_blocked and self._last_rx and time.monotonic() - self._last_rx > CONTEXT_STALE_S
                        and not self._voice_active):
                    # A turn whose end never came (an interruption, a withdrawn tool call, a resumed
                    # session): don't hold screen notes back for the rest of the conversation.
                    self._context_blocked = False
                if (self._context_blocked or self._voice_active) and self._out[0].kind == "context":
                    item = next((queued for queued in self._out if queued.kind != "context"), None)
                    if item is None:
                        break  # resume when turnComplete arrives or another message is queued
                    self._out.remove(item)
                else:
                    item = self._out.popleft()
                if item.sent is not None and item.sent.cancelled():
                    continue  # its screen watch timed out while the writer held it
                if item.kind == "audio":
                    self._audio_pending -= item.size
                if item.kind in ("text", "tool"):
                    self._context_blocked = True  # the reply may start before its first event reaches us
                try:
                    await ws.send(item.text)
                except asyncio.CancelledError:
                    if item.sent is not None and not item.sent.done():
                        item.sent.set_result(False)
                    raise
                except Exception as exc:
                    if item.kind in ("text", "tool", "context"):
                        self._out.appendleft(item)  # goes out after the reconnect
                    log.info("gemini live send failed (%s)", type(exc).__name__)
                    break  # the reader sees the close and reconnects
                self._last_sent = self._clock()
                if item.sent is not None and not item.sent.done():
                    item.sent.set_result(True)

    def _drop_media(self) -> None:
        """Frames are stale after a disconnect; typed text, context and tool results wait, and so does the
        microphone's audio that had not gone out yet (``_keep_away``)."""
        keep = [m for m in self._out if m.kind in ("text", "tool", "context")]
        for m in self._out:
            if m.kind in ("audio", "kept_audio"):
                self._keep_away(_Out("kept_audio", m.text, m.size))
        self._out.clear()
        self._out.extend(keep)
        self._audio_pending = 0

    def _keep_away(self, item: _Out) -> None:
        self._away.append(item)
        self._away_bytes += item.size
        while self._away_bytes > self.AWAY_AUDIO_BYTES and len(self._away) > 1:
            self._away_bytes -= self._away.popleft().size

    def _send_away(self) -> None:
        """The connection is back: what the microphone heard meanwhile goes out, after the notes that waited."""
        self.kept_s = self._away_bytes / (INPUT_RATE * 2) if self._away else 0.0
        if not self._away:
            return
        log.info("gemini live: %.1f s of the microphone, kept while the connection was away, go out now", self.kept_s)
        self._out.extend(self._away)
        self._away.clear()
        self._away_bytes = 0

    # -- reading

    async def _run(self) -> None:
        try:
            while not self._closing:
                why, code, reason = await self._pump(self._ws)
                if self._closing:
                    return
                if why == "goaway":
                    if not await self._reconnect():
                        return
                    continue
                err = error_for_close(code, reason, self.model)
                if err is None:  # a normal close from the service
                    log.info("gemini live closed by the service")
                    await self._finish(None)
                    return
                if getattr(err, "kind", "") in _RECONNECTABLE:
                    log.warning("gemini live dropped (code %s); reconnecting", code)
                    if not await self._reconnect():
                        return
                    continue
                log.warning("gemini live closed (code %s, %s)", code, getattr(err, "kind", ""))
                await self._finish(err)
                return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # a bug must not leave events() hanging
            log.exception("gemini live reader failed (%s)", type(exc).__name__)
            await self._finish(_err(N_("The live conversation stopped unexpectedly."), HINT_RESTART, "bug"))

    async def _pump(self, ws: Any) -> tuple[str, int | None, str]:
        """Read until the socket closes or a planned reconnect is due."""
        closed_exc = getattr(ws_exc, "ConnectionClosed", ()) if ws_exc else ()
        while True:
            wait: float | None = None
            if self._go_away_at is not None:
                wait = self._go_away_at - self._clock()
                if wait <= 0:
                    return "goaway", None, ""
            try:
                raw = await (asyncio.wait_for(ws.recv(), wait) if wait is not None else ws.recv())
            except TimeoutError:
                return "goaway", None, ""
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if closed_exc and isinstance(exc, closed_exc):
                    code, reason = _close_info(exc)
                    if self._go_away_at is not None:
                        return "goaway", code, reason
                    return "closed", code, reason
                if isinstance(exc, (OSError, EOFError)):
                    return ("goaway" if self._go_away_at is not None else "closed"), 1006, ""
                raise
            msg = self._parse(raw)
            if msg is not None and self._handle_message(msg):
                return "goaway", None, ""

    @staticmethod
    def _parse(raw: Any) -> dict[str, Any] | None:
        if isinstance(raw, (bytes, bytearray, memoryview)):
            raw = bytes(raw).decode("utf-8", "replace")
        try:
            msg = json.loads(raw)
        except (TypeError, ValueError):
            log.debug("gemini live: ignored a message that is not JSON")
            return None
        return msg if isinstance(msg, dict) else None

    def _handle_message(self, msg: Mapping[str, Any]) -> bool:
        """Translate one server message. True: reconnect now (goAway and a fresh handle)."""
        self._last_rx = time.monotonic()
        content = _get(msg, "serverContent")
        if isinstance(content, Mapping):
            self._on_content(content)
        calls = _get(msg, "toolCall")
        if isinstance(calls, Mapping):
            self._context_blocked = True
            self._discard_context()  # a tool may report newer screen refs in its result
            self._end_in()
            for call in _get(calls, "functionCalls") or []:
                if not isinstance(call, Mapping):
                    continue
                args = _get(call, "args")
                if _get(call, "id"):
                    self._calls_here.add(str(_get(call, "id")))
                self._emit(LiveEvent(
                    "tool_call",
                    call_id=str(_get(call, "id") or ""),
                    name=str(_get(call, "name") or ""),
                    args=dict(args) if isinstance(args, Mapping) else {},
                ))
        cancel = _get(msg, "toolCallCancellation")
        if isinstance(cancel, Mapping):
            ids = tuple(str(i) for i in (_get(cancel, "ids") or []))
            self._emit(LiveEvent("tool_cancel", ids=ids))
        meta = _get(msg, "usageMetadata")
        if isinstance(meta, Mapping):
            self._emit(LiveEvent("usage", usage=usage_from(meta)))
        activity = _get(msg, "voiceActivity")
        if isinstance(activity, Mapping):
            kind = str(_get(activity, "type") or _get(activity, "voiceActivityType") or "").upper()
            if kind in ("ACTIVITY_START", "ACTIVITY_END"):
                self._voice_active = kind == "ACTIVITY_START"
                self._context_blocked = True
                self._emit(LiveEvent("activity", active=self._voice_active))
        update = _get(msg, "sessionResumptionUpdate")
        if isinstance(update, Mapping):
            self._on_handle(update)
            if self._go_away_at is not None and self._resumable:
                return True
        away = _get(msg, "goAway")
        if away is not None:
            left = _duration(_get(away, "timeLeft")) if isinstance(away, Mapping) else None
            grace = max(0.0, (left if left is not None else 1.0) - 1.0)
            log.info("gemini live: goAway, %.1f s left", left if left is not None else -1.0)
            self._go_away_at = self._clock() + grace
            if self._resumable or grace <= 0:
                return True  # the newest handle is good now: move before the service closes
        return False

    def _on_handle(self, update: Mapping[str, Any]) -> None:
        handle = str(_get(update, "newHandle") or "")
        resumable = bool(_get(update, "resumable"))
        self._resumable = resumable and bool(handle)
        if self._resumable:
            self._handle = handle

    def _on_content(self, content: Mapping[str, Any]) -> None:
        heard = _get(content, "inputTranscription")
        if isinstance(heard, Mapping) and _get(heard, "text"):
            self._context_blocked = True
            self._in_open = True
            self._emit(LiveEvent("transcript_in", text=str(_get(heard, "text"))))
        if isinstance(heard, Mapping) and _get(heard, "finished"):
            self._end_in()
        turn = _get(content, "modelTurn")
        if isinstance(turn, Mapping):
            self._context_blocked = True
            for part in _get(turn, "parts") or []:
                if not isinstance(part, Mapping) or _get(part, "thought"):
                    continue  # thoughts are not speech
                blob = _get(part, "inlineData")
                if isinstance(blob, Mapping) and _get(blob, "data"):
                    mime = str(_get(blob, "mimeType") or "audio/pcm")
                    if mime.startswith("audio/"):
                        try:
                            pcm = base64.b64decode(str(_get(blob, "data")))
                        except (binascii.Error, ValueError):
                            log.debug("gemini live: ignored undecodable audio")
                            continue
                        self._end_in()
                        self._emit(LiveEvent("audio", audio=pcm))
                text = _get(part, "text")
                # Once the service has sent a transcription of Voxling's speech, a text part
                # would be the same words a second time, so captions would stutter.
                if isinstance(text, str) and text and not self._spoken_text:
                    self._end_in()
                    self._out_open = True
                    self._emit(LiveEvent("transcript_out", text=text))
        said = _get(content, "outputTranscription")
        if isinstance(said, Mapping) and _get(said, "text"):
            self._context_blocked = True
            self._spoken_text = True
            self._end_in()
            self._out_open = True
            self._emit(LiveEvent("transcript_out", text=str(_get(said, "text"))))
        if _get(content, "interrupted"):
            self._end_out()
            self._emit(LiveEvent("interrupted"))
        if _get(content, "turnComplete"):
            self._end_in()
            self._end_out()
            status = str(_get(content, "interactionStatus") or "").upper()
            self._context_blocked = status == "IN_PROGRESS"
            if not self._context_blocked:
                self._emit(LiveEvent("turn_complete"))
                self._kick()  # a quiet screen update can now be written

    def _end_in(self) -> None:
        if self._in_open:
            self._in_open = False
            line, self._in_text = " ".join(self._in_text.split()), ""
            if line:
                self._history.append(("User", line))
            self._emit(LiveEvent("transcript_in", final=True))

    def _end_out(self) -> None:
        if self._out_open:
            self._out_open = False
            line, self._out_text = " ".join(self._out_text.split()), ""
            if line and not self._out_unheard:
                self._history.append(("Voxling", line))
            self._out_unheard = False
            self._emit(LiveEvent("transcript_out", final=True))

    # -- reconnecting and ending

    async def _reconnect(self) -> bool:
        """Restore the connection with the stored handle, or failing that with a fresh session.
        False: gave up (``error`` and ``closed`` sent)."""
        self._state = "reconnecting"
        self._go_away_at = None
        self._voice_active = False
        self._drop_media()
        self._end_in()
        self._end_out()
        self._emit(LiveEvent("reconnecting"))
        old, self._ws = self._ws, None
        await self._drop(old)  # a clean close (1000) when the socket is still up, so Google lets the session go
        started = self._clock()
        failures = 0
        if self._start_fresh:
            self._start_fresh, self._handle = False, ""
        while not self._closing:
            left = self.RECONNECT_BUDGET - (self._clock() - started)
            try:
                if self._handle:
                    ws, fresh = await self._resume_or_fresh(left)
                else:
                    ws, fresh = await self._open(resume=False, timeout=left), True
            except ProviderError as err:
                kind = getattr(err, "kind", "")
                if kind not in _RECONNECTABLE:
                    await self._finish(err)
                    return False
                failures += 1
                if failures >= self.MAX_FAILURES or self._clock() - started >= self.RECONNECT_BUDGET:
                    log.warning("gemini live: gave up reconnecting after %d tries", failures)
                    await self._finish(_lost())
                    return False
                await self._sleep(self.BACKOFF[min(failures - 1, len(self.BACKOFF) - 1)])
                continue
            if self._closing:
                await self._drop(ws)
                return False
            self._ws = ws
            self._resumable = False
            if fresh:
                self._handle = ""  # the old session is gone: a handle of the new one comes with its first turn
                self._start_over()
            self.reconnects += 1
            log.info("gemini live: connection restored after %.1f s (%s; reconnect %d)",
                     self._clock() - started, "fresh session" if fresh else "resumed", self.reconnects)
            self._send_away()
            self._state = "open"
            self._emit(LiveEvent("ready", fresh=fresh))
            self._kick()  # flush typed text and tool results that waited
            return True
        return False

    async def _resume_or_fresh(self, left: float) -> tuple[Any, bool]:
        """The socket of the restored conversation and whether it is a fresh session. The session is resumed; a resume
        Google refuses (it still holds the old connection, or no longer knows the session) goes to a fresh session at
        once, and one that has not answered after ``RESUME_HEDGE_S`` gets a fresh session started beside it. The resumed
        session knows everything and a fresh one only a summary, so a fresh session that is ready first still waits
        ``RESUME_GRACE_S`` for a resume that has not been refused. When the fresh session beside it fails and the resume
        is then refused, one more fresh session is tried. With a Voxling key both would count in the person's month, so
        there a resume gets ``RESUME_ALONE_S``, is closed, and only then a fresh session starts. The session restores what a fresh one needs (``_start_over``).
        Raises ``ProviderError`` when neither could be opened."""
        began = self._clock()
        opened: list[asyncio.Future[Any]] = []

        def start(*, resuming: bool) -> "asyncio.Future[Any]":
            timeout = left if resuming else max(0.1, left - (self._clock() - began))
            task: asyncio.Future[Any] = asyncio.ensure_future(self._open(resume=resuming, timeout=timeout))
            opened.append(task)
            return task

        def good(task: "asyncio.Future[Any] | None") -> bool:
            return task is not None and task.done() and not task.cancelled() and task.exception() is None

        def failed(task: "asyncio.Future[Any] | None") -> bool:
            return task is not None and task.done() and not good(task)

        resume = start(resuming=True)
        fresh: asyncio.Future[Any] | None = None
        fresh_tries = 0
        ready_at: float | None = None  # when a fresh session was set up while the resume had not answered
        winner: asyncio.Future[Any] | None = None
        try:
            alone = service.is_voxling_key(self._key)
            await asyncio.wait({resume}, timeout=self.RESUME_ALONE_S if alone else self.RESUME_HEDGE_S)
            if alone and not resume.done():
                log.info("gemini live: the resume has not answered after %.1f s; it is closed, and a fresh session starts",
                         self.RESUME_ALONE_S)
                resume.cancel()
                await asyncio.wait({resume})
                fresh = start(resuming=False)
                ws = await fresh
                winner = fresh
                return ws, True
            if not resume.done():
                log.info("gemini live: the resume has not answered after %.1f s; a fresh session starts beside it",
                         self.RESUME_HEDGE_S)
                fresh, fresh_tries = start(resuming=False), 1
            while True:
                if good(resume):
                    winner = resume
                    return resume.result(), False
                if failed(resume):
                    if good(fresh):
                        winner = fresh
                        return fresh.result(), True  # type: ignore[union-attr]
                    err = resume.exception() if not resume.cancelled() else _lost()
                    kind = getattr(err, "kind", "")
                    refused = isinstance(err, ProviderError) and kind in ("expired", "handle", "busy")
                    if fresh is None or failed(fresh):
                        if not refused or fresh_tries >= 2:
                            other = fresh.exception() if fresh is not None and not fresh.cancelled() else None
                            raise other or err  # type: ignore[misc]
                        # Google no longer knows the old session, or still holds its connection: a fresh one now,
                        # rather than wait for Google to notice (the waits used to add up to 15 s). Also when the
                        # fresh session started beside the resume has failed meanwhile: one more.
                        log.warning("gemini live: could not resume the session (%s); starting a fresh one", kind)
                        fresh, fresh_tries = start(resuming=False), fresh_tries + 1
                elif good(fresh):
                    # Ready first, but the resume has not been refused: it gets a moment more (a resume that takes
                    # 2 s is still the whole conversation; a fresh session is a summary of it).
                    now = self._clock()
                    ready_at = now if ready_at is None else ready_at
                    if now - ready_at >= self.RESUME_GRACE_S:
                        log.info("gemini live: the resume has not answered %.1f s after the fresh session was ready; "
                                 "the fresh session is used", self.RESUME_GRACE_S)
                        winner = fresh
                        return fresh.result(), True  # type: ignore[union-attr]
                    await asyncio.wait({resume}, timeout=max(0.01, self.RESUME_GRACE_S - (now - ready_at)))
                    continue
                waiting = {t for t in (resume, fresh) if t is not None and not t.done()}
                if waiting:
                    await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in opened:
                if t is winner:
                    continue
                if not t.done():
                    t.cancel()
                t.add_done_callback(self._close_loser)

    def _close_loser(self, task: "asyncio.Future[Any]") -> None:
        """The connection that was not used: closed, and its failure is nobody's."""
        if task.cancelled() or task.exception() is not None:
            return
        try:
            asyncio.ensure_future(self._drop(task.result()))
        except RuntimeError:  # the loop is gone
            pass

    def _start_over(self) -> None:
        """A fresh session knows nothing of the old one: no open turn, no tool calls. Waiting results of
        the old calls become notes, and a note of what was said goes first."""
        self.fresh_sessions += 1
        self._context_blocked = False
        self._old_calls |= self._calls_here
        self._calls_here.clear()
        self._answered_here.clear()
        keep: list[_Out] = []
        for item in self._out:
            if item.kind == "tool":
                try:
                    reply = json.loads(item.text)["toolResponse"]["functionResponses"][0]
                except (ValueError, KeyError, IndexError, TypeError):
                    continue
                self._old_calls.discard(str(reply.get("id") or ""))
                note = self._old_result_note(str(reply.get("name") or "a"), reply.get("response"))
                keep.append(_Out("text", _dumps({"realtimeInput": {"text": note}})))
            else:
                keep.append(item)
        self._out.clear()
        self._out.extend(keep)
        note = self.summary_note()
        try:
            extra = (self.restore_note() if self.restore_note is not None else "") or ""
        except Exception:  # noqa: BLE001 - the note is a help, never a reason to fail the reconnect
            log.warning("gemini live: the restore note failed", exc_info=True)
            extra = ""
        note = "\n".join(part for part in (note, extra) if part)
        if note:
            message = {"clientContent": {"turns": [{"role": "user", "parts": [{"text": note}]}], "turnComplete": False}}
            self._out.appendleft(_Out("note", _dumps(message)))

    async def _finish(self, err: ProviderError | None) -> None:
        """End for good from inside: ``error`` (if any), then ``closed``."""
        if err is not None:
            service.plain(self._key, err)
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
        elif ev.kind == "transcript_in" and not ev.final:
            self._in_text += ev.text
        elif ev.kind == "transcript_out" and not ev.final:
            self._out_text += ev.text
        self._events.put_nowait(ev)


def _close_info(exc: BaseException) -> tuple[int | None, str]:
    rcvd = getattr(exc, "rcvd", None)
    if rcvd is not None:
        return getattr(rcvd, "code", None), str(getattr(rcvd, "reason", "") or "")
    return 1006, ""


# --------------------------------------------------------------------------- factory


def make_live_backend(settings: Any, secrets: Any) -> GeminiLiveBackend:
    """The live backend for the user's settings. Raises ``ProviderError`` when no key is saved."""
    key = read_key(secrets, "gemini")
    if not key:
        raise ProviderError(N_("No Google (Gemini) key is saved."), status=401,
                            hint=N_("Open Settings > Your key and paste your Gemini key."))
    overrides = getattr(settings, "base_urls", None) or {}
    return GeminiLiveBackend(
        getattr(settings, "live_model", "") or DEFAULT_MODEL,
        api_key=key,
        base_url=(overrides.get("gemini") or "").strip(),
        voice=getattr(settings, "live_voice", "") or "",
        language=getattr(settings, "language", "") or "",
        start_sensitivity="LOW",  # background sound is not speech (both noise settings)
        silence_ms=800 if getattr(settings, "live_noise_filter", "standard") == "strong" else 650,
        web_search=bool(getattr(settings, "live_web_search", True)),
    )
