"""Offline stand-ins for the live conversation: a scripted backend, a microphone and a speaker.

Used by the tests and by the offline demo. Nothing here opens a device or the network.
"""
from __future__ import annotations

import asyncio
from typing import Any, AsyncIterator, Callable, Iterable, Sequence

from ...core.types import ProviderError
from .base import LiveEvent, LiveUsage, ToolSpec

_END = object()


class FakeLiveBackend:
    """Implements ``LiveBackend``: scripted events in, a record of everything sent out.

    ``script`` is played as soon as ``connect`` returns. ``push`` adds more at any
    time. ``on_tool_result`` (optional) may answer a tool result with more events,
    which is how the offline demo keeps a conversation going.
    """

    name = "fake-live:demo"

    def __init__(
        self,
        script: Iterable[LiveEvent] = (),
        *,
        max_fps: float = 1.0,
        fail_connect: str = "",
        on_tool_result: Callable[[str, str, dict], Sequence[LiveEvent]] | None = None,
    ) -> None:
        self.max_fps = max_fps
        self.script = list(script)
        self.fail_connect = fail_connect
        self.on_tool_result = on_tool_result
        self.system = ""
        self.tools: list[ToolSpec] = []
        self.connected = False
        self.closed = False
        self.audio: list[bytes] = []
        self.audio_ends = 0
        self.frames: list[bytes] = []
        self.stills: list[bytes] = []
        self.texts: list[str] = []
        self.tool_results: list[tuple[str, str, dict, bool]] = []
        self._queue: asyncio.Queue[Any] | None = None

    # ------------------------------------------------------------------ the LiveBackend protocol

    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        if self.fail_connect:
            raise ProviderError(self.fail_connect, hint="This is a test failure.")
        self.system = system
        self.tools = list(tools)
        self.connected = True
        self._queue = asyncio.Queue()
        self.push(LiveEvent("ready"))
        for ev in self.script:
            self.push(ev)

    async def send_audio(self, pcm: bytes) -> None:
        self.audio.append(pcm)

    async def send_audio_end(self) -> None:
        self.audio_ends += 1

    async def send_frame(self, jpeg: bytes) -> None:
        self.frames.append(jpeg)

    async def send_still(self, jpeg: bytes) -> None:
        self.stills.append(jpeg)

    async def send_text(self, text: str) -> None:
        self.texts.append(text)

    async def send_tool_result(self, call_id: str, name: str, result: dict[str, Any], *, quiet: bool = False) -> None:
        self.tool_results.append((call_id, name, result, quiet))
        if self.on_tool_result is not None:
            for ev in self.on_tool_result(call_id, name, result):
                self.push(ev)

    async def events(self) -> AsyncIterator[LiveEvent]:
        q = self._queue
        if q is None:
            return
        while True:
            ev = await q.get()
            if ev is _END:
                return
            yield ev
            if ev.kind == "closed":
                return

    async def close(self) -> None:
        self.closed = True
        if self._queue is not None:
            self._queue.put_nowait(_END)

    # ------------------------------------------------------------------ for tests

    def push(self, ev: LiveEvent) -> None:
        if self._queue is not None:
            self._queue.put_nowait(ev)
        else:
            self.script.append(ev)

    def result(self, call_id: str) -> dict | None:
        """The result sent for a tool call, or None."""
        for cid, _, result, _ in self.tool_results:
            if cid == call_id:
                return result
        return None

    @staticmethod
    def tool_call(call_id: str, name: str, **args: Any) -> LiveEvent:
        return LiveEvent("tool_call", call_id=call_id, name=name, args=args)

    @staticmethod
    def usage(**tokens: int) -> LiveEvent:
        return LiveEvent("usage", usage=LiveUsage(**tokens))


class FakeMic:
    """Implements ``Microphone``. ``feed`` plays a chunk as if the audio thread captured it."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self._running = False
        self._on_chunk: Callable[[bytes], None] | None = None
        self._on_level: Callable[[float], None] | None = None
        self.starts = 0
        self.stops = 0

    def start(self, on_chunk: Callable[[bytes], None], on_level: Callable[[float], None] | None = None) -> None:
        if self.fail:
            raise OSError("no microphone")
        self._on_chunk, self._on_level = on_chunk, on_level
        self._running = True
        self.starts += 1

    def stop(self) -> None:
        self._running = False
        self.stops += 1

    @property
    def running(self) -> bool:
        return self._running

    def feed(self, pcm: bytes, level: float | None = None) -> None:
        if not self._running or self._on_chunk is None:
            return
        if level is not None and self._on_level is not None:
            self._on_level(level)
        self._on_chunk(pcm)


class FakeSpeaker:
    """Implements ``Speaker`` and records what it was asked to play. Makes no sound."""

    def __init__(self) -> None:
        self.played: list[bytes] = []
        self.flushes = 0
        self.started = False
        self.stopped = False
        self.is_playing = False
        self.loudness = 0.0

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True
        self.is_playing = False

    def play(self, pcm: bytes) -> None:
        self.played.append(pcm)

    def flush(self) -> None:
        self.flushes += 1
        self.is_playing = False

    @property
    def playing(self) -> bool:
        return self.is_playing

    def level(self) -> float:
        return self.loudness


class DemoLiveBackend(FakeLiveBackend):
    """The practice conversation: a short scripted exchange, played in real time.

    Silent (captions only), needs no key and sends nothing anywhere. It reads
    the screen once through the real ``look`` tool so the user sees the orb act,
    then ends by itself.
    """

    name = "demo-live:practice"

    LINES = (
        (0.6, "say", "Hi, I'm Voxling. This is a practice conversation, so nothing leaves your PC."),
        (3.2, "say", "In a real one you just talk. I hear when you start and stop, and I answer out loud."),
        (3.4, "look", ""),
        (2.6, "say", "I can read what is on your screen, and click and type for you. I ask before anything risky."),
        (3.6, "say", "Add a Gemini key in Settings to talk to me for real."),
        (3.0, "end", ""),
    )

    def __init__(self) -> None:
        super().__init__()
        self._player: asyncio.Task | None = None

    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        await super().connect(system, tools)
        self._player = asyncio.ensure_future(self._play())

    async def _play(self) -> None:
        try:
            for wait, kind, text in self.LINES:
                await asyncio.sleep(wait)
                if kind == "say":
                    words = text.split(" ")
                    for i, word in enumerate(words):  # words arrive as they would when spoken
                        self.push(LiveEvent("transcript_out", text=word + ("" if i == len(words) - 1 else " ")))
                        await asyncio.sleep(0.07)
                    self.push(LiveEvent("transcript_out", final=True))
                    self.push(LiveEvent("turn_complete"))
                elif kind == "look":
                    self.push(self.tool_call("demo-look", "look"))
                else:
                    self.push(LiveEvent("closed"))
        except asyncio.CancelledError:
            pass

    async def close(self) -> None:
        if self._player is not None:
            self._player.cancel()
        await super().close()


def demo_backend() -> DemoLiveBackend:
    return DemoLiveBackend()
