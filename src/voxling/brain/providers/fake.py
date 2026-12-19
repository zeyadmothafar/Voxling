"""An offline provider: the onboarding demo and the scripted fake for tests.

``demo:`` plays a short, friendly practice run with no key and no network.
``FakeProvider(script=[["line", ...], [...]])`` plays one list of command
lines per call and records the messages it was given.
"""
from __future__ import annotations

import asyncio
import re
from typing import AsyncIterator, Sequence

from ...core.text import N_
from ...core.types import ChatMessage, Usage

_SIZE_RE = re.compile(r"(\d{2,5})\s*x\s*(\d{2,5})\s*pixels")


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def demo_script(width: int = 1280, height: int = 720, *, acting: bool = True) -> list[str]:
    """The onboarding practice run, aimed near the centre of the frame.

    ``acting=False`` leaves out the click and the typing, so the demo can never
    touch the screen when it is run outside dry-run mode by mistake.
    """
    cx, cy = max(1, width // 2), max(1, height // 2)
    lines = [
        'say "Hi, I am Voxling. This is a practice run, so nothing on your screen will change."',
        f"point {cx} {max(1, cy - 60)} " + _quote("I look at your screen to find what I need"),
    ]
    if acting:
        lines += [
            f"point {cx} {cy} " + _quote("Then I click, type or press keys for you"),
            f"click {cx} {cy}",
            'type "Hello from Voxling"',
            'done "That was a practice run. Add a model in Settings > Your key and I can do this for real."',
        ]
    else:
        lines += [
            f"point {cx} {cy} " + _quote("Here is where I would click and type"),
            'done "That was the demo. Add a model in Settings > Your key and I can do this for real."',
        ]
    return lines


class FakeProvider:
    """Scripted, offline, no key."""

    def __init__(
        self,
        script: Sequence[Sequence[str]] | None = None,
        *,
        name: str = "",
        coordinate_space: str = "pixels",
        delay: float | None = None,
        chunk: int = 0,
    ) -> None:
        self.demo = script is None
        self.name = name or ("demo:" if self.demo else "fake:")
        self.coordinate_space = coordinate_space
        self.last_usage = Usage()
        self.last_stop_reason = ""
        self.script: list[list[str]] = [list(turn) for turn in (script or [])]
        self.calls: list[list[ChatMessage]] = []  # the messages of every call, in order
        self.closed = False
        # The demo types at a pace a person can follow; a test script plays at once.
        self.delay = (0.012 if self.demo else 0.0) if delay is None else delay
        self.chunk = chunk or (4 if self.demo else 0)
        self._turn = 0

    @property
    def messages(self) -> list[ChatMessage]:
        """The messages of the most recent call."""
        return self.calls[-1] if self.calls else []

    def _lines(self, messages: Sequence[ChatMessage]) -> list[str]:
        if not self.demo:
            i, self._turn = self._turn, self._turn + 1
            return list(self.script[i]) if i < len(self.script) else ['done "The script has ended."']
        system = "\n".join(m.text for m in messages if m.role == "system")
        user = next((m.text for m in reversed(messages) if m.role == "user"), "")
        if "Mode:" not in system:
            return ["yes: this is the demo model"]  # a yes/no check, not a planning turn
        m = _SIZE_RE.search(user)
        width, height = (int(m.group(1)), int(m.group(2))) if m else (1280, 720)
        return demo_script(width, height, acting="Mode: Dry run" in system)

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int = 1200,
        effort: str = "low",
    ) -> AsyncIterator[str]:
        self.calls.append(list(messages))
        self.last_usage = Usage()
        self.last_stop_reason = ""
        written = 0
        for line in self._lines(messages):
            text = line + "\n"
            step = self.chunk if self.chunk > 0 else len(text)
            for i in range(0, len(text), step):
                piece = text[i : i + step]
                if self.delay:
                    await asyncio.sleep(self.delay)
                written += len(piece)
                self.last_usage = Usage(
                    input_tokens=sum(len(m.text) for m in messages) // 4,
                    output_tokens=max(1, written // 4),
                )
                yield piece
            if self.delay and self.demo:
                await asyncio.sleep(self.delay * 25)  # a breath between steps
        self.last_stop_reason = "end"

    async def check(self) -> tuple[bool, str]:
        if self.demo:
            return True, N_("The demo is ready. It needs no key and nothing leaves your computer.")  # tr: the result of checking a key
        return True, N_("The scripted practice is ready.")  # tr: the result of checking a key

    async def aclose(self) -> None:
        self.closed = True
