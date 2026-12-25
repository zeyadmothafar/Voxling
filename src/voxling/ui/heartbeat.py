"""The interface thread as something ``brain.stall.LoopWatchdog`` can watch.

The watchdog asks a loop to run a tiny call and waits for it. For the brain that is asyncio's
``call_soon_threadsafe``; here a queued Qt signal does the same on the thread that made the ``QtLoop`` (the
interface's), so a slot that blocks it is named in ``voxling.log`` like a call that blocks the brain.
"""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, Signal


class QtLoop(QObject):
    _asked = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self._closed = False
        self._asked.connect(self._run, Qt.ConnectionType.QueuedConnection)

    def _run(self, call: Callable[[], None]) -> None:
        call()

    def call_soon_threadsafe(self, fn: Callable[..., Any], *args: Any) -> None:
        if self._closed:
            raise RuntimeError("the interface has closed")
        self._asked.emit(lambda: fn(*args))

    def is_closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        self._closed = True
