"""Real progress from inside a skill: a whole-job skill reports each step as it starts ("Open 5 pages in new tabs",
"Write 5 summaries"), and whoever runs the call (the live tools) shows it above the orb and, for a job the worker
runs, passes it to the live model as an interim result it may say.

A skill only reports; it never needs to know who listens. Nothing listening: ``step`` does nothing. Safe from any
thread (a skill's blocking part runs on one): the listener is called on the event loop it was set from.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
from contextlib import contextmanager
from typing import Callable, Iterator

log = logging.getLogger("voxling.skills.progress")

_REPORT: contextvars.ContextVar[tuple[Callable[[str], None], asyncio.AbstractEventLoop | None, int] | None] = (
    contextvars.ContextVar("voxling_skill_progress", default=None))
MAX_CHARS = 120


def step(text: str) -> None:
    """Report the step starting now, in a few plain words (never file contents or the user's data)."""
    entry = _REPORT.get()
    line = " ".join(str(text or "").split())[:MAX_CHARS]
    if entry is None or not line:
        return
    listen, loop, thread = entry
    try:
        if loop is None or threading.get_ident() == thread:
            listen(line)
        else:
            loop.call_soon_threadsafe(listen, line)
    except Exception:  # noqa: BLE001 - progress never breaks the step
        log.debug("a progress line was not delivered", exc_info=True)


@contextmanager
def listening(listen: Callable[[str], None]) -> Iterator[None]:
    """Within this block (and the tasks and threads it starts), ``step`` lines go to ``listen``."""
    try:
        loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    token = _REPORT.set((listen, loop, threading.get_ident()))
    try:
        yield
    finally:
        _REPORT.reset(token)
