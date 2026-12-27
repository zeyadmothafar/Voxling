"""Shared plumbing for the model adapters.

Everything here is vendor-neutral: secret scrubbing, error mapping, a robust
server-sent-events reader, pooled HTTP clients, the cleartext rule, message
normalisation and the retry wrapper every ``httpx`` adapter streams through.

Rules this module keeps for all adapters:

- Keys travel only in request headers. They are never put in a URL, a log
  line or an exception, and every error message is scrubbed before it leaves.
- One retry, and only before any text reached the caller: connection errors,
  429 and 5xx. A stream that already produced text is never replayed, because
  the caller has already acted on it.
- Closing the generator (or cancelling the task) closes the HTTP response at
  once, which is what cuts the request when the user presses Stop.
"""
from __future__ import annotations

import asyncio
import sys
import base64
import codecs
import ipaddress
import json
import logging
import os
import re
import threading
import weakref
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Iterable, Mapping, Sequence
from urllib.parse import quote, urlsplit

import httpx

from ...core import service
from ...core.redact import json_for_model
from ...core.text import N_, fmt, join, marked
from ...core.types import ChatMessage, ProviderError, Usage

log = logging.getLogger("voxling.providers")

USER_AGENT = "voxling/0.1"

# --------------------------------------------------------------------------- secrets

# Keys are remembered from worker threads (key checks, voice) while others scrub:
# a lock, and scrub works on a snapshot, so a set never changes under an iteration.
_SECRETS_LOCK = threading.Lock()
_SECRETS: set[str] = set()
_SECRETS_ORDERED: tuple[str, ...] = ()  # longest first
MIN_SECRET_LEN = 8  # as core.redact: a shorter value is no key and would scrub ordinary words


def remember_secret(value: str | None) -> None:
    """Register a key so it is removed from any later error text."""
    global _SECRETS_ORDERED
    if not isinstance(value, str):
        return
    value = value.strip()
    if len(value) < MIN_SECRET_LEN:
        return
    with _SECRETS_LOCK:
        if value not in _SECRETS:
            _SECRETS.add(value)
            _SECRETS_ORDERED = tuple(sorted(_SECRETS, key=len, reverse=True))
    try:  # owned by another module; may not exist yet
        from ...core import redact

        redact.remember_secret(value)
    except Exception:
        pass


def scrub(text: object) -> str:
    """Remove every known key from ``text`` (text without one comes back as it was,
    so a marked message stays translatable)."""
    out = str(text)
    with _SECRETS_LOCK:
        secrets = _SECRETS_ORDERED
    for secret in secrets:
        if secret in out:
            out = out.replace(secret, "[key]")
    try:
        from ...core import redact

        out = redact.scrub(out)
    except Exception:
        pass
    return text if isinstance(text, str) and out == text else out


def read_key(secrets: Any, name: str | None, override: str = "") -> str:
    """The key for ``name`` ("" when there is none). Always remembered for scrubbing."""
    key = (override or "").strip()
    if not key and name and secrets is not None:
        try:
            key = (secrets.get(name) or "").strip()
        except Exception:
            log.warning("could not read the saved key for %s", name)
            key = ""
    remember_secret(key)
    if name not in ("gemini", service.KEY_NAME) and service.is_voxling_key(key):
        return ""  # a Voxling key saved or typed as another service's: it is not sent there ("gemini": base() decides)
    return key


# --------------------------------------------------------------------------- errors

HINT_KEY = N_("The key was rejected. Check it in Settings > Your key.")  # tr: hint under an error from a model provider
HINT_RATE = N_("Rate limited or out of credit. Wait a moment, or check your plan and billing with the provider.")  # tr: hint under an error from a model provider
HINT_CREDIT = N_("The account is out of credit. Check billing with the provider.")  # tr: hint under an error from a model provider
HINT_NETWORK = N_("No connection. Check your internet connection and try again.")  # tr: hint under an error from a model provider
HINT_TIMEOUT = N_("The answer took too long. Try again, or pick a faster model in Settings > Your key.")  # tr: hint under an error from a model provider
HINT_SERVER = N_("The provider is having trouble. Try again in a moment.")  # tr: hint under an error from a model provider
HINT_REQUEST = N_("The provider did not accept the request. Try another model in Settings > Your key.")  # tr: hint under an error from a model provider
HINT_TOO_LARGE = N_("The request was too large. Lower the screenshot size in Settings and try again.")  # tr: hint under an error from a model provider
HINT_ROOM = N_("Allow a longer reply in Settings > Advanced, or set “How carefully it thinks” to Quick in Settings > Your key.")  # tr: hint under an error from a model provider
HINT_BLOCKED = N_("Rephrase the request, or pick another model in Settings > Your key.")  # tr: hint under an error from a model provider


def hint_model(model: str) -> str:
    return fmt('The model "{model}" is not available to this key. Pick another model in Settings > Your key.',  # tr: hint under an error; {model} is a model id
               model=model)


def _clip(text: str, limit: int = 240) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def error_detail(body: bytes | str | Mapping[str, Any] | Sequence[Any] | None) -> tuple[str, str]:
    """Pull (message, code) out of a provider's error body, whatever its shape."""
    data: Any = body
    if isinstance(body, (bytes, bytearray)):
        try:
            data = bytes(body).decode("utf-8", "replace")
        except Exception:
            return "", ""
    if isinstance(data, str):
        text = data.strip()
        if not text:
            return "", ""
        try:
            data = json.loads(text)
        except ValueError:
            # Not JSON (an HTML gateway page, a plain sentence): keep it short.
            return ("" if text.startswith("<") else _clip(text)), ""
    if isinstance(data, list):  # Gemini wraps stream errors in an array
        data = data[0] if data else {}
    if not isinstance(data, Mapping):
        return "", ""
    err = data.get("error", data)
    if isinstance(err, str):
        return _clip(err), ""
    if isinstance(err, Mapping):
        message = err.get("message") or err.get("detail") or err.get("msg") or ""
        code = err.get("code") or err.get("type") or err.get("status") or ""
        if isinstance(message, (dict, list)):
            message = json.dumps(message)[:240]
        return _clip(str(message)), str(code)
    return "", ""


def make_error(
    message: str,
    *,
    status: int | None = None,
    retryable: bool = False,
    hint: str = "",
    detail: str = "",
    code: str = "",
    kind: str = "",
    retry_after: float | None = None,
) -> ProviderError:
    """A scrubbed ProviderError carrying a few extra fields the adapters use."""
    err = ProviderError(scrub(message), retryable=retryable, status=status, hint=scrub(hint))
    err.detail = scrub(detail)  # type: ignore[attr-defined]  # the provider's own words
    err.code = code  # type: ignore[attr-defined]
    err.kind = kind  # type: ignore[attr-defined]  # connect | timeout | stream | ""
    err.retry_after = retry_after  # type: ignore[attr-defined]
    return err


def _retry_after(headers: Mapping[str, str] | None) -> float | None:
    if not headers:
        return None
    raw = headers.get("retry-after") or headers.get("Retry-After")
    try:
        return max(0.0, float(raw)) if raw else None
    except (TypeError, ValueError):
        return None


def error_from_status(
    label: str,
    status: int,
    body: bytes | str | Mapping[str, Any] | None = None,
    *,
    model: str = "",
    headers: Mapping[str, str] | None = None,
) -> ProviderError:
    """Map an HTTP error to a ProviderError with a plain hint."""
    from ...core import service

    ours = service.problem(body, status)
    if ours is not None:
        return ours
    detail, code = error_detail(body)
    common = {"status": status, "detail": detail, "code": code, "retry_after": _retry_after(headers)}
    if status in (401, 403):
        message = (fmt("{service} rejected the key ({detail}).", service=label, detail=detail) if detail  # tr: an error from a model provider, shown in a notice
                   else fmt("{service} rejected the key.", service=label))  # tr: an error from a model provider, shown in a notice
        return make_error(message, hint=HINT_KEY, **common)
    if status == 404:
        message = (fmt('{service} does not have the model "{model}".', service=label, model=model) if model  # tr: an error from a model provider, shown in a notice
                   else fmt("{service} does not have that model.", service=label))  # tr: an error from a model provider, shown in a notice
        return make_error(message, hint=hint_model(model) if model else HINT_REQUEST, **common)
    if status == 402 or code in ("insufficient_quota", "billing_error", "enforced_spend_limit_reached"):
        return make_error(fmt("{service} says the account is out of credit.", service=label), hint=HINT_CREDIT, **common)
    if status == 429:
        return make_error(
            fmt("{service} is rate limiting requests, or the account is out of credit.", service=label),
            retryable=True, hint=HINT_RATE, **common,
        )
    if status == 413:
        return make_error(fmt("The request was too large for {service}.", service=label), hint=HINT_TOO_LARGE, **common)
    if status in (408, 504):
        return make_error(fmt("{service} timed out.", service=label), retryable=True, hint=HINT_TIMEOUT, kind="timeout",
                          **common)
    if status >= 500:
        return make_error(fmt("{service} is having trouble right now ({status}).", service=label, status=status),
                          retryable=True, hint=HINT_SERVER, **common)
    message = (fmt("{service} did not accept the request ({detail}).", service=label, detail=detail) if detail  # tr: an error from a model provider, shown in a notice
               else fmt("{service} did not accept the request ({status}).", service=label, status=status))  # tr: an error from a model provider, shown in a notice
    return make_error(message, hint=HINT_REQUEST, **common)


def error_from_exception(label: str, exc: BaseException, *, base_url: str = "", local: bool = False) -> ProviderError:
    """Map a transport failure to a ProviderError. Never includes the exception text."""
    where = _display_url(base_url)
    if local:
        start = fmt("Start {service} and check that it is listening at {address}.", service=label, address=where)  # tr: hint under an error; {service} is a program on this PC, such as Ollama; {address} a web address
    if isinstance(exc, httpx.ConnectTimeout):
        hint = start if local else HINT_NETWORK
        return make_error(fmt("Could not reach {service} in time.", service=label), retryable=True, hint=hint, kind="connect")
    if isinstance(exc, httpx.TimeoutException):
        return make_error(fmt("{service} took too long to answer.", service=label), retryable=True, hint=HINT_TIMEOUT,
                          kind="timeout")
    if isinstance(exc, (httpx.ConnectError, httpx.UnsupportedProtocol)):
        hint = start if local else HINT_NETWORK
        return make_error(fmt("Could not reach {service}.", service=label), retryable=True, hint=hint, kind="connect")
    if isinstance(exc, httpx.TransportError):
        return make_error(fmt("The connection to {service} dropped.", service=label), retryable=True, hint=HINT_NETWORK,
                          kind="stream")
    if isinstance(exc, httpx.HTTPError):
        return make_error(fmt("The connection to {service} failed.", service=label), retryable=True, hint=HINT_NETWORK,
                          kind="stream")
    return make_error(fmt("{service} failed unexpectedly ({error}).", service=label, error=type(exc).__name__),
                      hint=N_("Try again."))


def describe(err: ProviderError) -> str:
    """One sentence for ``check()``: what happened plus what to do."""
    text = str(err).strip()
    hint = (getattr(err, "hint", "") or "").strip()
    if hint and hint not in text:
        english = f"{text.rstrip('.')}. {hint}" if text else hint
        both = join(text, hint)  # the same two sentences, each translated on its own
        text = both if both == english else english
    return scrub(text)


# --------------------------------------------------------------------------- cleartext rule


def _display_url(url: str) -> str:
    """The URL without credentials, query or fragment: safe to show."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return marked(N_("that address"))  # tr: stands in for a web address inside a sentence
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{host}{port}{parts.path}".rstrip("/") if host else marked(N_("that address"))


def is_loopback(host: str | None) -> bool:
    if not host:
        return False
    host = host.strip("[]").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_base_url(label: str, url: str, *, explicit: bool) -> str:
    """Validate a base URL and return it without a trailing slash.

    Plain ``http://`` is fine for this computer. To any other machine it is
    refused, because screenshots and the key would travel unencrypted, unless
    the user set that address themselves *and* ``VOXLING_ALLOW_CLEARTEXT=1``.
    """
    url = (url or "").strip()
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        parts, host = None, None
    if parts is None or parts.scheme not in ("http", "https") or not host:
        raise make_error(
            fmt("The address for {service} is not a web address.", service=marked(label)),
            hint=N_("Set it in Settings > Your key, for example https://example.com/v1."),
        )
    if parts.username or parts.password:
        raise make_error(
            fmt("The address for {service} contains a user name or password.", service=marked(label)),
            hint=N_("Remove them from the address and save the key in Settings > Your key instead."),
        )
    if parts.scheme == "http" and not is_loopback(host):
        # VAYKE_ALLOW_CLEARTEXT: the same switch under the app's old name, still read
        allowed = explicit and "1" in (os.environ.get("VOXLING_ALLOW_CLEARTEXT"), os.environ.get("VAYKE_ALLOW_CLEARTEXT"))
        if not allowed:
            raise make_error(
                fmt("Voxling will not use {address}: it is plain http to another machine, "
                    "so your screenshots and key would travel unencrypted.", address=_display_url(url)),  # tr: {address} is a web address
                hint=N_("Use an https:// address. If you trust this network, set the address in "
                        "Settings > Your key and start Voxling with VOXLING_ALLOW_CLEARTEXT=1."),
            )
        log.warning("using cleartext http for %s because VOXLING_ALLOW_CLEARTEXT=1", label)
    return url.rstrip("/")


# A model id goes into a URL path (Gemini, OpenAI's model probe, Cloudflare):
# letters, digits and . _ - : @ + only, so a typed name cannot reach another
# path ("../") or add a query ("?", "#").
_MODEL_ID = re.compile(r"[A-Za-z0-9._:@+\-]+")


def model_path(label: str, model: str, *, slashes: bool = False) -> str:
    """``model`` made safe as part of a URL path. ``slashes``: "/" may separate
    parts (Cloudflare's ``@cf/vendor/model``), but no part may be "." or "..".
    Raises ProviderError for anything else."""
    parts = model.split("/") if slashes else [model]
    if not model or not all(p and p not in (".", "..") and _MODEL_ID.fullmatch(p) for p in parts):
        raise make_error(fmt('{service} does not have the model "{model}".', service=label, model=scrub(model)[:80]),
                         hint=hint_model(scrub(model)[:80]))
    return "/".join(quote(p, safe=":@+") for p in parts)


def base_url_for(vendor: str, label: str, settings: Any, default: str) -> str:
    """The base URL for a vendor: the user's override if set, else the default."""
    overrides = getattr(settings, "base_urls", None) or {}
    override = (overrides.get(vendor) or "").strip()
    return check_base_url(label, override or default, explicit=bool(override))


# --------------------------------------------------------------------------- SSE


@dataclass(frozen=True)
class SSEEvent:
    event: str
    data: str


class SSEDecoder:
    """Incremental server-sent-events parser.

    Copes with what real servers send: events split at any byte (including
    inside a UTF-8 character or between CR and LF), ``\\n``, ``\\r\\n`` or
    ``\\r`` line endings, several ``data:`` lines per event, ``data:`` with or
    without the space, comment and keep-alive lines, and a last event with no
    trailing blank line.
    """

    def __init__(self) -> None:
        self._utf8 = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._buf = ""
        self._event = ""
        self._data: list[str] = []

    def feed(self, chunk: bytes) -> list[SSEEvent]:
        self._buf += self._utf8.decode(chunk)
        out: list[SSEEvent] = []
        while True:
            line, rest = self._take_line()
            if line is None:
                break
            self._buf = rest
            ev = self._line(line)
            if ev is not None:
                out.append(ev)
        return out

    def flush(self) -> list[SSEEvent]:
        """End of stream: dispatch whatever is pending."""
        self._buf += self._utf8.decode(b"", final=True)
        out: list[SSEEvent] = []
        if self._buf:
            line, self._buf = self._buf.rstrip("\r"), ""
            ev = self._line(line)
            if ev is not None:
                out.append(ev)
        ev = self._dispatch()
        if ev is not None:
            out.append(ev)
        return out

    def _take_line(self) -> tuple[str | None, str]:
        buf = self._buf
        for i, ch in enumerate(buf):
            if ch == "\n":
                return buf[:i], buf[i + 1 :]
            if ch == "\r":
                if i + 1 == len(buf):
                    return None, buf  # might be the first half of \r\n: wait
                return buf[:i], buf[i + 2 :] if buf[i + 1] == "\n" else buf[i + 1 :]
        return None, buf

    def _line(self, line: str) -> SSEEvent | None:
        if line == "":
            return self._dispatch()
        if line.startswith(":"):
            return None  # comment / keep-alive
        name, sep, value = line.partition(":")
        if sep and value.startswith(" "):
            value = value[1:]
        if name == "data":
            self._data.append(value)
        elif name == "event":
            self._event = value
        return None  # id, retry and unknown fields are ignored

    def _dispatch(self) -> SSEEvent | None:
        if not self._data and not self._event:
            return None
        ev = SSEEvent(self._event or "message", "\n".join(self._data))
        self._event, self._data = "", []
        return ev if ev.data or ev.event != "message" else None


async def iter_sse(chunks: AsyncIterator[bytes], on_done: Callable[[], None] | None = None) -> AsyncIterator[SSEEvent]:
    """Events from a byte stream. Stops at ``[DONE]`` (and calls ``on_done``, so a
    caller can tell a finished stream from one whose connection dropped)."""
    decoder = SSEDecoder()
    async for chunk in chunks:
        for ev in decoder.feed(chunk):
            if ev.data.strip() == "[DONE]":
                if on_done is not None:
                    on_done()
                return
            yield ev
    for ev in decoder.flush():
        if ev.data.strip() == "[DONE]":
            if on_done is not None:
                on_done()
            return
        yield ev


def loads(data: str) -> Any:
    """JSON from an SSE data field; ``None`` for anything that is not JSON."""
    try:
        return json.loads(data)
    except ValueError:
        return None


# --------------------------------------------------------------------------- HTTP clients

TIMEOUT = httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)
LIST_TIMEOUT = httpx.Timeout(connect=5.0, read=10.0, write=10.0, pool=5.0)
LIMITS = httpx.Limits(max_connections=8, max_keepalive_connections=4, keepalive_expiry=60.0)

# One pooled client per (event loop, base URL), so a new task reuses the warm
# TLS connection of the previous one. httpx clients belong to the loop that
# first used them, hence the outer key.
_POOL: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, httpx.AsyncClient]]" = (
    weakref.WeakKeyDictionary()
)


def _http2_available() -> bool:
    try:
        import h2  # noqa: F401

        return True
    except Exception:
        return False


def new_client(*, transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    from ...core.private import httpx_guard

    return httpx.AsyncClient(
        timeout=TIMEOUT,
        limits=LIMITS,
        http2=transport is None and _http2_available(),
        transport=transport,
        follow_redirects=False,  # never carry a key to another host
        headers={"user-agent": USER_AGENT},
        event_hooks={"request": [httpx_guard]},  # private and on this PC only: no online service
    )


def shared_client(base_url: str) -> httpx.AsyncClient:
    """The pooled client for ``base_url`` on the running event loop."""
    loop = asyncio.get_running_loop()
    clients = _POOL.setdefault(loop, {})
    client = clients.get(base_url)
    if client is None or client.is_closed:
        client = clients[base_url] = new_client()
    return client


async def close_shared_clients() -> None:
    """Close every pooled HTTP client of the running loop (call at shutdown)."""
    loop = asyncio.get_running_loop()
    clients = _POOL.pop(loop, {})
    for client in clients.values():
        try:
            await client.aclose()
        except Exception:
            pass
    # Only if Claude was used: importing its SDK just to close nothing takes seconds.
    anthropic_provider = sys.modules.get(__package__ + ".anthropic_provider")
    if anthropic_provider is not None:
        try:
            await anthropic_provider.close_shared_clients()
        except Exception:
            pass


# --------------------------------------------------------------------------- messages


def b64(image: bytes) -> str:
    return base64.standard_b64encode(image).decode("ascii")


def data_url(image: bytes) -> str:
    return "data:image/jpeg;base64," + b64(image)


@dataclass
class Prepared:
    """A conversation normalised for any chat API."""

    system: str = ""
    turns: list[ChatMessage] = field(default_factory=list)  # starts and ends with a user turn


def prepare(messages: Sequence[ChatMessage], *, max_images: int | None = None) -> Prepared:
    """Normalise a conversation.

    Leading system messages become the system prompt. A system message later
    in the conversation is folded into the user turn as a reminder block.
    Empty messages are dropped, consecutive same-role messages are merged, and
    the result always starts and ends with a user turn (several APIs reject
    anything else). ``max_images`` keeps only the newest N images.
    """
    system: list[str] = []
    turns: list[ChatMessage] = []
    leading = True
    for m in messages:
        text = m.text or ""
        if m.role == "system":
            if leading:
                if text.strip():
                    system.append(text)
                continue
            role, text, images = "user", f"<system-reminder>\n{text}\n</system-reminder>", []
        else:
            leading = False
            role = "assistant" if m.role == "assistant" else "user"
            images = list(m.images) if role == "user" else []
        if not text.strip() and not images:
            continue
        if turns and turns[-1].role == role:
            last = turns[-1]
            last.text = f"{last.text}\n\n{text}" if last.text and text else (last.text or text)
            last.images.extend(images)
        else:
            turns.append(ChatMessage(role=role, text=text, images=images))  # type: ignore[arg-type]
    if not turns:
        raise make_error(N_("There is nothing to send."), hint=N_("Type or say a request first."))
    if turns[0].role != "user":
        turns.insert(0, ChatMessage(role="user", text="Continue."))
    if turns[-1].role != "user":
        turns.append(ChatMessage(role="user", text="Continue."))
    if max_images is not None:
        budget = max(0, max_images)
        for turn in reversed(turns):
            if len(turn.images) > budget:
                turn.images = turn.images[len(turn.images) - budget :] if budget else []
            budget -= len(turn.images)
    return Prepared(system="\n\n".join(system), turns=turns)


# --------------------------------------------------------------------------- effort

EFFORT_SCALE: tuple[str, ...] = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def nearest_effort(effort: str, allowed: Iterable[str] | None) -> str | None:
    """The allowed level closest to ``effort`` (the lower one on a tie)."""
    levels = [e for e in EFFORT_SCALE if e in set(allowed or ())]
    if not levels:
        return None
    want = EFFORT_SCALE.index(effort) if effort in EFFORT_SCALE else EFFORT_SCALE.index("low")
    return min(levels, key=lambda e: (abs(EFFORT_SCALE.index(e) - want), EFFORT_SCALE.index(e)))


_HEADROOM = {"none": 0, "minimal": 512, "low": 2048, "medium": 8192, "high": 16384, "xhigh": 32768, "max": 64000}


def thinking_headroom(effort: str | None) -> int:
    """Extra output tokens to allow for a model's hidden reasoning.

    Reasoning models count their thinking against the output limit, so a
    limit sized for a few command lines can be used up before any text is
    written. Adapters add this on top of the caller's ``max_tokens``, which
    therefore keeps meaning "room for the visible reply". It is only a
    ceiling: nothing is spent unless the model actually uses it.
    """
    return _HEADROOM.get(effort or "", 2048)


def norm_stop(reason: str | None) -> str:
    """Vendor stop reasons -> end | length | refusal | filter | error | other."""
    r = (reason or "").lower()
    if r in ("stop", "end_turn", "stop_sequence", "completed", "eos", "end"):
        return "end"
    if r in ("length", "max_tokens", "max_output_tokens", "incomplete"):
        return "length"
    if r in ("refusal",):
        return "refusal"
    if r in ("content_filter", "safety", "prohibited_content", "blocklist", "recitation", "spii", "image_safety"):
        return "filter"
    if r in ("error",):
        return "error"
    return r or ""


# Request quirks learned from a provider's 400 answers, remembered for the
# life of the process so only the first request to a model pays for them.
_QUIRKS: dict[tuple[str, str], set[str]] = {}


def quirks(base_url: str, model: str) -> set[str]:
    return _QUIRKS.setdefault((base_url, model), set())


# --------------------------------------------------------------------------- the httpx adapter base


class HttpProvider:
    """Base for the thin ``httpx`` streaming adapters."""

    coordinate_space = "pixels"
    max_images: int | None = None
    key_header = "authorization"  # or "x-goog-api-key"

    def __init__(
        self,
        vendor: str,
        model: str,
        *,
        base_url: str,
        key: str = "",
        label: str = "",
        local: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.vendor = vendor
        self.model = model
        self.name = f"{vendor}:{model}"
        self.label = label or vendor
        self.base_url = base_url.rstrip("/")
        self.local = local
        self.last_usage = Usage()
        self.last_stop_reason = ""  # end | length | refusal | filter | "" (not finished)
        self._key = key
        remember_secret(key)
        self._transport = transport
        self._own: httpx.AsyncClient | None = None

    # -- plumbing

    def _client(self) -> httpx.AsyncClient:
        if self._transport is not None:
            if self._own is None or self._own.is_closed:
                self._own = new_client(transport=self._transport)
            return self._own
        return shared_client(self.base_url)

    def _headers(self) -> dict[str, str]:
        headers = {"content-type": "application/json", "accept": "text/event-stream"}
        if self._key:
            if self.key_header == "authorization":
                headers["authorization"] = f"Bearer {self._key}"
            else:
                headers[self.key_header] = self._key
        return headers

    def _status_error(self, status: int, body: bytes, headers: Mapping[str, str]) -> ProviderError:
        return error_from_status(self.label, status, body, model=self.model, headers=headers)

    def _net_error(self, exc: BaseException) -> ProviderError:
        return error_from_exception(self.label, exc, base_url=self.base_url, local=self.local)

    @asynccontextmanager
    async def _open(self, url: str, body: Mapping[str, Any]) -> AsyncIterator[httpx.Response]:
        """POST a JSON body and hand back the streaming response (2xx only)."""
        payload = json_for_model(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        try:
            async with self._client().stream("POST", url, content=payload, headers=self._headers()) as resp:
                if resp.status_code >= 400:
                    raw = await resp.aread()
                    raise self._status_error(resp.status_code, raw, resp.headers)
                yield resp
        except httpx.HTTPError as exc:
            raise self._net_error(exc) from None

    async def _get_json(self, url: str, *, timeout: httpx.Timeout | None = None) -> Any:
        headers = self._headers()
        headers["accept"] = "application/json"
        try:
            resp = await self._client().get(url, headers=headers, timeout=timeout or LIST_TIMEOUT)
        except httpx.HTTPError as exc:
            raise self._net_error(exc) from None
        if resp.status_code >= 400:
            raise self._status_error(resp.status_code, resp.content, resp.headers)
        try:
            return resp.json()
        except ValueError:
            raise make_error(fmt("{service} sent an answer Voxling could not read.", service=self.label), hint=HINT_SERVER) from None

    # -- the public surface

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 1200,
        effort: str = "low",
    ) -> AsyncIterator[str]:
        self.last_usage = Usage()
        self.last_stop_reason = ""
        prepared = prepare(messages, max_images=self.max_images)
        transient_left, adapt_left = 1, 4
        try:
            while True:
                yielded = False
                inner = self._stream_once(prepared, max_tokens, effort)
                try:
                    async for delta in inner:
                        if delta:
                            yielded = True
                            yield delta
                    return
                except ProviderError as err:
                    if yielded:
                        service.plain(self._key, err)
                        raise  # the caller already acted on the text: never replay
                    if adapt_left > 0 and self._adapt(err):
                        adapt_left -= 1
                        continue
                    if transient_left > 0 and is_transient(err) and service.may_send_again(self._key, err):
                        transient_left -= 1
                        await asyncio.sleep(retry_delay(err))
                        continue
                    service.plain(self._key, err)
                    raise
                finally:
                    await inner.aclose()  # closes the HTTP response now, not at GC time
        finally:
            from ..prices import book_call

            book_call(self)  # what the call cost goes into the spending ledger, once per request

    def _stream_once(self, prepared: Prepared, max_tokens: int, effort: str) -> AsyncIterator[str]:
        raise NotImplementedError

    def _adapt(self, err: ProviderError) -> bool:
        """Change the request shape after a 400 and say whether to retry."""
        return False

    def _models_url(self) -> str:
        return f"{self.base_url}/models"

    async def check(self) -> tuple[bool, str]:
        try:
            await self._probe()
        except ProviderError as err:
            service.plain(self._key, err)
            return False, describe(err)
        except Exception as exc:  # never let a probe crash the settings page
            return False, scrub(fmt("{service} could not be checked ({error}).", service=self.label,  # tr: the result of checking a key; {error} is a technical name
                                    error=type(exc).__name__))
        if self.model:
            return True, fmt("{service} is ready with {model}.", service=self.label, model=self.model)  # tr: the result of checking a key; {model} is a model id
        return True, fmt("{service} is ready.", service=self.label)  # tr: the result of checking a key

    async def _probe(self) -> None:
        await self._get_json(self._models_url())

    async def aclose(self) -> None:
        own, self._own = self._own, None
        if own is not None:
            await own.aclose()
        # Pooled clients stay warm for the next task; close_shared_clients() ends them.


def error_kind(exc: BaseException) -> str:
    """What went wrong, for the log: the kind of error, its HTTP status and its code. Never its text, which may hold
    something of the request."""
    known = [type(exc).__name__]
    status, code = getattr(exc, "status", None), str(getattr(exc, "code", "") or "")
    if isinstance(status, int):
        known.append(f"HTTP {status}")
    known += [w for w in (str(getattr(exc, "kind", "") or ""), code) if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{1,48}", w)]
    return ", ".join(known)


def is_transient(err: ProviderError) -> bool:
    """Worth one retry before any text: connection trouble, 429, 5xx."""
    if not err.retryable:
        return False
    if getattr(err, "kind", "") == "timeout":
        return False  # the user has already waited long enough
    return err.status is None or err.status == 429 or err.status >= 500


def retry_delay(err: ProviderError) -> float:
    after = getattr(err, "retry_after", None)
    if after is not None:
        return min(float(after), 3.0)
    return 0.8 if err.status == 429 else 0.3


def mentions(err: ProviderError, *words: str) -> bool:
    """Does a 400's explanation name one of these request fields?"""
    if err.status not in (400, 404, 422):
        return False
    text = (getattr(err, "detail", "") or "").lower() + " " + str(getattr(err, "code", "")).lower()
    return any(w in text for w in words)


def parse_model_list(payload: Any, key: str = "data") -> list[dict[str, Any]]:
    if isinstance(payload, Mapping):
        rows = payload.get(key) or payload.get("models") or []
    else:
        rows = payload or []
    return [r for r in rows if isinstance(r, Mapping)]
