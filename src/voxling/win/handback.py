"""Give the mouse back: Voxling borrows the real pointer only for a moment and puts it back.

Windows has one pointer, so a step that needs the real mouse has to move it. ``PointerKeeper`` wraps the
input backend (``SendInputBackend``) so that borrowing it feels as small as possible:

1. **A burst.** Before the first step of a burst the keeper remembers where the user's pointer was, which
   window was in front and which control in it had the keyboard focus. Steps that follow each other
   closely (``BURST_IDLE_S``) share the burst: the pointer is not handed back and taken again between them,
   and never while a key or button is held down.
2. **The hand-back.** When the burst ends (a moment after its last step, or at once when the task ends) the
   pointer goes back exactly where it was, with one tagged absolute move (the hooks know it is Voxling's),
   checked and corrected with ``SetCursorPos`` if it landed even a pixel off. The window that was in front
   comes back to the front too, when that is safe: Voxling itself brought the other window forward in this
   burst, that window is still the one in front (nothing new, such as a dialog the click opened, came up),
   the user's window still exists, is visible and is not Voxling's own, and the user did not ask Voxling to
   show, open or switch to something (``keeps_front``). Windows gives the window back its own focused control.
3. **Pause, not stop.** Real input that is not Voxling's own (the hooks tell by ``OUR_TAG``, which only
   Voxling's ``SendInput`` events carry) arriving during a burst pauses it: held keys and buttons are let
   go, a step in flight stops before its next event, the pointer stays with the user (it is not snapped
   back), and every later step that would use the real mouse or keyboard waits until the user says
   "continue" (``resume``). Anything else the user says instead ends the paused work (``abandon``). Esc
   twice still stops everything.
4. **The marker.** While the keeper holds the pointer, ``on_marker(True)`` shows "Voxling is using the
   mouse" by the pointer (``voxling.ui.mouse_marker``); it goes when the pointer is handed back.

Settings: ``mouse_handback`` (put the pointer and the window back; on by default) and ``pause_on_touch``
(pause when the user touches the mouse or keyboard; on by default, and always on while Allow everything
is on). With ``pause_on_touch`` off, Voxling keeps going until Esc twice.

Nothing here logs where the pointer was or which windows were in front.
"""
from __future__ import annotations

import asyncio
import ctypes
import logging
import re
import sys
import threading
import time
from ctypes import wintypes
from typing import Any, Callable, Sequence

from voxling.core.text import N_
from voxling.core.types import InputEvent

log = logging.getLogger("voxling.handback")

BURST_IDLE_S = 1.5  # a step this soon after the last one joins the same burst
RESTORE_TOLERANCE_PX = 1  # the pointer must land on its pixel; one off is corrected with SetCursorPos
WAIT_TICK_S = 0.05

MOUSE_KINDS = frozenset({"mouse_move", "mouse_down", "mouse_up", "scroll"})

# What the user hears, once per pause.
PAUSED_MOUSE = N_("You moved the mouse, so I've paused. Say \"continue\" when you're ready.")  # tr: spoken and shown once when the user moves the mouse while Voxling is using it; keep the word continue in quotes, translated as the word the user should say
PAUSED_KEYS = N_("You used the keyboard, so I've paused. Say \"continue\" when you're ready.")  # tr: spoken and shown once when the user types while Voxling is using the keyboard; keep the word continue in quotes, translated as the word the user should say
RESUMED = N_("Going on.")  # tr: shown when the user said continue after Voxling paused
# For the model (English, like every note to it).
PAUSED_STEP = ("Paused: the user used the mouse or keyboard while this step ran, so it stopped part-way and "
               "may be unfinished. Voxling has already told them to say continue; do not repeat that. Wait for "
               "them, then look at the screen again before repeating anything.")
PAUSED_WAITING = ("Paused: the user used the mouse or keyboard, and Voxling waits for them to say continue. "
                  "Voxling has already told them; do not repeat it, and do not retry until they say continue.")
PAUSE_ABANDONED = N_("Stopped: you used the mouse and then asked for something else.")  # tr: why a paused step did not go on


# --------------------------------------------------------------------------- the user's words (pure)

# "continue" and its friends, in the languages Voxling speaks. A short line that is one of these resumes.
_RESUME = re.compile(
    r"^(?:ok(?:ay)?[ ,]*|yes[ ,]*|please[ ,]*|alright[ ,]*|now[ ,]*)*"
    r"(?:continue|go on|carry on|keep going|resume|go ahead|you can continue|please continue|"
    r"continúa|continua|continúe|sigue|siga|adelante|reanuda|"
    r"continuez|vas[- ]y|allez[- ]y|reprends|reprenez|poursuis|poursuivez|"
    r"ga door|ga verder|doorgaan|verder|ga maar door|"
    r"كمل|كمّل|كملي|كمّلي|استمر|استمري|تابع|تابعي|يلا كمل|يلا|كمل يلا|خلاص كمل|اكمل|أكمل)"
    r"(?:[ ,]*(?:please|now|then|por favor|s'il te plaît|s'il vous plaît|alsjeblieft|maar|من فضلك|لو سمحت))*$",
    re.I,
)
_FILLER = re.compile(r"^(?:h+m+|u+h+|u+m+|a+h+|e+r+m*|o+h+|mm+|ah+a|ok|okay|yeah|yes)$", re.I)


def _norm(text: str) -> str:
    text = re.sub(r"[.!?،؟¡¿…\"'“”]+", " ", str(text or "")).strip().lower()
    return re.sub(r"\s+", " ", text)


def is_resume(text: str) -> bool:
    """Is this short line the user saying "continue" (in any language Voxling speaks)?"""
    line = _norm(text)
    return bool(line) and len(line.split()) <= 6 and bool(_RESUME.match(line))


def is_filler(text: str) -> bool:
    """A sound or a bare "ok" that asks nothing: it neither resumes nor ends a pause."""
    line = _norm(text)
    return not line or bool(_FILLER.match(line))


# A request to show, open or switch to something: the window it brings forward stays in front.
_KEEPS_FRONT = re.compile(
    r"\b(?:open|show|switch to|bring|go to|take me|launch|start|focus|maximi[sz]e|"
    r"abre|abrir|muestra|muéstrame|mostrar|cambia a|ve a|llévame|inicia|"
    r"ouvre|ouvrir|montre|affiche|passe à|va (?:sur|à|dans)|lance|"
    r"toon|laat zien|ga naar|schakel|start)\b|"
    r"افتح|افتحي|اعرض|اعرضي|ورني|وريني|انتقل|روح|ودني|شغل",
    re.I,
)


def keeps_front(request: str) -> bool:
    """Did the user ask for a window to be shown (so it must stay in front after the burst)?"""
    return bool(_KEEPS_FRONT.search(str(request or "")))


# --------------------------------------------------------------------------- Win32 (patched in tests)


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD), ("hwndActive", wintypes.HWND),
        ("hwndFocus", wintypes.HWND), ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND), ("rcCaret", wintypes.RECT),
    ]


_u32 = None


def _user32():
    global _u32
    if sys.platform != "win32":
        return None
    if _u32 is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u.GetCursorPos.restype = wintypes.BOOL
        u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        u.SetCursorPos.restype = wintypes.BOOL
        u.GetForegroundWindow.argtypes = []
        u.GetForegroundWindow.restype = wintypes.HWND
        u.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(_GUITHREADINFO)]
        u.GetGUIThreadInfo.restype = wintypes.BOOL
        for name in ("IsWindow", "IsWindowVisible", "IsIconic"):
            f = getattr(u, name)
            f.argtypes = [wintypes.HWND]
            f.restype = wintypes.BOOL
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        _u32 = u
    return _u32


def cursor_pos() -> tuple[int, int] | None:
    """The pointer in physical screen px, or None (the secure desktop is showing)."""
    u = _user32()
    if u is None:
        return None
    from voxling.win.dpi import ensure_dpi_aware

    ensure_dpi_aware()
    pt = wintypes.POINT()
    return (int(pt.x), int(pt.y)) if u.GetCursorPos(ctypes.byref(pt)) else None


def set_cursor_pos(x: int, y: int) -> bool:
    u = _user32()
    return bool(u is not None and u.SetCursorPos(int(x), int(y)))


def foreground() -> int:
    u = _user32()
    return int(u.GetForegroundWindow() or 0) if u is not None else 0


def focus() -> int:
    """The control with the keyboard focus in the window in front (0 when it cannot be told)."""
    u = _user32()
    if u is None:
        return 0
    info = _GUITHREADINFO()
    info.cbSize = ctypes.sizeof(_GUITHREADINFO)
    return int(info.hwndFocus or 0) if u.GetGUIThreadInfo(0, ctypes.byref(info)) else 0


def window_ok(hwnd: int) -> bool:
    """Still there, shown, not minimised, and not one of Voxling's own windows."""
    u = _user32()
    if u is None or not hwnd:
        return False
    try:
        if not (u.IsWindow(hwnd) and u.IsWindowVisible(hwnd)) or u.IsIconic(hwnd):
            return False
        import os

        pid = wintypes.DWORD(0)
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value != os.getpid()
    except Exception:  # noqa: BLE001 - cannot tell: not safe
        return False


# --------------------------------------------------------------------------- the keeper


class _Burst:
    """One stretch of Voxling holding the real input."""

    __slots__ = ("pointer", "front", "focus", "activated", "keep_front", "mouse", "steps", "last", "paused")

    def __init__(self, pointer: tuple[int, int] | None, front: int, focus_hwnd: int, keep: bool) -> None:
        self.pointer = pointer  # where the user's pointer was
        self.front = front  # the window in front before the burst
        self.focus = focus_hwnd  # the control with the keyboard focus in it (Windows gives it back on activation)
        self.activated = 0  # the window Voxling brought forward in this burst
        self.keep_front = keep  # the user asked for something to be shown: leave it in front
        self.mouse = False  # a pointer event was posted
        self.steps = 0  # steps running now
        self.last = 0.0  # when the last step ended
        self.paused = False  # the user touched the mouse or keyboard during it


class PointerKeeper:
    """An ``InputBackend`` that wraps another and gives the real pointer back after each burst.

    Thread-safe: steps post from worker threads, the hooks call ``user_input`` from their dispatcher
    thread, the idle timer hands back from its own thread.
    """

    def __init__(self, inner: Any, *, settings: Any = None, monitor: Any = None,
                 activate: Callable[[int], bool] | None = None,
                 on_marker: Callable[[bool], None] | None = None,
                 cursor: Callable[[], tuple[int, int] | None] = cursor_pos,
                 set_cursor: Callable[[int, int], bool] = set_cursor_pos,
                 front: Callable[[], int] = foreground, focused: Callable[[], int] = focus,
                 usable: Callable[[int], bool] = window_ok,
                 clock: Callable[[], float] = time.monotonic, idle_s: float = BURST_IDLE_S,
                 timer: Callable[[float, Callable[[], None]], Any] | None = None) -> None:
        self.inner = inner
        self.settings = settings
        self.monitor = monitor
        self.activate = activate
        self.on_marker = on_marker
        self._cursor, self._set_cursor = cursor, set_cursor
        self._front, self._focused, self._usable = front, focused, usable
        self.clock = clock
        self.idle_s = float(idle_s)
        self._make_timer = timer or _thread_timer
        self._lock = threading.RLock()
        self._burst: _Burst | None = None
        self._timer: Any = None
        self._marker = False
        self._paused = False
        self._pause_seq = 0  # bumped by every pause
        self._abandoned = -1  # the pause the user ended by asking for something else
        self._pause_kind = ""
        self.handbacks = 0  # how many times the pointer was put back (tests, the log)

    # ---- settings

    def handback_on(self) -> bool:
        return bool(getattr(self.settings, "mouse_handback", True))

    def pause_on(self) -> bool:
        if self.settings is None:
            return True
        if getattr(self.settings, "pause_on_touch", True):
            return True
        try:
            from voxling.core.allow_all import active

            return bool(active(self.settings))  # with Allow everything on, the user's touch is the brake
        except Exception:  # noqa: BLE001
            return True

    # ---- InputBackend

    @property
    def name(self) -> str:
        return str(getattr(self.inner, "name", "sendinput"))

    def post(self, events: Sequence[InputEvent]) -> None:
        events = list(events)
        mouse = any(ev.kind in MOUSE_KINDS for ev in events)
        own = False
        with self._lock:
            if self._burst is None:
                self._open(keep=False)
            burst = self._burst
            if burst is not None and burst.steps == 0:
                burst.steps += 1  # a post from outside a step is its own step
                own = True
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if mouse and burst is not None and not burst.mouse:
                burst.mouse = True
                self._show_marker(True)
        try:
            self.inner.post(events)
        finally:
            if own and burst is not None:
                self._step_done(burst)

    def release_all(self) -> None:
        self.inner.release_all()

    def held(self):
        held = getattr(self.inner, "held", None)
        return held() if callable(held) else ((), ())

    def __getattr__(self, name: str) -> Any:  # last_injected_pos, flush_clipboard, translate, ...
        if name == "inner":
            raise AttributeError(name)
        return getattr(self.inner, name)

    # ---- steps (the executor)

    def begin_step(self, *, keep_front: bool = False) -> int:
        """A step that will use the real input starts. Call before bringing its window forward.

        Returns the pause number to compare with ``interrupted`` while the step runs."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if self._burst is None:
                self._open(keep=keep_front)
            burst = self._burst
            if burst is not None:
                burst.steps += 1
                burst.keep_front = burst.keep_front or keep_front
            return self._pause_seq

    def note_front(self, hwnd: int) -> None:
        """Voxling brought this window forward for the step that runs now."""
        with self._lock:
            if self._burst is not None and hwnd:
                self._burst.activated = int(hwnd)

    def end_step(self) -> None:
        """The step ended (done, failed or stopped). The burst ends a moment later unless another follows."""
        with self._lock:
            burst = self._burst
        if burst is not None:
            self._step_done(burst)

    def interrupted(self, seq: int) -> bool:
        """Did the user touch the mouse or keyboard since ``begin_step`` returned ``seq``?"""
        return self._pause_seq != seq

    # ---- pause and resume

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def pause_kind(self) -> str:
        return self._pause_kind

    def holding(self) -> bool:
        """Voxling holds the real input now (a burst is open and not paused)."""
        with self._lock:
            return self._burst is not None and not self._burst.paused

    def user_input(self, kind: str) -> bool:
        """The hooks saw the user's own input (``kind``: key, mouse_button, wheel, mouse_move). True when it
        paused a burst: the caller tells the user once."""
        if not self.pause_on():
            return False
        with self._lock:
            burst = self._burst
            if burst is None or burst.paused or self._paused:
                return False
            burst.paused = True
            self._paused = True
            self._pause_seq += 1
            self._pause_kind = "keys" if kind == "key" else "mouse"
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._burst = None  # the pointer is the user's now: nothing is put back
        try:
            self.inner.release_all()  # let go of held keys and buttons; a post in flight stops before its next event
        except Exception:  # noqa: BLE001
            log.warning("letting go after the user's input failed", exc_info=True)
        self._show_marker(False)
        log.info("the user used the %s during a burst; paused", "keyboard" if kind == "key" else "mouse")
        return True

    def resume(self) -> bool:
        """The user said continue. True when something was paused."""
        with self._lock:
            was, self._paused = self._paused, False
        if was:
            log.info("the user said continue; going on")
        return was

    def abandon(self) -> bool:
        """The user asked for something else while paused: the paused work ends."""
        with self._lock:
            if not self._paused:
                return False
            self._abandoned = self._pause_seq
            self._paused = False
        log.info("the user moved on while paused; the paused work ends")
        return True

    def forget_pause(self) -> bool:
        """The conversation or task the pause belonged to is over (or a new one starts): a step still waiting for
        "continue" ends instead, and nothing stays paused. Posts no input, so it is safe on the brain loop. True when
        something was paused."""
        with self._lock:
            if not self._paused:
                return False
            self._abandoned = self._pause_seq
            self._paused = False
        log.info("a pause by the user's touch ended with its conversation")
        return True

    async def wait_ready(self, should_stop: Callable[[], bool] = lambda: False) -> str:
        """Wait while paused. "go" (not paused, or the user said continue), "abandoned" (they asked for
        something else) or "stopped" (``should_stop``)."""
        seq = self._pause_seq
        while self._paused and self._pause_seq == seq:
            try:
                if should_stop():
                    return "stopped"
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(WAIT_TICK_S)
        return "abandoned" if self._abandoned == seq else "go"

    # ---- ending a burst

    def end_burst(self, *, front: bool = True) -> bool:
        """End the burst now (the task ended): put the pointer back (and the window, when ``front``).
        Never while a key or button is held. True when it handed back."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            burst = self._burst
            if burst is None or self._held_now():
                return False
            self._burst = None
        self._hand_back(burst, front=front)
        return True

    def reset(self) -> None:
        """Esc twice or Voxling closing: let go of held keys and buttons, put the pointer back (not the window) and
        forget any pause."""
        try:
            try:
                self.inner.release_all()
            except Exception:  # noqa: BLE001
                log.warning("letting go at the stop failed", exc_info=True)
            self.end_burst(front=False)
        finally:
            with self._lock:
                if self._paused:
                    self._abandoned = self._pause_seq  # a step waiting for "continue" ends instead
                self._paused = False
                self._burst = None
            self._show_marker(False)

    # ---- internals

    def _open(self, *, keep: bool) -> None:
        """Remember the user's pointer, window and focus (lock held)."""
        try:
            pointer = self._cursor()
        except Exception:  # noqa: BLE001
            pointer = None
        try:
            front_hwnd = int(self._front() or 0)
        except Exception:  # noqa: BLE001
            front_hwnd = 0
        try:
            focus_hwnd = int(self._focused() or 0)
        except Exception:  # noqa: BLE001
            focus_hwnd = 0
        self._burst = _Burst(pointer, front_hwnd, focus_hwnd, keep)

    def _held_now(self) -> bool:
        try:
            keys, buttons = self.held()
        except Exception:  # noqa: BLE001
            return False
        return bool(keys or buttons)

    def _step_done(self, burst: _Burst) -> None:
        with self._lock:
            if self._burst is not burst:
                return
            burst.steps = max(0, burst.steps - 1)
            burst.last = self.clock()
            if burst.steps == 0:
                self._arm()

    def _arm(self) -> None:
        """(lock held) Hand back after ``idle_s`` with no new step."""
        if self._timer is not None:
            self._timer.cancel()
        self._timer = self._make_timer(self.idle_s, self._idle)

    def _idle(self) -> None:
        with self._lock:
            self._timer = None
            burst = self._burst
            if burst is None or burst.steps > 0:
                return
            if self.clock() - burst.last < self.idle_s - 0.01:
                self._arm()
                return
            if self._held_now():
                self._arm()  # never in the middle of a drag or a held key: look again later
                return
            self._burst = None
        self._hand_back(burst, front=True)

    def _hand_back(self, burst: _Burst, *, front: bool) -> None:
        if burst.paused:
            self._show_marker(False)
            return
        if self.handback_on():
            if burst.mouse and burst.pointer is not None:
                self._put_pointer(*burst.pointer)
            if front:
                self._put_front(burst)
        self._show_marker(False)

    def _put_pointer(self, x: int, y: int) -> None:
        try:
            self.inner.post([InputEvent("mouse_move", x=int(x), y=int(y))])
        except Exception:  # noqa: BLE001 - SetCursorPos below still puts it back
            log.debug("the tagged move back failed", exc_info=True)
        try:
            now = self._cursor()
        except Exception:  # noqa: BLE001
            now = None
        if now is None or max(abs(now[0] - x), abs(now[1] - y)) > RESTORE_TOLERANCE_PX:
            try:
                self._set_cursor(int(x), int(y))
            except Exception:  # noqa: BLE001
                log.debug("SetCursorPos failed", exc_info=True)
        note = getattr(self.monitor, "note_pointer", None)
        if callable(note):
            try:
                note(int(x), int(y))  # the move back is Voxling's, not the user's
            except Exception:  # noqa: BLE001
                pass
        self.handbacks += 1

    def _put_front(self, burst: _Burst) -> None:
        """Bring the user's window back, only when that is safe (see the module docstring)."""
        if burst.keep_front or not burst.front or not burst.activated or self.activate is None:
            return
        try:
            now = int(self._front() or 0)
        except Exception:  # noqa: BLE001
            return
        if now != burst.activated or now == burst.front:
            return  # something else came in front (a dialog the click opened, the user's own switch)
        if not self._usable(burst.front):
            return
        try:
            self.activate(burst.front)
        except Exception:  # noqa: BLE001
            log.debug("bringing the user's window back failed", exc_info=True)

    def _show_marker(self, on: bool) -> None:
        if on == self._marker:
            return
        self._marker = on
        cb = self.on_marker
        if cb is not None:
            try:
                cb(on)
            except Exception:  # noqa: BLE001
                log.debug("the mouse marker callback failed", exc_info=True)


def _thread_timer(delay: float, fn: Callable[[], None]) -> threading.Timer:
    t = threading.Timer(delay, fn)
    t.daemon = True
    t.start()
    return t


def keeper_of(backend: Any) -> PointerKeeper | None:
    """The ``PointerKeeper`` behind an input backend, or None (tests' fakes, a bare backend)."""
    return backend if isinstance(backend, PointerKeeper) else None


async def give_back(backend: Any) -> None:
    """A task, an act or a screen job ended: hand the pointer back now rather than a moment later."""
    keeper = keeper_of(backend)
    if keeper is None:
        return
    try:
        await asyncio.to_thread(keeper.end_burst)
    except Exception:  # noqa: BLE001 - never break the end of a task for this
        log.debug("handing the pointer back failed", exc_info=True)
