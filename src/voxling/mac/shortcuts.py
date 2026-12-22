"""Opt-in, listen-only global shortcuts on macOS."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .control import ControlError, _EVENT_TAG, _quartz

VOICE_SHORTCUT = "Control + Option + Space"
STOP_SHORTCUT = "Esc twice"
_PERMISSION = "Allow Voxling under Privacy & Security > Input Monitoring to use global shortcuts."
_ESCAPE = 53
_SPACE = 49
_STOP_WINDOW = .7
_START_TIMEOUT = 1.5
_LOG = logging.getLogger(__name__)


def input_monitoring_allowed() -> bool:
    try:
        return bool(_quartz().CGPreflightListenEventAccess())
    except Exception:
        return False


def request_input_monitoring() -> bool:
    """Request macOS Input Monitoring permission from an explicit user action."""
    try:
        return bool(_quartz().CGRequestListenEventAccess())
    except Exception:
        return False


class _ShortcutState:
    def __init__(self) -> None:
        self._first_escape: float | None = None
        self._held: set[int] = set()

    def key(self, code: int, chord: str, *, down: bool, repeat: bool, now: float) -> str | None:
        if not down:
            self._held.discard(code)
            return None
        if repeat or code in self._held:
            return None
        if code in {_ESCAPE, _SPACE}:
            self._held.add(code)
        if code == _ESCAPE and chord == "plain":
            previous, self._first_escape = self._first_escape, now
            if previous is not None and 0 <= now - previous <= _STOP_WINDOW:
                self._first_escape = None
                return "stop"
            return None
        self._first_escape = None
        if code == _SPACE and chord == "voice":
            return "voice"
        return "takeover"


@dataclass
class _Session:
    ready: threading.Event = field(default_factory=threading.Event)
    closing: threading.Event = field(default_factory=threading.Event)
    active: bool = False
    error: str = ""
    worker: threading.Thread | None = None


class GlobalShortcuts:
    """Start only after opt-in. Callbacks run on a worker and should return promptly."""

    def __init__(
        self,
        on_voice: Callable[[], None],
        on_stop: Callable[[], None],
        on_takeover: Callable[[], None] | None = None,
    ) -> None:
        self._callbacks = {"voice": on_voice, "stop": on_stop, "takeover": on_takeover}
        self._session: _Session | None = None
        self._lock = threading.Lock()

    @property
    def active(self) -> bool:
        session = self._session
        return bool(session and session.active and not session.closing.is_set())

    def start(self) -> None:
        """Start the listener without prompting or opening the microphone."""
        with self._lock:
            session = self._session
            if session is None or session.worker is None or not session.worker.is_alive():
                session = _Session()
                session.worker = threading.Thread(target=self._run, args=(session,),
                                                  name="Voxling Mac shortcuts", daemon=True)
                self._session = session
                session.worker.start()
        if not session.ready.wait(_START_TIMEOUT):
            session.closing.set()
            raise ControlError("macOS did not start the global shortcut listener in time.")
        if not session.active or session.closing.is_set():
            raise ControlError(session.error or "The global shortcut listener is unavailable.")

    def stop(self) -> None:
        """Stop the listener on opt-out, window close or shutdown."""
        with self._lock:
            session = self._session
            if session is None:
                return
            session.closing.set()
        if session.worker is not None and session.worker is not threading.current_thread():
            session.worker.join(.35)

    def _emit(self, action: str | None) -> None:
        callback = self._callbacks.get(action)
        if callback is not None:
            try:
                callback()
            except Exception:
                _LOG.exception("Mac shortcut callback failed")

    def _run(self, session: _Session) -> None:
        try:
            q = _quartz()
            if not q.CGPreflightListenEventAccess():
                raise ControlError(_PERMISSION)
            import CoreFoundation as cf
            import objc

            with objc.autorelease_pool():
                self._listen(session, q, cf)
        except ControlError as error:
            session.error = str(error)
        except Exception:
            session.error = "macOS could not run the global shortcut listener."
        finally:
            was_running = session.active
            session.active = False
            session.ready.set()
            if was_running and not session.closing.is_set():
                self._emit("stop")

    def _listen(self, session, q, cf) -> None:
        voice_flags = q.kCGEventFlagMaskControl | q.kCGEventFlagMaskAlternate
        modifier_mask = (voice_flags | q.kCGEventFlagMaskShift | q.kCGEventFlagMaskCommand
                         | q.kCGEventFlagMaskSecondaryFn)
        key_types = (q.kCGEventKeyDown, q.kCGEventKeyUp)
        pointer_types = (
            q.kCGEventLeftMouseDown, q.kCGEventRightMouseDown, q.kCGEventOtherMouseDown,
            q.kCGEventScrollWheel,
        )
        motion_types = (
            q.kCGEventMouseMoved, q.kCGEventLeftMouseDragged,
            q.kCGEventRightMouseDragged, q.kCGEventOtherMouseDragged,
        )
        mask = sum(1 << kind for kind in key_types)
        if self._callbacks["takeover"] is not None:
            mask |= sum(1 << kind for kind in (*pointer_types, *motion_types))

        state = _ShortcutState()
        failed = False
        pointer = None
        last_takeover = -1.0

        def receive(_proxy, kind, event, _refcon):
            nonlocal failed, pointer, last_takeover
            if session.closing.is_set():
                return None
            if kind in (q.kCGEventTapDisabledByTimeout, q.kCGEventTapDisabledByUserInput):
                failed = True
                return None
            if event is None or q.CGEventGetIntegerValueField(event, q.kCGEventSourceUserData) == _EVENT_TAG:
                return None
            now = time.monotonic()
            action = None
            if kind in key_types:
                flags = q.CGEventGetFlags(event) & modifier_mask
                chord = "voice" if flags == voice_flags else "plain" if flags == 0 else "other"
                action = state.key(
                    q.CGEventGetIntegerValueField(event, q.kCGKeyboardEventKeycode),
                    chord, down=kind == q.kCGEventKeyDown, now=now,
                    repeat=bool(q.CGEventGetIntegerValueField(event, q.kCGKeyboardEventAutorepeat)),
                )
            elif kind in pointer_types:
                action = "takeover"
            elif kind in motion_types:
                x, y = q.CGEventGetLocation(event)
                if pointer is None:
                    pointer = x, y
                elif max(abs(x - pointer[0]), abs(y - pointer[1])) >= 7:
                    pointer = x, y
                    action = "takeover"
            if action == "takeover":
                if now - last_takeover < .1:
                    return None
                last_takeover = now
            self._emit(action)
            # A passive tap has no authority to modify or swallow input.
            return None

        tap = q.CGEventTapCreate(q.kCGSessionEventTap, q.kCGHeadInsertEventTap,
                                 q.kCGEventTapOptionListenOnly, mask, receive, None)
        if tap is None:
            raise ControlError(_PERMISSION)
        source = cf.CFMachPortCreateRunLoopSource(None, tap, 0)
        if source is None:
            cf.CFMachPortInvalidate(tap)
            raise ControlError("macOS could not create the shortcut run loop source.")
        run_loop = cf.CFRunLoopGetCurrent()
        mode = cf.kCFRunLoopDefaultMode
        cf.CFRunLoopAddSource(run_loop, source, mode)
        try:
            q.CGEventTapEnable(tap, True)
            if not q.CGEventTapIsEnabled(tap):
                raise ControlError(_PERMISSION)
            if session.closing.is_set():
                return
            session.active = True
            session.ready.set()
            while not session.closing.is_set() and not failed and q.CGEventTapIsEnabled(tap):
                cf.CFRunLoopRunInMode(mode, .1, True)
        finally:
            try:
                q.CGEventTapEnable(tap, False)
            finally:
                cf.CFRunLoopRemoveSource(run_loop, source, mode)
                cf.CFMachPortInvalidate(tap)
