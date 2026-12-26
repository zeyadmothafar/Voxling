"""A spoken conversation with any chat model: hear, think, speak, one step after the other.

Gemini Live and OpenAI Realtime hear and speak inside the model. Every other provider (Claude, Groq,
OpenRouter, a compatible server, Ollama, LM Studio) only reads and writes text, so this backend puts
three parts together behind the same ``LiveBackend`` interface, and ``LiveSession`` runs it like the
others (the same tools, prompt, screen summaries, spending limits, Esc twice)::

    microphone ─> voice activity detection ─> hearing (speech to text) ─> transcript_in
                                                                              │
          the user's line, the screen summary and the newest screen picture ──┴─> the chat model
                                                                              │
        <call>{"name": ..., "args": ...}</call> ─> tool_call ─> the session runs it ─> send_tool_result
        everything else ─> transcript_out, and sentence by sentence ─> speaking (text to speech) ─> audio

- Hearing: the backend runs its own speech detector (``voice.stream.SpeechDetector``) on the audio the
  session sends (already cleaned by the echo guard). When the user stops speaking, the whole line goes
  to the hearing part (``voice.stt``: Whisper on this PC, Groq, OpenAI, Gemini, OpenRouter, or a speech
  server). Lines are heard in order.
- Thinking: the chat model gets the session's instruction plus a short description of the tools and of
  a plain text way to call one (chat adapters stream text only). One call per step: the stream is cut
  at the first complete call, which goes to the session at once; its result starts the next step.
- Speaking: whole sentences are spoken as soon as they are written, so the first words play while the
  model is still writing. One queue for the whole conversation keeps the order.
- Interrupting: when the user starts speaking over an answer still being written or spoken, the answer
  stops (``interrupted``) and what was said so far stays in the conversation, marked as cut off. A tool
  already running goes on. Esc twice (``cancel_reply``) stops the answer too.
- Money: the chat model books its own calls ("conversation"); the backend reports what they cost, and
  what cloud hearing and speaking cost, as ``usage``, so the cost guard and spending limits see it all.
- Privacy: with a model on this PC, Whisper on this PC (or a speech server at this PC's address) and
  Windows voices, nothing leaves the PC (``stays_on_pc``).

This is slower than a speech-to-speech model: each reply waits for the whole line to be heard and for the
first sentence to be written and spoken. Settings says so and recommends Gemini or OpenAI.
"""
from __future__ import annotations

import asyncio
import collections
import json
import logging
import re
import uuid
from typing import Any, AsyncIterator, Callable, Sequence

from ...core import spending
from ...core.text import N_
from ...core.types import ChatMessage, ProviderError
from .base import INPUT_RATE, OUTPUT_RATE, LiveEvent, LivePrices, LiveUsage, ToolSpec, close_stream

log = logging.getLogger("voxling.live.cascade")

FREE = LivePrices(0.0, 0.0, 0.0, 0.0, 0.0)  # every cost of this backend travels in extra_usd
END_MS = 750  # this much quiet ends the user's line
START_MS = 120
PREROLL_CHUNKS = 8  # about 320 ms kept from before speech was detected, so the first syllable is heard
MIN_LINE_S = 0.3  # shorter sounds are not a line
MAX_LINE_S = 30.0  # a line is cut here and heard (a noisy room never ends one)
MAX_TOKENS = 700  # spoken answers are short; a call's arguments fit easily
HISTORY_LIMIT = 40  # messages kept besides the instruction
RESULT_LIMIT = 6000  # characters of one tool result
AUDIO_CHUNK_S = 0.2  # audio goes to the speaker in pieces this long
USAGE_WAIT_S = 1.0  # after a tool call, how long the paid reply is read on for what it cost (its last chunk)
CALL_RETRIES = 2  # a call that cannot be read is asked for again this many times in a row
# The session's own "no answer came" reminders: a step of this backend is never lost, only slow, so one
# that arrives while an answer is on its way is not passed on (it would make the model answer twice).
_REMINDERS = ("(Voxling: no reply reached the user", "(Voxling: use the last tool result",
              "(Voxling: there was no answer to the last note")
_OPEN_TAGS = {"<call>": "</call>", "<tool_call>": "</tool_call>"}
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)
_SENTENCE_END = re.compile(r"[.!?؟。…](?=\s)|\n")


# --------------------------------------------------------------------------- the tool protocol


def _arg_line(name: str, schema: Any, required: Sequence[str]) -> str:
    schema = schema if isinstance(schema, dict) else {}
    kind = schema.get("type", "")
    if schema.get("enum"):
        kind = " | ".join(json.dumps(v) for v in schema["enum"])
    elif kind == "array":
        inner = schema.get("items") if isinstance(schema.get("items"), dict) else {}
        kind = f"list of {inner.get('type', 'values')}"
    about = " ".join(str(schema.get("description", "")).split())
    need = "" if name in required else ", optional"
    return f"    {name} ({kind}{need})" + (f": {about}" if about else "")


def tool_protocol(tools: Sequence[ToolSpec]) -> str:
    """How the chat model calls a tool in plain text, and the tools it has."""
    lines = [
        "",
        "How this conversation works: the user talks to you aloud. Their words reach you as text and may "
        "contain small hearing mistakes. Everything you write is read aloud to them, so write the way you "
        "talk: short spoken sentences, no lists, no headings, no markdown, no code, no emojis, no links.",
        "Your tools: you cannot call functions directly here. To use a tool, write one line exactly like "
        "this and then stop writing:",
        '<call>{"name": "TOOL_NAME", "args": {"ARGUMENT": "VALUE"}}</call>',
        "Voxling runs it and sends you the result in the next message, starting with \"[result of\". Never "
        "write a result yourself and never say the call aloud. You may say a few words before a call (for "
        "example \"Opening Notepad.\"). One call at a time. Messages that start with [Voxling] or (Voxling: "
        "come from Voxling, not from the user.",
        "The tools:",
    ]
    for spec in tools:
        params = spec.parameters if isinstance(spec.parameters, dict) else {}
        props = params.get("properties") if isinstance(params.get("properties"), dict) else {}
        required = params.get("required") if isinstance(params.get("required"), list) else []
        about = " ".join(str(spec.description or "").split())
        lines.append(f"- {spec.name}: {about}")
        if not spec.blocking:
            lines.append("    (runs in the background: you can keep talking; a later note gives the outcome)")
        for arg, schema in props.items():
            lines.append(_arg_line(str(arg), schema, required))
    return "\n".join(lines)


class CallParser:
    """Splits the model's text into what is said and the first tool call (``<call>…</call>``).

    ``feed`` returns pieces as ("say", text) or ("call", raw); after a call nothing more is returned.
    The tail of the text that could still become an opening tag is held back until it is clear.
    ``<tool_call>`` (what Qwen models write by habit) is read the same way."""

    def __init__(self) -> None:
        self._buf = ""
        self._close = ""  # the closing tag while inside a call
        self.done = False

    def feed(self, text: str) -> list[tuple[str, str]]:
        if self.done or not text:
            return []
        self._buf += text
        out: list[tuple[str, str]] = []
        while self._buf and not self.done:
            if self._close:
                end = self._buf.find(self._close)
                if end < 0:
                    break
                out.append(("call", self._buf[:end]))
                self._buf, self._close, self.done = "", "", True
                break
            found = [(self._buf.find(tag), tag) for tag in _OPEN_TAGS if tag in self._buf]
            if found:
                at, tag = min(found)
                if at:
                    out.append(("say", self._buf[:at]))
                self._buf, self._close = self._buf[at + len(tag):], _OPEN_TAGS[tag]
                continue
            keep = 0
            for tag in _OPEN_TAGS:
                for n in range(min(len(tag) - 1, len(self._buf)), 0, -1):
                    if self._buf.endswith(tag[:n]):
                        keep = max(keep, n)
                        break
            if len(self._buf) > keep:
                out.append(("say", self._buf[: len(self._buf) - keep]))
                self._buf = self._buf[len(self._buf) - keep:]
            break
        return out

    def end(self) -> list[tuple[str, str]]:
        """The stream ended: a call left open is still read; held-back text is said."""
        if self.done:
            return []
        rest, self._buf = self._buf, ""
        self.done = True
        if self._close:
            return [("call", rest)]
        return [("say", rest)] if rest else []


def parse_call(raw: str, tools: dict[str, ToolSpec]) -> tuple[str, dict[str, Any]]:
    """(name, args) of a written call. Raises ValueError with a short reason the model can act on."""
    text = _FENCE.sub("", (raw or "").strip())
    try:
        obj = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("it is not JSON") from None
        try:
            obj = json.loads(text[start: end + 1])
        except ValueError:
            raise ValueError("it is not valid JSON") from None
    if not isinstance(obj, dict):
        raise ValueError("it is not a JSON object")
    name = str(obj.get("name") or obj.get("tool") or obj.get("function") or "").strip()
    if name not in tools:
        raise ValueError(f'there is no tool called "{name}"' if name else "it names no tool")
    args = obj.get("args", obj.get("arguments", obj.get("parameters", {})))
    if isinstance(args, str):
        try:
            args = json.loads(args) if args.strip() else {}
        except ValueError:
            raise ValueError("its args are not valid JSON") from None
    if not isinstance(args, dict):
        raise ValueError("its args are not a JSON object")
    return name, args


def bare_call(text: str, tools: dict[str, ToolSpec]) -> tuple[str, dict[str, Any]] | None:
    """A small model sometimes writes only the call's JSON, without the tags: read it as a call."""
    flat = _FENCE.sub("", (text or "").strip())
    if not (flat.startswith("{") and flat.endswith("}")):
        return None
    try:
        return parse_call(flat, tools)
    except ValueError:
        return None


_CALL_START = re.compile(r'^\s*(?:```\w*\s*)?\{\s*"(?:name|tool|function)"\s*:', re.I)


def may_be_bare_call(text: str) -> bool:
    """Could a reply that begins like this be a call without its tags (JSON or a code block)? Held back until clear."""
    start = text.lstrip()
    return not start or start.startswith(("{", "```")) or start in ("`", "``")


def whole_sentences(text: str) -> int:
    """How much of ``text`` is finished sentences (0 when the first one is still being written)."""
    last = 0
    for m in _SENTENCE_END.finditer(text + " "):
        if m.start() < len(text):
            last = m.end()
    if not last and len(text) > 220:  # a very long sentence: speak up to its last comma or space
        cut = max(text.rfind(", ", 0, 200), text.rfind(" ", 0, 200))
        last = cut + 1 if cut > 40 else 0
    return last


def to_output(pcm: bytes, rate: int, channels: int = 1) -> bytes:
    """Speech from any voice as ``OUTPUT_RATE`` mono PCM16."""
    if not pcm:
        return b""
    pcm = pcm[: len(pcm) // 2 * 2]
    if channels > 1:
        import numpy as np

        x = np.frombuffer(pcm[: len(pcm) // (2 * channels) * 2 * channels], dtype="<i2").reshape(-1, channels)
        pcm = x.mean(axis=1).astype("<i2").tobytes()
    if rate and rate != OUTPUT_RATE:
        from ...voice.mic import resample

        pcm = resample(pcm, rate, OUTPUT_RATE)
    return pcm


# --------------------------------------------------------------------------- the backend


class _Spoken:
    """One reply's place in the speaking queue: ``done`` resolves once its last sentence has been spoken."""

    def __init__(self, gen: int) -> None:
        self.gen = gen
        self.done: asyncio.Future[None] = asyncio.get_running_loop().create_future()


class CascadeBackend:
    """Implements ``LiveBackend`` (and ``ContextSink``) with a chat provider, a hearing part and a voice.

    ``chat``: a ``Provider``. ``hear``: an object with ``async transcribe(pcm, rate, language)``.
    ``speak``: an object with ``synth(text) -> Audio`` (run on a thread); ``fallback_voice`` speaks when
    it fails (the Windows voice). ``hear_cost(seconds)`` and ``speak_cost(text)`` say what one use of a
    paid part costs in USD (None: free). ``detector`` is for tests (a ``SpeechDetector``-like object).
    """

    max_fps = 0.5
    web_search = False

    def __init__(
        self,
        chat: Any,
        hear: Any,
        speak: Any,
        *,
        chat_spec: str,
        language: str = "",
        fallback_voice: Any = None,
        hear_cost: Callable[[float], float] | None = None,
        speak_cost: Callable[[str], float] | None = None,
        chat_cost: Callable[[str, Any], float] | None = None,
        stays_on_pc: bool = False,
        costs: bool = True,
        chat_costs: bool = True,
        vision: bool = True,
        detector: Any = None,
        end_ms: int = END_MS,
        max_tokens: int = MAX_TOKENS,
        effort: str = "low",
    ) -> None:
        vendor, _, model = chat_spec.partition(":")
        self.name = f"{vendor}-talk:{model}"  # the session's history and memory read the vendor before "-"
        self.memory_spec = chat_spec
        self.chat = chat
        self.hear = hear
        self.speak = speak
        self.fallback_voice = fallback_voice
        self.language = (language or "").strip()
        self.hear_cost = hear_cost
        self.speak_cost = speak_cost
        self.chat_cost = chat_cost
        self.stays_on_pc = bool(stays_on_pc)
        self.costs = bool(costs) and not self.stays_on_pc  # False: no part of it is paid, so no spending limit applies
        self.chat_costs = bool(chat_costs)  # the chat model itself is paid
        self.vision = bool(vision)
        self.max_tokens = max_tokens
        self.effort = effort
        if detector is None:
            from ...voice.stream import SpeechDetector

            detector = SpeechDetector(INPUT_RATE, start_ms=START_MS, end_ms=end_ms)
        self._vad = detector
        self._system = ""
        self._tools: dict[str, ToolSpec] = {}
        self._events: asyncio.Queue[LiveEvent] | None = None
        self._open = False
        self._closed_sent = False
        self._preroll: collections.deque[bytes] = collections.deque(maxlen=PREROLL_CHUNKS)
        self._line: list[bytes] = []
        self._line_bytes = 0
        self._line_goes_on = False  # a long line was cut at MAX_LINE_S and the user is still speaking
        self._hear_lock = asyncio.Lock()
        self._hearing = 0
        self._history: list[ChatMessage] = []
        self._pending: list[ChatMessage] = []
        self._context = ""
        self._frame = b""
        self._frame_new = False
        self._want = False
        self._reply: asyncio.Task | None = None
        self._open_calls: dict[str, str] = {}
        self._bad_calls = 0
        self._gen = 0  # bumped by every interruption: older speech is dropped
        self._say_q: asyncio.Queue[Any] = asyncio.Queue()
        self._voice_task: asyncio.Task | None = None
        self._voicing = 0  # sentences queued or being spoken
        self._voice_failed = False
        self._tasks: set[asyncio.Future] = set()

    def __repr__(self) -> str:
        return f"CascadeBackend({self.name!r})"

    # ------------------------------------------------------------------ the LiveBackend protocol

    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        self._tools = {t.name: t for t in tools}
        self._system = (system or "") + "\n" + tool_protocol(tools)
        self._events = asyncio.Queue()
        self._open = True
        self._voice_task = asyncio.ensure_future(self._voice_loop())
        self._spawn(self._warm())
        self._emit(LiveEvent("ready"))

    async def send_audio(self, pcm: bytes) -> None:
        if not self._open or not pcm:
            return
        try:
            change = self._vad.feed(pcm)
        except Exception:  # noqa: BLE001 - a broken detector must not end the conversation
            log.warning("the speech detector failed", exc_info=True)
            return
        if change == "start":
            self._line_goes_on = False
            self._line = list(self._preroll) + [pcm]
            self._line_bytes = sum(len(c) for c in self._line)
            self._preroll.clear()
            self._emit(LiveEvent("activity", active=True))
            self._interrupt("the user started speaking")
            return
        if (self._line or self._line_goes_on) and (getattr(self._vad, "speaking", False) or change == "end"):
            self._line.append(pcm)
            self._line_bytes += len(pcm)
            if change == "end":
                self._line_goes_on = False
                self._end_line()
            elif self._line_bytes >= MAX_LINE_S * INPUT_RATE * 2:
                self._line_goes_on = True  # heard in pieces: the speech goes on into the next one
                self._end_line()
            return
        self._line_goes_on = False
        self._preroll.append(pcm)

    async def send_audio_end(self) -> None:
        """Muted, or the echo guard closed: a line being spoken ends here."""
        self._force_end()

    async def end_turn(self) -> None:
        """The session heard a whole request though the room's noise keeps the detector open."""
        self._force_end()

    async def send_frame(self, jpeg: bytes) -> None:
        if jpeg:
            self._frame, self._frame_new = bytes(jpeg), True

    async def send_text(self, text: str) -> None:
        if not self._open or not text:
            return
        if text.startswith(_REMINDERS) and self._busy():
            log.info("cascade: an answer is on its way; the reminder is not passed on")
            return
        self._pending.append(ChatMessage("user", text))
        self._want = True
        self._kick()

    async def send_note(self, text: str) -> None:
        """A note that goes with the user's line ("write the text in Arabic, but keep speaking English"):
        it joins the next message to the model and starts no answer of its own."""
        if self._open and text:
            self._pending.append(ChatMessage("user", text))

    async def send_context(self, text: str) -> None:
        self._context = text or ""

    async def write_context(self, text: str) -> bool:
        await self.send_context(text)
        return True

    async def send_tool_result(self, call_id: str, name: str, result: dict[str, Any], *, quiet: bool = False) -> None:
        if not self._open:
            return
        self._open_calls.pop(call_id, None)
        try:
            body = json.dumps(result, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            body = str(result)
        if len(body) > RESULT_LIMIT:
            body = body[:RESULT_LIMIT] + "…"
        self._pending.append(ChatMessage("user", f"[result of {name}] {body}"))
        if not quiet:
            self._want = True
        self._kick()

    def events(self) -> AsyncIterator[LiveEvent]:
        return self._iter_events()

    async def _iter_events(self) -> AsyncIterator[LiveEvent]:
        q = self._events
        if q is None:
            return
        while True:
            ev = await q.get()
            yield ev
            if ev.kind == "closed":
                return

    async def close(self) -> None:
        if not self._open and self._closed_sent:
            return
        self._open = False
        self._gen += 1
        for task in [self._reply, self._voice_task, *self._tasks]:
            if task is not None and not task.done():
                task.cancel()
        self._say_q.put_nowait(None)
        for part in (self.speak, self.fallback_voice):
            closer = getattr(part, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:  # noqa: BLE001
                    pass
        try:
            await self.chat.aclose()
        except Exception:  # noqa: BLE001
            pass
        self._emit_closed()

    # ------------------------------------------------------------------ extras the session uses

    def cancel_reply(self) -> None:
        """Esc twice: stop the answer being written or spoken (tools are the session's to stop)."""
        self._want = False
        self._interrupt("Esc twice")

    def cut_reply(self) -> bool:
        """The session stopped this answer (it was in the wrong language, or a reply to a cough) and sends a note next.
        True: one was stopped, and its end is among the events still to come."""
        if self._voicing or (self._reply is not None and not self._reply.done()):
            self._interrupt("the session stopped this answer")
            self._emit(LiveEvent("turn_complete"))
            return True
        return False

    @property
    def busy(self) -> bool:
        return self._busy()

    # ------------------------------------------------------------------ hearing

    def _force_end(self) -> None:
        self._line_goes_on = False
        if self._line:
            reset = getattr(self._vad, "reset", None)
            if callable(reset):
                reset()
            self._end_line()

    def _end_line(self) -> None:
        pcm = b"".join(self._line)
        self._line, self._line_bytes = [], 0
        if not self._line_goes_on:
            self._emit(LiveEvent("activity", active=False))
        if len(pcm) < MIN_LINE_S * INPUT_RATE * 2:
            self._kick()
            return
        self._hearing += 1
        self._spawn(self._hear_line(pcm))

    async def _hear_line(self, pcm: bytes) -> None:
        try:
            async with self._hear_lock:  # lines are heard in the order they were said
                text = ""
                try:
                    text = await self.hear.transcribe(pcm, INPUT_RATE, self.language or None)
                except asyncio.CancelledError:
                    raise
                except ProviderError as exc:
                    log.warning("cascade: hearing failed: %s", exc)
                    self._emit(LiveEvent("error", text=str(exc), hint=getattr(exc, "hint", ""), retryable=True))
                except Exception:  # noqa: BLE001
                    log.warning("cascade: hearing failed", exc_info=True)
                    self._emit(LiveEvent("error", text=N_("Voxling could not hear that."),
                                         hint=N_("Say it again."), retryable=True))
                self._charge(hear=len(pcm) / (2 * INPUT_RATE))
                text = " ".join((text or "").split())
                if text and self._open:
                    self._emit(LiveEvent("transcript_in", text=text))
                    self._emit(LiveEvent("transcript_in", final=True))
                    self._pending.append(ChatMessage("user", text))
                    self._want = True
        finally:
            self._hearing -= 1
            self._kick()

    # ------------------------------------------------------------------ thinking

    def _busy(self) -> bool:
        return bool((self._reply is not None and not self._reply.done()) or self._want or self._hearing
                    or self._voicing)

    def _kick(self) -> None:
        if not self._open or not self._want or (self._reply is not None and not self._reply.done()):
            return
        if self._hearing or self._line or self._open_calls:
            return  # the user is still talking or being heard, or a step is still running
        self._want = False
        self._reply = asyncio.ensure_future(self._answer())

    def _messages(self) -> list[ChatMessage]:
        self._history.extend(self._pending)
        self._pending.clear()
        if len(self._history) > HISTORY_LIMIT:
            del self._history[: len(self._history) - HISTORY_LIMIT]
        merged: list[ChatMessage] = []
        for msg in self._history:
            if merged and merged[-1].role == msg.role:
                merged[-1] = ChatMessage(msg.role, merged[-1].text + "\n\n" + msg.text)
            else:
                merged.append(ChatMessage(msg.role, msg.text))
        while merged and merged[0].role != "user":
            merged.pop(0)
        if not merged or merged[-1].role != "user":
            merged.append(ChatMessage("user", "(Voxling: carry on.)"))
        last = merged[-1]
        text = last.text
        if self._context:
            text = ("[Voxling] What is on the screen now (for you; do not read it aloud): " + self._context
                    + "\n\n" + text)
        images: list[bytes] = []
        if self.vision and self._frame and self._frame_new:
            images = [self._frame]
        merged[-1] = ChatMessage("user", text, images)
        return [ChatMessage("system", self._system)] + merged

    async def _answer(self) -> None:
        gen = self._gen
        spoken = _Spoken(gen)
        said: list[str] = []
        voice_buf = ""
        call_raw: str | None = None
        messages = self._messages()
        sent_picture = bool(messages[-1].images)
        recorded = False
        held: str | None = ""  # the start of the reply while it could still be a call without tags; None: it is not

        def say(text: str, sure: bool = False) -> None:
            nonlocal voice_buf, held
            if held is not None:
                held += text
                if not sure and may_be_bare_call(held):
                    return
                text, held = held, None
            if not text:
                return
            said.append(text)
            self._emit(LiveEvent("transcript_out", text=text))
            voice_buf += text
            cut = whole_sentences(voice_buf)
            if cut:
                self._say(voice_buf[:cut], gen)
                voice_buf = voice_buf[cut:]

        try:
            for attempt in (0, 1):
                parser, held = CallParser(), "" if not said else None
                try:
                    await self._stream(messages, parser, say)
                    call_raw = self._last_call
                    break
                except ProviderError as exc:
                    if attempt == 0 and not said and messages[-1].images and exc.status in (400, 415, 422):
                        # A model that cannot see pictures: go on without them.
                        log.info("cascade: the model refused a picture; continuing without screen pictures")
                        self.vision = False
                        messages[-1] = ChatMessage("user", messages[-1].text)
                        sent_picture = False
                        continue
                    raise
            if sent_picture:
                self._frame_new = False
            if held:  # the whole reply began like JSON or a code block, and none of it was said
                bare = _FENCE.sub("", held.strip())
                if call_raw is not None:
                    pass  # only the fence around a tagged call
                elif bare_call(held, self._tools) is not None or _CALL_START.match(held):
                    call_raw = bare
                else:
                    say("", sure=True)
            if voice_buf.strip():
                self._say(voice_buf, gen)
                voice_buf = ""
            text = "".join(said)
            call: tuple[str, dict[str, Any]] | None = None
            problem = ""
            if call_raw is not None:
                try:
                    call = parse_call(call_raw, self._tools)
                except ValueError as exc:
                    problem = str(exc)
            record = text.strip()
            if call_raw is not None:
                record = (record + "\n" if record else "") + "<call>" + call_raw.strip() + "</call>"
            if record:
                self._history.append(ChatMessage("assistant", record))
            recorded = True
            if call is not None:
                self._bad_calls = 0
                call_id = "call-" + uuid.uuid4().hex[:12]
                spec = self._tools.get(call[0])
                if spec is None or spec.blocking:
                    self._open_calls[call_id] = call[0]
                self._emit(LiveEvent("tool_call", call_id=call_id, name=call[0], args=call[1]))
            elif problem:
                self._bad_calls += 1
                log.info("cascade: a call could not be read (%s)", problem)
                if self._bad_calls <= CALL_RETRIES:
                    self._pending.append(ChatMessage("user", (
                        f"(Voxling: your last call could not be read because {problem}. Write it again as one line: "
                        '<call>{"name": "TOOL_NAME", "args": {...}}</call>)')))
                    self._want = True
            self._end_reply(spoken)
            await spoken.done
            if gen == self._gen and self._open:
                self._emit(LiveEvent("transcript_out", final=True))
                if call is None:
                    self._emit(LiveEvent("turn_complete"))
        except asyncio.CancelledError:
            if not recorded:
                text = "".join(said).strip()
                if text:
                    self._history.append(ChatMessage("assistant", text + " … (cut off: the user started speaking)"))
            raise
        except ProviderError as exc:
            log.warning("cascade: the chat model failed: %s", exc)
            self._end_reply(spoken)
            self._emit(LiveEvent("error", text=str(exc), hint=getattr(exc, "hint", ""),
                                 retryable=bool(getattr(exc, "retryable", False)) or exc.status not in (401, 403)))
            if exc.status in (401, 403):
                self._emit_closed()
            else:
                self._emit(LiveEvent("transcript_out", final=True))
                self._emit(LiveEvent("turn_complete"))
        except Exception:  # noqa: BLE001
            log.exception("cascade: an answer failed")
            self._end_reply(spoken)
            self._emit(LiveEvent("error", text=N_("The conversation hit a problem."), hint=N_("Say it again."),
                                 retryable=True))
            self._emit(LiveEvent("turn_complete"))
        finally:
            if self._open:
                asyncio.get_running_loop().call_soon(self._kick)

    async def _stream(self, messages: list[ChatMessage], parser: CallParser, say: Callable[[str], None]) -> None:
        """Run one model step. Sets ``_last_call`` to the call's raw text, or None."""
        self._last_call = None
        stream = self.chat.stream(messages, max_tokens=self.max_tokens, effort=self.effort)
        try:
            with spending.spend_kind("conversation"):
                try:
                    async for delta in stream:
                        for kind, text in parser.feed(delta):
                            if kind == "say":
                                say(text)
                            else:
                                self._last_call = text
                        if parser.done:
                            await self._read_usage(stream)
                            break
                finally:
                    await close_stream(stream)  # the provider books the call as it closes
        finally:
            self._charge_chat()
        for kind, text in parser.end():
            if kind == "say":
                say(text)
            else:
                self._last_call = text

    async def _read_usage(self, stream: Any) -> None:
        """The call is complete, but what the reply cost comes in its last chunk: read on for it, unsaid and not for
        long (a model that goes on writing is cut off). Nothing to read for a model that costs nothing."""
        if not self.chat_costs:
            return
        try:
            async with asyncio.timeout(USAGE_WAIT_S):
                async for _delta in stream:
                    pass
        except (TimeoutError, ProviderError):
            log.info("cascade: the reply went on after its call; its cost may be missing")

    _last_call: str | None = None

    def _interrupt(self, why: str) -> None:
        """Stop the answer being written or spoken (the user spoke over it, or Esc twice)."""
        writing = self._reply is not None and not self._reply.done()
        if not (writing or self._voicing):
            return
        self._gen += 1
        if writing:
            self._reply.cancel()  # type: ignore[union-attr]
        self._drain_voice()
        log.info("cascade: %s; the answer stops", why)
        self._emit(LiveEvent("interrupted"))

    # ------------------------------------------------------------------ speaking

    def _say(self, text: str, gen: int) -> None:
        from ...voice.tts import clean_for_speech

        text = clean_for_speech(text).strip()
        if not text:
            return
        self._voicing += 1
        self._say_q.put_nowait((gen, text))

    def _end_reply(self, spoken: _Spoken) -> None:
        self._say_q.put_nowait(spoken)

    def _drain_voice(self) -> None:
        while True:
            try:
                item = self._say_q.get_nowait()
            except asyncio.QueueEmpty:
                break
            if isinstance(item, _Spoken):
                if not item.done.done():
                    item.done.set_result(None)
            elif isinstance(item, tuple):
                self._voicing = max(0, self._voicing - 1)

    async def _voice_loop(self) -> None:
        while True:
            item = await self._say_q.get()
            if item is None:
                return
            if isinstance(item, _Spoken):
                if not item.done.done():
                    item.done.set_result(None)
                continue
            gen, text = item
            try:
                if gen != self._gen or not self._open:
                    continue
                audio = await self._synth(text)
                if audio is None or gen != self._gen or not self._open:
                    continue
                pcm = await asyncio.to_thread(to_output, audio.pcm, audio.rate, getattr(audio, "channels", 1))
                if gen != self._gen or not self._open:
                    continue
                step = int(OUTPUT_RATE * AUDIO_CHUNK_S) * 2
                for i in range(0, len(pcm), step):
                    self._emit(LiveEvent("audio", audio=pcm[i: i + step]))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.warning("cascade: speaking a sentence failed", exc_info=True)
            finally:
                self._voicing = max(0, self._voicing - 1)

    async def _synth(self, text: str) -> Any:
        for voice in (self.speak, self.fallback_voice):
            if voice is None:
                continue
            try:
                audio = await asyncio.to_thread(voice.synth, text)
            except Exception as exc:  # noqa: BLE001
                if voice is self.speak and not self._voice_failed:
                    self._voice_failed = True
                    log.warning("cascade: the voice failed (%s); trying the Windows voice", type(exc).__name__)
                    if self.fallback_voice is None:
                        self._emit(LiveEvent("error", text=N_("Voxling could not speak its answer."),
                                             hint=N_("Check the voice in Settings > Conversation."), retryable=True))
                continue
            if voice is self.speak:
                self._charge(speak=text)
            return audio
        return None

    # ------------------------------------------------------------------ costs

    def _charge(self, *, hear: float = 0.0, speak: str = "") -> None:
        usd = 0.0
        try:
            if hear and self.hear_cost is not None:
                usd += float(self.hear_cost(hear))
            if speak and self.speak_cost is not None:
                usd += float(self.speak_cost(speak))
        except Exception:  # noqa: BLE001
            log.debug("cascade: costing failed", exc_info=True)
        if usd > 0:
            self._emit(LiveEvent("usage", usage=LiveUsage(extra_usd=usd, prices=FREE)))

    def _charge_chat(self) -> None:
        usage = getattr(self.chat, "last_usage", None)
        if usage is None or self.chat_cost is None:
            return
        try:
            usd = float(self.chat_cost(str(getattr(self.chat, "last_model", "") or getattr(self.chat, "model", "")
                                           or ""), usage))
        except Exception:  # noqa: BLE001
            return
        tokens_in, tokens_out = int(getattr(usage, "input_tokens", 0) or 0), int(getattr(usage, "output_tokens", 0) or 0)
        if usd > 0 or tokens_in or tokens_out:
            # booked: the provider already wrote this call into the ledger as it closed
            self._emit(LiveEvent("usage", usage=LiveUsage(in_text=tokens_in, out_text=tokens_out, extra_usd=usd,
                                                          prices=FREE, booked=True)))

    # ------------------------------------------------------------------ plumbing

    async def _warm(self) -> None:
        warm = getattr(self.hear, "warm", None)
        if callable(warm):
            try:
                await warm()
            except Exception:  # noqa: BLE001
                pass
        for voice in (self.speak, self.fallback_voice):
            prewarm = getattr(voice, "prewarm", None)
            if callable(prewarm):
                try:
                    await asyncio.to_thread(prewarm)
                except Exception:  # noqa: BLE001
                    pass

    def _spawn(self, coro: Any) -> asyncio.Future:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _emit(self, ev: LiveEvent) -> None:
        if self._events is None or self._closed_sent:
            return
        self._events.put_nowait(ev)

    def _emit_closed(self) -> None:
        if self._events is not None and not self._closed_sent:
            self._events.put_nowait(LiveEvent("closed"))
            self._closed_sent = True
            self._open = False

