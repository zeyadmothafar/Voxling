"""Contracts for the live conversation. Everything else in ``voxling.brain.live`` is built on these.

::

    microphone (16 kHz PCM) ──┐                                   ┌──> speaker (24 kHz PCM)
    screen frames (<= 1 fps) ─┼──> LiveBackend (Gemini Live) ─────┤
                              │          │ tool calls             └──> captions
                              │          v
                              │      LiveAgent: act / look / find / check / say / draw / confirm / task
                              │          │
                              └──────────┴──> the same executor, safety gate and UI Automation
                                              the typed path uses

Audio is always PCM, signed 16-bit little-endian, mono.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Protocol, Sequence, runtime_checkable

INPUT_RATE = 16_000  # what the model hears
OUTPUT_RATE = 24_000  # what the model speaks

# Paid-tier prices of gemini-4-live, USD per million tokens (Google's pricing page, December 2026).
PRICE_IN_TEXT = 0.75
PRICE_IN_AUDIO = 3.00
PRICE_IN_IMAGE = 1.00
PRICE_OUT_TEXT = 4.50
PRICE_OUT_AUDIO = 12.00


@dataclass(frozen=True)
class LivePrices:
    """What one engine charges, USD per million tokens. A cached price of ``None`` is the uncached one."""

    in_text: float
    in_audio: float
    in_image: float
    out_text: float
    out_audio: float
    cached_text: float | None = None
    cached_audio: float | None = None
    cached_image: float | None = None


GEMINI_LIVE_PRICES = LivePrices(PRICE_IN_TEXT, PRICE_IN_AUDIO, PRICE_IN_IMAGE, PRICE_OUT_TEXT, PRICE_OUT_AUDIO)


@dataclass
class LiveUsage:
    """Tokens billed so far in a conversation.

    ``in_*`` count input tokens billed at the full price, ``cached_*`` the input tokens the
    service served from its cache (billed at the cached price). ``extra_usd`` is money that is
    not billed by token, such as speech recognition charged by the minute. ``prices`` says which
    engine's price list applies; ``None`` means Gemini Live's. ``add`` adopts the price list of
    the first usage that carries one, so the session's running total (a plain ``LiveUsage()``)
    is priced for whichever engine reports into it.
    """

    in_text: int = 0
    in_audio: int = 0
    in_image: int = 0
    out_text: int = 0
    out_audio: int = 0
    cached_text: int = 0
    cached_audio: int = 0
    cached_image: int = 0
    extra_usd: float = 0.0
    prices: LivePrices | None = field(default=None, compare=False, repr=False)
    # Already in the spending ledger (a chat model books its own calls): the session counts it, books it not.
    booked: bool = field(default=False, compare=False, repr=False)

    def add(self, other: "LiveUsage") -> None:
        self.in_text += other.in_text
        self.in_audio += other.in_audio
        self.in_image += other.in_image
        self.out_text += other.out_text
        self.out_audio += other.out_audio
        self.cached_text += other.cached_text
        self.cached_audio += other.cached_audio
        self.cached_image += other.cached_image
        self.extra_usd += other.extra_usd
        if self.prices is None and other.prices is not None:
            self.prices = other.prices

    def cost_usd(self) -> float:
        p = self.prices or GEMINI_LIVE_PRICES

        def cached(price: float | None, full: float) -> float:
            return full if price is None else price

        return (
            self.in_text * p.in_text
            + self.in_audio * p.in_audio
            + self.in_image * p.in_image
            + self.out_text * p.out_text
            + self.out_audio * p.out_audio
            + self.cached_text * cached(p.cached_text, p.in_text)
            + self.cached_audio * cached(p.cached_audio, p.in_audio)
            + self.cached_image * cached(p.cached_image, p.in_image)
        ) / 1_000_000 + self.extra_usd


@dataclass
class ToolSpec:
    """A function the live model may call."""

    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema, lower-case types ("object", "string", "array", "boolean")
    blocking: bool = True  # the model waits for the result before it goes on


@dataclass
class LiveEvent:
    """One thing the backend reports. ``kind`` says which fields matter.

    ============== ===========================================================
    ready          connected (or reconnected) and set up; ``fresh``: after a
                   reconnect, a new session that remembers nothing the backend
                   did not restore (``restore_note``)
    audio          ``audio``: speech to play, 24 kHz PCM
    transcript_in  ``text``: what the user said (a piece, not the whole line);
                   ``final`` ends the line
    transcript_out ``text``: what Voxling is saying (a piece); ``final`` ends it
    activity       ``active``: the service heard the user start or stop speaking
    interrupted    the user spoke over Voxling: stop playback now
    tool_call      ``call_id``, ``name``, ``args``
    tool_cancel    ``ids``: calls the service no longer wants
    turn_complete  Voxling finished its turn and is waiting
    usage          ``usage``: tokens for the last turn (add them up)
    reconnecting   the connection dropped; the backend is restoring it
    error          ``text``: what went wrong, in plain words; ``retryable``
    closed         the conversation is over (after ``error``, or on its own)
    ============== ===========================================================
    """

    kind: str
    text: str = ""
    final: bool = False
    audio: bytes = b""
    call_id: str = ""
    name: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    ids: tuple[str, ...] = ()
    active: bool = False
    usage: LiveUsage | None = None
    retryable: bool = False
    hint: str = ""  # what the user can do about an error
    fresh: bool = False  # ``ready`` after a reconnect that had to start a new session


@runtime_checkable
class LiveBackend(Protocol):
    """A realtime model connection. One conversation per instance."""

    name: str  # e.g. "gemini-live:gemini-4-live"
    max_fps: float  # the most screen frames per second it accepts
    # A backend may set ``quick_replies = True``: an answer begins within a second or two, so FIRST_REPLY_S without a
    # sign of one means that none is coming (``session._first_reply_s``). A chat model on this PC may just be thinking.

    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        """Open the conversation. Raises ``ProviderError`` (with a hint) when it cannot."""

    async def send_audio(self, pcm: bytes) -> None:
        """Microphone audio, ``INPUT_RATE`` PCM. Called about 25 times a second."""

    async def send_audio_end(self) -> None:
        """The microphone went quiet on purpose (muted, or the echo guard closed).

        A backend may also offer ``async end_turn()``: end the user's turn now, though its voice activity
        detection still hears sound (room noise after a finished request). Without it, the session
        calls this method for that too."""

    async def send_frame(self, jpeg: bytes) -> None:
        """One screen frame. A backend may also offer ``async send_still(jpeg)``: one picture that goes out
        now, past its frame rate (a sharp picture of the window for look and check)."""

    async def send_text(self, text: str) -> None:
        """Something the user typed, or a note from Voxling itself."""

    async def send_tool_result(self, call_id: str, name: str, result: dict[str, Any], *, quiet: bool = False) -> None:
        """Answer a tool call. ``quiet``: do not make the model speak about it right now.

        A backend may also answer a call in parts: ``interim_results(name)`` True, and ``send_tool_result`` then
        takes ``will_continue`` (more parts follow) and ``scheduling`` (SILENT, WHEN_IDLE, INTERRUPT). Gemini Live
        does, for NON_BLOCKING tools; the session uses it for a worker job's real steps and its end."""

    def events(self) -> AsyncIterator[LiveEvent]:
        """Everything the service sends, until ``closed``."""

    async def close(self) -> None: ...


@runtime_checkable
class ContextSink(Protocol):
    """Optional extra of a ``LiveBackend``: add text to the conversation without starting a turn.

    The session sends the screen summary (the window in front and its key controls, with refs)
    through it. A backend without it gets no summaries; the model then calls ``look`` as before.
    """

    async def send_context(self, text: str) -> None: ...


class Microphone(Protocol):
    """Continuous capture. Implemented by ``voxling.voice.stream.MicStream``."""

    def start(self, on_chunk: Callable[[bytes], None], on_level: Callable[[float], None] | None = None) -> None:
        """Begin capturing ``INPUT_RATE`` PCM in ~40 ms chunks. Callbacks run on the audio thread."""

    def stop(self) -> None: ...

    @property
    def running(self) -> bool: ...


class Speaker(Protocol):
    """Continuous playback. Implemented by ``voxling.voice.stream.SpeakerStream``."""

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def play(self, pcm: bytes) -> None:
        """Queue ``OUTPUT_RATE`` PCM. Returns at once."""

    def flush(self) -> None:
        """Drop everything queued and go silent now (the user interrupted)."""

    @property
    def playing(self) -> bool:
        """Sound is coming out right now."""

    def level(self) -> float:
        """Loudness of what is playing right now, 0..1."""

    # Optional: ``voice_position() -> (heard_s, end_s)``, how far the queued audio has been heard. With it the orb's
    # caption shows each word as it is spoken (``spoken.py``).


class LiveEvents(Protocol):
    """How the live conversation reaches the UI. Implemented by the controller.

    A superset of ``voxling.brain.executor.BrainEvents`` (state, target, release,
    ink, ink_clear, say, task, notice, confirm), so one object serves both.
    """

    def live_state(self, state: str, label: str = "") -> None: ...

    def voice_level(self, mic: float, speaker: float) -> None: ...

    def caption(self, who: str, text: str, final: bool) -> None: ...

    # Optional: ``voice_caption(line, text, spoken, final)``, for a caption that follows the voice. The first ``spoken``
    # characters of the line have been heard; the rest is only there to be laid out. ``final``: the line is over.
    # Line -1 (no text) comes first, when the conversation starts; with ``final`` it ends this way of captioning.
    # ``caption`` still gets every whole sentence.

    def live_usage(self, info: dict[str, Any]) -> None: ...


async def close_stream(stream) -> None:
    """Close a provider stream left early (``break``), so its HTTP response is released now, not at GC."""
    close = getattr(stream, "aclose", None)
    if close is not None:
        try:
            await close()
        except Exception:  # noqa: BLE001 - closing is best effort
            pass
