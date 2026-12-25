"""Keeping the brain loop answering when Windows does not.

A call into another app (UI Automation, the clipboard, an audio device) can
hang for as long as that app does. Four tools keep such a call from taking
the brain loop, and with it the shortcut, the orb and Esc twice, down too:

* ``within(aw, limit_s)`` awaits something for at most ``limit_s``. On time
  out it cancels it, gives it a moment to unwind and raises ``TimeoutError``
  without waiting any longer, even for work that ignores the cancellation
  (``asyncio.wait_for`` would wait for that).
* ``run_blocking(fn, *args, limit_s=...)`` runs a blocking call on a daemon
  thread of its own. A call that never returns stays behind on that thread;
  it never takes a worker from the shared pool and never keeps Voxling from
  exiting.
* ``look(fn, *args, limit_s=...)`` is the same for what is done all the time: a
  picture of the screen, a window's controls. Its threads are used again, are
  not the ones ``asyncio.to_thread`` shares among all of Voxling, and only
  ``MOST_BEHIND`` calls of one kind may be left behind: the next one fails at
  once until one of them has come back.
* ``LoopWatchdog`` pings the loop from its own thread. When the loop has not
  answered for ``STALL_S`` it logs which call it is in, once per stall (every
  thread's stack too when it lasts ``ALL_STACKS_S``), and logs again when the
  loop answers. A call that kept Python's lock, and with it the watchdog
  itself, is reported when it is over.

Stacks are logged as code locations only (file, line, function): no
variables, no screen text, nothing the user said or typed.
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
import logging
import os
import queue
import sys
import threading
import time
import traceback
from typing import Any, Awaitable, Callable

log = logging.getLogger("voxling.stall")

UNWIND_S = 0.5  # how long a timed-out awaitable gets to finish its cancellation
WATCH_EVERY_S = 1.0  # how often the watchdog pings the brain loop
STALL_S = 2.5  # no answer for this long is a stall: the log names the call the loop is in
ALL_STACKS_S = 8.0  # ... and for this long: every thread's stack as well
MOST_BEHIND = 4  # looks of one kind that never came back: no more of that kind until one has
IDLE_LOOKERS = 6  # threads kept for the next look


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


class _Call:
    """One look, handed to a thread."""

    __slots__ = ("run", "settle", "name", "left", "over")

    def __init__(self, run: Callable[[], Any], settle: Callable[[bool, Any], None], name: str) -> None:
        self.run = run
        self.settle = settle
        self.name = name
        self.left = False  # nobody waits for it any more
        self.over = False


class _Lookers:
    """The threads ``look`` works on: daemons, so one that never comes back does not keep Voxling from exiting."""

    def __init__(self) -> None:
        self._lock = threading.Lock()  # held for a few list operations only, never during a call
        self._idle: list[queue.SimpleQueue] = []
        self._behind: dict[str, int] = {}

    def start(self, call: _Call) -> bool:
        """Run ``call`` on a free thread, or a new one. False: too many of its kind have not come back."""
        with self._lock:
            if self._behind.get(call.name, 0) >= MOST_BEHIND:
                return False
            box = self._idle.pop() if self._idle else None
        if box is None:
            box = queue.SimpleQueue()
            threading.Thread(target=self._work, args=(box,), name="voxling-look", daemon=True).start()
        box.put(call)
        return True

    def leave(self, call: _Call) -> None:
        """Nobody waits for ``call`` any more; it counts as one left behind until it is over."""
        with self._lock:
            if not call.over and not call.left:
                call.left = True
                self._behind[call.name] = self._behind.get(call.name, 0) + 1

    def _work(self, box: queue.SimpleQueue) -> None:
        while True:
            call = box.get()
            try:
                outcome: tuple[bool, Any] = (True, call.run())
            except BaseException as exc:  # noqa: BLE001 - handed to the waiting coroutine
                outcome = (False, exc)
            with self._lock:
                call.over = True
                if call.left:
                    self._behind[call.name] -= 1
                stay = len(self._idle) < IDLE_LOOKERS
                if stay:
                    self._idle.append(box)
            call.settle(*outcome)
            del call, outcome  # a picture is not kept until the next look
            if not stay:
                return


_lookers = _Lookers()


async def look(fn: Callable[..., Any], *args: Any, limit_s: float, name: str = "look", **kwargs: Any) -> Any:
    """``fn(*args, **kwargs)`` off the loop, in the caller's context, for at most ``limit_s``.

    For calls that read the screen, a window's controls or a picture of it. Raises ``TimeoutError`` when it has not
    returned by then (it is left behind), or at once when ``MOST_BEHIND`` earlier calls of this ``name`` have not come
    back yet; or whatever ``fn`` raised.
    """
    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()

    def settle(ok: bool, value: Any) -> None:
        if not fut.done():
            fut.set_result(value) if ok else fut.set_exception(value)

    def hand_over(ok: bool, value: Any) -> None:
        try:
            loop.call_soon_threadsafe(settle, ok, value)
        except RuntimeError:
            pass  # the loop is closed: nobody is waiting any more

    call = _Call(functools.partial(contextvars.copy_context().run, fn, *args, **kwargs), hand_over, name)
    if not _lookers.start(call):
        raise TimeoutError(f"{name}: earlier calls have not come back yet")
    try:
        done, _ = await asyncio.wait({fut}, timeout=max(0.0, limit_s))
    except asyncio.CancelledError:
        _lookers.leave(call)
        fut.cancel()
        raise
    if fut in done:
        return fut.result()
    _lookers.leave(call)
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


def stack_of(ident: int | None, limit: int = 30) -> list[str]:
    """One thread's stack as code locations, innermost last; [] when there is no such thread."""
    frame = sys._current_frames().get(ident) if ident else None
    if frame is None:
        return []
    return [f"{_where(fs.filename)}:{fs.lineno} in {fs.name}" for fs in traceback.extract_stack(frame, limit=limit)]


def _named(stack: list[str]) -> str:
    """The call to look at in a stack: Voxling's own innermost line, and what it called when that is not Voxling's."""
    own = next((i for i in range(len(stack) - 1, -1, -1)
                if not stack[i].startswith(("Lib/", "lib/", "site-packages/"))), None)
    if own is None or own == len(stack) - 1:
        return stack[-1] if stack else "a place that could not be read"
    return f"{stack[own]} ({stack[-1]})"


def _awake_s() -> float | None:
    """Seconds this PC has been awake, without the time it slept; None when Windows does not say."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        ticks = ctypes.c_ulonglong()
        if not ctypes.windll.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(ticks)):
            return None
        return ticks.value / 1e7
    except Exception:  # noqa: BLE001 - then the clock alone tells
        return None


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
    """Pings a loop from a daemon thread and logs where it is stuck when it stops answering. An asyncio loop, or
    anything with its ``call_soon_threadsafe`` and ``is_closed`` (``ui.heartbeat.QtLoop``: the interface thread)."""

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
        self._last_awake: float | None = None
        self._ident: int | None = None  # the loop's own thread, known from its first answer
        self._all_told = False  # this stall's every-thread report was made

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
        self._ident = threading.get_ident()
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
        if last and now - last >= self.stall_s:
            self._held_up(now - last)
            if self._answered < self._sent and self._stalled_since is None:
                # The watchdog itself was held up: that says nothing about the loop, so its ping counts from now.
                self._sent_at = now
        self._last_awake = _awake_s()
        if self._answered >= self._sent:
            if self._stalled_since is not None:
                self.log.warning("the %s loop answers again after %.1f s", self.name, now - self._stalled_since)
                self._stalled_since, self._all_told = None, False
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
            stack = stack_of(self._ident)
            self.log.warning("the %s loop has not answered for %.1f s (pid %d): it is in %s\nthread %s:\n%s", self.name,
                             waited, os.getpid(), _named(stack), self._thread_name(),
                             "\n".join("  " + line for line in stack) or "  (not known yet)")
            self.stalls += 1
        elif self._stalled_since is not None and not self._all_told and waited >= max(ALL_STACKS_S, self.stall_s):
            self._all_told = True
            log_stacks(self.log, f"the {self.name} loop has still not answered after {waited:.1f} s")
        return True

    def _thread_name(self) -> str:
        return next((t.name for t in threading.enumerate() if t.ident == self._ident), "?")

    def _held_up(self, gap: float) -> None:
        """The watchdog's own thread got no turn for ``gap`` seconds. The PC slept, or one call kept Python's lock, and
        then nothing in Voxling could move: the thread that made that call has only just come back from it, so its
        stack still names it."""
        awake, before = _awake_s(), self._last_awake
        if awake is not None and before is not None and awake - before < self.stall_s:
            return  # the PC slept
        log_stacks(self.log, f"everything in Voxling stood still for {gap:.1f} s: one call kept every thread waiting "
                             "(the threads as they are right after it)")
