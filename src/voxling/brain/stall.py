"""Keeping the brain loop answering when Windows does not.

A call into another app (UI Automation, the clipboard, an audio device) can
hang for as long as that app does. Three tools keep such a call from taking
the brain loop, and with it the shortcut, the orb and Esc twice, down too:

* ``within(aw, limit_s)`` awaits something for at most ``limit_s``. On time
  out it cancels it, gives it a moment to unwind and raises ``TimeoutError``
  without waiting any longer, even for work that ignores the cancellation
  (``asyncio.wait_for`` would wait for that).
* ``run_blocking(fn, *args, limit_s=...)`` runs a blocking call on a daemon
  thread of its own. A call that never returns stays behind on that thread;
  it never takes a worker from the shared pool and never keeps Voxling from
  exiting.
* ``LoopWatchdog`` pings the loop from its own thread. When the loop has not
  answered for a while it logs a warning with every thread's stack, once per
  stall, and logs again when the loop answers.

Stacks are logged as code locations only (file, line, function): no
variables, no screen text, nothing the user said or typed.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading
import time
import traceback
from typing import Any, Awaitable, Callable

log = logging.getLogger("voxling.stall")

UNWIND_S = 0.5  # how long a timed-out awaitable gets to finish its cancellation
WATCH_EVERY_S = 2.0  # how often the watchdog pings the brain loop
STALL_S = 8.0  # no answer for this long is a stall


# --------------------------------------------------------------------------- time limits


def _forget(task: asyncio.Future) -> None:
    """Fetch the outcome of a task nobody waits for, so asyncio does not warn about it."""
    if task.cancelled():
        return
    try:
        task.exception()
    except BaseException:  # noqa: BLE001 - nothing to report
        pass


async def _unwind(task: asyncio.Future, grace_s: float) -> None:
    """Give a cancelled task ``grace_s`` to finish; never wait longer."""
    if not task.done():
        await asyncio.wait({task}, timeout=max(0.0, grace_s))
    if task.done():
        _forget(task)
    else:
        task.add_done_callback(_forget)


async def within(aw: Awaitable[Any], limit_s: float, *, grace_s: float = UNWIND_S, what: str = "",
                 logger: logging.Logger | None = None) -> Any:
    """``await aw``, for at most ``limit_s`` seconds.

    Raises ``TimeoutError`` when it takes longer: ``aw`` is cancelled and given ``grace_s`` to
    unwind, then left behind if it still has not finished. Cancelling the caller cancels ``aw``
    the same way (bounded by ``grace_s``) and re-raises. With ``logger``, a time-out first logs
    ``what`` (which must hold no user content) and where ``aw`` was waiting, as code locations.
    """
    task = asyncio.ensure_future(aw)
    try:
        done, _ = await asyncio.wait({task}, timeout=max(0.0, limit_s))
    except asyncio.CancelledError:
        task.cancel()
        await _unwind(task, grace_s)
        raise
    if task in done:
        return task.result()
    if logger is not None:
        try:
            where = task_stack(task)
        except Exception as exc:  # noqa: BLE001 - a diagnosis must never break anything
            where = f"  (unknown: {type(exc).__name__})"
        logger.warning("%s did not finish within %.1f s; it was waiting at:\n%s", what or "a step", limit_s, where)
    task.cancel()
    await _unwind(task, grace_s)
    raise TimeoutError(f"took longer than {limit_s:.1f} s")


async def run_blocking(fn: Callable[..., Any], *args: Any, limit_s: float, name: str = "call") -> Any:
    """Run ``fn(*args)`` on a daemon thread of its own and wait at most ``limit_s`` for it.

    Raises ``TimeoutError`` when it has not returned by then (the thread is left to finish by
    itself), or whatever ``fn`` raised.
    """
    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()

    def settle(ok: bool, value: Any) -> None:
        if fut.done():
            return
        if ok:
            fut.set_result(value)
        else:
            fut.set_exception(value)

    def run() -> None:
        try:
            result = fn(*args)
        except BaseException as exc:  # noqa: BLE001 - handed to the waiting coroutine
            outcome: tuple[bool, Any] = (False, exc)
        else:
            outcome = (True, result)
        try:
            loop.call_soon_threadsafe(settle, *outcome)
        except RuntimeError:
            pass  # the loop is closed: nobody is waiting any more

    threading.Thread(target=run, name=f"voxling-{name}", daemon=True).start()
    try:
        done, _ = await asyncio.wait({fut}, timeout=max(0.0, limit_s))
    except asyncio.CancelledError:
        fut.cancel()
        raise
    if fut in done:
        return fut.result()
    fut.cancel()
    raise TimeoutError(f"{name} took longer than {limit_s:.1f} s")


# --------------------------------------------------------------------------- stacks


def _where(filename: str) -> str:
    """A file name short enough to read and free of the user's folders."""
    parts = filename.replace("\\", "/").split("/")
    for anchor in ("voxling", "site-packages", "Lib", "lib"):
        if anchor in parts[:-1]:
            i = len(parts) - 1 - parts[::-1].index(anchor)
            return "/".join(parts[i:])
    return "/".join(parts[-2:])


def thread_stacks(limit: int = 30) -> str:
    """Every thread's stack as code locations (file:line in function), innermost last."""
    names = {t.ident: t.name for t in threading.enumerate()}
    blocks = []
    for ident, frame in sys._current_frames().items():
        if ident == threading.get_ident():
            continue  # the thread writing the report
        lines = [f"  {_where(fs.filename)}:{fs.lineno} in {fs.name}"
                 for fs in traceback.extract_stack(frame, limit=limit)]
        blocks.append(f"thread {names.get(ident, '?')} ({ident}):\n" + "\n".join(lines))
    return "\n".join(blocks)


def task_stack(task: asyncio.Future) -> str:
    """Where a task is waiting (its chain of awaits), as code locations, outermost first."""
    get_coro = getattr(task, "get_coro", None)
    if get_coro is None:
        return "  (not a task)"
    frames = []
    coro = get_coro()
    while coro is not None and len(frames) < 40:  # Task.get_stack() shows only the outermost frame
        frame = getattr(coro, "cr_frame", None) or getattr(coro, "gi_frame", None)
        if frame is not None:
            frames.append(frame)
        coro = getattr(coro, "cr_await", None) or getattr(coro, "gi_yieldfrom", None)
    if not frames:
        return "  (finished)"
    return "\n".join(f"  {_where(f.f_code.co_filename)}:{f.f_lineno} in {f.f_code.co_name}" for f in frames)


def log_stacks(logger: logging.Logger, why: str, task: asyncio.Future | None = None) -> None:
    """Log every thread's stack at WARNING (and where ``task`` waits, when given), headed by ``why``,
    which must hold no user content."""
    try:
        stacks = thread_stacks()
        if task is not None:
            stacks = "the stuck task waits at:\n" + task_stack(task) + "\n" + stacks
    except Exception as exc:  # noqa: BLE001 - a diagnosis must never break anything
        stacks = f"(the stacks could not be read: {type(exc).__name__})"
    logger.warning("%s; %d threads, stacks follow\n%s", why, threading.active_count(), stacks)


# --------------------------------------------------------------------------- the watchdog


class LoopWatchdog:
    """Pings an asyncio loop from a daemon thread and logs where it is stuck when it stops answering."""

    def __init__(self, loop: asyncio.AbstractEventLoop, *, every_s: float = WATCH_EVERY_S,
                 stall_s: float = STALL_S, name: str = "brain", logger: logging.Logger | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.loop = loop
        self.every_s = every_s
        self.stall_s = stall_s
        self.name = name
        self.log = logger or log
        self.clock = clock
        self.stalls = 0  # how many stalls were reported
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sent = 0  # the newest ping
        self._sent_at = 0.0
        self._answered = 0  # the newest ping the loop answered
        self._stalled_since: float | None = None
        self._last_beat = 0.0

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=f"voxling-watchdog-{self.name}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(1.0, self.every_s * 2))

    def _pong(self, seq: int) -> None:  # on the loop
        if seq > self._answered:
            self._answered = seq

    def _run(self) -> None:
        tick = max(0.01, min(self.every_s, self.stall_s / 4))
        while not self._stop.wait(tick):
            try:
                if not self.check():
                    return
            except Exception:  # noqa: BLE001 - the watchdog itself must never take anything down
                self.log.debug("the loop watchdog failed", exc_info=True)

    def check(self) -> bool:
        """One beat: ping when the last ping was answered, report a stall or a recovery. False when
        the loop is gone."""
        if self.loop.is_closed():
            return False
        now = self.clock()
        last, self._last_beat = self._last_beat, now
        if last and now - last >= self.stall_s and self._answered < self._sent and self._stalled_since is None:
            # The watchdog itself was held up (the PC slept, or the whole process was frozen): that
            # says nothing about the loop, so its ping counts from now.
            self._sent_at = now
        if self._answered >= self._sent:
            if self._stalled_since is not None:
                self.log.warning("the %s loop answers again after %.1f s", self.name, now - self._stalled_since)
                self._stalled_since = None
            if now - self._sent_at >= self.every_s or not self._sent:
                self._sent += 1
                self._sent_at = now
                try:
                    self.loop.call_soon_threadsafe(self._pong, self._sent)
                except RuntimeError:
                    return False  # closed
            return True
        waited = now - self._sent_at
        if waited >= self.stall_s and self._stalled_since is None:
            self._stalled_since = self._sent_at
            self.stalls += 1
            log_stacks(self.log, f"the {self.name} loop has not answered for {waited:.1f} s (pid {os.getpid()})")
        return True
