"""Contracts for the live conversation. Everything else in ``vayke.brain.live`` is built on these.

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


@dataclass
class LiveUsage:
    """Tokens billed so far in a conversation."""

    in_text: int = 0
    in_audio: int = 0
    in_image: int = 0
    out_text: int = 0
    out_audio: int = 0

    def add(self, other: "LiveUsage") -> None:
        self.in_text += other.in_text
        self.in_audio += other.in_audio
        self.in_image += other.in_image
        self.out_text += other.out_text
        self.out_audio += other.out_audio

    def cost_usd(self) -> float:
        return (
            self.in_text * PRICE_IN_TEXT
            + self.in_audio * PRICE_IN_AUDIO
            + self.in_image * PRICE_IN_IMAGE
            + self.out_text * PRICE_OUT_TEXT
            + self.out_audio * PRICE_OUT_AUDIO
        ) / 1_000_000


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
    ready          connected (or reconnected) and set up
    audio          ``audio``: speech to play, 24 kHz PCM
    transcript_in  ``text``: what the user said (a piece, not the whole line);
                   ``final`` ends the line
    transcript_out ``text``: what Vayke is saying (a piece); ``final`` ends it
    activity       ``active``: the service heard the user start or stop speaking
    interrupted    the user spoke over Vayke: stop playback now
    tool_call      ``call_id``, ``name``, ``args``
    tool_cancel    ``ids``: calls the service no longer wants
    turn_complete  Vayke finished its turn and is waiting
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


@runtime_checkable
class LiveBackend(Protocol):
    """A realtime model connection. One conversation per instance."""

    name: str  # e.g. "gemini-live:gemini-4-live"
    max_fps: float  # the most screen frames per second it accepts

    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        """Open the conversation. Raises ``ProviderError`` (with a hint) when it cannot."""

    async def send_audio(self, pcm: bytes) -> None:
        """Microphone audio, ``INPUT_RATE`` PCM. Called about 25 times a second."""

    async def send_audio_end(self) -> None:
        """The microphone went quiet on purpose (muted, or the echo guard closed)."""

    async def send_frame(self, jpeg: bytes) -> None:
        """One screen frame."""

    async def send_text(self, text: str) -> None:
        """Something the user typed, or a note from Vayke itself."""

    async def send_tool_result(self, call_id: str, name: str, result: dict[str, Any], *, quiet: bool = False) -> None:
        """Answer a tool call. ``quiet``: do not make the model speak about it right now."""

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
    """Continuous capture. Implemented by ``vayke.voice.stream.MicStream``."""

    def start(self, on_chunk: Callable[[bytes], None], on_level: Callable[[float], None] | None = None) -> None:
        """Begin capturing ``INPUT_RATE`` PCM in ~40 ms chunks. Callbacks run on the audio thread."""

    def stop(self) -> None: ...

    @property
    def running(self) -> bool: ...


class Speaker(Protocol):
    """Continuous playback. Implemented by ``vayke.voice.stream.SpeakerStream``."""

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


class LiveEvents(Protocol):
    """How the live conversation reaches the UI. Implemented by the controller.

    A superset of ``vayke.brain.executor.BrainEvents`` (state, target, release,
    ink, ink_clear, say, task, notice, confirm), so one object serves both.
    """

    def live_state(self, state: str, label: str = "") -> None: ...

    def voice_level(self, mic: float, speaker: float) -> None: ...

    def caption(self, who: str, text: str, final: bool) -> None: ...

    def live_usage(self, info: dict[str, Any]) -> None: ...


async def close_stream(stream) -> None:
    """Close a provider stream left early (``break``), so its HTTP response is released now, not at GC."""
    close = getattr(stream, "aclose", None)
    if close is not None:
        try:
            await close()
        except Exception:  # noqa: BLE001 - closing is best effort
            pass
